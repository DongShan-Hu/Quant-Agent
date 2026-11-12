"""实时AI影子日志：与正式 signals 完全分表，绝不把研究判断当作已批准信号。"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from .journal import LOCK

SCHEMA = """
CREATE TABLE IF NOT EXISTS live_ai_judgements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL, date TEXT NOT NULL, code TEXT NOT NULL, name TEXT,
    market_version TEXT NOT NULL, action TEXT, direction TEXT, regime TEXT,
    confidence REAL, horizon_minutes INTEGER, expected_space_pct REAL, stop_pct REAL,
    evidence TEXT, counter_evidence TEXT, confirmation TEXT, invalidation TEXT,
    invalidation_triggered INTEGER DEFAULT 0, verdict_json TEXT, memory_json TEXT,
    event_json TEXT, raw TEXT, error TEXT, tokens_json TEXT,
    asked_at TEXT, returned_at TEXT, ai_ms INTEGER,
    current INTEGER DEFAULT 0, eligible INTEGER DEFAULT 0, superseded INTEGER DEFAULT 0,
    invalid_reasons TEXT, asked_price REAL, current_price REAL,
    source TEXT DEFAULT 'live',
    fwd_5m_pct REAL, fwd_15m_pct REAL, fwd_30m_pct REAL,
    fwd_5m_favorable_pct REAL, fwd_15m_favorable_pct REAL, fwd_30m_favorable_pct REAL,
    shadow_only INTEGER DEFAULT 1, pushed INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS idx_live_ai ON live_ai_judgements(date, code, id);
