# ATVENO 矿机监控台

在本机浏览器里看 ATVENO 矿工：算力、矿池余额、矿池爆块，以及 CPU、GPU 和内存。启动和关闭只控制矿工进程。页面可以在中文和英文之间切换。

服务只监听 `127.0.0.1`。这是个人监控台，不是 ATVENO 官方产品。

![控制台](docs/console.png)

矿池打出新块时，官方标志会作为代币从页面里飞出，右上角带上块高。

![爆块](docs/burst.png)

爆块列表只露出最近 5 条，更早的用列表右侧滚动条查看。矿工最近输出在页面最下方，点击标题即可展开或收起。

![爆块列表和日志](docs/blocks.png)

## 准备

- macOS，并用 [Lima](https://lima-vm.io/) 在虚拟机里跑官方 Linux 版 `atveno-miner`。官方客户端不能直接在 macOS 上跑。矿工安装见 <https://docs.atveno.ai/zh/nodes/atveno-miner>。
- Python 3.9 或更新版本，以及 `psutil`。
- 命令行里能找到 `limactl`。
- 矿池地址和自己的钱包。示例配置用的是 [K7Pool](https://k7pool.com)。

Apple GPU 的数字来自 `ioreg`，表示这台 Mac 的显卡有多忙。这条路径用 CPU 挖矿。

## 运行

```bash
python3 -m pip install -r requirements.txt
cp config.example.json config.json
# 编辑 config.json：Lima 目录、虚拟机名字、钱包、矿池
python3 server.py
```

打开 <http://127.0.0.1:8765>。

`config.json` 已被 git 忽略。钱包和本机路径只放在这个本地文件里，不要提交。

## 页面上的数据

- 算力来自矿工日志；如果启动时带了 `--status-bind`，则优先用矿工状态口。
- 可支付 ATV 和 24 小时份额来自 `pool_api`。
- 爆块来自 `blocks_api`。每一行链到 [Atveno Scan](https://scan.atveno.ai/) 上的对应区块。这些是矿池打出的块，不能当成你的矿机单独爆块的证明。
- 启动和关闭作用于 `config.json` 里的那台 Lima 虚拟机。关闭矿工不会关掉虚拟机。虚拟机没开时，启动会先把它打开，再启动矿工。
- 左侧有[算力先锋计划](https://atveno.ai/pioneer/apply)、区块浏览器、[水龙头](https://faucet.atveno.ai/)、[Discord](https://discord.com/channels/1547500178808770580/1574413303298400407) 和 [Telegram](https://t.me/atveno_labs)。
- 语言和日志的展开状态记在这个浏览器里。

## 配置

| 字段 | 含义 |
| --- | --- |
| `lima_home` | 传给 `limactl` 的 `LIMA_HOME` |
| `instance` | Lima 虚拟机名字 |
| `pool_url` | 交给矿工的 Stratum 地址 |
| `login` | 矿池登录名，通常是 `钱包.矿机名` |
| `wallet` | 页面上显示、并用来打开矿池的地址 |
| `worker` | 页面上的矿机名 |
| `threads` | 传给 `--cpu` 的线程数 |
| `status_bind` | 虚拟机里的矿工状态地址，例如 `127.0.0.1:4060` |
| `pool_api` | 该钱包的矿池概览 JSON |
| `blocks_api` | 矿池爆块列表 JSON |
| `listen` | 监控台监听地址。请保持在本机。 |

---

# ATVENO miner dashboard

A local page for watching an [ATVENO](https://atveno.ai) miner. It shows hashrate, pool balance, recent pool blocks, and CPU, GPU, and memory use. Start and stop control the miner process only. The page speaks Chinese and English.

The server listens on `127.0.0.1` only. This is a personal monitor, not an official ATVENO product.

The screenshots above are the same console: the main view, the logo tokens that fly out when the pool finds a block, and the block list with the miner log folded at the bottom.

## What you need

- macOS, with [Lima](https://lima-vm.io/) running the official Linux `atveno-miner` inside a VM. The official client does not run on macOS by itself. Miner setup is documented at <https://docs.atveno.ai/nodes/atveno-miner>.
- Python 3.9 or newer, and `psutil`.
- `limactl` on your `PATH`.
- A pool URL and your own wallet. The example config uses [K7Pool](https://k7pool.com).

Apple GPU figures come from `ioreg`. They show how busy the Mac GPU is. This setup mines with the CPU.

## Run

```bash
python3 -m pip install -r requirements.txt
cp config.example.json config.json
# edit config.json: Lima directory, instance name, wallet, pool
python3 server.py
```

Open <http://127.0.0.1:8765>.

`config.json` is ignored by git. Keep your wallet and machine paths in that local file only.

## What the page does

- Hashrate comes from the miner log, or from the miner status port when the process was started with `--status-bind`.
- Payable ATV and the 24-hour share count come from `pool_api`.
- Pool blocks come from `blocks_api`. Five rows stay on screen; older rows are on the list scrollbar. Each row links to that block on [Atveno Scan](https://scan.atveno.ai/). These are blocks the pool found, not a personal proof that your worker found the block.
- A new pool block throws the ATVENO mark across the page as tokens.
- The miner log sits at the bottom and can be folded. Start and stop talk to the Lima instance named in `config.json`. Stop does not shut down the virtual machine.
- The left rail links to the [Compute Pioneer application](https://atveno.ai/pioneer/apply), the explorer, the [faucet](https://faucet.atveno.ai/), the [Discord channel](https://discord.com/channels/1547500178808770580/1574413303298400407), and [Telegram](https://t.me/atveno_labs).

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
