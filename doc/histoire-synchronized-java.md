# L'histoire de `synchronized` en Java — de 1996 aux virtual threads

> L'histoire chronologique du mot-clé `synchronized` : **pourquoi il a été introduit en 1996**, quels problèmes il a résolus, comment il a évolué pendant 30 ans (révision du Memory Model en 2004, alternatives via `java.util.concurrent`, optimisations JVM puis leur retrait, problème du pinning avec les virtual threads, et sa résolution en 2025). Basé sur les sources officielles : **JEP 444**, **JEP 491**, **JSR-133**, **Java Language Specification**, **Java Virtual Machine Specification**, documentation Oracle.

---

## Table des matières

- [Acte I — Avant Java : la concurrence avant 1995 était un cauchemar](#acte-i--avant-java--la-concurrence-avant-1995-était-un-cauchemar)
- [Acte II — 1996 : Java naît avec les threads intégrés](#acte-ii--1996--java-naît-avec-les-threads-intégrés)
- [Acte III — Les deux problèmes que `synchronized` devait résoudre](#acte-iii--les-deux-problèmes-que-synchronized-devait-résoudre)
- [Acte IV — Le design choisi par les créateurs](#acte-iv--le-design-choisi-par-les-créateurs)
- [Acte V — 2004 : la révision du Java Memory Model (JSR-133)](#acte-v--2004--la-révision-du-java-memory-model-jsr-133)
- [Acte VI — 2004 toujours : l'arrivée de `java.util.concurrent`](#acte-vi--2004-toujours--larrivée-de-javautilconcurrent)
- [Acte VII — Les optimisations JVM (et leur retrait)](#acte-vii--les-optimisations-jvm-et-leur-retrait)
- [Acte VIII — 2023 : les virtual threads cassent `synchronized` (JDK 21)](#acte-viii--2023--les-virtual-threads-cassent-synchronized-jdk-21)
- [Acte IX — 2025 : le pinning est corrigé (JDK 24, JEP 491)](#acte-ix--2025--le-pinning-est-corrigé-jdk-24-jep-491)
- [Acte X — Aujourd'hui (JDK 25 LTS) : la boucle est bouclée](#acte-x--aujourdhui-jdk-25-lts--la-boucle-est-bouclée)
- [Ce qu'il faut retenir](#ce-quil-faut-retenir)

---

## Acte I — Avant Java : la concurrence avant 1995 était un cauchemar

Pour comprendre **pourquoi** Java a introduit `synchronized`, il faut imaginer ce qu'était écrire un programme multi-threadé avant 1995.

### Le monde C/C++ des années 90

Les développeurs C/C++ utilisaient des **mutex** (verrous d'exclusion mutuelle) gérés explicitement via les APIs du système d'exploitation :

```c
// En C avec pthreads (POSIX threads, Unix/Linux)
pthread_mutex_t lock = PTHREAD_MUTEX_INITIALIZER;
int count = 0;

void increment() {
    pthread_mutex_lock(&lock);     // acquérir le verrou
    count++;
    pthread_mutex_unlock(&lock);   // libérer le verrou (À NE PAS OUBLIER !)
}
```

```c
// Sous Windows, c'était une autre API encore
CRITICAL_SECTION lock;
InitializeCriticalSection(&lock);

void increment() {
    EnterCriticalSection(&lock);
    count++;
    LeaveCriticalSection(&lock);
}
```

### Les problèmes de cette approche

**1. Code non portable** : POSIX threads sous Unix, CRITICAL_SECTION sous Windows, OS/2 avait encore autre chose. Écrire un programme multi-threadé portable demandait des couches d'abstraction maison.

**2. Oublis fréquents de libération du verrou** :

```c
void process() {
    pthread_mutex_lock(&lock);
    if (error) {
        return;   // ❌ ON A OUBLIÉ DE LIBÉRER LE VERROU !
                  //    Tous les autres threads vont bloquer pour toujours.
    }
    pthread_mutex_unlock(&lock);
}
```

Une exception, un `return` anticipé, un `goto` → le verrou n'est jamais libéré → **deadlock permanent**.

**3. Pas de modèle mémoire défini** : C/C++ avant 2011 n'avait **aucune spécification formelle** sur ce qui se passe en multi-thread. Chaque compilateur, chaque architecture (x86, SPARC, PowerPC) faisait à peu près ce qu'il voulait. Le code multi-threadé portable était quasi impossible à raisonner.

**4. Toute la complexité du modèle de threads visible au programmeur** : `pthread_create`, `pthread_join`, attributs des threads, scheduler hints... la barrière d'entrée était élevée.

### Le besoin

L'industrie cherchait un langage qui :

- Rende le multi-threading **portable** entre OS
- **Simplifie** la syntaxe d'exclusion mutuelle
- Garantisse la **libération automatique** des verrous (même en cas d'exception)
- Définisse **clairement** le comportement mémoire entre threads

C'est dans ce contexte que Java est conçu.

---

## Acte II — 1996 : Java naît avec les threads intégrés

> *« When Java 1.0 shipped in 1995, its API contained about a hundred classes. Among them was java.lang.Thread. Java became the first mainstream programming language with direct support for concurrent programming. »* — Documentation officielle, parcours historique de Java

Java 1.0 sort en janvier 1996. Pour la première fois, un langage mainstream livre :

- Une **classe `java.lang.Thread`** dans la bibliothèque standard, identique sur toutes les plateformes
- Un **mot-clé `synchronized`** intégré au langage
- Les méthodes **`wait()`, `notify()`, `notifyAll()`** sur tous les objets, pour la coordination
- Une **machine virtuelle** qui cache les différences entre Unix, Windows, Mac, Solaris…

C'est une révolution. La portabilité du multi-threading est résolue d'un coup.

### Pourquoi Java a-t-il rendu cela prioritaire ?

À l'époque, plusieurs forces poussent dans cette direction :

- **Le web naissant** : les serveurs HTTP doivent gérer plusieurs clients simultanés. Apache HTTP Server (1995) repose sur des processus, mais les futurs serveurs Java (Tomcat, etc.) reposeront sur des threads.
- **Les interfaces graphiques** : Swing (puis AWT plus tôt) nécessite un modèle où le rendu et le traitement des événements peuvent être faits en parallèle.
- **La portabilité comme valeur principale** : *"Write once, run anywhere"*. Si le multi-threading dépendait de l'OS, cette promesse était vide.

Mais surtout : les concepteurs de Java avaient vu les pièges du multi-threading C/C++ et voulaient **rendre cette programmation accessible**, en construisant les bonnes primitives dans le langage lui-même.

---

## Acte III — Les deux problèmes que `synchronized` devait résoudre

`synchronized` a été conçu pour résoudre **deux problèmes simultanément**. Voyons chacun avec un exemple.

### Problème 1 — La race condition

Imaginons un compteur partagé entre threads.

```java
public class Counter {
    private int count = 0;

    public void increment() {
        count++;
    }
}
```

Ce code paraît simple. Mais `count++` est **trois opérations** au niveau machine :

1. **Lire** la valeur de `count` en mémoire
2. **Ajouter** 1
3. **Écrire** le résultat en mémoire

Si deux threads l'exécutent simultanément, voici ce qui peut arriver :

```
Temps →     Thread A                Thread B
            ──────────              ──────────
T=0         lit count = 0
T=1                                 lit count = 0
T=2         calcule 0 + 1 = 1
T=3                                 calcule 0 + 1 = 1
T=4         écrit count = 1
T=5                                 écrit count = 1   ← Attendu : 2 !
```

**On a perdu un incrément.** Avec 1000 threads incrémentant 1000 fois chacun, on attend `count = 1_000_000` ; on obtient un nombre aléatoire bien inférieur, qui change à chaque exécution.

C'est la **race condition** : deux threads accèdent à la même donnée sans coordination, et le résultat dépend de l'ordre d'exécution imprévisible.

### Problème 2 — La visibilité mémoire

Le second problème est plus subtil. Considérons :

```java
public class Worker {
    private boolean running = true;

    public void stop() {
        running = false;
    }

    public void run() {
        while (running) {
            doWork();
        }
        System.out.println("Stopped");
    }
}
```

Un thread fait tourner `run()`, un autre appelle `stop()`. Naïvement, on s'attendrait à ce que `run()` se termine dès que `stop()` est appelé.

**Mais sans synchronisation, ce n'est pas garanti.** Le compilateur, le JIT et les caches du CPU peuvent décider que :

- La valeur de `running` est lue **une seule fois**, mise dans un registre CPU et réutilisée
- Le thread dans `run()` ne reverra **jamais** la modification faite par `stop()`
- Conséquence : **boucle infinie**

Pourquoi le JIT a-t-il le droit de faire ça ? Parce que **du point de vue d'un thread isolé**, `running` ne change jamais (rien dans `run()` ne le modifie). L'optimisation est correcte... à condition que personne d'autre ne touche à `running`.

Schématiquement :

```
Thread "run()" sur CPU 1                Thread "stop()" sur CPU 2
─────────────────────────                ─────────────────────────

Cache L1 du CPU 1 :                      Cache L1 du CPU 2 :
  running = true (chargé une fois)         running = false (modifié)
       │
       ▼
  Boucle infinie : while (true)          Mémoire principale (RAM) :
                                           running = ? (pas encore sync)
```

Le CPU 1 ne **voit pas** la modification faite par le CPU 2, parce qu'**aucun mécanisme** n'a déclenché de synchronisation de cache (memory barrier).

### La solution unifiée : `synchronized`

`synchronized` résout les **deux problèmes en une fois**, parce qu'il garantit :

1. **L'exclusion mutuelle** : un seul thread à la fois dans la section protégée. → résout la race condition.
2. **Une relation *happens-before*** : les modifications faites par un thread avant de relâcher le moniteur sont **visibles** au thread suivant qui acquiert le même moniteur. → résout la visibilité mémoire.

Les deux versions corrigées :

```java
// Counter corrigé
public class Counter {
    private int count = 0;

    public synchronized void increment() {
        count++;   // un seul thread à la fois
    }

    public synchronized int get() {
        return count;
    }
}

// Worker corrigé
public class Worker {
    private boolean running = true;

    public synchronized void stop() {
        running = false;
    }

    public synchronized boolean isRunning() {
        return running;
    }

    public void run() {
        while (isRunning()) {   // lecture synchronisée → voit la dernière valeur
            doWork();
        }
    }
}
```

Une seule syntaxe Java, **deux garanties offertes**.

> 📌 **Source officielle Oracle** : *« Synchronized methods enable a simple strategy for preventing thread interference and memory consistency errors. »* — [The Java™ Tutorials, Synchronized Methods](https://docs.oracle.com/javase/tutorial/essential/concurrency/syncmeth.html)

---

## Acte IV — Le design choisi par les créateurs

Pour mettre en œuvre ces garanties, les concepteurs de Java ont fait plusieurs choix de design importants.

### Choix 1 — Chaque objet a son propre verrou

Au lieu de demander aux programmeurs de créer explicitement des `Mutex` (comme en C), Java a décidé que **tout objet possède implicitement un moniteur** (intrinsic lock). C'est juste là, gratuit, pour chaque `new`.

```
Objet Java en mémoire :
┌─────────────────────────────┐
│ Object header                │
│  • mark word ◄── état du moniteur (libre, détenu, file d'attente)
│  • klass pointer             │
├─────────────────────────────┤
│ Champs de l'objet            │
└─────────────────────────────┘
```

Mais comment ce moniteur est-il connecté aux méthodes qu'on déclare `synchronized` ? La réponse mérite d'être explicitée, parce que c'est exactement là que beaucoup se trompent.

#### Le lien entre une méthode appelée et le verrou qui est pris

Quand un thread appelle une méthode `synchronized`, la JVM effectue automatiquement quatre étapes :

1. **Identifier quel objet** possède le moniteur à prendre :
   - Méthode d'**instance** → c'est `this`, l'objet receveur de l'appel
   - Méthode **statique** → c'est l'objet `Class` correspondant à la classe
2. **Acquérir ce moniteur** (bloquer le thread si un autre le détient déjà)
3. **Exécuter le corps** de la méthode en exclusion mutuelle
4. **Libérer le moniteur** en sortie, automatiquement (même en cas d'exception)

Voyons concrètement ce que cela donne selon le type de méthode.

#### Cas A — Méthode d'instance : le verrou est celui de l'objet `this`

```java
public class Counter {
    private int count = 0;

    public synchronized void increment() {
        count++;
    }
}
```

Quand un thread appelle `c.increment()`, la JVM prend le moniteur **de l'objet `c` lui-même** (la valeur de `this` à l'intérieur de la méthode).

##### Schéma 1 — Deux instances différentes : deux verrous indépendants

```
Counter c1 = new Counter();              Counter c2 = new Counter();

┌─────────────────────────┐              ┌─────────────────────────┐
│ c1 (objet en mémoire)   │              │ c2 (objet en mémoire)   │
│  header                 │              │  header                 │
│   mark word [LIBRE]     │              │   mark word [LIBRE]     │
│  champs                 │              │  champs                 │
│   count = 0             │              │   count = 0             │
└─────────────┬───────────┘              └─────────────┬───────────┘
              │                                        │
              │ Thread A : c1.increment()              │ Thread B : c2.increment()
              │ prend le moniteur DE c1                │ prend le moniteur DE c2
              ▼                                        ▼

✅ DEUX MONITEURS DISTINCTS — aucune contention.
Les deux threads s'exécutent EN PARALLÈLE sans se gêner.
```

C'est un point capital : `synchronized` sur une méthode d'instance **ne sérialise que les appels sur la même instance**. Deux objets distincts ont deux verrous distincts.

##### Schéma 2 — Même instance : un seul verrou, contention

```
Counter c = new Counter();

         ┌─────────────────────────┐
         │ c                       │
         │  header                 │
         │   mark word [DÉTENU PAR A]
         │  count                  │
         └─────────────┬───────────┘
                       │
              ┌────────┴────────┐
              │                 │
              ▼                 ▼
   Thread A :                   Thread B :
   c.increment()                c.increment()
   DÉTIENT le moniteur de c     BLOQUÉ (état BLOCKED)
                                en attente du même moniteur

Quand A termine increment() :
  → mark word repasse à [LIBRE]
  → la JVM réveille B de la file d'attente du moniteur
  → B acquiert le moniteur et exécute increment()
```

#### Cas B — Méthode statique : le verrou est celui de l'objet `Class`

```java
public class Counter {
    private static int totalCount = 0;

    public static synchronized void incrementStatic() {
        totalCount++;
    }
}
```

Pour une méthode statique, **il n'y a pas de `this`**. La JVM acquiert alors le moniteur de **l'objet `Class` qui représente la classe** — accessible via `Counter.class`.

> 📌 **Rappel important** : Chaque classe Java chargée par un `ClassLoader` est représentée par **un seul objet** de type `java.lang.Class<Counter>`. Cet objet, comme tout autre objet Java, possède son propre moniteur (mark word dans son header). C'est ce moniteur unique qui est pris par les méthodes statiques synchronisées.

##### Schéma 3 — Toutes les méthodes statiques partagent le moniteur de la classe

```
À l'exécution, la classe Counter est chargée → un objet Class existe.

         ┌─────────────────────────────────────┐
         │ Counter.class                       │
         │  (un seul objet pour toute la       │
         │   classe, créé au chargement)       │
         │  header                             │
         │   mark word ← moniteur DE LA CLASSE │
         └──────────────────┬──────────────────┘
                            │
                ┌───────────┴───────────┐
                │                       │
                ▼                       ▼
       Thread A :                       Thread B :
       Counter.incrementStatic()        Counter.incrementStatic()
       DÉTIENT le moniteur              BLOQUÉ — en attente
       de Counter.class                 du moniteur de Counter.class

⚠️ TOUS les appels à des méthodes statiques synchronisées de Counter
   sont sérialisés ENTRE EUX, peu importe combien d'instances existent.
   Il n'y a qu'UN SEUL moniteur de classe.
```

#### Le piège classique — verrou d'instance ≠ verrou de classe

Voici la confusion la plus fréquente : penser que `synchronized` sur une méthode d'instance et `synchronized` sur une méthode statique se "verrouillent" l'un l'autre. **Ce n'est pas le cas — ce sont deux moniteurs totalement distincts.**

Exemple d'un code **bogué** :

```java
public class Counter {
    private int count = 0;                       // champ d'INSTANCE
    private static int totalCount = 0;           // champ STATIC

    public synchronized void increment() {       // verrou sur THIS
        count++;
        totalCount++;   // ⚠️ on touche un champ static
                        //    mais le verrou est sur l'instance
    }

    public static synchronized int getTotal() {  // verrou sur Counter.class
        return totalCount;
    }
}
```

##### Pourquoi la JVM ne prend-elle pas automatiquement le verrou de `Counter.class` quand `increment()` modifie `totalCount` ?

C'est exactement la bonne question à se poser : si `increment()` touche un champ `static`, pourquoi la JVM ne déciderait-elle pas elle-même d'acquérir aussi le verrou de la classe, en plus du verrou de l'instance ?

**Réponse fondamentale** : le mot-clé `synchronized` est **purement déclaratif et précis**. Il indique à la JVM **exactement quel moniteur prendre — et rien de plus**. La JVM **n'inspecte pas** le corps de la méthode, ne "comprend" pas que `totalCount` est static, et ne décide jamais d'elle-même de prendre des verrous supplémentaires.

Voici **précisément** ce que fait la JVM quand Thread A appelle `c1.increment()` :

```
ÉTAPE 1 — Identifier le moniteur à prendre
  La JVM lit l'entête de la méthode increment() :
    • flag ACC_SYNCHRONIZED présent  ✓
    • méthode d'instance (non static)
  → conclusion : prendre UN SEUL moniteur, celui de this (= c1)

ÉTAPE 2 — Acquérir CE moniteur (et seulement celui-là)
  ⚠️ La JVM N'INSPECTE PAS le corps de la méthode
  ⚠️ Elle ne sait pas que totalCount est static
  ⚠️ Elle ne prend AUCUN autre verrou

ÉTAPE 3 — Exécuter le corps de la méthode tel quel
  count++           ← protégé par le moniteur de c1 ✓
  totalCount++      ← exécuté SANS verrou de classe
                       (un autre thread sur c2 peut faire pareil
                        EN MÊME TEMPS, sans s'en rendre compte)

ÉTAPE 4 — Sortie de la méthode
  Libération automatique du moniteur de c1
```

**Donc** : quand `c1.increment()` arrive à `totalCount++`, la JVM ne fait **rien de spécial**. Elle exécute simplement les instructions bytecode `getstatic` / `iconst_1` / `iadd` / `putstatic`. **Le moniteur de `Counter.class` est libre, non touché, ignoré.** Et au même instant, `c2.increment()` peut faire exactement la même chose → les deux threads écrivent `totalCount` simultanément.

##### Analogie pour fixer l'idée

> `synchronized` est comme demander à un gardien de **fermer une porte précise**. Le gardien ferme exactement cette porte. Il **ne va pas inspecter** ce qu'il y a derrière pour décider s'il faut aussi fermer d'autres portes qui mènent au même endroit. Si vous voulez fermer plusieurs portes, vous devez donner **plusieurs instructions explicites**.

Dans notre cas :

- `c1.increment()` ferme la porte de `c1`
- `c2.increment()` ferme la porte de `c2`
- **Personne ne ferme la porte de `Counter.class`** (aucun `synchronized` ne le demande dans `increment()`)
- Conséquence : `totalCount` reste accessible **par deux chemins différents en parallèle** → race condition

##### En une phrase

> **`synchronized` est un marqueur précis, pas une analyse intelligente.** Il dit à la JVM *« prends le moniteur de cet objet précis »*, pas *« prends tous les verrous nécessaires pour protéger les données qui seront accédées »*. Cette responsabilité-là appartient **au programmeur**, qui doit acquérir explicitement les bons verrous dans le code.

Le schéma 4 ci-dessous va maintenant être limpide : il montre les deux moniteurs d'instance détenus pendant que celui de `Counter.class` reste libre, totalement ignoré par les threads A et B.

##### Schéma 4 — Verrou d'instance et verrou de classe sont indépendants

```
Counter c1 = new Counter();           Counter c2 = new Counter();
Counter.class (objet de la classe, présent dès le chargement)

┌─────────────────────┐    ┌─────────────────────┐    ┌─────────────────────┐
│ c1                  │    │ c2                  │    │ Counter.class       │
│  mark word          │    │  mark word          │    │  mark word          │
│   [DÉTENU PAR A]    │    │   [DÉTENU PAR B]    │    │   [LIBRE]           │
│  count              │    │  count              │    │  (PERSONNE NE LE    │
└──────────┬──────────┘    └──────────┬──────────┘    │   PREND — ni A ni   │
           │                          │               │   B ne sont sync    │
           │                          │               │   sur Counter.class)│
           ▼                          ▼               └─────────────────────┘
Thread A : c1.increment()    Thread B : c2.increment()
• prend moniteur de c1       • prend moniteur de c2
• modifie count (OK)         • modifie count (OK)
• modifie totalCount  ◄── ⚠️ EN MÊME TEMPS ──► modifie totalCount

⚠️ totalCount est modifié SIMULTANÉMENT par A et B.
   La JVM N'A PAS PRIS le moniteur de Counter.class
   (parce qu'aucun synchronized ne le demandait).
   → RACE CONDITION sur totalCount, incréments perdus.
```

Et si un troisième thread C fait `Counter.getTotal()` pendant ce temps :

```
       ┌─────────────────────────────────────┐
       │ Counter.class                       │
       │  mark word [DÉTENU PAR C]           │
       └──────────────────┬──────────────────┘
                          │
            Thread C : Counter.getTotal()
            prend moniteur de Counter.class
            lit totalCount

⚠️ Le moniteur de Counter.class détenu par C
   N'EMPÊCHE PAS Threads A et B (qui détiennent les moniteurs de
   LEURS INSTANCES respectives) de modifier totalCount en parallèle.
   → Thread C peut lire une valeur corrompue ou intermédiaire.
```

##### Variante piège — « mais si `increment()` appelle `getTotal()`, le verrou de classe n'est-il pas pris ? »

Question naturelle, et excellente : si à l'intérieur d'`increment()` on faisait `totalCount = 1 + getTotal()` au lieu de `totalCount++`, l'appel à `getTotal()` (qui est `static synchronized`) ne prendrait-il pas le verrou de `Counter.class`, et donc résoudrait-il le problème ?

**Réponse** : la JVM **prend bien** le moniteur de `Counter.class` pendant l'exécution de `getTotal()`. Mais elle le **libère dès que la méthode retourne**. L'écriture qui suit (`totalCount = 1 + ...`) se fait **sans verrou de classe**. Donc la race condition reste.

###### Le code et la trace exacte

```java
public class Counter {
    private static int totalCount = 0;
    private int count = 0;

    public synchronized void increment() {
        count++;
        totalCount = 1 + getTotal();   // appel à une méthode static synchronized
    }

    public static synchronized int getTotal() {
        return totalCount;
    }
}
```

Ce que la JVM fait précisément quand Thread A appelle `c1.increment()` :

```
1. Entrée dans c1.increment()
   → la JVM prend le moniteur de c1

2. Exécution de count++
   (protégé par le moniteur de c1 ✓)

3. Appel à getTotal() — la JVM voit ACC_SYNCHRONIZED + static
   → la JVM PREND le moniteur de Counter.class
   → A détient maintenant DEUX moniteurs : c1 ET Counter.class

4. Exécution du corps de getTotal()
   return totalCount    (lecture protégée par le moniteur de classe ✓)

5. Sortie de getTotal()
   → la JVM LIBÈRE le moniteur de Counter.class
   → A ne détient plus QUE le moniteur de c1
   ⚠️ À CET INSTANT, le moniteur de Counter.class est LIBRE
       (un autre thread peut le prendre)

6. Retour dans increment(), avec la valeur lue
   → calcul de 1 + valeur     (sans verrou de classe)
   → écriture totalCount = résultat  ⚠️ SANS verrou de classe

7. Sortie de c1.increment()
   → la JVM libère le moniteur de c1
```

Donc le verrou de classe est **bien pris**, mais **uniquement entre les étapes 3 et 5** — la durée d'exécution du corps de `getTotal()`. Tout ce qui se passe après (étape 6 : calcul et écriture de `totalCount`) **n'est plus protégé** par ce verrou.

###### Timeline montrant la race condition

Imaginons deux threads en parallèle, `totalCount = 5` au départ :

```
Temps    Thread A                          Verrou           Thread B
─────    ──────────────────────          Counter.class      ──────────────────────
T0       entre dans getTotal()           [PRIS par A]       (en attente du verrou)
T1       lit totalCount → 5              [PRIS par A]
T2       sort de getTotal()              [LIBRE]            ← le verrou est relâché
T3                                       [PRIS par B]       entre dans getTotal()
T4                                       [PRIS par B]       lit totalCount → 5
T5       calcule 1 + 5 = 6               [PRIS par B]
T6                                       [LIBRE]            sort de getTotal()
T7       écrit totalCount = 6            [LIBRE]            calcule 1 + 5 = 6
T8                                       [LIBRE]            écrit totalCount = 6   ⚠️

Résultat final : totalCount = 6
Attendu        : totalCount = 7 (deux incréments)
→ Un incrément perdu malgré le verrou de classe pendant getTotal()
```

Le piège : entre la **lecture** de `totalCount` (protégée, T1) et son **écriture** (non protégée, T7), Thread B s'est intercalé et a fait sa propre lecture (T4). Les deux threads ont vu `5` et écrit `6`.

###### La règle générale à retenir

> Un appel à une méthode `synchronized` **protège uniquement le corps de cette méthode**. Le verrou est libéré dès que la méthode retourne. **Il ne protège pas l'expression qui l'entoure**, ni les opérations qui suivent dans l'appelant.

Autrement dit : `synchronized` protège des **lignes de code consécutives sous le même verrou**, pas des **valeurs**. Si vous lisez une valeur sous un verrou, libérez le verrou, puis utilisez cette valeur plus tard, **rien ne garantit qu'elle soit toujours valide**.

Pour qu'une **opération composée** (lecture + calcul + écriture) soit atomique, **toute la séquence** doit être à l'intérieur d'**un même bloc** protégé par le même verrou :

```java
public void increment() {
    synchronized (this) {
        count++;
    }
    synchronized (Counter.class) {
        totalCount = 1 + totalCount;   // lecture, calcul ET écriture
                                       // sous le même verrou → atomique
    }
}
```

###### Bonus — un autre piège : l'ordre d'acquisition des verrous

Quand `c1.increment()` appelle `getTotal()`, Thread A acquiert temporairement **deux moniteurs** dans cet ordre : **moniteur de `c1`** puis **moniteur de `Counter.class`**.

Si quelque part dans le code, un autre thread acquiert ces deux verrous **dans l'ordre inverse** (`Counter.class` puis instance), on a un **risque de deadlock classique** :

```
Thread A : détient moniteur de c1,          attend moniteur de Counter.class
Thread B : détient moniteur de Counter.class, attend moniteur de c1
                              ↓
                       DEADLOCK PERMANENT
```

Règle de prévention : si du code prend plusieurs verrous, **toujours dans le même ordre** partout. Imbriquer un appel à une méthode statique synchronisée dans une méthode d'instance synchronisée crée cet ordre implicite (`this` puis `Class`) — il faut s'assurer que **personne** n'inverse l'ordre ailleurs dans le code.

##### Comment corriger

Règle d'or : **un même verrou pour une même donnée**. Si une variable est accédée par plusieurs méthodes, toutes doivent prendre **le même moniteur**.

Pour `totalCount` qui est `static`, le verrou logique est celui de la classe :

```java
public class Counter {
    private int count = 0;
    private static int totalCount = 0;

    public void increment() {
        synchronized (this) {            // verrou d'instance pour count
            count++;
        }
        synchronized (Counter.class) {   // verrou de classe pour totalCount
            totalCount++;
        }
    }

    public static synchronized int getTotal() {  // même verrou de classe
        return totalCount;
    }
}
```

Maintenant `totalCount` est toujours accédé sous le moniteur de `Counter.class`, peu importe l'instance qui appelle.

#### Tableau récapitulatif

| Type de méthode | Sur quel objet la JVM prend le moniteur ? | Conséquence pratique |
|---|---|---|
| `public synchronized void m()` (instance) | `this` — l'objet receveur de l'appel | Appels parallèles sur **instances différentes** OK ; contention sur la **même instance** |
| `public static synchronized void m()` (statique) | L'objet `Class` (`Counter.class`) | **Tous** les appels statiques sont sérialisés entre eux |
| `synchronized (obj) { ... }` (bloc) | `obj` — l'objet explicitement spécifié | Selon le choix de `obj` (peut être `this`, `Counter.class`, ou tout autre) |

⚠️ **Pour protéger une même donnée**, toutes les sections critiques qui y accèdent doivent acquérir le **MÊME** moniteur. Mélanger verrou-d'instance et verrou-de-classe pour la même donnée = race condition garantie.

### Choix 2 — Trois formes syntaxiques, simples

Plutôt que d'imposer une seule syntaxe verbose, Java offre trois formes :

```java
// Forme 1 : méthode d'instance synchronisée → verrouille this
public synchronized void increment() { count++; }

// Forme 2 : méthode statique synchronisée → verrouille Counter.class
public static synchronized void incrementStatic() { staticCount++; }

// Forme 3 : bloc synchronisé sur un objet quelconque
public void increment() {
    synchronized (this) {
        count++;
    }
}
```

### Choix 3 — Libération automatique du verrou

Contrairement à C/C++, **on ne peut pas oublier `unlock`**. Le compilateur Java génère automatiquement un équivalent `try/finally` qui garantit que le moniteur est libéré, **même en cas d'exception** :

```java
synchronized (lock) {
    riskyOperation();   // peut lever une exception
}
// → le compilateur génère :
//   monitorenter
//   try { riskyOperation(); }
//   finally { monitorexit; }
```

C'est l'**énorme amélioration** par rapport à C. Le programmeur ne peut plus laisser un verrou bloqué par accident.

### Choix 4 — Bytecode dédié

La JVM a **deux instructions spécifiques** au niveau bytecode pour gérer les moniteurs :

```
synchronized (lock) {
    count++;
}
```

Se compile en :

```
aload_1
monitorenter        ◄── acquérir le moniteur de l'objet sur la pile
                        (la JVM bloque le thread si quelqu'un d'autre le détient)

// ─── section critique ───
aload_0
dup
getfield #2         // count
iconst_1
iadd
putfield #2

aload_1
monitorexit         ◄── libérer le moniteur
```

> 📌 **Spécification officielle (JVMS)** : *« When monitorenter is encountered by the Java virtual machine, it acquires the lock for the object referred to by objectref on the stack. »*

### Choix 5 — Réentrance

Si un thread détient déjà un moniteur, il peut le réacquérir **sans se bloquer lui-même**. Un compteur est incrémenté à chaque réacquisition, décrémenté à chaque relâchement. Le moniteur est vraiment libéré quand le compteur revient à 0.

Sans cette propriété, ce code planterait :

```java
public synchronized void outer() {
    inner();   // outer() détient le moniteur de this...
}              // ... inner() voudrait l'acquérir aussi → DEADLOCK ?

public synchronized void inner() {
    // Grâce à la réentrance, le même thread réacquiert le moniteur
    // (count = 2), pas de blocage.
}
```

La réentrance permet d'appeler des méthodes synchronisées depuis d'autres méthodes synchronisées sans réfléchir à des deadlocks auto-infligés.

### Choix 6 — `wait`/`notify`/`notifyAll` greffées sur les moniteurs

Pour la **coordination entre threads** (pas seulement l'exclusion mutuelle), Java ajoute trois méthodes sur tous les objets — `wait()`, `notify()`, `notifyAll()` — qui **doivent être appelées en détenant le moniteur**.

```java
synchronized (queue) {
    while (queue.isEmpty()) {
        queue.wait();   // libère le moniteur ET attend une notification
    }
    Object item = queue.remove();
}

// Sur un autre thread :
synchronized (queue) {
    queue.add(item);
    queue.notifyAll();   // réveille les threads en attente
}
```

C'est l'élégance du modèle : **un seul mécanisme**, le moniteur d'objet, sert à la fois pour l'exclusion mutuelle et pour la coordination.

---

## Acte V — 2004 : la révision du Java Memory Model (JSR-133)

Pendant les premières années (Java 1.0 à 1.4, 1996-2002), `synchronized` fonctionne. **Mais un problème subsiste** : la spécification du Java Memory Model est confuse et incohérente avec ce que font les JVMs réelles.

### Le problème : l'ancien JMM était "cassé"

> *« The original Java memory model developed in 1995 was widely perceived as broken — preventing many runtime optimizations and not providing strong enough guarantees for code safety. »* — [Wikipedia / Java memory model](https://en.wikipedia.org/wiki/Java_memory_model), reflétant la position consensuelle.

> *« There were several serious problems with the old memory model. It was difficult to understand, and therefore widely violated. For example, the old model did not, in many cases, allow the kinds of reorderings that took place in every JVM. This confusion about the implications of the old model was what compelled the formation of JSR-133. »* — [JSR-133 FAQ officielle](https://www.cs.umd.edu/~pugh/java/memoryModel/jsr-133-faq.html)

Concrètement, plusieurs flous historiques :

- **Les champs `final`** : on supposait qu'ils étaient automatiquement visibles aux autres threads une fois le constructeur fini. L'ancien JMM **ne le garantissait pas**.
- **`volatile`** : la sémantique était ambiguë. On ne savait pas exactement ce qu'il garantissait.
- **Les optimisations légales du compilateur** : la spec ne les autorisait pas explicitement, mais toutes les JVMs les faisaient.

### La révision : JSR-133, livrée avec Java 5 en 2004

Le **JSR-133** (Java Specification Request 133), travaillé par Bill Pugh, Doug Lea, Sarita Adve et d'autres, **réécrit complètement** le chapitre 17 de la JLS (Java Language Specification) consacré à la mémoire et aux threads.

Les apports :

1. **Formalisation de `happens-before`** comme primitive du modèle mémoire
2. **`volatile` devient une vraie primitive de synchronisation** (garanties précises sur la visibilité)
3. **Les champs `final` initialisés correctement sont visibles** à tous les threads sans synchronisation (mais sans publication de référence prématurée)
4. **Les optimisations JVM courantes sont autorisées** dans la spec
5. **`synchronized` voit ses garanties précisées** sans changer son comportement attendu

Pour le programmeur, `synchronized` continue de fonctionner exactement comme avant — mais désormais avec une **base formelle solide**. On peut enfin raisonner rigoureusement sur du code multi-threadé Java.

### Schéma de la garantie happens-before (après JSR-133)

```
Thread A                                Thread B
────────                                ────────

  synchronized (lock) {                 // en attente du moniteur
      x = 1;
      y = 2;
  }  // ← libère le moniteur
                                          synchronized (lock) {
                                              // ✅ GARANTI par le JMM :
                                              //    x = 1 et y = 2 sont visibles
                                              read x;  // → 1
                                              read y;  // → 2
                                          }
```

Cette garantie est **formellement définie** par JSR-133 et **valable depuis Java 5** (2004). Avant, elle marchait en pratique mais sans garantie formelle.

---

## Acte VI — 2004 toujours : l'arrivée de `java.util.concurrent`

Même révision, même version (Java 5), **autre révolution** : l'introduction du package `java.util.concurrent` (JSR-166), conçu par **Doug Lea**.

### Pourquoi avait-on besoin de plus que `synchronized` ?

`synchronized` avait des **limitations structurelles** qui devenaient gênantes :

| Limitation de `synchronized` | Conséquence |
|---|---|
| Pas de timeout sur l'acquisition | Si un autre thread est bloqué, on attend indéfiniment |
| Pas d'interruption pendant l'attente | `Thread.interrupt()` n'a aucun effet sur un thread bloqué en attente d'un moniteur |
| Pas de fairness FIFO garantie | Un thread peut "voler" le verrou même si d'autres attendent depuis longtemps |
| Une seule "condition" par moniteur | Difficile d'implémenter des patterns producteur/consommateur avec plusieurs conditions distinctes |
| Performance sous très forte contention | Plusieurs centaines de threads sur un même verrou → goulot |

### La réponse : `java.util.concurrent`

Java 5 introduit tout un écosystème :

```java
// ReentrantLock — alternative à synchronized avec plus de flexibilité
import java.util.concurrent.locks.ReentrantLock;

ReentrantLock lock = new ReentrantLock();
if (lock.tryLock(100, TimeUnit.MILLISECONDS)) {  // ✅ timeout possible
    try {
        // section critique
    } finally {
        lock.unlock();   // ⚠️ explicite, à ne pas oublier
    }
}

// AtomicInteger — pas de verrou du tout (lock-free)
import java.util.concurrent.atomic.AtomicInteger;
AtomicInteger counter = new AtomicInteger(0);
counter.incrementAndGet();   // atomique, sans synchronized

// ConcurrentHashMap — accès concurrent fin (pas un gros verrou)
import java.util.concurrent.ConcurrentHashMap;

// ExecutorService — pool de threads géré
import java.util.concurrent.Executors;
ExecutorService pool = Executors.newFixedThreadPool(10);
```

### Le verdict pour `synchronized`

Beaucoup ont prédit que `synchronized` **disparaîtrait** au profit de `ReentrantLock`. Mais en pratique :

- `synchronized` reste **plus simple syntaxiquement** (pas besoin de `try/finally`)
- `synchronized` reste **plus sûr** (libération automatique)
- Pour les cas simples (90% des situations), il fait largement le boulot
- Les nouvelles APIs **complètent** plutôt qu'elles ne remplacent

La recommandation devient pragmatique : `synchronized` pour le simple, `java.util.concurrent` quand on a besoin de ses fonctionnalités avancées.

---

## Acte VII — Les optimisations JVM (et leur retrait)

Entre Java 6 (2006) et Java 18 (2022), le moteur HotSpot a optimisé `synchronized` de façon importante.

### Java 6+ : Lightweight locking et biased locking

**Constat** : la majorité des objets sont accédés par **un seul thread** la majorité du temps. Pourquoi payer le coût d'un vrai mutex OS dans ce cas ?

- **Lightweight locking** : tant qu'il n'y a pas de contention, on utilise un Compare-And-Swap (CAS) atomique sur le header de l'objet, sans solliciter le noyau. Très rapide.
- **Biased locking** : le moniteur est "biaisé" envers le premier thread qui l'acquiert. Tant que ce thread reste seul, **aucune opération atomique n'est nécessaire**. Encore plus rapide.

Le résultat : `synchronized` non-contendu devient **presque gratuit** (quelques nanosecondes).

### Java 15-18 : retrait du biased locking (JEP 374)

Les concepteurs HotSpot constatent que :

- Les CPU modernes ont rendu le CAS très rapide → le gain de biased locking est minime
- Biased locking complique énormément le code de HotSpot → maintenance lourde
- De nouvelles fonctionnalités (par exemple les valeurs de type compact) sont gênées par cette complexité

Décision officielle ([JEP 374](https://openjdk.org/jeps/374)) :

- **JDK 15 (2020)** : biased locking déprécié et désactivé par défaut
- **JDK 18 (2022)** : code retiré complètement

Pour le programmeur, **rien ne change** dans le comportement de `synchronized` — c'est uniquement une optimisation interne qui a vécu.

---

## Acte VIII — 2023 : les virtual threads cassent `synchronized` (JDK 21)

JDK 21 (septembre 2023) livre **les virtual threads** (JEP 444), la grande nouveauté de Project Loom. C'est une révolution pour la scalabilité — mais elle introduit un **problème inattendu** avec `synchronized`.

### Rappel : comment les virtual threads scalent

Le principe : un virtual thread peut se **démonter** de son carrier (thread plateforme) quand il attend une I/O, libérant le carrier pour servir d'autres VTs. Des millions de VTs peuvent ainsi être multiplexés sur quelques carriers.

### Le problème : `synchronized` empêche le démontage

Considérons ce code, tout à fait raisonnable :

```java
public class DataService {
    public synchronized byte[] getData() {
        byte[] buf = new byte[1024];
        socket.getInputStream().read(buf);   // attente réseau de 100 ms
        return buf;
    }
}
```

En JDK 21–23, quand un virtual thread exécute `getData()` :

1. Le VT entre dans la section `synchronized` (acquiert le moniteur)
2. Le VT appelle `socket.read()` → l'I/O bloque
3. **Le VT ne peut PAS se démonter** → son **carrier reste immobilisé** pendant les 100 ms

C'est le **pinning** (épinglage).

### Pourquoi ce blocage ? (citation JEP 491)

> *« A virtual thread cannot unmount when it runs code inside a synchronized method. […] If a virtual thread were to unmount inside a synchronized instance method, the JDK's scheduler would soon mount some other virtual thread on the now-free platform thread. That other virtual thread, because of its carrier, would be viewed by the JVM as holding the monitor associated with the instance. Mutual exclusion would be lost. »* — [JEP 491](https://openjdk.org/jeps/491)

Cette citation est dense — décortiquons-la mécaniquement pour bien comprendre **pourquoi** la JVM était obligée de prévenir le démontage.

#### Rappel par contraste — une I/O sans `synchronized` ne pose aucun problème

Quand un VT fait une I/O classique (sans détenir de moniteur), tout se passe bien :

```
VT-A sur Carrier-3
  → socket.read() retourne EAGAIN (pas de données)
  → VT-A yield, sa pile est sauvée sur le heap
  → Carrier-3 LIBRE → prend VT-B et l'exécute
  → ... données arrivent ...
  → VT-A remonté sur un carrier (peut-être Carrier-7), continue

✅ AUCUN MONITEUR n'était impliqué → aucun risque
```

Pas de moniteur en jeu = on peut faire ce qu'on veut avec les carriers, le démontage est sûr.

#### Le problème spécifique : qui possède le moniteur ?

Maintenant la même I/O à l'intérieur d'un `synchronized` : VT-A détient un moniteur. Et c'est là qu'on a un problème **d'identité** très précis.

Avant JDK 24, l'implémentation native du moniteur (code C++ de HotSpot) stockait son propriétaire sous la forme d'**un pointeur vers un thread plateforme**, pas un VT :

```
Monitor M (du DataService instance) :
  _owner = pointeur vers Carrier-3   ← un thread PLATEFORME
  _recursions = 1
```

**La notion de virtual thread n'existait pas dans cette structure.** Le moniteur ne savait identifier son propriétaire qu'au niveau du thread plateforme — c'est comme ça depuis Java 1.0 en 1996.

#### Le scénario qui casserait tout si on autorisait le yield

Imaginons que la JVM autorise VT-A à se démonter malgré le moniteur :

```
ÉTAPE 1 — VT-A sur Carrier-3, détient le moniteur M
           M._owner = Carrier-3

ÉTAPE 2 — VT-A fait socket.read() → EAGAIN
           VT-A yield, pile sauvée sur le heap
           Carrier-3 devient LIBRE

           ⚠️ M._owner pointe TOUJOURS vers Carrier-3
              (le moniteur n'a pas été libéré — VT-A en est
               le propriétaire logique, il est juste suspendu)

ÉTAPE 3 — Carrier-3 prend VT-B dans la file et l'exécute

ÉTAPE 4 — VT-B appelle dataService.someOtherSynchronizedMethod()
           → la JVM vérifie : qui détient M ?
           → M._owner = Carrier-3
           → "Sur quel carrier tourne le thread courant ?"
           → Carrier-3
           → "Donc le thread actuel détient déjà M (réentrance)"
           → VT-B ENTRE dans la méthode synchronisée SANS ATTENDRE

           ⚠️ EXCLUSION MUTUELLE CASSÉE
           VT-B exécute du code synchronisé qu'il ne possède pas
```

Et c'est encore pire si VT-B fait du nettoyage :

```
ÉTAPE 5 — VT-B sort de someOtherSynchronizedMethod()
           → monitorexit exécuté
           → M._recursions décrémenté
           → si _recursions atteint 0, M._owner = null

           ⚠️ VT-A vient de PERDRE son moniteur SANS LE SAVOIR
              alors qu'il est suspendu et croit encore le détenir

ÉTAPE 6 — Plus tard, les données arrivent
           VT-A remonté → continue son code "protégé"
           → mais M est libre, n'importe qui peut entrer
           → corruption potentielle de l'état partagé
```

C'est cela, mot pour mot, qu'évoque la citation JEP 491 : *« mutual exclusion would be lost »*.

#### Le choix défensif de la JVM : pinner plutôt que corrompre

Face à ce dilemme, les concepteurs de Loom ont choisi la solution **sûre mais coûteuse** :

> *« Accordingly, the JVM actively prevents a virtual thread from unmounting inside a synchronized method. »* — JEP 491

C'est-à-dire : **plutôt que de risquer une corruption de l'exclusion mutuelle, la JVM préfère pinner le VT** (et donc immobiliser son carrier). Mieux vaut perdre des performances que de casser la correction des sections synchronisées.

```
VT-A sur Carrier-3, détient le moniteur M
  → socket.read() → EAGAIN
  → la JVM voudrait normalement faire yield...
  → ... mais détecte que VT-A détient un moniteur
  → REFUSE le yield → VT-A reste monté sur Carrier-3
  → le read() bloque le thread Carrier-3 dans le syscall

⛔ Carrier-3 PINNED : immobilisé pendant 100 ms
   (mais l'exclusion mutuelle est intacte)
```

#### Pourquoi cette implémentation, historiquement ?

Quand `synchronized` a été conçu en 1996, **il n'y avait qu'un type de thread** : le thread plateforme. L'idée même qu'un "thread Java" puisse être autre chose qu'un thread OS n'existait pas. Donc associer le propriétaire d'un moniteur à un thread plateforme était **naturel et optimal**.

Pendant 27 ans (1996-2023), cette implémentation a été :

- **Hautement optimisée** (biased locking, lightweight locking, opérations CAS sur le header d'objet)
- **Profondément intégrée** dans le code natif de HotSpot
- **Critique pour les performances** de millions d'applications

Quand les virtual threads sont arrivés en JDK 21, **changer cette implémentation pour qu'elle tracke l'identité par VT était un chantier immense**, qui ne pouvait pas être livré en même temps que JEP 444. JEP 491 a été le projet dédié à cette refonte, livré 18 mois plus tard.

#### En avant-goût : ce que JEP 491 a réellement changé

La résolution est conceptuellement simple — la mise en œuvre, beaucoup moins :

```
Avant JDK 24 (problème) :
  Monitor M :
    _owner = pointeur vers Carrier-3   ← un thread plateforme
    
Après JDK 24 (corrigé) :
  Monitor M :
    _owner = pointeur vers VT-A         ← un virtual thread
```

Avec ce changement, le scénario problématique disparaît : si VT-A se démonte et que Carrier-3 prend VT-B, `M._owner` pointe toujours vers VT-A. Quand VT-B vérifie s'il détient M, la réponse est non. **L'exclusion mutuelle est préservée, ET le démontage devient sûr.**

C'est cette réécriture profonde qui a permis le speedup spectaculaire (31,79 s → 0,45 s sur le benchmark documenté), qu'on verra à l'Acte IX.

### La conséquence en production : starvation et deadlocks

Avec beaucoup de VTs faisant des opérations bloquantes dans des `synchronized`, **tous les carriers peuvent se retrouver pinned simultanément**. Le pool de carriers (par défaut `maxPoolSize=256`) sature, et **plus aucun virtual thread ne peut s'exécuter**. C'est de la **starvation** dans le meilleur des cas, du **deadlock** dans le pire.

Cas documenté publiquement : **Netflix a rapporté un deadlock en production** dû à ce mécanisme, ce qui a accéléré la priorisation de la résolution.

### La parade en JDK 21–23 : migrer vers `ReentrantLock`

`ReentrantLock` (de `java.util.concurrent.locks`) est implémenté en Java pur, sans utiliser le moniteur natif d'un objet. Il **ne pin pas** les virtual threads. La recommandation officielle pour JDK 21–23 est donc :

```java
// AVANT (JDK 21-23, problématique avec virtual threads)
public synchronized byte[] getData() {
    byte[] buf = new byte[1024];
    socket.read(buf);
    return buf;
}

// APRÈS (JDK 21-23, viable avec virtual threads)
private final ReentrantLock lock = new ReentrantLock();

public byte[] getData() {
    lock.lock();
    try {
        byte[] buf = new byte[1024];
        socket.read(buf);
        return buf;
    } finally {
        lock.unlock();
    }
}
```

Des bibliothèques populaires ont fait cette migration :

- **MySQL Connector/J 9.0** (Bug #110512) — remplacé `synchronized` par `ReentrantLock`
- **HikariCP** — idem pour les sections critiques avec I/O
- **Apache HttpClient 5.4**
- **Caffeine** (cache local)

Pendant deux ans (2023-2025), `synchronized` est devenu **suspect** dans le code des bibliothèques de référence.

---

## Acte IX — 2025 : le pinning est corrigé (JDK 24, JEP 491)

JDK 24 (mars 2025) livre **JEP 491 — Synchronize Virtual Threads without Pinning**, qui résout définitivement le problème.

### Ce qui a changé

> *« The monitor is now associated with the virtual thread itself, not the carrier. »* — Documentation officielle JEP 491

La JVM a été réécrite pour que **le moniteur associe l'identité par virtual thread**, plus par carrier. Conséquence :

1. Un VT à l'intérieur d'un `synchronized` **peut maintenant se démonter** sans casser l'exclusion mutuelle
2. Quand il est remonté plus tard (sur le même carrier ou un autre), la JVM **se souvient** qu'il détient le moniteur
3. **Plus de pinning** sur `synchronized` ni sur `Object.wait()`

### Le benchmark officiel

Le projet [danvega/pinning](https://github.com/danvega/pinning) propose un benchmark mesurant 5000 virtual threads, chacun faisant un peu de CPU puis dormant 5 ms à l'intérieur d'un `synchronized` (avec `parallelism=1` pour exagérer l'effet) :

| Version JDK | Temps total |
|---|---|
| JDK 21.0.6 | **31,79 secondes** |
| JDK 24 | **0,45 secondes** |

**~70× plus rapide** sur ce benchmark. Le gain en production réelle dépend du ratio de blocages dans des `synchronized`, mais l'amélioration est spectaculaire dès qu'il y en a.

### Les cas qui pinent encore en JDK 25

Le fix n'est pas total : certains cas continuent de pin un virtual thread :

- Appels JNI/FFM bloquants (le carrier ne peut pas être démonté pendant un appel natif)
- Blocages dans un initialiseur de classe (`<clinit>`)
- Attente d'initialisation d'une classe par un autre thread
- Résolution de références symboliques au chargement

En pratique applicative : seul **JNI/FFM** est régulièrement rencontré. Le JFR event `jdk.VirtualThreadPinned` (seuil 20 ms par défaut) permet de surveiller ces cas résiduels.

### La recommandation officielle

> *« Once the synchronized keyword no longer pins virtual threads, you can choose between synchronized and the APIs in the java.util.concurrent.locks package based solely upon which best solves the problem at hand. »* — [JEP 491](https://openjdk.org/jeps/491)

Traduction : **on n'a plus à choisir `ReentrantLock` pour éviter le pinning**. On choisit selon les besoins fonctionnels :

- Besoin de timeout, interruption, fairness, conditions multiples → `ReentrantLock`
- Cas simples → `synchronized` reste largement préférable (plus concis, libération automatique)

---

## Acte X — Aujourd'hui (JDK 25 LTS) : la boucle est bouclée

Nous sommes en 2026. JDK 25 est la version LTS courante. Trente ans après l'introduction de `synchronized` en Java 1.0, le bilan est intéressant.

### Frise chronologique

```
1995 ───────────────────────────────────────────────────────── 2026
 │
 ├─ 1996  Java 1.0  : synchronized inventé, threads intégrés au langage
 │
 ├─ 2004  Java 5    : JSR-133 (révision du Memory Model)
 │                    java.util.concurrent (ReentrantLock, Atomics…)
 │
 ├─ 2006  Java 6    : optimisations JVM (lightweight + biased locking)
 │
 ├─ 2020  Java 15   : biased locking déprécié (JEP 374)
 ├─ 2022  Java 18   : biased locking retiré
 │
 ├─ 2023  Java 21   : virtual threads (JEP 444)
 │                    ⚠️ problème de pinning avec synchronized
 │
 ├─ 2025  Java 24   : JEP 491 corrige le pinning
 │
 └─ 2025  Java 25 LTS : synchronized fonctionne pleinement avec les VTs
                       Boucle bouclée — recommandation à nouveau neutre
```

### Trois enseignements

**1. La sémantique du mot-clé n'a quasiment pas bougé en 30 ans.**
Le `synchronized` qu'on écrit en 2026 a le même sens (exclusion mutuelle + happens-before) que celui de 1996. Ce qui a changé, c'est l'**infrastructure autour** : le Memory Model formalisé, les alternatives ajoutées, les optimisations JVM, le modèle de threads enrichi.

**2. La cohabitation `synchronized` ↔ `java.util.concurrent` est stable.**
On a craint la disparition de `synchronized` en 2004, en 2010, en 2023. À chaque fois, il a survécu parce qu'**il reste la primitive la plus simple** pour le cas commun. Les alternatives existent pour les cas avancés, c'est tout.

**3. La crise des virtual threads (2023-2025) a été un soubresaut, pas une condamnation.**
Pendant deux ans, on a recommandé d'éviter `synchronized` avec virtual threads. JEP 491 a tout remis en place. La leçon : les **primitives fondamentales d'un langage** survivent aux évolutions, parce qu'elles ont été pensées avec assez de marge pour évoluer (ici, en associant le moniteur au VT plutôt qu'au carrier).

### Recommandation pratique aujourd'hui

```java
// 90 % des cas : utiliser synchronized
public class Counter {
    private int count = 0;

    public synchronized void increment() {
        count++;
    }

    public synchronized int get() {
        return count;
    }
}

// 10 % des cas : utiliser ReentrantLock pour ses fonctionnalités
public class FairLimiter {
    private final ReentrantLock lock = new ReentrantLock(true);   // fairness FIFO

    public boolean tryAcquire(long ms) throws InterruptedException {
        return lock.tryLock(ms, TimeUnit.MILLISECONDS);   // timeout
    }
}
```

Pour le code existant migré en 2023-2024 de `synchronized` vers `ReentrantLock` à cause du pinning : **inutile de remigrer** vers `synchronized` (JEP 491 le dit explicitement). Le code marche, laissez-le.

---

## Ce qu'il faut retenir

1. **`synchronized` est né avec Java en 1996** pour résoudre deux problèmes spécifiques de la programmation multi-thread : la **race condition** (deux threads modifient une même donnée sans coordination) et la **visibilité mémoire** (les caches CPU peuvent garder des copies obsolètes des variables). Une seule syntaxe Java, deux garanties offertes.

2. **Le design fondateur a fait des choix élégants** : chaque objet a son propre moniteur (gratuit, implicite), trois formes syntaxiques (méthode d'instance, méthode statique, bloc), libération automatique du moniteur même en cas d'exception (avantage majeur sur les `pthread_mutex_lock`/`unlock` du C), réentrance pour permettre les appels imbriqués, et `wait`/`notify` greffés sur le même mécanisme pour la coordination.

3. **2004 a été une année charnière** : la révision du Java Memory Model (JSR-133) a formalisé les garanties de `synchronized` (l'ancien JMM était officiellement reconnu comme "cassé"), et l'arrivée de `java.util.concurrent` (Doug Lea) a apporté des alternatives flexibles (`ReentrantLock`, `Atomic*`, `ConcurrentHashMap`, `ExecutorService`) — pas pour remplacer `synchronized` mais pour compléter ses limites (pas de timeout, pas d'interruption, une seule condition par lock).

4. **Les optimisations JVM (Java 6+) ont rendu `synchronized` quasi gratuit** dans les cas non-contendus (lightweight locking, biased locking). Le biased locking a été retiré en JDK 18 parce que les CPU modernes l'ont rendu marginal, mais cela n'a rien changé au comportement vu du code.

5. **Les virtual threads (JDK 21, 2023) ont introduit un problème inattendu : le pinning.** Sous `synchronized`, un VT ne pouvait pas se démonter — le carrier restait immobilisé. C'était une cause documentée de starvation et de deadlocks en production (Netflix l'a rapporté). La parade : migrer les sections critiques contenant des I/O vers `ReentrantLock` (que MySQL Connector/J, HikariCP, Apache HttpClient ont fait).

6. **JDK 24 (JEP 491, mars 2025) a corrigé le pinning** en associant le moniteur **à l'identité du virtual thread** plutôt qu'au carrier. Sur le benchmark officiel : **31,79 s en JDK 21 → 0,45 s en JDK 24**. Quelques cas marginaux pinent encore (JNI/FFM, initialiseurs de classe) mais sont rares en pratique web.

7. **Aujourd'hui (JDK 25 LTS)**, la recommandation est revenue à la neutralité : *« choose between synchronized and the APIs in java.util.concurrent.locks based solely upon which best solves the problem at hand »* (JEP 491). Pour le cas simple → `synchronized` reste le plus concis et sûr. Pour les cas avancés (timeout, interruption, fairness, conditions multiples) → `ReentrantLock` et `java.util.concurrent`. **`synchronized` n'est plus suspect, son procès est terminé.**

---

## Sources officielles

- [Java Language Specification, chapitre 17 — Threads and Locks](https://docs.oracle.com/javase/specs/jls/se21/html/jls-17.html)
- [Java Virtual Machine Specification, section 2.11.10 — Synchronization](https://docs.oracle.com/javase/specs/jvms/se21/html/jvms-2.html#jvms-2.11.10)
- [The Java™ Tutorials — Concurrency](https://docs.oracle.com/javase/tutorial/essential/concurrency/)
- [JSR-133 — Java Memory Model and Thread Specification (2004)](https://www.cs.umd.edu/~pugh/java/memoryModel/jsr-133-faq.html)
- [JEP 374 — Disable and Deprecate Biased Locking (JDK 15)](https://openjdk.org/jeps/374)
- [JEP 444 — Virtual Threads (JDK 21)](https://openjdk.org/jeps/444)
- [JEP 491 — Synchronize Virtual Threads without Pinning (JDK 24)](https://openjdk.org/jeps/491)
