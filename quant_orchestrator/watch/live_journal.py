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
    asked_at TEXT, returned_at TEXT, ai_ms INTEGER, model TEXT DEFAULT '',
    current INTEGER DEFAULT 0, eligible INTEGER DEFAULT 0, superseded INTEGER DEFAULT 0,
    invalid_reasons TEXT, asked_price REAL, current_price REAL,
    source TEXT DEFAULT 'live',
    fwd_5m_pct REAL, fwd_15m_pct REAL, fwd_30m_pct REAL,
    fwd_5m_favorable_pct REAL, fwd_15m_favorable_pct REAL, fwd_30m_favorable_pct REAL,
    shadow_only INTEGER DEFAULT 1, pushed INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS idx_live_ai ON live_ai_judgements(date, code, id);
CREATE INDEX IF NOT EXISTS idx_live_ai_src_date ON live_ai_judgements(source, date);
CREATE INDEX IF NOT EXISTS idx_live_ai_date_src_act_id ON live_ai_judgements(date, source, action, id DESC);
CREATE INDEX IF NOT EXISTS idx_live_ai_date_src_code_act ON live_ai_judgements(date, source, code, action, id DESC);
"""

SUMMARY_COLS = (
    "id, ts, date, code, name, market_version, action, direction, regime, "
    "confidence, horizon_minutes, expected_space_pct, stop_pct, "
    "evidence, counter_evidence, confirmation, invalidation, invalidation_triggered, "
    "verdict_json, error, tokens_json, asked_at, returned_at, ai_ms, model, "
    "current, eligible, superseded, invalid_reasons, asked_price, current_price, "
    "source, fwd_5m_pct, fwd_15m_pct, fwd_30m_pct, "
    "fwd_5m_favorable_pct, fwd_15m_favorable_pct, fwd_30m_favorable_pct, "
    "shadow_only, pushed"
)


def init(c: sqlite3.Connection) -> None:
    # conn() 建连接时已持有同一把可重入锁；不能再从多个worker各自抢初始化。
    c.executescript(SCHEMA)
    cols = {r[1] for r in c.execute("PRAGMA table_info(live_ai_judgements)")}
    if "source" not in cols:
        c.execute("ALTER TABLE live_ai_judgements ADD COLUMN source TEXT DEFAULT 'live'")
    if "model" not in cols:
        c.execute("ALTER TABLE live_ai_judgements ADD COLUMN model TEXT DEFAULT ''")
    for m in (5, 15, 30):
        for suffix in ("", "_favorable"):
            name = f"fwd_{m}m{suffix}_pct"
            if name not in cols:
                c.execute(f"ALTER TABLE live_ai_judgements ADD COLUMN {name} REAL")
    c.execute("CREATE INDEX IF NOT EXISTS idx_live_ai_src_date ON live_ai_judgements(source, date)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_live_ai_date_src_act_id ON live_ai_judgements(date, source, action, id DESC)")
    c.execute("CREATE INDEX IF NOT EXISTS idx_live_ai_date_src_code_act ON live_ai_judgements(date, source, code, action, id DESC)")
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
        "model": str(result.get("model") or ""),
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
    q, args = f"SELECT {SUMMARY_COLS} FROM live_ai_judgements WHERE date=?", [date]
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


def action_counts(c: sqlite3.Connection, date: str, code: str | None = None) -> dict:
    """统计指定日期实时影子 AI 各动作数量，供历史回溯过滤提示。"""
    q = """SELECT COUNT(*) n,
        COALESCE(SUM(CASE WHEN action='CANDIDATE' THEN 1 ELSE 0 END), 0) candidates,
        COALESCE(SUM(CASE WHEN action='WATCH' THEN 1 ELSE 0 END), 0) watches,
        COALESCE(SUM(CASE WHEN action IN ('CANDIDATE', 'WATCH') THEN 1 ELSE 0 END), 0) key_actions,
        COALESCE(SUM(CASE WHEN error<>'' THEN 1 ELSE 0 END), 0) errors
        FROM live_ai_judgements WHERE date=? AND source='live'"""
    args: list = [date]
    if code:
        q += " AND code=?"
        args.append(code)
    with LOCK:
        row = c.execute(q, args).fetchone()
    return dict(row) if row else {"n": 0, "candidates": 0, "watches": 0, "key_actions": 0, "errors": 0}


def counts_by_code(c: sqlite3.Connection, date: str) -> dict[str, dict]:
    """按股票聚合指定日期的影子 AI 条数，用于历史回溯弹窗按股分栏页签。"""
    q = """SELECT code, COUNT(*) n,
        COALESCE(SUM(CASE WHEN action='CANDIDATE' THEN 1 ELSE 0 END), 0) candidates,
        COALESCE(SUM(CASE WHEN action='WATCH' THEN 1 ELSE 0 END), 0) watches,
        COALESCE(SUM(CASE WHEN action IN ('CANDIDATE', 'WATCH') THEN 1 ELSE 0 END), 0) key_actions
        FROM live_ai_judgements WHERE date=? AND source='live' GROUP BY code"""
    with LOCK:
        rows = c.execute(q, (date,)).fetchall()
    return {r["code"]: dict(r) for r in rows if r["code"]}


def judgements_filtered(c: sqlite3.Connection, date: str, code: str | None = None,
                        actions: list[str] | None = None, limit: int = 120) -> list[dict]:
    """按日期/股票/动作过滤实时影子 AI 历史判断（只取展示列避免读取大体积原始上下文）。"""
    q, args = f"SELECT {SUMMARY_COLS} FROM live_ai_judgements WHERE date=? AND source='live'", [date]
    if code:
        q += " AND code=?"
        args.append(code)
    if actions:
        placeholders = ",".join("?" for _ in actions)
        q += f" AND action IN ({placeholders})"
        args.extend(actions)
    q += " ORDER BY id DESC LIMIT ?"
    args.append(int(limit))
    with LOCK:
        return [_decode(dict(r)) for r in c.execute(q, args)]


def report_metrics(c: sqlite3.Connection, date: str) -> dict:
    """聚合日报所需汇总指标与候选轻量化明细，避免扫描大文本块。"""
    with LOCK:
        stat = c.execute("""SELECT COUNT(*) n, COALESCE(MAX(id), 0) max_id,
            COALESCE(SUM(CASE WHEN current=1 THEN 1 ELSE 0 END), 0) current_n,
            COALESCE(SUM(CASE WHEN action='CANDIDATE' THEN 1 ELSE 0 END), 0) candidates,
            COALESCE(SUM(CASE WHEN action='CANDIDATE' AND eligible=1 THEN 1 ELSE 0 END), 0) eligible_candidates,
            COALESCE(SUM(CASE WHEN error<>'' THEN 1 ELSE 0 END), 0) errors,
            COALESCE(AVG(ai_ms), 0) avg_ms, COALESCE(MAX(ai_ms), 0) max_ms,
            COALESCE(SUM(COALESCE(CAST(json_extract(tokens_json, '$.total_tokens') AS INTEGER), 0)), 0) total_tokens,
            COALESCE(SUM(CASE WHEN fwd_15m_pct IS NOT NULL AND direction IN ('BUY_T','SELL_T') THEN 1 ELSE 0 END), 0) fwd_close_n,
            COALESCE(SUM(CASE WHEN fwd_15m_pct > 0 AND direction IN ('BUY_T','SELL_T') THEN 1 ELSE 0 END), 0) fwd_close_pos,
            COALESCE(AVG(CASE WHEN fwd_15m_pct IS NOT NULL AND direction IN ('BUY_T','SELL_T') THEN fwd_15m_pct END), 0.0) fwd_close_avg,
            COALESCE(SUM(CASE WHEN fwd_15m_favorable_pct IS NOT NULL AND direction IN ('BUY_T','SELL_T') THEN 1 ELSE 0 END), 0) fwd_n,
            COALESCE(SUM(CASE WHEN fwd_15m_favorable_pct > 0 AND direction IN ('BUY_T','SELL_T') THEN 1 ELSE 0 END), 0) fwd_pos,
            COALESCE(AVG(CASE WHEN fwd_15m_favorable_pct IS NOT NULL AND direction IN ('BUY_T','SELL_T') THEN fwd_15m_favorable_pct END), 0.0) fwd_avg
            FROM live_ai_judgements WHERE date=? AND source='live'""", (date,)).fetchone()
        cand_cols = "id, date, code, action, direction, asked_at, asked_price, eligible, source"
        cands = [dict(r) for r in c.execute(
            f"SELECT {cand_cols} FROM live_ai_judgements WHERE date=? AND source='live' AND eligible=1 AND action='CANDIDATE' AND direction IN ('BUY_T','SELL_T') ORDER BY id",
            (date,),
        )]
    return {"stats": dict(stat) if stat else {}, "candidates": cands}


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
            COALESCE(SUM(CASE WHEN current=1 THEN 1 ELSE 0 END), 0) current_n,
            COALESCE(SUM(CASE WHEN action='CANDIDATE' THEN 1 ELSE 0 END), 0) candidates,
            COALESCE(SUM(CASE WHEN action='CANDIDATE' AND eligible=1 THEN 1 ELSE 0 END), 0) eligible_candidates,
            COALESCE(SUM(CASE WHEN error<>'' THEN 1 ELSE 0 END), 0) errors,
            COALESCE(AVG(ai_ms), 0) avg_ms, COALESCE(MAX(ai_ms), 0) max_ms,
            COALESCE(SUM(COALESCE(CAST(json_extract(tokens_json, '$.total_tokens') AS INTEGER), 0)), 0) total_tokens
            FROM live_ai_judgements WHERE date=? AND source='live'""", (date,)).fetchone()
    return dict(row) if row else {}


