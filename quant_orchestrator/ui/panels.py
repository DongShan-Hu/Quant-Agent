"""Streamlit section renderers for the cockpit dashboard."""

from __future__ import annotations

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
def render_realtime_panel(watchlist: list[str]) -> None:
    """盘中实时盘面：5秒自动刷新 + 做T引擎一键启停 + VWAP偏离可视化。"""
    from datetime import datetime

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
