"""交易成本口径：watch 里所有虚拟净收益都必须走这里，不能再写死 0.15%。

A 股往返摩擦 = 双边佣金（含单笔最低 5 元）+ 卖出印花税 + 双边滑点。
它随名义金额变化，所以调用方要尽量给 `price * shares`；仓位未知时才退回
`cfg["assumed_notional"]`（默认 2 万元），并在界面/报告里明确是估算值。
"""
from __future__ import annotations

from ..paper import fees

DEFAULT_NOTIONAL = 20_000.0


def notional(cfg: dict, price: float | None = None, shares: int | None = None) -> float:
    """本次做T的名义金额。优先用真实股数，否则用配置里的估算金额。"""
    try:
        if price and shares and float(price) > 0 and int(shares) > 0:
            return float(price) * int(shares)
    except (TypeError, ValueError):
        pass
    try:
        value = float(cfg.get("assumed_notional") or DEFAULT_NOTIONAL)
    except (TypeError, ValueError):
        value = DEFAULT_NOTIONAL
    return value if value > 0 else DEFAULT_NOTIONAL


def round_trip_pct(
    cfg: dict,
    price: float | None = None,
    shares: int | None = None,
    slippage: float | None = None,
) -> float:
    """一次完整做T的往返成本比例；slippage=None 时沿用 fees.SLIPPAGE，限价单可传 0.0。"""
    amt = notional(cfg, price, shares)
    if slippage is None:
        return fees.round_trip_pct(amt)
    return fees.round_trip_pct(amt, slippage=float(slippage))
