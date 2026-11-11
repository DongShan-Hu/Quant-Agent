"""Streamlit dashboard — 量化决策驾驶舱.

Run:  streamlit run quant_orchestrator/app.py

Thin orchestration layer; the actual UI lives in quant_orchestrator/ui/:
    ui/data    — cached akshare fetchers
    ui/charts  — plotly figure builders
    ui/panels  — section renderers
    ui/runner  — background analysis (keeps the UI responsive during the
                 1-3 minute multi-agent debate)

Tabs:
    决策驾驶舱 — market regime, watchlist, deep analysis
    选股       — market-wide pattern screen (KHunter strategies) -> candidates
    策略表现   — per-strategy backtest: metrics + equity curves vs benchmark
    模拟盘     — paper trading account (virtual orders, no real money)
"""

from __future__ import annotations

import os
import sys
import time

import streamlit as st

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from quant_orchestrator.config import WATCHLIST
from quant_orchestrator.ui import panels, runner

st.set_page_config(page_title="量化决策驾驶舱", layout="wide")
st.title("量化决策驾驶舱")
st.caption("多智能体分析 + 量化验证 + 模拟盘 · 系统不自动真实交易。")

tab_cockpit, tab_screen, tab_perf, tab_paper = st.tabs(
    ["决策驾驶舱", "选股", "策略表现", "模拟盘"])

# ================================================================== #
# Tab 1: 决策驾驶舱
# ================================================================== #
with tab_cockpit:
    # Market regime + watchlist
    panels.render_regime_banner()
    panels.render_watchlist(WATCHLIST)

    # Deep analysis launcher (background execution)
    st.subheader("深度决策分析")
    col_in, col_btn = st.columns([3, 1])
    with col_in:
        symbol = st.text_input("股票代码", value=WATCHLIST[0] if WATCHLIST else "600519")
    with col_btn:
        st.caption("")
        st.caption("大脑：云端大模型（DeepSeek）")

    if st.button("运行完整多智能体分析", type="primary"):
        st.session_state["qo_run_id"] = runner.start_run(symbol.strip())

    run = runner.get_run(st.session_state.get("qo_run_id"))

    if run is not None and run["status"] == "running":
        # Poll loop: re-render every 2s with live elapsed time so the rest of
        # the dashboard stays usable during the multi-agent debate.
        secs = runner.elapsed(run)
        st.info(f"🔄 多智能体辩论进行中（{run['symbol']}）... 已用时 {secs:.0f} 秒（通常 1~3 分钟）")
        st.progress(min(secs / 180.0, 0.95))
        time.sleep(2)
        st.rerun()

    elif run is not None and run["status"] == "error":
        detail = run["error"] or "未知错误"
        if "Connection" in detail or "connect" in detail.lower():
            st.error(f"连接 LLM 失败：{detail}\n检查 .env 里的 DEEPSEEK_API_KEY")
        else:
            st.error(f"分析出错（{run['symbol']}，用时 {runner.elapsed(run):.0f}s）：{detail}")
        st.session_state.pop("qo_run_id", None)  # let the user retry

    elif run is not None and run["status"] == "done":
        st.success(f"✅ 分析完成（{run['symbol']}，用时 {runner.elapsed(run):.0f} 秒）")
        panels.render_analysis_results(run["packet"], run["symbol"])

    else:
        st.caption("输入股票代码，点击按钮运行多智能体分析。")

# ================================================================== #
# Tab 2: 选股（漏斗最前端）
# ================================================================== #
with tab_screen:
    panels.render_screener()

# ================================================================== #
# Tab 3: 策略表现（回测）
# ================================================================== #
with tab_perf:
    panels.render_strategy_performance()

# ================================================================== #
# Tab 4: 模拟盘
# ================================================================== #
with tab_paper:
    panels.render_paper_trading(WATCHLIST)
