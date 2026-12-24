"""QUANT·SWING V2.2 全量单元与 P0/P1 审计回归测试集。"""
from __future__ import annotations

import copy
from datetime import datetime
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from quant_orchestrator.swing import (
    ai_judge,
    backtest,
    engine as engine_mod,
    exit_rules,
    indicators,
    market_data,
    regime as regime_mod,
    rules,
    scanner,
    server,
    settings,
    storage,
    strategies,
)


def _make_cfg() -> dict:
    cfg = copy.deepcopy(settings.DEFAULT)
    cfg["ai_enabled"] = False
    cfg["push_enabled"] = False
    return cfg


def _make_daily_df(closes: list[float], vols: list[float] | None = None, one_word_last_ld: bool = False) -> pd.DataFrame:
    n = len(closes)
    dates = pd.bdate_range("2026-06-01", periods=n).strftime("%Y-%m-%d").tolist()
    vols = vols or [1e7] * n
    rows = []
    for i, c in enumerate(closes):
        prev = closes[i - 1] if i > 0 else c
        o = prev
        h = max(o, c) * 1.01
        lo = min(o, c) * 0.99
        if one_word_last_ld and i == n - 1:
            o = h = lo = c
        rows.append({"date": dates[i], "open": o, "high": h, "low": lo, "close": c, "volume": vols[i]})
    return pd.DataFrame(rows)


def test_symbol_and_mainboard_helpers():
    assert settings.tc_symbol("sh000001") == "sh000001"
    assert settings.tc_symbol("sz399107") == "sz399107"
    assert settings.tc_symbol("002467") == "sz002467"
    assert settings.tc_symbol("600111") == "sh600111"
    assert settings.is_main_board("002467")
    assert settings.is_main_board("600519")
    assert not settings.is_main_board("300750")
    assert not settings.is_main_board("688981")
    assert not settings.is_main_board("830799")


def test_benchmark_deviation_exact_limit_and_suspension_alignment():
    # P2：3.00 -> 3.29 (+9.67%) 不应误判涨停，3.00 -> 3.30 (+10%) 才是涨停
    df_low = _make_daily_df([3.00, 3.29, 3.00, 3.30])
    ind_low = indicators.compute_daily_indicators(df_low)
    assert int(ind_low.iloc[1]["is_lu"]) == 0
    assert int(ind_low.iloc[3]["is_lu"]) == 1

    closes = [10.0] * 20
    for i in range(10, 20):
        closes[i] = round(closes[i - 1] * 1.06, 3)
    df = _make_daily_df(closes)
    b_closes = [3000.0] * 10 + [3000.0 * (1.01 ** (i - 9)) for i in range(10, 20)]
    bdf = _make_daily_df(b_closes)
    bmap = indicators.prepare_benchmark_map(bdf)
    ind = indicators.compute_daily_indicators(df, bench_map=bmap)
    last = ind.iloc[-1]
    raw_10d = closes[-1] / closes[-11] - 1.0
    bench_10d = b_closes[-1] / b_closes[-11] - 1.0
    assert abs(float(last["dev_10d"]) - (raw_10d - bench_10d)) < 1e-4
    assert abs(float(last["base_roll_next_10d_chg"]) - float(ind.iloc[-10]["chg"])) < 1e-6


