#!/usr/bin/env python3
"""
Génère les courbes comparatives entre les runs 'classic' et 'virtual'.

Lit :
  - results/classic-monitor.csv       (métriques JVM échantillonnées)
  - results/virtual-monitor.csv
  - results/classic-k6-summary.json   (résumé k6)
  - results/virtual-k6-summary.json
  - results/classic-k6-raw.json       (timings par requête)
  - results/virtual-k6-raw.json

Écrit des PNG dans charts/.
"""
import json
import csv
import os
import sys
from pathlib import Path

try:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import numpy as np
except ImportError:
    print("ERREUR : matplotlib et numpy requis. Installez avec :")
    print("  pip install -r analysis/requirements.txt")
    sys.exit(1)

ROOT = Path(__file__).parent.parent
RESULTS_DIR = ROOT / "results"
CHARTS_DIR = ROOT / "charts"
CHARTS_DIR.mkdir(exist_ok=True)

# Style cohérent
COLORS = {"classic": "#d62728", "virtual": "#2ca02c"}
LABELS = {"classic": "Classic (threads plateforme)", "virtual": "Virtual Threads"}

plt.rcParams.update({
    "font.size": 11,
    "axes.titlesize": 13,
    "axes.labelsize": 11,
    "figure.titlesize": 14,
    "grid.alpha": 0.3,
})


# ----------------------------------------------------------------------------
# Chargement des données
# ----------------------------------------------------------------------------

def load_monitor_csv(path):
    """Charge un CSV monitor en dict de listes."""
    if not path.exists():
        print(f"  ! Fichier absent : {path}")
        return None

    cols = {}
    with open(path) as f:
        reader = csv.DictReader(f)
        for row in reader:
            for k, v in row.items():
                cols.setdefault(k, []).append(v)

    # Convertir les colonnes numériques
    for k in list(cols.keys()):
        if k in ("elapsed_s", "wall_clock"):
            if k == "elapsed_s":
                cols[k] = [float(x) for x in cols[k]]
            continue
        out = []
        for v in cols[k]:
            try:
                out.append(float(v) if v not in ("", "None") else None)
            except ValueError:
                out.append(None)
        cols[k] = out
    return cols


def load_k6_summary(path):
    """Charge le résumé JSON exporté par k6 (--summary-export)."""
    if not path.exists():
        print(f"  ! Fichier absent : {path}")
        return None
    with open(path) as f:
        return json.load(f)


def load_k6_raw(path):
    """Charge les points de mesure k6 (output JSON ligne par ligne)."""
    if not path.exists():
        print(f"  ! Fichier absent : {path}")
        return []
    points = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                p = json.loads(line)
                if p.get("type") == "Point" and p.get("metric") == "http_req_duration":
                    points.append(p)
            except json.JSONDecodeError:
                continue
    return points


# ----------------------------------------------------------------------------
# Charts
# ----------------------------------------------------------------------------

def chart_throughput_over_time(raw_data, output):
    """Throughput (req/s) au fil du temps, par mode."""
    fig, ax = plt.subplots(figsize=(11, 5.5))

    for mode, points in raw_data.items():
        if not points:
            continue
        # Binning par seconde
        t0 = min(p["data"]["time"] for p in points)
        from datetime import datetime
        def to_sec(s):
            return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()

        t0 = to_sec(t0)
        buckets = {}
        for p in points:
            sec = int(to_sec(p["data"]["time"]) - t0)
            buckets[sec] = buckets.get(sec, 0) + 1

        xs = sorted(buckets.keys())
        ys = [buckets[x] for x in xs]
        ax.plot(xs, ys, color=COLORS[mode], label=LABELS[mode],
                linewidth=2, alpha=0.85)

    ax.set_xlabel("Temps (s)")
    ax.set_ylabel("Débit (requêtes / s)")
    ax.set_title("Débit (requêtes par seconde) au fil du test")
    ax.legend(loc="best", framealpha=0.9)
    ax.grid(True)
    plt.tight_layout()
    plt.savefig(output, dpi=120)
    plt.close()
    print(f"  ✓ {output}")


