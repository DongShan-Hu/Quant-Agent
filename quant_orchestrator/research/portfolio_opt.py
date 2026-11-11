"""带约束的组合构建 —— 把打分转成持仓的那一层.

**为什么做这个**：walk-forward 的结果指向一个很具体的问题：
F4 那折 RankIC +0.0209（四折最高），超额却 -8.56%（四折最差）。
信号没坏，坏在 TopkDropout 无约束地买打分前 30 名 —— 那样的持仓会附带
巨大的行业/风格裸敞口，敞口一反向就盖过选股 alpha。

同样的证据还有：单次训练版 RankICIR 3.08，实现超额 IR 只有 1.12。
信号的信息比率没被组合构建接住。

**这里做什么**：把 TopkDropout 换成一个带约束的均值-方差优化：

    max_w   wᵀr − λ·wᵀΣw
    s.t.    Σw = 1,  0 ≤ w ≤ cap,  ‖w − w_prev‖₁ ≤ turnover_limit

Σ 来自 qlib 的 `StructuredCovEstimator`（**统计**风险模型，只吃收益率序列）。
惩罚 wᵀΣw 会自动压低在共同因子上的集中暴露 —— 这正是要修的东西。

**做不到的部分，说在前面**：
  · 数据里没有行业分类和市值，**做不了真正的行业中性**。这里靠统计因子
    间接约束共同风险，不等价于 Barra 那套行业/风格中性。
  · qlib 自带的 `EnhancedIndexingStrategy` 需要数据里有 `$csi300_weight`
    基准成分权重字段，我们没有，历史逐日权重也没有免费源，所以自己写。

用法:
    py -3.12 -m quant_orchestrator.research.portfolio_opt --qlib-dir <数据目录>
    py -3.12 -m quant_orchestrator.research.portfolio_opt --max-weight 0.03 --turnover 0.10
"""

from __future__ import annotations

import argparse
import json
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

from ..log import get_logger
from . import alpha_model as am
from . import portfolio_units as pu
from .walk_forward import FOLDS

logger = get_logger(__name__)


# --------------------------------------------------------------------------- #
# 统计风险模型
# --------------------------------------------------------------------------- #
class RiskProvider:
    """滚动估计统计因子风险模型，按日期缓存。

    每 `refresh_every` 个交易日用**截至前一日**的 `window` 天收益重估一次
    （风险结构变化慢，逐日重估不值那个算力）。窗口只用历史数据，无未来函数。
    """

    def __init__(self, instruments: list[str], start: str, end: str,
                 window: int = 240, refresh_every: int = 5):
        from qlib.data import D

        self.window = window
        self.refresh_every = refresh_every

        # 多取 window*2 个自然日的前置数据，保证第一个再平衡日就有满窗
        pad_start = (pd.Timestamp(start) - pd.Timedelta(days=int(window * 1.8))).strftime("%Y-%m-%d")
        px = D.features(instruments, ["$close"], start_time=pad_start, end_time=end)
        self.prices = px["$close"].unstack(level="instrument").sort_index()
        self.rets = self.prices.pct_change(fill_method=None)
        logger.info("风险模型价格矩阵: %s (日期 × 股票)", self.prices.shape)

        self._snapshots: dict[pd.Timestamp, tuple] = {}
        self._dates: list[pd.Timestamp] = []
        self._build(start, end)

    def _build(self, start: str, end: str) -> None:
        from qlib.model.riskmodel import StructuredCovEstimator

        est = StructuredCovEstimator()
        scale_logged = False
        idx = self.prices.index
        targets = idx[(idx >= pd.Timestamp(start)) & (idx <= pd.Timestamp(end))]
        for i, date in enumerate(targets):
            if i % self.refresh_every:
                continue
            pos = idx.get_loc(date)
            if pos < self.window:
                continue
            # 严格只用 date 之前的数据
            win = self.rets.iloc[pos - self.window:pos]
            win = win.dropna(axis=1, thresh=int(self.window * 0.8))
            if win.shape[1] < 50:
                continue
            win = win.fillna(0.0)
            win = win.clip(win.quantile(0.025), win.quantile(0.975), axis=1)
            try:
                F, cov_b, var_u = est.predict(win, is_price=False, return_decomposed_components=True)
            except Exception as exc:
                logger.warning("%s 风险模型估计失败: %s", date.date(), exc)
                continue
            F = np.asarray(F)
            cov_b = np.asarray(cov_b)
            var_u = np.asarray(var_u).ravel()

            # ⚠️ 量纲修正。`StructuredCovEstimator` 的输出在「百分数²」单位里，
            # 比真实收益方差大约 1e4 倍（实测 9978.9，变异系数 0.001，即
            # 100² 的常数）。不除回去，wᵀΣw 和 zᵀw 就不在一个单位制里，λ 没有
            # 经济含义 —— 实测默认 λ=10 时风险惩罚是 alpha 项的 438%，
            # 优化器实际在做最小方差组合，转换系数只有 0.13。见 portfolio_units.py。
            var_emp = win.var().values
            scale = pu.measure_scale(F, cov_b, var_u, var_emp)
            cov_b, var_u = pu.rescale(cov_b, var_u, scale)
            if scale_logged is False:
                logger.info("风险模型量纲修正: c=%.1f（理论 100²=10000）", scale)
                scale_logged = True

            self._snapshots[date] = (F, cov_b, var_u, list(win.columns),
                                     np.sqrt(var_emp))
            self._dates.append(date)
        logger.info("风险模型快照 %d 个 (%s ~ %s)", len(self._dates),
                    self._dates[0].date() if self._dates else "-",
                    self._dates[-1].date() if self._dates else "-")

    def get(self, date) -> tuple | None:
        """取 <= date 的最近一个快照。"""
        key = self.get_snapshot_date(date)
        return self._snapshots[key] if key is not None else None

    def get_snapshot_date(self, date):
        """该日实际用的是哪个快照 —— λ 标定按快照缓存，不必逐日重标。"""
        date = pd.Timestamp(date)
        prior = [d for d in self._dates if d <= date]
        return prior[-1] if prior else None


