"""实时AI主判影子通道：不经过三算子、不推送，且迟到结果不能冒充实时判断。"""
from __future__ import annotations

import copy
import json
import threading
from datetime import datetime, timedelta
from types import SimpleNamespace

import pandas as pd

from quant_orchestrator.watch import journal, live_brain, live_journal, notify, settings
from quant_orchestrator.watch import engine as eng

NOW = datetime(2026, 11, 12, 11, 12, 2)


def _cfg():
    cfg = copy.deepcopy(settings.DEFAULT)
    cfg["profiles"] = cfg["profiles"][:1]
    cfg["live_ai_timeout_sec"] = 1
    cfg["live_ai_max_latency_sec"] = 12
    for p in cfg["profiles"]:
        p["historical_thresholds"] = dict(settings.DEFAULT_THRESHOLDS)
        p["calib"] = {}
    return cfg


def _frame(now=NOW, price=37.35):
    return pd.DataFrame({"datetime": [now], "close": [price], "high": [price], "low": [price],
                         "volume": [1000.0], "amount": [price * 1000], "vwap": [36.76],
                         "dev": [0.0161], "chg": [0.0141], "rsi": [87.0], "speed3": [0.0125],
                         "speed5": [0.015], "vol_ratio3": [9.6], "pullback": [0.0], "stabilized": [True]})


def _quote(now=NOW, price=37.35):
    return {"最新价": price, "昨收": 36.83, "涨跌幅": 1.41, "时间": now.strftime("%Y%m%d%H%M%S"),
            "五档": {"买": [[price, 10]], "卖": [[price + 0.01, 10]]}}


def _response(data, usage=None):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(data, ensure_ascii=False)))],
                           usage=usage)


def _client(data, gate=None, calls=None):
    counter = {"n": 0}

    class Chat:
        def create(self, **kwargs):
            if calls is not None:
                calls.append(kwargs)
            if gate:
                gate.wait(timeout=5)
            item = data[min(counter["n"], len(data) - 1)] if isinstance(data, list) else data
            counter["n"] += 1
            return _response(item, SimpleNamespace(prompt_tokens=120, completion_tokens=70, total_tokens=190,
                                                  prompt_cache_hit_tokens=80))
    return lambda: SimpleNamespace(chat=SimpleNamespace(completions=Chat()))


def _raw(version="v1", action="WATCH", direction="SELL_T"):
    return {"market_version": version, "regime": "放量冲高，等待衰竭确认", "action": action, "direction": direction,
            "evidence": ["偏离均线+1.61%", "RSI 87"], "counter_evidence": ["龙头仍强"],
            "confirmation": "随后不能创新高且价格回落", "invalidation": "放量站稳37.35",
            "invalidation_triggered": False, "confidence": 0.78, "horizon_minutes": 15,
            "expected_space_pct": 0.8, "stop_pct": 1.2,
            "memory_update": {"phase": "脉冲高位", "key_levels": [37.35], "active_thesis": "等待衰竭",
                              "last_judgement": "过热观察"}}


def _shadow(tmp_path, data=None, gate=None, calls=None):
    db = journal.conn(tmp_path / "shadow.db")
    cfg = _cfg()
    shadow = live_brain.LiveShadow(cfg, db, client_factory=_client(data or _raw(), gate, calls),
                                   news_provider=lambda: {"002555": []})
    shadow.reset_day("2026-11-12")
    return shadow, db


def _submit(shadow, version="v1", now=NOW, price=37.35):
    p = _cfg()["profiles"][0]
    f = _frame(now, price)
    frames = {role: f for role in ("stock", "leader", "etf", "index")}
    event = live_brain.build_event(now, version, p, _quote(now, price), frames, 45)
    event["_now"] = now
    return shadow.submit("002555", version, event)


def test_verdict_is_not_a_rule_referee_and_bad_direction_fails_closed():
    v = live_brain.parse_verdict(json.dumps(_raw()), "v1")
    assert v.action == "WATCH" and v.direction == "SELL_T" and v.confidence == 0.78
    bad = _raw(action="CANDIDATE", direction="NONE")
    v = live_brain.parse_verdict(json.dumps(bad), "v1")
    assert v.action == "PASS" and "没有有效方向" in v.note
    assert live_brain.parse_verdict("看好后市", "v1").action == "PASS"


