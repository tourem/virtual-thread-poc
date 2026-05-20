# Comprendre les Virtual Threads en partant de zéro

*Java vient enfin de rattraper Erlang, Go et les autres. Voici ce qui change, étape par étape, à partir d'un simple endpoint Spring Boot.*

---

## Java arrive (très) en retard à la fête

En septembre 2023, Java 21 sortait avec une fonctionnalité présentée comme révolutionnaire : les **virtual threads** (JEP 444). Le pitch ? Pouvoir traiter des dizaines de milliers de requêtes concurrentes avec du code séquentiel simple, là où il fallait avant choisir entre code lisible OU scalable.

Mais ce n'était pas vraiment nouveau. **D'autres langages le faisaient depuis longtemps** :

- **Erlang**, 1986 : les *processes* BEAM, conçus pour les centraux téléphoniques d'Ericsson. Quarante ans d'avance.
- **Go**, 2009 : les *goroutines* avec le mot-clé `go`. C'est Go qui a popularisé le concept auprès du grand public développeur.
- **Scala** : les *fibers* via Cats Effect (2017) et ZIO (2018).
- **Kotlin**, 2017 : les *coroutines* avec le mot-clé `suspend`.
- **JavaScript** a fait l'inverse : un seul thread + event loop. Différente philosophie, même objectif (scaler l'I/O).

Java arrive donc en dernier, avec 14 à 37 ans de retard. La bonne nouvelle : il l'a bien fait. La JVM permet désormais d'écrire du code bloquant ordinaire qui scale comme du réactif — et cet article explique exactement comment.

> On va prendre **un seul exemple** — un endpoint Spring Boot qui récupère les détails d'une commande — et le faire évoluer étape par étape. On part d'un serveur mono-thread (une requête à la fois), on passe par les threads classiques, et on arrive aux virtual threads. On finit par leurs limites.

---

## Le décor : notre endpoint Spring Boot

```java
@RestController
public class OrderController {

    @GetMapping("/orders/{id}")
    public OrderDetails getOrder(@PathVariable Long id) {
        Order order       = database.findOrder(id);        // ~100 ms
        Customer customer = database.findCustomer(order);  // ~80 ms
        Shipping shipping = shippingApi.track(id);         // ~150 ms
        return new OrderDetails(order, customer, shipping);
    }
}
```

Pour traiter **une** requête, le serveur doit :

1. Interroger la base pour la commande — **100 ms**
2. Interroger la base pour le client — **80 ms**
3. Appeler une API externe de livraison — **150 ms**

**Total : ~330 ms par requête.**

Mais voici le point crucial à garder en tête pendant tout l'article :

> Sur ces 330 ms, le serveur ne **calcule** presque rien. Il passe son temps à **attendre** : attendre que la base réponde, attendre que l'API réponde. Le travail CPU réel (assembler les objets, sérialiser le JSON) représente peut-être **5 ms**. Les **325 ms restants, c'est de l'attente pure**.

C'est cette asymétrie — beaucoup d'attente, peu de calcul — qui est au cœur de toute l'histoire des virtual threads.

**L'analogie du restaurant.** On va suivre tout l'article avec une image : un restaurant. Les **clients à table** sont les requêtes des utilisateurs. Les **serveurs** (le personnel) sont les threads. Quand un serveur prend une commande et l'apporte en cuisine, **la cuisine met du temps à préparer le plat** — c'est l'attente I/O. La question centrale sera : *que fait le serveur pendant que la cuisine prépare le plat ?*

---

## D'abord : qu'est-ce qu'un thread, vraiment ?

Avant de plonger dans la mécanique, posons un fait souvent passé sous silence : **un thread n'exécute pas de code de sa propre initiative**.

C'est le **processeur (CPU)** qui est l'unique **moteur actif** : il lit et exécute les instructions une par une depuis la mémoire. Le thread, lui, est une **structure de données passive** — un *contexte d'exécution* qui contient toutes les informations dont le CPU a besoin pour savoir **quoi faire et où on en est** :

- Un **Program Counter (PC)** : l'adresse de la prochaine instruction
- Un **Stack Pointer (SP)** : où est la pile en mémoire
- Les **valeurs des registres** sauvegardées
- Une **pile d'appels** (les frames des méthodes appelées, leurs variables locales)
- De la métadonnée (ID, état, priorité…)

```
┌───────────────────────────────────────────────────────────────┐
│  Le CPU                                                        │
│   Seul acteur ACTIF — il lit des instructions, les exécute,    │
│   passe à la suivante. Il consulte le contexte du thread       │
│   pour savoir où il en est.                                    │
└───────────────────────────────────────────────────────────────┘
                                ▲
                                │ utilise le contexte de
                                │
┌───────────────────────────────────────────────────────────────┐
│  Le thread (structure de données PASSIVE)                      │
│   • PC, SP, registres sauvegardés                              │
│   • Sa pile (avec les frames des méthodes)                     │
│   Le thread NE FAIT RIEN tout seul — c'est juste l'état        │
│   qui permet au CPU de savoir quoi faire.                      │
└───────────────────────────────────────────────────────────────┘
                                ▲
                                │ assigne au CPU
                                │
┌───────────────────────────────────────────────────────────────┐
│  Le système d'exploitation (le scheduler)                      │
│   Décide quel thread fait tourner quel CPU, et pour combien    │
│   de temps. C'est lui qui "donne" un thread au CPU.            │
└───────────────────────────────────────────────────────────────┘
```

