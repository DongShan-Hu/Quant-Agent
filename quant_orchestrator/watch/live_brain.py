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
from collections import deque
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from typing import Callable

import pandas as pd

from ..log import get_logger
from . import llm

logger = get_logger(__name__)

SYSTEM_PROMPT = """你是一名A股分时盘面日内做T分析员，服务已有底仓、不能盯盘的用户；你不是阈值审核员，没有任何固定指标阈值能授权或否决你的观察。
请直接结合本股量价、盘口、龙头、行业ETF、大盘、memory与hypothesis_log，判断未来5~30分钟是否出现正T(BUY_T)或倒T(SELL_T)机会。

纪律：
- BUY_T=先买后卖；SELL_T=先卖底仓再接回（收盘前恢复底仓）。
- 指标只是事实，不是公式；过热不等于必跌、超卖不等于必涨，务必找反证。
- 对标自适应：先看 anchors.corr 中的近60分钟联动系数（leader/etf）。若 corr < 0.30（或 mode="独立行情"），说明当前对标失真，严禁拿该龙头/ETF的涨跌去否决或强推本股，必须以本股自身量价、VWAP偏离与五档盘口为准。
- WATCH=值得观察但确认不足；CANDIDATE=形态与确认完整（仍仅为研究判断）。
- 不迎合上一判、不编造未见数据、不拿日线代日内；对照memory/hypothesis_log检验失效并标 invalidation_triggered=true。
- sequence 单调递增；recent_bars 按 bars_schema 压缩为竖线行（百分比/涨速均为数值，如 dev=-0.37 代表 -0.37%）。
- expected_space_pct、stop_pct 写百分数数值（1.1 表示 1.1%），不要写 0.011。
- 只输出1个紧凑JSON对象，禁用Markdown和多余解释：

{"market_version":"原样复制","regime":"<=20字阶段","action":"PASS|WATCH|CANDIDATE","direction":"BUY_T|SELL_T|NONE","evidence":["<=3条短事实"],"counter_evidence":["<=2条反证"],"confirmation":"1句确认条件","invalidation":"1句失效条件","invalidation_triggered":false,"confidence":0.0,"horizon_minutes":15,"expected_space_pct":0.0,"stop_pct":0.0,"memory_update":{"phase":"阶段","key_levels":[],"active_thesis":"1句假设","last_judgement":"1句结论"}}"""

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


def _book_signal(book: dict) -> tuple:
    """提取一档价差与买一~三/卖一~三总体强弱档位，过滤五档零散挂单手数微颤。"""
    buys = (book.get("买") or [])[:3]
    sells = (book.get("卖") or [])[:3]
    b1_px = _finite(buys[0][0]) if buys else None
    a1_px = _finite(sells[0][0]) if sells else None
    b_vol = sum(_finite(x[1]) or 0.0 for x in buys if len(x) >= 2)
    s_vol = sum(_finite(x[1]) or 0.0 for x in sells if len(x) >= 2)
    support = (b_vol >= s_vol) if (b_vol + s_vol > 0) else None
    return (b1_px, a1_px, support)


def _compact_quote(q: dict) -> dict:
    keys = ("最新价", "昨收", "今开", "涨跌幅", "最高", "最低", "成交量_手", "成交额_万",
            "外盘_手", "内盘_手", "量比", "时间", "涨停价", "跌停价")
    out = {k: q.get(k) for k in keys if q.get(k) is not None}
    book = q.get("五档") or {}
    out["五档"] = {"买": (book.get("买") or [])[:3], "卖": (book.get("卖") or [])[:3]}
    return out


def _fingerprint_quote(q: dict) -> dict:
    """用于去重版本的行情核心字段：剥离秒级时间戳抖动和二三档手数微颤噪音。"""
    keys = ("最新价", "昨收", "今开", "涨跌幅", "最高", "最低", "成交量_手", "成交额_万",
            "外盘_手", "内盘_手", "量比", "涨停价", "跌停价")
    out = {k: q.get(k) for k in keys if q.get(k) is not None}
    t_raw = str(q.get("时间") or "")
    if t_raw:
        out["分时窗"] = t_raw[:12]  # 精确到分钟 YYYYMMDDHHMM，不因3秒轮询时钟推进空跑
    book = q.get("五档") or {}
    if book:
        out["盘口信号"] = _book_signal(book)
    return out


def market_fingerprint(code: str, quote: dict, frames: dict, quotes: dict | None = None) -> str:
    """本股和锚定物的真实核心变化才生成版本；拉取时钟和五档零星挂单噪音不制造伪事件。"""
    q = _fingerprint_quote(quote)
    minutes = {s: str(f["datetime"].iloc[-1]) for s, f in frames.items()
               if f is not None and not f.empty and "datetime" in f}
    anchors = {role: _fingerprint_quote(aq) for role, aq in (quotes or {}).items()}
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


