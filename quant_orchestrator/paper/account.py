"""Paper trading virtual account (A-share rules).

Conventions:
  - Long-only (retail A-share cannot short).
  - Min order 100 shares (一手).
  - Costs: commission 0.025% (min ¥5) both sides; stamp duty 0.05% sell-only;
    slippage 0.1% applied to execution price.
  - Buy sizing: caller passes a target market value; we round down to lots
    and shrink further if cash is insufficient.
"""

from __future__ import annotations

from . import store

COMMISSION_RATE = 0.00025
MIN_COMMISSION = 5.0
STAMP_DUTY = 0.0005
SLIPPAGE = 0.001

DEFAULT_CAPITAL = 1_000_000.0


def _buy_cost(amount: float) -> float:
    return max(amount * COMMISSION_RATE, MIN_COMMISSION)


def _sell_cost(amount: float) -> float:
    return max(amount * COMMISSION_RATE, MIN_COMMISSION) + amount * STAMP_DUTY


class PaperAccount:
    """Cash + positions backed by the store. One instance per process is fine."""

    def __init__(self, initial_capital: float = DEFAULT_CAPITAL):
        store.init_db()
        if store.get_meta("cash") is None:
            store.set_meta("cash", f"{initial_capital:.2f}")
            store.set_meta("initial_capital", f"{initial_capital:.2f}")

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

    def position_value(self, price_map: dict[str, float]) -> float:
        total = 0.0
        for sym, pos in self.positions.items():
            px = price_map.get(sym)
            if px:
                total += pos["shares"] * px
        return total

    def total_equity(self, price_map: dict[str, float]) -> float:
        return self.cash + self.position_value(price_map)

    # ---------------- execution ---------------- #
    def buy(self, date: str, symbol: str, open_price: float, target_value: float) -> dict | None:
        """Buy `target_value` worth of `symbol` at open+slippage. Returns order dict or None."""
        if symbol in self.positions:
            return None  # already held, no pyramiding
        exec_price = open_price * (1 + SLIPPAGE)
        shares = int(target_value / exec_price / 100) * 100
        # shrink to affordable
        while shares >= 100:
            amount = shares * exec_price
            cost = _buy_cost(amount)
            if amount + cost <= self.cash:
                break
            shares -= 100
        if shares < 100:
            return None

        amount = shares * exec_price
        cost = _buy_cost(amount)
        self.cash = self.cash - amount - cost
        store.upsert_position(symbol, shares, exec_price, date)
        store.add_trade(date, symbol, "BUY", shares, round(exec_price, 3), None)
        return {"symbol": symbol, "side": "BUY", "shares": shares,
                "price": round(exec_price, 3), "amount": amount, "cost": cost}

    def sell(self, date: str, symbol: str, open_price: float) -> dict | None:
        """Sell all shares of `symbol` at open-slippage. Returns order dict or None."""
        pos = self.positions.get(symbol)
        if not pos:
            return None
        exec_price = open_price * (1 - SLIPPAGE)
        shares = pos["shares"]
        amount = shares * exec_price
        cost = _sell_cost(amount)
        self.cash = self.cash + amount - cost
        pnl = (exec_price - pos["avg_cost"]) * shares - cost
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
    # 正T: 先卖后买(需底仓); 反T: 先买后卖(需现金)。卖出资金当日即时可用。

    def t_sell(self, dt: str, symbol: str, price: float, shares: int) -> dict | None:
        """正T开仓 or 反T平仓: 卖出 shares 股（可为部分底仓），成本价不变。"""
        pos = self.positions.get(symbol)
        if not pos or pos["shares"] < shares or shares < 100:
            return None
        exec_price = price * (1 - SLIPPAGE)
        amount = shares * exec_price
        cost = _sell_cost(amount)
        self.cash = self.cash + amount - cost
        remaining = pos["shares"] - shares
        if remaining > 0:
            store.upsert_position(symbol, remaining, pos["avg_cost"], pos["open_date"])
        else:
            store.delete_position(symbol)
        store.add_trade(dt[:10], symbol, "SELL_T", shares, round(exec_price, 3), None)
        return {"symbol": symbol, "side": "SELL_T", "shares": shares,
                "price": round(exec_price, 3), "amount": amount, "cost": cost}

    def t_buy(self, dt: str, symbol: str, price: float, shares: int) -> dict | None:
        """正T平仓(买回) or 反T开仓: 买入 shares 股，成本价不变。"""
        pos = self.positions.get(symbol)
        if shares < 100:
            return None
        exec_price = price * (1 + SLIPPAGE)
        amount = shares * exec_price
        cost = _buy_cost(amount)
        if amount + cost > self.cash:
            return None
        self.cash = self.cash - amount - cost
        if pos:
            store.upsert_position(symbol, pos["shares"] + shares, pos["avg_cost"], pos["open_date"])
        else:
            store.upsert_position(symbol, shares, exec_price, dt[:10])
        store.add_trade(dt[:10], symbol, "BUY_T", shares, round(exec_price, 3), None)
        return {"symbol": symbol, "side": "BUY_T", "shares": shares,
                "price": round(exec_price, 3), "amount": amount, "cost": cost}
