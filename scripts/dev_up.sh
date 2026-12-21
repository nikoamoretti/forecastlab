#!/bin/zsh
# Start the API and the site on this Mac and open it. Control-C (or closing the window) stops both.
set -euo pipefail
cd "$(dirname "$0")/.."

uv sync --extra dev --frozen
[[ -d apps/web/node_modules ]] || (cd apps/web && npm ci)

trap 'kill 0' INT TERM EXIT
.venv/bin/uvicorn forecastlab_api.main:app --host 127.0.0.1 --port 8765 &
(cd apps/web && FORECASTLAB_API_ORIGIN=http://127.0.0.1:8765 exec ./node_modules/.bin/next dev --hostname 127.0.0.1 --port 3000) &

until curl -sf http://127.0.0.1:3000/login >/dev/null; do sleep 0.5; done
echo "ForecastLab is ready at http://127.0.0.1:3000"
[[ "${FORECASTLAB_NO_BROWSER:-0}" == 1 ]] || open http://127.0.0.1:3000
wait
