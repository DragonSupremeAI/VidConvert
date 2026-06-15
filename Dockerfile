# VidConvert — Vast.ai GPU workstation + video conversion server
#
# NOTE: You do NOT need to build this image to deploy on Vast.ai.
# The recommended approach is the SCP+onstart.sh method in deploy.py,
# which uses a pre-cached base image (no local disk/build required).
# This Dockerfile is provided for teams who want a baked image instead.
#
# Base: CUDA 12.1 runtime on Ubuntu 22.04 (for Sunshine GPU streaming)
# Extends the official Vast.ai base image — layers already cached on Vast.ai hosts.
# Includes: Supervisor, Syncthing, Python /venv/main, Jupyter, Vast CLI, dev tools.
# CUDA 12.9 minor-version compat: runs on any host with a CUDA 12.x driver.
FROM vastai/base-image:cuda-12.9.2-auto

ENV DEBIAN_FRONTEND=noninteractive \
    TZ=UTC \
    DISPLAY=:1 \
    XVFB_RESOLUTION=1920x1080x24

# ── Packages NOT in the vastai base image ────────────────────────────────────
# (base already has: supervisor, syncthing, python /venv/main, git, curl, htop…)
RUN apt-get update && apt-get install -y --no-install-recommends \
    # Virtual display + desktop (for Sunshine/Kdenlive remote access)
    xvfb x11-xserver-utils dbus-x11 \
    xfce4 xfce4-terminal xfce4-taskmanager thunar \
    # Sunshine dependencies
    libcap2 libdrm2 libevdev2 libnuma1 \
    libpulse0 libxcb1 libxcb-shm0 libxcb-xfixes0 \
    libopus0 libssl3 \
    # Audio (for Sunshine streaming)
    pulseaudio \
    # OpenGL (Sunshine virtual display)
    mesa-utils libgl1-mesa-glx \
    && apt-get clean && rm -rf /var/lib/apt/lists/*

# ── FFmpeg (static build — latest with libsvtav1, libx265, nvenc) ─────────
RUN wget -q "https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-amd64-static.tar.xz" \
         -O /tmp/ffmpeg.tar.xz \
    && mkdir -p /tmp/ffmpeg-src \
    && tar xf /tmp/ffmpeg.tar.xz -C /tmp/ffmpeg-src --strip-components=1 \
    && cp /tmp/ffmpeg-src/ffmpeg /usr/local/bin/ffmpeg \
    && cp /tmp/ffmpeg-src/ffprobe /usr/local/bin/ffprobe \
    && chmod +x /usr/local/bin/ffmpeg /usr/local/bin/ffprobe \
    && rm -rf /tmp/ffmpeg* \
    && ffmpeg -version

# ── Kdenlive ────────────────────────────────────────────────────────────────
RUN apt-get update && apt-get install -y --no-install-recommends \
    kdenlive \
    && apt-get clean && rm -rf /var/lib/apt/lists/*

# ── Sunshine (Moonlight streaming server) ───────────────────────────────────
ARG SUNSHINE_VERSION=0.23.1
RUN wget -q \
    "https://github.com/LizardByte/Sunshine/releases/download/v${SUNSHINE_VERSION}/sunshine-ubuntu-22.04-amd64.deb" \
    -O /tmp/sunshine.deb \
    && apt-get install -y --no-install-recommends /tmp/sunshine.deb \
    && rm /tmp/sunshine.deb \
    && apt-get clean && rm -rf /var/lib/apt/lists/*

# ── Python dependencies — install into vastai base's /venv/main ──────────────
COPY webui/backend/requirements.txt /tmp/requirements.txt
RUN /venv/main/bin/pip install --no-cache-dir -r /tmp/requirements.txt \
    && rm /tmp/requirements.txt

# ── Application ──────────────────────────────────────────────────────────────
COPY webui/ /app/webui/
COPY scripts/ /scripts/
RUN chmod +x /scripts/*.sh

# ── Add our supervisor conf files ────────────────────────────────────────────
# (base image supervisord reads /etc/supervisor/conf.d/)
COPY scripts/supervisor/ /etc/supervisor/conf.d/
RUN install -d /opt/supervisor-scripts && \
    printf '#!/bin/bash\nsource /venv/main/bin/activate\nexec python /app/webui/backend/main.py\n' \
    > /opt/supervisor-scripts/vidconvert.sh && \
    chmod +x /opt/supervisor-scripts/vidconvert.sh

# ── Data directories ──────────────────────────────────────────────────────────
RUN mkdir -p /data/input /data/output /data/uploads /config/sunshine

WORKDIR /app

# Ports:
#   8082  — VidConvert web UI  (8080 = Jupyter in the vast base image)
#   8384  — Syncthing web UI   (pre-configured in vastai base)
#  22000  — Syncthing sync
#  47984  — Sunshine HTTP
#  47989  — Sunshine HTTPS
#  47990  — Sunshine web UI / pairing
#  47998-48010 — Sunshine streaming UDP
EXPOSE 8082 8384 22000 47984 47989 47990

# Base image provides its own ENTRYPOINT that boots supervisor etc.
# Our supervisor conf files in /etc/supervisor/conf.d/ are picked up automatically.
# Use PROVISIONING_SCRIPT env var to run onstart.sh at first boot instead
# of baking startup logic into CMD.
CMD ["/opt/instance-tools/bin/entrypoint.sh"]
