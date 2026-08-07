"""Paper trading persistence layer (SQLite).

Stores signals, orders, positions, trades, and daily equity snapshots.
All dates are 'YYYY-MM-DD' strings. Single-file DB under data/paper_trading.db.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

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
    open_date TEXT NOT NULL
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
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);
"""


def get_conn() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with get_conn() as conn:
        conn.executescript(_SCHEMA)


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


def upsert_position(symbol: str, shares: int, avg_cost: float, open_date: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO positions(symbol,shares,avg_cost,open_date) VALUES(?,?,?,?) "
            "ON CONFLICT(symbol) DO UPDATE SET shares=excluded.shares, avg_cost=excluded.avg_cost",
            (symbol, shares, avg_cost, open_date),
        )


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
               open_price: float, shares: int) -> int:
    with get_conn() as conn:
        cur = conn.execute(
            "INSERT INTO t_trades(date,symbol,direction,open_time,open_price,shares,status) "
            "VALUES(?,?,?,?,?,?,'open')",
            (date, symbol, direction, open_time, open_price, shares),
        )
        return int(cur.lastrowid)


def close_t(t_id: int, close_time: str, close_price: float, pnl: float) -> None:
    with get_conn() as conn:
        conn.execute(
            "UPDATE t_trades SET close_time=?, close_price=?, pnl=?, status='closed' WHERE id=?",
            (close_time, close_price, pnl, t_id),
        )


def carry_t(t_id: int) -> None:
    """Mark an unclosed T leg as carried overnight (position change stays)."""
    with get_conn() as conn:
        conn.execute("UPDATE t_trades SET status='carried' WHERE id=?", (t_id,))


def open_t_trades(symbol: str | None = None) -> list[dict]:
    with get_conn() as conn:
        if symbol:
            rows = conn.execute(
                "SELECT * FROM t_trades WHERE status='open' AND symbol=?", (symbol,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM t_trades WHERE status='open'").fetchall()
        return [dict(r) for r in rows]


def get_t_trades(limit: int = 50) -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM t_trades ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]
