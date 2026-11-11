"""比价做T检验 —— 跟板块、龙头比，判断「补涨」和「破位」。

## 被检验的是用户自己的做法（2026-11-10 用户确认，不要改写成别的策略）

    有底仓，只盯一两只票，盘中看分时黄线（VWAP）。
    补涨（先买后卖）：板块和龙头都拉起来了，自己的票还趴着、刚站上黄线 → 买入，
                       +1.2% 止盈卖出旧底仓，否则 14:55 卖掉，底仓股数不变。
    破位（先卖后买）：板块和龙头掉头向下，自己的票还在高位 → 卖出，
                       -1.2% 买回，否则 14:55 买回。
    阈值取自用户给的例子：板块 +1.8%、龙头 +4%、本股 +0.2%。

之前测过的「只看黄线偏离」（intraday_t.py 与 LESSONS #4/#9）不含比价条件，
这里检验的是比价这一层能不能把胜率/期望抬上去。

## 预先声明（2026-11-10 定稿，抓数据之前写死；改常量必须同时改测试）

    H0: 信号触发后按规则做一次T，扣除真实成本后的单笔净期望 = 0
    确证性检验 = 2 个信号 × 2 档阈值 = 4 个，Bonferroni p < 0.05/4 = 0.0125
    主检验统计量 = 按交易日聚合后的 t 检验（同一天的票高度相关，见 LESSONS 2.3）

    通过：净期望 > 0 且 日聚合 p < 0.0125 且 笔数 >= 60
    笔数 < 60：样本不足，不下结论（不算通过，也不算否定）
    无一格通过：比价规则在此样本上不成立 —— 停，不找补丁

## 定义

    涨幅  = 现价 / 昨收 - 1（昨收 = 前一交易日最后一根 5 分钟 K 线的收盘）
    板块  = 同行业其余成员涨幅的等权均值（不含本股），至少 8 只有数据
    龙头  = 行业内、测试窗口之前 60 个交易日平均成交额最大的一只；它本身不作为被测标的
    黄线  = 当日累计 VWAP（典型价 × 成交量）
    信号时段 10:00 ~ 14:30（K 线结束时间），每只股票每天每个格子最多 1 笔
    A 补涨：板块 >= s 且 龙头 >= l 且 本股 <= m 且 本根收盘刚站上黄线（上一根收盘 <= 上一根黄线）
    B 破位：板块较当日板块最高回落 >= r（涨幅百分点）且 龙头收盘在其黄线下
            且 本股收盘距当日最高价 <= n 且 本股收盘在黄线上
    成交：信号 K 线收盘价成交；之后 ±1.2% 限价了结，没成交则 14:55 那根 K 线收盘了结
    成本：fees.round_trip_pct(2 万元) = 0.30%（佣金 + 印花税 + 双边滑点）

## 样本与已知局限（写在跑之前）

    板块来源：东财行业板块（当前成分）。**不用 data/sector_map.json** —— 那是新浪的旧分类，
          实测 三七互娱 被归在「汽车制造」（公司前身是汽车零部件厂），龙头会被算成比亚迪。
    选板块：成员数 15~60 的东财行业板块（细分主题，接近盘面上说的「板块」），
          按成员在 2026-08-31 前 60 个交易日的成交额合计排序；每只股票只归入排在最前的一个板块，
          归入后仍有 >= 12 只有日线的板块才保留，取前 20 个。
          每个板块取成交额最大的 20 只，第 1 名是龙头。
    新浪 5 分钟线 = 最近约 42 个交易日（硬上限），和 intraday_t 用过的 6~8 月数据不重叠。
    板块用成员等权代替板块指数；龙头用成交额定义，不是盘中「领涨」的那只。
    成分是现在的，不是 8 月底的（轻微前视，影响成员归属，不影响信号计算）。
    42 天 = 一个行情段：不通过 = 较强否定；通过 ≠ 结论，必须往前滚动验证。

    用户自己的票（三七互娱 / 北方稀土 / 比亚迪）单独列出，只作描述：每只 42 天里信号很少，
    不参与判定。板块 = 包含它、成员 >= 9 的最小东财行业板块（不含自己还剩 8 只）；
    龙头 = 包含它的**最细**板块里，除它以外成交额最大的一只（如 北方稀土 用「稀土」板块找龙头）。

## 选样本规则修订（2026-11-10，看到任何信号结果之前）

    第一次跑在算信号之前就停了，暴露两个选样本问题，修正后重跑：
    1. 东财同一行业有Ⅱ/Ⅲ两级板块（证券Ⅱ/证券Ⅲ、银行/银行Ⅱ…），按「每只只归一个板块」
       会把同一行业拆成「前 20 名」和「剩下的」两个假板块。→ 一半以上成员已被选走的板块跳过。
    2. 个别股票停牌，1970 根 K 线回溯到 8 月下旬，和选样本用的日线重叠。→ 只用 8-31 之后的交易日。
    3. 用户票的板块门槛 10 → 9：比亚迪的「乘用车」板块正好 9 只，门槛 10 会把它推到 334 只的「汽车」，
       对标龙头变成潍柴动力（日线相关 0.06），比价没有意义。

用法:
    py -3.12 -m quant_orchestrator.research.peer_relative_t --fetch   # 选样本 + 抓数据 + 检验
    py -3.12 -m quant_orchestrator.research.peer_relative_t           # 只跑检验
"""
from __future__ import annotations

