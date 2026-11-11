"""第二轮：净利增速反转效应的**时间样本外**验证。

## 预先声明（2026-08-14 定稿，用户确认后冻结；改它必须同时改测试）

第一轮（`growth_reversal.py`）5 个确证检验过 2 个，最该过的 T1（留出股票池）
没过。事后按报告期切开，发现效应几乎全部来自三季报窗口（7 期 7/7 为负，
IC -0.1265），持有期剖面的峰在 10 日不在 20 日 —— **这两条都是看了数据之后
才发现的，所以只能作为假设**。

回补 `cn_data_v3` 之后（2010 起，5181 只），2010-2018 的 9 个三季报截面
**上一轮完全没有碰过**，构成真正的时间样本外。这一轮就检验那个假设。

    原假设 H0: 净利润同比增速在三季报披露截止日(10-31)后
               10 个交易日的横截面 RankIC = 0

    确证性检验 = 3 个，Bonferroni 阈值 p < 0.05/3 = 0.0167

    C1  2010-2018（9 期）原始因子        ← 主检验，纯时间样本外
    C2  2010-2018（9 期）三重中性
    C3  2010-2025（16 期）三重中性

    **失败判据：C1 不过 = 没复制出来，到此为止，不找补丁。**

其余（20 日持有期、一季报/半年报窗口、其他因子、分层收益）**一律描述性**，
不做显著性主张、不计入检验数。

## 控制变量的实现细节（同样在跑 C1 之前定死）

看到主检验结果之后再决定「缺失行业算不算」「市值缺了怎么办」，等于给自己留了
一个调参旋钮。所以这三条先写死：

  - **行业**：补全后仍缺的进显式「未知」桶，给它自己一个哑变量 —— 留在样本里、
    桶内去均值。丢掉未知行业会砍掉一大块样本，而「哪些票查不到行业」本身
    可能和公司特征相关。
  - **市值**：信号日前 90 天内没有观测的，**只在 C2/C3 里剔除**（C1 不受影响）。
  - **前期收益**：60 交易日，终点严格等于信号日，和前向收益的起点不重不漏。

## 样本

cn_data_v3 全市场含 ST（5181 只，剔 ST 会删掉基本面最差的一端）。
剔除信号日前 120 个交易日里有效报价不足 80% 的次新股。
已退市的股票拿不到行情（新浪/东财 6/6 全败），这个窟窿补不上 ——
2010-2018 段当年退市仅 44 只，影响小于 2019 年后的 253 只。

用法:
    py -3.12 -m quant_orchestrator.research.growth_reversal_oos
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

from ..log import get_logger
from . import growth_reversal as gr
from . import llm_signal as ls

logger = get_logger(__name__)

ROOT = Path(__file__).resolve().parents[2]

# ─── 预先声明，冻结 ────────────────────────────────────────────────────────
FACTOR = "profit_yoy"
REPORT_MONTH = 9            # 三季报
HORIZON = 10                # 交易日
N_CONFIRMATORY = 3
ALPHA = 0.05
BONFERRONI = ALPHA / N_CONFIRMATORY
OOS_YEARS = (2010, 2018)    # C1/C2：上一轮完全没碰过的时间段
FULL_YEARS = (2010, 2025)   # C3
MIN_LISTED_BARS = 120       # 次新股门槛
MIN_LISTED_VALID = 0.8      # 这 120 根里至少 80% 有报价
# ──────────────────────────────────────────────────────────────────────────

SECTOR_FULL = ROOT / "data" / "sector_map_full.json"
SECTOR_FALLBACK = ROOT / "data" / "sector_map.json"
UNKNOWN_SECTOR = "未知"


def load_sectors(codes: list[str]) -> pd.Series:
    """行业映射，缺的进「未知」桶（见模块 docstring 的实现细节）。"""
    src = SECTOR_FULL if SECTOR_FULL.exists() else SECTOR_FALLBACK
    raw = json.loads(src.read_text("utf-8"))
    logger.info("行业映射来自 %s（%d 只）", src.name, len(raw))
    return pd.Series({c: raw.get(c, UNKNOWN_SECTOR) for c in codes})


def signal_dates(years: tuple[int, int]) -> list[tuple[pd.Timestamp, pd.Timestamp]]:
    out = []
    for y in range(years[0], years[1] + 1):
        period = pd.Timestamp(y, REPORT_MONTH, 30)
        out.append((period, ls.disclosure_deadline(period)))
    return out


def seasoned(close: pd.DataFrame, pos: int) -> set[str]:
    """次新股过滤：信号日前 120 根里有效报价 >= 80%。"""
    hist = close.iloc[max(0, pos - MIN_LISTED_BARS):pos]
    if len(hist) < MIN_LISTED_BARS:
        return set()
    return set(hist.columns[hist.notna().sum() >= MIN_LISTED_BARS * MIN_LISTED_VALID])


def build(codes: list[str]) -> dict[str, pd.DataFrame]:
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
    return fins


def ic_series(fins: dict, close: pd.DataFrame, years: tuple[int, int],
              sectors: pd.Series | None = None, mv: dict | None = None,
              neutral: bool = False) -> tuple[pd.Series, pd.DataFrame]:
    idx = close.index
    ics, meta = {}, []
    for period, sig in signal_dates(years):
        pos = int(idx.searchsorted(sig, side="right"))
        if pos + HORIZON >= len(idx):
            continue
        fac = {}
        for code, df in fins.items():
            fin = ls.financials_asof(df, period)
            if fin is not None and fin[FACTOR] is not None:
                fac[code] = fin[FACTOR]
        fac = pd.Series(fac, dtype="float64")
        if fac.empty:
            continue

        fwd = ls.forward_return(close, sig, HORIZON)
        keep = set(fac.index) & seasoned(close, pos) & set(fwd.dropna().index)
        fac = fac[fac.index.isin(keep)]
        if len(fac) < 100:
            continue

        if neutral:
            ctl = pd.DataFrame({
                "logmv": gr.mv_asof(mv, list(fac.index), sig),
                "prior": gr.prior_return(close, sig, gr.PRIOR_WINDOW).reindex(fac.index),
            })
            x = gr.neutralize(fac, ctl, sectors.reindex(fac.index))
        else:
            x = ls._zrank(fac)
        if len(x) < 100:
            continue

        ic = ls.rank_ic(x, fwd)
        if not np.isnan(ic):
            ics[period] = ic
            meta.append({"信号日": sig.date(), "n": len(x), "IC": ic})
    return pd.Series(ics, dtype="float64"), pd.DataFrame(meta)


def verdict(name: str, ics: pd.Series) -> dict:
    ics = ics.dropna()
    if len(ics) < 2:
        return {"检验": name, "n期": len(ics)}
    t, p = stats.ttest_1samp(ics, 0.0)
    return {"检验": name, "n期": len(ics), "IC均值": ics.mean(),
            "ICIR": ics.mean() / ics.std(ddof=1), "t值": t, "p值": p,
            "为负比例": float((ics < 0).mean()),
            "通过": "是" if p < BONFERRONI else "否"}


QLIB_V3 = Path(os.getenv("QLIB_CN_DATA",
                         "C:/Users/Administrator/.qlib/qlib_data/cn_data_v3"))


def main() -> int:
    # 直接改模块属性，不靠环境变量：`ls.QLIB_DIR` 是在 **import 时**读的 env，
    # 在 main() 里 setdefault 已经晚了，会静默用回 cn_data_v2（733 只、2018 起）。
    ls.QLIB_DIR = QLIB_V3

    print("=" * 84)
    print(f"第二轮 · 时间样本外 | 因子={FACTOR} | 三季报窗口 | 持有期={HORIZON}日")
    print(f"预先声明确证检验数 = {N_CONFIRMATORY}，Bonferroni p < {BONFERRONI:.4f}")
    print(f"C1/C2 样本 {OOS_YEARS[0]}-{OOS_YEARS[1]}（上一轮未使用） | "
          f"C3 样本 {FULL_YEARS[0]}-{FULL_YEARS[1]}")
    print("=" * 84)

    codes = ls.universe(None)
    fins = build(codes)
    close = ls.load_close(codes)
    sectors = load_sectors(codes)
    mv = gr.load_market_cap()
    print(f"股票池 {len(codes)} | 财务 {len(fins)} | "
          f"价格 {close.shape[0]}日x{close.shape[1]}只 "
          f"({close.index[0].date()}~{close.index[-1].date()})")
    print(f"行业已知 {int((sectors != UNKNOWN_SECTOR).sum())}/{len(sectors)} | "
          f"市值 {len(set(codes) & set(mv))}/{len(codes)}\n")

    c1, m1 = ic_series(fins, close, OOS_YEARS)
    rows = [verdict("C1 2010-2018 原始（主检验）", c1)]
    print("── C1 逐期 ──"); print(m1.to_string(index=False,
                                              float_format=lambda v: f"{v:+.4f}"))

    can_neutral = len(set(codes) & set(mv)) > len(codes) * 0.8
    if can_neutral:
        c2, _ = ic_series(fins, close, OOS_YEARS, sectors, mv, neutral=True)
        c3, m3 = ic_series(fins, close, FULL_YEARS, sectors, mv, neutral=True)
        rows += [verdict("C2 2010-2018 三重中性", c2),
                 verdict("C3 2010-2025 三重中性", c3)]
    else:
        print(f"\n⚠️ 市值覆盖只有 {len(set(codes)&set(mv))}/{len(codes)}，"
              f"C2/C3 暂缓（补齐后重跑；C1 不依赖控制变量，结论不受影响）")

    conf = pd.DataFrame(rows)
    print("\n── 确证性检验 ──")
    print(conf.to_string(index=False, float_format=lambda v: f"{v:+.4f}"))

    passed = conf.get("通过", pd.Series(dtype=str)).eq("是")
    print(f"\n通过 Bonferroni：{int(passed.sum())}/{len(conf)}")
    c1_pass = bool(passed.iloc[0]) if len(passed) else False
    print(f"\n{'✅ C1 通过 —— 效应在时间样本外复制成功' if c1_pass else '❌ C1 未通过 —— 按预先声明的失败判据，到此为止，不找补丁'}")

    out = ROOT / "data" / "fundamental" / "llm_signal" / "report"
    out.mkdir(parents=True, exist_ok=True)
    conf.to_csv(out / "oos_confirmatory.csv", index=False, encoding="utf-8-sig")
    m1.to_csv(out / "oos_c1_by_period.csv", index=False, encoding="utf-8-sig")
    print(f"\n已存：{out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