_QUOTA_ERR_SQL = (
    "(error LIKE '%429%' OR error LIKE '%402%' OR LOWER(error) LIKE '%ratelimit%' "
    "OR LOWER(error) LIKE '%rate limit%' OR LOWER(error) LIKE '%rate_limit%' "
    "OR LOWER(error) LIKE '%quota%' OR LOWER(error) LIKE '%insufficient%' "
    "OR LOWER(error) LIKE '%balance%' OR error LIKE '%余额不足%')"
)


def _agg_live_rows(c: sqlite3.Connection, where: str, params: tuple, group_col: str | None = None):
    sel_grp = f"{group_col} grp, " if group_col else ""
    grp_by = f"GROUP BY {group_col}" if group_col else ""
    sql = f"""SELECT {sel_grp}COUNT(*) calls,
        COALESCE(SUM(CASE WHEN error<>'' THEN 1 ELSE 0 END), 0) errors,
        COALESCE(SUM(CASE WHEN error<>'' AND {_QUOTA_ERR_SQL} THEN 1 ELSE 0 END), 0) quota_errors,
        COALESCE(ROUND(AVG(CASE WHEN ai_ms > 0 THEN ai_ms END), 0), 0) avg_ms,
        COALESCE(SUM(COALESCE(CAST(json_extract(tokens_json, '$.prompt_tokens') AS INTEGER), 0)), 0) prompt_tokens,
        COALESCE(SUM(COALESCE(CAST(json_extract(tokens_json, '$.completion_tokens') AS INTEGER), 0)), 0) completion_tokens,
        COALESCE(SUM(COALESCE(CAST(json_extract(tokens_json, '$.total_tokens') AS INTEGER), 0)), 0) total_tokens,
        COALESCE(SUM(COALESCE(CAST(json_extract(tokens_json, '$.prompt_cache_hit_tokens') AS INTEGER), 0)), 0) cache_hit_tokens
        FROM live_ai_judgements WHERE {where} {grp_by}"""
    rows = [dict(r) for r in c.execute(sql, params)]
    return rows if group_col else (rows[0] if rows else {})


