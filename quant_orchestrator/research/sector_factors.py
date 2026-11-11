"""板块相对强度因子 —— Alpha158 的盲区.

Alpha158 的 157 个特征**全部只看个股自身的量价**，完全不知道"这只票所属行业
最近强不强"。板块动量和个股相对板块的强弱，是它结构性缺失的一块信息。

灵感来自 KHunter 的五维评分（板块强度占 10%），但那边的实现不可用：
产出是"上涨/靠前/显著"这类字符串标签，排名除以写死的常数 100，
"板块联动"更是直接查一张手写的行业名单表。这里从零实现成**数值因子**。

因子（全部只用历史数据，无未来函数）：
    SECT_RET{N}   板块过去 N 日等权收益      —— 板块自身动量
    SECT_RANK{N}  板块收益在 49 个板块中的分位 —— 横截面相对强弱
    REL_SECT{N}   个股 N 日收益 − 所属板块收益 —— 个股在板块内的超额

数据来源：新浪行业分类（49 个板块），东财在本机被墙所以不用。
板块收益直接用我们 qlib 库里的价格算，不依赖任何板块指数接口。

⚠️ 行业归属用的是**当前**分类，没有历史版本。公司换行业很罕见，
   对 2 年回测影响远小于指数成分股的幸存者偏差，但仍是一个已知近似。

用法:
    py -3.12 -m quant_orchestrator.research.sector_factors --build   # 抓分类并缓存
    py -3.12 -m quant_orchestrator.research.sector_factors --ic      # 测增量IC
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
import pandas as pd

from ..log import get_logger

logger = get_logger(__name__)

CACHE = Path(__file__).resolve().parents[2] / "data" / "sector_map.json"
WINDOWS = (5, 10, 20)


# --------------------------------------------------------------------------- #
# 行业分类
# --------------------------------------------------------------------------- #
def fetch_sector_map(sleep: float = 0.5) -> dict[str, str]:
    """{6位代码: 板块名}。走新浪行业，东财在本机被墙。"""
    import akshare as ak

    spot = ak.stock_sector_spot(indicator="新浪行业")
    mapping: dict[str, str] = {}
    for _, row in spot.iterrows():
        label, name = row["label"], row["板块"]
        try:
            cons = ak.stock_sector_detail(sector=label)
        except Exception as exc:
            logger.warning("板块 %s(%s) 成分股拉取失败: %s", name, label, exc)
            continue
        if cons is None or cons.empty or "code" not in cons.columns:
            continue
        for raw in cons["code"].astype(str):
            code = "".join(ch for ch in raw if ch.isdigit())[-6:].zfill(6)
            if len(code) == 6:
                mapping[code] = name
        time.sleep(sleep)          # 新浪限流，别打太快
    logger.info("行业分类: %d 只股票 → %d 个板块",
                len(mapping), len(set(mapping.values())))
    return mapping


def load_sector_map(refresh: bool = False) -> dict[str, str]:
    if CACHE.exists() and not refresh:
        return json.loads(CACHE.read_text(encoding="utf-8"))
    m = fetch_sector_map()
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps(m, ensure_ascii=False, indent=1), encoding="utf-8")
    return m


def _code_of(qlib_symbol: str) -> str:
    return "".join(ch for ch in qlib_symbol if ch.isdigit())[-6:].zfill(6)


# --------------------------------------------------------------------------- #
# 因子构建
# --------------------------------------------------------------------------- #
def build_factors(qlib_dir, instruments: list[str], start: str, end: str,
                  sector_map: dict[str, str] | None = None,
                  windows=WINDOWS) -> pd.DataFrame:
    """返回 MultiIndex(datetime, instrument) 的板块因子表。

    板块收益 = 该板块成员当日收益的**等权均值**（用 qlib 自己的价格算，
    不依赖任何板块指数接口）。所有滚动窗口只回看历史。
    """
    from qlib.data import D

    sector_map = sector_map or load_sector_map()
    px = D.features(instruments, ["$close"], start_time=start, end_time=end)
    if px is None or px.empty:
        return pd.DataFrame()
    close = px["$close"].unstack(level="instrument").sort_index()
    ret1 = close.pct_change(fill_method=None)

    sect_of = {s: sector_map.get(_code_of(s)) for s in close.columns}
    known = [s for s, v in sect_of.items() if v]
    logger.info("有行业归属的股票 %d/%d", len(known), len(close.columns))
    if not known:
        return pd.DataFrame()

    groups: dict[str, list[str]] = {}
    for s in known:
        groups.setdefault(sect_of[s], []).append(s)

    # 板块日收益（等权）
    sect_ret = pd.DataFrame(
        {name: ret1[cols].mean(axis=1, skipna=True) for name, cols in groups.items()},
        index=ret1.index)

    out = {}
    for n in windows:
        # 板块 N 日累计收益
        sect_mom = (1 + sect_ret).rolling(n).apply(np.prod, raw=True) - 1
        # 横截面分位（0~1），当日 49 个板块之间比
        sect_rank = sect_mom.rank(axis=1, pct=True)
        # 个股 N 日收益
        stock_mom = (1 + ret1).rolling(n).apply(np.prod, raw=True) - 1

        sm = pd.DataFrame({s: sect_mom[sect_of[s]] for s in known}, index=ret1.index)
        sr = pd.DataFrame({s: sect_rank[sect_of[s]] for s in known}, index=ret1.index)
        out[f"SECT_RET{n}"] = sm
        out[f"SECT_RANK{n}"] = sr
        out[f"REL_SECT{n}"] = stock_mom[known] - sm

    frames = []
    for col, wide in out.items():
        long = wide.stack(future_stack=True).rename(col)
        long.index.names = ["datetime", "instrument"]
        frames.append(long)
    return pd.concat(frames, axis=1).dropna(how="all")


# --------------------------------------------------------------------------- #
# 增量检验
# --------------------------------------------------------------------------- #
def incremental_ic(factors: pd.DataFrame, pred: pd.DataFrame,
                   label: pd.Series) -> pd.DataFrame:
    """每个板块因子的 RankIC，以及它和模型打分的相关性。

    **相关性低才是真增量**：和现有打分高度相关的因子加进来只是重复投票，
    对组合没有贡献。
    """
    rows = []
    joined = factors.join(pred["score"], how="inner").join(label.rename("label"), how="inner")
    joined = joined.dropna(subset=["label", "score"])
    if joined.empty:
        return pd.DataFrame()

    by_day = joined.groupby(level="datetime")
    for col in factors.columns:
        sub = joined.dropna(subset=[col])
        if sub.empty:
            continue
        d = sub.groupby(level="datetime")
        ric = d.apply(lambda x: x[col].corr(x["label"], method="spearman")).dropna()
        corr = d.apply(lambda x: x[col].corr(x["score"], method="spearman")).dropna()
        if ric.empty:
            continue
        rows.append({
            "因子": col,
            "RankIC": round(float(ric.mean()), 4),
            "ICIR": round(float(ric.mean() / (ric.std() + 1e-12) * np.sqrt(252)), 2),
            "IC>0占比": round(float((ric > 0).mean()), 3),
            "与模型打分相关性": round(float(corr.mean()), 3),
            "n_days": int(len(ric)),
        })
    return pd.DataFrame(rows).sort_values("RankIC", key=abs, ascending=False)


def main() -> int:
    from . import alpha_model as am

    ap = argparse.ArgumentParser(description="板块相对强度因子")
    ap.add_argument("--qlib-dir", type=Path, default=am.DEFAULT_QLIB_DIR)
    ap.add_argument("--build", action="store_true", help="重新抓行业分类")
    ap.add_argument("--pred", type=Path, default=am.ARTIFACT_DIR / "pred_csi300.pkl")
    ap.add_argument("--min-bars", type=int, default=500)
    args = ap.parse_args()

    if args.build:
        m = load_sector_map(refresh=True)
        print(f"✅ 行业分类已缓存 {CACHE}: {len(m)} 只 → {len(set(m.values()))} 个板块")
        return 0

    am.init_qlib(args.qlib_dir)
    inst = am.stock_universe(args.qlib_dir, min_bars=args.min_bars)
    pred = pd.read_pickle(args.pred)
    dates = pred.index.get_level_values("datetime")
    start, end = str(dates.min().date()), str(dates.max().date())

    # 因子要滚动窗口，往前多取
    pad = (pd.Timestamp(start) - pd.Timedelta(days=120)).strftime("%Y-%m-%d")
    fac = build_factors(args.qlib_dir, inst, pad, end)
    fac = fac[fac.index.get_level_values("datetime") >= start]
    print(f"因子表 {fac.shape}")

    from qlib.data import D
    lab = D.features(inst, [am.label_expr(1)], start_time=start, end_time=end)
    lab = lab.iloc[:, 0]
    lab.index.names = ["instrument", "datetime"]
    lab = lab.swaplevel().sort_index()

    res = incremental_ic(fac, pred, lab)
    print("\n" + "=" * 78)
    print("板块因子增量检验（对照：Alpha158 模型打分 RankIC ≈ +0.0174）")
    print("=" * 78)
    print(res.to_string(index=False))
    print("\n判读：RankIC 有绝对值 且 与模型打分相关性低（|corr|<0.3）→ 真增量")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
