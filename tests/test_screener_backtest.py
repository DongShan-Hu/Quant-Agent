"""回测的撮合与成本口径.

回测最危险的不是算错，是**算得太好看**：少一条 T+1、涨停能买进、成本忘了扣，
净值曲线都会漂亮一大截，而且不会报任何错。所以这里全部用手造的行情，
每条约束单独验一遍。
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from quant_orchestrator.screener import adapter, backtest
from quant_orchestrator.paper import fees

DAYS = pd.bdate_range("2026-01-05", periods=30).strftime("%Y-%m-%d").tolist()


@pytest.fixture(autouse=True)
def fake_calendar(monkeypatch):
    monkeypatch.setattr(adapter, "trading_days", lambda csv_dir=None: set(DAYS))
    # 基准默认取不到 -> nan，单独测基准的用例自己覆盖
    monkeypatch.setattr(backtest, "_benchmark", lambda days: float("nan"))


def _bars(closes, opens=None, code="sh600000") -> dict[str, pd.DataFrame]:
    """升序、date 索引的行情，和 `_bars_for()` 的输出形状一致。"""
    n = len(closes)
    opens = opens or list(closes)
    df = pd.DataFrame({
        "date": pd.to_datetime(DAYS[:n]),
        "open": opens, "high": [max(o, c) * 1.01 for o, c in zip(opens, closes)],
        "low": [min(o, c) * 0.99 for o, c in zip(opens, closes)],
        "close": closes,
        "volume": [5_000_000] * n,          # 均额 ≈ 5e6 × 10 元 = 5000万 > 闸门
    })
    return {code: df.set_index("date")}


def _panel(dates, code="sh600000", strategy="S"):
    return pd.DataFrame([{"date": d, "code": code, "strategy": strategy} for d in dates],
                        columns=["date", "code", "strategy"])


def _cfg(**kw):
    base = dict(initial_capital=1_000_000.0, max_positions=1, hold_days=3,
                stop_loss=-0.99, take_profit=9.9, min_turnover=0.0)
    base.update(kw)
    return backtest.BacktestConfig(**base)


# --------------------------------------------------------------------------- #
# 无未来函数
# --------------------------------------------------------------------------- #
def test_signal_on_d_executes_at_d_plus_1_open():
    """D 日收盘出信号，必须在 D+1 开盘成交 —— 不能用 D 日自己的价格。"""
    closes = [10.0] * 30
    opens = [10.0] * 30
    opens[3] = 10.5                       # D+1 高开 5%（涨停以内，能成交）
    bars = _bars(closes, opens)
    r = backtest.simulate(_panel([DAYS[2]]), "S", _cfg(), bars=bars)

    assert r["n_trades"] >= 1
    t = r["trades"][0]
    assert t.buy_date == DAYS[3]
    # 用了 D+1 开盘价 10.5（含滑点），而不是 D 日的 10.0
    assert t.buy_price == pytest.approx(10.5 * (1 + fees.SLIPPAGE))


def test_no_trade_without_signal():
    r = backtest.simulate(_panel([]), "S", _cfg(), bars=_bars([10.0] * 30))
    assert "error" in r


# --------------------------------------------------------------------------- #
# A股约束
# --------------------------------------------------------------------------- #
def test_t_plus_1_blocks_same_day_sell():
    """买入当天不能卖。少了这条，止损会在买入当天就触发，回撤被系统性低估。"""
    closes = [10.0] * 30
    opens = [10.0] * 30
    opens[4] = 1.0                        # 买入次日暴跌，触发止损
    bars = _bars(closes, opens)
    r = backtest.simulate(_panel([DAYS[2]]), "S",
                          _cfg(stop_loss=-0.05), bars=bars)
    t = r["trades"][0]
    assert t.buy_date == DAYS[3]
    assert t.sell_date > t.buy_date, "T+1 被绕过了：当天买当天卖"


def test_limit_up_open_cannot_be_bought():
    """开盘一字涨停买不到。允许买入会凭空捡到最强的那批票。"""
    closes = [10.0] * 30
    opens = [10.0] * 30
    opens[3] = 10.0 * 1.099               # 涨停开盘
    r = backtest.simulate(_panel([DAYS[2]]), "S", _cfg(), bars=_bars(closes, opens))
    assert r["n_trades"] == 0


def test_limit_down_open_cannot_be_sold():
    """跌停封板卖不掉，只能继续持有。"""
    closes = [10.0] * 30
    opens = [10.0] * 30
    opens[4] = 10.0 * 0.901               # 到期日跌停
    r = backtest.simulate(_panel([DAYS[2]]), "S",
                          _cfg(hold_days=1), bars=_bars(closes, opens))
    if r["n_trades"]:
        assert r["trades"][0].sell_date != DAYS[4]


def test_shares_are_rounded_to_lots():
    r = backtest.simulate(_panel([DAYS[2]]), "S", _cfg(), bars=_bars([10.0] * 30))
    assert r["trades"][0].shares % 100 == 0


def test_illiquid_stock_is_skipped():
    closes = [10.0] * 30
    bars = _bars(closes)
    bars["sh600000"]["volume"] = 100      # 均额 ≈ 1000 元
    r = backtest.simulate(_panel([DAYS[2]]), "S",
                          _cfg(min_turnover=3e7), bars=bars)
    assert r.get("n_trades", 0) == 0


# --------------------------------------------------------------------------- #
# 成本
# --------------------------------------------------------------------------- #
def test_costs_make_a_flat_price_lose_money():
    """价格纹丝不动的一次往返必须是**亏**的。

    这是成本有没有真的扣上的最直接检验：佣金双边 + 印花税 + 双边滑点 ≈ 0.3%。
    """
    r = backtest.simulate(_panel([DAYS[2]]), "S",
                          _cfg(hold_days=1), bars=_bars([10.0] * 30))
    assert r["n_trades"] == 1
    t = r["trades"][0]
    assert t.pnl < 0, "平价往返居然赚钱 —— 成本没扣"
    assert -0.005 < t.ret < -0.002, f"往返摩擦 {t.ret:.4%} 不在预期区间"


def test_slippage_applied_on_both_sides():
    r = backtest.simulate(_panel([DAYS[2]]), "S",
                          _cfg(hold_days=1), bars=_bars([10.0] * 30))
    t = r["trades"][0]
    assert t.buy_price > 10.0            # 买入被滑高
    assert t.sell_price < 10.0           # 卖出被滑低


# --------------------------------------------------------------------------- #
# 出场规则
# --------------------------------------------------------------------------- #
def test_stop_loss_exit():
    closes = [10.0] * 30
    opens = [10.0] * 30
    opens[5] = 9.3                        # 跌 7%（跌停以内，卖得掉）
    r = backtest.simulate(_panel([DAYS[2]]), "S",
                          _cfg(stop_loss=-0.05, hold_days=99), bars=_bars(closes, opens))
    assert r["trades"][0].reason == "止损"


def test_take_profit_exit():
    closes = [10.0] * 30
    opens = [10.0] * 30
    opens[5] = 13.0
    r = backtest.simulate(_panel([DAYS[2]]), "S",
                          _cfg(take_profit=0.20, hold_days=99), bars=_bars(closes, opens))
    assert r["trades"][0].reason == "止盈"


def test_hold_days_exit():
    r = backtest.simulate(_panel([DAYS[2]]), "S",
                          _cfg(hold_days=2), bars=_bars([10.0] * 30))
    assert r["trades"][0].reason == "到期"


def test_max_positions_is_respected():
    bars = {}
    for i in range(5):
        bars.update(_bars([10.0] * 30, code=f"sh60000{i}"))
    panel = pd.DataFrame([{"date": DAYS[2], "code": f"sh60000{i}", "strategy": "S"}
                          for i in range(5)])
    r = backtest.simulate(panel, "S", _cfg(max_positions=2, hold_days=99), bars=bars)
    assert len({t.code for t in r["trades"]}) <= 2
    # 净值曲线上任一时点的持仓都不超过上限（用交易记录反推）
    assert r["n_trades"] <= 2


# --------------------------------------------------------------------------- #
# 指标
# --------------------------------------------------------------------------- #
def test_metrics_shape_and_bands():
    closes = list(np.linspace(10, 14, 30))
    r = backtest.simulate(_panel([DAYS[2], DAYS[10]]), "S",
                          _cfg(hold_days=5), bars=_bars(closes))
    for k in ("total_return", "annual_return", "win_rate", "pl_ratio",
              "max_drawdown", "sharpe", "n_trades", "benchmark_return",
              "excess_return", "equity", "trades", "config"):
        assert k in r
    assert r["max_drawdown"] <= 0
    assert 0 <= r["win_rate"] <= 1


def test_config_is_reported_verbatim():
    """回测假设必须原样出现在结果里 —— 换个持有期结论就变，藏起来等于骗人。"""
    cfg = _cfg(hold_days=7, stop_loss=-0.05)
    r = backtest.simulate(_panel([DAYS[2]]), "S", cfg, bars=_bars([10.0] * 30))
    assert r["config"]["hold_days"] == 7
    assert r["config"]["stop_loss"] == -0.05


def test_excess_return_uses_benchmark(monkeypatch):
    """总收益必须和基准一起看。牛市里跑输指数的策略，收益率再好看也是负 alpha。"""
    monkeypatch.setattr(backtest, "_benchmark", lambda days: 0.50)
    r = backtest.simulate(_panel([DAYS[2]]), "S",
                          _cfg(hold_days=1), bars=_bars([10.0] * 30))
    assert r["benchmark_return"] == 0.50
    assert r["excess_return"] == pytest.approx(r["total_return"] - 0.50)
    assert r["excess_return"] < 0


# --------------------------------------------------------------------------- #
# 调仓日
# --------------------------------------------------------------------------- #
def test_rebalance_dates_snap_to_trading_days(monkeypatch):
    cal = {"2026-01-05", "2026-01-06", "2026-01-08", "2026-01-09"}
    monkeypatch.setattr(adapter, "trading_days", lambda csv_dir=None: cal)
    out = backtest.rebalance_dates("2026-01-05", "2026-01-09", "W-FRI")
    assert out and all(d in cal for d in out)


def test_rebalance_dates_need_a_calendar(monkeypatch):
    monkeypatch.setattr(adapter, "trading_days", lambda csv_dir=None: set())
    with pytest.raises(RuntimeError, match="交易日历"):
        backtest.rebalance_dates("2026-01-01", "2026-02-01")
