"""VidConvert — quality-preserving video compression server."""

import asyncio
import json
import os
import socket
from contextlib import asynccontextmanager
from pathlib import Path
from typing import List, Optional

import aiofiles
import psutil
from fastapi import FastAPI, File, HTTPException, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from converter import HAS_GPU, QUALITY_PRESETS
from queue_manager import QueueManager

# ---------------------------------------------------------------------------
# Port selection
# ---------------------------------------------------------------------------

def find_available_port(preferred: int, max_attempts: int = 100) -> int:
    for port in range(preferred, preferred + max_attempts):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(("", port))
                if port != preferred:
                    print(f"  Port {preferred} in use — using {port} instead")
                return port
            except OSError:
                continue
    raise RuntimeError(f"No available port in range {preferred}–{preferred + max_attempts - 1}")


# ---------------------------------------------------------------------------
# Globals
# ---------------------------------------------------------------------------

DATA_INPUT_DIR = os.environ.get("INPUT_DIR", "/data/input")
DATA_OUTPUT_DIR = os.environ.get("OUTPUT_DIR", "/data/output")
UPLOAD_DIR = os.environ.get("UPLOAD_DIR", "/data/uploads")
DEFAULT_WORKERS = int(os.environ.get("WORKERS", "2"))

for d in (DATA_INPUT_DIR, DATA_OUTPUT_DIR, UPLOAD_DIR):
    os.makedirs(d, exist_ok=True)

queue = QueueManager(max_workers=DEFAULT_WORKERS)
ws_clients: List[WebSocket] = []


@asynccontextmanager
async def lifespan(app: FastAPI):
    loop = asyncio.get_event_loop()
    await queue.start(loop)
    yield


app = FastAPI(title="VidConvert", version="1.0", lifespan=lifespan)

# ---------------------------------------------------------------------------
# WebSocket broadcast
# ---------------------------------------------------------------------------

async def broadcast():
    if not ws_clients:
        return
    payload = json.dumps({
        "type": "update",
        "jobs": queue.list_jobs(),
        "active": queue.active_count,
    })
    dead = []
    for ws in ws_clients:
        try:
            await ws.send_text(payload)
        except Exception:
            dead.append(ws)
    for ws in dead:
        ws_clients.remove(ws)


queue.set_update_callback(broadcast)

# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------

class AddJobRequest(BaseModel):
    input_path: str
    output_dir: Optional[str] = None
    codec: str = "hevc"
    quality: str = "balanced"
    use_gpu: bool = True


class WorkersRequest(BaseModel):
    count: int

# ---------------------------------------------------------------------------
# API routes
# ---------------------------------------------------------------------------

