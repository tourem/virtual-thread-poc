# Go vs Java Virtual Threads : comment chacun résout le problème d'attente des threads OS

> Go a résolu le problème d'attente des threads OS dès 2009, avec un modèle qui a évolué jusqu'à devenir le **GPM scheduler** + **netpoller** + **préemption asynchrone**. Java l'a résolu 14 ans plus tard (JDK 21, 2023) avec les **virtual threads**, en réutilisant des mécanismes étonnamment proches. Cet article décortique pas à pas comment chacun fonctionne, ce qu'ils ont en commun et où ils divergent. Basé exclusivement sur les sources officielles : *Scalable Go Scheduler Design Doc* de Dmitry Vyukov, *Proposal 24543* d'Austin Clements, code source `runtime/netpoll.go`, JEP 444, JEP 491.

## Table des matières

- [1. Le problème commun à résoudre](#1-le-problème-commun-à-résoudre)
- [2. La timeline historique](#2-la-timeline-historique)
- [3. Go pas à pas : du modèle initial au GPM moderne](#3-go-pas-à-pas--du-modèle-initial-au-gpm-moderne)
- [4. Java Virtual Threads pas à pas : le rattrapage de 2023](#4-java-virtual-threads-pas-à-pas--le-rattrapage-de-2023)
- [5. Comparaison terme à terme](#5-comparaison-terme-à-terme)
- [6. Le scénario clé : que se passe-t-il quand on bloque sur du réseau ?](#6-le-scénario-clé--que-se-passe-t-il-quand-on-bloque-sur-du-réseau-)
- [7. Les vraies différences techniques](#7-les-vraies-différences-techniques)
- [8. Qui le fait "mieux" ?](#8-qui-le-fait-mieux-)
- [9. Ce qu'il faut retenir](#9-ce-quil-faut-retenir)
- [10. Sources officielles](#10-sources-officielles)

---

## 1. Le problème commun à résoudre

Les deux langages s'attaquent à la **même limitation fondamentale** des threads système (OS threads) :

**Le coût d'un thread OS** :
- ~1 à 2 Mo de pile native allouée à la création
- Création nécessite un syscall (`clone()` sur Linux, `CreateThread()` sur Windows)
- Le scheduler du noyau gère sa vie — coûteux à chaque commutation de contexte
- Limite pratique : quelques milliers de threads par process avant épuisement de la mémoire

**Le problème central pour les apps I/O-bound** :
Un thread qui attend une I/O (lecture socket, requête BDD, attente fichier) est **complètement gaspillé** : il occupe sa mémoire, occupe un slot dans la table du scheduler, mais ne fait rien. Pendant ce temps, le CPU pourrait servir d'autres requêtes.

Le serveur classique "1 thread par requête" s'effondre à quelques milliers de connexions parce que chaque connexion consomme un thread qui passe l'essentiel de son temps à attendre.

**La solution commune** : multiplexer plein de tâches légères sur un petit nombre de threads OS. Tâche qui attend → on libère le thread OS, on lui donne une autre tâche à exécuter.

Go et Java ont trouvé cette solution, mais à 14 ans d'écart.

---

## 2. La timeline historique

```
1986  Erlang processes (BEAM)         ← premier modèle production de "lightweight threads"
2009  Go goroutines (Go 1.0)          ← modèle naïf, scheduler basique
2013  Go GPM (Go 1.1, Vyukov)         ← le scheduler moderne arrive
2020  Go préemption asynchrone (1.14) ← peut interrompre une boucle CPU
2023  Java virtual threads (JDK 21, JEP 444)  ← Java rattrape
2025  Java JEP 491 (synchronized fix) ← Java corrige le dernier gros défaut
```

Constat important : **Go a eu 14 ans pour mûrir son modèle** avant l'arrivée des virtual threads Java. Beaucoup des "bonnes pratiques" et "défis" qu'on découvre côté Java en 2025 (pinning, fairness, préemption) sont des problèmes que Go a résolus il y a 5-15 ans.

---

## 3. Go pas à pas : du modèle initial au GPM moderne

### 3.1 Le modèle initial (Go 1.0, 2009)

À ses débuts, Go avait un scheduler très simple :

```
┌─────────────────────────────────────────────────────┐
│             GLOBAL RUN QUEUE                          │
│   [G1] [G2] [G3] [G4] [G5] ... [Gn]                  │
│   (file unique, protégée par un mutex global)         │
└─────────────────────────────────────────────────────┘
        ↑                ↑                ↑
        │ acquiert mutex │                │
   ┌────┴────┐      ┌────┴────┐      ┌────┴────┐
   │  M1     │      │  M2     │      │  M3     │
   │(OS thrd)│      │(OS thrd)│      │(OS thrd)│
   └─────────┘      └─────────┘      └─────────┘
```

**Les problèmes** (documentés par Dmitry Vyukov dans *Scalable Go Scheduler Design Doc*, 2012) :

1. **Contention sur le mutex global** : chaque création/réveil/replanification de goroutine demandait le mutex. Vyukov a mesuré que **14 % du CPU d'un programme Go partait dans la contention sur ce mutex**.

2. **Mauvaise localité de cache** : une goroutine qui réveillait une autre goroutine (sender → receiver d'un channel) ne pouvait pas la garder sur le même M. Le mutex global imposait une remise dans la queue globale, donc une exécution potentiellement sur un autre cœur, donc perte de cache CPU.

3. **Aucune isolation** : tous les M se battaient sur les mêmes données partagées.

### 3.2 L'évolution vers GPM (Go 1.1, 2013)

Vyukov introduit le composant **P** (Processor / Logical Processor) pour résoudre ces problèmes. P est une couche d'**abstraction de planification** entre G et M :

```
┌─────────────────────────────────────────────────────────────────┐
│                       GLOBAL RUN QUEUE                            │
│   (file globale, désormais peu utilisée — fallback)              │
└─────────────────────────────────────────────────────────────────┘

┌──────────────┐    ┌──────────────┐    ┌──────────────┐
│  P1          │    │  P2          │    │  P3          │
│  Local RQ    │    │  Local RQ    │    │  Local RQ    │
│  [G1][G2][G3]│    │  [G7][G8]    │    │  [G4][G5][G6]│
└──────────────┘    └──────────────┘    └──────────────┘
       │                   │                    │
       ▼                   ▼                    ▼
   ┌─────────┐         ┌─────────┐          ┌─────────┐
   │   M1    │         │   M2    │          │   M3    │
   │(OS thrd)│         │(OS thrd)│          │(OS thrd)│
   └─────────┘         └─────────┘          └─────────┘
```

**Les trois rôles** :

| Composant | Rôle | Combien |
|---|---|---|
| **G** (Goroutine) | La tâche utilisateur. Contient sa pile, son PC, son état | Des milliers à des millions |
| **M** (Machine) | Le thread OS réel. Doit avoir un P pour exécuter du code Go | Au moins GOMAXPROCS, peut grandir |
| **P** (Processor) | Le **contexte de planification**. Détient une file locale de G runnables. Imposé : GOMAXPROCS (par défaut = nombre de cœurs CPU) | Fixe : GOMAXPROCS |

**Règle d'or** (citation du design doc) : *« M needs a P to run Go code »*. Un thread OS sans P ne peut pas exécuter de code Go — il est inactif ou en syscall.

**Les bénéfices** :
1. **Pas de mutex global** : chaque P gère sa propre file locale sans verrou
2. **Localité** : un G qui réveille un autre G via channel peut le mettre dans sa propre LRQ → exécution sur le même M → cache CPU chaud
3. **Work-stealing** : si un P se retrouve sans travail, il **vole** des G dans la LRQ d'un autre P (algorithme de Blumofe-Leiserson, MIT)

### 3.3 Le netpoller (depuis Go 1.0, raffiné continuellement)

Pour gérer les milliers de connexions concurrentes sans bloquer les M, Go a un sous-système dédié : le **netpoller**.

Sa raison d'être (citation du commentaire du code source `runtime/netpoll.go`) :

> *« Integrated network poller (platform-independent part). A particular implementation (epoll/kqueue/port/AIX/Windows) must define the following functions: netpollinit, netpollopen, netpollclose, netpoll. »*

Le netpoller s'appuie sur les **API noyau asynchrones** du système :

| OS | API utilisée |
|---|---|
| Linux | `epoll` (edge-triggered) |
| macOS / BSD | `kqueue` |
| Windows | I/O Completion Ports (IOCP) |
| Illumos / Solaris | `port` |
| AIX | `pollset` |

**Le netpoller tourne dans son propre thread**, séparé des M qui exécutent du code Go. Il fait essentiellement une boucle `epoll_wait()` (ou équivalent) en permanence.

> 📌 **Détail intéressant** ([source officielle morsmachine.dk, Dmitry Vyukov](http://morsmachine.dk/netpoller.html)) : *« Whenever you open or accept a connection in Go, the file descriptor that backs it is set to non-blocking mode. […] Whenever a goroutine tries to read or write to a connection, the networking code will do the operation until it receives [EAGAIN], then call into the netpoller, telling it to notify the goroutine when it is ready to perform I/O again. »*

### 3.4 Étape par étape : ce qui se passe quand une goroutine bloque sur du réseau

```go
// Code utilisateur banal
conn, _ := net.Dial("tcp", "example.com:80")
conn.Write([]byte("GET / HTTP/1.1\r\n\r\n"))
data := make([]byte, 4096)
n, _ := conn.Read(data)  // ◄── on regarde ce qui se passe ICI
```

**Sous le capot** :

1. **L'appel `conn.Read()`** entre dans le code de la stdlib Go. Cette fonction sait que le fd a été créé en mode non-bloquant.

2. **Tentative de lecture immédiate** : le runtime tente `read(fd)`. Si des données sont disponibles, on les lit et on retourne. Pas de blocage. Cas normal pour des connexions actives.

3. **Si pas de données** : `read(fd)` retourne `EAGAIN` (signal Unix "réessaie plus tard").

4. **Park de la goroutine** : le runtime appelle `gopark()`, qui :
   - Marque la goroutine en état `_Gwaiting`
   - L'attache au `pollDesc` du fd (structure de liaison goroutine ↔ socket)
   - Retire la goroutine de la run queue locale du P

5. **Le M est libéré du G en attente** — il prend une **autre** goroutine dans la run queue locale du P et l'exécute. Le P continue de tourner.

6. **Le netpoller**, en arrière-plan dans son thread, attend dans `epoll_wait()` que **n'importe quel** fd surveillé devienne prêt.

7. **Quand les données arrivent** : le noyau notifie le netpoller via epoll. Le netpoller retrouve la goroutine parquée via le `pollDesc`, appelle `netpollready()` qui la remet dans une run queue. La goroutine est maintenant `_Grunnable`.

8. **Reprise** : un P+M libre la ramasse et reprend l'exécution juste après `conn.Read()`. La fonction termine son `read(fd)` qui retourne les données cette fois-ci.

```
   Goroutine     │ syscall  │ Netpoller (epoll)
   ──────────────┼──────────┼───────────────────
   conn.Read()   │          │
   │             │          │
   │ tentative   │ read(fd) │
   │ EAGAIN      │ ← EAGAIN │
   │             │          │
   gopark        │          │
   │ _Gwaiting   │          │
   M libère G    │          │ epoll surveille fd
                 │          │
                 │          │ epoll_wait() débloque
                 │          │ ← données arrivées
                 │          │
                 │          │ netpollready(g)
   _Grunnable    │          │
   ramassée par  │          │
   P+M libre     │          │
                 │          │
   reprise après │ read(fd) │
   conn.Read()   │ ← data   │
```

### 3.5 Le cas des syscalls bloquants (fichiers, etc.)

Pour les opérations que le noyau **ne sait pas** rendre vraiment async (lectures de fichiers réguliers, par exemple), Go utilise un autre mécanisme :

1. La goroutine entre dans le syscall via une fonction spéciale du runtime (`entersyscall`)
2. Le M est marqué "en syscall" et **détaché de son P**
3. Le P, désormais sans M, peut être pris par un **autre M** (créé ou réveillé) pour continuer à exécuter les autres goroutines de sa LRQ
4. Pendant ce temps, le M+G d'origine restent ensemble, bloqués dans le syscall
5. Quand le syscall retourne (`exitsyscall`) :
   - Si un P est libre, M+G le récupèrent et la goroutine reprend
   - Sinon, la goroutine est mise dans la global run queue et le M se met en veille

C'est le mécanisme qui permet à un programme Go de continuer à servir des connexions réseau même si certaines goroutines sont coincées dans des syscalls bloquants.

### 3.6 La préemption asynchrone (Go 1.14, 2020)

Pendant longtemps, Go avait un défaut connu : une goroutine **CPU-bound** (boucle serrée sans appel de fonction) pouvait **monopoliser** son M. Le scheduler ne pouvait l'interrompre qu'aux points sûrs (appels de fonctions), et une boucle pure n'avait pas de point sûr.

Conséquences :
- Latence imprévisible si une goroutine entrait en boucle serrée
- Pauses GC qui pouvaient s'étirer
- Dans le pire cas : deadlock du scheduler

**La solution** : *Proposal 24543 — Non-cooperative goroutine preemption* par Austin Clements, implémentée en Go 1.14 (février 2020).

Citation du proposal officiel :

> *« We use SIGURG because it meets all of these criteria, is extremely unlikely to be used by an application for its "real" meaning (both because out-of-band data is basically unused and because SIGURG is rarely used). »*

**Comment ça marche** :

1. Un thread spécial appelé **sysmon** tourne en arrière-plan (créé au démarrage, pas un G mais un M)
2. Sysmon surveille toutes les goroutines en `_Grunning`
3. Si une goroutine tourne depuis **plus de 10 ms** sans céder le contrôle, sysmon envoie un signal **SIGURG** au thread (M) qui l'exécute
4. Le handler de signal du runtime Go :
   - Vérifie que la goroutine est à un **safe point asynchrone** (lieu où interrompre est sûr pour le GC et les invariants du runtime)
   - Si oui : suspend la goroutine, sauvegarde son état (PC, registres) sur sa stack
   - La remet dans la run queue
   - Le M peut prendre une autre goroutine
5. Plus tard, la goroutine suspendue est reprogrammée comme n'importe quelle autre

**Le résultat** : même une boucle CPU pure peut être interrompue par le scheduler. Plus de risque qu'une goroutine "égoïste" monopolise son M.

> 📌 **Note** : depuis Go 1.14, on peut désactiver ce mécanisme avec `GODEBUG=asyncpreemptoff=1` pour debugger. C'est rarement utile en pratique.

---

## 4. Java Virtual Threads pas à pas : le rattrapage de 2023

### 4.1 Le modèle classique 1:1 (avant JDK 21)

Depuis JDK 1.0 jusqu'à JDK 20, le modèle Java était simple et limité :

```
   Java Thread (java.lang.Thread)
   │  ◄── correspondance directe 1:1
   ▼
   OSThread (HotSpot C++)
   │  ◄── correspondance directe 1:1
   ▼
   pthread_t (Linux kernel)
```

Chaque `new Thread()` créait un thread plateforme du noyau. Avec ~1 Mo de pile native par thread, on plafonnait à **quelques milliers de threads** sur une JVM. Modèle hérité des serveurs web "1 thread par requête" — qui ne scalait plus.

La JVM n'avait **aucun mécanisme** pour démonter un thread bloqué en I/O. Si Tomcat avait 200 threads et 1000 requêtes arrivaient, 800 attendaient dans une queue jusqu'à libération d'un thread.

### 4.2 L'arrivée de Loom (JDK 21, septembre 2023)

JEP 444 introduit les **virtual threads** : des `java.lang.Thread` qui ne sont **pas** des threads OS.

```
   Virtual Thread (java.lang.Thread, hérite de Thread)
   │  ◄── correspondance N:M
   ▼
   Carrier (thread plateforme, dans un ForkJoinPool dédié)
   │  ◄── correspondance 1:1
   ▼
   OSThread (HotSpot C++)
   │
   ▼
   pthread_t
```

**Mécanisme** : la JVM intercepte les appels bloquants (sockets, sleep, lock, etc.) et **démonte** le virtual thread du carrier au lieu de bloquer le thread OS. Le carrier va exécuter un autre VT pendant ce temps.

### 4.3 Étape par étape : ce qui se passe quand un VT bloque sur du réseau

```java
// Code utilisateur banal sur Java 21 avec virtual thread
try (var socket = new Socket("example.com", 80)) {
    socket.getOutputStream().write("GET / HTTP/1.1\r\n\r\n".getBytes());
    InputStream in = socket.getInputStream();
    byte[] data = new byte[4096];
    int n = in.read(data);   // ◄── on regarde ce qui se passe ICI
}
```

**Sous le capot** (basé sur le code OpenJDK 21, classes `VirtualThread`, `Continuation`, `NioSocketImpl`) :

1. **L'appel `in.read()`** descend dans `SocketInputStream.read()`, puis `NioSocketImpl.implRead()`.

2. **`NioSocketImpl` utilise NIO** par-dessus le socket. Tentative de `read()` non-bloquant via NIO :
   - Si des données sont disponibles, on les lit et on retourne.
   - Si pas de données, le code obtient `0` ou `IOStatus.UNAVAILABLE`.

3. **Si pas de données**, l'implémentation NIO interne (`Net.poll()`) appelle `Poller.poll()` qui :
   - Marque le VT comme en attente sur ce fd
   - Enregistre le fd avec l'implémentation noyau de NIO (utilisant `epoll`/`kqueue`/`IOCP` selon l'OS)
   - Appelle `Continuation.yield()` → le VT est démonté

4. **Le démontage** (mécanisme central des VTs) :
   - La continuation du VT est extraite de la pile native du carrier
   - Son état est sauvegardé sous forme de **stack chunks** sur le heap JVM
   - Le carrier (thread plateforme) est rendu au ForkJoinPool

5. **Le carrier prend un autre VT** dans sa file et l'exécute.

6. **Le polling NIO** détecte que le fd est devenu prêt (notification noyau via epoll).

7. **Le VT est marqué runnable** et remis dans la queue du scheduler ForkJoinPool.

8. **Reprise** : un carrier libre ramasse le VT, ses stack chunks sont restaurés sur la pile native du carrier, et le code reprend juste après `in.read()`.

```
   VT exécute    │ NIO       │ JVM Poller (epoll)
   ──────────────┼───────────┼─────────────────────
   in.read()     │           │
   │             │           │
   │ try read    │ read(fd)  │
   │ EAGAIN      │ ← 0       │
   │             │           │
   Cont.yield()  │           │
   stack chunks  │           │
   sur heap      │           │
   carrier libre │           │ epoll surveille fd
                 │           │
                 │           │ epoll_wait débloque
                 │           │ ← données arrivées
                 │           │
                 │           │ marque VT runnable
   carrier libre │           │
   prend VT      │           │
   restaure      │           │
   stack chunks  │           │
                 │           │
   reprise après │ read(fd)  │
   in.read()     │ ← data    │
```

**La symétrie avec Go est frappante**.

### 4.4 Le problème du pinning et JEP 491

Sur **JDK 21 à 23**, certains cas empêchent le démontage propre du VT :

- **`synchronized` block ou méthode** : le moniteur est attaché à la pile native du carrier → impossible de démonter sans casser
- **Code JNI** : le code natif tient la pile native → idem

C'est le fameux **pinning** : le VT et son carrier restent collés ensemble pendant l'opération bloquante. Pendant ce temps, le carrier ne peut servir aucun autre VT.

**JEP 491 — Synchronize Virtual Threads without Pinning** (JDK 24, mars 2025) résout le cas `synchronized` en réécrivant les moniteurs JVM. Le pinning JNI reste (limitation fondamentale du code natif).

### 4.5 Pas de préemption forcée

**Différence importante avec Go** : les Java VTs n'ont **pas** de mécanisme équivalent au SIGURG de Go pour interrompre une boucle CPU.

Si un VT entre en boucle CPU pure (pas d'appel de méthode), il **monopolise son carrier** jusqu'à la fin. Les autres VTs sur ce carrier attendent.

C'est documenté dans JEP 444 :

> *« The Java runtime schedules virtual threads by mounting them on platform threads (called carrier threads) and later unmounting them. […] The current scheduler uses work-stealing and is cooperative, so a virtual thread that does not block or yield voluntarily will not be unmounted. »*

C'est **un vrai retard** par rapport à Go — qui avait pourtant le même problème jusqu'en 2020 (cf §3.6). Java n'a pas encore franchi cette étape.

---

## 5. Comparaison terme à terme

### Le tableau des correspondances entre les deux modèles

| Concept | Go | Java VTs | Notes |
|---|---|---|---|
| **Tâche légère** | **G** (goroutine) | **VT** (virtual thread) | Concepts équivalents |
| **Thread OS sous-jacent** | **M** (Machine) | **Carrier** (thread plateforme) | Équivalents |
| **Contexte de scheduling** | **P** (Processor) | (slot du ForkJoinPool) | Go le rend explicite, Java l'implémente sans le nommer |
| **Sous-système I/O async** | **netpoller** | **NIO Poller** + intégration Loom | Tous deux par-dessus epoll/kqueue/IOCP |
| **Monitor préemption** | **sysmon** (thread dédié) | (aucun équivalent) | Java n'a pas de préemption forcée |
| **Park d'une tâche** | `gopark()` → `_Gwaiting` | `Continuation.yield()` | Équivalents |
| **Unpark d'une tâche** | `goready()` → `_Grunnable` | `Continuation.run()` (au mount) | Équivalents |
| **Allocation stack initiale** | 2 Ko, native, grandit en mmap | Quelques Ko, stack chunks sur heap JVM | Approches différentes (cf §7) |
| **Work-stealing scheduler** | ✅ Oui (entre P) | ✅ Oui (ForkJoinPool) | Identique en principe |
| **API utilisateur** | `go func()` mot-clé | `Thread.ofVirtual().start()` | Go a gagné le concours de concision |

---

## 6. Le scénario clé : que se passe-t-il quand on bloque sur du réseau ?

Pour bien voir la symétrie, comparons les **mêmes 8 étapes** dans chaque langage :

| Étape | Go (goroutine) | Java (virtual thread) |
|---|---|---|
| **1. Code utilisateur** | `conn.Read(buf)` | `in.read(buf)` |
| **2. Tentative de lecture immédiate** | `read(fd)` non-bloquant | `read(fd)` via NIO non-bloquant |
| **3. Cas "pas de données"** | retour `EAGAIN` | retour `0` / `IOStatus.UNAVAILABLE` |
| **4. Park de la tâche** | `gopark()` → état `_Gwaiting` | `Continuation.yield()` |
| **5. Sauvegarde d'état** | pollDesc lié au fd ; pile reste sur M | Stack chunks copiés sur heap JVM |
| **6. Libération du thread OS** | M libéré (re-prend une G de la LRQ) | Carrier libéré (re-prend un VT) |
| **7. Notification d'arrivée** | netpoller (`epoll_wait` → `netpollready`) | NIO Poller (`epoll_wait` → marque VT runnable) |
| **8. Reprise** | tâche re-runnable ; ramassée par un P+M ; reprend après `Read()` | VT re-runnable ; ramassé par un carrier ; reprend après `read()` |

**Les deux modèles sont conceptuellement identiques**. La grosse différence (étape 5) : Go garde l'état sur la pile native (gérée par mmap), Java sauvegarde sur le heap (géré par GC).

---

## 7. Les vraies différences techniques

### Différence 1 : la préemption forcée

| Aspect | Go (depuis 1.14) | Java VTs (JDK 21-25) |
|---|---|---|
| **Mécanisme** | SIGURG envoyé par sysmon | Aucun |
| **Quand** | Si une G tourne >10 ms sans céder | Jamais |
| **Effet** | G interrompue à un safe point | VT continue jusqu'à yield volontaire |

**Conséquence pratique** :
- En Go, une boucle CPU pure dans une goroutine **n'empêche pas** les autres goroutines de progresser
- En Java, une boucle CPU pure dans un VT **monopolise son carrier** — les autres VTs sur ce carrier attendent

C'est **le principal point faible de Java VTs** par rapport à Go en 2026. Pas de roadmap officielle pour ajouter la préemption (à ma connaissance).

### Différence 2 : gestion de la stack

| Aspect | Go | Java VTs |
|---|---|---|
| **Allocation initiale** | 2 Ko via mmap (mémoire native) | Quelques Ko sur le heap JVM |
| **Croissance** | Stack grow : nouvelle zone mmap copiée, ancienne libérée | Stack chunks ajoutés au heap |
| **Gestion** | Allocateur dédié du runtime Go | Garbage collector JVM |
| **Pression GC** | Aucune (stack native) | Oui (stack chunks sont des objets Java) |

Le choix Go est plus efficace pour la mémoire **pure I/O**. Le choix Java permet de réutiliser la machinerie GC existante mais ajoute de la pression sur le GC quand on a des centaines de milliers de VTs.

### Différence 3 : intégration au langage

| Aspect | Go | Java |
|---|---|---|
| **Création** | Mot-clé natif `go func()` | API `Thread.ofVirtual().start()` ou `Executors.newVirtualThreadPerTaskExecutor()` |
| **Communication idiomatique** | Channels (CSP) natifs | Variables partagées + locks (classique) |
| **Concurrence structurée** | `errgroup`, `context.Context` | `StructuredTaskScope` (JEP 480/505) |
| **Annulation** | Via `context.Context` propagé | Via `Thread.interrupt()` |

Go a une **expérience développeur** très soignée parce que la concurrence faisait partie du design dès le départ. Java a fait du mieux possible avec une API rétrocompatible.

### Différence 4 : maturité et stabilité

- **Go** : 15 ans de production. Scheduler battle-tested. Edge cases connus et documentés. Évolutions incrémentales.
- **Java VTs** : 2 ans en GA. Encore des évolutions notables (JEP 491 en JDK 24 a corrigé le pinning `synchronized`). API encore en évolution (`StructuredTaskScope` en preview jusqu'à JDK 25).

### Différence 5 : compilation

- **Go** : compilation native AOT, exécution directe par CPU
- **Java** : compilation JIT, warmup nécessaire

Sur du long-running, le JIT peut **rattraper** voire dépasser Go sur certains workloads CPU-bound (15-30% selon les benchmarks). Sur du court (lambda serverless, etc.), Go démarre instantanément.

---

## 8. Qui le fait "mieux" ?

### Là où Go est objectivement meilleur

1. **Préemption forcée** : Go peut interrompre une boucle CPU, Java non. Avantage concret pour les workloads mixtes.
2. **Concision syntaxique** : `go func()` vs `Thread.ofVirtual().start(() -> func())`
3. **Channels natifs** : modèle CSP idiomatique. Java doit utiliser des `BlockingQueue` ou des libs.
4. **Compilation native** : démarrage instantané, pas de JIT warmup, binaire portable.
5. **Stack management** : pas de pression GC sur les piles.
6. **Maturité scheduler** : 15 ans d'optimisations vs 2 ans.

### Là où Java VTs sont compétitifs ou meilleurs

1. **Écosystème** : Spring, Hibernate, Kafka client, libs enterprise — incomparable.
2. **Rétrocompatibilité** : le code Java existant scale juste en activant les VTs. Aucune réécriture.
3. **JIT optimization** : sur les chemins chauds long-running, la JVM peut être plus rapide.
4. **Profiling et observabilité** : JDK Flight Recorder, JConsole, async-profiler — outils plus matures.
5. **`StructuredTaskScope`** : API moderne et type-safe pour la concurrence structurée, dépasse ce qu'on a en Go nativement.
6. **Évolution rapide** : JEP 491 (JDK 24) montre que Java rattrape vite.

### Le verdict honnête

**Go le fait globalement mieux pour la concurrence pure** — c'est normal, il a été conçu pour ça dès 2009 et a 15 ans d'avance.

**Mais l'écart se réduit** :
- JDK 21 a rendu le modèle compétitif
- JDK 24 (JEP 491) a éliminé le plus gros défaut (pinning synchronized)
- JDK 25+ continue de l'optimiser

Pour la **majorité des workloads I/O-bound en entreprise**, Java VTs sont **suffisamment proches** de Go pour que le choix se fasse sur d'autres critères :
- Écosystème (Spring vs gin/echo)
- Équipe (compétences existantes)
- Déploiement (binaire Go vs JVM)
- Cas d'usage (microservice serverless → Go ; backend enterprise complexe → Java)

Pour les **workloads CPU-bound mixtes**, Go garde un avantage clair grâce à la préemption.

---

## 9. Ce qu'il faut retenir

1. **Le problème est le même** : les threads OS sont chers (~1 Mo de pile, scheduler noyau) et plafonnent à quelques milliers. Les deux langages résolvent ce problème en multiplexant plein de tâches légères sur quelques threads OS — c'est le modèle **M:N threading**.

2. **Go a 14 ans d'avance**. Go a commencé en 2009, GPM mature depuis 2013, préemption asynchrone depuis 2020. Java a sorti les virtual threads en 2023, et travaille encore à combler les défauts (JEP 491 en JDK 24 pour `synchronized`).

3. **Les modèles sont étonnamment proches**. Goroutine ↔ Virtual Thread, M ↔ Carrier, netpoller ↔ NIO Poller. Les 8 étapes "que se passe-t-il quand on bloque sur le réseau" sont identiques conceptuellement.

4. **Go a un composant que Java n'a pas : P (Processor)**. C'est un contexte de scheduling explicite qui détient une file locale de goroutines, réduit la contention sur les verrous et favorise la localité de cache. Java utilise un ForkJoinPool qui joue un rôle similaire mais sans cette explicite séparation.

5. **La grande différence : la préemption**. Go peut interrompre une goroutine CPU-bound après 10 ms via signal SIGURG (proposal 24543 d'Austin Clements). Java VTs ne peuvent pas être préemptés — une boucle CPU monopolise son carrier. C'est **le principal point faible** de Java VTs en 2026, sans roadmap officielle pour le corriger.

6. **Le pinning Java est résolu (JDK 24+)**. La JEP 491 *Synchronize Virtual Threads without Pinning* corrige le cas `synchronized`. Reste le pinning JNI/FFM (limitation fondamentale du code natif, partagée avec Go pour les cgo blocking calls).

7. **Stack management : approches différentes**. Go alloue la stack initiale en mémoire native (mmap, 2 Ko) et la fait grandir hors heap. Java utilise des stack chunks **sur le heap JVM**, gérés par le GC. Pour des millions de tâches, l'approche Go est plus efficace mémoire mais l'approche Java permet de réutiliser la machinerie GC.

8. **Go fait globalement mieux la concurrence pure**, mais Java a un écosystème incomparable. Pour 90 % des workloads d'entreprise (CRUD I/O-bound, microservices Spring), la différence de scalabilité brute compte moins que l'écosystème, l'équipe et les contraintes opérationnelles.

9. **L'écart se réduit à chaque release Java**. JDK 21 → JDK 25 montre une trajectoire claire d'amélioration. Java ne sera peut-être jamais aussi élégant que Go pour la concurrence, mais il devient "assez bon" pour ne plus être un facteur de choix critique.

10. **Les bonnes idées du runtime Go inspirent Java**. ForkJoinPool work-stealing, integration NIO Poller, structured concurrency (`StructuredTaskScope`) — beaucoup de choses qui existaient déjà dans Go arrivent dans Java sous forme différente. C'est sain : les langages apprennent les uns des autres.

---

## 10. Sources officielles

**Go — Documents de design**
- [Scalable Go Scheduler Design Doc (Dmitry Vyukov, 2012)](https://docs.google.com/document/d/1TTj4T2JO42uD5ID9e89oa0sLKhJYD0Y_kqxDv3I3XMw/edit) — design original du GPM
- [Proposal 24543: Non-cooperative goroutine preemption (Austin Clements)](https://go.googlesource.com/proposal/+/master/design/24543-non-cooperative-preemption.md) — design de la préemption asynchrone
- [Go 1.14 release notes — Runtime](https://go.dev/doc/go1.14#runtime) — annonce officielle préemption async
- [GopherCon 2020 talk: "Pardon the Interruption: Loop Preemption in Go 1.14" (Austin Clements)](https://www.youtube.com/watch?v=1I1WmeSjRSw)

**Go — Code source officiel**
- [Go source code: runtime/netpoll.go](https://go.dev/src/runtime/netpoll.go) — implémentation du netpoller
- [Go source code: runtime/proc.go](https://go.dev/src/runtime/proc.go) — scheduler GPM

**Go — Documentation officielle**
- [The Go Memory Model](https://go.dev/ref/mem)
- [Effective Go — Concurrency](https://go.dev/doc/effective_go#concurrency)
- [The Go netpoller (morsmachine.dk, Daniel Morsing)](http://morsmachine.dk/netpoller.html) — explication de référence

**Java — JEPs officielles**
- [JEP 444: Virtual Threads](https://openjdk.org/jeps/444) — spécification officielle
- [JEP 491: Synchronize Virtual Threads without Pinning](https://openjdk.org/jeps/491) — fix du pinning synchronized
- [JEP 480: Structured Concurrency (Third Preview)](https://openjdk.org/jeps/480)
- [JEP 505: Structured Concurrency (Fifth Preview)](https://openjdk.org/jeps/505)

**Java — Documentation OpenJDK**
- [HotSpot Runtime Overview](https://openjdk.org/groups/hotspot/docs/RuntimeOverview.html)
- [OpenJDK source: VirtualThread.java](https://github.com/openjdk/jdk/blob/master/src/java.base/share/classes/java/lang/VirtualThread.java)
