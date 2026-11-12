"""盯盘引擎 + 日内状态机（每只票一个）。

    IDLE         空仓狙击态：每 15 秒用最新分时算三个算子；触发 → 后台唤醒 AI
    PENDING      AI 批准（>= 75 分）→ 推送卡片，等你在网页点「已成交」；3 分钟没确认 = 放弃，回 IDLE，绝不追高
    IN_POSITION  持仓待了结：每 3 秒看价格 —— 到止盈价 / 跌破止损且龙头同步跳水 / 14:52 尾盘强平，都推送提醒
    DONE_TODAY   今天的次数用完，收工

每次唤醒 AI（批准和 PASS）都记账；收盘后自动更新分时库、重新校准，并给当天每条批准的信号对账、推送日小结。
"""
from __future__ import annotations

import copy
import os
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timedelta

import pandas as pd

from ..adapters.tencent_spot import fetch_intraday_minutes
from ..log import get_logger
from . import brain, costs, feed, history, indicators, journal, live_brain, live_journal, notify, rules, settings
from .settings import hm, symbols_of

logger = get_logger(__name__)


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
        self.stale = True
        self.timeline: list[str] = []

    def log(self, now: datetime, text: str) -> None:
        self.timeline.append(f"{now:%H:%M:%S} {text}")
        self.timeline = self.timeline[-30:]


