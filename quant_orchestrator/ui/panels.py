"""Streamlit section renderers for the cockpit dashboard."""

from __future__ import annotations

import pandas as pd
import streamlit as st

from . import charts
from .data import cached_regime, cached_spot, fetch_fund_flow, fetch_index, fetch_kline

# 市场状态中文标签
REGIME_CN = {"BULL": "牛市", "BEAR": "熊市", "RANGE": "震荡市", "HIGH_VOL": "高波动"}

# 常见后端错误信息的中文翻译（未命中则原文展示）
_ERROR_CN = {
    "v2 (TopkDropout) cannot short a single stock; rely on v1": "v2（TopkDropout策略）无法对单只股票做空",
    "no data": "无可用数据",
}


def _zh_error(err) -> str:
    return _ERROR_CN.get(str(err), str(err))


def _decision_cn(decision) -> str:
    """把 LLM 的英文决策（BUY/HOLD/...）映射成中文展示。"""
    d = str(decision).upper()
    kw_map = (
        ("BUY", "买入"), ("OVERWEIGHT", "增持"), ("ACCUMULATE", "逢低吸纳"),
        ("ADD", "加仓"), ("LONG", "做多"),
        ("SELL", "卖出"), ("UNDERWEIGHT", "减持"), ("REDUCE", "减仓"),
        ("TRIM", "减仓"), ("SHORT", "做空"),
        ("HOLD", "持有观望"), ("WAIT", "观望"),
    )
    for kw, cn in kw_map:
        if kw in d:
            return cn
    return str(decision)[:30]


def render_regime_banner() -> None:
    """Market regime badge + SSE index sparkline."""
    with st.spinner("判断市场状态..."):
        regime = cached_regime()

    regime_label = regime.get("regime", "RANGE").upper()
    regime_colors = {"BULL": "🟢", "BEAR": "🔴", "RANGE": "🟡", "HIGH_VOL": "🟠"}
    badge = regime_colors.get(regime_label, "⚪")

    col_r1, col_r2 = st.columns([1, 3])
    with col_r1:
        st.subheader(f"{badge} {REGIME_CN.get(regime_label, regime_label)}")
        st.caption(regime.get("rationale", "")[:120])
    with col_r2:
        idx_df = fetch_index(90)
        if idx_df is not None and len(idx_df) > 5:
            st.plotly_chart(charts.build_index_fig(idx_df), use_container_width=True)

    st.divider()


def render_watchlist(watchlist: list[str]) -> None:
    """Realtime snapshot cards for the watchlist."""
    st.subheader("自选股实时快照")
    cols = st.columns(len(watchlist) or 1)
    for col, sym in zip(cols, watchlist):
        snap = cached_spot(sym)
        with col:
            if "error" in snap:
                st.metric(sym, "--", snap["error"])
            else:
                price = snap.get("最新价", "--")
                pct = snap.get("涨跌幅", 0)
                st.metric(
                    label=f"{snap.get('名称', sym)} ({sym})",
                    value=f"{price}",
                    delta=f"{pct}%" if pct else None,
                    delta_color="inverse",
                )
    st.divider()


def render_technical(symbol: str) -> None:
    """K-line 4-in-1 chart + technical indicator summary cards."""
    st.subheader(f"{symbol} 技术面全景")
    df_kline = fetch_kline(symbol, days=120)

    if df_kline is None or len(df_kline) <= 10:
        st.info("暂无K线数据")
        return

    fig, ind = charts.build_kline_fig(df_kline)
    st.plotly_chart(fig, use_container_width=True)

    rsi_status = "超买" if ind["last_rsi"] > 70 else ("超卖" if ind["last_rsi"] < 30 else "中性")
    macd_status = "金叉" if ind["last_macd"] > ind["last_macds"] else "死叉"
    col_t1, col_t2, col_t3 = st.columns(3)
    col_t1.metric("RSI(14)", f"{ind['last_rsi']:.1f}", rsi_status)
    col_t2.metric("MACD", macd_status, f"DIF={ind['last_macd']:.2f} DEA={ind['last_macds']:.2f}")
    col_t3.metric("均线位置", ind["price_vs_ma20"])


def render_fund_flow(symbol: str) -> None:
    """Fund flow bar chart (eastmoney-only, degrades when skipped)."""
    st.subheader("资金流向（近30日）")
    ff_df = fetch_fund_flow(symbol)
    if ff_df is None or len(ff_df) == 0:
        st.caption("暂无资金流数据")
        return
    fig = charts.build_fund_flow_fig(ff_df)
    if fig is None:
        st.caption(f"资金流数据列: {list(ff_df.columns)}")
    else:
        st.plotly_chart(fig, use_container_width=True)


def render_debate(final_state: dict) -> None:
    """Bull/Bear debate two-column view + judge verdict."""
    st.subheader("多空辩论")
    deb = final_state.get("investment_debate_state", {}) or {}
    history = deb.get("history", "")
    judge = deb.get("judge_decision", "") or final_state.get("investment_plan", "")

    if history:
        lines = [l.strip() for l in str(history).split("\n") if l.strip()]
        bull_lines = [l for l in lines if "BULL" in l.upper() or "多头" in l or "看多" in l]
        bear_lines = [l for l in lines if "BEAR" in l.upper() or "空头" in l or "看空" in l]

        col_bull, col_bear = st.columns(2)
        with col_bull:
            st.markdown(f"**🟢 多方观点** ({len(bull_lines)}条)")
            if bull_lines:
                for line in bull_lines[:5]:
                    st.caption(line[:200])
            else:
                st.caption("详见完整报告")
        with col_bear:
            st.markdown(f"**🔴 空方观点** ({len(bear_lines)}条)")
            if bear_lines:
                for line in bear_lines[:5]:
                    st.caption(line[:200])
            else:
                st.caption("详见完整报告")

    if judge:
        st.info(f"**研究经理裁决：** {str(judge)[:500]}")