import argparse
import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

from ..log import get_logger
from ..paper import fees
from . import minute_data as md

logger = get_logger(__name__)

ROOT = Path(__file__).resolve().parents[2]
CSV_DIR = ROOT / "data" / "qlib_csv_v4"
DATA_DIR = ROOT / "data" / "minute" / "peer5"
UNIVERSE_FILE = DATA_DIR / "_universe.json"

# ─── 预先声明，冻结 ────────────────────────────────────────────────────────
SIGNAL_A = {"严格": {"sector": 0.018, "leader": 0.040, "stock_max": 0.002},
            "放宽": {"sector": 0.010, "leader": 0.025, "stock_max": 0.005}}
SIGNAL_B = {"严格": {"retrace": 0.010, "near_high": 0.005},
            "放宽": {"retrace": 0.006, "near_high": 0.010}}
N_CONFIRMATORY = len(SIGNAL_A) + len(SIGNAL_B)        # 4
ALPHA = 0.05
BONFERRONI = ALPHA / N_CONFIRMATORY
MIN_TRADES = 60
TAKE_PROFIT = 0.012
WINDOW = (1000, 1430)
EXIT_HM = 1455
NOTIONAL = 20_000.0
COST = fees.round_trip_pct(NOTIONAL)                  # 0.30%，含双边滑点
MIN_SECTOR_MEMBERS = 8

BOARD_SIZE = (15, 60)
MIN_ASSIGNED = 12
N_BOARDS = 20
N_PER_BOARD = 20
LIQ_CUTOFF = "2026-08-31"
LIQ_DAYS = 60
CORR_DAYS = 120
FULL_DAY_BARS = 48
USER_STOCKS = {"002555": "三七互娱", "600111": "北方稀土", "002594": "比亚迪"}
USER_MIN_BOARD = 9
MAX_OVERLAP = 0.5
BOARDS_FILE = DATA_DIR / "_boards.json"
# ──────────────────────────────────────────────────────────────────────────


