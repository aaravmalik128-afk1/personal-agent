#!/usr/bin/env bash
# personal-agent installer (Ubuntu / Debian ke liye likha, baaki Linux pe bhi chalega).
#
# Kya karta hai:
#   1. Python version check
#   2. .venv banata hai (koi pip package nahi chahiye - zero dependencies)
#   3. .env banata hai aur aapse token / provider / key poochta hai
#   4. config check chalata hai
#   5. chahe to systemd service install + start kar deta hai
#
# Usage:
#   ./install.sh                 # poochh-poochh ke install
#   ./install.sh --no-service    # sirf setup, service nahi
#   ./install.sh --yes           # bina poochhe (env vars se values lo)
#   ./install.sh --help
set -euo pipefail

APP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="$APP_DIR/.env"
ENV_EXAMPLE="$APP_DIR/.env.example"
VENV_DIR="$APP_DIR/.venv"
SERVICE_NAME="personal-agent"
SERVICE_SRC="$APP_DIR/deploy/personal-agent.service"
INSTALL_SERVICE=1
ASSUME_YES=0

say() { printf '%s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

for arg in "$@"; do
  case "$arg" in
    --no-service) INSTALL_SERVICE=0 ;;
    --yes|-y) ASSUME_YES=1 ;;
    --help|-h)
      sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    *) die "pata nahi kya hai: $arg (--help dekho)" ;;
  esac
done

# ------------------------------------------------------------------ 1. python
PYTHON_BIN="${PYTHON_BIN:-python3}"
command -v "$PYTHON_BIN" >/dev/null 2>&1 || die "python3 nahi mila. Chalao: sudo apt install -y python3 python3-venv"
"$PYTHON_BIN" - <<'PY' || die "Python 3.10 ya usse naya chahiye"
import sys
raise SystemExit(0 if sys.version_info >= (3, 10) else 1)
PY
say "Python: $("$PYTHON_BIN" -V 2>&1)"

# --------------------------------------------------------------------- 2. venv
if [ ! -x "$VENV_DIR/bin/python" ]; then
  say "venv bana raha hoon: $VENV_DIR"
  "$PYTHON_BIN" -m venv "$VENV_DIR" || die "venv nahi bana. Chalao: sudo apt install -y python3-venv"
fi
PY_BIN="$VENV_DIR/bin/python"
say "venv ready: $PY_BIN"

# ---------------------------------------------------------------------- 3. .env
if [ ! -f "$ENV_FILE" ]; then
  [ -f "$ENV_EXAMPLE" ] || die ".env.example nahi mila"
  cp "$ENV_EXAMPLE" "$ENV_FILE"
  chmod 600 "$ENV_FILE"
  say ".env bana diya (copy of .env.example)"
fi

set_env() { # key value
  "$PY_BIN" - "$ENV_FILE" "$1" "$2" <<'PY'
import pathlib
import sys

path, key, value = sys.argv[1], sys.argv[2], sys.argv[3]
p = pathlib.Path(path)
lines = p.read_text(encoding="utf-8").splitlines()
out, done = [], False
for line in lines:
    if line.startswith(key + "="):
        out.append(f"{key}={value}")
        done = True
    else:
        out.append(line)
if not done:
    out.append(f"{key}={value}")
p.write_text("\n".join(out).rstrip() + "\n", encoding="utf-8")
PY
}

get_env() { # key -> value (ya khaali)
  "$PY_BIN" - "$ENV_FILE" "$1" <<'PY'
import pathlib
import sys

path, key = sys.argv[1], sys.argv[2]
for line in pathlib.Path(path).read_text(encoding="utf-8").splitlines():
    if line.startswith(key + "="):
        print(line.split("=", 1)[1].strip())
        break
PY
}

INTERACTIVE=1
if [ "$ASSUME_YES" -eq 1 ] || [ ! -t 0 ]; then
  INTERACTIVE=0
fi

TOKEN="${TELEGRAM_BOT_TOKEN:-$(get_env TELEGRAM_BOT_TOKEN)}"
PROVIDER="${MODEL_PROVIDER:-$(get_env MODEL_PROVIDER)}"
PROVIDER="${PROVIDER:-gemini}"
API_KEY=""

