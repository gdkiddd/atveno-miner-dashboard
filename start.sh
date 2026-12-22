#!/usr/bin/env bash
set -euo pipefail

SOURCE="${BASH_SOURCE[0]}"
while [ -L "$SOURCE" ]; do
  DIR="$(cd -P "$(dirname "$SOURCE")" && pwd)"
  SOURCE="$(readlink "$SOURCE")"
  [[ "$SOURCE" != /* ]] && SOURCE="$DIR/$SOURCE"
done
ROOT_DIR="$(cd -P "$(dirname "$SOURCE")" && pwd)"
cd "$ROOT_DIR"

# install.sh keeps its own Python environment here.
if [ -x "$ROOT_DIR/.venv/bin/python" ]; then
  export PATH="$ROOT_DIR/.venv/bin:$PATH"
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "Error: python3 not found. Please install Python 3.9+ first." >&2
  exit 1
fi

if [ ! -f "$ROOT_DIR/config.json" ]; then
  if [ -f "$ROOT_DIR/config.example.json" ]; then
    cp "$ROOT_DIR/config.example.json" "$ROOT_DIR/config.json"
    echo "Created config.json from config.example.json (please configure wallet/pool in settings)."
  else
    echo "Error: config.json and config.example.json are both missing." >&2
    exit 1
  fi
fi

if ! python3 -c "import psutil" >/dev/null 2>&1; then
  echo "Installing dependencies from requirements.txt..."
  python3 -m pip install -r "$ROOT_DIR/requirements.txt"
fi

LISTEN_ADDR="$(python3 -c '
import json
with open("config.json", "r", encoding="utf-8") as f:
    cfg = json.load(f)
print(cfg.get("listen", "127.0.0.1:8765"))
')"
HOST="${LISTEN_ADDR%:*}"
PORT="${LISTEN_ADDR##*:}"
URL="http://${HOST}:${PORT}"

is_listening() {
  python3 - "$HOST" "$PORT" <<'PY'
import socket, sys
host, port = sys.argv[1], int(sys.argv[2])
with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
    s.settimeout(0.5)
    sys.exit(0 if s.connect_ex((host, port)) == 0 else 1)
PY
}

open_browser() {
  if command -v open >/dev/null 2>&1; then
    open "$URL" >/dev/null 2>&1 || true
  elif command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$URL" >/dev/null 2>&1 || true
  fi
}

if is_listening; then
  echo "ATVENO Miner Dashboard is already running at $URL"
  open_browser
  exit 0
fi

if [ "${1:-}" = "--bg" ]; then
  LOG_FILE="${TMPDIR:-/tmp}/atveno-dashboard.log"
  nohup python3 -B "$ROOT_DIR/server.py" >"$LOG_FILE" 2>&1 &
  PID=$!
  for _ in $(seq 1 30); do
    if is_listening; then
      echo "ATVENO Miner Dashboard started in background (PID $PID): $URL"
      echo "Log: $LOG_FILE"
      open_browser
      exit 0
    fi
    sleep 0.2
  done
  echo "Error: Dashboard failed to start. Check log: $LOG_FILE" >&2
  exit 1
fi

(
  for _ in $(seq 1 30); do
    if is_listening; then
      open_browser
      break
    fi
    sleep 0.2
  done
) &

echo "Starting ATVENO Miner Dashboard at $URL (Ctrl+C to stop)..."
exec python3 -B "$ROOT_DIR/server.py"