def render_risk(final_state: dict) -> None:
    risk_state = final_state.get("risk_debate_state", {}) or {}
    risk_judge = risk_state.get("judge_decision", "")
    if risk_judge:
        st.subheader("风控裁决")
        st.warning(f"{str(risk_judge)[:500]}")


def render_trader(final_state: dict) -> None:
    trader_plan = final_state.get("trader_investment_decision", "")
    if trader_plan:
        st.subheader("交易员计划")
        st.info(f"{str(trader_plan)[:500]}")


def render_quant_validation(symbol: str, direction: str) -> None:
    """Backtest equity curve + metric cards + rolling IC."""
    st.subheader("量化验证")
    dir_map = {"long": "做多", "short": "做空", "hold": "观望"}
    dir_display = dir_map.get(direction, direction)
    try:
        from quant_orchestrator.agents.quant_validator import validate
        val_data = validate(symbol, direction)
    except Exception as exc:
        st.caption(f"量化验证加载失败：{exc}")
        return

    bt2 = val_data.get("backtest_v2", {})
    bt1 = val_data.get("backtest_v1", {})
    ic_data = val_data.get("factor_ic", {})

    # --- Equity curve chart ---
    if "error" not in bt2 and bt2.get("equity_curve"):
        st.plotly_chart(charts.build_equity_fig(bt2, bt1), use_container_width=True)

        col_m1, col_m2, col_m3, col_m4, col_m5 = st.columns(5)
        col_m1.metric("年化收益(v2)", f"{bt2.get('annual_return', 0):.1%}")
        col_m2.metric("夏普(v2)", f"{bt2.get('sharpe', 0):.2f}")
        col_m3.metric("最大回撤(v2)", f"{bt2.get('max_drawdown', 0):.1%}")
        col_m4.metric("日胜率(v2)", f"{bt2.get('win_rate', 0):.0%}")
        col_m5.metric("交易天数", bt2.get("trading_days", 0))

        if "error" not in bt1:
            col_v1a, col_v1b, col_v1c, col_v1d = st.columns(4)
            col_v1a.metric("年化(v1)", f"{bt1.get('annual_return', 0):.1%}")
            col_v1b.metric("夏普(v1)", f"{bt1.get('sharpe', 0):.2f}")
            col_v1c.metric("胜率(v1)", f"{bt1.get('win_rate', 0):.0%}")
            col_v1d.metric("交易次数", bt1.get("trades", 0))

        ok = bt2.get("sharpe", 0) > 0.5 and bt2.get("win_rate", 0) > 0.5
        if ok:
            st.success(f"量化验证 **支撑** {dir_display} 方向")
        else:
            st.warning(f"量化验证 **不清晰支撑** {dir_display} 方向")
    else:
        # v2 unavailable (e.g. short direction) — show v1-only summary
        if "error" not in bt1:
            st.info(f"v2 回测不可用（{_zh_error(bt2.get('error', '未知'))}），仅展示 v1 快速回测：")
            col_a, col_b, col_c, col_d = st.columns(4)
            col_a.metric("年化(v1)", f"{bt1.get('annual_return', 0):.1%}")
            col_b.metric("夏普(v1)", f"{bt1.get('sharpe', 0):.2f}")
            col_c.metric("胜率(v1)", f"{bt1.get('win_rate', 0):.0%}")
            col_d.metric("交易次数", bt1.get("trades", 0))
        else:
            st.info(f"量化验证数据不可用：{_zh_error(bt2.get('error', '未知'))}")

    # --- Rolling IC chart ---
    if ic_data.get("rolling_ic"):
        st.plotly_chart(charts.build_ic_fig(ic_data), use_container_width=True)
        verdict_cn = {"edge": "有效", "weak/none": "较弱/无"}
        verdict = ic_data.get("verdict", "-")
        st.caption(
            f"IC均值: {ic_data.get('ic_mean', 0):.3f} | "
            f"IC标准差: {ic_data.get('ic_std', 0):.3f} | 判定: {verdict_cn.get(verdict, verdict)}"
        )


def render_news(final_state: dict) -> None:
    """News & fundamentals two-column summary."""
    st.subheader("新闻与基本面摘要")
    news_report = final_state.get("news_report", "")
    fund_report = final_state.get("fundamentals_report", "")
    market_report = final_state.get("market_report", "")

    col_n1, col_n2 = st.columns(2)
    with col_n1:
        st.markdown("**新闻/舆情**")
        if news_report:
            st.caption(str(news_report)[:500])
        else:
            st.caption("无新闻数据")
    with col_n2:
        st.markdown("**基本面**")
        if fund_report:
            st.caption(str(fund_report)[:500])
        else:
            st.caption("无基本面数据")

    if market_report:
        with st.expander("技术面分析详情"):
            st.markdown(str(market_report)[:2000])


