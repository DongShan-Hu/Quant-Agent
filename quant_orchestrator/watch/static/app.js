/* AI 做T驾驶舱前端：SSE 每 3 秒收一次完整状态，渲染选中的那只票。 */
const $ = (id) => document.getElementById(id);
const OPS_SIDE = { "急跌错杀": "BUY_T", "龙头补涨": "BUY_T", "脉冲衰竭": "SELL_T" };
const STATES = [["IDLE", "IDLE 扫描中"], ["PENDING", "PENDING 待确认"], ["IN_POSITION", "IN_POSITION 持仓待了结"], ["DONE_TODAY", "DONE 今日收工"]];

let DATA = null;
let SEL = null;
try { SEL = localStorage.getItem("aiw_sel"); } catch (e) { /* 隐私模式 */ }
let lastSel = null;

/* 内容没变就不重建 DOM：否则每 3 秒按钮被替换（点击丢失）、输入框被清空 */
const setHTML = (el, html) => { if (el._html !== html) { el.innerHTML = html; el._html = html; return true; } return false; };

/* ---------- 格式化 ---------- */
const num = (x, d = 2) => (x === null || x === undefined || Number.isNaN(x)) ? "-" : Number(x).toFixed(d);
const pct = (x, d = 2) => (x === null || x === undefined || Number.isNaN(x)) ? "-" : (x >= 0 ? "+" : "") + (x * 100).toFixed(d) + "%";
const cls = (x) => (x > 0 ? "up" : x < 0 ? "down" : "");
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const toSec = (ts) => { // 'YYYY-MM-DD HH:MM:SS' → 当作 UTC 的秒数（和后端一致），对齐到分钟
  const m = /(\d+)-(\d+)-(\d+) (\d+):(\d+)/.exec(ts || "");
  return m ? Date.UTC(+m[1], m[2] - 1, +m[3], +m[4], +m[5]) / 1000 : null;
};