def test_strategy_vetoes_st_word_boundary_and_suspension():
    cfg = _make_cfg()
    base_feat = {
        "close": 7.0, "volume": 5e7, "chg": -0.0996, "lu_5d": 3, "lu_10d": 5, "lu_20d": 6, "ld_5d": 1,
        "is_lu": False, "is_ld": True, "is_one_word_ld": False,
        "vol_ratio": 0.29, "ret_5d": 0.25, "dev_10d": 0.62, "dev_10d_prev": 0.94, "dev_30d": 1.1,
        "base_roll_next_10d_chg": 0.10, "ma5": 7.1, "ma10": 6.5, "ma20": 5.8, "ma_bull": True,
        "dist_ma5": -0.014, "dist_ma10": 0.077, "dist_ma20": 0.20,
        "macd_above_zero_shrinking": False, "high_10d": 7.8, "high_20d": 7.8,
        "days_since_lu": 1, "overhead_supply_pct": 0.12, "ma5_amount_yi": 18.0, "is_double_top": False,
    }
    # 1. 正常高分入选
    c_good = strategies.evaluate_premarket_candidate(base_feat, "002467", "二六三", "通信服务", cfg, circ_mv_yi=95.0, regime_state="PASS")
    assert c_good is not None and c_good["strategy"] == "B_anti_nuke" and c_good["quant_score"] >= 90.0

    # 2. P1：英文 TEST/FIRST/LIST/BEST 标题绝不误杀为 ST！
    c_en = strategies.evaluate_premarket_candidate(
        base_feat, "002467", "二六三", "通信服务", cfg, circ_mv_yi=95.0,
        news_titles=["公司通过AI TEST测试进入FIRST梯队LIST榜单"], regime_state="PASS",
    )
    assert c_en is not None

    # 3. 真实 *ST 风险标题正确排雷
    c_st = strategies.evaluate_premarket_candidate(
        base_feat, "002467", "二六三", "通信服务", cfg, circ_mv_yi=95.0,
        news_titles=["公司股票将被实施*ST风险警示"], regime_state="PASS",
    )
    assert c_st is None

    # 4. P1：停牌股 volume=0 硬剔除（不吃缩量加分）
    feat_halt = dict(base_feat, volume=0.0, vol_ratio=0.0)
    assert strategies.evaluate_premarket_candidate(feat_halt, "002467", "二六三", "通信服务", cfg, circ_mv_yi=95.0, regime_state="PASS") is None

    # 5. 国光电器放量派发与一字死封仍淘汰
    assert strategies.evaluate_premarket_candidate(dict(base_feat, vol_ratio=2.53, dev_10d_prev=0.75), "002045", "国光电器", "消费电子", cfg, circ_mv_yi=100.0, regime_state="PASS") is None
    assert strategies.evaluate_premarket_candidate(dict(base_feat, is_one_word_ld=True), "002467", "二六三", "通信服务", cfg, circ_mv_yi=95.0, regime_state="PASS") is None


def test_p0_6_regime_fail_closed_and_p0_3_rescan_preserves_freeze(tmp_path: Path):
    cfg = _make_cfg()
    # P0-6：空快照必须 Fail-Closed 返回 FREEZE + data_ok=False，绝不默认 PASS！
    reg_empty = regime_mod.evaluate_market_regime(
        {}, cfg, indices={"sh000001": {"chg": 0.0}}, bank_chg=0.0, trade_date="2026-12-24",
    )
    assert reg_empty["state"] == "FREEZE"
    assert reg_empty["data_ok"] is False

    # P0-6：基准指数日线缺失必须 Fail-Closed 返回 bench_ok=False, sz_above_ma20=False
    _, bflags = scanner._compute_bench_flags({})
    assert bflags["bench_ok"] is False and bflags["sz_above_ma20"] is False

    # P0-3：同日重扫通过 get_prev_regime(snap_date) 读昨日计数，绝不清零 FREEZE！
    st = storage.SwingStore(path=tmp_path / "reg.db")
    st.save_regime({"date": "2026-12-23", "state": "REDUCE", "consec_bear": 1, "consec_panic": 0})
    st.save_regime({"date": "2026-12-24", "state": "FREEZE", "consec_bear": 2, "consec_panic": 0})
    prev_r = st.get_prev_regime("2026-12-24")
    assert prev_r is not None and prev_r["date"] == "2026-12-23" and prev_r["consec_bear"] == 1


