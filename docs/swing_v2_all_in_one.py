"""QUANT·SWING V2.2 全量后端代码合并单文件（已完成全部 6 P0 + 10 P1 + P2 审计修补，仅供外部 AI 审阅分析）。
合并来源：quant_orchestrator/swing/ 下全部 16 个 .py 文件（按依赖阅读顺序拼接，业务代码 100% 原样保留）。
目录索引：
  01. quant_orchestrator/swing/__init__.py (3 行)
  02. quant_orchestrator/swing/settings.py (280 行)
  03. quant_orchestrator/swing/storage.py (681 行)
  04. quant_orchestrator/swing/market_data.py (289 行)
  05. quant_orchestrator/swing/indicators.py (252 行)
  06. quant_orchestrator/swing/regime.py (246 行)
  07. quant_orchestrator/swing/strategies.py (424 行)
  08. quant_orchestrator/swing/backtest.py (539 行)
  09. quant_orchestrator/swing/ai_judge.py (253 行)
  10. quant_orchestrator/swing/notify_cards.py (200 行)
  11. quant_orchestrator/swing/rules.py (362 行)
  12. quant_orchestrator/swing/exit_rules.py (193 行)
  13. quant_orchestrator/swing/scanner.py (504 行)
  14. quant_orchestrator/swing/engine.py (628 行)
  15. quant_orchestrator/swing/server.py (165 行)
  16. quant_orchestrator/swing/__main__.py (98 行)
"""
from __future__ import annotations


################################################################################
# FILE 01/16: quant_orchestrator/swing/__init__.py (3 lines)
################################################################################

"""QUANT·SWING V2 — 独立 AI 选股与短线波段操盘系统（:8766，与 :8765 做T工作台物理隔离）。"""

__version__ = "2.0.0"

################################################################################
# FILE 02/16: quant_orchestrator/swing/settings.py (280 lines)
################################################################################

"""独立配置管理（data/swing.json，V2 审计校准版）。

首次加载时若 data/swing.json 不存在，只读继承 data/ai_watch.json 中的
Magpie / 模型路由与 QQ 邮箱推送配置并落盘到独立的 data/swing.json；
全程绝不写回 data/ai_watch.json，确保与 :8765 做T工作台彻底隔离。
"""
# [merged-to-top] from __future__ import annotations

import copy
import json
import os
import re
from pathlib import Path

from ..watch import costs, llm

ROOT = Path(__file__).resolve().parent.parent.parent
DATA_DIR = ROOT / "data"
SWING_CONFIG_PATH = DATA_DIR / "swing.json"
SWING_DB_PATH = DATA_DIR / "swing.db"
SWING_BACKTEST_CACHE = DATA_DIR / "swing_backtest_latest.json"
WATCH_CONFIG_PATH = DATA_DIR / "ai_watch.json"
SECTOR_MAP_PATH = DATA_DIR / "sector_map.json"
TRADE_DAYS_PATH = DATA_DIR / "a_share_trade_days.json"
QLIB_V4_DIR = DATA_DIR / "qlib_csv_v4"

# 主板代码正则（仅做沪深 10% 主板，剔除 300/688/8xx/4xx）
_MAIN_BOARD_RE = re.compile(r"^(600|601|603|605|000|001|002|003)\d{3}$")

DEFAULT: dict = {
    "version": "2.0",
    "server_port": 8766,
    "poll_sec": 3.0,
    # 账户与仓位档位（10万~30万级：2~3只核心持仓、单票30%~40%、硬止损-5.5%）
    "account_capital": 200_000.0,
    "max_positions": 3,
    "max_single_pos_pct": 0.35,
    "hard_max_single_pos_pct": 0.40,
    "max_same_sector_pos": 2,
    "assumed_notional": 60_000.0,
    # 交易费用口径（与 watch/costs.py 同源，严禁写死虚假常数）
    "fee_commission_rate": costs.DEFAULT_COMMISSION_RATE,
    "fee_min_commission": costs.DEFAULT_MIN_COMMISSION,
    "fee_stamp_duty": costs.DEFAULT_STAMP_DUTY,
    "fee_transfer_rate": costs.DEFAULT_TRANSFER_RATE,
    "fee_slippage": costs.DEFAULT_LIMIT_SLIPPAGE,
    "fee_stress_slippage": costs.DEFAULT_STRESS_SLIPPAGE,
    # 四大子策略开关（用户拍板：全加）
    "strategies": {
        "A_deep_dip": True,          # 策略A：主板核心冰点错杀 / 断板深水低吸
        "B_anti_nuke": True,         # 策略B：基准偏离压10天异动 + 缩量非一字反核撬板
        "C_ma_swing": True,          # 策略C：多头均线(MA5>10>20>60) + MACD水上缩绿柱5日波段
        "D_cycle_rot": True,         # 策略D：出监管冷却二波 + 异动退潮跷跷板/防御避险
    },
    # V2 选股参数：仅 3 条硬底线 + 宽区间弹性打分（消除过拟合硬截断）
    "universe": {
        "main_board_only": True,
        "min_daily_amount_yi": 5.0,  # 5日均额>=5亿，只做高流动性中盘真核心（IS实证剔除3亿以下杂毛）
        "min_price": 3.0,
        "max_price": 80.0,
        "min_quant_score": 70.0,     # 弹性评分准入线
        "gold_mv_min_yi": 50.0,      # 弹性加分区下限
        "gold_mv_max_yi": 200.0,     # 弹性加分区上限
        "small_mv_penalty_yi": 45.0, # 小盘渐进扣分线（非粗暴截断）
        "large_mv_penalty_yi": 350.0,
        "blacklist_codes": [],
        "blacklist_keywords": [
            "立案", "调查", "造假", "虚假记载", "风险警示", "退市", "ST",
            "起诉", "公诉", "违规担保", "资金占用", "大额减持", "业绩预亏",
            "业绩大幅下滑", "留置", "监管函", "警示函",
        ],
    },
    # V2 策略参数（含基准偏离压异动、5日波段参数、去静态委比盘口阈值）
    "params": {
        # 策略 A：深水分歧低吸
        "a_min_lu_10d": 1,
        "a_dip_min_pct": -0.085,
        "a_dip_max_pct": -0.040,
        "a_max_open_gap": 0.025,
        "a_tp_pct": 0.075,
        "a_sl_pct": -0.055,
        # 策略 B：基准指数偏离压异动反核（必须非一字死封）
        "b_min_dev10_prev": 0.70,    # 前前日对上证/深证A指 10 日累计偏离 >= 70%
        "b_min_lu_10d_alt": 3,
        "b_prev_drop_max": -0.080,
        "b_max_vol_ratio": 1.15,
        "b_tp_pct": 0.090,
        "b_sl_pct": -0.065,
        "b_anchor_min_rebound": 0.025,
        # 策略 C：多头均线 + MACD 水上 5 日波段（IS 实证 5 日 +10%/-7% 翻正）
        "c_min_lu_20d": 1,
        "c_dip_min_pct": -0.060,
        "c_dip_max_pct": -0.025,
        "c_ma20_tol": 0.050,
        "c_tp_pct": 0.100,
        "c_sl_pct": -0.070,
        "c_max_hold_days": 5,
        # 策略 D：出监管冷却二波 & 退潮防御跷跷板
        "d_min_lu_20d": 3,
        "d_cool_days_min": 2,
        "d_cool_days_max": 6,
        "d_tp_pct": 0.080,
        "d_sl_pct": -0.055,
        "d_max_hold_days": 2,
        "d_defensive_sectors": ["白酒", "酿酒行业", "黄金", "贵金属", "银行"],
        # 时间窗口铁律（跨周期通用硬防线）
        "entry_window_start": "09:30",
        "entry_window_end": "11:05",
        "allow_pm_planned_dip": True,
        "pm_entry_end": "14:30",
        "no_new_buy_after": "14:35",         # 硬锁：14:35后严禁无计划尾盘买
        "no_shallow_add_pct": -0.030,        # 硬锁：严禁浅跌(>-3%)主观情绪加仓
        "auction_check_start": "09:20",      # 09:20 起不可撤单有效竞价窗（09:15-09:19可撤单不发提示）
        "auction_check_end": "09:26",
        # V2 盘中微结构确认（替代静态五档委比；且严格排除涨跌停板内外盘语义反转）
        "min_active_buy_ratio": 0.54,        # 近期外盘主动买成交占比下限（仅连续竞价非涨跌停板有效）
        "min_active_flow_lots": 250.0,       # 窗口内有效主动成交增量门槛(手)，防散单晃动
        "tick_window_sec": 120.0,            # 仅统计近 120 秒内同交易时段 Tick
        "min_seal_decay_ratio": 0.18,        # 跌停撬板：连续采样卖一封单递减 >=18%
        "min_seal_peak_lots": 1000.0,        # 跌停撬板最低起始封单量(手)，防百手小单误触
        "min_seal_eaten_yuan": 1_500_000.0,  # 跌停封单减少金额至少 150 万元才视为真实吃货撬板
        "limit_up_active_sell_exit": 0.62,   # 仅板已松动/炸板时用主动卖盘占比逃顶（稳封涨停绝不读内盘！）
        # V2 市场周期门禁（区分 ICE_PANIC 错杀窗 vs FREEZE 连续熊市崩盘）
        "freeze_consec_bear_days": 2,        # 连续>=2日破MA20且昨涨停赚钱效应<-1% -> FREEZE
        "freeze_ld_count": 30,               # 单日跌停>=30且涨停<=跌停 -> FREEZE
        "ice_down_ratio": 0.72,
        "ice_ld_count": 15,
        "severe_dev_10d": 0.85,              # 对基准指数 10 日偏离 >=85% 触发异动退潮预警
        "fading_min_stocks": 2,              # 板块内至少 2 只触及严重异动才标退潮（实盘与回测统一口径）
        # 出场 0 延迟硬风控纪律
        "t1_deadline": "09:45",
        "t1_open_weak_drop": -0.030,
        "take_profit_target": 0.075,
        "hard_stop_loss": -0.055,
        "defensive_climax_chg": 0.075,
        "max_hold_days": 3,
    },
    # AI 裁判路由（独立配置，首次从 ai_watch.json 只读继承默认值）
    "ai_enabled": True,
    "ai_base_url": llm.MAGPIE_BASE_URL,
    "ai_api_key_env": "MAGPIE_API_KEY",
    "ai_scanner_model": "trae-cn/deepseek-v4.1-flash-max",
    "ai_intraday_model": "trae-cn/deepseek-v4.1-flash-max",
    "ai_fallback_model": "mobileclaw/deepseek-v4.1-flash",
    "ai_min_score": 65,
    "ai_timeout_sec": 25.0,
    "ai_max_tokens": 1800,
    "ai_max_candidates_review": 10,
    "auto_scan_after_close": "15:35",
    "push_enabled": True,
    "push": {
        "feishu_webhook": "",
        "wecom_webhook": "",
        "serverchan_key": "",
        "email_user": "",
        "email_auth_code": "",
        "email_to": "",
        "email_smtp_host": "smtp.qq.com",
        "email_smtp_port": 587,
    },
}


def is_main_board(code: str) -> bool:
    c = re.sub(r"^(sh|sz|bj|SH|SZ|BJ)", "", str(code or "").strip())
    return bool(_MAIN_BOARD_RE.match(c))


def clean_code(code: str) -> str:
    return re.sub(r"^(sh|sz|bj|SH|SZ|BJ)", "", str(code or "").strip())


def tc_symbol(code: str) -> str:
    s = str(code or "").strip().lower()
    if s.startswith(("sh", "sz", "bj")) and len(s) >= 8:
        return s
    c = clean_code(s)
    return f"sh{c}" if c.startswith(("6", "5")) else f"sz{c}"