def render_analysis_results(packet: dict, symbol: str) -> None:
    """Render the FULL analysis result set for one completed run."""
    decision = packet["decision"]
    direction = packet.get("direction", "-")
    dir_map = {"long": "做多", "short": "做空", "hold": "观望"}
    dir_display = dir_map.get(direction, direction)

    final_state = packet.get("final_state", {})
    if not isinstance(final_state, dict):
        final_state = {}

    st.divider()

    # 1. Decision banner
    st.subheader("分析结果")
    col_d1, col_d2, col_d3 = st.columns(3)
    col_d1.metric("最终决策", _decision_cn(decision))
    col_d2.metric("方向", dir_display)
    col_d3.metric("日期", packet.get("date", "-"))
    st.divider()

    # 2. Technical chart
    render_technical(symbol)
    st.divider()

    # 3. Fund flow
    render_fund_flow(symbol)
    st.divider()

    # 4. Bull/Bear debate
    render_debate(final_state)
    st.divider()

    # 5. Risk management
    render_risk(final_state)

    # 6. Trader's plan
    render_trader(final_state)
    st.divider()

    # 7. Quant validation
    render_quant_validation(symbol, direction)
    st.divider()

    # 8. News & fundamentals
    render_news(final_state)
    st.divider()

    # 9. Full report + download
    with st.expander("查看完整研报", expanded=False):
        st.markdown(packet["report"])

    st.download_button(
        "下载完整研报 (.md)", packet["report"],
        file_name=f"{symbol}_{packet['date']}.md", mime="text/markdown",
    )


# ------------------------------------------------------------------ #
# Realtime intraday panel (实时盘面 + 做T引擎，嵌入看板自动刷新)
# ------------------------------------------------------------------ #
def _live_symbols(watchlist: list[str]) -> list[str]:
    """实时盘面该显示哪些票 = **实际持仓 ∪ 未平T腿**，和做T引擎完全一致。

    以前直接用 `QO_WATCHLIST`，于是换过仓之后看板还在显示早就清掉的自选股
    （茅台/平安/宁德那批），而引擎盯的是持仓 —— 两边数据源不一致，
    看板显示的东西根本不是引擎在交易的东西。
    只有在空仓时才退回自选股，否则页面会是空的。
    """
    from quant_orchestrator.paper import store

    syms = set(store.get_positions()) | {t["symbol"] for t in store.open_t_trades()}
    return sorted(syms) if syms else list(watchlist)


def render_realtime_panel(watchlist: list[str]) -> None:
    """盘中实时盘面：5秒自动刷新 + 做T引擎一键启停 + VWAP偏离可视化。"""
    from datetime import datetime

    watchlist = _live_symbols(watchlist)

    st.subheader("实时盘面 + 做T引擎")

    if "t_engine_active" not in st.session_state:
        st.session_state["t_engine_active"] = False
    running = st.session_state["t_engine_active"]

    col_ctrl, col_info = st.columns([1, 3])
    with col_ctrl:
        if st.button("⏸ 停止做T" if running else "▶ 启动做T",
                      type="primary" if not running else "secondary",
                      use_container_width=True):
            st.session_state["t_engine_active"] = not running
            if not running:
                st.session_state.pop("t_engine", None)
            st.rerun()
    with col_info:
        if running:
            st.success("🟢 做T引擎运行中 · 每5秒自动扫描盘中信号")
        else:
            st.caption("点击启动后，引擎每5秒扫描一次VWAP偏离并自动执行做T（模拟盘）")

    @st.fragment(run_every=5.0)
    def _realtime_fragment():
        _render_realtime_inner(watchlist, running)

    _realtime_fragment()

    st.divider()


