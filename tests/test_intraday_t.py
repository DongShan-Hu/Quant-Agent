"""做T机械规则检验 —— 冻结预先声明，钉住规则语义和统计口径。

最容易出错、且**方向危险**的一条：同一天跨股票的交易高度相关，
用逐笔朴素 t 检验会把 n 虚报成几千，p 值假到没边、格子全"显著"。
主检验必须按交易日聚合。
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from quant_orchestrator.research import intraday_t as it


# --------------------------------------------------------------------------- #
# 预先声明冻结
# --------------------------------------------------------------------------- #
def test_preregistration_is_frozen():
    assert it.THETA_GRID == (0.005, 0.010, 0.015)
    assert it.DELTA_GRID == (0.003, 0.005)
    assert it.DIRECTIONS == ("均值回归", "趋势")
    assert it.N_CONFIRMATORY == 12
    assert it.BONFERRONI == pytest.approx(0.05 / 12)
    assert it.MIN_TRADES == 200
    assert it.NOTIONAL == 20_000.0


def test_grid_size_matches_declared_test_count():
    """格子数和检验数必须一致 —— 偷偷多扫一个 θ 就等于没做校正。"""
    assert len(it.THETA_GRID) * len(it.DELTA_GRID) * len(it.DIRECTIONS) == it.N_CONFIRMATORY


# --------------------------------------------------------------------------- #
# 成本
# --------------------------------------------------------------------------- #
def test_cost_is_real_not_nominal():
    """2 万元单笔：佣金5元×2（最低佣金档）+ 印花税 0.05% = 0.10%。"""
    c = it.round_trip_cost_pct(20_000, slippage=0.0)
    assert c == pytest.approx((5 + 5 + 20_000 * 0.0005) / 20_000)
    assert c == pytest.approx(0.0010, abs=1e-6)


def test_cost_rises_with_slippage():
    assert it.round_trip_cost_pct(20_000, 0.001) == pytest.approx(
        it.round_trip_cost_pct(20_000, 0.0) + 0.002)


def test_small_notional_is_dominated_by_min_commission():
    """2000 元一笔时，5 元最低佣金把成本推到 0.5%+ —— 做T必然亏。"""
    assert it.round_trip_cost_pct(2_000) > 0.005


# --------------------------------------------------------------------------- #
# 规则语义
# --------------------------------------------------------------------------- #
def _bars(closes, open_px=None):
    n = len(closes)
    o = open_px if open_px is not None else closes[0]
    return pd.DataFrame({
        "datetime": pd.date_range("2026-06-01 09:35", periods=n, freq="5min"),
        "open": [o] + list(closes[:-1]), "high": closes, "low": closes,
        "close": closes, "volume": [1000.0] * n,
    })


def test_reversion_sells_into_strength():
    """涨过阈值 → 均值回归方向应当**卖出**（做空腿），回落时获利。"""
    px = [10.0, 10.0, 10.2, 10.05, 10.0]          # +2% 后回落
    r = it.replay_day(_bars(px, 10.0), theta=0.01, delta=0.003, reversion=True)
    assert r is not None
    assert r[0] > 0                                # 卖高买低 -> 正收益


def test_trend_buys_into_strength():
    """同一段行情，趋势方向是买入，结果必须反号。"""
    px = [10.0, 10.0, 10.2, 10.05, 10.0]
    rev = it.replay_day(_bars(px, 10.0), 0.01, 0.003, reversion=True)
    tre = it.replay_day(_bars(px, 10.0), 0.01, 0.003, reversion=False)
    assert rev is not None and tre is not None
    assert rev[0] == pytest.approx(-tre[0])


def test_no_trade_when_threshold_never_hit():
    px = [10.0, 10.02, 10.01, 10.03, 10.0]        # 最大偏离 0.3% < 1%
    assert it.replay_day(_bars(px, 10.0), 0.01, 0.003, True) is None


def test_position_is_force_closed_at_day_end():
    """触发后一路不回归 —— 必须收盘强平，不能当没发生。"""
    px = [10.0, 10.2, 10.4, 10.6, 10.8]
    r = it.replay_day(_bars(px, 10.0), 0.01, 0.003, reversion=True)
    assert r is not None
    assert r[0] < 0                                # 卖了之后一路涨 = 亏


def test_at_most_one_trade_per_stock_day():
    """预先声明的是「每股票日最多开一次腿」。允许反复开腿等于偷偷加样本。"""
    px = [10.0, 10.2, 10.0, 10.2, 10.0, 10.2, 10.0]
    r = it.replay_day(_bars(px, 10.0), 0.01, 0.003, reversion=True)
    assert r is not None and isinstance(r[1], int)


def test_rejects_degenerate_days():
    assert it.replay_day(_bars([10.0, 10.1]), 0.01, 0.003, True) is None
    bad = _bars([10.0] * 6, 0.0)
    assert it.replay_day(bad, 0.01, 0.003, True) is None


# --------------------------------------------------------------------------- #
# 统计口径：主检验必须按日聚合
# --------------------------------------------------------------------------- #
def test_day_clustering_is_the_primary_statistic():
    """同一天 300 只票的交易几乎是同一个赌注。朴素 t 检验会把 n 当成 300×42。

    构造：每天所有股票拿同一个收益（完全相关），真实独立样本只有天数。
    朴素检验会给出荒谬的显著性，日聚合不会。
    """
    rng = np.random.default_rng(0)
    daily = rng.normal(0.0008, 0.01, size=40)      # 40 天，边际很小
    rows = []
    for i, d in enumerate(daily):
        for c in range(300):                        # 同一天 300 只，完全同步
            rows.append({"日": f"D{i:02d}", "代码": f"c{c}", "毛": d, "净": d})
    T = pd.DataFrame(rows)
    r = it.evaluate(T)

    assert r["笔数"] == 12_000
    assert r["日数"] == 40
    assert abs(r["朴素t"]) > abs(r["日聚合t"]) * 5      # 朴素把 t 吹大数倍
    assert r["日聚合p"] > r["朴素p"]                   # 日聚合更保守


def test_evaluate_handles_empty():
    assert it.evaluate(pd.DataFrame())["笔数"] == 0


def test_evaluate_reports_both_gross_and_net():
    T = pd.DataFrame({"日": ["A", "B", "C"], "毛": [0.01, 0.02, 0.03],
                      "净": [0.009, 0.019, 0.029]})
    r = it.evaluate(T)
    assert r["毛均值"] > r["净均值"]                    # 成本必须真的被扣掉
