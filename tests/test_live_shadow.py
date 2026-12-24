"""实时AI主判影子通道：不经过三算子、不推送，且迟到结果不能冒充实时判断。"""
from __future__ import annotations

import copy
import json
import threading

import pytest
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
    shadow, _ = _shadow(tmp_path, data=[_raw("v1"), _raw("v3")], gate=gate, calls=calls)
    assert _submit(shadow, "v1")
    assert not _submit(shadow, "v1")
    # 单票严格单飞：v1 在途期间，v2 与 v3 不得再开并发，仅覆盖 waiting 最新快照（v3）。
    assert _submit(shadow, "v2", NOW + timedelta(seconds=3), 37.36)
    assert _submit(shadow, "v3", NOW + timedelta(seconds=6), 37.37)
    assert len(shadow.pending) == 1
    assert shadow.pending_counts()["002555"] == 1
    assert shadow.waiting_counts()["002555"] == 1

    gate.set()
    shadow.pending[0][2].result(timeout=5)
    # 回收 v1：先更新 memory 与 hypothesis_log，再接力派发 waiting 中的 v3。
    out1 = shadow.collect(NOW + timedelta(seconds=6), {"002555": "v3"},
                          {"002555": _quote(NOW + timedelta(seconds=6), 37.37)},
                          lambda q, now: True)
    assert len(out1) == 1 and out1[0]["event"]["sequence"] == 1
    assert len(shadow.pending) == 1 and shadow.waiting_counts()["002555"] == 0
    shadow.pending[0][2].result(timeout=5)
    out2 = shadow.collect(NOW + timedelta(seconds=7), {"002555": "v3"},
                          {"002555": _quote(NOW + timedelta(seconds=6), 37.37)},
                          lambda q, now: True)
    assert len(calls) == 2
    second = json.loads(calls[1]["messages"][1]["content"])
    assert second["event"]["market_version"] == "v3"
    assert second["event"]["sequence"] == 2
    assert second["memory"]["phase"] == "脉冲高位"
    assert len(second["event"]["hypothesis_log"]) == 1
    assert out2[0]["current"] and out2[0]["market_version"] == "v3"
    shadow.close()


def test_trim_event_keeps_latest_evidence_and_drops_bulk():
    event = {
        "market_version": "v1", "observed_at": "2026-11-12 11:12:02",
        "profile": {"stock_code": "002555", "stock_name": "三七互娱",
                    "anchors": {"leader_code": "002558"}},
        "quote": {"最新价": 37.35, "涨跌幅": 1.41,
                  "五档": {"买": [[37.34, 10], [37.33, 11], [37.32, 12], [37.31, 13]],
                           "卖": [[37.36, 10], [37.37, 11], [37.38, 12], [37.39, 13]]}},
        "anchors": {"stock": {"dev": 0.01612345, "rsi": 87.0}},
        "recent_bars": [{"datetime": f"2026-11-12 10:{i:02d}:00", "close": float(i), "volume": 100 + i}
                        for i in range(45)],
        "news": [["n1", "标题1"], ["n2", "标题2"], ["n3", "标题3"], ["n4", "标题4"]],
        "sequence": 9,
        "hypothesis_log": [{"sequence": i, "action": "WATCH", "extra": "drop"} for i in range(10)],
    }
    memory = {"phase": "p", "key_levels": [37.35], "active_thesis": "a",
              "last_judgement": "l", "date": "drop"}
    out = live_brain._trim_event(event, memory, 10)
    assert out["event"]["bars_schema"] == live_brain.BARS_SCHEMA
    assert len(out["event"]["recent_bars"]) == 10
    first_bar = out["event"]["recent_bars"][0].split("|")
    assert first_bar[0] == "10:35" and float(first_bar[1]) == 35.0
    assert len(out["event"]["book"]["买"]) == 3
    assert out["event"]["book"]["bid_ratio"] == 0.5
    assert len(out["event"]["news"]) == 3
    assert len(out["event"]["hypothesis_log"]) == 4
    assert "extra" not in out["event"]["hypothesis_log"][0]
    assert out["memory"] == {"phase": "p", "key_levels": [37.35], "active_thesis": "a",
                             "last_judgement": "l"}


def test_trim_event_losslessly_preserves_all_decision_fields():
    event = {
        "market_version": "v_lossless", "observed_at": "2026-11-13 10:11:02",
        "sequence": 7,
        "profile": {"stock_code": "600111", "stock_name": "北方稀土",
                    "anchors": {"leader_code": "600392", "sector_etf": "sh516150"}},
        "quote": {"最新价": 36.62, "昨收": 36.62, "今开": 36.4, "涨跌幅": 0.0,
                  "最高": 36.75, "最低": 36.2, "成交量_手": 12345, "成交额_万": 4520.5,
                  "五档": {"买": [[36.61, 300], [36.60, 200], [36.59, 100]],
                           "卖": [[36.62, 100], [36.63, 100], [36.64, 100]]}},
        "anchor_quotes": {"leader": {"最新价": 22.15, "涨跌幅": 1.25}},
        "anchors": {"stock": {"dev": 0.0063, "rsi": 74.2}, "leader": {"pullback": -0.0085}, "etf": {"speed5": -0.0007}},
        "recent_bars": [{
            "datetime": "2026-11-13 10:11:00", "close": 36.62, "high": 36.68, "low": 36.60,
            "volume": 5000, "vwap": 36.391, "dev": 0.0063, "chg": 0.0, "rsi": 74.2,
            "speed3": 0.0012, "speed5": 0.0025, "vol_ratio3": 1.85, "pullback": -0.0035,
        }],
        "news": [["2026-11-13 09:50", "稀土价格稳中偏强"]],
        "hypothesis_log": [{"sequence": 6, "asked_at": "2026-11-13 10:10:02", "action": "WATCH",
                            "direction": "SELL_T", "regime": "冲高等待回落", "invalidation": "放量突破36.75",
                            "invalidation_triggered": False, "current": True}],
    }
    mem = {"phase": "脉冲高位", "key_levels": [36.75, 36.39], "active_thesis": "等确认", "last_judgement": "观察"}
    trimmed = live_brain._trim_event(event, mem, 10)["event"]
    cols = trimmed["bars_schema"].split("|")
    vals = trimmed["recent_bars"][0].split("|")
    parsed = dict(zip(cols, vals))
    assert parsed["t"] == "10:11" and float(parsed["c"]) == 36.62
    assert float(parsed["vwap"]) == 36.391 and float(parsed["dev%"]) == 0.63
    assert float(parsed["pb%"]) == -0.35 and float(parsed["rsi"]) == 74.2
    assert float(parsed["s3%"]) == 0.12 and float(parsed["s5%"]) == 0.25 and float(parsed["vr3"]) == 1.85
    assert trimmed["quote"]["成交量_手"] == 12345 and trimmed["book"]["bid_ratio"] == pytest.approx(600 / 900, abs=0.01)
    assert trimmed["anchor_quotes"]["leader"]["最新价"] == 22.15
    assert trimmed["anchors"]["etf"]["speed5"] == -0.0007
    assert trimmed["hypothesis_log"][0]["inv"] == "放量突破36.75" and trimmed["news"][0][1] == "稀土价格稳中偏强"


