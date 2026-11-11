"""行业/规模中性化检验 —— 最后一个免费杠杆。

预先声明：`reports/prereg_neutralization_2026-11-02.md`（冻结于 18:40，跑之前定稿）。
`tests/test_neutralization.py` 钉住本文件的每一个常量。

## 这是刻画，不是确证

今天没有干净的确证窗口：2017~2025 被 9 折消耗，2026-08-17~10-30 被前向检验消耗，
本地数据到 2026-10-30 为止。本检验跑在项目指定的**刻画段** 2024-07-01~2026-08-05 上。

所以判据是不对称的（理由见 LESSONS 7.2）：

    零结果今天就能定案 —— 一个幅度达不到门槛的杠杆，不需要干净窗口去否定它
    正结果今天不能定案 —— 只能成为假设，必须在 2026-11-03 之后的新窗口上确证

## 跑之前就定下来的三件事

1. **缩池让分**：行业分类只覆盖打分池的 54.3%。即使中性化毫无作用，光是缩到
   1480 只，净 IR 就从 +0.9115 掉到 +0.5957（验证 4.6 → 10.8 年），让分 −0.3158。
   **所以 V1/V3 的对照组必须是同一个 1480 只池子上的 raw。**
2. **经济门槛** `DELTA_IC_MEANINGFUL = +0.0599`：从资金前沿反推，低于它即使统计
   显著也不改变「15 万验不出来」。显著但幅度不够 = NULL，这一条是故意的。
3. **可测下限**：510 天 / 块长 20 = 25.5 个独立块。配对相关 0.90 时 MDE +0.034，
   0.95 时 +0.024，都在门槛之下；配对相关 0 时 MDE +0.076，超过门槛。
   **实测 MDE 必须报告**，超过门槛就判 UNDERPOWERED，不许声称零结果。

用法:
    py -3.12 -m quant_orchestrator.research.neutralize
"""
from __future__ import annotations

import argparse
import collections
import json
from pathlib import Path

import numpy as np
import pandas as pd

from ..log import get_logger
from ..paper import fees
from . import alpha_model as am
from . import capital_frontier as cf
from . import horizon_sweep as hs
from .forward_test import block_bootstrap_ci

logger = get_logger(__name__)

ROOT = Path(__file__).resolve().parents[2]
# 打分来源必须和声明的 h 一致。pred_market.pkl 是 h=1 的模型（IC 曲线对不上
# horizon_sweep.json，池子口径已实测排除），用它就不是本检验 ——
# 见 prereg 的 2026-11-02 19:30 修正条二。
PRED = ROOT / "data" / "alpha_model" / "pred_market_h20.pkl"
PRED_H1 = ROOT / "data" / "alpha_model" / "pred_market.pkl"   # 作废，仅留作对照
SECTOR_MAP = ROOT / "data" / "sector_map.json"
MV_DIR = ROOT / "data" / "fundamental" / "总市值"
QLIB_V3 = Path("C:/Users/Administrator/.qlib/qlib_data/cn_data_v3")

# ─── 预先声明，冻结。改任何一项都必须同时改 tests/test_neutralization.py ───
HORIZON = 20                      # 标签周期（资金前沿里 15 万的最优档）
TOPN = 40                         # 15 万的一手约束上限，不是 50
REBAL_EVERY = 20
CAPITAL = 150_000
BLOCK = 20                        # 块自助法块长 = 标签周期
N_BOOT = 10_000
VARIANTS = ("V1_行业", "V2_规模", "V3_行业+规模")
N_VARIANTS = 3
ALPHA = 0.05
BONFERRONI = ALPHA / N_VARIANTS   # 0.0166667
DELTA_IC_MEANINGFUL = 0.0599      # 经济门槛：3 年内可验证所需的 ΔRankIC
Z_BONF = 2.394                    # 双边 alpha=0.0167
Z_POWER = 0.842                   # 功效 80%
MIN_GROUP = 5                     # 不足 5 只的行业并入「其它行业」
OTHER = "其它行业"
NON_INDUSTRY = ("次新股", "开发区")   # 时变标签，不是行业 —— 必须并掉
SIZE_WINDOW = 20                  # 规模轴：20 日平均成交额
MIN_NAMES_PER_DAY = 100           # 当日有效样本不足就丢弃该日（不算 0）
WINDOW = ("2024-07-01", "2026-08-05")
# ──────────────────────────────────────────────────────────────────────────


