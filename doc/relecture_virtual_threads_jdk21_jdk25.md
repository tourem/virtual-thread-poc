# Relecture technique — Article “Comprendre les Virtual Threads en partant de zéro”

Document relu : `comprendre-virtual-threads-de-zero_v11.md`  
Angle de relecture : JDK 21 / JDK 25, virtual threads, threads plateforme, OS, Spring Boot/Tomcat, pédagogie pour développeur junior.

---

## 1. Synthèse générale

L’article est très bon pédagogiquement : il part d’un exemple concret, répète la même situation sous plusieurs modèles d’exécution, et l’analogie du restaurant aide beaucoup à comprendre pourquoi les virtual threads sont utiles.

Le fond est globalement juste : les virtual threads sont adaptés aux workloads I/O-bound, ils gardent le style “thread-per-request” lisible, ils déplacent le goulot vers la base de données, les API externes ou les pools de connexions, et ils ne sont pas une solution magique pour le CPU-bound.

Les corrections prioritaires portent surtout sur des formulations trop affirmatives autour de l’implémentation interne HotSpot : copie de stack, registres CPU, coût “1000×”, absence totale de structures natives, “quelques centaines d’octets”, comportement Tomcat, fichiers disque et compensation. Ces points ne sont pas forcément faux dans l’intuition, mais ils sont trop précis ou trop généralisés pour un article qui veut être fiable.

---

## 2. Corrections techniques importantes à faire

### 2.1. Ne pas dire que “le thread est une structure passive” sans nuance

**Passage concerné**

> Un thread est en fait une structure de données passive — un contexte d’exécution…

**Problème**

Pédagogiquement, l’idée est utile : c’est bien le CPU qui exécute les instructions. Mais dire qu’un thread “n’est qu’une structure passive” peut induire un junior en erreur, car dans le vocabulaire Java/OS, un thread est aussi une unité d’exécution schedulable. La documentation Oracle dit qu’un thread est la plus petite unité de traitement pouvant être ordonnancée.

**Correction proposée**

```md
Un thread n’est pas “le processeur”. Le CPU exécute réellement les instructions.
Mais un thread est bien l’unité d’exécution que le système ou la JVM ordonnance :
il porte le contexte nécessaire pour reprendre l’exécution au bon endroit
(compteur ordinal/program counter, pile, registres sauvegardés, état, etc.).

Pour simplifier :
- le CPU exécute physiquement les instructions ;
- le thread représente “où en est” une exécution ;
- le scheduler décide quel thread avance sur quel CPU.
```

---

### 2.2. “PC, SP, registres” : attention au niveau d’abstraction Java

**Passage concerné**

> Un virtual thread contient le même type d’état : PC, SP, registres, pile…

**Problème**

C’est une bonne image système, mais trop bas niveau si elle est présentée comme la représentation exacte Java. Pour un virtual thread, l’état sauvegardé est géré par la JVM via continuations et stack chunks. Il vaut mieux éviter de laisser croire que le développeur Java manipule ou observe directement des registres CPU.

**Correction proposée**

```md
Un virtual thread conserve l’état nécessaire pour reprendre l’exécution :
la pile Java, la position logique dans l’exécution, et les métadonnées associées.
Dans HotSpot, cet état est représenté via des continuations et des stack chunks.
On peut l’expliquer par analogie avec PC/SP/registres, mais ce sont des détails
bas niveau que la JVM encapsule.
```

---

### 2.3. Le mécanisme mount/unmount est trop décrit comme une “copie physique” garantie

**Passage concerné**

> La JVM charge les frames du VT depuis le heap vers la pile native du carrier…  
> La JVM extrait les frames du VT de la pile native du carrier vers le heap…

**Problème**

L’idée générale est correcte : un virtual thread est monté sur un platform thread, puis peut être démonté pour libérer le carrier. Mais la description “copie/déplace les frames” est un détail d’implémentation HotSpot, pas une garantie de la spécification. Elle peut aussi donner l’impression d’une copie complète à chaque blocage, ce qui risque de faire croire que le mécanisme est très coûteux.