def test_every_new_market_version_is_queued_and_duplicates_do_not_cost_tokens(tmp_path):
    gate = threading.Event()
    calls = []
    shadow, _ = _shadow(tmp_path, gate=gate, calls=calls)
    _submit(shadow, "v1")
    assert not _submit(shadow, "v1")
    _submit(shadow, "v2", NOW + timedelta(seconds=3), 37.36)
    assert len(shadow.pending) == 2
    assert shadow.pending_counts()["002555"] == 2
    gate.set()
    for _, _, f in shadow.pending:
        f.result(timeout=5)
    assert len(calls) == 2
    # 第二次携带第一次有序假设所需的sequence，不靠上一网络请求先返回。
    second = json.loads(calls[1]["messages"][1]["content"])
    assert second["event"]["sequence"] == 2 and second["event"]["hypothesis_log"] == []
    shadow.close()


def test_completed_result_is_stored_separately_and_never_pushes(tmp_path):
    shadow, db = _shadow(tmp_path)
    _submit(shadow)
    for _, _, f in shadow.pending:
        f.result(timeout=5)
    quote = _quote()
    out = shadow.collect(NOW + timedelta(milliseconds=700), {"002555": "v1"}, {"002555": quote},
                         lambda q, now: True)
    assert out[0]["current"] and out[0]["eligible"]
    assert out[0]["tokens"]["total_tokens"] == 190
    rows = live_journal.judgements_on(db, "2026-11-12", "002555")
    assert len(rows) == 1 and rows[0]["shadow_only"] == 1 and rows[0]["pushed"] == 0
    assert journal.signals_on(db, "2026-11-12", "002555") == []
    assert shadow.memories["002555"]["phase"] == "脉冲高位"
    assert shadow.thesis_log["002555"][0]["action"] == "WATCH"
    shadow.close()


def test_newer_market_version_does_not_discard_latest_completed_result(tmp_path):
    # 行情每3秒前进一次，模型约7-10秒；只要价格未漂移且未超预算，最新完成判断仍然有效。
    shadow, db = _shadow(tmp_path)
    _submit(shadow)
    for _, _, f in shadow.pending:
        f.result(timeout=5)
    quote = _quote(NOW + timedelta(seconds=3), 37.36)
    out = shadow.collect(NOW + timedelta(seconds=3), {"002555": "v2"}, {"002555": quote},
                         lambda q, now: True)
    assert out[0]["current"] and out[0]["eligible"] and not out[0]["superseded"]
    assert shadow.memories["002555"]["phase"] == "脉冲高位"
    row = live_journal.judgements_on(db, "2026-11-12", "002555")[0]
    assert row["eligible"] and not row["superseded"]
    shadow.close()


def test_newer_completed_judgement_supersedes_older_and_keeps_memory_order(tmp_path):
    calls = []
    shadow, db = _shadow(tmp_path, calls=calls)
    shadow.client_factory = _client([_raw("v1"), _raw("v2")], calls=calls)
    _submit(shadow, "v1")
    _submit(shadow, "v2", NOW + timedelta(seconds=3), 37.36)
    for _, _, f in shadow.pending:
        f.result(timeout=5)
    out = shadow.collect(NOW + timedelta(seconds=3), {"002555": "v2"},
                         {"002555": _quote(NOW + timedelta(seconds=3), 37.36)},
                         lambda q, now: True)
    assert not out[0]["current"] and out[0]["superseded"]
    assert "已有更新的AI判断" in out[0]["invalid_reasons"]
    assert out[1]["current"] and out[1]["eligible"] and not out[1]["superseded"]
    rows = live_journal.judgements_on(db, "2026-11-12", "002555")
    assert len(rows) == 2 and rows[0]["current"] == 1 and rows[1]["current"] == 0
    assert shadow.memories["002555"]["last_version"] == "v2"
    shadow.close()


