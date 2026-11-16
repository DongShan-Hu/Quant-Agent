"""盯盘引擎 + 日内状态机（每只票一个）。

    IDLE         空仓狙击态：每 15 秒用最新分时算三个算子；触发 → 后台唤醒 AI
    PENDING      AI 批准（>= 75 分）→ 推送卡片，等你在网页点「已成交」；3 分钟没确认 = 放弃，回 IDLE，绝不追高
    IN_POSITION  持仓待了结：每 3 秒看价格 —— 日内严守止盈/硬止损；14:52 未破硬止损的幸存单留仓跨日接回（次日止盈全天有效，09:40 后启用隔夜宽止损护栏，最多持有 2 个交易日）
    DONE_TODAY   今天的次数用完，收工

每次唤醒 AI（批准和 PASS）都记账；收盘后自动更新分时库、重新校准，并给当天每条批准的信号对账、推送日小结。
"""
from __future__ import annotations

import copy
import math
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor, wait as wait_futures
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

from ..adapters.tencent_spot import fetch_intraday_minutes
from ..log import get_logger
from . import brain, costs, feed, history, indicators, journal, live_brain, live_journal, llm, notify, rules, settings
from .settings import hm, symbols_of

logger = get_logger(__name__)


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
        self.last_manual_ask: datetime | None = None
        self.ai_busy = False
        self.verdict: dict | None = None
        self.checks: dict = {}
        self.fired: list[str] = []
        self.row: dict = {}
        self.chart: list[dict] = []
        self.chart_preview = False
        self.preview_date: str | None = None
        self.stale = True
        self.calibrating = False
        self.overnight_positions: list[dict] = []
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
        self.fetch_pool = ThreadPoolExecutor(max_workers=6)
        self.push_pool = ThreadPoolExecutor(max_workers=2)
        self.futures: list[tuple[str, Future]] = []
        self.last_quote = 0.0
        self.last_minutes = 0.0
        self.eod_done: str | None = None
        self.eod_digest_sent: str | None = None
        self.eod_failures = 0
        self.eod_attempt = 0.0
        self.updated = ""
        self.ai_calls = 0
        self.ai_available, self.last_ai_error = llm.available(cfg)
        self.last_ai_ms: int | None = None
        self.outbox: list[tuple[datetime, dict, str | None, int | None]] = []
        self._in_tick = False
        # 影子AI与正式规则通道隔离：独立队列、独立日志、独立计数，永不推送或下单。
        self.live_shadow = live_brain.LiveShadow(cfg, self.db, on_failover=self._handle_ai_failover)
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

    def _overnight_stop_for(self, fill: float, side: str, orig_stop: float | None) -> tuple[float, float]:
        """计算隔夜防毛刺宽止损价：取原日内止损与 overnight_stop_loss（默认 2.0%）的较宽值。"""
        cfg_sl = float(self.cfg.get("overnight_stop_loss", 0.020))
        orig_sl = abs(float(orig_stop) / float(fill) - 1.0) if (orig_stop and fill and fill > 0) else 0.0
        eff_sl = max(orig_sl, cfg_sl)
        ov_stop = round(float(fill) * (1.0 - eff_sl if side == "BUY_T" else 1.0 + eff_sl), 2)
        return ov_stop, eff_sl

    def new_day(self, date: str) -> None:
        with self.lock:
            self.date, self.trading_day, self.eod_done = date, None, None
            self.eod_digest_sent = None
            self.eod_failures = 0
            self.eod_attempt = 0.0
            self.frames = {}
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
                        ov_stop_px, ov_sl_pct = self._overnight_stop_for(fill_px, s["side"], s.get("stop"))
                        days_held = self._trading_days_between(str(s["date"]), date)
                        r.overnight_positions.append({
                            "id": s["id"], "date": s["date"], "side": s["side"], "op": s.get("op"),
                            "fill": fill_px, "shares": s.get("shares") or _default_shares(r.p),
                            "target": s.get("target"), "stop": s.get("stop"),
                            "overnight_stop": ov_stop_px, "overnight_sl_pct": ov_sl_pct,
                            "days_held": days_held, "max_days": max_days,
                            "sl_start_at": sl_start_at, "cost_pct": s.get("cost_pct"),
                        })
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
                    r.position = {"id": s["id"], "side": s["side"], "op": s.get("op"),
                                  "fill": float(s["fill_price"]), "shares": s["shares"] or _default_shares(r.p),
                                  "target": s["target"], "stop": s["stop"], "cost_pct": s["cost_pct"]}
                    r.state = "IN_POSITION"
                elif open_pending:
                    s = open_pending[-1]
                    if s["price"] and s["target"] and s["stop"]:
                        try:
                            expires_dt = datetime.strptime(s["valid_until"], "%Y-%m-%d %H:%M:%S")
                        except (TypeError, ValueError):
                            expires_dt = None
                        r.pending = {
                            "id": s["id"], "side": s["side"], "op": s["op"], "price": s["price"],
                            "target": s["target"], "stop": s["stop"],
                            "shares": s.get("shares") or _default_shares(r.p), "notional": s.get("notional"),
                            "expires": expires_dt.strftime("%H:%M:%S") if expires_dt else "99:99:99",
                            "expires_dt": expires_dt,
                            "tp": abs(s["target"] / s["price"] - 1),
                            "sl": abs(s["stop"] / s["price"] - 1)}
                        r.state = "PENDING"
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
            pt = _auction_chart_point(date_str, row, prev_chg=prev_chg)
            by_t[t_sec] = pt
            if pt.get("chg") is not None:
                prev_chg = float(pt["chg"])
        return [by_t[t] for t in sorted(by_t)]

    def _compose_payload_chart(self, r: Runtime) -> tuple[list[dict], bool, str | None]:
        if r.chart_preview or not r.chart:
            today_auc = self.auction_bars.get((r.code, self.date or "")) or {}
            has_today_pre = any((row.get("phase") or _time_phase(hm)) == "pre" for hm, row in today_auc.items())
            if has_today_pre and self.date:
                live_pre = self._merge_auction_points([], r.code, self.date, allow_live_close=False)
                return live_pre, False, None
            if r.preview_date:
                merged = self._merge_auction_points(r.chart, r.code, r.preview_date, allow_live_close=False)
                return merged, bool(r.chart_preview and merged), r.preview_date
            return list(r.chart), bool(r.chart_preview), r.preview_date
        merged = self._merge_auction_points(r.chart, r.code, self.date or "", allow_live_close=True)
        return merged, False, None

    def refresh_quotes(self, now: datetime | None = None) -> None:
        """兼容旧调用：拉取并应用（网络部分仍在调用方线程）。"""
        self.apply_quotes(self.fetch_quotes(), now or datetime.now())

    def fetch_minutes(self) -> dict[str, pd.DataFrame | None]:
        """并发拉取所有标的的当日分钟线，单个失败或超时不影响其他标的与主循环。"""
        syms = settings.all_symbols(self.cfg)
        if not syms:
            return {}

        def one(sym: str):
            try:
                return sym, fetch_intraday_minutes(feed.tsym(sym))
            except Exception as exc:
                logger.warning("分钟线 %s 拉取失败: %s", sym, type(exc).__name__)
                return sym, None

        futs = {self.fetch_pool.submit(one, sym): sym for sym in syms}
        done_futs, not_done = wait_futures(futs.keys(), timeout=14)
        out: dict[str, pd.DataFrame | None] = {}
        for fut in done_futs:
            sym = futs[fut]
            try:
                res_sym, df = fut.result()
                out[res_sym] = df
            except Exception as exc:
                logger.warning("分钟线 %s 解析失败: %s", sym, type(exc).__name__)
                out[sym] = None
        if not_done:
            timed_out = [futs[f] for f in not_done]
            for f in not_done:
                f.cancel()
                out[futs[f]] = None
            logger.warning("分钟线批量拉取超时（14s），跳过未完成标的: %s", ",".join(timed_out))
            # 防止偶发阻塞 socket 占满线程池导致后续轮次全部排队卡死
            if len(not_done) >= 3:
                old_pool = self.fetch_pool
                self.fetch_pool = ThreadPoolExecutor(max_workers=6)
                old_pool.shutdown(wait=False, cancel_futures=True)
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
            self.live_shadow.submit(r.code, version, event)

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
            for op in r.fired:
                if _limit_blocked(q, rules.OPS[op]):
                    continue
                last_w = r.last_wake.get(op)
                if last_w:
                    minutes = (self.cfg.get("ai_error_cooldown_min", 1) if r.last_error.get(op)
                               else self.cfg["ai_cooldown_min"])
                    if now - last_w < timedelta(minutes=minutes):
                        continue
                self.wake_ai(r, op, last, now)
                break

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
                if res.get("err"):
                    self.ai_available = False
                    self.last_ai_error = res["err"]
                    if live_brain.LiveShadow._is_immediate_quota_or_rate(res["err"]):
                        fo = llm.apply_failover_plan(self.cfg, res["err"], channel="formal", now=now)
                        if fo:
                            self._handle_ai_failover(fo)
                else:
                    self.ai_available = True
                    self.last_ai_error = ""
                self.last_ai_ms = res.get("elapsed_ms")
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
        cost_pct = costs.round_trip_pct(self.cfg, price or trigger, shares_hint)

        th_cfg = r.p.get("historical_thresholds") or {}
        raw_tp = v.target_pct if (v.target_pct is not None and 0.003 <= v.target_pct <= 0.05) else None
        raw_sl = v.stop_pct if (v.stop_pct is not None and 0.003 <= v.stop_pct <= 0.05) else None
        default_tp = float(raw_tp or th_cfg.get("target_profit_rate") or 0.011)
        default_sl = float(raw_sl or th_cfg.get("hard_stop_loss") or 0.015)

        valid_until = asked_at + timedelta(minutes=self.cfg["pending_timeout_min"])
        max_drift = float(self.cfg.get("max_price_drift", 0.005))
        soft_drift_cap = max(max_drift * 2.0, 0.010)
        drift = abs(price / trigger - 1) if (price and trigger) else 0.0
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
        elif drift > soft_drift_cap:
            fatal_reason = f"价格已从 {trigger:.2f} 漂移到 {price:.2f}，超过追价与人工确认上限"
        elif drift > max_drift:
            soft_reason = f"价格已从 {trigger:.2f} 漂移到 {price:.2f}，超过自动追价上限（{max_drift:.2%}）"
        elif res.get("op") not in r.fired:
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
        target = round(price * (1 + tp if buy else 1 - tp), 2) if tp else None
        stop = round(price * (1 - sl if buy else 1 + sl), 2) if sl else None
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
        r.verdict = {"id": sid, "time": now.strftime("%H:%M:%S"), "op": res["op"], "side": side, **v.to_dict(),
                     "approved": approved, "can_force_confirm": can_force, "price": price,
                     "target": target, "stop": stop, "tp": tp, "sl": sl, "shares": shares_hint,
                     "expires": valid_until.strftime("%H:%M:%S"), "expires_dt": valid_until,
                     "cost_pct": cost_pct, "notional": notional, "ai_state": ai_state}
        if not approved:
            if can_force:
                if v.approved and soft_reason:
                    r.log(now, f"规则+AI达标（{v.confidence}分）· 复核预警（可人工确认）：{soft_reason}")
                else:
                    r.log(now, f"规则触发 · AI 低分预警（{v.confidence}分，可人工确认）：{v.reason or v.note}")
                if bool(self.cfg.get("notify_on_rule_pass", True)) and not res.get("err") and not bad_output:
                    warn_msg = notify.rule_warn_message({
                        "name": r.p["stock_name"], "code": r.code, "side": side, "op": res["op"],
                        "price": price, "target": target, "stop": stop, "dev": row.get("dev") or 0.0,
                        "spread": (row.get("l_chg") or 0.0) - (row.get("chg") or 0.0),
                        "score": v.confidence, "reason": v.reason or v.note,
                        "valid_until": valid_until.strftime("%H:%M"),
                        "shares": shares_hint, "notional": notional,
                        "ai_approved": v.approved, "soft_reason": soft_reason,
                    })
                    self._send(now, warn_msg, signal_id=sid)
            else:
                r.log(now, f"AI 否决/失效（{v.confidence}分）：{v.reason or v.note}")
            return sid
        r.state = "PENDING"
        r.signal_count += 1
        r.pending = {"id": sid, "side": side, "op": res["op"], "price": price, "target": target, "stop": stop,
                     "shares": shares_hint, "notional": notional,
                     "expires": valid_until.strftime("%H:%M:%S"), "expires_dt": valid_until, "tp": tp, "sl": sl}
        r.log(now, f"AI 批准 {v.confidence} 分 → 推送，等你确认（{valid_until:%H:%M:%S} 前）")
        msg = notify.signal_message({
            "name": r.p["stock_name"], "code": r.code, "side": side, "op": res["op"], "price": price,
            "target": target, "stop": stop, "dev": row.get("dev") or 0.0,
            "spread": (row.get("l_chg") or 0.0) - (row.get("chg") or 0.0),
            "win_rate": stat.get("win_rate"), "hist_n": stat.get("n", 0), "score": v.confidence,
            "reason": v.reason, "valid_until": valid_until.strftime("%H:%M"),
            "shares": shares_hint, "cost_pct": cost_pct, "notional": notional,
            "out_of_sample": (r.p.get("calib", {}) or {}).get("out_of_sample")})
        self._send(now, msg, signal_id=sid)
        return sid

    def _deliver(self, now: datetime, msg: dict, only: str | None = None,
                 signal_id: int | None = None) -> list[dict]:
        res = notify.send(self.cfg, msg, only)
        journal.add_push_log(self.db, now.strftime("%Y-%m-%d %H:%M:%S"), msg["title"], res)
        if signal_id is not None:
            journal.update_signal(self.db, signal_id, pushed=int(any(r["ok"] for r in res)))
        return res

    def _send(self, now: datetime, msg: dict, only: str | None = None,
              signal_id: int | None = None) -> list[dict]:
        # tick 持有锁时只入队，锁释放后由 push worker 发送；测试/CLI 直接调用则同步发送。
        if self._in_tick:
            self.outbox.append((now, msg, only, signal_id))
            return []
        return self._deliver(now, msg, only, signal_id)

    def flush_outbox(self) -> None:
        items, self.outbox = self.outbox, []
        for now, msg, only, sid in items:
            self.push_pool.submit(self._deliver, now, msg, only, sid)

    # ------------------------------------------------------------------ #
    # 状态机
    # ------------------------------------------------------------------ #
    def _expire_pending(self, r: Runtime, now: datetime) -> None:
        if not r.pending:
            return
        journal.update_signal(self.db, r.pending["id"], state="未确认")
        r.log(now, "3 分钟没确认成交，放弃这次信号，回到 IDLE")
        r.pending, r.state = None, "IDLE"

    def manage(self, now: datetime) -> None:
        t = hm(now.strftime("%H:%M"))
        force_hm = hm(self.cfg["force_close_at"])
        for r in self.rt.values():
            if r.state == "PENDING" and r.pending:
                expires = r.pending.get("expires_dt")
                if expires is not None and now >= expires:
                    self._expire_pending(r, now)
                elif expires is None and now.strftime("%H:%M:%S") >= r.pending.get("expires", "99:99:99"):
                    # 旧 PENDING（升级前创建）没有 expires_dt，退回字符串比较。
                    self._expire_pending(r, now)
                continue
            q = self.quotes.get(r.code, {})
            fresh = self._quote_fresh(q, now)
            price = float(q.get("最新价") or 0)
            if r.state == "IN_POSITION" and r.position:
                if fresh:
                    self._manage_position(r, price, t, now, quote_fresh=True)
                elif t >= force_hm:
                    # 行情断了也要按时触发尾盘守卫/留仓提醒，但不能假装知道现价。
                    self._manage_position(r, 0.0, t, now, quote_fresh=False)
            if r.overnight_positions:
                if fresh or t >= force_hm:
                    self._manage_overnight_positions(r, price, t, now, quote_fresh=fresh)

    def _manage_position(self, r: Runtime, price: float, t: int, now: datetime,
                         quote_fresh: bool = True) -> None:
        pos = r.position
        buy = pos["side"] == "BUY_T"
        name = r.p["stock_name"]
        result = text = None
        if quote_fresh and ((price >= pos["target"]) if buy else (price <= pos["target"])):
            result = "止盈"
            text = (f"现价 {price:.2f} 到了止盈价 {pos['target']:.2f}。挂了条件单的应已成交；没挂的现在"
                    f"{'卖出' if buy else '买回'} {pos.get('shares') or '今天做T的'} 股")
        elif quote_fresh and ((price <= pos["stop"]) if buy else (price >= pos["stop"])):
            # 日内硬止损（D-015）：盘中严守原始止损，绝不把单边失控错单留过夜。
            result = "止损"
            text = f"现价 {price:.2f} 触及止损 {pos['stop']:.2f}：判断失误，认亏" \
                   f"{'卖出' if buy else '买回'}，把股数还原成底仓"
        elif t >= hm(self.cfg["force_close_at"]):
            if bool(self.cfg.get("overnight_hold_enabled", True)):
                if not pos.get("overnight_notified"):
                    pos["overnight_notified"] = True
                    ov_stop_px, eff_ov_sl = self._overnight_stop_for(pos["fill"], pos["side"], pos.get("stop"))
                    pos["overnight_stop"] = ov_stop_px
                    sl_start_at = str(self.cfg.get("overnight_sl_start_at") or "09:40")
                    max_days = max(1, int(self.cfg.get("overnight_max_days", 2)))
                    px = f"现价 {price:.2f}，" if quote_fresh else "行情快照已过期，无法确认现价，"
                    weak = bool((r.p.get("calib") or {}).get("weak_reversion"))
                    weak_hint = "；⚠ 该标的近期均值回归偏弱，也可酌情手动了结" if weak else ""
                    text = (f"{self.cfg['force_close_at']} 尾盘未触发硬止损，按三段式护栏留仓跨日接回：{px}"
                            f"止盈目标 ¥{pos['target']:.2f} 次日起全天有效，{sl_start_at} 后启用隔夜宽止损 "
                            f"¥{ov_stop_px:.2f}（-{eff_ov_sl:.1%}），最多持有 {max_days} 个交易日{weak_hint}")
                    r.log(now, f"尾盘留仓跨日：{text}")
                    self._send(now, notify.plain_message(f"🌙 {name} 尾盘留仓跨日接回", text, "blue"))
                return
            result = "尾盘了结"
            px = f"现价 {price:.2f}，" if quote_fresh else "行情快照已过期，无法确认现价，"
            text = f"{self.cfg['force_close_at']} 尾盘强平：{px}没到止盈也要" \
                   f"{'卖出原有底仓的同等股数' if buy else '买回今天卖掉的'}筹码，收盘净仓位必须和早上一样"
        if not result:
            return
        journal.update_signal(self.db, pos["id"], state=result,
                              close_price=price if quote_fresh and price > 0 else None,
                              close_at=now.strftime("%Y-%m-%d %H:%M:%S"))
        r.log(now, f"{result}：{text}")
        r.position = None
        r.state = "DONE_TODAY" if r.t_count >= self.cfg["max_t_per_day"] else "IDLE"
        color = {"止盈": "red", "止损": "grey", "尾盘了结": "orange"}[result]
        self._send(now, notify.plain_message(f"{'✅' if result == '止盈' else '⚠️'} {name} {result}", text, color))

    def _manage_overnight_positions(self, r: Runtime, price: float, t: int, now: datetime,
                                    quote_fresh: bool = True) -> None:
        if not bool(self.cfg.get("overnight_hold_enabled", True)):
            return
        name = r.p["stock_name"]
        force_at = str(self.cfg.get("force_close_at") or "14:52")
        force_hm = hm(force_at)
        for ov in list(r.overnight_positions):
            buy = ov["side"] == "BUY_T"
            target = float(ov.get("target") or 0)
            ov_stop = float(ov.get("overnight_stop") or 0)
            days_held = int(ov.get("days_held") or 1)
            max_days = max(1, int(ov.get("max_days") or self.cfg.get("overnight_max_days", 2)))
            sl_start_at = str(ov.get("sl_start_at") or self.cfg.get("overnight_sl_start_at") or "09:40")
            sl_start_hm = hm(sl_start_at)
            result = text = push_title = None
            if quote_fresh and target > 0 and ((price >= target) if buy else (price <= target)):
                result = "止盈"
                text = (f"隔夜单 #{ov['id']}（第{days_held}/{max_days}日）现价 {price:.2f} 到达止盈目标 "
                        f"{target:.2f}：全天有效接回达成，{'卖出' if buy else '买回'} "
                        f"{ov.get('shares') or '做T'} 股还原底仓")
                push_title = f"✅ {name} 隔夜接回止盈"
            elif quote_fresh and t >= sl_start_hm and ov_stop > 0 and ((price <= ov_stop) if buy else (price >= ov_stop)):
                result = "止损"
                text = (f"隔夜单 #{ov['id']}（第{days_held}/{max_days}日）{sl_start_at} 后现价 {price:.2f} "
                        f"触及隔夜宽止损 {ov_stop:.2f}：触发保护止损，认亏"
                        f"{'卖出' if buy else '买回'}还原底仓")
                push_title = f"⚠️ {name} 隔夜护栏止损"
            elif days_held >= max_days and t >= force_hm:
                result = "尾盘了结"
                px = f"现价 {price:.2f}，" if quote_fresh else "行情快照已过期，无法确认现价，"
                text = (f"隔夜单 #{ov['id']} 已跨满 {days_held}/{max_days} 个交易日且到 {force_at} 限时：{px}"
                        f"请{'卖出' if buy else '买回'}未平仓筹码，避免无限期占资锁死")
                push_title = f"⚠️ {name} 隔夜限时了结"
            elif days_held < max_days and t >= force_hm and not ov.get("eod_notified"):
                ov["eod_notified"] = True
                r.log(now, f"隔夜单 #{ov['id']} 第{days_held}/{max_days}日尾盘仍未触发止盈/宽止损，继续结转至下一交易日")
            if not result:
                continue
            journal.update_signal(self.db, ov["id"], state=result,
                                  close_price=price if quote_fresh and price > 0 else None,
                                  close_at=now.strftime("%Y-%m-%d %H:%M:%S"))
            r.overnight_positions = [x for x in r.overnight_positions if x.get("id") != ov["id"]]
            r.log(now, f"{result}（隔夜）：{text}")
            color = {"止盈": "red", "止损": "grey", "尾盘了结": "orange"}[result]
            self._send(now, notify.plain_message(push_title, text, color))

    # 网页上的操作 ------------------------------------------------------------
    def confirm(self, sid: int, price: float | None = None, shares: int | None = None,
                now: datetime | None = None) -> str:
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
                cost_pct = costs.round_trip_pct(self.cfg, fill, eff_shares)
                notional = costs.notional(self.cfg, fill, eff_shares)
                if tp is None or tp <= cost_pct + 0.001:
                    # 股数太小，最低佣金会把止盈整个吃掉 —— 这种单子不该成交。
                    size = f"{eff_shares} 股" if eff_shares else "默认名义金额"
                    return (f"按{size}算，往返成本 {cost_pct:.2%} 已经吃掉 "
                            f"{tp or 0:.2%} 止盈，这一单别做")
                target_px = round(fill * (1 + tp if buy else 1 - tp), 2)
                stop_px = round(fill * (1 - sl if buy else 1 + sl), 2)
                r.position = {"id": sid, "side": src["side"], "op": src.get("op"),
                              "fill": fill, "shares": eff_shares,
                              "target": target_px, "stop": stop_px, "cost_pct": cost_pct}
                r.state = "IN_POSITION"
                r.t_count += 1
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
                                      notional=notional, target=target_px, stop=stop_px, **extra_db)
                tail_rule = (
                    f"{self.cfg['force_close_at']} 未破止损留仓跨日"
                    if self.cfg.get("overnight_hold_enabled", True)
                    else f"{self.cfg['force_close_at']} 强平"
                )
                prefix = "你人工忽略AI低分确认已成交" if is_forced else "你确认已成交"
                size_txt = f"（{eff_shares}股 · ¥{notional:,.0f}）" if eff_shares else ""
                r.log(now, f"{prefix} @ {fill:.2f}{size_txt}，进入持仓待了结：止盈 {r.position['target']:.2f} / "
                           f"止损 {r.position['stop']:.2f} / {tail_rule}")
                return "ok"
        return "这条信号已经不在待确认状态"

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
                    journal.update_signal(self.db, sid, state="放弃")
                    r.log(now, "你放弃了这次信号")
                    r.pending, r.state = None, "IDLE"
                    return "ok"
        return "找不到这条待确认信号"

    def close_manual(self, sid: int, price: float | None = None) -> str:
        with self.lock:
            now = datetime.now()
            for r in self.rt.values():
                if r.position and r.position["id"] == sid:
                    px = float(price or self.quotes.get(r.code, {}).get("最新价") or r.position["fill"])
                    journal.update_signal(self.db, sid, state="手动了结", close_price=px,
                                          close_at=now.strftime("%Y-%m-%d %H:%M:%S"))
                    r.log(now, f"你手动了结 @ {px:.2f}")
                    r.position = None
                    r.state = "DONE_TODAY" if r.t_count >= self.cfg["max_t_per_day"] else "IDLE"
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
    def grade_date(self, date: str) -> tuple[int, int]:
        """对某一天已批准但未对账的信号做虚拟对账。返回 (已对账, 待对账总数)。"""
        sigs = [s for s in journal.signals_on(self.db, date, approved=True) if not s["graded"]]
        graded = 0
        ov_enabled = bool(self.cfg.get("overnight_hold_enabled", True))
        max_hold_days = int(self.cfg.get("overnight_max_days", 2)) if ov_enabled else 0
        ov_sl = float(self.cfg.get("overnight_stop_loss", 0.020))
        ov_sl_hm = hm(str(self.cfg.get("overnight_sl_start_at") or "09:40"))
        for s in sigs:
            if not s.get("price") or not s.get("target") or not s.get("stop"):
                continue
            full_df = history.load_store(s["code"])
            if full_df is None:
                continue
            date_str = full_df["datetime"].dt.strftime("%Y-%m-%d")
            day = full_df[date_str == date].reset_index(drop=True)
            if day.empty:
                continue
            day = day.copy()
            day["hm"] = day["datetime"].dt.hour * 100 + day["datetime"].dt.minute
            idx = day.index[day["datetime"] <= pd.Timestamp(s["ts"])]
            if not len(idx):
                continue
            future_days: list[pd.DataFrame] = []
            if ov_enabled and max_hold_days > 0:
                later_df = full_df[date_str > date]
                if not later_df.empty:
                    later_copy = later_df.copy()
                    later_copy["hm"] = later_copy["datetime"].dt.hour * 100 + later_copy["datetime"].dt.minute
                    later_copy["_d"] = later_copy["datetime"].dt.strftime("%Y-%m-%d")
                    for _, ndf in later_copy.groupby("_d", sort=True):
                        future_days.append(ndf.sort_values("datetime").reset_index(drop=True))
                        if len(future_days) >= max_hold_days:
                            break
            tp = abs(s["target"] / s["price"] - 1)
            sl = abs(s["stop"] / s["price"] - 1)
            cost_pct = s.get("cost_pct")
            if cost_pct is None:
                cost_pct = costs.round_trip_pct(self.cfg, s["price"], s.get("shares"))
            o = history.outcome(
                day, int(idx[-1]), s["side"], tp, sl, hm(self.cfg["force_close_at"]),
                cost_pct, entry=float(s["price"]),
                future_days=future_days or None,
                overnight_sl=ov_sl, overnight_sl_hm=ov_sl_hm, max_hold_days=max_hold_days,
            )
            journal.update_signal(self.db, s["id"], v_result=o["result"], v_net=o["net"],
                                  v_minutes=o["minutes"], graded=1, cost_pct=cost_pct)
            graded += 1
        return graded, len(sigs)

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

    def end_of_day(self, now: datetime) -> None:
        date = now.strftime("%Y-%m-%d")
        sigs = journal.signals_on(self.db, date, approved=True)
        calib_today = all(str(p.get("calib", {}).get("updated", ""))[:10] == date for p in self.cfg["profiles"])
        if not sigs and calib_today:
            self.eod_done = date
            return
        try:
            calib = history.calibrate(self.cfg, fetch=True)      # 把今天滚进分时库 + 重算阈值/胜率
            for p in self.cfg["profiles"]:
                c = calib.get(p["stock_code"], {})
                p["calib"] = c
                p["historical_thresholds"].update(c.get("thresholds", {}))
        except Exception as exc:
            # 校准失败不能连累对账；保留旧阈值，继续用本地分时库给今天对账。
            logger.warning("收盘校准失败，保留旧阈值继续对账: %s", exc)
        try:
            from . import replay
            replay.grade_forwards(self.db, date=date)
        except Exception as exc:
            logger.warning("实时AI影子路径评价失败: %s", exc)
        graded, total = self.grade_date(date)
        lines = []
        for s in journal.signals_on(self.db, date, approved=True):
            net = f"{s['v_net']:+.2%}" if s["v_net"] is not None else "-"
            lines.append(f"{s['ts'][11:16]} {s['name']} {s['op']} AI {s['ai_score']}分 → {s['v_result'] or '未对账'} {net}"
                         f"（你：{s['state']}）")
        wakes = len(journal.signals_on(self.db, date))
        tail = f"\n对账 {graded}/{total} 条" + ("，还有未完成，稍后重试" if graded < total else "")
        text = (f"规则唤醒 AI {wakes} 次，批准推送 {len(sigs)} 次{tail}\n" +
                ("\n".join(lines) or "今天没有信号") + "\n\n累计：\n" + journal.report(self.db))
        if self.live_shadow.enabled:
            from . import live_report
            text += "\n\n" + live_report.text(self.db, date, cfg=self.cfg)
        if self.eod_digest_sent != date:
            # 对账没完成时每 60 秒会重试；日小结只发一次，否则会整晚刷屏。
            self._send(now, notify.plain_message(f"📊 {date} 做T日小结", text, "blue"))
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

    # ------------------------------------------------------------------ #
    # 主循环
    # ------------------------------------------------------------------ #
    def _sync_config_mtime_locked(self, target_path: Path | None) -> None:
        if self._watch_config_path and target_path and target_path.resolve() == self._watch_config_path.resolve():
            try:
                self._config_mtime = target_path.stat().st_mtime_ns
            except OSError:
                pass

    def _handle_ai_failover(self, info: dict) -> None:
        """主模型限流/额度耗尽后自动切换至备用模型，持久化、记时间线并发通知。"""
        now_dt = self._clock_override or datetime.now()
        with self.lock:
            self.ai_available, self.last_ai_error = llm.available(self.cfg)
            if self._watch_config_path is not None:
                persist_keys = ("ai_base_url", "ai_api_key_env", "model", "live_ai_model", "ai_failover_last")
                try:
                    settings.save_ai(
                        self.cfg,
                        {k: self.cfg.get(k) for k in persist_keys if k in self.cfg},
                        path=self._watch_config_path,
                    )
                    self._sync_config_mtime_locked(self._watch_config_path)
                except Exception as exc:
                    logger.warning("保存自动故障切换配置失败: %s", exc)
            ch_cn = "正式审核" if info.get("channel") == "formal" else "实时影子"
            from_m = info.get("from_live_model") if info.get("channel") != "formal" else info.get("from_model")
            to_m = info.get("to_model")
            msg_line = f"⚠️ AI({ch_cn})已自动切换：{from_m} → {to_m}（{info.get('reason', '限流/熔断')}）"
            for r in self.rt.values():
                r.log(now_dt, msg_line)
            title = f"⚠️ AI 模型已自动切换至 {to_m}"
            body = (
                f"- 触发通道：{ch_cn}\n"
                f"- 原模型：{from_m}（{info.get('from_base_url', '')}）\n"
                f"- 新模型：{to_m}（{info.get('to_base_url', '')}）\n"
                f"- 触发原因：{info.get('reason', '--')}\n"
                f"- 提示：可在驾驶舱「设置 → 模型与故障切换」手动改回或更换其他厂商模型。"
            )
            msg = notify.plain_message(title, body, color="orange")
            if self._in_tick:
                self.outbox.append((now_dt, msg, None, None))
            else:
                self.push_pool.submit(self._deliver, now_dt, msg)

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
            if changed_route:
                now_dt = self._clock_override or datetime.now()
                for r in self.rt.values():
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
            need_minutes = ((not closed_day) and t >= 930 and time.time() - self.last_minutes > min_interval)

        # 网络请求在锁外，SSE / 手动确认 / 状态查询不会被行情接口卡住。
        q = None
        if need_quote:
            try:
                q = self.fetch_quotes()
            except Exception as exc:
                logger.warning("行情拉取失败，保留上一轮快照: %s", type(exc).__name__)

        with self.lock:
            self._in_tick = True
            try:
                if q is not None:
                    self.apply_quotes(q, now)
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
                        if ai_open:
                            self.submit_live(now)
                        self.evaluate(now, allow_ai=ai_open)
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
                chart_pts, is_preview, preview_dt = self._compose_payload_chart(r)
                verdict_out = ({k: val for k, val in r.verdict.items() if k != "expires_dt"}
                               if isinstance(r.verdict, dict) else r.verdict)
                stocks.append({
                    "code": r.code, "name": r.p["stock_name"], "state": r.state, "quote": q.get(r.code, {}),
                    "base_volume": int(r.p.get("base_volume") or 0),
                    "t_volume_limit": int(r.p.get("t_volume_limit") or 0),
                    "default_shares": _default_shares(r.p),
                    "chart": chart_pts, "chart_preview": is_preview, "preview_date": preview_dt,
                    "row": r.row, "checks": r.checks, "fired": r.fired,
                    "thresholds": r.p["historical_thresholds"], "calib": r.p.get("calib", {}),
                    "bid_support": bid_support(q.get(r.code, {})),
                    "verdict": verdict_out, "pending": r.pending, "position": r.position,
                    "stale": r.stale, "ai_busy": r.ai_busy, "calibrating": r.calibrating,
                    "overnight_positions": list(r.overnight_positions),
                    "t_count": r.t_count, "signal_count": r.signal_count, "anchors": anchors,
                    "timeline": r.timeline[::-1],
                    "live_ai": self.live_shadow.latest_for(r.code),
                    "signals": [{k: s[k] for k in ("id", "ts", "op", "side", "price", "target", "stop", "ai_score",
                                                   "ai_action", "ai_reason", "approved", "state", "shares",
                                                   "notional", "fill_price", "close_price", "v_result", "v_net")}
                                for s in sigs],
                })
            ai_active, ai_reason = self.ai_window_status()
            ai_start, ai_end, _, _ = self._ai_window_bounds()
            secret_push_keys = ("email_auth_code", "serverchan_key", "feishu_webhook",
                                "wecom_webhook", "email_user", "email_to")
            return {"phase": self.phase, "date": self.date, "updated": self.updated,
                    "trading_day": self.trading_day,
                    "costs": {"notional": costs.notional(self.cfg),
                              "limit_pct": costs.round_trip_pct(self.cfg, slippage=0.0),
                              "slippage_pct": costs.round_trip_pct(self.cfg)},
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
                              "overnight_hold_enabled": bool(self.cfg.get("overnight_hold_enabled", True)),
                              "overnight_stop_loss": float(self.cfg.get("overnight_stop_loss", 0.020)),
                              "overnight_sl_start_at": str(self.cfg.get("overnight_sl_start_at") or "09:40"),
                              "overnight_max_days": int(self.cfg.get("overnight_max_days", 2))},
                    "stocks": stocks}
