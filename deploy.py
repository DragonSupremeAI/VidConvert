#!/usr/bin/env python3
"""
VidConvert — Vast.ai deployment

Strategy: boot the vastai/base-image, pass PROVISIONING_SCRIPT as an env var.
Vast.ai downloads and runs that URL after Supervisor starts — no SCP or SSH
needed during provisioning. The script clones the app from GitHub and wires
up all services.

Usage:
  python3 deploy.py launch   [options]   # find offer, create instance
  python3 deploy.py status               # list running instances
  python3 deploy.py destroy <id>         # destroy instance (stop billing)
  python3 deploy.py logs <id>            # tail setup + service logs via SSH
  python3 deploy.py ssh <id>             # open SSH shell
  python3 deploy.py update [id]          # push updated webui/ and restart service
"""

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).parent

# ── Config ────────────────────────────────────────────────────────────────────

BASE_IMAGE = "vastai/base-image:cuda-12.9.2-auto"

# Public URL Vast.ai downloads and runs after Supervisor starts.
# Points to onstart.sh in the GitHub repo — it clones the repo and sets up services.
PROVISIONING_SCRIPT_URL = (
    "https://raw.githubusercontent.com/DragonSupremeAI/VidConvert/main/scripts/onstart.sh"
)

GPU_TIERS = {
    #          gpu_name      vram_gb  max_$/hr
    "budget":   ("RTX_3090",   24,    0.45),
    "standard": ("RTX_4090",   24,    0.65),
    "large":    ("A40",        48,    1.10),
    "pro":      ("A100_SXM4",  80,    2.20),
}

SSH_KEY = os.path.expanduser("~/.ssh/runpod_ssh_key")
SSH_OPTS = [
    "-i", SSH_KEY,
    "-o", "StrictHostKeyChecking=no",
    "-o", "ConnectTimeout=10",
    "-o", "ServerAliveInterval=30",
]

# ── Vast.ai helpers ───────────────────────────────────────────────────────────

def vastai(*args: str, check: bool = True) -> list | dict | str:
    import ast
    result = subprocess.run(
        ["vastai", *args], capture_output=True, text=True
    )
    if check and result.returncode != 0:
        print(f"vastai error: {result.stderr.strip()}", file=sys.stderr)
        sys.exit(1)
    raw = result.stdout.strip()
    for start_char in ("{", "["):
        idx = raw.find(start_char)
        if idx != -1:
            fragment = raw[idx:]
            try:
                return json.loads(fragment)
            except json.JSONDecodeError:
                pass
            try:
                return ast.literal_eval(fragment)
            except (ValueError, SyntaxError):
                pass
    return raw


def instance_info(instance_id: int) -> dict:
    result = vastai("show", "instance", str(instance_id), "--raw", check=False)
    return result if isinstance(result, dict) else {}


def wait_for_running(instance_id: int, timeout: int = 300) -> dict:
    """Poll until instance status is 'running'. No SSH check needed."""
    print("  Waiting for instance to boot", end="", flush=True)
    deadline = time.time() + timeout
    while time.time() < deadline:
        info = instance_info(instance_id)
        status = info.get("actual_status", "")
        if status == "running":
            print(" ✓")
            return info
        if status in ("error", "failed"):
            msg = info.get("status_msg", "unknown error")
            print(f"\n  ERROR: {msg}")
            raise RuntimeError(f"Instance {instance_id} failed with status '{status}': {msg}")
        print(".", end="", flush=True)
        time.sleep(10)
    print(" TIMEOUT")
    raise TimeoutError(f"Instance {instance_id} did not reach 'running' within {timeout}s")


def wait_for_ssh(instance_id: int, timeout: int = 300) -> dict:
    """Poll until instance is running AND SSH responds. Used by update/logs."""
    print("  Waiting for SSH", end="", flush=True)
    deadline = time.time() + timeout
    info = {}
    while time.time() < deadline:
        info = instance_info(instance_id)
        if info.get("actual_status") == "running":
            host = info.get("ssh_host")
            port = info.get("ssh_port")
            if host and port:
                test = subprocess.run(
                    ["ssh", *SSH_OPTS, "-p", str(port), f"root@{host}", "echo ok"],
                    capture_output=True, timeout=12,
                )
                if test.returncode == 0:
                    print(" ✓")
                    return info
        print(".", end="", flush=True)
        time.sleep(10)
    print(" TIMEOUT")
    raise TimeoutError(f"Instance {instance_id} SSH not reachable within {timeout}s")

# ── Commands ──────────────────────────────────────────────────────────────────

