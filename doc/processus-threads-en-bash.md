# Créer des processus (et pas des threads) depuis un script bash

> Question fréquente : *"Je veux lancer des choses en parallèle depuis mon script shell, est-ce que je crée des threads ou des processus ?"* La réponse honnête est asymétrique : **oui** pour les processus, **non** pour les threads. Cet article explique pourquoi, comment, et avec quels cas concrets.

---

## Table des matières

- [1. Réponse rapide en une phrase](#1-réponse-rapide-en-une-phrase)
- [2. Pourquoi bash ne peut pas créer de threads](#2-pourquoi-bash-ne-peut-pas-créer-de-threads)
- [3. Comment créer des processus depuis bash — 6 méthodes](#3-comment-créer-des-processus-depuis-bash--6-méthodes)
- [4. Cas concrets justifiant l'utilisation de processus](#4-cas-concrets-justifiant-lutilisation-de-processus)
- [5. Si vous avez besoin de vrais threads : appelez un programme](#5-si-vous-avez-besoin-de-vrais-threads--appelez-un-programme)
- [6. Pièges fréquents](#6-pièges-fréquents)
- [7. Ce qu'il faut retenir](#7-ce-quil-faut-retenir)

---

## 1. Réponse rapide en une phrase

**Depuis un script bash, vous créez des processus, jamais des threads.** Toute parallélisation native bash (`&`, `xargs -P`, `parallel`, pipes `|`, subshells `( ... )`) repose sur le syscall `fork()` qui crée un **nouveau processus**, pas un thread. Pour exploiter des threads, il faut invoquer depuis bash un programme qui sait, lui, en créer (Python, Java, C, Go, etc.).

---

## 2. Pourquoi bash ne peut pas créer de threads

Bash est un **interpréteur** écrit en C, lui-même mono-threadé. Le langage bash n'a aucune primitive pour démarrer un thread : pas de `thread { ... }`, pas d'API équivalente à `pthread_create`. Et il y a une raison structurelle à ça :

### Le modèle d'exécution de bash est sériel

Bash exécute une commande à la fois, lit la suivante, l'exécute, et ainsi de suite. Quand vous écrivez :

```bash
ls
echo "fini"
```

…bash lit `ls`, le lance, attend qu'il finisse, puis lit `echo "fini"`. C'est strictement séquentiel dans le shell parent.

### `&` n'est PAS du threading — c'est du forking

Beaucoup de tutos disent "lancer une tâche en arrière-plan" et utilisent `&`, ce qui peut laisser croire que ça crée des threads. Démonstration que ce n'est pas le cas :

```bash
#!/bin/bash
echo "PID parent : $$"
sleep 30 &
echo "PID arrière-plan : $!"
```

Exécution :

```
PID parent : 12345
PID arrière-plan : 12346
```

Deux PIDs différents = **deux processus distincts**. Vérifiez avec `ps` :

```bash
$ ps -ef | grep -E "12345|12346"
user  12345  9999  0  10:00  pts/0  00:00:00  bash script.sh
user  12346  12345 0  10:00  pts/0  00:00:00  sleep 30
```

Le processus 12346 a 12345 comme parent — c'est un fork classique avec exec de `sleep`.

### La raison technique

Pour qu'un langage supporte les threads de manière sûre, il faut :

- Un modèle mémoire qui distingue ce qui est partagé de ce qui ne l'est pas.
- Des primitives de synchronisation (mutex, atomic).
- Un runtime qui sache exécuter du code concurrent sans corrompre son propre état interne.

Bash n'a aucun de ces trois éléments. Son state machine d'interpréteur, ses variables, son `cwd`, ses redirections — tout est conçu pour un usage mono-thread. Ajouter des threads à bash demanderait de réécrire l'interpréteur, ce qui n'est l'objectif de personne (les utilisateurs de scripts complexes prennent Python).

> **Une exception subtile** : `wait`, `read -t`, `trap`, et la gestion des signaux donnent une **impression** d'asynchronisme parce que bash est interrompu par le noyau pour gérer un signal. Mais ce n'est pas du threading — c'est un détournement du flux principal, le tout reste mono-thread.

---

## 3. Comment créer des processus depuis bash — 6 méthodes

Maintenant la partie positive : bash est **excellent** pour orchestrer des processus en parallèle. Voici les méthodes principales, du plus simple au plus structuré.

### 3.1 L'opérateur `&` — fond simple

```bash
#!/bin/bash
echo "démarrage"
sleep 5 &           # lance en arrière-plan, retourne immédiatement
sleep 3 &
sleep 4 &
echo "les 3 sleeps tournent en parallèle"
wait                # attend que tous les jobs en arrière-plan finissent
echo "tout fini"
```

Caractéristiques :

- Chaque `&` crée un processus enfant via `fork()`.
- `$!` après un `&` donne le PID du dernier processus lancé.
- `wait` (sans argument) attend tous les enfants.
- `wait $PID` attend un PID spécifique et retourne son code de sortie.

### 3.2 Subshell `( ... )` — pour isoler un contexte

```bash
#!/bin/bash
export VAR=hello
(
    export VAR=world          # change VAR seulement dans ce subshell
    cd /tmp                   # change cwd seulement ici
    echo "dedans : VAR=$VAR cwd=$(pwd)"
) &
sleep 1
echo "dehors : VAR=$VAR cwd=$(pwd)"
wait
```

Sortie :

```
dedans : VAR=world cwd=/tmp
dehors : VAR=hello cwd=/home/user
```

Les parenthèses `( ... )` créent un **subshell** = un processus enfant qui hérite de l'environnement mais dont les modifications restent locales. Très pratique pour isoler.

### 3.3 Pipes `|` — N processus, un flux

```bash
cat huge.log | grep ERROR | awk '{print $5}' | sort -u | head -10
```

Chaque commande est un **processus séparé** qui tourne en parallèle (`cat`, `grep`, `awk`, `sort`, `head` = 5 processus). Le shell les relie par des pipes anonymes (file descriptors partagés à `fork`-time).

Démonstration :

```bash
sleep 30 | sleep 30 | sleep 30 &
sleep 0.5
jobs -l
ps -ef | grep sleep
```

Vous verrez 3 PIDs distincts.

### 3.4 `xargs -P` — parallélisation simple

```bash
# Convertir tous les .png en .jpg, jusqu'à 4 en parallèle
find . -name "*.png" | xargs -P 4 -I {} convert {} {}.jpg
```

`-P 4` indique 4 processus en parallèle max. `xargs` `fork()` et `exec()` une copie de la commande pour chaque entrée. Idéal quand on a beaucoup de fichiers à traiter avec un programme externe.

### 3.5 GNU `parallel` — plus expressif

```bash
# Compresser tous les logs en parallèle, 8 jobs max
parallel -j 8 'gzip {}' ::: *.log

# Avec des arguments multiples
parallel -j 4 'curl -s {1} -o {2}' ::: url1 url2 url3 ::: out1 out2 out3
```

`parallel` est plus puissant que `xargs -P` (substitution paramétrée, dry-run, progress, gestion d'erreur) mais demande l'installation du paquet `parallel`.

### 3.6 `nohup` + `disown` — démon en arrière-plan détaché

```bash
nohup ./long_running.sh > log.txt 2>&1 &
disown          # détache du shell parent, survit à la fermeture du terminal
```

Utile pour lancer un processus qui doit survivre à la fermeture de la session SSH. À utiliser avec parcimonie en prod (un vrai systemd unit ou supervisord est préférable).

---

## 4. Cas concrets justifiant l'utilisation de processus

Voici les scénarios où la création de processus depuis bash est non seulement justifiée, mais **clairement le bon outil**.

### Cas 1 — Appels API parallèles indépendants

> Vous devez fetcher des données depuis 5 APIs externes pour assembler un rapport. Chaque appel prend 1 à 2 secondes (latence réseau).

```bash
#!/bin/bash
# En séquentiel : 5 à 10 secondes
# En parallèle : ~2 secondes (le plus lent)

curl -s 'https://api1/data' > /tmp/r1.json &
curl -s 'https://api2/data' > /tmp/r2.json &
curl -s 'https://api3/data' > /tmp/r3.json &
curl -s 'https://api4/data' > /tmp/r4.json &
curl -s 'https://api5/data' > /tmp/r5.json &

wait    # attend toutes les requêtes

jq -s '.' /tmp/r*.json > /tmp/merged.json
```

**Justification** : chaque `curl` passe 99 % de son temps à attendre le réseau. Les paralléliser donne un gain immédiat. Pas besoin de threads : chaque processus a juste besoin de son fd réseau, et le noyau gère le multiplexing via `epoll` sous le capot.

### Cas 2 — Traitement parallèle de fichiers

> Vous avez 10 000 images PNG à convertir en JPEG. Chacune prend 100 ms à `convert`.

```bash
# En séquentiel : 1000 secondes (~17 minutes)
# Avec 8 cœurs : ~2 minutes

find ./photos -name "*.png" | xargs -P 8 -I {} convert {} {}.jpg
```

**Justification** : `convert` est CPU-bound (compression/décompression). Lancer 8 instances en parallèle utilise les 8 cœurs. Bash est juste l'orchestrateur, le travail réel est fait par les processus enfants.

> **À noter** : ce sont bien des processus, pas des threads. Pourquoi ça marche quand même ? Parce que `convert` est lancé **8 fois** en parallèle (8 processus indépendants), chacun utilisant un cœur. Pas besoin de partage mémoire entre eux — chaque image est indépendante.

### Cas 3 — Backup parallèle de bases de données

> Vous avez 4 bases de données à dumper la nuit. Chaque dump prend 10-15 minutes.

```bash
#!/bin/bash
# En séquentiel : ~60 minutes
# En parallèle : ~15 minutes (la plus lente)

pg_dump -h db1 -d users     > /backup/users.sql     &
pg_dump -h db2 -d orders    > /backup/orders.sql    &
pg_dump -h db3 -d analytics > /backup/analytics.sql &
pg_dump -h db4 -d logs      > /backup/logs.sql      &

wait
echo "Tous les dumps terminés"
```

**Justification** : les dumps sont I/O-bound (lecture DB + écriture disque). Les bases sont indépendantes, les disques aussi (idéalement). Paralléliser réduit la fenêtre de maintenance.

> **Bonus** : pour récupérer les codes de sortie individuels :
> ```bash
> pg_dump -h db1 ... > /backup/users.sql &
> PID1=$!
> pg_dump -h db2 ... > /backup/orders.sql &
> PID2=$!
> 
> wait $PID1; STATUS1=$?
> wait $PID2; STATUS2=$?
> 
> if [ $STATUS1 -ne 0 ] || [ $STATUS2 -ne 0 ]; then
>     echo "ÉCHEC d'un des dumps"
>     exit 1
> fi
> ```

### Cas 4 — Test de charge ad-hoc d'une API

> Vous voulez savoir comment se comporte votre endpoint avec 50 requêtes simultanées sans installer JMeter.

```bash
#!/bin/bash
for i in $(seq 1 50); do
    curl -s -w "%{http_code} %{time_total}\n" -o /dev/null \
         http://localhost:8080/api/users &
done
wait | sort | uniq -c
```

**Justification** : test rapide et jetable. Pas besoin d'un outil sophistiqué. Chaque `curl` est un processus indépendant qui ouvre sa propre socket. Le noyau gère les 50 connexions concurrentes.

> **Limite** : au-delà de quelques centaines de processus simultanés, ce pattern atteint ses limites (consommation mémoire, latence de fork). Pour du vrai load testing, prenez `wrk`, `vegeta`, ou JMeter.

### Cas 5 — Pipeline de transformation de données

> Vous voulez extraire les codes HTTP 5xx du log d'accès, les compter par URL, et garder le top 10.

```bash
grep ' 5[0-9][0-9] ' /var/log/access.log \
    | awk '{print $7}' \
    | sort \
    | uniq -c \
    | sort -rn \
    | head -10
```

**Justification** : 5 processus tournent simultanément, reliés par des pipes. Le système les ordonnance naturellement : pendant que `sort` attend ses entrées, `grep` et `awk` continuent à les produire. Le noyau gère le buffering des pipes.

C'est **la philosophie Unix originelle** : composer de petits processus spécialisés via des pipes plutôt que d'écrire un gros programme monolithique.

### Cas 6 — Exécution isolée d'un script à risque

> Vous voulez exécuter un script qui change de répertoire, modifie des variables d'environnement, et fait `set -e`, sans polluer votre shell actuel.

```bash
# Sans subshell : pollution du shell courant
cd /tmp/work
export DEBUG=1
./risky.sh
# vous êtes maintenant dans /tmp/work avec DEBUG=1

# Avec subshell : isolation
(
    cd /tmp/work
    export DEBUG=1
    set -e                  # interrupt sur erreur
    ./risky.sh
)
# vous êtes resté où vous étiez, DEBUG inchangé
```

**Justification** : un subshell est un processus enfant qui hérite de l'environnement mais dont les modifications meurent avec lui. Parfait pour des opérations "transactionnelles" qui ne doivent pas affecter le shell parent.

### Cas 7 — Monitoring + tâche principale en même temps

> Vous lancez une compilation longue et voulez monitorer la mémoire pendant ce temps.

```bash
#!/bin/bash
# Monitor en arrière-plan
(
    while true; do
        date
        free -m | grep Mem
        sleep 5
    done
) > /tmp/memory.log &
MONITOR_PID=$!

# Tâche principale
make -j8 release

# Arrêter le monitor à la fin
kill $MONITOR_PID
```

**Justification** : on a deux préoccupations indépendantes (compiler / surveiller la mémoire). Les séparer en processus est naturel, simple, et chaque processus fait sa chose sans interférer.

---

## 5. Si vous avez besoin de vrais threads : appelez un programme

Comme vu en section 2, bash ne peut pas créer de threads directement. Mais vous pouvez **invoquer depuis bash un programme qui en crée**. C'est le pattern idiomatique pour les cas où les threads sont vraiment nécessaires.

### Quand les threads sont préférables aux processus

Rappel des cas vus dans l'article processus vs threads :

- Vous voulez partager un cache mémoire entre tâches concurrentes.
- Vous voulez paralléliser un calcul sur une grosse structure en mémoire.
- Vous avez besoin de communication ultra-rapide entre tâches.
- Vous avez besoin de **beaucoup** de concurrence (>1000 unités) sans saturer l'OS.

Dans ces cas, écrivez un script Python/Java/Go et lancez-le depuis bash.

### Exemple 1 — Délégation à Python pour du threading

```bash
#!/bin/bash
# Le script bash orchestre, Python fait le travail multi-thread

python3 << 'EOF'
import threading
import requests

urls = [f"https://api.example.com/item/{i}" for i in range(1000)]
results = {}                          # partagé entre threads, pas besoin d'IPC
lock = threading.Lock()

def fetch(url):
    response = requests.get(url, timeout=5).json()
    with lock:
        results[url] = response       # accès partagé thread-safe

threads = [threading.Thread(target=fetch, args=(u,)) for u in urls]
for t in threads: t.start()
for t in threads: t.join()

print(f"Fetched {len(results)} items")
EOF
```

**Pourquoi ici les threads et pas les processus** : on partage un dictionnaire `results` entre toutes les tâches. Avec 1000 processus séparés, il faudrait sérialiser et fusionner — beaucoup plus complexe.

> Note : pour le cas pur I/O-bound en Python, `asyncio` est souvent meilleur que `threading` à cause du GIL. Mais l'idée demeure : c'est dans Python (ou autre langage), pas dans bash.

### Exemple 2 — Délégation à Java (avec virtual threads)

```bash
#!/bin/bash
java --enable-preview --source 21 << 'EOF'
import java.util.concurrent.*;
import java.net.http.*;
import java.net.URI;

void main() throws Exception {
    var client = HttpClient.newHttpClient();
    try (var executor = Executors.newVirtualThreadPerTaskExecutor()) {
        for (int i = 0; i < 10_000; i++) {
            int id = i;
            executor.submit(() -> {
                var req = HttpRequest.newBuilder()
                    .uri(URI.create("https://api.example.com/item/" + id))
                    .build();
                return client.send(req, HttpResponse.BodyHandlers.ofString());
            });
        }
    }
}
EOF
```

**Pourquoi ici** : 10 000 connexions concurrentes via virtual threads. Impossible à orchestrer proprement avec 10 000 processus bash.

### Exemple 3 — Programmes natifs multi-threadés

```bash
# ffmpeg utilise plusieurs threads internes
ffmpeg -threads 8 -i input.mp4 -c:v libx264 output.mp4

# make -j compile plusieurs cibles en parallèle (en processus, mais c'est pareil)
make -j8

# pigz = gzip multi-threadé
pigz -p 8 huge.tar
```

Ces outils gèrent leur propre concurrence interne (threads pour `ffmpeg` et `pigz`, processus pour `make`). Bash ne fait qu'invoquer une instance.

---

## 6. Pièges fréquents

### 6.1 Lire `$!` au mauvais moment

```bash
# MAUVAIS — $! ici n'est pas le PID de sleep
sleep 10 &
echo "lancé"
PID=$!         # OK, $! est encore valide
sleep 1
echo "PID: $!"  # FAUX — $! reste celui du dernier &, mais c'est fragile
```

**Bonne pratique** : capturer `$!` **immédiatement** après le `&`, dans une variable.

### 6.2 Oublier `wait`

```bash
# MAUVAIS — le script termine avant que les sleep finissent
for i in 1 2 3; do
    sleep 5 &
done
echo "fini"        # affiché immédiatement, sleeps tournent encore
```

**Correction** :

```bash
for i in 1 2 3; do
    sleep 5 &
done
wait               # attend que tous les enfants finissent
echo "fini"
```

### 6.3 Race conditions sur fichier partagé

```bash
# MAUVAIS — N processus écrivent dans le même fichier sans synchronisation
for i in $(seq 1 10); do
    (heavy_compute_$i >> /tmp/results.txt) &
done
wait
# /tmp/results.txt peut être corrompu (lignes entrelacées)
```

**Correction** : écrire dans des fichiers séparés puis concaténer.

```bash
for i in $(seq 1 10); do
    heavy_compute_$i > /tmp/result_$i.txt &
done
wait
cat /tmp/result_*.txt > /tmp/results.txt
```

### 6.4 Trop de processus en parallèle

```bash
# DANGEREUX — lance 10 000 processus en une fraction de seconde
for i in $(seq 1 10000); do
    process_file_$i &
done
wait
```

Ça va faire tourner votre machine au ralenti (fork storm), peut-être déclencher OOM ou rejet par le scheduler.

**Correction** : limiter le degré de parallélisme avec `xargs -P` ou `parallel` :

```bash
seq 1 10000 | xargs -P 8 -I {} process_file_{}
# 8 processus à la fois, pas 10000
```

### 6.5 Confondre code de sortie d'un pipe

```bash
# MAUVAIS — $? ne donne que le code de la DERNIÈRE commande du pipe
cat fichier_inexistant | grep foo
echo $?            # 0 ! (grep a marché sur entrée vide)
```

**Correction avec `set -o pipefail`** :

```bash
set -o pipefail
cat fichier_inexistant | grep foo
echo $?            # non-zéro (l'erreur de cat est propagée)
```

---

## 7. Ce qu'il faut retenir

1. **Bash crée des processus, jamais des threads**. L'opérateur `&`, les subshells `( )`, les pipes `|`, `xargs -P` et `parallel` utilisent tous `fork()` (ou `clone()` sans flags de partage), ce qui produit des processus distincts. C'est une asymétrie réelle qui découle de l'architecture mono-thread de l'interpréteur bash lui-même.

2. **Cette limitation n'est pas un défaut, c'est un choix cohérent**. Les processus sont l'unité naturelle d'Unix : isolation par défaut, communication explicite (pipes, fichiers, sockets), composition flexible. Bash excelle à orchestrer des outils existants, pas à faire du calcul partagé concurrent.

3. **Quand un script bash fait de la concurrence, il a presque toujours raison de faire des processus**. Les cas typiques (appels API parallèles, traitement de fichiers par lots, dumps de DBs, pipelines de transformation, tests de charge ad-hoc) sont I/O-bound ou pleinement parallélisables, sans besoin de partage mémoire. Les processus s'imposent.

4. **Pour les vrais besoins de threading, vous écrivez un programme et l'invoquez depuis bash**. Python, Java, Go, C — n'importe quel langage avec un runtime multi-threadé. Bash reste l'orchestrateur (lance le programme, capture sa sortie, gère son code de retour), et la logique concurrente complexe vit dans le programme appelé.

5. **Les pièges classiques** : oublier `wait`, lire `$!` trop tard, écrire dans un fichier partagé sans sync, lancer trop de processus d'un coup (limiter avec `xargs -P`), confondre le code de sortie d'un pipe (`set -o pipefail`).

6. **Limite pratique** : un script bash peut confortablement orchestrer **quelques dizaines à quelques centaines** de processus parallèles. Au-delà, le coût de fork+exec et la pression sur le scheduler rendent l'approche inadaptée — c'est le moment de passer à un programme natif (Python avec `multiprocessing` ou `asyncio`, ou un job runner type GNU parallel avec contrôle du degré).

> **Test mental rapide** : ai-je besoin que mes tâches partagent une grosse structure de données en mémoire ?
> - **Non** → bash + processus est parfait.
> - **Oui** → écrivez un programme dans un langage avec threads, invoquez-le depuis bash si bash est votre point d'entrée.

---

## Annexe — Commandes utiles pour explorer

```bash
# Voir tous mes processus enfants
ps --ppid $$

# Voir les jobs en arrière-plan du shell courant
jobs -l

# Tuer tous les jobs en arrière-plan
kill $(jobs -p)

# Mesurer le temps d'un parallèle vs séquentiel
time ( for i in 1 2 3; do sleep 2 ; done )      # ~6s
time ( for i in 1 2 3; do sleep 2 & done; wait ) # ~2s

# Voir la limite de processus pour l'utilisateur courant
ulimit -u

# Compter les threads d'un processus (par exemple Java)
ps -o nlwp= -p $(pgrep -f myapp.jar)

# Voir les threads en temps réel
top -H -p <pid>

# Mesurer le coût de fork
time bash -c 'for i in {1..1000}; do (true) & done; wait'
```
