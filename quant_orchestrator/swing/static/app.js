/* QUANT·SWING V2.2 — Reference-grade Master-Detail Frontend (100% Real Backend Wired) */
const ICONS = {
  ChartNoAxesCombined: '<path d="M12 16v5"/><path d="M16 14v7"/><path d="M20 10v11"/><path d="m22 3-8.646 8.646a.5.5 0 0 1-.708 0L9.354 8.354a.5.5 0 0 0-.707 0L2 15"/><path d="M4 18v3"/><path d="M8 14v7"/>',
  Activity: '<path d="M22 12h-2.48a2 2 0 0 0-1.93 1.46l-2.35 8.36a.25.25 0 0 1-.48 0L9.24 2.18a.25.25 0 0 0-.48 0l-2.35 8.36A2 2 0 0 1 4.49 12H2"/>',
  ChartCandlestick: '<path d="M9 5v4"/><rect width="4" height="6" x="7" y="9" rx="1"/><path d="M9 15v2"/><path d="M17 3v2"/><rect width="4" height="8" x="15" y="5" rx="1"/><path d="M17 13v3"/><path d="M3 3v16a2 2 0 0 0 2 2h16"/>',
  Wallet: '<path d="M19 7V4a1 1 0 0 0-1-1H5a2 2 0 0 0 0 4h15a1 1 0 0 1 1 1v4h-3a2 2 0 0 0 0 4h3a1 1 0 0 0 1-1v-2a1 1 0 0 0-1-1"/><path d="M3 5v14a2 2 0 0 0 2 2h15a1 1 0 0 0 1-1v-4"/>',
  ShieldCheck: '<path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"/><path d="m9 12 2 2 4-4"/>',
  ShieldAlert: '<path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"/><path d="M12 8v4"/><path d="M12 16h.01"/>',
  Eye: '<path d="M2.062 12.348a1 1 0 0 1 0-.696 10.75 10.75 0 0 1 19.876 0 1 1 0 0 1 0 .696 10.75 10.75 0 0 1-19.876 0"/><circle cx="12" cy="12" r="3"/>',
  EyeOff: '<path d="M10.733 5.076a10.744 10.744 0 0 1 11.205 6.575 1 1 0 0 1 0 .696 10.747 10.747 0 0 1-1.444 2.49"/><path d="M14.084 14.158a3 3 0 0 1-4.242-4.242"/><path d="M17.479 17.499a10.75 10.75 0 0 1-15.417-5.151 1 1 0 0 1 0-.696 10.75 10.75 0 0 1 4.446-5.143"/><path d="m2 2 20 20"/>',
  Sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2"/><path d="M12 20v2"/><path d="m4.93 4.93 1.41 1.41"/><path d="m17.66 17.66 1.41 1.41"/><path d="M2 12h2"/><path d="M20 12h2"/><path d="m6.34 17.66-1.41 1.41"/><path d="m19.07 4.93-1.41 1.41"/>',
  Moon: '<path d="M20.985 12.486a9 9 0 1 1-9.473-9.472c.405-.022.617.46.402.803a6 6 0 0 0 8.268 8.268c.344-.215.825-.004.803.401"/>',
  Settings: '<path d="M9.671 4.136a2.34 2.34 0 0 1 4.659 0 2.34 2.34 0 0 0 3.319 1.915 2.34 2.34 0 0 1 2.33 4.033 2.34 2.34 0 0 0 0 3.831 2.34 2.34 0 0 1-2.33 4.033 2.34 2.34 0 0 0-3.319 1.915 2.34 2.34 0 0 1-4.659 0 2.34 2.34 0 0 0-3.32-1.915 2.34 2.34 0 0 1-2.33-4.033 2.34 2.34 0 0 0 0-3.831A2.34 2.34 0 0 1 6.35 6.051a2.34 2.34 0 0 0 3.319-1.915"/><circle cx="12" cy="12" r="3"/>',
  SlidersHorizontal: '<path d="M10 5H3"/><path d="M12 19H3"/><path d="M14 3v4"/><path d="M16 17v4"/><path d="M21 12h-9"/><path d="M21 19h-5"/><path d="M21 5h-7"/><path d="M8 10v4"/><path d="M8 12H3"/>',
  ScanLine: '<path d="M3 7V5a2 2 0 0 1 2-2h2"/><path d="M17 3h2a2 2 0 0 1 2 2v2"/><path d="M21 17v2a2 2 0 0 1-2 2h-2"/><path d="M7 21H5a2 2 0 0 1-2-2v-2"/><path d="M7 12h10"/>',
  ScanSearch: '<path d="M3 7V5a2 2 0 0 1 2-2h2"/><path d="M17 3h2a2 2 0 0 1 2 2v2"/><path d="M21 17v2a2 2 0 0 1-2 2h-2"/><path d="M7 21H5a2 2 0 0 1-2-2v-2"/><circle cx="12" cy="12" r="3"/><path d="m16 16-1.9-1.9"/>',
  Search: '<path d="m21 21-4.34-4.34"/><circle cx="11" cy="11" r="8"/>',
  Plus: '<path d="M5 12h14"/><path d="M12 5v14"/>',
  X: '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
  ChevronRight: '<path d="m9 18 6-6-6-6"/>',
  ChevronDown: '<path d="m6 9 6 6 6-6"/>',
  ChevronUp: '<path d="m18 15-6-6-6 6"/>',
  ChevronsUpDown: '<path d="m7 15 5 5 5-5"/><path d="m7 9 5-5 5 5"/>',
  FileText: '<path d="M6 22a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h8a2.4 2.4 0 0 1 1.704.706l3.588 3.588A2.4 2.4 0 0 1 20 8v12a2 2 0 0 1-2 2z"/><path d="M14 2v5a1 1 0 0 0 1 1h5"/><path d="M10 9H8"/><path d="M16 13H8"/><path d="M16 17H8"/>',
  Star: '<path d="M11.525 2.295a.53.53 0 0 1 .95 0l2.31 4.679a2.123 2.123 0 0 0 1.595 1.16l5.166.756a.53.53 0 0 1 .294.904l-3.736 3.638a2.123 2.123 0 0 0-.611 1.878l.882 5.14a.53.53 0 0 1-.771.56l-4.618-2.428a2.122 2.122 0 0 0-1.973 0L6.396 21.01a.53.53 0 0 1-.77-.56l.881-5.139a2.122 2.122 0 0 0-.611-1.879L2.16 9.795a.53.53 0 0 1 .294-.906l5.165-.755a2.122 2.122 0 0 0 1.597-1.16z"/>',
  CircleCheck: '<circle cx="12" cy="12" r="10"/><path d="m9 12 2 2 4-4"/>',
  CircleMinus: '<circle cx="12" cy="12" r="10"/><path d="M8 12h8"/>',
  LayoutDashboard: '<rect width="7" height="9" x="3" y="3" rx="1"/><rect width="7" height="5" x="14" y="3" rx="1"/><rect width="7" height="9" x="14" y="12" rx="1"/><rect width="7" height="5" x="3" y="16" rx="1"/>',
  ChartColumn: '<path d="M3 3v16a2 2 0 0 0 2 2h16"/><path d="M18 17V9"/><path d="M13 17V5"/><path d="M8 17v-3"/>',
  FlaskConical: '<path d="M14 2v6a2 2 0 0 0 .245.96l5.51 10.08A2 2 0 0 1 18 22H6a2 2 0 0 1-1.755-2.96l5.51-10.08A2 2 0 0 0 10 8V2"/><path d="M6.453 15h11.094"/><path d="M8.5 2h7"/>',
  ListChecks: '<path d="M13 5h8"/><path d="M13 12h8"/><path d="M13 19h8"/><path d="m3 17 2 2 4-4"/><path d="m3 7 2 2 4-4"/>',
  Maximize2: '<path d="M15 3h6v6"/><path d="m21 3-7 7"/><path d="m3 21 7-7"/><path d="M9 21H3v-6"/>',
  Minimize2: '<path d="m14 10 7-7"/><path d="M20 10h-6V4"/><path d="m3 21 7-7"/><path d="M4 14h6v6"/>',
  ZoomIn: '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/><path d="M11 8v6"/><path d="M8 11h6"/>',
  ZoomOut: '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/><path d="M8 11h6"/>',
  RotateCcw: '<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/>',
  RefreshCw: '<path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/>',
  LockKeyhole: '<circle cx="12" cy="16" r="1"/><rect x="3" y="10" width="18" height="12" rx="2"/><path d="M7 10V7a5 5 0 0 1 10 0v3"/>',
  BriefcaseBusiness: '<path d="M12 12h.01"/><path d="M16 6V4a2 2 0 0 0-2-2h-4a2 2 0 0 0-2 2v2"/><path d="M22 13a18.15 18.15 0 0 1-20 0"/><rect width="20" height="14" x="2" y="6" rx="2"/>',
  ScrollText: '<path d="M15 12h-5"/><path d="M15 8h-5"/><path d="M19 17V5a2 2 0 0 0-2-2H4"/><path d="M8 21h12a2 2 0 0 0 2-2v-1a1 1 0 0 0-1-1H11a1 1 0 0 0-1 1v1a2 2 0 1 1-4 0V5a2 2 0 1 0-4 0v2a1 1 0 0 0 1 1h3"/>',
  Radio: '<path d="M16.247 7.761a6 6 0 0 1 0 8.478"/><path d="M19.075 4.933a10 10 0 0 1 0 14.134"/><path d="M4.925 19.067a10 10 0 0 1 0-14.134"/><path d="M7.753 16.239a6 6 0 0 1 0-8.478"/><circle cx="12" cy="12" r="2"/>',
  ClipboardList: '<rect width="8" height="4" x="8" y="2" rx="1" ry="1"/><path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"/><path d="M12 11h4"/><path d="M12 16h4"/><path d="M8 11h.01"/><path d="M8 16h.01"/>',
  Bell: '<path d="M10.268 21a2 2 0 0 0 3.464 0"/><path d="M3.262 15.326A1 1 0 0 0 4 17h16a1 1 0 0 0 .74-1.673C19.41 13.956 18 12.499 18 8A6 6 0 0 0 6 8c0 4.499-1.411 5.956-2.738 7.326"/>',
  LoaderCircle: '<path d="M21 12a9 9 0 1 1-6.219-8.56"/>',
};

const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const icon = (name, size = 18, stroke = 1.85, cls = '') =>
  `<svg class="ico ${cls}" aria-hidden="true" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="${stroke}" stroke-linecap="round" stroke-linejoin="round">${ICONS[name] || ''}</svg>`;
const btn = (action, name, title, cls = '', size = 18) =>
  `<button type="button" class="iconbtn ${cls}" data-action="${action}" title="${esc(title)}" aria-label="${esc(title)}">${icon(name, size)}</button>`;
const money = (v, d = 2) => Number(v || 0).toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
const fixed = n => (n == null || Number.isNaN(Number(n))) ? '--' : Number(n).toFixed(2);
const pct = v => (Number(v) > 0 ? '+' : '') + fixed(v) + '%';
const color = v => Number(v) > 0 ? 'up' : Number(v) < 0 ? 'down' : '';
const css = n => getComputedStyle(document.documentElement).getPropertyValue('--' + n).trim();

const INDEX_ORDER = [
  ['sh000001', '上证指数'],
  ['sz399001', '深证成指'],
  ['sz399107', '深证A指'],
  ['sz399006', '创业板指'],
  ['sh000852', '中证1000'],
];
const STRAT_META = {
  A_deep_dip: { g: 1, label: 'A 深水' },
  B_anti_nuke: { g: 2, label: 'B 反核' },
  C_ma_swing: { g: 3, label: 'C 波段' },
  D_cycle_rot: { g: 4, label: 'D 轮动' },
};
const GROUPS = [
  { key: 'ALL', label: '全部' },
  { key: 'A_deep_dip', label: 'A 深水' },
  { key: 'B_anti_nuke', label: 'B 反核' },
  { key: 'C_ma_swing', label: 'C 波段' },
  { key: 'D_cycle_rot', label: 'D 轮动' },
];
const PERIODS = [
  { key: 'minute', label: '分时' },
  { key: 'day', label: '日K' },
  { key: 'week', label: '周K' },
  { key: 'month', label: '月K' },
];
const REGIME_MAP = {
  PASS: { text: '多头活跃', cls: 'down', ico: 'ShieldCheck' },
  REDUCE: { text: '破均线防守', cls: 'warn', ico: 'ShieldAlert' },
  ICE_PANIC: { text: '冰点错杀', cls: 'g2', ico: 'Activity' },
  FREEZE: { text: '空仓熔断', cls: 'up', ico: 'LockKeyhole' },
};

const ui = {
  tab: 'home',         // home | test | blind
  group: 'ALL',
  search: false,
  query: '',
  onlyFav: false,
  onlyPass: false,
  sort: '',            // '' | 'price' | 'ai'
  order: -1,
  selectedCode: '',
  period: 'day',       // minute | day | week | month
  showMA: true,
  large: false,
  ledger: 0,           // 0: 持仓, 1: 信号, 2: 已结, 3: 已忽略
  hidden: localStorage.getItem('qs-hidden') === '1',
  favs: JSON.parse(localStorage.getItem('qs-favs') || '[]'),
  blindRevealed: {},
  blindGuess: {},
  settingsTab: 0,
};

