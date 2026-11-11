"""Paper trading virtual account (A-share rules).

Conventions:
  - Long-only (retail A-share cannot short).
  - Min order 100 shares (一手).
  - **T+1**: shares bought today cannot be sold today. Tracked per position via
    `store.sellable_shares()`; every sell path checks it.
  - **涨跌停/停牌**: pass `limit_up`/`limit_down` from the live snapshot and the
    account refuses to buy at the ceiling / sell at the floor, and never lets
    slippage push a fill through either bound.
  - Costs live in `fees.py` (commission both sides, stamp duty sell-only,
    slippage on the fill price).
  - Buy sizing: caller passes a target market value; we round down to lots
    and shrink further if cash is insufficient.

Every order method returns an order dict, or None with the reason in
`account.last_reject` — silent Nones were how the T+1 hole stayed invisible.
"""

from __future__ import annotations

from ..log import get_logger
from . import fees, store

logger = get_logger(__name__)

# Re-exported for callers that referenced them here before fees.py existed.
COMMISSION_RATE = fees.COMMISSION_RATE
MIN_COMMISSION = fees.MIN_COMMISSION
STAMP_DUTY = fees.STAMP_DUTY
SLIPPAGE = fees.SLIPPAGE

DEFAULT_CAPITAL = 1_000_000.0


def _buy_cost(amount: float) -> float:
    return fees.buy_cost(amount)


def _sell_cost(amount: float) -> float:
    return fees.sell_cost(amount)