def token_dashboard(c: sqlite3.Connection, date: str, days: int = 7) -> dict:
    """汇总驾驶舱 SQLite（影子主判 + 正式审核）当日与近 N 日 Token、耗时及限流报错统计。"""
    from datetime import datetime as _dt, timedelta as _td
    try:
        ref = _dt.strptime(date, "%Y-%m-%d")
    except ValueError:
        ref = _dt.now()
        date = ref.strftime("%Y-%m-%d")
    date_lo = (ref - _td(days=max(1, int(days)) - 1)).strftime("%Y-%m-%d")
    with LOCK:
        today_live = _agg_live_rows(c, "date=? AND source='live'", (date,))
        window_live = _agg_live_rows(c, "date>=? AND date<=? AND source='live'", (date_lo, date))
        by_model = _agg_live_rows(
            c, "date>=? AND date<=? AND source='live'", (date_lo, date),
            group_col="COALESCE(NULLIF(model, ''), '未记录(历史)')",
        )
        by_model.sort(key=lambda r: (r.get("calls", 0), r.get("total_tokens", 0)), reverse=True)
        for item in by_model:
            item["model"] = item.pop("grp")

        daily = _agg_live_rows(c, "date>=? AND date<=? AND source='live'", (date_lo, date), group_col="date")
        daily.sort(key=lambda r: str(r.get("grp") or ""), reverse=True)
        for item in daily:
            item["date"] = item.pop("grp")

        f_row = c.execute(
            """SELECT COUNT(*) calls,
               COALESCE(SUM(CASE WHEN COALESCE(ai_error, '')<>'' THEN 1 ELSE 0 END), 0) errors,
               COALESCE(ROUND(AVG(CASE WHEN ai_ms > 0 THEN ai_ms END), 0), 0) avg_ms
               FROM signals WHERE date=?""",
            (date,),
        ).fetchone()
    return {
        "date": date,
        "since": date_lo,
        "today_live": today_live,
        "window_live": window_live,
        "by_model": by_model[:12],
        "daily": daily,
        "formal_today": dict(f_row) if f_row else {"calls": 0, "errors": 0, "avg_ms": 0},
    }


def update_forward(c: sqlite3.Connection, jid: int, values: dict) -> None:
    with LOCK:
        c.execute(f"UPDATE live_ai_judgements SET {','.join(f'{k}=?' for k in values)} WHERE id=?",
                  [*values.values(), jid])
        c.commit()


def max_sequence_on(c: sqlite3.Connection, date: str, code: str) -> int:
    """查询当日指定标的最大序号（SQLite 全量聚合，避免 limit 截断重启重号）。"""
    with LOCK:
        row = c.execute(
            """SELECT COUNT(*) cnt,
               COALESCE(MAX(COALESCE(CAST(json_extract(event_json, '$.sequence') AS INTEGER), 0)), 0) max_seq
               FROM live_ai_judgements WHERE date=? AND code=? AND source='live'""",
            (date, code),
        ).fetchone()
    if not row:
        return 0
    return max(int(row["cnt"] or 0), int(row["max_seq"] or 0))


def ungraded_forward(c: sqlite3.Connection, date: str, code: str | None = None) -> list[dict]:
    q, args = "SELECT * FROM live_ai_judgements WHERE date=? AND asked_price>0 AND source='live'", [date]
    if code:
        q += " AND code=?"
        args.append(code)
    q += " ORDER BY id"
    with LOCK:
        return [dict(r) for r in c.execute(q, args)]
