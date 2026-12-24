"""QUANT·SWING 独立 SQLite 持久化层（data/swing.db，V2.2 显式关闭连接 + 仅初始化 WAL）。"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any

from . import settings

_LOCK = threading.RLock()


class SwingStore:
    def __init__(self, path: Path | None = None):
        self.path = path or settings.SWING_DB_PATH
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _conn(self) -> sqlite3.Connection:
        con = sqlite3.connect(str(self.path), timeout=30.0, check_same_thread=False)
        con.row_factory = sqlite3.Row
        con.execute("PRAGMA busy_timeout=10000")
        con.execute("PRAGMA synchronous=NORMAL")
        return con

    @staticmethod
    def _ensure_columns(con: sqlite3.Connection, table: str, cols: dict[str, str]) -> None:
        existing = {r["name"] for r in con.execute(f"PRAGMA table_info({table})").fetchall()}
        for col, ddl in cols.items():
            if col not in existing:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")

    def _init_schema(self) -> None:
        with _LOCK, closing(self._conn()) as con:
            con.execute("PRAGMA journal_mode=WAL")
            with con:
                con.executescript("""
                    CREATE TABLE IF NOT EXISTS regime_daily (
                        date TEXT PRIMARY KEY,
                        state TEXT NOT NULL,
                        up_cnt INTEGER DEFAULT 0,
                        down_cnt INTEGER DEFAULT 0,
                        lu_cnt INTEGER DEFAULT 0,
                        ld_cnt INTEGER DEFAULT 0,
                        est_amt_yi REAL DEFAULT 0,
                        bank_chg REAL DEFAULT 0,
                        sh_chg REAL DEFAULT 0,
                        cyb_chg REAL DEFAULT 0,
                        plu_avg REAL DEFAULT 0,
                        sz_above_ma20 INTEGER DEFAULT 1,
                        sh_above_ma20 INTEGER DEFAULT 1,
                        consec_bear INTEGER DEFAULT 0,
                        consec_panic INTEGER DEFAULT 0,
                        hot_sectors_json TEXT DEFAULT '[]',
                        fading_sectors_json TEXT DEFAULT '[]',
                        rot_sectors_json TEXT DEFAULT '[]',
                        reasons_json TEXT DEFAULT '[]',
                        summary TEXT DEFAULT '',
                        updated_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS watchlist_daily (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        date TEXT NOT NULL,
                        code TEXT NOT NULL,
                        name TEXT NOT NULL,
                        sector TEXT DEFAULT '',
                        strategy TEXT NOT NULL,
                        strategy_label TEXT DEFAULT '',
                        matched_json TEXT DEFAULT '[]',
                        quant_score REAL DEFAULT 0,
                        score_notes_json TEXT DEFAULT '[]',
                        ai_score REAL DEFAULT -1,
                        ai_verdict TEXT DEFAULT 'PENDING',
                        ai_reason TEXT DEFAULT '',
                        ai_risks_json TEXT DEFAULT '[]',
                        circ_mv_yi REAL,
                        prev_close REAL DEFAULT 0,
                        prev_chg REAL DEFAULT 0,
                        lu_5d INTEGER DEFAULT 0,
                        lu_10d INTEGER DEFAULT 0,
                        lu_20d INTEGER DEFAULT 0,
                        vol_ratio REAL,
                        ret_10d REAL,
                        dev_10d REAL,
                        dev_10d_prev REAL,
                        base_roll_next_10d_chg REAL,
                        overhead_pct REAL DEFAULT 0,
                        ma5 REAL,
                        ma10 REAL,
                        ma20 REAL,
                        entry_low_pct REAL DEFAULT -0.085,
                        entry_high_pct REAL DEFAULT -0.040,
                        target_zone TEXT DEFAULT '',
                        key_resistance REAL DEFAULT 0,
                        t1_key_level REAL DEFAULT 0,
                        tp_pct REAL DEFAULT 0.075,
                        sl_pct REAL DEFAULT -0.055,
                        max_hold_days INTEGER DEFAULT 1,
                        max_pos_pct REAL DEFAULT 0.35,
                        is_defensive INTEGER DEFAULT 0,
                        anchors_json TEXT DEFAULT '[]',
                        news_json TEXT DEFAULT '[]',
                        quant_rationale TEXT DEFAULT '',
                        status TEXT DEFAULT 'ACTIVE',
                        created_at TEXT NOT NULL,
                        UNIQUE(date, code)
                    );

                    CREATE TABLE IF NOT EXISTS swing_signals (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        date TEXT NOT NULL,
                        time TEXT NOT NULL,
                        code TEXT NOT NULL,
                        name TEXT NOT NULL,
                        sector TEXT DEFAULT '',
                        strategy TEXT NOT NULL,
                        direction TEXT NOT NULL,
                        trigger_reason TEXT DEFAULT '',
                        trigger_px REAL DEFAULT 0,
                        trigger_chg REAL DEFAULT 0,
                        vwap REAL DEFAULT 0,
                        weibi REAL DEFAULT 0,
                        active_buy_ratio REAL DEFAULT 0,
                        seal_decay_rate REAL DEFAULT 0,
                        anchor_status TEXT DEFAULT '',
                        ai_score REAL DEFAULT -1,
                        ai_action TEXT DEFAULT '',
                        ai_note TEXT DEFAULT '',
                        suggested_lots INTEGER DEFAULT 0,
                        suggested_amt REAL DEFAULT 0,
                        state TEXT DEFAULT 'PENDING',
                        created_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS positions (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        code TEXT NOT NULL,
                        name TEXT NOT NULL,
                        sector TEXT DEFAULT '',
                        strategy TEXT NOT NULL,
                        entry_date TEXT NOT NULL,
                        entry_time TEXT NOT NULL,
                        entry_px REAL NOT NULL,
                        shares INTEGER NOT NULL,
                        remaining_shares INTEGER NOT NULL,
                        cost_amt REAL NOT NULL,
                        key_resistance REAL DEFAULT 0,
                        t1_key_level REAL DEFAULT 0,
                        stop_loss_px REAL DEFAULT 0,
                        take_profit_px REAL DEFAULT 0,
                        max_hold_days INTEGER DEFAULT 1,
                        is_defensive INTEGER DEFAULT 0,
                        anchors_json TEXT DEFAULT '[]',
                        ma10 REAL,
                        ma20 REAL,
                        alerts_sent_json TEXT DEFAULT '[]',
                        state TEXT DEFAULT 'OPEN',
                        exit_date TEXT DEFAULT '',
                        exit_time TEXT DEFAULT '',
                        exit_px REAL DEFAULT 0,
                        exit_reason TEXT DEFAULT '',
                        realized_net_yuan REAL DEFAULT 0,
                        realized_net_pct REAL DEFAULT 0,
                        notes TEXT DEFAULT '',
                        updated_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS push_log (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        ts TEXT NOT NULL,
                        kind TEXT NOT NULL,
                        title TEXT NOT NULL,
                        channel TEXT DEFAULT '',
                        ok INTEGER DEFAULT 0,
                        error TEXT DEFAULT '',
                        ms INTEGER DEFAULT 0
                    );

                    CREATE TABLE IF NOT EXISTS meta_kv (
                        key TEXT PRIMARY KEY,
                        value TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );

                    CREATE INDEX IF NOT EXISTS idx_wl_date ON watchlist_daily(date);
                    CREATE INDEX IF NOT EXISTS idx_sig_date ON swing_signals(date);
                    CREATE INDEX IF NOT EXISTS idx_pos_state ON positions(state);
                """)
                self._ensure_columns(con, "regime_daily", {
                    "plu_avg": "REAL DEFAULT 0",
                    "sz_above_ma20": "INTEGER DEFAULT 1",
                    "sh_above_ma20": "INTEGER DEFAULT 1",
                    "consec_bear": "INTEGER DEFAULT 0",
                    "consec_panic": "INTEGER DEFAULT 0",
                    "hot_sectors_json": "TEXT DEFAULT '[]'",
                })
                self._ensure_columns(con, "watchlist_daily", {
                    "score_notes_json": "TEXT DEFAULT '[]'",
                    "dev_10d": "REAL",
                    "dev_10d_prev": "REAL",
                    "base_roll_next_10d_chg": "REAL",
                    "tp_pct": "REAL DEFAULT 0.075",
                    "sl_pct": "REAL DEFAULT -0.055",
                    "max_hold_days": "INTEGER DEFAULT 1",
                })
                self._ensure_columns(con, "swing_signals", {
                    "active_buy_ratio": "REAL DEFAULT 0",
                    "seal_decay_rate": "REAL DEFAULT 0",
                })
                self._ensure_columns(con, "positions", {
                    "max_hold_days": "INTEGER DEFAULT 1",
                })

    # ------------------------------------------------------------------ #
    # Meta KV
    # ------------------------------------------------------------------ #
    def set_meta(self, key: str, value: Any) -> None:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        raw = json.dumps(value, ensure_ascii=False)
        with _LOCK, closing(self._conn()) as con:
            with con:
                con.execute(
                    "INSERT INTO meta_kv(key, value, updated_at) VALUES(?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                    (key, raw, now),
                )

    def get_meta(self, key: str, default: Any = None) -> Any:
        with _LOCK, closing(self._conn()) as con:
            row = con.execute("SELECT value FROM meta_kv WHERE key=?", (key,)).fetchone()
        if not row:
            return default
        try:
            return json.loads(row["value"])
        except Exception:
            return default

    # ------------------------------------------------------------------ #
    # Regime
    # ------------------------------------------------------------------ #
    @staticmethod
    def _row_to_regime(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["hot_sectors"] = json.loads(d.pop("hot_sectors_json", "[]") or "[]")
        d["fading_sectors"] = json.loads(d.pop("fading_sectors_json", "[]") or "[]")
        d["rot_sectors"] = json.loads(d.pop("rot_sectors_json", "[]") or "[]")
        d["reasons"] = json.loads(d.pop("reasons_json", "[]") or "[]")
        d["sz_above_ma20"] = bool(d.get("sz_above_ma20", 1))
        d["sh_above_ma20"] = bool(d.get("sh_above_ma20", 1))
        return d

    def save_regime(self, rec: dict[str, Any]) -> None:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with _LOCK, closing(self._conn()) as con:
            with con:
                con.execute(
                    """
                    INSERT INTO regime_daily(
                        date, state, up_cnt, down_cnt, lu_cnt, ld_cnt, est_amt_yi,
                        bank_chg, sh_chg, cyb_chg, plu_avg, sz_above_ma20, sh_above_ma20,
                        consec_bear, consec_panic, hot_sectors_json,
                        fading_sectors_json, rot_sectors_json, reasons_json, summary, updated_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(date) DO UPDATE SET
                        state=excluded.state, up_cnt=excluded.up_cnt, down_cnt=excluded.down_cnt,
                        lu_cnt=excluded.lu_cnt, ld_cnt=excluded.ld_cnt, est_amt_yi=excluded.est_amt_yi,
                        bank_chg=excluded.bank_chg, sh_chg=excluded.sh_chg, cyb_chg=excluded.cyb_chg,
                        plu_avg=excluded.plu_avg, sz_above_ma20=excluded.sz_above_ma20,
                        sh_above_ma20=excluded.sh_above_ma20, consec_bear=excluded.consec_bear,
                        consec_panic=excluded.consec_panic, hot_sectors_json=excluded.hot_sectors_json,
                        fading_sectors_json=excluded.fading_sectors_json,
                        rot_sectors_json=excluded.rot_sectors_json,
                        reasons_json=excluded.reasons_json, summary=excluded.summary,
                        updated_at=excluded.updated_at
                    """,
                    (
                        rec["date"], rec["state"], int(rec.get("up_cnt", 0)), int(rec.get("down_cnt", 0)),
                        int(rec.get("lu_cnt", 0)), int(rec.get("ld_cnt", 0)), float(rec.get("est_amt_yi", 0.0)),
                        float(rec.get("bank_chg", 0.0)), float(rec.get("sh_chg", 0.0)), float(rec.get("cyb_chg", 0.0)),
                        float(rec.get("plu_avg", 0.0)),
                        1 if rec.get("sz_above_ma20", True) else 0,
                        1 if rec.get("sh_above_ma20", True) else 0,
                        int(rec.get("consec_bear", 0)), int(rec.get("consec_panic", 0)),
                        json.dumps(rec.get("hot_sectors") or [], ensure_ascii=False),
                        json.dumps(rec.get("fading_sectors") or [], ensure_ascii=False),
                        json.dumps(rec.get("rot_sectors") or [], ensure_ascii=False),
                        json.dumps(rec.get("reasons") or [], ensure_ascii=False),
                        str(rec.get("summary") or ""), now,
                    ),
                )

    def latest_regime(self, date: str | None = None) -> dict[str, Any] | None:
        with _LOCK, closing(self._conn()) as con:
            if date:
                row = con.execute("SELECT * FROM regime_daily WHERE date=?", (date,)).fetchone()
            else:
                row = con.execute("SELECT * FROM regime_daily ORDER BY date DESC LIMIT 1").fetchone()
        return self._row_to_regime(row) if row else None

    def get_prev_regime(self, before_date: str) -> dict[str, Any] | None:
        """P0-3：严格查询早于 before_date 的上一交易日周期记录，彻底杜绝同日重扫清零连跌熔断计数。"""
        with _LOCK, closing(self._conn()) as con:
            row = con.execute(
                "SELECT * FROM regime_daily WHERE date < ? ORDER BY date DESC LIMIT 1",
                (before_date,),
            ).fetchone()
        return self._row_to_regime(row) if row else None

    # ------------------------------------------------------------------ #
    # Watchlist
    # ------------------------------------------------------------------ #
    def _wl_params(self, date: str, it: dict[str, Any], now: str) -> tuple:
        return (
            date, it["code"], it["name"], it.get("sector", ""),
            it["strategy"], it.get("strategy_label", ""),
            json.dumps(it.get("matched_strategies") or [], ensure_ascii=False),
            float(it.get("quant_score", 0)),
            json.dumps(it.get("score_notes") or [], ensure_ascii=False),
            float(it.get("ai_score", -1)),
            str(it.get("ai_verdict", "PENDING")), str(it.get("ai_reason", "")),
            json.dumps(it.get("ai_risks") or [], ensure_ascii=False),
            it.get("circ_mv_yi"), float(it.get("prev_close", 0)), float(it.get("prev_chg", 0)),
            int(it.get("lu_5d", 0)), int(it.get("lu_10d", 0)), int(it.get("lu_20d", 0)),
            it.get("vol_ratio"), it.get("ret_10d"),
            it.get("dev_10d"), it.get("dev_10d_prev"), it.get("base_roll_next_10d_chg"),
            float(it.get("overhead_pct", 0)),
            it.get("ma5"), it.get("ma10"), it.get("ma20"),
            float(it.get("entry_low_pct", -0.085)), float(it.get("entry_high_pct", -0.040)),
            str(it.get("target_zone", "")), float(it.get("key_resistance", 0)),
            float(it.get("t1_key_level", 0)),
            float(it.get("tp_pct", 0.075)), float(it.get("sl_pct", -0.055)),
            int(it.get("max_hold_days", 1)),
            float(it.get("max_pos_pct", 0.35)),
            1 if it.get("is_defensive") else 0,
            json.dumps(it.get("anchors") or [], ensure_ascii=False),
            json.dumps(it.get("news") or [], ensure_ascii=False),
            str(it.get("quant_rationale", "")), str(it.get("status", "ACTIVE")), now,
        )

    def replace_watchlist(self, date: str, items: list[dict[str, Any]]) -> None:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with _LOCK, closing(self._conn()) as con:
            with con:
                con.execute("DELETE FROM watchlist_daily WHERE date=?", (date,))
                for it in items:
                    con.execute(
                        """
                        INSERT INTO watchlist_daily(
                            date, code, name, sector, strategy, strategy_label, matched_json,
                            quant_score, score_notes_json, ai_score, ai_verdict, ai_reason, ai_risks_json,
                            circ_mv_yi, prev_close, prev_chg, lu_5d, lu_10d, lu_20d,
                            vol_ratio, ret_10d, dev_10d, dev_10d_prev, base_roll_next_10d_chg,
                            overhead_pct, ma5, ma10, ma20,
                            entry_low_pct, entry_high_pct, target_zone, key_resistance,
                            t1_key_level, tp_pct, sl_pct, max_hold_days, max_pos_pct,
                            is_defensive, anchors_json, news_json, quant_rationale, status, created_at
                        ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                        """,
                        self._wl_params(date, it, now),
                    )

    def _row_to_wl(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["matched_strategies"] = json.loads(d.pop("matched_json", "[]") or "[]")
        d["score_notes"] = json.loads(d.pop("score_notes_json", "[]") or "[]")
        d["ai_risks"] = json.loads(d.pop("ai_risks_json", "[]") or "[]")
        d["anchors"] = json.loads(d.pop("anchors_json", "[]") or "[]")
        d["news"] = json.loads(d.pop("news_json", "[]") or "[]")
        d["is_defensive"] = bool(d.get("is_defensive"))
        return d

    def get_watchlist(self, date: str | None = None) -> tuple[str, list[dict[str, Any]]]:
        with _LOCK, closing(self._conn()) as con:
            if not date:
                r = con.execute("SELECT MAX(date) AS d FROM watchlist_daily").fetchone()
                date = r["d"] if (r and r["d"]) else ""
            if not date:
                return "", []
            rows = con.execute(
                "SELECT * FROM watchlist_daily WHERE date=? ORDER BY "
                "CASE WHEN ai_verdict='PASS' THEN 0 WHEN ai_verdict='WATCH' THEN 1 "
                "WHEN ai_verdict='PENDING' THEN 2 ELSE 3 END, "
                "(CASE WHEN ai_score>=0 THEN ai_score*0.6 + quant_score*0.4 ELSE quant_score END) DESC",
                (date,),
            ).fetchall()
        return date, [self._row_to_wl(r) for r in rows]

    def update_watchlist_status(self, date: str, code: str, status: str) -> None:
        with _LOCK, closing(self._conn()) as con:
            with con:
                con.execute(
                    "UPDATE watchlist_daily SET status=? WHERE date=? AND code=?",
                    (status, date, settings.clean_code(code)),
                )

    def upsert_watchlist_item(self, date: str, it: dict[str, Any]) -> None:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with _LOCK, closing(self._conn()) as con:
            with con:
                con.execute(
                    """
                    INSERT INTO watchlist_daily(
                        date, code, name, sector, strategy, strategy_label, matched_json,
                        quant_score, score_notes_json, ai_score, ai_verdict, ai_reason, ai_risks_json,
                        circ_mv_yi, prev_close, prev_chg, lu_5d, lu_10d, lu_20d,
                        vol_ratio, ret_10d, dev_10d, dev_10d_prev, base_roll_next_10d_chg,
                        overhead_pct, ma5, ma10, ma20,
                        entry_low_pct, entry_high_pct, target_zone, key_resistance,
                        t1_key_level, tp_pct, sl_pct, max_hold_days, max_pos_pct,
                        is_defensive, anchors_json, news_json, quant_rationale, status, created_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(date, code) DO UPDATE SET
                        status=excluded.status, target_zone=excluded.target_zone,
                        key_resistance=excluded.key_resistance, t1_key_level=excluded.t1_key_level,
                        ai_score=excluded.ai_score, ai_verdict=excluded.ai_verdict,
                        ai_reason=excluded.ai_reason
                    """,
                    self._wl_params(date, it, now),
                )

    # ------------------------------------------------------------------ #
    # Signals
    # ------------------------------------------------------------------ #
    def add_signal(self, sig: dict[str, Any]) -> int:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with _LOCK, closing(self._conn()) as con:
            with con:
                cur = con.execute(
                    """
                    INSERT INTO swing_signals(
                        date, time, code, name, sector, strategy, direction, trigger_reason,
                        trigger_px, trigger_chg, vwap, weibi, active_buy_ratio, seal_decay_rate,
                        anchor_status, ai_score, ai_action, ai_note, suggested_lots,
                        suggested_amt, state, created_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        sig["date"], sig["time"], sig["code"], sig["name"], sig.get("sector", ""),
                        sig["strategy"], sig["direction"], sig.get("trigger_reason", ""),
                        float(sig.get("trigger_px", 0)), float(sig.get("trigger_chg", 0)),
                        float(sig.get("vwap", 0)), float(sig.get("weibi", 0)),
                        float(sig.get("active_buy_ratio", 0)), float(sig.get("seal_decay_rate", 0)),
                        str(sig.get("anchor_status", "")), float(sig.get("ai_score", -1)),
                        str(sig.get("ai_action", "")), str(sig.get("ai_note", "")),
                        int(sig.get("suggested_lots", 0)), float(sig.get("suggested_amt", 0)),
                        str(sig.get("state", "PENDING")), now,
                    ),
                )
                return int(cur.lastrowid)

    def update_signal_ai(self, sid: int, ai_action: str, ai_score: float, ai_note: str, state: str) -> None:
        with _LOCK, closing(self._conn()) as con:
            with con:
                con.execute(
                    "UPDATE swing_signals SET ai_action=?, ai_score=?, ai_note=?, state=? WHERE id=?",
                    (ai_action, float(ai_score), ai_note, state, int(sid)),
                )

    def list_signals(self, date: str | None = None, limit: int = 80) -> list[dict[str, Any]]:
        with _LOCK, closing(self._conn()) as con:
            if date:
                rows = con.execute(
                    "SELECT * FROM swing_signals WHERE date=? ORDER BY id DESC LIMIT ?", (date, limit)
                ).fetchall()
            else:
                rows = con.execute("SELECT * FROM swing_signals ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def update_signal_state(self, sid: int, state: str) -> None:
        with _LOCK, closing(self._conn()) as con:
            with con:
                con.execute("UPDATE swing_signals SET state=? WHERE id=?", (state, int(sid)))

    def has_recent_signal(self, date: str, code: str, direction: str, reason_prefix: str = "") -> bool:
        with _LOCK, closing(self._conn()) as con:
            if reason_prefix:
                row = con.execute(
                    "SELECT 1 FROM swing_signals WHERE date=? AND code=? AND direction=? AND trigger_reason LIKE ? LIMIT 1",
                    (date, settings.clean_code(code), direction, f"{reason_prefix}%"),
                ).fetchone()
            else:
                row = con.execute(
                    "SELECT 1 FROM swing_signals WHERE date=? AND code=? AND direction=? LIMIT 1",
                    (date, settings.clean_code(code), direction),
                ).fetchone()
        return row is not None

    # ------------------------------------------------------------------ #
    # Positions
    # ------------------------------------------------------------------ #
    def open_position(self, pos: dict[str, Any]) -> int:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with _LOCK, closing(self._conn()) as con:
            with con:
                cur = con.execute(
                    """
                    INSERT INTO positions(
                        code, name, sector, strategy, entry_date, entry_time, entry_px,
                        shares, remaining_shares, cost_amt, key_resistance, t1_key_level,
                        stop_loss_px, take_profit_px, max_hold_days, is_defensive, anchors_json,
                        ma10, ma20, alerts_sent_json, state, notes, updated_at
                    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        settings.clean_code(pos["code"]), pos["name"], pos.get("sector", ""),
                        pos.get("strategy", "A_deep_dip"), pos["entry_date"], pos["entry_time"],
                        float(pos["entry_px"]), int(pos["shares"]), int(pos["shares"]),
                        float(pos["entry_px"]) * int(pos["shares"]),
                        float(pos.get("key_resistance") or 0), float(pos.get("t1_key_level") or 0),
                        float(pos.get("stop_loss_px") or 0), float(pos.get("take_profit_px") or 0),
                        int(pos.get("max_hold_days") or 1),
                        1 if pos.get("is_defensive") else 0,
                        json.dumps(pos.get("anchors") or [], ensure_ascii=False),
                        pos.get("ma10"), pos.get("ma20"), "[]", "OPEN", str(pos.get("notes") or ""), now,
                    ),
                )
                return int(cur.lastrowid)

    def _row_to_pos(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["anchors"] = json.loads(d.pop("anchors_json", "[]") or "[]")
        d["alerts_sent"] = json.loads(d.pop("alerts_sent_json", "[]") or "[]")
        d["is_defensive"] = bool(d.get("is_defensive"))
        return d

    def list_positions(self, state: str | None = "OPEN", limit: int = 100) -> list[dict[str, Any]]:
        with _LOCK, closing(self._conn()) as con:
            if state:
                rows = con.execute(
                    "SELECT * FROM positions WHERE state=? ORDER BY id DESC LIMIT ?", (state, limit)
                ).fetchall()
            else:
                rows = con.execute("SELECT * FROM positions ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [self._row_to_pos(r) for r in rows]

    def get_position(self, pid: int) -> dict[str, Any] | None:
        with _LOCK, closing(self._conn()) as con:
            row = con.execute("SELECT * FROM positions WHERE id=?", (int(pid),)).fetchone()
        return self._row_to_pos(row) if row else None

    def mark_position_alert(self, pid: int, alert_key: str) -> None:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with _LOCK, closing(self._conn()) as con:
            row = con.execute("SELECT alerts_sent_json FROM positions WHERE id=?", (int(pid),)).fetchone()
            if not row:
                return
            sent = json.loads(row["alerts_sent_json"] or "[]")
            if alert_key not in sent:
                sent.append(alert_key)
                with con:
                    con.execute(
                        "UPDATE positions SET alerts_sent_json=?, updated_at=? WHERE id=?",
                        (json.dumps(sent, ensure_ascii=False), now, int(pid)),
                    )

    def update_position_levels(self, pid: int, **kwargs) -> None:
        float_fields = {"key_resistance", "t1_key_level", "stop_loss_px", "take_profit_px"}
        int_fields = {"max_hold_days"}
        updates: dict[str, Any] = {}
        for k, v in kwargs.items():
            if v is None:
                continue
            if k in float_fields:
                fv = float(v)
                if fv < 0 or fv != fv:
                    raise ValueError(f"{k} 须为非负有效数字")
                updates[k] = round(fv, 3)
            elif k in int_fields:
                iv = int(v)
                if iv < 1 or iv > 30:
                    raise ValueError("max_hold_days 须在 1~30 之间")
                updates[k] = iv
            elif k == "notes":
                updates[k] = str(v)[:200]
        if not updates:
            return
        updates["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        cols = ", ".join(f"{k}=?" for k in updates)
        vals = list(updates.values()) + [int(pid)]
        with _LOCK, closing(self._conn()) as con:
            with con:
                con.execute(f"UPDATE positions SET {cols} WHERE id=?", vals)

    def close_or_reduce_position(
        self,
        pid: int,
        sell_shares: int,
        exit_px: float,
        exit_date: str,
        exit_time: str,
        exit_reason: str,
        net_yuan_delta: float,
        net_pct: float,
    ) -> dict[str, Any] | None:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with _LOCK, closing(self._conn()) as con:
            row = con.execute("SELECT * FROM positions WHERE id=?", (int(pid),)).fetchone()
            if not row:
                return None
            pos = self._row_to_pos(row)
            rem = max(0, int(pos["remaining_shares"]) - int(sell_shares))
            cum_yuan = float(pos.get("realized_net_yuan") or 0.0) + float(net_yuan_delta)
            new_state = "CLOSED" if rem == 0 else "OPEN"
            eff_pct = (cum_yuan / float(pos["cost_amt"]) * 100.0) if float(pos["cost_amt"]) > 0 else net_pct
            with con:
                con.execute(
                    """
                    UPDATE positions SET
                        remaining_shares=?, state=?, exit_date=?, exit_time=?,
                        exit_px=?, exit_reason=?, realized_net_yuan=?, realized_net_pct=?, updated_at=?
                    WHERE id=?
                    """,
                    (
                        rem, new_state, exit_date, exit_time, float(exit_px),
                        exit_reason, round(cum_yuan, 2), round(eff_pct, 2), now, int(pid),
                    ),
                )
        return self.get_position(pid)

    # ------------------------------------------------------------------ #
    # Push log & Stats
    # ------------------------------------------------------------------ #
    def log_push(self, kind: str, title: str, results: list[dict]) -> None:
        now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with _LOCK, closing(self._conn()) as con:
            with con:
                for r in results:
                    con.execute(
                        "INSERT INTO push_log(ts, kind, title, channel, ok, error, ms) VALUES(?,?,?,?,?,?,?)",
                        (now, kind, title, r.get("channel", ""), 1 if r.get("ok") else 0, r.get("error", ""), int(r.get("ms", 0))),
                    )

    def recent_pushes(self, limit: int = 40) -> list[dict[str, Any]]:
        with _LOCK, closing(self._conn()) as con:
            rows = con.execute("SELECT * FROM push_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def journal_summary(self) -> dict[str, Any]:
        closed = self.list_positions(state="CLOSED", limit=500)
        opened = self.list_positions(state="OPEN", limit=100)
        if not closed:
            return {
                "open_count": len(opened),
                "closed_count": 0,
                "win_count": 0,
                "win_rate": 0.0,
                "total_net_yuan": 0.0,
                "avg_net_pct": 0.0,
                "by_strategy": {},
            }
        wins = [p for p in closed if float(p.get("realized_net_yuan") or 0) > 0]
        tot_yuan = sum(float(p.get("realized_net_yuan") or 0) for p in closed)
        avg_pct = sum(float(p.get("realized_net_pct") or 0) for p in closed) / len(closed)
        by_s: dict[str, dict[str, Any]] = {}
        for p in closed:
            sk = p.get("strategy") or "UNKNOWN"
            b = by_s.setdefault(sk, {"count": 0, "wins": 0, "net_yuan": 0.0, "pcts": []})
            b["count"] += 1
            if float(p.get("realized_net_yuan") or 0) > 0:
                b["wins"] += 1
            b["net_yuan"] += float(p.get("realized_net_yuan") or 0)
            b["pcts"].append(float(p.get("realized_net_pct") or 0))
        for sk, b in by_s.items():
            b["win_rate"] = round(b["wins"] / b["count"] * 100.0, 1)
            b["avg_net_pct"] = round(sum(b["pcts"]) / len(b["pcts"]), 2)
            b["net_yuan"] = round(b["net_yuan"], 2)
            del b["pcts"]
        return {
            "open_count": len(opened),
            "closed_count": len(closed),
            "win_count": len(wins),
            "win_rate": round(len(wins) / len(closed) * 100.0, 1),
            "total_net_yuan": round(tot_yuan, 2),
            "avg_net_pct": round(avg_pct, 2),
            "by_strategy": by_s,
        }