def test_p0_1_and_p0_5_limit_down_pry_tick_window_and_anchor_momentum():
    cfg = _make_cfg()
    item_b = {
        "code": "002467", "name": "二六三", "sector": "通信服务", "strategy": "B_anti_nuke",
        "status": "ACTIVE", "ai_verdict": "PASS", "entry_low_pct": -0.10, "entry_high_pct": -0.065,
        "max_pos_pct": 0.30, "is_defensive": False,
        "anchors": [{"code": "000555", "name": "神州信息"}],
    }
    spot_b = {
        "代码": "002467", "最新价": 6.30, "昨收": 7.00, "今开": 6.35, "最高": 6.45, "最低": 6.30,
        "涨停价": 7.70, "跌停价": 6.30, "vwap_est": 6.34, "卖一量": 80, "卖一价": 6.30,
        "外盘_手": 1400, "内盘_手": 1000, "委比": -0.95, "cum_active_buy_ratio": 0.99,
    }
    # 1. P0-1：小封单（100手→80手）即使跌停板上外盘=100%，绝不能触发假撬板！
    tiny_ticks = [
        {"ts": 100.0, "px": 6.30, "out_vol": 1000, "in_vol": 1000, "ask1_vol": 100},
        {"ts": 130.0, "px": 6.30, "out_vol": 1400, "in_vol": 1000, "ask1_vol": 80},
    ]
    live_good_anchor = {
        "002467": spot_b,
        "000555": {"代码": "000555", "最新价": 12.60, "昨收": 12.50, "今开": 12.20, "最低": 12.00, "vwap_est": 12.35},
    }
    assert rules.evaluate_intraday_entry(item_b, spot_b, tiny_ticks, live_good_anchor, [], "PASS", "09:47", cfg) is None

    # 2. P1：高开+6%跳水至+2%（低于今开与均价）的锚点绝不判为共振！
    diving_anchor = {
        "000555": {"代码": "000555", "最新价": 12.75, "昨收": 12.50, "今开": 13.25, "最低": 12.70, "vwap_est": 13.00},
    }
    cnt_div, _ = rules.evaluate_anchor_resonance(item_b["anchors"], diving_anchor)
    assert cnt_div == 0

    # 3. P0-1 正例：真实大封单（10000手→6500手，吃单2205万 > 150万，递减35%）+ 真锚点共振 → 触发 BUY！
    spot_big = dict(spot_b, 卖一量=6500)
    big_ticks = [
        {"ts": 100.0, "px": 6.30, "out_vol": 1000, "in_vol": 1000, "ask1_vol": 10000},
        {"ts": 160.0, "px": 6.30, "out_vol": 4500, "in_vol": 1000, "ask1_vol": 6500},
    ]
    sig = rules.evaluate_intraday_entry(item_b, spot_big, big_ticks, live_good_anchor, [], "PASS", "09:47", cfg)
    assert sig is not None and sig["direction"] == "BUY" and sig["seal_decay_rate"] == 0.35

    # 4. P0-5：过期 >120s 的历史 Tick 自动被排除；增量 <250 手时 active_flow_valid=False
    stale_ticks = [
        {"ts": 10.0, "px": 6.30, "out_vol": 0, "in_vol": 0, "ask1_vol": 50000},
        {"ts": 300.0, "px": 6.60, "out_vol": 50, "in_vol": 10, "ask1_vol": 0},
    ]
    m_stale = rules.compute_microstructure(stale_ticks, dict(spot_b, 最新价=6.60, 外盘_手=50, 内盘_手=10), cfg=cfg)
    assert m_stale["active_flow_valid"] is False
    assert m_stale["seal_decay_rate"] == 0.0  # 不被 290s 前旧跌停 Tick 误算为 1.0！

    # 5. P1：09:20-09:26 虚拟竞价优先读取 买一价==卖一价（今开=0 时不失效）
    auc_spot = {"昨收": 10.0, "今开": 0.0, "最新价": 10.0, "买一价": 9.40, "卖一价": 9.40, "委比": 0.0}
    item_a = dict(item_b, strategy="A_deep_dip", entry_low_pct=-0.085, entry_high_pct=-0.040)
    sig_auc = rules.evaluate_intraday_entry(item_a, auc_spot, [], {}, [], "PASS", "09:22", cfg)
    assert sig_auc is not None and sig_auc["direction"] == "AUCTION_READY" and sig_auc["trigger_px"] == 9.40

    # 6. 14:35 后硬锁
    assert rules.evaluate_intraday_entry(item_b, spot_big, big_ticks, live_good_anchor, [], "PASS", "14:36", cfg) is None


