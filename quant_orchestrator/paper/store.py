"""Paper trading persistence layer (SQLite).

Stores signals, orders, positions, trades, and daily equity snapshots.
All dates are 'YYYY-MM-DD' strings. Single-file DB under data/paper_trading.db.

两个 A股 特有的约束落在这一层：
  - `positions.available` / `avail_date` —— T+1 可卖股数（当日买入不可卖）。
  - `t_trades.open_cost` / `close_cost` —— 做T盈亏从库里重算，不依赖进程内存。
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path

from . import fees

DB_PATH = Path(__file__).resolve().parents[2] / "data" / "paper_trading.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS account_meta (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_date TEXT NOT NULL,
    symbol TEXT NOT NULL,
    decision TEXT,
    direction TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'rule',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(trade_date, symbol, mode)
);

CREATE TABLE IF NOT EXISTS orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_date TEXT NOT NULL,
    exec_date TEXT,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    shares INTEGER NOT NULL DEFAULT 0,
    price REAL,
    amount REAL,
    cost REAL,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS positions (
    symbol TEXT PRIMARY KEY,
    shares INTEGER NOT NULL,
    avg_cost REAL NOT NULL,
    open_date TEXT NOT NULL,
    available INTEGER,
    avail_date TEXT
);

CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    shares INTEGER NOT NULL,
    price REAL NOT NULL,
    pnl REAL,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS equity_snapshots (
    date TEXT PRIMARY KEY,
    cash REAL NOT NULL,
    position_value REAL NOT NULL,
    total_equity REAL NOT NULL,
    benchmark REAL
);

CREATE TABLE IF NOT EXISTS t_trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    symbol TEXT NOT NULL,
    direction TEXT NOT NULL,
    open_time TEXT NOT NULL,
    open_price REAL NOT NULL,
    shares INTEGER NOT NULL,
    close_time TEXT,
    close_price REAL,
    pnl REAL,
    status TEXT NOT NULL DEFAULT 'open',
    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
    open_cost REAL,
    close_cost REAL,
    note TEXT
);
"""

# Columns added after the original schema shipped. Applied in-place on open so an
# existing paper_trading.db keeps its history.
_ADDED_COLUMNS: dict[str, list[tuple[str, str]]] = {
    "positions": [("available", "INTEGER"), ("avail_date", "TEXT")],
    "t_trades": [("open_cost", "REAL"), ("close_cost", "REAL"), ("note", "TEXT")],
}


@contextmanager
def get_conn() -> sqlite3.Connection:
    """每次操作一个短命连接，用完即关。

    sqlite3 的 `with conn` 只 commit/rollback、**不关闭连接**；若靠它，长回放
    （几百上千个交易日）会累积数万个打开的连接，把文件句柄耗尽后进程直接崩
    （无 Python traceback）。所以这里做成 contextmanager，退出时显式 close。
    """
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def _migrate(conn: sqlite3.Connection) -> None:
    for table, cols in _ADDED_COLUMNS.items():
        have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, decl in cols:
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(_SCHEMA)
        _migrate(conn)
    repair_legacy_t_pnl()


def reset_db() -> None:
    """Drop all paper trading data (dangerous, caller must confirm)."""
    with get_conn() as conn:
        for t in ("signals", "orders", "positions", "trades", "equity_snapshots", "t_trades", "account_meta"):
            conn.execute(f"DROP TABLE IF EXISTS {t}")
        conn.executescript(_SCHEMA)


# ------------------------------------------------------------------ #
# meta
# ------------------------------------------------------------------ #
def set_meta(key: str, value: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO account_meta(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )


def get_meta(key: str, default: str | None = None) -> str | None:
    with get_conn() as conn:
        row = conn.execute("SELECT value FROM account_meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default


# ------------------------------------------------------------------ #
# signals
# ------------------------------------------------------------------ #
def add_signal(trade_date: str, symbol: str, decision: str, direction: str, mode: str = "rule") -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO signals(trade_date,symbol,decision,direction,mode) VALUES(?,?,?,?,?) "
            "ON CONFLICT(trade_date,symbol,mode) DO UPDATE SET decision=excluded.decision, direction=excluded.direction",
            (trade_date, symbol, decision, direction, mode),
        )


def signal_exists(trade_date: str, symbol: str, mode: str = "rule") -> bool:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT 1 FROM signals WHERE trade_date=? AND symbol=? AND mode=?",
            (trade_date, symbol, mode),
        ).fetchone()
        return row is not None


