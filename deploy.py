#!/usr/bin/env python3
"""Unattended setup: VM, official miner, config.json, dashboard, first start, checks.

Called by install.sh / install.ps1. Every step looks at the current state first,
so it can be run again after a failure or a reboot. Existing wallet, pool and
worker settings are never replaced.

Exit codes: 0 done, 1 failed, 2 wallet needed, 3 Windows restart needed.
"""

import hashlib
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"
DATA_DIR = Path.home() / ".local" / "share" / "atveno"
LIMA_DIR = DATA_DIR / "lima"
GUEST_BIN = "/opt/atveno/atveno-miner"
MINER_RELEASE = "https://github.com/atveno/atveno-miner/releases/latest/download"
LIMA_RELEASE = "https://github.com/lima-vm/lima/releases"
DEFAULT_REPORT_URL = "https://atveno.space/miner/api/ingest"
WALLET_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
TOKEN_RE = re.compile(r"^atvm_[0-9a-f]{32,96}$")
WSL_OK_RE = re.compile(r"^Ubuntu(-(2[2-9]|[3-9]\d)\.\d+)?$")
MIN_DRIVER = 580


class SetupError(Exception):
    def __init__(self, message, code=1):
        super().__init__(message)
        self.code = code


def say(text):
    print(f"==> {text}", flush=True)


def env(name):
    return str(os.environ.get(name) or "").strip()


def run(args, check=True, capture=False, timeout=None, **kwargs):
    result = subprocess.run(
        [str(a) for a in args],
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=capture,
        timeout=timeout,
        **kwargs,
    )
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip() if capture else "see the output above"
        raise SetupError(f"command failed ({args[0]} {args[1] if len(args) > 1 else ''}): {detail}")
    return result


def download(url, target):
    run(["curl", "-fL", "--retry", "3", "-sS", "-o", target, url])


def verify_sha256(path, sums_path, name):
    for line in Path(sums_path).read_text().splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*") == name:
            if hashlib.sha256(Path(path).read_bytes()).hexdigest() == parts[0].lower():
                return
            raise SetupError(f"checksum mismatch for {name}")
    raise SetupError(f"no checksum published for {name}")


# ── config.json ──

def load_config():
    """Returns (config, is_new). A config still holding the sample wallet counts as new."""
    if CONFIG_PATH.is_file():
        cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        if WALLET_RE.fullmatch(str(cfg.get("wallet") or "")):
            return cfg, False
    return json.loads((ROOT / "config.example.json").read_text(encoding="utf-8")), True


def save_config(cfg):
    tmp = CONFIG_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(CONFIG_PATH)


def default_worker():
    name = re.sub(r"[^A-Za-z0-9_-]+", "-", socket.gethostname().split(".")[0]).strip("-")
    return name[:48] or "rig01"


def fill_new_config(cfg):
    wallet = env("ATVENO_WALLET")
    if not wallet:
        raise SetupError(
            "a wallet address is needed. Ask the user for their public 0x address (never a "
            "private key or seed phrase), set ATVENO_WALLET and run this again.", 2)
    if not WALLET_RE.fullmatch(wallet):
        raise SetupError("ATVENO_WALLET is not a valid 0x address (0x plus 40 hex digits)", 2)
    worker = env("ATVENO_WORKER") or default_worker()
    if not re.fullmatch(r"[A-Za-z0-9._-]{1,48}", worker):
        raise SetupError("ATVENO_WORKER may only use A-Z a-z 0-9 . _ - (48 characters at most)")
    cores = os.cpu_count() or 4
    cfg.update({
        "lima_home": "",
        "wallet": wallet,
        "worker": worker,
        "login": f"{wallet}.{worker}",
        "threads": max(1, cores - 2),
        "pool_api": f"https://k7pool.com/api/v1/address/{wallet}/overview",
    })
    if env("ATVENO_POOL_URL"):
        cfg["pool_url"] = env("ATVENO_POOL_URL")
    if env("ATVENO_LISTEN"):
        cfg["listen"] = env("ATVENO_LISTEN")


