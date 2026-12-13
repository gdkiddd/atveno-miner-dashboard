<p align="right">
  <a href="./README.md"><img alt="English" src="https://img.shields.io/badge/English-314154?style=for-the-badge&labelColor=1b2838"></a>
  <a href="./README.zh-CN.md"><img alt="中文" src="https://img.shields.io/badge/中文-e8b84a?style=for-the-badge&labelColor=1b2838"></a>
</p>

# ATVENO 矿机监控台

在 macOS 或 Windows 上用浏览器看 [ATVENO](https://atveno.ai) 矿工。页面有算力、矿池余额、矿池爆块，以及 CPU、GPU 和内存。启动和关闭只控制矿工。页面可以切换中文和英文。

服务只监听 `127.0.0.1`。这是个人监控台，不是 ATVENO 官方产品。

矿池打出新块时，官方标志会作为代币飞出。

![矿池爆块](docs/burst.png)

## 准备

官方矿工发布包是 Linux 程序：<https://github.com/atveno/atveno-miner/releases>。安装说明见 <https://docs.atveno.ai/zh/nodes/atveno-miner>。

- macOS：这个程序不能直接在 macOS 上跑。`backend` 用 `lima`，在 [Lima](https://lima-vm.io/) 虚拟机里跑矿工。命令行要能找到 `limactl`。`lima_home` 是 `LIMA_HOME` 目录。
- Windows：监控台默认用 `wsl`。把同一份 Linux 矿工装进 WSL。`wsl_distro` 是发行版名字，不写就是 `Ubuntu`。`miner_bin` 是发行版里面的程序路径。
- 同一台机器：`backend` 设为 `native`，`miner_bin` 指向和监控台同一台机器上的可执行文件。适合 Linux，或你自己已经有 Windows 可执行文件的时候。这种模式没有虚拟机占用。

另外需要 Python 3.9 或更新版本，以及 `psutil`。Apple GPU 来自 `ioreg`。有 `nvidia-smi` 时，NVIDIA 占用从那里读。

## 运行

```bash
python3 -m pip install -r requirements.txt
cp config.example.json config.json
# 编辑 config.json：backend、钱包、矿池，以及上面的 Mac 或 Windows 字段
python3 server.py
```

Windows 上如果没有 `python3`，用 `py -3 server.py`。

打开 <http://127.0.0.1:8765>。

`config.json` 已被 git 忽略。钱包和本机路径只放在这个本地文件里。

## 页面上的数据

- 算力来自矿工日志。启动时如果带了 `--status-bind`，优先用矿工状态口。
- 可支付 ATV 和 24 小时份额来自 `pool_api`。
- 爆块来自 `blocks_api`。画面上留 5 条，更早的在列表滚动条里。每一行打开 [Atveno Scan](https://scan.atveno.ai/) 上的对应区块。这些是矿池打出的块。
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
| `pool_url` | 交给矿工的 Stratum 地址 |
| `login` | 矿池登录名，通常是 `钱包.矿机名` |
| `wallet` | 页面上显示的地址 |
| `worker` | 页面上的矿机名 |
| `threads` | 传给 `--cpu` 的线程数 |
| `status_bind` | 矿工状态地址，例如 `127.0.0.1:4060` |
| `pool_api` | 该钱包的矿池概览 JSON |
| `blocks_api` | 矿池爆块列表 JSON |
| `listen` | 监控台监听地址。请保持在本机。 |