def _render_realtime_inner(watchlist: list[str], scan: bool) -> None:
    """Fragment body: fetch spots, scan T, render visual panel."""
    from datetime import datetime

    from quant_orchestrator.adapters.tencent_spot import get_tencent_spots, intraday_vwap
    from quant_orchestrator.paper import store
    from quant_orchestrator.paper.intraday import IntradayTEngine, is_trading_time

    now = datetime.now()
    store.init_db()

    # Get or create engine
    engine = None
    if scan:
        if "t_engine" not in st.session_state or st.session_state["t_engine"] is None:
            st.session_state["t_engine"] = IntradayTEngine(watchlist)
        engine = st.session_state["t_engine"]

    # Fetch spots
    try:
        spots = get_tencent_spots(watchlist)
    except Exception:
        st.caption("行情获取失败")
        return

    if not spots:
        st.caption("无实时数据（非交易时段或网络问题）")
        return

    # Scan for T signals
    logs = []
    if scan and engine and is_trading_time(now):
        try:
            logs = engine.scan_once()
        except Exception as exc:
            logs = [f"扫描异常: {type(exc).__name__}: {exc}"]

    if "t_logs" not in st.session_state:
        st.session_state["t_logs"] = []
    if logs:
        st.session_state["t_logs"] = (logs + st.session_state["t_logs"])[:15]

    # Build deviation data
    names, devs, prices, vol_ratios, turnovers, io_ratios = [], [], [], [], [], []
    for sym in watchlist:
        code = sym.replace("SH", "").replace("SZ", "")
        s = spots.get(code)
        if not s or "error" in s:
            continue
        vwap = engine.vwap(sym) if engine else intraday_vwap(sym)
        dev = (s["最新价"] / vwap - 1) * 100 if vwap else 0.0
        io = s["外盘_手"] / s["内盘_手"] if s["内盘_手"] > 0 else 1.0
        names.append(f"{s['名称']}")
        devs.append(dev)
        prices.append(s["最新价"])
        vol_ratios.append(s["量比"])
        turnovers.append(s["换手率"])
        io_ratios.append(io)

    if not names:
        st.caption("无可用数据")
        return

    # Status bar
    hm = now.hour * 100 + now.minute
    in_market = is_trading_time(now)
    status = f"⏱ {now.strftime('%H:%M:%S')} | {'盘中' if in_market else '非盘中'} | {'做T🟢' if scan else '做T⏸'}"
    st.caption(status)

    # --- VWAP deviation bar chart ---
    import plotly.graph_objects as go
    from . import charts
    CLR_UP = charts.CLR_UP    # red
    CLR_DOWN = charts.CLR_DOWN # green
    bar_colors = [CLR_UP if d > 1.2 else CLR_DOWN if d < -1.2 else "rgba(136,135,128,0.25)" for d in devs]

    fig = go.Figure()
    fig.add_trace(go.Bar(
        x=devs, y=names, orientation="h",
        marker_color=bar_colors, opacity=0.8,
        text=[f"{d:+.2f}%" for d in devs], textposition="outside",
        textfont=dict(size=11),
    ))
    fig.add_vline(x=1.2, line_dash="dash", line_color=CLR_UP, line_width=1, opacity=0.5)
    fig.add_vline(x=-1.2, line_dash="dash", line_color=CLR_DOWN, line_width=1, opacity=0.5)
    fig.add_vline(x=0, line_color="rgba(136,135,128,0.3)", line_width=0.5)
    fig.update_layout(
        height=240, margin=dict(l=0, r=40, t=0, b=0),
        showlegend=False,
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        font_color="#888888", font_size=11,
        xaxis=dict(showgrid=False, zeroline=False, title=None,
                   range=[min(devs) - 1.5, max(devs) + 1.5]),
        yaxis=dict(showgrid=False, zeroline=False),
    )
    st.plotly_chart(fig, use_container_width=True)
    st.caption("红线=正T触发(>+1.2%) · 绿线=反T触发(<-1.2%) · 灰区=中性观望")

    # --- Stock detail cards ---
    cols = st.columns(len(names))
    for col, name, price, dev, vr, tr, io in zip(cols, names, prices, devs, vol_ratios, turnovers, io_ratios):
        with col:
            delta_color = "inverse"  # A-share: red up green down
            st.metric(
                label=name,
                value=f"{price:.2f}",
                delta=f"{dev:+.2f}%",
                delta_color=delta_color,
            )
            st.caption(f"量比{vr:.1f} 换手{tr:.2f}% 外/内{io:.2f}")

    st.divider()

    # --- T signal feed + summary ---
    open_legs = store.open_t_trades()
    t_trades = store.get_t_trades(30)
    closed = [t for t in t_trades if t["status"] == "closed" and t["pnl"] is not None]
    closed_pnl = sum(t["pnl"] for t in closed)

    col_feed, col_summary = st.columns([3, 1])
    with col_feed:
        st.markdown("**做T信号流**")
        t_logs = st.session_state.get("t_logs", [])
        if t_logs:
            for log in t_logs[:8]:
                st.caption(f"⚡ {log}")
        else:
            st.caption("暂无信号触发（等待VWAP偏离超阈值）")
    with col_summary:
        st.markdown("**做T概览**")
        st.metric("已平仓盈亏", f"¥{closed_pnl:+,.0f}", f"{len(closed)}笔")
        st.metric("未平仓T腿", f"{len(open_legs)}")

    # --- T trade details ---
    if t_trades:
        with st.expander("做T明细", expanded=False):
            st.dataframe(
                [{
                    "日期": t["date"], "代码": t["symbol"],
                    "方向": "正T" if t["direction"] == "positive" else "反T",
                    "开仓": f"{t['open_time']} @{t['open_price']}",
                    "平仓": f"{t['close_time']} @{t['close_price']}" if t["close_time"] else "—",
                    "股数": t["shares"],
                    "盈亏": f"{t['pnl']:+,.0f}" if t["pnl"] is not None else "—",
                    "状态": {"open": "未平仓", "closed": "已平仓", "carried": "隔夜"}[t["status"]],
                } for t in t_trades],
                use_container_width=True, hide_index=True,
            )

    st.caption("启动秒级做T引擎：`py -3.12 -m quant_orchestrator.paper.intraday`（盘中自动运行）")
    st.divider()


