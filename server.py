#!/usr/bin/env python3
"""本机 ATVENO 挖矿监控。只监听 127.0.0.1。"""

import concurrent.futures
from datetime import datetime, timezone
import json
import os
import queue
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from urllib.parse import parse_qs, urlparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG = json.loads((ROOT / "config.json").read_text())
ENGINES_DIR = ROOT / "engines"

# deploy.py 在没有 Homebrew 的 Mac 上把 Lima 装在这里，不在 PATH 里。
LOCAL_LIMA_BIN = Path.home() / ".local" / "share" / "atveno" / "lima" / "bin"
if LOCAL_LIMA_BIN.is_dir() and not shutil.which("limactl"):
    os.environ["PATH"] = os.environ.get("PATH", "") + os.pathsep + str(LOCAL_LIMA_BIN)


def default_backend():
    raw = str(CONFIG.get("backend") or "").strip().lower()
    if raw in {"lima", "wsl", "native"}:
        return raw
    if sys.platform == "darwin":
        return "lima"
    if sys.platform == "win32":
        return "wsl"
    return "native"


def load_engines():
    base_backend = default_backend()
    base_bin = str(CONFIG.get("miner_bin") or "/opt/atveno/atveno-miner")
    default_name = "Default (CPU)" if sys.platform == "darwin" else "Default (Auto GPU / CPU)"
    default_name_zh = "默认方案 (CPU)" if sys.platform == "darwin" else "默认方案 (自动 GPU / CPU)"
    items = [{
        "id": "default",
        "name": default_name,
        "name_zh": default_name_zh,
        "backend": base_backend,
        "miner_bin": base_bin,
        "supports_intensity": False,
        "intensity_min": 10,
        "intensity_max": 100,
    }]
    seen = {"default"}
    if ENGINES_DIR.is_dir():
        for path in sorted(ENGINES_DIR.glob("*.json")):
            try:
                spec = json.loads(path.read_text())
            except Exception:
                continue
            if not isinstance(spec, dict):
                continue
            eid = str(spec.get("id") or path.stem).strip()
            ebin = str(spec.get("miner_bin") or "").strip()
            ebackend = str(spec.get("backend") or "native").strip().lower()
            if not eid or eid in seen or not ebin or ebackend not in {"lima", "wsl", "native"}:
                continue
            resolved_bin = str(Path(ebin).expanduser()) if ebackend == "native" else ebin
            if ebackend == "native" and not Path(resolved_bin).is_file():
                continue
            seen.add(eid)
            items.append({
                "id": eid,
                "name": str(spec.get("name") or eid),
                "name_zh": str(spec.get("name_zh") or spec.get("name") or eid),
                "backend": ebackend,
                "miner_bin": resolved_bin,
                "supports_intensity": bool(spec.get("supports_intensity", False)),
                "intensity_min": int(spec.get("intensity_min", 10)),
                "intensity_max": int(spec.get("intensity_max", 100)),
            })
    return items


def active_engine(engine_id=None):
    engines = load_engines()
    wanted = str(engine_id if engine_id is not None else CONFIG.get("engine") or "default").strip()
    for item in engines:
        if item["id"] == wanted:
            return item
    return engines[0]


def public_engines():
    return [
        {
            "id": e["id"],
            "name": e["name"],
            "name_zh": e["name_zh"],
            "backend": e["backend"],
            "supports_intensity": e["supports_intensity"],
            "intensity_min": e["intensity_min"],
            "intensity_max": e["intensity_max"],
        }
        for e in load_engines()
    ]


LIMA_HOME = CONFIG.get("lima_home") or ""
INSTANCE = CONFIG.get("instance") or "atveno"
WSL_DISTRO = CONFIG.get("wsl_distro") or "Ubuntu"
LISTEN_HOST, LISTEN_PORT = CONFIG["listen"].split(":")
LISTEN_PORT = int(LISTEN_PORT)
DASH_VERSION = "0.4.1"
DASH_REPO = "https://github.com/gdkiddd/atveno-miner-dashboard"
POOL_URL_RE = re.compile(r"^stratum\+(?:tcp|ssl)://[A-Za-z0-9._:-]+(?::\d+)?(?:/[^\s]*)?$")
WALLET_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
WORKER_RE = re.compile(r"^[A-Za-z0-9._-]{1,48}$")
SOLO_PREFIX_RE = re.compile(r"^[A-Za-z0-9._:@/-]{0,32}$")
GPU_DEVICES_RE = re.compile(r"^\d+(?:,\d+)*$")


def configured_device_mode():
    raw = str(CONFIG.get("device_mode") or "auto").strip().lower()
    return raw if raw in ("auto", "gpu", "cpu") else "auto"


def configured_gpu_devices():
    raw = str(CONFIG.get("gpu_devices") or "").strip()
    return raw if (raw and GPU_DEVICES_RE.fullmatch(raw)) else ""


def mining_mode():
    raw = str(CONFIG.get("mining_mode") or "pool").strip().lower()
    return "solo" if raw == "solo" else "pool"


def active_stratum_url():
    if mining_mode() == "solo":
        solo_url = str(CONFIG.get("solo_url") or "").strip()
        if solo_url:
            return solo_url
    return str(CONFIG.get("pool_url") or "").strip()


def build_worker_login(worker_name):
    wallet = str(CONFIG.get("wallet") or "").strip()
    base = f"{wallet}.{worker_name}" if wallet else str(CONFIG.get("login") or "")
    if mining_mode() == "solo":
        prefix = str(CONFIG.get("solo_login_prefix") or "").strip()
        if prefix and not base.startswith(prefix):
            return prefix + base
    return base

GUEST_PY = r"""
import json, os, urllib.request
home = os.path.expanduser("~")
log_path = os.path.join(home, "atveno", "miner.log")
tail = ""
if os.path.isfile(log_path):
    with open(log_path, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - 16000))
        tail = f.read().decode("utf-8", "replace")
parts = open("/proc/stat").readline().split()
vals = [int(x) for x in parts[1:]]
idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
total = sum(vals)
pct = None
state = "/tmp/atveno-dash-cpu"
try:
    prev_t, prev_i = [int(x) for x in open(state).read().split()]
    dt, di = total - prev_t, idle - prev_i
    if dt > 0:
        pct = round((1 - di / dt) * 100, 1)
except Exception:
    pass
open(state, "w").write(f"{total} {idle}\n")
mem = {}
for line in open("/proc/meminfo"):
    key, rest = line.split(":", 1)
    mem[key] = int(rest.strip().split()[0])
total_kb = mem.get("MemTotal", 0)
avail_kb = mem.get("MemAvailable", mem.get("MemFree", 0))
used_kb = max(0, total_kb - avail_kb)
status = None
metrics = None
try:
    with urllib.request.urlopen("http://127.0.0.1:4060/status", timeout=0.4) as resp:
        status = json.loads(resp.read().decode())
except Exception:
    status = None
try:
    with urllib.request.urlopen("http://127.0.0.1:4060/metrics", timeout=0.4) as resp:
        metrics = resp.read().decode("utf-8", "replace")
except Exception:
    metrics = None
running = os.system("pgrep -x atveno-miner >/dev/null 2>&1") == 0
print("DASHJSON " + json.dumps({
    "running": running,
    "cpu_percent": pct,
    "mem_total_kb": total_kb,
    "mem_used_kb": used_kb,
    "log": tail,
    "status": status,
    "metrics": metrics,
}))
"""

LOCK = threading.Lock()
CLIENTS = []
STATE = {
    "updated_at": None,
    "miner_running": False,
    "vm_running": False,
    "error": None,
    "hashrate_hps": None,
    "hashrate_source": None,
    "accepted": None,
    "rejected": None,
    "invalid": None,
    "uptime": None,
    "mining_mode": "solo" if str(CONFIG.get("mining_mode") or "").strip().lower() == "solo" else "pool",
    "pool_url": CONFIG["pool_url"],
    "solo_url": str(CONFIG.get("solo_url") or ""),
    "solo_login_prefix": str(CONFIG.get("solo_login_prefix") or ""),
    "active_url": str(CONFIG.get("solo_url") or CONFIG["pool_url"]) if str(CONFIG.get("mining_mode") or "").strip().lower() == "solo" else CONFIG["pool_url"],
    "wallet": CONFIG["wallet"],
    "worker": CONFIG["worker"],
    "solo": None,
    "miner_version": None,
    "dashboard_version": DASH_VERSION,
    "dashboard_repo": DASH_REPO,
    "threads": CONFIG["threads"],
    "intensity": int(CONFIG.get("intensity", 100)),
    "device_mode": configured_device_mode(),
    "effective_device_mode": "cpu",
    "gpu_devices": configured_gpu_devices(),
    "nvidia_gpu": False,
    "cpu_cores": os.cpu_count() or 10,
    "pool": None,
    "pool_error": None,
    "pool_source": "pool",
    "host": {},
    "guest": {},
    "log_lines": [],
    "history": [],
    "hashrate_24h": {"max_hps": None, "avg_hps": None, "samples": 0},
    "workers": [],
    "multi_worker": False,
    "action": None,
    "cloud_report": {"ok": None, "at": None, "error": None},
}
HISTORY = []
HASHRATE_24H_PATH = ROOT / "hashrate-24h.json"
HASHRATE_24H = None
HASHRATE_24H_SAVED_AT = 0.0
POOL_CACHE = {"at": 0, "data": None, "error": None, "ok": False}
SOLO_BAL_CACHE = {"at": 0, "wallet": None, "wei": None, "error": None}
NETWORK_CACHE = {"at": 0, "data": None, "error": None, "ok": False}
SITE_CACHE = {"at": 0, "data": None}
BLOCK_CACHE = {"at": 0, "data": None, "raw": None, "error": None, "ok": False}
CHAIN_FALLBACK_CACHE = {"at": 0.0, "wallet": None, "data": None, "error": None}
LEDGER_PATH = ROOT / "miner-rewards.json"
LEDGER = None
LEDGER_WAIT = False
MINER_VERSION = None
EXPLORER = "https://scan.atveno.ai"
ATVENO_RPC_URL = str(CONFIG.get("rpc_url") or "https://rpc-testnet.atveno.ai").strip()
MINERS_INDEX_PATH = ROOT / "miners-index.json"
MINERS_LOCK = threading.Lock()
MINERS_INDEX = None
MINERS_SYNC_STARTED = False
MINERS_SYNCING = False
MINERS_ERROR = None
MINERS_LAST_ACCESS = 0.0
MINERS_SAVED_AT = 0.0
MINERS_WAKE = threading.Event()
DIFFICULTY_CALLDATA = "0x4460005260206000f3"
KNOWN_MINER_LABELS = {
    "0x255f0a372e43d5a73b893f99311762c91e354b58": {"label": "K7Pool", "type": "pool"},
    "0x9b33713d2e0cef44f403e8ba1876b015233291ab": {"label": "K7Pool", "type": "pool"},
}
GPU_CACHE = {"at": 0, "device": None, "renderer": None, "name": "GPU"}
NVIDIA_CACHE = {"at": 0.0, "key": None, "available": False}


def has_nvidia_gpu(eng=None):
    eng = eng or active_engine()
    backend = eng["backend"]
    if sys.platform == "darwin" or backend == "lima":
        return False
    cache_key = (backend, WSL_DISTRO if backend == "wsl" else "local")
    now = time.time()
    if NVIDIA_CACHE["key"] == cache_key and (now - NVIDIA_CACHE["at"] < 30):
        return bool(NVIDIA_CACHE["available"])
    available = False
    try:
        if backend == "wsl":
            res = shell_script("nvidia-smi -L 2>/dev/null | grep -q 'GPU ' && echo YES || echo NO", timeout=5, eng=eng)
            if res.returncode == 0 and "YES" in (res.stdout or ""):
                available = True
            elif res.returncode != 0:
                host_res = subprocess.run(["nvidia-smi", "-L"], capture_output=True, text=True, timeout=3)
                available = host_res.returncode == 0 and "GPU " in (host_res.stdout or "")
        else:
            res = subprocess.run(["nvidia-smi", "-L"], capture_output=True, text=True, timeout=3)
            available = res.returncode == 0 and "GPU " in (res.stdout or "")
    except (subprocess.TimeoutExpired, OSError):
        available = False
    NVIDIA_CACHE.update({"at": now, "key": cache_key, "available": available})
    return available