def _pair_corr(sf: pd.DataFrame | None, af: pd.DataFrame | None, tail_n: int = 60) -> float | None:
    if sf is None or af is None or len(sf) < 12 or len(af) < 12 or "datetime" not in sf or "datetime" not in af:
        return None
    s = sf[[c for c in ("datetime", "speed3", "chg") if c in sf]].tail(tail_n)
    a = af[[c for c in ("datetime", "speed3", "chg") if c in af]].tail(tail_n)
    m = s.merge(a, on="datetime", suffixes=("_s", "_a"))
    if len(m) < 12:
        return None
    vals, weights = [], []
    for col, w in (("speed3", 0.6), ("chg", 0.4)):
        cs, ca = f"{col}_s", f"{col}_a"
        if cs in m and ca in m and m[cs].notna().sum() >= 12 and m[ca].notna().sum() >= 12:
            c = _finite(pd.to_numeric(m[cs], errors="coerce").corr(pd.to_numeric(m[ca], errors="coerce")))
            if c is not None:
                vals.append(c * w)
                weights.append(w)
    if not weights:
        return None
    return round(max(-1.0, min(1.0, sum(vals) / sum(weights))), 2)


def _last_rows(frames: dict) -> dict:
    out = {}
    cols = ("close", "dev", "chg", "speed3", "speed5", "vol_ratio3", "pullback", "rsi")
    for s, f in frames.items():
        if f is None or f.empty:
            continue
        row = f.iloc[-1]
        out[s] = {c: _finite(row[c]) for c in cols if c in row}
    sf = frames.get("stock")
    l_corr = _pair_corr(sf, frames.get("leader"))
    e_corr = _pair_corr(sf, frames.get("etf"))
    valid_corrs = [x for x in (l_corr, e_corr) if x is not None]
    if valid_corrs:
        out["corr"] = {
            "leader": l_corr,
            "etf": e_corr,
            "mode": "独立行情" if max(valid_corrs) < 0.30 else "板块联动",
        }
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


def _fmt_num(v, digits: int = 2, scale: float = 1.0) -> str:
    x = _finite(v)
    if x is None:
        return ""
    val = round(x * scale, digits)
    if digits == 0:
        return str(int(round(val)))
    s = f"{val:.{digits}f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def _round_dict(d: dict, digits: int = 4) -> dict:
    out = {}
    for k, v in (d or {}).items():
        x = _finite(v)
        out[k] = round(x, digits) if x is not None else v
    return out


def _trim_bar_row(b: dict) -> str:
    """将单根分钟线无损压缩为紧凑竖线行，百分比字段统一按百分数（保留2位小数=0.01%精度）。"""
    t_raw = str(b.get("datetime") or "")
    t = t_raw[11:16] if len(t_raw) >= 16 else t_raw[-5:]
    parts = [
        t,
        _fmt_num(b.get("close"), 3),
        _fmt_num(b.get("high"), 3),
        _fmt_num(b.get("low"), 3),
        _fmt_num(b.get("volume"), 0),
        _fmt_num(b.get("vwap"), 3),
        _fmt_num(b.get("dev"), 2, 100.0),
        _fmt_num(b.get("chg"), 2, 100.0),
        _fmt_num(b.get("rsi"), 1),
        _fmt_num(b.get("speed3"), 2, 100.0),
        _fmt_num(b.get("speed5"), 2, 100.0),
        _fmt_num(b.get("vol_ratio3"), 2),
        _fmt_num(b.get("pullback"), 2, 100.0),
    ]
    return "|".join(parts)


BARS_SCHEMA = "t|c|h|l|v|vwap|dev%|chg%|rsi|s3%|s5%|vr3|pb%"