def apply_token(cfg):
    token = env("ATVENO_TOKEN")
    if not token:
        return
    if not TOKEN_RE.fullmatch(token):
        raise SetupError("ATVENO_TOKEN is malformed. Copy the prompt from the setup guide again.")
    url = env("ATVENO_REPORT_URL") or DEFAULT_REPORT_URL
    # A null body is refused with 400 after the token check, so nothing is stored.
    req = urllib.request.Request(url, data=b"null", method="POST", headers={
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}",
        "User-Agent": "atveno-miner-dashboard/setup",
    })
    try:
        urllib.request.urlopen(req, timeout=15).close()
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise SetupError("the ingest token was rejected. It may have been rotated: copy the prompt again.")
    except OSError as exc:
        say(f"Could not check the token now ({exc}). Continuing.")
    cfg["cloud_report_url"] = url
    cfg["cloud_ingest_token"] = token


# ── macOS: Lima ──

def ensure_lima():
    found = shutil.which("limactl")
    if found:
        version = run([found, "--version"], capture=True).stdout
        match = re.search(r"(\d+)\.\d+", version)
        if match and int(match.group(1)) >= 2:
            return found
    binary = LIMA_DIR / "bin" / "limactl"
    if not binary.is_file():
        say("Installing Lima")
        latest = run(
            ["curl", "-fsSLI", "-o", "/dev/null", "-w", "%{url_effective}", f"{LIMA_RELEASE}/latest"],
            capture=True,
        ).stdout.strip()
        tag = latest.rsplit("/", 1)[-1]
        if not re.fullmatch(r"v\d+\.\d+\.\d+", tag):
            raise SetupError("could not find the latest Lima release")
        arch = "arm64" if platform.machine() == "arm64" else "x86_64"
        name = f"lima-{tag[1:]}-Darwin-{arch}.tar.gz"
        with tempfile.TemporaryDirectory() as tmp:
            base = f"{LIMA_RELEASE}/download/{tag}"
            download(f"{base}/{name}", Path(tmp) / name)
            download(f"{base}/SHA256SUMS", Path(tmp) / "SHA256SUMS")
            verify_sha256(Path(tmp) / name, Path(tmp) / "SHA256SUMS", name)
            LIMA_DIR.mkdir(parents=True, exist_ok=True)
            with tarfile.open(Path(tmp) / name) as archive:
                archive.extractall(LIMA_DIR)
    os.environ["PATH"] = f"{binary.parent}{os.pathsep}{os.environ.get('PATH', '')}"
    return str(binary)


def setup_lima(cfg):
    if int(platform.mac_ver()[0].split(".")[0]) < 13:
        raise SetupError("macOS 13 or newer is required for the virtual machine")
    apple_silicon = platform.machine() == "arm64"
    if apple_silicon and run(["arch", "-x86_64", "/usr/bin/true"], check=False, capture=True).returncode != 0:
        say("Installing Rosetta")
        run(["softwareupdate", "--install-rosetta", "--agree-to-license"])
    limactl = ensure_lima()
    if cfg.get("lima_home"):
        os.environ["LIMA_HOME"] = str(cfg["lima_home"])
    name = cfg.get("instance") or "atveno"

    def status():
        result = run([limactl, "list", name, "--format", "{{.Status}}"], check=False, capture=True)
        return result.stdout.strip() if result.returncode == 0 else ""

    if not status():
        say(f"Creating the virtual machine '{name}' (downloads an Ubuntu image, several hundred MB)")
        cores = os.cpu_count() or 4
        command = [
            limactl, "create", "--tty=false", f"--name={name}", "--vm-type=vz", "--plain",
            f"--cpus={max(1, cores - 2)}", "--memory=4", "--disk=10",
        ]
        if apple_silicon:
            command.append("--rosetta")
        run(command + ["template:ubuntu-24.04"])
    if status() != "Running":
        say("Starting the virtual machine")
        run([limactl, "start", "--tty=false", "--timeout=20m", name])
    say("Installing the official miner in the virtual machine")
    target = cfg.get("miner_bin") or GUEST_BIN
    with open(ROOT / "scripts" / "provision-miner.sh", encoding="utf-8") as script:
        run([limactl, "shell", "--workdir", "/", name, "sudo", "bash", "-s", "--", target], stdin=script)


# ── Windows: WSL 2 ──

def wsl(distro, *args, **kwargs):
    return run(["wsl.exe", "-d", distro, "-u", "root", "--", *args], **kwargs)