def resolve_device_mode(eng=None, mode=None):
    eng = eng or active_engine()
    raw = str(mode if mode is not None else configured_device_mode()).strip().lower()
    if raw == "gpu":
        return "gpu"
    if raw == "cpu":
        return "cpu"
    if eng["id"] == "default" and eng["backend"] in ("native", "wsl") and sys.platform != "darwin":
        if has_nvidia_gpu(eng):
            return "gpu"
    return "cpu"


def lima(args, timeout=25):
    env = os.environ.copy()
    env["LIMA_HOME"] = LIMA_HOME
    return subprocess.run(
        ["limactl", *args],
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
    )


def shell_script(script, timeout=20, eng=None):
    backend = (eng or active_engine())["backend"]
    if backend == "lima":
        return lima(["shell", INSTANCE, "--", "bash", "-lc", script], timeout=timeout)
    if backend == "wsl":
        return subprocess.run(
            ["wsl.exe", "-d", WSL_DISTRO, "--", "bash", "-lc", script],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    raise RuntimeError("native")


def vm_status(eng=None):
    backend = (eng or active_engine())["backend"]
    if backend == "native":
        return "Running"
    if backend == "wsl":
        try:
            result = shell_script("echo OK", timeout=12, eng=eng)
        except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
            return f"error:{exc}"
        if result.returncode == 0 and "OK" in (result.stdout or ""):
            return "Running"
        return "Stopped"
    try:
        result = lima(["list", INSTANCE, "--format", "{{.Status}}"], timeout=8)
    except (subprocess.TimeoutExpired, FileNotFoundError) as exc:
        return f"error:{exc}"
    if result.returncode != 0:
        return "missing"
    return (result.stdout or "").strip() or "missing"


def wei_atv(value, places=4):
    try:
        amount = int(value)
    except (TypeError, ValueError):
        return None
    places = max(1, min(18, int(places)))
    sign = "-" if amount < 0 else ""
    amount = abs(amount)
    whole, frac = divmod(amount, 10**18)
    digits = f"{frac:018d}"[:places].rstrip("0")
    if frac and not digits:
        if places == 4 and whole:
            text = f"{whole}.0000+"
        elif whole == 0:
            text = f"<0.{'0' * (places - 1)}1"
        else:
            text = f"{whole}.{f'{frac:018d}'[:places]}"
    elif digits:
        text = f"{whole}.{digits}"
    else:
        text = str(whole)
    return sign + text


def parse_log(text):
    hashrate = None
    accepted = rejected = invalid = None
    uptime = None
    unit_scale = {"": 1, "k": 1e3, "m": 1e6, "g": 1e9, "t": 1e12}
    for line in text.splitlines():
        up = re.search(r"uptime\s+([0-9:]+)", line)
        if up:
            uptime = up.group(1)
        row = re.search(
            r"(?:cpu|gpu)\s+([0-9.]+)\s+([kMGT]?)H/s\s+.*?(\d+)\s*/\s*(\d+)\s*/\s*(\d+)",
            line,
            re.IGNORECASE,
        )
        if row:
            scale = unit_scale[row.group(2).lower()]
            hashrate = float(row.group(1)) * scale
            accepted = int(row.group(3))
            rejected = int(row.group(4))
            invalid = int(row.group(5))
    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    return hashrate, accepted, rejected, invalid, uptime, lines[-12:]


def parse_metrics(text):
    if not text:
        return None, None, None, None
    found = {}
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        match = re.match(r"([a-zA-Z0-9_:]+)(?:\{[^}]*\})?\s+([0-9.eE+-]+)", line)
        if match:
            found.setdefault(match.group(1), float(match.group(2)))
    hps = found.get("atveno_miner_hashrate_hps")
    accepted = found.get("atveno_miner_shares_accepted") or found.get("atveno_miner_pool_shares_accepted")
    rejected = found.get("atveno_miner_shares_rejected") or found.get("atveno_miner_pool_shares_rejected")
    return hps, accepted, rejected, found


def host_stats():
    import psutil

    mem = psutil.virtual_memory()
    return {
        "cpu_percent": round(psutil.cpu_percent(interval=0.4), 1),
        "mem_percent": round(mem.percent, 1),
        "mem_used_gb": round(mem.used / 1024**3, 2),
        "mem_total_gb": round(mem.total / 1024**3, 1),
    }


def gpu_stats():
    now = time.time()
    if now - GPU_CACHE["at"] < 2:
        return {
            "name": GPU_CACHE["name"],
            "device_percent": GPU_CACHE["device"],
            "renderer_percent": GPU_CACHE["renderer"],
        }
    name, device, renderer = "GPU", None, None
    try:
        if sys.platform == "darwin":
            result = subprocess.run(
                ["ioreg", "-r", "-c", "IOAccelerator", "-l"],
                capture_output=True,
                text=True,
                timeout=2,
            )
            text = result.stdout or ""
            found = re.search(r'"Device Utilization %"=(\d+)', text)
            drawn = re.search(r'"Renderer Utilization %"=(\d+)', text)
            label = re.search(r'"model"\s*=\s*"([^"]+)"', text)
            device = int(found.group(1)) if found else None
            renderer = int(drawn.group(1)) if drawn else None
            if label:
                name = label.group(1)
            elif device is not None:
                name = "Apple GPU"
        else:
            result = subprocess.run(
                ["nvidia-smi", "--query-gpu=name,utilization.gpu", "--format=csv,noheader,nounits"],
                capture_output=True,
                text=True,
                timeout=3,
            )
            line = next((item.strip() for item in (result.stdout or "").splitlines() if item.strip()), "")
            if "," in line:
                label, util = line.split(",", 1)
                name = label.strip() or "NVIDIA"
                device = int(float(util.strip()))
    except (subprocess.TimeoutExpired, OSError, ValueError):
        pass
    GPU_CACHE.update({"at": now, "device": device, "renderer": renderer, "name": name})
    return {"name": name, "device_percent": device, "renderer_percent": renderer}


def pool_origin():
    raw = CONFIG.get("blocks_api") or "https://k7pool.com/api/v1/blocks"
    parts = urlparse(raw)
    if parts.scheme and parts.netloc:
        return f"{parts.scheme}://{parts.netloc}"
    return "https://k7pool.com"


def http_json(url):
    request = urllib.request.Request(
        url,
        headers={"User-Agent": "atveno-miner-dashboard", "Accept": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=8) as resp:
        return json.loads(resp.read().decode())


def _pool_retry_ttl(cache, normal_ttl):
    err = str(cache.get("error") or "")
    if "403" in err:
        return 60
    return normal_ttl


def fetch_network():
    now = time.time()
    ttl = _pool_retry_ttl(NETWORK_CACHE, 15)
    if now - NETWORK_CACHE["at"] < ttl and (NETWORK_CACHE["data"] or NETWORK_CACHE["error"]):
        return NETWORK_CACHE["data"], NETWORK_CACHE["error"]
    origin = pool_origin()
    try:
        overview = http_json(origin + "/api/v1/pool/overview")
        try:
            series = http_json(origin + "/api/v1/pool/hashrate-series?range=24h")
        except Exception:
            series = {}
        if now - SITE_CACHE["at"] > 300 or not SITE_CACHE["data"]:
            try:
                SITE_CACHE["data"] = http_json(origin + "/api/v1/site/config")
                SITE_CACHE["at"] = now
            except Exception:
                pass
        values = []
        for point in series.get("points") or []:
            try:
                values.append(int(point.get("hashrate")))
            except (TypeError, ValueError):
                continue
        average = int(sum(values) / len(values)) if values else None
        site = SITE_CACHE.get("data") or {}
        fee_bps = site.get("pool_fee_bps")
        fee_percent = None
        if isinstance(fee_bps, (int, float)):
            fee_percent = int(fee_bps / 100) if fee_bps % 100 == 0 else round(fee_bps / 100, 2)
        last = overview.get("last_block") if isinstance(overview.get("last_block"), dict) else {}
        view = {
            "source": "pool",
            "online_miners": overview.get("online_miner_count"),
            "online_workers": overview.get("online_worker_count"),
            "hashrate_hps": _num(overview.get("pool_hashrate")),
            "average_hashrate_24h_hps": average,
            "status": overview.get("ingress_status"),
            "height": overview.get("current_block_height"),
            "last_block_age_seconds": last.get("age_seconds"),
            "active_nodes": overview.get("active_node_count"),
            "total_nodes": overview.get("total_node_count"),
            "fee_percent": fee_percent,
            "scheme": site.get("payout_scheme"),
            "updated_at": overview.get("updated_at"),
        }
        NETWORK_CACHE.update({"at": now, "data": view, "error": None, "ok": True})
    except Exception as exc:
        NETWORK_CACHE.update({"at": now, "data": NETWORK_CACHE["data"], "error": str(exc), "ok": False})
    return NETWORK_CACHE["data"], NETWORK_CACHE["error"]


def fetch_pool():
    now = time.time()
    ttl = _pool_retry_ttl(POOL_CACHE, 12)
    if now - POOL_CACHE["at"] < ttl and (POOL_CACHE["data"] or POOL_CACHE["error"]):
        return POOL_CACHE["data"], POOL_CACHE["error"]
    try:
        request = urllib.request.Request(
            CONFIG["pool_api"],
            headers={"User-Agent": "atveno-miner-dashboard"},
        )
        with urllib.request.urlopen(request, timeout=8) as resp:
            data = json.loads(resp.read().decode())
        POOL_CACHE.update({"at": now, "data": data, "error": None, "ok": True})
    except Exception as exc:
        POOL_CACHE.update({"at": now, "data": POOL_CACHE["data"], "error": str(exc), "ok": False})
    return POOL_CACHE["data"], POOL_CACHE["error"]


def fetch_blocks():
    now = time.time()
    ttl = _pool_retry_ttl(BLOCK_CACHE, 8)
    if now - BLOCK_CACHE["at"] < ttl and (BLOCK_CACHE["data"] is not None or BLOCK_CACHE["error"]):
        return BLOCK_CACHE["data"], BLOCK_CACHE["error"]
    url = CONFIG.get("blocks_api") or "https://k7pool.com/api/v1/blocks"
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "atveno-miner-dashboard"})
        with urllib.request.urlopen(request, timeout=8) as resp:
            data = json.loads(resp.read().decode())
        items = data.get("items") if isinstance(data, dict) else None
        raw = list(items or [])
        view = []
        for item in raw[:30]:
            height = item.get("block_number")
            view.append(
                {
                    "height": height,
                    "hash": item.get("block_hash"),
                    "found_at": item.get("found_at"),
                    "status": item.get("status"),
                    "reward_atv": wei_atv(item.get("miner_reward_wei")),
                    "confirmations": item.get("confirmation_count"),
                    "url": f"{EXPLORER}/block/{height}" if height is not None else EXPLORER,
                }
            )
        BLOCK_CACHE.update({"at": now, "data": view, "raw": raw, "error": None, "ok": True})
    except Exception as exc:
        BLOCK_CACHE.update({"at": now, "data": BLOCK_CACHE["data"], "error": str(exc), "ok": False})
    return BLOCK_CACHE["data"], BLOCK_CACHE["error"]