# --------------------------------------------------------------------------- #
# 约束优化
# --------------------------------------------------------------------------- #
def _feasible(w, w0, max_weight: float, turnover: float | None, tol: float = 1e-4) -> bool:
    """在解上直接验约束 —— 不信求解器自报的 status。"""
    if w is None or not np.isfinite(w).all():
        return False
    if abs(float(np.sum(w)) - 1.0) > 1e-3:
        return False
    if float(np.max(w)) > max_weight + tol or float(np.min(w)) < -tol:
        return False
    if w0 is not None and turnover is not None:
        if float(np.abs(w - w0).sum()) > turnover + tol:
            return False
    return True


def solve_weights(r: np.ndarray, F: np.ndarray, cov_b: np.ndarray, var_u: np.ndarray,
                  w0: np.ndarray | None, max_weight: float, lamb: float,
                  turnover: float | None) -> np.ndarray | None:
    """带约束的 MVO。失败返回 None，调用方回退。"""
    import cvxpy as cp

    # qlib/估计器返回的形状不统一（(n,) 还是 (n,1)），统一压平，否则 cvxpy 会报
    # "Incompatible dimensions (653,1) (653,1)"
    r = np.asarray(r, dtype=float).ravel()
    var_u = np.asarray(var_u, dtype=float).ravel()
    F = np.asarray(F, dtype=float)
    if F.ndim == 1:
        F = F.reshape(-1, 1)
    cov_b = np.atleast_2d(np.asarray(cov_b, dtype=float))

    n = len(r)
    cov_b = (cov_b + cov_b.T) / 2.0                       # 数值对称化

    def _attempt(use_turnover: bool):
        w = cp.Variable(n, nonneg=True)
        risk = (cp.quad_form(F.T @ w, cp.psd_wrap(cov_b))
                + cp.sum(cp.multiply(var_u, cp.square(w))))
        cons = [cp.sum(w) == 1, w <= max_weight]
        if use_turnover:
            cons.append(cp.norm1(w - w0) <= turnover)
        prob = cp.Problem(cp.Maximize(r @ w - lamb * risk), cons)

        # OSQP 常返回 optimal_inaccurate。先要精确解，拿不到再退而求其次，
        # 并且无论如何都把约束在解上重新夹一遍 —— 不精确解可能轻微越界。
        best = None
        for solver in ("CLARABEL", "OSQP", "SCS"):
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    prob.solve(solver=solver)
            except Exception:
                continue
            # ⚠️ 必须看 status。问题不可行时 cvxpy 照样会给 w.value 填一个垃圾迭代值，
            # 只判 "非 None 且有限" 会把不可行解当成有效解接受，放宽逻辑永远不触发。
            if prob.status not in ("optimal", "optimal_inaccurate"):
                continue
            if w.value is None or not np.isfinite(w.value).all():
                continue
            # 光看 status 不够：实测过求解器报 optimal 却返回违反换手约束的解。
            # 直接在解上验一遍约束，验不过就当这个求解器失败。
            if not _feasible(w.value, w0 if use_turnover else None, max_weight, turnover):
                continue
            if prob.status == "optimal":
                return w.value
            if best is None:
                best = w.value          # optimal_inaccurate，留作兜底
        return best

    want_turnover = w0 is not None and turnover is not None
    if want_turnover:
        # 解析预判：w0 中超出单票上限的部分必须挪走，挪走多少就要在别处补多少，
        # 所以 L1 至少是超出量的两倍。冷启动（旧仓集中在少数票上）必然不可行，
        # 与其指望求解器报 infeasible，不如自己先算清楚。
        excess = float(np.maximum(np.asarray(w0, float) - max_weight, 0).sum())
        if 2 * excess > turnover + 1e-9:
            logger.warning("换手约束 %.0f%% 在数学上不可行：起始持仓超出单票上限 %.1f%%，"
                           "L1 至少需要 %.1f%%。本次放宽。",
                           turnover * 100, excess * 100, 2 * excess * 100)
            want_turnover = False

    best = _attempt(want_turnover)
    if best is None and want_turnover:
        # 换手约束经常不可行：起始持仓集中在少数票上（甚至在 universe 之外）时，
        # 任何满足单票上限的解与 w0 的 L1 距离都必然超过上限。这时放宽约束并告警，
        # 而不是整轮拒绝下单 —— 静默失败比放宽危险得多。
        logger.warning("换手约束 %.0f%% 不可行（起始持仓与目标差距过大），本次放宽",
                       turnover * 100)
        best = _attempt(False)
    if best is None:
        return None

    out = np.clip(best, 0.0, max_weight)
    s = out.sum()
    if s <= 1e-9:
        return None
    out = out / s
    # 归一化可能把个别权重顶回上限之上，再夹一轮（迭代很快收敛）
    for _ in range(5):
        if out.max() <= max_weight + 1e-9:
            break
        out = np.clip(out, 0.0, max_weight)
        out = out / out.sum()
    return out


