"""量化硬规则过滤层：三个算子（按 PDF 设计）。三个条件同时满足才唤醒 AI。

算子一【急跌错杀型】正T（先买后卖）
    1. 底仓股急跌：偏离分时均线 <= vwap_bias_buy，且 1 分钟 RSI < rsi_oversold
    2. 外部环境安全：行业 ETF 在其分时均线上方，对标龙头近 5 分钟没跳水（涨速 >= 0），大盘 5 分钟涨速 >= -0.3%
    3. 企稳确认：本分钟不再创新低（实盘另加：买一~三挂单量 >= 卖一~三）
算子二【龙头带动型】正T（先买后卖）
    1. 龙头异动：近 3 分钟量 >= 均量 leader_vol_ratio 倍，且 3 分钟急拉 >= leader_burst_speed（或涨幅已 >= leader_burst_chg）
    2. 板块共振：行业 ETF 5 分钟涨速 > 0 且在分时均线上方
    3. 底仓滞涨转强：落后龙头 >= leader_spread_trigger，且刚向上突破分时均线或 5 分钟 MA20
算子三【脉冲衰竭型】倒T（先卖后买）
    1. 底仓股急拉：偏离分时均线 >= vwap_bias_sell
    2. 龙头冲高回落（距日内高点回落 >= leader_pullback）或行业 ETF 拐头向下（5 分钟涨速 < 0）
    3. 底仓股仍在高位（距日内高点不超过 0.5%）
时间窗口：只在 windows 内开新信号；no_buy_after 之后不开正T。
"""
from __future__ import annotations

import pandas as pd

from .settings import hm, in_windows

OPS = {
    "急跌错杀": "BUY_T",
    "龙头补涨": "BUY_T",
    "脉冲衰竭": "SELL_T",
}


def align(stock: pd.DataFrame, leader: pd.DataFrame, etf: pd.DataFrame, index: pd.DataFrame) -> pd.DataFrame:
    """按分钟对齐四个标的（指标已由 indicators.add 算好）。"""
    keep = ["datetime", "close", "vwap", "dev", "chg", "rsi", "speed3", "speed5", "vol_ratio3",
            "pullback", "day_high", "ma20_5m", "cross_up_vwap", "cross_up_ma", "stabilized"]
    out = stock[keep + ["hm", "day", "high", "low", "volume"]].copy()
    for name, d in (("l", leader), ("e", etf), ("i", index)):
        out = out.merge(d[keep].add_prefix(f"{name}_").rename(columns={f"{name}_datetime": "datetime"}),
                        on="datetime", how="left")
    return out


def evaluate(a: pd.DataFrame, th: dict, cfg: dict, bid_support: bool | None = None,
             require_bid: bool = False) -> pd.DataFrame:
    """逐分钟算三个算子是否触发（布尔列 op_急跌错杀 等）。a = align() 的结果。

    实盘 `require_bid=True` 时，算子一必须额外满足五档买盘托单；缺失五档按不满足处理。
    历史回放没有五档数据，默认 `require_bid=False`，避免把整个算子一从回放里抹掉。
    """
    win = a["hm"].apply(lambda t: in_windows(int(t), cfg["windows"]))
    buy_ok = win & (a["hm"] < hm(cfg["no_buy_after"]))
    bid_ok = bool(bid_support is True) if require_bid else True

    op1 = (buy_ok
           & (a["dev"] <= th["vwap_bias_buy"]) & (a["rsi"] < th["rsi_oversold"])
           & (a["e_close"] >= a["e_vwap"]) & (a["l_speed5"] >= 0) & (a["i_speed5"] >= -0.003)
           & a["stabilized"] & bid_ok)
    burst = (a["l_speed3"] >= th["leader_burst_speed"]) | (a["l_chg"] >= th["leader_burst_chg"])
    op2 = (buy_ok
           & (a["l_vol_ratio3"] >= th["leader_vol_ratio"]) & burst
           & (a["e_speed5"] > 0) & (a["e_close"] >= a["e_vwap"])
           & ((a["l_chg"] - a["chg"]) >= th["leader_spread_trigger"])
           & (a["cross_up_vwap"] | a["cross_up_ma"]))
    op3 = (win
           & (a["dev"] >= th["vwap_bias_sell"])
           & ((a["l_pullback"] <= -th["leader_pullback"]) | (a["e_speed5"] < 0))
           & (a["pullback"] >= -0.005))
    a = a.copy()
    a["op_急跌错杀"], a["op_龙头补涨"], a["op_脉冲衰竭"] = op1.fillna(False), op2.fillna(False), op3.fillna(False)
    return a