def _parse_iso_ts(text):
    if not text:
        return None
    raw = str(text).strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def explorer_json(path, timeout=10):
    url = path if path.startswith("http") else (EXPLORER.rstrip("/") + path)
    curl_bin = shutil.which("curl")
    last_err = None
    for attempt in range(2):
        try:
            if curl_bin:
                proc = subprocess.run(
                    [
                        curl_bin, "-sS", "--max-time", str(timeout),
                        "-H", "Accept: application/json",
                        "-H", "User-Agent: atveno-miner-dashboard/0.4",
                        url,
                    ],
                    capture_output=True,
                    timeout=timeout + 3,
                )
                if proc.returncode != 0:
                    raise RuntimeError((proc.stderr or b"curl_failed").decode("utf-8", "replace").strip())
                return json.loads(proc.stdout.decode("utf-8"))
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "atveno-miner-dashboard/0.4", "Accept": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            last_err = exc
            if attempt == 0:
                time.sleep(0.3)
    raise RuntimeError(f"Explorer API error: {last_err}")


def _k7pool_miner_addresses():
    return [
        addr for addr, meta in KNOWN_MINER_LABELS.items()
        if isinstance(meta, dict) and meta.get("label") == "K7Pool"
    ]


def _is_k7pool_configured():
    joined = " ".join(
        str(CONFIG.get(k) or "").lower() for k in ("pool_url", "pool_api", "blocks_api")
    )
    return "k7pool" in joined


def _block_reward_wei(item):
    rewards = item.get("rewards")
    if isinstance(rewards, list) and rewards:
        val_sum = 0
        any_found = False
        for rw in rewards:
            if not isinstance(rw, dict):
                continue
            if rw.get("type") == "validator" and rw.get("reward") is not None:
                try:
                    return int(rw["reward"])
                except (TypeError, ValueError):
                    pass
            if rw.get("reward") is not None:
                try:
                    val_sum += int(rw["reward"])
                    any_found = True
                except (TypeError, ValueError):
                    pass
        if any_found:
            return val_sum
    return None


def fetch_pool_chain_fallback():
    """矿池 HTTP API 不可用时，回退至链上公开接口（RPC + 区块浏览器）。"""
    wallet = str(CONFIG.get("wallet") or "").strip().lower()
    now = time.time()
    if (
        CHAIN_FALLBACK_CACHE["wallet"] == wallet
        and now - CHAIN_FALLBACK_CACHE["at"] < 20.0
        and (CHAIN_FALLBACK_CACHE["data"] is not None or CHAIN_FALLBACK_CACHE["error"])
    ):
        return CHAIN_FALLBACK_CACHE["data"], CHAIN_FALLBACK_CACHE["error"]

    is_k7 = _is_k7pool_configured()
    k7_addrs = _k7pool_miner_addresses() if is_k7 else []

    def safe_call(fn, *args):
        try:
            return fn(*args), None
        except Exception as exc:
            return None, str(exc)

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as ex:
        f_head = ex.submit(safe_call, fetch_chain_head_and_difficulty)
        f_bal = ex.submit(safe_call, fetch_wallet_balance, wallet) if WALLET_RE.fullmatch(wallet) else None
        f_stats = ex.submit(safe_call, explorer_json, "/api/v2/stats", 10)
        f_txs = (
            ex.submit(safe_call, explorer_json, f"/api/v2/addresses/{wallet}/transactions?filter=to", 12)
            if WALLET_RE.fullmatch(wallet)
            else None
        )
        f_blks = [
            ex.submit(safe_call, explorer_json, f"/api/v2/addresses/{addr}/blocks-validated", 12)
            for addr in k7_addrs
        ]

        head_res, head_err = f_head.result()
        bal_res, _bal_err = f_bal.result() if f_bal else ((None, None), None)
        stats_res, _stats_err = f_stats.result()
        txs_res, txs_err = f_txs.result() if f_txs else (None, None)
        blk_results = [f.result() for f in f_blks]

    chain_head, difficulty = head_res if isinstance(head_res, tuple) else (0, 0)
    bal_wei = bal_res[0] if isinstance(bal_res, tuple) else None

    if bal_wei is None and WALLET_RE.fullmatch(wallet):
        addr_info, _ = safe_call(explorer_json, f"/api/v2/addresses/{wallet}", 8)
        if isinstance(addr_info, dict) and addr_info.get("coin_balance") is not None:
            try:
                bal_wei = int(addr_info["coin_balance"])
            except (TypeError, ValueError):
                bal_wei = None

    # 解析链上转入交易（已实际打款到钱包的收益）
    rewards = []
    total_received_wei = 0
    received_24h_wei = 0
    payout_count = 0
    has_more_txs = False
    if isinstance(txs_res, dict):
        has_more_txs = bool(txs_res.get("next_page_params"))
        cutoff_24h = now - 86400.0
        for tx in txs_res.get("items") or []:
            if not isinstance(tx, dict):
                continue
            if str(tx.get("status") or "").lower() != "ok":
                continue
            try:
                val_wei = int(tx.get("value") or 0)
            except (TypeError, ValueError):
                continue
            if val_wei <= 0:
                continue
            total_received_wei += val_wei
            payout_count += 1
            ts_str = tx.get("timestamp")
            ts_val = _parse_iso_ts(ts_str)
            if ts_val is not None and ts_val >= cutoff_24h:
                received_24h_wei += val_wei
            bn = tx.get("block_number")
            rewards.append({
                "heights": [int(bn)] if isinstance(bn, int) else [],
                "tx_hash": tx.get("hash"),
                "found_at": ts_str,
                "credited_at": ts_str,
                "amount_atv": wei_atv(val_wei, places=8),
                "source": "chain",
            })

    # 合并 K7Pool 链上出块
    seen_blocks = {}
    for res, _err in blk_results:
        if not isinstance(res, dict):
            continue
        for item in res.get("items") or []:
            if not isinstance(item, dict):
                continue
            height = item.get("height")
            if not isinstance(height, int):
                continue
            if height not in seen_blocks:
                seen_blocks[height] = item

    sorted_heights = sorted(seen_blocks.keys(), reverse=True)
    if sorted_heights and sorted_heights[0] > chain_head:
        chain_head = sorted_heights[0]

    blocks_view = []
    for height in sorted_heights[:30]:
        item = seen_blocks[height]
        rw_wei = _block_reward_wei(item)
        confirms = max(0, chain_head - height) if chain_head >= height else None
        blocks_view.append({
            "height": height,
            "hash": item.get("hash"),
            "found_at": item.get("timestamp"),
            "status": "Confirmed",
            "reward_atv": wei_atv(rw_wei) if rw_wei is not None else None,
            "confirmations": confirms,
            "url": f"{EXPLORER}/block/{height}",
        })

    # 计算全网与矿池估算算力
    avg_bt_ms = (stats_res or {}).get("average_block_time") if isinstance(stats_res, dict) else None
    try:
        avg_bt = float(avg_bt_ms) / 1000.0 if avg_bt_ms else 11.5
    except (TypeError, ValueError):
        avg_bt = 11.5
    avg_bt = max(1.0, min(120.0, avg_bt))
    net_hps = round(difficulty / avg_bt) if difficulty > 0 else None

    pool_hps = None
    pool_avg_hps = None
    pool_share_pct = None
    last_block_age = None
    if sorted_heights:
        latest_item = seen_blocks[sorted_heights[0]]
        latest_ts = _parse_iso_ts(latest_item.get("timestamp"))
        if latest_ts is not None:
            last_block_age = max(0, int(now - latest_ts))
        oldest_h = sorted_heights[-1]
        if net_hps and chain_head > 0:
            short_win = 60
            short_floor = chain_head - short_win + 1
            denom_short = short_win if oldest_h <= short_floor else max(1, chain_head - oldest_h + 1)
            short_cnt = sum(1 for h in sorted_heights if h >= short_floor)
            short_share = min(1.0, short_cnt / float(denom_short))
            pool_hps = round(net_hps * short_share)
            pool_share_pct = round(short_share * 100.0, 1)

            long_span = chain_head - oldest_h + 1
            if long_span >= 20:
                long_share = min(1.0, len(sorted_heights) / float(long_span))
                pool_avg_hps = round(net_hps * long_share)

    has_any = (bal_wei is not None) or bool(rewards) or bool(blocks_view) or (chain_head > 0)
    if not has_any:
        err_msg = head_err or txs_err or "chain_fallback_unavailable"
        CHAIN_FALLBACK_CACHE.update({"at": now, "wallet": wallet, "data": CHAIN_FALLBACK_CACHE["data"], "error": err_msg})
        return CHAIN_FALLBACK_CACHE["data"], CHAIN_FALLBACK_CACHE["error"]

    total_atv_str = wei_atv(total_received_wei) if payout_count > 0 else ("0" if isinstance(txs_res, dict) else None)
    if total_atv_str and has_more_txs:
        total_atv_str = total_atv_str + "+"
    payout_24h_str = wei_atv(received_24h_wei) if isinstance(txs_res, dict) else None

    pool_view = {
        "source": "chain",
        "wallet_balance_atv": wei_atv(bal_wei) if bal_wei is not None else None,
        "spendable_atv": wei_atv(bal_wei) if bal_wei is not None else None,
        "reserved_atv": None,
        "total_atv": total_atv_str,
        "payout_24h_atv": payout_24h_str,
        "payout_count": payout_count if isinstance(txs_res, dict) else None,
        "payout_has_more": has_more_txs,
        "current_hashrate_hps": None,
        "average_hashrate_24h_hps": None,
        "valid_share_count_24h": None,
        "invalid_share_count_24h": None,
        "stale_share_count_24h": None,
        "online_workers": None,
        "payment_blocked": False,
        "frozen": False,
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
    }

    network_view = {
        "source": "chain",
        "online_miners": None,
        "online_workers": None,
        "network_hashrate_hps": net_hps,
        "pool_share_pct": pool_share_pct,
        "hashrate_hps": pool_hps,
        "average_hashrate_24h_hps": pool_avg_hps,
        "status": "ChainFallback",
        "height": chain_head or None,
        "last_block_age_seconds": last_block_age,
        "active_nodes": None,
        "total_nodes": None,
        "fee_percent": None,
        "scheme": None,
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
    }

    result = {
        "pool": pool_view,
        "network": network_view,
        "blocks": blocks_view,
        "rewards": rewards,
    }
    CHAIN_FALLBACK_CACHE.update({"at": now, "wallet": wallet, "data": result, "error": None})
    return result, None


def load_ledger():
    global LEDGER
    if LEDGER is not None:
        return LEDGER
    try:
        LEDGER = json.loads(LEDGER_PATH.read_text())
    except (OSError, json.JSONDecodeError):
        LEDGER = {"total_wei": None, "seen": [], "rows": []}
    if not isinstance(LEDGER, dict):
        LEDGER = {"total_wei": None, "seen": [], "rows": []}
    LEDGER.setdefault("seen", [])
    LEDGER.setdefault("rows", [])
    return LEDGER


def save_ledger():
    tmp = LEDGER_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(LEDGER, ensure_ascii=False))
    tmp.replace(LEDGER_PATH)


def sync_reward_ledger(pool, raw_items):
    """把累计入账的增量记成这台矿机自己的入账。矿池不公开单块分成。"""
    global LEDGER_WAIT
    ledger = load_ledger()
    if not isinstance(pool, dict) or raw_items is None:
        return list(ledger["rows"])
    try:
        total = int(pool.get("total_wei") or 0)
    except (TypeError, ValueError):
        return list(ledger["rows"])
    credited = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        # 池的块列表没有 accounting_state 字段，只用 status 判定结算阶段。
        state = item.get("status")
        if state not in ("Confirmed", "Credited"):
            continue
        height = item.get("block_number")
        if isinstance(height, int):
            credited.append(item)
    seen = {height for height in ledger["seen"] if isinstance(height, int)}
    fresh = [item for item in credited if item["block_number"] not in seen]
    fresh.sort(key=lambda item: item["block_number"])
    baseline = ledger.get("total_wei")
    changed = False
    if baseline is None:
        ledger["total_wei"] = str(total)
        ledger["seen"] = sorted(seen | {item["block_number"] for item in credited})
        changed = True
    else:
        try:
            previous = int(baseline)
        except (TypeError, ValueError):
            previous = total
        delta = total - previous
        if delta > 0 and fresh:
            heights = [item["block_number"] for item in fresh]
            ledger["rows"].insert(0, {
                "heights": heights,
                "found_at": fresh[0].get("found_at"),
                "credited_at": fresh[-1].get("credited_at") or fresh[-1].get("found_at"),
                "amount_atv": wei_atv(delta, places=8),
            })
            del ledger["rows"][100:]
            seen.update(heights)
            ledger["seen"] = sorted(seen)
            ledger["total_wei"] = str(total)
            LEDGER_WAIT = False
            changed = True
        elif delta > 0 and not LEDGER_WAIT:
            LEDGER_WAIT = True
            BLOCK_CACHE["at"] = 0
        elif delta > 0:
            ledger["rows"].insert(0, {
                "heights": [],
                "found_at": None,
                "credited_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "amount_atv": wei_atv(delta, places=8),
            })
            del ledger["rows"][100:]
            ledger["total_wei"] = str(total)
            LEDGER_WAIT = False
            changed = True
        elif delta < 0:
            ledger["total_wei"] = str(total)
            changed = True
    if changed:
        if len(ledger["seen"]) > 500:
            ledger["seen"] = ledger["seen"][-500:]
        save_ledger()
    return list(ledger["rows"])