def chart_latency_over_time(raw_data, output):
    """Latence (médiane + p95) au fil du temps, par mode."""
    fig, ax = plt.subplots(figsize=(11, 5.5))

    from datetime import datetime
    def to_sec(s):
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()

    for mode, points in raw_data.items():
        if not points:
            continue
        # Binning par seconde des latences
        t0 = min(to_sec(p["data"]["time"]) for p in points)
        buckets = {}
        for p in points:
            sec = int(to_sec(p["data"]["time"]) - t0)
            buckets.setdefault(sec, []).append(p["data"]["value"])

        xs = sorted(buckets.keys())
        p50 = [np.percentile(buckets[x], 50) for x in xs]
        p95 = [np.percentile(buckets[x], 95) for x in xs]

        ax.plot(xs, p50, color=COLORS[mode], linestyle="-", linewidth=2,
                label=f"{LABELS[mode]} - p50", alpha=0.9)
        ax.plot(xs, p95, color=COLORS[mode], linestyle="--", linewidth=1.5,
                label=f"{LABELS[mode]} - p95", alpha=0.7)

    ax.set_xlabel("Temps (s)")
    ax.set_ylabel("Latence (ms)")
    ax.set_title("Latence (médiane et p95) au fil du test")
    ax.legend(loc="best", framealpha=0.9, fontsize=9)
    ax.grid(True)
    ax.set_yscale("log")  # latence peut exploser en classic
    plt.tight_layout()
    plt.savefig(output, dpi=120)
    plt.close()
    print(f"  ✓ {output}")


def chart_threads_over_time(monitor_data, output):
    """Threads vivants (plateforme) au fil du temps."""
    fig, ax = plt.subplots(figsize=(11, 5))

    for mode, data in monitor_data.items():
        if not data:
            continue
        xs = data["elapsed_s"]
        ys = data.get("jvm.threads.live", [])
        if any(v is not None for v in ys):
            valid = [(x, v) for x, v in zip(xs, ys) if v is not None]
            if valid:
                vx, vy = zip(*valid)
                ax.plot(vx, vy, color=COLORS[mode], label=LABELS[mode],
                        linewidth=2)

    ax.set_xlabel("Temps (s)")
    ax.set_ylabel("Threads plateforme vivants")
    ax.set_title("Nombre de threads plateforme vivants au fil du test")
    ax.legend(loc="best", framealpha=0.9)
    ax.grid(True)
    plt.tight_layout()
    plt.savefig(output, dpi=120)
    plt.close()
    print(f"  ✓ {output}")


def chart_memory_over_time(monitor_data, output):
    """Mémoire heap utilisée au fil du temps."""
    fig, ax = plt.subplots(figsize=(11, 5))

    for mode, data in monitor_data.items():
        if not data:
            continue
        xs = data["elapsed_s"]
        ys = data.get("jvm.memory.used", [])
        if any(v is not None for v in ys):
            valid = [(x, v / (1024 ** 2)) for x, v in zip(xs, ys) if v is not None]
            if valid:
                vx, vy = zip(*valid)
                ax.plot(vx, vy, color=COLORS[mode], label=LABELS[mode],
                        linewidth=2)

    ax.set_xlabel("Temps (s)")
    ax.set_ylabel("Heap utilisée (Mo)")
    ax.set_title("Mémoire heap utilisée au fil du test")
    ax.legend(loc="best", framealpha=0.9)
    ax.grid(True)
    plt.tight_layout()
    plt.savefig(output, dpi=120)
    plt.close()
    print(f"  ✓ {output}")


def chart_native_thread_memory_over_time(monitor_data, output):
    """Memoire native consommee par les piles de threads au fil du test.

    C'est LA mesure pertinente du cout memoire des threads :
      - classic : ~1 Mo de pile native par thread plateforme, donc augmente
                  avec la charge ou avec la taille du pool Tomcat ;
      - virtual : presque rien, car les VTs n'ont pas de pile native dediee
                  (ils utilisent les stack chunks alloues dans le heap JVM).

    Source : NativeMemoryTracking section "Thread", sous-cle "stack: committed".
    """
    fig, ax = plt.subplots(figsize=(11, 5))

    plotted = False
    for mode, data in monitor_data.items():
        if not data:
            continue
        xs = data["elapsed_s"]
        ys = data.get("nmt.thread.stack_committed_kb", [])
        if any(v is not None for v in ys):
            # KB -> Mo, filtre les None (jcmd echantillonne moins souvent)
            valid = [(x, v / 1024.0) for x, v in zip(xs, ys) if v is not None]
            if valid:
                vx, vy = zip(*valid)
                ax.plot(vx, vy, color=COLORS[mode], label=LABELS[mode],
                        linewidth=2, marker="o", markersize=3)
                plotted = True

    if not plotted:
        ax.text(0.5, 0.5,
                "Donnees NMT absentes.\n"
                "Active -XX:NativeMemoryTracking=summary dans api/Dockerfile\n"
                "et utilise l'image JDK (avec jcmd) pour generer cette courbe.",
                ha="center", va="center", transform=ax.transAxes, fontsize=11,
                bbox=dict(boxstyle="round", facecolor="#fff3cd",
                          edgecolor="#856404"))

    ax.set_xlabel("Temps (s)")
    ax.set_ylabel("Memoire native des piles de threads (Mo)")
    ax.set_title("Memoire native consommee par les piles de threads "
                 "(hors heap JVM)")
    ax.legend(loc="best", framealpha=0.9)
    ax.grid(True)
    plt.tight_layout()
    plt.savefig(output, dpi=120)
    plt.close()
    print(f"  ✓ {output}")


