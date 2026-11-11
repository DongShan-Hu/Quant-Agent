"""全市场选股 —— 决策漏斗的最前端.

Quant Agent 原本从 `QO_WATCHLIST` 里拿三只手填的票开始跑多智能体辩论。
这个包补上前一级：从 5000 只里按技术形态捞出候选，再交给辩论层深挖。

    全市场 5000+ → [screener] 16 个形态策略 → 候选 20~50
                                                  ↓
                              pipeline.analyze() 多空辩论 + qlib 验证

策略代码 vendored 自 KHunter（MIT），见 NOTICE.md。
"""

from __future__ import annotations

from .registry import available, build, describe

__all__ = ["available", "build", "describe"]

# scan 子模块**故意不在这里 import**：它是 `py -3.12 -m ...screener.scan` 的入口，
# 在包初始化时就把它拉进 sys.modules 会让 runpy 警告"模块可能被执行两遍"。
# 需要时直接 `from quant_orchestrator.screener import scan`，照常工作。