# --------------------------------------------------------------------------- #
# 样本：板块 / 龙头 / 跟随股（成交额只用测试窗口之前的日线）
# --------------------------------------------------------------------------- #
def fetch_boards(workers: int = 3) -> dict[str, dict]:
    """东财全部行业板块的当前成分 -> {板块名: {"codes": [...], "names": {...}}}，落盘缓存。"""
    import os
    os.environ.setdefault("TQDM_DISABLE", "1")
    import akshare as ak

    import time

    import requests

    if BOARDS_FILE.exists():
        return json.loads(BOARDS_FILE.read_text("utf-8"))
    nm = ak.stock_board_industry_name_em()
    pairs = list(zip(nm["板块名称"], nm["板块代码"]))

    def one(pair):
        # akshare 的成分接口每页 20 只、带 sleep，一个板块 15 秒；直接请求一次拿全
        name, bk = pair
        for attempt in range(3):
            try:
                rows, pn = [], 1
                while True:
                    r = requests.get("https://push2.eastmoney.com/api/qt/clist/get", timeout=10,
                                     headers={"User-Agent": "Mozilla/5.0"},
                                     params={"pn": pn, "pz": 100, "po": 1, "np": 1, "fltt": 2, "invt": 2,
                                             "fid": "f12", "fs": f"b:{bk} f:!50", "fields": "f12,f14"})
                    d = r.json()["data"]
                    rows += d["diff"]
                    if len(rows) >= d["total"] or not d["diff"]:
                        break
                    pn += 1
                codes = [str(x["f12"]).zfill(6) for x in rows]
                return name, {"code": bk, "codes": codes,
                              "names": {str(x["f12"]).zfill(6): x["f14"] for x in rows}}
            except Exception:
                time.sleep(2 * (attempt + 1))
        return name, None

    out = {}
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for i, (name, v) in enumerate(ex.map(one, pairs), 1):
            if v:
                out[name] = v
            if i % 50 == 0:
                print(f"  板块成分 {i}/{len(pairs)}", flush=True)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    BOARDS_FILE.write_text(json.dumps(out, ensure_ascii=False), "utf-8")
    return out


def _daily_stats(codes, files) -> tuple[dict, dict]:
    """成交额（截至 LIQ_CUTOFF 前 60 日均值）和日收益（前 120 日），只用测试窗口之前的数据。"""
    turnover, rets = {}, {}
    for code in codes:
        if code in turnover or code not in files:
            continue
        d = pd.read_csv(files[code], usecols=["date", "close", "volume"])
        d = d[(d["date"] <= LIQ_CUTOFF) & (d["close"] > 0)]
        if len(d) < CORR_DAYS:
            continue
        tail = d.tail(LIQ_DAYS)
        turnover[code] = float((tail["close"] * tail["volume"]).mean())
        rets[code] = d.tail(CORR_DAYS + 1).set_index("date")["close"].pct_change().dropna()
    return turnover, rets


def _board_entry(members: list[str], leader: str, turnover: dict, rets: dict) -> dict:
    corr = {c: float(pd.concat([rets[c], rets[leader]], axis=1).dropna().corr().iloc[0, 1])
            for c in members if c != leader}
    return {"leader": leader, "members": members,
            "turnover": {c: turnover[c] for c in members}, "corr_with_leader": corr}


def build_universe(boards: dict, csv_dir: Path = CSV_DIR) -> tuple[dict, dict]:
    """返回 (确证样本 20 个板块, 用户自己的票各自的板块)。"""
    files = {p.stem[2:]: p for p in csv_dir.glob("*.csv")
             if not p.stem.startswith(("sh000", "sz399"))}
    lo, hi = BOARD_SIZE
    cand = {b: v for b, v in boards.items() if lo <= len(v["codes"]) <= hi}
    all_codes = sorted({c for v in boards.values() for c in v["codes"]})
    turnover, rets = _daily_stats(all_codes, files)

    ranked = sorted(cand, key=lambda b: -sum(turnover.get(c, 0.0) for c in cand[b]["codes"]))
    taken, out = set(), {}
    for b in ranked:
        avail = [c for c in cand[b]["codes"] if c in turnover]
        mem = [c for c in avail if c not in taken]
        if len(mem) < MIN_ASSIGNED or len(mem) < (1 - MAX_OVERLAP) * len(avail):
            continue
        mem = sorted(mem, key=lambda c: -turnover[c])[:N_PER_BOARD]
        taken |= set(mem)
        out[b] = {**_board_entry(mem, mem[0], turnover, rets),
                  "leader_name": cand[b]["names"].get(mem[0], "")}
        if len(out) == N_BOARDS:
            break

    user = {}
    for code, name in USER_STOCKS.items():
        homes = [b for b, v in boards.items()
                 if code in v["codes"] and sum(c in turnover for c in v["codes"]) >= USER_MIN_BOARD]
        if not homes or code not in turnover:
            continue
        b = min(homes, key=lambda x: len(boards[x]["codes"]))
        mem = sorted([c for c in boards[b]["codes"] if c in turnover], key=lambda c: -turnover[c])
        others = [c for c in mem if c != code]
        # 龙头从最细的板块里找（成员里至少还有一只别的票有日线）
        fine = [x for x in boards if code in boards[x]["codes"]
                and any(c != code and c in turnover for c in boards[x]["codes"])]
        fb = min(fine, key=lambda x: len(boards[x]["codes"]))
        leader = max((c for c in boards[fb]["codes"] if c != code and c in turnover),
                     key=lambda c: turnover[c])
        mem = sorted(set(others[:N_PER_BOARD - 1]) | {code, leader}, key=lambda c: -turnover[c])
        user[code] = {"name": name, "board": b, "leader_board": fb,
                      **_board_entry(mem, leader, turnover, rets),
                      "leader_name": boards[fb]["names"].get(leader, "")}
    return out, user


