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


def test_reconstructed_operators_and_split_checks():
    # op1：ETF在均线下时，若3分钟ETF与龙头已止跌则允许，仍下跌则拒绝
    op1_base = dict(dev=-0.016, rsi=20, e_close=0.99, e_vwap=1.0, e_speed3=0.0006,
                    l_speed3=0.0005, l_speed5=-0.001, stabilized=True)
    assert _fire(**op1_base) == ["急跌错杀"]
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
    assert "QUANT·T0" in html and "chart-dock" in html and "chart-zones" in html and "app.js?v=31" in html and "style.css?v=31" in html
    assert client.get("/static/app.js?v=31").status_code == 200
    assert client.get("/static/style.css?v=31").status_code == 200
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
    from fastapi.testclient import TestClient
    from quant_orchestrator.watch import server

    client = TestClient(server.create_app(engine.cfg, engine=engine, start_engine=False))
    html = client.get("/").text
    assert "unpkg.com" not in html
    assert "/static/vendor/lightweight-charts.standalone.production.js" in html
    assert "全部 (含 PASS)" in html
    assert "全部 (含 WAIT)" not in html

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
        "v.confidence ?? v.score", "l.title || l.code", "l.error || l.detail",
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
    monkeypatch.setattr(eng, "fetch_intraday_minutes", lambda sym: pytest.fail("09:30 前不应抓分钟线"))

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
        "fetch_intraday_minutes",
        lambda sym: (minute_calls.append(sym), _tx_minutes_242("20261111", 4000.0 if "000300" in sym else 10.0))[1],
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
    assert "style.css?v=31" in html and "app.js?v=31" in html
    assert "fixLeftEdge: false" in js
    assert "minimumHeight: 30" in js
    assert "_edgePad" in js and "_buildTimelineSlots" in js and "_renderZones" in js
    assert "fmtShou" in js and "fmtBarAmt" in js and "chart-vol-readout" in js and "分钟成交" in js
    assert "app.layers.volume" in js and "app.layers.vol)" not in js and "app.layers.vol " not in js
    assert "早盘竞价" in js and "尾盘竞价" in js
    assert ".zone-band.pre" in css and ".zone-band.close" in css and ".vol-readout" in css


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
    monkeypatch.setattr(engine, "_deliver", lambda *a, **kw: "ok")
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