def test_slow_ai_and_failed_ai_are_visible_not_silently_downsampled(tmp_path):
    shadow, db = _shadow(tmp_path)
    _submit(shadow)
    for _, _, f in shadow.pending:
        f.result(timeout=5)
    out = shadow.collect(NOW + timedelta(seconds=13), {"002555": "v1"}, {"002555": _quote()},
                         lambda q, now: True)
    assert not out[0]["eligible"] and "AI返回超过实时性预算" in out[0]["invalid_reasons"]
    assert shadow.payload()["counts"]["stale"] == 1
    shadow.close()


def test_restart_restores_completed_hypotheses_but_not_live_candidate(tmp_path):
    db = journal.conn(tmp_path / "restart.db")
    result = {"code": "002555", "market_version": "v1", "asked_at": "2026-11-12 11:12:02",
              "returned_at": "2026-11-12 11:12:03", "event": {"profile": {"stock_name": "三七互娱"}},
              "verdict": _raw(), "asked_price": 16.0, "current_price": 16.0,
              "current": True, "eligible": True, "invalid_reasons": []}
    live_journal.add_judgement(db, result)
    shadow = live_brain.LiveShadow(_cfg(), db, news_provider=lambda: {})
    shadow.reset_day("2026-11-12")
    assert shadow.memories["002555"]["phase"] == "脉冲高位"
    assert len(shadow.thesis_log["002555"]) == 1
    assert shadow.counts["002555"]["returned"] == 1 and shadow.counts["002555"]["current"] == 1
    assert shadow.latest == {} and shadow.pending_counts()["002555"] == 0
    shadow.close()


def test_restart_does_not_restore_replay_into_live_memory_or_counts(tmp_path):
    db = journal.conn(tmp_path / "replay-restart.db")
    result = {"code": "002555", "market_version": "v1", "asked_at": "2026-11-12 11:12:02",
              "returned_at": "2026-11-12 11:12:03",
              "event": {"profile": {"stock_name": "三七互娱"}, "source": "replay"},
              "verdict": _raw(), "asked_price": 16.0, "current_price": 16.0,
              "current": True, "eligible": True, "invalid_reasons": []}
    live_journal.add_judgement(db, result)
    shadow = live_brain.LiveShadow(_cfg(), db, news_provider=lambda: {})
    shadow.reset_day("2026-11-12")
    assert shadow.memories["002555"]["phase"] == "开盘前/尚无判断"
    assert shadow.thesis_log["002555"] == []
    assert shadow.counts["002555"]["returned"] == 0
    assert shadow.latest_for("002555")["recent"][0]["source"] == "replay"
    shadow.close()


def test_replay_event_carries_memory_and_has_no_rule_thresholds(tmp_path):
    from quant_orchestrator.watch import replay, history
    frames = {s: pd.DataFrame({"datetime": [pd.Timestamp("2026-11-12 11:12")], "close": [37.35],
                               "high": [37.35], "low": [37.35], "volume": [1000], "amount": [37350]})
              for s in ("600111", "600392", "sh516150", "sh000300")}
    old = history.load_store
    history.load_store = lambda s: frames[s]
    try:
        cfg = _cfg()
        cfg["profiles"][0] = copy.deepcopy(settings.DEFAULT["profiles"][1])
        e = replay.build_replay_event(cfg, "600111", "2026-11-12", "1112",
                                      memory={"phase": "脉冲"}, hypothesis_log=[{"action": "WATCH"}], sequence=2)
    finally:
        history.load_store = old
    assert e["sequence"] == 2 and e["replay_memory"]["phase"] == "脉冲" and e["hypothesis_log"]
    assert "historical_thresholds" not in e["profile"] and "calib" not in e["profile"]


def test_event_contains_history_but_not_operator_admission(tmp_path):
    shadow, _ = _shadow(tmp_path)
    calls = []
    shadow.client_factory = _client(_raw(), calls=calls)
    _submit(shadow)
    for _, _, f in shadow.pending:
        f.result(timeout=5)
    content = json.loads(calls[0]["messages"][1]["content"])
    assert content["event"]["recent_bars"][0]["rsi"] == 87.0
    assert content["event"]["quote"]["最新价"] == 37.35
    assert "触发算子" not in content["event"]
    assert "触发条件明细" not in content["event"]
    assert "触发算子" not in calls[0]["messages"][0]["content"]
    shadow.close()