def guest_snapshot():
    import base64

    payload = base64.b64encode(GUEST_PY.encode()).decode()
    command = f"python3 -c 'import base64; exec(base64.b64decode(\"{payload}\"))'"
    result = shell_script(command, timeout=12)
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout or "虚拟机查询失败").strip())
    line = next((item[9:] for item in reversed((result.stdout or "").splitlines()) if item.startswith("DASHJSON ")), None)
    if not line:
        raise RuntimeError((result.stderr or "虚拟机没有返回数据").strip())
    return json.loads(line)


def publish():
    payload = json.dumps(STATE, ensure_ascii=False)
    dead = []
    for client in CLIENTS:
        try:
            client.put_nowait(payload)
        except queue.Full:
            try:
                client.get_nowait()
            except queue.Empty:
                pass
            try:
                client.put_nowait(payload)
            except queue.Full:
                dead.append(client)
    for client in dead:
        if client in CLIENTS:
            CLIENTS.remove(client)


def load_hashrate_24h():
    global HASHRATE_24H
    if HASHRATE_24H is not None:
        return HASHRATE_24H
    rows = []
    if HASHRATE_24H_PATH.is_file():
        try:
            data = json.loads(HASHRATE_24H_PATH.read_text())
            if isinstance(data, list):
                for item in data:
                    if isinstance(item, dict) and item.get("t") and item.get("n"):
                        rows.append({
                            "t": int(item["t"]),
                            "max": float(item.get("max", 0)),
                            "sum": float(item.get("sum", 0)),
                            "n": int(item.get("n", 0)),
                        })
        except Exception:
            rows = []
    HASHRATE_24H = rows
    return HASHRATE_24H


def save_hashrate_24h(rows):
    global HASHRATE_24H_SAVED_AT
    try:
        tmp = HASHRATE_24H_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(rows, separators=(",", ":")))
        tmp.replace(HASHRATE_24H_PATH)
        HASHRATE_24H_SAVED_AT = time.time()
    except OSError:
        pass


def record_hashrate_24h(hashrate):
    now = int(time.time())
    cutoff = now - 86400
    rows = load_hashrate_24h()
    changed = False
    if rows and rows[0]["t"] < cutoff:
        rows[:] = [r for r in rows if r["t"] >= cutoff]
        changed = True
    if hashrate is not None and hashrate > 0:
        bucket = (now // 60) * 60
        if rows and rows[-1]["t"] == bucket:
            cur = rows[-1]
            if hashrate > cur["max"]:
                cur["max"] = float(hashrate)
            cur["sum"] += float(hashrate)
            cur["n"] += 1
        else:
            rows.append({
                "t": bucket,
                "max": float(hashrate),
                "sum": float(hashrate),
                "n": 1,
            })
        changed = True
    if changed and (time.time() - HASHRATE_24H_SAVED_AT >= 30.0 or len(rows) <= 2):
        save_hashrate_24h(rows)
    if not rows:
        return {"max_hps": None, "avg_hps": None, "samples": 0}
    total_n = sum(r["n"] for r in rows)
    if total_n <= 0:
        return {"max_hps": None, "avg_hps": None, "samples": 0}
    max_hps = max(r["max"] for r in rows)
    avg_hps = sum(r["sum"] for r in rows) / total_n
    return {
        "max_hps": round(max_hps),
        "avg_hps": round(avg_hps),
        "samples": total_n,
    }


def configured_workers():
    """返回规范化后的 worker 列表；未配置 workers 时回退为单 worker。"""
    engines = {e["id"]: e for e in load_engines()}
    default_eng = next(iter(engines.values()))
    raw = CONFIG.get("workers")
    if isinstance(raw, list) and len(raw) > 0:
        out = []
        used_ports = set()
        base_port = 4060
        try:
            base_port = int(str(CONFIG.get("status_bind") or "127.0.0.1:4060").rsplit(":", 1)[1])
        except (TypeError, ValueError, IndexError):
            base_port = 4060
        for idx, item in enumerate(raw):
            if not isinstance(item, dict):
                continue
            wid = str(item.get("id") or f"w{idx + 1}").strip()
            wname = str(item.get("name") or CONFIG.get("worker") or f"worker-{idx + 1}").strip()
            eid = str(item.get("engine") or "default").strip()
            eng = engines.get(eid) or default_eng
            try:
                port = int(item.get("status_port") or 0)
            except (TypeError, ValueError):
                port = 0
            if port <= 1024 or port > 65535 or port in used_ports:
                port = base_port
                while port in used_ports:
                    port += 1
            used_ports.add(port)
            try:
                threads = max(0, int(item.get("threads", CONFIG.get("threads", 0)) or 0))
            except (TypeError, ValueError):
                threads = 0
            intensity = None
            if eng.get("supports_intensity"):
                try:
                    intensity = int(item.get("intensity", CONFIG.get("intensity", 100)))
                except (TypeError, ValueError):
                    intensity = 100
                lo = int(eng.get("intensity_min", 10))
                hi = int(eng.get("intensity_max", 100))
                intensity = max(lo, min(hi, intensity))
            out.append({
                "id": wid,
                "name": wname,
                "engine": eng["id"],
                "eng": eng,
                "threads": threads,
                "intensity": intensity,
                "status_port": port,
                "status_bind": f"127.0.0.1:{port}",
                "enabled": bool(item.get("enabled", True)),
                "log_name": f"miner-{wid}.log",
                "is_multi": len(raw) > 1,
            })
        if out:
            return out
    eng = active_engine()
    bind = str(CONFIG.get("status_bind") or "127.0.0.1:4060")
    try:
        port = int(bind.rsplit(":", 1)[1])
    except (TypeError, ValueError, IndexError):
        port = 4060
    return [{
        "id": "primary",
        "name": str(CONFIG.get("worker") or "worker").strip(),
        "engine": eng["id"],
        "eng": eng,
        "threads": int(CONFIG.get("threads", 0) or 0),
        "intensity": int(CONFIG.get("intensity", 100)) if eng.get("supports_intensity") else None,
        "status_port": port,
        "status_bind": bind,
        "enabled": True,
        "log_name": "miner.log",
        "is_multi": False,
    }]


def find_worker(worker_id):
    for w in configured_workers():
        if w["id"] == worker_id:
            return w
    return None


def collect_worker(w):
    eng = w["eng"]
    backend = eng["backend"]
    guest = None
    error = None
    vm = vm_status(eng)
    if backend == "native":
        try:
            guest = native_snapshot_worker(w, eng)
        except Exception as exc:
            error = str(exc)
    elif vm == "Running":
        try:
            guest = guest_snapshot()
        except Exception as exc:
            error = str(exc)
    elif vm.startswith("error"):
        error = vm

    hashrate = accepted = rejected = invalid = uptime = None
    source = None
    log_lines = []
    running = False
    version = None
    if guest:
        running = bool(guest.get("running"))
        hashrate, accepted, rejected, invalid, uptime, log_lines = parse_log(guest.get("log") or "")
        if hashrate is not None:
            source = "log"
        metric_hps, metric_acc, metric_rej, _found = parse_metrics(guest.get("metrics"))
        if metric_hps:
            hashrate = metric_hps
            source = "status"
        if metric_acc is not None:
            accepted = int(metric_acc)
        if metric_rej is not None:
            rejected = int(metric_rej)
        info = (guest.get("status") or {}).get("build_info") if isinstance(guest.get("status"), dict) else None
        if isinstance(info, dict) and info.get("version"):
            version = str(info["version"])
    if not running:
        hashrate = None
        source = None
        uptime = None
    return {
        "id": w["id"],
        "name": w["name"],
        "engine": eng["id"],
        "engine_name": eng["name"],
        "engine_name_zh": eng["name_zh"],
        "backend": backend,
        "running": running,
        "enabled": w["enabled"],
        "hashrate_hps": None if hashrate is None else round(hashrate),
        "hashrate_source": source,
        "accepted": accepted,
        "rejected": rejected,
        "invalid": invalid,
        "uptime": uptime,
        "threads": w["threads"],
        "intensity": w["intensity"],
        "supports_intensity": bool(eng.get("supports_intensity")),
        "status_port": w["status_port"],
        "version": version,
        "error": error,
        "vm_status": vm,
        "guest": guest,
        "log_lines": log_lines,
    }


def fetch_wallet_balance(wallet):
    addr = str(wallet or "").strip().lower()
    if not WALLET_RE.fullmatch(addr):
        return None, None
    now = time.time()
    if (
        SOLO_BAL_CACHE["wallet"] == addr
        and now - SOLO_BAL_CACHE["at"] < 15
        and (SOLO_BAL_CACHE["wei"] is not None or SOLO_BAL_CACHE["error"])
    ):
        return SOLO_BAL_CACHE["wei"], SOLO_BAL_CACHE["error"]
    try:
        res = atveno_rpc(
            {"jsonrpc": "2.0", "id": 1, "method": "eth_getBalance", "params": [addr, "latest"]},
            timeout=10,
        )
        hex_val = res.get("result") if isinstance(res, dict) else None
        wei = int(hex_val, 16) if hex_val else 0
        SOLO_BAL_CACHE.update({"at": now, "wallet": addr, "wei": wei, "error": None})
    except Exception as exc:
        prev = SOLO_BAL_CACHE["wei"] if SOLO_BAL_CACHE["wallet"] == addr else None
        SOLO_BAL_CACHE.update({"at": now, "wallet": addr, "wei": prev, "error": str(exc)})
    return SOLO_BAL_CACHE["wei"], SOLO_BAL_CACHE["error"]


def build_solo_snapshot(hashrate_hps):
    ensure_miners_sync_started()
    wallet = str(CONFIG.get("wallet") or "").strip().lower()
    bal_wei, bal_err = fetch_wallet_balance(wallet)
    idx = load_miners_index()
    with MINERS_LOCK:
        chain_head = int(idx.get("chain_head") or 0)
        head_indexed = int(idx.get("head_indexed") or 0)
        oldest_indexed = int(idx.get("oldest_indexed") or 0)
        difficulty = int(idx.get("difficulty") or 0)
        avg_bt = float(idx.get("avg_block_time_s") or 11.0)
        miner_row = dict((idx.get("miners") or {}).get(wallet) or {})
        recent = list(idx.get("recent") or [])
        syncing = MINERS_SYNCING
        sync_error = MINERS_ERROR

    indexed_blocks = (head_indexed - oldest_indexed + 1) if (head_indexed >= oldest_indexed > 0) else 0
    progress_pct = round(min(100.0, (indexed_blocks / chain_head) * 100.0), 2) if chain_head > 0 else 0.0
    fully_synced = (oldest_indexed == 1 and head_indexed > 0)
    net_hps = round(difficulty / avg_bt) if (difficulty > 0 and avg_bt > 0) else None
    expected_sec = None
    if difficulty > 0 and hashrate_hps and hashrate_hps > 0:
        expected_sec = round(difficulty / float(hashrate_hps))

    latest_ts = recent[-1][1] if recent else int(time.time())
    cutoff_24h = latest_ts - 86400
    my_recent = [r for r in recent if r[2] == wallet]
    my_24h = [r for r in my_recent if r[1] >= cutoff_24h]
    blocks_24h = len(my_24h)
    wei_24h = sum(int(r[3]) for r in my_24h)

    blocks_total = int(miner_row.get("blocks") or 0)
    total_wei = int(miner_row.get("reward_wei") or 0)

    recent_blocks = []
    solo_rewards = []
    for h, ts, _addr, rw_str in reversed(my_recent[-30:]):
        iso_ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(ts)))
        confirms = max(0, chain_head - int(h)) if chain_head >= int(h) else None
        recent_blocks.append({
            "height": int(h),
            "hash": None,
            "found_at": iso_ts,
            "status": "Confirmed",
            "reward_atv": wei_atv(rw_str),
            "confirmations": confirms,
            "url": f"{EXPLORER}/block/{int(h)}",
        })
        solo_rewards.append({
            "heights": [int(h)],
            "found_at": iso_ts,
            "credited_at": iso_ts,
            "amount_atv": wei_atv(rw_str, places=8),
        })

    return {
        "balance_atv": wei_atv(bal_wei) if bal_wei is not None else None,
        "balance_error": bal_err,
        "blocks_total": blocks_total,
        "blocks_24h": blocks_24h,
        "total_atv": wei_atv(total_wei) if blocks_total > 0 or fully_synced else "0",
        "atv_24h": wei_atv(wei_24h) if blocks_24h > 0 else "0",
        "difficulty": difficulty,
        "network_hashrate_hps": net_hps,
        "chain_head": chain_head,
        "avg_block_time_s": avg_bt,
        "expected_block_seconds": expected_sec,
        "syncing": syncing,
        "fully_synced": fully_synced,
        "progress_pct": progress_pct,
        "sync_error": sync_error,
        "recent_blocks": recent_blocks,
        "rewards": solo_rewards,
    }


