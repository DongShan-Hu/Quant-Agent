"""高速直连全 A 主板行情与新闻数据层（V2.2 指数键隔离 + 竞价虚拟撮合提取 + 基准本地持久化缓存）。"""
from __future__ import annotations

import json
import threading
import time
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


def _open_json_with_retry(urls: list[str], timeout: float = 8.0) -> tuple[dict | list | None, str]:
    """顺序尝试多组直连 URL（每条最多 2 次），防御腾讯旧节点 501 / TLS ConnectionResetError。"""
    last_err = ""
    for url in urls:
        for attempt in range(2):
            req = urllib.request.Request(url, headers=_UA)
            try:
                with tencent_spot._DIRECT_OPENER.open(req, timeout=timeout) as resp:
                    raw = resp.read().decode("utf-8", errors="ignore")
                if raw.strip():
                    return json.loads(raw), ""
                last_err = "empty response"
            except Exception as exc:
                last_err = f"{type(exc).__name__}: {exc}"
                # HTTP 501/403/404 立刻换下一个备源，不浪费重试时间
                if getattr(exc, "code", None) in (403, 404, 501):
                    break
                if attempt == 0:
                    time.sleep(0.15)
    return None, last_err


def _parse_tencent_kline_rows(data: Any, tsym: str, period: str) -> pd.DataFrame | None:
    if not isinstance(data, dict):
        return None
    node = (data.get("data") or {}).get(tsym) or {}
    rows = node.get(f"qfq{period}") or node.get(period) or []
    parsed = []
    for r in rows:
        if isinstance(r, (list, tuple)) and len(r) >= 6:
            try:
                parsed.append({
                    "date": str(r[0]),
                    "open": float(r[1]),
                    "close": float(r[2]),
                    "high": float(r[3]),
                    "low": float(r[4]),
                    "volume": float(r[5]) * 100.0,
                })
            except (TypeError, ValueError):
                continue
    if not parsed:
        return None
    return pd.DataFrame(parsed)


def _fetch_sina_kline(tsym: str, period: str, bars: int, timeout: float = 6.0) -> pd.DataFrame | None:
    """新浪 K 线最后兜底（仅用于图表展示，腾讯双源全失败时触发）。"""
    scale_map = {"day": 240, "week": 1200, "month": 7200}
    scale = scale_map.get(period)
    if not scale:
        return None
    url = (
        "https://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
        f"CN_MarketData.getKLineData?symbol={tsym}&scale={scale}&ma=no&datalen={bars}"
    )
    data, _ = _open_json_with_retry([url], timeout=timeout)
    if not isinstance(data, list) or not data:
        return None
    parsed = []
    for r in data:
        if not isinstance(r, dict):
            continue
        try:
            parsed.append({
                "date": str(r["day"])[:10],
                "open": float(r["open"]),
                "close": float(r["close"]),
                "high": float(r["high"]),
                "low": float(r["low"]),
                "volume": float(r["volume"]),
            })
        except (KeyError, TypeError, ValueError):
            continue
    return pd.DataFrame(parsed) if parsed else None


def fetch_kline(
    code: str,
    period: str = "day",
    bars: int = 90,
    timeout: float = 8.0,
    allow_sina_fallback: bool = False,
) -> pd.DataFrame | None:
    """直连拉取前复权 K 线（day/week/month），优先腾讯 proxy 新节点并自动切换旧节点/新浪兜底。"""
    tsym = _normalize_chart_symbol(code)
    per = period if period in ("day", "week", "month") else "day"
    urls = [
        f"https://proxy.finance.qq.com/ifzqgtimg/appstock/app/newfqkline/get?param={tsym},{per},,,{bars},qfq",
        f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={tsym},{per},,,{bars},qfq",
    ]
    data, err = _open_json_with_retry(urls, timeout=timeout)
    df = _parse_tencent_kline_rows(data, tsym, per)
    if df is not None and not df.empty:
        return df
    if allow_sina_fallback:
        df_sina = _fetch_sina_kline(tsym, per, bars, timeout=min(timeout, 6.0))
        if df_sina is not None and not df_sina.empty:
            logger.warning("K线腾讯双源失败，已降级新浪 %s(%s): %s", tsym, per, err)
            return df_sina
    logger.warning("K线拉取失败 %s(%s): %s", tsym, per, err or "empty")
    return None


def fetch_daily_kline(code: str, bars: int = 90, timeout: float = 8.0) -> pd.DataFrame | None:
    """直连拉取腾讯前复权日线（最新至当日），列: date, open, high, low, close, volume(股)。"""
    return fetch_kline(code, period="day", bars=bars, timeout=timeout, allow_sina_fallback=False)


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


_CHART_CACHE: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
_CHART_LOCK = threading.Lock()


def _normalize_chart_symbol(symbol: str) -> str:
    s = str(symbol or "").strip().lower()
    if s in _INDEX_SYMBOLS:
        return s
    return settings.tc_symbol(s)


