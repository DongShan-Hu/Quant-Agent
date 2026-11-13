"""实时 AI 主判：每个行情事件都带着同一只票的连续记忆工作。

这里刻意不复用 ``brain`` 的“规则已触发，请审核这个方向”提示词。
本模块让模型先识别形态，代码只负责校验输出、判断时效和留档。
模型输出不是交易指令；影子模式下绝不进入正式信号状态机，也不推送。
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import threading
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Callable

import pandas as pd

from ..log import get_logger
from . import llm

logger = get_logger(__name__)

SYSTEM_PROMPT = """你是一名实时观察A股分时盘面的日内做T分析员，服务对象已有底仓、不能盯盘。
你不是规则审核员：没有任何固定指标阈值能授权或否决你的观察。请直接从本股量价路径、
盘口、龙头、行业ETF、大盘及连续记忆中识别形态，判断未来5到30分钟是否出现正T或倒T机会。

事实与纪律：
- 正T BUY_T 是先买后卖；倒T SELL_T 是先卖底仓、稍后接回，收盘前必须恢复底仓。
- 指标是事实，不是买入卖出公式。过热不等于必跌，超卖不等于必涨；主动寻找反证。
- WATCH 表示值得观察但证据未齐；CANDIDATE 表示形态和确认已较完整，仍只是研究判断。
- 不要迎合上一判断，不要编造未见数据，不要事后归因，不要用日线趋势代替日内证据。
- 结合最近记忆修正当前市场阶段；若条件失效要明确写 invalidation_triggered=true。
- hypothesis_log 是此前事件产生的假设，有些可能尚未验证；主动用最新事实支持、修正或推翻它。
- 本请求带 sequence；不要因为新事件到来而假装看到了输入之外的行情。
- expected_space_pct、stop_pct 是百分数数值，例如 1.1 表示 1.1%，不是 0.011。
- 只输出一个JSON对象，不要Markdown。

