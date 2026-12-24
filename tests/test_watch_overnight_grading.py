"""D-050 隔夜越线计价、虚拟结算和只读复算。行情与数据库均为本地测试样本。"""
import csv
import json
from copy import deepcopy
from datetime import datetime

import pandas as pd
import pytest

from quant_orchestrator.watch import costs, history, journal, regrade, settings
from quant_orchestrator.watch.engine import Engine

D0 = "2026-12-11"
D1 = "2026-12-14"
D2 = "2026-12-15"
SIGNAL = dict(ts=D0 + " 13:17:36", date=D0, code="002594", name="比亚迪", op="脉冲衰竭",
              side="SELL_T", price=73.37, target=72.86, stop=74.21, shares=300, notional=22011.0,
              state="未确认", approved=1, cost_pct=costs.round_trip_pct(settings.DEFAULT, 73.37, 300, code="002594"))
QUOTES = [("09:40:32", 76.57), ("09:39:58", 76.46), ("09:40:01", 76.47),
          ("09:40:08", 76.46), ("09:40:11", 76.46)]


def _bar(date, hm, px, **kw):
    return {"datetime": pd.Timestamp(f"{date} {hm}"), "volume": 1, "open": px,
            "high": px, "low": px, "close": px, **kw}


def _grade(*future, ticks=(), s=SIGNAL, now=D1 + " 15:05:00", cfg=None):
    df = pd.DataFrame([_bar(D0, "13:17", s["price"]), _bar(D0, "14:57", s["price"]), *future])

    def load(code, date):
        assert code == s["code"]
        return [(D1 + " " + t, px) for t, px in ticks] if date == D1 else []

    return history.grade_signal(s, cfg or settings.DEFAULT, df, datetime.fromisoformat(now), load)


def test_snapshot_price_time_and_delays_use_only_observed_quotes():
    day = [_bar(D1, "09:31", 75), _bar(D1, "09:40", 76.47), _bar(D1, "09:41", 76.57)]
    o = _grade(*day, ticks=QUOTES)
    assert o["v_exit"]["ts"] == D1 + " 09:40:01"
    assert o["v_exit"]["stop"] == 74.84 and o["v_exit"]["price"] == 76.47
    assert o["v_exit"]["source"] == "snapshot"
    assert o["net"] * SIGNAL["notional"] == pytest.approx(-963.45672)
    delays = o["v_exit"]["delays"]
    assert delays["10"]["price"] == 76.46 and delays["10"]["ts"].endswith("09:40:11")
    assert delays["10"]["net"] * SIGNAL["notional"] == pytest.approx(-960.45672)
    assert delays["30"]["price"] == 76.57 and delays["30"]["ts"].endswith("09:40:32")
    assert delays["30"]["net"] * SIGNAL["notional"] == pytest.approx(-993.45672)
    assert _grade(*day, ticks=QUOTES, now=D1 + " 09:36:00")["deferred"]
    partial = _grade(*day, ticks=QUOTES, now=D1 + " 09:40:03")
    assert partial["v_exit"]["delays"] == {"10": None, "30": None}


@pytest.mark.parametrize("side,price,stop", [("BUY_T", 9.41, 9.80), ("SELL_T", 10.55, 10.20)])
@pytest.mark.parametrize("snapshot", [True, False])
def test_jump_both_directions(side, price, stop, snapshot):
    s = dict(SIGNAL, price=10., target=10.11 if side == "BUY_T" else 9.89,
             stop=9.85 if side == "BUY_T" else 10.15, side=side, cost_pct=0)
    ticks = [("09:40:00", price)] if snapshot else []
    o = _grade(_bar(D1, "09:41", price), s=s, ticks=ticks)
    assert o["result"] == "止损" and o["net"] == pytest.approx(-abs(price / 10 - 1))
    assert o["v_exit"]["stop"] == stop
    assert o["v_exit"]["source"] == ("snapshot" if snapshot else "minute_open")
    assert o["v_exit"]["ts"].endswith("09:40:00")


