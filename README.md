# VidConvert

Quality-preserving video compression server for Vast.ai GPU instances.

Converts video to H.265 (HEVC) or AV1 with minimal quality loss and maximum size reduction. Includes a web UI with file browser, drag-and-drop upload, conversion queue with real-time progress, and parallel workers.

Also ships Syncthing (for syncing files to/from the instance) and Sunshine (for Moonlight remote desktop streaming to Kdenlive).

---

## Port Reference

| Port | Service | Notes |
|------|---------|-------|
| **8082** | VidConvert Web UI | Main app — file browser, queue, upload |
| **8080** | Jupyter | Pre-installed in vastai base image |
| **8384** | Syncthing Web UI | File sync management |
| **22000** | Syncthing sync | Peer-to-peer file transfer (TCP) |
| **1111** | Instance Portal | Vast.ai portal (links to all apps) |
| **6006** | Tensorboard | Pre-installed in vastai base image |
| **47984** | Sunshine HTTP | Moonlight streaming (control) |
| **47989** | Sunshine HTTPS | Moonlight streaming (control TLS) |
| **47990** | Sunshine Web UI | Pairing + configuration |
| **47998–48010** | Sunshine streaming | UDP — video/audio stream to Moonlight |
| SSH | Assigned by Vast.ai | Shown after `deploy.py launch` |

---

## Deploy

No local Docker build needed. The deploy script provisions a Vast.ai instance using the pre-cached `vastai/base-image`, then passes `PROVISIONING_SCRIPT` pointing to `scripts/onstart.sh` in this repo. Vast.ai downloads and runs it after Supervisor starts — the script clones this repo and installs everything.

```bash
# Standard RTX 4090 ($0.65/hr cap)
python3 deploy.py launch

# Budget RTX 3090 ($0.45/hr cap)
python3 deploy.py launch --tier budget

# Custom GPU / price
python3 deploy.py launch --gpu A40 --max-price 1.20

# Custom credentials
python3 deploy.py launch --root-pass mypass --sunshine-user me --sunshine-pass mypass
```

**GPU tiers:**

| Tier | GPU | VRAM | Max $/hr |
|------|-----|------|----------|
| `budget` | RTX 3090 | 24 GB | $0.45 |
| `standard` | RTX 4090 | 24 GB | $0.65 |
| `large` | A40 | 48 GB | $1.10 |
| `pro` | A100 SXM4 | 80 GB | $2.20 |

China servers are excluded by default (high failure rate). Override with `--exclude-countries ""`.

---

## Other Commands

```bash
# List running instances
python3 deploy.py status

# Stream provisioning log (once SSH is ready, ~1 min after boot)
python3 deploy.py logs [instance_id]

# SSH into instance
python3 deploy.py ssh [instance_id]

# Push updated webui/ and restart service (hot update)
python3 deploy.py update [instance_id]

# Destroy instance — stops billing
python3 deploy.py destroy <instance_id>
```

---

## Provisioning (~5 min on first boot)

`scripts/onstart.sh` runs automatically via `PROVISIONING_SCRIPT`. It:

1. Clones this repo to `/app`
2. Installs system packages: Xvfb, XFCE4, PulseAudio, Sunshine dependencies
3. Installs FFmpeg (static build with libsvtav1, libx265, nvenc)
4. Installs Sunshine (Moonlight streaming server)
5. Installs Kdenlive
6. Installs Python deps into `/venv/main`
7. Writes Supervisor configs and registers all services
8. Reloads Supervisor

Log: `/var/log/vidconvert-setup.log`

---

## Using VidConvert

Open `http://<host>:8082` after provisioning completes.

- **Browse** — navigate to any directory under `/data`, `/workspace`, or `/tmp`
- **Upload** — drag files onto the page or use the upload button (saves to `/data/uploads`)
- **Add to queue** — click a video file, choose codec + quality, click Add
- **Quality presets:**

| Preset | HEVC CRF | AV1 CRF | Use when |
|--------|----------|---------|----------|
| `lossless` | 18 | 18 | Archival, zero visible difference |
| `high` | 22 | 22 | High quality, good compression |
| `balanced` | 26 | 26 | Default — best size/quality tradeoff |
| `compact` | 30 | 30 | Maximum compression, some quality loss |

If the source is already H.265 or AV1, re-encoding is skipped. If the encoded output is larger than the source, the original is copied instead.

---

## Syncthing Setup

1. Open `http://<host>:8384`
2. Add your local machine as a remote device
3. Share `/data/input` (sync videos **to** the instance for conversion)
4. Share `/data/output` (sync converted files **back** to your machine)

---

## Sunshine / Moonlight Streaming

Sunshine provides a remote GPU desktop for running Kdenlive on the instance and streaming it to your machine via Moonlight.

1. Open `https://<host>:47990` (Sunshine web UI — accept the self-signed cert)
2. Default login: `admin` / `sunshine` (override with `--sunshine-user` / `--sunshine-pass`)
3. Open Moonlight on your local machine → Add Custom Host → enter `<host>`
4. Click the instance in Moonlight → enter the pairing PIN shown in the Sunshine web UI
5. Launch **Desktop** (XFCE4) or **Kdenlive** directly

---

## Architecture

```
vastai/base-image (pre-cached on Vast.ai hosts)
├── Supervisor          — manages all services
├── Syncthing :8384     — file sync
├── Jupyter :8080       — notebooks
└── PROVISIONING_SCRIPT → scripts/onstart.sh
    ├── FFmpeg          — H.265 / AV1 encoding
    ├── Xvfb :1         — virtual display
    ├── XFCE4           — desktop (for Sunshine)
    ├── PulseAudio      — audio (for Sunshine)
    ├── Sunshine :47990 — Moonlight streaming server
    ├── Kdenlive        — video editor (via Sunshine)
    └── VidConvert :8082 — this app (FastAPI + vanilla JS)
```

Data directories on the instance:

| Path | Purpose |
|------|---------|
| `/data/input` | Source videos (sync here via Syncthing) |
| `/data/output` | Converted videos (sync back via Syncthing) |
| `/data/uploads` | Files uploaded via the web UI |
| `/app/webui` | Application code |
| `/config/sunshine` | Sunshine configuration |