def _trim_event(event: dict, memory: dict, bars: int) -> dict:
    """极致压缩输入 Token 而不丢失任何关键决策信息（D-010）。

    - quote / 前三档五档 / 买盘占比 / 四路 anchors 与锚定现价涨幅全部无损保留；
    - recent_bars 用 bars_schema + 紧凑竖线行替代重复长键 JSON，单根由 ~340 字符压至 ~55 字符；
    - hypothesis_log 保留最近 4 条去冗余字段与精简时分；
    - memory 保留全部连续状态字段。
    """
    q = event.get("quote") or {}
    book = q.get("五档") or {}
    buys = (book.get("买") or [])[:3]
    sells = (book.get("卖") or [])[:3]
    b_vol = sum(_finite(x[1]) or 0.0 for x in buys if len(x) >= 2)
    s_vol = sum(_finite(x[1]) or 0.0 for x in sells if len(x) >= 2)
    bid_ratio = round(b_vol / (b_vol + s_vol), 3) if (b_vol + s_vol) > 0 else None
    p = event.get("profile") or {}
    news = event.get("news") or []
    hypothesis = event.get("hypothesis_log") or []
    mem = {k: memory.get(k) for k in ("phase", "key_levels", "active_thesis", "last_judgement")
           if memory.get(k)}

    compact_news = []
    for item in news[-3:]:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            compact_news.append([str(item[0])[5:16] if len(str(item[0])) >= 16 else str(item[0])[:16], str(item[1])[:60]])
        else:
            compact_news.append(str(item)[:60])

    compact_hyp = []
    for h in hypothesis[-4:]:
        ts_raw = str(h.get("asked_at") or "")
        row = {
            "seq": h.get("sequence"),
            "t": ts_raw[11:19] if len(ts_raw) >= 19 else ts_raw,
            "act": h.get("action"),
            "dir": h.get("direction"),
            "reg": str(h.get("regime") or "")[:30],
            "inv": str(h.get("invalidation") or "")[:60],
            "ok": bool(h.get("current")),
        }
        if h.get("invalidation_triggered"):
            row["inv_hit"] = True
        compact_hyp.append(row)

    anchors = {role: _round_dict(vals, 4) for role, vals in (event.get("anchors") or {}).items()}
    anchor_quotes = {
        role: {k: aq.get(k) for k in ("最新价", "涨跌幅") if aq.get(k) is not None}
        for role, aq in (event.get("anchor_quotes") or {}).items()
        if isinstance(aq, dict)
    }

    q_compact = {k: q.get(k) for k in ("最新价", "昨收", "今开", "涨跌幅", "最高", "最低",
                                        "成交量_手", "成交额_万", "外盘_手", "内盘_手", "量比", "时间")
                 if q.get(k) is not None}
    book_out: dict = {"买": buys, "卖": sells}
    if bid_ratio is not None:
        book_out["bid_ratio"] = bid_ratio

    out = {
        "market_version": event.get("market_version"),
        "observed_at": event.get("observed_at"),
        "sequence": event.get("sequence"),
        "profile": {"stock_code": p.get("stock_code"), "stock_name": p.get("stock_name"),
                    "anchors": p.get("anchors")},
        "quote": q_compact,
        "book": book_out,
        "anchors": anchors,
        "bars_schema": BARS_SCHEMA,
        "recent_bars": [_trim_bar_row(b) for b in (event.get("recent_bars") or [])[-bars:]],
        "news": compact_news,
        "hypothesis_log": compact_hyp,
    }
    if anchor_quotes:
        out["anchor_quotes"] = anchor_quotes
    return {"memory": mem, "event": out}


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
            max_tokens=int(cfg.get("live_ai_max_tokens", 3200)),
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
    """单票严格单飞 + 最新快照覆盖排队（D-012）：共享并发池，消除同票多路并发与跨轮乱序。

    当某票已有 1 个请求在途时，新到的真实行情变更不另开第 2/3 个并发，而是覆盖该票
    的 ``waiting[code]`` 最新快照；当前请求完成后在 ``collect()`` 立即更新 memory/thesis_log
    并用最新记忆无缝发起 waiting 快照，保证记忆因果连续且每条真实变化都能接力评估。
    """
    _BACKOFF_STEPS = (30, 60, 300)
    _TIMEOUT_BACKOFF_STEPS = (15, 30, 60)

    def __init__(self, cfg: dict, db, clock: Callable[[], datetime] = datetime.now,
                 client_factory: Callable | None = None, news_provider: Callable | None = None,
                 on_failover: Callable[[dict], None] | None = None,
                 on_degraded: Callable[[dict], None] | None = None):
        self.cfg = cfg
        self.db = db
        self.clock = clock
        self.client_factory = client_factory
        self.news_provider = news_provider
        self.on_failover = on_failover
        self.on_degraded = on_degraded
        self.enabled = bool(cfg.get("live_shadow_enabled", True))
        self.workers = max(1, int(cfg.get("live_ai_workers") or max(2, len(cfg["profiles"]))))
        self.pool = ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix="live-ai")
        self._lock = threading.RLock()
        self.pending: list[tuple[str, str, Future]] = []
        self.waiting: dict[str, tuple[str, dict]] = {}
        self.sequence: dict[str, int] = {}
        self.max_sequence_collected: dict[str, int] = {}
        self.memories: dict[str, dict] = {}
        self.thesis_log: dict[str, list[dict]] = {}
        self.seen: dict[str, str] = {}
        self.latest: dict[str, dict] = {}
        self.counts: dict[str, dict] = {}
        self.news: dict[str, list] = {}
        self.last_news: dict[str, datetime] = {}
        self.last_dispatch_at: dict[str, datetime] = {}
        self.last_dispatch_price: dict[str, float] = {}
        self.last_urgent_dispatch_at: dict[str, datetime] = {}
        self._news_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="live-news")
        self._news_future: Future | None = None
        self.last_error = ""
        self.last_ms: int | None = None
        self._consecutive_failures = 0
        self._timeout_waves = 0
        self._last_timeout_wave_at: datetime | None = None
        self._cooldown_level = 0
        self._cooldown_until: datetime | None = None
        self._cooldown_reason = ""
        self._recent_outcomes: deque[tuple[str, bool]] = deque(maxlen=20)
        self._degraded_alerted: set[tuple[str, str]] = set()
        self._pending_degraded: list[dict] = []
        self._closed = False

    @staticmethod
    def _empty_memory(date: str) -> dict:
        return {"date": date, "phase": "开盘前/尚无判断", "key_levels": [],
                "active_thesis": "", "last_judgement": ""}

    def reset_day(self, date: str) -> None:
        with self._lock:
            self.memories = {p["stock_code"]: self._empty_memory(date) for p in self.cfg["profiles"]}
            self.seen, self.latest, self.news, self.last_news = {}, {}, {}, {}
            self.last_dispatch_at, self.last_dispatch_price, self.last_urgent_dispatch_at = {}, {}, {}
            self.waiting.clear()
            self.sequence = {}
            self.max_sequence_collected = {}
            self.thesis_log = {p["stock_code"]: [] for p in self.cfg["profiles"]}
            self.counts = {p["stock_code"]: {} for p in self.cfg["profiles"]}
            # 重启只恢复已完成的历史判断作记忆，不恢复“当前候选”：盘面在停机期间已变化。
            from . import live_journal
            for code in self.memories:
                rows = live_journal.judgements_on(self.db, date, code, 60, source="live")
                max_seq = live_journal.max_sequence_on(self.db, date, code)
                self.counts[code] = live_journal.daily_counts(self.db, date, code)
                for idx, row in enumerate(reversed(rows), start=1):
                    v = row.get("verdict_json") or {}
                    seq_guess = max(idx, max_seq - len(rows) + idx)
                    self.thesis_log[code].append({
                        "sequence": seq_guess, "market_version": row["market_version"],
                        "asked_at": row["asked_at"], "action": v.get("action"), "direction": v.get("direction"),
                        "regime": v.get("regime"), "invalidation": v.get("invalidation"),
                        "invalidation_triggered": v.get("invalidation_triggered"), "current": bool(row["current"]),
                        "memory_update": v.get("memory_update")})
                    if row["current"] and not row["error"] and v.get("memory_update"):
                        self.memories[code].update(v["memory_update"])
                recovered = max(len(self.thesis_log[code]), max_seq)
                self.sequence[code] = recovered
                self.max_sequence_collected[code] = recovered
                self.counts[code]["restored"] = len(rows)
            self.last_error, self.last_ms = "", None
            self._consecutive_failures = 0
            self._timeout_waves = 0
            self._last_timeout_wave_at = None
            self._cooldown_level = 0
            self._cooldown_until = None
            self._cooldown_reason = ""
            self._recent_outcomes.clear()
            self._degraded_alerted.clear()
            self._pending_degraded.clear()

    def reset_breaker(self) -> None:
        """手动解除异常退避熔断，立即恢复后续实时评估。"""
        with self._lock:
            self._consecutive_failures = 0
            self._timeout_waves = 0
            self._last_timeout_wave_at = None
            self._cooldown_level = 0
            self._cooldown_until = None
            self._cooldown_reason = ""
            self._recent_outcomes.clear()
            self._pending_degraded.clear()
            self.last_error = ""
            self.seen.clear()
            self.last_dispatch_at.clear()

    def _is_tripped_locked(self, now: datetime) -> bool:
        if self._cooldown_until is None:
            return False
        if now < self._cooldown_until:
            return True
        self._cooldown_until = None
        return False

    def _refresh_news(self, now: datetime) -> None:
        """新闻异步获取；动态跟随当前 profiles 股票列表，绝不捕获过期股票闭包（D-009）。"""
        if self._news_future is not None:
            if self._news_future.done():
                try:
                    res = self._news_future.result() or {}
                    if isinstance(res, dict):
                        self.news.update(res)
                except Exception as exc:
                    logger.debug("实时AI新闻获取失败: %s", type(exc).__name__)
                self._news_future = None
            else:
                return
        ttl = float(self.cfg.get("live_ai_news_ttl_sec", 900))
        codes = [p["stock_code"] for p in self.cfg["profiles"]]
        if not codes:
            return
        if all(c in self.last_news and (now - self.last_news[c]).total_seconds() < ttl for c in codes):
            return
        if self.news_provider is not None:
            provider = self.news_provider
        else:
            from . import feed
            target_codes = list(codes)
            provider = lambda cs=target_codes: {c: feed.news(c, hours=24, limit=5) for c in cs}
        for c in codes:
            self.last_news[c] = now
        self._news_future = self._news_pool.submit(provider)

    def _has_inflight_locked(self, code: str) -> bool:
        return any(c == code for c, _, _ in self.pending)

    def _allow_by_throttle_locked(self, code: str, event: dict, now: datetime) -> bool:
        """D-037 显式可配智能节流 + 异动直通车：平时按 min_interval_sec 错峰省额度，关键异动秒发。"""
        min_interval = float(self.cfg.get("live_ai_min_interval_sec") or 0.0)
        if min_interval <= 0:
            return True
        last_at = self.last_dispatch_at.get(code)
        if last_at is None or (now - last_at).total_seconds() >= min_interval:
            return True
        if bool(event.get("_urgent")):
            urgent_cd = float(self.cfg.get("live_ai_urgent_cooldown_sec", 30.0) or 0.0)
            last_u = self.last_urgent_dispatch_at.get(code)
            if urgent_cd <= 0 or last_u is None or (now - last_u).total_seconds() >= urgent_cd:
                return True
        fast_move = float(self.cfg.get("live_ai_fast_move_pct") or 0.0035)
        cur_px = _finite((event.get("quote") or {}).get("最新价"))
        prev_px = self.last_dispatch_price.get(code)
        if cur_px and prev_px and prev_px > 0 and fast_move > 0 and abs(cur_px / prev_px - 1.0) >= fast_move:
            return True
        latest = self.latest.get(code)
        if isinstance(latest, dict) and latest.get("current"):
            if (latest.get("verdict") or {}).get("action") == "CANDIDATE":
                return True
        return False

    def _dispatch_locked(self, code: str, version: str, event: dict, dispatch_now: datetime | None = None) -> None:
        now_t = dispatch_now or event.get("_now") or self.clock()
        event.pop("_now", None)
        was_urgent = bool(event.pop("_urgent", None))
        if was_urgent:
            self.last_urgent_dispatch_at[code] = now_t
        event["news"] = copy.deepcopy(self.news.get(code, []))
        date_fallback = str(event.get("observed_at") or "")[:10]
        if code not in self.memories:
            self.memories[code] = self._empty_memory(date_fallback)
        self.thesis_log.setdefault(code, [])
        self.sequence.setdefault(code, len(self.thesis_log[code]))
        memory = copy.deepcopy(event.pop("replay_memory", None) or self.memories.get(code, {}))
        event["sequence"] = self.sequence.get(code, 0) + 1
        self.sequence[code] = event["sequence"]
        event["hypothesis_log"] = copy.deepcopy(event.get("hypothesis_log") or self.thesis_log.get(code, [])[-30:])
        self.last_dispatch_at[code] = now_t
        cur_px = _finite((event.get("quote") or {}).get("最新价"))
        if cur_px and cur_px > 0:
            self.last_dispatch_price[code] = cur_px
        fut = self.pool.submit(self._judge, code, version, event, memory)
        self.pending.append((code, version, fut))

    def submit(self, code: str, version: str, event: dict) -> bool:
        now = event.get("_now") or self.clock()
        with self._lock:
            if not self.enabled or self._closed:
                return False
            if self._is_tripped_locked(now):
                return False
            if self.seen.get(code) == version:
                if bool(event.get("_urgent")) and code in self.waiting:
                    w_ver, w_snap = self.waiting[code]
                    if not w_snap.get("_urgent"):
                        w_snap["_urgent"] = True
                        self.waiting[code] = (w_ver, w_snap)
                        return True
                return False
            if not self._has_inflight_locked(code) and not self._allow_by_throttle_locked(code, event, now):
                self._count(code, "throttled")
                return False
            self.seen[code] = version
            self._refresh_news(now)
            snap = copy.deepcopy(event)
            if self._has_inflight_locked(code):
                snap.pop("_now", None)
                prev_wait = self.waiting.get(code)
                if prev_wait and bool(prev_wait[1].get("_urgent")):
                    snap["_urgent"] = True
                self.waiting[code] = (version, snap)
                return True
            self._dispatch_locked(code, version, snap, dispatch_now=now)
            return True

    def _judge(self, code: str, version: str, event: dict, memory: dict) -> dict:
        import time
        t0 = time.perf_counter()
        req_cfg = dict(self.cfg)
        req_model = str(req_cfg.get("live_ai_model") or req_cfg.get("model") or "")
        req_base = str(req_cfg.get("ai_base_url") or "").strip().rstrip("/")
        mode = str(req_cfg.get("live_ai_prompt_mode") or "full").lower()
        if mode == "trim":
            bars = max(4, int(req_cfg.get("live_ai_trim_bars", 10)))
            user = json.dumps(_trim_event(event, memory, bars), ensure_ascii=False, default=str)
        else:
            user = json.dumps({"memory": memory, "event": event}, ensure_ascii=False, default=str)
        messages = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}]
        raw, err, tokens = ask_live(messages, req_cfg, self.client_factory)
        verdict = parse_verdict(raw, version) if raw else LiveVerdict(market_version=version, note=err)
        return {"code": code, "market_version": version, "asked_at": event["observed_at"],
                "event": event, "memory": memory, "messages": messages, "raw": raw, "error": err,
                "tokens": tokens, "verdict": verdict.to_dict(),
                "model": req_model, "base_url": req_base,
                "elapsed_ms": int((time.perf_counter() - t0) * 1000)}

    def _count(self, code: str, key: str) -> None:
        c = self.counts.setdefault(code, {})
        c[key] = c.get(key, 0) + 1

    @staticmethod
    def _is_immediate_quota_or_rate(err: str) -> bool:
        low = str(err or "").lower()
        return any(k in low for k in ("429", "402", "ratelimit", "rate limit", "rate_limit",
                                      "insufficient", "quota", "balance", "余额不足"))

    @staticmethod
    def _is_immediate_model_unavailable(err: str) -> bool:
        """D-045：识别模型下架/未勾选/权限失效（如 Magpie 403 model unticked、404 model_not_found、401 鉴权失败）。"""
        low = str(err or "").lower()
        return any(k in low for k in (
            "403", "unticked", "model_not_found", "model not found", "does not exist",
            "404", "permissiondenied", "authenticationerror", "invalid_api_key", "not enabled",
            "error code: 401", "http 401",
        ))

    @classmethod
    def _is_immediate_failover_error(cls, err: str) -> bool:
        return cls._is_immediate_quota_or_rate(err) or cls._is_immediate_model_unavailable(err)

    @staticmethod
    def _is_timeout_error(err: str) -> bool:
        low = str(err or "").lower()
        return any(k in low for k in ("timeout", "timed out", "readtimeout", "超时"))

    @staticmethod
    def _is_transient_network_or_5xx(err: str) -> bool:
        """D-051：识别上游 502/503/504 或连接重置等网络瞬断，与超时一样按时间波次合并计数防误切备。"""
        low = str(err or "").lower()
        return any(k in low for k in (
            "502", "503", "504", "bad gateway", "service unavailable", "gateway timeout",
            "econnreset", "connection reset", "connectionreseterror", "apiconnectionerror",
            "remoteprotocolerror", "empty reply", "eof occurred", "socket connection was closed",
            "broken pipe", "temporarily unavailable",
        ))

    @staticmethod
    def _parse_ts_opt(val: str | None) -> datetime | None:
        if not val:
            return None
        try:
            return datetime.strptime(str(val).strip()[:19], "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None

    def _has_alt_fallback_locked(self) -> bool:
        if not self.cfg.get("ai_fallback_enabled"):
            return False
        cur_base, _, cur_env = llm.resolve(self.cfg)
        cur_live = str(self.cfg.get("live_ai_model") or self.cfg.get("model") or "").strip()
        fb_base = str(self.cfg.get("ai_fallback_base_url") or "").strip().rstrip("/") or cur_base
        fb_env = str(self.cfg.get("ai_fallback_api_key_env") or "").strip() or cur_env
        fb_model = str(self.cfg.get("ai_fallback_model") or "").strip() or cur_live
        return (fb_base, fb_env, fb_model) != (cur_base, cur_env, cur_live)

    def _maybe_queue_degraded_locked(self, now: datetime, cur_model: str, reason: str, force_no_fb: bool = False) -> None:
        """D-045：当影子已落入备胎或无可用备胎且持续高错率/反复熔断时，同日同模型仅触发一次降级告警。"""
        if not cur_model:
            return
        if not force_no_fb and self._has_alt_fallback_locked():
            return
        day_key = (now.strftime("%Y-%m-%d"), cur_model)
        if day_key in self._degraded_alerted:
            return
        same = [ok for m, ok in self._recent_outcomes if m == cur_model]
        win_n = len(same)
        err_n = sum(1 for ok in same if not ok)
        err_rate = (err_n / win_n) if win_n else 0.0
        high_err = (win_n >= 20 and err_rate >= 0.40)
        if not high_err and self._cooldown_level < 3:
            return
        self._degraded_alerted.add(day_key)
        self._pending_degraded.append({
            "ts": now.strftime("%Y-%m-%d %H:%M:%S"),
            "date": day_key[0],
            "model": cur_model,
            "reason": str(reason or "持续异常")[:140],
            "error_rate": round(err_rate, 4),
            "error_count": err_n,
            "window_n": win_n,
            "cooldown_level": self._cooldown_level,
        })

    def _update_breaker_locked(self, now: datetime, result: dict, verdict: dict) -> dict | None:
        res_model = str(result.get("model") or "")
        res_base = result.get("base_url")
        cur_base = str(self.cfg.get("ai_base_url") or "").strip().rstrip("/")
        cur_model = str(self.cfg.get("live_ai_model") or self.cfg.get("model") or "")
        if res_model and res_base is not None:
            if (str(res_base).strip().rstrip("/"), res_model) != (cur_base, cur_model):
                return None

        err = str(result.get("error") or "")
        v_note = str(verdict.get("note") or "")
        bad_json = ("AI回复不是JSON" in v_note)
        ok_req = (not err) and (not bad_json)
        self._recent_outcomes.append((cur_model, ok_req))

        is_unavail = self._is_immediate_model_unavailable(err)
        immediate = self._is_immediate_quota_or_rate(err) or is_unavail
        is_timeout = (not immediate) and bool(err) and self._is_timeout_error(err)
        is_transient = (not immediate) and (not is_timeout) and bool(err) and self._is_transient_network_or_5xx(err)
        if immediate:
            self._consecutive_failures += 1
            kind = "模型不可用/未启用(403/404)" if is_unavail else "限流/余额异常(429/402)"
            detail = err or v_note
            reason = f"{kind}：{detail[:80]}" if detail else kind
            info = llm.apply_failover_plan(self.cfg, reason, channel="live", now=now)
            if info:
                self._consecutive_failures = 0
                self._timeout_waves = 0
                self._last_timeout_wave_at = None
                self._cooldown_level = 0
                self._cooldown_until = None
                self._cooldown_reason = ""
                self._recent_outcomes.clear()
                self.last_error = ""
                self.seen.clear()
                self.waiting.clear()
                self.last_dispatch_at.clear()
                return info
            secs = self._BACKOFF_STEPS[min(self._cooldown_level, len(self._BACKOFF_STEPS) - 1)]
            self._cooldown_level += 1
            self._cooldown_until = now + timedelta(seconds=secs)
            self._cooldown_reason = f"{kind}，退避暂停 {secs}s" + (f"：{detail[:80]}" if detail else "")
            self.waiting.clear()
            self._maybe_queue_degraded_locked(now, cur_model, reason, force_no_fb=True)
        elif is_timeout or is_transient:
            # D-037/D-045/D-051：同一波并发超时/5xx网络瞬断（wave_sec 内）及早于上波已发出的重叠在途请求
            # 合并只计 1 波，防 502 ECONNRESET 或短时抖动瞬间把双通道切往备胎
            wave_sec = float(self.cfg.get("live_ai_timeout_wave_sec", 60))
            max_waves = max(1, int(self.cfg.get("live_ai_failover_timeout_waves", 3)))
            wave_label = "超时" if is_timeout else "网络/5xx瞬断"
            asked_dt = self._parse_ts_opt(result.get("asked_at"))
            if self._last_timeout_wave_at is not None:
                in_same_inflight = (asked_dt is not None and asked_dt <= self._last_timeout_wave_at)
                in_wave_window = (now - self._last_timeout_wave_at).total_seconds() < wave_sec
                if in_same_inflight or in_wave_window:
                    self._maybe_queue_degraded_locked(now, cur_model, err or f"持续{wave_label}")
                    return None
            self._last_timeout_wave_at = now
            self._timeout_waves += 1
            self._consecutive_failures = max(self._consecutive_failures + 1, self._timeout_waves)
            detail = err or v_note
            if self._timeout_waves >= max_waves:
                kind = f"连续{self._timeout_waves}波独立{wave_label}"
                reason = f"{kind}：{detail[:80]}" if detail else kind
                info = llm.apply_failover_plan(self.cfg, reason, channel="live", now=now)
                if info:
                    self._consecutive_failures = 0
                    self._timeout_waves = 0
                    self._last_timeout_wave_at = None
                    self._cooldown_level = 0
                    self._cooldown_until = None
                    self._cooldown_reason = ""
                    self._recent_outcomes.clear()
                    self.last_error = ""
                    self.seen.clear()
                    self.waiting.clear()
                    self.last_dispatch_at.clear()
                    return info
                secs = self._BACKOFF_STEPS[min(self._cooldown_level, len(self._BACKOFF_STEPS) - 1)]
                self._cooldown_level += 1
                self._cooldown_until = now + timedelta(seconds=secs)
                self._cooldown_reason = f"{kind}，退避暂停 {secs}s" + (f"：{detail[:80]}" if detail else "")
                self.waiting.clear()
                self.seen.clear()
                self._maybe_queue_degraded_locked(now, cur_model, reason, force_no_fb=True)
            else:
                secs = self._TIMEOUT_BACKOFF_STEPS[min(self._timeout_waves - 1, len(self._TIMEOUT_BACKOFF_STEPS) - 1)]
                self._cooldown_until = now + timedelta(seconds=secs)
                self._cooldown_reason = f"第{self._timeout_waves}/{max_waves}波偶发{wave_label}，短退避 {secs}s 后重试（暂不切备）"
                self.waiting.clear()
                self.seen.clear()
                self._maybe_queue_degraded_locked(now, cur_model, detail or f"持续{wave_label}")
        elif err or bad_json:
            self._consecutive_failures += 1
            detail = err or v_note
            if self._consecutive_failures >= 3:
                kind = f"连续{self._consecutive_failures}次异常或非JSON输出"
                reason = f"{kind}：{detail[:80]}" if detail else kind
                info = llm.apply_failover_plan(self.cfg, reason, channel="live", now=now)
                if info:
                    self._consecutive_failures = 0
                    self._timeout_waves = 0
                    self._last_timeout_wave_at = None
                    self._cooldown_level = 0
                    self._cooldown_until = None
                    self._cooldown_reason = ""
                    self._recent_outcomes.clear()
                    self.last_error = ""
                    self.seen.clear()
                    self.waiting.clear()
                    self.last_dispatch_at.clear()
                    return info
                secs = self._BACKOFF_STEPS[min(self._cooldown_level, len(self._BACKOFF_STEPS) - 1)]
                self._cooldown_level += 1
                self._cooldown_until = now + timedelta(seconds=secs)
                self._cooldown_reason = f"{kind}，退避暂停 {secs}s" + (f"：{detail[:80]}" if detail else "")
                self.waiting.clear()
                self._maybe_queue_degraded_locked(now, cur_model, reason, force_no_fb=True)
            else:
                self._maybe_queue_degraded_locked(now, cur_model, detail or "持续异常")
        else:
            self._consecutive_failures = 0
            self._timeout_waves = 0
            self._last_timeout_wave_at = None
            self._cooldown_level = 0
            self._cooldown_until = None
            self._cooldown_reason = ""
        return None

    def collect(self, now: datetime, versions: dict[str, str], quotes: dict[str, dict],
                freshness: Callable[[dict, datetime], bool]) -> list[dict]:
        """回收所有完成结果，强制按 sequence 全局单调保序，并在完成后接力发送 waiting 快照。"""
        with self._lock:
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

            # 同批完成中按 sequence 选最高序号，同时用 max_sequence_collected 防跨批滞后污染。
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
            failovers: list[dict] = []
            for idx, (code, version, result) in enumerate(completed):
                q = quotes.get(code, {})
                event = result.get("event") or {}
                try:
                    seq = int(event.get("sequence") or 0)
                except (TypeError, ValueError):
                    seq = 0
                prev_max_seq = self.max_sequence_collected.get(code, 0)
                is_batch_newest = newest.get(code, ((), -1))[1] == idx
                is_monotonic_ok = (seq > prev_max_seq) if seq > 0 else (prev_max_seq == 0)
                is_latest = is_batch_newest and is_monotonic_ok

                price = _finite(q.get("最新价"))
                asked_price = _finite(event.get("quote", {}).get("最新价"))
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
                if is_latest or code not in self.latest:
                    self.latest[code] = record
                if is_latest and seq > prev_max_seq:
                    self.max_sequence_collected[code] = seq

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
                    if self._is_timeout_error(result["error"]):
                        self.last_dispatch_at.pop(code, None)
                elif "AI回复不是JSON" in str(v.get("note") or ""):
                    self.last_error = "AI回复不是JSON"
                else:
                    self.last_error = ""
                    self.last_dispatch_at[code] = now
                    if price and price > 0:
                        self.last_dispatch_price[code] = price
                self.last_ms = result.get("elapsed_ms")
                fo = self._update_breaker_locked(now, result, v)
                if fo:
                    failovers.append(fo)

                # 记忆只接纳顺序到达的有效结果；乱序旧结论绝不覆盖新盘面。
                if current and not result.get("error") and not v.get("note"):
                    update = v.get("memory_update") or {}
                    self.memories[code] = {**self.memories.get(code, {}), **update,
                                           "last_version": version, "updated_at": record["returned_at"]}
                done.append(record)
                record["verdict_json"] = record["verdict"]
                record["regime"] = v.get("regime")
                self.thesis_log.setdefault(code, []).append({
                    "sequence": event.get("sequence"), "market_version": version,
                    "asked_at": result.get("asked_at"), "action": v.get("action"), "direction": v.get("direction"),
                    "regime": v.get("regime"), "invalidation": v.get("invalidation"),
                    "invalidation_triggered": v.get("invalidation_triggered"), "current": current,
                    "memory_update": v.get("memory_update")})
                self.thesis_log[code] = self.thesis_log[code][-60:]

            self.pending = keep
            # 接力派发：当前请求更新好 memory 后，再携带最新 memory 发起等待中的快照；
            # 若开启了智能节流且 waiting 快照未命中异动直通，则丢弃旧快照等下一周期发更新鲜行情。
            if not self._closed and self.enabled and not self._is_tripped_locked(now):
                for code in list(self.waiting.keys()):
                    if not self._has_inflight_locked(code):
                        w_ver, w_event = self.waiting.pop(code)
                        if self._allow_by_throttle_locked(code, w_event, now):
                            self._dispatch_locked(code, w_ver, w_event, dispatch_now=now)
                        else:
                            self._count(code, "throttled")
                            if self.seen.get(code) == w_ver:
                                self.seen.pop(code, None)
            degraded = list(self._pending_degraded)
            self._pending_degraded.clear()
        if self.on_failover:
            for fo in failovers:
                try:
                    self.on_failover(fo)
                except Exception as exc:
                    logger.warning("执行模型故障切换回调失败: %s", exc)
        if self.on_degraded:
            for deg in degraded:
                try:
                    self.on_degraded(deg)
                except Exception as exc:
                    logger.warning("执行影子持续异常告警回调失败: %s", exc)
        return done

    def pending_counts(self) -> dict[str, int]:
        with self._lock:
            out = {p["stock_code"]: 0 for p in self.cfg["profiles"]}
            for code, _, fut in self.pending:
                if not fut.done():
                    out[code] = out.get(code, 0) + 1
            return out

    def waiting_counts(self) -> dict[str, int]:
        with self._lock:
            out = {p["stock_code"]: 0 for p in self.cfg["profiles"]}
            for code in self.waiting:
                out[code] = 1
            return out

    def breaker_status(self, now: datetime | None = None) -> dict:
        with self._lock:
            cur = now or self.clock()
            tripped = self._is_tripped_locked(cur)
            rem = max(0, int((self._cooldown_until - cur).total_seconds())) if (tripped and self._cooldown_until) else 0
            return {
                "tripped": tripped,
                "reason": self._cooldown_reason if tripped else "",
                "cooldown_until": self._cooldown_until.strftime("%Y-%m-%d %H:%M:%S") if (tripped and self._cooldown_until) else None,
                "remaining_sec": rem,
                "consecutive_failures": self._consecutive_failures,
                "timeout_waves": self._timeout_waves,
            }

    def payload(self, now: datetime | None = None) -> dict:
        with self._lock:
            queues = self.pending_counts()
            waiting = self.waiting_counts()
            total = {k: sum(c.get(k, 0) for c in self.counts.values()) for k in
                     ("returned", "current", "stale", "candidate_current", "candidate_stale",
                      "watch_current", "watch_stale", "errors", "throttled")}
            return {"enabled": self.enabled, "mode": "SHADOW_ONLY",
                    "push_enabled": False, "orders_enabled": False,
                    "model": self.cfg.get("live_ai_model") or self.cfg.get("model"),
                    "prompt_mode": str(self.cfg.get("live_ai_prompt_mode") or "full").lower(),
                    "poll_sec": self.cfg.get("poll_sec", 3), "daily_call_cap": None,
                    "min_interval_sec": float(self.cfg.get("live_ai_min_interval_sec") or 0.0),
                    "fast_move_pct": float(self.cfg.get("live_ai_fast_move_pct") or 0.0035),
                    "queue_depth": sum(queues.values()), "queues": queues,
                    "waiting_depth": sum(waiting.values()), "waiting": waiting,
                    "workers": self.workers,
                    "counts": total, "last_error": self.last_error, "last_ms": self.last_ms,
                    "max_latency_sec": self.cfg.get("live_ai_max_latency_sec", 45),
                    "breaker": self.breaker_status(now)}

    def latest_for(self, code: str, limit: int = 12) -> dict:
        from . import live_journal
        with self._lock:
            date = self.memories.get(code, {}).get("date", "")
            latest = self.latest.get(code)
            if latest:
                latest = {k: copy.deepcopy(v) for k, v in latest.items()
                          if k not in ("event", "messages", "raw", "memory")}
            return {"latest": latest, "memory": copy.deepcopy(self.memories.get(code, {})),
                    "counts": copy.deepcopy(self.counts.get(code, {})),
                    "queue_depth": self.pending_counts().get(code, 0),
                    "waiting_depth": self.waiting_counts().get(code, 0),
                    "recent": live_journal.judgements_on(self.db, date, code, limit)}

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self.waiting.clear()
        self.pool.shutdown(wait=False, cancel_futures=False)
        self._news_pool.shutdown(wait=False, cancel_futures=False)