def test_no_backdating_spikes_and_no_late_quote_substitution():
    day = [_bar(D1, "09:40", 73.50, high=77), _bar(D1, "09:41", 73.50),
           _bar(D1, "09:42", 72.86)]
    for ticks in ([], [("09:39:58", 76.8), ("09:40:01", 73.50)]):
        assert _grade(*day, ticks=ticks)["result"] == "止盈"
    # 缺失早盘快照时，不能跳过已经先到目标的分钟线。
    o = _grade(_bar(D1, "09:39", 72.80), ticks=[("10:52:32", 78)])
    assert o["result"] == "止盈" and o["source"] == "minute"
    # 同分钟有快照时按先后次序，不用 OHLC 虚构二次触发。
    both = _bar(D1, "09:41", 73.5, low=72, high=77)
    o = _grade(both, ticks=[("09:40:32", 78), ("09:40:02", 72.5)])
    assert o["result"] == "止盈" and o["source"] == "snapshot"
    o = _grade(both)
    assert o["result"] == "止损" and o["v_exit"]["source"] == "minute_stop"
    assert o["v_exit"]["price"] == 74.84 and o["v_exit"]["delays"]["10"] is None


def test_tick_precision_wider_original_stop_and_missing_delays():
    s = dict(SIGNAL, side="BUY_T", price=3.687, stop=3.590, target=3.72, code="513310")
    o = _grade(_bar(D1, "11:30", 3.53), s=s, ticks=[("09:40:04", 3.60), ("11:29:58", 3.53),
                                                   ("12:00:00", 3.80), ("13:00:01", 3.60)])
    assert o["v_exit"]["stop"] == 3.590 and o["v_exit"]["price"] == 3.53
    assert o["v_exit"]["delays"] == {"10": None, "30": None}
    s = dict(s, stop=3.65)
    o = _grade(_bar(D1, "09:41", 3.613), s=s, ticks=[("09:40:10", 3.613), ("09:41:20", 3.612)])
    assert o["v_exit"]["stop"] == 3.613 and o["v_exit"]["delays"]["30"] is None


def test_missing_day_does_not_promote_second_day_or_use_stale_cap(monkeypatch):
    monkeypatch.setattr(history, "is_calendar_open_day", lambda d: d in (D1, D2))
    assert _grade(_bar(D2, "09:31", 72), now=D2 + " 16:00:00")["deferred"]
    assert _grade(_bar(D1, "09:41", 76, volume=0), ticks=[("12:00:01", 78)])["deferred"]
    o = _grade(ticks=QUOTES)
    assert o["v_exit"]["price"] == 76.47 and o["minutes"] is None
    flat = _bar(D1, "15:00", 73.5)
    late = _bar(D2, "14:53", 72)
    o = _grade(flat, _bar(D2, "14:51", 73.5), late, now=D2 + " 15:04:00")
    assert o["deferred"] and o["net"] is None
    o = _grade(flat, _bar(D2, "14:52", 73.5), late, now=D2 + " 15:04:00")
    assert o["result"] == "尾盘了结" and o["gross"] == pytest.approx(1 - 73.50 / 73.37)


def test_precise_target_and_custom_guard_time():
    s = dict(SIGNAL, side="BUY_T", price=10.03, target=10.14, stop=9.90)
    cfg = dict(settings.DEFAULT, overnight_sl_start_at="09:45")
    o = _grade(_bar(D1, "09:41", 9.55), s=s, cfg=cfg, ticks=[("09:40:01", 9.55), ("09:42:01", 10.14)])
    assert o["result"] == "止盈" and o["ts"].endswith("09:42:01")


@pytest.fixture
def local(tmp_path, monkeypatch):
    path = tmp_path / "local.db"
    monkeypatch.setattr(journal, "DB_PATH", path)
    monkeypatch.setattr(journal, "REGRADE_PATH", tmp_path / "grades.json")
    df = pd.DataFrame([_bar(D0, "13:17", 73.37), _bar(D0, "14:57", 73.37), _bar(D1, "09:41", 76.47)])
    monkeypatch.setattr(history, "load_store", lambda code: df)
    db = journal.conn(path)
    for t, px in QUOTES:
        journal.add_snapshots(db, D1 + " " + t, [("002594", px, 0, 100, 0)])
    journal.add_snapshots(db, D1 + " 09:40:00", [("002594", 79, 0, 0, 0), ("002555", 77, 0, 1, 0)])
    yield db
    db.close()