# --------------------------------------------------------------------------- #
# 轴
# --------------------------------------------------------------------------- #
def load_industry(names: list[str]) -> tuple[dict[str, str], dict]:
    """行业轴。返回 (name -> 组, 诊断)。

    三件必须做的事，少一件判据就失效：
      · 「次新股」「开发区」不是行业，是时变标签 —— 并入「其它行业」
      · 不足 MIN_GROUP 只的桶并掉 —— 单成员哑变量会把那只票的残差强制归零
      · 报告覆盖率和缺口构成 —— 缺口不是随机的（系统性漏创业板/科创板）
    """
    raw = json.loads(SECTOR_MAP.read_text("utf-8"))
    hit = {n: raw[n[2:]] for n in names if n[2:] in raw}

    cnt = collections.Counter(hit.values())
    merged = {g for g in cnt if g in NON_INDUSTRY or cnt[g] < MIN_GROUP}
    groups = {n: (OTHER if g in merged else g) for n, g in hit.items()}

    miss = [n for n in names if n not in groups]
    diag = {
        "覆盖": len(groups), "总数": len(names),
        "覆盖率": len(groups) / max(len(names), 1),
        "原始桶数": len(cnt), "并掉的桶": sorted(merged),
        "并入其它行业的只数": sum(cnt[g] for g in merged),
        "最终组数": len(set(groups.values())),
        "缺口代码段": collections.Counter(n[:4] for n in miss).most_common(6),
    }
    return groups, diag


def size_axis(close: pd.DataFrame, volume: pd.DataFrame) -> pd.DataFrame:
    """规模轴 = log(信号日及之前 SIZE_WINDOW 日平均成交额)。

    **这是流动性-规模复合，不是市值。** 真实总市值只覆盖 22.4%，用它会把池子砍到
    四分之一，等于把「缩池」和「中性化」混成一件事。相关性在 `validate_size_proxy`
    里实测报告（预先声明里用 CSV 量到 Spearman 0.64~0.78）。

    `min_periods` 取满窗：不足 20 日的直接留 NaN，不许用更短的窗口凑一个值出来。
    """
    amt = (close * volume).replace(0.0, np.nan)
    ma = amt.rolling(SIZE_WINDOW, min_periods=SIZE_WINDOW).mean()
    return np.log(ma.where(ma > 0))


def validate_size_proxy(size: pd.DataFrame, dates: list[pd.Timestamp]) -> list[dict]:
    """把代理轴和真实总市值对一遍 —— 描述性，不参与判据。"""
    if not MV_DIR.exists():
        return []
    mv: dict[str, pd.Series] = {}
    for f in MV_DIR.glob("*.pkl"):
        try:
            s = pd.read_pickle(f)
            s.index = pd.to_datetime(s.index)
            mv[f.stem] = s.sort_index()
        except Exception:
            continue
    out = []
    for d in dates:
        if d not in size.index:
            continue
        x = size.loc[d].dropna()
        ys = {}
        for n in x.index:
            s = mv.get(n[2:])
            if s is None:
                continue
            past = s[s.index <= d]
            if past.empty or (d - past.index[-1]).days > 90:
                continue
            v = float(past.iloc[-1])
            if v > 0:
                ys[n] = np.log(v)
        Y = pd.Series(ys, dtype="float64")
        common = x.index.intersection(Y.index)
        if len(common) < 50:
            continue
        out.append({"日期": str(d.date()), "n": len(common),
                    "Spearman": float(x[common].corr(Y[common], method="spearman")),
                    "Pearson": float(x[common].corr(Y[common]))})
    return out


