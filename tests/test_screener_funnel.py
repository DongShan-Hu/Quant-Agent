"""候选漏斗：命中 → 流动性闸门 → 共振度排序 → 交给辩论层.

这一层的错误都是"数量对不上"型的：闸门开太大等于没过滤，开太小候选表空着；
排序键搞反了，最该看的票沉到底下。所以测试全是围绕**筛掉了谁、谁排前面**。
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from quant_orchestrator.screener import adapter, funnel, scan

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "screener"


def _hit(code, strategy, close=10.0, date="2026-08-10"):
    return scan.ScanHit(code=code, name=f"名{code[-2:]}", strategy=strategy,
                        display=strategy, date=date, key_date=date, close=close,
                        reasons=[f"{strategy} 命中"])


@pytest.fixture
def fake_stats(monkeypatch):
    """把成交额/收盘价换成可控的假数据，测试不依赖真实行情。"""
    table = {
        "sh600001": {"turnover": 5e8, "close": 20.0},    # 很活跃
        "sh600002": {"turnover": 8e7, "close": 10.0},    # 一般
        "sh600003": {"turnover": 1e6, "close": 3.0},     # 几乎没量
    }

    def _stub(codes, as_of=None, window=20, csv_dir=None):
        rows = {c: table[c] for c in codes if c in table}
        return pd.DataFrame.from_dict(rows, orient="index",
                                      columns=["turnover", "close"]).astype("float64")

    monkeypatch.setattr(funnel, "market_stats", _stub)
    return table


# --------------------------------------------------------------------------- #
# 流动性闸门
# --------------------------------------------------------------------------- #
def test_illiquid_candidates_are_dropped(fake_stats):
    hits = [_hit("sh600001", "A"), _hit("sh600003", "A")]
    out = funnel.rank(hits, min_turnover=3e7)
    assert out["code"].tolist() == ["sh600001"]


def test_gate_can_be_disabled(fake_stats):
    hits = [_hit("sh600001", "A"), _hit("sh600003", "A")]
    out = funnel.rank(hits, min_turnover=0)
    assert set(out["code"]) == {"sh600001", "sh600003"}


def test_unknown_turnover_is_treated_as_illiquid(fake_stats):
    """取不到成交额的票不能因为 NaN 就蒙混过关。"""
    hits = [_hit("sh600001", "A"), _hit("sh999999", "A")]
    out = funnel.rank(hits, min_turnover=3e7)
    assert "sh999999" not in out["code"].tolist()


# --------------------------------------------------------------------------- #
# 共振度
# --------------------------------------------------------------------------- #
def test_resonance_outranks_liquidity(fake_stats):
    """3 个策略共振的中等票，要排在只有 1 个策略的巨额成交票前面。

    共振度是信号，流动性只是闸门 —— 顺序搞反了整张表就没意义了。
    """
    hits = [_hit("sh600002", "A"), _hit("sh600002", "B"), _hit("sh600002", "C"),
            _hit("sh600001", "A")]
    out = funnel.rank(hits, min_turnover=3e7)
    assert out.iloc[0]["code"] == "sh600002"
    assert out.iloc[0]["n_strategies"] == 3
    assert out.iloc[1]["code"] == "sh600001"


def test_liquidity_breaks_resonance_ties(fake_stats):
    hits = [_hit("sh600001", "A"), _hit("sh600002", "A")]
    out = funnel.rank(hits, min_turnover=3e7)
    assert out["code"].tolist() == ["sh600001", "sh600002"]   # 5亿 在 8千万 前面


def test_min_strategies_filter(fake_stats):
    hits = [_hit("sh600001", "A"), _hit("sh600002", "A"), _hit("sh600002", "B")]
    out = funnel.rank(hits, min_strategies=2, min_turnover=3e7)
    assert out["code"].tolist() == ["sh600002"]


def test_strategies_column_merges_and_dedupes(fake_stats):
    hits = [_hit("sh600001", "B"), _hit("sh600001", "A"), _hit("sh600001", "A")]
    out = funnel.rank(hits, min_turnover=3e7)
    assert len(out) == 1
    assert out.iloc[0]["strategies"] == "A+B"      # 排序过、去过重
    assert out.iloc[0]["n_strategies"] == 2


def test_close_comes_from_market_not_signals(fake_stats):
    """收盘价必须取行情表里的最新价，不能取 signal dict 里那个口径不一的值。

    16 个策略有的报 'close' 有的报 'price'，有的报形态日而非最新日；
    同一只票被多个策略选中时，从信号里取就是掷骰子。
    """
    hits = [_hit("sh600001", "A", close=999.0), _hit("sh600001", "B", close=1.0)]
    out = funnel.rank(hits, min_turnover=3e7)
    assert out.iloc[0]["close"] == 20.0           # 来自 market_stats，不是 999/1


def test_empty_hits_are_safe(fake_stats):
    assert funnel.rank([]).empty
    assert funnel.to_analysis_symbols(pd.DataFrame()) == []


# --------------------------------------------------------------------------- #
# 真实行情上的成交额计算
# --------------------------------------------------------------------------- #
def test_market_stats_reads_local_csv():
    stats = funnel.market_stats(["sh600058", "sh600073"], as_of="2026-08-10",
                                csv_dir=FIXTURES)
    assert set(stats.index) == {"sh600058", "sh600073"}
    assert (stats["turnover"] > 0).all()
    # 最新收盘价应当和行情表最后一根对得上
    latest = adapter.load_bars("sh600058", as_of="2026-08-10", csv_dir=FIXTURES)
    assert stats.loc["sh600058", "close"] == pytest.approx(latest.iloc[0]["close"])


def test_market_stats_skips_missing_symbols():
    stats = funnel.market_stats(["sh600058", "sh999999"], csv_dir=FIXTURES)
    assert stats.index.tolist() == ["sh600058"]


# --------------------------------------------------------------------------- #
# 交给辩论层
# --------------------------------------------------------------------------- #
def test_to_analysis_symbols_strips_market_prefix(fake_stats):
    out = funnel.rank([_hit("sh600001", "A")], min_turnover=3e7)
    assert funnel.to_analysis_symbols(out) == ["600001"]


def test_analyze_candidates_respects_max_runs(monkeypatch):
    """每只都是一次完整辩论，要烧 token。上限必须是硬的。"""
    called = []
    monkeypatch.setattr("quant_orchestrator.pipeline.analyze",
                        lambda sym, date=None, **kw: called.append(sym) or {"symbol": sym})
    funnel.analyze_candidates(["600001", "600002", "600003", "600004"], max_runs=2)
    assert called == ["600001", "600002"]


def test_analyze_candidates_survives_one_failure(monkeypatch):
    """一只票崩了不能带崩整批 —— 其余的照跑，失败的如实上报。"""
    def _boom(sym, date=None, **kw):
        if sym == "600002":
            raise RuntimeError("LLM 超时")
        return {"symbol": sym, "decision": "BUY"}

    monkeypatch.setattr("quant_orchestrator.pipeline.analyze", _boom)
    out = funnel.analyze_candidates(["600001", "600002", "600003"], max_runs=3)
    assert [p["symbol"] for p in out] == ["600001", "600002", "600003"]
    assert out[1]["error"] == "LLM 超时"
    assert out[2]["decision"] == "BUY"
