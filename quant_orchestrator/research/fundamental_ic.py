"""基本面因子横截面 IC 检验 —— 回答「价值/规模/质量因子能不能替代失效的量价因子」。

数据源（东财在本机被墙，选两个不依赖东财的）：
  - 百度股市通 stock_zh_valuation_baidu：日频 PE(TTM)/PB/总市值 → 价值 + 规模因子
  - 同花顺 stock_financial_abstract_ths：季度 ROE/净利增速/营收增速 → 质量因子

因子与预期方向（IC 的正负本身有含义，不要只看绝对值）：
  PE_TTM   价值：低估值未来收益高 → 预期 RankIC 为负
  EP       盈利收益率 1/PE：EP 高=低估 → 预期 RankIC 为正
  PB       价值：低 PB 未来收益高 → 预期 RankIC 为负
  MV       规模：A股小盘效应，小市值收益高 → 预期 RankIC 为负

用法:
  py -3.12 -m quant_orchestrator.research.fundamental_ic --fetch   # 拉取并缓存(慢,断点续跑)
  py -3.12 -m quant_orchestrator.research.fundamental_ic           # 读缓存算 RankIC
"""
from __future__ import annotations

import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import numpy as np
import pandas as pd

from ..log import get_logger

logger = get_logger(__name__)

CACHE_DIR = Path(__file__).resolve().parents[2] / "data" / "fundamental"
QLIB_DIR = Path("C:/Users/Administrator/.qlib/qlib_data/cn_data_v2")

VALUATION_INDICATORS = ["市盈率(TTM)", "市净率", "总市值"]
PERIOD = "全部"


# --------------------------------------------------------------------------- #
# 拉取（带缓存，断点续跑）
# --------------------------------------------------------------------------- #
def _code(qlib_symbol: str) -> str:
    return "".join(ch for ch in qlib_symbol if ch.isdigit())[-6:].zfill(6)


def _fetch_baidu(code: str, indicator: str):
    import akshare as ak

    df = ak.stock_zh_valuation_baidu(symbol=code, indicator=indicator, period=PERIOD)
    if df is None or df.empty:
        return None
    s = pd.Series(pd.to_numeric(df["value"], errors="coerce").values,
                  index=pd.to_datetime(df["date"]))
    s = s[~s.index.duplicated(keep="last")].sort_index()
    return s.dropna()


def _load_or_fetch(qlib_symbol: str, indicator: str) -> pd.Series | None:
    """单只单指标：先查缓存，没有再拉。返回 index=date 的 Series。"""
    code = _code(qlib_symbol)
    cache_file = CACHE_DIR / indicator / f"{code}.pkl"
    if cache_file.exists():
        try:
            return pd.read_pickle(cache_file)
        except Exception:
            pass
    s = _fetch_baidu(code, indicator)
    if s is not None:
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        s.to_pickle(cache_file)
    return s


def fetch_valuation(instruments: list[str], workers: int = 8) -> dict[str, dict[str, pd.Series]]:
    """{instrument: {indicator: Series}}。并发 + 缓存 + 重试。"""
    out: dict[str, dict[str, pd.Series]] = {s: {} for s in instruments}
    jobs = [(s, ind) for s in instruments for ind in VALUATION_INDICATORS]

    done = 0
    fail = 0
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(_load_or_fetch, s, ind): (s, ind) for s, ind in jobs}
        for fut in as_completed(futs):
            s, ind = futs[fut]
            try:
                out[s][ind] = fut.result()
            except Exception as exc:
                fail += 1
                logger.warning("拉取失败 %s %s: %s", s, ind, exc)
            done += 1
            if done % 200 == 0:
                logger.info("拉取进度 %d/%d (%.0fs, 失败 %d)", done, len(jobs),
                            time.time() - t0, fail)
    logger.info("拉取完成 %d/%d (%.0fs, 失败 %d)", done - fail, len(jobs),
                time.time() - t0, fail)
    return out


# --------------------------------------------------------------------------- #
# 面板组装 + IC
# --------------------------------------------------------------------------- #
def build_panel(data: dict[str, dict[str, pd.Series]], indicator: str) -> pd.DataFrame:
    """MultiIndex(datetime, instrument) 面板，列=单因子。"""
    col_map = {}
    for sym, inds in data.items():
        s = inds.get(indicator)
        if s is not None and not s.empty:
            col_map[sym] = s
    if not col_map:
        return pd.DataFrame()
    wide = pd.DataFrame(col_map)  # index=date, columns=instrument
    wide = wide.sort_index()
    return wide


