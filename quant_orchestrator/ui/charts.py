"""Pure plotly figure builders (no streamlit dependency).

Each function returns a plotly Figure ready for st.plotly_chart().
"""

from __future__ import annotations

import plotly.graph_objects as go
from plotly.subplots import make_subplots

# A-share colors: red up, green down
CLR_UP = "#E24B4A"
CLR_DOWN = "#1D9E75"
CLR_MA5 = "#EF9F27"
CLR_MA10 = "#378ADD"
CLR_MA20 = "#7F77DD"
CLR_MA60 = "#D4537E"
CLR_BOLL = "rgba(127,119,221,0.12)"
CLR_MACD = "#378ADD"
CLR_SIGNAL = "#EF9F27"
CLR_RSI = "#7F77DD"

_TRANSPARENT = dict(paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)")


def build_index_fig(idx_df) -> go.Figure:
    """Mini sparkline of the SSE composite index."""
    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=idx_df["date"], y=idx_df["close"],
        mode="lines", line=dict(color=CLR_MA20, width=1.5),
        name="上证指数",
    ))
    fig.update_layout(
        height=80, margin=dict(l=0, r=0, t=0, b=0),
        showlegend=False, **_TRANSPARENT,
        xaxis=dict(visible=False), yaxis=dict(visible=False),
    )
    return fig


def build_kline_fig(df_kline) -> tuple[go.Figure, dict]:
    """4-row K-line chart: Candlestick+MA+BOLL / Volume / MACD / RSI.

    Returns (figure, indicators) where indicators holds last RSI/MACD values
    for the metric cards below the chart.
    """
    from stockstats import wrap as ss_wrap

    ss_df = ss_wrap(df_kline.copy())
    macd = ss_df["macd"]
    macds = ss_df["macds"]
    macdh = ss_df["macdh"]
    rsi = ss_df["rsi_14"]
    boll_ub = ss_df["boll_ub"]
    boll_lb = ss_df["boll_lb"]

    ma5 = df_kline["close"].rolling(5).mean()
    ma10 = df_kline["close"].rolling(10).mean()
    ma20 = df_kline["close"].rolling(20).mean()
    ma60 = df_kline["close"].rolling(60).mean()

    fig = make_subplots(
        rows=4, cols=1, shared_xaxes=True,
        vertical_spacing=0.02, row_heights=[0.55, 0.15, 0.15, 0.15],
    )

    # Row 1: Candlestick + MAs + BOLL
    fig.add_trace(go.Candlestick(
        x=df_kline["date"], open=df_kline["open"], high=df_kline["high"],
        low=df_kline["low"], close=df_kline["close"], name="K线",
        increasing_line_color=CLR_UP, decreasing_line_color=CLR_DOWN,
    ), row=1, col=1)
    fig.add_trace(go.Scatter(x=df_kline["date"], y=ma5, mode="lines",
        line=dict(color=CLR_MA5, width=0.8), name="MA5"), row=1, col=1)
    fig.add_trace(go.Scatter(x=df_kline["date"], y=ma10, mode="lines",
        line=dict(color=CLR_MA10, width=0.8), name="MA10"), row=1, col=1)
    fig.add_trace(go.Scatter(x=df_kline["date"], y=ma20, mode="lines",
        line=dict(color=CLR_MA20, width=1), name="MA20"), row=1, col=1)
    fig.add_trace(go.Scatter(x=df_kline["date"], y=ma60, mode="lines",
        line=dict(color=CLR_MA60, width=0.8), name="MA60"), row=1, col=1)
    fig.add_trace(go.Scatter(x=df_kline["date"], y=boll_ub, mode="lines",
        line=dict(color="rgba(127,119,221,0.3)", width=0.5, dash="dash"),
        name="BOLL上"), row=1, col=1)
    fig.add_trace(go.Scatter(x=df_kline["date"], y=boll_lb, mode="lines",
        line=dict(color="rgba(127,119,221,0.3)", width=0.5, dash="dash"),
        name="BOLL下", fill="tonexty", fillcolor=CLR_BOLL), row=1, col=1)

    # Row 2: Volume
    vol_colors = [CLR_UP if df_kline["close"].iloc[i] >= df_kline["open"].iloc[i]
                  else CLR_DOWN for i in range(len(df_kline))]
    fig.add_trace(go.Bar(x=df_kline["date"], y=df_kline["volume"],
        name="成交量", marker_color=vol_colors, opacity=0.5), row=2, col=1)

    # Row 3: MACD
    macd_colors = [CLR_UP if v >= 0 else CLR_DOWN for v in macdh]
    fig.add_trace(go.Bar(x=df_kline["date"], y=macdh, name="MACD柱",
        marker_color=macd_colors, opacity=0.6), row=3, col=1)
    fig.add_trace(go.Scatter(x=df_kline["date"], y=macd, mode="lines",
        line=dict(color=CLR_MACD, width=1), name="DIF"), row=3, col=1)
    fig.add_trace(go.Scatter(x=df_kline["date"], y=macds, mode="lines",
        line=dict(color=CLR_SIGNAL, width=1), name="DEA"), row=3, col=1)

    # Row 4: RSI
    fig.add_trace(go.Scatter(x=df_kline["date"], y=rsi, mode="lines",
        line=dict(color=CLR_RSI, width=1), name="RSI14"), row=4, col=1)

    fig.update_layout(
        height=620, margin=dict(l=0, r=0, t=0, b=0),
        showlegend=False,
        xaxis_rangeslider_visible=False,
        xaxis2_rangeslider_visible=False,
        xaxis3_rangeslider_visible=False,
        xaxis4_rangeslider_visible=False,
        font_color="#888888", **_TRANSPARENT,
    )
    fig.update_xaxes(showgrid=False, zeroline=False)
    fig.update_yaxes(showgrid=False, zeroline=False)
    fig.add_hline(y=70, line_dash="dash", line_color="rgba(226,75,74,0.3)", row=4, col=1)
    fig.add_hline(y=30, line_dash="dash", line_color="rgba(29,158,117,0.3)", row=4, col=1)

    indicators = {
        "last_rsi": float(rsi.dropna().iloc[-1]) if len(rsi.dropna()) > 0 else 0.0,
        "last_macd": float(macd.dropna().iloc[-1]) if len(macd.dropna()) > 0 else 0.0,
        "last_macds": float(macds.dropna().iloc[-1]) if len(macds.dropna()) > 0 else 0.0,
        "price_vs_ma20": "价>MA20" if df_kline["close"].iloc[-1] > ma20.iloc[-1] else "价<MA20",
    }
    return fig, indicators