# --------------------------------------------------------------------------- #
# 中性化
# --------------------------------------------------------------------------- #
def neutralize_day(s: pd.Series, groups: dict[str, str] | None,
                   size: pd.Series | None) -> pd.Series:
    """逐日把打分对 [行业哑变量, log规模] 回归，取残差。

    只在**两个轴都齐备**的票上做。缺一个轴就把那只票排除，而不是填 0 ——
    填 0 会把「没有分类」伪装成「属于基准组」（LESSONS 1.5 的形状）。
    """
    s = s.dropna()
    if s.empty:
        return s

    idx = s.index
    if groups is not None:
        idx = idx.intersection([n for n in idx if n in groups])
    if size is not None:
        idx = idx.intersection(size.dropna().index)
    s = s.loc[idx]
    if len(s) < MIN_NAMES_PER_DAY:
        return pd.Series(dtype="float64")

    cols = []
    if groups is not None:
        g = pd.Series({n: groups[n] for n in s.index})
        D = pd.get_dummies(g, dtype=float)
        # 组内只有 1 只的哑变量会把残差强制归零 —— 这类票整只排除
        keep = D.columns[D.sum() >= 2]
        D = D[keep]
        ok = D.sum(axis=1) > 0
        s, D = s[ok], D[ok]
        if len(s) < MIN_NAMES_PER_DAY:
            return pd.Series(dtype="float64")
        cols.append(D.to_numpy())
    if size is not None:
        z = size.loc[s.index].to_numpy().reshape(-1, 1)
        cols.append(z)
    if groups is None:
        cols.append(np.ones((len(s), 1)))      # 纯规模中性时需要截距

    X = np.hstack(cols)
    y = s.to_numpy()
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    return pd.Series(y - X @ beta, index=s.index, dtype="float64")


def neutralize_panel(S: pd.DataFrame, groups: dict[str, str] | None,
                     size: pd.DataFrame | None) -> pd.DataFrame:
    rows = {}
    for d in S.index:
        sz = size.loc[d] if size is not None and d in size.index else None
        if size is not None and sz is None:
            continue
        r = neutralize_day(S.loc[d], groups, sz)
        if not r.empty:
            rows[d] = r
    return pd.DataFrame(rows).T.sort_index() if rows else pd.DataFrame()


# --------------------------------------------------------------------------- #
# 配对 IC
# --------------------------------------------------------------------------- #
def paired_rank_ic(S_raw: pd.DataFrame, S_neu: pd.DataFrame,
                   C: pd.DataFrame) -> tuple[pd.Series, pd.Series, int]:
    """逐日 RankIC(raw) 与 RankIC(中性)，**限定在同一批票、同一批日子上**。

    对照组必须是同池 raw，否则缩池的代价会被错记到中性化头上（预先声明第 1 条）。

    标签必须和项目冻结的那个逐字一致（`am.label_expr(20)`）：

        Ref($close,-21)/Ref($close,-1) - 1   ->   C[t+1+h] / C[t+1] - 1

    即 **t 日收盘出信号、t+1 日收盘买入、t+1+h 日收盘卖出**。
    第一版我写成 `C[t+h]/C[t]-1`，那是在信号日收盘买入 —— 既和冻结配置不一致，
    **本身还是个未来函数**。实测它把 IC 从 +0.0989 压到 +0.058，所以不是"更好看"，
    只是错。修正记录见 prereg 的 2026-11-02 19:05 条。
    """
    dates = [d for d in S_neu.index if d in C.index and d in S_raw.index]
    ic_r, ic_n = {}, {}
    dropped = 0
    all_dates = [d for d in S_raw.index if d in C.index]
    pos = {d: i for i, d in enumerate(all_dates)}
    # 有打分但 qlib 里没有行情的票（退市/长停）—— 丢弃并计数，不许静默填值
    priced = C.columns
    for d in dates:
        i = pos.get(d)
        if i is None or i + 1 + HORIZON >= len(all_dates):
            dropped += 1
            continue
        buy, sell = all_dates[i + 1], all_dates[i + 1 + HORIZON]
        fwd = C.loc[sell] / C.loc[buy] - 1.0
        names = S_neu.loc[d].dropna().index.intersection(priced)
        if len(names) < MIN_NAMES_PER_DAY:
            dropped += 1
            continue
        pair = pd.concat([S_raw.loc[d, names], S_neu.loc[d, names], fwd[names]],
                         axis=1, keys=["r", "n", "f"]).dropna()
        if len(pair) < MIN_NAMES_PER_DAY:
            dropped += 1
            continue
        ic_r[d] = pair["r"].corr(pair["f"], method="spearman")
        ic_n[d] = pair["n"].corr(pair["f"], method="spearman")
    return (pd.Series(ic_r, dtype="float64").sort_index(),
            pd.Series(ic_n, dtype="float64").sort_index(), dropped)


