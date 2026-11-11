"""按目标权重调仓 —— 把模型输出的组合落到模拟盘上.

`engine.py` 那套是「最多 5 个仓位、金额建仓、死叉清空」，适配 MA20 那种全进全出
策略。模型给的是几十只票的目标权重，需要另一条执行路径。

执行顺序刻意是**先卖后买**：卖出先回笼现金，买入才不会因为现金不足被大面积拒单。

所有 A股 约束都由 `PaperAccount` 的原语保证（T+1 可卖、涨跌停、整手、费用），
这里只负责算差额和排序。买不进的（涨停/现金不足）会如实记在 `rejected` 里，
**不会被静默吞掉** —— 今天已经吃够静默失败的亏了。
"""

from __future__ import annotations

from ..log import get_logger

logger = get_logger(__name__)

LOT = 100


def to_paper_symbol(symbol: str) -> str:
    """'SH600519' / '600519.SS' / '600519' -> '600519'（模拟盘用 6 位裸代码）。"""
    digits = "".join(ch for ch in str(symbol) if ch.isdigit())
    return digits[-6:].zfill(6) if digits else str(symbol)


def plan(account, date: str, target_weights: dict[str, float],
         price_map: dict[str, float], cash_buffer: float = 0.05) -> dict:
    """算调仓清单，不下单。

    Args:
        target_weights: {symbol: weight}，权重和应 ≈ 1
        price_map: {6位代码: 现价}
        cash_buffer: 预留现金比例，避免把仓位顶到 100% 后买不动

    Returns dict(sells=[...], buys=[...], equity=..., investable=...)
    """
    positions = account.positions
    pos_value = sum(p["shares"] * price_map.get(sym, p["avg_cost"])
                    for sym, p in positions.items())
    equity = account.cash + pos_value
    investable = equity * (1.0 - cash_buffer)

    # 目标权重的键可能是 'SH600519' 这种 qlib 格式，先统一成 6 位代码，
    # 否则后面按权重排序会全部查不到（买单顺序失效，现金不足时保不住大仓位）
    weights = {to_paper_symbol(raw): w for raw, w in target_weights.items()}

    targets: dict[str, int] = {}
    for sym, w in weights.items():
        px = price_map.get(sym)
        if not px or px <= 0 or w <= 0:
            continue
        targets[sym] = int(investable * w / px // LOT * LOT)

    sells, buys = [], []
    for sym, p in positions.items():
        want = targets.get(sym, 0)
        if want < p["shares"]:
            sells.append({"symbol": sym, "shares": p["shares"] - want,
                          "price": price_map.get(sym), "target_shares": want})
    for sym, want in targets.items():
        held = positions.get(sym, {}).get("shares", 0)
        if want > held:
            buys.append({"symbol": sym, "shares": want - held,
                         "price": price_map.get(sym), "target_shares": want,
                         "weight": weights.get(sym, 0)})

    # 买单按目标权重从大到小，现金不够时优先保证权重最大的仓位
    buys.sort(key=lambda b: -(b["weight"] or 0))
    return {"equity": equity, "investable": investable,
            "sells": sells, "buys": buys, "targets": targets}


def execute(account, date: str, target_weights: dict[str, float],
            spots: dict[str, dict], cash_buffer: float = 0.05,
            dry_run: bool = False) -> dict:
    """执行调仓。`spots` 是 {6位代码: 腾讯快照}，用来取现价和涨跌停价。"""
    price_map = {sym: s.get("最新价") for sym, s in spots.items() if s.get("最新价")}
    p = plan(account, date, target_weights, price_map, cash_buffer)

    filled, rejected = [], []
    if dry_run:
        return {**p, "filled": filled, "rejected": rejected, "dry_run": True}

    def _limits(sym: str) -> tuple[float | None, float | None]:
        s = spots.get(sym) or {}
        return (s.get("涨停价") or None), (s.get("跌停价") or None)

    for od in p["sells"]:
        lu, ld = _limits(od["symbol"])
        res = account.sell_shares(date, od["symbol"], od["price"], od["shares"],
                                  limit_up=lu, limit_down=ld)
        (filled if res else rejected).append(
            res or {**od, "side": "SELL", "reason": account.last_reject})

    for od in p["buys"]:
        lu, ld = _limits(od["symbol"])
        res = account.buy_shares(date, od["symbol"], od["price"], od["shares"],
                                 limit_up=lu, limit_down=ld)
        (filled if res else rejected).append(
            res or {**od, "side": "BUY", "reason": account.last_reject})

    logger.info("调仓完成: 成交 %d 笔，被拒 %d 笔，剩余现金 %.2f",
                len(filled), len(rejected), account.cash)
    return {**p, "filled": filled, "rejected": rejected, "dry_run": False}


def format_report(res: dict) -> str:
    lines = [f"总权益 {res['equity']:,.0f}   可投 {res['investable']:,.0f}   "
             f"计划 卖{len(res['sells'])}笔 / 买{len(res['buys'])}笔"]
    if res.get("dry_run"):
        lines.append("（dry-run，未下单）")
    for od in res.get("filled", []):
        lines.append(f"  ✅ {od['side']:<5} {od['symbol']} {od['shares']:>6}股 @{od['price']:>9.3f}")
    for od in res.get("rejected", []):
        lines.append(f"  ❌ {od.get('side','?'):<5} {od['symbol']} {od['shares']:>6}股 "
                     f"— {od.get('reason')}")
    return "\n".join(lines)