**Dans la suite**, par commodité, on écrira parfois « le thread exécute » ou « le thread attend » — c'est un raccourci, à comprendre comme *« le CPU exécute, en utilisant le contexte de ce thread »* ou *« le contexte d'exécution est mis en pause »*. Cette nuance permet de comprendre **pourquoi** un thread peut être « bloqué sans rien faire » et **pourquoi** les virtual threads peuvent libérer la ressource coûteuse pendant l'attente.

---

## En bref : ce que permettent les virtual threads

Avant de dérouler l'histoire étape par étape, posons en deux minutes **l'idée centrale**.

### Ce qu'on voudrait faire

Le modèle idéal serait simple : **un thread par requête**, qui traite la requête de bout en bout, avec du code lisible et séquentiel. Et quand ce thread se met à attendre une I/O, on aimerait que **le thread système qui le faisait tourner** puisse aller **servir une autre requête** pendant ce temps — pour ne pas immobiliser cette ressource pendant l'attente.

C'est exactement ce que permettent les **virtual threads** : on écrit toujours « un thread par requête » avec du code bloquant simple, mais quand l'un d'eux attend, **le thread système qui le portait se détache** de cette tâche et part en porter d'autres. On peut avoir des centaines de milliers de tâches en cours — un virtual thread par requête — sur quelques threads système seulement.

### Pourquoi un thread classique ne peut PAS faire ça tout seul

La question naturelle : pourquoi un vrai thread système ne fait-il pas déjà ça ?

La réponse tient à **ce qu'est réellement un thread**. Quand un thread classique exécute votre code, il est « positionné » à un endroit très précis : il est *dans* la méthode `findOrder()`, elle-même appelée *depuis* `getOrder()`, elle-même appelée *depuis* le code de Tomcat. Toute cette position — la **pile d'appels**, les variables locales, l'endroit exact où on en est — **EST** le thread. Le thread système et son état d'exécution ne font **qu'un seul bloc**.

Quand ce thread appelle `socket.read()` et qu'aucune donnée n'est encore disponible :

```
Le thread est ici, GELÉ en pleine descente dans la pile d'appels :

   code de Tomcat
     └─ getOrder()
          └─ findOrder()
               └─ socket.read()   ◄── GELÉ ICI, en attente des données
```

Le système met le thread **en sommeil**. Pour traiter une autre requête, il devrait **quitter cette position** : sortir de `socket.read()`, puis de `findOrder()`, puis de `getOrder()`. Mais il **ne peut pas** sortir de `socket.read()` — la méthode n'a pas fini, elle attend justement les données.

Le thread est donc **coincé**. Pas par mauvaise conception, mais parce que **son état d'exécution est soudé au thread système lui-même** : c'est un **bloc indivisible géré par le noyau**.

**Au restaurant.** Imaginez un serveur qui n'a **pas le droit de poser sa commande en cours**. Une fois qu'il s'est occupé de la table 5, il doit **rester mentalement "dans" la table 5** jusqu'au bout — il ne peut pas mettre cette tâche en pause pour s'occuper de la table 6 puis revenir. Ce n'est pas de la mauvaise volonté : il n'a aucun moyen de « sauvegarder » où il en est pour reprendre plus tard.

### Ce que changent les virtual threads

Les virtual threads brisent cette soudure. Ils **séparent deux choses** qu'on croyait inséparables :

- **L'état d'exécution d'une requête** (où on en est dans le code, la pile, les variables locales) → c'est le **virtual thread**, un objet sur le heap que la JVM sait **détacher** d'un thread système et **rattacher** plus tard à un autre.
- **Le thread plateforme** (un thread système classique, connu du noyau) qui sert d'interface avec le CPU → c'est le **carrier thread**. La JVM en garde un petit nombre (≈ le nombre de cœurs).

Quand un virtual thread atteint un `socket.read()` qui va attendre, la JVM **intercepte** l'appel. Au lieu de laisser le thread plateforme se mettre en sommeil, elle **démonte** le virtual thread : son état est conservé par la JVM (sous forme de *stack chunks* sur le heap), et le **carrier devient libre** pour servir un autre virtual thread. Quand les données arrivent, la JVM **remonte** le virtual thread sur un carrier disponible et l'exécution **reprend exactement là où elle s'était arrêtée**.

**Au restaurant.** Cette fois, le serveur a **le droit de poser sa commande en cours** : il note où il en est sur un ticket, pose le ticket de côté, et va s'occuper d'une autre table. Quand le plat de la première table est prêt, il (ou un collègue) **reprend le ticket** et continue exactement où il s'était arrêté. Le « droit de poser le ticket » — c'est ça que la JVM apporte avec les virtual threads.

Le reste de l'article construit cette idée **pas à pas**.

---

## Étape 0 — Le serveur mono-thread

### Comment ça marche

Imaginons le serveur le plus simple possible : **un seul fil d'exécution**. Il prend une requête, la traite **entièrement**, puis passe à la suivante.

