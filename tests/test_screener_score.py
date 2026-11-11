"""五维评分：权重、归一、以及"数据没了"和"分数是中性"的区分.

评分最容易出的错不是算错，是**把缺失当中性**：免费数据源一断，所有票一起滑向 50 分，
看起来像"市场平淡"，实际是"我们瞎了"。所以这里的测试重点全在 `available` /
`coverage` 这两个字段上。
"""

from __future__ import annotations

import pandas as pd
import pytest

from quant_orchestrator.screener import score


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """默认掐掉所有外部数据源，每个用例自己开需要的那个。"""
    monkeypatch.setattr(score, "_fund_flow_table", lambda: pd.DataFrame())
    monkeypatch.setattr(score, "_fin_indicator", lambda c: pd.DataFrame())
    monkeypatch.setattr(score, "_sector_returns", lambda window=20: {})
    monkeypatch.setattr(score, "_news", lambda c: pd.DataFrame())


# --------------------------------------------------------------------------- #
# 权重与档位
# --------------------------------------------------------------------------- #
def test_weights_match_upstream():
    assert score.WEIGHTS == {"technical": 0.35, "moneyflow": 0.35,
                             "fundamental": 0.10, "sector": 0.10, "event": 0.10}
    assert sum(score.WEIGHTS.values()) == pytest.approx(1.0)


@pytest.mark.parametrize("total,level", [
    (95, "强烈推荐"), (80, "强烈推荐"), (79, "推荐"), (60, "推荐"),
    (59, "中性"), (40, "中性"), (39, "谨慎"), (20, "谨慎"), (19, "回避"), (0, "回避"),
])
def test_level_bands(total, level):
    assert score.level_of(total) == level


# --------------------------------------------------------------------------- #
# 缺失 ≠ 中性
# --------------------------------------------------------------------------- #
def test_coverage_reflects_available_dimensions():
    """四个外部源全断，只剩技术面 —— coverage 必须如实报 0.35 而不是 1.0。"""
    s = score.score_one("sh600519", displays=["W底策略"])
    assert s.dims["technical"].available
    assert not s.dims["moneyflow"].available
    assert s.coverage == pytest.approx(0.35)
    assert not s.trustworthy          # 0.35 < MIN_COVERAGE


def test_missing_dimension_does_not_drag_score_down():
    """缺失维度按剩余权重归一，不能当 0 分算。

    技术面 100 分、其余全缺 → 总分应当是 100（"就这一维有数据，它满分"），
    而不是 35（"把没数据的四维当 0 分"）。
    """
    s = score.score_one("sh600519", displays=["a", "b", "c"])
    assert s.dims["technical"].score == 100.0
    assert s.total == pytest.approx(100.0)


def test_all_dimensions_missing_is_neutral_and_untrusted():
    s = score.score_one("sh600519", displays=None, dims=("moneyflow", "sector"))
    assert s.total == 50.0
    assert s.coverage == 0.0
    assert not s.trustworthy


def test_no_pattern_hit_is_a_verdict_not_missing_data():
    """「没有形态命中」是结论（中性 50），不是数据缺失。

    记成缺失会把技术面踢出加权分母，于是一只**没被选中**的票靠资金面+板块面
    就能冲到"强烈推荐" —— 实测茅台这样拿到过 82 分。
    """
    s = score.score_one("sh600519", displays=[])
    assert s.dims["technical"].available
    assert s.dims["technical"].score == 50.0


# --------------------------------------------------------------------------- #
# 技术面
# --------------------------------------------------------------------------- #
def test_technical_scales_with_resonance():
    one = score.technical_dim(["W底策略"]).score
    three = score.technical_dim(["W底策略", "多金叉共振策略", "启明星策略"]).score
    assert 50 < one < three <= 100


def test_technical_is_capped():
    assert score.technical_dim(["W底策略"] * 20).score == 100.0


def test_unknown_strategy_name_falls_back_to_default_weight():
    """上游权重表里没有「趋势共振反转策略」，取默认 50，不能崩也不能算 0。"""
    assert "趋势共振反转策略" not in score._strategy_weights()
    assert score.technical_dim(["趋势共振反转策略"]).score > 50


# --------------------------------------------------------------------------- #
# 资金面
# --------------------------------------------------------------------------- #
def test_moneyflow_ranks_cross_sectionally(monkeypatch):
    """用净流入**占成交额的比例**而不是绝对额：
    几千万对小盘股是主力进场，对茅台是零头。"""
    tbl = pd.DataFrame({
        "code": ["000001", "000002", "000003", "000004"],
        "net": [100.0, 50.0, -50.0, -100.0],
        "amount": [1000.0, 1000.0, 1000.0, 1000.0],
    })
    best = score.moneyflow_dim("000001", tbl)
    worst = score.moneyflow_dim("000004", tbl)
    assert best.available and worst.available
    assert best.score > worst.score
    assert "+10.0%" in best.detail


