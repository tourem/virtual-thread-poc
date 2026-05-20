# Processus et threads : ce qui les distingue, ce qu'ils coûtent

> Article foundational. On part du modèle de processus Unix, on descend dans `task_struct` côté noyau Linux, on regarde mémoire et CPU consommés, et on comprend pourquoi processus et threads sont des **ressources rares à économiser**, même sur du matériel moderne. Avec des exemples Postgres, Chrome, Java, nginx pour ancrer dans le réel.

---

## Table des matières

- [1. De quoi on parle](#1-de-quoi-on-parle)
- [2. Définitions en deux phrases chacune](#2-définitions-en-deux-phrases-chacune)
- [3. Le modèle unifié de Linux : `task_struct` + `clone`](#3-le-modèle-unifié-de-linux--task_struct--clone)
- [4. Ce que processus et threads partagent (ou pas)](#4-ce-que-processus-et-threads-partagent-ou-pas)
- [5. Coût mémoire — chiffres et démonstration](#5-coût-mémoire--chiffres-et-démonstration)
- [6. Coût CPU — création, switch, communication](#6-coût-cpu--création-switch-communication)
- [7. Stratégies architecturales en pratique](#7-stratégies-architecturales-en-pratique)
- [8. Choisir en pratique : cas concrets pour décider](#8-choisir-en-pratique--cas-concrets-pour-décider)
- [9. Pourquoi c'est une ressource à économiser](#9-pourquoi-cest-une-ressource-à-économiser)
- [10. Ce qu'il faut retenir](#10-ce-quil-faut-retenir)

---

## 1. De quoi on parle

Tout programme qui tourne sur un OS moderne est exécuté à l'intérieur d'un **processus**. Si ce programme veut faire plusieurs choses en parallèle, il a deux moyens : **lancer d'autres processus** (séparés, isolés), ou **créer des threads** (cohabitant à l'intérieur du même processus).

Les deux apparaissent à l'utilisateur comme "des choses qui s'exécutent en même temps". Mais ils n'ont pas le même coût, pas la même résilience, pas les mêmes propriétés de sécurité, pas le même style de communication. Comprendre la différence est fondateur pour :

- Choisir une architecture (monoprocessus + threads ? multiprocessus ? hybride ?).
- Comprendre pourquoi nginx et Postgres ne sont pas conçus comme une appli Java.
- Savoir pourquoi Chrome ouvre 50 processus.
- Identifier les vrais goulots quand une appli sature.
- Saisir l'intérêt des virtual threads de Java Loom — qui ne sont **ni** des processus, **ni** des threads OS classiques.

> **Analogie de départ.** Un **processus**, c'est un appartement : ses propres murs, sa propre cuisine, ses propres serrures. Un **thread**, c'est un colocataire de cet appartement : il partage la cuisine et le frigo (la mémoire), mais a sa propre chambre (sa stack), son propre lit (ses registres CPU), son propre placard (son thread-local storage). Faire fonctionner un appartement à 4 colocataires coûte beaucoup moins cher que d'avoir 4 appartements indépendants — c'est l'argument central des threads. Mais si un colocataire incendie la cuisine, tout l'appartement brûle — c'est la fragilité des threads. Si vous voulez l'isolation absolue, prenez des appartements séparés (processus).

---

## 2. Définitions en deux phrases chacune

**Processus** — Instance d'exécution d'un programme, dotée de son propre espace d'adressage virtuel, de sa propre table de descripteurs de fichiers, et de ses propres permissions. C'est l'unité d'isolation reconnue par l'OS.

**Thread** — Unité d'exécution à l'intérieur d'un processus, partageant la mémoire et les ressources avec ses threads frères, mais possédant sa propre pile d'appel, ses propres registres CPU, et son propre identifiant. C'est l'unité d'**ordonnancement** côté CPU.

**Espace d'adressage virtuel** — Vue mémoire propre à chaque processus, où les adresses (0x00000... à 0xFFFFF...) ne correspondent pas directement à la RAM mais à des pages mappées par le noyau. Deux processus peuvent utiliser la même adresse `0x400000` sans collision : ce sont deux pages physiques différentes derrière.

**`task_struct`** — Structure du noyau Linux représentant une entité ordonnançable, qu'elle soit "processus" ou "thread". Sur Linux, la distinction processus/thread est en réalité une question de **ce qui est partagé** entre `task_struct`, pas une distinction de nature.

**Descripteur de fichier (fd)** — Entier identifiant une ressource ouverte (fichier, socket, pipe, terminal). Chaque processus a sa propre table de fds (mais les threads d'un processus se la partagent).

**Page table (table de pages)** — Structure du noyau qui mappe les adresses virtuelles d'un processus aux adresses physiques en RAM. Propre à chaque processus, peut peser plusieurs Mo pour de gros processus.

---

## 3. Le modèle unifié de Linux : `task_struct` + `clone`

Sur Linux, **il n'y a pas deux concepts différents** "processus" et "thread". Il y a une seule structure noyau, la `task_struct`, et un seul syscall de création, `clone()`. Ce qui distingue un processus d'un thread, c'est **un ensemble de flags passés à `clone`** qui indiquent ce que la nouvelle `task_struct` partage avec son créateur.

### Créer un processus avec `fork()`

```c
#include <unistd.h>
#include <stdio.h>

int main() {
    int x = 42;
    pid_t pid = fork();           // crée un processus enfant
    if (pid == 0) {
        // dans l'enfant : copie indépendante de x
        x = 100;
        printf("Enfant : x = %d\n", x);   // affiche 100
    } else {
        // dans le parent : x inchangé
        sleep(1);
        printf("Parent : x = %d\n", x);   // affiche 42
    }
    return 0;
}
```

`fork()` est en réalité un raccourci historique. Côté noyau, il appelle `clone()` **sans flags de partage** (à part `SIGCHLD` pour la notification de fin). Résultat : la nouvelle `task_struct` a son propre **espace d'adressage**, sa propre **table de fds**, ses propres **handlers de signaux**.

> **Détail important : Copy-on-Write (COW)**. `fork()` ne duplique pas immédiatement les pages mémoire du parent. Les pages sont marquées en lecture seule et **partagées** ; ce n'est qu'au premier `write` que le noyau duplique réellement la page modifiée. Conséquence : `fork()` est étonnamment rapide à l'instant `t`, mais ses pages peuvent se dupliquer progressivement après. C'est pour ça que Postgres, qui fait un `fork()` par connexion, reste viable même avec une grosse mémoire partagée.

### Créer un thread avec `pthread_create()`

```c
#include <pthread.h>
#include <stdio.h>

int x = 42;                       // partagé !

void* run(void* arg) {
    x = 100;
    return NULL;
}

int main() {
    pthread_t t;
    pthread_create(&t, NULL, run, NULL);
    pthread_join(t, NULL);
    printf("x = %d\n", x);        // affiche 100 — modification visible
    return 0;
}
```

`pthread_create` appelle aussi `clone()`, mais avec **les flags de partage suivants** :

```
CLONE_VM        | // partage l'espace d'adressage
CLONE_FS        | // partage le répertoire courant et l'umask
CLONE_FILES     | // partage la table des descripteurs de fichiers
CLONE_SIGHAND   | // partage les handlers de signaux
CLONE_THREAD    | // groupe la task dans le même "thread group" (même TGID)
CLONE_SYSVSEM   | // partage les sémaphores SysV
CLONE_SETTLS    | // configure le Thread-Local Storage
...
```

C'est la combinaison `CLONE_VM | CLONE_THREAD` qui fait la différence majeure. Avec elle :

- La nouvelle `task_struct` voit le **même espace mémoire** que le créateur.
- Le `getpid()` retourne le même PID (le TGID, *Thread Group ID*) pour tous les threads d'un processus.
- Le `gettid()` retourne un identifiant unique par thread.

### Observation directe

Sur un système Linux en cours d'exécution :

```bash
# Tous les processus (PID uniques)
ps -e | wc -l

# Toutes les "tasks" (processus + threads)
ps -eLf | wc -l        # le L = threads
```

Sur un poste de dev typique avec ~200 processus, on peut facilement avoir 3000-5000 tasks au total : la plupart sont des threads de Chrome, IDE, daemons système.

Côté `/proc` :

```bash
# Liste des processus
ls /proc/ | grep -E '^[0-9]+$'

# Liste des threads d'un processus
ls /proc/12345/task/
# affichage : 12345  12346  12347  ...   (un sous-dossier par TID)

# Compteur de threads d'un processus
cat /proc/12345/status | grep Threads
# Threads:        47
```

Cette unicité du modèle est la raison pour laquelle Linux est si efficace en gestion fine des threads et processus : le scheduler ne fait qu'une chose, ordonnancer des `task_struct`.

---

## 4. Ce que processus et threads partagent (ou pas)

| Ressource | Partagée entre threads d'un même processus ? | Partagée entre processus ? |
|---|---|---|
| Espace d'adressage (heap, code, données globales) | ✅ Oui | ❌ Non (sauf shared memory explicite) |
| Table de descripteurs de fichiers | ✅ Oui | ❌ Non (sauf via héritage à `fork`) |
| Répertoire courant, umask | ✅ Oui | ❌ Non |
| Handlers de signaux | ✅ Oui | ❌ Non |
| Permissions (UID, GID) | ✅ Oui | ❌ Non |
| **Stack (pile d'appel)** | ❌ Non — propre à chaque thread | ❌ Non |
| **Registres CPU** | ❌ Non — propre à chaque thread | ❌ Non |
| **Thread-Local Storage (TLS)** | ❌ Non — propre à chaque thread | ❌ Non |
| Identifiant unique (TID / PID) | ❌ Non | ❌ Non |
| Variables locales d'une fonction | ❌ Non (sur la stack) | ❌ Non |

Visualisation :

```
PROCESSUS (PID 1234)
┌──────────────────────────────────────────────────────────┐
│ Espace d'adressage virtuel — PARTAGÉ entre threads        │
│                                                            │
│  ┌────────┐  ┌────────┐  ┌────────┐  ┌────────────────┐  │
│  │  Code  │  │ Données│  │  Heap  │  │  Memory-mapped │  │
│  │ (.text)│  │(.data) │  │ (malloc│  │  files, libs   │  │
│  │        │  │ .bss   │  │  GC,…) │  │                │  │
│  └────────┘  └────────┘  └────────┘  └────────────────┘  │
│                                                            │
│ Descripteurs de fichiers (FD table) — PARTAGÉS            │
│  [0=stdin] [1=stdout] [2=stderr] [3=socket] [4=log.txt]   │
│                                                            │
│ Threads — chacun a son contexte privé                     │
│  ┌──────────┐ ┌──────────┐ ┌──────────┐                   │
│  │ Thread 1 │ │ Thread 2 │ │ Thread 3 │                   │
│  │ TID 1234 │ │ TID 1235 │ │ TID 1236 │                   │
│  │ Stack 1MB│ │ Stack 1MB│ │ Stack 1MB│                   │
│  │ Registres│ │ Registres│ │ Registres│                   │
│  │ TLS      │ │ TLS      │ │ TLS      │                   │
│  └──────────┘ └──────────┘ └──────────┘                   │
└──────────────────────────────────────────────────────────┘
```

Et entre processus :

```
PROCESSUS A (PID 1000)              PROCESSUS B (PID 2000)
┌─────────────────────────┐         ┌─────────────────────────┐
│ Espace d'adressage A    │         │ Espace d'adressage B    │
│ Adresse 0x400000 → page │         │ Adresse 0x400000 → page │
│ physique 0xABC00        │         │ physique 0xDEF00        │
│ (DIFFÉRENTE de B !)     │         │ (DIFFÉRENTE de A !)     │
│                         │         │                         │
│ FD table A              │         │ FD table B              │
│ [0,1,2,3=socket vers X] │         │ [0,1,2,3=fichier Y]     │
│                         │         │                         │
│ Threads de A            │         │ Threads de B            │
└─────────────────────────┘         └─────────────────────────┘
        │                                     │
        └────── Communication ────────────────┘
                  ↓ (passe par le noyau)
        Pipes, sockets, shared memory mappés, signaux, …
```

**Conséquences immédiates** :

1. **Communiquer entre threads = lire/écrire une variable**. Communiquer entre processus = passer par le noyau (pipes, sockets, shm), avec coût syscall et sérialisation.
2. **Un thread qui plante crashe tout le processus** (segfault, OOM dans le heap partagé). Un processus qui plante n'affecte pas ses voisins.
3. **Un thread compromis a accès à toutes les données du processus**. Un processus compromis est confiné à sa mémoire.

C'est l'arbitrage central : **partage facile mais fragilité partagée** (threads) versus **isolation forte mais communication coûteuse** (processus).

---

## 5. Coût mémoire — chiffres et démonstration

### Coût d'un processus

Pour chaque processus, le noyau alloue :

| Composant | Taille typique | Localisation |
|---|---|---|
| `task_struct` | ~10 ko | Mémoire noyau (slab allocator) |
| Page tables (PML4, PDPT, PD, PT) | 4 ko à plusieurs Mo selon la taille du processus | Mémoire physique |
| Table de descripteurs de fichiers | ~4 ko (1024 fds × 4 octets, doublé sous pression) | Mémoire noyau |
| Stack initiale | 8 Mo virtuels (réservés), ~4 ko engagés | Espace virtuel + RAM physique |
| Heap, segments code/data | Variable — la majorité de la consommation pour de vraies applis | Espace virtuel + RAM physique |

Pour un processus Java avec 4 Go de heap, on ajoute typiquement :

- Le heap Java : 4 Go.
- Le code natif, le métaspace, les JIT-compiled methods : ~500 Mo.
- Les page tables associées : ~8 Mo (1 PT entry par 4 ko de mémoire mappée, donc 1 Go de mémoire → 2 Mo de PT).

**Total** : un processus Java "moyen" pèse 5-6 Go en RAM.

### Coût d'un thread

Pour chaque thread ajouté à un processus existant, le noyau alloue uniquement :

| Composant | Taille typique |
|---|---|
| `task_struct` | ~10 ko |
| Stack | 8 Mo virtuels, ~4 ko à 1 Mo engagés en pratique |
| TLS area | quelques ko |
| Quelques structures auxiliaires | <1 ko |

Pas de nouvelle table de pages, pas de nouvelle FD table, pas de nouveau heap. **C'est dix à mille fois moins cher qu'un nouveau processus.**

### Démonstration

```bash
# Lancer un script qui crée 1000 threads et dort
cat << 'EOF' > thread_test.c
#include <pthread.h>
#include <unistd.h>

void* run(void* arg) { sleep(60); return NULL; }

int main() {
    pthread_t t;
    for (int i = 0; i < 1000; i++) pthread_create(&t, NULL, run, NULL);
    sleep(60);
    return 0;
}
EOF
gcc thread_test.c -o thread_test -lpthread
./thread_test &
PID=$!

# Observation
cat /proc/$PID/status | grep -E "Vm|Threads"
# Threads:        1001
# VmPeak:    8500000 kB   (~8 Go d'espace virtuel — réservé, pas engagé)
# VmRSS:        4500 kB   (~4.5 Mo réellement en RAM)
```

L'espace virtuel réservé est énorme (~8 Mo × 1000 stacks = 8 Go), mais la RAM **réellement engagée** est minuscule, parce que Linux n'engage que les pages effectivement touchées. C'est ce qu'on appelle l'**overcommit**, et c'est ce qui rend Linux capable de créer beaucoup de threads sur des machines modestes.

Faites le même test avec 1000 `fork()` au lieu de 1000 threads : la mémoire engagée explose, parce que chaque processus duplique son page table et finit par toucher différentes pages (COW se déclenche).

### Le piège des limites d'espace virtuel

Même avec l'overcommit, l'espace virtuel n'est pas illimité. Sur Linux 64-bit, on a 128 To utilisables — généreux mais pas infini. À 8 Mo par stack, ça plafonne théoriquement à 16 millions de threads. En pratique on touche d'autres limites avant :

- `ulimit -u` (max threads par utilisateur, typiquement 4000-256000).
- `/proc/sys/kernel/threads-max` (max threads système-wide).
- `/proc/sys/vm/max_map_count` (chaque thread consomme un mapping de stack).
- La RAM physique (chaque thread engage tôt ou tard quelques ko).

Sur un serveur 16 Go bien tuné, on peut faire tourner ~10 000 à 50 000 threads avant que le scheduler n'effondre les perfs et que la mémoire physique soit saturée.

---

## 6. Coût CPU — création, switch, communication

Trois opérations majeures consomment du CPU autour des processus et threads.

### 6.1 Création

**`fork()` + `exec()`** (créer un nouveau processus exécutant un autre programme) :

- `fork()` : 100-1000 µs (avec COW, la duplication est paresseuse).
- `exec()` : 1-10 ms (charger le binaire, mapper les libs, etc.).
- **Total : 1-10 ms** pour `bash -c "echo hello"`.

**`pthread_create()`** (créer un thread dans un processus existant) :

- Allocation `task_struct` : ~10 µs.
- Allocation stack : ~10 µs.
- `clone()` syscall : ~10 µs.
- **Total : ~30-100 µs.**

**Création d'un virtual thread Java** (Loom) :

- Allocation `VirtualThread` (objet Java) : ~quelques µs.
- Allocation `Continuation` : ~quelques µs.
- Submission au scheduler : ~µs.
- **Total : ~10 µs**, sans syscall.

Ordre de grandeur : créer un thread est **100 fois moins cher** qu'un processus. Créer un virtual thread est encore **10 fois moins cher** qu'un thread OS.

### 6.2 Context switch

Le **context switch** (changement de contexte) est l'opération du noyau pour passer d'une `task_struct` à une autre sur un cœur CPU. C'est l'opération critique pour le débit en multitâche.

**Switch entre threads du même processus** :

- Sauver les registres du thread sortant (~ns).
- Charger les registres du thread entrant.
- Mettre à jour le pointeur de stack courant.
- **Pas de changement de page table** → TLB préservé.
- **Temps brut** : ~1-2 µs.

**Switch entre processus** :

- Sauver les registres.
- Changer la **table de pages** (registre `CR3` sur x86) → **invalide une grande partie du TLB**.
- Charger les registres.
- **Temps brut** : ~3-5 µs.
- **Coût caché** : ralentissement des accès mémoire les premières µs après le switch (TLB miss à chaque accès, jusqu'à reconstruction). Sur un workload memory-intensive, l'impact réel peut être 5-10 µs supplémentaires.

**Switch entre virtual threads** (Loom, dans le même carrier) :

- Sauvegarde et restauration de quelques frames Java sur le heap.
- Pas de syscall, pas de changement de table de pages.
- **Temps brut** : ~0.5-1 µs.

> **Point clé** : à fréquence de switch élevée (~100k par seconde), le coût des context switches **devient mesurable au profileur**. C'est ce qui se passe quand un serveur a trop de threads et que le scheduler les fait tourner constamment : le CPU passe son temps à switcher, pas à travailler.

### 6.3 Communication

**Entre threads** (même processus) :

- Lire/écrire une variable globale : 1 cycle CPU (~0.3 ns).
- Atomic operation (CAS, fetch-add) : ~10 cycles (~3 ns).
- Acquérir un mutex non-contesté : ~50-100 ns.
- Acquérir un mutex contesté (avec syscall futex) : ~µs.

**Entre processus** (IPC) :

- Pipe : syscall `write` + `read`, ~1-2 µs aller-retour.
- Socket Unix domain : ~2-3 µs.
- Socket TCP localhost : ~10-30 µs.
- Shared memory (après setup) : aussi rapide qu'entre threads, mais setup coûteux.
- Message queue, signal : 1-5 µs.

**Synthèse** : la communication intra-processus est typiquement **100 à 10 000 fois plus rapide** que l'IPC. C'est pourquoi des systèmes haute-perf comme les bases de données vectorielles, les caches distribués in-memory ou les workers de calcul intensif privilégient les threads.

---

## 7. Stratégies architecturales en pratique

Différentes applications ont fait différents choix selon leurs contraintes. Voici les patterns dominants.

### 7.1 Multi-processus pur — exemple : PostgreSQL

PostgreSQL utilise **un processus par connexion cliente**. Un `postmaster` accepte les connexions et fork un *backend* dédié à chaque client.

```
postmaster (PID 1000)
├── backend 1 (PID 1010) → client 1
├── backend 2 (PID 1011) → client 2
├── backend 3 (PID 1012) → client 3
├── autovacuum launcher (PID 1020)
├── walwriter (PID 1021)
└── stats collector (PID 1022)
```

**Pourquoi ce choix** :

1. **Isolation** : un backend qui crashe (segfault dans un parser custom, OOM sur une requête monstre) ne fait pas tomber le serveur. Postmaster relance simplement.
2. **Histoire** : Postgres date de 1986, threads pthread fiables sur tout Unix = pas avant fin des années 90.
3. **Simplicité du modèle mémoire** : pas de besoin de mutex partout, chaque backend a son propre état.
4. **Shared memory contrôlée** : les structures partagées (buffer pool, lock manager) sont allouées explicitement via `shmget` + `mmap`.

**Le coût** :

- Limite pratique ~200-500 connexions concurrentes avant que le coût des backends ne pèse trop.
- Un connection pooler (PgBouncer) devient essentiel en production pour multiplexer 5000 clients sur 200 backends.

### 7.2 Multi-processus + sandboxing — exemple : Chrome

Chrome lance **un processus par onglet, par extension, par renderer**. Sur 20 onglets ouverts, on peut voir 50+ processus.

```
chrome (browser process, PID 5000)
├── chrome (GPU process)
├── chrome (utility process : network)
├── chrome (renderer process — onglet 1)
├── chrome (renderer process — onglet 2)
├── chrome (renderer process — onglet 3)
├── chrome (extension process — adblock)
└── ...
```

**Pourquoi ce choix** :

1. **Sécurité** : chaque renderer tourne dans une *sandbox* (privilèges minimaux, pas d'accès direct au système de fichiers ou au réseau). Si un site exploite une faille du moteur JS, l'attaquant est confiné au processus du tab.
2. **Résilience** : un onglet qui plante n'emporte pas le navigateur.
3. **Site Isolation** : depuis 2018, Chrome force un processus différent par origine (même pour des iframes), pour bloquer les attaques type Spectre.

**Le coût** :

- Chrome consomme énormément de RAM (chaque processus ~50-200 Mo de base).
- Critique souvent faite, mais c'est le **prix payé pour la sécurité moderne**.

### 7.3 Multi-thread pur — exemple : Java application server

Une appli Spring Boot typique tourne dans **un seul processus JVM**, avec plusieurs centaines de threads :

```
java -jar app.jar (PID 7000)
├── Thread "main"
├── Threads "http-nio-8080-exec-1..200"      → Tomcat worker pool
├── Threads "scheduling-1..10"               → Spring @Scheduled
├── Thread "Hikari housekeeper"              → JDBC pool
├── Threads "GC worker 1..8"                 → GC parallel
├── Threads "C2 CompilerThread 0..3"         → JIT
└── ...
```

**Pourquoi ce choix** :

1. **Caches partagés gratuits** : un seul `EntityManagerFactory`, un seul pool de connexions, un seul cache L2 Hibernate. Tout le monde y accède sans IPC.
2. **Coût mémoire global modéré** : 1 JVM avec 4 Go de heap vs 200 processus de 50 Mo (sandboxes inutiles, vu que les threads font partie de la même appli de confiance).
3. **Communication ultra-rapide** : passer un objet d'un thread à un autre est une affectation de référence.

**Le coût** :

- Plafond de threads OS (~quelques milliers), d'où le développement de NIO puis de Loom.
- Aucune isolation entre threads : un bug de pointeur sauvage (rare en Java mais possible via JNI) corrompt toute la JVM.

### 7.4 Hybride — exemple : nginx

nginx combine multi-processus pour la résilience et le multi-cœur, et utilise NIO (event loop) pour la concurrence interne :

```
nginx (master, PID 9000)
├── nginx (worker, PID 9010)   → 1 par cœur CPU
├── nginx (worker, PID 9011)
├── nginx (worker, PID 9012)
├── nginx (worker, PID 9013)
└── nginx (cache manager)
```

Chaque worker est **mono-thread** mais utilise `epoll` pour servir des **milliers de connexions concurrentes**. Pas de problème de pinning, pas de context switches : un worker traite les requêtes en mode événement.

**Pourquoi ce choix** :

1. **Tirer parti du multi-cœur** sans la complexité du multithread partagé.
2. **Crash containment** : un worker qui meurt est relancé par le master.
3. **Performance imbattable** sur du serving statique et du reverse proxy.

**Le coût** :

- Modèle de programmation complexe (event-driven, callbacks).
- C'est pour ça que nginx est implémenté par des experts et pas par tout le monde.

### 7.5 User-space scheduling — exemple : Erlang, Go, Java Loom

Ces runtimes créent leurs propres "processus" ou "fibres" qui ne sont **ni des processus OS, ni des threads OS** : ce sont des entités gérées au niveau du runtime, multiplexées sur un petit pool de threads OS.

| Runtime | Nom de l'unité | Mécanique |
|---|---|---|
| Erlang/Elixir | "process" (pas Unix !) | BEAM VM, scheduler par cœur, ~2 ko par process |
| Go | "goroutine" | M:N scheduler, 8 ko de stack initial |
| Java Loom | "virtual thread" | Continuations, scheduler ForkJoinPool |

**Pourquoi ce choix** :

- **Concurrence massive** : on peut créer **des millions** d'unités sans saturer l'OS.
- **Modèle de programmation simple** : code bloquant lisible, le runtime cache l'asynchronisme.
- **Adapté à l'I/O-bound** : web servers, microservices, agents distribués.

**Le coût** :

- Le runtime fait beaucoup de magie sous le capot (continuations en Loom, scheduler intelligent en Go).
- Pas adapté au CPU-bound pur (rien à multiplexer).

---

## 8. Choisir en pratique : cas concrets pour décider

Maintenant qu'on connaît les coûts et les caractéristiques, voici **des scénarios concrets et simples** pour fixer les idées sur quand utiliser des processus séparés et quand utiliser des threads. Pour chacun, on donne la situation, le choix recommandé, **pourquoi** ce choix, et ce qui se passerait avec l'autre option.

### Quand utiliser des PROCESSUS séparés

#### Scénario 1 — Vous exécutez du code que vous n'avez pas écrit

> Vous construisez un système de plugins, un sandbox pour exécuter du JavaScript de sites web, un runner CI qui lance le `make test` de vos clients, ou une plateforme qui exécute des notebooks Jupyter.

**Choix : processus séparé (idéalement avec sandbox/container).**

**Pourquoi** : du code étranger peut planter, allouer toute la RAM disponible, ou contenir une faille exploitable. Avec un processus dédié, un crash ne touche que ce processus, et l'OS peut imposer des limites strictes (mémoire, CPU, FDs).

**Avec des threads, ça donnerait quoi** : le code malveillant ou buggé partagerait votre espace d'adressage. Il pourrait lire vos secrets en mémoire (mots de passe, tokens), corrompre vos structures, ou simplement vous crasher. **Inadmissible**.

#### Scénario 2 — Un crash localisé ne doit pas tuer tout le service

> Vous avez un démon qui tourne 24/7 et qui traite des fichiers utilisateur (parsing PDF, conversion vidéo, OCR). Certains fichiers font planter le parser, c'est inévitable.

**Choix : un processus maître + un processus worker par tâche (ou pool de workers).**

**Pourquoi** : un fichier corrompu qui fait segfaulter le worker, le maître le détecte (le worker meurt) et relance simplement un nouveau worker pour la tâche suivante. Aucune interruption visible.

**Avec des threads** : un segfault dans un thread tue tout le processus. Tous les autres traitements en cours sont perdus, et il faut tout relancer.

> **Astuce concrète** : c'est exactement le modèle "master + workers" que nginx, Postgres, et Apache prefork utilisent. C'est aussi le pattern qu'un système de queue (Sidekiq, Celery, Resque) suit en lançant un processus worker par job.

#### Scénario 3 — Vous avez besoin de versions différentes de la même chose

> Plugin A nécessite `libssl 1.1`, Plugin B nécessite `libssl 3.0`. Ou : un service tourne en Python 3.8, un autre en Python 3.12. Ou : besoin de deux versions de Spring Boot dans le même environnement.

**Choix : processus différents.**

**Pourquoi** : un processus charge ses propres libs (shared libraries) dans son espace d'adressage. Deux processus peuvent charger des versions incompatibles sans collision.

**Avec des threads** : un seul processus = un seul ensemble de libs chargées. Vous ne pouvez **pas** avoir deux versions d'une lib dans le même process (sauf bidouille à base de class loaders Java, qui est fragile).

#### Scénario 4 — Vous mélangez des langages ou des runtimes

> Frontend Node.js, backend Java, modèle ML en Python. Ou : une appli legacy en COBOL qui doit appeler du Go pour des nouvelles fonctionnalités.

**Choix : processus différents qui communiquent par socket/HTTP/gRPC/queue.**

**Pourquoi** : chaque runtime a sa propre VM, son propre GC, ses propres conventions mémoire. Les faire cohabiter dans un même processus est techniquement impossible (sauf interfaces FFI très spécifiques).

**Avec des threads** : non applicable — vous ne mettez pas du Python et du Java dans le même processus.

> **C'est la base de l'architecture microservices** : chaque service est un processus, ils communiquent par le réseau.

#### Scénario 5 — Vous voulez imposer des limites de ressources strictes par tâche

> Un service de transcoding vidéo où chaque job ne doit pas dépasser 2 Go de RAM et 1 cœur CPU. Si un client soumet une vidéo monstre, vous voulez qu'il consomme **ses** 2 Go, pas ceux des autres clients.

**Choix : un processus par tâche, encadré par `cgroups` ou par un container.**

**Pourquoi** : les `cgroups` Linux appliquent des limites par processus (par groupe de processus, en réalité). C'est la base de Docker, Kubernetes, systemd-run.

**Avec des threads** : techniquement il existe des `cgroup` par thread, mais l'API est complexe et peu utilisée. Les containers et orchestrateurs ne fonctionnent pas à ce niveau de granularité.

#### Scénario 6 — Vous avez besoin de privilèges différents

> Votre serveur web doit pouvoir se *binder* sur le port 80 (privilège root nécessaire), mais une fois lancé, traiter les requêtes avec un utilisateur non-privilégié `www-data` pour limiter l'impact d'une faille.

**Choix : un processus maître root qui fork des workers et leur fait `setuid(www-data)`.**

**Pourquoi** : le privilege drop (`setuid`) s'applique au processus complet. Une fois fait, impossible de revenir à root sans relancer le processus.

**Avec des threads** : les threads partagent les privilèges du processus. Vous ne pouvez pas avoir un thread root et un thread www-data dans le même processus.

> **C'est le pattern de tous les serveurs web sécurisés** : nginx, Apache, sshd font tous ça.

#### Scénario 7 — Vous orchestrez des programmes existants

> Vous écrivez un script qui assemble une vidéo : `ffmpeg` pour transcoder, `imagemagick` pour la miniature, `aws s3 cp` pour uploader. Ou : un outil CI qui lance `git`, `mvn`, `docker`.

**Choix : processus séparés invoqués par votre script ou programme parent.**

**Pourquoi** : ces outils existent en binaires standalone. Vous les lancez via `ProcessBuilder` (Java), `subprocess` (Python), `exec` (shell). Ils retournent un code de sortie.

**Avec des threads** : non applicable — vous ne pouvez pas charger `ffmpeg` comme une bibliothèque dans votre processus (même si une libavcodec existe, c'est un autre sujet).

---

### Quand utiliser des THREADS dans le même processus

#### Scénario 8 — Vous avez un cache partagé volumineux à exploiter

> Votre appli Spring Boot a un cache L2 Hibernate de 500 Mo, un pool de 50 connexions JDBC, une configuration applicative chargée au démarrage, et 200 beans Spring. Toutes les requêtes utilisent ces ressources.

**Choix : threads dans un seul processus JVM.**

**Pourquoi** : tous les threads accèdent au cache, au pool, aux beans sans aucune copie ni sérialisation. C'est instantané (une indirection de pointeur). Vous n'avez besoin de charger le contexte qu'une seule fois au démarrage.

**Avec des processus** : il faudrait soit (a) avoir 50 caches indépendants de 500 Mo chacun = 25 Go juste pour le cache, soit (b) externaliser le cache (Redis) avec coût réseau à chaque accès. Et chaque processus aurait son pool JDBC de 50 connexions = 50 × N processus connexions ouvertes.

#### Scénario 9 — Vous voulez paralléliser un calcul sur des données partagées

> Vous voulez calculer la somme des éléments d'un tableau de 100 millions d'entiers, ou faire une multiplication matricielle 10000×10000, ou indexer une grande structure en mémoire.

**Choix : threads sur tous les cœurs disponibles (Fork-Join, parallel streams).**

**Pourquoi** : tous les threads voient la même grosse structure en mémoire et travaillent sur des portions différentes. Aucune copie, aucune communication, juste des index de début/fin différents.

**Avec des processus** : il faudrait copier ou serializer la structure pour chaque processus, ce qui peut prendre plus de temps que le calcul lui-même. Ou utiliser de la *shared memory* explicite (`mmap` + sync), ce qui est complexe et fragile.

> **Exemple concret en Java** :
> ```java
> // 4 threads sur 4 cœurs additionnent en parallèle
> long sum = Arrays.stream(bigArray).parallel().sum();
> ```
> Sous le capot, c'est un ForkJoinPool avec des threads qui se partagent la mémoire.

#### Scénario 10 — Vous traitez des requêtes web ou API similaires

> Tomcat/Jetty avec un pool de 200 threads pour répondre aux requêtes HTTP. Chaque requête fait : auth, lecture DB, business logic, sérialisation JSON.

**Choix : threads dans le pool du serveur.**

**Pourquoi** : toutes les requêtes utilisent les mêmes services, repositories, pools de connexion. Avoir 200 instances de tout serait du gaspillage massif. Et avec Loom (virtual threads), on peut même monter à des milliers de requêtes concurrentes.

**Avec des processus** : c'est le modèle Apache prefork, qu'on abandonne en faveur de Apache worker (hybride) ou nginx précisément à cause du coût mémoire.

#### Scénario 11 — Vous coordonnez des tâches d'arrière-plan dans la même appli

> Spring `@Scheduled` qui nettoie le cache toutes les heures, `@Async` pour envoyer un email après une action utilisateur, un consumer Kafka qui traite des messages.

**Choix : threads dans le même processus que l'appli principale.**

**Pourquoi** : ces tâches utilisent les mêmes beans, le même contexte applicatif, le même tracing distribué. Les externaliser comme un autre processus rendrait le déploiement et le partage de code beaucoup plus complexes.

**Avec des processus** : pertinent uniquement si la tâche d'arrière-plan est suffisamment grosse pour devenir un service à part entière (worker Sidekiq, microservice batch dédié).

#### Scénario 12 — Vous avez une boucle de jeu ou une appli temps réel

> Game engine avec un thread de rendu (60 FPS), un thread de physique (60 FPS), un thread d'IA, un thread audio. Tous accèdent à l'état du monde (positions, vitesses, scores).

**Choix : threads dans un seul processus.**

**Pourquoi** : à 60 FPS, chaque frame a un budget de 16 ms. Une communication inter-processus à 10-30 µs entre composants serait acceptable, mais le partage d'état (la position du joueur, la liste des ennemis) doit être instantané. Les threads accèdent à la même mémoire, aucune sérialisation.

**Avec des processus** : impensable. La sérialisation de l'état du monde 60 fois par seconde tuerait le frame budget.

#### Scénario 13 — Vous faites du calcul en pipeline

> Stream : lire des messages → parser JSON → enrichir avec une lookup DB → valider → écrire en base. Chaque étape sur un thread, avec des queues entre eux.

**Choix : threads avec des `BlockingQueue` entre étapes.**

**Pourquoi** : les objets parsés sont passés **par référence** d'un thread à l'autre, sans copie. Un Java object de 10 ko passe d'une étape à la suivante en 1 cycle CPU.

**Avec des processus** : il faudrait sérialiser/désérialiser à chaque étape. 10 ko sérialisé = ~µs côté CPU, plus la copie kernel/user. Sur un débit de 100k msgs/s, c'est 10 % du CPU rien que pour la sérialisation entre étapes. Inutile et coûteux.

#### Scénario 14 — Vous avez un grand nombre de tâches concurrentes I/O-bound

> Un serveur qui sert 10 000 connexions HTTP simultanées, chacune passant 90 % du temps à attendre une réponse de la DB ou d'une API externe.

**Choix : virtual threads (Loom, JDK 21+) ou un modèle asynchrone (event loop).**

**Pourquoi** : ce sont des unités logiques de tâche, pas des unités de calcul. Avec des virtual threads, on garde un code bloquant lisible et la JVM s'occupe du multiplexing sur les carriers.

**Avec des processus** : 10 000 processus = OOM garanti sur n'importe quel serveur raisonnable. C'est exactement le mur qui a motivé l'invention des serveurs asynchrones puis de Loom.

**Avec des threads plateforme** : faisable jusqu'à ~1000-2000 mais avec une dégradation visible. Au-delà, il faut Loom.

---

### Le test de décision en 3 questions

Quand vous hésitez devant un nouveau composant à concevoir, posez-vous **dans cet ordre** :

```
1. Le code à exécuter est-il de confiance ?
   ├── Non (code utilisateur, plugin tiers, JS d'un site web)
   │     → PROCESSUS, idéalement en sandbox/container.
   │
   └── Oui → question 2.

2. Les unités d'exécution doivent-elles partager beaucoup de données
   (caches, pool de connexions, contexte applicatif, état du monde) ?
   ├── Oui → THREADS dans un même processus.
   │         (Choisir threads plateforme ou virtual threads selon I/O ou CPU-bound.)
   │
   └── Non → question 3.

3. Avez-vous besoin d'isolation forte (crash containment, privilèges, limites
   strictes de ressources, versions différentes de libs) ?
   ├── Oui → PROCESSUS séparés.
   │
   └── Non → THREADS (par défaut, c'est plus simple et moins coûteux).
```

> **Règle de pouce empirique** : si vous écrivez une nouvelle fonctionnalité dans une appli existante, c'est presque toujours un thread. Si vous ajoutez un service indépendant qui interagit via API, c'est un processus séparé (un microservice). Si vous laissez un utilisateur ou un tiers exécuter du code arbitraire, c'est un processus en sandbox sans exception.

---

## 9. Pourquoi c'est une ressource à économiser

Maintenant qu'on a vu les coûts, énumérons précisément **pourquoi** processus et threads sont rares.

### 9.1 Mémoire physique finie

Une machine a un montant fixe de RAM. À 1 Mo de stack par thread (en pratique), 4000 threads = 4 Go juste pour les stacks réservées. Sur un serveur 16 Go, cela laisse 12 Go pour le reste — heap Java, page cache, OS, autres processus. **Le ratio devient critique vite**.

### 9.2 Limites OS hard

Au-delà des bornes physiques, l'OS impose des limites :

```bash
ulimit -u                              # max threads par utilisateur
cat /proc/sys/kernel/threads-max       # max threads système
cat /proc/sys/kernel/pid_max           # max PIDs (souvent 4194304)
cat /proc/sys/vm/max_map_count         # max mappings mémoire par processus (~65k par défaut)
ulimit -n                              # max FDs par processus (souvent 1024 ou 65536)
```

Quand on les dépasse :

```
java.lang.OutOfMemoryError: unable to create native thread:
  possibly out of memory or process/resource limits reached
```

Ce n'est pas la RAM qui manque — c'est `max_map_count` ou `threads-max` qui plafonne. Erreur fréquente en prod sous fort trafic.

### 9.3 Overhead du scheduler

Le scheduler Linux (CFS) gère ses tâches dans un arbre rouge-noir. Insertion et extraction en O(log N). À 100 000 tâches runnable, log₂(100000) ≈ 17 opérations par décision de scheduling. Faisable mais coûteux à haute fréquence. Plus grave : la **latence de réveil** d'une tâche augmente avec la charge, dégradant les temps de réponse P99 et P999.

### 9.4 Coût des context switches

Mesuré sur Linux x86 moderne :

- Context switch entre threads d'un même processus : ~1-2 µs brut.
- Plus le coût TLB/cache : peut atteindre 5-10 µs en effet réel.

À **100 000 context switches/seconde** (cas pas exotique sur une machine très chargée), on consomme **100 000 × 5 µs = 500 ms par seconde**, soit 50 % d'un cœur, **pour rien** (juste switcher). Cette inefficacité est ce qui plafonne le débit utile bien avant la saturation théorique du matériel.

### 9.5 Pollution du cache CPU

Chaque thread a sa propre working set en cache L1/L2. Quand le scheduler bascule entre N threads sur un même cœur, le cache est constamment "remis à zéro" pour le nouveau thread. À grande échelle :

- Hit rate L1 typique : >95 % en mono-thread, descend à 60-80 % en multi-thread chargé.
- Effet sur le débit : un L1 miss coûte ~5 ns, un L2 miss ~15 ns, un cache miss complet ~100 ns vers la RAM.
- À 4 GHz avec instructions à 0.25 ns chacune, **100 ns de cache miss = 400 instructions perdues**.

C'est invisible au profiler standard, mais c'est ce qui explique les ralentissements "inexpliqués" à forte charge.

### 9.6 Le déplacement du goulot

Quand on a trop de threads, le goulot d'étranglement **n'est plus le travail à faire**, mais la **gestion de la concurrence elle-même** :

- Scheduler overhead.
- Cache thrashing.
- Lock contention (probabilité qui croît avec le nombre de threads accédant à des données partagées).
- Allocator contention (le GC en Java doit synchroniser, plus de threads = plus de pause GC).

Le système atteint un point où ajouter des threads **dégrade** les perfs au lieu de les améliorer. Ce point est typiquement entre 2 et 10 fois le nombre de cœurs pour des workloads CPU-bound, et plus haut (mais pas illimité) pour des workloads I/O-bound.

### 9.7 La conséquence économique

Économiser des threads, c'est :

1. **Réduire la RAM nécessaire** par instance → densité de containers, coût cloud.
2. **Repousser le moment de scaler horizontalement** → moins d'instances, moins de complexité ops.
3. **Améliorer la latence P99/P999** → meilleure UX, moins de bruit dans les alertes.
4. **Tenir plus longtemps avec le matériel existant** → CAPEX différé.

C'est exactement le calcul qui motive l'investissement dans Loom, Go goroutines, Erlang BEAM, et plus généralement tout système de concurrence légère.

---

## 10. Ce qu'il faut retenir

1. **Un processus est une enveloppe d'isolation** (espace d'adressage, table de fds, permissions). **Un thread est une unité d'exécution à l'intérieur d'un processus** (sa propre stack et ses registres, mais mémoire partagée). Sur Linux, les deux sont des `task_struct` ; la différence tient aux flags de `clone()`.

2. **Le coût d'un processus est dominé par sa table de pages et son espace d'adressage**. Le coût d'un thread est dominé par sa stack (1 Mo réservée par défaut). Un thread est ~100× moins cher à créer qu'un processus, et ~5× moins cher en context switch (parce que pas de changement de table de pages, donc pas de flush TLB).

3. **La communication entre threads est gratuite** (lecture/écriture de variables partagées) **mais dangereuse** (race conditions). **La communication entre processus est sûre mais coûteuse** (passage par le noyau, sérialisation). C'est cet arbitrage qui guide les choix d'architecture historiques : Postgres et Chrome privilégient l'isolation, Java et MS SQL Server privilégient la performance et le partage.

4. **Les threads sont une ressource finie**. Limites OS (`ulimit -u`, `max_map_count`), limites mémoire (1 Mo de stack × N threads), et surtout limites de performance (cache thrashing, scheduler overhead, lock contention). On plafonne en pratique à quelques milliers de threads avant que le débit utile ne dégrade. C'est ce mur qui motive les modèles M:N (Erlang, Go, Java Loom).

5. **Économiser les threads se traduit en argent réel** : moins de RAM par instance, densité de conteneurs supérieure, meilleure latence sous charge, coût cloud réduit. C'est pour ça que Loom, Go, Erlang sont des choix techniques **et économiques**, pas juste académiques.

6. **Le choix d'architecture dépend du workload** :
   - **CPU-bound** ? Quelques threads = nombre de cœurs. Pas de virtual threads.
   - **I/O-bound massif** ? Modèle M:N (Loom, goroutines) ou event loop (nginx).
   - **Isolation/sécurité critique** ? Multi-processus (Chrome, Postgres).
   - **Multi-cœur sans complexité** ? Multi-processus simple (1 par cœur, comme nginx workers).
   - **Application métier classique** ? Multi-thread JVM + Loom à partir de JDK 21.

> **Test mental pour comprendre la décision** : combien de tâches mon système gère-t-il en parallèle, et combien de temps chaque tâche passe-t-elle à attendre versus à calculer ? Si N est grand (>1000) et l'attente domine, il faut un modèle M:N. Si N est petit (<100) ou si chaque tâche calcule sans pause, des threads classiques suffisent.

---

## Annexes — Commandes utiles pour explorer

```bash
# Tous les processus
ps -ef

# Tous les threads (tâches) du système
ps -eLf

# Threads d'un processus précis
ps -T -p <pid>
ls /proc/<pid>/task/

# Mémoire d'un processus
cat /proc/<pid>/status | grep -E "VmRSS|VmSize|Threads"
# VmRSS  = RAM physique engagée
# VmSize = espace virtuel total
# Threads = nombre de threads

# Limites système
ulimit -a                                # toutes mes limites
cat /proc/sys/kernel/threads-max         # max threads système
cat /proc/sys/vm/max_map_count            # max mappings mémoire par proc
cat /proc/sys/kernel/pid_max              # max PIDs

# Activité scheduler
vmstat 1                                  # voir context switches/s (colonne 'cs')
pidstat -w 1                              # context switches par processus

# Voir les syscalls qu'un processus fait
strace -f -p <pid>

# Voir les threads en temps réel
top -H -p <pid>
htop  # puis F2 → Display options → "Show threads"

# Mesurer la perf de création de threads/processus
time bash -c 'for i in {1..1000}; do (true) & done; wait'   # forks
time java -cp . ThreadCreateBench                            # threads Java
```
