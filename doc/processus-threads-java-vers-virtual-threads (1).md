# Processus et threads en Java : du modèle classique aux virtual threads

> En Java, on peut créer aussi bien des processus que des threads (à la différence de bash). Quand utiliser quoi ? Pourquoi les threads classiques ont une limite structurelle ? Pourquoi virtual threads est devenu inévitable dès qu'on dépasse quelques milliers d'opérations concurrentes ? Cet article suit le raisonnement pas à pas, avec des exemples concrets pour chaque cas.

---

## Table des matières

- [1. Le point de départ](#1-le-point-de-départ)
- [Schéma fondateur : processus, thread, ce qui est partagé](#schéma-fondateur--processus-thread-ce-qui-est-partagé)
- [2. Créer des processus en Java](#2-créer-des-processus-en-java)
- [3. Cas concrets justifiant l'utilisation de processus](#3-cas-concrets-justifiant-lutilisation-de-processus)
- [4. Créer des threads classiques en Java](#4-créer-des-threads-classiques-en-java)
- [5. Cas concrets justifiant l'utilisation de threads classiques](#5-cas-concrets-justifiant-lutilisation-de-threads-classiques)
- [6. Le problème des threads classiques](#6-le-problème-des-threads-classiques)
- [7. Les solutions historiques et leurs limites](#7-les-solutions-historiques-et-leurs-limites)
- [8. La solution : Virtual Threads (JEP 444)](#8-la-solution--virtual-threads-jep-444)
- [9. Décider entre processus, thread classique, virtual thread](#9-décider-entre-processus-thread-classique-virtual-thread)
- [10. La frontière processus/thread : ce qui est possible, ce qui ne l'est pas](#10-la-frontière-processusthread--ce-qui-est-possible-ce-qui-ne-lest-pas)
- [11. Ce qu'il faut retenir](#11-ce-quil-faut-retenir)

---

## 1. Le point de départ

Contrairement à bash qui ne peut créer que des processus, **Java sait faire les deux** :

- Créer des processus enfants via `ProcessBuilder` ou `Runtime.exec()`.
- Créer des threads via `Thread`, `ExecutorService`, etc.
- Depuis JDK 21, créer des **virtual threads** via `Thread.ofVirtual()` ou `Executors.newVirtualThreadPerTaskExecutor()`.

Le choix n'est pas anodin : chaque option a un coût différent, des propriétés différentes, des cas d'usage différents. L'erreur classique est de prendre l'outil le plus familier (souvent des threads classiques) sans se demander si c'est le bon. Cet article donne les critères concrets.

> **Pré-requis utiles** : si vous n'êtes pas à l'aise avec la différence fondamentale entre processus et thread au niveau OS, l'article *Processus et threads : ce qui les distingue, ce qu'ils coûtent* explique le socle système. On va ici se concentrer sur le **côté Java** de la décision.

---

## Schéma fondateur : processus, thread, ce qui est partagé

Avant d'attaquer Java, fixons visuellement le modèle. Deux règles à retenir :

- **Un thread appartient toujours à un seul processus.** Il ne flotte pas dans l'air ; il vit à l'intérieur d'un processus précis.
- **Un processus contient toujours au moins un thread** (le « thread principal »), et peut en contenir des milliers.

### Un processus avec ses threads — ce qui est partagé, ce qui est privé

```
┌──────────────────────────────────────────────────────────────────────┐
│                                                                        │
│  PROCESSUS  (PID 4321)                                                 │
│  ════════════════════                                                  │
│                                                                        │
│  ┌──────────────────────────────────────────────────────────────────┐ │
│  │  ZONE PARTAGÉE par TOUS les threads de ce processus              │ │
│  │  ─────────────────────────────────────────────────               │ │
│  │                                                                    │ │
│  │   ┌─────────┐  ┌─────────┐  ┌──────────┐  ┌──────────────────┐  │ │
│  │   │  Code   │  │ Données │  │   Heap   │  │  Table des       │  │ │
│  │   │ (.text) │  │ (.data, │  │ (malloc, │  │  descripteurs    │  │ │
│  │   │         │  │  .bss)  │  │   GC)    │  │  (fichiers,      │  │ │
│  │   │         │  │         │  │          │  │   sockets…)      │  │ │
│  │   └─────────┘  └─────────┘  └──────────┘  └──────────────────┘  │ │
│  │                                                                    │ │
│  │   Variables d'environnement  •  cwd  •  uid/gid  •  signaux       │ │
│  └──────────────────────────────────────────────────────────────────┘ │
│                                                                        │
│  ┌─────────────┐    ┌─────────────┐    ┌─────────────┐                │
│  │  THREAD 1   │    │  THREAD 2   │    │  THREAD 3   │                │
│  │  ─────────  │    │  ─────────  │    │  ─────────  │                │
│  │  TID 4321   │    │  TID 4322   │    │  TID 4323   │                │
│  │             │    │             │    │             │                │
│  │  Stack     │    │  Stack     │    │  Stack     │  ← propre à      │
│  │  (≈ 1 Mo)   │    │  (≈ 1 Mo)   │    │  (≈ 1 Mo)   │    chaque       │
│  │             │    │             │    │             │    thread       │
│  │  Registres │    │  Registres │    │  Registres │                │
│  │  CPU        │    │  CPU        │    │  CPU        │                │
│  │             │    │             │    │             │                │
│  │  Program   │    │  Program   │    │  Program   │                │
│  │  Counter   │    │  Counter   │    │  Counter   │                │
│  │             │    │             │    │             │                │
│  │  TLS       │    │  TLS       │    │  TLS       │                │
│  │  (Thread-   │    │  (Thread-   │    │  (Thread-   │                │
│  │   Local     │    │   Local     │    │   Local     │                │
│  │   Storage)  │    │   Storage)  │    │   Storage)  │                │
│  └─────────────┘    └─────────────┘    └─────────────┘                │
│                                                                        │
└──────────────────────────────────────────────────────────────────────┘
```

**Lecture du schéma** :

- Tout ce qui est dans la « zone partagée » (code, heap, fds, env vars) est **visible et modifiable par tous les threads** du processus. Si Thread 1 alloue un objet dans le heap, Thread 2 peut le voir et le manipuler (à la condition d'avoir une référence dessus et de se synchroniser correctement).
- Chaque thread a son **contexte privé** : sa propre stack (donc ses propres variables locales et frames d'appel), ses propres registres CPU (donc son propre "où j'en suis dans l'exécution"), et son propre TLS (`ThreadLocal` en Java).
- Un thread = une entité ordonnançable par l'OS. Sur un CPU à 4 cœurs, 4 threads peuvent s'exécuter simultanément, les autres attendent leur tour.

### Deux processus côte à côte — aucun partage automatique

```
   PROCESSUS A (PID 1000)                  PROCESSUS B (PID 2000)
   ┌──────────────────────────────┐        ┌──────────────────────────────┐
   │  Heap A     Code A   Data A  │        │  Heap B     Code B   Data B  │
   │  FD table A         Env A    │        │  FD table B         Env B    │
   │                              │        │                              │
   │   Threads :                  │        │   Threads :                  │
   │    • Thread A1 (TID 1000)    │        │    • Thread B1 (TID 2000)    │
   │    • Thread A2 (TID 1001)    │        │    • Thread B2 (TID 2001)    │
   │    • Thread A3 (TID 1002)    │        │                              │
   └──────────────┬───────────────┘        └──────────────┬───────────────┘
                  │                                        │
                  └─────── Communication explicite ────────┘
                  pipes  •  sockets  •  shared memory  •  signaux
                            (toujours en passant par le noyau)
```

**Lecture du schéma** :

- Les espaces d'adressage de A et B sont **complètement indépendants**. L'adresse `0x400000` désigne **deux pages physiques différentes** dans A et dans B.
- Le thread A1 **ne peut pas** lire la variable `x` du processus B simplement parce qu'elle est dans la mémoire de B. Il faudrait une communication explicite (pipe, socket, shared memory mappée).
- C'est exactement la base de l'isolation : un bug dans A ne corrompt pas B, un crash dans A ne tue pas B.

### Les deux règles fondamentales en image

```
          UN THREAD APPARTIENT À UN SEUL PROCESSUS

                 ❌ Impossible :
                 ┌──────────┐     ┌──────────┐
                 │ Proc A   │     │ Proc B   │
                 │          │     │          │
                 │    ┌─────┴──┬──┴────┐     │   un thread ne peut
                 │    │ Thread │       │     │   pas s'étaler sur
                 │    └─────┬──┴──┬────┘     │   deux processus
                 │          │     │          │
                 └──────────┘     └──────────┘


          UN PROCESSUS A AU MOINS 1 THREAD (et peut en avoir des milliers)

                 ✅ Cas typiques :
                 ┌──────────────────────────┐
                 │ Processus simple         │
                 │    Thread principal      │       (ex: un script bash)
                 └──────────────────────────┘

                 ┌──────────────────────────────────────┐
                 │ Processus multi-threadé              │
                 │    Thread principal                  │
                 │    Worker 1 ... Worker N             │     (ex: une JVM
                 │    GC thread  •  JIT thread          │      Spring Boot)
                 └──────────────────────────────────────┘
```

Avec ce modèle mental en tête, on peut maintenant attaquer Java.

---

## 2. Créer des processus en Java

L'API standard est `java.lang.ProcessBuilder` (et `Runtime.exec()` historique, qu'on évite désormais).

### L'API en deux lignes

```java
ProcessBuilder pb = new ProcessBuilder("ls", "-la", "/tmp");
Process process = pb.start();
int exitCode = process.waitFor();
```

`ProcessBuilder` permet de configurer :

- La commande et ses arguments.
- Le répertoire de travail (`directory()`).
- Les variables d'environnement (`environment()`).
- La redirection de stdin/stdout/stderr (`redirectInput()`, `redirectOutput()`, etc.).
- Le pipe entre processus (`Redirect.PIPE`).

### Récupérer la sortie

```java
ProcessBuilder pb = new ProcessBuilder("git", "rev-parse", "HEAD");
pb.directory(new File("/home/user/repo"));
pb.redirectErrorStream(true);

Process process = pb.start();
String output = new String(process.getInputStream().readAllBytes(), StandardCharsets.UTF_8);
int exitCode = process.waitFor();

if (exitCode == 0) {
    System.out.println("HEAD = " + output.trim());
}
```

### Pour les opérations longues : éviter les deadlocks

⚠ **Piège classique** : si le processus enfant écrit beaucoup sur stdout, son buffer se remplit et il bloque. Si vous n'avez pas commencé à lire le stdout, vous obtenez un deadlock. La règle : **toujours consommer stdout et stderr en parallèle, ou rediriger vers un fichier**.

```java
ProcessBuilder pb = new ProcessBuilder("./long_command.sh");
pb.redirectOutput(new File("/tmp/output.log"));    // redirection fichier = pas de buffer plein
pb.redirectError(new File("/tmp/error.log"));
Process p = pb.start();
p.waitFor();
```

---

## 3. Cas concrets justifiant l'utilisation de processus

Les processus en Java sont la bonne option dans ces scénarios.

### Cas 1 — Invoquer des outils externes

> Votre application doit convertir des vidéos avec FFmpeg, manipuler des images avec ImageMagick, ou interagir avec un binaire métier (par exemple un outil de transcription PDF).

```java
public void compressVideo(File input, File output) throws Exception {
    ProcessBuilder pb = new ProcessBuilder(
        "ffmpeg", "-i", input.getPath(),
        "-c:v", "libx264", "-preset", "fast",
        "-crf", "23", output.getPath()
    );
    pb.redirectErrorStream(true);
    pb.redirectOutput(new File("/var/log/ffmpeg.log"));
    
    Process p = pb.start();
    if (p.waitFor() != 0) {
        throw new IOException("ffmpeg failed");
    }
}
```

**Pourquoi un processus** : FFmpeg n'est pas une bibliothèque Java. Il n'est disponible que comme binaire natif. Pas le choix.

**Avec un thread** : impossible — vous ne pouvez pas charger un binaire CLI dans votre JVM. Il existe des wrappers JNI (libavcodec) mais c'est complexe et fragile.

### Cas 2 — Exécuter du code utilisateur dans un sandbox

> Vous construisez une plateforme de type LeetCode, GitHub Actions, ou un système de plugins qui exécute du code arbitraire fourni par les utilisateurs.

```java
public TestResult runUserCode(String userCode, String language) throws Exception {
    Path codeFile = Files.createTempFile("user-code-", "." + extensionFor(language));
    Files.writeString(codeFile, userCode);

    ProcessBuilder pb = new ProcessBuilder(
        "docker", "run", "--rm",
        "--memory", "256m", "--cpus", "0.5",
        "--network", "none",
        "--read-only",
        "-v", codeFile.toString() + ":/code:ro",
        imageFor(language),
        "execute", "/code"
    );

    Process p = pb.start();
    boolean finished = p.waitFor(10, TimeUnit.SECONDS);
    if (!finished) {
        p.destroyForcibly();
        return TestResult.timeout();
    }
    return TestResult.from(p.exitValue(), readOutput(p));
}
```

**Pourquoi un processus** : isolement total. Une fuite mémoire dans le code user ne touche pas votre JVM. Un crash, un infinite loop, une tentative d'exploit — tout est confiné par Docker (cgroups, namespaces).

**Avec un thread** : le code user partagerait votre espace mémoire et vos privilèges. Il pourrait lire des données sensibles, planter votre serveur, ou tomber dans une boucle infinie qui consommerait votre CPU. **Inadmissible** pour du code arbitraire.

### Cas 3 — Tâche CPU-intensive avec limites strictes

> Vous offrez un service de transcoding vidéo. Chaque job a un quota : pas plus de 2 Go de RAM, pas plus de 2 cœurs. Si un job déborde, il est tué, pas vos autres jobs.

```java
public void transcodeJob(VideoJob job) throws Exception {
    ProcessBuilder pb = new ProcessBuilder(
        "systemd-run", "--scope",
        "--property=MemoryMax=2G",
        "--property=CPUQuota=200%",
        "ffmpeg", "-i", job.input(), job.output()
    );
    Process p = pb.start();
    if (p.waitFor() != 0) {
        throw new TranscodingException();
    }
}
```

**Pourquoi un processus** : les limites de ressources (cgroups, containers) s'appliquent **au processus**. C'est le grain de Kubernetes, Docker, systemd.

**Avec un thread** : aucune façon simple de limiter un thread Java à 2 Go ou 2 cœurs. Tout thread voit tout le heap, tout le CPU.

### Cas 4 — Versions ou runtimes différents

> Vous avez une application Java 21 mais devez interagir avec un service legacy en Java 8 qui ne peut pas être upgradé (binaires propriétaires, dépendances obsolètes).

```java
public void runLegacyService() throws Exception {
    ProcessBuilder pb = new ProcessBuilder(
        "/opt/jdk8/bin/java",
        "-Xmx512m",
        "-jar", "/opt/legacy/service.jar"
    );
    pb.inheritIO();
    Process p = pb.start();
    p.waitFor();
}
```

**Pourquoi un processus** : chaque JVM est un processus avec ses propres libs, son propre classloader root, sa propre version. Faire cohabiter du Java 8 et du Java 21 dans la même JVM est techniquement impossible.

**Avec un thread** : impossible — un thread vit dans la même JVM, donc la même version Java.

### Cas 5 — Composition d'outils Unix

> Vous voulez utiliser la puissance des outils Unix existants (grep, awk, sort) pour traiter un fichier, depuis votre application Java.

```java
public List<String> top10Errors(File logFile) throws Exception {
    ProcessBuilder pb = new ProcessBuilder(
        "bash", "-c",
        "grep ERROR " + logFile + " | awk '{print $5}' | sort | uniq -c | sort -rn | head -10"
    );
    Process p = pb.start();
    List<String> lines = new BufferedReader(new InputStreamReader(p.getInputStream()))
        .lines().toList();
    p.waitFor();
    return lines;
}
```

**Pourquoi un processus** : ces outils sont déjà écrits, optimisés, testés depuis 50 ans. Pas la peine de réécrire `sort` en Java.

**Avec un thread** : il faudrait reproduire la logique en Java, ce qui demanderait probablement 100 lignes de code pour quelque chose qui tient en une ligne shell.

### Cas 6 — Microservices

> Vous splittez votre monolithe en microservices : service Utilisateurs, service Commandes, service Paiement. Chaque service est une JVM séparée déployée dans son propre container Kubernetes.

C'est **le pattern microservice** : chaque service est un processus indépendant. La communication passe par HTTP/gRPC/Kafka.

**Pourquoi un processus** : isolation des déploiements, scaling indépendant, technologies hétérogènes possibles (un service en Java, un en Go, un en Python), tolérance aux pannes.

**Avec un thread** : ce serait un monolithe, par définition.

---

## 4. Créer des threads classiques en Java

Avant les API, le schéma à avoir en tête : **votre JVM est UN processus OS**, et tous les threads Java que vous créez sont des threads **à l'intérieur** de cette JVM.

```
                        JVM (1 processus OS, PID 5000)
   ┌──────────────────────────────────────────────────────────────────────┐
   │                                                                        │
   │   HEAP JAVA  (partagé entre TOUS les threads de la JVM)               │
   │   ┌──────────────────────────────────────────────────────────────┐   │
   │   │   ApplicationContext Spring  •  Beans  •  Configuration       │   │
   │   │   HikariCP pool de connexions  •  Cache L2 Hibernate          │   │
   │   │   ObjectMapper  •  Logger  •  Métriques Micrometer            │   │
   │   │   Vos entités, DTOs, services métier                          │   │
   │   └──────────────────────────────────────────────────────────────┘   │
   │                                                                        │
   │   THREADS DE LA JVM                                                   │
   │                                                                        │
   │   ┌── Threads applicatifs ─────────┐  ┌── Threads runtime JVM ───┐    │
   │   │  http-nio-exec-1 … exec-200    │  │  GC Worker 1 … 8         │    │
   │   │  scheduling-1 … 10  (@Scheduled)│  │  C2 CompilerThread (JIT) │    │
   │   │  Hikari Housekeeper             │  │  Reference Handler       │    │
   │   │  Threads @Async                 │  │  Finalizer               │    │
   │   │  Kafka consumer threads         │  │  Common Cleaner          │    │
   │   └─────────────────────────────────┘  └──────────────────────────┘    │
   │                                                                        │
   └──────────────────────────────────────────────────────────────────────┘

   Conséquences pratiques :
   • Un thread Tomcat qui plante peut tuer toute la JVM (segfault, OOM)
   • Tous les threads voient les mêmes beans, la même config, le même cache
   • Quand on dit "200 threads HTTP", on parle bien de 200 threads OS réels
     vivant dans le même processus JVM
   • Si on lance 5 instances de l'appli (5 JVMs), on a 5 PROCESSUS distincts
     avec 200 threads chacun = 1000 threads OS au total
```

Cette vision explique pourquoi Spring, Hibernate, HikariCP marchent si bien : tous leurs composants partagent le heap de la JVM. C'est aussi pourquoi un seul `synchronized` mal placé peut sérialiser des dizaines de threads — ils sont tous dans la même mémoire.

### L'API a évolué — voici les options modernes

### Création directe (rare en production)

```java
Thread t = new Thread(() -> {
    System.out.println("Hello from thread");
});
t.start();
t.join();
```

Utile pour des cas ponctuels mais on préfère un `ExecutorService` qui gère la durée de vie.

### Avec un ExecutorService

```java
try (ExecutorService executor = Executors.newFixedThreadPool(10)) {
    for (int i = 0; i < 100; i++) {
        executor.submit(() -> doWork());
    }
}   // shutdown automatique avec try-with-resources (JDK 19+)
```

Pools courants :

- `newFixedThreadPool(n)` — pool fixe à n threads.
- `newCachedThreadPool()` — pool dynamique, threads recyclés ou créés à la demande.
- `newSingleThreadExecutor()` — un seul thread, garantit l'ordre d'exécution.
- `newScheduledThreadPool(n)` — pool avec scheduling (équivalent de `setInterval`).

### Avec CompletableFuture

```java
CompletableFuture<String> future = CompletableFuture
    .supplyAsync(() -> fetchData())
    .thenApply(data -> transform(data))
    .thenApply(transformed -> save(transformed));

String result = future.join();
```

Utilise par défaut le `ForkJoinPool.commonPool()`, ou un executor passé en paramètre.

---

## 5. Cas concrets justifiant l'utilisation de threads classiques

Les threads sont le bon choix dans ces scénarios — **à condition que la concurrence reste modérée** (qu'on définira en section 6).

### Cas 1 — Calcul parallèle sur des données partagées en mémoire

> Vous avez un tableau de 100 millions d'entiers à sommer, ou une matrice à multiplier, ou un grand corpus de texte à indexer.

```java
public long sumParallel(int[] data) {
    return Arrays.stream(data).parallel().sum();
}

// Ou avec ForkJoinPool explicite
public long sumParallel(int[] data) {
    ForkJoinPool pool = new ForkJoinPool(8);  // 8 threads
    try {
        return pool.submit(() -> 
            Arrays.stream(data).parallel().sum()
        ).get();
    } finally {
        pool.shutdown();
    }
}
```

**Pourquoi des threads classiques** : 
- Calcul **CPU-bound** : pas de blocage I/O, virtual threads n'apportent rien.
- Données **partagées en mémoire** : un seul tableau, pas de copie entre threads.
- Concurrence modérée : 8-16 threads (= nombre de cœurs), pas 10 000.

**Pourquoi pas un processus** : il faudrait copier les 400 Mo de tableau dans chaque processus. La copie prendrait plus de temps que le calcul lui-même.

**Pourquoi pas virtual threads** : virtual threads est conçu pour multiplexer beaucoup de tâches en attente d'I/O sur peu de carriers. Sur du CPU-bound, chaque virtual thread monopolise son carrier — on n'a pas plus de parallélisme qu'avec des threads classiques, et on ajoute l'overhead de gestion des virtual threads.

### Cas 2 — Pipeline producteur-consommateur in-memory

> Vous parsez un gros fichier en streaming : étape 1 lit, étape 2 transforme, étape 3 écrit en DB. Chaque étape sur son thread, queues entre elles.

```java
BlockingQueue<RawRecord> parseQueue = new LinkedBlockingQueue<>(1000);
BlockingQueue<EnrichedRecord> writeQueue = new LinkedBlockingQueue<>(1000);

try (ExecutorService pool = Executors.newFixedThreadPool(3)) {
    pool.submit(() -> readFile(parseQueue));         // producteur
    pool.submit(() -> transformAll(parseQueue, writeQueue));  // transformateur
    pool.submit(() -> writeAll(writeQueue));         // consommateur
}
```

**Pourquoi des threads classiques** : 
- 3 threads = 3 rôles bien définis.
- Communication par référence à travers la `BlockingQueue` — gratuit, pas de sérialisation.
- Pas de scaling massif requis : c'est un pipeline, pas un serveur.

**Pourquoi pas un processus** : impossible de passer des objets Java entre processus sans sérialiser.

### Cas 3 — Tâches de fond dans une application Java

> Spring Boot avec `@Scheduled` (nettoyage cache, envoi de rappels, refresh de tokens), `@Async` (envoi d'email, génération de PDF), watchers de configuration.

```java
@Component
public class CacheCleaner {

    @Scheduled(fixedRate = 60_000)
    public void cleanExpiredEntries() {
        cache.purgeExpired();
    }
}

@Service
public class EmailService {

    @Async
    public void sendWelcomeEmail(User user) {
        mailer.send(emailTemplate.render(user));
    }
}
```

**Pourquoi des threads classiques** : 
- Tâches peu nombreuses (quelques dizaines max).
- Accès aux mêmes beans Spring, mêmes pools de connexion, mêmes caches.
- Pas de besoin de millions d'instances.

**Note importante** : **dès qu'il y a beaucoup d'`@Async` simultanés** (par exemple, envoi de notifications en bulk à des millions d'utilisateurs), on bascule sur virtual threads (voir Spring Boot 3.2+).

### Cas 4 — Background work dans une application desktop / mobile

> Application JavaFX ou Android. Le thread UI ne doit jamais bloquer. Une tâche longue (lecture DB locale, appel réseau, calcul) doit s'exécuter ailleurs.

```java
@FXML
public void onLoadDataClicked() {
    progressBar.setVisible(true);
    
    Task<List<Item>> task = new Task<>() {
        @Override
        protected List<Item> call() throws Exception {
            return repository.findAll();  // bloque ~2s
        }
    };
    
    task.setOnSucceeded(e -> {
        listView.getItems().setAll(task.getValue());
        progressBar.setVisible(false);
    });
    
    new Thread(task).start();
}
```

**Pourquoi des threads classiques** : un seul thread de fond suffit. Communication avec l'UI via `Platform.runLater()` (JavaFX) ou équivalent. Pas de scaling massif.

### Cas 5 — Serveur HTTP "classique" à charge modérée

> Application interne d'entreprise, ~50-100 utilisateurs concurrents, avec Tomcat ou Jetty.

```java
@RestController
public class UserController {

    @GetMapping("/users/{id}")
    public User getUser(@PathVariable Long id) {
        return userRepository.findById(id).orElseThrow();
    }
}
```

**Pourquoi des threads classiques** : 
- 200 threads dans le pool Tomcat suffisent largement.
- Communication avec la DB synchrone (HikariCP + JDBC).
- Le code reste lisible, pas de callbacks.

**Quand basculer sur virtual threads** : si la charge devient importante (>1000 connexions concurrentes), ou si vous découvrez que les requêtes passent leur temps à attendre des API externes lentes. Voir section 8.

---

## 6. Le problème des threads classiques

Tout ce qu'on a vu jusqu'ici marche bien — **dans la limite de quelques centaines de threads**. Au-delà, on rencontre des problèmes structurels qui ne se résolvent pas en ajustant des paramètres.

### Problème 1 — Le coût mémoire

Chaque thread Java a une stack réservée. Par défaut sur Linux 64-bit :

- 1 Mo de stack réservée par thread (`-Xss1m`, défaut).
- Quelques ko engagés au démarrage, peut grossir.

Sur 1000 threads, c'est ~1 Go de stack réservée. Sur 10 000 threads, 10 Go — au-delà de ce que la plupart des conteneurs allouent. On atteint :

```
java.lang.OutOfMemoryError: unable to create native thread:
    possibly out of memory or process/resource limits reached
```

Et même si la mémoire suffit, on touche d'autres limites OS : `vm.max_map_count`, `ulimit -u`, etc.

**Conclusion** : on plafonne en pratique à ~5000-10000 threads par JVM.

### Problème 2 — Le coût des context switches

Le scheduler Linux (CFS) ordonnance toutes les `task_struct` runnable. À 10 000 threads :

- Un context switch coûte 1-5 µs brut + perte de cache TLB.
- À 100 000 switches/seconde, on consomme 50 % d'un cœur **juste pour switcher**, sans faire de travail utile.
- La latence P99 et P999 explose parce que chaque thread doit attendre son tour.

C'est invisible à faible charge, mais devient le goulot dominant à haute charge.

### Problème 3 — Le dilemme du dimensionnement du pool

Avec un thread pool fixe (le pattern dominant), on doit choisir une taille :

- **Trop petit** (50 threads) → throughput plafonné. Si chaque requête attend 200 ms une réponse DB, on plafonne à 250 req/s. Inutile que la machine soit puissante.
- **Trop grand** (5000 threads) → consommation mémoire, context switches, dégradation P99.
- **Le juste milieu** ? Dépend du workload, change avec la charge, dépend des latences en aval qui varient.

La formule classique « `n_threads = n_cores × (1 + wait_time / compute_time)` » suppose une connaissance précise du ratio attente/calcul. En pratique, c'est de la divination.

### Problème 4 — Le mur de la concurrence I/O-bound

Le scénario qui révèle vraiment le problème : une appli web qui fait 5 appels API en aval par requête.

```java
@GetMapping("/dashboard/{userId}")
public Dashboard dashboard(@PathVariable Long userId) {
    User user = userService.find(userId);              // 50 ms
    Profile profile = profileService.find(userId);     // 80 ms
    List<Order> orders = orderService.list(userId);    // 120 ms
    Balance balance = accountService.balance(userId);  // 60 ms
    List<Notification> notifs = notifService.list(userId); // 40 ms
    return new Dashboard(user, profile, orders, balance, notifs);
}
```

Total : 350 ms par requête, dont **99 % d'attente**. Avec un pool Tomcat de 200 threads :

- Capacité théorique : 200 / 0.35 ≈ 570 req/s.
- Sous pic à 1000 req/s : le pool sature, les requêtes attendent dans la file, latence P99 explose.

L'ironie : la CPU est à 5 % d'utilisation. On a une machine qui peut traiter plus, mais on bloque sur **le nombre de threads disponibles**.

C'est ce mur qui a motivé toutes les solutions historiques — puis virtual threads.

---

## 7. Les solutions historiques et leurs limites

Avant virtual threads, on avait trois pistes principales pour scaler au-delà du modèle thread-per-request. Chacune a un coût.

### 7.1 NIO + selectors (Netty, Vert.x, Spring WebFlux niveau bas)

```java
ServerSocketChannel server = ServerSocketChannel.open();
server.configureBlocking(false);
Selector selector = Selector.open();
server.register(selector, SelectionKey.OP_ACCEPT);

while (true) {
    selector.select();
    for (SelectionKey key : selector.selectedKeys()) {
        if (key.isAcceptable()) acceptNew(key);
        else if (key.isReadable()) handleRead(key);
        else if (key.isWritable()) handleWrite(key);
    }
}
```

**Le principe** : un seul thread surveille des milliers de sockets via `epoll`. Quand un socket a des données, le thread les traite et passe au suivant.

**Le coût** : 
- Modèle de programmation **event-driven** complètement différent.
- Pas de stack trace causale.
- Une opération bloquante accidentelle (`logger.info("…")` qui fait du I/O disque) tue tout le serveur.

**En pratique** : pour les experts. Netty est utilisé par Cassandra, Hadoop, beaucoup de drivers. Pas pour le code métier au quotidien.

### 7.2 CompletableFuture

```java
public CompletableFuture<Dashboard> dashboard(Long userId) {
    return userService.findAsync(userId).thenCompose(user ->
        profileService.findAsync(userId).thenCompose(profile ->
            orderService.listAsync(userId).thenCompose(orders ->
                accountService.balanceAsync(userId).thenCompose(balance ->
                    notifService.listAsync(userId).thenApply(notifs ->
                        new Dashboard(user, profile, orders, balance, notifs)
                    )
                )
            )
        )
    );
}
```

**Le principe** : décrire une chaîne d'opérations asynchrones, exécutée par un pool d'executor.

**Le coût** : 
- Code « cascadé » difficile à lire (pyramid of doom).
- Gestion d'erreur tortueuse (`exceptionally`, `handle`).
- Stack traces qui ne montrent plus le chemin causal.
- L'API « colore » votre code : une méthode async appelle des méthodes async, par contagion.

### 7.3 Spring WebFlux / Reactor

```java
@GetMapping("/dashboard/{userId}")
public Mono<Dashboard> dashboard(@PathVariable Long userId) {
    return Mono.zip(
        userService.find(userId),
        profileService.find(userId),
        orderService.list(userId).collectList(),
        accountService.balance(userId),
        notifService.list(userId).collectList()
    ).map(tuple -> new Dashboard(
        tuple.getT1(), tuple.getT2(), tuple.getT3(), 
        tuple.getT4(), tuple.getT5()
    ));
}
```

**Le principe** : programmation réactive avec `Mono` / `Flux`. Tout est non-bloquant, exécuté sur un petit pool d'event loops.

**Le coût** :
- **Tout** doit être réactif : si une méthode appelée n'est pas réactive, vous bloquez un event loop et c'est la catastrophe.
- Drivers DB réactifs (R2DBC) au lieu de JDBC.
- Migration coûteuse depuis une appli MVC classique.
- Debugging difficile : pas de variables locales lisibles, pas de stack trace utile.
- Performance souvent en deçà de WebFlux **+** plus de complexité.

### Le constat commun

Toutes ces solutions résolvent le problème de scaling mais imposent un **changement de paradigme**. Le code n'est plus le « modèle bloquant lisible » qu'on enseigne en école. On paye en complexité ce qu'on gagne en débit.

---

## 8. La solution : Virtual Threads (JEP 444)

Virtual threads, finalisés en JDK 21, résolvent le problème **sans changer le paradigme**.

### Le principe en une phrase

Au lieu de **changer le modèle de programmation** (devenir asynchrone), on **change ce qu'un Thread est en interne**. Le code reste bloquant et lisible. La JVM s'occupe de multiplexer les milliers de virtual threads sur un petit nombre de threads OS (les *carrier threads*).

### Le changement de modèle, visuellement

```
   ┌─ MODÈLE CLASSIQUE (1:1) ──────┐    ┌─ MODÈLE VIRTUAL THREADS (M:N) ─┐
   │                                │    │                                  │
   │   1 Thread Java = 1 Thread OS  │    │   N virtual threads multiplexés  │
   │                                │    │   sur M carrier threads          │
   │                                │    │   (M = nombre de cœurs)          │
   │                                │    │                                  │
   │   Thread Java 1 ─► Thread OS 1 │    │    VT₁  VT₂  VT₃  …  VT₁₀₀₀     │
   │   Thread Java 2 ─► Thread OS 2 │    │      \   |   /         /         │
   │   Thread Java 3 ─► Thread OS 3 │    │       \  |  /         /          │
   │       …               …        │    │        ▼ ▼ ▼         ▼           │
   │   Thread Java N ─► Thread OS N │    │   ┌──────────────────────┐       │
   │                                │    │   │  Scheduler           │       │
   │                                │    │   │  (ForkJoinPool)      │       │
   │                                │    │   └──────┬──────┬────────┘       │
   │                                │    │          │      │                │
   │                                │    │      ┌───▼──┐ ┌─▼────┐           │
   │                                │    │      │ CT₁  │ │ CT₂  │   …       │
   │                                │    │      │      │ │      │           │
   │                                │    │      │ OS   │ │ OS   │           │
   │                                │    │      │ thrd │ │ thrd │           │
   │                                │    │      └──────┘ └──────┘           │
   │                                │    │       CT = Carrier Thread        │
   │                                │    │       (vrai thread OS)           │
   │                                │    │                                  │
   │   Coût : ~1 Mo / thread        │    │   Coût VT démonté :              │
   │   Plafond : ~5 000 threads     │    │     ~quelques centaines d'octets │
   │                                │    │   Plafond : des MILLIONS de VT   │
   │                                │    │                                  │
   └────────────────────────────────┘    └──────────────────────────────────┘
```

**Lecture du schéma** :

- **Classique** : chaque `new Thread()` Java déclenche un `pthread_create` qui crée un vrai thread OS. Coût mémoire et limites OS s'appliquent directement.
- **Virtual** : `Thread.ofVirtual().start()` crée un objet léger (le VT) sans thread OS. Le scheduler (un `ForkJoinPool` interne, par défaut dimensionné au nombre de cœurs) **monte** un VT sur un **carrier thread** (= un vrai thread OS) pour l'exécuter. Quand le VT va bloquer sur du I/O, il est **démonté** : sa pile est sauvée sur le heap, le carrier devient libre pour servir un autre VT.
- C'est **le même `Thread` Java côté API** — votre code voit `Thread.currentThread()` retourner un objet `Thread` dans les deux cas. La différence est interne à la JVM.

### Le même code, en virtual threads

Reprenons le scénario du dashboard. Voici la version classique :

```java
@GetMapping("/dashboard/{userId}")
public Dashboard dashboard(@PathVariable Long userId) {
    User user = userService.find(userId);
    Profile profile = profileService.find(userId);
    List<Order> orders = orderService.list(userId);
    Balance balance = accountService.balance(userId);
    List<Notification> notifs = notifService.list(userId);
    return new Dashboard(user, profile, orders, balance, notifs);
}
```

Avec un Spring Boot 3.2+ et `spring.threads.virtual.enabled=true`, **ce code ne change pas d'une virgule**. Mais :

- Chaque requête HTTP entrante est traitée sur un virtual thread.
- Quand le code attend `userService.find(...)`, le virtual thread est démonté de son carrier. Le carrier sert une autre requête.
- À 5000 requêtes concurrentes, on a 5000 virtual threads, multiplexés sur ~12 carriers (= nombre de cœurs).
- La machine peut servir des milliers de connexions sans saturer.

### Si on veut paralléliser les 5 appels

```java
@GetMapping("/dashboard/{userId}")
public Dashboard dashboard(@PathVariable Long userId) throws Exception {
    try (var scope = StructuredTaskScope.open()) {
        var user    = scope.fork(() -> userService.find(userId));
        var profile = scope.fork(() -> profileService.find(userId));
        var orders  = scope.fork(() -> orderService.list(userId));
        var balance = scope.fork(() -> accountService.balance(userId));
        var notifs  = scope.fork(() -> notifService.list(userId));
        scope.join();
        return new Dashboard(user.get(), profile.get(), orders.get(), 
                             balance.get(), notifs.get());
    }
}
```

Les 5 appels partent en parallèle (chacun sur son virtual thread), on attend qu'ils finissent tous, on assemble. Latence totale = max des 5 = 120 ms au lieu de 350 ms.

Comparé à `CompletableFuture` :
- Pas de cascade `thenCompose`.
- Stack trace claire (un virtual thread = une stack visible).
- Gestion d'erreur en `try/catch` classique.
- Si un fork échoue, les autres sont **annulés automatiquement** (concurrence structurée).

### Le bénéfice net

- **Code aussi lisible** que le code MVC bloquant.
- **Scaling à des millions** de connexions concurrentes.
- **Pas de refactor** monumental d'une appli existante.
- **Mêmes outils** (debugger, profiler, JFR, MDC, stack traces).

C'est pour ça que virtual threads est **le changement le plus important** du Java moderne sur la concurrence — il rend l'asynchronisme implicite, géré par la JVM, alors que tous les modèles précédents le rendaient explicite et viral.

### Quand virtual threads ne suffit pas

Rappel des cas où virtual threads n'apporte rien :

- **CPU-bound** : pas d'attente à multiplexer, utilisez un pool dimensionné aux cœurs.
- **Tâches longues monolithiques** : un virtual thread non démonté occupe son carrier comme un thread classique.
- **Pinning JNI/FFM** : code natif épingle encore.

Pour le détail, voir l'article dédié *Virtual Threads (JEP 444) — Comprendre en profondeur*.

---

## 9. Décider entre processus, thread classique, virtual thread

Voici une table de décision basée sur les critères qu'on a vus.

| Situation | Choix | Pourquoi |
|---|---|---|
| Invoquer un binaire externe (ffmpeg, git, docker) | **Processus** | Pas une lib Java |
| Exécuter du code utilisateur arbitraire | **Processus** (sandbox) | Isolation sécurité |
| Limites de ressources strictes (cgroups, container) | **Processus** | Granularité du système |
| Versions différentes de JDK ou de libs natives | **Processus** | Cohabitation impossible en JVM |
| Microservices (déploiement indépendant) | **Processus** | Architecture distribuée |
| Composition d'outils Unix (grep, awk, sort) | **Processus** | Réutiliser l'existant |
| Calcul CPU-bound parallèle sur données partagées | **Threads classiques** | Pool dimensionné aux cœurs |
| Pipeline producer-consumer in-memory | **Threads classiques** | Peu de threads, communication gratuite |
| Tâches de fond dans une appli (`@Scheduled`, `@Async`) | **Threads classiques** | Quantité modérée |
| UI background work (JavaFX, Android) | **Threads classiques** | 1-2 threads suffisent |
| Serveur HTTP charge modérée (~100 req/s) | **Threads classiques** | Pool Tomcat 200 thread OK |
| **Serveur HTTP charge élevée (>1000 req/s)** | **Virtual threads** | Au-delà du mur classique |
| **Microservice qui orchestre plusieurs APIs en aval** | **Virtual threads** | Concurrence I/O-bound massive |
| **Test de charge interne (1000+ clients simultanés)** | **Virtual threads** | Création massive simple |
| Workflow distribué (orchestrer 10+ étapes I/O) | **Virtual threads** + `StructuredTaskScope` | Concurrence structurée |
| Consumer Kafka avec traitement par message | **Virtual threads** | Beaucoup de messages, traitement I/O-bound |

---

## 10. La frontière processus/thread : ce qui est possible, ce qui ne l'est pas

Une question revient souvent quand on voit cohabiter `Thread` et `ProcessBuilder` dans la même API Java : *"Puisque je peux créer un processus enfant depuis Java, est-ce que je peux aussi créer un thread directement dans ce processus enfant, lié à lui plutôt qu'à la JVM ?"*

La réponse est **non**, et c'est une règle absolue qui mérite d'être comprise en profondeur, parce qu'elle découle directement du modèle de sécurité du noyau — pas d'une limitation de Java.

### 10.1 Rappel : le thread est une notion du noyau

Tous les threads, dans tous les langages, sont au final des entités gérées par le noyau de l'OS. Sur Linux, c'est une `task_struct` créée par le syscall `clone()`. Les API haut niveau ne font qu'envelopper ce syscall :

| Langage | API utilisée | Sous le capot |
|---|---|---|
| C | `pthread_create()` | → `clone(CLONE_VM \| CLONE_THREAD \| …)` |
| Java | `new Thread().start()` | → code natif JVM → `pthread_create()` → `clone()` |
| Python | `threading.Thread()` | → CPython → `pthread_create()` → `clone()` |
| Go | runtime crée des "M" (kernel threads) | → `pthread_create()` → `clone()` |
| Java Loom | scheduler crée des carriers | → `pthread_create()` → `clone()` |

**Aucun langage ne peut "créer un thread" sans passer par le noyau.** Tout ce qui ressemble à un thread mais évite le syscall (goroutines, virtual threads, fibres Lua) est en réalité un **objet logique multiplexé** sur de vrais threads OS — comme on l'a vu pour les virtual threads.

### 10.2 Tous les threads Java appartiennent au processus JVM

Quand votre code Java exécute `new Thread(...).start()`, voici la chaîne d'événements :

```
JVM (processus PID 5000)
    │
    │ new Thread(runnable).start()
    │       │
    │       ▼
    │   code natif JVM  (java.lang.Thread.start0)
    │       │
    │       ▼
    │   pthread_create()  (libpthread)
    │       │
    │       ▼
    │   clone(CLONE_VM | CLONE_THREAD | CLONE_FILES | …)  ◄── SYSCALL au noyau
    │       │
    │       ▼
    └── Nouvelle task_struct DANS le processus 5000
        (même TGID = 5000, nouveau TID)
```

Les flags `CLONE_VM | CLONE_THREAD` disent au noyau : *« crée une nouvelle task qui partage l'espace d'adressage du processus appelant et qui fait partie de son thread group »*. C'est la définition exacte de **"thread dans ce processus"**.

Vérification empirique au `strace` :

```bash
$ strace -f -e trace=clone3 java MyApp 2>&1 | head -10
clone3({flags=CLONE_VM|CLONE_FS|CLONE_FILES|CLONE_SIGHAND|CLONE_THREAD|...}) = 6781
clone3({flags=CLONE_VM|...}) = 6782
clone3({flags=CLONE_VM|...}) = 6783
```

Les TIDs 6781, 6782, 6783 sont **toutes les nouvelles tasks du même processus JVM**. La JVM ne peut pas créer de thread ailleurs qu'à l'intérieur d'elle-même.

### 10.3 On ne peut pas injecter un thread dans un autre processus

C'est ici que la question initiale trouve sa réponse définitive. La règle, valable pour tous les langages sur tous les OS modernes :

> **Un processus crée ses propres threads. Personne — aucun langage, aucune API — ne peut "injecter" des threads dans un autre processus.**

C'est une **frontière de sécurité du noyau**. Imaginez le contraire : n'importe quel processus pourrait insérer du code exécutable dans `sshd`, votre navigateur, votre base de données, en y créant un thread arbitraire. Ce serait une catastrophe de sécurité. Le noyau l'interdit par construction.

Démonstration en Java :

```java
public class ParentApp {
    public static void main(String[] args) throws Exception {
        // ✅ Thread créé dans la JVM courante → vit dans son PID
        Thread localThread = new Thread(() -> doWork());
        localThread.start();

        // ✅ Création d'un processus enfant
        Process childProcess = new ProcessBuilder("java", "-jar", "ChildApp.jar").start();
        // childProcess est un NOUVEAU processus, avec son propre PID
        // C'est une JVM séparée, avec son propre heap et ses propres threads

        // ❌ AUCUNE API Java ne permet d'écrire quelque chose comme :
        //    childProcess.createThreadInside(() -> ...);
        //
        // Cela n'existe pas, et ne peut pas exister sans violer
        // l'isolation des processus du noyau.

        childProcess.waitFor();
    }
}
```

### 10.4 Ce qu'on peut faire à la place

La bonne approche est de **laisser le processus enfant créer ses propres threads** dans son propre code :

```java
// Dans JVM A (PID 5000) — lance JVM B
Process p = new ProcessBuilder("java", "-jar", "ChildApp.jar").start();

// Dans JVM B (PID 5001) — code source de ChildApp
public class ChildApp {
    public static void main(String[] args) {
        // Ces threads sont créés par JVM B, dans PID 5001
        // JVM A n'a aucun pouvoir dessus
        Thread t1 = new Thread(() -> handleWork1());
        Thread t2 = new Thread(() -> handleWork2());
        t1.start();
        t2.start();
    }
}
```

Visuellement :

```
   JVM A (PID 5000)                     JVM B (PID 5001) — lancée par A
   ┌────────────────────────────┐       ┌────────────────────────────┐
   │ Heap A                     │       │ Heap B                     │
   │                            │       │                            │
   │ Threads de A :             │       │ Threads de B :             │
   │  • main (TID 5000)         │       │  • main (TID 5001)         │
   │  • Thread A1               │       │  • Thread B1               │
   │  • Thread A2               │       │  • Thread B2               │
   │                            │       │                            │
   │ Process p ─────────────────────► Process enfant 5001            │
   │   .start()                 │       │  (JVM B est lancée et       │
   │   .waitFor()               │       │   crée ses propres threads) │
   └────────────────────────────┘       └────────────────────────────┘

   A ne peut PAS créer Thread B1 ou Thread B2.
   Seul le code exécuté DANS B (et donc par le processus B lui-même)
   peut créer des threads de B.
```

### 10.5 Comment A et B communiquent en pratique

Puisqu'on ne peut pas partager des threads ni de la mémoire entre A et B (sauf `mmap` partagé explicite, rare), la communication passe par les canaux IPC classiques exposés en Java :

```java
Process p = new ProcessBuilder("java", "-jar", "ChildApp.jar").start();

// A écrit sur le stdin de B
p.getOutputStream().write("hello\n".getBytes());
p.getOutputStream().flush();

// A lit le stdout de B
byte[] response = p.getInputStream().readNBytes(100);

// A peut envoyer un signal à B pour le faire mourir
p.destroy();          // SIGTERM (poli)
p.destroyForcibly();  // SIGKILL (immédiat)

// A peut attendre la fin de B et lire son code de sortie
int exitCode = p.waitFor();

// API plus sophistiquée : Process.onExit() retourne un CompletableFuture
p.onExit().thenAccept(process ->
    System.out.println("Child exited with: " + process.exitValue())
);
```

Plus généralement, deux processus indépendants communiquent par :

- **stdin/stdout/stderr** (le plus simple, via `ProcessBuilder`)
- **sockets** TCP/UDP/Unix Domain
- **fichiers ou pipes nommés**
- **shared memory** explicite (via `mmap` ou la FFM API en JDK 22+)
- **queues de messages** (Kafka, RabbitMQ — c'est essentiellement l'architecture microservices)

Tout passe par le noyau, contrairement à la communication entre threads d'un même processus (qui est juste une lecture/écriture de variable).

### 10.6 La règle absolue, en trois lignes

```
       UN PROCESSUS CRÉE SES PROPRES THREADS.
       UN PROCESSUS NE PEUT PAS CRÉER DE THREAD DANS UN AUTRE PROCESSUS.
       UN THREAD VIT ET MEURT À L'INTÉRIEUR DE SON PROCESSUS.
```

Valable pour Java, C, Python, Go, Rust, n'importe quel langage tournant sur un OS moderne. Cette règle découle du **modèle de sécurité du noyau**, pas d'une limitation des langages.

### 10.7 Trois corollaires pratiques

**Corollaire 1** — *Si vous voulez "plus de threads quelque part", créez plus de threads dans votre processus.* Si vous voulez les **isoler** d'autres tâches, créez un **nouveau processus** qui à son tour créera **ses** threads. Vous ne pouvez pas faire les deux dans un seul mouvement.

**Corollaire 2** — *La JVM est l'univers de threads de votre application.* Tous les threads Java de votre appli vivent dans **une seule** JVM. Si cette JVM meurt (OutOfMemoryError, `kill -9`, exit du processus), **tous** ces threads meurent instantanément. C'est pour ça que le *crash containment* se fait au niveau du processus, jamais au niveau du thread.

**Corollaire 3** — *Les microservices sont une application de cette règle*. Quand vous déployez 5 services Spring Boot, vous avez 5 processus JVM indépendants. Chacun a ses ~200 threads Tomcat. Ils communiquent par HTTP/gRPC/Kafka, jamais par références d'objets partagées. C'est plus lourd en orchestration, mais c'est la contrepartie d'une vraie isolation : un service peut tomber sans entraîner les autres.

### 10.8 Note pour les curieux : l'exception théorique de `clone()` Linux

Sur Linux, le syscall `clone()` accepte de nombreux flags. La JVM utilise `CLONE_VM | CLONE_THREAD` pour les threads, et essentiellement aucun flag pour les processus. Il existe une combinaison rarement utilisée — `CLONE_VM` **sans** `CLONE_THREAD` — qui crée une `task_struct` partageant la mémoire d'un autre processus, **sans** appartenir à son thread group.

C'est une zone grise utilisée par très peu de runtime (anciens green threads de certaines JVMs expérimentales, manipulations de bas niveau type CRIU pour checkpointing). En pratique :

- **Aucun runtime moderne** ne l'expose (ni la JVM, ni Python, ni Go, ni Rust).
- **Aucune API standard** ne le permet directement.
- **Aucun langage** ne le considère idiomatique.

Considérez donc que **pour 100 % des cas pratiques**, la règle de la section 10.6 est absolue. Cette mention existe uniquement pour anticiper la question *"mais techniquement, n'est-ce pas possible avec un syscall exotique ?"* — réponse : possible mais sans intérêt pratique, et impossible depuis du code Java standard.

---

## 11. Ce qu'il faut retenir

1. **Java sait créer aussi bien des processus que des threads**, ce qui est plus que ce que peut faire bash. Le choix entre les deux n'est pas une question de préférence mais de **propriété du problème** : isolation, ressources partagées, granularité de scaling, type de charge (CPU vs I/O).

2. **Les processus en Java** sont la bonne réponse pour invoquer des outils externes, isoler du code à risque, mixer des runtimes différents, ou architecturer des microservices. L'API `ProcessBuilder` est la voie moderne — attention au piège du buffer plein sur stdout/stderr.

3. **Les threads classiques en Java** restent la bonne réponse pour le calcul CPU-bound parallèle, les pipelines in-memory, les tâches de fond modérées, et les serveurs HTTP à charge modérée. Mais ils ont une limite structurelle : ils sont chers (~1 Mo de stack chacun) et ne scalent pas au-delà de quelques milliers d'instances.

4. **Le mur des threads classiques** se manifeste sur les workloads I/O-bound à forte concurrence : serveur HTTP qui appelle plusieurs APIs en aval, microservice qui doit servir des milliers de connexions simultanées. Le pool de threads devient le goulot, alors que la CPU et le réseau sont sous-utilisés.

5. **Les solutions historiques** (NIO event loops, `CompletableFuture`, WebFlux/Reactor) résolvent le problème mais imposent un changement de paradigme : le code n'est plus bloquant lisible, il devient asynchrone, viral, difficile à déboguer. C'est un coût en complexité qui freine l'adoption.

6. **Virtual threads (JEP 444)** est la solution qui ne demande pas ce sacrifice : on garde le code bloquant lisible, la JVM s'occupe du multiplexing en interne. C'est la raison pour laquelle Spring Boot 3.2+, Tomcat 11, Helidon Nima et bien d'autres ont basculé. Pour les workloads I/O-bound à forte concurrence, **virtual threads est devenu le défaut sensé**.

7. **Virtual threads ne remplace pas les threads classiques partout**. Pour le CPU-bound, les tâches longues monolithiques, ou les pools de connexions thread-bound, les threads classiques restent appropriés. Le critère discriminant : **est-ce que cette tâche passe la majorité de son temps à bloquer sur du I/O ?** Si oui → virtual thread. Si non → thread classique avec pool dimensionné aux cœurs.

8. **L'arbre de décision** :

   ```
   1. Le travail nécessite-t-il un binaire externe, un sandbox, des versions
      différentes, ou de l'isolation forte ?
      └── Oui → PROCESSUS.

   2. Est-ce du CPU-bound (calcul, compression, crypto) ?
      └── Oui → THREADS CLASSIQUES, pool dimensionné aux cœurs.

   3. Est-ce du I/O-bound (HTTP, DB, files, network) ?
      ├── Concurrence faible (<200) → THREADS CLASSIQUES.
      └── Concurrence élevée (>1000)  → VIRTUAL THREADS.
   ```

> **Test mental rapide** : si vous avez plus de 1000 tâches qui passent leur temps à attendre du réseau ou de la DB, et que vous écrivez du code bloquant naturel, vous avez de très fortes chances d'avoir besoin de virtual threads. Si vous avez moins de 100 tâches qui calculent activement sur des données partagées, vous avez besoin de threads classiques. Si vous avez besoin d'exécuter quelque chose dont vous ne maîtrisez pas le code, vous avez besoin d'un processus.

---

## Annexe — Exemples de pools selon les cas

```java
// CPU-bound : nb cœurs
ExecutorService cpuPool = Executors.newFixedThreadPool(
    Runtime.getRuntime().availableProcessors()
);

// I/O-bound modéré : 50-200 threads classiques
ExecutorService ioPool = Executors.newFixedThreadPool(100);

// I/O-bound massif : virtual threads
ExecutorService massivePool = Executors.newVirtualThreadPerTaskExecutor();

// Tâches programmées (cron-like)
ScheduledExecutorService scheduler = Executors.newScheduledThreadPool(4);

// Fork-Join (calcul récursif divide-and-conquer)
ForkJoinPool forkPool = new ForkJoinPool(
    Runtime.getRuntime().availableProcessors()
);

// Pour invoquer des processus en parallèle, c'est l'I/O-bound classique :
ExecutorService processOrchestrator = Executors.newVirtualThreadPerTaskExecutor();
processOrchestrator.submit(() -> {
    Process p = new ProcessBuilder("ffmpeg", "...").start();
    p.waitFor();   // virtual thread se démonte ici
});
```