def fetch(codes: list[str], workers: int = md.WORKERS) -> dict:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    codes = [c for c in codes if not (DATA_DIR / f"{c}.parquet").exists()]   # 同一天抓过的不重抓
    if not codes:
        return {"ok": 0, "fail": []}
    md._warmup(codes, "5")
    ok, fail = 0, []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(md.fetch_one, c, "5"): c for c in codes}
        for i, fut in enumerate(as_completed(futs), 1):
            code = futs[fut]
            df = fut.result()
            if df is None or df.empty:
                fail.append(code)
            else:
                df.to_parquet(DATA_DIR / f"{code}.parquet")
                ok += 1
            if i % 50 == 0:
                print(f"  {i}/{len(codes)} 成功 {ok} 失败 {len(fail)}", flush=True)
    return {"ok": ok, "fail": fail}


# --------------------------------------------------------------------------- #
# 数据整理：涨幅 / 黄线 / 板块（不含本股）/ 龙头
# --------------------------------------------------------------------------- #
def prep_stock(df: pd.DataFrame) -> pd.DataFrame:
    df = df.sort_values("datetime").reset_index(drop=True).copy()
    df["day"] = df["datetime"].dt.date
    df["hm"] = df["datetime"].dt.hour * 100 + df["datetime"].dt.minute
    prev = df.groupby("day")["close"].last().shift(1)
    df["prev_close"] = df["day"].map(prev)
    nbar = df.groupby("day")["close"].transform("size")
    tp = (df["high"] + df["low"] + df["close"]) / 3
    cv = df.groupby("day")["volume"].cumsum()
    df["vwap"] = (tp * df["volume"]).groupby(df["day"]).cumsum() / cv.where(cv > 0)
    df["chg"] = df["close"] / df["prev_close"] - 1
    df["hi_so_far"] = df.groupby("day")["high"].cummax()
    after = df["day"] > pd.Timestamp(LIQ_CUTOFF).date()      # 只用选样本日线之后的交易日
    return df[(nbar >= FULL_DAY_BARS) & df["prev_close"].notna() & after].reset_index(drop=True)


def leave_one_out_sector(chg: pd.DataFrame, code: str) -> pd.Series:
    """板块涨幅 = 同行业其余成员的等权均值，不含本股自己。"""
    own = chg[code]
    total = chg.sum(axis=1, min_count=1) - own.fillna(0.0)
    n = chg.count(axis=1) - own.notna().astype(int)
    return (total / n).where(n >= MIN_SECTOR_MEMBERS)


def industry_frames(frames: dict[str, pd.DataFrame], leader: str) -> dict[str, pd.DataFrame]:
    """每只跟随股一张表：自己的 K 线 + 板块（不含自己）+ 龙头。"""
    if leader not in frames:
        return {}
    chg = pd.DataFrame({c: f.set_index("datetime")["chg"] for c, f in frames.items()})
    lead = (frames[leader].set_index("datetime")[["chg", "close", "vwap"]]
            .add_prefix("lead_"))
    out = {}
    for code, f in frames.items():
        if code == leader:
            continue
        g = f.set_index("datetime").join(leave_one_out_sector(chg, code).rename("sec"))
        g = g.join(lead, how="left")
        g["sec_high"] = g.groupby("day")["sec"].cummax()
        out[code] = g.reset_index()
    return out


# --------------------------------------------------------------------------- #
# 信号与了结（单个股票日）
# --------------------------------------------------------------------------- #
def _in_window(d: pd.DataFrame) -> np.ndarray:
    hm = d["hm"].to_numpy()
    return (hm >= WINDOW[0]) & (hm <= WINDOW[1])