def realized_mde(diff: pd.Series, block: int = BLOCK) -> dict:
    """实测可测下限。**超过经济门槛就判 UNDERPOWERED，不许声称零结果。**"""
    v = diff.dropna()
    n_eff = len(v) / block
    se = float(v.std(ddof=1) / np.sqrt(n_eff)) if n_eff > 1 else float("nan")
    return {"有效块数": n_eff, "配对std": float(v.std(ddof=1)),
            "SE": se, "MDE": (Z_BONF + Z_POWER) * se}


def bootstrap_p(diff: pd.Series, block: int = BLOCK, n: int = N_BOOT,
                seed: int = 20261102) -> float:
    """块自助法双边 p：均值的自助分布有多大比例落在 0 的另一侧。"""
    v = diff.dropna().to_numpy()
    if len(v) < block * 2:
        return float("nan")
    starts = np.arange(len(v) - block + 1)
    k = int(np.ceil(len(v) / block))
    rng = np.random.default_rng(seed)
    means = np.empty(n)
    for i in range(n):
        idx = rng.choice(starts, size=k, replace=True)
        means[i] = np.concatenate([v[s:s + block] for s in idx])[:len(v)].mean()
    share = float((means <= 0).mean()) if v.mean() > 0 else float((means >= 0).mean())
    return min(1.0, 2.0 * share)


# --------------------------------------------------------------------------- #
# 判据（唯一一条决策规则，冻结）
# --------------------------------------------------------------------------- #
def verdict(results: list[dict]) -> tuple[str, list[str]]:
    """① UNDERPOWERED ② NULL ③ PROMISING —— 按预先声明的顺序判。"""
    notes = []
    mdes = [r["MDE"] for r in results if np.isfinite(r.get("MDE", np.nan))]
    if not mdes:
        return "UNDERPOWERED", ["没有任何变体产出有效的配对序列"]
    worst = max(mdes)
    if worst > DELTA_IC_MEANINGFUL:
        return "UNDERPOWERED", [
            f"实测最差 MDE {worst:+.4f} > 经济门槛 {DELTA_IC_MEANINGFUL:+.4f}；"
            f"这个检验看不见值得做的幅度，**不许声称零结果**"]

    promising = [r for r in results
                 if r["ΔIC"] >= DELTA_IC_MEANINGFUL
                 and np.isfinite(r["CI下界"]) and r["CI下界"] > 0
                 and np.isfinite(r["p"]) and r["p"] < BONFERRONI]
    if promising:
        notes.append(f"{len(promising)} 个变体落入 ③：" +
                     "、".join(r["变体"] for r in promising))
        if len(promising) > 1:
            notes.append("多个变体入选 —— 挑选行为本身会使后续确证的门槛再乘一次 "
                         "Bonferroni")
        notes.append("这是**假设**，不是结论。必须在 2026-11-03 之后积累出的新窗口上"
                     "重新预先声明并确证。不授权任何仓位。")
        return "PROMISING", notes

    best = max(results, key=lambda r: r["ΔIC"])
    notes.append(f"最好的是 {best['变体']}，ΔRankIC {best['ΔIC']:+.4f} "
                 f"< 门槛 {DELTA_IC_MEANINGFUL:+.4f}")
    sig = [r for r in results if np.isfinite(r["p"]) and r["p"] < BONFERRONI]
    if sig:
        notes.append("注意：" + "、".join(r["变体"] for r in sig) +
                     " 统计显著但幅度不够 —— 按预先声明仍判 NULL（这一条是故意的）")
    notes.append("中性化达不到让 15 万在 3 年内可验证的幅度。这条杠杆用掉了。")
    return "NULL", notes


