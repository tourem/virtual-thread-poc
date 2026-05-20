#!/usr/bin/env bash
#
# run-benchmark.sh — orchestre le benchmark virtual threads vs classic.
#
# Étapes :
#  1. Démarre Postgres + mock-external (services partagés)
#  2. Pour chaque mode (classic, virtual) :
#       a. Démarre l'API avec le bon profil Spring
#       b. Attend qu'elle soit prête
#       c. Lance le monitor en arrière-plan (collecte métriques JVM)
#       d. Lance k6 (load test)
#       e. Sauvegarde tous les résultats
#       f. Arrête l'API et le monitor
#  3. Arrête tous les conteneurs
#  4. Lance le script Python qui génère les courbes
#
# Usage :
#   ./run-benchmark.sh
#
# Prérequis :
#   - Docker + Docker Compose
#   - Python 3 avec matplotlib (pip install -r analysis/requirements.txt)
#   - k6 installé localement OU via docker (auto-détecté)

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# Durée approximative du load test k6 (utilisée pour le monitor)
LOAD_TEST_DURATION=220  # ~3min30 (cf stages dans k6-script.js)

# Détection de k6 (local ou docker)
if command -v k6 &> /dev/null; then
    K6_RUNNER="local"
    echo "✓ k6 détecté en local"
else
    K6_RUNNER="docker"
    echo "✓ k6 non détecté en local : utilisation de l'image grafana/k6 via docker"
fi

# Environnement Python isole pour ne pas dependre du python3 systeme
# (PEP 668 bloque pip install sur de nombreuses distros recentes).
VENV_DIR="analysis/.venv"
VENV_PY="$VENV_DIR/bin/python"

if [ ! -x "$VENV_PY" ]; then
    echo "  Creation du venv Python ($VENV_DIR) et installation des deps..."
    python3 -m venv "$VENV_DIR"
    "$VENV_DIR/bin/pip" install -q -r analysis/requirements.txt
fi

if ! "$VENV_PY" -c "import matplotlib" &> /dev/null; then
    echo "⚠ matplotlib indisponible dans le venv. Installation..."
    "$VENV_DIR/bin/pip" install -q -r analysis/requirements.txt
fi

echo "✓ Python venv pret : $($VENV_PY --version)"

mkdir -p results charts

# ----------------------------------------------------------------------------
# 1. Démarre les services partagés (postgres + mock)
# ----------------------------------------------------------------------------
echo ""
echo "=== [1/4] Démarrage de Postgres + mock-external ==="
docker compose up -d postgres mock-external
echo "  Attente que tout soit healthy..."
sleep 5

# Rebuild explicite de l'image API : le Dockerfile peut avoir change
# (image JDK, flag NMT, etc.) — sans cela, --force-recreate reutiliserait
# l'ancienne image en cache.
echo ""
echo "  Build de l'image API (peut prendre une minute la 1ere fois)..."
docker compose build api

# ----------------------------------------------------------------------------
# 2. Pour chaque mode : démarre l'API, lance le load test, collecte
# ----------------------------------------------------------------------------
run_mode() {
    local mode="$1"
    echo ""
    echo "=== [2/4] Mode '$mode' : démarrage de l'API ==="
    MODE="$mode" docker compose up -d --no-deps --force-recreate api

    # Attendre que l'API soit healthy
    echo "  Attente que l'API soit prête..."
    for i in {1..60}; do
        if curl -sf -X GET http://localhost:8080/actuator/health > /dev/null 2>&1; then
            echo "  ✓ API prête (mode=$mode)"
            break
        fi
        if [ "$i" -eq 60 ]; then
            echo "  ✗ API pas prête après 60 essais. Logs :"
            docker compose logs api | tail -50
            exit 1
        fi
        sleep 2
    done

    # Vérifie que le bon mode est actif
    thread_info=$(curl -s -X GET http://localhost:8080/api/orders/thread-info)
    echo "  Info thread : $thread_info"

    # Démarrage du monitor en arrière-plan
    echo "  Démarrage du monitor (poll actuator)..."
    "$VENV_PY" analysis/monitor.py "results/${mode}-monitor.csv" "$LOAD_TEST_DURATION" &
    MONITOR_PID=$!

    # Petit warmup pour amorcer le JIT
    echo "  Warmup (10s)..."
    for i in {1..50}; do
        curl -s -X GET http://localhost:8080/api/orders/$((RANDOM % 10000 + 1)) > /dev/null &
    done
    wait
    sleep 5

    # Load test k6
    echo "  Lancement du load test k6 (~3min30)..."
    if [ "$K6_RUNNER" = "local" ]; then
        k6 run \
            --out json="results/${mode}-k6-raw.json" \
            --summary-export "results/${mode}-k6-summary.json" \
            --env API_URL=http://localhost:8080 \
            load-test/k6-script.js
    else
        docker run --rm --network host \
            -v "$(pwd)/load-test:/scripts:ro" \
            -v "$(pwd)/results:/results" \
            grafana/k6:latest run \
            --out json=/results/${mode}-k6-raw.json \
            --summary-export /results/${mode}-k6-summary.json \
            --env API_URL=http://localhost:8080 \
            /scripts/k6-script.js
    fi

    # Stoppe le monitor
    echo "  Arrêt du monitor..."
    if kill -0 "$MONITOR_PID" 2>/dev/null; then
        kill "$MONITOR_PID" 2>/dev/null || true
        wait "$MONITOR_PID" 2>/dev/null || true
    fi

    # Arrête l'API (les services partagés restent)
    echo "  Arrêt de l'API (mode=$mode)..."
    docker compose stop api

    # Pause entre les deux runs pour laisser le système se calmer
    echo "  Pause de 5s avant le mode suivant..."
    sleep 5
}

run_mode classic
run_mode virtual

# ----------------------------------------------------------------------------
# 3. Arrêt complet
# ----------------------------------------------------------------------------
echo ""
echo "=== [3/4] Arrêt des conteneurs ==="
docker compose down

# ----------------------------------------------------------------------------
# 4. Génération des courbes
# ----------------------------------------------------------------------------
echo ""
echo "=== [4/4] Génération des courbes ==="
if "$VENV_PY" -c "import matplotlib" &> /dev/null; then
    "$VENV_PY" analysis/generate_charts.py
else
    echo "  ⚠ matplotlib indisponible. Pour générer les courbes plus tard :"
    echo "       $VENV_DIR/bin/pip install -r analysis/requirements.txt"
    echo "       $VENV_PY analysis/generate_charts.py"
fi

echo ""
echo "✅ Benchmark terminé !"
echo "   - Résultats bruts : results/"
echo "   - Courbes PNG     : charts/"