"""


def init(c: sqlite3.Connection) -> None:
    # conn() 建连接时已持有同一把可重入锁；不能再从多个worker各自抢初始化。
    c.executescript(SCHEMA)
    cols = {r[1] for r in c.execute("PRAGMA table_info(live_ai_judgements)")}
    if "source" not in cols:
        c.execute("ALTER TABLE live_ai_judgements ADD COLUMN source TEXT DEFAULT 'live'")
    for m in (5, 15, 30):
        for suffix in ("", "_favorable"):
            name = f"fwd_{m}m{suffix}_pct"
            if name not in cols:
                c.execute(f"ALTER TABLE live_ai_judgements ADD COLUMN {name} REAL")
    c.commit()


def _j(value) -> str:
    return json.dumps(value if value is not None else {}, ensure_ascii=False, default=str)


def add_judgement(c: sqlite3.Connection, result: dict) -> dict:
    v = result.get("verdict") or {}
    event = result.get("event") or {}
    asked_at = result.get("asked_at") or result.get("returned_at")
    row = {
        "ts": result.get("returned_at") or asked_at,
        "date": str(asked_at or "")[:10], "code": result["code"],
        "name": (event.get("profile") or {}).get("stock_name", ""),
        "market_version": result.get("market_version", ""),
        "action": v.get("action"), "direction": v.get("direction"), "regime": v.get("regime"),
        "confidence": v.get("confidence"), "horizon_minutes": v.get("horizon_minutes"),
        "expected_space_pct": v.get("expected_space_pct"), "stop_pct": v.get("stop_pct"),
        "evidence": _j(v.get("evidence")), "counter_evidence": _j(v.get("counter_evidence")),
        "confirmation": v.get("confirmation"), "invalidation": v.get("invalidation"),
        "invalidation_triggered": int(bool(v.get("invalidation_triggered"))),
        "verdict_json": _j(v), "memory_json": _j(result.get("memory")),
        "event_json": _j(event), "raw": result.get("raw", ""), "error": result.get("error", ""),
        "tokens_json": _j(result.get("tokens")), "asked_at": asked_at,
        "returned_at": result.get("returned_at"), "ai_ms": result.get("elapsed_ms"),
        "current": int(bool(result.get("current"))), "eligible": int(bool(result.get("eligible"))),
        "superseded": int(bool(result.get("superseded"))),
        "invalid_reasons": _j(result.get("invalid_reasons")),
        "asked_price": result.get("asked_price"), "current_price": result.get("current_price"),
        "shadow_only": 1, "pushed": 0,
        "source": (event.get("source") or "live"),
    }
    with LOCK:
        cur = c.execute(f"INSERT INTO live_ai_judgements({','.join(row)}) VALUES ({','.join('?' * len(row))})",
                        list(row.values()))
        c.commit()
        return {**row, "id": int(cur.lastrowid)}


def _decode(row: dict) -> dict:
    out = dict(row)
    for key in ("evidence", "counter_evidence", "verdict_json", "invalid_reasons", "tokens_json"):
        try:
            out[key] = json.loads(out.get(key) or "{}")
        except (TypeError, ValueError):
            pass
    # 原始请求和完整event可能很大，网页只取公开展示字段；需要审计时直接查数据库。
    out.pop("event_json", None)
    out.pop("raw", None)
    out.pop("memory_json", None)
    return out


def judgements_on(c: sqlite3.Connection, date: str, code: str | None = None, limit: int = 20,
                  source: str | None = None) -> list[dict]:
    q, args = "SELECT * FROM live_ai_judgements WHERE date=?", [date]
    if code:
        q += " AND code=?"
        args.append(code)
    if source:
        q += " AND source=?"
        args.append(source)
    q += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    with LOCK:
        return [_decode(dict(r)) for r in c.execute(q, args)]


def daily_counts(c: sqlite3.Connection, date: str, code: str) -> dict:
    """重启后恢复当日计数；只算实时判断，回放记录不混进来。"""
    with LOCK:
        row = c.execute("""SELECT COUNT(*) returned,
            COALESCE(SUM(CASE WHEN current=1 THEN 1 ELSE 0 END), 0) current_n,
            COALESCE(SUM(CASE WHEN action='CANDIDATE' AND eligible=1 THEN 1 ELSE 0 END), 0) candidate_current,
            COALESCE(SUM(CASE WHEN action='CANDIDATE' AND eligible=0 THEN 1 ELSE 0 END), 0) candidate_stale,
            COALESCE(SUM(CASE WHEN action='WATCH' AND eligible=1 THEN 1 ELSE 0 END), 0) watch_current,
            COALESCE(SUM(CASE WHEN action='WATCH' AND eligible=0 THEN 1 ELSE 0 END), 0) watch_stale,
            COALESCE(SUM(CASE WHEN error<>'' THEN 1 ELSE 0 END), 0) errors
            FROM live_ai_judgements WHERE date=? AND code=? AND source='live'""",
                          (date, code)).fetchone()
    d = dict(row) if row else {}
    d["current"] = d.pop("current_n", 0)
    d["stale"] = d.get("returned", 0) - d["current"]
    return d


def summary(c: sqlite3.Connection, date: str) -> dict:
    with LOCK:
        row = c.execute("""SELECT COUNT(*) n,
            SUM(CASE WHEN current=1 THEN 1 ELSE 0 END) current_n,
            SUM(CASE WHEN action='CANDIDATE' THEN 1 ELSE 0 END) candidates,
            SUM(CASE WHEN action='CANDIDATE' AND eligible=1 THEN 1 ELSE 0 END) eligible_candidates,
            SUM(CASE WHEN error<>'' THEN 1 ELSE 0 END) errors,
            AVG(ai_ms) avg_ms, MAX(ai_ms) max_ms
            FROM live_ai_judgements WHERE date=? AND source='live'""", (date,)).fetchone()
    return dict(row) if row else {}


def update_forward(c: sqlite3.Connection, jid: int, values: dict) -> None:
    with LOCK:
        c.execute(f"UPDATE live_ai_judgements SET {','.join(f'{k}=?' for k in values)} WHERE id=?",
                  [*values.values(), jid])
        c.commit()


def ungraded_forward(c: sqlite3.Connection, date: str, code: str | None = None) -> list[dict]:
    q, args = "SELECT * FROM live_ai_judgements WHERE date=? AND asked_price>0 AND source='live'", [date]
    if code:
        q += " AND code=?"
        args.append(code)
    q += " ORDER BY id"
    with LOCK:
        return [dict(r) for r in c.execute(q, args)]
