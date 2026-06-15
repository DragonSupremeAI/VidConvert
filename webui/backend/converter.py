"""FFmpeg wrapper for quality-preserving video compression."""

import json
import os
import subprocess
import shutil
from typing import Callable, Optional

# CRF presets: (hevc_cpu, hevc_nvenc_cq, av1_svt)
# Targeting visually identical quality to H.264 CRF 23 (the common broadcast standard)
QUALITY_PRESETS = {
    "lossless": (18, 18, 25),    # Very conservative — nearly indistinguishable
    "high":     (22, 22, 30),    # High quality, good compression
    "balanced": (26, 26, 35),    # Default — great size/quality tradeoff
    "compact":  (30, 30, 42),    # Noticeable only on extreme zooming
}

CODEC_EXTS = {
    "hevc":  ".mp4",
    "av1":   ".mkv",
    "copy":  None,  # preserve original
}


def probe(path: str) -> dict:
    """Return ffprobe JSON for the given file."""
    cmd = [
        "ffprobe", "-v", "quiet",
        "-print_format", "json",
        "-show_format", "-show_streams",
        path,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return json.loads(result.stdout)


def get_duration_us(probe_data: dict) -> int:
    """Return duration in microseconds."""
    fmt = probe_data.get("format", {})
    dur = float(fmt.get("duration", 0))
    return int(dur * 1_000_000)


def get_video_codec(probe_data: dict) -> str:
    for s in probe_data.get("streams", []):
        if s.get("codec_type") == "video":
            return s.get("codec_name", "")
    return ""


def already_efficient(codec: str) -> bool:
    return codec.lower() in ("hevc", "h265", "av1", "vp9")


def detect_gpu() -> bool:
    """Return True if NVENC is available."""
    try:
        result = subprocess.run(
            ["ffmpeg", "-hide_banner", "-encoders"],
            capture_output=True, text=True, timeout=5,
        )
        return "hevc_nvenc" in result.stdout
    except Exception:
        return False


HAS_GPU = detect_gpu()


def build_cmd(
    input_path: str,
    output_path: str,
    codec: str,
    quality: str,
    use_gpu: bool,
    progress_pipe: int,
) -> list[str]:
    crf_cpu, cq_nvenc, crf_av1 = QUALITY_PRESETS.get(quality, QUALITY_PRESETS["balanced"])

    cmd = ["ffmpeg", "-y", "-hide_banner"]

    if use_gpu and HAS_GPU:
        cmd += ["-hwaccel", "cuda", "-hwaccel_output_format", "cuda"]

    cmd += ["-i", input_path]

    if codec == "hevc":
        if use_gpu and HAS_GPU:
            cmd += [
                "-c:v", "hevc_nvenc",
                "-rc:v", "vbr",
                "-cq:v", str(cq_nvenc),
                "-preset", "p6",          # p6 = high quality
                "-profile:v", "main10",
                "-b_ref_mode", "middle",
            ]
        else:
            cmd += [
                "-c:v", "libx265",
                "-crf", str(crf_cpu),
                "-preset", "medium",
                "-x265-params", "me=star:subme=4:rd=5",
            ]
    elif codec == "av1":
        cmd += [
            "-c:v", "libsvtav1",
            "-crf", str(crf_av1),
            "-preset", "6",           # 0-13, lower=slower/better
            "-svtav1-params", "tune=0:film-grain=0",
        ]
    else:
        cmd += ["-c:v", "copy"]

    # Audio: copy unless stream map needs it
    cmd += [
        "-c:a", "copy",
        "-c:s", "copy",
        "-map", "0",                  # include all streams
        "-map_chapters", "0",
        "-map_metadata", "0",
        "-progress", f"pipe:{progress_pipe}",
        "-nostats",
        output_path,
    ]
    return cmd


def convert(
    input_path: str,
    output_path: str,
    codec: str = "hevc",
    quality: str = "balanced",
    use_gpu: bool = True,
    on_progress: Optional[Callable[[float, Optional[float]], None]] = None,
    cancel_event=None,
) -> dict:
    """
    Convert video. Returns dict with output_path, input_size, output_size.
    on_progress(pct 0-100, eta_seconds)
    """
    info = probe(input_path)
    duration_us = get_duration_us(info)
    input_size = os.path.getsize(input_path)

    # Skip re-encoding if already efficient and same codec requested
    src_codec = get_video_codec(info)
    if codec != "copy" and already_efficient(src_codec):
        # Remux to requested container without re-encoding to save time
        codec = "copy"

    os.makedirs(os.path.dirname(output_path), exist_ok=True)

    import time

    # Use a pipe-r/w pair for progress
    r_fd, w_fd = os.pipe()

    cmd = build_cmd(input_path, output_path, codec, quality, use_gpu, w_fd)

    proc = subprocess.Popen(
        cmd,
        pass_fds=(w_fd,),
        stderr=subprocess.PIPE,
        close_fds=True,
    )
    os.close(w_fd)

    progress_file = os.fdopen(r_fd, "r", buffering=1)
    start_time = time.monotonic()

    try:
        buf = ""
        while True:
            if cancel_event and cancel_event.is_set():
                proc.kill()
                raise InterruptedError("Cancelled")

            chunk = progress_file.read(256)
            if not chunk:
                break
            buf += chunk

            while "\n" in buf:
                line, buf = buf.split("\n", 1)
                line = line.strip()
                if line.startswith("out_time_us="):
                    try:
                        out_us = int(line.split("=", 1)[1])
                        if duration_us > 0:
                            pct = min(100.0, out_us / duration_us * 100)
                            elapsed = time.monotonic() - start_time
                            if pct > 0.5:
                                eta = elapsed / (pct / 100) * (1 - pct / 100)
                            else:
                                eta = None
                            if on_progress:
                                on_progress(pct, eta)
                    except ValueError:
                        pass
    finally:
        progress_file.close()

    proc.wait()

    if proc.returncode != 0:
        err = proc.stderr.read().decode(errors="replace") if proc.stderr else ""
        raise RuntimeError(f"FFmpeg exited {proc.returncode}: {err[-500:]}")

    output_size = os.path.getsize(output_path) if os.path.exists(output_path) else 0

    # If output is larger, keep input (just copy)
    if output_size > input_size and codec != "copy":
        shutil.copy2(input_path, output_path)
        output_size = input_size

    if on_progress:
        on_progress(100.0, 0.0)

    return {
        "output_path": output_path,
        "input_size": input_size,
        "output_size": output_size,
        "src_codec": src_codec,
        "skipped_encode": codec == "copy",
    }
