# wallet_engine — BIP-39 助记词碰撞引擎

[![tests](https://github.com/Eamon3949/wallet_engine/actions/workflows/tests.yml/badge.svg)](https://github.com/Eamon3949/wallet_engine/actions/workflows/tests.yml)

**12/18/24 词助记词生成 → 多链地址派生 → 批量查链上余额 → 只记录有余额的钱包**

零第三方依赖的服务端（只用 Python 标准库），自带实时观测台。

---

## 快速开始

### 环境要求

- **Python 3.11 或更高**（Windows / Linux / macOS 均可）
- 联网（查询链上余额）
- 无需 API Key 即可运行；接自有 Key 可进一步提速（见 [接自有 API Key](#接自有-api-key解锁完整产能)）

### 安装

```bash
git clone https://github.com/Eamon3949/wallet_engine.git
cd wallet_engine

python -m pip install mnemonic bip_utils requests
# 想跑测试再装一个：
python -m pip install pytest
```

用 `pip install -e .` 也可以，会同时注册 `wallet-engine` 命令。

### 一键启动（Windows 推荐）

双击仓库里的 **`launch.bat`**：

- 自动定位 Python（≥3.11）并校验版本
- 自动挑一个空闲端口（8765 被占用就顺延到 8766-8799）
- 启动引擎 + 观测台
- 自动打开浏览器到观测台
- 控制台保持开着，**Ctrl+C 停止引擎**

脚本通过自身位置定位引擎目录，所以**从任何位置调用或复制到桌面都能工作**，不需要改任何路径。

> **不改动系统代理。** 引擎的 HTTP session 设了 `trust_env=False`，直连出网，不读 `HTTP_PROXY` 等环境变量，也不碰 Clash / V2Ray 之类的代理工具。

### 命令行

```bash
cd wallet_engine

# 生成配置文件（config/engine.json, config/rpc.json）
python -m engine.cli init

# 跑测试（61 项，含官方 BIP-39/32 测试向量）
python -m pytest

# 常驻扫描 + 观测台（Ctrl+C 优雅停止）
python -m engine.cli run --dashboard-port 8765

# 浏览器打开观测台
#   http://127.0.0.1:8765

# 查看进度
python -m engine.cli stats

# 手动触发一次自检
python -m engine.cli selfcheck

# 导出命中 CSV
python -m engine.cli export --out data/exports/funded_wallets.csv
```

### Linux / macOS

```bash
cd wallet_engine
python3 -m pip install mnemonic bip_utils requests
python3 -m engine.cli run --dashboard-port 8765
```

`launch.bat` 是 Windows 专用的，其他系统直接用命令行即可。

### 测试

```bash
python -m pytest                        # 全部 61 项
python -m pytest --ignore=tests/test_live_chain.py   # 只跑离线测试，不连链
```

CI 每次 push 会自动跑离线测试和真实链上测试，徽章就是它们的结果。

## 产能

### 实测数据（单次 round，gap=500，5 个词组）

| 场景 | 地址数 | 耗时 | 吞吐 |
|---|---|---|---|
| 优化前（ETH/SOL 串行，batch 50） | — | — | ~30 addr/s |
| 优化后（gap=200） | 2000 | 14.2s | **140 addr/s** |
| 优化后（gap=500） | 5000 | 26.9s | **186 addr/s** |

**零错误**，请求均匀分到 7 个独立服务商。

### 关键优化点

| 优化 | 效果 |
|---|---|
| ETH native 批量 `eth_getBalance` 400 合一 | 单请求 250ms 覆盖 400 地址，裸测 1100-1950 addr/s |
| ERC-20 用 Multicall3 `aggregate3`，**按地址分块**而非按对分块 | 400 地址 × 4 代币从 40 个请求降到 1 个 |
| SOL `getMultipleAccounts` batch 100 | 单请求 160ms 覆盖 100 地址 |
| 7 个**独立服务商**的 ETH 端点轮询 | 每个服务商配额独立，互不拖累；实测 4000 地址 7.2s = 555 addr/s |
| 链间并发 | ETH 和 SOL 同时跑，round 耗时 = 最慢那条链 |
| TLS 连接预热 | 首请求省掉 1-2 秒握手开销 |
| 每链墙钟预算 | 端点被限流时不会拖死整轮 |
| 限流熔断标记 | 429 后该端点自动跳过，并按 provider 的配额提示等待 |

### 为什么默认只跑 ETH + SOL

公共 RPC 的配额是硬限制，实测数据：

| 链 | provider 公布的限制 | 公共源实际天花板 |
|---|---|---|
| **ETH** | 无明确公布配额 | **150-190 addr/s** ✅ |
| **SOL** | 无明确公布配额 | **100-145 addr/s** ✅ |
| BTC | blockstream 官方公告：**每 IP 每月 50 万次、每小时 700 次** | ~10 addr/s（且打到配额就 429） |
| TRON | Tronscan 硬编码：**3 rps** | ~3 addr/s |

BTC 派生路径有 4 条（legacy/nested-segwit/native-segwit/taproot），一个词组就要 400 个地址，**700 次/小时的配额意味着每小时只能扫 1.7 个词组**。这是 provider 定的死线，代码无法突破。

所以 `chains` 默认改成 `["eth", "sol"]`，BTC/TRON 的端点配置保留在文件里但默认不启用。

### 接自有 API Key（解锁完整产能）

设环境变量即可，私有无限制额、权重自动拉高。

**Linux / macOS：**

```bash
export WALLET_ENGINE_ETH_RPC="https://eth-mainnet.g.alchemy.com/v2/{key}"
export WALLET_ENGINE_ETH_KEY="your-key"
export WALLET_ENGINE_BTC_API="https://btc.example.com/api"    # Esplora private endpoint
export WALLET_ENGINE_TRON_API="https://api.trongrid.io"       # TronGrid private endpoint
export WALLET_ENGINE_SOL_RPC="https://mainnet.helius-rpc.com/?api-key=xxx"
python3 -m engine.cli run --dashboard-port 8765
```

**Windows（PowerShell）：**

```powershell
$env:WALLET_ENGINE_ETH_RPC = "https://eth-mainnet.g.alchemy.com/v2/{key}"
$env:WALLET_ENGINE_ETH_KEY = "your-key"
$env:WALLET_ENGINE_BTC_API = "https://btc.example.com/api"
$env:WALLET_ENGINE_TRON_API = "https://api.trongrid.io"
$env:WALLET_ENGINE_SOL_RPC  = "https://mainnet.helius-rpc.com/?api-key=xxx"
python -m engine.cli run --dashboard-port 8765
```

支持的变量：

| 变量 | 用途 | `{key}` 占位符 |
|---|---|---|
| `WALLET_ENGINE_ETH_RPC` | 以太坊 JSON-RPC 地址，逗号分隔多个 | 用 `WALLET_ENGINE_ETH_KEY` 填充 |
| `WALLET_ENGINE_BTC_API` | Bitcoin Esplora 基础地址 | 用 `WALLET_ENGINE_BTC_KEY` 填充 |
| `WALLET_ENGINE_TRON_API` | TronGrid 基础地址 | 用 `WALLET_ENGINE_TRON_KEY` 填充 |
| `WALLET_ENGINE_SOL_RPC` | Solana JSON-RPC 地址 | 用 `WALLET_ENGINE_SOL_KEY` 填充 |

私钥端点会自动排在公共池前面，公共端点留作兜底。API Key 只在进程内使用，**不写进配置文件、不写进 git**。

## 观测台

```powershell
# 跟引擎一起跑（推荐）
python -m engine.cli run --dashboard-port 8765

# 或者单独起一个台子，读同一个数据库
python -m engine.cli dashboard --port 8765
```

打开 <http://127.0.0.1:8765> 看到的是**实时运行情况**，每 2 秒自动刷新：

| 区块 | 内容 |
|---|---|
| 顶部 KPI | 累计词组 / 派生地址 / 已探测地址 / 实时吞吐 / 平均延迟 / 命中数 / 错误数 / 运行时长 |
| 健康徽章 | `healthy` / `warn` / `degraded` / `idle` 四态，附端点总错误率 |
| 探测吞吐曲线 | 吞吐（地址/秒）+ 延迟（ms）+ 累计探测，双 Y 轴折线 |
| 各链状态 | 每条链的当前速率、请求数、错误率、平均延迟 |
| 各链请求累计 | 按链拆分的请求量曲线，一眼看出哪条链在拖后腿 |
| 累计进度 | 探测 / 地址 / 词组三条累计曲线 |
| 端点健康表 | 每个端点的请求数、错误率、平均延迟 |
| 命中余额钱包 | 实时命中表格（时间 / 链 / 资产 / 余额 / 地址） |
| 命中说明 | 记录规则说明 + 资产分布 + 链分布条形图 |

### 台子的数据从哪来

引擎每 10 秒采样一次状态，写进 SQLite 的 `metric_samples` 和 `chain_samples` 表；台子读这两张表渲染。所以**台子显示的数和台账里的数永远一致**，引擎停了台子还能看上历史。

采样频率可调（`engine.json` → `metrics_interval`，或用 `--dashboard-port` 时默认 10 秒）。

### JSON API

台子本身也是 API，可以拿去接别的监控：

| 路由 | 返回 |
|---|---|
| `GET /api/summary` | 头条计数、当前速率、健康快照 |
| `GET /api/series?limit=400` | 时间序列（采样点 + 按链采样点） |
| `GET /api/hits?limit=100` | 命中列表 |
| `GET /api/endpoints` | 按链的端点健康快照 |
| `GET /api/health` | 单一健康判定 + 总请求/错误数 |

## 每小时自检查

引擎启动后自动挂一个后台巡检线程，**每 3600 秒**做一次自检，输出三行摘要：

```
[selfcheck] 2026-12-07 10:00:00  verdict=healthy
[selfcheck] phrases=120  addresses=72000  probes=72000  hits=2
[selfcheck] 本周期新增 phrases=60 addresses=36000 probes=36000 hits=1 速率=10.00/s
```

判定规则：

| verdict | 触发条件 |
|---|---|
| `healthy` | 本周期有新增探测，且端点无熔断、无高错误率 |
| `degraded` | 有进展，但存在已熔断端点或错误率 > 50% |
| `stalled` | 本周期 phrases 与 probes 均无增长（引擎卡死） |

报告落盘位置：

- `data/selfcheck/latest.json` — 最新一次完整报告
- `data/selfcheck/history.jsonl` — 历史流水（保留最近 168 条，即 7 天）

调整间隔：

```powershell
python -m engine.cli run --selfcheck-interval 1800   # 改成 30 分钟
python -m engine.cli run --no-selfcheck              # 关闭
```

独立查看历史（引擎不在运行也能读）：

```powershell
python -m engine.cli selfcheck-history --limit 24
```

自检报告里包含四块信息：

| 字段 | 内容 |
|---|---|
| `counters` | 累计词组/地址/探测/命中数，含台账侧计数 |
| `progress` | 本周期增量：新增词组、地址、探测、命中、每秒速率 |
| `endpoint_health` | 每个端点的请求数、错误率、平均延迟、是否熔断 |
| `rates` | 各链自适应控制器当前速率与错误率 |

## 架构

```
wallet_engine/
├─ config/           engine.json（引擎参数）+ rpc.json（端点池）
├─ engine/
│  ├─ mnemonic_core/ BIP-39 生成、校验、checksum、熵指标（CSPRNG 纯随机）
│  ├─ hd_derive/     BIP-32/44/49/84/86，多链地址派生
│  ├─ balance_probe/ 传输层（限速/熔断/自适应）+ 四链探测器
│  ├─ funded_ledger/ SQLite 台账 + CSV 导出 + 指标采样表
│  ├─ alerting/      控制台报表 + 实时 CSV 落盘
│  ├─ orchestrator/  配置加载 + 常驻调度循环
│  ├─ observability/ 指标采集器 + 观测台 HTTP 服务 + 静态页面
│  ├─ selfcheck/     每小时进度自检
│  └─ cli.py         init / run / probe / export / stats / selfcheck / dashboard
├─ tests/            官方测试向量 + 端到端自检 + 观测台测试
├─ launch.bat        Windows 一键启动
└─ launch.ps1        启动器主脚本（跨目录自动定位）
```

## 各链探测通道（实测结论）

| 链 | 通道 | 说明 |
|---|---|---|
| BTC | Esplora `GET /address/{addr}` | **官方 `scantxoutset` 已下线**（mempool.space / blockstream 均返 404），改用 `/address` 直读 `chain_stats.funded_txo_sum` |
| ETH | JSON-RPC 批量 `eth_getBalance` + Multicall3 `aggregate3` | 实测 12 次 ERC-20 读取单请求 291ms；flashbots 屏蔽 `eth_call` 故不启用 |
| TRON | TronGrid `GET /v1/accounts/{base58}` | **`wallet/getnowbalance` POST 路由已失效**（返 405），`/v1/accounts` 正常，一次返回 TRX + TRC-20 |
| SOL | `getMultipleAccounts` + 本地 ATA 推导 | 公共节点屏蔽索引类方法，改为本地推导 Associated Token Account 后直读 |

### 实测发现的三个坑（已修）

1. **TRON 账户持有大量无关代币** —— 那个测试账户身上挂着 9 个 TRC-20，其中 7 个是垃圾代币。探测器现在只认 `config/engine.json` 里 `trc20_tokens` 配置的币种。
2. **SOL 系统程序地址有余额** —— `11111111111111111111111111111111` 是 System Program，天然持有 lamport，会被误判成钱包。现在通过 `SOL_SYSTEM_ADDRESSES` 黑名单跳过。
3. **代币 decimals 各不相同** —— USDT 是 6 位、WBTC 是 8 位、DAI 是 18 位。早期版本统一写死 18，现在每个代币在配置里单独声明 `decimals`。

### 派生正确性

- BTC/ETH 地址用 BIP-39 官方测试词组（`abandon ... about`）校验；
- TRON/SOL 地址经过**链上实测**：派生出的 TRON 地址在 TronGrid 返回了真实账户数据，SOL 地址在 RPC 返回了账户数据；
- SOL 的 ATA 推导与 `solders` 库输出逐字节一致（Solana PDA 用 SHA-256，不是 Keccak-256）。

## 配置说明

`config/engine.json` 关键项：

| 键 | 默认值 | 含义 |
|---|---|---|
| `word_mix` | `[[12,50],[18,30],[24,20]]` | 词数配额（权重自动归一） |
| `gap_limit` | `100` | 每条派生路径连续派生地址数 |
| `chains` | `["eth","sol"]` | 扫描链（BTC/TRON 因公共源配额默认关闭） |
| `btc_purposes` | `[44,49,84,86]` | legacy / nested-segwit / native-segwit / taproot |
| `rates` | eth 12, sol 10 | 各链初始请求速率（req/s），随后自适应调整 |
| `workers` | eth 4, sol 4 | 各链并发请求数 |
| `batch_sizes` | eth 400, sol 100 | 各链单请求批量大小 |
| `max_phrases_per_round` | `5` | 每轮生成词组数 |
| `selfcheck_interval` | `3600` | 自检间隔（秒） |
| `erc20_tokens` | USDT/USDC/WBTC/DAI | 以太坊代币与各自 decimals |
| `trc20_tokens` | USDT/USDC | 波场代币与各自 decimals |
| `spl_mints` | USDT/USDC | Solana 代币 mint 地址 |
| `database_path` | `data/wallet_engine.db` | SQLite 台账（相对路径基于引擎根目录解析） |
| `export_dir` | `data/exports` | CSV 导出目录（相对路径基于引擎根目录解析） |

> 相对路径始终相对于**引擎根目录**解析，不是当前工作目录。所以在任何位置执行 `python -m engine.cli run`，数据库和导出文件都会落在仓库的 `data/` 下，不会散落到别处。

接自有 API Key 时，推荐用环境变量（见上文）；也可以直接改 `config/engine.json` 的 `endpoints`：

```json
"eth": [
  {"url": "https://ethereum-rpc.publicnode.com", "weight": 3},
  {"url": "https://eth-mainnet.g.alchemy.com/v2/YOUR_KEY", "weight": 10}
]
```

## 只记有余额

`funded_ledger` 只有在 `BalanceHit.amount > 0` 时才写入 `funded_wallets` 表。零余额地址仅在 `addresses` 表留一条派生记录用于去重，不进入命中台账。

端到端验证（注入已知有余额 / 已知空地址的混合批次）确认：

```
ledger stats: {'phrases': 1, 'addresses': 7, 'funded_wallets': 5, 'runs': 1}
hits by chain: {'btc': 1, 'eth': 1, 'sol': 1, 'tron': 2}
EMPTY addresses leaked into the ledger: NONE (correct)
```

捕获的真实余额样例：BTC 57.75809925、ETH 5.836675537153508、TRON 83904.182221 USDT、SOL 0.00105768。

## 已知边界

| 项 | 现状 |
|---|---|
| BTC 批量查询 | `scantxoutset` 已下线，只能逐地址查 `/address`，BTC 吞吐受限于单请求延迟（约 300ms） |
| 公共节点限速 | mempool.space 在 8 线程并发下开始超时，自适应控制器会自动降到 2–4 并发 |
| SOL 代币 | 公共节点屏蔽索引类方法，USDT/USDC 通过 ATA 直读；其他 SPL 代币需自行加进 `spl_mints` |
| 命中率 | 纯随机 12/18/24 词撞全网余额属 10^-36 量级事件；引擎的价值在于持续覆盖、持久在线与完整审计能力 |
| BTC 产能 | blockstream 每 IP 700 次/小时，公共源无法提速；需自有 API Key 或自建 electrs 节点 |
| TRON 产能 | Tronscan 硬编码 3 rps，公共源无法提速；需自有 API Key |
| SOL 端点 | 公共 Solana 节点基本只有 `api.mainnet-beta.solana.com` 接受大批量，其余需 key |

## 数据落点

所有产物都在引擎根目录的 `data/` 下（已在 `.gitignore` 中排除）：

| 内容 | 位置 |
|---|---|
| SQLite 台账 | `data/wallet_engine.db` |
| 命中 CSV（实时追加） | `data/exports/funded_hits.csv` |
| 台账导出 CSV | `data/exports/funded_wallets.csv` |
| 自检最新报告 | `data/selfcheck/latest.json` |
| 自检历史流水 | `data/selfcheck/history.jsonl` |
| 观测台指标采样 | `data/wallet_engine.db` → `metric_samples` / `chain_samples` 表 |
