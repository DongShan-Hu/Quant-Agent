"""Tencent realtime quote adapter (腾讯实时行情).

Verified working when eastmoney is blocked. Free, no auth, HTTP GET.

  - get_tencent_spot(symbol)      realtime snapshot: price/volume/量比/换手/
                                  内外盘/五档/PE/PB/市值/涨跌停价/振幅
  - get_tencent_spots(symbols)    batch snapshot (one HTTP call)
  - fetch_intraday_minutes(sym)   today's 1-min series with cumulative vol/amount
  - intraday_vwap(symbol)         today's VWAP from the minute series
  - fetch_minute_bars(sym, period) sina minute K-lines (1/5/15/30/60)

Field map of qt.gtimg.cn (gbk, '~'-separated), verified 2026-08-07:
  [1]名称 [3]最新价 [4]昨收 [5]今开 [6]成交量(手) [7]外盘 [8]内盘
  [9..18]买1~买5价量 [19..28]卖1~卖5价量 [30]时间 [31]涨跌额 [32]涨跌%
  [33]最高 [34]最低 [37]成交额(万) [38]换手% [39]PE(TTM) [43]振幅%
  [44]流通市值(亿) [45]总市值(亿) [46]PB [47]涨停价 [48]跌停价 [49]量比
"""

from __future__ import annotations

import urllib.request

import pandas as pd

_UA = {"User-Agent": "Mozilla/5.0"}


def _tencent_symbol(symbol: str) -> str:
    """'600519' / 'SH600519' / '600519.SS' -> 'sh600519'."""
    from .akshare_vendor import _split_symbol

    code, market = _split_symbol(symbol)
    return f"{market}{code}"


def _http_get(url: str, encoding: str = "gbk", timeout: int = 8) -> str:
    req = urllib.request.Request(url, headers=_UA)
    return urllib.request.urlopen(req, timeout=timeout).read().decode(encoding, errors="ignore")


def _f(fields: list[str], i: int, default: float = 0.0) -> float:
    try:
        return float(fields[i])
    except (IndexError, ValueError):
        return default


def _parse_spot(raw: str) -> dict | None:
    """Parse one v_sh600519="..." line into a snapshot dict."""
    try:
        body = raw.split('"')[1]
        f = body.split("~")
        if len(f) < 50 or not f[3]:
            return None
        return {
            "代码": f[2],
            "名称": f[1],
            "最新价": _f(f, 3),
            "昨收": _f(f, 4),
            "今开": _f(f, 5),
            "成交量_手": _f(f, 6),
            "外盘_手": _f(f, 7),
            "内盘_手": _f(f, 8),
            "五档": {
                "买": [(f[9], f[10]), (f[11], f[12]), (f[13], f[14]), (f[15], f[16]), (f[17], f[18])],
                "卖": [(f[19], f[20]), (f[21], f[22]), (f[23], f[24]), (f[25], f[26]), (f[27], f[28])],
            },
            "时间": f[30],
            "涨跌额": _f(f, 31),
            "涨跌幅": _f(f, 32),
            "最高": _f(f, 33),
            "最低": _f(f, 34),
            "成交额_万": _f(f, 37),
            "换手率": _f(f, 38),
            "PE_TTM": _f(f, 39),
            "振幅": _f(f, 43),
            "流通市值_亿": _f(f, 44),
            "总市值_亿": _f(f, 45),
            "PB": _f(f, 46),
            "涨停价": _f(f, 47),
            "跌停价": _f(f, 48),
            "量比": _f(f, 49),
            "_source": "tencent",
        }
    except Exception:
        return None


def get_tencent_spots(symbols: list[str]) -> dict[str, dict]:
    """Batch realtime snapshot, one HTTP call for the whole watchlist."""
    tsyms = [_tencent_symbol(s) for s in symbols]
    raw = _http_get(f"https://qt.gtimg.cn/q={','.join(tsyms)}")
    out = {}
    for line in raw.split(";"):
        line = line.strip()
        if not line:
            continue
        spot = _parse_spot(line)
        if spot:
            out[spot["代码"]] = spot
    return out


def get_tencent_spot(symbol: str) -> dict:
    """Single-symbol realtime snapshot."""
    code = _tencent_symbol(symbol)[2:]
    return get_tencent_spots([symbol]).get(code, {"代码": code, "error": "no data"})


# ------------------------------------------------------------------ #
# Intraday minute series (tencent) + VWAP
# ------------------------------------------------------------------ #
def fetch_intraday_minutes(symbol: str) -> pd.DataFrame | None:
    """Today's 1-minute series. Columns: time, price, cum_volume(手), cum_amount(元)."""
    import json

    tsym = _tencent_symbol(symbol)
    # `web.ifzq` 在并发刷新时会返回 501 的 JS 挑战页；裸 `ifzq` 同一接口可用，留作回退。
    for host in ("https://ifzq.gtimg.cn", "https://web.ifzq.gtimg.cn"):
        try:
            raw = _http_get(f"{host}/appstock/app/minute/query?code={tsym}", encoding="utf-8")
            payload = json.loads(raw)["data"][tsym]["data"]
            rows = payload["data"]
        except Exception:
            continue
        recs = []
        for r in rows:
            parts = r.split()
            if len(parts) >= 4:
                recs.append({
                    "time": parts[0],
                    "price": float(parts[1]),
                    "cum_volume": float(parts[2]),   # 手
                    "cum_amount": float(parts[3]),   # 元
                })
        if not recs:
            continue
        df = pd.DataFrame(recs)
        # 接口偶尔会返回上一交易日的分时；把真实日期带出去，调用方据此丢弃。
        df.attrs["date"] = str(payload.get("date") or "")
        return df
    return None


def intraday_vwap(symbol: str) -> float | None:
    """Today's VWAP = cum_amount / (cum_volume * 100)."""
    df = fetch_intraday_minutes(symbol)
    if df is None or df.empty:
        return None
    last = df.iloc[-1]
    if last["cum_volume"] <= 0:
        return None
    return float(last["cum_amount"] / (last["cum_volume"] * 100))


# ------------------------------------------------------------------ #
# Sina minute K-lines (for intraday history / indicators)
# ------------------------------------------------------------------ #
def fetch_minute_bars(symbol: str, period: str = "5") -> pd.DataFrame | None:
    """Sina minute bars. period: '1','5','15','30','60'. Real-time, ~few days history."""
    import akshare as ak

    tsym = _tencent_symbol(symbol)
    try:
        df = ak.stock_zh_a_minute(symbol=tsym, period=period)
        if df is None or df.empty:
            return None
        df = df.copy()
        df["day"] = pd.to_datetime(df["day"])
        return df.sort_values("day").reset_index(drop=True)
    except Exception:
        return None