**Correction proposée**

```md
Quand un virtual thread est monté, son exécution est associée à un platform thread
appelé carrier. Quand il bloque sur une opération compatible avec les virtual
threads, il peut être démonté : son état d’exécution est conservé par la JVM,
et le carrier est libéré pour exécuter un autre virtual thread.

Dans HotSpot, cet état est notamment représenté par des stack chunks sur le heap.
Il faut éviter de retenir l’image d’une “copie complète de toute la pile” à chaque
blocage : c’est une vue simplifiée. Le point important est que la JVM peut suspendre
et reprendre le virtual thread sans bloquer durablement le carrier.
```

---

### 2.4. Supprimer ou sourcer “mount/unmount est ~1000× plus rapide qu’un context switch OS”

**Passage concerné**

> C’est pour ça que mount/unmount est ~1000× plus rapide qu’un context switch OS.

**Problème**

Cette affirmation est trop précise et non sourcée. Elle dépend de la JVM, du CPU, de l’OS, de la profondeur de pile, de la charge, etc. Elle peut être attaquée facilement.

**Correction proposée**

```md
C’est généralement beaucoup moins coûteux que de créer et gérer un grand nombre
de threads plateforme, car le carrier n’est pas bloqué et la JVM évite de multiplier
les threads OS. Le gain exact dépend du workload, de la JVM, de l’OS et de la
profondeur de pile.
```

---

### 2.5. Ne pas dire “aucun appel système, aucun context switch noyau” de façon absolue

**Passage concerné**

> Aucun appel système, aucun context switch noyau, aucune allocation/désallocation de structure.

**Problème**

Lors du démontage d’un virtual thread sur une I/O réseau, la JVM s’appuie quand même sur des mécanismes OS comme les sockets non bloquantes, `epoll`, `kqueue` ou IOCP selon la plateforme. L’idée correcte est : le carrier n’est pas bloqué pendant toute l’attente. Pas : “il n’y a aucun syscall dans toute l’opération”.

**Correction proposée**

```md
Le point clé n’est pas l’absence totale d’appels système : l’I/O réseau s’appuie
bien sur des mécanismes OS. Le point clé est que le carrier n’est pas immobilisé
pendant toute la durée d’attente. La JVM peut rendre le carrier disponible et
reprendre le virtual thread quand l’I/O est prête.
```

---

### 2.6. “Un virtual thread n’a aucune couche 2/3” : garder, mais préciser

**Passage concerné**

> Un virtual thread n’a QUE la couche 1 — pas de JavaThread C++, pas d’OSThread, pas de task_struct.

**Problème**

Conceptuellement, oui : un virtual thread n’est pas mappé 1:1 à un OS thread. Mais pendant qu’il s’exécute, il utilise un carrier, qui lui possède bien les couches natives. Il faut éviter que le lecteur comprenne : “un virtual thread s’exécute sans aucune structure native”.

**Correction proposée**

```md
Un virtual thread n’a pas son propre thread OS dédié : pas de `task_struct`,
pas de pile native réservée pour lui pendant toute sa vie, pas d’OSThread dédié.
Quand il s’exécute, il emprunte temporairement un platform thread existant :
le carrier. Les structures natives existent donc côté carrier, pas côté virtual
thread en tant que ressource dédiée.
```

---

### 2.7. “Création d’un thread plateforme = quelques ms” est probablement exagéré

**Passage concerné**

> Création : appel système (`clone()` Linux), ~quelques ms.

**Problème**

La création d’un platform thread est beaucoup plus coûteuse qu’un virtual thread, mais “quelques ms” peut être faux selon les machines. On parle souvent de dizaines/centaines de microsecondes ou plus selon contexte. Il vaut mieux rester qualitatif.

**Correction proposée**

```md
Création d’un thread plateforme : coûteuse, implique l’OS, allocation d’une pile
native et structures associées. Le coût exact dépend fortement de l’OS et de la
machine.

Création d’un virtual thread : beaucoup moins coûteuse, principalement gérée
par la JVM, adaptée à un modèle “un thread par tâche”.
```

