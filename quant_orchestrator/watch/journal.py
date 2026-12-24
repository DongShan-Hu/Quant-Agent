"""记账（SQLite，data/ai_watch.db）：行情快照、每次唤醒 AI 的结果（批准和 PASS 都记）、推送日志。

收盘后对账：正式放行信号按触发价虚拟开仓并按日内和隔夜护栏估算出场。
实际操作另按台账的开平仓价核算，含手动录单。
"""
from __future__ import annotations

import json
import math
import sqlite3
import threading
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
from pathlib import Path

from . import costs, settings
from .settings import ROOT

DB_PATH = ROOT / "data" / "ai_watch.db"
REGRADE_PATH = ROOT / "reports" / "watch-regrade-v1.json"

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
    ai_state TEXT, asked_at TEXT, ai_ms INTEGER, model TEXT DEFAULT '',
    exit_meta_json TEXT DEFAULT '', v_exit_json TEXT);
CREATE INDEX IF NOT EXISTS idx_sig ON signals(date, code);
CREATE INDEX IF NOT EXISTS idx_sig_graded ON signals(approved, graded, date);
CREATE TABLE IF NOT EXISTS push_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, title TEXT, channel TEXT, ok INTEGER, error TEXT, ms INTEGER);
CREATE TABLE IF NOT EXISTS daily_digests (
    date TEXT PRIMARY KEY, state TEXT NOT NULL DEFAULT 'pending',
    title TEXT NOT NULL DEFAULT '', text TEXT NOT NULL DEFAULT '',
    claimed_at TEXT, sent_at TEXT, attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT);
CREATE TABLE IF NOT EXISTS auction_points (
    date TEXT NOT NULL, code TEXT NOT NULL, hm INTEGER NOT NULL,
    price REAL NOT NULL, chg REAL, volume REAL DEFAULT 0, phase TEXT NOT NULL,
    PRIMARY KEY(date, code, hm));
