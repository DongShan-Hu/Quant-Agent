"""记账（SQLite，data/ai_watch.db）：行情快照、每次唤醒 AI 的结果（批准和 PASS 都记）、推送日志。

收盘后对账：每条 AI 批准的信号，不管你有没有下单，都按 PDF 的纪律虚拟成交一次
（触发价成交，+1.1% 止盈 / -1.5% 止损 / 14:52 强平），统计「系统信号」的真实成功率；
你在网页上点了「已成交」的，另外按你的成交价统计「实际操作」的成功率。
"""
from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

from .settings import ROOT

DB_PATH = ROOT / "data" / "ai_watch.db"

# 引擎线程、推送 worker、/api/report 会同时碰同一个连接；SQLite 连接本身
# 不是线程安全的，所有读写都走这把锁。
LOCK = threading.RLock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS snapshots (
    ts TEXT NOT NULL, code TEXT NOT NULL, price REAL, chg REAL, volume REAL, amount REAL);
CREATE INDEX IF NOT EXISTS idx_snap ON snapshots(code, ts);
CREATE TABLE IF NOT EXISTS signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL, date TEXT NOT NULL, code TEXT NOT NULL, name TEXT,
    op TEXT, side TEXT, price REAL, target REAL, stop REAL, valid_until TEXT,
    ai_action TEXT, ai_score INTEGER, ai_reason TEXT, ai_note TEXT, ai_raw TEXT, ai_error TEXT,
    context TEXT, hist_n INTEGER, hist_win REAL,
    approved INTEGER DEFAULT 0, pushed INTEGER DEFAULT 0, state TEXT,
    fill_price REAL, fill_at TEXT, close_price REAL, close_at TEXT,
    v_result TEXT, v_net REAL, v_minutes REAL, graded INTEGER DEFAULT 0,
    cost_pct REAL, notional REAL, shares INTEGER,
    ai_state TEXT, asked_at TEXT, ai_ms INTEGER);