```
Le serveur, en pseudo-code :

  boucle infinie :
      requête = attendre_prochaine_requête()
      résultat = traiter(requête)        // les 330 ms, du début à la fin
      renvoyer(résultat)
      // seulement MAINTENANT on peut prendre la requête suivante
```

### Le déroulé avec 3 requêtes simultanées

```
Temps →    0ms          330ms         660ms         990ms
           │             │             │             │
Requête A  ███████████████             │             │
Requête B  ··············███████████████             │
Requête C  ··············...···········███████████████

  █ = en cours de traitement par le serveur
  · = en attente dans la file (le serveur est occupé ailleurs)
```

### Le problème

Le serveur ne peut traiter **qu'une seule requête à la fois**. Pire : pendant les 325 ms où il attend la base de données pour la requête A, **il ne fait rien** — mais il ne peut quand même pas s'occuper de B.

Avec 100 requêtes simultanées, la centième attend **33 secondes** avant même que son traitement commence. Inutilisable.

**Au restaurant.** Un seul serveur. Il prend la commande de la table 1, va en cuisine, et **reste planté devant le passe-plat à attendre**. Pendant ce temps, les tables 2, 3, 4… ne sont même pas accueillies. Absurde.

**Verdict :** impensable pour une vraie application web. Il faut pouvoir traiter plusieurs requêtes **en même temps**.

---

## Étape 1 — Les threads classiques (un thread par requête)

### La solution

À chaque requête, on crée un **nouveau thread** dédié, et tous les threads peuvent travailler **en parallèle**.

```java
boucle infinie :
    requête = attendre_prochaine_requête()
    nouveau_thread = créer_thread(() -> traiter(requête))
    nouveau_thread.démarrer()
    // immédiatement, on prend la requête suivante
```

### Le déroulé avec 3 requêtes simultanées

```
Temps →    0ms                          330ms
           │                             │
Thread 1   ████████████ Requête A ████████
Thread 2   ████████████ Requête B ████████
Thread 3   ████████████ Requête C ████████

Toutes les 3 requêtes finissent ensemble à 330ms.
```

Les trois requêtes finissent en même temps. Énorme gain : pour quelques utilisateurs, on a divisé par 3 le temps perçu.

### Le problème : un thread coûte cher

Mais un thread classique, c'est lourd. Chaque thread, c'est :

- **~1 Mo de mémoire** allouée pour sa pile d'exécution (configurable, mais 1 Mo est la valeur par défaut typique)
- Une **structure noyau** créée par le système d'exploitation
- Un **appel système** coûteux pour le créer et le détruire

```
1 thread        →  1 Mo de RAM
10 000 threads  →  10 Go de RAM   ◄── on a explosé la machine !
```

À 10 000 requêtes simultanées, la machine s'effondre — non pas par manque de puissance de calcul, mais simplement parce qu'on n'a plus de mémoire pour les **stacks** des threads.

**Au restaurant.** Vous embauchez **un serveur par client**. Bonne idée pour la qualité de service… jusqu'au moment où vous avez 1 000 clients et qu'il faut payer 1 000 serveurs, leur fournir vestiaire, salaire, etc. Impayable.

**Verdict :** marche très bien pour quelques requêtes. S'effondre dès qu'on en a beaucoup. **Il faut limiter le nombre de threads.**

---

## Étape 2 — Le pool de threads

### La solution

Puisqu'on ne peut pas créer de threads à l'infini, on en crée **un nombre fixe, réutilisable** : c'est le **pool de threads**.

Au lieu de créer un thread par requête puis de le jeter, on garde sous la main, disons, **200 threads**. Quand une requête arrive, on lui prête un thread libre du pool. Quand elle a fini, le thread **retourne dans le pool**, prêt pour la prochaine.

C'est le modèle par défaut de Spring Boot avec Tomcat : un pool de **200 threads** (`server.tomcat.threads.max=200`).

### Le déroulé avec 1000 requêtes simultanées

```
1000 requêtes arrivent, mais seulement 200 threads dans le pool :

  Requêtes 1 à 200    →  ███████████████  traitées tout de suite (0→330ms)
  Requêtes 201 à 400  →  ···············███████████████  attendent un thread libre
  Requêtes 401 à 600  →  ··············................███████████████
  ...
  Requêtes 801 à 1000 →  attendent encore plus longtemps

  File d'attente :
  [req201][req202][req203] ... [req1000]   ← 800 requêtes patientent
```

### Le nouveau problème : le pool est un plafond

Le pool fixe **borne le nombre de requêtes traitées simultanément**. Avec 200 threads, on traite 200 requêtes à la fois — pas une de plus.

```
200 threads / 0,330 seconde par requête  ≈  600 requêtes par seconde maximum
```

Si le trafic dépasse 600 req/s, la file d'attente grandit sans cesse, les temps de réponse explosent.

On pourrait agrandir le pool ? À 1000 threads, on revient au problème mémoire de l'étape 1. **Le pool ne fait que déplacer le plafond, il ne le supprime pas.**

**Au restaurant.** Vous fixez votre équipe à **200 serveurs**. S'il arrive 1000 clients, 800 font la queue dehors. Embaucher plus vous ruine, mais 200 ne suffisent pas au rush.

---

## Le vrai problème de fond

Avant de chercher une meilleure solution, regardons de près **ce que fait un thread pendant qu'il traite une requête**.

