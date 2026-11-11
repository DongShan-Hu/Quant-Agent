"""回补脚本里两个「不报错」的坑（全部离线，不碰网络）。

1. **py_mini_racer 不是线程安全的**。akshare 的新浪日线接口要用它跑一段 JS 解密，
   多线程同时首次初始化 V8 池会把进程直接打死 —— 是 FATAL，不是 Python 异常，
   日志里连 traceback 都没有，表现是「跑一半整个进程没了」。低并发常常侥幸
   撞不上（6 worker 跑过 30 只没事），并发一高必崩。
2. **ST 过滤是研究口径和回测口径的分岔**。回测要剔（面值退市股凭空造收益），
   横截面因子研究要留（剔掉等于删掉基本面最差的一端，IC 被系统性高估）。
"""

from __future__ import annotations

import pandas as pd
import pytest

from quant_orchestrator.scripts import refresh_qlib_data as rq


# --------------------------------------------------------------------------- #
# mini_racer 预热必须发生在开线程池之前
# --------------------------------------------------------------------------- #
def test_warmup_runs_before_any_parallel_fetch(monkeypatch, tmp_path):
    """第一次 fetch_one 必须是单线程的。这条用例是那个 FATAL 崩溃的靶子。"""
    events: list[str] = []

    def fake_fetch_one(code, market, start, end):
        events.append(f"fetch:{market}{code}")
        return pd.DataFrame({"date": [pd.Timestamp("2024-01-02")], "symbol": [f"{market.upper()}{code}"],
                             "open": [1.0], "high": [1.0], "low": [1.0],
                             "close": [1.0], "volume": [100.0], "factor": [1.0]})

    real_warmup = rq._warmup_mini_racer

    def spy_warmup(stocks, start, end):
        events.append("warmup:start")
        real_warmup(stocks, start, end)
        events.append("warmup:done")

    monkeypatch.setattr(rq, "fetch_one", fake_fetch_one)
    monkeypatch.setattr(rq, "_warmup_mini_racer", spy_warmup)

    stocks = [(f"60{i:04d}", "sh") for i in range(12)]
    rq.fetch_all(stocks, "2010-01-01", "2026-08-14", max_workers=6, csv_dir=tmp_path)

    assert events[0] == "warmup:start"
    done = events.index("warmup:done")
    # 预热窗口里只能有它自己那一次 fetch，线程池的活儿必须全在后面
    assert events[1:done] == ["fetch:sh600000"]


def test_warmup_stops_after_first_success(monkeypatch):
    calls: list[str] = []

    def fake_fetch_one(code, market, start, end):
        calls.append(code)
        return pd.DataFrame({"close": [1.0]})

    monkeypatch.setattr(rq, "fetch_one", fake_fetch_one)
    rq._warmup_mini_racer([("600000", "sh"), ("600001", "sh")], "2010-01-01", "2026-08-14")
    assert calls == ["600000"]


def test_warmup_survives_a_dead_first_symbol(monkeypatch):
    """第一只票停牌/退市返回 None 时，预热不能就此放弃 —— 否则等于没预热。"""
    calls: list[str] = []

    def fake_fetch_one(code, market, start, end):
        calls.append(code)
        if code == "600000":
            raise RuntimeError("退市股拿不到")
        if code == "600001":
            return None
        return pd.DataFrame({"close": [1.0]})

    monkeypatch.setattr(rq, "fetch_one", fake_fetch_one)
    rq._warmup_mini_racer([("600000", "sh"), ("600001", "sh"), ("600002", "sh")],
                          "2010-01-01", "2026-08-14")
    assert calls == ["600000", "600001", "600002"]


# --------------------------------------------------------------------------- #
# ST 口径分岔
# --------------------------------------------------------------------------- #
@pytest.fixture
def fake_code_name(monkeypatch, tmp_path):
    import akshare as ak
    df = pd.DataFrame([
        {"code": "600000", "name": "浦发银行"},
        {"code": "600001", "name": "ST某某"},
        {"code": "600002", "name": "*ST谁谁"},
        {"code": "000004", "name": "国华退"},
        {"code": "830799", "name": "北交所票"},     # 前缀白名单之外
    ])
    monkeypatch.setattr(ak, "stock_info_a_code_name", lambda: df)
    # 指向空目录，让 get_stock_list 走「全市场 A股」那条分支而不是本地成分快照
    monkeypatch.setattr(rq, "QLIB_CN_DATA", tmp_path)
    return df


def test_market_universe_excludes_st_by_default(fake_code_name):
    codes = [c for c, _ in rq.get_stock_list("market")]
    assert codes == ["600000"]


def test_market_universe_keeps_st_when_asked(fake_code_name):
    codes = [c for c, _ in rq.get_stock_list("market", include_st=True)]
    assert set(codes) == {"600000", "600001", "600002", "000004"}


def test_market_universe_always_drops_non_whitelisted_prefixes(fake_code_name):
    """北交所有 43x/83x/87x/920 好几段，只能用前缀白名单，黑名单必漏。"""
    for include_st in (False, True):
        codes = [c for c, _ in rq.get_stock_list("market", include_st=include_st)]
        assert "830799" not in codes


# --------------------------------------------------------------------------- #
# 末尾覆盖率：抓「最后一天只抓了一半」
# --------------------------------------------------------------------------- #
from quant_orchestrator.scripts import check_qlib_data as cq       # noqa: E402

CAL = [f"2026-08-{d:02d}" for d in range(1, 21)]      # 20 个「交易日」


def _cov(end_idx: list[int]):
    rep: dict = {"warnings": []}
    rows = cq._tail_coverage(CAL, end_idx, rep)
    return rows, rep["warnings"]


def test_tail_coverage_flags_a_half_fetched_last_day():
    """全市场刷新跑几小时会跨交易日：早抓的没当天数据，末日变成有偏子样本。"""
    end_idx = [len(CAL)] * 80 + [len(CAL) - 1] * 20
    rows, warns = _cov(end_idx)
    assert rows[-1]["covered"] == 80
    assert rows[-2]["covered"] == 100
    assert warns and "末日" in warns[0]


def test_tail_coverage_ignores_legitimately_delisted_stocks():
    """退市/长期停牌的票本来就在末尾之前结束 —— 判据是**骤降**不是绝对覆盖率。"""
    end_idx = [len(CAL)] * 90 + [5] * 10
    rows, warns = _cov(end_idx)
    assert rows[-1]["covered"] == 90
    assert warns == []


def test_tail_coverage_silent_on_healthy_data():
    rows, warns = _cov([len(CAL)] * 100)
    assert all(r["covered"] == 100 for r in rows)
    assert warns == []


def test_tail_coverage_tolerates_small_dips():
    """几只票停牌一天不该告警，否则这个检查会天天喊狼来了。"""
    end_idx = [len(CAL)] * 98 + [len(CAL) - 1] * 2
    _, warns = _cov(end_idx)
    assert warns == []


def test_tail_coverage_handles_empty_input():
    assert cq._tail_coverage([], [], {"warnings": []}) == []
    assert cq._tail_coverage(CAL, [], {"warnings": []}) == []
