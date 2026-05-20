# Comprendre les Virtual Threads en partant de zéro

> Un seul exemple — un endpoint Spring Boot qui traite les requêtes des utilisateurs — qu'on fait évoluer étape par étape. À chaque étape : le problème, puis la solution. On part d'un **serveur mono-thread** (une seule requête à la fois), on passe par les **threads classiques**, et on arrive aux **virtual threads**. On finit par leurs **limites**.

---

## Table des matières

- [Le décor : notre application et notre endpoint](#le-décor--notre-application-et-notre-endpoint)
- [Avant tout : ce qu'est vraiment un thread (et qui exécute le code)](#avant-tout--ce-quest-vraiment-un-thread-et-qui-exécute-le-code)
- [En bref : ce que permettent les virtual threads, et pourquoi pas les threads classiques](#en-bref--ce-que-permettent-les-virtual-threads-et-pourquoi-pas-les-threads-classiques)
- [Étape 0 — Un serveur mono-thread](#étape-0--un-serveur-mono-thread--une-seule-requête-traitée-à-la-fois)
- [Étape 1 — Les threads classiques (un thread par requête)](#étape-1--les-threads-classiques-un-thread-par-requête)
- [Étape 2 — Le pool de threads](#étape-2--le-pool-de-threads)
- [Le vrai problème de fond](#le-vrai-problème-de-fond)
- [Étape intermédiaire — Les tentatives asynchrones](#étape-intermédiaire--les-tentatives-asynchrones)
- [Étape 3 — Les virtual threads](#étape-3--les-virtual-threads)
- [Étape 4 — Les limites des virtual threads](#étape-4--les-limites-des-virtual-threads)
- [Étape 5 — Quand utiliser virtual threads ou threads classiques](#étape-5--quand-utiliser-virtual-threads-ou-threads-classiques)
- [Diagnostiquer une application avec virtual threads](#diagnostiquer-une-application-avec-virtual-threads)
- [Synthèse : ce qu'est vraiment un virtual thread (et les confusions à éviter)](#synthèse--ce-quest-vraiment-un-virtual-thread-et-les-confusions-à-éviter)
- [Récapitulatif : l'évolution en un tableau](#récapitulatif--lévolution-en-un-tableau)
- [Ce qu'il faut retenir](#ce-quil-faut-retenir)
- [Annexe — Le pool Tomcat et le lien threads / cœurs CPU](#annexe--le-pool-tomcat-et-le-lien-threads--cœurs-cpu)
- [Annexe — File descriptors et types d'I/O](#annexe--file-descriptors-et-types-dio--pourquoi-sockets-et-disque-ne-se-comportent-pas-pareil)
- [Annexe — Anatomie précise : où vit chaque structure et comment elles se lient](#annexe--anatomie-précise--où-vit-chaque-structure-et-comment-elles-se-lient)

---

## Le décor : notre application et notre endpoint

On a une application Spring Boot. Elle expose un endpoint que les utilisateurs appellent : récupérer les détails d'une commande.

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

1. Interroger la base de données pour la commande — **100 ms**.
2. Interroger la base pour le client — **80 ms**.
3. Appeler une API externe de suivi de livraison — **150 ms**.

**Total : ~330 ms par requête.**

Mais voici le point crucial à garder en tête pendant tout l'article :

> Sur ces 330 ms, le serveur ne **calcule** presque rien. Il passe son temps à **attendre** : attendre que la base réponde, attendre que l'API réponde. Le travail CPU réel (assembler les objets, sérialiser le JSON) représente peut-être **5 ms**. Les **325 ms restants, c'est de l'attente pure**.

C'est cette asymétrie — beaucoup d'attente, peu de calcul — qui est au cœur de toute l'histoire des virtual threads. Gardez-la en tête.

> **L'analogie du restaurant.** On va suivre tout l'article avec une image : un restaurant. Les **clients à table** sont les requêtes des utilisateurs. Les **serveurs** (le personnel) sont les threads. Quand un serveur prend une commande et l'apporte en cuisine, **la cuisine met du temps à préparer le plat** — c'est l'attente I/O (la base de données, l'API externe). La question centrale sera : *que fait le serveur pendant que la cuisine prépare le plat ?*

---

## Avant tout : ce qu'est vraiment un thread (et qui exécute le code)

Avant de plonger dans la mécanique, posons un fait souvent passé sous silence : **pris isolément, un thread n'exécute pas de code de sa propre initiative**. C'est le **processeur (CPU)** qui est l'unique **moteur actif** : il lit et exécute les instructions une par une depuis la mémoire. Le thread, lui, est ce qui **dicte au CPU quoi faire et où on en est** — il fournit le contexte sans être le moteur.

Un thread est en fait une **structure de données passive** — un *contexte d'exécution* qui contient toutes les informations dont le CPU a besoin pour savoir **quoi faire et où on en est** :

- Un **Program Counter (PC)** : l'adresse de la prochaine instruction à exécuter
- Un **Stack Pointer (SP)** : où est la pile en mémoire
- Les **valeurs des registres** sauvegardées (les variables de calcul en cours)
- Une **pile d'appels** (les frames des méthodes appelées, leurs variables locales)
- De la métadonnée (ID, état, priorité…)

> **Source officielle (JEP 491)** : *« To do useful work, a thread must be scheduled, that is, assigned for execution on a processor core. »* — Le thread doit être *assigné* à un CPU pour qu'un travail s'effectue. C'est bien le CPU qui fait le travail ; le thread est ce qu'on assigne.

### Le modèle à trois acteurs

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
│  Le scheduler                                                  │
│   Décide à chaque instant quel thread tourne sur quel CPU.     │
│   Pour les threads plateforme : le scheduler du noyau.         │
│   Pour les virtual threads : le scheduler de la JVM.           │
└───────────────────────────────────────────────────────────────┘
```

### Analogie : le chef et le livre de recettes

Pour fixer l'idée, une analogie qui correspond exactement au modèle :

> Le **CPU** est un **chef** dans la cuisine. C'est lui qui fait physiquement la cuisine — couper, mélanger, cuire.
> Un **thread** est un **livre de recettes ouvert**, avec un marque-page indiquant à quelle étape on en est, et une table de travail dédiée avec les ustensiles déjà sortis.
> Le **scheduler** est le **chef de cuisine** qui dit *« maintenant tu utilises ce livre-là »*.

Quand on dit *« le thread T1 exécute la méthode `foo()` »*, ce qui se passe physiquement c'est : le scheduler a dit au CPU *« utilise le contexte de T1 »*, le CPU a chargé le PC et les registres de T1, et il exécute les instructions à partir de là. **Le thread T1 ne fait rien d'actif** — il est juste là, en mémoire, en train de se faire consulter.

Quand le scheduler dit *« stop, change de thread »* :

1. Le CPU **sauvegarde** ses registres dans le contexte de T1 (on note où on en était dans le livre de recettes)
2. Le CPU **charge** les registres depuis le contexte de T2 (on ouvre l'autre livre au bon marque-page)
3. Le CPU continue à exécuter — mais maintenant avec le contexte de T2

C'est un **context switch**. Le thread est juste là pour **stocker l'état** entre les moments où le CPU le consulte.

### Deux types de threads, deux niveaux de contexte

Avec ce modèle clarifié, la distinction entre thread plateforme et virtual thread devient simple — c'est juste **deux niveaux d'abstraction** du même concept.

#### Thread plateforme (classique, depuis 1996)

```
┌────────────────────────────────────────┐
│  Thread plateforme T                    │
│   structure connue du NOYAU LINUX       │
│   (task_struct dans le noyau)           │
│                                         │
│   • PC, SP, registres sauvegardés       │
│   • Pile native (~1 Mo)                 │
│   • État (RUNNABLE, BLOCKED…)           │
└────────────────────────────────────────┘
              ▲
              │ le scheduler du NOYAU
              │ peut l'assigner DIRECTEMENT à un CPU
              ▼
        ┌────────────────┐
        │      CPU       │
        └────────────────┘
```

Le contexte d'un thread plateforme est **connu du noyau** et **directement assignable** à un CPU par le scheduler du noyau. C'est le modèle classique depuis Java 1.0.

#### Virtual thread (Java 21+)

```
┌─────────────────────────────────────────┐
│  Virtual Thread VT-A                     │
│   structure connue UNIQUEMENT de la     │
│   JVM (objet Java sur le heap)          │
│                                         │
│   • Continuation (PC, SP virtuels)      │
│   • Pile sauvée sur le heap             │
│     en tant que "stack chunks" (JEP 444)│
│   • État, ID…                           │
└─────────────────────────────────────────┘
              ▲
              │ scheduler de la JVM (ForkJoinPool)
              │ → "monte" le VT sur un carrier
              ▼
┌─────────────────────────────────────────┐
│  Carrier (= un thread plateforme        │
│   réservé à la JVM pour porter des VTs) │
│   • Sa pile native est utilisée par     │
│     les frames du VT pendant l'exécution│
└─────────────────────────────────────────┘
              ▲
              │ le scheduler du NOYAU
              │ assigne le carrier à un CPU
              ▼
        ┌────────────────┐
        │      CPU       │
        └────────────────┘
```

Le contexte d'un virtual thread est **inconnu du noyau** — c'est un objet Java sur le heap. Pour qu'il puisse être exécuté, la JVM doit le **monter** sur un **carrier** (un thread plateforme que le noyau connaît). Le carrier devient l'interface entre le VT (vu par la JVM) et le CPU (vu par le noyau).

### Le mount/unmount, mécaniquement

> **Source officielle (JEP 444)** : *« The stacks of virtual threads are stored in Java's garbage-collected heap as stack chunk objects. […] The stacks grow and shrink as the application runs, both to be memory-efficient and to accommodate stacks of depth up to the JVM's configured platform thread stack size. »*

> 📌 **Vue simplifiée** : ce qui suit est un **modèle pédagogique de ce qui se passe**, fondé sur l'implémentation HotSpot (JDK 21+). La spécification garantit que **le virtual thread peut être démonté et repris**, et que sa pile est représentée sur le heap via des stack chunks. Les détails précis de "comment exactement" les frames se déplacent (copie complète, partage de mémoire, optimisations) sont des détails d'implémentation qui peuvent évoluer. Garder à l'esprit l'**idée centrale** : la JVM sait conserver l'état du VT et libérer le carrier — pas une représentation pixel-perfect de chaque opération mémoire.

```
MOUNT (= démarrer ou reprendre l'exécution d'un VT)
──────────────────────────────────────────────────
  Avant : VT-A est sur le heap, ses frames représentées en stack chunks

  La JVM choisit un carrier libre et :
    1. ASSOCIE le VT au carrier (côté Java : VT.carrierThread = carrier ;
       côté HotSpot : le JavaThread sait qu'il porte ce VT)
    2. PRÉPARE l'état d'exécution sur la pile native du carrier
       à partir de la Continuation du VT
    3. Le CPU exécute, en utilisant le carrier comme "véhicule"
       (le noyau scheduler-e le carrier comme n'importe quel thread plateforme)


UNMOUNT (= suspendre l'exécution d'un VT, typiquement sur une I/O)
─────────────────────────────────────────────────────────────────
  Au moment où le VT veut attendre (ou céder la main) :
    1. La JVM SAUVEGARDE l'état d'exécution courant dans la Continuation
       du VT (stockée sur le heap)
    2. Le lien VT.carrierThread est annulé
    3. Le carrier redevient disponible — la JVM peut y monter un autre VT
       (ce VT-B verra une pile native fraîche pour son propre travail)
```

C'est ce **détachement** que le thread plateforme seul ne sait pas faire : le noyau ne peut pas, en pleine exécution d'un thread bloquant, extraire sa pile et la stocker quelque part pour réutiliser le thread plateforme. C'est cette capacité, ajoutée par la JVM avec les virtual threads, qui change tout.

### Ton modèle mental, formalisé

Si tu visualisais cela comme *« un thread classique contient tout ce qu'il faut au CPU pour exécuter, et le virtual thread est une partie de ces infos qui peut être restaurée »*, c'est exactement ça — avec un complément précis :

- Un **thread plateforme** contient l'état d'exécution complet (PC, SP, registres, pile)
- Un **virtual thread** est une autre structure qui contient **le même type d'état** (PC, SP, registres, pile), mais **stockée par la JVM** sur le heap
- **Mount** = la JVM charge l'état du VT dans le carrier (les valeurs sont copiées : registres → CPU, frames → pile native du carrier)
- À ce moment, **le CPU utilise effectivement le carrier + l'état du VT** pour exécuter
- **Unmount** = la JVM extrait l'état du carrier et le replace dans le VT (registres → champs du VT, pile native → stack chunks heap)

Le slogan correct :

> **Le CPU est l'unique acteur qui exécute du code.** Un **thread plateforme** est un contexte connu du noyau, directement assignable à un CPU. Un **virtual thread** est un autre contexte connu uniquement de la JVM — pour être exécuté, il doit être *monté* sur un carrier (lui-même un thread plateforme). La grande nouveauté des VTs : la JVM sait **détacher** un VT d'un carrier en cours d'attente, pour laisser le carrier servir d'autres VTs. Le noyau ne sait pas faire l'équivalent sur un thread plateforme.

Cette fondation posée, on peut maintenant dérouler tout l'article. Dans la suite, on écrira parfois *« le thread exécute »* ou *« le carrier exécute »* par commodité — c'est un raccourci, à comprendre comme *« le CPU exécute, en utilisant le contexte de ce thread »*.

> 📌 **Pour aller plus loin** : si tu veux voir **où vivent exactement** ces structures (`java.lang.Thread`, `JavaThread` C++, `OSThread`, `task_struct` kernel), avec les noms de champs réels (`eetop`, `_threadObj`, `carrierThread`…) extraits du code source OpenJDK 21, va voir l'[Annexe — Anatomie précise](#annexe--anatomie-précise--où-vit-chaque-structure-et-comment-elles-se-lient) en fin de document. Tu peux la lire maintenant si tu aimes les détails, ou plus tard après avoir terminé le parcours pédagogique.

---

## En bref : ce que permettent les virtual threads, et pourquoi pas les threads classiques

Avant de dérouler l'histoire étape par étape, posons en deux minutes **l'idée centrale**. Tout le reste de l'article ne fera que la détailler et la justifier — mais si vous retenez seulement cette section, vous avez déjà l'essentiel.

### Ce qu'on aimerait faire

Le modèle idéal serait simple : **un thread par requête**, qui traite la requête de bout en bout, avec du code lisible et séquentiel. Et quand ce thread se met à attendre une I/O (la base de données, une API externe), on aimerait que **le thread système qui le faisait tourner** puisse aller **servir une autre requête** pendant ce temps — pour ne pas immobiliser cette ressource pendant l'attente.

C'est exactement ce que permettent les **virtual threads** : on écrit toujours « un thread par requête » avec du code bloquant simple, mais quand l'un d'eux attend, **le thread système qui le portait se détache** de cette tâche et part en porter d'autres. On peut ainsi avoir des centaines de milliers de tâches en cours — un virtual thread par requête — sur quelques threads système seulement.

### Pourquoi un thread classique ne peut PAS faire ça tout seul

La question naturelle : pourquoi un vrai thread système ne fait-il pas déjà ça ? Quand il attend la base de données, pourquoi ne va-t-il pas traiter une autre requête en attendant, pour revenir ensuite ?

La réponse tient à **ce qu'est réellement un thread**. Quand un thread classique exécute votre code, il est « positionné » à un endroit très précis : il est *dans* la méthode `findOrder()`, elle-même appelée *depuis* `getOrder()`, elle-même appelée *depuis* le code de Tomcat. Toute cette position — la **pile d'appels**, les variables locales, l'endroit exact où on en est dans l'exécution — **EST** le thread. Le thread système et son état d'exécution ne font **qu'un seul bloc**.

Quand ce thread appelle `socket.read()` pour lire la réponse de la base, et qu'aucune donnée n'est encore disponible, voici ce qui se passe concrètement :

```
Le thread est ici, GELÉ en pleine descente dans la pile d'appels :

   code de Tomcat
     └─ getOrder()
          └─ findOrder()
               └─ socket.read()   ◄── GELÉ ICI, en attente des données de la DB
```

Le système d'exploitation met le thread **en sommeil** et ne le réveillera que lorsque les données arriveront. Et voici le point clé :

> Pour traiter une autre requête, le thread devrait **quitter cette position** : sortir de `socket.read()`, puis de `findOrder()`, puis de `getOrder()`, pour revenir au code de Tomcat et y prendre une nouvelle requête. Mais il **ne peut pas** sortir de `socket.read()` — cette méthode n'a pas fini, elle attend justement les données. Et il n'a **aucun autre endroit où aller** : la seule suite possible de son exécution, c'est « la suite de `socket.read()`, quand les données seront là ».

Le thread est donc **coincé**. Pas parce qu'il est mal conçu, mais parce que **son état d'exécution est soudé au thread système lui-même**. Le thread système, sa pile d'appels, sa position dans le code : c'est un **bloc indivisible géré par le noyau**. Ni le langage, ni vous, ni la JVM seule ne peut « mettre cet état de côté » pour réutiliser le thread système ailleurs pendant l'attente. C'est ça, la raison profonde de l'impossibilité.

> **Au restaurant.** Imaginez un serveur qui n'a **pas le droit de poser sa commande en cours**. Une fois qu'il a commencé à s'occuper de la table 5, il doit **rester mentalement "dans" la table 5** jusqu'au bout — il ne peut pas mettre cette tâche en pause pour s'occuper de la table 6 puis revenir. Tant que le plat de la table 5 n'est pas sorti, il est figé sur cette tâche. Ce n'est pas de la mauvaise volonté : il n'a tout simplement aucun moyen de « sauvegarder » où il en est pour reprendre plus tard.

### Ce que changent les virtual threads

Les virtual threads brisent exactement cette soudure. Ils **séparent deux choses** qu'on croyait inséparables :

- **L'état d'exécution d'une requête** (où on en est dans le code, la pile d'appels, les variables locales) → c'est le **virtual thread**, un objet sur le heap que la JVM sait **détacher** d'un thread système et **rattacher** plus tard à un autre.
- **Le thread plateforme** (un thread système classique, connu du noyau) qui sert d'interface avec le CPU → c'est le **carrier thread**. La JVM en garde un petit nombre (≈ le nombre de cœurs) et y monte successivement plein de virtual threads.

Quand un virtual thread atteint un `socket.read()` qui va attendre, la JVM **intercepte** l'appel. Au lieu de laisser le thread plateforme se mettre en sommeil (BLOCKED par le noyau), elle **démonte** le virtual thread : son état d'exécution est conservé par la JVM (notamment représenté en *stack chunks* sur le heap — JEP 444), et le **carrier devient libre** pour partir servir un autre virtual thread. Quand les données arrivent, la JVM **remonte** le premier virtual thread sur un carrier disponible (peut-être le même, peut-être un autre), et l'exécution **reprend exactement là où elle s'était arrêtée**.

C'est précisément le « aller traiter une autre requête pendant l'attente » qu'on voulait — rendu possible parce que **la JVM, elle, sait détacher l'état d'exécution d'un virtual thread du thread plateforme qui le portait**, là où le système d'exploitation seul ne le pouvait pas pour un thread classique.

> **Au restaurant.** Cette fois, le serveur a **le droit de poser sa commande en cours** : il note où il en est sur un ticket, pose le ticket de côté, et va s'occuper d'une autre table. Quand le plat de la première table est prêt, il (ou un collègue) **reprend le ticket** et continue exactement où il s'était arrêté. Le « droit de poser le ticket » — c'est ça que la JVM apporte avec les virtual threads.

> Le reste de l'article construit cette idée **pas à pas** : pourquoi le modèle « un thread par requête » est si tentant, où exactement les threads classiques butent, pourquoi les solutions intermédiaires (asynchrone) déçoivent, et comment précisément les virtual threads lèvent le blocage — avant d'en exposer les limites.

---

## Étape 0 — Un serveur mono-thread : une seule requête traitée à la fois

### Comment ça marche

Imaginons le serveur le plus simple possible : **un seul fil d'exécution**. Il prend une requête, la traite **entièrement** du début à la fin, puis passe à la suivante.

> 📌 **Note** : techniquement, un programme Java tourne toujours dans au moins un thread (au minimum le thread `main`). Ici, "mono-thread" signifie **sans concurrence côté serveur** : une seule requête est traitée à la fois, les suivantes attendent.

```
Le serveur, en pseudo-code :

  boucle infinie :
      requête = attendre_prochaine_requête()
      résultat = traiter(requête)        // les 330 ms, du début à la fin
      renvoyer(résultat)
      // seulement MAINTENANT on peut prendre la requête suivante
```

### Le déroulé avec 3 requêtes simultanées

Trois utilisateurs appellent l'endpoint exactement au même moment.

```
Temps →    0ms          330ms         660ms         990ms
           │             │             │             │
Requête A  ███████████████             │             │
Requête B  ··············███████████████             │
Requête C  ··············...···········███████████████

  █ = en cours de traitement par le serveur
  · = en attente dans la file (le serveur est occupé ailleurs)

  • Requête A : traitée de 0 à 330 ms.
  • Requête B : doit attendre que A finisse. Traitée de 330 à 660 ms.
  • Requête C : doit attendre A et B. Traitée de 660 à 990 ms.
```

### Le problème

Le serveur ne peut traiter **qu'une seule requête à la fois**. Pire : pendant les 325 ms où il attend la base de données pour la requête A, **il ne fait rien** — mais il ne peut quand même pas s'occuper de B.

Avec 3 requêtes, la dernière attend déjà presque une seconde. Avec **100 requêtes simultanées**, la centième attend **33 secondes** avant même que son traitement commence. Inutilisable.

> **Au restaurant.** Il y a **un seul serveur**. Il prend la commande de la table 1, va en cuisine, et **reste planté devant le passe-plat à attendre** que le plat de la table 1 soit prêt. Pendant ce temps, les tables 2, 3, 4… ne sont même pas accueillies. Quand enfin le plat de la table 1 est servi, il va voir la table 2. C'est absurde — mais c'est exactement ce que fait un serveur sans threads.

**Verdict de l'étape 0** : impensable pour une vraie application web. Il faut pouvoir traiter plusieurs requêtes **en même temps**.

---

## Étape 1 — Les threads classiques (un thread par requête)

### La solution

L'idée : au lieu d'un seul fil d'exécution, **on donne à chaque requête son propre thread**. Comme ça, plusieurs requêtes avancent en parallèle.

```
Le serveur, version multi-thread :

  boucle infinie :
      requête = attendre_prochaine_requête()
      nouveau_thread( () -> {
          résultat = traiter(requête)    // ce thread gère CETTE requête
          renvoyer(résultat)
      })
      // on retourne IMMÉDIATEMENT prendre la requête suivante
```

C'est exactement ce que fait un serveur comme Tomcat : à chaque requête HTTP entrante, il dédie un thread qui va exécuter votre méthode `getOrder(...)` du début à la fin.

### Le déroulé avec 3 requêtes simultanées

```
Temps →    0ms                          330ms
           │                             │
Thread 1   ███████████████████████████████   Requête A
Thread 2   ███████████████████████████████   Requête B
Thread 3   ███████████████████████████████   Requête C

  Les 3 threads s'exécutent EN PARALLÈLE.
  Chaque requête finit en 330 ms. Plus personne n'attend dans une file.
```

C'est énormément mieux. Pendant que le thread 1 attend la base de données pour la requête A, le thread 2 fait avancer la requête B, le thread 3 fait avancer C. Le système d'exploitation jongle entre les threads.

> **Au restaurant.** On **embauche plein de serveurs**, un par table. Le serveur de la table 1 part en cuisine et attend le plat de la table 1, mais ça n'a plus d'importance : le serveur de la table 2 s'occupe de la table 2 en parallèle, celui de la table 3 de la table 3, etc. Toutes les tables sont servies simultanément.

### Le nouveau problème : les threads coûtent cher

Ça marche... jusqu'à ce qu'on regarde le coût. **Chaque thread classique est une ressource lourde** :

- Le système d'exploitation lui réserve une **pile mémoire (stack) d'environ 1 Mo**.
- Il lui faut des structures dans le noyau.
- Le système doit l'ordonnancer, jongler entre tous les threads.

Faisons le calcul. Si 10 000 utilisateurs appellent l'endpoint en même temps :

```
10 000 requêtes simultanées
   = 10 000 threads
   = 10 000 × 1 Mo de stack
   = ~10 Go de RAM     ← juste pour les piles des threads !
```

La plupart des serveurs n'ont pas 10 Go à consacrer uniquement à des piles de threads. On atteint :

```
java.lang.OutOfMemoryError: unable to create native thread
```

Le serveur **plante**. On ne peut pas créer un thread par requête sans limite.

> **Au restaurant.** Embaucher un serveur par table, c'est bien — mais **chaque serveur a un salaire**. Vous ne pouvez pas embaucher 10 000 serveurs. Votre budget (la RAM) est limité. Au-delà d'un certain nombre, vous faites faillite (OOM).

---

## Étape 2 — Le pool de threads

### La solution

Puisqu'on ne peut pas créer de threads à l'infini, on en crée **un nombre fixe, réutilisable** : c'est le **pool de threads**.

Au lieu de créer un thread par requête puis de le jeter, on garde sous la main, disons, **200 threads**. Quand une requête arrive, on lui prête un thread libre du pool. Quand elle a fini, le thread **retourne dans le pool**, prêt pour la prochaine requête.

```
Le serveur, version pool de threads :

  pool = créer_pool(200 threads)

  boucle infinie :
      requête = attendre_prochaine_requête()
      pool.confier(requête)   // un des 200 threads s'en occupe ;
                              // s'ils sont tous pris, la requête attend son tour
```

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

Le pool fixe **borne le nombre de requêtes traitées simultanément**. Avec 200 threads, on traite 200 requêtes à la fois — pas une de plus. Les 800 autres font la queue.

Calculons le débit maximum. Chaque requête prend 330 ms et occupe un thread tout ce temps :

```
200 threads / 0,330 seconde par requête  ≈  600 requêtes par seconde maximum
```

Si le trafic dépasse 600 req/s, la file d'attente grandit sans cesse, les temps de réponse explosent, et les utilisateurs voient des timeouts.

On pourrait agrandir le pool ? À 1000 threads, on revient au problème mémoire de l'étape 1. À 2000, on sature la RAM et le système d'exploitation rame à force de jongler entre tous ces threads. **Le pool ne fait que déplacer le plafond, il ne le supprime pas.**

> **Au restaurant.** Vous fixez votre équipe à **200 serveurs** (vous ne pouvez pas en payer plus). S'il arrive 1000 clients, 800 font la queue dehors. Vous êtes coincé : embaucher plus de serveurs vous ruine, mais 200 ne suffisent pas au rush.

> **Où ce pool se configure-t-il, et pourquoi 200 et pas le nombre de cœurs du serveur ?** Ces questions méritent une réponse précise — voir l'[Annexe](#annexe--le-pool-tomcat-et-le-lien-threads--cœurs-cpu) en fin de document, qui clarifie où régler le pool dans Spring Boot et le lien (souvent mal compris) entre nombre de threads et nombre de cœurs CPU.

---

## Le vrai problème de fond

Avant de chercher une meilleure solution, il faut bien comprendre **pourquoi** on est coincé. Et là, il faut regarder de près **ce que fait un thread pendant qu'il traite une requête**.

```
Que fait le Thread 1 pendant les 330 ms de la requête A ?

Thread 1 │█│············ attente DB (100ms) ············│█│··· attente DB (80ms) ···│█│····· attente API (150ms) ·····│█│
          2ms                                            1ms                        1ms                              1ms

          ◄──────────────────────────────── 330 ms au total ────────────────────────────────►

  █  = le thread travaille vraiment (utilise le CPU)   →  total : ~5 ms
  ·  = le thread est BLOQUÉ, il attend une réponse     →  total : ~325 ms
```

Voilà l'absurdité. Pendant **325 ms sur 330**, le thread **ne fait rien**. Il est "bloqué" : il a lancé une requête à la base de données et il attend la réponse. Mais pendant qu'il attend :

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

Résultat : **le processeur de la machine est utilisé à 5 %**. La machine pourrait traiter beaucoup plus de requêtes — elle a du CPU disponible en pagaille. Mais on est bloqués, non pas par manque de puissance de calcul, mais par **le nombre de threads disponibles**. Et chaque thread est cher, donc on n'en a pas beaucoup.

> **Au restaurant.** Voilà la scène absurde : vos **200 serveurs sont tous plantés devant le passe-plat de la cuisine**, immobiles, à attendre que les plats sortent. Aucun ne prend de nouvelle commande. Pendant ce temps, **800 clients attendent à l'entrée**. Vous n'avez pas un problème de nombre de serveurs — vous avez un problème de **serveurs qui restent plantés à attendre au lieu d'aller travailler ailleurs**.

**C'est ÇA, le problème que les virtual threads résolvent.** Retenez bien la formulation : *un thread bloqué en attente d'I/O est une ressource chère qui ne fait rien.*

La question qui ouvre la solution : **et si, quand un thread se met à attendre, on pouvait récupérer la ressource coûteuse (le thread système) pour qu'elle serve quelqu'un d'autre ?**

---

## Étape intermédiaire — Les tentatives asynchrones

Avant les virtual threads, l'industrie a tenté de résoudre ce problème avec la **programmation asynchrone** (CompletableFuture, Spring WebFlux, Reactor…).

L'idée : au lieu d'**attendre** la réponse de la base (en bloquant le thread), on **enregistre une fonction à rappeler** quand la réponse arrivera, et on **rend immédiatement le thread**.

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

**Ça scale** : quelques threads suffisent à servir des milliers de requêtes, parce qu'aucun thread ne reste bloqué à attendre.

**Mais le prix est lourd** :

- Le code n'est plus **lu de haut en bas** comme une recette. Il devient une **cascade de callbacks** (`flatMap`, `map`, `zip`…).
- Le **débogage** est pénible : les stack traces ne montrent plus le chemin logique.
- Une seule opération bloquante oubliée (un `log` qui écrit sur disque, un appel JDBC classique) **casse tout** discrètement.
- **Tout** doit devenir réactif par contagion : la base de données, les librairies, vos propres méthodes.

On se retrouve devant un **dilemme** :

```
  Code BLOQUANT, simple, lisible       │  Code ASYNCHRONE, complexe
  ────────────────────────────         │  ──────────────────────────
  ✅ facile à lire et déboguer          │  ❌ difficile à lire et déboguer
  ❌ ne scale pas (1 thread/requête)    │  ✅ scale très bien
```

Pendant 20 ans, il a fallu **choisir un camp**. Les virtual threads suppriment ce dilemme **pour le cas le plus courant** : rendre du code I/O-bound classique (endpoints HTTP qui attendent la base/des API) scalable sans réécrire en réactif.

> 📌 **Le modèle réactif n'est pas mort pour autant.** WebFlux/Reactor reste pertinent là où ses propriétés sont vraiment utilisées : **streaming**, **backpressure**, **flux événementiels long-running** (SSE, WebSocket), **pipelines non-bloquants de bout en bout** où chaque étape transforme un flux de données. Quand la seule raison de passer à WebFlux était de mieux scaler des endpoints I/O-bound classiques, les virtual threads offrent souvent une alternative plus simple. Quand le réactif modélise réellement le métier (flux, backpressure), il garde sa valeur.

> **Au restaurant.** Pour éviter que les serveurs n'attendent en cuisine, on change l'organisation. Un serveur prend la commande, la **jette sur un bout de papier** au passe-plat, et **repart immédiatement** prendre une autre commande. Quand le plat est prêt, la cuisine **sonne une cloche**, et **n'importe quel serveur disponible** ramasse le plat pour l'apporter à la table. C'est ultra-efficace côté restaurant — aucun serveur n'attend jamais — **mais pour le personnel, suivre le fil de qui mange quoi devient un enfer mental** : c'est l'enfer des callbacks.

---

## Étape 3 — Les virtual threads

### L'idée clé

Reprenons la question qui ouvrait la solution : *quand un thread se met à attendre, peut-on récupérer la ressource coûteuse pour qu'elle serve quelqu'un d'autre ?*

Les virtual threads répondent **oui**, et voici comment. Il faut distinguer **deux choses** qu'on confondait jusqu'ici :

1. **Le virtual thread** : l'objet sur le heap qui représente "une requête en cours de traitement", avec sa logique et son état (sa pile en stack chunks, ses variables locales). Il est **très peu coûteux** — typiquement quelques Ko, jusqu'à quelques dizaines de Ko selon la profondeur de pile et les objets référencés. On peut en avoir **un très grand nombre** — des centaines de milliers, voire des millions sur des scénarios adaptés.

2. **Le carrier thread** : un **vrai thread plateforme** (avec sa pile native de ~1 Mo) — le contexte schedulable que le noyau peut assigner à un cœur CPU. La JVM en garde **un petit nombre**, **proche du nombre de processeurs disponibles** (configurable via `jdk.virtualThreadScheduler.parallelism`). En pratique, ce nombre peut être **influencé par le conteneur** (cgroups Docker/K8s, qui peuvent restreindre les "available processors" vus par la JVM), **les options JVM**, et **peut temporairement augmenter** en cas de compensation (voir Annexe sur les I/O fichiers) — sans dépasser `maxPoolSize` (par défaut 256).

Le mécanisme :

> Un virtual thread s'exécute en étant **"monté" sur un carrier thread** : la JVM associe l'état d'exécution du VT (sa pile, sa position dans le code) au carrier, et le CPU exécute via le carrier. **Dès que le VT se met à attendre une I/O** (la base, l'API…), la JVM **démonte** le VT : son état est conservé sur le heap (sous forme de stack chunks, JEP 444), et **le carrier devient libre**. Le carrier va alors **monter un autre virtual thread** et faire avancer une autre requête. Quand l'I/O est terminée, le virtual thread est **remonté** sur un carrier disponible (le même ou un autre) et reprend exactement là où il s'était arrêté.

> 📌 **Note de niveau** : on parle ici au niveau abstrait (Java/JVM). Le « comment exactement » — copie des frames vs réutilisation, manipulation des registres CPU, gestion de la pile native — relève des détails d'implémentation HotSpot et est exposé dans l'[Annexe — Anatomie précise](#annexe--anatomie-précise--où-vit-chaque-structure-et-comment-elles-se-lient) pour ceux qui veulent creuser.

Le carrier — la ressource chère — **n'est donc jamais bloqué à ne rien faire**. Dès qu'un virtual thread attend, le carrier va servir quelqu'un d'autre.

> **Au restaurant.** Voici le **serveur intelligent**. Il prend la commande de la table 1, l'apporte en cuisine, et — au lieu de rester planté devant le passe-plat — il **retourne immédiatement prendre la commande de la table 2**, puis de la table 3. Quand le plat de la table 1 est prêt, **n'importe quel serveur libre** le prend et l'apporte. Résultat : **10 serveurs intelligents** servent **500 tables** sans problème, parce qu'aucun serveur ne reste jamais planté à attendre. Le "serveur intelligent" = le carrier thread. Le "ticket de commande" qu'on pose en attendant = le virtual thread mis de côté.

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
    ▼  Nouvelle attente de 80ms → VT-A démonté → carrier libéré → sert d'autres requêtes
    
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

C'est le **code bloquant, simple, lisible** qu'on voulait écrire depuis le début. La seule chose à faire, c'est dire à Spring Boot d'utiliser des virtual threads pour traiter les requêtes :

```properties
# application.properties  (Spring Boot 3.2+)
spring.threads.virtual.enabled=true
```

Avec cette unique ligne :

- Chaque requête HTTP est traitée sur un **virtual thread** au lieu d'un thread classique du pool Tomcat.
- Quand le code appelle `database.findOrder(...)` et se met à attendre, le virtual thread est démonté, le carrier part servir une autre requête.
- On peut traiter **des dizaines de milliers de requêtes simultanées** sur une machine modeste.

> 📌 **Précision importante** : `spring.threads.virtual.enabled=true` configure Spring Boot pour utiliser des virtual threads **là où son auto-configuration le permet** — notamment le traitement des requêtes HTTP avec Tomcat embarqué, `@Async`, `@Scheduled`. Cela ne signifie **pas** que tous les threads internes de Tomcat deviennent virtuels : les **acceptors**, **pollers NIO** et certains threads d'infrastructure restent des threads plateforme. C'est suffisant pour le gain de scalabilité — ce qui compte, c'est que **les requêtes** soient traitées sur des virtual threads, pas chaque thread interne du serveur.

#### Ce qui change concrètement dans votre application

| Ce qui **change** ✅ | Ce qui **ne change PAS** ⚠️ |
|---|---|
| Votre méthode contrôleur reste bloquante et lisible, **mais** elle tourne sur un virtual thread | Une requête lente **reste lente** pour l'utilisateur (les VTs ne raccourcissent pas les temps de réponse individuels) |
| L'attente réseau/JDBC **immobilise beaucoup moins** les threads plateforme | Une base de données saturée **reste saturée** (le goulot se déplace, il ne disparaît pas) |
| Le débit (req/s) peut augmenter massivement sur du code I/O-bound | Un calcul CPU intensif **consomme toujours du CPU** (les VTs n'ajoutent pas de cœurs) |
| Le code reste séquentiel, donc débogable de haut en bas | **Timeouts, bulkheads, rate limiters** restent **indispensables** — voire plus encore qu'avant, car le pool n'agit plus comme garde-fou implicite |
| `@Async`, `@Scheduled` peuvent profiter des VTs | `ThreadLocal` peut devenir un problème mémoire (voir Limite 5) |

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

Tout au long de l'article on dit qu'un thread est "bloqué", mais ce mot recouvre **plusieurs situations très différentes** — et chacune se comporte différemment avec les virtual threads. C'est utile à clarifier avant d'aborder les limites :

| Situation | Avec thread plateforme classique | Avec virtual thread |
|---|---|---|
| Attente d'une **I/O réseau** (socket, JDBC, API) | Thread immobilisé pendant toute l'attente | **VT démonté, carrier libéré** ✅ — c'est le cas idéal |
| Attente d'une **connexion HikariCP** (pool DB saturé) | Thread immobilisé en attente du pool | **VT démonté pendant l'attente** (`AbstractQueuedSynchronizer` est compatible Loom), mais le débit total reste plafonné par la taille du pool |
| Attente d'un **lock `java.util.concurrent`** (`ReentrantLock`, etc.) | Thread immobilisé | **VT démonté** ✅ |
| Attente d'un **monitor `synchronized`** | Thread immobilisé | **JDK 21–23 : pinning** ⚠️ / **JDK 24+ : VT démonté** ✅ ([JEP 491](https://openjdk.org/jeps/491)) |
| **Pinning** par appel natif (JNI / FFM bloquant) | n/a | **Carrier immobilisé** ❌ — cas résiduel non résolu |
| Attente d'une **I/O fichier régulier** (disque) | Thread immobilisé | **Carrier compensateur** temporaire (un autre thread plateforme est créé pour ne pas bloquer le pool) |
| Calcul CPU **sans pause** | Thread occupe son cœur en continu | Identique — le VT monopolise son carrier (rien à démonter) |
| **File d'attente** avant traitement (requête en attente d'un thread) | La requête patiente, aucun thread ne l'exécute encore | Idem — mais avec les VTs, ce cas devient très rare (plus de plafond de threads) |

> 📌 **À retenir** : *« bloqué »* ne veut pas dire *« le carrier est immobilisé »*. Pour la grande majorité des cas (réseau, locks `j.u.c.`, `synchronized` en JDK 24+), le VT se démonte proprement et le carrier reste productif. Les cas résiduels (JNI, fichiers disque) sont gérés soit par pinning, soit par compensation (carrier supplémentaire).

### Limite 1 — Le travail CPU-bound n'y gagne rien

Les virtual threads brillent quand un thread **attend**. Mais si un thread **calcule** vraiment (compression, cryptographie, traitement d'image, gros calcul mathématique), il n'attend jamais — il utilise le CPU à fond, en continu.

```
Une tâche qui CALCULE (pas d'attente I/O) :

  VT-A │████████████████████████████████████████│  100 % CPU, aucune pause
       └─ ne se démonte jamais (rien ne le bloque)
       └─ monopolise son carrier exactement comme un thread classique
```

Un virtual thread qui calcule monopolise son carrier du début à la fin, comme un thread classique. On n'a rien gagné — et on a même ajouté un peu d'overhead de gestion.

**Pour le calcul intensif** : utilisez un pool de threads classiques dimensionné au nombre de cœurs.

```java
// Calcul CPU-bound : un pool classique, pas de virtual threads
ExecutorService cpuPool = Executors.newFixedThreadPool(
    Runtime.getRuntime().availableProcessors()
);
```

> **Au restaurant.** Le "serveur intelligent" est génial parce qu'il peut **poser un ticket et aller faire autre chose pendant que la cuisine travaille**. Mais si vous lui demandez d'**éplucher 200 kg de pommes de terre lui-même**, il ne peut pas "poser le ticket" — il doit le faire, de bout en bout. Pour ce genre de tâche, le fait qu'il soit "intelligent" ne change rien.

### Limite 2 — Le pinning (épinglage)

Dans certains cas, un virtual thread **ne peut pas être démonté** même s'il attend. Il reste "épinglé" (pinned) à son carrier, qui se retrouve bloqué comme à l'ancienne.

Les deux cas historiques :

- **Les blocs `synchronized`** : si du code bloquant se produit à l'intérieur d'un `synchronized`, le virtual thread ne pouvait pas se démonter (problème majeur de JDK 21–23, cause documentée de deadlocks chez Netflix et autres). ✅ **Résolu en JDK 24** par [JEP 491](https://openjdk.org/jeps/491) — depuis JDK 24, `synchronized` ne pose plus ce problème : le virtual thread se démonte proprement, le carrier est libéré. Pour les rares cas restants (initialiseurs de classe, résolution de symboles), l'événement JFR `jdk.VirtualThreadPinned` est conservé.
- **Les appels de code natif** (JNI, FFM bloquants) : la JVM ne contrôle pas la pile native, elle ne peut pas démonter. **Toujours d'actualité en JDK 25**, mais ces appels sont rares dans une appli web classique. Solution : isoler ces appels dans un pool de threads plateforme dédié si on en utilise beaucoup.

**À retenir selon votre version** :

| Version | Statut `synchronized` |
|---|---|
| JDK 21, 22, 23 | ⚠️ Pinning. Migrer vers `ReentrantLock` les sections critiques contenant de l'I/O, ou monter en JDK 24+ |
| JDK 24, 25+ | ✅ Pinning résolu. `synchronized` peut être utilisé librement avec virtual threads |

### Limite 3 — Le goulot d'étranglement se déplace

Les virtual threads suppriment la limite "nombre de threads". Mais du coup, **la prochaine limite apparaît** — et il faut être prêt à la voir.

Exemple typique : votre endpoint appelle la base de données. Le pool de connexions JDBC (HikariCP) est configuré à **50 connexions**.

```
Avant (threads classiques) :
  200 threads max → 200 requêtes simultanées → on demande au max 200 connexions DB
  Le pool HikariCP de 50 était peut-être déjà un peu juste, mais le vrai plafond
  était les 200 threads.

Après (virtual threads) :
  50 000 requêtes simultanées possibles → 50 000 virtual threads veulent tous
  une connexion DB → mais HikariCP n'en a que 50 !
  → 49 950 virtual threads attendent une connexion.
```

Ce n'est pas un drame (les virtual threads en attente se démontent, ils ne coûtent presque rien), mais **le débit est maintenant plafonné par le pool de connexions**, plus par les threads. Il faut penser à redimensionner ce qui se trouve **en aval** : pool JDBC, limites de débit des API externes, capacité de la base elle-même.

> **Au restaurant.** Vous avez résolu le problème des serveurs (ils sont intelligents, jamais plantés). Mais maintenant, **c'est la cuisine qui est le goulot** : elle ne peut préparer que 50 plats à la fois. Avoir 500 serveurs intelligents ne sert à rien si la cuisine ne suit pas. Les virtual threads **révèlent** le vrai goulot suivant.

### Limite 4 — Ne jamais "pooler" les virtual threads

Les virtual threads sont **conçus pour être créés librement et jetés**. Créer un *pool* de virtual threads est un contresens :

```java
// ❌ CONTRESENS — ne jamais faire ça
ExecutorService pool = Executors.newFixedThreadPool(200, Thread.ofVirtual().factory());
// On réintroduit un plafond artificiel de 200, on perd tout l'intérêt.

// ✅ CORRECT — un nouveau virtual thread par tâche, sans limite artificielle
ExecutorService executor = Executors.newVirtualThreadPerTaskExecutor();
```

Un virtual thread coûte si peu qu'il faut en créer un par tâche, point. Le "pool" était une optimisation rendue nécessaire par le coût des threads classiques — ce coût a disparu, le pool n'a plus de raison d'être.

### Limite 5 — `ThreadLocal` et la mémoire

Le `ThreadLocal` sert souvent à stocker des objets coûteux "une fois par thread" pour les réutiliser. Cette logique reposait sur une **hypothèse ancienne** : *« il y aura peu de threads »*. Avec les virtual threads, cette hypothèse devient fausse.

```java
// ❌ Problématique avec des virtual threads
static final ThreadLocal<ObjectMapper> MAPPER =
    ThreadLocal.withInitial(ObjectMapper::new);
```

| Scénario | Combien d'`ObjectMapper` en mémoire ? |
|---|---|
| **Avant** : 200 threads plateforme dans un pool Tomcat | ~200 instances — gérable |
| **Après** : 100 000 virtual threads simultanés sur la même machine | **100 000 instances** — la mémoire explose |

Le problème n'est pas `ThreadLocal` en soi, mais l'**ancienne hypothèse** sur laquelle il reposait. Avec les VTs, chaque thread étant léger et créé à la demande, multiplier par milliers un coût "par thread" devient désastreux.

**Solutions** :
- Pour les **objets thread-safe coûteux** (`ObjectMapper`, `DateTimeFormatter`…) : utiliser un **singleton partagé**. La plupart de ces objets sont déjà thread-safe et n'ont aucune raison d'être dupliqués par thread.
- Pour les **valeurs contextuelles de requête** (utilisateur connecté, locale, transaction…) avec une portée bien délimitée : utiliser **`ScopedValue`** (finalisé en JDK 25 via [JEP 506](https://openjdk.org/jeps/506)).

> 📌 **Important** : `ScopedValue` n'est **pas** un remplacement mécanique de tous les `ThreadLocal`. Il est conçu pour des valeurs **immuables** (ou traitées comme telles) avec une **portée lexicale bornée** (`ScopedValue.where(KEY, value).run(() -> {...})`). Ses avantages : héritage automatique par les VTs enfants (notamment avec `StructuredTaskScope`), pas de fuite mémoire car la valeur disparaît à la fin du bloc. **Mais** pour des cas où `ThreadLocal` est muté pendant la requête, ou doit survivre à des appels non lexicalement encadrés, `ThreadLocal` reste pertinent — il n'est pas déprécié.

### Limite 6 — Pas pour le temps réel ou la latence garantie

Les virtual threads sont ordonnancés par la JVM, sans garantie de priorité ni de temps de réponse maximal. Pour du **temps réel strict** (trading haute fréquence, audio, contrôle industriel), il faut des threads classiques avec un contrôle fin de l'ordonnancement, voire des cœurs CPU dédiés.

---

## Étape 5 — Quand utiliser virtual threads ou threads classiques

Après avoir vu *comment* les virtual threads fonctionnent et leurs limites techniques, abordons la question pratique : **pour quel type de code utiliser quoi ?**

### 5.1 La question fondamentale : votre code attend, ou calcule ?

Toute la décision tient en une seule question :

> **Le code que vous voulez exécuter passe-t-il son temps à *attendre* (I/O) ou à *calculer* (CPU) ?**

| Si votre code… | Choisir |
|---|---|
| **Attend** la majorité du temps (base de données, API, fichier, lock, sleep, réseau) | ✅ **Virtual threads** |
| **Calcule** la majorité du temps (compression, cryptographie, traitement d'image, ML, maths) | ✅ **Threads classiques** (pool de taille ≈ nb de cœurs) |
| **Mélange** les deux | Les deux modèles **côte à côte**, dans des executors séparés (voir 5.6) |

La raison mécanique est simple : les virtual threads ne brillent **que parce qu'ils savent se mettre de côté pendant qu'ils attendent**, libérant le carrier pour d'autres tâches. **Sans attente, aucun démontage** — donc aucun gain. Pour du calcul pur, ils se comportent exactement comme un thread classique, avec en plus un léger overhead inutile.

> **Au restaurant.** Le « serveur intelligent » (virtual thread) est génial parce qu'il peut poser un ticket et aller servir d'autres tables pendant que la cuisine prépare le plat (attente). Mais si vous lui demandez **d'éplucher lui-même 200 kg de pommes de terre** (du calcul pur), il ne peut pas poser le ticket — il doit le faire de bout en bout. Pour cette tâche, sa qualité "intelligente" ne change strictement rien. Mieux vaut affecter à cette corvée un groupe limité de serveurs dédiés.

### 5.2 Cas où les virtual threads brillent (à utiliser sans hésiter)

Tous des contextes où le code passe l'essentiel de son temps à **attendre** une réponse externe.

**1. Endpoints HTTP qui appellent une base de données ou une API externe.**
C'est le cas typique en Spring Boot — exactement l'exemple `getOrder()` qu'on a suivi tout au long de l'article. La latence est dominée par l'attente. Virtual threads → scaling massif, même code lisible.

**2. Agrégation de plusieurs appels en parallèle.**
Un endpoint qui doit interroger 5 services en parallèle puis combiner les résultats. Avec `StructuredTaskScope`, on en lance 5 sans réfléchir au coût — chacun se démonte pendant son attente, les carriers servent d'autres requêtes.

**3. Handlers WebSocket, Server-Sent Events, long-polling.**
Des connexions qui restent ouvertes longtemps en attente d'événements rares. Avec des threads classiques, garder 10 000 connexions ouvertes = 10 Go de stacks. Avec virtual threads, c'est négligeable.

**4. Workers qui consomment une file de messages.**
Kafka consumer, RabbitMQ subscriber, n'importe quel scheduler I/O… le code passe son temps à attendre le prochain message.

**5. Tests de charge ou simulations concurrentielles.**
Lancer 50 000 « utilisateurs simulés » en parallèle pour stresser une API. Avec les threads classiques, infaisable. Avec virtual threads, trivial — `for (int i = 0; i < 50_000; i++) Thread.ofVirtual().start(...)` et c'est réglé.

**6. Remplacer du code réactif (WebFlux, RxJava, chaînes de `CompletableFuture`).**
Quand la **seule** motivation pour passer au réactif était la scalabilité, virtual threads permet de **revenir au code bloquant simple et lisible**, avec une scalabilité équivalente. Énorme gain de maintenabilité.

### 5.3 Cas où c'est neutre (ni gain ni perte significative)

Inutile de s'en priver, mais ne pas en attendre de miracles non plus.

**1. Code avec très peu de blocage** (moins de ~10 ms d'attente cumulée par tâche). Si une tâche ne fait presque rien et retourne vite, virtual thread ou pas, ça ne change rien d'observable.

**2. Tâches isolées peu fréquentes** — `@Scheduled` qui tourne 1 fois par heure, par exemple. Le coût/gain est négligeable des deux côtés.

**3. Petites applications avec faible concurrence** (< 50 requêtes simultanées). Un pool classique de 200 threads suffit largement, virtual threads n'apportera pas de gain mesurable. Pas nuisible, mais pas utile non plus.

### 5.4 Cas où c'est contre-productif (à éviter)

Là, les virtual threads peuvent **nuire** — soit en n'apportant rien tout en ajoutant de la complexité ou de l'overhead, soit en dégradant les performances.

**1. Code purement CPU-bound (calcul intensif).**
Compression, cryptographie, traitement d'image, inférence ML, gros calculs mathématiques, parsing lourd. Le virtual thread **ne se démonte jamais** (rien ne le bloque) — il monopolise son carrier exactement comme un thread classique. Pire : on a ajouté la machinerie de continuation pour rien.
→ **Préférer** : `Executors.newFixedThreadPool(Runtime.getRuntime().availableProcessors())` ou `Executors.newWorkStealingPool()`.

**2. Blocages à l'intérieur de `synchronized` (avant JDK 24).**
Cas du **pinning** : le virtual thread se retrouve épinglé à son carrier, qui se bloque réellement comme un thread classique. Sur JDK 21–23, à surveiller en profilage. **Corrigé en JDK 24+**.
→ **Préférer** : migrer en JDK 25 LTS, ou remplacer `synchronized` par `ReentrantLock` (qui ne pinne pas, même avant JDK 24).

**3. Appels JNI/FFM bloquants.**
Le carrier est immobilisé pendant l'appel natif — la JVM ne contrôle pas la pile native du code C/C++ et ne peut donc pas démonter le VT. **Toujours d'actualité en JDK 25.**
→ **Préférer** : isoler ces appels dans un pool de threads classiques dédié.

**4. Exigences temps réel strict / latence garantie.**
Les virtual threads sont ordonnancés par la JVM sans garantie de priorité ni de temps de réponse maximal. Trading haute fréquence, audio temps réel, contrôle industriel : ce n'est **pas conçu** pour ça.
→ **Préférer** : threads plateforme avec priorité explicite, voire cœurs CPU pinned (dédié hors scheduler).

**5. Usage massif de `ThreadLocal` initialisé chèrement.**
Si chaque tâche s'attend à avoir son propre `ThreadLocal` coûteux (ObjectMapper, formatter, buffer alloué), avec des **millions de virtual threads simultanés**, la mémoire explose. La logique de réutilisation par thread devient absurde quand il y en a un par tâche.
→ **Préférer** : singletons partagés (la plupart des objets sont thread-safe : `ObjectMapper`, `DateTimeFormatter`…), ou `ScopedValue` (JDK 25) pour les valeurs contextuelles.

**6. Contention massive sur des verrous partagés.**
Si beaucoup de virtual threads se battent pour un même verrou exclusif, la machinerie de démontage/remontage ajoute un peu d'overhead par rapport à un nombre limité de threads classiques contrôlés. Cas rare mais à surveiller en profilage.

**7. Anti-pattern : « pooler » des virtual threads.**

```java
// ❌ NON. C'est un contresens fondamental.
ExecutorService bad =
    Executors.newFixedThreadPool(200, Thread.ofVirtual().factory());
// On a réintroduit un plafond artificiel de 200 — on perd tout l'intérêt.

// ✅ OUI. Un VT par tâche, sans plafond.
ExecutorService good = Executors.newVirtualThreadPerTaskExecutor();
```

Limiter artificiellement leur nombre annule leur intérêt. Les virtual threads sont conçus pour être **créés et jetés librement** — pas pour être recyclés.

### 5.5 Tableau de décision rapide

| Type de code | Threads classiques | Virtual threads |
|---|---|---|
| Endpoint HTTP avec calls DB/API | ❌ Pool plafonne le débit | ✅ **Idéal** |
| Calcul CPU pur (compression, crypto, ML) | ✅ **Idéal** (pool = nb cœurs) | ❌ Aucun gain, overhead inutile |
| WebSocket / SSE / connexions longues | ❌ Stacks gigantesques | ✅ **Idéal** |
| Worker Kafka / RabbitMQ | ⚠️ Bornage par pool | ✅ **Idéal** |
| Tâches `@Scheduled` rares | ✅ ok | ✅ ok (équivalent) |
| Code avec `synchronized` autour de blocage (JDK 21–23) | ✅ Plus prévisible | ⚠️ Risque de pinning |
| Code avec `synchronized` autour de blocage (JDK 24+) | ✅ ok | ✅ **Idéal** (pinning résolu par [JEP 491](https://openjdk.org/jeps/491)) |
| Code avec appels JNI/FFM bloquants | ✅ Mieux adapté | ⚠️ Pinning persistant (cas résiduel) |
| Temps réel / latence garantie | ✅ Contrôle fin | ❌ Pas conçu pour ça |
| Tests de charge concurrentiels | ⚠️ Limité en nombre | ✅ **Idéal** |
| Petites apps, peu de concurrence | ✅ ok | ✅ ok (équivalent) |

### 5.6 Applications hybrides : utiliser les deux modèles côte à côte

La plupart des vraies applications mélangent **du I/O et du CPU**. La bonne pratique n'est **pas** « tout virtual » ou « tout classique » : c'est d'avoir **les deux types d'executors en parallèle**, chacun pour ce à quoi il est fait.

**Configuration type :**

```java
@Configuration
public class ExecutorConfig {

    // I/O-bound :
    // Spring Boot gère automatiquement les virtual threads quand
    // spring.threads.virtual.enabled=true — pour Tomcat, @Async, @Scheduled.

    // CPU-bound : pool dédié de threads plateforme, taille = nb de cœurs
    @Bean(name = "cpuPool")
    public ExecutorService cpuPool() {
        int cores = Runtime.getRuntime().availableProcessors();
        return Executors.newFixedThreadPool(
            cores,
            Thread.ofPlatform().name("cpu-worker-", 0).factory()
        );
    }
}
```

**Utilisation :**

```java
@Service
public class ReportService {

    private final ExecutorService cpuPool;

    public ReportService(@Qualifier("cpuPool") ExecutorService cpuPool) {
        this.cpuPool = cpuPool;
    }

    public CompletableFuture<byte[]> generatePdfReport(Long orderId) {
        // Le rendu PDF est CPU-intensif → délégué au pool classique
        return CompletableFuture.supplyAsync(
            () -> renderPdf(orderId),
            cpuPool
        );
    }
}

@RestController
public class ReportController {

    private final ReportService reportService;

    @GetMapping("/report/{orderId}")
    public byte[] getReport(@PathVariable Long orderId) throws Exception {
        // CE handler tourne sur un VIRTUAL THREAD (handler HTTP)
        // Il attend la fin du calcul CPU délégué :
        return reportService.generatePdfReport(orderId).get();
        // .get() ne semble bloquant que visuellement.
        // En réalité, sur un virtual thread, .get() fait passer le VT
        // à l'état PARKED via l'infrastructure de synchronisation de la JDK.
        // → unmount propre du carrier, qui part servir d'autres requêtes.
        // → quand le PDF est prêt, le CompletableFuture complète,
        //    le VT est remis en RUNNABLE et remonté sur un carrier libre.
    }
}
```

**Ce qui se passe au niveau ressources** :

```
Le handler HTTP tourne sur un Virtual Thread VT-1
  │
  │ appelle reportService.generatePdfReport(...)
  │
  ▼
Le CPU pool prend la tâche sur Thread-cpu-3 (thread plateforme classique)
  │
  │ Thread-cpu-3 fait tourner le calcul PDF à fond, sur un cœur CPU
  │
  ▼
VT-1 fait .get() sur le CompletableFuture
  → VT-1 est DÉMONTÉ pendant l'attente
  → le carrier qui le portait sert maintenant VT-2, VT-3...
  → Thread-cpu-3 (classique) continue de mouliner à 100 % CPU

Quand le PDF est prêt :
  → CompletableFuture complet
  → VT-1 est remonté
  → renvoie la réponse HTTP
```

**Chaque type de travail au bon endroit** : le HTTP (qui attend) sur virtual thread, le calcul (qui mouline) sur thread plateforme dans un pool dimensionné aux cœurs. C'est le meilleur des deux mondes — scalabilité massive pour les requêtes, utilisation optimale du CPU pour les calculs lourds.

### 5.7 En une phrase

> **Virtual threads = pour le code qui attend. Threads classiques = pour le code qui calcule.** Une vraie application a souvent les deux : laissez Spring Boot gérer les virtual threads pour les requêtes HTTP, et gardez un pool classique dédié pour les opérations CPU-bound. C'est la combinaison qui donne le maximum sur le matériel disponible.

---

## Diagnostiquer une application avec virtual threads

Une fois en production, voici les **leviers d'observation** à connaître pour comprendre ce qui se passe — et déboguer quand quelque chose cloche :

### 1. Thread dumps (JDK 21+)

Les virtual threads **n'apparaissent pas** dans le `jstack` traditionnel (limité aux threads plateforme). Pour les voir :

```bash
jcmd <pid> Thread.dump_to_file -format=json /tmp/dump.json
```

Cela produit un dump complet incluant **tous** les virtual threads, leurs piles, leurs états (RUNNABLE, PARKED, BLOCKED…) et leur carrier courant s'ils sont montés. Indispensable pour traquer un deadlock ou comprendre un pic de latence.

### 2. JDK Flight Recorder (JFR)

JFR (déjà inclus dans le JDK, sans coût en production) capture des événements spécifiques aux virtual threads :

- `jdk.VirtualThreadStart` / `jdk.VirtualThreadEnd` : cycle de vie
- `jdk.VirtualThreadPinned` : signalé dès qu'un VT bloque pendant > 20 ms sur un carrier sans pouvoir se démonter (cas JNI/FFM, ou `synchronized` en JDK 21–23)
- `jdk.VirtualThreadSubmitFailed` : signal d'un problème de scheduling

Activation simple : `-XX:StartFlightRecording=filename=app.jfr,duration=60s`, puis analyse avec JDK Mission Control.

### 3. Métriques HikariCP (et autres pools)

Avec les virtual threads, le **pool de connexions JDBC devient le goulot principal**. À surveiller en production :

- `hikaricp.connections.active` : connexions en cours d'utilisation
- `hikaricp.connections.pending` : threads en attente d'une connexion
- `hikaricp.connections.timeout` : timeouts d'acquisition (signe critique)

Avant les VTs, le pool Tomcat à 200 threads limitait naturellement le nombre de demandes simultanées au pool JDBC. Avec les VTs, sans limite côté pool de threads, **tout le flot frappe le pool JDBC** — et il faut soit l'agrandir, soit mettre un `Semaphore`/bulkhead en amont.

### 4. Latence et santé des dépendances aval

Les VTs déplacent le goulot vers la base, les API externes, le DNS, le réseau. À surveiller :

- Temps de réponse P95/P99 de la base de données
- Temps de réponse des APIs externes (avec timeouts agressifs)
- Erreurs réseau / DNS / TLS handshakes

### 5. Mémoire heap et profondeur de pile

Chaque VT consomme de la mémoire heap (pour ses stack chunks et ses objets référencés). À surveiller :

- Taille du heap (`jmap -heap`, métriques JVM)
- Objets retenus par les VTs (notamment via `ThreadLocal` — voir Limite 5)
- Profondeur typique des piles (un endpoint qui passe par 50 frames Spring × 100 000 VTs = beaucoup de stack chunks)

### 6. CPU saturation

**Rappel important** : si le CPU est saturé, les virtual threads **ne créent pas de puissance de calcul supplémentaire**. Si la machine plafonne déjà à 100 % CPU sur du travail utile, les VTs n'aideront pas — il faudra plus de cœurs, ou réduire le travail CPU par requête.

---

## Synthèse : ce qu'est vraiment un virtual thread (et les confusions à éviter)

Après tout ce parcours, il est facile de s'enfermer dans une formulation **presque** juste qui passe à côté du point essentiel. Voici **deux confusions classiques** qu'on rencontre souvent en essayant de résumer ce qu'est un virtual thread — peut-être même celles que vous avez ressenties pendant la lecture — et leur correction explicite.

### Confusion classique n°1 — « le virtual thread sauvegarde le contexte du carrier »

❌ **Inversé**. Le carrier n'a pas de "contexte propre" à sauvegarder. C'est un thread plateforme anonyme — sa raison d'être est de fournir un **slot OS-schedulable** : un contexte que le noyau Linux peut assigner à un CPU. La JVM y monte successivement plein de virtual threads différents, et c'est l'état du VT (pas du carrier) qu'elle déplace entre la pile native du carrier et le heap.

✅ C'est **le virtual thread lui-même** qui **EST** un contexte d'exécution (frames, variables locales, position dans le code). Quand on dit « le VT est sauvegardé », on parle de **son propre état**, qui se trouvait temporairement chargé dans la pile native du carrier, et qu'on déplace vers le heap.

> **Image pour fixer ça** : pense au **carrier comme à une console de jeu**, et au **virtual thread comme à une partie sauvegardée**. Quand tu mets ta partie en pause, ce n'est pas la console que tu sauvegardes — c'est la partie. La console peut immédiatement charger une autre partie. La partie sauvegardée est l'objet "contexte" ; la console est l'engin qui fournit l'interface vers le CPU.

**Bonne direction de la flèche** : le VT **est** le contexte ; le carrier n'est que le thread plateforme qui le porte temporairement et le relie au CPU via le noyau.

### Confusion classique n°2 — « on reprend le thread classique qui devait attendre »

❌ **Faux**. Dans le modèle virtual threads, **aucun carrier n'attend jamais**. Le carrier ne se met jamais en pause. Au moment où le VT allait attendre, le carrier qui l'exécutait s'est immédiatement détaché pour partir exécuter d'autres VTs (VT-B, VT-C, VT-D…).

✅ Ce qui est « repris » plus tard, c'est **le virtual thread** (qui patientait sur le heap), **pas le carrier**.

| Modèle | Qui attendait pendant l'I/O ? | Qui est repris quand les données arrivent ? |
|---|---|---|
| Classique (sans VT) | Le thread OS lui-même | Le thread OS, réveillé par le noyau |
| Virtual threads | Le VT (en pause sur le heap) | Le VT, remonté sur un carrier (le même ou un autre) |

> **Image** : la partie sauvegardée ne s'ennuie pas, elle est juste en pause sur la carte mémoire. La console, elle, est toujours active — elle a chargé d'autres parties entre-temps.

### La nuance qui manque souvent : ce n'est pas la sauvegarde qui est le but, c'est la libération

On peut résumer en disant *« les virtual threads, c'est de la sauvegarde-restitution de contexte »*. C'est vrai techniquement, mais **ce n'est pas la finalité** — c'est juste le moyen.

Le **vrai but** des virtual threads, c'est de **libérer le thread OS pendant qu'on attend**. La sauvegarde du contexte est nécessaire **parce que c'est la condition pour pouvoir libérer le carrier sans perdre le travail en cours**.

> On ne sauvegarde pas pour sauvegarder. **On sauvegarde pour pouvoir partir** (libérer le carrier) sans perdre le fil de ce qu'on faisait.

### La formulation correcte

> Un virtual thread, c'est un **container qui porte l'état d'exécution d'une tâche** (ses frames, ses variables) — un état que la JVM peut **détacher** d'un thread plateforme et **rattacher** plus tard à un autre. Cette portabilité permet de **libérer le thread plateforme** dès que la tâche attend une I/O, pour qu'il aille **porter une autre tâche** pendant ce temps. Quand les données arrivent, l'état de la tâche est remis sur un thread plateforme (le même ou un autre) et l'exécution reprend exactement où elle s'était arrêtée.

### Le slogan en une ligne

> **Un virtual thread, c'est le découplage entre « l'état d'une tâche » (devenu portable, sauvegardable, restaurable) et « le thread plateforme qui sert d'interface avec le CPU » (devenu mutualisé entre toutes les tâches en cours).**

Tout le reste — `Continuation.yield()`, la copie des frames sur le heap (en *stack chunks*), la manipulation des registres SP et PC — n'est que la **machinerie technique** qui rend ce découplage possible.

### L'image finale qui résume tout

```
AVANT (threads plateforme seuls) :

  ┌─────────────────────────────────────┐
  │ Thread plateforme T                  │
  │  ══════════════════════════════════  │
  │  État d'exécution (pile, frames)     │  ◄── état + slot OS-schedulable
  │  + position dans le code              │       SOUDÉS ENSEMBLE.
  │  + travail en cours                   │       Quand T est BLOCKED par
  │                                       │       le noyau, son slot
  │                                       │       devient inutilisable.
  └─────────────────────────────────────┘
                  ▲
                  │ assigné par le noyau
                  ▼
            ┌───────────┐
            │    CPU    │  ← seul acteur qui exécute
            └───────────┘


APRÈS (virtual threads) :

  ┌────────────────────────────┐           ┌────────────────────────────┐
  │ Virtual thread (= contexte) │           │ Carrier (= thread plateforme│
  │  ═══════════════════════    │  monté    │   qui fournit le slot       │
  │  État d'exécution :         │   sur     │   OS-schedulable)           │
  │  • position dans le code     │  ◄──────► │  ═════════════════════════  │
  │  • pile d'appel              │  démonté  │  Sa pile native héberge     │
  │  • variables locales         │   de      │  temporairement les frames  │
  │                              │           │  du VT monté                │
  │  (sur le heap quand          │           │                             │
  │   démonté — stack chunks)    │           │  N'attend jamais — la JVM   │
  │                              │           │  y monte successivement     │
  │                              │           │  plein de VTs différents    │
  └────────────────────────────┘           └────────────────────────────┘
       ↑                                              ▲
   c'est ÇA qui représente                            │ assigné par le noyau
   une tâche en cours et qui                          ▼
   "attend" l'I/O (sur le heap)                ┌───────────┐
                                               │    CPU    │  ← seul acteur
                                               └───────────┘    qui exécute
```

**La séparation entre les deux** — état d'un côté, slot OS-schedulable de l'autre — est la véritable nouveauté technique. Le fait qu'on puisse maintenant avoir des centaines de milliers, voire des millions de tâches en cours sur quelques carriers découle directement de cette séparation : l'état d'une tâche pèse de l'ordre de quelques Ko et vit sur le heap, alors qu'un thread plateforme pèse de l'ordre du Mo (dominé par sa pile native) et ne peut exister qu'en nombre limité.

---

## Récapitulatif : l'évolution en un tableau

| Étape | Modèle | Requêtes simultanées | Coût mémoire | Code | Verdict |
|---|---|---|---|---|---|
| **0** | Aucun thread | 1 seule | Minimal | Simple | Inutilisable pour le web |
| **1** | Un thread par requête | Quelques milliers max | ~1 Mo × nb requêtes → OOM | Simple et lisible | Plante sous charge |
| **2** | Pool de threads classiques | Plafonné à la taille du pool (~200) | Maîtrisé mais le pool est un mur | Simple et lisible | Marche, mais ne scale pas ; CPU sous-utilisé |
| *interm.* | Asynchrone / réactif | Très élevé | Faible | **Complexe, illisible, viral** | Scale mais coûte cher en complexité |
| **3** | Virtual threads | Centaines de milliers à millions | ~quelques Ko par requête | **Simple et lisible** | La solution : scalable **ET** lisible |

---

## Ce qu'il faut retenir

1. **Le problème de départ** : une application web passe son temps à **attendre** (base de données, API externes), pas à calculer. Sur une requête de 330 ms, le travail CPU réel fait peut-être 5 ms ; le reste est de l'attente pure.

2. **Le problème des threads classiques** : un thread classique coûte cher (~1 Mo de pile, structures noyau). Et quand il **attend une I/O, il est bloqué** : il monopolise sa mémoire et sa place de pool **sans rien faire**. On est donc limité par le **nombre de threads**, pas par la puissance de la machine — le CPU s'ennuie à 5 % pendant que les requêtes font la queue.

3. **L'idée des virtual threads** : séparer "représenter une requête en cours" (le **virtual thread**, léger, on peut en avoir des millions) de "faire tourner du code sur le CPU" (le **carrier thread**, un vrai thread système, peu nombreux). Quand un virtual thread se met à attendre, il est **démonté** de son carrier, et le carrier — la ressource chère — part **servir une autre requête**. La ressource coûteuse n'est jamais gaspillée à attendre.

4. **Le gain décisif** : on garde le **code bloquant simple et lisible** (celui qu'on a toujours voulu écrire) **tout en** scalant à des dizaines de milliers de requêtes simultanées. Le vieux dilemme "lisible OU scalable" disparaît. En Spring Boot, ça tient en une ligne : `spring.threads.virtual.enabled=true`.

5. **Les limites à connaître** :
   - Le **CPU-bound** n'y gagne rien (le virtual thread ne se démonte que pendant l'attente, pas pendant le calcul).
   - Le **pinning** (JNI/FFM, et `synchronized` avant JDK 24) empêche le démontage.
   - Le **goulot se déplace** : il faut redimensionner ce qui est en aval (pool de connexions DB, débit des API).
   - **Ne pas pooler** les virtual threads — ils sont faits pour être créés librement.
   - **`ThreadLocal`** coûte cher avec des millions de threads.
   - **Pas pour le temps réel** strict.

6. **La règle de décision simple** : pose-toi la question — *ce code passe-t-il son temps à **attendre** ou à **calculer** ?*
   - Il **attend** (web, base de données, appels réseau) → **virtual threads**.
   - Il **calcule** (compression, crypto, maths) → **pool de threads classiques** dimensionné au nombre de cœurs.

> **L'image à garder.** Le serveur de restaurant qui reste planté devant le passe-plat à attendre le plat, c'est le thread classique bloqué. Le serveur intelligent qui pose son ticket et va servir d'autres tables pendant que la cuisine travaille, c'est le virtual thread qui se démonte. Dans les deux cas le plat met le même temps à cuire — mais dans le second, le personnel n'est jamais immobilisé, et un petit effectif suffit à servir une grande salle.

---

## Annexe — Le pool Tomcat et le lien threads / cœurs CPU

Cette annexe répond à deux questions concrètes qui débordent du fil principal de l'article mais que l'exemple Tomcat soulève naturellement : **où configure-t-on le pool de threads**, et **quel est le lien entre le nombre de threads et le nombre de cœurs du serveur** — un point souvent mal compris.

### 1. Où se configure le pool de threads dans Spring Boot

Avec Spring Boot et Tomcat (le serveur par défaut), le pool de threads qui traite les requêtes HTTP se règle dans `application.properties` (ou `application.yml`) :

```properties
# Nombre MAXIMUM de threads de traitement des requêtes
server.tomcat.threads.max=200          # défaut : 200

# Nombre de threads gardés vivants en permanence, même au repos
server.tomcat.threads.min-spare=10     # défaut : 10

# Taille de la file d'attente quand TOUS les threads sont occupés
server.tomcat.accept-count=100         # défaut : 100

# Nombre maximum de connexions simultanées acceptées
server.tomcat.max-connections=8192     # défaut : 8192
```

Ce qu'il faut comprendre de ces quatre réglages :

- **`threads.max`** est le plafond dont on parle dans l'Étape 2 de l'article : au-delà de ce nombre de requêtes simultanées, les requêtes supplémentaires attendent.
- **`accept-count`** est la taille de la file d'attente : quand les 200 threads sont tous pris, jusqu'à 100 requêtes peuvent patienter dans une file. Au-delà, les connexions sont refusées.
- **`max-connections`** est le nombre de connexions TCP que Tomcat accepte d'avoir ouvertes en même temps (une connexion ouverte n'occupe pas forcément un thread en permanence — elle peut être en keep-alive sans requête active).

Avec les **virtual threads activés** (`spring.threads.virtual.enabled=true`, Spring Boot 3.2+), `threads.max` **perd son rôle de plafond de traitement** : Tomcat ne maintient plus un pool fixe de threads de travail — il crée un virtual thread par requête. Cela ne veut **pas** dire que toutes les limites disparaissent : `max-connections`, `accept-count`, les limites de l'OS, le pool JDBC, la capacité de la base, les timeouts et la mémoire heap restent des plafonds bien présents — et avec les VTs, ils deviennent souvent **le vrai goulot d'étranglement** (voir Étape 4, *Le goulot d'étranglement se déplace*).

### 2. L'idée reçue à corriger : « 4 cœurs = seulement 4 threads peuvent travailler »

C'est **partiellement vrai et partiellement faux**, et la distinction est exactement ce qui rend tout l'article cohérent.

#### Ce qui est VRAI

À un **instant précis**, un cœur CPU n'exécute qu'**un seul** thread. Avec 4 cœurs, au maximum **4 threads s'exécutent physiquement en même temps**, à un instant donné. C'est une limite matérielle absolue : un cœur = une unité d'exécution.

#### Ce qui est FAUX (la nuance cruciale)

Dire que « seulement 4 threads peuvent **travailler / progresser** » est faux. On peut avoir **200 threads qui progressent tous**, sur 4 cœurs. Deux mécanismes l'expliquent :

> 📌 **Vocabulaire utile : concurrence vs parallélisme**
> - **Parallélisme** = plusieurs choses s'exécutent **au même instant physique** (sur plusieurs cœurs CPU). Limite stricte = nombre de cœurs.
> - **Concurrence** = plusieurs choses sont **en cours sur la même période**, même si elles alternent rapidement. Bien plus grande que le parallélisme.
>
> Une machine à 4 cœurs offre **un parallélisme de 4**, mais peut soutenir **une concurrence de plusieurs centaines** (par time-slicing). Les virtual threads augmentent surtout la **concurrence efficace** pour les tâches qui attendent beaucoup — ils ne créent pas plus de cœurs CPU.

**Mécanisme 1 — Le partage de temps (time-slicing).** Le système d'exploitation fait tourner les threads **à tour de rôle** sur les cœurs, par tranches de quelques millisecondes. Sur 4 cœurs, à un instant T ce sont 4 threads qui s'exécutent ; 10 ms plus tard, ce sont 4 autres ; etc. Tous progressent, simplement pas tous **au même instant**.

**Mécanisme 2 — le plus important pour notre sujet — un thread bloqué n'utilise AUCUN cœur.** C'est le point clé. Quand un thread attend la réponse de la base de données, il est **endormi par le système** : il ne réclame pas de temps CPU, il ne concourt pas pour un cœur. Il est juste... en attente.

Donc dans notre application web :

```
Serveur à 4 cœurs, pool Tomcat de 200 threads, sous charge réelle.
PHOTO À UN INSTANT PRÉCIS :

  Cœur 1  ◄──  Thread 47    [CPU] assemble un objet JSON
  Cœur 2  ◄──  Thread 112   [CPU] parse une réponse HTTP
  Cœur 3  ◄──  Thread 8     [CPU] sérialise un résultat
  Cœur 4  ◄──  Thread 195   [CPU] calcule un contrôle

  Thread 1    [BLOQUÉ]  attend la base de données   ─┐
  Thread 2    [BLOQUÉ]  attend l'API de livraison    │
  Thread 3    [BLOQUÉ]  attend la base de données    │   ~196 threads
  Thread 4    [BLOQUÉ]  attend la base de données    │   ENDORMIS :
  ...                                                │   ils n'utilisent
  Thread 200  [BLOQUÉ]  attend l'API de livraison   ─┘   AUCUN cœur

  → À cet instant : 4 threads occupent les 4 cœurs.
    196 threads "existent" et "progressent vers leur résultat",
    mais ne consomment aucun CPU — ils dorment en attendant leur I/O.
```

C'est **précisément pour cette raison** qu'un pool de 200 threads sur un serveur à 4 cœurs n'est **pas** une aberration : les 200 threads ne se battent jamais pour les 4 cœurs **en même temps**, parce qu'à tout instant la grande majorité sont endormis en attente d'I/O. Les 4 cœurs suffisent largement aux quelques threads qui ont réellement besoin de calculer.

### 3. CPU-bound vs I/O-bound : la règle de dimensionnement

La bonne taille de pool dépend **entièrement** de la nature du travail.

#### Travail CPU-bound (le thread calcule, n'attend jamais)

```
Tâche de calcul pur sur 4 cœurs :

  4 threads   → les 4 cœurs à 100 %, débit MAXIMAL
  8 threads   → les 4 cœurs toujours à 100 %, mais l'OS jongle entre 8 threads
                = surcoût de changements de contexte, AUCUN gain de débit
  200 threads → catastrophe : l'OS passe un temps fou à basculer entre threads,
                les caches CPU sont sans cesse invalidés, le débit BAISSE

  → Règle : nombre de threads ≈ nombre de cœurs
```

Pour du calcul pur, ajouter des threads au-delà du nombre de cœurs ne sert à rien et finit par **dégrader** les performances (surcoût d'ordonnancement, pollution des caches CPU).

#### Travail I/O-bound (le thread attend la plupart du temps)

```
Tâche d'attente (notre endpoint web) sur 4 cœurs :

  4 threads   → seulement 4 requêtes simultanées, cœurs utilisés à ~6 %,
                gâchis monumental de la capacité du serveur
  200 threads → ~196 endormis (0 CPU consommé), ~4 actifs (4 cœurs utilisés),
                débit ~50× supérieur à la version 4 threads

  → Règle : nombre de threads ≈ cœurs × (1 + temps_attente / temps_calcul)
```

Appliquons la formule à notre exemple. Une requête, c'est ~5 ms de calcul et ~325 ms d'attente :

```
nombre optimal ≈ 4 × (1 + 325/5)
              ≈ 4 × 66
              ≈ 264 threads
```

**Voilà pourquoi Tomcat utilise 200 par défaut** : ce n'est pas un nombre arbitraire, c'est une valeur calibrée pour un travail web typiquement I/O-bound, où chaque thread passe l'essentiel de son temps à attendre. Sur 4 cœurs, ~200 threads I/O-bound, c'est cohérent.

### 4. Les conséquences sur la performance

| Situation | Conséquence |
|---|---|
| Trop peu de threads pour du I/O-bound | Cœurs sous-utilisés (5-10 %), requêtes en file d'attente, débit très inférieur à ce que la machine pourrait fournir |
| Bon nombre de threads pour du I/O-bound | Cœurs bien occupés par les quelques threads actifs, les autres dorment "gratuitement" en attente |
| Trop de threads pour du CPU-bound | Surcoût de changements de contexte, pollution des caches CPU, débit qui **baisse** au lieu d'augmenter |
| Bon nombre de threads pour du CPU-bound (≈ cœurs) | Débit maximal, pas de gaspillage |

Le problème pratique : **la formule `cœurs × (1 + attente/calcul)` exige de connaître le ratio attente/calcul**, qui varie selon les endpoints, selon la charge, selon la latence des services en aval (qui elle-même fluctue). En réalité, on **devine**, on observe en production, on réajuste. C'est fragile.

### 5. Le lien avec les virtual threads

C'est exactement cette « devinette du dimensionnement » que les virtual threads suppriment.

Rappel du mécanisme : avec les virtual threads, on sépare deux choses :

- **Les carriers** (les vrais threads système qui exécutent du code sur les cœurs). La JVM en crée **par défaut autant que de cœurs CPU** — parce que les carriers, eux, font du **calcul CPU**, et qu'on a vu que pour du CPU-bound le bon nombre est « ≈ nombre de cœurs ». Sur un serveur 4 cœurs : 4 carriers.

- **Les virtual threads** (les objets légers représentant les requêtes en cours). On en crée **un par requête, sans limite**, parce qu'ils représentent surtout de l'**attente**, et qu'on a vu que pour de l'I/O-bound on a besoin de beaucoup plus d'unités que de cœurs.

```
Avec un pool classique :
  On dimensionne UN pool, censé couvrir à la fois le calcul et l'attente.
  → Compromis bancal : trop petit on plafonne, trop grand on gaspille.
  → Il faut deviner le ratio attente/calcul.

Avec les virtual threads :
  Carriers       = nombre de cœurs   (calibré pour le CALCUL)
  Virtual threads = illimité          (calibré pour l'ATTENTE)
  → Plus de compromis, plus de devinette. Chaque dimension est traitée
    à sa juste mesure.
```

Autrement dit : le réglage `server.tomcat.threads.max=200` était une tentative de répondre, avec **un seul nombre**, à deux besoins contradictoires (assez d'unités pour absorber l'attente, mais pas trop pour ne pas saturer les cœurs). Les virtual threads résolvent les deux besoins **séparément** — et c'est pour ça qu'avec eux, il n'y a tout simplement plus de pool de requêtes à dimensionner.

> **Note sur l'hyperthreading.** Sur la plupart des CPU modernes, un cœur physique présente 2 « processeurs logiques » (technologie SMT / hyperthreading). Un serveur « 4 cœurs » expose donc souvent 8 processeurs logiques au système. En Java, `Runtime.getRuntime().availableProcessors()` retourne ce nombre logique (8 ici) — et c'est ce nombre que la JVM utilise par défaut pour dimensionner le pool de carriers des virtual threads. Le raisonnement de l'annexe reste valable, il faut juste lire « cœurs » comme « processeurs logiques vus par l'OS ».

---

## Annexe — File descriptors et types d'I/O : pourquoi sockets et disque ne se comportent pas pareil

Cette annexe répond à une question qui revient naturellement après avoir compris les virtual threads : **toute opération d'I/O bénéficie-t-elle du même mécanisme de démontage** ? La réponse courte est **non**, l'efficacité varie selon le type d'I/O. Pour comprendre pourquoi, il faut commencer par un concept fondamental d'Unix : le **file descriptor**.

### 1. Qu'est-ce qu'un file descriptor ?

Un **file descriptor** (souvent abrégé **fd**) est un petit entier — typiquement 0, 1, 2, 3, 4, 5… — que le système d'exploitation donne à un processus pour **identifier une ressource d'I/O ouverte**.

Quand un programme ouvre un fichier, un socket, un pipe ou même un device, le noyau lui retourne un fd. Toutes les opérations ultérieures sur cette ressource se font **en passant ce fd au noyau** :

```c
// Illustration en C, qui montre la mécanique brute :
int fd = open("/tmp/data.txt", O_RDONLY);   // fd vaut par exemple 3
read(fd, buffer, 1024);                       // lecture en passant fd au noyau
close(fd);                                    // fermeture
```

C'est la fameuse philosophie d'Unix : *"everything is a file"*. **Toutes les ressources d'I/O** — fichiers, sockets, pipes, terminaux, devices — **sont accessibles via la même interface fd + read/write**.

#### Les fd standards de tout processus

Par convention, tout processus démarre avec **trois fd déjà ouverts** par le système :

| fd | Nom | Rôle |
|---|---|---|
| **0** | `stdin` | Entrée standard (clavier, redirection depuis un fichier ou un pipe) |
| **1** | `stdout` | Sortie standard (terminal, redirection vers un fichier) |
| **2** | `stderr` | Sortie d'erreur standard |

Les fd suivants (3, 4, 5…) sont attribués au fur et à mesure que le processus ouvre des ressources supplémentaires.

#### Où se cachent les fd en Java ?

En Java, l'objet `FileDescriptor` (dans `java.io`) encapsule cet entier OS. Plus généralement :

```java
// Ouverture d'un fichier
FileInputStream in = new FileInputStream("data.txt");
// Sous le capot : syscall open("data.txt", O_RDONLY) → fd (entier)
// L'objet FileInputStream encapsule ce fd

// Ouverture d'un socket
Socket socket = new Socket("api.example.com", 443);
// Sous le capot : syscall socket(AF_INET, SOCK_STREAM, 0) → fd (entier)
// puis connect(fd, ...) pour la connexion TCP
// L'objet Socket encapsule ce fd
```

Quand on parle de `socket.read()`, `fileInputStream.read()`, etc., on parle **in fine du même syscall noyau** : `read(fd, buffer, size)`. Juste avec un fd différent selon le type de ressource.

### 2. Les types de fd : tous unifiés derrière la même API, mais pas tous égaux

Voici les principaux types de fd qu'un processus Java peut rencontrer :

| Type de fd | Ouvert par | Latence typique de l'attente |
|---|---|---|
| **Socket réseau** | `Socket`, `ServerSocket`, `HttpClient`, JDBC drivers | ms à secondes (latence réseau) |
| **Fichier régulier** | `FileInputStream`, `FileOutputStream`, `Files.read*` | µs (cache) à ms (lecture disque) |
| **Pipe / FIFO** | `ProcessBuilder` (stdin/stdout du process enfant) | jusqu'à ce que l'autre extrémité écrive |
| **Terminal / TTY** | stdin, stdout standards, ports série | jusqu'à saisie / arrivée série |
| **Device** | accès direct via `/dev/*` (rare en Java) | très variable selon le device |

**Du point de vue de l'API syscall**, tous ces fd se manipulent **avec les mêmes appels** (`read`, `write`, `close`). C'est l'élégance d'Unix.

**Mais — c'est le point crucial — le mode "non-bloquant" et le mécanisme de notification ne fonctionnent pas de la même manière selon le type de fd.** Et c'est précisément ce qui crée l'asymétrie de comportement avec les virtual threads.

### 3. L'asymétrie cruciale : sockets vs fichiers réguliers

#### Pour les sockets, pipes, terminaux : non-bloquant parfaitement supporté

L'OS Linux fournit **deux mécanismes complémentaires** qui, **ensemble**, rendent possible l'I/O asynchrone efficace pour ces fd. Beaucoup les confondent — il est utile de bien les distinguer.

##### `O_NONBLOCK` — rend `read()` non-bloquant

**Attention au piège** : `O_NONBLOCK` n'est **pas** une fonction qui "teste si des données sont disponibles". C'est un **flag** sur le file descriptor qui change le **comportement** du syscall `read()` lui-même :

```c
// SANS O_NONBLOCK (comportement bloquant par défaut) :
int n = read(fd, buf, 1024);
// → si pas de données : le NOYAU endort le thread jusqu'à arrivée des données
// → le thread peut rester bloqué des secondes

// AVEC O_NONBLOCK (configuré une fois sur le fd) :
int n = read(fd, buf, 1024);
// → si données disponibles : n = octets lus, on les a
// → si PAS de données : n = -1, errno = EAGAIN ("would block")
//   → read() retourne IMMÉDIATEMENT, le thread n'est jamais endormi
```

Donc `O_NONBLOCK` permet effectivement de "tester" la disponibilité — mais **pas via une API de test séparée** : **en faisant un `read()` qui ne bloque jamais**. Si on lit, on a les données. Sinon, on sait tout de suite qu'il n'y a rien et on peut faire autre chose.

##### `epoll` — la notification "tu peux retenter maintenant"

`epoll` est un mécanisme **totalement distinct**, qui permet à un thread de **dormir efficacement en attendant qu'au moins un fd parmi plusieurs devienne prêt** :

```c
// Étape 1 : créer un epoll, enregistrer plusieurs fd
int ep = epoll_create1(0);
epoll_ctl(ep, EPOLL_CTL_ADD, fd1, ...);   // surveille fd1
epoll_ctl(ep, EPOLL_CTL_ADD, fd2, ...);   // surveille fd2
epoll_ctl(ep, EPOLL_CTL_ADD, fd3, ...);   // surveille fd3
// ... peut surveiller des MILLIONS de fd

// Étape 2 : attendre qu'au moins un devienne prêt
struct epoll_event events[10];
int n = epoll_wait(ep, events, 10, -1);
// → le thread DORT jusqu'à ce qu'au moins un fd enregistré ait des données
// → quand ça arrive : retourne avec la liste des fd prêts
```

`epoll` est **massivement scalable** : **un seul thread** peut dormir sur un `epoll_wait` qui surveille des **millions** de fd. C'est ce qui permet de gérer 100 000 connexions HTTP simultanées avec une poignée de threads OS.

##### Comment les deux travaillent ensemble dans la JDK

```
1. Au moment d'ouvrir un socket, la JDK le marque automatiquement O_NONBLOCK

2. Le virtual thread tente un read() — qui retourne immédiatement
   (soit des données, soit EAGAIN)

3. Si EAGAIN (pas de données pour l'instant) :
   a. Le VT enregistre son fd auprès du Poller central de la JVM
      (le Poller possède un epoll partagé pour TOUS les VTs en attente)
   b. Le VT appelle Continuation.yield() → carrier totalement libéré

4. Un thread dédié de la JVM dort en permanence sur epoll_wait,
   surveillant TOUS les fd de tous les VTs actuellement en attente

5. Quand epoll notifie qu'un fd est prêt :
   a. Le Poller identifie le VT qui attendait ce fd précis
   b. Il resoumet ce VT au scheduler des virtual threads
   c. Un carrier libre prend le VT, retente le read() (qui retournera
      les données cette fois, puisqu'on a été notifié de leur arrivée)
```

**Résumé en un slogan** :
- **`O_NONBLOCK`** = *« quand je tente un read, ne me bloque pas — dis-moi tout de suite si tu n'as rien »*
- **`epoll`** = *« réveille-moi quand n'importe quel fd parmi N devient prêt »*
- **Ensemble** = la fondation de tout I/O asynchrone moderne, et précisément ce qui permet aux virtual threads de démonter proprement leur carrier sur une I/O socket.

#### Pour les fichiers réguliers : pas de vrai non-bloquant

C'est là que ça change : **sur Linux, `O_NONBLOCK` n'a aucun effet utile sur un fichier régulier**. Quand on fait `read(file_fd, ...)` :

- Si le bloc est déjà en **cache mémoire** du noyau (très fréquent : la "page cache" stocke les fichiers récemment lus) → retour immédiat, pas de blocage notable.
- Si le bloc doit être **lu depuis le disque** (cache miss) → le syscall **bloque le thread** pendant le temps d'aller chercher (~ms sur SSD, plus sur HDD).

Et **`epoll` sur un fd de fichier régulier répond "toujours prêt"** — ce qui ne sert à rien comme notification (le noyau ne peut pas dire "il y aura des données plus tard" comme il le fait pour un socket, parce qu'avec un fichier les données sont déjà là, c'est juste qu'il faut les chercher sur le disque).

→ **Il n'existe pas de vrai mécanisme natif de non-bloquant pour les fichiers réguliers sous Linux** (avant `io_uring`, voir section 6 plus bas).

### 4. Comment la JVM compense pour le disque : le mécanisme du carrier supplémentaire

Quand un virtual thread fait `FileInputStream.read()` et que le bloc n'est pas en cache, le `read()` **bloque réellement** le carrier qui l'exécute. C'est gênant : pendant cette attente (de l'ordre de quelques millisecondes), le carrier ne peut pas servir d'autres virtual threads.

La JDK contourne ce problème avec un mécanisme appelé **`ForkJoinPool.ManagedBlocker`**, intégré au scheduler de virtual threads. Mais avant d'expliquer la mécanique, **comprenons d'abord pourquoi c'est nécessaire** — avec un scénario concret.

#### Le scénario concret

Imaginons une machine à **4 cœurs**, avec **4 carriers** par défaut (`parallelism=4`), et **1000 virtual threads** prêts à s'exécuter dans la file du scheduler. L'un d'eux (VT-42) doit lire un fichier dont le bloc n'est pas en cache.

#### Sans le mécanisme de compensation (cas hypothétique, pour comprendre le problème)

```
Carrier-1 : monte VT-42, entre dans FileInputStream.read()
            → syscall read() BLOQUE le thread Carrier-1 pendant ~5 ms
            → Carrier-1 est endormi par le noyau,
              figé en plein milieu de VT-42
            → AUCUN code Java ne tourne sur Carrier-1 pendant 5 ms

Carrier-2, 3, 4 : continuent de servir les 999 autres VTs

Bilan pendant les 5 ms :
  → Capacité de traitement effective = 3 carriers actifs (au lieu de 4)
  → Perte de débit de 25 %
```

Et si plusieurs lectures fichiers se déclenchent en parallèle (cas typique d'un endpoint qui ouvre plusieurs fichiers, ou de plusieurs requêtes simultanées qui lisent toutes des fichiers), on peut perdre **tous** ses carriers — le système se paralyse complètement.

#### Avec le mécanisme : ce que fait le carrier supplémentaire

Quand le scheduler détecte qu'un carrier va se bloquer (via `ManagedBlocker`), il **crée immédiatement un nouveau carrier** (un thread plateforme tout neuf). Ce carrier supplémentaire **fait exactement ce qu'un carrier normal fait** : il rentre dans `carrierSchedulerLoop()`, prend des virtual threads dans la file, et les exécute.

```
Carrier-1 : bloqué dans le syscall read(), reste sur VT-42
            → ne sert PAS d'autres VTs pendant les ~5 ms du read disque
            → c'est inévitable, l'OS ne le rend pas tant qu'il n'a pas
              fini de lire le bloc disque

Carrier-5 (SUPPLÉMENTAIRE, créé temporairement par le scheduler) :
            → entre dans carrierSchedulerLoop() comme n'importe quel carrier
            → prend VT-7 dans la file et l'exécute
            → quand VT-7 finit (ou yield), prend VT-8
            → puis VT-9, VT-10... exactement comme un carrier normal

Carrier-2, 3, 4 : continuent leur travail normal en parallèle

Bilan pendant les 5 ms :
  → Capacité de traitement effective = 4 carriers actifs
    (Carrier-5 a remplacé Carrier-1 dans le pool des "actifs")
  → AUCUNE perte de débit
```

**Le carrier supplémentaire n'a rien de spécial** : c'est un thread plateforme ordinaire qui exécute la même boucle scheduler que les carriers d'origine. Ce qui le rend "supplémentaire", c'est juste qu'il a été **créé en plus** du pool initial pour compenser un carrier bloqué. Il fait le travail que Carrier-1 aurait fait s'il n'avait pas été bloqué par le syscall.

#### Le déroulé complet, schématisé

```
ÉTAPE 1 — Le carrier signale qu'il va se bloquer
┌──────────────────────────────────────────────────────────────────┐
│ Carrier-1 est sur le point d'exécuter read() — un appel bloquant │
│ natif. Il signale au scheduler via ManagedBlocker :               │
│   "je vais faire un blocage natif, ne te repose pas sur moi"     │
│                                                                    │
│ Le scheduler répond : "ok, je crée Carrier-5 en compensation,    │
│ pour ne pas perdre de parallélisme pendant ce temps".            │
└──────────────────────────────────────────────────────────────────┘
                            ↓
ÉTAPE 2 — Le carrier original entre dans le syscall, le supplémentaire
          prend la relève
┌──────────────────────────────────────────────────────────────────┐
│ Carrier-1 : entre dans read() → endormi par le noyau pendant ~5ms│
│             monopolise VT-42, qui attend le retour du syscall    │
│                                                                    │
│ Carrier-5 : rentre dans carrierSchedulerLoop()                    │
│             → prend VT-7, l'exécute jusqu'à ce qu'il yield       │
│             → prend VT-8, l'exécute, etc.                         │
│             → fait exactement le travail qu'un carrier fait      │
│                                                                    │
│ Carrier-2, 3, 4 : continuent leur travail normal                  │
│                                                                    │
│ → Système au plein régime : 4 carriers actifs en permanence       │
└──────────────────────────────────────────────────────────────────┘
                            ↓
ÉTAPE 3 — Le read disque finit, le carrier original reprend
┌──────────────────────────────────────────────────────────────────┐
│ read() retourne avec les données du fichier                       │
│ Carrier-1 se réveille, finit l'exécution de VT-42                 │
│ Carrier-1 retourne dans carrierSchedulerLoop(), redevient         │
│ disponible pour prendre d'autres VTs                              │
│                                                                    │
│ À cet instant, le pool a temporairement 5 carriers actifs.        │
│ Le scheduler peut alors :                                         │
│  • soit GARDER Carrier-5 quelques temps en réserve, au cas où    │
│    une autre compensation soit bientôt nécessaire                 │
│  • soit le RÉDUIRE (laisser Carrier-5 mourir) si la charge baisse │
└──────────────────────────────────────────────────────────────────┘
```

C'est exactement ce qui justifie la valeur par défaut `maxPoolSize=256` (très supérieure à `parallelism=nb_cœurs`) : permettre au pool de carriers de **gonfler temporairement** pendant des pics de blocages natifs, sans pour autant maintenir un pool énorme en permanence.

#### Tableau récapitulatif du mécanisme

| | Sans carrier supplémentaire | Avec carrier supplémentaire |
|---|---|---|
| Comportement du carrier bloqué | Reste bloqué ~5 ms | Reste bloqué ~5 ms (inévitable) |
| Capacité effective pendant l'attente | -1 carrier (perte de débit) | Capacité maintenue (le supplémentaire compense) |
| Autres VTs en attente | Doivent patienter un carrier libre | Servis normalement par le supplémentaire |
| Coût | Aucun, mais perte de débit | 1 thread OS supplémentaire, éphémère |
| Tenue face à des blocages parallèles | Le système peut se paralyser | Le pool gonfle au besoin (jusqu'à `maxPoolSize`) |

#### En une phrase

> **Le carrier supplémentaire est un carrier ordinaire, créé temporairement par le scheduler pour faire le travail que le carrier bloqué aurait fait pendant qu'il est immobilisé dans un syscall.** Sa seule particularité : il n'existait pas dans le pool avant l'incident, et il pourra être recyclé après. Il prend des virtual threads dans la file et les exécute exactement comme n'importe quel carrier.

#### Sous lectures fichiers parallèles : le pool peut gonfler bien au-delà du double

Le mécanisme de compensation est élégant pour un blocage isolé. Mais en cas de **plusieurs lectures fichiers en parallèle**, il peut faire **gonfler le pool très rapidement**. C'est exactement pour ça que `maxPoolSize=256` est si haut par rapport à `parallelism` (typiquement 4-16).

##### Scénario d'escalade

Machine **4 cœurs**, vague de requêtes simultanées qui lisent toutes des fichiers (export PDF, lecture de templates, lecture de configuration…) :

```
T=0ms  : 4 requêtes simultanées arrivent
         Carrier-1, 2, 3, 4 : exécutent VT-1, VT-2, VT-3, VT-4

T=2ms  : Les 4 VTs atteignent un FileInputStream.read() avec cache miss
         Les 4 carriers signalent ManagedBlocker
         → Le scheduler crée Carrier-5, 6, 7, 8 en compensation
         → Pool total : 8 carriers (4 bloqués + 4 actifs)

T=3ms  : 4 nouvelles requêtes arrivent, prises par Carrier-5, 6, 7, 8
         Si ces nouveaux VTs lisent eux aussi des fichiers...
         → 4 nouveaux blocages, 4 nouveaux carriers Carrier-9 à 12 créés
         → Pool total : 12 carriers (8 bloqués + 4 actifs)

T=4ms  : Encore 4 requêtes lisant des fichiers...
         → Carrier-13 à 16 créés
         → Pool total : 16 carriers (12 bloqués + 4 actifs)

... et ainsi de suite, tant que des blocages natifs arrivent
    et qu'on n'a pas atteint maxPoolSize=256
```

##### Le coût mémoire à connaître

Chaque carrier reste un **thread plateforme** avec sa pile native (~1 Mo) :

| Nombre de carriers actifs | Mémoire de piles utilisée |
|---|---|
| 4 (cas nominal sur 4 cœurs) | ~4 Mo |
| 16 (compensation modérée) | ~16 Mo |
| 64 (gros pic de blocages) | ~64 Mo |
| 256 (plafond `maxPoolSize`) | **~256 Mo** |

**Acceptable** pour la plupart des serveurs (un container Spring Boot moderne fait souvent 1-2 Go de heap), mais **pas négligeable** dans un environnement contraint (microservice 256 Mo, lambda, etc.).

##### Que se passe-t-il à saturation ?

Si tu pousses tellement de blocages natifs que le pool atteint le plafond de 256 carriers, **les nouveaux blocages doivent attendre** qu'un carrier compensateur se libère. C'est le moment où la dégradation devient visible : les VTs s'accumulent dans la file, le débit chute.

Dans une application web typique c'est très rare — il faudrait soit massivement de file I/O en parallèle (peu fréquent en pratique), soit beaucoup de pinning JNI/FFM. Mais si tu rencontres ce cas, le levier est :

```bash
-Djdk.virtualThreadScheduler.maxPoolSize=512
```

#### Comment le pool reprend sa taille normale : décroissance par idle timeout

Question naturelle : une fois le pic passé, le pool reste-t-il gonflé pour toujours ? **Non.** Il revient progressivement à sa taille de base — qui est précisément **`parallelism` = nombre de cœurs (ou processeurs logiques avec hyperthreading) par défaut**.

##### Pas de carrier "marqué temporaire"

D'abord, un point crucial : **le scheduler ne distingue PAS les carriers "originaux" des "supplémentaires"**. Une fois qu'un carrier supplémentaire est créé, il est **indistinguable** des autres :

- Pas de flag "temporaire"
- Pas de priorité de mort
- Pas d'ordre LIFO ou FIFO de suppression

Quand Carrier-1 sort enfin de son syscall, on a 5 carriers tous équivalents (1, 2, 3, 4, 5). Tous prêts à prendre des VTs dans la file. **Carrier-5 ne reçoit aucune obligation de "finir d'abord"** — il continue exactement comme s'il avait toujours été là.

##### Le mécanisme d'idle timeout

La décroissance du pool se fait **passivement**, via un mécanisme de **timeout d'inactivité** du `ForkJoinPool` sous-jacent :

```
Quand un carrier devient idle (file vide, rien à exécuter) :
  1. il attend qu'un VT arrive dans la file pendant une certaine durée
  2. si rien n'arrive pendant ce délai (idle timeout) :
       SI le pool a actuellement PLUS de carriers que `parallelism`
         → le carrier TERMINE
           (le thread plateforme s'arrête, sa pile native est libérée)
       SINON (pool déjà à la taille minimale = parallelism)
         → le carrier reste, en attente passive
```

**Trois propriétés importantes** :

1. **C'est n'importe quel carrier qui meurt**, pas spécifiquement les supplémentaires. Ça peut être Carrier-5 (le supplémentaire) qui meurt en premier, ou tout aussi bien Carrier-3 (un original) si c'est lui qui est resté inactif le plus longtemps.

2. **Le pool ne descend jamais en dessous de `parallelism`**. C'est le **plancher** maintenu : autant de carriers que de cœurs logiques. Sous charge faible, on a exactement `parallelism` carriers qui dorment légèrement en attendant des VTs.

3. **Le délai d'idle timeout est de l'ordre de quelques dizaines de secondes** (implémentation-dépendante dans la JVM). La décroissance n'est donc pas instantanée — c'est volontaire, pour absorber les pics répétés sans avoir à recréer/détruire des threads à chaque vague.

##### Le cycle de vie complet du pool de carriers

```
┌──────────────────────────────────────────────────────────────────┐
│ STEADY STATE (charge nominale, peu de blocages natifs)            │
│   Taille du pool = `parallelism` = nb cœurs logiques              │
│   Exemple : 4 carriers en idle léger sur un quad-core             │
└────────────────────────────┬─────────────────────────────────────┘
                             │
                             │ ↘ pic de blocages natifs
                             │   (lectures fichiers parallèles,
                             │    JNI bloquant, etc.)
                             ▼
┌──────────────────────────────────────────────────────────────────┐
│ COMPENSATION                                                       │
│   Le scheduler crée des carriers en plus pour ne pas perdre        │
│   de parallélisme effectif                                         │
│   Le pool monte jusqu'à `maxPoolSize` (256) si nécessaire          │
│   Exemple : 16-32 carriers le temps du pic                         │
└────────────────────────────┬─────────────────────────────────────┘
                             │
                             │ ↘ pic passé, blocages se résorbent
                             ▼
┌──────────────────────────────────────────────────────────────────┐
│ DÉCROISSANCE PASSIVE (idle timeout)                                │
│   Les carriers excédentaires deviennent idle                        │
│   Un par un, ils dépassent le délai d'idle timeout et terminent    │
│   Décroissance progressive sur quelques minutes                    │
└────────────────────────────┬─────────────────────────────────────┘
                             │
                             │ ↘ retour à l'état nominal
                             ▼
┌──────────────────────────────────────────────────────────────────┐
│ STEADY STATE (de nouveau)                                          │
│   Taille du pool = `parallelism`                                  │
└──────────────────────────────────────────────────────────────────┘
```

##### Tableau de synthèse sur le cycle de vie

| Question | Réponse |
|---|---|
| Quelle est la taille minimale du pool ? | `parallelism` = **nb de cœurs logiques** (8 typiquement sur un quad-core SMT) |
| Quelle est la taille maximale ? | `maxPoolSize` = 256 par défaut |
| Le pool peut-il descendre sous `parallelism` ? | **Non** — c'est le plancher maintenu |
| Carrier supplémentaire vs original : différence de traitement ? | **Aucune.** Indistinguables une fois créés |
| Qui choisit quel carrier meurt ? | Aucun choix actif : celui qui idle le plus longtemps |
| À quelle vitesse le pool reprend sa taille normale ? | Quelques dizaines de secondes par carrier inactif |

##### Pourquoi ce design passif (et pas un "tueur actif" qui élimine les supplémentaires dès la fin du blocage)

- **Réactivité aux pics répétés** : si une nouvelle vague de blocages arrive 5 secondes après la première, les carriers supplémentaires créés à la première vague sont **encore là** — pas besoin de les recréer. Économie de coûts de création.
- **Simplicité du modèle** : tous les carriers sont équivalents, pas de logique de classification à maintenir dans le scheduler.
- **Amortissement** : créer un thread plateforme coûte ~quelques ms ; garder un carrier en réserve quelques secondes amortit ce coût sur les pics suivants.

L'inconvénient : on garde temporairement plus de threads OS que strictement nécessaire. Compromis acceptable, **borné par `maxPoolSize`**, et qui **se résorbe naturellement** en quelques minutes après le pic.

#### Pourquoi pas la compensation pour tout (sockets, DB, API REST) ?

Une question naturelle après tout ça : **pourquoi la JDK ne se contente-t-elle pas de compenser tous les blocages**, y compris les sockets de base de données ou d'API REST ? Ce serait plus simple, pas besoin d'avoir réécrit les bibliothèques d'I/O en non-bloquant.

La réponse, donnée explicitement par les spécifications officielles : **la compensation ne passe pas à l'échelle**. Citation directe de JEP 491 :

> « *Increasing parallelism would help with some cases, but it does not scale. The maximum number of platform threads available to the scheduler is limited, with a default limit of 256 threads.* »
> — [JEP 491](https://openjdk.org/jeps/491)

Autrement dit : la compensation fonctionne bien pour gérer **quelques dizaines à centaines de blocages parallèles**, mais elle est **inutilisable pour les centaines de milliers de connexions concurrentes** que doit gérer une application web moderne.

##### Deux mécanismes très différents

La JDK dispose de **deux mécanismes** pour gérer un blocage d'un virtual thread, et leurs coûts sont radicalement différents :

| | **YIELD** (`Continuation.yield`) | **COMPENSATION** (`ManagedBlocker`) |
|---|---|---|
| Ce qui se passe | La pile du VT est sauvegardée sur le heap, le carrier est libéré et part exécuter d'autres VTs | Un nouveau thread plateforme est créé pour compenser le carrier bloqué |
| Coût mémoire | Faible (stockage compact de la pile sauvegardée sur le heap) | Élevé (~1 Mo par carrier supplémentaire, plus structures noyau) |
| Coût CPU | Faible (copie de pile + manipulation SP/PC) | Élevé (création d'un thread OS, allocation de pile, registration noyau) |
| Passe l'échelle à | Des **millions** de blocages simultanés | Plafonné par `maxPoolSize=256` par défaut |
| Coopération nécessaire | OUI — la bibliothèque d'I/O doit être conçue pour appeler `yield` au point de blocage | NON — fonctionne pour n'importe quel blocage natif, même sans réécriture |

##### La règle officielle : « yield where possible, compensate as fallback »

JEP 444 explique cette stratégie sans détour :

> « *The vast majority of blocking operations in the JDK will unmount the virtual thread, freeing its carrier and the underlying OS thread to take on new work. However, some blocking operations in the JDK do not unmount the virtual thread, and thus block both its carrier and the underlying OS thread. This is because of limitations at either the OS level (e.g., many filesystem operations) or the JDK level (e.g., Object.wait()). The implementations of these blocking operations compensate for the capture of the OS thread by temporarily expanding the parallelism of the scheduler.* »
> — [JEP 444](https://openjdk.org/jeps/444)

Traduction : la JDK **préfère toujours le yield**. Elle ne tombe sur la compensation **que quand le yield est impossible** (limitations OS ou JDK).

##### Quel mécanisme est utilisé pour quelle opération ?

Sur la base des spécifications officielles :

| Opération | Mécanisme | Source officielle |
|---|---|---|
| `Socket.read()`, `Socket.write()`, `HttpClient`, JDBC TCP | **Yield** | JEP 353 (réécriture des sockets en non-bloquant pour préparer Loom) |
| `FileInputStream.read()`, `FileOutputStream.write()`, opérations synchrones sur fichiers | **Compensation** | JEP 444 (« many filesystem operations ») |
| `Object.wait()` | **Compensation** | JEP 444 (« JDK level limitations »), JEP 491 |
| `Thread.sleep()` | **Yield** | JEP 444 |
| `ReentrantLock`, `Semaphore`, `BlockingQueue`… | **Yield** | JEP 444 (intégration Loom dans `java.util.concurrent`) |
| `synchronized` (JDK 21–23) | **Pinning** (ni yield ni compensation) | JEP 444 (limitation initiale) |
| `synchronized` (JDK 24+) | **Yield** | JEP 491 |
| JNI / FFM bloquant | **Pinning** (ni yield ni compensation) | JEP 444 (limitation native) |

> 📌 Note historique : **JEP 353** (« Reimplement the Legacy Socket API »), livrée dès **JDK 13**, n'avait pas pour seul but de moderniser le code de `java.net.Socket`. Sa raison d'être profonde est annoncée explicitement : « *The new implementation will be easy to adapt to work with user-mode threads, a.k.a. fibers, currently being explored in Project Loom.* » C'est cette réécriture, six ans avant la livraison de virtual threads, qui a permis aux sockets de coopérer avec le mécanisme de yield.

##### Exemple concret — pourquoi la compensation seule ne suffirait pas

Imaginons une application Spring Boot qui gère **100 000 requêtes HTTP simultanées**, chaque requête attendant la réponse d'une base de données ou d'une API externe (socket TCP). C'est un volume réaliste pour une appli web sous charge.

**Avec yield (réalité actuelle de la JDK depuis JDK 21)** :

```
100 000 virtual threads en attente sur des sockets
  → tous démontés (yield)
  → 100 000 piles sauvegardées sur le heap (stockage compact)
  → ~12 carriers continuent de tourner (= nombre de cœurs typique)
  
Pool de threads plateforme : ~12 (taille `parallelism`)
Coût mémoire : modéré (piles sauvegardées sur le heap)
```

**Avec compensation seule (cas hypothétique, sans yield)** :

```
100 000 virtual threads en attente sur des sockets
  → chacun bloque son carrier dans le syscall
  → pour ne pas perdre de parallélisme : un compensateur par blocage

Si on respectait maxPoolSize=256 :
  → seulement 256 compensateurs peuvent être créés
  → les 99 744 autres VTs doivent attendre qu'un compensateur se libère
  → le débit s'effondre

Si on poussait maxPoolSize à 100 000 :
  → 100 000 threads plateforme créés
  → ~100 Go de piles natives (1 Mo × 100 000)
  → OOM immédiat sur n'importe quelle machine
```

C'est exactement la limite officiellement identifiée dans JEP 491 :

> « *If many virtual threads were to block inside a synchronized method then no value of parallelism would help.* »

La compensation est un **mécanisme de secours** pour les cas où le yield est impossible, **pas une solution générale**. Le volume parallèle massif que virtual threads doit gérer (caractéristique de toute application web moderne) n'est viable **que parce que la JDK a fait l'effort de réécrire les bibliothèques de sockets en non-bloquant** (JEP 353), permettant le yield au lieu de la compensation.

##### La cascade de fallbacks

Quand un virtual thread se bloque, la JDK essaie dans cet ordre :

```
1. YIELD POSSIBLE ?
   (sockets, pipes, locks Java, Thread.sleep, etc.)
   ✅ OUI → yield → carrier libéré
   Coût : faible
   Compatible avec des millions de VTs simultanés
                            ↓ NON
2. COMPENSATION POSSIBLE via ManagedBlocker ?
   (fichiers réguliers, Object.wait)
   ✅ OUI → compensation → nouveau carrier créé
   Coût : élevé, viable pour quelques dizaines/centaines simultanés
   Plafond `maxPoolSize=256` par défaut
                            ↓ NON
3. PINNING (dernier recours)
   (synchronized pre-JDK 24, JNI/FFM bloquant)
   ❌ Le carrier est immobilisé, aucun mécanisme de remplacement
   Coût : potentiellement catastrophique sous charge
```

C'est cette **cascade hiérarchisée** qui rend le système robuste : on prend la solution la plus efficace possible compte tenu de ce que l'OS et le code permettent.

##### En une phrase

> **La JDK utilise le yield là où c'est possible (sockets, locks Java, sleep) et la compensation seulement là où l'OS ou la JDK ne permettent pas le yield (file I/O, Object.wait). Le choix n'est pas arbitraire : la compensation, bornée à 256 carriers par défaut, ne peut pas absorber les centaines de milliers de blocages simultanés que virtual threads doit gérer. C'est pour ça que la réécriture des sockets en non-bloquant (JEP 353, JDK 13) était une condition de viabilité de Loom — et c'est ce qui rend les virtual threads massivement scalables pour les applications web modernes.**

#### Le résultat global pour ton application

- **Du point de vue applicatif** : tout marche normalement, le code ne voit aucune différence. La méthode `read()` a juste pris du temps comme elle l'aurait fait avec un thread classique.
- **Du point de vue système** : on a réellement utilisé **un thread OS supplémentaire** pendant chaque attente disque. C'est moins efficace qu'avec les sockets (où le carrier est complètement libéré sans aucun thread supplémentaire), mais reste très loin d'être catastrophique. Le pool de carriers est conçu pour absorber ce surcoût, gonfler temporairement jusqu'à `maxPoolSize`, et redescendre à `parallelism` une fois le pic passé.

### 5. Tableau comparatif final

| | Sockets / pipes / terminaux | Fichiers réguliers |
|---|---|---|
| Mode non-bloquant côté OS | ✅ `O_NONBLOCK` efficace | ❌ Sans effet utile |
| Notification de disponibilité | ✅ `epoll` / `kqueue` / `IOCP` | ❌ Toujours "prêt" (faux positif) |
| Comportement du virtual thread | Démontage net, carrier 100 % libéré | Démontage + carrier compensateur |
| Coût pendant l'attente | ~0 thread OS bloqué | 1 thread OS bloqué (le carrier compensé) |
| Scalabilité maximale | Millions de VTs concurrents | Limitée par `maxPoolSize` du pool |
| Latence typique | ms à secondes (réseau) | µs (cache) à ms (disque) |

### 6. L'avenir : `io_uring`

Linux a introduit en 2019 (kernel 5.1) un mécanisme moderne appelé **`io_uring`**. Contrairement à `epoll` (qui ne sait notifier que les sockets et pipes), `io_uring` offre un véritable **mode asynchrone universel** :

- **Toutes** les opérations d'I/O — y compris fichiers, disques, NVMe — peuvent être soumises de manière non-bloquante.
- Le programme dépose ses requêtes dans une queue partagée avec le noyau, qui les exécute en arrière-plan et place les résultats dans une autre queue.
- Aucun thread n'a besoin d'attendre dans un syscall — l'attente devient purement applicative.

**État dans la JDK** : `io_uring` n'est **pas encore utilisé par défaut** dans la JDK 25. Des prototypes existent, et certains frameworks de bas niveau (comme Netty) l'utilisent déjà directement. À terme, quand la JDK adoptera `io_uring`, **la distinction socket / fichier dans le comportement des virtual threads devrait s'estomper** — toutes les I/O bénéficieront du démontage complet.

### 7. Conséquence pratique pour ton code Spring Boot

Aujourd'hui (JDK 25), avec virtual threads activés :

| Type d'I/O dans ton code | Gain avec virtual threads |
|---|---|
| Appel REST à une API externe (réseau) | ✅ **Maximal** — carrier totalement libéré |
| Requête JDBC à la base (réseau TCP) | ✅ **Maximal** |
| Appel HTTP à un microservice | ✅ **Maximal** |
| `Files.readAllBytes(...)` / `FileInputStream` (disque) | ⚠️ **Bon** — carrier compensateur temporaire |
| `Thread.sleep`, locks `java.util.concurrent` | ✅ **Maximal** (gérés par la JDK) |
| Pipe / FIFO | ✅ **Maximal** |
| Code `synchronized` autour de I/O | ⚠️ **Pinning en JDK 21–23** / ✅ **Géré nativement (yield) en JDK 24+** (JEP 491) |
| JNI/FFM bloquant | ❌ **Pinning** (cas résiduel non résolu par JEP 491) |

Pour la grande majorité des applications web modernes — qui passent leur temps à dialoguer avec d'autres services par **réseau** (base de données, APIs externes, queues de messages) — les virtual threads donnent **le maximum**. Les I/O disque, bien que gérées légèrement moins efficacement à cause du carrier compensateur, restent bien servies grâce au mécanisme `ManagedBlocker`.

### 8. Le résumé en une phrase

> **L'abstraction `file descriptor` d'Unix unifie l'API de toutes les I/O (sockets, fichiers, pipes…), mais l'implémentation OS de la "non-bloquance" diverge selon le type de fd. Les virtual threads tirent un gain maximal là où l'OS supporte vraiment le non-bloquant (sockets, pipes, terminaux), et utilisent un mécanisme de compensation (carrier supplémentaire) là où il ne le supporte pas vraiment (fichiers réguliers). Le résultat : virtual threads est massivement bénéfique pour la quasi-totalité du code applicatif moderne, avec un effet maximal sur les I/O réseau qui dominent les applications web.**

---

## Annexe — Anatomie précise : où vit chaque structure et comment elles se lient

> Cette section creuse **où, physiquement, vivent les structures** d'un thread Java — à la fois pour les threads plateforme et pour les virtual threads. C'est essentiel pour comprendre **pourquoi** un VT est si léger et **pourquoi** le mount/unmount est si peu coûteux. Tout ce qui suit est vérifié dans le code source officiel d'OpenJDK 21.

> 📌 **Note importante** : on va descendre dans des détails d'implémentation HotSpot. Les **noms de classes Java publiques** (`Thread`, `VirtualThread`) et leur comportement sont garantis par la spécification (JEP 444, Java SE). Les **noms de champs internes** (`eetop`, `carrierThread`, `cont`) sont visibles dans le code source mais sont des détails d'implémentation OpenJDK — ils peuvent différer dans d'autres JVM (Eclipse OpenJ9, Azul Prime…). Le **modèle conceptuel** à 3 couches, lui, est universel.

### Trois couches pour un thread plateforme

Un thread plateforme classique est en fait **trois structures empilées** qui vivent dans trois espaces mémoire différents :

```
┌──────────────────────────────────────────────────────────────────┐
│ COUCHE 1 — Java (sur le heap géré par la JVM)                     │
│                                                                    │
│   Thread thread = new Thread(() -> { ... });                       │
│                                                                    │
│   ┌─────────────────────────────────┐                              │
│   │ java.lang.Thread (objet Java)   │                              │
│   │  • name, priority, id, state... │                              │
│   │  • eetop : long ◄── pointeur natif vers la couche 2 (en C++)   │
│   │  • parkBlocker, interrupted...  │                              │
│   └─────────────────────────────────┘                              │
└───────────────────────┬───────────────────────────────────────────┘
                        │ champ eetop = adresse mémoire du JavaThread*
                        ▼
┌──────────────────────────────────────────────────────────────────┐
│ COUCHE 2 — HotSpot C++ (bookkeeping interne de la JVM)            │
│   Code source : src/hotspot/share/runtime/javaThread.hpp           │
│                                                                    │
│   ┌─────────────────────────────────┐                              │
│   │ class JavaThread : public Thread │                             │
│   │  • OopHandle _threadObj          │◄── ref. vers la couche 1    │
│   │  • OSThread* _osthread           │──┐                          │
│   │  • _stack_base, _stack_size      │  │                          │
│   │  • interpreter state, JNI env... │  │                          │
│   │  • Continuation* (utilisé pour   │  │                          │
│   │    porter un VT, voir plus bas)  │  │                          │
│   └─────────────────────────────────┘  │                           │
│                                          ▼                          │
│   ┌──────────────────────────────────┐                              │
│   │ class OSThread                   │                              │
│   │  • _thread_id : pthread_t        │                              │
│   │    (l'identifiant POSIX)         │                              │
│   │  • état (RUNNABLE, SLEEPING…)    │                              │
│   └──────────────────┬───────────────┘                              │
└────────────────────┼─────────────────────────────────────────────┘
                       │ pthread_t : appels système (pthread_kill, etc.)
                       ▼
┌──────────────────────────────────────────────────────────────────┐
│ COUCHE 3 — Kernel Linux                                            │
│                                                                    │
│   ┌─────────────────────────────────┐                              │
│   │ task_struct                     │                              │
│   │  (la "vraie" entité gérée       │                              │
│   │   par le noyau)                 │                              │
│   │  • PID, état, priorité           │                              │
│   │  • registres CPU sauvegardés     │                              │
│   │  • pointeur vers la pile native  │ ─► Pile native ~1 Mo (mmap)  │
│   │  • file d'attente noyau…         │                              │
│   └─────────────────────────────────┘                              │
│                ▲                                                    │
│                │ le scheduler du noyau l'assigne à un CPU           │
│                ▼                                                    │
│           ┌─────────┐                                               │
│           │   CPU   │  ← l'unique acteur qui exécute                │
│           └─────────┘                                               │
└──────────────────────────────────────────────────────────────────┘
```

### Le lien entre les couches — vérifié dans le code source

#### Couche 1 → Couche 2 : le champ `eetop`

Extrait littéral de [`src/java.base/share/classes/java/lang/Thread.java`](https://github.com/openjdk/jdk21/blob/master/src/java.base/share/classes/java/lang/Thread.java) (OpenJDK 21) :

```java
/*
 * Reserved for exclusive use by the JVM. Cannot be moved to the FieldHolder
 * as it needs to be set by the VM for JNI attaching threads, before executing
 * the constructor that will create the FieldHolder. The historically named
 * `eetop` holds the address of the underlying VM JavaThread, and is set to
 * non-zero when the thread is started, and reset to zero when the thread
 * terminates.
 */
private long eetop;
```

> 📌 **Précision** : `eetop` est un `long` Java qui **contient l'adresse mémoire** de l'objet C++ `JavaThread`. Java n'a pas de type pointeur, donc on stocke l'adresse comme un entier 64 bits. C'est un "pointeur natif déguisé".

#### Couche 2 → Couche 2 (interne) : `JavaThread._osthread` et `_threadObj`

Extrait simplifié de [`src/hotspot/share/runtime/javaThread.hpp`](https://github.com/openjdk/jdk21/blob/master/src/hotspot/share/runtime/javaThread.hpp) :

```cpp
class JavaThread: public Thread {
  // ...
  OopHandle    _threadObj;    // The Java level thread object (pointe vers couche 1)
  OSThread*    _osthread;     // pointe vers la couche 2bis (OSThread)
  // ...
};
```

#### Couche 2 → Couche 3 : `OSThread._thread_id` = pthread_t

L'`OSThread` contient l'identifiant POSIX (`pthread_t` sur Linux). C'est cet identifiant qu'on utilise pour les appels système (`pthread_kill`, `pthread_join`, etc.), et qui pointe en interne vers la `task_struct` du noyau.

> **Source officielle** (HotSpot Runtime Overview, OpenJDK) :
> *« The C++ JavaThread class is used for bookkeeping inside HotSpot; it associates a low level thread with a Java Thread object. »*

### Et le virtual thread, dans tout ça ?

C'est là que ça change radicalement. **Un virtual thread n'a QUE la couche 1** — il vit exclusivement sur le heap Java.

```
┌──────────────────────────────────────────────────────────────────┐
│ COUCHE 1 — Java (sur le heap)                                     │
│                                                                    │
│   ┌─────────────────────────────────────────────────┐              │
│   │ VirtualThread (extends BaseVirtualThread        │              │
│   │                extends Thread)                  │              │
│   │  • name, id, state...                            │              │
│   │  • scheduler : Executor (le ForkJoinPool)        │              │
│   │  • cont : Continuation ◄────── stack chunks      │              │
│   │  • runContinuation : Runnable                    │              │
│   │  • carrierThread : Thread (volatile)             │              │
│   │    └─ null quand DÉMONTÉ                         │              │
│   │    └─ pointe vers le carrier quand MONTÉ         │              │
│   └─────────────────────────────────────────────────┘              │
│                                                                    │
│   ┌─────────────────────────────────────────────────┐              │
│   │ Continuation (objet Java sur le heap)            │              │
│   │  • stack chunks (les frames sauvegardés          │              │
│   │    quand le VT est démonté)                      │              │
│   │  • PC, SP virtuels                               │              │
│   └─────────────────────────────────────────────────┘              │
│                                                                    │
│   ⚠️ COUCHES 2 et 3 : N'EXISTENT PAS pour le VT lui-même.          │
│       Pas de JavaThread C++, pas d'OSThread, pas de task_struct.   │
└──────────────────────────────────────────────────────────────────┘
```

#### Code source réel du VirtualThread (extrait simplifié)

Extrait littéral de [`src/java.base/share/classes/java/lang/VirtualThread.java`](https://github.com/openjdk/jdk21/blob/master/src/java.base/share/classes/java/lang/VirtualThread.java) :

```java
final class VirtualThread extends BaseVirtualThread {
    private static final ForkJoinPool DEFAULT_SCHEDULER = createDefaultScheduler();
    
    // scheduler and continuation
    private final Executor scheduler;
    private final Continuation cont;
    private final Runnable runContinuation;
    
    // virtual thread state, accessed by VM
    private volatile int state;
    
    // le carrier sur lequel le VT est monté (null si démonté)
    private volatile Thread carrierThread;
    
    // ... autres champs : termination, parkPermit, etc.
}
```

Tout est là, sur le heap, comme n'importe quel objet Java.

> 📌 **Distinction sémantique importante** : `Continuation` et `stack chunks` ne sont pas la même chose.
> - La **`Continuation`** est l'**objet Java** qui encapsule le **mécanisme de contrôle** : le point de reprise, l'API `yield()`/`run()`, et la référence vers les frames.
> - Les **`stack chunks`** sont les **morceaux de mémoire** sur le heap où les frames de la pile (variables locales, return addresses) sont **physiquement sérialisées** quand le VT est démonté.
>
> Image : pense à la `Continuation` comme la **boîte de rangement** (avec son étiquette « ouvrir à l'étape X »), et aux `stack chunks` comme les **vêtements compressés sous vide** qu'on met à l'intérieur pour gagner de la place. La boîte gère le « comment reprendre », les chunks portent le « contenu » de la pile.

### Comment le lien se fait quand un VT est exécuté

Quand le scheduler de la JVM monte VT-A sur Carrier-3, voici exactement ce qui se passe :

```
ÉTAPE 1 — État initial (VT-A démonté, sur le heap)

  Côté Java (heap) :                   Côté HotSpot C++          Côté Kernel
  ────────────────────                 ──────────────────         ───────────
  
  VirtualThread VT-A
  ┌──────────────────────┐
  │ carrierThread = null │
  │ cont → Continuation   │
  │   ├ stack chunks      │             (Carrier-3 existe          (task_struct
  │   │  (frames           │              déjà comme thread        de Carrier-3
  │   │   sauvegardées)   │              plateforme classique,     existe, mais
  │   ├ PC virtuel        │              avec ses 3 couches        sa pile native
  │   └ SP virtuel        │              complètes)                est libre)
  └──────────────────────┘

ÉTAPE 2 — Mount : VT-A est monté sur Carrier-3

  1. VT-A.carrierThread = Carrier-3                  (lien côté Java établi)
  2. Le JavaThread C++ de Carrier-3 reçoit en        (lien côté C++ établi)
     interne une référence vers VT-A
  3. Les frames de la Continuation de VT-A sont
     COPIÉS depuis le heap vers la pile native       (couches 2-3 du carrier
     de Carrier-3                                     servent VT-A maintenant)
  4. Le PC et le SP du CPU sont configurés (via
     le JavaThread C++ → OSThread → task_struct)
     pour reprendre à la bonne instruction
  5. Le CPU exécute le code de VT-A, en utilisant
     la pile native de Carrier-3 qui contient les
     frames de VT-A

ÉTAPE 3 — Pendant l'exécution : qui voit quoi ?

  • Côté noyau Linux : il voit task_struct(Carrier-3) qui tourne sur un CPU.
    Le noyau ne sait RIEN de VT-A. Il croit que c'est juste Carrier-3 qui
    exécute du code Java.
  
  • Côté HotSpot C++ : il sait que JavaThread(Carrier-3) "porte"
    actuellement VT-A. C'est lui qui gère la correspondance.
  
  • Côté Java : VT-A est "RUNNING", son carrierThread pointe vers Carrier-3.

ÉTAPE 4 — Unmount : VT-A se met en attente (par exemple sur une I/O)

  1. La JVM EXTRAIT les frames de VT-A de la pile native de Carrier-3
     → les recopie vers la Continuation de VT-A (sur le heap, en stack chunks)
  2. Le PC, SP et registres du CPU sont sauvegardés dans VT-A.cont
  3. VT-A.carrierThread = null                       (lien côté Java rompu)
  4. Le JavaThread C++ de Carrier-3 oublie VT-A      (lien côté C++ rompu)
  5. Carrier-3 redevient libre — le scheduler peut y monter un autre VT
  6. Le noyau, lui, voit toujours Carrier-3 tourner — il ne sait toujours
     pas qu'un changement de "tâche logique" a eu lieu
```

> **Le point crucial** : aux étapes 4-5, **les couches 2 et 3 de Carrier-3 ne changent pas du tout**. Pas de création/destruction de thread plateforme, pas de context switch noyau pour passer "de VT-A à VT-B" (le noyau ne sait même pas qu'il y a deux VTs en jeu).
>
> Cela ne veut pas dire que tout se fait **sans aucun appel système** : l'I/O réseau elle-même s'appuie bien sur des mécanismes OS comme `epoll`/`kqueue`/IOCP pour être notifiée quand les données arrivent. Le point clé est plus précis : **le carrier n'est pas immobilisé pendant toute la durée de l'attente**. La JVM peut le rendre disponible immédiatement et reprendre le virtual thread quand l'I/O est prête. Le gain pratique est généralement **substantiel** par rapport à la création/gestion d'un grand nombre de threads plateforme — l'ordre de grandeur exact dépend du workload, de la JVM, de l'OS et de la profondeur de pile.

### Le tableau récapitulatif des coûts

| | Thread plateforme | Virtual thread |
|---|---|---|
| Couche 1 — objet Java (heap) | ✅ Présente (~quelques Ko) | ✅ Présente (~quelques Ko) |
| Couche 2 — JavaThread + OSThread (interne HotSpot) | ✅ Présente (~quelques Ko) | ❌ Aucune (en propre) |
| Couche 3 — task_struct + pile native (noyau) | ✅ Présente | ❌ Aucune (en propre) |
| Taille de pile native | **Ordre de grandeur ~1 Mo**, configurable via `-Xss`, dépend de la JVM, de l'OS et de l'architecture | n/a (pas de pile native dédiée) |
| Stack chunks (heap) pour la pile virtuelle | — (n/a) | ✅ Croît à la demande, peu de mémoire initialement |
| **Coût mémoire par thread** | **Ordre de grandeur du Mo** (dominé par la pile native) | **Beaucoup plus léger** — quelques Ko à quelques dizaines de Ko selon la profondeur de pile et les objets référencés |
| **Combien peut-on en créer ?** | Limité par OS et RAM (typiquement quelques milliers) | **Beaucoup plus** — des centaines de milliers à des millions sur des scénarios adaptés, **mais la limite réelle dépend** du heap disponible, des `ThreadLocal`, des objets référencés par chaque tâche, et des ressources aval (connexions DB, sockets, API externes) |
| Création | Coûteuse — implique un syscall OS (`clone()` sur Linux), allocation de pile native, structures noyau. Le coût exact dépend fortement de l'OS et de la machine. | Beaucoup moins coûteuse, gérée par la JVM, adaptée au modèle « un thread par tâche » |
| Context switch | Implique le noyau (sauvegarde/restauration de registres en mode privilégié) | La JVM peut suspendre et reprendre un VT sans bloquer durablement son carrier ; le coût pratique est généralement beaucoup plus faible |

> 📌 **Important** : les ordres de grandeur ci-dessus sont **indicatifs**, pas des constantes universelles. Sur les valeurs précises (taille de pile, coût de création, nombre maximum), tout dépend du contexte (JVM, OS, options, charge, profondeur de pile).

### Pourquoi le noyau ne peut PAS faire l'équivalent du mount/unmount pour un thread plateforme

C'est exactement cette **absence de couches 2 et 3** pour le VT qui permet à la JVM de le manipuler librement. Pour un thread plateforme, l'inverse est vrai :

- Sa pile native (couche 3) est gérée par le noyau via mmap
- Son état d'exécution est dans `task_struct` (interne noyau)
- Le noyau **ne fournit aucune API** pour "extraire" cet état vers l'espace utilisateur et "réutiliser" le thread plateforme pour autre chose
- Quand un thread plateforme est BLOCKED, le noyau le laisse simplement dans sa file d'attente

La JVM peut faire ce que le noyau ne fait pas, **uniquement pour les VTs**, **parce qu'elle gère elle-même** la couche 1 et la Continuation associée.

### En une phrase

> **Un thread plateforme est un empilement de 3 structures** (Java heap → HotSpot C++ → noyau) liées par des pointeurs (`eetop` → `_osthread` → `pthread_t`), qui vivent ensemble pour toute la durée du thread.
>
> **Un virtual thread n'a pas de couches 2 et 3 dédiées** — pas de `task_struct` qui lui est propre, pas de pile native réservée pour lui pendant toute sa vie, pas d'`OSThread` dédié. Quand il s'exécute, il **emprunte temporairement** les couches natives d'un carrier (un thread plateforme classique qui, lui, possède bien ses 3 couches). Les structures natives existent donc **côté carrier**, pas côté virtual thread en tant que ressource dédiée.
>
> C'est ce **détachement possible** — entre le VT (qui porte l'état logique) et les couches natives (qui sont réutilisées entre VTs) — qui rend les VTs si légers et permet d'en avoir beaucoup plus que de threads plateforme.

### Sources officielles citées dans cette section

- [`Thread.java` (JDK 21)](https://github.com/openjdk/jdk21/blob/master/src/java.base/share/classes/java/lang/Thread.java) — pour le champ `eetop`
- [`VirtualThread.java` (JDK 21)](https://github.com/openjdk/jdk21/blob/master/src/java.base/share/classes/java/lang/VirtualThread.java) — pour les champs `scheduler`, `cont`, `carrierThread`
- [`javaThread.hpp` (JDK 21)](https://github.com/openjdk/jdk21/blob/master/src/hotspot/share/runtime/javaThread.hpp) — pour `JavaThread`, `_threadObj`, `_osthread`
- [HotSpot Runtime Overview](https://openjdk.org/groups/hotspot/docs/RuntimeOverview.html) — documentation officielle de la hiérarchie de classes HotSpot
- [JBS issue JDK-8298942](https://bugs.openjdk.org/browse/JDK-8298942) — confirmation du rôle d'`eetop`
- [JEP 444](https://openjdk.org/jeps/444) — spécification officielle des virtual threads (carriers, stack chunks)
