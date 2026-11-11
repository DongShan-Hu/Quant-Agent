"""比价做T检验 —— 冻结预先声明，钉住信号和了结的语义。"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from quant_orchestrator.research import peer_relative_t as pr


# --------------------------------------------------------------------------- #
# 预先声明冻结
# --------------------------------------------------------------------------- #
def test_preregistration_is_frozen():
    assert pr.SIGNAL_A == {"严格": {"sector": 0.018, "leader": 0.040, "stock_max": 0.002},
                           "放宽": {"sector": 0.010, "leader": 0.025, "stock_max": 0.005}}
    assert pr.SIGNAL_B == {"严格": {"retrace": 0.010, "near_high": 0.005},
                           "放宽": {"retrace": 0.006, "near_high": 0.010}}
    assert pr.N_CONFIRMATORY == 4
    assert pr.BONFERRONI == pytest.approx(0.0125)
    assert pr.MIN_TRADES == 60
    assert pr.TAKE_PROFIT == 0.012
    assert pr.WINDOW == (1000, 1430)
    assert pr.EXIT_HM == 1455
    assert pr.COST == pytest.approx(0.003)
    assert pr.LIQ_CUTOFF == "2026-08-31"
    assert pr.BOARD_SIZE == (15, 60)
    assert pr.N_BOARDS == 20 and pr.N_PER_BOARD == 20 and pr.MIN_ASSIGNED == 12
    assert set(pr.USER_STOCKS) == {"002555", "600111", "002594"}
    assert pr.USER_MIN_BOARD == 9 and pr.MAX_OVERLAP == 0.5


def _boards():
    """两级重复的板块：证券Ⅲ 是前 20 名，证券Ⅱ 是同一批再加 20 只小的。"""
    big = [f"60{i:04d}" for i in range(20)]
    small = [f"00{i:04d}" for i in range(20)]
    other = [f"30{i:04d}" for i in range(15)]
    return {"证券Ⅲ": {"codes": big, "names": {}},
            "证券Ⅱ": {"codes": big + small, "names": {}},
            "游戏Ⅱ": {"codes": other, "names": {}}}, big, small, other


def test_overlapping_parent_board_is_skipped(monkeypatch):
    boards, big, small, other = _boards()
    to = {c: 100.0 - i for i, c in enumerate(big)} | {c: 10.0 for c in small} | {c: 50.0 for c in other}
    monkeypatch.setattr(pr, "_daily_stats", lambda codes, files: (to, {c: pd.Series([0.01, -0.01, 0.02])
                                                                       for c in to}))
    out, _ = pr.build_universe(boards)
    assert "游戏Ⅱ" in out
    picked = [b for b in ("证券Ⅱ", "证券Ⅲ") if b in out]
    assert len(picked) == 1            # 同一行业只留一个，不能把「剩下的」当成另一个板块
    assert set(out[picked[0]]["members"]) == set(big)


def test_prep_drops_days_before_cutoff():
    idx = pd.date_range("2026-08-31 09:35", periods=48, freq="5min").append(
        pd.date_range("2026-09-01 09:35", periods=48, freq="5min")).append(
        pd.date_range("2026-09-02 09:35", periods=48, freq="5min"))
    df = pd.DataFrame({"datetime": idx, "open": 10.0, "high": 10.1, "low": 9.9,
                       "close": 10.0, "volume": 100.0})
    out = pr.prep_stock(df)
    assert out["day"].min() > pd.Timestamp(pr.LIQ_CUTOFF).date()


# --------------------------------------------------------------------------- #
# 构造单个股票日
# --------------------------------------------------------------------------- #
HMS = [935, 940, 945, 950, 955, 1000, 1005, 1010, 1015, 1020,
       1425, 1430, 1435, 1440, 1445, 1450, 1455, 1500]


def _day(close, vwap=10.0, sec=0.0, lead_chg=0.0, lead_close=10.0, lead_vwap=10.0,
         prev_close=10.0, high=None, low=None, open_=None):
    n = len(HMS)
    close = np.asarray(close, float)
    assert len(close) == n
    high = close if high is None else np.asarray(high, float)
    low = close if low is None else np.asarray(low, float)
    open_ = np.r_[close[0], close[:-1]] if open_ is None else np.asarray(open_, float)
    sec = np.broadcast_to(np.asarray(sec, float), (n,)).copy()
    d = pd.DataFrame({
        "hm": HMS, "open": open_, "high": high, "low": low, "close": close,
        "vwap": np.broadcast_to(np.asarray(vwap, float), (n,)),
        "chg": close / prev_close - 1, "sec": sec,
        "lead_chg": np.broadcast_to(np.asarray(lead_chg, float), (n,)),
        "lead_close": np.broadcast_to(np.asarray(lead_close, float), (n,)),
        "lead_vwap": np.broadcast_to(np.asarray(lead_vwap, float), (n,)),
    })
    d["hi_so_far"] = d["high"].cummax()
    d["sec_high"] = d["sec"].cummax()
    return d


STRICT_A = pr.SIGNAL_A["严格"]
STRICT_B = pr.SIGNAL_B["严格"]


# --------------------------------------------------------------------------- #
# 信号 A：补涨
# --------------------------------------------------------------------------- #
def _lagging_cross():
    """本股一直在黄线下，10:10 那根刚站上黄线，涨幅 +0.1%。"""
    c = [9.95] * 7 + [10.01] + [10.01] * 10
    return c


def test_signal_a_fires_on_vwap_cross_when_sector_and_leader_rally():
    d = _day(_lagging_cross(), sec=0.02, lead_chg=0.05)
    i = pr.signal_a(d, STRICT_A)
    assert i is not None and d["hm"].iloc[i] == 1010


def test_signal_a_needs_the_leader():
    d = _day(_lagging_cross(), sec=0.02, lead_chg=0.03)       # 龙头只涨 3% < 4%
    assert pr.signal_a(d, STRICT_A) is None


def test_signal_a_needs_the_sector():
    d = _day(_lagging_cross(), sec=0.015, lead_chg=0.05)      # 板块 1.5% < 1.8%
    assert pr.signal_a(d, STRICT_A) is None


def test_signal_a_skips_stock_that_already_ran():
    """本股已经涨了 1%，不算「还趴着」。"""
    d = _day(_lagging_cross(), sec=0.02, lead_chg=0.05, prev_close=9.9)
    assert pr.signal_a(d, STRICT_A) is None


def test_signal_a_needs_a_fresh_cross_not_just_above_vwap():
    c = [10.01] * len(HMS)                                     # 一直在黄线上，没有「刚站上」
    d = _day(c, sec=0.02, lead_chg=0.05)
    assert pr.signal_a(d, STRICT_A) is None


def test_signal_a_ignores_crosses_outside_window():
    c = [9.95, 9.95, 10.01] + [10.01] * 15                     # 9:45 站上，之后一直在上面
    d = _day(c, sec=0.02, lead_chg=0.05)
    assert pr.signal_a(d, STRICT_A) is None


# --------------------------------------------------------------------------- #
# 信号 B：破位
# --------------------------------------------------------------------------- #
def test_signal_b_fires_when_sector_rolls_over_and_stock_stays_high():
    c = [10.2] * len(HMS)
    sec = [0.02] * 6 + [0.009] * 12                            # 10:05 起板块从 +2% 回落到 +0.9%
    d = _day(c, vwap=10.1, sec=sec, lead_close=9.9, lead_vwap=10.0)
    i = pr.signal_b(d, STRICT_B)
    assert i is not None and d["hm"].iloc[i] == 1005


def test_signal_b_needs_leader_below_vwap():
    c = [10.2] * len(HMS)
    sec = [0.02] * 6 + [0.009] * 12
    d = _day(c, vwap=10.1, sec=sec, lead_close=10.1, lead_vwap=10.0)
    assert pr.signal_b(d, STRICT_B) is None


def test_signal_b_needs_stock_near_its_high():
    c = [10.4] * 3 + [10.2] * 15                               # 本股已经从 10.4 回落 1.9%
    sec = [0.02] * 6 + [0.009] * 12
    d = _day(c, vwap=10.1, sec=sec, lead_close=9.9, lead_vwap=10.0)
    assert pr.signal_b(d, STRICT_B) is None


# --------------------------------------------------------------------------- #
# 了结
# --------------------------------------------------------------------------- #
def test_buy_first_takes_profit_at_limit_price():
    c = [10.0] * 6 + [10.0, 10.05, 10.2] + [10.2] * 9
    d = _day(c)
    gross, hit = pr.settle(d, 5, +1)
    assert hit and gross == pytest.approx(0.012)


def test_buy_first_closes_at_1455_not_1500():
    c = [10.0] * 16 + [9.8, 9.5]                               # 14:55 收 9.8，15:00 收 9.5
    d = _day(c)
    gross, hit = pr.settle(d, 5, +1)
    assert not hit and gross == pytest.approx(9.8 / 10.0 - 1)


def test_sell_first_mirrors_buy_first():
    c = [10.0] * 6 + [10.0, 9.95, 9.8] + [9.8] * 9
    d = _day(c)
    gross, hit = pr.settle(d, 5, -1)
    assert hit and gross == pytest.approx(0.012)


def test_sell_first_loses_when_stock_keeps_rising():
    c = [10.0] * 6 + [10.05] * 10 + [10.1, 10.1]
    d = _day(c, high=[x * 1.001 for x in [10.0] * 6 + [10.05] * 10 + [10.1, 10.1]])
    gross, hit = pr.settle(d, 5, -1)
    assert not hit and gross == pytest.approx(1 - 10.1 / 10.0)


def test_gap_through_target_fills_at_open():
    """该 K 线开盘就越过止盈价 —— 限价单按更好的开盘价成交。"""
    c = [10.0] * 6 + [10.3] + [10.3] * 11
    o = [10.0] * 6 + [10.25] + [10.3] * 11
    d = _day(c, open_=o, high=[x + 0.01 for x in c])
    gross, hit = pr.settle(d, 5, +1)
    assert hit and gross == pytest.approx(0.025)


# --------------------------------------------------------------------------- #
# 板块口径
# --------------------------------------------------------------------------- #
def test_sector_excludes_the_stock_itself():
    """本股涨 10% 不能把「板块」也带上去 —— 否则补涨信号永远看的是自己。"""
    idx = pd.date_range("2026-09-10 10:00", periods=1, freq="5min")
    chg = pd.DataFrame({f"c{i}": [0.01] for i in range(9)} | {"me": [0.10]}, index=idx)
    s = pr.leave_one_out_sector(chg, "me")
    assert s.iloc[0] == pytest.approx(0.01)


def test_sector_requires_enough_members():
    idx = pd.date_range("2026-09-10 10:00", periods=1, freq="5min")
    chg = pd.DataFrame({f"c{i}": [0.01] for i in range(5)} | {"me": [0.0]}, index=idx)
    assert pd.isna(pr.leave_one_out_sector(chg, "me").iloc[0])


# --------------------------------------------------------------------------- #
# 统计
# --------------------------------------------------------------------------- #
def test_breakeven_win_rate():
    T = pd.DataFrame({"日": ["a", "b", "c", "d"], "毛": [0.012, 0.012, 0.012, -0.022],
                      "净": [0.009, 0.009, 0.009, -0.025], "止盈": [True, True, True, False]})
    r = pr.evaluate(T)
    assert r["胜率"] == pytest.approx(0.75)
    assert r["保本胜率"] == pytest.approx(0.025 / (0.009 + 0.025))


def test_verdict_respects_min_trades():
    assert pr.verdict({"笔数": 10, "净均值": 0.01, "日聚合p": 0.0001}) == "样本不足"
    assert pr.verdict({"笔数": 100, "净均值": 0.01, "日聚合p": 0.001}) == "通过"
    assert pr.verdict({"笔数": 100, "净均值": -0.01, "日聚合p": 0.001}) == "未通过"
    assert pr.verdict({"笔数": 100, "净均值": 0.01, "日聚合p": 0.02}) == "未通过"