def build_strategy_cls():
    """延迟导入 qlib，避免模块 import 期就拉起 qlib。"""
    from qlib.contrib.strategy.signal_strategy import WeightStrategyBase

    class ConstrainedMVOStrategy(WeightStrategyBase):
        """用带约束的 MVO 替代 TopkDropout。"""

        def __init__(self, *, risk_provider: RiskProvider, max_weight: float = 0.05,
                     lamb: float = 1.0, turnover: float | None = 0.10,
                     use_grinold: bool = True, ic: float = pu.DEFAULT_IC,
                     target_vol: float | None = pu.DEFAULT_TARGET_VOL, **kwargs):
            # λ 默认从 10 改成 1：量纲修正后 λ 才是真正的风险厌恶系数。
            # 但**首选是 target_vol 标定**（按组合形态，不看业绩）——
            # 四折样本判不出显著性（λ 扫描的配对 t 只有 1.17），
            # 拿业绩挑 λ 就是过拟合。见 HANDBOOK 四点五D。
            super().__init__(**kwargs)
            self.rp = risk_provider
            self.max_weight = max_weight
            self.lamb = lamb
            self.turnover = turnover
            self.use_grinold = use_grinold
            self.ic = ic
            self.target_vol = target_vol
            self._lam_cache: dict = {}
            self.n_fallback = 0
            self.n_solved = 0

        def generate_target_weight_position(self, score, current, trade_start_time, trade_end_time):
            # 信号是 DataFrame 时 qlib 会原样传进来，压成 Series 否则下游全是 (n,1)
            if isinstance(score, pd.DataFrame):
                score = score.iloc[:, 0]
            score = pd.Series(score).dropna()

            snap = self.rp.get(trade_start_time)
            if snap is None:
                return self._fallback(score)
            F, cov_b, var_u, risk_univ, sigma = snap
            common = [s for s in risk_univ if s in score.index]
            if len(common) < 50:
                return self._fallback(score)
            pos = [risk_univ.index(s) for s in common]
            F_c, var_c, sig_c = F[pos], var_u[pos], sigma[pos]

            # 打分做横截面标准化
            r = score.reindex(common).values.astype(float)
            r = (r - r.mean()) / (r.std() + 1e-12)

            # Grinold 换算：α_i = IC·σ_i·z_i，把无量纲打分变成「日期望超额收益」。
            # 配合 RiskProvider 里已经修正过量纲的 Σ，λ 才是真正的风险厌恶系数，
            # 而不是一个凑出来的常数。实测转换系数由 0.13 提到 0.56。
            if self.use_grinold:
                r = pu.grinold_alpha(r, sig_c, self.ic)

            cur = current.get_stock_weight_dict(only_stock=False)
            w0 = np.array([cur.get(s, 0.0) for s in common], dtype=float)
            tot = w0.sum()
            w0 = w0 / tot if tot > 1e-9 else None

            lamb = self._lambda_for(trade_start_time, r, F_c, cov_b, var_c)
            w = solve_weights(r, F_c, cov_b, var_c, w0,
                              self.max_weight, lamb, self.turnover)
            if w is None:
                return self._fallback(score)
            self.n_solved += 1
            return {s: float(v) for s, v in zip(common, w) if v > 1e-4}

        def _lambda_for(self, date, alpha, F, cov_b, var_u) -> float:
            """按**事前波动**标定 λ，每个风险快照标一次（缓存复用）。

            标定只看组合形态，拿不到任何业绩数据 —— 接口上就杜绝了用业绩调参。
            `target_vol=None` 时退回固定 λ。
            """
            if not self.target_vol:
                return self.lamb
            key = self.rp.get_snapshot_date(date) if hasattr(self.rp, "get_snapshot_date") else date
            if key in self._lam_cache:
                return self._lam_cache[key]

            def _solve(a, lam):
                return solve_weights(a, F, cov_b, var_u, None,
                                     self.max_weight, lam, None)
            try:
                lam, _ = pu.calibrate_lambda(alpha, F, cov_b, var_u, self.max_weight,
                                             self.target_vol, solve=_solve, iters=12)
            except Exception as exc:
                logger.debug("λ 标定失败，退回 %.3g: %s", self.lamb, exc)
                lam = self.lamb
            self._lam_cache[key] = lam
            return lam

        def _fallback(self, score) -> dict:
            """求解失败时退回等权前 30 名，保证回测能继续（并计数）。"""
            self.n_fallback += 1
            top = score.dropna().nlargest(30)
            return {s: 1.0 / len(top) for s in top.index} if len(top) else {}

    return ConstrainedMVOStrategy