def collect_once():
    workers_cfg = configured_workers()
    multi = len(workers_cfg) > 1
    mode = mining_mode()
    eng = workers_cfg[0]["eng"]
    backend = eng["backend"]
    host = host_stats()
    gpu = gpu_stats()
    pool_source = "pool"
    chain_fb = None
    if mode == "solo":
        pool, pool_error = None, None
        network, network_error = None, None
        blocks, blocks_error = [], None
        rewards = []
    else:
        pool, pool_error = fetch_pool()
        network, network_error = fetch_network()
        blocks, blocks_error = fetch_blocks()
        if pool_error or network_error or blocks_error:
            chain_fb, _fb_err = fetch_pool_chain_fallback()
        if pool_error and chain_fb:
            pool_source = "chain"
            rewards = list(chain_fb.get("rewards") or [])
        else:
            rewards = sync_reward_ledger(pool, BLOCK_CACHE.get("raw"))
        if network_error and chain_fb and chain_fb.get("network"):
            network = chain_fb["network"]
            network_error = None
        if blocks_error and chain_fb and chain_fb.get("blocks") is not None:
            blocks = chain_fb["blocks"]
            blocks_error = None

    results = [collect_worker(w) for w in workers_cfg]
    primary = results[0]
    vm = primary["vm_status"]
    guest = primary["guest"]

    running = any(r["running"] for r in results)
    errors = [f"{r['name']}: {r['error']}" for r in results if r["error"]]
    error = "; ".join(errors) if errors else None

    if not multi:
        hashrate = primary["hashrate_hps"]
        source = primary["hashrate_source"]
        accepted = primary["accepted"]
        rejected = primary["rejected"]
        invalid = primary["invalid"]
        uptime = primary["uptime"]
        log_lines = primary["log_lines"]
    else:
        rates = [r["hashrate_hps"] for r in results if r["running"] and r["hashrate_hps"] is not None]
        hashrate = sum(rates) if rates else None
        source = "status" if rates else None
        acc_vals = [r["accepted"] for r in results if r["accepted"] is not None]
        rej_vals = [r["rejected"] for r in results if r["rejected"] is not None]
        inv_vals = [r["invalid"] for r in results if r["invalid"] is not None]
        accepted = sum(acc_vals) if acc_vals else None
        rejected = sum(rej_vals) if rej_vals else None
        invalid = sum(inv_vals) if inv_vals else None
        uptimes = [r["uptime"] for r in results if r["running"] and r["uptime"]]
        uptime = uptimes[0] if uptimes else None
        merged = []
        for r in results:
            for line in (r["log_lines"] or [])[-40:]:
                merged.append(f"[{r['name']}] {line}")
        log_lines = merged[-120:]

    params = runtime_params(eng)

    global MINER_VERSION
    for r in results:
        if r["version"]:
            MINER_VERSION = r["version"]
            break

    if hashrate is not None:
        HISTORY.append({"t": int(time.time()), "hps": round(hashrate)})
        del HISTORY[:-180]
    elif not running and HISTORY:
        HISTORY.append({"t": int(time.time()), "hps": 0})
        del HISTORY[:-180]
    stats_24h = record_hashrate_24h(hashrate)

    solo_view = None
    if mode == "solo":
        solo_view = build_solo_snapshot(hashrate)
        blocks = solo_view["recent_blocks"]
        blocks_error = solo_view["sync_error"]
        rewards = solo_view["rewards"]

    pool_view = None
    if pool_source == "chain" and chain_fb and chain_fb.get("pool"):
        pool_view = dict(chain_fb["pool"])
    elif pool:
        pool_view = {
            "source": "pool",
            "spendable_atv": wei_atv(pool.get("spendable_wei")),
            "reserved_atv": wei_atv(pool.get("reserved_wei")),
            "total_atv": wei_atv(pool.get("total_wei")),
            "current_hashrate_hps": _num(pool.get("current_hashrate")),
            "average_hashrate_24h_hps": _num(pool.get("average_hashrate_24h")),
            "valid_share_count_24h": pool.get("valid_share_count_24h"),
            "invalid_share_count_24h": pool.get("invalid_share_count_24h"),
            "stale_share_count_24h": pool.get("stale_share_count_24h"),
            "online_workers": pool.get("online_worker_count"),
            "payment_blocked": pool.get("payment_blocked"),
            "frozen": pool.get("frozen"),
            "updated_at": pool.get("updated_at"),
        }

    guest_view = None
    if guest:
        total_kb = guest.get("mem_total_kb") or 0
        used_kb = guest.get("mem_used_kb") or 0
        guest_view = {
            "cpu_percent": guest.get("cpu_percent"),
            "mem_percent": round(used_kb / total_kb * 100, 1) if total_kb else None,
            "mem_used_gb": round(used_kb / 1024**2, 2),
            "mem_total_gb": round(total_kb / 1024**2, 1),
        }

    workers_public = [
        {
            "id": r["id"],
            "name": r["name"],
            "engine": r["engine"],
            "engine_name": r["engine_name"],
            "engine_name_zh": r["engine_name_zh"],
            "running": r["running"],
            "enabled": r["enabled"],
            "hashrate_hps": r["hashrate_hps"],
            "accepted": r["accepted"],
            "rejected": r["rejected"],
            "uptime": r["uptime"],
            "threads": r["threads"],
            "intensity": r["intensity"],
            "supports_intensity": r["supports_intensity"],
            "status_port": r["status_port"],
            "error": r["error"],
        }
        for r in results
    ]

    with LOCK:
        STATE.update(
            {
                "updated_at": time.strftime("%H:%M:%S"),
                "miner_running": running,
                "vm_running": vm == "Running",
                "vm_status": vm,
                "backend": backend,
                "engine": eng["id"],
                "engines": public_engines(),
                "supports_intensity": bool(eng.get("supports_intensity")),
                "workers": workers_public,
                "multi_worker": multi,
                "error": error,
                "hashrate_hps": None if hashrate is None else round(hashrate),
                "hashrate_source": source,
                "accepted": accepted,
                "rejected": rejected,
                "invalid": invalid,
                "uptime": uptime,
                "mining_mode": mode,
                "pool_url": CONFIG["pool_url"],
                "solo_url": str(CONFIG.get("solo_url") or ""),
                "solo_login_prefix": str(CONFIG.get("solo_login_prefix") or ""),
                "active_url": active_stratum_url(),
                "wallet": CONFIG["wallet"],
                "worker": CONFIG["worker"],
                "solo": solo_view,
                "threads": params["threads"],
                "intensity": params["intensity"],
                "threads_config": params["threads_config"],
                "intensity_config": params["intensity_config"],
                "device_mode": params["device_mode_config"],
                "effective_device_mode": params["device_mode"],
                "gpu_devices": params["gpu_devices"],
                "nvidia_gpu": has_nvidia_gpu(eng),
                "params_source": params["params_source"],
                "core_count": params["cores"],
                "miner_version": MINER_VERSION,
                "dashboard_version": DASH_VERSION,
                "dashboard_repo": DASH_REPO,
                "pool": pool_view,
                "pool_error": pool_error,
                "pool_source": pool_source,
                "network": network,
                "network_error": network_error,
                "blocks": blocks or [],
                "blocks_error": blocks_error,
                "rewards": rewards,
                "host": {**host, "gpu": gpu},
                "guest": guest_view,
                "log_lines": log_lines,
                "history": list(HISTORY),
                "hashrate_24h": stats_24h,
            }
        )
        publish()


def _num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def loop():
    while True:
        started = time.time()
        try:
            collect_once()
        except Exception as exc:
            with LOCK:
                STATE["error"] = str(exc)
                STATE["updated_at"] = time.strftime("%H:%M:%S")
                publish()
        time.sleep(max(0.2, 1.2 - (time.time() - started)))


def miner_name(eng=None):
    target_bin = (eng or active_engine())["miner_bin"]
    return Path(target_bin).name or "atveno-miner"


def log_dir():
    raw = CONFIG.get("log_dir")
    return Path(raw).expanduser() if raw else Path.home() / "atveno"


def native_running(eng=None, status_bind=None):
    import psutil

    eng = eng or active_engine()
    target_bin = eng["miner_bin"]
    wanted = {miner_name(eng).lower(), miner_name(eng).lower() + ".exe"}
    target = ""
    try:
        target = str(Path(target_bin).resolve()).lower()
    except OSError:
        target = ""
    me = os.getpid()
    for proc in psutil.process_iter(["pid", "name", "exe", "cmdline"]):
        try:
            info = proc.info
        except Exception:
            # 进程在枚举后立刻退出时 psutil 会抛错，跳过即可。
            continue
        if info.get("pid") == me:
            continue
        name = (info.get("name") or "").lower()
        exe = (info.get("exe") or "").lower()
        cmdline = [str(arg) for arg in (info.get("cmdline") or [])]
        matched = (target and exe == target) or name in wanted
        if not matched:
            for arg in cmdline:
                low = arg.lower()
                if (target and low == target) or Path(low).name in wanted:
                    matched = True
                    break
        if not matched:
            continue
        if status_bind:
            joined = " ".join(cmdline)
            if status_bind not in joined:
                continue
        return proc
    return None


def native_running_worker(w, eng=None):
    eng = eng or w["eng"]
    if w.get("is_multi"):
        return native_running(eng, status_bind=w["status_bind"])
    return native_running(eng)


