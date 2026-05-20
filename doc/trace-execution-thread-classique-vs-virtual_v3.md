# Une requête HTTP pas à pas : thread classique vs virtual thread

> On prend **un appel API HTTP** depuis du code Java, et on **trace toute son exécution** jusqu'au socket, **couche par couche**, en parallèle pour les deux modèles de thread. À la fin, le point exact où les deux exécutions divergent — et ce que la JVM fait alors — sera limpide.

---

## Table des matières

- [1. Le but de l'exercice](#1-le-but-de-lexercice)
- [2. Le code source qu'on va suivre](#2-le-code-source-quon-va-suivre)
- [3. Les couches traversées — vue d'ensemble](#3-les-couches-traversées--vue-densemble)
- [Préambule : qu'est-ce qu'une stack frame ?](#préambule--quest-ce-quune-stack-frame-)
- [4. Couches 1 à 7 : exécution IDENTIQUE pour les deux types de thread](#4-couches-1-à-7--exécution-identique-pour-les-deux-types-de-thread)
- [5. Couche 8 : le branchement — `LockSupport.park()`](#5-couche-8--le-branchement--locksupportpark)
- [6. Couche 9 — voie A : thread classique (la pile gelée par le noyau)](#6-couche-9--voie-a--thread-classique-la-pile-gelée-par-le-noyau)
- [7. Couche 9 — voie B : virtual thread (la pile sauvegardée sur le tas)](#7-couche-9--voie-b--virtual-thread-la-pile-sauvegardée-sur-le-tas)
- [8. Le chemin retour : comment chaque thread reprend quand les données arrivent](#8-le-chemin-retour--comment-chaque-thread-reprend-quand-les-données-arrivent)
- [9. Comparaison côte à côte](#9-comparaison-côte-à-côte)
- [10. Tableau récapitulatif — ce qui change à chaque couche](#10-tableau-récapitulatif--ce-qui-change-à-chaque-couche)

---

## 1. Le but de l'exercice

On va suivre **un seul appel HTTP** depuis votre code applicatif jusqu'au socket TCP, à travers **9 couches** logicielles. À chaque couche, on regardera **le pseudo-code exécuté** dans les deux scénarios :

- **Voie A** : l'appel se fait sur un **thread classique** (thread plateforme, modèle historique de Java).
- **Voie B** : l'appel se fait sur un **virtual thread** (modèle Loom, JDK 21+).

Le point clé qui sera révélé : **les couches 1 à 7 sont exécutées par exactement le même code** dans les deux cas. Le branchement entre les deux modèles se fait à **un endroit précis et unique** : la couche 8, `LockSupport.park()`. C'est là que tout se joue.

---

## 2. Le code source qu'on va suivre

Notre application appelle une API HTTP pour obtenir l'état d'expédition d'une commande :

```java
public class ShippingApi {

    private final HttpClient httpClient = HttpClient.newHttpClient();

    public Shipping track(Long orderId) {
        HttpRequest req = HttpRequest.newBuilder()
            .uri(URI.create("https://shipping.example.com/track/" + orderId))
            .build();

        // ⬇️ APPEL BLOQUANT : c'est ici qu'on attend la réponse réseau
        HttpResponse<String> resp = httpClient.send(req, HttpResponse.BodyHandlers.ofString());

        return parseShipping(resp.body());
    }
}
```

L'API distante répond en ~150 ms. Pendant ces 150 ms, le code va **descendre dans les couches internes de la JDK** et finir par attendre des octets sur un socket TCP. C'est ce trajet qu'on va dérouler.

---

## 3. Les couches traversées — vue d'ensemble

Voici toutes les couches qu'on va parcourir, du haut (votre code) jusqu'au bas (le noyau / la JVM) :

```
┌──────────────────────────────────────────────────────────────────────┐
│ COUCHE 1 — Votre code applicatif                                      │
│   Shipping s = shippingApi.track(orderId);                            │
├──────────────────────────────────────────────────────────────────────┤
│ COUCHE 2 — La méthode track() construit et envoie une requête HTTP    │
│   HttpResponse<String> r = httpClient.send(req, handler);             │
├──────────────────────────────────────────────────────────────────────┤
│ COUCHE 3 — HttpClient.send() : orchestre la connexion HTTP            │
│   sendRequestBytes(...);                                              │
│   return readResponse(connection);                                    │
├──────────────────────────────────────────────────────────────────────┤
│ COUCHE 4 — readResponse(...) : boucle de lecture de la réponse        │
│   while (!complete) { int n = connection.read(buf); ... }             │
├──────────────────────────────────────────────────────────────────────┤
│ COUCHE 5 — Connection.read() : délègue au socket                       │
│   return socketChannel.read(buf);                                     │
├──────────────────────────────────────────────────────────────────────┤
│ COUCHE 6 — Implémentation interne : NIO + Poller                       │
│   n = tryReadNonBlocking(buf);                                        │
│   if (n != WOULD_BLOCK) return n;                                     │
│   Poller.awaitReadable(fd);                                           │
│   return tryReadNonBlocking(buf);                                     │
├──────────────────────────────────────────────────────────────────────┤
│ COUCHE 7 — Poller.awaitReadable(fd)                                    │
│   poller.register(fd, currentThread);                                 │
│   LockSupport.park();                                                 │
│   poller.deregister(fd);                                              │
├──────────────────────────────────────────────────────────────────────┤
│ COUCHE 8 — LockSupport.park()    ◄──── LE BRANCHEMENT                 │
│   if (currentThread.isVirtual())  → couche 9-B                        │
│   else                            → couche 9-A                        │
├──────────────────────────────────────┬───────────────────────────────┤
│ COUCHE 9-A — Thread classique        │ COUCHE 9-B — Virtual thread    │
│ (voie "noyau")                       │ (voie "continuation")          │
│                                      │                                │
│ futex_wait → syscall                 │ Continuation.yield()           │
│ Le NOYAU gèle le thread système      │ (1) copie pile → heap          │
│                                      │ (2) déroule la pile native     │
│                                      │ (3) le carrier sort de run()   │
└──────────────────────────────────────┴───────────────────────────────┘
```

> 🔑 **Le point décisif** : les couches 1 à 7 contiennent **exactement le même code Java**, exécuté à l'identique. La JDK n'a pas deux versions de HttpClient, deux versions de Socket, deux versions de Poller. Il y a UN seul chemin de code. La différence se cache **uniquement à la couche 8**, dans le test `isVirtual()` de `LockSupport.park()`.

---

## Préambule : qu'est-ce qu'une stack frame ?

Avant de descendre dans les couches, fixons un concept qui va revenir partout dans la suite : la **stack frame** (frame de pile, ou simplement « frame »).

### La définition

Quand vous appelez une méthode en Java, le runtime réserve **un bloc contigu de mémoire** sur la **pile native** du thread courant. Ce bloc s'appelle **la frame de cette méthode**. Il contient tout ce dont la méthode a besoin pour s'exécuter et pour revenir à l'appelante quand elle aura fini :

| Contenu de la frame | À quoi ça sert |
|---|---|
| Les **paramètres** reçus par la méthode | les arguments d'entrée |
| Les **variables locales** déclarées dans la méthode | les `int`, `String`, références qu'on a définies |
| La **pile d'opérandes** (en JVM) | l'espace pour les calculs intermédiaires que produit le bytecode |
| L'**adresse de retour** | où sauter quand la méthode aura fini (= l'instruction suivante dans l'appelante) |
| Un lien vers la **frame de l'appelante** | pour pouvoir remonter la chaîne au besoin (stack trace, debug) |

### Visuellement

Quand une méthode `A()` appelle `B()` qui appelle `C()`, la pile native ressemble à ceci :

```
Pile native (croît vers le haut sur ce schéma) :

  ┌────────────────────────────┐  ◄── SP (stack pointer), un registre du CPU
  │   Frame de C                │      qui pointe sur le SOMMET de la pile
  │   ─────────                 │      = la frame de la méthode actuellement
  │     paramètres              │        en cours d'exécution
  │     variables locales       │
  │     pile d'opérandes        │
  │     adresse de retour ──────┼──┐   pointe vers la ligne suivante
  ├────────────────────────────┤  │   dans la méthode appelante (B)
  │   Frame de B                │  │
  │   ─────────                 │  │
  │     ...                     │  │
  │     adresse de retour ──────┼──┤   pointe vers la ligne suivante
  ├────────────────────────────┤  │   dans A
  │   Frame de A                │  │
  │   ─────────                 │  │
  │     ...                     │  │
  │     adresse de retour ──────┼──┘   pointe vers la ligne suivante
  ├────────────────────────────┤      dans main
  │   Frame de main()           │
  └────────────────────────────┘  ◄── bas de pile
```

### Comment SP évolue pendant l'exécution

Le **stack pointer (SP)** est un registre du CPU qui pointe en permanence sur le sommet courant de la pile.

- Quand `C` **appelle** une nouvelle méthode `D` :
  1. Une nouvelle frame pour `D` est **empilée par-dessus** → SP avance vers le haut.
  2. Le CPU exécute le code de `D` (SP désigne maintenant la frame de `D`).

- Quand `D` **retourne** :
  1. Sa frame est **dépilée** → SP recule vers le bas.
  2. Le CPU saute à l'adresse de retour stockée dans la frame de `D` (donc la ligne suivante dans `C`).

Donc une exécution normale, c'est essentiellement : SP qui avance (chaque appel de méthode), puis qui recule (chaque retour). De façon très ordonnée.

### Pourquoi c'est important pour notre histoire

Quand notre code descend successivement dans `getOrder → track → send → readResponse → ... → yield`, **chacune de ces méthodes empile sa propre frame** sur la pile native du thread courant. Au moment précis du `yield()`, la pile native contient toutes ces frames superposées les unes sur les autres :

```
┌──────────────────────────┐ ◄── SP (yield est la méthode en cours)
│ Frame de yield()           │
│ Frame de park()            │
│ Frame de awaitReadable()   │
│ Frame de SocketChannel.read│
│ Frame de Connection.read   │      Toutes ces frames ensemble,
│ Frame de readResponse()    │      c'est l'ÉTAT D'EXÉCUTION du
│ Frame de HttpClient.send() │      virtual thread.
│ Frame de track()           │
│ Frame de getOrder()        │
│ Frame de run()             │
│ Frame de scheduler loop    │
└──────────────────────────┘
```

**Sauvegarder l'état d'exécution d'un virtual thread, c'est précisément sauvegarder toutes ses frames.** Quand on dit que `yield()` « copie les frames vers le heap », on parle littéralement de copier ces blocs de mémoire un par un dans un objet `StackChunk` alloué dans le heap Java.

Avec cette image en tête, la suite va devenir beaucoup plus concrète.

---

## 4. Couches 1 à 7 : exécution IDENTIQUE pour les deux types de thread

On déroule ces 7 couches **une seule fois** — puisqu'elles sont communes aux deux scénarios.

### Couche 1 — Votre code applicatif

```java
Shipping s = shippingApi.track(orderId);
```

Le thread courant (peu importe son type : classique ou virtual) entre dans la méthode `track()`. À ce stade, il n'y a aucune différence visible — c'est juste un appel de méthode Java.

### Couche 2 — `shippingApi.track(orderId)`

```java
// Pseudo-code de track()
Shipping track(Long orderId) {
    HttpRequest req = buildRequest(orderId);
    HttpResponse<String> resp = httpClient.send(req, BodyHandlers.ofString());
    return parseShipping(resp.body());
}
```

Le thread entre dans `httpClient.send(...)`. Aucune différence entre les deux types de thread à ce niveau.

### Couche 3 — `HttpClient.send(...)`

Implémentation interne (simplifiée) :

```java
// Pseudo-code de HttpClient.send()
HttpResponse<String> send(HttpRequest req, BodyHandler<String> handler) {
    Connection connection = getOrCreateConnection(req.uri());

    // Envoyer les octets de la requête HTTP sur le socket
    writeRequestBytes(connection, req);

    // Lire les octets de la réponse — c'est l'opération qui va attendre
    return readResponse(connection, handler);
}
```

Le thread plonge dans `readResponse(...)`. Toujours pas de différence.

### Couche 4 — `readResponse(...)` : boucle de lecture

```java
// Pseudo-code de readResponse()
HttpResponse<String> readResponse(Connection connection, BodyHandler<String> handler) {
    ByteBuffer buffer = ByteBuffer.allocate(8192);
    StringBuilder result = new StringBuilder();
    boolean responseComplete = false;

    while (!responseComplete) {
        int n = connection.read(buffer);     // ← peut être obligé d'attendre

        if (n == -1) break;                  // fin du flux
        if (n > 0) {
            result.append(decode(buffer, n));
            responseComplete = isResponseComplete(result);
        }
        buffer.clear();
    }

    return buildResponse(result.toString(), handler);
}
```

C'est ici qu'on commence à voir l'attente : `connection.read(buffer)` va appeler le socket et **attendre** que des octets arrivent. Mais on n'est toujours pas dans une couche où le comportement diffère.

### Couche 5 — `connection.read(buffer)`

```java
// Pseudo-code de Connection.read()
int read(ByteBuffer buffer) {
    // Délègue au SocketChannel sous-jacent
    return this.socketChannel.read(buffer);
}
```

`SocketChannel` est l'API NIO standard. C'est la même classe pour tous les types de thread.

### Couche 6 — Le socket essaie une lecture non-bloquante, sinon délègue au Poller

C'est ici que la mécanique « test → attente » que tu avais devinée se trouve. Le socket interne est **toujours en mode non-bloquant** depuis JDK 13+ (réimplémentation des Socket via `NioSocketImpl`, [JEP 353](https://openjdk.org/jeps/353)). Le pseudo-code interne :

```java
// Pseudo-code de SocketChannel.read() (version simplifiée)
int read(ByteBuffer buffer) {
    while (true) {
        // 1. Tentative de lecture IMMÉDIATE, qui ne bloque jamais.
        //    Si des données sont disponibles, on les lit. Sinon, on retourne WOULD_BLOCK.
        int n = tryReadNonBlocking(buffer);

        if (n != WOULD_BLOCK) {
            return n;       // ✅ des données étaient prêtes (ou bien fin de flux)
        }

        // 2. Pas de données disponibles → on demande à être prévenu quand
        //    le socket en aura. C'est le rôle du Poller.
        Poller.awaitReadable(this.fileDescriptor);

        // 3. Quand awaitReadable() revient, c'est qu'on a été notifié.
        //    On reboucle pour retenter tryReadNonBlocking().
    }
}
```

**Toujours pas de différence entre thread classique et virtual thread** : ce code est exactement le même.

### Couche 7 — `Poller.awaitReadable(fd)`

Le poller central de la JDK gère un seul `epoll` (sous Linux) pour tous les sockets de tous les threads.

```java
// Pseudo-code de Poller.awaitReadable()
void awaitReadable(FileDescriptor fd) {
    // 1. S'enregistrer auprès du poller central (epoll sous Linux) :
    //    "epoll, préviens-moi quand ce fd aura des données à lire,
    //     et quand ça arrivera, réveille CE thread précisément."
    poller.register(fd, Thread.currentThread());

    // 2. Mettre le thread courant en pause.
    //    C'est l'opération qui va se comporter différemment selon le type de thread.
    LockSupport.park();

    // 3. Quand park() revient, c'est qu'on a été réveillé par le poller.
    //    Le fd est (probablement) prêt.
    poller.deregister(fd);
}
```

Tout converge vers `LockSupport.park()`. Et c'est là, à la couche 8, que les deux scénarios divergent enfin.

---

## 5. Couche 8 : le branchement — `LockSupport.park()`

Voici la couche où tout se joue. Le **même** appel à `LockSupport.park()`, mais un comportement complètement différent selon le type du thread courant :

```java
// Pseudo-code de LockSupport.park()
void park() {
    Thread current = Thread.currentThread();

    if (current.isVirtual()) {
        // ═══════════════════════════════════════
        // VOIE B : virtual thread
        // ═══════════════════════════════════════
        // On ne va PAS faire d'appel système bloquant.
        // À la place : la JVM va "ranger" le virtual thread
        // et libérer le carrier qui l'exécute.
        Continuation.yield(SCHEDULER_SCOPE);

        // Note : ce yield() ne retournera ici que plus tard,
        // quand le virtual thread sera remonté sur un carrier.

    } else {
        // ═══════════════════════════════════════
        // VOIE A : thread classique (plateforme)
        // ═══════════════════════════════════════
        // On fait un vrai appel système.
        // Le NOYAU va geler ce thread OS jusqu'à un unpark().
        nativeBlockingPark();   // → futex_wait syscall sous Linux
    }
}
```

À partir d'ici, on déroule deux pseudo-codes en parallèle. Suivons chacun.

---

## 6. Couche 9 — voie A : thread classique (la pile gelée par le noyau)

```java
// Pseudo-code de nativeBlockingPark() — appelé sur thread classique
void nativeBlockingPark() {
    // C'est un intrinsic JVM, qui descend en code natif :
    //   pthread_cond_wait()  ou  futex(FUTEX_WAIT, ...)
    //
    // Effet côté noyau :
    syscall(FUTEX_WAIT, &this.parkBlocker, currentValue, NO_TIMEOUT);
}
```

### Ce que fait le noyau

```
1. Le thread fait le syscall futex_wait(&parkBlocker, ...).
2. Le noyau ajoute le thread à la file d'attente de ce futex.
3. Le noyau change l'état du thread :  TASK_RUNNING  →  TASK_INTERRUPTIBLE
   (le thread est désormais "endormi", il n'est plus dans la file d'exécution
    du scheduler du noyau)
4. Le noyau ordonnance un autre thread sur le cœur CPU libéré.
5. Le thread original est GELÉ.
```

### État de la pile pendant l'attente

```
Pile native du thread classique (≈ 1 Mo réservé sur l'OS) :
┌──────────────────────────────────────────────────┐
│ futex_wait()                  ◄── gelé ici        │
│   ↑ nativeBlockingPark()                          │
│     ↑ LockSupport.park()                          │
│       ↑ Poller.awaitReadable()                    │
│         ↑ SocketChannel.read()                    │
│           ↑ Connection.read()                     │
│             ↑ readResponse()                      │
│               ↑ HttpClient.send()                 │
│                 ↑ ShippingApi.track()             │
│                   ↑ getOrder()                    │
│                     ↑ Tomcat thread pool worker   │
└──────────────────────────────────────────────────┘

→ La pile occupe ~1 Mo de mémoire pour rien (le thread ne tourne pas).
→ Le thread occupe 1 place du pool Tomcat sans servir personne.
→ Cette pile RESTE TELLE QUELLE jusqu'au réveil.
```

**Aucun autre code ne peut s'exécuter sur ce thread tant que le noyau ne le réveille pas.** Le thread est, pour ainsi dire, congelé en l'état.

---

## 7. Couche 9 — voie B : virtual thread (la pile sauvegardée sur le tas)

### D'abord : où en est le carrier ?

Avant le `yield()`, le carrier exécutait le code du virtual thread. Sa pile native ressemble à ceci :

```
Pile native du Carrier-3 (un thread plateforme du pool des carriers) :
┌──────────────────────────────────────────────────┐
│ Continuation.yield()          ◄── on est ici      │
│   ↑ LockSupport.park()                            │
│     ↑ Poller.awaitReadable()                      │
│       ↑ SocketChannel.read()                      │
│         ↑ Connection.read()                       │
│           ↑ readResponse()                        │
│             ↑ HttpClient.send()                   │
│               ↑ ShippingApi.track()               │
│                 ↑ getOrder()                      │
│                   ↑ vt.continuation.run()         │  ← le point d'entrée
│                     ↑ carrierSchedulerLoop()      │
└──────────────────────────────────────────────────┘
```

Toutes ces frames du milieu (depuis `getOrder` jusqu'à `yield()`) appartiennent **logiquement au virtual thread VT-A**. Elles sont juste physiquement posées sur la pile native du carrier.

### Le pseudo-code de `Continuation.yield()`

```java
// Pseudo-code de Continuation.yield() — exécuté par le carrier sur lui-même
void yield() {

    // ┌────────────────────────────────────────────────────────────┐
    // │ ÉTAPE 1 — Capturer (geler) les frames du virtual thread    │
    // └────────────────────────────────────────────────────────────┘
    // Identifier les frames entre le point d'entrée (run()) et l'appel
    // actuel (yield()). Ce sont les frames qui appartiennent à VT-A.
    StackFrame[] vtFrames = scanFramesBetween(
        bottom = vt.continuation.runEntryPoint,
        top    = currentStackPointer
    );

    // Copier ces frames depuis la pile NATIVE du carrier vers un objet
    // alloué sur le HEAP Java (une StackChunk).
    StackChunk savedStack = allocateOnHeap(vtFrames.size());
    for (StackFrame frame : vtFrames) {
        savedStack.copyFrom(frame);
    }

    // Rattacher cette pile sauvegardée au virtual thread.
    currentVirtualThread.savedStack = savedStack;
    currentVirtualThread.state = UNMOUNTED;   // marqué "démonté"

    // ┌────────────────────────────────────────────────────────────┐
    // │ ÉTAPE 2 — Dérouler la pile native du carrier               │
    // └────────────────────────────────────────────────────────────┘
    // Faire que Continuation.run() RETOURNE, comme si VT-A venait de
    // terminer son exécution. Techniquement, on remet le stack pointer
    // du carrier au niveau où run() avait été appelé.
    unwindNativeStackTo(vt.continuation.runEntryPoint);

    // ┌────────────────────────────────────────────────────────────┐
    // │ ÉTAPE 3 — Le contrôle revient à la boucle du scheduler     │
    // └────────────────────────────────────────────────────────────┘
    // À partir d'ici, le carrier n'est plus dans le code de VT-A.
    // Il est ressorti de vt.continuation.run().
    // → Il revient dans sa boucle carrierSchedulerLoop()
    //   → reboucle, prend un autre virtual thread VT-B → run(VT-B).
}
```

### Visuellement, la pile du carrier avant et après le yield

```
AVANT yield() :                              APRÈS yield() :

Pile native du Carrier-3 :                  Pile native du Carrier-3 :
┌────────────────────────────────┐          ┌────────────────────────────────┐
│ Continuation.yield()             │          │ (vide ces frames-ci)             │
│   ↑ LockSupport.park()           │          │                                  │
│     ↑ Poller.awaitReadable()     │          │                                  │
│       ↑ SocketChannel.read()     │   ───►   │                                  │
│         ↑ Connection.read()      │          │                                  │
│           ↑ readResponse()       │          │                                  │
│             ↑ HttpClient.send()  │          │                                  │
│               ↑ track()          │          │                                  │
│                 ↑ getOrder()     │          │                                  │
│                   ↑ run(VT-A)    │          │ ↑ run(VT-B) ◄── monte un autre VT │
│                     ↑ loop()     │          │   ↑ carrierSchedulerLoop()       │
└────────────────────────────────┘          └────────────────────────────────┘

                                                Heap Java :
                                                ┌────────────────────────────────┐
                                                │ VT-A (état "UNMOUNTED")          │
                                                │   savedStack : StackChunk         │
                                                │   [ yield, park, awaitReadable,  │
                                                │     SocketChannel.read,           │
                                                │     Connection.read, readResp,    │
                                                │     send, track, getOrder ]       │
                                                └────────────────────────────────┘
```

### Mais comment, techniquement, `run()` peut-il « retourner » sans que les méthodes intermédiaires ne le fassent ?

C'est la vraie question. Le pseudo-code de `yield()` dit *« déroule la pile native »* et *« fait que `run()` retourne »*, mais qu'est-ce que ça veut dire **concrètement** ? Comment le carrier passe-t-il de « tout en haut, dans `yield()` » à « tout en bas, dans `carrierSchedulerLoop()` », sans qu'aucune des méthodes intermédiaires (`yield`, `park`, `awaitReadable`, `read`, `send`, `track`, `getOrder`, `run`) ne fasse de `return` normal ?

La réponse tient à **deux registres du CPU** que la JVM peut modifier directement :

- **SP** (stack pointer) — qu'on a vu dans le préambule : pointe sur le sommet courant de la pile.
- **PC** (program counter, aussi appelé instruction pointer) — pointe sur **la prochaine instruction** que le CPU va exécuter.

Modifier ces deux registres, **c'est littéralement « téléporter » le thread** : on lui dit *« à partir de maintenant, ta pile s'arrête ici, et ton prochain pas, c'est cette instruction-là »*.

#### Les coordonnées sauvegardées au moment du `run()`

Quand le carrier était dans `carrierSchedulerLoop()` et qu'il a appelé `vt.continuation.run()`, la machinerie de `run()` a, **avant** de commencer à exécuter le code du virtual thread, mémorisé **deux valeurs critiques** :

```java
void run() {
    // ─── AVANT d'exécuter le code du virtual thread, on note les
    //     "coordonnées de retour" vers le monde du carrier :
    vt.entrySP = CPU.SP;
    //   valeur actuelle de SP = juste au-dessus de la frame de
    //   carrierSchedulerLoop()
    //   → c'est l'endroit où on voudra revenir si on doit ressortir
    //     prématurément.

    vt.entryPC = adresseDeLaLigneApresRunDansCarrierSchedulerLoop;
    //   adresse de retour normale d'un appel à run()
    //   → c'est l'instruction à exécuter pour reprendre la boucle.

    // ─── PUIS on commence à exécuter le code du virtual thread ───
    executeVTCode();
}
```

Ce sont **les coordonnées du monde du carrier** — un bookmark qui dit *« en cas de yield, voici où je veux revenir »*.

#### Ce que `yield()` fait, concrètement, avec ces coordonnées

Après avoir copié les frames du virtual thread sur le heap (étape 1 du pseudo-code précédent), `yield()` exécute **deux instructions** au niveau natif (en code C++ du runtime HotSpot) :

```c++
// Pseudo-code C++ — implémentation bas niveau de yield()
void yield_low_level() {
    // (les frames du VT ont déjà été copiées sur le heap)

    // ┌────────────────────────────────────────────────────────────────┐
    // │ INSTRUCTION 1 : remettre SP à sa valeur d'entrée                │
    // └────────────────────────────────────────────────────────────────┘
    CPU.SP = vt.entrySP;
    //
    // Effet : toutes les frames empilées au-dessus de entrySP
    //         (yield, park, awaitReadable, read, send, track, getOrder, run)
    //         sont logiquement "désallouées" EN UNE SEULE INSTRUCTION.
    //         Elles disparaissent du sommet de la pile native.
    //         (Leur mémoire est libre — elle pourra être réutilisée par
    //          la prochaine frame qu'on y empilera.)

    // ┌────────────────────────────────────────────────────────────────┐
    // │ INSTRUCTION 2 : remettre PC à l'adresse de retour                │
    // └────────────────────────────────────────────────────────────────┘
    CPU.PC = vt.entryPC;
    //
    // Effet : la prochaine instruction qu'exécutera le CPU est celle
    //         qui se trouve JUSTE APRÈS vt.continuation.run() dans
    //         le code de carrierSchedulerLoop().
    //         Du point de vue du carrier, c'est exactement comme si
    //         run() venait de retourner normalement.
}
```

Voilà. **Deux assignations de registres CPU.** Pas besoin de remonter les méthodes intermédiaires une par une — on les **saute toutes en une seule opération**.

#### Visuellement, l'avant/après au niveau de SP

```
JUSTE AVANT la manipulation                JUSTE APRÈS la manipulation
(yield() s'exécute encore) :               (yield n'existe plus !) :

  ┌──────────────────────────┐               ┌──────────────────────────┐
  │ Frame de yield()           │ ◄── SP        │ (mémoire libre,           │
  │ Frame de park()            │               │  désallouée d'un coup     │
  │ Frame de awaitReadable()   │               │  par la baisse de SP)     │
  │ Frame de SocketChannel.read│               │                           │
  │ Frame de Connection.read   │               │                           │
  │ Frame de readResponse      │     ───►      │                           │
  │ Frame de HttpClient.send   │               │                           │
  │ Frame de track             │               │                           │
  │ Frame de getOrder          │               │                           │
  │ Frame de run               │               │                           │
  ├──────────────────────────┤               ├──────────────────────────┤
  │ Frame de scheduler loop    │               │ Frame de scheduler loop   │ ◄── SP
  │  ↑                         │               │  ↑                        │
  │  c'est ici qu'on            │               │  PC pointe maintenant     │
  │  reviendra — c'est la       │               │  sur l'instruction        │
  │  valeur de entrySP          │               │  juste après run()        │
  └──────────────────────────┘               └──────────────────────────┘
```

L'effet, du point de vue du carrier : il était en train d'exécuter `yield()`, et à **l'instruction suivante** (parce qu'on a modifié SP et PC) il se retrouve dans `carrierSchedulerLoop()`, comme si `run()` venait de retourner.

#### Pourquoi le code Java ne voit aucune anomalie

Du côté du code Java compilé, **tout se passe normalement** : la boucle scheduler voit son appel à `run()` retourner, et continue son cours :

```java
void carrierSchedulerLoop() {
    while (true) {
        VirtualThread vt = scheduler.takeNextReadyVirtualThread();
        vt.continuation.run();
        // ← APRÈS la manipulation SP/PC de yield(), le CPU exécute ICI.
        //   Pour le carrier, run() vient juste de retourner. Point.

        // ↓ Le while continue normalement : on retourne 
        //   chercher le prochain virtual thread prêt.
    }
}
```

Le carrier **ne sait pas, et n'a pas besoin de savoir**, que `run()` est revenu par une mécanique de bas niveau (manipulation des registres) plutôt que par un `return` Java classique. Sa boucle continue tout simplement. C'est l'élégance du mécanisme : aucun code applicatif n'a besoin d'être adapté.

#### Pourquoi seule la JVM peut faire ça (et pas l'OS pour un thread classique)

Cette manipulation est **l'opération précise que l'OS ne peut pas exposer** pour un thread classique. Pour pouvoir « téléporter » un thread en bougeant SP et PC, il faut **trois capacités** :

1. **Connaître la structure des frames** sur la pile (où elles commencent, où sont les adresses de retour, quelles variables locales elles contiennent). → La JVM **connaît parfaitement** la structure des frames Java qu'elle a elle-même générées via le JIT/interpréteur. Le noyau, pour un thread plateforme, ne connaît pas cette structure — il voit juste « une zone mémoire ».

2. **Avoir le droit d'écrire dans les registres CPU SP et PC**. → La machinerie de `yield()` est implémentée en **code natif** (C++) dans HotSpot, qui a ce droit. Le code Java pur ne peut pas toucher aux registres.

3. **Pouvoir sauvegarder les frames ailleurs** avant de les « écraser » en bougeant SP. → La JVM a son heap, où elle alloue une `StackChunk` pour y copier les frames.

Pour un thread classique sous Linux, la pile native est gérée par le noyau et la libc. **Aucune API ne permet à une application de dire « copie ma pile sur le heap, déplace SP en bas, et change PC à un endroit arbitraire »**. Le thread est lié à sa pile, et la pile est un bloc indivisible géré hors de votre portée.

> **C'est cette capacité — manipuler SP et PC après avoir mis les frames en sécurité sur le heap — qui est tout l'enjeu technique de Loom.** C'est elle qui permet de « rendre » le carrier à sa boucle au moment où le virtual thread attend, sans que rien dans le code Java n'ait besoin d'être au courant.

---

### En résumé pour la voie B

1. La JVM a **copié les frames de VT-A** depuis la pile native du carrier vers un objet sur le heap.
2. Elle a **déroulé** la pile native du carrier — `run()` a "retourné" même si le travail de VT-A n'est pas fini.
3. Le carrier est de retour dans `carrierSchedulerLoop()`, **libre** d'exécuter un autre virtual thread.
4. VT-A est en sécurité sur le heap, en attente d'être réveillé par le poller.

**Le carrier n'a pas été gelé. C'est `run()` qui a fait semblant d'avoir fini.** La ressource chère (le thread OS) est rendue disponible immédiatement.

---

## 8. Le chemin retour : comment chaque thread reprend quand les données arrivent

À un moment, le serveur distant répond et des octets arrivent sur le socket. Le noyau notifie epoll. Le poller central de la JDK détecte que le fd est prêt. Et là, la suite diffère selon le type de thread enregistré.

### Voie A — reprise d'un thread classique

```java
// Le poller a vu que le fd est prêt → il réveille le thread enregistré
void onSocketReady_classicThread(Thread blockedThread) {
    // unpark() = appeler futex_wake() côté noyau
    LockSupport.unpark(blockedThread);
}

// Côté noyau :
//   futex_wake() → le thread sort de la file d'attente du futex
//                → le thread passe TASK_INTERRUPTIBLE → TASK_RUNNING
//                → il est replacé dans la file d'exécution du scheduler
//                → tôt ou tard, un cœur CPU se libère et l'exécute
//                → futex_wait() retourne dans le thread
//                → nativeBlockingPark() retourne
//                → LockSupport.park() retourne
//                → Poller.awaitReadable() retourne
//                → on reboucle dans SocketChannel.read() qui retente tryReadNonBlocking
//                → cette fois des données sont là, le read retourne
//                → tout remonte jusqu'à votre code applicatif
```

Note : pendant tout ce temps, **la pile du thread classique n'a jamais bougé**. Le thread reprend exactement là où il s'était endormi.

### Voie B — reprise d'un virtual thread

```java
// Le poller a vu que le fd est prêt → il "déparque" le virtual thread
void onSocketReady_virtualThread(VirtualThread vt) {
    // Remettre VT-A dans la file des virtual threads prêts à s'exécuter
    scheduler.submit(vt);
}

// Dans la carrierSchedulerLoop() de N'IMPORTE quel carrier libre :
void carrierSchedulerLoop() {
    while (true) {
        VirtualThread vt = scheduler.takeNextReadyVirtualThread();
        //                  ↑ récupère VT-A (entre autres)

        vt.continuation.run();   // ← MONTE VT-A sur ce carrier
        //         ↑
        //    Cette fois, run() ne part PAS de zéro :
        //    (1) il alloue une zone de la pile native du carrier
        //    (2) il COPIE la StackChunk sauvegardée
        //        (depuis le heap) DANS cette zone de pile native
        //    (3) il "saute" exactement après le yield() précédent
        //        → comme si yield() venait de retourner

        // À partir d'ici, l'exécution reprend exactement où elle s'était arrêtée :
        //   yield() retourne
        //   → park() retourne
        //   → awaitReadable() retourne
        //   → SocketChannel.read() reboucle et retente tryReadNonBlocking
        //   → des données sont là, on retourne
        //   → Connection.read() retourne
        //   → readResponse() poursuit
        //   → HttpClient.send() retourne avec la HttpResponse
        //   → track() retourne avec le Shipping
        //   → votre code applicatif continue
    }
}
```

Point important : **le carrier qui reprend VT-A n'est pas forcément celui qui l'avait démonté**. Ça n'a pas d'importance — la pile a été sauvegardée, puis restaurée sur la pile native du nouveau carrier, et le code reprend exactement où il était. Le code Java n'a aucun moyen de savoir qu'il a changé de carrier.

---

## 9. Comparaison côte à côte

Vue synthétique des deux trajets, du début à la fin :

```
                       VOIE A (thread classique)        VOIE B (virtual thread)
                       ════════════════════════         ══════════════════════════

  Couche 1-7  ─────►   exécutées telles quelles    │   exécutées telles quelles
                       (code de la JDK identique)   │   (même code, même chemin)

  Couche 8  ─────►   LockSupport.park()           │   LockSupport.park()
                       │                            │     │
                       │ current.isVirtual() = false│     │ current.isVirtual() = true
                       ▼                            │     ▼
                       nativeBlockingPark()         │     Continuation.yield()
                       │                            │     │
                       ▼                            │     ▼
  Couche 9  ─────►   syscall futex_wait()         │   (1) copie pile → heap
                       │                            │   (2) déroule pile native
                       ▼                            │   (3) run() retourne
                       Le noyau :                   │
                        • marque le thread          │   Le carrier :
                          TASK_INTERRUPTIBLE         │    • sort de run()
                        • le retire de la file      │    • revient dans
                          d'exécution                │      carrierSchedulerLoop()
                        • le thread est gelé        │    • prend un autre VT
                                                    │      → continue à travailler

   Pendant l'attente :
                       Thread system : OCCUPÉ        │   Thread system : LIBRE
                       (parqué, 1 Mo de stack         │   (a déjà été réutilisé pour
                       réservée, place du pool       │    d'autres virtual threads)
                       Tomcat immobilisée)           │   VT-A : ~quelques centaines
                                                     │   d'octets sur le heap

   Quand les données arrivent (le poller détecte la disponibilité du fd) :

                       LockSupport.unpark()         │   scheduler.submit(VT-A)
                       → futex_wake() syscall       │   → VT-A remis dans la file
                       → noyau réveille le thread   │     des VTs prêts
                       → thread reprend EXACTEMENT  │   → un carrier libre le prend
                         où il était (la pile        │   → copie la pile sauvegardée
                         native est intacte)         │     du heap vers sa pile native
                                                     │   → reprend EXACTEMENT après
                                                     │     le yield()

   Reprise de l'exécution :
                       tryReadNonBlocking() → ✅      │   tryReadNonBlocking() → ✅
                       → read() retourne             │   → read() retourne
                       → readResponse() continue      │   → readResponse() continue
                       → HttpClient.send() retourne   │   → HttpClient.send() retourne
                       → track() retourne le Shipping │   → track() retourne le Shipping
```

Du point de vue de **votre code applicatif**, les deux exécutions sont **indistinguables**. La méthode `track()` a duré 150 ms dans les deux cas. Le code n'a aucun moyen de savoir s'il a tourné sur un thread classique ou virtual. Les exceptions, les stack traces, les `try/catch`, le code séquentiel — tout se comporte pareil.

La différence est **uniquement** au niveau de **la ressource thread système** :
- En voie A : 1 thread OS immobilisé pendant 150 ms.
- En voie B : 0 thread OS immobilisé — le carrier qui aurait pu être immobilisé a en fait servi des dizaines d'autres requêtes pendant ce temps.

---

## 10. Tableau récapitulatif — ce qui change à chaque couche

| Couche | Code exécuté | Différence entre A et B ? |
|---|---|---|
| 1 — Votre code applicatif | `shippingApi.track(orderId)` | Aucune |
| 2 — `track()` construit la requête | `httpClient.send(...)` | Aucune |
| 3 — `HttpClient.send()` | orchestre connexion + écriture + lecture | Aucune |
| 4 — `readResponse(...)` | boucle `while (!complete) read()` | Aucune |
| 5 — `Connection.read()` | délègue à `socketChannel.read()` | Aucune |
| 6 — `SocketChannel.read()` | tente non-bloquant, sinon `Poller.awaitReadable()` | Aucune |
| 7 — `Poller.awaitReadable()` | enregistre fd + `LockSupport.park()` | Aucune |
| **8 — `LockSupport.park()`** | `if (current.isVirtual()) ... else ...` | **⬅ Le branchement** |
| 9-A — `nativeBlockingPark()` | syscall `futex_wait` → noyau gèle le thread | Voie classique uniquement |
| 9-B — `Continuation.yield()` | copie pile → heap, déroule pile native, libère le carrier | Voie virtual uniquement |

**Trois conclusions à retenir** :

1. **Les couches 1 à 7 sont strictement identiques** dans les deux modèles. La JDK n'a pas dupliqué `HttpClient`, `SocketChannel`, `Poller`, etc. C'est le même code Java qui s'exécute.

2. **Le branchement est unique et précis** : il se trouve dans `LockSupport.park()`, dans le test `if (current.isVirtual())`. Ce test décide entre un appel système bloquant (qui gèle le thread OS) et un appel à `Continuation.yield()` (qui sauvegarde l'état du virtual thread et libère le carrier).

3. **La JVM peut faire `Continuation.yield()`, l'OS seul ne peut pas faire l'équivalent pour un thread classique.** C'est cette **différence de capacité** — sauvegarder-et-dérouler la pile d'exécution — qui est tout l'enjeu de Loom. La JVM contrôle sa propre représentation des piles Java et peut les manipuler ; l'OS, lui, ne sait pas démonter la pile native d'un thread plateforme.

---

> 💬 **Prochaine itération possible** : on pourrait approfondir, dans une version ultérieure, le mécanisme exact de copie des frames (la classe `StackChunk`, comment la JVM identifie quelles frames appartiennent au virtual thread), ou le fonctionnement détaillé du `Poller` (combien il y en a, comment ils sont coordonnés, le rôle du thread d'`epoll_wait`). Dis-moi vers où tu veux pousser.