# ------------------------------------------------------------------ #
# Paper trading (模拟盘)
# ------------------------------------------------------------------ #
def render_paper_trading(watchlist: list[str]) -> None:
    """模拟盘：净值曲线 + 绩效指标 + 持仓 + 成交 + 操作按钮。

    虚拟账户不碰真钱：信号(rule/LLM) → 次日开盘价成交 → 每日收盘结算。
    """
    from quant_orchestrator.paper import store
    from quant_orchestrator.paper.engine import PaperEngine, performance_summary

    store.init_db()
    summary = performance_summary()

    render_realtime_panel(watchlist)

    st.subheader("模拟盘（虚拟交易，不碰真钱）")
    st.caption("信号自动转虚拟订单 · 次日开盘价成交 · 含佣金/印花税/滑点 · 每日收盘结算")

    # --- Action buttons ---
    col_a, col_b, col_c, col_d = st.columns([1, 1, 1, 2])
    with col_a:
        do_backfill = st.button("规则补跑近120日", help="MA20 规则信号重放历史（免费，~2分钟）")
    with col_b:
        do_daily = st.button("运行今日结算", help="执行挂单→生成今日信号→收盘结算")
    with col_c:
        do_llm_backfill = st.button("AI补跑近3日", help="多智能体辩论驱动，约30分钟，消耗 DeepSeek token")
    with col_d:
        use_llm = st.checkbox("今日信号用 LLM 多智能体（慢，6只票约10~20分钟）", value=False)

    if do_backfill:
        engine = PaperEngine(watchlist=watchlist)
        bar = st.progress(0.0, text="补跑历史...")

        def _prog(i, total, day):
            bar.progress(i / total, text=f"补跑历史 {day} ({i}/{total})")

        with st.spinner("正在补跑近120个交易日（拉取行情+逐日结算）..."):
            engine.backfill(days=120, progress=_prog)
        bar.empty()
        st.success("补跑完成")
        st.rerun()

    if do_llm_backfill:
        engine = PaperEngine(watchlist=watchlist)
        bar = st.progress(0.0, text="AI 补跑中...")
        state = {"done": 0, "total": 3 * len(watchlist)}

        def _llm_prog(day, sym, direction):
            state["done"] += 1
            bar.progress(min(state["done"] / state["total"], 1.0),
                         text=f"AI 辩论 {day} {sym} → {direction} ({state['done']}/{state['total']})")

        with st.spinner("AI 多智能体补跑近3个交易日（约30分钟，期间勿关闭页面）..."):
            engine.backfill_llm(days=3, workers=4, progress=_llm_prog)
        bar.empty()
        st.success("AI 补跑完成")
        st.rerun()

    st.caption("更长的 AI 回测请在终端运行：`py -3.12 -m quant_orchestrator.paper.backfill_llm --days 10`（断点续跑，中断重跑不重复扣费）")

    if do_daily:
        engine = PaperEngine(watchlist=watchlist)
        mode = "llm" if use_llm else "rule"
        with st.spinner(f"执行今日模拟结算（{mode} 信号）..."):
            result = engine.daily(mode=mode)
        filled = result.get("filled", [])
        sigs = result.get("signals", [])
        st.success(
            f"结算完成：成交 {len(filled)} 笔，信号 "
            + ", ".join(f"{s['symbol']}:{s['direction']}" for s in sigs)
        )
        st.rerun()

    if summary.get("n_days", 0) < 2:
        st.info("模拟盘还没有数据。点「回测补跑近120日」立即生成一份模拟业绩，或每天收盘后点「运行今日结算」开始积累。")
        return

    # --- Performance metrics ---
    bench_ret = summary.get("benchmark_return")
    col_m1, col_m2, col_m3, col_m4, col_m5, col_m6 = st.columns(6)
    col_m1.metric("总资产", f"¥{summary['current_equity']:,.0f}")
    col_m2.metric("累计收益", f"{summary['total_return']:.1%}",
                  delta=f"基准 {bench_ret:.1%}" if bench_ret is not None else None,
                  delta_color="off")
    col_m3.metric("年化收益", f"{summary['annual_return']:.1%}")
    col_m4.metric("最大回撤", f"{summary['max_drawdown']:.1%}")
    col_m5.metric("夏普", f"{summary['sharpe']:.2f}")
    wr = summary.get("win_rate")
    col_m6.metric("平仓胜率", f"{wr:.0%}" if wr is not None else "—",
                  delta=f"{summary['closed_trades']}笔", delta_color="off")

    # --- Equity curve ---
    snaps = store.get_snapshots()
    st.plotly_chart(charts.build_paper_equity_fig(snaps), use_container_width=True)

    # --- Current positions with live prices ---
    st.markdown("**当前持仓**")
    positions = store.get_positions()
    if positions:
        rows = []
        for sym, pos in positions.items():
            snap = cached_spot(sym)
            cur = snap.get("最新价") if "error" not in snap else None
            try:
                cur = float(cur)
            except (TypeError, ValueError):
                cur = None
            cost = pos["avg_cost"]
            pnl_pct = (cur / cost - 1) * 100 if cur else 0.0
            rows.append({
                "代码": sym,
                "股数": pos["shares"],
                "成本价": f"{cost:.2f}",
                "现价": f"{cur:.2f}" if cur else "—",
                "浮动盈亏": f"{pnl_pct:+.2f}%",
                "开仓日": pos["open_date"],
                "symbol": sym,
                "pnl_pct": pnl_pct,
            })
        col_t, col_p = st.columns([3, 2])
        with col_t:
            st.dataframe(
                [{k: v for k, v in r.items() if k not in ("symbol", "pnl_pct")} for r in rows],
                use_container_width=True, hide_index=True,
            )
        with col_p:
            fig_pos = charts.build_paper_position_fig(rows)
            if fig_pos is not None:
                st.plotly_chart(fig_pos, use_container_width=True)
    else:
        st.caption("当前空仓")

    # --- Recent trades ---
    st.markdown("**最近成交**")
    trades = store.get_trades(20)
    if trades:
        st.dataframe(
            [{
                "日期": t["date"], "方向": "买入" if t["side"] == "BUY" else "卖出",
                "代码": t["symbol"], "股数": t["shares"], "价格": t["price"],
                "盈亏": f"{t['pnl']:+,.0f}" if t["pnl"] is not None else "—",
            } for t in trades],
            use_container_width=True, hide_index=True,
        )
    else:
        st.caption("暂无成交记录")

    # --- Reset (danger zone) ---
    with st.expander("危险区：重置模拟盘"):
        st.caption("清空所有模拟数据（信号/订单/持仓/成交/净值），不可恢复。")
        confirm = st.checkbox("我确认要清空模拟盘")
        if st.button("清空模拟盘", disabled=not confirm):
            store.reset_db()
            st.warning("模拟盘已清空")
            st.rerun()


# ------------------------------------------------------------------ #
# 全市场选股（漏斗最前端）
# ------------------------------------------------------------------ #
@st.cache_data(ttl=600, show_spinner=False)
def _strategy_perf_lookup() -> dict[str, dict]:
    """策略类名 → {win_rate, excess_return}。没有回测结果就返回空字典。"""
    from quant_orchestrator.screener import backtest

    res = backtest.load_results()
    if not res or res.get("table") is None or res["table"].empty:
        return {}
    # 样本不足的不往选股页的标签上贴 —— 贴了就是拿噪声当推荐
    return {r["strategy"]: {"win_rate": r["win_rate"], "excess_return": r["excess_return"]}
            for _, r in res["table"].iterrows()
            if pd.notna(r.get("win_rate")) and pd.notna(r.get("excess_return"))
            and r.get("n_trades", 0) >= MIN_TRADES}


