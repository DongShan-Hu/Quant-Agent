# Quant Orchestrator — 三仓库整合层

把 **TradingAgents + qlib + FinRobot** 整合成你架构图里那套「实时分析 + 多智能体辩论 + 量化验证 → 人工决策」的 A 股智能体系统。**不自动交易**。

## 核心设计原则

> **不 fork、不合并三个仓库。TradingAgents 是主干，qlib/FinRobot 当被调用的工具/服务。**

因为三者运行时不同：TradingAgents=**LangGraph**，FinRobot=**AutoGen**，qlib=**纯量化库**。硬合会死在框架冲突上。本层只做「适配 + 编排」，改动全部集中在 `quant_orchestrator/`，三个原仓库保持可独立升级。

## 你的架构图 → 谁实现

| 架构图的框 | 实现 |
|---|---|
| 实时行情/盘口/资金 | `adapters/akshare_vendor.py`（TA 缺 A 股，本层补） |
| 新闻/财报/宏观/技术/基本面 Agent | **TradingAgents** 现成 analysts |
| **Market Regime Agent** | `agents/market_regime.py`（图有 TA 无，本层补） |
| **量化 Agent / Quant Validator** | `agents/quant_validator.py` → `adapters/qlib_service.py` |
| Bull/Bear 辩论、Risk Manager、Portfolio Manager | **TradingAgents** 现成 |
| 深度研报（可选） | `services/finrobot_service.py`（AutoGen，离线出 PDF） |
| 人工最终决策 | `app.py` 看板，关掉自动下单 |

## 目录

```
quant_orchestrator/
├── adapters/
│   ├── akshare_vendor.py     # A股数据，匹配 TA 的 vendor 契约(返回 header+CSV 字符串)
│   ├── register_akshare.py   # monkeypatch 注入 TA 的 VENDOR_LIST/VENDOR_METHODS(不改原仓库)
│   └── qlib_service.py       # backtest_signal() / factor_ic()
├── agents/
│   ├── market_regime.py      # 牛/熊/震荡/高波动 判断(规则,便宜,无 LLM)
│   └── quant_validator.py    # 调 qlib 验证 Bull/Bear 的结论
├── services/finrobot_service.py  # AutoGen 深度研报(离线,不进 LangGraph)
├── realtime/watcher.py       # 混合架构:轮询→规则信号→触发完整分析
├── pipeline.py               # analyze(): regime→TA graph→qlib验证→报告
├── app.py                    # Streamlit 决策看板
└── config.py                 # 把 TA 指向 akshare + A股基准 + 本地/API 模型切换
```

## 数据流（一次决策点分析）

```
Market Regime (便宜,规则)
      ↓  regime 注入上下文
TradingAgents graph: analysts → Bull/Bear 辩论 → Risk → Portfolio Manager
      ↓  产出方向(BUY/SELL)          ↑ 数据全部走 akshare vendor
Quant Validator → qlib backtest/IC 验证这个方向
      ↓
决策 packet → 人工拍板(不自动下单)
```

混合架构（决策点 + 实时都要）：`realtime/watcher.py` 每 30s 轮询 A 股快照跑**便宜的规则**，只有信号触发才调用**昂贵的** `pipeline.analyze()`（整条 LLM 辩论链）。不会分钟级硬跑全链路。

## 快速开始

```bash
# 1. 装三个原仓库
pip install -e ./TradingAgents
pip install pyqlib
python -m qlib.run.get_data qlib_data --target_dir ~/.qlib/qlib_data/cn_data --region cn
# (FinRobot 可选) pip install -e ./FinRobot

# 2. 装本层依赖
pip install -r quant_orchestrator/requirements.txt

# 3. 配置
cp quant_orchestrator/.env.example quant_orchestrator/.env   # 填 API key 或本地模型

# 4a. 命令行跑一只票
python -m quant_orchestrator.pipeline 600519

# 4b. 看板
streamlit run quant_orchestrator/app.py

# 4c. 实时盯盘(dry run,不烧 token)
python -m quant_orchestrator.realtime.watcher
```

## 落地阶段（当前进度）

- [x] **Phase 1** A 股数据接入（akshare vendor + 注册补丁）
- [x] **Phase 2** qlib 回测/因子验证服务 + Quant Validator 节点
- [x] Market Regime 节点 + FinRobot 研报服务骨架
- [x] 混合架构 watcher + Streamlit 看板 + pipeline 编排
- [ ] **验证**：跑通 `pipeline.analyze()` 全链路（需先配 LLM + 下载 qlib 数据）
- [ ] 调 watcher 触发规则为你的真实打法（突破/放量/资金流拐点/止损）
- [ ] 把 qlib 玩具回测换成真 workflow（SignalRecord + PortAnaRecord）
- [ ] Phase 4：本地模型(Ollama/vLLM) + Grafana

## ⚠️ 需要你确认/微调的点（脚手架里已标 TODO）

1. **AKShare 函数名**随版本变动——`stock_zh_a_hist` / `stock_bid_ask_em` / `stock_individual_fund_flow` 等请对照你装的 akshare 版本核一遍。
2. **qlib_service 的回测是"玩具"**（overlap 归一化的粗略估计），仅供 agent 引用做方向 sanity check，别当真实策略绩效。
3. **FinRobot 的数据源是美股/SEC**，A 股基本用不上它的 SEC/Finnhub；主要留给全球标的或你替换其 data 函数。
4. TradingAgents 的 `get_indicators` 仍用 stockstats 从 akshare 的 OHLCV 现算，未单独接 A 股因子——需要换手率/量比等 CN 因子再单独加。