```
Que fait le Thread 1 pendant les 330 ms de la requête A ?

Thread 1 │█│············ attente DB (100ms) ············│█│··· attente DB (80ms) ···│█│····· attente API (150ms) ·····│█│
          2ms                                            1ms                        1ms                              1ms

          ◄──────────────────────────────── 330 ms au total ────────────────────────────────►

  █  = le thread travaille vraiment (utilise le CPU)   →  total : ~5 ms
  ·  = le thread est BLOQUÉ, il attend une réponse     →  total : ~325 ms
```

Voilà l'absurdité. Pendant **325 ms sur 330**, le thread **ne fait rien**. Il est "bloqué" : il a lancé une requête à la base et il attend la réponse. Mais pendant qu'il attend :

- Il **occupe toujours sa pile de 1 Mo** de RAM.
- Il **occupe toujours une place dans le pool** de 200.
- Le système d'exploitation le considère comme "occupé", il ne peut servir personne d'autre.

Maintenant zoomons sur le serveur entier :

```
À un instant donné, sous charge, voici l'état des 200 threads du pool :

  Thread 1   : bloqué, attend la DB        ·
  Thread 2   : bloqué, attend l'API        ·
  Thread 3   : bloqué, attend la DB        ·
  Thread 4   : travaille (CPU)             █   ← un des rares qui bossent vraiment
  Thread 5   : bloqué, attend l'API        ·
  ...
  Thread 200 : bloqué, attend la DB        ·

  Sur 200 threads : ~195 sont bloqués à attendre, ~5 travaillent vraiment.
```

Résultat : **le CPU de la machine est utilisé à 5 %**. La machine pourrait traiter beaucoup plus de requêtes — elle a du CPU disponible en pagaille. Mais on est bloqués, non pas par manque de puissance de calcul, mais par **le nombre de threads disponibles**.

**Au restaurant.** Vos **200 serveurs sont tous plantés devant le passe-plat**, immobiles, à attendre que les plats sortent. Aucun ne prend de nouvelle commande. Pendant ce temps, **800 clients attendent à l'entrée**. Vous n'avez pas un problème de nombre de serveurs — vous avez un problème de **serveurs qui restent plantés à attendre au lieu d'aller travailler ailleurs**.

**C'est ÇA, le problème que les virtual threads résolvent.** Retenez bien la formulation : *un thread bloqué en attente d'I/O est une ressource chère qui ne fait rien.*

La question qui ouvre la solution : **et si, quand un thread se met à attendre, on pouvait récupérer la ressource coûteuse pour qu'elle serve quelqu'un d'autre ?**

---

## Étape intermédiaire — Les tentatives asynchrones

Avant les virtual threads, l'industrie a tenté de résoudre ce problème avec la **programmation asynchrone** (`CompletableFuture`, Spring WebFlux, Reactor…).

L'idée : au lieu d'**attendre** la réponse de la base, on **enregistre une fonction à rappeler** quand la réponse arrivera, et on **rend immédiatement le thread**.

Notre endpoint, réécrit en style réactif (WebFlux) :

```java
@GetMapping("/orders/{id}")
public Mono<OrderDetails> getOrder(@PathVariable Long id) {
    return database.findOrderReactive(id)
        .flatMap(order -> database.findCustomerReactive(order)
            .flatMap(customer -> shippingApi.trackReactive(id)
                .map(shipping -> new OrderDetails(order, customer, shipping))));
}
```

**Ça scale** : quelques threads suffisent à servir des milliers de requêtes.

**Mais le prix est lourd** :

- Le code n'est plus **lu de haut en bas** comme une recette. Il devient une **cascade de callbacks** (`flatMap`, `map`, `zip`…).
- Le **débogage** est pénible : les stack traces ne montrent plus le chemin logique.
- Une seule opération bloquante oubliée (un log qui écrit sur disque, un appel JDBC classique) **casse tout** discrètement.
- **Tout** doit devenir réactif par contagion : la base de données, les librairies, vos propres méthodes.

On se retrouve devant un **dilemme** :

```
  Code BLOQUANT, simple, lisible       │  Code ASYNCHRONE, complexe
  ────────────────────────────         │  ──────────────────────────
  ✅ facile à lire et déboguer          │  ❌ difficile à lire et déboguer
  ❌ ne scale pas (1 thread/requête)    │  ✅ scale très bien
```

Pendant 20 ans, il a fallu **choisir un camp**. Les virtual threads suppriment ce dilemme **pour le cas le plus courant** : rendre du code I/O-bound classique scalable sans réécrire en réactif.

> **Note importante.** Le modèle réactif n'est pas mort pour autant. WebFlux/Reactor reste pertinent là où ses propriétés sont vraiment utilisées : streaming, backpressure, flux événementiels long-running (SSE, WebSocket), pipelines non-bloquants de bout en bout. Mais quand la seule raison de passer à WebFlux était de mieux scaler des endpoints I/O-bound classiques, les virtual threads offrent souvent une alternative plus simple.

**Au restaurant.** Pour éviter que les serveurs n'attendent en cuisine, on change l'organisation. Un serveur prend la commande, la **jette sur un bout de papier** au passe-plat, et **repart immédiatement** prendre une autre commande. Quand le plat est prêt, la cuisine **sonne une cloche**, et **n'importe quel serveur disponible** ramasse le plat. C'est efficace, **mais pour le personnel, suivre le fil de qui mange quoi devient un enfer mental** : c'est l'enfer des callbacks.