def runtime_params(eng=None):
    """矿机进程真正在用的 --cpu / --intensity，拿不到就回落配置值。

    配置可能被手改过而进程还是旧参数（例如终端里手动带 --cpu 4 启动），
    面板要显示实际生效的那一份。
    """
    eng = eng or active_engine()
    cfg_threads = int(CONFIG.get("threads", 0) or 0)
    cfg_intensity = int(CONFIG.get("intensity", 100) or 100) if eng.get("supports_intensity") else None
    cfg_dev_mode = configured_device_mode()
    cfg_gpu_devs = configured_gpu_devices()
    view = {
        "threads": cfg_threads,
        "intensity": cfg_intensity,
        "threads_config": cfg_threads,
        "intensity_config": cfg_intensity,
        "device_mode": resolve_device_mode(eng, cfg_dev_mode),
        "device_mode_config": cfg_dev_mode,
        "gpu_devices": cfg_gpu_devs,
        "params_source": "config",
        "cores": os.cpu_count() or 0,
    }
    proc = None
    if eng["backend"] == "native":
        try:
            proc = native_running(eng)
        except Exception:
            proc = None
    if proc is None:
        return view
    try:
        argv = proc.cmdline()
    except Exception:
        argv = (getattr(proc, "info", {}) or {}).get("cmdline") or []
    flags = {}
    has_cpu_flag = False
    key = None
    for token in argv:
        text = str(token).strip()
        if text.startswith("--"):
            if text.lower() == "--cpu" or text.lower().startswith("--cpu="):
                has_cpu_flag = True
            if "=" in text:
                name, value = text.split("=", 1)
                flags[name.lower()] = value
                key = None
            else:
                key = text.lower()
        elif key:
            flags[key] = text
            key = None

    def pick(name):
        try:
            return int(str(flags.get(name)).strip())
        except (TypeError, ValueError):
            return None

    threads = pick("--cpu")
    intensity = pick("--intensity") if eng.get("supports_intensity") else None
    gpu_devs = str(flags.get("--gpu-devices") or "").strip()
    if has_cpu_flag:
        view["device_mode"] = "cpu"
        view["params_source"] = "process"
    elif eng["id"] == "default" and sys.platform != "darwin":
        view["device_mode"] = "gpu"
        view["gpu_devices"] = gpu_devs
        view["params_source"] = "process"
    if threads is not None:
        view["threads"] = threads
        view["params_source"] = "process"
    if intensity is not None:
        view["intensity"] = intensity
        view["params_source"] = "process"
    return view


def native_snapshot_worker(w, eng=None):
    eng = eng or w["eng"]
    status = metrics = None
    base = "http://" + w["status_bind"]
    try:
        with urllib.request.urlopen(base + "/status", timeout=0.4) as resp:
            status = json.loads(resp.read().decode())
    except Exception:
        status = None
    try:
        with urllib.request.urlopen(base + "/metrics", timeout=0.4) as resp:
            metrics = resp.read().decode("utf-8", "replace")
    except Exception:
        metrics = None
    path = log_dir() / w["log_name"]
    tail = ""
    if path.is_file():
        data = path.read_bytes()
        tail = data[-16000:].decode("utf-8", "replace")
    try:
        running = native_running_worker(w, eng) is not None
    except Exception:
        running = status is not None
    return {"running": running, "log": tail, "status": status, "metrics": metrics}


def native_snapshot(eng=None):
    return native_snapshot_worker(configured_workers()[0], eng)


def start_native_worker(w, eng=None):
    eng = eng or w["eng"]
    if native_running_worker(w, eng):
        return "already_running"
    folder = log_dir()
    folder.mkdir(parents=True, exist_ok=True)
    target_url = active_stratum_url()
    login = build_worker_login(w["name"])
    dev_mode = resolve_device_mode(eng, w.get("device_mode"))
    gpu_devs = str(w.get("gpu_devices") if w.get("gpu_devices") is not None else configured_gpu_devices()).strip()
    command = [
        eng["miner_bin"],
        "--pool-url", target_url,
        "--pool-login", login,
        "--status-bind", w["status_bind"],
    ]
    if dev_mode == "gpu":
        if gpu_devs:
            command.extend(["--gpu-devices", gpu_devs])
    else:
        command.extend(["--cpu", str(int(w["threads"]))])
    if eng.get("supports_intensity") and w.get("intensity") is not None:
        command.extend(["--intensity", str(int(w["intensity"]))])
    with open(folder / w["log_name"], "ab") as log_file:
        kwargs = {"stdout": log_file, "stderr": subprocess.STDOUT, "cwd": str(folder), "stdin": subprocess.DEVNULL}
        if sys.platform == "win32":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
        else:
            kwargs["start_new_session"] = True
        subprocess.Popen(command, **kwargs)
    return "started"


def stop_native_worker(w, eng=None):
    proc = native_running_worker(w, eng)
    if not proc:
        return "not_running"
    proc.terminate()
    try:
        proc.wait(timeout=3)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    return "stopped"


def start_native(eng=None):
    return start_native_worker(configured_workers()[0], eng)


def stop_native(eng=None):
    return stop_native_worker(configured_workers()[0], eng)


def start_guest(eng=None):
    eng = eng or active_engine()
    status = vm_status(eng)
    if eng["backend"] == "lima" and status != "Running":
        lima(["start", INSTANCE], timeout=180)
        status = vm_status(eng)
    if status != "Running":
        return "vm_off"
    name = shlex.quote(miner_name(eng))
    probe = shell_script(f"pgrep -x {name} >/dev/null && echo RUNNING || echo STOPPED", timeout=15, eng=eng)
    if "RUNNING" in probe.stdout:
        return "already_running"
    target_url = active_stratum_url()
    login = build_worker_login(str(CONFIG.get("worker") or "worker").strip())
    dev_mode = resolve_device_mode(eng)
    gpu_devs = configured_gpu_devices()
    if dev_mode == "gpu":
        dev_args = f"--gpu-devices {shlex.quote(gpu_devs)} " if gpu_devs else ""
    else:
        dev_args = f"--cpu {int(CONFIG['threads'])} "
    command = (
        # 只把矿工放进后台；整条 && 链进后台会占住输出，SSH 会话不结束而超时。
        'mkdir -p "$HOME/atveno" && cd "$HOME/atveno" || exit 1; '
        f"nohup {shlex.quote(eng['miner_bin'])} "
        f"--pool-url {shlex.quote(target_url)} "
        f"--pool-login {shlex.quote(login)} "
        f"{dev_args}"
        f"--status-bind {shlex.quote(CONFIG['status_bind'])} "
        "> miner.log 2>&1 < /dev/null & echo STARTED"
    )
    result = shell_script(command, timeout=20, eng=eng)
    if result.returncode != 0 or "STARTED" not in result.stdout:
        raise RuntimeError((result.stderr or result.stdout or "start_failed").strip())
    return "started"


def stop_guest(eng=None):
    eng = eng or active_engine()
    if vm_status(eng) != "Running":
        return "vm_off"
    name = shlex.quote(miner_name(eng))
    result = shell_script(
        f"if pgrep -x {name} >/dev/null; then pkill -x {name}; echo KILLED; else echo STOPPED; fi",
        timeout=15,
        eng=eng,
    )
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout or "stop_failed").strip())
    return "stopped" if "KILLED" in result.stdout else "not_running"


def apply_settings(
    pool_url,
    wallet,
    threads=None,
    intensity=None,
    worker=None,
    engine=None,
    workers=None,
    mode=None,
    solo_url=None,
    solo_login_prefix=None,
    device_mode=None,
    gpu_devices=None,
):
    new_mode = mining_mode()
    if mode is not None and str(mode).strip() != "":
        cand_mode = str(mode).strip().lower()
        if cand_mode not in ("pool", "solo"):
            return "bad_mode"
        new_mode = cand_mode

    new_device_mode = configured_device_mode()
    if device_mode is not None and str(device_mode).strip() != "":
        cand_dev = str(device_mode).strip().lower()
        if cand_dev not in ("auto", "gpu", "cpu"):
            return "bad_device_mode"
        new_device_mode = cand_dev

    new_gpu_devices = configured_gpu_devices()
    if gpu_devices is not None:
        cand_gpus = str(gpu_devices).strip().replace(" ", "")
        if cand_gpus and not GPU_DEVICES_RE.fullmatch(cand_gpus):
            return "bad_gpu_devices"
        new_gpu_devices = cand_gpus

    pool_url = str(pool_url if pool_url is not None else CONFIG.get("pool_url") or "").strip()
    new_solo_url = str(solo_url if solo_url is not None else CONFIG.get("solo_url") or "").strip()
    new_solo_prefix = str(
        solo_login_prefix if solo_login_prefix is not None else CONFIG.get("solo_login_prefix") or ""
    ).strip()
    wallet = str(wallet or "").strip()

    if new_mode == "pool":
        if not POOL_URL_RE.fullmatch(pool_url):
            return "bad_pool"
        if new_solo_url and not POOL_URL_RE.fullmatch(new_solo_url):
            return "bad_solo_url"
    else:
        if not POOL_URL_RE.fullmatch(new_solo_url):
            return "bad_solo_url"
        if pool_url and not POOL_URL_RE.fullmatch(pool_url):
            return "bad_pool"
        if not pool_url:
            pool_url = str(CONFIG.get("pool_url") or "").strip()

    if not SOLO_PREFIX_RE.fullmatch(new_solo_prefix):
        return "bad_solo_prefix"
    if not WALLET_RE.fullmatch(wallet):
        return "bad_wallet"
    engines = load_engines()
    valid_ids = {e["id"]: e for e in engines}
    max_cores = max(16, os.cpu_count() or 16)

    new_workers_list = None
    if workers is not None:
        if not isinstance(workers, list) or len(workers) == 0 or len(workers) > 8:
            return "bad_worker"
        parsed = []
        used_ports = set()
        next_port = 4060
        for idx, item in enumerate(workers):
            if not isinstance(item, dict):
                return "bad_worker"
            wname = str(item.get("name") or "").strip()
            if not WORKER_RE.fullmatch(wname):
                return "bad_worker"
            eid = str(item.get("engine") or "default").strip()
            if eid not in valid_ids:
                return "bad_engine"
            t_eng = valid_ids[eid]
            try:
                wt = int(item.get("threads", 0))
            except (TypeError, ValueError):
                return "bad_threads"
            if wt < 0 or wt > max_cores:
                return "bad_threads"
            wi = None
            if t_eng.get("supports_intensity"):
                try:
                    wi = int(item.get("intensity", 100))
                except (TypeError, ValueError):
                    return "bad_intensity"
                lo = int(t_eng.get("intensity_min", 10))
                hi = int(t_eng.get("intensity_max", 100))
                if wi < lo or wi > hi:
                    return "bad_intensity"
            wid = str(item.get("id") or f"w{idx + 1}").strip()
            if not WORKER_RE.fullmatch(wid):
                wid = f"w{idx + 1}"
            try:
                wport = int(item.get("status_port") or 0)
            except (TypeError, ValueError):
                wport = 0
            if wport <= 1024 or wport > 65535 or wport in used_ports:
                while next_port in used_ports:
                    next_port += 1
                wport = next_port
            used_ports.add(wport)
            entry = {
                "id": wid,
                "name": wname,
                "engine": eid,
                "threads": wt,
                "status_port": wport,
                "enabled": bool(item.get("enabled", True)),
            }
            if wi is not None:
                entry["intensity"] = wi
            parsed.append(entry)
        new_workers_list = parsed
        new_worker = parsed[0]["name"]
        new_engine = parsed[0]["engine"]
        new_threads = parsed[0]["threads"]
        new_intensity = parsed[0].get("intensity", CONFIG.get("intensity"))
        target_eng = valid_ids[new_engine]
    else:
        new_worker = str(CONFIG.get("worker") or "worker").strip()
        if worker is not None:
            cand_worker = str(worker).strip()
            if not WORKER_RE.fullmatch(cand_worker):
                return "bad_worker"
            new_worker = cand_worker
        cur_engine = active_engine()["id"]
        new_engine = cur_engine
        if engine is not None and str(engine).strip() != "":
            cand_engine = str(engine).strip()
            if cand_engine not in valid_ids:
                return "bad_engine"
            new_engine = cand_engine
        target_eng = valid_ids[new_engine]
        new_threads = int(CONFIG.get("threads", 0))
        if threads is not None and str(threads).strip() != "":
            try:
                new_threads = int(threads)
            except (TypeError, ValueError):
                return "bad_threads"
            if new_threads < 0 or new_threads > max_cores:
                return "bad_threads"
        new_intensity = CONFIG.get("intensity")
        if target_eng.get("supports_intensity"):
            base_int = int(new_intensity if new_intensity is not None else 100)
            if intensity is not None and str(intensity).strip() != "":
                try:
                    base_int = int(intensity)
                except (TypeError, ValueError):
                    return "bad_intensity"
                lo = int(target_eng.get("intensity_min", 10))
                hi = int(target_eng.get("intensity_max", 100))
                if base_int < lo or base_int > hi:
                    return "bad_intensity"
            new_intensity = base_int

    previous = CONFIG.get("wallet")
    CONFIG["mining_mode"] = new_mode
    if pool_url:
        CONFIG["pool_url"] = pool_url
    CONFIG["solo_url"] = new_solo_url
    CONFIG["solo_login_prefix"] = new_solo_prefix
    CONFIG["wallet"] = wallet
    CONFIG["worker"] = new_worker
    CONFIG["threads"] = new_threads
    CONFIG["device_mode"] = new_device_mode
    CONFIG["gpu_devices"] = new_gpu_devices
    if len(engines) > 1 or new_engine != "default":
        CONFIG["engine"] = new_engine
    else:
        CONFIG.pop("engine", None)
    if target_eng.get("supports_intensity") and new_intensity is not None:
        CONFIG["intensity"] = int(new_intensity)
    if new_workers_list is not None:
        if len(new_workers_list) > 1:
            CONFIG["workers"] = new_workers_list
        else:
            CONFIG.pop("workers", None)
    CONFIG["login"] = build_worker_login(new_worker)
    api = str(CONFIG.get("pool_api") or "")
    CONFIG["pool_api"] = re.sub(r"/address/0x[0-9a-fA-F]{40}", "/address/" + wallet, api, count=1)
    target = ROOT / "config.json"
    mode_bits = 0o600
    try:
        mode_bits = os.stat(target).st_mode & 0o777
    except OSError:
        pass
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(CONFIG, ensure_ascii=False, indent=2) + "\n")
    os.chmod(tmp, mode_bits)
    tmp.replace(target)
    POOL_CACHE["at"] = 0
    SOLO_BAL_CACHE["at"] = 0
    CHAIN_FALLBACK_CACHE["at"] = 0.0
    if wallet != previous:
        global LEDGER
        LEDGER = {"total_wei": None, "seen": [], "rows": []}
        save_ledger()
    return "saved"


