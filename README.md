# vt-benchmark — Virtual Threads vs Threads classiques

Projet de benchmark **reproductible** comparant un endpoint Spring Boot avec et sans virtual threads (JDK 21). Mesure le **débit**, la **latence**, la **mémoire**, le **CPU** et le **nombre de threads** sous charge progressive. Génère des **courbes PNG** comparatives.

---

## Ce que le projet démontre

Sur un endpoint **I/O-bound** typique (1 lecture BDD + 1 appel HTTP externe), les virtual threads permettent à concurrence égale :

| Critère | Mode classique | Virtual threads |
|---|---|---|
| **Débit (req/s)** | Plafonné par la taille du pool Tomcat (~200) | Limité par la BDD / API aval, beaucoup plus élevé |
| **Latence sous forte charge** | Explose (les requêtes attendent un thread libre) | Reste stable |
| **Mémoire** | ~1 Mo par thread plateforme | Beaucoup plus léger par VT (quelques Ko) |
| **Threads OS vivants** | Croît avec la charge jusqu'au max du pool | Petit nombre constant (~nombre de cœurs) |

Les courbes générées montrent ces différences visuellement.

---

## Architecture

```
┌──────────────────────────────────────────────────────────────────┐
│                       Docker Compose                              │
│                                                                    │
│  ┌────────────┐    ┌────────────────────┐    ┌─────────────────┐ │
│  │ postgres   │    │ spring boot API    │    │ mock-external   │ │
│  │ port 5432  │◄───┤ port 8080          ├───►│ port 9000       │ │
│  │            │    │                    │    │ (FastAPI async) │ │
│  │ 10 000     │    │ • mode classic     │    │ latence ~100ms  │ │
│  │ orders     │    │   OU               │    │                 │ │
│  │ pg_sleep   │    │ • mode virtual     │    │                 │ │
│  │ 50ms       │    │                    │    │                 │ │
│  └────────────┘    └────────────────────┘    └─────────────────┘ │
└──────────────────────────────────────────────────────────────────┘
                                ▲
                                │ HTTP load test
                                │
                       ┌────────┴────────┐
                       │       k6        │  ramping 0 → 500 VUs
                       │  (load tester)  │  sur ~3 min 30
                       └─────────────────┘
                                │
                                │  écrit JSON
                                ▼
                       ┌─────────────────┐
                       │ Python +        │  Génère courbes PNG
                       │ matplotlib      │  (charts/*.png)
                       └─────────────────┘
```

### Endpoint testé

`GET /api/orders/{id}` exécute, dans l'ordre :

1. **Requête SQL** avec `pg_sleep(0.05)` → ~50 ms d'attente JDBC bloquante
2. **Appel HTTP** vers le mock → ~100 ms d'attente réseau bloquante
3. Retour du JSON agrégé

Total par requête : **~150 ms** dont la quasi-totalité est de l'**attente I/O**. C'est exactement le profil où les virtual threads brillent.

---

## Prérequis

- **Docker** + **Docker Compose** v2 (`docker compose ...`)
- **Python 3.9+** avec `pip` (pour les courbes)
- *(optionnel)* **k6** installé localement — sinon le script utilise l'image Docker officielle

Vérification rapide :

```bash
docker --version
docker compose version
python3 --version
```

---

## Démarrage rapide

```bash
# 1. Installer matplotlib pour les courbes
pip install -r analysis/requirements.txt

# 2. Lancer le benchmark complet (~10 minutes)
./run-benchmark.sh
```

Le script orchestre tout :
1. Démarre Postgres et le mock externe
2. Démarre l'API en mode `classic` → lance k6 → collecte les métriques
3. Redémarre l'API en mode `virtual` → relance k6 → collecte les métriques
4. Arrête tout et génère les courbes dans `charts/`

À la fin : **7 courbes PNG** dans `charts/` :

| Fichier | Ce qu'il montre |
|---|---|
| `01-throughput-over-time.png` | Débit (req/s) au fil du test, classic vs virtual |
| `02-latency-over-time.png` | Latence (p50 + p95) au fil du test, échelle log |
| `03-threads-over-time.png` | Nombre de threads plateforme vivants |
| `04-memory-over-time.png` | Mémoire heap utilisée (Mo) |
| `05-cpu-over-time.png` | Utilisation CPU process (%) |
| `06-summary-bars.png` | Récapitulatif barres : débit total, latence avg/p95/p99 |
| `07-native-thread-memory.png` | **Mémoire native des piles de threads** (Mo, hors heap) — la vraie économie des VTs, via Native Memory Tracking |

---

## Exécution manuelle (si tu veux jouer étape par étape)

### Lancer un seul mode