def get_signal(trade_date: str, symbol: str, mode: str = "rule") -> dict | None:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM signals WHERE trade_date=? AND symbol=? AND mode=?",
            (trade_date, symbol, mode),
        ).fetchone()
        return dict(row) if row else None


# ------------------------------------------------------------------ #
# orders
# ------------------------------------------------------------------ #
def add_order(created_date: str, symbol: str, side: str) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO orders(created_date,symbol,side,status) VALUES(?,?,?,'pending')",
            (created_date, symbol, side),
        )
        return int(cur.lastrowid)


def pending_orders() -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM orders WHERE status='pending'").fetchall()
        return [dict(r) for r in rows]


def fill_order(order_id: int, exec_date: str, shares: int, price: float, amount: float, cost: float) -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE orders SET exec_date=?, shares=?, price=?, amount=?, cost=?, status='filled' WHERE id=?",
            (exec_date, shares, price, amount, cost, order_id),
        )


def cancel_order(order_id: int) -> None:
    with get_conn() as conn:
        conn.execute("UPDATE orders SET status='cancelled' WHERE id=?", (order_id,))


# ------------------------------------------------------------------ #
# positions
# ------------------------------------------------------------------ #
def get_positions() -> dict[str, dict]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM positions").fetchall()
        return {r["symbol"]: dict(r) for r in rows}


def upsert_position(symbol: str, shares: int, avg_cost: float, open_date: str,
                    available: int | None = None, avail_date: str | None = None) -> None:
    """Write a position. `available`/`avail_date` carry the T+1 sellable count
    for that specific date; pass both or neither."""
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO positions(symbol,shares,avg_cost,open_date,available,avail_date) "
            "VALUES(?,?,?,?,?,?) "
            "ON CONFLICT(symbol) DO UPDATE SET shares=excluded.shares, avg_cost=excluded.avg_cost, "
            "available=excluded.available, avail_date=excluded.avail_date",
            (symbol, shares, avg_cost, open_date, available, avail_date),
        )


def sellable_shares(symbol: str, date: str) -> int:
    """T+1 可卖股数。

    `available` 只对 `avail_date` 当天有效；换一天后昨仓全部解锁，直接返回 shares。
    老数据（两列为 NULL）也走这条路径，行为等同于全部可卖。
    """
    pos = get_positions().get(symbol)
    if not pos:
        return 0
    if pos.get("avail_date") == date and pos.get("available") is not None:
        return max(0, int(pos["available"]))
    return int(pos["shares"])


def delete_position(symbol: str) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM positions WHERE symbol=?", (symbol,))


# ------------------------------------------------------------------ #
# trades
# ------------------------------------------------------------------ #
def add_trade(date: str, symbol: str, side: str, shares: int, price: float, pnl: float | None) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO trades(date,symbol,side,shares,price,pnl) VALUES(?,?,?,?,?,?)",
            (date, symbol, side, shares, price, pnl),
        )


def get_trades(limit: int = 50) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM trades ORDER BY date DESC, id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]


# ------------------------------------------------------------------ #
# equity snapshots
# ------------------------------------------------------------------ #
def add_snapshot(date: str, cash: float, position_value: float, total_equity: float, benchmark: float | None) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO equity_snapshots(date,cash,position_value,total_equity,benchmark) VALUES(?,?,?,?,?) "
            "ON CONFLICT(date) DO UPDATE SET cash=excluded.cash, position_value=excluded.position_value, "
            "total_equity=excluded.total_equity, benchmark=excluded.benchmark",
            (date, cash, position_value, total_equity, benchmark),
        )


def get_snapshots() -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM equity_snapshots ORDER BY date").fetchall()
        return [dict(r) for r in rows]


def last_snapshot_date() -> str | None:
    with get_conn() as conn:
        row = conn.execute("SELECT MAX(date) AS d FROM equity_snapshots").fetchone()
        return row["d"] if row and row["d"] else None


# ------------------------------------------------------------------ #
# t_trades (做T legs: open=正T卖/反T买, close=买回/卖出)
# ------------------------------------------------------------------ #
def add_t_open(date: str, symbol: str, direction: str, open_time: str,
               open_price: float, shares: int, open_cost: float) -> int:
    """Record an opening T leg. `open_price` MUST be the execution price (slippage
    applied) and `open_cost` its fee — the close side recomputes P&L from these."""
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO t_trades(date,symbol,direction,open_time,open_price,shares,open_cost,status) "
            "VALUES(?,?,?,?,?,?,?,'open')",
            (date, symbol, direction, open_time, open_price, shares, open_cost),
        )
        return int(cur.lastrowid)