def test_trim_mode_sends_compressed_event_but_full_protocol(tmp_path):
    cfg = _cfg()
    cfg["live_ai_prompt_mode"] = "trim"
    cfg["live_ai_trim_bars"] = 8
    calls = []
    db = journal.conn(tmp_path / "trim.db")
    shadow = live_brain.LiveShadow(cfg, db, client_factory=_client(_raw(), calls=calls),
                                   news_provider=lambda: {"002555": []})
    shadow.reset_day("2026-11-12")
    frame = pd.concat([_frame(NOW + timedelta(minutes=i), 37.0 + i / 100) for i in range(20)],
                      ignore_index=True)
    frames = {role: frame for role in ("stock", "leader", "etf", "index")}
    event = live_brain.build_event(NOW, "v1", cfg["profiles"][0], _quote(), frames, 45)
    event["_now"] = NOW
    assert shadow.submit("002555", "v1", event)
    for _, _, fut in shadow.pending:
        fut.result(timeout=5)
    sent = json.loads(calls[0]["messages"][1]["content"])
    assert "memory" in sent and "event" in sent
    assert len(sent["event"]["recent_bars"]) == 8
    assert sent["event"]["market_version"] == "v1"
    assert "hypothesis_log" in sent["event"]
    assert calls[0]["messages"][0]["content"] == live_brain.SYSTEM_PROMPT
    shadow.close()


def test_payload_reports_model_and_prompt_mode(tmp_path):
    shadow, _ = _shadow(tmp_path)
    payload = shadow.payload()
    assert payload["prompt_mode"] == "full"
    assert payload["model"] == shadow.cfg["live_ai_model"]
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
    from concurrent.futures import Future

    shadow, db = _shadow(tmp_path)
    # 构造并发完成与跨批乱序场景：seq=2 先收割，迟到的 seq=1 必须被全局单调序列拦截（D-005）。
    f2, f1 = Future(), Future()
    ev1 = live_brain.build_event(NOW, "v1", _cfg()["profiles"][0], _quote(), {"stock": _frame()}, 45)
    ev1["sequence"] = 1
    ev2 = live_brain.build_event(NOW + timedelta(seconds=3), "v2", _cfg()["profiles"][0],
                                 _quote(NOW + timedelta(seconds=3), 37.36), {"stock": _frame()}, 45)
    ev2["sequence"] = 2
    v2 = _raw("v2")
    v2["memory_update"]["phase"] = "新阶段v2"
    v1 = _raw("v1")
    v1["memory_update"]["phase"] = "旧阶段v1"
    f2.set_result({"code": "002555", "market_version": "v2", "asked_at": ev2["observed_at"],
                   "event": ev2, "memory": {}, "messages": [], "raw": json.dumps(v2),
                   "error": "", "tokens": {}, "verdict": v2, "elapsed_ms": 500})
    f1.set_result({"code": "002555", "market_version": "v1", "asked_at": ev1["observed_at"],
                   "event": ev1, "memory": {}, "messages": [], "raw": json.dumps(v1),
                   "error": "", "tokens": {}, "verdict": v1, "elapsed_ms": 900})

    shadow.pending = [("002555", "v2", f2)]
    out2 = shadow.collect(NOW + timedelta(seconds=4), {"002555": "v2"},
                          {"002555": _quote(NOW + timedelta(seconds=3), 37.36)}, lambda q, now: True)
    assert out2[0]["current"] and out2[0]["eligible"] and not out2[0]["superseded"]
    assert shadow.memories["002555"]["last_version"] == "v2"

    # 迟到结果 seq=1 另一批到达：绝不可覆盖 current / memory / latest！
    shadow.pending = [("002555", "v1", f1)]
    out1 = shadow.collect(NOW + timedelta(seconds=5), {"002555": "v2"},
                          {"002555": _quote(NOW + timedelta(seconds=3), 37.36)}, lambda q, now: True)
    assert not out1[0]["current"] and out1[0]["superseded"] and not out1[0]["eligible"]
    assert "已有更新的AI判断" in out1[0]["invalid_reasons"]
    assert shadow.memories["002555"]["last_version"] == "v2"
    assert shadow.memories["002555"]["phase"] == "新阶段v2"
    assert shadow.latest["002555"]["market_version"] == "v2"
    rows = live_journal.judgements_on(db, "2026-11-12", "002555")
    assert len(rows) == 2 and rows[0]["current"] == 0 and rows[1]["current"] == 1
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
    # SELL_T 在收盘上涨时，真实到期收盘收益应诚实为负，不再拿最低点的 MFE 伪装正收益（D-005）
    assert row["fwd_5m_pct"] < 0 and row["fwd_30m_pct"] < 0


def test_pass_none_direction_is_never_scored_by_grade_forwards(tmp_path):
    from quant_orchestrator.watch import replay, history
    db = journal.conn(tmp_path / "pass.db")
    pass_v = _raw(action="PASS", direction="NONE")
    live_journal.add_judgement(db, {
        "code": "002555", "market_version": "vp", "asked_at": "2026-11-12 11:12:00",
        "returned_at": "2026-11-12 11:12:01", "event": {"profile": {"stock_name": "三七互娱"}},
        "verdict": pass_v, "asked_price": 10.0, "current_price": 10.0,
        "current": True, "eligible": False, "invalid_reasons": [],
    })
    day = pd.DataFrame({"datetime": pd.date_range("2026-11-12 11:12", periods=32, freq="min"),
                        "close": [10 + i * 0.01 for i in range(32)],
                        "high": [10 + i * 0.01 for i in range(32)],
                        "low": [10 - i * 0.01 for i in range(32)]})
    orig = history.load_store
    history.load_store = lambda code: day
    try:
        res = replay.grade_forwards(db, date="2026-11-12")
    finally:
        history.load_store = orig
    assert res["updated"] == 0
    row = live_journal.judgements_on(db, "2026-11-12")[0]
    assert row["fwd_5m_pct"] is None and row["fwd_15m_pct"] is None and row["fwd_30m_pct"] is None


