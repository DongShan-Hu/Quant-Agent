# 🐂 Quant Agent — AI 量化多智能体决策系统

> 多智能体辩论 + 量化回测 + 实时做T · A股 · 模拟盘 · 不自动真实交易

## 这是什么

Quant Agent 是一套基于 **LLM 多智能体辩论** 的量化交易决策辅助系统。它模拟了一支真实的投研团队：

```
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
| 🤖 多智能体分析 | LLM 驱动的技术面/新闻/财报分析 + 多空辩论 + 风控 |
| 📊 量化验证 | v1快速回测 + v2(qlib正规回测) + Factor IC，三重交叉验证 |
| 📈 可视化看板 | K线4合1(蜡烛图+MA+BOLL+MACD+RSI)、回测净值曲线、多空辩论卡片、实时资金流 |
| 🔮 模拟盘 | 虚拟账户（100万初始资金），日线策略(规则/LLM) + 盘中AI做T |
| 🎯 AI做T引擎 | 规则筛选(5s轮询) → 实时数据采集 → LLM快速裁决 → 模拟执行 |
| 🗃️ 实时行情 | 腾讯行情(量比/换手/五档/内外盘/VWAP)，东财被墙也通 |
| 📱 Streamlit看板 | 双Tab：决策驾驶舱 + 模拟盘（实时盘面自动刷新） |

## 快速开始

### 前置

- Python 3.12
- DeepSeek API Key（[注册充值](https://platform.deepseek.com/)）
- Windows PowerShell（不能用 `python` 命令，用 `py -3.12`）

### 安装

```powershell
cd D:\胡东山\py学习\Quant Agent

# 安装依赖
py -3.12 -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
py -3.12 -m pip install -e TradingAgents

# 配置 API Key
# 编辑 quant_orchestrator\.env.example，填入你的密钥，重命名为 .env
```

### 初始化 qlib 数据（一次性）

```powershell
$env:PYTHONUTF8 = 1
$env:PYTHONPATH = "D:\胡东山\py学习\Quant Agent"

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
│   ├── paper/                 # 📝 模拟盘系统
│   │   ├── store.py           # SQLite 持久化
│   │   ├── account.py         # 虚拟账户（A股规则）
│   │   ├── engine.py          # 日线信号引擎(规则/LLM)
│   │   ├── intraday.py        # 盘中做T引擎（5s轮询）
│   │   └── ai_decision.py     # AI快速裁决（DeepSeek单次调用）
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

# 单只深度分析
.\start.ps1 analyze 600519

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
| DeepSeek | LLM后端（API调用） | 商用 |

## 警告

> ⚠️ 本系统仅用于研究辅助，**绝不自动执行真实交易**。所有买卖信号需经人工确认。
> 历史回测结果不代表未来表现。AI生成的交易建议可能存在严重错误。
> 使用本系统进行真实交易的风险由使用者自行承担。