```bash
# Mode classic uniquement
MODE=classic docker compose up -d

# Vérifier la config active
curl http://localhost:8080/api/orders/thread-info
# → {"threadName":"http-nio-8080-exec-1","isVirtual":false,...}

# Faire un appel de test
curl http://localhost:8080/api/orders/42
```

```bash
# Stopper et basculer en virtual
docker compose down
MODE=virtual docker compose up -d
curl http://localhost:8080/api/orders/thread-info
# → {"threadName":"","isVirtual":true,...}
```

### Lancer k6 manuellement

```bash
# Avec k6 installé localement
k6 run \
    --out json=results/manual-k6-raw.json \
    --summary-export results/manual-k6-summary.json \
    --env API_URL=http://localhost:8080 \
    load-test/k6-script.js

# Ou via Docker
docker run --rm --network host \
    -v "$(pwd)/load-test:/scripts:ro" \
    -v "$(pwd)/results:/results" \
    grafana/k6:latest run \
    --out json=/results/manual-k6-raw.json \
    --summary-export /results/manual-k6-summary.json \
    --env API_URL=http://localhost:8080 \
    /scripts/k6-script.js
```

### Régénérer les courbes à partir des résultats existants

```bash
python3 analysis/generate_charts.py
```

---

## Comprendre les résultats attendus

### 1. Débit (chart 01)

```
   req/s
    │                    ╱─────────────────  virtual
    │                  ╱
    │                ╱
    │              ╱
    │  ──────────╱─────  ← classic plafonne ici
    │ ╱
    └────────────────────────────────► temps
       0    100   200   300   500 VUs
```

- **Classic** : monte linéairement jusqu'à ~1300 req/s, puis **plafonne** (200 threads × 1/0,15s).
- **Virtual** : continue de monter au-delà — limité seulement par les ressources aval (BDD, API mockée, CPU).

### 2. Latence (chart 02)

```
   ms (log)
    │
1000 │             ╱──── classic explose
    │           ╱
 100 │ ─────╱─────────── virtual reste stable autour de 150ms
    │
    └────────────────────────────────► temps
```

- **Classic** : dès que la concurrence dépasse 200 VUs, les requêtes en surplus attendent un thread → la latence p95 monte vite (queue Tomcat).
- **Virtual** : la latence reste proche du temps incompressible (~150 ms) car aucune requête n'attend un thread.

### 3. Threads plateforme (chart 03)

- **Classic** : `jvm.threads.live` monte jusqu'à ~250 (200 Tomcat + threads de fond).
- **Virtual** : reste autour de **~30-50** threads (carriers + threads de fond). Tous les virtual threads vivent sur le **heap**, pas comptés ici.

### 4. Mémoire (chart 04)

- **Classic** : `jvm.memory.used` reflète essentiellement les objets métier (les piles natives des 200 threads sont **hors heap**, dans la mémoire native).
- **Virtual** : `jvm.memory.used` est un peu plus élevé car les **stack chunks** des VTs vivent sur le heap. Le gain mémoire n'est pas dans le heap JVM mais dans la **mémoire native non-heap** (économie de centaines de Mo de piles natives).

### 5. CPU (chart 05)

Sur du I/O-bound, le CPU est sous-utilisé dans les deux modes. Mais le mode virtual atteint un **meilleur débit avec le même CPU** — c'est tout l'intérêt.

---

## Configuration

### Ajuster la durée / l'intensité du test

Édite `load-test/k6-script.js`, section `stages` :

```javascript
stages: [
    { duration: '30s', target: 100 },
    { duration: '60s', target: 1000 },  // ← pousse plus loin
    ...
]
```

Et ajuste `LOAD_TEST_DURATION` dans `run-benchmark.sh` en conséquence (somme des durées + marge).

### Changer le profil de latence

- **Latence BDD** : modifier `pg_sleep(0.05)` dans `api/src/main/java/com/example/vtbench/OrderService.java`
- **Latence externe** : modifier `LATENCY_MS` dans `docker-compose.yml`

### Changer la taille du pool Tomcat

Édite `docker-compose.yml`, service `api` :

```yaml
TOMCAT_THREADS_MAX: "50"   # rend le pool plus petit → effet VT plus dramatique
```

### Activer / désactiver les virtual threads

C'est le profil Spring. La variable `MODE` du `docker-compose.yml` détermine le profil actif :

```bash
MODE=classic docker compose up    # threads plateforme (défaut Tomcat)
MODE=virtual docker compose up    # spring.threads.virtual.enabled=true
```

---

## Structure du projet