def signal_a(d: pd.DataFrame, p: dict) -> int | None:
    """补涨（先买后卖）：板块、龙头都拉起来，本股还趴着，刚站上黄线。"""
    c, vw = d["close"].to_numpy(float), d["vwap"].to_numpy(float)
    prev_below = np.r_[False, c[:-1] <= vw[:-1]]
    ok = (_in_window(d) & (d["sec"].to_numpy(float) >= p["sector"])
          & (d["lead_chg"].to_numpy(float) >= p["leader"])
          & (d["chg"].to_numpy(float) <= p["stock_max"])
          & (c > vw) & prev_below)
    idx = np.flatnonzero(ok)
    return int(idx[0]) if len(idx) else None


def signal_b(d: pd.DataFrame, p: dict) -> int | None:
    """破位（先卖后买）：板块从高点回落、龙头跌破黄线，本股还在高位、在黄线上。"""
    c, vw = d["close"].to_numpy(float), d["vwap"].to_numpy(float)
    ok = (_in_window(d)
          & (d["sec_high"].to_numpy(float) - d["sec"].to_numpy(float) >= p["retrace"])
          & (d["lead_close"].to_numpy(float) < d["lead_vwap"].to_numpy(float))
          & (c >= d["hi_so_far"].to_numpy(float) * (1 - p["near_high"]))
          & (c > vw))
    idx = np.flatnonzero(ok)
    return int(idx[0]) if len(idx) else None


