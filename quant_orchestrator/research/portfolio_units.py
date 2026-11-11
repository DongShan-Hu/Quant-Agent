"""组合构建的量纲修正 + 转换系数诊断。

## 病灶（实测，不是推断）

`portfolio_opt.py` 的目标函数是

    max_w   zᵀw − λ·(wᵀΣw)

`z` 是横截面 z-score（标准差恒为 1），`Σ` 来自 `StructuredCovEstimator`。
两者**不在一个单位制里**：

    输入日收益            标准差 0.0205   方差 4.84e-4      ← 正确
    模型输出 diag(Σ)      均值 4.63                        ← 大了约 1e4 倍
    diag(Σ) / 真实方差    9973.9，变异系数 0.001           ← **是个常数**

9974 ≈ 100²：风险模型内部按**百分数**算收益，输出的协方差在 `百分数²` 单位里，
而权重和打分在小数单位里。差的就是这一个全局标量。

**风险模型本身没问题**，只有尺度错了：模型隐含相关阵与经验相关阵的相关系数
0.909，平均相关 0.1795 vs 0.1794。所以不能扔掉它重写，除以 c 就行。

后果（在一个 20 只顶格 5% 的典型解上实测）：

    收益项 zᵀw = 2.134
    风险项      = 0.935
    λ=10（代码默认）→ 惩罚 9.35，是收益项的 **438%**

优化器实际在做最小方差组合，选股打分只是个 19% 的配角。

## 修法（三步，都不看业绩）

1. **统一量纲**：`Σ_real = Σ_std / c`，`c` 每个快照现测（`measure_scale`），
   不硬编码 10000 —— 估计器有收缩，c 会随窗口微动。
2. **打分转期望收益**（Grinold）：`α_i = IC · σ_i · z_i`。
   这一步让 λ 有经济含义：两边都是「日收益」和「日收益²」。
3. **按组合形态标定 λ**：二分搜到目标事前年化波动。
   **不用业绩标定** —— HANDBOOK 四点五D 的规矩，看业绩就是过拟合，
   而且四折的样本量本来就判不出显著性（λ 扫描的配对 t 只有 1.17）。

## 诊断指标：转换系数 TC

    IR ≈ TC × IC × √breadth

TC = 「想要的持仓」与「实际拿到的持仓」的相关性，在公式里和 IC 地位对等 ——
把 TC 从 0.4 提到 0.8，等价于把 IC 从 0.017 提到 0.034。后者三轮实验没做到，
前者是个工程活。这里把 TC 直接测出来（它是测量，不是统计推断）。

用法:
    py -3.12 -m quant_orchestrator.research.portfolio_units
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from ..log import get_logger

logger = get_logger(__name__)

ROOT = Path(__file__).resolve().parents[2]
TRADING_DAYS = 244

# Grinold 换算里的 IC。它只是给 α 乘一个常数，和 λ 是同一个自由度 ——
# 真正定形态的是 `calibrate_lambda` 的目标波动，这里取一个保守的定值即可。
DEFAULT_IC = 0.02
DEFAULT_TARGET_VOL = 0.20        # 事前年化波动目标


# --------------------------------------------------------------------------- #
# 量纲
# --------------------------------------------------------------------------- #
def diag_sigma(F: np.ndarray, cov_b: np.ndarray, var_u: np.ndarray) -> np.ndarray:
    """Σ 的对角线，不构造 n×n。"""
    return np.einsum("ij,jk,ik->i", F, cov_b, F) + np.asarray(var_u).ravel()


def measure_scale(F: np.ndarray, cov_b: np.ndarray, var_u: np.ndarray,
                  var_emp: np.ndarray) -> float:
    """现测 Σ_std / Σ_real 的全局标量。

    用**中位数**不是均值：个别停牌股的经验方差接近 0，比值会炸。
    实测这个比值的变异系数只有 0.001，所以中位数就是它。
    """
    d = diag_sigma(F, cov_b, var_u)
    var_emp = np.asarray(var_emp, dtype=float).ravel()
    ok = np.isfinite(d) & np.isfinite(var_emp) & (var_emp > 1e-12) & (d > 0)
    if ok.sum() < 20:
        return 1.0
    return float(np.median(d[ok] / var_emp[ok]))


def rescale(cov_b: np.ndarray, var_u: np.ndarray, scale: float
            ) -> tuple[np.ndarray, np.ndarray]:
    """把风险模型除回真实收益方差空间。F 是载荷，不动。"""
    if not np.isfinite(scale) or scale <= 0:
        return cov_b, var_u
    return cov_b / scale, np.asarray(var_u).ravel() / scale


# --------------------------------------------------------------------------- #
# 打分 -> 期望收益
# --------------------------------------------------------------------------- #
def grinold_alpha(z: np.ndarray, sigma_daily: np.ndarray,
                  ic: float = DEFAULT_IC) -> np.ndarray:
    """α_i = IC · σ_i · z_i —— 把无量纲打分变成「日期望超额收益」。

    没有这一步，`zᵀw` 和 `wᵀΣw` 一个是 z-score 一个是收益²，λ 只是个凑出来的
    常数，没有任何经济含义，也没法跨股票池/跨时间复用。
    """
    z = np.asarray(z, dtype=float).ravel()
    sigma_daily = np.asarray(sigma_daily, dtype=float).ravel()
    return ic * sigma_daily * z


# --------------------------------------------------------------------------- #
# 形态
# --------------------------------------------------------------------------- #
def ex_ante_vol(w: np.ndarray, F: np.ndarray, cov_b: np.ndarray,
                var_u: np.ndarray, annualize: bool = True) -> float:
    """事前波动。传进来的风险模型必须已经是真实收益空间的。"""
    w = np.asarray(w, dtype=float).ravel()
    b = F.T @ w
    v = float(b @ cov_b @ b + np.sum(np.asarray(var_u).ravel() * w ** 2))
    v = max(v, 0.0)
    return float(np.sqrt(v * TRADING_DAYS)) if annualize else float(np.sqrt(v))


def effective_n(w: np.ndarray) -> float:
    """有效持仓数 = 1/Σw²（Herfindahl 倒数）。形态指标，和业绩无关。"""
    w = np.asarray(w, dtype=float).ravel()
    s = float(np.sum(w ** 2))
    return 1.0 / s if s > 0 else 0.0


def transfer_coefficient(w_actual: np.ndarray, w_intended: np.ndarray) -> float:
    """TC = 实际持仓与「纯 alpha 最优持仓」的横截面相关。

    两边都先减去等权基准，量的是**主动权重**的相关性 —— 不减的话
    「大家都接近等权」这件事本身就能把相关性拉到很高，看不出信号传导。
    """
    a = np.asarray(w_actual, dtype=float).ravel()
    b = np.asarray(w_intended, dtype=float).ravel()
    if a.size != b.size or a.size < 3:
        return float("nan")
    a = a - a.mean()
    b = b - b.mean()
    if a.std() < 1e-12 or b.std() < 1e-12:
        return float("nan")
    return float(np.corrcoef(a, b)[0, 1])


def alpha_only_weights(alpha: np.ndarray, max_weight: float) -> np.ndarray:
    """λ=0 时的解析解：按 α 降序顶格买满，最后一只补齐到权重和为 1。

    不用求解器 —— 这个问题有闭式解，而且它是 TC 的基准，必须完全确定。
    """
    alpha = np.asarray(alpha, dtype=float).ravel()
    n = alpha.size
    w = np.zeros(n)
    order = np.argsort(-alpha)
    remaining = 1.0
    for i in order:
        if remaining <= 1e-12:
            break
        take = min(max_weight, remaining)
        w[i] = take
        remaining -= take
    return w


def calibrate_lambda(alpha: np.ndarray, F: np.ndarray, cov_b: np.ndarray,
                     var_u: np.ndarray, max_weight: float,
                     target_vol: float = DEFAULT_TARGET_VOL,
                     solve=None, lo: float = 1e-3, hi: float = 1e6,
                     iters: int = 40) -> tuple[float, float]:
    """二分 λ，让事前年化波动落在目标上。返回 (λ, 达到的波动)。

    **按形态标定，不按业绩** —— 这是 HANDBOOK 四点五D 定下的规矩。
    事前波动随 λ 单调下降，所以二分是可靠的；解不出来时按无解处理往高 λ 走。
    """
    if solve is None:
        raise ValueError("需要传入 solve(alpha, lamb) -> w")

    def vol_at(lam: float) -> float:
        w = solve(alpha, lam)
        if w is None:
            return float("inf")
        return ex_ante_vol(w, F, cov_b, var_u)

    v_lo, v_hi = vol_at(lo), vol_at(hi)
    if v_lo <= target_vol:            # 连最激进都低于目标 -> 用最激进的
        return lo, v_lo
    if v_hi >= target_vol:            # 连最保守都高于目标 -> 用最保守的
        return hi, v_hi
    for _ in range(iters):
        mid = float(np.sqrt(lo * hi))          # 几何中点，λ 跨好几个数量级
        if vol_at(mid) > target_vol:
            lo = mid
        else:
            hi = mid
    lam = float(np.sqrt(lo * hi))
    return lam, vol_at(lam)


# --------------------------------------------------------------------------- #
# 诊断 CLI
# --------------------------------------------------------------------------- #
def _solver(F, cov_b, var_u, max_weight):
    """返回 solve(alpha, lamb) -> w，和 portfolio_opt 同构（不含换手约束）。"""
    import cvxpy as cp
    n = F.shape[0]

    def solve(alpha, lamb):
        w = cp.Variable(n, nonneg=True)
        risk = (cp.quad_form(F.T @ w, cp.psd_wrap((cov_b + cov_b.T) / 2))
                + cp.sum(cp.multiply(var_u, cp.square(w))))
        prob = cp.Problem(cp.Maximize(alpha @ w - lamb * risk),
                          [cp.sum(w) == 1, w <= max_weight])
        for s in ("CLARABEL", "OSQP", "SCS"):
            try:
                prob.solve(solver=s)
                if w.value is not None and np.all(np.isfinite(w.value)):
                    return np.clip(np.asarray(w.value).ravel(), 0, max_weight)
            except Exception:
                continue
        return None
    return solve


def main() -> int:
    ap = argparse.ArgumentParser(description="组合构建量纲诊断与修正")
    ap.add_argument("--qlib-dir", default="C:/Users/Administrator/.qlib/qlib_data/cn_data_v3")
    ap.add_argument("--n-stocks", type=int, default=400)
    ap.add_argument("--max-weight", type=float, default=0.05)
    ap.add_argument("--ic", type=float, default=DEFAULT_IC)
    ap.add_argument("--target-vol", type=float, default=DEFAULT_TARGET_VOL)
    ap.add_argument("--dates", type=int, default=6, help="抽查几个再平衡日")
    args = ap.parse_args()

    import qlib
    from qlib.data import D
    from qlib.model.riskmodel import StructuredCovEstimator
    qlib.init(provider_uri=args.qlib_dir, region="cn",
              expression_cache=None, dataset_cache=None, kernels=1)

    inst = [l.split("\t")[0] for l in
            (Path(args.qlib_dir) / "instruments" / "all.txt").read_text("utf-8").splitlines()
            if l.strip()]
    stocks = [s for s in inst
              if not (s.startswith("SH") and s[2:].startswith("000"))
              and not (s.startswith("SZ") and s[2:].startswith("399"))][:args.n_stocks]
    px = D.features(stocks, ["$close"], start_time="2022-01-01", end_time="2026-08-14")
    rets = px["$close"].unstack(level="instrument").sort_index().pct_change(fill_method=None)

    est = StructuredCovEstimator()
    rng = np.random.default_rng(0)
    idx = rets.index
    picks = np.linspace(300, len(idx) - 1, args.dates).astype(int)
    rows = []
    for pos in picks:
        win = rets.iloc[pos - 240:pos].dropna(axis=1, thresh=192).fillna(0.0)
        win = win.clip(win.quantile(0.025), win.quantile(0.975), axis=1)
        if win.shape[1] < 50:
            continue
        F, cov_b, var_u = est.predict(win, is_price=False,
                                      return_decomposed_components=True)
        F, cov_b, var_u = np.asarray(F), np.asarray(cov_b), np.asarray(var_u).ravel()
        var_emp = win.var().values
        sigma = np.sqrt(var_emp)

        c = measure_scale(F, cov_b, var_u, var_emp)
        cov_r, var_r = rescale(cov_b, var_u, c)

        z = rng.normal(size=win.shape[1])
        z = (z - z.mean()) / z.std()
        alpha = grinold_alpha(z, sigma, args.ic)

        solve_old = _solver(F, cov_b, var_u, args.max_weight)       # 未修正
        solve_new = _solver(F, cov_r, var_r, args.max_weight)       # 已修正
        w_intended = alpha_only_weights(alpha, args.max_weight)

        w_old = solve_old(z, 10.0)                                   # 旧：z + λ=10
        lam, vol = calibrate_lambda(alpha, F, cov_r, var_r, args.max_weight,
                                    args.target_vol, solve=solve_new)
        w_new = solve_new(alpha, lam)
        if w_old is None or w_new is None:
            continue

        rows.append({
            "日期": idx[pos].date(), "n": win.shape[1], "尺度c": c,
            "旧_TC": transfer_coefficient(w_old, w_intended),
            "新_TC": transfer_coefficient(w_new, w_intended),
            "旧_有效持仓": effective_n(w_old), "新_有效持仓": effective_n(w_new),
            "旧_事前波动": ex_ante_vol(w_old, F, cov_r, var_r),
            "新_事前波动": vol, "标定λ": lam,
        })
        print(f"  {idx[pos].date()} 完成", flush=True)

    t = pd.DataFrame(rows)
    print("\n" + "=" * 92)
    print("组合构建量纲诊断  （旧 = z打分 + λ=10 + 未修正Σ；新 = Grinold α + 修正Σ + 形态标定λ）")
    print("=" * 92)
    with pd.option_context("display.float_format", lambda v: f"{v:,.4f}"):
        print(t.to_string(index=False))
    print("\n均值：")
    for c_ in ("旧_TC", "新_TC", "旧_有效持仓", "新_有效持仓", "旧_事前波动", "新_事前波动"):
        print(f"  {c_:12} {t[c_].mean():.4f}")
    print(f"\n实测尺度 c 均值 {t['尺度c'].mean():.1f}（理论 100² = 10000）")
    print(f"标定后 λ 中位数 {t['标定λ'].median():.3g}")

    out = ROOT / "data" / "alpha_model" / "portfolio_units_diag.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(t.to_json(orient="records", force_ascii=False, date_format="iso"),
                   "utf-8")
    print(f"\n已存：{out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
