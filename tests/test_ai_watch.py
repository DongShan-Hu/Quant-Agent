"""AI 日内做T助手（按用户设计文档实现）：指标、三个算子、对账、AI 裁判、状态机、推送、网页接口。"""
from __future__ import annotations

import builtins
import copy
import json
import sqlite3
from datetime import datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from quant_orchestrator.adapters import tencent_spot as tspot
from quant_orchestrator.paper import fees
from quant_orchestrator.watch import brain, costs, engine as eng, history, indicators, journal, llm, notify, rules, server as srv, settings


def _cfg():
    cfg = copy.deepcopy(settings.DEFAULT)
    for p in cfg["profiles"]:
        p["historical_thresholds"] = dict(settings.DEFAULT_THRESHOLDS)
        p["calib"] = {}
    return cfg


TH = dict(settings.DEFAULT_THRESHOLDS)


# --------------------------------------------------------------------------- #
# 指标
# --------------------------------------------------------------------------- #
def _minutes(closes, vols=None, start="2026-11-11 09:31", prev_day=True):
    n = len(closes)
    vols = vols or [1000.0] * n
    df = pd.DataFrame({"datetime": pd.date_range(start, periods=n, freq="1min"), "close": closes,
                       "volume": vols, "amount": [c * v for c, v in zip(closes, vols)]})
    if prev_day:   # 前一天最后一分钟，给出昨收 = 10
        df = pd.concat([pd.DataFrame({"datetime": [pd.Timestamp("2026-11-10 15:00")], "close": [10.0],
                                      "volume": [1000.0], "amount": [10000.0]}), df], ignore_index=True)
    return df


def test_vwap_is_amount_over_volume_and_resets_daily():
    d = indicators.add(_minutes([10.0, 11.0], vols=[100.0, 300.0]))
    today = d[d["day"] == pd.Timestamp("2026-11-11").date()]
    assert today["vwap"].iloc[-1] == pytest.approx((10 * 100 + 11 * 300) / 400)
    assert today["chg"].iloc[-1] == pytest.approx(0.10)       # 昨收 10 → 11


def test_index_vwap_is_plain_average():
    d = indicators.add(_minutes([100.0, 102.0, 104.0], vols=[1, 1e9, 1]), is_index=True)
    assert d["vwap"].iloc[-1] == pytest.approx(102.0)


def test_rsi_low_after_straight_selloff_and_stabilized_flag():
    closes = [10.0 - 0.02 * i for i in range(15)] + [9.72]
    d = indicators.add(_minutes(closes))
    assert d["rsi"].iloc[-2] < 10
    assert not d["stabilized"].iloc[-2]          # 还在创新低
    assert d["stabilized"].iloc[-1]              # 不再下跌、高于此前 3 分钟最低


def test_cross_up_vwap_only_on_the_crossing_minute():
    d = indicators.add(_minutes([10.0, 9.9, 9.8, 10.2, 10.3]))
    today = d[d["day"] == pd.Timestamp("2026-11-11").date()].reset_index(drop=True)
    crosses = today.index[today["cross_up_vwap"]].tolist()
    assert crosses == [3]


def test_store_high_low_gaps_are_filled_with_close():
    """历史库有高低点、腾讯当日分时没有 —— 拼接后当日高低点不能是空的（实测踩过）。"""
    prev = pd.DataFrame({"datetime": [pd.Timestamp("2026-11-10 15:00")], "close": [10.0], "high": [10.1],
                         "low": [9.9], "volume": [1.0], "amount": [10.0]})
    today = _minutes([10.2, 10.1], prev_day=False)
    d = indicators.add(pd.concat([prev, today], ignore_index=True))
    assert d["day_high"].notna().all() and d["pullback"].notna().all()


def test_from_tencent_converts_cumulative_volume():
    m = pd.DataFrame({"time": ["0930", "0931", "1530"], "price": [10.0, 10.1, 10.1],
                      "cum_volume": [10.0, 30.0, 30.0], "cum_amount": [1e4, 3.02e4, 3.02e4]})
    out = indicators.from_tencent(m, "2026-11-11")
    assert len(out) == 2                          # 15:00 之后的盘后数据丢掉
    assert out["volume"].tolist() == [1000.0, 2000.0]   # 手 → 股，累计 → 每分钟


def test_from_tencent_keeps_share_volume_for_star_anchor():
    m = pd.DataFrame({"time": ["0930", "0931", "1500"],
                      "price": [900.0, 905.0, 904.8],
                      "cum_volume": [100.0, 300.0, 500.0],
                      "cum_amount": [90000.0, 271000.0, 452400.0]})
    out = indicators.from_tencent(m, "2026-11-17")
    assert out["volume"].tolist() == [100.0, 200.0, 200.0]
    assert out["amount"].tolist() == [90000.0, 181000.0, 181400.0]
    ind = indicators.add(out)
    assert ind["vwap"].iloc[-1] == pytest.approx(904.8)


def test_daily_digest_is_idempotent_after_restart(tmp_path):
    cfg = _cfg()
    db = journal.conn(tmp_path / "digest.db")
    journal.add_push_log(db, "2026-11-17 15:05:01", "📊 2026-11-17 做T日小结",
                         [{"channel": "QQ邮箱", "ok": True, "error": "", "ms": 100}])
    e = eng.Engine(cfg, db=db)
    assert e._daily_digest_already_sent("2026-11-17") is True
    assert e._daily_digest_already_sent("2026-11-18") is False


def test_daily_digest_claim_is_atomic_and_failure_can_retry(tmp_path):
    db = journal.conn(tmp_path / "digest_claim.db")
    now = datetime(2026, 11, 17, 15, 5)
    date, title = "2026-11-17", "📊 2026-11-17 做T日小结"
    assert journal.claim_daily_digest(db, date, title, "body", now) is True
    assert journal.claim_daily_digest(db, date, title, "body", now) is False   # 发送中，不能并发抢
    journal.finish_daily_digest(db, date, False, "smtp timeout", now)
    assert journal.daily_digest(db, date)["state"] == "failed"
    assert journal.claim_daily_digest(db, date, title, "body", now + timedelta(seconds=1)) is True
    journal.finish_daily_digest(db, date, True, "", now + timedelta(seconds=2))
    row = journal.daily_digest(db, date)
    assert row["state"] == "sent" and row["sent_at"]
    assert journal.claim_daily_digest(db, date, title, "body", now + timedelta(minutes=10)) is False


def test_daily_digest_end_of_day_sends_once_across_two_engines(tmp_path, monkeypatch):
    from quant_orchestrator.watch import replay

    sent = []
    monkeypatch.setattr(notify, "send", lambda cfg, msg, only=None: sent.append(msg) or [])
    monkeypatch.setattr(history, "calibrate", lambda cfg, fetch=True, snapshot_loader=None: {})
    monkeypatch.setattr(replay, "grade_forwards", lambda *a, **k: None)
    db = journal.conn(tmp_path / "digest_two_engines.db")
    journal.add_signal(
        db, ts="2026-11-17 10:00:00", date="2026-11-17", code="002555", name="三七互娱",
        op="急跌错杀", side="BUY_T", price=16.0, target=16.18, stop=15.76,
        approved=1, graded=0, state="PENDING", cost_pct=0.003,
    )
    e1, e2 = eng.Engine(_cfg(), db=db), eng.Engine(_cfg(), db=db)
    try:
        e1.new_day("2026-11-17")
        e2.new_day("2026-11-17")
        e1.grade_date = lambda date: (1, 1)
        e2.grade_date = lambda date: (1, 1)
        e1.end_of_day(datetime(2026, 11, 17, 15, 6))
        e2.end_of_day(datetime(2026, 11, 17, 15, 7))
        assert sum("做T日小结" in m["title"] for m in sent) == 1
        assert journal.daily_digest(db, "2026-11-17")["state"] == "sent"
    finally:
        e1.close()
        e2.close()


def test_digest_upgrade_seeds_sent_baseline_from_push_log(tmp_path):
    db = journal.conn(tmp_path / "digest_seed.db")
    title = "📊 2026-11-17 做T日小结"
    journal.add_push_log(db, "2026-11-17 15:05:01", title,
                         [{"channel": "Server酱", "ok": True, "error": "", "ms": 80}])
    seeded = journal.seed_daily_digest_from_push_log(db, "2026-11-17", title, "historical body")
    assert seeded and seeded["state"] == "sent"
    assert journal.claim_daily_digest(db, "2026-11-17", title, "historical body",
                                      datetime(2026, 11, 17, 20, 40)) is False


def test_minute_fetch_falls_back_when_web_host_is_blocked(monkeypatch):
    calls = []

    def fake(url, encoding="utf-8", timeout=5):
        calls.append(url)
        if "//ifzq.gtimg.cn" in url:              # 主域名被 501 拦截
            raise OSError("HTTP 501")
        return json.dumps({"data": {"sz002555": {"data": {
            "date": "20261112", "data": ["0930 15.90 100 159000"]}}}})

    monkeypatch.setattr(tspot, "_http_get", fake)
    df = tspot.fetch_intraday_minutes("002555")
    assert df is not None and df.attrs["date"] == "20261112"
    assert len(calls) == 2 and "//web.ifzq.gtimg.cn" in calls[1]


# --------------------------------------------------------------------------- #
# AI 后端
# --------------------------------------------------------------------------- #
def test_local_magpie_needs_no_api_key(monkeypatch):
    monkeypatch.delenv("MAGPIE_API_KEY", raising=False)
    cfg = {"ai_base_url": "http://127.0.0.1:3425/v1", "ai_api_key_env": "MAGPIE_API_KEY"}
    assert llm.available(cfg) == (True, "")
    base, key, env_name = llm.resolve(cfg)
    assert base == "http://127.0.0.1:3425/v1" and key == "local" and env_name == "MAGPIE_API_KEY"


