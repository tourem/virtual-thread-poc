#!/usr/bin/env python3
"""
Monitor : recolte les metriques de la JVM via Spring Boot Actuator
pendant qu'un load test tourne. Collecte aussi la memoire native par
thread via Native Memory Tracking (jcmd VM.native_memory) — c'est la
seule facon de voir le vrai cout memoire des threads plateforme
(piles natives, hors heap JVM).

Sortie : CSV avec une ligne par seconde, contenant les valeurs des
metriques actuator (memoire heap, threads, pool DB, etc.) + colonnes
NMT echantillonnees toutes les 5 secondes.

Usage :
    python monitor.py <output.csv> <duration_seconds> [container_name]

container_name : nom du conteneur Docker de l'API (defaut: vtbench-api).
"""
import csv
import sys
import time
import subprocess
import re
from datetime import datetime
from urllib.request import urlopen
from urllib.error import URLError
import json
import os

API_URL = os.getenv("API_URL", "http://localhost:8080")

# Frequence d'echantillonnage NMT (jcmd est plus lourd qu'un GET actuator,
# overhead ~5% sur le process — on l'appelle moins souvent).
NMT_INTERVAL_S = 5

# Metriques actuator a collecter
METRICS = [
    "jvm.memory.used",              # memoire heap utilisee
    "jvm.memory.committed",         # memoire heap reservee
    "jvm.threads.live",             # threads vivants (plateforme)
    "jvm.threads.daemon",           # threads daemon
    "jvm.threads.peak",             # pic de threads vivants
    "hikaricp.connections.active",  # connexions DB actives
    "hikaricp.connections.pending", # threads en attente d'une connexion
    "hikaricp.connections.usage",   # latence d'utilisation des connexions
    "tomcat.threads.current",       # threads Tomcat actifs (mode classic)
    "tomcat.threads.busy",          # threads Tomcat occupes
    "process.cpu.usage",            # CPU process [0..1]
    "system.cpu.usage",             # CPU systeme [0..1]
]

# Colonnes NMT (memoire native, hors heap JVM)
NMT_COLS = [
    "nmt.thread.committed_kb",        # total memoire native categorie Thread
    "nmt.thread.stack_committed_kb",  # memoire des piles natives uniquement
    "nmt.thread.count",               # nombre de threads OS pris en compte par NMT
]


def get_metric(name):
    """Recupere la valeur agregee d'une metrique actuator."""
    try:
        with urlopen(f"{API_URL}/actuator/metrics/{name}", timeout=2) as r:
            data = json.loads(r.read())
            for m in data.get("measurements", []):
                if m.get("statistic") in ("VALUE", "COUNT"):
                    return m.get("value")
    except (URLError, ValueError, TimeoutError, Exception):
        return None
    return None


def get_nmt(container_name):
    """Execute `jcmd 1 VM.native_memory summary` dans le conteneur de l'API
    et extrait la memoire native consommee par la categorie Thread.

    Format de sortie jcmd parse :

        -                    Thread (reserved=23596KB, committed=2548KB)
                                    (thread #23)
                                    (stack: reserved=22480KB, committed=1532KB)
                                    (malloc=1011KB #137)
                                    (arena=105KB #44)

    Retourne (thread_committed_kb, stack_committed_kb, thread_count)
    ou (None, None, None) si jcmd echoue ou si NMT n'est pas active.
    """
    try:
        result = subprocess.run(
            ["docker", "exec", container_name,
             "jcmd", "1", "VM.native_memory", "summary"],
            capture_output=True, text=True, timeout=10,
        )
        out = result.stdout
        if "Native Memory Tracking" not in out:
            return None, None, None

        # Trouver le bloc "Thread (...)" et ses sous-lignes (jusqu'a la
        # prochaine categorie qui commence par "-").
        m_section = re.search(
            r"^-\s+Thread\s+\(reserved=\d+KB,\s*committed=(\d+)KB\)"
            r"(.*?)(?=^-\s+\w|\Z)",
            out, re.MULTILINE | re.DOTALL,
        )
        if not m_section:
            return None, None, None

        thread_committed = int(m_section.group(1))
        body = m_section.group(2)

        # Selon les versions du JDK la cle est au singulier ou au pluriel :
        # "(thread #23)" sur certaines builds, "(threads #51)" sur d'autres.
        m_count = re.search(r"\(threads?\s+#(\d+)\)", body)
        m_stack = re.search(r"stack:\s*reserved=\d+KB,\s*committed=(\d+)KB", body)

        stack_committed = int(m_stack.group(1)) if m_stack else None
        thread_count = int(m_count.group(1)) if m_count else None
        return thread_committed, stack_committed, thread_count
    except (subprocess.TimeoutExpired, subprocess.SubprocessError,
            FileNotFoundError, ValueError):
        return None, None, None


def main():
    if len(sys.argv) < 3:
        print(f"Usage: {sys.argv[0]} <output.csv> <duration_seconds> "
              f"[container_name]")
        sys.exit(1)

    output_file = sys.argv[1]
    duration = int(sys.argv[2])
    container_name = sys.argv[3] if len(sys.argv) > 3 else "vtbench-api"

    print(f"[monitor] Recording metrics to {output_file} for {duration}s "
          f"(target: {API_URL}, NMT container: {container_name}, "
          f"NMT every {NMT_INTERVAL_S}s)")

    # Premiere lecture NMT pour confirmer que jcmd est dispo et NMT actif
    first_nmt = get_nmt(container_name)
    if first_nmt[0] is None:
        print("[monitor] WARNING: NMT non disponible (jcmd echec ou flag "
              "-XX:NativeMemoryTracking absent). Les colonnes nmt.* seront "
              "vides — verifier que l'image API utilise le JDK et que le flag "
              "-XX:NativeMemoryTracking=summary est bien passe.")

    start = time.time()
    last_nmt_t = -NMT_INTERVAL_S  # force une premiere mesure NMT a t=0
    with open(output_file, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["elapsed_s", "wall_clock"] + METRICS + NMT_COLS)

        while time.time() - start < duration:
            elapsed = round(time.time() - start, 2)
            row = [elapsed, datetime.now().isoformat()]
            for name in METRICS:
                row.append(get_metric(name))

            # NMT seulement tous les NMT_INTERVAL_S secondes (sinon vide)
            if elapsed - last_nmt_t >= NMT_INTERVAL_S:
                nmt = get_nmt(container_name)
                last_nmt_t = elapsed
            else:
                nmt = (None, None, None)
            row.extend(nmt)

            writer.writerow(row)
            f.flush()
            # Echantillonnage actuator : 1 mesure par seconde
            time.sleep(1.0)

    print(f"[monitor] Done. {output_file} written.")


if __name__ == "__main__":
    main()
