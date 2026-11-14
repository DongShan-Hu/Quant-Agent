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
    1. 底仓股翻红冲高：当日涨幅 >= 0（禁深水反抽误判）且偏离分时均线 >= vwap_bias_sell
    2. 龙头冲高回落（距日内高点回落 >= leader_pullback）或行业 ETF 拐头向下（5 分钟涨速 < 0）
    3. 底仓股仍在高位（距日内高点不超过 0.5%，且已从最高点开始回落 >= 0.1%）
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
    """按分钟对齐四个标的（指标已由 indicators.add 算好）。

    锚定标的偶尔缺失个别零成交分钟时，仅对同日已出现的连续指标前向填充，
    避免注入未来信息，也防止左连接产生 NaN 导致整行规则与看板静默失效。
    """
    keep = ["datetime", "close", "vwap", "dev", "chg", "rsi", "speed3", "speed5", "vol_ratio3",
            "pullback", "day_high", "ma20_5m", "cross_up_vwap", "cross_up_ma", "stabilized"]
    out = stock[keep + ["hm", "day", "high", "low", "volume"]].copy()
    for name, d in (("l", leader), ("e", etf), ("i", index)):
        out = out.merge(d[keep].add_prefix(f"{name}_").rename(columns={f"{name}_datetime": "datetime"}),
                        on="datetime", how="left")
    anchor_cols = [c for c in out.columns if c.startswith(("l_", "e_", "i_"))]
    bool_cols = [c for c in anchor_cols if c.endswith(("cross_up_vwap", "cross_up_ma", "stabilized"))]
    num_cols = [c for c in anchor_cols if c not in bool_cols]
    if num_cols:
        out[num_cols] = out.groupby("day", sort=False)[num_cols].ffill()
    for c in bool_cols:
        out[c] = out[c].astype("boolean").fillna(False).astype(bool)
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

    e_speed3 = a["e_speed3"] if "e_speed3" in a else pd.Series(float("nan"), index=a.index)
    l_speed3 = a["l_speed3"] if "l_speed3" in a else pd.Series(float("nan"), index=a.index)
    etf_ok = (a["e_close"] >= a["e_vwap"]) | (e_speed3 >= 0.0005)
    leader_ok = ((l_speed3.fillna(a["l_speed5"]) >= 0) | (a["l_speed5"] >= 0)) & (a["l_speed5"] >= -0.002)
    op1 = (buy_ok
           & (a["dev"] <= th["vwap_bias_buy"]) & (a["rsi"] < th["rsi_oversold"])
           & etf_ok & leader_ok
           & (a["i_speed5"] >= -0.003) & a["stabilized"] & bid_ok)
    burst = (a["l_speed3"] >= th["leader_burst_speed"]) | (a["l_chg"] >= th["leader_burst_chg"])
    op2 = (buy_ok
           & (a["l_vol_ratio3"] >= th["leader_vol_ratio"]) & burst
           & (e_speed3.fillna(a["e_speed5"]) > 0) & (a["e_close"] >= a["e_vwap"])
           & ((a["l_chg"] - a["chg"]) >= th["leader_spread_trigger"])
           & (a["cross_up_vwap"] | a["cross_up_ma"] | ((a["speed3"] >= 0.002) & (a["dev"] <= 0.004))))
    op3 = (win
           & pd.notna(a["chg"]) & (a["chg"] >= 0)
           & (a["dev"] >= th["vwap_bias_sell"])
           & ((a["l_pullback"] <= -th["leader_pullback"]) | (a["e_speed5"] < 0))
           & (a["pullback"] <= -0.001) & (a["pullback"] >= -0.005))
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
    es3 = row["e_speed3"] if "e_speed3" in row.index else float("nan")
    ls3 = row["l_speed3"] if "l_speed3" in row.index else row["l_speed5"]
    etf_in_vwap = pd.notna(row["e_close"]) and pd.notna(row["e_vwap"]) and (row["e_close"] >= row["e_vwap"])
    etf_ok = etf_in_vwap or (pd.notna(es3) and es3 >= 0.0005)
    etf_val = es3 if pd.notna(es3) else (
        (row["e_close"] / row["e_vwap"] - 1) if (pd.notna(row["e_close"]) and pd.notna(row["e_vwap"]) and row["e_vwap"] > 0) else float("nan")
    )
    ls3_val = ls3 if pd.notna(ls3) else row["l_speed5"]
    leader_ok = (
        ((pd.notna(ls3_val) and ls3_val >= 0) or (pd.notna(row["l_speed5"]) and row["l_speed5"] >= 0))
        and pd.notna(row["l_speed5"]) and row["l_speed5"] >= -0.002
    )
    op2_es3 = es3 if pd.notna(es3) else row["e_speed5"]
    op2_etf_ok = (
        pd.notna(op2_es3) and op2_es3 > 0 and pd.notna(row["e_close"])
        and pd.notna(row["e_vwap"]) and row["e_close"] >= row["e_vwap"]
    )
    op2_entry_ok = bool(
        (pd.notna(row["cross_up_vwap"]) and row["cross_up_vwap"])
        or (pd.notna(row["cross_up_ma"]) and row["cross_up_ma"])
        or (pd.notna(row["speed3"]) and row["speed3"] >= 0.002 and pd.notna(row["dev"]) and row["dev"] <= 0.004)
    )
    l_pb_ok = pd.notna(row["l_pullback"]) and row["l_pullback"] <= -th["leader_pullback"]
    e_sp5_ok = pd.notna(row["e_speed5"]) and row["e_speed5"] < 0
    l_pb_txt = f"{row['l_pullback']:+.2%}" if pd.notna(row["l_pullback"]) else "--"
    e_sp5_txt = f"{row['e_speed5']:+.2%}" if pd.notna(row["e_speed5"]) else "--"
    out = {
        "急跌错杀": [
            c("时间窗口", t, " / ".join(cfg["windows"]), buy_win),
            c("偏离分时均线", row["dev"], f"<= {th['vwap_bias_buy']:+.2%}", pd.notna(row["dev"]) and row["dev"] <= th["vwap_bias_buy"]),
            c("1分钟RSI", row["rsi"], f"< {th['rsi_oversold']}", pd.notna(row["rsi"]) and row["rsi"] < th["rsi_oversold"]),
            c("行业ETF在均线上/止跌", etf_val, ">= 均线 或 ETF 3分涨速 >= +0.05%", etf_ok),
            c("龙头3/5分钟止跌", ls3_val, "3分/5分任一 >= 0 且5分 >= -0.2%", leader_ok),
            c("大盘5分钟涨速", row["i_speed5"], ">= -0.30%", pd.notna(row["i_speed5"]) and row["i_speed5"] >= -0.003),
            c("企稳（不再创新低）", None, "是", bool(pd.notna(row["stabilized"]) and row["stabilized"])),
        ],
        "龙头补涨": [
            c("时间窗口", t, " / ".join(cfg["windows"]), buy_win),
            c("龙头3分钟量比", row["l_vol_ratio3"], f">= {th['leader_vol_ratio']}",
              pd.notna(row["l_vol_ratio3"]) and row["l_vol_ratio3"] >= th["leader_vol_ratio"]),
            c("龙头3分钟急拉/涨幅", row["l_speed3"], f">= {th['leader_burst_speed']:+.1%} 或涨幅 >= {th['leader_burst_chg']:.0%}",
              (pd.notna(row["l_speed3"]) and row["l_speed3"] >= th["leader_burst_speed"])
              or (pd.notna(row["l_chg"]) and row["l_chg"] >= th["leader_burst_chg"])),
            c("ETF3分转升且在均线上", es3, "> 0 且在均线上", op2_etf_ok),
            c("落后龙头", spread, f">= {th['leader_spread_trigger']:.1%}", pd.notna(spread) and spread >= th["leader_spread_trigger"]),
            c("刚站上均线/温和启动", None, "站上均线/MA20 或 3分>=+0.2%", op2_entry_ok),
        ],
        "脉冲衰竭": [
            c("时间窗口", t, " / ".join(cfg["windows"]), win),
            c("当日涨幅", row["chg"], ">= +0.00%", pd.notna(row["chg"]) and row["chg"] >= 0),
            c("偏离分时均线", row["dev"], f">= {th['vwap_bias_sell']:+.2%}", pd.notna(row["dev"]) and row["dev"] >= th["vwap_bias_sell"]),
            {
                "label": "龙头回落或ETF转负",
                "value": None if pd.isna(row["l_pullback"]) else float(row["l_pullback"]),
                "shown": f"龙头 {l_pb_txt} / ETF5分 {e_sp5_txt}",
                "need": f"龙头 <= -{th['leader_pullback']:.1%} 或 ETF5分 < 0",
                "ok": bool(l_pb_ok or e_sp5_ok),
            },
            c("自身见顶回落", row["pullback"], "-0.5% ~ -0.1%",
              bool(pd.notna(row["pullback"]) and -0.005 <= row["pullback"] <= -0.001)),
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
