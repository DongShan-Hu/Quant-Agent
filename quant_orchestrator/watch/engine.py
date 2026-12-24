"""盯盘引擎 + 日内状态机（每只票一个）。

    IDLE         空仓狙击态：每 15 秒用最新分时算三个算子；触发 → 后台唤醒 AI
    PENDING      AI 批准（>= 75 分）→ 推送卡片，等你在网页点「已成交」；3 分钟没确认 = 放弃，回 IDLE，绝不追高
    IN_POSITION  持仓待了结：每 3 秒看价格 —— 日内严守止盈/硬止损；14:52 未破硬止损的幸存单留仓跨日接回（次日止盈全天有效，09:40 后启用隔夜宽止损护栏，最多持有 2 个交易日）
    DONE_TODAY   今天的次数用完，收工

每次唤醒 AI（批准和 PASS）都记账；收盘后自动更新分时库、重新校准，并给当天每条批准的信号对账、推送日小结。
"""
from __future__ import annotations

import copy
import json
import math
import threading
import time
from collections import Counter
from concurrent.futures import Future, ThreadPoolExecutor, wait as wait_futures
from datetime import datetime, timedelta
from pathlib import Path
from urllib.error import URLError

import pandas as pd

from ..adapters.tencent_spot import fetch_intraday_minutes_once
from ..log import get_logger
from . import brain, costs, exit_rules, feed, history, indicators, journal, live_brain, live_journal, llm, notify, overnight, rules, settings
from .settings import hm, symbols_of

logger = get_logger(__name__)

# 自动切备告警：失败后按此节奏重试（秒），最多 7 次；页面常驻提示不受次数限制。
FAILOVER_NOTICE_RETRY_DELAYS = (0, 30, 120, 300, 600, 1800, 3600)
FAILOVER_NOTICE_MAX_ATTEMPTS = len(FAILOVER_NOTICE_RETRY_DELAYS)
FAILOVER_NOTICE_MAX_AGE_SEC = 24 * 3600
# 日小结失败后的自动重试节奏（秒）；成功一次后永久停止自动发送。
DAILY_DIGEST_RETRY_DELAYS = (60, 120, 300, 600, 900)
# D-038：收敛至 5 并发分批错峰，避免 10 线程瞬时齐射触发腾讯分时单 IP 限频
MINUTE_FETCH_WORKERS = 5
MINUTE_REQUEST_TIMEOUT_SEC = 2.5
MINUTE_BATCH_TIMEOUT_SEC = 12.0


def _num(v, ndigits: int = 4) -> float | None:
    """安全转为有限浮点数；NaN/Inf 一律转 None 避免污染 JSON。"""
    if v is None or pd.isna(v):
        return None
    f = float(v)
    return round(f, ndigits) if math.isfinite(f) else None


def _pct(v, ndigits: int = 3) -> float | None:
    """把小数比率转为百分数（0.0123 -> 1.23）。"""
    if v is None or pd.isna(v):
        return None
    f = float(v) * 100.0
    return round(f, ndigits) if math.isfinite(f) else None


def _time_phase(t_hm: int) -> str:
    """分时时段标记：pre(09:15-09:29 早盘竞价) / open(09:30 开盘撮合) / cont(盘中) / close(14:57-15:00 尾盘竞价)。"""
    if t_hm < 930:
        return "pre"
    if t_hm == 930:
        return "open"
    if t_hm >= 1457:
        return "close"
    return "cont"


def _default_shares(profile: dict | None) -> int | None:
    """读取标的默认做T股数（优先 t_volume_limit，回退 base_volume；未配置返回 None）。"""
    if not profile:
        return None
    val = int(profile.get("t_volume_limit") or profile.get("base_volume") or 0)
    return val if val > 0 else None


def _chart_points(a: pd.DataFrame, prev_close: float) -> list[dict]:
    """生成前端分时图序列：保留价格线并补齐涨跌幅%/偏离/指标/三锚对比与竞价时段标识。"""
    base = _num(prev_close, 6) or 0.0
    n = len(a)
    col = lambda name: a[name] if name in a else [None] * n
    up_s = a["close"].diff().fillna(0) >= 0
    out: list[dict] = []
    for t, c, v, vo, u, ma, chg, dev, pb, rsi, s3, lc, lpb, lvr, ec, es3, ic in zip(
        a["datetime"], a["close"], col("vwap"), col("volume"), up_s,
        col("ma20_5m"), col("chg"), col("dev"), col("pullback"), col("rsi"), col("speed3"),
        col("l_chg"), col("l_pullback"), col("l_vol_ratio3"), col("e_chg"), col("e_speed3"), col("i_chg"),
    ):
        ts = pd.Timestamp(t)
        cf = _num(c, 6)
        vf = _num(v, 6)
        chgf = _num(chg, 8)
        devf = _num(dev, 8)
        maf = _num(ma, 6)
        vc = None
        if chgf is not None and devf is not None and (1.0 + devf) != 0:
            vc = _pct((1.0 + chgf) / (1.0 + devf) - 1.0)
        elif vf is not None and base:
            vc = _pct(vf / base - 1.0)
        mac = _pct((maf / cf) * (1.0 + chgf) - 1.0) if (maf is not None and cf and chgf is not None) else None
        out.append({
            # 图表库按 UTC 显示时间：把北京时间直接当 UTC 秒数传过去，坐标轴上就是本地时间
            "t": int((ts - pd.Timestamp("1970-01-01")).total_seconds()),
            "p": cf if cf is not None else 0.0,
            "v": vf,
            "vol": float(vo) if vo is not None and not pd.isna(vo) else 0.0,
            "up": bool(u),
            "phase": _time_phase(int(ts.hour) * 100 + int(ts.minute)),
            "l": _num(base * (1 + lc), 6) if (base and lc is not None and not pd.isna(lc)) else None,
            "e": _num(base * (1 + ec), 6) if (base and ec is not None and not pd.isna(ec)) else None,
            "i": _num(base * (1 + ic), 6) if (base and ic is not None and not pd.isna(ic)) else None,
            "ma": _num(maf, 4),
            "chg": _pct(chgf),
            "vc": vc,
            "mac": mac,
            "dev": _pct(devf),
            "pb": _pct(pb),
            "rsi": _num(rsi, 1),
            "s3": _pct(s3),
            "lc": _pct(lc),
            "lpb": _pct(lpb),
            "lvr": _num(lvr, 2),
            "ec": _pct(ec),
            "es3": _pct(es3),
            "ic": _pct(ic),
        })
    return out


def _chart_day(pts: list[dict] | None) -> str | None:
    """图表最后一点所属交易日（图表时间按北京时间当 UTC 秒数存放）。"""
    if not pts:
        return None
    try:
        return str(pd.Timestamp(int(pts[-1]["t"]), unit="s").date())
    except (KeyError, TypeError, ValueError):
        return None


def _phase(t: int) -> str:
    if t < 915:
        return "未开盘"
    if t < 930:
        return "集合竞价"
    if t <= 1130 or 1300 <= t < 1500:
        return "盘中"
    if t < 1300:
        return "午休"
    return "已收盘"


def _hm_ts(date_str: str, hm: int) -> int:
    h, m = divmod(int(hm), 100)
    ts = pd.Timestamp(f"{date_str} {h:02d}:{m:02d}:00")
    return int((ts - pd.Timestamp("1970-01-01")).total_seconds())


def _auction_quote_sample(q: dict, t_hm: int) -> tuple[float, float | None, float, str] | None:
    """从实时盘口快照抽取集合竞价虚拟撮合价（09:15-09:29 早盘 / 14:57-14:59 尾盘）。

    优先使用买一=卖一等值虚拟匹配价；09:25-09:29 无等值撮合时回退到今开/最新价。
    为避免累计成交量拉爆右侧分钟柱状图缩放，虚拟撮合采样统一记 volume=0（实盘成交量以 09:30/15:00 分钟 bar 为准）。
    """
    if not isinstance(q, dict) or not q:
        return None
    if 915 <= t_hm < 930:
        phase = "pre"
    elif 1457 <= t_hm < 1500:
        phase = "close"
    else:
        return None
    try:
        prev_close = float(q.get("昨收") or 0)
        latest = float(q.get("最新价") or 0)
        open_px = float(q.get("今开") or 0)
    except (TypeError, ValueError):
        return None
    book = q.get("五档") or {}
    bid1 = ask1 = 0.0
    try:
        bids = book.get("买") or []
        asks = book.get("卖") or []
        if bids:
            bid1 = float(bids[0][0] or 0)
        if asks:
            ask1 = float(asks[0][0] or 0)
    except (TypeError, ValueError, IndexError):
        bid1 = ask1 = 0.0

    px = 0.0
    if bid1 > 0 and ask1 > 0 and abs(bid1 - ask1) < 1e-6:
        px = bid1
    elif phase == "pre":
        px = open_px if t_hm >= 925 and open_px > 0 else latest
    else:
        px = latest

    if px <= 0:
        return None
    chg = round((px / prev_close - 1.0) * 100.0, 2) if prev_close > 0 else None
    return (round(px, 4), chg, 0.0, phase)


def _auction_chart_point(date_str: str, row: dict, prev_chg: float | None = None) -> dict:
    hm = int(row["hm"])
    chg = row.get("chg")
    chg_val = _num(chg, 2)
    vol = float(row.get("volume") or 0.0)
    up = True if chg_val is None else (chg_val >= prev_chg if prev_chg is not None else chg_val >= 0)
    return {
        "t": _hm_ts(date_str, hm),
        "p": _num(row.get("price"), 4) or 0.0,
        "v": None,
        "vol": vol,
        "up": up,
        "phase": row.get("phase") or _time_phase(hm),
        "l": None,
        "e": None,
        "i": None,
        "ma": None,
        "chg": chg_val,
        "vc": None,
        "mac": None,
        "dev": None,
        "pb": None,
        "rsi": None,
        "s3": None,
        "lc": None,
        "lpb": None,
        "lvr": None,
        "ec": None,
        "es3": None,
        "ic": None,
    }


def bid_support(q: dict) -> bool | None:
    """五档买盘托单：买一~三挂单量 >= 卖一~三。

    数据缺失返回 None，不能像旧版那样 0 >= 0 误判成 True。
    """
    book = q.get("五档") or {}
    try:
        bids = [(float(p), float(v)) for p, v in book.get("买", [])[:3] if float(v) > 0]
        asks = [(float(p), float(v)) for p, v in book.get("卖", [])[:3] if float(v) > 0]
        if not bids or not asks:
            return None
        return sum(v for _, v in bids) >= sum(v for _, v in asks)
    except (TypeError, ValueError):
        return None


def _limit_blocked(q: dict, side: str) -> bool:
    """涨停不追买、跌停不追杀；涨跌停价缺失时不因此拦截。"""
    try:
        px = float(q.get("最新价") or 0)
        up = float(q.get("涨停价") or 0)
        down = float(q.get("跌停价") or 0)
    except (TypeError, ValueError):
        return False
    if side == "BUY_T" and px > 0 and up > 0 and px >= up - 1e-6:
        return True
    if side == "SELL_T" and px > 0 and down > 0 and px <= down + 1e-6:
        return True
    return False


class Runtime:
    """一只底仓票的日内状态。"""

    def __init__(self, profile: dict):
        self.p = profile
        self.code = profile["stock_code"]
        self.syms = symbols_of(profile)
        self.reset()

    def reset(self) -> None:
        self.state = "IDLE"
        self.pending: dict | None = None
        self.position: dict | None = None
        self.t_count = 0
        self.signal_count = 0
        self.last_wake: dict[str, datetime] = {}
        self.last_error: dict[str, bool] = {}
        self.last_hard_error: dict[str, bool] = {}
        self.last_ai_err_warn: dict[str, datetime] = {}
        self.last_manual_ask: datetime | None = None
        self.ai_busy = False
        self.verdict: dict | None = None
        self.checks: dict = {}
        self.fired: list[str] = []
        self.row: dict = {}
        self.chart: list[dict] = []
        self.chart_preview = False
        self.preview_date: str | None = None
        self.chart_sig = None
        self.stale = True
        self.calibrating = False
        self.overnight_positions: list[dict] = []
        self.ref_tracks: dict[int, dict] = {}
        self.sl_blocked_sides: set[str] = set()
        self.last_urgent_ops: set[str] = set()
        self.last_urgent_at: datetime | None = None
        self.timeline: list[str] = []

    def log(self, now: datetime, text: str) -> None:
        self.timeline.append(f"{now:%H:%M:%S} {text}")
        self.timeline = self.timeline[-30:]


