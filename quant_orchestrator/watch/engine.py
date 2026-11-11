"""盯盘引擎 + 日内状态机（每只票一个）。

    IDLE         空仓狙击态：每 15 秒用最新分时算三个算子；触发 → 后台唤醒 AI
    PENDING      AI 批准（>= 75 分）→ 推送卡片，等你在网页点「已成交」；3 分钟没确认 = 放弃，回 IDLE，绝不追高
    IN_POSITION  持仓待了结：每 3 秒看价格 —— 到止盈价 / 跌破止损且龙头同步跳水 / 14:52 尾盘强平，都推送提醒
    DONE_TODAY   今天的次数用完，收工

每次唤醒 AI（批准和 PASS）都记账；收盘后自动更新分时库、重新校准，并给当天每条批准的信号对账、推送日小结。
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timedelta

import pandas as pd

from ..adapters.tencent_spot import fetch_intraday_minutes
from ..log import get_logger
from . import brain, feed, history, indicators, journal, notify, rules, settings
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
    book = q.get("五档") or {}
    try:
        b = sum(float(v) for _, v in book.get("买", [])[:3])
        a = sum(float(v) for _, v in book.get("卖", [])[:3])
        return b >= a
    except (TypeError, ValueError):
        return None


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
        self.ai_busy = False
        self.verdict: dict | None = None
        self.checks: dict = {}
        self.fired: list[str] = []
        self.row: dict = {}
        self.chart: list[dict] = []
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
        self.futures: list[tuple[str, Future]] = []
        self.last_quote = 0.0
        self.last_minutes = 0.0
        self.eod_done: str | None = None
        self.updated = ""

    # ------------------------------------------------------------------ #
    # 数据
    # ------------------------------------------------------------------ #
    def new_day(self, date: str) -> None:
        self.date, self.trading_day, self.eod_done = date, None, None
        for r in self.rt.values():
            r.reset()
            # 重启后把今天已经发生的次数恢复回来（每天最多 1 次实做 / 3 次信号）
            today = journal.signals_on(self.db, date, r.code, approved=True)
            r.signal_count = len(today)
            r.t_count = sum(1 for s in today if s["fill_price"])
        for s in settings.all_symbols(self.cfg):
            df = history.load_store(s)
            if df is not None:
                d = df[df["datetime"].dt.strftime("%Y-%m-%d") < date]
                keep = sorted(d["datetime"].dt.date.unique())[-2:]
                self.prev_days[s] = d[d["datetime"].dt.date.isin(keep)]

    def refresh_quotes(self) -> None:
        q = feed.quotes(settings.all_symbols(self.cfg))
        self.quotes = q
        self.last_quote = time.time()
        first = q.get(self.cfg["profiles"][0]["stock_code"])
        if first and self.trading_day is None:
            self.trading_day = feed.quote_date(first) == self.date

    def refresh_minutes(self) -> None:
        for s in settings.all_symbols(self.cfg):
            m = fetch_intraday_minutes(feed.tsym(s))
            if m is None or m.empty:
                continue
            today = indicators.from_tencent(m, self.date)
            prev = self.prev_days.get(s)
            df = pd.concat([prev, today]) if prev is not None and len(prev) else today
            q = self.quotes.get(s, {})
            ind = indicators.add(df.drop_duplicates("datetime", keep="last"), is_index=history.is_index(s),
                                 prev_close_today=q.get("昨收") or None)
            self.frames[s] = ind[ind["datetime"].dt.strftime("%Y-%m-%d") == self.date].reset_index(drop=True)
        self.last_minutes = time.time()

    # ------------------------------------------------------------------ #
    # 规则 → AI
    # ------------------------------------------------------------------ #
    def evaluate(self, now: datetime, allow_ai: bool) -> None:
        for r in self.rt.values():
            fr = [self.frames.get(r.syms[k]) for k in ("stock", "leader", "etf", "index")]
            if any(f is None or f.empty for f in fr):
                continue
            th = r.p["historical_thresholds"]
            a = rules.evaluate(rules.align(*fr), th, self.cfg)
            last = a.iloc[-1]
            q = self.quotes.get(r.code, {})
            r.row = {k: (None if pd.isna(v) else (float(v) if isinstance(v, (int, float)) else v))
                     for k, v in last.items() if k not in ("datetime", "day")}
            r.checks = rules.checks(last, th, self.cfg, bid_support(q))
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
            for op in r.fired:
                last_w = r.last_wake.get(op)
                if last_w and now - last_w < timedelta(minutes=self.cfg["ai_cooldown_min"]):
                    continue
                self.wake_ai(r, op, last, now)
                break

    def wake_ai(self, r: Runtime, op: str, last: pd.Series, now: datetime) -> None:
        side = rules.OPS[op]
        stat = (r.p.get("calib", {}).get("stats", {}) or {}).get(op)
        if stat is not None:
            stat = {**stat, "days": r.p["calib"].get("days_stats")}
        th = r.p["historical_thresholds"]
        q = dict(self.quotes.get(r.code, {}))
        ctx = brain.build_context(now.strftime("%H:%M"), r.p, op, side, r.row, r.checks[op], stat, q,
                                  feed.news(r.code, hours=24, limit=5), th)
        r.ai_busy = True
        r.last_wake[op] = now
        r.log(now, f"{op} 触发 → 唤醒 AI 审核")

        def job():
            raw, err = brain.ask(ctx, self.cfg)
            v = (brain.parse(raw, side, self.cfg["ai_min_score"], th["target_profit_rate"], th["hard_stop_loss"])
                 if raw else brain.Verdict(note=err or "AI 无回复"))
            return {"op": op, "side": side, "ctx": ctx, "raw": raw, "err": err, "verdict": v,
                    "stat": stat, "row": dict(r.row), "asked_at": now}

        self.futures.append((r.code, self.pool.submit(job)))

    def collect(self) -> None:
        keep = []
        for code, fut in self.futures:
            if not fut.done():
                keep.append((code, fut))
                continue
            r = self.rt[code]
            r.ai_busy = False
            try:
                self.on_verdict(r, fut.result(), datetime.now())
            except Exception as exc:
                logger.warning("处理 %s AI 结果失败: %s", code, exc)
        self.futures = keep

    def on_verdict(self, r: Runtime, res: dict, now: datetime) -> int:
        v: brain.Verdict = res["verdict"]
        side, row = res["side"], res["row"]
        price = float(self.quotes.get(r.code, {}).get("最新价") or row.get("close") or 0)
        buy = side == "BUY_T"
        tp, sl = (v.target_pct, v.stop_pct) if v.approved else (None, None)
        target = round(price * (1 + tp if buy else 1 - tp), 2) if tp else None
        stop = round(price * (1 - sl if buy else 1 + sl), 2) if sl else None
        valid_until = now + timedelta(minutes=self.cfg["pending_timeout_min"])
        stat = res["stat"] or {}
        approved = v.approved and r.state == "IDLE"
        sid = journal.add_signal(
            self.db, ts=now.strftime("%Y-%m-%d %H:%M:%S"), date=now.strftime("%Y-%m-%d"), code=r.code,
            name=r.p["stock_name"], op=res["op"], side=side, price=price, target=target, stop=stop,
            valid_until=valid_until.strftime("%Y-%m-%d %H:%M:%S"), ai_action=v.action, ai_score=v.confidence,
            ai_reason=v.reason, ai_note=v.note, ai_raw=res["raw"], ai_error=res["err"], context=res["ctx"],
            hist_n=stat.get("n"), hist_win=stat.get("win_rate"), approved=int(approved), pushed=int(approved),
            state="PENDING" if approved else "PASS")
        r.verdict = {"id": sid, "time": now.strftime("%H:%M:%S"), "op": res["op"], "side": side, **v.to_dict(),
                     "approved": approved, "price": price, "target": target, "stop": stop}
        if not approved:
            r.log(now, f"AI 否决（{v.confidence}分）：{v.reason or v.note}")
            return sid
        r.state = "PENDING"
        r.signal_count += 1
        r.pending = {"id": sid, "side": side, "op": res["op"], "price": price, "target": target, "stop": stop,
                     "expires": valid_until.strftime("%H:%M:%S"), "tp": tp, "sl": sl}
        r.log(now, f"AI 批准 {v.confidence} 分 → 推送，等你确认（{valid_until:%H:%M:%S} 前）")
        msg = notify.signal_message({
            "name": r.p["stock_name"], "code": r.code, "side": side, "op": res["op"], "price": price,
            "target": target, "stop": stop, "dev": row.get("dev") or 0.0,
            "spread": (row.get("l_chg") or 0.0) - (row.get("chg") or 0.0),
            "win_rate": stat.get("win_rate"), "hist_n": stat.get("n", 0), "score": v.confidence,
            "reason": v.reason, "valid_until": valid_until.strftime("%H:%M")})
        self._send(now, msg)
        return sid

    def _send(self, now: datetime, msg: dict, only: str | None = None) -> list[dict]:
        res = notify.send(self.cfg, msg, only)
        journal.add_push_log(self.db, now.strftime("%Y-%m-%d %H:%M:%S"), msg["title"], res)
        return res

    # ------------------------------------------------------------------ #
    # 状态机
    # ------------------------------------------------------------------ #
    def manage(self, now: datetime) -> None:
        t = hm(now.strftime("%H:%M"))
        for r in self.rt.values():
            price = float(self.quotes.get(r.code, {}).get("最新价") or 0)
            if not price:
                continue
            if r.state == "PENDING" and r.pending and now.strftime("%H:%M:%S") >= r.pending["expires"]:
                journal.update_signal(self.db, r.pending["id"], state="未确认")
                r.log(now, "3 分钟没确认成交，放弃这次信号，回到 IDLE")
                r.state, r.pending = "IDLE", None
            elif r.state == "IN_POSITION" and r.position:
                self._manage_position(r, price, t, now)

    def _manage_position(self, r: Runtime, price: float, t: int, now: datetime) -> None:
        pos = r.position
        buy = pos["side"] == "BUY_T"
        leader_dive = (r.row.get("l_speed5") or 0) < 0
        name = r.p["stock_name"]
        result = text = None
        if (price >= pos["target"]) if buy else (price <= pos["target"]):
            result = "止盈"
            text = (f"现价 {price:.2f} 到了止盈价 {pos['target']:.2f}。挂了条件单的应已成交；没挂的现在"
                    f"{'卖出' if buy else '买回'} {pos.get('shares') or '今天做T的'} 股")
        elif ((price <= pos["stop"]) if buy else (price >= pos["stop"])) and (leader_dive if buy else True):
            result = "止损"
            text = f"现价 {price:.2f} 触及止损 {pos['stop']:.2f}" + ("，龙头同步跳水" if buy else "") + \
                   f"：判断失误，认亏{'卖出' if buy else '买回'}，把股数还原成底仓"
        elif t >= hm(self.cfg["force_close_at"]):
            result = "尾盘了结"
            text = f"{self.cfg['force_close_at']} 尾盘强平：现价 {price:.2f}，没到止盈也要" \
                   f"{'卖出今天多买的' if buy else '买回今天卖掉的'}筹码，收盘股数必须和早上一样"
        if not result:
            return
        journal.update_signal(self.db, pos["id"], state=result, close_price=price,
                              close_at=now.strftime("%Y-%m-%d %H:%M:%S"))
        r.log(now, f"{result}：{text}")
        r.position = None
        r.state = "DONE_TODAY" if r.t_count >= self.cfg["max_t_per_day"] else "IDLE"
        color = {"止盈": "red", "止损": "grey", "尾盘了结": "orange"}[result]
        self._send(now, notify.plain_message(f"{'✅' if result == '止盈' else '⚠️'} {name} {result}", text, color))

    # 网页上的操作 ------------------------------------------------------------
    def confirm(self, sid: int, price: float | None = None, shares: int | None = None) -> str:
        with self.lock:
            for r in self.rt.values():
                if r.state == "PENDING" and r.pending and r.pending["id"] == sid:
                    fill = float(price or r.pending["price"])
                    buy = r.pending["side"] == "BUY_T"
                    tp, sl = r.pending["tp"], r.pending["sl"]
                    r.position = {"id": sid, "side": r.pending["side"], "fill": fill, "shares": shares,
                                  "target": round(fill * (1 + tp if buy else 1 - tp), 2),
                                  "stop": round(fill * (1 - sl if buy else 1 + sl), 2)}
                    r.pending, r.state = None, "IN_POSITION"
                    r.t_count += 1
                    now = datetime.now()
                    journal.update_signal(self.db, sid, fill_price=fill, fill_at=now.strftime("%Y-%m-%d %H:%M:%S"),
                                          state="IN_POSITION")
                    r.log(now, f"你确认已成交 @ {fill:.2f}，进入持仓待了结：止盈 {r.position['target']:.2f} / "
                               f"止损 {r.position['stop']:.2f} / {self.cfg['force_close_at']} 强平")
                    return "ok"
        return "这条信号已经不在待确认状态"

    def dismiss(self, sid: int) -> str:
        with self.lock:
            for r in self.rt.values():
                if r.pending and r.pending["id"] == sid:
                    journal.update_signal(self.db, sid, state="放弃")
                    r.log(datetime.now(), "你放弃了这次信号")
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
        """网页上「让 AI 现在看一眼」：不管有没有触发，用最接近满足的算子问一次（只显示，不推送）。"""
        with self.lock:
            r = self.rt.get(code)
            if not r or not r.checks:
                return "还没有数据"
            if r.ai_busy:
                return "AI 正在审核"
            op = max(r.checks, key=lambda k: sum(c["ok"] for c in r.checks[k]) / len(r.checks[k]))
            stat = (r.p.get("calib", {}).get("stats", {}) or {}).get(op)
            th = r.p["historical_thresholds"]
            ctx = brain.build_context(datetime.now().strftime("%H:%M"), r.p, op, rules.OPS[op], r.row,
                                      r.checks[op], stat, dict(self.quotes.get(code, {})),
                                      feed.news(code, hours=24, limit=5), th)
            ctx = "（这是手动询问，规则并未触发；条件没满足就该 PASS）\n" + ctx
            raw, err = brain.ask(ctx, self.cfg)
            v = (brain.parse(raw, rules.OPS[op], self.cfg["ai_min_score"], th["target_profit_rate"],
                             th["hard_stop_loss"]) if raw else brain.Verdict(note=err))
            r.verdict = {"id": None, "time": datetime.now().strftime("%H:%M:%S"), "op": f"{op}（手动询问）",
                         "side": rules.OPS[op], **v.to_dict(), "approved": False, "price": None,
                         "target": None, "stop": None}
            r.log(datetime.now(), f"手动询问 AI（{op}）：{v.action} {v.confidence}分 {v.reason or v.note}")
            return "ok"

    # ------------------------------------------------------------------ #
    # 收盘
    # ------------------------------------------------------------------ #
    def end_of_day(self, now: datetime) -> None:
        date = now.strftime("%Y-%m-%d")
        sigs = journal.signals_on(self.db, date, approved=True)
        calib_today = all(str(p.get("calib", {}).get("updated", ""))[:10] == date for p in self.cfg["profiles"])
        if not sigs and calib_today:
            self.eod_done = date
            return
        calib = history.calibrate(self.cfg, fetch=True)          # 把今天滚进分时库 + 重算阈值/胜率
        for p in self.cfg["profiles"]:
            c = calib.get(p["stock_code"], {})
            p["calib"] = c
            p["historical_thresholds"].update(c.get("thresholds", {}))
        for s in sigs:
            if s["graded"]:
                continue
            day = history.load_store(s["code"])
            if day is None:
                continue
            day = day[day["datetime"].dt.strftime("%Y-%m-%d") == date].reset_index(drop=True)
            day["hm"] = day["datetime"].dt.hour * 100 + day["datetime"].dt.minute
            idx = day.index[day["datetime"] <= pd.Timestamp(s["ts"])]
            if not len(idx) or not s["target"]:
                continue
            tp = abs(s["target"] / s["price"] - 1)
            sl = abs(s["stop"] / s["price"] - 1)
            o = history.outcome(day, int(idx[-1]), s["side"], tp, sl, hm(self.cfg["force_close_at"]),
                                self.cfg["cost_round_trip"])
            journal.update_signal(self.db, s["id"], v_result=o["result"], v_net=o["net"],
                                  v_minutes=o["minutes"], graded=1)
        lines = []
        for s in journal.signals_on(self.db, date, approved=True):
            net = f"{s['v_net']:+.2%}" if s["v_net"] is not None else "-"
            lines.append(f"{s['ts'][11:16]} {s['name']} {s['op']} AI {s['ai_score']}分 → {s['v_result'] or '未对账'} {net}"
                         f"（你：{s['state']}）")
        wakes = len(journal.signals_on(self.db, date))
        text = (f"规则唤醒 AI {wakes} 次，批准推送 {len(sigs)} 次\n" + ("\n".join(lines) or "今天没有信号") +
                "\n\n累计：\n" + journal.report(self.db))
        self._send(now, notify.plain_message(f"📊 {date} 做T日小结", text, "blue"))
        self.eod_done = date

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
            if live or time.time() - self.last_quote > 60:
                self.refresh_quotes()
            if self.trading_day is False:
                self.phase = "休市"
                return
            if live:
                rows = [(c, q["最新价"], q["涨跌幅"], q["成交量_手"], q["成交额_万"]) for c, q in self.quotes.items()]
                journal.add_snapshots(self.db, now.strftime("%Y-%m-%d %H:%M:%S"), rows)
            stale = time.time() - self.last_minutes > (self.cfg["minute_refresh_sec"] if live else 600)
            if stale and t >= 930:
                self.refresh_minutes()
                self.evaluate(now, allow_ai=live)
            self.collect()
            if live:
                self.manage(now)
            elif t >= 1452:
                self.manage(now)                    # 收盘后也要把没了结的提醒发出去
            self.updated = now.strftime("%H:%M:%S")
        if t >= 1505 and self.trading_day and self.eod_done != date:
            try:
                self.end_of_day(now)
            except Exception as exc:
                logger.warning("收盘对账失败: %s", exc)
                self.eod_done = date

    def run_forever(self, stop: threading.Event) -> None:
        while not stop.is_set():
            try:
                self.tick()
            except Exception as exc:
                logger.warning("盯盘循环出错: %s", exc)
            stop.wait(self.cfg["poll_sec"])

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
                    "t_count": r.t_count, "signal_count": r.signal_count, "anchors": anchors,
                    "timeline": r.timeline[::-1],
                    "signals": [{k: s[k] for k in ("id", "ts", "op", "side", "price", "target", "stop", "ai_score",
                                                   "ai_action", "ai_reason", "approved", "state")} for s in sigs],
                })
            return {"phase": self.phase, "date": self.date, "updated": self.updated,
                    "trading_day": self.trading_day,
                    "channels": [notify.NAMES[k] for k in notify.targets(self.cfg)],
                    "push_cfg": {k: (v[:12] + "…" if v and len(v) > 14 else v)
                                 for k, v in self.cfg.get("push", {}).items()},
                    "push_log": journal.push_logs(self.db, 20),
                    "rules": {"windows": self.cfg["windows"], "force_close_at": self.cfg["force_close_at"],
                              "ai_min_score": self.cfg["ai_min_score"]},
                    "stocks": stocks}