---

### 2.8. “Stack ~1 Mo” : préciser “souvent / par défaut configurable”

**Passage concerné**

> pile native (~1 Mo par défaut)

**Problème**

C’est une bonne approximation, mais le vrai coût dépend de `-Xss`, de l’OS, de l’architecture, de la JVM et du fait que la mémoire peut être réservée différemment de la mémoire réellement committée.

**Correction proposée**

```md
Un platform thread réserve une pile native dont la taille dépend de la JVM,
de l’OS et de l’option `-Xss`. L’ordre de grandeur courant est autour du mégaoctet,
mais ce n’est pas une constante universelle.
```

---

### 2.9. “Millions possibles” : ajouter la limite mémoire / stack / ThreadLocal

**Passage concerné**

> Nombre max : millions possibles.

**Problème**

C’est vrai en démonstration ou sur workloads adaptés, mais un article sérieux doit dire que cela dépend de la mémoire heap, de la profondeur de pile, des `ThreadLocal`, du nombre de connexions, etc.

**Correction proposée**

```md
On peut créer beaucoup plus de virtual threads que de platform threads — parfois
des centaines de milliers ou des millions dans des scénarios adaptés. Mais la
limite réelle dépend du heap disponible, de la profondeur des piles, des objets
référencés par chaque tâche, des `ThreadLocal`, et des ressources aval
(connexions DB, sockets, API externes).
```

---

### 2.10. Spring Boot / Tomcat : préciser ce que fait `spring.threads.virtual.enabled=true`

**Passage concerné**

> Chaque requête HTTP est traitée sur un virtual thread au lieu d’un thread classique du pool Tomcat.

**Problème**

L’idée est correcte pour Spring Boot 3.2+ avec Java 21+, mais il faut éviter de faire croire que tous les threads Tomcat deviennent virtuels. Les threads d’acceptation/polling, les threads internes et certains composants peuvent rester des platform threads. La propriété influence l’exécution des tâches/appels supportés par Spring Boot et les serveurs embarqués supportés.

**Correction proposée**

```md
Avec Spring Boot 3.2+ et Java 21+, `spring.threads.virtual.enabled=true`
configure Spring Boot pour utiliser des virtual threads là où son auto-configuration
le permet, notamment pour le traitement des requêtes avec les serveurs embarqués
supportés. Cela ne signifie pas que tous les threads internes de Tomcat deviennent
virtuels : les acceptors, pollers et certains threads d’infrastructure restent
des platform threads.
```

---

### 2.11. “`threads.max` perd son rôle de plafond” : nuancer

**Passage concerné**

> Avec les virtual threads activés, `threads.max` perd son rôle de plafond.

**Problème**

Dans l’idée, oui pour le pool de traitement traditionnel. Mais il reste d’autres plafonds : connexions acceptées, backlog, HikariCP, DB, limites OS, débit réseau, mémoire, etc. De plus, selon la version Spring Boot/Tomcat, certaines propriétés peuvent être ignorées ou moins pertinentes, mais il faut le dire proprement.

**Correction proposée**

```md
Avec les virtual threads, le plafond principal n’est plus le nombre de threads
de traitement Tomcat comme dans le modèle classique. En revanche, les autres
limites restent importantes : `max-connections`, backlog/accept-count, limites OS,
pool JDBC, capacité de la base, timeouts et mémoire heap.
```

---

### 2.12. `ThreadLocal` : ne pas dire seulement “utiliser ScopedValue” sans contexte

**Passage concerné**

> Solutions : singleton partagé ou ScopedValue (introduit en JDK 25).

**Problème**

Bonne idée, mais il faut préciser que `ScopedValue` est adapté aux valeurs contextuelles immuables ou assimilées, avec une portée lexicale claire, pas au remplacement de tous les usages de `ThreadLocal`. `ThreadLocal` n’est pas déprécié.

**Correction proposée**