{
 "market_version":"原样复制输入版本",
 "regime":"不超过30字的当前形态",
 "action":"PASS或WATCH或CANDIDATE",
 "direction":"BUY_T或SELL_T或NONE",
 "evidence":["支持当前判断的事实，最多4条"],
 "counter_evidence":["反对当前判断的事实，最多3条"],
 "confirmation":"从观察升级为候选还缺什么；已是候选则写已确认依据",
 "invalidation":"使判断失效的明确价格或量价条件",
 "invalidation_triggered":false,
 "confidence":0到1的小数,
 "horizon_minutes":5到30的整数,
 "expected_space_pct":非负百分数，不知道填0,
 "stop_pct":非负百分数，不知道填0,
 "memory_update":{"phase":"市场阶段","key_levels":["关键位"],"active_thesis":"当前假设","last_judgement":"本次结论"}
}"""

ACTIONS = {"PASS", "WATCH", "CANDIDATE"}
DIRECTIONS = {"BUY_T", "SELL_T", "NONE"}


@dataclass
class LiveVerdict:
    market_version: str = ""
    regime: str = ""
    action: str = "PASS"
    direction: str = "NONE"
    evidence: list[str] = field(default_factory=list)
    counter_evidence: list[str] = field(default_factory=list)
    confirmation: str = ""
    invalidation: str = ""
    invalidation_triggered: bool = False
    confidence: float = 0.0
    horizon_minutes: int = 15
    expected_space_pct: float = 0.0
    stop_pct: float = 0.0
    memory_update: dict = field(default_factory=dict)
    note: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def _texts(value, limit: int, length: int = 140) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(x)[:length] for x in value[:limit] if x is not None]


def _number(value, default=0.0, lo=0.0, hi=100.0):
    try:
        x = float(value)
    except (TypeError, ValueError):
        return default
    return min(hi, max(lo, x))


def parse_verdict(raw: str, market_version: str) -> LiveVerdict:
    """严格限定动作/方向/概率范围；坏JSON fail-closed，不能成为候选。"""
    try:
        d = json.loads(raw.strip()[raw.find("{"): raw.rfind("}") + 1])
        if not isinstance(d, dict):
            raise ValueError("not object")
    except (ValueError, TypeError):
        return LiveVerdict(market_version=market_version, note="AI回复不是JSON")
    action = str(d.get("action", "PASS")).upper()
    direction = str(d.get("direction", "NONE")).upper()
    note = ""
    if action not in ACTIONS:
        action, note = "PASS", "未知动作，按PASS"
    if direction not in DIRECTIONS:
        direction, note = "NONE", "未知方向，按NONE"
    if action == "PASS":
        direction = "NONE"
    elif direction == "NONE":
        action, note = "PASS", "观察/候选没有有效方向，按PASS"
    returned_version = str(d.get("market_version") or "")
    if returned_version != market_version:
        note = (note + "；" if note else "") + "返回行情版本与请求不一致"
    memory = d.get("memory_update") if isinstance(d.get("memory_update"), dict) else {}
    memory = {k: (copy.deepcopy(v) if k == "key_levels" and isinstance(v, list) else str(v)[:500])
              for k, v in memory.items() if k in ("phase", "key_levels", "active_thesis", "last_judgement")}
    return LiveVerdict(
        market_version=market_version, regime=str(d.get("regime") or "")[:80], action=action,
        direction=direction, evidence=_texts(d.get("evidence"), 4),
        counter_evidence=_texts(d.get("counter_evidence"), 3),
        confirmation=str(d.get("confirmation") or "")[:300], invalidation=str(d.get("invalidation") or "")[:300],
        invalidation_triggered=d.get("invalidation_triggered") is True,
        confidence=_number(d.get("confidence"), lo=0.0, hi=1.0),
        horizon_minutes=int(_number(d.get("horizon_minutes"), default=15, lo=5, hi=30)),
        expected_space_pct=_number(d.get("expected_space_pct"), hi=20),
        stop_pct=_number(d.get("stop_pct"), hi=20), memory_update=memory, note=note)


def _finite(value):
    try:
        x = float(value)
        return x if pd.notna(x) else None
    except (TypeError, ValueError):
        return None


def _compact_quote(q: dict) -> dict:
    keys = ("最新价", "昨收", "今开", "涨跌幅", "最高", "最低", "成交量_手", "成交额_万",
            "外盘_手", "内盘_手", "量比", "时间", "涨停价", "跌停价")
    out = {k: q.get(k) for k in keys if q.get(k) is not None}
    book = q.get("五档") or {}
    out["五档"] = {"买": (book.get("买") or [])[:3], "卖": (book.get("卖") or [])[:3]}
    return out


def market_fingerprint(code: str, quote: dict, frames: dict, quotes: dict | None = None) -> str:
    """本股和锚定物的真实输入变化才生成版本；拉取时间不制造伪行情事件。"""
    q = _compact_quote(quote)
    minutes = {s: str(f["datetime"].iloc[-1]) for s, f in frames.items()
               if f is not None and not f.empty and "datetime" in f}
    anchors = {role: _compact_quote(q) for role, q in (quotes or {}).items()}
    raw = json.dumps({"code": code, "quote": q, "anchors": anchors, "minutes": minutes},
                     ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def _recent_bars(frames: dict, stock: str, limit: int) -> list[dict]:
    f = frames.get(stock)
    if f is None or f.empty:
        return []
    cols = [c for c in ("datetime", "close", "high", "low", "volume", "vwap", "dev", "chg",
                        "rsi", "speed3", "speed5", "vol_ratio3", "pullback", "stabilized") if c in f]
    out = []
    for row in f[cols].tail(limit).to_dict("records"):
        item = {}
        for k, v in row.items():
            if k == "datetime":
                item[k] = str(v)
            elif isinstance(v, (bool, str)):
                item[k] = v
            else:
                item[k] = _finite(v)
        out.append(item)
    return out


def _last_rows(frames: dict) -> dict:
    out = {}
    cols = ("close", "dev", "chg", "speed3", "speed5", "vol_ratio3", "pullback", "rsi")
    for s, f in frames.items():
        if f is None or f.empty:
            continue
        row = f.iloc[-1]
        out[s] = {c: _finite(row[c]) for c in cols if c in row}
    return out


def build_event(now: datetime, version: str, profile: dict, quote: dict,
                frames: dict, bars: int, quotes: dict | None = None) -> dict:
    """构造不可变事实包。行情已在引擎锁内快照，worker 不再读可变引擎状态。"""
    code = profile["stock_code"]
    p = {k: copy.deepcopy(v) for k, v in profile.items()
         if k in ("stock_code", "stock_name", "base_volume", "t_volume_limit", "anchors")}
    return {"market_version": version, "observed_at": now.strftime("%Y-%m-%d %H:%M:%S"),
            "profile": p, "quote": copy.deepcopy(quote),
            "anchor_quotes": {role: _compact_quote(q) for role, q in (quotes or {}).items()},
            "anchors": _last_rows(frames), "recent_bars": _recent_bars(frames, "stock", bars)}


def ask_live(messages: list[dict], cfg: dict, client_factory: Callable | None = None) -> tuple[str, str, dict]:
    """一次真实模型请求。失败原样返回并记token（若SDK提供），不静默降级成规则。"""
    if client_factory is None:
        ok, err = llm.available(cfg)
        if not ok:
            return "", err, {}
        client_factory = lambda: llm.client(cfg, timeout=float(cfg.get("live_ai_timeout_sec", 20)))
    try:
        resp = client_factory().chat.completions.create(
            model=cfg.get("live_ai_model") or cfg["model"], temperature=0.1,
            max_tokens=int(cfg.get("live_ai_max_tokens", 700)),
            response_format={"type": "json_object"}, messages=messages)
        usage = getattr(resp, "usage", None)
        tokens = {k: int(getattr(usage, k, 0) or 0) for k in
                  ("prompt_tokens", "completion_tokens", "total_tokens")}
        cached = getattr(usage, "prompt_cache_hit_tokens", None)
        if cached is not None:
            tokens["prompt_cache_hit_tokens"] = int(cached)
        return resp.choices[0].message.content or "", "", tokens
    except Exception as exc:
        return "", f"{type(exc).__name__}: {str(exc)[:160]}", {}


class LiveShadow:
    """每票独立排队、共享并发池：无固定周期、无每日次数预算，所有有效行情版本入队。

    不静默丢弃队列；若模型跟不上，queue_depth 会持续增长，返回时标记过期。
    这是“每个事件都判断”的诚实实现，不是伪装成实时的降频采样。
    """
    def __init__(self, cfg: dict, db, clock: Callable[[], datetime] = datetime.now,
                 client_factory: Callable | None = None, news_provider: Callable | None = None):
        self.cfg = cfg
        self.db = db
        self.clock = clock
        self.client_factory = client_factory
        self.news_provider = news_provider
        self.enabled = bool(cfg.get("live_shadow_enabled", True))
        self.workers = max(4, int(cfg.get("live_ai_workers") or len(cfg["profiles"]) * 3))
        self.pool = ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="live-ai")
        self.pending: list[tuple[str, str, Future]] = []
        self.sequence: dict[str, int] = {}
        self.memories: dict[str, dict] = {}
        self.thesis_log: dict[str, list[dict]] = {}
        self.seen: dict[str, str] = {}
        self.latest: dict[str, dict] = {}
        self.counts: dict[str, dict] = {}
        self.news: dict[str, list] = {}
        self.last_news: dict[str, datetime] = {}
        self._news_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="live-news")
        self._news_future: Future | None = None
        self.last_error = ""
        self.last_ms: int | None = None
        self._closed = False

    def reset_day(self, date: str) -> None:
        self.memories = {p["stock_code"]: {"date": date, "phase": "开盘前/尚无判断", "key_levels": [],
                                           "active_thesis": "", "last_judgement": ""} for p in self.cfg["profiles"]}
        self.seen, self.latest, self.news, self.last_news = {}, {}, {}, {}
        self.sequence = {}
        self.thesis_log = {p["stock_code"]: [] for p in self.cfg["profiles"]}
        self.counts = {p["stock_code"]: {} for p in self.cfg["profiles"]}
        # 重启只恢复已完成的历史判断作记忆，不恢复“当前候选”：盘面在停机期间已变化。
        from . import live_journal
        for code in self.memories:
            rows = live_journal.judgements_on(self.db, date, code, 60, source="live")
            self.counts[code] = live_journal.daily_counts(self.db, date, code)
            for row in reversed(rows):
                v = row.get("verdict_json") or {}
                self.thesis_log[code].append({
                    "sequence": len(self.thesis_log[code]) + 1, "market_version": row["market_version"],
                    "asked_at": row["asked_at"], "action": v.get("action"), "direction": v.get("direction"),
                    "regime": v.get("regime"), "invalidation": v.get("invalidation"),
                    "invalidation_triggered": v.get("invalidation_triggered"), "current": bool(row["current"]),
                    "memory_update": v.get("memory_update")})
                if row["current"] and not row["error"] and v.get("memory_update"):
                    self.memories[code].update(v["memory_update"])
            self.sequence[code] = len(self.thesis_log[code])
            self.counts[code]["restored"] = len(rows)
        self.last_error, self.last_ms = "", None

    def _refresh_news(self, now: datetime) -> None:
        """新闻异步获取；没有新结果时使用上一次事实，绝不阻塞行情版本入队。"""
        if self._news_future is not None:
            if self._news_future.done():
                try:
                    self.news = self._news_future.result() or {}
                except Exception as exc:
                    logger.debug("实时AI新闻获取失败: %s", type(exc).__name__)
                self._news_future = None
            else:
                return
        ttl = float(self.cfg.get("live_ai_news_ttl_sec", 900))
        codes = [p["stock_code"] for p in self.cfg["profiles"]]
        if all(c in self.last_news and (now - self.last_news[c]).total_seconds() < ttl for c in codes):
            return
        if self.news_provider is None:
            from . import feed
            self.news_provider = lambda: {c: feed.news(c, hours=24, limit=5) for c in codes}
        for c in codes:
            self.last_news[c] = now
        self._news_future = self._news_pool.submit(self.news_provider)

    def submit(self, code: str, version: str, event: dict) -> bool:
        if not self.enabled or self._closed:
            return False
        if self.seen.get(code) == version:
            return False
        self.seen[code] = version
        self._refresh_news(event["_now"])
        # reset_day 恢复的是当日已完成的假设；断档期间没有新事件可入队。
        self.sequence.setdefault(code, len(self.thesis_log.get(code, [])))
        event = copy.deepcopy(event)
        event.pop("_now", None)
        event["news"] = copy.deepcopy(self.news.get(code, []))
        # 固定本次可见记忆 + 尚在验证的假设；不依赖上一网络请求已经返回。
        memory = copy.deepcopy(event.pop("replay_memory", None) or self.memories.get(code, {}))
        event["sequence"] = self.sequence.get(code, 0) + 1
        self.sequence[code] = event["sequence"]
        event["hypothesis_log"] = copy.deepcopy(event.get("hypothesis_log") or self.thesis_log.get(code, [])[-30:])
        fut = self.pool.submit(self._judge, code, version, event, memory)
        self.pending.append((code, version, fut))
        return True

    def _judge(self, code: str, version: str, event: dict, memory: dict) -> dict:
        import time
        t0 = time.perf_counter()
        user = json.dumps({"memory": memory, "event": event}, ensure_ascii=False, default=str)
        messages = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}]
        raw, err, tokens = ask_live(messages, self.cfg, self.client_factory)
        verdict = parse_verdict(raw, version) if raw else LiveVerdict(market_version=version, note=err)
        return {"code": code, "market_version": version, "asked_at": event["observed_at"],
                "event": event, "memory": memory, "messages": messages, "raw": raw, "error": err,
                "tokens": tokens, "verdict": verdict.to_dict(),
                "elapsed_ms": int((time.perf_counter() - t0) * 1000)}

    def _count(self, code: str, key: str) -> None:
        c = self.counts.setdefault(code, {})
        c[key] = c.get(key, 0) + 1

    def collect(self, now: datetime, versions: dict[str, str], quotes: dict[str, dict],
                freshness: Callable[[dict, datetime], bool]) -> list[dict]:
        """回收所有完成结果。

        行情每约3秒前进一次，而模型需要约7-10秒；不能因此把所有结果都判成过期。
        每只票只让“最新完成”的判断成为当前判断，更早完成的保留为研究记录；
        时效预算和价格漂移仍然独立把关，避免拿旧价格冒充当前盘面。
        """
        keep, completed = [], []
        for code, version, fut in self.pending:
            if not fut.done():
                keep.append((code, version, fut))
                continue
            try:
                result = fut.result()
            except Exception as exc:
                result = {"code": code, "market_version": version, "error": f"{type(exc).__name__}: {exc}",
                          "verdict": LiveVerdict(market_version=version, note="AI任务异常").to_dict(),
                          "event": {}, "raw": "", "tokens": {}, "elapsed_ms": 0}
            completed.append((code, version, result))

        # 同一票可能一次回收多条；按入队 sequence 判定哪条是“最新完成”。
        newest: dict[str, tuple[tuple, int]] = {}
        for idx, (code, _version, result) in enumerate(completed):
            event = result.get("event") or {}
            try:
                seq = int(event.get("sequence") or 0)
            except (TypeError, ValueError):
                seq = 0
            key = (seq, str(result.get("asked_at") or ""))
            if code not in newest or key > newest[code][0]:
                newest[code] = (key, idx)

        done = []
        for idx, (code, version, result) in enumerate(completed):
            q = quotes.get(code, {})
            is_latest = newest.get(code, ((), -1))[1] == idx
            price = _finite(q.get("最新价"))
            asked_price = _finite((result.get("event") or {}).get("quote", {}).get("最新价"))
            age = max(0.0, (now - datetime.strptime(result.get("asked_at", now.strftime("%Y-%m-%d %H:%M:%S")),
                                                   "%Y-%m-%d %H:%M:%S")).total_seconds())
            reasons = []
            if result.get("error"):
                reasons.append("AI调用失败")
            if not is_latest:
                reasons.append("已有更新的AI判断")
            if not freshness(q, now):
                reasons.append("当前行情快照过期")
            if age > float(self.cfg.get("live_ai_max_latency_sec", 20)):
                reasons.append("AI返回超过实时性预算")
            if asked_price and price and abs(price / asked_price - 1) > float(self.cfg.get("max_price_drift", 0.003)):
                reasons.append("价格漂移超过上限")
            v = result["verdict"]
            current = not reasons
            # 过期不删：研究价值保留，但 eligible=false，页面和后续推送都不能当成当前候选。
            eligible = current and not v.get("note") and v.get("action") in ("WATCH", "CANDIDATE")
            record = {**result, "returned_at": now.strftime("%Y-%m-%d %H:%M:%S"),
                      "current": current, "eligible": eligible, "superseded": not is_latest,
                      "invalid_reasons": reasons, "current_price": price, "asked_price": asked_price,
                      "verdict": v}
            from . import live_journal
            record["id"] = live_journal.add_judgement(self.db, record)["id"]
            self.latest[code] = record
            self._count(code, "returned")
            if current:
                self._count(code, "current")
            else:
                self._count(code, "stale")
            if v.get("action") == "CANDIDATE":
                self._count(code, "candidate_current" if eligible else "candidate_stale")
            elif v.get("action") == "WATCH":
                self._count(code, "watch_current" if eligible else "watch_stale")
            if result.get("error"):
                self.last_error = result["error"]
                self._count(code, "errors")
            else:
                self.last_error = ""
            self.last_ms = result.get("elapsed_ms")
            # 记忆只接纳顺序到达的有效结果；乱序旧结论不能覆盖新盘面。
            if current and not result.get("error") and not v.get("note"):
                update = v.get("memory_update") or {}
                self.memories[code] = {**self.memories.get(code, {}), **update,
                                       "last_version": version, "updated_at": record["returned_at"]}
            done.append(record)
            record["verdict_json"] = record["verdict"]
            record["regime"] = v.get("regime")
            # 有序本地假设日志让后续并发请求知道此前如何判断，不阻塞行情，也不伪造记忆。
            self.thesis_log.setdefault(code, []).append({
                "sequence": (result.get("event") or {}).get("sequence"), "market_version": version,
                "asked_at": result.get("asked_at"), "action": v.get("action"), "direction": v.get("direction"),
                "regime": v.get("regime"), "invalidation": v.get("invalidation"),
                "invalidation_triggered": v.get("invalidation_triggered"), "current": current,
                "memory_update": v.get("memory_update")})
            self.thesis_log[code] = self.thesis_log[code][-60:]
        self.pending = keep
        return done

    def pending_counts(self) -> dict[str, int]:
        out = {p["stock_code"]: 0 for p in self.cfg["profiles"]}
        for code, _, fut in self.pending:
            if not fut.done():
                out[code] = out.get(code, 0) + 1
        return out

    def payload(self) -> dict:
        queues = self.pending_counts()
        total = {k: sum(c.get(k, 0) for c in self.counts.values()) for k in
                 ("returned", "current", "stale", "candidate_current", "candidate_stale",
                  "watch_current", "watch_stale", "errors")}
        return {"enabled": self.enabled, "mode": "SHADOW_ONLY",
                "push_enabled": False, "orders_enabled": False,
                "poll_sec": self.cfg.get("poll_sec", 3), "daily_call_cap": None,
                "queue_depth": sum(queues.values()), "queues": queues, "workers": self.workers,
                "counts": total, "last_error": self.last_error, "last_ms": self.last_ms,
                "max_latency_sec": self.cfg.get("live_ai_max_latency_sec", 20)}

    def latest_for(self, code: str, limit: int = 12) -> dict:
        from . import live_journal
        date = self.memories.get(code, {}).get("date", "")
        latest = self.latest.get(code)
        if latest:
            latest = {k: copy.deepcopy(v) for k, v in latest.items()
                      if k not in ("event", "messages", "raw", "memory")}
        return {"latest": latest, "memory": self.memories.get(code, {}),
                "counts": self.counts.get(code, {}), "queue_depth": self.pending_counts().get(code, 0),
                "recent": live_journal.judgements_on(self.db, date, code, limit)}

    def close(self) -> None:
        self._closed = True
        self.pool.shutdown(wait=False, cancel_futures=False)
        self._news_pool.shutdown(wait=False, cancel_futures=False)