if [ "$INTERACTIVE" -eq 1 ]; then
  say ""
  say "--- Setup ---"
  if [ -z "$TOKEN" ]; then
    say "Telegram bot token chahiye (@BotFather -> /newbot)."
    read -r -p "Token: " TOKEN
  fi
  read -r -p "Provider [gemini/openrouter] (default: $PROVIDER): " answer || answer=""
  if [ -n "$answer" ]; then
    PROVIDER="$answer"
  fi
  PROVIDER="$(printf '%s' "$PROVIDER" | tr '[:upper:]' '[:lower:]')"
  case "$PROVIDER" in
    gemini)
      read -rs -p "Gemini API key (aistudio.google.com, free): " API_KEY
      say ""
      ;;
    openrouter)
      read -rs -p "OpenRouter API key (openrouter.ai, free): " API_KEY
      say ""
      read -r -p "OpenRouter model id (jaise meta/muse-ember-1.1:free): " OR_MODEL || OR_MODEL=""
      if [ -n "$OR_MODEL" ]; then
        set_env OPENROUTER_MODEL "$OR_MODEL"
      fi
      ;;
    mock)
      say "mock provider: model offline rahega, sirf flow test karne ke liye."
      ;;
    *) die "provider samajh nahi aaya: $PROVIDER (gemini, openrouter, mock)" ;;
  esac
fi

case "$PROVIDER" in
  gemini|openrouter|mock) ;;
  *) die "MODEL_PROVIDER galat hai: $PROVIDER" ;;
esac

if [ -n "$TOKEN" ]; then
  set_env TELEGRAM_BOT_TOKEN "$TOKEN"
fi
set_env MODEL_PROVIDER "$PROVIDER"
if [ -n "$API_KEY" ]; then
  if [ "$PROVIDER" = "gemini" ]; then
    set_env GEMINI_API_KEY "$API_KEY"
  else
    set_env OPENROUTER_API_KEY "$API_KEY"
  fi
fi

if [ -z "$TOKEN" ]; then
  say ""
  say "Dhyan do: TELEGRAM_BOT_TOKEN khaali hai. .env me daal ke phir chalao."
fi

mkdir -p "$APP_DIR/workspace"

# --------------------------------------------------------------- 4. config check
say ""
say "Config check:"
if ! "$PY_BIN" -m agent --env-file "$ENV_FILE" --check; then
  die "config check fail hua. .env dekho aur phir dobara chalao: $0"
fi

# ------------------------------------------------------------------ 5. service
if [ "$INSTALL_SERVICE" -eq 1 ] && command -v systemctl >/dev/null 2>&1 && [ -f "$SERVICE_SRC" ]; then
  RUN_USER="$(id -un)"
  if [ "$INTERACTIVE" -eq 1 ]; then
    read -r -p "systemd service install karke auto-start karun? [Y/n]: " answer
    case "${answer:-Y}" in
      [Nn]*) INSTALL_SERVICE=0 ;;
    esac
  fi
fi

if [ "$INSTALL_SERVICE" -eq 1 ] && command -v systemctl >/dev/null 2>&1 && [ -f "$SERVICE_SRC" ]; then
  RUN_USER="$(id -un)"
  RENDERED="$(mktemp)"
  sed -e "s|__APP_DIR__|$APP_DIR|g" -e "s|__RUN_USER__|$RUN_USER|g" "$SERVICE_SRC" > "$RENDERED"
  say ""
  say "systemd service install kar raha hoon (sudo chahiye)..."
  sudo install -m 644 "$RENDERED" "/etc/systemd/system/$SERVICE_NAME.service"
  rm -f "$RENDERED"
  sudo systemctl daemon-reload
  sudo systemctl enable --now "$SERVICE_NAME"
  sleep 1
  sudo systemctl --no-pager --lines=5 status "$SERVICE_NAME" || true
  say ""
  say "Service chalu. Logs: journalctl -u $SERVICE_NAME -f"
else
  say ""
  say "Service install nahi ki. Manually chalane ke liye:"
  say "  cd $APP_DIR && .venv/bin/python -m agent"
fi

say ""
say "Baaki kaam:"
say "  1. Telegram pe apne bot ko message karo."
say "  2. Bot aapka chat id bata dega - usse .env ke TELEGRAM_ALLOWED_CHAT_IDS me daalo."
say "  3. Restart: sudo systemctl restart $SERVICE_NAME   (ya process dobara chalao)"
say ""
say "Ho gaya."