def test_fingerprint_strips_5level_flicker_and_3sec_clock_drift():
    frames = {"stock": _frame()}
    q_base = _quote()
    # 同分钟仅秒级轮询 + 二三档挂单零散加减手数：不应生成伪新版本（D-012）
    q_flicker = copy.deepcopy(q_base)
    q_flicker["时间"] = NOW.strftime("%Y%m%d%H%M") + "05"
    q_flicker["五档"]["买"] = [[37.35, 10], [37.34, 888], [37.33, 999]]
    q_flicker["五档"]["卖"] = [[37.36, 5], [37.37, 200], [37.38, 300]]
    v1 = live_brain.market_fingerprint("002555", q_base, frames)
    v2 = live_brain.market_fingerprint("002555", q_flicker, frames)
    assert v1 == v2

    # 真实价格变动 / 买一卖一失衡反转 / 下一分钟到达 -> 立刻生成新版本
    q_flip = copy.deepcopy(q_base)
    q_flip["最新价"] = 37.36
    assert live_brain.market_fingerprint("002555", q_flip, frames) != v1

    q_book_flip = copy.deepcopy(q_base)
    q_book_flip["五档"]["卖"] = [[37.36, 500], [37.37, 100], [37.38, 100]]
    assert live_brain.market_fingerprint("002555", q_book_flip, frames) != v1


def test_circuit_breaker_backoff_on_429_3x_non_json_and_manual_reset(tmp_path):
    from concurrent.futures import Future
    shadow, _ = _shadow(tmp_path)

    # 1. 429 立即进入 30s 退避冷却，阻止连环撞库（D-006）
    f429 = Future()
    ev = live_brain.build_event(NOW, "v1", _cfg()["profiles"][0], _quote(), {"stock": _frame()}, 45)
    ev["sequence"] = 1
    f429.set_result({"code": "002555", "market_version": "v1", "asked_at": ev["observed_at"],
                     "event": ev, "memory": {}, "messages": [], "raw": "",
                     "error": "RateLimitError: Error code: 429",
                     "tokens": {}, "verdict": live_brain.LiveVerdict(market_version="v1", note="429").to_dict(),
                     "elapsed_ms": 100})
    shadow.pending = [("002555", "v1", f429)]
    shadow.collect(NOW, {"002555": "v1"}, {"002555": _quote()}, lambda q, now: True)
    st = shadow.breaker_status(NOW + timedelta(seconds=5))
    assert st["tripped"] is True and 20 <= st["remaining_sec"] <= 30
    assert not _submit(shadow, "v2", NOW + timedelta(seconds=5), 37.36)

    # 手动解除后立即恢复
    shadow.reset_breaker()
    assert not shadow.breaker_status(NOW + timedelta(seconds=6))["tripped"]

    # 2. 连续 3 次非 JSON 输出同样触发退避熔断
    for i in range(1, 4):
        f_bad = Future()
        e_i = {**ev, "sequence": i + 1}
        v_bad = live_brain.parse_verdict("not json", f"vb{i}")
        f_bad.set_result({"code": "002555", "market_version": f"vb{i}", "asked_at": ev["observed_at"],
                          "event": e_i, "memory": {}, "messages": [], "raw": "not json",
                          "error": "", "tokens": {}, "verdict": v_bad.to_dict(), "elapsed_ms": 200})
        shadow.pending = [("002555", f"vb{i}", f_bad)]
        shadow.collect(NOW + timedelta(seconds=10 + i), {"002555": f"vb{i}"}, {"002555": _quote()}, lambda q, now: True)
    assert shadow.breaker_status(NOW + timedelta(seconds=15))["tripped"] is True
    shadow.close()


def test_reset_day_recovers_max_sequence_beyond_60_and_dynamic_news_and_feed_lock(tmp_path, monkeypatch):
    from quant_orchestrator.watch import feed
    import pytest as _pt  # ensure pytest import exists

    db = journal.conn(tmp_path / "seq.db")
    for s in range(1, 76):
        live_journal.add_judgement(db, {
            "code": "002555", "market_version": f"v{s}", "asked_at": "2026-11-12 10:00:00",
            "returned_at": "2026-11-12 10:00:01", "event": {"profile": {"stock_name": "三七互娱"}, "sequence": s},
            "verdict": _raw(), "asked_price": 10.0, "current_price": 10.0,
            "current": s == 75, "eligible": False, "invalid_reasons": [],
        })

    seen_news_codes = []
    monkeypatch.setattr(feed, "news", lambda c, hours=24, limit=5: seen_news_codes.append(c) or [(NOW, f"news-{c}")])
    cfg = _cfg()
    shadow = live_brain.LiveShadow(cfg, db)
    shadow.reset_day("2026-11-12")
    assert shadow.sequence["002555"] == 75

    # 动态追加 600111 后，_refresh_news 不得停留在初始化时的旧代码闭包（D-009）
    p2 = copy.deepcopy(settings.DEFAULT["profiles"][1])
    cfg["profiles"].append(p2)
    shadow._refresh_news(NOW)
    if shadow._news_future:
        shadow._news_future.result(timeout=5)
    shadow._refresh_news(NOW + timedelta(seconds=1))
    assert "600111" in seen_news_codes
    shadow.close()


def test_feed_news_does_not_cache_failures(monkeypatch):
    from quant_orchestrator.watch import feed
    with feed._news_lock:
        feed._news_cache.clear()
    calls = {"n": 0}

    class FakeAk:
        @staticmethod
        def stock_news_em(symbol):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("boom")
            return pd.DataFrame({"发布时间": [datetime.now().strftime("%Y-%m-%d %H:%M:%S")], "新闻标题": ["利好消息"]})

    import sys
    monkeypatch.setitem(sys.modules, "akshare", FakeAk)
    assert feed.news("999999", ttl=900) == []
    # 失败后第二次立刻重试不应被 900s 假缓存拦死（D-009）
    res = feed.news("999999", ttl=900)
    assert len(res) == 1 and res[0][1] == "利好消息"