---

## Étape 3 — Les virtual threads

### L'idée clé

Reprenons la question qui ouvrait la solution : *quand un thread se met à attendre, peut-on récupérer la ressource coûteuse pour qu'elle serve quelqu'un d'autre ?*

Les virtual threads répondent **oui**, et voici comment. Il faut distinguer **deux choses** qu'on confondait jusqu'ici :

1. **Le virtual thread** : l'objet sur le heap qui représente "une requête en cours de traitement", avec sa logique et son état (sa pile en stack chunks, ses variables locales). Il est **très peu coûteux** — typiquement quelques Ko, jusqu'à quelques dizaines de Ko selon la profondeur de pile. On peut en avoir **un très grand nombre** — des centaines de milliers, voire des millions.

2. **Le carrier thread** : un **vrai thread plateforme** (avec sa pile native de ~1 Mo) — le contexte schedulable que le noyau peut assigner à un cœur CPU. La JVM en garde **un petit nombre**, **proche du nombre de processeurs disponibles**.

### Le mécanisme

Un virtual thread s'exécute en étant **"monté" sur un carrier thread** : la JVM associe l'état d'exécution du VT au carrier, et le CPU exécute via le carrier. **Dès que le VT se met à attendre une I/O**, la JVM **démonte** le VT : son état est conservé sur le heap (sous forme de stack chunks, JEP 444), et **le carrier devient libre**. Le carrier va alors **monter un autre virtual thread** et faire avancer une autre requête. Quand l'I/O est terminée, le virtual thread est **remonté** sur un carrier disponible et reprend exactement là où il s'était arrêté.

Le carrier — la ressource chère — **n'est donc jamais bloqué à ne rien faire**.

**Au restaurant.** Voici le **serveur intelligent**. Il prend la commande de la table 1, l'apporte en cuisine, et — au lieu de rester planté devant le passe-plat — il **retourne immédiatement prendre la commande de la table 2**, puis de la table 3. Quand le plat de la table 1 est prêt, **n'importe quel serveur libre** le prend et l'apporte. Résultat : **10 serveurs intelligents** servent **500 tables** sans problème.

### Comment ça marche, visuellement

```
              Des milliers de virtual threads (légers, généralement quelques Ko chacun)

   VT-1    VT-2    VT-3    VT-4    VT-5    ...    VT-100000
     │       │       │       │       │              │
     └───────┴───────┴───┬───┴───────┴──────────────┘
                         │
                         │   le scheduler de la JVM décide
                         │   quel VT monter sur quel carrier
                         ▼
        ┌────────────────────────────────────────────┐
        │   Carriers : ~12 vrais threads système     │
        │   Carrier-1   Carrier-2   ...   Carrier-12 │
        └────────────────────────────────────────────┘
                         │
                         ▼
              Les 12 cœurs CPU physiques de la machine

  À tout instant : 12 virtual threads s'exécutent VRAIMENT (un par carrier).
  Les milliers d'autres sont soit "démontés" (en attente d'I/O, état sur le heap),
  soit prêts à être montés dès qu'un carrier se libère.
```

### Le déroulé de notre endpoint avec un virtual thread

```
Traitement de la requête A par le virtual thread VT-A :

  VT-A monté sur Carrier-3
    │
    ├─[CPU ~2ms] database.findOrder(id) — lance l'appel à la base
    │
    ▼  L'appel va bloquer (attente de 100ms)
       → VT-A est DÉMONTÉ de Carrier-3
       → l'état de VT-A est sauvegardé sur le heap
       → Carrier-3 est LIBRE : il monte VT-B et traite une AUTRE requête !
    
       ⌛ 100 ms passent. Pendant ce temps, Carrier-3 a fait avancer
          VT-B, puis VT-C, puis VT-D... plein d'autres requêtes.
    
       ✅ La base répond.
    ▼  VT-A est REMONTÉ sur un carrier libre (Carrier-3 ou un autre)
    │
    ├─[CPU ~1ms] traite le résultat, lance database.findCustomer(...)
    │
    ▼  Nouvelle attente de 80ms → VT-A démonté → carrier libéré
    
       ⌛ 80 ms... ✅ réponse
    ▼  VT-A remonté
    │
    ├─[CPU ~1ms] lance shippingApi.track(id)
    │
    ▼  Attente de 150ms → VT-A démonté → carrier libéré
    
       ⌛ 150 ms... ✅ réponse
    ▼  VT-A remonté
    │
    └─[CPU ~1ms] assemble OrderDetails, renvoie la réponse

  Durée totale de la requête A : toujours ~330 ms (les attentes n'ont pas disparu).
  MAIS : pendant les 330 ms, VT-A n'a monopolisé un carrier que ~5 ms au total.
  Les 325 ms d'attente, le carrier servait d'AUTRES requêtes.
```

### Le code

Et voici le plus beau. Le code de notre endpoint **ne change pas du tout** :

```java
@GetMapping("/orders/{id}")
public OrderDetails getOrder(@PathVariable Long id) {
    Order order       = database.findOrder(id);        // ~100 ms
    Customer customer = database.findCustomer(order);  // ~80 ms
    Shipping shipping = shippingApi.track(id);         // ~150 ms
    return new OrderDetails(order, customer, shipping);
}
```