class Engine:
    def __init__(self, cfg: dict, db=None):
        self.cfg = cfg
        self.db = db or journal.conn()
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
        self.ai_available = bool(os.getenv("DEEPSEEK_API_KEY"))
        self.last_ai_error = "" if self.ai_available else "未配置 DEEPSEEK_API_KEY"
        self.last_ai_ms: int | None = None
        self.outbox: list[tuple[datetime, dict, str | None, int | None]] = []
        self._in_tick = False
        # 影子AI与正式规则通道隔离：独立队列、独立日志、独立计数，永不推送或下单。
        self.live_shadow = live_brain.LiveShadow(cfg, self.db)
        self.live_versions: dict[str, str] = {}

    # ------------------------------------------------------------------ #
    # 数据
    # ------------------------------------------------------------------ #
    def new_day(self, date: str) -> None:
        self.date, self.trading_day, self.eod_done = date, None, None
        self.eod_digest_sent = None
        self.eod_failures = 0
        self.eod_attempt = 0.0
        self.frames = {}
        self.outbox = []
        self.live_versions = {}
        self.live_shadow.reset_day(date)
        for r in self.rt.values():
            r.reset()
            # 重启后把今天已经发生的次数恢复回来（每天最多 1 次实做 / 3 次信号）
            today = journal.signals_on(self.db, date, r.code, approved=True)
            r.signal_count = len(today)
            r.t_count = sum(1 for s in today if s["fill_price"])
            # 进程重启不能丢掉正在持仓的止盈止损，也不能把待确认信号变成孤儿。
            open_pos = [s for s in today if s["fill_price"] and s["state"] == "IN_POSITION"]
            open_pending = [s for s in today if s["state"] == "PENDING" and not s["fill_price"]]
            if open_pos:
                s = open_pos[-1]
                r.position = {"id": s["id"], "side": s["side"], "fill": float(s["fill_price"]),
                              "shares": s["shares"], "target": s["target"], "stop": s["stop"],
                              "cost_pct": s["cost_pct"]}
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
        # 上次进程在收盘对账前退出：启动时把之前没对完的信号补上。
        try:
            for old_date in journal.ungraded_dates(self.db, before=date, limit=5):
                self.grade_date(old_date)
        except Exception as exc:
            logger.warning("启动补对账失败（下次收盘再试）: %s", exc)

    def fetch_quotes(self) -> dict[str, dict]:
        """网络请求，必须在引擎锁外调用。"""
        return feed.quotes(settings.all_symbols(self.cfg))

    def apply_quotes(self, q: dict[str, dict], now: datetime) -> None:
        """把快照合进内存；部分代码失败时保留旧值，不用空字典覆盖全部行情。"""
        if not q:
            return
        self.quotes.update(q)
        self.last_quote = time.time()
        dates = [feed.quote_date(x) for x in q.values()]
        t = hm(now.strftime("%H:%M"))
        if any(d == self.date for d in dates):
            self.trading_day = True
        elif self.trading_day is not True and t >= 935:
            parsed = [d for d in dates if d]
            if parsed and all(d != self.date for d in parsed):
                # 09:35 后仍然只有昨天的时间戳，才认定休市；盘前缺失一律保持未知。
                self.trading_day = False

    def refresh_quotes(self, now: datetime | None = None) -> None:
        """兼容旧调用：拉取并应用（网络部分仍在调用方线程）。"""
        self.apply_quotes(self.fetch_quotes(), now or datetime.now())

    def fetch_minutes(self) -> dict[str, pd.DataFrame | None]:
        """并发拉取所有标的的当日分钟线，单个失败不影响其他标的。"""
        syms = settings.all_symbols(self.cfg)

        def one(sym: str):
            try:
                return sym, fetch_intraday_minutes(feed.tsym(sym))
            except Exception as exc:
                logger.warning("分钟线 %s 拉取失败: %s", sym, type(exc).__name__)
                return sym, None

        return dict(self.fetch_pool.map(one, syms))

    def apply_minutes(self, fetched: dict[str, pd.DataFrame | None]) -> None:
        for s, m in fetched.items():
            if m is None or m.empty:
                continue
            actual = str(m.attrs.get("date") or "")
            if actual and actual != self.date.replace("-", ""):
                logger.warning("%s 分时返回的是 %s，不是今天 %s，丢弃", s, actual, self.date)
                continue
            today = indicators.from_tencent(m, self.date)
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
    # 实时AI主判（影子）→ 与下面的规则审核通道完全分开
    # ------------------------------------------------------------------ #
    def submit_live(self, now: datetime) -> None:
        """把每个有效行情变化排队给AI。没有固定分析周期，也没有每日调用上限。

        初次分时尚未就绪时先等数据；不是用阈值筛选行情，而是避免让模型在缺失
        龙头/ETF/大盘或量价历史时猜测。入队后即使随后过期也保留研究记录。
        """
        if not self.live_shadow.enabled:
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
        self.live_shadow.collect(now, self.live_versions, self.quotes, self._quote_fresh)

    def close(self) -> None:
        """服务退出时停止接收新事件；已完成的网络请求由worker自行回收/退出。"""
        self.live_shadow.close()
        self.pool.shutdown(wait=False, cancel_futures=False)
        self.fetch_pool.shutdown(wait=False, cancel_futures=False)
        self.push_pool.shutdown(wait=False, cancel_futures=False)

    # ------------------------------------------------------------------ #
    # 规则 → AI（保留作对照，不是实时AI的准入门槛）
    # ------------------------------------------------------------------ #
    def evaluate(self, now: datetime, allow_ai: bool) -> None:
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
            prev_close = q.get("昨收") or float(last["close"])
            # 图表库按 UTC 显示时间：把北京时间直接当 UTC 秒数传过去，坐标轴上就是本地时间
            r.chart = [{"t": int((pd.Timestamp(t) - pd.Timestamp("1970-01-01")).total_seconds()),
                        "p": float(c), "v": float(v), "vol": float(vo), "up": bool(u),
                        "l": float(prev_close * (1 + lc)) if pd.notna(lc) else None}
                       for t, c, v, vo, u, lc in zip(a["datetime"], a["close"], a["vwap"], a["volume"],
                                                     a["close"].diff().fillna(0) >= 0, a["l_chg"])]
            if not allow_ai or r.state != "IDLE" or r.ai_busy:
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
        self.ai_calls += 1
        r.ai_busy = True
        r.log(now, f"{op} 触发 → 唤醒 AI 审核")

        def job():
            t0 = time.perf_counter()

            def done(raw, err, verdict, ctx=""):
                return {"op": op, "side": side, "ctx": ctx, "raw": raw, "err": err, "verdict": verdict,
                        "stat": stat, "row": row_snapshot, "asked_at": asked_at, "day": day,
                        "trigger_price": trigger_price,
                        "elapsed_ms": int((time.perf_counter() - t0) * 1000)}

            try:
                news = feed.news(r.code, hours=24, limit=5)
                ctx = brain.build_context(asked_at.strftime("%H:%M"), r.p, op, side, row_snapshot,
                                          checks_snapshot, stat, q, news, th)
                raw, err = brain.ask(ctx, self.cfg)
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
        shares_hint = r.p.get("t_volume_limit") or r.p.get("base_volume") or None
        notional = costs.notional(self.cfg, price or trigger, shares_hint)
        cost_pct = costs.round_trip_pct(self.cfg, price or trigger, shares_hint)

        valid_until = asked_at + timedelta(minutes=self.cfg["pending_timeout_min"])
        reason = ""
        if v.approved:
            if r.state != "IDLE":
                reason = "状态已变，信号作废"
            elif res.get("day") not in (None, self.date):
                reason = "AI 结果跨日，信号作废"
            elif not price or not trigger:
                reason = "缺少最新价，无法定止盈止损"
            elif res.get("op") not in r.fired:
                reason = "AI 返回时算子已不再成立"
            elif abs(price / trigger - 1) > float(self.cfg.get("max_price_drift", 0.003)):
                reason = f"价格已从 {trigger:.2f} 漂移到 {price:.2f}，超过追价上限"
            elif not self._quote_fresh(q, now):
                reason = "行情快照已过期，信号作废"
            elif _limit_blocked(q, side):
                reason = "已到涨停/跌停，不追"
            elif v.target_pct is None or v.target_pct <= cost_pct + 0.001:
                reason = f"止盈 {v.target_pct or 0:.2%} 不足以覆盖往返成本 {cost_pct:.2%}"
            elif (now - asked_at).total_seconds() > float(self.cfg.get("max_ai_latency_sec", 90)):
                reason = f"AI 耗时 {(now - asked_at).total_seconds():.0f} 秒，超过实时性上限"
            elif now >= valid_until:
                reason = "AI 返回时确认窗口已过"

        approved = v.approved and not reason
        if reason:
            v.note = (v.note + "；" if v.note else "") + reason
        tp, sl = (v.target_pct, v.stop_pct) if approved else (None, None)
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
            asked_at=asked_at.strftime("%Y-%m-%d %H:%M:%S"), ai_ms=res.get("elapsed_ms"))
        r.verdict = {"id": sid, "time": now.strftime("%H:%M:%S"), "op": res["op"], "side": side, **v.to_dict(),
                     "approved": approved, "price": price, "target": target, "stop": stop,
                     "cost_pct": cost_pct, "notional": notional, "ai_state": ai_state}
        if not approved:
            r.log(now, f"AI 否决/失效（{v.confidence}分）：{v.reason or v.note}")
            return sid
        r.state = "PENDING"
        r.signal_count += 1
        r.pending = {"id": sid, "side": side, "op": res["op"], "price": price, "target": target, "stop": stop,
                     "expires": valid_until.strftime("%H:%M:%S"), "expires_dt": valid_until, "tp": tp, "sl": sl}
        r.log(now, f"AI 批准 {v.confidence} 分 → 推送，等你确认（{valid_until:%H:%M:%S} 前）")
        msg = notify.signal_message({
            "name": r.p["stock_name"], "code": r.code, "side": side, "op": res["op"], "price": price,
            "target": target, "stop": stop, "dev": row.get("dev") or 0.0,
            "spread": (row.get("l_chg") or 0.0) - (row.get("chg") or 0.0),
            "win_rate": stat.get("win_rate"), "hist_n": stat.get("n", 0), "score": v.confidence,
            "reason": v.reason, "valid_until": valid_until.strftime("%H:%M"),
            "cost_pct": cost_pct, "notional": notional,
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
                elif t >= hm(self.cfg["force_close_at"]):
                    # 行情断了也要按时提醒尾盘了结，但不能假装知道现价。
                    self._manage_position(r, 0.0, t, now, quote_fresh=False)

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
            # PDF 的 -1.5% 是硬止损，不再等“龙头同步跳水”才认错。
            result = "止损"
            text = f"现价 {price:.2f} 触及止损 {pos['stop']:.2f}：判断失误，认亏" \
                   f"{'卖出' if buy else '买回'}，把股数还原成底仓"
        elif t >= hm(self.cfg["force_close_at"]):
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

    # 网页上的操作 ------------------------------------------------------------
    def confirm(self, sid: int, price: float | None = None, shares: int | None = None,
                now: datetime | None = None) -> str:
        now = now or datetime.now()
        with self.lock:
            for r in self.rt.values():
                if r.state == "PENDING" and r.pending and r.pending["id"] == sid:
                    expires = r.pending.get("expires_dt")
                    if expires is not None and now >= expires:
                        self._expire_pending(r, now)
                        return "这条信号已过期，等下一次，不要追"
                    if shares is not None and (int(shares) <= 0 or int(shares) % 100):
                        return "股数必须是 100 的整数倍"
                    bank = int(r.p.get("base_volume") or 0)
                    if shares is not None and bank and int(shares) > bank:
                        return f"股数超过底仓 {bank} 股"
                    fill = float(price or r.pending["price"])
                    buy = r.pending["side"] == "BUY_T"
                    tp, sl = r.pending["tp"], r.pending["sl"]
                    cost_pct = costs.round_trip_pct(self.cfg, fill, shares)
                    notional = costs.notional(self.cfg, fill, shares)
                    if tp is None or tp <= cost_pct + 0.001:
                        # 股数太小，最低佣金会把止盈整个吃掉 —— 这种单子不该成交。
                        size = f"{shares} 股" if shares else "默认名义金额"
                        return (f"按{size}算，往返成本 {cost_pct:.2%} 已经吃掉 "
                                f"{tp or 0:.2%} 止盈，这一单别做")
                    r.position = {"id": sid, "side": r.pending["side"], "fill": fill, "shares": shares,
                                  "target": round(fill * (1 + tp if buy else 1 - tp), 2),
                                  "stop": round(fill * (1 - sl if buy else 1 + sl), 2),
                                  "cost_pct": cost_pct}
                    r.pending, r.state = None, "IN_POSITION"
                    r.t_count += 1
                    journal.update_signal(self.db, sid, fill_price=fill, fill_at=now.strftime("%Y-%m-%d %H:%M:%S"),
                                          state="IN_POSITION", shares=shares, cost_pct=cost_pct,
                                          notional=notional)
                    r.log(now, f"你确认已成交 @ {fill:.2f}，进入持仓待了结：止盈 {r.position['target']:.2f} / "
                               f"止损 {r.position['stop']:.2f} / {self.cfg['force_close_at']} 强平")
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
            for r in self.rt.values():
                if r.position and r.position["id"] == sid:
                    px = float(price or self.quotes.get(r.code, {}).get("最新价") or r.position["fill"])
                    now = datetime.now()
                    journal.update_signal(self.db, sid, state="手动了结", close_price=px,
                                          close_at=now.strftime("%Y-%m-%d %H:%M:%S"))
                    r.log(now, f"你手动了结 @ {px:.2f}")
                    r.position = None
                    r.state = "DONE_TODAY" if r.t_count >= self.cfg["max_t_per_day"] else "IDLE"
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
        for s in sigs:
            if not s.get("price") or not s.get("target") or not s.get("stop"):
                continue
            day = history.load_store(s["code"])
            if day is None:
                continue
            day = day[day["datetime"].dt.strftime("%Y-%m-%d") == date].reset_index(drop=True)
            if day.empty:
                continue
            day = day.copy()
            day["hm"] = day["datetime"].dt.hour * 100 + day["datetime"].dt.minute
            idx = day.index[day["datetime"] <= pd.Timestamp(s["ts"])]
            if not len(idx):
                continue
            tp = abs(s["target"] / s["price"] - 1)
            sl = abs(s["stop"] / s["price"] - 1)
            cost_pct = s.get("cost_pct")
            if cost_pct is None:
                cost_pct = costs.round_trip_pct(self.cfg, s["price"], s.get("shares"))
            o = history.outcome(day, int(idx[-1]), s["side"], tp, sl, hm(self.cfg["force_close_at"]),
                                cost_pct, entry=float(s["price"]))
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
            text += "\n\n" + live_report.text(self.db, date)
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
    def tick(self, now: datetime | None = None) -> None:
        now = now or datetime.now()
        date = now.strftime("%Y-%m-%d")
        t = hm(now.strftime("%H:%M"))
        with self.lock:
            if date != self.date:
                self.new_day(date)
            self.phase = _phase(t)
            live = self.phase == "盘中"
            need_quote = live or time.time() - self.last_quote > 60
            need_minutes = (t >= 930 and time.time() - self.last_minutes >
                            (self.cfg["minute_refresh_sec"] if live else 600))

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
                if self.trading_day is False:
                    self.phase = "休市"
                else:
                    if live:
                        rows = [(c, v["最新价"], v["涨跌幅"], v["成交量_手"], v["成交额_万"])
                                for c, v in self.quotes.items() if self._quote_fresh(v, now)]
                        journal.add_snapshots(self.db, now.strftime("%Y-%m-%d %H:%M:%S"), rows)
                    self.collect(now)
                    if live:
                        self.submit_live(now)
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
                        if live:
                            self.submit_live(now)
                        self.evaluate(now, allow_ai=live)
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
                anchors = []
                for role, label in (("stock", "★ 底仓"), ("leader", "⚓ 龙头"), ("etf", "📦 行业ETF"), ("index", "🧭 大盘")):
                    s = r.syms[role]
                    qq = q.get(s, {})
                    f = self.frames.get(s)
                    last = f.iloc[-1] if f is not None and len(f) else None
                    anchors.append({"role": label, "code": s, "name": qq.get("名称", s), "price": qq.get("最新价"),
                                    "chg": qq.get("涨跌幅"),
                                    "dev": None if last is None or pd.isna(last["dev"]) else float(last["dev"]),
                                    "speed3": None if last is None or pd.isna(last["speed3"]) else float(last["speed3"])})
                sigs = journal.signals_on(self.db, self.date or "", r.code)
                stocks.append({
                    "code": r.code, "name": r.p["stock_name"], "state": r.state, "quote": q.get(r.code, {}),
                    "chart": r.chart, "row": r.row, "checks": r.checks, "fired": r.fired,
                    "thresholds": r.p["historical_thresholds"], "calib": r.p.get("calib", {}),
                    "verdict": r.verdict, "pending": r.pending, "position": r.position,
                    "stale": r.stale, "ai_busy": r.ai_busy,
                    "t_count": r.t_count, "signal_count": r.signal_count, "anchors": anchors,
                    "timeline": r.timeline[::-1],
                    "live_ai": self.live_shadow.latest_for(r.code),
                    "signals": [{k: s[k] for k in ("id", "ts", "op", "side", "price", "target", "stop", "ai_score",
                                                   "ai_action", "ai_reason", "approved", "state")} for s in sigs],
                })
            return {"phase": self.phase, "date": self.date, "updated": self.updated,
                    "trading_day": self.trading_day,
                    "ai_health": {"available": self.ai_available, "last_error": self.last_ai_error,
                                  "last_ms": self.last_ai_ms, "calls": self.ai_calls,
                                  "max_calls": int(self.cfg.get("max_ai_calls_per_day", 20))},
                    "channels": [notify.NAMES[k] for k in notify.targets(self.cfg)],
                    "live_ai": {**self.live_shadow.payload(),
                                "today": live_journal.summary(self.db, self.date or "")},
                    "push_cfg": {k: (v if not isinstance(v, str)
                                     else ("已配置" if v and k in ("email_auth_code", "serverchan_key",
                                                                   "email_user", "email_to")
                                           else (v[:12] + "…" if v and len(v) > 14 else v)))
                                 for k, v in self.cfg.get("push", {}).items()},
                    "push_log": journal.push_logs(self.db, 20),
                    "rules": {"windows": self.cfg["windows"], "force_close_at": self.cfg["force_close_at"],
                              "ai_min_score": self.cfg["ai_min_score"]},
                    "stocks": stocks}
