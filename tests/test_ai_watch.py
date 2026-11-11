"""AI 日内做T助手（按用户设计文档实现）：指标、三个算子、对账、AI 裁判、状态机、推送、网页接口。"""
from __future__ import annotations

import builtins
import copy
import json
from datetime import datetime

import numpy as np
import pandas as pd
import pytest

from quant_orchestrator.watch import brain, engine as eng, history, indicators, journal, notify, rules, settings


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


def _approve(e, side="BUY_T", score=82, now=datetime(2026, 11, 11, 10, 0, 0)):
    r = e.rt["002555"]
    v = brain.Verdict(action=side, confidence=score, target_pct=0.011, stop_pct=0.015, reason="错杀")
    res = {"op": "急跌错杀" if side == "BUY_T" else "脉冲衰竭", "side": side, "ctx": "", "raw": "{}", "err": "",
           "verdict": v, "stat": {"n": 3, "win_rate": 0.67}, "row": {"dev": -0.015, "chg": -0.01, "l_chg": 0.01}}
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
    assert engine.confirm(sid, 15.98, 3000) == "ok"
    assert r.state == "IN_POSITION" and r.position["target"] == pytest.approx(round(15.98 * 1.011, 2))
    engine.quotes["002555"]["最新价"] = 16.16
    engine.manage(datetime(2026, 11, 11, 10, 30))
    assert r.state == "DONE_TODAY"
    assert journal.get_signal(engine.db, sid)["state"] == "止盈"
    assert "止盈" in engine.sent[-1]["title"]


def test_buy_stop_needs_leader_dive(engine):
    r, sid = _approve(engine)
    engine.confirm(sid, 16.0)
    engine.quotes["002555"]["最新价"] = 15.70
    r.row["l_speed5"] = 0.002                      # 龙头没跳水：先不止损
    engine.manage(datetime(2026, 11, 11, 10, 30))
    assert r.state == "IN_POSITION"
    r.row["l_speed5"] = -0.01
    engine.manage(datetime(2026, 11, 11, 10, 31))
    assert r.state == "DONE_TODAY" and journal.get_signal(engine.db, sid)["state"] == "止损"


def test_force_close_at_1452(engine):
    r, sid = _approve(engine)
    engine.confirm(sid, 16.0)
    engine.quotes["002555"]["最新价"] = 16.05
    engine.manage(datetime(2026, 11, 11, 14, 51))
    assert r.state == "IN_POSITION"
    engine.manage(datetime(2026, 11, 11, 14, 52))
    assert r.state == "DONE_TODAY" and journal.get_signal(engine.db, sid)["state"] == "尾盘了结"


def test_dismiss_and_daily_signal_cap(engine):
    r, sid = _approve(engine)
    assert engine.dismiss(sid) == "ok" and r.state == "IDLE"
    assert r.signal_count == 1
    engine.cfg["max_signals_per_day"] = 1
    r.fired = ["急跌错杀"]
    called = []
    engine.wake_ai = lambda *a, **k: called.append(a)
    engine.evaluate(datetime(2026, 11, 11, 10, 10), allow_ai=True)   # 没有分钟数据 → 不会问 AI
    assert called == []


def test_restart_restores_today_counts(engine, tmp_path):
    r, sid = _approve(engine)
    engine.confirm(sid, 16.0)
    e2 = eng.Engine(_cfg(), db=engine.db)
    e2.new_day("2026-11-11")
    assert e2.rt["002555"].signal_count == 1 and e2.rt["002555"].t_count == 1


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


def test_save_push_writes_only_push_section(tmp_path):
    path = tmp_path / "c.json"
    path.write_text(json.dumps({"windows": ["09:35-10:30"], "push": {}}), "utf-8")
    cfg = {"push": {}}
    settings.save_push(cfg, {"feishu_webhook": "https://x"}, path=path)
    on_disk = json.loads(path.read_text("utf-8"))
    assert on_disk["push"]["feishu_webhook"] == "https://x" and on_disk["windows"] == ["09:35-10:30"]