@st.cache_data(ttl=1800, show_spinner=False)
def _cached_sector_heat() -> list[tuple[str, float]]:
    """各板块近 20 日涨幅，按强弱排序。全部读本地 CSV，不打网络。"""
    from quant_orchestrator.screener.score import _sector_returns

    return sorted(_sector_returns().items(), key=lambda kv: kv[1], reverse=True)


def _render_screener_context() -> None:
    """扫描前必须先摆明的三件事：数据多新、大盘什么状态、哪些板块在涨。

    尤其是**数据新鲜度** —— screener 全程读本地 CSV，数据过期不会报任何错，
    只会拿上周的行情一本正经地输出"今日信号"。这个必须放在最显眼的位置。
    """
    from quant_orchestrator.screener import adapter

    fresh = adapter.data_freshness()
    regime = cached_regime()

    c1, c2, c3 = st.columns(3)
    with c1:
        behind = fresh["days_behind"]
        st.metric("本地行情最新交易日", fresh["latest"] or "无数据",
                  delta=None if behind is None else f"落后 {behind} 天",
                  delta_color="inverse" if fresh["stale"] else "off")
    with c2:
        st.metric("覆盖股票数", f"{fresh['n_symbols']:,}")
    with c3:
        code = str(regime.get("regime", "")).upper()
        badge = {"BULL": "🟢", "BEAR": "🔴", "RANGE": "🟡", "HIGH_VOL": "🟠"}.get(code, "⚪")
        st.metric("大盘状态", f"{badge} {REGIME_CN.get(code, code or '—')}",
                  help=regime.get("rationale", "")[:200])

    if fresh["stale"]:
        st.error(
            f"⚠️ 本地行情停在 {fresh['latest']}，已落后 {fresh['days_behind']} 天。"
            "**扫描不会因此报错**，只会用过期数据输出「今日信号」。先刷新数据：\n\n"
            "`py -3.12 -m quant_orchestrator.scripts.refresh_qlib_data --universe market --mode update`"
        )
    elif fresh["days_behind"]:
        st.caption(f"（{fresh['days_behind']} 天含周末/节假日；跨过一个完整周末仍未更新时会转为红色告警）")

    heat = _cached_sector_heat()
    if heat:
        with st.expander(f"板块热度（近20日，共 {len(heat)} 个板块）"):
            hot, cold = heat[:8], heat[-8:]
            h1, h2 = st.columns(2)
            with h1:
                st.caption("🔥 最强")
                st.dataframe(
                    [{"板块": s, "近20日": f"{r:+.1%}"} for s, r in hot],
                    use_container_width=True, hide_index=True)
            with h2:
                st.caption("🧊 最弱")
                st.dataframe(
                    [{"板块": s, "近20日": f"{r:+.1%}"} for s, r in reversed(cold)],
                    use_container_width=True, hide_index=True)
    st.divider()


def _render_candidate_kline(code: str, name: str) -> None:
    """候选的 K 线图。直接读本地 CSV —— 数据已经在盘上，没必要再打 akshare。"""
    from quant_orchestrator.screener import adapter

    df = adapter.load_bars(code)
    if df is None:
        st.caption("本地无行情数据")
        return
    # build_kline_fig 要正序；load_bars 给的是降序
    bars = df.head(180).sort_values("date").reset_index(drop=True)
    try:
        fig, ind = charts.build_kline_fig(bars)
    except Exception as exc:
        st.caption(f"K线渲染失败: {_zh_error(exc)}")
        return
    fig.update_layout(height=520, title=f"{name}（{code}）")
    st.plotly_chart(fig, use_container_width=True, key=f"kline_{code}")
    if ind:
        m1, m2, m3 = st.columns(3)
        m1.metric("RSI(14)", f"{ind.get('rsi', float('nan')):.1f}")
        m2.metric("MACD", f"{ind.get('macd', float('nan')):.3f}")
        m3.metric("最新价", f"{bars.iloc[-1]['close']:.2f}")