```md
`ScopedValue` est une bonne alternative pour transmettre une valeur de contexte
sur une portée bornée, surtout si la valeur est immuable ou traitée comme telle.
Ce n’est pas un remplacement mécanique de tous les `ThreadLocal`. Pour les objets
thread-safe coûteux comme `ObjectMapper`, le plus simple est souvent un singleton.
Pour les contextes de requête, `ScopedValue` devient très intéressant en JDK 25.
```

---

### 2.13. `synchronized` et pinning : préciser par version

**Passage concerné**

> `synchronized` corrigé en JDK 24 ; depuis, `synchronized` ne pose plus ce problème.

**Problème**

La direction est bonne, mais “ne pose plus ce problème” est trop absolu. JEP 491 réduit fortement le pinning lié à `synchronized`, mais il reste des cas de pinning, notamment natif/JNI/FFM. Il faut distinguer JDK 21-23, JDK 24+ et JDK 25 LTS.

**Correction proposée**

```md
En JDK 21–23, un virtual thread qui bloque dans une section `synchronized`
peut rester pinned sur son carrier. À partir de JDK 24, JEP 491 change
l’implémentation des monitors pour permettre le démontage dans la plupart des
cas liés à `synchronized`. En JDK 25 LTS, ce point est donc beaucoup moins
problématique qu’en JDK 21. Il reste néanmoins des cas de pinning, surtout autour
du code natif/JNI/FFM.
```

---

### 2.14. Fichiers disque : éviter “démontage + carrier compensateur” trop catégorique

**Passage concerné**

> Fichiers réguliers : démontage + carrier compensateur ; coût pendant l’attente : 1 thread OS bloqué.

**Problème**

Le sujet est subtil. Sur beaucoup d’OS, les fichiers réguliers ne se comportent pas comme les sockets avec un readiness poller. Mais le comportement exact dépend des APIs JDK, de l’OS, du filesystem, du cache page, etc. Il faut présenter cela comme un modèle pratique, pas une règle universelle absolue.

**Correction proposée**

```md
Pour les I/O réseau, les sockets se prêtent très bien au modèle non-bloquant :
le virtual thread peut être démonté et repris quand la socket est prête.

Pour les fichiers réguliers, la situation est moins favorable : selon l’OS et
l’API utilisée, l’opération peut mobiliser un thread plateforme pendant l’attente
ou nécessiter un mécanisme de compensation. En pratique, les virtual threads
restent utiles, mais le gain est généralement moins spectaculaire que pour les
I/O réseau longues.
```

---

### 2.15. Attention à “Reactor/WebFlux déçoit” : rendre plus neutre

**Passage concerné**

> Les tentatives asynchrones… le prix est lourd… cascade de callbacks…

**Problème**

Le message est compréhensible, mais il peut être perçu comme trop anti-réactif. Reactor/WebFlux reste pertinent pour streaming, backpressure, pipelines événementiels, très faible mémoire, SSE, flux longs, etc. Virtual threads remplacent surtout le réactif quand l’objectif principal était de rendre du code bloquant scalable.

**Correction proposée**

```md
Le modèle réactif reste très pertinent pour certains cas : streaming, backpressure,
flux événementiels, pipelines non bloquants de bout en bout. Mais quand la seule
raison de passer à WebFlux était de mieux scaler des endpoints I/O-bound classiques,
les virtual threads permettent souvent de garder un code bloquant plus simple
avec une très bonne scalabilité.
```

---

## 3. Points moins clairs pour un développeur junior et clarifications proposées

### 3.1. “Sans threads du tout” peut perturber

Un junior peut se dire : “mais un programme Java a toujours au moins un thread main”. La section veut dire “sans multithreading applicatif / serveur mono-thread”.

**Proposition**

Renommer :

```md
## Étape 0 — Un serveur mono-thread : une seule requête traitée à la fois
```

Ajouter :

```md
Bien sûr, techniquement, un programme Java tourne toujours dans au moins un thread.
Ici, “sans threads” signifie : sans concurrence côté serveur, donc une seule
requête traitée à la fois.
```