def test_live_shadow_records_model_and_token_dashboard(tmp_path):
    cfg = _cfg()
    cfg["model"] = "marvis/gpt-4o"
    cfg["live_ai_model"] = "marvis/gpt-4o"
    db = journal.conn(tmp_path / "tok.db")
    shadow = live_brain.LiveShadow(cfg, db, client_factory=_client(_raw()), news_provider=lambda: {"002555": []})
    shadow.reset_day("2026-11-12")
    assert _submit(shadow, "v1", NOW) is True
    shadow.pool.shutdown(wait=True)
    recs = shadow.collect(NOW + timedelta(seconds=1), {"002555": "v1"}, {"002555": _quote()}, lambda q, n: True)
    assert len(recs) == 1
    assert recs[0]["model"] == "marvis/gpt-4o"

    # 再补一条 429 限流错误记录验证 token_dashboard 的模型分组与 quota_errors 统计
    live_journal.add_judgement(db, {
        "code": "002555", "market_version": "v2", "asked_at": "2026-11-12 11:13:00",
        "returned_at": "2026-11-12 11:13:01", "model": "codex/gpt-5.3-codex",
        "event": {"profile": {"stock_name": "三七互娱"}, "sequence": 2},
        "verdict": _raw(), "asked_price": 37.35, "current_price": 37.35,
        "error": "RateLimitError: 429 too many requests", "tokens": {"prompt_tokens": 50, "completion_tokens": 0, "total_tokens": 50},
        "ai_ms": 120, "current": False, "eligible": False, "invalid_reasons": ["AI调用失败"],
    })
    dash = live_journal.token_dashboard(db, "2026-11-12", days=7)
    assert dash["today_live"]["calls"] == 2
    assert dash["today_live"]["errors"] == 1
    assert dash["today_live"]["quota_errors"] == 1
    assert dash["today_live"]["total_tokens"] == 240
    assert dash["today_live"]["cache_hit_tokens"] == 80
    by_m = {r["model"]: r for r in dash["by_model"]}
    assert by_m["marvis/gpt-4o"]["calls"] == 1 and by_m["marvis/gpt-4o"]["total_tokens"] == 190
    assert by_m["codex/gpt-5.3-codex"]["quota_errors"] == 1
    shadow.close()


def test_live_shadow_auto_failover_on_429_and_stale_worker_guard(tmp_path):
    cfg = _cfg()
    cfg["ai_base_url"] = "http://127.0.0.1:3425/v1"
    cfg["model"] = "marvis/gpt-4o"
    cfg["live_ai_model"] = "marvis/gpt-4o"
    cfg["ai_fallback_enabled"] = True
    cfg["ai_fallback_base_url"] = "http://127.0.0.1:3425/v1"
    cfg["ai_fallback_model"] = "codex/gpt-5.3-codex"

    db = journal.conn(tmp_path / "failover.db")
    events = []
    shadow = live_brain.LiveShadow(
        cfg, db,
        client_factory=_client(_raw()),
        on_failover=lambda info: events.append(info),
    )
    shadow.reset_day("2026-11-12")

    # 1) 旧并发请求先入队并拿到旧模型快照，但稍后在新模型切好之后才以 429 完成 -> 不应污染新模型熔断器
    # 2) 当下模型 marvis/gpt-4o 遇到 429 -> 自动切换到 codex/gpt-5.3-codex 且不触发退避熔断
    with shadow._lock:
        info = shadow._update_breaker_locked(
            NOW,
            {"model": "marvis/gpt-4o", "base_url": "http://127.0.0.1:3425/v1", "error": "Error code: 429"},
            {"action": "PASS", "note": "Error code: 429"},
        )
    assert info is not None
    assert info["from_live_model"] == "marvis/gpt-4o"
    assert info["to_model"] == "codex/gpt-5.3-codex"
    assert cfg["live_ai_model"] == "codex/gpt-5.3-codex"
    assert cfg["model"] == "codex/gpt-5.3-codex"
    assert shadow._cooldown_until is None

    # 滞后旧请求（仍标注 marvis/gpt-4o）报错返回，必须被 stale guard 忽略，不得把 codex 熔断
    with shadow._lock:
        stale_info = shadow._update_breaker_locked(
            NOW + timedelta(seconds=1),
            {"model": "marvis/gpt-4o", "base_url": "http://127.0.0.1:3425/v1", "error": "Error code: 429"},
            {"action": "PASS", "note": "Error code: 429"},
        )
        assert stale_info is None
        assert shadow._cooldown_until is None
        assert shadow._consecutive_failures == 0

        # 3) 已在备用模型 codex/gpt-5.3-codex 上又遇 429 -> 不会死循环，按 D-006 正常熔断退避
        again_info = shadow._update_breaker_locked(
            NOW + timedelta(seconds=2),
            {"model": "codex/gpt-5.3-codex", "base_url": "http://127.0.0.1:3425/v1", "error": "Error code: 429"},
            {"action": "PASS", "note": "Error code: 429"},
        )
        assert again_info is None
        assert shadow._cooldown_until is not None
        assert "退避暂停" in shadow._cooldown_reason

    # 通过 collect() 真实异步路径验证 on_failover 在释放 _lock 后被调用
    shadow2 = live_brain.LiveShadow(
        {**_cfg(), "ai_base_url": "http://127.0.0.1:3425/v1", "model": "marvis/gpt-4o", "live_ai_model": "marvis/gpt-4o",
         "ai_fallback_enabled": True, "ai_fallback_base_url": "http://127.0.0.1:3425/v1", "ai_fallback_model": "codex/gpt-5.3-codex"},
        db,
        client_factory=lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("Error code: 429 quota")),
        news_provider=lambda: {"002555": []},
        on_failover=lambda fo: events.append(fo),
    )
    shadow2.reset_day("2026-11-12")
    assert _submit(shadow2, "v2", NOW + timedelta(seconds=5)) is True
    shadow2.pool.shutdown(wait=True)
    recs2 = shadow2.collect(NOW + timedelta(seconds=6), {"002555": "v2"}, {"002555": _quote()}, lambda q, n: True)
    assert len(recs2) == 1
    assert len(events) == 1 and events[0]["to_model"] == "codex/gpt-5.3-codex"
    assert shadow2.cfg["live_ai_model"] == "codex/gpt-5.3-codex"
    assert shadow2.breaker_status(NOW + timedelta(seconds=6))["tripped"] is False
    shadow.close()
    shadow2.close()


