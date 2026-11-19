"""实时行情：个股/对标/指数（腾讯，一次请求）、板块指数（东财，一次请求）、分时、新闻。

全部是免费接口，实测本机可用（2026-11-10）：
    腾讯批量快照 ~1 秒；腾讯当日 1 分钟分时 ~0.1 秒；
    东财板块 ulist 批量 ~1.7 秒、板块分时 trends2 ~1.7 秒；东财个股新闻 ~0.1 秒。
东财的分钟 K 线历史接口在本机不通，但这几个实时接口是通的。
"""
from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutTimeout
from datetime import datetime, timedelta

import pandas as pd
import requests

from ..adapters.tencent_spot import (
    _http_get,
    _parse_spot,
    _tencent_symbol,
    fetch_intraday_minutes,
    volume_multiplier,
)
from ..log import get_logger

logger = get_logger(__name__)
_UA = {"User-Agent": "Mozilla/5.0"}
_EM = "https://push2.eastmoney.com/api/qt"


def tsym(code: str) -> str:
    """'002555' -> 'sz002555'；已带前缀的（指数 sh000001）原样返回。
    指数必须带前缀：'000001' 会被当成平安银行。"""
    c = code.lower()
    if c[:2] in ("sh", "sz", "bj"):
        return c
    return _tencent_symbol(code)


def quotes(codes: list[str]) -> dict[str, dict]:
    """批量快照，按传入的代码做 key（不能按返回的 6 位码：上证指数和平安银行都是 000001）。"""
    syms = [tsym(c) for c in codes]
    raw = _http_get(f"https://qt.gtimg.cn/q={','.join(syms)}")
    by_sym = {}
    for line in raw.split(";"):
        line = line.strip()
        if not line.startswith("v_") or "=" not in line:
            continue
        spot = _parse_spot(line)
        if spot:
            by_sym[line[2:line.index("=")]] = spot
    return {c: by_sym[s] for c, s in zip(codes, syms) if s in by_sym}


def quote_ts(q: dict) -> datetime | None:
    """腾讯快照的时间字段 '20261110160928' -> datetime。格式不对返回 None。"""
    t = str(q.get("时间", ""))
    try:
        return datetime.strptime(t[:14], "%Y%m%d%H%M%S")
    except (TypeError, ValueError):
        return None


def quote_date(q: dict) -> str | None:
    """腾讯快照的时间字段 '20261110160928' -> '2026-11-10'。用来判断今天是不是交易日。"""
    ts = quote_ts(q)
    return ts.strftime("%Y-%m-%d") if ts else None


def board_quotes(bks: list[str]) -> dict[str, dict]:
    if not bks:
        return {}
    r = requests.get(f"{_EM}/ulist.np/get", headers=_UA, timeout=8, params={
        "fltt": 2, "secids": ",".join(f"90.{b}" for b in bks), "fields": "f12,f14,f2,f3,f15,f16,f17"})
    out = {}
    for d in (r.json().get("data") or {}).get("diff") or []:
        price, chg = d.get("f2"), d.get("f3")
        if not isinstance(price, (int, float)) or not isinstance(chg, (int, float)):
            continue
        prev = price / (1 + chg / 100)
        out[d["f12"]] = {"名称": d.get("f14"), "点位": price, "涨跌幅": chg,
                         "最高涨幅": (d["f15"] / prev - 1) * 100 if isinstance(d.get("f15"), (int, float)) else None,
                         "最低涨幅": (d["f16"] / prev - 1) * 100 if isinstance(d.get("f16"), (int, float)) else None,
                         "昨收": prev}
    return out


def board_trend(bk: str) -> list[tuple[str, float]]:
    """板块当日分时 [(HH:MM, 点位), ...]。"""
    r = requests.get(f"{_EM}/stock/trends2/get", headers=_UA, timeout=8, params={
        "secid": f"90.{bk}", "fields1": "f1,f2", "fields2": "f51,f53", "iscr": 0})
    out = []
    for row in (r.json().get("data") or {}).get("trends") or []:
        ts, px = row.split(",")[:2]
        out.append((ts[-5:], float(px)))
    return out


def minutes(code: str) -> pd.DataFrame | None:
    """当日 1 分钟分时 + 分时均价线（黄线）+ 每分钟成交量。只保留 15:00 及以前。"""
    df = fetch_intraday_minutes(code)
    if df is None or df.empty:
        return None
    df = df[df["time"] <= "1500"].copy()
    mult = volume_multiplier(df)
    df["vwap"] = df["cum_amount"] / (df["cum_volume"] * mult).where(df["cum_volume"] > 0)
    df["vwap"] = df["vwap"].ffill()
    df["vol"] = df["cum_volume"].diff().fillna(df["cum_volume"]).clip(lower=0) * mult
    return df.reset_index(drop=True)


_news_cache: dict[str, tuple[float, list]] = {}
_news_lock = threading.Lock()
_pool = ThreadPoolExecutor(max_workers=4)


def news(code: str, hours: int = 24, limit: int = 5, ttl: int = 900,
         timeout: float = 5.0) -> list[tuple[datetime, str]]:
    """个股最近新闻 [(发布时间, 标题)]，15 分钟缓存；失败不写入长期缓存，且线程安全。"""
    now_ts = time.time()
    with _news_lock:
        hit = _news_cache.get(code)
        if hit and now_ts - hit[0] < ttl:
            return list(hit[1])

    def _get():
        import os
        os.environ.setdefault("TQDM_DISABLE", "1")
        import akshare as ak
        return ak.stock_news_em(symbol=code)

    out: list[tuple[datetime, str]] = []
    ok = False
    try:
        df = _pool.submit(_get).result(timeout=timeout)
        since = datetime.now() - timedelta(hours=hours)
        df = df.assign(_t=pd.to_datetime(df["发布时间"], errors="coerce"))
        df = df[df["_t"] >= since].sort_values("_t", ascending=False).head(limit)
        out = [(t.to_pydatetime(), str(title)) for t, title in zip(df["_t"], df["新闻标题"])]
        ok = True
    except (FutTimeout, Exception) as exc:
        logger.debug("新闻 %s 拿不到: %s", code, type(exc).__name__)
    if ok:
        with _news_lock:
            _news_cache[code] = (time.time(), list(out))
        return out
    return list(hit[1]) if hit else []
