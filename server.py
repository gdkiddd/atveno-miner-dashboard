#!/usr/bin/env python3
"""本机 ATVENO 挖矿监控。只监听 127.0.0.1。"""

import json
import os
import queue
import re
import shlex
import subprocess
import sys
import threading
import time
import urllib.request
from urllib.parse import urlparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG = json.loads((ROOT / "config.json").read_text())


def choose_backend():
    raw = str(CONFIG.get("backend") or "").strip().lower()
    if raw in {"lima", "wsl", "native"}:
        return raw
    if sys.platform == "darwin":
        return "lima"
    if sys.platform == "win32":
        return "wsl"
    return "native"


BACKEND = choose_backend()
LIMA_HOME = CONFIG.get("lima_home") or ""
INSTANCE = CONFIG.get("instance") or "atveno"
MINER_BIN = CONFIG.get("miner_bin") or "/opt/atveno/atveno-miner"
WSL_DISTRO = CONFIG.get("wsl_distro") or "Ubuntu"
LISTEN_HOST, LISTEN_PORT = CONFIG["listen"].split(":")
LISTEN_PORT = int(LISTEN_PORT)
DASH_VERSION = "0.4.0"
DASH_REPO = "https://github.com/gdkiddd/atveno-miner-dashboard"
POOL_URL_RE = re.compile(r"^stratum\+(?:tcp|ssl)://[A-Za-z0-9._:-]+(?::\d+)?(?:/[^\s]*)?$")
WALLET_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")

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
    "pool_url": CONFIG["pool_url"],
    "wallet": CONFIG["wallet"],
    "worker": CONFIG["worker"],
    "miner_version": None,
    "dashboard_version": DASH_VERSION,
    "dashboard_repo": DASH_REPO,
    "threads": CONFIG["threads"],
    "pool": None,
    "pool_error": None,
    "host": {},
    "guest": {},
    "log_lines": [],
    "history": [],
    "action": None,
}
HISTORY = []
POOL_CACHE = {"at": 0, "data": None, "error": None}
NETWORK_CACHE = {"at": 0, "data": None, "error": None}
SITE_CACHE = {"at": 0, "data": None}
BLOCK_CACHE = {"at": 0, "data": None, "raw": None, "error": None}
LEDGER_PATH = ROOT / "miner-rewards.json"
LEDGER = None
LEDGER_WAIT = False
MINER_VERSION = None
EXPLORER = "https://scan.atveno.ai"
GPU_CACHE = {"at": 0, "device": None, "renderer": None, "name": "GPU"}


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