def test_remote_ai_still_requires_its_key(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    cfg = {"ai_base_url": "https://api.deepseek.com/v1", "ai_api_key_env": "DEEPSEEK_API_KEY"}
    ok, err = llm.available(cfg)
    assert not ok and "DEEPSEEK_API_KEY" in err


# --------------------------------------------------------------------------- #
# 三个算子
# --------------------------------------------------------------------------- #
BASE_ROW = dict(hm=1000, dev=0.0, rsi=50.0, chg=0.0, speed3=0.0, speed5=0.0, pullback=0.0, stabilized=True,
                cross_up_vwap=False, cross_up_ma=False, e_close=1.0, e_vwap=1.0, e_speed5=0.0, l_speed5=0.0,
                l_speed3=0.0, l_chg=0.0, l_vol_ratio3=1.0, l_pullback=0.0, i_speed5=0.0)


def _fire(**kw):
    a = pd.DataFrame([{**BASE_ROW, **kw}])
    r = rules.evaluate(a, TH, _cfg()).iloc[0]
    return rules.fired(r)


def test_op1_panic_dip_fires_only_with_safe_environment():
    ok = dict(dev=-0.016, rsi=20, e_close=1.01, e_vwap=1.0, l_speed5=0.001, stabilized=True)
    assert _fire(**ok) == ["急跌错杀"]
    assert _fire(**{**ok, "e_close": 0.99}) == []          # 行业 ETF 跌破均线：可能是系统性下跌
    assert _fire(**{**ok, "l_speed5": -0.01}) == []        # 龙头在跳水
    assert _fire(**{**ok, "stabilized": False}) == []      # 还在创新低：不接飞刀
    assert _fire(**{**ok, "rsi": 40}) == []


def test_op2_leader_burst_catchup():
    ok = dict(l_vol_ratio3=3.5, l_speed3=0.025, l_chg=0.04, chg=0.015, e_speed5=0.002, e_close=1.01, e_vwap=1.0,
              cross_up_vwap=True)
    assert _fire(**ok) == ["龙头补涨"]
    assert _fire(**{**ok, "chg": 0.03}) == []              # 落后龙头不到 2%
    assert _fire(**{**ok, "cross_up_vwap": False}) == []   # 还没转强
    assert _fire(**{**ok, "cross_up_vwap": False, "cross_up_ma": True}) == ["龙头补涨"]


def test_op3_pulse_exhaustion_sell():
    ok = dict(dev=0.02, l_pullback=-0.02, pullback=-0.002)
    assert _fire(**ok) == ["脉冲衰竭"]
    assert _fire(**{**ok, "l_pullback": -0.005, "e_speed5": 0.001}) == []   # 龙头没回落、ETF 没拐头
    assert _fire(**{**ok, "pullback": -0.01}) == []          # 已经从高位回落了


def test_time_windows_and_no_buy_after():
    assert _fire(hm=1100, dev=0.02, l_pullback=-0.02) == []   # 10:45~13:00 垃圾时间
    assert _fire(hm=1425, dev=-0.016, rsi=20, e_close=1.01) == []   # 14:20 窗口外
    cfg = _cfg()
    cfg["windows"] = ["09:35-14:50"]
    a = pd.DataFrame([{**BASE_ROW, "hm": 1435, "dev": -0.016, "rsi": 20, "e_close": 1.01}])
    assert not rules.evaluate(a, TH, cfg)["op_急跌错杀"].iloc[0]   # 14:30 后严禁开新仓做正T


def test_checks_report_each_condition_for_the_ui():
    row = pd.Series({**BASE_ROW, "dev": -0.016, "rsi": 20, "e_close": 1.01})
    c = rules.checks(row, TH, _cfg(), bid_support=True)
    labels = [x["label"] for x in c["急跌错杀"]]
    assert "偏离分时均线" in labels and "买盘托单" in labels
    assert all(x["ok"] for x in c["急跌错杀"])


# --------------------------------------------------------------------------- #
# 对账（PDF 纪律：+1.1% / -1.5% / 14:52）
# --------------------------------------------------------------------------- #
def _day(closes, highs=None, lows=None, start="2026-11-11 10:00"):
    n = len(closes)
    d = pd.DataFrame({"datetime": pd.date_range(start, periods=n, freq="1min"), "close": closes,
                      "high": highs or closes, "low": lows or closes})
    d["hm"] = d["datetime"].dt.hour * 100 + d["datetime"].dt.minute
    return d


def test_outcome_target_first():
    o = history.outcome(_day([10.0, 10.05, 10.12, 9.8]), 0, "BUY_T", 0.011, 0.015, 1452, 0.0015)
    assert o["result"] == "止盈" and o["net"] == pytest.approx(0.011 - 0.0015) and o["minutes"] == 2


def test_outcome_stop_first_and_same_minute_is_conservative():
    o = history.outcome(_day([10.0, 9.84, 10.2]), 0, "BUY_T", 0.011, 0.015, 1452, 0.0015)
    assert o["result"] == "止损"
    both = history.outcome(_day([10.0, 10.0], highs=[10.0, 10.2], lows=[10.0, 9.8]), 0, "BUY_T", 0.011, 0.015, 1452, 0)
    assert both["result"] == "止损"


def test_outcome_sell_first_and_force_close():
    o = history.outcome(_day([10.0, 9.95, 9.88]), 0, "SELL_T", 0.011, 0.015, 1452, 0)
    assert o["result"] == "止盈"
    late = history.outcome(_day([10.0, 10.02, 10.03, 10.5], start="2026-11-11 14:50"), 0, "SELL_T",
                           0.011, 0.015, 1452, 0)
    assert late["result"] == "尾盘了结"                    # 14:53 那根不算
    assert late["gross"] == pytest.approx(1 - 10.03 / 10.0)


# --------------------------------------------------------------------------- #
# AI 裁判
# --------------------------------------------------------------------------- #
def _raw(**kw):
    d = {"action": "BUY_T", "confidence": 82, "target_profit": 1.1, "stop_loss": 1.5, "reason": "板块翻红属错杀"}
    d.update(kw)
    return json.dumps(d, ensure_ascii=False)


def test_referee_approves_matching_side_above_75():
    v = brain.parse(_raw(), "BUY_T", 75, 0.011, 0.015)
    assert v.approved and v.target_pct == pytest.approx(0.011) and v.stop_pct == pytest.approx(0.015)


def test_referee_low_score_is_forced_to_pass():
    v = brain.parse(_raw(confidence=74), "BUY_T", 75, 0.011, 0.015)
    assert not v.approved and "74" in v.note


def test_referee_opposite_side_is_pass():
    v = brain.parse(_raw(action="SELL_T"), "BUY_T", 75, 0.011, 0.015)
    assert not v.approved and "相反" in v.note


@pytest.mark.parametrize("tp,expected", [("+1.1%", 0.011), (0.011, 0.011), ("1.2", 0.012), (None, 0.011)])
def test_referee_percent_formats(tp, expected):
    v = brain.parse(_raw(target_profit=tp), "BUY_T", 75, 0.011, 0.015)
    assert v.target_pct == pytest.approx(expected)


def test_referee_absurd_levels_fall_back_to_defaults():
    v = brain.parse(_raw(target_profit=8, stop_loss=0.1), "BUY_T", 75, 0.011, 0.015)
    assert v.approved and (v.target_pct, v.stop_pct) == (0.011, 0.015)


def test_referee_non_json():
    assert not brain.parse("看起来可以买", "BUY_T", 75, 0.011, 0.015).approved


def test_context_contains_history_and_anchors():
    p = _cfg()["profiles"][0]
    row = {"dev": -0.015, "chg": -0.012, "rsi": 22, "l_chg": 0.025, "e_chg": 0.008, "i_chg": 0.002}
    chk = rules.checks(pd.Series({**BASE_ROW, **row}), TH, _cfg())["急跌错杀"]
    stat = {"n": 18, "wins": 14, "win_rate": 14 / 18, "avg_minutes": 28, "avg_net": 0.004, "days": 60}
    ctx = brain.build_context("10:12", p, "急跌错杀", "BUY_T", row, chk, stat, {"最新价": 16.0}, [], TH)
    assert "触发 18 次" in ctx and "胜率 78%" in ctx and "巨人网络" in ctx and "游戏ETF华夏" in ctx


# --------------------------------------------------------------------------- #
# 状态机
# --------------------------------------------------------------------------- #
@pytest.fixture
def engine(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(notify, "send", lambda cfg, msg, only=None: sent.append(msg) or [])
    monkeypatch.setattr(history, "load_store", lambda s: None)
    e = eng.Engine(_cfg(), db=journal.conn(tmp_path / "t.db"))
    e.new_day("2026-11-11")
    e.quotes = {"002555": {"最新价": 16.00}}
    e.sent = sent
    return e


def _approve(e, side="BUY_T", score=82, now=datetime(2026, 11, 11, 10, 0, 0), fired=None):
    r = e.rt["002555"]
    op = "急跌错杀" if side == "BUY_T" else "脉冲衰竭"
    r.fired = [op] if fired is None else list(fired)
    v = brain.Verdict(action=side, confidence=score, target_pct=0.011, stop_pct=0.015, reason="错杀")
    res = {"op": op, "side": side, "ctx": "", "raw": "{}", "err": "",
           "verdict": v, "stat": {"n": 3, "win_rate": 0.67}, "row": {"dev": -0.015, "chg": -0.01, "l_chg": 0.01},
           "trigger_price": 16.0, "asked_at": now, "day": "2026-11-11", "elapsed_ms": 100}
    return r, e.on_verdict(r, res, now)


def test_approved_signal_goes_pending_and_pushes_card(engine):
    r, sid = _approve(engine)
    assert r.state == "PENDING" and r.pending["target"] == pytest.approx(16.18)
    assert r.pending["stop"] == pytest.approx(15.76)
    assert "正T低吸信号" in engine.sent[-1]["title"]
    assert journal.get_signal(engine.db, sid)["state"] == "PENDING"


def test_pass_verdict_stays_idle_and_is_recorded(engine):
    r, sid = _approve(engine, score=60)
    r2 = engine.rt["002555"]
    v = brain.Verdict(action="PASS", confidence=60, reason="疑似利空")
    engine.on_verdict(r2, {"op": "急跌错杀", "side": "BUY_T", "ctx": "", "raw": "{}", "err": "", "verdict": v,
                           "stat": None, "row": {}}, datetime(2026, 11, 11, 10, 5))
    rows = journal.signals_on(engine.db, "2026-11-11", "002555")
    assert rows[-1]["state"] == "PASS" and rows[-1]["approved"] == 0


def test_pending_expires_after_3_minutes(engine):
    r, sid = _approve(engine)
    engine.manage(datetime(2026, 11, 11, 10, 2, 59))
    assert r.state == "PENDING"
    engine.manage(datetime(2026, 11, 11, 10, 3, 1))
    assert r.state == "IDLE" and journal.get_signal(engine.db, sid)["state"] == "未确认"


def test_confirm_then_target_hit_is_done_for_today(engine):
    r, sid = _approve(engine)
    assert engine.confirm(sid, 15.98, 3000, now=datetime(2026, 11, 11, 10, 0, 30)) == "ok"
    assert r.state == "IN_POSITION" and r.position["target"] == pytest.approx(round(15.98 * 1.011, 2))
    engine.quotes["002555"]["最新价"] = 16.16
    engine.manage(datetime(2026, 11, 11, 10, 30))
    assert r.state == "DONE_TODAY"
    assert journal.get_signal(engine.db, sid)["state"] == "止盈"
    assert "止盈" in engine.sent[-1]["title"]


def test_buy_stop_is_hard_even_without_leader_dive(engine):
    """PDF 的 -1.5% 是硬止损：龙头没跳水也要认亏，不能把亏损拖到尾盘（D-032 2A 触发后进入待确认平仓，确认后落库止损）。"""
    r, sid = _approve(engine)
    engine.confirm(sid, 16.0, now=datetime(2026, 11, 11, 10, 0, 30))
    engine.quotes["002555"]["最新价"] = 15.70
    r.row["l_speed5"] = 0.002                      # 龙头还在涨
    engine.manage(datetime(2026, 11, 11, 10, 30))
    assert r.state == "IN_POSITION" and r.position["pending_close"]["reason"] == "止损"
    assert "止损" in engine.sent[-1]["title"]
    assert engine.close_manual(sid, 15.70, now=datetime(2026, 11, 11, 10, 31)) == "ok"
    assert r.state == "DONE_TODAY" and journal.get_signal(engine.db, sid)["state"] == "止损"


def test_force_close_at_1452(engine):
    # 默认开启三段式跨日护栏：14:52 未破硬止损的幸存单留仓跨日并推送提醒，不强平
    r, sid = _approve(engine)
    engine.confirm(sid, 16.0, now=datetime(2026, 11, 11, 10, 0, 30))
    engine.quotes["002555"]["最新价"] = 16.05
    engine.manage(datetime(2026, 11, 11, 14, 51))
    assert r.state == "IN_POSITION" and not r.position.get("overnight_notified")
    engine.manage(datetime(2026, 11, 11, 14, 52))
    assert r.state == "IN_POSITION" and journal.get_signal(engine.db, sid)["state"] == "IN_POSITION"
    assert r.position["overnight_notified"] is True
    assert "留仓跨日接回" in engine.sent[-1]["title"]

    # 关闭跨日开关时：保持 14:52 尾盘强平了结行为
    engine.cfg["overnight_hold_enabled"] = False
    engine.manage(datetime(2026, 11, 11, 14, 52))
    assert r.state == "DONE_TODAY" and journal.get_signal(engine.db, sid)["state"] == "尾盘了结"


def _stub_eval(engine, monkeypatch, now, fired=("急跌错杀",)):
    """让 evaluate 走到 AI 调用决策：给四路新鲜 frame，规则结果直接桩掉。"""
    for sym in ("002555", "002558", "sz159869", "sh000300"):
        engine.frames[sym] = pd.DataFrame({"datetime": [pd.Timestamp(now) - pd.Timedelta(seconds=30)]})
    df = pd.DataFrame({"datetime": [pd.Timestamp(now)], "close": [16.0], "vwap": [16.2],
                       "volume": [1e4], "l_chg": [0.0], "hm": [1005], "dev": [-0.02]})
    monkeypatch.setattr(rules, "align", lambda *fr: None)
    monkeypatch.setattr(rules, "evaluate", lambda *a, **k: df)
    monkeypatch.setattr(rules, "checks", lambda *a, **k: {})
    monkeypatch.setattr(rules, "fired", lambda row: list(fired))


def test_dismiss_and_daily_signal_cap(engine, monkeypatch):
    r, sid = _approve(engine)
    assert engine.dismiss(sid, now=datetime(2026, 11, 11, 10, 0, 30)) == "ok" and r.state == "IDLE"
    assert r.signal_count == 1
    engine.cfg["max_signals_per_day"] = 1
    now = datetime(2026, 11, 11, 10, 10)
    _stub_eval(engine, monkeypatch, now)
    called = []
    engine.wake_ai = lambda *a, **k: called.append(a)
    engine.evaluate(now, allow_ai=True)
    assert called == []                              # 今天已经推过 1 次，到上限


def test_ai_budget_and_cooldown_gate_wakes(engine, monkeypatch):
    now = datetime(2026, 11, 11, 10, 10)
    _stub_eval(engine, monkeypatch, now)
    called = []
    engine.wake_ai = lambda *a, **k: called.append(a)
    r = engine.rt["002555"]
    engine.cfg["max_ai_calls_per_day"] = 1
    engine.ai_calls = 1
    engine.evaluate(now, allow_ai=True)
    assert called == []                              # 全局 AI 预算用完
    engine.cfg["max_ai_calls_per_day"] = 20
    engine.ai_calls = 0
    r.last_wake["急跌错杀"] = now - timedelta(minutes=5)
    r.last_error["急跌错杀"] = False
    engine.evaluate(now, allow_ai=True)
    assert called == []                              # 成功审核后 10 分钟内不重复问
    r.last_wake["急跌错杀"] = now - timedelta(minutes=11)
    engine.evaluate(now, allow_ai=True)
    assert len(called) == 1


def test_restart_restores_today_counts(engine, tmp_path):
    r, sid = _approve(engine)
    engine.confirm(sid, 16.0, now=datetime(2026, 11, 11, 10, 0, 30))
    e2 = eng.Engine(_cfg(), db=engine.db)
    e2.new_day("2026-11-11")
    assert e2.rt["002555"].signal_count == 1 and e2.rt["002555"].t_count == 1


def test_restart_restores_open_position_and_keeps_stop_guard(engine):
    r, sid = _approve(engine)
    engine.confirm(sid, 16.0, now=datetime(2026, 11, 11, 10, 0, 30))
    e2 = eng.Engine(_cfg(), db=engine.db)
    e2.new_day("2026-11-11")
    r2 = e2.rt["002555"]
    assert r2.state == "IN_POSITION" and r2.position["fill"] == pytest.approx(16.0)
    e2.quotes = {"002555": {"最新价": 15.70}}
    e2.manage(datetime(2026, 11, 11, 10, 30))
    assert r2.state == "IN_POSITION" and r2.position["pending_close"]["reason"] == "止损"
    assert e2.close_manual(sid, 15.70, now=datetime(2026, 11, 11, 10, 31)) == "ok"
    assert r2.state == "DONE_TODAY" and journal.get_signal(engine.db, sid)["state"] == "止损"


def test_restart_restores_pending_confirmation(engine):
    r, sid = _approve(engine)
    e2 = eng.Engine(_cfg(), db=engine.db)
    e2.new_day("2026-11-11")
    r2 = e2.rt["002555"]
    assert r2.state == "PENDING" and r2.pending["id"] == sid
    assert e2.confirm(sid, 16.0, now=datetime(2026, 11, 11, 10, 0, 30)) == "ok"


def test_api_state_serializes_pending_expiry(engine):
    from fastapi.testclient import TestClient
    from quant_orchestrator.watch import server

    _approve(engine)
    client = TestClient(server.create_app(engine.cfg, engine=engine, start_engine=False))
    r = client.get("/api/state")
    assert r.status_code == 200
    assert r.json()["stocks"][0]["pending"]["expires_dt"] == "2026-11-11 10:03:00"


def test_force_close_alerts_even_when_quote_is_stale(engine):
    r, sid = _approve(engine)
    engine.confirm(sid, 16.0, now=datetime(2026, 11, 11, 10, 0, 30))
    engine.quotes["002555"].update({"最新价": 16.05, "时间": "20261111145000"})
    engine.manage(datetime(2026, 11, 11, 14, 52))
    assert r.state == "IN_POSITION" and r.position["overnight_notified"] is True
    assert "行情快照已过期" in engine.sent[-1]["text"]

    engine.cfg["overnight_hold_enabled"] = False
    engine.manage(datetime(2026, 11, 11, 14, 52))
    assert r.state == "DONE_TODAY" and journal.get_signal(engine.db, sid)["state"] == "尾盘了结"
    assert "行情快照已过期" in engine.sent[-1]["text"]


def test_manual_ask_exception_does_not_leave_ai_busy(engine, monkeypatch):
    monkeypatch.setattr(eng.feed, "news", lambda *a, **k: [])
    monkeypatch.setattr(brain, "build_context",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("news boom")))
    r = engine.rt["002555"]
    r.checks = {"急跌错杀": [{"label": "x", "ok": True, "shown": "", "need": ""}]}
    r.row = dict(BASE_ROW)
    assert engine.ask_now("002555") == "ok"
    assert not r.ai_busy and not engine.ai_available and "boom" in engine.last_ai_error


def test_ai_job_exception_clears_busy_and_enters_cooldown(engine, monkeypatch):
    monkeypatch.setattr(eng.feed, "news", lambda *a, **k: [])
    monkeypatch.setattr(brain, "build_context",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    r = engine.rt["002555"]
    r.fired = ["急跌错杀"]
    engine.wake_ai(r, "急跌错杀", pd.Series(BASE_ROW), datetime(2026, 11, 11, 10, 0))
    engine.futures[0][1].result(timeout=5)
    engine.collect(now=datetime(2026, 11, 11, 10, 0, 5))
    assert not r.ai_busy and not engine.ai_available
    assert "boom" in engine.last_ai_error and r.last_error["急跌错杀"] is True


def test_collect_uses_the_same_injected_clock_as_wake_ai(engine, monkeypatch):
    """回放/注入时钟时，collect 不能用主机时间把 AI 结果判成跨日或超时。"""
    engine.new_day("2026-03-02")                      # 故意避开主机日期，旧实现会按跨日丢弃
    monkeypatch.setattr(eng.feed, "news", lambda *a, **k: [])
    monkeypatch.setattr(brain, "build_context", lambda *a, **k: "ctx")
    monkeypatch.setattr(brain, "ask", lambda *a, **k: (
        json.dumps({"action": "BUY_T", "confidence": 85, "target_profit": 0.011,
                    "stop_loss": 0.015, "reason": "ok"}), ""))
    r = engine.rt["002555"]
    r.row = dict(BASE_ROW)
    r.fired = ["急跌错杀"]
    asked = datetime(2026, 3, 2, 10, 0)
    engine.wake_ai(r, "急跌错杀", pd.Series(BASE_ROW), asked)
    engine.futures[0][1].result(timeout=5)
    engine.collect(now=asked + timedelta(seconds=20))
    assert r.state == "PENDING"
    assert journal.signals_on(engine.db, "2026-03-02", "002555")[-1]["approved"] == 1


# --------------------------------------------------------------------------- #
# P0 回归：数据的真伪、实时性与成本
# --------------------------------------------------------------------------- #
def test_bid_support_missing_book_is_unknown_not_true():
    assert eng.bid_support({}) is None
    assert eng.bid_support({"五档": {"买": [], "卖": [("16.0", 100)]}}) is None
    assert eng.bid_support({"五档": {"买": [("15.99", 0)], "卖": [("16.0", 0)]}}) is None
    assert eng.bid_support({"五档": {"买": [("15.99", 300)], "卖": [("16.0", 100)]}}) is True
    assert eng.bid_support({"五档": {"买": [("15.99", 100)], "卖": [("16.0", 300)]}}) is False


def test_live_operator_requires_bid_support():
    a = pd.DataFrame([{**BASE_ROW, "dev": -0.016, "rsi": 20, "e_close": 1.01}])
    assert not rules.evaluate(a, TH, _cfg(), bid_support=None, require_bid=True)["op_急跌错杀"].iloc[0]
    assert not rules.evaluate(a, TH, _cfg(), bid_support=False, require_bid=True)["op_急跌错杀"].iloc[0]
    assert rules.evaluate(a, TH, _cfg(), bid_support=True, require_bid=True)["op_急跌错杀"].iloc[0]


def test_trading_day_latch_requires_today_timestamp_after_0935(engine, monkeypatch):
    monkeypatch.setattr(eng.feed, "quote_date", lambda q: q.get("_d"))
    engine.trading_day = None
    engine.apply_quotes({"x": {"_d": "2026-11-10"}}, datetime(2026, 11, 11, 9, 34))
    assert engine.trading_day is None                 # 盘前不猜
    engine.apply_quotes({"x": {"_d": ""}}, datetime(2026, 11, 11, 9, 40))
    assert engine.trading_day is None                 # 缺时间戳不判休市
    engine.apply_quotes({"x": {"_d": "2026-11-10"}}, datetime(2026, 11, 11, 9, 41))
    assert engine.trading_day is False
    engine.apply_quotes({"x": {"_d": "2026-11-11"}}, datetime(2026, 11, 11, 9, 42))
    assert engine.trading_day is True                 # 一旦见到今天，锁死是交易日
    engine.apply_quotes({"x": {"_d": "2026-11-10"}}, datetime(2026, 11, 11, 9, 43))
    assert engine.trading_day is True


def test_frame_fresh_rejects_future_timestamps(engine):
    now = datetime(2026, 11, 11, 10, 10)
    future = pd.DataFrame({"datetime": [pd.Timestamp("2026-11-11 10:20")]})
    assert not engine._frame_fresh(future, now)
    # 腾讯分时把进行中的一分钟标成下一分钟：09:40:20 的最后一根是 0941，不能判过期。
    next_minute = pd.DataFrame({"datetime": [pd.Timestamp("2026-11-11 10:10:40")]})
    assert engine._frame_fresh(next_minute, now)


def test_apply_minutes_discards_a_previous_session(engine):
    m = pd.DataFrame({"time": ["0930"], "price": [10.0], "cum_volume": [1.0], "cum_amount": [10.0]})
    m.attrs["date"] = "20261110"                    # 接口返回了昨天的分时
    engine.apply_minutes({"002555": m})
    assert "002555" not in engine.frames


def test_stale_quote_blocks_evaluate_and_verdict(engine):
    engine.quotes["002555"]["时间"] = "20261111100000"
    now = datetime(2026, 11, 11, 10, 30)            # 快照已经 30 分钟没更新
    for sym in ("002555", "002558", "sz159869", "sh000300"):
        engine.frames[sym] = pd.DataFrame({"datetime": [pd.Timestamp(now) - pd.Timedelta(seconds=30)]})
    r = engine.rt["002555"]
    engine.evaluate(now, allow_ai=True)
    assert r.stale and r.fired == []
    r, sid = _approve(engine, now=now)
    assert r.state == "IDLE"
    assert "过期" in journal.get_signal(engine.db, sid)["ai_note"]


def test_evaluate_fails_closed_on_stale_minutes(engine):
    r = engine.rt["002555"]
    now = datetime(2026, 11, 11, 10, 10)
    for sym in ("002555", "002558", "sz159869", "sh000300"):
        engine.frames[sym] = pd.DataFrame({"datetime": [pd.Timestamp("2026-11-11 10:00")]})
    r.fired = ["急跌错杀"]
    r.checks = {"急跌错杀": [{"label": "x", "ok": True}]}
    engine.evaluate(now, allow_ai=True)
    assert r.stale and r.fired == [] and r.checks == {}


def test_pending_expires_without_any_quote(engine):
    r, sid = _approve(engine)
    engine.quotes.clear()
    engine.manage(datetime(2026, 11, 11, 10, 3, 1))
    assert r.state == "IDLE" and journal.get_signal(engine.db, sid)["state"] == "未确认"


def test_confirm_rejects_expired_signal(engine):
    r, sid = _approve(engine)
    assert "过期" in engine.confirm(sid, 16.0, now=datetime(2026, 11, 11, 10, 3, 1))
    assert r.state == "IDLE" and journal.get_signal(engine.db, sid)["state"] == "未确认"


def test_dismiss_expired_signal_is_not_recorded_as_give_up(engine):
    r, sid = _approve(engine)
    assert "过期" in engine.dismiss(sid, now=datetime(2026, 11, 11, 10, 3, 1))
    assert r.state == "IDLE" and journal.get_signal(engine.db, sid)["state"] == "未确认"


def test_on_verdict_rejects_price_drift_and_lost_operator(engine):
    engine.quotes["002555"]["最新价"] = 16.1          # 0.625% > 0.50% 自动追价上限
    r, sid = _approve(engine)
    assert r.state == "IDLE"
    assert "漂移" in journal.get_signal(engine.db, sid)["ai_note"]
    assert r.verdict["can_force_confirm"] is True
    engine.quotes["002555"]["最新价"] = 16.0
    r, sid = _approve(engine, fired=[])               # AI 返回时算子已经消失（跨分钟波动）
    assert r.state == "IDLE"
    assert "不再成立" in journal.get_signal(engine.db, sid)["ai_note"]
    assert r.verdict["can_force_confirm"] is True


def test_confirm_uses_actual_fill_notional_for_cost(engine):
    r, sid = _approve(engine)
    assert engine.confirm(sid, 10.0, 500, now=datetime(2026, 11, 11, 10, 0, 30)) == "ok"
    s = journal.get_signal(engine.db, sid)
    assert s["notional"] == pytest.approx(5000.0)
    # D-030 真实万五最低5元 + 印花税万五 + 过户费万0.2：5000元往返 10+2.5+0.1 = 12.6元 (0.252%)
    assert s["cost_pct"] == pytest.approx(costs.round_trip_pct(engine.cfg, 10.0, 500, code="002555"))
    assert s["cost_pct"] > costs.round_trip_pct(engine.cfg, 10.0, 2000, code="002555")  # 5元最低佣金导致小单费率更高


def test_confirm_rejects_size_whose_cost_eats_the_target(engine):
    r, sid = _approve(engine)
    msg = engine.confirm(sid, 10.0, 100, now=datetime(2026, 11, 11, 10, 0, 30))
    assert "别做" in msg and "成本" in msg
    assert r.state == "PENDING"                       # 不清掉，让用户改股数或放弃
    assert journal.get_signal(engine.db, sid)["state"] == "PENDING"


def test_journal_migrates_old_db_and_reports_ungraded(tmp_path):
    p = tmp_path / "old.db"
    c = sqlite3.connect(p)
    c.execute("""CREATE TABLE signals (
        id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, date TEXT NOT NULL, code TEXT NOT NULL,
        name TEXT, op TEXT, side TEXT, price REAL, target REAL, stop REAL, valid_until TEXT,
        ai_action TEXT, ai_score INTEGER, ai_reason TEXT, ai_note TEXT, ai_raw TEXT, ai_error TEXT,
        context TEXT, hist_n INTEGER, hist_win REAL, approved INTEGER DEFAULT 0, pushed INTEGER DEFAULT 0,
        state TEXT, fill_price REAL, fill_at TEXT, close_price REAL, close_at TEXT, v_result TEXT,
        v_net REAL, v_minutes REAL, graded INTEGER DEFAULT 0)""")
    c.commit()
    c.close()
    c = journal.conn(p)
    cols = {r[1] for r in c.execute("PRAGMA table_info(signals)")}
    assert {"cost_pct", "notional", "shares", "ai_state", "asked_at", "ai_ms", "v_exit_json"} <= cols
    journal.add_signal(c, ts="2026-11-11 10:00:00", date="2026-11-11", code="002555",
                       name="三七互娱", approved=1, graded=0)
    assert "未对账 1 条" in journal.report(c)


def test_grade_date_uses_signal_entry_price(engine, monkeypatch):
    # 触发价 16.0，但当天随后只跌到 15.9：用分钟收盘价当成本会算成 0 附近，
    # 用真实推送价当成本才会算出正确的亏损（关闭隔夜护栏验证单日立即结算分支）。
    engine.cfg["overnight_hold_enabled"] = False
    day = _day([15.8, 15.9], start="2026-11-11 10:00").assign(volume=1.0)
    monkeypatch.setattr(history, "load_store", lambda s: day)
    sid = journal.add_signal(engine.db, ts="2026-11-11 10:00:00", date="2026-11-11", code="002555",
                             name="三七互娱", op="急跌错杀", side="BUY_T", price=16.0, target=16.18,
                             stop=15.76, approved=1, graded=0, state="PENDING", cost_pct=0.003)
    assert engine.grade_date("2026-11-11") == (1, 1)
    s = journal.get_signal(engine.db, sid)
    assert s["v_result"] == "尾盘了结" and s["graded"] == 1
    assert s["v_net"] == pytest.approx(15.9 / 16.0 - 1 - 0.003)


def test_grade_ungraded_catches_up_after_a_crash(engine, monkeypatch):
    day = _day([16.0, 16.18], start="2026-11-10 10:00").assign(volume=1.0)
    monkeypatch.setattr(history, "load_store", lambda s: day)
    sid = journal.add_signal(engine.db, ts="2026-11-10 10:00:00", date="2026-11-10", code="002555",
                             name="三七互娱", op="急跌错杀", side="BUY_T", price=16.0, target=16.18,
                             stop=15.76, approved=1, graded=0, state="PENDING", cost_pct=0.003)
    assert "完成 1/1" in engine.grade_ungraded()
    assert journal.get_signal(engine.db, sid)["graded"] == 1


def test_eod_only_finishes_when_all_signals_graded(engine, monkeypatch):
    _approve(engine)
    monkeypatch.setattr(history, "calibrate",
                        lambda cfg, fetch=True, snapshot_loader=None: (_ for _ in ()).throw(RuntimeError("校准接口挂了")))
    engine.grade_date = lambda date: (0, 1)
    engine.end_of_day(datetime(2026, 11, 11, 15, 6))
    assert engine.eod_done != "2026-11-11"            # 校准失败不影响重试，也不假装完成
    engine.end_of_day(datetime(2026, 11, 11, 15, 7))
    assert engine.eod_done != "2026-11-11"
    assert sum("做T日小结" in m["title"] for m in engine.sent) == 1   # 重试不能整晚重发日小结
    engine.grade_date = lambda date: (1, 1)
    engine.end_of_day(datetime(2026, 11, 11, 15, 8))
    assert engine.eod_done == "2026-11-11"


def test_calibrate_marks_out_of_sample_only_when_windows_disjoint(tmp_path, monkeypatch):
    cfg = _cfg()
    cfg["calib_days"], cfg["stats_days"] = 2, 2
    days = [datetime(2026, 11, 2).date() + timedelta(days=i) for i in range(5)]
    monkeypatch.setattr(history, "CALIB_PATH", tmp_path / "calib.json")
    monkeypatch.setattr(history, "replay_events", lambda *a, **k: [])

    def run(n_days):
        stock = pd.DataFrame({"day": days[:n_days], "hm": [1000] * n_days,
                              "dev": [-0.02, 0.0, 0.02, 0.01, -0.01][:n_days]})
        monkeypatch.setattr(history, "frames_for",
                            lambda p, n, min_bars=120: {k: stock for k in ("stock", "leader", "etf", "index")})
        monkeypatch.setattr(history.rules, "align", lambda *a: pd.DataFrame({"day": days[:n_days]}))
        return history.calibrate(cfg, fetch=False)["002555"]

    c = run(5)                                        # 4 天只够分开 2+2
    assert c["out_of_sample"] is True and c["days_available"] == 5
    assert c["days_thresholds"] == 2 and c["days_stats"] == 2
    c = run(4)                                        # 4 天正好 2+2
    assert c["out_of_sample"] is True
    c = run(3)                                        # 不够，退化成同一窗口
    assert c["out_of_sample"] is False and c["days_available"] == 3


# --------------------------------------------------------------------------- #
# 推送
# --------------------------------------------------------------------------- #
def _sig(side="BUY_T"):
    return {"name": "三七互娱", "code": "002555", "side": side, "op": "急跌错杀", "price": 16.0, "target": 16.18,
            "stop": 15.76, "dev": -0.0138, "spread": -0.023, "win_rate": 0.785, "hist_n": 18, "score": 82,
            "reason": "板块翻红属错杀", "valid_until": "10:15"}


def test_feishu_card_colors_and_fields():
    m = notify.signal_message(_sig())
    card = m["feishu"]["card"]
    assert m["feishu"]["msg_type"] == "interactive" and card["header"]["template"] == "red"
    text = json.dumps(card, ensure_ascii=False)
    assert "¥16.18" in text and "78%（18次样本）" in text and "82 / 100" in text
    assert notify.signal_message(_sig("SELL_T"))["feishu"]["card"]["header"]["template"] == "green"


def test_card_states_cost_basis_and_not_just_a_number():
    s = _sig()
    s.update(cost_pct=0.003, notional=20000)
    text = json.dumps(notify.signal_message(s), ensure_ascii=False)
    assert "0.30%" in text and "20,000" in text and "佣金" in text


def test_echo_survives_gbk_console(monkeypatch):
    """Windows 控制台 GBK 打印 emoji 会抛异常 —— 实测把推送整个打断过。"""
    calls = []
    real = builtins.print

    def fake_print(*a, **k):
        if not calls:
            calls.append(1)
            raise UnicodeEncodeError("gbk", "🎯", 0, 1, "illegal multibyte sequence")
        calls.append(a)
    monkeypatch.setattr(builtins, "print", fake_print)
    notify._echo("🎯 测试")
    monkeypatch.setattr(builtins, "print", real)
    assert len(calls) == 2


def test_targets_prefers_config_over_env(monkeypatch):
    monkeypatch.setenv("QO_PUSH_WECOM_WEBHOOK", "https://env")
    cfg = {"push": {"feishu_webhook": "https://cfg"}}
    assert notify.targets(cfg) == {"feishu_webhook": "https://cfg", "wecom_webhook": "https://env"}


def test_email_push_uses_qq_smtp(monkeypatch):
    sent = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout=10, **kw):
            sent["host"], sent["port"] = host, port
            assert kw["local_hostname"] == "[127.0.0.1]"
            assert kw["context"].check_hostname

        def login(self, user, code):
            sent["login"] = (user, code)

        def send_message(self, m):
            sent["to"], sent["subject"] = m["To"], m["Subject"]
            sent["body"] = m.get_body(preferencelist=("plain",)).get_content()
            sent["html"] = m.get_body(preferencelist=("html",)).get_content()

        def quit(self):
            sent["quit"] = True

    monkeypatch.setattr(notify.smtplib, "SMTP_SSL", FakeSMTP)
    cfg = {"push": {"email_user": "me@qq.com", "email_auth_code": "auth-code",
                    "email_to": "", "email_smtp_host": "smtp.qq.com", "email_smtp_port": 465}}
    assert notify.targets(cfg) == {"email": "me@qq.com"}
    res = notify.send(cfg, notify.plain_message("测试标题", "测试正文"), only="email")
    assert res[0]["ok"] and res[0]["channel"] == "QQ邮箱"
    assert sent["host"] == "smtp.qq.com" and sent["port"] == 465
    assert sent["login"] == ("me@qq.com", "auth-code")
    assert sent["to"] == "me@qq.com" and "测试正文" in sent["body"]
    assert sent["html"] and "测试正文" in sent["html"] and "QUANT·T0" in sent["html"]
    assert sent["quit"] is True


def test_email_signal_has_structured_html_and_short_subject():
    s = _sig()
    s.update(shares=1300, notional=20800, cost_pct=0.003)
    m = notify.signal_message(s)
    assert m["email_subject"] == "【正T低吸】三七互娱 002555 · ¥16.00 · AI 82"
    html = m["email_html"]
    assert "正T低吸 · 三七互娱 002555" in html
    assert "止盈/接回价" in html and "¥16.18" in html
    assert "止损价" in html and "¥15.76" in html
    assert "AI 判词" in html and "板块翻红属错杀" in html
    assert "现在要做的" in html and "1300 股" in html


def test_email_warn_has_review_callout():
    s = _sig()
    s.update(ai_approved=False, soft_reason="", score=58)
    m = notify.rule_warn_message(s)
    assert m["email_subject"] == "【规则预警】三七互娱 002555 · ¥16.00 · AI 58"
    html = m["email_html"]
    assert "规则已触发 · AI 评分不足，需人工判断" in html
    assert "忽略AI · 我已成交" in html
    assert "这不是自动放行信号" in html


# --------------------------------------------------------------------------- #
# 网页接口
# --------------------------------------------------------------------------- #
def test_api_state_is_valid_json_and_test_push_logs(engine):
    from fastapi.testclient import TestClient
    from quant_orchestrator.watch import server

    engine.rt["002555"].row = {"dev": float("nan")}
    client = TestClient(server.create_app(engine.cfg, engine=engine, start_engine=False))
    r = client.get("/api/state")
    assert r.status_code == 200
    json.loads(r.text)                                      # NaN 已被换成 null，浏览器能解析
    assert r.json()["stocks"][0]["row"]["dev"] is None
    t = client.post("/api/push/test", json={"code": "002555"})
    assert t.status_code == 200 and t.json()["result"] == "没有配置任何推送通道"
    log = client.get("/api/state").json()["push_log"]
    assert log and log[0]["channel"] == "终端"
    assert client.get("/").status_code == 200


def test_state_does_not_expose_email_addresses(engine):
    from fastapi.testclient import TestClient
    from quant_orchestrator.watch import server

    engine.cfg["push"].update({"email_user": "me@qq.com", "email_auth_code": "auth-code",
                               "email_to": "you@qq.com"})
    client = TestClient(server.create_app(engine.cfg, engine=engine, start_engine=False))
    pc = client.get("/api/state").json()["push_cfg"]
    assert pc["email_user"] == pc["email_to"] == pc["email_auth_code"] == "已配置"
    dumped = json.dumps(pc, ensure_ascii=False)
    assert "me@qq.com" not in dumped and "you@qq.com" not in dumped


def test_save_push_writes_only_push_section(tmp_path):
    path = tmp_path / "c.json"
    path.write_text(json.dumps({"windows": ["09:35-10:30"], "push": {}}), "utf-8")
    cfg = {"push": {}}
    settings.save_push(cfg, {"feishu_webhook": "https://x"}, path=path)
    on_disk = json.loads(path.read_text("utf-8"))
    assert on_disk["push"]["feishu_webhook"] == "https://x" and on_disk["windows"] == ["09:35-10:30"]


def test_load_merges_new_push_defaults_into_old_config(tmp_path):
    path = tmp_path / "c.json"
    path.write_text(json.dumps({"push": {"serverchan_key": "SCT-old"}}), "utf-8")
    cfg = settings.load(path, calib_path=tmp_path / "missing.json")
    assert cfg["push"]["serverchan_key"] == "SCT-old"
    assert cfg["push"]["email_smtp_host"] == "smtp.qq.com"
    assert cfg["push"]["email_smtp_port"] == 587


def test_reconstructed_operators_and_split_checks():
    # op1：ETF在均线下浅破（>= -0.40%，D-039）时若3分钟ETF与龙头已止跌则允许，深破或仍下跌则拒绝
    op1_base = dict(dev=-0.016, rsi=20, e_close=0.997, e_vwap=1.0, e_speed3=0.0006,
                    l_speed3=0.0005, l_speed5=-0.001, stabilized=True)
    assert _fire(**op1_base) == ["急跌错杀"]
    assert _fire(**{**op1_base, "e_close": 0.99}) == []
    assert _fire(**{**op1_base, "e_speed3": -0.001}) == []
    # op2：温和启动确认放宽但不能偏离均线过高追涨
    op2_base = dict(l_vol_ratio3=1.8, l_speed3=0.009, l_chg=0.02, chg=0.005,
                    e_speed3=0.002, e_close=1.01, e_vwap=1.0, speed3=0.003, dev=0.002)
    assert _fire(**op2_base) == ["龙头补涨"]
    assert _fire(**{**op2_base, "dev": 0.006}) == []
    # op3：拒绝在日内最高点盲卖（pullback==0），在 -0.8% 龙头回落时配合自身小回落触发
    op3_base = dict(dev=0.02, l_pullback=-0.009, pullback=-0.002)
    assert _fire(**op3_base) == ["脉冲衰竭"]
    assert _fire(**{**op3_base, "pullback": 0.0}) == []
    ch = rules.checks(pd.Series({**BASE_ROW, **op3_base, "e_speed3": 0.0}), TH, _cfg())
    labels = [x["label"] for x in ch["脉冲衰竭"]]
    assert any("龙头回落" in s for s in labels) and any("ETF" in s for s in labels)


def test_align_forward_fills_missing_anchor_bars_same_day_only():
    def _mk(times, vals):
        dt = pd.to_datetime(times)
        df = pd.DataFrame({
            "datetime": dt, "close": vals, "vwap": vals, "dev": 0.0, "chg": 0.0,
            "rsi": 50.0, "speed3": 0.0, "speed5": 0.0, "vol_ratio3": 1.0,
            "pullback": -0.001, "day_high": vals, "ma20_5m": vals,
            "cross_up_vwap": False, "cross_up_ma": False, "stabilized": True,
            "hm": [t.hour * 100 + t.minute for t in dt],
            "day": [t.strftime("%Y-%m-%d") for t in dt],
            "high": vals, "low": vals, "volume": 100.0,
        })
        return df

    s = _mk(["2026-11-12 09:40", "2026-11-12 09:41", "2026-11-13 09:40"], [10.0, 10.1, 10.2])
    l = _mk(["2026-11-12 09:40", "2026-11-12 09:41", "2026-11-13 09:40"], [20.0, 20.2, 20.4])
    e = _mk(["2026-11-12 09:40", "2026-11-13 09:41"], [1.2, 1.3])
    i = _mk(["2026-11-12 09:40", "2026-11-12 09:41", "2026-11-13 09:40"], [3000.0, 3001.0, 3010.0])
    a = rules.align(s, l, e, i)
    assert a.loc[1, "e_close"] == pytest.approx(1.2)        # 同日缺失分钟前向填充
    assert bool(a.loc[1, "e_cross_up_vwap"]) is False
    assert pd.isna(a.loc[2, "e_close"])                    # 不跨日向后或向前泄漏


def test_indicators_vol_ratio3_uses_rolling_20_baseline():
    times = pd.date_range("2026-11-13 09:31", periods=28, freq="1min")
    vols = [2000.0, 2000.0] + [10.0] * 23 + [30.0, 30.0, 30.0]
    df = pd.DataFrame({
        "datetime": times, "open": 10.0, "high": 10.0, "low": 10.0,
        "close": 10.0, "volume": vols, "amount": [v * 10.0 for v in vols],
    })
    out = indicators.add(df, prev_close_today=10.0)
    assert out["vol_ratio3"].iloc[-1] == pytest.approx(3.0, abs=0.1)


def test_engine_live_quote_high_low_updates_pullback(engine):
    now = datetime(2026, 11, 13, 10, 10)
    engine.new_day("2026-11-13")
    q = {
        s: {"最新价": 10.0, "最高": 10.10 if s == "002555" else 10.0, "最低": 9.95,
            "昨收": 10.0, "涨跌幅": 0.0, "买1量": 500, "卖1量": 100,
            "五档": {"买一量": 500, "卖一量": 100}, "时间": "20261113101000"}
        for s in settings.all_symbols(engine.cfg)
    }
    engine.apply_quotes(q, now)
    bars = pd.DataFrame({
        "time": [f"{1000 + k:04d}" for k in range(1, 11)],
        "price": [10.0] * 10,
        "cum_volume": [float(k * 100) for k in range(1, 11)],
        "cum_amount": [float(k * 1000.0) for k in range(1, 11)],
    })
    bars.attrs["date"] = "20261113"
    engine.apply_minutes({s: bars.copy() for s in settings.all_symbols(engine.cfg)})
    engine.evaluate(now, allow_ai=False)
    row = engine.rt["002555"].row
    assert row["day_high"] == pytest.approx(10.10)
    assert row["pullback"] == pytest.approx(10.0 / 10.10 - 1, abs=1e-6)


def test_calibrate_walk_forward_avoids_same_day_lookahead(tmp_path, monkeypatch):
    from quant_orchestrator.watch import history
    monkeypatch.setattr(history, "STORE", tmp_path)
    monkeypatch.setattr(history, "CALIB_PATH", tmp_path / "calib.json")

    def _day_df(date_str: str, peak_dev_bars: list[tuple[int, float, float]], prev_px: float = 10.0):
        t1 = pd.date_range(f"{date_str} 09:31", periods=120, freq="1min")
        t2 = pd.date_range(f"{date_str} 13:01", periods=120, freq="1min")
        times = t1.append(t2)
        closes = [prev_px] * len(times)
        highs = [prev_px] * len(times)
        for idx, c_px, h_px in peak_dev_bars:
            closes[idx] = c_px
            highs[idx] = h_px
        return pd.DataFrame({
            "datetime": times, "open": prev_px, "high": highs,
            "low": [min(prev_px, c) for c in closes], "close": closes,
            "volume": [100.0] * len(times), "amount": [c * 100.0 for c in closes],
        })

    # 前 4 天波动较大（vwap_bias_sell > +1.5%）；第 5 天先于 09:45 短暂偏离 +0.7%（high=10.10 回落 -0.2%）
    # 后全天平盘，把 5 天合并阈值拉低到 +0.6%~0.7%。逐日滚算下第 5 天仍用前 4 天阈值评判，不产生幽灵触发！
    days_s = []
    for d, spikes in [
        ("2026-11-09", [(i, 10.22, 10.24) for i in range(5, 50)]),
        ("2026-11-10", [(i, 10.22, 10.24) for i in range(5, 50)]),
        ("2026-11-11", [(i, 10.22, 10.24) for i in range(5, 50)]),
        ("2026-11-12", [(i, 10.22, 10.24) for i in range(5, 50)]),
        ("2026-11-13", [(14, 10.08, 10.10), (15, 10.06, 10.10)]),
    ]:
        days_s.append(_day_df(d, spikes))
    days_anchor = [_day_df(d, [(i, 10.10, 10.10) for i in range(5, 15)] + [(i, 9.90, 9.90) for i in range(15, 50)])
                   for d in ("2026-11-09", "2026-11-10", "2026-11-11", "2026-11-12", "2026-11-13")]
    pd.concat(days_s, ignore_index=True).to_parquet(tmp_path / f"{history.tsym('002555')}.parquet")
    for sym in ("002558", "sz159869", "sh000300"):
        pd.concat(days_anchor, ignore_index=True).to_parquet(tmp_path / f"{history.tsym(sym)}.parquet")

    cfg = _cfg()
    cfg["calib_days"] = 30
    cfg["stats_days"] = 60
    cfg["vwap_bias_cap"] = None
    calib = history.calibrate(cfg, fetch=False)
    c = calib["002555"]
    assert c["walk_forward"] is True and c["out_of_sample"] is False
    dates_triggered = [e["date"] for e in c["stats"]["脉冲衰竭"]["recent"]]
    assert "2026-11-13" not in dates_triggered


def test_ensure_calibrated_and_midsession_hot_reload(tmp_path, monkeypatch):
    import time
    from quant_orchestrator.watch import history
    from quant_orchestrator.watch.engine import Engine

    monkeypatch.setattr(history, "STORE", tmp_path)
    calib_path = tmp_path / "calib.json"
    monkeypatch.setattr(history, "CALIB_PATH", calib_path)

    def _fake_update(syms):
        t1 = pd.date_range("2026-11-11 09:31", periods=120, freq="1min")
        t2 = pd.date_range("2026-11-11 13:01", periods=120, freq="1min")
        times = t1.append(t2)
        for s in syms:
            df = pd.DataFrame({
                "datetime": times, "open": 10.0, "high": 10.1, "low": 9.9, "close": 10.0,
                "volume": 100.0, "amount": 1000.0,
            })
            df.to_parquet(tmp_path / f"{history.tsym(s)}.parquet")
        return {s: len(times) for s in syms}

    monkeypatch.setattr(history, "update_store", _fake_update)
    cfg = _cfg()
    cfg["profiles"] = cfg["profiles"][:1]
    done = history.ensure_calibrated(cfg, fetch=True)
    assert done == ["002555"] and calib_path.exists()

    cfg_path = tmp_path / "ai_watch.json"
    cfg_path.write_text(json.dumps(cfg), "utf-8")
    eng = Engine(copy.deepcopy(cfg), db=journal.conn(tmp_path / "watch.db"))
    eng.new_day("2026-11-13")
    eng.enable_config_watch(cfg_path)

    new_prof = copy.deepcopy(cfg["profiles"][0])
    new_prof["stock_code"] = "600111"
    new_prof["stock_name"] = "北方稀土"
    cfg2 = copy.deepcopy(cfg)
    cfg2["profiles"].append(new_prof)
    time.sleep(0.02)
    cfg_path.write_text(json.dumps(cfg2), "utf-8")

    eng._last_config_check = 0.0
    eng.tick(datetime(2026, 11, 13, 10, 0))
    assert "600111" in eng.rt
    for _ in range(40):
        eng._collect_calibrations(datetime(2026, 11, 13, 10, 1))
        if not eng.rt["600111"].calibrating:
            break
        time.sleep(0.05)
    assert not eng.rt["600111"].calibrating
    assert "600111" in json.loads(calib_path.read_text("utf-8"))
    eng.close()


def test_replay_evaluate_shadow_outcomes_dedup_and_real_net(tmp_path, monkeypatch):
    from quant_orchestrator.watch import history, replay
    monkeypatch.setattr(history, "STORE", tmp_path)

    times = pd.date_range("2026-11-13 09:40", periods=25, freq="1min")
    closes = [10.0] + [10.16] * 5 + [9.85] * 2 + [10.0] * 17
    df = pd.DataFrame({
        "datetime": times, "open": closes, "high": closes, "low": closes,
        "close": closes, "volume": 100.0, "amount": [c * 100.0 for c in closes],
    })
    df.to_parquet(tmp_path / f"{history.tsym('002555')}.parquet")

    rows = [
        {"code": "002555", "date": "2026-11-13", "asked_at": "2026-11-13 09:40:05", "asked_price": 10.0,
         "direction": "SELL_T", "action": "CANDIDATE", "eligible": 1, "source": "live"},
        {"code": "002555", "date": "2026-11-13", "asked_at": "2026-11-13 09:41:00", "asked_price": 10.0,
         "direction": "SELL_T", "action": "CANDIDATE", "eligible": 1, "source": "live"},
        {"code": "002555", "date": "2026-11-13", "asked_at": "2026-11-13 09:46:00", "asked_price": 9.85,
         "direction": "BUY_T", "action": "CANDIDATE", "eligible": 1, "source": "live"},
    ]
    ev = replay.evaluate_shadow_outcomes(rows, _cfg(), dedup_min=5)
    assert ev["raw_candidates"] == 3 and ev["episodes"] == 2 and ev["flips"] == 1
    assert ev["tp"] == 1 and ev["sl"] == 1 and ev["graded_episodes"] == 2
    assert ev["recent"][0]["result"] == "止损"
    assert ev["recent"][0]["net"] < -0.015


def test_hud_chart_and_anchor_payload_enrichment(engine):
    from fastapi.testclient import TestClient
    from quant_orchestrator.watch import server

    now = datetime(2026, 11, 11, 9, 55)
    closes = [10.0 + 0.02 * i for i in range(25)]
    leader_closes = [20.0 + 0.08 * i for i in range(25)]
    for sym, c in (("002555", closes), ("002558", leader_closes),
                   ("sz159869", [1.0 + 0.002 * i for i in range(25)]),
                   ("sh000300", [4000.0 + i for i in range(25)])):
        engine.frames[sym] = indicators.add(_minutes(c), is_index=(sym == "sh000300"))
    engine.quotes["002555"] = {
        "名称": "三七互娱", "最新价": closes[-1], "昨收": 10.0, "今开": 10.0,
        "涨跌幅": 4.8, "时间": "20261111095500",
        "五档": {"买": [("10.47", "400"), ("10.46", "300")], "卖": [("10.48", "100"), ("10.49", "100")]},
    }
    # 故意不填龙头/ETF/大盘实时快照名称，验证 payload 自动回退中文配置名
    engine.evaluate(now, allow_ai=False)
    payload = engine.payload()
    s0 = payload["stocks"][0]
    pt = s0["chart"][-1]
    assert {"t", "p", "v", "vol", "up", "l", "e", "i", "ma", "chg", "vc", "dev", "pb", "rsi",
            "s3", "lc", "lpb", "lvr", "ec", "es3", "ic"} <= set(pt.keys())
    assert pt["chg"] == pytest.approx(4.8)
    assert pt["lc"] is not None and pt["lc"] > pt["chg"]
    assert s0["bid_support"] is True
    anchors = {a["key"]: a for a in s0["anchors"]}
    assert anchors["leader"]["name"] == "巨人网络"
    assert anchors["etf"]["name"] == "游戏ETF华夏"
    assert anchors["index"]["name"] == "沪深300"
    assert anchors["leader"]["vol_ratio3"] is not None

    assert s0["chart_preview"] is False
    client = TestClient(server.create_app(engine.cfg, engine=engine, start_engine=False))
    html = client.get("/").text
    assert "QUANT·T0" in html and "chart-dock" in html and "chart-zones" in html and "app.js?v=71" in html and "style.css?v=42" in html
    assert client.get("/static/app.js?v=71").status_code == 200
    assert client.get("/static/style.css?v=42").status_code == 200
    state_resp = client.get("/api/state")
    assert state_resp.status_code == 200
    json.loads(state_resp.text)


def test_seed_preview_charts_populates_display_without_triggering(engine):
    closes = [10.0 + 0.01 * i for i in range(15)]
    for sym, c in (("002555", closes), ("002558", [20.0 + 0.03 * i for i in range(15)]),
                   ("sz159869", [1.0 + 0.001 * i for i in range(15)]),
                   ("sh000300", [4000.0 + i for i in range(15)])):
        engine.prev_days[sym] = _minutes(c, start="2026-11-10 09:31", prev_day=False)
    engine._seed_preview_charts()
    r = engine.rt["002555"]
    assert r.chart and r.chart_preview is True and r.preview_date == "2026-11-10"
    assert r.stale is True and r.fired == [] and r.row == {}
    assert {"t", "p", "v", "chg", "lc", "ec", "ic"} <= set(r.chart[-1].keys())


def test_api_ai_history_lists_previous_days_formal_and_shadow_records(engine):
    from fastapi.testclient import TestClient
    from quant_orchestrator.watch import live_journal, server

    # 插入昨天（2026-11-13）与更早一天（2026-11-12）的影子AI判断及正式规则审核记录
    sid = journal.add_signal(
        engine.db, ts="2026-11-13 10:15:00", date="2026-11-13", code="002555", name="三七互娱",
        op="急跌错杀", side="BUY_T", price=18.2, target=18.4, stop=17.9,
        valid_until="2026-11-13 10:18:00", ai_action="PASS", ai_score=62,
        ai_reason="昨日买盘托单不足，先观望", ai_note="pass", ai_error="",
        approved=0, state="PASS", ai_ms=420,
    )
    assert sid > 0
    live_journal.add_judgement(engine.db, {
        "code": "002555", "market_version": "v1",
        "event": {"source": "live", "profile": {"stock_name": "三七互娱"}},
        "verdict": {"action": "WATCH", "direction": "BUY_T", "regime": "震荡", "confidence": 74,
                    "note": "昨日下探均线下方放量承接", "evidence": ["买盘承接"], "counter_evidence": ["大盘偏弱"],
                    "confirmation": "站稳均线", "invalidation": "跌破低点"},
        "asked_at": "2026-11-13 10:20:00", "returned_at": "2026-11-13 10:20:02",
        "elapsed_ms": 510, "current": True, "eligible": True, "asked_price": 18.25,
    })
    live_journal.add_judgement(engine.db, {
        "code": "002555", "market_version": "v0",
        "event": {"source": "live", "profile": {"stock_name": "三七互娱"}},
        "verdict": {"action": "WAIT", "direction": "NONE", "regime": "观望", "confidence": 40,
                    "note": "前日无明显边际"},
        "asked_at": "2026-11-12 14:10:00", "returned_at": "2026-11-12 14:10:01",
        "elapsed_ms": 300, "current": True, "eligible": True, "asked_price": 18.5,
    })

    client = TestClient(server.create_app(engine.cfg, engine=engine, start_engine=False))
    # 默认选中有记录的最新日期（2026-11-13），并且 auto 模式有 WATCH 时优先只展关键动作
    r1 = client.get("/api/ai/history").json()
    assert r1["dates"][:2] == ["2026-11-13", "2026-11-12"]
    assert r1["selected_date"] == "2026-11-13"
    assert r1["counts"]["watches"] == 1
    assert len(r1["shadow"]) == 1 and r1["shadow"][0]["action"] == "WATCH"
    assert len(r1["formal"]) == 1 and r1["formal"][0]["ai_reason"] == "昨日买盘托单不足，先观望"
    assert "shadow_report" in r1

    # 可选定前天日期查看（auto 当日全为 WAIT 时自动降级显示 WAIT）
    r2 = client.get("/api/ai/history", params={"date": "2026-11-12", "code": "002555"}).json()
    assert r2["selected_date"] == "2026-11-12"
    assert r2["resolved_mode"] == "all"
    assert len(r2["shadow"]) == 1 and r2["shadow"][0]["action"] == "WAIT"


def test_ai_schedule_blocks_weekends_holidays_and_outside_0915_1530(engine, tmp_path, monkeypatch):
    cal = tmp_path / "cal.json"
    cal.write_text(json.dumps({
        "min_date": "2026-10-01", "max_date": "2026-11-16",
        "days": ["2026-11-13", "2026-11-16"],  # 2026-10-01 设为非开盘节假日，11-13(周五)/11-16(周一)为开盘日
    }), "utf-8")
    engine.trade_cal_path = cal

    called = []
    monkeypatch.setattr(engine.live_shadow, "submit", lambda code, ver, ev: called.append((code, ver)))
    engine.live_shadow.enabled = True

    def seed_fresh(dt):
        start_dt = dt - timedelta(minutes=2)
        ts = start_dt.strftime("%Y-%m-%d %H:%M")
        s_ts = dt.strftime("%Y%m%d%H%M%S")
        for sym in ("002555", "002558", "sz159869", "sh000300"):
            engine.frames[sym] = indicators.add(_minutes([10.0, 9.95, 9.9], start=ts, prev_day=False),
                                                is_index=(sym == "sh000300"))
        engine.quotes["002555"] = {"最新价": 9.9, "涨跌幅": -1.0, "昨收": 10.0, "时间": s_ts}

    # 1. 周末（2026-11-14 周六 10:00）必须阻断 AI
    sat = datetime(2026, 11, 14, 10, 0)
    seed_fresh(sat)
    ok_sat, reason_sat = engine.ai_window_status(sat)
    assert not ok_sat and "周末" in reason_sat
    engine.submit_live(sat)
    assert len(called) == 0

    # 2. 工作日节假日（2026-10-01 周四 10:00，不在开盘日历内）必须阻断 AI
    hol = datetime(2026, 10, 1, 10, 0)
    seed_fresh(hol)
    ok_hol, reason_hol = engine.ai_window_status(hol)
    assert not ok_hol and "节假日" in reason_hol
    engine.submit_live(hol)
    assert len(called) == 0

    # 3. 开盘日但超出 09:15-15:30（09:14 与 15:31）必须阻断，边界 09:15 与 15:30 允许
    assert engine.ai_window_status(datetime(2026, 11, 13, 9, 14))[0] is False
    assert engine.ai_window_status(datetime(2026, 11, 13, 9, 15))[0] is True
    assert engine.ai_window_status(datetime(2026, 11, 13, 15, 30))[0] is True
    assert engine.ai_window_status(datetime(2026, 11, 13, 15, 31))[0] is False

    for outside in (datetime(2026, 11, 13, 9, 14), datetime(2026, 11, 13, 15, 31)):
        seed_fresh(outside)
        engine.submit_live(outside)
    assert len(called) == 0

    # 开盘日 09:15-15:30 内且数据新鲜时允许提交
    open_ok = datetime(2026, 11, 13, 10, 0)
    seed_fresh(open_ok)
    engine.submit_live(open_ok)
    assert len(called) >= 1

    # evaluate() 必须强制受 ai_window_status 门禁：周末 10:00 即使 allow_ai=True 也不允许唤醒规则 AI
    engine.evaluate(sat, allow_ai=True)
    assert engine.ai_calls == 0


def test_op3_requires_non_negative_chg_and_unifies_or_check():
    ok = dict(chg=0.002, dev=0.02, l_pullback=-0.02, e_speed5=0.001, pullback=-0.002)
    assert _fire(**ok) == ["脉冲衰竭"]
    assert _fire(**{**ok, "chg": -0.005}) == []  # 深水反抽禁止误判脉冲衰竭
    ch = rules.checks(pd.Series({**BASE_ROW, **ok}), TH, _cfg())
    or_items = [x for x in ch["脉冲衰竭"] if "龙头回落" in x["label"] and "ETF" in x["label"]]
    assert len(or_items) == 1 and or_items[0]["ok"] is True
    assert all(x["ok"] for x in ch["脉冲衰竭"])


def test_indicators_ma20_5m_does_not_cross_overnight():
    d1 = pd.DataFrame({
        "datetime": pd.date_range("2026-11-12 13:01", periods=100, freq="1min"),
        "close": [10.0] * 100, "volume": [100.0] * 100, "amount": [1000.0] * 100,
    })
    d2 = pd.DataFrame({
        "datetime": pd.date_range("2026-11-13 09:31", periods=100, freq="1min"),
        "close": [12.0] * 100, "volume": [100.0] * 100, "amount": [1200.0] * 100,
    })
    out = indicators.add(pd.concat([d1, d2], ignore_index=True))
    day2 = out[out["day"] == pd.Timestamp("2026-11-13").date()].reset_index(drop=True)
    assert pd.isna(day2["ma20_5m"].iloc[0])
    assert pd.isna(day2["ma20_5m"].iloc[94])
    assert day2["ma20_5m"].iloc[95] == pytest.approx(12.0)


def test_outcome_after_force_close_never_looks_backward():
    d = _day([10.0, 10.5, 11.0], start="2026-11-11 14:51")  # 14:51=10.0, 14:52=10.5, 14:53=11.0
    o = history.outcome(d, 2, "BUY_T", 0.011, 0.015, 1452, 0.001)
    assert o["result"] == "尾盘了结"
    assert o["gross"] == pytest.approx(0.0)
    assert o["net"] == pytest.approx(-0.001)


def test_calibrate_bias_cap_amp_tp_sl_and_dual_costs(tmp_path, monkeypatch):
    monkeypatch.setattr(history, "STORE", tmp_path)
    monkeypatch.setattr(history, "CALIB_PATH", tmp_path / "calib.json")

    def _mk_days(amp_spike: float):
        dfs = []
        for day in ("2026-11-10", "2026-11-11", "2026-11-12", "2026-11-13"):
            times = pd.date_range(f"{day} 09:31", periods=120, freq="1min").append(
                pd.date_range(f"{day} 13:01", periods=120, freq="1min")
            )
            closes = [10.0] * len(times)
            for idx in range(5, 65):
                closes[idx] = 10.0 * (1.0 + amp_spike)
            dfs.append(pd.DataFrame({
                "datetime": times, "open": 10.0,
                "high": closes, "low": [10.0] * len(times), "close": closes,
                "volume": 100.0, "amount": [c * 100.0 for c in closes],
            }))
        return pd.concat(dfs, ignore_index=True)

    # 002555 振幅 1.8% (<3%) 且存在 >+1.0% 极值偏移 -> 封顶 ±0.60% 且 TP/SL 分档 0.7%/1.0%
    _mk_days(0.018).to_parquet(tmp_path / f"{history.tsym('002555')}.parquet")
    # 002558 作为高振幅基准股 4.5% (>=3%)
    _mk_days(0.045).to_parquet(tmp_path / f"{history.tsym('002558')}.parquet")
    for sym in ("sz159869", "sh000300"):
        _mk_days(0.012).to_parquet(tmp_path / f"{history.tsym(sym)}.parquet")

    cfg = _cfg()
    cfg["calib_days"] = 30
    cfg["stats_days"] = 60
    cfg["profiles"] = [
        copy.deepcopy(cfg["profiles"][0]),
        {**copy.deepcopy(cfg["profiles"][0]), "stock_code": "002558", "stock_name": "高波测试"},
    ]
    calib = history.calibrate(cfg, fetch=False)
    low_c = calib["002555"]
    assert low_c["thresholds"]["vwap_bias_sell"] == pytest.approx(0.006)
    assert low_c["thresholds"]["vwap_bias_buy"] == pytest.approx(-0.006)
    assert low_c["thresholds"]["target_profit_rate"] == pytest.approx(0.007)
    assert low_c["thresholds"]["hard_stop_loss"] == pytest.approx(0.010)
    assert low_c["tp_sl_tier"] == "low_amp"
    assert low_c["cost_limit_pct"] < low_c["cost_pct"]

    high_c = calib["002558"]
    assert high_c["thresholds"]["target_profit_rate"] == pytest.approx(0.011)
    assert high_c["thresholds"]["hard_stop_loss"] == pytest.approx(0.015)
    assert high_c["tp_sl_tier"] == "standard"


def test_confirm_persists_modified_target_stop_and_op_across_restart(tmp_path):
    from quant_orchestrator.watch.engine import Engine
    db = journal.conn(tmp_path / "confirm.db")
    cfg = _cfg()
    e1 = Engine(cfg, db=db)
    e1.new_day("2026-11-13")
    sid = journal.add_signal(db, ts="2026-11-13 10:00:00", date="2026-11-13", code="002555",
                             name="三七互娱", op="急跌错杀", side="BUY_T", price=10.0,
                             target=10.11, stop=9.85, valid_until="2026-11-13 10:03:00",
                             approved=1, state="PENDING")
    r = e1.rt["002555"]
    r.state = "PENDING"
    r.signal_count = 1
    r.pending = {"id": sid, "side": "BUY_T", "op": "急跌错杀", "price": 10.0,
                 "target": 10.11, "stop": 9.85, "expires": "10:03:00",
                 "expires_dt": datetime(2026, 11, 13, 10, 3), "tp": 0.011, "sl": 0.015}
    res = e1.confirm(sid, price=11.0, now=datetime(2026, 11, 13, 10, 1))
    assert res == "ok"
    assert r.position["op"] == "急跌错杀"
    assert r.position["target"] == pytest.approx(round(11.0 * 1.011, 2))
    assert r.position["stop"] == pytest.approx(round(11.0 * 0.985, 2))

    # 重启恢复必须读取修改成交价后的新 target/stop 与 op（D-007）
    e2 = Engine(copy.deepcopy(cfg), db=db)
    e2.new_day("2026-11-13")
    pos2 = e2.rt["002555"].position
    assert pos2["op"] == "急跌错杀"
    assert pos2["target"] == pytest.approx(round(11.0 * 1.011, 2))
    assert pos2["stop"] == pytest.approx(round(11.0 * 0.985, 2))
    e1.close()
    e2.close()


def test_new_day_alerts_overnight_in_position_and_allows_manual_close(tmp_path):
    from quant_orchestrator.watch.engine import Engine
    db = journal.conn(tmp_path / "overnight.db")
    sid = journal.add_signal(db, ts="2026-11-12 14:10:00", date="2026-11-12", code="002555",
                             name="三七互娱", op="脉冲衰竭", side="SELL_T", price=16.0,
                             target=15.82, stop=16.24, valid_until="2026-11-12 14:13:00",
                             approved=1, state="IN_POSITION", fill_price=16.0, shares=1000)
    e = Engine(_cfg(), db=db)
    e.new_day("2026-11-13")
    r = e.rt["002555"]
    assert len(r.overnight_positions) == 1 and r.overnight_positions[0]["id"] == sid
    assert any("隔夜未平" in line for line in r.timeline)
    assert e.payload()["stocks"][0]["overnight_positions"][0]["id"] == sid
    assert e.close_manual(sid, price=15.85) == "ok"
    assert r.overnight_positions == []
    assert journal.get_signal(db, sid)["state"] == "手动了结"
    e.close()


def test_journal_report_deducts_round_trip_cost_from_real_ops(tmp_path):
    db = journal.conn(tmp_path / "rep.db")
    journal.add_signal(db, ts="2026-11-12 10:00:00", date="2026-11-12", code="002555",
                       name="三七互娱", op="急跌错杀", side="BUY_T", price=10.0,
                       target=10.11, stop=9.85, approved=1, state="止盈",
                       fill_price=10.0, close_price=10.10, shares=2000, cost_pct=0.003,
                       v_result="止盈", v_net=0.008, graded=1)
    rep = journal.report(db)
    assert "已扣往返成本" in rep
    assert "净均益 +0.70%" in rep and "毛均益 +1.00%" in rep and "累计净盈亏 +140.0 元" in rep


def test_journal_report_data_exposes_today_breakdowns_and_estimate(tmp_path):
    db = journal.conn(tmp_path / "report-data.db")
    today = datetime.now().strftime("%Y-%m-%d")
    prev = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    journal.add_signal(
        db, ts=f"{today} 10:00:00", date=today, code="002555", name="三七互娱",
        op="急跌错杀", side="BUY_T", price=10.0, ai_score=82, approved=1, graded=1,
        fill_price=10.0, close_price=10.10, shares=2000, notional=20000.0,
        cost_pct=0.003, v_result="止盈", v_net=0.007, v_minutes=18,
    )
    journal.add_signal(
        db, ts=f"{today} 10:20:00", date=today, code="002724", name="海洋王",
        op="脉冲衰竭", side="SELL_T", price=10.0, ai_score=62, approved=1, graded=1,
        fill_price=10.0, close_price=10.15, shares=2000, notional=20000.0,
        cost_pct=0.003, v_result="止损", v_net=-0.018, v_minutes=22,
    )
    journal.add_signal(
        db, ts=f"{prev} 10:30:00", date=prev, code="600111", name="北方稀土",
        op="龙头补涨", side="BUY_T", price=20.0, ai_score=86, approved=1, graded=1,
        fill_price=20.0, close_price=20.02, shares=1000, notional=20000.0,
        cost_pct=0.003, v_result="尾盘了结", v_net=-0.001, v_minutes=40,
    )

    data = journal.report_data(db, since=today)
    assert data["summary"] == {"wakes": 2, "approved": 2, "graded": 2, "ungraded": 0}
    assert data["system"]["n"] == 2 and data["system"]["wins"] == 1
    assert data["system"]["est_pnl"] == pytest.approx(20000.0 * (0.007 - 0.018))
    assert data["today"]["stats"]["n"] == 2 and len(data["today"]["signals"]) == 2
    assert {x["op"] for x in data["by_op"]} == {"急跌错杀", "脉冲衰竭"}
    assert {x["name"] for x in data["by_stock"]} == {"三七互娱", "海洋王"}
    assert data["ai_buckets"] and data["recent"][0]["est_pnl"] < 0
    assert data["real"]["n"] == 2 and data["real"]["total_pnl"] < 0
    assert "按记录仓位估算" in journal.report(db, data=data)


def test_api_report_returns_structured_data_and_validates_since(engine):
    from fastapi.testclient import TestClient
    from quant_orchestrator.watch import server

    _r, sid = _approve(engine)
    journal.update_signal(
        engine.db, sid, graded=1, v_result="止盈", v_net=0.008,
        v_minutes=12, fill_price=16.0, close_price=16.18,
    )
    client = TestClient(server.create_app(engine.cfg, engine=engine, start_engine=False))
    res = client.get("/api/report")
    assert res.status_code == 200
    body = res.json()
    assert "系统信号" in body["text"]
    assert body["data"]["system"]["n"] == 1
    assert body["data"]["recent"][0]["id"] == sid
    assert client.get("/api/report?since=2026-11-11").status_code == 200
    assert client.get("/api/report?since=2026/11/11").status_code == 400


def test_webhook_secrets_masked_and_lan_auth_protects_remote_only(engine):
    from fastapi.testclient import TestClient
    from quant_orchestrator.watch import server

    engine.cfg["push"]["feishu_webhook"] = "https://open.feishu.cn/open-apis/bot/v2/hook/secret-123"
    engine.cfg["push"]["wecom_webhook"] = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=sec-456"
    app = server.create_app(engine.cfg, engine=engine, start_engine=False, lan_token="my-secret-pass")

    # 1. 本地回环 127.0.0.1 默认免密放行（D-008），且 Webhook 彻底脱敏
    local_client = TestClient(app, client=("127.0.0.1", 50000))
    res_local = local_client.get("/api/state")
    assert res_local.status_code == 200
    pc = res_local.json()["push_cfg"]
    assert pc["feishu_webhook"] == "已配置" and pc["wecom_webhook"] == "已配置"
    assert "secret-123" not in json.dumps(pc, ensure_ascii=False)
    assert "sec-456" not in json.dumps(pc, ensure_ascii=False)

    # 2. 局域网非本机 IP 未带口令拒绝 401，带正确口令后放行（含手动熔断恢复接口）
    lan_client = TestClient(app, client=("192.168.1.88", 50001))
    assert lan_client.get("/api/state").status_code == 401
    assert lan_client.get("/").status_code == 401
    assert lan_client.get("/api/state", headers={"Authorization": "Bearer my-secret-pass"}).status_code == 200
    rb = lan_client.post("/api/live/reset_breaker", headers={"X-Watch-Token": "my-secret-pass"})
    assert rb.status_code == 200 and rb.json()["result"] == "ok"

    # 3. 虽经 127.0.0.1 连入但带反代转发头（如 ipv6_proxy / Tunnel）必须拦截并下发 30 天 Cookie
    proxied_client = TestClient(app, client=("127.0.0.1", 50000))
    fwd_headers = {"X-Forwarded-Proto": "https", "X-Forwarded-For": "2408:8256::1"}
    assert proxied_client.get("/", headers=fwd_headers).status_code == 401
    assert proxied_client.get("/api/state", headers={"X-Forwarded-Proto": "https"}).status_code == 401
    assert proxied_client.get("/api/state", headers={"X-Forwarded-For": "2408:8256::1"}).status_code == 401
    login_resp = proxied_client.get("/?token=my-secret-pass", headers=fwd_headers, follow_redirects=False)
    assert login_resp.status_code == 302
    assert login_resp.cookies.get("watch_token") == "my-secret-pass"
    assert "Max-Age=2592000" in login_resp.headers.get("set-cookie", "")
    assert proxied_client.get("/api/state", headers=fwd_headers).status_code == 200


def test_hot_reload_handles_modified_removed_and_global_settings(tmp_path):
    import time
    from quant_orchestrator.watch.engine import Engine

    cfg_path = tmp_path / "watch.json"
    cfg1 = _cfg()
    cfg1["profiles"] = cfg1["profiles"][:2]
    cfg_path.write_text(json.dumps(cfg1, ensure_ascii=False), "utf-8")

    eng = Engine(copy.deepcopy(cfg1), db=journal.conn(tmp_path / "hot.db"))
    eng.new_day("2026-11-13")
    eng.enable_config_watch(cfg_path)

    cfg2 = copy.deepcopy(cfg1)
    cfg2["ai_min_score"] = 82
    cfg2["live_shadow_enabled"] = False
    cfg2["profiles"][0]["base_volume"] = 5000
    cfg2["profiles"] = [cfg2["profiles"][0]]  # 删除 600111
    time.sleep(0.02)
    cfg_path.write_text(json.dumps(cfg2, ensure_ascii=False), "utf-8")
    eng._last_config_check = 0.0
    eng._maybe_reload_config(datetime(2026, 11, 13, 10, 5))

    assert "600111" not in eng.rt
    assert eng.rt["002555"].p["base_volume"] == 5000
    assert eng.cfg["ai_min_score"] == 82
    assert eng.live_shadow.enabled is False
    eng.close()


def test_static_assets_and_ui_semantics_bundle(engine):
    from xml.etree import ElementTree

    from bs4 import BeautifulSoup
    from fastapi.testclient import TestClient
    from quant_orchestrator.watch import server

    client = TestClient(server.create_app(engine.cfg, engine=engine, start_engine=False))
    html = client.get("/").text
    assert "unpkg.com" not in html
    assert "/static/vendor/lightweight-charts.standalone.production.js" in html
    assert "全部 (含 PASS)" in html
    assert "全部 (含 WAIT)" not in html

    page = BeautifulSoup(html, "html.parser")
    for name, version in (
        ("workspace", 69), ("quote", 69), ("panels", 69), ("execution", 69), ("history", 69),
        ("settings", 69), ("usage", 69), ("report", 69),
    ):
        href = f"/static/{name}.css?v={version}"
        assert page.select_one(f'link[rel="stylesheet"][href="{href}"]') is not None
        stylesheet = client.get(href)
        assert stylesheet.status_code == 200
        assert stylesheet.headers["content-type"].startswith("text/css") and stylesheet.content.strip()

    icon_urls = {use["href"] for use in page.select("svg.work-icon use")}
    sprites = {url.partition("#")[0] for url in icon_urls}
    assert sprites == {"/static/vendor/workspace-icons.svg?v=46", "/static/vendor/settings-icons.svg?v=54.1"}
    for sprite in sprites:
        icons = client.get(sprite)
        assert icons.status_code == 200 and icons.headers["content-type"].startswith("image/svg+xml")
        symbols = ElementTree.fromstring(icons.content).findall("{http://www.w3.org/2000/svg}symbol")
        available = {f"{sprite}#{symbol.attrib['id']}" for symbol in symbols}
        assert {url for url in icon_urls if url.startswith(sprite + "#")} <= available
    ribbon = client.get("/static/vendor/settings-ribbon.png?v=54")
    assert ribbon.status_code == 200 and ribbon.headers["content-type"].startswith("image/png")

    for view, contents in {
        "market": ("chart", "orderbook-body", "anchors-body"),
        "execution": ("exec-body", "signals-body"),
        "research": ("ops-body", "shadow-body"),
    }.items():
        assert page.select_one(f'nav [data-view-link="{view}"][aria-controls="view-{view}"]') is not None
        panel = page.select_one(f"main #view-{view}")
        assert panel is not None
        for element_id in contents:
            assert panel.select_one(f"#{element_id}") is not None

    chart_readout = page.select_one("#view-market .chart-card #chart-wrap + #chart-dock")
    assert chart_readout is not None
    touch_detail = chart_readout.find_next_sibling()
    assert touch_detail.get("id") == "chart-touch-detail" and touch_detail.has_attr("hidden")
    assert touch_detail.select_one("#chart-touch-values") is not None
    assert touch_detail.select_one('button[type="button"][aria-controls="chart-touch-detail"]') is not None

    notice = page.select_one("body > header #notice-center")
    assert notice is not None and notice.find("summary") is not None and not notice.has_attr("open")
    assert len(page.select("#alert-banner")) == 1
    assert notice.select_one("#alert-banner") is not None
    for trigger_id, dialog_id in (
        ("btn-history", "ai-history-modal"), ("btn-report", "report-modal"),
        ("btn-push", "push-modal"), ("btn-settings", "settings-modal"),
    ):
        trigger = page.select_one(f'header #{trigger_id}[aria-haspopup="dialog"]')
        assert trigger is not None and trigger.get("aria-controls") == dialog_id
        dialog = page.select_one(f'#{dialog_id}[role="dialog"]')
        assert dialog is not None and dialog.select_one(f'button[data-close="{dialog_id}"]') is not None

    history = page.select_one("#ai-history-modal")
    assert history.select_one('label select#hist-date') is not None
    assert history.select_one('#hist-stock-pills[role="group"]') is not None
    assert {btn["data-hist-tab"] for btn in history.select("button[data-hist-tab]")} == {"shadow", "formal", "report"}
    assert {btn["data-hist-mode"] for btn in history.select("button[data-hist-mode]")} == {"auto", "key", "candidate", "all"}
    assert history.select_one("#hist-body") is not None
    assert page.select_one("#push-modal #push-body") is not None
    for sel in (
        "#mast-date-control",
        "#btn-work-date",
        "#btn-date-prev",
        "#btn-date-next",
        "#date-picker-popover",
        "#date-popover-list",
        "#btn-work-date-mobile",
        "#replay-banner",
        "#btn-exit-replay",
        "#work-date",
    ):
        assert page.select_one(sel) is not None

    report = page.select_one("#report-modal")
    assert {el["data-report-range"] for el in report.select("#report-range button[data-report-range]")} == {
        "today", "5", "30", "all",
    }
    for control in ("refresh", "copy", "digest"):
        assert report.select_one(f"button#btn-report-{control}") is not None
    assert report.select_one("#report-digest-state[role=status]") is not None
    assert report.select_one("#report-content") is not None and report.select_one("pre#report-text") is not None
    settings_dialog = page.select_one("#settings-modal")
    assert {el["data-settings-tab"] for el in settings_dialog.select("#settings-tabs button[data-settings-tab]")} == {
        "models", "tokens", "push",
    }
    assert settings_dialog.select_one("button#btn-settings-refresh") is not None
    assert settings_dialog.select_one("#settings-probe-error[role=status]") is not None
    assert settings_dialog.select_one("#settings-body") is not None

    motion_url = "/static/chart-motion.js?v=45"
    scripts = [script.get("src") for script in page.find_all("script")]
    assert scripts == ["/static/vendor/lightweight-charts.standalone.production.js", motion_url, "/static/app.js?v=71"]
    motion = client.get(motion_url)
    assert motion.status_code == 200 and "javascript" in motion.headers["content-type"]
    assert page.select_one("#chart-reveal") is None

    vendor = client.get("/static/vendor/lightweight-charts.standalone.production.js")
    assert vendor.status_code == 200 and "createChart" in vendor.text

    css = client.get("/static/style.css?v=14").text
    assert ".band-pill.buy { color: #fb7185;" in css
    assert ".band-pill.sell { color: #34d399;" in css
    assert ".cond-badge.ok { background: rgba(56, 189, 248, 0.16); color: var(--accent); }" in css
    assert ".fault-banner {" in css
    assert "overflow-x: clip;" in css and "@media (max-width: 430px)" in css

    js = client.get("/static/app.js?v=14").text
    for needle in (
        "email_smtp_host", "email_smtp_port", "/api/live/reset_breaker",
        "overnight_positions", "bandBuy", "bandSell", "观望 (PASS)",
        "v.confidence ?? v.score", "l.title || l.code", "l.error", "l.detail", "l.ms",
        "setHtmlIfChanged", "hasSelectionInside", "折算¥", "resolveStockTone",
    ):
        assert needle in js
    assert "#E2E8F0" not in js







# --------------------------------------------------------------------------- #
# 集合竞价采集 / 242 根同花顺视角补全 / 前端防裁剪契约
# --------------------------------------------------------------------------- #
def _tx_minutes_242(date_yyyymmdd="20261111", base_px=10.0):
    slots = [
        f"{m // 60:02d}{m % 60:02d}"
        for m in list(range(9 * 60 + 30, 11 * 60 + 31)) + list(range(13 * 60, 15 * 60 + 1))
    ]
    rows = []
    cum_vol = 0.0
    cum_amt = 0.0
    for idx, hm in enumerate(slots):
        px = round(base_px + 0.001 * idx, 4)
        vol = 500.0 if hm in ("0930", "1500") else 100.0
        cum_vol += vol
        cum_amt += px * vol * 100.0
        rows.append({
            "time": hm,
            "price": px,
            "cum_volume": cum_vol,
            "cum_amount": cum_amt,
            "vwap": cum_amt / (cum_vol * 100.0),
            "vol": vol,
        })
    df = pd.DataFrame(rows)
    df.attrs["date"] = date_yyyymmdd
    return df


def test_morning_auction_capture_persists_and_switches_live_without_polluting_frames(monkeypatch, tmp_path):
    cfg = _cfg()
    cfg["profiles"] = [cfg["profiles"][0]]
    cfg["trade_cal_path"] = None
    db = journal.conn(tmp_path / "auc_pre.db")
    monkeypatch.setattr(eng.history, "load_store", lambda s: None)
    monkeypatch.setattr(eng.llm, "available", lambda c: (False, ""))
    e = eng.Engine(cfg, db=db)

    e._clock_override = datetime(2026, 11, 11, 9, 18)
    e.new_day("2026-11-11")
    r = e.rt["002555"]
    # 模拟此前挂着上一交易日预览图
    r.chart = [{"t": 1794300000, "p": 9.9, "v": 9.9, "vol": 10.0, "up": False, "chg": -1.0, "phase": "cont"}]
    r.chart_preview = True
    r.preview_date = "2026-11-10"

    quote_calls = []
    tick_price = {"p": "10.12", "ts": "20261111091805"}

    def fake_quotes(syms):
        quote_calls.append(list(syms))
        return {
            "002555": {
                "名称": "三七互娱", "最新价": 0.0, "昨收": 10.0, "今开": 0.0,
                "最高": 0.0, "最低": 0.0, "时间": tick_price["ts"],
                "五档": {"买": [(tick_price["p"], "500")], "卖": [(tick_price["p"], "500")]},
            }
        }

    monkeypatch.setattr(eng.feed, "quotes", fake_quotes)
    monkeypatch.setattr(eng, "fetch_intraday_minutes_once",
                        lambda sym, **kwargs: pytest.fail("09:30 前不应抓分钟线"))

    e.tick(datetime(2026, 11, 11, 9, 18))
    # 模拟 5 秒后早盘竞价仍在 3s 高频采样（不应被 60s 休市节流卡死）
    e.last_quote -= 5.0
    tick_price["p"] = "10.15"
    tick_price["ts"] = "20261111091902"
    e.tick(datetime(2026, 11, 11, 9, 19))

    assert len(quote_calls) == 2
    assert e.frames == {}
    s0 = e.payload()["stocks"][0]
    assert s0["chart_preview"] is False
    assert s0["preview_date"] is None
    pts = s0["chart"]
    assert [(round(pt["p"], 2), pt["phase"]) for pt in pts] == [(10.12, "pre"), (10.15, "pre")]
    assert all(pt["vol"] == 0.0 for pt in pts)

    saved = journal.auction_on(db, "2026-11-11", "002555")
    assert [(int(row["hm"]), round(float(row["price"]), 2), row["phase"]) for row in saved] == [
        (918, 10.12, "pre"),
        (919, 10.15, "pre"),
    ]

    # 进程重启恢复后：今日已采早盘竞价自动续接，不丢失
    e2 = eng.Engine(cfg, db=db)
    e2.new_day("2026-11-11")
    pts2 = e2.payload()["stocks"][0]["chart"]
    assert [(round(pt["p"], 2), pt["phase"]) for pt in pts2] == [(10.12, "pre"), (10.15, "pre")]


def test_closed_restart_prefers_today_auction_over_previous_day_preview(monkeypatch, tmp_path):
    cfg = _cfg()
    cfg["profiles"] = [cfg["profiles"][0]]
    cfg["trade_cal_path"] = None
    monkeypatch.setattr(eng.history, "load_store", lambda s: None)
    monkeypatch.setattr(eng.llm, "available", lambda c: (False, ""))
    e = eng.Engine(cfg, db=journal.conn(tmp_path / "closed_preview.db"))
    e.date = "2026-11-17"
    e.phase = "已收盘"
    r = e.rt["002555"]
    r.chart = [
        {"t": eng._hm_ts("2026-11-16", 930), "p": 10.0, "v": 10.0, "vol": 100.0, "up": True, "phase": "open"},
        {"t": eng._hm_ts("2026-11-16", 1500), "p": 10.2, "v": 10.1, "vol": 100.0, "up": True, "phase": "close"},
    ]
    r.chart_preview = True
    r.preview_date = "2026-11-16"
    e.auction_bars[("002555", "2026-11-17")] = {
        915: {"price": 9.9, "phase": "pre", "chg": -1.0},
        929: {"price": 9.95, "phase": "pre", "chg": -0.5},
    }

    pts, is_preview, preview_date = e._compose_payload_chart(r)

    assert is_preview is False
    assert preview_date is None
    assert [pt["t"] for pt in pts] == [
        eng._hm_ts("2026-11-17", 915), eng._hm_ts("2026-11-17", 929),
    ]


def test_chart_refresh_uses_today_frames_and_limit_down_quote(monkeypatch, tmp_path):
    cfg = _cfg()
    cfg["profiles"] = [cfg["profiles"][0]]
    cfg["trade_cal_path"] = None
    monkeypatch.setattr(eng.history, "load_store", lambda s: None)
    monkeypatch.setattr(eng.llm, "available", lambda c: (False, ""))
    e = eng.Engine(cfg, db=journal.conn(tmp_path / "chart_today.db"))
    e.date = "2026-11-17"
    e.phase = "已收盘"
    r = e.rt["002555"]
    r.chart = [{"t": eng._hm_ts("2026-11-16", 1500), "p": 11.71, "v": 13.21,
                "vol": 100.0, "up": True, "chg": -9.99, "phase": "close"}]
    r.chart_preview = True
    r.preview_date = "2026-11-16"

    def frame(prev, closes, is_index=False):
        times = pd.date_range("2026-11-17 14:58", periods=len(closes), freq="1min")
        df = pd.DataFrame({
            "datetime": times,
            "close": closes,
            "high": closes,
            "low": closes,
            "volume": [1000.0] * len(closes),
            "amount": [c * 1000.0 for c in closes],
        })
        out = indicators.add(df, is_index=is_index, prev_close_today=prev)
        return out[out["day"] == pd.Timestamp("2026-11-17").date()].reset_index(drop=True)

    e.frames["002555"] = frame(11.71, [10.60, 10.58, 10.54])
    e.frames["002558"] = frame(22.27, [22.40, 22.35, 22.30])
    e.frames["sz159869"] = frame(1.135, [1.13, 1.125, 1.12])
    e.frames["sh000300"] = frame(3979.64, [3970.0, 3972.0, 3976.46], is_index=True)
    e.quotes = {
        "002555": {"最新价": 10.54, "昨收": 11.71, "涨跌幅": -9.99, "最高": 11.54,
                   "最低": 10.54, "成交量_手": 813240, "成交额_万": 87318.0,
                   "时间": "20261117161430", "五档": {}},
        "002558": {"最新价": 22.30, "昨收": 22.27, "涨跌幅": 0.13,
                   "时间": "20261117150000"},
        "sz159869": {"最新价": 1.12, "昨收": 1.135, "涨跌幅": -1.32,
                     "时间": "20261117150000"},
        "sh000300": {"最新价": 3976.46, "昨收": 3979.64, "涨跌幅": -0.08,
                     "时间": "20261117150000"},
    }

    e.refresh_charts(datetime(2026, 11, 17, 23, 42))
    s0 = e.payload()["stocks"][0]
    assert s0["chart_preview"] is False
    assert s0["preview_date"] is None
    assert s0["chart"][0]["t"] >= eng._hm_ts("2026-11-17", 930)
    last = s0["chart"][-1]
    assert last["t"] == eng._hm_ts("2026-11-17", 1500)
    assert last["p"] == pytest.approx(10.54)
    assert last["chg"] == pytest.approx(-9.99, abs=0.01)
    assert last["v"] == pytest.approx(10.73705, abs=1e-4)
    assert last["l"] == pytest.approx(11.71 * 1.0013, rel=1e-4)
    assert last["ec"] == pytest.approx(-1.32, abs=0.01)


def test_chart_quote_tail_advances_past_stale_minute_fetch(monkeypatch, tmp_path):
    cfg = _cfg()
    cfg["profiles"] = [cfg["profiles"][0]]
    cfg["trade_cal_path"] = None
    monkeypatch.setattr(eng.history, "load_store", lambda s: None)
    monkeypatch.setattr(eng.llm, "available", lambda c: (False, ""))
    e = eng.Engine(cfg, db=journal.conn(tmp_path / "chart_tail.db"))
    e.date = "2026-11-17"
    e.phase = "盘中"
    df = pd.DataFrame({
        "datetime": [pd.Timestamp("2026-11-17 13:16")],
        "close": [10.55], "high": [10.55], "low": [10.55],
        "volume": [1000.0], "amount": [10550.0],
    })
    out = indicators.add(df, prev_close_today=11.71)
    e.frames["002555"] = out[out["day"] == pd.Timestamp("2026-11-17").date()].reset_index(drop=True)
    e.quotes = {"002555": {
        "最新价": 10.54, "昨收": 11.71, "涨跌幅": -9.99, "最高": 11.54,
        "最低": 10.54, "成交量_手": 813240, "成交额_万": 87318.0,
        "时间": "20261117145900", "五档": {},
    }}

    e.refresh_charts(datetime(2026, 11, 17, 14, 59, 30))
    r = e.rt["002555"]
    assert r.chart_preview is False and r.preview_date is None
    assert r.chart[-1]["t"] == eng._hm_ts("2026-11-17", 1459)
    assert r.chart[-1]["p"] == pytest.approx(10.54)
    assert r.chart[-1]["chg"] == pytest.approx(-9.99, abs=0.01)
    assert r.chart[-1]["vol"] is None            # 分时未到，不用 0 冒充真实成交量


def test_new_day_restart_after_close_hydrates_today_not_yesterday(monkeypatch, tmp_path):
    cfg = _cfg()
    cfg["profiles"] = [cfg["profiles"][0]]
    cfg["trade_cal_path"] = None

    def fake_store(sym):
        base = 4000.0 if sym == "sh000300" else 10.0
        prev = 11.71 if sym == "002555" else base
        closes = [10.60, 10.58, 10.54] if sym == "002555" else [base, base, base]
        rows = [{"datetime": pd.Timestamp("2026-11-16 15:00"), "open": prev, "high": prev,
                 "low": prev, "close": prev, "volume": 1000.0, "amount": prev * 1000.0}]
        for t, c in zip(pd.date_range("2026-11-17 14:58", periods=3, freq="1min"), closes):
            rows.append({"datetime": t, "open": c, "high": c, "low": c, "close": c,
                         "volume": 1000.0, "amount": c * 1000.0})
        return pd.DataFrame(rows)

    monkeypatch.setattr(eng.history, "load_store", fake_store)
    monkeypatch.setattr(eng.llm, "available", lambda c: (False, ""))
    e = eng.Engine(cfg, db=journal.conn(tmp_path / "restart_today.db"))
    e._clock_override = datetime(2026, 11, 17, 23, 42)
    e.new_day("2026-11-17")

    r = e.rt["002555"]
    assert e.frames["002555"]["datetime"].iloc[-1] == pd.Timestamp("2026-11-17 15:00")
    assert eng._chart_day(r.chart) == "2026-11-17"
    assert r.chart_preview is False and r.preview_date is None
    assert r.chart[-1]["p"] == pytest.approx(10.54)


def test_closing_auction_live_tick_and_1500_fast_minute_settle(monkeypatch, tmp_path):
    cfg = _cfg()
    cfg["profiles"] = [cfg["profiles"][0]]
    cfg["trade_cal_path"] = None
    cfg["minute_refresh_sec"] = 10
    db = journal.conn(tmp_path / "auc_close.db")
    monkeypatch.setattr(eng.history, "load_store", lambda s: None)
    monkeypatch.setattr(eng.llm, "available", lambda c: (False, ""))
    e = eng.Engine(cfg, db=db)

    e._clock_override = datetime(2026, 11, 11, 14, 58)
    e.new_day("2026-11-11")
    r = e.rt["002555"]
    ts_1456 = eng._hm_ts("2026-11-11", 1456)
    r.chart = [{"t": ts_1456, "p": 10.20, "v": 10.15, "vol": 120.0, "up": True, "chg": 2.0, "phase": "cont"}]
    r.chart_preview = False

    monkeypatch.setattr(
        eng.feed,
        "quotes",
        lambda syms: {
            "002555": {
                "名称": "三七互娱", "最新价": 10.20, "昨收": 10.0, "今开": 10.0,
                "涨跌幅": 2.0, "成交量_手": 250000, "成交额_万": 25500.0,
                "最高": 10.25, "最低": 10.0, "成交量": 250000, "时间": "20261111145810",
                "五档": {"买": [("10.25", "900")], "卖": [("10.25", "900")]},
            }
        },
    )
    e.last_minutes = 10**12  # 避免 14:58 这步提前拉分钟线
    e.tick(datetime(2026, 11, 11, 14, 58))

    pts_live = e.payload()["stocks"][0]["chart"]
    assert len(pts_live) == 2
    assert pts_live[-1]["t"] == eng._hm_ts("2026-11-11", 1458)
    assert pts_live[-1]["p"] == pytest.approx(10.25)
    assert pts_live[-1]["phase"] == "close"
    assert pts_live[-1]["vol"] == 0.0  # 防止累计成交量炸穿柱图坐标

    # 切到 15:01 收盘竞价撮合结算窗口（1500..1503），即使距离上次抓分钟线只有 15 秒（< 600s），也应触发快刷拿到 15:00 收盘 bar
    import time as _t
    minute_calls = []
    monkeypatch.setattr(
        eng,
        "fetch_intraday_minutes_once",
        lambda sym, **kwargs: (minute_calls.append(sym), _tx_minutes_242("20261111", 4000.0 if "000300" in sym else 10.0))[1],
    )
    e.last_minutes = _t.time() - 15.0
    e.tick(datetime(2026, 11, 11, 15, 1))

    assert len(minute_calls) >= 4
    pts_settled = e.payload()["stocks"][0]["chart"]
    assert pts_settled[-1]["t"] == eng._hm_ts("2026-11-11", 1500)
    assert pts_settled[-1]["phase"] == "close"
    assert pts_settled[-1]["vol"] == 50000.0


def test_seed_preview_charts_upgrades_238_to_242_tencent_bars(monkeypatch, tmp_path):
    cfg = _cfg()
    cfg["profiles"] = [cfg["profiles"][0]]
    db = journal.conn(tmp_path / "preview_242.db")

    # 构造本地新浪 store（2026-11-10 + 2026-11-11 仅 238 根，缺 09:30 / 14:58 / 14:59）
    sina_slots = (
        [f"09:{m:02d}" for m in range(31, 60)]
        + [f"10:{m:02d}" for m in range(0, 60)]
        + [f"11:{m:02d}" for m in range(0, 31)]
        + [f"13:{m:02d}" for m in range(1, 60)]
        + [f"14:{m:02d}" for m in range(0, 58)]
        + ["15:00"]
    )
    assert len(sina_slots) == 238

    def fake_store(sym):
        base = 4000.0 if sym == "sh000300" else 10.0
        rows = [{"datetime": pd.Timestamp("2026-11-10 15:00"), "close": base, "volume": 100.0, "amount": base * 100.0}]
        for i, hm in enumerate(sina_slots):
            px = base + 0.001 * i
            rows.append({"datetime": pd.Timestamp(f"2026-11-11 {hm}"), "close": px, "volume": 100.0, "amount": px * 100.0})
        return pd.DataFrame(rows)

    monkeypatch.setattr(eng.history, "load_store", fake_store)
    monkeypatch.setattr(eng.llm, "available", lambda c: (False, ""))

    e = eng.Engine(cfg, db=db, allow_preview_minutes=True)
    monkeypatch.setattr(
        eng.feed,
        "minutes",
        lambda sym: _tx_minutes_242("20261111", 4000.0 if sym == "sh000300" else 10.0),
    )
    e.new_day("2026-11-12")

    r = e.rt["002555"]
    assert r.chart_preview is True
    assert r.preview_date == "2026-11-11"
    assert len(r.chart) == 242
    assert r.chart[0]["t"] == eng._hm_ts("2026-11-11", 930)
    assert r.chart[0]["phase"] == "open"
    assert [pt["t"] for pt in r.chart[-4:]] == [
        eng._hm_ts("2026-11-11", hm) for hm in (1457, 1458, 1459, 1500)
    ]
    assert all(pt["phase"] == "close" for pt in r.chart[-4:])
    # 原始 prev_days 不被预览补全改写
    orig_day_cnt = int((e.prev_days["002555"]["datetime"].dt.strftime("%Y-%m-%d") == "2026-11-11").sum())
    assert orig_day_cnt == 238


def test_static_edge_padding_and_zones_contract():
    from pathlib import Path

    static_dir = Path("quant_orchestrator/watch/static")
    html = (static_dir / "index.html").read_text(encoding="utf-8")
    js = (static_dir / "app.js").read_text(encoding="utf-8")
    css = (static_dir / "style.css").read_text(encoding="utf-8")
    assert 'id="chart-zones"' in html
    assert "style.css?v=42" in html and "app.js?v=71" in html
    assert "fixLeftEdge: false" in js
    assert "minimumHeight: 30" in js
    assert "_edgePad" in js and "_buildTimelineSlots" in js and "_renderZones" in js
    assert "fmtShou" in js and "fmtBarAmt" in js and "chart-vol-readout" in js and "分钟成交" in js
    assert "app.layers.volume" in js and "app.layers.vol)" not in js and "app.layers.vol " not in js
    assert "早盘竞价" in js and "尾盘竞价" in js
    assert ".zone-band.pre" in css and ".zone-band.close" in css and ".vol-readout" in css
    assert 'id="report-content"' in html and 'id="btn-report-copy"' in html and 'data-report-range="today"' in html
    assert "function renderReport(" in js and "reportSignalRow" in js and "copyReportText" in js
    assert ".report-rate-ring" in css and ".report-signal-row" in css and ".report-flow" in css
    assert "#report-modal .report-modal-panel" in css and "scrollbar-gutter: stable" in css
    assert "will-change: scroll-position" in css and "backdrop-filter: none" in css


# --------------------------------------------------------------------------- #
# 设置界面（模型与厂商级联切换 / 备用A+B故障切换 / Token看板 / 与推送分开）
# --------------------------------------------------------------------------- #
def test_save_ai_validates_bounds_and_persists(tmp_path):
    p = tmp_path / "ai_watch.json"
    cfg = _cfg()
    cfg["push"]["feishu_webhook"] = "https://example.invalid/hook"
    p.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")

    with pytest.raises(ValueError, match="http"):
        settings.save_ai(cfg, {"ai_base_url": "ftp://bad"}, path=p)
    with pytest.raises(ValueError, match="model"):
        settings.save_ai(cfg, {"model": "   "}, path=p)

    cfg["ai_failover_last"] = {"from_model": "old", "to_model": "new"}
    clean = settings.save_ai(cfg, {
        "ai_base_url": "http://127.0.0.1:3425/v1/",
        "model": "marvis/gpt-4o",
        "live_ai_model": "qoder-cn/glm-5",
        "live_ai_max_tokens": 99999,
        "live_ai_timeout_sec": 1,
        "live_ai_prompt_mode": "TRIM",
        "ai_fallback_enabled": "true",
        "ai_fallback_base_url": "https://api.deepseek.com/v1/",
        "ai_fallback_api_key_env": "DEEPSEEK_API_KEY",
        "ai_fallback_model": "deepseek-chat",
        "ai_failover_last": None,
        "unrelated_ignored": "nope",
    }, path=p)

    assert clean["ai_base_url"] == "http://127.0.0.1:3425/v1"
    assert clean["live_ai_max_tokens"] == 16000
    assert clean["live_ai_timeout_sec"] == 5.0
    assert clean["live_ai_prompt_mode"] == "trim"
    assert clean["ai_fallback_enabled"] is True
    assert "ai_failover_last" not in cfg or cfg["ai_failover_last"] is None
    assert "unrelated_ignored" not in clean

    disk = json.loads(p.read_text(encoding="utf-8"))
    assert disk["ai_base_url"] == "http://127.0.0.1:3425/v1"
    assert disk["live_ai_model"] == "qoder-cn/glm-5"
    assert disk["push"]["feishu_webhook"] == "https://example.invalid/hook"
    assert "ai_failover_last" not in disk


def test_llm_telemetry_masking_and_env_secret_hygiene(monkeypatch):
    assert llm.mask_account("5399849@qq.com") == "53***@qq.com"
    assert llm.mask_account("alice") == "al***"
    assert llm.mask_account("") == "--"

    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-TOPSECRET-VALUE-XYZ")
    keys = llm.detect_env_keys(["CUSTOM_TEST_KEY"])
    dumped = json.dumps(keys, ensure_ascii=False)
    assert "sk-TOPSECRET-VALUE-XYZ" not in dumped
    ds_entry = next(x for x in keys if x["name"] == "DEEPSEEK_API_KEY")
    assert ds_entry == {"name": "DEEPSEEK_API_KEY", "configured": True}

    class FakeResp:
        def __init__(self, code, data):
            self.status_code = code
            self._data = data

        def json(self):
            return self._data

    def fake_get(url, **kwargs):
        if url == "http://127.0.0.1:3425/v1/models":
            return FakeResp(200, {"data": [
                {"id": "marvis/gpt-4o", "owned_by": "marvis", "display_name": "GPT-4o",
                 "context_length": 128000, "pricing": {"prompt": 0, "completion": 0}},
                {"id": "codex/gpt-5.3-codex", "owned_by": "codex", "display_name": "GPT-5.3",
                 "context_length": 400000},
                {"id": "workbuddy/kimi-k2.5", "owned_by": "workbuddy", "pricing": {"prompt": 0, "completion": 0}},
            ]})
        if url == "http://127.0.0.1:3425/":
            return FakeResp(200, {"name": "magpie", "version": "0.1.3853", "models": 3})
        if url == "http://127.0.0.1:3425/v1/magpie/quotas":
            return FakeResp(200, {"data": [
                {"provider": "marvis", "name": "Marvis", "plan": "free", "user": "user-secret@qq.com",
                 "windows": [{"name": "Total Credits", "remaining": 100.0, "used": 0.0, "display": "10,000,000/10,000,000"}]},
                {"provider": "codex", "name": "Codex", "plan": "plus", "user": "dev@example.com",
                 "windows": [{"name": "5h", "remaining": 86.0}, {"name": "Weekly", "remaining": 10.0}]},
                {"provider": "workbuddy", "name": "WorkBuddy", "user": "wb@example.com",
                 "error": "token expired", "windows": [{"name": "Total", "remaining": 0.0}]},
            ]})
        if url == "http://127.0.0.1:3425/v1/magpie/usage":
            return FakeResp(200, {
                "period": "today", "since": "2026-11-14T00:00:00Z", "calls": 18, "errors": 2,
                "input": 25000, "output": 4000, "cache_read": 9000, "reasoning": 500,
                "cost": 0.0123, "credits": 12.5, "timed": 9, "ttft_ms": 4500,
                "models": [{"provider": "marvis", "model": "gpt-4o", "host": "secret-host@qq.com",
                            "calls": 15, "errors": 1, "input": 20000, "output": 3500, "cache_read": 8000}],
                "series": [{"label": "10:00", "calls": 8, "errors": 0, "input": 10000, "output": 1500}],
            })
        return FakeResp(404, {})

    monkeypatch.setattr(llm.requests, "get", fake_get)

    pm = llm.probe_models("http://127.0.0.1:3425/v1")
    assert pm["ok"] is True and pm["preset"] == "magpie"
    vendors = {v["vendor"]: v for v in pm["vendors"]}
    assert set(vendors) == {"marvis", "codex", "workbuddy"}
    assert vendors["marvis"]["free_count"] == 1

    mag = llm.probe_magpie_telemetry("http://127.0.0.1:3425/v1", period="today")
    dumped_mag = json.dumps(mag, ensure_ascii=False)
    assert "user-secret@qq.com" not in dumped_mag
    assert "secret-host@qq.com" not in dumped_mag
    assert "us***@qq.com" in dumped_mag
    v_stats = {v["provider"]: v for v in mag["vendors"]}
    assert v_stats["marvis"]["status"] == "ok" and v_stats["marvis"]["best_remaining_pct"] == 100.0
    assert v_stats["codex"]["status"] == "low" and v_stats["codex"]["best_remaining_pct"] == 10.0
    assert v_stats["workbuddy"]["status"] == "exhausted" and v_stats["workbuddy"]["usable_accounts"] == 0
    assert mag["usage"]["avg_ttft_ms"] == 500
    assert mag["usage"]["top_models"][0]["model"] == "marvis/gpt-4o"


def test_quota_display_preserves_magpie_window_boundaries():
    from pathlib import Path
    import shutil
    import subprocess

    node = shutil.which("node")
    if not node:
        pytest.skip("额度展示回归需要 Node.js")
    script = Path("quant_orchestrator/watch/static/app.js").read_text(encoding="utf-8")
    helpers = script[script.index("  function normalizedQuotaPct("):script.index("  function quotaRingSvg(")]
    sorting = script[script.index("  function sortedVendorsWithQuotas("):script.index("  function vendorOptionText(")]
    # 以实际探针产生的一位小数汇总值和原始窗口，一起验证旧版服务的前端显示。
    cases = []
    for windows, raw, label, tone in [
        ([("hourly", 0.01), ("Total Credits", 69.99)], 69.99, "69.99%", "low"),
        ([("hourly", 80), ("weekly", 0.04)], 0.04, "0.04%", "low"),
        ([("总积分", 99.99), ("令牌用量", 0.01)], 99.99, "99.99%", "ok"),
        ([("weekly", 0.00001)], 0.00001, "<0.01%", "low"),
        ([("weekly", 69.99999999)], 69.99999999, "<70%", "low"),
        ([("weekly", 99.99999999)], 99.99999999, "<100%", "ok"),
        ([("weekly", 83.123456789)], 83.1, "83.1%", "ok"),
        ([("weekly", 0)], 0, "0%", "exhausted"),
        ([("weekly", 70)], 70, "70%", "ok"),
    ]:
        rows = [{"name": name, "remaining": pct} for name, pct in windows]
        account = {"windows": rows, "remaining_pct": llm._pick_account_remaining(rows, False)}
        cases.append([account, raw, label, tone])
    checks = """
const assert = require("node:assert/strict");
for (const [account, raw, label, tone] of cases) {
  const vendor = {accounts: [account], best_remaining_pct: account.remaining_pct};
  assert.equal(vendorQuotaPct(vendor), raw);
  assert.equal(quotaPctText(raw), label);
  assert.equal(vendorQuotaTone(vendor), tone);
}
assert.equal(accountQuotaPct({remaining_pct: 0, error: "login", windows: [{remaining: 0.04}]}), null);
assert.equal(accountQuotaPct({remaining_pct: 0, windows: [{remaining: 43}]}), 0);
assert.equal(accountQuotaPct({remaining_pct: null, windows: []}), null);
const ranked = sortedVendorsWithQuotas({vendors: [{vendor: "a"}, {vendor: "b"}]}, {vendors: [
  {provider: "a", status: "ok", best_remaining_pct: 70, accounts: [cases[0][0]]},
  {provider: "b", status: "low", best_remaining_pct: 100, accounts: []}
]});
assert.deepEqual(ranked.map(v => [v.vendor, v.quotaStatus]), [["a", "low"], ["b", "ok"]]);
"""
    subprocess.run([node], input="const finite = Number.isFinite;\n" + helpers + sorting
                   + "\nconst cases = " + json.dumps(cases) + ";\n" + checks,
                   text=True, encoding="utf-8", check=True, timeout=15)


def test_settings_ai_endpoints_hot_switch_lan_auth_and_restore_primary(engine, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from quant_orchestrator.watch import server

    save_cfg_path = tmp_path / "ai_watch.json"
    save_cfg_path.write_text(json.dumps(engine.cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-SUPERSECRET-TOKEN-999")
    monkeypatch.setattr(
        llm,
        "probe_models",
        lambda base, env="", timeout=2.5: {
            "ok": True, "error": "", "base_url": base, "api_key_env": env or "MAGPIE_API_KEY",
            "key_ready": True, "preset": llm.preset_for_url(base),
            "models": [{"id": "marvis/gpt-4o", "name": "GPT-4o", "vendor": "marvis", "vendor_label": "腾讯 Marvis",
                        "label": "GPT-4o", "is_free": True, "routing_group": False}],
            "vendors": [{"vendor": "marvis", "label": "腾讯 Marvis", "count": 1, "free_count": 1,
                         "models": [{"id": "marvis/gpt-4o", "name": "GPT-4o", "vendor": "marvis",
                                     "vendor_label": "腾讯 Marvis", "label": "GPT-4o", "is_free": True}]}],
        },
    )
    monkeypatch.setattr(
        llm,
        "probe_magpie_telemetry",
        lambda base, period="today", timeout=1.2: {
            "available": True, "root": "http://127.0.0.1:3425", "version": "0.1.3853",
            "models_count": 16, "vendors": [{"provider": "marvis", "name": "Marvis", "total_accounts": 2,
                                             "usable_accounts": 2, "best_remaining_pct": 100.0, "status": "ok"}],
            "accounts": [], "usage": {"period": period, "calls": 10, "errors": 0, "input": 1000, "output": 200,
                                      "cache_read": 500, "reasoning": 0, "cost": 0.0, "credits": 0.0,
                                      "avg_ttft_ms": 220, "top_models": [], "series": []},
            "error": "",
        },
    )
    monkeypatch.setattr(
        llm,
        "test_connection",
        lambda base, env, model, timeout=15.0: {
            "ok": True, "ms": 145, "json_ok": True,
            "tokens": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
            "model": model, "preview": '{"ok":true}', "error": "",
        },
    )

    client = TestClient(server.create_app(engine.cfg, engine=engine, start_engine=False, config_path=save_cfg_path))
    ov = client.get("/api/llm/overview?period=today")
    assert ov.status_code == 200
    assert "sk-SUPERSECRET-TOKEN-999" not in ov.text
    ov_data = ov.json()
    assert ov_data["magpie"]["available"] is True
    assert "today_live" in ov_data["cockpit_tokens"] and "formal_today" in ov_data["cockpit_tokens"]

    bad = client.post("/api/settings/ai", json={"ai_base_url": "not-a-url"})
    assert bad.status_code == 400

    res = client.post("/api/settings/ai", json={
        "ai_base_url": "http://127.0.0.1:3425/v1",
        "ai_api_key_env": "MAGPIE_API_KEY",
        "model": "marvis/gpt-4o",
        "live_ai_model": "marvis/gpt-4o",
        "ai_fallback_enabled": True,
        "ai_fallback_base_url": "https://api.deepseek.com/v1",
        "ai_fallback_api_key_env": "DEEPSEEK_API_KEY",
        "ai_fallback_model": "deepseek-chat",
    })
    assert res.status_code == 200
    assert engine.cfg["live_ai_model"] == "marvis/gpt-4o"
    assert json.loads(save_cfg_path.read_text(encoding="utf-8"))["model"] == "marvis/gpt-4o"

    tst = client.post("/api/llm/test", json={
        "base_url": "http://127.0.0.1:3425/v1", "api_key_env": "MAGPIE_API_KEY", "model": "marvis/gpt-4o",
    })
    assert tst.status_code == 200 and tst.json()["ok"] is True and tst.json()["json_ok"] is True

    # 正式 AI 通道触发 429 时，B 自动切到备用并支持一键恢复原主模型，且信号落库记录当时使用的 model
    engine.date = "2026-11-12"
    engine._watch_config_path = save_cfg_path

    class FakeTimeoutFut:
        def done(self):
            return True

        def result(self):
            return {
                "day": "2026-11-12",
                "asked_at": datetime(2026, 11, 12, 10, 5, 0),
                "op": "OP1",
                "side": "BUY_T",
                "row": {"close": 10.0, "dev": -0.006},
                "trigger_price": 10.0,
                "verdict": brain.Verdict(action="PASS", confidence=0, reason="AI 调用失败: RateLimitError 429"),
                "elapsed_ms": 200,
                "raw": "",
                "err": "RateLimitError: 429 quota exceeded",
                "ctx": "{}",
                "stat": {},
                "model": "marvis/gpt-4o",
            }

    engine.futures.append(("002555", FakeTimeoutFut()))
    monkeypatch.setattr(
        notify, "send",
        lambda *a, **kw: [{"channel": "QQ邮箱", "ok": True, "error": "", "ms": 1}],
    )
    engine.collect(datetime(2026, 11, 12, 10, 5, 2))
    assert engine.cfg["model"] == "deepseek-chat"
    assert engine.cfg["ai_failover_last"]["from_model"] == "marvis/gpt-4o"
    sigs = journal.signals_on(engine.db, "2026-11-12", "002555")
    assert sigs and sigs[-1]["model"] == "marvis/gpt-4o"

    rst = client.post("/api/settings/ai/restore_primary")
    assert rst.status_code == 200
    assert engine.cfg["model"] == "marvis/gpt-4o"
    assert engine.cfg["ai_base_url"] == "http://127.0.0.1:3425/v1"
    assert engine.cfg.get("ai_failover_last") is None

    # --lan 口令鉴权同样覆盖设置与模型探针接口
    lan_client = TestClient(server.create_app(engine.cfg, engine=engine, start_engine=False, lan_token="secret-lan-token"))
    assert lan_client.get("/api/llm/overview").status_code == 401
    assert lan_client.post("/api/settings/ai", json={"model": "deepseek-chat"}).status_code == 401
    assert lan_client.get("/api/llm/overview", headers={"Authorization": "Bearer secret-lan-token"}).status_code == 200


def test_failover_notice_retries_and_tracks_delivery(tmp_path, monkeypatch):
    cfg = _cfg()
    cfg["ai_failover_last"] = {
        "ts": "2026-11-17 11:03:00", "channel": "live", "reason": "429 quota exceeded",
        "from_base_url": "http://127.0.0.1:3425/v1", "from_api_key_env": "MAGPIE_API_KEY",
        "from_model": "codex/gpt-5.6-luna", "from_live_model": "marvis/deepseek-v4-1-flash-261017",
        "to_base_url": "http://127.0.0.1:3425/v1", "to_api_key_env": "MAGPIE_API_KEY",
        "to_model": "codearts/deepseek-v4.1-flash-1017",
        "notify": {"state": "pending", "attempts": 0, "last_error": ""},
    }
    e = eng.Engine(cfg, db=journal.conn(tmp_path / "failover.db"))
    results = [
        [{"channel": "QQ邮箱", "ok": False, "error": "SMTP timeout", "ms": 8000}],
        [{"channel": "QQ邮箱", "ok": True, "error": "", "ms": 120}],
    ]
    monkeypatch.setattr(notify, "send", lambda *a, **kw: results.pop(0))
    now = datetime(2026, 11, 17, 11, 3, 2)
    snap = copy.deepcopy(cfg["ai_failover_last"])
    try:
        e._deliver_failover_notice(snap, e._failover_message(snap), now)
        rec = e.cfg["ai_failover_last"]["notify"]
        assert rec["state"] == "failed" and rec["attempts"] == 1
        assert "SMTP timeout" in rec["last_error"]
        assert llm.public_ai_state(e.cfg)["ai_failover_last"]["notify"]["state"] == "failed"

        e._deliver_failover_notice(snap, e._failover_message(snap), now + timedelta(seconds=30))
        rec = e.cfg["ai_failover_last"]["notify"]
        assert rec["state"] == "delivered" and rec["attempts"] == 2 and rec["sent_at"]
        assert e._maybe_retry_failover_notice(now + timedelta(minutes=10)) is False
    finally:
        e.close()


def test_failover_notice_in_app_only_and_not_resurrected_after_restore(tmp_path, monkeypatch):
    cfg = _cfg()
    cfg["ai_failover_last"] = {
        "ts": "2026-11-17 11:03:00", "channel": "formal", "reason": "402 balance",
        "from_model": "codex/gpt-5.6-luna", "from_live_model": "marvis/deepseek-v4-1-flash-261017",
        "from_base_url": "http://127.0.0.1:3425/v1", "from_api_key_env": "MAGPIE_API_KEY",
        "to_base_url": "http://127.0.0.1:3425/v1", "to_api_key_env": "MAGPIE_API_KEY",
        "to_model": "codearts/deepseek-v4.1-flash-1017",
        "notify": {"state": "pending", "attempts": 0, "last_error": ""},
    }
    e = eng.Engine(cfg, db=journal.conn(tmp_path / "failover_inapp.db"))
    monkeypatch.setattr(notify, "send", lambda *a, **kw: [])
    now = datetime(2026, 11, 17, 11, 3, 2)
    snap = copy.deepcopy(cfg["ai_failover_last"])
    try:
        e._deliver_failover_notice(snap, e._failover_message(snap), now)
        rec = e.cfg["ai_failover_last"]["notify"]
        assert rec["state"] == "in_app_only" and "未配置" in rec["last_error"]
        assert e._maybe_retry_failover_notice(now + timedelta(hours=1)) is False

        e.cfg["ai_failover_last"] = None
        e._deliver_failover_notice(snap, e._failover_message(snap), now + timedelta(seconds=30))
        assert e.cfg["ai_failover_last"] is None
    finally:
        e.close()


def test_failover_notice_retry_scheduler_respects_backoff(tmp_path, monkeypatch):
    cfg = _cfg()
    cfg["ai_failover_last"] = {
        "ts": "2026-11-17 11:03:00", "channel": "live", "reason": "429",
        "from_model": "a", "from_live_model": "a", "to_model": "b",
        "notify": {"state": "failed", "attempts": 1, "last_attempt_at": "2026-11-17 11:03:00",
                   "last_error": "timeout"},
    }
    e = eng.Engine(cfg, db=journal.conn(tmp_path / "failover_sched.db"))
    calls = []
    monkeypatch.setattr(e, "_queue_failover_notice",
                        lambda now, force=False: calls.append(force) or True)
    try:
        assert e._maybe_retry_failover_notice(datetime(2026, 11, 17, 11, 3, 10)) is False
        assert e._maybe_retry_failover_notice(datetime(2026, 11, 17, 11, 3, 31)) is True
        assert calls == [False]
    finally:
        e.close()


def test_manual_route_change_clears_resolved_failover_banner(engine):
    engine.cfg["ai_failover_last"] = {
        "ts": "2026-11-17 11:03:00", "channel": "live",
        "from_model": "old", "from_live_model": "old", "to_model": "backup",
        "notify": {"state": "delivered", "attempts": 1},
    }
    engine.apply_ai_settings({"model": "manual-new", "live_ai_model": "manual-new-live"},
                             reset_breaker=False)
    assert engine.cfg.get("ai_failover_last") is None


def test_toggle_live_shadow_does_not_clear_failover_record(engine):
    rec = {
        "ts": "2026-11-17 11:03:00", "channel": "live",
        "from_model": "old", "from_live_model": "old", "to_model": "backup",
        "notify": {"state": "delivered", "attempts": 1},
    }
    engine.cfg["ai_failover_last"] = copy.deepcopy(rec)
    engine.apply_ai_settings({"live_shadow_enabled": False}, reset_breaker=False)
    assert engine.cfg["ai_failover_last"]["to_model"] == "backup"


def test_report_exposes_digest_state_and_manual_resend(engine, monkeypatch):
    from fastapi.testclient import TestClient
    from quant_orchestrator.watch import server

    date, title = engine.date, f"📊 {engine.date} 做T日小结"
    assert journal.claim_daily_digest(engine.db, date, title, "body", datetime(2026, 11, 11, 15, 5))
    journal.finish_daily_digest(engine.db, date, True, "", datetime(2026, 11, 11, 15, 5, 1))
    client = TestClient(server.create_app(engine.cfg, engine=engine, start_engine=False))
    rep = client.get("/api/report")
    assert rep.status_code == 200
    assert rep.json()["digest"]["state"] == "sent"
    assert rep.json()["digest_date"] == date
    res = client.post("/api/digest/resend", json={"date": date})
    assert res.status_code == 200 and res.json()["queued"] is True


def test_settings_ui_separation_and_push_tabs_contract():
    from pathlib import Path

    static_dir = Path("quant_orchestrator/watch/static")
    html = (static_dir / "index.html").read_text(encoding="utf-8")
    js = (static_dir / "app.js").read_text(encoding="utf-8")
    css = (static_dir / "style.css").read_text(encoding="utf-8")

    # 顶栏推送与设置分开，各自具备独立弹窗，同时设置内带通知与 QQ 邮箱标签页
    assert 'id="btn-push"' in html and 'id="btn-settings"' in html and 'id="settings-warn-dot"' in html
    assert 'id="push-modal"' in html and 'id="settings-modal"' in html
    assert 'data-settings-tab="models"' in html and 'data-settings-tab="tokens"' in html and 'data-settings-tab="push"' in html
    assert "#E2E8F0" not in js and "#e2e8f0" not in js.lower()
    assert "renderPushPanelInto" in js and "data-push-key" in js and '"setpush"' in js
    assert "set-live" in js and "set-formal" in js and "set-fb" in js and "renderVendorAndModelSelectors" in js
    assert "/api/llm/overview" in js and "/api/settings/ai" in js and "/api/settings/ai/restore_primary" in js
    assert "/api/settings/ai/notify_retry" in js and "retry-ai-notice" in js and "btn-retry-ai-notice" in js
    assert "选用此厂商" in js and "切换模型" in js and "btn-restore-primary" in js
    assert "ai_failover_last" in js and "模型已自动切换" in js and "settings-warn-dot" in js
    assert ".settings-modal-panel" in css and ".quota-card" in css and ".btn-warn-dot" in css
    assert ".report-digest-state" in css and ".settings-alert-actions" in css
    assert "quota-ring-svg" in js and "storage-bar" in js and "trend-chart-host" in js and "route-flow" in js and "apple-switch" in js
    assert ".quota-ring-svg" in css and ".storage-bar" in css and ".trend-chart-host" in css and ".route-flow" in css and ".apple-switch" in css
    assert "enhanceAppleSelects" in js and "ap-sel-popover" in js and "vendorQuickPillsHtml" in js and "isSettingsDirty" in js
    assert "positionPopover" in js and "onWheel" in js and "overscroll-behavior: contain" in css
    assert "color-scheme: dark" in css and ".ap-sel-popover" in css and ".vendor-pill" in css
    assert "Number(livePxRaw) > 0" in js and "app.js?v=71" in html
    assert 'id="btn-report-digest"' in html and 'id="report-digest-state"' in html
    assert "/api/digest/resend" in js and "renderDigestState" in js and "btn-report-digest" in js


def test_monday_open_readiness_guards(tmp_path, monkeypatch):
    from quant_orchestrator.watch import history, journal

    # 1. SQLite on-disk connection enables WAL mode & survives busy concurrent use
    db_path = tmp_path / "wal_check.db"
    db = journal.conn(db_path)
    try:
        mode = db.execute("PRAGMA journal_mode").fetchone()[0]
        assert str(mode).lower() == "wal"
    finally:
        db.close()

    # 2. Legacy calib.json missing D-011 fields auto-upgrades without redundant network fetch when parquets exist
    monkeypatch.setattr(history, "STORE", tmp_path)
    calib_path = tmp_path / "calib.json"
    monkeypatch.setattr(history, "CALIB_PATH", calib_path)
    cfg = _cfg()
    cfg["profiles"] = cfg["profiles"][:1]
    t1 = pd.date_range("2026-11-11 09:31", periods=120, freq="1min")
    t2 = pd.date_range("2026-11-11 13:01", periods=120, freq="1min")
    times = t1.append(t2)
    for sym in {cfg["profiles"][0]["stock_code"], cfg["profiles"][0]["anchors"]["leader_code"],
                cfg["profiles"][0]["anchors"]["sector_etf"], cfg["profiles"][0]["anchors"]["market_index"]}:
        pd.DataFrame({
            "datetime": times, "open": 10.0, "high": 10.1, "low": 9.9, "close": 10.0,
            "volume": 100.0, "amount": 1000.0,
        }).to_parquet(tmp_path / f"{history.tsym(sym)}.parquet")
    calib_path.write_text(json.dumps({
        "002555": {"thresholds": {"vwap_bias_buy": -0.015, "vwap_bias_sell": 0.015}},
    }), "utf-8")
    fetch_calls = []
    monkeypatch.setattr(history, "update_store", lambda syms: fetch_calls.append(syms) or {})
    done = history.ensure_calibrated(cfg, fetch=True)
    assert done == ["002555"] and fetch_calls == []
    upgraded = json.loads(calib_path.read_text("utf-8"))["002555"]
    assert "tp_sl_tier" in upgraded and "cost_limit_pct" in upgraded
    assert upgraded["thresholds"]["vwap_bias_buy"] >= -cfg["vwap_bias_cap"]


def test_website_logo_and_favicon_routes(engine):
    from fastapi.testclient import TestClient
    from quant_orchestrator.watch import server

    app = server.create_app(engine.cfg, engine=engine, start_engine=False, lan_token="logo-pass")
    client = TestClient(app, client=("127.0.0.1", 50000))
    html = client.get("/").text
    assert 'href="/static/favicon.svg?v=35"' in html
    assert 'href="/static/favicon-32.png?v=35"' in html
    assert 'href="/static/apple-touch-icon.png?v=35"' in html
    assert 'class="brand-logo"' in html
    assert client.get("/favicon.ico").status_code == 200
    assert "<svg" in client.get("/static/favicon.svg?v=35").text
    assert client.get("/static/favicon-32.png?v=35").content[:4] == b"\x89PNG"
    assert client.get("/static/apple-touch-icon.png?v=35").content[:4] == b"\x89PNG"
    # LAN unauthenticated browsers may still fetch favicon cleanly before login
    lan_client = TestClient(app, client=("192.168.1.99", 50002))
    assert lan_client.get("/favicon.ico").status_code == 200
    assert lan_client.get("/static/favicon.svg?v=35").status_code == 200


def test_migration_bundle_roundtrip_wal_and_guards(tmp_path, monkeypatch):
    import os
    import sqlite3
    import sys
    import zipfile
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from quant_orchestrator.watch import __main__ as cli_main
    from quant_orchestrator.watch import bundle

    src_root = tmp_path / "src"
    (src_root / "quant_orchestrator").mkdir(parents=True)
    (src_root / "data" / "ai_watch_minutes").mkdir(parents=True)
    (src_root / "quant_orchestrator" / ".env").write_text("DEEPSEEK_API_KEY=sk-test-secret\n", "utf-8")
    (src_root / "data" / "ai_watch.json").write_text('{"model":"codex/gpt-6-luna"}', "utf-8")
    (src_root / "data" / "ai_watch_calib.json").write_text('{"002555":{"tp_sl_tier":"low_amp"}}', "utf-8")
    (src_root / "data" / "a_share_trade_days.json").write_text('["2026-11-16"]', "utf-8")
    (src_root / "data" / "ai_watch_minutes" / "sz002555.parquet").write_bytes(b"PAR1test")

    # Open WAL DB and keep uncommitted-to-checkpoint frames in -wal while exporting
    src_db_path = src_root / "data" / "ai_watch.db"
    db = journal.conn(src_db_path)
    db.execute(
        "INSERT INTO snapshots(ts, code, price, chg, volume, amount) VALUES (?, ?, ?, ?, ?, ?)",
        ("2026-11-14 10:00:00", "002555", 15.5, 0.0, 100.0, 1550.0),
    )
    db.commit()

    out_file = tmp_path / "out" / "state.qowatch"
    try:
        info = bundle.export_bundle(out_file, "pass-phrase-123", root=src_root)
    finally:
        db.close()

    assert out_file.exists() and info["file_count"] == 6
    assert "DEEPSEEK_API_KEY" not in info and "pass-phrase-123" not in json.dumps(info)

    # Wrong passphrase fails closed without creating dst files
    dst_root = tmp_path / "dst"
    with pytest.raises(ValueError, match="口令错误"):
        bundle.import_bundle(out_file, "wrong-pass", root=dst_root)
    assert not (dst_root / "quant_orchestrator" / ".env").exists()

    # Pre-seed stale WAL sidecar on target and verify clean restore + WAL cleanup
    (dst_root / "data").mkdir(parents=True)
    (dst_root / "data" / "ai_watch.db-wal").write_bytes(b"stale-wal")
    res = bundle.import_bundle(out_file, "pass-phrase-123", root=dst_root)
    assert len(res["restored"]) == 6
    assert not (dst_root / "data" / "ai_watch.db-wal").exists()
    assert (dst_root / "quant_orchestrator" / ".env").read_text("utf-8") == "DEEPSEEK_API_KEY=sk-test-secret\n"
    assert (dst_root / "data" / "ai_watch_minutes" / "sz002555.parquet").read_bytes() == b"PAR1test"

    restored_conn = sqlite3.connect(str(dst_root / "data" / "ai_watch.db"))
    try:
        assert restored_conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert restored_conn.execute("SELECT COUNT(*) FROM snapshots WHERE code='002555'").fetchone()[0] == 1
    finally:
        restored_conn.close()

    # force=False skips pre-existing file
    (dst_root / "data" / "ai_watch.json").write_text('{"model":"keep-local"}', "utf-8")
    res2 = bundle.import_bundle(out_file, "pass-phrase-123", root=dst_root, force=False)
    assert "data/ai_watch.json" in res2["skipped"]
    assert json.loads((dst_root / "data" / "ai_watch.json").read_text("utf-8"))["model"] == "keep-local"

    # Reject zip-slip / unallowlisted path even if encrypted with valid key
    bad_zip = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("../escape.txt", "boom")
        zf.writestr("MANIFEST.json", json.dumps({"version": 1, "files": [{"path": "../escape.txt", "size": 4, "sha256": "x"}]}))
    salt = os.urandom(bundle.SALT_LEN)
    nonce = os.urandom(bundle.NONCE_LEN)
    bad_pkg = tmp_path / "bad.qowatch"
    bad_pkg.write_bytes(bundle.MAGIC + salt + nonce + AESGCM(bundle._derive_key("p1", salt)).encrypt(nonce, bad_zip.read_bytes(), bundle.MAGIC))
    with pytest.raises(ValueError, match="穿越|非法"):
        bundle.import_bundle(bad_pkg, "p1", root=dst_root)

    # CLI subcommands dispatch export-bundle / import-bundle cleanly
    cli_dst = tmp_path / "cli_dst"
    monkeypatch.setattr(bundle, "ROOT", src_root)
    cli_pkg = tmp_path / "cli.qowatch"
    monkeypatch.setattr(sys, "argv", ["watch", "export-bundle", "--out", str(cli_pkg), "--passphrase", "cli-pw"])
    assert cli_main.main() == 0 and cli_pkg.exists()
    monkeypatch.setattr(bundle, "ROOT", cli_dst)
    monkeypatch.setattr(sys, "argv", ["watch", "import-bundle", str(cli_pkg), "--passphrase", "cli-pw"])
    assert cli_main.main() == 0
    assert (cli_dst / "data" / "ai_watch.json").read_text("utf-8") == '{"model":"codex/gpt-6-luna"}'


def test_mobile_stream_notify_cache_and_live_max_tokens_3200(engine):
    import asyncio
    from pathlib import Path
    from fastapi.testclient import TestClient
    from quant_orchestrator.watch import server

    assert settings.DEFAULT["live_ai_max_tokens"] == 6000

    app = server.create_app(engine.cfg, engine=engine, start_engine=False)
    client = TestClient(app, client=("127.0.0.1", 50000))

    static_resp = client.get("/static/app.js?v=71")
    assert static_resp.status_code == 200
    assert "max-age=86400" in static_resp.headers.get("cache-control", "")
    fav_resp = client.get("/favicon.ico")
    assert fav_resp.status_code == 200
    assert "max-age=86400" in fav_resp.headers.get("cache-control", "")

    js = (Path("quant_orchestrator/watch/static/app.js")).read_text(encoding="utf-8")
    for needle in ("bootLoad", "skip_initial=1", "mode=notify", "AbortController", "refreshInFlight"):
        assert needle in js

    route = next(r for r in app.routes if getattr(r, "path", None) == "/api/stream")

    async def _read_first_chunk(skip_initial: int, mode: str) -> str:
        resp = await route.endpoint(skip_initial=skip_initial, mode=mode)
        try:
            chunk = await anext(resp.body_iterator)
            return chunk.decode("utf-8") if isinstance(chunk, bytes) else chunk
        finally:
            await resp.body_iterator.aclose()

    ready_frame = asyncio.run(_read_first_chunk(1, "notify"))
    assert len(ready_frame.encode("utf-8")) < 100
    assert ready_frame.startswith("data: ")
    ready_obj = json.loads(ready_frame[6:].strip())
    assert ready_obj["type"] == "ready"

    full_frame = asyncio.run(_read_first_chunk(0, "full"))
    full_obj = json.loads(full_frame[6:].strip())
    assert "stocks" in full_obj


def test_three_stage_guarded_overnight_outcome_and_engine_lifecycle(tmp_path, monkeypatch):
    """D-015 三段式跨日护栏：日内严守止损 + 尾盘幸存留仓 + 次日全天止盈/09:40后宽止损/2日限时。"""
    # 1. history.outcome 对账验证
    # 1a. 当日盘中跌破 -1.5% 硬止损 → 立即止损，即使次日大涨也不留过夜
    d0 = _day([10.0, 9.84, 9.95], start="2026-11-11 10:00")
    d1_up = _day([9.95, 10.20], start="2026-11-12 09:30")
    o_intraday_sl = history.outcome(d0, 0, "BUY_T", 0.011, 0.015, 1452, 0.001,
                                    future_days=[d1_up], overnight_sl=0.020, overnight_sl_hm=940, max_hold_days=2)
    assert o_intraday_sl["result"] == "止损" and o_intraday_sl["overnight"] is False and o_intraday_sl["days_held"] == 0

    # 1b. Day 0 未破硬止损（最低 9.90），Day 1 09:35 早盘急砸 -1.8%（9.82）低于 -1.5% 但未达 09:40 且未触发宽止损，随后 09:37 冲到 10.12 止盈！
    d0_surv = _day([10.0, 9.90, 9.96], start="2026-11-11 14:40")
    d1_spike_tp = _day([9.92, 9.82, 9.75, 10.12], start="2026-11-12 09:34")  # 09:34, 09:35(-1.8%), 09:36(-2.5% 毛刺忽略!), 09:37(+1.2% 止盈)
    o_spike_tp = history.outcome(d0_surv, 0, "BUY_T", 0.011, 0.015, 1452, 0.001,
                                 future_days=[d1_spike_tp], overnight_sl=0.020, overnight_sl_hm=940, max_hold_days=2)
    assert o_spike_tp["result"] == "止盈" and o_spike_tp["overnight"] is True and o_spike_tp["days_held"] == 1
    assert o_spike_tp["gross"] == pytest.approx(0.011)

    # 1c. Day 1 09:40 之后跌破 -2.0% 宽止损 → 无开盘价时按越线收盘价估算
    d1_real_sl = _day([9.85, 9.78], start="2026-11-12 09:40")  # 09:41 为生效后第一根结束的分钟线
    o_ov_sl = history.outcome(d0_surv, 0, "BUY_T", 0.011, 0.015, 1452, 0.001,
                              future_days=[d1_real_sl], overnight_sl=0.020, overnight_sl_hm=940, max_hold_days=2)
    assert o_ov_sl["result"] == "止损" and o_ov_sl["overnight"] is True
    assert o_ov_sl["gross"] == pytest.approx(-0.022)

    # 1d. 跨满 2 个交易日到 Day 2 14:52 仍未到止盈/宽止损 → 尾盘限时了结
    d1_flat = _day([9.95, 10.02], start="2026-11-12 10:00")
    d2_cap = _day([10.01, 10.04, 10.20], start="2026-11-13 14:51")  # 14:51, 14:52=10.04, 14:53=10.20(不看)
    o_cap = history.outcome(d0_surv, 0, "BUY_T", 0.011, 0.015, 1452, 0.001,
                            future_days=[d1_flat, d2_cap], overnight_sl=0.020, overnight_sl_hm=940, max_hold_days=2)
    assert o_cap["result"] == "尾盘了结" and o_cap["overnight"] is True and o_cap["days_held"] == 2
    assert o_cap["gross"] == pytest.approx(10.04 / 10.0 - 1.0)

    # 2. 盯盘 Engine 跨日状态流转：Day 0 留仓 → Day 1 开盘锁定新开仓 → 09:35 抗毛刺 → 09:37 止盈结单并解锁新开仓
    sent = []
    monkeypatch.setattr(notify, "send", lambda cfg, msg, only=None: sent.append(msg) or [])
    monkeypatch.setattr(history, "load_store", lambda s: None)
    db = journal.conn(tmp_path / "ov_engine.db")
    cfg = _cfg()
    cfg["trade_cal_path"] = None
    e = eng.Engine(cfg, db=db)

    # Day 0: 2026-11-11 BUY_T @ 10.00, TP=10.11, SL=9.85; 14:52 现价 9.96 留仓过夜
    e.new_day("2026-11-11")
    sid = journal.add_signal(
        db, ts="2026-11-11 10:00:00", date="2026-11-11", code="002555", name="三七互娱",
        op="急跌错杀", side="BUY_T", price=10.0, target=10.11, stop=9.85,
        valid_until="2026-11-11 10:03:00", approved=1, state="IN_POSITION", fill_price=10.0, shares=2000,
    )
    r = e.rt["002555"]
    r.state = "IN_POSITION"
    r.t_count = 1
    r.position = {"id": sid, "side": "BUY_T", "op": "急跌错杀", "fill": 10.0, "shares": 2000,
                  "target": 10.11, "stop": 9.85, "cost_pct": 0.003}
    e.quotes["002555"] = {"最新价": 9.96, "时间": "20261111145200"}
    e.manage(datetime(2026, 11, 11, 14, 52))
    assert r.state == "IN_POSITION" and r.position["overnight_notified"] is True
    assert journal.get_signal(db, sid)["state"] == "IN_POSITION"

    # Day 1: 2026-11-12 开盘切日 → 恢复为隔夜盯盘（第 1/2 日，宽止损 9.80）
    e.new_day("2026-11-12")
    r = e.rt["002555"]
    assert len(r.overnight_positions) == 1
    ov = r.overnight_positions[0]
    assert ov["days_held"] == 1 and ov["overnight_stop"] == pytest.approx(9.80)

    # 持隔夜单期间，evaluate() 必须禁止重复开新仓
    _stub_eval(e, monkeypatch, datetime(2026, 11, 12, 9, 35))
    wakes = []
    e.wake_ai = lambda *a, **k: wakes.append(a)
    e.evaluate(datetime(2026, 11, 12, 9, 35), allow_ai=True)
    assert wakes == []

    # 09:35 出现 -2.5% 开盘毛刺（9.75 < 9.80），因为还没到 09:40，不得触发隔夜止损
    e.quotes["002555"] = {"最新价": 9.75, "时间": "20261112093500"}
    e.manage(datetime(2026, 11, 12, 9, 35))
    assert len(r.overnight_positions) == 1 and journal.get_signal(db, sid)["state"] == "IN_POSITION"

    # 09:37 快速拉回并触及 10.12（>= 10.11 止盈价），全天有效立即接回止盈并清空隔夜单
    e.quotes["002555"] = {"最新价": 10.12, "时间": "20261112093700"}
    e.manage(datetime(2026, 11, 12, 9, 37))
    assert r.overnight_positions == [] and journal.get_signal(db, sid)["state"] == "止盈"
    assert "隔夜接回止盈" in sent[-1]["title"]

    # 3. 验证 09:40 后宽止损 & 第 2 日 14:52 限时了结
    sid2 = journal.add_signal(
        db, ts="2026-11-11 10:00:00", date="2026-11-11", code="002555", name="三七互娱",
        op="急跌错杀", side="BUY_T", price=10.0, target=10.11, stop=9.85,
        valid_until="2026-11-11 10:03:00", approved=1, state="IN_POSITION", fill_price=10.0, shares=2000,
    )
    e.new_day("2026-11-12")
    e.quotes["002555"] = {"最新价": 9.79, "时间": "20261112094100"}
    e.manage(datetime(2026, 11, 12, 9, 41))
    assert len(e.rt["002555"].overnight_positions) == 1
    assert e.rt["002555"].overnight_positions[0]["pending_close"]["reason"] == "止损"
    assert "隔夜护栏止损" in sent[-1]["title"]
    assert e.close_manual(sid2, 9.79, now=datetime(2026, 11, 12, 9, 42)) == "ok"
    assert e.rt["002555"].overnight_positions == [] and journal.get_signal(db, sid2)["state"] == "止损"

    sid3 = journal.add_signal(
        db, ts="2026-11-11 10:00:00", date="2026-11-11", code="002555", name="三七互娱",
        op="急跌错杀", side="BUY_T", price=10.0, target=10.11, stop=9.85,
        valid_until="2026-11-11 10:03:00", approved=1, state="IN_POSITION", fill_price=10.0, shares=2000,
    )
    e.new_day("2026-11-13")
    assert e.rt["002555"].overnight_positions[0]["days_held"] == 2
    e.quotes["002555"] = {"最新价": 10.03, "时间": "20261113145200"}
    e.manage(datetime(2026, 11, 13, 14, 52))
    assert e.rt["002555"].overnight_positions == [] and journal.get_signal(db, sid3)["state"] == "尾盘了结"
    assert "隔夜限时了结" in sent[-1]["title"]
    e.close()


def test_dual_track_low_score_warn_and_force_confirm_and_anchor_decouple(tmp_path, monkeypatch):
    from quant_orchestrator.watch import live_brain

    assert settings.DEFAULT["ai_min_score"] == 60
    assert brain.parse(_raw(confidence=62), "BUY_T", 60, 0.011, 0.015).approved
    assert not brain.parse(_raw(confidence=55), "BUY_T", 60, 0.011, 0.015).approved

    # 1) A+B 双轨：AI 打 55 分 PASS 时不阻断队列（保持 IDLE & DB=PASS），但推送预警、payload 可序列化且允许人工强制确认建仓
    sent = []
    monkeypatch.setattr(notify, "send", lambda cfg, msg, only=None: sent.append(msg) or [])
    monkeypatch.setattr(history, "load_store", lambda s: None)
    e = eng.Engine(_cfg(), db=journal.conn(tmp_path / "ab.db"))
    e.new_day("2026-11-11")
    e.quotes["002555"] = {"最新价": 16.00}
    r = e.rt["002555"]
    r.fired = ["急跌错杀"]
    now = datetime(2026, 11, 11, 10, 0, 0)
    v = brain.Verdict(action="PASS", confidence=55, reason="AI提示观察")
    sid = e.on_verdict(r, {
        "op": "急跌错杀", "side": "BUY_T", "ctx": "", "raw": "{}", "err": "",
        "verdict": v, "stat": {"n": 2, "win_rate": 0.5},
        "row": {"dev": -0.012, "chg": -0.01, "l_chg": 0.0},
        "trigger_price": 16.0, "asked_at": now, "day": "2026-11-11", "elapsed_ms": 120,
    }, now)
    assert r.state == "IDLE"
    assert journal.get_signal(e.db, sid)["state"] == "PASS"
    assert r.verdict["can_force_confirm"] is True
    assert "规则触发" in sent[-1]["title"]
    assert "1300 股" in sent[-1]["text"]
    # payload() 必须能被原生 json.dumps（不含 expires_dt 等 datetime 对象），且暴露 default_shares
    p_load = e.payload()
    assert p_load["stocks"][0]["default_shares"] == 1300
    dumped = json.dumps(p_load, ensure_ascii=False)
    assert '"notify_on_rule_pass": true' in dumped
    # 不显式传 shares 时自动继承 t_volume_limit=1300 并写回 signals.shares/notional
    assert e.confirm(sid, 15.98, now=datetime(2026, 11, 11, 10, 1, 0)) == "ok"
    assert r.state == "IN_POSITION" and r.verdict["can_force_confirm"] is False
    assert r.position["shares"] == 1300
    sig_row = journal.get_signal(e.db, sid)
    assert sig_row["state"] == "IN_POSITION" and sig_row["approved"] == 1
    assert sig_row["shares"] == 1300 and sig_row["notional"] == pytest.approx(15.98 * 1300)
    e.close()

    # 2) 对标联动度实时计算与低相关脱钩豁免（并同步透出 live_brain anchors.corr）
    stock_df = indicators.add(_minutes(
        [10.0, 9.98, 9.95, 9.92, 9.89, 9.86, 9.83, 9.80, 9.77, 9.74, 9.71, 9.68, 9.65, 9.62, 9.59, 9.56, 9.52, 9.54],
        start="2026-11-11 09:35",
    ))
    inv_anchor = [10.0, 10.03, 10.07, 10.10, 10.14, 10.18, 10.22, 10.26, 10.30, 10.34, 10.38, 10.42, 10.45, 10.40, 10.35, 10.25, 10.15, 10.02]
    leader_df = indicators.add(_minutes(inv_anchor, start="2026-11-11 09:35"))
    etf_df = indicators.add(_minutes(inv_anchor, start="2026-11-11 09:35"))
    index_df = indicators.add(_minutes([10.0] * 18, start="2026-11-11 09:35"), is_index=True)

    aligned = rules.align(stock_df, leader_df, etf_df, index_df)
    last_row = aligned.iloc[-1]
    assert last_row["l_corr"] < 0.25 and last_row["e_corr"] < 0.20
    ev = rules.evaluate(aligned, TH, _cfg(), bid_support=True, require_bid=True)
    assert bool(ev.iloc[-1]["op_急跌错杀"]) is True
    last_rows = live_brain._last_rows({"stock": stock_df, "leader": leader_df, "etf": etf_df, "index": index_df})
    assert last_rows["corr"]["mode"] == "独立行情"


def test_email_retry_and_port_fallback(monkeypatch):
    import smtplib

    attempts = []

    class FakeStartTLS:
        def __init__(self, host, port, timeout=10, **kw):
            assert kw["local_hostname"] == "[127.0.0.1]"
            attempts.append((host, port, "STARTTLS"))

        def ehlo(self):
            pass

        def starttls(self, context=None):
            assert context.check_hostname
            raise smtplib.SMTPServerDisconnected("Connection unexpectedly closed")

        def close(self):
            pass

    class FakeSSL:
        def __init__(self, host, port, timeout=10, **kw):
            attempts.append((host, port, "SSL"))

        def login(self, user, code):
            attempts.append(("login", user, code))

        def send_message(self, msg):
            attempts.append(("sent", msg["Subject"]))

        def quit(self):
            pass

    monkeypatch.setattr(notify.time, "sleep", lambda _: None)
    notify._LAST_GOOD_SMTP.clear()
    monkeypatch.setattr(notify.smtplib, "SMTP", FakeStartTLS)
    monkeypatch.setattr(notify.smtplib, "SMTP_SSL", FakeSSL)
    cfg = {"push": {"email_user": "me@qq.com", "email_auth_code": "code16",
                    "email_to": "to@qq.com", "email_smtp_host": "smtp.qq.com", "email_smtp_port": 587}}
    res = notify.send(cfg, notify.plain_message("降级重发", "正文"), only="email")
    assert res[0]["ok"] is True
    # D-031：首次失败立即切到备选端口 465，不再在同一阻塞端口连续卡死两次
    assert attempts == [
        ("smtp.qq.com", 587, "STARTTLS"),
        ("smtp.qq.com", 465, "SSL"),
        ("login", "me@qq.com", "code16"),
        ("sent", "降级重发"),
    ]
    # 缓存健康端口后，第二封邮件直连 465，不再浪费时间去撞已失败的 587
    attempts.clear()
    res_cached = notify.send(cfg, notify.plain_message("缓存快发", "正文"), only="email")
    assert res_cached[0]["ok"] is True
    assert attempts == [
        ("smtp.qq.com", 465, "SSL"),
        ("login", "me@qq.com", "code16"),
        ("sent", "缓存快发"),
    ]

    # Auth error fails fast without retrying
    notify._LAST_GOOD_SMTP.clear()
    auth_calls = []

    class BadAuthSSL:
        def __init__(self, host, port, timeout=10, **kw):
            auth_calls.append(port)

        def login(self, user, code):
            raise smtplib.SMTPAuthenticationError(535, b"bad auth")

        def quit(self):
            pass

    monkeypatch.setattr(notify.smtplib, "SMTP_SSL", BadAuthSSL)
    res2 = notify.send(
        {"push": {**cfg["push"], "email_smtp_port": 465}},
        notify.plain_message("鉴权失败", "正文"),
        only="email",
    )
    assert res2[0]["ok"] is False and "SMTPAuthenticationError" in res2[0]["error"]
    assert auth_calls == [465]


def test_fetch_minutes_timeout_resilience_and_stream_watchdog(tmp_path, monkeypatch):
    import threading
    from pathlib import Path

    e = eng.Engine(_cfg(), db=journal.conn(tmp_path / "timeout.db"))
    e.new_day("2026-11-16")
    unblock = threading.Event()
    frame = _tx_minutes_242("20261116", 10.0)

    def fake_fetch(tsym, *, timeout, fallback):
        if "002555" in tsym:
            unblock.wait(timeout=2.0)
            return None
        return frame

    monkeypatch.setattr(eng, "fetch_intraday_minutes_once", fake_fetch)
    monkeypatch.setattr(eng, "MINUTE_BATCH_TIMEOUT_SEC", 0.2)
    try:
        out = e.fetch_minutes()
        assert out["002555"] is None
        assert all(value is frame for sym, value in out.items() if sym != "002555")
        assert e.payload()["minute_health"]["002555"] == {
            "timeout_count": 1, "last_success_at": None, "consecutive_failures": 1,
        }
    finally:
        unblock.set()
        e.close()

    js = Path("quant_orchestrator/watch/static/app.js").read_text(encoding="utf-8")
    srv = Path("quant_orchestrator/watch/server.py").read_text(encoding="utf-8")
    assert "lastStreamAt" in js and "visibilitychange" in js and "openStream" in js
    assert "仍按规则确认 · 我已成交" in js
    assert ": keepalive" in srv and "_LanAuthMiddleware" in srv


def test_minute_retry_prioritizes_shared_anchor_and_tracks_failures(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from urllib.error import URLError

    cfg = _cfg()
    cfg["profiles"] = cfg["profiles"][:2]
    for profile in cfg["profiles"]:
        profile["anchors"]["market_index"] = "sh000300"
    e = eng.Engine(cfg, db=journal.conn(tmp_path / "minute-health.db"))
    e.fetch_pool.shutdown()
    e.fetch_pool = ThreadPoolExecutor(max_workers=1)
    e.new_day("2026-11-16")
    today = _tx_minutes_242("20261116", 10.0)
    stale = _tx_minutes_242("20261113", 10.0)
    attempts = []
    mode = "retry"

    def fake_fetch(sym, *, timeout, fallback):
        assert timeout == eng.MINUTE_REQUEST_TIMEOUT_SEC
        attempts.append((sym, fallback))
        if sym == "sz002555":
            if mode == "retry" and not fallback:
                raise URLError(TimeoutError())
            if mode == "failure":
                return None if fallback else stale
        return today

    monkeypatch.setattr(eng, "fetch_intraday_minutes_once", fake_fetch)
    try:
        fetched = e.fetch_minutes()
        assert attempts[0] == ("sh000300", False)
        assert [sym for sym, fallback in attempts if fallback] == ["sz002555"]
        assert fetched["002555"] is today
        e.apply_minutes(fetched)
        initial_frame = e.frames["002555"]
        first_health = e.payload()["minute_health"]["002555"]
        assert first_health["timeout_count"] == 1
        assert first_health["consecutive_failures"] == 0
        assert first_health["last_success_at"]

        mode = "failure"
        for failures in (1, 2):
            fetched = e.fetch_minutes()
            assert fetched["002555"] is None
            e.apply_minutes(fetched)
            assert e.frames["002555"] is initial_frame
            assert not e._frame_fresh(initial_frame, datetime(2026, 11, 16, 15, 10))
            assert e.payload()["minute_health"]["002555"] == {**first_health, "consecutive_failures": failures}

        mode = "recovered"
        assert e.fetch_minutes()["002555"] is today
        recovered = e.payload()["minute_health"]["002555"]
        assert recovered["timeout_count"] == 1 and recovered["consecutive_failures"] == 0
        e.new_day("2026-11-17")
        assert not e.payload()["minute_health"]
    finally:
        e.close()


def test_drift_soft_warn_force_confirm_and_isolated_live_failover(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(notify, "send", lambda cfg, msg, only=None: sent.append(msg) or [])
    monkeypatch.setattr(history, "load_store", lambda s: None)

    e = eng.Engine(_cfg(), db=journal.conn(tmp_path / "drift.db"))
    e.new_day("2026-11-16")
    now = datetime(2026, 11, 16, 10, 26, 42)
    r = e.rt["002555"]

    # 1) 0.38% 漂移（13.12 -> 13.17）<= 默认 0.50% 自动追价上限：正常放行推送
    e.quotes["002555"] = {"最新价": 13.17}
    r.fired = ["急跌错杀"]
    sid_ok = e.on_verdict(r, {
        "op": "急跌错杀", "side": "BUY_T", "ctx": "", "raw": "{}", "err": "",
        "verdict": brain.Verdict(action="BUY_T", confidence=82, target_pct=0.011, stop_pct=0.015, reason="企稳"),
        "stat": {"n": 1, "win_rate": 1.0}, "row": {"dev": -0.04, "chg": 0.01, "l_chg": -0.02},
        "trigger_price": 13.12, "asked_at": now - timedelta(seconds=6), "day": "2026-11-16", "elapsed_ms": 6000,
    }, now)
    assert r.state == "PENDING" and journal.get_signal(e.db, sid_ok)["approved"] == 1
    assert "正T低吸信号" in sent[-1]["title"]
    e.dismiss(sid_ok, now=now + timedelta(seconds=1))

    # 2) 0.50%~1.0% 温和漂移 + 82 分：不自动放行，但推待复核预警且允许人工确认
    e.quotes["002555"] = {"最新价": 13.21}  # +0.69%
    sid_soft = e.on_verdict(r, {
        "op": "急跌错杀", "side": "BUY_T", "ctx": "", "raw": "{}", "err": "",
        "verdict": brain.Verdict(action="BUY_T", confidence=82, target_pct=0.011, stop_pct=0.015, reason="企稳"),
        "stat": {"n": 1, "win_rate": 1.0}, "row": {"dev": -0.04, "chg": 0.01, "l_chg": -0.02},
        "trigger_price": 13.12, "asked_at": now - timedelta(seconds=6), "day": "2026-11-16", "elapsed_ms": 6000,
    }, now + timedelta(seconds=5))
    assert r.state == "IDLE" and r.verdict["ai_state"] == "REJECTED"
    assert r.verdict["can_force_confirm"] is True
    assert "82分待复核" in sent[-1]["title"] and "漂移" in sent[-1]["text"]
    assert e.confirm(sid_soft, 13.21, now=now + timedelta(seconds=10)) == "ok"
    assert r.state == "IN_POSITION" and r.position["shares"] == 1300
    assert e.close_manual(sid_soft, 13.35) == "ok"

    # 3) >1.0% 极端追高漂移：禁止强确认、禁止推送
    r.state, r.t_count = "IDLE", 0
    sent_before = len(sent)
    e.quotes["002555"] = {"最新价": 13.30}  # +1.37%
    sid_far = e.on_verdict(r, {
        "op": "急跌错杀", "side": "BUY_T", "ctx": "", "raw": "{}", "err": "",
        "verdict": brain.Verdict(action="BUY_T", confidence=82, target_pct=0.011, stop_pct=0.015, reason="企稳"),
        "stat": {"n": 1, "win_rate": 1.0}, "row": {"dev": -0.04, "chg": 0.01, "l_chg": -0.02},
        "trigger_price": 13.12, "asked_at": now - timedelta(seconds=6), "day": "2026-11-16", "elapsed_ms": 6000,
    }, now + timedelta(seconds=20))
    assert r.verdict["can_force_confirm"] is False and len(sent) == sent_before
    assert "人工确认上限" in journal.get_signal(e.db, sid_far)["ai_note"]
    e.close()

    # 4) 影子通道切备绝不拖垮同一网关下独立配置的正式裁判模型
    monkeypatch.setenv("MAGPIE_API_KEY", "local")
    cfg_split = _cfg()
    cfg_split.update({
        "ai_base_url": "http://127.0.0.1:3425/v1",
        "ai_api_key_env": "MAGPIE_API_KEY",
        "model": "codex/gpt-5.6-luna",
        "live_ai_model": "marvis/deepseek-v4-1-flash-261017",
        "ai_fallback_enabled": True,
        "ai_fallback_base_url": "http://127.0.0.1:3425/v1",
        "ai_fallback_api_key_env": "MAGPIE_API_KEY",
        "ai_fallback_model": "codearts/deepseek-v4.1-flash-1017",
    })
    info = llm.apply_failover_plan(cfg_split, "3x truncated", channel="live", now=now)
    assert info is not None
    assert cfg_split["live_ai_model"] == "codearts/deepseek-v4.1-flash-1017"
    assert cfg_split["model"] == "codex/gpt-5.6-luna"


def test_op3_conditional_wave_high_fallback_unlocks_second_surge():
    # 前一日昨收 10.00，今日 09:31 尖刺高点 11.20 (+12%)，回落至 10.30 后于 >=15 分钟后（09:46-09:47）二次急拉至 10.85 并微回落至 10.81 (-0.37% from 10.85)
    prev_day = _minutes([10.0] * 10, start="2026-11-15 14:50")
    t0 = [10.40, 11.20, 10.80, 10.35, 10.30, 10.28, 10.32, 10.35, 10.38, 10.42, 10.45, 10.50, 10.55, 10.62, 10.70, 10.85, 10.81]
    stock_raw = pd.concat([prev_day, _minutes(t0, start="2026-11-16 09:30")], ignore_index=True)
    # 强弱对标下跌触发龙头回落条件
    anchor_px = [10.0] * 10 + [10.20, 10.30] + [10.25 - 0.02 * k for k in range(len(t0) - 2)]
    anchor_raw = _minutes(anchor_px, start="2026-11-16 09:30")
    idx_raw = _minutes([10.0] * len(t0), start="2026-11-16 09:30")

    s_ind = indicators.add(stock_raw)
    s_today = s_ind[s_ind["datetime"].dt.strftime("%Y-%m-%d") == "2026-11-16"].reset_index(drop=True)
    a_ind = indicators.add(anchor_raw)
    i_ind = indicators.add(idx_raw, is_index=True)
    al = rules.align(s_today, a_ind, a_ind, i_ind)

    # 验证兜底最后 1 根 (09:46, age=15, chg=+8.1%, dev>=+1.2%)：day_high pullback=-3.48% 被锁，但 30分波段高点(10.85)回落 -0.37% 放行
    last = al.iloc[-1]
    assert last["day_high_age"] == 15
    assert last["pullback"] < -0.02 and -0.005 <= last["wave_pullback"] <= -0.001
    ev = rules.evaluate(al, TH, _cfg())
    assert bool(ev.iloc[-1]["op_脉冲衰竭"]) is True
    chks = rules.checks(last, TH, _cfg())["脉冲衰竭"]
    pb_item = [x for x in chks if x["label"] == "自身见顶回落"][0]
    assert pb_item["ok"] is True and "30分波段高点兜底" in pb_item["shown"]

    # 对照 guard：弱势反抽（chg < +3% 或 dev < +1.2%）不得触发兜底
    weak = al.copy()
    weak["chg"] = 0.015
    weak["dev"] = 0.010
    ev_weak = rules.evaluate(weak, TH, _cfg())
    assert bool(ev_weak.iloc[-1]["op_脉冲衰竭"]) is False
    chks_weak = rules.checks(weak.iloc[-1], TH, _cfg())["脉冲衰竭"]
    pb_weak = [x for x in chks_weak if x["label"] == "自身见顶回落"][0]
    assert pb_weak["ok"] is False and "波段高点兜底" not in pb_weak["shown"]


def test_engine_live_extrema_does_not_overwrite_last_bar_age(tmp_path):
    now = datetime(2026, 11, 16, 9, 46, 10)
    e = eng.Engine(_cfg(), db=journal.conn(tmp_path / "ext_age.db"))
    e.new_day("2026-11-16")
    # 模拟午间重启后 live 报价带入早盘曾冲到的更高日高 11.20，但当前分钟价仅 10.81
    syms = settings.all_symbols(e.cfg)
    q = {
        s: {"最新价": 10.81 if s == "002555" else 10.0,
            "最高": 11.20 if s == "002555" else 10.0,
            "最低": 10.20 if s == "002555" else 9.9,
            "昨收": 10.0, "涨跌幅": 8.1 if s == "002555" else 0.0,
            "买1量": 500, "卖1量": 100, "五档": {"买一量": 500, "卖一量": 100},
            "时间": "20261116094610"}
        for s in syms
    }
    e.apply_quotes(q, now)
    t_px = [10.40, 11.15, 10.80, 10.35, 10.30, 10.28, 10.32, 10.35, 10.38, 10.42, 10.45, 10.50, 10.55, 10.62, 10.70, 10.85, 10.81]
    t_str = [f"09{30 + k:02d}" for k in range(len(t_px))]
    stock_bars = pd.DataFrame({"time": t_str, "price": t_px,
                               "cum_volume": [float((k + 1) * 100) for k in range(len(t_px))],
                               "cum_amount": [float((k + 1) * 1000) for k in range(len(t_px))]})
    stock_bars.attrs["date"] = "20261116"
    a_px = [10.20, 10.30] + [10.25 - 0.02 * k for k in range(len(t_px) - 2)]
    anchor_bars = pd.DataFrame({"time": t_str, "price": a_px,
                                "cum_volume": [float((k + 1) * 100) for k in range(len(t_px))],
                                "cum_amount": [float((k + 1) * 1000) for k in range(len(t_px))]})
    anchor_bars.attrs["date"] = "20261116"
    fetched = {s: (stock_bars.copy() if s == "002555" else anchor_bars.copy()) for s in syms}
    e.apply_minutes(fetched)
    e.evaluate(now, allow_ai=False)
    row = e.rt["002555"].row
    assert row["day_high"] == pytest.approx(11.20)
    assert row["day_high_age"] == 15
    assert "脉冲衰竭" in e.rt["002555"].fired
    e.close()


def test_morning_window_extended_to_1100():
    assert settings.DEFAULT["windows"] == ["09:35-11:00", "13:15-14:20"]
    wins = settings.DEFAULT["windows"]
    assert settings.in_windows(935, wins) is True
    assert settings.in_windows(1045, wins) is True
    assert settings.in_windows(1100, wins) is True
    assert settings.in_windows(1101, wins) is False
    assert settings.in_windows(934, wins) is False
    assert settings.in_windows(1315, wins) is True
    assert settings.in_windows(1420, wins) is True
    assert settings.in_windows(1421, wins) is False


def test_grade_date_defers_overnight_until_future_days_or_timeout(tmp_path, monkeypatch):
    """D-021：开启隔夜护栏时，当日 14:52 幸存虚拟信号延后至后续交易日补足后再定论，超期兜底。"""
    sent = []
    monkeypatch.setattr(notify, "send", lambda cfg, msg, only=None: sent.append(msg) or [])
    monkeypatch.setattr(history, "calibrate", lambda cfg, fetch=True, snapshot_loader=None: {})
    db = journal.conn(tmp_path / "defer.db")
    cfg = _cfg()
    cfg["trade_cal_path"] = None
    e = eng.Engine(cfg, db=db)

    d0_surv = _day([10.00, 9.95, 9.96], start="2026-11-11 14:50")
    d0_sl = _day([10.00, 9.84, 9.90], start="2026-11-11 14:00")
    # 1. Day 0 (2026-11-11 15:05)：两只票，002555 未触止盈止损应延后；600111 已日内止损应立即结算
    store = {"002555": d0_surv.assign(volume=1.0), "600111": d0_sl.assign(volume=1.0)}
    monkeypatch.setattr(history, "load_store", lambda s: store.get(s))
    e.new_day("2026-11-11")
    e._clock_override = datetime(2026, 11, 11, 15, 6)
    sid_surv = journal.add_signal(
        db, ts="2026-11-11 14:50:00", date="2026-11-11", code="002555", name="三七互娱",
        op="急跌错杀", side="BUY_T", price=10.0, target=10.11, stop=9.85,
        approved=1, graded=0, state="未确认", cost_pct=0.003,
    )
    sid_sl = journal.add_signal(
        db, ts="2026-11-11 14:00:00", date="2026-11-11", code="600111", name="北方稀土",
        op="急跌错杀", side="BUY_T", price=10.0, target=10.11, stop=9.85,
        approved=1, graded=0, state="未确认", cost_pct=0.003,
    )
    e.end_of_day(datetime(2026, 11, 11, 15, 6))
    assert e.eod_done == "2026-11-11"
    assert e.last_grade_deferred_ids == [sid_surv]
    assert journal.get_signal(db, sid_surv)["graded"] == 0
    assert journal.get_signal(db, sid_sl)["graded"] == 1
    assert journal.get_signal(db, sid_sl)["v_result"] == "止损"
    assert "隔夜观察中（待次日补对账）" in sent[-1]["text"]

    # 2. Day 1 (2026-11-12)：002555 次日仍横盘未触及止盈/止损 → 继续延后；另加一笔次日触及止盈的信号验证立即结算
    d1_flat = _day([9.96, 10.02], start="2026-11-12 10:00").assign(volume=1.0)
    store["002555"] = pd.concat([d0_surv.assign(volume=1.0), d1_flat], ignore_index=True)
    e.new_day("2026-11-12")
    e._clock_override = datetime(2026, 11, 12, 15, 6)
    e.end_of_day(datetime(2026, 11, 12, 15, 6))
    assert journal.get_signal(db, sid_surv)["graded"] == 0

    # 3. Day 2 (2026-11-13)：满 overnight_max_days=2 且 14:52 收在 10.05 → _settle_older 自动结算为 尾盘了结
    d2_end = _day([10.01, 10.05], start="2026-11-13 14:51").assign(volume=1.0)
    store["002555"] = pd.concat([store["002555"], d2_end], ignore_index=True)
    e.new_day("2026-11-13")
    e._clock_override = datetime(2026, 11, 13, 15, 6)
    e.end_of_day(datetime(2026, 11, 13, 15, 6))
    s_done = journal.get_signal(db, sid_surv)
    assert s_done["graded"] == 1 and s_done["v_result"] == "尾盘了结"
    assert s_done["v_net"] == pytest.approx(10.05 / 10.0 - 1.0 - 0.003)

    # 4. Day 1 立即止盈分支 + 超过 GRADE_DEFER_MAX_CALENDAR_DAYS 兜底分支
    sid_tp1 = journal.add_signal(
        db, ts="2026-11-12 14:00:00", date="2026-11-12", code="600111", name="北方稀土",
        op="急跌错杀", side="BUY_T", price=10.0, target=10.11, stop=9.85,
        approved=1, graded=0, state="未确认", cost_pct=0.003,
    )
    store["600111"] = pd.concat([
        _day([10.0, 9.95], start="2026-11-12 14:00").assign(volume=1.0),
        _day([9.98, 10.15], start="2026-11-13 09:35").assign(volume=1.0),
    ], ignore_index=True)
    assert e._settle_older("2026-11-13") >= 1
    s_tp1 = journal.get_signal(db, sid_tp1)
    assert s_tp1["graded"] == 1 and s_tp1["v_result"] == "止盈"

    # 超过 10 个自然日仍缺未来数据时兜底结算，不永久悬挂
    sid_old = journal.add_signal(
        db, ts="2026-11-01 14:50:00", date="2026-11-01", code="002555", name="三七互娱",
        op="急跌错杀", side="BUY_T", price=10.0, target=10.11, stop=9.85,
        approved=1, graded=0, state="未确认", cost_pct=0.003,
    )
    store["002555"] = _day([10.0, 9.94], start="2026-11-01 14:50").assign(volume=1.0)
    e._clock_override = datetime(2026, 11, 13, 15, 6)
    assert e.grade_date("2026-11-01") == (1, 1)
    assert journal.get_signal(db, sid_old)["graded"] == 1
    e.close()


def test_real_fee_wan5_min5_and_etf_exemption():
    """D-030 真实万五+最低5元+卖出印花税万五，以及 ETF 免印花税与 3 位小数价位。"""
    cfg = _cfg()
    # A股 20,000元：万五×2 (20元) + 印花税万五 (10元) + 过户费双边万0.2 (0.4元) = 30.4元 = 0.152%
    assert costs.round_trip_pct(cfg, 10.0, 2000, code="002555") == pytest.approx(0.00152)
    # A股 5,000元：单笔最低5元生效 → 佣金10元 (0.20%) + 印花税0.05% + 过户费0.002% = 0.252%
    assert costs.round_trip_pct(cfg, 10.0, 500, code="002555") == pytest.approx(0.00252)
    # 含滑点压力测试口径 = 0.152% + 0.20% = 0.352%
    assert costs.stress_round_trip_pct(cfg, 10.0, 2000, code="002555") == pytest.approx(0.00352)
    # ETF 513310（含 sh513310 前缀）：免印花税、免过户费，20,000元仅双边万五佣金 = 0.100%，最小价位 0.001
    assert costs.is_etf("513310") is True and costs.is_etf("sh513310") is True and costs.is_etf("002555") is False
    assert costs.round_trip_pct(cfg, 3.596, 5700, code="513310") == pytest.approx(0.001)
    assert costs.round_price(3.5964, "513310") == pytest.approx(3.596)
    assert costs.round_price(14.756, "002555") == pytest.approx(14.76)


def test_dynamic_exit_prehang_breakeven_stall_trail_and_degrade(tmp_path, monkeypatch):
    """D-030 持仓陪跑「先挂再纠正」完整版：保本上移、冲高受阻改挂、强脉冲转移动追踪、弱势久盘降级。"""
    from fastapi.testclient import TestClient
    from quant_orchestrator.watch import exit_rules

    sent = []
    monkeypatch.setattr(notify, "send", lambda cfg, msg, only=None: sent.append(msg) or [])
    monkeypatch.setattr(history, "load_store", lambda s: None)
    db = journal.conn(tmp_path / "dyn_exit.db")
    cfg = _cfg()
    cfg["trade_cal_path"] = None
    e = eng.Engine(cfg, db=db)
    e.new_day("2026-11-19")
    app = srv.create_app(cfg, engine=e, start_engine=False)
    cli = TestClient(app)

    def _pend(code, side, op, px, tp, sl, when):
        r_loc = e.rt[code]
        r_loc.fired = [op]
        e.quotes[code] = {"最新价": px, "涨停": px * 1.1, "跌停": px * 0.9, "时间": when.strftime("%Y%m%d%H%M%S")}
        v_loc = brain.Verdict(action=side, confidence=82, target_pct=tp, stop_pct=sl, reason="ok")
        sid_loc = e.on_verdict(
            r_loc,
            {"op": op, "side": side, "ctx": "", "raw": "{}", "err": "", "verdict": v_loc,
             "stat": {"n": 3, "win_rate": 0.7}, "row": {}, "trigger_price": px,
             "asked_at": when, "day": when.strftime("%Y-%m-%d"), "elapsed_ms": 100},
            when,
        )
        return r_loc, sid_loc

    # --- 情景 A：浮盈达 65% TP 自动锁定保本位，回落触发「保护止盈」且不重复刷屏 ---
    r, sid = _pend("002555", "BUY_T", "急跌错杀", 10.0, 0.011, 0.015, datetime(2026, 11, 19, 10, 0, 0))
    assert e.confirm(sid, price=10.0, shares=2000, now=datetime(2026, 11, 19, 10, 0, 10)) == "ok"
    assert r.position["hang_price"] == pytest.approx(10.11)
    assert r.position["breakeven_price"] == pytest.approx(10.03)
    assert r.position["breakeven_armed"] is False

    # D-045：正T保本门槛提升至 85%×TP（+0.935%）：涨至 10.09 (+0.90%) 尚不急于锁死；涨至 10.10 (+1.00% >= 0.935%) 才锁定保本位 10.03，且连续两轮不重复推送
    e.quotes["002555"] = {"最新价": 10.09, "时间": "20261119100400"}
    e.manage(datetime(2026, 11, 19, 10, 4, 0))
    assert r.position["breakeven_armed"] is False
    e.quotes["002555"] = {"最新价": 10.10, "时间": "20261119100500"}
    e.manage(datetime(2026, 11, 19, 10, 5, 0))
    assert r.position["breakeven_armed"] is True
    assert r.position["active_stop"] == pytest.approx(10.03)
    protect_pushes = [m for m in sent if "已锁保本位" in m["title"]]
    assert len(protect_pushes) == 1
    e.manage(datetime(2026, 11, 19, 10, 5, 10))
    assert len([m for m in sent if "已锁保本位" in m["title"]]) == 1

    # 回落至 10.02 <= 10.03 → D-032 2A 触发「保护止盈」进入待确认平仓态（不静默清仓、不重复刷屏），确认后落库「保护止盈」
    e.quotes["002555"] = {"最新价": 10.02, "时间": "20261119100800"}
    e.manage(datetime(2026, 11, 19, 10, 8, 0))
    assert r.position is not None and r.position["stage"] == "EXIT_PENDING"
    assert r.position["pending_close"]["reason"] == "保护止盈"
    assert "保本止盈" in sent[-1]["title"]
    sent_n = len(sent)
    e.manage(datetime(2026, 11, 19, 10, 8, 10))
    assert len(sent) == sent_n  # 待确认期间绝不每 3 秒重复发邮件
    assert e.close_manual(sid, 10.02, now=datetime(2026, 11, 19, 10, 8, 20)) == "ok"
    assert r.position is None
    assert journal.get_signal(db, sid)["state"] == "保护止盈"

    # --- 情景 B：倒T冲高受阻（距挂价差2分、停滞3分钟且动能转弱）→ 建议改挂 + 接口同步 + 重启持久化 ---
    e.new_day("2026-11-20")
    r = e.rt["600111"]
    sid_b = journal.add_signal(
        db, ts="2026-11-20 10:00:00", date="2026-11-20", code="600111", name="北方稀土",
        op="脉冲衰竭", side="SELL_T", price=32.27, target=32.04, stop=32.60,
        valid_until="2026-11-20 10:03:00", approved=1, state="PENDING",
    )
    r.state = "PENDING"
    r.pending = {"id": sid_b, "side": "SELL_T", "op": "脉冲衰竭", "price": 32.27, "target": 32.04,
                 "stop": 32.60, "shares": 600, "expires": "10:03:00",
                 "expires_dt": datetime(2026, 11, 20, 10, 3), "tp": 0.0071, "sl": 0.010}
    assert e.confirm(sid_b, price=32.27, shares=600, now=datetime(2026, 11, 20, 10, 0, 30)) == "ok"
    # 10:05 最低跌至 32.06（距 32.04 仅差 2 分钱，peak_fav=+0.65% >= 75% TP）
    e.quotes["600111"] = {"最新价": 32.06, "时间": "20261120100500", "五档": {"买": [[32.05, 50]], "卖": [[32.06, 40]]}}
    e.manage(datetime(2026, 11, 20, 10, 5, 0))
    assert r.position["breakeven_armed"] is True
    # 10:09 停滞 4 分钟未创新低，反弹到 32.10 且 speed3 转正（动能转弱）→ 推送微调改挂建议
    r.row = {"speed3": 0.002, "rsi": 52.0}
    e.quotes["600111"] = {"最新价": 32.10, "时间": "20261120100900", "五档": {"买": [[32.09, 90]], "卖": [[32.10, 20]]}}
    e.manage(datetime(2026, 11, 20, 10, 9, 0))
    assert r.position["stage"] == "STALL_AMEND"
    assert r.position["suggested_hang"] is not None
    assert "建议改挂" in sent[-1]["title"]

    # 用户通过接口同步改挂价格 → 持久化并能重启恢复
    resp_hang = cli.post("/api/position/hang", json={"id": sid_b, "hang_price": 32.10})
    assert resp_hang.status_code == 200 and resp_hang.json()["result"] == "ok"
    assert r.position["hang_price"] == pytest.approx(32.10)
    e_reboot = eng.Engine(copy.deepcopy(cfg), db=db)
    e_reboot.new_day("2026-11-20")
    assert e_reboot.rt["600111"].position["hang_price"] == pytest.approx(32.10)
    assert e_reboot.rt["600111"].position["breakeven_armed"] is True
    e_reboot.close()

    # --- 情景 C：强脉冲逼近挂单价 → 提示转追踪 → 用户切换 trailing → 吃到 +3.1% 移动止盈 ---
    r_c, sid_c = _pend("002555", "BUY_T", "急跌错杀", 10.0, 0.011, 0.015, datetime(2026, 11, 20, 10, 15, 0))
    assert e.confirm(sid_c, price=10.0, shares=2000, now=datetime(2026, 11, 20, 10, 15, 10)) == "ok"
    r_c.row = {"speed3": 0.0045, "rsi": 74.0, "e_speed5": 0.002, "e_corr": 0.70}
    e.quotes["002555"] = {"最新价": 10.095, "时间": "20261120101800", "五档": {"买": [[10.09, 200]], "卖": [[10.10, 40]]}}
    e.manage(datetime(2026, 11, 20, 10, 18, 0))
    assert r_c.position["stage"] == "STRONG_TRAIL_OFFER"
    assert "转追踪" in sent[-1]["title"]

    # 切入移动追踪模式，不封死在 10.11
    resp_mode = cli.post("/api/position/mode", json={"id": sid_c, "mode": "trailing"})
    assert resp_mode.status_code == 200 and resp_mode.json()["result"] == "ok"
    assert r_c.position["mode"] == "trailing"
    e.quotes["002555"] = {"最新价": 10.35, "时间": "20261120102200"}
    e.manage(datetime(2026, 11, 20, 10, 22, 0))
    assert r_c.position["peak_price"] == pytest.approx(10.35)
    assert r_c.position["trail_stop"] == pytest.approx(10.32)
    # 冲高回落触及 10.31 <= 10.32 → D-032 2A 移动止盈落袋进入待确认平仓，确认后落库「移动止盈」
    e.quotes["002555"] = {"最新价": 10.31, "时间": "20261120102400"}
    e.manage(datetime(2026, 11, 20, 10, 24, 0))
    assert r_c.position is not None and r_c.position["pending_close"]["reason"] == "移动止盈"
    assert "移动止盈" in sent[-1]["title"]
    assert e.close_manual(sid_c, 10.31, now=datetime(2026, 11, 20, 10, 24, 30)) == "ok"
    assert r_c.position is None
    assert journal.get_signal(db, sid_c)["state"] == "移动止盈"

    # --- 情景 D：持仓 >= 45 分钟偏弱且受压于 VWAP + 板块走差 → 建议降级预挂至保本微盈位 ---
    pos_d = exit_rules.init_position_state(
        sid=999, code="002594", side="BUY_T", op="急跌错杀", fill=80.0, shares=300,
        target=80.88, stop=78.80, cost_pct=0.00152, cfg=cfg, now=datetime(2026, 11, 20, 10, 0, 0),
    )
    ev_d = exit_rules.evaluate_position(
        pos_d, price=79.50, quote={"最新价": 79.50},
        row={"vwap": 79.90, "e_chg": -0.008, "l_speed3": -0.004, "e_corr": 0.65},
        cfg=cfg, now=datetime(2026, 11, 20, 10, 50, 0), name="比亚迪",
    )
    assert pos_d["stage"] == "WEAK_DEGRADE"
    assert pos_d["suggested_hang"] == pytest.approx(pos_d["breakeven_price"])
    assert any(x["key"] == "DEGRADE_WEAK" for x in ev_d["events"])
    e.close()


def test_exit_ai_review_low_amp_cap_and_day0_tail_tp(tmp_path, monkeypatch):
    """验证可选独立 exit_ai_model 出场复核、low_amp 标的 AI 幅度封顶，以及 Day 0 14:53-14:57 止盈结算。"""
    from fastapi.testclient import TestClient

    monkeypatch.setattr(notify, "send", lambda cfg, msg, only=None: [])
    db = journal.conn(tmp_path / "exit_extras.db")
    cfg = _cfg()
    cfg["trade_cal_path"] = None
    cfg["exit_ai_model"] = "trae-cn/deepseek-v4.1-flash-max"
    e = eng.Engine(cfg, db=db)
    e.new_day("2026-11-19")

    # 1. low_amp 标的 AI 返回 1.1%/1.2% 时必须封顶（防止像牧原股份一样被拉宽止损）
    r = e.rt["002555"]
    r.p["calib"] = {"tp_sl_tier": "low_amp"}
    r.p["historical_thresholds"]["target_profit_rate"] = 0.007
    r.p["historical_thresholds"]["hard_stop_loss"] = 0.010
    r.fired = ["急跌错杀"]
    e.quotes["002555"] = {"最新价": 10.0, "涨停": 11.0, "跌停": 9.0, "时间": "20261119100000"}
    v = brain.Verdict(action="BUY_T", confidence=78, target_pct=0.011, stop_pct=0.012, reason="ok")
    sid = e.on_verdict(r, {"op": "急跌错杀", "side": "BUY_T", "ctx": "", "raw": "", "err": "", "verdict": v,
                           "stat": {}, "row": {}, "asked_at": datetime(2026, 11, 19, 10, 0),
                           "day": "2026-11-19", "trigger_price": 10.0, "model": "test"},
                       datetime(2026, 11, 19, 10, 0, 5))
    sig = journal.get_signal(db, sid)
    assert sig["target"] <= 10.09 + 1e-6   # <= 0.90%
    assert sig["stop"] >= 9.88 - 1e-6      # <= 1.15%

    # 2. 持仓 AI 出场复核优先调用 exit_ai_model，不改规则止损线
    assert e.confirm(sid, price=10.0, shares=2000, now=datetime(2026, 11, 19, 10, 1, 0)) == "ok"
    captured = {}
    def _fake_ask_exit(ctx, c):
        captured["model"] = c.get("exit_ai_model") or c.get("model")
        return '{"action":"AMEND_HANG","suggested_price":10.06,"confidence":82,"reason":"分时承压建议微调落袋"}', "", captured["model"]
    monkeypatch.setattr(brain, "ask_exit", _fake_ask_exit)
    app = srv.create_app(cfg, engine=e, start_engine=False)
    cli = TestClient(app)
    resp = cli.post("/api/position/review", json={"id": sid})
    assert resp.status_code == 200
    body = resp.json()
    assert body["review"]["model"] == "trae-cn/deepseek-v4.1-flash-max"
    assert body["review"]["action"] == "AMEND_HANG"
    assert body["review"]["suggested_price"] == pytest.approx(10.06)
    assert r.position["ai_exit_review"]["action"] == "AMEND_HANG"

    # 3. 开启隔夜护栏时，Day 0 14:55 连续竞价触达止盈价应直接结算为当日止盈（修复 #23 牧原股份）
    d0 = _day([44.36, 44.40, 44.57, 44.68, 44.80, 44.86, 44.45], start="2026-11-19 14:50")
    monkeypatch.setattr(history, "load_store", lambda s: d0.assign(volume=1.0) if s == "002714" else None)
    sid_tail = journal.add_signal(
        db, ts="2026-11-19 14:50:00", date="2026-11-19", code="002714", name="牧原股份",
        op="急跌错杀", side="BUY_T", price=44.36, target=44.85, stop=43.83,
        approved=1, graded=0, state="未确认", cost_pct=0.00152,
    )
    e._clock_override = datetime(2026, 11, 19, 15, 6)
    e.grade_date("2026-11-19")
    s_tail = journal.get_signal(db, sid_tail)
    assert s_tail["graded"] == 1 and s_tail["v_result"] == "止盈"
    e.close()


def test_manual_open_custom_confirm_hang_and_exit_email_alerts(tmp_path, monkeypatch):
    """D-030：验证手填成交价/股数/预挂价建仓（含手动录单）及所有动态出场信号均生成完整 HTML 邮箱提醒。"""
    from fastapi.testclient import TestClient

    sent = []
    monkeypatch.setattr(notify, "send", lambda cfg, msg, only=None: sent.append(msg) or [])
    monkeypatch.setattr(history, "load_store", lambda s: None)
    db = journal.conn(tmp_path / "manual_open.db")
    cfg = _cfg()
    cfg["trade_cal_path"] = None
    e = eng.Engine(cfg, db=db)
    e.new_day("2026-11-19")
    app = srv.create_app(cfg, engine=e, start_engine=False)
    cli = TestClient(app)

    # 1. 手动录单：自填方向、成交价、股数、预挂单价，立即进入 IN_POSITION 并发出建仓邮箱卡片
    r_open = cli.post("/api/position/open", json={
        "code": "002555", "side": "BUY_T", "price": 14.70, "shares": 1300, "hang_price": 14.88,
    })
    assert r_open.status_code == 200 and r_open.json()["result"] == "ok"
    sid = r_open.json()["id"]
    pos = e.rt["002555"].position
    assert pos["fill"] == pytest.approx(14.70)
    assert pos["shares"] == 1300
    assert pos["hang_price"] == pytest.approx(14.88)
    assert "手动录单陪跑已开启" in sent[-1]["title"]
    assert "email_html" in sent[-1] and "14.88" in sent[-1]["email_html"] and "QUANT·T0" in sent[-1]["email_html"]

    # 2. 浮盈触发保本锁定（D-036 正T 80%×1.22%=+0.98%，14.85 达 +1.02%）→ 发出保本 HTML 邮箱卡片
    e.quotes["002555"] = {"最新价": 14.85, "时间": "20261119101000"}
    e.manage(datetime(2026, 11, 19, 10, 10, 0))
    assert "已锁保本位" in sent[-1]["title"]
    assert "email_html" in sent[-1] and "保本防守已锁定" in sent[-1]["email_html"]

    # 3. 同步改挂价与切追踪模式 → 均发出邮箱回执并落库
    r_hang = cli.post("/api/position/hang", json={"id": sid, "hang_price": 14.85})
    assert r_hang.status_code == 200 and "已同步改挂" in sent[-1]["title"]
    r_mode = cli.post("/api/position/mode", json={"id": sid, "mode": "trailing"})
    assert r_mode.status_code == 200 and "移动止盈追踪" in sent[-1]["title"]
    assert "email_html" in sent[-1] and "移动止盈追踪" in sent[-1]["email_html"]

    # 4. 校验非法小单被真实费率拦截（100股×14.7=1470元，最低10元佣金+印花税约0.73%）
    r_bad = cli.post("/api/position/open", json={
        "code": "600111", "side": "BUY_T", "price": 10.0, "shares": 100, "hang_price": 10.08,
    })
    assert r_bad.status_code == 400 and "费率" in r_bad.json()["error"]
    e.close()


def test_d032_lots_follow_signal_ref_track_and_2a_exit_lifecycle(tmp_path, monkeypatch):
    """D-032 全闭环验收：手数(lots)入参、未确认信号 1A 参考自动跟踪、台账跨3分钟一键跟单、2A 预挂自动结/手动待核销/继续盯盘/纠错。"""
    from fastapi.testclient import TestClient

    sent = []
    monkeypatch.setattr(notify, "send", lambda cfg, msg, only=None: sent.append(msg) or [])
    monkeypatch.setattr(history, "load_store", lambda s: None)
    db = journal.conn(tmp_path / "d032.db")
    cfg = _cfg()
    cfg["trade_cal_path"] = None
    e = eng.Engine(cfg, db=db)
    e.new_day("2026-11-20")
    app = srv.create_app(cfg, engine=e, start_engine=False)
    cli = TestClient(app)

    def _emit_sig(code, side, op, px, tp, sl, when):
        r_loc = e.rt[code]
        r_loc.fired = [op]
        e.quotes[code] = {"最新价": px, "涨停": px * 1.1, "跌停": px * 0.9, "时间": when.strftime("%Y%m%d%H%M%S")}
        v_loc = brain.Verdict(action=side, confidence=84, target_pct=tp, stop_pct=sl, reason="信号有效")
        return e.on_verdict(
            r_loc,
            {"op": op, "side": side, "ctx": "", "raw": "{}", "err": "", "verdict": v_loc,
             "stat": {"n": 5, "win_rate": 0.8}, "row": {}, "trigger_price": px,
             "asked_at": when, "day": when.strftime("%Y-%m-%d"), "elapsed_ms": 120},
            when,
        )

    # 1. 1A 参考自动跟踪：发出正式信号后用户未在 3 分钟内点确认，超过 3 分钟后仍持续按触发价跟踪并发 [参考跟踪] 邮件，不污染实盘账单
    sid1 = _emit_sig("002555", "BUY_T", "急跌错杀", 10.0, 0.011, 0.015, datetime(2026, 11, 20, 10, 0, 0))
    assert "真实保本微盈位" in sent[-1]["email_html"] and "手（" in sent[-1]["email_html"]
    e.manage(datetime(2026, 11, 20, 10, 3, 5))
    assert e.rt["002555"].state == "IDLE"
    assert journal.get_signal(db, sid1)["state"] == "未确认"
    # 涨至 10.10 (+1.00% >= D-045 正T 0.935% 门槛) → 参考跟踪自动锁定保本位并推送 [参考跟踪] 邮件，但不改 signals.state/fill_price
    e.quotes["002555"] = {"最新价": 10.10, "时间": "20261120100600"}
    e.manage(datetime(2026, 11, 20, 10, 6, 0))
    assert "[参考跟踪]" in sent[-1]["title"] and "保本" in sent[-1]["title"]
    assert journal.get_signal(db, sid1)["fill_price"] is None
    st_json = cli.get("/api/state").json()
    sig1_view = [x for x in st_json["stocks"][0]["signals"] if x["id"] == sid1][0]
    assert sig1_view["can_follow"] is True
    assert sig1_view["breakeven_price"] == pytest.approx(10.03)
    assert sig1_view["ref_track"]["status"] == "tracking" and sig1_view["ref_track"]["breakeven_armed"] is True

    # 重启也能恢复未确认信号的参考跟踪状态；点「不再跟踪」立即停止后续参考邮件
    e_boot = eng.Engine(copy.deepcopy(cfg), db=db)
    e_boot.new_day("2026-11-20")
    assert sid1 in e_boot.rt["002555"].ref_tracks
    assert e_boot.rt["002555"].ref_tracks[sid1]["breakeven_armed"] is True
    e_boot.close()

    # 2. 台账跨 3 分钟一键跟单（使用 lots 手数输入，直接挂回原 sid1，不重复建行，并自动撤销原参考跟踪）
    bad_lots = cli.post("/api/signal/follow", json={"id": sid1, "price": 10.02, "lots": 1.5})
    assert bad_lots.status_code == 400 and "手数" in bad_lots.json()["error"]
    ok_follow = cli.post("/api/signal/follow", json={"id": sid1, "price": 10.02, "lots": 20, "hang_price": 10.14})
    assert ok_follow.status_code == 200 and ok_follow.json()["id"] == sid1
    assert sid1 not in e.rt["002555"].ref_tracks
    pos1 = e.rt["002555"].position
    assert pos1["id"] == sid1 and pos1["shares"] == 2000 and pos1["hang_price"] == pytest.approx(10.14)
    assert len(journal.signals_on(db, "2026-11-20", "002555")) == 1  # 未重复插新行

    # 3. 2A 预挂限价止盈：触价自动结单免报备（按挂单价 10.14 记账），并支持「没成交·继续盯」与「改平仓价」纠错
    e.quotes["002555"] = {"最新价": 10.15, "时间": "20261120101500"}
    e.manage(datetime(2026, 11, 20, 10, 15, 0))
    assert e.rt["002555"].position is None
    s1_closed = journal.get_signal(db, sid1)
    assert s1_closed["state"] == "止盈" and s1_closed["close_price"] == pytest.approx(10.14)
    # 现价仍在 10.15 >= 10.14 时点「没成交·继续盯」自动加 1 tick 缓冲至 10.16 防下一轮 3 秒立刻死循环
    r_reopen = cli.post("/api/position/reopen", json={"id": sid1})
    assert r_reopen.status_code == 200 and e.rt["002555"].position is not None
    assert e.rt["002555"].position["hang_price"] == pytest.approx(10.16)
    # 再次触及 10.16 自动止盈后修正平仓价为 10.17
    e.quotes["002555"] = {"最新价": 10.16, "时间": "20261120101800"}
    e.manage(datetime(2026, 11, 20, 10, 18, 0))
    assert e.rt["002555"].position is None
    r_edit = cli.post("/api/signal/close_price", json={"id": sid1, "price": 10.17})
    assert r_edit.status_code == 200 and journal.get_signal(db, sid1)["close_price"] == pytest.approx(10.17)

    # 4. 2A 手动出场待核销 + 「我没平·继续盯盘」防 3 秒死循环 + 重启持久化
    r_open2 = cli.post("/api/position/open", json={"code": "600111", "side": "BUY_T", "price": 30.0, "lots": 6, "hang_price": 30.30, "stop_price": 29.70})
    assert r_open2.status_code == 200
    sid2 = r_open2.json()["id"]
    assert e.rt["600111"].position["shares"] == 600
    e.quotes["600111"] = {"最新价": 29.68, "时间": "20261120102500"}
    e.manage(datetime(2026, 11, 20, 10, 25, 0))
    assert e.rt["600111"].position["stage"] == "EXIT_PENDING"
    assert e.rt["600111"].position["pending_close"]["reason"] == "止损"
    # 重启仍保留 EXIT_PENDING
    e_boot2 = eng.Engine(copy.deepcopy(cfg), db=db)
    e_boot2.new_day("2026-11-20")
    assert e_boot2.rt["600111"].position["pending_close"]["reason"] == "止损"
    e_boot2.close()
    # 现价仍在 29.68 < 29.70 时点「我没平·继续盯盘」自动顺延防守线，下一轮 3 秒不会死循环重报
    r_res = cli.post("/api/position/resume", json={"id": sid2})
    assert r_res.status_code == 200
    assert e.rt["600111"].position["pending_close"] is None
    assert e.rt["600111"].position["stop"] < 29.68
    e.manage(datetime(2026, 11, 20, 10, 26, 0))
    assert e.rt["600111"].position["pending_close"] is None

    # 5. 「不再跟踪」立刻终止未确认信号的参考邮件
    sid3 = _emit_sig("002594", "BUY_T", "急跌错杀", 80.0, 0.011, 0.015, datetime(2026, 11, 20, 10, 30, 0))
    e.manage(datetime(2026, 11, 20, 10, 34, 0))  # 过 3 分钟窗，仍在参考跟踪
    r_stop = cli.post("/api/signal/stop_ref", json={"id": sid3})
    assert r_stop.status_code == 200
    sent_before = len(sent)
    e.quotes["002594"] = {"最新价": 80.90, "时间": "20261120104000"}
    e.manage(datetime(2026, 11, 20, 10, 40, 0))
    assert len(sent) == sent_before
    e.close()


def test_day_replay_days_and_day_payload_readonly(tmp_path, monkeypatch):
    """D-035：顶部日期支持整日只读历史交易日回看，且严禁改动实时引擎内存或数据库状态。"""
    from fastapi.testclient import TestClient
    from quant_orchestrator.watch import live_journal
    from quant_orchestrator.watch.feed import tsym

    store_dir = tmp_path / "minutes"
    store_dir.mkdir()
    monkeypatch.setattr(history, "STORE", store_dir)

    cfg = _cfg()
    cfg["profiles"] = cfg["profiles"][:2]
    t18 = pd.date_range("2026-11-18 09:31", periods=30, freq="1min")
    t19 = pd.date_range("2026-11-19 09:31", periods=30, freq="1min").append(
        pd.date_range("2026-11-19 14:55", periods=6, freq="1min")
    )

    def _write_sym(sym: str, p18: float, p19: float) -> None:
        rows = []
        for idx, ts in enumerate(t18):
            px = round(p18 + 0.01 * idx, 4)
            rows.append({
                "datetime": ts, "open": px, "high": px + 0.02, "low": px - 0.02,
                "close": px, "volume": 1000.0 + idx * 10.0, "amount": px * (1000.0 + idx * 10.0),
            })
        for idx, ts in enumerate(t19):
            px = round(p19 + 0.01 * idx, 4)
            rows.append({
                "datetime": ts, "open": px, "high": px + 0.03, "low": px - 0.03,
                "close": px, "volume": 1200.0 + idx * 15.0, "amount": px * (1200.0 + idx * 15.0),
            })
        pd.DataFrame(rows).to_parquet(store_dir / f"{tsym(sym)}.parquet")

    for sym in settings.all_symbols(cfg):
        _write_sym(sym, 10.0, 11.0 if sym in ("002555", "600111") else 20.0)

    db = journal.conn(tmp_path / "replay.db")
    journal.upsert_auction_point(db, "2026-11-19", "002555", 925, 10.45, 1.55, 0.0, "pre")
    journal.add_signal(
        db,
        ts="2026-11-19 10:02:00",
        date="2026-11-19",
        code="002555",
        name="三七互娱",
        op="急跌错杀",
        side="BUY_T",
        price=11.05,
        target=11.17,
        stop=10.89,
        valid_until="2026-11-19 10:05:00",
        ai_action="APPROVE",
        ai_score=84,
        ai_reason="历史回看测试信号",
        ai_note="",
        approved=1,
        state="未确认",
        v_result="止盈",
        v_net=0.0098,
        graded=1,
        shares=1300,
    )
    live_journal.add_judgement(
        db,
        {
            "code": "002555",
            "market_version": "m1",
            "asked_at": "2026-11-19 10:05:00",
            "returned_at": "2026-11-19 10:05:03",
            "elapsed_ms": 1200,
            "model": "test-model",
            "current": 1,
            "eligible": 1,
            "superseded": 0,
            "verdict": {
                "action": "WATCH",
                "direction": "BUY_T",
                "regime": "回踩企稳",
                "confidence": 72,
                "note": "历史影子测试结论",
            },
            "event": {"profile": {"stock_name": "三七互娱"}, "source": "live"},
        },
    )

    e = eng.Engine(copy.deepcopy(cfg), db=db)
    e.new_day("2026-11-22")
    client = TestClient(srv.create_app(e.cfg, engine=e, start_engine=False))

    days_resp = client.get("/api/replay/days")
    assert days_resp.status_code == 200
    days_body = days_resp.json()
    assert days_body["live_date"] == "2026-11-22"
    date_list = [d["date"] for d in days_body["days"]]
    assert date_list == ["2026-11-19", "2026-11-18"]
    d19 = days_body["days"][0]
    assert d19["weekday"] == "周四"
    assert d19["has_minutes"] is True
    assert d19["signals"] == 1
    assert d19["shadow_total"] == 1
    assert d19["has_auction"] is True

    bad_resp = client.get("/api/replay/day?date=not-a-date")
    assert bad_resp.status_code == 400

    rep_resp = client.get("/api/replay/day?date=2026-11-19")
    assert rep_resp.status_code == 200
    rep = rep_resp.json()
    assert rep["replay_mode"] is True
    assert rep["replay_date"] == "2026-11-19"
    assert rep["replay_weekday"] == "周四"
    assert rep["phase"] == "历史回看"
    assert rep["date"] == "2026-11-19"

    s0 = rep["stocks"][0]
    assert s0["code"] == "002555"
    # 包含 09:25 集合竞价点 + 36 根 11-19 分钟 bar
    assert len(s0["chart"]) == 37
    assert s0["chart"][0]["phase"] == "pre"
    assert s0["quote"]["昨收"] == pytest.approx(10.29, rel=1e-4)
    assert s0["quote"]["最新价"] == pytest.approx(11.35, rel=1e-4)
    expected_chg = round((11.35 / 10.29 - 1.0) * 100.0, 2)
    assert s0["quote"]["涨跌幅"] == pytest.approx(expected_chg, rel=1e-4)
    assert len(s0["anchors"]) == 4
    assert len(s0["signals"]) == 1
    sig0 = s0["signals"][0]
    assert sig0["v_result"] == "止盈" and sig0["v_net"] == pytest.approx(0.0098)
    assert sig0["can_follow"] is False and sig0["can_reopen"] is False and sig0["can_edit_close"] is False
    assert s0["live_ai"]["latest"]["action"] == "WATCH"
    assert s0["signal_count"] == 1 and s0["t_count"] == 0

    # 验证只读隔离：实时引擎日期与状态未受任何影响
    assert e.date == "2026-11-22"
    assert e.rt["002555"].state == "IDLE"
    assert e.rt["002555"].signal_count == 0
    e.close()


def test_d036_directional_drift_op_guards_dedup_and_asym_exit(tmp_path, monkeypatch):
    """D-036 全链路回归：分方向漂移、OP1主跌保护、OP3脱钩修复、同方向参考跟踪防刷屏、正/倒T差异化动态出场与待平重破提醒。"""
    from quant_orchestrator.watch import exit_rules

    sent = []
    monkeypatch.setattr(notify, "send", lambda cfg, msg, only=None: sent.append(msg) or [])
    monkeypatch.setattr(history, "load_store", lambda s: None)

    cfg = _cfg()
    cfg["trade_cal_path"] = None
    db = journal.conn(tmp_path / "d036.db")
    e = eng.Engine(cfg, db=db)
    e.new_day("2026-11-20")
    now = datetime(2026, 11, 20, 9, 45, 0)
    r = e.rt["002555"]

    # 1. 分方向漂移校验：倒T(SELL_T) 价格涨更高（8.71 -> 8.77，+0.69% 有利漂移 <= 1.50%）自动放行，不再误杀
    r.fired = ["脉冲衰竭"]
    e.quotes["002555"] = {"最新价": 8.77, "涨停": 9.42, "跌停": 7.70, "时间": "20261120094500"}
    sid_fav_sell = e.on_verdict(r, {
        "op": "脉冲衰竭", "side": "SELL_T", "ctx": "", "raw": "{}", "err": "",
        "verdict": brain.Verdict(action="SELL_T", confidence=82, target_pct=0.011, stop_pct=0.015, reason="脉冲急拉"),
        "stat": {"n": 4, "win_rate": 1.0}, "row": {"dev": 0.027, "chg": 0.022, "l_chg": -0.03},
        "trigger_price": 8.71, "asked_at": now - timedelta(seconds=6), "day": "2026-11-20", "elapsed_ms": 5800,
    }, now)
    assert r.state == "PENDING" and journal.get_signal(db, sid_fav_sell)["approved"] == 1
    e.dismiss(sid_fav_sell, now=now + timedelta(seconds=2))

    # 倒T(SELL_T) 不利漂移（8.71 -> 8.65，-0.69% 跌更低追卖 > 0.50%）转软复核预警
    e.quotes["002555"] = {"最新价": 8.65, "涨停": 9.42, "跌停": 7.70, "时间": "20261120094510"}
    sid_adv_sell = e.on_verdict(r, {
        "op": "脉冲衰竭", "side": "SELL_T", "ctx": "", "raw": "{}", "err": "",
        "verdict": brain.Verdict(action="SELL_T", confidence=82, target_pct=0.011, stop_pct=0.015, reason="脉冲急拉"),
        "stat": {"n": 4, "win_rate": 1.0}, "row": {"dev": 0.027, "chg": 0.022, "l_chg": -0.03},
        "trigger_price": 8.71, "asked_at": now + timedelta(seconds=4), "day": "2026-11-20", "elapsed_ms": 5000,
    }, now + timedelta(seconds=10))
    assert r.state == "IDLE" and r.verdict["can_force_confirm"] is True
    assert "超过自动追价上限" in journal.get_signal(db, sid_adv_sell)["ai_note"]

    # 正T(BUY_T) 有利漂移（10.00 -> 9.91，-0.90% 跌更低买更便宜 <= 1.50%）自动放行；极端有利异动（-2.8% > 2.5%）硬作废
    r.fired = ["急跌错杀"]
    e.quotes["002555"] = {"最新价": 9.91, "涨停": 11.0, "跌停": 9.0, "时间": "20261120094600"}
    sid_fav_buy = e.on_verdict(r, {
        "op": "急跌错杀", "side": "BUY_T", "ctx": "", "raw": "{}", "err": "",
        "verdict": brain.Verdict(action="BUY_T", confidence=80, target_pct=0.011, stop_pct=0.015, reason="急跌低吸"),
        "stat": {"n": 4, "win_rate": 0.75}, "row": {"dev": -0.01, "chg": -0.03, "l_chg": -0.02},
        "trigger_price": 10.00, "asked_at": now + timedelta(seconds=55), "day": "2026-11-20", "elapsed_ms": 4000,
    }, now + timedelta(seconds=60))
    assert r.state == "PENDING" and journal.get_signal(db, sid_fav_buy)["approved"] == 1
    e.dismiss(sid_fav_buy, now=now + timedelta(seconds=62))

    e.quotes["002555"] = {"最新价": 9.72, "涨停": 11.0, "跌停": 9.0, "时间": "20261120094610"}
    sid_ext_fav = e.on_verdict(r, {
        "op": "急跌错杀", "side": "BUY_T", "ctx": "", "raw": "{}", "err": "",
        "verdict": brain.Verdict(action="BUY_T", confidence=80, target_pct=0.011, stop_pct=0.015, reason="急跌低吸"),
        "stat": {"n": 4, "win_rate": 0.75}, "row": {"dev": -0.01, "chg": -0.03, "l_chg": -0.02},
        "trigger_price": 10.00, "asked_at": now + timedelta(seconds=65), "day": "2026-11-20", "elapsed_ms": 4000,
    }, now + timedelta(seconds=70))
    assert r.verdict["can_force_confirm"] is False
    assert "风控上限" in journal.get_signal(db, sid_ext_fav)["ai_note"]

    # 2. 同标的同方向活跃参考跟踪防同价位刷屏：44.77 跟踪中，44.80 (+0.07% < 0.50%) 被抑制，45.05 (+0.63%) 或反方向不抑制
    r.ref_tracks[900] = {"side": "SELL_T", "fill": 44.77, "ref_status": "tracking"}
    assert e._has_dup_active_ref(r, "SELL_T", 44.80) is True
    assert e._has_dup_active_ref(r, "SELL_T", 45.05) is False
    assert e._has_dup_active_ref(r, "BUY_T", 44.80) is False
    r.ref_tracks[900]["ref_status"] = "stopped"
    assert e._has_dup_active_ref(r, "SELL_T", 44.80) is False

    # 3. OP3 脱钩穿透修复（evaluate 与 checks 严格一致）
    row_base = {
        "datetime": pd.Timestamp("2026-11-20 10:12:00"), "hm": 1012, "day": "2026-11-20",
        "close": 10.12, "high": 10.15, "low": 10.00, "volume": 1000,
        "vwap": 10.00, "dev": 0.012, "chg": 0.025, "rsi": 68.0, "speed3": 0.005, "speed5": 0.008,
        "vol_ratio3": 1.2, "pullback": -0.003, "day_high": 10.15, "ma20_5m": 10.0,
        "cross_up_vwap": False, "cross_up_ma": False, "stabilized": True,
        "l_close": 9.8, "l_vwap": 9.9, "l_dev": -0.01, "l_chg": -0.03, "l_rsi": 35.0,
        "l_speed3": -0.002, "l_speed5": -0.003, "l_vol_ratio3": 0.5, "l_pullback": -0.018,
        "l_day_high": 10.0, "l_ma20_5m": 9.9, "l_cross_up_vwap": False, "l_cross_up_ma": False, "l_stabilized": False,
        "e_close": 9.9, "e_vwap": 10.0, "e_dev": -0.01, "e_chg": -0.02, "e_rsi": 40.0,
        "e_speed3": -0.001, "e_speed5": -0.003, "e_vol_ratio3": 0.8, "e_pullback": -0.01,
        "e_day_high": 10.0, "e_ma20_5m": 10.0, "e_cross_up_vwap": False, "e_cross_up_ma": False, "e_stabilized": False,
        "i_close": 10.0, "i_vwap": 10.0, "i_dev": 0.0, "i_chg": -0.01, "i_rsi": 50.0,
        "i_speed3": 0.0, "i_speed5": 0.0, "i_vol_ratio3": 1.0, "i_pullback": 0.0,
        "i_day_high": 10.0, "i_ma20_5m": 10.0, "i_cross_up_vwap": False, "i_cross_up_ma": False, "i_stabilized": True,
        "l_corr": 0.12, "e_corr": 0.05,
    }
    th_d = dict(TH, vwap_bias_sell=0.006, vwap_bias_buy=-0.006, rsi_oversold=30)
    df_op3_block = pd.DataFrame([row_base])
    ev_b = rules.evaluate(df_op3_block, th_d, cfg, bid_support=True, require_bid=True)
    chk_b = rules.checks(df_op3_block.iloc[0], th_d, cfg, bid_support=True)["脉冲衰竭"]
    assert bool(ev_b.iloc[0]["op_脉冲衰竭"]) is False
    assert all(c["ok"] for c in chk_b) is False  # 双脱钩且 dev=+1.2% < 2.0%，绝不能被无关龙头穿透

    row_indep = dict(row_base, dev=0.024)  # 双脱钩且自身偏离 >= +2.0% -> 放行
    df_op3_ok = pd.DataFrame([row_indep])
    ev_ok = rules.evaluate(df_op3_ok, th_d, cfg, bid_support=True, require_bid=True)
    chk_ok = rules.checks(df_op3_ok.iloc[0], th_d, cfg, bid_support=True)["脉冲衰竭"]
    assert bool(ev_ok.iloc[0]["op_脉冲衰竭"]) is True
    assert all(c["ok"] for c in chk_ok) is True

    # 4. OP1 单边主跌保护（大盘 <= -2.0% 禁接飞刀；午盘非脱钩 ETF <= -2.5% 且均线下禁接飞刀；早盘浅破均线正常放行）
    row_op1 = dict(
        row_base, hm=1325, dev=-0.009, chg=-0.035, rsi=22.0, stabilized=True,
        l_speed3=0.001, l_speed5=0.001, e_close=9.97, e_vwap=10.0, e_dev=-0.003, e_chg=-0.030, e_speed3=0.001,
        i_chg=-0.031, i_speed5=0.001, l_corr=0.65, e_corr=0.75,
    )
    df_idx_bad = pd.DataFrame([row_op1])
    assert bool(rules.evaluate(df_idx_bad, th_d, cfg, bid_support=True, require_bid=True).iloc[0]["op_急跌错杀"]) is False
    assert all(c["ok"] for c in rules.checks(df_idx_bad.iloc[0], th_d, cfg, bid_support=True)["急跌错杀"]) is False

    # 大盘恢复 -1.2%，但午盘 13:25 ETF 深跌 -3.0% 且均线下 → 仍被拦截
    df_pm_weak = pd.DataFrame([dict(row_op1, i_chg=-0.012)])
    assert bool(rules.evaluate(df_pm_weak, th_d, cfg, bid_support=True, require_bid=True).iloc[0]["op_急跌错杀"]) is False
    assert all(c["ok"] for c in rules.checks(df_pm_weak.iloc[0], th_d, cfg, bid_support=True)["急跌错杀"]) is False

    # 早盘 09:47 同样 ETF -3.0% 恐慌坑（大盘 -1.2% > -2.0%）→ 正常放行
    df_am_ok = pd.DataFrame([dict(row_op1, hm=947, i_chg=-0.012)])
    assert bool(rules.evaluate(df_am_ok, th_d, cfg, bid_support=True, require_bid=True).iloc[0]["op_急跌错杀"]) is True
    assert all(c["ok"] for c in rules.checks(df_am_ok.iloc[0], th_d, cfg, bid_support=True)["急跌错杀"]) is True

    # 5. 正/倒T差异化动态出场（验证自定义差异配置覆写 + 改挂让幅收窄 + EXIT_PENDING 重破原预挂止盈价去重提醒）
    t0 = datetime(2026, 11, 20, 9, 53, 0)
    cfg_asym = {**cfg, "exit_arm_tp_ratio_buy": 0.80, "exit_arm_min_pct_buy": 0.0060,
                "exit_arm_tp_ratio_sell": 0.70, "exit_arm_min_pct_sell": 0.0050}
    pos_b = exit_rules.init_position_state(
        sid=501, code="002555", side="BUY_T", op="急跌错杀", fill=13.90, shares=700,
        target=14.05, stop=13.69, cost_pct=0.00155, cfg=cfg_asym, now=t0,
    )
    pos_s = exit_rules.init_position_state(
        sid=502, code="002714", side="SELL_T", op="脉冲衰竭", fill=44.77, shares=400,
        target=44.46, stop=45.26, cost_pct=0.00152, cfg=cfg_asym, now=t0, tp_sl_tier="low_amp",
    )
    assert pos_b["arm_pct"] > 0.0085  # BUY_T 80%×1.08% = +0.86%
    assert pos_s["arm_pct"] == pytest.approx(0.0050, abs=1e-4)  # SELL_T low_amp min 0.50%
    # 10:42 涨到 14.00 (+0.72%) 正T不急于锁死；10:45 冲到 14.03 (+0.94%) 才锁保本
    exit_rules.evaluate_position(pos_b, 14.00, None, {"speed3": 0.001, "rsi": 55}, cfg, datetime(2026, 11, 20, 10, 42, 0), name="三七互娱")
    assert pos_b["breakeven_armed"] is False
    exit_rules.evaluate_position(pos_b, 14.03, None, {"speed3": 0.001, "rsi": 55}, cfg, datetime(2026, 11, 20, 10, 45, 0), name="三七互娱")
    assert pos_b["breakeven_armed"] is True
    # 停滞 3 分钟（10:48）对正T(5分钟门槛)不催改挂；停滞 6 分钟（10:51）触发改挂，且建议价贴高点让幅<=0.15%（>=14.00，不再砍到13.97）
    ev_3m = exit_rules.evaluate_position(pos_b, 13.97, {"五档": {"买": [[13.97, 50]], "卖": [[13.98, 50]]}}, {"speed3": -0.001, "rsi": 45}, cfg, datetime(2026, 11, 20, 10, 48, 0), name="三七互娱")
    assert not any(x["key"] == "AMEND_NEAR_HIGH" for x in ev_3m["events"])
    ev_6m = exit_rules.evaluate_position(pos_b, 13.97, {"五档": {"买": [[13.97, 50]], "卖": [[13.98, 50]]}}, {"speed3": -0.001, "rsi": 45}, cfg, datetime(2026, 11, 20, 10, 51, 0), name="三七互娱")
    assert any(x["key"] == "AMEND_NEAR_HIGH" for x in ev_6m["events"])
    assert pos_b["suggested_hang"] >= 14.00

    # 进入 EXIT_PENDING 后，现价重破原预挂止盈价 14.05 -> 补发一次 PENDING_HIT_TARGET 去重提醒
    pos_b["pending_close"] = {"reason": "保护止盈", "trigger_price": 13.94, "at": "2026-11-20 10:52:14"}
    ev_rehit = exit_rules.evaluate_position(pos_b, 14.08, None, {}, cfg, datetime(2026, 11, 20, 11, 18, 0), name="三七互娱")
    assert any(x["key"] == "PENDING_HIT_TARGET" for x in ev_rehit["events"])
    ev_rehit2 = exit_rules.evaluate_position(pos_b, 14.12, None, {}, cfg, datetime(2026, 11, 20, 11, 20, 0), name="三七互娱")
    assert not ev_rehit2["events"]  # 严格去重，不重复刷屏
    e.close()


def test_d038_direct_http_minute_guards_op3_reentry_and_judge_prompt(tmp_path, monkeypatch):
    """D-038 全链路回归：直连绕过过期代理、盘外错峰与盘后停拉、5并发分时、OP3防早盘旧高/主升逆势、同向止损当日锁仓与裁判提示词纠偏。"""
    import urllib.request
    from urllib.error import URLError
    from quant_orchestrator.adapters import tencent_spot as tspot

    # 1. tencent_spot._DIRECT_OPENER 强制空代理（build_opener(ProxyHandler({})) 不注册任何 ProxyHandler，绝不继承系统代理缓存）
    assert not any(isinstance(h, urllib.request.ProxyHandler) for h in tspot._DIRECT_OPENER.handlers)

    class _FakeResp:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def read(self):
            return b"ok_direct"

    called_urls = []
    monkeypatch.setattr(tspot._DIRECT_OPENER, "open", lambda req, timeout=5: called_urls.append(req.full_url) or _FakeResp())
    assert tspot._http_get("https://qt.gtimg.cn/q=sz002555", timeout=3) == "ok_direct"
    assert called_urls == ["https://qt.gtimg.cn/q=sz002555"]

    # 2. 分钟线收敛至 5 并发防腾讯瞬时限频；盘外行情失败推进 last_quote 降频；15:05 盘后终盘已齐停止无效拉分时
    assert eng.MINUTE_FETCH_WORKERS == 5
    monkeypatch.setattr(history, "load_store", lambda s: None)
    cfg = _cfg()
    cfg["trade_cal_path"] = None
    db = journal.conn(tmp_path / "d038.db")
    e = eng.Engine(cfg, db=db)
    e.new_day("2026-11-23")
    e.trading_day = True
    e.last_quote = 0.0
    e.last_minutes = 0.0
    e.eod_done = "2026-11-23"
    min_calls = []
    monkeypatch.setattr(e, "fetch_quotes", lambda: (_ for _ in ()).throw(URLError("proxy refused")))
    monkeypatch.setattr(e, "fetch_minutes", lambda: min_calls.append(1) or {})
    e.tick(datetime(2026, 11, 23, 19, 30, 0))
    assert e.last_quote > 0  # 盘外失败已推进 last_quote，避免每 3s 空转刷屏
    assert min_calls == []   # 15:05 后对账已完成，不再无效拉取实时分时

    # 3. OP3 护栏 H1c（仅凭龙头旧高回落时，关联 ETF 5 分钟急拉 > +0.20% 拦截；ETF 脱钩或不急拉放行）
    th_d = dict(TH, vwap_bias_sell=0.006, vwap_bias_buy=-0.006, rsi_oversold=30)
    row_base = {
        "datetime": pd.Timestamp("2026-11-23 13:24:00"), "hm": 1324, "day": "2026-11-23",
        "close": 3.39, "high": 3.40, "low": 3.38, "volume": 1000,
        "vwap": 3.31, "dev": 0.024, "chg": 0.005, "rsi": 82.0, "speed3": 0.008, "speed5": 0.012,
        "vol_ratio3": 1.5, "pullback": -0.0024, "day_high": 3.40, "ma20_5m": 3.30,
        "cross_up_vwap": False, "cross_up_ma": False, "stabilized": True,
        "l_close": 900.0, "l_vwap": 895.0, "l_dev": 0.005, "l_chg": -0.008, "l_rsi": 60.0,
        "l_speed3": 0.005, "l_speed5": 0.007, "l_vol_ratio3": 1.2, "l_pullback": -0.013,
        "l_day_high": 912.0, "l_ma20_5m": 890.0, "l_cross_up_vwap": False, "l_cross_up_ma": False, "l_stabilized": True,
        "e_close": 0.81, "e_vwap": 0.79, "e_dev": 0.020, "e_chg": -0.001, "e_rsi": 75.0,
        "e_speed3": 0.006, "e_speed5": 0.0099, "e_vol_ratio3": 1.1, "e_pullback": -0.002,
        "e_day_high": 0.812, "e_ma20_5m": 0.79, "e_cross_up_vwap": False, "e_cross_up_ma": False, "e_stabilized": True,
        "i_close": 1200.0, "i_vwap": 1190.0, "i_dev": 0.008, "i_chg": -0.010, "i_rsi": 65.0,
        "i_speed3": 0.005, "i_speed5": 0.010, "i_vol_ratio3": 1.0, "i_pullback": -0.002,
        "i_day_high": 1205.0, "i_ma20_5m": 1190.0, "i_cross_up_vwap": False, "i_cross_up_ma": False, "i_stabilized": True,
        "l_corr": 0.77, "e_corr": 0.89,
    }
    df_h1c_blk = pd.DataFrame([row_base])
    assert bool(rules.evaluate(df_h1c_blk, th_d, cfg).iloc[0]["op_脉冲衰竭"]) is False
    chk_h1c = rules.checks(df_h1c_blk.iloc[0], th_d, cfg)["脉冲衰竭"]
    assert all(c["ok"] for c in chk_h1c) is False
    assert any("ETF急拉忽略旧高回落" in c["shown"] for c in chk_h1c)

    # ETF 5 分回落至 +0.10% (<= +0.20%) 或 ETF 脱钩 (e_corr=0.10) -> 正常放行
    df_h1c_ok = pd.DataFrame([dict(row_base, e_speed5=0.001)])
    assert bool(rules.evaluate(df_h1c_ok, th_d, cfg).iloc[0]["op_脉冲衰竭"]) is True
    assert all(c["ok"] for c in rules.checks(df_h1c_ok.iloc[0], th_d, cfg)["脉冲衰竭"]) is True
    df_h1c_dec = pd.DataFrame([dict(row_base, e_corr=0.10)])
    assert bool(rules.evaluate(df_h1c_dec, th_d, cfg).iloc[0]["op_脉冲衰竭"]) is True
    assert all(c["ok"] for c in rules.checks(df_h1c_dec.iloc[0], th_d, cfg)["脉冲衰竭"]) is True

    # 4. OP3 护栏 H2c（强联动板块大涨 e_chg >= +2.0% 且底仓落后龙头 >= +1.5%，即使 ETF 5 分微负也禁逆势倒T）
    row_h2c = dict(row_base, chg=0.0066, l_chg=0.0417, l_pullback=-0.004, e_chg=0.0231, e_speed5=-0.0023)
    df_h2c_blk = pd.DataFrame([row_h2c])
    assert bool(rules.evaluate(df_h2c_blk, th_d, cfg).iloc[0]["op_脉冲衰竭"]) is False
    chk_h2c = rules.checks(df_h2c_blk.iloc[0], th_d, cfg)["脉冲衰竭"]
    assert all(c["ok"] for c in chk_h2c) is False
    assert any("禁逆势倒T" in c["shown"] for c in chk_h2c)

    # 板块涨幅未达 +2.0% 或底仓未明显落后 -> 正常放行
    df_h2c_ok = pd.DataFrame([dict(row_h2c, e_chg=0.015)])
    assert bool(rules.evaluate(df_h2c_ok, th_d, cfg).iloc[0]["op_脉冲衰竭"]) is True
    assert all(c["ok"] for c in rules.checks(df_h2c_ok.iloc[0], th_d, cfg)["脉冲衰竭"]) is True

    # 5. 同标的同方向止损后当日禁再开（反方向放行；重启后仍从数据库恢复锁定）
    r = e.rt["002555"]
    assert e._is_same_side_sl_blocked(r, "SELL_T") is False
    sid = journal.add_signal(
        db,
        ts="2026-11-23 13:29:43", date="2026-11-23", code="002555", name="三七互娱",
        op="脉冲衰竭", side="SELL_T", price=14.09, target=13.94, stop=14.26,
        valid_until="2026-11-23 13:32:43", ai_action="SELL_T", ai_score=76, approved=1,
        state="未确认", shares=1300, cost_pct=0.00152,
        exit_meta_json=json.dumps({"_kind": "ref", "is_reference": True, "ref_status": "ended", "ref_result": "止损"}),
    )
    assert sid > 0
    r.ref_tracks[sid] = {"side": "SELL_T", "fill": 14.09, "ref_status": "ended", "ref_result": "止损"}
    assert e._is_same_side_sl_blocked(r, "SELL_T") is True
    assert e._is_same_side_sl_blocked(r, "BUY_T") is False
    # 模拟同日重启：new_day 从 DB 恢复 ref_result=="止损" 后依然锁定 SELL_T
    e2 = eng.Engine(cfg, db=db)
    e2.new_day("2026-11-23")
    assert e2._is_same_side_sl_blocked(e2.rt["002555"], "SELL_T") is True
    assert e2._is_same_side_sl_blocked(e2.rt["002555"], "BUY_T") is False
    e2.close()
    e.close()

    # 6. 正式裁判提示词纠偏：包含逆势逼空警示与评分分档纪律，且不出现未经核实的高胜率宣称
    assert "主升浪/深V加速逼空" in brain.SYSTEM_PROMPT
    assert "严禁机械把“高偏离+高RSI”等同于 80+ 高分" in brain.SYSTEM_PROMPT
    assert ">90%" not in brain.SYSTEM_PROMPT


def test_d039_op1_etf_floor_red_block_sl_floor_and_http_fallback(tmp_path, monkeypatch):
    """D-039：OP1 档位 A（禁红盘 + 联动 ETF 深破均线 <-0.40% 禁旁路）、on_verdict 止损下限夹紧、国内行情 TLS 超时自动降级 http。"""
    import urllib.error
    from quant_orchestrator.adapters import tencent_spot as tspot

    cfg = _cfg()
    th_d = dict(TH, vwap_bias_buy=-0.006, rsi_oversold=30)

    # 1. OP1 档位 A：联动 ETF 浅破 (-0.30%) + e_speed3>=+0.05% 放行；深破 (-0.60%) 拦截；脱钩仍豁免；红盘 (+0.5%) 拦截
    base_op1 = dict(
        BASE_ROW, hm=1009, dev=-0.009, chg=-0.012, rsi=22.0, stabilized=True,
        e_close=9.97, e_vwap=10.0, e_dev=-0.003, e_chg=-0.005, e_speed3=0.001, e_speed5=-0.001,
        l_speed3=0.001, l_speed5=0.0, i_chg=-0.003, i_speed5=0.0, e_corr=0.70, l_corr=0.70,
    )
    df_mild = pd.DataFrame([base_op1])
    assert bool(rules.evaluate(df_mild, th_d, cfg, bid_support=True, require_bid=True).iloc[0]["op_急跌错杀"]) is True
    assert all(c["ok"] for c in rules.checks(df_mild.iloc[0], th_d, cfg, bid_support=True)["急跌错杀"]) is True

    # 深破均线 -0.60%（模拟 2026-11-24 #44/#46/#47/#50 板块共振砸盘）：即使 e_speed3=+0.10% 也必须拦截
    df_deep = pd.DataFrame([dict(base_op1, e_close=9.94, e_dev=-0.006)])
    assert bool(rules.evaluate(df_deep, th_d, cfg, bid_support=True, require_bid=True).iloc[0]["op_急跌错杀"]) is False
    deep_chks = rules.checks(df_deep.iloc[0], th_d, cfg, bid_support=True)["急跌错杀"]
    assert all(c["ok"] for c in deep_chks) is False
    etf_chk = next(c for c in deep_chks if "ETF" in c["label"])
    assert etf_chk["ok"] is False and "ETF深破均线" in etf_chk["shown"]

    # 低相关脱钩标的（e_corr < 0.20）不受联动 ETF 深破拦截
    df_decoupled = pd.DataFrame([dict(base_op1, e_close=9.90, e_dev=-0.010, e_corr=0.10)])
    assert bool(rules.evaluate(df_decoupled, th_d, cfg, bid_support=True, require_bid=True).iloc[0]["op_急跌错杀"]) is True
    assert all(c["ok"] for c in rules.checks(df_decoupled.iloc[0], th_d, cfg, bid_support=True)["急跌错杀"]) is True

    # 红盘高台跳水（chg=+0.0399，模拟 513310 #50 / 三七 #44）：一律拦截
    df_red = pd.DataFrame([dict(base_op1, chg=0.0399)])
    assert bool(rules.evaluate(df_red, th_d, cfg, bid_support=True, require_bid=True).iloc[0]["op_急跌错杀"]) is False
    red_chks = rules.checks(df_red.iloc[0], th_d, cfg, bid_support=True)["急跌错杀"]
    assert all(c["ok"] for c in red_chks) is False
    chg_chk = next(c for c in red_chks if c["label"] == "当日涨幅")
    assert chg_chk["ok"] is False

    # 2. Engine.on_verdict() 止损下限保护：standard 档 0.6% -> 抬升至 1.2%；low_amp 档 0.6% -> 抬升至 1.0%
    monkeypatch.setattr(history, "load_store", lambda s: None)
    db = journal.conn(tmp_path / "d039.db")
    cfg_e = {**cfg, "trade_cal_path": None}
    e = eng.Engine(cfg_e, db=db)
    e.new_day("2026-11-24")
    e.trading_day = True
    r = e.rt["002555"]
    now = datetime(2026, 11, 24, 10, 10, 0)
    r.p["calib"] = {"tp_sl_tier": "standard"}
    r.p["historical_thresholds"]["hard_stop_loss"] = 0.015
    r.p["historical_thresholds"]["target_profit_rate"] = 0.011
    e.quotes["002555"] = {"最新价": 10.0, "时间": "20261124101000", "涨停价": 11.0, "跌停价": 9.0}
    r.fired = ["急跌错杀"]
    v_std = brain.Verdict(action="BUY_T", confidence=72, target_pct=0.011, stop_pct=0.006, reason="test")
    sid_std = e.on_verdict(r, {
        "op": "急跌错杀", "side": "BUY_T", "ctx": "", "raw": "{}", "err": "", "verdict": v_std,
        "stat": {}, "row": pd.Series({**BASE_ROW, "close": 10.0}), "asked_at": now - timedelta(seconds=5),
        "trigger_price": 10.0, "day": "2026-11-24",
    }, now)
    assert sid_std > 0
    row_std = dict(db.execute("SELECT stop FROM signals WHERE id=?", (sid_std,)).fetchone())
    assert v_std.stop_pct == pytest.approx(0.012, abs=1e-4)
    assert row_std["stop"] == pytest.approx(9.88, abs=1e-2)  # 10.0 * (1 - 0.012)

    # low_amp 档：AI 返回 0.6% -> 抬升至 1.0%（同时 1.5% 仍被上限封顶至 1.15%）
    r.state = "IDLE"
    r.pending = None
    r.ref_tracks.clear()
    r.p["calib"] = {"tp_sl_tier": "low_amp"}
    r.p["historical_thresholds"]["hard_stop_loss"] = 0.010
    r.p["historical_thresholds"]["target_profit_rate"] = 0.007
    v_low = brain.Verdict(action="BUY_T", confidence=72, target_pct=0.007, stop_pct=0.006, reason="test")
    sid_low = e.on_verdict(r, {
        "op": "急跌错杀", "side": "BUY_T", "ctx": "", "raw": "{}", "err": "", "verdict": v_low,
        "stat": {}, "row": pd.Series({**BASE_ROW, "close": 10.0}), "asked_at": now - timedelta(seconds=4),
        "trigger_price": 10.0, "day": "2026-11-24",
    }, now)
    assert sid_low > 0
    row_low = dict(db.execute("SELECT stop FROM signals WHERE id=?", (sid_low,)).fetchone())
    assert v_low.stop_pct == pytest.approx(0.010, abs=1e-4)
    assert row_low["stop"] == pytest.approx(9.90, abs=1e-2)  # 10.0 * (1 - 0.010)
    e.close()

    # 3. tencent_spot._http_get：https TLS 握手超时自动切 http:// 并缓存域名 30m；http 异常时回退 https
    with tspot._http_fallback_lock:
        tspot._http_fallback_until.clear()
    seen_urls = []
    fail_http_once = {"flag": False}

    def _fake_open_direct(url: str, encoding: str, timeout: float) -> str:
        seen_urls.append(url)
        if url.startswith("https://") and not fail_http_once["flag"]:
            raise urllib.error.URLError(TimeoutError("The handshake operation timed out"))
        if url.startswith("http://") and fail_http_once["flag"]:
            raise urllib.error.URLError("http transient")
        return f"OK:{url}"

    monkeypatch.setattr(tspot, "_open_direct", _fake_open_direct)
    assert tspot._http_get("https://qt.gtimg.cn/q=sz002555") == "OK:http://qt.gtimg.cn/q=sz002555"
    # 第二次直接命中域名缓存，不再撞 https
    assert tspot._http_get("https://qt.gtimg.cn/q=sh600111") == "OK:http://qt.gtimg.cn/q=sh600111"
    assert seen_urls == [
        "https://qt.gtimg.cn/q=sz002555",
        "http://qt.gtimg.cn/q=sz002555",
        "http://qt.gtimg.cn/q=sh600111",
    ]
    # 若 http 后续偶发失败，应清缓存并切回 https 恢复
    fail_http_once["flag"] = True
    assert tspot._http_get("https://qt.gtimg.cn/q=sz002555") == "OK:https://qt.gtimg.cn/q=sz002555"
    assert "qt.gtimg.cn" not in tspot._http_fallback_until
    # 会 302 跳回 https 的 ifzq.gtimg.cn 不走 http 降级，直接上抛供上层切换 web.ifzq.gtimg.cn
    fail_http_once["flag"] = False
    with pytest.raises(urllib.error.URLError):
        tspot._http_get("https://ifzq.gtimg.cn/appstock/app/minute/query?code=sz002555")
    with tspot._http_fallback_lock:
        tspot._http_fallback_until.clear()


def test_d040_pair_corr_per_day_op2_linked_and_tp_sl_bounds(tmp_path, monkeypatch):
    """D-040：_pair_corr 按日重置防跨夜失真、OP2 龙头/ETF 联动校验及 on_verdict 止盈止损双边夹紧。"""
    cfg = _cfg()
    th_d = dict(TH, leader_vol_ratio=1.6, leader_burst_speed=0.008, leader_burst_chg=0.03, leader_spread_trigger=0.012)

    # 1. _pair_corr 跨日不串味：Day1 与 Day2 存在隔夜跳空，但 Day2 日内完全同步 -> 多日 align 与单日 align 逐行一致
    t1 = pd.date_range("2026-11-25 14:00:00", periods=40, freq="1min")
    t2 = pd.date_range("2026-11-26 09:35:00", periods=40, freq="1min")
    dt_all = t1.append(t2)

    def _mk_series(d1_vals, d2_vals):
        vals = list(d1_vals) + list(d2_vals)
        df = pd.DataFrame({
            "datetime": dt_all,
            "open": vals, "high": [v * 1.001 for v in vals],
            "low": [v * 0.999 for v in vals], "close": vals,
            "volume": [1000.0] * len(vals), "amount": [v * 1000.0 for v in vals],
        })
        return indicators.add(df, is_index=False)

    # Day1 相反走势，Day2 完全同向正相关
    s_d1 = [10.0 - 0.02 * i for i in range(40)]
    l_d1 = [20.0 + 0.04 * i for i in range(40)]
    s_d2 = [9.5 + 0.01 * i + (0.02 if i % 4 == 0 else 0.0) for i in range(40)]
    l_d2 = [21.0 + 0.02 * i + (0.04 if i % 4 == 0 else 0.0) for i in range(40)]
    idx_d = [3000.0 + 0.5 * i for i in range(40)]
    stock_df = _mk_series(s_d1, s_d2)
    leader_df = _mk_series(l_d1, l_d2)
    etf_df = _mk_series(l_d1, l_d2)
    index_df = _mk_series(idx_d, idx_d)

    a_multi = rules.align(stock_df, leader_df, etf_df, index_df)
    d2 = pd.to_datetime("2026-11-26").date()
    a_single = rules.align(
        stock_df[stock_df["day"] == d2].reset_index(drop=True),
        leader_df[leader_df["day"] == d2].reset_index(drop=True),
        etf_df[etf_df["day"] == d2].reset_index(drop=True),
        index_df[index_df["day"] == d2].reset_index(drop=True),
    )
    a_multi_d2 = a_multi[a_multi["day"] == d2].reset_index(drop=True)
    assert a_multi_d2["l_corr"].iloc[-1] == pytest.approx(a_single["l_corr"].iloc[-1], abs=1e-9)
    assert a_multi_d2["e_corr"].iloc[-1] == pytest.approx(a_single["e_corr"].iloc[-1], abs=1e-9)
    assert a_multi_d2["l_corr"].iloc[-1] > 0.7

    # 2. OP2 龙头补涨联动度护栏：强联动放行，任一锚点脱钩 (<0.25) 拦截且 evaluate/checks 一致
    base_op2 = dict(
        BASE_ROW, hm=1012, chg=-0.010, dev=0.002, speed3=0.003,
        cross_up_vwap=True, cross_up_ma=False,
        l_vol_ratio3=2.2, l_speed3=0.010, l_chg=0.015,
        e_speed3=0.004, e_speed5=0.005, e_close=10.1, e_vwap=10.0,
        l_corr=0.65, e_corr=0.60,
    )
    df_ok = pd.DataFrame([base_op2])
    assert bool(rules.evaluate(df_ok, th_d, cfg).iloc[0]["op_龙头补涨"]) is True
    assert all(c["ok"] for c in rules.checks(df_ok.iloc[0], th_d, cfg)["龙头补涨"]) is True

    df_decoupled_l = pd.DataFrame([dict(base_op2, l_corr=-0.27, e_corr=-0.14)])
    assert bool(rules.evaluate(df_decoupled_l, th_d, cfg).iloc[0]["op_龙头补涨"]) is False
    chks_dl = rules.checks(df_decoupled_l.iloc[0], th_d, cfg)["龙头补涨"]
    assert all(c["ok"] for c in chks_dl) is False
    corr_chk = next(c for c in chks_dl if "联动度" in c["label"])
    assert corr_chk["ok"] is False and "脱钩禁补涨" in corr_chk["shown"]

    df_decoupled_e = pd.DataFrame([dict(base_op2, l_corr=0.60, e_corr=0.10)])
    assert bool(rules.evaluate(df_decoupled_e, th_d, cfg).iloc[0]["op_龙头补涨"]) is False
    assert all(c["ok"] for c in rules.checks(df_decoupled_e.iloc[0], th_d, cfg)["龙头补涨"]) is False

    # 3. on_verdict() TP/SL 双边夹紧（standard TP<=1.10%、两档 TP 下限 >= 0.55%，不绕过真实成本拦截）
    monkeypatch.setattr(history, "load_store", lambda s: None)
    db = journal.conn(tmp_path / "d040.db")
    cfg_e = {**cfg, "trade_cal_path": None}
    e = eng.Engine(cfg_e, db=db)
    e.new_day("2026-11-26")
    e.trading_day = True
    r = e.rt["002555"]
    now = datetime(2026, 11, 26, 10, 12, 0)
    r.p["calib"] = {"tp_sl_tier": "standard"}
    r.p["historical_thresholds"]["target_profit_rate"] = 0.011
    r.p["historical_thresholds"]["hard_stop_loss"] = 0.015
    e.quotes["002555"] = {"最新价": 30.0, "时间": "20261126101200", "涨停价": 33.0, "跌停价": 27.0}
    r.fired = ["龙头补涨"]

    # standard 档：AI 擅自抬高 TP 至 1.19%、SL 至 2.2% -> 夹紧到 1.10% / 1.725%
    v_hi = brain.Verdict(action="BUY_T", confidence=72, target_pct=0.0119, stop_pct=0.022, reason="test")
    sid_hi = e.on_verdict(r, {
        "op": "龙头补涨", "side": "BUY_T", "ctx": "", "raw": "{}", "err": "", "verdict": v_hi,
        "stat": {}, "row": pd.Series({**BASE_ROW, "close": 30.0}), "asked_at": now - timedelta(seconds=3),
        "trigger_price": 30.0, "day": "2026-11-26",
    }, now)
    assert sid_hi > 0
    assert v_hi.target_pct == pytest.approx(0.011, abs=1e-4)
    assert v_hi.stop_pct == pytest.approx(0.0172, abs=2e-4)

    # low_amp 档：AI 压低 TP 至 0.40%（仍高于往返成本+0.10%）-> 抬升至 0.55% 下限
    r.state = "IDLE"
    r.pending = None
    r.ref_tracks.clear()
    r.p["calib"] = {"tp_sl_tier": "low_amp"}
    r.p["historical_thresholds"]["target_profit_rate"] = 0.007
    r.p["historical_thresholds"]["hard_stop_loss"] = 0.010
    r.fired = ["脉冲衰竭"]
    v_lo = brain.Verdict(action="SELL_T", confidence=64, target_pct=0.004, stop_pct=0.010, reason="test")
    sid_lo = e.on_verdict(r, {
        "op": "脉冲衰竭", "side": "SELL_T", "ctx": "", "raw": "{}", "err": "", "verdict": v_lo,
        "stat": {}, "row": pd.Series({**BASE_ROW, "close": 30.0}), "asked_at": now - timedelta(seconds=3),
        "trigger_price": 30.0, "day": "2026-11-26",
    }, now)
    assert sid_lo > 0
    assert v_lo.target_pct == pytest.approx(0.0055, abs=1e-4)

    # 真正盖不住往返成本的极端低目标（0.20% <= cost+0.10%）：绝不被 tp_floor 误抬而绕过成本拦截
    r.state = "IDLE"
    r.pending = None
    r.ref_tracks.clear()
    v_tiny = brain.Verdict(action="SELL_T", confidence=70, target_pct=0.002, stop_pct=0.010, reason="test")
    sid_tiny = e.on_verdict(r, {
        "op": "脉冲衰竭", "side": "SELL_T", "ctx": "", "raw": "{}", "err": "", "verdict": v_tiny,
        "stat": {}, "row": pd.Series({**BASE_ROW, "close": 30.0}), "asked_at": now - timedelta(seconds=3),
        "trigger_price": 30.0, "day": "2026-11-26",
    }, now)
    assert sid_tiny > 0
    assert r.state == "IDLE"
    assert "不足以覆盖往返成本" in journal.get_signal(db, sid_tiny)["ai_note"]

    # 4. op_lost_grace_drift：开启 0.10% 容错时，跨分钟微抖但价差 <= 0.10% 且耗时 <= 35s 放行；超 0.10% 或超 35s 仍拦截
    e.cfg["op_lost_grace_drift"] = 0.001
    r.state = "IDLE"
    r.pending = None
    r.ref_tracks.clear()
    r.fired = []
    e.quotes["002555"] = {"最新价": 29.99, "时间": "20261126101200", "涨停价": 33.0, "跌停价": 27.0}  # SELL_T 不利漂移 +0.033% <= 0.10%
    v_gr = brain.Verdict(action="SELL_T", confidence=66, target_pct=0.007, stop_pct=0.010, reason="ok")
    sid_gr = e.on_verdict(r, {
        "op": "脉冲衰竭", "side": "SELL_T", "ctx": "", "raw": "{}", "err": "", "verdict": v_gr,
        "stat": {}, "row": pd.Series({**BASE_ROW, "close": 29.99}), "asked_at": now - timedelta(seconds=27),
        "trigger_price": 30.0, "day": "2026-11-26",
    }, now)
    assert sid_gr > 0 and r.state == "PENDING"

    r.state = "IDLE"
    r.pending = None
    r.ref_tracks.clear()
    e.quotes["002555"] = {"最新价": 29.95, "时间": "20261126101200", "涨停价": 33.0, "跌停价": 27.0}  # SELL_T 不利漂移 +0.167% > 0.10% -> 仍拦截
    v_gr2 = brain.Verdict(action="SELL_T", confidence=66, target_pct=0.007, stop_pct=0.010, reason="ok")
    sid_gr2 = e.on_verdict(r, {
        "op": "脉冲衰竭", "side": "SELL_T", "ctx": "", "raw": "{}", "err": "", "verdict": v_gr2,
        "stat": {}, "row": pd.Series({**BASE_ROW, "close": 29.95}), "asked_at": now - timedelta(seconds=20),
        "trigger_price": 30.0, "day": "2026-11-26",
    }, now)
    assert sid_gr2 > 0 and r.state == "IDLE"
    assert "不再成立" in journal.get_signal(db, sid_gr2)["ai_note"]
    e.close()


def test_d045_explicit_pass_copy_formal_403_failover_and_b85s85_exit(tmp_path, monkeypatch):
    """D-045：PASS高分文案与低分拆分、正式裁判403/404自动切备不连坐影子、以及B85/S85保本激活门槛升级。"""
    from concurrent.futures import Future
    from pathlib import Path
    from quant_orchestrator.watch import exit_rules

    monkeypatch.setenv("MAGPIE_API_KEY", "local")
    monkeypatch.setattr(history, "load_store", lambda s: None)
    sent = []
    monkeypatch.setattr(notify, "send", lambda cfg, msg, only=None: sent.append(msg) or [])

    # 1. brain 提示词明确 PASS 应给低于门槛的低执行分
    assert "PASS 时给 < {min_score}" in brain.SYSTEM_PROMPT

    # 2. Engine.on_verdict + notify.rule_warn_message：action=PASS 且 score=72>=60 时标为「AI主动否决(PASS)」，不再误标低分
    cfg = _cfg()
    cfg["trade_cal_path"] = None
    cfg["ai_min_score"] = 60
    cfg["notify_on_rule_pass"] = True
    cfg["ai_base_url"] = "http://127.0.0.1:3425/v1"
    cfg["ai_api_key_env"] = "MAGPIE_API_KEY"
    cfg["model"] = "trae-cn/deepseek-v4.1-flash-max"
    cfg["live_ai_model"] = "codex/gpt-6-luna"
    cfg["ai_fallback_enabled"] = True
    cfg["ai_fallback_base_url"] = "http://127.0.0.1:3425/v1"
    cfg["ai_fallback_api_key_env"] = "MAGPIE_API_KEY"
    cfg["ai_fallback_model"] = "workbuddy-ai/deepseek-v4.1-flash"
    db = journal.conn(tmp_path / "d045.db")
    e = eng.Engine(cfg, db=db)
    e.new_day("2026-12-10")
    r = e.rt["002555"]
    now = datetime(2026, 12, 10, 10, 6, 0)
    e.quotes["002555"] = {"最新价": 14.10, "时间": "20261210100600", "涨停价": 15.50, "跌停价": 12.70}
    r.fired = ["脉冲衰竭"]

    v_pass_hi = brain.Verdict(action="PASS", confidence=72, reason="板块龙头仍强且本股补涨，脉冲衰竭不充分")
    sid1 = e.on_verdict(r, {
        "op": "脉冲衰竭", "side": "SELL_T", "ctx": "", "raw": "{}", "err": "", "verdict": v_pass_hi,
        "stat": {}, "row": pd.Series({**BASE_ROW, "close": 14.10}), "asked_at": now - timedelta(seconds=5),
        "trigger_price": 14.10, "day": "2026-12-10",
    }, now)
    assert sid1 > 0 and r.state == "IDLE"
    assert r.verdict["ai_min_score"] == 60
    assert any("AI 主动否决（PASS，参考分 72" in str(x) for x in r.timeline)
    assert not any("AI 低分预警（72分" in str(x) for x in r.timeline)
    assert len(sent) == 1
    msg_hi = sent[0]
    assert "AI主动否决(PASS)" in msg_hi["title"]
    assert "AI 主动否决(72)" in msg_hi["email_subject"]
    assert "AI 主动否决（PASS）" in msg_hi["email_html"] and "否决参考" in msg_hi["email_html"]
    assert "评分低于阈值" not in msg_hi["text"] and "评分低于阈值" not in msg_hi["email_html"]

    # 对照：score=55 < 60 仍维持「低分预警」口径
    sent.clear()
    v_pass_lo = brain.Verdict(action="PASS", confidence=55, reason="信号较弱")
    e.on_verdict(r, {
        "op": "脉冲衰竭", "side": "SELL_T", "ctx": "", "raw": "{}", "err": "", "verdict": v_pass_lo,
        "stat": {}, "row": pd.Series({**BASE_ROW, "close": 14.10}), "asked_at": now - timedelta(seconds=5),
        "trigger_price": 14.10, "day": "2026-12-10",
    }, now)
    assert len(sent) == 1
    assert "AI预警 55分" in sent[0]["title"] and "评分不足" in sent[0]["email_html"]

    # 3. 正式裁判遇到 403 model unticked 时自动切备至 workbuddy-ai，且影子模型纹丝不动
    fut = Future()
    fut.set_result({
        "op": "脉冲衰竭", "side": "SELL_T", "ctx": "", "raw": "",
        "err": "PermissionDeniedError: Error code: 403 - model unticked",
        "verdict": brain.Verdict(action="PASS", confidence=0, note="AI调用失败"),
        "stat": {}, "row": pd.Series({**BASE_ROW, "close": 14.10}),
        "asked_at": now, "trigger_price": 14.10, "day": "2026-12-10", "elapsed_ms": 120,
    })
    e.futures.append(("002555", fut))
    e.collect(now + timedelta(seconds=1))
    assert e.cfg["model"] == "workbuddy-ai/deepseek-v4.1-flash"
    assert e.cfg["live_ai_model"] == "codex/gpt-6-luna"  # 正式切备绝不连坐影子
    assert e.cfg["ai_failover_last"]["channel"] == "formal"

    # 4. B85/S85 默认保本激活门槛：standard +0.935% / low_amp +0.60%，减少早期毛刺震飞
    t0 = datetime(2026, 12, 10, 10, 16, 0)
    pos_std = exit_rules.init_position_state(
        sid=601, code="002555", side="SELL_T", op="脉冲衰竭", fill=14.42, shares=1300,
        target=14.26, stop=14.64, cost_pct=0.00152, cfg=settings.DEFAULT, now=t0, tp_sl_tier="standard",
    )
    pos_low = exit_rules.init_position_state(
        sid=602, code="002714", side="SELL_T", op="脉冲衰竭", fill=43.89, shares=400,
        target=43.58, stop=44.39, cost_pct=0.00152, cfg=settings.DEFAULT, now=t0, tp_sl_tier="low_amp",
    )
    assert pos_std["arm_pct"] == pytest.approx(pos_std["base_tp"] * 0.85, abs=1e-4)
    assert pos_low["arm_pct"] == pytest.approx(0.0060, abs=1e-4)
    # 复现 12-04 #101：三七 14.42 -> 14.30 (+0.83%) 不再过早锁保本；冲至 14.28 (+0.97%) 才锁保本
    exit_rules.evaluate_position(pos_std, 14.30, None, {}, settings.DEFAULT, t0 + timedelta(seconds=90), name="三七互娱")
    assert pos_std["breakeven_armed"] is False
    exit_rules.evaluate_position(pos_std, 14.28, None, {}, settings.DEFAULT, t0 + timedelta(seconds=120), name="三七互娱")
    assert pos_std["breakeven_armed"] is True
    # 复现 12-10 牧原：43.89 -> 43.66 (+0.52%) 不锁；43.62 (+0.62%) 才锁保本
    exit_rules.evaluate_position(pos_low, 43.66, None, {}, settings.DEFAULT, t0 + timedelta(minutes=17), name="牧原股份")
    assert pos_low["breakeven_armed"] is False
    exit_rules.evaluate_position(pos_low, 43.62, None, {}, settings.DEFAULT, t0 + timedelta(minutes=25), name="牧原股份")
    assert pos_low["breakeven_armed"] is True

    # 5. 前端静态资源包含 AI主动否决(PASS) 拆分逻辑
    js_txt = (Path(__file__).resolve().parents[1] / "quant_orchestrator" / "watch" / "static" / "app.js").read_text("utf-8")
    assert "isExplicitPass" in js_txt and "AI主动否决(PASS)" in js_txt
    e.close()


def test_d051_formal_hard_error_cooldown_and_degraded_rule_warn(tmp_path, monkeypatch):
    """D-051：正式通道 429/401/403 无备胎硬故障切入 10 分钟长冷却并发送单次规则降级预警，切回新模型立即清零冷却。"""
    from concurrent.futures import Future

    monkeypatch.setenv("MAGPIE_API_KEY", "local")
    monkeypatch.setattr(history, "load_store", lambda s: None)
    sent = []
    monkeypatch.setattr(notify, "send", lambda cfg, msg, only=None: sent.append(msg) or [])

    cfg = _cfg()
    cfg["trade_cal_path"] = None
    cfg["ai_min_score"] = 60
    cfg["ai_cooldown_min"] = 10
    cfg["ai_error_cooldown_min"] = 1
    cfg["ai_hard_error_cooldown_min"] = 10
    cfg["notify_on_rule_pass"] = True
    cfg["ai_base_url"] = "http://127.0.0.1:3425/v1"
    cfg["ai_api_key_env"] = "MAGPIE_API_KEY"
    # 模拟 12-16 场景：主备相同（无可用备胎）且 429 额度已用尽
    cfg["model"] = "workbuddy/minimax-m4"
    cfg["live_ai_model"] = "workbuddy/minimax-m4"
    cfg["ai_fallback_enabled"] = True
    cfg["ai_fallback_base_url"] = "http://127.0.0.1:3425/v1"
    cfg["ai_fallback_api_key_env"] = "MAGPIE_API_KEY"
    cfg["ai_fallback_model"] = "workbuddy/minimax-m4"

    db = journal.conn(tmp_path / "d051_formal.db")
    e = eng.Engine(cfg, db=db)
    e.new_day("2026-12-16")
    e.trading_day = True
    r = e.rt["002555"]
    now = datetime(2026, 12, 16, 13, 14, 15)
    e.quotes["002555"] = {"最新价": 14.10, "时间": "20261216131415", "涨停价": 15.50, "跌停价": 12.70}
    r.fired = ["脉冲衰竭"]

    # 1) 首次 429 且无可用备胎：记录 last_hard_error=True，并发送唯一一条「AI不可用降级预警」邮件
    fut = Future()
    fut.set_result({
        "op": "脉冲衰竭", "side": "SELL_T", "ctx": "", "raw": "",
        "err": "RateLimitError: Error code: 429 - WorkBuddy: 额度已用尽",
        "verdict": brain.Verdict(action="PASS", confidence=0, note="RateLimitError: 429"),
        "stat": {}, "row": pd.Series({**BASE_ROW, "close": 14.10}),
        "asked_at": now, "trigger_price": 14.10, "day": "2026-12-16", "elapsed_ms": 1100,
    })
    e.futures.append(("002555", fut))
    e.collect(now + timedelta(seconds=1))
    assert r.last_hard_error.get("脉冲衰竭") is True
    assert r.last_error.get("脉冲衰竭") is True
    assert len(sent) == 1
    assert "AI不可用降级预警" in sent[0]["title"]
    assert "规则降级" in sent[0]["email_subject"] and "AI 不可用" in sent[0]["email_subject"]
    assert "正式 AI 不可用" in sent[0]["email_html"]
    assert any("正式 AI 不可用（降级预警" in str(x) for x in r.timeline)

    # 2) 冷却验证：实跑 evaluate()，2 分钟后（> 1m 短冷却，但 < 10m 硬故障冷却）不重复唤醒 AI，满 11 分钟才重新唤醒
    t_2m = now + timedelta(minutes=2)
    f_eval = pd.DataFrame({
        "datetime": pd.date_range(end=t_2m, periods=25, freq="1min"),
        "open": 14.0, "high": 14.2, "low": 13.9, "close": 14.10, "volume": 1000.0, "amount": 14100.0,
    })
    for s in r.syms.values():
        e.frames[s] = indicators.add(f_eval.copy())
        e.quotes[s] = {"最新价": 14.10, "昨收": 14.0, "涨跌幅": 0.71,
                       "时间": t_2m.strftime("%Y%m%d%H%M%S"), "涨停价": 15.50, "跌停价": 12.70}
    woke = []
    monkeypatch.setattr(e, "wake_ai", lambda rt_obj, op, last, t: woke.append((rt_obj.code, op, t)))
    monkeypatch.setattr(rules, "fired", lambda row: ["脉冲衰竭"])
    e.evaluate(t_2m, allow_ai=True)
    assert woke == []  # 仍在 10 分钟硬故障冷却内，绝不每分钟撞墙

    t_11m = now + timedelta(minutes=11)
    f_eval_11 = pd.DataFrame({
        "datetime": pd.date_range(end=t_11m, periods=25, freq="1min"),
        "open": 14.0, "high": 14.2, "low": 13.9, "close": 14.10, "volume": 1000.0, "amount": 14100.0,
    })
    for s in r.syms.values():
        e.frames[s] = indicators.add(f_eval_11.copy())
        e.quotes[s] = {"最新价": 14.10, "昨收": 14.0, "涨跌幅": 0.71,
                       "时间": t_11m.strftime("%Y%m%d%H%M%S"), "涨停价": 15.50, "跌停价": 12.70}
    e.evaluate(t_11m, allow_ai=True)
    assert len(woke) == 1 and woke[0][:2] == ("002555", "脉冲衰竭")
    # 恢复 t_2m 报价并验证同冷却窗口内再次 AI_UNAVAILABLE 不重复发邮件
    e.quotes["002555"] = {"最新价": 14.10, "时间": t_2m.strftime("%Y%m%d%H%M%S"), "涨停价": 15.50, "跌停价": 12.70}
    e.on_verdict(r, {
        "op": "脉冲衰竭", "side": "SELL_T", "ctx": "", "raw": "",
        "err": "RateLimitError: Error code: 429 - WorkBuddy: 额度已用尽",
        "verdict": brain.Verdict(action="PASS", confidence=0, note="RateLimitError: 429"),
        "stat": {}, "row": pd.Series({**BASE_ROW, "close": 14.10}),
        "asked_at": t_2m, "trigger_price": 14.10, "day": "2026-12-16", "elapsed_ms": 900,
    }, t_2m)
    assert len(sent) == 1  # 未刷屏

    # 3) 人工热切健康模型后，硬故障冷却与降级告警记录立即清零
    e.apply_ai_settings({
        "model": "trae-cn/deepseek-v4.1-flash-max",
        "live_ai_model": "workbuddy-ai/deepseek-v4.1-flash",
        "ai_fallback_model": "mobileclaw/deepseek-v4.1-flash",
    })
    assert r.last_hard_error == {} and r.last_error == {} and r.last_ai_err_warn == {}

    # 4) 切备成功场景：429 触发自动切备至 mobileclaw -> last_hard_error 为 False（保留 1 分钟短冷却），不额外补发降级预警
    sent.clear()
    t_4 = t_2m + timedelta(minutes=1, seconds=1)
    e.quotes["002555"] = {"最新价": 14.10, "时间": t_4.strftime("%Y%m%d%H%M%S"), "涨停价": 15.50, "跌停价": 12.70}
    fut2 = Future()
    fut2.set_result({
        "op": "脉冲衰竭", "side": "SELL_T", "ctx": "", "raw": "",
        "err": "RateLimitError: Error code: 429 - quota exceeded",
        "verdict": brain.Verdict(action="PASS", confidence=0, note="429"),
        "stat": {}, "row": pd.Series({**BASE_ROW, "close": 14.10}),
        "asked_at": t_4 - timedelta(seconds=1), "trigger_price": 14.10, "day": "2026-12-16", "elapsed_ms": 400,
    })
    e.futures.append(("002555", fut2))
    e.collect(t_4)
    assert e.cfg["model"] == "mobileclaw/deepseek-v4.1-flash"
    assert e.cfg["live_ai_model"] == "workbuddy-ai/deepseek-v4.1-flash"  # 正式切备不连坐影子
    assert r.last_hard_error.get("脉冲衰竭") is False
    assert all("AI不可用降级预警" not in m["title"] for m in sent)

    # 5) 瞬时超时场景（非硬故障）：保留短冷却（last_hard_error=False），且发出唯一一次降级预警
    sent.clear()
    r.last_ai_err_warn.clear()
    t_5 = t_2m + timedelta(minutes=3, seconds=30)
    e.quotes["002555"] = {"最新价": 14.10, "时间": t_5.strftime("%Y%m%d%H%M%S"), "涨停价": 15.50, "跌停价": 12.70}
    fut3 = Future()
    fut3.set_result({
        "op": "脉冲衰竭", "side": "SELL_T", "ctx": "", "raw": "",
        "err": "APITimeoutError: Request timed out.",
        "verdict": brain.Verdict(action="PASS", confidence=0, note="timeout"),
        "stat": {}, "row": pd.Series({**BASE_ROW, "close": 14.10}),
        "asked_at": t_5 - timedelta(seconds=30), "trigger_price": 14.10, "day": "2026-12-16", "elapsed_ms": 30000,
    })
    e.futures.append(("002555", fut3))
    e.collect(t_5)
    assert r.last_hard_error.get("脉冲衰竭") is False and r.last_error.get("脉冲衰竭") is True
    assert len(sent) == 1 and "AI不可用降级预警" in sent[0]["title"]
    e.close()
