#!/usr/bin/env bash
# VidConvert PROVISIONING_SCRIPT — runs on the Vast.ai instance after Supervisor starts.
#
# Vast.ai base image already provides:
#   - Supervisor (running)          → we add conf files + reload
#   - Syncthing (running on 8384)   → nothing to install
#   - Python /venv/main             → we install our pip deps here
#   - Vast CLI, htop, curl, git     → already present
#
# This script: clones app from GitHub, installs FFmpeg/Sunshine/Kdenlive/Xvfb, registers services.

set -e

LOG=/var/log/vidconvert-setup.log
exec > >(tee -a "$LOG") 2>&1

echo "========================================"
echo " VidConvert setup — $(date)"
echo "========================================"

export DEBIAN_FRONTEND=noninteractive TZ=UTC

# ── 0. Clone application from GitHub ─────────────────────────────────────────
echo "[0/8] Cloning VidConvert from GitHub…"
rm -rf /app
git clone --depth 1 https://github.com/DragonSupremeAI/VidConvert.git /app
chmod +x /app/scripts/*.sh
echo "  Done"

# ── 1. System packages (not in vastai base) ───────────────────────────────────
echo "[1/8] Installing system packages…"
apt-get update -qq
apt-get install -y --no-install-recommends \
    xvfb x11-xserver-utils dbus-x11 \
    xfce4 xfce4-terminal xfce4-taskmanager thunar \
    pulseaudio \
    libcap2 libdrm2 libevdev2 libnuma1 \
    libpulse0 libxcb1 libxcb-shm0 libxcb-xfixes0 libopus0 libssl3 \
    mesa-utils libgl1-mesa-glx \
    2>/dev/null
echo "  Done"

# ── 2. FFmpeg static build (libsvtav1 + libx265 + nvenc — not in base) ────────
echo "[2/8] Installing FFmpeg…"
if ! ffmpeg -encoders 2>/dev/null | grep -q libx265; then
    wget -q "https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-amd64-static.tar.xz" \
         -O /tmp/ffmpeg.tar.xz
    mkdir -p /tmp/ffmpeg-src
    tar xf /tmp/ffmpeg.tar.xz -C /tmp/ffmpeg-src --strip-components=1
    cp /tmp/ffmpeg-src/ffmpeg  /usr/local/bin/ffmpeg
    cp /tmp/ffmpeg-src/ffprobe /usr/local/bin/ffprobe
    chmod +x /usr/local/bin/ffmpeg /usr/local/bin/ffprobe
    rm -rf /tmp/ffmpeg*
fi
echo "  $(ffmpeg -version 2>&1 | head -1)"

# ── 3. Sunshine (Moonlight streaming server) ──────────────────────────────────
echo "[3/8] Installing Sunshine…"
if ! command -v sunshine &>/dev/null; then
    SUNSHINE_VER="0.23.1"
    wget -q \
        "https://github.com/LizardByte/Sunshine/releases/download/v${SUNSHINE_VER}/sunshine-ubuntu-22.04-amd64.deb" \
        -O /tmp/sunshine.deb
    apt-get install -y --no-install-recommends /tmp/sunshine.deb 2>/dev/null
    rm /tmp/sunshine.deb
    echo "  Sunshine ${SUNSHINE_VER}"
else
    echo "  Already installed"
fi

# ── 4. Kdenlive ───────────────────────────────────────────────────────────────
echo "[4/8] Installing Kdenlive…"
if ! command -v kdenlive &>/dev/null; then
    apt-get install -y --no-install-recommends kdenlive 2>/dev/null
fi
echo "  OK"

# ── 5. Python deps into /venv/main (vastai base image Python env) ─────────────
echo "[5/8] Installing Python dependencies into /venv/main…"
/venv/main/bin/pip install --no-cache-dir --quiet \
    fastapi==0.115.0 \
    "uvicorn[standard]==0.30.6" \
    python-multipart==0.0.12 \
    aiofiles==24.1.0 \
    websockets==13.1 \
    psutil==6.0.0
echo "  Done"

# ── 6. Configure services ─────────────────────────────────────────────────────
echo "[6/8] Configuring services…"

mkdir -p /data/input /data/output /data/uploads
mkdir -p /config/sunshine
mkdir -p /run/user/0 && chmod 700 /run/user/0

# Root password for SSH
ROOT_PASS="${ROOT_PASS:-vidconvert}"
echo "root:${ROOT_PASS}" | chpasswd

SUNSHINE_USER="${SUNSHINE_USER:-admin}"
SUNSHINE_PASS="${SUNSHINE_PASS:-sunshine}"

# Sunshine config
if [ ! -f /config/sunshine/sunshine.conf ]; then
cat > /config/sunshine/sunshine.conf << 'CONF'
sunshine_name = VidConvert
port = 47989
address_family = both
credentials_file = /config/sunshine/credentials.json
encoder = nvenc
adapter_name = auto
audio_sink = auto
file_apps = /config/sunshine/apps.json
min_log_level = info
CONF
fi

if [ ! -f /config/sunshine/apps.json ]; then
cat > /config/sunshine/apps.json << 'JSON'
{
  "env": { "PATH": "$(PATH):/usr/local/bin", "DISPLAY": ":1" },
  "apps": [
    { "name": "Desktop", "image-path": "" },
    { "name": "Kdenlive", "cmd": "kdenlive", "image-path": "" },
    { "name": "Terminal", "cmd": "xfce4-terminal", "image-path": "" },
    { "name": "File Manager", "cmd": "thunar /data", "image-path": "" }
  ]
}
JSON
fi

sunshine --creds "${SUNSHINE_USER}" "${SUNSHINE_PASS}" 2>/dev/null || true

# Supervisor wrapper script for VidConvert (vastai logging convention)
install -d /opt/supervisor-scripts/utils 2>/dev/null || true
cat > /opt/supervisor-scripts/vidconvert.sh << 'SCRIPT'
#!/bin/bash
source /venv/main/bin/activate
exec python /app/webui/backend/main.py
SCRIPT
chmod +x /opt/supervisor-scripts/vidconvert.sh

# Add our supervisor conf files into /etc/supervisor/conf.d/ (base image pattern)
# Xvfb — virtual display for Sunshine + Kdenlive
cat > /etc/supervisor/conf.d/xvfb.conf << 'CONF'
[program:xvfb]
environment=PROC_NAME="%(program_name)s"
command=/usr/bin/Xvfb :1 -screen 0 1920x1080x24 -ac +extension GLX +render -noreset
autostart=true
autorestart=true
stdout_logfile=/dev/stdout
stdout_logfile_maxbytes=0
redirect_stderr=true
CONF

# XFCE4 desktop (for Moonlight/Sunshine streaming)
cat > /etc/supervisor/conf.d/desktop.conf << 'CONF'
[program:desktop]
environment=PROC_NAME="%(program_name)s",DISPLAY=":1",HOME="/root"
command=/usr/bin/startxfce4
autostart=true
autorestart=true
startsecs=3
stdout_logfile=/dev/stdout
stdout_logfile_maxbytes=0
redirect_stderr=true
CONF

# PulseAudio (required by Sunshine for audio streaming)
cat > /etc/supervisor/conf.d/pulseaudio.conf << 'CONF'
[program:pulseaudio]
environment=PROC_NAME="%(program_name)s"
command=/usr/bin/pulseaudio --system --disallow-exit --disallow-module-loading=false --daemonize=false
autostart=true
autorestart=true
stdout_logfile=/dev/stdout
stdout_logfile_maxbytes=0
redirect_stderr=true
CONF

# Sunshine (Moonlight streaming)
cat > /etc/supervisor/conf.d/sunshine.conf << 'CONF'
[program:sunshine]
environment=PROC_NAME="%(program_name)s",DISPLAY=":1",HOME="/root",XDG_RUNTIME_DIR="/run/user/0"
command=/usr/bin/sunshine /config/sunshine/sunshine.conf
autostart=true
autorestart=true
startsecs=5
stdout_logfile=/dev/stdout
stdout_logfile_maxbytes=0
redirect_stderr=true
CONF

# VidConvert web UI
WORKERS="${WORKERS:-2}"
cat > /etc/supervisor/conf.d/vidconvert.conf << CONF
[program:vidconvert]
environment=PROC_NAME="%(program_name)s",INPUT_DIR="/data/input",OUTPUT_DIR="/data/output",UPLOAD_DIR="/data/uploads",WORKERS="${WORKERS}",PORT="8082"
command=/opt/supervisor-scripts/vidconvert.sh
autostart=true
autorestart=true
stdout_logfile=/dev/stdout
stdout_logfile_maxbytes=0
redirect_stderr=true
CONF

# ── 7. Reload supervisor (already running from base image) ────────────────────
echo "[7/8] Reloading supervisor…"
supervisorctl reread
supervisorctl update

# Brief wait then status
sleep 5
echo ""
echo "Service status:"
supervisorctl status

# GPU info
if nvidia-smi &>/dev/null; then
    echo ""
    echo "GPU: $(nvidia-smi --query-gpu=name,memory.total --format=csv,noheader | head -1)"
fi

echo "[8/8] Done."
echo ""
echo "========================================"
echo " VidConvert READY"
echo " http://$(hostname -I | awk '{print $1}'):8082"
echo "========================================"
