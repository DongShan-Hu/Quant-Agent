# 🐂 Quant Agent — AI 量化多智能体决策系统

> 多智能体辩论 + 量化回测 + 实时做T · A股 · 模拟盘 · 不自动真实交易

## 这是什么

Quant Agent 是一套基于 **LLM 多智能体辩论** 的量化交易决策辅助系统。它模拟了一支真实的投研团队：

```
 🔍 全市场形态扫描        ← 5000只 → 16个选股策略 → 命中100+
       ↓
 💧 流动性闸门 + 共振排序  ← 买不进去的先砍掉，几个策略同时命中的排前面
       ↓
 🎯 五维评分 + 择时判断    ← 技术/资金/基本面/板块/事件；现在是不是买点
       ↓
市场状态判断（牛/熊/震荡/高波动）
       ↓
   ┌───┼───┐
 技术面  新闻   财报     ← 三位分析师并行
   └───┼───┘
       ↓
 多头 🆚 空头辩论        ← AI 自动互怼
       ↓
 研究经理裁决
       ↓
 风控 + 组合经理          ← 风险+仓位把关
       ↓
 ⚡ 量化验证（qlib回测）   ← 历史数据做最后一道验证
       ↓
 → 人工最终决策
```

**核心理念**：AI 负责分析、辩论、验证；人类负责最终拍板。绝不自动下单真钱。

## 功能亮点

| 模块 | 说明 |
|------|------|
| 🔍 全市场选股 | 16 个 K 线形态策略扫 5000 只 A 股 → 流动性闸门 → 按共振度出候选（策略来自 KHunter） |
| 🎯 五维评分 | 技术35/资金35/基本面10/板块10/事件10，数据源缺失时按剩余权重归一并如实报覆盖率 |
| ⏱️ 择时判断 | 布林带/RSI/支撑位/海龟 4 策略投票（卖出优先），也可作模拟盘信号源 |
| 🤖 多智能体分析 | LLM 驱动的技术面/新闻/财报分析 + 多空辩论 + 风控 |
| 📊 量化验证 | v1快速回测 + v2(qlib正规回测) + Factor IC，三重交叉验证 |
| 📈 可视化看板 | K线4合1(蜡烛图+MA+BOLL+MACD+RSI)、回测净值曲线、多空辩论卡片、实时资金流 |
| 🔮 模拟盘 | 虚拟账户（100万初始资金），日线策略(规则/LLM) + 盘中AI做T |
| 🧠 实时AI主判（影子） | 每个有效行情版本（约3秒数据源上限）直接交给 AI（正常为 Magpie 的 WorkBuddy AI 默认混元通道；额度不足时可切 Magpie 的其他模型），带连续记忆、支持证据、反证和失效条件；只记录，不推送、不下单 |
| 🎯 原规则AI审核（对照） | 三个硬算子触发后才唤醒 AI 风控（正常混元，可切 Magpie 模型），置信度 < 75 强制 PASS；保留推送 + 人工确认状态机 |
| 📨 多渠道提醒 | 飞书 / 企业微信 / Server酱 / QQ邮箱 SMTP；凭证只写入本地 `data/ai_watch.json` |
| 🗃️ 实时行情 | 腾讯行情(量比/换手/五档/内外盘/VWAP)，主域名异常时自动回退备用域名 |
| 📱 Streamlit看板 | 双Tab：决策驾驶舱 + 模拟盘（实时盘面自动刷新） |

## 快速开始

### 前置

