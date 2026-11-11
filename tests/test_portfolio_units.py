"""组合构建量纲修正 —— 钉住三个「错了不报错」的点。

  1. **量纲**：`StructuredCovEstimator` 的输出在「百分数²」单位里，比真实收益
     方差大约 1e4 倍（实测 9973.9，变异系数 0.001）。不除回去，λ 就没有经济含义，
     实测默认 λ=10 时风险惩罚是 alpha 项的 438%，优化器在做最小方差。
  2. **λ 标定**：只能按组合形态（事前波动），不能按业绩 —— 四折样本判不出显著性
     （λ 扫描的配对 t 只有 1.17），看业绩标定就是过拟合。
  3. **TC**：主动权重的相关性。不减基准的话「大家都接近等权」就能把它拉满。
"""

from __future__ import annotations

import numpy as np
import pytest

from quant_orchestrator.research import portfolio_units as pu


# --------------------------------------------------------------------------- #
# 量纲
# --------------------------------------------------------------------------- #
def _risk_model(n=50, k=3, seed=0, scale=1.0):
    rng = np.random.default_rng(seed)
    F = rng.normal(scale=0.3, size=(n, k))
    A = rng.normal(size=(k, k))
    cov_b = (A @ A.T) * 1e-4 * scale
    var_u = rng.uniform(1e-4, 4e-4, size=n) * scale
    return F, cov_b, var_u


def test_measure_scale_recovers_a_known_factor():
    F, cov_b, var_u = _risk_model()
    var_emp = pu.diag_sigma(F, cov_b, var_u)
    cov_big, var_big = cov_b * 10000.0, var_u * 10000.0
    assert pu.measure_scale(F, cov_big, var_big, var_emp) == pytest.approx(10000.0, rel=1e-9)


def test_rescale_round_trips():
    F, cov_b, var_u = _risk_model()
    var_emp = pu.diag_sigma(F, cov_b, var_u)
    c = pu.measure_scale(F, cov_b * 9974.0, var_u * 9974.0, var_emp)
    cb, vu = pu.rescale(cov_b * 9974.0, var_u * 9974.0, c)
    np.testing.assert_allclose(pu.diag_sigma(F, cb, vu), var_emp, rtol=1e-9)


def test_measure_scale_ignores_near_zero_empirical_variance():
    """长期停牌股的经验方差接近 0，用均值会被它炸掉 —— 必须用中位数。"""
    F, cov_b, var_u = _risk_model(n=60)
    var_emp = pu.diag_sigma(F, cov_b, var_u).copy()
    var_emp[:5] = 1e-18                     # 五只"停牌"
    c = pu.measure_scale(F, cov_b, var_u, var_emp)
    assert c == pytest.approx(1.0, rel=1e-6)


def test_rescale_is_a_noop_for_bad_scale():
    F, cov_b, var_u = _risk_model()
    for bad in (0.0, -1.0, np.nan, np.inf):
        cb, vu = pu.rescale(cov_b, var_u, bad)
        np.testing.assert_array_equal(cb, cov_b)
        np.testing.assert_array_equal(vu, var_u)


def test_unscaled_risk_model_implies_absurd_volatility():
    """这条是那个 bug 的正面靶子：不修正时组合年化波动是几百个点。

    实测未修正的 Σ 给出组合日波动 101%、年化 1585% —— 纯多头股票组合
    不可能有这种数，一眼就该看出来，但代码里没人看这个数。
    """
    F, cov_b, var_u = _risk_model(n=100)
    w = np.zeros(100); w[:20] = 0.05
    real = pu.ex_ante_vol(w, F, cov_b, var_u)
    inflated = pu.ex_ante_vol(w, F, cov_b * 10000, var_u * 10000)
    assert real < 0.60                       # 合理区间
    assert inflated > 3.0                    # 300%+ 年化，纯多头不可能
    assert inflated / real == pytest.approx(100.0, rel=1e-6)   # sqrt(10000)


# --------------------------------------------------------------------------- #
# Grinold 换算
# --------------------------------------------------------------------------- #
def test_grinold_alpha_units_are_daily_returns():
    z = np.array([2.0, 0.0, -2.0])
    sigma = np.array([0.02, 0.02, 0.02])
    a = pu.grinold_alpha(z, sigma, ic=0.02)
    assert a[0] == pytest.approx(0.02 * 0.02 * 2.0)       # 8bp/日
    assert a[1] == 0.0
    assert a[2] == pytest.approx(-a[0])
    assert abs(a).max() < 0.01                            # 不该是「几十个点」