# --------------------------------------------------------------------------- #
# 回测
# --------------------------------------------------------------------------- #
def backtest_with_strategy(strategy, start: str, end: str, account: float = 1_000_000,
                           slippage_map: dict[str, float] | None = None,
                           default_slippage: float = 0.005) -> dict:
    """复用 alpha_model 的净值口径（从 account 反算，已扣费）。

    传 `slippage_map` 时换成逐股分档滑点的撮合器 —— 扩到全市场后，
    统一滑点会把小盘股的成本严重低估，回测赚的是假钱。
    """
    from qlib.contrib.evaluate import backtest_daily, risk_analysis
    from qlib.data import D

    cal = D.calendar(start_time=start, end_time=am.SEGMENTS["test"][1])
    if cal is not None and len(cal) > 10 and end >= str(cal[-5].date()):
        end = str(cal[-5].date())

    if slippage_map:
        ex_kwargs = {"exchange": {
            "class": "TieredSlippageExchange",
            "module_path": "quant_orchestrator.research.exchange",
            "kwargs": {**am.EXCHANGE_KWARGS, "freq": "day",
                       "start_time": start, "end_time": end,
                       "slippage_map": slippage_map,
                       "default_slippage": default_slippage},
        }}
    else:
        ex_kwargs = am.EXCHANGE_KWARGS

    report, _ = backtest_daily(
        start_time=start, end_time=end, strategy=strategy, account=account,
        benchmark=am.BENCHMARK, exchange_kwargs=ex_kwargs,
    )
    if report is None or report.empty:
        return {"error": "backtest returned nothing"}

    acc = report["account"].dropna()
    ret = (acc / acc.shift(1) - 1).dropna()
    bench = report["bench"].reindex(ret.index).dropna()
    excess = (ret - bench).dropna() if len(bench) else ret

    def _flat(res) -> dict:
        col = res.iloc[:, 0] if isinstance(res, pd.DataFrame) else res
        return {k: float(col.get(k, np.nan)) for k in
                ("annualized_return", "information_ratio", "max_drawdown")}

    a = _flat(risk_analysis(ret, freq="day", mode="product"))
    e = _flat(risk_analysis(excess, freq="day", mode="product"))
    return {
        "cum_return": round(float((1 + ret).prod() - 1), 4),
        "annual_return": round(a["annualized_return"], 4),
        "sharpe": round(a["information_ratio"], 3),
        "max_drawdown": round(a["max_drawdown"], 4),
        "excess_annual_return": round(e["annualized_return"], 4),
        "excess_ir": round(e["information_ratio"], 3),
        "bench_cum_return": round(float((1 + bench).prod() - 1), 4) if len(bench) else None,
        "avg_daily_turnover": round(float(report["turnover"].mean()), 4) if "turnover" in report else None,
        "trading_days": int(len(ret)),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="带约束的组合构建 vs TopkDropout")
    ap.add_argument("--qlib-dir", type=Path, default=am.DEFAULT_QLIB_DIR)
    ap.add_argument("--pred", type=Path, default=am.ARTIFACT_DIR / "pred_walk_forward.pkl")
    ap.add_argument("--max-weight", type=float, default=0.05, help="单票权重上限")
    ap.add_argument("--lamb", type=float, default=1.0,
                    help="风险厌恶系数（仅在 --target-vol 关闭时生效）")
    ap.add_argument("--target-vol", type=float, default=0.20,
                    help="事前年化波动目标，λ 按它标定。设 0 关闭，退回固定 λ。"
                         "按形态标定而非按业绩，见 HANDBOOK 四点五D")
    ap.add_argument("--ic", type=float, default=0.02,
                    help="Grinold 换算用的 IC：α=IC·σ·z")
    ap.add_argument("--legacy-units", action="store_true",
                    help="复现修正前的行为（z 打分 + 未做 Grinold 换算），只用于对照")
    ap.add_argument("--turnover", type=float, default=0.10, help="每日 L1 换手上限")
    ap.add_argument("--min-bars", type=int, default=500, help="历史长度门槛，保证与预测同池")
    ap.add_argument("--out", type=Path, default=am.ARTIFACT_DIR / "portfolio_opt.json")
    args = ap.parse_args()

    if not args.pred.exists():
        raise SystemExit(f"找不到 {args.pred}，先跑 walk_forward")

    am.init_qlib(args.qlib_dir)
    # 数据更新后多出的新成分股只有几十根K线，且预测里没有它们。
    # 用 min_bars 滤回和产出预测时相同的 653 只，否则和之前的结果不可比。
    instruments = am.stock_universe(args.qlib_dir, min_bars=args.min_bars)
    pred = pd.read_pickle(args.pred)
    logger.info("载入 walk-forward 预测 %d 行", len(pred))

    test_start, test_end = FOLDS[0][5], FOLDS[-1][6]
    rp = RiskProvider(instruments, test_start, test_end)
    StrategyCls = build_strategy_cls()

    from . import universe as un

    rows = []
    for name, *_, te_s, te_e in FOLDS:
        # 滑点表用**测试期开始前**的成交额算，测试段数据不参与 -> 无未来函数
        amt = un.trailing_amount(args.qlib_dir, instruments, te_s, te_s)
        smap = un.slippage_map(amt.iloc[-1]) if not amt.empty else {}
        if smap:
            import collections as _c
            logger.info("[%s] 滑点分档: %s", name, dict(sorted(_c.Counter(smap.values()).items())))
        sub = pred[(pred.index.get_level_values("datetime") >= te_s)
                   & (pred.index.get_level_values("datetime") <= te_e)]
        if sub.empty:
            continue
        strat = StrategyCls(signal=sub, risk_provider=rp, max_weight=args.max_weight,
                            lamb=args.lamb, turnover=args.turnover,
                            use_grinold=not args.legacy_units, ic=args.ic,
                            target_vol=(args.target_vol or None))
        bt = backtest_with_strategy(strat, te_s, te_e, slippage_map=smap)
        bt["折"] = name
        bt["区间"] = f"{te_s[2:]}~{te_e[2:]}"
        bt["求解/回退"] = f"{strat.n_solved}/{strat.n_fallback}"
        rows.append(bt)
        logger.info("[%s] 超额年化 %s  (求解 %d 回退 %d)",
                    name, bt.get("excess_annual_return"), strat.n_solved, strat.n_fallback)

    strat_all = StrategyCls(signal=pred, risk_provider=rp, max_weight=args.max_weight,
                            lamb=args.lamb, turnover=args.turnover,
                            use_grinold=not args.legacy_units, ic=args.ic,
                            target_vol=(args.target_vol or None))
    overall = backtest_with_strategy(strat_all, test_start, test_end, slippage_map=smap)

    # ------------- 对照 TopkDropout（同一份预测） ------------- #
    base_rows = []
    for name, *_, te_s, te_e in FOLDS:
        sub = pred[(pred.index.get_level_values("datetime") >= te_s)
                   & (pred.index.get_level_values("datetime") <= te_e)]
        if sub.empty:
            continue
        b = am.run_backtest(sub, 30, 3, start=te_s, end=te_e)
        b["折"] = name
        base_rows.append(b)
    base_overall = am.run_backtest(pred, 30, 3, start=test_start, end=test_end)

    # ------------- report ------------- #
    print("\n" + "=" * 96)
    print(f"组合构建对比  单票上限 {args.max_weight:.0%}  风险厌恶 λ={args.lamb}  "
          f"日换手上限 {args.turnover:.0%}")
    print("=" * 96)
    hdr = f"{'折':<5}{'区间':<16}{'累计':>10}{'年化':>10}{'夏普':>8}{'最大回撤':>11}{'超额年化':>11}{'超额IR':>9}{'换手':>9}"
    for title, rs, ov in (("TopkDropout(30只,无约束)", base_rows, base_overall),
                          ("约束优化 MVO", rows, overall)):
        print(f"\n【{title}】")
        print(hdr)
        for r in rs:
            print(f"{r['折']:<5}{r.get('区间',''):<16}{r['cum_return']:>+10.2%}{r['annual_return']:>+10.2%}"
                  f"{r['sharpe']:>8.2f}{r['max_drawdown']:>+11.2%}{r['excess_annual_return']:>+11.2%}"
                  f"{r['excess_ir']:>9.2f}{(r.get('avg_daily_turnover') or 0):>9.2%}")
        print(f"{'全区间':<5}{'':<16}{ov['cum_return']:>+10.2%}{ov['annual_return']:>+10.2%}"
              f"{ov['sharpe']:>8.2f}{ov['max_drawdown']:>+11.2%}{ov['excess_annual_return']:>+11.2%}"
              f"{ov['excess_ir']:>9.2f}{(ov.get('avg_daily_turnover') or 0):>9.2%}")

    # ------------- 判定 ------------- #
    print("\n【判定标准（事前立的，不改）】")
    f4_new = next((r for r in rows if r["折"] == "F4"), None)
    f4_old = next((r for r in base_rows if r["折"] == "F4"), None)
    if f4_new and f4_old:
        ok1 = f4_new["excess_annual_return"] > f4_old["excess_annual_return"]
        print(f"  1. F4 超额由负转正或显著收敛: {f4_old['excess_annual_return']:+.2%} → "
              f"{f4_new['excess_annual_return']:+.2%}  "
              f"{'✅ 改善' if ok1 else '❌ 未改善'}"
              f"{' (已转正)' if f4_new['excess_annual_return'] > 0 else ''}")
    d_new = np.std([r["excess_annual_return"] for r in rows]) if rows else float("nan")
    d_old = np.std([r["excess_annual_return"] for r in base_rows]) if base_rows else float("nan")
    print(f"  2. 各折超额离散度下降: 标准差 {d_old:.2%} → {d_new:.2%}  "
          f"{'✅ 下降' if d_new < d_old else '❌ 未下降'}")
    print(f"  3. 全区间超额年化: {base_overall['excess_annual_return']:+.2%} → "
          f"{overall['excess_annual_return']:+.2%}   "
          f"超额IR {base_overall['excess_ir']:.2f} → {overall['excess_ir']:.2f}")
    print()

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps({
        "params": {"max_weight": args.max_weight, "lamb": args.lamb, "turnover": args.turnover},
        "constrained": {"folds": rows, "overall": overall},
        "baseline_topk": {"folds": [{k: v for k, v in r.items() if k != "equity_curve"} for r in base_rows],
                          "overall": {k: v for k, v in base_overall.items() if k != "equity_curve"}},
    }, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(f"已存: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
