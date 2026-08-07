# A股量化 Agent 系统 — 总结 · 使用手册 · TODO

> 整合 **TradingAgents + qlib + FinRobot** 的 A股分析智能体。实时分析形势、单只/多只股票走向，
> 产出交易计划供人工决策。**不自动交易。**
> 最后更新：2026-07-13 · Python 3.12 · Windows

---

## 一、系统总结

### 1.1 核心设计哲学

> **TradingAgents 是主干，qlib / FinRobot 是被它调用的工具/服务。三个仓库不 fork、不平级合并。**

三者运行时不同，硬合会死在框架冲突上：

| 仓库 | 角色 | 运行时 | 整合方式 |
|---|---|---|---|
| **TradingAgents** | 多智能体主干（编排+辩论+风控+组合经理） | LangGraph | 直接用，只加数据适配器 |
| **qlib** | 量化验证引擎（回测/因子检验） | 纯量化库 | 包成服务，被 Quant Validator 调用 |
| **FinRobot** | 深度基本面研报（可选，出PDF） | AutoGen | 离线异步服务，**不进主流程** |

所有整合代码集中在新建的 `quant_orchestrator/`，三个原仓库保持可独立升级。

### 1.2 架构与数据流（一次决策点分析）

```
Market Regime (便宜/规则/无LLM)  —— 判断牛/熊/震荡/高波动
      ↓  regime 注入上下文
TradingAgents 图: 分析师(技术/新闻/财报/宏观) → Bull/Bear 辩论 → 研究经理 → 风控 → 组合经理
      ↓  产出方向(BUY/SELL/HOLD)        ↑ 数据全部走 akshare 适配器(A股)
Quant Validator → qlib 回测/因子IC 验证这个方向(HOLD则跳过)
      ↓
决策 packet → 人工拍板(不自动下单)
```

**混合架构（决策点 + 实时都要）**：`realtime/watcher.py` 每 30s 轮询 A股快照跑**便宜的规则**，
只有信号触发才调用**昂贵的** `pipeline.analyze()`（整条 LLM 辩论链）。不分钟级硬跑全链路。

### 1.3 已验证的运行结果（贵州茅台 600519 @ 2024-06-07）

```
市场状态: RANGE 震荡市 (上证3996, 年化波动18.6%)
多智能体结论: Hold
  技术分析: 空头排列(价<10/50/200均线), RSI 30.5超卖, MACD深度负值
  多空辩论: 多头"黄金坑"抄底 vs 空头"趋势未反转"
  研究经理: Hold — 跌破¥1440减半, 站稳¥1530加仓, 盯批价/动销/MACD底背离
量化验证: (Hold无方向,跳过) / 做多分支回测夏普1.08、因子IC -0.32(均值回归)
```

---

## 二、目录结构与文件职责

```
Quant Agent/
├── TradingAgents/            # 主干(已 pip install -e)。仅数据适配器需注册进去
├── qlib_repo/                # qlib 源码(原名 qlib,已改名避免遮蔽 pip 包!)
├── FinRobot/                 # 深度研报(可选)
├── HANDBOOK.md               # 本文档
└── quant_orchestrator/       # ← 整合层,所有自研代码
    ├── config.py             # 统一配置:TA指向akshare + DeepSeek/本地模型切换
    ├── pipeline.py           # analyze(): regime→TA图→qlib验证→报告 (总编排)
    ├── app.py                # Streamlit 看板
    ├── .env                  # 你的密钥和配置(不要提交到git)
    ├── adapters/
    │   ├── akshare_vendor.py    # A股数据(行情/指标/财报/新闻/快照),东财→新浪降级
    │   ├── register_akshare.py  # monkeypatch 把akshare注入TA(含load_ohlcv补丁)
    │   └── qlib_service.py      # backtest_signal() / factor_ic(),自动夹日期
    ├── agents/
    │   ├── market_regime.py     # 牛/熊/震荡/高波动判断(图有TA无)
    │   └── quant_validator.py   # 调qlib验证多空结论(图有TA无)
    ├── services/finrobot_service.py  # AutoGen离线PDF研报(不进LangGraph)
    ├── realtime/watcher.py      # 混合架构:轮询→规则→触发analyze()
    ├── log.py                   # 统一logging配置(get_logger)
    └── ui/                      # 看板组件(拆分自app.py)
        ├── data.py              # 缓存取数(regime/快照/K线/指数/资金流)
        ├── charts.py            # plotly图表构建(K线/资金流/权益曲线/IC)
        ├── panels.py            # Streamlit区块渲染器
        └── runner.py            # 后台线程分析(UI不阻塞,轮询进度)
```

---

## 三、环境与安装

### 3.1 ⚠️ Python 调用（关键坑）

本机 PATH 里的 `python` 是 Windows 商店占位符（退出码9009，静默假失败）。
**一律用 `py` 启动器**：