C'est le **code bloquant, simple, lisible** qu'on voulait écrire depuis le début. La seule chose à faire, c'est dire à Spring Boot d'utiliser des virtual threads :

```properties
# application.properties  (Spring Boot 3.2+)
spring.threads.virtual.enabled=true
```

Avec cette unique ligne :

- Chaque requête HTTP est traitée sur un **virtual thread** au lieu d'un thread classique du pool Tomcat.
- Quand le code se met à attendre, le virtual thread est démonté, le carrier part servir une autre requête.
- On peut traiter **des dizaines de milliers de requêtes simultanées** sur une machine modeste.

### Ce qui change concrètement dans votre application

| Ce qui **change** ✅ | Ce qui **ne change PAS** ⚠️ |
|---|---|
| Votre méthode contrôleur reste bloquante et lisible, mais elle tourne sur un virtual thread | Une requête lente **reste lente** pour l'utilisateur (les VTs ne raccourcissent pas les temps de réponse) |
| L'attente réseau/JDBC **immobilise beaucoup moins** les threads plateforme | Une base de données saturée **reste saturée** (le goulot se déplace) |
| Le débit (req/s) peut augmenter massivement sur du code I/O-bound | Un calcul CPU intensif **consomme toujours du CPU** |
| Le code reste séquentiel, donc débogable de haut en bas | Timeouts, bulkheads, rate limiters restent **indispensables** |
| `@Async`, `@Scheduled` peuvent profiter des VTs | `ThreadLocal` peut devenir un problème mémoire (voir limites) |

### Pourquoi ça marche

```
                          MODÈLE CLASSIQUE          MODÈLE VIRTUAL THREADS
                          ────────────────          ──────────────────────

  Ressource par requête   1 thread système          1 virtual thread
                          (~1 Mo de RAM)            (typiquement quelques Ko)

  Pendant l'attente I/O   le thread reste bloqué,   le virtual thread est démonté,
                          monopolise sa RAM         le carrier sert quelqu'un d'autre
                          et sa place de pool

  Plafond                 ~quelques milliers de     des MILLIONS de virtual threads
                          threads (mémoire, OS)

  Le goulot               le nombre de threads      le CPU, ou les services en aval
                          (alors que le CPU         (enfin les vraies limites
                          s'ennuie à 5 %)            physiques du système)
```

L'idée fondamentale : **on a séparé "représenter une requête en cours" (le virtual thread, pas cher) de "faire tourner du code sur le CPU" (le carrier thread, cher mais peu nombreux)**. La ressource chère n'est plus jamais gaspillée à attendre.

Et surtout : on a **gardé le code bloquant lisible**. Le dilemme de l'étape intermédiaire est résolu — lisible **ET** scalable.

---

## Étape 4 — Les limites des virtual threads

Les virtual threads ne sont pas une formule magique universelle. Voici ce qu'ils **ne** résolvent **pas**.

### Préambule — Les différents sens de "bloqué"

Tout au long de l'article on dit qu'un thread est "bloqué", mais ce mot recouvre **plusieurs situations très différentes** :

| Situation | Avec thread plateforme classique | Avec virtual thread |
|---|---|---|
| Attente d'une **I/O réseau** (socket, JDBC, API) | Thread immobilisé | **VT démonté, carrier libéré** ✅ — cas idéal |
| Attente d'une **connexion HikariCP** | Thread immobilisé | **VT démonté pendant l'attente** ✅ |
| Attente d'un **lock `java.util.concurrent`** | Thread immobilisé | **VT démonté** ✅ |
| Attente d'un **monitor `synchronized`** | Thread immobilisé | **JDK 21–23 : pinning** ⚠️ / **JDK 24+ : VT démonté** ✅ |
| **Pinning** par appel natif (JNI / FFM bloquant) | n/a | **Carrier immobilisé** ❌ |
| Attente d'une **I/O fichier régulier** (disque) | Thread immobilisé | **Carrier compensateur** temporaire |
| Calcul CPU **sans pause** | Thread occupe son cœur | Identique — le VT monopolise son carrier |

> **À retenir** : *« bloqué »* ne veut pas dire *« le carrier est immobilisé »*. Pour la majorité des cas (réseau, locks `j.u.c.`, `synchronized` en JDK 24+), le VT se démonte proprement et le carrier reste productif.

### Limite 1 — Le travail CPU-bound n'y gagne rien