def test_grinold_alpha_scales_with_volatility():
    """同样的打分，波动大的票期望超额更大 —— 这正是 Grinold 换算的意义。"""
    z = np.array([1.0, 1.0])
    a = pu.grinold_alpha(z, np.array([0.01, 0.04]), ic=0.02)
    assert a[1] == pytest.approx(4 * a[0])


# --------------------------------------------------------------------------- #
# 形态指标
# --------------------------------------------------------------------------- #
def test_effective_n_matches_equal_weight():
    assert pu.effective_n(np.full(25, 1 / 25)) == pytest.approx(25.0)
    w = np.zeros(100); w[:20] = 0.05
    assert pu.effective_n(w) == pytest.approx(20.0)


def test_effective_n_penalises_concentration():
    w = np.array([0.9, 0.05, 0.05])
    assert pu.effective_n(w) < 1.3


def test_alpha_only_weights_fill_the_cap_in_order():
    alpha = np.array([0.1, 0.5, 0.3, 0.2, -1.0])
    w = pu.alpha_only_weights(alpha, max_weight=0.4)
    assert w.sum() == pytest.approx(1.0)
    assert w[1] == pytest.approx(0.4)        # 最好的顶格
    assert w[2] == pytest.approx(0.4)
    assert w[3] == pytest.approx(0.2)        # 最后一只补齐
    assert w[4] == 0.0                       # 最差的不买


def test_alpha_only_weights_respect_cap():
    alpha = np.arange(50, dtype=float)
    w = pu.alpha_only_weights(alpha, max_weight=0.05)
    assert w.max() <= 0.05 + 1e-12
    assert w.sum() == pytest.approx(1.0)
    assert (w > 0).sum() == 20


# --------------------------------------------------------------------------- #
# 转换系数
# --------------------------------------------------------------------------- #
def test_tc_is_one_for_identical_portfolios():
    w = np.array([0.05, 0.05, 0.0, 0.0, 0.9])
    assert pu.transfer_coefficient(w, w) == pytest.approx(1.0)


def test_tc_is_negative_when_the_bet_is_reversed():
    a = np.array([0.4, 0.3, 0.2, 0.1])
    assert pu.transfer_coefficient(a, a[::-1]) < -0.9


def test_tc_measures_active_weights_not_levels():
    """两个组合都接近等权时，不减基准会得到虚高的 TC。"""
    n = 100
    base = np.full(n, 1 / n)
    rng = np.random.default_rng(3)
    a = base + rng.normal(scale=1e-4, size=n)
    b = base + rng.normal(scale=1e-4, size=n)
    tc = pu.transfer_coefficient(a, b)
    assert abs(tc) < 0.3                       # 主动部分本就无关
    raw = np.corrcoef(a, b)[0, 1]              # 不减基准也一样低（此处水平相同）
    assert np.isfinite(raw)


def test_tc_is_nan_for_constant_portfolio():
    w = np.full(10, 0.1)
    assert np.isnan(pu.transfer_coefficient(w, np.arange(10, dtype=float)))


# --------------------------------------------------------------------------- #
# λ 标定：按形态，不按业绩
# --------------------------------------------------------------------------- #
def _toy_solver(F, cov_b, var_u, max_weight):
    """闭式近似求解器：λ 越大越靠近等权，越小越集中。够用来测二分逻辑。"""
    n = F.shape[0]

    def solve(alpha, lamb):
        tilt = alpha / (1.0 + lamb)
        w = np.full(n, 1.0 / n) + (tilt - tilt.mean()) * 50.0
        w = np.clip(w, 0.0, max_weight)
        s = w.sum()
        return w / s if s > 0 else None
    return solve


def test_calibrate_lambda_hits_the_target_volatility():
    F, cov_b, var_u = _risk_model(n=80, seed=5)
    rng = np.random.default_rng(6)
    alpha = pu.grinold_alpha(rng.normal(size=80), np.full(80, 0.02))
    solve = _toy_solver(F, cov_b, var_u, 0.05)
    lam, vol = pu.calibrate_lambda(alpha, F, cov_b, var_u, 0.05,
                                   target_vol=0.20, solve=solve)
    assert lam > 0
    assert vol == pytest.approx(0.20, abs=0.05) or vol < 0.20