```powershell
py -3.12 <脚本或模块>     # 真解释器 Python 3.12
```

### 3.2 三个仓库 + 依赖安装（国内用清华镜像）

```powershell
$MIRROR = "https://pypi.tuna.tsinghua.edu.cn/simple"
py -3.12 -m pip install -e ./TradingAgents -i $MIRROR   # 主干
py -3.12 -m pip install pyqlib akshare streamlit -i $MIRROR
# FinRobot 可选: py -3.12 -m pip install -e ./FinRobot
```

### 3.3 下载 qlib A股数据（约196MB，来自GitHub）

```powershell
py -3.12 -c "from qlib.tests.data import GetData; GetData().qlib_data(target_dir=r'C:\Users\Administrator\.qlib\qlib_data\cn_data', region='cn', interval='1d', exists_skip=True)"
```
> 注意：`qlib.run.get_data` 命令在 0.9.7 已移除，用上面的 `GetData()` API。
> 公开数据只到 **2020-09-25**（见 §六 TODO）。

### 3.4 配置大脑（DeepSeek）

编辑 `quant_orchestrator/.env`，填你的 DeepSeek 密钥（platform.deepseek.com 申请，充几块钱）：

```
TRADINGAGENTS_LLM_PROVIDER=deepseek
DEEPSEEK_API_KEY=sk-你的密钥
TRADINGAGENTS_DEEP_THINK_LLM=deepseek-chat
TRADINGAGENTS_QUICK_THINK_LLM=deepseek-chat
QO_WATCHLIST=600519,000001,300750
QO_OUTPUT_LANG=Chinese
QO_SKIP_EASTMONEY=1          # 东财被墙时设 1 直接走新浪(省~5s/次)
QO_CACHE=1                   # 日线磁盘缓存(默认开,4h TTL,重复分析不再请求数据源)
```

---

## 四、使用手册

> 所有命令先设两个环境变量（中文不乱码 + 能找到包）：
> ```powershell
> $env:PYTHONUTF8=1; $env:PYTHONPATH="D:\胡东山\py学习\Quant Agent"
> ```

### 4.1 命令行跑一次完整分析

```powershell
py -3.12 -m quant_orchestrator.pipeline 600519        # 换成任意6位代码
```
报告自动存到：`C:\Users\Administrator\.tradingagents\logs\<代码>\TradingAgentsStrategy_logs\`

代码里调用（可选参数）：
```python
from quant_orchestrator.pipeline import analyze
packet = analyze("600519",
                 trade_date="2024-06-07",        # 缺省=今天
                 local_llm=False,                 # True=用本地Ollama
                 selected_analysts=("market",))   # 缺省=全部4个分析师
print(packet["report"])
```
> **本环境东财被墙**，只能跑 `("market",)`（技术面，走新浪）。你自己机器上东财通，
> 可用默认的 4 分析师（多新闻/财报/情绪）。

### 4.2 网页看板

```powershell
py -3.12 -m streamlit run quant_orchestrator/app.py
```
浏览器自动开 `http://localhost:8501`：市场状态灯 + 自选股快照 + 一键跑分析。关闭 `Ctrl+C`。

### 4.3 实时盯盘

```powershell
py -3.12 -m quant_orchestrator.realtime.watcher      # 默认 dry-run,只打印不烧token
```
轮询自选股→规则判断(|涨跌幅|≥5% 或 量比≥3且换手≥5%)→触发才跑完整分析。
真实触发改 `watch(dry_run=False)`。规则在 `realtime/watcher.py::check_signal` 自己改。

### 4.4 量化验证单独用

```python
from quant_orchestrator.adapters import qlib_service
qlib_service.factor_ic("600519")         # 因子有效性(IC)
qlib_service.backtest_signal("600519", direction="long")   # 历史回测
```

### 4.5 切换本地模型（免费，数据不出门）

```powershell
# 1) 装 Ollama: https://ollama.com/download
ollama pull qwen2.5:14b ; ollama pull qwen2.5:7b ; ollama serve
# 2) 代码里 analyze(symbol, local_llm=True)  或  看板勾"使用本地模型"
```

---

## 五、整合过程中填平的 9 个坑（宝贵经验）

