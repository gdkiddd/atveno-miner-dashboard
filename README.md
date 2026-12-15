<p align="right">
  <a href="./README.md"><img alt="English" src="https://img.shields.io/badge/English-e8b84a?style=for-the-badge&labelColor=1b2838"></a>
  <a href="./README.zh-CN.md"><img alt="中文" src="https://img.shields.io/badge/中文-314154?style=for-the-badge&labelColor=1b2838"></a>
</p>

# ATVENO miner dashboard

A local page for an [ATVENO](https://atveno.ai) miner on macOS or Windows. It shows hashrate, the ATV credited to this miner, the pool's miners and hashrate, pool blocks, and CPU, GPU, and memory. Start and stop control the miner only. Start stays disabled while the miner is already running. The page speaks Chinese and English.

The server listens on `127.0.0.1` only. This is a personal monitor, not an official ATVENO product.

![Dashboard](docs/dashboard.png)

When the pool finds a block, the ATVENO mark flies out as tokens.

![Pool block](docs/burst.png)

The underlined credited total opens the ATV this miner received. Blocks credited together share one row, and the amount is their sum, not the full pool-block reward.

![Credits](docs/ledger.png)

## What you need

The published miner is a Linux binary: <https://github.com/atveno/atveno-miner/releases>. Setup notes: <https://docs.atveno.ai/nodes/atveno-miner>.

- macOS: the binary does not run on macOS itself. Keep `"backend": "lima"` and run the miner inside a [Lima](https://lima-vm.io/) virtual machine. `limactl` must be on your `PATH`. `lima_home` is the `LIMA_HOME` directory.
- Windows: the dashboard defaults to `"backend": "wsl"`. Install that same Linux binary inside WSL. `wsl_distro` is the distro name (`Ubuntu` if you leave it out). `miner_bin` is the path inside that distro.
- Same machine: set `"backend": "native"` and point `miner_bin` at the executable next to this dashboard. Use this on Linux, or on Windows if you have a native executable. There is no virtual-machine meter in this mode.

Also install Python 3.9 or newer and `psutil`. Apple GPU numbers come from `ioreg`. NVIDIA numbers come from `nvidia-smi` when that command exists.

## Run

```bash
python3 -m pip install -r requirements.txt
cp config.example.json config.json
# edit config.json: backend, wallet, pool, and the Mac or Windows fields above
python3 server.py
```

On Windows, `py -3 server.py` is the same thing if `python3` is not on your `PATH`.

Open <http://127.0.0.1:8765>.

`config.json` is ignored by git. Keep your wallet and machine paths in that local file only.

## What the page does

- Hashrate comes from the miner log, or from `--status-bind` when the miner was started with it. While the miner is not running the figure is left blank and shown grey, so the last line in the log is never reported as live hashrate. The chart also tracks your local 24-hour peak and 24-hour average hashrate.
- Payable ATV and the 24-hour share count come from `pool_api`. The underlined credited total opens this miner's own credits. The pool does not publish a per-block split, so a row is the ATV added to this miner while those blocks were credited. The height column only fills in blocks the pool has already confirmed; credits that match no block show as unattributed. Recording starts when this dashboard is open.
- The pool-block animation only plays when this miner itself is credited for a block. Blocks found by other pool miners update the list without the animation.
- The pool row reads the public pool overview: online miners, online rigs, total hashrate, the 24-hour average, and ingress status. The line under it shows block height, how long ago the latest block was found, the fee, the payout scheme, and the node count. The pool does not publish its own uptime.
- Pool blocks come from `blocks_api`. Five rows stay on screen; older rows sit on the list scrollbar. Each row opens that block on [Atveno Scan](https://scan.atveno.ai/). These are blocks the pool found, and the amount there is the full block reward.
- The gear at the lower left stays pinned as you scroll or resize, and saves the pool URL, mining wallet, miner name, and thread count into the local `config.json`. While the miner is running the button reads "Save & restart" and applies the new settings by restarting it. Start cannot be pressed while that miner is running.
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
| `pool_url` | Stratum URL passed to the miner |
| `login` | Pool login, usually `wallet.worker` |
| `wallet` | Address shown on the page |
| `worker` | Worker name shown on the page |
| `threads` | Value passed to `--cpu` |
| `status_bind` | Miner status address, for example `127.0.0.1:4060` |
| `pool_api` | Pool overview JSON for that wallet |
| `blocks_api` | Pool block list JSON |
| `listen` | Dashboard bind address. Keep this on localhost. |
