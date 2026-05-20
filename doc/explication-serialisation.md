# La sérialisation : ce que c'est, pourquoi c'est coûteux, pourquoi on n'en a pas besoin entre threads

> Quand on dit *"passer un objet par référence entre threads est gratuit"* et *"passer un objet entre processus impose une sérialisation"*, on touche au cœur de la différence entre les deux modèles. Cet article explique en profondeur ce qu'est la sérialisation, pourquoi elle existe, pourquoi son coût peut être 100 000× supérieur à un simple passage de référence, et comment ce coût dicte les choix d'architecture.

---

## Table des matières

- [1. De quoi on parle](#1-de-quoi-on-parle)
- [2. Pourquoi ça existe — Le problème fondamental](#2-pourquoi-ça-existe--le-problème-fondamental)
- [3. Explication progressive — Du simple au complexe](#3-explication-progressive--du-simple-au-complexe)
- [4. Schéma : un objet en mémoire versus un objet sérialisé](#4-schéma--un-objet-en-mémoire-versus-un-objet-sérialisé)
- [5. Quand on a besoin de sérialiser (et quand pas)](#5-quand-on-a-besoin-de-sérialiser-et-quand-pas)
- [6. Le coût en chiffres](#6-le-coût-en-chiffres)
- [7. Les formats de sérialisation et leurs compromis](#7-les-formats-de-sérialisation-et-leurs-compromis)
- [8. Pièges classiques](#8-pièges-classiques)
- [9. Ce qu'il faut retenir](#9-ce-quil-faut-retenir)

---

## 1. De quoi on parle

**Sérialiser un objet, c'est le transformer en une séquence d'octets autonome** qu'on peut transporter (par réseau, par pipe, par fichier) ou stocker (sur disque, en cache). **Désérialiser, c'est l'opération inverse** : reconstruire un objet équivalent à partir de cette séquence d'octets.

Concrètement, voici un exemple en Java :

```java
record Order(int id, String sku, double amount) {}

Order o = new Order(123, "ABC", 99.99);

// Sérialisation en JSON
String json = objectMapper.writeValueAsString(o);
// json vaut : {"id":123,"sku":"ABC","amount":99.99}

// Désérialisation depuis JSON
Order o2 = objectMapper.readValue(json, Order.class);
// o2 est un NOUVEL objet Order, avec les mêmes valeurs que o
// mais à une adresse mémoire différente
```

Les deux objets `o` et `o2` ont **les mêmes valeurs** mais sont **deux objets physiques différents** en mémoire. Entre les deux, on est passé par une représentation **textuelle ou binaire** qui n'est plus du tout un objet Java — c'est juste des octets.

> **Analogie de départ.** Comparons deux façons de transmettre un livre à un ami. Si vous êtes dans la même pièce, vous le lui tendez en main propre, c'est instantané. Si votre ami est à 1000 km, vous devez d'abord **emballer le livre dans un colis** (sérialiser), l'envoyer par la poste (transport), et lui de l'autre côté doit **ouvrir le colis et récupérer le livre** (désérialiser). Le livre arrivé n'est pas physiquement le même objet — c'est une copie identique en contenu. Le processus d'emballage + transport + déballage prend du temps, contrairement au passage de main en main.

C'est exactement la différence entre passer un objet entre threads (en main propre) et entre processus (par colis).

---

## 2. Pourquoi ça existe — Le problème fondamental

Pour comprendre pourquoi la sérialisation est nécessaire dans certains cas, il faut comprendre **ce qu'est réellement un objet en mémoire** et ce qu'est une **référence**.

### Un objet en mémoire = une structure à une adresse

Quand vous écrivez `Order o = new Order(123, "ABC", 99.99)`, la JVM :

1. **Alloue de la mémoire** dans le heap pour stocker la structure de l'Order. Disons que ça tombe à l'adresse `0x7f5a3b2c8000`.
2. **Initialise les champs** : `id=123` quelque part dans cette zone, `sku=...` qui est lui-même une **référence** vers un autre objet `String` à une autre adresse, etc.
3. **Place la variable `o`** (qui est elle-même en mémoire — sur la stack du thread, ou dans un autre objet du heap) à pointer vers `0x7f5a3b2c8000`.

Donc en Java, **une référence (`Order o`) est essentiellement un pointeur** : une adresse mémoire dans l'espace d'adressage du processus.

### Pourquoi un pointeur ne traverse pas une frontière de processus

Rappel du modèle vu dans les articles précédents : chaque processus a son **propre espace d'adressage virtuel**. L'adresse `0x7f5a3b2c8000` dans le processus A n'a **aucune signification cohérente** dans le processus B :

- Dans le processus A, cette adresse pointe vers l'objet `Order` créé.
- Dans le processus B, cette même valeur numérique `0x7f5a3b2c8000` peut pointer vers : rien du tout (page non mappée → segfault), une autre structure, du code, n'importe quoi.

```
   PROCESSUS A (PID 5000)              PROCESSUS B (PID 5001)
   ┌──────────────────────────┐        ┌──────────────────────────┐
   │  Heap de A               │        │  Heap de B               │
   │                          │        │                          │
   │  0x7f5a3b2c8000:         │        │  0x7f5a3b2c8000:         │
   │  ┌────────────────────┐  │        │  ┌────────────────────┐  │
   │  │ Order              │  │        │  │ ???                │  │
   │  │  id = 123           │  │        │  │ (autre chose ou    │  │
   │  │  sku = → 0x...A20  │  │        │  │  rien du tout)     │  │
   │  │  amount = 99.99     │  │        │  └────────────────────┘  │
   │  └────────────────────┘  │        │                          │
   └──────────────────────────┘        └──────────────────────────┘

   Envoyer le pointeur 0x7f5a3b2c8000 de A à B est INUTILE.
   Cette adresse ne désigne pas le même objet de l'autre côté.
```

Conclusion : pour transmettre un objet de A à B, il faut envoyer **les valeurs effectives** de tous ses champs, pas la référence. Et comme l'objet peut référencer d'autres objets (`sku` est une `String`, `items` est une `List<Item>`…), il faut **parcourir tout le graphe** d'objets référencés et en envoyer aussi les valeurs.

C'est exactement ce que fait la sérialisation : **transformer un graphe d'objets indexé par adresses en une représentation linéaire et auto-contenue**.

### Et entre threads ?

Deux threads du même processus partagent le même espace d'adressage. L'adresse `0x7f5a3b2c8000` désigne la même chose pour les deux. Donc **passer une référence est gratuit** : on copie une valeur d'adresse de 8 octets, qui reste valide pour le receveur.

C'est tout le sens de la phrase **"gratuit, pas de sérialisation"** quand on parle de communication entre threads.

---

## 3. Explication progressive — Du simple au complexe

### Couche 1 — La définition en 30 secondes

Sérialiser = **transformer un objet Java en quelque chose qui peut être envoyé ou stocké**, parce que sa forme native (avec ses pointeurs vers d'autres objets) n'est valable que dans la mémoire du processus qui l'a créé.

Désérialiser = reconstruire un objet Java à partir de cette forme transportable.

### Couche 2 — Le mécanisme technique

Le sérialiseur effectue trois choses :

1. **Parcourir le graphe d'objets** — partant de l'objet racine, descendre dans tous les champs, suivre toutes les références. Détecter les cycles éventuels.

2. **Encoder chaque valeur** selon le format choisi : un `int` devient 4 octets binaires ou les caractères `"123"` selon que c'est binaire ou texte ; une `String` devient une séquence d'octets précédée de sa longueur ; un `LocalDateTime` devient une string ISO-8601 ou une paire d'entiers, selon le sérialiseur.

3. **Produire un flux d'octets auto-contenu** : un tableau de bytes, une chaîne UTF-8, ou un buffer envoyé directement sur un socket.

À la réception (désérialisation), le processus inverse :

1. **Parser** la séquence d'octets selon les règles du format.
2. **Reconstruire** les valeurs primitives (`int`, `double`, etc.).
3. **Réallouer** les objets dans le heap du processus destinataire.
4. **Reconnecter** les références internes (si l'objet A référence B, recréer A et B en deux objets distincts dans le nouveau heap, puis pointer A vers B dans ce heap).

### Couche 3 — Exemple complet avec un graphe d'objets

```java
record Item(String name, double price) {}
record Order(int id, String customer, List<Item> items) {}

Order o = new Order(123, "Alice",
    List.of(
        new Item("Book", 19.99),
        new Item("Pen", 2.50)
    )
);

// Sérialisation Jackson en JSON
String json = mapper.writeValueAsString(o);

// json contient :
// {
//   "id": 123,
//   "customer": "Alice",
//   "items": [
//     {"name": "Book", "price": 19.99},
//     {"name": "Pen", "price": 2.50}
//   ]
// }
```

Le sérialiseur a parcouru :
1. L'`Order` racine.
2. Ses champs `id` (int → 123), `customer` (String → "Alice"), `items` (List → tableau JSON).
3. Pour chaque élément de la liste, descendu dans l'`Item` et sérialisé ses champs.

Le résultat est **plat** : pas de pointeur, pas d'adresse, juste une suite de caractères qui décrit la structure de manière auto-contenue.

À la désérialisation côté receveur :

```java
Order o2 = mapper.readValue(json, Order.class);
// o2.id() == 123
// o2.customer().equals("Alice")
// o2.items().size() == 2
// o2.items().get(0).name().equals("Book")
```

`o2` est un nouvel objet alloué dans le heap du receveur. Aucun lien avec l'`o` original — c'est une copie identique en contenu mais physiquement distincte.

---

## 4. Schéma : un objet en mémoire versus un objet sérialisé

### Vue mémoire d'un objet — graphe avec adresses

```
EN MÉMOIRE (heap du processus A)
────────────────────────────────

  Variable locale o (sur la stack du thread)
      │
      ▼
  0x7f5a3b2c8000
  ┌─────────────────────────────┐
  │  Order                      │
  │  ──────                      │
  │  id      = 123              │  (int : 4 octets directement)
  │  customer = → 0x7f5a3b2cA20 │  (référence vers une String)
  │  items   = → 0x7f5a3b2cC40 │  (référence vers une List)
  └─────────────────────────────┘
        │                  │
        ▼                  ▼
  0x7f5a3b2cA20      0x7f5a3b2cC40
  ┌──────────┐       ┌─────────────────┐
  │ String   │       │ ArrayList       │
  │ "Alice"  │       │ size = 2        │
  └──────────┘       │ elementData[]   │
                     │  [0] → 0x...E60 │
                     │  [1] → 0x...F80 │
                     └─────────────────┘
                            │       │
                            ▼       ▼
                     0x...E60      0x...F80
                     ┌────────┐    ┌────────┐
                     │ Item   │    │ Item   │
                     │ "Book" │    │ "Pen"  │
                     │ 19.99  │    │ 2.50   │
                     └────────┘    └────────┘
```

Cinq objets distincts en mémoire, reliés par des pointeurs. Les adresses sont propres au processus A.

### Vue sérialisée du même objet — séquence linéaire

```
SÉRIALISÉ EN JSON (séquence d'octets transportable)
───────────────────────────────────────────────────

  {"id":123,"customer":"Alice","items":[{"name":"Book","price":19.99},{"name":"Pen","price":2.50}]}

  ↓ Une seule séquence de caractères/octets, lisible et auto-contenue.
  ↓ Aucun pointeur, aucune adresse mémoire.
  ↓ Peut traverser n'importe quel canal : pipe, socket, fichier, queue.
```

### Le passage de la frontière entre processus

```
PROCESSUS A (PID 5000)                              PROCESSUS B (PID 5001)
┌──────────────────────────────────┐                ┌──────────────────────────────────┐
│                                    │                │                                    │
│   Order o = new Order(123, ...)    │                │                                    │
│   o → 0x7f5a3b2c8000                │                │                                    │
│         (heap de A)                │                │                                    │
│                                    │                │                                    │
│   ▼ SÉRIALISATION                  │                │                                    │
│   String json = mapper             │                │                                    │
│       .writeValueAsString(o);      │                │                                    │
│                                    │                │                                    │
│   json = "{\"id\":123,...}"        │                │                                    │
└─────────┬──────────────────────────┘                └──────────────────────────────────┘
          │                                                          ▲
          │     pipe / socket / fichier / message queue              │
          │     (les octets traversent le noyau)                     │
          │                                                          │
          └──────────────────────────────────────────────────────────┘
                                       ▼
                            (les octets arrivent dans B)
                                       ▼
┌────────────────────────────────────────────────────────────────────────────────┐
│   ▼ DÉSÉRIALISATION                                                              │
│   Order o2 = mapper.readValue(json, Order.class);                              │
│   o2 → 0x7f9c8d4f1000  (adresse DIFFÉRENTE, dans le heap de B)                 │
│                                                                                   │
│   o2.id() == 123                                                                 │
│   o2.customer().equals("Alice")                                                  │
│   o2.items().size() == 2                                                         │
│                                                                                   │
│   = mêmes VALEURS que o, mais c'est un objet PHYSIQUEMENT DIFFÉRENT.            │
└────────────────────────────────────────────────────────────────────────────────┘
```

---

## 5. Quand on a besoin de sérialiser (et quand pas)

### On NE sérialise PAS (passage par référence direct, gratuit)

Dans tous ces cas, deux entités d'exécution partagent le même espace d'adressage, donc on peut passer un pointeur.

**Entre threads d'un même processus** :

```java
BlockingQueue<Order> queue = new LinkedBlockingQueue<>();

// Producer thread : place un pointeur dans la queue
queue.put(new Order(123, "Alice", items));

// Consumer thread (même JVM) : récupère le pointeur
Order o = queue.take();
System.out.println(o.customer());   // "Alice"

// Aucune conversion, aucune copie. La queue stocke des références (pointeurs).
```

**Dans une variable locale, un champ, un argument de méthode** :

```java
public void process(Order order) {     // 'order' est juste un pointeur passé sur la stack
    save(order);                       // même pointeur transmis à 'save'
}
```

**Dans une structure de données partagée en mémoire** : `ConcurrentHashMap`, `CopyOnWriteArrayList`, `AtomicReference`, etc.

### On DOIT sérialiser (passage par valeur, coût réel)

Dès qu'on franchit la frontière du processus ou qu'on persiste l'objet.

**Communication HTTP / REST** :

```java
@PostMapping("/orders")
public ResponseEntity<Order> create(@RequestBody Order order) {
    // À l'arrivée : Jackson désérialise le JSON du body en objet Order
    Order saved = orderService.save(order);
    return ResponseEntity.ok(saved);
    // Au retour : Jackson sérialise saved en JSON pour le client
}
```

**Appel gRPC / Protobuf** :

```java
OrderResponse resp = orderStub.create(
    OrderRequest.newBuilder().setCustomer("Alice").build()
);
// Sérialisation Protobuf à l'envoi, désérialisation à la réponse
```

**Persistance en base de données** : un ORM comme Hibernate ne sérialise pas en JSON, mais il convertit votre objet Java en valeurs de colonnes SQL — c'est conceptuellement la même chose (une forme de sérialisation vers le format de la DB).

**Cache distribué** :

```java
redisTemplate.opsForValue().set("order:123", order);
// Spring sérialise l'order (JSON, JDK serialization, ou Kryo selon config)
// avant d'envoyer à Redis. Redis stocke les octets.

Order o = (Order) redisTemplate.opsForValue().get("order:123");
// Désérialisation côté Java après réception des octets de Redis.
```

**Queues de messages (Kafka, RabbitMQ, SQS)** :

```java
kafkaTemplate.send("orders-topic", order);
// L'order est sérialisé (Avro, JSON, Protobuf) avant envoi à Kafka.
```

**Écriture sur disque** :

```java
Files.write(Path.of("order.json"), 
    mapper.writeValueAsBytes(order));
// Le format binaire d'un Order Java n'a aucun sens hors de la JVM courante.
// Il faut un format portable.
```

**Communication inter-processus locale** : pipes (`ProcessBuilder` → stdin/stdout), sockets Unix domain, shared memory avec format défini.

**Session HTTP distribuée** : si vous avez plusieurs instances Tomcat et que la session doit être accessible depuis n'importe laquelle, elle est sérialisée et stockée en commun (Redis, DB).

### Le cas hybride : shared memory

Il existe **une** façon pour deux processus de partager des objets sans sérialiser : la *shared memory* via `mmap` avec `MAP_SHARED`. Le noyau mappe la même région physique de RAM dans les deux espaces d'adressage. Mais :

- Il faut un **format binaire commun** prédéfini (pas de pointeurs internes qui dépendent du processus).
- Pas d'objets Java natifs (Java n'expose pas l'API mmap de bas niveau, sauf via FFM en JDK 22+).
- Utilisé en pratique pour des cas très spécifiques : Postgres shared buffers, Redis modules, communication temps réel.

Pour 99 % des applications Java, **partager des objets entre processus passe par la sérialisation**, point.

---

## 6. Le coût en chiffres

Voici les ordres de grandeur sur du matériel moderne pour un objet de complexité moyenne (~1 KB en JSON).

| Opération | Coût typique | Ratio vs référence |
|---|---|---|
| Passer une référence entre threads (même JVM) | **~0.3 ns** | 1× (référence) |
| Atomic operation (CAS) | ~3 ns | ×10 |
| Allocation d'un nouvel objet | ~10-50 ns | ×30-150 |
| Sérialisation Protobuf (1 KB) | ~2-5 µs | ×10 000 |
| Désérialisation Protobuf | ~3-8 µs | ×15 000 |
| Sérialisation JSON Jackson (1 KB) | ~5-20 µs | ×30 000 |
| Désérialisation JSON Jackson | ~10-30 µs | ×60 000 |
| Pipe IPC localhost (transport seul) | ~1-5 µs | ×5 000 |
| Socket TCP localhost (transport seul) | ~10-50 µs | ×50 000 |
| Requête HTTP localhost complète (sérialisation + transport) | ~100-500 µs | ×500 000 |
| Java native Serializable (1 KB) | ~50-200 µs | ×200 000 |
| Requête HTTP réseau LAN | ~1-5 ms | ×5 000 000 |
| Requête HTTP cross-region (Europe → US) | ~100-200 ms | ×500 000 000 |

### Lecture de ce tableau

- **Entre threads** : c'est gratuit, on est sur l'ordre de la nanoseconde.
- **Sérialisation** : à elle seule, c'est ~10 000× plus coûteux qu'une simple référence. Et c'est juste l'encodage en mémoire.
- **Transport IPC ou réseau** : ajoute encore ~5 000× au minimum.
- **Java Serializable natif** : 5 à 50× plus lent que JSON, et déconseillé pour des raisons de sécurité (RCE via gadgets). Considérez-le comme obsolète.
- **HTTP cross-region** : la latence réseau domine, mais la sérialisation reste un coût non négligeable au volume.

### Conséquences architecturales

Ces ordres de grandeur expliquent **directement** pourquoi :

- **Les monolithes sont plus rapides en interne** que les microservices équivalents. Un appel de méthode = quelques ns ; un appel REST = ~100 µs au mieux. Sur des chemins chauds, ça peut multiplier la latence par 1000.
- **Les architectures CQRS / event sourcing** prennent leur coût sérieux à grande échelle : chaque event sérialisé/désérialisé/stocké coûte.
- **Les caches in-memory** (Caffeine, EHCache local) battent toujours les caches distribués (Redis) en latence brute. On accepte le coût de Redis pour la disponibilité partagée.
- **Les langages "no GC" + zero-copy** (Rust + Cap'n Proto, par exemple) optimisent encore : pas de désérialisation, on parse les octets directement.

---

## 7. Les formats de sérialisation et leurs compromis

Tous les formats ne se valent pas. Voici les principaux choix avec leurs propriétés.

### Formats texte

**JSON** — Le plus universel.
- ✅ Lisible humainement, interopérable avec tous les langages, support natif partout (navigateurs, langages, outils).
- ❌ Verbeux, lent, pas typé fortement, pas de schéma natif.
- Cas d'usage : APIs REST publiques, configuration, débogage.

**XML** — Le grand-père.
- ✅ Schéma fort via XSD, namespaces, transformations XSLT.
- ❌ Très verbeux, parsing lourd.
- Cas d'usage : SOAP, intégrations entreprise legacy, documents.

**YAML** — Lisible, pour la configuration.
- ✅ Lisible, hiérarchique.
- ❌ Parsing ambigu (gotcha avec les booléens), peu performant.
- Cas d'usage : Kubernetes manifests, configuration applicative. Rarement pour des messages temps réel.

### Formats binaires avec schéma

**Protocol Buffers (Protobuf)** — Le standard de Google.
- ✅ Très compact, très rapide, schéma typé, compatibilité ascendante / descendante facile, support multi-langages.
- ❌ Pas lisible humainement, nécessite un `.proto` partagé et compilé.
- Cas d'usage : gRPC, communication interne haute-perf entre microservices.

**Apache Avro** — Schéma embarqué.
- ✅ Compact, schéma versionné, évolution du schéma en runtime.
- ❌ API moins ergonomique que Protobuf.
- Cas d'usage : Kafka, pipelines de données, data lake.

**Apache Thrift** — Alternative historique de Facebook.
- ✅ Multi-langages, support RPC natif.
- ❌ Moins populaire aujourd'hui que Protobuf.

### Formats binaires sans schéma

**MessagePack** — JSON compact.
- ✅ Format binaire de même structure que JSON, plus rapide et plus compact.
- ❌ Pas de schéma, donc pas de validation typée.

**CBOR (RFC 8949)** — Standard IETF.
- ✅ Compact, support des nombres flottants exacts, standard.
- ❌ Adoption moins large.

### Formats Java-spécifiques

**Kryo** — Le rapide pour Java.
- ✅ Très rapide (~5× plus que Java Serializable), support des graphes cycliques.
- ❌ Java-only, format propriétaire.
- Cas d'usage : caches Java (Hazelcast, Infinispan), Spark.

**Java Serializable (java.io.Serializable)** — Le natif historique.
- ❌ Lent, verbeux, **plein de failles de sécurité connues (RCE)**.
- Cas d'usage : à éviter, sauf si vous ne pouvez vraiment pas faire autrement.

**Hessian** — Alternative Java/Web Services.
- ✅ Plus rapide que Java Serializable, multi-langages.
- ❌ Aujourd'hui supplanté par Protobuf et Avro.

### Tableau de décision rapide

| Besoin | Choix recommandé |
|---|---|
| API publique REST | JSON (Jackson) |
| API interne entre microservices haute-perf | Protobuf + gRPC |
| Stream Kafka entre services internes | Avro avec Schema Registry |
| Cache distribué (Redis) | Protobuf ou Kryo |
| Cache Java embarqué (Caffeine local) | Pas de sérialisation, on partage la référence directement |
| Configuration | YAML |
| Log structuré pour ELK | JSON |
| Fichier binaire optimisé pour relecture | Protobuf ou Avro |

---

## 8. Pièges classiques

### 8.1 Le `LocalDateTime` et la timezone disparue

```java
record Event(String name, LocalDateTime when) {}

Event e = new Event("meeting", LocalDateTime.now());
String json = mapper.writeValueAsString(e);
// {"name":"meeting","when":"2025-05-14T10:30:00"}

// Pas d'info de timezone ! Si la déserialisation se fait sur une machine
// dans un autre fuseau, on peut interpréter cette heure différemment.
```

**Solution** : utiliser `ZonedDateTime` ou `Instant`, configurer Jackson avec `JavaTimeModule`, fixer un format ISO-8601 explicite.

### 8.2 Le polymorphisme cassé par défaut

```java
sealed interface Animal {}
record Dog(String name) implements Animal {}
record Cat(String name, int lives) implements Animal {}

Animal a = new Cat("Felix", 9);
String json = mapper.writeValueAsString(a);
// {"name":"Felix","lives":9}
// Aucune info sur le type concret. Impossible de désérialiser en Animal !
```

**Solution** : annotations `@JsonTypeInfo` + `@JsonSubTypes`, ou un champ `"type": "Cat"` explicite dans le JSON.

### 8.3 Les cycles dans le graphe d'objets

```java
class Parent { List<Child> children; }
class Child { Parent parent; }

// Si vous sérialisez un Parent, Jackson tombe en stack overflow :
// Parent → children → Child → parent → Parent → children → Child → ...
```

**Solutions** : annotation `@JsonManagedReference` / `@JsonBackReference` (Jackson), ou DTOs sans la référence inverse.

### 8.4 Les secrets sérialisés par accident

```java
record User(String name, String email, String passwordHash) {}

User u = userService.find(id);
return ResponseEntity.ok(u);
// Le passwordHash est exposé dans la réponse JSON !
```

**Solutions** : DTO dédié sans les champs sensibles (préféré), ou `@JsonIgnore` sur le champ. Vérifiez avant chaque mise en prod.

### 8.5 Le break de compatibilité entre versions

```java
// Version 1 du service
record Order(int id, String customer) {}

// Version 2 — un dev ajoute un champ
record Order(int id, String customer, double total) {}

// Si V2 envoie un JSON à V1 :
// {"id":123,"customer":"Alice","total":99.99}
// V1 ignore "total" (ou lève une erreur si configuration stricte).
// OK, on peut vivre avec.

// Si V1 envoie un JSON à V2 :
// {"id":123,"customer":"Alice"}
// V2 reçoit total=0.0 (default int) ou null selon la config. Bug subtil !
```

**Solutions** : Protobuf et Avro gèrent ça avec leurs schémas évolutifs. En JSON, prévoir des valeurs par défaut explicites, ou faire de la validation stricte avec messages clairs.

### 8.6 Les objets gigantesques

Sérialiser un objet de 100 Mo en JSON :

- ~500 ms à 2 s de CPU côté serveur.
- ~100-500 Mo de bytes en mémoire pour le buffer intermédiaire.
- Risque OutOfMemoryError si plusieurs requêtes en parallèle.

**Solutions** : streaming (Jackson streaming API), pagination, formats compacts (Protobuf), compression (gzip).

### 8.7 La déserialisation comme vecteur d'attaque

Java Serializable est tristement célèbre pour ses vulnérabilités (les "gadget chains"). Désérialiser des bytes non fiables peut déclencher l'exécution de code arbitraire (RCE).

**Règle** : ne **jamais** désérialiser de données venant d'une source non fiable. JSON est plus sûr (pas de gadget chains), mais reste prudent.

---

## 9. Ce qu'il faut retenir

1. **Sérialiser = transformer un objet en une séquence d'octets auto-contenue** pour pouvoir le transporter (réseau, IPC) ou le stocker (disque, cache). Désérialiser = reconstruire l'objet à partir de cette séquence. Le résultat est un **objet physiquement différent** dans la mémoire du receveur, avec les mêmes valeurs.

2. **La sérialisation existe parce que les références Java sont des pointeurs**, valides seulement dans l'espace d'adressage du processus qui les a créés. Pour franchir une frontière de processus (ou stocker hors de la mémoire), on doit envoyer les **valeurs**, pas les adresses.

3. **Entre threads du même processus, la sérialisation n'a aucun sens** : ils partagent l'espace d'adressage, donc passer un pointeur (≈ 0.3 ns) suffit. C'est le sens littéral de "communication gratuite entre threads". `BlockingQueue`, `ConcurrentHashMap`, champ partagé, argument de méthode — tout passe par référence.

4. **Le coût de la sérialisation est massif** comparé à un passage de référence. Sérialiser un objet de 1 KB en JSON prend ~10-30 µs ; le transmettre en local ajoute ~10-50 µs ; en réseau, ~1-5 ms. C'est **4 à 6 ordres de grandeur** au-dessus d'une référence in-process. C'est cette différence qui rend les appels locaux toujours préférables aux appels distants quand l'architecture le permet.

5. **Le format compte** : JSON pour la lisibilité et l'interop universelle ; Protobuf/Avro pour la perf et la compatibilité versionnée ; Kryo pour les caches Java-only ; éviter Java Serializable natif (lent et dangereux). Le choix dépend du couple (qui parle à qui ? quels langages ? quel niveau de perf ?).

6. **Les pièges classiques** : timezones perdues, polymorphisme non géré, cycles dans le graphe, secrets exposés, break de compatibilité entre versions, désérialisation comme vecteur d'attaque. Anticiper ces points dès la conception.

7. **Conséquence architecturale** : ce coût explique pourquoi un monolithe est plus rapide qu'une architecture microservices équivalente en interne (10-1000× sur certains chemins chauds), pourquoi les caches locaux battent les caches distribués en latence, et pourquoi les architectures réactives et événementielles imposent une discipline rigoureuse sur la taille et la fréquence des messages.

> **Test mental pour le coût** : à chaque fois que vos données franchissent une frontière (processus, machine, disque), demandez-vous *"combien de fois cet objet va être sérialisé/désérialisé sur le chemin complet ?"*. Pour une requête HTTP qui passe par un load balancer, votre service, un cache Redis, et une DB, ça peut atteindre 6-10 sérialisations cumulées. Sur des chemins critiques à haut débit, c'est le premier axe d'optimisation.
