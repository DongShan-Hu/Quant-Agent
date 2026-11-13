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
from quant_orchestrator.watch import brain, engine as eng, history, indicators, journal, llm, notify, rules, settings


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


def test_minute_fetch_falls_back_when_web_host_is_blocked(monkeypatch):
    calls = []

    def fake(url, encoding="utf-8"):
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
    """PDF 的 -1.5% 是硬止损：龙头没跳水也要认亏，不能把亏损拖到尾盘。"""
    r, sid = _approve(engine)
    engine.confirm(sid, 16.0, now=datetime(2026, 11, 11, 10, 0, 30))
    engine.quotes["002555"]["最新价"] = 15.70
    r.row["l_speed5"] = 0.002                      # 龙头还在涨
    engine.manage(datetime(2026, 11, 11, 10, 30))
    assert r.state == "DONE_TODAY" and journal.get_signal(engine.db, sid)["state"] == "止损"


def test_force_close_at_1452(engine):
    r, sid = _approve(engine)
    engine.confirm(sid, 16.0, now=datetime(2026, 11, 11, 10, 0, 30))
    engine.quotes["002555"]["最新价"] = 16.05
    engine.manage(datetime(2026, 11, 11, 14, 51))
    assert r.state == "IN_POSITION"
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
    engine.quotes["002555"]["最新价"] = 16.1          # 0.6% > 0.3% 追价上限
    r, sid = _approve(engine)
    assert r.state == "IDLE"
    assert "漂移" in journal.get_signal(engine.db, sid)["ai_note"]
    engine.quotes["002555"]["最新价"] = 16.0
    r, sid = _approve(engine, fired=[])               # AI 返回时算子已经消失
    assert r.state == "IDLE"
    assert "不再成立" in journal.get_signal(engine.db, sid)["ai_note"]


def test_confirm_uses_actual_fill_notional_for_cost(engine):
    r, sid = _approve(engine)
    assert engine.confirm(sid, 10.0, 1000, now=datetime(2026, 11, 11, 10, 0, 30)) == "ok"
    s = journal.get_signal(engine.db, sid)
    assert s["notional"] == pytest.approx(10000.0)
    assert s["cost_pct"] == pytest.approx(fees.round_trip_pct(10000.0))
    assert s["cost_pct"] > 0.003                      # 比 2 万元默认金额更贵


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
    assert {"cost_pct", "notional", "shares", "ai_state", "asked_at", "ai_ms"} <= cols
    journal.add_signal(c, ts="2026-11-11 10:00:00", date="2026-11-11", code="002555",
                       name="三七互娱", approved=1, graded=0)
    assert "未对账 1 条" in journal.report(c)


def test_grade_date_uses_signal_entry_price(engine, monkeypatch):
    # 触发价 16.0，但当天随后只跌到 15.9：用分钟收盘价当成本会算成 0 附近，
    # 用真实推送价当成本才会算出正确的亏损。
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
                        lambda cfg, fetch=True: (_ for _ in ()).throw(RuntimeError("校准接口挂了")))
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

        def login(self, user, code):
            sent["login"] = (user, code)

        def send_message(self, m):
            sent["to"], sent["subject"] = m["To"], m["Subject"]
            sent["body"] = m.get_content()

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
    assert sent["quit"] is True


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