def settle(d: pd.DataFrame, i: int, side: int, tp: float = TAKE_PROFIT) -> tuple[float, bool] | None:
    """side=+1 先买后卖，side=-1 先卖后买。返回 (相对一直持有的毛收益, 是否止盈成交)。

    止盈是限价单：碰到就按目标价成交；若该 K 线开盘就已越过目标，按开盘价成交。
    没碰到就在 14:55 那根 K 线收盘了结（底仓股数复原）。
    """
    o, h, l, c = (d[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    hm = d["hm"].to_numpy()
    entry = c[i]
    target = entry * (1 + side * tp)
    last = None
    for j in range(i + 1, len(d)):
        if hm[j] > EXIT_HM:
            break
        last = j
        if side > 0 and h[j] >= target:
            px = o[j] if o[j] >= target else target
            return px / entry - 1, True
        if side < 0 and l[j] <= target:
            px = o[j] if o[j] <= target else target
            return 1 - px / entry, True
    if last is None:
        return None
    return (c[last] / entry - 1, False) if side > 0 else (1 - c[last] / entry, False)


def run_cell(days: dict[str, list[tuple]], kind: str, p: dict | None) -> pd.DataFrame:
    """days: code -> [(日, 行业, corr, 单日表), ...]。kind: A / B / A对照 / B对照。"""
    rows = []
    for code, items in days.items():
        for day, ind, corr, d in items:
            if kind == "A":
                i, side = signal_a(d, p), +1
            elif kind == "B":
                i, side = signal_b(d, p), -1
            elif kind == "A对照":          # 只要刚站上黄线，不看板块/龙头
                i, side = signal_a(d, {"sector": -1, "leader": -1, "stock_max": 1}), +1
            else:                           # B对照：只要在高位且在黄线上，不看板块/龙头
                c, vw = d["close"].to_numpy(float), d["vwap"].to_numpy(float)
                ok = _in_window(d) & (c >= d["hi_so_far"].to_numpy(float) * 0.995) & (c > vw)
                idx = np.flatnonzero(ok)
                i, side = (int(idx[0]) if len(idx) else None), -1
            if i is None:
                continue
            r = settle(d, i, side)
            if r is None:
                continue
            gross, hit = r
            rows.append({"日": day, "代码": code, "行业": ind, "corr": corr,
                         "时间": int(d["hm"].iloc[i]), "毛": gross, "净": gross - COST, "止盈": hit})
    return pd.DataFrame(rows)


def evaluate(T: pd.DataFrame) -> dict:
    """主检验按交易日聚合；逐笔统计只作描述。"""
    if T.empty:
        return {"笔数": 0}
    net = T["净"]
    daily = net.groupby(T["日"]).mean()
    win, loss = net[net > 0], net[net <= 0]
    out = {"笔数": len(T), "日数": len(daily), "胜率": float((net > 0).mean()),
           "止盈率": float(T["止盈"].mean()) if "止盈" in T else np.nan,
           "平均赚": float(win.mean()) if len(win) else np.nan,
           "平均亏": float(loss.mean()) if len(loss) else np.nan,
           "毛均值": float(T["毛"].mean()), "净均值": float(net.mean())}
    q05 = net.quantile(0.05)
    out["最差5%"] = float(net[net <= q05].mean())
    if len(win) and len(loss):
        out["保本胜率"] = abs(out["平均亏"]) / (out["平均赚"] + abs(out["平均亏"]))
    if len(daily) >= 3:
        t, pv = stats.ttest_1samp(daily, 0.0)
        out["日聚合t"], out["日聚合p"] = float(t), float(pv)
    return out


def verdict(r: dict) -> str:
    if r.get("笔数", 0) < MIN_TRADES:
        return "样本不足"
    if r["净均值"] > 0 and r.get("日聚合p", 1.0) < BONFERRONI:
        return "通过"
    return "未通过"


# --------------------------------------------------------------------------- #
def load_days(universe: dict, only: str | None = None) -> tuple[dict, list]:
    days, all_dates = {}, set()
    for ind, u in universe.items():
        frames = {}
        for c in u["members"]:
            f = DATA_DIR / f"{c}.parquet"
            if f.exists():
                frames[c] = prep_stock(pd.read_parquet(f))
        for code, g in industry_frames(frames, u["leader"]).items():
            if only and code != only:
                continue
            corr = u["corr_with_leader"].get(code, np.nan)
            days[code] = [(day, ind, corr, d.reset_index(drop=True)) for day, d in g.groupby("day")]
            all_dates |= {x[0] for x in days[code]}
    return days, sorted(all_dates)


def _fmt(df: pd.DataFrame) -> str:
    d = df.copy()
    for c in ("胜率", "止盈率", "保本胜率"):
        if c in d:
            d[c] = d[c].map(lambda v: f"{v:.1%}" if pd.notna(v) else "-")
    for c in ("平均赚", "平均亏", "最差5%", "毛均值", "净均值"):
        if c in d:
            d[c] = d[c].map(lambda v: f"{v:+.2%}" if pd.notna(v) else "-")
    for c in ("日聚合t", "日聚合p"):
        if c in d:
            d[c] = d[c].map(lambda v: f"{v:+.3f}" if pd.notna(v) else "-")
    return d.to_string(index=False)


def main() -> int:
    ap = argparse.ArgumentParser(description="比价做T检验")
    ap.add_argument("--fetch", action="store_true", help="重新选样本并抓新浪 5 分钟线")
    args = ap.parse_args()

    if args.fetch or not UNIVERSE_FILE.exists():
        uni, user = build_universe(fetch_boards())
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        UNIVERSE_FILE.write_text(json.dumps({"boards": uni, "user": user}, ensure_ascii=False, indent=1),
                                 "utf-8")
        codes = sorted({c for v in uni.values() for c in v["members"]}
                       | {c for v in user.values() for c in v["members"]})
        print(f"样本：{len(uni)} 个板块 + 用户 {len(user)} 只票的板块，共 {len(codes)} 只")
        r = fetch(codes)
        print(f"抓取完成：成功 {r['ok']}，失败 {len(r['fail'])} {r['fail'][:10]}")
    U = json.loads(UNIVERSE_FILE.read_text("utf-8"))
    uni, user = U["boards"], U["user"]
    print("板块（龙头）：" + "，".join(f"{b}({v.get('leader_name', v['leader'])})" for b, v in uni.items()))

    days, dates = load_days(uni)
    if not dates:
        print("没有可用的分钟数据")
        return 1
    assert str(dates[0]) > LIQ_CUTOFF, "测试窗口和选样本用的数据重叠了"
    n_follow = len(days)
    n_days = len(dates)
    print("=" * 100)
    print(f"比价做T检验 | {len(uni)} 个行业 | 跟随股 {n_follow} 只 | {dates[0]} ~ {dates[-1]}，{n_days} 个交易日")
    print(f"预先声明 {N_CONFIRMATORY} 个格子，Bonferroni p < {BONFERRONI:.4f}，笔数 >= {MIN_TRADES}")
    print(f"止盈 ±{TAKE_PROFIT:.1%}，否则 14:55 了结；往返成本 {COST:.2%}")
    print("=" * 100)

    rows, trades = [], []
    cells = [("A 补涨(先买后卖)", "A", k, p) for k, p in SIGNAL_A.items()] + \
            [("B 破位(先卖后买)", "B", k, p) for k, p in SIGNAL_B.items()]
    for name, kind, level, p in cells:
        T = run_cell(days, kind, p)
        r = evaluate(T)
        r.update({"信号": name, "阈值": level,
                  "每只每周": r["笔数"] / (n_follow * n_days / 5) if r["笔数"] else 0.0})
        r["判定"] = verdict(r)
        rows.append(r)
        if not T.empty:
            trades.append(T.assign(信号=name, 阈值=level))
    cols = ["信号", "阈值", "笔数", "日数", "每只每周", "胜率", "保本胜率", "止盈率",
            "平均赚", "平均亏", "最差5%", "净均值", "日聚合t", "日聚合p", "判定"]
    R = pd.DataFrame(rows).reindex(columns=cols)
    R["每只每周"] = R["每只每周"].map(lambda v: f"{v:.2f}")
    print("\n确证性检验（主检验 = 日聚合 p）")
    print(_fmt(R))

    print("\n—— 以下为描述性对照，不参与判定 ——")
    ctrl = []
    for name, kind in (("A对照：只看刚站上黄线", "A对照"), ("B对照：只看高位且在黄线上", "B对照")):
        r = evaluate(run_cell(days, kind, None))
        r["信号"] = name
        ctrl.append(r)
    print(_fmt(pd.DataFrame(ctrl).reindex(columns=[c for c in cols if c not in ("阈值", "每只每周", "判定")])))

    if trades:
        TT = pd.concat(trades, ignore_index=True)
        med = TT["corr"].median()
        print(f"\n按与龙头的日线相关性拆分（中位数 {med:.2f}，选样本时算好的）：")
        sp = []
        for (sig, lev), g in TT.groupby(["信号", "阈值"]):
            for lab, m in (("高相关", g["corr"] >= med), ("低相关", g["corr"] < med)):
                r = evaluate(g[m])
                r.update({"信号": sig, "阈值": lev, "相关性": lab})
                sp.append(r)
        print(_fmt(pd.DataFrame(sp).reindex(columns=["信号", "阈值", "相关性", "笔数", "胜率",
                                                      "平均赚", "平均亏", "净均值", "日聚合p"])))
        TT.to_csv(DATA_DIR / "_trades.csv", index=False, encoding="utf-8-sig")
    R.to_csv(DATA_DIR / "_result.csv", index=False, encoding="utf-8-sig")

    print("\n—— 你的票（只作描述，42 天信号很少，不参与判定）——")
    for code, u in user.items():
        d_user, _ = load_days({u["board"]: u}, only=code)
        print(f"\n{u['name']}({code}) 板块={u['board']} 对标龙头={u.get('leader_name', '')}({u['leader']}) "
              f"日线相关={u['corr_with_leader'].get(code, float('nan')):.2f} 有效交易日={len(d_user.get(code, []))}")
        for name, kind, level, p in cells:
            T = run_cell(d_user, kind, p)
            if T.empty:
                print(f"  {name} {level}: 0 笔")
                continue
            detail = "  ".join(f"{r['日']} {r['时间']} {r['净']:+.2%}" for _, r in T.iterrows())
            print(f"  {name} {level}: {len(T)} 笔，胜 {(T['净'] > 0).sum()}，净均值 {T['净'].mean():+.2%} | {detail}")

    npass = int((R["判定"] == "通过").sum())
    print(f"\n通过：{npass}/{N_CONFIRMATORY}")
    print("✅ 有格子通过 —— 42 天只是一个行情段，这是假设不是结论，必须往前滚动验证" if npass else
          "❌ 无一格通过（或样本不足）—— 按预先声明，不找补丁")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