def test_grade_idempotent_never_touches_real_pending_or_pushes(local):
    sid = journal.add_signal(local, **dict(SIGNAL, state="IN_POSITION", fill_price=73.40, exit_meta_json='{"x":1}'))
    manual = journal.add_signal(local, **dict(SIGNAL, ai_state="MANUAL"))
    engine = Engine(deepcopy(settings.DEFAULT), db=local)
    try:
        engine._clock_override = datetime.fromisoformat(D1 + " 15:05:00")
        assert engine.grade_date(D0) == (1, 1)
        s = journal.get_signal(local, sid)
        assert s["state"] == "IN_POSITION" and s["fill_price"] == 73.40 and s["close_price"] is None
        assert s["exit_meta_json"] == '{"x":1}'
        assert s["v_net"] == pytest.approx(1 - 76.47 / 73.37 - SIGNAL["cost_pct"])
        assert json.loads(s["v_exit_json"]) == journal.report_data(local)["recent"][0]["v_exit"]
        assert engine.grade_date(D0) == (0, 0)
        assert journal.get_signal(local, sid) == s
        assert journal.get_signal(local, manual)["graded"] == 0
        assert not journal.push_logs(local)
    finally:
        engine.close()


def test_readonly_regrade_preserves_originals_and_invalidates_changed_records(local, tmp_path, monkeypatch):
    class Clock:
        @staticmethod
        def now():
            return datetime.fromisoformat(D1 + " 16:00:00")

    monkeypatch.setattr(regrade, "datetime", Clock)
    sid = journal.add_signal(local, **SIGNAL, graded=1, v_result="止损", v_net=-0.02152, v_minutes=111)
    journal.add_signal(local, **dict(SIGNAL, approved=0))
    journal.add_signal(local, **dict(SIGNAL, op="手动录单", fill_price=73.37, close_price=73.00))
    original = journal.get_signal(local, sid)
    before = journal.report_data(local)
    out = tmp_path / "compare.csv"
    regrade.export(settings.DEFAULT, out, for_report=True)
    with out.open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    assert [r["范围"] for r in rows] == ["已结", "未放行", "手动录单"]
    assert float(rows[0]["净额差"]) == pytest.approx(-489.78)
    after = journal.report_data(local)
    assert after["real"] == before["real"] and after["original_system"] == before["system"]
    assert after["system"]["est_pnl"] == pytest.approx(-963.45672)
    assert after["recent"][0]["v_exit"]["price"] == 76.47
    assert journal.get_signal(local, sid) == original
    with pytest.raises(FileExistsError):
        regrade.export(settings.DEFAULT, out)
    journal.update_signal(local, sid, stop=74.22)
    assert journal.report_data(local)["system"] == before["system"]


def test_calibration_skips_pending_and_prices_with_same_snapshot(monkeypatch):
    monkeypatch.setattr(history.rules, "evaluate", lambda a, *args: a)
    d = pd.DataFrame([_bar(D0, "13:17", 73.37), _bar(D0, "14:57", 73.37)])
    d = d.assign(day=D0, hm=[1317, 1457], dev=0, chg=0, l_chg=0)
    for op in history.rules.OPS:
        d[f"op_{op}"] = [op == "脉冲衰竭", False]
    th = dict(target_profit_rate=0.007, hard_stop_loss=0.01)
    assert history.replay_events(d, th, settings.DEFAULT, code="002594") == []
    future = pd.DataFrame([_bar(D1, "09:41", 76.57)]).assign(day=D1, hm=941)
    loader = lambda code, date: [(date + " " + t, price) for t, price in QUOTES]
    event, = history.replay_events(d, th, settings.DEFAULT, future, "002594", loader)
    assert event["v_exit"]["price"] == 76.47
    assert event["net"] == pytest.approx(1 - 76.47 / 73.37 - event["cost"])
    assert event["net_limit"] == pytest.approx(1 - 76.47 / 73.37 - event["cost_limit"])