def _live_engine(tmp_path, monkeypatch, client):
    cfg = _cfg()
    monkeypatch.setattr(eng.history, "load_store", lambda s: None)
    monkeypatch.setattr(eng.feed, "news", lambda *a, **k: [])
    e = eng.Engine(cfg, db=journal.conn(tmp_path / "e.db"))
    e.live_shadow.client_factory = client
    e.new_day("2026-11-12")
    e.trading_day = True
    e.phase = "盘中"
    e.last_quote = __import__("time").time()
    e.last_minutes = __import__("time").time()
    e.quotes = {s: _quote() for s in settings.all_symbols(cfg)}
    e.frames = {s: _frame() for s in settings.all_symbols(cfg)}
    return e


def test_engine_submits_live_even_when_old_rules_do_not_fire(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(notify, "send", lambda *a, **k: sent.append(a) or [])
    e = _live_engine(tmp_path, monkeypatch, _client(_raw("will-be-replaced")))
    monkeypatch.setattr(e, "fetch_quotes", lambda: {s: _quote() for s in settings.all_symbols(e.cfg)})
    monkeypatch.setattr(eng.rules, "evaluate", lambda *a, **k: (_ for _ in ()).throw(AssertionError("不应调用规则")))
    e.submit_live(NOW)
    assert len(e.live_shadow.pending) == 1
    for _, _, f in e.live_shadow.pending:
        f.result(timeout=5)
    e.collect_live(NOW + timedelta(seconds=1))
    payload = e.payload()
    assert payload["live_ai"]["counts"]["returned"] == 1
    assert payload["stocks"][0]["live_ai"]["latest"]["verdict_json"]["action"] == "WATCH"
    assert not sent and journal.signals_on(e.db, "2026-11-12") == []
    e.close()


def test_payload_and_state_expose_shadow_without_formal_signal(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from quant_orchestrator.watch import server
    e = _live_engine(tmp_path, monkeypatch, _client(_raw()))
    e.live_shadow.latest["002555"] = {"id": 1, "verdict_json": _raw(), "current": True, "eligible": True,
                                     "asked_at": "2026-11-12 11:12:02", "returned_at": "2026-11-12 11:12:03"}
    client = TestClient(server.create_app(e.cfg, engine=e, start_engine=False))
    r = client.get("/api/state")
    assert r.status_code == 200
    body = r.json()
    assert body["live_ai"]["push_enabled"] is False and body["live_ai"]["orders_enabled"] is False
    assert body["stocks"][0]["state"] == "IDLE"
    e.close()


def test_forward_grading_uses_only_future_data(tmp_path):
    db = journal.conn(tmp_path / "fwd.db")
    result = {"code": "002555", "market_version": "v1", "asked_at": "2026-11-12 11:12:00",
              "returned_at": "2026-11-12 11:12:01", "event": {"profile": {"stock_name": "三七互娱"}},
              "verdict": _raw(), "asked_price": 10.0, "current_price": 10.0,
              "current": True, "eligible": True, "invalid_reasons": []}
    jid = live_journal.add_judgement(db, result)
    day = pd.DataFrame({"datetime": pd.date_range("2026-11-12 11:12", periods=32, freq="min"),
                        "close": [10 + i * 0.01 for i in range(32)],
                        "high": [10 + i * 0.01 for i in range(32)],
                        "low": [10 - i * 0.01 for i in range(32)]})
    from quant_orchestrator.watch import replay
    from quant_orchestrator.watch import history
    original = history.load_store
    history.load_store = lambda code: day
    try:
        assert replay.grade_forwards(db, date="2026-11-12")["updated"] == 1
    finally:
        history.load_store = original
    row = live_journal.judgements_on(db, "2026-11-12")[0]
    assert row["fwd_5m_favorable_pct"] > 0 and row["fwd_30m_favorable_pct"] > 0