def start_worker(w):
    eng = w["eng"]
    if eng["backend"] == "native":
        return start_native_worker(w, eng)
    return start_guest(eng)


def stop_worker(w):
    eng = w["eng"]
    if eng["backend"] == "native":
        return stop_native_worker(w, eng)
    return stop_guest(eng)


def start_miner(eng=None, worker_id=None):
    if worker_id:
        w = find_worker(worker_id)
        if not w:
            return "bad_worker"
        return start_worker(w)
    if eng is not None:
        if eng["backend"] == "native":
            return start_native(eng)
        return start_guest(eng)
    workers = configured_workers()
    if len(workers) == 1:
        return start_worker(workers[0])
    started_any = False
    for w in workers:
        if not w["enabled"]:
            continue
        code = start_worker(w)
        if code == "started":
            started_any = True
    return "started" if started_any else "already_running"


def stop_miner(eng=None, worker_id=None):
    if worker_id:
        w = find_worker(worker_id)
        if not w:
            return "bad_worker"
        return stop_worker(w)
    if eng is not None:
        if eng["backend"] == "native":
            return stop_native(eng)
        return stop_guest(eng)
    workers = configured_workers()
    if len(workers) == 1:
        return stop_worker(workers[0])
    stopped_any = False
    for w in workers:
        code = stop_worker(w)
        if code == "stopped":
            stopped_any = True
    return "stopped" if stopped_any else "not_running"


def _empty_miners_index():
    return {
        "version": 1,
        "rpc_url": ATVENO_RPC_URL,
        "chain_head": 0,
        "head_indexed": 0,
        "oldest_indexed": 0,
        "difficulty": 0,
        "avg_block_time_s": 11.0,
        "updated_at": 0,
        "miners": {},
        "recent": [],
    }


def load_miners_index():
    global MINERS_INDEX
    with MINERS_LOCK:
        if MINERS_INDEX is not None:
            return MINERS_INDEX
        data = None
        if MINERS_INDEX_PATH.is_file():
            try:
                loaded = json.loads(MINERS_INDEX_PATH.read_text())
                if isinstance(loaded, dict) and loaded.get("version") == 1 and isinstance(loaded.get("miners"), dict):
                    data = loaded
            except Exception:
                data = None
        if data is None:
            data = _empty_miners_index()
        data.setdefault("recent", [])
        data.setdefault("miners", {})
        data["rpc_url"] = ATVENO_RPC_URL
        MINERS_INDEX = data
        return MINERS_INDEX


def save_miners_index(force=False):
    global MINERS_SAVED_AT
    now = time.time()
    if not force and now - MINERS_SAVED_AT < 12.0:
        return
    with MINERS_LOCK:
        if MINERS_INDEX is None:
            return
        payload = json.dumps(MINERS_INDEX, separators=(",", ":"))
    try:
        tmp = MINERS_INDEX_PATH.with_suffix(".json.tmp")
        tmp.write_text(payload)
        tmp.replace(MINERS_INDEX_PATH)
        MINERS_SAVED_AT = now
    except OSError:
        pass


def atveno_rpc(payload, timeout=18):
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    curl_bin = shutil.which("curl")
    last_err = None
    for attempt in range(3):
        try:
            if curl_bin:
                proc = subprocess.run(
                    [
                        curl_bin, "-sS", "--max-time", str(timeout),
                        "-X", "POST",
                        "-H", "Content-Type: application/json",
                        "-H", "User-Agent: atveno-miner-dashboard/0.4",
                        "--data-binary", "@-",
                        ATVENO_RPC_URL,
                    ],
                    input=body,
                    capture_output=True,
                    timeout=timeout + 4,
                )
                if proc.returncode != 0:
                    raise RuntimeError((proc.stderr or b"curl_failed").decode("utf-8", "replace").strip())
                return json.loads(proc.stdout.decode("utf-8"))
            req = urllib.request.Request(
                ATVENO_RPC_URL,
                data=body,
                headers={
                    "Content-Type": "application/json",
                    "User-Agent": "atveno-miner-dashboard/0.4",
                },
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            last_err = exc
            if attempt < 2:
                time.sleep(0.45 * (attempt + 1))
    raise RuntimeError(f"RPC error: {last_err}")


def fetch_chain_head_and_difficulty():
    res = atveno_rpc([
        {"jsonrpc": "2.0", "id": 1, "method": "eth_blockNumber", "params": []},
        {"jsonrpc": "2.0", "id": 2, "method": "eth_call", "params": [{"data": DIFFICULTY_CALLDATA}, "latest"]},
    ], timeout=12)
    by_id = {item.get("id"): item for item in res if isinstance(item, dict)}
    head_hex = (by_id.get(1) or {}).get("result")
    diff_hex = (by_id.get(2) or {}).get("result")
    if not head_hex:
        raise RuntimeError("eth_blockNumber empty")
    head = int(head_hex, 16)
    diff = int(diff_hex, 16) if diff_hex and diff_hex != "0x" else 0
    return head, diff


def fetch_block_batch(heights):
    """按批（<=20 块）从 Atveno RPC 拉取区块头和精确区块奖励。"""
    if not heights:
        return []
    req = [
        {"jsonrpc": "2.0", "id": idx, "method": "eth_getBlockByNumber", "params": [hex(h), False]}
        for idx, h in enumerate(heights)
    ]
    res = atveno_rpc(req, timeout=18)
    by_id = {item.get("id"): item.get("result") for item in res if isinstance(item, dict)}
    blocks = []
    for idx, h in enumerate(heights):
        b = by_id.get(idx)
        if not isinstance(b, dict):
            continue
        miner = str(b.get("miner") or "").strip().lower()
        bhash = str(b.get("hash") or "").strip()
        ts_hex = b.get("timestamp")
        if not miner or not bhash or not ts_hex:
            continue
        blocks.append((h, int(ts_hex, 16), miner, bhash))
    if not blocks:
        return []

    # 同一衰减周期内每块奖励精确相同；先查首尾两块，若一致则整批复用，否则逐块查询。
    probe_indices = [0] if len(blocks) == 1 else [0, len(blocks) - 1]
    probe_req = [
        {"jsonrpc": "2.0", "id": i, "method": "eth_getBlockReward", "params": [blocks[i][3]]}
        for i in probe_indices
    ]
    probe_res = atveno_rpc(probe_req, timeout=15)
    probe_map = {}
    for item in probe_res:
        if isinstance(item, dict) and isinstance(item.get("result"), dict):
            rw_hex = item["result"].get("minerReward")
            if rw_hex:
                probe_map[item.get("id")] = int(rw_hex, 16)

    if len(probe_indices) == 1 and 0 in probe_map:
        rewards = [probe_map[0]]
    elif len(probe_indices) == 2 and 0 in probe_map and (len(blocks) - 1) in probe_map and probe_map[0] == probe_map[len(blocks) - 1]:
        rewards = [probe_map[0]] * len(blocks)
    else:
        full_req = [
            {"jsonrpc": "2.0", "id": i, "method": "eth_getBlockReward", "params": [b[3]]}
            for i, b in enumerate(blocks)
        ]
        full_res = atveno_rpc(full_req, timeout=18)
        full_map = {}
        for item in full_res:
            if isinstance(item, dict) and isinstance(item.get("result"), dict):
                rw_hex = item["result"].get("minerReward")
                if rw_hex:
                    full_map[item.get("id")] = int(rw_hex, 16)
        fallback = probe_map.get(0) or probe_map.get(len(blocks) - 1) or 0
        rewards = [full_map.get(i, fallback) for i in range(len(blocks))]

    return [(b[0], b[1], b[2], rewards[i]) for i, b in enumerate(blocks)]


def fetch_blocks_parallel(heights, max_workers=6):
    if not heights:
        return []
    chunks = [heights[i:i + 20] for i in range(0, len(heights), 20)]
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(max_workers, len(chunks))) as ex:
        futs = [ex.submit(fetch_block_batch, ch) for ch in chunks]
        for fut in concurrent.futures.as_completed(futs):
            rows = fut.result()
            if rows:
                results.extend(rows)
    results.sort(key=lambda x: x[0])
    return results


def merge_indexed_blocks(rows, direction, chain_head=None, difficulty=None):
    """将新抓取的连续区块合并到 MINERS_INDEX，绝不重复计数。"""
    idx = load_miners_index()
    with MINERS_LOCK:
        if chain_head is not None and chain_head > idx.get("chain_head", 0):
            idx["chain_head"] = chain_head
        if difficulty:
            idx["difficulty"] = difficulty

        cur_head = int(idx.get("head_indexed") or 0)
        cur_oldest = int(idx.get("oldest_indexed") or 0)
        miners = idx["miners"]
        recent = idx["recent"]
        recent_heights = {r[0] for r in recent}

        accepted = []
        for h, ts, miner, rw_wei in rows:
            if cur_head > 0 and cur_oldest > 0:
                if direction == "forward" and h <= cur_head:
                    continue
                if direction == "backward" and h >= cur_oldest:
                    continue
            accepted.append((h, ts, miner, rw_wei))

        if accepted:
            for h, ts, miner, rw_wei in accepted:
                m = miners.get(miner)
                if m is None:
                    miners[miner] = {
                        "blocks": 1,
                        "reward_wei": str(rw_wei),
                        "first_block": h,
                        "first_ts": ts,
                        "last_block": h,
                        "last_ts": ts,
                    }
                else:
                    m["blocks"] = int(m.get("blocks", 0)) + 1
                    m["reward_wei"] = str(int(m.get("reward_wei", "0")) + rw_wei)
                    if h < int(m.get("first_block") or h):
                        m["first_block"] = h
                        m["first_ts"] = ts
                    if h > int(m.get("last_block") or 0):
                        m["last_block"] = h
                        m["last_ts"] = ts
                if h not in recent_heights:
                    recent.append([h, ts, miner, str(rw_wei)])
                    recent_heights.add(h)

            min_h = accepted[0][0]
            max_h = accepted[-1][0]
            if cur_head == 0 or cur_oldest == 0:
                idx["oldest_indexed"] = min_h
                idx["head_indexed"] = max_h
            else:
                idx["oldest_indexed"] = min(cur_oldest, min_h)
                idx["head_indexed"] = max(cur_head, max_h)

            recent.sort(key=lambda x: x[0])
            latest_ts = recent[-1][1] if recent else int(time.time())
            cutoff = latest_ts - 90000  # 保留 25 小时窗口供 1h / 24h 精确计算
            if len(recent) > 400:
                idx["recent"] = [r for r in recent if r[1] >= cutoff] or recent[-300:]

            # 用最近最多 300 个块精确估算平均出块时间
            sample = idx["recent"][-300:]
            if len(sample) >= 2:
                span_b = sample[-1][0] - sample[0][0]
                span_t = sample[-1][1] - sample[0][1]
                if span_b > 0 and span_t > 0:
                    idx["avg_block_time_s"] = round(span_t / span_b, 2)

        idx["updated_at"] = int(time.time())