def test_d037_timeout_wave_dedup_no_false_failover_and_smart_throttle(tmp_path, monkeypatch):
    """D-037：并发同波超时合并防误熔断、3独立波次才切备、workers=2生效、90s智能节流+三路异动直通。"""
    monkeypatch.setenv("MAGPIE_API_KEY", "local")
    db = journal.conn(tmp_path / "d037.db")

    # 1) 并发同波超时合并计数 + 前2波短退避不切备 + 第3波独立超时才切备（正式裁判纹丝不动）
    cfg = {
        **_cfg(),
        "ai_base_url": "http://127.0.0.1:3425/v1",
        "ai_api_key_env": "MAGPIE_API_KEY",
        "model": "trae-cn/deepseek-v4.1-flash-max",
        "live_ai_model": "codex/gpt-6-luna",
        "ai_fallback_enabled": True,
        "ai_fallback_base_url": "http://127.0.0.1:3425/v1",
        "ai_fallback_api_key_env": "MAGPIE_API_KEY",
        "ai_fallback_model": "auto/deepseek-v4.1-flash",
        "live_ai_workers": 2,
        "live_ai_timeout_sec": 45,
        "live_ai_max_latency_sec": 45,
        "live_ai_timeout_wave_sec": 20,
        "live_ai_failover_timeout_waves": 3,
        "live_ai_min_interval_sec": 90,
        "live_ai_fast_move_pct": 0.0035,
    }
    sent_payloads = []

    def _fake_factory():
        class _Client:
            class chat:
                class completions:
                    @staticmethod
                    def create(**kwargs):
                        sent_payloads.append(kwargs["messages"])
                        class _Msg:
                            content = json.dumps(_raw())
                        class _Choice:
                            message = _Msg()
                        class _Usage:
                            prompt_tokens = 100
                            completion_tokens = 20
                            total_tokens = 120
                        class _Resp:
                            choices = [_Choice()]
                            usage = _Usage()
                        return _Resp()
        return _Client()

    shadow = live_brain.LiveShadow(cfg, db, client_factory=_fake_factory, news_provider=lambda: {"002555": []})
    shadow.reset_day("2026-11-23")
    assert shadow.workers == 2  # 不再被强拉到 4

    timeout_res = {
        "model": "codex/gpt-6-luna",
        "base_url": "http://127.0.0.1:3425/v1",
        "error": "APITimeoutError: Request timed out.",
    }
    timeout_v = {"action": "PASS", "note": "APITimeoutError: Request timed out."}

    # 第 1 波：同一秒/5秒内 4 个并发超时全部合并计为第 1 波，仅短退避 15s，绝不切备！
    with shadow._lock:
        for dt_s in (0, 0, 1, 5):
            fo = shadow._update_breaker_locked(NOW + timedelta(seconds=dt_s), timeout_res, timeout_v)
            assert fo is None
        assert shadow._timeout_waves == 1
        assert shadow.cfg["live_ai_model"] == "codex/gpt-6-luna"
        assert shadow.breaker_status(NOW + timedelta(seconds=5))["tripped"] is True
        assert shadow.breaker_status(NOW + timedelta(seconds=5))["remaining_sec"] <= 15

        # 第 2 波独立超时（+25s >= 20s）：短退避 30s，仍不切备
        fo2 = shadow._update_breaker_locked(NOW + timedelta(seconds=25), timeout_res, timeout_v)
        assert fo2 is None
        assert shadow._timeout_waves == 2
        assert shadow.cfg["live_ai_model"] == "codex/gpt-6-luna"
        assert shadow.breaker_status(NOW + timedelta(seconds=26))["remaining_sec"] <= 30

        # 中间若有 1 次成功返回，波次立刻清零
        fo_ok = shadow._update_breaker_locked(
            NOW + timedelta(seconds=60),
            {"model": "codex/gpt-6-luna", "base_url": "http://127.0.0.1:3425/v1", "error": ""},
            {"action": "WATCH", "note": ""},
        )
        assert fo_ok is None and shadow._timeout_waves == 0

        # 真正连续 3 个独立超时波次（+100s, +130s, +165s）才切备至 auto/deepseek-v4.1-flash，正式裁判不变
        assert shadow._update_breaker_locked(NOW + timedelta(seconds=100), timeout_res, timeout_v) is None
        assert shadow._update_breaker_locked(NOW + timedelta(seconds=130), timeout_res, timeout_v) is None
        fo3 = shadow._update_breaker_locked(NOW + timedelta(seconds=165), timeout_res, timeout_v)
        assert fo3 is not None and fo3["to_model"] == "auto/deepseek-v4.1-flash"
        assert shadow.cfg["live_ai_model"] == "auto/deepseek-v4.1-flash"
        assert shadow.cfg["model"] == "trae-cn/deepseek-v4.1-flash-max"

    # 2) 90s 智能节流 + 三路异动直通车（价格>=0.35% / 规则触发_urgent / CANDIDATE态）
    shadow.reset_day("2026-11-23")
    t0 = NOW
    # 首次无冷却，直接派发并完成回收
    assert _submit(shadow, "v1", t0, 10.00) is True
    for _, _, fut in shadow.pending:
        fut.result(timeout=5)
    shadow.collect(t0 + timedelta(seconds=5), {"002555": "v1"}, {"002555": _quote(t0 + timedelta(seconds=5), 10.00)}, lambda q, n: True)
    # 30s 后微动 +0.10% (10.01 < 0.35%) -> 被 90s 节流拦截，计入 throttled
    assert _submit(shadow, "v2", t0 + timedelta(seconds=30), 10.01) is False
    assert shadow.payload(t0 + timedelta(seconds=30))["counts"]["throttled"] >= 1
    assert shadow.payload(t0 + timedelta(seconds=30))["min_interval_sec"] == 90.0

    # 40s 后突然价格异动 +0.50% (10.05 >= 0.35%) -> 突破 90s 冷却秒发直通！
    assert _submit(shadow, "v3", t0 + timedelta(seconds=40), 10.05) is True
    for _, _, fut in shadow.pending:
        fut.result(timeout=5)
    shadow.collect(t0 + timedelta(seconds=45), {"002555": "v3"}, {"002555": _quote(t0 + timedelta(seconds=45), 10.05)}, lambda q, n: True)

    # 60s 后无价格大动（10.06），但硬规则触发 _urgent=True -> 秒发直通且不向 LLM 泄露 _urgent
    ev_u = live_brain.build_event(t0 + timedelta(seconds=60), "v4", cfg["profiles"][0], _quote(t0 + timedelta(seconds=60), 10.06), {"stock": _frame()}, 45)
    ev_u["_now"] = t0 + timedelta(seconds=60)
    ev_u["_urgent"] = True
    assert shadow.submit("002555", "v4", ev_u) is True
    for _, _, fut in shadow.pending:
        fut.result(timeout=5)
    assert "_urgent" not in sent_payloads[-1][1]["content"]
    shadow.collect(t0 + timedelta(seconds=65), {"002555": "v4"}, {"002555": _quote(t0 + timedelta(seconds=65), 10.06)}, lambda q, n: True)

    # 满 90s 后（t0 + 160s > 65s + 90s）即使无大波动也恢复正常轮巡放行
    assert _submit(shadow, "v5", t0 + timedelta(seconds=160), 10.07) is True
    for _, _, fut in shadow.pending:
        fut.result(timeout=5)
    shadow.collect(t0 + timedelta(seconds=165), {"002555": "v5"}, {"002555": _quote(t0 + timedelta(seconds=165), 10.07)}, lambda q, n: True)

    # 上一条有效结论为 CANDIDATE 时，10s 内无视冷却直接直通紧盯
    shadow.latest["002555"] = {"current": True, "verdict": {"action": "CANDIDATE", "direction": "BUY_T"}}
    assert _submit(shadow, "v6", t0 + timedelta(seconds=175), 10.07) is True
    shadow.close()


