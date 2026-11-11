"""择时层：形态选出"买什么"，这里回答"现在是不是买点".

vendored 自 KHunter 的 4 个择时策略（布林带 / RSI / 支撑位 / 海龟）。
上游有 5 个 —— 顺势宝(macd_bollinger) 被 `FeatureConfigChecker` 挡在付费授权后面，
不移植，见 vendor/timing/__init__.py。

和选股层的两点区别：

**① 数据方向不用操心。** 4 个择时策略都在 `calculate_indicators()` 里自己检测方向
并翻成正序，所以喂 `adapter.to_khunter()` 的降序帧照样对。

**② `use_prev_day_signal` 必须显式设成 False。** 这是全套移植里第二个静默陷阱：
上游默认 `True`（回测模式，拿 T-1 的指标判断 T 日信号）。我们的模拟盘是
`daily(D)`：用 D 日收盘算信号 → D+1 开盘成交，和 `PaperEngine.rule_signal` 一个口径。
用上游默认值会让信号整体**慢一天**，而且不报错、只是收益变差 —— 查都不好查。
所以 `evaluate()` 默认 `live=True`，翻译成 `use_prev_day_signal=False`。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from ..log import get_logger
from .vendor.timing.base import TimingStrategyFactory

logger = get_logger(__name__)

# 工厂名 → 中文显示名。顺势宝不在其中，原因见模块 docstring。
STRATEGIES = {
    "bollinger": "布林带策略",
    "rsi": "RSI策略",
    "support": "支撑位策略",
    "turtle": "海龟策略",
}


def _reset_indicator_cache(strat) -> None:
    """清掉策略自带的指标缓存。**复用策略对象时这一步不能省。**

    `TechnicalIndicators` 的缓存键是 `(stock_code, 指标名, 参数)` —— **不含数据**，
    而 vendored 择时策略调用时压根不传 stock_code，于是所有股票共用 key ""。
    复用同一个策略对象跨股票评估时，第二只开始全部拿到第一只的指标值。

    实测长这样：平安银行(11元)和洪都航空(28元)的"布林下轨"都报成 1228.74 ——
    那是当批第一只贵州茅台的。不抛异常、数字看着也像模像样，
    只有把两只票的输出摆在一起才看得出来。

    上游没踩到是因为它每轮都新建策略对象；是我们为了省开销才做的复用。
    """
    ti = getattr(strat, "technical_indicators", None)
    if ti is not None and hasattr(ti, "clear_cache"):
        ti.clear_cache()


@dataclass
class TimingSignal:
    """一个择时策略对某只票当下的判断。"""

    strategy: str            # 工厂名，稳定标识
    display: str             # 中文名
    is_buy: bool
    is_sell: bool
    trade_type: str = ""     # buy / add / sell / reduce
    strength: float = 0.0    # 0~1
    support: float = 0.0
    resistance: float = 0.0
    message: str = ""
    indicators: dict = field(default_factory=dict)


# 上游工厂每建一个策略打两行 INFO。扫一遍候选池就是几百行"创建RSI策略实例"，
# 真正的告警会被埋掉。压到 WARNING。
logging.getLogger("quant_orchestrator.screener.vendor.timing.base").setLevel(logging.WARNING)

_CACHE: dict[tuple, dict] = {}


def build(names: list[str] | None = None,
          config: dict[str, dict] | None = None) -> dict:
    """实例化择时策略，返回 {工厂名: 策略对象}。

    按 (策略集合, 配置) 缓存：策略对象只装参数、不存状态，
    `get_timing_result()` 每次从传进去的 df 重算，所以复用是安全的。
    不缓存的话每只票都要重建 4 个对象，扫候选池时纯属白烧。
    """
    wanted = tuple(names or STRATEGIES)
    key = (wanted, repr(sorted((config or {}).items())))
    if key in _CACHE:
        return _CACHE[key]

    out = {}
    for name in wanted:
        if name not in STRATEGIES:
            logger.warning("没有名为 %s 的择时策略，跳过（可用: %s）",
                           name, ", ".join(STRATEGIES))
            continue
        try:
            out[name] = TimingStrategyFactory.create_strategy(
                name, (config or {}).get(name, {}))
        except Exception as exc:
            logger.error("择时策略 %s 创建失败: %s", name, exc)

    _CACHE[key] = out
    return out


def evaluate(df: pd.DataFrame, names: list[str] | None = None,
             position: dict | None = None, cash: float | None = None,
             live: bool = True, config: dict[str, dict] | None = None) -> list[TimingSignal]:
    """对一只票跑一遍择时策略。

    `df` 升降序都行（策略自己会翻）。`live=True` 用 T 日指标判断（实盘/模拟盘口径），
    `live=False` 用 T-1（上游回测口径）—— 见模块 docstring，别随手改。
    """
    if df is None or len(df) < 20:
        return []

    out: list[TimingSignal] = []
    for name, strat in build(names, config).items():
        _reset_indicator_cache(strat)
        try:
            r = strat.get_timing_result(df.copy(), position, cash,
                                        use_prev_day_signal=not live)
        except Exception as exc:
            logger.debug("择时 %s 执行异常: %s", name, exc)
            continue
        out.append(TimingSignal(
            strategy=name,
            display=STRATEGIES[name],
            is_buy=bool(r.is_buy),
            is_sell=bool(r.is_sell),
            trade_type=str(r.trade_type or ""),
            strength=float(r.signal_strength or 0.0),
            support=float(r.support_level or 0.0),
            resistance=float(r.resistance_level or 0.0),
            message=str(r.message or ""),
            indicators=dict(r.indicators or {}),
        ))
    return out


def combine(signals: list[TimingSignal]) -> tuple[str, str]:
    """多个择时策略 → 一个方向。返回 (direction, reason)。

    投票制，**卖出优先**：只要有一个策略喊卖就卖。
    择时策略各有各的适用行情（布林带看震荡、海龟看趋势），谁也不比谁权威，
    但漏掉一个卖点的代价明显大于错过一个买点 —— 所以这里不对称。
    """
    if not signals:
        return "hold", "无择时信号"

    sells = [s for s in signals if s.is_sell]
    if sells:
        return "short", "卖出: " + "; ".join(f"{s.display}({s.message})" for s in sells)

    buys = [s for s in signals if s.is_buy]
    if buys:
        return "long", "买入: " + "; ".join(f"{s.display}({s.message})" for s in buys)

    return "hold", f"{len(signals)} 个择时策略均无信号"


def evaluate_symbol(code: str, names: list[str] | None = None,
                    as_of: str | None = None, live: bool = True,
                    csv_dir: Path | None = None) -> list[TimingSignal]:
    """按代码从本地行情读盘再择时（screener 那套 `sh600519` 代码）。"""
    from . import adapter

    df = adapter.load_bars(code, as_of=as_of, csv_dir=csv_dir)
    return evaluate(df, names=names, live=live) if df is not None else []