| # | 坑 | 现象 | 解法 |
|---|---|---|---|
| 1 | **东财被墙** | akshare `.em` 接口 RemoteDisconnected | `akshare_vendor` 加**新浪源自动降级** |
| 2 | **A股技术指标** | TA 的 `get_indicators` 写死 yfinance,不认A股 | 新写 `get_akshare_indicator`(akshare+stockstats) |
| 3 | **深层耦合** | `load_ohlcv` 绕过路由写死 Yahoo,查无A股 | monkeypatch 3 个模块的 `load_ohlcv` 走 akshare |
| 4 | **包名遮蔽** | 克隆的 `qlib/` 文件夹遮蔽 pip 包(`No module qlib.constant`) | 改名 `qlib` → `qlib_repo` |
| 5 | **qlib API 变更** | `qlib.run.get_data` 在0.9.7没了 | 改用 `GetData().qlib_data()` |
| 6 | **qlib 数据过期** | 公开数据只到2020-09,新日期"no data" | `qlib_service` 加**自动夹日期**到可用区间 |
| 7 | **实时接口卡死** | 东财全市场快照翻58页死等,阻塞看板 | `get_akshare_spot` 默认走**日线快照**,重接口设为可选 |
| 8 | **方向映射bug** | Hold 被当成 short 去回测(端到端才暴露) | BUY→long / SELL→short / 其他→hold(跳过回测) |
| 9 | **类别整册未注册** | 只注册了部分方法,新闻/财报分析师调 `get_global_news`/资产负债表时路由 ValueError | 注册 akshare 到该类别**全部**方法(缺的优雅返回NO_DATA);默认分析师去掉美股 social |

---

## 六、TODO / 待打磨

**高优先（影响实用性）**
- [x] **刷新 qlib 数据到当下**：已实现 `quant_orchestrator/scripts/refresh_qlib_data.py`，
      从 akshare(新浪源)拉取 A 股日线，通过 `dump_bin.py` 转成 qlib 二进制格式。
      用法：`py -3.12 -m quant_orchestrator.scripts.refresh_qlib_data --symbols 600519,000001 --mode full`
      支持 `--universe csi300/csi500/all` 批量刷新，`--mode update` 增量更新。
- [x] **换掉玩具回测**：`qlib_service.backtest_signal` 已修复（非重叠持仓 + 交易成本），
      新增 `backtest_signal_v2` 使用 qlib 正规 `backtest_daily + risk_analysis` 工作流
      （TopkDropoutStrategy + 交易所模拟：佣金/印花税/涨跌停限制）。
      `quant_validator` 同时跑 v1(快速) + v2(正规) + IC，交叉验证。

**中优先（体验/性能）**
- [x] `_daily_normalized` 每次先试被墙的东财再降级新浪(~5s/次慢)。已实现 `QO_SKIP_EASTMONEY=1`
      环境变量，在已知被墙的网络直接走新浪。影响全链路（行情/指标/指数/新闻/财报/盘口/资金流）。
- [x] 看板完整研报渲染（技术面/多空辩论/风控/交易员/量化验证/新闻/完整报告全部可视化）。
- [x] 完整中文研报自动导出 `.md`（看板下载按钮 + pipeline 自动存盘到 QO_REPORT_DIR）。

**低优先（增强）**
- [x] 日线数据磁盘缓存：`adapters/cache.py`（`QO_CACHE`/`QO_CACHE_TTL`/`QO_CACHE_DIR`），
      同一交易日内重复分析从 5.9s/次降到毫秒级；失败结果不缓存，自动重试。
- [x] `register_akshare` 补丁点自动发现：不再写死消费模块清单，扫描 `sys.modules`
      里所有已导入的 tradingagents 模块重指 `load_ohlcv`，TA 升级后不易漏 patch。
- [x] 单元测试套件：`tests/`（60 个用例，`py -3.12 -m pytest tests -q`），
      覆盖 symbol 归一化/数据校验/方向映射/缓存 TTL/补丁幂等性，全部离线可跑。
- [ ] 盘口/资金流(架构图里的"盘口/成交量/资金")接进技术分析师的 prompt。
- [ ] FinRobot 深度PDF研报串进看板(异步任务,出附件)。
- [ ] 多股批量分析 + 结果对比看板。
- [ ] 本地模型全链路实测(装Ollama后)。

---

## 七、快速排错

| 症状 | 原因 / 解法 |
|---|---|
| `python` 命令没反应/退出9009 | 用 `py -3.12`,别用 `python`(是商店占位符) |
| `No module named 'quant_orchestrator'` | 设 `$env:PYTHONPATH="D:\胡东山\py学习\Quant Agent"` |
| `No module named 'qlib.constant'` | 确认 qlib 源码文件夹已改名为 `qlib_repo` |
| 中文输出乱码 | 设 `$env:PYTHONUTF8=1` |
| akshare `RemoteDisconnected` | 东财被墙,设 `QO_SKIP_EASTMONEY=1` 跳过东财直接走新浪 |
| qlib 回测返回 `no data` | 请求日期超出可用区间(数据到2020-09),已自动夹;或代码格式 |
| DeepSeek 401/余额 | 检查 `.env` 里 `DEEPSEEK_API_KEY`,去平台充值 |
| 看板首屏很慢(~20s) | 首次取数,已加缓存,之后秒开 |

---

## 八、一句话回顾

一套**能用的 A股决策辅助智能体**：看板盯盘 → 一键多智能体分析(技术面+多空辩论+风控+组合经理)
→ qlib 硬验证 → 中文研报 → **你人工拍板**。全程不自动交易。