"""

# 旧库是 CREATE TABLE IF NOT EXISTS 建出来的，不会自动加列；启动时补一次。
_MIGRATIONS = {
    "cost_pct": "REAL", "notional": "REAL", "shares": "INTEGER",
    "ai_state": "TEXT", "asked_at": "TEXT", "ai_ms": "INTEGER", "model": "TEXT",
    "exit_meta_json": "TEXT", "v_exit_json": "TEXT",
}


def _migrate(c: sqlite3.Connection) -> None:
    cols = {r[1] for r in c.execute("PRAGMA table_info(signals)")}
    for name, typ in _MIGRATIONS.items():
        if name not in cols:
            c.execute(f"ALTER TABLE signals ADD COLUMN {name} {typ}")
    c.commit()


@contextmanager
def readonly():
    """离线复算只读已有台账，读取 WAL，不创建表或自动迁移。"""
    with closing(sqlite3.connect(DB_PATH.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        yield db


def conn(path: Path | None = None) -> sqlite3.Connection:
    path = path or DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(path), check_same_thread=False, timeout=30.0)
    c.row_factory = sqlite3.Row
    try:
        c.execute("PRAGMA busy_timeout=10000")
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")
    except sqlite3.DatabaseError:
        pass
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


def overnight_snapshots(c: sqlite3.Connection, code: str, date: str) -> list[tuple[str, float]]:
    """按 idx_snap 只读单票单日。忽略零成交占位，兼容旧快照缺失成交量。"""
    with LOCK:
        rows = c.execute(
            "SELECT ts, price FROM snapshots WHERE code=? AND ts BETWEEN ? AND ? "
            "AND price>0 AND (volume IS NULL OR volume>0) ORDER BY ts, rowid",
            (code, date + " 09:30:00", date + " 15:00:00"),
        ).fetchall()
    return [(r[0], r[1]) for r in rows]


def upsert_auction_point(c: sqlite3.Connection, date: str, code: str, hm_val: int,
                         price: float, chg: float | None, volume: float, phase: str) -> None:
    """持久化早盘/尾盘集合竞价分钟点，供当天重启或回看复原。"""
    with LOCK:
        c.execute(
            "INSERT INTO auction_points(date, code, hm, price, chg, volume, phase) VALUES (?,?,?,?,?,?,?) "
            "ON CONFLICT(date, code, hm) DO UPDATE SET price=excluded.price, chg=excluded.chg, "
            "volume=excluded.volume, phase=excluded.phase",
            (date, code, int(hm_val), float(price), chg, float(volume or 0.0), str(phase)),
        )
        c.commit()


def auction_on(c: sqlite3.Connection, date: str, code: str) -> list[dict]:
    """按分钟升序读取指定日期和标的的集合竞价记录。"""
    if not date:
        return []
    with LOCK:
        rows = c.execute(
            "SELECT hm, price, chg, volume, phase FROM auction_points WHERE date=? AND code=? ORDER BY hm",
            (date, code),
        ).fetchall()
        return [dict(r) for r in rows]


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


def unclosed_positions_before(c: sqlite3.Connection, date: str, code: str | None = None) -> list[dict]:
    """查询早于 date 仍处于 IN_POSITION（已成交未了结）的隔夜遗留做 T 单（D-007）。"""
    q = "SELECT * FROM signals WHERE date<? AND approved=1 AND fill_price IS NOT NULL AND state='IN_POSITION'"
    args: list = [date]
    if code:
        q += " AND code=?"
        args.append(code)
    with LOCK:
        return [dict(r) for r in c.execute(q + " ORDER BY date DESC, id DESC", args)]


def ai_history_dates(c: sqlite3.Connection, limit: int = 30) -> list[str]:
    """返回存在正式审核或实时影子 AI 分析的历史日期列表（倒序）。"""
    sql = """
        SELECT DISTINCT date FROM (
            SELECT date FROM signals WHERE date <> ''
            UNION
            SELECT date FROM live_ai_judgements WHERE date <> '' AND source='live'
        )
        ORDER BY date DESC LIMIT ?
    """
    with LOCK:
        return [r[0] for r in c.execute(sql, (int(limit),))]


def signals_history(c: sqlite3.Connection, date: str, code: str | None = None,
                    limit: int = 120) -> list[dict]:
    """读取指定日期的正式规则 AI 审核记录（含批准与 PASS，裁掉大块原始上下文）。"""
    cols = ("id, ts, date, code, name, op, side, price, target, stop, valid_until, "
            "ai_action, ai_score, ai_reason, ai_note, ai_error, approved, state, "
            "fill_price, close_price, v_result, v_net, v_minutes, graded, ai_ms, model")
    q, args = f"SELECT {cols} FROM signals WHERE date=?", [date]
    if code:
        q += " AND code=?"
        args.append(code)
    q += " ORDER BY id DESC LIMIT ?"
    args.append(int(limit))
    with LOCK:
        return [dict(r) for r in c.execute(q, args)]


_UNGRADED = ("approved=1 AND graded=0 AND COALESCE(ai_state,'')<>'MANUAL' "
             "AND COALESCE(op,'')<>'手动录单'")


def ungraded(c: sqlite3.Connection, before: str | None = None, limit: int = 200) -> list[dict]:
    """已批准但还没对账的信号；启动时补对账用。"""
    q, args = f"SELECT * FROM signals WHERE {_UNGRADED}", []
    if before:
        q += " AND date<?"
        args.append(before)
    q += " ORDER BY date, ts LIMIT ?"
    args.append(limit)
    with LOCK:
        return [dict(r) for r in c.execute(q, args)]


def ungraded_dates(c: sqlite3.Connection, before: str | None = None, limit: int = 10) -> list[str]:
    q, args = f"SELECT DISTINCT date FROM signals WHERE {_UNGRADED}", []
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


def daily_digest(c: sqlite3.Connection, date: str) -> dict | None:
    with LOCK:
        r = c.execute("SELECT * FROM daily_digests WHERE date=?", (date,)).fetchone()
        return dict(r) if r else None


def latest_daily_digest(c: sqlite3.Connection) -> dict | None:
    with LOCK:
        r = c.execute("SELECT * FROM daily_digests ORDER BY date DESC LIMIT 1").fetchone()
        return dict(r) if r else None


def seed_daily_digest_from_push_log(c: sqlite3.Connection, date: str, title: str,
                                    text: str = "") -> dict | None:
    """升级兼容：旧版本只写了 push_log，没有 daily_digests 状态表。

    若当天已经成功推送过同名日小结，补一条 sent 基线，避免升级后第一次重启又群发一份。
    """
    with LOCK:
        row = c.execute("SELECT * FROM daily_digests WHERE date=?", (date,)).fetchone()
        if row:
            return dict(row)
        hit = c.execute("SELECT MIN(ts) FROM push_log WHERE title=? AND ok=1", (title,)).fetchone()
        if not hit or not hit[0]:
            return None
        c.execute(
            "INSERT OR IGNORE INTO daily_digests"
            "(date, state, title, text, claimed_at, sent_at, attempts, last_error) "
            "VALUES (?, 'sent', ?, ?, ?, ?, 0, ?)",
            (date, title, text, hit[0], hit[0], "历史推送记录迁移"),
        )
        c.commit()
        row = c.execute("SELECT * FROM daily_digests WHERE date=?", (date,)).fetchone()
        return dict(row) if row else None


def claim_daily_digest(c: sqlite3.Connection, date: str, title: str, text: str,
                       now: datetime, stale_after_sec: int = 180,
                       force: bool = False) -> bool:
    """原子占用当天日小结的发送权；同一日期成功发送后永不再自动占用。

    - 无记录：写入 sending 并返回 True；
    - 已 sent：返回 False；
    - sending 未超时：返回 False（另一个进程/线程正在发）；
    - failed / sending 已超时：重新占用并累加尝试次数。
    """
    stamp = now.strftime("%Y-%m-%d %H:%M:%S")
    cutoff = (now - timedelta(seconds=max(0, int(stale_after_sec)))).strftime("%Y-%m-%d %H:%M:%S")
    with LOCK:
        if force:
            c.execute(
                "INSERT INTO daily_digests(date, state, title, text, claimed_at, attempts, last_error) "
                "VALUES (?, 'sending', ?, ?, ?, 1, '') "
                "ON CONFLICT(date) DO UPDATE SET state='sending', title=excluded.title, text=excluded.text, "
                "claimed_at=excluded.claimed_at, attempts=daily_digests.attempts+1",
                (date, title, text, stamp),
            )
            c.commit()
            return True
        row = c.execute(
            "INSERT INTO daily_digests(date, state, title, text, claimed_at, attempts, last_error) "
            "VALUES (?, 'sending', ?, ?, ?, 1, '') "
            "ON CONFLICT(date) DO UPDATE SET state='sending', title=excluded.title, text=excluded.text, "
            "claimed_at=excluded.claimed_at, attempts=daily_digests.attempts+1 "
            "WHERE daily_digests.state <> 'sent' "
            "AND (daily_digests.state <> 'sending' OR daily_digests.claimed_at IS NULL "
            "OR daily_digests.claimed_at <= ?) "
            "RETURNING date",
            (date, title, text, stamp, cutoff),
        ).fetchone()
        c.commit()
        return bool(row)


def finish_daily_digest(c: sqlite3.Connection, date: str, ok: bool,
                        error: str = "", now: datetime | None = None) -> None:
    """记录一次日小结投递结果；成功后再也不会被自动 claim。"""
    stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    with LOCK:
        if ok:
            c.execute(
                "UPDATE daily_digests SET state='sent', sent_at=COALESCE(sent_at, ?), last_error=? "
                "WHERE date=?",
                (stamp, str(error or "")[:240], date),
            )
        else:
            c.execute(
                "UPDATE daily_digests SET state=CASE WHEN state='sent' THEN 'sent' ELSE 'failed' END, "
                "last_error=? WHERE date=?",
                (str(error or "")[:240], date),
            )
        c.commit()


# --------------------------------------------------------------------------- #
# 成功率
# --------------------------------------------------------------------------- #
def _stats(rows: list[dict]) -> dict:
    done = [r for r in rows if r.get("v_net") is not None]
    if not done:
        return {"n": 0, "wins": 0, "win_rate": None, "avg_net": None, "total_net": None,
                "tp": 0, "sl": 0, "eod": 0, "other": 0, "avg_minutes": None,
                "est_pnl": None, "est_notional": None}
    results = [r.get("v_result") or "未知" for r in done]
    wins = sum(1 for x in results if x in ("止盈", "保护止盈", "移动止盈"))
    minutes = [float(r["v_minutes"]) for r in done if r.get("v_minutes") is not None]
    notionals = []
    for r in done:
        try:
            amt = float(r.get("notional") or 0)
        except (TypeError, ValueError):
            amt = 0.0
        if amt <= 0:
            amt = costs.notional(settings.DEFAULT, r.get("price"), r.get("shares"))
        notionals.append(amt)
    return {
        "n": len(done),
        "wins": wins,
        "win_rate": wins / len(done),
        "avg_net": sum(float(r["v_net"]) for r in done) / len(done),
        "total_net": sum(float(r["v_net"]) for r in done),
        "tp": sum(1 for x in results if x in ("止盈", "保护止盈", "移动止盈")),
        "sl": sum(1 for x in results if x == "止损"),
        "eod": sum(1 for x in results if x == "尾盘了结"),
        "other": sum(1 for x in results if x not in ("止盈", "保护止盈", "移动止盈", "止损", "尾盘了结")),
        "avg_minutes": (sum(minutes) / len(minutes)) if minutes else None,
        "est_pnl": sum(float(r["v_net"]) * amt for r, amt in zip(done, notionals)),
        "est_notional": sum(notionals),
    }


def _line_from_stats(s: dict) -> str:
    if not s["n"]:
        return "0 次"
    return (f"{s['n']} 次，止盈 {s['wins']} 次（{s['win_rate']:.0%}），"
            f"平均每次 {s['avg_net']:+.2%}，合计 {s['total_net']:+.2%}")


def _line(rows: list[dict], key: str = "v_net", res: str = "v_result") -> str:
    """兼容旧调用：按指定列统计成功率。"""
    return _line_from_stats(_stats(rows))


def is_manual_signal(row: dict | sqlite3.Row) -> bool:
    """兼容旧记录，按自主录单的来源标记识别，跟单仍保留原信号。"""
    keys = row.keys()
    return (("ai_state" in keys and row["ai_state"] == "MANUAL")
            or ("op" in keys and row["op"] == "手动录单"))


def grade_baseline(s: dict) -> list:
    """复算仅关联完全匹配的原记录。补录改价、改仓、重新结算之后不套用旧对照。"""
    return [s[k] for k in ("ts", "code", "side", "price", "target", "stop", "shares", "notional",
                           "cost_pct", "v_result", "v_net", "v_minutes")]


def _report_grades(rows: list[dict]) -> list[dict]:
    try:
        changes = json.loads(REGRADE_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return rows
    if not isinstance(changes, dict):
        return rows
    out = []
    for r in rows:
        item = changes.get(str(r["id"]))
        if (isinstance(item, dict) and item.get("original") == grade_baseline(r)
                and item.get("result") in ("止损", "止盈", "尾盘了结")
                and isinstance(item.get("net"), (int, float)) and math.isfinite(item["net"])
                and (item.get("minutes") is None or isinstance(item.get("minutes"), (int, float)))):
            r = dict(r, original_net=r["v_net"], v_result=item["result"], v_net=item["net"],
                     v_minutes=item.get("minutes"), v_exit_json=json.dumps(item.get("v_exit")))
        out.append(r)
    return out


def report_data(c: sqlite3.Connection, since: str | None = None) -> dict:
    """返回结构化对账数据；前端用它渲染卡片，report() 仍保留文本版兜底。"""
    cond, args = ("WHERE date>=?", [since]) if since else ("", [])
    with LOCK:
        # 兼容尚未迁移的历史只读库。
        has_exit = any(col[1] == "v_exit_json" for col in c.execute("PRAGMA table_info(signals)"))
        extra = ", v_exit_json" if has_exit else ""
        records = [dict(r) for r in c.execute(
            "SELECT id, ts, date, code, name, op, side, price, target, stop, state, approved, graded, "
            "ai_state, ai_score, v_result, v_net, v_minutes, shares, notional, cost_pct, "
            f"fill_price, close_price{extra} FROM signals {cond} ORDER BY ts, id", args)]
    # 自主录单沿用 approved=1 的持仓流程，旧记录甚至有虚拟结算结果。
    formal = [r for r in records if not is_manual_signal(r)]
    approved = [r for r in formal if r["approved"] == 1]
    original_rows = [r for r in approved if r["graded"] == 1]
    rows = _report_grades(original_rows)
    summary = {
        "wakes": len(formal),
        "approved": len(approved),
        "graded": len(rows),
        "ungraded": sum(r["graded"] == 0 for r in approved),
    }
    if len(formal) != len(records):
        summary["manual"] = len(records) - len(formal)

    # 台账平仓与虚拟信号的跨日结算独立，跟单和手动录单都只按登记的开平仓价核算。
    real = []
    for r in records:
        if r.get("fill_price") and r.get("close_price"):
            gross = (r["close_price"] / r["fill_price"] - 1) if r["side"] == "BUY_T" else (
                1 - r["close_price"] / r["fill_price"])
            cost_used = float(r["cost_pct"]) if r.get("cost_pct") is not None else costs.round_trip_pct(
                settings.DEFAULT, r["fill_price"], r.get("shares"), code=r.get("code")
            )
            amt = float(
                r.get("notional")
                or ((r["fill_price"] * r["shares"]) if r.get("shares") else 0)
                or costs.notional(settings.DEFAULT)
            )
            net_pct = gross - cost_used
            real.append(dict(r, real_gross=gross, real_net=net_pct, cost_used=cost_used, real_pnl=amt * net_pct))
    real_data = {
        "n": len(real),
        "wins": sum(1 for r in real if r["real_net"] > 0),
        "win_rate": (sum(1 for r in real if r["real_net"] > 0) / len(real)) if real else None,
        "avg_net": (sum(r["real_net"] for r in real) / len(real)) if real else None,
        "avg_gross": (sum(r["real_gross"] for r in real) / len(real)) if real else None,
        "total_pnl": sum(r["real_pnl"] for r in real) if real else None,
    }

    by_op = []
    for op in sorted({r.get("op") or "未知" for r in rows}):
        group = [r for r in rows if (r.get("op") or "未知") == op]
        by_op.append({"op": op, "stats": _stats(group)})
    by_stock = []
    for name in sorted({r.get("name") or r.get("code") or "未知" for r in rows}):
        group = [r for r in rows if (r.get("name") or r.get("code") or "未知") == name]
        by_stock.append({
            "name": name,
            "code": group[0].get("code"),
            "stats": _stats(group),
        })
    ai_buckets = []
    for lo, hi in ((60, 75), (75, 80), (80, 85), (85, 90), (90, 101)):
        group = [r for r in rows if lo <= (r.get("ai_score") or 0) < hi]
        if group:
            s = _stats(group)
            if s["n"]:
                ai_buckets.append({"label": f"{lo}~{min(hi, 100)} 分", "lo": lo, "hi": min(hi, 100), **s})

    def signal_detail(r: dict) -> dict:
        item = {
            "id": r.get("id"),
            "time": (r.get("ts") or "")[11:16],
            "name": r.get("name") or r.get("code") or "未知",
            "code": r.get("code"),
            "op": r.get("op"),
            "side": r.get("side"),
            "score": r.get("ai_score"),
            "result": r.get("v_result"),
            "net": r.get("v_net"),
            "est_pnl": (
                float(r["v_net"]) * (
                    float(r.get("notional") or 0)
                    or costs.notional(settings.DEFAULT, r.get("price"), r.get("shares"))
                )
                if r.get("v_net") is not None else None
            ),
            "minutes": r.get("v_minutes"),
        }
        if r.get("v_exit_json"):
            try:
                detail = json.loads(r["v_exit_json"])
            except (TypeError, ValueError):
                detail = None
            if isinstance(detail, dict) and detail:
                item["v_exit"] = detail
        if "original_net" in r:
            item["original_net"] = r["original_net"]
        return item

    recent = [
        {**signal_detail(r), "ts": r["ts"], "date": r["date"], "state": r["state"]}
        for r in reversed(rows[-12:])
    ]
    today = datetime.now().strftime("%Y-%m-%d")
    today_rows = [r for r in rows if r.get("date") == today]
    today_data = {
        "date": today,
        "stats": _stats(today_rows),
        "signals": [signal_detail(r) for r in reversed(today_rows)],
    }
    warning = None
    if 0 < len(rows) < 30:
        uncertainty = (0.25 / len(rows)) ** 0.5 * 2
        warning = {
            "level": "amber",
            "text": f"只有 {len(rows)} 次，误差还很大（约 ±{uncertainty:.0%}），先别当真。",
        }
    days = sorted({r["date"] for r in rows} | {r["date"] for r in real})
    return {
        "empty": not rows and not real,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "range": {"start": days[0] if days else since, "end": days[-1] if days else since, "days": len(days)},
        "summary": summary,
        "system": _stats(rows),
        "original_system": _stats(original_rows) if any("original_net" in r for r in rows) else None,
        "real": real_data,
        "today": today_data,
        "by_op": by_op,
        "by_stock": by_stock,
        "ai_buckets": ai_buckets,
        "recent": recent,
        "warning": warning,
    }


def report(c: sqlite3.Connection, since: str | None = None, data: dict | None = None) -> str:
    data = data or report_data(c, since)
    summary = data["summary"]
    manual = (f"手动录单 {summary['manual']} 条，已平仓记录计入实际操作。"
              if summary.get("manual") else "")
    if data["empty"]:
        return (f"还没有对过账的信号（规则共唤醒 AI {summary['wakes']} 次，批准 {summary['approved']} 次，"
                f"未对账 {summary['ungraded']} 条）。{manual}")
    rng = data["range"]
    out = [
        f"{rng['start']} ~ {rng['end']}，共 {rng['days']} 个交易日。规则唤醒 AI {summary['wakes']} 次，"
        f"AI 批准 {summary['approved']} 次，已对账 {summary['graded']} 条，未对账 {summary['ungraded']} 条",
        (f"系统信号按触发价虚拟成交 {_line_from_stats(data['system'])}"
         + (f"，按记录仓位估算 {data['system']['est_pnl']:+,.0f} 元"
            if data['system'].get("est_pnl") is not None else "")),
    ]
    if data.get("original_system"):
        out.append(f"含历史复算，原账同批信号净额 {data['original_system']['est_pnl']:+,.2f} 元。")
    today = data["today"]["stats"]
    if today["n"]:
        out.append(f"今天虚拟结算 {_line_from_stats(today)}")
    if manual:
        out.append(manual)
    real = data["real"]
    if real["n"]:
        out.append(
            f"实际操作 {real['n']} 次（按台账开平仓价，已扣往返成本），"
            f"净均益 {real['avg_net']:+.2%}（毛均益 {real['avg_gross']:+.2%}），"
            f"累计净盈亏 {real['total_pnl']:+,.1f} 元"
        )
    for label, items, key in (("分算子", data["by_op"], "op"), ("分股票", data["by_stock"], "name")):
        if not items:
            continue
        out.append(f"\n{label}虚拟结算")
        for item in items:
            out.append(f"  {item[key]}  {_line_from_stats(item['stats'])}")
    if data["ai_buckets"]:
        out.append("\n按 AI 评分统计虚拟止盈率")
        for b in data["ai_buckets"]:
            out.append(f"  {b['label']}  {b['n']} 次，虚拟止盈率 {b['win_rate']:.0%}")
    if data["warning"]:
        out.append(f"\n⚠️ {data['warning']['text']}")
    return "\n".join(out)
