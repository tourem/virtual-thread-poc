# La mémoire de la JVM : où vit chaque chose, et pourquoi

> Un article qui explique précisément **où la JVM range les choses** (objets, variables locales, métadonnées de classes…) et **pourquoi cette organisation existe**. On commence par l'historique (comment on en est arrivés là), puis on dissèque chaque zone une par une. Tout est sourcé sur les documentations officielles : JVM Specification, JEPs, doc OpenJDK.

## Table des matières

- [1. De quoi on parle](#1-de-quoi-on-parle)
- [2. Histoire : comment l'organisation mémoire de la JVM a évolué (JDK 1 → JDK 25)](#2-histoire--comment-lorganisation-mémoire-de-la-jvm-a-évolué-jdk-1--jdk-25)
- [3. Les zones de mémoire de la JVM, une par une](#3-les-zones-de-mémoire-de-la-jvm-une-par-une)
- [4. La question centrale : pourquoi le heap, et pas la pile, pour les objets ?](#4-la-question-centrale--pourquoi-le-heap-et-pas-la-pile-pour-les-objets-)
- [5. Avant / Après : où va exactement chaque variable ?](#5-avant--après--où-va-exactement-chaque-variable-)
- [6. Tableau récapitulatif](#6-tableau-récapitulatif)
- [7. Lien avec les virtual threads](#7-lien-avec-les-virtual-threads)
- [8. Ce qu'il faut retenir](#8-ce-quil-faut-retenir)
- [9. Sources officielles](#9-sources-officielles)

---

## 1. De quoi on parle

Quand un programme Java tourne, la JVM organise la mémoire qu'elle gère en **plusieurs zones distinctes** — pas une seule grosse poche de RAM. Chaque zone a un rôle précis :

- Certaines stockent les **objets** que tu crées avec `new`.
- D'autres stockent les **variables locales** d'une méthode en cours d'exécution.
- D'autres encore stockent les **classes elles-mêmes** (leurs bytecodes, leurs champs statiques).

Cette organisation n'est pas un détail d'implémentation arbitraire : elle est **définie par la spécification officielle** de la JVM (*The Java Virtual Machine Specification*), et chaque zone existe pour résoudre un problème précis.

> **Image pour démarrer** : pense à un atelier d'artisan. Tu n'as pas un seul gros bac où tu jettes tout en vrac. Tu as :
> - Un établi (la pile) pour le travail en cours, où tu poses ce qui sert *maintenant* puis ranges
> - Une grande étagère partagée (le heap) où tu stockes les pièces finies, accessibles à tous les artisans
> - Une bibliothèque de plans (la method area) où tu consultes les schémas des objets à fabriquer
>
> Chaque endroit a sa raison d'être. Si tu mettais les plans sur l'établi, l'établi serait saturé. Si tu mettais les pièces finies sur ton établi personnel, tes collègues ne pourraient pas y accéder. Le rangement n'est **pas un choix esthétique** : il découle des contraintes du travail.

C'est pareil pour la JVM. Et cette organisation a **évolué** depuis JDK 1.0 (1996) jusqu'à aujourd'hui — chaque évolution répondant à un problème concret.

---

## 2. Histoire : comment l'organisation mémoire de la JVM a évolué (JDK 1 → JDK 25)

### Le point de départ — JDK 1.0 à 1.4 (1996–2002)

Dès le départ, la spec JVM définit **cinq zones de données runtime** :

```
┌─────────────────────────────────────────────────────────┐
│  Zones PARTAGÉES entre tous les threads                  │
│  ┌──────────────┐  ┌──────────────────────────────────┐ │
│  │     Heap     │  │   Method Area (zone des méthodes) │ │
│  │  (les objets)│  │   métadonnées des classes         │ │
│  └──────────────┘  └──────────────────────────────────┘ │
└─────────────────────────────────────────────────────────┘
┌─────────────────────────────────────────────────────────┐
│  Zones PRIVÉES à chaque thread                            │
│  ┌──────────┐  ┌──────────┐  ┌─────────────────────────┐│
│  │   PC     │  │   JVM    │  │  Native Method Stack    ││
│  │ Register │  │  Stack   │  │  (pour JNI)             ││
│  └──────────┘  └──────────┘  └─────────────────────────┘│
└─────────────────────────────────────────────────────────┘
```

Cette structure est gravée dans la spec officielle (*JVM Specification, Chapter 2.5*). Elle n'a pas changé **conceptuellement** depuis : ce sont les **implémentations** qui ont évolué.

Dans HotSpot (l'implémentation de référence d'OpenJDK), le heap est en plus divisé en **générations** pour optimiser le ramasse-miettes :

```
HEAP HotSpot (JDK 1.4 → 7)

┌────────────────────────────────────────────────────────────────────────┐
│                          HEAP                                            │
│  ┌──────────────────────────────────────┐  ┌─────────────────────────┐  │
│  │  Young Generation (objets jeunes)     │  │    Old Generation       │  │
│  │  ┌──────┐ ┌────┐ ┌────┐               │  │    (objets âgés)        │  │
│  │  │ Eden │ │ S0 │ │ S1 │               │  │                          │  │
│  │  └──────┘ └────┘ └────┘               │  │                          │  │
│  └──────────────────────────────────────┘  └─────────────────────────┘  │
│  ┌─────────────────────────────────────────────────────────────────────┐│
│  │   Permanent Generation (PermGen)                                     ││
│  │   métadonnées des classes, statiques, constantes                     ││
│  └─────────────────────────────────────────────────────────────────────┘│
└────────────────────────────────────────────────────────────────────────┘
```

L'idée derrière les générations : **la plupart des objets meurent jeunes** (hypothèse générationnelle faible). Si on les sépare par âge, le GC peut visiter plus souvent les jeunes (peu coûteux, beaucoup à libérer) et moins souvent les vieux (coûteux, peu à libérer).

### Le problème — la Permanent Generation (PermGen)

Dès le début, HotSpot stocke les **métadonnées de classes** (le bytecode des méthodes, les noms, les types, etc.) dans une zone appelée **PermGen**, à l'intérieur du heap mais traitée à part.

C'était une solution simple à implémenter. **Mais les problèmes se sont accumulés au fil des années** :

1. **Taille fixe difficile à dimensionner** : il fallait deviner combien de classes l'application allait charger via `-XX:PermSize` et `-XX:MaxPermSize`. Trop petit → `OutOfMemoryError: PermGen space`. Trop grand → mémoire gaspillée.

2. **Fuites mémoire dans les conteneurs Tomcat / JBoss** : à chaque redéploiement d'une webapp, l'ancien classloader devait être libéré. Souvent, il restait des références orphelines, et PermGen se remplissait progressivement jusqu'à OOM. Symptôme classique du Java EE des années 2010.

3. **GC compliqué** : chaque garbage collector (Serial, Parallel, CMS) avait du **code dédié** pour gérer PermGen, multipliant la complexité de HotSpot.

4. **Incompatible avec l'autre JVM d'Oracle** : après l'acquisition de BEA (JRockit) en 2008 puis de Sun (HotSpot) en 2010, Oracle s'est retrouvé avec deux JVM concurrentes. JRockit ne stockait pas les métadonnées dans le heap mais en **mémoire native**. La direction stratégique a été d'unifier vers ce modèle.

> 📌 **L'erreur tristement célèbre** :
> ```
> java.lang.OutOfMemoryError: PermGen space
> ```
> Plein de devs Java EE des années 2008–2014 l'ont vue. C'est exactement ce qu'on cherchait à éliminer.

### La solution — JDK 7 puis JDK 8 (2011, 2014)

**JDK 7 (2011)** : première étape. Les **chaînes internées** (`String.intern()`) sont déplacées de PermGen vers le heap principal. Petit pas, mais signe avant-coureur.

**JDK 8 (2014) — JEP 122** : *Remove the Permanent Generation*. C'est l'évolution majeure. PermGen disparaît, remplacé par le **Metaspace**.

> **Source officielle** ([JEP 122](https://openjdk.org/jeps/122)) : *« Remove the permanent generation from the Hotspot JVM and thus the need to tune the size of the permanent generation. »*

```
HEAP HotSpot (JDK 8+)

┌─────────────────────────────────────────────────────────────────────┐
│                          HEAP                                         │
│  ┌──────────────────────────────────────┐  ┌────────────────────────┐│
│  │  Young Generation                     │  │   Old Generation       ││
│  │  ┌──────┐ ┌────┐ ┌────┐               │  │   (objets âgés)        ││
│  │  │ Eden │ │ S0 │ │ S1 │               │  │                        ││
│  │  └──────┘ └────┘ └────┘               │  │                        ││
│  └──────────────────────────────────────┘  └────────────────────────┘│
└─────────────────────────────────────────────────────────────────────┘

         ↓  PermGen N'EXISTE PLUS  ↓

┌─────────────────────────────────────────────────────────────────────┐
│  MÉMOIRE NATIVE (en dehors du heap JVM)                              │
│  ┌─────────────────────────────────────────────────────────────────┐│
│  │  Metaspace : métadonnées des classes                            ││
│  │  → grandit dynamiquement                                         ││
│  │  → géré par un allocateur dédié, en C++ HotSpot                  ││
│  └─────────────────────────────────────────────────────────────────┘│
└─────────────────────────────────────────────────────────────────────┘
```

**Ce qui change concrètement** :

| Aspect | PermGen (avant JDK 8) | Metaspace (JDK 8+) |
|---|---|---|
| Emplacement | Dans le heap JVM | Mémoire native (en dehors du heap) |
| Taille par défaut | Limitée par `-XX:MaxPermSize` | Pas de limite par défaut (limitée par RAM système) |
| Tuning | Manuel obligatoire | Automatique, optionnellement borné par `-XX:MaxMetaspaceSize` |
| Code GC | Spécifique dans chaque GC | Géré par un allocateur dédié unique |
| Erreur | `OOM: PermGen space` | `OOM: Metaspace` (beaucoup plus rare) |

Les options `-XX:PermSize` et `-XX:MaxPermSize` deviennent **ignorées** à partir de JDK 8, avec un warning au démarrage si elles sont présentes.

### Suite — JDK 9 à 25

**JDK 9 (2017) — G1 devient le GC par défaut** ([JEP 248](https://openjdk.org/jeps/248)). G1 (Garbage-First) avait été introduit en JDK 7 mais n'était pas le défaut. Il découpe le heap en **régions de taille fixe** plutôt qu'en générations contiguës, ce qui simplifie la collection des gros heaps.

**JDK 11 (2018) — ZGC expérimental** ([JEP 333](https://openjdk.org/jeps/333)). Nouveau GC orienté **basse latence** : pauses < 10 ms, conçu pour des heaps jusqu'à plusieurs To.

**JDK 11 (2018) — Epsilon GC** ([JEP 318](https://openjdk.org/jeps/318)). Un GC qui ne libère rien — utile pour tests et benchmarks.

**JDK 15 (2020)** : **ZGC** ([JEP 377](https://openjdk.org/jeps/377)) et **Shenandoah** ([JEP 379](https://openjdk.org/jeps/379)) passent en *production-ready*. Deux options pour les workloads à très basse latence.

**JDK 16 (2021) — Elastic Metaspace** ([JEP 387](https://openjdk.org/jeps/387)). Le Metaspace de JDK 8 fonctionnait bien mais avait du mal à rendre la mémoire au système après des cycles intenses de chargement/déchargement de classes. JEP 387 le rend plus **élastique** : il peut rendre la mémoire de façon plus agressive quand elle n'est plus utilisée. Bénéfique surtout pour les conteneurs (Docker / Kubernetes).

**JDK 21 (2023) — Generational ZGC** ([JEP 439](https://openjdk.org/jeps/439)). ZGC devient générationnel — il sépare jeunes et vieux objets, comme G1, mais en gardant ses caractéristiques de basse latence.

**JDK 24 (2025) — Generational ZGC par défaut** ([JEP 474](https://openjdk.org/jeps/474)). La version non-générationnelle de ZGC est dépréciée.

### Vue d'ensemble de l'évolution

```
JDK 1.0  ─── 5 zones runtime : heap, method area, stack, PC, native stack
JDK 1.4  ─── HotSpot heap générationnel (Young + Old + PermGen)
JDK 7    ─── Interned strings sortent de PermGen vers heap principal
             G1 introduit (expérimental)
JDK 8    ─── 🔥 PermGen supprimé → Metaspace (mémoire native) [JEP 122]
JDK 9    ─── G1 devient le GC par défaut [JEP 248]
JDK 11   ─── ZGC expérimental [JEP 333], Epsilon [JEP 318]
JDK 15   ─── ZGC et Shenandoah production-ready [JEP 377, 379]
JDK 16   ─── Elastic Metaspace [JEP 387]
JDK 21   ─── Generational ZGC [JEP 439]
JDK 24   ─── Generational ZGC par défaut [JEP 474]
JDK 25   ─── LTS courante, structure stable
```

**Le point important** : depuis JDK 8, **la structure mémoire fondamentale est stable**. Les évolutions ultérieures sont des améliorations des **garbage collectors** et de la **gestion** des zones, pas des changements de la structure elle-même.

---

## 3. Les zones de mémoire de la JVM, une par une

On reprend les 5 zones définies par la spec officielle, et pour chacune : **ce qu'on y met**, **pourquoi**, et **un exemple de code** qui le rend visible.

### 3.1 Le heap : pour les objets et les tableaux

> **Source officielle** ([JVM Spec §2.5.3](https://docs.oracle.com/javase/specs/jvms/se21/html/jvms-2.html#jvms-2.5.3)) : *« The heap is the run-time data area from which memory for all class instances and arrays is allocated. The heap is created on virtual machine start-up. Heap storage for objects is reclaimed by an automatic storage management system (known as a garbage collector). »*

**Ce qu'on y met** : **toute instance d'objet** (`new MaClasse()`) et **tout tableau** (`new int[100]`, `new String[]{"a","b"}`). Sans exception. C'est la zone qu'on appelle communément "la mémoire" d'une application Java.

**Pourquoi cette zone existe** :

1. **Les objets doivent survivre à la méthode qui les crée**. Si tu crées un `Order` dans `findOrder()` et le retournes, l'objet doit exister après que la méthode a rendu. Une variable locale, elle, disparaît avec la méthode. Le heap est conçu pour cette **durée de vie non liée à un appel de méthode**.

2. **Les objets peuvent être partagés entre threads**. Le heap est **partagé entre tous les threads** d'une même JVM. Un objet créé par le thread A peut être référencé et utilisé par le thread B. Une zone privée à un thread (comme la pile) ne pourrait pas faire ça.

3. **La gestion manuelle est trop dangereuse**. Java a choisi dès le départ la **gestion automatique** (garbage collection) plutôt que `malloc`/`free` à la C. Le heap est l'endroit où le GC opère. Les autres zones (pile, PC register) ont des durées de vie tellement prédictibles qu'on n'a pas besoin de GC pour les gérer.

**Exemple de code** :

```java
public class Order {
    private Long id;
    private String customer;
}

public Order findOrder(Long id) {
    Order order = new Order();   // ◄── allocation sur le HEAP
    order.id = id;
    order.customer = "Alice";    // "Alice" est aussi sur le heap (String pool)
    return order;                 // l'objet survit à la méthode
}

public void main(String[] args) {
    Order o = findOrder(42L);    // o est dans la pile de main(),
                                  // MAIS l'objet pointé vit dans le heap
    int[] tableau = new int[10]; // tableau aussi alloué sur le heap
}
```

**Lifecycle** :

```
new Order()  ──►  Allocation dans Young Generation (Eden)
   │
   │ Survit à plusieurs GC ?
   ▼
   ├─ NON  → Détruit par GC → mémoire récupérée
   └─ OUI  → Promu vers Survivor → puis Old Generation
                                   → puis collecté plus tard par un Full GC
```

### 3.2 La JVM Stack : pour les frames de méthode (variables locales)

> **Source officielle** ([JVM Spec §2.5.2](https://docs.oracle.com/javase/specs/jvms/se21/html/jvms-2.html#jvms-2.5.2)) : *« Each Java Virtual Machine thread has a private Java Virtual Machine stack, created at the same time as the thread. A Java Virtual Machine stack stores frames. […] It holds local variables and partial results, and plays a part in method invocation and return. »*

**Ce qu'on y met** : pour **chaque méthode en cours d'exécution**, une **frame** qui contient :

- Les **variables locales** (paramètres et variables déclarées dans la méthode)
- La **pile d'opérandes** (où la JVM met les valeurs intermédiaires des calculs)
- Une **référence au runtime constant pool** de la classe contenant la méthode
- L'**adresse de retour** (où reprendre après l'appel)

**⚠️ Précision importante** : pour les variables locales de **type référence** (`Order order = new Order()`), c'est **la référence** qui est sur la pile — l'objet lui-même est sur le heap. C'est l'erreur classique : *« les variables sont sur la pile »* est **partiellement vrai** : pour les primitives oui (`int x = 5`), pour les objets c'est juste leur référence.

**Pourquoi cette zone existe** :

1. **La pile suit naturellement le flux des appels de méthodes**. Quand `main()` appelle `findOrder()` qui appelle `database.query()`, on **empile** trois frames. Quand `query()` retourne, sa frame est **dépilée**. C'est un schéma **LIFO (Last In, First Out)** qui correspond exactement à la sémantique d'appel/retour.

2. **L'allocation et la libération sont triviales et ultra-rapides**. Allouer une frame, c'est juste **décrémenter un pointeur de pile**. La libérer, c'est l'incrémenter. Pas de recherche, pas de GC, pas de fragmentation. Quelques nanosecondes par appel.

3. **Pas de partage entre threads → pas de synchronisation**. Chaque thread a sa propre pile. Aucun verrou, aucun coût de synchronisation. C'est ce qui rend les variables locales **automatiquement thread-safe** (chaque thread voit ses propres locales).

**Exemple de code** :

```java
public int calculer(int a, int b) {
    int somme = a + b;        // 'a', 'b', 'somme' sur la PILE
    int produit = a * b;      // 'produit' aussi sur la pile
    return somme + produit;
}

public void main(String[] args) {
    int x = 10;               // 'x' sur la pile de main()
    int y = 20;               // 'y' aussi
    int r = calculer(x, y);   // → empile une frame pour calculer()
                              //   → cette frame a 'a', 'b', 'somme', 'produit'
                              // → quand calculer() retourne, sa frame disparaît
                              // 'r' est sur la pile de main()
}
```

**Visualisation de la pile à l'instant où on est dans `calculer()`** :

```
Pile JVM du thread main :

   ┌──────────────────────────────┐  ◄── sommet de la pile
   │  Frame de calculer()          │
   │    a = 10                     │
   │    b = 20                     │
   │    somme = 30                 │
   │    produit = 200              │
   │    @ return → instruction de main() │
   ├──────────────────────────────┤
   │  Frame de main()              │
   │    args = [...]               │
   │    x = 10                     │
   │    y = 20                     │
   │    r = <pas encore assigné>   │
   └──────────────────────────────┘  ◄── base de la pile
```

> 📌 **Note sur la taille de la pile** : chaque thread a sa propre pile, dimensionnée à la création via `-Xss` (par défaut typiquement 512 Ko à 1 Mo selon l'OS). Si la pile déborde (récursion trop profonde), c'est `StackOverflowError`. Pour des threads très nombreux, cette pile native est **le coût principal** d'un thread plateforme — d'où l'intérêt des virtual threads, qui ne consomment **pas** cette pile native pour stocker leur état durablement (voir §7).

### 3.3 La Method Area (Metaspace depuis JDK 8) : pour les métadonnées des classes

> **Source officielle** ([JVM Spec §2.5.4](https://docs.oracle.com/javase/specs/jvms/se21/html/jvms-2.html#jvms-2.5.4)) : *« The method area stores per-class structures such as the run-time constant pool, field and method data, and the code for methods and constructors. […] The method area is shared among all Java Virtual Machine threads. »*

**Ce qu'on y met** :

- Le **bytecode** des méthodes (le code compilé `.class`)
- La **structure des classes** : nom, parents, interfaces, modificateurs
- Les **descripteurs des champs** (types, modificateurs, mais pas les valeurs des instances)
- Les **descripteurs des méthodes**
- Le **runtime constant pool** : chaînes littérales, constantes numériques, références symboliques
- Les **champs statiques** (`static int counter`)

**Différence cruciale avec le heap** : la method area stocke **ce qui est commun à toutes les instances d'une classe**. Le heap stocke **chaque instance individuellement**.

```
Method Area / Metaspace                       Heap

┌──────────────────────────┐              ┌──────────────┐
│  Class Order              │              │  Order #1     │
│   ┌────────────────────┐ │              │   id = 42     │
│   │ champs (descripteurs)│              │   customer="Alice"│
│   │  - id : Long        │              └──────────────┘
│   │  - customer : String │              ┌──────────────┐
│   ├────────────────────┤ │              │  Order #2     │
│   │ méthodes (bytecode) │              │   id = 43     │
│   │  - findOrder()      │              │   customer="Bob" │
│   │  - getId()          │              └──────────────┘
│   ├────────────────────┤ │              ┌──────────────┐
│   │ statique             │              │  Order #3     │
│   │  - totalCount = 142  │              │   id = 44     │
│   └────────────────────┘ │              │   customer="Charlie"│
└──────────────────────────┘              └──────────────┘
```

Toutes les instances `Order #1`, `#2`, `#3` partagent **la même** description de classe (au même endroit en mémoire), et la même variable statique `totalCount`.

**Pourquoi cette zone existe** :

1. **Éviter la duplication massive**. Si chaque instance stockait son propre bytecode et descripteur de classe, créer 100 000 `Order` dupliquerait le bytecode 100 000 fois. Stocker ces infos **une seule fois** dans la method area est essentiel à la viabilité du modèle.

2. **Permettre l'introspection (réflexion)**. `Class.forName()`, `getMethod()`, `getField()` consultent ces métadonnées. Sans une zone centralisée, l'introspection serait impossible.

3. **Permettre le chargement dynamique de classes**. Quand un classloader charge une nouvelle classe (un JAR ajouté à chaud, un proxy généré par Spring), la JVM ajoute son entrée dans la method area.

**Exemple de code** :

```java
public class Counter {
    private static int totalCount = 0;   // ◄── METHOD AREA / METASPACE
                                          //     (une seule valeur pour TOUTES les instances)
    
    private int instanceCount = 0;       // ◄── HEAP (une valeur PAR instance)
    
    public static void incrementTotal() { // ◄── bytecode dans METHOD AREA
        totalCount++;
    }
    
    public void incrementInstance() {     // ◄── bytecode dans METHOD AREA aussi
        instanceCount++;
    }
}

// Création de plusieurs instances :
Counter c1 = new Counter();   // c1 sur le HEAP
Counter c2 = new Counter();   // c2 sur le HEAP (chacun a son instanceCount)
                              // mais totalCount est PARTAGÉ, dans le Metaspace
```

**Depuis JDK 8** : cette zone est implémentée comme **Metaspace en mémoire native** (en dehors du heap JVM), pour les raisons historiques détaillées au §2.

> 📌 **À noter** : malgré son nom, la "method area" ne stocke pas que les méthodes — elle stocke **toutes les métadonnées par classe**. Le nom est historique (la spec a 30 ans).

### 3.4 PC Register : où on en est dans le code

> **Source officielle** ([JVM Spec §2.5.1](https://docs.oracle.com/javase/specs/jvms/se21/html/jvms-2.html#jvms-2.5.1)) : *« Each Java Virtual Machine thread has its own pc (program counter) register. […] The value of the Java Virtual Machine's pc register indicates the address of the Java Virtual Machine instruction currently being executed. »*

**Ce qu'on y met** : un seul nombre — **l'adresse de la prochaine instruction bytecode à exécuter**.

**Pourquoi cette zone existe** :

C'est l'équivalent JVM du **registre PC** d'un CPU. Indispensable pour :

- Savoir où reprendre quand on retourne d'un appel de méthode
- Savoir où on en est quand la JVM nous interrompt pour faire du GC
- Permettre les **exceptions** (la stack trace montre les PC de chaque frame)

**Cas particulier** : si le thread exécute une méthode **native** (JNI), le PC register a une valeur **indéfinie** — c'est le CPU et son propre registre PC matériel qui prennent le relais. La JVM ne sait pas où le code natif en est.

**Visible dans le code ?** Pas directement. Mais c'est le PC register qu'on voit indirectement dans une stack trace :

```
java.lang.NullPointerException
    at com.example.Service.process(Service.java:42)  ◄── PC pointait à la ligne 42
    at com.example.Controller.handle(Controller.java:18)
    at ...
```

Le numéro de ligne provient du PC register sauvegardé dans chaque frame.

### 3.5 Native Method Stack : pour les appels de code natif (JNI / FFM)

> **Source officielle** ([JVM Spec §2.5.6](https://docs.oracle.com/javase/specs/jvms/se21/html/jvms-2.html#jvms-2.5.6)) : *« An implementation of the Java Virtual Machine may use conventional stacks, colloquially called "C stacks," to support native methods (methods written in a language other than the Java programming language). »*

**Ce qu'on y met** : les frames des appels **natifs** — méthodes écrites en C/C++/Rust appelées via JNI (Java Native Interface) ou FFM (Foreign Function & Memory API, JDK 22+).

**Pourquoi cette zone existe** : la JVM ne contrôle pas le code natif. Quand on appelle `Runtime.gc()` ou `FileInputStream.read()` (qui descend vers un appel `read()` POSIX), on quitte le monde Java pour entrer dans du code C. Ce code utilise sa **propre pile C**, gérée par le système d'exploitation.

**Conséquence pratique pour les virtual threads** : pendant qu'un VT est dans un appel JNI bloquant, **la JVM ne peut pas le démonter** (elle ne contrôle pas la pile C). C'est le fameux *pinning* JNI/FFM — toujours d'actualité en JDK 25.

---

## 4. La question centrale : pourquoi le heap, et pas la pile, pour les objets ?

Maintenant qu'on a vu chaque zone, posons la question directement : **pourquoi un `new Object()` va sur le heap, et pas sur la pile** ? La pile est plus rapide (juste un décalage de pointeur), pas de GC nécessaire. Pourquoi ne pas tout y mettre ?

La réponse est en **trois raisons fondamentales**.

### Raison 1 — La durée de vie ne correspond pas

Une frame de pile vit **exactement le temps de l'appel de méthode**. Quand la méthode retourne, sa frame disparaît. C'est parfait pour les variables locales temporaires.

Mais un objet, lui, peut **survivre bien au-delà** de la méthode qui l'a créé :

```java
public Order findOrder(Long id) {
    Order order = new Order(id);
    return order;  // ◄── L'objet survit à la fin de findOrder() !
}

// Le caller :
Order o = findOrder(42L);    // o existe encore
saveToCache(o);              // utilisé plus tard
return o;                    // peut survivre encore plus longtemps
```

Si `new Order(id)` avait été alloué sur la pile de `findOrder()`, **la frame disparaîtrait à la sortie** — et la référence retournée pointerait vers de la mémoire libérée. Crash assuré.

### Raison 2 — Le partage entre threads est impossible sur la pile

Chaque thread a **sa propre pile** (par conception, pour éviter les coûts de synchronisation). Si un objet vivait sur la pile du thread A, le thread B ne pourrait pas y accéder.

Or les objets Java doivent souvent être partagés :

```java
// Thread A crée l'objet et le passe au thread B
SharedCache cache = new SharedCache();

executorService.submit(() -> {
    cache.put("key", "value");   // ◄── Thread B accède au même objet
});
```

Pour que les deux threads voient `cache`, il doit vivre dans une zone **accessible aux deux** : le heap, qui est partagé entre tous les threads d'une même JVM.

### Raison 3 — La gestion automatique requiert un endroit dédié

Le heap est conçu pour être géré par un **garbage collector** : il a une structure adaptée (régions, générations, marquage d'objets vivants) qui permet au GC d'identifier et de libérer les objets devenus inaccessibles.

La pile, elle, est **LIFO stricte** — elle ne supporte pas un modèle où certains éléments restent vivants alors que d'autres seraient à libérer au milieu. Sa libération est globale (à la sortie de méthode) et automatique.

> 📌 **Optimisation moderne — Escape Analysis** : HotSpot, depuis JDK 6u23, fait de l'**escape analysis** au moment de la compilation JIT. Si l'analyseur prouve qu'un objet ne **s'échappe pas** de la méthode (n'est jamais référencé en dehors), il peut être **alloué sur la pile** (technique appelée *scalar replacement*). C'est une optimisation invisible pour le développeur, qui ne change rien à la sémantique Java. La règle reste : conceptuellement, `new` va sur le heap. L'optimisation pile est un détail JIT.

---

## 5. Avant / Après : où va exactement chaque variable ?

Prenons un exemple concret, ligne par ligne, et regardons où chaque chose vit.

```java
public class Counter {
    private static int totalCount = 0;       // 1
    private int instanceCount = 0;           // 2
    private String name;                      // 3
    
    public void increment(int by) {           // 4
        int doubled = by * 2;                 // 5
        Counter cloned = new Counter();       // 6
        cloned.name = "copy of " + name;     // 7
        instanceCount += doubled;             // 8
    }
}

// Quelque part dans le code :
Counter c = new Counter();                    // 9
c.increment(5);                                // 10
```

Pendant l'exécution de `c.increment(5)` (ligne 10), à l'intérieur de la méthode après la ligne 7, voici la **carte mémoire** :

```
┌──────────────────────────────────────────────────────────────────────┐
│  METASPACE (mémoire native, métadonnées de classes)                   │
│                                                                        │
│  Class Counter                                                         │
│    ├─ champs déclarés (descripteurs)                                  │
│    │   • static int totalCount                                        │
│    │   • int instanceCount                                            │
│    │   • String name                                                  │
│    ├─ méthodes (bytecode)                                             │
│    │   • increment(int)                                                │
│    │   • <init>() (constructeur)                                       │
│    └─ statique : totalCount = 0    ◄── ligne 1 : VIT ICI              │
└──────────────────────────────────────────────────────────────────────┘

┌──────────────────────────────────────────────────────────────────────┐
│  HEAP (partagé entre threads, géré par GC)                            │
│                                                                        │
│  Objet Counter "c" (créé ligne 9)                                     │
│    • instanceCount = 10  (mis à jour par increment, ligne 8)          │
│    • name = null                                                       │
│                                                                        │
│  Objet Counter "cloned" (créé ligne 6)                                │
│    • instanceCount = 0                                                 │
│    • name = "copy of null"  (créé ligne 7, sur le heap)               │
│                                                                        │
│  String "copy of null"  ◄── créée par concaténation ligne 7           │
└──────────────────────────────────────────────────────────────────────┘

┌──────────────────────────────────────────────────────────────────────┐
│  JVM STACK du thread qui exécute increment() (privée à ce thread)     │
│                                                                        │
│  ┌─────────────────────────────────────────────┐  ◄── sommet           │
│  │  Frame de increment()                        │                      │
│  │  ───────────────────────                     │                      │
│  │  this  ──► référence vers "c" (objet heap)   │                      │
│  │  by = 5                                       │                      │
│  │  doubled = 10              (ligne 5)         │                      │
│  │  cloned ──► référence vers "cloned" (heap)   │                      │
│  └─────────────────────────────────────────────┘                      │
│  ┌─────────────────────────────────────────────┐                      │
│  │  Frame du caller (par ex. main)              │                      │
│  │  c  ──► référence vers l'objet Counter "c"   │                      │
│  └─────────────────────────────────────────────┘                      │
└──────────────────────────────────────────────────────────────────────┘

┌──────────────────────────────────────────────────────────────────────┐
│  PC REGISTER du thread : adresse de la prochaine instruction bytecode │
│  → pointe vers l'instruction ligne 8 (à exécuter ensuite)              │
└──────────────────────────────────────────────────────────────────────┘
```

**Décomposition ligne par ligne** :

| Ligne | Élément | Où il vit | Pourquoi |
|---|---|---|---|
| 1 | `static int totalCount` | **Metaspace** | C'est de la métadonnée de classe, partagée par toutes les instances |
| 2 | `int instanceCount` (déclaration) | **Metaspace** (descripteur) | La structure du champ est dans la classe |
| 2 | `instanceCount` (valeur pour chaque instance) | **Heap** | Une valeur par instance, vit avec l'objet |
| 4 | bytecode de `increment` | **Metaspace** | Le code de la méthode est partagé |
| 5 | `int doubled` | **Pile** (frame increment) | Variable locale primitive, dure le temps de la méthode |
| 6 | référence `cloned` | **Pile** (frame increment) | C'est la référence qui est sur la pile |
| 6 | objet `Counter` créé par `new Counter()` | **Heap** | Tout objet créé par `new` |
| 7 | `String "copy of null"` | **Heap** | Concaténation crée un nouvel objet String |
| 9 | référence `c` | **Pile** (frame du caller) | Référence locale au caller |
| 9 | objet `Counter` "c" | **Heap** | Créé par `new`, doit survivre au caller |

Cette répartition n'est **pas arbitraire** — chaque élément est à l'endroit qui correspond à sa **durée de vie** et à son **mode de partage**.

---

## 6. Tableau récapitulatif

| Zone | Que stocke-t-elle ? | Partagée entre threads ? | Gérée par GC ? | Erreur si pleine |
|---|---|---|---|---|
| **Heap** | Objets, tableaux | ✅ Oui | ✅ Oui | `OutOfMemoryError: Java heap space` |
| **Method Area / Metaspace** (JDK 8+) | Métadonnées de classes, bytecode, champs statiques, runtime constant pool | ✅ Oui | Partiellement (à la libération de classloader) | `OutOfMemoryError: Metaspace` |
| **JVM Stack** | Frames de méthode : variables locales, pile d'opérandes, références au constant pool | ❌ Non (privée par thread) | ❌ Non (libération automatique à la sortie de méthode) | `StackOverflowError` (ou `OOM` si extension impossible) |
| **PC Register** | Adresse de l'instruction courante du bytecode | ❌ Non (privé par thread) | ❌ Non | n/a (très petit, ne déborde pas) |
| **Native Method Stack** | Frames des appels JNI/FFM (en code natif) | ❌ Non (privée par thread) | ❌ Non (géré par OS) | `StackOverflowError` natif |

**Règle de répartition simple** :

> - **Objets et tableaux** → **Heap**, parce qu'ils doivent **survivre à la méthode** qui les crée et **être partageables** entre threads.
> - **Variables locales primitives (`int`, `long`, `double`, etc.)** → **Pile**, parce qu'elles ne vivent que **le temps de la méthode**, sans partage.
> - **Références à des objets** → **Pile**, mais l'objet pointé est sur le **heap**.
> - **Tout ce qui est `static` et tout ce qui décrit la classe** → **Method Area / Metaspace**, parce que c'est **partagé entre toutes les instances** et entre tous les threads.

---

## 7. Lien avec les virtual threads

Quand on dit dans l'article sur les virtual threads que *« la pile du virtual thread est stockée sur le heap »*, ça prend maintenant tout son sens.

Un **thread plateforme** classique a sa propre **pile native** allouée par l'OS (~1 Mo) — c'est la couche 3 dans l'anatomie qu'on a détaillée. Cette pile native est **distincte du heap JVM**.

Un **virtual thread**, lui, n'a **pas** de pile native dédiée. Quand il est démonté (en attente d'une I/O), son état d'exécution doit pourtant être conservé quelque part. La JVM le stocke **dans le heap**, sous forme d'objets Java appelés **stack chunks** (introduits par [JEP 444](https://openjdk.org/jeps/444)).

**Pourquoi le heap, et pas ailleurs ?** Exactement pour les **trois raisons** vues au §4 :

1. **Survie au-delà du carrier** : le VT démonté doit survivre tant qu'il attend, même si tous les carriers passent à d'autres VT. Pile (du carrier) → exclu. Heap → adapté.

2. **Partage / accessibilité** : quand l'I/O arrive, n'importe quel carrier libre peut remonter le VT. Donc son état doit être accessible depuis n'importe quel thread plateforme. Heap → partagé, c'est exactement ce qu'il faut.

3. **Gestion automatique** : si un VT est abandonné (référence perdue, exception non rattrapée), ses stack chunks deviennent inaccessibles et le GC les récupère naturellement. Pas besoin d'allocateur dédié.

C'est précisément ce que dit la spec :

> **JEP 444** : *« The stacks of virtual threads are stored in Java's garbage-collected heap as stack chunk objects. The stacks grow and shrink as the application runs, both to be memory-efficient and to accommodate stacks of depth up to the JVM's configured platform thread stack size. »*

Autrement dit : la JVM réutilise la **machinerie du heap qui existe depuis 1996** pour stocker l'état des virtual threads. Pas besoin de nouvelle zone mémoire — il suffit d'allouer ces structures comme n'importe quel objet Java.

---

## 8. Ce qu'il faut retenir

1. **La JVM divise sa mémoire en 5 zones**, définies par la spécification officielle : **heap** (objets), **method area / Metaspace** (métadonnées de classes), **JVM stack** (frames de méthode), **PC register** (instruction courante), **native method stack** (JNI). Ce découpage n'est pas un détail d'implémentation : il découle des **différences de durée de vie et de partage** entre les choses qu'on stocke.

2. **Le heap stocke les objets parce qu'ils doivent survivre à la méthode qui les crée, être partageables entre threads, et être gérés automatiquement**. La pile ne peut faire aucune de ces trois choses : sa durée de vie est liée à un appel de méthode, elle est privée à un thread, et sa libération est LIFO.

3. **L'évolution majeure depuis JDK 1.0, c'est JEP 122 (JDK 8) qui a supprimé PermGen** au profit du **Metaspace** en mémoire native. Raison : PermGen avait une taille fixe difficile à dimensionner, causait des `OutOfMemoryError: PermGen space` fréquents, et compliquait le code des garbage collectors. Depuis JDK 8, la structure mémoire fondamentale est stable ; les évolutions ultérieures (Elastic Metaspace JEP 387, ZGC, Generational ZGC JEP 439) concernent les **GC** et la **gestion** des zones, pas leur structure.

4. **Une variable comme `Counter c = new Counter()` met deux choses à deux endroits différents** : la **référence** `c` est sur la pile (du thread courant, frame de la méthode), et l'**objet** pointé est sur le heap. Si tu déclares `static int totalCount`, la valeur statique est dans le **Metaspace**, partagée pour tous.

5. **Les virtual threads (JDK 21+) stockent leur état sur le heap** précisément pour les raisons qui fondent l'existence du heap : durée de vie indépendante d'un thread plateforme, partageable entre carriers, géré automatiquement par le GC. C'est la réutilisation cohérente d'une zone qui existe depuis 30 ans.

---

## 9. Sources officielles

**Spécifications**
- [The Java Virtual Machine Specification, Chapter 2 — The Structure of the Java Virtual Machine](https://docs.oracle.com/javase/specs/jvms/se21/html/jvms-2.html) — la spec qui définit les 5 zones runtime
- [JVM Specification §2.5 — Run-Time Data Areas](https://docs.oracle.com/javase/specs/jvms/se21/html/jvms-2.html#jvms-2.5) — détail de chaque zone

**JEPs sur la mémoire**
- [JEP 122: Remove the Permanent Generation](https://openjdk.org/jeps/122) — JDK 8, suppression de PermGen
- [JEP 387: Elastic Metaspace](https://openjdk.org/jeps/387) — JDK 16, Metaspace plus élastique
- [JEP 248: Make G1 the Default Garbage Collector](https://openjdk.org/jeps/248) — JDK 9, G1 par défaut
- [JEP 318: Epsilon: A No-Op Garbage Collector](https://openjdk.org/jeps/318) — JDK 11
- [JEP 333: ZGC: A Scalable Low-Latency Garbage Collector (Experimental)](https://openjdk.org/jeps/333) — JDK 11
- [JEP 377: ZGC: Concurrent Thread-Stack Processing](https://openjdk.org/jeps/377) — JDK 15, ZGC production
- [JEP 379: Shenandoah: A Low-Pause-Time Garbage Collector (Production)](https://openjdk.org/jeps/379) — JDK 15
- [JEP 439: Generational ZGC](https://openjdk.org/jeps/439) — JDK 21
- [JEP 474: ZGC: Generational Mode by Default](https://openjdk.org/jeps/474) — JDK 24

**Lien avec les virtual threads**
- [JEP 444: Virtual Threads](https://openjdk.org/jeps/444) — JDK 21, stack chunks sur le heap

**Documentation OpenJDK**
- [HotSpot Runtime Overview](https://openjdk.org/groups/hotspot/docs/RuntimeOverview.html) — structure interne de HotSpot
- [Where Has the Java PermGen Gone? (InfoQ)](https://www.infoq.com/articles/Java-PERMGEN-Removed/) — récit officiel de la migration PermGen → Metaspace