---

### 3.2. Différence “concurrence” vs “parallélisme”

L’article utilise “en parallèle” pour des requêtes qui avancent ensemble. Pour un junior, il faut distinguer :

- concurrence : plusieurs tâches en cours sur la même période ;
- parallélisme : plusieurs tâches exécutées physiquement au même instant sur plusieurs cœurs.

**Bloc à ajouter**

```md
### Concurrence vs parallélisme

- **Concurrence** : plusieurs requêtes sont en cours sur la même période.
  Elles peuvent alterner sur un petit nombre de cœurs.
- **Parallélisme** : plusieurs requêtes s’exécutent réellement au même instant,
  chacune sur un cœur CPU différent.

Les virtual threads augmentent surtout la concurrence efficace pour les tâches
qui attendent beaucoup. Ils ne créent pas plus de cœurs CPU.
```

---

### 3.3. “Bloqué” n’a pas toujours le même sens

Le mot “bloqué” est utilisé pour :

- attendre une socket ;
- attendre un lock ;
- attendre une connexion HikariCP ;
- être pinned ;
- être en file d’attente.

Pour un junior, tout cela se ressemble mais n’a pas le même coût.

**Bloc à ajouter**

```md
### Les différents sens de “bloqué”

Quand on dit qu’un thread est “bloqué”, il faut demander : bloqué où ?

| Situation | Avec platform thread | Avec virtual thread |
|---|---|---|
| Attente socket compatible Loom | OS thread immobilisé | VT démonté, carrier libéré |
| Attente connexion HikariCP | Thread immobilisé | VT peut attendre avec coût faible, mais le débit reste limité |
| Attente CPU | Utilise un cœur | Utilise un carrier et un cœur |
| Pinning JNI/FFM | Thread immobilisé | Carrier immobilisé |
| File d’attente avant traitement | Ne s’exécute pas encore | Ne s’exécute pas encore |
```

---

### 3.4. Clarifier le rôle du scheduler JVM et du scheduler OS

L’article est bon sur ce point, mais il faut une phrase simple avant les schémas.

**Bloc à ajouter**

```md
Il y a deux ordonnancements :
1. La JVM choisit quel virtual thread monter sur quel carrier.
2. L’OS choisit quel carrier, donc quel platform thread, exécuter sur un cœur CPU.

Le noyau ne voit pas les virtual threads individuellement. Il voit seulement
les carriers.
```

---

### 3.5. Clarifier “carrier ≈ nombre de cœurs”

L’article dit “typique autant que de cœurs”. Un junior peut comprendre que c’est toujours strictement égal.

**Correction proposée**

```md
Par défaut, le scheduler des virtual threads vise un parallélisme proche du nombre
de processeurs disponibles pour la JVM. Ce nombre peut être influencé par le
conteneur, les options JVM et certaines propriétés système. Il peut aussi y avoir
des threads supplémentaires dans certains cas de compensation.
```

---

### 3.6. Ajouter un mini-exemple “ce qui change / ce qui ne change pas” pour Spring Boot

**Bloc à ajouter**

```md
### Ce qui change dans Spring Boot

Avec `spring.threads.virtual.enabled=true` :

- votre méthode contrôleur reste bloquante et lisible ;
- la requête peut être exécutée dans un virtual thread ;
- l’attente réseau/JDBC immobilise beaucoup moins les threads plateforme ;
- les limites aval restent présentes : HikariCP, base de données, API externes.

Ce qui ne change pas :

- une requête lente reste lente pour l’utilisateur ;
- une base saturée reste saturée ;
- un calcul CPU intensif consomme toujours du CPU ;
- les timeouts, bulkheads et limites de débit restent indispensables.
```

---

### 3.7. Clarifier `ThreadLocal` avec un exemple plus parlant

**Bloc à ajouter**