def shell_script(script, timeout=20):
    if BACKEND == "lima":
        return lima(["shell", INSTANCE, "--", "bash", "-lc", script], timeout=timeout)
    if BACKEND == "wsl":
        return subprocess.run(
            ["wsl.exe", "-d", WSL_DISTRO, "--", "bash", "-lc", script],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    raise RuntimeError("native")


def vm_status():
    if BACKEND == "native":
        return "Running"
    if BACKEND == "wsl":
        try:
            result = shell_script("echo OK", timeout=12)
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
            r"cpu\s+([0-9.]+)\s+([kMGT]?)H/s\s+.*?(\d+)\s*/\s*(\d+)\s*/\s*(\d+)",
            line,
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


def fetch_network():
    now = time.time()
    if now - NETWORK_CACHE["at"] < 15 and (NETWORK_CACHE["data"] or NETWORK_CACHE["error"]):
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
        NETWORK_CACHE.update({"at": now, "data": view, "error": None})
    except Exception as exc:
        NETWORK_CACHE.update({"at": now, "data": NETWORK_CACHE["data"], "error": str(exc)})
    return NETWORK_CACHE["data"], NETWORK_CACHE["error"]


def fetch_pool():
    now = time.time()
    if now - POOL_CACHE["at"] < 12 and (POOL_CACHE["data"] or POOL_CACHE["error"]):
        return POOL_CACHE["data"], POOL_CACHE["error"]
    try:
        request = urllib.request.Request(
            CONFIG["pool_api"],
            headers={"User-Agent": "atveno-miner-dashboard"},
        )
        with urllib.request.urlopen(request, timeout=8) as resp:
            data = json.loads(resp.read().decode())
        POOL_CACHE.update({"at": now, "data": data, "error": None})
    except Exception as exc:
        POOL_CACHE.update({"at": now, "data": POOL_CACHE["data"], "error": str(exc)})
    return POOL_CACHE["data"], POOL_CACHE["error"]


def fetch_blocks():
    now = time.time()
    if now - BLOCK_CACHE["at"] < 8 and (BLOCK_CACHE["data"] is not None or BLOCK_CACHE["error"]):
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
        BLOCK_CACHE.update({"at": now, "data": view, "raw": raw, "error": None})
    except Exception as exc:
        BLOCK_CACHE.update({"at": now, "data": BLOCK_CACHE["data"], "error": str(exc)})
    return BLOCK_CACHE["data"], BLOCK_CACHE["error"]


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
        if not isinstance(item, dict) or item.get("accounting_state") != "Credited":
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
                "credited_at": fresh[-1].get("credited_at"),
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


def collect_once():
    vm = vm_status()
    host = host_stats()
    gpu = gpu_stats()
    pool, pool_error = fetch_pool()
    network, network_error = fetch_network()
    blocks, blocks_error = fetch_blocks()
    rewards = sync_reward_ledger(pool, BLOCK_CACHE.get("raw"))
    guest = None
    error = None
    if BACKEND == "native":
        try:
            guest = native_snapshot()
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

    global MINER_VERSION
    if guest:
        info = (guest.get("status") or {}).get("build_info") if isinstance(guest.get("status"), dict) else None
        if isinstance(info, dict) and info.get("version"):
            MINER_VERSION = str(info["version"])

    if hashrate is not None:
        HISTORY.append({"t": int(time.time()), "hps": round(hashrate)})
        del HISTORY[:-180]

    pool_view = None
    if pool:
        pool_view = {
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

    with LOCK:
        STATE.update(
            {
                "updated_at": time.strftime("%H:%M:%S"),
                "miner_running": running,
                "vm_running": vm == "Running",
                "vm_status": vm,
                "backend": BACKEND,
                "error": error,
                "hashrate_hps": None if hashrate is None else round(hashrate),
                "hashrate_source": source,
                "accepted": accepted,
                "rejected": rejected,
                "invalid": invalid,
                "uptime": uptime,
                "pool_url": CONFIG["pool_url"],
                "wallet": CONFIG["wallet"],
                "miner_version": MINER_VERSION,
                "dashboard_version": DASH_VERSION,
                "dashboard_repo": DASH_REPO,
                "pool": pool_view,
                "pool_error": pool_error,
                "network": network,
                "network_error": network_error,
                "blocks": blocks or [],
                "blocks_error": blocks_error,
                "rewards": rewards,
                "host": {**host, "gpu": gpu},
                "guest": guest_view,
                "log_lines": log_lines,
                "history": list(HISTORY),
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


def miner_name():
    return Path(MINER_BIN).name or "atveno-miner"


def log_dir():
    raw = CONFIG.get("log_dir")
    return Path(raw).expanduser() if raw else Path.home() / "atveno"


def native_running():
    import psutil

    wanted = {miner_name().lower(), miner_name().lower() + ".exe"}
    target = ""
    try:
        target = str(Path(MINER_BIN).resolve()).lower()
    except OSError:
        target = ""
    for proc in psutil.process_iter(["name", "exe"]):
        name = (proc.info.get("name") or "").lower()
        exe = (proc.info.get("exe") or "").lower()
        if (target and exe == target) or name in wanted:
            return proc
    return None


def native_snapshot():
    status = metrics = None
    base = "http://" + CONFIG["status_bind"]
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
    path = log_dir() / "miner.log"
    tail = ""
    if path.is_file():
        data = path.read_bytes()
        tail = data[-16000:].decode("utf-8", "replace")
    return {"running": native_running() is not None, "log": tail, "status": status, "metrics": metrics}


def start_native():
    if native_running():
        return "already_running"
    folder = log_dir()
    folder.mkdir(parents=True, exist_ok=True)
    log_file = open(folder / "miner.log", "ab")
    command = [
        MINER_BIN,
        "--pool-url", CONFIG["pool_url"],
        "--pool-login", CONFIG["login"],
        "--cpu", str(int(CONFIG["threads"])),
        "--status-bind", CONFIG["status_bind"],
    ]
    kwargs = {"stdout": log_file, "stderr": subprocess.STDOUT, "cwd": str(folder), "stdin": subprocess.DEVNULL}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen(command, **kwargs)
    return "started"


def stop_native():
    proc = native_running()
    if not proc:
        return "not_running"
    proc.terminate()
    return "stopped"


def start_guest():
    status = vm_status()
    if BACKEND == "lima" and status != "Running":
        lima(["start", INSTANCE], timeout=180)
        status = vm_status()
    if status != "Running":
        return "vm_off"
    name = shlex.quote(miner_name())
    probe = shell_script(f"pgrep -x {name} >/dev/null && echo RUNNING || echo STOPPED", timeout=15)
    if "RUNNING" in probe.stdout:
        return "already_running"
    command = (
        'mkdir -p "$HOME/atveno" && cd "$HOME/atveno" && '
        f"nohup {shlex.quote(MINER_BIN)} "
        f"--pool-url {shlex.quote(CONFIG['pool_url'])} "
        f"--pool-login {shlex.quote(CONFIG['login'])} "
        f"--cpu {int(CONFIG['threads'])} "
        f"--status-bind {shlex.quote(CONFIG['status_bind'])} "
        "> miner.log 2>&1 & echo STARTED"
    )
    result = shell_script(command, timeout=20)
    if result.returncode != 0 or "STARTED" not in result.stdout:
        raise RuntimeError((result.stderr or result.stdout or "start_failed").strip())
    return "started"


def stop_guest():
    if vm_status() != "Running":
        return "vm_off"
    name = shlex.quote(miner_name())
    result = shell_script(
        f"if pgrep -x {name} >/dev/null; then pkill -x {name}; echo KILLED; else echo STOPPED; fi",
        timeout=15,
    )
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout or "stop_failed").strip())
    return "stopped" if "KILLED" in result.stdout else "not_running"


def apply_settings(pool_url, wallet):
    pool_url = str(pool_url or "").strip()
    wallet = str(wallet or "").strip()
    if not POOL_URL_RE.fullmatch(pool_url):
        return "bad_pool"
    if not WALLET_RE.fullmatch(wallet):
        return "bad_wallet"
    if pool_url == CONFIG.get("pool_url") and wallet == CONFIG.get("wallet"):
        return "saved"
    previous = CONFIG.get("wallet")
    CONFIG["pool_url"] = pool_url
    CONFIG["wallet"] = wallet
    worker = str(CONFIG.get("worker") or "worker")
    CONFIG["login"] = f"{wallet}.{worker}"
    api = str(CONFIG.get("pool_api") or "")
    CONFIG["pool_api"] = re.sub(r"/address/0x[0-9a-fA-F]{40}", "/address/" + wallet, api, count=1)
    target = ROOT / "config.json"
    mode = 0o600
    try:
        mode = os.stat(target).st_mode & 0o777
    except OSError:
        pass
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(CONFIG, ensure_ascii=False, indent=2) + "\n")
    os.chmod(tmp, mode)
    tmp.replace(target)
    POOL_CACHE["at"] = 0
    if wallet != previous:
        global LEDGER
        LEDGER = {"total_wei": None, "seen": [], "rows": []}
        save_ledger()
    return "saved"


def start_miner():
    if BACKEND == "native":
        return start_native()
    return start_guest()


def stop_miner():
    if BACKEND == "native":
        return stop_native()
    return stop_guest()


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
            code = apply_settings(payload.get("pool_url"), payload.get("wallet"))
            if code != "saved":
                self._json(400, {"ok": False, "code": code})
                return
            threading.Thread(target=collect_once, daemon=True).start()
            self._json(200, {"ok": True, "code": code})
            return
        if path != "/api/miner":
            self._json(404, {"error": "没有这个地址"})
            return
        action = payload.get("action")
        try:
            if action == "start":
                code = start_miner()
            elif action == "stop":
                code = stop_miner()
            else:
                self._json(400, {"error": "bad_action"})
                return
        except Exception as exc:
            self._json(500, {"error": str(exc)})
            return
        threading.Thread(target=collect_once, daemon=True).start()
        self._json(200, {"ok": True, "code": code})


def main():
    threading.Thread(target=loop, daemon=True).start()
    server = ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), Handler)
    print(f"ATVENO 监控台 http://{LISTEN_HOST}:{LISTEN_PORT}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