def cmd_launch(args):
    gpu_name, min_vram, max_price = GPU_TIERS[args.tier]
    if args.gpu:        gpu_name  = args.gpu
    if args.max_price:  max_price = args.max_price

    # ── 1. Find an offer ──────────────────────────────────────────────────────
    excluded = [c.strip().upper() for c in args.exclude_countries.split(",") if c.strip()]
    country_filter = " ".join(f'geolocation!={c}' for c in excluded)
    query = (
        f"num_gpus=1 gpu_name={gpu_name} gpu_ram>={min_vram} "
        f"reliability>0.95 inet_down>200 "
        f"dph_total<={max_price} rentable=true {country_filter}"
    )
    print(f"Searching: {gpu_name} ({min_vram}+ GB VRAM) ≤${max_price:.2f}/hr …")
    offers = vastai("search", "offers", query, "--order", "dph_total",
                    "--raw", "--limit", "10")
    if not isinstance(offers, list) or not offers:
        print(f"No offers found. Try: --tier budget  or  --max-price {max_price+0.20:.2f}")
        sys.exit(1)

    offer = offers[0]
    print(f"  Best: {offer['gpu_name']} {offer.get('gpu_ram','?')} GB "
          f"@ ${offer['dph_total']:.3f}/hr  (offer {offer['id']})")

    # ── 2. Create instance with PROVISIONING_SCRIPT ───────────────────────────
    # Vast.ai downloads PROVISIONING_SCRIPT after Supervisor starts and runs it.
    # The script clones the app from GitHub — no SCP or SSH needed during launch.
    print(f"  Image: {BASE_IMAGE}")
    print(f"  Provisioning: {PROVISIONING_SCRIPT_URL}")

    portal_cfg = (
        "localhost:1111:11111:/:Instance Portal"
        "|localhost:8080:18080:/:Jupyter"
        "|localhost:8384:8384:/:Syncthing"
        "|localhost:8082:8082:/:VidConvert"
        "|localhost:47990:47990:/:Sunshine"
    )
    # Docker-style -p and -e flags — this is the format vastai CLI expects.
    env_str = " ".join([
        "-p 1111:1111",
        "-p 8082:8082",
        "-p 8384:8384",
        "-p 47984:47984",
        "-p 47989:47989",
        "-p 47990:47990",
        "-e OPEN_BUTTON_PORT=1111",
        "-e OPEN_BUTTON_TOKEN=1",
        f"-e ROOT_PASS={args.root_pass}",
        f"-e SUNSHINE_USER={args.sunshine_user}",
        f"-e SUNSHINE_PASS={args.sunshine_pass}",
        f"-e WORKERS={args.workers}",
        f"-e PORTAL_CONFIG={portal_cfg}",
        f"-e PROVISIONING_SCRIPT={PROVISIONING_SCRIPT_URL}",
    ])

    result = vastai(
        "create", "instance", str(offer["id"]),
        "--image", BASE_IMAGE,
        "--disk",  str(args.disk),
        "--env",   env_str,
    )
    if not isinstance(result, dict) or "new_contract" not in result:
        print(f"Unexpected response: {result}")
        sys.exit(1)

    instance_id = result["new_contract"]
    print(f"  Instance {instance_id} created.")

    # ── 3. Wait for boot (no SSH needed) ─────────────────────────────────────
    info = wait_for_running(instance_id)

    # ── 4. Done — provisioning runs in background ─────────────────────────────
    _print_access_info(instance_id, info, offer, args)
    _save_instance(instance_id, info, offer)


def _print_access_info(instance_id, info, offer, args):
    host     = info.get("ssh_host", "?")
    ssh_port = info.get("ssh_port", "?")
    pub_ip   = info.get("public_ipaddr", host)
    su = getattr(args, "sunshine_user", "admin")
    sp = getattr(args, "sunshine_pass", "sunshine")
    pw = getattr(args, "root_pass", "vidconvert")
    print()
    print("┌────────────────────────────────────────────────────────────────┐")
    print(f"│  Instance {instance_id} is booting — provisioning in background   │")
    print(f"│                                                                │")
    print(f"│  VidConvert UI   http://{pub_ip}:8082  (ready in ~5 min)  │")
    print(f"│  Syncthing UI    http://{pub_ip}:8384                      │")
    print(f"│  Jupyter         http://{pub_ip}:8080  (via portal)        │")
    print(f"│  Sunshine UI     https://{pub_ip}:47990                    │")
    print(f"│    Moonlight login  {su} / {sp}                    │")
    print(f"│                                                                │")
    print(f"│  SSH  ssh -p {ssh_port} root@{host}            │")
    print(f"│       password: {pw}                                      │")
    print(f"│                                                                │")
    print(f"│  Cost: ~${offer['dph_total']:.3f}/hr                                    │")
    print(f"│  Stop: python3 deploy.py destroy {instance_id}                  │")
    print("└────────────────────────────────────────────────────────────────┘")
    print()
    print("Provisioning log (once SSH is ready, ~1 min after boot):")
    print(f"  python3 deploy.py logs {instance_id}")
    print()
    print("Syncthing setup:")
    print(f"  1. Open http://{pub_ip}:8384")
    print(f"  2. Share /data/input  (sync videos TO instance)")
    print(f"  3. Share /data/output (sync converted files BACK)")
    print()
    print("Moonlight streaming:")
    print(f"  1. Open Moonlight → Add host: {pub_ip}")
    print(f"  2. Pair with code from Sunshine web UI")
    print(f"  3. Launch 'Desktop' or 'Kdenlive'")