/* ---------- 图表 ---------- */
const LC = window.LightweightCharts;
let chart, sPrice, sVwap, sLeader, sBandLo, sBandHi, sVol, priceLines = [];
function initChart() {
  if (!LC) { $("chart").innerHTML = '<div class="muted" style="padding:20px">图表库没加载出来（需要能访问 unpkg.com）</div>'; return; }
  chart = LC.createChart($("chart"), {
    autoSize: true,
    layout: { background: { type: "solid", color: "#151921" }, textColor: "#848E9C" },
    grid: { vertLines: { color: "#1E2329" }, horzLines: { color: "#1E2329" } },
    rightPriceScale: { borderColor: "#2B3139" },
    timeScale: { borderColor: "#2B3139", timeVisible: true, secondsVisible: false, fixLeftEdge: true, fixRightEdge: true },
    crosshair: { mode: 0 },
    localization: { locale: "zh-CN" },
  });
  sPrice = chart.addAreaSeries({ lineColor: "#00F0FF", topColor: "rgba(0,240,255,0.22)", bottomColor: "rgba(0,240,255,0.0)", lineWidth: 2, priceLineVisible: false });
  sVwap = chart.addLineSeries({ color: "#F0B90B", lineWidth: 2, lineStyle: 2, priceLineVisible: false, lastValueVisible: false, title: "均价" });
  sLeader = chart.addLineSeries({ color: "rgba(91,140,255,0.85)", lineWidth: 1, lineStyle: 1, priceLineVisible: false, lastValueVisible: false, title: "龙头" });
  sBandLo = chart.addLineSeries({ color: "rgba(246,70,93,0.55)", lineWidth: 1, lineStyle: 3, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
  sBandHi = chart.addLineSeries({ color: "rgba(14,203,129,0.5)", lineWidth: 1, lineStyle: 3, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
  sPrice.priceScale().applyOptions({ scaleMargins: { top: 0.08, bottom: 0.26 } });
  sVol = chart.addHistogramSeries({ priceFormat: { type: "volume" }, priceScaleId: "" });
  sVol.priceScale().applyOptions({ scaleMargins: { top: 0.8, bottom: 0 } });
  new ResizeObserver(() => chart.timeScale().fitContent()).observe($("chart"));
}

function renderChart(s) {
  if (!chart) return;
  const pts = s.chart || [];
  const th = s.thresholds || {};
  sPrice.setData(pts.map((d) => ({ time: d.t, value: d.p })));
  sVwap.setData(pts.map((d) => ({ time: d.t, value: d.v })));
  sLeader.setData(pts.filter((d) => d.l !== null).map((d) => ({ time: d.t, value: d.l })));
  sBandLo.setData(pts.map((d) => ({ time: d.t, value: d.v * (1 + (th.vwap_bias_buy ?? -0.014)) })));
  sBandHi.setData(pts.map((d) => ({ time: d.t, value: d.v * (1 + (th.vwap_bias_sell ?? 0.018)) })));
  sVol.setData(pts.map((d) => ({ time: d.t, value: d.vol, color: d.up ? "rgba(246,70,93,0.6)" : "rgba(14,203,129,0.6)" })));

  const times = new Set(pts.map((d) => d.t));
  const markers = [];
  (s.signals || []).forEach((g) => {
    let t = toSec(g.ts);
    while (t && !times.has(t) && t > 0) t -= 60;  // 对齐到图上已有的分钟
    if (!t || !times.has(t)) return;
    const buy = g.side === "BUY_T";
    if (g.approved) markers.push({ time: t, position: buy ? "belowBar" : "aboveBar", color: buy ? "#F6465D" : "#0ECB81",
      shape: buy ? "arrowUp" : "arrowDown", text: `${buy ? "B" : "S"} ${g.ai_score}分` });
    else markers.push({ time: t, position: buy ? "belowBar" : "aboveBar", color: "#5C6573", shape: "circle", text: "AI否" });
  });
  markers.sort((a, b) => a.time - b.time);
  sPrice.setMarkers(markers);

  priceLines.forEach((l) => sPrice.removePriceLine(l));
  priceLines = [];
  const pos = s.position || s.pending;
  if (pos) {
    const buy = pos.side === "BUY_T";
    priceLines.push(sPrice.createPriceLine({ price: pos.target, color: buy ? "#F6465D" : "#0ECB81", lineWidth: 1, lineStyle: 2, axisLabelVisible: true, title: "止盈" }));
    priceLines.push(sPrice.createPriceLine({ price: pos.stop, color: "#848E9C", lineWidth: 1, lineStyle: 2, axisLabelVisible: true, title: "止损" }));
    if (s.position) priceLines.push(sPrice.createPriceLine({ price: s.position.fill, color: "#F0B90B", lineWidth: 1, lineStyle: 0, axisLabelVisible: true, title: "成交" }));
  }
  // 换股票或多了新的分钟时重新铺满（第一次渲染时容器可能还没尺寸，所以不能只铺一次）
  const key = s.code + ":" + pts.length;
  if (lastSel !== key) { chart.timeScale().fitContent(); lastSel = key; }
}

/* ---------- 右上：胜率仪表盘 + 进度条 + 算子清单 ---------- */
function focusOp(s) {
  if (s.fired && s.fired.length) return s.fired[0];
  let best = null, bestR = -1;
  Object.entries(s.checks || {}).forEach(([op, cs]) => {
    const r = cs.filter((c) => c.ok).length / cs.length;
    if (r > bestR) { bestR = r; best = op; }
  });
  return best;
}

function renderGauge(s) {
  const op = focusOp(s);
  const st = op && s.calib && s.calib.stats ? s.calib.stats[op] : null;
  const arc = $("gaugeArc");
  const L = 276.5;
  if (st && st.n) {
    const r = st.win_rate || 0;
    $("gaugeVal").textContent = (r * 100).toFixed(1) + "%";
    arc.style.strokeDashoffset = L * (1 - r);
    arc.style.stroke = r >= 0.7 ? "#0ECB81" : r >= 0.5 ? "#F0B90B" : "#F6465D";
    const avg = st.avg_minutes ? `，平均 ${st.avg_minutes.toFixed(0)} 分钟达标` : "";
    const sample = s.calib.out_of_sample ? "样本外" : "样本内（天数不足）";
    const cost = s.calib.cost_pct != null ? `，成本 ${(s.calib.cost_pct * 100).toFixed(2)}%` : "";
    $("gaugeNote").innerHTML = `${sample}：最近 ${s.calib.days_stats} 个交易日 ${st.n} 次规则触发${avg}${cost}；` +
      `每周约 ${num(st.per_week, 1)} 次；未过 AI、非实盘统计；回放不含五档托单` +
      (st.n < 10 ? `<br><span style="color:#F0B90B">样本少于 10 次，只作参考</span>` : "");
  } else {
    $("gaugeVal").textContent = "--";
    arc.style.strokeDashoffset = L;
    $("gaugeNote").textContent = s.calib && s.calib.days_stats ? `最近 ${s.calib.days_stats} 个交易日该形态没出现过，暂无胜率` : "还没校准：收盘后跑 calibrate";
  }
  const fired = s.fired && s.fired.includes(op);
  $("gaugeOp").innerHTML = op ? `${esc(op)} <span class="side ${OPS_SIDE[op] === "BUY_T" ? "buy" : "sell"}">${OPS_SIDE[op] === "BUY_T" ? "正T" : "倒T"}</span>${fired ? ' <span style="color:#F0B90B">已触发</span>' : ""}` : "-";

  const row = s.row || {}, th = s.thresholds || {};
  const dev = row.dev, spread = (row.l_chg ?? 0) - (row.chg ?? 0), rsi = row.rsi;
  const devTh = dev !== undefined && dev !== null && dev < 0 ? th.vwap_bias_buy : th.vwap_bias_sell;
  const bars = [
    { label: "均线偏离", ratio: dev != null && devTh ? Math.min(1, Math.max(0, dev / devTh)) : 0,
      ok: dev != null && (dev <= th.vwap_bias_buy || dev >= th.vwap_bias_sell), text: `${pct(dev)} / ${pct(devTh)}` },
    { label: "龙头比价差", ratio: Math.min(1, Math.max(0, spread / (th.leader_spread_trigger || 0.02))),
      ok: spread >= th.leader_spread_trigger, text: `${pct(spread)} / ${pct(th.leader_spread_trigger, 1)}` },
    { label: "1分钟 RSI", ratio: rsi == null ? 0 : Math.min(1, Math.max(0, (100 - rsi) / (100 - (th.rsi_oversold || 25)))),
      ok: rsi != null && rsi < th.rsi_oversold, text: `${num(rsi, 0)} / < ${th.rsi_oversold}` },
  ];
  setHTML($("bars"), bars.map((b) => `<div class="bar-row"><span>${b.label}</span>
      <div class="bar ${b.ok ? "ok" : ""}"><i style="width:${(b.ratio * 100).toFixed(0)}%"></i></div>
      <span class="bar-val">${b.ok ? '<span class="ready">[已就绪]</span> ' : ""}${b.text}</span></div>`).join(""));

  setHTML($("ops"), Object.entries(s.checks || {}).map(([op, cs]) => {
    const n = cs.filter((c) => c.ok).length;
    const buy = OPS_SIDE[op] === "BUY_T";
    const st2 = s.calib && s.calib.stats ? s.calib.stats[op] : null;
    const hist = st2 && st2.n ? `历史 ${st2.n} 次 胜率 ${(st2.win_rate * 100).toFixed(0)}%` : "历史 0 次";
    return `<div class="op ${(s.fired || []).includes(op) ? "fired" : ""}">
      <div class="op-head"><span>${esc(op)} <span class="side ${buy ? "buy" : "sell"}">${buy ? "正T 先买后卖" : "倒T 先卖后买"}</span></span>
      <span class="muted small">${n}/${cs.length} · ${hist}</span></div>
      <div class="conds">${cs.map((c) => `<span class="cond ${c.ok ? "ok" : ""}" title="要求 ${esc(c.need)}">${c.ok ? "✓" : "✗"} ${esc(c.label)} ${esc(c.shown)}</span>`).join("")}</div></div>`;
  }).join(""));
}

/* ---------- 实时 AI 主判：只展示研究判断，绝不伪装成正式信号 ---------- */
function renderLive(s, d) {
  const live = s.live_ai || {}, g = d.live_ai || {}, v = (live.latest || {}).verdict_json || {};
  const latest = live.latest || {};
  const health = g.enabled ? `影子 ${g.queue_depth || 0} 排队 · ${g.last_ms == null ? "-" : g.last_ms + "ms"}` : "未启用";
  $("liveHealth").textContent = health;
  $("liveHealth").title = g.last_error || "每个有效行情版本独立入队；无每日AI调用上限；不推送、不下单";
  setHTML($("liveMeta"), `<span>影子记录 <b>${g.counts?.returned || 0}</b></span><span>返回时仍有效 <b>${g.counts?.current || 0}</b></span>` +
    `<span>已过期 <b>${g.counts?.stale || 0}</b></span><span>有效候选 <b>${g.counts?.candidate_current || 0}</b></span>` +
    `<span>本票排队 <b>${live.queue_depth || 0}</b></span><span class="muted">并发 ${g.workers || "-"} · 时效预算 ${g.max_latency_sec || 12}s · 不推送</span>`);
  if (!latest.id) {
    setHTML($("liveVerdict"), `<div class="muted">等待第一条模型判断。${g.last_error ? `<span class="bad">${esc(g.last_error)}</span>` : ""}</div>`);
  } else {
    const actionLabel = { PASS: "PASS 暂无机会", WATCH: "WATCH 形态观察", CANDIDATE: "CANDIDATE 研究候选" }[v.action] || "AI 返回异常";
    const dirLabel = { BUY_T: "正T方向", SELL_T: "倒T方向", NONE: "无方向" }[v.direction] || "";
    const valid = latest.eligible;
    const stateLabel = latest.error ? "✕ 调用失败" : valid ? (latest.source === "replay" ? "↺ 回放验证（非实时）" : "✓ 返回时仍有效") : "◷ 仅历史记录 / 已过期";
    const reasons = (latest.invalid_reasons || []).concat(v.note && !latest.error ? [v.note] : []);
    setHTML($("liveVerdict"), `<div class="live-head"><div><b>${esc(actionLabel)}</b> <span class="side ${v.direction === "BUY_T" ? "buy" : "sell"}">${esc(dirLabel)}</span></div>` +
      `<span class="confidence">${Math.round((v.confidence || 0) * 100)}<small>%</small></span></div>` +
      `<div class="live-regime">${esc(v.regime || latest.error || "未形成形态描述")}</div>` +
      `<div class="live-state ${valid ? "ok" : "warn"}">${stateLabel} · ${esc(latest.asked_at?.slice(11) || "-")} → ${esc(latest.returned_at?.slice(11) || "-")} · ${latest.ai_ms ?? "-"}ms</div>` +
      (reasons.length ? `<div class="muted small">${esc(reasons.join("；"))}</div>` : "") +
      `<div class="evidence"><b>支持证据</b><ul>${(v.evidence || []).map((x) => `<li>${esc(x)}</li>`).join("") || "<li>无</li>"}</ul></div>` +
      `<div class="evidence counter"><b>反证 / 不支持的理由</b><ul>${(v.counter_evidence || []).map((x) => `<li>${esc(x)}</li>`).join("") || "<li>无</li>"}</ul></div>` +
      `<div class="live-conditions"><span><b>确认条件</b>${esc(v.confirmation || "-")}</span><span><b>失效条件</b>${esc(v.invalidation || "-")}</span></div>` +
      `<div class="muted small">观察周期 ${v.horizon_minutes ?? "-"} 分钟 · 模型预估空间 ${num(v.expected_space_pct)}%（仅研究，未对账）</div>`);
  }
  const m = live.memory || {};
  setHTML($("liveMemory"), `<b>连续记忆</b> ${esc(m.phase || "尚未形成")} · ${esc(m.active_thesis || "暂无当前假设")}` +
    (m.key_levels?.length ? ` · 关键位 ${m.key_levels.map(esc).join(" / ")}` : ""));
  setHTML($("liveHistory"), (live.recent || []).slice(0, 8).map((r) => {
    const x = r.verdict_json || {};
    const label = r.error ? "错误" : x.action || "-";
    const replay = r.source === "replay";
    return `<div class="live-row ${r.eligible ? "current" : ""}"><span>${esc(r.asked_at?.slice(11, 16) || "-")}</span>` +
      `<b>${esc(label)}</b><span>${esc(x.direction === "BUY_T" ? "正T" : x.direction === "SELL_T" ? "倒T" : "-")}</span>` +
      `<span>${Math.round((x.confidence || 0) * 100)}%</span><span title="${esc(r.regime || "")}">${esc((r.regime || r.error || "-").slice(0, 22))}</span>` +
      `<span class="${replay ? "muted" : r.current ? "ok" : "muted"}">${replay ? "回放" : r.current ? "有效" : "过期"} · ${r.ai_ms ?? "-"}ms</span></div>`;
  }).join("") || `<div class="muted">尚无影子判断</div>`);
}

/* ---------- 右中：原规则 AI 裁判 + 状态机（对照通道） ---------- */
function renderAI(s) {
  setHTML($("states"), STATES.map(([k, label]) => `<span class="pill ${s.state === k ? "on" : ""}">${label}</span>`).join(""));
  const v = s.verdict;
  if (v) {
    const ok = v.approved;
    const col = ok ? (v.side === "BUY_T" ? "#F6465D" : "#0ECB81") : "#848E9C";
    setHTML($("verdict"), `<div class="head"><span><b style="color:${col}">${ok ? (v.side === "BUY_T" ? "建议执行正T" : "建议执行倒T") : "PASS 放弃"}</b>
        <span class="muted small">${esc(v.op)} · ${v.time}</span></span><span class="score" style="color:${col}">${v.confidence}<span class="muted small"> / 100</span></span></div>
      <div class="reason">${esc(v.reason || "-")}</div>${v.note ? `<div class="muted small">${esc(v.note)}</div>` : ""}`);
  } else {
    setHTML($("verdict"), `<div class="muted">这是原规则对照通道。实时AI主判请看上方独立面板；规则未触发不代表AI没有观点。</div>`);
  }
  const a = $("action");
  if (s.pending) {
    const p = s.pending, buy = p.side === "BUY_T";
    if (setHTML(a, `<div class="box"><b>${buy ? "正T：先买入" : "倒T：先卖出"}，${p.expires} 前没成交就放弃</b>
      <div class="kv"><div><span>建议价</span>${num(p.price)}</div><div><span>止盈</span>${num(p.target)}</div><div><span>止损</span>${num(p.stop)}</div></div>
      <div class="row-btns inline-inputs"><input id="fillPx" placeholder="成交价" value="${num(p.price)}"><input id="fillQty" placeholder="股数（可不填）">
      <button class="btn red" id="confirmBtn">已成交</button><button class="btn ghost" id="dismissBtn">放弃</button></div></div>`)) {
      $("confirmBtn").onclick = () => post("/api/confirm", { id: p.id, price: parseFloat($("fillPx").value) || null, shares: $("fillQty").value || null });
      $("dismissBtn").onclick = () => post("/api/dismiss", { id: p.id });
    }
  } else if (s.position) {
    const p = s.position, buy = p.side === "BUY_T";
    if (setHTML(a, `<div class="box"><b>持仓待了结（${buy ? "正T 等卖出" : "倒T 等买回"}）</b>
      <div class="kv"><div><span>成交</span>${num(p.fill)}</div><div><span>止盈</span>${num(p.target)}</div><div><span>止损</span>${num(p.stop)}</div></div>
      <div class="row-btns inline-inputs"><input id="closePx" placeholder="了结价"><button class="btn" id="closeBtn">我已了结</button></div></div>`)) {
      $("closeBtn").onclick = () => post("/api/close", { id: p.id, price: parseFloat($("closePx").value) || null });
    }
  } else {
    setHTML(a, s.state === "DONE_TODAY" ? `<div class="muted">今天的做T次数已用完，收工。</div>` : "");
  }
  setHTML($("timeline"), (s.timeline || []).map((t) => `<li>${esc(t)}</li>`).join("") || `<li>今天还没有事件</li>`);
}

/* ---------- 左下：锚定物矩阵 + 今日记录 ---------- */
function renderAnchors(s) {
  setHTML($("anchors"), `<tr><th>角色</th><th>名称</th><th>现价</th><th>涨跌</th><th>偏离均线</th><th>3分钟涨速</th></tr>` +
    (s.anchors || []).map((a) => `<tr><td>${a.role}</td><td>${esc(a.name)}</td><td>${num(a.price, a.price > 100 ? 2 : 3)}</td>
      <td class="${cls(a.chg)}">${a.chg == null ? "-" : (a.chg >= 0 ? "+" : "") + num(a.chg) + "%"}</td>
      <td class="${cls(a.dev)}">${pct(a.dev)}</td><td class="${cls(a.speed3)}">${pct(a.speed3)}</td></tr>`).join(""));
  const sig = s.signals || [];
  setHTML($("signals"), sig.length ? `<tr><th>时间</th><th>算子</th><th>价格</th><th>AI</th><th>结果</th></tr>` +
    sig.slice().reverse().map((g) => `<tr><td>${g.ts.slice(11, 16)}</td><td>${esc(g.op)}</td><td>${num(g.price)}</td>
      <td>${g.ai_action} ${g.ai_score}</td><td>${esc(g.state || "-")}</td></tr>`).join("")
    : `<tr><td class="muted">今天规则还没唤醒过 AI</td></tr>`);
}

/* ---------- 右下：推送中心 ---------- */
function renderPush(d) {
  const pc = d.push_cfg || {};
  [["pfFeishu", "feishu_webhook"], ["pfWecom", "wecom_webhook"], ["pfSct", "serverchan_key"],
   ["pfEmailUser", "email_user"], ["pfEmailCode", "email_auth_code"], ["pfEmailTo", "email_to"]].forEach(([id, k]) => {
    const el = $(id);
    if (document.activeElement !== el && !el.value) el.placeholder = pc[k] ? `已配置：${pc[k]}` : el.placeholder;
  });
  setHTML($("pushLog"), (d.push_log || []).map((l) => `<li><span>${l.ts.slice(5, 16)} ${esc(l.title)}</span>
    <span class="${l.ok ? "ok" : "bad"}">${esc(l.channel)} ${l.ok ? "✔ " + l.ms + "ms" : "✘ " + esc(l.error)}</span></li>`).join("")
    || `<li class="muted">还没有推送记录</li>`);
}

/* ---------- 总渲染 ---------- */
function render() {
  const d = DATA;
  if (!d || !d.stocks || !d.stocks.length) return;
  if (!SEL || !d.stocks.find((s) => s.code === SEL)) SEL = d.stocks[0].code;
  const s = d.stocks.find((x) => x.code === SEL);
  if (setHTML($("tabs"), d.stocks.map((x) => `<button class="tab ${x.code === SEL ? "active" : ""}" data-code="${x.code}">${esc(x.name)}<span class="st">${x.state}</span></button>`).join(""))) {
    document.querySelectorAll(".tab").forEach((b) => b.onclick = () => { SEL = b.dataset.code; try { localStorage.setItem("aiw_sel", SEL); } catch (e) { /* ignore */ } render(); });
  }
  $("phase").textContent = d.trading_day === false ? "休市" : d.phase;
  $("topState").textContent = `${s.name} ${s.state}`;
  $("topPush").textContent = d.channels.length ? d.channels.join("、") + " 已配置" : "未配置（只在终端打印）";
  const ah = d.ai_health || {};
  $("aiHealth").textContent = ah.available ? `正常 ${ah.calls ?? 0}/${ah.max_calls ?? "-"}` : "异常/未配置";
  $("aiHealth").style.color = ah.available ? "" : "var(--down, #F6465D)";
  $("aiHealth").title = ah.last_error || "原三算子审核通道，不是实时AI调用计数";
  $("updated").textContent = d.updated || "-";

  const q = s.quote || {};
  $("stName").textContent = `${s.name} ${s.code}`;
  $("stPrice").textContent = num(q["最新价"]);
  $("stPrice").className = "big " + cls(q["涨跌幅"]);
  $("stChg").textContent = q["涨跌幅"] == null ? "-" : (q["涨跌幅"] >= 0 ? "+" : "") + num(q["涨跌幅"]) + "%";
  $("stChg").className = "chg " + cls(q["涨跌幅"]);
  $("stDev").textContent = s.row && s.row.dev != null ? `偏离均价线 ${pct(s.row.dev)}` : "";
  const sb = $("staleBadge");
  const staleWarn = s.stale && d.phase === "盘中";   // 收盘后没有新分钟线是正常的
  sb.textContent = staleWarn ? "行情/分钟线过期，规则暂停" : "";
  sb.style.color = staleWarn ? "var(--warn)" : "";
  const leader = (s.anchors || []).find((a) => a.role.includes("龙头"));
  $("lgLeader").textContent = leader ? `对标龙头 ${leader.name}` : "对标龙头";

  const dev = s.row ? s.row.dev : null, th = s.thresholds || {};
  const alarm = $("alarm");
  if (dev != null && dev <= th.vwap_bias_buy) {
    alarm.className = "alarm"; alarm.textContent = `已跌破 85% 历史极值偏离带（${pct(dev)} ≤ ${pct(th.vwap_bias_buy)}）`;
    $("chartPanel").classList.add("alarm-buy");
  } else if (dev != null && dev >= th.vwap_bias_sell) {
    alarm.className = "alarm sell"; alarm.textContent = `已冲出 85% 历史极值偏离带（${pct(dev)} ≥ ${pct(th.vwap_bias_sell)}）`;
    $("chartPanel").classList.remove("alarm-buy");
  } else { alarm.className = "alarm hidden"; $("chartPanel").classList.remove("alarm-buy"); }

  renderChart(s); renderGauge(s); renderLive(s, d); renderAI(s); renderAnchors(s); renderPush(d);
}

async function post(url, body) {
  const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const j = await r.json().catch(() => ({}));
  await refresh();
  return j;
}
async function refresh() {
  try { DATA = await (await fetch("/api/state")).json(); render(); } catch (e) { /* 等 SSE */ }
}

$("askBtn").onclick = async () => {
  $("askBtn").disabled = true; $("askMsg").textContent = "AI 审核中…";
  const j = await post("/api/ask", { code: SEL });
  $("askMsg").textContent = j.result === "ok" ? "" : j.result || "";
  $("askBtn").disabled = false;
};
$("saveBtn").onclick = async () => {
  const body = {};
  [["pfFeishu", "feishu_webhook"], ["pfWecom", "wecom_webhook"], ["pfSct", "serverchan_key"],
   ["pfEmailUser", "email_user"], ["pfEmailCode", "email_auth_code"], ["pfEmailTo", "email_to"]].forEach(([id, k]) => { if ($(id).value.trim()) body[k] = $(id).value.trim(); });
  if (!Object.keys(body).length) { $("pushMsg").textContent = "没有填写新内容"; return; }
  const j = await post("/api/push/config", body);
  ["pfFeishu", "pfWecom", "pfSct", "pfEmailUser", "pfEmailCode", "pfEmailTo"].forEach((id) => $(id).value = "");
  $("pushMsg").textContent = j.channels && j.channels.length ? `已保存：${j.channels.join("、")}` : "已保存";
};
$("testBtn").onclick = async () => {
  $("pushMsg").textContent = "发送中…";
  const j = await post("/api/push/test", { code: SEL });
  $("pushMsg").textContent = Array.isArray(j.result) ? j.result.map((r) => `${r.channel} ${r.ok ? "成功 " + r.ms + "ms" : "失败 " + r.error}`).join("；") : (j.result || "");
};

initChart();
refresh();
const es = new EventSource("/api/stream");
es.onmessage = (ev) => { try { DATA = JSON.parse(ev.data); render(); } catch (e) { console.error(e); } };