def render_screener() -> None:
    """选股：16 个形态策略扫全市场 → 流动性闸门 → 共振度排序 → 候选表。

    扫描是长任务（3~6 分钟），走后台线程 + 轮询，和深度分析同一套机制。
    候选表只是**给人看的入口**，点进去才跑辩论 —— 不会因为筛出 50 只就烧 50 次 token。
    """
    import time

    from quant_orchestrator.screener import adapter, registry
    from . import runner

    st.subheader("全市场选股")
    st.caption("16 个 K 线形态策略扫 5000 只 A 股，按共振度（几个策略同时命中）排序。"
               "策略来自 KHunter（MIT），逻辑未改。")

    _render_screener_context()

    meta = registry.describe()
    perf = _strategy_perf_lookup()          # 有回测结果就把胜率/超额贴到选项上

    def _label(k: str) -> str:
        base = f"{meta[k]['icon']} {meta[k]['display_name']}"
        p = perf.get(k)
        # 光给 16 个名字、不说哪个能赚钱，等于让人瞎勾
        return base if not p else f"{base}（胜率{p['win_rate']*100:.0f}% 超额{p['excess_return']*100:+.0f}%）"

    col_a, col_b, col_c = st.columns([3, 1, 1])
    with col_a:
        picked = st.multiselect(
            "策略（不选＝全部 16 个）",
            options=sorted(meta, key=lambda k: -perf.get(k, {}).get("excess_return", -9)),
            format_func=_label,
        )
        if not perf:
            st.caption("ℹ️ 还没有回测结果，无法按历史表现排序。见「策略表现」标签页。")
    with col_b:
        min_res = st.number_input("最少共振策略数", min_value=1, max_value=5, value=1,
                                  help="要求几个互相独立的形态同时命中。调到 2 会大幅收紧。")
    with col_c:
        min_amt = st.number_input("20日均额下限(亿)", min_value=0.0, value=0.3, step=0.1,
                                  help="低于此值的票，几万块单子就能打出价格，深挖了也没法执行。")

    col_s, col_t, col_go = st.columns([1, 1, 2])
    with col_s:
        want_score = st.checkbox("五维评分", value=True,
                                 help="技术/资金/基本面/板块/事件加权。要打外网取资金流、"
                                      "财务和新闻，慢一些；缺的维度会按剩余权重归一，"
                                      "覆盖率低于 0.6 的分数不要拿来排序。")
    with col_t:
        want_timing = st.checkbox("择时判断", value=True,
                                  help="布林带/RSI/支撑位/海龟 4 个策略投票，本地算，免费。"
                                       "和形态打架时最有信息量。")
    with col_go:
        st.caption("")
        go = st.button("开始扫描全市场", type="primary")

    if go:
        st.session_state["qo_scan_id"] = runner.start_scan(
            top_n=30,
            strategies=picked or None,
            min_strategies=int(min_res),
            min_turnover=float(min_amt) * 1e8,
            with_score=want_score,
            with_timing=want_timing,
        )

    run = runner.get_run(st.session_state.get("qo_scan_id"))

    if run is not None and run["status"] == "running":
        secs = runner.elapsed(run)
        done, total, n_hits = run.get("progress", (0, 0, 0))
        if total:
            # 真进度：来自进程池已完成的分片数，不是按时间瞎猜的
            pct = done / total
            eta = (secs / pct - secs) if pct > 0.02 else None
            eta_txt = f"，预计还需 {eta:.0f} 秒" if eta else ""
            st.info(f"🔄 已扫 {done:,}/{total:,} 只，命中 {n_hits} 条，"
                    f"用时 {secs:.0f} 秒{eta_txt}")
            st.progress(min(pct, 1.0))
        else:
            st.info(f"🔄 {run.get('stage', '扫描中')}… 已用时 {secs:.0f} 秒")
            st.progress(0.02)
        time.sleep(2)
        st.rerun()

    elif run is not None and run["status"] == "error":
        st.error(f"扫描失败：{_zh_error(run['error'])}")
        st.session_state.pop("qo_scan_id", None)

    elif run is not None and run["status"] == "done":
        df = run["packet"]
        if df is None or df.empty:
            st.warning("没有候选通过漏斗。可以把「最少共振策略数」或「均额下限」调低试试。")
            return

        st.success(f"✅ 扫描完成（用时 {runner.elapsed(run):.0f} 秒），候选 {len(df)} 只")

        cols = ["code", "name", "strategies", "n_strategies", "close",
                "turnover", "slippage"]
        rename = {"code": "代码", "name": "名称", "strategies": "命中策略",
                  "n_strategies": "共振数", "close": "最新价",
                  "turnover": "20日均额(亿)", "slippage": "预估滑点(%)"}
        if "score" in df.columns:
            cols += ["score", "level", "coverage"]
            rename |= {"score": "五维评分", "level": "档位", "coverage": "覆盖率"}
        if "timing" in df.columns:
            cols += ["timing"]
            rename |= {"timing": "择时"}

        show = df[cols].copy()
        show["turnover"] = (show["turnover"] / 1e8).round(2)
        show["slippage"] = (show["slippage"] * 100).round(2)
        if "timing" in show.columns:
            show["timing"] = show["timing"].map(
                {"long": "🟢 买点", "short": "🔴 卖点", "hold": "⚪ 无"}).fillna("—")
        st.dataframe(show.rename(columns=rename),
                     use_container_width=True, hide_index=True)

        # 形态说买、择时说卖 —— 这种分歧比任何单边信号都值得先看一眼
        if "timing" in df.columns:
            clash = df[df["timing"] == "short"]
            if not clash.empty:
                st.warning(
                    f"⚠️ {len(clash)} 只被形态选中、但择时判为卖点（多半是已经冲高）："
                    + "、".join(f"{r['name']}({r['code']})" for _, r in clash.iterrows())
                )

        if "coverage" in df.columns:
            weak = df[df["coverage"] < 0.6]
            if not weak.empty:
                st.info(f"ℹ️ {len(weak)} 只的评分覆盖率 < 0.6（数据源缺太多），"
                        f"这几只的分数不要拿来排序：" +
                        "、".join(f"{r['name']}({r['code']})" for _, r in weak.iterrows()))

        # 逐只展开：理由 + 明细 + K线。默认收起，避免一次渲染 30 张图。
        st.caption("展开单只查看理由和 K 线")
        for _, row in df.iterrows():
            head = f"{row['name']}（{row['code']}）· {row['strategies']}"
            if "score" in df.columns and pd.notna(row.get("score")):
                head += f" · {row['score']:.0f}分 {row['level']}"
            with st.expander(head):
                st.caption(f"命中理由: {row['reasons']}")
                if row.get("score_detail"):
                    st.caption(f"五维: {row['score_detail']}")
                if row.get("timing_reason"):
                    st.caption(f"择时: {row['timing_reason']}")
                _render_candidate_kline(row["code"], row["name"])

        # 交给辩论层：一只一只来，每次都是一笔明确的 token 开销
        st.divider()
        st.caption("挑一只进多空辩论。每只 1~3 分钟，消耗 DeepSeek token。")
        from quant_orchestrator.screener.funnel import to_analysis_symbols

        syms = to_analysis_symbols(df)
        labels = [f"{r['name']}（{s}）· {r['strategies']}"
                  for s, (_, r) in zip(syms, df.iterrows())]
        choice = st.selectbox("候选", options=range(len(syms)),
                              format_func=lambda i: labels[i])
        if st.button("对这只跑完整多智能体分析"):
            st.session_state["qo_run_id"] = runner.start_run(syms[choice])
            st.info(f"已在「决策驾驶舱」标签页启动 {syms[choice]} 的分析。")

    else:
        st.caption("点击按钮开始。首轮扫描会读全部 5000 只本地日线，请耐心等待。")