```md
### Pourquoi `ThreadLocal` devient dangereux

Avec 200 platform threads, un `ThreadLocal` qui stocke un objet lourd crée au
maximum environ 200 objets.

Avec 100 000 virtual threads, le même code peut créer 100 000 objets.

Le problème n’est pas `ThreadLocal` en soi, mais l’hypothèse ancienne :
“il y aura peu de threads”. Avec les virtual threads, cette hypothèse devient
fausse.
```

---

### 3.8. Ajouter une section “Comment diagnostiquer en production”

L’article parle beaucoup de théorie, mais un junior/pro veut savoir quoi regarder.

**Bloc à ajouter**

```md
## Diagnostiquer une application avec virtual threads

À vérifier en priorité :

1. **Thread dumps JDK 21+** : vérifier le nombre de virtual threads et leurs états.
2. **JFR** : surveiller les événements liés aux virtual threads, au pinning,
   aux locks et aux I/O.
3. **HikariCP metrics** : connexions actives, attente de connexion, timeouts.
4. **Latence aval** : base de données, API externes, DNS, réseau.
5. **Heap** : profondeur de pile, objets retenus, `ThreadLocal`.
6. **CPU** : si le CPU est saturé, les virtual threads ne vont pas créer plus
   de puissance de calcul.
```

---

## 4. Proposition de structure améliorée

L’article est riche, mais il mélange parfois pédagogie de haut niveau, détails HotSpot internes et annexes avancées. Pour faciliter la lecture, je recommande cette structure :

```md
# Comprendre les Virtual Threads en partant de zéro

## Partie 1 — L’intuition
1. Exemple Spring Boot
2. Pourquoi le code attend plus qu’il ne calcule
3. Serveur mono-thread
4. Un thread par requête
5. Pool de threads
6. Le vrai problème : bloquer une ressource chère

## Partie 2 — La solution Java 21
7. Virtual threads : idée simple
8. Platform thread, virtual thread, carrier
9. Mount/unmount sans trop de détails internes
10. Exemple Spring Boot avec `spring.threads.virtual.enabled=true`

## Partie 3 — Utilisation pratique
11. Quand utiliser virtual threads
12. Quand garder des platform threads
13. HikariCP, base, API externes : le goulot se déplace
14. ThreadLocal, ScopedValue, Structured Concurrency

## Partie 4 — Limites par version
15. JDK 21–23 : pinning avec `synchronized`
16. JDK 24+ / JDK 25 : amélioration via JEP 491
17. JNI / FFM / I/O fichiers
18. Diagnostic : JFR, thread dumps, métriques

## Annexes avancées
A. Détails HotSpot : Thread.java, VirtualThread.java, JavaThread, OSThread
B. File descriptors : sockets vs fichiers
C. Tomcat, cœurs CPU et dimensionnement
```

Intérêt : le lecteur junior comprend d’abord l’idée. Le lecteur avancé peut ensuite lire les annexes internes sans que cela alourdisse le cœur de l’article.

---

## 5. Tableau des corrections prioritaires

| Priorité | Passage / idée | Action recommandée |
|---|---|---|
| Haute | “copie frames heap → pile native” | Présenter comme modèle simplifié / détail HotSpot, pas garantie |
| Haute | “1000× plus rapide” | Supprimer ou remplacer par formulation qualitative |
| Haute | “aucun syscall / aucun context switch” | Nuancer : pas de carrier immobilisé pendant toute l’attente |
| Haute | `synchronized` “ne pose plus ce problème” | Dire : JDK 24+ améliore fortement, mais pinning natif reste |
| Haute | Spring Boot “chaque requête = VT” | Préciser serveur supporté, threads internes non concernés |
| Moyenne | “stack 1 Mo” | Dire “ordre de grandeur courant, configurable via `-Xss`” |
| Moyenne | “millions possibles” | Ajouter conditions : heap, ThreadLocal, ressources aval |
| Moyenne | “VT n’a que couche 1” | Dire “pas de thread OS dédié ; il emprunte un carrier” |
| Moyenne | WebFlux présenté négativement | Ajouter cas où réactif reste pertinent |
| Moyenne | Fichiers disque | Présenter comme comportement dépendant OS/API |
| Basse | “sans threads du tout” | Renommer “serveur mono-thread” |
| Basse | “en parallèle” | Ajouter concurrence vs parallélisme |