def benchmark_symbol_for(code: str) -> str:
    """沪主板对标上证综指 sh000001，深主板对标深证A指 sz399107（离线回退 sh000905）。"""
    c = clean_code(code)
    return "sh000001" if c.startswith("6") else "sz399107"


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def _inherit_from_watch(cfg: dict) -> dict:
    if not WATCH_CONFIG_PATH.exists():
        return cfg
    try:
        w = json.loads(WATCH_CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return cfg
    out = copy.deepcopy(cfg)
    if w.get("ai_base_url"):
        out["ai_base_url"] = w["ai_base_url"]
    if w.get("ai_api_key_env"):
        out["ai_api_key_env"] = w["ai_api_key_env"]
    if w.get("model"):
        out["ai_scanner_model"] = w["model"]
        out["ai_intraday_model"] = w["model"]
    if w.get("ai_fallback_model"):
        out["ai_fallback_model"] = w["ai_fallback_model"]
    wpush = w.get("push") or {}
    for pk in ("email_user", "email_auth_code", "email_to", "email_smtp_host", "email_smtp_port"):
        if wpush.get(pk):
            out["push"][pk] = wpush[pk]
    return out


def load(path: Path | None = None) -> dict:
    p = path or SWING_CONFIG_PATH
    if p.exists():
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            return _deep_merge(DEFAULT, raw)
        except Exception:
            pass
    cfg = _inherit_from_watch(copy.deepcopy(DEFAULT))
    save(cfg, path=p)
    return cfg


def save(cfg: dict, path: Path | None = None) -> None:
    p = path or SWING_CONFIG_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def redacted_view(cfg: dict) -> dict:
    out = copy.deepcopy(cfg)
    push = out.get("push") or {}
    for secret_k in ("email_auth_code", "feishu_webhook", "wecom_webhook", "serverchan_key"):
        val = str(push.get(secret_k) or "")
        push[f"{secret_k}_set"] = bool(val)
        push[secret_k] = "" if not val else ("***" + val[-4:] if len(val) > 6 else "***")
    u = str(push.get("email_user") or "")
    if "@" in u:
        name, dom = u.split("@", 1)
        push["email_user_masked"] = (name[:2] + "***@" + dom) if len(name) > 2 else ("***@" + dom)
    else:
        push["email_user_masked"] = ""
    return out


def load_sector_map() -> dict[str, str]:
    if not SECTOR_MAP_PATH.exists():
        return {}
    try:
        raw = json.loads(SECTOR_MAP_PATH.read_text(encoding="utf-8"))
        return {clean_code(k): str(v) for k, v in raw.items()}
    except Exception:
        return {}


def load_trade_days() -> list[str]:
    if not TRADE_DAYS_PATH.exists():
        return []
    try:
        raw = json.loads(TRADE_DAYS_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return [str(x) for x in raw]
        if isinstance(raw, dict):
            days = raw.get("days") or raw.get("trade_days") or []
            return [str(x) for x in days]
    except Exception:
        pass
    return []

################################################################################
# FILE 03/16: quant_orchestrator/swing/storage.py (681 lines)
################################################################################

"""QUANT·SWING 独立 SQLite 持久化层（data/swing.db，V2.2 显式关闭连接 + 仅初始化 WAL）。"""
# [merged-to-top] from __future__ import annotations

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

################################################################################
# FILE 04/16: quant_orchestrator/swing/market_data.py (289 lines)
################################################################################

"""高速直连全 A 主板行情与新闻数据层（V2.2 指数键隔离 + 竞价虚拟撮合提取 + 基准本地持久化缓存）。"""
# [merged-to-top] from __future__ import annotations

import json
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from ..adapters import tencent_spot
from ..log import get_logger
from ..watch import feed as watch_feed
from . import settings

logger = get_logger(__name__)

_UA = {"User-Agent": "Mozilla/5.0"}
_INDEX_SYMBOLS = {
    "sh000001": "上证指数",
    "sz399001": "深证成指",
    "sz399107": "深证A指",
    "sz399006": "创业板指",
    "sh000852": "中证1000",
}
_BANK_PROXIES = ["601398", "601939", "601288", "601988", "600036", "601998"]


def mainboard_universe_codes() -> list[str]:
    """合并 qlib_csv_v4 与 sector_map 获取全量沪深主板代码清单（~3185 只）。"""
    codes: set[str] = set()
    if settings.QLIB_V4_DIR.exists():
        for fp in settings.QLIB_V4_DIR.glob("*.csv"):
            c = settings.clean_code(fp.stem)
            if settings.is_main_board(c):
                codes.add(c)
    for c in settings.load_sector_map():
        if settings.is_main_board(c):
            codes.add(c)
    return sorted(codes)


def _fetch_spot_batch(symbols: list[str], timeout: float = 6.0) -> dict[str, dict]:
    if not symbols:
        return {}
    tsyms = [s if s.startswith(("sh", "sz")) else settings.tc_symbol(s) for s in symbols]
    url = f"https://qt.gtimg.cn/q={','.join(tsyms)}"
    req = urllib.request.Request(url, headers=_UA)
    out: dict[str, dict] = {}
    try:
        with tencent_spot._DIRECT_OPENER.open(req, timeout=timeout) as resp:
            raw = resp.read().decode("gbk", errors="ignore")
        for line in raw.split(";"):
            line = line.strip()
            if not line:
                continue
            spot = tencent_spot._parse_spot(line)
            if spot and spot.get("代码"):
                ob = spot.get("五档") or {}
                b_list = ob.get("买") or []
                s_list = ob.get("卖") or []
                b_sum = sum(float(q or 0) for _, q in b_list)
                s_sum = sum(float(q or 0) for _, q in s_list)
                spot["委比"] = round((b_sum - s_sum) / (b_sum + s_sum), 4) if (b_sum + s_sum) > 0 else 0.0
                spot["买一价"] = float(b_list[0][0] or 0) if b_list else 0.0
                spot["买一量"] = float(b_list[0][1] or 0) if b_list else 0.0
                spot["卖一价"] = float(s_list[0][0] or 0) if s_list else 0.0
                spot["卖一量"] = float(s_list[0][1] or 0) if s_list else 0.0
                vol_sh = float(spot.get("成交量_手") or 0) * 100.0
                amt_yuan = float(spot.get("成交额_万") or 0) * 10000.0
                spot["vwap_est"] = round(amt_yuan / vol_sh, 3) if vol_sh > 0 and amt_yuan > 0 else float(spot.get("最新价") or 0)
                out_v = float(spot.get("外盘_手") or 0)
                in_v = float(spot.get("内盘_手") or 0)
                spot["cum_active_buy_ratio"] = round(out_v / (out_v + in_v), 4) if (out_v + in_v) > 0 else 0.5
                prefix = line.split("=")[0].replace("v_", "").strip().lower()
                # P2：指数仅按完整前缀键存储，绝不覆盖同短码个股（如 sh000001 vs 平安银行 000001）
                if prefix in _INDEX_SYMBOLS:
                    out[prefix] = spot
                else:
                    out[spot["代码"]] = spot
    except Exception as exc:
        logger.debug("腾讯批量快照失败(%d): %s", len(symbols), exc)
    return out


def fetch_spots(symbols: list[str], batch_size: int = 80, workers: int = 8) -> dict[str, dict]:
    uniq = list(dict.fromkeys(symbols))
    if not uniq:
        return {}
    if len(uniq) <= batch_size:
        return _fetch_spot_batch(uniq)
    batches = [uniq[i:i + batch_size] for i in range(0, len(uniq), batch_size)]
    merged: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=min(workers, len(batches))) as pool:
        futs = [pool.submit(_fetch_spot_batch, b) for b in batches]
        for fut in as_completed(futs):
            try:
                merged.update(fut.result())
            except Exception:
                pass
    return merged


def fetch_indices_and_banks() -> tuple[dict[str, dict], float]:
    syms = list(_INDEX_SYMBOLS.keys()) + _BANK_PROXIES
    spots = _fetch_spot_batch(syms, timeout=6.0)
    idx_out: dict[str, dict] = {}
    for tsym, nm in _INDEX_SYMBOLS.items():
        s = spots.get(tsym)
        if s:
            idx_out[tsym] = {
                "name": nm,
                "price": float(s.get("最新价") or 0),
                "chg": float(s.get("涨跌幅") or 0),
                "amount_yi": round(float(s.get("成交额_万") or 0) / 10000.0, 1),
            }
    b_chgs = [float(spots[c]["涨跌幅"]) for c in _BANK_PROXIES if c in spots and spots[c].get("最新价")]
    bank_avg = round(sum(b_chgs) / len(b_chgs), 2) if b_chgs else 0.0
    return idx_out, bank_avg


def fetch_daily_kline(code: str, bars: int = 90, timeout: float = 8.0) -> pd.DataFrame | None:
    """直连拉取腾讯前复权日线（最新至当日），列: date, open, high, low, close, volume(股)。"""
    tsym = settings.tc_symbol(code)
    url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={tsym},day,,,{bars},qfq"
    req = urllib.request.Request(url, headers=_UA)
    try:
        with tencent_spot._DIRECT_OPENER.open(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        node = (data.get("data") or {}).get(tsym) or {}
        rows = node.get("qfqday") or node.get("day") or []
        parsed = []
        for r in rows:
            if len(r) >= 6:
                parsed.append({
                    "date": str(r[0]),
                    "open": float(r[1]),
                    "close": float(r[2]),
                    "high": float(r[3]),
                    "low": float(r[4]),
                    "volume": float(r[5]) * 100.0,
                })
        if not parsed:
            return None
        return pd.DataFrame(parsed)
    except Exception as exc:
        logger.debug("日线拉取失败 %s: %s", code, exc)
        return None


def load_or_fetch_benchmark_kline(bsym: str, bars: int = 520) -> pd.DataFrame | None:
    """P1：拉取并持久化缓存基准指数日线（data/swing_bench_{bsym}.csv），防止 520 根滑窗丢历史或离线失败。"""
    cache_fp = settings.DATA_DIR / f"swing_bench_{bsym}.csv"
    frames: list[pd.DataFrame] = []
    if cache_fp.exists():
        try:
            frames.append(pd.read_csv(cache_fp, usecols=["date", "open", "high", "low", "close", "volume"]))
        except Exception:
            pass
    qlib_fp = settings.QLIB_V4_DIR / f"{bsym}.csv"
    if qlib_fp.exists():
        try:
            frames.append(pd.read_csv(qlib_fp, usecols=["date", "open", "high", "low", "close", "volume"]))
        except Exception:
            pass
    live_df = fetch_daily_kline(bsym, bars=bars)
    if live_df is not None and not live_df.empty:
        frames.append(live_df)
    if not frames:
        return None
    merged = (
        pd.concat(frames, ignore_index=True)
        .drop_duplicates(subset=["date"], keep="last")
        .sort_values("date")
        .reset_index(drop=True)
    )
    try:
        cache_fp.parent.mkdir(parents=True, exist_ok=True)
        merged.to_csv(cache_fp, index=False)
    except Exception:
        pass
    return merged


def fetch_benchmark_klines(bars: int = 90) -> dict[str, pd.DataFrame]:
    """拉取沪/深主板异动偏离计算基准日线（sh000001 上证综指 + sz399107 深证A指）。"""
    out: dict[str, pd.DataFrame] = {}
    for bsym in ("sh000001", "sz399107"):
        df = load_or_fetch_benchmark_kline(bsym, bars=max(bars, 120))
        if df is not None and not df.empty:
            out[bsym] = df.tail(max(bars, 90)).reset_index(drop=True)
    return out


def batch_fetch_daily_klines(codes: list[str], bars: int = 90, workers: int = 8) -> dict[str, pd.DataFrame]:
    out: dict[str, pd.DataFrame] = {}
    uniq = list(dict.fromkeys(settings.clean_code(c) for c in codes))
    if not uniq:
        return out
    with ThreadPoolExecutor(max_workers=min(workers, max(1, len(uniq)))) as pool:
        fmap = {pool.submit(fetch_daily_kline, c, bars): c for c in uniq}
        for fut in as_completed(fmap):
            c = fmap[fut]
            try:
                df = fut.result()
                if df is not None and not df.empty:
                    out[c] = df
            except Exception:
                pass
    return out


def fetch_intraday_minutes(code: str) -> pd.DataFrame | None:
    try:
        return watch_feed.minutes(settings.clean_code(code))
    except Exception:
        return None


def fetch_recent_news(code: str, hours: int = 48, limit: int = 6) -> list[dict[str, str]]:
    try:
        items = watch_feed.news(settings.clean_code(code), hours=hours, limit=limit, timeout=4.0)
        return [{"time": t.strftime("%m-%d %H:%M"), "title": title} for t, title in items]
    except Exception:
        return []


def extract_auction_price(spot: dict[str, Any], hhmm: str) -> float:
    """对齐 watch/engine.py：09:15-09:24 腾讯快照今开=0，优先取买一价==卖一价的真实虚拟撮合价。"""
    b1 = float(spot.get("买一价") or 0)
    s1 = float(spot.get("卖一价") or 0)
    op = float(spot.get("今开") or 0)
    px = float(spot.get("最新价") or 0)
    if "09:15" <= hhmm < "09:25":
        if b1 > 0 and s1 > 0 and abs(b1 - s1) < 1e-4:
            return b1
        if op > 0:
            return op
        return 0.0
    if op > 0:
        return op
    if b1 > 0 and s1 > 0 and abs(b1 - s1) < 1e-4:
        return b1
    return px


def is_trade_day(day: str) -> bool:
    tdays = settings.load_trade_days()
    if tdays and day <= tdays[-1]:
        return day in set(tdays)
    try:
        return datetime.strptime(day, "%Y-%m-%d").weekday() < 5
    except Exception:
        return True


def prev_trade_day(day: str) -> str:
    """返回严格早于 day 的最近一个 A 股交易日（交易日历过期/缺失时回退工作日）。"""
    tdays = settings.load_trade_days()
    if tdays and day <= tdays[-1]:
        prevs = [d for d in tdays if d < day]
        if prevs:
            return prevs[-1]
    dt = datetime.strptime(day, "%Y-%m-%d") - timedelta(days=1)
    while dt.weekday() >= 5:
        dt -= timedelta(days=1)
    return dt.strftime("%Y-%m-%d")


def current_market_phase(now: datetime | None = None) -> str:
    """判断当前 A 股交易时段（日历为空或过期时用工作日兜底，绝不把周末当交易日）。"""
    dt = now or datetime.now()
    day = dt.strftime("%Y-%m-%d")
    if not is_trade_day(day):
        return "休市"
    hhmm = dt.strftime("%H:%M")
    if hhmm < "09:15":
        return "未开盘"
    if "09:15" <= hhmm < "09:30":
        return "集合竞价"
    if "09:30" <= hhmm <= "11:30":
        return "早盘交易"
    if "11:30" < hhmm < "13:00":
        return "午间休市"
    if "13:00" <= hhmm <= "15:00":
        return "午盘交易"
    return "已收盘"

################################################################################
# FILE 05/16: quant_orchestrator/swing/indicators.py (252 lines)
################################################################################

"""V2.2 确定性日线特征与异动偏离指标计算（严格零未来函数：仅使用 <= t 的历史数据）。

V2.2 审计修补：
  - 精确涨跌停判定：按主板四舍五入分位 exact_lu/ld 结合价位档位判定，消除 3~5 元低价股 0.095 误判；
  - 停牌股对齐：按个股自身 10/30 根前的真实日期 date[t-10] 查基准指数区间涨幅，防止停牌造成个股与指数窗口错位；
  - 保留 dev_10d / dev_10d_prev / dev_30d / base_roll_next_10d_chg / is_one_word_ld / volume。
"""
# [merged-to-top] from __future__ import annotations

import numpy as np
import pandas as pd


def _ema(arr: np.ndarray, span: int) -> np.ndarray:
    alpha = 2.0 / (span + 1.0)
    out = np.empty_like(arr, dtype=np.float64)
    if len(arr) == 0:
        return out
    out[0] = arr[0]
    for i in range(1, len(arr)):
        out[i] = alpha * arr[i] + (1.0 - alpha) * out[i - 1]
    return out


def prepare_benchmark_map(bench_df: pd.DataFrame | None) -> dict[str, dict[str, float]]:
    """把基准指数日线预计算为 {date: {close, chg, ret_10d, ret_30d, ma10, ma20, ma20_slope}}。"""
    if bench_df is None or bench_df.empty:
        return {}
    b = bench_df.sort_values("date").reset_index(drop=True).copy()
    c = b["close"].astype(float)
    b["chg"] = c.pct_change()
    b["ret_10d"] = c.pct_change(10)
    b["ret_30d"] = c.pct_change(30)
    b["ma10"] = c.rolling(10).mean()
    b["ma20"] = c.rolling(20).mean()
    b["ma20_slope"] = b["ma20"] - b["ma20"].shift(5)
    out: dict[str, dict[str, float]] = {}
    for r in b.to_dict("records"):
        out[str(r["date"])] = {
            k: (None if isinstance(v, float) and np.isnan(v) else v)
            for k, v in r.items() if k != "date"
        }
    return out


def _exact_limit_mask(px: np.ndarray, prev_close: np.ndarray, direction: int) -> np.ndarray:
    """精确 A 股主板 10% 涨跌停判定（兼顾 3~5 元低价股防误判与前复权 0.01 微差）。"""
    valid = prev_close > 0
    if direction > 0:
        exact_lu = np.floor(prev_close * 110.0 + 0.5) / 100.0
        chg = np.where(valid, px / prev_close - 1.0, 0.0)
        low_px = prev_close < 10.0
        return valid & np.where(low_px, (px >= exact_lu - 0.005) | (chg >= 0.0985), chg >= 0.0975)
    exact_ld = np.floor(prev_close * 90.0 + 0.5) / 100.0
    chg = np.where(valid, px / prev_close - 1.0, 0.0)
    low_px = prev_close < 10.0
    return valid & np.where(low_px, (px <= exact_ld + 0.005) | (chg <= -0.0985), chg <= -0.0975)


def compute_daily_indicators(
    df: pd.DataFrame,
    bench_map: dict[str, dict[str, float]] | None = None,
) -> pd.DataFrame:
    """输入按 date 升序的日线 DataFrame（date, open, high, low, close, volume）。"""
    if df is None or df.empty:
        return pd.DataFrame()
    d = df.sort_values("date").reset_index(drop=True).copy()
    close = d["close"].astype(float).to_numpy()
    open_ = d["open"].astype(float).to_numpy()
    high = d["high"].astype(float).to_numpy()
    low = d["low"].astype(float).to_numpy()
    vol = d["volume"].astype(float).to_numpy()
    n = len(d)

    prev_close = np.empty(n, dtype=np.float64)
    prev_close[0] = np.nan
    prev_close[1:] = close[:-1]
    chg = np.where(prev_close > 0, close / prev_close - 1.0, np.nan)

    is_lu_b = _exact_limit_mask(close, prev_close, +1)
    is_ld_b = _exact_limit_mask(close, prev_close, -1)
    is_lu = is_lu_b.astype(np.int32)
    is_ld = is_ld_b.astype(np.int32)
    hit_lu = _exact_limit_mask(high, prev_close, +1)
    hit_ld = _exact_limit_mask(low, prev_close, -1)
    open_lu = _exact_limit_mask(open_, prev_close, +1)
    open_ld = _exact_limit_mask(open_, prev_close, -1)
    is_one_word_lu = hit_lu & open_lu & (high == low)
    is_one_word_ld = hit_ld & open_ld & (high == low)

    s_lu = pd.Series(is_lu)
    s_ld = pd.Series(is_ld)
    s_close = pd.Series(close)
    s_vol = pd.Series(vol)
    s_amt = pd.Series(close * vol)

    d["prev_close"] = prev_close
    d["chg"] = chg
    d["open_gap"] = np.where(prev_close > 0, open_ / prev_close - 1.0, np.nan)
    d["low_pct"] = np.where(prev_close > 0, low / prev_close - 1.0, np.nan)
    d["high_pct"] = np.where(prev_close > 0, high / prev_close - 1.0, np.nan)
    d["is_lu"] = is_lu
    d["is_ld"] = is_ld
    d["is_one_word_lu"] = is_one_word_lu
    d["is_one_word_ld"] = is_one_word_ld

    d["lu_5d"] = s_lu.rolling(5, min_periods=1).sum().astype(int)
    d["lu_10d"] = s_lu.rolling(10, min_periods=1).sum().astype(int)
    d["lu_20d"] = s_lu.rolling(20, min_periods=1).sum().astype(int)
    d["ld_5d"] = s_ld.rolling(5, min_periods=1).sum().astype(int)

    streak = np.zeros(n, dtype=np.int32)
    for i in range(n):
        streak[i] = (streak[i - 1] + 1) if (i > 0 and is_lu[i]) else int(is_lu[i])
    d["lu_streak"] = streak

    d["ret_3d"] = s_close.pct_change(3)
    d["ret_5d"] = s_close.pct_change(5)
    d["ret_10d"] = s_close.pct_change(10)
    d["ret_10d_prev"] = d["ret_10d"].shift(1)
    d["ret_20d"] = s_close.pct_change(20)
    d["ret_30d"] = s_close.pct_change(30)

    # V2.2：按个股自身起止日期对齐基准指数累计涨幅（防停牌错位）
    if bench_map:
        dates = d["date"].astype(str).tolist()
        b_r10 = np.full(n, np.nan, dtype=float)
        b_r30 = np.full(n, np.nan, dtype=float)
        for i in range(n):
            b_now = (bench_map.get(dates[i]) or {}).get("close")
            if b_now is None or b_now <= 0:
                continue
            if i >= 10:
                b_10 = (bench_map.get(dates[i - 10]) or {}).get("close")
                if b_10 and b_10 > 0:
                    b_r10[i] = b_now / b_10 - 1.0
                else:
                    r10_fb = (bench_map.get(dates[i]) or {}).get("ret_10d")
                    if r10_fb is not None:
                        b_r10[i] = float(r10_fb)
            if i >= 30:
                b_30 = (bench_map.get(dates[i - 30]) or {}).get("close")
                if b_30 and b_30 > 0:
                    b_r30[i] = b_now / b_30 - 1.0
                else:
                    r30_fb = (bench_map.get(dates[i]) or {}).get("ret_30d")
                    if r30_fb is not None:
                        b_r30[i] = float(r30_fb)
        d["dev_10d"] = np.where(np.isnan(b_r10), d["ret_10d"], d["ret_10d"] - b_r10)
        d["dev_30d"] = np.where(np.isnan(b_r30), d["ret_30d"], d["ret_30d"] - b_r30)
    else:
        d["dev_10d"] = d["ret_10d"]
        d["dev_30d"] = d["ret_30d"]
    d["dev_10d_prev"] = d["dev_10d"].shift(1)
    d["base_roll_next_10d_chg"] = pd.Series(chg).shift(9)
    d["base_rolled_today_10d_chg"] = pd.Series(chg).shift(10)

    for m in (5, 10, 20, 30, 60):
        d[f"ma{m}"] = s_close.rolling(m, min_periods=m).mean()
    d["ma5_slope"] = d["ma5"] - d["ma5"].shift(1)
    d["ma20_slope"] = d["ma20"] - d["ma20"].shift(3)
    d["ma_bull"] = (
        (d["ma5"] > d["ma10"])
        & (d["ma10"] > d["ma20"])
        & (d["ma20"] > d["ma60"])
        & (d["ma20_slope"] > 0)
    )
    d["dist_ma5"] = d["close"] / d["ma5"] - 1.0
    d["dist_ma10"] = d["close"] / d["ma10"] - 1.0
    d["dist_ma20"] = d["close"] / d["ma20"] - 1.0

    ma5_vol_prev = s_vol.shift(1).rolling(5, min_periods=3).mean()
    d["ma5_vol_prev"] = ma5_vol_prev
    d["vol_ratio"] = np.where(ma5_vol_prev > 0, vol / ma5_vol_prev, np.nan)
    d["amount_yuan"] = s_amt
    d["ma5_amount_yi"] = s_amt.rolling(5, min_periods=3).mean() / 1e8

    ema12 = _ema(close, 12)
    ema26 = _ema(close, 26)
    diff = ema12 - ema26
    dea = _ema(diff, 9)
    hist = (diff - dea) * 2.0
    d["macd_diff"] = diff
    d["macd_dea"] = dea
    d["macd_hist"] = hist
    prev_hist = pd.Series(hist).shift(1).to_numpy()
    d["macd_above_zero_shrinking"] = (
        (diff > 0)
        & (dea > 0)
        & (
            ((hist < 0) & (hist > prev_hist))
            | ((hist >= 0) & (prev_hist < 0))
            | ((hist >= 0) & (hist <= 0.08 * np.maximum(np.abs(diff), 0.01)))
        )
    )

    d["high_10d"] = pd.Series(high).rolling(10, min_periods=3).max()
    d["high_20d"] = pd.Series(high).rolling(20, min_periods=5).max()
    d["low_10d"] = pd.Series(low).rolling(10, min_periods=3).min()

    days_since_lu = np.full(n, 999, dtype=np.int32)
    last_lu = -999
    for i in range(n):
        if is_lu[i]:
            last_lu = i
        if last_lu >= 0:
            days_since_lu[i] = i - last_lu
    d["days_since_lu"] = days_since_lu

    overhead = np.full(n, np.nan, dtype=np.float64)
    typ = (high + low + close * 2.0) / 4.0
    decay = np.power(0.95, np.arange(59, -1, -1))
    for i in range(19, n):
        start = max(0, i - 59)
        w = vol[start:i + 1] * decay[-(i - start + 1):]
        tot = w.sum()
        if tot > 0:
            above = w[typ[start:i + 1] > close[i] * 1.015].sum()
            overhead[i] = above / tot
    d["overhead_supply_pct"] = overhead

    dbl_top = np.zeros(n, dtype=bool)
    for i in range(20, n):
        win_h = high[i - 12:i + 1]
        peak = win_h.max()
        if peak <= 0 or peak < high[i - 20:i + 1].max() * 0.995:
            continue
        if close[i] <= close[i - 15] * 1.15:
            continue
        near_idx = np.where(win_h >= peak * 0.992)[0]
        if len(near_idx) >= 2 and (near_idx[-1] - near_idx[0]) >= 2:
            if near_idx[-1] >= len(win_h) - 3 and close[i] < peak * 0.985:
                dbl_top[i] = True
    d["is_double_top"] = dbl_top
    return d


def latest_feature_snapshot(df_ind: pd.DataFrame) -> dict | None:
    if df_ind is None or df_ind.empty:
        return None
    row = df_ind.iloc[-1]
    out = {}
    for k, v in row.items():
        if isinstance(v, (np.bool_, bool)):
            out[k] = bool(v)
        elif isinstance(v, (np.integer, int)):
            out[k] = int(v)
        elif isinstance(v, (np.floating, float)):
            out[k] = None if np.isnan(v) else round(float(v), 6)
        else:
            out[k] = str(v)
    return out

################################################################################
# FILE 06/16: quant_orchestrator/swing/regime.py (246 lines)
################################################################################

"""V2.2 四态市场周期与情绪门禁（PASS / REDUCE / ICE_PANIC / FREEZE）+ Fail-Closed 保护。

V2.2 审计修补：
  - P0-6 Fail-Closed：全主板有效样本不足（或行情拉取失败）时强制返回 FREEZE + data_ok=False，绝不默认 PASS；
  - P1 对齐：fading_sectors 阈值统一读取 params.fading_min_stocks（默认 2，与 backtest.py 一致）；
  - P2：涨跌停判定优先用快照涨跌停价，缺失时按精确主板分位公式；lu_codes_today 不再截断 120 只。
"""
# [merged-to-top] from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
from typing import Any

from . import market_data, settings


def evaluate_market_regime(
    all_spots: dict[str, dict],
    cfg: dict,
    indices: dict[str, dict] | None = None,
    bank_chg: float | None = None,
    severe_dev_by_sector: dict[str, list[str]] | None = None,
    trade_date: str | None = None,
    prev_lu_codes: list[str] | None = None,
    bench_flags: dict[str, Any] | None = None,
    prev_consec_bear: int = 0,
    prev_consec_panic: int = 0,
    min_valid_samples: int = 50,
) -> dict[str, Any]:
    """根据全 A 主板实时/收盘快照 + 基准指数趋势计算当日 V2.2 四态周期门禁。"""
    p = cfg.get("params") or {}
    sector_map = settings.load_sector_map()
    if indices is None or bank_chg is None:
        idx_res, b_res = market_data.fetch_indices_and_banks()
        indices = indices if indices is not None else idx_res
        bank_chg = bank_chg if bank_chg is not None else b_res

    up_cnt = 0
    down_cnt = 0
    flat_cnt = 0
    lu_cnt = 0
    ld_cnt = 0
    mb_amt_yi = 0.0
    below_avg_cnt = 0
    lu_codes_today: list[str] = []
    sec_chgs: dict[str, list[float]] = defaultdict(list)
    sec_lu: Counter = Counter()

    prev_lu_set = set(settings.clean_code(c) for c in (prev_lu_codes or []))
    plu_chgs: list[float] = []

    for code, s in (all_spots or {}).items():
        if not settings.is_main_board(code):
            continue
        px = float(s.get("最新价") or 0)
        prev = float(s.get("昨收") or 0)
        if px <= 0 or prev <= 0:
            continue
        if "ST" in str(s.get("名称") or "").upper():
            continue
        chg = px / prev - 1.0
        if chg > 0.0001:
            up_cnt += 1
        elif chg < -0.0001:
            down_cnt += 1
        else:
            flat_cnt += 1

        if code in prev_lu_set:
            plu_chgs.append(chg * 100.0)

        lu_px = float(s.get("涨停价") or 0)
        ld_px = float(s.get("跌停价") or 0)
        is_lu = (lu_px > 0 and px >= lu_px - 0.005) or (lu_px <= 0 and chg >= 0.0985)
        is_ld = (ld_px > 0 and px <= ld_px + 0.005) or (ld_px <= 0 and chg <= -0.0985)
        if is_lu:
            lu_cnt += 1
            lu_codes_today.append(code)
        if is_ld:
            ld_cnt += 1

        amt_yi = float(s.get("成交额_万") or 0) / 10000.0
        mb_amt_yi += amt_yi
        vwap_est = float(s.get("vwap_est") or 0)
        if vwap_est > 0 and px < vwap_est * 0.998:
            below_avg_cnt += 1

        sec = sector_map.get(code)
        if sec:
            sec_chgs[sec].append(chg * 100.0)
            if is_lu:
                sec_lu[sec] += 1

    valid_total = up_cnt + down_cnt + flat_cnt
    dt_str = trade_date or ""
    if not dt_str:
        for s in (all_spots or {}).values():
            t = str(s.get("时间") or "")
            if len(t) >= 8 and t[:8].isdigit():
                dt_str = f"{t[:4]}-{t[4:6]}-{t[6:8]}"
                break
    if not dt_str:
        dt_str = datetime.now().strftime("%Y-%m-%d")

    sh_chg = float((indices.get("sh000001") or {}).get("chg") or 0.0)
    cyb_chg = float((indices.get("sz399006") or {}).get("chg") or 0.0)

    # P0-6 Fail-Closed：全主板有效样本严重缺失时绝不放行 PASS
    if valid_total < min_valid_samples:
        reason = f"行情数据异常(有效主板样本仅{valid_total}<{min_valid_samples})，Fail-Closed强制熔断禁止新开仓"
        return {
            "date": dt_str, "data_ok": False, "state": "FREEZE",
            "up_cnt": up_cnt, "down_cnt": down_cnt, "flat_cnt": flat_cnt,
            "down_ratio": 0.0, "below_vwap_ratio": 0.0, "lu_cnt": lu_cnt, "ld_cnt": ld_cnt,
            "est_amt_yi": 0.0, "bank_chg": float(bank_chg or 0.0), "sh_chg": sh_chg, "cyb_chg": cyb_chg,
            "plu_avg": 0.0, "sz_above_ma20": False, "sh_above_ma20": False,
            "consec_bear": prev_consec_bear, "consec_panic": prev_consec_panic,
            "lu_codes_today": [], "indices": indices, "hot_sectors": [], "weak_sectors": [],
            "fading_sectors": [], "rot_sectors": [], "reasons": [reason], "summary": reason,
        }

    total = max(1, valid_total)
    down_ratio = down_cnt / total
    below_vwap_ratio = below_avg_cnt / total
    est_all_amt_yi = round(mb_amt_yi / 0.65, 1)
    plu_avg = round(sum(plu_chgs) / len(plu_chgs), 2) if plu_chgs else 0.0

    # P0-6：基准指数日线缺失时 Fail-Closed 视为 False（进入保守 REDUCE，不盲目乐观）
    bflags = bench_flags or {}
    bench_ok = bool(bflags.get("bench_ok", True))
    sz_above = bool(bflags.get("sz_above_ma20", False)) if bench_ok else False
    sz_slope = float(bflags.get("sz_ma20_slope", 0.0))
    sh_above = bool(bflags.get("sh_above_ma20", False)) if bench_ok else False

    sec_rank = []
    for sec, arr in sec_chgs.items():
        if len(arr) >= 5:
            sec_rank.append({
                "sector": sec,
                "avg_chg": round(sum(arr) / len(arr), 2),
                "lu_cnt": int(sec_lu[sec]),
                "count": len(arr),
            })
    sec_rank.sort(key=lambda x: (x["lu_cnt"], x["avg_chg"]), reverse=True)
    hot_sectors = sec_rank[:6]
    weak_sectors = sorted(sec_rank, key=lambda x: x["avg_chg"])[:4]

    freeze_consec_bear = int(p.get("freeze_consec_bear_days", 2))
    freeze_ld_cnt = int(p.get("freeze_ld_count", 30))
    ice_down = float(p.get("ice_down_ratio", 0.72))
    ice_ld = int(p.get("ice_ld_count", 15))

    is_bear_day = bench_ok and (not sz_above) and (sz_slope < 0) and (plu_avg < -0.5 or ld_cnt >= 20 or down_ratio >= ice_down)
    consec_bear = (prev_consec_bear + 1) if is_bear_day else 0
    is_panic_day = (down_ratio >= ice_down and ld_cnt >= ice_ld) or (bool(plu_chgs) and plu_avg <= -1.0 and ld_cnt >= 12)
    consec_panic = (prev_consec_panic + 1) if is_panic_day else 0

    reasons: list[str] = []
    if (
        consec_bear >= freeze_consec_bear
        or (ld_cnt >= freeze_ld_cnt and lu_cnt <= ld_cnt)
        or consec_panic >= 3
        or (down_ratio >= 0.78 and lu_cnt <= max(ld_cnt, 12))
    ):
        state = "FREEZE"
        reasons.append(
            f"空仓熔断(FREEZE)：主板跌{down_ratio*100:.1f}% / 涨停{lu_cnt}:跌停{ld_cnt}"
            + (f" / 连续主跌{consec_bear}天" if consec_bear >= freeze_consec_bear else "")
            + (f" / 昨涨停均{plu_avg:+.2f}%" if plu_chgs else "")
            + "，禁开多头进攻仓，仅观察防御跷跷板"
        )
    elif is_panic_day:
        state = "ICE_PANIC"
        reasons.append(
            f"冰点错杀修复窗(ICE_PANIC)：主板跌{down_ratio*100:.1f}% / 跌停{ld_cnt}家"
            + (f" / 昨涨停均{plu_avg:+.2f}%" if plu_chgs else "")
            + "，非连续崩盘，次日核心深水错杀低吸与缩量反核历史期望显著占优"
        )
    elif (
        (not bench_ok)
        or (not sz_above)
        or down_ratio >= 0.65
        or (ld_cnt >= 20 and lu_cnt < ld_cnt * 1.5)
        or (below_vwap_ratio >= 0.80 and sh_chg < -0.5)
        or (float(bank_chg or 0.0) >= 1.2 and cyb_chg <= -1.2)
    ):
        state = "REDUCE"
        if not bench_ok:
            reasons.append("基准指数日线获取缺失，Fail-Closed 保守降级为 REDUCE")
        elif not sz_above:
            reasons.append("深证A指位于MA20下方，趋势偏弱降仓精选")
        if float(bank_chg or 0.0) >= 1.2 and cyb_chg <= -1.2:
            reasons.append(f"银行护盘抽血({bank_chg:+.2f}%)、创业板弱势({cyb_chg:+.2f}%)，忌追高")
        if down_ratio >= 0.65 or ld_cnt >= 20:
            reasons.append(f"分化偏弱(下跌{down_ratio*100:.1f}%, 跌停{ld_cnt}家)，暂停多头进攻仅看防御")
        if not reasons:
            reasons.append(f"{below_vwap_ratio*100:.0f}%个股在均价下方，场内抛压重")
    else:
        state = "PASS"
        reasons.append(
            f"正常活跃期(PASS)：上涨{up_cnt}/下跌{down_cnt}，涨停{lu_cnt}/跌停{ld_cnt}"
            + (f"，昨涨停均{plu_avg:+.2f}%" if plu_chgs else "")
            + "，严格只做预案深水与缩量核心，禁止浅水追高"
        )

    fading_min = int(p.get("fading_min_stocks", 2))
    fading_sectors = sorted([s for s, lst in (severe_dev_by_sector or {}).items() if len(lst) >= fading_min])
    rot_sectors: list[str] = []
    if hot_sectors:
        top_names = "、".join(f"{x['sector']}({x['lu_cnt']}板/{x['avg_chg']:+.1f}%)" for x in hot_sectors[:3])
        rot_sectors.append(f"当日领涨主线：{top_names}")
    if fading_sectors:
        reasons.append(f"异动退潮预警：{'/'.join(fading_sectors[:3])} 存在>={fading_min}只10日基准偏离>=85%高标，次日防兑现")
        rot_sectors.append("高位异动退潮后关注低位承接跷跷板（机械/机器人、低位AI应用、消费）")
    if state in ("REDUCE", "FREEZE", "ICE_PANIC"):
        rot_sectors.append("防御跷跷板：白酒/黄金抗跌走强可轻仓潜伏，但全场一致避险冲高(+7.5%)即反向兑现")

    return {
        "date": dt_str,
        "data_ok": True,
        "state": state,
        "up_cnt": up_cnt,
        "down_cnt": down_cnt,
        "flat_cnt": flat_cnt,
        "down_ratio": round(down_ratio * 100.0, 1),
        "below_vwap_ratio": round(below_vwap_ratio * 100.0, 1),
        "lu_cnt": lu_cnt,
        "ld_cnt": ld_cnt,
        "est_amt_yi": est_all_amt_yi,
        "bank_chg": float(bank_chg or 0.0),
        "sh_chg": sh_chg,
        "cyb_chg": cyb_chg,
        "plu_avg": plu_avg,
        "sz_above_ma20": sz_above,
        "sh_above_ma20": sh_above,
        "consec_bear": consec_bear,
        "consec_panic": consec_panic,
        "lu_codes_today": lu_codes_today,
        "indices": indices,
        "hot_sectors": hot_sectors,
        "weak_sectors": weak_sectors,
        "fading_sectors": fading_sectors,
        "rot_sectors": rot_sectors,
        "reasons": reasons,
        "summary": "；".join(reasons),
    }

################################################################################
# FILE 07/16: quant_orchestrator/swing/strategies.py (424 lines)
################################################################################

"""V2.2 盘前四策略弹性评分引擎（ST正则词边界 + 停牌硬剔除 + 5亿口径统一 + 双分保留）。"""
# [merged-to-top] from __future__ import annotations

import math
import re
from typing import Any

from . import settings

STRATEGY_LABELS = {
    "A_deep_dip": "A·冰点错杀/深水分歧低吸",
    "B_anti_nuke": "B·指数偏离压异动反核",
    "C_ma_swing": "C·多头均线MACD 5日波段",
    "D_cycle_rot": "D·出监管二波/防御跷跷板",
}

# P1：带词边界的 ST 匹配，防止误杀含 TEST / LIST / BEST / POST / FIRST / STEM 的新闻标题
_ST_NEWS_RE = re.compile(r"(?<![A-Za-z])\*?ST(?![A-Za-z])", re.IGNORECASE)


def _safe_float(v: Any) -> float | None:
    if v is None:
        return None
    try:
        f = float(v)
        return None if math.isnan(f) else f
    except (TypeError, ValueError):
        return None


def _news_hits_keyword(title: str, kw: str) -> bool:
    if not kw:
        return False
    if kw.upper() == "ST":
        return bool(_ST_NEWS_RE.search(title))
    return kw in title


def check_hard_vetoes(
    feat: dict[str, Any],
    code: str,
    name: str,
    cfg: dict,
    news_titles: list[str] | None = None,
) -> list[str]:
    """V2.2 跨周期通用硬底线（主板非ST/黑名单、非停牌、流动性>=5亿、非一字死封、无硬利空）。"""
    vetoes: list[str] = []
    u = cfg.get("universe") or {}
    c = settings.clean_code(code)

    if u.get("main_board_only", True) and not settings.is_main_board(c):
        vetoes.append("非沪深主板(剔除300/688/北交所)")
    if "ST" in str(name or "").upper() or "退" in str(name or ""):
        vetoes.append("ST/退市风险标的")
    if c in set(settings.clean_code(x) for x in (u.get("blacklist_codes") or [])):
        vetoes.append("个人禁买/黑名单标的")

    px = _safe_float(feat.get("close"))
    if px is None or px < float(u.get("min_price", 3.0)) or px > float(u.get("max_price", 80.0)):
        vetoes.append(f"价格越界({px})")

    # P1：停牌/零成交硬剔除，避免 vol=0 导致 vol_ratio=0.0 在缩量策略反吃加分
    vol = _safe_float(feat.get("volume"))
    if vol is not None and vol <= 0:
        vetoes.append("当日停牌/零成交")

    ma5_amt = _safe_float(feat.get("ma5_amount_yi"))
    min_amt = float(u.get("min_daily_amount_yi", 5.0))
    if ma5_amt is not None and ma5_amt < min_amt:
        vetoes.append(f"流动性不足(5日均额{ma5_amt:.2f}亿<{min_amt}亿)")

    if feat.get("is_one_word_ld"):
        vetoes.append("前日一字死封跌停(流动性枯竭)")

    if news_titles:
        kws = u.get("blacklist_keywords") or []
        for title in news_titles:
            for kw in kws:
                if _news_hits_keyword(str(title), str(kw)):
                    vetoes.append(f"新增硬利空({kw}): {str(title)[:26]}")
                    break
            if any(v.startswith("新增硬利空") for v in vetoes):
                break
    return vetoes


def compute_elastic_adjustments(
    feat: dict[str, Any],
    cfg: dict,
    circ_mv_yi: float | None = None,
) -> tuple[float, float, list[str]]:
    """宽区间弹性加/扣分器，返回 (总调分, 仅市值调分, 明细标签)。"""
    u = cfg.get("universe") or {}
    delta = 0.0
    mv_delta = 0.0
    notes: list[str] = []

    if circ_mv_yi is not None and circ_mv_yi > 0:
        if 60.0 <= circ_mv_yi <= 150.0:
            mv_delta = 8.0
            notes.append(f"黄金中盘({circ_mv_yi:.0f}亿 +8)")
        elif float(u.get("gold_mv_min_yi", 50.0)) <= circ_mv_yi <= float(u.get("gold_mv_max_yi", 200.0)):
            mv_delta = 4.0
            notes.append(f"舒适市值({circ_mv_yi:.0f}亿 +4)")
        elif circ_mv_yi < float(u.get("small_mv_penalty_yi", 45.0)):
            mv_delta = -14.0
            notes.append(f"小盘易核({circ_mv_yi:.0f}亿 -14)")
        elif circ_mv_yi > float(u.get("large_mv_penalty_yi", 350.0)):
            mv_delta = -8.0
            notes.append(f"大盘弹性弱({circ_mv_yi:.0f}亿 -8)")
        delta += mv_delta

    ov = _safe_float(feat.get("overhead_supply_pct"))
    if ov is not None:
        if ov < 0.18:
            delta += 6.0
            notes.append(f"筹码极轻({ov*100:.0f}% +6)")
        elif ov >= 0.45:
            delta -= 20.0
            notes.append(f"重套牢压制({ov*100:.0f}% -20)")
        elif ov >= 0.35:
            delta -= 8.0
            notes.append(f"中度套牢({ov*100:.0f}% -8)")

    chg = _safe_float(feat.get("chg")) or 0.0
    vr = _safe_float(feat.get("vol_ratio"))
    if chg <= -0.080 and vr is not None:
        if vr >= 1.80:
            delta -= 35.0
            notes.append(f"巨量派发跌停(量比{vr:.2f}x -35)")
        elif vr >= 1.40:
            delta -= 16.0
            notes.append(f"放量下杀(量比{vr:.2f}x -16)")

    if feat.get("is_double_top"):
        delta -= 22.0
        notes.append("高位对子顶(-22)")

    amt5 = _safe_float(feat.get("ma5_amount_yi")) or 0.0
    if amt5 >= 8.0:
        delta += 5.0
        notes.append(f"高流动性({amt5:.1f}亿 +5)")
    return delta, mv_delta, notes


def evaluate_premarket_candidate(
    feat: dict[str, Any],
    code: str,
    name: str,
    sector: str,
    cfg: dict,
    circ_mv_yi: float | None = None,
    news_titles: list[str] | None = None,
    regime_state: str = "PASS",
    fading_sectors: set[str] | None = None,
) -> dict[str, Any] | None:
    """评估单只股票在 T-1 收盘后是否入选次日观察池（V2.2 弹性评分口径）。"""
    if not feat or _safe_float(feat.get("close")) is None:
        return None

    vetoes = check_hard_vetoes(feat, code, name, cfg, news_titles=news_titles)
    if vetoes:
        return None

    enabled = cfg.get("strategies") or {}
    p = cfg.get("params") or {}
    u = cfg.get("universe") or {}
    min_score = float(u.get("min_quant_score", 70.0))

    close = float(feat["close"])
    chg = _safe_float(feat.get("chg")) or 0.0
    lu5 = int(feat.get("lu_5d") or 0)
    lu10 = int(feat.get("lu_10d") or 0)
    lu20 = int(feat.get("lu_20d") or 0)
    ld5 = int(feat.get("ld_5d") or 0)
    is_lu = bool(feat.get("is_lu"))
    vr = _safe_float(feat.get("vol_ratio"))
    ret5 = _safe_float(feat.get("ret_5d"))
    dev10 = _safe_float(feat.get("dev_10d"))
    dev10_prev = _safe_float(feat.get("dev_10d_prev"))
    dev30 = _safe_float(feat.get("dev_30d"))
    base_roll_next = _safe_float(feat.get("base_roll_next_10d_chg"))
    ma5 = _safe_float(feat.get("ma5"))
    ma10 = _safe_float(feat.get("ma10"))
    ma20 = _safe_float(feat.get("ma20"))
    ma_bull = bool(feat.get("ma_bull"))
    dist_ma5 = _safe_float(feat.get("dist_ma5"))
    dist_ma10 = _safe_float(feat.get("dist_ma10"))
    dist_ma20 = _safe_float(feat.get("dist_ma20"))
    macd_shrink = bool(feat.get("macd_above_zero_shrinking"))
    high_10d = _safe_float(feat.get("high_10d")) or close
    high_20d = _safe_float(feat.get("high_20d")) or high_10d
    days_since_lu = int(feat.get("days_since_lu") or 999)
    ov = _safe_float(feat.get("overhead_supply_pct")) or 0.0

    in_fading = bool(fading_sectors and sector and sector in fading_sectors)
    defensive_sectors = set(p.get("d_defensive_sectors") or [])
    is_defensive = any(ds in (sector or "") for ds in defensive_sectors)

    elastic_delta, mv_delta, elastic_notes = compute_elastic_adjustments(feat, cfg, circ_mv_yi=circ_mv_yi)
    matches: list[tuple[str, float, dict]] = []

    # 策略 B：基准指数偏离压异动反核（仅 PASS / ICE_PANIC）
    if enabled.get("B_anti_nuke", True) and regime_state in ("PASS", "ICE_PANIC"):
        prev_drop_ok = chg <= float(p.get("b_prev_drop_max", -0.080))
        vol_ok = vr is not None and vr <= float(p.get("b_max_vol_ratio", 1.15))
        near_dev = (
            (dev10_prev is not None and dev10_prev >= float(p.get("b_min_dev10_prev", 0.70)))
            or (dev30 is not None and dev30 >= 1.50)
            or (lu10 >= int(p.get("b_min_lu_10d_alt", 3)) and (dev10_prev or 0.0) >= 0.35)
        )
        ma_ok = dist_ma5 is not None and -0.10 <= dist_ma5 <= 0.08 and (dist_ma10 is None or dist_ma10 >= -0.09)
        if prev_drop_ok and vol_ok and near_dev and ma_ok and ld5 <= 1:
            score = 68.0 + elastic_delta
            if vr <= 0.55:
                score += 14.0
            elif vr <= 0.90:
                score += 7.0
            if dev10_prev is not None and dev10_prev >= 0.85:
                score += 10.0
            if regime_state == "ICE_PANIC":
                score += 8.0
            if base_roll_next is not None and base_roll_next >= 0.05:
                score += 4.0
            plan = {
                "entry_low_pct": -0.100,
                "entry_high_pct": -0.065,
                "target_zone": f"{close * 0.90:.2f} ~ {close * 0.935:.2f}（地板/深水共振撬板）",
                "key_resistance": round(max(high_10d, close * 1.10), 2),
                "t1_key_level": round(close, 2),
                "tp_pct": float(p.get("b_tp_pct", 0.090)),
                "sl_pct": float(p.get("b_sl_pct", -0.065)),
                "max_hold_days": 1,
                "max_pos_pct": min(0.30, float(cfg.get("max_single_pos_pct", 0.35))),
                "rationale": (
                    f"前前日对指数10日偏离{(dev10_prev or 0)*100:+.1f}%→昨日非一字缩量跌停({chg*100:.1f}%, 量比{vr:.2f}x)压至{(dev10 or 0)*100:+.1f}%，"
                    f"次日滑出基数日{(base_roll_next or 0)*100:+.1f}%，待早盘封单真实吃单递减+板块锚点共振撬板"
                ),
            }
            matches.append(("B_anti_nuke", score, plan))

    # 策略 A：主板核心冰点错杀 / 断板深水低吸（仅 PASS / ICE_PANIC）
    if enabled.get("A_deep_dip", True) and regime_state in ("PASS", "ICE_PANIC") and not in_fading:
        core_pullback = (
            (not is_lu)
            and lu10 >= 2
            and ld5 == 0
            and -0.065 <= chg <= 0.045
            and (dist_ma10 is not None and dist_ma10 >= -0.03)
            and (vr is None or vr <= 1.25)
            and (ret5 is not None and ret5 >= 0.03)
        )
        ice_panic_lu = (
            regime_state == "ICE_PANIC"
            and is_lu
            and lu10 >= 2
            and int(feat.get("lu_streak") or 0) <= 4
        )
        if core_pullback or ice_panic_lu:
            score = 64.0 + elastic_delta
            if regime_state == "ICE_PANIC":
                score += 14.0
            if core_pullback:
                score += 8.0
            if lu10 >= 3:
                score += 6.0
            if vr is not None and vr <= 0.90 and not is_lu:
                score += 5.0
            if ma_bull:
                score += 4.0
            dip_lo = float(p.get("a_dip_min_pct", -0.085))
            dip_hi = float(p.get("a_dip_max_pct", -0.040))
            sub_tag = "强核缩量整理·深水反包" if core_pullback else "高标断板·冰点错杀低吸"
            plan = {
                "entry_low_pct": dip_lo,
                "entry_high_pct": dip_hi,
                "target_zone": f"{close * (1 + dip_lo):.2f} ~ {close * (1 + dip_hi):.2f}（{dip_lo*100:.1f}%~{dip_hi*100:.1f}%深水）",
                "key_resistance": round(max(high_10d, close * 1.08), 2),
                "t1_key_level": round(close, 2),
                "tp_pct": float(p.get("a_tp_pct", 0.075)),
                "sl_pct": float(p.get("a_sl_pct", -0.055)),
                "max_hold_days": 1,
                "max_pos_pct": float(cfg.get("max_single_pos_pct", 0.35)),
                "rationale": (
                    f"{sub_tag}（周期:{regime_state}）；近10日{lu10}涨停，次日09:30-11:05深水{dip_lo*100:.1f}%~{dip_hi*100:.1f}%放量承接且主动买占比>54%介入"
                ),
            }
            matches.append(("A_deep_dip", score, plan))

    # 策略 C：多头均线 + MACD 水上缩绿柱 5 日波段（仅 PASS）
    if enabled.get("C_ma_swing", True) and regime_state == "PASS":
        ma20_tol = float(p.get("c_ma20_tol", 0.050))
        near_ma = (
            dist_ma20 is not None
            and -0.015 <= dist_ma20 <= ma20_tol
            and (dist_ma10 is not None and -0.035 <= dist_ma10 <= 0.035)
        )
        if ma_bull and lu20 >= int(p.get("c_min_lu_20d", 1)) and ld5 == 0 and macd_shrink and near_ma and (vr is not None and vr <= 0.90) and -0.045 <= chg <= 0.025:
            score = 66.0 + elastic_delta
            if abs(dist_ma20 or 0.0) <= 0.025:
                score += 6.0
            if vr <= 0.75:
                score += 5.0
            dip_lo = float(p.get("c_dip_min_pct", -0.060))
            dip_hi = float(p.get("c_dip_max_pct", -0.025))
            support_px = round(min(ma10 or close, ma20 or close), 2)
            plan = {
                "entry_low_pct": dip_lo,
                "entry_high_pct": dip_hi,
                "target_zone": f"{max(support_px * 0.985, close * (1 + dip_lo)):.2f} ~ {close * (1 + dip_hi):.2f}（MA10/20缩量回踩）",
                "key_resistance": round(high_20d, 2),
                "t1_key_level": round(ma20 or close * 0.96, 2),
                "tp_pct": float(p.get("c_tp_pct", 0.100)),
                "sl_pct": float(p.get("c_sl_pct", -0.070)),
                "max_hold_days": int(p.get("c_max_hold_days", 5)),
                "max_pos_pct": float(cfg.get("max_single_pos_pct", 0.35)),
                "rationale": (
                    f"多头排列(MA5>10>20>60)+MACD零轴上缩绿柱+缩量({vr:.2f}x)回踩MA20({(dist_ma20 or 0)*100:+.1f}%)，"
                    f"执行5日波段纪律(+10%止盈/-7%硬止损)"
                ),
            }
            matches.append(("C_ma_swing", score, plan))

    # 策略 D：出监管冷却二波启动（PASS/ICE_PANIC） / 退潮防御跷跷板（REDUCE/FREEZE/ICE_PANIC）
    if enabled.get("D_cycle_rot", True):
        d1_cool = (
            regime_state in ("PASS", "ICE_PANIC")
            and lu20 >= int(p.get("d_min_lu_20d", 3))
            and int(p.get("d_cool_days_min", 2)) <= days_since_lu <= int(p.get("d_cool_days_max", 6))
            and ld5 == 0
            and (dist_ma20 is not None and dist_ma20 >= 0.0)
            and (dist_ma5 is not None and -0.035 <= dist_ma5 <= 0.035)
            and -0.035 <= chg <= 0.045
            and (dev10 is None or dev10 < 0.70)
        )
        d2_defensive = (
            regime_state in ("REDUCE", "FREEZE", "ICE_PANIC")
            and is_defensive
            and (dist_ma5 is not None and dist_ma5 >= -0.01)
            and (dist_ma20 is not None and dist_ma20 >= 0.0)
            and 0.005 <= chg <= 0.060
            and (vr is not None and 0.9 <= vr <= 2.1)
        )
        if d1_cool or d2_defensive:
            score = (62.0 if d1_cool else 64.0) + elastic_delta
            if d1_cool and regime_state == "ICE_PANIC":
                score += 10.0
            if d1_cool and lu20 >= 5:
                score += 8.0
            if d2_defensive and regime_state == "FREEZE":
                score += 10.0
            dip_lo = -0.045 if d1_cool else -0.030
            dip_hi = -0.010 if d1_cool else 0.005
            sub_tag = "出监管冷却二波" if d1_cool else "退潮防御跷跷板"
            plan = {
                "entry_low_pct": dip_lo,
                "entry_high_pct": dip_hi,
                "target_zone": f"{close * (1 + dip_lo):.2f} ~ {close * (1 + dip_hi):.2f}（{sub_tag}）",
                "key_resistance": round(max(high_10d, close * 1.08), 2),
                "t1_key_level": round(ma5 or close * 0.98, 2),
                "tp_pct": float(p.get("defensive_climax_chg", 0.075) if d2_defensive else p.get("d_tp_pct", 0.080)),
                "sl_pct": float(p.get("d_sl_pct", -0.055)),
                "max_hold_days": 1 if d2_defensive else int(p.get("d_max_hold_days", 2)),
                "max_pos_pct": 0.25 if d2_defensive else float(cfg.get("max_single_pos_pct", 0.35)),
                "is_defensive": bool(d2_defensive),
                "rationale": (
                    f"{sub_tag}（周期:{regime_state}）；"
                    + (
                        f"近20日{lu20}板冷却{days_since_lu}天释放异动且稳守MA20，深水回踩吸纳博二波"
                        if d1_cool
                        else f"主线承压下防御({sector})抗跌走强，潜伏并于全场一致避险冲高(+7.5%)反手兑现"
                    )
                ),
            }
            matches.append(("D_cycle_rot", score, plan))

    if not matches:
        return None
    matches.sort(key=lambda x: x[1], reverse=True)
    primary_strategy, best_score, plan = matches[0]
    if best_score < min_score:
        return None

    return {
        "code": settings.clean_code(code),
        "name": name,
        "sector": sector or "未知板块",
        "strategy": primary_strategy,
        "strategy_label": STRATEGY_LABELS.get(primary_strategy, primary_strategy),
        "matched_strategies": [m[0] for m in matches],
        "quant_score": round(min(99.0, max(0.0, best_score)), 1),
        "quant_score_no_mv": round(min(99.0, max(0.0, best_score - mv_delta)), 1),
        "score_notes": elastic_notes,
        "circ_mv_yi": round(circ_mv_yi, 1) if circ_mv_yi else None,
        "prev_close": round(close, 2),
        "prev_chg": round(chg * 100.0, 2),
        "lu_5d": lu5,
        "lu_10d": lu10,
        "lu_20d": lu20,
        "vol_ratio": round(vr, 2) if vr is not None else None,
        "ret_10d": round(dev10 * 100.0, 1) if dev10 is not None else None,
        "dev_10d": round(dev10 * 100.0, 1) if dev10 is not None else None,
        "dev_10d_prev": round(dev10_prev * 100.0, 1) if dev10_prev is not None else None,
        "base_roll_next_10d_chg": round(base_roll_next * 100.0, 2) if base_roll_next is not None else None,
        "overhead_pct": round(ov * 100.0, 1),
        "is_double_top": bool(feat.get("is_double_top")),
        "ma5": round(ma5, 2) if ma5 else None,
        "ma10": round(ma10, 2) if ma10 else None,
        "ma20": round(ma20, 2) if ma20 else None,
        "ma_bull": ma_bull,
        "macd_shrink": macd_shrink,
        "entry_low_pct": plan["entry_low_pct"],
        "entry_high_pct": plan["entry_high_pct"],
        "target_zone": plan["target_zone"],
        "key_resistance": plan["key_resistance"],
        "t1_key_level": plan["t1_key_level"],
        "tp_pct": plan["tp_pct"],
        "sl_pct": plan["sl_pct"],
        "max_hold_days": plan["max_hold_days"],
        "max_pos_pct": plan["max_pos_pct"],
        "is_defensive": bool(plan.get("is_defensive", False)),
        "quant_rationale": plan["rationale"],
        "anchors": [],
    }

################################################################################
# FILE 08/16: quant_orchestrator/swing/backtest.py (539 lines)
################################################################################

"""V2.2 全 A 主板（3,100+ 股）严格零前视泄露 + 逐日盯市(MTM) 多策略回测引擎。

V2.2 审计核心修补（消除全部回测水分）：
  1. P0-2 彻底清除 _simulate_exit 前视泄露：
     - 开盘止盈/止损仅用 09:25 已知信息（开盘价 o 与是否一字板），绝不偷看 15:00 收盘价 c；
     - 盘中预挂止盈（h >= tp_px）排在收盘封板检查之前（除非全天一字涨停），绝不用收盘封板跳过已成交限价单；
     - 同日触止盈与止损严格按最坏情况先触止损结算；
  2. P0-2 修复 B_anti_nuke 入场日内顺序模糊：
     - 要求低开 o <= prev_close * 0.955 且盘中触及 limit_px(-7.5%)，不偷看全天 h/c 顺序，避免“高开冲高→尾盘砸跌停”伪撬板；
  3. P0-2 组合模拟升级为真实逐日盯市（Daily MTM）+ 禁止日内资金穿越：
     - 显式维护 cash 与持仓市值，每日先用昨日已回笼现金开早盘新仓，再结算当日到期退出，最后按全部持仓当日真实收盘价逐日盯市计算 equity / max_drawdown / sharpe；尾期强平追加至 equity_curve 末点；
  4. P1 基准本地持久化缓存（data/swing_bench_sz399107.csv），报告显式记录实际使用的基准代码与实盘/回测差异项。
"""
# [merged-to-top] from __future__ import annotations

import json
import math
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from ..watch import costs
from . import indicators, market_data, settings, strategies


def _is_limit_px(px: float, prev_c: float, direction: int) -> bool:
    if prev_c <= 0 or px <= 0:
        return False
    chg = px / prev_c - 1.0
    if direction > 0:
        exact = math.floor(prev_c * 110.0 + 0.5) / 100.0
        return (px >= exact - 0.005 or chg >= 0.0985) if prev_c < 10.0 else (chg >= 0.0975)
    exact = math.floor(prev_c * 90.0 + 0.5) / 100.0
    return (px <= exact + 0.005 or chg <= -0.0985) if prev_c < 10.0 else (chg <= -0.0975)


def _load_benchmarks(data_dir: Path, start_load: str, end_date: str) -> tuple[dict[str, dict[str, dict[str, float]]], dict[str, str]]:
    out: dict[str, dict[str, dict[str, float]]] = {}
    used: dict[str, str] = {}
    for bsym in ("sh000001", "sh000905"):
        fp = data_dir / f"{bsym}.csv"
        if fp.exists():
            bdf = pd.read_csv(fp, usecols=["date", "open", "high", "low", "close", "volume"])
            bdf = bdf[(bdf["date"] >= start_load) & (bdf["date"] <= end_date)].reset_index(drop=True)
            out[bsym] = indicators.prepare_benchmark_map(bdf)
    used["sh"] = "sh000001" if out.get("sh000001") else "none"

    # P1：使用本地持久化合并缓存拉取 sz399107（深证A指），仅覆盖不足时显式标注回退 sh000905
    sz_df = market_data.load_or_fetch_benchmark_kline("sz399107", bars=520)
    if sz_df is not None and not sz_df.empty:
        sub = sz_df[(sz_df["date"] >= start_load) & (sz_df["date"] <= end_date)].reset_index(drop=True)
        if len(sub) >= 200:
            out["sz399107"] = indicators.prepare_benchmark_map(sub)
            used["sz"] = f"sz399107({sub['date'].iloc[0]}~{sub['date'].iloc[-1]})"
        else:
            out["sz399107"] = out.get("sh000905") or out.get("sh000001") or {}
            used["sz"] = "sh000905_fallback(sz399107覆盖不足)"
    else:
        out["sz399107"] = out.get("sh000905") or out.get("sh000001") or {}
        used["sz"] = "sh000905_fallback(离线)"
    return out, used


def _load_mainboard_universe(
    data_dir: Path,
    cfg: dict,
    start_load: str = "2025-03-01",
    end_date: str = "2026-10-30",
    max_stocks: int | None = None,
) -> tuple[dict[str, pd.DataFrame], dict[str, dict[str, Any]], dict[str, str]]:
    bench_maps, bench_used = _load_benchmarks(data_dir, start_load, end_date)
    files = sorted(f for f in data_dir.glob("*.csv") if settings.is_main_board(f.stem))
    if max_stocks:
        files = files[:max_stocks]

    stock_dfs: dict[str, pd.DataFrame] = {}
    day_stats: dict[str, dict[str, Any]] = defaultdict(lambda: {
        "total": 0, "up": 0, "down": 0, "lu": 0, "ld": 0,
        "amt_yi": 0.0, "prev_lu_chgs": [], "severe_sectors": defaultdict(int),
    })
    sector_map = settings.load_sector_map()
    fading_min = int((cfg.get("params") or {}).get("fading_min_stocks", 2))

    for fp in files:
        code = settings.clean_code(fp.stem)
        try:
            df = pd.read_csv(fp, usecols=["date", "open", "high", "low", "close", "volume"])
        except Exception:
            continue
        df = df[(df["date"] >= start_load) & (df["date"] <= end_date)].reset_index(drop=True)
        if len(df) < 70:
            continue
        bm = bench_maps.get("sh000001" if code.startswith("6") else "sz399107")
        ind = indicators.compute_daily_indicators(df, bench_map=bm)
        stock_dfs[code] = ind
        sec = sector_map.get(code, "")

        dates = ind["date"].to_numpy()
        chgs = ind["chg"].to_numpy()
        lus = ind["is_lu"].to_numpy()
        lds = ind["is_ld"].to_numpy()
        amts = ind["amount_yuan"].to_numpy() / 1e8
        d10s = ind["dev_10d"].to_numpy()
        for idx in range(1, len(dates)):
            dt = str(dates[idx])
            c = chgs[idx]
            if np.isnan(c):
                continue
            st = day_stats[dt]
            st["total"] += 1
            if c > 0:
                st["up"] += 1
            elif c < 0:
                st["down"] += 1
            if lus[idx]:
                st["lu"] += 1
            if lds[idx]:
                st["ld"] += 1
            if not np.isnan(amts[idx]):
                st["amt_yi"] += float(amts[idx])
            if lus[idx - 1]:
                st["prev_lu_chgs"].append(float(c))
            if sec and not np.isnan(d10s[idx]) and d10s[idx] >= 0.85:
                st["severe_sectors"][sec] += 1

    market_daily: dict[str, dict[str, Any]] = {}
    consec_bear = 0
    consec_panic = 0
    sz_bm = bench_maps.get("sz399107") or bench_maps.get("sh000905") or {}
    sh_bm = bench_maps.get("sh000001") or {}

    for dt in sorted(day_stats.keys()):
        st = day_stats[dt]
        tot = max(1, st["total"])
        down_ratio = st["down"] / tot
        lu = int(st["lu"])
        ld = int(st["ld"])
        est_all_amt = st["amt_yi"] / 0.65
        plu = st["prev_lu_chgs"]
        plu_avg = float(np.mean(plu)) * 100.0 if plu else 0.0

        sz_row = sz_bm.get(dt) or {}
        sh_row = sh_bm.get(dt) or {}
        sz_above = (sz_row.get("close", 0) >= sz_row.get("ma20", 0)) if sz_row.get("ma20") else True
        sz_slope = float(sz_row.get("ma20_slope") or 0.0)
        sh_above = (sh_row.get("close", 0) >= sh_row.get("ma20", 0)) if sh_row.get("ma20") else True

        is_bear_day = (not sz_above) and (sz_slope < 0) and (plu_avg < -0.5 or ld >= 20 or down_ratio >= 0.72)
        consec_bear = (consec_bear + 1) if is_bear_day else 0
        is_panic_day = (down_ratio >= 0.72 and ld >= 15) or (plu_avg <= -1.0 and ld >= 12)
        consec_panic = (consec_panic + 1) if is_panic_day else 0

        if consec_bear >= 2 or (ld >= 30 and lu <= ld) or (consec_panic >= 3) or (down_ratio >= 0.78 and lu <= max(ld, 12)):
            regime = "FREEZE"
        elif is_panic_day:
            regime = "ICE_PANIC"
        elif (not sz_above) or down_ratio >= 0.65 or (ld >= 20 and lu < ld * 1.5):
            regime = "REDUCE"
        else:
            regime = "PASS"

        fading = {s for s, cnt in st["severe_sectors"].items() if cnt >= fading_min}
        market_daily[dt] = {
            "date": dt, "total": int(tot), "up": int(st["up"]), "down": int(st["down"]),
            "down_ratio": round(down_ratio, 4), "lu": lu, "ld": ld, "plu_avg": round(plu_avg, 2),
            "sz_above_ma20": bool(sz_above), "sh_above_ma20": bool(sh_above),
            "est_all_amt_yi": round(est_all_amt, 1), "regime": regime, "fading_sectors": fading,
        }
    return stock_dfs, market_daily, bench_used


def _simulate_entry_price(cand: dict, bar: dict, prev_close: float, cfg: dict) -> float | None:
    """严格零前视入场模拟：绝不使用当日 high/close 判断是否买到（一字涨跌停跳过）。"""
    o, h, lo = float(bar["open"]), float(bar["high"]), float(bar["low"])
    vol = float(bar.get("volume", 1.0))
    if prev_close <= 0 or o <= 0 or h <= 0 or lo <= 0 or vol <= 0:
        return None
    if (_is_limit_px(o, prev_close, +1) and h == lo) or (_is_limit_px(o, prev_close, -1) and h == lo):
        return None
    strat = cand["strategy"]
    if strat == "A_deep_dip":
        if o / prev_close - 1.0 > float((cfg.get("params") or {}).get("a_max_open_gap", 0.025)):
            return None
        limit_px = round(prev_close * 0.950, 2)
        if lo <= limit_px:
            fill = min(o, limit_px)
            return None if _is_limit_px(fill, prev_close, -1) else fill
        return None
    if strat == "B_anti_nuke":
        # P0-2 修复：不偷看全天 h/lo 顺序！仅当早盘低开 <= -4.5% 且挂单触及 -7.5% 限价成交（防早盘拉高+5%午后砸跌停假撬板）
        if o / prev_close - 1.0 > -0.045:
            return None
        limit_px = round(prev_close * 0.925, 2)
        if lo <= limit_px:
            return min(o, limit_px)
        return None
    if strat == "C_ma_swing":
        if o / prev_close - 1.0 > 0.015:
            return None
        limit_px = round(prev_close * 0.975, 2)
        return min(o, limit_px) if lo <= limit_px else None
    if strat == "D_cycle_rot":
        if o / prev_close - 1.0 > 0.020:
            return None
        limit_px = round(prev_close * (0.985 if cand.get("is_defensive") else 0.975), 2)
        return min(o, limit_px) if lo <= limit_px else None
    return None


def _simulate_exit(rows: list[dict], entry_idx: int, entry_px: float, cand: dict) -> dict[str, Any] | None:
    """P0-2 修复：严格零前视泄露出场模拟（09:25/盘中绝不偷看 15:00 收盘价 c！）。"""
    tp_pct = float(cand.get("tp_pct", 0.075))
    sl_pct = float(cand.get("sl_pct", -0.055))
    max_days = int(cand.get("max_hold_days", 1))
    tp_px = round(entry_px * (1.0 + tp_pct), 2)
    sl_px = round(entry_px * (1.0 + sl_pct), 2)
    n = len(rows)
    if entry_idx + 1 >= n:
        return None
    hold_limit = min(n - 1, entry_idx + max_days)
    for j in range(entry_idx + 1, min(n, entry_idx + 9)):
        bar = rows[j]
        prev_c = float(rows[j - 1]["close"])
        o, h, lo, c = float(bar["open"]), float(bar["high"]), float(bar["low"]), float(bar["close"])
        vol = float(bar.get("volume", 1.0))
        if vol <= 0:
            continue
        is_one_word_ld = _is_limit_px(o, prev_c, -1) and h == lo
        if is_one_word_ld:
            continue  # 一字跌停卖不出，强制顺延
        is_one_word_lu = _is_limit_px(o, prev_c, +1) and h == lo

        # 1. 09:25 开盘时刻（仅使用开盘价 o，严禁偷看收盘 c！）
        if o <= sl_px:
            return {"exit_date": bar["date"], "exit_px": o, "reason": "开盘硬止损", "hold_days": j - entry_idx}
        if o >= tp_px and not is_one_word_lu:
            return {"exit_date": bar["date"], "exit_px": o, "reason": "高开止盈", "hold_days": j - entry_idx}

        # 2. 盘中撮合（最坏情况假设：同日同触止损与止盈时，按先触止损结算）
        if lo <= sl_px:
            return {"exit_date": bar["date"], "exit_px": sl_px, "reason": "盘中硬止损", "hold_days": j - entry_idx}
        if h >= tp_px and not is_one_word_lu:
            return {"exit_date": bar["date"], "exit_px": tp_px, "reason": "预挂止盈", "hold_days": j - entry_idx}

        # 3. 15:00 收盘时刻（此时收盘价 c 才真正已知）
        if _is_limit_px(c, prev_c, +1) and j < min(n - 1, entry_idx + 5):
            continue  # 尾盘封死涨停格局至次日
        if j >= hold_limit:
            return {"exit_date": bar["date"], "exit_px": c, "reason": f"T+{j - entry_idx}收盘兑现", "hold_days": j - entry_idx}

    last = rows[min(n - 1, entry_idx + 8)]
    return {"exit_date": last["date"], "exit_px": float(last["close"]), "reason": "尾期强平", "hold_days": min(n - 1, entry_idx + 8) - entry_idx}


def _summarize_trades(trades: list[dict], use_stress_cost: bool = False) -> dict[str, Any]:
    if not trades:
        return {
            "count": 0, "win_rate": 0.0, "avg_net_pct": 0.0, "median_net_pct": 0.0,
            "sum_net_pct": 0.0, "profit_factor": 0.0, "avg_win_pct": 0.0, "avg_loss_pct": 0.0,
            "avg_hold_days": 0.0,
        }
    key = "net_stress_pct" if use_stress_cost else "net_limit_pct"
    vals = [float(t[key]) for t in trades]
    wins = [v for v in vals if v > 0]
    losses = [v for v in vals if v <= 0]
    pos_sum, neg_sum = sum(wins), abs(sum(losses))
    pf = round(pos_sum / neg_sum, 2) if neg_sum > 1e-9 else (99.0 if pos_sum > 0 else 0.0)
    return {
        "count": len(vals),
        "win_rate": round(len(wins) / len(vals) * 100.0, 2),
        "avg_net_pct": round(sum(vals) / len(vals) * 100.0, 3),
        "median_net_pct": round(float(np.median(vals)) * 100.0, 3),
        "sum_net_pct": round(sum(vals) * 100.0, 2),
        "profit_factor": pf,
        "avg_win_pct": round((sum(wins) / len(wins) * 100.0) if wins else 0.0, 2),
        "avg_loss_pct": round((sum(losses) / len(losses) * 100.0) if losses else 0.0, 2),
        "avg_hold_days": round(sum(t["hold_days"] for t in trades) / len(trades), 2),
    }


def _simulate_portfolio(
    trades: list[dict],
    all_dates: list[str],
    close_lookup: dict[tuple[str, str], float],
    cfg: dict,
    use_stress_cost: bool = False,
) -> dict[str, Any]:
    """P0-2 修复：真实每日收盘逐日盯市(Daily MTM) + 禁止当日收盘回笼资金用于当日早盘开仓！"""
    cap = float(cfg.get("account_capital", 200_000.0))
    max_pos = int(cfg.get("max_positions", 3))
    max_sec = int(cfg.get("max_same_sector_pos", 2))
    pos_pct = min(float(cfg.get("max_single_pos_pct", 0.35)), 1.0 / max(1, max_pos))
    ret_key = "net_stress_pct" if use_stress_cost else "net_limit_pct"

    by_entry: dict[str, list[dict]] = defaultdict(list)
    for t in trades:
        by_entry[t["entry_date"]].append(t)

    cash = cap
    peak = cap
    max_dd = 0.0
    active: list[dict] = []
    taken: list[dict] = []
    curve: list[dict] = []

    for dt in all_dates:
        # 1. 先按昨日可用现金与已有持仓数执行当日新开仓（彻底杜绝 15:00 收盘卖出资金倒流回 09:35 买入！）
        cands = sorted(by_entry.get(dt, []), key=lambda x: x["quant_score"], reverse=True)
        # 用上一日总权益（当前现金+持仓成本近似）测算单票目标配额，且绝不超过现有 cash
        approx_eq = cash + sum(a["last_mtm"] for a in active)
        for cand in cands:
            if len(active) >= max_pos:
                break
            if any(a["code"] == cand["code"] for a in active):
                continue
            sec = cand.get("sector") or ""
            if sec and sec != "未知板块":
                if sum(1 for a in active if a.get("sector") == sec) >= max_sec:
                    continue
            alloc = min(approx_eq * pos_pct, cash)
            if alloc < 10_000.0:
                continue
            cash -= alloc
            active.append({**cand, "alloc": alloc, "last_mtm": alloc})

        # 2. 结算当日退出仓位（exit_date == dt，已扣真实费用与压力滑点）
        still_active = []
        for pos in active:
            if pos["exit_date"] <= dt:
                proceeds = pos["alloc"] * (1.0 + float(pos[ret_key]))
                cash += proceeds
                taken.append({**pos, "pnl_yuan": round(proceeds - pos["alloc"], 2)})
            else:
                still_active.append(pos)
        active = still_active

        # 3. 每日收盘逐日盯市（MTM）：按每只活跃持仓在 dt 的真实收盘价重估净值与回撤
        mtm_sum = 0.0
        for pos in active:
            c_dt = close_lookup.get((pos["code"], dt))
            if c_dt and c_dt > 0 and float(pos["entry_px"]) > 0:
                pos["last_mtm"] = pos["alloc"] * (c_dt / float(pos["entry_px"]))
            mtm_sum += pos["last_mtm"]

        equity = cash + mtm_sum
        peak = max(peak, equity)
        dd = (equity / peak - 1.0) if peak > 0 else 0.0
        max_dd = min(max_dd, dd)
        curve.append({"date": dt, "equity": round(equity, 2), "dd_pct": round(dd * 100.0, 2)})

    # 尾期未平仓位按末日退出价/盯市价强平并写入曲线末点
    if active:
        for pos in active:
            proceeds = pos["alloc"] * (1.0 + float(pos[ret_key]))
            cash += proceeds
            taken.append({**pos, "pnl_yuan": round(proceeds - pos["alloc"], 2)})
        active = []
        equity = cash
        peak = max(peak, equity)
        dd = (equity / peak - 1.0) if peak > 0 else 0.0
        max_dd = min(max_dd, dd)
        if curve:
            curve[-1] = {"date": curve[-1]["date"], "equity": round(equity, 2), "dd_pct": round(dd * 100.0, 2)}
    else:
        equity = cash

    n_days = max(1, len(all_dates))
    tot_ret = equity / cap - 1.0
    ann_ret = ((1.0 + tot_ret) ** (242.0 / n_days) - 1.0) if (1.0 + tot_ret) > 0 else -1.0
    daily_rets = [curve[i]["equity"] / curve[i - 1]["equity"] - 1.0 for i in range(1, len(curve)) if curve[i - 1]["equity"] > 0]
    sharpe = (float(np.mean(daily_rets)) / float(np.std(daily_rets)) * math.sqrt(242.0)) if (len(daily_rets) > 10 and float(np.std(daily_rets)) > 1e-9) else 0.0

    return {
        "initial_capital": cap,
        "final_equity": round(equity, 2),
        "total_return_pct": round(tot_ret * 100.0, 2),
        "annualized_return_pct": round(ann_ret * 100.0, 2),
        "max_drawdown_pct": round(max_dd * 100.0, 2),
        "sharpe": round(sharpe, 2),
        "executed_trades": len(taken),
        "trade_stats": _summarize_trades(taken, use_stress_cost=use_stress_cost),
        "equity_curve": curve[::max(1, len(curve) // 60)] + ([curve[-1]] if curve else []),
    }


def run_full_backtest(
    cfg: dict | None = None,
    is_start: str = "2025-07-01",
    is_end: str = "2026-06-30",
    oos_start: str = "2026-07-01",
    oos_end: str = "2026-10-30",
    max_stocks: int | None = None,
    save_cache: bool = True,
) -> dict[str, Any]:
    c = cfg or settings.load()
    t0 = datetime.now()
    stock_dfs, market_daily, bench_used = _load_mainboard_universe(
        settings.QLIB_V4_DIR, c, start_load="2025-03-01", end_date=oos_end, max_stocks=max_stocks
    )
    sector_map = settings.load_sector_map()
    all_dates = sorted(d for d in market_daily if is_start <= d <= oos_end)
    is_dates = [d for d in all_dates if is_start <= d <= is_end]
    oos_dates = [d for d in all_dates if oos_start <= d <= oos_end]

    fee_limit = costs.round_trip_pct(c, slippage=0.0)
    fee_stress = costs.stress_round_trip_pct(c)

    # 预建 (code, date) -> close 快速查找表用于每日 MTM
    close_lookup: dict[tuple[str, str], float] = {}
    all_trades: list[dict] = []
    trades_no_regime: list[dict] = []

    for code, df in stock_dfs.items():
        rows = df.to_dict("records")
        for r in rows:
            dt_r = str(r["date"])
            if is_start <= dt_r <= oos_end:
                close_lookup[(code, dt_r)] = float(r["close"])
        sec = sector_map.get(code, "未知板块")
        n = len(rows)
        for i in range(60, n - 1):
            t_bar = rows[i]
            dt_t = str(t_bar["date"])
            if dt_t < is_start or dt_t > oos_end:
                continue
            prev_bar = rows[i - 1]
            mkt_prev = market_daily.get(str(prev_bar["date"]))
            if not mkt_prev:
                continue

            cand = strategies.evaluate_premarket_candidate(
                prev_bar, code=code, name=code, sector=sec, cfg=c,
                circ_mv_yi=None, news_titles=None,
                regime_state=mkt_prev["regime"],
                fading_sectors=mkt_prev.get("fading_sectors"),
            )
            if cand:
                ep = _simulate_entry_price(cand, t_bar, float(prev_bar["close"]), c)
                if ep is not None:
                    ex = _simulate_exit(rows, i, ep, cand)
                    if ex:
                        gross = ex["exit_px"] / ep - 1.0
                        all_trades.append({
                            "code": code, "sector": sec, "strategy": cand["strategy"],
                            "quant_score": cand["quant_score"], "entry_date": dt_t,
                            "exit_date": ex["exit_date"], "entry_px": round(ep, 2),
                            "exit_px": round(ex["exit_px"], 2), "hold_days": ex["hold_days"],
                            "exit_reason": ex["reason"], "gross_pct": round(gross, 5),
                            "net_limit_pct": round(gross - fee_limit, 5),
                            "net_stress_pct": round(gross - fee_stress, 5),
                            "prev_regime": mkt_prev["regime"],
                            "split": "IS" if dt_t <= is_end else "OOS",
                        })

            if dt_t >= oos_start:
                cand_nr = strategies.evaluate_premarket_candidate(
                    prev_bar, code=code, name=code, sector=sec, cfg=c,
                    circ_mv_yi=None, news_titles=None, regime_state="PASS", fading_sectors=None,
                )
                if cand_nr:
                    ep2 = _simulate_entry_price(cand_nr, t_bar, float(prev_bar["close"]), c)
                    if ep2 is not None:
                        ex2 = _simulate_exit(rows, i, ep2, cand_nr)
                        if ex2:
                            g2 = ex2["exit_px"] / ep2 - 1.0
                            trades_no_regime.append({
                                "code": code, "sector": sec, "strategy": cand_nr["strategy"],
                                "quant_score": cand_nr["quant_score"], "entry_date": dt_t,
                                "exit_date": ex2["exit_date"], "entry_px": round(ep2, 2),
                                "exit_px": round(ex2["exit_px"], 2), "hold_days": ex2["hold_days"],
                                "exit_reason": ex2["reason"], "gross_pct": round(g2, 5),
                                "net_limit_pct": round(g2 - fee_limit, 5),
                                "net_stress_pct": round(g2 - fee_stress, 5),
                                "prev_regime": "PASS", "split": "OOS",
                            })

    def _split_report(trade_list: list[dict], dates_sub: list[str], split_name: str) -> dict[str, Any]:
        sub = [t for t in trade_list if t["split"] == split_name]
        by_strat = {}
        for sk in ("A_deep_dip", "B_anti_nuke", "C_ma_swing", "D_cycle_rot"):
            st_trades = [t for t in sub if t["strategy"] == sk]
            by_strat[sk] = {
                "label": strategies.STRATEGY_LABELS[sk],
                "limit": _summarize_trades(st_trades, use_stress_cost=False),
                "stress": _summarize_trades(st_trades, use_stress_cost=True),
            }
        by_regime = {}
        for rg in ("PASS", "REDUCE", "ICE_PANIC", "FREEZE"):
            rg_trades = [t for t in sub if t["prev_regime"] == rg]
            by_regime[rg] = _summarize_trades(rg_trades, use_stress_cost=False)
        return {
            "date_range": f"{dates_sub[0]} ~ {dates_sub[-1]}" if dates_sub else "",
            "trading_days": len(dates_sub),
            "regime_days": {r: sum(1 for d in dates_sub if market_daily[d]["regime"] == r) for r in ("PASS", "REDUCE", "ICE_PANIC", "FREEZE")},
            "signal_level_limit": _summarize_trades(sub, use_stress_cost=False),
            "signal_level_stress": _summarize_trades(sub, use_stress_cost=True),
            "portfolio_limit": _simulate_portfolio(sub, dates_sub, close_lookup, c, use_stress_cost=False),
            "portfolio_stress": _simulate_portfolio(sub, dates_sub, close_lookup, c, use_stress_cost=True),
            "by_strategy": by_strat,
            "by_regime": by_regime,
        }

    report = {
        "version": "V2.2-ZeroLookahead-MTM",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "elapsed_sec": round((datetime.now() - t0).total_seconds(), 2),
        "universe_stocks": len(stock_dfs),
        "benchmarks_used": bench_used,
        "cost_model": {
            "assumed_notional": float(c.get("assumed_notional", 60_000.0)),
            "limit_round_trip_pct": round(fee_limit * 100.0, 4),
            "stress_round_trip_pct": round(fee_stress * 100.0, 4),
        },
        "regime_distribution": {
            r: sum(1 for d in all_dates if market_daily[d]["regime"] == r)
            for r in ("PASS", "REDUCE", "ICE_PANIC", "FREEZE")
        },
        "IS": _split_report(all_trades, is_dates, "IS"),
        "OOS": _split_report(all_trades, oos_dates, "OOS"),
        "ablation_no_regime_OOS": {
            "signal_level_limit": _summarize_trades(trades_no_regime, False),
            "portfolio_limit": _simulate_portfolio(trades_no_regime, oos_dates, close_lookup, c, False),
        },
        "caveats": [
            "V2.2 已彻底清除 _simulate_exit 偷看收盘价前视泄露与 B_anti_nuke 全天高低顺序模糊，并启用每日收盘逐日盯市(MTM)与禁止同日收盘回笼资金早盘复用；",
            "实盘 vs 日线回测差异：实盘额外含盘中 VWAP/银行抽血实时门禁、09:45/13:15 盘中出场、历史流通市值弹性分、盘中吃单金额/锚点共振及 AI 公告排雷；",
            "同日同时触及止盈止损严格按最坏情况先触止损结算，一字涨停跳过买、一字跌停顺延卖。",
        ],
    }
    if save_cache:
        settings.SWING_BACKTEST_CACHE.parent.mkdir(parents=True, exist_ok=True)
        settings.SWING_BACKTEST_CACHE.write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return report

################################################################################
# FILE 09/16: quant_orchestrator/swing/ai_judge.py (253 lines)
################################################################################

"""V2.2 AI 慢思考复核裁判（P1：正则提取6位代码防 002467.SZ 截错 + 新闻带时间戳 + 补齐均线/形态/目标区）。"""
# [merged-to-top] from __future__ import annotations

import json
import re
from typing import Any

from ..log import get_logger
from ..watch import llm
from . import strategies

logger = get_logger(__name__)

_CODE6_RE = re.compile(r"(\d{6})")

_PREMARKET_SYSTEM = """你是「QUANT·SWING V2」A股主板短线波段选股裁判（基于52天实盘蒸馏与全A3177股IS/OOS统计校准）。
你的任务是对量化初筛通过的主板候选股做盘前慢思考复核，严守以下铁律：
1. 硬排雷优先：若近期新闻（注意时间戳，区分旧澄清与新雷）含立案/造假/业绩预亏/大额减持/监管警示/退市风险，直接 verdict="REJECT"、score<=25。
2. 市场周期适配：
   - ICE_PANIC（单日恐慌错杀窗）：核心高辨识度股次日深水错杀与非一字反核胜率显著高于常规日，优质核心可给高分；
   - PASS/REDUCE（常规或偏弱）：提高主线辨识度与筹码轻度要求，剔除杂毛跟风；
   - FREEZE（连续熊市熔断）：除防御跷跷板(is_defensive=true)外一律谨慎(WATCH/REJECT)。
3. 压异动反核(B_anti_nuke)：核对 dev_10d_prev（对指数10日偏离）是否贴近监管红线、量比是否缩量且非一字死封；若高换手派发或非真核心则降级。
4. 结合均线结构(ma5/ma10/ma20)、高位对子顶(is_double_top)、筹码套牢与目标买点区间综合评估，禁止臆测静态五档委比。
5. 严格只输出纯 JSON，不得输出任何 markdown 围栏以外的多余解释。
输出格式：
{"reviews":[{"code":"002467","score":82,"verdict":"PASS","reason":"一句精准操盘逻辑(<=55字)","risks":["主要风险点1","风险点2"]}]}
verdict 只能为 "PASS"（score>=65）、"WATCH"（50~64）、"REJECT"（<50）。"""

_INTRADAY_SYSTEM = """你是「QUANT·SWING V2」盘中实时二次风控复核员。
确定性硬规则已经检测到预案股触发深水/反核买点，请结合实时价格、VWAP、主动买占比、封单递减速率与板块锚点共振，做 1 秒级快速风控复核。
严格只输出纯 JSON：
{"action":"GO","score":78,"note":"一句话操盘提示(<=45字)"}
action 只能为 "GO"（允许执行）、"WAIT"（再等企稳或锚点确认）、"ABORT"（明显异常放弃）。"""


def _extract_code6(raw: Any) -> str:
    m = _CODE6_RE.search(str(raw or ""))
    return m.group(1) if m else ""


def _extract_json(text: str) -> dict | None:
    s = str(text or "").strip()
    if not s:
        return None
    s = re.sub(r"<think>.*?</think>", "", s, flags=re.S).strip()
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", s, flags=re.S)
    if m:
        s = m.group(1)
    else:
        i, j = s.find("{"), s.rfind("}")
        if i >= 0 and j > i:
            s = s[i:j + 1]
    try:
        obj = json.loads(s)
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _chat_json(cfg: dict, system: str, user_payload: str, model_key: str, timeout: float) -> tuple[dict | None, str]:
    if not cfg.get("ai_enabled", True):
        return None, "AI已关闭"
    ok, err = llm.available(cfg)
    if not ok:
        return None, err

    models = [str(cfg.get(model_key) or "").strip()]
    fb = str(cfg.get("ai_fallback_model") or "").strip()
    if fb and fb not in models:
        models.append(fb)
    models = [m for m in models if m]
    if not models:
        return None, "未配置模型"

    last_err = ""
    for mid in models:
        try:
            cli = llm.client(cfg, timeout=timeout)
            resp = cli.chat.completions.create(
                model=mid,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user_payload},
                ],
                temperature=0.2,
                max_tokens=int(cfg.get("ai_max_tokens", 1800)),
            )
            txt = (resp.choices[0].message.content or "") if resp.choices else ""
            parsed = _extract_json(txt)
            if parsed is not None:
                return parsed, f"ok:{mid}"
            last_err = f"{mid}返回非JSON"
        except Exception as exc:
            last_err = f"{mid}:{type(exc).__name__}:{str(exc)[:60]}"
            logger.warning("SWING AI 调用失败(%s): %s", mid, last_err)
    return None, last_err or "AI调用失败"


def review_candidates(
    regime: dict[str, Any],
    candidates: list[dict[str, Any]],
    cfg: dict,
) -> tuple[list[dict[str, Any]], str]:
    """对前 N 只量化候选股执行批量盘前慢思考 AI 复核。"""
    if not candidates:
        return [], "无候选标的"

    max_n = max(1, int(cfg.get("ai_max_candidates_review", 10)))
    top = candidates[:max_n]
    compact_cands = []
    for it in top:
        compact_cands.append({
            "code": it["code"],
            "name": it["name"],
            "sector": it.get("sector", ""),
            "strategy": it["strategy"],
            "strategy_label": strategies.STRATEGY_LABELS.get(it["strategy"], it["strategy"]),
            "quant_score": it.get("quant_score", 0),
            "score_notes": it.get("score_notes") or [],
            "circ_mv_yi": it.get("circ_mv_yi"),
            "prev_close": it.get("prev_close"),
            "prev_chg_pct": it.get("prev_chg"),
            "lu_10d": it.get("lu_10d"),
            "lu_20d": it.get("lu_20d"),
            "vol_ratio": it.get("vol_ratio"),
            "dev_10d_pct": it.get("dev_10d"),
            "dev_10d_prev_pct": it.get("dev_10d_prev"),
            "base_roll_next_chg_pct": it.get("base_roll_next_10d_chg"),
            "overhead_pct": it.get("overhead_pct"),
            "ma5": it.get("ma5"),
            "ma10": it.get("ma10"),
            "ma20": it.get("ma20"),
            "is_double_top": bool(it.get("is_double_top")),
            "target_zone": it.get("target_zone", ""),
            "is_defensive": bool(it.get("is_defensive")),
            "anchors": [f"{a.get('code')}{a.get('name', '')}" for a in (it.get("anchors") or [])],
            "quant_rationale": it.get("quant_rationale", ""),
            "news": [f"[{n.get('time', '')}] {n.get('title', '')}" for n in (it.get("news") or [])[:4]],
        })

    payload = json.dumps({
        "date": regime.get("date", ""),
        "regime": {
            "state": regime.get("state", "PASS"),
            "down_ratio_pct": regime.get("down_ratio"),
            "lu_cnt": regime.get("lu_cnt"),
            "ld_cnt": regime.get("ld_cnt"),
            "plu_avg_pct": regime.get("plu_avg"),
            "sz_above_ma20": regime.get("sz_above_ma20"),
            "fading_sectors": regime.get("fading_sectors") or [],
            "hot_sectors": [x.get("sector") for x in (regime.get("hot_sectors") or [])[:5]],
            "summary": regime.get("summary", ""),
        },
        "candidates": compact_cands,
    }, ensure_ascii=False)

    parsed, status = _chat_json(
        cfg,
        _PREMARKET_SYSTEM,
        payload,
        model_key="ai_scanner_model",
        timeout=float(cfg.get("ai_timeout_sec", 25.0)),
    )
    if not parsed or not isinstance(parsed.get("reviews"), list):
        for it in candidates:
            it.setdefault("ai_score", -1)
            it.setdefault("ai_verdict", "PENDING")
            if not it.get("ai_reason"):
                it["ai_reason"] = f"AI复核降级({status})，暂按量化弹性评分排序"
        return candidates, f"fallback:{status}"

    min_ai = float(cfg.get("ai_min_score", 65))
    by_code: dict[str, dict] = {}
    for rv in parsed["reviews"]:
        if isinstance(rv, dict) and rv.get("code"):
            c6 = _extract_code6(rv["code"])
            if c6:
                by_code[c6] = rv

    for it in candidates:
        rv = by_code.get(it["code"])
        if rv:
            try:
                sc = max(0.0, min(100.0, float(rv.get("score", 60))))
            except (TypeError, ValueError):
                sc = 60.0
            vd = str(rv.get("verdict") or "").upper()
            if vd not in ("PASS", "WATCH", "REJECT"):
                vd = "PASS" if sc >= min_ai else ("WATCH" if sc >= 50 else "REJECT")
            it["ai_score"] = round(sc, 1)
            it["ai_verdict"] = vd
            it["ai_reason"] = str(rv.get("reason") or "")[:120]
            risks = rv.get("risks")
            it["ai_risks"] = [str(x)[:60] for x in risks[:4]] if isinstance(risks, list) else []
        else:
            it.setdefault("ai_score", -1)
            it.setdefault("ai_verdict", "PENDING")
            it.setdefault("ai_reason", "超出Top复核配额，按量化初筛保留观察")
            it.setdefault("ai_risks", [])
    return candidates, status


def review_intraday_signal(
    sig: dict[str, Any],
    item: dict[str, Any],
    regime: dict[str, Any] | None,
    cfg: dict,
) -> dict[str, Any]:
    """盘中确定性规则触发后的轻量二次复核（硬超时 8 秒，失败绝不阻塞买点）。"""
    payload = json.dumps({
        "time": sig.get("time"),
        "regime": (regime or {}).get("state", "PASS"),
        "code": sig.get("code"),
        "name": sig.get("name"),
        "sector": sig.get("sector"),
        "strategy": sig.get("strategy"),
        "trigger_px": sig.get("trigger_px"),
        "trigger_chg_pct": sig.get("trigger_chg"),
        "vwap": sig.get("vwap"),
        "active_buy_ratio": sig.get("active_buy_ratio"),
        "seal_decay_rate": sig.get("seal_decay_rate"),
        "anchor_status": sig.get("anchor_status"),
        "trigger_reason": sig.get("trigger_reason"),
        "premarket_plan": {
            "quant_score": item.get("quant_score"),
            "ai_score": item.get("ai_score"),
            "ai_reason": item.get("ai_reason"),
            "target_zone": item.get("target_zone"),
        },
    }, ensure_ascii=False)

    parsed, status = _chat_json(
        cfg,
        _INTRADAY_SYSTEM,
        payload,
        model_key="ai_intraday_model",
        timeout=min(10.0, float(cfg.get("ai_timeout_sec", 25.0))),
    )
    if not parsed:
        return {"action": "GO_QUANT", "score": -1.0, "note": f"AI快核跳过({status})，按确定性微结构规则放行"}
    act = str(parsed.get("action") or "GO").upper()
    if act not in ("GO", "WAIT", "ABORT"):
        act = "GO"
    try:
        sc = max(0.0, min(100.0, float(parsed.get("score", 70))))
    except (TypeError, ValueError):
        sc = 70.0
    return {
        "action": act,
        "score": round(sc, 1),
        "note": str(parsed.get("note") or "")[:100],
    }

################################################################################
# FILE 10/16: quant_orchestrator/swing/notify_cards.py (200 lines)
################################################################################

"""QUANT·SWING 独立通知卡片（复用 watch.notify.send，不修改 watch 模块）。"""
# [merged-to-top] from __future__ import annotations

import html as html_lib
from datetime import datetime
from typing import Any

from ..watch import notify as watch_notify
from . import storage, strategies

_ACCENTS = {
    "red": ("#D92D20", "#FEF3F2", "#FECDCA"),
    "green": ("#067647", "#ECFDF3", "#ABEFC6"),
    "blue": ("#1570EF", "#EFF8FF", "#B2DDFF"),
    "amber": ("#B54708", "#FFFAEB", "#FEDF89"),
}


def _h(v: Any) -> str:
    return html_lib.escape(str(v if v is not None else ""))


def _html_shell(title: str, tone: str, eyebrow: str, body_html: str) -> str:
    accent, _, _ = _ACCENTS.get(tone, _ACCENTS["blue"])
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1"></head>'
        '<body style="margin:0;padding:0;background:#F5F5F7;color:#1D1D1F;'
        "font-family:-apple-system,BlinkMacSystemFont,'SF Pro Text','PingFang SC','Microsoft YaHei',sans-serif;\">"
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#F5F5F7;padding:18px 10px;">'
        '<tr><td align="center">'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        'style="max-width:620px;background:#FFFFFF;border-radius:16px;overflow:hidden;border:1px solid #E5E5EA;">'
        f'<tr><td style="height:5px;background:{accent};line-height:5px;font-size:0;">&nbsp;</td></tr>'
        '<tr><td style="padding:22px 24px 8px 24px;">'
        f'<div style="font-size:11px;font-weight:700;letter-spacing:1.1px;color:#6E6E73;">{_h(eyebrow)}</div>'
        f'<div style="font-size:21px;font-weight:700;line-height:1.35;margin-top:6px;color:#1D1D1F;">{_h(title)}</div>'
        '</td></tr>'
        f'<tr><td style="padding:8px 24px 22px 24px;">{body_html}</td></tr>'
        '<tr><td style="padding:14px 24px;background:#FBFBFD;border-top:1px solid #E5E5EA;font-size:12px;color:#6E6E73;">'
        'QUANT·SWING V2 独立AI波段工作台(:8766) · 仅作信号提醒与纪律辅助，绝不自动下单。'
        '</td></tr></table></td></tr></table></body></html>'
    )


def _feishu_card(title: str, text: str, template: str = "blue") -> dict:
    return {
        "msg_type": "interactive",
        "card": {
            "header": {"title": {"tag": "plain_text", "content": title[:60]}, "template": template},
            "elements": [{"tag": "markdown", "content": text}],
        },
    }


def _dispatch(cfg: dict, store: storage.SwingStore | None, kind: str, msg: dict, only: str | None = None) -> list[dict]:
    if not cfg.get("push_enabled", True) and not only:
        return []
    res = watch_notify.send(cfg, msg, only=only)
    if store is not None and res:
        store.log_push(kind, msg["title"], res)
    return res


def send_premarket_plan(
    cfg: dict,
    store: storage.SwingStore | None,
    regime: dict[str, Any],
    items: list[dict[str, Any]],
) -> list[dict]:
    """推送盘前/盘后 V2 选股预案卡片。"""
    state = str(regime.get("state") or "PASS")
    dt = str(regime.get("date") or datetime.now().strftime("%Y-%m-%d"))
    top = [it for it in items if it.get("ai_verdict") != "REJECT"][:8]
    tone = "red" if state == "ICE_PANIC" else ("amber" if state in ("REDUCE", "FREEZE") else "blue")
    title = f"【SWING 盘前预案 {dt}】周期:{state} · 精选 {len(top)} 只主板核心"

    lines = [
        f"市场周期：{state} | 主板涨{regime.get('up_cnt',0)}/跌{regime.get('down_cnt',0)} | 涨停{regime.get('lu_cnt',0)}/跌停{regime.get('ld_cnt',0)} | 昨涨停均{regime.get('plu_avg',0):+.2f}%",
        f"周期判定：{regime.get('summary','')}",
        "",
    ]
    rows_html = []
    for it in top:
        lbl = strategies.STRATEGY_LABELS.get(it["strategy"], it["strategy"])
        ai_txt = f"AI {it['ai_score']:.0f}({it['ai_verdict']})" if float(it.get("ai_score", -1)) >= 0 else "AI 待核"
        lines.append(
            f"- {it['code']} {it['name']} [{it.get('sector','')}] | {lbl} | 量{it['quant_score']:.0f} / {ai_txt} | 目标区 {it.get('target_zone','')}"
        )
        rows_html.append(
            '<tr style="border-bottom:1px solid #F0F0F5;">'
            f'<td style="padding:10px 4px;font-weight:600;">{_h(it["code"])} {_h(it["name"])}<br>'
            f'<span style="font-size:11px;color:#6E6E73;font-weight:400;">{_h(it.get("sector",""))} · {_h(lbl)}</span></td>'
            f'<td style="padding:10px 4px;text-align:right;font-weight:700;">量{_h(it["quant_score"])}<br>'
            f'<span style="font-size:11px;color:#1570EF;">{_h(ai_txt)}</span></td>'
            f'<td style="padding:10px 4px;text-align:right;font-size:12px;">{_h(it.get("target_zone",""))}</td>'
            '</tr>'
        )
    accent, tint, border = _ACCENTS[tone]
    body_html = (
        f'<div style="background:{tint};border:1px solid {border};border-radius:12px;padding:12px 14px;margin-bottom:14px;">'
        f'<div style="font-size:13px;font-weight:700;color:{accent};">周期门禁：{state}（涨停{regime.get("lu_cnt",0)} / 跌停{regime.get("ld_cnt",0)} / 昨涨停{regime.get("plu_avg",0):+.2f}%）</div>'
        f'<div style="font-size:13px;color:#3A3A3C;margin-top:4px;line-height:1.6;">{_h(regime.get("summary",""))}</div>'
        '</div>'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="border-collapse:collapse;font-size:13px;">'
        + ("".join(rows_html) if rows_html else '<tr><td style="padding:12px;color:#6E6E73;">当日无通过弹性门槛的候选股，保持空仓等待。</td></tr>')
        + '</table>'
    )
    msg = {
        "title": title,
        "text": "\n".join(lines),
        "email_subject": title,
        "email_html": _html_shell(title, tone, "QUANT·SWING V2 / 盘前慢思考预案", body_html),
        "feishu": _feishu_card(title, "\n".join(lines), template="red" if state == "ICE_PANIC" else "blue"),
    }
    return _dispatch(cfg, store, "PREMARKET", msg)


def send_entry_signal(cfg: dict, store: storage.SwingStore | None, sig: dict[str, Any]) -> list[dict]:
    """推送盘中 V2 微结构买点触发卡片。"""
    title = f"【SWING 买点】{sig['code']} {sig['name']} {sig['trigger_px']:.2f} ({sig['trigger_chg']:+.2f}%)"
    ai_sc = float(sig.get("ai_score", -1))
    ai_lbl = f"{sig.get('ai_action','')} ({ai_sc:.0f})" if ai_sc >= 0 else f"{sig.get('ai_action','规则放行')}(未打分)"
    lines = [
        f"策略：{strategies.STRATEGY_LABELS.get(sig['strategy'], sig['strategy'])}",
        f"触发价：{sig['trigger_px']:.2f}（{sig['trigger_chg']:+.2f}%）| 均价 VWAP：{sig.get('vwap',0):.2f}",
        f"V2微结构：主动买占比 {sig.get('active_buy_ratio',0)*100:.0f}% | 封单递减 {sig.get('seal_decay_rate',0)*100:.0f}%",
        f"板块锚点：{sig.get('anchor_status','')}",
        f"建议仓位：{sig.get('suggested_lots',0)}股（约¥{sig.get('suggested_amt',0):,.0f}）",
        f"触发理由：{sig.get('trigger_reason','')}",
        f"AI复核：{ai_lbl} {sig.get('ai_note','')}",
    ]
    accent, tint, border = _ACCENTS["red"]
    body_html = (
        f'<div style="background:{tint};border:1px solid {border};border-radius:12px;padding:14px 16px;">'
        f'<div style="font-size:12px;font-weight:700;color:{accent};">{_h(strategies.STRATEGY_LABELS.get(sig["strategy"], sig["strategy"]))}</div>'
        f'<div style="font-size:28px;font-weight:700;margin-top:6px;">¥{sig["trigger_px"]:.2f} '
        f'<span style="font-size:15px;color:{accent};">({sig["trigger_chg"]:+.2f}%)</span></div>'
        f'<div style="font-size:13px;color:#3A3A3C;margin-top:6px;">主动买 {sig.get("active_buy_ratio",0)*100:.0f}% · 封单递减 {sig.get("seal_decay_rate",0)*100:.0f}% · 建议 {sig.get("suggested_lots",0)}股 (¥{sig.get("suggested_amt",0):,.0f})</div>'
        '</div>'
        f'<div style="margin-top:12px;font-size:13px;line-height:1.7;color:#1D1D1F;">'
        f'<b>触发理由：</b>{_h(sig.get("trigger_reason",""))}<br>'
        f'<b>板块锚点：</b>{_h(sig.get("anchor_status",""))}<br>'
        f'<b>AI 复核：</b>{_h(sig.get("ai_action",""))} · {_h(sig.get("ai_note",""))}'
        '</div>'
    )
    msg = {
        "title": title,
        "text": "\n".join(lines),
        "email_subject": title,
        "email_html": _html_shell(title, "red", "QUANT·SWING V2 / 盘中低吸与反核触发", body_html),
        "feishu": _feishu_card(title, "\n".join(lines), template="red"),
    }
    return _dispatch(cfg, store, "ENTRY", msg)


def send_exit_alert(cfg: dict, store: storage.SwingStore | None, alert: dict[str, Any]) -> list[dict]:
    """推送盘中 0 延迟止盈/止损/T+1 纪律提醒卡片。"""
    is_stop = "STOP" in str(alert.get("direction", ""))
    tone = "green" if is_stop else "amber"
    tag = "硬止损" if is_stop else "止盈/纪律出场"
    title = f"【SWING {tag}】{alert['code']} {alert['name']} {alert['trigger_px']:.2f} (浮盈{alert.get('pnl_pct',0):+.2f}%)"
    lines = [
        f"建议动作：{alert.get('action_ratio','')} | 持仓周期：T+{alert.get('hold_days',0)}",
        f"现价：{alert['trigger_px']:.2f}（日内{alert.get('trigger_chg',0):+.2f}%）| 持仓浮盈：{alert.get('pnl_pct',0):+.2f}%",
        f"主动买占比：{alert.get('active_buy_ratio',0)*100:.0f}% | VWAP：{alert.get('vwap',0):.2f}",
        f"纪律依据：{alert.get('trigger_reason','')}",
    ]
    accent, tint, border = _ACCENTS[tone]
    body_html = (
        f'<div style="background:{tint};border:1px solid {border};border-radius:12px;padding:14px 16px;">'
        f'<div style="font-size:12px;font-weight:700;color:{accent};">{_h(tag)} · {_h(alert.get("action_ratio",""))}</div>'
        f'<div style="font-size:26px;font-weight:700;margin-top:6px;">¥{alert["trigger_px"]:.2f} '
        f'<span style="font-size:15px;color:{accent};">持仓 {alert.get("pnl_pct",0):+.2f}%</span></div>'
        f'<div style="font-size:13px;color:#3A3A3C;margin-top:8px;line-height:1.65;">{_h(alert.get("trigger_reason",""))}</div>'
        '</div>'
    )
    msg = {
        "title": title,
        "text": "\n".join(lines),
        "email_subject": title,
        "email_html": _html_shell(title, tone, "QUANT·SWING V2 / 0延迟出场风控", body_html),
        "feishu": _feishu_card(title, "\n".join(lines), template="green" if is_stop else "orange"),
    }
    return _dispatch(cfg, store, "EXIT", msg)


def send_test_card(cfg: dict, store: storage.SwingStore | None, only: str | None = None) -> list[dict]:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    title = f"【SWING 测试】QUANT·SWING V2 通道连通验证 ({now})"
    text = f"测试时间：{now}\n服务端口：http://127.0.0.1:{cfg.get('server_port', 8766)}\n状态：通道配置正常，不会自动下单。"
    body_html = f'<div style="font-size:14px;line-height:1.7;">测试时间：<b>{_h(now)}</b><br>工作台地址：<code>http://127.0.0.1:{cfg.get("server_port", 8766)}</code><br>通道正常！</div>'
    msg = {
        "title": title,
        "text": text,
        "email_subject": title,
        "email_html": _html_shell(title, "blue", "QUANT·SWING V2 / 推送连通性测试", body_html),
        "feishu": _feishu_card(title, text, template="blue"),
    }
    return _dispatch(cfg, store, "TEST", msg, only=only)

################################################################################
# FILE 11/16: quant_orchestrator/swing/rules.py (362 lines)
################################################################################

"""V2.2 盘中 0 延迟确定性入场执行引擎（修复涨跌停内外盘语义反转 + 120s大单门槛 + 真实虚拟竞价 + 锚点动量）。

V2.2 审计核心修补：
  1. P0-1 跌停板外盘失真修复：封死跌停板无买一，所有吃货成交会被 L1 统计为 100% 外盘（abr≈1.0），
     故在跌停板上禁用 abr 单独放行，强制校验【初始封单 >= min_seal_peak_lots(1000手) + 递减 >= 18%
     + 吃掉封单金额 >= 150万 + 板块锚点共振】；已撬开开板后回归连续竞价才校验主动买占比；
  2. P0-5 Tick 窗口严格限制 <= 120s，主动成交增量门槛抬高至 min_active_flow_lots(250手，约25~50万)，防散单晃动；
  3. P1 锚点共振增加 VWAP 上方与相对开盘承接确认，避免把“高开+6%跳水至+2%”误判为共振；
  4. P1 集合竞价窗口收紧至不可撤单的 09:20-09:26，并按腾讯 L1 规则优先读取 买一价==卖一价 虚拟撮合价；
  5. P2 策略 B 上限与 entry_high_pct(-6.5%) 严格对齐。
"""
# [merged-to-top] from __future__ import annotations

from typing import Any

from . import market_data


def compute_microstructure(
    ticks: list[dict[str, float]],
    spot: dict[str, Any],
    cfg: dict | None = None,
) -> dict[str, Any]:
    """从单票近 120 秒同交易时段 Tick 队列与实时快照提取 V2.2 真实微结构指标。"""
    p = (cfg or {}).get("params") or {}
    win_sec = float(p.get("tick_window_sec", 120.0))
    min_flow_lots = float(p.get("min_active_flow_lots", 250.0))

    px = float(spot.get("最新价") or 0)
    prev = float(spot.get("昨收") or 0)
    open_px = float(spot.get("今开") or px)
    high = float(spot.get("最高") or px)
    low = float(spot.get("最低") or px)
    ld_px = float(spot.get("跌停价") or (round(prev * 0.90, 2) if prev > 0 else 0))
    lu_px = float(spot.get("涨停价") or (round(prev * 1.10, 2) if prev > 0 else 0))
    vwap = float(spot.get("vwap_est") or px)
    ask1_vol = float(spot.get("卖一量") or 0)
    ask1_px = float(spot.get("卖一价") or 0)
    out_now = float(spot.get("外盘_手") or 0)
    in_now = float(spot.get("内盘_手") or 0)

    chg = (px / prev - 1.0) if prev > 0 else 0.0
    open_gap = (open_px / prev - 1.0) if (prev > 0 and open_px > 0) else 0.0
    rebound_from_low = (px / low - 1.0) if low > 0 else 0.0

    # P0-5：仅保留最近 <= win_sec(120s) 的同日同交易时段 Tick
    recent_ticks = list(ticks or [])
    if recent_ticks and "ts" in recent_ticks[-1]:
        latest_ts = float(recent_ticks[-1]["ts"])
        recent_ticks = [t for t in recent_ticks if (latest_ts - float(t.get("ts", latest_ts))) <= win_sec]

    # 1. 主动买成交占比（需窗口增量 >= min_active_flow_lots，且标注是否处于涨跌停失真态）
    at_limit_down = bool(ld_px > 0 and px <= ld_px + 0.015)
    is_sealed_lu = bool(lu_px > 0 and px >= lu_px - 0.01)
    active_buy_ratio = float(spot.get("cum_active_buy_ratio") or 0.5)
    flow_delta_lots = 0.0
    active_flow_valid = False
    if len(recent_ticks) >= 2:
        ref = recent_ticks[0]
        d_out = max(0.0, out_now - float(ref.get("out_vol", out_now)))
        d_in = max(0.0, in_now - float(ref.get("in_vol", in_now)))
        flow_delta_lots = d_out + d_in
        if flow_delta_lots >= min_flow_lots:
            active_buy_ratio = d_out / flow_delta_lots
            active_flow_valid = True
    elif (out_now + in_now) >= min_flow_lots * 4.0:
        # 尚无窗口增量时允许用累计内外盘作弱参考，但不计为强窗口验证
        active_flow_valid = False

    # 2. 跌停封单递减速率 + 初始峰量 + 真实吃单金额（防百手小封单假撤单误触发）
    was_at_ld = any(float(t.get("px", 9999)) <= ld_px + 0.02 for t in recent_ticks) if (recent_ticks and ld_px > 0) else False
    seal_decay_rate = 0.0
    seal_peak_lots = 0.0
    seal_eaten_yuan = 0.0
    if ld_px > 0 and (at_limit_down or was_at_ld):
        ld_ask_vols = [
            float(t.get("ask1_vol", 0))
            for t in recent_ticks
            if float(t.get("px", 9999)) <= ld_px + 0.02 and float(t.get("ask1_vol", 0)) > 0
        ]
        if ld_ask_vols:
            seal_peak_lots = max(ld_ask_vols)
            if seal_peak_lots > 0:
                if not at_limit_down and px > ld_px + 0.015:
                    seal_decay_rate = 1.0
                    eaten_lots = seal_peak_lots
                else:
                    eaten_lots = max(0.0, seal_peak_lots - ask1_vol)
                    seal_decay_rate = eaten_lots / seal_peak_lots
                seal_eaten_yuan = eaten_lots * 100.0 * ld_px
        elif not at_limit_down and was_at_ld:
            seal_decay_rate = 1.0

    is_dead_sealed_ld = bool(at_limit_down and high <= ld_px + 0.015 and seal_decay_rate < 0.10)

    return {
        "px": round(px, 3),
        "prev": round(prev, 3),
        "open_px": round(open_px, 3),
        "high": round(high, 3),
        "low": round(low, 3),
        "vwap": round(vwap, 3),
        "chg": round(chg, 5),
        "open_gap": round(open_gap, 5),
        "rebound_from_low": round(rebound_from_low, 5),
        "lu_px": round(lu_px, 3),
        "ld_px": round(ld_px, 3),
        "is_sealed_lu": is_sealed_lu,
        "at_limit_down": at_limit_down,
        "is_dead_sealed_ld": is_dead_sealed_ld,
        "active_buy_ratio": round(active_buy_ratio, 4),
        "active_flow_valid": active_flow_valid,
        "flow_delta_lots": round(flow_delta_lots, 1),
        "seal_decay_rate": round(seal_decay_rate, 4),
        "seal_peak_lots": round(seal_peak_lots, 1),
        "seal_eaten_yuan": round(seal_eaten_yuan, 1),
        "weibi_ref": round(float(spot.get("委比") or 0.0), 4),
        "ask1_px": ask1_px,
        "ask1_vol": ask1_vol,
    }


def evaluate_anchor_resonance(
    anchors: list[dict[str, Any]],
    live_spots: dict[str, dict[str, Any]],
    min_rebound: float = 0.025,
) -> tuple[int, str]:
    """P1：评估同板块核心锚点股真实共振（排除高开+6%一路跳水至+2%的伪强票）。"""
    if not anchors:
        return 0, "无预设板块锚点"
    rebound_cnt = 0
    parts: list[str] = []
    for a in anchors[:3]:
        c = str(a.get("code") or "")
        nm = str(a.get("name") or c)
        sp = live_spots.get(c)
        if not sp or not sp.get("最新价"):
            continue
        px = float(sp["最新价"])
        prev = float(sp.get("昨收") or px)
        op = float(sp.get("今开") or px)
        low = float(sp.get("最低") or px)
        vwap = float(sp.get("vwap_est") or px)
        chg = (px / prev - 1.0) if prev > 0 else 0.0
        reb = (px / low - 1.0) if low > 0 else 0.0
        above_vwap = px >= vwap * 0.995
        not_diving_from_open = (op <= 0) or (px >= op * 0.985)
        strong = (reb >= min_rebound and above_vwap) or (chg >= 0.015 and above_vwap and not_diving_from_open)
        if strong:
            rebound_cnt += 1
        tag = "⚡共振" if strong else ("高开回落" if chg >= 0.015 else "偏弱")
        parts.append(f"{nm}({chg*100:+.1f}%/低回+{reb*100:.1f}% {tag})")
    return rebound_cnt, (" | ".join(parts) if parts else "锚点暂无实时行情")


def suggest_order_size(
    entry_px: float,
    item: dict[str, Any],
    open_positions: list[dict[str, Any]],
    cfg: dict,
) -> tuple[int, float]:
    """按 10万~30万账户资金与剩余可用额度计算整百股建议股数与金额。"""
    if entry_px <= 0:
        return 0, 0.0
    cap = float(cfg.get("account_capital", 200_000.0))
    used_amt = sum(float(p.get("entry_px", 0)) * int(p.get("remaining_shares", 0)) for p in open_positions)
    avail = max(0.0, cap - used_amt)
    max_pct = min(
        float(item.get("max_pos_pct") or cfg.get("max_single_pos_pct", 0.35)),
        float(cfg.get("hard_max_single_pos_pct", 0.40)),
    )
    target_amt = min(cap * max_pct, avail)
    if target_amt < entry_px * 100.0:
        return 0, 0.0
    lots = int(target_amt // (entry_px * 100.0))
    shares = lots * 100
    return shares, round(shares * entry_px, 2)


def evaluate_intraday_entry(
    item: dict[str, Any],
    spot: dict[str, Any],
    ticks: list[dict[str, float]],
    live_spots: dict[str, dict[str, Any]],
    open_positions: list[dict[str, Any]],
    regime_state: str,
    hhmm: str,
    cfg: dict,
) -> dict[str, Any] | None:
    """盘中 0 延迟入场评估（V2.2 审计修补版）。"""
    if not item or not spot or str(item.get("status", "ACTIVE")) != "ACTIVE":
        return None
    if str(item.get("ai_verdict") or "") == "REJECT":
        return None

    p = cfg.get("params") or {}
    code = str(item["code"])
    sector = str(item.get("sector") or "")
    strat = str(item.get("strategy") or "A_deep_dip")
    is_defensive = bool(item.get("is_defensive"))

    # 1. 硬防线：14:35 后严禁一切无计划尾盘新开仓
    if hhmm >= str(p.get("no_new_buy_after", "14:35")):
        return None

    # 2. 硬防线：周期门禁 FREEZE 禁开非防御进攻仓
    if regime_state == "FREEZE" and not is_defensive:
        return None

    # 3. 集合竞价提醒窗（09:20 ~ 09:26 不可撤单窗，优先取 买一==卖一 虚拟撮合价）
    auc_start = str(p.get("auction_check_start", "09:20"))
    auc_end = str(p.get("auction_check_end", "09:26"))
    if auc_start <= hhmm <= auc_end:
        prev = float(spot.get("昨收") or item.get("prev_close") or 0)
        auc_px = market_data.extract_auction_price(spot, hhmm)
        if prev <= 0 or auc_px <= 0:
            return None
        auc_gap = auc_px / prev - 1.0
        if auc_gap >= 0.030:
            return {
                "code": code, "name": item["name"], "sector": sector, "strategy": strat,
                "direction": "AUCTION_SKIP",
                "trigger_reason": f"不可撤单竞价高开{auc_gap*100:+.1f}%({auc_px:.2f})超+3%安全垫，严禁追高",
                "trigger_px": round(auc_px, 2), "trigger_chg": round(auc_gap * 100.0, 2),
                "vwap": round(auc_px, 2), "weibi": float(spot.get("委比") or 0.0),
                "active_buy_ratio": 0.5, "seal_decay_rate": 0.0,
                "anchor_status": "竞价阶段", "suggested_lots": 0, "suggested_amt": 0.0,
            }
        if float(item.get("entry_low_pct", -0.085)) <= auc_gap <= float(item.get("entry_high_pct", -0.040)):
            return {
                "code": code, "name": item["name"], "sector": sector, "strategy": strat,
                "direction": "AUCTION_READY",
                "trigger_reason": f"不可撤单竞价落入深水区({auc_gap*100:+.1f}%, {auc_px:.2f})，开盘观察承接",
                "trigger_px": round(auc_px, 2), "trigger_chg": round(auc_gap * 100.0, 2),
                "vwap": round(auc_px, 2), "weibi": float(spot.get("委比") or 0.0),
                "active_buy_ratio": 0.5, "seal_decay_rate": 0.0,
                "anchor_status": "竞价阶段", "suggested_lots": 0, "suggested_amt": 0.0,
            }
        return None

    micro = compute_microstructure(ticks, spot, cfg=cfg)
    px = micro["px"]
    if px <= 0 or micro["prev"] <= 0:
        return None

    # 4. 交易时段窗口检查
    win_start = str(p.get("entry_window_start", "09:30"))
    win_end = str(p.get("entry_window_end", "11:05"))
    pm_end = str(p.get("pm_entry_end", "14:30"))
    in_am = (win_start <= hhmm <= win_end)
    in_pm_planned = bool(p.get("allow_pm_planned_dip", True)) and ("13:00" <= hhmm <= pm_end) and strat in ("A_deep_dip", "C_ma_swing")
    if not (in_am or in_pm_planned):
        return None

    # 5. 仓位/集中度硬防线 & 禁止浅跌加仓
    if any(pos.get("code") == code for pos in open_positions):
        return None
    if len(open_positions) >= int(cfg.get("max_positions", 3)):
        return None
    if sector and sector != "未知板块":
        if sum(1 for pos in open_positions if pos.get("sector") == sector) >= int(cfg.get("max_same_sector_pos", 2)):
            return None

    if micro["is_dead_sealed_ld"] or micro["is_sealed_lu"]:
        return None

    min_abr = float(p.get("min_active_buy_ratio", 0.54))
    min_decay = float(p.get("min_seal_decay_ratio", 0.18))
    min_seal_peak = float(p.get("min_seal_peak_lots", 1000.0))
    min_seal_eaten = float(p.get("min_seal_eaten_yuan", 1_500_000.0))
    anchor_reb_min = float(p.get("b_anchor_min_rebound", 0.025))
    anchor_cnt, anchor_text = evaluate_anchor_resonance(item.get("anchors") or [], live_spots, min_rebound=anchor_reb_min)

    entry_lo = float(item.get("entry_low_pct", -0.085))
    entry_hi = float(item.get("entry_high_pct", -0.040))
    chg = micro["chg"]
    reb = micro["rebound_from_low"]
    abr = micro["active_buy_ratio"]
    abr_ok = micro["active_flow_valid"] and (abr >= min_abr)
    decay = micro["seal_decay_rate"]
    vwap = micro["vwap"]
    reason = ""

    if strat == "A_deep_dip":
        if micro["open_gap"] > float(p.get("a_max_open_gap", 0.025)):
            return None
        if not (entry_lo <= chg <= entry_hi) or micro["at_limit_down"]:
            return None
        if reb >= 0.006 and (abr_ok or (px >= vwap * 0.992 and abr >= 0.50)):
            reason = (
                f"A·深水分歧企稳({chg*100:+.1f}%, 回勾+{reb*100:.1f}%, "
                f"近2分主动买{abr*100:.0f}%/{micro['flow_delta_lots']:.0f}手, 均价{vwap:.2f})"
            )

    elif strat == "B_anti_nuke":
        # P2：与预案 entry_high_pct(-6.5%) 严格一致
        if chg > entry_hi:
            return None
        if micro["at_limit_down"]:
            # P0-1 修复：跌停板上外盘恒接近 100%，禁用 abr，强制校验真实封单规模+递减速率+吃单金额+锚点共振！
            genuine_pry = (
                micro["seal_peak_lots"] >= min_seal_peak
                and decay >= min_decay
                and micro["seal_eaten_yuan"] >= min_seal_eaten
                and anchor_cnt >= 1
            )
            if genuine_pry:
                reason = (
                    f"B·压异动地板吃单撬板({chg*100:+.1f}%, 峰封{micro['seal_peak_lots']:.0f}手→递减{decay*100:.0f}%/"
                    f"吃单{micro['seal_eaten_yuan']/1e4:.0f}万, 锚点共振{anchor_cnt}家)"
                )
        else:
            # 已撬开跌停进入连续竞价：内外盘恢复语义，要求主动买有效确认 + (锚点共振或低点拉起>=1.5%)
            if abr_ok and (anchor_cnt >= 1 or reb >= 0.015):
                reason = (
                    f"B·压异动撬板开板承接({chg*100:+.1f}%, 回勾+{reb*100:.1f}%, "
                    f"主动买{abr*100:.0f}%/{micro['flow_delta_lots']:.0f}手, 锚点共振{anchor_cnt}家)"
                )

    elif strat == "C_ma_swing":
        if micro["open_gap"] > 0.015:
            return None
        if not (entry_lo <= chg <= entry_hi) or micro["at_limit_down"]:
            return None
        ma20 = item.get("ma20")
        if ma20 and px < float(ma20) * 0.985:
            return None
        if reb >= 0.005 and micro["active_flow_valid"] and abr >= max(0.50, min_abr - 0.02):
            reason = (
                f"C·多头均线回踩承接({chg*100:+.1f}%, 主动买{abr*100:.0f}%/{micro['flow_delta_lots']:.0f}手, "
                f"MA20={ma20}, 5日波段纪律)"
            )

    elif strat == "D_cycle_rot":
        if is_defensive:
            if entry_lo <= chg <= 0.020 and px >= vwap * 0.995 and (abr_ok or (micro["active_flow_valid"] and abr >= 0.52)):
                reason = f"D·退潮防御潜伏({sector} {chg*100:+.1f}%, 均价上方承接, 主动买{abr*100:.0f}%)"
        else:
            if entry_lo <= chg <= entry_hi and (not micro["at_limit_down"]) and reb >= 0.005 and abr_ok:
                reason = f"D·出监管二波低吸({chg*100:+.1f}%, 回勾+{reb*100:.1f}%, 主动买{abr*100:.0f}%)"

    if not reason:
        return None

    shares, amt = suggest_order_size(px, item, open_positions, cfg)
    return {
        "code": code,
        "name": item["name"],
        "sector": sector,
        "strategy": strat,
        "direction": "BUY",
        "trigger_reason": reason,
        "trigger_px": round(px, 2),
        "trigger_chg": round(chg * 100.0, 2),
        "vwap": round(vwap, 2),
        "weibi": micro["weibi_ref"],
        "active_buy_ratio": round(abr, 4),
        "seal_decay_rate": round(decay, 4),
        "anchor_status": anchor_text,
        "suggested_lots": shares,
        "suggested_amt": amt,
    }

################################################################################
# FILE 12/16: quant_orchestrator/swing/exit_rules.py (193 lines)
################################################################################

"""V2.2 盘中 0 延迟出场风控状态机（修复稳封涨停内盘语义反转 + 交易日历过期工作日兜底）。"""
# [merged-to-top] from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from . import rules, settings


def count_hold_trade_days(entry_date: str, today: str) -> int:
    """计算从建仓日到今日跨越的 A 股交易日数（P1：日历过期或缺失时回退真实工作日计数，绝不恒返回 1）。"""
    if not entry_date or not today or today <= entry_date:
        return 0
    tdays = settings.load_trade_days()
    if tdays and today <= tdays[-1]:
        between = [d for d in tdays if entry_date < d <= today]
        if between:
            return len(between)
    # 交易日历缺失或已过期时，按周一~周五工作日精确计数
    try:
        d0 = datetime.strptime(entry_date, "%Y-%m-%d").date()
        d1 = datetime.strptime(today, "%Y-%m-%d").date()
        cnt = 0
        cur = d0 + timedelta(days=1)
        while cur <= d1:
            if cur.weekday() < 5:
                cnt += 1
            cur += timedelta(days=1)
        return max(1, cnt)
    except Exception:
        return 1


def evaluate_position_exit(
    pos: dict[str, Any],
    spot: dict[str, Any],
    ticks: list[dict[str, float]],
    today: str,
    hhmm: str,
    cfg: dict,
) -> list[dict[str, Any]]:
    """评估单笔持仓在当前盘中时刻触发的所有新出场警报（每项按 today+alert_key 自动去重）。"""
    if not pos or pos.get("state") != "OPEN" or int(pos.get("remaining_shares", 0)) <= 0:
        return []
    if not spot or not spot.get("最新价"):
        return []

    p = cfg.get("params") or {}
    micro = rules.compute_microstructure(ticks, spot, cfg=cfg)
    px = micro["px"]
    entry_px = float(pos["entry_px"])
    if px <= 0 or entry_px <= 0:
        return []

    pnl_pct = px / entry_px - 1.0
    hold_days = count_hold_trade_days(str(pos.get("entry_date") or ""), today)
    can_sell_today = hold_days >= 1
    already_sent = set(pos.get("alerts_sent") or [])
    strat = str(pos.get("strategy") or "A_deep_dip")
    is_defensive = bool(pos.get("is_defensive"))

    default_sl_pct = (
        float(p.get("c_sl_pct", -0.070)) if strat == "C_ma_swing"
        else (float(p.get("b_sl_pct", -0.065)) if strat == "B_anti_nuke" else float(p.get("hard_stop_loss", -0.055)))
    )
    default_tp_pct = (
        float(p.get("c_tp_pct", 0.100)) if strat == "C_ma_swing"
        else (float(p.get("b_tp_pct", 0.090)) if strat == "B_anti_nuke" else float(p.get("take_profit_target", 0.075)))
    )
    stop_loss_px = float(pos.get("stop_loss_px") or 0) or round(entry_px * (1.0 + default_sl_pct), 2)
    take_profit_px = float(pos.get("take_profit_px") or 0) or round(entry_px * (1.0 + default_tp_pct), 2)
    key_res = float(pos.get("key_resistance") or 0)
    t1_key = float(pos.get("t1_key_level") or 0)
    ma20 = pos.get("ma20")
    max_hold = int(pos.get("max_hold_days") or (5 if strat == "C_ma_swing" else 1))

    alerts: list[dict[str, Any]] = []

    def _emit(key_suffix: str, direction: str, urgency: str, ratio_text: str, reason: str) -> None:
        alert_key = f"{today}:{key_suffix}"
        if alert_key in already_sent:
            return
        alerts.append({
            "alert_key": alert_key,
            "position_id": pos["id"],
            "code": pos["code"],
            "name": pos["name"],
            "sector": pos.get("sector", ""),
            "strategy": strat,
            "direction": direction if can_sell_today else "T0_RISK_INFO",
            "urgency": urgency,
            "action_ratio": ratio_text if can_sell_today else "T+0锁仓仅预警",
            "trigger_reason": reason + ("" if can_sell_today else "（T+0当日受限，准备次日09:25集合竞价核按钮处理）"),
            "trigger_px": round(px, 2),
            "trigger_chg": round(micro["chg"] * 100.0, 2),
            "pnl_pct": round(pnl_pct * 100.0, 2),
            "vwap": round(micro["vwap"], 2),
            "weibi": micro["weibi_ref"],
            "active_buy_ratio": micro["active_buy_ratio"],
            "seal_decay_rate": micro["seal_decay_rate"],
            "hold_days": hold_days,
        })

    # 1. 硬止损（最高优先级）
    if px <= stop_loss_px or pnl_pct <= default_sl_pct:
        _emit(
            "HARD_STOP", "SELL_STOP", "CRITICAL", "清仓100%",
            f"触及硬止损线({stop_loss_px:.2f} / 浮亏{pnl_pct*100:+.2f}%)，严守红线立即止损绝不躺平",
        )
        return alerts

    if not can_sell_today:
        return alerts

    # 2. P0-1 修复：涨停炸板/板松动逃顶 —— 稳封涨停(is_sealed_lu)绝不读内盘占比！
    is_sealed_lu = micro["is_sealed_lu"]
    active_sell_exit = float(p.get("limit_up_active_sell_exit", 0.62))
    hit_lu_today = micro["lu_px"] > 0 and micro["high"] >= micro["lu_px"] - 0.015
    unsealed = hit_lu_today and px < micro["lu_px"] - 0.025
    heavy_active_sell_near_lu = (
        hit_lu_today
        and (not is_sealed_lu)
        and micro["active_flow_valid"]
        and (1.0 - micro["active_buy_ratio"]) >= active_sell_exit
    )
    if unsealed or heavy_active_sell_near_lu:
        sell_pct = (1.0 - micro["active_buy_ratio"]) * 100.0
        frag_txt = "炸板回落" if unsealed else f"板松动且主动卖盘飙至{sell_pct:.0f}%"
        _emit(
            "LU_FRAGILE_EXIT", "SELL_TP", "HIGH", "兑现50%~100%",
            f"触及涨停后{frag_txt}，立即兑现锁定浮盈({pnl_pct*100:+.2f}%)",
        )

    # 3. 防御避险板块一致高潮反手卖
    def_climax = float(p.get("defensive_climax_chg", 0.075))
    if is_defensive and micro["chg"] >= def_climax:
        _emit(
            "DEFENSIVE_CLIMAX", "SELL_TP", "HIGH", "清仓100%",
            f"防御标的日内大涨{micro['chg']*100:+.1f}%触发避险一致高潮，反手止盈离场({pnl_pct*100:+.2f}%)",
        )

    # 4. 预挂前高关键压力位遇阻回落兑现（未稳封涨停）
    if (not is_sealed_lu) and key_res > 0 and micro["high"] >= key_res * 0.992 and px < micro["high"] * 0.988 and pnl_pct >= 0.025:
        _emit(
            "RESISTANCE_TP", "SELL_TP", "HIGH", "兑现50%~100%",
            f"触及预案压力位{key_res:.2f}(日高{micro['high']:.2f})遇阻回落，按计划兑现({pnl_pct*100:+.2f}%)",
        )

    # 5. 目标止盈位达成（未稳封涨停）
    if px >= take_profit_px and not is_sealed_lu:
        _emit(
            "TARGET_TP", "SELL_TP", "HIGH", "兑现50%~100%",
            f"达到目标止盈价{take_profit_px:.2f}(浮盈{pnl_pct*100:+.2f}%)，落袋为安不贪鱼尾",
        )

    # 6. T+1 09:25~09:35 弱开减仓 & 09:45 时间锚点纪律
    t1_open_weak = float(p.get("t1_open_weak_drop", -0.030))
    t1_deadline = str(p.get("t1_deadline", "09:45"))
    if hold_days == 1 and strat != "C_ma_swing":
        if "09:25" <= hhmm <= "09:35":
            if micro["open_gap"] <= t1_open_weak or (t1_key > 0 and micro["open_px"] > 0 and micro["open_px"] < t1_key * 0.995 and pnl_pct < 0):
                _emit(
                    "T1_OPEN_WEAK", "SELL_REDUCE", "HIGH", "先减仓50%",
                    f"T+1 弱势低开({micro['open_gap']*100:+.1f}%, 破关键位{t1_key:.2f})，开盘果断先砍半仓控回撤",
                )
        if hhmm >= t1_deadline and t1_key > 0 and px < t1_key and pnl_pct < 0.015:
            _emit(
                "T1_0945_DEADLINE", "SELL_DISCIPLINE", "HIGH", "清仓/减至底仓",
                f"已过{t1_deadline}时间锚点仍弱于关键位{t1_key:.2f}(当前{px:.2f}, 浮盈{pnl_pct*100:+.2f}%)，不犹豫不幻想立即处理",
            )

    # 7. 策略 C 波段跌破 MA20 生命线止损
    if strat == "C_ma_swing" and ma20 and px < float(ma20) * 0.985 and hhmm >= "09:45":
        _emit(
            "MA20_BREAK", "SELL_STOP", "HIGH", "清仓100%",
            f"波段标的跌破MA20生命线({float(ma20):.2f}→{px:.2f}, 浮盈{pnl_pct*100:+.2f}%)，趋势破坏止损离场",
        )

    # 8. 午后反抽无力破分时均价
    if strat != "C_ma_swing" and hhmm >= "13:15" and micro["chg"] < 0 and px < micro["vwap"] * 0.995 and pnl_pct < 0.010:
        _emit(
            "PM_ZERO_FAIL", "SELL_DISCIPLINE", "MEDIUM", "清仓离场",
            f"午后反抽无力且跌破分时均价({micro['vwap']:.2f})，浮盈{pnl_pct*100:+.2f}%建议落袋/离场",
        )

    # 9. 最大持仓天数到期尾盘兑现（未稳封涨停）
    if hold_days >= max_hold and hhmm >= "14:25" and not is_sealed_lu:
        _emit(
            "HOLD_EXPIRE", "SELL_EXPIRE", "MEDIUM", "尾盘兑现100%",
            f"已达策略最大持仓周期T+{hold_days}(上限{max_hold}日)且未封板，浮盈{pnl_pct*100:+.2f}%尾盘按纪律了结",
        )

    return alerts

################################################################################
# FILE 13/16: quant_orchestrator/swing/scanner.py (504 lines)
################################################################################

"""V2.2 全 A 主板盘前/盘后扫描器（全量新闻排雷 + get_prev_regime 防清零熔断 + 残缺柱守卫 + 完整盲测排除）。"""
# [merged-to-top] from __future__ import annotations

import json
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from typing import Any

import pandas as pd

from ..log import get_logger
from . import ai_judge, indicators, market_data, notify_cards, regime as regime_mod, settings, storage, strategies

logger = get_logger(__name__)

# P1：完整排除蒸馏报告及对照样本涉及的全部 36 只标的，确保样本外盲测零泄露
_TRAIN_CODES_EXCLUDED = {
    "002467", "000555", "002268", "002045", "002354", "600712", "601777",
    "002636", "603466", "002431", "002195", "002153", "603690", "002222",
    "002792", "002549", "002364", "603099", "600816", "002530", "002272",
    # P1 补齐漏排的 15 只报告/对照样本股
    "600186", "002685", "000559", "600869", "002148", "000823", "000995",
    "002583", "002872", "002242", "000048", "600744", "600396", "603777",
    "605118",
}


def _compute_bench_flags(bench_k: dict[str, pd.DataFrame]) -> tuple[dict[str, dict[str, dict[str, float]]], dict[str, Any]]:
    bmaps = {k: indicators.prepare_benchmark_map(df) for k, df in (bench_k or {}).items()}
    # P0-6 Fail-Closed：基准指数日线缺失时 bench_ok=False、sz_above_ma20=False（保守进入 REDUCE）
    has_sz = bool(bmaps.get("sz399107"))
    has_sh = bool(bmaps.get("sh000001"))
    flags: dict[str, Any] = {
        "bench_ok": has_sz or has_sh,
        "sz_above_ma20": False,
        "sz_ma20_slope": 0.0,
        "sh_above_ma20": False,
    }
    for key, out_k in (("sz399107", "sz"), ("sh000001", "sh")):
        bm = bmaps.get(key) or {}
        if bm:
            last_dt = max(bm.keys())
            row = bm[last_dt]
            c = row.get("close") or 0.0
            m20 = row.get("ma20") or 0.0
            flags[f"{out_k}_above_ma20"] = bool(c >= m20) if m20 > 0 else False
            if out_k == "sz":
                flags["sz_ma20_slope"] = float(row.get("ma20_slope") or 0.0)
    if (not has_sz) and has_sh:
        flags["sz_above_ma20"] = flags["sh_above_ma20"]
    return bmaps, flags


def _select_prefilter_codes(
    all_spots: dict[str, dict],
    sector_map: dict[str, str],
    cfg: dict,
    recent_active_codes: set[str] | None = None,
) -> list[str]:
    """P1：分桶初筛，保送近期涨停活跃底池 + 当日异动/防御 + 流动性中盘，防止缩量回踩核心被蓝筹权重挤出。"""
    u = cfg.get("universe") or {}
    p = cfg.get("params") or {}
    min_p = float(u.get("min_price", 3.0))
    max_p = float(u.get("max_price", 80.0))
    def_secs = set(p.get("d_defensive_sectors") or [])
    active_set = recent_active_codes or set()

    must_keep: list[tuple[float, str]] = []
    recent_core: list[tuple[float, str]] = []
    mid_liquid: list[tuple[float, str]] = []

    for code, s in all_spots.items():
        if not settings.is_main_board(code):
            continue
        nm = str(s.get("名称") or "")
        if "ST" in nm.upper() or "退" in nm:
            continue
        px = float(s.get("最新价") or 0)
        prev = float(s.get("昨收") or 0)
        if px < min_p or px > max_p or prev <= 0:
            continue
        chg = px / prev - 1.0
        amt_yi = float(s.get("成交额_万") or 0) / 10000.0
        mv_yi = float(s.get("流通市值_亿") or 0)
        sec = sector_map.get(code, "")
        is_def = any(ds in sec for ds in def_secs)

        if abs(chg) >= 0.085 and amt_yi >= 1.5:
            must_keep.append((amt_yi, code))
        elif code in active_set and amt_yi >= 1.5:
            # 近期曾涨停的活跃核心（即使当日缩量整理至 2~4 亿也强制保留！）
            recent_core.append((amt_yi, code))
        elif is_def and amt_yi >= 2.0 and chg >= 0.005:
            must_keep.append((amt_yi, code))
        elif amt_yi >= 2.8 and (mv_yi <= 0 or mv_yi <= 450.0):
            # 优先中盘弹性池，避免巨无霸大盘股挤占名额
            mid_liquid.append((amt_yi, code))

    must_keep.sort(reverse=True)
    recent_core.sort(reverse=True)
    mid_liquid.sort(reverse=True)
    seen: set[str] = set()
    chosen: list[str] = []
    for _, c in must_keep[:160] + recent_core[:140] + mid_liquid[:220]:
        if c not in seen:
            seen.add(c)
            chosen.append(c)
        if len(chosen) >= 440:
            break
    return chosen


def run_daily_scan(
    cfg: dict | None = None,
    store: storage.SwingStore | None = None,
    use_ai: bool = True,
    send_push: bool = False,
) -> dict[str, Any]:
    """执行一次完整的 V2.2 全 A 主板盘前/盘后扫描与全量新闻排雷 + AI 复核。"""
    t0 = datetime.now()
    c = cfg or settings.load()
    st = store or storage.SwingStore()
    sector_map = settings.load_sector_map()
    phase = market_data.current_market_phase(t0)
    today_cal = t0.strftime("%Y-%m-%d")
    is_intraday = phase in ("集合竞价", "早盘交易", "午间休市", "午盘交易")

    # 1. 全主板快照 + 指数/银行权重 + 基准指数日线
    codes = market_data.mainboard_universe_codes()
    all_spots = market_data.fetch_spots(codes, batch_size=80, workers=8)
    indices, bank_chg = market_data.fetch_indices_and_banks()
    bench_k = market_data.fetch_benchmark_klines(bars=90)
    # P1：盘中扫描剥离基准指数当日未走完残缺柱
    if is_intraday:
        bench_k = {k: df[df["date"] < today_cal].reset_index(drop=True) for k, df in bench_k.items()}
    bmaps, bench_flags = _compute_bench_flags(bench_k)

    # 探测快照交易日期
    snap_date = ""
    for s in all_spots.values():
        t = str(s.get("时间") or "")
        if len(t) >= 8 and t[:8].isdigit():
            snap_date = f"{t[:4]}-{t[4:6]}-{t[6:8]}"
            break
    if not snap_date:
        snap_date = today_cal

    # 2. 合并近 10 日历史涨停活跃底池做分桶初筛，并发拉取 90 日前复权日线
    recent_lu_hist: dict[str, list[str]] = st.get_meta("recent_lu_history") or {}
    recent_active_codes = {code for lst in recent_lu_hist.values() for code in (lst or [])}
    pre_codes = _select_prefilter_codes(all_spots, sector_map, c, recent_active_codes=recent_active_codes)
    klines = market_data.batch_fetch_daily_klines(pre_codes, bars=90, workers=10)

    # 3. 计算 V2.2 日线特征（P1：盘中剔除当日残缺柱防假缩量；收盘后校验日期一致）
    feats: dict[str, dict[str, Any]] = {}
    severe_dev_by_sector: dict[str, list[str]] = defaultdict(list)
    dev_thresh = float((c.get("params") or {}).get("severe_dev_10d", 0.85))
    sector_peers: dict[str, list[dict[str, Any]]] = defaultdict(list)
    skipped_stale_bars = 0

    for code, df in klines.items():
        if is_intraday:
            df = df[df["date"] < today_cal].reset_index(drop=True)
        if df.empty or len(df) < 25:
            continue
        if (not is_intraday) and phase == "已收盘":
            if str(df["date"].iloc[-1]) < snap_date:
                skipped_stale_bars += 1
                continue
        bm = bmaps.get(settings.benchmark_symbol_for(code)) or bmaps.get("sh000001")
        ind = indicators.compute_daily_indicators(df, bench_map=bm)
        snap = indicators.latest_feature_snapshot(ind)
        if not snap:
            continue
        feats[code] = snap
        sec = sector_map.get(code, "未知板块")
        d10 = snap.get("dev_10d")
        if sec and sec != "未知板块" and d10 is not None and float(d10) >= dev_thresh:
            severe_dev_by_sector[sec].append(code)
        sp = all_spots.get(code) or {}
        if sec and sec != "未知板块":
            sector_peers[sec].append({
                "code": code,
                "name": str(sp.get("名称") or code),
                "lu_10d": int(snap.get("lu_10d") or 0),
                "amt_yi": float(snap.get("ma5_amount_yi") or 0.0),
                "chg": float(snap.get("chg") or 0.0),
            })

    # 4. P0-3 + P2：严格读上一相邻交易日的涨停清单与连跌计数，绝不同日重扫清零 FREEZE！
    expected_prev = market_data.prev_trade_day(snap_date)
    prev_lu_codes = recent_lu_hist.get(expected_prev) or []
    prev_reg = st.get_prev_regime(snap_date) or {}
    prev_reg_adjacent = prev_reg.get("date") == expected_prev

    reg = regime_mod.evaluate_market_regime(
        all_spots=all_spots,
        cfg=c,
        indices=indices,
        bank_chg=bank_chg,
        severe_dev_by_sector=severe_dev_by_sector,
        trade_date=snap_date,
        prev_lu_codes=prev_lu_codes,
        bench_flags=bench_flags,
        prev_consec_bear=int(prev_reg.get("consec_bear") or 0) if prev_reg_adjacent else 0,
        prev_consec_panic=int(prev_reg.get("consec_panic") or 0) if prev_reg_adjacent else 0,
    )
    if not reg.get("data_ok", True):
        # P0-6 Fail-Closed：全市场快照异常时绝不写入伪数据覆盖库内观察池
        return {
            "date": snap_date, "data_ok": False, "regime": reg, "candidates": [],
            "scanned_spots": len(all_spots), "scanned_klines": len(klines),
            "vetoed_by_news": [], "ai_status": "aborted_bad_data",
            "elapsed_sec": round((datetime.now() - t0).total_seconds(), 2), "push_results": [],
        }

    trade_date = reg["date"]
    st.save_regime(reg)
    if (not is_intraday) and reg.get("lu_codes_today"):
        recent_lu_hist[trade_date] = list(reg["lu_codes_today"])
        # 仅保留近 10 个交易日历史涨停底池
        keep_days = sorted(recent_lu_hist.keys())[-10:]
        st.set_meta("recent_lu_history", {d: recent_lu_hist[d] for d in keep_days})

    # 5. 四策略 V2.2 弹性评分与板块锚点自动配对
    fading_set = set(reg.get("fading_sectors") or [])
    candidates: list[dict[str, Any]] = []
    for code, snap in feats.items():
        sp = all_spots.get(code) or {}
        nm = str(sp.get("名称") or code)
        sec = sector_map.get(code, "未知板块")
        mv = float(sp.get("流通市值_亿") or 0) or None
        cand = strategies.evaluate_premarket_candidate(
            feat=snap, code=code, name=nm, sector=sec, cfg=c,
            circ_mv_yi=mv, news_titles=None,
            regime_state=reg["state"], fading_sectors=fading_set,
        )
        if not cand:
            continue
        peers = [x for x in sector_peers.get(sec, []) if x["code"] != code]
        peers.sort(key=lambda x: (x["lu_10d"], x["amt_yi"], x["chg"]), reverse=True)
        cand["anchors"] = [{"code": x["code"], "name": x["name"], "lu_10d": x["lu_10d"]} for x in peers[:2]]
        candidates.append(cand)

    # 若处于 REDUCE/FREEZE 门禁保护期且防御标的稀少，补充最多 6 只仅观察核心（status="REGIME_HOLD"，盘中绝不触发买点）
    if reg["state"] in ("REDUCE", "FREEZE") and len(candidates) < 4:
        existing_codes = {x["code"] for x in candidates}
        hold_cands: list[dict[str, Any]] = []
        for code, snap in feats.items():
            if code in existing_codes:
                continue
            sp = all_spots.get(code) or {}
            nm = str(sp.get("名称") or code)
            sec = sector_map.get(code, "未知板块")
            mv = float(sp.get("流通市值_亿") or 0) or None
            hc = strategies.evaluate_premarket_candidate(
                feat=snap, code=code, name=nm, sector=sec, cfg=c,
                circ_mv_yi=mv, news_titles=None,
                regime_state="PASS", fading_sectors=fading_set,
            )
            if not hc:
                continue
            peers = [x for x in sector_peers.get(sec, []) if x["code"] != code]
            peers.sort(key=lambda x: (x["lu_10d"], x["amt_yi"], x["chg"]), reverse=True)
            hc["anchors"] = [{"code": x["code"], "name": x["name"], "lu_10d": x["lu_10d"]} for x in peers[:2]]
            hc["status"] = "REGIME_HOLD"
            hc["quant_rationale"] = f"[门禁保护·仅观察不开仓({reg['state']})] " + hc["quant_rationale"]
            hold_cands.append(hc)
        hold_cands.sort(key=lambda x: x["quant_score"], reverse=True)
        candidates.extend(hold_cands[:6])

    candidates.sort(key=lambda x: x["quant_score"], reverse=True)
    by_s: dict[str, list[dict]] = defaultdict(list)
    for it in candidates:
        by_s[it["strategy"]].append(it)
    selected: list[dict[str, Any]] = []
    seen_codes: set[str] = set()
    for sk in ("B_anti_nuke", "A_deep_dip", "C_ma_swing", "D_cycle_rot"):
        for it in by_s.get(sk, [])[:6]:
            if it["code"] not in seen_codes:
                selected.append(it)
                seen_codes.add(it["code"])
    for it in candidates:
        if len(selected) >= 24:
            break
        if it["code"] not in seen_codes:
            selected.append(it)
            seen_codes.add(it["code"])
    selected.sort(key=lambda x: x["quant_score"], reverse=True)

    # 6. P0-4 修复：新闻硬排雷必须覆盖全部入池股票（len(selected)），彻底杜绝 13~24 名裸奔！
    if selected:
        with ThreadPoolExecutor(max_workers=min(8, len(selected))) as pool:
            fmap = {pool.submit(market_data.fetch_recent_news, it["code"], 48, 5): it for it in selected}
            for fut in as_completed(fmap):
                it = fmap[fut]
                try:
                    it["news"] = fut.result() or []
                except Exception:
                    it["news"] = []

    clean_selected: list[dict[str, Any]] = []
    vetoed_by_news: list[str] = []
    for it in selected:
        titles = [n.get("title", "") for n in (it.get("news") or [])]
        news_vetoes = [
            v for v in strategies.check_hard_vetoes(feats[it["code"]], it["code"], it["name"], c, news_titles=titles)
            if v.startswith("新增硬利空")
        ]
        if news_vetoes:
            it["ai_score"] = 10.0
            it["ai_verdict"] = "REJECT"
            it["ai_reason"] = f"硬排雷自动拒绝：{news_vetoes[0]}"
            it["ai_risks"] = news_vetoes
            it["status"] = "REJECTED"
            vetoed_by_news.append(f"{it['code']}{it['name']}")
        clean_selected.append(it)

    # 7. AI 慢思考复核
    ai_status = "disabled"
    reviewable = [it for it in clean_selected if it.get("ai_verdict") != "REJECT"]
    if use_ai and c.get("ai_enabled", True) and reviewable:
        _, ai_status = ai_judge.review_candidates(reg, reviewable, c)
    else:
        for it in reviewable:
            it.setdefault("ai_score", -1.0)
            it.setdefault("ai_verdict", "PENDING")
            it.setdefault("ai_reason", "未启用AI复核，按量化弹性评分展示")

    # 观察池日期：盘中扫描用上一已收盘交易日，盘后扫描用当日
    wl_date = expected_prev if is_intraday else trade_date
    st.replace_watchlist(wl_date, clean_selected)
    st.set_meta("last_scan_info", {
        "date": wl_date,
        "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "scan_mode": "INTRADAY_PREV_CLOSE" if is_intraday else "POST_CLOSE",
        "scanned_spots": len(all_spots),
        "scanned_klines": len(klines),
        "skipped_stale_bars": skipped_stale_bars,
        "candidates": len(clean_selected),
        "vetoed_by_news": vetoed_by_news,
        "ai_status": ai_status,
        "elapsed_sec": round((datetime.now() - t0).total_seconds(), 2),
    })

    push_res = []
    if send_push:
        push_res = notify_cards.send_premarket_plan(c, st, reg, clean_selected)

    return {
        "date": wl_date,
        "data_ok": True,
        "regime": reg,
        "candidates": clean_selected,
        "scanned_spots": len(all_spots),
        "scanned_klines": len(klines),
        "vetoed_by_news": vetoed_by_news,
        "ai_status": ai_status,
        "elapsed_sec": round((datetime.now() - t0).total_seconds(), 2),
        "push_results": push_res,
    }


def build_oos_blindtest_cases(limit: int = 8) -> dict[str, Any]:
    """生成真样本外盲测题库（V2.2：完整排除36只训练集/报告股 + 沪深分基准 + 跨月分散采样）。"""
    cache_path = settings.DATA_DIR / "swing_blindtest_oos.json"
    if cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if cached.get("version") == "V2.2" and len(cached.get("cases") or []) >= 6:
                return cached
        except Exception:
            pass

    data_dir = settings.QLIB_V4_DIR
    if not data_dir.exists():
        return {"version": "V2.2", "cases": [], "note": "缺少 qlib_csv_v4 历史数据"}

    bm_sh = {}
    bm_sz = {}
    sh_fp = data_dir / "sh000001.csv"
    if sh_fp.exists():
        bm_sh = indicators.prepare_benchmark_map(pd.read_csv(sh_fp, usecols=["date", "open", "high", "low", "close", "volume"]))
    sz_df = market_data.load_or_fetch_benchmark_kline("sz399107", bars=520)
    if sz_df is not None and not sz_df.empty:
        bm_sz = indicators.prepare_benchmark_map(sz_df)
    else:
        csi_fp = data_dir / "sh000905.csv"
        bm_sz = indicators.prepare_benchmark_map(pd.read_csv(csi_fp, usecols=["date", "open", "high", "low", "close", "volume"])) if csi_fp.exists() else bm_sh

    sector_map = settings.load_sector_map()
    cases: list[dict[str, Any]] = []
    seen_buckets: dict[str, int] = defaultdict(int)
    used_months: set[str] = set()
    files = sorted(f for f in data_dir.glob("*.csv") if settings.is_main_board(f.stem))
    # 交错采样沪市(6xx)与深市(0xx)，避免全挤在 600xxx
    sh_files = [f for f in files if settings.clean_code(f.stem).startswith("6")]
    sz_files = [f for f in files if not settings.clean_code(f.stem).startswith("6")]
    interleaved = []
    step_s = max(1, len(sh_files) // 130)
    step_z = max(1, len(sz_files) // 130)
    for a, b in zip(sh_files[::step_s], sz_files[::step_z]):
        interleaved.extend([a, b])

    for fp in interleaved:
        code = settings.clean_code(fp.stem)
        if code in _TRAIN_CODES_EXCLUDED:
            continue
        sec = sector_map.get(code, "未知板块")
        if any(k in sec for k in ("量子", "网安", "软件", "通信")):
            continue
        try:
            df = pd.read_csv(fp, usecols=["date", "open", "high", "low", "close", "volume"])
        except Exception:
            continue
        df = df[(df["date"] >= "2025-10-01") & (df["date"] <= "2026-09-30")].reset_index(drop=True)
        if len(df) < 80:
            continue
        bm = bm_sh if code.startswith("6") else bm_sz
        ind = indicators.compute_daily_indicators(df, bench_map=bm)
        rows = ind.to_dict("records")

        for i in range(60, len(rows) - 3):
            dt = str(rows[i]["date"])
            if not ("2026-01-15" <= dt <= "2026-09-20"):
                continue
            ym = dt[:7]
            if ym in used_months and len(used_months) < 7:
                continue
            r = rows[i]
            nxt = rows[i + 1]
            t2 = rows[i + 2]
            if float(r.get("ma5_amount_yi") or 0) < 5.0 or float(r.get("volume") or 0) <= 0:
                continue
            b_row = bm.get(dt) or {}
            b_above = bool((b_row.get("close") or 0) >= (b_row.get("ma20") or 0))
            mkt_env = "多头活跃(PASS)" if b_above else "弱势破均线(REDUCE/BEAR)"

            bucket = ""
            expected_action = ""
            if r.get("is_ld") and float(r.get("vol_ratio") or 0) >= 1.8 and seen_buckets["trap_dump"] < 2:
                bucket = "trap_dump"
                expected_action = "REJECT（放量跌停派发，禁止抄底）"
            elif (not b_above) and float(r.get("chg") or 0) <= -0.04 and int(r.get("lu_10d") or 0) >= 2 and seen_buckets["bear_restraint"] < 2:
                bucket = "bear_restraint"
                expected_action = "WAIT/空仓（指数破MA20弱势阴跌期，管住手）"
            elif b_above and int(r.get("lu_10d") or 0) >= 2 and (not r.get("is_lu")) and -0.05 <= float(r.get("chg") or 0) <= 0.02 and float(r.get("vol_ratio") or 9) <= 0.95 and seen_buckets["core_pullback"] < 2:
                bucket = "core_pullback"
                expected_action = "PASS（核心缩量整理，次日深水-4%~-8.5%低吸）"
            elif b_above and bool(r.get("ma_bull")) and bool(r.get("macd_above_zero_shrinking")) and float(r.get("vol_ratio") or 9) <= 0.90 and seen_buckets["ma_swing"] < 2:
                bucket = "ma_swing"
                expected_action = "PASS（多头均线+MACD水上缩绿柱，执行5日波段）"

            if not bucket:
                continue
            seen_buckets[bucket] += 1
            used_months.add(ym)
            c0 = float(r["close"])
            c1 = float(nxt["close"])
            c2 = float(t2["close"])
            o1, lo1, hi1 = float(nxt["open"]), float(nxt["low"]), float(nxt["high"])
            cases.append({
                "id": f"OOS-{len(cases)+1:02d}",
                "masked_name": f"脱敏主板标的 #{len(cases)+1:02d}（{sec}）",
                "bucket": bucket,
                "market_env": mkt_env,
                "prompt_facts": {
                    "prev_chg_pct": round(float(r["chg"]) * 100.0, 2),
                    "lu_10d": int(r["lu_10d"]),
                    "vol_ratio": round(float(r["vol_ratio"]), 2) if pd.notna(r["vol_ratio"]) else None,
                    "dev_10d_pct": round(float(r["dev_10d"]) * 100.0, 1) if pd.notna(r["dev_10d"]) else None,
                    "overhead_pct": round(float(r["overhead_supply_pct"]) * 100.0, 1) if pd.notna(r["overhead_supply_pct"]) else None,
                    "ma5_amount_yi": round(float(r["ma5_amount_yi"]), 1),
                    "ma_bull": bool(r["ma_bull"]),
                    "macd_shrink": bool(r["macd_above_zero_shrinking"]),
                    "is_one_word_ld": bool(r["is_one_word_ld"]),
                },
                "v2_model_answer": expected_action,
                "reveal_truth": {
                    "real_code": code,
                    "real_date": dt,
                    "next_day_open_pct": round((o1 / c0 - 1.0) * 100.0, 2),
                    "next_day_low_pct": round((lo1 / c0 - 1.0) * 100.0, 2),
                    "next_day_high_pct": round((hi1 / c0 - 1.0) * 100.0, 2),
                    "next_day_close_pct": round((c1 / c0 - 1.0) * 100.0, 2),
                    "t2_from_t1_close_pct": round((c2 / c1 - 1.0) * 100.0, 2),
                },
            })
            break
        if len(cases) >= limit:
            break

    result = {
        "version": "V2.2",
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "note": "真样本外盲测（2026-01~2026-09 跨月沪深主板，彻底排除36只训练集与报告标的），检验放量派发排雷、熊市空仓忍耐与多头核心识别",
        "cases": cases,
    }
    try:
        cache_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass
    return result

################################################################################
# FILE 14/16: quant_orchestrator/swing/engine.py (628 lines)
################################################################################

"""QUANT·SWING V2.2 实时操盘守护引擎（P0/P1/P2 全量修补版）。

V2.2 审计修补：
  - P0-5：跨日 / 跨午休自动清空 tick_buffers，且非交易时段(evaluate_rules=False)严禁写入 tick_buffers；
  - P0-6：Fail-Closed 周期兜底（缺失 regime 默认 FREEZE 而非 PASS）+ 校验观察池过期（wl_date < prev_trade_day 时禁止发 BUY）；
  - P1：AI 盘中快核与 QQ/飞书推送全面丢进独立线程池异步执行，绝不阻塞主轮询线程拖延持仓 HARD_STOP 止损提醒；
  - P2：自动盘后扫描仅在成功后置位 + 启动时读取 last_scan_info 防重启重复发邮；open_manual_position 补 NaN/可用现金/单票硬上限校验；_bump() 全部放进锁内；update_settings 支持显式 clear_fields 清空通道。
"""
# [merged-to-top] from __future__ import annotations

import json
import math
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

from ..log import get_logger
from ..watch import costs
from . import ai_judge, backtest, exit_rules, market_data, notify_cards, rules, scanner, settings, storage

logger = get_logger(__name__)


class SwingEngine:
    def __init__(
        self,
        cfg: dict | None = None,
        store: storage.SwingStore | None = None,
        config_path: Path | None = None,
    ):
        self._lock = threading.RLock()
        self.config_path = config_path or settings.SWING_CONFIG_PATH
        self.cfg = cfg or settings.load(self.config_path)
        self.store = store or storage.SwingStore()
        self.live_spots: dict[str, dict[str, Any]] = {}
        self.indices: dict[str, dict[str, Any]] = {}
        self.bank_chg: float = 0.0
        self.tick_buffers: dict[str, deque] = {}
        self._tick_date: str = ""
        self._tick_session: str = ""
        self.scanning: bool = False
        self.backtesting: bool = False
        self.watchlist_stale: bool = False
        self.last_poll_at: str = ""
        self.last_error: str = ""
        self._stop_evt = threading.Event()
        self._thread: threading.Thread | None = None
        # P2：启动时读取当日是否已扫，防止 16:00 重启后重复全量扫描并重复推邮件
        last_scan = self.store.get_meta("last_scan_info") or {}
        self._auto_scanned_date: str = str(last_scan.get("date") or "") if last_scan.get("scan_mode") == "POST_CLOSE" else ""
        self._last_auto_scan_try_ts: float = 0.0
        self._state_version: int = 1
        self._backtest_cache: dict[str, Any] | None = self._load_backtest_cache()
        self._async_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="swing-async")

    def _load_backtest_cache(self) -> dict[str, Any] | None:
        if settings.SWING_BACKTEST_CACHE.exists():
            try:
                return json.loads(settings.SWING_BACKTEST_CACHE.read_text(encoding="utf-8"))
            except Exception:
                return None
        return None

    def _bump(self) -> None:
        with self._lock:
            self._state_version += 1

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_evt.clear()
        self._thread = threading.Thread(target=self._loop, name="swing-engine", daemon=True)
        self._thread.start()
        logger.info("QUANT·SWING V2.2 引擎后台轮询已启动")

    def stop(self) -> None:
        self._stop_evt.set()
        if self._thread:
            self._thread.join(timeout=3.0)
        try:
            self._async_pool.shutdown(wait=False)
        except Exception:
            pass

    def _loop(self) -> None:
        try:
            self.poll_once(evaluate_rules=False)
        except Exception as exc:
            logger.debug("首次同步异常: %s", exc)

        last_idx_ts = 0.0
        while not self._stop_evt.is_set():
            poll_sec = max(2.0, float(self.cfg.get("poll_sec", 3.0)))
            now = datetime.now()
            phase = market_data.current_market_phase(now)
            today = now.strftime("%Y-%m-%d")
            hhmm = now.strftime("%H:%M")

            try:
                if phase in ("集合竞价", "早盘交易", "午盘交易"):
                    self.poll_once(evaluate_rules=True, now=now)
                    if time.monotonic() - last_idx_ts >= 15.0:
                        self._refresh_indices()
                        last_idx_ts = time.monotonic()
                else:
                    if time.monotonic() - last_idx_ts >= 45.0:
                        self._refresh_indices()
                        self.poll_once(evaluate_rules=False, now=now)
                        last_idx_ts = time.monotonic()

                # P2：盘后自动扫描仅在扫描成功后置位 _auto_scanned_date，失败间隔 10 分钟可重试
                auto_hhmm = str(self.cfg.get("auto_scan_after_close") or "15:35")
                if (
                    phase == "已收盘"
                    and hhmm >= auto_hhmm
                    and self._auto_scanned_date != today
                    and not self.scanning
                    and (time.monotonic() - self._last_auto_scan_try_ts) >= 600.0
                ):
                    self._last_auto_scan_try_ts = time.monotonic()
                    self.trigger_scan_async(
                        use_ai=bool(self.cfg.get("ai_enabled", True)),
                        send_push=True,
                        mark_auto_date=today,
                    )
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {str(exc)[:80]}"
                logger.warning("SWING 轮询异常: %s", self.last_error)

            self._stop_evt.wait(poll_sec if phase in ("集合竞价", "早盘交易", "午盘交易") else 5.0)

    def _refresh_indices(self) -> None:
        idx, bank = market_data.fetch_indices_and_banks()
        if idx:
            with self._lock:
                self.indices = idx
                self.bank_chg = bank
                self._state_version += 1

    def _reset_ticks_if_session_changed(self, today: str, hhmm: str) -> None:
        """P0-5：跨交易日或跨午休（早盘→午盘）清空 tick_buffers，杜绝旧日跌停/内外盘污染。"""
        sess = "AM" if hhmm < "12:00" else "PM"
        if self._tick_date != today or self._tick_session != sess:
            self.tick_buffers.clear()
            self._tick_date = today
            self._tick_session = sess

    def _record_tick(self, code: str, spot: dict[str, Any]) -> list[dict[str, float]]:
        buf = self.tick_buffers.setdefault(code, deque(maxlen=50))
        entry = {
            "ts": time.monotonic(),
            "px": float(spot.get("最新价") or 0),
            "out_vol": float(spot.get("外盘_手") or 0),
            "in_vol": float(spot.get("内盘_手") or 0),
            "ask1_vol": float(spot.get("卖一量") or 0),
        }
        buf.append(entry)
        return list(buf)

    def _dispatch_buy_async(
        self,
        sid: int,
        sig: dict[str, Any],
        item: dict[str, Any],
        reg: dict[str, Any],
    ) -> None:
        """P1：在独立线程池执行盘中 AI 快核与推送，绝不阻塞 3 秒主监控循环。"""
        try:
            ai_rev = ai_judge.review_intraday_signal(sig, item, reg, self.cfg)
            new_state = "ABORTED" if ai_rev["action"] == "ABORT" else "PENDING"
            self.store.update_signal_ai(sid, ai_rev["action"], ai_rev["score"], ai_rev["note"], new_state)
            sig_copy = {**sig, "ai_action": ai_rev["action"], "ai_score": ai_rev["score"], "ai_note": ai_rev["note"]}
            if ai_rev["action"] != "ABORT":
                notify_cards.send_entry_signal(self.cfg, self.store, sig_copy)
            self._bump()
        except Exception as exc:
            logger.warning("异步买点复核/推送异常: %s", exc)

    def _dispatch_exit_push_async(self, al: dict[str, Any]) -> None:
        try:
            notify_cards.send_exit_alert(self.cfg, self.store, al)
            self._bump()
        except Exception as exc:
            logger.warning("异步出场推送异常: %s", exc)

    def poll_once(self, evaluate_rules: bool = True, now: datetime | None = None) -> None:
        """同步快照，并在交易时段运行 0 延迟出场风控与入场规则（Fail-Closed + 异步推送）。"""
        wl_date, watchlist = self.store.get_watchlist()
        open_pos = self.store.list_positions(state="OPEN")
        # P0-6 Fail-Closed：库内无周期记录时默认 FREEZE，绝不默认 PASS！
        reg = self.store.latest_regime() or {"state": "FREEZE", "date": ""}

        codes: set[str] = set()
        for it in watchlist:
            codes.add(it["code"])
            for a in (it.get("anchors") or []):
                if a.get("code"):
                    codes.add(str(a["code"]))
        for pos in open_pos:
            codes.add(pos["code"])

        cur_dt = now or datetime.now()
        today = cur_dt.strftime("%Y-%m-%d")
        hhmm = cur_dt.strftime("%H:%M")

        # P0-6：校验观察池时效（昨日收盘前未成功扫描 → 标记过期，禁止发新 BUY 信号！）
        expected_wl = market_data.prev_trade_day(today)
        stale = (not wl_date) or (wl_date < expected_wl)

        if not codes:
            with self._lock:
                self.watchlist_stale = stale
                self.last_poll_at = cur_dt.strftime("%H:%M:%S")
            return

        spots = market_data.fetch_spots(sorted(codes), batch_size=80, workers=4)
        if not spots:
            return

        with self._lock:
            self.watchlist_stale = stale
            self.live_spots.update(spots)
            self.last_poll_at = cur_dt.strftime("%H:%M:%S")
            self.last_error = ""
            # P0-5：仅交易时段写入 tick_buffers，且跨日/跨午休强制清零
            if evaluate_rules:
                self._reset_ticks_if_session_changed(today, hhmm)
                for c, sp in spots.items():
                    self._record_tick(c, sp)
            self._state_version += 1

        if not evaluate_rules:
            return

        # 1. 出场风控永远最高优先级（不受观察池过期影响，推送异步化绝不卡顿）
        for pos in open_pos:
            sp = self.live_spots.get(pos["code"])
            if not sp:
                continue
            ticks = list(self.tick_buffers.get(pos["code"]) or [])
            alerts = exit_rules.evaluate_position_exit(pos, sp, ticks, today, hhmm, self.cfg)
            for al in alerts:
                self.store.mark_position_alert(pos["id"], al["alert_key"])
                self.store.add_signal({
                    "date": today,
                    "time": cur_dt.strftime("%H:%M:%S"),
                    "code": al["code"],
                    "name": al["name"],
                    "sector": al["sector"],
                    "strategy": al["strategy"],
                    "direction": al["direction"],
                    "trigger_reason": f"[{al['action_ratio']}] {al['trigger_reason']}",
                    "trigger_px": al["trigger_px"],
                    "trigger_chg": al["trigger_chg"],
                    "vwap": al["vwap"],
                    "weibi": al["weibi"],
                    "active_buy_ratio": al["active_buy_ratio"],
                    "seal_decay_rate": al["seal_decay_rate"],
                    "anchor_status": f"持仓T+{al['hold_days']} | 浮盈{al['pnl_pct']:+.2f}%",
                    "state": "PENDING",
                })
                self._async_pool.submit(self._dispatch_exit_push_async, al)
                self._bump()

        # 2. 盘中入场评估：观察池过期时 Fail-Closed 禁止一切新开仓信号！
        if stale:
            return

        for it in watchlist:
            if it.get("status") != "ACTIVE" or it.get("ai_verdict") == "REJECT":
                continue
            sp = self.live_spots.get(it["code"])
            if not sp:
                continue
            ticks = list(self.tick_buffers.get(it["code"]) or [])
            sig = rules.evaluate_intraday_entry(
                item=it, spot=sp, ticks=ticks, live_spots=self.live_spots,
                open_positions=open_pos, regime_state=str(reg.get("state") or "FREEZE"),
                hhmm=hhmm, cfg=self.cfg,
            )
            if not sig:
                continue
            if self.store.has_recent_signal(today, sig["code"], sig["direction"]):
                continue
            sig["date"] = today
            sig["time"] = cur_dt.strftime("%H:%M:%S")

            if sig["direction"] == "BUY":
                sig["ai_action"] = "CHECKING"
                sig["ai_score"] = -1.0
                sig["ai_note"] = "AI异步快核中..."
                sig["state"] = "PENDING"
                sid = self.store.add_signal(sig)
                self._async_pool.submit(self._dispatch_buy_async, sid, sig, dict(it), dict(reg))
            else:
                sig["state"] = "INFO"
                self.store.add_signal(sig)
            self._bump()

    # ------------------------------------------------------------------ #
    # Async Scan & Backtest Triggers
    # ------------------------------------------------------------------ #
    def trigger_scan_async(
        self,
        use_ai: bool = True,
        send_push: bool = False,
        mark_auto_date: str = "",
    ) -> bool:
        with self._lock:
            if self.scanning:
                return False
            self.scanning = True
            self._state_version += 1

        def _worker():
            try:
                res = scanner.run_daily_scan(cfg=self.cfg, store=self.store, use_ai=use_ai, send_push=send_push)
                if res.get("data_ok", True):
                    if mark_auto_date:
                        self._auto_scanned_date = mark_auto_date
                    logger.info(
                        "SWING 扫描完成：%s 周期=%s 候选=%d AI=%s (%.1fs)",
                        res["date"], res["regime"]["state"], len(res["candidates"]), res["ai_status"], res["elapsed_sec"],
                    )
                    self.poll_once(evaluate_rules=False)
                else:
                    self.last_error = res["regime"].get("summary", "扫描数据异常")
            except Exception as exc:
                self.last_error = f"扫描失败: {type(exc).__name__}: {str(exc)[:80]}"
                logger.exception("SWING 扫描异常")
            finally:
                with self._lock:
                    self.scanning = False
                    self._state_version += 1

        threading.Thread(target=_worker, name="swing-scan", daemon=True).start()
        return True

    def trigger_backtest_async(self) -> bool:
        with self._lock:
            if self.backtesting:
                return False
            self.backtesting = True
            self._state_version += 1

        def _worker():
            try:
                rep = backtest.run_full_backtest(cfg=self.cfg, save_cache=True)
                with self._lock:
                    self._backtest_cache = rep
            except Exception as exc:
                self.last_error = f"回测失败: {type(exc).__name__}: {str(exc)[:80]}"
                logger.exception("SWING 回测异常")
            finally:
                with self._lock:
                    self.backtesting = False
                    self._state_version += 1

        threading.Thread(target=_worker, name="swing-bt", daemon=True).start()
        return True

    # ------------------------------------------------------------------ #
    # Manual Ledger Actions (真实 watch.costs 扣费 + P2 资金与硬上限校验)
    # ------------------------------------------------------------------ #
    def open_manual_position(self, req: dict[str, Any]) -> dict[str, Any]:
        code = settings.clean_code(req.get("code", ""))
        if not code:
            raise ValueError("缺少股票代码")
        try:
            entry_px = float(req.get("entry_px") or 0)
            shares = int(req.get("shares") or 0)
        except (TypeError, ValueError):
            raise ValueError("成交价与股数必须为有效数字")
        if (not math.isfinite(entry_px)) or entry_px <= 0 or shares <= 0 or shares % 100 != 0:
            raise ValueError("成交价必须为有限正数且股数必须为100的整数倍")

        open_pos = self.store.list_positions(state="OPEN")
        if len(open_pos) >= int(self.cfg.get("max_positions", 3)):
            raise ValueError(f"已达最大持仓数上限({self.cfg.get('max_positions', 3)}只)，请先了结旧仓")

        cap = float(self.cfg.get("account_capital", 200_000.0))
        used_cost = sum(float(x.get("entry_px", 0)) * int(x.get("remaining_shares", 0)) for x in open_pos)
        order_amt = entry_px * shares
        avail_cash = max(0.0, cap - used_cost)
        hard_pct = float(self.cfg.get("hard_max_single_pos_pct", 0.40))
        if not req.get("ignore_capital_guard"):
            if order_amt > cap * hard_pct * 1.02:
                raise ValueError(f"单笔金额¥{order_amt:,.0f}超过单票硬上限{hard_pct*100:.0f}%(¥{cap*hard_pct:,.0f})")
            if order_amt > avail_cash * 1.01:
                raise ValueError(f"单笔金额¥{order_amt:,.0f}超过当前可用现金¥{avail_cash:,.0f}")

        _, wl = self.store.get_watchlist()
        wl_map = {x["code"]: x for x in wl}
        w = wl_map.get(code) or {}
        sp = self.live_spots.get(code) or {}
        strat = str(req.get("strategy") or w.get("strategy") or "A_deep_dip")
        p = self.cfg.get("params") or {}
        sl_pct = float(w.get("sl_pct") or (p.get("c_sl_pct", -0.070) if strat == "C_ma_swing" else p.get("hard_stop_loss", -0.055)))
        tp_pct = float(w.get("tp_pct") or (p.get("c_tp_pct", 0.100) if strat == "C_ma_swing" else p.get("take_profit_target", 0.075)))

        sector = str(req.get("sector") or w.get("sector") or settings.load_sector_map().get(code, "未知板块"))
        if sector and sector != "未知板块":
            same_sec = sum(1 for x in open_pos if x.get("sector") == sector)
            if same_sec >= int(self.cfg.get("max_same_sector_pos", 2)):
                raise ValueError(f"同板块({sector})已持仓{same_sec}只，触及集中度红线")

        now = datetime.now()
        pid = self.store.open_position({
            "code": code,
            "name": str(req.get("name") or w.get("name") or sp.get("名称") or code),
            "sector": sector,
            "strategy": strat,
            "entry_date": str(req.get("entry_date") or now.strftime("%Y-%m-%d")),
            "entry_time": str(req.get("entry_time") or now.strftime("%H:%M:%S")),
            "entry_px": round(entry_px, 3),
            "shares": shares,
            "key_resistance": float(req.get("key_resistance") or w.get("key_resistance") or round(entry_px * 1.08, 2)),
            "t1_key_level": float(req.get("t1_key_level") or w.get("t1_key_level") or round(entry_px * 0.99, 2)),
            "stop_loss_px": float(req.get("stop_loss_px") or round(entry_px * (1.0 + sl_pct), 2)),
            "take_profit_px": float(req.get("take_profit_px") or round(entry_px * (1.0 + tp_pct), 2)),
            "max_hold_days": int(req.get("max_hold_days") or w.get("max_hold_days") or (5 if strat == "C_ma_swing" else 1)),
            "is_defensive": bool(req.get("is_defensive", w.get("is_defensive", False))),
            "anchors": w.get("anchors") or [],
            "ma10": w.get("ma10"),
            "ma20": w.get("ma20"),
            "notes": str(req.get("notes") or ""),
        })
        if req.get("signal_id"):
            self.store.update_signal_state(int(req["signal_id"]), "FOLLOWED")
        self._bump()
        return self.store.get_position(pid) or {}

    def close_manual_position(self, pid: int, req: dict[str, Any]) -> dict[str, Any]:
        pos = self.store.get_position(pid)
        if not pos or pos["state"] != "OPEN":
            raise ValueError("持仓不存在或已平仓")
        try:
            exit_px = float(req.get("exit_px") or 0)
            rem = int(pos["remaining_shares"])
            sell_shares = int(req.get("shares") or rem)
        except (TypeError, ValueError):
            raise ValueError("卖出价与股数必须为有效数字")
        if (not math.isfinite(exit_px)) or exit_px <= 0 or sell_shares <= 0 or sell_shares > rem:
            raise ValueError(f"卖出价须为有限正数且股数须在 1~{rem} 之间")

        # 严格调用 watch.costs（已核实 commission/transfer 为双边各最低5元、stamp 为卖出单边）
        entry_px = float(pos["entry_px"])
        buy_notional = entry_px * sell_shares
        sell_notional = exit_px * sell_shares
        buy_fb = costs.fee_breakdown(self.cfg, price=entry_px, shares=sell_shares, slippage=0.0, code=pos["code"])
        sell_fb = costs.fee_breakdown(self.cfg, price=exit_px, shares=sell_shares, slippage=0.0, code=pos["code"])
        comm_yuan = round(float(buy_fb["commission_yuan"]) / 2.0 + float(sell_fb["commission_yuan"]) / 2.0, 2)
        stamp_yuan = round(float(sell_fb["stamp_yuan"]), 2)
        transfer_yuan = round(float(buy_fb["transfer_yuan"]) / 2.0 + float(sell_fb["transfer_yuan"]) / 2.0, 2)
        total_fee = round(comm_yuan + stamp_yuan + transfer_yuan, 2)
        fee_info = {
            "buy_notional": round(buy_notional, 2),
            "sell_notional": round(sell_notional, 2),
            "commission_yuan": comm_yuan,
            "stamp_yuan": stamp_yuan,
            "transfer_yuan": transfer_yuan,
            "total_yuan": total_fee,
            "total_pct": round(total_fee / buy_notional, 6) if buy_notional > 0 else 0.0,
        }
        gross_yuan = sell_notional - buy_notional
        net_yuan = gross_yuan - total_fee
        net_pct = (net_yuan / buy_notional * 100.0) if buy_notional > 0 else 0.0

        now = datetime.now()
        updated = self.store.close_or_reduce_position(
            pid=pid,
            sell_shares=sell_shares,
            exit_px=round(exit_px, 3),
            exit_date=str(req.get("exit_date") or now.strftime("%Y-%m-%d")),
            exit_time=str(req.get("exit_time") or now.strftime("%H:%M:%S")),
            exit_reason=str(req.get("exit_reason") or "手动兑现"),
            net_yuan_delta=net_yuan,
            net_pct=net_pct,
        )
        self._bump()
        return {"position": updated, "fee_breakdown": fee_info, "net_yuan_delta": round(net_yuan, 2)}

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            cur = settings.load(self.config_path) if self.config_path.exists() else dict(self.cfg)
            patch_copy = json.loads(json.dumps(patch))
            clear_fields = set(patch_copy.pop("clear_push_fields", None) or [])
            if isinstance(patch_copy.get("push"), dict):
                p_in = patch_copy["push"]
                for sk in ("email_auth_code", "feishu_webhook", "wecom_webhook", "serverchan_key"):
                    if sk in clear_fields:
                        p_in[sk] = ""
                        continue
                    v = p_in.get(sk)
                    if v is None or str(v).startswith("***") or str(v) == "":
                        p_in.pop(sk, None)
            elif clear_fields:
                patch_copy["push"] = {sk: "" for sk in clear_fields if sk in ("email_auth_code", "feishu_webhook", "wecom_webhook", "serverchan_key")}

            merged = settings._deep_merge(cur, patch_copy)
            settings.save(merged, path=self.config_path)
            self.cfg = merged
            self._state_version += 1
            return settings.redacted_view(self.cfg)

    # ------------------------------------------------------------------ #
    # Frontend State Payload
    # ------------------------------------------------------------------ #
    def payload(self) -> dict[str, Any]:
        wl_date, watchlist = self.store.get_watchlist()
        open_pos = self.store.list_positions(state="OPEN")
        closed_pos = self.store.list_positions(state="CLOSED", limit=40)
        signals = self.store.list_signals(limit=50)
        reg = self.store.latest_regime()
        today = datetime.now().strftime("%Y-%m-%d")

        with self._lock:
            spots_snap = dict(self.live_spots)
            idx_snap = dict(self.indices)
            bank_snap = self.bank_chg
            tick_lens = {k: len(v) for k, v in self.tick_buffers.items()}
            ticks_copy = {k: list(v) for k, v in self.tick_buffers.items()}
            ver = self._state_version
            stale = self.watchlist_stale

        enriched_wl = []
        for it in watchlist:
            sp = spots_snap.get(it["code"])
            item = dict(it)
            if sp and sp.get("最新价"):
                micro = rules.compute_microstructure(ticks_copy.get(it["code"]) or [], sp, cfg=self.cfg)
                _, anch_txt = rules.evaluate_anchor_resonance(it.get("anchors") or [], spots_snap)
                item["live"] = {
                    "price": micro["px"],
                    "chg": round(micro["chg"] * 100.0, 2),
                    "vwap": micro["vwap"],
                    "active_buy_ratio": round(micro["active_buy_ratio"] * 100.0, 1),
                    "seal_decay_rate": round(micro["seal_decay_rate"] * 100.0, 1),
                    "anchor_status": anch_txt,
                    "tick_samples": tick_lens.get(it["code"], 0),
                }
            else:
                item["live"] = None
            enriched_wl.append(item)

        enriched_open = []
        total_mkt_val = 0.0
        total_unrealized = 0.0
        for pos in open_pos:
            p_copy = dict(pos)
            sp = spots_snap.get(pos["code"])
            epx = float(pos["entry_px"])
            sh = int(pos["remaining_shares"])
            cur_px = float(sp["最新价"]) if (sp and sp.get("最新价")) else epx
            mkt_v = cur_px * sh
            unr = (cur_px - epx) * sh
            total_mkt_val += mkt_v
            total_unrealized += unr
            p_copy["live_px"] = round(cur_px, 2)
            p_copy["live_chg"] = round(float(sp.get("涨跌幅") or 0), 2) if sp else 0.0
            p_copy["unrealized_yuan"] = round(unr, 2)
            p_copy["unrealized_pct"] = round((cur_px / epx - 1.0) * 100.0, 2) if epx > 0 else 0.0
            p_copy["hold_days"] = exit_rules.count_hold_trade_days(pos["entry_date"], today)
            enriched_open.append(p_copy)

        cap = float(self.cfg.get("account_capital", 200_000.0))
        cost_used = sum(float(p["entry_px"]) * int(p["remaining_shares"]) for p in open_pos)
        return {
            "version": ver,
            "now": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "phase": market_data.current_market_phase(),
            "last_poll_at": self.last_poll_at,
            "scanning": self.scanning,
            "backtesting": self.backtesting,
            "watchlist_stale": stale,
            "last_error": self.last_error,
            "last_scan_info": self.store.get_meta("last_scan_info"),
            "account": {
                "capital": cap,
                "used_cost": round(cost_used, 2),
                "market_value": round(total_mkt_val, 2),
                "cash_avail": round(max(0.0, cap - cost_used), 2),
                "position_pct": round((cost_used / cap * 100.0) if cap > 0 else 0.0, 1),
                "unrealized_yuan": round(total_unrealized, 2),
                "max_positions": int(self.cfg.get("max_positions", 3)),
                "open_count": len(enriched_open),
            },
            "indices": idx_snap,
            "bank_chg": bank_snap,
            "regime": reg,
            "watchlist_date": wl_date,
            "watchlist": enriched_wl,
            "positions_open": enriched_open,
            "positions_closed": closed_pos,
            "signals": signals,
            "journal": self.store.journal_summary(),
            "pushes": self.store.recent_pushes(25),
            "backtest_summary": self._compact_backtest_summary(),
            "config": settings.redacted_view(self.cfg),
        }

    def _compact_backtest_summary(self) -> dict[str, Any] | None:
        bt = self._backtest_cache
        if not bt:
            return None
        return {
            "version": bt.get("version"),
            "generated_at": bt.get("generated_at"),
            "universe_stocks": bt.get("universe_stocks"),
            "cost_model": bt.get("cost_model"),
            "IS_signal_limit": (bt.get("IS") or {}).get("signal_level_limit"),
            "IS_portfolio_limit": {
                k: v for k, v in ((bt.get("IS") or {}).get("portfolio_limit") or {}).items()
                if k != "equity_curve"
            },
            "OOS_signal_limit": (bt.get("OOS") or {}).get("signal_level_limit"),
            "OOS_portfolio_limit": {
                k: v for k, v in ((bt.get("OOS") or {}).get("portfolio_limit") or {}).items()
                if k != "equity_curve"
            },
        }

################################################################################
# FILE 15/16: quant_orchestrator/swing/server.py (165 lines)
################################################################################

"""QUANT·SWING V2 独立 Web 工作台后端（FastAPI + SSE，默认端口 :8766）。

与现有 :8765 做T工作台彻底物理隔离，不共用任何数据库、配置文件或路由。
"""
# [merged-to-top] from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import engine as engine_mod, notify_cards, scanner, settings

STATIC_DIR = Path(__file__).resolve().parent / "static"


def create_app(eng: engine_mod.SwingEngine | None = None, start_daemon: bool = True) -> FastAPI:
    swing_eng = eng or engine_mod.SwingEngine()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if start_daemon:
            swing_eng.start()
        try:
            yield
        finally:
            if start_daemon:
                swing_eng.stop()

    app = FastAPI(title="QUANT·SWING V2 AI选股与波段操盘工作台", version="2.0.0", lifespan=lifespan)
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.state.engine = swing_eng

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    def index():
        idx_file = STATIC_DIR / "index.html"
        if not idx_file.exists():
            return JSONResponse({"status": "ok", "msg": "static/index.html not found"})
        return FileResponse(str(idx_file), headers={"Cache-Control": "no-store"})

    @app.get("/api/health")
    def health():
        return {"ok": True, "service": "quant-swing-v2", "port": swing_eng.cfg.get("server_port", 8766)}

    @app.get("/api/state")
    def get_state():
        return swing_eng.payload()

    @app.get("/api/stream")
    async def stream_state(request: Request):
        async def _gen():
            last_ver = -1
            while True:
                if await request.is_disconnected():
                    break
                cur_ver = swing_eng._state_version
                if cur_ver != last_ver:
                    last_ver = cur_ver
                    data = json.dumps(swing_eng.payload(), ensure_ascii=False)
                    yield f"data: {data}\n\n"
                else:
                    yield ": keepalive\n\n"
                await asyncio.sleep(2.5)

        return StreamingResponse(
            _gen(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/scan")
    def trigger_scan(body: dict[str, Any] = Body(default={})):
        use_ai = bool(body.get("use_ai", True))
        send_push = bool(body.get("send_push", False))
        started = swing_eng.trigger_scan_async(use_ai=use_ai, send_push=send_push)
        return {"ok": True, "started": started, "scanning": swing_eng.scanning}

    @app.post("/api/watchlist/{code}/status")
    def set_watchlist_status(code: str, body: dict[str, Any] = Body(...)):
        status = str(body.get("status") or "").upper()
        if status not in ("ACTIVE", "IGNORED", "PINNED"):
            raise HTTPException(400, "无效状态，仅支持 ACTIVE / IGNORED / PINNED")
        wl_date, _ = swing_eng.store.get_watchlist()
        if not wl_date:
            raise HTTPException(404, "暂无观察池记录")
        swing_eng.store.update_watchlist_status(wl_date, code, status)
        swing_eng._bump()
        return {"ok": True, "code": settings.clean_code(code), "status": status}

    @app.post("/api/positions/open")
    def open_position(body: dict[str, Any] = Body(...)):
        try:
            pos = swing_eng.open_manual_position(body)
            return {"ok": True, "position": pos}
        except ValueError as exc:
            raise HTTPException(400, str(exc))

    @app.post("/api/positions/{pid}/close")
    def close_position(pid: int, body: dict[str, Any] = Body(...)):
        try:
            res = swing_eng.close_manual_position(pid, body)
            return {"ok": True, **res}
        except ValueError as exc:
            raise HTTPException(400, str(exc))

    @app.patch("/api/positions/{pid}")
    def patch_position(pid: int, body: dict[str, Any] = Body(...)):
        pos = swing_eng.store.get_position(pid)
        if not pos:
            raise HTTPException(404, "持仓不存在")
        try:
            swing_eng.store.update_position_levels(pid, **body)
        except (ValueError, TypeError) as exc:
            raise HTTPException(400, f"非法参数: {exc}")
        swing_eng._bump()
        return {"ok": True, "position": swing_eng.store.get_position(pid)}

    @app.post("/api/signals/{sid}/dismiss")
    def dismiss_signal(sid: int):
        swing_eng.store.update_signal_state(sid, "DISMISSED")
        swing_eng._bump()
        return {"ok": True, "id": sid}

    @app.get("/api/backtest")
    def get_backtest():
        bt = swing_eng._load_backtest_cache()
        if bt is not None:
            swing_eng._backtest_cache = bt
        return {"ok": True, "backtesting": swing_eng.backtesting, "report": bt}

    @app.post("/api/backtest/run")
    def run_backtest_api():
        started = swing_eng.trigger_backtest_async()
        return {"ok": True, "started": started, "backtesting": swing_eng.backtesting}

    @app.get("/api/blindtest")
    def get_blindtest():
        return {"ok": True, "data": scanner.build_oos_blindtest_cases(limit=8)}

    @app.get("/api/settings")
    def get_settings():
        return {"ok": True, "config": settings.redacted_view(swing_eng.cfg)}

    @app.post("/api/settings")
    def post_settings(body: dict[str, Any] = Body(...)):
        updated = swing_eng.update_settings(body)
        return {"ok": True, "config": updated}

    @app.post("/api/push/test")
    def test_push(body: dict[str, Any] = Body(default={})):
        only = body.get("only")
        res = notify_cards.send_test_card(swing_eng.cfg, swing_eng.store, only=only)
        swing_eng._bump()
        return {"ok": any(r.get("ok") for r in res), "results": res}

    return app

################################################################################
# FILE 16/16: quant_orchestrator/swing/__main__.py (98 lines)
################################################################################

"""QUANT·SWING V2 独立 CLI 入口。

用法：
  py -3.12 -m quant_orchestrator.swing serve [--port 8766] [--host 127.0.0.1]
  py -3.12 -m quant_orchestrator.swing scan [--no-ai] [--push]
  py -3.12 -m quant_orchestrator.swing backtest
  py -3.12 -m quant_orchestrator.swing status
"""
# [merged-to-top] from __future__ import annotations

import argparse
import json
import sys

from . import backtest, scanner, settings, storage


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="quant_orchestrator.swing", description="QUANT·SWING V2 AI选股与波段操盘工作台")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_serve = sub.add_parser("serve", help="启动独立 :8766 Web 工作台与实时监控守护进程")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=None)

    p_scan = sub.add_parser("scan", help="立即执行一次全 A 主板盘前/盘后扫描与 AI 复核")
    p_scan.add_argument("--no-ai", action="store_true", help="仅跑量化初筛，不调用 AI 复核")
    p_scan.add_argument("--push", action="store_true", help="扫描完毕推送预案卡片")

    sub.add_parser("backtest", help="执行全 A 主板 IS/OOS 严格回测并更新报告缓存")
    sub.add_parser("status", help="查看当前观察池、持仓与周期状态摘要")

    args = parser.parse_args(argv)
    cfg = settings.load()

    if args.cmd == "serve":
        import uvicorn
        from .server import create_app

        port = int(args.port or cfg.get("server_port", 8766))
        app = create_app(start_daemon=True)
        print(f"QUANT·SWING V2 工作台启动于 http://{args.host}:{port}/", flush=True)
        uvicorn.run(app, host=args.host, port=port, log_level="warning")
        return 0

    if args.cmd == "scan":
        res = scanner.run_daily_scan(cfg=cfg, use_ai=not args.no_ai, send_push=args.push)
        out = {
            "date": res["date"],
            "regime": {k: v for k, v in res["regime"].items() if k != "lu_codes_today"},
            "scanned_spots": res["scanned_spots"],
            "scanned_klines": res["scanned_klines"],
            "candidates_count": len(res["candidates"]),
            "ai_status": res["ai_status"],
            "elapsed_sec": res["elapsed_sec"],
            "top_candidates": [
                {
                    "code": x["code"], "name": x["name"], "sector": x["sector"],
                    "strategy": x["strategy"], "quant_score": x["quant_score"],
                    "ai_score": x.get("ai_score"), "ai_verdict": x.get("ai_verdict"),
                    "target_zone": x.get("target_zone"), "ai_reason": x.get("ai_reason"),
                }
                for x in res["candidates"][:10]
            ],
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "backtest":
        rep = backtest.run_full_backtest(cfg=cfg, save_cache=True)
        print(json.dumps({
            "version": rep["version"],
            "universe_stocks": rep["universe_stocks"],
            "regime_distribution": rep["regime_distribution"],
            "IS_signal_limit": rep["IS"]["signal_level_limit"],
            "IS_portfolio_limit": {k: v for k, v in rep["IS"]["portfolio_limit"].items() if k != "equity_curve"},
            "OOS_signal_limit": rep["OOS"]["signal_level_limit"],
            "OOS_portfolio_limit": {k: v for k, v in rep["OOS"]["portfolio_limit"].items() if k != "equity_curve"},
        }, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "status":
        st = storage.SwingStore()
        wl_dt, wl = st.get_watchlist()
        print(json.dumps({
            "regime": st.latest_regime(),
            "watchlist_date": wl_dt,
            "watchlist_count": len(wl),
            "open_positions": st.list_positions("OPEN"),
            "journal": st.journal_summary(),
        }, ensure_ascii=False, indent=2))
        return 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