- Python 3.12
- DeepSeek API Key（[注册充值](https://platform.deepseek.com/)），或本机已启动的 Magpie 网关
- Windows PowerShell（不能用 `python` 命令，用 `py -3.12`）

### 安装

```powershell
git clone https://github.com/DongShan-Hu/Quant-Agent.git
cd Quant-Agent

# 安装依赖
py -3.12 -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
py -3.12 -m pip install -e TradingAgents

# 配置 API Key
# 复制 quant_orchestrator\.env.example 为 quant_orchestrator\.env，填入 DEEPSEEK_API_KEY
```

> `.env`、`data/ai_watch.json`、实时驾驶舱数据库 `data/ai_watch.db` 和分时缓存都已加入 `.gitignore`，不会上传。不要把它们改成强制提交。

### 初始化 qlib 数据（一次性）

```powershell
$env:PYTHONUTF8 = 1
$env:PYTHONPATH = (Get-Location).Path

# 拉取自选股历史数据，灌入 qlib 格式
py -3.12 -m quant_orchestrator.scripts.refresh_qlib_data --symbols 600519,000001,300750 --mode full

# 更多股票用 --universe csi300
```

### 启动看板

```powershell
$env:PYTHONUTF8 = 1
$env:PYTHONPATH = "."
py -3.12 -m streamlit run quant_orchestrator/app.py
```

浏览器打开 `http://localhost:8501`。

### 启动实时AI做T驾驶舱

```powershell
# 实时 AI 主判（影子）+ 原规则 AI 审核对照 + 推送设置
.\start.ps1 aiwatch
```

浏览器打开 `http://127.0.0.1:8765`。

**两条通道，职责分开：**

1. **实时 AI 主判（影子）**：本股价格、五档、龙头/ETF/大盘和分钟路径每发生一次真实变化，就生成一个 `market_version` 入队交给 AI。模型先识别形态，输出 `PASS / WATCH / CANDIDATE`、方向、证据、反证、确认条件、失效条件、观察周期和记忆更新。它不经过三个硬算子，也没有每日 AI 次数上限。
2. **原规则 AI 审核（对照）**：三个硬算子（急跌错杀 / 龙头补涨 / 脉冲衰竭）触发后才调用 AI 风控，置信度 < 75 强制 PASS。批准后才会进入推送和人工确认状态机。

影子通道的隔离边界：

- 写入独立表 `live_ai_judgements`，不写正式 `signals`
- `shadow_only=1`、`pushed=0`，**永不推送、永不下单**
- 每个结果绑定行情版本；模型返回慢于 20 秒或盘口已变化时，只保留为研究记录，不能冒充当前判断
- 默认走 DeepSeek 云端；把 `ai_base_url` 指向本机 Magpie 网关 `http://127.0.0.1:3425/v1`，即可使用 Magpie 已接入的混元/DeepSeek/Codex 等，无需真实 API Key
- 正常本地配置使用 `workbuddy-ai/default-model`，并设 `live_ai_prompt_mode=trim`：只把送入模型的行情压到最近 10 根分钟线、4 条假设和前三档盘口，采样仍是每 3 秒，不降频，也不改硬算子。切回完整事实包把该值改为 `full`
- 混元额度不足时，可把正式和影子都临时切到 `codex/gpt-6-luna`（已验证完整 JSON）；影子 24 并发、每次约 14–16 秒，需盯队列深度。若只想保守运行，也可以只切正式、设 `live_shadow_enabled=false` 暂停影子
- 启动时恢复当天已完成的记忆，不恢复停机前的“当前候选”
- 并发数可配（本地 24，默认 12）；队列深度和过期数量直接显示在驾驶舱，不静默降低采样频率

推送支持飞书、企业微信、Server酱和 QQ 邮箱 SMTP。QQ 邮箱填写的是 SMTP **授权码**，不是登录密码；凭证只保存在本地 `data/ai_watch.json`。

当日收盘后可生成影子小结和未来路径评价：

```powershell
py -3.12 -m quant_orchestrator.watch shadow-report
py -3.12 -m quant_orchestrator.watch.replay grade --date 2026-11-12
```

换电脑迁移全部设置、`.env` 与一致数据库热备份（AES-256-GCM 加密，不污染 Git）：

```powershell
py -3.12 -m quant_orchestrator.watch export-bundle --out watch-state.qowatch
py -3.12 -m quant_orchestrator.watch import-bundle watch-state.qowatch
```

## 项目结构

```
Quant Agent/
├── quant_orchestrator/        # 🎯 核心调度层
│   ├── pipeline.py            # 一条龙分析链
│   ├── config.py              # 配置 + 自选股
│   ├── adapters/              # 数据适配器
│   │   ├── akshare_vendor.py  # A股行情（日线/分钟/新闻/财报）
│   │   ├── tencent_spot.py    # 腾讯实时行情（量比/换手/VWAP/五档）
│   │   ├── qlib_service.py    # 回测引擎(v1+v2+IC)
│   │   └── register_akshare.py # TradingAgents 猴子补丁
│   ├── agents/                # 智能体
│   │   ├── market_regime.py   # 大盘牛熊判断
│   │   └── quant_validator.py # 量化验证器
│   ├── screener/              # 🔍 全市场选股（KHunter 策略层, MIT）
│   │   ├── vendor/            # 16个选股 + 4个择时策略（原样移植，见 NOTICE.md）
│   │   ├── adapter.py         # 本地日线 → 策略期望的降序DataFrame
│   │   ├── registry.py        # 策略发现 + 参数装配
│   │   ├── params.yaml        # 每个策略的可调参数（带 min/max，可接UI）
│   │   ├── scan.py            # 全市场并行扫描 CLI
│   │   ├── score.py           # 五维评分（重写，非移植）
│   │   ├── timing.py          # 择时投票，也是模拟盘的第三种信号源
│   │   └── funnel.py          # 流动性闸门 + 共振排序 → 交给多智能体辩论
│   ├── paper/                 # 📝 模拟盘系统
│   │   ├── store.py           # SQLite 持久化
│   │   ├── account.py         # 虚拟账户（A股规则）
│   │   ├── engine.py          # 日线信号引擎(规则/LLM)
│   │   ├── intraday.py        # 盘中做T引擎（5s轮询）
│   │   └── ai_decision.py     # AI快速裁决（DeepSeek单次调用）
│   ├── watch/                 # 🧠 实时AI做T驾驶舱（端口8765）
│   │   ├── live_brain.py      # 实时AI主判：行情版本、连续记忆、影子队列
│   │   ├── llm.py             # OpenAI 兼容后端解析（云端 DeepSeek / 本机 Magpie）
│   │   ├── live_journal.py    # 影子判断独立表，不混入正式 signals
│   │   ├── replay.py          # 无未来数据回放 + 5/15/30分钟路径评价
│   │   ├── live_report.py     # 收盘影子小结
│   │   ├── engine.py          # 行情轮询 + 两条 AI 通道隔离
│   │   ├── notify.py          # 飞书 / 企微 / Server酱 / QQ邮箱
│   │   └── static/            # 驾驶舱 HTML/CSS/JS
│   ├── ui/                    # 🖥️ Streamlit 界面
│   │   ├── panels.py          # 页面区块渲染
│   │   ├── charts.py          # Plotly 图表
│   │   ├── data.py            # 缓存数据获取
│   │   └── runner.py          # 后台异步分析
│   └── scripts/               # 工具脚本
├── TradingAgents/             # 多智能体框架（上游项目）
├── qlib_repo/                 # qlib 量化库
├── FinRobot/                  # 研报分析（增强功能）
├── start.ps1                  # 一键启动脚本
└── data/                      # 数据缓存
```

## 命令行速查

```powershell
# 看板
.\start.ps1 dashboard

# 全市场选股（5000只 × 16策略，结果落 data/screener/）
.\start.ps1 screen

# 指定历史日期扫描（自动截断，无未来函数）
.\start.ps1 screen 2026-06-30

# 列出16个选股策略
.\start.ps1 strategies

# 完整漏斗：扫描 → 流动性闸门 → top10 候选表
py -3.12 -m quant_orchestrator.screener.funnel --top 10

# 加五维评分和择时判断
py -3.12 -m quant_orchestrator.screener.funnel --top 10 --score --timing

# 同上，并对前2只直接跑多空辩论（烧 DeepSeek token）
py -3.12 -m quant_orchestrator.screener.funnel --top 10 --analyze 2

# 单只深度分析
.\start.ps1 analyze 600519

# 实时AI做T驾驶舱：影子主判 + 原规则对照（http://127.0.0.1:8765）
.\start.ps1 aiwatch

# 当日影子小结（不调用AI）
py -3.12 -m quant_orchestrator.watch shadow-report

# 指定历史时刻构造回放事件（不调用AI、不写库）
py -3.12 -m quant_orchestrator.watch.replay event 600111 2026-11-12 1112

# 盘中做T（模拟盘）
.\start.ps1 ttrade

# 手动扫一轮做T信号
.\start.ps1 tscan

# AI回测（需DeepSeek余额，断点续跑）
.\start.ps1 backfill 10
```

## 系统依赖

| 组件 | 用途 | 许可 |
|------|------|------|
| [TradingAgents](https://github.com/TauricResearch/TradingAgents) | 多智能体交易框架 | MIT |
| [qlib](https://github.com/microsoft/qlib) | 量化回测引擎 | MIT |
| [akshare](https://github.com/akfamily/akshare) | A股开源数据 | MIT |
| [FinRobot](https://github.com/AI4Finance-Foundation/FinRobot) | 金融研报分析 | MIT |
| [KHunter](https://github.com/ling-0729/KHunter) | 选股策略层（vendored 至 `screener/vendor/`） | MIT |
| DeepSeek | LLM后端（API调用） | 商用 |

## 警告

> ⚠️ 本系统仅用于研究辅助，**绝不自动执行真实交易**。所有买卖信号需经人工确认。
> 历史回测结果不代表未来表现。AI生成的交易建议可能存在严重错误。
> 使用本系统进行真实交易的风险由使用者自行承担。