def test_p0_1_sealed_limit_up_never_false_exits_and_calendar_expiry():
    cfg = _make_cfg()
    pos = {
        "id": 1, "code": "002467", "name": "二六三", "sector": "通信服务", "strategy": "A_deep_dip",
        "state": "OPEN", "entry_date": "2026-12-22", "entry_px": 10.00, "remaining_shares": 5000,
        "stop_loss_px": 9.45, "take_profit_px": 10.75, "key_resistance": 10.80, "t1_key_level": 10.10,
        "max_hold_days": 1, "is_defensive": False, "alerts_sent": [],
    }
    # P0-1 关键回归：稳封涨停板（px==11.00）所有成交计为 100% 内盘（Δout=0, Δin=500 → abr=0.0）
    # 绝不能误报 LU_FRAGILE_EXIT 或 TARGET_TP！
    sealed_ticks = [
        {"ts": 100.0, "px": 11.00, "out_vol": 1000, "in_vol": 1000, "ask1_vol": 0},
        {"ts": 130.0, "px": 11.00, "out_vol": 1000, "in_vol": 1500, "ask1_vol": 0},
    ]
    sp_sealed_lu = {
        "最新价": 11.00, "昨收": 10.0, "今开": 10.5, "最高": 11.0, "最低": 10.4,
        "涨停价": 11.0, "跌停价": 9.0, "vwap_est": 10.8, "外盘_手": 1000, "内盘_手": 1500,
    }
    a_sealed = exit_rules.evaluate_position_exit(pos, sp_sealed_lu, sealed_ticks, "2026-12-23", "10:15", cfg)
    assert not any("LU_FRAGILE_EXIT" in x["alert_key"] for x in a_sealed)
    assert not any("TARGET_TP" in x["alert_key"] for x in a_sealed)

    # 真正炸板回落（px=10.90 < 11.00 - 0.025）才报 LU_FRAGILE_EXIT
    sp_unsealed = dict(sp_sealed_lu, 最新价=10.90)
    a_open = exit_rules.evaluate_position_exit(pos, sp_unsealed, sealed_ticks, "2026-12-23", "10:16", cfg)
    assert any("LU_FRAGILE_EXIT" in x["alert_key"] for x in a_open)

    # P1：超出交易日历范围（2027年）按工作日精确计数，不卡死在 1
    assert exit_rules.count_hold_trade_days("2027-01-04", "2027-01-08") == 4
    assert market_data.is_trade_day("2027-01-09") is False  # Saturday


def test_p0_2_backtest_zero_lookahead_and_daily_mtm():
    cfg = _make_cfg()
    cand = {"strategy": "A_deep_dip", "tp_pct": 0.075, "sl_pct": -0.055, "max_hold_days": 1}
    # 1. 开盘高开 +8% 达止盈且收盘封涨停：零前视必须在开盘 10.80 止盈，绝不偷看收盘价继续持有！
    rows = [
        {"date": "2026-08-03", "open": 10.0, "high": 10.1, "low": 9.5, "close": 10.0, "volume": 1e6},
        {"date": "2026-08-04", "open": 10.80, "high": 11.00, "low": 10.60, "close": 11.00, "volume": 1e6},
        {"date": "2026-08-05", "open": 12.10, "high": 12.10, "low": 12.10, "close": 12.10, "volume": 1e6},
    ]
    ex = backtest._simulate_exit(rows, 0, 10.0, cand)
    assert ex is not None and ex["exit_date"] == "2026-08-04" and ex["exit_px"] == 10.80

    # 2. B_anti_nuke：早盘高开 +5% 后午后砸跌停绝不能误判为跌停撬板！
    bar_fake_pry = {"open": 10.50, "high": 10.60, "low": 9.00, "close": 9.00, "volume": 1e6}
    assert backtest._simulate_entry_price({"strategy": "B_anti_nuke"}, bar_fake_pry, 10.0, cfg) is None

    # 3. 逐日盯市（MTM）：持仓中途大跌 -20% 再涨回 +5%，max_drawdown_pct 必须真实反映浮亏（< -5%）
    trades = [{
        "code": "002467", "sector": "通信", "strategy": "C_ma_swing", "quant_score": 85.0,
        "entry_date": "2026-08-03", "exit_date": "2026-08-05",
        "entry_px": 10.0, "exit_px": 10.5, "hold_days": 2,
        "net_limit_pct": 0.048, "net_stress_pct": 0.046,
    }]
    dates = ["2026-08-03", "2026-08-04", "2026-08-05"]
    close_lookup = {("002467", "2026-08-03"): 10.0, ("002467", "2026-08-04"): 8.0, ("002467", "2026-08-05"): 10.5}
    pf = backtest._simulate_portfolio(trades, dates, close_lookup, cfg, use_stress_cost=False)
    assert pf["max_drawdown_pct"] <= -6.0  # 33.3%仓位 × -20% ≈ -6.67% 真实盯市回撤！