def close_t(t_id: int, close_time: str, close_price: float, close_cost: float, pnl: float) -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE t_trades SET close_time=?, close_price=?, close_cost=?, pnl=?, status='closed' "
            "WHERE id=?",
            (close_time, close_price, close_cost, pnl, t_id),
        )


def carry_t(t_id: int, note: str | None = None) -> None:
    """Mark an unclosed T leg as carried overnight. The base position stays
    shifted by `shares`, so callers must surface this to the user."""
    with get_conn() as conn:
        conn.execute("UPDATE t_trades SET status='carried', note=? WHERE id=?", (note, t_id))


def open_t_trades(symbol: str | None = None) -> list[dict]:
    with get_conn() as conn:
        if symbol:
            rows = conn.execute(
                "SELECT * FROM t_trades WHERE status='open' AND symbol=?", (symbol,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM t_trades WHERE status='open'").fetchall()
        return [dict(r) for r in rows]


def carried_t_trades() -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM t_trades WHERE status='carried' ORDER BY id").fetchall()
        return [dict(r) for r in rows]


def get_t_trades(limit: int = 50) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM t_trades ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]


def t_leg_pnl(leg: dict, close_price: float, close_cost: float) -> float:
    """净盈亏 = 毛价差 − 开仓费 − 平仓费，全部取自 `leg` 这一行。

    刻意不依赖任何进程内状态：引擎重启后仍然算得出正确的盈亏。
    正T 先卖后买（跌了才赚），反T 先买后卖（涨了才赚）。
    """
    shares = int(leg["shares"])
    open_price = float(leg["open_price"])
    open_cost = float(leg["open_cost"] or 0.0)
    if leg["direction"] == "positive":
        gross = (open_price - close_price) * shares
    else:
        gross = (close_price - open_price) * shares
    return gross - open_cost - close_cost


# ------------------------------------------------------------------ #
# legacy repair
# ------------------------------------------------------------------ #
_REPAIR_FLAG = "t_pnl_repair_v1"


def repair_legacy_t_pnl() -> int:
    """Recompute P&L for T legs written before costs were persisted.

    Those rows stored the *quote* price rather than the fill price, and their
    P&L came from an in-memory dict that was lost on restart — so a leg closed
    by a different process silently recorded 0. Rebuild both sides from the
    matching SELL_T/BUY_T rows in `trades`. Runs once, then latches a meta flag.
    """
    if get_meta(_REPAIR_FLAG):
        return 0

    fixed = 0
    with get_conn() as conn:
        _migrate(conn)   # 允许单独调用，不必先走 init_db()
        rows = conn.execute(
            "SELECT * FROM t_trades WHERE status='closed' AND open_cost IS NULL").fetchall()
        for r in rows:
            open_side = "SELL_T" if r["direction"] == "positive" else "BUY_T"
            close_side = "BUY_T" if r["direction"] == "positive" else "SELL_T"
            opens = conn.execute(
                "SELECT price FROM trades WHERE date=? AND symbol=? AND side=? AND shares=?",
                (r["date"], r["symbol"], open_side, r["shares"])).fetchall()
            closes = conn.execute(
                "SELECT price FROM trades WHERE date=? AND symbol=? AND side=? AND shares=?",
                (r["date"], r["symbol"], close_side, r["shares"])).fetchall()
            if len(opens) != 1 or len(closes) != 1:
                continue  # ambiguous match — leave it for manual review
            open_px = float(opens[0]["price"])
            close_px = float(closes[0]["price"])
            if r["direction"] == "positive":
                open_cost = fees.sell_cost(open_px * r["shares"])
                close_cost = fees.buy_cost(close_px * r["shares"])
            else:
                open_cost = fees.buy_cost(open_px * r["shares"])
                close_cost = fees.sell_cost(close_px * r["shares"])
            leg = {"shares": r["shares"], "open_price": open_px,
                   "open_cost": open_cost, "direction": r["direction"]}
            pnl = t_leg_pnl(leg, close_px, close_cost)
            conn.execute(
                "UPDATE t_trades SET open_price=?, close_price=?, open_cost=?, close_cost=?, "
                "pnl=?, note=? WHERE id=?",
                (open_px, close_px, round(open_cost, 2), round(close_cost, 2), round(pnl, 2),
                 "盈亏由成交记录重算(repair_v1)", r["id"]),
            )
            fixed += 1

    set_meta(_REPAIR_FLAG, "1")
    return fixed
