"""独立配置管理（data/swing.json，V2 审计校准版）。

首次加载时若 data/swing.json 不存在，只读继承 data/ai_watch.json 中的
Magpie / 模型路由与 QQ 邮箱推送配置并落盘到独立的 data/swing.json；
全程绝不写回 data/ai_watch.json，确保与 :8765 做T工作台彻底隔离。
"""
from __future__ import annotations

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
    "lan_access_token": "",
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
    if w.get("lan_access_token"):
        out["lan_access_token"] = str(w["lan_access_token"])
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
    tok = str(out.get("lan_access_token") or "")
    out["lan_access_token_set"] = bool(tok)
    out["lan_access_token"] = ""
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