def test_moneyflow_absent_symbol_is_unavailable():
    tbl = pd.DataFrame({"code": ["000001"], "net": [1.0], "amount": [10.0]})
    d = score.moneyflow_dim("999999", tbl)
    assert not d.available


def test_moneyflow_empty_table_is_unavailable():
    assert not score.moneyflow_dim("000001", pd.DataFrame()).available


# --------------------------------------------------------------------------- #
# 基本面（排雷为主：加分保守，扣分果断）
# --------------------------------------------------------------------------- #
def _fin(roe, margin, debt, date="2026-03-31"):
    return pd.DataFrame([{"日期": date, "净资产报酬率(%)": roe,
                          "销售毛利率(%)": margin, "资产负债率(%)": debt}])


def test_high_debt_is_penalized(monkeypatch):
    monkeypatch.setattr(score, "_fin_indicator", lambda c: _fin(5.0, 30.0, 92.0))
    low = score.fundamental_dim("000001").score
    monkeypatch.setattr(score, "_fin_indicator", lambda c: _fin(5.0, 30.0, 40.0))
    high = score.fundamental_dim("000001").score
    assert low < high


def test_fundamental_reports_what_it_used(monkeypatch):
    monkeypatch.setattr(score, "_fin_indicator", lambda c: _fin(12.0, 45.0, 30.0))
    d = score.fundamental_dim("000001")
    assert d.available
    assert "ROE" in d.detail and "负债率" in d.detail


def test_fundamental_fetch_failure_is_unavailable(monkeypatch):
    def _boom(c):
        raise ConnectionError("blocked")
    monkeypatch.setattr(score, "_fin_indicator", _boom)
    d = score.fundamental_dim("000001")
    assert not d.available
    assert d.score == 50.0


# --------------------------------------------------------------------------- #
# 事件（只排雷，不做情绪打分）
# --------------------------------------------------------------------------- #
def _news_df(*titles):
    return pd.DataFrame({"新闻标题": list(titles)})


def test_negative_keywords_dominate_positive(monkeypatch):
    """利空扣 15、利好加 8 —— 漏掉一个雷比错过一个利好贵。"""
    monkeypatch.setattr(score, "_news", lambda c: _news_df("公司被立案调查", "中标重大项目"))
    d = score.event_dim("000001")
    assert d.available and d.score < 50
    assert "利空" in d.detail and "利好" in d.detail


def test_no_keyword_is_neutral_but_available(monkeypatch):
    monkeypatch.setattr(score, "_news", lambda c: _news_df("公司发布日常公告"))
    d = score.event_dim("000001")
    assert d.available and d.score == 50.0


def test_news_failure_is_unavailable(monkeypatch):
    def _boom(c):
        raise TimeoutError("slow")
    monkeypatch.setattr(score, "_news", _boom)
    assert not score.event_dim("000001").available


# --------------------------------------------------------------------------- #
# 批量打分
# --------------------------------------------------------------------------- #
def test_score_candidates_adds_columns_and_sorts():
    cands = pd.DataFrame([
        {"code": "sh600001", "name": "A", "strategies": "W底策略"},
        {"code": "sh600002", "name": "B", "strategies": "W底策略+多金叉共振策略+启明星策略"},
    ])
    out = score.score_candidates(cands)
    assert out.iloc[0]["code"] == "sh600002"          # 共振多的排前面
    for col in ("score", "level", "coverage", "d_technical", "score_detail"):
        assert col in out.columns


def test_score_candidates_on_empty_frame():
    assert score.score_candidates(pd.DataFrame()).empty


def test_bare_and_prefixed_codes_both_work(monkeypatch):
    tbl = pd.DataFrame({"code": ["600519"], "net": [10.0], "amount": [100.0]})
    monkeypatch.setattr(score, "_fund_flow_table", lambda: tbl)
    assert score.score_one("sh600519", ["W底策略"]).dims["moneyflow"].available
    assert score.score_one("600519", ["W底策略"]).dims["moneyflow"].available


def test_one_broken_dimension_does_not_kill_the_stock(monkeypatch):
    def _boom():
        raise RuntimeError("boom")
    monkeypatch.setattr(score, "_fund_flow_table", _boom)
    s = score.score_one("sh600519", ["W底策略"])
    assert s.dims["technical"].available          # 其余维度照常
    assert not s.dims["moneyflow"].available
