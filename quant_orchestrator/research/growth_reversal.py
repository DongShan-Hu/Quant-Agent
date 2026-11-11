"""净利增速反转效应的独立验证 —— 它是真因子，还是别的东西换了身衣服？

## 待验证的发现

`llm_signal.py` 的 22 期面板里，**净利润同比增速**在披露截止日后 20 交易日的
横截面 RankIC = **-0.0801**（t=-3.39, p=0.0028）：报表增速最好的那批票，
在财报披露后一个月系统性跑输。

但那一轮跑了 18 个检验，Bonferroni 阈值 p<0.00278 —— **它没通过**。
所以它现在的身份是「值得独立验证的线索」，不是「结论」。

## 预先声明（THE WHOLE POINT —— 看结果之前定死）

上一轮翻车的教训：先按 12 个检验算阈值宣布「过关」，补上另外 6 个检验后结论就反了。
所以这一轮把检验数写进代码，跑之前就固定：

**确证性检验 = 5 个**，全部针对同一个原假设，全部 20 日持有期：

    H0: 净利润同比增速的横截面 RankIC = 0

    T1 独立股票池   上一轮 400 抽样**之外**的 333 只（横截面上完全没用过的样本）
    T2 行业中性     因子在行业内去均值 —— 排除「这只是行业轮动」
    T3 市值中性     因子对 log 市值正交化 —— 排除「这只是小盘效应」
    T4 前期收益中性 因子对信号日前 60 日收益正交化
    T5 三重中性     行业 + 市值 + 前期收益同时控制

    Bonferroni 阈值：p < 0.05/5 = 0.01

**T4 是最关键的一个。** 报表增速好的票通常在披露前已经涨过一轮，所谓「增速反转」
完全可能只是**短期价格反转**穿了张财报的皮 —— 而价格反转早就在 Alpha158 里了，
真是那样的话这个「新发现」一文不值。

其余全部是**描述性**输出（持有期剖面、时间前后半段、分层收益），
**不做任何显著性主张**，不计入检验数。

用法:
    py -3.12 -m quant_orchestrator.research.growth_reversal
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

from ..log import get_logger
from . import llm_signal as ls

logger = get_logger(__name__)

ROOT = Path(__file__).resolve().parents[2]
SECTOR_MAP = ROOT / "data" / "sector_map.json"
MV_DIR = ROOT / "data" / "fundamental" / "总市值"

FACTOR = "profit_yoy"          # 待验证的因子
HORIZON = 20                   # 确证性检验的持有期（交易日）
N_CONFIRMATORY = 5             # ← 预先声明，不许事后改
ALPHA = 0.05
BONFERRONI = ALPHA / N_CONFIRMATORY

PRIOR_WINDOW = 60              # 前期收益窗口（交易日）
MV_MAX_STALE_DAYS = 90         # 市值最多可以旧多少天（月频数据，跨季不接受）


# --------------------------------------------------------------------------- #
# 控制变量
# --------------------------------------------------------------------------- #
def load_sectors() -> dict[str, str]:
    return json.loads(SECTOR_MAP.read_text("utf-8"))


def load_market_cap() -> dict[str, pd.Series]:
    """百度股市通总市值，月频。只在 `mv_asof` 里按「≤信号日」取用，无未来函数。"""
    out = {}
    if not MV_DIR.exists():
        return out
    for f in MV_DIR.glob("*.pkl"):
        try:
            s = pd.read_pickle(f)
            s.index = pd.to_datetime(s.index)
            out[f.stem] = s.sort_index()
        except Exception:
            continue
    return out


def mv_asof(mv: dict[str, pd.Series], codes: list[str],
            date: pd.Timestamp) -> pd.Series:
    """信号日当天可见的最近一个市值观测；超过 MV_MAX_STALE_DAYS 视为缺失。"""
    out = {}
    for c in codes:
        s = mv.get(c)
        if s is None:
            continue
        past = s[s.index <= date]
        if past.empty:
            continue
        if (date - past.index[-1]).days > MV_MAX_STALE_DAYS:
            continue
        v = past.iloc[-1]
        if v and v > 0:
            out[c] = np.log(v)
    return pd.Series(out, dtype="float64")


def prior_return(close: pd.DataFrame, date: pd.Timestamp,
                 window: int = PRIOR_WINDOW) -> pd.Series | None:
    """信号日**当天及之前**的 window 日收益。

    `side="right"` 取第一个 > date 的位置再减 1，等于「≤ date 的最后一个交易日」。
    这条线必须和 `forward_return` 的起点严丝合缝对上：前期收益的终点 = 信号日，
    前向收益的起点 = 信号日之后第一天，中间不重叠也不留空。
    """
    idx = close.index
    end = int(idx.searchsorted(date, side="right")) - 1
    if end - window < 0:
        return None
    return (close.iloc[end] / close.iloc[end - window] - 1.0).replace(
        [np.inf, -np.inf], np.nan)


# --------------------------------------------------------------------------- #
# 中性化
# --------------------------------------------------------------------------- #
def neutralize(factor: pd.Series, controls: pd.DataFrame | None = None,
               sector: pd.Series | None = None) -> pd.Series:
    """秩空间下把 factor 里能被 controls / 行业解释的部分剥掉，返回残差。

    行业用哑变量进 OLS（丢一列避免共线）。控制变量同样先做秩标准化 ——
    市值和收益率都有厚尾，用原值做回归会被几只极端票带跑。
    """
    y = ls._zrank(factor).dropna()
    if len(y) < 50:
        return pd.Series(dtype="float64")

    parts = [pd.Series(1.0, index=y.index, name="const")]
    if controls is not None and not controls.empty:
        parts.append(controls.reindex(y.index).apply(ls._zrank))
    if sector is not None:
        sec = sector.reindex(y.index)
        dummies = pd.get_dummies(sec, prefix="s", dtype=float)
        # 只保留有 >=5 只票的行业，其余并进基准，避免单票行业把自己完美解释掉
        keep = [c for c in dummies.columns if dummies[c].sum() >= 5]
        if keep:
            parts.append(dummies[keep].iloc[:, 1:])

    X = pd.concat(parts, axis=1).dropna()
    y = y.reindex(X.index).dropna()
    X = X.reindex(y.index)
    if len(y) < 50 or X.shape[1] >= len(y):
        return pd.Series(dtype="float64")

    beta, *_ = np.linalg.lstsq(X.to_numpy(float), y.to_numpy(float), rcond=None)
    return pd.Series(y.to_numpy(float) - X.to_numpy(float) @ beta, index=y.index)


# --------------------------------------------------------------------------- #
# 面板
# --------------------------------------------------------------------------- #
def build_panels(codes: list[str]) -> dict[pd.Timestamp, dict]:
    fins = {}
    for c in codes:
        f = ls.THS_DIR / f"{c}.json"
        if not f.exists():
            continue
        try:
            df = pd.read_json(f, orient="split")
            df.index = pd.to_datetime(df.index)
            fins[c] = df
        except Exception:
            continue

    panels = {}
    for period, sig in ls.signal_dates(2019, today=pd.Timestamp("2026-08-14")):
        vals = {}
        for code, df in fins.items():
            fin = ls.financials_asof(df, period)
            if fin is not None and fin[FACTOR] is not None:
                vals[code] = fin[FACTOR]
        if len(vals) >= 50:
            panels[period] = {"signal": sig, "factor": pd.Series(vals, dtype="float64")}
    return panels


def ic_series(panels: dict, close: pd.DataFrame, horizon: int,
              sectors: dict | None = None, mv: dict | None = None,
              use_sector: bool = False, use_mv: bool = False,
              use_prior: bool = False,
              subset: set[str] | None = None) -> pd.Series:
    """逐期 RankIC 序列。中性化开关决定剥掉哪些解释变量。"""
    out = {}
    for period in sorted(panels):
        p = panels[period]
        fac = p["factor"]
        if subset is not None:
            fac = fac[fac.index.isin(subset)]
        fwd = ls.forward_return(close, p["signal"], horizon)
        if fwd is None or len(fac) < 50:
            continue

        controls = {}
        if use_mv:
            controls["logmv"] = mv_asof(mv, list(fac.index), p["signal"])
        if use_prior:
            pr = prior_return(close, p["signal"])
            if pr is None:
                continue
            controls["prior"] = pr.reindex(fac.index)
        ctl = pd.DataFrame(controls) if controls else None
        sec = pd.Series({c: sectors.get(c) for c in fac.index}).dropna() \
            if use_sector else None

        x = neutralize(fac, ctl, sec) if (ctl is not None or sec is not None) \
            else ls._zrank(fac)
        if len(x) < 50:
            continue
        ic = ls.rank_ic(x, fwd)
        if not np.isnan(ic):
            out[period] = ic
    return pd.Series(out, dtype="float64")


def report(name: str, ics: pd.Series, confirmatory: bool) -> dict:
    ics = ics.dropna()
    if len(ics) < 2:
        return {"检验": name, "n期": len(ics)}
    t, p = stats.ttest_1samp(ics, 0.0)
    row = {"检验": name, "n期": len(ics), "IC均值": ics.mean(),
           "ICIR": ics.mean() / ics.std(ddof=1), "t值": t, "p值": p,
           "胜率": float((ics > 0).mean())}
    if confirmatory:
        row["通过Bonferroni"] = "是" if p < BONFERRONI else "否"
    return row


def main() -> int:
    print("=" * 82)
    print(f"净利增速反转效应 · 独立验证 | 因子={FACTOR} | 持有期={HORIZON}日")
    print(f"预先声明确证性检验数 = {N_CONFIRMATORY}，Bonferroni 阈值 p < {BONFERRONI}")
    print("=" * 82)

    all_codes = ls.universe(None)
    sampled = set(ls.universe(400))            # 上一轮用过的
    heldout = set(all_codes) - sampled
    print(f"全池 {len(all_codes)} | 上轮已用 {len(sampled)} | 独立留出 {len(heldout)}")

    sectors, mv = load_sectors(), load_market_cap()
    print(f"行业覆盖 {len(set(all_codes) & set(sectors))} | 市值覆盖 {len(set(all_codes) & set(mv))}")

    panels = build_panels(all_codes)
    close = ls.load_close(sorted({c for p in panels.values() for c in p["factor"].index}))
    print(f"截面 {len(panels)} 期 | 价格面板 {close.shape[0]}日 x {close.shape[1]}只\n")

    rows = [
        report("T1 独立股票池(留出333只)",
               ic_series(panels, close, HORIZON, subset=heldout), True),
        report("T2 行业中性",
               ic_series(panels, close, HORIZON, sectors=sectors, use_sector=True), True),
        report("T3 市值中性",
               ic_series(panels, close, HORIZON, mv=mv, use_mv=True), True),
        report("T4 前期60日收益中性",
               ic_series(panels, close, HORIZON, use_prior=True), True),
        report("T5 三重中性(行业+市值+前期收益)",
               ic_series(panels, close, HORIZON, sectors=sectors, mv=mv,
                         use_sector=True, use_mv=True, use_prior=True), True),
    ]
    conf = pd.DataFrame(rows)
    print("── 确证性检验（预先声明 5 个）" + "─" * 40)
    print(conf.to_string(index=False, float_format=lambda v: f"{v:+.4f}"))

    passed = int((conf["通过Bonferroni"] == "是").sum())
    print(f"\n通过 Bonferroni 的：{passed}/{N_CONFIRMATORY}")

    # ---------------- 以下全部是描述性，不做显著性主张 ----------------
    print("\n── 描述性（不计入检验数，不做显著性主张）" + "─" * 28)
    base = ic_series(panels, close, HORIZON)
    print(f"\n[基准] 全池原始因子 20日: IC={base.mean():+.4f}, "
          f"ICIR={base.mean()/base.std(ddof=1):+.2f}, n={len(base)}期")

    print("\n[持有期剖面] 真实的披露后效应应该是平滑衰减，不是在 20 日突然冒尖：")
    prof = []
    for h in (5, 10, 20, 40, 60):
        s = ic_series(panels, close, h)
        prof.append({"持有期": f"{h}日", "IC均值": s.mean(),
                     "ICIR": s.mean() / s.std(ddof=1), "n期": len(s)})
    print(pd.DataFrame(prof).to_string(index=False, float_format=lambda v: f"{v:+.4f}"))

    print("\n[时间前后半段] 样本内稳定性：")
    mid = sorted(base.index)[len(base) // 2]
    for label, s in (("前半段", base[base.index < mid]), ("后半段", base[base.index >= mid])):
        print(f"  {label} ({len(s)}期): IC均值 {s.mean():+.4f}, 胜率 {(s > 0).mean():.0%}")

    print("\n[逐期 IC] 基准 vs 三重中性：")
    tri = ic_series(panels, close, HORIZON, sectors=sectors, mv=mv,
                    use_sector=True, use_mv=True, use_prior=True)
    cmp = pd.DataFrame({"原始": base, "三重中性": tri})
    cmp.index = [d.strftime("%Y-%m") for d in cmp.index]
    print(cmp.to_string(float_format=lambda v: f"{v:+.4f}"))

    out = ROOT / "data" / "fundamental" / "llm_signal" / "report"
    out.mkdir(parents=True, exist_ok=True)
    conf.to_csv(out / "growth_reversal_confirmatory.csv", index=False, encoding="utf-8-sig")
    cmp.to_csv(out / "growth_reversal_ic_by_period.csv", encoding="utf-8-sig")
    print(f"\n已存：{out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
