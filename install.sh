#!/usr/bin/env bash
# One-command setup for macOS and Linux. Safe to run again.
#
#   ATVENO_WALLET   0x... reward address (required on a new machine)
#   ATVENO_WORKER   machine name (optional, defaults to the host name)
#   ATVENO_TOKEN    personal ingest token from atveno.space/miner (optional)
#   ATVENO_DIR      install directory (optional)
set -euo pipefail

REPO="https://github.com/gdkiddd/atveno-miner-dashboard"
BRANCH="main"

say() { printf '==> %s\n' "$*"; }
die() { printf 'Error: %s\n' "$*" >&2; exit 1; }

case "$(uname -s)" in
  Darwin | Linux) ;;
  *) die "use install.ps1 on Windows" ;;
esac
[ "$(id -u)" != "0" ] || [ "$(uname -s)" = "Linux" ] || die "do not run this with sudo on macOS"
command -v curl >/dev/null 2>&1 || die "curl is required"

# On a Mac without the Command Line Tools, git and python3 are stubs that open
# a dialog, so they must not be called.
have_dev_tool() {
  local path
  path="$(command -v "$1" 2>/dev/null)" || return 1
  if [ "$(uname -s)" = "Darwin" ] && [ "$path" = "/usr/bin/$1" ]; then
    xcode-select -p >/dev/null 2>&1 || return 1
  fi
}

if [ -n "${ATVENO_DIR:-}" ]; then
  DIR="$ATVENO_DIR"
elif [ -f "$HOME/projects/atveno-miner-dashboard/server.py" ]; then
  DIR="$HOME/projects/atveno-miner-dashboard"
else
  DIR="$HOME/atveno-miner-dashboard"
fi

if [ -n "${ATVENO_SKIP_FETCH:-}" ]; then
  say "Using the code in $DIR as it is"
elif [ -d "$DIR/.git" ] && have_dev_tool git; then
  say "Updating $DIR"
  git -C "$DIR" pull --ff-only || say "Could not update (local changes?). Continuing with the current code."
elif [ ! -e "$DIR" ] && have_dev_tool git; then
  say "Downloading the dashboard to $DIR"
  git clone --depth 1 -b "$BRANCH" "$REPO.git" "$DIR"
else
  say "Downloading the dashboard to $DIR"
  mkdir -p "$DIR"
  curl -fsSL --retry 3 "$REPO/archive/refs/heads/$BRANCH.tar.gz" | tar -xz -C "$DIR" --strip-components 1
fi
[ -f "$DIR/deploy.py" ] || die "$DIR has no deploy.py. Update that copy, or set ATVENO_DIR to a new directory."
cd "$DIR"

PY="$DIR/.venv/bin/python"
if ! { [ -x "$PY" ] && "$PY" -c 'import psutil' >/dev/null 2>&1; }; then
  say "Preparing Python"
  ready=""
  if have_dev_tool python3 && python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))'; then
    if python3 -m venv --clear .venv >/dev/null 2>&1 && "$PY" -m pip install -q -r requirements.txt; then
      ready=1
    fi
  fi
  if [ -z "$ready" ]; then
    # No usable Python: uv brings its own, without root.
    UV_DIR="$HOME/.local/share/atveno/uv"
    if [ ! -x "$UV_DIR/uv" ]; then
      curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR="$UV_DIR" UV_NO_MODIFY_PATH=1 sh
    fi
    "$UV_DIR/uv" venv --clear --python 3.12 .venv
    "$UV_DIR/uv" pip install --python "$PY" -r requirements.txt
  fi
fi

exec "$PY" -B "$DIR/deploy.py"