def miners_sync_loop():
    global MINERS_SYNCING, MINERS_ERROR
    idx = load_miners_index()
    while True:
        try:
            with MINERS_LOCK:
                cur_head = int(idx.get("head_indexed") or 0)
                cur_oldest = int(idx.get("oldest_indexed") or 0)
                last_access = MINERS_LAST_ACCESS

            fully_synced = (cur_oldest == 1 and cur_head > 0)
            recently_viewed = (time.time() - last_access) < 120.0

            if fully_synced and not recently_viewed:
                MINERS_SYNCING = False
                MINERS_WAKE.wait(timeout=15.0)
                MINERS_WAKE.clear()
                continue

            MINERS_SYNCING = True
            head, diff = fetch_chain_head_and_difficulty()
            MINERS_ERROR = None

            if cur_head == 0 or cur_oldest == 0:
                # 首次冷启动：先快扫最新 300 块（约 3~4 秒即可出首屏排名）
                start_h = max(1, head - 299)
                rows = fetch_blocks_parallel(list(range(start_h, head + 1)), max_workers=6)
                merge_indexed_blocks(rows, "init", chain_head=head, difficulty=diff)
                save_miners_index(force=True)
                continue

            # 1) 追最新链头（增量）
            if head > cur_head:
                # 若离线太久，单次最多追 400 块，避免阻塞响应
                end_h = min(head, cur_head + 400)
                rows = fetch_blocks_parallel(list(range(cur_head + 1, end_h + 1)), max_workers=6)
                merge_indexed_blocks(rows, "forward", chain_head=head, difficulty=diff)
                save_miners_index()
                if end_h < head:
                    continue
            else:
                merge_indexed_blocks([], "forward", chain_head=head, difficulty=diff)

            # 2) 向后回溯历史区块直到区块 1
            with MINERS_LOCK:
                cur_oldest = int(idx.get("oldest_indexed") or 0)
            if cur_oldest > 1:
                back_start = max(1, cur_oldest - 360)
                back_end = cur_oldest - 1
                rows = fetch_blocks_parallel(list(range(back_start, back_end + 1)), max_workers=6)
                merge_indexed_blocks(rows, "backward", chain_head=head, difficulty=diff)
                save_miners_index(force=(back_start == 1))
                time.sleep(0.15)
                continue

            MINERS_SYNCING = False
            save_miners_index()
            MINERS_WAKE.wait(timeout=15.0)
            MINERS_WAKE.clear()
        except Exception as exc:
            MINERS_ERROR = str(exc)
            MINERS_SYNCING = False
            MINERS_WAKE.wait(timeout=5.0)
            MINERS_WAKE.clear()


def ensure_miners_sync_started():
    global MINERS_SYNC_STARTED, MINERS_LAST_ACCESS
    MINERS_LAST_ACCESS = time.time()
    load_miners_index()
    if not MINERS_SYNC_STARTED:
        MINERS_SYNC_STARTED = True
        threading.Thread(target=miners_sync_loop, daemon=True).start()
    MINERS_WAKE.set()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        return

    def _json(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/", "/index.html"):
            body = (ROOT / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/snapshot":
            with LOCK:
                self._json(200, STATE)
            return
        if path == "/api/events":
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            client = queue.Queue(maxsize=4)
            with LOCK:
                CLIENTS.append(client)
                client.put(json.dumps(STATE, ensure_ascii=False))
            try:
                while True:
                    try:
                        payload = client.get(timeout=15)
                    except queue.Empty:
                        self.wfile.write(b": ping\n\n")
                    else:
                        self.wfile.write(b"data: " + payload.encode() + b"\n\n")
                    self.wfile.flush()
            except Exception:
                pass
            finally:
                if client in CLIENTS:
                    CLIENTS.remove(client)
            return
        self._json(404, {"error": "没有这个地址"})

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        length = int(self.headers.get("Content-Length") or 0)
        if length > 8192:
            self._json(400, {"error": "bad_action"})
            return
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._json(400, {"error": "请求不是 JSON"})
            return
        if path == "/api/settings":
            prev_workers = configured_workers()
            code = apply_settings(
                payload.get("pool_url"),
                payload.get("wallet"),
                payload.get("threads"),
                payload.get("intensity"),
                payload.get("worker"),
                payload.get("engine"),
                payload.get("workers"),
                payload.get("mining_mode"),
                payload.get("solo_url"),
                payload.get("solo_login_prefix"),
                payload.get("device_mode"),
                payload.get("gpu_devices"),
            )
            if code != "saved":
                self._json(400, {"ok": False, "code": code})
                return
            restarted = False
            if payload.get("restart"):
                try:
                    was_running = any(
                        bool(native_running_worker(w)) if w["eng"]["backend"] == "native" else bool(STATE.get("miner_running"))
                        for w in prev_workers
                    )
                    if was_running:
                        for w in prev_workers:
                            stop_worker(w)
                        time.sleep(0.3)
                        start_miner()
                        restarted = True
                except Exception as exc:
                    self._json(500, {"ok": False, "code": "restart_failed", "error": str(exc)})
                    return
            threading.Thread(target=collect_once, daemon=True).start()
            self._json(200, {"ok": True, "code": "saved_restarted" if restarted else code})
            return
        if path != "/api/miner":
            self._json(404, {"error": "没有这个地址"})
            return
        action = payload.get("action")
        worker_id = payload.get("worker_id")
        try:
            if action == "start":
                code = start_miner(worker_id=worker_id)
            elif action == "stop":
                code = stop_miner(worker_id=worker_id)
            else:
                self._json(400, {"error": "bad_action"})
                return
        except Exception as exc:
            self._json(500, {"error": str(exc)})
            return
        threading.Thread(target=collect_once, daemon=True).start()
        self._json(200, {"ok": True, "code": code})


def _sanitize_cloud_log(line):
    text = str(line or "")
    text = re.sub(r"/Users/[^\s\"']+", "[local]", text)
    text = re.sub(r"/home/[^\s\"']+", "[local]", text)
    text = re.sub(r"[A-Za-z]:\\Users\\[^\s\"']+", "[local]", text)
    return text[:400]


def _cloud_report_cfg():
    url = str(os.environ.get("ATVENO_CLOUD_URL") or CONFIG.get("cloud_report_url") or "").strip()
    token = str(os.environ.get("ATVENO_CLOUD_TOKEN") or CONFIG.get("cloud_ingest_token") or "").strip()
    if not url or not token or not url.startswith("https://"):
        return None, None
    return url, token


def _to_float_or_none(v):
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def build_cloud_snapshot():
    with LOCK:
        s = dict(STATE)
    raw_pool = s.get("pool") if isinstance(s.get("pool"), dict) else None
    pool = None
    if raw_pool:
        pool = {
            "hashrate": _to_float_or_none(raw_pool.get("current_hashrate_hps")),
            "pool_hashrate": _to_float_or_none(raw_pool.get("average_hashrate_24h_hps")),
            "workers": _to_float_or_none(raw_pool.get("online_workers")),
            "balance_atv": _to_float_or_none(raw_pool.get("total_atv")),
            "pending_atv": _to_float_or_none(raw_pool.get("reserved_atv")),
            "paid_atv": _to_float_or_none(raw_pool.get("spendable_atv")),
            "shares_valid": _to_float_or_none(raw_pool.get("valid_share_count_24h")),
            "shares_invalid": _to_float_or_none(raw_pool.get("invalid_share_count_24h")),
        }
    workers = []
    for w in (s.get("workers") or [])[:32]:
        if not isinstance(w, dict):
            continue
        workers.append({
            "id": w.get("id"),
            "name": w.get("name"),
            "running": bool(w.get("running")),
            "hashrate_hps": w.get("hashrate_hps"),
            "accepted": w.get("accepted"),
            "rejected": w.get("rejected"),
            "invalid": w.get("invalid"),
            "uptime": w.get("uptime"),
            "threads": w.get("threads"),
            "mining_mode": w.get("mining_mode") or s.get("mining_mode") or "pool",
            "error": w.get("error"),
        })
    host = s.get("host") if isinstance(s.get("host"), dict) else {}
    return {
        "updated_at": s.get("updated_at") or int(time.time()),
        "miner_running": bool(s.get("miner_running")),
        "vm_running": bool(s.get("vm_running")),
        "error": s.get("error"),
        "mining_mode": s.get("mining_mode") or "pool",
        "hashrate_hps": s.get("hashrate_hps"),
        "hashrate_source": s.get("hashrate_source"),
        "accepted": s.get("accepted"),
        "rejected": s.get("rejected"),
        "invalid": s.get("invalid"),
        "uptime": s.get("uptime"),
        "wallet": s.get("wallet") or "",
        "worker": s.get("worker") or "",
        "threads": s.get("threads"),
        "cpu_cores": s.get("cpu_cores"),
        "miner_version": s.get("miner_version"),
        "dashboard_version": s.get("dashboard_version"),
        "pool": pool,
        "pool_error": s.get("pool_error"),
        "solo": s.get("solo") if isinstance(s.get("solo"), dict) else None,
        "host": {
            "cpu_percent": host.get("cpu_percent"),
            "mem_percent": host.get("mem_percent"),
            "mem_used_gb": host.get("mem_used_gb"),
            "mem_total_gb": host.get("mem_total_gb"),
            "gpu": host.get("gpu") if isinstance(host.get("gpu"), dict) else None,
        },
        "hashrate_24h": s.get("hashrate_24h") if isinstance(s.get("hashrate_24h"), dict) else {},
        "history": (s.get("history") or [])[-120:],
        "workers": workers,
        "multi_worker": bool(s.get("multi_worker")),
        "log_lines": [_sanitize_cloud_log(x) for x in (s.get("log_lines") or [])[-16:]],
    }


def cloud_report_loop():
    while True:
        url, token = _cloud_report_cfg()
        if not url or not token:
            time.sleep(30)
            continue
        try:
            payload = json.dumps(build_cloud_snapshot(), ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=payload,
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {token}",
                    "User-Agent": "atveno-miner-dashboard/cloud-reporter",
                },
            )
            with urllib.request.urlopen(req, timeout=8) as resp:
                resp.read(256)
            result = {"ok": True, "at": int(time.time()), "error": None}
        except Exception as exc:
            result = {"ok": False, "at": int(time.time()), "error": str(exc)[:160]}
        with LOCK:
            STATE["cloud_report"] = result
        time.sleep(10)


def main():
    load_miners_index()
    threading.Thread(target=loop, daemon=True).start()
    threading.Thread(target=cloud_report_loop, daemon=True).start()
    server = ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), Handler)
    print(f"ATVENO 监控台 http://{LISTEN_HOST}:{LISTEN_PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
