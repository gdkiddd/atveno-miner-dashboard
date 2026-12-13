# ATVENO miner dashboard

A local page for watching an [ATVENO](https://atveno.ai) miner. It shows hashrate, pool balance, recent pool blocks, and CPU, GPU, and memory use. The start and stop buttons control the miner process. The page speaks Chinese and English.

The server listens on `127.0.0.1` only. It is a personal monitor, not an official ATVENO product.

## What you need

- macOS, with [Lima](https://lima-vm.io/) running the official Linux `atveno-miner` inside a VM. The official client does not run on macOS by itself. Miner setup is documented at <https://docs.atveno.ai/nodes/atveno-miner>.
- Python 3.9 or newer, and `psutil`.
- `limactl` on your `PATH`.
- A pool URL and wallet. The example config uses [K7Pool](https://k7pool.com).

Apple GPU figures come from `ioreg`. They show how busy the Mac GPU is. This setup mines with the CPU.

## Run

```bash
python3 -m pip install -r requirements.txt
cp config.example.json config.json
# edit config.json: Lima directory, instance name, wallet, pool
python3 server.py
```

Open <http://127.0.0.1:8765>.

`config.json` is ignored by git. Put your wallet and machine paths only in that local file.

## What the page does

- Hashrate comes from the miner log, or from the miner status port when the process was started with `--status-bind`.
- Payable ATV and the 24-hour share count come from the pool overview URL in `pool_api`.
- Pool blocks come from `blocks_api`. Each new block plays a short flash and is added to the list. A row links to that block on [Atveno Scan](https://scan.atveno.ai/). These are blocks the pool found, not a personal proof that your worker found the block.
- Start and stop talk to the Lima instance named in `config.json`. Stop does not shut down the virtual machine. If the VM is off, start brings it up and then starts the miner.
- The left rail links to the [Compute Pioneer application](https://atveno.ai/pioneer/apply), the explorer, the [faucet](https://faucet.atveno.ai/), the [Discord channel](https://discord.com/channels/1547500178808770580/1574413303298400407), and [Telegram](https://t.me/atveno_labs).
- The language switch is remembered in this browser.

## Config fields

| Field | Meaning |
| --- | --- |
| `lima_home` | `LIMA_HOME` for `limactl` |
| `instance` | Lima instance name |
| `pool_url` | Stratum URL passed to the miner |
| `login` | Pool login, usually `wallet.worker` |
| `wallet` | Address shown on the page and used in pool links |
| `worker` | Worker name shown on the page |
| `threads` | Value passed to `--cpu` |
| `status_bind` | Miner status address inside the VM, for example `127.0.0.1:4060` |
| `pool_api` | Pool overview JSON for that wallet |
| `blocks_api` | Pool block list JSON |
| `listen` | Dashboard bind address. Keep this on localhost. |