def test_d038_urgent_rising_edge_and_cooldown_prevents_throttle_bypass(tmp_path, monkeypatch):
    """D-038：规则持续触发期间不得击穿 90s 节流（LiveShadow 冷却防抖 + Engine 上升沿检测双保险）。"""
    from quant_orchestrator.watch import engine as eng, history

    monkeypatch.setenv("MAGPIE_API_KEY", "local")
    monkeypatch.setattr(history, "load_store", lambda s: None)
    db = journal.conn(tmp_path / "d038_urgent.db")
    cfg = {
        **_cfg(),
        "trade_cal_path": None,
        "live_ai_min_interval_sec": 90,
        "live_ai_fast_move_pct": 0.0035,
        "live_ai_urgent_cooldown_sec": 30,
        "live_ai_workers": 2,
    }

    def _fake_factory():
        class _Client:
            class chat:
                class completions:
                    @staticmethod
                    def create(**kwargs):
                        class _Msg:
                            content = json.dumps(_raw())
                        class _Choice:
                            message = _Msg()
                        class _Usage:
                            prompt_tokens = 100
                            completion_tokens = 20
                            total_tokens = 120
                        class _Resp:
                            choices = [_Choice()]
                            usage = _Usage()
                        return _Resp()
        return _Client()

    # 1) LiveShadow 层：连续 _urgent=True 在 30s 冷却内不重复击穿 90s 节流，满 30s 后再次允许
    shadow = live_brain.LiveShadow(cfg, db, client_factory=_fake_factory, news_provider=lambda: {"002555": []})
    shadow.reset_day("2026-11-23")
    t0 = NOW
    assert _submit(shadow, "u0", t0, 10.00) is True
    for _, _, fut in shadow.pending:
        fut.result(timeout=5)
    shadow.collect(t0 + timedelta(seconds=5), {"002555": "u0"}, {"002555": _quote(t0 + timedelta(seconds=5), 10.00)}, lambda q, n: True)

    def _submit_u(ver, ts, px):
        ev = live_brain.build_event(ts, ver, cfg["profiles"][0], _quote(ts, px), {"stock": _frame()}, 45)
        ev["_now"] = ts
        ev["_urgent"] = True
        return shadow.submit("002555", ver, ev)

    assert _submit_u("u1", t0 + timedelta(seconds=15), 10.00) is True
    for _, _, fut in shadow.pending:
        fut.result(timeout=5)
    shadow.collect(t0 + timedelta(seconds=20), {"002555": "u1"}, {"002555": _quote(t0 + timedelta(seconds=20), 10.00)}, lambda q, n: True)

    # 仅过 10s (< 30s urgent 冷却) 再送 _urgent=True，应被节流拦下！
    assert _submit_u("u2", t0 + timedelta(seconds=25), 10.00) is False
    # 过 35s (>= 30s urgent 冷却，相对 t0+15s) 再送 _urgent=True，允许直通
    assert _submit_u("u3", t0 + timedelta(seconds=50), 10.00) is True
    # 在途请求未完成期间：先来一笔满冷却后的 _urgent=True 落入 waiting，3s 后再来普通快照覆盖 waiting，
    # 应保留 _urgent=True 标记，确保 collect() 时立即派发而非被 90s 节流丢弃
    ev_u4 = live_brain.build_event(t0 + timedelta(seconds=85), "u4", cfg["profiles"][0], _quote(t0 + timedelta(seconds=85), 10.00), {"stock": _frame()}, 45)
    ev_u4["_now"] = t0 + timedelta(seconds=85)
    ev_u4["_urgent"] = True
    assert shadow.submit("002555", "u4", ev_u4) is True
    assert shadow.waiting["002555"][1].get("_urgent") is True
    ev_u5 = live_brain.build_event(t0 + timedelta(seconds=88), "u5", cfg["profiles"][0], _quote(t0 + timedelta(seconds=88), 10.00), {"stock": _frame()}, 45)
    ev_u5["_now"] = t0 + timedelta(seconds=88)
    ev_u5["_urgent"] = False
    assert shadow.submit("002555", "u5", ev_u5) is True
    assert shadow.waiting["002555"][0] == "u5"
    assert shadow.waiting["002555"][1].get("_urgent") is True
    for _, _, fut in shadow.pending:
        fut.result(timeout=5)
    shadow.close()

    # 2) Engine.submit_live 上升沿保护：r.fired 持续为 ["脉冲衰竭"] 时仅首轮置 _urgent=True，后续全为 False
    e = eng.Engine(cfg, db=journal.conn(tmp_path / "d038_eng.db"))
    e.new_day("2026-11-23")
    e.trading_day = True
    r = e.rt["002555"]
    ts_base = datetime(2026, 11, 23, 13, 20, 0)
    f = _frame(10.00)
    f["datetime"] = pd.date_range(end=ts_base, periods=len(f), freq="1min")
    for s in r.syms.values():
        e.frames[s] = f
        e.quotes[s] = _quote(ts_base, 10.00)
    seen_urgent = []
    monkeypatch.setattr(e.live_shadow, "submit", lambda code, ver, ev: seen_urgent.append(bool(ev.get("_urgent"))) or True)

    r.fired = ["脉冲衰竭"]
    e.submit_live(ts_base)                             # 上升沿 -> True
    e.submit_live(ts_base + timedelta(seconds=10))     # 持续触发 -> False
    e.submit_live(ts_base + timedelta(seconds=45))     # 即使已过 30s 冷却，只要未归零重触发仍是 False
    r.fired = []
    e.submit_live(ts_base + timedelta(seconds=50))     # 归零 -> False
    r.fired = ["脉冲衰竭"]
    e.submit_live(ts_base + timedelta(seconds=55))     # 距上次 True 仅 55s >= 30s -> 再次上升沿 True
    assert seen_urgent == [True, False, False, False, True]
    e.close()