let S = null;               // live /api/state payload
let backtestReport = null;
let blindtestData = null;
let llmOverviewCache = null; // cached /api/llm/overview
const chartCache = new Map(); // `${symbol}:${period}` -> { ts, data }
const chartView = new Map();  // `${symbol}:${period}` -> { count, end }
const sparkCache = new Map(); // symbol -> { prev_close, pts }
let sparkReqKey = '';
const chartFetching = new Set();
let sse = null;

/* ---------------- API Helpers ---------------- */
async function api(url, opts = {}) {
  const res = await fetch(url, {
    headers: { 'Content-Type': 'application/json' },
    ...opts,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || data.msg || `HTTP ${res.status}`);
  return data;
}

function stockPrice(w) {
  return (w.live && w.live.price > 0) ? Number(w.live.price) : Number(w.prev_close || 0);
}
function stockChg(w) {
  if (w.live && w.live.chg != null) return Number(w.live.chg);
  const pc = Number(w.prev_chg || 0);
  return Math.abs(pc) <= 0.35 ? pc * 100 : pc;
}
function stockScore(w) {
  if (w.ai_score != null && Number(w.ai_score) >= 0) return Math.round(Number(w.ai_score));
  return Math.round(Number(w.quant_score ?? w.score ?? 0));
}
function stockEntryRange(w) {
  const base = Number(w.prev_close || stockPrice(w) || 0);
  const lo = w.entry_low != null ? Number(w.entry_low) : (base > 0 ? base * (1 + Number(w.entry_low_pct ?? -0.085)) : null);
  const hi = w.entry_high != null ? Number(w.entry_high) : (base > 0 ? base * (1 + Number(w.entry_high_pct ?? -0.040)) : null);
  return [lo, hi];
}
function tcSym(code) {
  const c = String(code || '').trim().toLowerCase();
  if (c.startsWith('sh') || c.startsWith('sz')) return c;
  return c.startsWith('6') ? 'sh' + c : 'sz' + c;
}

function activeWatchlist() {
  return (S?.watchlist || []).filter(w => w.status !== 'IGNORED');
}
function ignoredWatchlist() {
  return (S?.watchlist || []).filter(w => w.status === 'IGNORED');
}
function filteredWatchlist() {
  const q = ui.query.trim().toLowerCase();
  const minAi = Number(S?.config?.ai_min_score ?? 65);
  return activeWatchlist().filter(w => {
    if (ui.group !== 'ALL' && w.strategy !== ui.group) return false;
    if (ui.onlyFav && !ui.favs.includes(w.code) && w.status !== 'PINNED') return false;
    if (ui.onlyPass && stockScore(w) < minAi) return false;
    if (q && !(w.name + w.code + (w.sector || '')).toLowerCase().includes(q)) return false;
    return true;
  }).sort((a, b) => {
    if (!ui.sort) return 0;
    const va = ui.sort === 'price' ? stockPrice(a) : stockScore(a);
    const vb = ui.sort === 'price' ? stockPrice(b) : stockScore(b);
    return ui.order * (va - vb);
  });
}
function currentStock() {
  const list = filteredWatchlist();
  if (!list.length) return null;
  let found = list.find(w => w.code === ui.selectedCode);
  if (!found) {
    found = list[0];
    ui.selectedCode = found.code;
  }
  return found;
}

/* ---------------- Chart & Sparkline Data ---------------- */
async function ensureSparklines() {
  const syms = INDEX_ORDER.map(([k]) => k).concat(activeWatchlist().map(w => tcSym(w.code)));
  const key = syms.join(',');
  if (!key || key === sparkReqKey) return;
  sparkReqKey = key;
  try {
    const res = await api(`/api/sparklines?codes=${encodeURIComponent(key)}`);
    Object.entries(res.series || {}).forEach(([k, v]) => sparkCache.set(k, v));
    $$('canvas.spark, canvas.tiny').forEach(drawSpark);
  } catch (_) {}
}

async function ensureMainChart(code, period) {
  if (!code) return;
  const sym = tcSym(code);
  const key = `${sym}:${period}`;
  const hit = chartCache.get(key);
  if (hit && hit.data?.ok && hit.data.bars?.length && Date.now() - hit.ts < 30000) {
    renderLegendAndPlot();
    return;
  }
  if (chartFetching.has(key)) return;
  chartFetching.add(key);
  renderLegendAndPlot();
  try {
    const res = await api(`/api/chart/${encodeURIComponent(sym)}?period=${encodeURIComponent(period)}`);
    if (res && res.ok && Array.isArray(res.bars) && res.bars.length) {
      chartCache.set(key, { ts: Date.now(), data: res });
    }
  } catch (_) {
    // 失败不写入 30s 缓存，允许切换周期或再次触发时立即重试
  } finally {
    chartFetching.delete(key);
    const cur = currentStock();
    if (cur && `${tcSym(cur.code)}:${ui.period}` === key) {
      renderLegendAndPlot();
    }
  }
}

/* ---------------- Canvas Drawing ---------------- */
function canvasCtx(canvas) {
  const w = canvas.clientWidth, h = canvas.clientHeight;
  const d = Math.min(3, window.devicePixelRatio || 1);
  canvas.width = Math.round(w * d);
  canvas.height = Math.round(h * d);
  const c = canvas.getContext('2d');
  c.scale(d, d);
  c.lineJoin = 'round';
  return { w, h, c };
}
function trace(c, arr, x, y, stroke, width = 1.35) {
  c.beginPath();
  arr.forEach((v, i) => (i ? c.lineTo(x(i), y(v)) : c.moveTo(x(i), y(v))));
  c.strokeStyle = stroke;
  c.lineWidth = width;
  c.stroke();
}

function drawSpark(canvas) {
  const { c, w, h } = canvasCtx(canvas);
  if (!w || !h) return;
  const sym = canvas.dataset.sym;
  const chg = Number(canvas.dataset.chg || 0);
  const small = canvas.classList.contains('tiny');
  const col = css(color(chg) || 'muted');
  const cached = sparkCache.get(sym);
  const pts = cached?.pts || [];
  if (pts.length < 2) {
    // Draw subtle baseline while real sparkline loads (never fake curve!)
    c.beginPath();
    c.setLineDash([3, 3]);
    c.strokeStyle = css('grid');
    c.lineWidth = 1;
    c.moveTo(1, h / 2);
    c.lineTo(w - 1, h / 2);
    c.stroke();
    return;
  }
  const min = Math.min(...pts), max = Math.max(...pts);
  const span = max - min || 1;
  const x = j => 0.8 + (w - 1.6) * j / (pts.length - 1);
  const y = v => h - 3 - (h - 6) * (v - min) / span;
  trace(c, pts, x, y, col, small ? 1.35 : 1.55);
  c.lineTo(x(pts.length - 1), h);
  c.lineTo(0.8, h);
  c.closePath();
  const fill = c.createLinearGradient(0, 0, 0, h);
  fill.addColorStop(0, col + '3d');
  fill.addColorStop(1, col + '03');
  c.fillStyle = fill;
  c.fill();
}

const DEFAULT_KLINE_BARS = 65;
const MIN_VIEW_BARS = 12;

function getChartBars(sym, period) {
  return chartCache.get(`${sym}:${period}`)?.data?.bars || [];
}

function resolveView(sym, period, allBars) {
  const total = allBars.length;
  const isMin = period === 'minute';
  const defCount = isMin ? total : Math.min(total, DEFAULT_KLINE_BARS);
  if (!total) return { start: 0, end: 0, count: 0, total: 0, isDefault: true };
  const key = `${sym}:${period}`;
  const saved = chartView.get(key);
  let count = saved ? saved.count : defCount;
  count = Math.max(Math.min(MIN_VIEW_BARS, total), Math.min(total, Math.round(count)));
  let end = saved ? saved.end : total;
  end = Math.max(count, Math.min(total, Math.round(end)));
  const start = Math.max(0, end - count);
  const isDefault = (count === defCount && end === total);
  return { start, end, count, total, isDefault };
}

function zoomCurrentChart(factor, anchorRatio = 0.85) {
  const s = currentStock();
  if (!s) return;
  const sym = tcSym(s.code);
  const allBars = getChartBars(sym, ui.period);
  if (allBars.length <= MIN_VIEW_BARS) return;
  const v = resolveView(sym, ui.period, allBars);
  const total = v.total;
  const ratio = Math.max(0, Math.min(1, anchorRatio));
  const anchorIdx = v.start + v.count * ratio;
  let nextCount = Math.round(v.count * factor);
  if (nextCount === v.count) nextCount = factor < 1 ? v.count - 2 : v.count + 2;
  nextCount = Math.max(Math.min(MIN_VIEW_BARS, total), Math.min(total, nextCount));
  let nextStart = Math.round(anchorIdx - nextCount * ratio);
  let nextEnd = nextStart + nextCount;
  if (nextEnd > total) { nextEnd = total; nextStart = total - nextCount; }
  if (nextStart < 0) { nextStart = 0; nextEnd = nextCount; }
  chartView.set(`${sym}:${ui.period}`, { count: nextCount, end: nextEnd });
  renderLegendAndPlot();
}

function panCurrentChart(deltaBars) {
  const s = currentStock();
  if (!s || !deltaBars) return;
  const sym = tcSym(s.code);
  const allBars = getChartBars(sym, ui.period);
  if (!allBars.length) return;
  const v = resolveView(sym, ui.period, allBars);
  const nextEnd = Math.max(v.count, Math.min(v.total, Math.round(v.end + deltaBars)));
  if (nextEnd === v.end) return;
  chartView.set(`${sym}:${ui.period}`, { count: v.count, end: nextEnd });
  renderLegendAndPlot();
}

function resetCurrentChartView() {
  const s = currentStock();
  if (!s) return;
  chartView.delete(`${tcSym(s.code)}:${ui.period}`);
  renderLegendAndPlot();
}

function chartLegendHtml(bars, period, barOverride = null) {
  if (!bars || !bars.length) return '<span class="muted">加载真实行情中…</span>';
  const d = barOverride || bars[bars.length - 1];
  if (period === 'minute') {
    return `<span class="ma5">均价 &nbsp;${fixed(d.avg)}</span><span class="blue">分时 &nbsp;${fixed(d.v)}</span>`;
  }
  return `<span class="ma5">MA5 &nbsp;${fixed(d.ma5)}</span><span class="ma10">MA10 &nbsp;${fixed(d.ma10)}</span><span class="ma20">MA20 &nbsp;${fixed(d.ma20)}</span>`;
}

function drawMainPlot(cv, pointer) {
  const { c, w, h } = canvasCtx(cv);
  if (!w || !h) return;
  const s = currentStock();
  if (!s) return;
  const sym = tcSym(s.code);
  const hit = chartCache.get(`${sym}:${ui.period}`);
  const allBars = hit?.data?.bars || [];
  const tip = $('#tooltip');

  if (!allBars.length) {
    c.fillStyle = css('muted');
    c.font = '13px ' + css('font');
    c.textAlign = 'center';
    c.textBaseline = 'middle';
    const curKey = `${sym}:${ui.period}`;
    c.fillText(chartFetching.has(curKey) ? '正在拉取真实行情…' : '暂无该周期 K 线数据（切换周期可重试）', w / 2, h / 2);
    if (tip) tip.hidden = true;
    return;
  }

  const isMin = ui.period === 'minute';
  const view = resolveView(sym, ui.period, allBars);
  const bars = allBars.slice(view.start, view.end);
  const n = bars.length;
  const resetBtn = $('[data-action="zoom-reset"]');
  if (resetBtn) resetBtn.hidden = view.isDefault;

  const ink = css('muted'), grid = css('grid'), up = css('up'), down = css('down'), blue = css('blue');
  const curPx = stockPrice(s) || allBars[allBars.length - 1].v;
  const curChg = stockChg(s);
  const priceColor = css(color(curChg) || 'blue');
  const end = w - 52;
  const step = (end - 6) / Math.max(1, n);

  let max = Math.max(...bars.map(d => isMin ? d.v : d.high));
  let min = Math.min(...bars.map(d => isMin ? d.v : d.low));
  const volMax = Math.max(1, ...bars.map(d => Number(d.vol || 0)));
  if (ui.showMA && !isMin) {
    bars.forEach(d => {
      if (d.ma5) { max = Math.max(max, d.ma5); min = Math.min(min, d.ma5); }
      if (d.ma10) { max = Math.max(max, d.ma10); min = Math.min(min, d.ma10); }
      if (d.ma20) { max = Math.max(max, d.ma20); min = Math.min(min, d.ma20); }
    });
  }
  if (isMin && hit?.data?.prev_close > 0) {
    max = Math.max(max, hit.data.prev_close);
    min = Math.min(min, hit.data.prev_close);
  }
  const span = (max - min) || (curPx * 0.02 || 1);
  max += span * 0.06;
  min -= span * 0.06;

  const bottom = h - 25, top = 12, base = bottom - Math.max(38, h * 0.185), volH = bottom - base - 9;
  const x = i => 4 + (i + 0.5) * step;
  const y = v => top + (max - v) / (max - min) * (base - top);
  const drawLine = (x1, y1, x2, y2, col, dash = []) => {
    c.beginPath(); c.setLineDash(dash); c.strokeStyle = col; c.lineWidth = 1;
    c.moveTo(x1, y1); c.lineTo(x2, y2); c.stroke(); c.setLineDash([]);
  };
  const drawTxt = (str, xx, yy, col, align = 'left', sz = 11.5) => {
    c.textAlign = align; c.font = sz + 'px ' + css('font'); c.fillStyle = col;
    c.textBaseline = 'middle'; c.fillText(str, xx, yy);
  };
  const drawTag = (str, xx, yy, col, fg = '#fff') => {
    c.fillStyle = col; c.beginPath(); c.roundRect(xx, yy - 9.5, 49, 19, 3); c.fill();
    drawTxt(str, xx + 24.5, yy + 0.4, fg, 'center', 11.5);
  };

  for (let i = 0; i <= 4; i++) {
    const val = max - (max - min) * i / 4;
    const yy = y(val);
    drawLine(0, Math.round(yy) + 0.5, end, Math.round(yy) + 0.5, grid, [4, 4]);
    if (Math.abs(yy - y(curPx)) > 17 || view.end < view.total) drawTxt(fixed(val), w - 3, yy, ink, 'right');
  }
  const tickCount = Math.min(n, w < 460 ? 4 : w < 800 ? 5 : 7);
  for (let i = 0; i < tickCount; i++) {
    const idx = tickCount === 1 ? 0 : Math.floor(i / (tickCount - 1) * (n - 1));
    const xx = x(idx), dt = bars[idx].date;
    drawLine(Math.round(xx) + 0.5, top, Math.round(xx) + 0.5, bottom, grid, [3, 4]);
    const lbl = isMin ? dt : (ui.period === 'month' ? dt.slice(0, 7).replace('-', '/') : dt.slice(5).replace('-', '/'));
    drawTxt(lbl, xx, h - 9, ink, i === 0 ? 'left' : i === tickCount - 1 ? 'right' : 'center');
  }
  drawLine(0, bottom + 0.5, end, bottom + 0.5, grid);

  const bw = Math.min(28, Math.max(1, Math.floor(step * 0.68)));
  bars.forEach((d, i) => {
    const xx = x(i);
    const prevV = i > 0 ? bars[i - 1].v : d.o;
    const col = isMin ? (d.v >= prevV ? up : down) : (d.v >= d.o ? up : down);
    c.fillStyle = col;
    if (!isMin) {
      const xpos = Math.floor(xx) + 0.5;
      drawLine(xpos, y(d.high), xpos, y(d.low), col);
      c.fillRect(Math.round(xx - bw / 2), Math.min(y(d.o), y(d.v)), bw, Math.max(1.4, Math.abs(y(d.o) - y(d.v))));
    }
    const vh = volH * (Number(d.vol || 0) / volMax);
    c.globalAlpha = 0.66;
    c.fillRect(Math.round(xx - bw / 2), bottom - vh, bw, vh);
    c.globalAlpha = 1;
  });

  if (isMin) {
    trace(c, bars.map(d => d.v), x, y, blue, 1.7);
    c.lineTo(x(n - 1), base); c.lineTo(x(0), base); c.closePath();
    const fill = c.createLinearGradient(0, 0, 0, base);
    fill.addColorStop(0, blue + '42');
    fill.addColorStop(1, blue + '04');
    c.fillStyle = fill;
    c.fill();
  }
  if (ui.showMA) {
    if (!isMin) {
      [5, 10, 20].forEach(k => trace(c, bars.map(d => d['ma' + k]), x, y, css('ma' + k), 1.45));
    } else {
      trace(c, bars.map(d => d.avg), x, y, css('ma5'), 1.35);
    }
  }

  if (view.end === view.total || (curPx >= min && curPx <= max)) {
    const py = Math.min(base, Math.max(top, y(curPx)));
    drawLine(0, py, end, py, priceColor + 'bb', [4, 4]);
    drawTag(fixed(curPx), w - 49, py, priceColor, document.documentElement.dataset.theme === 'dark' ? '#10151d' : '#fff');
  }
  drawTxt('VOL', w - 2, base + 14, ink, 'right', 11);

  if (!view.isDefault) {
    const rangeTxt = `显示 ${n}/${view.total} 根 · 滚轮缩放 / 拖拽看历史 / 双击复原`;
    drawTxt(rangeTxt, 6, top + 6, ink, 'left', 11);
  }

  const leg = $('.legend');
  if (!tip) return;
  tip.hidden = !pointer;
  if (pointer) {
    const i = Math.max(0, Math.min(n - 1, Math.floor((pointer.x - 4) / step)));
    const d = bars[i];
    if (leg && ui.showMA) leg.innerHTML = chartLegendHtml(bars, ui.period, d);
    drawLine(x(i), top, x(i), bottom, ink, [3, 3]);
    const yy = Math.min(base, Math.max(top, pointer.y));
    drawLine(0, yy, end, yy, ink, [3, 3]);
    drawTag(fixed(max - (yy - top) / (base - top) * (max - min)), w - 49, yy, css('muted'), css('card'));
    const volStr = d.vol >= 10000 ? (d.vol / 10000).toFixed(1) + '万手' : Math.round(d.vol) + '手';
    const rows = isMin
      ? [['价格', fixed(d.v)], ['均价', fixed(d.avg)], ['成交量', volStr]]
      : [['开盘', fixed(d.o)], ['最高', fixed(d.high)], ['最低', fixed(d.low)], ['收盘', fixed(d.v)], ['成交量', volStr]];
    tip.innerHTML = `<b>${esc(d.date)}</b>` + rows.map(([k, v]) => `<div class="spread"><span class="muted">${k}</span><b>${v}</b></div>`).join('');
    tip.style.left = (x(i) > w * 0.49 ? 6 : w - tip.offsetWidth - 56) + 'px';
  } else if (leg && ui.showMA) {
    leg.innerHTML = chartLegendHtml(bars, ui.period);
  }
}

const resizeObs = new ResizeObserver(entries => entries.forEach(({ target }) => {
  if (!target.isConnected) return;
  if (target.id === 'plot') drawMainPlot(target);
  else drawSpark(target);
}));

function bindCanvases() {
  resizeObs.disconnect();
  $$('canvas').forEach(el => resizeObs.observe(el));
  const chart = $('#plot');
  if (!chart || chart.dataset.bound === '1') return;
  chart.dataset.bound = '1';

  let dragState = null; // { startX, startEnd, pxPerBar, moved }
  let pinchDist = 0;

  chart.addEventListener('wheel', e => {
    const s = currentStock();
    if (!s) return;
    const allBars = getChartBars(tcSym(s.code), ui.period);
    if (allBars.length <= MIN_VIEW_BARS) return;
    e.preventDefault();
    const w = Math.max(1, chart.clientWidth - 52);
    const ratio = Math.max(0, Math.min(1, (e.offsetX - 4) / w));
    if (Math.abs(e.deltaX) > Math.abs(e.deltaY) * 1.3 && !e.ctrlKey) {
      const v = resolveView(tcSym(s.code), ui.period, allBars);
      const step = Math.max(1, Math.round(v.count * 0.08));
      panCurrentChart(e.deltaX > 0 ? step : -step);
      return;
    }
    const factor = e.deltaY < 0 ? 0.82 : 1.22;
    zoomCurrentChart(factor, ratio);
  }, { passive: false });

  chart.ondblclick = () => resetCurrentChartView();

  chart.onpointerdown = e => {
    if (e.pointerType === 'touch' || e.button !== 0) return;
    const s = currentStock();
    if (!s) return;
    const sym = tcSym(s.code);
    const allBars = getChartBars(sym, ui.period);
    if (!allBars.length) return;
    const v = resolveView(sym, ui.period, allBars);
    const pxPerBar = Math.max(1, (chart.clientWidth - 58) / Math.max(1, v.count));
    dragState = { startX: e.clientX, startEnd: v.end, count: v.count, total: v.total, pxPerBar, moved: false };
    chart.setPointerCapture?.(e.pointerId);
  };

  chart.onpointermove = e => {
    if (dragState) {
      const dx = e.clientX - dragState.startX;
      if (!dragState.moved && Math.abs(dx) > 4) {
        dragState.moved = true;
        chart.classList.add('dragging');
      }
      if (dragState.moved) {
        const s = currentStock();
        if (!s) return;
        const deltaBars = Math.round(-dx / dragState.pxPerBar);
        const nextEnd = Math.max(dragState.count, Math.min(dragState.total, dragState.startEnd + deltaBars));
        chartView.set(`${tcSym(s.code)}:${ui.period}`, { count: dragState.count, end: nextEnd });
        drawMainPlot(chart);
        return;
      }
    }
    drawMainPlot(chart, { x: e.offsetX, y: e.offsetY });
  };

  const stopDrag = e => {
    if (dragState) {
      dragState = null;
      chart.classList.remove('dragging');
      if (e?.pointerId != null) chart.releasePointerCapture?.(e.pointerId);
    }
  };
  chart.onpointerup = e => {
    stopDrag(e);
    if (e.pointerType === 'touch') drawMainPlot(chart);
  };
  chart.onpointercancel = stopDrag;
  chart.onpointerleave = e => {
    if (!dragState) drawMainPlot(chart);
  };

  // 手机端双指捏合缩放 + 单指横向拖拽历史（显式 passive: false 以允许拦截缩放手势）
  let touchPan = null;
  chart.addEventListener('touchstart', e => {
    const s = currentStock();
    if (!s) return;
    const sym = tcSym(s.code);
    const allBars = getChartBars(sym, ui.period);
    if (!allBars.length) return;
    if (e.touches.length === 2) {
      touchPan = null;
      const dx = e.touches[0].clientX - e.touches[1].clientX;
      const dy = e.touches[0].clientY - e.touches[1].clientY;
      pinchDist = Math.hypot(dx, dy);
    } else if (e.touches.length === 1) {
      const v = resolveView(sym, ui.period, allBars);
      const pxPerBar = Math.max(1, (chart.clientWidth - 58) / Math.max(1, v.count));
      touchPan = { startX: e.touches[0].clientX, startY: e.touches[0].clientY, startEnd: v.end, count: v.count, total: v.total, pxPerBar, horiz: false };
    }
  }, { passive: true });
  chart.addEventListener('touchmove', e => {
    if (e.touches.length === 2 && pinchDist > 0) {
      e.preventDefault();
      const dx = e.touches[0].clientX - e.touches[1].clientX;
      const dy = e.touches[0].clientY - e.touches[1].clientY;
      const dist = Math.hypot(dx, dy);
      if (Math.abs(dist - pinchDist) > 10) {
        const rect = chart.getBoundingClientRect();
        const midX = (e.touches[0].clientX + e.touches[1].clientX) / 2 - rect.left;
        const ratio = Math.max(0, Math.min(1, (midX - 4) / Math.max(1, rect.width - 52)));
        zoomCurrentChart(dist > pinchDist ? 0.88 : 1.14, ratio);
        pinchDist = dist;
      }
      return;
    }
    if (e.touches.length === 1 && touchPan) {
      const dx = e.touches[0].clientX - touchPan.startX;
      const dy = e.touches[0].clientY - touchPan.startY;
      if (!touchPan.horiz && Math.abs(dx) > 10 && Math.abs(dx) > Math.abs(dy) * 1.2) {
        touchPan.horiz = true;
      }
      if (touchPan.horiz) {
        e.preventDefault();
        const s = currentStock();
        if (!s) return;
        const deltaBars = Math.round(-dx / touchPan.pxPerBar);
        const nextEnd = Math.max(touchPan.count, Math.min(touchPan.total, touchPan.startEnd + deltaBars));
        chartView.set(`${tcSym(s.code)}:${ui.period}`, { count: touchPan.count, end: nextEnd });
        drawMainPlot(chart);
      }
    }
  }, { passive: false });
  chart.addEventListener('touchend', () => { pinchDist = 0; touchPan = null; }, { passive: true });
}

function renderLegendAndPlot() {
  const s = currentStock();
  const leg = $('.legend');
  const cv = $('#plot');
  if (!s || !leg || !cv) return;
  const allBars = getChartBars(tcSym(s.code), ui.period);
  const view = resolveView(tcSym(s.code), ui.period, allBars);
  const bars = allBars.slice(view.start, view.end);
  leg.innerHTML = ui.showMA ? chartLegendHtml(bars, ui.period) : '均线已隐藏';
  drawMainPlot(cv);
}

/* ---------------- Main Renderers ---------------- */
function renderHeader() {
  $('#logo').innerHTML = icon('ChartNoAxesCombined', 24, 2.4);
  $('#nav').innerHTML = [
    ['home', 'LayoutDashboard', '交易看板'],
    ['test', 'ChartColumn', '策略回测'],
    ['blind', 'FlaskConical', '样本外盲测'],
  ].map(([key, sym, name]) =>
    `<button data-action="nav" data-id="${key}" class="${ui.tab === key ? 'active' : ''}">${icon(sym, 17)}${name}</button>`
  ).join('');

  const phase = S?.phase || '已收盘';
  const isLive = phase === '早盘交易' || phase === '午盘交易' || phase === '集合竞价';
  const dotCls = S?.watchlist_stale ? 'warn-dot' : (isLive ? 'live' : '');
  const nowParts = String(S?.now || '').split(' ');
  const dateStr = S?.watchlist_date || nowParts[0] || '--';
  const timeStr = (S?.last_scan_info?.time || nowParts[1] || '').slice(0, 8);
  const scanning = !!S?.scanning;

  $('#tools').innerHTML = `
    <div class="line date">
      <span class="status ${dotCls}">${esc(phase)}</span>
      <span>${esc(dateStr)}</span>
      <span class="time">${esc(timeStr)}</span>
    </div>
    <button class="btn primary" data-action="scan" ${scanning ? 'disabled' : ''}>
      ${icon(scanning ? 'LoaderCircle' : 'ScanLine', 17, 2, scanning ? 'spin' : '')}${scanning ? '扫描中…' : '全A扫描'}
    </button>
    <span class="sep"></span>
    ${btn('settings', 'Settings', '风控与推送设置', '', 20)}
    ${btn('theme', document.documentElement.dataset.theme === 'dark' ? 'Sun' : 'Moon', '切换明暗主题', '', 20)}
  `;

  const idxMap = S?.indices || {};
  $('#indices').innerHTML = INDEX_ORDER.map(([sym, fallbackName]) => {
    const it = idxMap[sym] || {};
    const name = it.name || fallbackName;
    const price = Number(it.price || 0);
    const chg = Number(it.chg || 0);
    return `
      <button class="ticker" data-action="index" data-id="${sym}" aria-label="查看${esc(name)}详情">
        <span>
          <span class="tname">${esc(name)}</span>
          <span class="tvalue">${price > 0 ? money(price) : '--'}<b class="${color(chg)}">${price > 0 ? pct(chg) : '--'}</b></span>
        </span>
        <canvas class="spark" data-sym="${sym}" data-chg="${chg}"></canvas>
      </button>`;
  }).join('');
}

function renderOverview() {
  const reg = S?.regime || {};
  const st = reg.state || 'REDUCE';
  const rm = REGIME_MAP[st] || REGIME_MAP.REDUCE;
  const upCnt = Number(reg.up_cnt || 0);
  const dnCnt = Number(reg.down_cnt || 0);
  const luCnt = Number(reg.lu_cnt || 0);
  const ldCnt = Number(reg.ld_cnt || 0);
  const hotSectors = (reg.hot_sectors || []).slice(0, 4);

  $('#market').innerHTML = `
    <div class="spread">
      <div class="line title">
        ${icon('Activity', 20, 2.2)}
        <h2>市场环境</h2>
        <span class="badge ${rm.cls}">${icon(rm.ico, 14, 2)}${rm.text}</span>
      </div>
      <button class="muted inline" data-action="market">市场详情${icon('ChevronRight', 15)}</button>
    </div>
    <div class="breadth">
      <div class="spread">
        <span class="up">上涨 <b>${money(upCnt, 0)}</b></span>
        <div class="line stops">
          <span>涨停 <b class="up">${luCnt}</b></span>
          <i></i>
          <span>跌停 <b class="down">${ldCnt}</b></span>
        </div>
        <span class="down">下跌 <b>${money(dnCnt, 0)}</b></span>
      </div>
      <div class="track">
        <span style="flex:${Math.max(1, upCnt)}"></span>
        <span style="flex:${Math.max(1, dnCnt)}"></span>
      </div>
    </div>
    <div class="sectors line">
      <span class="muted">主线板块</span>
      ${hotSectors.length ? hotSectors.map(sec => {
        const chg = Number(sec.avg_chg || 0);
        return `<span>${esc(sec.sector)} <span class="${color(chg)}">${pct(chg)}</span></span>`;
      }).join('') : '<span class="muted">暂无热点主线（防守/空仓观察）</span>'}
    </div>
  `;

  const acc = S?.account || {};
  const jrn = S?.journal || {};
  const cfg = S?.config || {};
  const p = cfg.params || {};
  const cap = Number(acc.capital || 200000);
  const cashAvail = Number(acc.cash_avail ?? cap);
  const mktVal = Number(acc.market_value || 0);
  const unr = Number(acc.unrealized_yuan || 0);
  const realized = Number(jrn.net_yuan || 0);
  const totalAssets = cashAvail + mktVal;
  const posPct = Number(acc.position_pct || 0);
  const openCnt = Number(acc.open_count || 0);
  const maxPos = Number(acc.max_positions || 3);
  const maxSingle = Math.round(Number(cfg.max_single_pos_pct || 0.35) * 100);
  const maxSameSec = Number(cfg.max_same_sector_pos || 2);
  const hardSl = Math.abs(Number(p.hard_stop_loss || -0.055) * 100).toFixed(1);
  const cutoff = p.no_new_entry_after || '14:35';
  const totalParts = money(totalAssets, 2).split('.');
  const hide = ui.hidden;
  const cashView = (v, d = 2) => hide ? '••••••' : (v > 0 ? '+¥' + money(v, d) : v < 0 ? '-¥' + money(Math.abs(v), d) : '¥0.00');

  $('#account').innerHTML = `
    <div class="spread">
      <div class="line title">
        ${icon('Wallet', 20, 2.05)}
        <h2>账户总览</h2>
        ${btn('privacy', hide ? 'EyeOff' : 'Eye', hide ? '显示资产' : '隐藏资产', 'privacy', 17)}
      </div>
      <button class="btn mini" data-action="manual">${icon('Plus', 15)}手动记账</button>
    </div>
    <div class="assets">
      <div>
        <span class="muted">总资产 (CNY)</span>
        <strong>${hide ? '••••••' : '¥' + totalParts[0]}${hide ? '' : '<small>.' + totalParts[1] + '</small>'}</strong>
      </div>
      <div>
        <span class="muted">持仓占比</span>
        <b>${hide ? '•••' : posPct.toFixed(1) + '%'}<small> ${openCnt}/${maxPos} 只</small></b>
      </div>
      <div>
        <span class="muted">当前浮盈</span>
        <b class="${hide ? '' : color(unr)}">${cashView(unr)}</b>
      </div>
      <div>
        <span class="muted">已结盈亏</span>
        <b class="${hide ? '' : color(realized)}">${cashView(realized)}</b>
      </div>
    </div>
    <button class="line risk" data-action="settings">
      ${icon('ShieldCheck', 16)}
      <span>单票上限 ${maxSingle}%</span><i></i>
      <span>同板块 ≤ ${maxSameSec} 只</span><i></i>
      <span>硬止损 −${hardSl}%</span><i></i>
      <span>${esc(cutoff)} 后禁开仓</span>
    </button>
  `;
}

function renderWatchhead() {
  const list = filteredWatchlist();
  $('#watchhead').innerHTML = `
    <div class="spread watchtitle">
      <div class="line title">
        ${icon('ListChecks', 21, 2.1)}
        <h2>盘前观察池</h2>
        <span class="badge num" id="count">${list.length}</span>
      </div>
      <div class="line watchtools">
        ${ui.search ? '<input aria-label="搜索股票" type="search" id="q" placeholder="名称 / 代码 / 行业" autocomplete="off">' : ''}
        ${btn('search', ui.search ? 'X' : 'Search', ui.search ? '关闭搜索' : '搜索股票', '', 18)}
        ${btn('filter', 'SlidersHorizontal', '筛选与管理', (ui.onlyFav || ui.onlyPass) ? 'on' : '', 18)}
      </div>
    </div>
    <div class="tabs filters">
      ${GROUPS.map(g => `<button class="${ui.group === g.key ? 'active' : ''}" data-action="group" data-id="${g.key}">${g.label}</button>`).join('')}
    </div>
  `;
  if (ui.search && $('#q')) $('#q').value = ui.query;
}

function renderRows() {
  const list = filteredWatchlist();
  if ($('#count')) $('#count').textContent = list.length;
  const cur = currentStock();
  const sortHead = (label, key) =>
    `<button data-action="sort" data-key="${key}" class="sort ${ui.sort === key ? 'on' : ''}">${label}${icon(ui.sort === key ? (ui.order === 1 ? 'ChevronUp' : 'ChevronDown') : 'ChevronsUpDown', 13)}</button>`;

  $('#rows').innerHTML = `
    <div class="wgrid wlabels">
      <span>股票名称</span>
      <span>${sortHead('现价', 'price')}</span>
      <span class="sparkcol">分时走势</span>
      <span>策略</span>
      <span>买点区间</span>
      <span>${sortHead('AI 评分', 'ai')}</span>
    </div>
    ${list.map(w => {
      const sm = STRAT_META[w.strategy] || { g: 1, label: w.strategy };
      const px = stockPrice(w);
      const chg = stockChg(w);
      const sc = stockScore(w);
      const isFav = ui.favs.includes(w.code) || w.status === 'PINNED';
      const sel = cur && cur.code === w.code;
      const [elo, ehi] = stockEntryRange(w);
      return `
        <button class="wgrid wrow ${sel ? 'selected' : ''}" aria-pressed="${sel}" data-action="select" data-id="${esc(w.code)}" title="${esc(w.name)} · ${esc(w.sector || '')} · 评分 ${sc}">
          <span class="name">
            <b>${esc(w.name)}${isFav ? icon('Star', 13) : ''}</b>
            <span class="muted">${esc(w.code)} <span class="industry">${esc(w.sector || '')}</span></span>
          </span>
          <span class="quoteval ${color(chg)}">
            <b>${fixed(px)}</b>
            <span>${pct(chg)}</span>
          </span>
          <span class="sparkcol"><canvas class="tiny" data-sym="${tcSym(w.code)}" data-chg="${chg}"></canvas></span>
          <span><span class="badge g${sm.g}">${sm.label}</span></span>
          <span class="buyval">${fixed(elo)}<span> – </span>${fixed(ehi)}</span>
          <span class="rating"><b>${sc}</b><span class="meter"><i style="width:${Math.max(0, Math.min(100, sc))}%"></i></span></span>
        </button>`;
    }).join('') || `
      <div class="empty stack">
        ${icon('Search', 30)}
        <span>${activeWatchlist().length ? '没有符合条件的股票' : '观察池暂无标的，点击右上角「全A扫描」'}</span>
        ${activeWatchlist().length ? '<button class="btn mini" data-action="reset">查看全部</button>' : ''}
      </div>`}
  `;

  const info = S?.last_scan_info || {};
  const univ = info.universe_cnt ? money(info.universe_cnt, 0) : '--';
  const kcnt = info.kline_cnt ? money(info.kline_cnt, 0) : '--';
  $('#watchfoot').innerHTML = `
    <span class="line">${icon('ScanSearch', 15)}全主板 ${univ} 只 <i></i> K 线精算 ${kcnt} 只</span>
    <button class="muted inline" data-action="scaninfo">扫描记录${icon('ChevronRight', 14)}</button>
  `;
}

function renderDetail() {
  const s = currentStock();
  if (!s) {
    $('#detail').innerHTML = `<div class="empty stack">${icon('ChartCandlestick', 35)}<span>请选择观察池中的股票</span></div>`;
    return;
  }
  const px = stockPrice(s);
  const chg = stockChg(s);
  const fav = ui.favs.includes(s.code) || s.status === 'PINNED';
  const regState = S?.regime?.state || 'REDUCE';
  const isGateClosed = regState === 'FREEZE' || (S?.phase === '已收盘' || S?.phase === '休市');
  const badgeHtml = isGateClosed
    ? `<span class="badge warn">${icon('LockKeyhole', 12)}仅观察</span>`
    : (s.ai_verdict === 'GO' ? '<span class="badge down">AI 通过</span>' : '<span class="badge g1">观察中</span>');
  const tpPct = (Number(s.tp_pct || 0.075) * 100).toFixed(1);
  const slPct = Math.abs(Number(s.sl_pct || -0.055) * 100).toFixed(1);
  const [elo, ehi] = stockEntryRange(s);

  $('#detail').innerHTML = `
    <div class="spread stocktop">
      <div class="line">
        <h2>${esc(s.name)}</h2>
        <span class="muted">${esc(s.code)}</span>
        ${btn('star', 'Star', fav ? '取消自选' : '加入自选', (fav ? 'starred' : '') + (ui.large ? ' noStar' : ''), 18)}
        ${badgeHtml}
      </div>
      <div class="line bigquote ${color(chg)}">
        <b>${fixed(px)}</b>
        <strong>${pct(chg)}</strong>
      </div>
    </div>
    <div class="spread chartnav">
      <div class="periods">
        ${PERIODS.map(per => `<button data-action="period" data-id="${per.key}" class="${ui.period === per.key ? 'active' : ''}">${per.label}</button>`).join('')}
      </div>
      <div class="line">
        <span class="muted small chartlabel">实时行情</span>
        <div class="zoomctl">
          ${btn('zoom-out', 'ZoomOut', '缩小 K 线（看更长历史）', '', 15)}
          ${btn('zoom-in', 'ZoomIn', '放大 K 线（看细节）', '', 15)}
          <button type="button" class="iconbtn" data-action="zoom-reset" title="复原默认视野" aria-label="复原默认视野" hidden>${icon('RotateCcw', 14)}</button>
        </div>
        <button class="matoggle ${ui.showMA ? 'on' : ''}" data-action="ma" title="显示或隐藏均线" aria-pressed="${ui.showMA}">MA</button>
        <i></i>
        ${btn('large', ui.large ? 'Minimize2' : 'Maximize2', ui.large ? '退出全屏' : '全屏放大图表', '', 16)}
      </div>
    </div>
    <div class="legend"></div>
    <div class="plotbox">
      <canvas id="plot" aria-label="${esc(s.name)}走势图"></canvas>
      <div id="tooltip" hidden></div>
    </div>
    <div class="levels">
      <div><span>买点区间</span><b class="blue">${fixed(elo)} – ${fixed(ehi)}</b></div>
      <div><span>T+1 线</span><b>${fixed(s.t1_key_level || s.prev_close)}</b></div>
      <div><span>压力位</span><b>${fixed(s.key_resistance || 0)}</b></div>
      <div><span>止盈 / 止损</span><b><em class="up">+${tpPct}%</em> <em class="muted">/</em> <em class="down">-${slPct}%</em></b></div>
    </div>
    <div class="spread decisions">
      <button class="inline insight" data-action="info">${icon('FileText', 16)}策略详情${icon('ChevronRight', 14)}</button>
      <div class="line">
        <button class="btn" data-action="ignore">${icon('CircleMinus', 16)}忽略</button>
        <button class="btn primary" data-action="follow">${icon('Plus', 17, 2.3)}跟单建仓</button>
      </div>
    </div>
  `;
  ensureMainChart(s.code, ui.period);
}

function renderLedger() {
  const openPos = S?.positions_open || [];
  const signals = S?.signals || [];
  const closedPos = S?.positions_closed || [];
  const ignored = ignoredWatchlist();
  const acc = S?.account || {};
  const jrn = S?.journal || {};
  const hide = ui.hidden;
  const tab = ui.ledger;

  const meta = [
    ['当前持仓', openPos.length],
    ['盘中信号流', signals.length],
    ['已结账单', closedPos.length],
    ['已忽略标的', ignored.length],
  ];

  let body = '';
  if (tab === 0) {
    body = openPos.map(p => {
      const pnl = Number(p.unrealized_yuan || 0);
      const pnlPct = Number(p.unrealized_pct || 0);
      return `<div class="spread posline">
        <div class="line"><b>${esc(p.name)}</b><small class="muted">${esc(p.code)}</small><span class="badge g1">T+${p.hold_days || 0}</span></div>
        <span>${hide ? '••••' : money(p.remaining_shares, 0) + ' 股'}</span>
        <span>成本 &nbsp;${hide ? '••••' : fixed(p.entry_px)}</span>
        <span>现价 &nbsp;${hide ? '••••' : fixed(p.live_px)}</span>
        <b class="${hide ? '' : color(pnl)}">${hide ? '••••' : (pnl >= 0 ? '+¥' : '-¥') + money(Math.abs(pnl)) + ' (' + pct(pnlPct) + ')'}</b>
        <button class="btn mini" data-action="sell" data-id="${p.id}">平仓记账</button>
      </div>`;
    }).join('');
  } else if (tab === 1) {
    body = signals.slice(0, 20).map(sg => {
      const isBuy = sg.direction === 'BUY';
      return `<div class="spread posline">
        <div class="line">
          <span class="badge ${isBuy ? 'up' : 'down'}">${isBuy ? '买入信号' : '出场提醒'}</span>
          <b>${esc(sg.name || sg.code)}</b>
          <small class="muted">${esc(sg.code)} · ${esc((sg.time || '').slice(0, 8))}</small>
        </div>
        <span class="muted small">${esc(sg.trigger_reason || sg.reason || '')}</span>
        <span>触发价 <b>${fixed(sg.trigger_px ?? sg.price)}</b></span>
        <div class="line">
          ${isBuy ? `<button class="btn mini primary" data-action="follow-code" data-id="${esc(sg.code)}">跟单</button>` : ''}
          <button class="btn mini" data-action="dismiss-sig" data-id="${sg.id}">忽略</button>
        </div>
      </div>`;
    }).join('');
  } else if (tab === 2) {
    body = closedPos.slice(0, 25).map(p => {
      const pnl = Number(p.realized_net_yuan || 0);
      return `<div class="spread posline">
        <div class="line"><b>${esc(p.name)}</b><small class="muted">${esc(p.code)} · ${esc(p.exit_date || '')}</small></div>
        <span>${hide ? '••••' : money(p.shares, 0) + ' 股'}</span>
        <span>成本 ${hide ? '••••' : fixed(p.entry_px)}</span>
        <span>卖出 ${hide ? '••••' : fixed(p.exit_px)}</span>
        <span class="muted small">${esc(p.exit_reason || '')}</span>
        <b class="${hide ? '' : color(pnl)}">${hide ? '••••' : (pnl >= 0 ? '+¥' : '-¥') + money(Math.abs(pnl))}</b>
      </div>`;
    }).join('');
  } else {
    body = ignored.map(w => {
      const [elo, ehi] = stockEntryRange(w);
      return `<div class="spread posline">
        <div class="line"><b>${esc(w.name)}</b><small class="muted">${esc(w.code)} · ${esc(w.sector || '')}</small></div>
        <span>买点区间 ${fixed(elo)} – ${fixed(ehi)}</span>
        <span>AI ${stockScore(w)}</span>
        <button class="btn mini" data-action="restore" data-id="${esc(w.code)}">恢复观察</button>
      </div>`;
    }).join('');
  }

  const wr = jrn.closed_count ? fixed(jrn.win_rate_pct) + '%' : '—';
  const emptyIcons = ['BriefcaseBusiness', 'Radio', 'ScrollText', 'ClipboardList'];
  const emptyTexts = ['当前空仓，等待预案买点', '暂无触发信号', '暂无已结账单', '暂无已忽略标的'];

  $('#ledger').innerHTML = `
    <div class="spread recordhead">
      <div class="tabs">
        ${meta.map(([n, cnt], i) => `<button data-action="ledger" data-id="${i}" class="${i === tab ? 'active' : ''}">${n}<span>${cnt}</span></button>`).join('')}
      </div>
      <div class="muted small">
        ${tab === 2 ? '胜率 ' + (hide ? '•••' : wr) : '可用资金 &nbsp; ' + (hide ? '••••••' : '¥' + money(acc.cash_avail || 0))}
      </div>
    </div>
    ${body || `<div class="empty line">${icon(emptyIcons[tab], 22)}${emptyTexts[tab]}</div>`}
  `;
}

/* ---------------- Sub-View: Backtest ---------------- */
async function renderBacktestView() {
  const el = $('#view-test');
  if (!backtestReport) {
    el.innerHTML = `<div class="pane"><div class="empty line">${icon('LoaderCircle', 20, 2, 'spin')}加载 V2.2 全 A 无前视回测报告…</div></div>`;
    try {
      const res = await api('/api/backtest');
      backtestReport = res.report;
    } catch (err) {
      el.innerHTML = `<div class="pane"><div class="empty">${esc(err.message)}</div></div>`;
      return;
    }
  }
  const rep = backtestReport;
  const btRunning = !!S?.backtesting;
  if (!rep) {
    el.innerHTML = `<div class="pane"><div class="empty stack"><span>尚未生成回测报告</span><button class="btn primary" data-action="run-bt">运行全 A 回测</button></div></div>`;
    return;
  }
  const oos = rep.OOS || {};
  const is = rep.IS || {};
  const oosP = oos.portfolio_limit || {};
  const oosNoReg = (rep.ablation_no_regime_oos || {}).portfolio_limit || oos.ablation_no_regime_portfolio_limit || {};
  const isP = is.portfolio_limit || {};
  const byStrat = oos.by_strategy || oos.by_strategy_limit || {};
  const byReg = oos.by_regime || oos.by_regime_limit || {};
  const cm = rep.cost_model || {};
  const cmText = typeof cm === 'string'
    ? cm
    : `假设单笔 ¥${money(cm.assumed_notional || 60000, 0)} · 限价双边成本 ${cm.limit_round_trip_pct ?? 0.152}% / 压力双边 ${cm.stress_round_trip_pct ?? 0.352}%`;

  el.innerHTML = `
    <section class="pane">
      <div class="spread subhead">
        <div class="line title">
          ${icon('ChartColumn', 20, 2.1)}
          <h2>V2.2 无前视 + 逐日盯市全 A 回测</h2>
          <span class="badge g1">${money(rep.universe_stocks || 0, 0)} 只主板</span>
          <span class="muted small">生成于 ${esc(rep.generated_at || '--')}</span>
        </div>
        <button class="btn primary" data-action="run-bt" ${btRunning ? 'disabled' : ''}>
          ${icon(btRunning ? 'LoaderCircle' : 'RefreshCw', 16, 2, btRunning ? 'spin' : '')}${btRunning ? '回测计算中…' : '重跑回测'}
        </button>
      </div>
      <div class="subbody stack">
        <div class="statgrid">
          <div class="statcard">
            <span class="muted">OOS 样本外净收益 (限价)</span>
            <b class="${color(oosP.total_return_pct)}">${pct(oosP.total_return_pct || 0)}</b>
            <span class="muted small">Sharpe ${fixed(oosP.sharpe)} · 交易 ${oosP.executed_trades ?? oosP.trades ?? 0} 笔</span>
          </div>
          <div class="statcard">
            <span class="muted">OOS 逐日盯市最大回撤</span>
            <b class="down">${pct(oosP.max_drawdown_pct || 0)}</b>
            <span class="muted small">胜率 ${fixed(oosP.trade_stats?.win_rate ?? oosP.win_rate_pct)}%</span>
          </div>
          <div class="statcard">
            <span class="muted">无周期门禁消融对照</span>
            <b class="${color(oosNoReg.total_return_pct)}">${pct(oosNoReg.total_return_pct || 0)}</b>
            <span class="muted small">最大回撤 ${pct(oosNoReg.max_drawdown_pct || 0)}</span>
          </div>
          <div class="statcard">
            <span class="muted">IS 样本内纯机械基准</span>
            <b class="${color(isP.total_return_pct)}">${pct(isP.total_return_pct || 0)}</b>
            <span class="muted small">无 AI 过滤 · 最大回撤 ${pct(isP.max_drawdown_pct || 0)}</span>
          </div>
        </div>

        <div class="layout">
          <div class="stack">
            <h3>OOS 分策略表现（限价真实成本）</h3>
            <div class="tablewrap">
              <table class="datatable">
                <thead><tr><th>策略</th><th>样本数</th><th>胜率</th><th>均值净收益</th><th>中位数</th></tr></thead>
                <tbody>
                  ${Object.entries(byStrat).map(([k, raw]) => {
                    const v = raw.limit || raw;
                    return `<tr>
                      <td><b>${esc(raw.label || STRAT_META[k]?.label || k)}</b></td>
                      <td>${v.count || 0}</td>
                      <td>${fixed(v.win_rate ?? v.win_rate_pct)}%</td>
                      <td class="${color(v.avg_net_pct)}"><b>${pct(v.avg_net_pct || 0)}</b></td>
                      <td class="${color(v.median_net_pct)}">${pct(v.median_net_pct || 0)}</td>
                    </tr>`;
                  }).join('') || '<tr><td colspan="5" class="muted">暂无数据</td></tr>'}
                </tbody>
              </table>
            </div>
          </div>

          <div class="stack">
            <h3>OOS 分周期门禁表现</h3>
            <div class="tablewrap">
              <table class="datatable">
                <thead><tr><th>市场周期</th><th>样本数</th><th>胜率</th><th>均值净收益</th></tr></thead>
                <tbody>
                  ${Object.entries(byReg).map(([k, v]) => `<tr>
                    <td><b>${REGIME_MAP[k]?.text || esc(k)}</b> <small class="muted">${esc(k)}</small></td>
                    <td>${v.count || 0}</td>
                    <td>${fixed(v.win_rate ?? v.win_rate_pct)}%</td>
                    <td class="${color(v.avg_net_pct)}"><b>${pct(v.avg_net_pct || 0)}</b></td>
                  </tr>`).join('') || '<tr><td colspan="4" class="muted">暂无数据</td></tr>'}
                </tbody>
              </table>
            </div>
          </div>
        </div>

        <p class="muted small">口径说明：${esc(cmText)} · 零未来函数（开盘止盈排除一字板，日内触价先于收盘判定）· 组合净值每日按收盘价逐日盯市（MTM）。</p>
      </div>
    </section>
  `;
}

/* ---------------- Sub-View: Blindtest ---------------- */
async function renderBlindtestView() {
  const el = $('#view-blind');
  if (!blindtestData) {
    el.innerHTML = `<div class="pane"><div class="empty line">${icon('LoaderCircle', 20, 2, 'spin')}加载样本外脱敏盲测题库…</div></div>`;
    try {
      const res = await api('/api/blindtest');
      blindtestData = res.data;
    } catch (err) {
      el.innerHTML = `<div class="pane"><div class="empty">${esc(err.message)}</div></div>`;
      return;
    }
  }
  const cases = blindtestData?.cases || [];
  el.innerHTML = `
    <div class="stack">
      <div class="pane">
        <div class="spread subhead">
          <div class="line title">
            ${icon('FlaskConical', 20, 2.1)}
            <h2>样本外脱敏盲测（OOS Blind Test）</h2>
            <span class="badge g2">${cases.length} 道题</span>
          </div>
          <span class="muted small">已排除全部 36 只训练/蒸馏个股 · 隐藏代码与日期防数据泄露</span>
        </div>
      </div>
      <div class="blindgrid">
        ${cases.map((c, i) => {
          const rev = !!ui.blindRevealed[i];
          const g = ui.blindGuess[i];
          const pf = c.prompt_facts || {};
          const tr = c.reveal_truth || {};
          const bucketMap = { ma_swing: { g: 3, label: 'C 波段' }, core_pullback: { g: 1, label: 'A 深水' }, dump_veto: { g: 2, label: '派发排雷' }, bear_cash: { g: 4, label: '熊市空仓' } };
          const bm = bucketMap[c.bucket] || { g: 1, label: c.bucket || 'OOS' };
          return `<article class="blindcard">
            <div class="spread">
              <div class="line">
                <b>${esc(c.id || ('CASE #' + (i + 1)))}</b>
                <span class="badge g${bm.g}">${bm.label}</span>
                <span class="badge warn">${esc(c.market_env || 'PASS')}</span>
              </div>
              <span class="muted small">${esc(c.masked_name || '')}</span>
            </div>
            <div class="facts">
              <div><span class="muted">前日涨跌</span><b class="${color(pf.prev_chg_pct)}">${pct(pf.prev_chg_pct || 0)}</b></div>
              <div><span class="muted">10日基准偏离</span><b>${pct(pf.dev_10d_pct || 0)}</b></div>
              <div><span class="muted">昨日量比</span><b>${fixed(pf.vol_ratio)}x</b></div>
              <div><span class="muted">上方套牢 / 5日均额</span><b>${fixed(pf.overhead_pct)}% · ${fixed(pf.ma5_amount_yi)}亿</b></div>
            </div>
            ${rev ? `
              <div class="box stack">
                <div class="spread">
                  <b>${esc(tr.real_code || '--')}</b>
                  <small class="muted">${esc(tr.real_date || '')}</small>
                </div>
                <div class="spread">
                  <span>次日收盘 <b class="${color(tr.next_day_close_pct)}">${pct(tr.next_day_close_pct || 0)}</b></span>
                  <span>次日最高 <b class="${color(tr.next_day_high_pct)}">${pct(tr.next_day_high_pct || 0)}</b></span>
                  <span>T+2 <b class="${color(tr.t2_from_t1_close_pct)}">${pct(tr.t2_from_t1_close_pct || 0)}</b></span>
                </div>
                <p class="muted small copy">V2.2 结论：${esc(c.v2_model_answer || '--')} · 你的判断：<b>${g || '直接揭晓'}</b></p>
              </div>
            ` : `
              <div class="spread">
                <div class="line">
                  <button class="btn mini primary" data-action="blind-guess" data-id="${i}" data-val="GO">做多 / 介入</button>
                  <button class="btn mini" data-action="blind-guess" data-id="${i}" data-val="PASS">放弃 / 观望</button>
                </div>
                <button class="muted inline" data-action="blind-reveal" data-id="${i}">揭晓答案${icon('ChevronRight', 14)}</button>
              </div>
            `}
          </article>`;
        }).join('') || '<div class="pane"><div class="empty">暂无盲测案例</div></div>'}
      </div>
    </div>
  `;
}

/* ---------------- Master Render ---------------- */
function renderAll() {
  if (!S) return;
  renderHeader();
  $('#view-home').hidden = ui.tab !== 'home';
  $('#view-test').hidden = ui.tab !== 'test';
  $('#view-blind').hidden = ui.tab !== 'blind';

  if (ui.tab === 'home') {
    renderOverview();
    renderWatchhead();
    renderRows();
    renderDetail();
    renderLedger();
  } else if (ui.tab === 'test') {
    renderBacktestView();
  } else if (ui.tab === 'blind') {
    renderBlindtestView();
  }
  bindCanvases();
  ensureSparklines();
}

function renderListOnly(keepHead = false) {
  if (!keepHead) renderWatchhead();
  renderRows();
  renderDetail();
  bindCanvases();
  $$('canvas.tiny').forEach(drawSpark);
}

/* ---------------- Toast & Modals ---------------- */
const modal = $('#modal');
let toastTimer = null;
function toast(msg) {
  clearTimeout(toastTimer);
  const t = $('#toast');
  t.innerHTML = icon('CircleCheck', 17) + esc(msg);
  t.classList.add('visible');
  toastTimer = setTimeout(() => t.classList.remove('visible'), 3200);
}
function openDialog(title, body, actions = '') {
  modal.innerHTML = `
    <div class="spread modalhead"><h2 id="dialog-title">${title}</h2>${btn('close', 'X', '关闭')}</div>
    <div class="modalbody">${body}</div>
    ${actions ? `<div class="modalfoot">${actions}</div>` : ''}
  `;
  if (!modal.open) modal.showModal();
  modal.scrollTop = 0;
}
function closeDialog() { if (modal.open) modal.close(); }
function setModalAction(label, fn, secondary = '取消') {
  const foot = $('.modalfoot');
  if (!foot) return;
  foot.innerHTML = `<button class="btn" data-action="close">${secondary}</button><button class="btn primary" id="confirmBtn">${label}</button>`;
  $('#confirmBtn').onclick = fn;
}
const pairs = arr => `<div class="facts">${arr.map(([k, v]) => `<div><span class="muted">${k}</span><b>${v}</b></div>`).join('')}</div>`;
const field = (label, id, val, attrs = '', type = 'number') =>
  `<label class="field">${label}<input id="${id}" type="${type}" value="${esc(val)}" ${attrs}></label>`;

function openMarketModal() {
  const reg = S?.regime || {};
  const rm = REGIME_MAP[reg.state] || REGIME_MAP.REDUCE;
  const hot = reg.hot_sectors || [];
  const fading = reg.fading_sectors || [];
  const weak = reg.weak_sectors || [];
  const reasons = reg.reasons || [];
  openDialog('市场环境', `<div class="stack">
    <div class="box stack">
      <div class="spread">
        <span class="${rm.cls} line">${icon(rm.ico, 18)}${rm.text} · ${esc(reg.state || '--')}</span>
        <small class="muted">${esc(reg.date || S?.watchlist_date || '')}</small>
      </div>
      <p>${esc(reasons.join('；') || reg.summary || '周期状态已同步')}</p>
    </div>
    ${pairs([
      ['上涨 / 下跌', `${money(reg.up_cnt || 0, 0)} / ${money(reg.down_cnt || 0, 0)}`],
      ['涨停 / 跌停', `${reg.lu_cnt || 0} / ${reg.ld_cnt || 0}`],
      ['估算成交额', `${money(reg.est_amt_yi || 0, 0)} 亿`],
      ['银行权重 / 昨板溢价', `<span class="${color(S?.bank_chg)}">${pct(S?.bank_chg || 0)}</span> / <span class="${color(reg.plu_avg)}">${pct(reg.plu_avg || 0)}</span>`],
    ])}
    <h3>主线板块</h3>
    <div class="stack sectorlist">
      ${hot.map(sec => `<div class="spread"><span>${esc(sec.sector)}</span><span class="muted">${sec.lu_cnt || 0} 板</span><b class="${color(sec.avg_chg)}">${pct(sec.avg_chg || 0)}</b></div>`).join('') || '<p class="muted small">今日无集中强势主线</p>'}
    </div>
    ${fading.length ? `<p class="muted small copy">退潮/高位跌停板块：${esc(fading.join('、'))}</p>` : ''}
    ${weak.length ? `<p class="muted small copy">弱势板块：${esc(weak.join('、'))}</p>` : ''}
  </div>`);
}

async function openIndexModal(sym) {
  const it = (S?.indices || {})[sym] || {};
  const name = it.name || (INDEX_ORDER.find(x => x[0] === sym)?.[1] || sym);
  const price = Number(it.price || 0);
  const chg = Number(it.chg || 0);
  openDialog(esc(name), `<div class="stack">
    <div class="spread">
      <h2>${price > 0 ? money(price) : '--'} <span class="${color(chg)}">${price > 0 ? pct(chg) : ''}</span></h2>
      <span class="muted">${esc(S?.watchlist_date || '')} · ${esc(S?.phase || '')}</span>
    </div>
    <div class="box">
      <canvas id="idxCanvas" style="width:100%;height:150px;display:block" data-sym="${sym}" data-chg="${chg}"></canvas>
      <div class="spread muted small" style="margin-top:10px"><span>09:30</span><span>真实分时走势</span><span>15:00</span></div>
    </div>
    <button class="btn" data-action="market">查看完整市场环境</button>
  </div>`);
  if (!sparkCache.has(sym)) {
    try {
      const res = await api(`/api/sparklines?codes=${encodeURIComponent(sym)}`);
      Object.entries(res.series || {}).forEach(([k, v]) => sparkCache.set(k, v));
    } catch (_) {}
  }
  const cv = $('#idxCanvas');
  if (cv) drawSpark(cv);
}

function openStockInfoModal() {
  const s = currentStock();
  if (!s) return;
  const sm = STRAT_META[s.strategy] || { g: 1, label: s.strategy };
  const px = stockPrice(s);
  const lv = s.live || {};
  const news = s.news || [];
  const anchors = (s.anchors || []).map(a => `${a.name || a.code}(${a.code})`).join('、') || '暂无同板块锚点';
  const notes = (s.score_notes || []).join(' · ') || s.quant_rationale || '—';
  const tpPct = (Number(s.tp_pct || 0.075) * 100).toFixed(1);
  const slPct = Math.abs(Number(s.sl_pct || -0.055) * 100).toFixed(1);

  openDialog(`${esc(s.name)} · 策略详情`, `<div class="stack">
    <div class="line">
      <span class="badge g${sm.g}">${sm.label}</span>
      <b>量化 ${Math.round(s.quant_score ?? s.score ?? 0)}</b>
      <b class="blue">AI ${stockScore(s)} ${esc(s.ai_verdict || '')}</b>
      <span class="muted small">${esc(s.sector || '')}</span>
    </div>
    <div class="box stack">
      <div class="line warn">${icon('ShieldAlert', 16)}AI / 策略综述</div>
      <p>${esc(s.ai_reason || s.quant_rationale || '等待 AI 复核结论')}</p>
      <p class="muted small copy">弹性打分明细：${esc(notes)}</p>
    </div>
    ${pairs([
      ['现价 / 均价', `${fixed(px)} / ${fixed(lv.vwap || s.prev_close)}`],
      ['流通市值', s.circ_mv_yi ? money(s.circ_mv_yi, 0) + ' 亿' : '--'],
      ['10日基准偏离', `<span class="${color(s.dev_10d)}">${pct(s.dev_10d || 0)}</span>`],
      ['昨日量比', `${fixed(s.vol_ratio)}x`],
      ['上方套牢估算', `${fixed(s.overhead_pct)}%`],
      ['主动买 / 封减', lv.active_buy_ratio != null ? `${lv.active_buy_ratio}% / ${lv.seal_decay_rate}%` : '--'],
      ['买点区间', `${fixed(stockEntryRange(s)[0])} – ${fixed(stockEntryRange(s)[1])}`],
      ['持有周期', `${s.max_hold_days || 2} 日`],
      ['T+1 线', fixed(s.t1_key_level || s.prev_close)],
      ['压力位', fixed(s.key_resistance || 0)],
      ['止盈 / 止损', `+${tpPct}% / -${slPct}%`],
      ['锚点共振', esc(lv.anchor_status || anchors)],
    ])}
    ${news.length ? `<h3>近 48h 资讯排雷</h3><div class="newslist">${news.map(n => `<div class="newsitem"><small>${esc(n.time || '')}</small><span>${esc(n.title || '')}</span></div>`).join('')}</div>` : ''}
  </div>`, `<button class="btn" data-action="close">关闭</button><button class="btn primary" data-action="follow">跟单建仓</button>`);
}

function openScanInfoModal() {
  const info = S?.last_scan_info || {};
  openDialog('扫描记录', `<div class="stack">
    <div class="spread"><b>全 A 扫描结果</b><span class="muted">${esc(info.date || S?.watchlist_date || '--')} &nbsp; ${esc(info.time || '')}</span></div>
    ${pairs([
      ['全主板覆盖', `${money(info.universe_cnt || 0, 0)} 只`],
      ['K 线精算', `${money(info.kline_cnt || 0, 0)} 只`],
      ['入选观察池', `${activeWatchlist().length} 只`],
      ['已忽略', `${ignoredWatchlist().length} 只`],
      ['耗时', info.elapsed_sec ? info.elapsed_sec + ' 秒' : '--'],
      ['AI 复核状态', esc(info.ai_status || '--')],
    ])}
    <p class="muted small copy">当前模型：${esc(S?.config?.ai?.premarket_model || '--')}</p>
  </div>`, '<button class="btn" data-action="close">关闭</button>');
}

function openFilterModal() {
  const ignored = ignoredWatchlist();
  const minAi = Number(S?.config?.ai_min_score ?? 65);
  openDialog('筛选与管理', `<div class="stack">
    <label class="spread">仅看自选 <input id="f1" type="checkbox" ${ui.onlyFav ? 'checked' : ''}></label>
    <label class="spread">仅看 AI ≥ ${minAi} <input id="f2" type="checkbox" ${ui.onlyPass ? 'checked' : ''}></label>
    <div class="box stack">
      <div class="spread"><b>已忽略标的</b><span class="muted">${ignored.length} 只</span></div>
      ${ignored.map(w => `<div class="spread"><span>${esc(w.name)} &nbsp; ${esc(w.code)}</span><button class="btn mini" data-action="restore" data-id="${esc(w.code)}">恢复</button></div>`).join('') || '<p class="muted small copy">忽略的股票会保存在此，随时可恢复。</p>'}
    </div>
  </div>`, ' ');
  setModalAction('应用筛选', () => {
    ui.onlyFav = !!$('#f1')?.checked;
    ui.onlyPass = !!$('#f2')?.checked;
    closeDialog();
    renderListOnly();
  });
}

function openPositionModal(presetCode = '') {
  const wl = activeWatchlist();
  const target = wl.find(w => w.code === presetCode) || currentStock();
  const defaultCode = target?.code || '';
  const defaultPx = target ? fixed(stockPrice(target)) : '';
  const cap = Number(S?.account?.capital || 200000);
  const avail = Number(S?.account?.cash_avail ?? cap);
  const maxSingle = Number(S?.config?.max_single_pos_pct || 0.35);
  const suggShares = (target && stockPrice(target) > 0)
    ? Math.max(100, Math.floor((Math.min(avail, cap * maxSingle * 0.5) / stockPrice(target)) / 100) * 100)
    : 100;

  openDialog(presetCode ? '跟单建仓' : '手动记账', `<form id="entryForm" class="stack">
    ${wl.length ? `
      <label class="field">选择观察池标的（或手动输入代码）
        <select id="pickStock">
          <option value="">-- 手动输入任意主板代码 --</option>
          ${wl.map(w => `<option value="${esc(w.code)}" ${w.code === defaultCode ? 'selected' : ''}>${esc(w.name)} · ${esc(w.code)} (${fixed(stockPrice(w))})</option>`).join('')}
        </select>
      </label>` : ''}
    <div class="fields">
      ${field('股票代码 (6位)', 'posCode', defaultCode, 'required maxlength="6" placeholder="如 002432"', 'text')}
      ${field('成交均价 (元)', 'posPx', defaultPx, 'required min="0.01" step="0.01"')}
    </div>
    <div class="fields">
      ${field('买入股数 (100整数倍)', 'posShares', suggShares, 'required min="100" step="100"')}
      <label class="field">所属策略
        <select id="posStrat">
          ${Object.entries(STRAT_META).map(([k, v]) => `<option value="${k}" ${target?.strategy === k ? 'selected' : ''}>${v.label}</option>`).join('')}
        </select>
      </label>
    </div>
    <div class="box stack">
      <div class="spread"><span class="muted">委托金额</span><b id="orderAmt">--</b></div>
      <div class="spread"><span class="muted">当前可用资金</span><span>${ui.hidden ? '••••••' : '¥' + money(avail)}</span></div>
    </div>
    <p class="muted small copy">仅记录本地实盘/模拟台账并启动盘中风控盯盘，绝不自动向券商下单。</p>
    <div id="error" class="up small" role="alert"></div>
  </form>`, ' ');

  const recalc = () => {
    const amt = Number($('#posPx')?.value || 0) * Number($('#posShares')?.value || 0);
    if ($('#orderAmt')) $('#orderAmt').textContent = ui.hidden ? '••••••' : '¥' + money(amt);
    if ($('#error')) $('#error').textContent = '';
  };
  if ($('#pickStock')) {
    $('#pickStock').onchange = () => {
      const code = $('#pickStock').value;
      const w = wl.find(x => x.code === code);
      if (w) {
        $('#posCode').value = w.code;
        $('#posPx').value = fixed(stockPrice(w));
        $('#posStrat').value = w.strategy || 'A_deep_dip';
      }
      recalc();
    };
  }
  $('#posPx').oninput = $('#posShares').oninput = recalc;
  recalc();

  setModalAction('确认记账', async () => {
    if (!$('#entryForm').reportValidity()) return;
    try {
      await api('/api/positions/open', {
        method: 'POST',
        body: JSON.stringify({
          code: $('#posCode').value.trim(),
          entry_px: Number($('#posPx').value),
          shares: Number($('#posShares').value),
          strategy: $('#posStrat').value,
        }),
      });
      closeDialog();
      ui.ledger = 0;
      await refreshState();
      toast('已记入持仓台账');
    } catch (err) {
      if ($('#error')) $('#error').textContent = err.message;
    }
  });
}

function openClosePositionModal(pid) {
  const p = (S?.positions_open || []).find(x => x.id === Number(pid));
  if (!p) return;
  openDialog('平仓记账', `<form id="closeForm" class="stack">
    <div class="spread"><h3>${esc(p.name)} &nbsp; ${esc(p.code)}</h3><span class="muted">${money(p.remaining_shares, 0)} 股 · 成本 ${fixed(p.entry_px)}</span></div>
    <div class="fields">
      ${field('卖出均价 (元)', 'exitPx', fixed(p.live_px || p.entry_px), 'required min="0.01" step="0.01"')}
      ${field('卖出股数', 'exitShares', p.remaining_shares, `required min="100" max="${p.remaining_shares}" step="100"`)}
    </div>
    ${field('出场原因', 'exitReason', '按纪律兑现', '', 'text')}
    <p class="muted small copy">平仓自动按 watch/costs.py 真实 A 股印花税、过户费及双边佣金扣除净盈亏。</p>
    <div id="error" class="up small" role="alert"></div>
  </form>`, ' ');

  setModalAction('确认平仓', async () => {
    if (!$('#closeForm').reportValidity()) return;
    try {
      const res = await api(`/api/positions/${p.id}/close`, {
        method: 'POST',
        body: JSON.stringify({
          exit_px: Number($('#exitPx').value),
          shares: Number($('#exitShares').value),
          exit_reason: $('#exitReason').value.trim() || '手动兑现',
        }),
      });
      closeDialog();
      ui.ledger = 2;
      await refreshState();
      const d = Number(res.net_yuan_delta || 0);
      toast(`平仓完成 · 净盈亏 ${d >= 0 ? '+' : ''}¥${money(d)}`);
    } catch (err) {
      if ($('#error')) $('#error').textContent = err.message;
    }
  });
}

function vendorOfModel(mid) {
  const s = String(mid || '').trim();
  if (!s) return '';
  return s.includes('/') ? s.split('/')[0] : '';
}

async function fetchLlmOverview(baseUrl = '', force = false) {
  if (llmOverviewCache && !force && (!baseUrl || llmOverviewCache.base_url === baseUrl.replace(/\/+$/, ''))) {
    return llmOverviewCache;
  }
  const qs = baseUrl ? `?base_url=${encodeURIComponent(baseUrl)}` : '';
  const data = await api(`/api/llm/overview${qs}`);
  llmOverviewCache = data;
  return data;
}

function modelPickerRow(label, key, currentVal, allowEmpty = false) {
  return `<div class="field">
    <div class="spread"><span>${label}</span><button type="button" class="linkbtn small" data-action="test-llm" data-id="${key}">测速校验</button></div>
    <div class="model-row">
      <select id="${key}_vendor" class="model-vendor" data-key="${key}" aria-label="${label}厂商"></select>
      <select id="${key}_model" class="model-select" data-key="${key}" data-allow-empty="${allowEmpty ? '1' : '0'}" aria-label="${label}模型"></select>
    </div>
    <input type="text" id="${key}" value="${esc(currentVal || '')}" placeholder="${allowEmpty ? '留空表示不启用备用模型，或手动输入 vendor/model' : '可从上方下拉选择，或手动输入 vendor/model'}" style="font-size:12.5px;height:33px">
    <div id="${key}_test" class="muted small"></div>
  </div>`;
}

function populateModelPickers(ov) {
  const vendors = ov?.vendors || [];
  const quotas = ov?.vendor_quotas || {};
  const statusEl = $('#llmProbeStatus');
  if (statusEl) {
    const nModels = (ov?.models || []).length;
    statusEl.className = ov?.ok ? 'down small' : 'warn small';
    statusEl.textContent = ov?.ok
      ? `已连接 ${ov.base_url} · 共 ${vendors.length} 个厂商 / ${nModels} 个可用模型`
      : `模型列表探测异常：${ov?.error || '未连接'}（仍可手动输入）`;
  }

  const syncModels = (key, vendorId, preferredModel) => {
    const mSel = $(`#${key}_model`);
    const inp = $(`#${key}`);
    if (!mSel || !inp) return;
    const allowEmpty = mSel.dataset.allowEmpty === '1';
    const curVal = preferredModel !== undefined ? preferredModel : inp.value.trim();
    const list = vendorId
      ? ((vendors.find(v => v.vendor === vendorId)?.models) || [])
      : (ov?.models || []);
    const opts = [];
    if (allowEmpty) opts.push(`<option value="">（不启用备用模型）</option>`);
    else opts.push(`<option value="">— 选择模型 —</option>`);
    let hasCur = !curVal;
    list.forEach(m => {
      const sel = m.id === curVal ? ' selected' : '';
      if (m.id === curVal) hasCur = true;
      const tag = m.label && m.label !== m.id ? `${m.id} · ${m.label}` : m.id;
      opts.push(`<option value="${esc(m.id)}"${sel}>${esc(tag)}</option>`);
    });
    if (curVal && !hasCur) {
      opts.push(`<option value="${esc(curVal)}" selected>${esc(curVal)}（当前配置）</option>`);
    }
    mSel.innerHTML = opts.join('');
    if (curVal) mSel.value = curVal;
  };

  ['aiScan', 'aiIntra', 'aiFall'].forEach(key => {
    const vSel = $(`#${key}_vendor`);
    const mSel = $(`#${key}_model`);
    const inp = $(`#${key}`);
    if (!vSel || !mSel || !inp) return;
    const curVal = inp.value.trim();
    const curV = vendorOfModel(curVal);
    const vOpts = [`<option value="">全部厂商 (${(ov?.models || []).length})</option>`];
    vendors.forEach(v => {
      const q = quotas[v.vendor];
      const remTxt = (q && q.remaining_pct != null) ? ` · 余${Math.round(q.remaining_pct)}%` : '';
      const sel = v.vendor === curV ? ' selected' : '';
      vOpts.push(`<option value="${esc(v.vendor)}"${sel}>${esc(v.label || v.vendor)} (${v.count}${remTxt})</option>`);
    });
    vSel.innerHTML = vOpts.join('');
    if (curV && vendors.some(v => v.vendor === curV)) vSel.value = curV;
    syncModels(key, vSel.value, curVal);

    vSel.onchange = () => {
      const chosenVendor = vSel.value;
      const vObj = vendors.find(v => v.vendor === chosenVendor);
      const keepCur = inp.value.trim();
      const firstId = vObj?.models?.[0]?.id || '';
      const nextModel = (chosenVendor && vendorOfModel(keepCur) !== chosenVendor) ? firstId : keepCur;
      syncModels(key, chosenVendor, nextModel);
      if (nextModel) inp.value = nextModel;
    };
    mSel.onchange = () => {
      inp.value = mSel.value;
      const mv = vendorOfModel(mSel.value);
      if (mv && vendors.some(v => v.vendor === mv)) vSel.value = mv;
    };
    inp.oninput = () => {
      const val = inp.value.trim();
      const mv = vendorOfModel(val);
      if (mv && vendors.some(v => v.vendor === mv) && vSel.value !== mv) {
        vSel.value = mv;
        syncModels(key, mv, val);
      } else {
        mSel.value = val;
      }
    };
  });
}

function openSettingsModal(tabIdx = ui.settingsTab) {
  ui.settingsTab = tabIdx;
  const cfg = S?.config || {};
  const p = cfg.params || {};
  const st = cfg.strategies || {};
  const push = cfg.push || {};
  const pushes = S?.pushes || [];

  const tabsHtml = `
    <div class="modaltabs">
      ${['风控与策略', 'AI 模型路由', '推送与邮箱'].map((n, i) =>
        `<button type="button" class="${i === tabIdx ? 'active' : ''}" data-action="settab" data-id="${i}">${n}</button>`
      ).join('')}
    </div>`;

  let inner = '';
  if (tabIdx === 0) {
    inner = `<form id="cfgForm" class="stack">
      <div class="fields">
        ${field('总资金上限 (元)', 'cCap', cfg.account_capital || 200000, 'min="10000" step="10000"')}
        ${field('单票上限 (%)', 'cSingle', Math.round((cfg.max_single_pos_pct || 0.35) * 100), 'min="5" max="100"')}
        ${field('最大持仓数', 'cMaxPos', cfg.max_positions || 3, 'min="1" max="20"')}
        ${field('同板块最多持有', 'cSameSec', cfg.max_same_sector_pos || 2, 'min="1" max="10"')}
        ${field('硬止损幅度 (%)', 'cSl', Math.abs(Number(p.hard_stop_loss || -0.055) * 100).toFixed(1), 'min="1" max="20" step="0.5"')}
        ${field('AI 最低放行分', 'cAiMin', cfg.ai_min_score ?? 65, 'min="0" max="100"')}
      </div>
      ${field('禁止新开仓时间', 'cCut', p.no_new_buy_after || '14:35', '', 'time')}
      <div class="box stack">
        <b>启用策略开关</b>
        <div class="fields">
          ${Object.entries(STRAT_META).map(([k, v]) =>
            `<label class="spread"><span>${v.label}</span><input type="checkbox" id="st_${k}" ${st[k] !== false ? 'checked' : ''}></label>`
          ).join('')}
        </div>
      </div>
      <div id="error" class="up small" role="alert"></div>
    </form>`;
  } else if (tabIdx === 1) {
    inner = `<form id="cfgForm" class="stack">
      <label class="spread"><span>启用 AI 复核与盘中快核</span><input type="checkbox" id="aiEnabled" ${cfg.ai_enabled !== false ? 'checked' : ''}></label>
      <div class="field">
        <div class="spread"><span>Magpie / OpenAI Base URL</span><button type="button" class="linkbtn small" data-action="refresh-llm">刷新模型列表</button></div>
        <input type="text" id="aiBase" value="${esc(cfg.ai_base_url || 'http://127.0.0.1:3425/v1')}">
        <div id="llmProbeStatus" class="muted small">正在探测本机 Magpie 厂商与模型列表…</div>
      </div>
      ${modelPickerRow('盘前精选模型', 'aiScan', cfg.ai_scanner_model || '')}
      ${modelPickerRow('盘中快核模型', 'aiIntra', cfg.ai_intraday_model || '')}
      ${modelPickerRow('降级备用模型', 'aiFall', cfg.ai_fallback_model || '', true)}
      <div id="error" class="up small" role="alert"></div>
    </form>`;
  } else {
    inner = `<form id="cfgForm" class="stack">
      <label class="spread"><span>启用消息推送（含 QQ 邮箱）</span><input type="checkbox" id="pEmailOn" ${cfg.push_enabled !== false ? 'checked' : ''}></label>
      <div class="fields">
        ${field('发件邮箱 (QQ)', 'pSender', push.email_user || '', '', 'email')}
        ${field('收件邮箱', 'pRecv', push.email_to || '', '', 'email')}
      </div>
      ${field('SMTP 授权码（留空保持原配置）', 'pAuth', '', `placeholder="${push.email_auth_code_set ? '已配置（脱敏保护）' : '请输入授权码'}"`, 'password')}
      <div class="spread">
        <button type="button" class="btn mini" data-action="test-push">${icon('Bell', 14)}发送测试邮件</button>
        <span class="muted small">最近推送 ${pushes.length} 条</span>
      </div>
      ${pushes.length ? `<div class="box stack">${pushes.slice(0, 4).map(r =>
        `<div class="spread small"><span>${esc(r.title || r.channel)}</span><span class="${r.ok ? 'down' : 'up'}">${r.ok ? '成功' : '失败'}</span></div>`
      ).join('')}</div>` : ''}
      <div id="error" class="up small" role="alert"></div>
    </form>`;
  }

  openDialog('风控与系统设置', tabsHtml + inner, ' ');
  if (tabIdx === 1) {
    fetchLlmOverview($('#aiBase')?.value.trim() || '')
      .then(ov => populateModelPickers(ov))
      .catch(err => {
        const el = $('#llmProbeStatus');
        if (el) { el.className = 'warn small'; el.textContent = '探测失败：' + err.message; }
      });
  }
  setModalAction('保存设置', async () => {
    try {
      let patch = {};
      if (tabIdx === 0) {
        patch = {
          account_capital: Number($('#cCap').value),
          max_single_pos_pct: Number($('#cSingle').value) / 100,
          max_positions: Number($('#cMaxPos').value),
          max_same_sector_pos: Number($('#cSameSec').value),
          ai_min_score: Number($('#cAiMin').value),
          params: {
            hard_stop_loss: -Math.abs(Number($('#cSl').value)) / 100,
            no_new_buy_after: $('#cCut').value,
          },
          strategies: {
            A_deep_dip: $('#st_A_deep_dip').checked,
            B_anti_nuke: $('#st_B_anti_nuke').checked,
            C_ma_swing: $('#st_C_ma_swing').checked,
            D_cycle_rot: $('#st_D_cycle_rot').checked,
          },
        };
      } else if (tabIdx === 1) {
        patch = {
          ai_enabled: $('#aiEnabled').checked,
          ai_base_url: $('#aiBase').value.trim(),
          ai_scanner_model: $('#aiScan').value.trim(),
          ai_intraday_model: $('#aiIntra').value.trim(),
          ai_fallback_model: $('#aiFall').value.trim(),
        };
      } else {
        patch = {
          push_enabled: $('#pEmailOn').checked,
          push: {
            email_user: $('#pSender').value.trim(),
            email_to: $('#pRecv').value.trim(),
            email_auth_code: $('#pAuth').value.trim(),
          },
        };
      }
      await api('/api/settings', { method: 'POST', body: JSON.stringify(patch) });
      llmOverviewCache = null;
      closeDialog();
      await refreshState();
      toast('设置已保存并热生效');
    } catch (err) {
      if ($('#error')) $('#error').textContent = err.message;
    }
  });
}

/* ---------------- Event Delegation ---------------- */
document.addEventListener('click', async e => {
  const el = e.target.closest('[data-action]');
  if (!el) return;
  const act = el.dataset.action;
  const id = el.dataset.id;

  if (act === 'close') return closeDialog();
  if (act === 'nav') {
    ui.tab = id;
    renderAll();
    return;
  }
  if (act === 'theme') {
    const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
    document.documentElement.dataset.theme = next;
    localStorage.setItem('qs-theme', next);
    renderHeader();
    if (ui.tab === 'home') {
      $$('canvas.spark, canvas.tiny').forEach(drawSpark);
      if ($('#plot')) drawMainPlot($('#plot'));
    }
    return;
  }
  if (act === 'privacy') {
    ui.hidden = !ui.hidden;
    localStorage.setItem('qs-hidden', ui.hidden ? '1' : '0');
    renderOverview();
    renderLedger();
    return;
  }
  if (act === 'scan') {
    try {
      await api('/api/scan', { method: 'POST', body: JSON.stringify({ use_ai: true, send_push: false }) });
      toast('已启动全 A 主板扫描，完成后自动刷新');
      await refreshState();
    } catch (err) {
      toast('扫描启动失败：' + err.message);
    }
    return;
  }
  if (act === 'run-bt') {
    try {
      await api('/api/backtest/run', { method: 'POST' });
      backtestReport = null;
      toast('已启动全 A 回测任务');
      await refreshState();
    } catch (err) {
      toast('回测失败：' + err.message);
    }
    return;
  }
  if (act === 'market') return openMarketModal();
  if (act === 'index') return openIndexModal(id);
  if (act === 'settings') return openSettingsModal(0);
  if (act === 'settab') return openSettingsModal(Number(id));
  if (act === 'refresh-llm') {
    const base = $('#aiBase')?.value.trim() || '';
    const el = $('#llmProbeStatus');
    if (el) { el.className = 'muted small'; el.textContent = '正在刷新本机 Magpie 模型列表…'; }
    try {
      const ov = await fetchLlmOverview(base, true);
      populateModelPickers(ov);
    } catch (err) {
      if (el) { el.className = 'warn small'; el.textContent = '刷新失败：' + err.message; }
    }
    return;
  }
  if (act === 'test-llm') {
    const model = $(`#${id}`)?.value.trim() || '';
    const base = $('#aiBase')?.value.trim() || '';
    const out = $(`#${id}_test`);
    if (!model) {
      if (out) { out.className = 'warn small'; out.textContent = '请先选择或填写模型 ID'; }
      return;
    }
    if (out) { out.className = 'muted small'; out.textContent = `正在测速 ${model}…`; }
    try {
      const res = await api('/api/llm/test', { method: 'POST', body: JSON.stringify({ base_url: base, model }) });
      if (out) {
        out.className = res.ok ? 'down small' : 'up small';
        out.textContent = res.ok
          ? `✓ 连通 ${res.ms ?? '--'}ms${res.json_ok ? ' · JSON 校验通过' : ' · 返回非 JSON'}`
          : `✕ 失败：${res.error || '未知错误'}`;
      }
    } catch (err) {
      if (out) { out.className = 'up small'; out.textContent = '✕ 测速异常：' + err.message; }
    }
    return;
  }
  if (act === 'manual') return openPositionModal('');
  if (act === 'follow') return openPositionModal(currentStock()?.code || '');
  if (act === 'follow-code') return openPositionModal(id);
  if (act === 'sell') return openClosePositionModal(id);
  if (act === 'info') return openStockInfoModal();
  if (act === 'scaninfo') return openScanInfoModal();
  if (act === 'filter') return openFilterModal();
  if (act === 'search') {
    ui.search = !ui.search;
    if (!ui.search) ui.query = '';
    renderListOnly();
    if (ui.search && $('#q')) $('#q').focus();
    return;
  }
  if (act === 'group') {
    ui.group = id;
    renderListOnly();
    return;
  }
  if (act === 'sort') {
    const key = el.dataset.key;
    if (ui.sort === key) {
      if (ui.order === -1) ui.order = 1;
      else { ui.sort = ''; ui.order = -1; }
    } else {
      ui.sort = key;
      ui.order = -1;
    }
    renderListOnly(true);
    return;
  }
  if (act === 'select') {
    ui.selectedCode = id;
    renderListOnly(true);
    if (window.innerWidth <= 1049 && $('#detail')) $('#detail').scrollIntoView({ behavior: 'smooth', block: 'start' });
    return;
  }
  if (act === 'reset') {
    ui.group = 'ALL'; ui.query = ''; ui.onlyFav = false; ui.onlyPass = false; ui.search = false;
    renderListOnly();
    return;
  }
  if (act === 'star') {
    const s = currentStock();
    if (!s) return;
    const idx = ui.favs.indexOf(s.code);
    if (idx >= 0) ui.favs.splice(idx, 1);
    else ui.favs.push(s.code);
    localStorage.setItem('qs-favs', JSON.stringify(ui.favs));
    renderListOnly(true);
    toast(idx >= 0 ? '已取消自选' : '已加入自选');
    return;
  }
  if (act === 'period') {
    ui.period = id;
    renderDetail();
    bindCanvases();
    return;
  }
  if (act === 'ma') {
    ui.showMA = !ui.showMA;
    renderDetail();
    bindCanvases();
    return;
  }
  if (act === 'zoom-in') return zoomCurrentChart(0.74, 0.85);
  if (act === 'zoom-out') return zoomCurrentChart(1.35, 0.85);
  if (act === 'zoom-reset') return resetCurrentChartView();
  if (act === 'large') {
    ui.large = !ui.large;
    document.body.classList.toggle('large', ui.large);
    renderDetail();
    bindCanvases();
    return;
  }
  if (act === 'ignore') {
    const s = currentStock();
    if (!s) return;
    try {
      await api(`/api/watchlist/${encodeURIComponent(s.code)}/status`, { method: 'POST', body: JSON.stringify({ status: 'IGNORED' }) });
      await refreshState();
      toast(`已忽略 ${s.name}`);
    } catch (err) {
      toast('操作失败：' + err.message);
    }
    return;
  }
  if (act === 'restore') {
    try {
      await api(`/api/watchlist/${encodeURIComponent(id)}/status`, { method: 'POST', body: JSON.stringify({ status: 'ACTIVE' }) });
      closeDialog();
      await refreshState();
      toast('已恢复至观察池');
    } catch (err) {
      toast('操作失败：' + err.message);
    }
    return;
  }
  if (act === 'ledger') {
    ui.ledger = Number(id);
    renderLedger();
    return;
  }
  if (act === 'dismiss-sig') {
    try {
      await api(`/api/signals/${id}/dismiss`, { method: 'POST' });
      await refreshState();
    } catch (_) {}
    return;
  }
  if (act === 'test-push') {
    try {
      const res = await api('/api/push/test', { method: 'POST', body: '{}' });
      toast(res.ok ? '测试邮件已发送' : '发送失败，请检查授权码与网络');
      await refreshState();
      if (modal.open) openSettingsModal(2);
    } catch (err) {
      toast('推送异常：' + err.message);
    }
    return;
  }
  if (act === 'blind-guess') {
    ui.blindGuess[id] = el.dataset.val;
    ui.blindRevealed[id] = true;
    renderBlindtestView();
    return;
  }
  if (act === 'blind-reveal') {
    ui.blindRevealed[id] = true;
    renderBlindtestView();
    return;
  }
});

document.addEventListener('input', e => {
  if (e.target.id === 'q') {
    ui.query = e.target.value;
    renderListOnly(true);
  }
});
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && ui.large) {
    ui.large = false;
    document.body.classList.remove('large');
    renderDetail();
    bindCanvases();
  }
});
modal.addEventListener('click', e => {
  if (e.target === modal) closeDialog();
});

/* ---------------- Live Bootstrap & SSE ---------------- */
async function refreshState() {
  const data = await api('/api/state');
  const prevBt = S?.backtesting;
  S = data;
  if (prevBt && !S.backtesting) backtestReport = null;
  renderAll();
}

function connectSSE() {
  if (sse) sse.close();
  sse = new EventSource('/api/stream');
  sse.onmessage = ev => {
    try {
      const next = JSON.parse(ev.data);
      const prevBt = S?.backtesting;
      S = next;
      if (prevBt && !S.backtesting) backtestReport = null;
      // Preserve open modal and search input focus during live SSE ticks
      const searchFocused = document.activeElement?.id === 'q';
      if (ui.tab === 'home') {
        renderHeader();
        renderOverview();
        if (!searchFocused) renderWatchhead();
        renderRows();
        renderDetail();
        renderLedger();
        bindCanvases();
        ensureSparklines();
      } else {
        renderHeader();
      }
    } catch (_) {}
  };
  sse.onerror = () => {
    if (sse) sse.close();
    setTimeout(connectSSE, 4000);
  };
}

refreshState().then(connectSSE).catch(err => {
  $('#market').innerHTML = `<div class="empty">连接后端失败：${esc(err.message)}</div>`;
});