@app.get("/api/status")
def get_status():
    cpu_pct = psutil.cpu_percent(interval=0.1)
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage("/")
    gpu_info = None
    if HAS_GPU:
        try:
            import subprocess
            r = subprocess.run(
                ["nvidia-smi", "--query-gpu=name,memory.used,memory.total,utilization.gpu",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=3,
            )
            if r.returncode == 0:
                parts = [p.strip() for p in r.stdout.strip().split(",")]
                if len(parts) >= 4:
                    gpu_info = {
                        "name": parts[0],
                        "vram_used_mb": int(parts[1]),
                        "vram_total_mb": int(parts[2]),
                        "utilization_pct": int(parts[3]),
                    }
        except Exception:
            pass
    return {
        "has_gpu": HAS_GPU,
        "gpu": gpu_info,
        "cpu_pct": cpu_pct,
        "cpu_count": os.cpu_count(),
        "mem_used_gb": round(mem.used / 1e9, 1),
        "mem_total_gb": round(mem.total / 1e9, 1),
        "disk_free_gb": round(disk.free / 1e9, 1),
        "disk_total_gb": round(disk.total / 1e9, 1),
        "input_dir": DATA_INPUT_DIR,
        "output_dir": DATA_OUTPUT_DIR,
        "workers": queue._max_workers,
        "active_jobs": queue.active_count,
        "quality_presets": list(QUALITY_PRESETS.keys()),
    }


@app.get("/api/jobs")
def list_jobs():
    return queue.list_jobs()


@app.post("/api/jobs")
async def add_job(req: AddJobRequest):
    if not os.path.exists(req.input_path):
        raise HTTPException(404, f"File not found: {req.input_path}")
    if req.codec not in ("hevc", "av1", "copy"):
        raise HTTPException(400, f"Unknown codec: {req.codec}")
    if req.quality not in QUALITY_PRESETS:
        raise HTTPException(400, f"Unknown quality: {req.quality}")
    out_dir = req.output_dir or DATA_OUTPUT_DIR
    job = queue.add_job(
        input_path=req.input_path,
        output_dir=out_dir,
        codec=req.codec,
        quality=req.quality,
        use_gpu=req.use_gpu and HAS_GPU,
    )
    await broadcast()
    return job.to_dict()


@app.delete("/api/jobs/{job_id}")
async def delete_job(job_id: str):
    if not queue.remove_job(job_id):
        raise HTTPException(404, "Job not found")
    await broadcast()
    return {"ok": True}


@app.post("/api/jobs/{job_id}/cancel")
async def cancel_job(job_id: str):
    if not queue.cancel_job(job_id):
        raise HTTPException(404, "Job not found")
    await broadcast()
    return {"ok": True}


@app.post("/api/workers")
async def set_workers(req: WorkersRequest):
    queue.set_workers(req.count)
    return {"workers": queue._max_workers}


@app.get("/api/browse")
def browse(path: str = "/"):
    target = os.path.realpath(path)
    # Restrict to safe roots
    allowed_roots = [DATA_INPUT_DIR, DATA_OUTPUT_DIR, UPLOAD_DIR,
                     "/data", "/home", "/workspace", "/tmp", "/root"]
    if not any(target.startswith(r) for r in allowed_roots):
        target = DATA_INPUT_DIR

    if not os.path.isdir(target):
        raise HTTPException(400, "Not a directory")

    entries = []
    try:
        for name in sorted(os.listdir(target)):
            full = os.path.join(target, name)
            try:
                st = os.stat(full)
                is_dir = os.path.isdir(full)
                ext = os.path.splitext(name)[1].lower()
                is_video = ext in {".mp4", ".mkv", ".mov", ".avi", ".wmv",
                                    ".flv", ".webm", ".m4v", ".ts", ".mts",
                                    ".m2ts", ".vob", ".mpg", ".mpeg"}
                entries.append({
                    "name": name,
                    "path": full,
                    "is_dir": is_dir,
                    "is_video": is_video and not is_dir,
                    "size": st.st_size,
                })
            except PermissionError:
                pass
    except PermissionError:
        pass

    parent = str(Path(target).parent) if target != "/" else None
    return {"path": target, "parent": parent, "entries": entries}


VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".avi", ".wmv", ".flv", ".webm",
              ".m4v", ".ts", ".mts", ".m2ts", ".vob", ".mpg", ".mpeg"}

@app.post("/api/upload")
async def upload_file(file: UploadFile = File(...)):
    ext = os.path.splitext(file.filename or "")[1].lower()
    if ext not in VIDEO_EXTS:
        raise HTTPException(400, "Not a supported video file")

    dest = os.path.join(UPLOAD_DIR, file.filename or "upload")
    async with aiofiles.open(dest, "wb") as f:
        while chunk := await file.read(1024 * 1024):
            await f.write(chunk)
    return {"path": dest, "size": os.path.getsize(dest)}


# ---------------------------------------------------------------------------
# WebSocket
# ---------------------------------------------------------------------------

@app.websocket("/ws")
async def websocket_endpoint(ws: WebSocket):
    await ws.accept()
    ws_clients.append(ws)
    try:
        # Send initial state
        await ws.send_text(json.dumps({
            "type": "update",
            "jobs": queue.list_jobs(),
            "active": queue.active_count,
        }))
        while True:
            await ws.receive_text()  # keep alive
    except WebSocketDisconnect:
        pass
    finally:
        if ws in ws_clients:
            ws_clients.remove(ws)


# ---------------------------------------------------------------------------
# Static files
# ---------------------------------------------------------------------------

FRONTEND_DIR = Path(__file__).parent.parent / "frontend"

@app.get("/", response_class=HTMLResponse)
async def root():
    index = FRONTEND_DIR / "index.html"
    return FileResponse(str(index))

app.mount("/", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import uvicorn
    # 8082 avoids clash with Jupyter (8080) in the vastai/base-image
    preferred = int(os.environ.get("PORT", 8082))
    port = find_available_port(preferred)
    print(f"VidConvert starting on http://0.0.0.0:{port}")
    uvicorn.run("main:app", host="0.0.0.0", port=port, reload=False)