```
vt-benchmark/
├── README.md                          # ce fichier
├── docker-compose.yml                 # orchestration des services
├── run-benchmark.sh                   # script master
│
├── api/                               # Spring Boot
│   ├── Dockerfile                     # build multi-stage (Maven + JRE 21)
│   ├── pom.xml
│   └── src/main/
│       ├── java/com/example/vtbench/
│       │   ├── Application.java
│       │   ├── OrderController.java   # endpoint /api/orders/{id}
│       │   └── OrderService.java      # DB + appel externe
│       └── resources/
│           └── application.yml        # profils 'classic' et 'virtual'
│
├── mock-external/                     # API externe simulée
│   ├── Dockerfile
│   └── app.py                         # FastAPI async, latence 100ms
│
├── postgres/
│   └── init.sql                       # schéma + 10 000 commandes
│
├── load-test/
│   └── k6-script.js                   # ramping 0 → 500 VUs
│
├── analysis/
│   ├── requirements.txt               # matplotlib, numpy
│   ├── monitor.py                     # poll actuator pendant le test
│   └── generate_charts.py             # courbes PNG
│
├── results/                           # généré : CSV monitor + JSON k6
└── charts/                            # généré : PNG comparatifs
```

---

## Notes techniques importantes

### Sur le pinning JDK 21 (et sa résolution en JDK 24)

Sur **JDK 21-23**, l'utilisation de `synchronized` autour d'opérations bloquantes peut épingler le carrier — c'est le fameux *pinning*. Spring Boot et HikariCP ne sont pas immunisés. **JEP 491** résout ce problème en JDK 24+.

Pour ce benchmark, JDK 21 produit déjà des gains très visibles avec les VTs, mais si tu veux pousser plus loin :
- Modifie `api/Dockerfile` ligne `FROM eclipse-temurin:21-jre` → `eclipse-temurin:24-jre`
- Refais le bench, les gains seront encore plus nets sur les workloads avec `synchronized`

### Sur la mémoire mesurée

Ce benchmark mesure **deux dimensions** de la mémoire :

- la **mémoire heap JVM** via Actuator (chart 04) — surtout utile pour vérifier qu'il n'y a pas de fuite et que le mode virtual ne coûte pas plus en heap utilisable ;
- la **mémoire native** consommée par les piles de threads via Native Memory Tracking (chart 07) — c'est ici qu'on voit la vraie économie : chaque thread plateforme réserve ~1 Mo de pile native *hors heap*, alors qu'un virtual thread n'a pas de pile native dédiée.

NMT est activé par le flag `-XX:NativeMemoryTracking=summary` dans `api/Dockerfile`. Le monitor exécute périodiquement `docker exec vtbench-api jcmd 1 VM.native_memory summary` et parse la section `Thread`. L'image runtime est passée de `eclipse-temurin:21-jre` à `eclipse-temurin:21-jdk` pour disposer de `jcmd`. Overhead NMT en mode `summary` : ~5 % CPU, acceptable pour ce bench.

### Sur le caching JIT

Le script effectue un **warmup** avant chaque test pour que le JIT ait eu le temps de compiler les chemins chauds. Sans warmup, les premières secondes du test mesureraient surtout le coût de la compilation, pas la performance du modèle de thread.

### Sur les goulots d'étranglement

Le bench est calibré pour que le **goulot soit le modèle de thread** (taille du pool en classic, démontage en virtual), **pas** la BDD ni l'API externe :
- Pool Hikari = 100 (large)
- Postgres `max_connections=300` (idem)
- Mock async = capacité quasi-illimitée

Si tu réduis ces valeurs, tu verras les goulots se déplacer.

---

## Dépannage

| Problème | Solution |
|---|---|
| Port 8080/5432/9000 déjà pris | `docker compose down` puis modifie les ports dans `docker-compose.yml` |
| `Error: timeout waiting for healthy` | Augmente le `start_period` du healthcheck `api` |
| k6 indique des erreurs HTTP 500 | Vérifie les logs : `docker compose logs api` |
| Courbes vides | Vérifie que `results/*-k6-raw.json` n'est pas vide |
| `OutOfMemoryError: Java heap space` | Augmente `-Xmx` dans `api/Dockerfile` (par ex. `-Xmx1g`) |

---

## Pour aller plus loin

- **JEP officielles** : [JEP 444 (Virtual Threads)](https://openjdk.org/jeps/444), [JEP 491 (synchronized fix)](https://openjdk.org/jeps/491)
- **Spring Boot docs** : [Virtual Threads support](https://docs.spring.io/spring-boot/docs/current/reference/htmlsingle/#features.task-execution-and-scheduling.virtual-threads)
- **k6** : [https://k6.io/docs/](https://k6.io/docs/)

---

## Licence

MIT — utilise et modifie librement pour tes propres benchmarks.
