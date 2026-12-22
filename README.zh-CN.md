<p align="right">
  <a href="./README.md"><img alt="English" src="https://img.shields.io/badge/English-314154?style=for-the-badge&labelColor=1b2838"></a>
  <a href="./README.zh-CN.md"><img alt="中文" src="https://img.shields.io/badge/中文-e8b84a?style=for-the-badge&labelColor=1b2838"></a>
</p>

# ATVENO 矿机监控台

在 macOS、Windows 或 Linux 上用浏览器看 [ATVENO](https://atveno.ai) 矿工。页面有算力、这台矿机入账的 ATV、矿池的矿工和算力、矿池爆块，以及 CPU、GPU 和内存；支持矿池（Pool）与 SOLO 两种挖矿模式切换，以及自动识别 NVIDIA GPU / CPU 挖矿；左侧栏直达云端全网矿工排名 [atveno.space/miner](https://atveno.space/miner/)。启动和关闭只控制矿工。矿工已经在跑时，启动按钮不可按。页面可以切换中文和英文。

服务只监听 `127.0.0.1`。这是个人监控台，不是 ATVENO 官方产品。

![监控台](docs/dashboard.png)

矿池打出新块时，官方标志会作为代币飞出。

![矿池爆块](docs/burst.png)

带下划线的累计入账打开这台矿机自己拿到的 ATV。同一时间入账的多块合成一行，数量是合计，不是矿池整块奖励。

![入账](docs/ledger.png)

## 一键安装

登录 [atveno.space/miner](https://atveno.space/miner/)，打开「接入指南」，把提示词发给能操作你电脑的 AI。也可以自己运行，脚本会安装虚拟机（macOS 用 Lima，Windows 用 WSL 2，Linux 不需要）、官方矿工和 Python 环境，写好 `config.json`，然后启动监控台和矿工。

macOS / Linux：

```bash
curl -fsSL https://raw.githubusercontent.com/gdkiddd/atveno-miner-dashboard/main/install.sh -o /tmp/atveno-install.sh
ATVENO_WALLET=0xYOUR_WALLET bash /tmp/atveno-install.sh
```

Windows（PowerShell）：

```powershell
$env:ATVENO_WALLET='0xYOUR_WALLET'
irm https://raw.githubusercontent.com/gdkiddd/atveno-miner-dashboard/main/install.ps1 -OutFile "$env:TEMP\atveno-install.ps1"
powershell -NoProfile -ExecutionPolicy Bypass -File "$env:TEMP\atveno-install.ps1"
```

可选变量：`ATVENO_WORKER`（矿机名）、`ATVENO_TOKEN`（云端上报 Token）、`ATVENO_POOL_URL`、`ATVENO_DIR`（安装目录）。可以重复运行，已有的钱包、矿池和矿机名不会被覆盖。Windows 首次安装 WSL 需要管理员确认，可能要重启后再运行一次。

## 准备

官方矿工发布包是 Linux 程序：<https://github.com/atveno/atveno-miner/releases>。安装说明见 <https://docs.atveno.ai/zh/nodes/atveno-miner>。

- macOS：这个程序不能直接在 macOS 上跑。`backend` 留空时默认用 `lima`，在 [Lima](https://lima-vm.io/) 虚拟机里跑矿工。命令行要能找到 `limactl`。`lima_home` 是 `LIMA_HOME` 目录。
- Windows：监控台默认用 `wsl`。把同一份 Linux 矿工装进 WSL 2。`wsl_distro` 是发行版名字，不写就是 `Ubuntu`。`miner_bin` 是发行版里面的程序路径。
- Linux / 同一台机器：Linux 下 `backend` 留空时默认用 `native`，`miner_bin` 指向本机可执行文件；Windows 若有原生可执行文件也可手动设为 `native`。这种模式没有虚拟机占用。
- NVIDIA GPU 自动识别：`device_mode` 默认为 `auto`。在 Linux 或 Windows（WSL 2）上检测到可用 `nvidia-smi` 时，启动官方矿工不会传 `--cpu`，自动启用 NVIDIA GPU 挖矿（可用 `gpu_devices` 指定如 `0,1`）；无可用 NVIDIA 显卡或 macOS 下自动传 `--cpu` 使用 CPU 挖矿。也可在设置弹窗中手动切换 `自动 / NVIDIA GPU / CPU`。

另外需要 Python 3.9 或更新版本，以及 `psutil`。Apple GPU 来自 `ioreg`。有 `nvidia-smi` 时，NVIDIA 占用从那里读。

## 运行

在 macOS 或 Linux 上可直接用一键脚本启动（若缺少 `config.json` 会自动从模板生成，缺少依赖时自动安装，启动后自动打开浏览器）：

```bash
./start.sh        # 前台运行（Ctrl+C 停止）
./start.sh --bg   # 后台运行
```

或手动运行：

```bash
python3 -m pip install -r requirements.txt
cp config.example.json config.json
# 编辑 config.json：backend、钱包、矿池，以及上面的 Mac 或 Windows 字段
python3 server.py
```

Windows 上如果没有 `python3`，用 `py -3 server.py`。

打开 <http://127.0.0.1:8765>。

`config.json` 及本地缓存数据（`miner-rewards.json`、`hashrate-24h.json`、`miners-index.json`）均已被 git 忽略。钱包和本机路径只放在 `config.json` 里。

## 页面上的数据

- 算力来自矿工日志。启动时如果带了 `--status-bind`，优先用矿工状态口。矿工没在跑时算力留空并显示灰色，日志里停机前的最后一条不会被当成实时值。算力图表同时记录并展示本机 24 小时最高与平均算力。
- 可支付 ATV 和 24 小时份额来自 `pool_api`。带下划线的累计入账打开这台矿机自己的入账。矿池不公开每一块的分成，所以一行是这几块入账期间记到这台矿机的 ATV。高度列只填矿池已确认（`Confirmed`）的块；对不上块的入账显示「未归属」。记录从打开这个监控台开始。
- 爆块动画只在这台矿机自己有块入账时播放，矿池其他矿工的块只更新列表，不放动画。
- 矿池一栏读取矿池公开概况：在线矿工、在线矿机、总算力、24 小时平均和当前状态。下面一行是区块高度、最近爆块距今、手续费、分配方式和节点数。矿池没有公布自己的运行时长。
- 爆块来自 `blocks_api`。画面上留 5 条，更早的在列表滚动条里。每一行打开 [Atveno Scan](https://scan.atveno.ai/) 上的对应区块。这些是矿池打出的块，数量是整块奖励。
- **矿池 / SOLO 模式切换**：可在设置中切换矿池模式（Pool）与 SOLO 模式。SOLO 模式支持配置独立的 `solo_url` 和可选登录前缀 `solo_login_prefix`（如 `solo:`），并通过 Atveno RPC（`rpc_url`）直接读取当前钱包的链上余额、已挖区块、全网难度和预计出块时间。
- **云端矿工排名与只读看板**：左侧栏「矿工排名」会直接打开云端公开榜单 [atveno.space/miner](https://atveno.space/miner/)。注册账号后，在 `config.json` 中填入 `cloud_report_url` 与 `cloud_ingest_token` 即可每 10 秒上报脱敏监控数据，在网页端只读查看本机挖矿情况。
- **多矿工管理**：配置多个矿工实例时，支持按实例独立启停，并在总览页汇总展示总算力与份额。
- 左下角设置栏随窗口变化始终固定显示；点击齿轮可将挖矿模式、矿池或 SOLO 地址、挖矿钱包、矿机名称和线程数写入本机 `config.json`。矿机在跑时按钮变成「保存并重启」，保存后自动按新参数重启；不点保存就不会改动。矿工在跑时不能再按启动。
- 左下角还有矿工程序版本、这个监控台的版本和 GitHub 仓库。
- 矿工日志在最下面，可以折叠。
- 关闭矿工不会关掉 Lima 虚拟机，也不会关掉 WSL 发行版。
- 左侧有[算力先锋计划](https://atveno.ai/pioneer/apply)、区块浏览器、[水龙头](https://faucet.atveno.ai/)、[Discord](https://discord.com/channels/1547500178808770580/1574413303298400407) 和 [Telegram](https://t.me/atveno_labs)。

## 配置

| 字段 | 含义 |
| --- | --- |
| `backend` | macOS 用 `lima`，Windows 用 `wsl`，同一台机器用 `native`。留空则按操作系统选择。 |
| `lima_home` | 传给 `limactl` 的 `LIMA_HOME` |
| `instance` | Lima 虚拟机名字 |
| `wsl_distro` | WSL 发行版名字 |
| `miner_bin` | 虚拟机里、WSL 里，或本机的矿工路径 |
| `log_dir` | 只在 `native` 下使用的日志目录。默认是用户主目录里的 `atveno`。 |
| `mining_mode` | 挖矿模式：`pool`（默认）或 `solo` |
| `pool_url` | 矿池模式下交给矿工的 Stratum 地址 |
| `solo_url` | SOLO 模式下交给矿工的 Stratum 地址 |
| `solo_login_prefix` | SOLO 模式下拼接在登录名前的可选前缀（例如 `solo:`） |
| `rpc_url` | 可选，Atveno JSON-RPC 地址，用于 SOLO 统计（默认 `https://rpc-testnet.atveno.ai`） |
| `cloud_report_url` | 可选，云端只读上报接口地址（例如 `https://atveno.space/miner/api/ingest`） |
| `cloud_ingest_token` | 可选，在云端「接入指南」获取的个人上报 Token（注意保密） |
| `login` | 矿池登录名，通常是 `钱包.矿机名` |
| `wallet` | 页面上显示的地址 |
| `worker` | 页面上的矿机名 |
| `device_mode` | 挖矿设备：`auto`（默认，Linux/WSL 检测到 NVIDIA 显卡自动用 GPU，否则用 CPU）、`gpu`（强制不传 `--cpu`）或 `cpu`（强制传 `--cpu`） |
| `gpu_devices` | 可选，GPU 模式下传给 `--gpu-devices` 的显卡编号（如 `0` 或 `0,1`），留空表示全部 NVIDIA 显卡 |
| `threads` | CPU 模式下传给 `--cpu` 的线程数 |
| `status_bind` | 矿工状态地址，例如 `127.0.0.1:4060` |
| `pool_api` | 该钱包的矿池概览 JSON |
| `blocks_api` | 矿池爆块列表 JSON |
| `listen` | 监控台监听地址。请保持在本机。 |