def test_p1_ai_code_parse_and_p2_ledger_guards_and_fastapi(tmp_path: Path):
    assert ai_judge._extract_code6("002467.SZ") == "002467"
    assert ai_judge._extract_code6("sh600111") == "600111"

    cfg = _make_cfg()
    cfg["push"]["email_auth_code"] = "super_secret_code_1234"
    store = storage.SwingStore(path=tmp_path / "test_swing.db")
    cfg_path = tmp_path / "test_swing.json"
    settings.save(cfg, path=cfg_path)
    eng = engine_mod.SwingEngine(cfg=cfg, store=store, config_path=cfg_path)
    app = server.create_app(eng=eng, start_daemon=False)
    cli = TestClient(app)

    assert cli.get("/api/health").status_code == 200
    st0 = cli.get("/api/state").json()
    assert st0["config"]["push"]["email_auth_code"] != "super_secret_code_1234"
    assert st0["config"]["push"]["email_auth_code_set"] is True

    # P2：超单票硬上限 (40% of 20万 = 8万) 应返回 400
    r_over = cli.post("/api/positions/open", json={
        "code": "002467", "name": "二六三", "sector": "通信服务",
        "strategy": "B_anti_nuke", "entry_px": 10.00, "shares": 10000,
    })
    assert r_over.status_code == 400

    # 正常开仓 + 异常 PATCH 校验返回 400 + 平仓验证 watch.costs 实扣费用
    r_open = cli.post("/api/positions/open", json={
        "code": "002467", "name": "二六三", "sector": "通信服务",
        "strategy": "B_anti_nuke", "entry_px": 10.00, "shares": 6000,
    })
    assert r_open.status_code == 200
    pid = r_open.json()["position"]["id"]
    assert cli.patch(f"/api/positions/{pid}", json={"stop_loss_px": "not_a_number"}).status_code == 400

    r_close = cli.post(f"/api/positions/{pid}/close", json={"exit_px": 10.50, "shares": 6000, "exit_reason": "测试兑现"})
    assert r_close.status_code == 200
    body = r_close.json()
    assert body["fee_breakdown"]["total_yuan"] > 90.0
    assert abs(body["net_yuan_delta"] - (3000.0 - body["fee_breakdown"]["total_yuan"])) < 0.1
    assert body["position"]["state"] == "CLOSED"

    # P0-5：跨午休/跨日自动清零 tick_buffers
    eng.tick_buffers["002467"] = engine_mod.deque([{"ts": 1.0, "px": 9.0}])
    eng._tick_date = "2026-12-23"
    eng._tick_session = "PM"
    eng._reset_ticks_if_session_changed("2026-12-24", "09:30")
    assert len(eng.tick_buffers) == 0

    # P2：显式 clear_push_fields 可清空指定密钥
    r_clr = cli.post("/api/settings", json={"clear_push_fields": ["email_auth_code"]})
    assert r_clr.status_code == 200
    assert r_clr.json()["config"]["push"]["email_auth_code_set"] is False