# --------------------------------------------------------------------------- #
def run(qlib_dir: Path, pred_path: Path | None = None) -> dict:
    from qlib.data import D

    pred = pd.read_pickle(pred_path or PRED)
    if isinstance(pred, pd.DataFrame):
        pred = pred.iloc[:, 0]
    S = pred.unstack(level="instrument").sort_index()
    S = S.loc[WINDOW[0]:WINDOW[1]]
    names = sorted(S.columns)
    print(f"打分 {S.shape[0]} 天 × {S.shape[1]} 只 | 窗口 "
          f"{S.index.min().date()} ~ {S.index.max().date()}")

    groups, gdiag = load_industry(names)
    print(f"\n行业轴：覆盖 {gdiag['覆盖']}/{gdiag['总数']} = {gdiag['覆盖率']:.1%}"
          f" | 原始 {gdiag['原始桶数']} 桶 -> 最终 {gdiag['最终组数']} 组")
    print(f"  并掉 {len(gdiag['并掉的桶'])} 个桶（{gdiag['并入其它行业的只数']} 只）："
          f"{gdiag['并掉的桶']}")
    print(f"  缺口构成：{gdiag['缺口代码段']}")

    # 多取 HORIZON 天，否则窗口末尾的标签全被丢掉
    hi = (pd.Timestamp(WINDOW[1]) + pd.Timedelta(days=int(HORIZON * 2.2))
          ).strftime("%Y-%m-%d")
    px = D.features(names, ["$close", "$volume"], start_time=WINDOW[0], end_time=hi)
    C = px["$close"].unstack(level="instrument").sort_index()
    V = px["$volume"].unstack(level="instrument").sort_index()
    size = size_axis(C, V)
    print(f"\n规模轴：{size.notna().sum(axis=1).median():.0f} 只/日（中位），"
          f"覆盖率 {size.notna().sum(axis=1).median()/len(names):.1%}")
    vd = validate_size_proxy(size, [pd.Timestamp(d) for d in
                                    ("2024-09-30", "2025-03-31", "2025-09-30",
                                     "2026-03-31", "2026-07-31")])
    for r in vd:
        print(f"  vs 真实 log 总市值 {r['日期']} n={r['n']:4d} "
              f"Spearman {r['Spearman']:+.3f} Pearson {r['Pearson']:+.3f}")

    specs = {"V1_行业": (groups, None),
             "V2_规模": (None, size),
             "V3_行业+规模": (groups, size)}
    results = []
    for v in VARIANTS:
        g, z = specs[v]
        print(f"\n── {v} …", flush=True)
        S_neu = neutralize_panel(S, g, z)
        if S_neu.empty:
            results.append({"变体": v, "ΔIC": np.nan, "MDE": np.nan,
                            "p": np.nan, "CI下界": np.nan, "CI上界": np.nan,
                            "error": "中性化后没有有效数据"})
            continue
        ic_r, ic_n, dropped = paired_rank_ic(S, S_neu, C)
        diff = (ic_n - ic_r).dropna()
        lo, up = block_bootstrap_ci(diff, block=BLOCK, n=N_BOOT)
        m = realized_mde(diff)
        rec = {"变体": v, "IC天数": len(diff), "丢弃": dropped,
               "同池raw_IC": float(ic_r.mean()), "中性_IC": float(ic_n.mean()),
               "ΔIC": float(diff.mean()), "CI下界": lo, "CI上界": up,
               "p": bootstrap_p(diff, block=BLOCK, n=N_BOOT),
               "配对相关": float(ic_r.corr(ic_n)), **m,
               "日均票数": float(S_neu.notna().sum(axis=1).mean())}
        results.append(rec)
        print(f"   同池raw IC {rec['同池raw_IC']:+.4f}  中性 IC {rec['中性_IC']:+.4f}"
              f"  ΔIC {rec['ΔIC']:+.4f}  配对相关 {rec['配对相关']:.3f}"
              f"  MDE {rec['MDE']:+.4f}", flush=True)

    v, notes = verdict(results)
    return {"results": results, "verdict": v, "notes": notes,
            "industry_diag": gdiag, "size_validation": vd}


