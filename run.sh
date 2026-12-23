#!/usr/bin/env bash
# Open EcoShift on this computer: one process, one address, nothing to install
# if a Python with the packages below is present (Anaconda has them).
set -euo pipefail
cd "$(dirname "$0")"

PORT="${PORT:-8000}"
URL="http://127.0.0.1:$PORT"
NEEDS="import fastapi, uvicorn, pandas, pyarrow, xgboost, sklearn, joblib, requests, pydantic_settings"

if curl -fsS -m 3 "$URL/health" 2>/dev/null | grep -q model_loaded; then
    echo "EcoShift is already running: $URL"
    if command -v open >/dev/null; then open "$URL"; fi
    exit 0
fi

if [ ! -f frontend/dist/index.html ]; then
    echo "The page has not been built yet. Run once (needs Node.js):" >&2
    echo "  cd frontend && npm install && npm run build" >&2
    exit 1
fi

PY=""
for cand in "$PWD/backend/.venv/bin/python" /opt/anaconda3/bin/python3 "$HOME/anaconda3/bin/python3" python3; do
    if command -v "$cand" >/dev/null 2>&1 && "$cand" -c "$NEEDS" >/dev/null 2>&1; then
        PY="$cand"; break
    fi
done
if [ -z "$PY" ]; then
    echo "No Python with the needed packages was found. Set one up with:" >&2
    echo "  cd backend && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt" >&2
    exit 1
fi

cd backend
if [ ! -f data/historical_data.parquet ]; then "$PY" data/data_ingest.py; fi
if [ ! -f ml/forecaster.pkl ]; then "$PY" ml/train_model.py; fi

# Open the browser once the server answers, unless another page shows it (NO_OPEN=1)
[ -n "${NO_OPEN:-}" ] || (
    for _ in $(seq 1 60); do
        if curl -fsS -m 2 "$URL/health" >/dev/null 2>&1; then
            if command -v open >/dev/null; then open "$URL"; else echo "Open $URL"; fi
            break
        fi
        sleep 1
    done
) &
echo "EcoShift: $URL (Ctrl+C to stop)"
exec "$PY" -m uvicorn api.main:app --host 127.0.0.1 --port "$PORT"
