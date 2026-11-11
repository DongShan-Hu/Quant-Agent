"""历史分时库 + 每日校准 + 历史同形态胜率（PDF 的 Step 1「胜率回测器」）。

    分时库：data/ai_watch_minutes/{代码}.parquet，新浪 1 分钟线（每次只能拿约 8 个交易日，
            所以每天收盘后跑一次 calibrate 把当天滚进去，库会越来越长）。
    校准：  用最近 calib_days 天的分钟偏离分布，取 85% 极值分位作为这只票自己的
            vwap_bias_buy / vwap_bias_sell。
    胜率：  把三个算子在最近 stats_days 天的历史上原样重放（同一份 rules 代码），每天每个算子取第一次触发，
            按 PDF 的纪律对账：之后先到 +1.1% = 成功；先到 -1.5% = 止损；都没到 = 14:52 按市价了结。
            结果写进 data/ai_watch_calib.json，盘中触发时直接查。
    样本少于 10 次时，胜率只作参考（网页和推送里都会标出样本数）。
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path

import pandas as pd

from ..log import get_logger
from . import indicators, rules
from .feed import tsym
from .settings import CALIB_PATH, ROOT, hm, symbols_of

logger = get_logger(__name__)
STORE = ROOT / "data" / "ai_watch_minutes"


def is_index(symbol: str) -> bool:
    s = tsym(symbol)
    return (s.startswith("sh000") or s.startswith("sz399"))


def fetch_sina_1m(symbol: str) -> pd.DataFrame | None:
    os.environ.setdefault("TQDM_DISABLE", "1")
    import akshare as ak
    for attempt in range(3):
        try:
            d = ak.stock_zh_a_minute(symbol=tsym(symbol), period="1")
            if d is None or d.empty:
                return None
            out = pd.DataFrame({"datetime": pd.to_datetime(d["day"])})
            for c in ("open", "high", "low", "close", "volume", "amount"):
                out[c] = pd.to_numeric(d[c], errors="coerce")
            return out.dropna(subset=["close"])
        except Exception as exc:
            logger.debug("%s 1分钟线第%d次失败: %s", symbol, attempt + 1, type(exc).__name__)
            time.sleep(2 * (attempt + 1))
    return None


def update_store(symbols: list[str]) -> dict[str, int]:
    """把新浪最近约 8 天的 1 分钟线并进本地库。返回每个代码现有的交易日数。"""
    STORE.mkdir(parents=True, exist_ok=True)
    out = {}
    for s in symbols:
        new = fetch_sina_1m(s)
        f = STORE / f"{tsym(s)}.parquet"
        old = pd.read_parquet(f) if f.exists() else None
        if new is not None:
            df = pd.concat([old, new]) if old is not None else new
            df = df.drop_duplicates("datetime", keep="last").sort_values("datetime").reset_index(drop=True)
            df.to_parquet(f)
        else:
            df = old
        out[s] = 0 if df is None else int(df["datetime"].dt.date.nunique())
    return out


def load_store(symbol: str) -> pd.DataFrame | None:
    f = STORE / f"{tsym(symbol)}.parquet"
    return pd.read_parquet(f) if f.exists() else None


# --------------------------------------------------------------------------- #
# 对账：PDF 的纪律（+1.1% 止盈 / -1.5% 止损 / 14:52 强平）
# --------------------------------------------------------------------------- #
def outcome(day: pd.DataFrame, i: int, side: str, tp: float, sl: float, force_hm: int, cost: float) -> dict:
    """day = 一天的分钟表（含 high/low/close/hm），i = 触发的那一分钟（按其收盘价成交）。"""
    entry = float(day["close"].iloc[i])
    buy = side == "BUY_T"
    target = entry * (1 + tp) if buy else entry * (1 - tp)
    stop = entry * (1 - sl) if buy else entry * (1 + sl)
    t0 = day["datetime"].iloc[i]
    for j in range(i + 1, len(day)):
        if int(day["hm"].iloc[j]) > force_hm:
            break
        h, low = float(day["high"].iloc[j]), float(day["low"].iloc[j])
        hit_t = h >= target if buy else low <= target
        hit_s = low <= stop if buy else h >= stop
        mins = (day["datetime"].iloc[j] - t0).total_seconds() / 60
        if hit_s:                       # 同一分钟两边都碰到：保守算止损
            return {"result": "止损", "gross": -sl, "net": -sl - cost, "minutes": mins}
        if hit_t:
            return {"result": "止盈", "gross": tp, "net": tp - cost, "minutes": mins}
    last = day[day["hm"] <= force_hm]
    px = float(last["close"].iloc[-1]) if len(last) else entry
    gross = (px / entry - 1) if buy else (1 - px / entry)
    return {"result": "尾盘了结", "gross": gross, "net": gross - cost, "minutes": None}


def replay_events(a: pd.DataFrame, th: dict, cfg: dict) -> list[dict]:
    """在已对齐的历史分钟表上重放三个算子；每天每个算子只取第一次触发。"""
    ev = rules.evaluate(a, th, cfg)
    out = []
    for day, d in ev.groupby("day", sort=True):
        d = d.reset_index(drop=True)
        for op, side in rules.OPS.items():
            idx = d.index[d[f"op_{op}"]]
            if len(idx) == 0:
                continue
            i = int(idx[0])
            r = outcome(d, i, side, th["target_profit_rate"], th["hard_stop_loss"],
                        hm(cfg["force_close_at"]), cfg["cost_round_trip"])
            out.append({"op": op, "side": side, "date": str(day), "time": f"{int(d['hm'][i]):04d}",
                        "dev": float(d["dev"][i]), "spread": float(d["l_chg"][i] - d["chg"][i]), **r})
    return out


def summarize(events: list[dict], n_days: int) -> dict:
    out = {}
    weeks = max(n_days / 5, 1e-9)
    for op in rules.OPS:
        e = [x for x in events if x["op"] == op]
        wins = [x for x in e if x["result"] == "止盈"]
        out[op] = {
            "n": len(e), "wins": len(wins),
            "win_rate": len(wins) / len(e) if e else None,
            "avg_minutes": sum(x["minutes"] for x in wins) / len(wins) if wins else None,
            "avg_net": sum(x["net"] for x in e) / len(e) if e else None,
            "per_week": len(e) / weeks,
            "recent": e[-8:],
        }
    return out


def frames_for(profile: dict, days: int) -> dict[str, pd.DataFrame] | None:
    out = {}
    for role, sym in symbols_of(profile).items():
        df = load_store(sym)
        if df is None or df.empty:
            return None
        keep = sorted(df["datetime"].dt.date.unique())[-days:]
        df = df[df["datetime"].dt.date.isin(keep)]
        out[role] = indicators.add(df, is_index=is_index(sym))
    return out


def calibrate(cfg: dict, fetch: bool = True) -> dict:
    """收盘后跑：更新分时库 → 重算每只票的阈值 → 重放算历史胜率 → 写 ai_watch_calib.json。"""
    syms = sorted({s for p in cfg["profiles"] for s in symbols_of(p).values()})
    if fetch:
        print(f"更新分时库：{len(syms)} 个代码（新浪每个约 5 秒）", flush=True)
        update_store(syms)
    calib = json.loads(CALIB_PATH.read_text("utf-8")) if CALIB_PATH.exists() else {}
    q = cfg["bias_quantile"]
    for p in cfg["profiles"]:
        code = p["stock_code"]
        fr = frames_for(p, max(cfg["calib_days"], cfg["stats_days"]))
        if fr is None:
            print(f"{p['stock_name']}：分时库缺数据，跳过")
            continue
        s = fr["stock"]
        cal_days = sorted(s["day"].unique())[-cfg["calib_days"]:]
        dev = s.loc[s["day"].isin(cal_days) & (s["hm"] >= 935) & (s["hm"] <= 1452), "dev"].dropna()
        th = dict(p["historical_thresholds"])
        # 85% 极值分位；下限 ±0.6%（再小就连成本都覆盖不了）
        th["vwap_bias_buy"] = round(min(float(dev.quantile(1 - q)), -0.006), 4)
        th["vwap_bias_sell"] = round(max(float(dev.quantile(q)), 0.006), 4)
        a = rules.align(fr["stock"], fr["leader"], fr["etf"], fr["index"])
        stat_days = sorted(a["day"].unique())[-cfg["stats_days"]:]
        a = a[a["day"].isin(stat_days)]
        events = replay_events(a, th, cfg)
        calib[code] = {
            "thresholds": {k: th[k] for k in ("vwap_bias_buy", "vwap_bias_sell")},
            "days_thresholds": len(cal_days), "days_stats": len(stat_days),
            "stats": summarize(events, len(stat_days)),
            "updated": datetime.now().strftime("%Y-%m-%d %H:%M"),
        }
    CALIB_PATH.parent.mkdir(parents=True, exist_ok=True)
    CALIB_PATH.write_text(json.dumps(calib, ensure_ascii=False, indent=1, default=str), "utf-8")
    return calib


def describe(calib: dict, cfg: dict) -> str:
    lines = []
    for p in cfg["profiles"]:
        c = calib.get(p["stock_code"])
        if not c:
            continue
        th = c["thresholds"]
        lines.append(f"\n{p['stock_name']}（阈值用 {c['days_thresholds']} 天，胜率用 {c['days_stats']} 天）")
        lines.append(f"  急跌阈值 偏离均线 <= {th['vwap_bias_buy']:+.2%}   冲高阈值 >= {th['vwap_bias_sell']:+.2%}")
        for op, s in c["stats"].items():
            if not s["n"]:
                lines.append(f"  {op}：历史 0 次")
                continue
            note = "（样本太少，只作参考）" if s["n"] < 10 else ""
            avg_m = f"，平均 {s['avg_minutes']:.0f} 分钟到止盈" if s["avg_minutes"] else ""
            lines.append(f"  {op}：{s['n']} 次，止盈 {s['wins']} 次，胜率 {s['win_rate']:.0%}{avg_m}，"
                         f"平均每次 {s['avg_net']:+.2%}，每周 {s['per_week']:.1f} 次{note}")
    return "\n".join(lines)