def test_d045_shadow_inflight_timeout_merge_and_degraded_alert(tmp_path, monkeypatch):
    """D-045：早于上波超时已发出的重叠在途超时合并为同波不误切备、403/404立刻切备、无备胎高错率单次告警。"""
    from quant_orchestrator.watch import engine as eng, history, notify

    monkeypatch.setenv("MAGPIE_API_KEY", "local")
    monkeypatch.setattr(history, "load_store", lambda s: None)
    db = journal.conn(tmp_path / "d045_shadow.db")

    # 1) 复现 2026-12-04 09:33~09:34 63秒三连超时：Req2 在 Req1 超时前已发出，必须合并入第1波，绝不 63 秒误切备！
    cfg = {
        **_cfg(),
        "ai_base_url": "http://127.0.0.1:3425/v1",
        "ai_api_key_env": "MAGPIE_API_KEY",
        "model": "workbuddy/minimax-m4",
        "live_ai_model": "codex/gpt-6-luna",
        "ai_fallback_enabled": True,
        "ai_fallback_base_url": "http://127.0.0.1:3425/v1",
        "ai_fallback_api_key_env": "MAGPIE_API_KEY",
        "ai_fallback_model": "workbuddy-ai/deepseek-v4.1-flash",
        "live_ai_timeout_wave_sec": 60,
        "live_ai_failover_timeout_waves": 3,
    }
    shadow = live_brain.LiveShadow(cfg, db, news_provider=lambda: {"002555": []})
    shadow.reset_day("2026-12-04")
    base_res = {
        "model": "codex/gpt-6-luna",
        "base_url": "http://127.0.0.1:3425/v1",
        "error": "APITimeoutError: Request timed out.",
    }
    tv = {"action": "PASS", "note": "APITimeoutError: Request timed out."}
    with shadow._lock:
        # Req1: asked 09:32:31, timed out 09:33:16 -> Wave 1
        r1 = {**base_res, "asked_at": "2026-12-04 09:32:31"}
        assert shadow._update_breaker_locked(datetime(2026, 12, 4, 9, 33, 16), r1, tv) is None
        assert shadow._timeout_waves == 1
        # Req2: asked 09:33:11 (<= 09:33:16, already in flight!), timed out 09:33:56 -> merged into Wave 1!
        r2 = {**base_res, "asked_at": "2026-12-04 09:33:11"}
        assert shadow._update_breaker_locked(datetime(2026, 12, 4, 9, 33, 56), r2, tv) is None
        assert shadow._timeout_waves == 1
        # Req3: asked 09:33:34, timed out 09:34:19 (+63s >= 60s) -> Wave 2 (NOT Wave 3!)
        r3 = {**base_res, "asked_at": "2026-12-04 09:33:34"}
        assert shadow._update_breaker_locked(datetime(2026, 12, 4, 9, 34, 19), r3, tv) is None
        assert shadow._timeout_waves == 2
        assert shadow.cfg["live_ai_model"] == "codex/gpt-6-luna"  # 未误切备！
        # Req4: 真正独立的第3波（asked 09:34:50 > 09:34:19, timed out 09:35:35 +76s >= 60s）才切备
        r4 = {**base_res, "asked_at": "2026-12-04 09:34:50"}
        fo = shadow._update_breaker_locked(datetime(2026, 12, 4, 9, 35, 35), r4, tv)
        assert fo is not None and fo["to_model"] == "workbuddy-ai/deepseek-v4.1-flash"
        assert shadow.cfg["model"] == "workbuddy/minimax-m4"  # 正式裁判不受影响

    # 2) 403 model unticked 立即切备
    shadow.cfg["live_ai_model"] = "trae-cn/deepseek-v4.1-flash-max"
    shadow.cfg["ai_fallback_model"] = "workbuddy-ai/deepseek-v4.1-flash"
    with shadow._lock:
        r403 = {
            "model": "trae-cn/deepseek-v4.1-flash-max",
            "base_url": "http://127.0.0.1:3425/v1",
            "error": "PermissionDeniedError: Error code: 403 - model unticked",
        }
        fo403 = shadow._update_breaker_locked(datetime(2026, 12, 9, 10, 0, 0), r403, {"action": "PASS", "note": ""})
        assert fo403 is not None and fo403["to_model"] == "workbuddy-ai/deepseek-v4.1-flash"
    shadow.close()

    # 3) 复现 2026-12-09 codearts 46.6% 高错率且无备胎可切（live_ai_model == ai_fallback_model）：
    #    错误与成功交替出现导致连续波次不断清零，但近 20 次错误率 >= 40% 时仍须精准触发且仅触发 1 次降级告警！
    sent = []
    monkeypatch.setattr(notify, "send", lambda c, msg, only=None: sent.append(msg) or [])
    cfg_deg = {
        **cfg,
        "trade_cal_path": None,
        "live_ai_model": "codearts/deepseek-v4.1-flash-1017",
        "ai_fallback_model": "codearts/deepseek-v4.1-flash-1017",
    }
    e = eng.Engine(cfg_deg, db=journal.conn(tmp_path / "d045_deg.db"))
    e.new_day("2026-12-09")
    t_base = datetime(2026, 12, 9, 10, 0, 0)
    with e.live_shadow._lock:
        for i in range(24):
            t_i = t_base + timedelta(seconds=i * 30)
            is_err = (i % 2 == 1)  # 50% 交替超时，连续波次始终 <= 1
            res_i = {
                "model": "codearts/deepseek-v4.1-flash-1017",
                "base_url": "http://127.0.0.1:3425/v1",
                "asked_at": (t_i - timedelta(seconds=25)).strftime("%Y-%m-%d %H:%M:%S"),
                "error": "APITimeoutError: Request timed out." if is_err else "",
            }
            v_i = {"action": "PASS", "note": "timeout"} if is_err else {"action": "WATCH", "note": ""}
            assert e.live_shadow._update_breaker_locked(t_i, res_i, v_i) is None
        pending_deg = list(e.live_shadow._pending_degraded)
        e.live_shadow._pending_degraded.clear()
    assert len(pending_deg) == 1  # 同日同模型严格只报警 1 次
    assert pending_deg[0]["error_rate"] >= 0.40 and pending_deg[0]["window_n"] == 20
    e._handle_live_degraded(pending_deg[0])
    assert len(sent) == 1
    assert "实时影子模型持续异常" in sent[0]["title"]
    assert any("实时影子持续异常" in str(x) for x in e.rt["002555"].timeline)
    e.close()