def chart_cpu_over_time(monitor_data, output):
    """Utilisation CPU process au fil du temps."""
    fig, ax = plt.subplots(figsize=(11, 5))

    for mode, data in monitor_data.items():
        if not data:
            continue
        xs = data["elapsed_s"]
        ys = data.get("process.cpu.usage", [])
        if any(v is not None for v in ys):
            valid = [(x, v * 100) for x, v in zip(xs, ys) if v is not None]
            if valid:
                vx, vy = zip(*valid)
                ax.plot(vx, vy, color=COLORS[mode], label=LABELS[mode],
                        linewidth=2)

    ax.set_xlabel("Temps (s)")
    ax.set_ylabel("CPU process (%)")
    ax.set_title("Utilisation CPU au fil du test")
    ax.legend(loc="best", framealpha=0.9)
    ax.grid(True)
    plt.tight_layout()
    plt.savefig(output, dpi=120)
    plt.close()
    print(f"  ✓ {output}")


def chart_summary_bars(summaries, output):
    """Barres comparatives sur les métriques de résumé k6."""
    fig, axes = plt.subplots(1, 4, figsize=(15, 5))

    metrics = [
        ("Débit total (req/s)", "iterations", "rate"),
        ("Latence moyenne (ms)", "http_req_duration", "avg"),
        ("Latence p95 (ms)", "http_req_duration", "p(95)"),
        ("Latence p99 (ms)", "http_req_duration", "p(99)"),
    ]

    modes = ["classic", "virtual"]
    x = np.arange(len(modes))

    for ax, (title, metric, stat) in zip(axes, metrics):
        values = []
        for mode in modes:
            summary = summaries.get(mode, {})
            m = summary.get("metrics", {}).get(metric, {})
            values.append(m.get(stat, 0))

        colors = [COLORS[m] for m in modes]
        bars = ax.bar(x, values, color=colors, edgecolor="black", alpha=0.85)
        ax.set_xticks(x)
        ax.set_xticklabels(["Classic", "Virtual"])
        ax.set_title(title)
        ax.grid(True, axis="y")

        # Annoter chaque barre
        for bar, value in zip(bars, values):
            ax.annotate(f"{value:,.0f}" if value > 100 else f"{value:,.1f}",
                        xy=(bar.get_x() + bar.get_width() / 2, value),
                        xytext=(0, 4), textcoords="offset points",
                        ha="center", va="bottom", fontsize=10, fontweight="bold")

    fig.suptitle("Récapitulatif du test : classic vs virtual threads", y=1.02)
    plt.tight_layout()
    plt.savefig(output, dpi=120, bbox_inches="tight")
    plt.close()
    print(f"  ✓ {output}")


# ----------------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------------

def main():
    print("=== Génération des courbes comparatives ===\n")

    print("[1/2] Chargement des données...")
    monitor_data = {
        "classic": load_monitor_csv(RESULTS_DIR / "classic-monitor.csv"),
        "virtual": load_monitor_csv(RESULTS_DIR / "virtual-monitor.csv"),
    }
    raw_data = {
        "classic": load_k6_raw(RESULTS_DIR / "classic-k6-raw.json"),
        "virtual": load_k6_raw(RESULTS_DIR / "virtual-k6-raw.json"),
    }
    summaries = {
        "classic": load_k6_summary(RESULTS_DIR / "classic-k6-summary.json"),
        "virtual": load_k6_summary(RESULTS_DIR / "virtual-k6-summary.json"),
    }

    print("\n[2/2] Génération des charts...")
    chart_throughput_over_time(raw_data, CHARTS_DIR / "01-throughput-over-time.png")
    chart_latency_over_time(raw_data, CHARTS_DIR / "02-latency-over-time.png")
    chart_threads_over_time(monitor_data, CHARTS_DIR / "03-threads-over-time.png")
    chart_memory_over_time(monitor_data, CHARTS_DIR / "04-memory-over-time.png")
    chart_cpu_over_time(monitor_data, CHARTS_DIR / "05-cpu-over-time.png")
    if all(summaries.values()):
        chart_summary_bars(summaries, CHARTS_DIR / "06-summary-bars.png")
    else:
        print("  ! Résumés k6 absents, chart de récap non généré")
    chart_native_thread_memory_over_time(
        monitor_data, CHARTS_DIR / "07-native-thread-memory.png")

    print(f"\n✅ Courbes générées dans : {CHARTS_DIR}/")
    print("   Ouvrez les fichiers PNG pour voir les comparaisons.")


if __name__ == "__main__":
    main()