Les virtual threads brillent quand un thread **attend**. Mais si un thread **calcule** vraiment (compression, cryptographie, traitement d'image), il n'attend jamais — il utilise le CPU à fond, en continu.

```
Une tâche qui CALCULE (pas d'attente I/O) :

  VT-A │████████████████████████████████████████│  100 % CPU, aucune pause
       └─ ne se démonte jamais (rien ne le bloque)
       └─ monopolise son carrier exactement comme un thread classique
```

**Pour le calcul intensif** : utilisez un pool de threads classiques dimensionné au nombre de cœurs.

```java
ExecutorService cpuPool = Executors.newFixedThreadPool(
    Runtime.getRuntime().availableProcessors()
);
```

**Au restaurant.** Le "serveur intelligent" est génial parce qu'il peut **poser un ticket et aller faire autre chose pendant que la cuisine travaille**. Mais si vous lui demandez d'**éplucher 200 kg de pommes de terre lui-même**, il ne peut pas "poser le ticket" — il doit le faire de bout en bout.

### Limite 2 — Le pinning

Dans certains cas, un virtual thread **ne peut pas être démonté** même s'il attend. Il reste "épinglé" (pinned) à son carrier.

| Version | Statut `synchronized` |
|---|---|
| JDK 21, 22, 23 | ⚠️ Pinning. Migrer vers `ReentrantLock` ou monter en JDK 24+ |
| JDK 24, 25+ | ✅ Pinning résolu par [JEP 491](https://openjdk.org/jeps/491) |

Pour les **appels JNI/FFM bloquants** : la JVM ne contrôle pas la pile native, elle ne peut pas démonter. **Toujours d'actualité en JDK 25**, mais rare dans une appli web classique.

### Limite 3 — Le goulot d'étranglement se déplace

Les virtual threads suppriment la limite "nombre de threads". Mais du coup, **la prochaine limite apparaît**.

```
Avant (threads classiques) :
  200 threads max → 200 requêtes simultanées → on demande max 200 connexions DB

Après (virtual threads) :
  50 000 requêtes simultanées possibles → 50 000 VTs veulent une connexion DB
  → mais HikariCP n'en a que 50 !
  → 49 950 virtual threads attendent une connexion.
```

Il faut penser à redimensionner ce qui se trouve **en aval** : pool JDBC, limites de débit des API externes, capacité de la base elle-même.

**Au restaurant.** Vous avez résolu le problème des serveurs. Mais maintenant, **c'est la cuisine qui est le goulot** : elle ne peut préparer que 50 plats à la fois. Les virtual threads **révèlent** le vrai goulot suivant.

### Limite 4 — Ne jamais "pooler" les virtual threads

Les virtual threads sont **conçus pour être créés librement et jetés**. Créer un *pool* de virtual threads est un contresens :

```java
// ❌ CONTRESENS — ne jamais faire ça
ExecutorService pool = Executors.newFixedThreadPool(200, Thread.ofVirtual().factory());

// ✅ CORRECT — un nouveau virtual thread par tâche, sans limite artificielle
ExecutorService executor = Executors.newVirtualThreadPerTaskExecutor();
```

### Limite 5 — `ThreadLocal` et la mémoire

Le `ThreadLocal` sert souvent à stocker des objets coûteux "une fois par thread". Cette logique reposait sur une hypothèse : *« il y aura peu de threads »*. Avec les virtual threads, cette hypothèse devient fausse.

| Scénario | Combien d'`ObjectMapper` en mémoire ? |
|---|---|
| **Avant** : 200 threads plateforme | ~200 instances — gérable |
| **Après** : 100 000 virtual threads simultanés | **100 000 instances** — la mémoire explose |

**Solutions** : utiliser un **singleton partagé** pour les objets thread-safe (`ObjectMapper`, `DateTimeFormatter`…), ou **`ScopedValue`** (finalisé en JDK 25, JEP 506) pour les valeurs contextuelles immuables avec portée bornée.

### Limite 6 — Pas pour le temps réel

Les virtual threads sont ordonnancés par la JVM, sans garantie de priorité ni de temps de réponse maximal. Pour du **temps réel strict** (trading haute fréquence, audio, contrôle industriel), il faut des threads classiques avec un contrôle fin de l'ordonnancement.

---

## Étape 5 — Quand utiliser virtual threads ou threads classiques

### La question fondamentale : votre code attend, ou calcule ?

Toute la décision tient en une seule question :

> **Le code que vous voulez exécuter passe-t-il son temps à *attendre* (I/O) ou à *calculer* (CPU) ?**

| Si votre code… | Choisir |
|---|---|
| **Attend** la majorité du temps (DB, API, fichier, lock, sleep, réseau) | ✅ **Virtual threads** |
| **Calcule** la majorité du temps (compression, crypto, ML, maths) | ✅ **Threads classiques** (pool ≈ nb de cœurs) |
| **Mélange** les deux | Les deux modèles **côte à côte**, dans des executors séparés |

### Tableau de décision rapide

| Type de code | Threads classiques | Virtual threads |
|---|---|---|
| Endpoint HTTP avec calls DB/API | ❌ Pool plafonne | ✅ **Idéal** |
| Calcul CPU pur (compression, crypto, ML) | ✅ **Idéal** (pool = nb cœurs) | ❌ Aucun gain |
| WebSocket / SSE / connexions longues | ❌ Stacks gigantesques | ✅ **Idéal** |
| Worker Kafka / RabbitMQ | ⚠️ Bornage par pool | ✅ **Idéal** |
| Tâches `@Scheduled` rares | ✅ ok | ✅ ok |
| Code avec `synchronized` autour de blocage (JDK 21–23) | ✅ Plus prévisible | ⚠️ Risque de pinning |
| Code avec `synchronized` autour de blocage (JDK 24+) | ✅ ok | ✅ **Idéal** |
| Code avec appels JNI/FFM bloquants | ✅ Mieux adapté | ⚠️ Pinning persistant |
| Temps réel / latence garantie | ✅ Contrôle fin | ❌ Pas conçu pour ça |
| Tests de charge concurrentiels | ⚠️ Limité en nombre | ✅ **Idéal** |

### Applications hybrides : utiliser les deux modèles côte à côte

La plupart des vraies applications mélangent **du I/O et du CPU**. La bonne pratique n'est pas « tout virtual » ou « tout classique » : c'est d'avoir **les deux types d'executors en parallèle**.

```java
@Configuration
public class ExecutorConfig {

    // I/O-bound : virtual threads, pas de limite artificielle
    @Bean
    public ExecutorService ioExecutor() {
        return Executors.newVirtualThreadPerTaskExecutor();
    }

    // CPU-bound : pool fixe dimensionné aux cœurs
    @Bean
    public ExecutorService cpuExecutor() {
        return Executors.newFixedThreadPool(
            Runtime.getRuntime().availableProcessors()
        );
    }
}
```

---

## Récapitulatif : l'évolution en un tableau

| Étape | Modèle | Requêtes simultanées | Coût mémoire | Code | Verdict |
|---|---|---|---|---|---|
| **0** | Aucun thread | 1 seule | Minimal | Simple | Inutilisable pour le web |
| **1** | Un thread par requête | Quelques milliers max | ~1 Mo × nb requêtes → OOM | Simple et lisible | Plante sous charge |
| **2** | Pool de threads classiques | Plafonné à la taille du pool (~200) | Maîtrisé, mais le pool est un mur | Simple et lisible | Marche, mais ne scale pas |
| *interm.* | Asynchrone / réactif | Très élevé | Faible | **Complexe, illisible, viral** | Scale mais coûte cher en complexité |
| **3** | Virtual threads | Centaines de milliers à millions | ~quelques Ko par requête | **Simple et lisible** | La solution : scalable **ET** lisible |

---

## Ce qu'il faut retenir

**1. Le problème de départ** : une application web passe son temps à **attendre** (base de données, API externes), pas à calculer. Sur une requête de 330 ms, le travail CPU réel fait peut-être 5 ms ; le reste est de l'attente pure.

**2. Le problème des threads classiques** : un thread classique coûte cher (~1 Mo de pile). Et quand il **attend une I/O, il est bloqué** : il monopolise sa mémoire et sa place de pool **sans rien faire**. On est limité par le **nombre de threads**, pas par la puissance de la machine — le CPU s'ennuie à 5 % pendant que les requêtes font la queue.

**3. L'idée des virtual threads** : séparer "représenter une requête en cours" (le **virtual thread**, léger, on peut en avoir des millions) de "faire tourner du code sur le CPU" (le **carrier thread**, un vrai thread système, peu nombreux). Quand un virtual thread se met à attendre, il est **démonté** de son carrier, et le carrier part **servir une autre requête**.

**4. Le gain décisif** : on garde le **code bloquant simple et lisible** (celui qu'on a toujours voulu écrire) **tout en** scalant à des dizaines de milliers de requêtes simultanées. En Spring Boot, ça tient en une ligne : `spring.threads.virtual.enabled=true`.

**5. Les limites à connaître** :

- Le **CPU-bound** n'y gagne rien.
- Le **pinning** (JNI/FFM, et `synchronized` avant JDK 24) empêche le démontage.
- Le **goulot se déplace** : redimensionner ce qui est en aval (pool DB, débit API).
- **Ne pas pooler** les virtual threads — ils sont faits pour être créés librement.
- **`ThreadLocal`** coûte cher avec des millions de threads.
- **Pas pour le temps réel** strict.

**6. La règle de décision simple** : pose-toi la question — *ce code passe-t-il son temps à **attendre** ou à **calculer** ?*

- Il **attend** → **virtual threads**.
- Il **calcule** → **pool de threads classiques** dimensionné au nombre de cœurs.

> **L'image à garder.** Le serveur de restaurant qui reste planté devant le passe-plat à attendre le plat, c'est le thread classique bloqué. Le serveur intelligent qui pose son ticket et va servir d'autres tables pendant que la cuisine travaille, c'est le virtual thread qui se démonte. Dans les deux cas le plat met le même temps à cuire — mais dans le second, le personnel n'est jamais immobilisé, et un petit effectif suffit à servir une grande salle.

Java a mis 14 ans à rattraper Go, et 37 ans à rattraper Erlang. Mais il l'a fait. Et pour la plupart des applications Java qui passent leur temps à attendre des bases de données et des API, c'est une avancée majeure — qui ne demande qu'une ligne de configuration.

---

## Pour aller plus loin

- [JEP 444 — Virtual Threads](https://openjdk.org/jeps/444) (Java 21, septembre 2023)
- [JEP 491 — Synchronize Virtual Threads without Pinning](https://openjdk.org/jeps/491) (Java 24, mars 2025)
- [JEP 506 — Scoped Values](https://openjdk.org/jeps/506) (Java 25)
- [Spring Boot Reference — Virtual Threads](https://docs.spring.io/spring-boot/reference/features/task-execution-and-scheduling.html#features.task-execution-and-scheduling.virtual-threads)
- [Spring Blog — Runtime efficiency with Spring](https://spring.io/blog/2023/10/16/runtime-efficiency-with-spring/) (position officielle Spring sur MVC + VTs vs WebFlux)