class PaperAccount:
    """Cash + positions backed by the store. One instance per process is fine."""

    def __init__(self, initial_capital: float = DEFAULT_CAPITAL):
        store.init_db()
        if store.get_meta("cash") is None:
            store.set_meta("cash", f"{initial_capital:.2f}")
            store.set_meta("initial_capital", f"{initial_capital:.2f}")
        self.last_reject: str | None = None

    # ---------------- state ---------------- #
    @property
    def cash(self) -> float:
        return float(store.get_meta("cash", "0"))

    @cash.setter
    def cash(self, v: float) -> None:
        store.set_meta("cash", f"{v:.2f}")

    @property
    def initial_capital(self) -> float:
        return float(store.get_meta("initial_capital", str(DEFAULT_CAPITAL)))

    @property
    def positions(self) -> dict[str, dict]:
        return store.get_positions()

    def sellable(self, symbol: str, date: str) -> int:
        """Shares of `symbol` that may be sold on `date` (T+1 aware)."""
        return store.sellable_shares(symbol, date)

    def position_value(self, price_map: dict[str, float]) -> float:
        total = 0.0
        for sym, pos in self.positions.items():
            px = price_map.get(sym)
            if px:
                total += pos["shares"] * px
        return total

    def total_equity(self, price_map: dict[str, float]) -> float:
        return self.cash + self.position_value(price_map)

    # ---------------- order validation ---------------- #
    def _reject(self, why: str) -> None:
        self.last_reject = why
        logger.warning("下单被拒: %s", why)
        return None

    def _buy_price(self, symbol: str, price: float, limit_up: float | None) -> float | None:
        """Fill price for a buy, or None (reason latched) if it can't trade."""
        if not price or price <= 0:
            return self._reject(f"{symbol} 无有效报价，疑似停牌")
        if limit_up and price >= limit_up - fees.PRICE_EPS:
            return self._reject(f"{symbol} 已封涨停 {limit_up}，买不到")
        exec_price = price * (1 + fees.SLIPPAGE)
        if limit_up:
            exec_price = min(exec_price, limit_up)   # 滑点不能穿过涨停
        return exec_price

    def _sell_price(self, symbol: str, price: float, limit_down: float | None) -> float | None:
        if not price or price <= 0:
            return self._reject(f"{symbol} 无有效报价，疑似停牌")
        if limit_down and price <= limit_down + fees.PRICE_EPS:
            return self._reject(f"{symbol} 已封跌停 {limit_down}，卖不掉")
        exec_price = price * (1 - fees.SLIPPAGE)
        if limit_down:
            exec_price = max(exec_price, limit_down)
        return exec_price

    def _check_t1(self, symbol: str, date: str, shares: int) -> bool:
        avail = store.sellable_shares(symbol, date)
        if avail < shares:
            self._reject(f"T+1 限制: {symbol} 当日可卖 {avail} 股 < 委托 {shares} 股"
                         f"（当日买入的股份次日才能卖）")
            return False
        return True

    # ---------------- execution ---------------- #
    def buy(self, date: str, symbol: str, open_price: float, target_value: float,
            limit_up: float | None = None, limit_down: float | None = None) -> dict | None:
        """Buy `target_value` worth of `symbol` at open+slippage. Returns order dict or None."""
        self.last_reject = None
        if symbol in self.positions:
            return self._reject(f"{symbol} 已持仓，不加仓")
        exec_price = self._buy_price(symbol, open_price, limit_up)
        if exec_price is None:
            return None

        shares = int(target_value / exec_price / 100) * 100
        # shrink to affordable
        while shares >= 100:
            amount = shares * exec_price
            cost = _buy_cost(amount)
            if amount + cost <= self.cash:
                break
            shares -= 100
        if shares < 100:
            return self._reject(f"{symbol} 资金不足，买不到 1 手（现金 {self.cash:.0f}）")

        amount = shares * exec_price
        cost = _buy_cost(amount)
        self.cash = self.cash - amount - cost
        # 当日买入 T+1 锁定：available 保持买入前的水平
        store.upsert_position(symbol, shares, exec_price, date, available=0, avail_date=date)
        store.add_trade(date, symbol, "BUY", shares, round(exec_price, 3), None)
        return {"symbol": symbol, "side": "BUY", "shares": shares,
                "price": round(exec_price, 3), "amount": amount, "cost": cost}

    def sell(self, date: str, symbol: str, open_price: float,
             limit_up: float | None = None, limit_down: float | None = None) -> dict | None:
        """Sell all shares of `symbol` at open-slippage. Returns order dict or None."""
        self.last_reject = None
        pos = self.positions.get(symbol)
        if not pos:
            return self._reject(f"{symbol} 无持仓可卖")
        shares = pos["shares"]
        if not self._check_t1(symbol, date, shares):
            return None
        exec_price = self._sell_price(symbol, open_price, limit_down)
        if exec_price is None:
            return None

        amount = shares * exec_price
        cost = _sell_cost(amount)
        self.cash = self.cash + amount - cost
        pnl = (exec_price - pos["avg_cost"]) * shares - cost
        store.delete_position(symbol)
        store.add_trade(date, symbol, "SELL", shares, round(exec_price, 3), round(pnl, 2))
        return {"symbol": symbol, "side": "SELL", "shares": shares,
                "price": round(exec_price, 3), "amount": amount, "cost": cost,
                "pnl": round(pnl, 2)}

    # ---------------- 部分买卖（组合再平衡用） ---------------- #
    # buy()/sell() 是「按金额建仓、不加仓」和「一次清空」的封装，适配 MA20 那种
    # 全进全出策略。按目标权重调仓需要能买卖任意股数，所以另开两个原语。
    # 与做T的 t_buy/t_sell 的区别：这里会改变底仓成本价，并且实现盈亏计入 trades。

    def buy_shares(self, date: str, symbol: str, price: float, shares: int,
                   limit_up: float | None = None, limit_down: float | None = None) -> dict | None:
        """买入指定股数，加权更新成本价。"""
        self.last_reject = None
        shares = int(shares // 100 * 100)
        if shares < 100:
            return self._reject(f"{symbol} 委托 {shares} 股不足 1 手")
        exec_price = self._buy_price(symbol, price, limit_up)
        if exec_price is None:
            return None

        amount = shares * exec_price
        cost = _buy_cost(amount)
        if amount + cost > self.cash:
            return self._reject(f"{symbol} 现金 {self.cash:.0f} 不足以买入 {shares} 股")
        self.cash = self.cash - amount - cost

        pos = self.positions.get(symbol)
        avail_before = store.sellable_shares(symbol, date)
        if pos:
            new_shares = pos["shares"] + shares
            new_cost = (pos["avg_cost"] * pos["shares"] + exec_price * shares) / new_shares
            store.upsert_position(symbol, new_shares, new_cost, pos["open_date"],
                                  available=avail_before, avail_date=date)
        else:
            store.upsert_position(symbol, shares, exec_price, date, available=0, avail_date=date)
        store.add_trade(date, symbol, "BUY", shares, round(exec_price, 3), None)
        return {"symbol": symbol, "side": "BUY", "shares": shares,
                "price": round(exec_price, 3), "amount": amount, "cost": cost}

    def sell_shares(self, date: str, symbol: str, price: float, shares: int,
                    limit_up: float | None = None, limit_down: float | None = None) -> dict | None:
        """卖出指定股数（T+1 校验），成本价不变，实现盈亏记进 trades。"""
        self.last_reject = None
        pos = self.positions.get(symbol)
        if not pos:
            return self._reject(f"{symbol} 无持仓可卖")
        shares = int(min(shares, pos["shares"]) // 100 * 100)
        if shares < 100:
            return self._reject(f"{symbol} 可卖不足 1 手")
        if not self._check_t1(symbol, date, shares):
            return None
        exec_price = self._sell_price(symbol, price, limit_down)
        if exec_price is None:
            return None

        amount = shares * exec_price
        cost = _sell_cost(amount)
        self.cash = self.cash + amount - cost
        pnl = (exec_price - pos["avg_cost"]) * shares - cost
        remaining = pos["shares"] - shares
        avail_after = store.sellable_shares(symbol, date) - shares
        if remaining > 0:
            store.upsert_position(symbol, remaining, pos["avg_cost"], pos["open_date"],
                                  available=avail_after, avail_date=date)
        else:
            store.delete_position(symbol)
        store.add_trade(date, symbol, "SELL", shares, round(exec_price, 3), round(pnl, 2))
        return {"symbol": symbol, "side": "SELL", "shares": shares,
                "price": round(exec_price, 3), "amount": amount, "cost": cost,
                "pnl": round(pnl, 2)}

    # ---------------- settlement ---------------- #
    def settle(self, date: str, price_map: dict[str, float], benchmark: float | None) -> dict:
        """Mark to market at close and snapshot equity."""
        pos_val = self.position_value(price_map)
        total = self.cash + pos_val
        store.add_snapshot(date, self.cash, pos_val, total, benchmark)
        return {"date": date, "cash": self.cash, "position_value": pos_val,
                "total_equity": total, "benchmark": benchmark}

    # ---------------- 做T (intraday T with base position) ---------------- #
    # 规则: 做T不改变底仓成本价(avg_cost)，T的盈亏单独记 t_trades.pnl。
    # 正T: 先卖后买(需昨仓可卖); 反T: 先买后卖(卖的也是昨仓)。卖出资金当日即时可用。

    def t_sell(self, dt: str, symbol: str, price: float, shares: int,
               limit_up: float | None = None, limit_down: float | None = None) -> dict | None:
        """正T开仓 or 反T平仓: 卖出 shares 股（可为部分底仓），成本价不变。"""
        self.last_reject = None
        date = dt[:10]
        pos = self.positions.get(symbol)
        if not pos:
            return self._reject(f"{symbol} 无底仓，无法卖出做T")
        if shares < 100:
            return self._reject(f"{symbol} 委托 {shares} 股不足 1 手")
        if pos["shares"] < shares:
            return self._reject(f"{symbol} 持仓 {pos['shares']} 股 < 委托 {shares} 股")
        if not self._check_t1(symbol, date, shares):
            return None
        exec_price = self._sell_price(symbol, price, limit_down)
        if exec_price is None:
            return None

        amount = shares * exec_price
        cost = _sell_cost(amount)
        self.cash = self.cash + amount - cost
        avail_after = store.sellable_shares(symbol, date) - shares
        remaining = pos["shares"] - shares
        if remaining > 0:
            store.upsert_position(symbol, remaining, pos["avg_cost"], pos["open_date"],
                                  available=avail_after, avail_date=date)
        else:
            store.delete_position(symbol)
        store.add_trade(date, symbol, "SELL_T", shares, round(exec_price, 3), None)
        return {"symbol": symbol, "side": "SELL_T", "shares": shares,
                "price": round(exec_price, 3), "amount": amount, "cost": cost}

    def t_buy(self, dt: str, symbol: str, price: float, shares: int,
              limit_up: float | None = None, limit_down: float | None = None) -> dict | None:
        """正T平仓(买回) or 反T开仓: 买入 shares 股，成本价不变。"""
        self.last_reject = None
        date = dt[:10]
        if shares < 100:
            return self._reject(f"{symbol} 委托 {shares} 股不足 1 手")
        exec_price = self._buy_price(symbol, price, limit_up)
        if exec_price is None:
            return None

        amount = shares * exec_price
        cost = _buy_cost(amount)
        if amount + cost > self.cash:
            return self._reject(f"{symbol} 现金 {self.cash:.0f} 不足以买入 {shares} 股")
        self.cash = self.cash - amount - cost
        # 买回的股份当日不可卖：available 停留在买入前的水平
        avail_before = store.sellable_shares(symbol, date)
        pos = self.positions.get(symbol)
        if pos:
            store.upsert_position(symbol, pos["shares"] + shares, pos["avg_cost"], pos["open_date"],
                                  available=avail_before, avail_date=date)
        else:
            store.upsert_position(symbol, shares, exec_price, date, available=0, avail_date=date)
        store.add_trade(date, symbol, "BUY_T", shares, round(exec_price, 3), None)
        return {"symbol": symbol, "side": "BUY_T", "shares": shares,
                "price": round(exec_price, 3), "amount": amount, "cost": cost}