def test_settings_ui_separation_and_push_tabs_contract():
    from pathlib import Path

    static_dir = Path("quant_orchestrator/watch/static")
    html = (static_dir / "index.html").read_text(encoding="utf-8")
    js = (static_dir / "app.js").read_text(encoding="utf-8")
    css = (static_dir / "style.css").read_text(encoding="utf-8")

    # 顶栏推送与设置分开，各自具备独立弹窗，同时设置内带通知与 QQ 邮箱标签页
    assert 'id="btn-push"' in html and 'id="btn-settings"' in html and 'id="settings-warn-dot"' in html
    assert 'id="push-modal"' in html and 'id="settings-modal"' in html
    assert html.count("</script>") == 2
    assert 'data-settings-tab="models"' in html and 'data-settings-tab="tokens"' in html and 'data-settings-tab="push"' in html
    assert "#E2E8F0" not in js and "#e2e8f0" not in js.lower()
    assert "renderPushPanelInto" in js and "data-push-key" in js and '"setpush"' in js
    assert "set-live" in js and "set-formal" in js and "set-fb" in js and "renderVendorAndModelSelectors" in js
    assert "/api/llm/overview" in js and "/api/settings/ai" in js and "/api/settings/ai/restore_primary" in js
    assert "选用此厂商" in js and "切换模型" in js and "btn-restore-primary" in js
    assert ".settings-modal-panel" in css and ".quota-card" in css and ".btn-warn-dot" in css
    assert "quota-ring-svg" in js and "storage-bar" in js and "trend-chart-host" in js and "route-flow" in js and "apple-switch" in js
    assert ".quota-ring-svg" in css and ".storage-bar" in css and ".trend-chart-host" in css and ".route-flow" in css and ".apple-switch" in css
    assert "enhanceAppleSelects" in js and "ap-sel-popover" in js and "vendorQuickPillsHtml" in js and "isSettingsDirty" in js
    assert "positionPopover" in js and "onWheel" in js and "overscroll-behavior: contain" in css
    assert "color-scheme: dark" in css and ".ap-sel-popover" in css and ".vendor-pill" in css
    assert "Number(livePxRaw) > 0" in js and "app.js?v=31" in html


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
    assert 'href="/static/favicon.svg?v=31"' in html
    assert 'href="/static/favicon-32.png?v=31"' in html
    assert 'href="/static/apple-touch-icon.png?v=31"' in html
    assert 'class="brand-logo"' in html
    assert client.get("/favicon.ico").status_code == 200
    assert "<svg" in client.get("/static/favicon.svg?v=31").text
    assert client.get("/static/favicon-32.png?v=31").content[:4] == b"\x89PNG"
    assert client.get("/static/apple-touch-icon.png?v=31").content[:4] == b"\x89PNG"
    # LAN unauthenticated browsers may still fetch favicon cleanly before login
    lan_client = TestClient(app, client=("192.168.1.99", 50002))
    assert lan_client.get("/favicon.ico").status_code == 200
    assert lan_client.get("/static/favicon.svg?v=31").status_code == 200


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

    static_resp = client.get("/static/app.js?v=31")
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

    # 1c. Day 1 09:40 之后跌破 -2.0% 宽止损 → 触发隔夜保护止损（亏损封在 -2.0%）
    d1_real_sl = _day([9.85, 9.78], start="2026-11-12 09:39")  # 09:39 忽略，09:40 触发 -2.0%
    o_ov_sl = history.outcome(d0_surv, 0, "BUY_T", 0.011, 0.015, 1452, 0.001,
                              future_days=[d1_real_sl], overnight_sl=0.020, overnight_sl_hm=940, max_hold_days=2)
    assert o_ov_sl["result"] == "止损" and o_ov_sl["overnight"] is True
    assert o_ov_sl["gross"] == pytest.approx(-0.020)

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
    assert e.rt["002555"].overnight_positions == [] and journal.get_signal(db, sid2)["state"] == "止损"
    assert "隔夜护栏止损" in sent[-1]["title"]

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
            attempts.append((host, port, "STARTTLS"))

        def ehlo(self):
            pass

        def starttls(self, context=None):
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
    monkeypatch.setattr(notify.smtplib, "SMTP", FakeStartTLS)
    monkeypatch.setattr(notify.smtplib, "SMTP_SSL", FakeSSL)
    cfg = {"push": {"email_user": "me@qq.com", "email_auth_code": "code16",
                    "email_to": "to@qq.com", "email_smtp_host": "smtp.qq.com", "email_smtp_port": 587}}
    res = notify.send(cfg, notify.plain_message("降级重发", "正文"), only="email")
    assert res[0]["ok"] is True
    assert attempts == [
        ("smtp.qq.com", 587, "STARTTLS"),
        ("smtp.qq.com", 587, "STARTTLS"),
        ("smtp.qq.com", 465, "SSL"),
        ("login", "me@qq.com", "code16"),
        ("sent", "降级重发"),
    ]

    # Auth error fails fast without retrying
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
    from quant_orchestrator.watch import engine as eng_mod, server

    e = eng_mod.Engine(_cfg(), db=journal.conn(tmp_path / "timeout.db"))
    e.new_day("2026-11-16")
    unblock = threading.Event()
    real_wait = eng_mod.wait_futures

    def fake_fetch(tsym):
        if "002555" in tsym:
            unblock.wait(timeout=2.0)
            return None
        return _minutes([10.0, 10.1])

    monkeypatch.setattr(eng_mod, "fetch_intraday_minutes", fake_fetch)
    monkeypatch.setattr(eng_mod, "wait_futures", lambda fs, timeout=None: real_wait(fs, timeout=0.08))
    try:
        out = e.fetch_minutes()
        assert out["002555"] is None
        assert any(v is not None for k, v in out.items() if k != "002555")
    finally:
        unblock.set()
        e.close()

    js = Path("quant_orchestrator/watch/static/app.js").read_text(encoding="utf-8")
    srv = Path("quant_orchestrator/watch/server.py").read_text(encoding="utf-8")
    assert "lastStreamAt" in js and "visibilitychange" in js and "openStream" in js
    assert "仍按规则确认 · 我已成交" in js
    assert ": keepalive" in srv and "_LanAuthMiddleware" in srv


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











