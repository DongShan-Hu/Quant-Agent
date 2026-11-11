"""A股交易成本与撮合约束 — 单一事实来源.

account / intraday / 未来的分钟级回测器都从这里取费率，避免各处硬编码漂移。

往返摩擦 ≈ 佣金 0.025%×2 + 印花税 0.05% + 滑点 0.1%×2 ≈ 0.30%。
做T的目标利润必须显著高于它，否则做得越勤亏得越多 —— 用 `breakeven_move_pct()`
在开仓前自查。
"""

from __future__ import annotations

COMMISSION_RATE = 0.00025   # 佣金费率（双边）
MIN_COMMISSION = 5.0        # 单笔最低佣金
STAMP_DUTY = 0.0005         # 印花税（仅卖出）
SLIPPAGE = 0.001            # 滑点（单边）

PRICE_EPS = 1e-6            # 与涨跌停价做浮点比较时的容差


def buy_cost(amount: float) -> float:
    return max(amount * COMMISSION_RATE, MIN_COMMISSION)


def sell_cost(amount: float) -> float:
    return max(amount * COMMISSION_RATE, MIN_COMMISSION) + amount * STAMP_DUTY


def round_trip_cost(amount: float) -> float:
    """一次完整做T（开仓+平仓）的手续费，不含滑点。"""
    return buy_cost(amount) + sell_cost(amount)


def breakeven_move_pct(price: float, shares: int) -> float:
    """做T保本所需的价格波动比例（含双边滑点）。目标利润低于它必然亏损。"""
    amount = price * shares
    if amount <= 0:
        return float("inf")
    return round_trip_cost(amount) / amount + 2 * SLIPPAGE


# --------------------------------------------------------------------------- #
# 成本是资金的函数，不是常数
# --------------------------------------------------------------------------- #
# 5 元最低佣金意味着**同一个策略在不同账户规模下成本完全不同**。
# 研究代码里写死一个 `COST_ROUND_TRIP = 0.0015` 等于偷偷假定了一个账户规模
# （0.15% 反解出来是单笔 1 万元，TOPN=50 就是 50 万本金），而且连 SLIPPAGE
# 都没含。15 万本金分 50 只 = 单笔 3000 元，往返 0.38%，是写死值的 2.6 倍。
# —— 这不是一个可调参数，是一个错误假设。见 LESSONS.md 4.3。

LOT_SIZE = 100              # 一手 = 100 股；买入必须整手，这是 topn 的物理上限


def floor_binds_below() -> float:
    """低于这个单笔金额，5 元最低佣金就开始主导成本。= 5/0.00025 = 2 万元。"""
    return MIN_COMMISSION / COMMISSION_RATE


def round_trip_pct(amount: float, slippage: float = SLIPPAGE) -> float:
    """一次往返的总摩擦占名义金额的比例（含双边滑点）。

    `amount` 越小，最低佣金占比越高 —— 所以调用方必须传真实的单笔金额，
    不能传一个"典型值"。默认滑点取 fees.SLIPPAGE（纸上交易实际在用的那个），
    传 0 才是"只算手续费"。
    """
    if amount <= 0:
        return float("inf")
    return round_trip_cost(amount) / amount + 2.0 * slippage


def lot_value(price: float) -> float:
    """一手的市值。A 股最小买入单位。"""
    return price * LOT_SIZE


def max_names(capital: float, median_lot_value: float, min_lots: int = 3) -> int:
    """一手约束下，这笔资金最多能分散到几只票。

    `min_lots` 是每只票至少买几手 —— 只买 1 手的话，权重由价格而非打分决定，
    组合会被低价股主导。取 3 手是为了让仓位还有调整余度。
    """
    if capital <= 0 or median_lot_value <= 0:
        return 0
    return int(capital // (median_lot_value * max(min_lots, 1)))