def _fetch_minute_bars_raw(tsym: str, timeout: float = 6.0) -> tuple[float, list[dict[str, Any]]]:
    """直连腾讯拉取个股或指数当日 1 分钟分时（含昨收与分时均价），主备双节点自动切换。"""
    urls = [
        f"https://proxy.finance.qq.com/ifzqgtimg/appstock/app/minute/query?code={tsym}",
        f"https://web.ifzq.gtimg.cn/appstock/app/minute/query?code={tsym}",
    ]
    try:
        payload, err = _open_json_with_retry(urls, timeout=timeout)
        if not isinstance(payload, dict):
            logger.warning("分时拉取失败 %s: %s", tsym, err or "empty")
            return 0.0, []
        node = (payload.get("data") or {}).get(tsym) or {}
        qt_arr = (node.get("qt") or {}).get(tsym) or []
        prev_close = float(qt_arr[4]) if len(qt_arr) > 4 and qt_arr[4] else 0.0
        rows = (node.get("data") or {}).get("data") or []
        bars: list[dict[str, Any]] = []
        prev_cum_v = 0.0
        px_sum = 0.0
        is_index = tsym in _INDEX_SYMBOLS
        for idx, line in enumerate(rows):
            parts = str(line).split()
            if len(parts) < 3:
                continue
            tm = parts[0]
            if tm > "1500":
                continue
            label = f"{tm[:2]}:{tm[2:4]}" if len(tm) >= 4 else tm
            px = float(parts[1])
            cum_v = float(parts[2])
            cum_a = float(parts[3]) if len(parts) >= 4 else 0.0
            vol = max(0.0, cum_v - prev_cum_v) if idx > 0 else max(0.0, cum_v)
            prev_cum_v = cum_v
            px_sum += px
            if (not is_index) and cum_v > 0 and cum_a > 0:
                est_avg = cum_a / (cum_v * 100.0)
                # 兼容极少数标的分时成交量单位为股而非手
                if px > 0 and abs(est_avg / px - 1.0) > 0.35:
                    est_avg = cum_a / cum_v
                avg = est_avg if (px > 0 and abs(est_avg / px - 1.0) <= 0.35) else (px_sum / (idx + 1))
            else:
                avg = px_sum / (idx + 1)
            bars.append({
                "date": label,
                "o": round(px, 3),
                "high": round(px, 3),
                "low": round(px, 3),
                "v": round(px, 3),
                "vol": round(vol, 1),
                "avg": round(avg, 3),
            })
        if prev_close <= 0 and bars:
            prev_close = float(bars[0]["v"])
        return prev_close, bars
    except Exception as exc:
        logger.debug("分时拉取失败 %s: %s", tsym, exc)
        return 0.0, []


def fetch_chart_series(symbol: str, period: str = "day", ttl: float = 30.0) -> dict[str, Any]:
    """拉取真实图表序列（minute / day / week / month），带 30s 内存缓存。"""
    tsym = _normalize_chart_symbol(symbol)
    per = period if period in ("minute", "day", "week", "month") else "day"
    now_ts = time.time()
    key = (tsym, per)
    with _CHART_LOCK:
        hit = _CHART_CACHE.get(key)
        if hit and now_ts - hit[0] < ttl:
            return hit[1]

    if per == "minute":
        prev_close, bars = _fetch_minute_bars_raw(tsym)
        res = {
            "ok": bool(bars),
            "symbol": tsym,
            "period": "minute",
            "prev_close": round(prev_close, 3),
            "bars": bars,
        }
    else:
        need = 260 if per == "day" else (180 if per == "week" else 120)
        df = fetch_kline(tsym, period=per, bars=need, timeout=8.0, allow_sina_fallback=True)
        if df is None or df.empty:
            res = {"ok": False, "symbol": tsym, "period": per, "prev_close": 0.0, "bars": []}
        else:
            work = df.copy()
            work["ma5"] = work["close"].rolling(5, min_periods=1).mean()
            work["ma10"] = work["close"].rolling(10, min_periods=1).mean()
            work["ma20"] = work["close"].rolling(20, min_periods=1).mean()
            tail = work.tail(220).reset_index(drop=True)
            prev_close = float(tail["close"].iloc[-2]) if len(tail) >= 2 else float(tail["open"].iloc[0])
            bars = [
                {
                    "date": str(r["date"]),
                    "o": round(float(r["open"]), 3),
                    "high": round(float(r["high"]), 3),
                    "low": round(float(r["low"]), 3),
                    "v": round(float(r["close"]), 3),
                    "vol": round(float(r["volume"]) / 100.0, 1),
                    "ma5": round(float(r["ma5"]), 3),
                    "ma10": round(float(r["ma10"]), 3),
                    "ma20": round(float(r["ma20"]), 3),
                }
                for _, r in tail.iterrows()
            ]
            res = {
                "ok": True,
                "symbol": tsym,
                "period": per,
                "prev_close": round(prev_close, 3),
                "bars": bars,
            }

    if res.get("ok"):
        with _CHART_LOCK:
            _CHART_CACHE[key] = (now_ts, res)
        return res
    # 上游偶发抖动失败时，若有过期成功缓存则兜底返回，避免图表瞬间变空
    if hit and hit[1].get("ok"):
        return hit[1]
    return res


def fetch_sparklines(symbols: list[str], points: int = 32) -> dict[str, dict[str, Any]]:
    """批量拉取精简分时迷你曲线（供顶部指数卡片与观察池行内小图使用）。"""
    uniq = list(dict.fromkeys(_normalize_chart_symbol(s) for s in symbols if str(s or "").strip()))
    if not uniq:
        return {}
    out: dict[str, dict[str, Any]] = {}

    def _one(tsym: str):
        data = fetch_chart_series(tsym, period="minute", ttl=60.0)
        bars = data.get("bars") or []
        if not bars:
            return tsym, {"prev_close": 0.0, "pts": []}
        step = max(1, len(bars) // max(8, points))
        sampled = [float(b["v"]) for b in bars[::step]]
        if sampled[-1] != float(bars[-1]["v"]):
            sampled.append(float(bars[-1]["v"]))
        return tsym, {"prev_close": float(data.get("prev_close") or 0.0), "pts": sampled}

    with ThreadPoolExecutor(max_workers=min(8, len(uniq))) as pool:
        for tsym, val in pool.map(_one, uniq):
            out[tsym] = val
    return out
