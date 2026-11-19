"""交易成本口径：watch 里所有成本与净收益核算均走此处，禁止硬编码写死旧常数。

D-030 实盘真实费率口径（可通过 ai_watch.json 配置覆写）：
  - 双边佣金：默认万五（0.0005），单笔最低 5 元（往返最低 10 元）；
  - 卖出印花税：A 股万五（0.0005），ETF 自动免收（0.0）；
  - 过户费：A 股双边万 0.1（0.00001 × 2 = 0.002%），ETF 自动免收（0.0）；
  - 默认实盘限价挂单滑点：0.0（挂单成交无滑点）；同时提供 `stress_round_trip_pct()`
    按双边 0.20%（单边 0.10%）滑点做压力测试对照。
"""
from __future__ import annotations

import re

DEFAULT_NOTIONAL = 20_000.0
DEFAULT_COMMISSION_RATE = 0.0005    # 万五佣金（单边）
DEFAULT_MIN_COMMISSION = 5.0        # 单笔最低佣金 5 元（往返最低 10 元）
DEFAULT_STAMP_DUTY = 0.0005         # 卖出印花税万五（ETF 免收）
DEFAULT_TRANSFER_RATE = 0.00001     # 过户费万0.1（双边 0.002%，ETF 免收）
DEFAULT_LIMIT_SLIPPAGE = 0.0        # 限价挂单默认滑点
DEFAULT_STRESS_SLIPPAGE = 0.001     # 含滑点压力测试默认单边滑点（双边 0.20%）

_ETF_PREFIXES = ("51", "56", "58", "15", "16")


def _clean_code(code: str | None) -> str:
    raw = str(code or "").strip().lower()
    raw = re.sub(r"^(sh|sz|bj)", "", raw)
    return raw


def is_etf(code: str | None) -> bool:
    """判断标的是否为场内 ETF/LOF（免印花税、免过户费、最小变动价位 0.001 元）。"""
    c = _clean_code(code)
    return len(c) == 6 and c.isdigit() and c.startswith(_ETF_PREFIXES)


def tick_decimals(code: str | None = None) -> int:
    """A 股 2 位小数（0.01 元），场内基金/ETF 3 位小数（0.001 元）。"""
    return 3 if is_etf(code) else 2


def round_price(price: float, code: str | None = None) -> float:
    return round(float(price), tick_decimals(code))


def notional(cfg: dict, price: float | None = None, shares: int | None = None) -> float:
    """本次做T的名义金额。优先用真实股数，否则用配置里的估算金额。"""
    try:
        if price and shares and float(price) > 0 and int(shares) > 0:
            return float(price) * int(shares)
    except (TypeError, ValueError):
        pass
    try:
        value = float((cfg or {}).get("assumed_notional") or DEFAULT_NOTIONAL)
    except (TypeError, ValueError):
        value = DEFAULT_NOTIONAL
    return value if value > 0 else DEFAULT_NOTIONAL


def fee_breakdown(
    cfg: dict | None,
    price: float | None = None,
    shares: int | None = None,
    slippage: float | None = None,
    code: str | None = None,
) -> dict:
    """返回往返费用的逐项明细（元与比例），确保保本价与账本完全同源。"""
    c = cfg or {}
    amt = notional(c, price, shares)
    if amt <= 0:
        return {
            "notional": 0.0, "is_etf": is_etf(code),
            "commission_yuan": 0.0, "stamp_yuan": 0.0, "transfer_yuan": 0.0,
            "slippage_yuan": 0.0, "total_yuan": float("inf"),
            "fee_only_pct": float("inf"), "total_pct": float("inf"),
        }
    etf = is_etf(code)
    comm_rate = max(0.0, float(c.get("fee_commission_rate", DEFAULT_COMMISSION_RATE)))
    min_comm = max(0.0, float(c.get("fee_min_commission", DEFAULT_MIN_COMMISSION)))
    stamp_rate = 0.0 if etf else max(0.0, float(c.get("fee_stamp_duty", DEFAULT_STAMP_DUTY)))
    transfer_rate = 0.0 if etf else max(0.0, float(c.get("fee_transfer_rate", DEFAULT_TRANSFER_RATE)))
    eff_slip = (
        max(0.0, float(c.get("fee_slippage", DEFAULT_LIMIT_SLIPPAGE)))
        if slippage is None
        else max(0.0, float(slippage))
    )
    comm_each = max(amt * comm_rate, min_comm)
    comm_yuan = comm_each * 2.0
    stamp_yuan = amt * stamp_rate
    transfer_yuan = amt * transfer_rate * 2.0
    slip_yuan = amt * eff_slip * 2.0
    fee_yuan = comm_yuan + stamp_yuan + transfer_yuan
    tot_yuan = fee_yuan + slip_yuan
    return {
        "notional": amt,
        "is_etf": etf,
        "commission_yuan": comm_yuan,
        "stamp_yuan": stamp_yuan,
        "transfer_yuan": transfer_yuan,
        "slippage_yuan": slip_yuan,
        "total_yuan": tot_yuan,
        "fee_only_pct": fee_yuan / amt,
        "total_pct": tot_yuan / amt,
    }


def round_trip_pct(
    cfg: dict | None,
    price: float | None = None,
    shares: int | None = None,
    slippage: float | None = None,
    code: str | None = None,
) -> float:
    """一次完整做T的往返成本比例；默认采用用户真实限价挂单口径（slippage=cfg.fee_slippage，默认 0.0）。"""
    return float(fee_breakdown(cfg, price=price, shares=shares, slippage=slippage, code=code)["total_pct"])


def stress_round_trip_pct(
    cfg: dict | None,
    price: float | None = None,
    shares: int | None = None,
    code: str | None = None,
) -> float:
    """含双边滑点压力测试口径（默认单边 0.10%，双边 0.20%），供双口径对照。"""
    c = cfg or {}
    stress = float(c.get("fee_stress_slippage", DEFAULT_STRESS_SLIPPAGE))
    return round_trip_pct(c, price=price, shares=shares, slippage=stress, code=code)