def build_fund_flow_fig(ff_df) -> go.Figure | None:
    """Bar chart of main-force net inflow over the last 30 days."""
    date_col = [c for c in ff_df.columns if "日期" in str(c) or "date" in str(c).lower()]
    net_col = [c for c in ff_df.columns if "主力净流入" in str(c) or "净流入" in str(c)]
    if not (date_col and net_col):
        return None

    ff_dates = ff_df[date_col[0]].astype(str).tolist()
    ff_vals = ff_df[net_col[0]].tolist()
    ff_colors = [CLR_UP if v >= 0 else CLR_DOWN for v in ff_vals]

    fig = go.Figure()
    fig.add_trace(go.Bar(
        x=ff_dates, y=ff_vals,
        marker_color=ff_colors, opacity=0.7, name="主力净流入",
    ))
    fig.update_layout(
        height=220, margin=dict(l=0, r=0, t=0, b=0),
        showlegend=False, font_color="#888888",
        xaxis=dict(showgrid=False), yaxis=dict(showgrid=False),
        **_TRANSPARENT,
    )
    return fig


def build_equity_fig(bt2: dict, bt1: dict) -> go.Figure:
    """Equity curve: v2 solid + benchmark dashed + v1 dotted."""
    fig = go.Figure()
    eq_data = bt2["equity_curve"]
    fig.add_trace(go.Scatter(
        x=[d["date"] for d in eq_data], y=[d["equity"] for d in eq_data],
        mode="lines", line=dict(color=CLR_MA20, width=1.5), name="v2(qlib正规)",
    ))
    if bt2.get("bench_curve"):
        bench_data = bt2["bench_curve"]
        fig.add_trace(go.Scatter(
            x=[d["date"] for d in bench_data], y=[d["equity"] for d in bench_data],
            mode="lines", line=dict(color="rgba(136,135,128,0.4)", width=1, dash="dash"),
            name="基准",
        ))
    if "error" not in bt1 and bt1.get("equity_curve"):
        v1_data = bt1["equity_curve"]
        fig.add_trace(go.Scatter(
            x=[d["trade"] for d in v1_data], y=[d["equity"] for d in v1_data],
            mode="lines", line=dict(color=CLR_DOWN, width=1, dash="dot"),
            name="v1(非重叠)",
        ))
    fig.update_layout(
        height=260, margin=dict(l=0, r=0, t=0, b=0),
        showlegend=True, legend=dict(x=0.01, y=0.99, font=dict(size=10)),
        font_color="#888888",
        xaxis=dict(showgrid=False), yaxis=dict(showgrid=False),
        **_TRANSPARENT,
    )
    return fig


