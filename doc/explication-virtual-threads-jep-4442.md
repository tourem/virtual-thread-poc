# Virtual Threads (JEP 444) — Comprendre en profondeur

> De `clone()` syscall jusqu'aux décisions d'architecture en passant par les continuations JVM. On part du modèle de threading historique côté noyau Linux, on remonte progressivement jusqu'au modèle Loom, puis on regarde quand l'utiliser et quand ne **surtout pas** l'utiliser.

---

## Table des matières

- [1. De quoi on parle](#1-de-quoi-on-parle)
- [Lexique des concepts à connaître](#lexique-des-concepts-à-connaître)
- [2. Pourquoi ça existe — Le problème d'origine](#2-pourquoi-ça-existe--le-problème-dorigine)
- [3. Explication progressive — Du bas niveau au haut niveau](#3-explication-progressive--du-bas-niveau-au-haut-niveau)
  - [Étape 1 — Un thread, vu par Linux](#étape-1--un-thread-vu-par-linux)
  - [Étape 2 — Le modèle Java historique (1:1)](#étape-2--le-modèle-java-historique-11)
  - [Étape 3 — Le mur de la concurrence I/O-bound](#étape-3--le-mur-de-la-concurrence-io-bound)
  - [Étape 4 — La réponse historique : async I/O et NIO](#étape-4--la-réponse-historique--async-io-et-nio)
  - [Étape 5 — La réponse Loom : continuations + scheduler utilisateur](#étape-5--la-réponse-loom--continuations--scheduler-utilisateur)
  - [Étape 6 — Anatomie d'un virtual thread](#étape-6--anatomie-dun-virtual-thread)
  - [Étape 7 — Mount, unmount, et continuation : le cycle complet](#étape-7--mount-unmount-et-continuation--le-cycle-complet)
  - [Étape 8 — Le pinning et sa résolution en JDK 24](#étape-8--le-pinning-et-sa-résolution-en-jdk-24)
- [4. Avant / Après — Comparaison concrète sous strace](#4-avant--après--comparaison-concrète-sous-strace)
- [5. Quand utiliser les Virtual Threads](#5-quand-utiliser-les-virtual-threads)
- [6. Quand NE PAS utiliser les Virtual Threads](#6-quand-ne-pas-utiliser-les-virtual-threads)
- [7. Anti-patterns à éviter absolument](#7-anti-patterns-à-éviter-absolument)
- [8. Comment debugger et observer](#8-comment-debugger-et-observer)
- [9. Intégration Spring Boot](#9-intégration-spring-boot)
- [10. Ce qu'il faut retenir](#10-ce-quil-faut-retenir)

---

## 1. De quoi on parle

Un **virtual thread** est un objet `Thread` du point de vue de l'API Java, mais qui n'est **pas mappé un-pour-un à un thread du système d'exploitation**. À la place, la JVM gère elle-même un grand nombre de virtual threads, qu'elle "monte" sur un petit nombre de threads OS porteurs (appelés *carrier threads*) selon les besoins.

Concrètement, cela permet de créer **des millions** de threads concurrents dans une seule JVM, là où le modèle classique plafonne autour de quelques milliers, sans changer la façon dont on écrit le code.

Les virtual threads sont la concrétisation de Project Loom, une initiative OpenJDK lancée en 2017. Ils sont arrivés en **preview en JDK 19**, et sont devenus **stables en JDK 21** (septembre 2023) via [JEP 444](https://openjdk.org/jeps/444). Le ticket critique qui levait la dernière restriction majeure (le *pinning* sur `synchronized`) a été clos en JDK 24 (mars 2025, [JEP 491](https://openjdk.org/jeps/491)).

> **Analogie de départ.** Imaginez un open-space avec 12 bureaux (les 12 cœurs CPU) et 12 employés bien payés (les threads OS). Avant Loom, chaque tâche assignait un employé à un bureau jusqu'à la fin, même si la tâche consistait à attendre 10 minutes une réponse par email — l'employé bloquait son bureau pour rien. Avec Loom, on a 50 000 « post-it » de tâche que la JVM distribue aux 12 employés selon leur disponibilité : un post-it qui dit « j'attends un email » est mis de côté, l'employé prend le suivant, et on revient au post-it quand l'email arrive. L'employé ne reste jamais inactif. Dans cette analogie, les employés sont les **carrier threads** (les vrais threads OS qui font le calcul) et les post-its sont les **virtual threads** (les unités logiques de tâche).

> **À lire avant de continuer si certains termes sont nouveaux** : la section [Lexique des concepts à connaître](#lexique-des-concepts-à-connaître) ci-dessous définit en quelques phrases tous les termes techniques utilisés dans l'article (carrier thread, continuation, pinning, mount/unmount, ForkJoinPool, TLB, epoll, etc.).

---

## Lexique des concepts à connaître

Avant de plonger dans le détail, voici un glossaire des termes qui reviendront tout au long de l'article. Chacun est expliqué en une à trois phrases ; le détail vient plus bas dans les sections correspondantes.

### Concepts système d'exploitation

**Thread OS (ou *kernel thread*, *thread plateforme* côté Java)** — Entité d'exécution gérée par le noyau, possédant son propre pointeur d'instruction et sa propre stack, mais partageant la mémoire et les ressources du processus. Sur Linux, créé par le syscall `clone3`. C'est la ressource "chère" qu'on cherche à économiser avec Loom.

**`task_struct`** — Structure de données du noyau Linux qui représente un thread (ou un processus, c'est la même chose pour le noyau). Pèse ~10 ko et contient l'ID, l'état, les registres sauvegardés, la table des descripteurs de fichiers, etc. Allouée pour chaque thread créé.

**Stack (pile d'exécution)** — Zone mémoire où sont stockées les frames d'appel de fonction (arguments, variables locales, adresse de retour). Sur Linux, 1 Mo par défaut par thread, réservé dans l'espace virtuel à la création. C'est la ressource principale qui limite le nombre de threads.

**Context switch (changement de contexte)** — Opération du noyau pour passer d'un thread à un autre : sauvegarder les registres de l'un, charger ceux de l'autre, basculer la table de pages. Coûte 1 à 5 microsecondes plus une perte de cache invisible mais réelle.

**TLB (*Translation Lookaside Buffer*)** — Cache matériel du CPU qui mémorise la traduction adresses virtuelles → adresses physiques. Partiellement invalidé à chaque context switch entre processus, ce qui ralentit transitoirement le thread suivant.

**CFS (*Completely Fair Scheduler*)** — L'ordonnanceur Linux qui répartit le temps CPU entre les threads runnable. Stocke les threads dans un arbre rouge-noir indexé par `vruntime` (temps d'exécution virtuel). Excellent jusqu'à quelques milliers de threads, dégrade au-delà.

**Syscall (appel système)** — Mécanisme par lequel un programme en espace utilisateur demande un service au noyau (lire un fichier, créer un thread, allouer de la mémoire). Coûte ~100-500 ns minimum, plus le temps de l'opération demandée.

**`clone3`, `futex`, `epoll_wait`** — Trois syscalls clés pour notre sujet : `clone3` crée un thread, `futex` met un thread en sommeil sur une condition, `epoll_wait` attend qu'une activité survienne sur des descripteurs de fichiers (sockets typiquement).

**File descriptor (fd)** — Entier identifiant une ressource I/O (fichier, socket, pipe). Chaque thread Java qui ouvre une connexion réseau utilise un fd. Limité par `ulimit -n` (souvent 1024 ou 65536).

### Concepts de modèles de threading

**Modèle 1:1** — Un thread Java = un thread OS. Le modèle Java historique (depuis 1.3). Simple, mais limité par les ressources OS.

**Modèle M:N** — M threads Java exécutés sur N threads OS, avec M ≫ N. Le modèle Loom. Demande un mécanisme de suspension/reprise pour multiplexer.

**Thread plateforme (*platform thread*)** — Le thread Java "classique" : 1:1 avec un thread OS. Créé via `new Thread()` ou `Thread.ofPlatform()`. Coûteux, on en gère typiquement quelques centaines à quelques milliers.

**Virtual thread** — Thread Java géré par la JVM, non mappé 1:1 à un thread OS. Créé via `Thread.ofVirtual()` ou `Executors.newVirtualThreadPerTaskExecutor()`. Très léger (~quelques centaines d'octets démonté), on peut en créer des millions.

**Carrier thread (thread porteur)** — Thread plateforme du pool interne de Loom qui exécute *réellement* le code d'un virtual thread à un instant donné. La JVM utilise par défaut un pool de carriers de taille égale au nombre de cœurs CPU. Un même carrier porte successivement de nombreux virtual threads ; un même virtual thread peut être porté successivement par différents carriers au cours de sa vie. C'est l'**unité physique de calcul** sous-jacente aux virtual threads.

**Scheduler en espace utilisateur** — Composant logiciel (hors noyau) qui décide quel virtual thread exécuter sur quel carrier thread. Dans Loom, c'est un `ForkJoinPool` dédié, dimensionné par défaut au nombre de cœurs disponibles.

**`ForkJoinPool`** — Pool de threads spécialisé de Java, basé sur le *work-stealing* : chaque thread du pool maintient sa propre file de tâches et "vole" des tâches dans les files des autres quand la sienne est vide. C'est le scheduler par défaut des virtual threads.

### Concepts Loom

**Continuation** — Primitive interne de la JVM qui représente "le reste d'un calcul" capturé à un point donné. Une continuation peut être suspendue (sauvegardant la pile sur le heap) et reprise plus tard, potentiellement sur un autre thread OS. C'est le mécanisme bas niveau qui permet les virtual threads.

**Mount (montage)** — Action de placer un virtual thread sur un carrier thread pour qu'il s'exécute. Pendant qu'il est monté, le virtual thread utilise la stack native du carrier.

**Unmount (démontage)** — Action de retirer un virtual thread de son carrier, généralement parce qu'il va bloquer sur une opération I/O. Les frames de la pile sont copiées sur le heap, et le carrier devient libre pour porter un autre virtual thread.

**Stack chunk** — Objet sur le heap Java qui stocke les frames de pile d'un virtual thread démonté. Permet de garder le contexte d'exécution sans occuper de stack OS. Quelques centaines d'octets à quelques ko selon la profondeur de la pile.

**Pinning (épinglage)** — Situation où un virtual thread ne peut pas se démonter même s'il va bloquer, et reste collé à son carrier. Causé historiquement par `synchronized` (résolu en JDK 24) et par les appels JNI/FFM (toujours pinning). Annule les bénéfices de Loom localement.

**Park / Unpark** — Primitives bas niveau (de `java.util.concurrent.locks.LockSupport`) pour suspendre et réveiller un thread. Toute la JDK a été retravaillée pour que `park()` sur un virtual thread déclenche un démontage plutôt qu'un blocage OS.

### Concepts I/O

**I/O-bound (limité par les entrées/sorties)** — Caractéristique d'un code qui passe la majorité de son temps à attendre du réseau, du disque ou une base de données, plutôt qu'à calculer. C'est le cas typique où Loom apporte un gain massif.

**CPU-bound (limité par le processeur)** — Caractéristique d'un code qui passe la majorité de son temps à exécuter des instructions (calcul, compression, crypto). Loom n'apporte aucun bénéfice ici : il faut autant de cœurs que possible et un pool dimensionné en conséquence.

**Bloquant vs non-bloquant** — Un appel bloquant met le thread en sommeil jusqu'à ce que l'opération soit terminée (ex. `socket.read()` classique). Un appel non-bloquant retourne immédiatement avec un état "pas encore prêt" et nécessite un callback ou un polling (ex. `socket.read()` en mode NIO). Loom permet d'écrire du code style "bloquant" tout en bénéficiant de la performance du non-bloquant.

**NIO (*New / Non-blocking I/O*)** — API Java introduite en 1.4 pour faire de l'I/O non-bloquant sur sockets et fichiers, basée sur les *Selectors* (qui wrappent `epoll` sous Linux). Historiquement, c'était la seule façon de servir beaucoup de connexions avec peu de threads — au prix d'un code en callbacks. Loom utilise NIO en interne pour piloter les démontages.

**`epoll` / `kqueue` / `IOCP`** — Mécanismes du noyau (respectivement Linux, BSD/macOS, Windows) qui permettent à un seul thread de surveiller efficacement l'activité sur des milliers de file descriptors. C'est le moteur qui rend possible toute solution scalable d'I/O concurrent — Loom inclus.

### Concepts Java pertinents

**JNI (*Java Native Interface*)** — Mécanisme historique d'appel de code natif (C, C++) depuis Java. Lent et peu sûr ; à utiliser quand FFM ne suffit pas. **Cas où le pinning persiste même en JDK 24+.**

**FFM (*Foreign Function & Memory API*)** — Successeur moderne de JNI, finalisé en JDK 22. Permet d'appeler du code natif et de manipuler la mémoire off-heap sans glue C. **Pinne aussi le virtual thread pendant l'appel natif.**

**`ThreadLocal`** — Variable dont la valeur est propre à chaque thread. Utilisée pour les contextes de requête, les caches d'objets coûteux, le tracing. Avec des millions de virtual threads, peut consommer beaucoup de heap ; à remplacer par `ScopedValue` quand c'est pertinent.

**`ScopedValue`** — Alternative à `ThreadLocal` introduite finalement en JDK 25. Immutable, scope explicite, moins coûteuse, sans risque de fuite. Conçue spécifiquement pour le monde Loom + concurrence structurée.

**Backpressure (contrepression)** — Mécanisme par lequel un consommateur lent ralentit un producteur rapide pour éviter de saturer la mémoire. Disparaît "naturellement" avec les pools de threads bornés ; revient sur la table avec virtual threads (il faut alors borner manuellement la concurrence en aval — pool JDBC, semaphore, rate limiter).

---

## 2. Pourquoi ça existe — Le problème d'origine

Pour comprendre Loom, il faut comprendre la frontière entre **espace utilisateur** et **espace noyau**, et le coût qu'on paie à la franchir.

### Le thread, ressource du noyau

Sur Linux, un "thread Java" est en réalité un thread POSIX (`pthread`), qui est lui-même créé via le syscall `clone()` (ou `fork()` pour un processus complet). Pour chaque thread :

- Le noyau alloue une **structure `task_struct`** (le PCB, *Process Control Block*) qui pèse ~10 ko et contient l'ID, le state, les pointeurs de fichiers ouverts, les registres sauvegardés, etc.
- Une **stack** est réservée dans l'espace d'adressage du processus (1 Mo par défaut sur Linux, configurable par `-Xss` côté Java).
- Le thread devient une **entité ordonnançable** par le `CFS` (Completely Fair Scheduler), qui le place dans son arbre rouge-noir.

Le coût "duro-mémoire" d'un thread Java se décompose donc en :

| Composant | Taille typique | Qui paie |
|---|---|---|
| `task_struct` noyau | ~10 ko | Mémoire noyau (`Slab`) |
| Stack utilisateur (réservée) | 1 Mo | Espace virtuel du processus |
| Stack utilisateur (engagée, lazy) | ~4 ko initialement | RAM physique |
| Structures TLS, signaux, fd_table partage | variable | mixte |

Sur un serveur 16 Go avec une JVM tunée pour 8 Go de heap, on peut créer **physiquement** quelques dizaines de milliers de threads avant de manger toute la RAM disponible. En pratique, on touche d'autres limites avant : `ulimit -u`, `vm.max_map_count`, et surtout la **saturation du scheduler** quand on a trop de runnables.

### Le coût caché : le context switch

Chaque fois que le noyau interrompt un thread pour en exécuter un autre, il :

1. Sauve les registres du thread sortant.
2. Restaure les registres du thread entrant.
3. Change la table des pages (`CR3` sur x86), **invalidant une partie du TLB** (Translation Lookaside Buffer).
4. Évacue potentiellement le cache L1 (chaud) à mesure que le nouveau thread accède à des adresses différentes.

Mesuré à environ **1 à 5 microsecondes par switch sur du matériel moderne**, le coût explose quand on a beaucoup de threads en compétition. Et surtout, il y a le coût **caché** : la perte de localité de cache, qui peut multiplier par 2-5 le temps d'exécution réel d'une charge à forte densité de threads.

### Le syscall blocking

Le drame survient quand un thread Java fait :

```java
int n = socket.getInputStream().read(buffer);
```

À l'intérieur, ça appelle `read(2)` sur le file descriptor. Le noyau bloque le thread (état `S` = interruptible sleep) en attendant que des données arrivent sur le socket. Pendant ce temps :

- Le thread occupe sa `task_struct`.
- Sa stack reste réservée.
- Le scheduler doit le tracer.
- Il consomme un slot de "thread maximum" pour le processus.

**Sur 99 % d'une appli web typique, les threads passent leur temps à attendre du réseau ou de la base de données.** C'est-à-dire : on paie le coût de N threads, mais on n'utilise que la capacité de calcul équivalente à quelques threads.

Cette inefficacité structurelle est ce que Loom vient résoudre.

---

## 3. Explication progressive — Du bas niveau au haut niveau

### Étape 1 — Un thread, vu par Linux

Regardons ce qui se passe vraiment quand Java crée un thread. Soit le code :

```java
public class Demo {
    public static void main(String[] args) throws Exception {
        Thread t = Thread.ofPlatform().unstarted(() -> {
            try { Thread.sleep(Duration.ofSeconds(2)); }
            catch (InterruptedException e) { }
        });
        t.start();
        t.join();
    }
}
```

Lancé sous `strace` pour observer les syscalls :

```bash
strace -f -e trace=clone,clone3,futex,nanosleep -o trace.txt java Demo
```

Extrait représentatif :

```
[pid 12345] clone3({flags=CLONE_VM|CLONE_FS|CLONE_FILES|CLONE_SIGHAND|CLONE_THREAD|CLONE_SYSVSEM|CLONE_SETTLS|CLONE_PARENT_SETTID|CLONE_CHILD_CLEARTID, stack_size=1048576}, ...) = 12346
[pid 12346] futex(..., FUTEX_WAIT_BITSET, ...) = 0          // sleep réalisé via futex
```

Trois enseignements :

1. **`clone3`** est le syscall réel ; les flags `CLONE_VM | CLONE_FS | CLONE_FILES | CLONE_SIGHAND | CLONE_THREAD` créent une nouvelle entité ordonnançable qui **partage** la mémoire, les descripteurs de fichiers, etc. avec le processus parent — c'est ce qui distingue un thread d'un processus complet.
2. La **stack de 1 Mo** (`stack_size=1048576`) est allouée par la libpthread avant le `clone3`.
3. Le `Thread.sleep` se traduit par un **`futex` en attente** : le thread est suspendu par le noyau, qui ne le réveillera qu'à expiration du timer. Aucun code Java ne s'exécute pendant ces 2 secondes — mais le thread reste consommé.

Si on lance le même test avec 10 000 threads :

```java
for (int i = 0; i < 10_000; i++) {
    Thread.ofPlatform().start(() -> {
        try { Thread.sleep(Duration.ofMinutes(1)); } catch (InterruptedException e) { }
    });
}
```

…le strace montre 10 000 `clone3`, la mémoire virtuelle explose à ~10 Go (réservée), et on s'approche de `vm.max_map_count`. Au-delà, on obtient :

```
java.lang.OutOfMemoryError: unable to create native thread: possibly out of memory or process/resource limits reached
```

C'est le mur des threads plateforme.

### Étape 2 — Le modèle Java historique (1:1)

Depuis Java 1.3 (1999), le modèle est strictement **1:1** : un `java.lang.Thread` correspond à un thread OS. Les "green threads" (m:1, plusieurs threads Java sur un seul thread OS) ont été abandonnés parce qu'ils ne tiraient pas parti des multiprocesseurs.

Ce choix avait du sens à une époque où :

- Les applis avaient peu de threads (~quelques dizaines).
- Le modèle thread-par-requête en serveur web faisait tourner ~quelques centaines de connexions.
- Les CPUs avaient peu de cœurs.

Il est devenu un goulot d'étranglement avec :

- L'arrivée des microservices (chaque appel sortant immobilise un thread).
- Les serveurs avec 32, 64, 128 cœurs (le scheduler scale, mais pas si on a 100k threads).
- Les attentes utilisateur sur la latence (P99 < 100ms même sous forte concurrence).

### Étape 3 — Le mur de la concurrence I/O-bound

Voici l'expérience canonique. Soit un service qui appelle une API externe avec 200 ms de latence. Sur une JVM avec 200 threads plateforme :

```java
ExecutorService executor = Executors.newFixedThreadPool(200);

for (int i = 0; i < 10_000; i++) {
    executor.submit(() -> {
        var response = httpClient.send(request, HttpResponse.BodyHandlers.ofString());
        return response.body();
    });
}
```

Capacité maximale : 200 requêtes en parallèle × (1000ms / 200ms) = **1000 requêtes par seconde**.

Augmenter le pool ? On peut aller à 1000, 2000 threads. À 5000, on consomme 5 Go de stack et le scheduler souffre. À 10 000, on touche les limites OS. Et tout ça **pour faire attendre des threads**.

Le calcul d'efficacité brute : pendant 200 ms, le thread n'exécute aucun code utile ; il attend `epoll_wait` ou équivalent. Un thread peut faire **5 requêtes par seconde**. Pour atteindre 50 000 RPS, il faudrait 10 000 threads. Avec virtual threads : un seul carrier thread sur un CPU peut gérer **des milliers** de virtual threads concurrents en quasi-attente.

### Étape 4 — La réponse historique : async I/O et NIO

Avant Loom, la solution était de **renoncer au modèle bloquant**. Au lieu d'attendre une réponse, on enregistre un callback qui sera appelé quand la réponse arrive. C'est le modèle de Node.js, de la NIO de Java, et plus tard de Reactor/RxJava/WebFlux.

```java
// Style NIO/CompletableFuture
httpClient.sendAsync(request, BodyHandlers.ofString())
    .thenApply(HttpResponse::body)
    .thenCompose(body -> processBody(body))
    .thenAccept(result -> log.info("done {}", result))
    .exceptionally(ex -> { log.error("failed", ex); return null; });
```

Côté noyau, l'astuce s'appelle **`epoll`** (Linux), **`kqueue`** (BSD/macOS), ou **IOCP** (Windows). Un seul thread peut surveiller des **milliers** de file descriptors via :

```c
int epfd = epoll_create1(0);
epoll_ctl(epfd, EPOLL_CTL_ADD, sock_fd, &event);
// ...
int n = epoll_wait(epfd, events, MAX_EVENTS, timeout);  // bloque jusqu'à activité sur N sockets
```

C'est extrêmement efficace **côté machine**. Mais terrible **côté développeur** :

1. **Le code éclaté** : la logique d'une requête se disperse en callbacks ou en chaînes de `then*`.
2. **Le débogage** : la stack trace ne montre plus le chemin causal, juste le callback courant.
3. **La contagion du style "async"** : si une méthode appelle une méthode async, elle doit elle-même devenir async. Ce que Bob Nystrom a baptisé "[what color is your function](https://journal.stuffwithstuff.com/2015/02/01/what-color-is-your-function/)".
4. **Les pièges classiques** : bloquer accidentellement un thread du pool réactif (Schedulers.boundedElastic en Reactor) tue le débit en silence.

Loom propose une troisième voie : garder le modèle bloquant lisible, mais le rendre **virtuellement gratuit**.

### Étape 5 — La réponse Loom : continuations + scheduler utilisateur

L'idée fondamentale : si on peut **suspendre l'exécution** d'un thread Java au moment où il allait bloquer (et la **reprendre** plus tard sur potentiellement un autre thread OS), on n'a plus besoin d'occuper un thread OS pendant l'attente.

Pour ça, il faut deux ingrédients :

1. Une primitive de **continuation** qui sait sauvegarder un état d'exécution et le reprendre ailleurs.
2. Un **scheduler en espace utilisateur** qui répartit les continuations sur un petit pool de threads OS.

#### La continuation, conceptuellement

Une continuation, c'est "le reste du calcul" capturé à un point donné. Pseudo-code illustratif :

```java
// Pseudo-API simplifiée pour illustrer le concept
Continuation cont = new Continuation(SCOPE, () -> {
    System.out.println("Étape 1");
    Continuation.yield(SCOPE);  // suspend ici
    System.out.println("Étape 2");
    Continuation.yield(SCOPE);
    System.out.println("Étape 3");
});

cont.run();  // imprime "Étape 1", suspendue
// ... du temps passe, d'autres choses se font ...
cont.run();  // imprime "Étape 2", suspendue
cont.run();  // imprime "Étape 3", terminée
```

À chaque `yield`, l'**état de la stack** (frames, variables locales, program counter) est **sauvegardé** dans l'objet `Continuation`. Au prochain `run`, cet état est **restauré** sur la stack du thread courant. La JVM réalise tout ça via des classes internes (`jdk.internal.vm.Continuation`) hors API publique.

#### Le scheduler utilisateur

Loom utilise par défaut un **`ForkJoinPool`** dimensionné à `Runtime.getRuntime().availableProcessors()`. Ce pool héberge les **carrier threads**. Chaque virtual thread est, à un instant donné, soit **monté** sur un carrier (en train d'exécuter du code), soit **démonté** (en attente d'un événement).

```
                              ┌──────────────────────────────┐
                              │   ForkJoinPool (scheduler)    │
                              │  ┌──────┐  ┌──────┐  ┌──────┐ │
       (carrier threads OS)   │  │ CT-1 │  │ CT-2 │  │ CT-3 │ │
                              │  └──────┘  └──────┘  └──────┘ │
                              └────────┬───────┬───────┬──────┘
                                       │       │       │ (monte/démonte)
                                       ▼       ▼       ▼
        ┌────────────────────────────────────────────────────────────┐
        │  Virtual threads (potentiellement des millions)             │
        │                                                              │
        │   VT-1 (mounted)   VT-2 (waiting)   VT-3 (waiting)  ...      │
        │   VT-N (mounted)   ...                                       │
        │                                                              │
        └────────────────────────────────────────────────────────────┘
```

Configurable :

```bash
# Forcer la parallélisme du scheduler
-Djdk.virtualThreadScheduler.parallelism=16
# Plafond de threads carriers (en dessus, on bloque)
-Djdk.virtualThreadScheduler.maxPoolSize=256
```

### Étape 6 — Anatomie d'un virtual thread

Un virtual thread, c'est trois choses :

1. Un **objet `VirtualThread`** (sous-classe interne de `Thread`) qui contient l'identité et l'état.
2. Une **`Continuation`** interne qui sait sauvegarder/restaurer la pile.
3. Une **stack stockée sur le heap Java** sous forme de "stack chunks" : des objets `StackChunk` qui contiennent les frames non actifs (quand le virtual thread est démonté).

Quand on écrit :

```java
Thread vt = Thread.ofVirtual().start(() -> {
    // ce code va s'exécuter sur un carrier au démarrage
    var resp = httpClient.send(request, BodyHandlers.ofString());
    System.out.println(resp.body());
});
```

…la JVM crée le `VirtualThread`, instancie sa `Continuation`, et la **submit** au scheduler. Tant que le code ne bloque pas, le virtual thread reste **monté** : il exécute du bytecode comme n'importe quel thread plateforme, sur la stack native du carrier.

Le moment où ça devient intéressant, c'est quand le code arrive à une opération bloquante.

### Étape 7 — Mount, unmount, et continuation : le cycle complet

Reprenons l'exemple : `httpClient.send(request, BodyHandlers.ofString())`. Pour comprendre, il faut savoir une chose : **toute la JDK a été retravaillée** pour que les opérations bloquantes (sockets, files, locks `java.util.concurrent`, `Thread.sleep`, `Object.wait`, etc.) coopèrent avec Loom.

Sous le capot, voici le scénario complet :

```
1. VT est monté sur CT-2, exécute le bytecode de send()
   │
   ▼
2. send() arrive à un appel système (read sur socket)
   │
   ▼
3. La JDK détecte "je suis sur un virtual thread" et :
   - enregistre le socket dans le selector central de Loom (epoll côté Linux)
   - appelle Continuation.yield()
   │
   ▼
4. yield() :
   - copie les stack frames actives sur le heap (StackChunk)
   - retourne au point de mount précédent (le carrier)
   │
   ▼
5. CT-2 redevient libre, le scheduler lui assigne un autre VT
   │
   ▼
6. Du temps passe... le noyau signale que le socket a des données
   │
   ▼
7. Un thread interne de Loom (le "poller") détecte l'événement via epoll_wait
   et marque le VT comme "runnable"
   │
   ▼
8. Le scheduler resubmit le VT
   │
   ▼
9. Un carrier (CT-5 par exemple, pas forcément CT-2) prend le VT :
   - restaure les stack frames depuis le StackChunk
   - jump au point de yield
   │
   ▼
10. read() retourne avec les données
   │
   ▼
11. send() continue normalement, retourne la HttpResponse
```

Du point de vue du **développeur**, ce code :

```java
HttpResponse<String> resp = httpClient.send(request, BodyHandlers.ofString());
```

…est strictement bloquant et synchrone. Pas de callback, pas de future, pas de `.then`. Du point de vue de la **machine**, c'est un travail asynchrone élégamment caché.

#### Le coût mémoire effectif

- **Un virtual thread monté** : utilise la stack native du carrier (~1 Mo).
- **Un virtual thread démonté** : ne stocke que les frames actives sur le heap. Pour une stack de profondeur 10 avec quelques variables locales, ça fait **quelques centaines d'octets à quelques kilo-octets**.
- **Un million de virtual threads** la plupart démontés : ~1-5 Go de heap.

C'est ce qui rend le modèle viable.

#### Le coût CPU

- **Démontage/remontage** : ~quelques microsecondes (copie de frames). Plus rapide qu'un context switch noyau, parce qu'on ne change pas de table de pages, ni de cache TLB.
- **Throughput** : sur une charge I/O-bound, le débit utile est limité par la **bande passante I/O**, pas par les threads. La latence de chaque requête est inchangée.

### Étape 8 — Le pinning et sa résolution en JDK 24

Le talon d'Achille des virtual threads en JDK 21-23 était le **pinning** : certaines opérations empêchent le démontage, ce qui revient à reverrouiller le virtual thread sur son carrier (comme un thread plateforme).

Les cas pinnants en JDK 21 :

1. **Blocs `synchronized`** : si du I/O bloquant survenait à l'intérieur d'un `synchronized`, le VT restait monté.
2. **Appels JNI / FFM** : la JVM ne contrôle pas la stack native, impossible de démonter.

Le premier cas était problématique parce que `synchronized` est partout : `Vector`, `Hashtable`, `Collections.synchronizedMap`, `PrintStream` (`System.out`), de nombreux drivers JDBC, du code legacy mal isolé.

Exemple typique du problème :

```java
public synchronized Connection getConnection() {
    return DriverManager.getConnection(url, user, pass);  // bloquant, pinning
}
```

Sur 1000 VTs concurrents qui passent par ce code, on retombait à la limite des carriers (≈ nb de cœurs).

**Le diagnostic** se faisait via :

```bash
java -Djdk.tracePinnedThreads=full -jar app.jar
```

La sortie indiquait chaque cas de pinning et la stack responsable, permettant de **refactoriser en `ReentrantLock`** :

```java
private final ReentrantLock lock = new ReentrantLock();

public Connection getConnection() {
    lock.lock();
    try {
        return DriverManager.getConnection(url, user, pass);  // démontable
    } finally {
        lock.unlock();
    }
}
```

**JEP 491 en JDK 24** a éliminé ce problème pour `synchronized` : la JVM démonte correctement le virtual thread même à l'intérieur d'un bloc synchronisé. Le system property `jdk.tracePinnedThreads` est devenu obsolète.

Le cas JNI/FFM reste pinning, mais il est rare en pratique.

---

## 4. Avant / Après — Comparaison concrète sous strace

Mettons les deux modèles côte à côte sur un cas réel.

### Code commun

```java
record Result(int id, String body) {}

interface Client {
    Result fetch(int id) throws Exception;
}

void runBenchmark(Client client, int n) throws Exception {
    long start = System.nanoTime();
    try (var executor = newExecutor()) {  // varie selon le mode
        var futures = IntStream.range(0, n)
            .mapToObj(i -> executor.submit(() -> client.fetch(i)))
            .toList();
        for (var f : futures) f.get();
    }
    long elapsed = (System.nanoTime() - start) / 1_000_000;
    System.out.println(n + " requêtes en " + elapsed + " ms");
}
```

Le client simulera 200 ms d'attente HTTP.

### Mode A — Threads plateforme (pool fixe à 200)

```java
ExecutorService newExecutor() {
    return Executors.newFixedThreadPool(200);
}
```

Résultat pour **n = 10 000** :

- **Durée totale** : ~10 secondes (10 000 / 200 × 200 ms).
- **Threads OS créés** : 200 (visible via `jstack` ou `top -H`).
- **`clone3` syscalls** : 200 (au démarrage du pool).
- **RAM consommée par les stacks** : ~200 Mo réservés.
- **Saturation** : on ne peut pas augmenter à 5000 threads sans risquer l'OOM.

### Mode B — Virtual threads

```java
ExecutorService newExecutor() {
    return Executors.newVirtualThreadPerTaskExecutor();
}
```

Résultat pour **n = 10 000** :

- **Durée totale** : ~250 ms (toutes les requêtes en parallèle).
- **Threads OS créés** : `nb cœurs` carrier threads, soit ~12 sur un poste standard.
- **`clone3` syscalls** : ~12.
- **RAM consommée** : ~50 Mo de heap pour les 10 000 VirtualThread + StackChunk.
- **Scaling** : on peut monter à 1 000 000 de requêtes simultanées sans changer une ligne.

### Différence d'ordre de grandeur

| Métrique | Mode A | Mode B | Ratio |
|---|---|---|---|
| Latence totale (10k requêtes) | 10 000 ms | 250 ms | **×40 plus rapide** |
| Threads OS | 200 | 12 | ×16 moins |
| Stack RAM réservée | 200 Mo | ~50 Mo (heap) | ×4 moins |
| `clone3` syscalls | 200 | 12 | ×16 moins |
| Capacité max | ~10k | ~1M+ | ×100 ou plus |

Le gain n'est pas une amélioration progressive : c'est un **changement de régime**.

---

## 5. Quand utiliser les Virtual Threads

La règle est simple à formuler, plus délicate à appliquer.

> **Utilisez les virtual threads pour tout code I/O-bound, écrit en style bloquant, où la concurrence dépasse quelques dizaines de tâches.**

Détaillons les cas où c'est gagnant.

### 5.1 Serveurs HTTP avec modèle thread-per-request

C'est le cas d'usage emblématique. Spring MVC, JAX-RS, servlets, Vert.x en mode `Worker`, Helidon SE : tous ces frameworks dédient (historiquement) un thread plateforme par requête entrante. Avec des virtual threads, vous pouvez :

- Supporter **10 000 connexions concurrentes** sur une machine modeste, contre ~quelques centaines avant.
- Garder un code **synchronisé lisible**, sans passer à WebFlux/Reactor.
- Profiter du **modèle de cohérence familier** (logs, MDC, tracing distribué via ThreadLocal qui marche encore — à voir avec ScopedValue pour mieux).

Activation Spring Boot 3.2+ :

```yaml
spring:
  threads:
    virtual:
      enabled: true
```

### 5.2 Clients d'APIs externes en parallèle

```java
List<UserDetail> fetchAllUsers(List<Long> ids) throws Exception {
    try (var executor = Executors.newVirtualThreadPerTaskExecutor()) {
        var futures = ids.stream()
            .map(id -> executor.submit(() -> userClient.fetch(id)))
            .toList();
        return futures.stream()
            .map(f -> { try { return f.get(); } catch (Exception e) { throw new RuntimeException(e); } })
            .toList();
    }
}
```

Avant Loom, ce pattern obligeait à dimensionner un pool, surveiller la saturation, gérer la backpressure. Avec virtual threads, on lance autant de tâches que d'IDs, et la JVM s'occupe de la coordination.

### 5.3 Tests d'intégration et de charge

Un test qui doit lancer 5000 clients simultanés contre votre service :

```java
@Test
void loadTest() throws Exception {
    try (var executor = Executors.newVirtualThreadPerTaskExecutor()) {
        var futures = IntStream.range(0, 5000)
            .mapToObj(i -> executor.submit(() -> client.callEndpoint(i)))
            .toList();
        for (var f : futures) assertNotNull(f.get());
    }
}
```

Plus de bricolage avec JMeter pour reproduire localement.

### 5.4 Workflows orchestrant beaucoup d'opérations I/O

Saga distribuée, processus métier qui orchestre des appels à 5-10 microservices : chaque étape peut être un virtual thread, et la coordination devient triviale via `StructuredTaskScope` (cf [JEP 505](https://openjdk.org/jeps/505)).

```java
try (var scope = StructuredTaskScope.open()) {
    var user    = scope.fork(() -> userService.find(id));
    var orders  = scope.fork(() -> orderService.list(id));
    var balance = scope.fork(() -> accountService.balance(id));
    scope.join();
    return new Dashboard(user.get(), orders.get(), balance.get());
}
```

Les trois appels partent en parallèle, on attend qu'ils soient tous finis, on combine. Si l'un échoue, les autres sont annulés automatiquement.

### 5.5 Consommateurs de messages avec traitement bloquant

Un consumer Kafka qui pour chaque message fait un appel HTTP et un INSERT en base. Chaque message peut être traité par son propre virtual thread :

```java
@KafkaListener(...)
void handle(ConsumerRecord<String, String> record) {
    Thread.ofVirtual().start(() -> {
        var enriched = enrichmentClient.lookup(record.value());
        repository.save(enriched);
    });
}
```

Attention : il faut quand même gérer la backpressure côté broker (commit manuel, ack après complétion). Mais la limite n'est plus le nombre de threads disponibles.

---

## 6. Quand NE PAS utiliser les Virtual Threads

C'est la moitié importante. Les virtual threads ne sont **pas une amélioration universelle** ; certains cas voient zéro bénéfice voire une régression.

### 6.1 Tâches CPU-bound

Si une tâche calcule (compression, cryptographie, traitement d'image, gros tri, computation numérique), elle utilise un cœur à 100 %. Lui donner un virtual thread n'apporte rien : elle ne se démontera jamais (rien ne bloque), et elle occupera son carrier autant qu'un thread plateforme.

```java
// MAUVAIS : 10 000 virtual threads, 10 000 tâches CPU
// Sur 12 cœurs, on fait 12 calculs à la fois, les autres attendent.
// On a ajouté de l'overhead pour rien.
try (var ex = Executors.newVirtualThreadPerTaskExecutor()) {
    for (int i = 0; i < 10_000; i++) {
        ex.submit(() -> computeIntensiveHash(data[i]));
    }
}
```

**Solution** : utiliser un `ForkJoinPool` ou un `Executors.newFixedThreadPool(cores)` adapté au nombre de cœurs.

```java
ForkJoinPool pool = ForkJoinPool.commonPool();  // parallelism = nb cœurs
// ou
ExecutorService cpuPool = Executors.newFixedThreadPool(Runtime.getRuntime().availableProcessors());
```

### 6.2 Tâches longues monolithiques

Un thread qui lit un fichier de 10 Go en boucle continue, sans pause, occupe son carrier en permanence. Lui donner un virtual thread n'aide pas — au contraire, il bloque un carrier qui pourrait servir d'autres VTs.

**Cas à reconnaître** : event loops longs, schedulers, consumer Kafka avec polling continu (sans yield), tâche batch qui traite un gros fichier.

**Solution** : ce sont des cas où un thread plateforme dédié est plus simple et plus prévisible. Ou bien, si la tâche est divisible en sous-tâches indépendantes, paralléliser proprement avec un pool dédié.

### 6.3 Code natif intensif (JNI / FFM)

Même en JDK 24+, **JNI et FFM pinnent encore** le virtual thread. Si votre code appelle souvent du natif (drivers cryptographiques, ML, traitement vidéo, libs Tensor), le bénéfice de Loom s'évapore.

Cas typique : un endpoint qui fait du traitement d'image via JNI. Chaque requête pin son VT pendant le calcul. Vous retombez sur les limites des carriers.

**Solution** : isoler les appels natifs derrière un pool de threads plateforme dédié, et utiliser virtual threads pour le reste (I/O réseau, base de données).

### 6.4 Code qui dépend de l'identité de thread

Certains code suppose que `Thread.currentThread()` est stable et désigne une entité spécifique. Quelques exemples :

- Locks réentrants tenus à travers des opérations longues, où l'on suppose qu'on garde le carrier.
- Cache "par thread" via `ThreadLocal` pour des objets coûteux (buffers, parsers JSON, connexions DB) — le rationale du pooling disparaît si vous avez 100 000 threads, chacun avec son buffer.
- Code qui inspecte le nom du thread (logs avec MDC mal configuré, monitoring).

**Solution** :
- Migrer `ThreadLocal` vers `ScopedValue` (JEP 506) pour les valeurs contextuelles.
- Pour les caches d'objets coûteux, utiliser un vrai pool d'objets (`ObjectPool`) plutôt qu'un cache par thread.
- Pour les locks, repenser le scope (les locks doivent être courts par construction de toute façon).

### 6.5 Code reactive / non-bloquant existant

Si votre service tourne déjà en WebFlux ou Reactor avec des Schedulers non-bloquants, **n'introduisez pas les virtual threads sans une raison forte**. Les deux modèles ont des philosophies différentes :

- **WebFlux** : tout est asynchrone par défaut, blocking detection active, peu de threads.
- **Virtual threads** : tout est synchrone et bloquant, mais ça n'a pas d'importance.

Mélanger les deux fait perdre les bénéfices des deux. Choisissez et tenez-vous-y.

### 6.6 Real-time / faible latence prévisible

Les virtual threads sont schedulés par un `ForkJoinPool` en espace utilisateur. Le scheduling :

- N'a **pas de garanties de priorité** (la priorité du Thread est ignorée).
- N'est **pas préemptif** entre VTs sur un même carrier — un VT CPU-bound peut bloquer les autres tant qu'il n'arrive pas à un point de yield.
- N'est **pas adapté aux contraintes hard real-time**.

Pour du trading haute fréquence, de l'audio temps réel, du contrôle industriel : threads plateforme avec affinité CPU dédiée, voire isolation via `cgroups` ou `isolcpus`.

---

## 7. Anti-patterns à éviter absolument

### 7.1 Pooler les virtual threads

L'erreur la plus fréquente du débutant Loom. Les virtual threads sont **conçus pour être jetables**. Créer un pool de virtual threads est :

- **Inutile** : créer un VT coûte ~quelques microsecondes et quelques centaines d'octets.
- **Contre-productif** : un pool de N virtual threads impose une limite artificielle qui supprime tout l'intérêt.

```java
// ❌ NE PAS FAIRE
ExecutorService pool = Executors.newFixedThreadPool(100, Thread.ofVirtual().factory());

// ✅ FAIRE
ExecutorService pool = Executors.newVirtualThreadPerTaskExecutor();
// ou directement Thread.ofVirtual().start(runnable);
```

### 7.2 Synchroniser sur des objets partagés en chemin chaud

Même en JDK 24+, `synchronized` n'est pas gratuit. Les VTs peuvent se contester un monitor, ce qui sérialise leur progression.

```java
// ❌ MAUVAIS sur un endpoint chaud
public synchronized Result process(Request r) {
    // 10 000 VTs concurrents se sérialisent ici
}
```

**Solution** : structurer le code pour ne pas avoir de section critique partagée, ou utiliser des structures concurrentes (`ConcurrentHashMap`, `LongAdder`, etc.).

### 7.3 Utiliser `ThreadLocal` pour mémoriser des objets lourds

```java
// ❌ ANTI-PATTERN avec virtual threads
private static final ThreadLocal<ObjectMapper> MAPPER =
    ThreadLocal.withInitial(ObjectMapper::new);
```

Avec 100 000 VTs concurrents, vous créez **100 000 `ObjectMapper`**. La mémoire explose. Le rationale du `ThreadLocal` (réutiliser un objet coûteux) supposait un nombre borné de threads.

**Solution** : utiliser un singleton thread-safe (ObjectMapper l'est par défaut), ou un pool d'objets explicite.

### 7.4 `Thread.sleep` long dans un VT pour "polling"

Si vous écrivez :

```java
// ❌ Polling artisanal dans un VT
Thread.ofVirtual().start(() -> {
    while (running) {
        if (queue.hasItem()) process(queue.take());
        Thread.sleep(Duration.ofMillis(100));
    }
});
```

…c'est techniquement valide (le VT se démonte pendant le sleep, libère le carrier), mais c'est sémantiquement bizarre : on a un VT permanent. Pour ce cas, un thread plateforme dédié, ou mieux un `ScheduledExecutorService`, est plus naturel.

### 7.5 Mélanger blocking et reactive

```java
// ❌ Bloquer dans un flux reactor
Mono.fromCallable(() -> {
    return restTemplate.getForObject(url, String.class);  // bloque le thread reactor !
}).subscribeOn(Schedulers.boundedElastic());

// Si on passe à Loom, le pattern devient :
// ❌ Mauvaise migration
Mono.fromCallable(() -> {
    return restTemplate.getForObject(url, String.class);
}).subscribeOn(Schedulers.fromExecutor(virtualThreadExecutor));
```

L'API reactor reste réactive en surface, mais on a réintroduit du blocking en dessous. **Aucun bénéfice net**, juste de la confusion. Choisissez un modèle.

---

## 8. Comment debugger et observer

### 8.1 Détecter le pinning (avant JDK 24)

```bash
java -Djdk.tracePinnedThreads=full -jar app.jar
```

Affiche chaque cas de pinning avec stack trace. Indispensable jusqu'à JDK 23.

### 8.2 Lister tous les virtual threads

```bash
jcmd <pid> Thread.dump_to_file -format=json /tmp/threads.json
```

Le format JSON liste **tous** les threads (plateforme et virtuels), avec leur état actuel. Indispensable quand un VT semble bloqué.

### 8.3 JFR (Java Flight Recorder)

JFR inclut des events spécifiques aux virtual threads :

- `jdk.VirtualThreadStart` / `jdk.VirtualThreadEnd`
- `jdk.VirtualThreadPinned` (toujours utile, même en JDK 24+ pour JNI)
- `jdk.VirtualThreadSubmitFailed`

Activation :

```bash
java -XX:StartFlightRecording=duration=60s,filename=app.jfr,settings=profile \
     -jar app.jar
```

Puis analyse via JMC ou `jfr print`.

### 8.4 Identifier un VT dans une stack trace

`Thread.currentThread()` retourne le `VirtualThread`, pas le carrier. Pour vérifier :

```java
Thread t = Thread.currentThread();
if (t.isVirtual()) {
    System.out.println("Sur virtual thread, nom=" + t.getName());
}
```

Les VTs créés via `Executors.newVirtualThreadPerTaskExecutor` ont des noms par défaut (`""`) — pensez à donner des noms explicites pour le debug :

```java
Thread.ofVirtual().name("import-batch-", 0).start(...);
```

Le préfixe `import-batch-` sera suivi du numéro de séquence, facilitant la corrélation dans les logs.

---

## 9. Intégration Spring Boot

### 9.1 Activation globale (Spring Boot 3.2+)

```yaml
spring:
  threads:
    virtual:
      enabled: true
```

Effet :

- Tomcat utilise un `ExecutorService` à virtual threads pour traiter les requêtes HTTP.
- `@Async` utilise des virtual threads par défaut.
- `RestTemplate` / `WebClient` blocking calls bénéficient automatiquement.

### 9.2 Vérifier l'effet

Dans un controller :

```java
@GetMapping("/echo")
public String echo() {
    Thread t = Thread.currentThread();
    return "isVirtual=" + t.isVirtual() + " name=" + t.getName();
}
```

Si la config est active, le retour sera `isVirtual=true name=virtual-XXX` ou similaire.

### 9.3 HikariCP / JDBC

Bonne nouvelle : HikariCP fonctionne nativement avec virtual threads. Les drivers JDBC modernes (PostgreSQL, MySQL, Oracle récents) utilisent des sockets bloquants qui coopèrent avec Loom.

Attention quand même : **la pool size de HikariCP devient le nouveau goulot**. Si vous avez 5000 VTs concurrents qui veulent une connexion DB et que la pool a 20 connexions, 4980 VTs attendront. Ça reste fluide (ils se démontent) mais le débit est plafonné par la pool, pas par le nb de threads.

```yaml
spring:
  datasource:
    hikari:
      maximum-pool-size: 50  # ajuster en fonction du débit attendu
```

### 9.4 Transactions et thread-affinity

Spring `@Transactional` repose sur un `TransactionSynchronizationManager` qui utilise `ThreadLocal`. C'est encore OK avec virtual threads (chaque VT a son propre `ThreadLocal`), mais consomme du heap proportionnellement au nb de VTs concurrents. À surveiller en charge.

### 9.5 Async tâches longues

```java
@Async
public CompletableFuture<Result> process(Request r) {
    var data = httpClient.send(...);
    var saved = repository.save(data);
    return CompletableFuture.completedFuture(saved);
}
```

Avec `spring.threads.virtual.enabled=true`, chaque `@Async` lance un nouveau VT. Inutile de configurer un pool. Pour des tâches CPU-bound, en revanche, configurez un pool dédié et **n'utilisez pas virtual threads** :

```java
@Configuration
@EnableAsync
public class AsyncConfig {
    @Bean("cpuBoundExecutor")
    public Executor cpuBoundExecutor() {
        return Executors.newFixedThreadPool(Runtime.getRuntime().availableProcessors());
    }
}

// Utilisation
@Async("cpuBoundExecutor")
public CompletableFuture<Long> heavyComputation(byte[] data) { ... }
```

---

## 10. Ce qu'il faut retenir

1. **Un virtual thread est un thread Java sans correspondance 1:1 avec un thread OS**. La JVM en gère des millions sur un petit pool de carrier threads (typiquement = nb de cœurs). Le mécanisme repose sur les *continuations* — sauvegarde et restauration de la pile sur le heap quand le thread va bloquer.

2. **Le bénéfice n'est pas un "gain de perf"** ; c'est un **changement de régime**. On passe de "quelques milliers de connexions concurrentes max" à "des millions". Pour des workloads I/O-bound thread-per-request, c'est le facteur d'amélioration le plus important depuis NIO.

3. **Toute la JDK a été retravaillée** pour que sockets, files, `Thread.sleep`, locks `j.u.c.`, et désormais `synchronized` (JDK 24+) coopèrent avec Loom. Pas de re-implémentation à faire côté application. C'est ce qui rend Loom **invisible** au code utilisateur — et c'est tout l'intérêt.

4. **Le pinning sur `synchronized` est résolu en JDK 24** ([JEP 491](https://openjdk.org/jeps/491)). Si vous êtes encore en JDK 21 et utilisez intensivement Loom, **c'est l'argument principal pour passer à JDK 25 LTS**. JNI/FFM reste pinning mais c'est marginal.

5. **Les anti-patterns à éviter** : pooler des VTs (ils sont jetables), utiliser `ThreadLocal` pour mémoriser des objets lourds (ça explose en mémoire), mélanger avec du reactive (philosophies opposées), mettre du CPU-bound dedans (aucun bénéfice). Le critère discriminant : **est-ce que le code passe la majorité de son temps à bloquer sur du I/O ?** Si oui → Loom. Si non → threads plateforme avec pool dimensionné aux cœurs.

6. **L'arbre de décision pour un tech lead** :

   ```
   Question : ce code passe-t-il > 50% de son temps à attendre du I/O ?
       │
       ├── Oui → ce code peut-il s'exécuter en parallèle massif ?
       │           ├── Oui (web requests, API clients, etc.) → virtual threads
       │           └── Non (event loop unique, scheduler) → thread plateforme dédié
       │
       └── Non (CPU-bound, calcul) → ForkJoinPool ou FixedThreadPool dimensionné aux cœurs
   ```

7. **Côté monitoring**, ne perdez pas de vue les vrais goulots qui peuvent apparaître quand les threads ne sont plus le goulot : la pool JDBC (HikariCP), les rate limiters des APIs externes, la bande passante réseau, les locks applicatifs (même sans pinning, ils sérialisent). C'est souvent le déplacement du goulot qui rend la migration intéressante : on découvre la vraie limite du système.

> **Test mental pour adopter ou non** : sur ce composant précis, est-ce que ma limite actuelle de concurrence vient du nombre de threads disponibles, ou d'une ressource en aval (DB, API tierce, calcul) ? Si c'est le nombre de threads → virtual threads vous délivre. Si c'est en aval → virtual threads ne change rien et masque peut-être un autre problème.