def wsl_ready(distro):
    try:
        result = wsl(distro, "echo", "READY", check=False, capture=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and "READY" in result.stdout


def wsl_distros():
    try:
        result = run(["wsl.exe", "-l", "-q"], check=False, capture=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if result.returncode != 0:
        return []
    return [line.strip() for line in result.stdout.replace("\x00", "").splitlines() if line.strip()]


def setup_wsl(cfg, is_new):
    os.environ["WSL_UTF8"] = "1"
    distro = str(cfg.get("wsl_distro") or "Ubuntu")
    if is_new:
        usable = [d for d in wsl_distros() if WSL_OK_RE.fullmatch(d)]
        distro = usable[0] if usable else "Ubuntu-24.04"
    if not wsl_ready(distro):
        say("Installing WSL 2 and Ubuntu. Approve the Windows administrator prompt.")
        run([
            "powershell.exe", "-NoProfile", "-Command",
            "$p = Start-Process wsl.exe -Verb RunAs -Wait -PassThru -ArgumentList "
            f"'--install -d {distro} --no-launch'; exit $p.ExitCode",
        ], check=False)
        if not wsl_ready(distro):
            # Older WSL packages register the distro through its own launcher.
            launcher = shutil.which(distro.lower().replace("-", "").replace(".", "") + ".exe")
            if launcher:
                run([launcher, "install", "--root"], check=False)
        if not wsl_ready(distro):
            raise SetupError(
                "WSL is not ready yet. Restart Windows, then run the same command again. If this "
                "message comes back after a restart, turn on virtualization (VT-x / AMD-V / SVM) in "
                "the BIOS and check 'wsl --status'.", 3)
    cfg["wsl_distro"] = distro
    if "WSL2" not in wsl(distro, "uname", "-r", capture=True).stdout:
        raise SetupError(f"{distro} runs on WSL 1. Convert it with: wsl --set-version {distro} 2")
    say("Installing the official miner in WSL")
    script = (ROOT / "scripts" / "provision-miner.sh").as_posix()
    guest_path = wsl(distro, "wslpath", "-a", script, capture=True).stdout.strip()
    wsl(distro, "bash", guest_path, cfg.get("miner_bin") or GUEST_BIN)


# ── Linux: same machine ──

def setup_native(cfg, is_new):
    target = Path(str(cfg.get("miner_bin") or "")).expanduser()
    if not is_new and target.is_file():
        return
    if sys.platform != "linux" or platform.machine() not in ("x86_64", "AMD64"):
        raise SetupError("the official miner needs Linux x86-64")
    target = DATA_DIR / "atveno-miner"
    if not target.is_file():
        say("Installing the official miner")
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
            binary = Path(tmp) / "atveno-miner"
            download(f"{MINER_RELEASE}/atveno-miner", binary)
            download(f"{MINER_RELEASE}/SHA256SUMS", Path(tmp) / "SHA256SUMS")
            verify_sha256(binary, Path(tmp) / "SHA256SUMS", "atveno-miner")
            binary.chmod(0o755)
            run([binary, "--version"])
            binary.replace(target)
    cfg["miner_bin"] = str(target)


def check_nvidia(cfg):
    """An outdated driver would make automatic GPU mode fail, so fall back to the CPU."""
    try:
        result = run(["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"],
                     check=False, capture=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return
    match = re.match(r"\s*(\d+)\.", result.stdout or "")
    if result.returncode == 0 and match and int(match.group(1)) < MIN_DRIVER:
        cfg["device_mode"] = "cpu"
        say(f"NVIDIA driver {match.group(1)} is older than {MIN_DRIVER}: mining on the CPU for now. "
            "Update the driver, then choose Auto in the dashboard settings.")


# ── Dashboard ──

def stop_dashboard():
    import psutil

    server = ROOT / "server.py"
    for proc in psutil.process_iter(["pid", "cmdline"]):
        if proc.pid == os.getpid():
            continue
        try:
            args = [a for a in (proc.info["cmdline"] or [])[1:] if Path(a).name == "server.py"]
            if not args or (Path(proc.cwd()) / args[0]).resolve() != server:
                continue
            say("Restarting the dashboard (the miner keeps running)")
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except psutil.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        except (psutil.Error, OSError):
            continue


def start_dashboard(cfg):
    host, port = str(cfg["listen"]).rsplit(":", 1)
    with socket.socket() as probe:
        probe.settimeout(1)
        if probe.connect_ex((host, int(port))) == 0:
            raise SetupError(f"port {port} is used by another program. Change \"listen\" in config.json.")
    child_env = {k: v for k, v in os.environ.items() if not k.startswith("ATVENO_")}
    kwargs = {"cwd": str(ROOT), "stdin": subprocess.DEVNULL, "env": child_env}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    else:
        kwargs["start_new_session"] = True
    log_path = ROOT / "dashboard.log"
    with open(log_path, "ab") as log:
        subprocess.Popen([sys.executable, "-B", str(ROOT / "server.py")], stdout=log, stderr=log, **kwargs)
    base = f"http://{host}:{port}"
    for _ in range(60):
        try:
            api(base, "/api/snapshot")
            return base
        except OSError:
            time.sleep(0.5)
    raise SetupError(f"the dashboard did not start. See {log_path}")


def api(base, path, payload=None, timeout=10):
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(base + path, data=data, headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def wait_until_healthy(base, want_miner, want_cloud):
    """The miner has to stay up for several polls: a bad setting makes it exit right away."""
    streak, snap = 0, {}
    deadline = time.time() + 120
    while time.time() < deadline:
        time.sleep(3)
        try:
            snap = api(base, "/api/snapshot")
        except OSError:
            continue
        streak = streak + 1 if snap.get("miner_running") else 0
        cloud_ok = bool((snap.get("cloud_report") or {}).get("ok"))
        if (streak >= 5 or not want_miner) and (cloud_ok or not want_cloud):
            return snap, True
    return snap, False


def main():
    if sys.platform == "darwin" and os.geteuid() == 0:
        raise SetupError("do not run this with sudo")
    cfg, is_new = load_config()
    if is_new:
        fill_new_config(cfg)
    else:
        say("Found an existing config.json: keeping its wallet, pool and worker")
        wanted = env("ATVENO_WALLET")
        if wanted and wanted.lower() != str(cfg["wallet"]).lower():
            say(f"Note: config.json pays to {cfg['wallet']}, not to the address in the prompt. "
                "Change it in the dashboard settings if that is wrong.")
    apply_token(cfg)

    # An engine from engines/ brings its own miner; only the reporting is set up then.
    custom_engine = str(cfg.get("engine") or "default") != "default"
    if custom_engine:
        say("A custom engine is selected: leaving the miner alone")
    else:
        backend = str(cfg.get("backend") or "").strip().lower()
        if backend not in ("lima", "wsl", "native"):
            backend = {"darwin": "lima", "win32": "wsl"}.get(sys.platform, "native")
        if backend == "lima":
            setup_lima(cfg)
        elif backend == "wsl":
            setup_wsl(cfg, is_new)
        else:
            setup_native(cfg, is_new)
        if is_new and backend != "lima":
            check_nvidia(cfg)

    stop_dashboard()
    save_config(cfg)
    say("Starting the dashboard")
    base = start_dashboard(cfg)
    if not custom_engine:
        say("Starting the miner")
        try:
            code = api(base, "/api/miner", {"action": "start"}, timeout=240).get("code")
        except urllib.error.HTTPError as exc:
            code = exc.read().decode("utf-8", "replace")
        if code not in ("started", "already_running"):
            raise SetupError(f"the miner did not start: {code}")
    want_cloud = bool(cfg.get("cloud_ingest_token") and cfg.get("cloud_report_url"))
    say("Checking (up to two minutes)")
    snap, healthy = wait_until_healthy(base, not custom_engine, want_cloud)

    cloud = snap.get("cloud_report") or {}
    print(json.dumps({
        "ok": healthy,
        "dashboard": base,
        "miner_running": snap.get("miner_running"),
        "miner_version": snap.get("miner_version"),
        "hashrate_hps": snap.get("hashrate_hps"),
        "wallet": cfg.get("wallet"),
        "worker": cfg.get("worker"),
        "pool_url": cfg.get("pool_url"),
        "cloud_report_ok": cloud.get("ok") if want_cloud else "not configured",
        "cloud_report_error": cloud.get("error"),
        "error": snap.get("error"),
    }, ensure_ascii=False, indent=2))
    if not healthy:
        print("\n".join(snap.get("log_lines") or []))
        raise SetupError("the setup finished, but the checks above did not all pass")
    say(f"Done. Dashboard: {base}")


if __name__ == "__main__":
    try:
        main()
    except SetupError as exc:
        print(f"Error: {exc}", file=sys.stderr, flush=True)
        sys.exit(exc.code)