def test_d051_shadow_502_econnreset_wave_debounce(tmp_path, monkeypatch):
    """D-051：502 ECONNRESET 等瞬时网络/5xx错误按时间波次防抖，短阵3连瞬断不误切备；3波独立故障才切且不连坐正式。"""
    monkeypatch.setenv("MAGPIE_API_KEY", "local")
    db = journal.conn(tmp_path / "d051_502.db")
    cfg = {
        **_cfg(),
        "ai_base_url": "http://127.0.0.1:3425/v1",
        "ai_api_key_env": "MAGPIE_API_KEY",
        "model": "trae-cn/deepseek-v4.1-flash-max",
        "live_ai_model": "workbuddy-ai/deepseek-v4.1-flash",
        "ai_fallback_enabled": True,
        "ai_fallback_base_url": "http://127.0.0.1:3425/v1",
        "ai_fallback_api_key_env": "MAGPIE_API_KEY",
        "ai_fallback_model": "mobileclaw/deepseek-v4.1-flash",
        "live_ai_timeout_wave_sec": 60,
        "live_ai_failover_timeout_waves": 3,
    }
    shadow = live_brain.LiveShadow(cfg, db, news_provider=lambda: {"002555": []})
    shadow.reset_day("2026-12-23")
    err_502 = "InternalServerError: Error code: 502 - WorkBuddy AI: ECONNRESET: The socket connection was closed unexpectedly"
    base_res = {
        "model": "workbuddy-ai/deepseek-v4.1-flash",
        "base_url": "http://127.0.0.1:3425/v1",
        "error": err_502,
    }
    tv = {"action": "PASS", "note": err_502}

    with shadow._lock:
        # 复现 2026-12-23 15:00:02：10秒内连续 3 次 502 ECONNRESET 合并为第 1 波，短退避不切备
        t0 = datetime(2026, 12, 23, 14, 59, 55)
        assert shadow._update_breaker_locked(t0, {**base_res, "asked_at": "2026-12-23 14:59:50"}, tv) is None
        assert shadow._update_breaker_locked(t0 + timedelta(seconds=3), {**base_res, "asked_at": "2026-12-23 14:59:52"}, tv) is None
        assert shadow._update_breaker_locked(t0 + timedelta(seconds=7), {**base_res, "asked_at": "2026-12-23 14:59:58"}, tv) is None
        assert shadow._timeout_waves == 1
        assert shadow.cfg["live_ai_model"] == "workbuddy-ai/deepseek-v4.1-flash"
        assert "网络/5xx瞬断" in shadow._cooldown_reason

        # 70 秒后第 2 波独立 502：升至第 2 波，仍不切备
        t1 = t0 + timedelta(seconds=70)
        assert shadow._update_breaker_locked(t1, {**base_res, "asked_at": "2026-12-23 15:00:55"}, tv) is None
        assert shadow._timeout_waves == 2
        assert shadow.cfg["live_ai_model"] == "workbuddy-ai/deepseek-v4.1-flash"

        # 任一次成功立即清零波次
        ok_res = {"model": "workbuddy-ai/deepseek-v4.1-flash", "base_url": "http://127.0.0.1:3425/v1", "error": ""}
        assert shadow._update_breaker_locked(t1 + timedelta(seconds=35), ok_res, {"action": "WATCH", "note": ""}) is None
        assert shadow._timeout_waves == 0 and shadow._consecutive_failures == 0

        # 真正连续 3 个独立 502 波次（间隔 >= 60s）才切备至 mobileclaw，且正式裁判 trae-cn 纹丝不动
        b0 = datetime(2026, 12, 23, 14, 10, 0)
        assert shadow._update_breaker_locked(b0, {**base_res, "asked_at": "2026-12-23 14:09:50"}, tv) is None
        assert shadow._update_breaker_locked(b0 + timedelta(seconds=70), {**base_res, "asked_at": "2026-12-23 14:11:00"}, tv) is None
        fo = shadow._update_breaker_locked(b0 + timedelta(seconds=140), {**base_res, "asked_at": "2026-12-23 14:12:10"}, tv)
        assert fo is not None and fo["to_model"] == "mobileclaw/deepseek-v4.1-flash"
        assert "网络/5xx瞬断" in fo["reason"]
        assert shadow.cfg["live_ai_model"] == "mobileclaw/deepseek-v4.1-flash"
        assert shadow.cfg["model"] == "trae-cn/deepseek-v4.1-flash-max"

        # 原始 401 字符串仍触发立即切备
        shadow.cfg["live_ai_model"] = "codearts/deepseek-v4.1-flash-1017"
        shadow.cfg["ai_fallback_model"] = "mobileclaw/deepseek-v4.1-flash"
        fo401 = shadow._update_breaker_locked(
            b0 + timedelta(seconds=200),
            {"model": "codearts/deepseek-v4.1-flash-1017", "base_url": "http://127.0.0.1:3425/v1",
             "error": "Error code: 401 - unauthorized"},
            {"action": "PASS", "note": ""},
        )
        assert fo401 is not None and fo401["to_model"] == "mobileclaw/deepseek-v4.1-flash"
    shadow.close()