def rank_ic_table(factor_wide: pd.DataFrame, label: pd.Series) -> pd.DataFrame:
    """单因子面板(index=date, columns=instrument)的日频横截面 RankIC。返回单行。

    每个交易日，在所有股票之间算 factor 值与 T+1 收益的 spearman 相关，
    再对日度 IC 序列取均值/ICIR。
    """
    label_wide = label.unstack(level="instrument")
    common = factor_wide.index.intersection(label_wide.index)
    if len(common) < 20:
        return pd.DataFrame()
    f = factor_wide.reindex(common)
    l = label_wide.reindex(common)
    cols = f.columns.intersection(l.columns)
    f, l = f[cols], l[cols]
    if len(cols) < 10:
        return pd.DataFrame()

    ic = []
    for dt in common:
        fv, lv = f.loc[dt], l.loc[dt]
        valid = fv.notna() & lv.notna()
        if valid.sum() >= 10:
            r = fv[valid].corr(lv[valid], method="spearman")
            if pd.notna(r):
                ic.append(r)
    if not ic:
        return pd.DataFrame()
    ic = pd.Series(ic)
    mean = float(ic.mean())
    icir = float(mean / (ic.std() + 1e-12) * np.sqrt(252))
    return pd.DataFrame([{
        "RankIC": round(mean, 4),
        "ICIR": round(icir, 2),
        "IC>0占比": round(float((ic > 0).mean()), 3),
        "n_days": int(len(ic)),
    }])


def main() -> int:
    from . import alpha_model as am

    ap = argparse.ArgumentParser(description="基本面因子横截面 IC 检验")
    ap.add_argument("--qlib-dir", type=Path, default=QLIB_DIR)
    ap.add_argument("--fetch", action="store_true", help="拉取并缓存财务数据")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--min-bars", type=int, default=500)
    ap.add_argument("--out", type=Path, default=CACHE_DIR)
    args = ap.parse_args()

    am.init_qlib(args.qlib_dir)
    inst = am.stock_universe(args.qlib_dir, min_bars=args.min_bars)

    if args.fetch:
        data = fetch_valuation(inst, workers=args.workers)
        # 落一个汇总 json 记录覆盖情况
        args.out.mkdir(parents=True, exist_ok=True)
        summary = {s: {i: (v is not None and len(v)) for i, v in d.items()}
                   for s, d in data.items()}
        (args.out / "coverage.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
        logger.info("覆盖率已存: %s", args.out / "coverage.json")
        return 0

    # --- 读缓存算 IC ---
    from qlib.data import D

    # 因子面板（三个估值指标）
    panels = {}
    for ind in VALUATION_INDICATORS:
        data = {}
        for s in inst:
            f = CACHE_DIR / ind / f"{_code(s)}.pkl"
            if f.exists():
                data[s] = pd.read_pickle(f)
        # data 是 {sym: Series(date->value)}，直接 DataFrame 得到 wide 面板
        panels[ind] = pd.DataFrame(data).sort_index() if data else pd.DataFrame()

    # 标签：T+1 收益
    start, end = am.SEGMENTS["test"]
    lab = D.features(inst, [am.label_expr(1)], start_time=start, end_time=end)
    lab = lab.iloc[:, 0]
    lab.index.names = ["instrument", "datetime"]
    lab = lab.swaplevel().sort_index()

    print("\n" + "=" * 78)
    print(f"基本面因子 RankIC（样本外 {start} ~ {end}，日频横截面）")
    print("=" * 78)

    all_rows = []
    # 三个原始估值因子
    rename = {"市盈率(TTM)": "PE_TTM", "市净率": "PB", "总市值": "MV"}
    factor_panels = {}
    for ind, wide in panels.items():
        if wide.empty:
            print(f"[跳过] {rename[ind]}: 无缓存数据，先 --fetch")
            continue
        factor_panels[rename[ind]] = wide
    # 盈利收益率 EP = 1/PE
    if "PE_TTM" in factor_panels:
        factor_panels["EP"] = 1.0 / factor_panels["PE_TTM"].replace(0, np.nan)

    for name, wide in factor_panels.items():
        res = rank_ic_table(wide, lab)
        if res.empty:
            continue
        res.insert(0, "因子", name)
        all_rows.append(res)

    if not all_rows:
        print("没有任何因子数据。先运行 --fetch 拉取。")
        return 1

    out = pd.concat(all_rows, ignore_index=True).sort_values("RankIC", key=abs, ascending=False)
    print(out.to_string(index=False))

    # 对照：Alpha158 模型打分 RankIC ≈ 0.0174（见 sector_ic.log 的对照行）
    print("\n判读（对照 Alpha158 量价模型 RankIC ≈ +0.0174）：")
    print("  · 价值因子(PE/PB) 预期 RankIC 为负；若明显负 → 价值效应仍在，可与量价互补")
    print("  · 规模因子(MV) 预期 RankIC 为负 → 小盘效应")
    print("  · |RankIC|>0.02 且方向符合预期 → 值得接进模型")
    args.out.mkdir(parents=True, exist_ok=True)
    out.to_json(args.out / "fundamental_ic.json", orient="records", force_ascii=False, indent=2)
    print(f"\n结果已存: {args.out / 'fundamental_ic.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