def _save_instance(instance_id, info, offer):
    data = {
        "id":          instance_id,
        "host":        info.get("ssh_host", ""),
        "port":        info.get("ssh_port", 0),
        "public_ip":   info.get("public_ipaddr", ""),
        "gpu":         offer.get("gpu_name", "?"),
        "dph":         offer.get("dph_total", 0),
        "launched_at": time.time(),
    }
    with open(".vidconvert_instance", "w") as f:
        json.dump(data, f, indent=2)
    print(f"Instance info saved to .vidconvert_instance")


def cmd_status(args):
    instances = vastai("show", "instances", "--raw")
    if not isinstance(instances, list) or not instances:
        print("No running instances.")
        return
    print(f"{'ID':>10}  {'GPU':20}  {'Status':12}  {'$/hr':>6}  Connection")
    print("-" * 80)
    for inst in instances:
        print(
            f"{inst.get('id','?'):>10}  "
            f"{inst.get('gpu_name','?'):20}  "
            f"{inst.get('actual_status','?'):12}  "
            f"${inst.get('dph_total',0):.3f}  "
            f"ssh -p {inst.get('ssh_port','?')} root@{inst.get('ssh_host','?')}"
        )


def cmd_destroy(args):
    iid: int = args.instance_id
    print(f"Destroying instance {iid} …")
    result = vastai("destroy", "instance", str(iid))
    print(f"  {result}")
    if os.path.exists(".vidconvert_instance"):
        os.remove(".vidconvert_instance")
    print("Billing stopped.")


def _load_saved_instance(iid_arg: int | None) -> tuple[int, str, int]:
    if iid_arg:
        info = instance_info(iid_arg)
        return iid_arg, info["ssh_host"], info["ssh_port"]
    if os.path.exists(".vidconvert_instance"):
        with open(".vidconvert_instance") as f:
            d = json.load(f)
        return d["id"], d["host"], d["port"]
    print("No instance ID given and .vidconvert_instance not found.")
    sys.exit(1)


def cmd_logs(args):
    iid, host, port = _load_saved_instance(getattr(args, "instance_id", None))
    print(f"Connecting to instance {iid} for logs (SSH must be ready) …")
    os.execvp("ssh", [
        "ssh", *SSH_OPTS, "-t", "-p", str(port), f"root@{host}",
        "tail -f /var/log/vidconvert-setup.log 2>/dev/null || "
        "echo 'Setup log not found yet — provisioning may still be starting'",
    ])


def cmd_ssh(args):
    _, host, port = _load_saved_instance(getattr(args, "instance_id", None))
    os.execvp("ssh", ["ssh", *SSH_OPTS, "-p", str(port), f"root@{host}"])


def cmd_update(args):
    """Re-upload webui/ and restart the VidConvert service (hot update via SSH)."""
    iid, host, port = _load_saved_instance(getattr(args, "instance_id", None))
    print(f"Uploading updated webui/ to instance {iid} …")
    subprocess.run([
        "scp", "-r", *SSH_OPTS, "-P", str(port),
        str(HERE / "webui"), f"root@{host}:/app/",
    ], check=True)
    subprocess.run([
        "ssh", *SSH_OPTS, "-p", str(port), f"root@{host}",
        "supervisorctl restart vidconvert",
    ], check=True)
    print("VidConvert restarted with updated code.")

# ── CLI ───────────────────────────────────────────────────────────────────────

def main():
    p = argparse.ArgumentParser(description="VidConvert Vast.ai deployment")
    sub = p.add_subparsers(dest="command", required=True)

    pl = sub.add_parser("launch", help="Find offer + create instance (PROVISIONING_SCRIPT handles setup)")
    pl.add_argument("--tier", choices=list(GPU_TIERS), default="standard")
    pl.add_argument("--gpu",        help="Override GPU model (e.g. A40)")
    pl.add_argument("--max-price",  type=float)
    pl.add_argument("--disk",       type=int,   default=80,  help="Disk GB (default 80)")
    pl.add_argument("--workers",    type=int,   default=2,   help="Parallel conversion workers")
    pl.add_argument("--root-pass",          default="vidconvert")
    pl.add_argument("--sunshine-user",      default="admin")
    pl.add_argument("--sunshine-pass",      default="sunshine")
    pl.add_argument("--exclude-countries",  default="CN",
                    help="Comma-separated country codes to skip (default: CN)")

    sub.add_parser("status", help="List running instances")

    pd = sub.add_parser("destroy", help="Destroy instance (stops billing)")
    pd.add_argument("instance_id", type=int)

    pl2 = sub.add_parser("logs", help="Tail provisioning log via SSH")
    pl2.add_argument("instance_id", type=int, nargs="?")

    ps = sub.add_parser("ssh", help="Open SSH shell")
    ps.add_argument("instance_id", type=int, nargs="?")

    pu = sub.add_parser("update", help="Push updated webui/ and restart service via SSH")
    pu.add_argument("instance_id", type=int, nargs="?")

    args = p.parse_args()
    {
        "launch":  cmd_launch,
        "status":  cmd_status,
        "destroy": cmd_destroy,
        "logs":    cmd_logs,
        "ssh":     cmd_ssh,
        "update":  cmd_update,
    }[args.command](args)


if __name__ == "__main__":
    main()
