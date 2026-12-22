<p align="right">
  <a href="./README.md"><img alt="English" src="https://img.shields.io/badge/English-e8b84a?style=for-the-badge&labelColor=1b2838"></a>
  <a href="./README.zh-CN.md"><img alt="中文" src="https://img.shields.io/badge/中文-314154?style=for-the-badge&labelColor=1b2838"></a>
</p>

# ATVENO miner dashboard

A local page for an [ATVENO](https://atveno.ai) miner on macOS, Windows, or Linux. It shows hashrate, the ATV credited to this miner, the pool's miners and hashrate, pool blocks, and CPU, GPU, and memory. It supports Pool and SOLO mining modes, automatic NVIDIA GPU / CPU switching, and links directly to the public cloud leaderboard at [atveno.space/miner](https://atveno.space/miner/). Start and stop control the miner only. Start stays disabled while the miner is already running. The page speaks Chinese and English.

The server listens on `127.0.0.1` only. This is a personal monitor, not an official ATVENO product.

![Dashboard](docs/dashboard.png)

When the pool finds a block, the ATVENO mark flies out as tokens.

![Pool block](docs/burst.png)

The underlined credited total opens the ATV this miner received. Blocks credited together share one row, and the amount is their sum, not the full pool-block reward.

![Credits](docs/ledger.png)

## One-command install

Sign in at [atveno.space/miner](https://atveno.space/miner/), open **Setup Guide** and send the prompt to an AI agent that can run commands on your computer. You can also run it yourself. The script installs the virtual machine (Lima on macOS, WSL 2 on Windows, none on Linux), the official miner and a Python environment, writes `config.json`, then starts the dashboard and the miner.

macOS / Linux:

```bash
curl -fsSL https://raw.githubusercontent.com/gdkiddd/atveno-miner-dashboard/main/install.sh -o /tmp/atveno-install.sh
ATVENO_WALLET=0xYOUR_WALLET bash /tmp/atveno-install.sh
```

Windows (PowerShell):

```powershell
$env:ATVENO_WALLET='0xYOUR_WALLET'
irm https://raw.githubusercontent.com/gdkiddd/atveno-miner-dashboard/main/install.ps1 -OutFile "$env:TEMP\atveno-install.ps1"
powershell -NoProfile -ExecutionPolicy Bypass -File "$env:TEMP\atveno-install.ps1"
```

Optional variables: `ATVENO_WORKER` (miner name), `ATVENO_TOKEN` (cloud ingest token), `ATVENO_POOL_URL`, `ATVENO_DIR` (install directory). It can be run again and never replaces an existing wallet, pool or miner name. On Windows, installing WSL for the first time needs an administrator approval and may need a restart before you run it again.

## What you need

The published miner is a Linux binary: <https://github.com/atveno/atveno-miner/releases>. Setup notes: <https://docs.atveno.ai/nodes/atveno-miner>.

- macOS: the binary does not run on macOS itself. Leave `"backend": ""` (defaults to `lima`) and run the miner inside a [Lima](https://lima-vm.io/) virtual machine. `limactl` must be on your `PATH`. `lima_home` is the `LIMA_HOME` directory.
- Windows: leaving `"backend": ""` defaults to `"wsl"`. Install that same Linux binary inside WSL 2. `wsl_distro` is the distro name (`Ubuntu` if you leave it out). `miner_bin` is the path inside that distro.
- Linux / same machine: leaving `"backend": ""` on Linux defaults to `"native"` and points `miner_bin` at the local executable (also usable on Windows with a native executable). There is no virtual-machine meter in this mode.
- Automatic NVIDIA GPU mining: `device_mode` defaults to `"auto"`. On Linux or Windows (WSL 2), when `nvidia-smi` detects an NVIDIA GPU, the dashboard launches the official miner without `--cpu` so it mines on NVIDIA GPU automatically (optional `gpu_devices` such as `0,1`). Without an NVIDIA GPU or on macOS, it automatically passes `--cpu`. You can also switch between `Auto`, `NVIDIA GPU`, and `CPU` in the settings modal.

Also install Python 3.9 or newer and `psutil`. Apple GPU numbers come from `ioreg`. NVIDIA numbers come from `nvidia-smi` when that command exists.

## Run

On macOS or Linux, you can use the launcher script, which creates `config.json` from `config.example.json` if missing, installs `requirements.txt` if needed, starts the server, and opens the browser:

```bash
./start.sh        # foreground (Ctrl+C to stop)
./start.sh --bg   # background
```

Or run manually:

```bash
python3 -m pip install -r requirements.txt
cp config.example.json config.json
# edit config.json: backend, wallet, pool, and the Mac or Windows fields above
python3 server.py
```

On Windows, `py -3 server.py` is the same thing if `python3` is not on your `PATH`.

Open <http://127.0.0.1:8765>.

`config.json` and local cache files (`miner-rewards.json`, `hashrate-24h.json`, `miners-index.json`) are ignored by git. Keep your wallet and machine paths in `config.json` only.

## What the page does

- Hashrate comes from the miner log, or from `--status-bind` when the miner was started with it. While the miner is not running the figure is left blank and shown grey, so the last line in the log is never reported as live hashrate. The chart also tracks your local 24-hour peak and 24-hour average hashrate.
- Payable ATV and the 24-hour share count come from `pool_api`. The underlined credited total opens this miner's own credits. The pool does not publish a per-block split, so a row is the ATV added to this miner while those blocks were credited. The height column only fills in blocks the pool has already confirmed; credits that match no block show as unattributed. Recording starts when this dashboard is open.
- The pool-block animation only plays when this miner itself is credited for a block. Blocks found by other pool miners update the list without the animation.
- The pool row reads the public pool overview: online miners, online rigs, total hashrate, the 24-hour average, and ingress status. The line under it shows block height, how long ago the latest block was found, the fee, the payout scheme, and the node count. The pool does not publish its own uptime.
- Pool blocks come from `blocks_api`. Five rows stay on screen; older rows sit on the list scrollbar. Each row opens that block on [Atveno Scan](https://scan.atveno.ai/). These are blocks the pool found, and the amount there is the full block reward.
- **Pool & SOLO modes**: Switch between Pool mode and SOLO mode in settings. In SOLO mode you can set a dedicated `solo_url` and optional `solo_login_prefix` (such as `solo:`). The dashboard reads your wallet's on-chain balance, mined blocks, network difficulty, and estimated time-to-find directly from the Atveno RPC (`rpc_url`).
- **Cloud leaderboard & read-only dashboard**: The **Miners** button in the sidebar opens the public leaderboard at [atveno.space/miner](https://atveno.space/miner/). Users can register an account on the site to view their own miner's real-time read-only telemetry by adding `cloud_report_url` and `cloud_ingest_token` to `config.json`.
- **Multi-worker control**: When multiple workers are configured, each worker can be started or stopped individually while the overview aggregates total hashrate and shares.
- The gear at the lower left stays pinned as you scroll or resize, and saves the mining mode, pool or SOLO URL, mining wallet, miner name, and thread count into the local `config.json`. While the miner is running the button reads "Save & restart" and applies the new settings by restarting it. Start cannot be pressed while that miner is running.
- The lower left also shows the miner version, this dashboard's version, and the GitHub repository.
- The miner log is at the bottom and can be folded.
- Stop does not shut down the Lima VM or the WSL distro.
- The left rail links to the [Compute Pioneer application](https://atveno.ai/pioneer/apply), the explorer, the [faucet](https://faucet.atveno.ai/), the [Discord channel](https://discord.com/channels/1547500178808770580/1574413303298400407), and [Telegram](https://t.me/atveno_labs).

## Config fields

| Field | Meaning |
| --- | --- |
| `backend` | `lima` on macOS, `wsl` on Windows, or `native` on the same machine. Empty follows the operating system. |
| `lima_home` | `LIMA_HOME` for `limactl` |
| `instance` | Lima instance name |
| `wsl_distro` | WSL distro name |
| `miner_bin` | Miner path inside the VM, inside WSL, or on this machine |
| `log_dir` | Log folder for `native` only. The default is your home `atveno` directory. |
| `mining_mode` | `pool` (default) or `solo` |
| `pool_url` | Stratum URL passed to the miner in Pool mode |
| `solo_url` | Stratum URL passed to the miner in SOLO mode |
| `solo_login_prefix` | Optional prefix prepended to the login in SOLO mode (e.g. `solo:`) |
| `rpc_url` | Optional Atveno JSON-RPC endpoint for SOLO stats (defaults to `https://rpc-testnet.atveno.ai`) |
| `cloud_report_url` | Optional read-only cloud ingest URL (e.g. `https://atveno.space/miner/api/ingest`) |
| `cloud_ingest_token` | Optional personal ingest token from the cloud dashboard setup guide (keep private) |
| `login` | Pool login, usually `wallet.worker` |
| `wallet` | Address shown on the page |
| `worker` | Worker name shown on the page |
| `device_mode` | Mining device: `auto` (default, uses NVIDIA GPU on Linux/WSL when detected, else CPU), `gpu` (omits `--cpu`), or `cpu` (passes `--cpu`) |
| `gpu_devices` | Optional GPU index list passed to `--gpu-devices` in GPU mode (e.g. `0` or `0,1`). Empty uses all NVIDIA GPUs. |
| `threads` | Value passed to `--cpu` in CPU mode |
| `status_bind` | Miner status address, for example `127.0.0.1:4060` |
| `pool_api` | Pool overview JSON for that wallet |
| `blocks_api` | Pool block list JSON |
| `listen` | Dashboard bind address. Keep this on localhost. |
