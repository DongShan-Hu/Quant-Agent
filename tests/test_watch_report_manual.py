"""实盘台账与 AI 虚拟对账分别取样。所有场景使用临时 SQLite 库。"""
import json
from datetime import date, timedelta

import pytest

from quant_orchestrator.watch import costs, journal, settings


@pytest.fixture
def db(tmp_path):
    con = journal.conn(tmp_path / "report.db")
    try:
        yield con
    finally:
        con.close()


def _add(db, **changes):
    day = changes.get("date", date.today().isoformat())
    fields = dict(ts=f"{day} 10:00:00", date=day, code="002555", name="三七互娱",
                  op="急跌错杀", side="BUY_T", price=10.0, shares=2000,
                  approved=1, ai_score=78)
    return journal.add_signal(db, **{**fields, **changes})


def test_manual_markers_do_not_pollute_virtual_results(db):
    # 老信号没有 ai_state，新旧手工记录可能只有其一标记。
    sid = _add(db, graded=1, v_result="止盈", v_net=0.005)
    _add(db, approved=0, ai_score=44, ai_action="PASS")
    _add(db, graded=0)
    _add(db, ai_state="MANUAL", op=None, code="513310", name="ETF", ai_score=100,
         graded=1, v_result="止损", v_net=-0.02, fill_price=10.0, close_price=9.9)
    _add(db, op="手动录单", ai_score=100, graded=0, fill_price=10.0, state="IN_POSITION")
    data = journal.report_data(db)
    assert data["summary"] == {"wakes": 3, "approved": 2, "graded": 1, "ungraded": 1, "manual": 2}
    assert data["system"]["n"] == data["system"]["wins"] == 1
    assert data["system"]["est_pnl"] == pytest.approx(100)
    assert [x["id"] for x in data["today"]["signals"]] == [sid]
    assert [x["id"] for x in data["recent"]] == [sid]
    assert [x["op"] for x in data["by_op"]] == ["急跌错杀"]
    assert [x["code"] for x in data["by_stock"]] == ["002555"]
    assert [x["lo"] for x in data["ai_buckets"]] == [75]
    assert data["real"]["n"] == 1
    fee = costs.round_trip_pct(settings.DEFAULT, 10.0, 2000, code="513310")
    assert data["real"]["total_pnl"] == pytest.approx(-200 - 20000 * fee)


def test_manual_only_report_shows_closed_trade_without_grade(db):
    today = date.today()
    _add(db, date=(today - timedelta(days=1)).isoformat(), graded=1,
         v_result="止盈", v_net=0.005, fill_price=10.0, close_price=10.2)
    _add(db, ai_state="MANUAL", op="手动录单", side="SELL_T", graded=0,
         fill_price=10.0, close_price=9.9, cost_pct=0.002)
    data = journal.report_data(db, since=today.isoformat())
    assert not data["empty"]
    assert data["summary"] == {"wakes": 0, "approved": 0, "graded": 0, "ungraded": 0, "manual": 1}
    assert data["system"]["n"] == data["today"]["stats"]["n"] == 0
    assert data["real"]["n"] == data["real"]["wins"] == 1
    assert data["real"]["total_pnl"] == pytest.approx(160)
    assert data["range"] == {"start": today.isoformat(), "end": today.isoformat(), "days": 1}
    assert data["warning"] is None
    text = journal.report(db, data=data)
    assert "手动录单 1 条" in text and "累计净盈亏 +160.0 元" in text
    assert "置信度" not in text


def test_closed_follow_counts_once_while_virtual_grade_pending(db):
    sid = _add(db, fill_price=10.0, close_price=10.1, graded=0)
    before = journal.report_data(db)
    assert before["summary"]["ungraded"] == 1
    assert before["system"]["n"] == 0
    assert before["real"]["n"] == 1
    journal.update_signal(db, sid, graded=1, v_net=-0.01, v_result="止损")
    after = journal.report_data(db)
    assert after["system"]["sl"] == 1
    assert after["real"] == before["real"]


def test_manual_open_has_no_settled_pnl(db):
    _add(db, ai_state="MANUAL", op="手动录单", fill_price=10.0, state="IN_POSITION",
         graded=1, v_net=-0.01, v_result="止损")
    data = journal.report_data(db)
    assert data["empty"] and data["range"]["days"] == 0
    assert data["system"]["n"] == data["real"]["n"] == 0
    assert data["real"]["total_pnl"] is None
    assert "手动录单 1 条" in journal.report(db, data=data)


def test_manual_signal_accepts_dict_and_sqlite_row(db):
    assert journal.is_manual_signal({"op": "手动录单"})
    assert journal.is_manual_signal({"ai_state": "MANUAL"})
    assert not journal.is_manual_signal({"op": "脉冲衰竭", "fill_price": 12.21})
    assert journal.is_manual_signal(db.execute("SELECT 'MANUAL' AS ai_state").fetchone())
    assert journal.is_manual_signal(db.execute("SELECT '手动录单' AS op").fetchone())
    assert not journal.is_manual_signal(db.execute("SELECT NULL AS ai_state, NULL AS op").fetchone())


def test_report_exit_details_are_optional_and_do_not_change_real_pnl(db):
    detail = {"overnight": True, "exit_price": 9.0}
    sid = _add(db, graded=1, v_net=-0.1, v_result="止损", v_exit_json=json.dumps(detail),
               fill_price=10.0, close_price=10.1, cost_pct=0.002)
    for raw in (None, "", "{", "[]"):
        _add(db, graded=1, v_net=0.001, v_result="止盈", v_exit_json=raw)
    data = journal.report_data(db)
    for items in (data["recent"], data["today"]["signals"]):
        assert len(items) == 5
        assert [item["id"] for item in items if "v_exit" in item] == [sid]
        assert next(item for item in items if item["id"] == sid)["v_exit"] == detail
    assert data["real"]["total_pnl"] == pytest.approx(160)


def test_legacy_readonly_report_without_exit_column(db):
    sid = _add(db, graded=1, v_net=0.005, v_result="止盈")
    columns = [r[1] for r in db.execute("PRAGMA table_info(signals)") if r[1] != "v_exit_json"]
    db.execute(f"CREATE TEMP VIEW signals AS SELECT {','.join(columns)} FROM main.signals")
    db.execute("PRAGMA query_only=ON")
    data = journal.report_data(db)
    assert data["recent"][0]["id"] == sid
    assert "v_exit" not in data["recent"][0]


def test_ungraded_queries_and_report_ignore_the_same_manual_rows(db):
    _add(db, ai_state="MANUAL", date="2026-11-20")
    _add(db, op="手动录单", date="2026-11-23")
    sid = _add(db, date="2026-11-24", op=None)
    assert journal.ungraded_dates(db) == ["2026-11-24"]
    assert [row["id"] for row in journal.ungraded(db)] == [sid]
    assert journal.report_data(db)["summary"]["ungraded"] == 1