CREATE INDEX IF NOT EXISTS idx_sig ON signals(date, code);
CREATE INDEX IF NOT EXISTS idx_sig_graded ON signals(approved, graded, date);
CREATE TABLE IF NOT EXISTS push_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, title TEXT, channel TEXT, ok INTEGER, error TEXT, ms INTEGER);
"""

# 旧库是 CREATE TABLE IF NOT EXISTS 建出来的，不会自动加列；启动时补一次。
_MIGRATIONS = {
    "cost_pct": "REAL", "notional": "REAL", "shares": "INTEGER",
    "ai_state": "TEXT", "asked_at": "TEXT", "ai_ms": "INTEGER",
}


def _migrate(c: sqlite3.Connection) -> None:
    cols = {r[1] for r in c.execute("PRAGMA table_info(signals)")}
    for name, typ in _MIGRATIONS.items():
        if name not in cols:
            c.execute(f"ALTER TABLE signals ADD COLUMN {name} {typ}")
    c.commit()


def conn(path: Path | None = None) -> sqlite3.Connection:
    path = path or DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(path), check_same_thread=False)
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    _migrate(c)
    from .live_journal import init as init_live
    init_live(c)
    return c


def add_snapshots(c: sqlite3.Connection, ts: str, rows: list[tuple]) -> None:
    with LOCK:
        c.executemany("INSERT INTO snapshots(ts, code, price, chg, volume, amount) VALUES (?,?,?,?,?,?)",
                      [(ts, *r) for r in rows])
        c.commit()


def add_signal(c: sqlite3.Connection, **kw) -> int:
    with LOCK:
        cur = c.execute(f"INSERT INTO signals({','.join(kw)}) VALUES ({','.join('?' * len(kw))})",
                        list(kw.values()))
        c.commit()
        return int(cur.lastrowid)


def update_signal(c: sqlite3.Connection, sid: int, **kw) -> None:
    with LOCK:
        c.execute(f"UPDATE signals SET {','.join(f'{k}=?' for k in kw)} WHERE id=?", [*kw.values(), sid])
        c.commit()


def get_signal(c: sqlite3.Connection, sid: int) -> dict | None:
    with LOCK:
        r = c.execute("SELECT * FROM signals WHERE id=?", (sid,)).fetchone()
        return dict(r) if r else None


def signals_on(c: sqlite3.Connection, date: str, code: str | None = None,
               approved: bool | None = None) -> list[dict]:
    q, args = "SELECT * FROM signals WHERE date=?", [date]
    if code:
        q += " AND code=?"
        args.append(code)
    if approved is not None:
        q += " AND approved=?"
        args.append(int(approved))
    with LOCK:
        return [dict(r) for r in c.execute(q + " ORDER BY ts", args)]


def ungraded(c: sqlite3.Connection, before: str | None = None, limit: int = 200) -> list[dict]:
    """已批准但还没对账的信号；启动时补对账用。"""
    q, args = "SELECT * FROM signals WHERE approved=1 AND graded=0", []
    if before:
        q += " AND date<?"
        args.append(before)
    q += " ORDER BY date, ts LIMIT ?"
    args.append(limit)
    with LOCK:
        return [dict(r) for r in c.execute(q, args)]


def ungraded_dates(c: sqlite3.Connection, before: str | None = None, limit: int = 10) -> list[str]:
    q, args = "SELECT DISTINCT date FROM signals WHERE approved=1 AND graded=0", []
    if before:
        q += " AND date<?"
        args.append(before)
    q += " ORDER BY date DESC LIMIT ?"
    args.append(limit)
    with LOCK:
        return [r[0] for r in c.execute(q, args)]


def add_push_log(c: sqlite3.Connection, ts: str, title: str, results: list[dict]) -> None:
    with LOCK:
        if not results:
            c.execute("INSERT INTO push_log(ts, title, channel, ok, error, ms) VALUES (?,?,?,?,?,?)",
                      (ts, title, "终端", 1, "未配置推送通道，只在终端打印", 0))
        for r in results:
            c.execute("INSERT INTO push_log(ts, title, channel, ok, error, ms) VALUES (?,?,?,?,?,?)",
                      (ts, title, r["channel"], int(r["ok"]), r["error"], r["ms"]))
        c.commit()


def push_logs(c: sqlite3.Connection, limit: int = 30) -> list[dict]:
    with LOCK:
        return [dict(r) for r in c.execute("SELECT * FROM push_log ORDER BY id DESC LIMIT ?", (limit,))]


# --------------------------------------------------------------------------- #
# 成功率
# --------------------------------------------------------------------------- #
def _line(rows: list[dict], key: str = "v_net", res: str = "v_result") -> str:
    done = [r for r in rows if r.get(key) is not None]
    if not done:
        return "0 次"
    hit = sum(1 for r in done if r[res] == "止盈")
    avg = sum(r[key] for r in done) / len(done)
    return f"{len(done)} 次，止盈 {hit} 次（{hit / len(done):.0%}），平均每次 {avg:+.2%}，合计 {sum(r[key] for r in done):+.2%}"


def report(c: sqlite3.Connection, since: str | None = None) -> str:
    cond, args = ("AND date>=?", [since]) if since else ("", [])
    with LOCK:
        wakes = c.execute(f"SELECT COUNT(*), SUM(approved) FROM signals WHERE 1=1 {cond}", args).fetchone()
        rows = [dict(r) for r in c.execute(f"SELECT * FROM signals WHERE approved=1 AND graded=1 {cond}", args)]
        ungraded_n = c.execute(
            f"SELECT COUNT(*) FROM signals WHERE approved=1 AND graded=0 {cond}", args).fetchone()[0]
    if not rows:
        return (f"还没有对过账的信号（规则共唤醒 AI {wakes[0] or 0} 次，批准 {wakes[1] or 0} 次，"
                f"未对账 {ungraded_n} 条）。")
    days = sorted({r["date"] for r in rows})
    out = [f"{days[0]} ~ {days[-1]}，{len(days)} 个交易日；规则唤醒 AI {wakes[0]} 次，AI 批准 {wakes[1]} 次，"
           f"已对账 {len(rows)} 条，未对账 {ungraded_n} 条",
           f"系统信号（按触发价虚拟成交）：{_line(rows)}"]
    real = [dict(r, real_net=((r["close_price"] / r["fill_price"] - 1) if r["side"] == "BUY_T"
                              else (1 - r["close_price"] / r["fill_price"])))
            for r in rows if r["fill_price"] and r["close_price"]]
    if real:
        out.append(f"你实际操作（按你填的成交价，未扣费）：{len(real)} 次，平均 {sum(r['real_net'] for r in real) / len(real):+.2%}")
    for key, label in (("op", "分算子"), ("name", "分股票")):
        out.append(f"\n{label}：")
        for v in sorted({r[key] for r in rows}):
            out.append(f"  {v}：{_line([r for r in rows if r[key] == v])}")
    out.append("\nAI 置信度准不准（AI 打分 vs 实际止盈比例）：")
    for lo, hi in ((75, 80), (80, 85), (85, 90), (90, 101)):
        g = [r for r in rows if lo <= (r["ai_score"] or 0) < hi]
        if g:
            out.append(f"  {lo}~{min(hi, 100)} 分：{len(g)} 次，实际止盈 {sum(r['v_result'] == '止盈' for r in g) / len(g):.0%}")
    if len(rows) < 30:
        out.append(f"\n⚠️ 只有 {len(rows)} 次，误差还很大（约 ±{(0.25 / len(rows)) ** 0.5 * 2:.0%}），先别当真。")
    return "\n".join(out)