def checks(row: pd.Series, th: dict, cfg: dict, bid_support: bool | None = None) -> dict[str, list[dict]]:
    """最新一分钟每个算子每个条件的满足情况 —— 给网页的进度条和 AI 的上下文用。"""
    t = int(row["hm"])
    win = in_windows(t, cfg["windows"])
    buy_win = win and t < hm(cfg["no_buy_after"])

    def c(label, value, need, ok):
        v = None if value is None or pd.isna(value) else float(value)
        if v is None:
            shown = ""
        elif "RSI" in label:
            shown = f"{v:.0f}"
        elif "量比" in label:
            shown = f"{v:.1f}倍"
        elif label == "时间窗口":
            shown = f"{int(v) // 100:02d}:{int(v) % 100:02d}"
        else:
            shown = f"{v:+.2%}"
        return {"label": label, "value": v, "shown": shown, "need": need, "ok": bool(ok)}

    spread = row["l_chg"] - row["chg"]
    out = {
        "急跌错杀": [
            c("时间窗口", t, " / ".join(cfg["windows"]), buy_win),
            c("偏离分时均线", row["dev"], f"<= {th['vwap_bias_buy']:+.2%}", row["dev"] <= th["vwap_bias_buy"]),
            c("1分钟RSI", row["rsi"], f"< {th['rsi_oversold']}", row["rsi"] < th["rsi_oversold"]),
            c("行业ETF在均线上", row["e_close"] / row["e_vwap"] - 1, ">= 0", row["e_close"] >= row["e_vwap"]),
            c("龙头5分钟涨速", row["l_speed5"], ">= 0", row["l_speed5"] >= 0),
            c("大盘5分钟涨速", row["i_speed5"], ">= -0.30%", row["i_speed5"] >= -0.003),
            c("企稳（不再创新低）", None, "是", bool(row["stabilized"])),
        ],
        "龙头补涨": [
            c("时间窗口", t, " / ".join(cfg["windows"]), buy_win),
            c("龙头3分钟量比", row["l_vol_ratio3"], f">= {th['leader_vol_ratio']}", row["l_vol_ratio3"] >= th["leader_vol_ratio"]),
            c("龙头3分钟急拉/涨幅", row["l_speed3"], f">= {th['leader_burst_speed']:+.1%} 或涨幅 >= {th['leader_burst_chg']:.0%}",
              (row["l_speed3"] >= th["leader_burst_speed"]) or (row["l_chg"] >= th["leader_burst_chg"])),
            c("ETF拐头向上", row["e_speed5"], "> 0 且在均线上", (row["e_speed5"] > 0) and (row["e_close"] >= row["e_vwap"])),
            c("落后龙头", spread, f">= {th['leader_spread_trigger']:.1%}", spread >= th["leader_spread_trigger"]),
            c("刚站上均线/MA20", None, "是", bool(row["cross_up_vwap"] or row["cross_up_ma"])),
        ],
        "脉冲衰竭": [
            c("时间窗口", t, " / ".join(cfg["windows"]), win),
            c("偏离分时均线", row["dev"], f">= {th['vwap_bias_sell']:+.2%}", row["dev"] >= th["vwap_bias_sell"]),
            c("龙头回落/ETF拐头", row["l_pullback"], f"龙头回落 >= {th['leader_pullback']:.1%} 或 ETF 涨速 < 0",
              (row["l_pullback"] <= -th["leader_pullback"]) or (row["e_speed5"] < 0)),
            c("仍在高位", row["pullback"], ">= -0.5%", row["pullback"] >= -0.005),
        ],
    }
    out["急跌错杀"].append({
        "label": "买盘托单", "value": None,
        "shown": "数据缺失" if bid_support is None else ("达标" if bid_support else "不达标"),
        "need": "买一~三 >= 卖一~三", "ok": bid_support is True,
    })
    return out


def fired(row: pd.Series) -> list[str]:
    return [op for op in OPS if bool(row.get(f"op_{op}", False))]