def main() -> int:
    ap = argparse.ArgumentParser(description="行业/规模中性化检验")
    ap.add_argument("--qlib-dir", type=Path, default=QLIB_V3)
    ap.add_argument("--pred", type=Path, default=PRED)
    args = ap.parse_args()
    if not args.pred.exists():
        raise SystemExit(f"打分文件不存在：{args.pred}\n"
                         f"先跑 h=20 的训练（见 prereg 修正条二）")

    print("=" * 100)
    print("行业/规模中性化 —— 预先声明 reports/prereg_neutralization_2026-11-02.md")
    print("**刻画段，不是确证窗口。零结果可定案，正结果只能成为假设。**")
    print("=" * 100)
    print(f"h={HORIZON} TOPN={TOPN} 本金={CAPITAL:,} "
          f"往返成本={fees.round_trip_pct(CAPITAL/TOPN)*100:.3f}% "
          f"块长={BLOCK} Bonferroni={BONFERRONI:.4f} 门槛ΔIC={DELTA_IC_MEANINGFUL:+.4f}")

    am.init_qlib(args.qlib_dir)
    print(f"打分来源 {args.pred.name}")
    out = run(args.qlib_dir, args.pred)

    R = pd.DataFrame(out["results"])
    print("\n" + "=" * 100)
    print("结果（全部报告，不挑最好的）")
    print("=" * 100)
    cols = ["变体", "IC天数", "日均票数", "同池raw_IC", "中性_IC", "ΔIC",
            "CI下界", "CI上界", "p", "配对相关", "MDE"]
    disp = R.reindex(columns=cols).copy()
    for c in ("同池raw_IC", "中性_IC", "ΔIC", "CI下界", "CI上界", "MDE"):
        disp[c] = disp[c].map(lambda x: f"{x:+.4f}" if pd.notna(x) else "-")
    for c in ("p", "配对相关"):
        disp[c] = disp[c].map(lambda x: f"{x:.4f}" if pd.notna(x) else "-")
    disp["日均票数"] = disp["日均票数"].map(lambda x: f"{x:.0f}" if pd.notna(x) else "-")
    print(disp.to_string(index=False))

    print(f"\n裁定：**{out['verdict']}**")
    for n in out["notes"]:
        print(f"  · {n}")

    # 描述性副产品：中性化对净 IR / 验证年数的影响
    M = cf.load_measured()
    r20 = M[M["horizon"] == 20].iloc[0]
    base = cf.best_topn(r20, CAPITAL, cap_names=TOPN)
    print(f"\n副产品（描述，不参与判据）：15 万基线 净IR {base['净IR']:+.4f}"
          f" 验证 {base['需要年数']:.1f} 年")
    for r in out["results"]:
        if not np.isfinite(r.get("ΔIC", np.nan)):
            continue
        rr = r20.copy()
        rr["RankIC"] = float(r20["RankIC"]) + r["ΔIC"]
        b = cf.best_topn(rr, CAPITAL, cap_names=TOPN)
        print(f"  {r['变体']:<14} 若 ΔIC 当真 -> RankIC {rr['RankIC']:+.4f}"
              f" 净IR {b['净IR']:+.4f} 验证 {b['需要年数']:.1f} 年")

    out_path = ROOT / "data" / "alpha_model" / "neutralization_result.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(
        {k: v for k, v in out.items()}, ensure_ascii=False, default=str, indent=2),
        "utf-8")
    print(f"\n已存：{out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
