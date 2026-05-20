# Spring WebFlux à l'ère des virtual threads : inutile ou toujours pertinent ?

> Avec l'arrivée des virtual threads (Java 21, Spring Boot 3.2+), la promesse historique de WebFlux — *« scaler sans ajouter des threads »* — perd son caractère unique. Doit-on supprimer WebFlux de tous nos projets ? Réponse nuancée. Cet article fait le tri entre les cas où WebFlux est désormais sur-dimensionné et ceux où il reste irremplaçable.

## Table des matières

- [1. La question — pourquoi elle se pose en 2025-2026](#1-la-question--pourquoi-elle-se-pose-en-2025-2026)
- [2. WebFlux : pour quel problème il a été créé](#2-webflux--pour-quel-problème-il-a-été-créé)
- [3. Ce que les virtual threads changent — et ce qu'ils ne changent pas](#3-ce-que-les-virtual-threads-changent--et-ce-quils-ne-changent-pas)
- [4. La position officielle de Spring](#4-la-position-officielle-de-spring)
- [5. Les cas d'usage où WebFlux reste pertinent](#5-les-cas-dusage-où-webflux-reste-pertinent)
- [6. Les cas où WebFlux est probablement le mauvais choix maintenant](#6-les-cas-où-webflux-est-probablement-le-mauvais-choix-maintenant)
- [7. Comparaison côte à côte : le même endpoint dans les deux modèles](#7-comparaison-côte-à-côte--le-même-endpoint-dans-les-deux-modèles)
- [8. Tableau de décision rapide](#8-tableau-de-décision-rapide)
- [9. Ce qu'il faut retenir](#9-ce-quil-faut-retenir)

---

## 1. La question — pourquoi elle se pose en 2025-2026

Depuis Spring 5 (2017), WebFlux était LA réponse de l'écosystème Spring au problème de scalabilité des API HTTP. Le pitch était simple : *« avec un pool de 200 threads, vous ne pourrez jamais servir 10 000 requêtes simultanées qui attendent toutes la base ; passez en réactif »*.

Les équipes qui ont fait le pari ont obtenu la scalabilité — mais au prix d'une réécriture complète de leur code en `Mono` / `Flux`, d'une courbe d'apprentissage abrupte, et de stack traces que personne ne comprend.

Puis Java 21 est arrivé en septembre 2023, avec les virtual threads en *General Availability*. Spring Boot 3.2 (novembre 2023) a ajouté le support automatique via `spring.threads.virtual.enabled=true`. Tout à coup, **le code MVC classique bloquant pouvait scaler à des dizaines de milliers de requêtes concurrentes**, avec une seule ligne de configuration. Aucune réécriture.

La question naît naturellement : *« si je peux scaler du code séquentiel bloquant avec des virtual threads, pourquoi continuer à payer le coût cognitif du réactif ? »* Cet article répond.

---

## 2. WebFlux : pour quel problème il a été créé

Pour bien comprendre où WebFlux reste utile, il faut savoir ce qu'il résout vraiment. WebFlux apporte **quatre choses**, pas une seule :

### Apport n°1 — La scalabilité I/O sans pool de threads bloqués

C'est le pitch historique. Modèle event-loop façon Netty/Node.js : un petit nombre de threads (typiquement le nombre de cœurs) gère des milliers de connexions concurrentes en alternant entre elles dès qu'une attend une I/O.

### Apport n°2 — La backpressure native

Concept clé du réactif : le **consommateur** peut signaler au **producteur** *« ralentis, je ne suis plus capable de te suivre »*. Implémenté nativement dans Project Reactor via les méthodes `request(n)` du protocole Reactive Streams.

```java
// Le consommateur demande EXPLICITEMENT le nombre d'éléments qu'il veut
flux.subscribe(new Subscriber<>() {
    public void onSubscribe(Subscription s) {
        s.request(10);  // ◄── je peux en traiter 10 pour l'instant
    }
    public void onNext(Item item) {
        // ...
        if (canHandleMore()) {
            subscription.request(10);  // ◄── envoie-moi en 10 de plus
        }
    }
    // ...
});
```

C'est un mécanisme **end-to-end** : si la source est compatible (un broker Kafka, une BDD avec curseur réactif R2DBC, etc.), elle ne va pas lire en mémoire des millions de lignes avant que le consommateur soit prêt.

### Apport n°3 — Un modèle déclaratif de composition d'opérations asynchrones

```java
// Composition fluide de plusieurs appels async
Mono<OrderDetails> details = orderRepo.findById(id)
    .flatMap(order -> 
        Mono.zip(
            customerApi.fetch(order.customerId()),
            shippingApi.fetch(order.id())
        )
        .map(tuple -> new OrderDetails(order, tuple.getT1(), tuple.getT2()))
    )
    .timeout(Duration.ofSeconds(5))
    .retryWhen(Retry.backoff(3, Duration.ofMillis(100)))
    .onErrorResume(this::fallback);
```

Tout est exprimé comme une **chaîne de transformations** : timeout, retry, fallback, parallélisation, agrégation. C'est ce que les fans appellent *« code-as-data »* — la pipeline est un objet manipulable.

### Apport n°4 — Le streaming continu vers le client

Server-Sent Events, WebSockets, downloads de gros fichiers : WebFlux permet d'envoyer un flux d'éléments au client **un par un, au fil de l'eau**, sans bufferiser le tout en mémoire.

```java
@GetMapping(value = "/events", produces = MediaType.TEXT_EVENT_STREAM_VALUE)
public Flux<NotificationEvent> streamEvents() {
    return notificationService.subscribe();  // un flux infini, poussé au client
}
```

**Le point crucial** : ces quatre apports sont **distincts**. Les virtual threads en remplacent **un seul** (la scalabilité I/O). Les trois autres restent l'apanage du réactif.

---

## 3. Ce que les virtual threads changent — et ce qu'ils ne changent pas

### Ce qu'ils changent

Le **mode bloquant** redevient scalable. Pour des endpoints classiques *« lis une ligne en base, appelle une API externe, retourne du JSON »*, on peut désormais écrire du code séquentiel simple :

```java
// Spring MVC + virtual threads activé : ce code scale à des dizaines de
// milliers de requêtes concurrentes
@GetMapping("/orders/{id}")
public OrderDetails getOrder(@PathVariable Long id) {
    Order order = orderRepo.findById(id);          // attend ~50ms (JDBC)
    Customer cust = customerApi.fetch(order.customerId()); // attend ~80ms
    Shipping ship = shippingApi.fetch(order.id());         // attend ~70ms
    return new OrderDetails(order, cust, ship);
}
```

À l'exécution sur un virtual thread, pendant chaque `attend ~Xms`, le carrier est libéré pour servir d'autres requêtes. **Comportement runtime équivalent à du réactif, code complètement classique.**

### Ce qu'ils ne changent pas

- ❌ **Ils ne donnent pas de backpressure native**. Si tu lis 10 millions de lignes en base et que ton client est lent, ton serveur va bufferiser ou tomber en OOM. Le réactif gère ce cas par construction.

- ❌ **Ils ne donnent pas un modèle déclaratif de composition**. Si tu veux paralléliser 3 appels HTTP indépendants, il faut soit `StructuredTaskScope` (JDK 21 preview / JDK 25), soit `CompletableFuture`, soit Reactor — pas de syntaxe aussi fluide nativement.

- ❌ **Ils ne donnent pas le streaming continu**. Un endpoint annoté `@GetMapping` retourne **un** résultat. Pour streamer, il faut soit `ResponseBodyEmitter` (verbose), soit utiliser un sous-ensemble réactif **dans** un contrôleur MVC, soit passer à WebFlux.

- ❌ **Ils n'apportent rien de nouveau pour le CPU-bound**. Un calcul de 10 secondes reste un calcul de 10 secondes — sur thread plateforme ou virtual, c'est pareil.

---

## 4. La position officielle de Spring

Pour ne pas se baser sur des opinions de blogueurs, voici ce que l'équipe Spring elle-même dit, dans le [blog officiel spring.io](https://spring.io/blog/2023/10/16/runtime-efficiency-with-spring/) (octobre 2023) :

> *« Spring MVC on a Servlet container is ideally positioned for Virtual Threads as an appealing solution for improving the scalability of traditional web applications. WebFlux server on the other hand provides an optimized reactive stack as an ideal fit with a Netty I/O setup, delivering equivalent runtime benefits through a different programming model. »*

Traduit : **les deux stacks coexistent volontairement**, parce qu'elles servent des modèles de programmation différents avec des bénéfices runtime équivalents. Spring n'a pas l'intention de déprécier WebFlux.

Et plus loin :

> *« For application-level concurrency (e.g. sending multiple remote HTTP requests, potentially streamed, and combine the result), […] WebFlux and reactive APIs like Reactor have an unmatched added value for the time being. »*

Donc l'équipe Spring reconnaît elle-même : **dès qu'on a besoin de composer des opérations async complexes (parallélisme, streaming, agrégation), le réactif garde un avantage**.

Enfin :

> *« Note that you do not have to choose one or the other since Spring MVC provides optional reactive support as well. »*

C'est le point souvent oublié : **Spring MVC peut renvoyer des `Mono` et des `Flux`**. On peut faire du MVC avec des virtual threads PARTOUT et ne réserver Reactor qu'aux endpoints qui en bénéficient vraiment.

---

## 5. Les cas d'usage où WebFlux reste pertinent

Voici les **sept cas concrets** où WebFlux (ou au moins Project Reactor) garde une vraie valeur ajoutée en 2025-2026, même avec les virtual threads disponibles.

### 5.1 — Streaming de données (SSE, gros downloads, exports)

Tout ce qui produit un **flux continu** d'éléments vers le client : Server-Sent Events pour notifier en temps réel, export d'un million de lignes en CSV au fil de l'eau, dashboards de métriques live.

```java
// SSE pour notifier des événements en temps réel
@GetMapping(value = "/notifications", produces = MediaType.TEXT_EVENT_STREAM_VALUE)
public Flux<NotificationEvent> stream(@RequestParam String userId) {
    return notificationService.subscribe(userId)
        .timeout(Duration.ofMinutes(30))
        .doOnCancel(() -> log.info("Client disconnected: {}", userId));
}
```

Avec MVC + VT, faire la même chose nécessiterait `ResponseBodyEmitter` ou `SseEmitter` — possible mais verbeux et moins idiomatique.

### 5.2 — Backpressure end-to-end nécessaire

Cas typique : tu lis **un curseur de plusieurs millions de lignes** en base, tu transformes chaque ligne, tu l'écris dans un fichier ou un autre système. Si le consommateur (le fichier d'écriture, l'API aval) est plus lent que le producteur (la base), tu **dois** avoir un mécanisme pour ralentir la source — sinon tu charges tout en mémoire et tu crashes.

```java
// Lecture d'un curseur réactif avec contrôle de débit naturel
@GetMapping(value = "/export", produces = MediaType.APPLICATION_NDJSON_VALUE)
public Flux<OrderDto> exportAllOrders() {
    return orderRepo.findAll()              // R2DBC : pousse au rythme du consommateur
        .map(this::toDto)
        .delayElements(Duration.ofMillis(1)) // exemple : throttle
        ;
}
```

Avec MVC + VT et JDBC bloquant, tu lirais soit tout en mémoire (`findAll().toList()` → OOM), soit avec un curseur JDBC streaming + pagination manuelle. Faisable, mais nettement plus complexe.

### 5.3 — WebSockets et flux bidirectionnels long-living

WebSockets, chat, dashboards collaboratifs, jeux en ligne. Connexions qui restent ouvertes longtemps, échanges bidirectionnels, broadcast à plusieurs clients.

WebFlux a un excellent support des WebSockets via Reactor Netty. Spring MVC supporte aussi les WebSockets mais l'intégration est moins fluide pour des flux complexes.

### 5.4 — Spring Cloud Gateway (et autres reverse-proxies)

Spring Cloud Gateway est **construit sur WebFlux**. Sa raison d'être : gérer beaucoup de connexions simultanées, transformer les requêtes au vol, agréger plusieurs back-ends. C'est exactement l'architecture event-loop qui brille — et les virtual threads ne changent rien à ça.

Si tu fais une passerelle d'API, **garde Spring Cloud Gateway**. Il n'y a pas d'alternative MVC à utiliser sur ce périmètre.

### 5.5 — Pipelines de transformation complexes avec composition

Quand ta logique métier est une chaîne d'étapes asynchrones avec des opérations comme :
- **timeout** par étape ou global
- **retry** avec backoff exponentiel
- **circuit breaker**
- **parallélisme** entre étapes indépendantes
- **agrégation** de plusieurs sources
- **fallback** en cas d'erreur sur une branche

Reactor exprime cela en un seul pipeline lisible. L'équivalent en code séquentiel devient verbeux et entremêlé d'exceptions.

```java
// Cette composition est très naturelle en Reactor
Mono<Result> result = stepA()
    .timeout(Duration.ofSeconds(2))
    .retryWhen(Retry.backoff(3, Duration.ofMillis(100)))
    .flatMap(a -> Mono.zip(stepB(a), stepC(a)))
    .map(tuple -> combine(tuple.getT1(), tuple.getT2()))
    .onErrorResume(StepFailureException.class, ex -> fallback(ex));
```

Avec MVC + VT et `try/catch`, c'est faisable mais beaucoup moins lisible. `StructuredTaskScope` (JDK 21 preview, finalisé en JDK 25) aide pour le parallélisme — mais pas pour retry/timeout/fallback déclaratifs.

### 5.6 — Stack entièrement réactive (R2DBC + clients réactifs)

Si ton application est **réactive de bout en bout** — base de données via R2DBC, clients HTTP via WebClient, broker Kafka via reactor-kafka — alors la backpressure et le non-blocage sont effectifs partout. C'est rare en pratique (la plupart des stacks restent en JDBC), mais quand ça l'est, WebFlux donne son plein potentiel.

> **Attention au piège du mélange** : un endpoint WebFlux qui appelle du JDBC classique va **bloquer un thread Netty** — c'est le contraire du but recherché. Soit on est entièrement réactif, soit on revient sur MVC + VT.

### 5.7 — Microservices à très forte concurrence et faible empreinte mémoire

Pour des microservices qui doivent tenir **plusieurs centaines de milliers de connexions ouvertes** avec un footprint mémoire minimal (containers serverless, fonctions, edge computing), WebFlux avec Netty a une empreinte mémoire et CPU plus prédictible que MVC + VT.

Avec les VTs, les **stack chunks** vivent sur le heap — ce qui augmente la pression GC sur les très gros nombres de connexions. WebFlux avec Netty utilise un nombre fixe de threads event-loop avec très peu d'allocation par connexion.

**À nuancer** : pour la plupart des cas, MVC + VT est suffisant. C'est seulement aux extrêmes (>100k connexions simultanées par instance) que la différence devient mesurable.

### Bonus — RSocket et Project Reactor en tant que librairie

[RSocket](https://rsocket.io/) est un protocole binaire alternatif à HTTP/REST, conçu pour le bi-directionnel et le streaming. Il est nativement basé sur Reactor. Si tu utilises RSocket, tu es de fait dans l'écosystème réactif.

Aussi : **Project Reactor lui-même** (séparé de WebFlux) est utilisable comme librairie dans n'importe quelle application MVC. Tu peux faire du MVC + VT pour 95 % des endpoints, et utiliser `Mono`/`Flux` pour les rares cas où la composition réactive est utile, sans passer toute l'app en WebFlux.

---

## 6. Les cas où WebFlux est probablement le mauvais choix maintenant

À l'inverse, voici les cas où **continuer avec WebFlux n'a plus de justification technique** depuis l'arrivée des virtual threads.

### 6.1 — API REST CRUD classique

`GET /orders/{id}` → lire en base → retourner du JSON. `POST /orders` → valider → écrire en base → retourner 201. Aucun streaming, aucune composition complexe, aucune backpressure. Avec MVC + VT, c'est **plus simple, plus court à écrire, plus facile à déboguer**, et la scalabilité est équivalente.

### 6.2 — Application avec JPA / JDBC (driver bloquant)

Si ta source de données est JPA ou JDBC classique (95 % des cas en entreprise), passer en WebFlux te force à `Mono.fromCallable(...).subscribeOn(Schedulers.boundedElastic())` à chaque accès BDD. C'est **du faux réactif** : tu bloques un thread de l'`elastic`, tu perds la backpressure end-to-end, tu n'as plus que le coût cognitif sans le bénéfice. Reste sur MVC + VT.

### 6.3 — Stack mixte réactive + bloquante

Si une partie de ton appli est réactive et l'autre bloquante, **la backpressure ne fonctionne plus end-to-end**. C'est pire que les deux extrêmes purs. Décide : soit tout MVC + VT (simple et scalable), soit tout réactif (complexe mais avec les vrais bénéfices).

### 6.4 — Équipe peu expérimentée en réactif

Le coût caché de WebFlux n'est pas dans le code initial. Il est dans :
- Les développeurs juniors qui ne comprennent pas les opérateurs Reactor
- Les bugs subtils de `subscribe()` manquant ou `block()` au mauvais endroit
- Les stack traces où le code utilisateur apparaît au milieu de 30 frames Reactor
- Les revues de code longues à cause de la spécificité du modèle

Si l'équipe n'a pas une formation solide en réactif, **MVC + VT évite tous ces coûts** et donne 80 % du bénéfice scalabilité.

### 6.5 — Latence faible avec peu de concurrence

Pour une API interne avec 100 req/s, WebFlux n'apporte **aucun bénéfice runtime** mesurable — mais coûte en complexité. MVC suffit largement, avec ou sans virtual threads.

---

## 7. Comparaison côte à côte : le même endpoint dans les deux modèles

Le même endpoint *« récupérer une commande avec ses détails customer et shipping »* dans les deux styles.

### Avec Spring MVC + Virtual Threads (Spring Boot 3.2+)

```java
// application.properties
// spring.threads.virtual.enabled=true

@RestController
@RequestMapping("/api/orders")
public class OrderController {

    private final OrderRepository orderRepo;
    private final CustomerApiClient customerApi;
    private final ShippingApiClient shippingApi;

    public OrderController(OrderRepository orderRepo,
                            CustomerApiClient customerApi,
                            ShippingApiClient shippingApi) {
        this.orderRepo = orderRepo;
        this.customerApi = customerApi;
        this.shippingApi = shippingApi;
    }

    @GetMapping("/{id}")
    public OrderDetails getOrder(@PathVariable Long id) {
        Order order = orderRepo.findById(id)
            .orElseThrow(() -> new NotFoundException(id));
        
        Customer customer = customerApi.fetch(order.customerId());
        Shipping shipping = shippingApi.fetch(order.id());
        
        return new OrderDetails(order, customer, shipping);
    }
}
```

**Caractéristiques** :
- 14 lignes, lisible de haut en bas
- Stack trace en cas d'exception : courte, claire
- Débogueur : ligne par ligne comme du code normal
- Les 3 appels sont **séquentiels** (pas parallélisés)
- Scale à des dizaines de milliers de requêtes concurrentes grâce aux VTs

### Avec Spring WebFlux

```java
@RestController
@RequestMapping("/api/orders")
public class OrderController {

    private final OrderReactiveRepository orderRepo;
    private final CustomerApiClient customerApi;
    private final ShippingApiClient shippingApi;

    public OrderController(OrderReactiveRepository orderRepo,
                           CustomerApiClient customerApi,
                           ShippingApiClient shippingApi) {
        this.orderRepo = orderRepo;
        this.customerApi = customerApi;
        this.shippingApi = shippingApi;
    }

    @GetMapping("/{id}")
    public Mono<OrderDetails> getOrder(@PathVariable Long id) {
        return orderRepo.findById(id)
            .switchIfEmpty(Mono.error(new NotFoundException(id)))
            .flatMap(order -> 
                Mono.zip(
                    customerApi.fetch(order.customerId()),  // ◄── parallèle
                    shippingApi.fetch(order.id())            // ◄── parallèle
                )
                .map(tuple -> new OrderDetails(order, tuple.getT1(), tuple.getT2()))
            );
    }
}
```

**Caractéristiques** :
- 14 lignes aussi, mais avec une syntaxe Reactor
- Les 2 derniers appels sont **parallélisés naturellement** via `Mono.zip` — gain de latence
- Stack trace en cas d'exception : longue, avec des frames Reactor
- Débogueur : nécessite des plugins ou de bonnes connaissances Reactor
- Scale aussi à des dizaines de milliers de requêtes concurrentes

### Le verdict de cette comparaison

- Si tu veux **paralléliser explicitement les appels** : WebFlux le fait élégamment avec `Mono.zip`.
- Si tu veux **rester en code séquentiel simple** : MVC + VT est plus court mentalement.

> 📌 **À noter** : on peut aussi paralléliser en MVC + VT, mais c'est plus verbeux avec `StructuredTaskScope` (JDK 21 preview / JDK 25 stable) ou des `CompletableFuture`. Si la parallélisation est centrale, WebFlux est plus naturel.

---

## 8. Tableau de décision rapide

| Cas | Recommandation |
|---|---|
| API REST CRUD classique, BDD JPA/JDBC | ✅ **MVC + VT** |
| API qui agrège plusieurs back-ends avec timeout/retry/parallélisme | ⚖️ **WebFlux** (composition naturelle), sinon MVC + VT + StructuredTaskScope |
| Streaming de millions de lignes en NDJSON / CSV | ✅ **WebFlux** (backpressure) |
| Server-Sent Events, dashboards live, WebSockets | ✅ **WebFlux** ou MVC + `SseEmitter` selon complexité |
| Passerelle d'API (reverse proxy intelligent) | ✅ **Spring Cloud Gateway** (= WebFlux) |
| Microservice serverless / edge avec >100k connexions simultanées | ✅ **WebFlux + Netty** |
| Microservice classique <10k req/s | ✅ **MVC + VT** |
| Équipe junior, pas de formation réactif | ✅ **MVC + VT** |
| Stack mixte (JPA + WebFlux) | ❌ **Anti-pattern** : choisir soit MVC + VT, soit tout réactif |
| Calcul CPU-bound (encodage, ML, traitement intensif) | ⚪ Ni l'un ni l'autre : pool de threads plateforme dédié |
| RSocket | ✅ **WebFlux** (RSocket utilise Reactor) |

**Règle simple à retenir** :

> *« Par défaut, **MVC + virtual threads**. Sortez vers WebFlux uniquement si vous avez un besoin réel parmi : streaming, backpressure end-to-end, composition réactive complexe, ou stack entièrement réactive. »*

---

## 9. Ce qu'il faut retenir

1. **WebFlux n'est PAS rendu inutile par les virtual threads** — mais l'argument historique principal qui le motivait (scalabilité I/O avec peu de threads) est maintenant disponible sans réécriture, dans Spring MVC + VT. Spring Boot 3.2+ active les virtual threads avec une seule ligne : `spring.threads.virtual.enabled=true`.

2. **WebFlux apporte quatre choses, pas une**. Les virtual threads en remplacent **une seule** (la scalabilité I/O). Les trois autres — **backpressure native**, **modèle déclaratif de composition asynchrone**, **streaming continu** — restent l'apanage du réactif. Si tu en as besoin, WebFlux garde tout son intérêt.

3. **La position officielle de Spring** est claire : les deux stacks coexistent volontairement. MVC + VT pour le code séquentiel scalable, WebFlux pour le réactif. Aucune dépréciation prévue.

4. **Les vrais cas WebFlux** sont : SSE/WebSockets long-living, pipelines complexes avec timeout/retry/parallélisme déclaratifs, streaming de gros volumes avec backpressure, Spring Cloud Gateway, RSocket, stack entièrement réactive (R2DBC + WebClient + Kafka reactor).

5. **Les fausses raisons de garder WebFlux** : *« on l'a déjà »* (coût de migration justifié si on est sur du CRUD bloquant), *« c'est plus moderne »* (le moderne aujourd'hui c'est plutôt MVC + VT pour les CRUD), *« ça scale mieux »* (vrai en 2017, faux en 2026 sur la majorité des workloads).

6. **Tu peux mélanger intelligemment** : Spring MVC supporte les types réactifs `Mono`/`Flux` en retour de contrôleur. Tu peux faire MVC + VT pour 95 % de tes endpoints, et utiliser Reactor uniquement pour les rares cas où sa valeur ajoutée est claire — sans passer toute l'application en WebFlux.

7. **Le piège à éviter absolument** : la stack mixte réactive + bloquante (WebFlux + JPA, par exemple). Tu perds la backpressure end-to-end, tu paies le coût cognitif du réactif, sans gagner ses bénéfices. Soit tout MVC + VT (simple), soit tout réactif (complexe mais justifié).

---

## Sources officielles

- [Spring blog — Runtime efficiency with Spring](https://spring.io/blog/2023/10/16/runtime-efficiency-with-spring/) — position officielle de l'équipe Spring sur la coexistence MVC + VT et WebFlux
- [JEP 444 — Virtual Threads](https://openjdk.org/jeps/444) — spécification officielle des virtual threads
- [Spring Framework Reference — Web on Reactive Stack](https://docs.spring.io/spring-framework/reference/web/webflux.html) — documentation officielle de WebFlux
- [Spring Boot Reference — Virtual Threads](https://docs.spring.io/spring-boot/reference/features/task-execution-and-scheduling.html#features.task-execution-and-scheduling.virtual-threads) — configuration des VTs dans Spring Boot
- [Reactive Streams Specification](https://www.reactive-streams.org/) — la spec de backpressure utilisée par Reactor
