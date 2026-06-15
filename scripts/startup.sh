#!/usr/bin/env bash
set -e

echo "╔══════════════════════════════════════════════╗"
echo "║         VidConvert — Vast.ai Template        ║"
echo "╚══════════════════════════════════════════════╝"

# ── Root password (for Moonlight pairing + SSH) ──────────────────────────────
ROOT_PASS="${ROOT_PASS:-vidconvert}"
echo "root:${ROOT_PASS}" | chpasswd
echo "[startup] Root password configured"

# ── Worker count ─────────────────────────────────────────────────────────────
WORKERS="${WORKERS:-2}"
export WORKERS
echo "[startup] Conversion workers: $WORKERS"

# ── Create log dirs ───────────────────────────────────────────────────────────
mkdir -p /var/log/supervisor
mkdir -p /run/user/0
chmod 700 /run/user/0

# ── Sunshine config ───────────────────────────────────────────────────────────
SUNSHINE_USER="${SUNSHINE_USER:-admin}"
SUNSHINE_PASS="${SUNSHINE_PASS:-sunshine}"

mkdir -p /config/sunshine

if [ ! -f /config/sunshine/sunshine.conf ]; then
cat > /config/sunshine/sunshine.conf << EOF
# Sunshine configuration — VidConvert template
sunshine_name = VidConvert
port = 47989
address_family = both

# Credentials for Moonlight pairing
credentials_file = /config/sunshine/credentials.json

# Display
encoder = nvenc
adapter_name = auto

# Audio
audio_sink = auto

# Apps config
file_apps = /config/sunshine/apps.json

# Logging
min_log_level = info
log_path = /var/log/supervisor/sunshine-app.log
EOF
echo "[startup] Created sunshine.conf"
fi

if [ ! -f /config/sunshine/apps.json ]; then
cat > /config/sunshine/apps.json << 'EOF'
{
  "env": {
    "PATH": "$(PATH):/usr/local/bin",
    "DISPLAY": ":1"
  },
  "apps": [
    {
      "name": "Desktop",
      "image-path": ""
    },
    {
      "name": "Kdenlive",
      "detached": [""],
      "cmd": "kdenlive",
      "image-path": ""
    },
    {
      "name": "Terminal",
      "detached": [""],
      "cmd": "xfce4-terminal",
      "image-path": ""
    },
    {
      "name": "File Manager",
      "detached": [""],
      "cmd": "thunar /data",
      "image-path": ""
    }
  ]
}
EOF
echo "[startup] Created apps.json"
fi

# Create initial Sunshine credentials using the CLI tool
if [ ! -f /config/sunshine/credentials.json ]; then
    sunshine --creds "${SUNSHINE_USER}" "${SUNSHINE_PASS}" 2>/dev/null || true
    echo "[startup] Sunshine credentials: user=${SUNSHINE_USER}"
fi

# ── Syncthing initial config ──────────────────────────────────────────────────
mkdir -p /config/syncthing
if [ ! -f /config/syncthing/config.xml ]; then
    echo "[startup] Initialising Syncthing — first run will auto-generate config"
fi

# ── GPU detection ─────────────────────────────────────────────────────────────
if nvidia-smi &>/dev/null; then
    echo "[startup] GPU detected:"
    nvidia-smi --query-gpu=name,memory.total --format=csv,noheader | head -1
    GPU_AVAILABLE=true
else
    echo "[startup] No GPU — CPU encoding only"
    GPU_AVAILABLE=false
fi
export GPU_AVAILABLE

# ── Print access info ─────────────────────────────────────────────────────────
echo ""
echo "┌─────────────────────────────────────────────────┐"
echo "│  Service URLs (replace HOST with instance IP)   │"
echo "│                                                  │"
echo "│  VidConvert UI:  http://HOST:8080               │"
echo "│  Syncthing UI:   http://HOST:8384               │"
echo "│  Sunshine UI:    https://HOST:47990             │"
echo "│                                                  │"
echo "│  Moonlight: add HOST as custom server            │"
echo "│  SSH: ssh root@HOST (pass: ${ROOT_PASS})         │"
echo "└─────────────────────────────────────────────────┘"
echo ""

# ── Start all services via supervisord ───────────────────────────────────────
exec /usr/bin/supervisord -c /scripts/supervisord.conf