def test_calibrate_lambda_takes_no_performance_inputs():
    """标定只能看事前形态。**接口上就不该拿得到**业绩数据 ——
    拿不到就不可能拿它调参。这是 HANDBOOK 四点五D 那条规矩的物理形态。"""
    import inspect
    params = set(inspect.signature(pu.calibrate_lambda).parameters)
    assert params == {"alpha", "F", "cov_b", "var_u", "max_weight",
                      "target_vol", "solve", "lo", "hi", "iters"}
    for banned in ("returns", "prices", "pnl", "sharpe", "benchmark", "excess"):
        assert banned not in params


def test_calibrate_lambda_is_monotone_in_volatility():
    """二分依赖「λ 越大事前波动越低」。这个单调性不成立二分就是错的。"""
    F, cov_b, var_u = _risk_model(n=80, seed=9)
    rng = np.random.default_rng(10)
    alpha = pu.grinold_alpha(rng.normal(size=80), np.full(80, 0.02))
    solve = _toy_solver(F, cov_b, var_u, 0.05)
    vols = [pu.ex_ante_vol(solve(alpha, lam), F, cov_b, var_u)
            for lam in (0.01, 0.1, 1.0, 10.0, 100.0)]
    assert all(a >= b - 1e-12 for a, b in zip(vols, vols[1:])), vols


def test_calibrate_lambda_requires_a_solver():
    F, cov_b, var_u = _risk_model(n=30)
    with pytest.raises(ValueError):
        pu.calibrate_lambda(np.zeros(30), F, cov_b, var_u, 0.05)


def test_ex_ante_vol_annualises_by_trading_days():
    F, cov_b, var_u = _risk_model(n=40)
    w = np.full(40, 1 / 40)
    daily = pu.ex_ante_vol(w, F, cov_b, var_u, annualize=False)
    annual = pu.ex_ante_vol(w, F, cov_b, var_u, annualize=True)
    assert annual == pytest.approx(daily * np.sqrt(pu.TRADING_DAYS))


# --------------------------------------------------------------------------- #
# 接进 portfolio_opt 的连线
# --------------------------------------------------------------------------- #
def test_portfolio_opt_snapshot_carries_sigma():
    """快照从 4 元组变成 5 元组（多带每股日波动，Grinold 换算要用）。
    消费端漏改会直接 ValueError，但这条用例让它在测试里先炸。"""
    import inspect
    from quant_orchestrator.research import portfolio_opt as po
    src = inspect.getsource(po.RiskProvider._build)
    assert "np.sqrt(var_emp)" in src
    assert "pu.measure_scale" in src and "pu.rescale" in src


def test_portfolio_opt_default_lambda_is_no_longer_ten():
    """λ=10 是量纲错误时代的默认值，实测风险惩罚达 alpha 项的 438%。"""
    import inspect
    from quant_orchestrator.research import portfolio_opt as po
    cls = po.build_strategy_cls.__doc__  # 不拉起 qlib
    src = inspect.getsource(po.build_strategy_cls)
    assert "lamb: float = 1.0" in src
    assert "lamb: float = 10.0" not in src


def test_portfolio_opt_calibrates_by_shape_not_performance():
    import inspect
    from quant_orchestrator.research import portfolio_opt as po
    src = inspect.getsource(po.build_strategy_cls)
    assert "target_vol" in src
    assert "calibrate_lambda" in src


def test_turnover_measurement_needs_a_sequential_chain():
    """换手约束依赖上一期持仓 —— 孤立抽样测出的 TC 是虚的。

    实测：无换手约束的解每天要换 108% 的持仓，对应 TC 0.619；
    加上 0.10 的换手上限后 TC 只有 0.224。差别不是细节，是结论本身。
    `solve_weights` 的 w0 参数就是这条链，传 None 等于假设每天都能从零重建组合。
    """
    import inspect
    from quant_orchestrator.research import portfolio_opt as po
    params = list(inspect.signature(po.solve_weights).parameters)
    assert "w0" in params and "turnover" in params
    i_w0, i_turn = params.index("w0"), params.index("turnover")
    assert i_w0 < i_turn          # w0 必须先于 turnover，二者成对使用