def build_ic_fig(ic_data: dict) -> go.Figure:
    """Rolling IC(20) time series with ±0.03 reference lines."""
    fig = go.Figure()
    ic_list = ic_data["rolling_ic"]
    fig.add_trace(go.Scatter(
        x=[d["date"] for d in ic_list], y=[d["ic"] for d in ic_list],
        mode="lines", line=dict(color=CLR_MA10, width=1), name="滚动IC(20)",
    ))
    fig.add_hline(y=0, line_color="rgba(136,135,128,0.4)", line_width=0.5)
    fig.add_hline(y=0.03, line_dash="dash", line_color="rgba(29,158,117,0.3)")
    fig.add_hline(y=-0.03, line_dash="dash", line_color="rgba(226,75,74,0.3)")
    fig.update_layout(
        height=180, margin=dict(l=0, r=0, t=0, b=0),
        showlegend=False, font_color="#888888",
        xaxis=dict(showgrid=False), yaxis=dict(showgrid=False),
        **_TRANSPARENT,
    )
    return fig


def build_paper_equity_fig(snapshots: list[dict]) -> go.Figure:
    """Paper account equity curve vs benchmark (both normalized to 1.0)."""
    dates = [s["date"] for s in snapshots]
    equities = [s["total_equity"] for s in snapshots]
    base = equities[0] if equities else 1.0
    norm_eq = [e / base for e in equities]

    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=dates, y=norm_eq, mode="lines",
        line=dict(color=CLR_MA20, width=1.5), name="模拟组合",
    ))
    bench = [s["benchmark"] for s in snapshots]
    if any(b is not None for b in bench):
        fig.add_trace(go.Scatter(
            x=dates, y=[b if b is not None else 1.0 for b in bench],
            mode="lines", line=dict(color="rgba(136,135,128,0.5)", width=1, dash="dash"),
            name="上证指数(基准)",
        ))
    fig.add_hline(y=1.0, line_color="rgba(136,135,128,0.3)", line_width=0.5)
    fig.update_layout(
        height=300, margin=dict(l=0, r=0, t=0, b=0),
        showlegend=True, legend=dict(x=0.01, y=0.99, font=dict(size=10)),
        font_color="#888888",
        xaxis=dict(showgrid=False), yaxis=dict(showgrid=False),
        **_TRANSPARENT,
    )
    return fig


def build_paper_position_fig(positions: list[dict]) -> go.Figure | None:
    """Horizontal bar of current positions' unrealized PnL (red profit / green loss)."""
    if not positions:
        return None
    syms = [p["symbol"] for p in positions]
    pnls = [p["pnl_pct"] for p in positions]
    colors = [CLR_UP if v >= 0 else CLR_DOWN for v in pnls]
    fig = go.Figure()
    fig.add_trace(go.Bar(
        x=pnls, y=syms, orientation="h",
        marker_color=colors, opacity=0.75, name="浮动盈亏%",
    ))
    fig.add_vline(x=0, line_color="rgba(136,135,128,0.4)", line_width=0.5)
    fig.update_layout(
        height=max(120, 40 * len(positions) + 60),
        margin=dict(l=0, r=0, t=0, b=0),
        showlegend=False, font_color="#888888",
        xaxis=dict(showgrid=False, title=None), yaxis=dict(showgrid=False),
        **_TRANSPARENT,
    )
    return fig