class Engine:
    def __init__(self, cfg: dict, db=None, allow_preview_minutes: bool = False):
        self.cfg = cfg
        self.db = db or journal.conn()
        self.allow_preview_minutes = bool(allow_preview_minutes)
        self.lock = threading.RLock()
        self.rt = {p["stock_code"]: Runtime(p) for p in cfg["profiles"]}
        self.quotes: dict[str, dict] = {}
        self.frames: dict[str, pd.DataFrame] = {}
        self.prev_days: dict[str, pd.DataFrame] = {}
        self.date: str | None = None
        self.trading_day: bool | None = None
        self.phase = "未开盘"
        self.pool = ThreadPoolExecutor(max_workers=3)
        self.fetch_pool = ThreadPoolExecutor(max_workers=MINUTE_FETCH_WORKERS)
        self.minute_health: dict[str, dict] = {}
        self.push_pool = ThreadPoolExecutor(max_workers=2)
        self.futures: list[tuple[str, Future]] = []
        self.last_quote = 0.0
        self.last_minutes = 0.0
        self.eod_done: str | None = None
        self.eod_digest_sent: str | None = None
        self.eod_failures = 0
        self.eod_attempt = 0.0
        self.last_grade_deferred_ids: list[int] = []
        self._digest_inflight = False
        self._digest_retry_at = 0.0
        self._failover_inflight = False
        self.updated = ""
        self.ai_calls = 0
        self.ai_available, self.last_ai_error = llm.available(cfg)
        self.last_ai_ms: int | None = None
        self.outbox: list[tuple[datetime, dict, str | None, int | None, str | None]] = []
        self._in_tick = False
        # 影子AI与正式规则通道隔离：独立队列、独立日志、独立计数，永不推送或下单。
        self.live_shadow = live_brain.LiveShadow(
            cfg, self.db, on_failover=self._handle_ai_failover, on_degraded=self._handle_live_degraded,
        )
        self.live_versions: dict[str, str] = {}
        # 盘中高频快照记录每分钟真高低点，弥补腾讯分钟线只有 close 导致的回落失真。
        self.bar_hl: dict[tuple[str, str], dict[int, list[float]]] = {}
        self.live_extrema: dict[tuple[str, str], list[float]] = {}
        # 集合竞价采集序列（09:15-09:29 早盘竞价 & 14:57-14:59 尾盘竞价匹配参考，不混入三算子 frames）
        self.auction_bars: dict[tuple[str, str], dict[int, dict]] = {}
        self._preview_tx_days: set[str] = set()
        self._preview_tx_cache: dict[tuple[str, str], pd.DataFrame] = {}
        self._watch_config_path: Path | None = None
        self._config_mtime: float | None = None
        self._last_config_check = 0.0
        self._last_push_future: Future | None = None
        self._async_api_push = bool(allow_preview_minutes)
        self._calib_pool = ThreadPoolExecutor(max_workers=1)
        self._calib_futures: dict[str, Future] = {}
        cal_cfg = cfg.get("trade_cal_path")
        self.trade_cal_path: Path | None = Path(cal_cfg) if cal_cfg else None
        self._clock_override: datetime | None = None

    # ------------------------------------------------------------------ #
    # 数据
    # ------------------------------------------------------------------ #
    def _trading_days_between(self, start_date: str, end_date: str) -> int:
        """计算 start_date < d <= end_date 之间经过的交易日数（隔夜至少计 1 日）。"""
        if not start_date or not end_date or end_date <= start_date:
            return 0
        try:
            d0 = datetime.strptime(str(start_date)[:10], "%Y-%m-%d").date()
            d1 = datetime.strptime(str(end_date)[:10], "%Y-%m-%d").date()
        except ValueError:
            return 1
        span = (d1 - d0).days
        if span <= 0:
            return 0
        if span > 366:
            return max(1, (span * 5) // 7)
        cnt = 0
        for step in range(1, span + 1):
            cur = d0 + timedelta(days=step)
            ds = cur.strftime("%Y-%m-%d")
            cal = history.is_calendar_open_day(ds, self.trade_cal_path)
            if cal is True or (cal is None and cur.weekday() < 5):
                cnt += 1
        return max(1, cnt)

    def _overnight_stop_for(self, fill: float, side: str, orig_stop: float | None,
                            code: str | None = None) -> tuple[float, float]:
        """计算隔夜防毛刺宽止损价：取原日内止损与 overnight_stop_loss（默认 2.0%）的较宽值。"""
        cfg_sl = float(self.cfg.get("overnight_stop_loss", 0.020))
        orig_sl = abs(float(orig_stop) / float(fill) - 1.0) if (orig_stop and fill and fill > 0) else 0.0
        eff_sl = max(orig_sl, cfg_sl)
        ov_stop = overnight.stop_price(float(fill), side, eff_sl, code)
        return ov_stop, eff_sl

    def new_day(self, date: str) -> None:
        with self.lock:
            self.date, self.trading_day, self.eod_done = date, None, None
            self.eod_digest_sent = None
            self.eod_failures = 0
            self.eod_attempt = 0.0
            self._digest_retry_at = 0.0
            self.frames = {}
            self.minute_health.clear()
            self.outbox = []
            self.live_versions = {}
            self.bar_hl = {k: v for k, v in self.bar_hl.items() if k[1] >= date}
            self.live_extrema = {k: v for k, v in self.live_extrema.items() if k[1] >= date}
            self.auction_bars = {k: v for k, v in self.auction_bars.items() if k[1] >= date}
            self.live_shadow.reset_day(date)
            now_dt = self._clock_override or datetime.now()
            for r in self.rt.values():
                r.reset()
                # 检测前序交易日仍处于 IN_POSITION 的做T单（D-007 / D-015：三段式跨日护栏接回）
                prev_open = journal.unclosed_positions_before(self.db, date, r.code)
                if prev_open:
                    max_days = max(1, int(self.cfg.get("overnight_max_days", 2)))
                    sl_start_at = str(self.cfg.get("overnight_sl_start_at") or "09:40")
                    ov_enabled = bool(self.cfg.get("overnight_hold_enabled", True))
                    r.overnight_positions = []
                    for s in prev_open:
                        fill_px = float(s["fill_price"])
                        ov_stop_px, ov_sl_pct = self._overnight_stop_for(fill_px, s["side"], s.get("stop"), code=r.code)
                        days_held = self._trading_days_between(str(s["date"]), date)
                        tier = str((r.p.get("calib") or {}).get("tp_sl_tier") or "standard")
                        ov_pos = {
                            "id": s["id"], "code": r.code, "date": s["date"], "side": s["side"], "op": s.get("op"),
                            "fill": fill_px, "fill_at": s.get("fill_at") or s.get("ts"),
                            "shares": s.get("shares") or _default_shares(r.p),
                            "target": s.get("target"), "stop": s.get("stop"),
                            "overnight_stop": ov_stop_px, "overnight_sl_pct": ov_sl_pct,
                            "days_held": days_held, "max_days": max_days,
                            "sl_start_at": sl_start_at, "cost_pct": s.get("cost_pct"),
                        }
                        exit_rules.restore_meta(ov_pos, s.get("exit_meta_json"), self.cfg, code=r.code, tp_sl_tier=tier, now=now_dt)
                        ov_pos["overnight_stop"] = ov_stop_px
                        ov_pos["overnight_sl_pct"] = ov_sl_pct
                        r.overnight_positions.append(ov_pos)
                    first = r.overnight_positions[0]
                    side_cn = "正T" if first["side"] == "BUY_T" else "倒T"
                    if ov_enabled:
                        r.log(
                            now_dt,
                            f"⚠️ 隔夜未平{side_cn}盯盘中（{len(prev_open)}笔，{first['date']} @ {first['fill']:.2f}，"
                            f"第{first['days_held']}/{max_days}日）：止盈 ¥{first['target'] or 0:.2f} 全天有效，"
                            f"{sl_start_at}后宽止损 ¥{first['overnight_stop']:.2f}（-{first['overnight_sl_pct']:.1%}）",
                        )
                    else:
                        r.log(
                            now_dt,
                            f"⚠️ 隔夜未平{side_cn}遗留（{len(prev_open)}笔，{first['date']} @ {first['fill']:.2f}）："
                            f"请先核对实盘持仓并点击了结，勿静默遗忘",
                        )
                # 重启后把今天已经发生的次数恢复回来（每天最多 1 次实做 / 3 次信号）
                today = journal.signals_on(self.db, date, r.code, approved=True)
                r.signal_count = len(today)
                r.t_count = sum(1 for s in today if s["fill_price"])
                # 进程重启不能丢掉正在持仓的止盈止损，也不能把待确认信号变成孤儿。
                open_pos = [s for s in today if s["fill_price"] and s["state"] == "IN_POSITION"]
                open_pending = [s for s in today if s["state"] == "PENDING" and not s["fill_price"]]
                if open_pos:
                    s = open_pos[-1]
                    tier = str((r.p.get("calib") or {}).get("tp_sl_tier") or "standard")
                    r.position = {"id": s["id"], "code": r.code, "side": s["side"], "op": s.get("op"),
                                  "fill": float(s["fill_price"]), "fill_at": s.get("fill_at") or s.get("ts"),
                                  "shares": s["shares"] or _default_shares(r.p),
                                  "target": s["target"], "stop": s["stop"], "cost_pct": s["cost_pct"]}
                    exit_rules.restore_meta(r.position, s.get("exit_meta_json"), self.cfg, code=r.code, tp_sl_tier=tier, now=now_dt)
                    r.state = "IN_POSITION"
                elif open_pending:
                    s = open_pending[-1]
                    if s["price"] and s["target"] and s["stop"]:
                        try:
                            expires_dt = datetime.strptime(s["valid_until"], "%Y-%m-%d %H:%M:%S")
                        except (TypeError, ValueError):
                            expires_dt = None
                        c_pct = (float(s["cost_pct"]) if s.get("cost_pct") is not None
                                 else costs.round_trip_pct(self.cfg, s["price"], s.get("shares") or _default_shares(r.p), code=r.code))
                        r.pending = {
                            "id": s["id"], "side": s["side"], "op": s["op"], "price": s["price"],
                            "target": s["target"], "stop": s["stop"],
                            "shares": s.get("shares") or _default_shares(r.p), "notional": s.get("notional"),
                            "cost_pct": c_pct,
                            "breakeven_price": exit_rules.breakeven_price_for(s["price"], s["side"], c_pct, self.cfg, code=r.code),
                            "expires": expires_dt.strftime("%H:%M:%S") if expires_dt else "99:99:99",
                            "expires_dt": expires_dt,
                            "tp": abs(s["target"] / s["price"] - 1),
                            "sl": abs(s["stop"] / s["price"] - 1)}
                        r.state = "PENDING"
                # D-032 (1A)：重启恢复今日未确认放行信号的参考动态跟踪状态（绝不污染实盘账单）
                # D-038：同步恢复今日同方向已触发止损记录（含实盘止损与参考跟踪止损）
                tier = str((r.p.get("calib") or {}).get("tp_sl_tier") or "standard")
                for s in today:
                    if s.get("state") == "止损" and s.get("side") in ("BUY_T", "SELL_T"):
                        r.sl_blocked_sides.add(s["side"])
                    if s.get("fill_price") or s.get("state") in ("放弃",):
                        continue
                    if not (s.get("price") and s.get("target") and s.get("stop") and s.get("side") in ("BUY_T", "SELL_T")):
                        continue
                    raw_meta = s.get("exit_meta_json") or ""
                    if not raw_meta and s.get("state") not in ("PENDING", "未确认"):
                        continue
                    sh_ref = s.get("shares") or _default_shares(r.p)
                    c_ref = (float(s["cost_pct"]) if s.get("cost_pct") is not None
                             else costs.round_trip_pct(self.cfg, s["price"], sh_ref, code=r.code))
                    rt_pos = {
                        "id": s["id"], "code": r.code, "side": s["side"], "op": s.get("op"),
                        "fill": float(s["price"]), "fill_at": s.get("ts"),
                        "shares": sh_ref, "target": float(s["target"]), "stop": float(s["stop"]),
                        "cost_pct": c_ref, "_kind": "ref", "is_reference": True, "ref_status": "tracking",
                    }
                    exit_rules.restore_meta(rt_pos, raw_meta, self.cfg, code=r.code, tp_sl_tier=tier, now=now_dt)
                    rt_pos["_kind"] = "ref"
                    rt_pos["is_reference"] = True
                    rt_pos.setdefault("ref_status", "tracking")
                    r.ref_tracks[int(s["id"])] = rt_pos
                    if rt_pos.get("ref_result") == "止损" and rt_pos.get("side") in ("BUY_T", "SELL_T"):
                        r.sl_blocked_sides.add(rt_pos["side"])
            # AI 预算按“所有唤醒”恢复，包括 PASS 和失败；否则重启就能绕过上限。
            self.ai_calls = len(journal.signals_on(self.db, date))
            for s in settings.all_symbols(self.cfg):
                df = history.load_store(s)
                if df is not None:
                    d = df[df["datetime"].dt.strftime("%Y-%m-%d") < date]
                    keep = sorted(d["datetime"].dt.date.unique())[-2:]
                    self.prev_days[s] = d[d["datetime"].dt.date.isin(keep)]
                saved_auc = journal.auction_on(self.db, date, s)
                if saved_auc:
                    self.auction_bars[(s, date)] = {int(row["hm"]): row for row in saved_auc}
            # 上次进程在收盘对账前退出：启动时把之前没对完的信号补上。
            try:
                for old_date in journal.ungraded_dates(self.db, before=date, limit=5):
                    self.grade_date(old_date)
            except Exception as exc:
                logger.warning("启动补对账失败（下次收盘再试）: %s", exc)
            # 收盘后重启：本地库里已有今天完整分时时，直接画今天，不能只播种昨天预览。
            self._hydrate_today_frames()
            self.refresh_charts(now_dt)
            self._seed_preview_charts()

    def _seed_preview_charts(self) -> None:
        """盘前/休市无当日实时分时时，用最近一个完整交易日历史分时填充可视化预看曲线（只看图，不触发规则/AI）。"""
        pending_r: list[tuple[Runtime, str]] = []
        fetch_targets: dict[str, str] = {}
        for r in self.rt.values():
            if r.chart:
                continue
            raw_stock = self.prev_days.get(r.code)
            if raw_stock is None or raw_stock.empty:
                continue
            if any(self.prev_days.get(r.syms[role]) is None or self.prev_days.get(r.syms[role]).empty
                   for role in ("stock", "leader", "etf", "index")):
                continue
            latest_day_str = str(raw_stock["datetime"].dt.strftime("%Y-%m-%d").max())
            day_count = int((raw_stock["datetime"].dt.strftime("%Y-%m-%d") == latest_day_str).sum())
            pending_r.append((r, latest_day_str))
            # 本地 parquet（新浪源）通常缺 09:30 开盘与 14:58-14:59 尾盘竞价（共 238 根）；
            # 若开启线上预览补全且本地不足 240 根，则并发抓一次腾讯分钟线还原完整 242 根同花顺视角。
            if self.allow_preview_minutes and day_count < 240:
                for role in ("stock", "leader", "etf", "index"):
                    sym = r.syms[role]
                    if (sym, latest_day_str) not in self._preview_tx_cache and f"{sym}:{latest_day_str}" not in self._preview_tx_days:
                        fetch_targets.setdefault(sym, latest_day_str)

        if fetch_targets:
            futs = {self.fetch_pool.submit(feed.minutes, sym): (sym, day_str)
                    for sym, day_str in fetch_targets.items()}
            done_futs, not_done = wait_futures(futs.keys(), timeout=8)
            for fut in not_done:
                fut.cancel()
            for fut in done_futs:
                sym, day_str = futs[fut]
                try:
                    tdf = fut.result()
                except Exception as exc:
                    logger.debug("历史预览补全腾讯分钟线跳过 %s: %s", sym, exc)
                    continue
                self._preview_tx_days.add(f"{sym}:{day_str}")
                if tdf is None or tdf.empty:
                    continue
                raw_date = str(tdf.attrs.get("date") or "").replace("-", "")
                tx_day_str = f"{raw_date[:4]}-{raw_date[4:6]}-{raw_date[6:8]}" if len(raw_date) == 8 else ""
                if tx_day_str == day_str and len(tdf) >= 240:
                    try:
                        self._preview_tx_cache[(sym, day_str)] = indicators.from_tencent(tdf, day_str)
                    except Exception as exc:
                        logger.debug("腾讯分钟线转换预览帧跳过 %s: %s", sym, exc)

        for r, latest_day_hint in pending_r:
            try:
                raws = []
                for role in ("stock", "leader", "etf", "index"):
                    sym = r.syms[role]
                    orig = self.prev_days[sym]
                    tx_day = self._preview_tx_cache.get((sym, latest_day_hint))
                    if tx_day is not None and not tx_day.empty:
                        prior_only = orig[orig["datetime"].dt.strftime("%Y-%m-%d") < latest_day_hint]
                        keep_cols = [c for c in tx_day.columns if c in prior_only.columns]
                        raws.append(pd.concat([prior_only[keep_cols], tx_day[keep_cols]], ignore_index=True))
                    else:
                        raws.append(orig)
                inds = [indicators.add(df, is_index=(role == "index"))
                        for df, role in zip(raws, ("stock", "leader", "etf", "index"))]
                a = rules.align(*inds)
                if a.empty:
                    continue
                latest_day = a["day"].max()
                day_a = a[a["day"] == latest_day]
                if day_a.empty:
                    continue
                prior = inds[0][inds[0]["day"] < latest_day]
                prev_close = _num(prior["close"].iloc[-1], 6) if len(prior) else (_num(day_a["close"].iloc[0], 6) or 0.0)
                base_pts = _chart_points(day_a, prev_close or 0.0)
                # 若指数或参考标的个别竞价分钟缺 bar 被内连接筛掉，从个股指标中补回开盘/尾盘竞价分钟点
                stock_day = inds[0][inds[0]["day"] == latest_day]
                if len(stock_day) > len(base_pts):
                    by_t = {int(pt["t"]): pt for pt in base_pts}
                    prev_p = float(prev_close or 0.0)
                    for _, srow in stock_day.iterrows():
                        ts = srow["datetime"]
                        t_sec = int((ts - pd.Timestamp("1970-01-01")).total_seconds())
                        hm = int(ts.hour) * 100 + int(ts.minute)
                        cf = _num(srow.get("close"), 4)
                        if t_sec not in by_t and cf and (hm == 930 or hm >= 1457):
                            vf = _num(srow.get("vwap"), 4)
                            maf = _num(srow.get("ma20_5m"), 4)
                            vo = float(srow.get("volume") or 0.0)
                            base = float(prev_close or cf or 0.0)
                            chg = round((cf / base - 1.0) * 100.0, 2) if base else None
                            vc = round((vf / base - 1.0) * 100.0, 2) if (base and vf) else None
                            mac = round((maf / base - 1.0) * 100.0, 2) if (base and maf) else None
                            dev = round((cf / vf - 1.0) * 100.0, 2) if vf else None
                            by_t[t_sec] = {
                                "t": t_sec, "p": cf, "v": vf, "vol": vo,
                                "up": bool(cf >= prev_p), "phase": _time_phase(hm),
                                "l": None, "e": None, "i": None, "ma": maf,
                                "chg": chg, "vc": vc, "mac": mac, "dev": dev,
                                "pb": None, "rsi": None, "s3": None, "lc": None,
                                "lpb": None, "lvr": None, "ec": None, "es3": None, "ic": None,
                            }
                        if cf:
                            prev_p = cf
                    base_pts = [by_t[k] for k in sorted(by_t)]
                r.chart = base_pts
                r.chart_preview = True
                r.preview_date = str(latest_day)
                if r.preview_date and (r.code, r.preview_date) not in self.auction_bars:
                    saved_auc = journal.auction_on(self.db, r.preview_date, r.code)
                    if saved_auc:
                        self.auction_bars[(r.code, r.preview_date)] = {int(row["hm"]): row for row in saved_auc}
            except Exception as exc:
                logger.debug("历史预览分时生成跳过 %s: %s", r.code, exc)

    def fetch_quotes(self) -> dict[str, dict]:
        """网络请求，必须在引擎锁外调用。"""
        return feed.quotes(settings.all_symbols(self.cfg))

    def apply_quotes(self, q: dict[str, dict], now: datetime) -> None:
        """把快照合进内存；部分代码失败时保留旧值，不用空字典覆盖全部行情。"""
        if not q:
            return
        self.quotes.update(q)
        self.last_quote = time.time()
        for sym, item in q.items():
            self._record_quote_hl(sym, item, now)
        dates = [feed.quote_date(x) for x in q.values()]
        t = hm(now.strftime("%H:%M"))
        if any(d == self.date for d in dates):
            self.trading_day = True
        elif self.trading_day is not True and t >= 935:
            parsed = [d for d in dates if d]
            if parsed and all(d != self.date for d in parsed):
                # 09:35 后仍然只有昨天的时间戳，才认定休市；盘前缺失一律保持未知。
                self.trading_day = False

    def _record_quote_hl(self, sym: str, q: dict, now: datetime) -> None:
        if not self.date or not isinstance(q, dict) or not q:
            return
        q_date = feed.quote_date(q)
        if q_date and q_date != self.date:
            return
        try:
            px = float(q.get("最新价") or 0)
            q_hi = float(q.get("最高") or 0)
            q_lo = float(q.get("最低") or 0)
        except (TypeError, ValueError):
            return
        ts = feed.quote_ts(q) or now
        if ts.strftime("%Y-%m-%d") != self.date:
            return
        b_hm = ts.hour * 100 + ts.minute
        key = (sym, self.date)
        if q_hi > 0:
            ext = self.live_extrema.setdefault(key, [0.0, 0.0])
            ext[0] = max(ext[0], q_hi)
            if q_lo > 0:
                ext[1] = q_lo if ext[1] <= 0 else min(ext[1], q_lo)
        if px > 0:
            bars = self.bar_hl.setdefault(key, {})
            hi, lo = bars.get(b_hm, (px, px))
            bars[b_hm] = [max(hi, px), min(lo, px)]
        sample = _auction_quote_sample(q, b_hm)
        if sample is not None:
            auc_px, auc_chg, auc_vol, auc_phase = sample
            bucket = self.auction_bars.setdefault(key, {})
            prev_row = bucket.get(b_hm)
            row = {
                "hm": b_hm,
                "price": auc_px,
                "chg": auc_chg,
                "volume": auc_vol,
                "phase": auc_phase,
            }
            if prev_row != row:
                bucket[b_hm] = row
                try:
                    journal.upsert_auction_point(
                        self.db, self.date, sym, b_hm, auc_px, auc_chg, auc_vol, auc_phase
                    )
                except Exception as exc:
                    logger.debug("集合竞价采样落库跳过 %s %s: %s", sym, b_hm, exc)

    def _merge_auction_points(self, base_chart: list[dict], code: str, date_str: str,
                              allow_live_close: bool = False) -> list[dict]:
        auc = self.auction_bars.get((code, date_str)) or {}
        if not auc or not date_str:
            return list(base_chart)
        by_t = {int(pt["t"]): pt for pt in base_chart}
        ts_1500 = _hm_ts(date_str, 1500)
        can_live_close = allow_live_close and (not base_chart or int(base_chart[-1]["t"]) < ts_1500)
        prev_chg: float | None = None
        for hm in sorted(auc):
            row = auc[hm]
            ph = row.get("phase") or _time_phase(hm)
            if ph == "close" and not can_live_close:
                continue
            t_sec = _hm_ts(date_str, hm)
            if t_sec in by_t:
                prev_chg = by_t[t_sec].get("chg")
                continue
            pt = _auction_chart_point(date_str, {**row, "hm": hm}, prev_chg=prev_chg)
            by_t[t_sec] = pt
            if pt.get("chg") is not None:
                prev_chg = float(pt["chg"])
        return [by_t[t] for t in sorted(by_t)]

    def _hydrate_today_frames(self) -> int:
        """从本地分时库装载今天已完整落盘的分时帧。

        收盘后重启时，`prev_days` 只保存今天以前的数据；若不补这一层，
        图表会一直停在上一交易日预览，和顶部今天的实时报价完全对不上。
        """
        if not self.date:
            return 0
        loaded = 0
        for s in settings.all_symbols(self.cfg):
            df = history.load_store(s)
            if df is None or df.empty or "datetime" not in df:
                continue
            try:
                days = df["datetime"].dt.strftime("%Y-%m-%d")
                today = df[days == self.date]
                if today.empty:
                    continue
                up_to = df[days <= self.date]
                prior = df[days < self.date]
                prev_close = (_num(prior["close"].iloc[-1], 6) if len(prior)
                              else _num(today["close"].iloc[0], 6))
                q = self.quotes.get(s) or {}
                ind = indicators.add(
                    up_to,
                    is_index=history.is_index(s),
                    prev_close_today=_num(q.get("昨收"), 6) or prev_close,
                )
                day_ind = ind[ind["datetime"].dt.strftime("%Y-%m-%d") == self.date].reset_index(drop=True)
                if day_ind.empty:
                    continue
                existing = self.frames.get(s)
                if (existing is not None and not existing.empty and "datetime" in existing
                        and str(pd.Timestamp(existing["datetime"].iloc[-1]).date()) == self.date
                        and len(existing) >= len(day_ind)):
                    # 腾讯当日序列通常 242 根，本地新浪库 238 根；不要让收盘补帧把更完整的今日线缩短。
                    continue
                self.frames[s] = day_ind
                loaded += 1
            except Exception as exc:
                logger.debug("今日分时帧装载跳过 %s: %s", s, exc)
        return loaded

    def _chart_from_frames(self, r: Runtime) -> list[dict]:
        """只用今天的分时帧生成图表；锚点缺失时保留底仓线，绝不回退到旧交易日。"""
        if not self.date:
            return []
        stock = self.frames.get(r.syms["stock"])
        if stock is None or stock.empty or "datetime" not in stock:
            return []
        if str(pd.Timestamp(stock["datetime"].iloc[-1]).date()) != self.date:
            return []

        frames = [stock]
        for role in ("leader", "etf", "index"):
            f = self.frames.get(r.syms[role])
            if f is None or f.empty or "datetime" not in f:
                frames.append(stock.iloc[0:0].copy())
                continue
            if str(pd.Timestamp(f["datetime"].iloc[-1]).date()) != self.date:
                frames.append(stock.iloc[0:0].copy())
                continue
            frames.append(f)

        try:
            a = rules.align(*frames)
        except Exception as exc:
            logger.debug("图表对齐跳过 %s: %s", r.code, exc)
            return []
        if a.empty:
            return []

        q = self.quotes.get(r.code) or {}
        base = _num(q.get("昨收"), 6)
        if not base:
            prev = self.prev_days.get(r.code)
            if prev is not None and len(prev):
                base = _num(prev["close"].iloc[-1], 6)
        if not base:
            base = _num(a["close"].iloc[0], 6) or 0.0
        try:
            return _chart_points(a, base)
        except Exception as exc:
            logger.debug("图表生成跳过 %s: %s", r.code, exc)
            return []

    def _patch_chart_live(self, r: Runtime, pts: list[dict],
                          now: datetime | None = None) -> list[dict]:
        """把最后一点贴到实时报价，分时接口超时也不会让曲线停在几分钟前。"""
        if not pts or not self.date:
            return pts
        q = self.quotes.get(r.code) or {}
        if feed.quote_date(q) != self.date:
            return pts
        try:
            px = float(q.get("最新价") or 0)
            prev = float(q.get("昨收") or 0)
        except (TypeError, ValueError):
            return pts
        if px <= 0 or prev <= 0:
            return pts
        qts = feed.quote_ts(q) or now
        if qts is None or qts.strftime("%Y-%m-%d") != self.date:
            return pts
        t_hm = qts.hour * 100 + qts.minute
        if t_hm < 930:
            return pts
        t_hm = min(t_hm, 1500)
        tail_t = _hm_ts(self.date, t_hm)
        if tail_t < int(pts[-1]["t"]):
            return pts

        try:
            chg = float(q.get("涨跌幅"))
        except (TypeError, ValueError):
            chg = (px / prev - 1.0) * 100.0
        last = dict(pts[-1])
        prev_chg = last.get("chg")
        patch = {
            "p": round(px, 6),
            "chg": round(chg, 3),
            "up": bool(chg >= (prev_chg if isinstance(prev_chg, (int, float)) else 0.0)),
        }

        vwap = None
        try:
            amount = float(q.get("成交额_万") or 0) * 10000.0
            vol_lots = float(q.get("成交量_手") or 0)
            if amount > 0 and vol_lots > 0:
                vwap = amount / (vol_lots * 100.0)
        except (TypeError, ValueError):
            vwap = None
        if vwap and vwap > 0:
            patch["v"] = round(vwap, 6)
            patch["vc"] = round((vwap / prev - 1.0) * 100.0, 3)
            patch["dev"] = round((px / vwap - 1.0) * 100.0, 3)
        try:
            day_high = float(q.get("最高") or 0)
            if day_high > 0:
                patch["pb"] = round((px / day_high - 1.0) * 100.0, 3)
        except (TypeError, ValueError):
            pass

        for role, price_key, chg_key in (("leader", "l", "lc"),
                                         ("etf", "e", "ec"),
                                         ("index", "i", "ic")):
            aq = self.quotes.get(r.syms[role]) or {}
            if feed.quote_date(aq) != self.date:
                continue
            try:
                apx = float(aq.get("最新价") or 0)
                if apx <= 0:
                    continue
                raw = aq.get("涨跌幅")
                achg = (float(raw) if raw not in (None, "")
                        else (apx / float(aq.get("昨收") or 0) - 1.0) * 100.0)
            except (TypeError, ValueError, ZeroDivisionError):
                continue
            patch[price_key] = round(prev * (1.0 + achg / 100.0), 6)
            patch[chg_key] = round(achg, 3)

        if tail_t == int(pts[-1]["t"]):
            last.update(patch)
            pts[-1] = last
        else:
            last.update(patch)
            last["t"] = tail_t
            last["vol"] = None
            last["phase"] = _time_phase(t_hm)
            pts.append(last)
        return pts

    def refresh_charts(self, now: datetime | None = None) -> int:
        """独立于信号门禁刷新图表：今日帧一到就画今日，最后一点跟实时报价。"""
        if not self.date:
            return 0
        now = now or self._clock_override or datetime.now()
        changed = 0
        for r in self.rt.values():
            pts = self._chart_from_frames(r)
            if not pts:
                continue
            pts = self._patch_chart_live(r, pts, now)
            r.chart = pts
            r.chart_preview = False
            r.preview_date = None
            r.chart_sig = (int(pts[-1]["t"]), len(pts), pts[-1].get("p"))
            changed += 1
        return changed

    def _compose_payload_chart(self, r: Runtime) -> tuple[list[dict], bool, str | None]:
        today = self.date or ""
        if r.chart and _chart_day(r.chart) == today:
            merged = self._merge_auction_points(r.chart, r.code, today, allow_live_close=True)
            return merged, False, None

        today_auc = self.auction_bars.get((r.code, today)) or {}
        has_today_pre = any((row.get("phase") or _time_phase(hm)) == "pre"
                            for hm, row in today_auc.items())
        live_pre = (self._merge_auction_points([], r.code, today, allow_live_close=False)
                    if today else [])

        # 今日已有竞价采样（含重启后续接）时优先展示今日，不再退回旧日预览。
        if live_pre and self.phase != "休市":
            return live_pre, False, None

        # 未开盘/休市可以回看上一完整交易日；集合竞价尚未采到今日点时也可暂看旧图。
        preview_ok = self.phase in ("未开盘", "休市") or (
            self.phase == "集合竞价" and not has_today_pre and not live_pre
        )
        if preview_ok:
            if r.preview_date:
                merged = self._merge_auction_points(r.chart, r.code, r.preview_date, allow_live_close=False)
                return merged, bool(r.chart_preview and merged), r.preview_date
            return list(r.chart), bool(r.chart_preview), r.preview_date

        # 盘中/午休/已收盘：绝不拿上一交易日的线冒充今天；今日竞价点也可作为过渡。
        if live_pre:
            return live_pre, False, None
        return [], False, None

    def refresh_quotes(self, now: datetime | None = None) -> None:
        """兼容旧调用：拉取并应用（网络部分仍在调用方线程）。"""
        self.apply_quotes(self.fetch_quotes(), now or datetime.now())

    def fetch_minutes(self) -> dict[str, pd.DataFrame | None]:
        """共享锚点优先取数，失败标的单独回退一次，保留截止前已完成的结果。"""
        uses = Counter(sym for profile in self.cfg["profiles"]
                       for sym in dict.fromkeys(symbols_of(profile).values()))
        syms = sorted(uses, key=uses.__getitem__, reverse=True)
        if not syms:
            return {}

        date = self.date
        expected = (date or "").replace("-", "")

        def one(sym: str) -> tuple[pd.DataFrame | None, int, str]:
            timeouts = 0
            last_err = ""
            for fallback in (False, True):
                if fallback:
                    time.sleep(0.05)
                try:
                    frame = fetch_intraday_minutes_once(feed.tsym(sym), timeout=MINUTE_REQUEST_TIMEOUT_SEC,
                                                        fallback=fallback)
                except TimeoutError:
                    timeouts += 1
                    last_err = "TimeoutError"
                    continue
                except URLError as exc:
                    timeouts += int(isinstance(exc.reason, TimeoutError))
                    last_err = f"URLError({type(exc.reason).__name__ if exc.reason else 'unknown'})"
                    continue
                except Exception as exc:
                    last_err = type(exc).__name__
                    continue
                if frame is not None and not frame.empty:
                    actual = str(frame.attrs.get("date") or "")
                    if not actual or not expected or actual == expected:
                        return frame, timeouts, ""
                    last_err = f"stale_date({actual})"
                else:
                    last_err = "empty"
            return None, timeouts, last_err

        futs = {self.fetch_pool.submit(one, sym): sym for sym in syms}
        done_futs, not_done = wait_futures(futs, timeout=MINUTE_BATCH_TIMEOUT_SEC)
        out: dict[str, pd.DataFrame | None] = {}
        timeout_counts = {}
        err_reasons: Counter[str] = Counter()
        for future, sym in futs.items():
            if future in done_futs:
                frame, tc, err = future.result()
                out[sym], timeout_counts[sym] = frame, tc
                if frame is None and err:
                    err_reasons[err] += 1
            else:
                future.cancel()
                out[sym], timeout_counts[sym] = None, 1
                err_reasons["batch_timeout"] += 1
        if not_done:
            logger.warning("分钟线批量拉取超时（%gs），跳过未完成标的: %s", MINUTE_BATCH_TIMEOUT_SEC,
                           ",".join(futs[future] for future in not_done))
            if sum(future.running() for future in not_done) >= 3:
                old_pool = self.fetch_pool
                self.fetch_pool = ThreadPoolExecutor(max_workers=MINUTE_FETCH_WORKERS)
                old_pool.shutdown(wait=False, cancel_futures=True)

        failed = [sym for sym, frame in out.items() if frame is None]
        if failed:
            reason_txt = "；原因=" + ",".join(f"{k}×{v}" for k, v in err_reasons.most_common(4)) if err_reasons else ""
            logger.warning("分钟线本轮无当日数据: %s%s", ",".join(failed), reason_txt)
        fetched_at = datetime.now().isoformat(timespec="seconds")
        with self.lock:
            if self.date == date:
                for sym, frame in out.items():
                    health = self.minute_health.setdefault(sym, {"timeout_count": 0, "last_success_at": None,
                                                                 "consecutive_failures": 0})
                    health["timeout_count"] += timeout_counts[sym]
                    if frame is None:
                        health["consecutive_failures"] += 1
                    else:
                        health["consecutive_failures"] = 0
                        health["last_success_at"] = fetched_at
        return out

    def apply_minutes(self, fetched: dict[str, pd.DataFrame | None]) -> None:
        for s, m in fetched.items():
            if m is None or m.empty:
                continue
            actual = str(m.attrs.get("date") or "")
            if actual and actual != self.date.replace("-", ""):
                logger.warning("%s 分时返回的是 %s，不是今天 %s，丢弃", s, actual, self.date)
                continue
            today = indicators.from_tencent(m, self.date)
            for col in ("high", "low"):
                if col not in today.columns:
                    today[col] = today["close"]
            if self.date and len(today):
                key = (s, self.date)
                bars = self.bar_hl.get(key)
                if bars:
                    hi_idx = today.columns.get_loc("high")
                    lo_idx = today.columns.get_loc("low")
                    hms = today["datetime"].dt.hour * 100 + today["datetime"].dt.minute
                    for i, b_hm in enumerate(hms):
                        hl = bars.get(int(b_hm))
                        if hl is not None:
                            today.iat[i, hi_idx] = max(float(today.iat[i, hi_idx]), hl[0])
                            today.iat[i, lo_idx] = min(float(today.iat[i, lo_idx]), hl[1])
                ext = self.live_extrema.get(key)
                if ext and len(today):
                    hi_idx = today.columns.get_loc("high")
                    lo_idx = today.columns.get_loc("low")
                    last_i = len(today) - 1
                    cur_px = float(today.iat[last_i, today.columns.get_loc("close")])
                    if ext[0] > 0:
                        cur_hi = float(today["high"].max())
                        if ext[0] > cur_hi:
                            target_hi = last_i if cur_px >= ext[0] - 1e-9 else int(today["high"].idxmax())
                            today.iat[target_hi, hi_idx] = max(float(today.iat[target_hi, hi_idx]), ext[0])
                    if ext[1] > 0:
                        cur_lo = float(today["low"].min())
                        if ext[1] < cur_lo:
                            target_lo = last_i if cur_px <= ext[1] + 1e-9 else int(today["low"].idxmin())
                            today.iat[target_lo, lo_idx] = min(float(today.iat[target_lo, lo_idx]), ext[1])
            prev = self.prev_days.get(s)
            df = pd.concat([prev, today]) if prev is not None and len(prev) else today
            q = self.quotes.get(s, {})
            ind = indicators.add(df.drop_duplicates("datetime", keep="last"), is_index=history.is_index(s),
                                 prev_close_today=q.get("昨收") or None)
            self.frames[s] = ind[ind["datetime"].dt.strftime("%Y-%m-%d") == self.date].reset_index(drop=True)
        self.last_minutes = time.time()

    def refresh_minutes(self) -> None:
        """兼容旧调用：并发拉取并应用。"""
        self.apply_minutes(self.fetch_minutes())

    def _frame_fresh(self, f: pd.DataFrame | None, now: datetime) -> bool:
        if f is None or f.empty or "datetime" not in f:
            return False
        last = pd.Timestamp(f["datetime"].iloc[-1]).to_pydatetime()
        if last.date() != now.date():
            return False
        age = (now - last).total_seconds()
        # 腾讯分时会把进行中的一分钟标成下一分钟（09:40:20 已有 0941），最多超前约 1 分钟；
        # 更大的未来时间戳才说明拿到了别的会话。太紧会把盘中每一轮都误判成过期。
        ahead = float(self.cfg.get("max_minute_ahead_sec", 90))
        return -ahead <= age <= float(self.cfg.get("max_minute_age_sec", 180))

    def _quote_fresh(self, q: dict, now: datetime) -> bool:
        """快照必须带今天的成交价；有时间戳时还要在 max_quote_age_sec 内。"""
        try:
            price = float(q.get("最新价") or 0)
        except (TypeError, ValueError):
            return False
        if price <= 0:
            return False
        ts = feed.quote_ts(q)
        if ts is None:
            return True                  # 老格式/测试数据没有时间戳，保留兼容
        age = (now - ts).total_seconds()
        # now 是拉取前的时刻，慢请求返回的报价时间可能比它晚几秒；给 30 秒余量。
        return ts.date() == now.date() and -30 <= age <= float(self.cfg.get("max_quote_age_sec", 90))

    # ------------------------------------------------------------------ #
    # AI 运行时段门禁：A股开盘日 + 09:15-15:30（避免盘外/节假日空跑 token）
    # ------------------------------------------------------------------ #
    def _ai_window_bounds(self) -> tuple[str, str, int, int]:
        start_s = str(self.cfg.get("ai_run_start") or "09:15")
        end_s = str(self.cfg.get("ai_run_end") or "15:30")
        return start_s, end_s, hm(start_s), hm(end_s)

    def _is_closed_calendar_day(self, now: datetime) -> tuple[bool, str]:
        if now.weekday() >= 5:
            return True, "周末休市"
        cal = history.is_calendar_open_day(now.strftime("%Y-%m-%d"), self.trade_cal_path)
        if cal is False:
            return True, "A股节假日休市"
        if self.trading_day is False:
            return True, "非A股交易日（休市）"
        return False, ""

    def ai_window_status(self, now: datetime | None = None) -> tuple[bool, str]:
        """判断当前时刻是否允许自动运行 AI（仅限 A 股开盘日 ai_run_start~ai_run_end）。"""
        now = now or self._clock_override or datetime.now()
        closed, reason = self._is_closed_calendar_day(now)
        start_s, end_s, start_hm, end_hm = self._ai_window_bounds()
        if closed:
            return False, f"{reason}，暂停 AI 避免空跑 token"
        t = hm(now.strftime("%H:%M"))
        if t < start_hm or t > end_hm:
            return False, f"非开盘时段（仅 {start_s}-{end_s} 运行 AI，当前暂停省 token）"
        return True, f"A股开盘运行中（{start_s}-{end_s}）"

    # ------------------------------------------------------------------ #
    # 实时AI主判（影子）→ 与下面的规则审核通道完全分开
    # ------------------------------------------------------------------ #
    def submit_live(self, now: datetime) -> None:
        """把每个有效行情变化排队给AI。仅在 A 股开盘日规定时段（默认 09:15-15:30）内提交，避免空跑 token。"""
        if not self.live_shadow.enabled or not self.ai_window_status(now)[0]:
            return
        for r in self.rt.values():
            frames = {k: self.frames.get(s) for k, s in r.syms.items()}
            q = self.quotes.get(r.code, {})
            if any(f is None or f.empty or not self._frame_fresh(f, now) for f in frames.values()):
                continue
            if not self._quote_fresh(q, now):
                continue
            anchor_quotes = {role: self.quotes.get(s, {}) for role, s in r.syms.items()}
            version = live_brain.market_fingerprint(r.code, q, frames, anchor_quotes)
            self.live_versions[r.code] = version
            event = live_brain.build_event(now, version, r.p, q, frames,
                                           int(self.cfg.get("live_ai_bars", 45)), anchor_quotes)
            event["_now"] = now
            # D-038：仅在硬规则新出现（上升沿）且距上次紧急直通已满冷却时破 90s 节流，防止持续触发期间每 3 秒击穿节流
            cur_fired = set(r.fired)
            new_ops = cur_fired - r.last_urgent_ops
            urgent_cd = float(self.cfg.get("live_ai_urgent_cooldown_sec", 30.0) or 0.0)
            cd_ready = (
                urgent_cd <= 0
                or r.last_urgent_at is None
                or (now - r.last_urgent_at).total_seconds() >= urgent_cd
            )
            urgent_ok = bool(new_ops) and cd_ready
            event["_urgent"] = urgent_ok
            accepted = self.live_shadow.submit(r.code, version, event)
            if not new_ops or not cd_ready or accepted:
                r.last_urgent_ops = cur_fired
            if urgent_ok and accepted:
                r.last_urgent_at = now

    def collect_live(self, now: datetime) -> None:
        with self.lock:
            versions = dict(self.live_versions)
            quotes = copy.deepcopy(self.quotes)
        self.live_shadow.collect(now, versions, quotes, self._quote_fresh)

    def close(self) -> None:
        """服务退出时停止接收新事件；已完成的网络请求由worker自行回收/退出。"""
        self.live_shadow.close()
        self.pool.shutdown(wait=False, cancel_futures=False)
        self.fetch_pool.shutdown(wait=False, cancel_futures=False)
        self.push_pool.shutdown(wait=False, cancel_futures=False)
        self._calib_pool.shutdown(wait=False, cancel_futures=False)

    # ------------------------------------------------------------------ #
    # 规则 → AI（保留作对照，不是实时AI的准入门槛）
    # ------------------------------------------------------------------ #
    def evaluate(self, now: datetime, allow_ai: bool) -> None:
        allow_ai = bool(allow_ai and self.ai_window_status(now)[0])
        for r in self.rt.values():
            fr = [self.frames.get(r.syms[k]) for k in ("stock", "leader", "etf", "index")]
            if any(f is None or f.empty or not self._frame_fresh(f, now) for f in fr):
                # 数据过期就 fail-closed：不产生新信号，也不拿旧行去问 AI。
                r.stale = True
                r.fired = []
                r.checks = {}
                continue
            th = r.p["historical_thresholds"]
            q = self.quotes.get(r.code, {})
            if not self._quote_fresh(q, now):
                # 收盘撮合结算窗（>= 15:00）：若分钟线刚拉到今天最新收盘序列但行情快照时间戳停在收市前，
                # 仍允许把终盘 14:57-15:00 同步进分时图，同时保持 fail-closed 不触发任何交易信号。
                q_day = feed.quote_date(q)
                if hm(now.strftime("%H:%M")) >= 1500 and (not q_day or q_day == now.strftime("%Y-%m-%d")):
                    a_close = rules.align(*fr)
                    if len(a_close):
                        prev_close = _num(q.get("昨收"), 6) or _num(a_close["close"].iloc[-1], 6) or 0.0
                        r.chart = _chart_points(a_close, prev_close)
                        r.chart_preview = False
                        r.preview_date = None
                r.stale = True
                r.fired = []
                r.checks = {}
                continue
            r.stale = False
            bs = bid_support(q)
            a = rules.evaluate(rules.align(*fr), th, self.cfg, bid_support=bs, require_bid=True)
            last = a.iloc[-1]
            r.row = {k: (None if pd.isna(v) else (float(v) if isinstance(v, (int, float)) else v))
                     for k, v in last.items() if k not in ("datetime", "day")}
            r.checks = rules.checks(last, th, self.cfg, bs)
            r.fired = rules.fired(last)
            prev_close = _num(q.get("昨收"), 6) or _num(last["close"], 6) or 0.0
            r.chart = _chart_points(a, prev_close)
            r.chart_preview = False
            r.preview_date = None
            if r.calibrating:
                r.fired = []
            if not allow_ai or r.calibrating or r.state != "IDLE" or r.overnight_positions or r.ai_busy:
                continue
            if r.t_count >= self.cfg["max_t_per_day"] or r.signal_count >= self.cfg["max_signals_per_day"]:
                continue
            if self.ai_calls >= int(self.cfg.get("max_ai_calls_per_day", 20)):
                continue
            cur_px = float(q.get("最新价") or last.get("close") or 0)
            for op in r.fired:
                side_op = rules.OPS[op]
                if _limit_blocked(q, side_op):
                    continue
                last_w = r.last_wake.get(op)
                if last_w:
                    if r.last_hard_error.get(op):
                        minutes = float(self.cfg.get("ai_hard_error_cooldown_min", self.cfg["ai_cooldown_min"]))
                    elif r.last_error.get(op):
                        minutes = float(self.cfg.get("ai_error_cooldown_min", 1))
                    else:
                        minutes = float(self.cfg["ai_cooldown_min"])
                    if now - last_w < timedelta(minutes=minutes):
                        continue
                if self._has_dup_active_ref(r, side_op, cur_px):
                    continue
                if self._is_same_side_sl_blocked(r, side_op):
                    continue
                self.wake_ai(r, op, last, now)
                break

    def _is_same_side_sl_blocked(self, r: Runtime, side: str) -> bool:
        """D-038：同标的同方向当日已触发止损（实盘或参考跟踪）后，当日不再同方向重复开新单（反方向不受限）。"""
        if not bool(self.cfg.get("same_side_sl_block_day", True)):
            return False
        if side in r.sl_blocked_sides:
            return True
        for rt_pos in r.ref_tracks.values():
            if rt_pos.get("side") == side and rt_pos.get("ref_result") == "止损":
                return True
        return False

    def _has_dup_active_ref(self, r: Runtime, side: str, price: float) -> bool:
        """D-036：同标的同方向仍有活跃参考跟踪且价差 < signal_dedup_pct 时，抑制同价位重复发单与邮件刷屏。"""
        dedup_pct = float(self.cfg.get("signal_dedup_pct", 0.005))
        if dedup_pct <= 0 or price <= 0:
            return False
        for rt_pos in r.ref_tracks.values():
            if rt_pos.get("ref_status") != "tracking":
                continue
            if rt_pos.get("side") != side:
                continue
            ref_px = float(rt_pos.get("fill") or 0)
            if ref_px > 0 and abs(price / ref_px - 1.0) < dedup_pct:
                return True
        return False

    def wake_ai(self, r: Runtime, op: str, last: pd.Series, now: datetime) -> None:
        side = rules.OPS[op]
        stat = (r.p.get("calib", {}).get("stats", {}) or {}).get(op)
        if stat is not None:
            stat = {**stat, "days": r.p["calib"].get("days_stats")}
        th = dict(r.p["historical_thresholds"])
        q = dict(self.quotes.get(r.code, {}))
        # 网络、新闻、模型调用全部放到锁外的 job 里；这里只复制一份不可变快照。
        row_snapshot = dict(r.row)
        checks_snapshot = copy.deepcopy(r.checks.get(op, []))
        trigger_price = float(q.get("最新价") or last.get("close") or 0)
        asked_at, day = now, self.date
        req_cfg = dict(self.cfg)
        req_model = str(req_cfg.get("model") or "")
        self.ai_calls += 1
        r.ai_busy = True
        r.log(now, f"{op} 触发 → 唤醒 AI 审核")

        def job():
            t0 = time.perf_counter()

            def done(raw, err, verdict, ctx=""):
                return {"op": op, "side": side, "ctx": ctx, "raw": raw, "err": err, "verdict": verdict,
                        "stat": stat, "row": row_snapshot, "asked_at": asked_at, "day": day,
                        "trigger_price": trigger_price, "model": req_model,
                        "elapsed_ms": int((time.perf_counter() - t0) * 1000)}

            try:
                news = feed.news(r.code, hours=24, limit=5)
                ctx = brain.build_context(asked_at.strftime("%H:%M"), r.p, op, side, row_snapshot,
                                          checks_snapshot, stat, q, news, th)
                raw, err = brain.ask(ctx, req_cfg)
                v = (brain.parse(raw, side, self.cfg["ai_min_score"], th["target_profit_rate"],
                                 th["hard_stop_loss"]) if raw else brain.Verdict(note=err or "AI 无回复"))
                return done(raw, err, v, ctx)
            except Exception as exc:
                # 后台任务自己兜底：异常也要走 collect，恢复 ai_busy 并进入失败冷却。
                err = f"{type(exc).__name__}: {str(exc)[:100]}"
                return done("", err, brain.Verdict(note=err))

        self.futures.append((r.code, self.pool.submit(job)))

    def collect(self, now: datetime | None = None) -> None:
        """回收 AI 结果；now 与 tick/evaluate 用同一个时钟，注入时钟回放时不能再用系统时间。"""
        now = now or datetime.now()
        keep = []
        for code, fut in self.futures:
            if not fut.done():
                keep.append((code, fut))
                continue
            r = self.rt[code]
            r.ai_busy = False
            try:
                res = fut.result()
                asked = res.get("asked_at") or now
                if res.get("day") != self.date or asked.date() != now.date():
                    r.log(now, "AI 结果跨日，已丢弃")
                    continue
                op = res["op"]
                r.last_wake[op] = now
                r.last_error[op] = bool(res.get("err"))
                fo = None
                if res.get("err"):
                    self.ai_available = False
                    self.last_ai_error = res["err"]
                    is_hard_err = live_brain.LiveShadow._is_immediate_failover_error(res["err"])
                    if is_hard_err:
                        fo = llm.apply_failover_plan(self.cfg, res["err"], channel="formal", now=now)
                        if fo:
                            self._handle_ai_failover(fo)
                    # D-051：429/402/401/403/404 硬故障且无可用备胎时切入长冷却（默认10分钟），
                    # 避免每分钟撞墙消耗每日 20 次配额；若切备成功仍保留 1 分钟短冷却让新模型快速复审。
                    r.last_hard_error[op] = bool(is_hard_err and fo is None)
                else:
                    self.ai_available = True
                    self.last_ai_error = ""
                    r.last_hard_error[op] = False
                self.last_ai_ms = res.get("elapsed_ms")
                res["failover_applied"] = bool(fo)
                self.on_verdict(r, res, now)
            except Exception as exc:
                logger.warning("处理 %s AI 结果失败: %s", code, exc)
                self.last_ai_error = f"{type(exc).__name__}: {str(exc)[:100]}"
        self.futures = keep

    def on_verdict(self, r: Runtime, res: dict, now: datetime) -> int:
        v: brain.Verdict = res["verdict"]
        side, row = res["side"], res["row"]
        q = self.quotes.get(r.code, {})
        price = float(q.get("最新价") or row.get("close") or 0)
        trigger = float(res.get("trigger_price") or price or 0)
        asked_at = res.get("asked_at") or now
        buy = side == "BUY_T"
        shares_hint = _default_shares(r.p)
        notional = costs.notional(self.cfg, price or trigger, shares_hint)
        cost_pct = costs.round_trip_pct(self.cfg, price or trigger, shares_hint, code=r.code)

        th_cfg = r.p.get("historical_thresholds") or {}
        tier = str((r.p.get("calib") or {}).get("tp_sl_tier") or "standard")
        cal_tp = float(th_cfg.get("target_profit_rate") or 0.011)
        cal_sl = float(th_cfg.get("hard_stop_loss") or 0.015)
        raw_tp = v.target_pct if (v.target_pct is not None and 0.003 <= v.target_pct <= 0.05) else None
        raw_sl = v.stop_pct if (v.stop_pct is not None and 0.003 <= v.stop_pct <= 0.05) else None
        # D-039：止损下限保护 —— 禁止 AI 把止损缩成 0.6%~0.9% 噪音线（low_amp >= 1.0%、standard >= 1.2%）
        sl_floor = min(cal_sl, 0.010 if tier == "low_amp" else 0.012)
        if raw_sl is not None and raw_sl < sl_floor:
            raw_sl = round(sl_floor, 4)
        if v.approved and v.stop_pct is not None and v.stop_pct < sl_floor:
            v.stop_pct = round(sl_floor, 4)
        # D-030 / D-040：分档止盈/止损双边合理夹紧 ——
        #   - low_amp：TP <= max(cal_tp*1.25, 0.90%)、SL <= max(cal_sl*1.15, 1.15%)；
        #   - standard：TP <= max(cal_tp, 1.10%)（防止 AI 擅自抬高止盈如 1.19% 差 2 分钱错失止盈反变止损）、
        #               SL <= max(cal_sl*1.15, 1.65%)；
        #   - 两档止盈下限 tp_floor = min(tp_cap, max(cost_pct + 0.30%, 0.55%))（仅对已过成本底线的目标生效，防压成 0.40% 鸡肋单）。
        if tier == "low_amp":
            tp_cap = max(cal_tp * 1.25, 0.009)
            sl_cap = max(cal_sl * 1.15, 0.0115)
        else:
            tp_cap = max(cal_tp, 0.011)
            sl_cap = max(cal_sl * 1.15, 0.0165)
        tp_floor = min(tp_cap, max(cost_pct + 0.0030, 0.0055))
        if raw_tp is not None:
            if raw_tp > tp_cap:
                raw_tp = round(tp_cap, 4)
            elif raw_tp > cost_pct + 0.001 and raw_tp < tp_floor:
                raw_tp = round(tp_floor, 4)
        if raw_sl is not None and raw_sl > sl_cap:
            raw_sl = round(sl_cap, 4)
        if v.approved:
            if v.target_pct is not None:
                if v.target_pct > tp_cap:
                    v.target_pct = round(tp_cap, 4)
                elif v.target_pct > cost_pct + 0.001 and v.target_pct < tp_floor:
                    v.target_pct = round(tp_floor, 4)
            if v.stop_pct is not None and v.stop_pct > sl_cap:
                v.stop_pct = round(sl_cap, 4)
        default_tp = float(raw_tp or cal_tp)
        default_sl = float(raw_sl or cal_sl)

        valid_until = asked_at + timedelta(minutes=self.cfg["pending_timeout_min"])
        max_drift = float(self.cfg.get("max_price_drift", 0.005))
        soft_drift_cap = max(max_drift * 2.0, 0.010)
        max_fav_drift = float(self.cfg.get("max_favorable_drift", 0.015))
        hard_fav_cap = max(max_fav_drift + 0.010, 0.025)
        # D-036：按方向区分不利追价漂移（BUY_T涨 / SELL_T跌）与有利漂移（SELL_T涨更高 / BUY_T跌更低）
        signed_drift = ((price / trigger - 1) if buy else (1 - price / trigger)) if (price and trigger) else 0.0
        adverse_drift = max(0.0, signed_drift)
        favorable_drift = max(0.0, -signed_drift)
        fatal_reason = ""
        soft_reason = ""
        if r.state != "IDLE":
            fatal_reason = "状态已变，信号作废"
        elif res.get("day") not in (None, self.date):
            fatal_reason = "AI 结果跨日，信号作废"
        elif not price or not trigger:
            fatal_reason = "缺少最新价，无法定止盈止损"
        elif not self._quote_fresh(q, now):
            fatal_reason = "行情快照已过期，信号作废"
        elif _limit_blocked(q, side):
            fatal_reason = "已到涨停/跌停，不追"
        elif (now - asked_at).total_seconds() > float(self.cfg.get("max_ai_latency_sec", 90)):
            fatal_reason = f"AI 耗时 {(now - asked_at).total_seconds():.0f} 秒，超过实时性上限"
        elif now >= valid_until:
            fatal_reason = "AI 返回时确认窗口已过"
        elif adverse_drift > soft_drift_cap:
            fatal_reason = f"价格已从 {trigger:.2f} 漂移到 {price:.2f}，超过追价与人工确认上限"
        elif adverse_drift > max_drift:
            soft_reason = f"价格已从 {trigger:.2f} 漂移到 {price:.2f}，超过自动追价上限（{max_drift:.2%}）"
        elif favorable_drift > hard_fav_cap:
            fatal_reason = f"价格已从 {trigger:.2f} 大幅异动到 {price:.2f}（有利漂移 {favorable_drift:.2%}），超过盘口风控上限"
        elif favorable_drift > max_fav_drift:
            soft_reason = f"价格已从 {trigger:.2f} 有利漂移到 {price:.2f}（{favorable_drift:.2%}），幅度较大请复核盘口"
        elif res.get("op") not in r.fired:
            grace_drift = float(self.cfg.get("op_lost_grace_drift") or 0.0)
            elapsed_sec = (now - asked_at).total_seconds()
            grace_ok = (
                grace_drift > 0
                and adverse_drift <= grace_drift
                and favorable_drift <= max(grace_drift * 3.0, 0.003)
                and elapsed_sec <= 35.0
            )
            if not grace_ok:
                soft_reason = "AI 返回时算子已不再成立（跨分钟波动）"

        hard_reason = fatal_reason or soft_reason
        cost_reason = ""
        eff_tp = v.target_pct if v.approved else default_tp
        if eff_tp is None or eff_tp <= cost_pct + 0.001:
            cost_reason = f"止盈 {eff_tp or 0:.2%} 不足以覆盖往返成本 {cost_pct:.2%}"

        reason = (hard_reason or cost_reason) if v.approved else ""
        approved = v.approved and not reason
        if reason:
            v.note = (v.note + "；" if v.note else "") + reason
        can_force = (
            (not approved)
            and (not fatal_reason)
            and (res.get("op") in rules.OPS)
            and (price > 0)
            and (default_tp > cost_pct + 0.001)
        )
        eff_force_tp = (v.target_pct or default_tp) if v.approved else default_tp
        eff_force_sl = (v.stop_pct or default_sl) if v.approved else default_sl
        tp = v.target_pct if approved else (eff_force_tp if can_force else None)
        sl = v.stop_pct if approved else (eff_force_sl if can_force else None)
        target = costs.round_price(price * (1 + tp if buy else 1 - tp), r.code) if tp else None
        stop = costs.round_price(price * (1 - sl if buy else 1 + sl), r.code) if sl else None
        breakeven_px = exit_rules.breakeven_price_for(price, side, cost_pct, self.cfg, code=r.code) if price > 0 else None
        stat = res["stat"] or {}
        bad_output = bool(res.get("raw")) and "不是JSON" in (v.note or "")
        ai_state = ("AI_UNAVAILABLE" if res.get("err") else
                    "AI_BAD_OUTPUT" if bad_output else
                    "REJECTED" if v.approved and not approved else "OK")
        if bad_output:
            self.ai_available = False
            self.last_ai_error = "AI 回复不是 JSON（已按 PASS 处理）"
        sid = journal.add_signal(
            self.db, ts=now.strftime("%Y-%m-%d %H:%M:%S"), date=now.strftime("%Y-%m-%d"), code=r.code,
            name=r.p["stock_name"], op=res["op"], side=side, price=price, target=target, stop=stop,
            valid_until=valid_until.strftime("%Y-%m-%d %H:%M:%S"), ai_action=v.action, ai_score=v.confidence,
            ai_reason=v.reason, ai_note=v.note, ai_raw=res["raw"], ai_error=res["err"], context=res["ctx"],
            hist_n=stat.get("n"), hist_win=stat.get("win_rate"), approved=int(approved), pushed=0,
            state="PENDING" if approved else "PASS", cost_pct=cost_pct, notional=notional,
            shares=shares_hint, ai_state=ai_state,
            asked_at=asked_at.strftime("%Y-%m-%d %H:%M:%S"), ai_ms=res.get("elapsed_ms"),
            model=str(res.get("model") or self.cfg.get("model") or ""))
        min_score = int(self.cfg.get("ai_min_score", 60))
        explicit_pass_high = (not v.approved) and (v.action == "PASS") and (int(v.confidence or 0) >= min_score)
        r.verdict = {"id": sid, "time": now.strftime("%H:%M:%S"), "op": res["op"], "side": side, **v.to_dict(),
                     "approved": approved, "can_force_confirm": can_force, "price": price,
                     "target": target, "stop": stop, "tp": tp, "sl": sl, "shares": shares_hint,
                     "breakeven_price": breakeven_px,
                     "expires": valid_until.strftime("%H:%M:%S"), "expires_dt": valid_until,
                     "cost_pct": cost_pct, "notional": notional, "ai_state": ai_state,
                     "ai_min_score": min_score}
        if not approved:
            if can_force:
                ai_failed = bool(res.get("err")) or bad_output
                if ai_failed:
                    r.log(now, f"规则触发 · 正式 AI 不可用（降级预警，可人工确认）：{res.get('err') or v.note}")
                elif v.approved and soft_reason:
                    r.log(now, f"规则+AI达标（{v.confidence}分）· 复核预警（可人工确认）：{soft_reason}")
                elif explicit_pass_high:
                    r.log(now, f"规则触发 · AI 主动否决（PASS，参考分 {v.confidence}，可人工确认）：{v.reason or v.note}")
                else:
                    r.log(now, f"规则触发 · AI 低分预警（{v.confidence}分，可人工确认）：{v.reason or v.note}")
                if bool(self.cfg.get("notify_on_rule_pass", True)):
                    if not ai_failed:
                        warn_msg = notify.rule_warn_message({
                            "name": r.p["stock_name"], "code": r.code, "side": side, "op": res["op"],
                            "price": price, "target": target, "stop": stop, "breakeven_price": breakeven_px,
                            "dev": row.get("dev") or 0.0,
                            "spread": (row.get("l_chg") or 0.0) - (row.get("chg") or 0.0),
                            "score": v.confidence, "reason": v.reason or v.note,
                            "valid_until": valid_until.strftime("%H:%M"),
                            "shares": shares_hint, "notional": notional,
                            "ai_approved": v.approved, "ai_action": v.action, "ai_min_score": min_score,
                            "soft_reason": soft_reason,
                        })
                        self._send(now, warn_msg, signal_id=sid)
                    elif not res.get("failover_applied"):
                        # D-051：AI 不可用且未能自动切备时，按同标的同算子冷却期发送单次规则降级预警，防零通知漏看又防刷屏
                        warn_cd = float(self.cfg.get("ai_cooldown_min", 10))
                        prev_warn = r.last_ai_err_warn.get(res["op"])
                        if prev_warn is None or (now - prev_warn) >= timedelta(minutes=warn_cd):
                            r.last_ai_err_warn[res["op"]] = now
                            warn_msg = notify.rule_warn_message({
                                "name": r.p["stock_name"], "code": r.code, "side": side, "op": res["op"],
                                "price": price, "target": target, "stop": stop, "breakeven_price": breakeven_px,
                                "dev": row.get("dev") or 0.0,
                                "spread": (row.get("l_chg") or 0.0) - (row.get("chg") or 0.0),
                                "score": 0, "reason": v.note or res.get("err") or "正式 AI 不可用",
                                "valid_until": valid_until.strftime("%H:%M"),
                                "shares": shares_hint, "notional": notional,
                                "ai_approved": False, "ai_action": "PASS", "ai_min_score": min_score,
                                "ai_unavailable": True, "ai_error": res.get("err") or v.note,
                            })
                            self._send(now, warn_msg, signal_id=sid)
            else:
                r.log(now, f"AI 否决/失效（{v.confidence}分）：{v.reason or v.note}")
            return sid
        r.state = "PENDING"
        r.signal_count += 1
        r.pending = {"id": sid, "side": side, "op": res["op"], "price": price, "target": target, "stop": stop,
                     "shares": shares_hint, "notional": notional, "cost_pct": cost_pct,
                     "breakeven_price": breakeven_px,
                     "expires": valid_until.strftime("%H:%M:%S"), "expires_dt": valid_until, "tp": tp, "sl": sl}
        # D-032 (1A)：正式放行信号立即挂起后台参考动态跟踪；用户点确认则升级为实盘精确陪跑，点放弃则立即终止
        if target and stop and price > 0:
            ref_pos = exit_rules.init_position_state(
                sid=sid, code=r.code, side=side, op=res["op"],
                fill=price, shares=shares_hint, target=target, stop=stop,
                cost_pct=cost_pct, cfg=self.cfg, now=now,
                hang_price=target, tp_sl_tier=tier,
            )
            ref_pos["_kind"] = "ref"
            ref_pos["is_reference"] = True
            ref_pos["ref_status"] = "tracking"
            r.ref_tracks[sid] = ref_pos
            try:
                journal.update_signal(self.db, sid, exit_meta_json=exit_rules.serialize_meta(ref_pos))
            except Exception as exc:
                logger.debug("初始化信号参考跟踪持久化跳过 #%s: %s", sid, exc)
        r.log(now, f"AI 批准 {v.confidence} 分 → 推送，等你确认（{valid_until:%H:%M:%S} 前）")
        msg = notify.signal_message({
            "name": r.p["stock_name"], "code": r.code, "side": side, "op": res["op"], "price": price,
            "target": target, "stop": stop, "breakeven_price": breakeven_px, "dev": row.get("dev") or 0.0,
            "spread": (row.get("l_chg") or 0.0) - (row.get("chg") or 0.0),
            "win_rate": stat.get("win_rate"), "hist_n": stat.get("n", 0), "score": v.confidence,
            "reason": v.reason, "valid_until": valid_until.strftime("%H:%M"),
            "shares": shares_hint, "cost_pct": cost_pct, "notional": notional,
            "out_of_sample": (r.p.get("calib", {}) or {}).get("out_of_sample")})
        self._send(now, msg, signal_id=sid)
        return sid

    def _deliver(self, now: datetime, msg: dict, only: str | None = None,
                 signal_id: int | None = None, digest_date: str | None = None) -> list[dict]:
        try:
            res = notify.send(self.cfg, msg, only)
        except Exception as exc:
            res = [{"channel": "通知", "ok": False, "ms": 0,
                    "error": f"{type(exc).__name__}: {str(exc)[:120]}"}]
        try:
            journal.add_push_log(self.db, now.strftime("%Y-%m-%d %H:%M:%S"), msg["title"], res)
        except Exception as exc:
            logger.warning("写入推送日志失败: %s", exc)
        if signal_id is not None:
            journal.update_signal(self.db, signal_id, pushed=int(any(r["ok"] for r in res)))
        if digest_date:
            # 没配置任何外部通道时，终端/页面就是唯一投递目标；不能因此整晚重试。
            ok = bool(any(r["ok"] for r in res)) or not res
            err = "" if ok else "; ".join(
                f"{r.get('channel', '通道')}: {r.get('error', '失败')}" for r in res)[:240]
            if ok and not res:
                err = "未配置推送通道，仅终端/页面显示"
            try:
                journal.finish_daily_digest(self.db, digest_date, ok, err, now)
            except Exception as exc:
                logger.warning("写入日小结投递状态失败: %s", exc)
            finally:
                with self.lock:
                    self._digest_inflight = False
                    if not ok:
                        row = journal.daily_digest(self.db, digest_date) or {}
                        attempts = max(1, int(row.get("attempts") or 1))
                        delay = DAILY_DIGEST_RETRY_DELAYS[
                            min(attempts - 1, len(DAILY_DIGEST_RETRY_DELAYS) - 1)]
                        self._digest_retry_at = time.time() + delay
            if not ok:
                logger.warning("日小结投递失败（%s），将按退避重试: %s", digest_date, err)
        return res

    def _send(self, now: datetime, msg: dict, only: str | None = None,
              signal_id: int | None = None, digest_date: str | None = None) -> list[dict]:
        # tick 持有锁时只入队，锁释放后由 push worker 发送；测试/CLI 直接调用则同步发送。
        if self._in_tick:
            self.outbox.append((now, msg, only, signal_id, digest_date))
            return []
        return self._deliver(now, msg, only, signal_id, digest_date)

    def _send_async(self, now: datetime, msg: dict, signal_id: int | None = None) -> None:
        """网页按钮触发的邮件提醒：线上异步入队免卡顿，单测同步落盘防竞态。"""
        if self._async_api_push:
            self._last_push_future = self.push_pool.submit(self._deliver, now, msg, None, signal_id, None)
        else:
            self._deliver(now, msg, None, signal_id, None)

    def _build_exit_msg(
        self,
        r: Runtime,
        pos: dict,
        title: str,
        text: str,
        color: str = "blue",
        *,
        price: float | None = None,
        badge: str = "持仓动态提醒",
        hero_price: float | None = None,
        action_title: str = "现在怎么做",
    ) -> dict:
        buy = pos.get("side") == "BUY_T"
        fill = float(pos.get("fill") or 0.0)
        cur_px = float(price) if (price and float(price) > 0) else _num((self.quotes.get(r.code) or {}).get("最新价"), 4)
        net_pct = None
        if cur_px and fill > 0:
            gross = (cur_px / fill - 1.0) if buy else (1.0 - cur_px / fill)
            net_pct = gross - float(pos.get("cost_pct") or 0.0)
        return notify.exit_alert_message({
            "code": r.code,
            "name": r.p["stock_name"],
            "side": pos.get("side"),
            "op": pos.get("op"),
            "title": title,
            "badge": badge,
            "color": color,
            "text": text,
            "action_title": action_title,
            "action_text": text,
            "price": cur_px,
            "hero_price": hero_price if hero_price is not None else (pos.get("suggested_hang") or cur_px or pos.get("hang_price")),
            "fill": fill,
            "shares": pos.get("shares"),
            "hang_price": pos.get("hang_price") or pos.get("target"),
            "suggested_hang": pos.get("suggested_hang"),
            "active_stop": pos.get("active_stop") or pos.get("stop"),
            "breakeven_price": pos.get("breakeven_price"),
            "breakeven_armed": bool(pos.get("breakeven_armed")),
            "mode": pos.get("mode") or "prehang",
            "stage_label": pos.get("stage_label") or "持仓陪跑",
            "cost_pct": pos.get("cost_pct"),
            "peak_price": pos.get("peak_price"),
            "peak_fav_pct": pos.get("peak_fav_pct"),
            "net_pct": net_pct,
        })

    def flush_outbox(self) -> None:
        items, self.outbox = self.outbox, []
        for now, msg, only, sid, digest_date in items:
            self.push_pool.submit(self._deliver, now, msg, only, sid, digest_date)

    # ------------------------------------------------------------------ #
    # 状态机
    # ------------------------------------------------------------------ #
    def _expire_pending(self, r: Runtime, now: datetime) -> None:
        if not r.pending:
            return
        sid = r.pending["id"]
        journal.update_signal(self.db, sid, state="未确认")
        if sid in r.ref_tracks and r.ref_tracks[sid].get("ref_status") == "tracking":
            r.log(now, "3 分钟未确认，状态回到 IDLE（后台继续按触发价参考跟踪；随时可在台账点「我跟了这笔」或「不再跟踪」）")
        else:
            r.log(now, "3 分钟没确认成交，放弃这次信号，回到 IDLE")
        r.pending, r.state = None, "IDLE"

    def manage(self, now: datetime) -> None:
        t = hm(now.strftime("%H:%M"))
        force_hm = hm(self.cfg["force_close_at"])
        for r in self.rt.values():
            q = self.quotes.get(r.code, {})
            fresh = self._quote_fresh(q, now)
            price = float(q.get("最新价") or 0)
            if r.state == "PENDING" and r.pending:
                expires = r.pending.get("expires_dt")
                if expires is not None and now >= expires:
                    self._expire_pending(r, now)
                elif expires is None and now.strftime("%H:%M:%S") >= r.pending.get("expires", "99:99:99"):
                    # 旧 PENDING（升级前创建）没有 expires_dt，退回字符串比较。
                    self._expire_pending(r, now)
                if r.ref_tracks and (fresh or t >= force_hm):
                    self._manage_ref_tracks(r, price, t, now, quote_fresh=fresh)
                continue
            if r.state == "IN_POSITION" and r.position:
                if fresh:
                    self._manage_position(r, price, t, now, quote_fresh=True)
                elif t >= force_hm:
                    # 行情断了也要按时触发尾盘守卫/留仓提醒，但不能假装知道现价。
                    self._manage_position(r, 0.0, t, now, quote_fresh=False)
            if r.overnight_positions:
                if fresh or t >= force_hm:
                    self._manage_overnight_positions(r, price, t, now, quote_fresh=fresh)
            if r.ref_tracks and (fresh or t >= force_hm):
                self._manage_ref_tracks(r, price, t, now, quote_fresh=fresh)

    def _manage_ref_tracks(self, r: Runtime, price: float, t: int, now: datetime,
                           quote_fresh: bool = True) -> None:
        """D-032 (1A)：未确认正式放行信号的自动参考动态跟踪（按触发价推演，发 [参考跟踪] 邮件，不污染实盘账单）。"""
        name = r.p["stock_name"]
        tier = str((r.p.get("calib") or {}).get("tp_sl_tier") or "standard")
        force_hm = hm(self.cfg["force_close_at"])
        push_on = bool(self.cfg.get("ref_track_enabled", True))
        cur_pos_id = int(r.position.get("id") or 0) if r.position else 0
        badge_map = {
            "PROTECT_ARMED": "参考跟踪·保本已锁定",
            "AMEND_NEAR_HIGH": "参考跟踪·建议改挂",
            "OFFER_TRAIL": "参考跟踪·可转追踪",
            "DEGRADE_WEAK": "参考跟踪·偏弱降级",
        }
        for sid, rt_pos in list(r.ref_tracks.items()):
            if int(sid) == cur_pos_id:
                r.ref_tracks.pop(sid, None)
                continue
            if rt_pos.get("ref_status") != "tracking":
                continue
            exit_rules.ensure_position_fields(rt_pos, self.cfg, code=r.code, tp_sl_tier=tier, now=now)
            dec = costs.tick_decimals(r.code)
            ref_hint = (
                f"\n（本消息基于信号 #{sid} 触发价 ¥{float(rt_pos['fill']):.{dec}f} 自动推演；"
                f"若已按其他价格成交，请回工作台「06 今日信号」点【我跟了这笔】填实价切精确陪跑；未参与点【不再跟踪】即停发）"
            )
            changed = False
            if quote_fresh and price > 0:
                ev = exit_rules.evaluate_position(
                    rt_pos, price, self.quotes.get(r.code), r.row, self.cfg, now,
                    name=name, is_overnight=False,
                )
                changed = bool(ev.get("changed"))
                for item in ev.get("events", []):
                    r.log(now, f"参考跟踪 #{sid}：{item['text']}")
                    if push_on:
                        hero = rt_pos.get("suggested_hang") if item["key"] in ("AMEND_NEAR_HIGH", "DEGRADE_WEAK") else (
                            rt_pos.get("breakeven_price") if item["key"] == "PROTECT_ARMED" else price
                        )
                        ref_title = f"[参考跟踪] {item['title']}"
                        msg = self._build_exit_msg(
                            r, rt_pos, ref_title, item["text"] + ref_hint, item.get("color") or "blue",
                            price=price, badge=badge_map.get(item["key"], "参考跟踪提醒"),
                            hero_price=hero, action_title="参考操作建议（未确认单自动推演）",
                        )
                        self._send(now, msg)
                if ev.get("close_result"):
                    res_lbl = ev["close_result"]
                    settle_px = float(rt_pos.get("hang_price") or price) if res_lbl == "止盈" else price
                    rt_pos["ref_status"] = "ended"
                    rt_pos["ref_result"] = res_lbl
                    if res_lbl == "止损" and rt_pos.get("side") in ("BUY_T", "SELL_T"):
                        r.sl_blocked_sides.add(rt_pos["side"])
                    rt_pos["ref_close_price"] = costs.round_price(settle_px, r.code)
                    rt_pos["ref_close_at"] = now.strftime("%Y-%m-%d %H:%M:%S")
                    rt_pos["advice_text"] = f"参考跟踪已收尾：{res_lbl} @ ¥{rt_pos['ref_close_price']:.{dec}f}"
                    r.log(now, f"参考跟踪 #{sid} 触发{res_lbl} @ ¥{rt_pos['ref_close_price']:.{dec}f}")
                    if push_on:
                        ref_title = f"[参考跟踪] {ev['close_title'] or f'{name} {res_lbl}'}"
                        msg = self._build_exit_msg(
                            r, rt_pos, ref_title, ev["close_text"] + ref_hint,
                            ev.get("close_color") or ("red" if "止盈" in res_lbl else "grey"),
                            price=price, badge=f"参考跟踪·{res_lbl}",
                            hero_price=rt_pos["ref_close_price"],
                            action_title="参考出场提醒（如已跟单请核对券商）",
                        )
                        self._send(now, msg)
                    changed = True
            if rt_pos.get("ref_status") == "tracking" and t >= force_hm:
                rt_pos["ref_status"] = "eod"
                rt_pos["ref_result"] = "尾盘未破止损"
                rt_pos["advice_text"] = f"{self.cfg['force_close_at']} 参考跟踪日内结束（未破止损；如实盘留仓请点「我跟了这笔」转隔夜护栏）"
                changed = True
            if changed:
                try:
                    journal.update_signal(self.db, sid, exit_meta_json=exit_rules.serialize_meta(rt_pos))
                except Exception as exc:
                    logger.debug("持久化参考跟踪状态跳过 #%s: %s", sid, exc)

    def _enter_pending_close(
        self,
        r: Runtime,
        pos: dict,
        result: str,
        push_title: str,
        text: str,
        color: str,
        price: float,
        now: datetime,
        *,
        is_overnight: bool = False,
    ) -> None:
        """D-032 (2A)：需用户手动去券商撤单平仓的出场（保本/移动止盈/硬止损）进入待确认平仓态，发邮件但不擅自清空持仓。"""
        dec = costs.tick_decimals(r.code)
        px_r = costs.round_price(price, r.code) if price and price > 0 else None
        pos["pending_close"] = {
            "reason": result,
            "trigger_price": px_r,
            "triggered_at": now.strftime("%Y-%m-%d %H:%M:%S"),
            "title": push_title,
            "text": text,
            "color": color,
        }
        pos["stage"] = "EXIT_PENDING"
        pos["stage_label"] = f"待确认平仓 · {result}"
        pos["advice_code"] = "EXIT_PENDING"
        px_s = f"¥{px_r:.{dec}f}" if px_r else "--"
        pos["advice_text"] = (
            f"已触发【{result}】（触发价 {px_s}）：请去券商撤掉原限价单并平仓，成交后点下方「确认已平仓」记账；"
            f"若盘中未平可点「我没平·继续盯盘」。"
        )
        pos.setdefault("exit_history", []).append({
            "t": now.strftime("%H:%M:%S"),
            "event": f"PENDING_CLOSE_{result}",
            "text": f"触发{result} @ {px_s}，待确认平仓",
        })
        try:
            journal.update_signal(self.db, pos["id"], exit_meta_json=exit_rules.serialize_meta(pos))
        except Exception as exc:
            logger.debug("持久化待确认平仓状态跳过 #%s: %s", pos.get("id"), exc)
        tag = "（隔夜）" if is_overnight else ""
        r.log(now, f"{result}{tag}触发（待你确认平仓）：{text}")
        mail_txt = text + "\n（本单需在券商手动撤原单并平仓，成交后回工作台点一下【确认已平仓】即可按实价结账；若未平可点【我没平·继续盯盘】）"
        msg = self._build_exit_msg(
            r, pos, push_title or f"⚠️ {r.p['stock_name']} {result}",
            mail_txt, color or ("red" if "止盈" in result else "grey"),
            price=px_r, badge=f"{'隔夜' if is_overnight else ''}{result}·待确认",
            hero_price=px_r or pos.get("active_stop"),
            action_title="立即去券商撤单平仓，平完回工作台确认",
        )
        self._send(now, msg)

    def _manage_position(self, r: Runtime, price: float, t: int, now: datetime,
                         quote_fresh: bool = True) -> None:
        pos = r.position
        buy = pos["side"] == "BUY_T"
        name = r.p["stock_name"]
        tier = str((r.p.get("calib") or {}).get("tp_sl_tier") or "standard")
        exit_rules.ensure_position_fields(pos, self.cfg, code=r.code, tp_sl_tier=tier, now=now)
        result = text = push_title = color = None

        if quote_fresh and price > 0:
            ev = exit_rules.evaluate_position(
                pos, price, self.quotes.get(r.code), r.row, self.cfg, now,
                name=name, is_overnight=False,
            )
            badge_map = {
                "PROTECT_ARMED": "保本防守已锁定",
                "AMEND_NEAR_HIGH": "冲高受阻·建议改挂",
                "OFFER_TRAIL": "强脉冲·可转追踪",
                "DEGRADE_WEAK": "偏弱久盘·建议降级",
                "PENDING_HIT_TARGET": "重破原预挂止盈价",
            }
            for item in ev.get("events", []):
                r.log(now, f"动态出场：{item['text']}")
                hero = pos.get("suggested_hang") if item["key"] in ("AMEND_NEAR_HIGH", "DEGRADE_WEAK") else (
                    pos.get("breakeven_price") if item["key"] == "PROTECT_ARMED" else (
                        pos.get("hang_price") if item["key"] == "PENDING_HIT_TARGET" else price
                    )
                )
                msg = self._build_exit_msg(
                    r, pos, item["title"], item["text"], item.get("color") or "blue",
                    price=price, badge=badge_map.get(item["key"], "持仓动态提醒"),
                    hero_price=hero,
                )
                self._send(now, msg)
            if ev.get("close_result"):
                result = ev["close_result"]
                text = ev["close_text"]
                push_title = ev["close_title"]
                color = ev["close_color"]
            elif ev.get("changed"):
                try:
                    journal.update_signal(self.db, pos["id"], exit_meta_json=exit_rules.serialize_meta(pos))
                except Exception as exc:
                    logger.debug("持久化持仓动态状态跳过 #%s: %s", pos.get("id"), exc)

        if not result and not pos.get("pending_close") and t >= hm(self.cfg["force_close_at"]):
            if bool(self.cfg.get("overnight_hold_enabled", True)):
                if not pos.get("overnight_notified"):
                    pos["overnight_notified"] = True
                    ov_stop_px, eff_ov_sl = self._overnight_stop_for(pos["fill"], pos["side"], pos.get("stop"), code=r.code)
                    pos["overnight_stop"] = ov_stop_px
                    sl_start_at = str(self.cfg.get("overnight_sl_start_at") or "09:40")
                    max_days = max(1, int(self.cfg.get("overnight_max_days", 2)))
                    px = f"现价 {price:.2f}，" if quote_fresh else "行情快照已过期，无法确认现价，"
                    weak = bool((r.p.get("calib") or {}).get("weak_reversion"))
                    weak_hint = "；⚠ 该标的近期均值回归偏弱，也可酌情手动了结" if weak else ""
                    hang_px = float(pos.get("hang_price") or pos["target"])
                    text = (f"{self.cfg['force_close_at']} 尾盘未触发硬止损，按三段式护栏留仓跨日接回：{px}"
                            f"止盈挂单 ¥{hang_px:.{costs.tick_decimals(r.code)}f} 次日起全天有效，{sl_start_at} 后启用隔夜宽止损 "
                            f"¥{ov_stop_px:.{costs.tick_decimals(r.code)}f}（-{eff_ov_sl:.1%}），最多持有 {max_days} 个交易日{weak_hint}")
                    r.log(now, f"尾盘留仓跨日：{text}")
                    try:
                        journal.update_signal(self.db, pos["id"], exit_meta_json=exit_rules.serialize_meta(pos))
                    except Exception:
                        pass
                    self._send(now, notify.plain_message(f"🌙 {name} 尾盘留仓跨日接回", text, "blue"))
                return
            result = "尾盘了结"
            px = f"现价 {price:.2f}，" if quote_fresh else "行情快照已过期，无法确认现价，"
            text = f"{self.cfg['force_close_at']} 尾盘强平：{px}没到止盈也要" \
                   f"{'卖出原有底仓的同等股数' if buy else '买回今天卖掉的'}筹码，收盘净仓位必须和早上一样"
            push_title = f"⚠️ {name} {result}"
            color = "orange"
        if not result:
            return
        # D-032 (2A)：保本止盈/移动止盈/硬止损需手动撤单平仓，进入待确认平仓态；预挂止盈自动免报备结单
        if result == "止损" and pos.get("side") in ("BUY_T", "SELL_T"):
            r.sl_blocked_sides.add(pos["side"])
        if result in ("保护止盈", "移动止盈", "止损") and bool(self.cfg.get("exit_confirm_manual_close", True)):
            self._enter_pending_close(r, pos, result, push_title, text, color, price, now, is_overnight=False)
            return
        settle_px = (
            float(pos.get("hang_price") or price)
            if (result == "止盈" and quote_fresh and price > 0)
            else (price if quote_fresh and price > 0 else None)
        )
        journal.update_signal(self.db, pos["id"], state=result,
                              close_price=settle_px,
                              close_at=now.strftime("%Y-%m-%d %H:%M:%S"),
                              exit_meta_json=exit_rules.serialize_meta(pos))
        r.log(now, f"{result}：{text}")
        close_msg = self._build_exit_msg(
            r, pos, push_title or f"{'✅' if '止盈' in result else '⚠️'} {name} {result}",
            text, color or {"止盈": "red", "保护止盈": "red", "移动止盈": "red", "止损": "grey", "尾盘了结": "orange"}.get(result, "blue"),
            price=price if quote_fresh and price > 0 else None,
            badge=f"{result}·自动结单" if result == "止盈" else result,
            hero_price=settle_px or pos.get("hang_price"),
            action_title="预挂单应已成交（无需报备，若未成交可去台账恢复盯盘）" if result == "止盈" else "立即执行了结",
        )
        r.position = None
        r.state = "DONE_TODAY" if r.t_count >= self.cfg["max_t_per_day"] else "IDLE"
        self._send(now, close_msg)

    def _manage_overnight_positions(self, r: Runtime, price: float, t: int, now: datetime,
                                    quote_fresh: bool = True) -> None:
        if not bool(self.cfg.get("overnight_hold_enabled", True)):
            return
        name = r.p["stock_name"]
        tier = str((r.p.get("calib") or {}).get("tp_sl_tier") or "standard")
        force_at = str(self.cfg.get("force_close_at") or "14:52")
        force_hm = hm(force_at)
        for ov in list(r.overnight_positions):
            buy = ov["side"] == "BUY_T"
            exit_rules.ensure_position_fields(ov, self.cfg, code=r.code, tp_sl_tier=tier, now=now)
            ov_stop = float(ov.get("overnight_stop") or ov.get("stop") or 0)
            days_held = int(ov.get("days_held") or 1)
            max_days = max(1, int(ov.get("max_days") or self.cfg.get("overnight_max_days", 2)))
            sl_start_at = str(ov.get("sl_start_at") or self.cfg.get("overnight_sl_start_at") or "09:40")
            sl_start_hm = hm(sl_start_at)
            result = text = push_title = color = None

            if quote_fresh and price > 0:
                ev = exit_rules.evaluate_position(
                    ov, price, self.quotes.get(r.code), r.row, self.cfg, now,
                    name=name, is_overnight=True, sl_start_hm=sl_start_hm, overnight_stop=ov_stop,
                )
                for item in ev.get("events", []):
                    r.log(now, f"隔夜动态出场 #{ov['id']}：{item['text']}")
                    msg = self._build_exit_msg(
                        r, ov, item["title"], item["text"], item.get("color") or "blue",
                        price=price, badge="隔夜动态提醒",
                    )
                    self._send(now, msg)
                if ev.get("close_result"):
                    result = ev["close_result"]
                    text = ev["close_text"]
                    push_title = ev["close_title"]
                    color = ev["close_color"]
                elif ev.get("changed"):
                    try:
                        journal.update_signal(self.db, ov["id"], exit_meta_json=exit_rules.serialize_meta(ov))
                    except Exception:
                        pass

            if not result and not ov.get("pending_close") and days_held >= max_days and t >= force_hm:
                result = "尾盘了结"
                px = f"现价 {price:.2f}，" if quote_fresh else "行情快照已过期，无法确认现价，"
                text = (f"隔夜单 #{ov['id']} 已跨满 {days_held}/{max_days} 个交易日且到 {force_at} 限时：{px}"
                        f"请{'卖出' if buy else '买回'}未平仓筹码，避免无限期占资锁死")
                push_title = f"⚠️ {name} 隔夜限时了结"
                color = "orange"
            elif not result and not ov.get("pending_close") and days_held < max_days and t >= force_hm and not ov.get("eod_notified"):
                ov["eod_notified"] = True
                r.log(now, f"隔夜单 #{ov['id']} 第{days_held}/{max_days}日尾盘仍未触发止盈/宽止损，继续结转至下一交易日")
            if not result:
                continue
            if result in ("保护止盈", "移动止盈", "止损") and bool(self.cfg.get("exit_confirm_manual_close", True)):
                self._enter_pending_close(r, ov, result, push_title, text, color, price, now, is_overnight=True)
                continue
            settle_px = (
                float(ov.get("hang_price") or price)
                if (result == "止盈" and quote_fresh and price > 0)
                else (price if quote_fresh and price > 0 else None)
            )
            journal.update_signal(self.db, ov["id"], state=result,
                                  close_price=settle_px,
                                  close_at=now.strftime("%Y-%m-%d %H:%M:%S"),
                                  exit_meta_json=exit_rules.serialize_meta(ov))
            r.overnight_positions = [x for x in r.overnight_positions if x.get("id") != ov["id"]]
            r.log(now, f"{result}（隔夜）：{text}")
            color = color or {"止盈": "red", "保护止盈": "red", "移动止盈": "red", "止损": "grey", "尾盘了结": "orange"}.get(result, "blue")
            ov_msg = self._build_exit_msg(
                r, ov, push_title, text, color,
                price=price if quote_fresh and price > 0 else None,
                badge=f"隔夜{result}",
                hero_price=settle_px or ov.get("hang_price"),
                action_title="预挂单应已成交（无需报备）" if result == "止盈" else "隔夜单立即处理",
            )
            self._send(now, ov_msg)

    # 网页上的操作 ------------------------------------------------------------
    def confirm(self, sid: int, price: float | None = None, shares: int | None = None,
                now: datetime | None = None, hang_price: float | None = None) -> str:
        now = now or datetime.now()
        with self.lock:
            for r in self.rt.values():
                if r.state == "PENDING" and r.pending and r.pending["id"] == sid:
                    src, is_forced = r.pending, False
                elif (r.state == "IDLE" and r.verdict and r.verdict.get("id") == sid
                      and r.verdict.get("can_force_confirm")):
                    src, is_forced = r.verdict, True
                else:
                    continue
                expires = src.get("expires_dt")
                if expires is not None and now >= expires:
                    if is_forced:
                        r.verdict["can_force_confirm"] = False
                        return "这条预警确认窗口已过，等下一次，不要追"
                    self._expire_pending(r, now)
                    return "这条信号已过期，等下一次，不要追"
                raw_sh = shares if shares is not None else (src.get("shares") or _default_shares(r.p))
                eff_shares = int(raw_sh) if raw_sh is not None else None
                if eff_shares is not None and (eff_shares <= 0 or eff_shares % 100):
                    return "股数必须是 100 的整数倍"
                bank = int(r.p.get("base_volume") or 0)
                if eff_shares is not None and bank and eff_shares > bank:
                    return f"股数超过底仓 {bank} 股"
                fill = float(price or src["price"])
                buy = src["side"] == "BUY_T"
                tp, sl = src["tp"], src["sl"]
                cost_pct = costs.round_trip_pct(self.cfg, fill, eff_shares, code=r.code)
                notional = costs.notional(self.cfg, fill, eff_shares)
                if tp is None or tp <= cost_pct + 0.001:
                    # 股数太小，最低佣金会把止盈整个吃掉 —— 这种单子不该成交。
                    size = f"{eff_shares} 股" if eff_shares else "默认名义金额"
                    return (f"按{size}算，往返成本 {cost_pct:.2%} 已经吃掉 "
                            f"{tp or 0:.2%} 止盈，这一单别做")
                target_px = costs.round_price(fill * (1 + tp if buy else 1 - tp), r.code)
                stop_px = costs.round_price(fill * (1 - sl if buy else 1 + sl), r.code)
                if hang_price is not None and float(hang_price) > 0:
                    hp_r = costs.round_price(float(hang_price), r.code)
                    if buy and hp_r <= stop_px:
                        return f"预挂单价 ¥{hp_r:.{costs.tick_decimals(r.code)}f} 不能低于止损价 ¥{stop_px:.{costs.tick_decimals(r.code)}f}"
                    if (not buy) and hp_r >= stop_px:
                        return f"预挂单价 ¥{hp_r:.{costs.tick_decimals(r.code)}f} 不能高于止损价 ¥{stop_px:.{costs.tick_decimals(r.code)}f}"
                tier = str((r.p.get("calib") or {}).get("tp_sl_tier") or "standard")
                r.position = exit_rules.init_position_state(
                    sid=sid, code=r.code, side=src["side"], op=src.get("op"),
                    fill=fill, shares=eff_shares, target=target_px, stop=stop_px,
                    cost_pct=cost_pct, cfg=self.cfg, now=now,
                    hang_price=hang_price, tp_sl_tier=tier,
                )
                r.state = "IN_POSITION"
                r.t_count += 1
                r.ref_tracks.pop(sid, None)
                extra_db = {}
                if is_forced:
                    r.verdict["can_force_confirm"] = False
                    r.verdict["approved"] = True
                    r.signal_count += 1
                    extra_db["approved"] = 1
                else:
                    r.pending = None
                journal.update_signal(self.db, sid, fill_price=fill, fill_at=now.strftime("%Y-%m-%d %H:%M:%S"),
                                      state="IN_POSITION", shares=eff_shares, cost_pct=cost_pct,
                                      notional=notional, target=r.position["hang_price"], stop=stop_px,
                                      exit_meta_json=exit_rules.serialize_meta(r.position), **extra_db)
                tail_rule = (
                    f"{self.cfg['force_close_at']} 未破止损留仓跨日"
                    if self.cfg.get("overnight_hold_enabled", True)
                    else f"{self.cfg['force_close_at']} 强平"
                )
                dec = costs.tick_decimals(r.code)
                prefix = "你人工忽略AI低分确认已成交" if is_forced else "你确认已成交"
                qty_s = exit_rules.fmt_lots_shares(eff_shares) if eff_shares else ""
                size_txt = f"（{qty_s} · ¥{notional:,.0f} · 真实费率 {cost_pct:.2%}）" if eff_shares else ""
                r.log(now, f"{prefix} @ {fill:.{dec}f}{size_txt}，进入动态持仓陪跑：预挂 {r.position['hang_price']:.{dec}f} / "
                           f"保本位 {r.position['breakeven_price']:.{dec}f} / 止损 {r.position['stop']:.{dec}f} / {tail_rule}")
                act = "卖出" if buy else "买回"
                confirm_msg = self._build_exit_msg(
                    r, r.position,
                    f"📌 [持仓陪跑已开启] {r.p['stock_name']} ({r.code}) · 预挂 ¥{r.position['hang_price']:.{dec}f}",
                    f"已按成交价 ¥{fill:.{dec}f}（{qty_s or '默认仓位'} · 真实费率 {cost_pct:.2%}）建仓。"
                    f"请在券商预挂 ¥{r.position['hang_price']:.{dec}f} 的限价{act}单（0滑点）；"
                    f"浮盈达 +{r.position['arm_pct']:.2%} 后系统将发邮件通知锁定保本位 ¥{r.position['breakeven_price']:.{dec}f}，"
                    f"硬止损 ¥{r.position['stop']:.{dec}f}。",
                    color="blue", price=fill, badge="持仓陪跑开启",
                    hero_price=r.position["hang_price"], action_title="立即去券商预挂限价单",
                )
                self._send_async(now, confirm_msg)
                return "ok"
        return "这条信号已经不在待确认状态"

    def follow_signal(
        self,
        sid: int,
        price: float,
        shares: int,
        hang_price: float | None = None,
        stop_price: float | None = None,
        now: datetime | None = None,
    ) -> str:
        """D-032：对着今日任意一条有效信号补录跟单（突破 3 分钟确认窗限制），直接挂回原信号并切入精确陪跑。"""
        now = now or self._clock_override or datetime.now()
        with self.lock:
            sig = journal.get_signal(self.db, int(sid))
            if not sig:
                return "找不到对应的信号记录"
            code = str(sig.get("code") or "")
            r = self.rt.get(code)
            if not r:
                return "该信号对应的标的当前不在监控列表中"
            if self.date and str(sig.get("date") or "") != self.date:
                return "只能对今日信号补录跟单"
            if sig.get("fill_price"):
                return "这条信号已录入实盘成交，无需重复跟单"
            if r.position is not None or r.state == "IN_POSITION":
                return "该标的已有正在持仓盯盘的单子，请先了结后再跟新单"
            side = str(sig.get("side") or "").upper()
            if side not in ("BUY_T", "SELL_T"):
                return "该信号缺少有效的做T方向"
            try:
                fill = float(price)
                eff_shares = int(shares)
            except (TypeError, ValueError):
                return "请填写有效的实际成交价与手数"
            if fill <= 0:
                return "成交价格必须大于 0"
            if eff_shares <= 0 or eff_shares % 100 != 0:
                return "股数必须是 100 的正整数倍（1手=100股）"
            bank = int(r.p.get("base_volume") or 0)
            if bank and eff_shares > bank:
                return f"仓位超过底仓 {exit_rules.fmt_lots_shares(bank)}"

            buy = side == "BUY_T"
            th = r.p.get("historical_thresholds") or {}
            sig_px = float(sig.get("price") or 0)
            cal_tp = float(th.get("target_profit_rate") or 0.011)
            cal_sl = float(th.get("hard_stop_loss") or 0.015)
            tp = (abs(float(sig["target"]) / sig_px - 1.0)
                  if (sig_px > 0 and sig.get("target")) else cal_tp)
            sl = (abs(float(sig["stop"]) / sig_px - 1.0)
                  if (sig_px > 0 and sig.get("stop")) else cal_sl)
            cost_pct = costs.round_trip_pct(self.cfg, fill, eff_shares, code=r.code)
            notional = costs.notional(self.cfg, fill, eff_shares)
            dec = costs.tick_decimals(r.code)

            default_target = costs.round_price(fill * (1 + tp if buy else 1 - tp), r.code)
            default_stop = costs.round_price(fill * (1 - sl if buy else 1 + sl), r.code)
            stop_px = costs.round_price(float(stop_price), r.code) if (stop_price and float(stop_price) > 0) else default_stop
            if (buy and stop_px >= fill) or ((not buy) and stop_px <= fill):
                return f"止损价 ¥{stop_px:.{dec}f} 必须位于成交价 ¥{fill:.{dec}f} 的反向一侧"
            hang_px = costs.round_price(float(hang_price), r.code) if (hang_price and float(hang_price) > 0) else default_target
            if (buy and hang_px <= stop_px) or ((not buy) and hang_px >= stop_px):
                return f"预挂单价 ¥{hang_px:.{dec}f} 与止损价 ¥{stop_px:.{dec}f} 方向冲突"
            eff_tp = abs(hang_px / fill - 1.0)
            if eff_tp <= cost_pct + 0.0005:
                return f"按 {exit_rules.fmt_lots_shares(eff_shares)} 算，真实往返费率 {cost_pct:.2%} 几乎吃掉目标空间 {eff_tp:.2%}，请调整手数或预挂价"

            tier = str((r.p.get("calib") or {}).get("tp_sl_tier") or "standard")
            r.position = exit_rules.init_position_state(
                sid=int(sid), code=r.code, side=side, op=sig.get("op"),
                fill=fill, shares=eff_shares, target=default_target, stop=stop_px,
                cost_pct=cost_pct, cfg=self.cfg, now=now,
                hang_price=hang_px, tp_sl_tier=tier,
            )
            r.state = "IN_POSITION"
            r.t_count += 1
            if not sig.get("approved"):
                r.signal_count += 1
            if r.pending and int(r.pending.get("id") or 0) == int(sid):
                r.pending = None
            if r.verdict and int(r.verdict.get("id") or 0) == int(sid):
                r.verdict["can_force_confirm"] = False
                r.verdict["approved"] = True
            r.ref_tracks.pop(int(sid), None)

            journal.update_signal(
                self.db, int(sid), approved=1, state="IN_POSITION",
                fill_price=fill, fill_at=now.strftime("%Y-%m-%d %H:%M:%S"),
                shares=eff_shares, cost_pct=cost_pct, notional=notional,
                target=r.position["hang_price"], stop=stop_px,
                exit_meta_json=exit_rules.serialize_meta(r.position),
            )
            qty_s = exit_rules.fmt_lots_shares(eff_shares)
            side_cn = "正T买入" if buy else "倒T卖出"
            r.log(
                now,
                f"🎯 跟单指令 #{sid}（{sig.get('op') or side_cn}）@ {fill:.{dec}f}（{qty_s} · ¥{notional:,.0f} · 费率 {cost_pct:.2%}），"
                f"切换精确陪跑：预挂 {hang_px:.{dec}f} / 保本位 {r.position['breakeven_price']:.{dec}f} / 止损 {stop_px:.{dec}f}",
            )
            act = "卖出" if buy else "买回"
            msg = self._build_exit_msg(
                r, r.position,
                f"📌 [跟单精确陪跑已开启] {r.p['stock_name']} ({r.code}) · 预挂 ¥{hang_px:.{dec}f}",
                f"已挂回指令 #{sid}（{sig.get('op') or side_cn}）并按真实成交价 ¥{fill:.{dec}f}（{qty_s} · ¥{notional:,.0f} · 真实费率 {cost_pct:.2%}）开启精确陪跑。"
                f"请在券商核对 ¥{hang_px:.{dec}f} 限价{act}单；浮盈达 +{r.position['arm_pct']:.2%} 自动锁保本 ¥{r.position['breakeven_price']:.{dec}f}，硬止损 ¥{stop_px:.{dec}f}。",
                color="blue", price=fill, badge="跟单陪跑开启",
                hero_price=hang_px, action_title="核对券商预挂限价单",
            )
            self._send_async(now, msg)
            return "ok"

    def stop_ref_track(self, sid: int, now: datetime | None = None) -> str:
        """D-032 (1A)：停止指定未确认信号的参考动态跟踪与 [参考跟踪] 邮件。"""
        now = now or self._clock_override or datetime.now()
        with self.lock:
            for r in self.rt.values():
                if r.pending and int(r.pending.get("id") or 0) == int(sid):
                    self.dismiss(int(sid), now=now)
                    return "ok"
                rt_pos = r.ref_tracks.get(int(sid))
                if rt_pos is not None:
                    rt_pos["ref_status"] = "stopped"
                    rt_pos["advice_text"] = "已停止参考跟踪"
                    try:
                        journal.update_signal(self.db, int(sid), exit_meta_json=exit_rules.serialize_meta(rt_pos))
                    except Exception:
                        pass
                    r.log(now, f"已停止信号 #{sid} 的参考动态跟踪")
                    return "ok"
        return "找不到正在参考跟踪的信号"

    def open_manual(
        self,
        code: str,
        side: str,
        price: float,
        shares: int,
        hang_price: float | None = None,
        stop_price: float | None = None,
        now: datetime | None = None,
    ) -> tuple[str, int | None]:
        """用户手动录入已成交做T单（自填价格、股数与可选预挂价），立刻开启 3 秒动态出场陪跑。"""
        now = now or self._clock_override or datetime.now()
        side_u = str(side or "").strip().upper()
        if side_u not in ("BUY_T", "SELL_T"):
            return "方向必须是 BUY_T（正T买入）或 SELL_T（倒T卖出）", None
        with self.lock:
            r = self.rt.get(str(code or "").strip())
            if not r:
                return "找不到该监控标的", None
            if r.position is not None or r.state == "IN_POSITION":
                return "该标的已有正在持仓盯盘的单子，请先了结后再录新单", None
            try:
                fill = float(price)
                eff_shares = int(shares)
            except (TypeError, ValueError):
                return "请填写有效的成交价格与股数", None
            if fill <= 0:
                return "成交价格必须大于 0", None
            if eff_shares <= 0 or eff_shares % 100 != 0:
                return "股数必须是 100 的正整数倍", None
            bank = int(r.p.get("base_volume") or 0)
            if bank and eff_shares > bank:
                return f"股数超过底仓 {bank} 股", None

            buy = side_u == "BUY_T"
            th = r.p.get("historical_thresholds") or {}
            cal_tp = float(th.get("target_profit_rate") or 0.011)
            cal_sl = float(th.get("hard_stop_loss") or 0.015)
            cost_pct = costs.round_trip_pct(self.cfg, fill, eff_shares, code=r.code)
            notional = costs.notional(self.cfg, fill, eff_shares)
            dec = costs.tick_decimals(r.code)

            default_target = costs.round_price(fill * (1 + cal_tp if buy else 1 - cal_tp), r.code)
            default_stop = costs.round_price(fill * (1 - cal_sl if buy else 1 + cal_sl), r.code)
            stop_px = costs.round_price(float(stop_price), r.code) if (stop_price and float(stop_price) > 0) else default_stop
            if (buy and stop_px >= fill) or ((not buy) and stop_px <= fill):
                return f"止损价 ¥{stop_px:.{dec}f} 必须位于成交价 ¥{fill:.{dec}f} 的反向一侧", None
            hang_px = costs.round_price(float(hang_price), r.code) if (hang_price and float(hang_price) > 0) else default_target
            if (buy and hang_px <= stop_px) or ((not buy) and hang_px >= stop_px):
                return f"预挂单价 ¥{hang_px:.{dec}f} 与止损价 ¥{stop_px:.{dec}f} 方向冲突", None
            eff_tp = abs(hang_px / fill - 1.0)
            if eff_tp <= cost_pct + 0.0005:
                return f"按 {eff_shares} 股算，真实往返费率 {cost_pct:.2%} 几乎吃掉目标空间 {eff_tp:.2%}，请调整股数或预挂价", None

            tier = str((r.p.get("calib") or {}).get("tp_sl_tier") or "standard")
            ts_str = now.strftime("%Y-%m-%d %H:%M:%S")
            date_str = self.date or now.strftime("%Y-%m-%d")
            sid = journal.add_signal(
                self.db, ts=ts_str, date=date_str, code=r.code, name=r.p["stock_name"],
                op="手动录单", side=side_u, price=fill, target=hang_px, stop=stop_px,
                valid_until=ts_str, ai_action=side_u, ai_score=100, ai_reason="用户手动录入实盘持仓开启陪跑",
                ai_note="", ai_raw="", ai_error="", context="", approved=1, pushed=0,
                state="IN_POSITION", fill_price=fill, fill_at=ts_str,
                cost_pct=cost_pct, notional=notional, shares=eff_shares, ai_state="MANUAL",
                asked_at=ts_str, ai_ms=0, model="",
            )
            r.position = exit_rules.init_position_state(
                sid=sid, code=r.code, side=side_u, op="手动录单",
                fill=fill, shares=eff_shares, target=default_target, stop=stop_px,
                cost_pct=cost_pct, cfg=self.cfg, now=now,
                hang_price=hang_px, tp_sl_tier=tier,
            )
            journal.update_signal(self.db, sid, exit_meta_json=exit_rules.serialize_meta(r.position))
            r.pending = None
            r.state = "IN_POSITION"
            r.t_count += 1
            side_cn = "正T买入" if buy else "倒T卖出"
            qty_s = exit_rules.fmt_lots_shares(eff_shares)
            r.log(
                now,
                f"✍️ 自主录单（{side_cn}）@ {fill:.{dec}f}（{qty_s} · ¥{notional:,.0f} · 真实费率 {cost_pct:.2%}），"
                f"开启动态陪跑：预挂 {hang_px:.{dec}f} / 保本位 {r.position['breakeven_price']:.{dec}f} / 止损 {stop_px:.{dec}f}",
            )
            act = "卖出" if buy else "买回"
            open_msg = self._build_exit_msg(
                r, r.position,
                f"📌 [手动录单陪跑已开启] {r.p['stock_name']} ({r.code}) · 预挂 ¥{hang_px:.{dec}f}",
                f"已自主录入{side_cn} @ ¥{fill:.{dec}f}（{qty_s} · ¥{notional:,.0f} · 真实费率 {cost_pct:.2%}）。"
                f"请在券商挂好 ¥{hang_px:.{dec}f} 限价{act}单；后续保本上移、冲高受阻改挂、强脉冲转追踪与止盈止损均会发邮件提醒。",
                color="blue", price=fill, badge="手动录单陪跑",
                hero_price=hang_px, action_title="核对券商预挂限价单",
            )
            self._send_async(now, open_msg)
            return "ok", sid

    def _find_open_position_locked(self, sid: int) -> tuple[Runtime | None, dict | None, bool]:
        for r in self.rt.values():
            if r.position and int(r.position.get("id") or 0) == int(sid):
                return r, r.position, False
            for ov in r.overnight_positions:
                if int(ov.get("id") or 0) == int(sid):
                    return r, ov, True
        return None, None, False

    def update_hang_price(self, sid: int, hang_price: float, now: datetime | None = None) -> str:
        """同步用户在券商实际修改后的挂单价，并实时持久化。"""
        now = now or self._clock_override or datetime.now()
        with self.lock:
            r, pos, is_ov = self._find_open_position_locked(sid)
            if not r or not pos:
                return "找不到对应的持仓单"
            tier = str((r.p.get("calib") or {}).get("tp_sl_tier") or "standard")
            exit_rules.ensure_position_fields(pos, self.cfg, code=r.code, tp_sl_tier=tier, now=now)
            ok, msg = exit_rules.apply_hang_price(pos, float(hang_price), now)
            if not ok:
                return msg
            journal.update_signal(self.db, sid, target=pos["hang_price"],
                                  exit_meta_json=exit_rules.serialize_meta(pos))
            dec = costs.tick_decimals(r.code)
            tag = "跨日单 " if is_ov else ""
            r.log(now, f"📌 已同步{tag}券商挂单价 → ¥{pos['hang_price']:.{dec}f}（防守线 ¥{pos['active_stop']:.{dec}f}）")
            sync_msg = self._build_exit_msg(
                r, pos,
                f"📌 [已同步改挂] {r.p['stock_name']} ({r.code}) · 新挂单价 ¥{pos['hang_price']:.{dec}f}",
                f"工作台已按你的新挂单价 ¥{pos['hang_price']:.{dec}f} 实时盯盘；当前防守线 ¥{pos['active_stop']:.{dec}f}。",
                color="blue", badge="挂单价已同步", hero_price=pos["hang_price"], action_title="盯盘已同步",
            )
            self._send_async(now, sync_msg)
            return "ok"

    def set_position_mode(self, sid: int, mode: str, hang_price: float | None = None,
                          now: datetime | None = None) -> str:
        """在预挂限价模式（prehang）与移动止盈追踪模式（trailing）间切换。"""
        now = now or self._clock_override or datetime.now()
        with self.lock:
            r, pos, is_ov = self._find_open_position_locked(sid)
            if not r or not pos:
                return "找不到对应的持仓单"
            tier = str((r.p.get("calib") or {}).get("tp_sl_tier") or "standard")
            exit_rules.ensure_position_fields(pos, self.cfg, code=r.code, tp_sl_tier=tier, now=now)
            cur_px = _num((self.quotes.get(r.code) or {}).get("最新价"), 4)
            ok, msg = exit_rules.set_mode(pos, mode, now, hang_price=hang_price, current_price=cur_px)
            if not ok:
                return msg
            journal.update_signal(self.db, sid, target=pos["hang_price"],
                                  exit_meta_json=exit_rules.serialize_meta(pos))
            tag = "跨日单 " if is_ov else ""
            r.log(now, f"🧭 {tag}{pos['advice_text']}")
            m_cn = "移动止盈追踪" if pos.get("mode") == "trailing" else "限价预挂模式"
            mode_msg = self._build_exit_msg(
                r, pos,
                f"🧭 [已切至{m_cn}] {r.p['stock_name']} ({r.code})",
                pos["advice_text"],
                color="orange" if pos.get("mode") == "trailing" else "blue",
                price=cur_px, badge=m_cn,
                hero_price=pos.get("trail_stop") or pos.get("hang_price"),
                action_title="模式切换回执",
            )
            self._send_async(now, mode_msg)
            return "ok"

    def review_position(self, sid: int, now: datetime | None = None) -> dict:
        """按需调用可选独立 `exit_ai_model`（留空走 `model`）复核当前持仓出场节奏（纯参考，不阻塞规则线）。"""
        now = now or self._clock_override or datetime.now()
        with self.lock:
            r, pos, _is_ov = self._find_open_position_locked(sid)
            if not r or not pos:
                return {"error": "找不到对应的持仓单"}
            tier = str((r.p.get("calib") or {}).get("tp_sl_tier") or "standard")
            exit_rules.ensure_position_fields(pos, self.cfg, code=r.code, tp_sl_tier=tier, now=now)
            prof_copy = copy.deepcopy(r.p)
            pos_copy = copy.deepcopy(pos)
            row_copy = dict(r.row or {})
            q_copy = dict(self.quotes.get(r.code) or {})
            cfg_copy = copy.deepcopy(self.cfg)
        ctx = brain.build_exit_context(now.strftime("%H:%M"), prof_copy, pos_copy, row_copy, q_copy)
        t0 = time.perf_counter()
        raw, err, used_model = brain.ask_exit(ctx, cfg_copy)
        ms = int((time.perf_counter() - t0) * 1000)
        parsed = brain.parse_exit(raw) if raw else {
            "action": "HOLD", "suggested_price": None, "confidence": 0,
            "reason": "", "note": err or "AI 无回复",
        }
        review = {
            "time": now.strftime("%H:%M:%S"),
            "model": used_model or str(cfg_copy.get("exit_ai_model") or cfg_copy.get("model") or ""),
            "ms": ms,
            "error": err,
            **parsed,
        }
        with self.lock:
            r2, pos2, _ = self._find_open_position_locked(sid)
            if r2 and pos2:
                pos2["ai_exit_review"] = review
                r2.log(now, f"🤖 AI 出场复核（{review['model']} · {ms}ms）：{review['action']} {review['confidence']}分 "
                            f"{review['reason'] or review['note']}")
        return {"result": "ok", "review": review}

    def dismiss(self, sid: int, now: datetime | None = None) -> str:
        now = now or datetime.now()
        with self.lock:
            for r in self.rt.values():
                if r.pending and r.pending["id"] == sid:
                    expires = r.pending.get("expires_dt")
                    if expires is not None and now >= expires:
                        # 先按过期处理，不能把一条已经失效的信号记成“你放弃”。
                        self._expire_pending(r, now)
                        return "这条信号已过期，等下一次"
                    rt_pos = r.ref_tracks.pop(int(sid), None)
                    extra = {}
                    if rt_pos is not None:
                        rt_pos["ref_status"] = "stopped"
                        extra["exit_meta_json"] = exit_rules.serialize_meta(rt_pos)
                    journal.update_signal(self.db, sid, state="放弃", **extra)
                    r.log(now, "你放弃了这次信号（同步停止参考跟踪）")
                    r.pending, r.state = None, "IDLE"
                    return "ok"
        return "找不到这条待确认信号"

    def close_manual(self, sid: int, price: float | None = None, now: datetime | None = None) -> str:
        with self.lock:
            now = now or self._clock_override or datetime.now()
            for r in self.rt.values():
                if r.position and int(r.position["id"]) == int(sid):
                    pos = r.position
                    pc = pos.get("pending_close") if isinstance(pos.get("pending_close"), dict) else None
                    final_state = str(pc.get("reason") or "手动了结") if pc else "手动了结"
                    fallback_px = (pc.get("trigger_price") if pc else None) or self.quotes.get(r.code, {}).get("最新价") or pos["fill"]
                    px = costs.round_price(float(price or fallback_px), r.code)
                    pos["pending_close"] = None
                    journal.update_signal(self.db, sid, state=final_state, close_price=px,
                                          close_at=now.strftime("%Y-%m-%d %H:%M:%S"),
                                          exit_meta_json=exit_rules.serialize_meta(pos))
                    dec = costs.tick_decimals(r.code)
                    r.log(now, f"{'已确认平仓（' + final_state + '）' if pc else '你手动了结'} @ {px:.{dec}f}")
                    if final_state == "止损" and pos.get("side") in ("BUY_T", "SELL_T"):
                        r.sl_blocked_sides.add(pos["side"])
                    r.position = None
                    r.state = "DONE_TODAY" if r.t_count >= self.cfg["max_t_per_day"] else "IDLE"
                    return "ok"
                for ov in list(r.overnight_positions):
                    if int(ov.get("id") or 0) == int(sid):
                        pc = ov.get("pending_close") if isinstance(ov.get("pending_close"), dict) else None
                        final_state = str(pc.get("reason") or "手动了结") if pc else "手动了结"
                        fallback_px = (pc.get("trigger_price") if pc else None) or self.quotes.get(r.code, {}).get("最新价") or ov["fill"]
                        px = costs.round_price(float(price or fallback_px), r.code)
                        ov["pending_close"] = None
                        journal.update_signal(self.db, sid, state=final_state, close_price=px,
                                              close_at=now.strftime("%Y-%m-%d %H:%M:%S"),
                                              exit_meta_json=exit_rules.serialize_meta(ov))
                        r.overnight_positions = [x for x in r.overnight_positions if int(x.get("id") or 0) != int(sid)]
                        dec = costs.tick_decimals(r.code)
                        r.log(now, f"已了结隔夜单 #{sid}（{final_state}）@ {px:.{dec}f}")
                        return "ok"
            # 也支持一并了结昨日遗留隔夜未平仓单（D-007）
            sig = journal.get_signal(self.db, sid)
            if sig and sig.get("state") == "IN_POSITION":
                code = sig.get("code")
                px = float(price or self.quotes.get(code, {}).get("最新价") or sig.get("fill_price") or sig.get("price") or 0)
                journal.update_signal(self.db, sid, state="手动了结", close_price=px,
                                      close_at=now.strftime("%Y-%m-%d %H:%M:%S"))
                r = self.rt.get(code)
                if r:
                    r.overnight_positions = [x for x in r.overnight_positions if x.get("id") != sid]
                    r.log(now, f"已手动了结隔夜遗留单 #{sid} @ {px:.2f}")
                return "ok"
        return "找不到这笔持仓"

    def resume_position(self, sid: int, new_stop: float | None = None, now: datetime | None = None) -> str:
        """D-032 (2A)：用户点击「我没平 · 继续盯盘」，退出待确认平仓态并防 3 秒死循环。"""
        now = now or self._clock_override or datetime.now()
        with self.lock:
            r, pos, is_ov = self._find_open_position_locked(sid)
            if not r or not pos:
                return "找不到对应的持仓单"
            cur_px = _num((self.quotes.get(r.code) or {}).get("最新价"), 4)
            ok, msg = exit_rules.resume_from_pending_close(
                pos, cur_px, now, new_stop=new_stop, is_overnight=is_ov,
            )
            if not ok:
                return msg
            journal.update_signal(
                self.db, int(sid),
                stop=pos.get("stop"),
                exit_meta_json=exit_rules.serialize_meta(pos),
            )
            tag = "跨日单 " if is_ov else ""
            r.log(now, f"🔄 {tag}{msg}")
            return "ok"

    def reopen_position(self, sid: int, now: datetime | None = None) -> str:
        """D-032 (2A)：预挂止盈自动结单后万一券商排队没成交，一键恢复盯盘。"""
        now = now or self._clock_override or datetime.now()
        with self.lock:
            sig = journal.get_signal(self.db, int(sid))
            if not sig:
                return "找不到对应的信号记录"
            code = str(sig.get("code") or "")
            r = self.rt.get(code)
            if not r:
                return "找不到该监控标的"
            if self.date and str(sig.get("date") or "") != self.date:
                return "仅支持恢复今日实盘单"
            if not sig.get("fill_price"):
                return "该信号不是已成交实盘单，请使用「我跟了这笔」"
            if r.position is not None or r.state == "IN_POSITION":
                return "该标的当前已有进行中的持仓单，无法同时恢复"
            if sig.get("state") == "IN_POSITION":
                return "该单已经在持仓盯盘中"
            tier = str((r.p.get("calib") or {}).get("tp_sl_tier") or "standard")
            pos = {
                "id": int(sig["id"]), "code": r.code, "side": sig["side"], "op": sig.get("op"),
                "fill": float(sig["fill_price"]), "fill_at": sig.get("fill_at") or sig.get("ts"),
                "shares": sig.get("shares") or _default_shares(r.p),
                "target": sig.get("target"), "stop": sig.get("stop"), "cost_pct": sig.get("cost_pct"),
            }
            exit_rules.restore_meta(pos, sig.get("exit_meta_json"), self.cfg, code=r.code, tp_sl_tier=tier, now=now)
            pos["pending_close"] = None
            # 若现价仍在原预挂止盈价上方/下方导致下一轮立刻再次自动结单，加 1 个最小变动价位缓冲并提示核对挂单价
            cur_px = _num((self.quotes.get(r.code) or {}).get("最新价"), 4)
            buy = pos["side"] == "BUY_T"
            tick = 0.001 if costs.is_etf(r.code) else 0.01
            hang_px = float(pos.get("hang_price") or pos.get("target") or 0)
            if cur_px and hang_px > 0 and ((buy and cur_px >= hang_px) or ((not buy) and cur_px <= hang_px)):
                bumped = costs.round_price(cur_px + tick if buy else max(tick, cur_px - tick), r.code)
                pos["hang_price"] = bumped
                pos["target"] = bumped
            pos["stage"] = "PROTECTED" if pos.get("breakeven_armed") else "PREHANG"
            pos["stage_label"] = exit_rules.STAGE_LABELS[pos["stage"]]
            dec = costs.tick_decimals(r.code)
            pos["advice_text"] = f"已恢复持仓陪跑：当前预挂 ¥{float(pos['hang_price']):.{dec}f}，防守线 ¥{float(pos['active_stop']):.{dec}f}（请核对券商实际挂单价）"
            r.position = pos
            r.state = "IN_POSITION"
            journal.update_signal(
                self.db, int(sid), state="IN_POSITION", close_price=None, close_at=None,
                target=pos["hang_price"], exit_meta_json=exit_rules.serialize_meta(pos),
            )
            r.log(now, f"🔄 已撤销自动结单，恢复持仓 #{sid} 陪跑（预挂 ¥{float(pos['hang_price']):.{dec}f}）")
            return "ok"

    def update_close_price(self, sid: int, price: float, now: datetime | None = None) -> str:
        """D-032：事后修正已结单实盘交易的真实平仓成交价。"""
        now = now or self._clock_override or datetime.now()
        with self.lock:
            sig = journal.get_signal(self.db, int(sid))
            if not sig:
                return "找不到对应的信号记录"
            if not sig.get("fill_price") or sig.get("state") in ("IN_POSITION", "PENDING", "未确认", "PASS", "放弃"):
                return "只能修正已平仓实盘单的成交价"
            try:
                px = float(price)
            except (TypeError, ValueError):
                return "请输入有效的平仓价格"
            if px <= 0:
                return "平仓价格必须大于 0"
            code = str(sig.get("code") or "")
            px_r = costs.round_price(px, code)
            journal.update_signal(self.db, int(sid), close_price=px_r)
            r = self.rt.get(code)
            if r:
                dec = costs.tick_decimals(code)
                r.log(now, f"✏️ 已修正实盘单 #{sid} 平仓价 → ¥{px_r:.{dec}f}")
            return "ok"

    def ask_now(self, code: str) -> str:
        """网页上「让 AI 现在看一眼」：只显示，不推送；网络调用在锁外。"""
        now = datetime.now()
        with self.lock:
            r = self.rt.get(code)
            if not r or not r.checks:
                return "还没有数据"
            if r.ai_busy:
                return "AI 正在审核"
            if r.last_manual_ask and now - r.last_manual_ask < timedelta(
                    seconds=float(self.cfg.get("manual_ask_cooldown_sec", 60))):
                return "刚问过，稍后再试"
            if self.ai_calls >= int(self.cfg.get("max_ai_calls_per_day", 20)):
                return "今天 AI 调用次数已用完"
            op = max(r.checks, key=lambda k: sum(c["ok"] for c in r.checks[k]) / len(r.checks[k]))
            stat = (r.p.get("calib", {}).get("stats", {}) or {}).get(op)
            th = dict(r.p["historical_thresholds"])
            row = dict(r.row)
            checks = copy.deepcopy(r.checks[op])
            q = dict(self.quotes.get(code, {}))
            r.ai_busy = True
            r.last_manual_ask = now
            self.ai_calls += 1
        try:
            ctx = brain.build_context(now.strftime("%H:%M"), r.p, op, rules.OPS[op], row, checks, stat, q,
                                      feed.news(code, hours=24, limit=5), th)
            ctx = "（这是手动询问，规则并未触发；条件没满足就该 PASS）\n" + ctx
            raw, err = brain.ask(ctx, self.cfg)
            v = (brain.parse(raw, rules.OPS[op], self.cfg["ai_min_score"], th["target_profit_rate"],
                             th["hard_stop_loss"]) if raw else brain.Verdict(note=err))
        except Exception as exc:
            ctx, raw, err = "", "", f"{type(exc).__name__}: {str(exc)[:100]}"
            v = brain.Verdict(note=err)
        with self.lock:
            r.ai_busy = False
            if err:
                self.ai_available = False
                self.last_ai_error = err
                r.last_error[op] = True
            else:
                self.ai_available = True
                self.last_ai_error = ""
                r.last_error[op] = False
            r.verdict = {"id": None, "time": datetime.now().strftime("%H:%M:%S"), "op": f"{op}（手动询问）",
                         "side": rules.OPS[op], **v.to_dict(), "approved": False, "price": None,
                         "target": None, "stop": None, "ai_state": "AI_UNAVAILABLE" if err else "MANUAL"}
            r.log(datetime.now(), f"手动询问 AI（{op}）：{v.action} {v.confidence}分 {v.reason or v.note}")
        return "ok"

    # ------------------------------------------------------------------ #
    # 收盘
    # ------------------------------------------------------------------ #
    def _grade_snapshots(self, code: str, date: str) -> list[tuple[str, float]]:
        return journal.overnight_snapshots(self.db, code, date)

    def grade_date(self, date: str) -> tuple[int, int]:
        """对某一天已批准但未对账的信号做虚拟对账。返回 (已对账, 待对账总数)。

        D-021：开启 D-015 隔夜护栏时，当日 14:52 未触及止盈/止损的幸存单需要等后续
        `overnight_max_days` 个交易日的分时数据补齐才能定论；数据不足时不能提前按
        14:52 / 次日收盘结成 `尾盘了结`，该信号保持 `graded=0` 留待之后补对账，
        且不计入返回的“待对账总数”（避免收盘重试误判失败），数量与 id 记在
        `last_grade_deferred_ids`。超过 `history.GRADE_DEFER_MAX_CALENDAR_DAYS` 个自然日仍缺
        后续日时沿用已有完整行情结算。中间断档、缺到期价保留待核。
        """
        sigs = [s for s in journal.signals_on(self.db, date, approved=True)
                if not s["graded"] and not journal.is_manual_signal(s)]
        graded = 0
        deferred_ids: list[int] = []
        self.last_grade_deferred_ids = deferred_ids
        now_dt = self._clock_override or datetime.now()
        for s in sigs:
            o = history.grade_signal(s, self.cfg, history.load_store(s["code"]), now_dt, self._grade_snapshots)
            if o is None:
                continue
            if o["deferred"]:
                deferred_ids.append(int(s["id"]))
                continue
            detail = json.dumps(o["v_exit"], allow_nan=False) if o.get("v_exit") else None
            journal.update_signal(self.db, s["id"], v_result=o["result"], v_net=o["net"],
                                  v_minutes=o["minutes"], graded=1, cost_pct=o["cost_pct"], v_exit_json=detail)
            graded += 1
        return graded, len(sigs) - len(deferred_ids)

    def _settle_older(self, date: str) -> int:
        """收盘后用刚补齐的分时库，回头结算此前因后续交易日数据不足而延后的信号（D-021）。"""
        done = 0
        try:
            for old_date in journal.ungraded_dates(self.db, before=date, limit=10):
                g, _ = self.grade_date(old_date)
                done += g
        except Exception as exc:
            logger.warning("补结算历史留仓信号失败（下次收盘再试）: %s", exc)
        return done

    def grade_ungraded(self, before: str | None = None) -> str:
        """启动/CLI 补对账：之前进程没跑完的已批准信号，一条都不应该丢。"""
        dates = journal.ungraded_dates(self.db, before=before, limit=10)
        done = total = 0
        for date in dates:
            try:
                g, n = self.grade_date(date)
                done += g
                total += n
            except Exception as exc:
                logger.warning("补对账 %s 失败: %s", date, exc)
        return f"补对账 {len(dates)} 天：完成 {done}/{total} 条"

    def _daily_digest_already_sent(self, date: str) -> bool:
        """跨进程重启的日小结幂等：数据库已有当天任一成功投递就不再重复发。"""
        title = f"📊 {date} 做T日小结"
        return any(r.get("title") == title and int(r.get("ok") or 0)
                   for r in journal.push_logs(self.db, limit=300))

    def end_of_day(self, now: datetime) -> None:
        date = now.strftime("%Y-%m-%d")
        sigs = [s for s in journal.signals_on(self.db, date, approved=True) if not journal.is_manual_signal(s)]
        calib_today = all(str(p.get("calib", {}).get("updated", ""))[:10] == date for p in self.cfg["profiles"])
        if not sigs and calib_today:
            self._settle_older(date)
            self.eod_done = date
            return
        try:
            calib = history.calibrate(self.cfg, fetch=True, snapshot_loader=self._grade_snapshots)
            for p in self.cfg["profiles"]:
                c = calib.get(p["stock_code"], {})
                p["calib"] = c
                p["historical_thresholds"].update(c.get("thresholds", {}))
        except Exception as exc:
            # 校准失败不能连累对账；保留旧阈值，继续用本地分时库给今天对账。
            logger.warning("收盘校准失败，保留旧阈值继续对账: %s", exc)
        with self.lock:
            self._hydrate_today_frames()
            self.refresh_charts(now)
        settled_older = self._settle_older(date)
        try:
            from . import replay
            replay.grade_forwards(self.db, date=date)
        except Exception as exc:
            logger.warning("实时AI影子路径评价失败: %s", exc)
        graded, total = self.grade_date(date)
        deferred_ids = set(getattr(self, "last_grade_deferred_ids", ()) or ())
        lines = []
        formal = [s for s in journal.signals_on(self.db, date) if not journal.is_manual_signal(s)]
        for s in formal:
            if not s["approved"]:
                continue
            net = f"{s['v_net']:+.2%}" if s["v_net"] is not None else "-"
            res_txt = s["v_result"] or ("隔夜观察中（待次日补对账）" if s["id"] in deferred_ids else "未对账")
            lines.append(f"{s['ts'][11:16]} {s['name']} {s['op']} AI {s['ai_score']}分 → {res_txt} {net}"
                         f"（你：{s['state']}）")
        wakes = len(formal)
        defer_note = f"，另有 {len(deferred_ids)} 条隔夜观察中（待次日补对账）" if deferred_ids else ""
        old_note = f"，顺带补结算往日 {settled_older} 条" if settled_older else ""
        tail = f"\n对账 {graded}/{total} 条{defer_note}{old_note}" + ("，还有未完成，稍后重试" if graded < total else "")
        text = (f"规则唤醒 AI {wakes} 次，批准推送 {len(sigs)} 次{tail}\n" +
                ("\n".join(lines) or "今天没有信号") + "\n\n累计：\n" + journal.report(self.db))
        if self.live_shadow.enabled:
            from . import live_report
            text += "\n\n" + live_report.text(self.db, date, cfg=self.cfg)
        if self.eod_digest_sent != date:
            title = f"📊 {date} 做T日小结"
            # 旧版本只有 push_log，没有 daily_digests；升级当天先补 sent 基线，避免重启后再发一份。
            journal.seed_daily_digest_from_push_log(self.db, date, title, text)
            if journal.claim_daily_digest(self.db, date, title, text, now):
                with self.lock:
                    self._digest_inflight = True
                # 对账没完成时每 60 秒会重试；日小结成功后绝不再自动重发，失败才按退避重试。
                self._send(now, notify.plain_message(title, text, "blue"), digest_date=date)
            self.eod_digest_sent = date
        if graded >= total:
            self.eod_done = date
            self.eod_failures = 0
        else:
            self.eod_failures += 1
            if self.eod_failures >= 5:
                logger.warning("对账重试 %d 次仍有 %d/%d 条未完成（多半是缺分时数据），"
                               "保留未对账并停止自动重试；可用 grade 命令补",
                               self.eod_failures, total - graded, total)
                self.eod_done = date
            else:
                logger.warning("收盘对账还有 %d/%d 条未完成，60 秒后重试", total - graded, total)

    def _maybe_retry_daily_digest(self, now: datetime) -> bool:
        """日小结失败后的退避重试；一旦成功，数据库 sent 状态会永久阻止自动重发。"""
        if not self.date or self._digest_inflight:
            return False
        if now.strftime("%H:%M") < "15:05" or time.time() < self._digest_retry_at:
            return False
        row = journal.daily_digest(self.db, self.date)
        if not row or row.get("state") == "sent" or not row.get("title"):
            return False
        attempts = max(0, int(row.get("attempts") or 0))
        if attempts >= 1 + len(DAILY_DIGEST_RETRY_DELAYS):
            return False
        if not journal.claim_daily_digest(
            self.db, self.date, row["title"], row.get("text") or "", now, stale_after_sec=180
        ):
            return False
        with self.lock:
            self._digest_inflight = True
            self._digest_retry_at = time.time() + 60
        msg = notify.plain_message(row["title"], row.get("text") or "", "blue")
        try:
            self.push_pool.submit(self._deliver, now, msg, None, None, self.date)
        except RuntimeError:
            with self.lock:
                self._digest_inflight = False
            return False
        return True

    def _deliver_manual_digest(self, now: datetime, date: str, msg: dict) -> list[dict]:
        """用户点击「重发日小结」：允许重复发送，但不破坏“已成功则自动停发”的状态。"""
        try:
            res = notify.send(self.cfg, msg)
        except Exception as exc:
            res = [{"channel": "通知", "ok": False, "ms": 0,
                    "error": f"{type(exc).__name__}: {str(exc)[:120]}"}]
        try:
            journal.add_push_log(self.db, now.strftime("%Y-%m-%d %H:%M:%S"), msg["title"], res)
        except Exception as exc:
            logger.warning("写入日小结推送日志失败: %s", exc)
        ok = bool(any(r.get("ok") for r in res)) or not res
        if ok:
            err = "未配置推送通道，仅终端/页面显示" if not res else "手动重发成功"
            journal.finish_daily_digest(self.db, date, True, err, now)
        else:
            err = "; ".join(f"{r.get('channel', '通道')}: {r.get('error', '失败')}" for r in res)[:240]
            journal.finish_daily_digest(self.db, date, False, err, now)
        return res

    def resend_daily_digest(self, date: str | None = None, now: datetime | None = None) -> dict:
        """手动重发日小结：必须由用户显式触发，自动化流程永远不走这里。"""
        date = (date or self.date or datetime.now().strftime("%Y-%m-%d")).strip()
        row = journal.daily_digest(self.db, date)
        if not row or not row.get("title"):
            raise ValueError(f"{date} 还没有可重发的日小结")
        now = now or self._clock_override or datetime.now()
        msg = notify.plain_message(row["title"], row.get("text") or "", "blue")
        try:
            self.push_pool.submit(self._deliver_manual_digest, now, date, msg)
        except RuntimeError as exc:
            raise RuntimeError("推送队列已停止，无法重发") from exc
        return {"date": date, "state": row.get("state") or "pending", "queued": True}

    # ------------------------------------------------------------------ #
    # 主循环
    # ------------------------------------------------------------------ #
    def _sync_config_mtime_locked(self, target_path: Path | None) -> None:
        if self._watch_config_path and target_path and target_path.resolve() == self._watch_config_path.resolve():
            try:
                self._config_mtime = target_path.stat().st_mtime_ns
            except OSError:
                pass

    @staticmethod
    def _same_failover(rec, snapshot: dict) -> bool:
        return bool(
            isinstance(rec, dict)
            and rec.get("ts") == snapshot.get("ts")
            and rec.get("to_model") == snapshot.get("to_model")
            and rec.get("channel") == snapshot.get("channel")
        )

    @staticmethod
    def _normalize_failover_notice(rec: dict) -> dict:
        notice = rec.get("notify")
        if not isinstance(notice, dict):
            notice = {}
        notice["state"] = str(notice.get("state") or "pending")
        try:
            notice["attempts"] = max(0, int(notice.get("attempts") or 0))
        except (TypeError, ValueError):
            notice["attempts"] = 0
        notice.setdefault("last_attempt_at", None)
        notice.setdefault("sent_at", None)
        notice["last_error"] = str(notice.get("last_error") or "")[:240]
        if not isinstance(notice.get("channels"), list):
            notice["channels"] = []
        rec["notify"] = notice
        return notice

    def _persist_failover_state(self) -> None:
        if self._watch_config_path is None:
            return
        keys = ("ai_base_url", "ai_api_key_env", "model", "live_ai_model", "ai_failover_last")
        try:
            settings.save_ai(
                self.cfg,
                {k: self.cfg.get(k) for k in keys if k in self.cfg},
                path=self._watch_config_path,
            )
            self._sync_config_mtime_locked(self._watch_config_path)
        except Exception as exc:
            logger.warning("保存自动故障切换配置失败: %s", exc)

    def _failover_message(self, rec: dict) -> dict:
        ch_cn = "正式审核" if rec.get("channel") == "formal" else "实时影子"
        from_m = rec.get("from_model") if rec.get("channel") == "formal" else rec.get("from_live_model")
        to_m = rec.get("to_model")
        title = f"⚠️ AI 模型已自动切换至 {to_m}"
        body = (
            f"- 触发通道：{ch_cn}\n"
            f"- 原模型：{from_m}（{rec.get('from_base_url', '')}）\n"
            f"- 新模型：{to_m}（{rec.get('to_base_url', '')}）\n"
            f"- 触发原因：{rec.get('reason', '--')}\n"
            f"- 通知策略：发送失败会自动重试；驾驶舱页面会一直保留这条告警，"
            f"也可以手动重发或切回原主模型。"
        )
        return notify.plain_message(title, body, color="orange")

    def _handle_live_degraded(self, info: dict) -> None:
        """D-045：实时影子已落入备胎或无可用备胎且持续高错率/反复熔断时，同日同模型发送一次预警。"""
        now_dt = self._clock_override or datetime.now()
        model = str((info or {}).get("model") or self.cfg.get("live_ai_model") or "")
        err_rate = float((info or {}).get("error_rate") or 0.0)
        err_cnt = int((info or {}).get("error_count") or 0)
        win_n = int((info or {}).get("window_n") or 0)
        reason = str((info or {}).get("reason") or "持续异常")
        title = f"⚠️ 实时影子模型持续异常（无可用备胎）：{model}"
        body = (
            f"- 当前影子模型：{model}\n"
            f"- 近期异常率：{err_rate:.0%}（近 {win_n} 次中异常 {err_cnt} 次）\n"
            f"- 最近故障原因：{reason}\n"
            f"- 影响范围：仅影响实时影子观察通道，正式规则与裁判（{self.cfg.get('model') or '--'}）独立运行不受影响。\n"
            f"- 建议操作：请在工作台「系统设置 → 模型路由」检查 Magpie 额度并切换可用影子模型。"
        )
        msg_line = f"⚠️ 实时影子持续异常（无备胎）：{model} 近期异常 {err_cnt}/{win_n}（{err_rate:.0%}），请切换模型"
        with self.lock:
            for r in self.rt.values():
                r.log(now_dt, msg_line)
        self._send(now_dt, notify.plain_message(title, body, color="orange"))

    def _handle_ai_failover(self, info: dict) -> None:
        """主模型限流/额度耗尽后自动切换至备用模型，持久化、记时间线并发通知。"""
        now_dt = self._clock_override or datetime.now()
        info = dict(info or {})
        with self.lock:
            self.ai_available, self.last_ai_error = llm.available(self.cfg)
            rec = self.cfg.get("ai_failover_last")
            if not self._same_failover(rec, info):
                rec = dict(info)
                self.cfg["ai_failover_last"] = rec
            else:
                rec.update(info)
            notice = self._normalize_failover_notice(rec)
            # 新一轮切备重新计尝试次数；同一笔切备被重复回调时保留现有进度。
            if not notice.get("last_attempt_at"):
                notice.update(state="pending", attempts=0, sent_at=None, last_error="", channels=[])
            ch_cn = "正式审核" if info.get("channel") == "formal" else "实时影子"
            from_m = info.get("from_live_model") if info.get("channel") != "formal" else info.get("from_model")
            msg_line = f"⚠️ AI({ch_cn})已自动切换：{from_m} → {info.get('to_model')}（{info.get('reason', '限流/熔断')}）"
            for r in self.rt.values():
                r.log(now_dt, msg_line)
        self._queue_failover_notice(now_dt)

    def _queue_failover_notice(self, now: datetime, force: bool = False) -> bool:
        """把切备告警放入可靠投递队列；状态先落库，进程重启后仍会继续重试。"""
        with self.lock:
            rec = self.cfg.get("ai_failover_last")
            if not isinstance(rec, dict):
                return False
            notice = self._normalize_failover_notice(rec)
            if self._failover_inflight:
                self._persist_failover_state()
                return False
            if not force:
                if notice["state"] in ("delivered", "in_app_only"):
                    self._persist_failover_state()
                    return False
                if notice["attempts"] >= FAILOVER_NOTICE_MAX_ATTEMPTS:
                    self._persist_failover_state()
                    return False
            notice["state"] = "pending"
            notice["last_attempt_at"] = now.strftime("%Y-%m-%d %H:%M:%S")
            self._failover_inflight = True
            snapshot = copy.deepcopy(rec)
            self._persist_failover_state()
        msg = self._failover_message(snapshot)
        try:
            self.push_pool.submit(self._deliver_failover_notice, snapshot, msg, now)
        except RuntimeError:
            with self.lock:
                self._failover_inflight = False
            return False
        return True

    def _deliver_failover_notice(self, snapshot: dict, msg: dict, now: datetime) -> list[dict]:
        with self.lock:
            rec = self.cfg.get("ai_failover_last")
            if not self._same_failover(rec, snapshot):
                self._failover_inflight = False
                return []
            notice = self._normalize_failover_notice(rec)
            notice["attempts"] += 1
            notice["state"] = "pending"
            notice["last_attempt_at"] = now.strftime("%Y-%m-%d %H:%M:%S")
            self._persist_failover_state()
        try:
            res = notify.send(self.cfg, msg)
        except Exception as exc:
            res = [{"channel": "通知", "ok": False, "ms": 0,
                    "error": f"{type(exc).__name__}: {str(exc)[:120]}"}]
        try:
            journal.add_push_log(self.db, now.strftime("%Y-%m-%d %H:%M:%S"), msg["title"], res)
        except Exception as exc:
            logger.warning("写入切备告警推送日志失败: %s", exc)
        ok = any(r.get("ok") for r in res)
        if ok:
            state, err = "delivered", ""
        elif not res:
            state, err = "in_app_only", "未配置外部推送通道，仅页面显示"
        else:
            state = "failed"
            err = "; ".join(f"{r.get('channel', '通道')}: {r.get('error', '失败')}" for r in res)[:240]
        with self.lock:
            self._failover_inflight = False
            rec = self.cfg.get("ai_failover_last")
            if not self._same_failover(rec, snapshot):
                return res
            notice = self._normalize_failover_notice(rec)
            notice["state"] = state
            notice["last_error"] = err
            if ok:
                notice["sent_at"] = now.strftime("%Y-%m-%d %H:%M:%S")
            notice["channels"] = [
                {"channel": r.get("channel", ""), "ok": bool(r.get("ok")),
                 "error": str(r.get("error") or "")[:120], "ms": int(r.get("ms") or 0)}
                for r in res
            ]
            self._persist_failover_state()
        if not ok:
            logger.warning("自动切备告警投递失败（页面仍保留提示）: %s", err)
        return res

    def _maybe_retry_failover_notice(self, now: datetime) -> bool:
        """tick 驱动的可靠重试；同一笔切备最多自动尝试 7 次，之后等人工重发。"""
        with self.lock:
            rec = self.cfg.get("ai_failover_last")
            if not isinstance(rec, dict) or self._failover_inflight:
                return False
            notice = self._normalize_failover_notice(rec)
            if notice["state"] in ("delivered", "in_app_only"):
                return False
            attempts = int(notice.get("attempts") or 0)
            if attempts >= FAILOVER_NOTICE_MAX_ATTEMPTS:
                return False
            ts = str(rec.get("ts") or "")
            if ts:
                try:
                    if (now - datetime.strptime(ts, "%Y-%m-%d %H:%M:%S")).total_seconds() > FAILOVER_NOTICE_MAX_AGE_SEC:
                        return False
                except ValueError:
                    pass
            delay = FAILOVER_NOTICE_RETRY_DELAYS[min(attempts, len(FAILOVER_NOTICE_RETRY_DELAYS) - 1)]
            last = str(notice.get("last_attempt_at") or "")
        if last:
            try:
                last_dt = datetime.strptime(last, "%Y-%m-%d %H:%M:%S")
                if (now - last_dt).total_seconds() < delay:
                    return False
            except ValueError:
                pass
        return self._queue_failover_notice(now)

    def retry_failover_notice(self, now: datetime | None = None) -> dict:
        """网页手动重发切备告警；不受自动重试次数限制。"""
        now = now or self._clock_override or datetime.now()
        with self.lock:
            rec = self.cfg.get("ai_failover_last")
            if not isinstance(rec, dict):
                raise ValueError("当前没有可重发的自动切备告警")
            notice = self._normalize_failover_notice(rec)
        if not self._queue_failover_notice(now, force=True):
            return {"state": "sending" if self._failover_inflight else notice.get("state", "pending")}
        return {"state": "sending", "attempts": int(notice.get("attempts") or 0),
                "channel": rec.get("channel"), "to_model": rec.get("to_model")}

    def apply_ai_settings(self, updates: dict, reset_breaker: bool = True,
                          save_path: Path | None = None) -> dict:
        """网页端保存并热切换 AI 服务源/模型/故障切换参数，无需重启。"""
        with self.lock:
            old_sig = (
                str(self.cfg.get("ai_base_url") or ""),
                str(self.cfg.get("ai_api_key_env") or ""),
                str(self.cfg.get("model") or ""),
                str(self.cfg.get("live_ai_model") or ""),
                bool(self.cfg.get("live_shadow_enabled", True)),
            )
            target = save_path or self._watch_config_path
            if target is not None:
                clean = settings.save_ai(self.cfg, updates, path=target)
                self._sync_config_mtime_locked(target)
            else:
                clean = settings.normalize_ai_updates(updates, self.cfg)
                self.cfg.update(clean)
            self.live_shadow.enabled = bool(self.cfg.get("live_shadow_enabled", True))
            self.ai_available, self.last_ai_error = llm.available(self.cfg)
            new_sig = (
                str(self.cfg.get("ai_base_url") or ""),
                str(self.cfg.get("ai_api_key_env") or ""),
                str(self.cfg.get("model") or ""),
                str(self.cfg.get("live_ai_model") or ""),
                bool(self.cfg.get("live_shadow_enabled", True)),
            )
            changed_route = old_sig != new_sig
            route_fields_changed = old_sig[:4] != new_sig[:4]
            if route_fields_changed and "ai_failover_last" not in updates:
                # 用户手动换模型/端点即视为已处理故障切换，常驻告警应随之消失。
                self.cfg["ai_failover_last"] = None
                if target is not None:
                    try:
                        settings.save_ai(self.cfg, {"ai_failover_last": None}, path=target)
                        self._sync_config_mtime_locked(target)
                    except Exception as exc:
                        logger.warning("清除已处理的故障切换记录失败: %s", exc)
            if changed_route:
                now_dt = self._clock_override or datetime.now()
                for r in self.rt.values():
                    r.last_hard_error.clear()
                    r.last_error.clear()
                    r.last_ai_err_warn.clear()
                    r.log(now_dt, f"⚙️ 已热切换 AI：影子 {self.cfg.get('live_ai_model')} / 正式 {self.cfg.get('model')}")
        if reset_breaker or changed_route:
            self.live_shadow.reset_breaker()
        return {
            "ai_cfg": llm.public_ai_state(self.cfg),
            "ai_available": self.ai_available,
            "last_ai_error": self.last_ai_error,
            "breaker": self.live_shadow.breaker_status(),
        }

    def enable_config_watch(self, path: Path | None = None) -> None:
        """启用盘中自选股配置热加载；仅生产入口开启，不影响隔离的单测。"""
        p = path or settings.CONFIG_PATH
        self._watch_config_path = p
        self._config_mtime = p.stat().st_mtime_ns if p.exists() else None
        self._last_config_check = 0.0

    def _run_new_stock_calib(self, cfg_copy: dict, profile_copy: dict) -> tuple[dict, dict[str, pd.DataFrame]]:
        history.ensure_calibrated(cfg_copy, fetch=True, profiles=[profile_copy])
        prev_map: dict[str, pd.DataFrame] = {}
        ref_date = self.date or datetime.now().strftime("%Y-%m-%d")
        for s in symbols_of(profile_copy).values():
            df = history.load_store(s)
            if df is not None and not df.empty:
                d = df[df["datetime"].dt.strftime("%Y-%m-%d") < ref_date]
                keep = sorted(d["datetime"].dt.date.unique())[-2:]
                prev_map[s] = d[d["datetime"].dt.date.isin(keep)]
        return profile_copy, prev_map

    def _collect_calibrations(self, now: datetime) -> None:
        for code in list(self._calib_futures):
            fut = self._calib_futures[code]
            if not fut.done():
                continue
            self._calib_futures.pop(code)
            r = self.rt.get(code)
            if r is None:
                continue
            try:
                prof, prev_map = fut.result()
                if prof.get("calib"):
                    r.p["calib"] = prof["calib"]
                r.p["historical_thresholds"].update(prof.get("historical_thresholds", {}))
                self.prev_days.update(prev_map)
                r.calibrating = False
                r.log(now, "离线分时补齐与校准完成，正式恢复规则监控")
            except Exception as exc:
                r.calibrating = False
                r.log(now, f"离线校准失败（{type(exc).__name__}），暂用默认阈值继续运行")

    def _maybe_reload_config(self, now: datetime) -> None:
        p = self._watch_config_path
        if p is None or time.time() - self._last_config_check < 1.0:
            return
        self._last_config_check = time.time()
        if not p.exists():
            return
        try:
            mtime = p.stat().st_mtime_ns
        except OSError:
            return
        if mtime == self._config_mtime:
            return
        self._config_mtime = mtime
        try:
            import json
            raw = json.loads(p.read_text("utf-8"))
            new_cfg = settings.load(path=p, calib_path=history.CALIB_PATH)
        except Exception as exc:
            logger.warning("读取热加载配置失败: %s", exc)
            return

        # 1. 热同步全局参数与影子通道开关（D-008）
        for k, v in new_cfg.items():
            if k != "profiles":
                self.cfg[k] = copy.deepcopy(v)
        self.live_shadow.enabled = bool(self.cfg.get("live_shadow_enabled", True))
        self.ai_available, self.last_ai_error = llm.available(self.cfg)
        if "trade_cal_path" in raw and raw.get("trade_cal_path"):
            self.trade_cal_path = Path(raw["trade_cal_path"])

        disk_calib = (json.loads(history.CALIB_PATH.read_text("utf-8"))
                      if history.CALIB_PATH.exists() else {})
        new_profiles = [copy.deepcopy(pr) for pr in new_cfg.get("profiles", []) if pr.get("stock_code")]
        new_codes = {pr["stock_code"] for pr in new_profiles}

        # 2. 处理被删除的标的（若有未平持仓则暂保留并提醒，避免丢失风控）
        kept_legacy: list[dict] = []
        for old_code in [c for c in list(self.rt.keys()) if c not in new_codes]:
            r_old = self.rt[old_code]
            if r_old.state == "IN_POSITION" or r_old.position is not None:
                r_old.log(now, "配置中已移出，但仍有今日未平持仓，继续保留盯盘直到了结")
                kept_legacy.append(r_old.p)
                continue
            self._calib_futures.pop(old_code, None)
            self.rt.pop(old_code, None)

        # 3. 更新已有标的参数 / 接入新增标的
        ordered_profiles: list[dict] = []
        for prof in new_profiles:
            code = prof["stock_code"]
            if code in self.rt:
                r = self.rt[code]
                old_syms = dict(r.syms)
                old_name, old_bank = r.p.get("stock_name"), r.p.get("base_volume")
                r.p = prof
                r.syms = symbols_of(prof)
                changed_fields = []
                if old_name != prof.get("stock_name"):
                    changed_fields.append("名称")
                if old_bank != prof.get("base_volume"):
                    changed_fields.append("底仓")
                if old_syms != r.syms:
                    changed_fields.append("锚定标的")
                    missing_store = any((lambda df: df is None or df.empty)(history.load_store(sym))
                                        for sym in r.syms.values())
                    if missing_store:
                        r.calibrating = True
                        r.log(now, "检测到锚定标的变更，暂停正式信号并离线补齐分时与校准...")
                        self._calib_futures[code] = self._calib_pool.submit(
                            self._run_new_stock_calib, copy.deepcopy(self.cfg), copy.deepcopy(prof)
                        )
                if changed_fields:
                    r.log(now, f"配置已热更新（{'/'.join(changed_fields)}）")
                ordered_profiles.append(r.p)
                continue

            # 新增标的
            c = disk_calib.get(code)
            r = Runtime(prof)
            self.rt[code] = r
            ordered_profiles.append(prof)
            has_calib = bool(c and "vwap_bias_buy" in (c.get("thresholds") or {})
                             and "vwap_bias_sell" in (c.get("thresholds") or {}))
            missing_store = any((lambda df: df is None or df.empty)(history.load_store(sym))
                                for sym in symbols_of(prof).values())
            if has_calib and not missing_store:
                for sym in symbols_of(prof).values():
                    df = history.load_store(sym)
                    if df is not None and not df.empty and self.date:
                        d = df[df["datetime"].dt.strftime("%Y-%m-%d") < self.date]
                        keep = sorted(d["datetime"].dt.date.unique())[-2:]
                        self.prev_days[sym] = d[d["datetime"].dt.date.isin(keep)]
                r.log(now, "盘中热加载新增股票（已有离线校准），立即接入盯盘")
            else:
                r.calibrating = True
                r.log(now, "检测到盘中新增股票，暂停正式信号并先离线补齐分时与校准...")
                self._calib_futures[code] = self._calib_pool.submit(
                    self._run_new_stock_calib, copy.deepcopy(self.cfg), copy.deepcopy(prof)
                )
        self.cfg["profiles"] = ordered_profiles + kept_legacy

    def tick(self, now: datetime | None = None) -> None:
        explicit_now = now is not None
        now = now or datetime.now()
        date = now.strftime("%Y-%m-%d")
        t = hm(now.strftime("%H:%M"))
        with self.lock:
            self._clock_override = now if explicit_now else None
            if date != self.date:
                self.new_day(date)
            self._collect_calibrations(now)
            self._maybe_reload_config(now)
            self.phase = _phase(t)
            closed_day, _ = self._is_closed_calendar_day(now)
            if closed_day:
                self.trading_day = False
                self.phase = "休市"
            in_auction = (not closed_day) and self.phase == "集合竞价"
            live = (not closed_day) and self.phase == "盘中"
            closing_settle = False
            if (not closed_day) and 1500 <= t <= 1503 and self.date:
                ts_1500 = _hm_ts(self.date, 1500)
                closing_settle = any(
                    r.chart_preview or not r.chart or int(r.chart[-1]["t"]) < ts_1500
                    for r in self.rt.values()
                )
            need_quote = live or in_auction or closing_settle or time.time() - self.last_quote > 60
            min_interval = (
                self.cfg["minute_refresh_sec"] if live
                else (min(10, int(self.cfg["minute_refresh_sec"])) if closing_settle else 600)
            )
            # D-038：15:05 之后若收盘对账已完成或全员已具今日 15:00 终盘分时，停止盘后无效轮询实时分时
            post_close_done = (t > 1505) and (
                self.eod_done == date
                or (bool(self.rt) and all(
                    (not r.chart_preview) and bool(r.chart) and int(r.chart[-1]["t"]) >= _hm_ts(date, 1500)
                    for r in self.rt.values()
                ))
            )
            need_minutes = (
                (not closed_day)
                and (not post_close_done)
                and t >= 930
                and time.time() - self.last_minutes > min_interval
            )

        # 网络请求在锁外，SSE / 手动确认 / 状态查询不会被行情接口卡住。
        q = None
        if need_quote:
            try:
                q = self.fetch_quotes()
            except Exception as exc:
                detail = getattr(exc, "reason", None) or str(exc)
                logger.warning("行情拉取失败，保留上一轮快照: %s: %s", type(exc).__name__, str(detail)[:160])
                if not (live or in_auction or closing_settle):
                    with self.lock:
                        self.last_quote = time.time()

        with self.lock:
            self._in_tick = True
            try:
                if q is not None:
                    self.apply_quotes(q, now)
                    # 画图独立于 evaluate：分时超时/报价不新鲜也不能冻结整张图。
                    self.refresh_charts(now)
                closed_day, _ = self._is_closed_calendar_day(now)
                if closed_day:
                    self.trading_day = False
                    self.phase = "休市"
                else:
                    ai_open, _ = self.ai_window_status(now)
                    if live:
                        rows = [(c, v["最新价"], v["涨跌幅"], v["成交量_手"], v["成交额_万"])
                                for c, v in self.quotes.items() if self._quote_fresh(v, now)]
                        journal.add_snapshots(self.db, now.strftime("%Y-%m-%d %H:%M:%S"), rows)
                    self.collect(now)
                    if ai_open:
                        self.submit_live(now)
                    if live:
                        self.manage(now)
                    elif t >= 1452:
                        self.manage(now)            # 收盘后也要把没了结的提醒发出去
                self.updated = now.strftime("%H:%M:%S")
            finally:
                self._in_tick = False
        self.collect_live(now)
        self.flush_outbox()

        m = None
        if need_minutes and self.trading_day is not False:
            try:
                m = self.fetch_minutes()
            except Exception as exc:
                logger.warning("分钟线拉取失败，保留上一轮序列: %s", type(exc).__name__)
                with self.lock:
                    self.last_minutes = time.time()
        if m is not None:
            with self.lock:
                self._in_tick = True
                try:
                    self.apply_minutes(m)
                    if self.trading_day is not False:
                        ai_open, _ = self.ai_window_status(now)
                        self.evaluate(now, allow_ai=ai_open)
                        if ai_open:
                            self.submit_live(now)
                        self.refresh_charts(now)
                        self.collect(now)
                finally:
                    self._in_tick = False
            self.collect_live(now)
            self.flush_outbox()

        if t >= 1505 and self.trading_day and self.eod_done != date and time.time() - self.eod_attempt > 60:
            self.eod_attempt = time.time()
            try:
                self.end_of_day(now)
            except Exception as exc:
                logger.warning("收盘对账失败，60 秒后重试: %s", exc)
        # 可靠通知重试不依赖对账是否完成：收盘后进程重启、日小结失败、切备告警失败都从这里续上。
        self._maybe_retry_failover_notice(now)
        self._maybe_retry_daily_digest(now)

    def run_forever(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                self.tick()
            except Exception as exc:
                logger.warning("盯盘循环出错: %s", exc)
            stop.wait(self.cfg["poll_sec"])
        self.close()

    # ------------------------------------------------------------------ #
    # 给网页的数据
    # ------------------------------------------------------------------ #
    def payload(self) -> dict:
        with self.lock:
            # SSE/接口轮询本身就是读图入口；每次先确保今日图与最后报价同步。
            self.refresh_charts(self._clock_override or datetime.now())
            stocks = []
            for r in self.rt.values():
                q = self.quotes
                anchors_cfg = r.p.get("anchors", {})
                fallback_names = {
                    "stock": r.p.get("stock_name", r.code),
                    "leader": anchors_cfg.get("leader_name", r.syms["leader"]),
                    "etf": anchors_cfg.get("sector_etf_name", r.syms["etf"]),
                    "index": anchors_cfg.get("market_index_name", r.syms["index"]),
                }
                anchors = []
                for role, label in (("stock", "★ 底仓"), ("leader", "⚓ 龙头"), ("etf", "📦 行业ETF"), ("index", "🧭 大盘")):
                    s = r.syms[role]
                    qq = q.get(s, {})
                    f = self.frames.get(s)
                    last = f.iloc[-1] if f is not None and len(f) else None
                    corr_val = None
                    if role == "leader":
                        corr_val = _num((r.row or {}).get("l_corr"), 3)
                    elif role == "etf":
                        corr_val = _num((r.row or {}).get("e_corr"), 3)
                    anchors.append({
                        "key": role,
                        "role": label,
                        "code": s,
                        "name": qq.get("名称") or fallback_names[role],
                        "price": qq.get("最新价"),
                        "chg": qq.get("涨跌幅"),
                        "vwap": _num(last.get("vwap"), 3) if last is not None else None,
                        "dev": _num(last.get("dev"), 6) if last is not None else None,
                        "speed3": _num(last.get("speed3"), 6) if last is not None else None,
                        "pullback": _num(last.get("pullback"), 6) if last is not None else None,
                        "vol_ratio3": _num(last.get("vol_ratio3"), 2) if last is not None else None,
                        "corr": corr_val,
                    })
                sigs = journal.signals_on(self.db, self.date or "", r.code)
                sig_rows = []
                for s in sigs:
                    sid_i = int(s["id"])
                    ref = r.ref_tracks.get(sid_i)
                    ref_summary = None
                    if isinstance(ref, dict):
                        ref_summary = {
                            "status": ref.get("ref_status") or "tracking",
                            "stage": ref.get("stage"),
                            "stage_label": ref.get("stage_label"),
                            "hang_price": ref.get("hang_price"),
                            "active_stop": ref.get("active_stop"),
                            "breakeven_price": ref.get("breakeven_price"),
                            "breakeven_armed": bool(ref.get("breakeven_armed")),
                            "suggested_hang": ref.get("suggested_hang"),
                            "peak_price": ref.get("peak_price"),
                            "peak_fav_pct": ref.get("peak_fav_pct"),
                            "advice_text": ref.get("advice_text"),
                            "result": ref.get("ref_result"),
                            "close_price": ref.get("ref_close_price"),
                            "close_at": ref.get("ref_close_at"),
                        }
                    s_px = float(s.get("fill_price") or s.get("price") or 0)
                    s_sh = s.get("shares") or _default_shares(r.p)
                    s_cost = (float(s["cost_pct"]) if s.get("cost_pct") is not None
                              else (costs.round_trip_pct(self.cfg, s_px, s_sh, code=r.code) if s_px > 0 else None))
                    s_be = (exit_rules.breakeven_price_for(s_px, s.get("side") or "BUY_T", s_cost or 0.0, self.cfg, code=r.code)
                            if s_px > 0 and s.get("side") in ("BUY_T", "SELL_T") else None)
                    is_real_closed = bool(
                        s.get("fill_price")
                        and s.get("state") not in ("IN_POSITION", "PENDING", "未确认", "PASS", "放弃")
                    )
                    can_follow = bool(
                        not s.get("fill_price")
                        and r.position is None
                        and s.get("side") in ("BUY_T", "SELL_T")
                        and s_px > 0
                    )
                    row_out = {k: s[k] for k in ("id", "ts", "op", "side", "price", "target", "stop", "ai_score",
                                                 "ai_action", "ai_reason", "approved", "state", "shares",
                                                 "notional", "fill_price", "close_price", "v_result", "v_net")}
                    row_out["cost_pct"] = s_cost
                    row_out["breakeven_price"] = s_be
                    row_out["can_follow"] = can_follow
                    row_out["can_reopen"] = bool(is_real_closed and r.position is None)
                    row_out["can_edit_close"] = is_real_closed
                    row_out["ref_track"] = ref_summary
                    sig_rows.append(row_out)
                chart_pts, is_preview, preview_dt = self._compose_payload_chart(r)
                preview_sigs = []
                if is_preview and preview_dt and not sig_rows:
                    p_raw = journal.signals_on(self.db, preview_dt, r.code)
                    seen_ops = set()
                    for ps in p_raw:
                        seen_ops.add(ps.get("op"))
                        preview_sigs.append({
                            "id": ps.get("id"),
                            "ts": ps.get("ts"),
                            "op": ps.get("op"),
                            "side": ps.get("side"),
                            "price": ps.get("price"),
                            "ai_score": ps.get("ai_score"),
                            "ai_action": ps.get("ai_action"),
                            "approved": ps.get("approved"),
                            "state": ps.get("state"),
                            "v_result": ps.get("v_result"),
                            "v_net": ps.get("v_net"),
                            "rule_only": False,
                        })
                    calib_stats = (r.p.get("calib") or {}).get("stats") or {}
                    for op_name, st_obj in calib_stats.items():
                        if op_name in seen_ops or not isinstance(st_obj, dict):
                            continue
                        for ev_item in (st_obj.get("recent") or []):
                            if str(ev_item.get("date") or "") == preview_dt:
                                hm_s = str(ev_item.get("time") or "0931").zfill(4)
                                preview_sigs.append({
                                    "id": 0,
                                    "ts": f"{preview_dt} {hm_s[:2]}:{hm_s[2:4]}:00",
                                    "op": op_name,
                                    "side": ev_item.get("side") or rules.OPS.get(op_name, "BUY_T"),
                                    "price": None,
                                    "ai_score": None,
                                    "ai_action": "RULE_HIT",
                                    "approved": 1,
                                    "state": "规则回放",
                                    "v_result": ev_item.get("result"),
                                    "v_net": ev_item.get("net"),
                                    "rule_only": True,
                                })
                                break
                verdict_out = ({k: val for k, val in r.verdict.items() if k != "expires_dt"}
                               if isinstance(r.verdict, dict) else r.verdict)
                stocks.append({
                    "code": r.code, "name": r.p["stock_name"], "state": r.state, "quote": q.get(r.code, {}),
                    "base_volume": int(r.p.get("base_volume") or 0),
                    "t_volume_limit": int(r.p.get("t_volume_limit") or 0),
                    "default_shares": _default_shares(r.p),
                    "chart": chart_pts, "chart_preview": is_preview, "preview_date": preview_dt,
                    "preview_signals": preview_sigs,
                    "row": r.row, "checks": r.checks, "fired": r.fired,
                    "thresholds": r.p["historical_thresholds"], "calib": r.p.get("calib", {}),
                    "bid_support": bid_support(q.get(r.code, {})),
                    "verdict": verdict_out, "pending": r.pending, "position": r.position,
                    "stale": r.stale, "ai_busy": r.ai_busy, "calibrating": r.calibrating,
                    "overnight_positions": list(r.overnight_positions),
                    "t_count": r.t_count, "signal_count": r.signal_count, "anchors": anchors,
                    "timeline": r.timeline[::-1],
                    "live_ai": self.live_shadow.latest_for(r.code),
                    "signals": sig_rows,
                })
            ai_active, ai_reason = self.ai_window_status()
            ai_start, ai_end, _, _ = self._ai_window_bounds()
            secret_push_keys = ("email_auth_code", "serverchan_key", "feishu_webhook",
                                "wecom_webhook", "email_user", "email_to")
            return {"phase": self.phase, "date": self.date, "updated": self.updated,
                    "trading_day": self.trading_day,
                    "minute_health": {sym: dict(self.minute_health[sym]) for sym in settings.all_symbols(self.cfg)
                                      if sym in self.minute_health},
                    "costs": {"notional": costs.notional(self.cfg),
                              "limit_pct": costs.round_trip_pct(self.cfg, slippage=0.0),
                              "slippage_pct": costs.stress_round_trip_pct(self.cfg),
                              "etf_limit_pct": costs.round_trip_pct(self.cfg, slippage=0.0, code="513310"),
                              "commission_rate": float(self.cfg.get("fee_commission_rate", costs.DEFAULT_COMMISSION_RATE)),
                              "min_commission": float(self.cfg.get("fee_min_commission", costs.DEFAULT_MIN_COMMISSION)),
                              "stamp_duty": float(self.cfg.get("fee_stamp_duty", costs.DEFAULT_STAMP_DUTY)),
                              "transfer_rate": float(self.cfg.get("fee_transfer_rate", costs.DEFAULT_TRANSFER_RATE))},
                    "ai_schedule": {"active": ai_active, "reason": ai_reason,
                                    "start": ai_start, "end": ai_end},
                    "ai_health": {"available": self.ai_available, "last_error": self.last_ai_error,
                                  "last_ms": self.last_ai_ms, "calls": self.ai_calls,
                                  "max_calls": int(self.cfg.get("max_ai_calls_per_day", 20))},
                    "channels": [notify.NAMES[k] for k in notify.targets(self.cfg)],
                    "live_ai": {**self.live_shadow.payload(self._clock_override or datetime.now()),
                                "today": live_journal.summary(self.db, self.date or "")},
                    "ai_cfg": llm.public_ai_state(self.cfg),
                    "push_cfg": {k: (v if (not isinstance(v, str) or k not in secret_push_keys)
                                     else ("已配置" if v else ""))
                                 for k, v in self.cfg.get("push", {}).items()},
                    "push_log": journal.push_logs(self.db, 20),
                    "rules": {"windows": self.cfg["windows"], "force_close_at": self.cfg["force_close_at"],
                              "ai_min_score": self.cfg["ai_min_score"],
                              "notify_on_rule_pass": bool(self.cfg.get("notify_on_rule_pass", True)),
                              "dynamic_exit_enabled": bool(self.cfg.get("dynamic_exit_enabled", True)),
                              "ref_track_enabled": bool(self.cfg.get("ref_track_enabled", True)),
                              "exit_confirm_manual_close": bool(self.cfg.get("exit_confirm_manual_close", True)),
                              "exit_arm_tp_ratio": float(self.cfg.get("exit_arm_tp_ratio", 0.65)),
                              "exit_arm_min_pct": float(self.cfg.get("exit_arm_min_pct", 0.0045)),
                              "exit_breakeven_buffer": float(self.cfg.get("exit_breakeven_buffer", 0.0010)),
                              "overnight_hold_enabled": bool(self.cfg.get("overnight_hold_enabled", True)),
                              "overnight_stop_loss": float(self.cfg.get("overnight_stop_loss", 0.020)),
                              "overnight_sl_start_at": str(self.cfg.get("overnight_sl_start_at") or "09:40"),
                              "overnight_max_days": int(self.cfg.get("overnight_max_days", 2))},
                    "stocks": stocks}
