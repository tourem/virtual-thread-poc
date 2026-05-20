# Virtual threads dans les frameworks Java : comment chacun s'y prend

> Spring Boot 3.2+ a popularisé l'activation des virtual threads en une ligne (`spring.threads.virtual.enabled=true`), mais ce n'est pas la seule approche dans l'écosystème. Quarkus, Helidon, Micronaut, Vert.x et Jakarta EE ont chacun une philosophie différente — du *« VT par défaut, sans config »* (Helidon) au *« opt-in granulaire par méthode »* (Quarkus). Cet article compare leurs choix techniques et leur impact concret pour le développeur.

## Table des matières

- [1. Vue d'ensemble : les 4 modèles d'adoption](#1-vue-densemble--les-4-modèles-dadoption)
- [2. Spring Boot 3.2+ : le flag global qui change tout](#2-spring-boot-32--le-flag-global-qui-change-tout)
- [3. Quarkus : `@RunOnVirtualThread` par méthode](#3-quarkus-runonvirtualthread-par-méthode)
- [4. Helidon 4+ : VT par défaut, le seul framework "VT-native"](#4-helidon-4--vt-par-défaut-le-seul-framework-vt-native)
- [5. Micronaut : `@ExecuteOn` + mode Loom carrier expérimental](#5-micronaut--executeon--mode-loom-carrier-expérimental)
- [6. Vert.x : VT comme alternative à l'event loop](#6-vertx--vt-comme-alternative-à-levent-loop)
- [7. Jakarta EE : via la spec Jakarta Concurrency](#7-jakarta-ee--via-la-spec-jakarta-concurrency)
- [8. Comparaison synthétique](#8-comparaison-synthétique)
- [9. Lequel choisir en 2026 ?](#9-lequel-choisir-en-2026-)
- [10. Sources officielles](#10-sources-officielles)

---

## 1. Vue d'ensemble : les 4 modèles d'adoption

En examinant comment les frameworks intègrent les virtual threads, on observe **4 philosophies distinctes** :

| Modèle | Idée | Frameworks |
|---|---|---|
| **Flag global on/off** | Active VT pour toute l'app en une config | **Spring Boot 3.2+** |
| **Opt-in granulaire** | Annotation par méthode/endpoint | **Quarkus**, **Micronaut** |
| **VT-native par défaut** | Serveur réécrit pour VT, pas d'alternative | **Helidon 4** |
| **Configuration explicite d'executor** | Construire ses executors avec VT | **Vert.x**, **Jakarta EE 11** |

Aucune approche n'est "la bonne" — chacune reflète l'histoire architecturale et la cible d'usage du framework. Un framework historiquement réactif (Quarkus, Micronaut, Vert.x) ne peut pas activer les VTs globalement sans casser ses optimisations event-loop. Un framework MVC classique (Spring Boot) le peut.

---

## 2. Spring Boot 3.2+ : le flag global qui change tout

### Approche

**Une seule ligne de configuration** :

```properties
# application.properties
spring.threads.virtual.enabled=true
```

Avec cette propriété, Spring Boot reconfigure automatiquement :

- L'exécuteur de **Tomcat embarqué** pour traiter chaque requête HTTP sur un virtual thread
- Les méthodes annotées **`@Async`**
- Les tâches **`@Scheduled`**
- L'auto-configuration de **`TaskExecutor`** et **`TaskScheduler`**

C'est l'approche la plus simple du marché.

### Code typique (aucun changement nécessaire)

```java
@RestController
public class OrderController {

    private final OrderRepository repo;
    private final ShippingApiClient shippingApi;

    public OrderController(OrderRepository repo, ShippingApiClient shippingApi) {
        this.repo = repo;
        this.shippingApi = shippingApi;
    }

    // Aucune annotation spéciale. Cette méthode est appelée sur un virtual
    // thread automatiquement, dès que spring.threads.virtual.enabled=true.
    @GetMapping("/orders/{id}")
    public OrderDetails getOrder(@PathVariable Long id) {
        Order order = repo.findById(id).orElseThrow();
        Shipping shipping = shippingApi.fetch(order.id());
        return new OrderDetails(order, shipping);
    }
}
```

### Ce qui reste en threads plateforme

**Précision importante** : `spring.threads.virtual.enabled=true` **ne rend pas tous les threads virtuels**. Restent en threads plateforme :

- Les **acceptors Tomcat** (qui acceptent les connexions TCP entrantes)
- Les **pollers NIO** (qui multiplexent les sockets)
- Les threads d'**infrastructure interne** de Tomcat

C'est suffisant pour le gain de scalabilité — l'important est que **le traitement de chaque requête** se fasse sur un VT, pas les threads bas niveau du serveur.

### Philosophie sous-jacente

Spring MVC a toujours été **thread-per-request blocking** depuis le début. C'est exactement le modèle où les VTs s'intègrent **sans rupture**. L'équipe Spring l'a confirmé :

> *« Spring MVC on a Servlet container is ideally positioned for Virtual Threads as an appealing solution for improving the scalability of traditional web applications. »* — [Spring Blog (octobre 2023)](https://spring.io/blog/2023/10/16/runtime-efficiency-with-spring/)

### Cas d'usage idéal

- Applications Spring Boot existantes en MVC classique
- Migration zéro-effort : un flag et c'est tout
- Équipes qui veulent scaler **sans réécrire le code**

---

## 3. Quarkus : `@RunOnVirtualThread` par méthode

### Approche

Quarkus est historiquement basé sur **Vert.x event loop** et son modèle réactif (Mutiny). Activer les VTs globalement casserait ce design. La solution : une annotation **par méthode** ou **par classe**.

```java
import io.smallrye.common.annotation.RunOnVirtualThread;
import jakarta.ws.rs.GET;
import jakarta.ws.rs.Path;

@Path("/orders")
public class OrderResource {

    @Inject
    OrderRepository repo;

    @Inject
    @RestClient
    ShippingApiClient shippingApi;

    // Sans annotation : tourne sur l'event loop Vert.x (non-bloquant attendu)
    // Avec @RunOnVirtualThread : tourne sur un virtual thread fraîchement créé
    @GET
    @Path("/{id}")
    @RunOnVirtualThread
    public OrderDetails getOrder(@PathParam("id") Long id) {
        Order order = repo.findById(id);
        Shipping shipping = shippingApi.fetch(order.id());
        return new OrderDetails(order, shipping);
    }
}
```

### Précondition technique

`@RunOnVirtualThread` ne fonctionne **qu'avec Quarkus REST** (anciennement RESTEasy Reactive), pas avec RESTEasy classic. La raison : seul Quarkus REST sait offloader proprement le traitement de l'endpoint.

### Architecture sous le capot

Quarkus garde son event loop Vert.x pour accepter les connexions et router les requêtes. Quand il rencontre `@RunOnVirtualThread`, il **délègue** l'exécution du handler à un nouveau virtual thread, puis renvoie la réponse via l'event loop. C'est un modèle hybride :

```
┌──────────────────────────────────────────────────────────────┐
│  Event loop Vert.x (quelques threads plateforme)              │
│  • accepte les connexions                                      │
│  • route les requêtes vers le bon handler                      │
│                                                                │
│       │ handler annoté @RunOnVirtualThread ?                  │
│       ├─ NON  → exécute sur event loop (rapide, non bloquant)  │
│       └─ OUI  → crée un VT → exécute le handler dessus         │
│                                                                │
└──────────────────────────────────────────────────────────────┘
```

### Configuration utile

```properties
# Préfixe personnalisé pour identifier les VTs dans les logs
quarkus.virtual-threads.name-prefix=mon-vt-
```

### Avantages et limites

| Avantage | Limite |
|---|---|
| ✅ Contrôle granulaire : choisir endpoint par endpoint | ❌ Verbeux si on veut **tout** en VT (annoter chaque méthode) |
| ✅ Possible de mixer event-loop et VT dans la même app | ❌ Ne fonctionne pas avec RESTEasy classic |
| ✅ Pas de risque de casser un endpoint réactif | ❌ Pas (encore) de flag global comme Spring (issue [#51031](https://github.com/quarkusio/quarkus/issues/51031) en discussion) |

### Cas d'usage idéal

- Applications **microservices natives** Quarkus
- Mix de **endpoints réactifs** (event loop) et **endpoints bloquants** (VT) dans une même app
- Applications **GraalVM native image** (les VTs sont supportées en native depuis Java 21)

---

## 4. Helidon 4+ : VT par défaut, le seul framework "VT-native"

### Approche

Helidon a fait un choix radical : **réécrire son serveur web from scratch** pour les virtual threads, en abandonnant son ancienne base Netty.

> *« Helidon 4 is the first microservices framework designed from the ground up for virtual threads. »* — [Inside.java (Oracle)](https://inside.java/2025/12/21/virtual-threads-robust-java-microservices/)

Le nouveau serveur s'appelle **Níma**. Chaque requête HTTP entrante tourne automatiquement sur un virtual thread dédié, **sans annotation, sans configuration**.

### Code typique

```java
import io.helidon.webserver.WebServer;
import io.helidon.webserver.http.HttpRouting;
import io.helidon.webserver.http.ServerRequest;
import io.helidon.webserver.http.ServerResponse;

public class Main {
    public static void main(String[] args) {
        WebServer.builder()
            .routing(routing -> routing
                .get("/orders/{id}", Main::getOrder)
            )
            .build()
            .start();
    }

    // Aucune annotation, aucune config. Tourne sur un virtual thread par requête.
    static void getOrder(ServerRequest req, ServerResponse res) {
        Long id = Long.valueOf(req.path().pathParameters().get("id"));
        Order order = OrderRepository.findById(id);
        Shipping shipping = ShippingApiClient.fetch(order.id());
        res.send(new OrderDetails(order, shipping));
    }
}
```

### Architecture sous le capot

Pas d'event loop. Pas de Netty. Pas d'auto-configuration spéciale. Chaque connexion entrante → un nouveau virtual thread → exécution synchrone bloquante du handler → fermeture du VT.

```
┌────────────────────────────────────────────────────────┐
│  Server Níma (Helidon 4)                                │
│                                                          │
│  Connexion TCP entrante → nouveau virtual thread        │
│       ↓                                                  │
│  Le VT lit la requête, l'exécute, écrit la réponse,     │
│  ferme la connexion. Tout en bloquant naturellement.   │
│                                                          │
│  Pas d'event loop. Pas de callback. Pas de scheduler    │
│  custom. Juste du code séquentiel sur des VTs.          │
└────────────────────────────────────────────────────────┘
```

### Échappatoire vers les threads plateforme

Si tu as un endpoint **CPU-bound** ou qui utilise une lib qui ne s'entend pas avec les VTs (pinning, ThreadLocal massif), Helidon propose `@ExecuteOn` :

```java
@ExecuteOn(ExecuteOn.ThreadType.PLATFORM)  // sortie vers thread plateforme
public Result heavyComputation(Input input) {
    // calcul intensif
}
```

Configurable globalement :

```yaml
execute-on:
  platform:
    thread-name-prefix: "platform-thread"
    core-pool-size: 4
    max-pool-size: 8
    queue-capacity: 100
```

### Limites de concurrence

Depuis Helidon 4.1, on peut limiter la concurrence par endpoint (avant : illimité) :

```yaml
server:
  port: 8080
  concurrency-limit:
    fixed:
      permits: 6        # max 6 requêtes simultanées
      queue-length: 4
      queue-timeout: PT10S
```

C'est important : sans plafond, un afflux de millions de VTs peut épuiser le heap.

### Avantages et limites

| Avantage | Limite |
|---|---|
| ✅ **Zéro config** pour activer les VTs | ❌ Écosystème plus petit que Spring/Quarkus |
| ✅ Latence/débit excellents (pas d'overhead d'abstraction) | ❌ Moins de tooling enterprise (compte sur MicroProfile) |
| ✅ Vraies VT idiomatiques (code séquentiel) | ❌ Migration depuis Helidon 3 (Netty) demande effort |
| ✅ Excellent support GraalVM native | ❌ Communauté plus modeste |

### Cas d'usage idéal

- **Microservices cloud-native** où le démarrage et la mémoire comptent
- Applications **GraalVM native image** (Helidon excelle ici)
- Équipes qui veulent **éviter complètement le modèle réactif**
- Projets **greenfield** où on peut tout choisir librement

---

## 5. Micronaut : `@ExecuteOn` + mode Loom carrier expérimental

### Approche standard

Micronaut, comme Quarkus, est historiquement basé sur **Netty event loop**. Pour exécuter du code bloquant sur VT, on utilise `@ExecuteOn` :

```java
import io.micronaut.scheduling.TaskExecutors;
import io.micronaut.scheduling.annotation.ExecuteOn;

@Controller("/orders")
public class OrderController {

    @Inject OrderRepository repo;

    // Par défaut, tourne sur l'event loop Netty (à éviter pour du bloquant)
    // Avec @ExecuteOn(TaskExecutors.BLOCKING) : offloadé sur un VT (Micronaut 4+)
    @Get("/{id}")
    @ExecuteOn(TaskExecutors.BLOCKING)
    public OrderDetails getOrder(Long id) {
        Order order = repo.findById(id);
        return new OrderDetails(order);
    }
}
```

Depuis **Micronaut 4.0**, le `TaskExecutors.BLOCKING` est implémenté comme un `newVirtualThreadPerTaskExecutor()` par défaut. Auparavant, c'était un pool de threads plateforme.

### Configuration globale du pool VT

```yaml
micronaut:
  executors:
    blocking:
      type: virtual    # confirme l'usage des VTs
      name-prefix: "blocking-vt-"
```

### Le mode Loom carrier (Micronaut 4.9, juin 2025) — expérimental

Micronaut 4.9 a introduit une approche **innovante** : faire tourner les virtual threads **directement sur l'event loop Netty**, sans pool dédié de carriers.

> *« This prototype uses internal JDK APIs to run virtual threads directly on the event loop, under control of the framework. Our goal is to provide performance characteristics comparable to reactive code, with the convenience and "safety net" that virtual threads provide. »* — [Micronaut Blog (juin 2025)](https://micronaut.io/2025/06/30/transitioning-to-virtual-threads-using-the-micronaut-loom-carrier/)

L'idée : les threads de l'event loop **deviennent eux-mêmes** des carriers de VT. On obtient le meilleur des deux mondes — le débit du réactif Netty, avec le code séquentiel bloquant.

```properties
# Activation du mode expérimental
micronaut.server.netty.event-loop-thread-as-virtual-thread-carrier=true
```

**Statut** : expérimental, pas encore recommandé en production en 2026.

### Avantages et limites

| Avantage | Limite |
|---|---|
| ✅ Contrôle granulaire via `@ExecuteOn` | ❌ Configuration plus complexe que Spring |
| ✅ Compilation AOT excellente (démarrage rapide) | ❌ Modèle hybride peut prêter à confusion |
| ✅ Mode Loom carrier prometteur (perf réactive + simplicité VT) | ❌ Loom carrier mode encore expérimental |
| ✅ Excellent en GraalVM native | ❌ Écosystème plus petit que Spring |

### Cas d'usage idéal

- Microservices **cloud-native** avec démarrage rapide
- Applications mixant **REST + gRPC** sur le même serveur Netty
- Projets qui souhaitent un **modèle uniforme** (pas Spring vs Quarkus)

---

## 6. Vert.x : VT comme alternative à l'event loop

### Approche

Vert.x est le framework **réactif/event-loop par excellence** depuis 2013. Son modèle de base est : *« n'écris jamais de code bloquant »*. Les VTs offrent une alternative à ce paradigme strict.

Depuis **Vert.x 4.5+**, on peut déployer un Verticle avec un threading model `VIRTUAL_THREAD` :

```java
import io.vertx.core.AbstractVerticle;
import io.vertx.core.DeploymentOptions;
import io.vertx.core.ThreadingModel;
import io.vertx.core.Vertx;

public class OrderVerticle extends AbstractVerticle {
    @Override
    public void start() {
        vertx.createHttpServer()
            .requestHandler(req -> {
                // Ici, on PEUT bloquer parce qu'on est sur un VT
                Order order = repo.findByIdBlocking(123L);
                req.response().end(order.toJson());
            })
            .listen(8080);
    }
}

// Déploiement :
Vertx vertx = Vertx.vertx();
vertx.deployVerticle(
    new OrderVerticle(),
    new DeploymentOptions().setThreadingModel(ThreadingModel.VIRTUAL_THREAD)
);
```

### Sans cette option

Par défaut, un Verticle s'exécute sur l'event loop — où **bloquer est interdit** (sous peine de bloquer tout le serveur). Le développeur doit alors :
- Soit écrire du code async avec Futures, callbacks ou async/await
- Soit déléguer explicitement via `executeBlocking()`

L'option `VIRTUAL_THREAD` autorise enfin du **code séquentiel bloquant** dans un Verticle.

### Avantages et limites

| Avantage | Limite |
|---|---|
| ✅ Permet de simplifier des Verticles complexes | ❌ Casse partiellement la cohérence du modèle event-loop |
| ✅ Mix possible avec d'autres Verticles réactifs | ❌ Communauté Vert.x reste réactive-first |
| ✅ Pas de migration nécessaire | ❌ Pas adopté par défaut pour de bonnes raisons |

### Cas d'usage idéal

- Applications **Vert.x existantes** où certains Verticles font beaucoup d'I/O bloquante
- Migration **progressive** depuis du code réactif vers du séquentiel
- Composantes ponctuelles où la lisibilité prime sur la perf maximale

---

## 7. Jakarta EE : via la spec Jakarta Concurrency

### Approche

Jakarta EE 11 (sortie en 2024-2025) a fait évoluer **Jakarta Concurrency à la version 3.1**, qui introduit l'option `virtual = true` sur les définitions d'executors managés. C'est la **voie spec officielle** pour Jakarta EE.

### Configuration

```java
import jakarta.enterprise.concurrent.ManagedExecutorDefinition;
import jakarta.enterprise.concurrent.ManagedThreadFactory;

@ManagedExecutorDefinition(
    name = "java:module/concurrent/virtual-executor",
    virtual = true   // ◄── crée des VTs au lieu de threads plateforme
)
public class AppConfig {}

// Utilisation :
@Resource(lookup = "java:module/concurrent/virtual-executor")
ManagedExecutorService virtualExecutor;

public void processInBackground() {
    virtualExecutor.submit(() -> {
        // s'exécute sur un VT
        return doWork();
    });
}
```

### Particularité

Contrairement à Spring/Quarkus/Helidon, Jakarta EE **ne reconfigure pas automatiquement** le serveur HTTP pour utiliser des VTs sur chaque requête. C'est au développeur (ou à l'admin du serveur) de définir explicitement les executors qui les utilisent.

### Implémentations Jakarta EE et leur état

| Serveur | État du support VT (2025-2026) |
|---|---|
| **OpenLiberty** | ✅ Jakarta Concurrency 3.1 supporté depuis 24.0.0.5+ |
| **Payara** | 🟡 Support en cours, blog officiel publié en 2025 |
| **WildFly** | 🟡 Pas de feature majeure annoncée, support via Jakarta Concurrency 3.1 |
| **GlassFish** | 🟡 Suit Jakarta EE 11 |

### Cas d'usage idéal

- Applications **Jakarta EE existantes** sur OpenLiberty, Payara, WildFly
- Workflows métier avec des **tâches asynchrones managées** (`@Asynchronous`)
- Migration **progressive** : on annote `virtual = true` sur les executors où ça aide

---

## 8. Comparaison synthétique

| Critère | Spring Boot 3.2+ | Quarkus | Helidon 4 | Micronaut | Vert.x | Jakarta EE 11 |
|---|---|---|---|---|---|---|
| **Activation** | Flag global | Annotation par méthode | Par défaut, sans config | Annotation par méthode | Option par Verticle | Config d'executor |
| **Granularité** | App entière | Méthode/classe | App entière | Méthode/classe | Verticle | Executor |
| **Approche serveur** | Tomcat (Servlet) | Vert.x event loop + offload | Níma (réécrit pour VT) | Netty + offload | Event loop | Servlet (varie selon serveur) |
| **Modèle par défaut** | Bloquant (MVC) | Réactif (event loop) | **VT** | Réactif (event loop) | Réactif (event loop) | Bloquant (Servlet) |
| **Effort de migration** | Minimum (1 ligne) | Modéré (annoter) | Migrer depuis 3.x | Modéré (annoter) | Faible (option) | Modéré (executors) |
| **Maturité du support VT** | Stable depuis 3.2 | Stable | Cœur du framework | Stable + Loom carrier expérimental | Stable | Récent (Jakarta EE 11) |
| **Écosystème** | Énorme | Grand | Moyen | Moyen | Moyen | Grand (legacy entreprise) |
| **GraalVM native** | Bon | Excellent | Excellent | Excellent | Bon | Variable selon serveur |

### Les deux modes philosophiques principaux

**Mode A — "Tout en VT par défaut"** (Spring Boot, Helidon)
- Le serveur web a été pensé pour le bloquant dès le départ
- Activer les VTs = améliorer ce qui existait
- Cohérent : un seul modèle dans toute l'app

**Mode B — "VT en option, sur fond d'event loop"** (Quarkus, Micronaut, Vert.x)
- Le framework a été pensé pour le réactif/non-bloquant
- VT est une alternative pour les cas où le bloquant est plus simple
- Hybride : event loop pour les choses non-bloquantes, VT pour les choses bloquantes

Aucun mode n'est universellement meilleur. Le mode A est plus simple. Le mode B offre plus de flexibilité pour des architectures hétérogènes.

---

## 9. Lequel choisir en 2026 ?

### Si tu pars d'une app Spring existante
→ **Spring Boot 3.2+ avec `spring.threads.virtual.enabled=true`**. Migration zéro effort, écosystème inégalé.

### Si tu fais des microservices cloud-native avec GraalVM
→ **Helidon 4** si tu veux le modèle VT-natif le plus pur, **Quarkus** si tu veux écosystème + VT + native, ou **Micronaut** si AOT + démarrage rapide.

### Si tu as une app Vert.x déjà en place
→ **Vert.x avec ThreadingModel.VIRTUAL_THREAD** sur les Verticles où le bloquant est plus simple à coder. Garde l'event loop pour le reste.

### Si tu es sur Jakarta EE (WildFly, OpenLiberty, Payara)
→ **Jakarta EE 11 + Jakarta Concurrency 3.1**. Plus lent à arriver, mais c'est la voie spec officielle de l'écosystème entreprise.

### Si tu veux le contrôle granulaire le plus fin
→ **Quarkus avec `@RunOnVirtualThread`** ou **Micronaut avec `@ExecuteOn`**. Permettent de mixer event-loop et VT méthode par méthode.

### Si tu pars from scratch et veux le moins de complexité
→ **Spring Boot** (simplicité de l'écosystème) ou **Helidon** (simplicité du modèle).

### Ce qu'il faut retenir

1. **Spring Boot est l'option la plus simple** pour activer les VTs sur une app existante. Un flag, c'est tout.

2. **Helidon 4 est unique** : c'est le seul framework qui a fait des VTs son modèle par défaut, en réécrivant son serveur from scratch. Si tu veux du *« vrai » VT-natif*, c'est lui.

3. **Quarkus et Micronaut sont conceptuellement similaires** : opt-in granulaire par annotation, sur fond d'event loop. Quarkus a un avantage d'écosystème ; Micronaut a un avantage de tooling AOT.

4. **Vert.x reste fondamentalement réactif** — VT est une option, pas le modèle par défaut. Justifié par son public cible (apps qui exigent le maximum de débit avec event loop).

5. **Jakarta EE est plus lent à adopter** car il passe par la spec, mais c'est la voie *enterprise-grade* avec garantie de compatibilité long terme.

6. **Aucun framework ne te force à utiliser les VTs**. Tu peux toujours tomber sur du thread plateforme via `@ExecuteOn(PLATFORM)` (Helidon, Micronaut) ou des executors classiques (Spring, Quarkus, Jakarta).

---

## 10. Sources officielles

**Spring Boot**
- [Spring Blog — Runtime efficiency with Spring (oct. 2023)](https://spring.io/blog/2023/10/16/runtime-efficiency-with-spring/)
- [Spring Boot Reference — Virtual Threads](https://docs.spring.io/spring-boot/reference/features/task-execution-and-scheduling.html#features.task-execution-and-scheduling.virtual-threads)

**Quarkus**
- [Quarkus Virtual Threads Guide](https://quarkus.io/guides/virtual-threads)
- [GitHub Issue — Allow to enable virtual threads by default (#51031)](https://github.com/quarkusio/quarkus/issues/51031)
- [Quarkus Discussion — When Quarkus meets Virtual Threads](https://github.com/quarkusio/quarkus/discussions/36011)

**Helidon**
- [Helidon Official Site — Virtual threads by default](https://helidon.io/)
- [Inside.java — Virtual Threads in the Real World: Helidon (déc. 2025)](https://inside.java/2025/12/21/virtual-threads-robust-java-microservices/)
- [Helidon 4.1 — Adaptive concurrency limits](https://medium.com/helidon/helidon-4-1-4-released-77b45484a359)

**Micronaut**
- [Micronaut Blog — Transitioning to virtual threads (Loom carrier, juin 2025)](https://micronaut.io/2025/06/30/transitioning-to-virtual-threads-using-the-micronaut-loom-carrier/)
- [Micronaut 4.9.0 release notes](https://micronaut.io/2025/06/30/micronaut-framework-4-9-0-released/)

**Vert.x**
- [Vert.x Virtual Threads Incubator (2022)](https://vertx.io/blog/vertx-virtual-threads-incubator/)
- [Vert.x ThreadingModel documentation](https://vertx.io/docs/vertx-core/java/#_threading_model)

**Jakarta EE**
- [OpenLiberty — Jakarta EE 11 previews (mai 2024)](https://openliberty.io/blog/2024/05/07/24.0.0.5-beta.html)
- [Jakarta Concurrency 3.1 specification](https://jakarta.ee/specifications/concurrency/3.1/)
- [Payara Blog — Virtual Threads in a Jakarta EE Managed Context (oct. 2025)](https://blog.payara.fish/a-look-at-virtual-threads-in-a-jakarta-ee-managed-context)