# ------------------------------------------------------------------ #
# 策略历史表现（回测）
# ------------------------------------------------------------------ #
# 少于这个交易数，胜率/盈亏比没有统计意义
MIN_TRADES = 30


def _fmt_pct(v) -> str:
    return "—" if v is None or pd.isna(v) else f"{v*100:+.1f}%"


def render_strategy_performance() -> None:
    """每个策略到底能不能赚钱：指标表 + 净值曲线 + 假设。

    单看"总收益率"没有意义 —— 所以这里把**基准和超额收益**摆在同样显眼的位置。
    牛市里跑输指数的策略，收益率再好看也是负 alpha。
    """
    import plotly.graph_objects as go

    from quant_orchestrator.screener import backtest

    st.subheader("策略历史表现")

    res = backtest.load_results()
    if res is None:
        st.info(
            "还没有回测结果。跑一次（约 1.5 小时，信号面板会缓存，之后换假设只要几秒）：\n\n"
            "`py -3.12 -m quant_orchestrator.screener.backtest --start 2024-08-01 --end 2026-08-10`"
        )
        return

    table, curves, cfg = res["table"], res.get("curves", {}), res.get("config", {})
    if table is None or table.empty:
        st.warning("回测结果为空。")
        return

    st.caption(f"回测区间 {table.iloc[0]['start']} ~ {table.iloc[0]['end']}"
               f" · 生成于 {res.get('saved_at', '?')}")

    # 假设必须和结果一起显示 —— 换个持有期结论就变
    with st.expander("回测假设（改任何一条结果都会变）", expanded=False):
        st.json(cfg)
        st.caption("成本口径与模拟盘一致：佣金 0.025% 双边（最低 5 元）+ 印花税 0.05%（仅卖出）"
                   "+ 滑点 0.1% 单边。执行：D 日收盘出信号 → D+1 开盘成交，含 T+1 与涨跌停约束。")

    bench = table["benchmark_return"].dropna()
    if not bench.empty:
        beat = int((table["excess_return"] > 0).sum())
        c1, c2 = st.columns(2)
        c1.metric("同期基准（上证综指）", _fmt_pct(bench.iloc[0]))
        c2.metric("跑赢基准的策略", f"{beat} / {len(table)}")

    show = table.copy()
    for c in ("total_return", "annual_return", "excess_return", "win_rate", "max_drawdown"):
        show[c] = (show[c] * 100).round(1)
    show["pl_ratio"] = show["pl_ratio"].round(2)
    show["sharpe"] = show["sharpe"].round(2)
    # 样本太少的行，胜率/盈亏比是噪声不是结论 —— "1 笔交易、胜率 100%、盈亏比 inf"
    # 摆在表里会被当成最强策略。标出来而不是悄悄排进去。
    show["策略"] = [f"{s} ⚠️" if n < MIN_TRADES else s
                    for s, n in zip(show["strategy"], show["n_trades"])]
    st.dataframe(
        show[["策略", "total_return", "annual_return", "excess_return",
              "win_rate", "pl_ratio", "max_drawdown", "sharpe", "n_trades"]].rename(columns={
            "total_return": "总收益%", "annual_return": "年化%",
            "excess_return": "超额%", "win_rate": "胜率%", "pl_ratio": "盈亏比",
            "max_drawdown": "最大回撤%", "sharpe": "夏普", "n_trades": "交易数"}),
        use_container_width=True, hide_index=True)

    thin = table[table["n_trades"] < MIN_TRADES]
    if not thin.empty:
        st.caption("⚠️ = 交易数不足 30 笔，胜率/盈亏比是噪声不是结论：" +
                   "、".join(f"{r['strategy']}({int(r['n_trades'])}笔)"
                             for _, r in thin.iterrows()))

    if not curves:
        return

    st.caption("净值曲线（选一个或多个策略对比）")
    default = table.head(3)["strategy"].tolist()
    picked = st.multiselect("策略", options=list(curves), default=default,
                            key="bt_curve_pick")
    if not picked:
        return

    fig = go.Figure()
    for name in picked:
        eq = curves.get(name)
        if eq is None or len(eq) == 0:
            continue
        fig.add_trace(go.Scatter(x=eq.index, y=eq / eq.iloc[0] - 1,
                                 mode="lines", name=name))
    # 基准画成灰色虚线，一眼看出策略是不是只是跟着大盘涨
    idx = _benchmark_curve(table.iloc[0]["start"], table.iloc[0]["end"])
    if idx is not None:
        fig.add_trace(go.Scatter(x=idx.index, y=idx, mode="lines", name="上证综指",
                                 line=dict(color="gray", dash="dash")))
    fig.update_layout(height=420, yaxis_tickformat=".0%",
                      yaxis_title="累计收益", margin=dict(t=20, b=20))
    st.plotly_chart(fig, use_container_width=True)


def _benchmark_curve(start: str, end: str):
    """上证综指同期累计收益，画在净值图里做参照。"""
    from quant_orchestrator.screener import adapter

    idx = adapter.load_bars("sh000001")
    if idx is None:
        return None
    s = idx.sort_values("date").set_index("date")["close"]
    s = s[(s.index >= pd.Timestamp(start)) & (s.index <= pd.Timestamp(end))]
    return None if s.empty else s / s.iloc[0] - 1