---

## 6. Reformulations prêtes à coller

### 6.1. Slogan central corrigé

```md
Le CPU exécute réellement les instructions. Un platform thread est une unité
d’exécution connue de l’OS et directement planifiée sur les cœurs CPU. Un virtual
thread est une unité d’exécution gérée par la JVM : pour avancer, il est monté
sur un platform thread appelé carrier. Quand il attend une opération compatible
avec les virtual threads, il peut être démonté ; son état est conservé par la JVM,
et le carrier est libéré pour faire avancer un autre virtual thread.
```

### 6.2. Version corrigée de “Pourquoi un thread classique ne peut pas faire ça”

```md
Un platform thread bloqué dans un appel comme `socket.read()` garde sa pile native
et son état d’exécution associés à ce thread OS. L’OS peut le mettre en sommeil
et réveiller un autre thread, mais il ne transforme pas ce même thread bloqué en
une autre requête applicative. Pour servir une autre requête, il faut un autre
thread OS disponible.

Les virtual threads changent le niveau d’abstraction : l’état logique de la
requête appartient au virtual thread, que la JVM peut suspendre et reprendre.
Le carrier, lui, peut être réutilisé pendant l’attente.
```

### 6.3. Version corrigée de “Limites”

```md
Les virtual threads ne suppriment pas les limites du système. Ils suppriment
principalement le plafond artificiel lié au nombre de threads plateforme.

Après migration, les vrais goulots deviennent plus visibles :
- pool JDBC ;
- capacité de la base ;
- débit des API externes ;
- limites réseau ;
- locks ;
- mémoire heap ;
- `ThreadLocal` ;
- CPU si le code calcule beaucoup.
```

### 6.4. Version corrigée de “Ne pas pooler les virtual threads”

```md
Il ne faut généralement pas créer un pool fixe de virtual threads pour limiter
la concurrence. Les virtual threads sont faits pour le modèle “un thread par
tâche”.

Si vous devez limiter la pression sur une ressource aval, limitez explicitement
cette ressource : pool JDBC, semaphore, rate limiter, bulkhead, timeout. Ne limitez
pas indirectement en recréant un petit pool de virtual threads.
```

Exemple :

```java
private final Semaphore apiBulkhead = new Semaphore(50);

Shipping callShippingApi(Long id) throws InterruptedException {
    apiBulkhead.acquire();
    try {
        return shippingApi.track(id);
    } finally {
        apiBulkhead.release();
    }
}
```

---

## 7. Sources officielles consultées

- OpenJDK — JEP 444: Virtual Threads, livré en JDK 21.
- OpenJDK — JEP 491: Synchronize Virtual Threads without Pinning.
- OpenJDK — JEP 506: Scoped Values, finalisé pour JDK 25.
- Oracle Java SE 21 API — `Executors.newVirtualThreadPerTaskExecutor()`.
- Oracle Java SE 21 Guide — Virtual Threads.
- Spring Boot Reference Documentation — Task Execution and Scheduling, virtual threads avec `spring.threads.virtual.enabled=true`.

---

## 8. Verdict final

L’article est déjà très solide pour expliquer l’intuition des virtual threads. Je le publierais après correction des formulations trop catégoriques.

La principale amélioration consiste à séparer clairement :

1. **Le modèle mental pédagogique** : requête = virtual thread, carrier = ressource OS réutilisable.
2. **La garantie officielle** : virtual threads montés/démontés sur platform threads.
3. **Les détails HotSpot** : `eetop`, `JavaThread`, `OSThread`, stack chunks, champs internes.
4. **Les limites pratiques** : DB, HikariCP, API externes, pinning restant, ThreadLocal, CPU-bound.

Avec ces ajustements, l’article sera à la fois accessible à un junior et techniquement défendable face à un développeur Java expérimenté.
