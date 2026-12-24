(() => {
  "use strict";

  const THEME_KEY = "qo_theme";

  function currentTheme() {
    const t = document.documentElement.getAttribute("data-theme");
    return t === "titanium" ? "titanium" : "light";
  }

  function getChartPalette(theme = currentTheme()) {
    if (theme === "titanium") {
      return {
        textColor: "#989aa3",
        gridVert: "rgba(255, 255, 255, 0.05)",
        gridHorz: "rgba(255, 255, 255, 0.062)",
        border: "rgba(255, 255, 255, 0.09)",
        crosshair: "rgba(255, 255, 255, 0.32)",
        crosshairLabelBg: "#383b43",
        vwap: "#ffd644",
        leader: "#5ac8fa",
        etf: "#c58af9",
        index: "#ffa348",
        ma: "#989aa3",
        bandBuy: "rgba(255, 69, 88, 0.55)",
        bandSell: "rgba(0, 217, 126, 0.52)",
        preAuction: "#ffd644",
        upLine: "#ff4558",
        upTop: "rgba(255, 69, 88, 0.20)",
        upBottom: "rgba(255, 69, 88, 0.01)",
        downLine: "#00d97e",
        downTop: "rgba(0, 217, 126, 0.18)",
        downBottom: "rgba(0, 217, 126, 0.01)",
        volUp: "rgba(255, 69, 88, 0.52)",
        volDown: "rgba(0, 217, 126, 0.45)",
        prevClose: "rgba(255, 255, 255, 0.22)",
        ringIdle: "rgba(255, 255, 255, 0.28)",
        condIdle: "rgba(255, 255, 255, 0.22)",
      };
    }
    return {
      textColor: "#6e6e73",
      gridVert: "rgba(0, 0, 0, 0.05)",
      gridHorz: "rgba(0, 0, 0, 0.065)",
      border: "rgba(0, 0, 0, 0.085)",
      crosshair: "rgba(0, 0, 0, 0.28)",
      crosshairLabelBg: "#1d1d1f",
      vwap: "#d48800",
      leader: "#0071e3",
      etf: "#8944ab",
      index: "#d96b00",
      ma: "#86868b",
      bandBuy: "rgba(223, 36, 56, 0.55)",
      bandSell: "rgba(0, 158, 85, 0.55)",
      preAuction: "#d48800",
      upLine: "#df2438",
      upTop: "rgba(223, 36, 56, 0.16)",
      upBottom: "rgba(223, 36, 56, 0.008)",
      downLine: "#009e55",
      downTop: "rgba(0, 158, 85, 0.14)",
      downBottom: "rgba(0, 158, 85, 0.008)",
      volUp: "rgba(223, 36, 56, 0.42)",
      volDown: "rgba(0, 158, 85, 0.36)",
      prevClose: "rgba(0, 0, 0, 0.20)",
      ringIdle: "rgba(0, 0, 0, 0.20)",
      condIdle: "rgba(0, 0, 0, 0.16)",
    };
  }

  function layerColor(key, theme = currentTheme()) {
    const p = getChartPalette(theme);
    if (key === "vwap") return p.vwap;
    if (key === "leader") return p.leader;
    if (key === "etf") return p.etf;
    if (key === "ma") return p.ma;
    if (key === "index") return p.index;
    return p.ma;
  }

  function initTheme() {
    let saved = "light";
    try {
      const v = localStorage.getItem(THEME_KEY);
      if (v === "titanium" || v === "light") saved = v;
    } catch (_) {}
    document.documentElement.setAttribute("data-theme", saved);
    syncThemeButton(saved);
  }

  function syncThemeButton(theme) {
    const lbl = document.getElementById("theme-label");
    if (lbl) lbl.textContent = theme === "titanium" ? "浅瓷白" : "午夜钛";
    const btn = document.getElementById("btn-theme");
    if (btn) btn.setAttribute("aria-pressed", String(theme === "titanium"));
  }

  let themeFadeTimer = null;

  function setTheme(theme) {
    const next = theme === "titanium" ? "titanium" : "light";
    const reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (!reduced) {
      document.documentElement.classList.add("theme-transitioning");
      clearTimeout(themeFadeTimer);
      themeFadeTimer = setTimeout(() => {
        document.documentElement.classList.remove("theme-transitioning");
      }, 270);
      const btn = document.getElementById("btn-theme");
      if (btn) {
        btn.classList.remove("theme-spinning");
        void btn.offsetWidth;
        btn.classList.add("theme-spinning");
        setTimeout(() => btn.classList.remove("theme-spinning"), 300);
      }
    }
    document.documentElement.setAttribute("data-theme", next);
    try { localStorage.setItem(THEME_KEY, next); } catch (_) {}
    syncThemeButton(next);
    if (chartCtrl && typeof chartCtrl.applyTheme === "function") {
      chartCtrl.applyTheme();
    }
    if (app.data) renderAll();
    syncAllLiquidIndicators(true);
  }

  /* Liquid Glass Sliding Pill Indicator (In-Place Control Feedback, D-033) */
  const liquidThumbState = new WeakMap();

  function syncLiquidIndicator(container, opts = {}) {
    if (!container || !container.isConnected || container.offsetWidth === 0 || container.offsetHeight === 0) return;
    const activeSel = opts.selector || ".active, [aria-current='page']";
    const active = container.querySelector(activeSel);
    let thumb = container.querySelector(":scope > .seg-thumb");
    if (!active || active.offsetWidth === 0) {
      if (thumb) thumb.style.opacity = "0";
      return;
    }
    const reduced = Boolean(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
    const isUnderline = Boolean(opts.underline);
    container.classList.add("has-liquid-thumb");
    if (isUnderline) container.classList.add("liquid-underline");

    let x, y, w, h;
    if (active.offsetParent === container) {
      x = active.offsetLeft;
      y = isUnderline ? container.clientHeight - 2 : active.offsetTop;
      w = active.offsetWidth;
      h = isUnderline ? 2 : active.offsetHeight;
    } else {
      const cs = getComputedStyle(container);
      const bl = parseFloat(cs.borderLeftWidth) || 0;
      const bt = parseFloat(cs.borderTopWidth) || 0;
      const cr = container.getBoundingClientRect();
      const ar = active.getBoundingClientRect();
      x = Math.round((ar.left - cr.left - bl) * 10) / 10;
      y = isUnderline
        ? Math.round((container.clientHeight - 2) * 10) / 10
        : Math.round((ar.top - cr.top - bt) * 10) / 10;
      w = Math.round(ar.width * 10) / 10;
      h = isUnderline ? 2 : Math.round(ar.height * 10) / 10;
    }

    const prev = liquidThumbState.get(container);
    const createdNow = !thumb;
    if (!thumb) {
      thumb = document.createElement("span");
      thumb.className = isUnderline ? "seg-thumb underline" : "seg-thumb";
      thumb.setAttribute("aria-hidden", "true");
      container.prepend(thumb);
    }

    const applyRect = (r) => {
      thumb.style.opacity = "1";
      thumb.style.width = `${r.w}px`;
      thumb.style.height = `${r.h}px`;
      if (!isUnderline) thumb.style.borderRadius = getComputedStyle(active).borderRadius;
      thumb.style.transform = `translate3d(${r.x}px, ${r.y}px, 0)`;
    };

    const target = { x, y, w, h };
    const moved = !prev
      || Math.abs(prev.x - target.x) > 0.5
      || Math.abs(prev.y - target.y) > 0.5
      || Math.abs(prev.w - target.w) > 0.5
      || Math.abs(prev.h - target.h) > 0.5;
    if (reduced || opts.instant || !prev || (createdNow && !moved)) {
      thumb.classList.add("no-anim");
      applyRect(target);
      void thumb.offsetWidth;
      thumb.classList.remove("no-anim");
    } else if (createdNow && prev) {
      // Container was rebuilt via innerHTML (e.g. #op-tabs / #settings-period-tabs): glide from previous thumb!
      thumb.classList.add("no-anim");
      applyRect(prev);
      void thumb.offsetWidth;
      thumb.classList.remove("no-anim");
      requestAnimationFrame(() => applyRect(target));
    } else {
      applyRect(target);
    }
    liquidThumbState.set(container, target);
  }

  function syncAllLiquidIndicators(instant = false) {
    syncLiquidIndicator($("chart-mode-switch"), { instant });
    syncLiquidIndicator($("op-tabs"), { instant });
    syncLiquidIndicator($("report-range"), { instant });
    syncLiquidIndicator($("settings-period-tabs"), { instant });
    syncLiquidIndicator($("settings-tabs"), { instant });
    syncLiquidIndicator($("hist-mode-bar"), { instant });
    syncLiquidIndicator($("hist-tabs"), { instant, underline: true });
  }

  const STATE_LABELS = {
    IDLE: "等待信号",
    PENDING: "待确认成交",
    IN_POSITION: "持仓盯盘",
    DONE_TODAY: "今日已完成",
  };

  const OP_TITLES = {
    "急跌错杀": "急跌错杀 · 正T",
    "龙头补涨": "龙头补涨 · 正T",
    "脉冲衰竭": "脉冲衰竭 · 倒T",
  };

  const LAYER_DEFS = [
    { key: "stock",  label: "底仓",     color: "#FF3B4E", dashed: false, primary: true,  priceKey: "p",  pctKey: "chg" },
    { key: "vwap",   label: "分时均线", color: "#FFE042", dashed: false, primary: true,  priceKey: "v",  pctKey: "vc"  },
    { key: "leader", label: "龙头",     color: "#38BDF8", dashed: false, primary: false, priceKey: "l",  pctKey: "lc", anchorKey: "leader" },
    { key: "etf",    label: "行业ETF",  color: "#C084FC", dashed: false, primary: false, priceKey: "e",  pctKey: "ec", anchorKey: "etf" },
    { key: "ma",     label: "5m MA20", color: "#94A3B8", dashed: false, primary: false, priceKey: "ma", pctKey: "mac" },
    { key: "index",  label: "大盘",     color: "#FB923C", dashed: false, primary: false, priceKey: "i",  pctKey: "ic", anchorKey: "index" },
    { key: "volume", label: "成交量",   color: "#64748B", dashed: false, primary: false, isVol: true },
  ];

  const PUSH_CHANNELS = [
    { key: "email", name: "QQ邮箱", title: "QQ 邮箱" },
    { key: "feishu_webhook", name: "飞书", title: "飞书" },
    { key: "wecom_webhook", name: "企业微信", title: "企业微信" },
    { key: "serverchan_key", name: "Server酱", title: "Server酱" },
  ];

  const PUSH_FIELDS = [
    { channel: "feishu_webhook", key: "feishu_webhook", label: "机器人 Webhook", type: "password", placeholder: "粘贴飞书机器人的 Webhook 地址" },
    { channel: "wecom_webhook", key: "wecom_webhook", label: "机器人 Webhook", type: "password", placeholder: "粘贴企业微信机器人的 Webhook 地址" },
    { channel: "serverchan_key", key: "serverchan_key", label: "SendKey", type: "password", placeholder: "输入 Server酱的 SendKey" },
    { channel: "email", key: "email_user", label: "发件邮箱", type: "email", placeholder: "输入 QQ 邮箱地址" },
    { channel: "email", key: "email_auth_code", label: "SMTP 授权码", type: "password", placeholder: "输入 16 位邮箱授权码" },
    { channel: "email", key: "email_to", label: "收件邮箱", type: "email", placeholder: "默认使用发件邮箱" },
    { channel: "email", key: "email_smtp_host", label: "SMTP 服务器", type: "text", advanced: true, placeholder: "smtp.qq.com" },
    { channel: "email", key: "email_smtp_port", label: "SMTP 端口", type: "number", advanced: true, placeholder: "端口号" },
  ];

  const app = {
    data: null,
    liveData: null,
    selectedCode: localStorage.getItem("quant_t0_code") || null,
    focusedOp: "急跌错杀",
    chartMode: localStorage.getItem("quant_t0_chart_mode") || "price",
    layers: { stock: true, vwap: true, ma: false, leader: true, etf: false, index: false, volume: true },
    drafts: {},
    dirtyPush: {},
    clearedPush: {},
    settings: {
      tab: "models",
      period: "today",
      loading: false,
      requestId: 0,
      overview: null,
      form: null,
      feedback: null,
      testRes: null,
    },
    sseConnected: false,
    lastStreamAt: 0,
    lastPrices: {},
    seenPosEvents: {},
    manualOpenOpen: {},
    followSignal: null,
    customPriceEdited: {},
    actionNotice: null,
    domSigs: {},
    historyPreview: null,
    historyPreviewLoading: false,
    replay: {
      date: null,
      data: null,
      days: [],
      daysLoadedAt: 0,
      loading: false,
      seq: 0,
      open: false,
      cache: {},
    },
    history: { date: "", code: "", tab: "shadow", mode: "auto", data: null },
    report: { range: "all", data: null, text: "", loading: false, seq: 0, digest: null, digestDate: "" },
  };

  /* -------------------- 基础格式化与转义工具 -------------------- */

  const $ = (id) => document.getElementById(id);

  function esc(v) {
    return String(v ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function finite(v) {
    return typeof v === "number" && Number.isFinite(v);
  }

  function cls(v) {
    if (!finite(v) || Math.abs(v) < 1e-6) return "flat";
    return v > 0 ? "up" : "down";
  }

  function isEtfCode(code) {
    const c = String(code || "").replace(/^(sh|sz|bj)/i, "");
    return /^\d{6}$/.test(c) && /^(51|56|58|15|16)/.test(c);
  }

  function fpxCode(v, code) {
    if (!finite(v)) return "--";
    return Number(v).toFixed(isEtfCode(code) ? 3 : 2);
  }

  function roundPxCode(v, code) {
    if (!Number.isFinite(v) || v <= 0) return null;
    const dec = isEtfCode(code) ? 3 : 2;
    const f = Math.pow(10, dec);
    return Math.round(v * f) / f;
  }

  function fmtLotsText(shares) {
    const sh = Number(shares);
    if (!Number.isFinite(sh) || sh <= 0) return "未填仓位";
    if (sh % 100 === 0) return `${sh / 100}手 (${sh}股)`;
    return `${sh}股`;
  }

  function defaultLotsFor(stock, sharesOverride = null) {
    const sh = Number(sharesOverride || stock?.default_shares || stock?.t_volume_limit || stock?.base_volume || 0);
    if (Number.isFinite(sh) && sh >= 100) return Math.max(1, Math.round(sh / 100));
    const px = Number(stock?.quote?.["最新价"] || 0);
    if (px > 0) return Math.max(1, Math.round(20000 / (px * 100)));
    return 1;
  }

  function calcOrderPreview(stock, side, fillPx, lots, opts = {}) {
    const code = stock?.code || "";
    const buy = side === "BUY_T";
    const px = Number(fillPx);
    const lts = Number(lots);
    const valid = Number.isFinite(px) && px > 0 && Number.isFinite(lts) && lts >= 1 && Math.abs(lts - Math.round(lts)) < 1e-6;
    if (!valid) return { valid: false };
    const intLots = Math.round(lts);
    const shares = intLots * 100;
    const notional = px * shares;
    const c = app.data?.costs || {};
    const rules = app.data?.rules || {};
    const commRate = Number.isFinite(Number(c.commission_rate)) ? Number(c.commission_rate) : 0.0005;
    const minComm = Number.isFinite(Number(c.min_commission)) ? Number(c.min_commission) : 5.0;
    const stampDuty = Number.isFinite(Number(c.stamp_duty)) ? Number(c.stamp_duty) : 0.0005;
    const transferRate = Number.isFinite(Number(c.transfer_rate)) ? Number(c.transfer_rate) : 0.00001;
    const etf = isEtfCode(code);
    const buyComm = Math.max(minComm, notional * commRate);
    const sellComm = Math.max(minComm, notional * commRate);
    const stamp = etf ? 0 : notional * stampDuty;
    const transfer = etf ? 0 : notional * transferRate * 2;
    const totalFee = buyComm + sellComm + stamp + transfer;
    const costPct = notional > 0 ? totalFee / notional : 0;

    const th = stock?.thresholds || {};
    const tpPct = Number.isFinite(Number(opts.tp)) && Number(opts.tp) > 0
      ? Number(opts.tp)
      : (Number(th.target_profit_rate) || 0.011);
    const slPct = Number.isFinite(Number(opts.sl)) && Number(opts.sl) > 0
      ? Number(opts.sl)
      : (Number(th.hard_stop_loss) || 0.015);

    const autoHang = roundPxCode(px * (buy ? (1 + tpPct) : (1 - tpPct)), code);
    const autoStop = roundPxCode(px * (buy ? (1 - slPct) : (1 + slPct)), code);
    const customHang = Number(opts.customHang);
    const customStop = Number(opts.customStop);
    const effHang = (Number.isFinite(customHang) && customHang > 0) ? roundPxCode(customHang, code) : autoHang;
    const effStop = (Number.isFinite(customStop) && customStop > 0) ? roundPxCode(customStop, code) : autoStop;

    const beBuf = Number.isFinite(Number(rules.exit_breakeven_buffer)) ? Number(rules.exit_breakeven_buffer) : 0.0010;
    const bePct = Math.max(costPct + beBuf, 0.0025);
    const breakevenPx = roundPxCode(px * (buy ? (1 + bePct) : (1 - bePct)), code);
    const armRatio = Number.isFinite(Number(rules.exit_arm_tp_ratio)) ? Number(rules.exit_arm_tp_ratio) : 0.65;
    const armMin = Number.isFinite(Number(rules.exit_arm_min_pct)) ? Number(rules.exit_arm_min_pct) : 0.0045;
    const effTpGross = effHang ? (buy ? (effHang / px - 1) : (1 - effHang / px)) : tpPct;
    const effSlGross = effStop ? (buy ? (effStop / px - 1) : (1 - effStop / px)) : -slPct;
    const armPct = Math.min(Math.max(armMin, Math.max(0.003, effTpGross) * armRatio), Math.max(armMin, Math.max(0.003, effTpGross) * 0.90));
    const armPx = roundPxCode(px * (buy ? (1 + armPct) : (1 - armPct)), code);

    const tpNetPct = effTpGross - costPct;
    const tpNetYuan = notional * tpNetPct;
    const slNetPct = effSlGross - costPct;
    const slNetYuan = notional * slNetPct;

    const warnings = [];
    const bank = Number(stock?.base_volume || 0);
    if (bank > 0 && shares > bank) {
      warnings.push(`超出配置底仓 ${fmtLotsText(bank)}`);
    }
    if (effTpGross <= costPct + 0.001) {
      warnings.push(`手数偏小或挂价过近：真实费率 ${(costPct * 100).toFixed(2)}% 几乎吃掉目标空间 ${(effTpGross * 100).toFixed(2)}%`);
    }
    if (effHang && effStop && ((buy && effHang <= effStop) || (!buy && effHang >= effStop))) {
      warnings.push("预挂止盈价与硬止损价方向冲突");
    }
    if (effStop && ((buy && effStop >= px) || (!buy && effStop <= px))) {
      warnings.push("硬止损价需位于成交价反向一侧");
    }
    return {
      valid: true,
      buy,
      lots: intLots,
      shares,
      notional,
      etf,
      totalFee,
      costPct,
      tpPct,
      slPct,
      autoHang,
      autoStop,
      effHang,
      effStop,
      breakevenPx,
      armPct,
      armPx,
      effTpGross,
      effSlGross,
      tpNetPct,
      tpNetYuan,
      slNetPct,
      slNetYuan,
      warnings,
    };
  }

  function renderCalcPreviewHtml(p, code) {
    if (!p || !p.valid) {
      return `<div class="calc-preview-bar"><span class="hud-sub">输入成交价与正整数手数后，这里立刻算出挂单价、真实保本位、万五+印花税费用与预估净盈亏。</span></div>`;
    }
    const feeLbl = p.etf ? "万五免税费" : "万五+印花税";
    const tpYuanStr = `${p.tpNetYuan >= 0 ? "+¥" : "-¥"}${Math.abs(Math.round(p.tpNetYuan))}`;
    const slYuanStr = `${p.slNetYuan >= 0 ? "+¥" : "-¥"}${Math.abs(Math.round(p.slNetYuan))}`;
    const tpPctSign = p.tpNetPct >= 0 ? "+" : "";
    const warnHtml = p.warnings.length
      ? `<div class="calc-preview-warn">⚠ ${esc(p.warnings.join("；"))}</div>`
      : "";
    return `
      <div class="calc-preview-bar ${p.warnings.length ? "warn" : ""}">
        <div class="calc-preview-row mono">
          <span><b>${p.lots}手</b> (${p.shares}股) · 约 ¥${Math.round(p.notional).toLocaleString("zh-CN")}</span>
          <span>${feeLbl} <b>¥${p.totalFee.toFixed(1)}</b> (${(p.costPct * 100).toFixed(2)}%)</span>
          <span>真实保本 <b style="color:var(--amber);">¥${fpxCode(p.breakevenPx, code)}</b> <small style="color:var(--text-mute)">(${p.buy ? "涨至" : "跌至"} ¥${fpxCode(p.armPx, code)} 锁保本)</small></span>
        </div>
        <div class="calc-preview-row mono">
          <span>预挂止盈 <b class="up">¥${fpxCode(p.effHang, code)}</b> (${(p.effTpGross * 100 >= 0 ? "+" : "")}${(p.effTpGross * 100).toFixed(2)}% · 扣费净赚 <b class="${cls(p.tpNetYuan)}">${tpYuanStr}</b> / ${tpPctSign}${(p.tpNetPct * 100).toFixed(2)}%)</span>
          <span>硬止损 <b class="down">¥${fpxCode(p.effStop, code)}</b> (${(p.effSlGross * 100).toFixed(2)}% · 预亏 <b class="down">${slYuanStr}</b>)</span>
        </div>
        ${warnHtml}
      </div>
    `;
  }

  function hasFocusedFormControl(el) {
    const ae = document.activeElement;
    return Boolean(el && ae && el.contains(ae) && /^(INPUT|SELECT|TEXTAREA)$/.test(ae.tagName));
  }

  function syncOrderFormLive(formEl, editedRole = "") {
    const stock = currentStock();
    if (!formEl || !stock) return;
    const pxEl = formEl.querySelector('[data-of-role="px"]');
    const lotsEl = formEl.querySelector('[data-of-role="lots"]');
    const sideEl = formEl.querySelector('[data-of-role="side"]');
    const hangEl = formEl.querySelector('[data-of-role="hang"]');
    const slEl = formEl.querySelector('[data-of-role="sl"]');
    const prevEl = formEl.querySelector('[data-of-preview]');
    const resetEl = formEl.querySelector('[data-reset-order-calc]');

    const side = sideEl ? sideEl.value : (formEl.dataset.ofSide || "BUY_T");
    const tpOpt = formEl.dataset.ofTp ? parseFloat(formEl.dataset.ofTp) : null;
    const slOpt = formEl.dataset.ofSl ? parseFloat(formEl.dataset.ofSl) : null;
    const pxVal = parseFloat(pxEl?.value || "0");
    const lotsVal = parseFloat(lotsEl?.value || "0");

    if (editedRole === "hang" && hangEl?.dataset.draft) {
      app.customPriceEdited[hangEl.dataset.draft] = Boolean(String(hangEl.value || "").trim());
    }
    if (editedRole === "sl" && slEl?.dataset.draft) {
      app.customPriceEdited[slEl.dataset.draft] = Boolean(String(slEl.value || "").trim());
    }

    const baseCalc = calcOrderPreview(stock, side, pxVal, lotsVal, { tp: tpOpt, sl: slOpt });
    if (baseCalc.valid) {
      if (hangEl && !app.customPriceEdited[hangEl.dataset.draft]) {
        const sVal = fpxCode(baseCalc.autoHang, stock.code);
        hangEl.value = sVal;
        if (hangEl.dataset.draft) app.drafts[hangEl.dataset.draft] = sVal;
      }
      if (slEl && !app.customPriceEdited[slEl.dataset.draft]) {
        const sVal = fpxCode(baseCalc.autoStop, stock.code);
        slEl.value = sVal;
        if (slEl.dataset.draft) app.drafts[slEl.dataset.draft] = sVal;
      }
    }
    const customHang = hangEl ? parseFloat(hangEl.value || "0") : null;
    const customStop = slEl ? parseFloat(slEl.value || "0") : null;
    const fullCalc = calcOrderPreview(stock, side, pxVal, lotsVal, {
      tp: tpOpt, sl: slOpt,
      customHang: Number.isFinite(customHang) && customHang > 0 ? customHang : null,
      customStop: Number.isFinite(customStop) && customStop > 0 ? customStop : null,
    });
    if (prevEl) prevEl.innerHTML = renderCalcPreviewHtml(fullCalc, stock.code);
    if (resetEl) {
      const anyCustom = Boolean(
        (hangEl?.dataset.draft && app.customPriceEdited[hangEl.dataset.draft])
        || (slEl?.dataset.draft && app.customPriceEdited[slEl.dataset.draft])
      );
      resetEl.classList.toggle("hidden", !anyCustom);
    }
  }

  function playPosChime() {
    try {
      const Ctx = window.AudioContext || window.webkitAudioContext;
      if (!Ctx) return;
      const ctx = new Ctx();
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = "sine";
      osc.frequency.setValueAtTime(880, ctx.currentTime);
      osc.frequency.exponentialRampToValueAtTime(1174.66, ctx.currentTime + 0.14);
      gain.gain.setValueAtTime(0.06, ctx.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.28);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start();
      osc.stop(ctx.currentTime + 0.29);
      setTimeout(() => { try { ctx.close(); } catch (_) {} }, 400);
    } catch (_) {}
  }

  /**
   * Resolve whole-curve tone for 底仓 based on the latest price change:
   * negative -> green; flat (0.00%) or positive or pre-tick -> red (never white).
   */
  function resolveStockTone(stock, latestBar) {
    const barChg = latestBar && finite(latestBar.chg) ? latestBar.chg : null;
    const q = stock?.quote || {};
    const rawQuoteChg = q["涨跌幅"];
    const quoteChg = rawQuoteChg !== null && rawQuoteChg !== undefined && rawQuoteChg !== "" && finite(Number(rawQuoteChg))
      ? Number(rawQuoteChg)
      : null;
    const livePxRaw = q["最新价"];
    const livePx = livePxRaw !== null && livePxRaw !== undefined && livePxRaw !== "" && finite(Number(livePxRaw)) && Number(livePxRaw) > 0
      ? Number(livePxRaw)
      : null;
    const prevClose = q["昨收"] !== null && q["昨收"] !== undefined && q["昨收"] !== "" && finite(Number(q["昨收"])) && Number(q["昨收"]) > 0
      ? Number(q["昨收"])
      : null;
    const pxDiffChg = (livePx !== null && prevClose !== null) ? ((livePx - prevClose) / prevClose) * 100 : null;
    // During 09:15-09:24 pre-match call auction (最新价=0), quote涨跌幅 may be 0 while virtual barChg moves; prefer barChg until matched.
    const quoteChange = livePx !== null ? (quoteChg !== null ? quoteChg : pxDiffChg) : null;
    // Live mode uses latest matched quote change; off-market preview & pre-match align with the plotted curve's final bar.
    const chg = stock?.chart_preview
      ? (barChg !== null ? barChg : (quoteChange !== null ? quoteChange : quoteChg))
      : (quoteChange !== null ? quoteChange : (barChg !== null ? barChg : quoteChg));
    const pal = getChartPalette();
    if (finite(chg) && chg < -1e-6) {
      return {
        line: pal.downLine,
        top: pal.downTop,
        bottom: pal.downBottom,
      };
    }
    return {
      line: pal.upLine,
      top: pal.upTop,
      bottom: pal.upBottom,
    };
  }

  function fpx(v, digits = 2) {
    return finite(v) ? v.toFixed(digits) : "--";
  }

  function fpct(v, isRatio = false, digits = 2) {
    if (!finite(v)) return "--";
    const num = isRatio ? v * 100 : v;
    const sign = num > 0 ? "+" : "";
    return `${sign}${num.toFixed(digits)}%`;
  }

  function fmtVol(v) {
    if (!finite(v)) return "--";
    if (v >= 10000) return `${(v / 10000).toFixed(2)}万`;
    return `${Math.round(v)}`;
  }

  function fmtShou(shares) {
    if (!finite(shares)) return "--";
    const lots = shares / 100;
    if (lots <= 0) return "0手";
    if (lots >= 10000) return `${(lots / 10000).toFixed(2)}万手`;
    if (lots >= 10) return `${Math.round(lots)}手`;
    return `${Number(lots.toFixed(1))}手`;
  }

  function fmtBarAmt(shares, px) {
    if (!finite(shares) || !finite(px) || shares <= 0 || px <= 0) return "--";
    const amt = shares * px;
    if (amt >= 1e8) return `${(amt / 1e8).toFixed(2)}亿`;
    if (amt >= 1e4) return `${(amt / 1e4).toFixed(1)}万`;
    return `${Math.round(amt)}元`;
  }

  function fmtAmtWan(v) {
    if (!finite(v)) return "--";
    if (v >= 10000) return `${(v / 10000).toFixed(2)}亿`;
    return `${Math.round(v)}万`;
  }

  function fmtRate(v) {
    return finite(v) ? `${(v * 100).toFixed(1).replace(/\.0$/, "")}%` : "--";
  }

  function fmtCny(v, signed = true) {
    if (!finite(v)) return "--";
    const abs = Math.abs(v);
    const body = abs >= 10000
      ? `${(abs / 10000).toFixed(abs >= 100000 ? 1 : 2)}万`
      : Math.round(abs).toLocaleString("zh-CN");
    if (v < 0) return `-¥${body}`;
    return `${signed && v > 0 ? "+" : ""}¥${body}`;
  }

  function fmtTime(epochSec, withDate = false) {
    if (!finite(epochSec)) return "--:--";
    const d = new Date(epochSec * 1000);
    const hh = String(d.getUTCHours()).padStart(2, "0");
    const mm = String(d.getUTCMinutes()).padStart(2, "0");
    if (!withDate) return `${hh}:${mm}`;
    const m = String(d.getUTCMonth() + 1).padStart(2, "0");
    const day = String(d.getUTCDate()).padStart(2, "0");
    return `${m}-${day} ${hh}:${mm}`;
  }

  async function postJson(url, body) {
    const resp = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    });
    const text = await resp.text();
    let data = {};
    try { data = text ? JSON.parse(text) : {}; } catch (_) {}
    if (!resp.ok) {
      throw new Error(data.detail || data.error || data.result || `HTTP ${resp.status}`);
    }
    return data;
  }

  function notifyAction(text, level = "danger") {
    app.actionNotice = { text: String(text || "操作提示"), level, ts: Date.now() };
    const feedback = $("action-feedback");
    feedback.textContent = app.actionNotice.text;
    feedback.dataset.level = level;
    feedback.hidden = false;
    const notice = app.actionNotice;
    setTimeout(() => {
      if (app.actionNotice === notice || !app.actionNotice) feedback.hidden = true;
    }, 8000);
    app.domSigs.banner = "";
    const st = currentStock();
    if (st) renderBanner(st);
  }

  function hasSelectionInside(el) {
    if (!el || typeof window.getSelection !== "function") return false;
    const sel = window.getSelection();
    return Boolean(sel && !sel.isCollapsed && sel.anchorNode && el.contains(sel.anchorNode));
  }

  function setHtmlIfChanged(key, el, sig, htmlBuilder, scrollSel = null) {
    if (!el) return;
    if (app.domSigs[key] === sig) return;
    if (hasSelectionInside(el)) return;
    const prevScroll = scrollSel && el.querySelector(scrollSel) ? el.querySelector(scrollSel).scrollTop : null;
    el.innerHTML = typeof htmlBuilder === "function" ? htmlBuilder() : htmlBuilder;
    app.domSigs[key] = sig;
    if (prevScroll !== null) {
      const box = el.querySelector(scrollSel);
      if (box) box.scrollTop = prevScroll;
    }
  }

  function anchorNamesMap(stock) {
    const map = {};
    for (const a of stock?.anchors || []) {
      if (a.key) map[a.key] = a.name || a.code;
    }
    return map;
  }

  function anchorRealPriceMap(stock) {
    const map = {};
    for (const a of stock?.anchors || []) {
      if (a.key && finite(a.price)) map[a.key] = a.price;
    }
    return map;
  }

  function resolveBidSupport(stock) {
    if (stock && stock.bid_support !== undefined) return stock.bid_support;
    const book = stock?.quote?.["五档"] || {};
    const bids = (book["买"] || []).slice(0, 3).map((x) => parseFloat(x?.[1]) || 0).filter((v) => v > 0);
    const asks = (book["卖"] || []).slice(0, 3).map((x) => parseFloat(x?.[1]) || 0).filter((v) => v > 0);
    if (!bids.length || !asks.length) return null;
    return bids.reduce((a, b) => a + b, 0) >= asks.reduce((a, b) => a + b, 0);
  }

  /* -------------------- 图表双引擎控制器（LW + Canvas 兜底） -------------------- */

  class ChartController {
    constructor() {
      this.host = $("chart");
      this.wrap = $("chart-wrap");
      this.zonesEl = $("chart-zones");
      this.tooltip = $("chart-tooltip");
      this.dock = $("chart-dock");
      this.emptyEl = $("chart-empty");
      this.motion = new window.ChartSeriesMotion();
      this.awaitingSeries = false;

      this.bars = [];
      this.barMap = new Map();
      this.timelineSlots = [];
      this.volStats = { maxVol: 0, avgVol: 0 };
      this.volReadoutEl = null;
      this.stock = null;
      this.hoveredTime = null;
      this.lastCode = null;
      this.lastDay = null;
      this.lastMode = null;
      this.hadData = false;

      this.lwChart = null;
      this.lwSeries = {};
      this.priceLines = [];

      this.fallbackCanvas = null;
      this.fallbackBox = null;
      this.tooltipPointer = null;
      this.tooltipDetails = false;

      this.touchDetailTime = null;
      this.detailPress = null;
      this.lastDetailTap = null;
      this._initEngine();
      $("chart-touch-close").addEventListener("click", () => this._closeTouchDetail());
      const rememberPointer = (ev) => { this.wrap.dataset.pointer = ev.pointerType; };
      this.wrap.addEventListener("pointerdown", rememberPointer, { capture: true, passive: true });
      this.wrap.addEventListener("pointerenter", rememberPointer, { passive: true });
      this._bindTouchDetail();
      // Chart gestures take priority over entrance playback.
      for (const event of ["pointerdown", "wheel"]) {
        this.wrap.addEventListener(event, () => this.motion.finish(), { passive: true, capture: true });
      }
      document.addEventListener("visibilitychange", () => {
        if (document.hidden) this.motion.finish();
      });
      const toggleDetails = (event) => {
        if (event.key !== "Shift" || event.repeat) return;
        this.tooltipDetails = event.type === "keydown";
        const point = this.barMap.get(this.hoveredTime);
        if (this.tooltipPointer && point) this._showTooltip(point, this.tooltipPointer.x, this.tooltipPointer.y);
      };
      window.addEventListener("keydown", toggleDetails);
      window.addEventListener("keyup", toggleDetails);
      window.addEventListener("blur", () => {
        this.tooltipDetails = false;
        this._hideTooltip();
      });
    }

    _initEngine() {
      const pal = getChartPalette();
      if (typeof window.LightweightCharts !== "undefined") {
        this._clampingRange = false;
        this.lwChart = window.LightweightCharts.createChart(this.host, {
          autoSize: true,
          layout: {
            background: { color: "transparent" },
            textColor: pal.textColor,
            fontFamily: "'SF Mono', ui-monospace, Menlo, Monaco, Consolas, monospace",
            fontSize: 11,
            attributionLogo: false,
          },
          grid: {
            vertLines: { color: pal.gridVert },
            horzLines: { color: pal.gridHorz },
          },
          crosshair: {
            mode: window.LightweightCharts.CrosshairMode.Normal,
            vertLine: { color: pal.crosshair, width: 1, style: 2, labelBackgroundColor: pal.crosshairLabelBg },
            horzLine: { color: pal.crosshair, width: 1, style: 2, labelBackgroundColor: pal.crosshairLabelBg },
          },
          handleScale: {
            mouseWheel: true,
            pinch: true,
            axisPressedMouseMove: { time: true, price: true },
          },
          handleScroll: {
            mouseWheel: false,
            pressedMouseMove: true,
            horzTouchDrag: true,
            vertTouchDrag: false,
          },
          rightPriceScale: {
            borderColor: pal.border,
            minimumWidth: 68,
            scaleMargins: { top: 0.13, bottom: 0.25 },
          },
          timeScale: {
            borderColor: pal.border,
            minimumHeight: 30,
            timeVisible: true,
            secondsVisible: false,
            rightOffset: 8,
            fixLeftEdge: false,
            fixRightEdge: false,
            lockVisibleTimeRangeOnResize: true,
            tickMarkFormatter: (time) => (typeof time === "number" ? fmtTime(time) : ""),
          },
          localization: {
            locale: "zh-CN",
            timeFormatter: (time) => (typeof time === "number" ? fmtTime(time) : ""),
          },
        });

        // 全部改为连续清晰实线（禁止碎虚线），并通过线宽与柔和透明度拉开主副视觉层级
        this.lwSeries.volume = this.lwChart.addHistogramSeries({
          priceScaleId: "",
          priceFormat: { type: "volume" },
          lastValueVisible: false,
          priceLineVisible: false,
        });
        this.lwChart.priceScale("").applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });

        this.lwSeries.index = this.lwChart.addLineSeries({
          color: pal.index,
          lineWidth: 1.0,
          lineStyle: 0,
          crosshairMarkerVisible: false,
          lastValueVisible: false,
          priceLineVisible: false,
        });
        this.lwSeries.ma = this.lwChart.addLineSeries({
          color: pal.ma,
          lineWidth: 1.0,
          lineStyle: 0,
          crosshairMarkerVisible: false,
          lastValueVisible: false,
          priceLineVisible: false,
        });
        this.lwSeries.etf = this.lwChart.addLineSeries({
          color: pal.etf,
          lineWidth: 1.05,
          lineStyle: 0,
          crosshairMarkerVisible: false,
          lastValueVisible: false,
          priceLineVisible: false,
        });
        this.lwSeries.leader = this.lwChart.addLineSeries({
          color: pal.leader,
          lineWidth: 1.25,
          lineStyle: 0,
          crosshairMarkerRadius: 3,
          lastValueVisible: false,
          priceLineVisible: false,
        });
        this.lwSeries.vwap = this.lwChart.addLineSeries({
          color: pal.vwap,
          lineWidth: 1.5,
          lineStyle: 0,
          crosshairMarkerRadius: 3.5,
          lastValueVisible: true,
          priceLineVisible: false,
        });
        this.lwSeries.bandBuy = this.lwChart.addLineSeries({
          color: pal.bandBuy,
          lineWidth: 1,
          lineStyle: 2,
          crosshairMarkerVisible: false,
          lastValueVisible: false,
          priceLineVisible: false,
        });
        this.lwSeries.bandSell = this.lwChart.addLineSeries({
          color: pal.bandSell,
          lineWidth: 1,
          lineStyle: 2,
          crosshairMarkerVisible: false,
          lastValueVisible: false,
          priceLineVisible: false,
        });
        this.lwSeries.preAuction = this.lwChart.addLineSeries({
          color: pal.preAuction,
          lineWidth: 1.8,
          lineStyle: 2,
          crosshairMarkerRadius: 3,
          lastValueVisible: false,
          priceLineVisible: false,
        });

        this.lwSeries.stock = this.lwChart.addAreaSeries({
          lineColor: pal.upLine,
          lineWidth: 2.0,
          topColor: pal.upTop,
          bottomColor: pal.upBottom,
          crosshairMarkerRadius: 4,
          lastValueVisible: true,
          priceLineVisible: false,
        });

        this.lwChart.timeScale().subscribeVisibleLogicalRangeChange((range) => {
          const total = Math.max(this.timelineSlots.length, this.bars.length);
          if (!range || !total || this._clampingRange) {
            this._renderZones();
            return;
          }
          const pad = this._edgePad(total);
          const minLeft = -pad - 0.5;
          const maxRight = total - 1 + pad + 0.5;
          if (range.from < minLeft || range.to > maxRight) {
            this._clampingRange = true;
            const from = Math.max(minLeft, range.from);
            const to = Math.min(maxRight, range.to);
            this.lwChart.timeScale().setVisibleLogicalRange({
              from,
              to: Math.max(from + 8, to),
            });
            requestAnimationFrame(() => {
              this._clampingRange = false;
              this._renderZones();
            });
            return;
          }
          this._renderZones();
        });

        this.lwChart.subscribeCrosshairMove((param) => {
          if (!param || !param.point || param.point.x < 0 || param.point.y < 0 || param.time === undefined) {
            this.hoveredTime = null;
            this._hideTooltip();
            const latestPt = this._latestBar();
            this._renderDock(latestPt, false);
            this._updateVolReadout(latestPt, false);
            return;
          }
          const t = typeof param.time === "number" ? param.time : null;
          const pt = t !== null ? this.barMap.get(t) : null;
          if (!pt) {
            this.hoveredTime = null;
            this._hideTooltip();
            const latestPt = this._latestBar();
            this._renderDock(latestPt, false);
            this._updateVolReadout(latestPt, false);
            return;
          }
          this.hoveredTime = pt.t;
          this._renderDock(pt, true);
          this._updateVolReadout(pt, true);
          this._showTooltip(pt, param.point.x, param.point.y);
        });

        const ro = new ResizeObserver(() => {
          this._syncMinBarSpacing();
          if (this.timelineSlots.length) this.fit();
          this._renderZones();
        });
        ro.observe(this.host);
      } else {
        this.fallbackCanvas = document.createElement("canvas");
        this.fallbackCanvas.style.width = "100%";
        this.fallbackCanvas.style.height = "100%";
        this.fallbackCanvas.style.display = "block";
        this.host.appendChild(this.fallbackCanvas);

        this._bindFallbackPointer();
        const ro = new ResizeObserver(() => this._drawFallbackCanvas(null));
        ro.observe(this.host);
      }
    }

    _prepareBars(rawChart) {
      if (!Array.isArray(rawChart) || !rawChart.length) return [];
      const sorted = rawChart
        .filter((d) => d && finite(d.t) && finite(d.p))
        .slice()
        .sort((a, b) => a.t - b.t);
      const dedup = [];
      for (const item of sorted) {
        if (dedup.length && dedup[dedup.length - 1].t === item.t) {
          dedup[dedup.length - 1] = item;
        } else {
          dedup.push(item);
        }
      }
      return dedup;
    }

    _latestBar() {
      return this.bars.length ? this.bars[this.bars.length - 1] : null;
    }

    _findBar(t) {
      if (this.barMap.has(t)) return this.barMap.get(t);
      if (!this.bars.length) return null;
      let lo = 0;
      let hi = this.bars.length - 1;
      while (lo < hi) {
        const mid = (lo + hi) >> 1;
        if (this.bars[mid].t < t) lo = mid + 1;
        else hi = mid;
      }
      if (lo > 0 && Math.abs(this.bars[lo - 1].t - t) < Math.abs(this.bars[lo].t - t)) {
        return this.bars[lo - 1];
      }
      return this.bars[lo];
    }

    _barHm(tSec) {
      if (!finite(tSec)) return null;
      const d = new Date(tSec * 1000);
      return d.getUTCHours() * 100 + d.getUTCMinutes();
    }

    _phaseMeta(pt) {
      const hm = pt ? this._barHm(pt.t) : null;
      const ph = pt?.phase || (hm !== null ? (hm < 930 ? "pre" : (hm === 930 ? "open" : (hm >= 1457 ? "close" : "cont"))) : "cont");
      if (ph === "pre") return { text: "早盘竞价", cls: "pre" };
      if (ph === "open") return { text: "开盘竞价", cls: "pre" };
      if (ph === "close") return { text: "尾盘竞价", cls: "close" };
      return null;
    }

    _dayBaseSec() {
      if (this.bars.length) {
        const d = new Date(this.bars[0].t * 1000);
        return Math.floor(Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate(), 0, 0, 0) / 1000);
      }
      const ds = String(app.data?.date || "");
      const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(ds);
      if (m) return Math.floor(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]), 0, 0, 0) / 1000);
      return null;
    }

    _buildTimelineSlots() {
      const dayBase = this._dayBaseSec();
      if (dayBase === null) return this.bars.map((b) => b.t);
      const hasPre = this.bars.some((b) => {
        const hm = this._barHm(b.t);
        return hm !== null && hm < 930;
      });
      const set = new Set();
      const pushRange = (h1, m1, h2, m2) => {
        for (let m = h1 * 60 + m1; m <= h2 * 60 + m2; m += 1) {
          set.add(dayBase + m * 60);
        }
      };
      if (hasPre) pushRange(9, 15, 9, 29);
      pushRange(9, 30, 11, 30);
      pushRange(13, 0, 15, 0);
      for (const b of this.bars) set.add(b.t);
      return Array.from(set).sort((a, b) => a - b);
    }

    _plotWidth() {
      const hostW = this.host?.clientWidth || 640;
      let scaleW = 66;
      try {
        const w = this.lwChart?.priceScale("right")?.width?.();
        if (finite(w) && w > 24) scaleW = w;
      } catch (_) {}
      return Math.max(160, hostW - scaleW);
    }

    _edgePad(totalSlots = Math.max(this.timelineSlots.length, this.bars.length)) {
      const n = Math.max(2, totalSlots);
      const plotW = this._plotWidth();
      const targetPx = plotW < 340 ? 22 : 26;
      const ratio = Math.min(0.2, targetPx / plotW);
      const raw = (ratio * (n - 1) - 0.5) / Math.max(0.25, 1 - 2 * ratio);
      return Math.max(5, Math.min(28, Math.ceil(raw)));
    }

    _syncMinBarSpacing() {
      if (!this.lwChart) return;
      const total = Math.max(this.timelineSlots.length, this.bars.length);
      if (!total) return;
      const plotW = this._plotWidth();
      const pad = this._edgePad(total);
      const span = Math.max(10, total - 1 + 2 * pad);
      const minSpacing = Math.max(0.35, (plotW - 2) / span);
      this.lwChart.timeScale().applyOptions({ minBarSpacing: minSpacing, rightOffset: pad });
    }

    fit() {
      if (!this.lwChart) return;
      this._syncMinBarSpacing();
      const total = Math.max(this.timelineSlots.length, this.bars.length);
      if (total) {
        const pad = this._edgePad(total);
        this.lwChart.timeScale().setVisibleLogicalRange({
          from: -pad,
          to: total - 1 + pad,
        });
      } else {
        this.lwChart.timeScale().fitContent();
      }
      requestAnimationFrame(() => this._renderZones());
    }

    _renderZones() {
      if (!this.zonesEl) return;
      if (!this.lwChart || !this.timelineSlots.length) {
        this.zonesEl.innerHTML = "";
        return;
      }
      const ts = this.lwChart.timeScale();
      const plotW = this._plotWidth();
      const plotH = Math.max(0, (this.host?.clientHeight || 0) - 30);
      this.zonesEl.style.width = `${plotW}px`;
      this.zonesEl.style.height = `${plotH}px`;

      const dayBase = this._dayBaseSec();
      if (dayBase === null) {
        this.zonesEl.innerHTML = "";
        return;
      }
      const html = [];
      const xAt = (t) => ts.timeToCoordinate(t);
      const t0915 = dayBase + 9 * 3600 + 15 * 60;
      const t0930 = dayBase + 9 * 3600 + 30 * 60;
      const t1130 = dayBase + 11 * 3600 + 30 * 60;
      const t1300 = dayBase + 13 * 3600;
      const t1457 = dayBase + 14 * 3600 + 57 * 60;
      const t1500 = dayBase + 15 * 3600;

      const x0915 = xAt(t0915);
      const x0930 = xAt(t0930);
      if (finite(x0915) && finite(x0930) && x0930 > x0915) {
        const halfStep = Math.max(1.5, ((x0930 - x0915) / 15) * 0.5);
        const left = Math.max(0, x0915 - halfStep);
        const right = Math.min(plotW, x0930);
        const w = Math.max(0, right - left);
        if (w > 2) {
          html.push(`<div class="zone-band pre" style="left:${left.toFixed(1)}px;width:${w.toFixed(1)}px"></div>`);
          html.push(`<span class="zone-tag pre" style="left:${Math.max(4, left + 2).toFixed(1)}px">${w >= 46 ? "早盘竞价" : "早盘"}</span>`);
        }
      } else if (finite(x0930) && x0930 >= 0 && x0930 <= plotW) {
        html.push(`<div class="zone-line" style="left:${x0930.toFixed(1)}px"></div>`);
        html.push(`<span class="zone-tag pre" style="left:${Math.max(4, x0930 + 3).toFixed(1)}px">09:30 竞价</span>`);
      }

      const x1130 = xAt(t1130);
      const x1300 = xAt(t1300);
      if (finite(x1130) && finite(x1300)) {
        const xMid = (x1130 + x1300) / 2;
        if (xMid > 8 && xMid < plotW - 8) {
          html.push(`<div class="zone-line" style="left:${xMid.toFixed(1)}px"></div>`);
          html.push(`<span class="zone-tag mid" style="left:${xMid.toFixed(1)}px">11:30/13:00</span>`);
        }
      }

      const x1457 = xAt(t1457);
      const x1500 = xAt(t1500);
      if (finite(x1457) && finite(x1500) && x1500 >= x1457) {
        const halfStep = Math.max(1.5, ((x1500 - x1457) / 3) * 0.5);
        const left = Math.max(0, x1457 - halfStep);
        const right = Math.min(plotW, x1500 + halfStep);
        const w = Math.max(2, right - left);
        html.push(`<div class="zone-band close" style="left:${left.toFixed(1)}px;width:${w.toFixed(1)}px"></div>`);
        const rightGap = Math.max(4, plotW - right + 2);
        html.push(`<span class="zone-tag close" style="right:${rightGap.toFixed(1)}px">尾盘竞价</span>`);
      }

      if (Boolean(app.layers.volume) && this.volStats?.maxVol > 0 && plotH >= 120) {
        this._lastPlotW = plotW;
        const volTop = plotH * 0.82;
        const volH = plotH - volTop;
        const peakLbl = plotW < 340 ? `峰 ${fmtShou(this.volStats.maxVol)}` : `峰值 ${fmtShou(this.volStats.maxVol)}`;
        html.push(`<div class="vol-pane-line" style="top:${volTop.toFixed(1)}px"></div>`);
        html.push(`<span class="vol-tick" style="top:${(volTop + 2).toFixed(1)}px">${peakLbl}</span>`);
        if (volH >= 52 && plotW >= 340) {
          html.push(`<span class="vol-tick" style="top:${(volTop + volH * 0.5 - 6).toFixed(1)}px">${fmtShou(this.volStats.maxVol * 0.5)}</span>`);
        }
        const activePt = (this.hoveredTime !== null && this.barMap.get(this.hoveredTime)) || this._latestBar();
        const isHover = this.hoveredTime !== null && this.barMap.has(this.hoveredTime);
        html.push(`<div id="chart-vol-readout" class="vol-readout" style="top:${volTop.toFixed(1)}px">${this._volReadoutInner(activePt, isHover)}</div>`);
      }

      this.zonesEl.innerHTML = html.join("");
      this.volReadoutEl = this.zonesEl.querySelector("#chart-vol-readout");
    }

    _barVolRatio(pt) {
      if (!pt || !finite(pt.vol) || pt.vol <= 0 || !this.volStats?.avgVol) return null;
      return pt.vol / this.volStats.avgVol;
    }

    _volReadoutInner(pt, isHover) {
      if (!pt) return "";
      const tag = isHover ? "悬停" : ((this.stock?.chart_preview || app.data?.replay_mode) ? "回看" : "最新");
      const lotTxt = fmtShou(pt.vol);
      const amtTxt = fmtBarAmt(pt.vol, pt.p);
      const ratio = this._barVolRatio(pt);
      const dirCls = pt.up ? "up" : "down";
      const narrow = (this._lastPlotW || this.host?.clientWidth || 640) < 420;
      if (narrow) {
        const rShort = ratio !== null ? ` · <b>${ratio.toFixed(1)}x</b>` : "";
        return `${fmtTime(pt.t)} · <b class="${dirCls}">${lotTxt}</b>${amtTxt !== "--" ? ` · ${amtTxt}` : ""}${rShort}`;
      }
      const ratioHtml = ratio !== null ? ` · 均量<b>${ratio.toFixed(1)}x</b>` : "";
      return `量能 ${tag} ${fmtTime(pt.t)} · <b class="${dirCls}">${lotTxt}</b>${amtTxt !== "--" ? ` · ${amtTxt}` : ""}${ratioHtml}`;
    }

    _updateVolReadout(pt, isHover) {
      if (!this.volReadoutEl || !Boolean(app.layers.volume)) return;
      this.volReadoutEl.innerHTML = this._volReadoutInner(pt, isHover);
    }

    syncLayersVisibility() {
      this.motion.finish();
      if (!this.lwChart) {
        this._drawFallbackCanvas(null);
        return;
      }
      for (const def of LAYER_DEFS) {
        const ser = this.lwSeries[def.key];
        if (ser) ser.applyOptions({ visible: Boolean(app.layers[def.key]) });
      }
      if (this.lwSeries.preAuction) {
        const hasPre = this.bars.some((b) => {
          const hm = this._barHm(b.t);
          return hm !== null && hm < 930;
        });
        this.lwSeries.preAuction.applyOptions({ visible: Boolean(app.layers.stock) && hasPre });
      }
      const vwapOn = Boolean(app.layers.vwap);
      this.lwSeries.bandBuy?.applyOptions({ visible: vwapOn });
      this.lwSeries.bandSell?.applyOptions({ visible: vwapOn });
      this._renderZones();
    }

    _vwapBandData(stock, isPct) {
      const th = stock?.thresholds || {};
      const buyBias = th.vwap_bias_buy;
      const sellBias = th.vwap_bias_sell;
      const prevClose = finite(stock?.quote?.["昨收"]) && stock.quote["昨收"] > 0 ? stock.quote["昨收"] : null;
      const buyPts = [];
      const sellPts = [];
      for (const b of this.bars) {
        const ptVal = (bias) => {
          if (!finite(bias)) return null;
          if (isPct) {
            if (finite(b.vc)) return ((1 + b.vc / 100) * (1 + bias) - 1) * 100;
            if (finite(b.v) && prevClose) return ((b.v * (1 + bias)) / prevClose - 1) * 100;
            return null;
          }
          return finite(b.v) ? b.v * (1 + bias) : null;
        };
        const bv = ptVal(buyBias);
        const sv = ptVal(sellBias);
        if (finite(bv)) buyPts.push({ time: b.t, value: bv });
        if (finite(sv)) sellPts.push({ time: b.t, value: sv });
      }
      return { buyPts, sellPts };
    }

    update(stock) {
      this.stock = stock;
      const prevSlotCount = this.timelineSlots.length;
      this.bars = this._prepareBars(stock?.chart);
      this.barMap = new Map(this.bars.map((b) => [b.t, b]));
      this.timelineSlots = this._buildTimelineSlots();
      const posVols = this.bars.filter((b) => finite(b.vol) && b.vol > 0).map((b) => b.vol);
      this.volStats = {
        maxVol: posVols.length ? Math.max(...posVols) : 0,
        avgVol: posVols.length ? posVols.reduce((a, b) => a + b, 0) / posVols.length : 0,
      };
      const slotsChanged = prevSlotCount !== this.timelineSlots.length;

      const isPct = app.chartMode === "pct";
      const empty = this.bars.length === 0;
      if (empty) {
        this.emptyEl.textContent = app.data?.replay_mode
          ? `该标的在 ${app.data?.date || ""} 暂无本地分时记录`
          : "等待分时数据…";
      }
      this.emptyEl.classList.toggle("hidden", !empty);

      const curDay = app.data?.date || stock?.preview_date || "";
      const codeChanged = this.lastCode !== stock?.code;
      const dayChanged = this.lastDay !== curDay;
      const modeChanged = this.lastMode !== app.chartMode;
      const becameNonEmpty = !this.hadData && !empty;
      if (codeChanged || dayChanged) {
        this.hoveredTime = null;
        this._hideTooltip();
      }
      this.lastCode = stock?.code || null;
      this.lastDay = curDay;
      this.lastMode = app.chartMode;
      this.hadData = !empty;

      if (codeChanged || dayChanged || empty) {
        this._resetTouchDetailInteraction();
      } else if (this.touchDetailTime !== null) {
        const pinned = this.barMap.get(this.touchDetailTime);
        if (pinned) this._renderTouchDetail(pinned);
        else this._resetTouchDetailInteraction();
      }

      if (codeChanged || dayChanged) this.awaitingSeries = true;
      const startSeries = this.awaitingSeries && !empty;
      if (startSeries) this.awaitingSeries = false;

      const firstB = this.bars[0] || null;
      const lastB = this._latestBar();
      const th = stock?.thresholds || {};
      const chartSig = JSON.stringify([
        stock?.code, curDay, Boolean(app.data?.replay_mode), app.chartMode, app.data?.phase, stock?.chart_preview, stock?.preview_date,
        this.bars.length, this.timelineSlots.length, firstB?.t, firstB?.p,
        lastB?.t, lastB?.p, lastB?.chg, lastB?.v, lastB?.vol, lastB?.vc, lastB?.lc,
        stock?.quote?.["最新价"], stock?.quote?.["涨跌幅"], stock?.quote?.["昨收"],
        th.vwap_bias_buy, th.vwap_bias_sell,
        (stock?.signals || []).length, (stock?.preview_signals || []).length, stock?.pending?.id, stock?.position?.id,
        stock?.position?.target, stock?.position?.hang_price, stock?.position?.stop,
        stock?.position?.active_stop, stock?.position?.suggested_hang, stock?.position?.mode,
        stock?.position?.breakeven_armed, stock?.position?.overnight_notified,
        (stock?.overnight_positions || []).map((x) => `${x.id}:${x.hang_price ?? x.target}:${x.active_stop ?? x.overnight_stop}`).join(","),
      ]);
      if (!startSeries && !codeChanged && !dayChanged && !modeChanged && !becameNonEmpty && !slotsChanged && this.lastChartSig === chartSig) {
        return;
      }
      // Restore native paint before installing another symbol or a newer tick.
      this.motion.finish();
      this.lastChartSig = chartSig;

      if (this.lwChart) {
        this.lwChart.applyOptions({
          localization: {
            priceFormatter: isPct
              ? (v) => `${v > 0 ? "+" : ""}${v.toFixed(2)}%`
              : (v) => v.toFixed(2),
          },
        });
        if (this.lwSeries.stock) {
          const tone = resolveStockTone(stock, this._latestBar());
          this.lwSeries.stock.applyOptions({
            lineColor: tone.line,
            topColor: tone.top,
            bottomColor: tone.bottom,
          });
        }

        const stockK = isPct ? "chg" : "p";
        const prePts = [];
        const stockValByT = new Map();
        let firstPostBar = null;
        for (const b of this.bars) {
          const val = b[stockK];
          if (!finite(val)) continue;
          const hm = this._barHm(b.t);
          if (hm !== null && hm < 930) {
            prePts.push({ time: b.t, value: val });
          } else {
            if (!firstPostBar) firstPostBar = { time: b.t, value: val };
            stockValByT.set(b.t, val);
          }
        }
        if (prePts.length && firstPostBar) {
          prePts.push(firstPostBar);
        }
        if (this.lwSeries.preAuction) {
          this.lwSeries.preAuction.applyOptions({
            visible: Boolean(app.layers.stock) && prePts.length > 0,
            lastValueVisible: stockValByT.size === 0 && prePts.length > 0,
          });
          this.lwSeries.preAuction.setData(prePts);
        }

        for (const def of LAYER_DEFS) {
          const ser = this.lwSeries[def.key];
          if (!ser) continue;
          ser.applyOptions({ visible: Boolean(app.layers[def.key]) });
          if (def.key === "stock") {
            const stockSeriesData = this.timelineSlots.map((slot) => (
              stockValByT.has(slot) ? { time: slot, value: stockValByT.get(slot) } : { time: slot }
            ));
            ser.setData(stockSeriesData);
          } else if (def.isVol) {
            const pal = getChartPalette();
            ser.setData(
              this.bars.map((b) => ({
                time: b.t,
                value: finite(b.vol) ? b.vol : 0,
                color: b.up ? pal.volUp : pal.volDown,
              }))
            );
          } else {
            const k = isPct ? def.pctKey : def.priceKey;
            const pts = [];
            for (const b of this.bars) {
              if (finite(b[k])) pts.push({ time: b.t, value: b[k] });
            }
            ser.setData(pts);
          }
        }

        const bands = this._vwapBandData(stock, isPct);
        const vwapOn = Boolean(app.layers.vwap);
        if (this.lwSeries.bandBuy) {
          this.lwSeries.bandBuy.applyOptions({ visible: vwapOn });
          this.lwSeries.bandBuy.setData(bands.buyPts);
        }
        if (this.lwSeries.bandSell) {
          this.lwSeries.bandSell.applyOptions({ visible: vwapOn });
          this.lwSeries.bandSell.setData(bands.sellPts);
        }

        this._updateMarkers(stock);
        this._updatePriceLines(stock, isPct);
        this._syncMinBarSpacing();
        if (codeChanged || dayChanged || modeChanged || becameNonEmpty || slotsChanged) {
          this.fit();
        } else {
          requestAnimationFrame(() => this._renderZones());
        }
      } else {
        if (this.zonesEl) this.zonesEl.innerHTML = "";
        this._drawFallbackCanvas(null);
      }

      if (startSeries && this.motion.canPlay(this.bars.length)) {
        const width = this.lwChart ? this.lwChart.timeScale().width() : this.fallbackBox?.plotW;
        if (this.lwChart) {
          this.motion.playNative(this.lwChart, this.lwSeries, this.bars, width);
        } else {
          const redraw = () => this._drawFallbackCanvas(null);
          this.motion.play(this.bars.length, redraw, redraw, width);
        }
      }

      const activePt = (this.hoveredTime !== null && this.barMap.get(this.hoveredTime)) || this._latestBar();
      this._renderDock(activePt, this.hoveredTime !== null && this.barMap.has(this.hoveredTime));
    }

    _updateMarkers(stock) {
      if (!this.lwSeries.stock) return;
      if (!this.bars.length) {
        this.lwSeries.stock.setMarkers([]);
        return;
      }
      const sigList = (stock?.signals && stock.signals.length)
        ? stock.signals
        : (stock?.preview_signals || []);
      const dayBase = this._dayBaseSec();
      const markers = [];
      for (const s of sigList) {
        const hhmm = String(s.ts || "").slice(11, 16);
        let match = this.bars.find((b) => fmtTime(b.t) === hhmm);
        if (!match && dayBase !== null && /^\d{2}:\d{2}$/.test(hhmm)) {
          const targetSec = dayBase + (Number(hhmm.slice(0, 2)) * 60 + Number(hhmm.slice(3, 5))) * 60;
          const nearest = this._findBar(targetSec);
          if (nearest && Math.abs(nearest.t - targetSec) <= 180) match = nearest;
        }
        if (!match) continue;
        const buy = s.side === "BUY_T";
        const isRuleOnly = Boolean(s.rule_only || s.ai_action === "RULE_HIT");
        const labelTxt = isRuleOnly
          ? `${s.op}(规则${s.v_result ? `·${s.v_result}` : ""})`
          : `${s.op}${s.approved ? (s.ai_score ? ` ${s.ai_score}分` : "") : "(拒)"}`;
        markers.push({
          time: match.t,
          position: buy ? "belowBar" : "aboveBar",
          color: s.approved ? (buy ? "#FF4D5E" : "#00E599") : "#64748B",
          shape: buy ? "arrowUp" : "arrowDown",
          text: labelTxt,
        });
      }
      markers.sort((a, b) => a.time - b.time);
      this.lwSeries.stock.setMarkers(markers);
    }

    _updatePriceLines(stock, isPct) {
      for (const line of this.priceLines) {
        try { this.lwSeries.stock.removePriceLine(line); } catch (_) {}
      }
      this.priceLines = [];
      if (!stock || !this.bars.length) return;

      const addLine = (price, color, style, title = "", showAxisLabel = false) => {
        if (!finite(price)) return;
        this.priceLines.push(
          this.lwSeries.stock.createPriceLine({
            price,
            color,
            lineWidth: 1,
            lineStyle: style,
            axisLabelVisible: showAxisLabel,
            title,
          })
        );
      };

      const th = stock.thresholds || {};
      const q = stock.quote || {};
      const last = this._latestBar();
      const prevClose = finite(q["昨收"]) && q["昨收"] > 0 ? q["昨收"] : (last ? last.p : null);

      const ov = (!stock.pending && !stock.position && Array.isArray(stock.overnight_positions) && stock.overnight_positions.length)
        ? stock.overnight_positions[0]
        : null;
      const ovStop = ov ? (ov.overnight_stop ?? ov.stop) : null;

      // 静态参考线（昨收/零轴与已挂单/持仓/隔夜单触发价；VWAP 上下轨已升级为动态跟踪均线曲线）
      const pal = getChartPalette();
      if (isPct) {
        addLine(0, pal.prevClose, 1);
        if (prevClose) {
          const active = stock.pending || stock.position || ov;
          if (active) {
            const activeTarget = active.hang_price ?? active.target;
            const activeStop = ov ? (ov.active_stop ?? ovStop) : (active.active_stop ?? active.stop);
            const stopCol = (active.breakeven_armed || active.mode === "trailing") ? "#F59E0B" : "#10B981";
            if (active.mode !== "trailing" && finite(activeTarget)) {
              addLine(((activeTarget / prevClose) - 1) * 100, "#F43F5E", 2, "", true);
            }
            if (finite(activeStop)) {
              addLine(((activeStop / prevClose) - 1) * 100, stopCol, 2, "", true);
            }
            if (finite(active.suggested_hang)) {
              addLine(((active.suggested_hang / prevClose) - 1) * 100, "#38BDF8", 1, "", true);
            }
          }
        }
      } else {
        if (finite(q["昨收"]) && q["昨收"] > 0) addLine(q["昨收"], pal.prevClose, 1);
        if (stock.pending) {
          addLine(stock.pending.price, "#F59E0B", 0, "", true);
          addLine(stock.pending.target, "#F43F5E", 2, "", true);
          addLine(stock.pending.stop, "#10B981", 2, "", true);
        } else if (stock.position) {
          const pos = stock.position;
          const ep = pos.entry_price ?? pos.fill;
          const hangPx = pos.hang_price ?? pos.target;
          const dynStop = pos.active_stop ?? pos.stop;
          const stopCol = (pos.breakeven_armed || pos.mode === "trailing") ? "#F59E0B" : "#10B981";
          addLine(ep, "rgba(245, 158, 11, 0.75)", 0, "", true);
          if (pos.mode !== "trailing" && finite(hangPx)) addLine(hangPx, "#F43F5E", 2, "", true);
          if (finite(dynStop)) addLine(dynStop, stopCol, 2, "", true);
          if (finite(pos.suggested_hang)) addLine(pos.suggested_hang, "#38BDF8", 1, "", true);
        } else if (ov) {
          const ovHang = ov.hang_price ?? ov.target;
          const ovDynStop = ov.active_stop ?? ovStop;
          addLine(ov.fill, "#F59E0B", 0, "", true);
          if (ov.mode !== "trailing" && finite(ovHang)) addLine(ovHang, "#F43F5E", 2, "", true);
          addLine(ovDynStop, (ov.breakeven_armed || ov.mode === "trailing") ? "#F59E0B" : "#10B981", 2, "", true);
          if (finite(ov.suggested_hang)) addLine(ov.suggested_hang, "#38BDF8", 1, "", true);
        }
      }
    }

    applyTheme() {
      const pal = getChartPalette();
      if (this.lwChart) {
        this.lwChart.applyOptions({
          layout: { textColor: pal.textColor },
          grid: {
            vertLines: { color: pal.gridVert },
            horzLines: { color: pal.gridHorz },
          },
          crosshair: {
            vertLine: { color: pal.crosshair, labelBackgroundColor: pal.crosshairLabelBg },
            horzLine: { color: pal.crosshair, labelBackgroundColor: pal.crosshairLabelBg },
          },
          rightPriceScale: { borderColor: pal.border },
          timeScale: { borderColor: pal.border },
        });
        if (this.lwSeries.index) this.lwSeries.index.applyOptions({ color: pal.index });
        if (this.lwSeries.ma) this.lwSeries.ma.applyOptions({ color: pal.ma });
        if (this.lwSeries.etf) this.lwSeries.etf.applyOptions({ color: pal.etf });
        if (this.lwSeries.leader) this.lwSeries.leader.applyOptions({ color: pal.leader });
        if (this.lwSeries.vwap) this.lwSeries.vwap.applyOptions({ color: pal.vwap });
        if (this.lwSeries.bandBuy) this.lwSeries.bandBuy.applyOptions({ color: pal.bandBuy });
        if (this.lwSeries.bandSell) this.lwSeries.bandSell.applyOptions({ color: pal.bandSell });
        if (this.lwSeries.preAuction) this.lwSeries.preAuction.applyOptions({ color: pal.preAuction });
        if (this.lwSeries.stock && this.stock) {
          const tone = resolveStockTone(this.stock, this._latestBar());
          this.lwSeries.stock.applyOptions({
            lineColor: tone.line,
            topColor: tone.top,
            bottomColor: tone.bottom,
          });
        }
        if (this.lwSeries.volume && this.bars.length) {
          this.lwSeries.volume.setData(
            this.bars.map((b) => ({
              time: b.t,
              value: finite(b.vol) ? b.vol : 0,
              color: b.up ? pal.volUp : pal.volDown,
            }))
          );
        }
        if (this.stock) {
          this._updatePriceLines(this.stock, app.chartMode === "pct");
          this._renderZones();
        }
      } else if (this.fallbackCanvas) {
        this._drawFallbackCanvas(null);
      }
    }

    _bindTouchDetail() {
      const capture = { capture: true, passive: true };
      const forget = () => {
        this.detailPress = null;
        this.lastDetailTap = null;
      };
      document.addEventListener("pointerdown", (ev) => {
        if (ev.pointerType !== "touch" || !ev.isPrimary || !this.host.contains(ev.target)) {
          forget();
          return;
        }
        this.detailPress = { id: ev.pointerId, x: ev.clientX, y: ev.clientY, at: ev.timeStamp };
      }, capture);
      this.host.addEventListener("pointermove", (ev) => {
        const press = this.detailPress;
        if (press?.id === ev.pointerId && Math.hypot(ev.clientX - press.x, ev.clientY - press.y) >= 7) forget();
      }, capture);
      this.host.addEventListener("pointercancel", forget, capture);
      this.host.addEventListener("pointerup", (ev) => {
        const press = this.detailPress;
        if (press?.id !== ev.pointerId) return;
        this.detailPress = null;
        if (ev.timeStamp - press.at > 220 || Math.hypot(ev.clientX - press.x, ev.clientY - press.y) >= 7) {
          forget();
          return;
        }
        const point = this._touchBarAt(ev.clientX, ev.clientY);
        if (!point) { forget(); return; }

        const last = this.lastDetailTap;
        if (!last || ev.timeStamp - last.at > 360 || Math.hypot(ev.clientX - last.x, ev.clientY - last.y) > 22) {
          this.lastDetailTap = { x: ev.clientX, y: ev.clientY, at: ev.timeStamp };
          return;
        }
        this.lastDetailTap = null;
        if (this.touchDetailTime !== null) {
          this._closeTouchDetail();
        } else {
          this.touchDetailTime = point.t;
          this._renderTouchDetail(point);
        }
      }, capture);
    }

    _touchBarAt(clientX, clientY) {
      const rect = this.host.getBoundingClientRect();
      const x = clientX - rect.left, y = clientY - rect.top;
      if (!this.bars.length || y < 0 || x < 0) return null;
      if (this.lwChart) {
        const scale = this.lwChart.timeScale();
        if (x >= scale.width() || y >= rect.height - scale.height()) return null;
        return this.barMap.get(scale.coordinateToTime(x)) || null;
      }
      const box = this.fallbackBox;
      if (!box || x < box.padL || x > box.padL + box.plotW || y < box.padT || y > rect.height - box.padB) return null;
      return this.bars[this._fallbackBarIndex(x)] || null;
    }

    _resetTouchDetailInteraction() {
      this.detailPress = null;
      this.lastDetailTap = null;
      if (this.touchDetailTime !== null) this._closeTouchDetail();
    }

    _fallbackBarIndex(x) {
      const { padL, plotW } = this.fallbackBox;
      const ratio = Math.max(0, Math.min(1, (x - padL) / Math.max(plotW, 1)));
      return Math.round(ratio * (this.bars.length - 1));
    }

    _bindFallbackPointer() {
      const canvas = this.fallbackCanvas;
      canvas.style.touchAction = "pan-y pinch-zoom";
      let touch = null;
      const clearTouch = () => {
        clearTimeout(touch?.timer);
        touch = null;
      };
      const resetReadout = () => {
        this.hoveredTime = null;
        this._hideTooltip();
        this._renderDock(this._latestBar(), false);
        this._drawFallbackCanvas(null);
      };
      canvas.addEventListener("pointerdown", (ev) => {
        if (ev.pointerType !== "touch") return;
        clearTouch();
        if (!ev.isPrimary) return;
        touch = { id: ev.pointerId, x: ev.clientX, y: ev.clientY, tracking: false };
        touch.timer = setTimeout(() => {
          touch.tracking = true;
          this._onCanvasMove(ev);
        }, 350);
      });
      canvas.addEventListener("pointermove", (ev) => {
        if (ev.pointerType !== "touch") {
          this._onCanvasMove(ev);
          return;
        }
        if (touch?.id !== ev.pointerId) return;
        if (!touch.tracking) {
          const dx = Math.abs(ev.clientX - touch.x);
          const dy = Math.abs(ev.clientY - touch.y);
          if (Math.max(dx, dy) < 7) return;
          if (dy > dx) { clearTouch(); return; }
          clearTimeout(touch.timer);
          touch.tracking = true;
        }
        this._onCanvasMove(ev);
      });
      canvas.addEventListener("pointerup", (ev) => {
        if (touch?.id !== ev.pointerId) return;
        if (!touch.tracking) resetReadout();
        clearTouch();
      });
      canvas.addEventListener("pointercancel", () => {
        clearTouch();
        resetReadout();
      });
      canvas.addEventListener("pointerleave", (ev) => {
        if (ev.pointerType !== "touch") resetReadout();
      });
    }

    _onCanvasMove(ev) {
      if (!this.fallbackCanvas || !this.bars.length || !this.fallbackBox) return;
      this.motion.finish();
      const rect = this.fallbackCanvas.getBoundingClientRect();
      const x = ev.clientX - rect.left;
      const y = ev.clientY - rect.top;
      const idx = this._fallbackBarIndex(x);
      const pt = this.bars[idx];
      if (!pt) return;
      this.hoveredTime = pt.t;
      this._renderDock(pt, true);
      this._showTooltip(pt, x, y);
      this._drawFallbackCanvas({ x, y, idx });
    }

    _drawFallbackCanvas(hover) {
      if (!this.fallbackCanvas) return;
      const canvas = this.fallbackCanvas;
      const w = this.host.clientWidth || 640;
      const h = this.host.clientHeight || 400;
      const dpr = window.devicePixelRatio || 1;
      const backingWidth = Math.round(w * dpr);
      const backingHeight = Math.round(h * dpr);
      if (canvas.width !== backingWidth) canvas.width = backingWidth;
      if (canvas.height !== backingHeight) canvas.height = backingHeight;
      const ctx = canvas.getContext("2d");
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, w, h);

      if (!this.bars.length) return;
      const cursor = this.motion.active ? this.motion.cursor : Infinity;
      const isPct = app.chartMode === "pct";
      const padL = 12;
      const padR = 62;
      const padT = 16;
      const padB = 26;
      const plotW = Math.max(40, w - padL - padR);
      const volH = app.layers.volume ? Math.round(h * 0.16) : 0;
      const plotH = Math.max(60, h - padT - padB - volH - (volH ? 8 : 0));
      this.fallbackBox = { padL, padR, padT, padB, plotW, plotH };

      const bands = app.layers.vwap ? this._vwapBandData(this.stock, isPct) : { buyPts: [], sellPts: [] };
      const vals = [];
      for (const def of LAYER_DEFS) {
        if (def.isVol || !app.layers[def.key]) continue;
        const k = isPct ? def.pctKey : def.priceKey;
        for (const b of this.bars) {
          if (finite(b[k])) vals.push(b[k]);
        }
      }
      for (const p of bands.buyPts) vals.push(p.value);
      for (const p of bands.sellPts) vals.push(p.value);
      if (!vals.length && !volH) return;
      let minV = vals.length ? Math.min(...vals) : 0;
      let maxV = vals.length ? Math.max(...vals) : 1;
      if (maxV - minV < 1e-6) { minV -= 1; maxV += 1; }
      const margin = (maxV - minV) * 0.08;
      minV -= margin;
      maxV += margin;

      const xOf = (i) => padL + (this.bars.length === 1 ? plotW / 2 : (i / (this.bars.length - 1)) * plotW);
      const yOf = (v) => padT + ((maxV - v) / (maxV - minV)) * plotH;
      const lineInk = (color) => {
        if (!this.motion.active) return color;
        const from = xOf(this.motion.exposedCursor), to = xOf(cursor);
        if (to - from <= 0.5) return color;
        const ramp = ctx.createLinearGradient(from, 0, to, 0);
        ramp.addColorStop(0, color);
        ramp.addColorStop(1, "transparent");
        return ramp;
      };

      // 所有曲线共用真实分钟索引。参考线缺值时，末端在相邻有效点间插值。
      const traceLine = (points, indexOf, valueOf) => {
        let lastIndex = -1;
        let lastValue;
        ctx.beginPath();
        for (let i = 0; i < points.length; i++) {
          const index = indexOf(points[i], i);
          const value = valueOf(points[i]);
          if (index === undefined || !finite(value)) continue;
          if (index > cursor) {
            if (lastIndex >= 0 && cursor > lastIndex) {
              const fraction = (cursor - lastIndex) / (index - lastIndex);
              ctx.lineTo(xOf(cursor), yOf(lastValue + (value - lastValue) * fraction));
            }
            break;
          }
          if (lastIndex < 0) ctx.moveTo(xOf(index), yOf(value));
          else ctx.lineTo(xOf(index), yOf(value));
          lastIndex = index;
          lastValue = value;
        }
        ctx.stroke();
      };

      const pal = getChartPalette();
      // 网格与右轴标签
      ctx.strokeStyle = pal.gridHorz;
      ctx.fillStyle = pal.textColor;
      ctx.font = "10.5px 'SF Mono', ui-monospace, Menlo, Consolas, monospace";
      ctx.lineWidth = 1;
      for (let g = 0; vals.length && g <= 4; g++) {
        const y = padT + (g / 4) * plotH;
        const val = maxV - (g / 4) * (maxV - minV);
        ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(padL + plotW, y); ctx.stroke();
        ctx.fillText(isPct ? `${val >= 0 ? "+" : ""}${val.toFixed(2)}%` : val.toFixed(2), padL + plotW + 6, y + 3);
      }

      // 成交量柱
      if (volH > 0) {
        const maxVol = Math.max(...this.bars.map((b) => b.vol || 0), 1);
        const vTop = padT + plotH + 8;
        const bw = Math.max(1.5, plotW / Math.max(this.bars.length, 1) * 0.72);
        this.bars.forEach((b, i) => {
          const fraction = this.motion.active ? this.motion.barFraction(i) : 1;
          const bh = ((b.vol || 0) / maxVol) * volH * fraction;
          if (!bh) return;
          ctx.fillStyle = b.up ? pal.volUp : pal.volDown;
          ctx.fillRect(xOf(i) - bw / 2, vTop + volH - bh, bw, bh);
        });
      }

      // 曲线绘制：按次要参考线 -> 均线 -> 底仓主价的顺序叠加，确保主角清晰
      const stockTone = resolveStockTone(this.stock, this._latestBar());
      const drawOrder = LAYER_DEFS.filter((d) => !d.isVol && app.layers[d.key]).reverse();
      for (const def of drawOrder) {
        const k = isPct ? def.pctKey : def.priceKey;
        ctx.save();
        ctx.strokeStyle = lineInk(def.key === "stock" ? stockTone.line : layerColor(def.key));
        ctx.globalAlpha = def.primary ? 1.0 : (def.key === "leader" ? 0.85 : 0.65);
        ctx.lineWidth = def.key === "stock" ? 1.8 : (def.key === "vwap" ? 1.45 : (def.key === "leader" ? 1.2 : 1.0));
        if (def.dashed) ctx.setLineDash([4, 3]);
        traceLine(this.bars, (_, i) => i, (bar) => bar[k]);
        ctx.restore();
      }
      if (app.layers.vwap) {
        const timeToIdx = new Map(this.bars.map((b, i) => [b.t, i]));
        for (const [pts, color] of [[bands.buyPts, pal.bandBuy], [bands.sellPts, pal.bandSell]]) {
          if (!pts.length) continue;
          ctx.save();
          ctx.strokeStyle = lineInk(color);
          ctx.lineWidth = 1.0;
          ctx.setLineDash([4, 3]);
          traceLine(pts, (point) => timeToIdx.get(point.time), (point) => point.value);
          ctx.restore();
        }
      }

      // 底部时间刻度
      const step = Math.max(1, Math.floor(this.bars.length / 5));
      ctx.fillStyle = pal.textColor;
      for (let i = 0; i < this.bars.length; i += step) {
        ctx.fillText(fmtTime(this.bars[i].t), xOf(i) - 14, h - 8);
      }

      // 十字线
      if (hover) {
        const hx = xOf(hover.idx);
        ctx.save();
        ctx.strokeStyle = pal.crosshair;
        ctx.setLineDash([4, 4]);
        ctx.beginPath(); ctx.moveTo(hx, padT); ctx.lineTo(hx, padT + plotH); ctx.stroke();
        ctx.beginPath(); ctx.moveTo(padL, hover.y); ctx.lineTo(padL + plotW, hover.y); ctx.stroke();
        ctx.restore();
      }
    }

    _renderDock(pt, isHover) {
      if (!pt) {
        this.dock.innerHTML = `<span class="dock-hint">移动鼠标至分时图上，实时读取精确价位与均线偏离</span>`;
        return;
      }
      const names = anchorNamesMap(this.stock);
      const spread = finite(pt.lc) && finite(pt.chg) ? pt.lc - pt.chg : null;
      const leaderName = names.leader || "龙头";
      const ph = this._phaseMeta(pt);
      const phTag = ph ? ` <span class="chart-phase-pill ${ph.cls}">${ph.text}</span>` : "";
      const vwapTxt = finite(pt.v) ? `¥${fpx(pt.v)} (${fpct(pt.vc)})` : "--";
      const lotTxt = fmtShou(pt.vol);
      const amtTxt = fmtBarAmt(pt.vol, pt.p);
      let volLine = amtTxt !== "--" ? `${lotTxt} · ${amtTxt}` : lotTxt;
      if (this.fallbackCanvas && isHover && window.matchMedia("(hover: none)").matches) {
        const ratio = this._barVolRatio(pt);
        if (ratio !== null) volLine += ` · ${ratio.toFixed(1)}×均量`;
      }
      const items = [
        `<span class="dock-time">${isHover ? "悬停" : ((this.stock?.chart_preview || app.data?.replay_mode) ? "回看" : "最新")} ${fmtTime(pt.t, true)}${phTag}</span>`,
        `<span class="dock-item"><span class="dock-k">底仓</span><span class="dock-v ${cls(pt.chg)}">¥${fpx(pt.p)} (${fpct(pt.chg)})</span></span>`,
        `<span class="dock-item"><span class="dock-k">均线</span><span class="dock-v" style="color:var(--vwap-ink)">${vwapTxt}</span></span>`,
        `<span class="dock-item"><span class="dock-k">偏离</span><span class="dock-v ${cls(pt.dev)}">${fpct(pt.dev)}</span></span>`,
        `<span class="dock-item"><span class="dock-k">${esc(leaderName)}差</span><span class="dock-v ${cls(spread)}">${fpct(spread)}</span></span>`,
        `<span class="dock-item"><span class="dock-k">成交</span><span class="dock-v ${pt.up ? "up" : "down"}">${volLine}</span></span>`,
      ];
      this.dock.innerHTML = items.join("") + '<span class="chart-touch-hint">双击图中分钟看明细</span>';
    }

    _renderTouchDetail(pt) {
      const values = $("chart-touch-values");
      const html = this._tooltipDetailHtml(pt, fmtShou(pt.vol), fmtBarAmt(pt.vol, pt.p), this._barVolRatio(pt));
      if (this.touchDetailMarkup !== html) {
        values.innerHTML = html;
        this.touchDetailMarkup = html;
      }
      $("chart-touch-detail").hidden = false;
    }

    _closeTouchDetail() {
      this.touchDetailTime = null;
      $("chart-touch-detail").hidden = true;
    }

    _showTooltip(pt, x, y) {
      if (this.wrap.dataset.pointer === "touch" || window.innerWidth <= 640 || window.matchMedia("(hover: none)").matches) {
        this._hideTooltip();
        return;
      }
      this.tooltipPointer = { x, y };
      this.tooltip.classList.toggle("detail-tip", this.tooltipDetails);
      const lotTxt = fmtShou(pt.vol);
      const amtTxt = fmtBarAmt(pt.vol, pt.p);
      const ratio = this._barVolRatio(pt);
      const quotePrice = (price) => finite(price) ? `¥${fpxCode(price, this.stock?.code)}` : "—";
      const summary = `
        <div class="tt-head"><time>${fmtTime(pt.t)}</time><span class="tt-disclosure">按住 Shift 看明细</span></div>
        <div class="tt-compact-row"><span>底仓</span><b class="${cls(pt.chg)}">${quotePrice(pt.p)}　${fpct(pt.chg)}</b></div>
        <div class="tt-compact-row"><span>均线</span><b>${quotePrice(pt.v)}</b></div>
        <div class="tt-compact-row"><span>成交</span><b>${lotTxt}${ratio === null ? "" : ` · ${ratio.toFixed(1)}×均量`}</b></div>
        <div class="tt-compact-row"><span>金额</span><b>${amtTxt}</b></div>`;
      const markup = this.tooltipDetails ? this._tooltipDetailHtml(pt, lotTxt, amtTxt, ratio) : summary;
      if (this.tooltipMarkup !== markup) {
        this.tooltip.innerHTML = markup;
        this.tooltipMarkup = markup;
      }
      this.tooltip.classList.remove("hidden");
      const margin = 4;
      const width = this.tooltip.offsetWidth, height = this.tooltip.offsetHeight;
      const maxLeft = this.wrap.clientWidth - width - margin;
      const preferredLeft = x + 12 <= maxLeft ? x + 12 : x - width - 12;
      this.tooltip.style.left = `${Math.max(margin, Math.min(maxLeft, preferredLeft))}px`;
      this.tooltip.style.top = `${Math.max(margin, Math.min(this.wrap.clientHeight - height - margin, y - 12))}px`;
    }

    _tooltipDetailHtml(pt, lotTxt, amtTxt, ratio) {
      const names = anchorNamesMap(this.stock);
      const spread = finite(pt.lc) && finite(pt.chg) ? pt.lc - pt.chg : null;
      const stockDot = resolveStockTone(this.stock, this._latestBar()).line;
      const ph = this._phaseMeta(pt);
      const phTag = ph ? ` <span class="chart-phase-pill ${ph.cls}">${ph.text}</span>` : "";
      const vwapTxt = finite(pt.v) ? `¥${fpxCode(pt.v, this.stock?.code)} (${fpct(pt.vc)})` : "--";
      const maTxt = finite(pt.ma) ? `¥${fpxCode(pt.ma, this.stock?.code)} (${fpct(pt.mac)})` : "--";
      const amtRatioTxt = ratio !== null ? `${amtTxt} (${ratio.toFixed(1)}x)` : amtTxt;
      const pal = getChartPalette();
      return `
        <div class="tt-head">
          <span>${fmtTime(pt.t, true)}${phTag}</span>
          <span class="${cls(pt.chg)}">${fpct(pt.chg)}</span>
        </div>
        <div class="tt-grid">
          <div class="tt-row">
            <span class="tt-name"><span class="tt-dot" style="background:${stockDot}"></span>底仓价</span>
            <span class="tt-val ${cls(pt.chg)}">¥${fpxCode(pt.p, this.stock?.code)} (${fpct(pt.chg)})</span>
          </div>
          <div class="tt-row">
            <span class="tt-name"><span class="tt-dot" style="background:${pal.vwap}"></span>分时均线</span>
            <span class="tt-val" style="color:var(--vwap-ink)">${vwapTxt}</span>
          </div>
          <div class="tt-row">
            <span class="tt-name"><span class="tt-dot" style="background:${pal.ma}"></span>5分 MA20</span>
            <span class="tt-val flat">${maTxt}</span>
          </div>
          <div class="tt-row">
            <span class="tt-name"><span class="tt-dot" style="background:${pal.leader}"></span>${esc(names.leader || "龙头")}</span>
            <span class="tt-val ${cls(pt.lc)}">${fpct(pt.lc)}</span>
          </div>
          <div class="tt-row">
            <span class="tt-name"><span class="tt-dot" style="background:${pal.etf}"></span>${esc(names.etf || "行业ETF")}</span>
            <span class="tt-val ${cls(pt.ec)}">${fpct(pt.ec)}</span>
          </div>
          <div class="tt-row">
            <span class="tt-name"><span class="tt-dot" style="background:${pal.index}"></span>${esc(names.index || "大盘")}</span>
            <span class="tt-val ${cls(pt.ic)}">${fpct(pt.ic)}</span>
          </div>
        </div>
        <div class="tt-sep"></div>
        <div class="tt-meta">
          <span>分钟成交: <b class="${pt.up ? "up" : "down"}">${lotTxt}</b></span>
          <span>额/均量: <b class="${ratio !== null && ratio >= 1.8 ? "up" : ""}">${amtRatioTxt}</b></span>
          <span>偏离均线: <b class="${cls(pt.dev)}">${fpct(pt.dev)}</b></span>
          <span>龙头差价: <b class="${cls(spread)}">${fpct(spread)}</b></span>
          <span>1m RSI: <b>${finite(pt.rsi) ? Math.round(pt.rsi) : "--"}</b></span>
          <span>龙头量比: <b>${finite(pt.lvr) ? `${pt.lvr.toFixed(1)}x` : "--"}</b></span>
          <span>底仓回落: <b class="${cls(pt.pb)}">${fpct(pt.pb)}</b></span>
          <span>龙头回落: <b class="${cls(pt.lpb)}">${fpct(pt.lpb)}</b></span>
          <span>3分涨速: <b class="${cls(pt.s3)}">${fpct(pt.s3)}</b></span>
          <span>ETF3分速: <b class="${cls(pt.es3)}">${fpct(pt.es3)}</b></span>
        </div>
      `;
    }

    _hideTooltip() {
      this.tooltipPointer = null;
      this.tooltip.classList.add("hidden");
    }
  }

  let chartCtrl = null;

  /* -------------------- 辅助选择与渲染函数 -------------------- */

  function currentStock() {
    const list = app.data?.stocks || [];
    if (!list.length) return null;
    return list.find((s) => s.code === app.selectedCode) || list[0];
  }

  function isOffMarketMode(data) {
    if (data?.trading_day === false) return true;
    const ph = data?.phase;
    return Boolean(ph && ph !== "盘中");
  }

  function offMarketLabel(data) {
    const ph = data?.phase;
    if (ph === "已收盘") return "已收盘";
    if (ph === "午休") return "午休";
    if (ph === "未开盘" || ph === "集合竞价") return "待开盘";
    return "休市";
  }

  function offMarketNotice(data, stock) {
    const ph = data?.phase;
    const d = stock?.preview_date ? ` ${stock.preview_date}` : "";
    if (ph === "午休") return "当前午间休市（11:30–13:00），自动做T信号暂停，13:00 开盘后自动恢复。";
    if (ph === "已收盘") {
      const hasChart = Array.isArray(stock?.chart) && stock.chart.length > 0;
      if (stock?.chart_preview) {
        return `今日已收盘，今日分时尚未就绪，暂显示${d || "上一交易日"}回看分时；自动做T信号生成已暂停。`;
      }
      if (hasChart && stock.chart.length >= 200) {
        return `今日已收盘，展示 ${data?.date || "今日"} 完整分时；自动做T信号生成已暂停。`;
      }
      if (hasChart) {
        return `今日已收盘，今日分时仍在补齐（当前 ${stock.chart.length} 点），请稍后刷新；自动做T信号生成已暂停。`;
      }
      return "今日已收盘，今日分时数据暂未就绪，请稍后刷新；自动做T信号生成已暂停。";
    }
    if (ph === "集合竞价") {
      return stock?.chart_preview
        ? `当前早盘集合竞价（09:15–09:30），暂显示${d || "上一交易日"}回看分时，收到盘口竞价后立即切换今日走势；09:30 开盘激活自动做T。`
        : "当前早盘集合竞价（09:15–09:30），实时呈现虚拟撮合竞价线；09:30 开盘后自动激活做T信号监测。";
    }
    if (ph === "未开盘") return `当前${ph}，展示${d || "上一交易日"}回看分时；09:15 集合竞价启动行情采样，09:30 激活监测。`;
    return `当前休市${d ? ` · 展示${d} 历史回看分时` : ""}（非实时交易时段，自动做T信号生成已暂停）。`;
  }

  function stateBadgeMeta(s) {
    if (app.data?.replay_mode) {
      if ((s.t_count || 0) > 0) return { cls: "st-done", text: `做T ${s.t_count}笔` };
      if ((s.signal_count || 0) > 0) return { cls: "st-pending", text: `${s.signal_count}信号` };
      if (!(s.chart || []).length) return { cls: "st-done st-off", text: "无分时" };
      return { cls: "st-idle", text: "收盘" };
    }
    if (s.calibrating) return { cls: "st-calib", text: "校准中" };
    if (s.stale) {
      if (isOffMarketMode(app.data)) return { cls: "st-done st-off", text: offMarketLabel(app.data) };
      return { cls: "st-stale", text: "过期" };
    }
    if (s.ai_busy) return { cls: "st-pending", text: "审核中" };
    if (s.state === "PENDING") return { cls: "st-pending", text: "待确认" };
    if (s.state === "IN_POSITION") return { cls: "st-pos", text: "持仓" };
    if (s.state === "DONE_TODAY") return { cls: "st-done", text: "收工" };
    return { cls: "st-idle", text: "空闲" };
  }

  function buildSparklineSvg(stock, chg) {
    const pts = Array.isArray(stock?.chart) ? stock.chart : [];
    const vals = [];
    for (let i = 0; i < pts.length; i++) {
      const p = pts[i]?.p;
      if (finite(p) && p > 0) vals.push(p);
    }
    if (vals.length < 2) return "";
    const step = Math.max(1, Math.floor(vals.length / 26));
    const sampled = [];
    for (let i = 0; i < vals.length; i += step) sampled.push(vals[i]);
    if (sampled[sampled.length - 1] !== vals[vals.length - 1]) sampled.push(vals[vals.length - 1]);
    let minV = Infinity, maxV = -Infinity;
    for (const v of sampled) {
      if (v < minV) minV = v;
      if (v > maxV) maxV = v;
    }
    const prev = stock?.quote?.["昨收"];
    if (finite(prev) && prev > 0) {
      minV = Math.min(minV, prev);
      maxV = Math.max(maxV, prev);
    }
    const span = Math.max(maxV - minV, minV * 0.002 || 0.01);
    const w = 48, h = 20, pad = 2;
    const xAt = (i) => (i / (sampled.length - 1)) * w;
    const yAt = (v) => pad + (1 - (v - minV) / span) * (h - pad * 2);
    const coords = sampled.map((v, i) => `${xAt(i).toFixed(1)},${yAt(v).toFixed(1)}`);
    const linePath = `M${coords.join(" L")}`;
    const areaPath = `${linePath} L${w},${h} L0,${h} Z`;
    const toneCls = finite(chg) && chg < -1e-6 ? "down" : "up";
    const gid = `sp_${String(stock.code || "s").replace(/[^a-zA-Z0-9]/g, "")}`;
    const baseLine = finite(prev) && prev > 0
      ? `<line class="sp-base" x1="0" y1="${yAt(prev).toFixed(1)}" x2="${w}" y2="${yAt(prev).toFixed(1)}" />`
      : "";
    return `<svg class="st-spark ${toneCls}" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none" aria-hidden="true"><defs><linearGradient id="${gid}" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="currentColor" stop-opacity="0.28"/><stop offset="100%" stop-color="currentColor" stop-opacity="0.02"/></linearGradient></defs>${baseLine}<path class="sp-area" d="${areaPath}" fill="url(#${gid})"/><path class="sp-line" d="${linePath}" /></svg>`;
  }

  function renderTopbar(data) {
    const sseDot = $("sse-dot");
    sseDot.classList.toggle("offline", !app.sseConnected);

    const phaseEl = $("sys-phase");
    phaseEl.textContent = data.phase || "--";
    phaseEl.classList.toggle("live", data.phase === "盘中");
    phaseEl.classList.toggle("replay", Boolean(data.replay_mode));

    const anyCalib = (data.stocks || []).some((s) => s.calibrating);
    $("sys-calib").classList.toggle("hidden", !anyCalib);

    const h = data.ai_health || {};
    const shadow = data.live_ai || {};
    const shToday = shadow.today || {};
    const qd = finite(shadow.queue_depth) ? shadow.queue_depth : 0;
    const avgMs = finite(shToday.avg_ms) ? `${Math.round(shToday.avg_ms)}ms` : (finite(h.last_ms) ? `${h.last_ms}ms` : "--");
    const chans = (data.channels || []).length;
    $("push-count-badge").textContent = String(chans);

    const rules = data.rules || {};
    const wins = Array.isArray(rules.windows) ? rules.windows.join(" / ") : "--";
    const sched = data.ai_schedule || {};
    const schedText = sched.active
      ? `AI 运行中 (${sched.start || "09:15"}-${sched.end || "15:30"})`
      : (sched.reason || `仅 ${sched.start || "09:15"}-${sched.end || "15:30"} 开盘日跑 AI`);
    const br = shadow.breaker || {};
    const warnDot = $("settings-warn-dot");
    const failoverRec = data.ai_cfg?.ai_failover_last;
    if (warnDot) warnDot.classList.toggle("hidden", !(br.tripped || h.available === false || !!failoverRec));
    const shadowChip = br.tripped
      ? `<span class="meta-chip fault-chip">影子熔断 ${Math.ceil(br.remaining_sec || 0)}s</span>`
      : `<span class="meta-chip">影子队列 ${qd} · ${avgMs}${shadow.model ? ` · ${esc(shadow.model)}` : ""}</span>`;
    const metaHtml = [
      `<span class="meta-chip ${sched.active ? "sched-on" : "sched-off"}">${esc(schedText)}</span>`,
      `<span class="meta-chip">更新 ${esc(data.date || "--")} ${esc(data.updated || "")}</span>`,
      `<span class="meta-chip">规则AI ${h.calls ?? 0}/${h.max_calls ?? 20}</span>`,
      shadowChip,
      `<span class="meta-chip">黄金时段 ${esc(wins)} · ${rules.overnight_hold_enabled !== false ? `${esc(rules.force_close_at || "14:52")} 幸存跨日护栏` : `强平 ${esc(rules.force_close_at || "--")}`}</span>`,
    ].join("");
    setHtmlIfChanged("sys-meta", $("sys-meta"), metaHtml, metaHtml);

    const active = currentStock();
    if ($("watch-count")) $("watch-count").textContent = String((data.stocks || []).length);
    const tabsHtml = (data.stocks || []).map((s) => {
      const q = s.quote || {};
      const chg = q["涨跌幅"];
      const tone = finite(chg) && chg < -1e-6 ? "down" : (finite(chg) ? "up" : "flat");
      const badge = stateBadgeMeta(s);
      const fireTag = (s.fired || []).length ? ` · 触发:${s.fired[0]}` : "";
      const spark = buildSparklineSvg(s, chg);
      return `
        <button type="button" class="stock-tab" data-code="${esc(s.code)}" data-tone="${tone}"
            title="${esc(s.name + " · " + s.code)}">
          <span class="st-main">
            <span class="st-name-col">
              <span class="st-name">${esc(s.name)}</span>
              <span class="st-sub-row">
                <span class="st-code">${esc(s.code)}</span>
                <span class="st-badge ${badge.cls}">${esc(badge.text + fireTag)}</span>
              </span>
            </span>
            ${spark}
            <span class="st-price-col">
              <span class="st-price">${q["最新价"] > 0 ? fpxCode(q["最新价"], s.code) : "--"}</span>
              <span class="st-chg ${cls(chg)}">${fpct(chg)}</span>
            </span>
          </span>
        </button>
      `;
    }).join("");
    const tabs = $("tabs");
    const oldActive = tabs.querySelector(".active")?.dataset.code;
    const focusedCode = tabs.contains(document.activeElement) ? document.activeElement.dataset.code : null;
    setHtmlIfChanged("tabs", tabs, tabsHtml, tabsHtml);
    for (const button of tabs.children) {
      const selected = button.dataset.code === active?.code;
      button.classList.toggle("active", selected);
      if (button.getAttribute("aria-pressed") !== String(selected)) button.setAttribute("aria-pressed", String(selected));
    }
    if (focusedCode && !tabs.contains(document.activeElement)) {
      Array.from(tabs.children).find((btn) => btn.dataset.code === focusedCode)?.focus({ preventScroll: true });
    }
    if (active && oldActive !== active.code && tabs.scrollWidth > tabs.clientWidth) {
      const activeBtn = tabs.querySelector(".active");
      if (activeBtn && typeof activeBtn.scrollIntoView === "function") {
        const reduced = Boolean(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
        activeBtn.scrollIntoView({ behavior: oldActive && !reduced ? "smooth" : "auto", inline: "center", block: "nearest" });
      }
    }
  }

  function renderBanner(stock) {
    const el = $("alert-banner");
    const msgs = [];
    const actions = [];
    const details = [];
    let detailTitle = "";
    let hasDanger = false;
    let hasWarn = false;
    let hasInfo = false;

    if (app.actionNotice && Date.now() - app.actionNotice.ts < 8000) {
      if (app.actionNotice.level === "danger") hasDanger = true;
      else if (app.actionNotice.level === "warn") hasWarn = true;
      else hasInfo = true;
      msgs.push(app.actionNotice.text);
      actions.push(`<button type="button" class="hud-btn-mini" data-action="dismiss-notice">知道了</button>`);
    }

    const liveRef = app.liveData || app.data;
    const br = liveRef?.live_ai?.breaker || {};
    if (br.tripped) {
      hasDanger = true;
      msgs.push(`影子 AI 已退避熔断（${br.reason || "接口异常"}，冷却剩 ${Math.ceil(br.remaining_sec || 0)}s）`);
      actions.push(`<button type="button" class="hud-btn-mini" data-action="reset-breaker">重置熔断</button>`);
      actions.push(`<button type="button" class="hud-btn-mini" data-action="open-ai-settings">切换模型</button>`);
    }
    const fo = liveRef?.ai_cfg?.ai_failover_last;
    if (fo) {
      const fn = fo.notify || {};
      const foState = String(fn.state || "pending");
      const fromModel = fo.from_live_model || fo.from_model || "--";
      const channelLabel = fo.channel === "formal" ? "正式裁判" : "实时影子";
      let noticeText = "告警待发送";
      if (foState === "delivered") noticeText = `告警已送达${fn.sent_at ? `（${String(fn.sent_at).slice(11, 16)}）` : ""}`;
      else if (foState === "in_app_only") noticeText = "未配置外部推送，已在页面提示";
      else if (foState === "failed") {
        noticeText = `告警发送失败${fn.attempts ? `（第 ${fn.attempts} 次）` : ""}`;
        if (fn.last_error) noticeText += `：${String(fn.last_error).slice(0, 80)}`;
      } else noticeText = "告警发送中";
      if (foState === "failed") hasDanger = true;
      else hasWarn = true;
      detailTitle = `${channelLabel}模型已自动切换 · ${noticeText.split("：")[0]}`;
      details.push(`${fromModel} → ${fo.to_model || "--"}（${fo.reason || "限流/熔断"}）· ${noticeText}`);
      actions.push(`<button type="button" class="hud-btn-mini" data-action="open-ai-settings">查看设置</button>`);
      if (foState !== "delivered" && foState !== "in_app_only") {
        actions.push(`<button type="button" class="hud-btn-mini" data-action="retry-ai-notice">重试告警</button>`);
      }
    }

    const overnight = (stock.overnight_positions || []).length;
    if (overnight > 0) {
      hasWarn = true;
      const ovEnabled = app.data?.rules?.overnight_hold_enabled !== false;
      const ovSlAt = app.data?.rules?.overnight_sl_start_at || "09:40";
      msgs.push(
        ovEnabled
          ? `跨日接回盯盘中：${stock.name} 有 ${overnight} 笔隔夜单（止盈全天有效，${ovSlAt} 后启用宽止损护栏）。`
          : `${stock.name} 有 ${overnight} 笔跨日未平做 T 单，请在「信号与持仓」核对。`
      );
    }

    if (app.data?.replay_mode) {
      hasInfo = true;
      msgs.push(`当前处于历史回看模式（只读）：${app.data.date || ""}${app.data.replay_weekday ? ` (${app.data.replay_weekday})` : ""}。`);
    }
    if (stock.calibrating) {
      hasInfo = true;
      msgs.push("正在为当前自选股同步并执行滚动防偷看历史校准，完成前暂不触发实盘信号。");
    }
    if (stock.stale) {
      if (isOffMarketMode(app.data)) {
        if (!detailTitle) detailTitle = `${offMarketLabel(app.data)} · 自动信号暂停`;
        details.push(offMarketNotice(app.data, stock));
      } else {
        hasDanger = true;
        msgs.push("分时行情已过期，自动信号已暂停。");
      }
    }
    if ((stock.fired || []).length) {
      hasDanger = true;
      msgs.push(`${stock.fired.join(" / ")} 已触发，请查看正式审核结果。`);
    }
    if (stock.pending) {
      hasInfo = true;
      msgs.push(`待确认信号【${stock.pending.op} @ ¥${fpx(stock.pending.price)}】，请在 3 分钟有效期内确认或放弃。`);
    }
    if (stock.pending || overnight || (stock.fired || []).length) {
      actions.push('<button type="button" class="hud-btn-mini" data-view-link="execution">查看信号与持仓</button>');
    }
    const attentionCount = msgs.length + (fo ? 1 : 0);
    const count = $("notice-count");
    if (count) {
      count.textContent = String(attentionCount);
      count.classList.toggle("hidden", attentionCount === 0);
    }
    const level = hasDanger ? "danger" : (hasWarn ? "warn" : (hasInfo ? "info" : "info offmarket"));
    const noticeList = msgs.map((m) => `<p class="notice-line">${esc(m)}</p>`).join("");
    const detailBody = details.map((m) => `<p>${esc(m)}</p>`).join("");
    const actionBar = actions.length ? `<div class="banner-actions">${actions.join("")}</div>` : "";
    const statusDetails = details.length ? `<div class="notice-detail">
      <strong>${esc(detailTitle)}</strong><div class="notice-detail-body">${detailBody}</div>
    </div>` : "";
    const html = `<div class="notice-copy">${noticeList}${statusDetails || (!msgs.length ? "暂无运行提醒" : "")}</div>${actionBar}`;
    el.className = `alert-banner ${level}`;
    setHtmlIfChanged("banner", el, html, html);
  }

  function renderKpiRibbon(stock) {
    const q = stock.quote || {};
    const r = stock.row || {};
    const th = stock.thresholds || {};
    const latest = (stock.chart || []).length ? stock.chart[stock.chart.length - 1] : null;
    const chg = q["涨跌幅"];
    const dev = finite(r.dev) ? r.dev : (latest && finite(latest.dev) ? latest.dev / 100 : null);
    const chgDec = finite(r.chg) ? r.chg : (latest && finite(latest.chg) ? latest.chg / 100 : null);
    const lChgDec = finite(r.l_chg) ? r.l_chg : (latest && finite(latest.lc) ? latest.lc / 100 : null);
    const spread = finite(lChgDec) && finite(chgDec) ? lChgDec - chgDec : null;
    const pullback = finite(r.pullback) ? r.pullback : (latest && finite(latest.pb) ? latest.pb / 100 : null);
    const speed3 = finite(r.speed3) ? r.speed3 : (latest && finite(latest.s3) ? latest.s3 / 100 : null);
    const rsiVal = finite(r.rsi) ? r.rsi : (latest ? latest.rsi : null);
    const vwapPx = finite(r.vwap) ? r.vwap : (latest ? latest.v : null);
    const spreadNeed = th.leader_spread_trigger;
    const bs = resolveBidSupport(stock);

    // 买盘比例
    const book = q["五档"] || {};
    const bidSum = (book["买"] || []).slice(0, 3).reduce((acc, row) => acc + (parseFloat(row[1]) || 0), 0);
    const askSum = (book["卖"] || []).slice(0, 3).reduce((acc, row) => acc + (parseFloat(row[1]) || 0), 0);
    const ratio = askSum > 0 ? bidSum / askSum : null;

    const tiles = [
      {
        label: "均价偏离",
        val: fpct(dev, true),
        valCls: cls(dev),
        sub: `买<=${fpct(th.vwap_bias_buy, true, 1)} | 卖>=${fpct(th.vwap_bias_sell, true, 1)}`,
        glow: finite(dev) && ((finite(th.vwap_bias_buy) && dev <= th.vwap_bias_buy) || (finite(th.vwap_bias_sell) && dev >= th.vwap_bias_sell)) ? "alert" : "",
      },
      {
        label: "龙头与底仓涨幅差",
        val: fpct(spread, true),
        valCls: cls(spread),
        sub: `滞涨线 >=${fpct(spreadNeed, true, 1)} · 龙头${fpct(lChgDec, true, 1)}`,
        glow: finite(spread) && finite(spreadNeed) && spread >= spreadNeed ? "alert" : "",
      },
      {
        label: "日内回落 / 1 分钟 RSI",
        val: `${fpct(pullback, true)} / ${finite(rsiVal) ? Math.round(rsiVal) : "--"}`,
        valCls: cls(pullback),
        sub: `3分涨速 ${fpct(speed3, true)} · RSI超卖<${th.rsi_oversold ?? "--"}`,
      },
      {
        label: "今开 / 昨收",
        val: `¥${fpxCode(q["今开"], stock.code)}`,
        valCls: finite(q["今开"]) && finite(q["昨收"]) ? cls(q["今开"] - q["昨收"]) : "flat",
        sub: `昨收 ¥${fpxCode(q["昨收"], stock.code)} · 涨停 ${fpxCode(q["涨停价"], stock.code)}`,
      },
      {
        label: "最高 / 最低 / 振幅",
        val: `${fpxCode(q["最高"], stock.code)} / ${fpxCode(q["最低"], stock.code)}`,
        valCls: "flat",
        sub: `振幅 ${finite(q["振幅"]) ? `${q["振幅"].toFixed(2)}%` : "--"} · 均价 ¥${fpxCode(vwapPx, stock.code)}`,
      },
      {
        label: "成交额 / 换手 / 量比",
        val: fmtAmtWan(q["成交额_万"]),
        valCls: "flat",
        sub: `换手 ${finite(q["换手率"]) ? `${q["换手率"].toFixed(2)}%` : "--"} · 盘口量比 ${finite(q["量比"]) ? q["量比"].toFixed(2) : "--"}`,
      },
      {
        label: "五档买1~3托单",
        val: bs === null || bs === undefined ? "无快照" : (bs ? "托单成立" : "卖盘压顶"),
        valCls: bs ? "up" : (bs === false ? "down" : "flat"),
        sub: ratio !== null ? `买/卖量比 ${ratio.toFixed(2)}x (>=1.00)` : "等待盘口五档",
        glow: bs ? "up-glow" : "",
      },
    ];

    const isReplay = Boolean(app.data?.replay_mode);
    const livePx = q["最新价"];
    const prevPx = app.lastPrices[stock.code];
    let priceFlash = "";
    if (!isReplay && finite(livePx) && finite(prevPx) && livePx !== prevPx) {
      priceFlash = livePx > prevPx ? "tick-flash-up" : "tick-flash-down";
    }
    if (!isReplay && finite(livePx)) app.lastPrices[stock.code] = livePx;

    const symbol = String(stock.code);
    const code = symbol.match(/\d{6}/)?.[0] || symbol;
    const prefix = symbol.match(/^(sh|sz|bj)|\.(sh|sz|bj|ss)$/i)?.[0].replace(".", "").toUpperCase();
    const market = prefix === "SS" ? "SH" : (prefix || (/^[569]/.test(code) ? "SH" : /^[0123]/.test(code) ? "SZ" : "BJ"));
    const stamp = String(q["时间"] || "").match(/^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})/);
    const usePreview = !isReplay && !(livePx > 0) && stock.chart_preview && latest?.p > 0;
    const displayPx = usePreview ? latest.p : livePx;
    const displayChg = usePreview ? latest.chg : chg;
    const changePx = !usePreview && finite(q["涨跌额"]) && livePx > 0 ? q["涨跌额"] : null;
    let quoteStamp = "等待报价";
    if (isReplay) quoteStamp = `历史收盘 ${app.data?.date || ""}${latest ? ` ${fmtTime(latest.t)}` : ""}`.trim();
    else if (usePreview) quoteStamp = `分时回看 ${stock.preview_date || ""} ${fmtTime(latest.t)}`;
    else if (stamp) quoteStamp = `报价 ${stamp[1]}-${stamp[2]}-${stamp[3]} ${stamp[4]}:${stamp[5]}:${stamp[6]}`;
    else if (livePx > 0) quoteStamp = "报价时间未提供";
    const glance = [
      ["今开", fpxCode(q["今开"], stock.code)], ["最高", fpxCode(q["最高"], stock.code)],
      ["最低", fpxCode(q["最低"], stock.code)], ["成交额", fmtAmtWan(q["成交额_万"])],
    ];
    const hiPx = q["最高"], loPx = q["最低"];
    const hasRange = finite(hiPx) && finite(loPx) && finite(displayPx) && hiPx > loPx && displayPx > 0;
    const rangePct = hasRange ? Math.max(0, Math.min(100, ((displayPx - loPx) / (hiPx - loPx)) * 100)) : null;
    const quoteTone = displayPx > 0 ? (finite(displayChg) && displayChg < -1e-6 ? "down" : "up") : "flat";
    const instEl = document.querySelector(".instrument");
    if (instEl) instEl.dataset.tone = quoteTone;
    const rangeMeterHtml = rangePct !== null ? `
      <div class="quote-range-meter" title="日内价格所处区间位置">
        <span class="qrm-edge">${fpxCode(loPx, stock.code)}</span>
        <span class="qrm-track"><span class="qrm-fill ${quoteTone}" style="width:${rangePct.toFixed(1)}%"></span><i class="qrm-dot ${quoteTone}" style="left:${rangePct.toFixed(1)}%"></i></span>
        <span class="qrm-edge">${fpxCode(hiPx, stock.code)}</span>
      </div>` : "";
    const headingHtml = `
      <div class="quote-topline">
        <div class="quote-security">
          <h1>${esc(stock.name)}</h1>
          <div class="quote-trade ${displayPx > 0 ? cls(displayChg) : "flat"}">
            <span class="quote-price ${priceFlash}" aria-label="${isReplay ? "历史收盘价" : (usePreview ? "回看末价" : "最新价")}">${displayPx > 0 ? fpxCode(displayPx, stock.code) : "—"}</span>
            <span class="quote-change ${quoteTone}">${changePx === null ? "" : `<span>${changePx > 0 ? "+" : ""}${fpxCode(changePx, stock.code)}</span>`}
              <b>${displayPx > 0 ? fpct(displayChg) : "--"}</b></span>
          </div>
        </div>
        <div class="quote-telemetry">
          <dl class="quote-glance">${glance.map(([label, value]) => `<div><dt>${label}</dt><dd>${value}</dd></div>`).join("")}</dl>
          ${rangeMeterHtml}
        </div>
      </div>
      <div class="quote-meta">
        <span class="quote-symbol"><span class="quote-exchange">${esc(market)}</span> ${esc(code)}</span>
        <span class="quote-stamp">${esc(quoteStamp)}</span>
      </div>`;
    const headingChanged = app.domSigs["quote-heading"] !== headingHtml;
    const prevRangePct = finite(app.lastRangePct) ? app.lastRangePct : null;
    setHtmlIfChanged("quote-heading", $("quote-heading"), headingHtml, headingHtml);
    if (headingChanged && rangePct !== null && prevRangePct !== null && Math.abs(prevRangePct - rangePct) > 0.5) {
      const reduced = Boolean(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
      if (!reduced) {
        const qFill = $("quote-heading")?.querySelector(".qrm-fill");
        const qDot = $("quote-heading")?.querySelector(".qrm-dot");
        if (qFill && qDot) {
          qFill.style.transition = "none";
          qDot.style.transition = "none";
          qFill.style.width = `${prevRangePct.toFixed(1)}%`;
          qDot.style.left = `${prevRangePct.toFixed(1)}%`;
          void qFill.offsetWidth;
          qFill.style.transition = "";
          qDot.style.transition = "";
          requestAnimationFrame(() => {
            qFill.style.width = `${rangePct.toFixed(1)}%`;
            qDot.style.left = `${rangePct.toFixed(1)}%`;
          });
        }
      }
    }
    if (rangePct !== null) app.lastRangePct = rangePct;

    const kpiHtml = tiles.map((t) => `
      <div class="kpi-tile ${t.glow || ""}">
        <div class="kpi-label">${esc(t.label)}</div>
        <div class="kpi-val ${t.valCls}">${esc(t.val)}</div>
        <div class="kpi-sub">${esc(t.sub)}</div>
      </div>
    `).join("");
    setHtmlIfChanged("kpi-ribbon", $("kpi-ribbon"), `${stock.code}|${kpiHtml}`, kpiHtml);
  }

  function renderChartChrome(stock) {
    const r = stock.row || {};
    const th = stock.thresholds || {};
    const latest = (stock.chart || []).length ? stock.chart[stock.chart.length - 1] : null;
    const names = anchorNamesMap(stock);
    const realPrices = anchorRealPriceMap(stock);

    const vwapPx = finite(r.vwap) ? r.vwap : (latest ? latest.v : null);
    const buyPx = finite(vwapPx) && finite(th.vwap_bias_buy) ? vwapPx * (1 + th.vwap_bias_buy) : null;
    const sellPx = finite(vwapPx) && finite(th.vwap_bias_sell) ? vwapPx * (1 + th.vwap_bias_sell) : null;
    const previewTag = stock.chart_preview
      ? `<span class="band-pill band-preview">回看 ${esc(stock.preview_date || "最近交易日")}</span>`
      : "";
    const bandsHtml = [
      previewTag,
      `<span class="band-pill buy">买点下轨 ${fpct(th.vwap_bias_buy, true, 1)}${buyPx ? ` ≈ ¥${fpx(buyPx)}` : ""}</span>`,
      `<span class="band-pill sell">卖点上轨 ${fpct(th.vwap_bias_sell, true, 1)}${sellPx ? ` ≈ ¥${fpx(sellPx)}` : ""}</span>`,
    ].join("");
    setHtmlIfChanged("band-tags", $("band-tags"), bandsHtml, bandsHtml);

    // 更新模式按钮状态
    const modeSwitch = $("chart-mode-switch");
    modeSwitch.querySelectorAll(".seg-btn").forEach((btn) => {
      const selected = btn.dataset.mode === app.chartMode;
      btn.classList.toggle("active", selected);
      btn.setAttribute("aria-pressed", String(selected));
    });
    syncLiquidIndicator(modeSwitch);

    // 更新交互式图层切换条 + 每条线最新数值与涨幅%
    const stockTone = resolveStockTone(stock, latest);
    const layersHtml = LAYER_DEFS.map((def) => {
      const on = Boolean(app.layers[def.key]);
      const name = def.anchorKey && names[def.anchorKey] ? `${def.label} · ${names[def.anchorKey]}` : def.label;
      let valStr = "--";
      let tip = "点击显示/隐藏该曲线";
      if (latest) {
        if (def.isVol) {
          valStr = fmtShou(latest.vol);
        } else if (app.chartMode === "pct") {
          valStr = fpct(latest[def.pctKey]);
        } else {
          const pStr = finite(latest[def.pctKey]) ? `(${fpct(latest[def.pctKey])})` : "";
          if (def.anchorKey) {
            const realPx = realPrices[def.anchorKey];
            if (finite(realPx)) {
              valStr = `¥${fpx(realPx)}${pStr}`;
              tip = "曲线按底仓昨收折算叠图；数字为该标的真实最新价";
            } else {
              valStr = `折算¥${fpx(latest[def.priceKey])}${pStr}`;
              tip = "按底仓昨收同幅折算价；点击显示/隐藏该曲线";
            }
          } else {
            const pxStr = `¥${fpx(latest[def.priceKey])}`;
            valStr = def.key === "ma" ? pxStr : `${pxStr}${pStr}`;
          }
        }
      }
      const swatchColor = def.key === "stock" ? stockTone.line : layerColor(def.key);
      return `
        <button type="button" class="layer-chip ${on ? "" : "off"}" data-layer="${def.key}" title="${esc(tip)}" aria-pressed="${on}">
          <span class="layer-swatch ${def.primary ? "primary" : ""} ${def.dashed ? "dashed" : ""}" style="background:${swatchColor};border-color:${swatchColor}"></span>
          <span>${esc(name)}</span>
          <span class="layer-val">${esc(valStr)}</span>
        </button>
      `;
    }).join("");
    setHtmlIfChanged("chart-layers", $("chart-layers"), `${currentTheme()}|${stock.code}|${app.chartMode}|${layersHtml}`, layersHtml);
  }

  function renderOrderBook(stock) {
    const q = stock.quote || {};
    const book = q["五档"] || {};
    const bs = resolveBidSupport(stock);
    const tag = $("book-support-tag");
    if (bs === true) {
      tag.textContent = "买盘占优";
      tag.style.color = "var(--up)";
    } else if (bs === false) {
      tag.textContent = "卖压较重";
      tag.style.color = "var(--down)";
    } else {
      tag.textContent = "无五档";
      tag.style.color = "var(--text-mute)";
    }

    const asks = (book["卖"] || []).slice(0, 5).map(([p, v], i) => ({
      lvl: `卖${i + 1}`, px: parseFloat(p), vol: parseFloat(v),
    }));
    const bids = (book["买"] || []).slice(0, 5).map(([p, v], i) => ({
      lvl: `买${i + 1}`, px: parseFloat(p), vol: parseFloat(v),
    }));

    const hasBook = asks.some((x) => x.vol > 0) || bids.some((x) => x.vol > 0);
    const bookEl = $("orderbook-body");
    if (!hasBook) {
      const msg = app.data?.replay_mode
        ? "历史回看模式不保存逐秒五档快照，可结合上方分时量能、关联行情与当日信号复盘"
        : "盘口五档暂无实时快照（盘前或数据源未推送）";
      const emptyBook = `<div class="hud-sub" style="padding:18px 0;text-align:center;">${msg}</div>`;
      setHtmlIfChanged("orderbook", bookEl, `${stock.code}|empty|${app.data?.replay_mode ? 1 : 0}`, emptyBook);
      return;
    }

    const maxVol = Math.max(1, ...asks.map((x) => x.vol || 0), ...bids.map((x) => x.vol || 0));
    const ask1 = asks[0]?.px;
    const bid1 = bids[0]?.px;
    const spread = finite(ask1) && finite(bid1) ? ask1 - bid1 : null;

    const bid3 = bids.slice(0, 3).reduce((a, b) => a + (b.vol || 0), 0);
    const ask3 = asks.slice(0, 3).reduce((a, b) => a + (b.vol || 0), 0);
    const bidPct = bid3 + ask3 > 0 ? Math.round((bid3 / (bid3 + ask3)) * 100) : 50;

    const outer = parseFloat(q["外盘_手"]) || 0;
    const inner = parseFloat(q["内盘_手"]) || 0;

    const renderRow = (row, side) => {
      const w = Math.round(((row.vol || 0) / maxVol) * 100);
      return `
        <div class="book-row ${side}">
          <span class="book-bar" style="width:${w}%"></span>
          <span class="book-lvl">${row.lvl}</span>
          <span class="book-px ${side === "bid" ? "up" : "down"}">${finite(row.px) && row.px > 0 ? fpxCode(row.px, stock.code) : "--"}</span>
          <span class="book-vol">${finite(row.vol) ? Math.round(row.vol).toLocaleString("zh-CN") : "--"}</span>
        </div>
      `;
    };

    const bookHtml = `
      <div class="book-columns"><span>档位</span><span>价格</span><span>挂单量（手）</span></div>
      <div class="book-sides">${asks.slice().reverse().map((r) => renderRow(r, "ask")).join("")}</div>
      <div class="book-mid">
        <span>买卖价差 <b>${fpxCode(spread, stock.code)}</b></span>
        <span>外 ${fmtVol(outer)} / 内 ${fmtVol(inner)}</span>
      </div>
      <div class="book-sides">${bids.map((r) => renderRow(r, "bid")).join("")}</div>
      <div class="book-battle">
        <div class="battle-track">
          <div class="battle-bid" style="width:${bidPct}%"></div>
          <div class="battle-ask"></div>
        </div>
        <div class="battle-labels">
          <span class="up">买前三档 ${Math.round(bid3)}手 · ${bidPct}%</span>
          <span class="down">卖前三档 ${Math.round(ask3)}手 · ${100 - bidPct}%</span>
        </div>
      </div>
    `;
    setHtmlIfChanged("orderbook", bookEl, `${stock.code}|${bookHtml}`, bookHtml);
  }

  function renderAnchors(stock) {
    const anchors = stock.anchors || [];
    const el = $("anchors-body");
    if (!anchors.length) {
      const emptyAnc = `<div class="hud-sub">暂无锚定数据</div>`;
      setHtmlIfChanged("anchors", el, `${stock.code}|empty`, emptyAnc);
      return;
    }
    const corrBadge = (a) => {
      if (!finite(a.corr)) return "";
      const pct = `${Math.round(a.corr * 100)}%`;
      if (a.corr >= 0.5) return ` <span style="color:var(--accent);font-size:10px;">联动${pct}·强</span>`;
      if (a.corr >= 0.25) return ` <span style="color:var(--text-soft);font-size:10px;">联动${pct}·中</span>`;
      return ` <span style="color:var(--amber);font-size:10px;">联动${pct}·脱钩</span>`;
    };
    const html = `
      <table class="anchors-table">
        <thead>
          <tr>
            <th>标的 / 角色</th>
            <th>现价</th>
            <th>涨跌%</th>
            <th>均偏%</th>
            <th>3m速</th>
            <th>回落</th>
            <th>量比</th>
          </tr>
        </thead>
        <tbody>
          ${anchors.map((a) => `
            <tr${a.code === stock.code ? ' class="is-holding"' : ""}>
              <td>
                <div class="anchor-name-cell">
                  <span class="anchor-title">${esc(a.name)}</span>
                  <span class="anchor-role">${esc(String(a.role || "").replace(/^[^\p{L}\p{N}]+/u, ""))} <span class="anchor-code">${esc(a.code)}</span>${corrBadge(a)}</span>
                </div>
              </td>
              <td class="${cls(a.chg)}">${fpxCode(a.price, a.code)}</td>
              <td class="${cls(a.chg)}"><b>${fpct(a.chg)}</b></td>
              <td class="${cls(a.dev)}">${fpct(a.dev, true)}</td>
              <td class="${cls(a.speed3)}">${fpct(a.speed3, true)}</td>
              <td class="${cls(a.pullback)}">${fpct(a.pullback, true)}</td>
              <td>${finite(a.vol_ratio3) ? `${a.vol_ratio3.toFixed(1)}x` : "--"}</td>
            </tr>
          `).join("")}
        </tbody>
      </table>
    `;
    setHtmlIfChanged("anchors", el, `${stock.code}|${html}`, html);
  }

  function checkProgress(item) {
    if (item.ok) return 100;
    const v = item.value;
    if (!finite(v)) return 0;
    const need = String(item.need || "");
    const m = need.match(/([+-]?\d+(?:\.\d+)?)(%?)/);
    if (!m) return 20;
    let target = parseFloat(m[1]);
    if (m[2] === "%") target /= 100;
    if (need.includes("RSI") || need.startsWith("<")) {
      if (v <= target) return 100;
      const dist = Math.abs(v - target);
      return Math.max(8, Math.min(92, Math.round(100 - dist * (m[2] === "%" ? 2800 : 2.5))));
    }
    if (target > 0) return Math.max(8, Math.min(95, Math.round((v / target) * 100)));
    return 35;
  }

  function renderOps(stock) {
    const checks = stock.checks || {};
    const opNames = ["急跌错杀", "龙头补涨", "脉冲衰竭"];
    const fired = new Set(stock.fired || []);
    if (!opNames.includes(app.focusedOp)) app.focusedOp = opNames[0];

    const opTabsHtml = opNames.map((op) => {
      const list = checks[op] || [];
      const okN = list.filter((x) => x.ok).length;
      const tot = list.length;
      const isAct = app.focusedOp === op;
      const isFired = fired.has(op);
      return `
        <button type="button" class="op-pill ${isAct ? "active" : ""} ${isFired ? "fired" : ""}" data-op="${esc(op)}">
          <span>${esc(op)}</span>
          <span class="op-ratio">${okN}/${tot}</span>
        </button>
      `;
    }).join("");
    setHtmlIfChanged("op-tabs", $("op-tabs"), `${stock.code}|${app.focusedOp}|${opTabsHtml}`, opTabsHtml);
    syncLiquidIndicator($("op-tabs"));

    const list = checks[app.focusedOp] || [];
    const okCount = list.filter((x) => x.ok).length;
    const total = list.length || 1;
    const pct = Math.round((okCount / total) * 100);
    const radius = 29;
    const circ = 2 * Math.PI * radius;
    const offset = circ * (1 - okCount / total);

    const calib = stock.calib || {};
    const stats = (calib.stats || {})[app.focusedOp] || {};
    const wfTag = calib.out_of_sample
      ? `样本外校验 (${calib.days_thresholds || "--"}+${calib.days_stats || "--"}日)`
      : (calib.walk_forward ? `滚动前推防偷看 (${calib.days_stats || "--"}日)` : `历史校准 (${calib.days_available || "--"}日)`);
    const netMain = finite(stats.avg_net_limit) ? stats.avg_net_limit : stats.avg_net;
    const netText = finite(stats.avg_net_limit)
      ? `限${fpct(stats.avg_net_limit, true)} / 滑${fpct(stats.avg_net, true)}`
      : fpct(stats.avg_net, true);
    const ampChip = finite(calib.amp_median)
      ? `<span class="calib-chip">振幅 ${(calib.amp_median * 100).toFixed(2)}% (${esc(calib.tp_sl_tier || "--")})</span>`
      : "";
    const weakChip = calib.weak_reversion
      ? `<span class="calib-chip" style="color:var(--amber);">近期回归胜率偏弱</span>`
      : "";
    const sampleChip = calib.small_sample
      ? `<span class="calib-chip" style="color:var(--text-mute);">小样本仅参考</span>`
      : "";

    const opsHtml = `
      <div class="op-hero">
        <div class="ring-wrap">
          <svg class="ring-svg" viewBox="0 0 72 72">
            <circle class="ring-track" cx="36" cy="36" r="${radius}"></circle>
            <circle class="ring-fill" cx="36" cy="36" r="${radius}"
              stroke-dasharray="${circ.toFixed(1)}"
              stroke-dashoffset="${offset.toFixed(1)}"
              style="stroke:${fired.has(app.focusedOp) ? "var(--up)" : (pct >= 70 ? "var(--status-ok)" : "var(--accent)")}"></circle>
          </svg>
          <div class="ring-text">
            <span class="ring-num">${list.length ? `${okCount}/${list.length}` : "—"}</span>
            <span class="ring-sub">${list.length ? "条件达成" : "待计算"}</span>
          </div>
        </div>
        <div style="display:flex;flex-direction:column;gap:6px;">
          <div class="op-stats-grid">
            <div class="op-stat">
              <div class="op-stat-k">历史胜率</div>
              <div class="op-stat-v ${finite(stats.win_rate) && stats.win_rate >= 0.5 ? "up" : "flat"}">${finite(stats.win_rate) ? `${Math.round(stats.win_rate * 100)}% (${stats.wins}/${stats.n})` : "样本不足"}</div>
            </div>
            <div class="op-stat">
              <div class="op-stat-k">笔均净期望 (限/滑)</div>
              <div class="op-stat-v ${cls(netMain)}">${esc(netText)}</div>
            </div>
            <div class="op-stat">
              <div class="op-stat-k">周均 / 耗时</div>
              <div class="op-stat-v">${finite(stats.per_week) ? `${stats.per_week.toFixed(1)}次` : "--"} · ${finite(stats.avg_minutes) ? `${Math.round(stats.avg_minutes)}分` : "--"}</div>
            </div>
          </div>
          <div class="calib-meta-bar">
            <span class="calib-chip">${esc(OP_TITLES[app.focusedOp] || app.focusedOp)}</span>
            <span class="calib-chip">${esc(wfTag)}</span>
            <span class="calib-chip">成本 限${finite(calib.cost_limit_pct) ? `${(calib.cost_limit_pct * 100).toFixed(2)}%` : "--"} / 滑${finite(calib.cost_pct) ? `${(calib.cost_pct * 100).toFixed(2)}%` : "--"}</span>
            ${ampChip}${weakChip}${sampleChip}
          </div>
        </div>
      </div>

      <div class="cond-list">
        ${list.length ? list.map((c) => {
          const prog = checkProgress(c);
          return `
            <div class="cond-row ${c.ok ? "pass" : ""}">
              <div class="cond-top">
                <span class="cond-left">
                  <span class="cond-badge ${c.ok ? "ok" : "no"}">${c.ok ? "✓" : "✗"}</span>
                  <span>${esc(c.label)}</span>
                </span>
                <span class="cond-vals">
                  <span class="cond-actual">${esc(c.shown || "--")}</span>
                  <span class="cond-need">目标 ${esc(c.need || "--")}</span>
                </span>
              </div>
              <div class="cond-bar-track">
                <div class="cond-bar-fill" style="width:${prog}%;background:${c.ok ? "var(--status-ok)" : "color-mix(in srgb, var(--accent) 45%, transparent)"}"></div>
              </div>
            </div>
          `;
        }).join("") : `<div class="hud-sub" style="padding:14px 0;text-align:center;">等待本分钟指标计算完成…</div>`}
      </div>
    `;
    setHtmlIfChanged("ops-body", $("ops-body"), `${stock.code}|${app.focusedOp}|${opsHtml}`, opsHtml);
  }

  function fmtConf(v) {
    if (!finite(v)) return null;
    const pct = v <= 1 ? v * 100 : v;
    return Math.max(0, Math.min(100, Math.round(pct)));
  }

  function shadowSummary(item, vj) {
    const v = vj && typeof vj === "object" ? vj : {};
    const mu = v.memory_update && typeof v.memory_update === "object" ? v.memory_update : {};
    return (
      (typeof v.note === "string" && v.note.trim()) ||
      (typeof mu.active_thesis === "string" && mu.active_thesis.trim()) ||
      (typeof mu.last_judgement === "string" && mu.last_judgement.trim()) ||
      (typeof item?.regime === "string" && item.regime.trim()) ||
      (typeof v.regime === "string" && v.regime.trim()) ||
      (typeof item?.error === "string" && item.error.trim()) ||
      ""
    );
  }

  function renderShadowAI(stock, globalShadow) {
    const sh = stock.live_ai || {};
    const g = globalShadow || {};
    const lat = sh.latest;
    const mem = sh.memory || {};
    const counts = sh.counts || {};
    const br = g.breaker || {};

    $("shadow-meta").textContent = g.enabled
      ? `${br.tripped ? "退避中 · " : ""}分析中 ${g.queue_depth ?? 0} · 排队 ${g.waiting_depth ?? 0} · 并发 ${g.workers ?? 6} · 有效 ${counts.current ?? 0}/${counts.returned ?? 0}`
      : "实时影子通道已关闭";

    const breakerHtml = br.tripped
      ? `
        <div class="fault-banner">
          <span><b>影子 AI 退避熔断：</b>${esc(br.reason || "连续接口异常")}（连错 ${br.consecutive_failures ?? 0} 次 · 剩余 ${Math.ceil(br.remaining_sec || 0)}s）</span>
          <span class="settings-actions-btns">
            <button type="button" class="hud-btn-mini" id="btn-reset-breaker" data-action="reset-breaker">重置熔断</button>
            <button type="button" class="hud-btn-mini" data-action="open-ai-settings">切换模型</button>
          </span>
        </div>
      `
      : "";

    const vjRaw = lat?.verdict_json || {};
    const actRaw = String(vjRaw.action || lat?.action || "");
    const isNormalPass = Boolean(lat && !lat.error && !lat.eligible && !lat.superseded && actRaw === "PASS");

    const tag = $("shadow-status-tag");
    if (br.tripped) {
      tag.textContent = `熔断 ${Math.ceil(br.remaining_sec || 0)}s`;
      tag.style.color = "var(--up)";
    } else if (!lat) {
      tag.textContent = g.enabled ? "观测中" : "已禁用";
      tag.style.color = "var(--text-soft)";
    } else if (lat.error) {
      tag.textContent = "调用异常";
      tag.style.color = "var(--up)";
    } else if (lat.eligible) {
      tag.textContent = `有效 · ${lat.ai_ms ?? "--"}ms`;
      tag.style.color = "var(--accent)";
    } else if (isNormalPass) {
      tag.textContent = `观望 (PASS)`;
      tag.style.color = "var(--text-soft)";
    } else if (lat.superseded) {
      tag.textContent = `已更新`;
      tag.style.color = "var(--amber)";
    } else {
      tag.textContent = `待观察`;
      tag.style.color = "var(--amber)";
    }

    const bodyEl = $("shadow-body");
    if (!lat) {
      if (app.data?.replay_mode) {
        const repDate = app.data?.date || "";
        const standbyReplay = `
          <div class="standby-box">
            <div class="standby-msg">${esc(repDate)} 未记录 ${esc(stock.name || stock.code)} 的实时影子 AI 观察判断。</div>
            <div><button type="button" class="hud-btn-mini" data-open-history="shadow" data-date="${esc(repDate)}">打开当日历史回看</button></div>
          </div>
        `;
        setHtmlIfChanged("shadow-body", bodyEl, `${stock.code}|replay-empty|${repDate}`, standbyReplay);
        return;
      }
      const sched = app.data?.ai_schedule || {};
      const hp = app.historyPreview;
      let previewCard = "";
      if (hp && hp.selected_date && (hp.counts?.n > 0 || (hp.shadow || []).length > 0)) {
        const lastRow = (hp.shadow || [])[0];
        const lvj = lastRow?.verdict_json || {};
        previewCard = `
          <div class="standby-preview">
            <div class="standby-preview-head">
              <span>上一交易日 · ${esc(hp.selected_date)}</span>
              <span>共 ${hp.counts?.n ?? 0} 次 · CANDIDATE ${hp.counts?.candidates ?? 0} · WATCH ${hp.counts?.watches ?? 0}</span>
            </div>
            ${lastRow ? `<div class="standby-msg">${esc(lastRow.name || lastRow.code)} (${esc(lastRow.action || "--")})：${esc(shadowSummary(lastRow, lvj) || "--")}</div>` : ""}
            <div>
              <button type="button" class="hud-btn-mini" data-open-history="shadow" data-date="${esc(hp.selected_date)}">查看 ${esc(hp.selected_date)} 影子记录</button>
            </div>
          </div>
        `;
      } else {
        previewCard = `<div><button type="button" class="hud-btn-mini" data-open-history="shadow">历史观察记录</button></div>`;
      }
      const standbyHtml = `
        ${breakerHtml}
        <div class="standby-box">
          <div class="standby-msg">
            ${g.enabled ? esc(sched.reason || "盘中行情变化时，影子 AI 会实时连续推理盘面节奏。") : "可在 ai_watch.json 开启 live_shadow_enabled。"}
          </div>
          ${previewCard}
        </div>
      `;
      setHtmlIfChanged("shadow-body", bodyEl, `${stock.code}|standby|${standbyHtml}`, standbyHtml);
      return;
    }

    const vj = lat.verdict_json || {};
    const action = vj.action || "--";
    const actCls = action === "CANDIDATE" ? "act-cand" : (action === "WATCH" ? "act-watch" : "act-wait");
    const conf = fmtConf(vj.confidence);
    const ev = Array.isArray(vj.evidence) ? vj.evidence : [];
    const cev = Array.isArray(vj.counter_evidence) ? vj.counter_evidence : [];
    const invReasons = Array.isArray(lat.invalid_reasons) && lat.invalid_reasons.length
      ? `<div class="hud-sub" style="color:var(--amber)">提示说明：${esc(lat.invalid_reasons.join("；"))}</div>`
      : "";

    const costs = app.data?.costs || {};
    const limitCostPct = (finite(costs.limit_pct) ? costs.limit_pct : 0.001) * 100;
    const slipCostPct = (finite(costs.slippage_pct) ? costs.slippage_pct : 0.003) * 100;
    const spaceHint = action === "CANDIDATE" && finite(vj.expected_space_pct) && vj.expected_space_pct < slipCostPct
      ? `<div class="cost-weak-hint">信号空间提示：预计空间 ${vj.expected_space_pct.toFixed(2)}% ${vj.expected_space_pct < limitCostPct ? "低于限价往返费" : "低于含滑点成本"}（限价约 ${limitCostPct.toFixed(2)}% / 含滑点 ${slipCostPct.toFixed(2)}%），仅供盘中观察参考（不拦截）。</div>`
      : "";

    const recent = (sh.recent || []).slice(0, 5);
    const fmtFwd = (val, fav) => finite(val)
      ? `<span class="${cls(val)}" title="${finite(fav) ? `期间有利极值 ${fav > 0 ? "+" : ""}${fav.toFixed(2)}%` : "固定窗口无偏收盘收益"}">${val > 0 ? "+" : ""}${val.toFixed(2)}%</span>`
      : "--";

    const shadowHtml = `
      ${breakerHtml}
      <div class="shadow-hero">
        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
          <span class="shadow-action ${actCls}">${esc(action)}</span>
          <span class="hud-tag">${esc(vj.direction || "NONE")}</span>
          <span class="hud-tag">${esc(vj.regime || "--")}</span>
        </div>
        <div class="conf-meter">
          <span>${conf !== null ? `${conf}%` : "--"}</span>
          <div class="conf-track"><div class="conf-fill" style="width:${conf || 0}%"></div></div>
        </div>
      </div>

      ${lat.error ? `<div class="verdict-box" style="border-color:var(--status-exhausted);color:var(--status-exhausted);">错误：${esc(lat.error)}</div>` : ""}
      ${invReasons}
      ${spaceHint}

      <div class="shadow-note">${esc(shadowSummary(lat, vj) || "--")}</div>

      <div class="evidence-grid">
        <div class="ev-box">
          <div class="ev-title" style="color:var(--accent)">支持依据</div>
          <ul class="ev-list">${ev.length ? ev.slice(0, 3).map((x) => `<li>${esc(x)}</li>`).join("") : "<li>--</li>"}</ul>
        </div>
        <div class="ev-box">
          <div class="ev-title" style="color:var(--amber)">风险与反方</div>
          <ul class="ev-list">${cev.length ? cev.slice(0, 3).map((x) => `<li>${esc(x)}</li>`).join("") : "<li>--</li>"}</ul>
        </div>
      </div>

      <div class="trigger-kv">
        <span><b>确认触发：</b>${esc(vj.confirmation || "--")}</span>
        <span><b>失效界线：</b>${esc(vj.invalidation || "--")} · 空间 ${finite(vj.expected_space_pct) ? `${vj.expected_space_pct.toFixed(2)}%` : "--"} / ${vj.horizon_minutes ?? "--"}分钟</span>
      </div>

      ${mem.active_thesis || mem.phase ? `
        <div class="memory-bar">
          <b>盘面记忆 [${esc(mem.phase || "--")}]：</b>${esc(mem.active_thesis || "--")}
        </div>
      ` : ""}

      <div class="recent-feed">
        ${recent.map((r) => {
          const rj = r.verdict_json || {};
          const rc = fmtConf(rj.confidence ?? r.confidence);
          return `
            <div class="recent-row">
              <span><b class="mono">${esc(String(r.returned_at || r.ts || "").slice(11, 19))}</b> ${esc(rj.action || r.action || "--")} (${rc !== null ? `${rc}%` : "--"})</span>
              <span class="mono">收盘 5m:${fmtFwd(r.fwd_5m_pct, r.fwd_5m_favorable_pct)} 15m:${fmtFwd(r.fwd_15m_pct, r.fwd_15m_favorable_pct)} 30m:${fmtFwd(r.fwd_30m_pct, r.fwd_30m_favorable_pct)}</span>
            </div>
          `;
        }).join("")}
      </div>
    `;
    setHtmlIfChanged("shadow-body", bodyEl, `${stock.code}|${shadowHtml}`, shadowHtml, ".recent-feed");
  }

  function renderExec(stock) {
    const isReplay = Boolean(app.data?.replay_mode);
    const askBtn = $("btn-ask");
    askBtn.disabled = Boolean(isReplay || stock.ai_busy || stock.calibrating);
    askBtn.textContent = isReplay ? "回看只读" : (stock.ai_busy ? "分析中…" : "即时分析");

    const formatPosPnl = (item, px) => {
      const entry = item?.entry_price ?? item?.fill;
      const pct = finite(px) && entry
        ? (item.side === "BUY_T" ? (px / entry - 1) * 100 : (1 - px / entry) * 100)
        : null;
      const costPct = finite(item?.cost_pct) ? item.cost_pct * 100 : null;
      const netPct = (pct != null && costPct != null) ? (pct - costPct) : null;
      const sh = finite(item?.shares) && item.shares > 0
        ? item.shares
        : (finite(stock.default_shares) && stock.default_shares > 0 ? stock.default_shares : null);
      const netYuan = (netPct != null && sh && entry) ? (netPct / 100) * entry * sh : null;
      const grossYuan = (pct != null && sh && entry) ? (pct / 100) * entry * sh : null;
      const showYuan = netYuan != null ? netYuan : grossYuan;
      const yuanTxt = showYuan != null ? ` / 净${showYuan >= 0 ? "+" : "-"}¥${Math.abs(showYuan).toFixed(1)}` : "";
      const netTxt = netPct != null ? `净 ${fpct(netPct)}` : fpct(pct);
      return { pct: netPct ?? pct, grossPct: pct, text: `现价 ¥${fpxCode(px, stock.code)} (${netTxt}${yuanTxt})` };
    };

    // 若用户正在输入挂单/平仓/录单价格、股数或方向，先刷新浮盈文本而不打断输入焦点
    const activeEl = document.activeElement;
    if (activeEl && $("exec-body").contains(activeEl) && (activeEl.tagName === "INPUT" || activeEl.tagName === "SELECT")) {
      const livePnl = $("live-pos-pnl");
      if (livePnl && stock.position && finite(stock.quote?.["最新价"])) {
        const res = formatPosPnl(stock.position, stock.quote["最新价"]);
        if (res.pct != null) {
          livePnl.className = `mono ${cls(res.pct)}`;
          livePnl.textContent = res.text;
        }
      }
      return;
    }

    const rules = app.data?.rules || {};
    const qpx = finite(stock.quote?.["最新价"]) ? stock.quote["最新价"] : "";
    const defLots = defaultLotsFor(stock);
    const pxStep = isEtfCode(stock.code) ? "0.001" : "0.01";

    // 若正在对着今日某条信号补录跟单，但当前标的已进入持仓或切股，则自动收敛
    const activeFollowSig = (
      !stock.position
      && app.followSignal
      && app.followSignal.code === stock.code
      ? (stock.signals || []).find((x) => Number(x.id) === Number(app.followSignal.id) && x.can_follow)
      : null
    );
    if (app.followSignal && app.followSignal.code === stock.code && !activeFollowSig) {
      app.followSignal = null;
    }

    const resolveOrderFields = (prefix, side, initPx, initLots, tpOpt, slOpt, allowStopEdit = true) => {
      const pxKey = `${prefix}_px`;
      const lotsKey = `${prefix}_lots`;
      const hgKey = `${prefix}_hang`;
      const slKey = `${prefix}_sl`;
      const pxVal = app.drafts[pxKey] ?? (initPx !== "" && initPx != null ? fpxCode(Number(initPx), stock.code) : "");
      const lotsVal = app.drafts[lotsKey] ?? String(initLots);
      const base = calcOrderPreview(stock, side, parseFloat(pxVal), parseFloat(lotsVal), { tp: tpOpt, sl: slOpt });
      const hgCustom = Boolean(app.customPriceEdited[hgKey]);
      const slCustom = Boolean(app.customPriceEdited[slKey]);
      const hgVal = hgCustom
        ? (app.drafts[hgKey] ?? "")
        : (base.valid && base.autoHang ? fpxCode(base.autoHang, stock.code) : (app.drafts[hgKey] ?? ""));
      const slVal = slCustom
        ? (app.drafts[slKey] ?? "")
        : (base.valid && base.autoStop ? fpxCode(base.autoStop, stock.code) : (app.drafts[slKey] ?? ""));
      const full = calcOrderPreview(stock, side, parseFloat(pxVal), parseFloat(lotsVal), {
        tp: tpOpt, sl: slOpt,
        customHang: parseFloat(hgVal) > 0 ? parseFloat(hgVal) : null,
        customStop: allowStopEdit && parseFloat(slVal) > 0 ? parseFloat(slVal) : null,
      });
      return { pxKey, lotsKey, hgKey, slKey, pxVal, lotsVal, hgVal, slVal, full, anyCustom: hgCustom || (allowStopEdit && slCustom) };
    };

    let actionCard = "";
    if (stock.pending) {
      const p = stock.pending;
      const f = resolveOrderFields(`confirm_${stock.code}_${p.id}`, p.side, qpx || p.price, defaultLotsFor(stock, p.shares), p.tp, p.sl, false);
      actionCard = `
        <div class="action-box" data-order-form="confirm" data-of-side="${esc(p.side)}" data-of-tp="${p.tp ?? ""}" data-of-sl="${p.sl ?? ""}">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap;">
            <b>待确认 · ${esc(p.op)}（${p.side === "BUY_T" ? "正T买入" : "倒T卖出"}） #${p.id}</b>
            <span class="mono">触发 ¥${fpxCode(p.price, stock.code)} · 截止 ${esc(p.valid_until || p.expires || "--")}</span>
          </div>
          <div class="hud-sub">已按触发价算好预挂 ¥${fpxCode(p.target, stock.code)} / 保本 ¥${fpxCode(p.breakeven_price, stock.code)} / 止损 ¥${fpxCode(p.stop, stock.code)}；若暂未点确认，后台将先按触发价自动参考跟踪。</div>
          <div class="confirm-grid">
            <div class="confirm-field">
              <label for="confirm-px">实际成交价</label>
              <input class="hud-input" id="confirm-px" data-draft="${esc(f.pxKey)}" data-of-role="px" type="number" step="${pxStep}" value="${esc(f.pxVal)}" placeholder="手填成交价">
            </div>
            <div class="confirm-field">
              <label for="confirm-lots">成交手数 <small>(1手=100股)</small></label>
              <input class="hud-input" id="confirm-lots" data-draft="${esc(f.lotsKey)}" data-of-role="lots" type="number" min="1" step="1" value="${esc(f.lotsVal)}" placeholder="如 ${defLots}">
            </div>
            <div class="confirm-field">
              <label for="confirm-hang"><span>预挂止盈价 <small>(已联动算好)</small></span><button type="button" class="btn-reset-calc ${f.anyCustom ? "" : "hidden"}" data-reset-order-calc>重置系统价</button></label>
              <input class="hud-input" id="confirm-hang" data-draft="${esc(f.hgKey)}" data-of-role="hang" type="number" step="${pxStep}" value="${esc(f.hgVal)}" placeholder="输入价格">
            </div>
          </div>
          <div data-of-preview>${renderCalcPreviewHtml(f.full, stock.code)}</div>
          <div class="form-inline">
            <button type="button" class="hud-btn-mini hud-btn-buy" id="btn-confirm" data-id="${p.id}">我已成交 · 开启精确陪跑</button>
            <button type="button" class="hud-btn-mini" id="btn-dismiss" data-id="${p.id}">放弃（停发参考提醒）</button>
          </div>
        </div>
      `;
    } else if (stock.position) {
      const pos = stock.position;
      const entryPx = pos.entry_price ?? pos.fill;
      const px = stock.quote?.["最新价"];
      const posPnl = formatPosPnl(pos, px);
      const posQtyTxt = fmtLotsText(pos.shares);
      const hangPx = pos.hang_price ?? pos.target;
      const activeStop = pos.active_stop ?? pos.stop;
      const stepVal = isEtfCode(stock.code) ? "0.001" : "0.01";
      const pc = pos.pending_close && typeof pos.pending_close === "object" ? pos.pending_close : null;
      const clKey = `close_px_${stock.code}_${pos.id}`;
      const hgKey = `hang_px_${stock.code}_${pos.id}`;
      const clVal = app.drafts[clKey] ?? (pc?.trigger_price ?? qpx);
      const hgVal = app.drafts[hgKey] ?? (pos.suggested_hang ?? hangPx ?? "");
      const stage = pos.stage || "PREHANG";
      const stageLbl = pos.stage_label || (pc ? `待确认平仓 · ${pc.reason}` : (stage === "TRAILING" ? "移动止盈追踪中" : (pos.breakeven_armed ? "已锁保本" : "预挂盯盘")));
      const stageCls = pc
        ? "danger"
        : ((stage === "STALL_AMEND" || stage === "STRONG_TRAIL_OFFER" || stage === "WEAK_DEGRADE")
          ? "warn"
          : ((stage === "PROTECTED" || stage === "TRAILING") ? "protected" : ""));
      const advCls = (pc || stageCls === "warn") ? "warn" : (stageCls === "protected" ? "ok" : "");
      const feeTxt = finite(pos.cost_pct) ? `${(pos.cost_pct * 100).toFixed(2)}%` : "--";
      const peakFavTxt = finite(pos.peak_fav_pct) ? `+${(pos.peak_fav_pct * 100).toFixed(2)}%` : "--";
      const evKey = `${pos.id}:${pos.advice_code || stage}:${pos.suggested_hang ?? ""}:${pc?.triggered_at ?? ""}`;
      if (pos.advice_code && ["PROTECT_ARMED", "AMEND_NEAR_HIGH", "OFFER_TRAIL", "DEGRADE_WEAK", "EXIT_PENDING"].includes(pos.advice_code)) {
        if (app.seenPosEvents[pos.id] !== evKey) {
          if (app.seenPosEvents[pos.id]) {
            playPosChime();
            notifyAction(`${stock.name}：${pos.advice_text || stageLbl}`, (pc || stageCls === "warn") ? "warn" : "info");
          }
          app.seenPosEvents[pos.id] = evKey;
        }
      } else {
        app.seenPosEvents[pos.id] = evKey;
      }
      const aiRev = pos.ai_exit_review;
      const aiRevHtml = aiRev ? `
        <div class="pos-ai-review">
          <b>AI 出场复核（${esc(aiRev.action || "HOLD")} · ${aiRev.confidence ?? "--"}分 · ${esc(aiRev.model || "--")}）</b>：${esc(aiRev.reason || aiRev.note || aiRev.error || "--")}
          ${finite(aiRev.suggested_price) ? ` · <button type="button" class="hud-btn-mini" data-apply-hang="${pos.id}" data-price="${aiRev.suggested_price}">采纳改挂 ¥${fpxCode(aiRev.suggested_price, stock.code)}</button>` : ""}
        </div>
      ` : "";
      const exitPendingHtml = pc ? `
        <div class="exit-pending-banner">
          <b>${esc(pc.reason)}已触发 · ¥${fpxCode(pc.trigger_price, stock.code)}（${esc(String(pc.triggered_at || "").slice(11, 19))}）</b>
          <div>本出场需你在券商手动撤原限价单并平仓；平完后核对下方成交价点「确认已平仓」完成精准记账，若未平仓可点「我没平·继续盯盘」。</div>
        </div>
        <div class="form-inline">
          <input class="hud-input narrow" id="close-px" data-draft="${esc(clKey)}" type="number" step="${stepVal}" value="${esc(clVal)}" placeholder="实际平仓价">
          <button type="button" class="hud-btn-mini hud-btn-sell" id="btn-close-pos" data-id="${pos.id}">确认已平仓 (${esc(pc.reason)})</button>
          <button type="button" class="hud-btn-mini" data-resume-pos="${pos.id}">我没平 · 继续盯盘</button>
        </div>
      ` : `
        <div class="pos-quick-actions">
          ${finite(pos.suggested_hang) ? `<button type="button" class="hud-btn-mini hud-btn-buy" data-apply-hang="${pos.id}" data-price="${pos.suggested_hang}">已改挂 ¥${fpxCode(pos.suggested_hang, stock.code)}</button>` : ""}
          ${pos.mode === "trailing"
            ? `<button type="button" class="hud-btn-mini" data-pos-mode="prehang" data-id="${pos.id}">切回限价预挂</button>`
            : `<button type="button" class="hud-btn-mini" data-pos-mode="trailing" data-id="${pos.id}">撤单转移动追踪</button>`}
          <button type="button" class="hud-btn-mini" data-pos-review="${pos.id}">AI 出场复核</button>
        </div>
        <div class="form-inline">
          <input class="hud-input narrow" id="hang-px" data-draft="${esc(hgKey)}" type="number" step="${stepVal}" value="${esc(hgVal)}" placeholder="同步挂单价">
          <button type="button" class="hud-btn-mini" id="btn-sync-hang" data-id="${pos.id}">同步挂价</button>
          <input class="hud-input narrow" id="close-px" data-draft="${esc(clKey)}" type="number" step="${stepVal}" value="${esc(clVal)}" placeholder="平仓价">
          <button type="button" class="hud-btn-mini hud-btn-sell" id="btn-close-pos" data-id="${pos.id}">提前手动平仓</button>
        </div>
      `;
      actionCard = `
        <div class="action-box pos ${pc ? "exit-pending" : ""}">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap;">
            <span><b>持仓陪跑 · ${esc(pos.op || pos.side || "--")}</b> <span class="pos-stage-pill ${stageCls}">${esc(stageLbl)}</span></span>
            <span id="live-pos-pnl" class="mono ${cls(posPnl.pct)}">${posPnl.text}</span>
          </div>
          <div class="pos-metrics">
            <div class="pos-metric">
              <div class="pos-metric-k">成本 / 真实保本 (${esc(posQtyTxt)} · 费率 ${feeTxt})</div>
              <div class="pos-metric-v">¥${fpxCode(entryPx, stock.code)} / ¥${fpxCode(pos.breakeven_price, stock.code)}</div>
            </div>
            <div class="pos-metric">
              <div class="pos-metric-k">持仓最高浮盈</div>
              <div class="pos-metric-v ${cls(pos.peak_fav_pct)}">${peakFavTxt} (¥${fpxCode(pos.peak_price, stock.code)})</div>
            </div>
            <div class="pos-metric">
              <div class="pos-metric-k">${pos.mode === "trailing" ? "当前模式：移动追踪" : "券商预挂单价 (触价自动结单免报备)"}</div>
              <div class="pos-metric-v">${pos.mode === "trailing" ? `回吐 ${finite(pos.trail_drop) ? (pos.trail_drop * 100).toFixed(2) : "0.30"}% 出` : `¥${fpxCode(hangPx, stock.code)}`}</div>
            </div>
            <div class="pos-metric">
              <div class="pos-metric-k">${pos.mode === "trailing" ? "移动止盈线" : (pos.breakeven_armed ? "动态保本防守线" : "初始硬止损线")}</div>
              <div class="pos-metric-v" style="color:${pos.breakeven_armed || pos.mode === "trailing" ? "var(--amber)" : "var(--down)"};">¥${fpxCode(activeStop, stock.code)}</div>
            </div>
          </div>
          ${(!pc && pos.advice_text) ? `<div class="pos-advice ${advCls}">${esc(pos.advice_text)}</div>` : ""}
          ${pos.overnight_notified ? `<div class="hud-sub" style="color:var(--accent);">已转隔夜持仓，次日宽止损 ¥${fpxCode(pos.overnight_stop, stock.code)}</div>` : ""}
          ${aiRevHtml}
          ${exitPendingHtml}
        </div>
      `;
    }

    const overnightHtml = (stock.overnight_positions || []).map((ov) => {
      const ovPc = ov.pending_close && typeof ov.pending_close === "object" ? ov.pending_close : null;
      const ovKey = `ov_px_${stock.code}_${ov.id}`;
      const ovVal = app.drafts[ovKey] ?? (ovPc?.trigger_price ?? qpx);
      const px = stock.quote?.["最新价"];
      const ovPnl = formatPosPnl(ov, px);
      const ovQtyTxt = ov.shares ? `${fmtLotsText(ov.shares)} · ` : "";
      const slStartAt = ov.sl_start_at || rules.overnight_sl_start_at || "09:40";
      const ovStopPx = ov.overnight_stop ?? ov.stop;
      const daysTxt = `第${ov.days_held ?? 1}/${ov.max_days ?? rules.overnight_max_days ?? 2}日`;
      return `
        <div class="action-box overnight ${ovPc ? "exit-pending" : ""}">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap;">
            <b>${rules.overnight_hold_enabled !== false ? "跨日接回盯盘" : "跨日未平提醒"} · ${esc(ov.op || ov.side || "--")} (${esc(ov.date || "--")} · ${esc(daysTxt)}) ${ovPc ? `<span class="pos-stage-pill danger">待确认平仓 · ${esc(ovPc.reason)}</span>` : ""}</b>
            ${finite(ovPnl.pct)
              ? `<span class="mono ${cls(ovPnl.pct)}">${ovPnl.text}</span>`
              : `<span class="mono">${esc(fmtLotsText(ov.shares))}</span>`}
          </div>
          <div class="hud-sub">${esc(ovQtyTxt)}成本 ¥${fpxCode(ov.fill, stock.code)} · 预挂止盈 ¥${fpxCode(ov.hang_price ?? ov.target, stock.code)} (全天自动结) · 宽止损 ¥${fpxCode(ovStopPx, stock.code)} (${esc(slStartAt)}后)</div>
          ${ovPc ? `<div class="exit-pending-banner">隔夜单已触发${esc(ovPc.reason)}（¥${fpxCode(ovPc.trigger_price, stock.code)}），请在券商撤单平仓后确认。</div>` : ""}
          <div class="form-inline">
            <input class="hud-input narrow" id="ov-close-px-${ov.id}" data-draft="${esc(ovKey)}" type="number" step="${pxStep}" value="${esc(ovVal)}" placeholder="平仓价">
            <button type="button" class="hud-btn-mini hud-btn-sell" data-close-overnight="${ov.id}">${ovPc ? `确认已平仓 (${esc(ovPc.reason)})` : "了结此跨日单"}</button>
            ${ovPc ? `<button type="button" class="hud-btn-mini" data-resume-pos="${ov.id}">我没平 · 继续盯盘</button>` : ""}
          </div>
        </div>
      `;
    }).join("");

    let followSigHtml = "";
    if (activeFollowSig) {
      const s = activeFollowSig;
      const sigTp = (s.price && s.target) ? Math.abs(s.target / s.price - 1) : null;
      const sigSl = (s.price && s.stop) ? Math.abs(s.stop / s.price - 1) : null;
      const f = resolveOrderFields(`follow_${stock.code}_${s.id}`, s.side, s.price || qpx, defaultLotsFor(stock, s.shares), sigTp, sigSl, true);
      followSigHtml = `
        <div class="follow-sig-box" data-order-form="follow" data-of-side="${esc(s.side)}" data-of-tp="${sigTp ?? ""}" data-of-sl="${sigSl ?? ""}">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap;">
            <b>补录成交 · ${esc(s.op)}（${s.side === "BUY_T" ? "正T买入" : "倒T卖出"}） #${s.id}</b>
            <button type="button" class="hud-btn-mini" data-cancel-follow>取消</button>
          </div>
          <div class="hud-sub">${esc(String(s.ts || "").slice(11, 19))} 触发于 ¥${fpxCode(s.price, stock.code)}。填写券商实际成交价和手数后，即可跟踪这笔持仓。</div>
          <div class="confirm-grid cols-2">
            <div class="confirm-field">
              <label for="follow-px">实际成交价</label>
              <input class="hud-input" id="follow-px" data-draft="${esc(f.pxKey)}" data-of-role="px" type="number" step="${pxStep}" value="${esc(f.pxVal)}" placeholder="手填成交价">
            </div>
            <div class="confirm-field">
              <label for="follow-lots">成交手数 <small>(1手=100股)</small></label>
              <input class="hud-input" id="follow-lots" data-draft="${esc(f.lotsKey)}" data-of-role="lots" type="number" min="1" step="1" value="${esc(f.lotsVal)}" placeholder="如 ${defLots}">
            </div>
          </div>
          <div class="confirm-grid cols-2">
            <div class="confirm-field">
              <label for="follow-hang"><span>预挂止盈价 <small>(已联动算好 · 可微调)</small></span><button type="button" class="btn-reset-calc ${f.anyCustom ? "" : "hidden"}" data-reset-order-calc>重置系统价</button></label>
              <input class="hud-input" id="follow-hang" data-draft="${esc(f.hgKey)}" data-of-role="hang" type="number" step="${pxStep}" value="${esc(f.hgVal)}" placeholder="输入挂单价">
            </div>
            <div class="confirm-field">
              <label for="follow-sl">硬止损价 <small>(已联动算好 · 可微调)</small></label>
              <input class="hud-input" id="follow-sl" data-draft="${esc(f.slKey)}" data-of-role="sl" type="number" step="${pxStep}" value="${esc(f.slVal)}" placeholder="输入止损价">
            </div>
          </div>
          <div data-of-preview>${renderCalcPreviewHtml(f.full, stock.code)}</div>
          <div class="form-inline">
            <button type="button" class="hud-btn-mini hud-btn-buy" id="btn-follow-signal" data-id="${s.id}">确认跟单 · 开启精确陪跑</button>
          </div>
        </div>
      `;
    }

    const v = stock.verdict;
    const sched = app.data?.ai_schedule || {};
    const vScore = v ? (v.confidence ?? v.score) : null;
    const vMsg = v ? ([v.reason, v.note].filter((x) => typeof x === "string" && x.trim()).join(" ｜ ") || "--") : "--";
    let forceHtml = "";
    if (!isReplay && !stock.pending && !activeFollowSig && stock.state === "IDLE" && v && v.can_force_confirm && v.id) {
      const f = resolveOrderFields(`confirm_${stock.code}_${v.id}`, v.side, qpx || v.price, defaultLotsFor(stock, v.shares), v.tp, v.sl, false);
      const isSoftReject = v.ai_state === "REJECTED";
      const minScore = Number(v.ai_min_score ?? 60);
      const isExplicitPass = !isSoftReject && String(v.action || "").toUpperCase() === "PASS" && vScore != null && Number(vScore) >= minScore;
      const boxTitle = isSoftReject
        ? `规则+AI达标 · 漂移/时效复核 (${esc(v.op || "--")} · ${v.side === "BUY_T" ? "正T买入" : "倒T卖出"})`
        : (isExplicitPass
            ? `规则已命中 · AI主动否决(PASS) (${esc(v.op || "--")} · ${v.side === "BUY_T" ? "正T买入" : "倒T卖出"})`
            : `规则已命中 · AI低分预警 (${esc(v.op || "--")} · ${v.side === "BUY_T" ? "正T买入" : "倒T卖出"})`);
      const btnText = isSoftReject ? "仍按规则确认 · 我已成交" : "忽略AI · 我已成交";
      forceHtml = `
        <div class="action-box" data-order-form="force" data-of-side="${esc(v.side)}" data-of-tp="${v.tp ?? ""}" data-of-sl="${v.sl ?? ""}" style="margin-top:8px;border-color:rgba(245,158,11,0.45);background:rgba(245,158,11,0.08);">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap;">
            <b>${boxTitle}</b>
            <span class="mono">触发 ¥${fpxCode(v.price, stock.code)} · 截止 ${esc(v.expires || "--")}</span>
          </div>
          <div class="confirm-grid">
            <div class="confirm-field">
              <label for="confirm-px">实际成交价</label>
              <input class="hud-input" id="confirm-px" data-draft="${esc(f.pxKey)}" data-of-role="px" type="number" step="${pxStep}" value="${esc(f.pxVal)}" placeholder="手填成交价">
            </div>
            <div class="confirm-field">
              <label for="confirm-lots">成交手数 <small>(1手=100股)</small></label>
              <input class="hud-input" id="confirm-lots" data-draft="${esc(f.lotsKey)}" data-of-role="lots" type="number" min="1" step="1" value="${esc(f.lotsVal)}" placeholder="如 ${defLots}">
            </div>
            <div class="confirm-field">
              <label for="confirm-hang"><span>预挂止盈价 <small>(已算好)</small></span><button type="button" class="btn-reset-calc ${f.anyCustom ? "" : "hidden"}" data-reset-order-calc>重置</button></label>
              <input class="hud-input" id="confirm-hang" data-draft="${esc(f.hgKey)}" data-of-role="hang" type="number" step="${pxStep}" value="${esc(f.hgVal)}" placeholder="输入挂单价">
            </div>
          </div>
          <div data-of-preview>${renderCalcPreviewHtml(f.full, stock.code)}</div>
          <div class="form-inline">
            <button type="button" class="hud-btn-mini hud-btn-buy" id="btn-confirm" data-id="${v.id}">${btnText}</button>
          </div>
        </div>
      `;
    }
    const closedReason = /休市/.test(sched.reason || "") ? sched.reason.split("，")[0] : "";
    const standbyText = sched.active ? "策略条件满足后自动审核。" : (closedReason
      ? `${closedReason}，自动审核已暂停。`
      : (sched.start && sched.end ? `当前不在自动审核时段（${sched.start}–${sched.end}）。` : "自动审核已暂停。"));
    const verdictHtml = isReplay
      ? `
        <div class="verdict-box exec-standby">
          <p class="standby-msg">历史回看只读模式：展示 ${esc(app.data?.date || "")} 当日正式触发、成交与虚拟对账时间线。</p>
          <button type="button" class="exec-text-action" data-open-history="formal" data-date="${esc(app.data?.date || "")}">查看当日 AI 日志<svg class="work-icon" aria-hidden="true"><use href="/static/vendor/workspace-icons.svg?v=46#chevron-right"></use></svg></button>
        </div>
      `
      : v
      ? `
        <div class="verdict-box exec-review">
          <div class="exec-review-head">
            <span><b>${esc(v.op || "人工复核")}</b> · <span class="mono">${esc(v.action || "--")}</span></span>
            <span class="mono" style="color:${(vScore || 0) >= (rules.ai_min_score || 60) ? "var(--accent)" : "var(--amber)"}">${vScore ?? "--"} 分 ${v.ai_ms ? `(${v.ai_ms}ms)` : ""}</span>
          </div>
          <div class="exec-review-copy">${esc(vMsg)}</div>
          ${forceHtml}
        </div>
      `
      : `
        <div class="verdict-box exec-standby">
          <p class="standby-msg">${stock.ai_busy ? "正在分析当前标的…" : esc(standbyText)}</p>
          <button type="button" class="exec-text-action" data-open-history="formal">历史审核记录<svg class="work-icon" aria-hidden="true"><use href="/static/vendor/workspace-icons.svg?v=46#chevron-right"></use></svg></button>
        </div>
      `;

    const parseTl = (item) => {
      if (typeof item === "string") {
        const m = item.match(/^(\d{2}:\d{2}(?::\d{2})?)\s+(.*)$/);
        return m ? { t: m[1], text: m[2] } : { t: "--", text: item };
      }
      return { t: item?.t || "--", text: item?.text || "" };
    };
    const canManualOpen = !isReplay && !stock.pending && !stock.position && !activeFollowSig;
    const isManualOpenShown = Boolean(canManualOpen && app.manualOpenOpen[stock.code]);
    let manualOpenHtml = "";
    if (isManualOpenShown) {
      const mSideKey = `mopen_side_${stock.code}`;
      const mSide = app.drafts[mSideKey] || "BUY_T";
      const f = resolveOrderFields(`mopen_${stock.code}`, mSide, qpx, defLots, null, null, true);
      manualOpenHtml = `
        <div class="manual-open-box" data-order-form="manual" data-of-side="${esc(mSide)}">
          <div style="display:flex;justify-content:space-between;align-items:center;">
            <b>自主录单</b>
            <button type="button" class="hud-btn-mini" data-toggle-manual-open="${esc(stock.code)}">收起</button>
          </div>
          <div class="hud-sub">在这里记录自行成交的交易。跟随系统信号成交时，在今日台账中选择「我跟了这笔」。</div>
          <div class="confirm-grid">
            <div class="confirm-field">
              <label for="mopen-side">做T方向</label>
              <select class="hud-input" id="mopen-side" data-draft="${esc(mSideKey)}" data-of-role="side">
                <option value="BUY_T" ${mSide === "BUY_T" ? "selected" : ""}>正T买入(先买后卖)</option>
                <option value="SELL_T" ${mSide === "SELL_T" ? "selected" : ""}>倒T卖出(先卖后买)</option>
              </select>
            </div>
            <div class="confirm-field">
              <label for="mopen-px">实际成交价</label>
              <input class="hud-input" id="mopen-px" data-draft="${esc(f.pxKey)}" data-of-role="px" type="number" step="${pxStep}" value="${esc(f.pxVal)}" placeholder="手填成交价">
            </div>
            <div class="confirm-field">
              <label for="mopen-lots">成交手数 <small>(1手=100股)</small></label>
              <input class="hud-input" id="mopen-lots" data-draft="${esc(f.lotsKey)}" data-of-role="lots" type="number" min="1" step="1" value="${esc(f.lotsVal)}" placeholder="如 ${defLots}">
            </div>
          </div>
          <div class="confirm-grid cols-2">
            <div class="confirm-field">
              <label for="mopen-hang"><span>预挂止盈价 <small>(已按分档算好 · 可微调)</small></span><button type="button" class="btn-reset-calc ${f.anyCustom ? "" : "hidden"}" data-reset-order-calc>重置系统价</button></label>
              <input class="hud-input" id="mopen-hang" data-draft="${esc(f.hgKey)}" data-of-role="hang" type="number" step="${pxStep}" value="${esc(f.hgVal)}" placeholder="输入预挂价">
            </div>
            <div class="confirm-field">
              <label for="mopen-sl">硬止损价 <small>(已按分档算好 · 可微调)</small></label>
              <input class="hud-input" id="mopen-sl" data-draft="${esc(f.slKey)}" data-of-role="sl" type="number" step="${pxStep}" value="${esc(f.slVal)}" placeholder="输入止损价">
            </div>
          </div>
          <div data-of-preview>${renderCalcPreviewHtml(f.full, stock.code)}</div>
          <div class="form-inline">
            <button type="button" class="hud-btn-mini hud-btn-buy" id="btn-manual-open" data-code="${esc(stock.code)}">确认录入 · 开启持仓陪跑</button>
          </div>
        </div>
      `;
    }
    const tl = stock.timeline || [];
    const overnight = stock.overnight_positions || [];
    let executionState = STATE_LABELS[stock.state] || stock.state || "等待信号";
    let needsAction = false;
    if (stock.position?.pending_close || stock.state === "EXIT_PENDING" || overnight.some(p => p.pending_close)) {
      executionState = "待确认平仓";
      needsAction = true;
    } else if (stock.pending || forceHtml) {
      executionState = stock.pending ? "待确认成交" : "待人工复核";
      needsAction = true;
    } else if (overnight.length && !stock.position) {
      executionState = "隔夜持仓";
    }
    const execHtml = `
      <div class="state-strip">
        <strong class="exec-state${needsAction ? " needs-action" : ""}">${esc(isReplay ? "历史只读" : executionState)}</strong>
        <div class="exec-state-tools">
          <div class="exec-counts"><span>${isReplay ? "当日成交" : "今日成交"} <b>${stock.t_count ?? 0}</b> 次</span><span>${isReplay ? "当日触发" : "今日触发"} <b>${stock.signal_count ?? 0}</b> 次</span></div>
          ${canManualOpen ? `<button type="button" class="hud-btn-mini exec-entry" aria-expanded="${isManualOpenShown}" data-toggle-manual-open="${esc(stock.code)}" title="记录没有关联信号的实际成交"><svg class="work-icon" aria-hidden="true"><use href="/static/vendor/workspace-icons.svg?v=46#notebook-pen"></use></svg>${isManualOpenShown ? "收起录单" : "自主录单"}</button>` : ""}
        </div>
      </div>
      ${overnightHtml}
      ${isReplay ? "" : actionCard}
      ${isReplay ? "" : followSigHtml}
      ${manualOpenHtml}
      ${verdictHtml}
      <div class="timeline-box">
        ${tl.length ? tl.map((rawItem) => {
          const item = parseTl(rawItem);
          return `
            <div class="tl-item">
              <span class="tl-ts">${esc(item.t)}</span>
              <span>${esc(item.text)}</span>
            </div>
          `;
        }).join("") : `<div class="exec-log-empty"><svg class="work-icon" aria-hidden="true"><use href="/static/vendor/workspace-icons.svg?v=46#clock-3"></use></svg>${isReplay ? "当日暂无操作记录" : "今日暂无操作记录"}</div>`}
      </div>
    `;
    const execEl = $("exec-body");
    const structSig = `${stock.code}|${stock.state}|${stock.pending?.id || ""}|${stock.position?.id || ""}|${stock.position?.stage || ""}|${stock.position?.pending_close?.triggered_at || ""}|${activeFollowSig?.id || ""}|${isManualOpenShown ? 1 : 0}|${(stock.overnight_positions || []).map((x) => `${x.id}:${x.pending_close?.triggered_at || ""}`).join(",")}`;
    if (hasFocusedFormControl(execEl) && app.domSigs["exec-struct"] === structSig) {
      const livePnl = $("live-pos-pnl");
      if (livePnl && stock.position && finite(stock.quote?.["最新价"])) {
        const res = formatPosPnl(stock.position, stock.quote["最新价"]);
        if (res.pct != null) {
          livePnl.className = `mono ${cls(res.pct)}`;
          livePnl.textContent = res.text;
        }
      }
      return;
    }
    app.domSigs["exec-struct"] = structSig;
    setHtmlIfChanged("exec-body", execEl, `${stock.code}|${execHtml}`, execHtml, ".timeline-box");
  }

  function renderSignals(stock) {
    const isReplay = Boolean(app.data?.replay_mode);
    const sigs = stock.signals || [];
    $("signals-summary").textContent = `${sigs.length} 条记录`;
    const bodyEl = $("signals-body");
    if (!sigs.length) {
      const hp = isReplay ? null : app.historyPreview;
      const prevHint = hp?.formal?.length && hp.selected_date ? `历史预览 · ${hp.selected_date} · ${hp.formal.length} 条审核` : "";
      const emptySig = `<div class="ledger-empty">
        <svg class="work-icon ledger-empty-icon" aria-hidden="true"><use href="/static/vendor/workspace-icons.svg?v=46#list-checks"></use></svg>
        <div><strong>${isReplay ? "当日暂无正式信号" : "今日暂无正式信号"}</strong>${prevHint ? `<span>${esc(prevHint)}</span>` : ""}</div>
      </div>`;
      setHtmlIfChanged("signals-body", bodyEl, `${stock.code}|empty|${isReplay ? 1 : 0}|${prevHint}`, emptySig);
      return;
    }
    const sigHtml = `
      <div class="table-wrap">
        <table class="hud-table">
          <thead>
            <tr>
              <th>触发时间</th>
              <th>算子 / 方向</th>
              <th>触发价</th>
              <th>系统算价 (预挂 / 保本 / 止损)</th>
              <th>正式AI审核</th>
              <th>状态与动态推演</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            ${sigs.map((s) => {
              const ref = s.ref_track;
              let dynHtml = "";
              if (s.fill_price && s.close_price) {
                const gross = s.side === "BUY_T" ? (s.close_price / s.fill_price - 1) : (1 - s.close_price / s.fill_price);
                const net = gross - (finite(s.cost_pct) ? s.cost_pct : 0);
                dynHtml = `<div class="mono ${cls(net)}" style="font-size:10.5px;">实盘 @ ¥${fpxCode(s.fill_price, stock.code)} → ¥${fpxCode(s.close_price, stock.code)} (${net >= 0 ? "+" : ""}${(net * 100).toFixed(2)}%)</div>`;
              } else if (s.fill_price && s.state === "IN_POSITION") {
                dynHtml = `<div class="sig-ref-pill">实盘陪跑中 · ${esc(fmtLotsText(s.shares))}</div>`;
              } else if (ref) {
                if (ref.status === "tracking") {
                  const pkTxt = finite(ref.peak_fav_pct) && ref.peak_fav_pct > 0 ? ` · 峰值+${(ref.peak_fav_pct * 100).toFixed(2)}%` : "";
                  const sugTxt = finite(ref.suggested_hang) ? ` · 建议改挂 ¥${fpxCode(ref.suggested_hang, stock.code)}` : "";
                  const refCls = (ref.stage === "STALL_AMEND" || ref.stage === "STRONG_TRAIL_OFFER" || ref.stage === "WEAK_DEGRADE") ? "warn" : "";
                  dynHtml = `<div class="sig-ref-pill ${refCls}">参考跟踪 · ${esc(ref.stage_label || "盯盘中")}${pkTxt}${sugTxt}</div>`;
                } else if (ref.status === "ended") {
                  dynHtml = `<div class="sig-ref-pill ended">参考已${esc(ref.result || "收尾")}${finite(ref.close_price) ? ` @ ¥${fpxCode(ref.close_price, stock.code)}` : ""}</div>`;
                } else if (ref.status === "eod") {
                  dynHtml = `<div class="sig-ref-pill ended">参考尾盘结束（未破止损）</div>`;
                } else if (ref.status === "stopped") {
                  dynHtml = `<div class="sig-ref-pill ended">已停止参考跟踪</div>`;
                }
              } else if (s.v_result) {
                const netTxt = finite(s.v_net)
                  ? ` <b class="${cls(s.v_net)}">${s.v_net >= 0 ? "+" : ""}${(s.v_net * 100).toFixed(2)}%</b>`
                  : "";
                dynHtml = `<div class="sig-ref-pill ended">虚拟对账 · ${esc(s.v_result)}${netTxt}</div>`;
              }
              const actBtns = [];
              if (!isReplay) {
                if (s.can_follow) {
                  actBtns.push(`<button type="button" class="hud-btn-mini hud-btn-buy" data-follow-sig="${s.id}">我跟了这笔</button>`);
                }
                if (ref && ref.status === "tracking" && !s.fill_price) {
                  actBtns.push(`<button type="button" class="hud-btn-mini" data-stop-ref="${s.id}">不再跟踪</button>`);
                }
                if (s.can_reopen) {
                  actBtns.push(`<button type="button" class="hud-btn-mini" data-reopen-pos="${s.id}" title="若预挂单实际未成交，一键恢复盯盘">没成交·继续盯</button>`);
                }
                if (s.can_edit_close) {
                  actBtns.push(`<button type="button" class="hud-btn-mini" data-edit-close="${s.id}" data-cur-close="${s.close_price ?? ""}">改平仓价</button>`);
                }
              }
              return `
                <tr data-op="${esc(s.op)}" title="查看该策略的触发条件">
                  <td class="mono ledger-time">${esc(String(s.ts || "").slice(11, 19) || s.ts)}</td>
                  <td class="ledger-side"><button type="button" class="ledger-op" title="查看触发条件">${esc(s.op)}</button> · <span class="${s.side === "BUY_T" ? "up" : "down"}">${s.side === "BUY_T" ? "正T买" : "倒T卖"}</span></td>
                  <td class="mono" data-label="触发价">¥${fpxCode(s.price, stock.code)}</td>
                  <td class="mono ledger-prices" data-label="预挂 / 保本 / 止损">
                    <span class="up">¥${fpxCode(s.target, stock.code)}</span> /
                    <span style="color:var(--amber);">¥${fpxCode(s.breakeven_price, stock.code)}</span> /
                    <span class="down">¥${fpxCode(s.stop, stock.code)}</span>
                  </td>
                  <td data-label="正式审核"><span class="mono">${(s.rule_only || s.ai_action === "RULE_HIT") ? "硬规则算子触发 · 历史回放" : `${s.ai_score ?? "--"} 分 · ${esc(s.ai_action || "--")} · ${s.approved ? "已放行" : "未放行"}`}</span><div class="hud-sub ledger-reason">${esc(s.ai_reason || "--")}</div></td>
                  <td data-label="跟踪状态"><span class="hud-tag">${esc(STATE_LABELS[s.state] || s.state || "--")}</span>${dynHtml}</td>
                  <td class="ledger-actions"><div class="sig-act-btns">${actBtns.join("") || `<span class="hud-sub">—</span>`}</div></td>
                </tr>
              `;
            }).join("")}
          </tbody>
        </table>
      </div>
    `;
    setHtmlIfChanged("signals-body", bodyEl, `${stock.code}|${sigHtml}`, sigHtml);
  }

  /* -------------------- 推送模态窗、系统设置与 Token 看板 -------------------- */

  function selectPushChannel(bodyEl, key) {
    for (const btn of bodyEl.querySelectorAll("[data-push-channel]")) {
      btn.setAttribute("aria-pressed", String(btn.dataset.pushChannel === key));
    }
    for (const editor of bodyEl.querySelectorAll("[data-push-editor]")) {
      editor.hidden = editor.dataset.pushEditor !== key;
    }
  }

  function updatePushField(input, field, config) {
    const stored = config[field.key];
    const configured = stored != null && stored !== "";
    const clearing = Boolean(app.clearedPush[field.key]);
    const editing = Boolean(app.dirtyPush[field.key]?.trim());
    const note = clearing ? "待清空" : editing ? "待保存" : configured ? "已设置" : "";
    const placeholder = clearing ? "保存后清空" : configured
      ? (field.advanced ? String(stored) : "留空保留当前设置") : field.placeholder;
    const group = input.closest(".field-group");
    const hint = group.querySelector("small");
    const clear = group.querySelector("[data-clear-push]");
    if (input.placeholder !== placeholder) input.placeholder = placeholder;
    if (hint.textContent !== note) hint.textContent = note;
    clear.hidden = !(configured || editing || clearing);
    clear.textContent = clearing ? "撤销清空" : "清空";
  }

  function renderPushPanelInto(bodyEl, forceRebuildForm = false, prefix = "push") {
    const data = app.liveData || app.data;
    if (!data || !bodyEl) return;
    const config = data.push_cfg || {};
    const ready = new Set(data.channels || []);
    const rowId = `${prefix}-channels-row`;
    const logId = `${prefix}-log-box`;
    if (forceRebuildForm || !bodyEl.querySelector(`#${rowId}`)) {
      const channels = PUSH_CHANNELS.slice().sort((a, b) => Number(ready.has(b.name)) - Number(ready.has(a.name)));
      const fieldHtml = (field) => {
        const id = `${prefix}-field-${field.key}`;
        return `<div class="field-group">
          <div class="field-label"><label for="${id}">${field.label} <small></small></label>
            <button type="button" class="field-clear" data-clear-push="${field.key}" aria-label="清空或撤销清空${field.label}" hidden>清空</button></div>
          <input class="hud-input push-input" id="${id}" data-push-key="${field.key}" type="${field.type}"
            autocomplete="${field.type === "password" ? "new-password" : "off"}" spellcheck="false">
        </div>`;
      };
      bodyEl.innerHTML = `<div class="push-workspace">
        <div class="push-config">
          <div class="push-directory">
            <h4>通知渠道</h4>
            <div class="push-channel-list" id="${rowId}" role="group" aria-label="选择通知渠道">
              ${channels.map((c) => `<button type="button" data-push-channel="${c.key}" aria-controls="${prefix}-editor-${c.key}">
                <span>${c.title}</span><small></small></button>`).join("")}
            </div>
          </div>
          <div class="push-editor">
            ${channels.map((c) => {
              const fields = PUSH_FIELDS.filter((f) => f.channel === c.key);
              const advanced = fields.filter((f) => f.advanced);
              return `<section id="${prefix}-editor-${c.key}" data-push-editor="${c.key}" aria-labelledby="${prefix}-title-${c.key}" hidden>
                <h4 id="${prefix}-title-${c.key}">${c.title}</h4>
                <div class="push-fields">${fields.filter((f) => !f.advanced).map(fieldHtml).join("")}</div>
                ${advanced.length ? `<details class="push-smtp"><summary>高级 SMTP 设置</summary>
                  <div class="push-fields">${advanced.map(fieldHtml).join("")}</div></details>` : ""}
              </section>`;
            }).join("")}
            <button type="button" class="hud-btn" id="btn-${prefix}-save" data-push-act="save">保存更改</button>
          </div>
        </div>
        <section class="push-delivery">
          <h4>测试投递</h4><div class="push-test-controls">
            <select class="hud-input" id="${prefix}-test-channel" data-push-role="test-channel" aria-label="测试投递渠道">
              <option value="">全部已配置通道</option>
              ${channels.map((c) => `<option value="${c.key}">${c.title}</option>`).join("")}
            </select>
            <button type="button" class="hud-btn" id="btn-${prefix}-test" data-push-act="test">发送测试卡</button>
          </div>
        </section>
        <span id="${prefix}-feedback" data-push-role="feedback" class="hud-sub push-feedback" role="status"></span>
        <section class="push-records">
          <h4>最近推送记录</h4><div id="${logId}" class="push-log"></div>
        </section>
      </div>`;
      selectPushChannel(bodyEl, channels[0].key);
      for (const input of bodyEl.querySelectorAll("[data-push-key]")) {
        input.value = app.dirtyPush[input.dataset.pushKey] || "";
      }
    }

    for (const channel of PUSH_CHANNELS) {
      const btn = bodyEl.querySelector(`[data-push-channel="${channel.key}"]`);
      const channelReady = ready.has(channel.name);
      const status = channelReady ? "就绪" : "未配置";
      const label = btn.querySelector("small");
      if (label.textContent !== status) label.textContent = status;
      btn.classList.toggle("ready", channelReady);
      btn.classList.toggle("unconfigured", !channelReady);
    }
    for (const f of PUSH_FIELDS) {
      updatePushField(bodyEl.querySelector(`[data-push-key="${f.key}"]`), f, config);
    }
    const log = bodyEl.querySelector(`#${logId}`);
    const logs = data.push_log || [];
    const signature = JSON.stringify(logs);
    if (log._pushSignature !== signature) {
      log.innerHTML = renderPushLogHtml(logs);
      log._pushSignature = signature;
    }
  }

  function renderPushModal(forceRebuildForm = false) {
    const bodyEl = $("push-body");
    const willRebuild = forceRebuildForm || !bodyEl?.querySelector("#push-channels-row");
    if (willRebuild) closeAppleDropdown();
    renderPushPanelInto(bodyEl, forceRebuildForm, "push");
    enhanceAppleSelects(bodyEl);
  }

  function fmtTok(n) {
    if (!finite(n)) return "0";
    if (n >= 1e8) return `${(n / 1e8).toFixed(2)}亿`;
    if (n >= 1e4) return `${(n / 1e4).toFixed(1)}万`;
    return String(Math.round(n));
  }

  function inferVendorFromModel(modelId, modelsList) {
    const id = String(modelId || "").trim();
    const hit = (modelsList || []).find((m) => m.id === id);
    if (hit && hit.vendor) return hit.vendor;
    if (id.includes("/")) {
      const p = id.split("/")[0].toLowerCase();
      return p === "auto" ? "workbuddy" : p;
    }
    if (id.startsWith("deepseek")) return "deepseek";
    return "default";
  }

  function presetFromUrlClient(url, presets) {
    const b = String(url || "").trim().replace(/\/+$/, "");
    for (const p of presets || []) {
      if (p.base_url && p.base_url === b) return p.id;
    }
    if (b.includes("127.0.0.1:3425") || b.includes("localhost:3425")) return "magpie";
    if (b.includes("127.0.0.1:11434") || b.includes("localhost:11434")) return "ollama";
    return "custom";
  }

  function syncSettingsFormFromOverview(ov, forceReset = false) {
    const ai = ov?.ai_cfg || {};
    const pModels = ov?.probe?.models || [];
    const fbModels = ov?.fallback_probe?.models || pModels;
    const prev = app.settings.form;
    if (!forceReset && prev) {
      if (!prev.live_vendor) prev.live_vendor = inferVendorFromModel(prev.live_ai_model, pModels);
      if (!prev.formal_vendor) prev.formal_vendor = inferVendorFromModel(prev.model, pModels);
      if (!prev.fb_vendor) prev.fb_vendor = inferVendorFromModel(prev.ai_fallback_model, fbModels);
      return;
    }
    app.settings.form = {
      preset_id: ai.preset_id || presetFromUrlClient(ai.ai_base_url, ov?.presets),
      ai_base_url: ai.ai_base_url || "https://api.deepseek.com/v1",
      ai_api_key_env: ai.ai_api_key_env || "DEEPSEEK_API_KEY",
      live_vendor: inferVendorFromModel(ai.live_ai_model, pModels),
      live_ai_model: ai.live_ai_model || ai.model || "",
      formal_follow_live: Boolean(ai.model && ai.model === ai.live_ai_model),
      formal_vendor: inferVendorFromModel(ai.model, pModels),
      model: ai.model || "",
      exit_ai_model: ai.exit_ai_model || "",
      live_shadow_enabled: ai.live_shadow_enabled !== false,
      live_ai_prompt_mode: ai.live_ai_prompt_mode || "trim",
      live_ai_max_tokens: ai.live_ai_max_tokens ?? 1800,
      live_ai_timeout_sec: ai.live_ai_timeout_sec ?? 20,
      ai_max_tokens: ai.ai_max_tokens ?? 1200,
      ai_timeout_sec: ai.ai_timeout_sec ?? 30,
      ai_fallback_enabled: Boolean(ai.ai_fallback_enabled),
      fb_preset_id: ai.ai_fallback_base_url ? presetFromUrlClient(ai.ai_fallback_base_url, ov?.presets) : "same",
      ai_fallback_base_url: ai.ai_fallback_base_url || "",
      ai_fallback_api_key_env: ai.ai_fallback_api_key_env || "",
      fb_vendor: inferVendorFromModel(ai.ai_fallback_model, fbModels),
      ai_fallback_model: ai.ai_fallback_model || "",
    };
  }

  function sortedVendorsWithQuotas(probeObj, magpieObj) {
    const rawVendors = probeObj?.vendors || [];
    const qMap = new Map();
    for (const v of (magpieObj?.vendors || [])) qMap.set(v.provider, v);
    const items = rawVendors.map((v) => {
      const q = qMap.get(v.vendor);
      const rem = q ? vendorQuotaPct(q) : null;
      const status = accountQuotaTone(rem);
      return {
        ...v,
        quotaStatus: status,
        remainingPct: rem,
        usableAccounts: q?.usable_accounts ?? null,
        totalAccounts: q?.total_accounts ?? null,
      };
    });
    const rank = { ok: 0, low: 1, unknown: 2, exhausted: 3 };
    items.sort((a, b) => {
      // 自动预填沿用探针提供的排序口径，余量标签单独按显示阈值计算。
      const aProbe = qMap.get(a.vendor);
      const bProbe = qMap.get(b.vendor);
      const ra = rank[aProbe?.status] ?? 2;
      const rb = rank[bProbe?.status] ?? 2;
      if (ra !== rb) return ra - rb;
      const remA = aProbe?.best_remaining_pct ?? -1;
      const remB = bProbe?.best_remaining_pct ?? -1;
      return remB - remA;
    });
    return items;
  }

  function vendorOptionText(v) {
    const base = `${v.label} (${v.vendor}) · ${v.count}模型`;
    if (v.quotaStatus === "exhausted") return `${base} · 已耗尽 0%`;
    if (finite(v.remainingPct)) return `${base} · 剩 ${quotaPctText(v.remainingPct)}`;
    return base;
  }

  function modelOptionText(m) {
    const tags = [];
    if (m.is_free) tags.push("免费");
    if (finite(m.context_length) && m.context_length >= 1000) tags.push(`${Math.round(m.context_length / 1000)}K`);
    const idNote = m.name && m.name !== m.id ? `${m.name} [${m.id}]` : m.id;
    return tags.length ? `${idNote} · ${tags.join(" · ")}` : idNote;
  }

  function renderVendorAndModelSelectors(cfgObj) {
    const { prefix, probeObj, magpieObj, vendorVal, modelVal, disabled = false, allowEmptyModel = false, emptyModelLabel = "请先选择备用模型…" } = cfgObj;
    const vendors = sortedVendorsWithQuotas(probeObj, magpieObj);
    const allModels = probeObj?.models || [];
    const disAttr = disabled ? "disabled" : "";
    const curVendorValid = vendorVal === "__all__" || vendors.some((v) => v.vendor === vendorVal);
    const activeVendor = curVendorValid ? vendorVal : (vendors[0]?.vendor || "__all__");
    const filteredModels = activeVendor === "__all__"
      ? allModels
      : (vendors.find((v) => v.vendor === activeVendor)?.models || []);
    const hasExactModel = allModels.some((m) => m.id === modelVal);

    if (!allModels.length) {
      return `
        <div class="field-group">
          <div class="field-label"><span>厂商</span><small style="color:var(--text-mute)">(未能在线拉取)</small></div>
          <select class="hud-select" id="${prefix}-vendor" data-ap-icon="cube" disabled><option value="__all__">未拉取到厂商列表</option></select>
        </div>
        <div class="field-group">
          <div class="field-label"><span>模型 ID（手动输入或刷新探测）</span></div>
          <input class="hud-input" id="${prefix}-model-text" type="text" value="${esc(modelVal)}" placeholder="例如 deepseek-chat" ${disAttr}>
        </div>
      `;
    }

    const vendorOpts = [
      `<option value="__all__" data-ap-title="全部厂商" data-ap-sub="汇总所有可用路由" data-ap-badge="${allModels.length} 模型" data-ap-tone="blue" ${activeVendor === "__all__" ? "selected" : ""}>全部厂商 (${allModels.length} 个模型)</option>`,
      ...vendors.map((v) => {
        const badge = v.quotaStatus === "exhausted"
          ? "已耗尽 0%"
          : (finite(v.remainingPct) ? `剩 ${quotaPctText(v.remainingPct)}` : `${v.count}模型`);
        const tone = v.quotaStatus === "exhausted"
          ? "exhausted"
          : (v.quotaStatus === "low" ? "low" : (v.quotaStatus === "ok" ? "ok" : ""));
        return `<option value="${esc(v.vendor)}" data-ap-title="${esc(v.label)}" data-ap-sub="${esc(`${v.vendor} · ${v.count}模型`)}" data-ap-badge="${esc(badge)}" data-ap-tone="${tone}" ${v.vendor === activeVendor ? "selected" : ""}>${esc(vendorOptionText(v))}</option>`;
      }),
    ].join("");

    const modelList = filteredModels.length ? filteredModels : allModels;
    const modelOpts = [
      ...(allowEmptyModel ? [`<option value="" data-ap-title="${esc(emptyModelLabel)}" data-ap-sub="尚未选择备用路由" ${!modelVal ? "selected" : ""}>${esc(emptyModelLabel)}</option>`] : []),
      ...((modelVal && !hasExactModel) ? [`<option value="${esc(modelVal)}" data-ap-title="${esc(modelVal)}" data-ap-sub="当前已配置模型" data-ap-badge="当前" data-ap-tone="blue" selected>当前配置：${esc(modelVal)}</option>`] : []),
      ...modelList.map((m) => {
        const ctxTxt = finite(m.context_length) && m.context_length >= 1000 ? `${Math.round(m.context_length / 1000)}K` : "";
        const badgeParts = [];
        if (m.is_free) badgeParts.push("免费");
        if (ctxTxt) badgeParts.push(ctxTxt);
        const badge = badgeParts.join(" · ");
        const tone = m.is_free ? "ok" : (ctxTxt ? "blue" : "");
        return `<option value="${esc(m.id)}" data-ap-title="${esc(m.name || m.id)}" data-ap-sub="${esc(m.id)}" data-ap-badge="${esc(badge)}" data-ap-tone="${tone}" ${m.id === modelVal ? "selected" : ""}>${esc(modelOptionText(m))}</option>`;
      }),
    ].join("");

    return `
      <div class="field-group">
        <div class="field-label"><span>模型厂商</span></div>
        <select class="hud-select" id="${prefix}-vendor" data-ap-icon="cube" ${disAttr}>${vendorOpts}</select>
      </div>
      <div class="field-group">
        <div class="field-label"><span>模型选择</span></div>
        <select class="hud-select" id="${prefix}-model" data-ap-icon="layers" ${disAttr}>${modelOpts}</select>
      </div>
    `;
  }

  function vendorQuickPillsHtml(probeObj, magpieObj, activeVendor, targetPrefix) {
    const vendors = sortedVendorsWithQuotas(probeObj, magpieObj);
    const allModels = probeObj?.models || [];
    if (vendors.length <= 1) return "";
    return `
      <div class="vendor-pills-row" role="group" aria-label="快捷切换厂商">
        <button type="button" class="vendor-pill ${activeVendor === "__all__" ? "active" : ""}" data-quick-vendor="${esc(targetPrefix)}:__all__">
          <span>全部</span>
          <span class="vp-pct">${allModels.length}</span>
        </button>
        ${vendors.map((v) => {
          const stCls = v.quotaStatus === "exhausted" ? "exhausted" : (v.quotaStatus === "low" ? "low" : (v.quotaStatus === "ok" ? "ok" : ""));
          const pctTxt = finite(v.remainingPct) ? quotaPctText(v.remainingPct) : `${v.count}款`;
          return `
            <button type="button" class="vendor-pill ${stCls} ${activeVendor === v.vendor ? "active" : ""}" data-quick-vendor="${esc(targetPrefix)}:${esc(v.vendor)}">
              <span class="vp-dot ${stCls}"></span>
              <span>${esc(v.label || v.vendor)}</span>
              <span class="vp-pct">${esc(pctTxt)}</span>
            </button>
          `;
        }).join("")}
      </div>
    `;
  }

  function isSettingsDirty(form, curCfg) {
    if (!form || !curCfg) return false;
    const norm = (v) => String(v ?? "").trim();
    const effectiveFormal = form.formal_follow_live ? form.live_ai_model : form.model;
    const effectiveFbUrl = form.fb_preset_id === "same" ? "" : norm(form.ai_fallback_base_url);
    const effectiveFbKey = form.fb_preset_id === "same" ? "" : norm(form.ai_fallback_api_key_env);
    return (
      norm(form.ai_base_url) !== norm(curCfg.ai_base_url) ||
      norm(form.ai_api_key_env) !== norm(curCfg.ai_api_key_env) ||
      norm(form.live_ai_model) !== norm(curCfg.live_ai_model) ||
      norm(effectiveFormal) !== norm(curCfg.model) ||
      norm(form.exit_ai_model) !== norm(curCfg.exit_ai_model) ||
      Boolean(form.live_shadow_enabled) !== (curCfg.live_shadow_enabled !== false) ||
      norm(form.live_ai_prompt_mode || "trim") !== norm(curCfg.live_ai_prompt_mode || "trim") ||
      Number(form.live_ai_max_tokens) !== Number(curCfg.live_ai_max_tokens ?? 1800) ||
      Number(form.live_ai_timeout_sec) !== Number(curCfg.live_ai_timeout_sec ?? 20) ||
      Number(form.ai_max_tokens) !== Number(curCfg.ai_max_tokens ?? 1200) ||
      Number(form.ai_timeout_sec) !== Number(curCfg.ai_timeout_sec ?? 30) ||
      Boolean(form.ai_fallback_enabled) !== Boolean(curCfg.ai_fallback_enabled) ||
      effectiveFbUrl !== norm(curCfg.ai_fallback_base_url) ||
      effectiveFbKey !== norm(curCfg.ai_fallback_api_key_env) ||
      norm(form.ai_fallback_model) !== norm(curCfg.ai_fallback_model)
    );
  }

  let _activeApDropdown = null;

  function closeAppleDropdown() {
    const st = _activeApDropdown;
    if (!st) return;
    _activeApDropdown = null;
    if (st.scrollRaf) cancelAnimationFrame(st.scrollRaf);
    st.popover.removeEventListener("wheel", st.onWheel);
    st.popover.remove();
    st.trigger.classList.remove("open");
    st.trigger.setAttribute("aria-expanded", "false");
    document.removeEventListener("mousedown", st.onDocDown, true);
    document.removeEventListener("keydown", st.onKeyDown, true);
    window.removeEventListener("resize", st.onCloseEnv);
    window.removeEventListener("scroll", st.onScrollEnv, true);
  }

  function enhanceAppleSelects(root) {
    if (!root) return;
    root.querySelectorAll("select").forEach((sel) => {
      if (sel.dataset.apBound === "1") {
        if (typeof sel._apSync === "function") sel._apSync();
        return;
      }
      sel.dataset.apBound = "1";
      const isCompact = sel.classList.contains("hist-select") || sel.dataset.pushRole === "test-channel";
      const wrap = document.createElement("div");
      wrap.className = `ap-sel ${isCompact ? "compact" : ""}`;
      sel.parentNode.insertBefore(wrap, sel);
      wrap.appendChild(sel);
      sel.classList.add("ap-sel-native");
      sel.setAttribute("tabindex", "-1");
      sel.setAttribute("aria-hidden", "true");

      const trigger = document.createElement("button");
      trigger.type = "button";
      trigger.className = "ap-sel-trigger";
      trigger.setAttribute("aria-haspopup", "listbox");
      trigger.setAttribute("aria-expanded", "false");
      wrap.appendChild(trigger);

      const getMeta = (opt) => {
        if (!opt) return { title: "--", sub: "", badge: "", tone: "" };
        return {
          title: opt.dataset.apTitle || opt.textContent.trim() || "--",
          sub: opt.dataset.apSub || "",
          badge: opt.dataset.apBadge || "",
          tone: opt.dataset.apTone || "",
        };
      };

      const typeIcon = sel.dataset.apIcon ? `<svg class="work-icon select-type-icon" aria-hidden="true" focusable="false" pointer-events="none"><use href="/static/vendor/settings-icons.svg?v=54.1#${esc(sel.dataset.apIcon)}"></use></svg>` : "";
      const syncTrigger = () => {
        trigger.disabled = Boolean(sel.disabled);
        const opt = sel.options[sel.selectedIndex] || sel.options[0];
        const m = getMeta(opt);
        trigger.innerHTML = `
          ${typeIcon}<span class="ap-sel-val">
            <span class="ap-sel-title">${esc(m.title)}</span>
            ${!isCompact && m.sub ? `<span class="ap-sel-sub">${esc(m.sub)}</span>` : ""}
          </span>
          <span class="ap-sel-right">
            ${m.badge ? `<span class="ap-sel-badge ${esc(m.tone)}">${esc(m.badge)}</span>` : ""}
            <svg class="ap-sel-chev" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 6l4 4 4-4"/></svg>
          </span>
        `;
      };
      syncTrigger();
      sel._apSync = syncTrigger;

      const openPopover = () => {
        if (sel.disabled) return;
        const wasSame = _activeApDropdown && _activeApDropdown.select === sel;
        closeAppleDropdown();
        if (wasSame) return;

        const opts = [...sel.options];
        const popover = document.createElement("div");
        popover.className = "ap-sel-popover";
        popover.setAttribute("role", "listbox");
        const showSearch = opts.length >= 9;
        popover.innerHTML = `
          ${showSearch ? `<div class="ap-sel-search-wrap"><input type="search" class="ap-sel-search" placeholder="搜索厂商、模型名或 ID…" aria-label="过滤选项"></div>` : ""}
          <div class="ap-sel-list"></div>
        `;
        document.body.appendChild(popover);

        const searchWrap = popover.querySelector(".ap-sel-search-wrap");
        const listEl = popover.querySelector(".ap-sel-list");
        const searchEl = popover.querySelector(".ap-sel-search");
        let focusIdx = -1;
        let hasNavigated = false;

        const positionPopover = () => {
          const rect = trigger.getBoundingClientRect();
          const popW = Math.min(window.innerWidth - 16, Math.max(rect.width, isCompact ? 176 : 296));
          const left = Math.max(8, Math.min(rect.left, window.innerWidth - popW - 8));
          popover.style.width = `${popW}px`;
          popover.style.left = `${left}px`;

          const searchH = searchWrap ? searchWrap.offsetHeight : 0;
          const naturalH = Math.min(410, Math.max(76, searchH + listEl.scrollHeight + 4));
          const spaceBelow = window.innerHeight - rect.bottom - 10;
          const spaceAbove = rect.top - 10;
          const openUp = spaceBelow < Math.min(naturalH, 280) && spaceAbove > spaceBelow;
          const availH = Math.max(132, Math.min(410, window.innerHeight - 24, openUp ? spaceAbove : spaceBelow));
          popover.style.maxHeight = `${availH}px`;

          const actualH = Math.min(naturalH, availH);
          if (openUp) {
            popover.style.top = `${Math.max(8, rect.top - actualH - 6)}px`;
          } else {
            popover.style.top = `${Math.min(window.innerHeight - actualH - 8, rect.bottom + 6)}px`;
          }
        };

        const pickOption = (optVal) => {
          const changed = sel.value !== optVal;
          sel.value = optVal;
          syncTrigger();
          sel._apSync = syncTrigger;
          closeAppleDropdown();
          if (changed) sel.dispatchEvent(new Event("change", { bubbles: true }));
        };

        const renderList = (query = "") => {
          const q = query.trim().toLowerCase();
          const filtered = opts.filter((o) => {
            if (!q) return true;
            const m = getMeta(o);
            return `${m.title} ${m.sub} ${m.badge} ${o.value}`.toLowerCase().includes(q);
          });
          if (!filtered.length) {
            listEl.innerHTML = `<div class="ap-sel-empty">无匹配项</div>`;
            focusIdx = -1;
            positionPopover();
            return;
          }
          listEl.innerHTML = filtered.map((o) => {
            const m = getMeta(o);
            const isSel = o.value === sel.value;
            const cls = [
              "ap-sel-opt",
              isSel ? "selected" : "",
              m.tone === "exhausted" ? "exhausted" : "",
            ].filter(Boolean).join(" ");
            return `
              <button type="button" class="${cls}" data-ap-val="${esc(o.value)}" role="option" aria-selected="${isSel ? "true" : "false"}">
                <span class="ap-sel-opt-main">
                  <span class="ap-sel-title">${esc(m.title)}</span>
                  ${m.sub ? `<span class="ap-sel-opt-sub">${esc(m.sub)}</span>` : ""}
                </span>
                <span class="ap-sel-opt-right">
                  ${m.badge ? `<span class="ap-sel-badge ${esc(m.tone)}">${esc(m.badge)}</span>` : ""}
                  <svg class="ap-sel-check" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3.5 8.5l3 3 6-6.5"/></svg>
                </span>
              </button>
            `;
          }).join("");

          const btns = [...listEl.querySelectorAll(".ap-sel-opt")];
          focusIdx = Math.max(0, btns.findIndex((b) => b.classList.contains("selected")));
          positionPopover();
          if (btns[focusIdx]) btns[focusIdx].scrollIntoView({ block: "nearest" });
        };
        renderList("");

        trigger.classList.add("open");
        trigger.setAttribute("aria-expanded", "true");
        if (searchEl) searchEl.focus({ preventScroll: true });

        listEl.addEventListener("click", (ev) => {
          const btn = ev.target.closest("[data-ap-val]");
          if (btn) pickOption(btn.dataset.apVal);
        });
        listEl.addEventListener("mousemove", () => {
          listEl.querySelectorAll(".ap-sel-opt.focused").forEach((b) => b.classList.remove("focused"));
        });
        if (searchEl) {
          searchEl.addEventListener("input", () => {
            hasNavigated = false;
            renderList(searchEl.value);
          });
        }

        const onWheel = (ev) => {
          // 阻止滚轮触顶/触底时向背后 .modal-body 链式溢出，避免弹窗滚动误关下拉菜单
          ev.stopPropagation();
          const canScroll = listEl.scrollHeight > listEl.clientHeight + 1;
          if (!listEl.contains(ev.target)) {
            ev.preventDefault();
            if (canScroll && ev.deltaY) listEl.scrollTop += ev.deltaY;
            return;
          }
          if (!canScroll) {
            ev.preventDefault();
            return;
          }
          const atTop = listEl.scrollTop <= 0 && ev.deltaY < 0;
          const atBottom = listEl.scrollTop + listEl.clientHeight >= listEl.scrollHeight - 1 && ev.deltaY > 0;
          if (atTop || atBottom) {
            ev.preventDefault();
          }
        };
        popover.addEventListener("wheel", onWheel, { passive: false });

        const moveFocus = (delta) => {
          const btns = [...listEl.querySelectorAll(".ap-sel-opt")];
          if (!btns.length) return;
          hasNavigated = true;
          btns.forEach((b) => b.classList.remove("focused"));
          focusIdx = (focusIdx + delta + btns.length) % btns.length;
          btns[focusIdx].classList.add("focused");
          btns[focusIdx].scrollIntoView({ block: "nearest" });
        };

        const onDocDown = (ev) => {
          if (popover.contains(ev.target) || trigger.contains(ev.target)) return;
          closeAppleDropdown();
        };
        const onKeyDown = (ev) => {
          if (ev.key === "Escape") {
            ev.preventDefault();
            ev.stopPropagation();
            closeAppleDropdown();
            trigger.focus({ preventScroll: true });
            return;
          }
          if (ev.key === "ArrowDown") { ev.preventDefault(); moveFocus(1); return; }
          if (ev.key === "ArrowUp") { ev.preventDefault(); moveFocus(-1); return; }
          if (ev.key === "Enter" && (document.activeElement !== trigger || hasNavigated)) {
            const btns = [...listEl.querySelectorAll(".ap-sel-opt")];
            if (focusIdx >= 0 && btns[focusIdx]) {
              ev.preventDefault();
              ev.stopPropagation();
              pickOption(btns[focusIdx].dataset.apVal);
            }
          }
        };
        const onCloseEnv = () => closeAppleDropdown();
        const stateRef = {
          select: sel, trigger, popover,
          onDocDown, onKeyDown, onCloseEnv, onScrollEnv: null, onWheel, scrollRaf: 0,
        };
        const onScrollEnv = (ev) => {
          if (popover.contains(ev.target)) return;
          const t = ev.target;
          const isContainer = t && t.nodeType === 1 && t.contains(trigger);
          const isWindowScroll = t === document || t === document.documentElement || t === window;
          if (!isContainer && !isWindowScroll) return;
          if (!stateRef.scrollRaf) {
            stateRef.scrollRaf = requestAnimationFrame(() => {
              stateRef.scrollRaf = 0;
              if (!_activeApDropdown || _activeApDropdown !== stateRef) return;
              const r = trigger.getBoundingClientRect();
              if (r.width === 0) {
                closeAppleDropdown();
                return;
              }
              if (isContainer) {
                const cRect = t.getBoundingClientRect();
                if (r.bottom < cRect.top + 8 || r.top > cRect.bottom - 8) {
                  closeAppleDropdown();
                  return;
                }
              } else if (r.bottom < 8 || r.top > window.innerHeight - 8) {
                closeAppleDropdown();
                return;
              }
              positionPopover();
            });
          }
        };
        stateRef.onScrollEnv = onScrollEnv;

        _activeApDropdown = stateRef;
        document.addEventListener("mousedown", onDocDown, true);
        document.addEventListener("keydown", onKeyDown, true);
        window.addEventListener("resize", onCloseEnv);
        window.addEventListener("scroll", onScrollEnv, true);
      };

      trigger.addEventListener("click", openPopover);
      trigger.addEventListener("keydown", (ev) => {
        if ((ev.key === "ArrowDown" || ev.key === "ArrowUp" || ev.key === " ") && !(_activeApDropdown && _activeApDropdown.select === sel)) {
          ev.preventDefault();
          openPopover();
        }
      });
      sel.addEventListener("change", syncTrigger);
    });
  }

  let settingsLoadingTimer = null;

  async function loadLlmOverview(opts = {}) {
    const st = app.settings;
    const requestId = ++st.requestId;
    st.loading = true;
    clearTimeout(settingsLoadingTimer);
    const bodyEl = $("settings-body");
    if (opts.renderLoading) renderSettingsModal();
    else if (bodyEl) {
      settingsLoadingTimer = setTimeout(() => bodyEl.classList.add("is-soft-loading"), 160);
    }
    const f = st.form;
    const params = new URLSearchParams({ period: st.period || "today" });
    if (f && !opts.useServerActive) {
      if (f.ai_base_url) params.set("base_url", f.ai_base_url);
      if (f.ai_api_key_env) params.set("api_key_env", f.ai_api_key_env);
      params.set("fallback_base_url", f.fb_preset_id === "same" ? "" : (f.ai_fallback_base_url || ""));
      params.set("fallback_api_key_env", f.ai_fallback_api_key_env || "");
    }
    try {
      const response = await fetch(`/api/llm/overview?${params.toString()}`, { cache: "no-store" });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const ov = await response.json();
      if (requestId !== st.requestId) return;
      st.overview = ov;
      st.lastOverviewPeriod = params.get("period");
      st.probeError = "";
      syncSettingsFormFromOverview(ov, Boolean(opts.resetForm));
      // 若切换服务源后原有选中模型不在新列表且需要自动贴合首个可用模型
      if (opts.autoPickFirst && ov?.probe?.models?.length && st.form) {
        const vendors = sortedVendorsWithQuotas(ov.probe, ov.magpie);
        const firstVendor = vendors[0];
        const firstModel = firstVendor?.models?.[0]?.id || ov.probe.models[0].id;
        if (!ov.probe.models.some((m) => m.id === st.form.live_ai_model)) {
          st.form.live_vendor = firstVendor?.vendor || "__all__";
          st.form.live_ai_model = firstModel;
          if (st.form.formal_follow_live) {
            st.form.formal_vendor = st.form.live_vendor;
            st.form.model = firstModel;
          }
        }
      }
      if (opts.autoPickFbFirst && st.form) {
        const fbProbe = ov?.fallback_probe || ov?.probe;
        if (fbProbe?.models?.length && !fbProbe.models.some((m) => m.id === st.form.ai_fallback_model)) {
          const vds = sortedVendorsWithQuotas(fbProbe, ov.magpie);
          const v0 = vds[0];
          st.form.fb_vendor = v0?.vendor || "__all__";
          st.form.ai_fallback_model = v0?.models?.[0]?.id || fbProbe.models[0].id;
        }
      }
    } catch (e) {
      if (requestId === st.requestId) st.probeError = `探测失败：${e.message}`;
    } finally {
      if (requestId === st.requestId) {
        clearTimeout(settingsLoadingTimer);
        $("settings-body")?.classList.remove("is-soft-loading");
        st.loading = false;
        renderSettingsModal();
      }
    }
  }

  function appleSwitchHtml(id, labelText, checked) {
    return `
      <label class="apple-switch">
        <input type="checkbox" class="apple-switch-input" id="${id}" ${checked ? "checked" : ""}>
        <span class="apple-switch-track"></span>
        <span>${esc(labelText)}</span>
      </label>
    `;
  }

  function formatResetTime(isoStr) {
    if (!isoStr) return "";
    const dt = new Date(isoStr);
    if (Number.isNaN(dt.getTime())) return "";
    const now = new Date();
    const diffMs = dt.getTime() - now.getTime();
    const hh = String(dt.getHours()).padStart(2, "0");
    const mm = String(dt.getMinutes()).padStart(2, "0");
    if (diffMs > 0 && diffMs < 12 * 3600 * 1000) {
      const h = Math.floor(diffMs / 3600000);
      const m = Math.floor((diffMs % 3600000) / 60000);
      return h > 0 ? `${h}h${m}m 后重置` : `${m}m 后重置`;
    }
    const sameDay = dt.getFullYear() === now.getFullYear() && dt.getMonth() === now.getMonth() && dt.getDate() === now.getDate();
    if (sameDay) return `${hh}:${mm} 重置`;
    return `${dt.getMonth() + 1}/${dt.getDate()} ${hh}:${mm} 重置`;
  }

  function formatWinName(name) {
    const raw = String(name || "").trim();
    const low = raw.toLowerCase();
    if (low === "5 hours" || low === "5h") return "5小时限额";
    if (low === "7 days" || low === "weekly" || low === "7d") return "7天总限额";
    if (low === "total credits") return "总积分池";
    if (low === "extra credits") return "加赠积分";
    if (low === "credits") return "基础积分";
    return raw || "额度窗口";
  }

  function normalizedQuotaPct(value) {
    if (typeof value === "string" && value.trim() !== "") value = Number(value);
    return finite(value) && value >= 0 && value <= 100 ? value : null;
  }

  function accountQuotaPct(acc) {
    if (acc.error) return null;
    const reported = normalizedQuotaPct(acc.remaining_pct);
    if (reported !== 0 && reported !== 70 && reported !== 100) return reported;

    // 探针汇总只留一位小数。原始窗口的选取顺序与 _pick_account_remaining 相同。
    const windows = (acc.windows || []).map(w => ({
      name: String(w.name || "").trim().toLowerCase(),
      pct: normalizedQuotaPct(w.remaining),
    })).filter(w => w.pct !== null);
    const preferred = ["total credits", "总积分", "令牌用量"]
      .map(name => windows.find(w => w.name === name)).find(Boolean);
    const raw = preferred?.pct ?? Math.min(...windows.map(w => w.pct));
    if (Math.abs(raw - reported) > 0.05 + 100 * Number.EPSILON) return reported;
    return reported === 0 || raw < reported ? raw : reported;
  }

  function quotaPctText(pct) {
    if (pct === null) return "—";
    for (const precision of [1, 2]) {
      const rounded = Number(pct.toFixed(precision));
      if ((rounded === 0 && pct > 0) || (rounded === 70 && pct < 70) || (rounded === 100 && pct < 100)) continue;
      return `${rounded}%`;
    }
    if (pct < 1) return "<0.01%";
    return pct < 70 ? "<70%" : "<100%";
  }

  function quotaVendorMark(v) {
    const shortNames = {mobileclaw: "MC", marvis: "M", qoder: "Q", "qoder-cn": "Q", codex: "CX", codearts: "CA",
      trae: "T", "trae-cn": "T", workbuddy: "WB", "workbuddy-ai": "WB", deepseek: "DS", openai: "OA"};
    const provider = String(v.provider || "").toLowerCase();
    if (Object.hasOwn(shortNames, provider)) return shortNames[provider];
    return Array.from(provider || v.name || "—").slice(0, 2).join("").toUpperCase();
  }

  function accountQuotaTone(pct, error) {
    if (error || normalizedQuotaPct(pct) === null) return "unknown";
    if (Number(pct) === 0) return "exhausted";
    return Number(pct) < 70 ? "low" : "ok";
  }

  function vendorQuotaPct(v) {
    const accounts = v.accounts || [];
    if (!accounts.length) return normalizedQuotaPct(v.best_remaining_pct);
    // 登录失败时探针用 0 占位，只有成功读取的账号才能提供额度读数。
    const readings = accounts.map(accountQuotaPct).filter(pct => pct !== null);
    return readings.length ? Math.max(...readings) : null;
  }

  function vendorQuotaTone(v) {
    return accountQuotaTone(vendorQuotaPct(v));
  }

  function quotaRingSvg(pct, cls) {
    const label = quotaPctText(pct);
    const radius = 20;
    const circumference = 2 * Math.PI * radius;
    return `
      <div class="quota-ring-box ${cls}" role="img" aria-label="${pct === null ? "暂无额度读数" : `最高剩余 ${esc(label)}`}">
        <svg class="quota-ring-svg" viewBox="0 0 52 52" aria-hidden="true">
          <circle class="quota-ring-bg" cx="26" cy="26" r="${radius}"></circle>
          ${pct > 0 ? `<circle class="quota-ring-fg ${cls}" cx="26" cy="26" r="${radius}"
            stroke-dasharray="${circumference}" stroke-dashoffset="${circumference * (1 - pct / 100)}"></circle>` : ""}
          ${pct === 0 ? `<circle class="quota-ring-zero" cx="46" cy="26" r="2.25" fill="var(--sys-red)"></circle>` : ""}
        </svg>
        <div class="quota-ring-pct">${esc(label)}</div>
      </div>
    `;
  }

  function renderAppleTrendCard(title, subtitle, rows, mode = "magpie") {
    const list = (rows || []).slice(-10);
    if (!list.length) {
      return `
        <div class="trend-card">
          <div class="trend-head">
            <span class="settings-sec-title">${esc(title)}</span>
            <span class="hud-sub">${esc(subtitle)}</span>
          </div>
          <div class="hud-sub" style="padding:28px 0;text-align:center;">暂无可绘制的历史趋势样本</div>
        </div>
      `;
    }
    const items = list.map((r) => {
      if (mode === "magpie") {
        const inp = Number(r.input || 0);
        const cache = Number(r.cache_read || 0);
        const out = Number(r.output || 0);
        const tot = Math.max(1, inp + cache + out);
        const realTot = inp + cache + out;
        return {
          label: String(r.label || "--"),
          calls: Number(r.calls || 0),
          errors: Number(r.errors || 0),
          cache,
          input: inp,
          output: out,
          total: realTot,
          tip: `${r.label || "--"} · ${r.calls || 0}次 · 总 ${fmtTok(realTot)} (新${fmtTok(inp)} / 缓存${fmtTok(cache)} / 出${fmtTok(out)})${r.errors ? ` · 报错${r.errors}` : ""}${finite(r.cost) && r.cost > 0 ? ` · $${Number(r.cost).toFixed(2)}` : ""}`,
          _norm: tot,
        };
      }
      const inp = Number(r.prompt_tokens || 0);
      const cache = Number(r.cache_hit_tokens || 0);
      const uncachedInp = Math.max(0, inp - cache);
      const out = Number(r.completion_tokens || 0);
      const realTot = Number(r.total_tokens || (inp + out));
      return {
        label: String(r.date || "--").slice(5),
        calls: Number(r.calls || 0),
        errors: Number(r.errors || 0),
        cache,
        input: uncachedInp,
        output: out,
        total: realTot,
        tip: `${r.date || "--"} · ${r.calls || 0}次 · 总 ${fmtTok(realTot)} (入${fmtTok(inp)} / 命中${fmtTok(cache)} / 出${fmtTok(out)})${r.errors ? ` · 报错${r.errors}` : ""} · 均耗${Math.round(r.avg_ms || 0)}ms`,
        _norm: Math.max(1, cache + uncachedInp + out),
      };
    });

    const maxTot = Math.max(1, ...items.map((x) => x.total));
    const latestItem = items[items.length - 1];
    return `
      <div class="trend-card">
        <div class="trend-head">
          <span class="settings-sec-title">${esc(title)}</span>
          <span class="hud-sub">${esc(subtitle)}</span>
        </div>
        <div class="trend-summary-bar" data-trend-readout>${esc(latestItem?.tip || "--")}</div>
        <div class="trend-chart-host">
          <div class="trend-mid-line"></div>
          ${items.map((it, idx) => {
            const hPct = it.total > 0 ? Math.max(6, Math.round((it.total / maxTot) * 100)) : 2;
            const cPct = Math.round((it.cache / it._norm) * hPct);
            const iPct = Math.round((it.input / it._norm) * hPct);
            const oPct = Math.max(it.output > 0 ? 3 : 0, hPct - cPct - iPct);
            const isLast = idx === items.length - 1;
            return `
              <div class="trend-col ${isLast ? "active" : ""}" data-trend-tip="${esc(it.tip)}" title="${esc(it.tip)}">
                ${it.errors > 0 ? `<span class="trend-err-dot" title="报错 ${it.errors}"></span>` : ""}
                <div class="trend-bar-slot">
                  ${oPct > 0 ? `<div class="trend-seg output" style="height:${oPct}%"></div>` : ""}
                  ${iPct > 0 ? `<div class="trend-seg input" style="height:${iPct}%"></div>` : ""}
                  ${cPct > 0 ? `<div class="trend-seg cache" style="height:${cPct}%"></div>` : ""}
                </div>
                <span class="trend-axis-label">${esc(it.label)}</span>
              </div>
            `;
          }).join("")}
        </div>
      </div>
    `;
  }

  function renderSettingsModelsTab(ov) {
    const f = app.settings.form;
    const cur = ov?.ai_cfg || {};
    const presets = ov?.presets || [];
    const mag = ov?.magpie || {};
    const probe = ov?.probe || {};
    const fbProbe = ov?.fallback_probe || probe;
    const br = ov?.breaker || app.data?.live_ai?.breaker || {};
    const envKeys = ov?.env_keys || [];
    const fo = cur.ai_failover_last;
    const dirty = isSettingsDirty(f, cur);
    const icon = (name, extraClass = "") => `<svg class="work-icon${extraClass ? ` ${extraClass}` : ""}" aria-hidden="true" focusable="false" pointer-events="none"><use href="/static/vendor/settings-icons.svg?v=54.1#${name}"></use></svg>`;

    const probeBadge = $("settings-probe-badge");
    if (probeBadge) {
      probeBadge.textContent = mag.available
        ? `本机 Magpie v${mag.version || "?"} 在线 · ${mag.models_count || probe.models?.length || 0} 个模型`
        : (probe.ok ? `已连入 ${probe.models?.length || 0} 个模型` : (probe.error || "端点未连接"));
    }

    const fn = fo?.notify || {};
    const fnState = String(fn.state || "pending");
    let fnText = "告警发送中";
    if (fnState === "delivered") fnText = `告警已送达${fn.sent_at ? `（${String(fn.sent_at).slice(5, 16)}）` : ""}`;
    else if (fnState === "in_app_only") fnText = "未配置外部推送，仅页面提示";
    else if (fnState === "failed") {
      fnText = `告警发送失败${fn.attempts ? `（第 ${fn.attempts} 次）` : ""}`;
      if (fn.last_error) fnText += `：${String(fn.last_error).slice(0, 80)}`;
    }
    const foHtml = fo ? `
      <div class="settings-alert settings-failover ${fnState === "failed" ? "danger" : ""}">
        <details><summary>${icon("arrows", "failover-icon")}<b>已切换至备用模型</b><span>${esc(fnText)}</span></summary>
          <div class="failover-detail"><time>${esc(fo.ts || "--")}</time> · ${esc(fo.from_live_model || fo.from_model || "--")} → ${esc(fo.to_model || "--")}<br>${esc(fo.reason || "--")}</div>
        </details>
        <span class="settings-alert-actions">
          <button type="button" class="hud-btn-mini" id="btn-retry-ai-notice">${icon("arrows")}重发告警</button>
          <button type="button" class="hud-btn-mini" id="btn-restore-primary">${icon("repeat")}切回原主模型</button>
        </span>
      </div>
    ` : "";

    const envSelectOptions = (selectedEnv) => {
      const has = envKeys.some((k) => k.name === selectedEnv);
      const extra = (selectedEnv && !has) ? [{ name: selectedEnv, configured: false }] : [];
      return [...extra, ...envKeys].map((k) => {
        const badge = k.configured ? "已配置" : "未配置";
        return `<option value="${esc(k.name)}" data-ap-title="${esc(k.name)}" data-ap-badge="${badge}" data-ap-tone="${k.configured ? "ok" : ""}" ${k.name === selectedEnv ? "selected" : ""}>${esc(k.name)}（${badge}）</option>`;
      }).join("");
    };

    const showPrimaryDetail = f.preset_id !== "magpie";
    const fbSame = f.fb_preset_id === "same";
    const showFbDetail = !fbSame && f.fb_preset_id !== "magpie";

    const testRes = app.settings.testRes;
    const testBanner = testRes ? `
      <div class="settings-alert ${testRes.ok ? "ok" : "danger"}">
        ${icon(testRes.ok ? "check" : "info")}<span>${testRes.ok
          ? `模型 <b>${esc(testRes.model)}</b> 连通正常 · 耗时 <b>${testRes.ms}ms</b> · ${testRes.json_ok ? "JSON 协议校验通过" : "回复非严格JSON"} · Token ${testRes.tokens?.total_tokens ?? "--"}`
          : `模型 <b>${esc(testRes.model || "--")}</b> 测试失败（${testRes.ms ?? 0}ms）：${esc(testRes.error || "未知错误")}`}</span>
      </div>
    ` : "";

    const fbBanner = app.settings.feedback ? `
      <div class="settings-alert ${app.settings.feedback.level || "ok"}">
        ${icon(app.settings.feedback.level === "ok" ? "check" : "info")}<span>${esc(app.settings.feedback.text)}</span>
      </div>
    ` : "";

    const liveTone = cur.live_shadow_enabled === false ? "idle" : (cur.ai_api_key_ready ? "ok" : "warn");
    const liveStatus = {ok: "已启用", warn: "待配置凭据", idle: "已停用"}[liveTone];
    const fallbackTone = br.tripped ? "danger" : !cur.ai_fallback_enabled ? "idle"
      : (cur.ai_fallback_key_ready ? "ok" : "warn");
    const fallbackStatus = {danger: "熔断保护中", idle: "遇到限流暂停并弹提醒", warn: "备用凭据未就绪", ok: "限流即自动热切"}[fallbackTone];
    const fbTargetLabel = cur.ai_fallback_enabled
      ? (cur.ai_fallback_model || "未指定具体模型")
      : "未开启自动切备（仅熔断告警）";
    const activeGatewayLabel = presets.find((p) => p.id === (cur.preset_id || f.preset_id))?.label || cur.ai_base_url || "--";

    const pickedVendorQuota = (mag.vendors || []).find((v) => v.provider === f.live_vendor);
    const pickedRemaining = pickedVendorQuota ? vendorQuotaPct(pickedVendorQuota) : null;
    const liveHintHtml = pickedVendorQuota ? `
      <div class="vendor-live-hint">
        ${icon("info")}<span>当前选中厂商 <b>${esc(pickedVendorQuota.name || pickedVendorQuota.provider)}</b> · 账号 <b>${pickedVendorQuota.usable_accounts}/${pickedVendorQuota.total_accounts}</b> 可用 · 最高余量 <b>${pickedRemaining !== null ? esc(quotaPctText(pickedRemaining)) : "暂无读数"}</b></span>
        <button type="button" class="hud-btn-mini" data-goto-quota-tab>查看账户详情 →</button>
      </div>
    ` : "";

    return `
      <section class="settings-route" aria-label="当前生效的模型"><h4>${icon("layers")}当前模型</h4>
      <div class="route-flow">
        <button type="button" class="route-node role-live status-${liveTone} active clickable" data-route-jump="sec-live-routing" title="查看实时影子模型配置">
          ${icon("cube", "route-role-icon")}
          <div class="route-node-k">
            <span class="route-dot ${liveTone}"></span>
            <span>实时影子 AI</span>
          </div>
          <div class="route-node-v">${esc(cur.live_ai_model || "--")}</div>
          <div class="route-node-s"><span class="route-health status-${liveTone}">${liveStatus}</span> · ${esc(activeGatewayLabel)}${liveTone === "warn" ? "" : (cur.ai_api_key_ready ? " · 凭据就绪" : " · 缺密钥")}</div>
        </button>
        <button type="button" class="route-node role-formal clickable" data-route-jump="sec-formal-routing" title="查看正式裁判模型配置">
          ${icon("repeat", "route-role-icon")}
          <div class="route-node-k">
            <span class="route-dot blue"></span>
            <span>正式规则裁判</span>
          </div>
          <div class="route-node-v">${esc(cur.model || "--")}</div>
          <div class="route-node-s">${cur.model === cur.live_ai_model ? "跟随影子主模型" : "独立跨模型核验"}</div>
        </button>
        <button type="button" class="route-node role-fallback status-${fallbackTone} clickable ${cur.ai_fallback_enabled ? "fb-on" : ""}" data-route-jump="sec-fallback-routing" title="查看备用路由配置">
          ${icon("zap", "route-role-icon")}
          <div class="route-node-k">
            <span class="route-dot ${fallbackTone}"></span>
            <span>故障切换 · ${cur.ai_fallback_enabled ? "自动" : "手动"}</span>
          </div>
          <div class="route-node-v">${esc(fbTargetLabel)}</div>
          <div class="route-node-s status-${fallbackTone}">${fallbackStatus}</div>
        </button>
      </div>
      ${br.tripped ? `<button type="button" class="hud-btn-mini" data-action="reset-breaker">${icon("repeat")}重置熔断（剩余 ${Math.ceil(br.remaining_sec || 0)} 秒）</button>` : ""}
      </section>
      ${foHtml}

      <section class="settings-section" id="sec-live-routing">
        <div class="settings-sec-head">
          <h4 class="settings-sec-title">${icon("workflow")}主模型路由</h4>
          <span class="hud-sub">${probe.ok ? `已读到 ${probe.models?.length || 0} 个可用模型` : esc(probe.error || "等待探测")}</span>
        </div>
        <div class="settings-grid-2">
          <div class="field-group">
            <div class="field-label"><span>服务源 / 网关</span></div>
            <select class="hud-select" id="set-preset" data-ap-icon="server">
              ${presets.map((p) => {
                const isMag = p.id === "magpie";
                const mCnt = mag.models_count || probe.models?.length || 0;
                const badge = isMag ? (mag.available ? `在线 ${mCnt}模型` : "未连接") : "";
                const tone = isMag && mag.available ? "ok" : "";
                return `<option value="${esc(p.id)}" data-ap-title="${esc(p.label)}" data-ap-sub="${esc(p.base_url || "自定义端点")}" data-ap-badge="${esc(badge)}" data-ap-tone="${tone}" ${p.id === f.preset_id ? "selected" : ""}>${esc(p.label)}${isMag && mag.available ? ` · 在线(${mCnt})` : ""}</option>`;
              }).join("")}
            </select>
          </div>
          <div class="field-group">
            <div class="field-label"><span>网关说明</span></div>
            <div class="hud-sub" style="padding:8px 4px;">${esc(presets.find((p) => p.id === f.preset_id)?.desc || "")}</div>
          </div>
        </div>

        ${showPrimaryDetail ? `
          <div class="settings-grid-2">
            <div class="field-group">
              <div class="field-label"><span>OpenAI 兼容 Base URL</span></div>
              <input class="hud-input" id="set-base-url" type="url" value="${esc(f.ai_base_url)}" placeholder="https://api.deepseek.com/v1">
            </div>
            <div class="field-group">
              <div class="field-label"><span>读取 .env 密钥变量名（仅选变量名，绝不回传密钥）</span></div>
              <select class="hud-select" id="set-api-key-env">${envSelectOptions(f.ai_api_key_env)}</select>
            </div>
          </div>
        ` : ""}

        ${vendorQuickPillsHtml(probe, mag, f.live_vendor, "set-live")}

        <div class="settings-grid-2">
          ${renderVendorAndModelSelectors({
            prefix: "set-live",
            probeObj: probe,
            magpieObj: mag,
            vendorVal: f.live_vendor,
            modelVal: f.live_ai_model,
          })}
        </div>

        ${liveHintHtml}
      </section>

      <section class="settings-section formal-routing" id="sec-formal-routing">
        <div class="settings-sec-head">
          <h4 class="settings-sec-title">${icon("shield-check")}正式裁判</h4>
          ${appleSwitchHtml("set-formal-follow", "沿用影子模型", f.formal_follow_live)}
        </div>
        ${!f.formal_follow_live ? `
          <div class="settings-grid-2">
            ${renderVendorAndModelSelectors({
              prefix: "set-formal",
              probeObj: probe,
              magpieObj: mag,
              vendorVal: f.formal_vendor,
              modelVal: f.model,
            })}
          </div>
        ` : ""}
        <div class="field-group" style="margin-top:6px;">
          <label class="field-label" for="set-exit-ai-model">持仓 AI 出场复核模型</label>
          <div class="settings-model-input">
            ${icon("layers", "select-type-icon")}
            <input class="hud-input" id="set-exit-ai-model" type="text" value="${esc(f.exit_ai_model || "")}" placeholder="留空沿用正式裁判">
          </div>
        </div>
      </section>

      <section class="settings-section" id="sec-fallback-routing">
        <div class="settings-sec-head">
          <h4 class="settings-sec-title">${icon("zap")}故障切换</h4>
          ${appleSwitchHtml("set-fb-enabled", "自动启用备用模型", f.ai_fallback_enabled)}
        </div>
        <div class="hud-sub">遇到限流、额度耗尽或连续熔断时，${f.ai_fallback_enabled ? "切换到下方指定模型并发送通知。" : "暂停调用并提醒，由你手动切换。"}</div>
        ${f.ai_fallback_enabled ? `
          <div class="settings-grid-2">
            <div class="field-group">
              <div class="field-label"><span>备用服务源</span></div>
              <select class="hud-select" id="set-fb-preset" data-ap-icon="server">
                <option value="same" data-ap-title="同主服务源" data-ap-sub="如 Magpie 内切其他厂商" data-ap-badge="推荐" data-ap-tone="blue" ${fbSame ? "selected" : ""}>同主服务源（如 Magpie 内切其他厂商）</option>
                ${presets.map((p) => `<option value="${esc(p.id)}" data-ap-title="${esc(p.label)}" data-ap-sub="${esc(p.base_url || "自定义端点")}" ${p.id === f.fb_preset_id ? "selected" : ""}>${esc(p.label)}</option>`).join("")}
              </select>
            </div>
            <div class="field-group">
              <div class="field-label"><span>备用生效策略</span></div>
              <div class="hud-sub" style="padding:8px 4px;">若备用模型也限流则停止继续切换并进入正常熔断保护，不会死循环。</div>
            </div>
          </div>
          ${showFbDetail ? `
            <div class="settings-grid-2">
              <div class="field-group">
                <div class="field-label"><span>备用 Base URL</span></div>
                <input class="hud-input" id="set-fb-base-url" type="url" value="${esc(f.ai_fallback_base_url)}" placeholder="https://api.deepseek.com/v1">
              </div>
              <div class="field-group">
                <div class="field-label"><span>备用 .env 密钥变量名</span></div>
                <select class="hud-select" id="set-fb-key-env">${envSelectOptions(f.ai_fallback_api_key_env || f.ai_api_key_env)}</select>
              </div>
            </div>
          ` : ""}
          <div class="settings-grid-2">
            ${renderVendorAndModelSelectors({
              prefix: "set-fb",
              probeObj: fbProbe,
              magpieObj: mag,
              vendorVal: f.fb_vendor,
              modelVal: f.ai_fallback_model,
              allowEmptyModel: true,
              emptyModelLabel: "请选择备用模型（推荐高剩余免费额度或直连模型）",
            })}
          </div>
        ` : ""}
      </section>

      <section class="settings-section" id="sec-runtime-routing">
        <div class="settings-sec-head">
          <h4 class="settings-sec-title"><svg class="work-icon" aria-hidden="true"><use href="/static/vendor/workspace-icons.svg?v=46#sliders-horizontal"></use></svg>运行参数</h4>
          ${appleSwitchHtml("set-shadow-enabled", "启用实时影子 AI", f.live_shadow_enabled)}
        </div>
        <div class="settings-grid-4">
          <div class="field-group">
            <div class="field-label"><span>影子提示词模式</span></div>
            <select class="hud-select" id="set-prompt-mode">
              <option value="trim" data-ap-title="trim · 压缩无损省Token" data-ap-sub="节省约 55% 输入体积" data-ap-badge="推荐" data-ap-tone="ok" ${f.live_ai_prompt_mode === "trim" ? "selected" : ""}>trim · 压缩无损省Token</option>
              <option value="full" data-ap-title="full · 完整包" data-ap-sub="含全量原始K线序列" ${f.live_ai_prompt_mode === "full" ? "selected" : ""}>full · 完整包</option>
            </select>
          </div>
          <div class="field-group">
            <div class="field-label"><span>影子 max_tokens</span></div>
            <input class="hud-input" id="set-live-max-tok" type="number" min="400" max="16000" value="${esc(f.live_ai_max_tokens)}">
          </div>
          <div class="field-group">
            <div class="field-label"><span>影子超时(秒)</span></div>
            <input class="hud-input" id="set-live-timeout" type="number" min="5" max="180" value="${esc(f.live_ai_timeout_sec)}">
          </div>
          <div class="field-group">
            <div class="field-label"><span>正式 max_tokens / 超时(s)</span></div>
            <div class="settings-budget-inputs">
              <input class="hud-input" id="set-formal-max-tok" aria-label="正式审核最大输出 Token 数" type="number" min="400" max="16000" value="${esc(f.ai_max_tokens)}">
              <input class="hud-input" id="set-formal-timeout" aria-label="正式审核超时秒数" type="number" min="5" max="180" value="${esc(f.ai_timeout_sec)}">
            </div>
          </div>
        </div>
      </section>

      ${testBanner}
      ${fbBanner}

      <div class="settings-actions-row ${dirty ? "dirty" : ""}" id="settings-actions-row">
        <div class="settings-actions-btns">
          <button type="button" class="hud-btn" id="btn-llm-test">${icon("zap")}测速与 JSON 校验</button>
          <button type="button" class="hud-btn hud-btn-cyan" id="btn-llm-save">${icon("check")}保存并应用</button>
          <button type="button" class="hud-btn-mini" id="btn-llm-revert" ${dirty ? "" : "hidden"}>${icon("repeat")}放弃修改</button>
        </div>
        <span class="dirty-pill" data-unsaved-note ${dirty ? "" : "hidden"}>有未保存的更改</span>
        <span class="hud-sub" data-saved-note ${dirty ? "hidden" : ""}>保存后立即生效，并复位熔断状态。</span>
      </div>
    `;
  }

  function renderSettingsTokensTab(ov) {
    const cur = ov?.ai_cfg || {};
    const mag = ov?.magpie || {};
    const usage = mag?.usage || null;
    const ck = ov?.cockpit_tokens || {};
    const tLive = ck.today_live || {};
    const wLive = ck.window_live || {};
    const fToday = ck.formal_today || {};
    const period = ["today", "7d", "30d"].includes(usage?.period)
      ? usage.period : (app.settings.lastOverviewPeriod || "today");
    const activeVendor = inferVendorFromModel(cur.live_ai_model || cur.model, ov?.probe?.models || []);
    const probeBadge = $("settings-probe-badge");
    if (probeBadge) {
      probeBadge.dataset.status = mag.available ? "online" : "offline";
      probeBadge.textContent = mag.available
        ? `Magpie v${mag.version || "?"} · 在线监控中`
        : "Magpie 离线（仅显示驾驶舱本地账本）";
    }

    const useMagHero = Boolean(mag.available && usage);
    const hInput = useMagHero ? Number(usage.input || 0) : Math.max(0, Number(wLive.prompt_tokens || 0) - Number(wLive.cache_hit_tokens || 0));
    const hCache = useMagHero ? Number(usage.cache_read || 0) : Number(wLive.cache_hit_tokens || 0);
    const hOut = useMagHero ? Number(usage.output || 0) : Number(wLive.completion_tokens || 0);
    const hReason = useMagHero ? Number(usage.reasoning || 0) : 0;
    const hTotal = hInput + hCache + hOut + hReason;
    const hDenom = Math.max(1, hTotal);
    const segW = (v) => (v / hDenom) * 100;
    const inputTotal = hInput + hCache;
    const cacheRate = inputTotal > 0 ? ((hCache / inputTotal) * 100).toFixed(1) : "0.0";
    const heroPeriodCn = period === "today" ? "今日" : (period === "7d" ? "近 7 日" : "近 30 日");
    const heroTitle = useMagHero ? `Magpie 全机 Token 构成 · ${heroPeriodCn}` : `驾驶舱近 7 日 Token 构成`;
    const heroCalls = useMagHero ? (usage.calls ?? 0) : (wLive.calls ?? 0);
    const heroErrors = useMagHero ? (usage.errors ?? 0) : (wLive.errors ?? 0);

    const storageSegmentsHtml = hTotal > 0 ? `
      <div class="storage-bar" role="img" aria-label="Token 构成分布">
        ${hCache > 0 ? `<div class="storage-seg cache" style="width:${segW(hCache).toFixed(2)}%" title="缓存读取 ${fmtTok(hCache)}"></div>` : ""}
        ${hInput > 0 ? `<div class="storage-seg input" style="width:${segW(hInput).toFixed(2)}%" title="新输入 ${fmtTok(hInput)}"></div>` : ""}
        ${hOut > 0 ? `<div class="storage-seg output" style="width:${segW(hOut).toFixed(2)}%" title="输出 ${fmtTok(hOut)}"></div>` : ""}
        ${hReason > 0 ? `<div class="storage-seg reason" style="width:${segW(hReason).toFixed(2)}%" title="推理 ${fmtTok(hReason)}"></div>` : ""}
      </div>
    ` : `<div class="storage-bar"></div>`;

    const vendors = [...(mag.vendors || [])].sort((a, b) => {
      const rank = {ok: 0, low: 1, exhausted: 2, unknown: 3};
      const diff = rank[vendorQuotaTone(a)] - rank[vendorQuotaTone(b)];
      return diff || (vendorQuotaPct(b) ?? -1) - (vendorQuotaPct(a) ?? -1);
    });

    const quotaCardsHtml = mag.available ? (
      vendors.length ? `
        <div class="quota-cards-grid">
          ${vendors.map((v) => {
            const pct = vendorQuotaPct(v);
            const tone = accountQuotaTone(pct);
            const toneLabel = {ok: "额度充足", low: "余额偏低", exhausted: "已耗尽", unknown: "额度未知"}[tone];
            const accounts = v.accounts || [];
            const errors = accounts.filter(acc => acc.error);
            const isInUse = activeVendor && activeVendor === v.provider;
            return `
              <article class="quota-card ${tone}${isInUse ? " active-vendor" : ""}">
                <div class="quota-card-head">
                  <span class="quota-vendor-mark" aria-hidden="true">${esc(quotaVendorMark(v))}</span>
                  <div class="quota-card-info">
                    <div class="quota-vendor-title">
                      <span>${esc(v.name || v.provider)}</span>
                      <span class="quota-tag ${tone}">${toneLabel}</span>
                    </div>
                    <div class="quota-badges-row">
                      ${isInUse ? `<span class="quota-tag inuse">使用中</span>` : ""}
                      <span>${esc(v.usable_accounts ?? "—")}/${esc(v.total_accounts ?? "—")} 账号可用</span>
                      ${errors.length ? `<span class="quota-auth-error">${errors.length} 个账号${errors.every(acc => acc.error === "账号登录失效") ? "登录失效" : "异常"}</span>` : ""}
                    </div>
                  </div>
                  ${quotaRingSvg(pct, tone)}
                </div>
                <div class="vendor-remaining-label"><span>最高剩余额度</span><strong>${pct === null ? "暂无读数" : esc(quotaPctText(pct))}</strong></div>
                <div class="quota-bar-track ${tone}" aria-hidden="true"><div class="quota-bar-fill ${tone}" style="width:${pct ?? 0}%"></div></div>
                <div class="quota-card-foot quota-account-foot">
                  ${accounts.length ? `<details class="quota-accounts" data-quota-vendor="${esc(v.provider)}">
                    <summary>账号与重置窗口<span>${accounts.length}</span></summary>
                    <div class="quota-acc-list">
                      ${accounts.map((acc) => {
                        const accountPct = accountQuotaPct(acc);
                        const accountTone = accountQuotaTone(accountPct, acc.error);
                        const windows = acc.windows || [];
                        return `
                          <div class="quota-acc-box">
                            <div class="quota-acc-meta">
                              <span class="quota-acc-name">${esc(acc.account || "账号")} ${acc.plan ? `<span class="quota-plan-chip">${esc(acc.plan)}</span>` : ""}</span>
                              <span class="quota-tag ${accountTone}${acc.error ? " quota-auth-error" : ""}">${esc(acc.error || (accountPct === null ? "暂无读数" : `剩 ${quotaPctText(accountPct)}`))}</span>
                            </div>
                            ${windows.length ? windows.map((w) => {
                              const windowPct = acc.error ? null : normalizedQuotaPct(w.remaining);
                              const windowTone = accountQuotaTone(windowPct, acc.error);
                              const resetText = formatResetTime(w.resets_at);
                              const pctText = windowPct === null ? "" : quotaPctText(windowPct);
                              const display = acc.error || String(w.display || "").trim() === `${windowPct}%` ? "" : w.display;
                              const reading = display && pctText && String(display).trim() !== pctText
                                ? `${display} (${pctText})` : display || pctText || "—";
                              return `
                                <div class="quota-win-row">
                                  <div class="quota-win-head">
                                    <span>${esc(formatWinName(w.name))}${resetText ? ` · ${esc(resetText)}` : ""}</span>
                                    <span>${esc(reading)}</span>
                                  </div>
                                  <div class="quota-bar-track ${windowTone}" aria-hidden="true"><div class="quota-bar-fill ${windowTone}" style="width:${windowPct ?? 0}%"></div></div>
                                </div>
                              `;
                            }).join("") : `<div class="quota-bar-track ${accountTone}" aria-hidden="true"><div class="quota-bar-fill ${accountTone}" style="width:${accountPct ?? 0}%"></div></div>`}
                          </div>
                        `;
                      }).join("")}
                    </div>
                  </details>` : ""}
                  <button type="button" class="hud-btn-mini ${isInUse ? "hud-btn-cyan" : ""}" data-use-magpie-vendor="${esc(v.provider)}">${isInUse ? "继续配置模型" : "选用此厂商"} <span aria-hidden="true">→</span></button>
                </div>
              </article>
            `;
          }).join("")}
        </div>
      ` : `<div class="hud-sub">Magpie 未返回账户额度数据。</div>`
    ) : `<div class="hud-sub">${esc(mag.error || "当前未检测到本机 Magpie（127.0.0.1:3425），仅展示驾驶舱自身账本。")}</div>`;

    const topMagModels = usage?.top_models || [];
    const maxMagTok = Math.max(1, ...topMagModels.map((m) => Number(m.input || 0) + Number(m.output || 0) + Number(m.cache_read || 0)));
    const magTableHtml = (mag.available && topMagModels.length) ? `
      <div class="tok-table-wrap">
        <table class="tok-table">
          <thead><tr><th>Magpie 路由模型</th><th>账号</th><th>请求 / 报错</th><th>输入</th><th>输出</th><th>缓存命中</th><th>总规模占比</th></tr></thead>
          <tbody>
            ${topMagModels.map((m) => {
              const tot = Number(m.input || 0) + Number(m.output || 0) + Number(m.cache_read || 0);
              const pctW = Math.max(4, Math.round((tot / maxMagTok) * 100));
              return `
                <tr>
                  <td>${esc(m.model)}</td>
                  <td>${esc(m.host || "--")}</td>
                  <td>${m.calls} / ${m.errors > 0 ? `<span class="tok-err-pill">${m.errors}</span>` : "0"}</td>
                  <td>${fmtTok(m.input)}</td>
                  <td>${fmtTok(m.output)}</td>
                  <td>${fmtTok(m.cache_read)}</td>
                  <td><div class="tok-prop-wrap"><div class="tok-prop-bar" style="width:${pctW}%"></div><span class="tok-prop-val">${fmtTok(tot)}</span></div></td>
                </tr>
              `;
            }).join("")}
          </tbody>
        </table>
      </div>
    ` : "";

    const byCockpitModels = ck.by_model || [];
    const maxCkTok = Math.max(1, ...byCockpitModels.map((m) => Number(m.total_tokens || 0)));
    const dailyChrono = [...(ck.daily || [])].reverse();

    const icon = (name) => `<svg class="work-icon" aria-hidden="true"><use href="/static/vendor/workspace-icons.svg?v=46#${name}"></use></svg>`;
    const counts = {ok: 0, low: 0, exhausted: 0, unknown: 0};
    const attention = [];
    for (const vendor of vendors) {
      const tone = vendorQuotaTone(vendor);
      counts[tone]++;
      if (tone === "low" || tone === "exhausted") attention.push(vendor);
    }
    attention.sort((a, b) => vendorQuotaPct(a) - vendorQuotaPct(b));
    const capacityAvailable = mag.available && vendors.length > 0;
    const totals = [
      ["ok", "充足", "sheet-check"],
      ["low", "偏低", "bell"],
      ["exhausted", "耗尽", "crosshair"],
    ];
    if (counts.unknown) totals.push(["unknown", "未知", "scan-line"]);
    const accountsCount = mag.available && Array.isArray(mag.accounts) ? mag.accounts.length : "—";
    const attentionNames = attention.slice(0, 3).map(v => esc(v.name || v.provider)).join("、");
    const kpi = (glyph, title, value) => `<div class="usage-kpi">${icon(glyph)}<span>${title}</span><strong>${value}</strong></div>`;

    return `
      <div class="usage-heading">
        <div>${icon("chart-column")}<div><h4>用量与额度</h4><p>影子模型 · ${esc(cur.live_ai_model || "—")}</p></div></div>
        <div class="segmented" id="settings-period-tabs" role="group" aria-label="全机用量统计周期">
          ${[["today", "今日"], ["7d", "近 7 日"], ["30d", "近 30 日"]].map(([key, label]) =>
            `<button type="button" class="seg-btn ${period === key ? "active" : ""}" aria-pressed="${period === key}" data-tok-period="${key}">${label}</button>`).join("")}
        </div>
      </div>

      <div class="usage-overview">
        <div class="bento-card primary-glow">
          <div class="tok-hero-head">
            <span class="tok-hero-k">${esc(heroTitle)}</span>
            <span class="tok-cache-pill">输入缓存占比 ${cacheRate}%</span>
          </div>
          <div class="tok-big-row">
            <span class="tok-big-num">${fmtTok(hTotal)}</span>
            <span class="tok-big-unit">Tokens · ${fmtTok(heroCalls)} 次请求${useMagHero && usage.avg_ttft_ms ? ` · 首字 ${usage.avg_ttft_ms}ms` : ""} · 报错 ${heroErrors}</span>
          </div>
          ${storageSegmentsHtml}
          <div class="storage-legend">
            <span class="legend-item"><span class="legend-dot cache"></span>缓存读取 ${fmtTok(hCache)}</span>
            <span class="legend-item"><span class="legend-dot input"></span>新输入 ${fmtTok(hInput)}</span>
            <span class="legend-item"><span class="legend-dot output"></span>输出 ${fmtTok(hOut)}</span>
            ${hReason > 0 ? `<span class="legend-item"><span class="legend-dot reason"></span>推理 ${fmtTok(hReason)}</span>` : ""}
            ${useMagHero ? `<span class="legend-item" style="margin-left:auto;">账面 $${Number(usage.cost || 0).toFixed(2)} · 积分 ${Number(usage.credits || 0).toFixed(1)}</span>` : ""}
          </div>
        </div>
        ${kpi("radio", "今日影子请求", tLive.calls != null ? `${fmtTok(tLive.calls)} 次` : "—")}
        ${kpi("chart-no-axes-combined", "近 7 日影子 Token", wLive.total_tokens != null ? fmtTok(wLive.total_tokens) : "—")}
        ${kpi("list-checks", "已接入账号", accountsCount)}
      </div>

      <section class="quota-health" aria-label="额度健康状态">
        <h4>${icon("activity")}额度健康状态</h4>
        <div class="quota-totals">
          ${totals.map(([tone, label, glyph]) =>
            `<div class="quota-total ${tone}">${icon(glyph)}<span>${label}</span><b>${capacityAvailable ? counts[tone] : "—"}</b></div>`).join("")}
        </div>
        <div class="quota-guide" aria-label="按厂商最高有效剩余额度分级">
          <span class="ok">充足 ≥ 70%</span><span class="low">偏低 0% &lt; 余量 &lt; 70%</span><span class="exhausted">耗尽 0%</span>
        </div>
      </section>

      <section class="settings-section quota-vendors">
        <div class="settings-sec-head">
          <h4 class="settings-sec-title">${icon("settings-2")}厂商额度</h4>
          <span class="hud-sub">${mag.available ? `${vendors.length} 家厂商 · ${accountsCount} 个接入账号` : "Magpie 离线"}</span>
        </div>
        ${quotaCardsHtml}
      </section>

      ${capacityAvailable && attention.length ? `
        <div class="quota-alert${counts.exhausted ? " exhausted" : ""}">
          <span>${icon("bell")} <strong>额度提醒</strong> · ${attentionNames}${attention.length > 3 ? ` 等 ${attention.length} 家` : ""}${counts.exhausted ? `，其中 ${counts.exhausted} 家额度耗尽` : " 余额偏低"}</span>
          <button type="button" data-route-jump="sec-fallback-routing">配置备用模型 <span aria-hidden="true">→</span></button>
        </div>` : ""}

      <details class="usage-local-details">
        <summary>工作台用量明细 · ${esc(ck.date || "—")}</summary>
          <div class="tok-mini-grid">
            <div class="tok-mini-tile">
              <div class="tok-kpi-l">今日影子 AI</div>
              <div class="tok-kpi-v">${tLive.calls ?? 0} 次</div>
              <div class="tok-kpi-s">报错 ${tLive.errors ?? 0} (限流 ${tLive.quota_errors ?? 0}) · ${Math.round(tLive.avg_ms || 0)}ms</div>
            </div>
            <div class="tok-mini-tile">
              <div class="tok-kpi-l">今日影子 Token</div>
              <div class="tok-kpi-v">${fmtTok(tLive.total_tokens)}</div>
              <div class="tok-kpi-s">入 ${fmtTok(tLive.prompt_tokens)} · 命中 ${fmtTok(tLive.cache_hit_tokens)}</div>
            </div>
            <div class="tok-mini-tile">
              <div class="tok-kpi-l">今日正式裁判</div>
              <div class="tok-kpi-v">${fToday.calls ?? 0} 次</div>
              <div class="tok-kpi-s">报错 ${fToday.errors ?? 0} · 均耗 ${Math.round(fToday.avg_ms || 0)}ms</div>
            </div>
            <div class="tok-mini-tile">
              <div class="tok-kpi-l">近 7 日驾驶舱累计</div>
              <div class="tok-kpi-v">${fmtTok(wLive.total_tokens)}</div>
              <div class="tok-kpi-s">${wLive.calls ?? 0} 次 · 限流 ${wLive.quota_errors ?? 0} 次</div>
            </div>
          </div>
      </details>

      <div class="trend-grid">
        ${renderAppleTrendCard("Magpie 用量趋势", `${heroPeriodCn}（悬停或轻触柱条查看详情）`, usage?.series || [], "magpie")}
        ${renderAppleTrendCard("驾驶舱 7 日实时用量", `${ck.since || "--"} ~ ${ck.date || "--"}`, dailyChrono, "cockpit")}
      </div>

      ${magTableHtml ? `
        <section class="settings-section">
          <div class="settings-sec-head">
            <h4 class="settings-sec-title">Magpie 全机模型排行 · ${esc(heroPeriodCn)}</h4>
            <span class="hud-sub">按请求与总 Token 排序</span>
          </div>
          ${magTableHtml}
        </section>
      ` : ""}

      <section class="settings-section">
        <div class="settings-sec-head">
          <h4 class="settings-sec-title">工作台近 7 日模型用量</h4>
          <span class="hud-sub">近 7 日窗口：${esc(ck.since || "--")} ~ ${esc(ck.date || "--")}</span>
        </div>
        ${byCockpitModels.length ? `
          <div class="tok-table-wrap">
            <table class="tok-table">
              <thead><tr><th>驾驶舱近7日模型</th><th>调用</th><th>报错(429/402)</th><th>输入 Token</th><th>输出 Token</th><th>总 Token</th><th>均耗</th></tr></thead>
              <tbody>
                ${byCockpitModels.map((m) => {
                  const pctW = Math.max(4, Math.round((Number(m.total_tokens || 0) / maxCkTok) * 100));
                  return `
                    <tr>
                      <td>${esc(m.model)}</td>
                      <td>${m.calls}</td>
                      <td>${m.errors > 0 ? `<span class="tok-err-pill">${m.errors}</span> (${m.quota_errors})` : `0 (${m.quota_errors})`}</td>
                      <td>${fmtTok(m.prompt_tokens)}</td>
                      <td>${fmtTok(m.completion_tokens)}</td>
                      <td><div class="tok-prop-wrap"><div class="tok-prop-bar" style="width:${pctW}%"></div><span class="tok-prop-val">${fmtTok(m.total_tokens)}</span></div></td>
                      <td>${Math.round(m.avg_ms || 0)}ms</td>
                    </tr>
                  `;
                }).join("")}
              </tbody>
            </table>
          </div>
        ` : `<div class="hud-sub">近 7 日暂无驾驶舱 AI 调用记录。</div>`}
      </section>
    `;
  }

  function renderSettingsModal(forcePushRebuild = false) {
    const modal = $("settings-modal");
    const bodyEl = $("settings-body");
    if (!modal || modal.classList.contains("hidden") || !bodyEl) return;
    modal.dataset.section = app.settings.tab;

    const pushIncremental = app.settings.tab === "push" && !forcePushRebuild && Boolean(bodyEl.querySelector("#setpush-channels-row"));
    if (!pushIncremental) closeAppleDropdown();
    const scrollBox = modal.querySelector(".settings-modal-body");
    const prevScroll = scrollBox ? scrollBox.scrollTop : 0;
    const resetScroll = Boolean(app.settings._tabChanged);
    app.settings._tabChanged = false;

    document.querySelectorAll("#settings-tabs [data-settings-tab]").forEach((btn) => {
      const active = btn.dataset.settingsTab === app.settings.tab;
      btn.classList.toggle("active", active);
      if (active) btn.setAttribute("aria-current", "page");
      else btn.removeAttribute("aria-current");
    });
    syncLiquidIndicator($("settings-tabs"));
    const probeError = $("settings-probe-error");
    const missingProbe = app.settings.tab !== "push" && app.settings.probeError;
    probeError.hidden = !missingProbe;
    probeError.textContent = missingProbe || "";
    const probeBadge = $("settings-probe-badge");
    if (!app.settings.overview || app.settings.tab !== "tokens") delete probeBadge.dataset.status;
    if (!app.settings.overview) probeBadge.textContent = app.settings.loading ? "正在读取本机模型目录…" : "尚未载入模型目录";

    if (app.settings.tab === "push") {
      const badge = $("settings-probe-badge");
      if (badge) badge.textContent = `已就绪通道：${(app.data?.channels || []).join("、") || "暂无"}`;
      renderPushPanelInto(bodyEl, forcePushRebuild, "setpush");
      enhanceAppleSelects(bodyEl);
      if (scrollBox) scrollBox.scrollTop = resetScroll ? 0 : prevScroll;
      return;
    }

    if (app.settings.loading && !app.settings.overview) {
      bodyEl.innerHTML = `<div class="hud-sub">正在探测本机 Magpie 厂商、模型与额度…</div>`;
      return;
    }
    const ov = app.settings.overview;
    if (!ov || !app.settings.form) {
      bodyEl.innerHTML = `<div class="hud-sub">尚未载入设置数据，请点击右上角「刷新探测」。</div>`;
      return;
    }
    if (app.settings.tab === "tokens") {
      const openQuotas = new Set(Array.from(bodyEl.querySelectorAll(".quota-accounts[open]"), el => el.dataset.quotaVendor));
      const localDetailsOpen = Boolean(bodyEl.querySelector(".usage-local-details[open]"));
      bodyEl.innerHTML = renderSettingsTokensTab(ov);
      for (const el of bodyEl.querySelectorAll(".quota-accounts")) el.open = openQuotas.has(el.dataset.quotaVendor);
      bodyEl.querySelector(".usage-local-details").open = localDetailsOpen;
      syncLiquidIndicator($("settings-period-tabs"), { instant: Boolean(app.settings._periodOptimistic) });
      app.settings._periodOptimistic = false;
    } else {
      bodyEl.innerHTML = renderSettingsModelsTab(ov);
      enhanceAppleSelects(bodyEl);
    }
    if (scrollBox) scrollBox.scrollTop = resetScroll ? 0 : prevScroll;
  }

  function pullSettingsFormDom() {
    const f = app.settings.form;
    if (!f) return;
    const g = (id) => $(id);
    if (g("set-base-url")) f.ai_base_url = g("set-base-url").value.trim();
    if (g("set-api-key-env")) f.ai_api_key_env = g("set-api-key-env").value.trim();
    if (g("set-live-model")) f.live_ai_model = g("set-live-model").value;
    else if (g("set-live-model-text")) f.live_ai_model = g("set-live-model-text").value.trim();
    if (g("set-formal-follow")) f.formal_follow_live = g("set-formal-follow").checked;
    if (f.formal_follow_live) {
      f.model = f.live_ai_model;
      f.formal_vendor = f.live_vendor;
    } else {
      if (g("set-formal-model")) f.model = g("set-formal-model").value;
      else if (g("set-formal-model-text")) f.model = g("set-formal-model-text").value.trim();
    }
    if (g("set-fb-enabled")) f.ai_fallback_enabled = g("set-fb-enabled").checked;
    if (g("set-fb-base-url")) f.ai_fallback_base_url = g("set-fb-base-url").value.trim();
    if (g("set-fb-key-env")) f.ai_fallback_api_key_env = g("set-fb-key-env").value.trim();
    if (g("set-fb-model")) f.ai_fallback_model = g("set-fb-model").value;
    else if (g("set-fb-model-text")) f.ai_fallback_model = g("set-fb-model-text").value.trim();
    if (g("set-shadow-enabled")) f.live_shadow_enabled = g("set-shadow-enabled").checked;
    if (g("set-prompt-mode")) f.live_ai_prompt_mode = g("set-prompt-mode").value;
    if (g("set-live-max-tok")) f.live_ai_max_tokens = Number(g("set-live-max-tok").value || 1800);
    if (g("set-live-timeout")) f.live_ai_timeout_sec = Number(g("set-live-timeout").value || 20);
    if (g("set-formal-max-tok")) f.ai_max_tokens = Number(g("set-formal-max-tok").value || 1200);
    if (g("set-formal-timeout")) f.ai_timeout_sec = Number(g("set-formal-timeout").value || 30);
    if (g("set-exit-ai-model")) f.exit_ai_model = g("set-exit-ai-model").value.trim();
  }

  function handlePushPanelInput(ev) {
    const input = ev.target;
    const field = PUSH_FIELDS.find((f) => f.key === input.dataset?.pushKey);
    if (!field) return false;
    app.dirtyPush[field.key] = input.value;
    delete app.clearedPush[field.key];
    updatePushField(input, field, (app.liveData || app.data)?.push_cfg || {});
    return true;
  }

  async function handlePushPanelClick(ev, containerEl, prefix) {
    const channelBtn = ev.target.closest("[data-push-channel]");
    if (channelBtn) {
      selectPushChannel(containerEl, channelBtn.dataset.pushChannel);
      return true;
    }
    const clearBtn = ev.target.closest("[data-clear-push]");
    if (clearBtn) {
      const key = clearBtn.dataset.clearPush;
      if (app.clearedPush[key]) delete app.clearedPush[key];
      else app.clearedPush[key] = true;
      delete app.dirtyPush[key];
      const input = containerEl.querySelector(`[data-push-key="${key}"]`);
      input.value = "";
      updatePushField(input, PUSH_FIELDS.find((f) => f.key === key), (app.liveData || app.data)?.push_cfg || {});
      if (clearBtn.hidden) input.focus();
      return true;
    }
    const actBtn = ev.target.closest("[data-push-act]");
    if (!actBtn) return false;
    const act = actBtn.dataset.pushAct;
    const fb = $(`${prefix}-feedback`) || containerEl.querySelector('[data-push-role="feedback"]');
    const showFeedback = (tone, text) => {
      if (!fb) return;
      fb.dataset.tone = tone;
      fb.textContent = text;
    };
    if (act === "save") {
      const payload = {};
      for (const f of PUSH_FIELDS) {
        if (app.clearedPush[f.key]) payload[f.key] = "";
        else if (typeof app.dirtyPush[f.key] === "string" && app.dirtyPush[f.key].trim() !== "") {
          payload[f.key] = app.dirtyPush[f.key].trim();
        }
      }
      if (!Object.keys(payload).length) {
        showFeedback("neutral", "未检测到修改内容（如需清空某项请点对应“清空”）");
        return true;
      }
      showFeedback("pending", "正在保存…");
      actBtn.disabled = true;
      const drafts = app.dirtyPush;
      try {
        const res = await postJson("/api/push/config", payload);
        showFeedback("ok", `已保存 · 就绪通道：${(res.channels || []).join("、") || "无"}`);
        if (drafts === app.dirtyPush) {
          for (const [key, sent] of Object.entries(payload)) {
            const current = app.clearedPush[key] ? "" : drafts[key]?.trim();
            if (current !== sent) continue;
            delete drafts[key];
            delete app.clearedPush[key];
            const input = containerEl.querySelector(`[data-push-key="${key}"]`);
            if (input) input.value = "";
          }
        }
        await refreshOnce();
      } catch (e) {
        showFeedback("danger", `保存失败：${e.message}`);
      } finally {
        actBtn.disabled = false;
      }
      return true;
    }
    if (act === "test") {
      const chanEl = $(`${prefix}-test-channel`) || containerEl.querySelector('[data-push-role="test-channel"]');
      const channel = chanEl?.value || "";
      const s = currentStock();
      showFeedback("pending", "正在发送测试卡片…");
      try {
        const res = await postJson("/api/push/test", { code: s?.code, channel: channel || null });
        const summary = Array.isArray(res.result)
          ? res.result.map((r) => `${r.channel}:${r.ok ? "成功" : (r.error || "失败")}`).join("；")
          : (res.result || "已触发测试");
        let tone = "neutral";
        if (Array.isArray(res.result) && res.result.length) {
          const successes = res.result.filter(r => r.ok === true).length;
          const failures = res.result.filter(r => r.ok === false).length;
          if (successes === res.result.length) tone = "ok";
          else if (failures === res.result.length) tone = "danger";
          else if (successes && failures) tone = "warn";
        }
        showFeedback(tone, summary);
        await refreshOnce();
      } catch (e) {
        showFeedback("danger", `测试失败：${e.message}`);
      }
      return true;
    }
    return false;
  }

  function renderPushLogHtml(logs) {
    if (!logs.length) return `<p class="hud-sub">暂无推送记录</p>`;
    return `<ul>${logs.map((l) => {
      const ts = String(l.ts || "");
      const detail = [l.error, l.detail].filter((v, i, items) => v && items.indexOf(v) === i).join(" · ");
      return `<li>
        <time class="mono" title="${esc(ts)}">${esc(ts.slice(11, 19) || ts)}</time>
        <span class="push-log-channel">${esc(l.channel || "—")}</span>
        <span class="push-log-title">${esc(l.title || l.code || "—")}${detail ? `<small>${esc(detail)}</small>` : ""}</span>
        <span class="push-result ${l.ok ? "ok" : "failed"}">${l.ok ? "成功" : "失败"}</span>
        <span class="push-latency mono">${finite(l.ms) ? `${l.ms} ms` : "—"}</span>
      </li>`;
    }).join("")}</ul>`;
  }

  function reportSince(range) {
    if (!range || range === "all") return null;
    const daysBack = ({ today: 0, 5: 4, 30: 29 })[range] || 0;
    const first = Date.now() - daysBack * 86400000;
    const date = new Intl.DateTimeFormat("en", { timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit" });
    const { year, month, day } = Object.fromEntries(date.formatToParts(first).map(p => [p.type, p.value]));
    return `${year}-${month}-${day}`;
  }

  function reportSideLabel(side) {
    if (side === "BUY_T") return "正T · 买入";
    if (side === "SELL_T") return "倒T · 卖出";
    return side || "方向未记";
  }

  function reportTone(result, net) {
    if (result === "止盈") return "up";
    if (result === "止损") return "down";
    if (finite(net) && net > 0) return "up";
    if (finite(net) && net < 0) return "down";
    return "flat";
  }

  function reportOvernightExit(s) {
    const exit = s.v_exit;
    if (!finite(exit?.price)) return "";
    const source = {
      snapshot: "行情快照", minute_open: "分钟开盘价", minute_stop: "分钟线触及止损线", minute_close: "分钟收盘价",
    }[exit.source] || "行情回放";
    const delays = [10, 30].map(seconds => {
      const d = exit.delays?.[seconds];
      if (!finite(d?.price)) return "";
      return `<span>延迟 ${seconds} 秒模拟价 ¥${fpxCode(d.price, s.code)}${d.ts ? `（${esc(String(d.ts).slice(11, 19))}）` : ""}
        ${finite(d.net) ? `<b class="${cls(d.net)}">净 ${fpct(d.net, true)}</b>` : ""}</span>`;
    }).join("");
    return `<div class="report-signal-tags">
        <span>隔夜止损模拟价 ¥${fpxCode(exit.price, s.code)}</span>
        ${finite(exit.stop) ? `<span>止损线 ¥${fpxCode(exit.stop, s.code)}</span>` : ""}
        <span>${esc(source)} ${esc(exit.ts)}</span>
      </div>${delays ? `<div class="report-signal-tags">${delays}</div>` : ""}`;
  }

  function reportSignalRow(s, showDate = false) {
    const score = finite(s.score) ? Math.round(s.score) : null;
    const scoreCls = score === null ? "soft" : score >= 80 ? "good" : score >= 60 ? "mid" : "low";
    const result = s.result || "未结算";
    const tone = reportTone(result, s.net);
    const minutes = finite(s.minutes) ? `持有 ${Math.round(s.minutes)} 分` : "持有时间未知";
    const dateTag = showDate && s.date ? `<span class="report-date-pill">${esc(s.date)}</span>` : "";
    return `
      <div class="report-signal-row">
        <div class="report-signal-main">
          <div class="report-signal-heading">
            ${dateTag}
            <b class="report-signal-time">${esc(s.time || "--:--")}</b>
            <span class="report-signal-name">${esc(s.name || "未知标的")}</span>
            <span class="report-signal-code">${esc(s.code || "")}</span>
          </div>
          <div class="report-signal-tags">
            <span class="report-op-pill">${esc(s.op || "算子未记")}</span>
            <span>${esc(reportSideLabel(s.side))}</span>
            <span class="report-score-pill ${scoreCls}">${score === null ? "AI --" : `AI ${score}`}</span>
            <span>${esc(minutes)}</span>
          </div>
          ${reportOvernightExit(s)}
          ${finite(s.original_net) && Math.abs(s.original_net - s.net) > 1e-10
            ? `<div class="report-signal-tags"><span>原账净收益 ${fpct(s.original_net, true)} · 现按复算展示</span></div>` : ""}
        </div>
        <div class="report-signal-result">
          <span class="report-result-pill ${tone}">${esc(result)}</span>
          <b class="${cls(s.net)}">${fpct(s.net, true)}</b>
          <small class="${cls(s.est_pnl)}">${fmtCny(s.est_pnl)}</small>
        </div>
      </div>`;
  }

  function renderReportBreakdown(items, kind) {
    const label = kind === "op" ? "算子" : "股票";
    return items.map((item) => {
      const name = item.op || item.name || "未知";
      const code = kind === "stock" && item.code ? ` <span>${esc(item.code)}</span>` : "";
      const s = item.stats || {};
      const pct = finite(s.win_rate) ? Math.max(0, Math.min(100, s.win_rate * 100)) : 0;
      return `
        <div class="report-breakdown-row">
          <div class="report-breakdown-head">
            <div class="report-breakdown-name"><b>${esc(name)}</b>${code}</div>
            <div class="report-breakdown-summary">
              <span>${s.n || 0} 笔</span>
              <b>${fmtRate(s.win_rate)}</b>
            </div>
          </div>
          <div class="report-meter" aria-label="${esc(label)}${esc(name)}胜率">
            <span style="width:${pct.toFixed(1)}%"></span>
          </div>
          <div class="report-breakdown-foot">
            <span>平均 ${fpct(s.avg_net, true)}</span>
            <span class="${cls(s.est_pnl)}">估算 ${fmtCny(s.est_pnl)}</span>
          </div>
        </div>`;
    }).join("");
  }

  function renderReport(data) {
    const summary = data.summary || {};
    const system = data.system || {};
    const real = data.real || {};
    const today = data.today || {};
    const todayStats = today.stats || {};
    const range = data.range || {};
    const recent = data.recent || [];
    const todaySignals = today.signals || [];
    const byOp = data.by_op || [];
    const byStock = data.by_stock || [];
    const buckets = data.ai_buckets || [];
    const hasSamples = Number(system.n) > 0;
    const sampleDate = range.start && range.end && (hasSamples || real.n)
      ? `${range.start}${range.start === range.end ? "" : ` — ${range.end}`}` : "";
    const outcome = [
      ["tp", "止盈", system.tp], ["sl", "止损", system.sl], ["eod", "尾盘了结", system.eod], ["other", "其他", system.other],
    ].filter(([, , n]) => n > 0);
    const exits = outcome.reduce((total, [, , n]) => total + n, 0);

    const metric = (label, value, tone = "", hint = "") => `<div class="report-metric">
      <dt>${esc(label)}</dt><dd class="${tone}">${esc(value)}</dd>${hint ? `<dd class="metric-note">${esc(hint)}</dd>` : ""}
    </div>`;
    const disclosure = (key, title, meta, inner, open = false) => `<details class="report-fold" data-report-section="${key}"${open ? " open" : ""}>
      <summary><strong>${esc(title)}</strong><span>${esc(meta)}</span>
        <svg class="work-icon" aria-hidden="true"><use href="/static/vendor/workspace-icons.svg?v=46#chevron-down"></use></svg>
      </summary><div class="report-fold-body">${inner}</div></details>`;

    const actualHtml = real.n
      ? `<dl class="report-metrics report-real-metrics">
          ${metric("累计净盈亏", fmtCny(real.total_pnl), cls(real.total_pnl))}
          ${metric("实际胜率", fmtRate(real.win_rate), "", `${real.wins || 0} 笔净盈利`)}
          ${metric("平均净收益", fpct(real.avg_net, true), cls(real.avg_net), `平均毛收益 ${fpct(real.avg_gross, true)}`)}
        </dl>`
      : '<p class="report-empty-line">所选期间暂无已登记开仓价和平仓价的成交。</p>';

    const systemHtml = hasSamples
      ? `<div class="report-sim-body">
          <dl class="report-metrics report-sim-metrics">
            ${metric("估算净盈亏", fmtCny(system.est_pnl), cls(system.est_pnl), "按记录仓位估算")}
            ${metric("单笔平均净收益", fpct(system.avg_net, true), cls(system.avg_net))}
            ${metric("逐笔净收益率合计", fpct(system.total_net, true), cls(system.total_net))}
          </dl>
          <div class="report-exits">
            <div class="report-exits-head"><span>止盈率</span><strong>${fmtRate(system.win_rate)}</strong></div>
            <div class="report-outcome-bar" aria-hidden="true">${outcome.map(([key, , count]) =>
              `<span class="report-outcome-seg ${key}" style="width:${(count / exits * 100).toFixed(2)}%"></span>`).join("")}</div>
            <div class="report-outcome-legend">${outcome.map(([key, label, count]) =>
              `<span><i class="${key}"></i>${label} ${count}</span>`).join("") || "暂无出场结果"}</div>
          </div>
        </div>`
      : '<p class="report-empty-line">所选期间暂无已结算的系统信号。</p>';

    const parts = [`
      <section class="report-account report-actual">
        <div class="report-section-head"><h4>实际成交</h4><span class="report-section-meta">${real.n || 0} 笔已平仓</span></div>
        ${actualHtml}
        <p class="report-reference"><b>手动录单${summary.manual ? ` ${esc(summary.manual)} 条，` : ""}不计入 AI 统计。</b>跟单和手动录单登记开平仓价后即计入实际盈亏，无需等待虚拟结算。</p>
      </section>
      <section class="report-account report-hero">
        <div class="report-section-head"><div><h4>系统信号 · 虚拟结算</h4>
          <p class="report-desc">按触发价推演，净收益已扣除往返成本。</p></div>
          <span class="report-section-meta">${system.n || 0} 笔已结算</span>
        </div>${systemHtml}
        ${finite(data.original_system?.est_pnl) ? `<p class="report-reference">含隔夜历史复算。同批信号原账 ${fmtCny(data.original_system.est_pnl)}，复算差额 ${fmtCny(system.est_pnl - data.original_system.est_pnl)}。实际成交独立核算。</p>` : ""}
        ${data.warning?.text ? `<p class="report-sample"><b>样本提示</b> ${esc(data.warning.text)}</p>` : ""}
      </section>
      <section class="report-section report-register">
        <div class="report-section-head"><h4>AI 信号对账进度</h4>${sampleDate ? `<span class="report-section-meta">统计日期 ${esc(sampleDate)} · ${range.days || 0} 日</span>` : ""}</div>
        <dl class="report-metrics report-counts">
          ${metric("规则唤醒", summary.wakes || 0)}${metric("AI 批准", summary.approved || 0)}
          ${metric("已对账", summary.graded || 0)}${metric("待对账", summary.ungraded || 0, summary.ungraded ? "report-pending" : "")}
        </dl>
      </section>`];

    const todayBody = todayStats.n || todaySignals.length
      ? `<dl class="report-metrics report-day-metrics">
          ${metric("当日止盈率", fmtRate(todayStats.win_rate))}
          ${metric("平均净收益", fpct(todayStats.avg_net, true), cls(todayStats.avg_net))}
          ${metric("估算净盈亏", fmtCny(todayStats.est_pnl), cls(todayStats.est_pnl))}
        </dl><div class="report-signal-list">${todaySignals.map(s => reportSignalRow(s)).join("")}</div>`
      : '<p class="report-empty-line">今日暂无已结算的系统信号。</p>';
    parts.push(disclosure("today", "今日虚拟结算", `${today.date || ""} · ${todayStats.n || 0} 笔`, todayBody, Boolean(todaySignals.length)));

    if (byOp.length || byStock.length) {
      parts.push(disclosure("groups", "算子与标的表现", "虚拟结算", `
        <div class="report-columns">
          <section><h5>按算子</h5><div class="report-breakdown-list">${byOp.length ? renderReportBreakdown(byOp, "op") : "暂无算子样本"}</div></section>
          <section><h5>按标的</h5><div class="report-breakdown-list">${byStock.length ? renderReportBreakdown(byStock, "stock") : "暂无标的样本"}</div></section>
        </div>`, true));
    }
    if (buckets.length) {
      parts.push(disclosure("scores", "AI 评分分档", "虚拟止盈率", `
        <div class="report-bucket-list">${buckets.map(b => `<div class="report-bucket-row">
          <span>${esc(b.label)}</span><div class="report-meter"><span style="width:${Math.max(0, Math.min(100, (b.win_rate || 0) * 100)).toFixed(1)}%"></span></div>
          <b>${fmtRate(b.win_rate)}</b><small>${b.n || 0} 笔</small></div>`).join("")}</div>`));
    }
    if (recent.length) {
      parts.push(disclosure("recent", "最近虚拟结算明细", `${recent.length} 笔`, `<div class="report-signal-list">${recent.map(s => reportSignalRow(s, true)).join("")}</div>`));
    }
    parts.push(disclosure("method", "统计与成本口径", "实际成交 / 虚拟结算", `
      <dl class="report-method">
        ${hasSamples ? `<div><dt>本期虚拟样本</dt><dd>${system.n} 笔已结算${finite(system.avg_minutes) ? `，平均持有 ${system.avg_minutes.toFixed(1)} 分钟` : ""}${finite(system.est_notional) ? `，累计名义金额 ${fmtCny(system.est_notional, false)}` : ""}。</dd></div>` : ""}
        <div><dt>实际成交</dt><dd>工作台不自动下单。按台账登记的开仓价、平仓价和买卖方向计算，扣除往返成本后净收益大于零计为盈利。未确认信号按触发价参考跟踪，成交后可在信号台账补录。</dd></div>
        <div><dt>往返成本</dt><dd>优先使用每笔记录的成本率，缺失时按标的、成交价和股数计算。毛收益为扣费前收益。</dd></div>
        <div><dt>虚拟结算</dt><dd>仅统计 AI 批准的系统信号，按触发价和后续行情推演跨日与日内结果。止盈率包含保护止盈和移动止盈。隔夜止损明细中的延迟模拟价仅供对比，不计入汇总。</dd></div>
        <div><dt>金额与收益率</dt><dd>金额按记录的名义仓位计算，缺失时按价格与股数换算，两者均缺失时按默认 2 万元名义本金估算。逐笔净收益率合计为各笔相加。</dd></div>
        <div><dt>统计期间</dt><dd>近 5 日、近 30 日按自然日筛选。统计日期取已平仓成交和已结算信号的原始记录日期，同一天只计一次。跨日单可以在后续交易日完成结算。</dd></div>
      </dl>`));
    return parts.join("");
  }

  async function copyReportText() {
    const btn = $("btn-report-copy");
    const text = app.report.text || $("report-text").textContent || "";
    if (!text.trim()) {
      notifyAction("暂时没有可复制的报告", "amber");
      return;
    }
    let ok = false;
    try {
      await navigator.clipboard.writeText(text);
      ok = true;
    } catch (_) {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.setAttribute("readonly", "");
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      try { ok = document.execCommand("copy"); } catch (_) {}
      ta.remove();
    }
    btn.textContent = ok ? "已复制" : "复制失败";
    setTimeout(() => { btn.textContent = "复制报告"; }, 1600);
  }

  function renderDigestState() {
    const el = $("report-digest-state");
    const btn = $("btn-report-digest");
    if (!el) return;
    if (app.report.digestError) {
      el.textContent = `日小结状态读取失败：${String(app.report.digestError).slice(0, 60)}`;
      el.className = "report-digest-state danger";
      if (btn) btn.disabled = true;
      return;
    }
    const d = app.report.digest;
    const date = app.report.digestDate || "";
    if (!d) {
      el.textContent = `${date || "今日"} 日小结尚未生成`;
      el.className = "report-digest-state";
      if (btn) btn.disabled = true;
      return;
    }
    const state = String(d.state || "pending");
    const attempts = Number(d.attempts) || 0;
    const when = String(d.sent_at || "").slice(11, 16);
    let text = `${date || "今日"} 日小结：`;
    let cls = "warn";
    if (state === "sent") {
      cls = "ok";
      text += `已发送${when ? ` ${when}` : ""}`;
      if (d.last_error && /未配置|仅终端|手动重发/.test(String(d.last_error))) {
        text += ` · ${String(d.last_error).slice(0, 40)}`;
      }
    } else if (state === "failed") {
      cls = "danger";
      text += `发送失败（第 ${attempts} 次）`;
      if (d.last_error) text += `：${String(d.last_error).slice(0, 70)}`;
    } else {
      text += `发送中（第 ${attempts} 次）`;
    }
    el.textContent = text;
    el.className = `report-digest-state ${cls}`;
    if (btn) btn.disabled = !(state === "sent" || state === "failed");
  }

  let reportLoadingTimer = null;

  async function loadReport() {
    const seq = ++app.report.seq;
    const content = $("report-content");
    const pre = $("report-text");
    const updated = $("report-updated");
    const selectedRange = app.report.range;
    const sameRange = content.dataset.loadedRange === selectedRange;
    const hasRendered = Boolean(content.querySelector(".report-account") || !pre.classList.contains("hidden"));
    const copy = $("btn-report-copy");
    app.report.loading = true;
    app.report.digestError = "";
    clearTimeout(reportLoadingTimer);
    if (!sameRange && !hasRendered) {
      app.report.data = null;
      app.report.text = "";
      app.report.digest = null;
      app.report.digestDate = "";
      delete content.dataset.loadedRange;
      copy.disabled = true;
      $("btn-report-digest").disabled = true;
      $("report-digest-state").textContent = "正在读取日小结状态…";
      content.innerHTML = '<div class="report-loading">正在读取对账报告…</div>';
      pre.textContent = "";
      pre.classList.add("hidden");
    } else if (!sameRange && hasRendered) {
      reportLoadingTimer = setTimeout(() => content.classList.add("is-soft-loading"), 160);
    }
    content.setAttribute("aria-busy", "true");
    if (updated) updated.textContent = "载入中…";
    $("report-range")?.querySelectorAll("[data-report-range]").forEach((btn) => {
      const active = btn.dataset.reportRange === selectedRange;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-pressed", String(active));
    });
    syncLiquidIndicator($("report-range"));
    try {
      const since = reportSince(selectedRange);
      const url = since ? `/api/report?since=${encodeURIComponent(since)}` : "/api/report";
      const res = await fetch(url, { cache: "no-store" });
      const body = await res.json();
      if (!res.ok) throw new Error(body.error || `HTTP ${res.status}`);
      if (seq !== app.report.seq) return;
      app.report.data = body.data || null;
      app.report.digest = body.digest || null;
      app.report.digestDate = body.digest_date || "";
      renderDigestState();
      if (body.data) {
        const states = new Map([...content.querySelectorAll("details[data-report-section]")].map(el => [el.dataset.reportSection, el.open]));
        const scroller = content.closest(".modal-body");
        const scrollTop = scroller.scrollTop;
        const focusKey = document.activeElement?.closest("summary")?.parentElement?.dataset.reportSection;
        content.innerHTML = renderReport(body.data);
        if (sameRange) {
          content.querySelectorAll("details[data-report-section]").forEach(el => {
            if (states.has(el.dataset.reportSection)) el.open = states.get(el.dataset.reportSection);
            if (el.dataset.reportSection === focusKey) el.querySelector("summary").focus({ preventScroll: true });
          });
          scroller.scrollTop = scrollTop;
        } else if (scroller) {
          scroller.scrollTop = 0;
        }
        pre.classList.add("hidden");
      } else {
        content.replaceChildren();
        pre.textContent = body.text || "所选期间暂无对账记录。";
        pre.classList.remove("hidden");
      }
      const text = body.text || content.innerText || pre.textContent;
      app.report.text = `${text}\n\n系统信号按触发价虚拟成交，金额按记录仓位估算。手动录单不计入 AI 统计，实际成交按台账开平仓价计算，无需等待虚拟结算。`;
      content.dataset.loadedRange = selectedRange;
      copy.disabled = false;
      if (updated) updated.textContent = `更新于 ${String(body.data?.generated_at || "").slice(5, 19) || "刚刚"}`;
    } catch (e) {
      if (seq !== app.report.seq) return;
      if (!sameRange && !hasRendered) {
        content.innerHTML = `<div class="report-error"><b>对账报告读取失败</b><span>${esc(e.message)}</span><small>可点击上方“刷新”重试。</small></div>`;
      }
      if (updated) updated.textContent = (sameRange || hasRendered) ? `刷新失败，保留上次结果 · ${e.message}` : "载入失败";
      app.report.digestError = e.message;
      renderDigestState();
    } finally {
      if (seq === app.report.seq) {
        clearTimeout(reportLoadingTimer);
        content.classList.remove("is-soft-loading");
        app.report.loading = false;
        content.removeAttribute("aria-busy");
      }
    }
  }

  async function loadStandbyHistoryPreview() {
    if (app.historyPreview || app.historyPreviewLoading) return;
    app.historyPreviewLoading = true;
    try {
      const res = await fetch("/api/ai/history?mode=auto&limit=6&include_report=0").then((r) => r.json());
      app.historyPreview = res;
      if (app.data) {
        const s = currentStock();
        if (s) {
          renderShadowAI(s, app.data.live_ai);
          renderSignals(s);
        }
      }
    } catch (_) {
    } finally {
      app.historyPreviewLoading = false;
    }
  }

  function _asList(v) {
    if (Array.isArray(v)) return v.map((x) => String(x)).filter(Boolean);
    if (v && typeof v === "object") return Object.values(v).map((x) => String(x)).filter(Boolean);
    if (typeof v === "string" && v.trim()) return [v.trim()];
    return [];
  }

  function _cleanAiNote(txt) {
    return String(txt || "").replace(/^\s*sequence\s*\d+\s*[,，:：-]?\s*/i, "").trim();
  }

  function _dirLabel(dir) {
    if (dir === "BUY_T") return "正T · 买";
    if (dir === "SELL_T") return "倒T · 卖";
    if (dir === "NONE") return "观望";
    return dir || "观望";
  }

  function _prefillHistoryControls() {
    const stocks = (app.data?.stocks || []).map((s) => ({ code: s.code, name: s.name }));
    const cachedDates = app.historyPreview?.dates || app.history.data?.dates || [];
    const curDate = app.history.date || cachedDates[0] || "";
    const dateEl = $("hist-date");
    if (dateEl && !dateEl.options.length) {
      dateEl.innerHTML = cachedDates.length
        ? cachedDates.map((d) => `<option value="${esc(d)}">${esc(d)}</option>`).join("")
        : `<option value="">加载日期中…</option>`;
      dateEl.dataset.datesSig = cachedDates.length ? cachedDates.join("|") : "__loading__";
      if (curDate) dateEl.value = curDate;
    }
    enhanceAppleSelects($("ai-history-modal"));
    const pillsEl = $("hist-stock-pills");
    if (pillsEl && stocks.length) {
      renderHistStockPills(stocks, app.history.data?.by_code || {});
    }
  }

  function renderHistStockPills(profiles, byCode) {
    const pillsEl = $("hist-stock-pills");
    if (!pillsEl) return;
    const totalN = Object.values(byCode || {}).reduce((acc, row) => acc + (row?.n || 0), 0);
    const pills = [
      { code: "", label: "全部分组", cnt: totalN || null },
      ...(profiles || []).map((p) => ({
        code: p.code,
        label: p.name || p.code,
        cnt: byCode?.[p.code]?.key_actions ?? byCode?.[p.code]?.n ?? null,
      })),
    ];
    const sigHtml = pills.map((p) => `
        <button type="button" class="hist-stock-pill" data-hist-code="${esc(p.code)}" title="${esc(p.label)}${p.cnt === null ? "" : ` · ${p.code ? "关键判断" : "全部判断"} ${p.cnt} 条`}">
          <span>${esc(p.label)}</span>
          ${p.cnt !== null ? `<span class="hist-pill-cnt">${p.cnt}</span>` : ""}
        </button>
      `).join("");
    setHtmlIfChanged("hist-stock-pills", pillsEl, sigHtml, sigHtml);
    const activeCode = app.history.code || "";
    for (const btn of pillsEl.children) {
      const act = (btn.dataset.histCode || "") === activeCode;
      btn.classList.toggle("active", act);
      btn.setAttribute("aria-pressed", String(act));
    }
  }

  function syncHistoryControlsOptimistic() {
    const pillsEl = $("hist-stock-pills");
    if (pillsEl) {
      const activeCode = app.history.code || "";
      for (const btn of pillsEl.children) {
        const act = (btn.dataset.histCode || "") === activeCode;
        btn.classList.toggle("active", act);
        btn.setAttribute("aria-pressed", String(act));
      }
    }
    $("hist-tabs")?.querySelectorAll(".seg-btn").forEach((btn) => {
      const act = btn.dataset.histTab === app.history.tab;
      btn.classList.toggle("active", act);
      btn.setAttribute("aria-pressed", String(act));
    });
    syncLiquidIndicator($("hist-tabs"), { underline: true });
    const modeBar = $("hist-mode-bar");
    if (modeBar) {
      const isShadow = app.history.tab === "shadow";
      const wasHidden = modeBar.classList.contains("hidden");
      modeBar.classList.toggle("hidden", !isShadow);
      modeBar.querySelectorAll(".seg-btn").forEach((btn) => {
        const act = btn.dataset.histMode === app.history.mode;
        btn.classList.toggle("active", act);
        btn.setAttribute("aria-pressed", String(act));
      });
      if (isShadow) syncLiquidIndicator(modeBar, { instant: wasHidden });
    }
  }

  function openHistoryModal(opts = {}) {
    if (typeof opts.date === "string") app.history.date = opts.date;
    if (typeof opts.code === "string") app.history.code = opts.code;
    else if (!app.history.code) app.history.code = currentStock()?.code || "";
    if (typeof opts.tab === "string") app.history.tab = opts.tab;
    $("notice-center").open = false;
    $("ai-history-modal").classList.remove("hidden");
    syncModalScrollLock();
    _prefillHistoryControls();
    syncHistoryControlsOptimistic();
    syncAllLiquidIndicators(true);
    loadAiHistory();
  }

  let historyRequestId = 0;
  let historyListHtml = "";
  let historyLoadingTimer = null;

  function historyScope(date, code) {
    return JSON.stringify([date || "", code || "", app.history.tab, app.history.mode]);
  }

  function paintHistoryEntries(bodyEl, scope, html) {
    const sameScope = bodyEl.dataset.historyScope === scope;
    if (sameScope && html === historyListHtml) return;
    const openRows = new Set(sameScope ? [...bodyEl.querySelectorAll("details[open]")].map(el => el.dataset.historyKey) : []);
    const focusKey = sameScope && document.activeElement?.closest("summary")?.parentElement?.dataset.historyKey;
    const scroller = bodyEl.closest(".modal-body");
    const scrollTop = scroller.scrollTop;
    bodyEl.innerHTML = html;
    bodyEl.dataset.historyScope = scope;
    historyListHtml = html;
    bodyEl.querySelectorAll("details[data-history-key]").forEach((entry) => {
      if (openRows.has(entry.dataset.historyKey)) entry.open = true;
      if (entry.dataset.historyKey === focusKey) entry.querySelector("summary")?.focus({ preventScroll: true });
    });
    if (sameScope) scroller.scrollTop = scrollTop;
    else if (scroller) scroller.scrollTop = 0;
  }

  async function loadAiHistory() {
    const requestId = ++historyRequestId;
    const bodyEl = $("hist-body");
    const scope = historyScope(app.history.date, app.history.code);
    const hasRendered = Boolean(bodyEl.dataset.historyScope);
    clearTimeout(historyLoadingTimer);
    if (!hasRendered) {
      historyListHtml = "";
      bodyEl.innerHTML = '<div class="modal-empty"><span>正在读取历史研判记录…</span></div>';
    } else if (bodyEl.dataset.historyScope !== scope) {
      historyLoadingTimer = setTimeout(() => bodyEl.classList.add("is-soft-loading"), 160);
    }
    bodyEl.setAttribute("aria-busy", "true");
    const qs = new URLSearchParams();
    if (app.history.date) qs.set("date", app.history.date);
    if (app.history.code) qs.set("code", app.history.code);
    qs.set("mode", app.history.mode || "auto");
    qs.set("limit", "150");
    qs.set("include_report", app.history.tab === "report" ? "1" : "0");
    try {
      const response = await fetch(`/api/ai/history?${qs.toString()}`);
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const res = await response.json();
      if (requestId !== historyRequestId) return;
      app.history.data = res;
      if (!app.history.date && res.selected_date) app.history.date = res.selected_date;
      renderAiHistory(res);
    } catch (e) {
      if (requestId !== historyRequestId) return;
      const message = `加载失败：${e.message}`;
      if (hasRendered) {
        const meta = $("hist-meta");
        meta.textContent = message;
        meta.classList.add("history-error");
      } else {
        bodyEl.innerHTML = `<div class="modal-empty history-error"><span>${esc(message)}</span></div>`;
      }
    } finally {
      if (requestId === historyRequestId) {
        clearTimeout(historyLoadingTimer);
        bodyEl.classList.remove("is-soft-loading");
        bodyEl.removeAttribute("aria-busy");
      }
    }
  }

  function _groupByStock(items, profiles) {
    const orderMap = new Map((profiles || []).map((p, i) => [p.code, i]));
    const groups = new Map();
    for (const item of items) {
      const code = item.code || "unknown";
      if (!groups.has(code)) {
        groups.set(code, { code, name: item.name || code, items: [] });
      }
      groups.get(code).items.push(item);
    }
    return [...groups.values()].sort((a, b) => (orderMap.get(a.code) ?? 99) - (orderMap.get(b.code) ?? 99));
  }

  function renderAiHistory(res) {
    const dates = Array.isArray(res.dates) ? res.dates.slice() : [];
    const selDate = res.selected_date || "";
    if (selDate && !dates.includes(selDate)) dates.unshift(selDate);
    const dateEl = $("hist-date");
    const datesSig = dates.length ? dates.join("|") : "__empty__";
    if (dateEl.dataset.datesSig !== datesSig) {
      dateEl.innerHTML = dates.length
        ? dates.map((d) => `<option value="${esc(d)}">${esc(d)}</option>`).join("")
        : `<option value="${esc(selDate)}">${esc(selDate || "暂无记录")}</option>`;
      dateEl.dataset.datesSig = datesSig;
    }
    dateEl.value = selDate;
    enhanceAppleSelects($("ai-history-modal"));

    const profiles = Array.isArray(res.profiles) ? res.profiles : [];
    renderHistStockPills(profiles, res.by_code || {});

    const counts = res.counts || {};
    const shadow = Array.isArray(res.shadow) ? res.shadow : [];
    const formal = Array.isArray(res.formal) ? res.formal : [];

    $("hist-cnt-shadow").textContent = String(counts.n ?? shadow.length);
    $("hist-cnt-formal").textContent = String(formal.length);
    const meta = $("hist-meta");
    meta.classList.remove("history-error");
    meta.textContent = `影子 ${counts.n ?? 0} 条 · 候选 ${counts.candidates ?? 0} · 观察 ${counts.watches ?? 0} · 正式审核 ${formal.length} 条`;

    $("hist-tabs").querySelectorAll(".seg-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.histTab === app.history.tab);
      btn.setAttribute("aria-pressed", String(btn.dataset.histTab === app.history.tab));
    });
    syncLiquidIndicator($("hist-tabs"), { underline: true });
    const modeBar = $("hist-mode-bar");
    const isShadow = app.history.tab === "shadow";
    const wasModeHidden = modeBar.classList.contains("hidden");
    modeBar.classList.toggle("hidden", !isShadow);
    modeBar.querySelectorAll(".seg-btn").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.histMode === app.history.mode);
      btn.setAttribute("aria-pressed", String(btn.dataset.histMode === app.history.mode));
    });
    if (isShadow) syncLiquidIndicator(modeBar, { instant: wasModeHidden });

    const bodyEl = $("hist-body");
    const scope = historyScope(selDate, res.code);

    if (app.history.tab === "report") {
      paintHistoryEntries(bodyEl, scope, `<pre class="report-pre">${esc(res.shadow_report || "所选日期暂无影子日报。")}</pre>`);
      return;
    }

    const entryHtml = (item, primary, status, note, detail) => {
      const key = item.id ?? [item.ts, item.code, item.market_version, item.op].join("|");
      const time = String(item.ts || "").slice(11, 19) || item.ts || "--";
      return `<details class="history-entry" data-history-key="${esc(key)}">
        <summary class="history-summary">
          <span class="history-facts"><time class="history-time">${esc(time)}</time><strong>${esc(item.name || item.code)}</strong>${primary}</span>
          <span class="history-status">${status}</span>
          <span class="history-note">${esc(note || "暂无判断说明")}</span>
          <svg class="work-icon history-chevron" aria-hidden="true"><use href="/static/vendor/workspace-icons.svg#chevron-down"></use></svg>
        </summary>
        <div class="history-detail">${detail}</div>
      </details>`;
    };
    const listHtml = (rows, renderer, kind) => {
      const list = (items) => `<div class="hist-list">${items.map(renderer).join("")}</div>`;
      if (res.code) return list(rows);
      return _groupByStock(rows, profiles).map((group) => `
        <section class="hist-stock-group">
          <div class="hist-group-head">
            <div class="hist-group-title">${esc(group.name)} <span class="hist-group-code">${esc(group.code)} · ${group.items.length} 条${kind}</span></div>
            <button type="button" class="hist-group-btn" data-pick-hist-code="${esc(group.code)}">仅看该股</button>
          </div>${list(group.items)}
        </section>`).join("");
    };

    if (app.history.tab === "formal") {
      if (!formal.length) {
        paintHistoryEntries(bodyEl, scope, `<div class="modal-empty"><span>${esc(selDate)} ${res.code ? `(${esc(res.code)}) ` : ""}暂无正式规则 AI 审核记录。</span>${res.code ? `<button type="button" class="hud-btn-mini" id="btn-hist-all-code">查看全部分组</button>` : ""}</div>`);
        return;
      }
      const renderFormal = (item) => {
        const side = item.side === "BUY_T" ? "up" : "down";
        const decision = item.approved ? "批准" : "否决";
        const primary = `<span>${esc(item.op)}</span><b class="${side}">${item.side === "BUY_T" ? "正T买" : "倒T卖"}</b>`;
        const status = `<span data-history-state="${item.approved ? "approved" : "declined"}">${decision}</span><b>评分 ${esc(item.ai_score ?? "--")}</b>`;
        const note = item.ai_reason || item.ai_note || item.ai_error || "";
        const detail = `<div class="history-fieldrow">
          <span>标的 <b>${esc(item.code)}</b></span><span>触发价 <b>¥${fpxCode(item.price, item.code)}</b></span>
          <span>止盈 <b class="up">${fpxCode(item.target, item.code)}</b></span><span>止损 <b class="down">${fpxCode(item.stop, item.code)}</b></span>
          <span>审核 <b>${esc(item.ai_action || "--")} · ${decision}</b></span><span>状态 <b>${esc(item.state || "--")}</b></span>
          <span>事后复盘 <b>${item.v_result ? `${esc(item.v_result)} ${fpct(item.v_net, true)}` : "--"}</b></span>
        </div>`;
        return entryHtml(item, primary, status, note, detail);
      };
      paintHistoryEntries(bodyEl, scope, listHtml(formal, renderFormal, "审核"));
      return;
    }

    const fmtHistFwd = (val, fav) => finite(val)
      ? `<span class="${cls(val)}" title="${finite(fav) ? `期间有利极值 ${fav > 0 ? "+" : ""}${fav.toFixed(2)}%` : "固定窗口无偏收盘收益"}">${val > 0 ? "+" : ""}${val.toFixed(2)}%</span>`
      : "--";

    // Shadow AI tab
    if (!shadow.length) {
      paintHistoryEntries(bodyEl, scope, `<div class="modal-empty"><span>${esc(selDate)} 当前筛选下暂无影子 AI 判断记录。</span>${app.history.mode !== "auto" && app.history.mode !== "all" ? `<button type="button" class="hud-btn-mini" id="btn-hist-show-all">显示含 PASS 的全部记录</button>` : ""}${res.code ? `<button type="button" class="hud-btn-mini" id="btn-hist-all-code">查看全部分组</button>` : ""}</div>`);
      return;
    }

    const filterNote = res.resolved_mode === "key" && (counts.n || 0) > (counts.key_actions || 0)
      ? `<div class="history-filter-note">
           <span>当前显示 ${shadow.length} 条候选与观察${shadow.length < counts.key_actions ? `，共 ${counts.key_actions} 条` : ""}。</span>
           <button type="button" class="hud-btn-mini" id="btn-hist-show-all">查看全部类型（${counts.n}）</button>
         </div>`
      : "";

    const renderCard = (item) => {
      const vj = item.verdict_json && typeof item.verdict_json === "object" ? item.verdict_json : {};
      const act = String(item.action || vj.action || "--");
      const actCls = act === "CANDIDATE" ? "act-cand" : (act === "WATCH" ? "act-watch" : "act-wait");
      const direction = item.direction || vj.direction || "NONE";
      const dir = _dirLabel(direction);
      const conf = fmtConf(item.confidence ?? vj.confidence);
      const ev = _asList(item.evidence).length ? _asList(item.evidence) : _asList(vj.evidence);
      const cev = _asList(item.counter_evidence).length ? _asList(item.counter_evidence) : _asList(vj.counter_evidence);
      const rawNote = shadowSummary(item, vj) || "--";
      const note = _cleanAiNote(rawNote) || rawNote;
      const regime = String(item.regime || vj.regime || "").trim();
      const showRegime = regime && regime !== note && !note.startsWith(regime);
      const invReasons = Array.isArray(item.invalid_reasons) && item.invalid_reasons.length ? item.invalid_reasons : [];
      const isNormalPass = !item.eligible && !item.superseded && act === "PASS" && !invReasons.length;
      const statusText = item.eligible ? "有效" : (item.superseded ? "已更新" : (isNormalPass ? "观望 (PASS)" : "淘汰"));
      const latSec = finite(item.ai_ms) ? (item.ai_ms >= 1000 ? `${(item.ai_ms / 1000).toFixed(1)}s` : `${item.ai_ms}ms`) : "--";
      const confirmTxt = item.confirmation || vj.confirmation || "";
      const invalidTxt = item.invalidation || vj.invalidation || "";
      const sideClass = direction === "BUY_T" ? "up" : (direction === "SELL_T" ? "down" : "flat");
      const actionName = { CANDIDATE: "候选", WATCH: "观察", PASS: "观望" }[act] || act;
      const primary = `<span class="history-action" data-kind="${actCls}" title="${esc(act)}">${esc(actionName)}</span><b class="${sideClass}">${esc(dir)}</b>`;
      const status = `<span class="${item.eligible ? "accent" : ""}" title="${esc(invReasons.join("；"))}">${esc(statusText)}</span>${conf === null ? "" : `<b>置信 ${conf}%</b>`}`;
      const detail = `<div class="history-fieldrow">
          <span>标的 <b>${esc(item.code)}</b></span>${finite(item.asked_price) ? `<span>研判价 <b>¥${fpxCode(item.asked_price, item.code)}</b></span>` : ""}
          <span>动作 <b>${esc(act)}</b></span><span>模型耗时 <b>${latSec}</b></span>
          ${showRegime ? `<span>盘面 <b>${esc(regime)}</b></span>` : ""}
        </div>
        ${(ev.length || cev.length) ? `
          <div class="hist-ev">
            <div class="hist-ev-box bull"><strong class="hist-ev-title">支持依据</strong>
              <ul>${ev.length ? ev.map(x => `<li>${esc(x)}</li>`).join("") : "<li>暂无</li>"}</ul>
            </div>
            <div class="hist-ev-box bear"><strong class="hist-ev-title">风险与反方</strong>
              <ul>${cev.length ? cev.map(x => `<li>${esc(x)}</li>`).join("") : "<li>暂无</li>"}</ul>
            </div>
          </div>` : ""}
        ${(confirmTxt || invalidTxt) ? `<div class="hist-triggers">
          ${confirmTxt ? `<div class="hist-trig-row"><span class="hist-trig-k confirm">确认</span><span>${esc(confirmTxt)}</span></div>` : ""}
          ${invalidTxt ? `<div class="hist-trig-row"><span class="hist-trig-k invalid">失效</span><span>${esc(invalidTxt)}</span></div>` : ""}
        </div>` : ""}
        <div class="hist-fwd">
          ${invReasons.length ? `<span>状态说明：${esc(invReasons.join("；"))}</span>` : ""}
          <span class="hist-fwd-chips">
            <span class="hist-fwd-chip">收盘 5m ${fmtHistFwd(item.fwd_5m_pct, item.fwd_5m_favorable_pct)}</span>
            <span class="hist-fwd-chip">15m ${fmtHistFwd(item.fwd_15m_pct, item.fwd_15m_favorable_pct)}</span>
            <span class="hist-fwd-chip">30m ${fmtHistFwd(item.fwd_30m_pct, item.fwd_30m_favorable_pct)}</span>
          </span>
        </div>`;
      return entryHtml(item, primary, status, note, detail);
    };
    paintHistoryEntries(bodyEl, scope, filterNote + listHtml(shadow, renderCard, "判断"));
  }

  // 工具弹窗与行情在同一页，使用键盘时让焦点留在当前工作区。
  let activeToolDialog = null;
  let toolOpener = null;

  function setWorkbenchInert(inert) {
    document.querySelectorAll(".skip-workspace, .work-mast, .work-shell").forEach((region) => {
      region.inert = inert;
    });
  }

  function keepToolDialogFocus(event) {
    if (!activeToolDialog || event.key !== "Tab") return;
    if (_activeApDropdown) {
      const trigger = _activeApDropdown.trigger;
      closeAppleDropdown();
      trigger.focus({ preventScroll: true });
    }
    const controls = [...activeToolDialog.querySelectorAll("button, a[href], summary, input, select, textarea, [tabindex]")]
      .filter((el) => el.tabIndex >= 0 && !el.matches(":disabled") && el.getClientRects().length);
    const first = controls[0];
    const last = controls.at(-1);
    const current = document.activeElement;
    if (!first) return;
    if (event.shiftKey ? current === first || !controls.includes(current) : current === last) {
      event.preventDefault();
      (event.shiftKey ? last : first).focus();
    }
  }

  function syncModalScrollLock() {
    const anyOpen = Boolean(document.querySelector(".hud-modal:not(.hidden)"));
    document.documentElement.classList.toggle("modal-open", anyOpen);
    document.body.classList.toggle("modal-open", anyOpen);
  }

  function openModal(id, opts = {}) {
    const modal = $(id);
    if ((id === "settings-modal" || id === "report-modal") && modal.classList.contains("hidden")) {
      const opener = document.activeElement;
      toolOpener = opener?.closest("#notice-center") ? $("notice-center").querySelector("summary") : opener;
      activeToolDialog = modal;
      setWorkbenchInert(true);
    }
    $("notice-center").open = false;
    modal.classList.remove("hidden");
    syncModalScrollLock();
    if (activeToolDialog === modal) {
      const title = $(modal.getAttribute("aria-labelledby"));
      title.tabIndex = -1;
      title.focus({ preventScroll: true });
    }
    if (id === "push-modal") {
      app.dirtyPush = {};
      app.clearedPush = {};
      renderPushModal(true);
    } else if (id === "settings-modal") {
      if (opts.tab) app.settings.tab = opts.tab;
      app.settings.form = null;
      app.settings.overview = null;
      app.settings.probeError = "";
      app.settings.feedback = null;
      app.settings.testRes = null;
      app.dirtyPush = {};
      app.clearedPush = {};
      loadLlmOverview({ resetForm: true, useServerActive: true, renderLoading: true });
    } else if (id === "report-modal") {
      loadReport();
    } else if (id === "ai-history-modal") {
      loadAiHistory();
    }
    syncAllLiquidIndicators(true);
  }

  function closeModal(id) {
    const modal = $(id);
    if (modal.classList.contains("hidden")) return;
    closeAppleDropdown();
    modal.classList.add("hidden");
    syncModalScrollLock();
    if (modal === activeToolDialog) {
      activeToolDialog = null;
      setWorkbenchInert(false);
      const opener = toolOpener?.isConnected && toolOpener !== document.body && toolOpener.getClientRects().length
        ? toolOpener : $(id === "settings-modal" ? "btn-settings" : "btn-report");
      opener.focus({ preventScroll: true });
      toolOpener = null;
    }
  }

  /* -------------------- 顶部历史交易日只读回看 -------------------- */

  function getReplayNeighbors() {
    const days = Array.isArray(app.replay.days) ? app.replay.days : [];
    if (!days.length) return { prevDate: null, nextDate: null };
    if (!app.replay.date) {
      return { prevDate: days[0].date, nextDate: null };
    }
    const idx = days.findIndex((d) => d.date === app.replay.date);
    if (idx === -1) {
      const older = days.find((d) => d.date < app.replay.date);
      const newer = [...days].reverse().find((d) => d.date > app.replay.date);
      return {
        prevDate: older ? older.date : null,
        nextDate: newer ? newer.date : "__LIVE__",
      };
    }
    return {
      prevDate: idx < days.length - 1 ? days[idx + 1].date : null,
      nextDate: idx > 0 ? days[idx - 1].date : "__LIVE__",
    };
  }

  function setReplayLoadingState(on) {
    for (const id of ["btn-work-date", "btn-work-date-mobile"]) {
      const el = $(id);
      if (el) el.classList.toggle("is-loading", Boolean(on));
    }
  }

  function renderDateNavigationControls(data) {
    const isReplay = Boolean(data?.replay_mode);
    const { prevDate, nextDate } = getReplayNeighbors();
    const prevBtn = $("btn-date-prev");
    const nextBtn = $("btn-date-next");
    const rPrevBtn = $("btn-replay-prev");
    const rNextBtn = $("btn-replay-next");
    if (prevBtn) prevBtn.disabled = !prevDate;
    if (nextBtn) nextBtn.disabled = !isReplay || !nextDate;
    if (rPrevBtn) rPrevBtn.disabled = !prevDate;
    if (rNextBtn) {
      rNextBtn.disabled = !isReplay || !nextDate;
      rNextBtn.textContent = nextDate === "__LIVE__" ? "回到实时" : "下一日";
    }
  }

  function renderDatePopover() {
    const listEl = $("date-popover-list");
    const metaEl = $("date-popover-meta");
    if (!listEl) return;
    const liveRef = app.liveData || (!app.replay.date ? app.data : null);
    const liveDate = liveRef?.date || "";
    const livePhase = liveRef?.phase || "实时";
    const days = Array.isArray(app.replay.days) ? app.replay.days : [];
    const curStock = currentStock();
    const curCode = curStock?.code || app.selectedCode || "";
    const curName = curStock?.name || curCode;
    if (metaEl) {
      metaEl.textContent = days.length ? `${curName ? `${curName} · ` : ""}共 ${days.length} 个交易日` : "读取中…";
    }
    const checkSvg = '<svg class="date-opt-check" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M20 6 9 17l-5-5"/></svg>';
    const isLive = !app.replay.date;
    const liveHtml = `
      <button type="button" class="date-opt date-opt-live ${isLive ? "active" : ""}" role="option" aria-selected="${isLive}" data-pick-day="__LIVE__">
        <span class="date-opt-main">
          <i class="date-live-dot" aria-hidden="true"></i>
          <span class="date-opt-day">${esc(liveDate || "今日")}</span>
          <span class="date-opt-wk">实时 / 今日</span>
        </span>
        <span class="date-opt-badges">
          <span class="date-chip">${esc(livePhase)}</span>
          ${isLive ? checkSvg : ""}
        </span>
      </button>
    `;
    const histHtml = days.length
      ? days.map((d) => {
        const active = app.replay.date === d.date;
        const badges = [];
        const curInfo = curCode && d.by_code ? d.by_code[curCode] : null;
        if (curInfo && (curInfo.signals || 0) > 0) {
          const opsList = Array.isArray(curInfo.ops) && curInfo.ops.length ? curInfo.ops : ["信号"];
          const opsTxt = opsList.length > 1 ? `${opsList[0]}+` : opsList[0];
          const cntTxt = curInfo.signals > 1 ? `×${curInfo.signals}` : "";
          badges.push(`<span class="date-chip sig-cur" title="当前标的当日触发：${esc(opsList.join(" / "))}">${esc(opsTxt)}${cntTxt}</span>`);
        } else if ((d.signals || 0) > 0) {
          badges.push(`<span class="date-chip sig" title="全自选池当日共 ${d.signals} 条信号">全池 ${d.signals}信号</span>`);
        }
        if ((d.shadow_total || 0) > 0) badges.push(`<span class="date-chip ai">AI ${d.shadow_total}</span>`);
        if (!badges.length || !d.has_minutes) {
          badges.push(`<span class="date-chip">${d.has_minutes ? "分时" : "无分时"}</span>`);
        }
        return `
          <button type="button" class="date-opt ${active ? "active" : ""}" role="option" aria-selected="${active}" data-pick-day="${esc(d.date)}">
            <span class="date-opt-main">
              <span class="date-opt-day">${esc(d.date)}</span>
              <span class="date-opt-wk">${esc(d.weekday || "")}</span>
            </span>
            <span class="date-opt-badges">
              ${badges.join("")}
              ${active ? checkSvg : ""}
            </span>
          </button>
        `;
      }).join("")
      : `<div class="date-popover-empty">暂无更早的历史交易日记录</div>`;

    const fullHtml = `${liveHtml}<div class="date-popover-divider"></div>${histHtml}`;
    if (listEl._datePopoverHtml !== fullHtml) {
      listEl.innerHTML = fullHtml;
      listEl._datePopoverHtml = fullHtml;
    }
  }

  function closeDatePopover(restoreFocus = false) {
    const pop = $("date-picker-popover");
    if (!pop || pop.classList.contains("hidden")) return;
    pop.classList.add("hidden");
    app.replay.open = false;
    $("btn-work-date")?.setAttribute("aria-expanded", "false");
    $("btn-work-date-mobile")?.setAttribute("aria-expanded", "false");
    if (restoreFocus) {
      const mobileBtn = $("btn-work-date-mobile");
      const deskBtn = $("btn-work-date");
      const target = (deskBtn && deskBtn.offsetParent !== null) ? deskBtn : mobileBtn;
      target?.focus({ preventScroll: true });
    }
  }

  function openDatePopover() {
    const pop = $("date-picker-popover");
    if (!pop) return;
    $("notice-center").open = false;
    closeAppleDropdown();
    app.replay.open = true;
    renderDatePopover();
    pop.classList.remove("hidden");
    $("btn-work-date")?.setAttribute("aria-expanded", "true");
    $("btn-work-date-mobile")?.setAttribute("aria-expanded", "true");
    const activeRow = $("date-popover-list")?.querySelector(".date-opt.active");
    activeRow?.scrollIntoView({ block: "nearest" });
    if (!app.replay.days.length || Date.now() - app.replay.daysLoadedAt > 60000) {
      loadReplayDays(true).catch(() => {});
    }
  }

  function toggleDatePopover() {
    if (app.replay.open) closeDatePopover(false);
    else openDatePopover();
  }

  async function loadReplayDays(force = false) {
    if (!force && app.replay.days.length && Date.now() - app.replay.daysLoadedAt < 60000) {
      return app.replay.days;
    }
    try {
      const res = await fetch("/api/replay/days", { cache: "no-store" });
      if (!res.ok) return app.replay.days;
      const body = await res.json();
      if (Array.isArray(body?.days)) {
        app.replay.days = body.days;
        app.replay.daysLoadedAt = Date.now();
        renderDateNavigationControls(app.data);
        if (app.replay.open) renderDatePopover();
      }
    } catch (_) {}
    return app.replay.days;
  }

  async function enterReplayDate(dateStr) {
    if (!dateStr || dateStr === "__LIVE__") {
      exitReplayMode();
      return;
    }
    closeDatePopover(false);
    if (app.replay.date === dateStr && app.replay.data) return;
    app.followSignal = null;

    const cached = app.replay.cache[dateStr];
    if (cached) {
      app.replay.seq += 1;
      app.replay.loading = false;
      setReplayLoadingState(false);
      app.replay.date = dateStr;
      app.replay.data = cached;
      app.data = cached;
      renderAll();
      return;
    }

    const reqSeq = ++app.replay.seq;
    app.replay.loading = true;
    const loadTimer = setTimeout(() => {
      if (app.replay.seq === reqSeq && app.replay.loading) setReplayLoadingState(true);
    }, 120);
    try {
      const res = await fetch(`/api/replay/day?date=${encodeURIComponent(dateStr)}`, { cache: "no-store" });
      const payload = await res.json().catch(() => null);
      if (reqSeq !== app.replay.seq) return;
      if (!res.ok || !payload || !Array.isArray(payload.stocks)) {
        throw new Error(payload?.error || `HTTP ${res.status}`);
      }
      const cacheKeys = Object.keys(app.replay.cache);
      if (cacheKeys.length >= 24) delete app.replay.cache[cacheKeys[0]];
      app.replay.cache[dateStr] = payload;
      app.replay.date = dateStr;
      app.replay.data = payload;
      app.data = payload;
      renderAll();
    } catch (e) {
      if (reqSeq === app.replay.seq) {
        notifyAction(`加载 ${dateStr} 历史回看失败：${e.message}`, "danger");
      }
    } finally {
      if (reqSeq === app.replay.seq) {
        clearTimeout(loadTimer);
        app.replay.loading = false;
        setReplayLoadingState(false);
      }
    }
  }

  function exitReplayMode() {
    closeDatePopover(false);
    app.replay.seq += 1;
    app.replay.loading = false;
    setReplayLoadingState(false);
    if (!app.replay.date) return;
    app.replay.date = null;
    app.replay.data = null;
    app.followSignal = null;
    if (app.liveData) {
      app.data = app.liveData;
      renderAll();
    } else {
      refreshOnce().catch(() => {});
    }
  }

  /* -------------------- 主渲染管线 -------------------- */

  function showWorkspaceView(view, navigate = false) {
    const buttons = Array.from(document.querySelectorAll(".view-nav [data-view-link]"));
    const nav = buttons.find((button) => button.dataset.viewLink === view) || buttons[0];
    const active = nav.dataset.viewLink;
    document.querySelectorAll(".view-panel").forEach((panel) => {
      panel.hidden = panel.id !== "view-" + active;
    });
    buttons.forEach((button) => {
      if (button === nav) button.setAttribute("aria-current", "page");
      else button.removeAttribute("aria-current");
    });
    $("view-label").textContent = nav.querySelector("span").textContent;
    $("notice-center").open = false;
    if (navigate && location.hash !== "#" + active) history.pushState(null, "", "#" + active);
    const stock = currentStock();
    if (active === "market" && stock) {
      if (!chartCtrl) chartCtrl = new ChartController();
      chartCtrl.update(stock);
    } else if (chartCtrl) {
      chartCtrl._resetTouchDetailInteraction();
      chartCtrl.motion.finish();
    }
    if (stock) renderWorkContext(app.data, stock);
    syncAllLiquidIndicators(true);
    if (navigate) {
      nav.focus({ preventScroll: true });
      window.scrollTo(0, 0);
    }
  }

  function renderWorkContext(data, stock) {
    const day = data.date || "";
    const isReplay = Boolean(data.replay_mode);
    const date = $("work-date");
    date.textContent = day;
    date.dateTime = day;
    const dateTag = $("work-date-tag");
    if (dateTag) dateTag.classList.toggle("hidden", !isReplay);
    $("btn-work-date")?.classList.toggle("is-replay", isReplay);
    const mBtn = $("btn-work-date-mobile");
    if (mBtn) {
      mBtn.classList.toggle("is-replay", isReplay);
      const mLbl = $("work-date-mobile");
      if (mLbl) mLbl.textContent = isReplay ? `回看 ${day.slice(5)}` : (day || "--");
    }
    const replayBanner = $("replay-banner");
    if (replayBanner) {
      replayBanner.hidden = !isReplay;
      if (isReplay) {
        $("replay-banner-date").textContent = `${day}${data.replay_weekday ? ` (${data.replay_weekday})` : ""}`;
      }
    }
    const sigTitle = $("signals-card-title");
    if (sigTitle) sigTitle.textContent = isReplay ? "当日信号台账" : "今日信号台账";
    renderDateNavigationControls(data);

    const delayed = !isReplay && stock.stale && !isOffMarketMode(data);
    const quoteContext = $("quote-context");
    quoteContext.textContent = isReplay
      ? `历史收盘 · ${day}${data.replay_weekday ? ` (${data.replay_weekday})` : ""}`
      : delayed ? "行情已过期 · 自动信号暂停"
      : stock.chart_preview ? `分时回看 ${stock.preview_date || ""}` : "";
    quoteContext.classList.toggle("stale-quote", Boolean(delayed));
    const windows = (data.rules?.windows || []).map((slot) => `<span>${esc(slot)}</span>`).join("");
    setHtmlIfChanged("trade-windows", $("trade-windows"), windows, windows || "未配置");

    const carried = stock.overnight_positions || [];
    let action = "";
    if (!isReplay) {
      if (stock.position?.pending_close || carried.some((position) => position.pending_close)) action = "出场已触发，等待确认平仓";
      else if (stock.pending) action = `${stock.pending.op || "做 T 信号"} · 等待确认成交`;
      else if (carried.length) action = `${carried.length} 笔隔夜持仓正在跟踪`;
      else if (stock.position) action = "持仓正在跟踪";
      else if (stock.state === "IDLE" && stock.verdict?.can_force_confirm && stock.verdict.id) action = "规则信号待人工复核";
    }
    $("execution-indicator").classList.toggle("hidden", !action);
    $("position-status").textContent = action;
    $("position-shortcut").hidden = isReplay || !action || !$("view-execution").hidden;
    const checks = stock.checks || {};
    const firedSet = new Set(stock.fired || []);
    const opsPulse = ["急跌错杀", "龙头补涨", "脉冲衰竭"].map((op) => {
      const list = Array.isArray(checks[op]) ? checks[op] : [];
      const okN = list.filter((c) => c.ok).length;
      const totN = list.length;
      const pct = totN ? Math.round((okN / totN) * 100) : 0;
      const isFired = firedSet.has(op);
      return `<div class="quick-op-row ${isFired ? "fired" : ""}">
        <span class="quick-op-name">${esc(op)}</span>
        <span class="quick-op-track"><i style="width:${pct}%"></i></span>
        <span class="quick-op-ratio">${totN ? `${okN}/${totN}` : "待机"}</span>
      </div>`;
    }).join("");
    const quickStateText = isReplay
      ? ((stock.t_count || 0) > 0
        ? `当日实盘做 T ${stock.t_count} 笔`
        : ((stock.signal_count || 0) > 0 ? `当日共产生 ${stock.signal_count} 条放行信号` : "历史收盘只读"))
      : (action || STATE_LABELS[stock.state] || "等待数据");
    const html = `<dl class="quick-metrics"><div><dt>${isReplay ? "当日信号" : "触发信号"}</dt><dd>${esc(stock.signal_count ?? 0)}</dd></div><div><dt>${isReplay ? "当日做 T" : "做 T 成交"}</dt><dd>${esc(stock.t_count ?? 0)}</dd></div></dl>
      <div class="quick-ops-pulse" aria-label="三算子就绪状态">${opsPulse}</div>
      <p class="quick-state">${esc(quickStateText)}</p>`;
    setHtmlIfChanged("execution-overview", $("execution-overview"), html, html);
  }

  function renderAll() {
    const data = app.data;
    if (!data) return;
    const stock = currentStock();
    if (!stock) {
      chartCtrl?._resetTouchDetailInteraction();
      return;
    }
    app.selectedCode = stock.code;
    localStorage.setItem("quant_t0_code", stock.code);

    const anyLiveAi = (data.stocks || []).some((s) => Boolean(s.live_ai?.latest || (s.signals || []).length));
    if (!data.replay_mode && !anyLiveAi) loadStandbyHistoryPreview();

    renderTopbar(data);
    renderWorkContext(data, stock);
    renderBanner(stock);
    renderKpiRibbon(stock);
    renderChartChrome(stock);
    if (!$("view-market").hidden) {
      if (!chartCtrl) chartCtrl = new ChartController();
      chartCtrl.update(stock);
    }
    renderOrderBook(stock);
    renderAnchors(stock);
    renderOps(stock);
    renderShadowAI(stock, data.live_ai);
    renderExec(stock);
    renderSignals(stock);
    if (app.replay.open) renderDatePopover();
    if (!$("push-modal").classList.contains("hidden")) renderPushModal(false);
    if (!$("settings-modal").classList.contains("hidden") && app.settings.tab === "push") renderSettingsModal(false);
  }

  /* -------------------- 事件绑定与 SSE 数据流 -------------------- */

  function bindEvents() {
    showWorkspaceView(location.hash.slice(1));
    window.addEventListener("hashchange", () => showWorkspaceView(location.hash.slice(1)));
    $("tabs").addEventListener("click", (ev) => {
      const btn = ev.target.closest(".stock-tab");
      if (!btn || btn.dataset.code === app.selectedCode) return;
      app.selectedCode = btn.dataset.code;
      renderAll();
      const symbol = $("quote-heading").querySelector(".quote-symbol");
      if (symbol?.animate && !window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
        symbol.animate([{ color: "var(--accent)" }, { color: getComputedStyle(symbol).color }], {
          duration: 160, easing: "ease-out",
        });
      }
    });

    $("op-tabs").addEventListener("click", (ev) => {
      const btn = ev.target.closest(".op-pill");
      if (!btn || btn.dataset.op === app.focusedOp) return;
      app.focusedOp = btn.dataset.op;
      renderOps(currentStock());
    });

    $("signals-body").addEventListener("click", async (ev) => {
      const followBtn = ev.target.closest("[data-follow-sig]");
      if (followBtn) {
        ev.stopPropagation();
        const st = currentStock();
        if (!st) return;
        const sid = Number(followBtn.dataset.followSig);
        app.followSignal = { code: st.code, id: sid };
        app.manualOpenOpen[st.code] = false;
        app.domSigs["exec-body"] = "";
        app.domSigs["exec-struct"] = "";
        renderExec(st);
        $("exec-body")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
        setTimeout(() => $("follow-px")?.focus(), 120);
        return;
      }
      const stopRefBtn = ev.target.closest("[data-stop-ref]");
      if (stopRefBtn) {
        ev.stopPropagation();
        const sid = Number(stopRefBtn.dataset.stopRef);
        stopRefBtn.disabled = true;
        try {
          const res = await postJson("/api/signal/stop_ref", { id: sid });
          if (res?.result && res.result !== "ok") notifyAction(res.result, "danger");
          else notifyAction(`已停止指令 #${sid} 的参考跟踪与提醒邮件。`, "info");
          await refreshOnce();
        } catch (e) {
          notifyAction(`停止参考跟踪失败：${e.message}`, "danger");
          stopRefBtn.disabled = false;
        }
        return;
      }
      const reopenBtn = ev.target.closest("[data-reopen-pos]");
      if (reopenBtn) {
        ev.stopPropagation();
        const sid = Number(reopenBtn.dataset.reopenPos);
        reopenBtn.disabled = true;
        try {
          const res = await postJson("/api/position/reopen", { id: sid });
          if (res?.result && res.result !== "ok") notifyAction(res.result, "danger");
          else notifyAction(`已撤销自动结单，指令 #${sid} 已恢复 3 秒动态盯盘（请核对挂单价）。`, "info");
          await refreshOnce();
        } catch (e) {
          notifyAction(`恢复盯盘失败：${e.message}`, "danger");
          reopenBtn.disabled = false;
        }
        return;
      }
      const editCloseBtn = ev.target.closest("[data-edit-close]");
      if (editCloseBtn) {
        ev.stopPropagation();
        const sid = Number(editCloseBtn.dataset.editClose);
        const cur = editCloseBtn.dataset.curClose || "";
        const raw = window.prompt(`修正指令 #${sid} 的实际平仓成交价：`, cur);
        if (raw === null) return;
        const px = parseFloat(raw);
        if (!Number.isFinite(px) || px <= 0) {
          notifyAction("请输入有效的正数平仓价格。", "danger");
          return;
        }
        editCloseBtn.disabled = true;
        try {
          const res = await postJson("/api/signal/close_price", { id: sid, price: px });
          if (res?.result && res.result !== "ok") notifyAction(res.result, "danger");
          else notifyAction(`已修正指令 #${sid} 平仓成交价为 ¥${px}。`, "info");
          await refreshOnce();
        } catch (e) {
          notifyAction(`修正平仓价失败：${e.message}`, "danger");
          editCloseBtn.disabled = false;
        }
        return;
      }
      const tr = ev.target.closest("tr[data-op]");
      if (!tr) return;
      showWorkspaceView("research", true);
      app.focusedOp = tr.dataset.op;
      renderOps(currentStock());
      $("ops-body")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    });

    $("chart-mode-switch").addEventListener("click", (ev) => {
      const btn = ev.target.closest(".seg-btn");
      if (!btn || btn.dataset.mode === app.chartMode) return;
      app.chartMode = btn.dataset.mode;
      localStorage.setItem("quant_t0_chart_mode", app.chartMode);
      renderChartChrome(currentStock());
      if (chartCtrl) chartCtrl.update(currentStock());
    });

    $("chart-layers").addEventListener("click", (ev) => {
      const chip = ev.target.closest(".layer-chip");
      if (!chip) return;
      const key = chip.dataset.layer;
      app.layers[key] = !app.layers[key];
      renderChartChrome(currentStock());
      if (chartCtrl) chartCtrl.syncLayersVisibility();
    });

    $("btn-fit").addEventListener("click", () => {
      const btn = $("btn-fit");
      if (btn && !(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches)) {
        btn.classList.remove("fit-spinning");
        void btn.offsetWidth;
        btn.classList.add("fit-spinning");
        setTimeout(() => btn.classList.remove("fit-spinning"), 300);
      }
      if (chartCtrl) {
        chartCtrl.motion.finish();
        chartCtrl.fit();
      }
    });
    $("btn-work-date")?.addEventListener("click", (ev) => {
      ev.stopPropagation();
      toggleDatePopover();
    });
    $("btn-work-date-mobile")?.addEventListener("click", (ev) => {
      ev.stopPropagation();
      toggleDatePopover();
    });
    $("btn-date-prev")?.addEventListener("click", () => {
      const { prevDate } = getReplayNeighbors();
      if (prevDate) enterReplayDate(prevDate);
    });
    $("btn-date-next")?.addEventListener("click", () => {
      const { nextDate } = getReplayNeighbors();
      if (nextDate) enterReplayDate(nextDate);
    });
    $("btn-replay-prev")?.addEventListener("click", () => {
      const { prevDate } = getReplayNeighbors();
      if (prevDate) enterReplayDate(prevDate);
    });
    $("btn-replay-next")?.addEventListener("click", () => {
      const { nextDate } = getReplayNeighbors();
      if (nextDate) enterReplayDate(nextDate);
    });
    $("btn-replay-ai-log")?.addEventListener("click", () => {
      openHistoryModal({ date: app.replay.date || "", code: currentStock()?.code || "" });
    });
    $("btn-exit-replay")?.addEventListener("click", () => exitReplayMode());
    $("date-picker-popover")?.addEventListener("click", (ev) => {
      const opt = ev.target.closest("[data-pick-day]");
      if (opt) enterReplayDate(opt.dataset.pickDay);
    });
    $("btn-history").addEventListener("click", () => openHistoryModal({
      ...(app.replay.date ? { date: app.replay.date } : {}),
      code: currentStock()?.code || "",
    }));
    $("btn-shadow-hist").addEventListener("click", () => openHistoryModal({
      tab: "shadow",
      ...(app.replay.date ? { date: app.replay.date } : {}),
      code: currentStock()?.code || "",
    }));
    $("btn-hist-refresh").addEventListener("click", () => loadAiHistory());
    $("btn-report").addEventListener("click", () => openModal("report-modal"));
    $("btn-report-refresh").addEventListener("click", () => loadReport());
    $("btn-report-copy").addEventListener("click", () => copyReportText());
    $("btn-report-digest").addEventListener("click", async () => {
      const date = app.report.digestDate;
      if (!date || !app.report.digest) {
        notifyAction("还没有可重发的日小结。", "amber");
        return;
      }
      if (!window.confirm(`确认再次发送 ${date} 的日小结？这是手动操作，可能造成重复。`)) return;
      const btn = $("btn-report-digest");
      btn.disabled = true;
      const old = btn.textContent;
      btn.textContent = "已排队…";
      try {
        const res = await postJson("/api/digest/resend", { date });
        notifyAction(`已排队重发 ${res.date || date} 日小结。`, "info");
        setTimeout(loadReport, 1800);
      } catch (e) {
        notifyAction(`重发日小结失败：${e.message}`, "danger");
      } finally {
        btn.disabled = false;
        btn.textContent = old;
      }
    });
    $("report-range").addEventListener("click", (ev) => {
      const btn = ev.target.closest("[data-report-range]");
      if (!btn || btn.dataset.reportRange === app.report.range) return;
      app.report.range = btn.dataset.reportRange;
      $("report-range").querySelectorAll("[data-report-range]").forEach((x) => {
        x.classList.toggle("active", x === btn);
      });
      syncLiquidIndicator($("report-range"));
      loadReport();
    });
    $("btn-push").addEventListener("click", () => openModal("push-modal"));
    $("btn-settings").addEventListener("click", () => openModal("settings-modal"));
    $("btn-theme")?.addEventListener("click", () => {
      setTheme(currentTheme() === "titanium" ? "light" : "titanium");
    });
    $("btn-settings-refresh").addEventListener("click", () => {
      pullSettingsFormDom();
      loadLlmOverview({ resetForm: false, renderLoading: true });
    });

    $("settings-tabs").addEventListener("click", (ev) => {
      const btn = ev.target.closest("[data-settings-tab]");
      if (!btn || btn.dataset.settingsTab === app.settings.tab) return;
      if (app.settings.tab === "models") pullSettingsFormDom();
      app.settings.tab = btn.dataset.settingsTab;
      app.settings._tabChanged = true;
      renderSettingsModal(app.settings.tab === "push");
      if (app.settings.tab === "tokens" && !app.settings.overview && !app.settings.loading) {
        loadLlmOverview({ resetForm: false, renderLoading: true });
      }
    });

    $("hist-date").addEventListener("change", (ev) => {
      app.history.date = ev.target.value;
      loadAiHistory();
    });
    $("hist-stock-pills").addEventListener("click", (ev) => {
      const btn = ev.target.closest("[data-hist-code]");
      const code = btn?.dataset.histCode || "";
      if (!btn || code === (app.history.code || "")) return;
      app.history.code = code;
      syncHistoryControlsOptimistic();
      loadAiHistory();
    });
    $("hist-tabs").addEventListener("click", (ev) => {
      const btn = ev.target.closest("[data-hist-tab]");
      if (!btn || btn.dataset.histTab === app.history.tab) return;
      app.history.tab = btn.dataset.histTab;
      syncHistoryControlsOptimistic();
      if (app.history.tab === "report" && !app.history.data?.shadow_report) {
        loadAiHistory();
      } else if (app.history.data) {
        renderAiHistory(app.history.data);
      }
    });
    $("hist-mode-bar").addEventListener("click", (ev) => {
      const btn = ev.target.closest("[data-hist-mode]");
      if (!btn || btn.dataset.histMode === app.history.mode) return;
      app.history.mode = btn.dataset.histMode;
      syncHistoryControlsOptimistic();
      loadAiHistory();
    });
    $("hist-body").addEventListener("click", (ev) => {
      const pick = ev.target.closest("[data-pick-hist-code]");
      if (pick) {
        app.history.code = pick.dataset.pickHistCode || "";
        syncHistoryControlsOptimistic();
        loadAiHistory();
        return;
      }
      if (ev.target.id === "btn-hist-show-all") {
        app.history.mode = "all";
        syncHistoryControlsOptimistic();
        loadAiHistory();
      } else if (ev.target.id === "btn-hist-all-code") {
        app.history.code = "";
        syncHistoryControlsOptimistic();
        loadAiHistory();
      }
    });

    document.addEventListener("click", async (ev) => {
      const notice = $("notice-center");
      if (notice.open && !notice.contains(ev.target)) notice.open = false;
      if (app.replay.open && !ev.target.closest("#date-picker-popover, #btn-work-date, #btn-work-date-mobile")) {
        closeDatePopover(false);
      }
      const destination = ev.target.closest("[data-view-link]");
      if (destination) {
        showWorkspaceView(destination.dataset.viewLink, true);
        return;
      }
      const actBtn = ev.target.closest("[data-action]");
      if (actBtn) {
        const act = actBtn.dataset.action;
        if (act === "dismiss-notice") {
          $("action-feedback").hidden = true;
          app.actionNotice = null;
          app.domSigs.banner = "";
          if (currentStock()) renderBanner(currentStock());
          return;
        }
        if (act === "open-ai-settings") {
          openModal("settings-modal", { tab: "models" });
          return;
        }
        if (act === "retry-ai-notice") {
          actBtn.disabled = true;
          try {
            const res = await postJson("/api/settings/ai/notify_retry", {});
            notifyAction(res?.state === "sending" ? "已排队重发切备告警。" : "切备告警当前无需重发。", "info");
            await refreshOnce();
          } catch (e) {
            notifyAction(`重发切备告警失败：${e.message}`, "danger");
          } finally {
            actBtn.disabled = false;
          }
          return;
        }
        if (act === "reset-breaker") {
          actBtn.disabled = true;
          try {
            const res = await postJson("/api/live/reset_breaker", {});
            if (res?.result && res.result !== "ok") notifyAction(res.result, "danger");
            else notifyAction("已手动重置影子 AI 熔断，恢复接收最新行情推理。", "info");
            await refreshOnce();
          } catch (e) {
            notifyAction(`重置影子熔断失败：${e.message}`, "danger");
            actBtn.disabled = false;
          }
          return;
        }
      }
      const openHist = ev.target.closest("[data-open-history]");
      if (openHist) {
        openHistoryModal({
          tab: openHist.dataset.openHistory || "shadow",
          date: openHist.dataset.date || app.replay.date || "",
          code: "",
        });
        return;
      }
      const closeTarget = ev.target.closest("[data-close]");
      if (closeTarget) closeModal(closeTarget.dataset.close);
    });
    document.addEventListener("keydown", (ev) => {
      keepToolDialogFocus(ev);
      if (ev.key === "Escape") {
        if (app.replay.open) {
          closeDatePopover(true);
          return;
        }
        if ($("notice-center").open) {
          $("notice-center").open = false;
          $("notice-center").querySelector("summary").focus();
          return;
        }
        if (_activeApDropdown) {
          closeAppleDropdown();
          return;
        }
        closeModal("push-modal");
        closeModal("settings-modal");
        closeModal("report-modal");
        closeModal("ai-history-modal");
      }
    });

    $("btn-ask").addEventListener("click", async () => {
      if (app.data?.replay_mode) return;
      const s = currentStock();
      if (!s) return;
      $("btn-ask").disabled = true;
      $("btn-ask").textContent = "分析中…";
      try {
        const res = await postJson("/api/ask", { code: s.code });
        if (res?.result && res.result !== "ok") notifyAction(res.result, "danger");
        else app.actionNotice = null;
        await refreshOnce();
      } catch (e) {
        notifyAction(`即时分析失败：${e.message}`, "danger");
        $("btn-ask").disabled = false;
        $("btn-ask").textContent = "即时分析";
      }
    });

    $("exec-body").addEventListener("input", (ev) => {
      const key = ev.target.dataset?.draft;
      if (key) app.drafts[key] = ev.target.value;
      const formEl = ev.target.closest("[data-order-form]");
      if (formEl) syncOrderFormLive(formEl, ev.target.dataset?.ofRole || "");
    });

    $("exec-body").addEventListener("change", (ev) => {
      const key = ev.target.dataset?.draft;
      if (key) app.drafts[key] = ev.target.value;
      const formEl = ev.target.closest("[data-order-form]");
      if (formEl) syncOrderFormLive(formEl, ev.target.dataset?.ofRole || "");
    });

    $("exec-body").addEventListener("click", async (ev) => {
      const resetCalcBtn = ev.target.closest("[data-reset-order-calc]");
      if (resetCalcBtn) {
        const formEl = resetCalcBtn.closest("[data-order-form]");
        if (formEl) {
          const hangEl = formEl.querySelector('[data-of-role="hang"]');
          const slEl = formEl.querySelector('[data-of-role="sl"]');
          if (hangEl?.dataset.draft) delete app.customPriceEdited[hangEl.dataset.draft];
          if (slEl?.dataset.draft) delete app.customPriceEdited[slEl.dataset.draft];
          syncOrderFormLive(formEl, "");
        }
        return;
      }
      const cancelFollowBtn = ev.target.closest("[data-cancel-follow]");
      if (cancelFollowBtn) {
        app.followSignal = null;
        app.domSigs["exec-body"] = "";
        app.domSigs["exec-struct"] = "";
        renderExec(currentStock());
        return;
      }
      const toggleManualBtn = ev.target.closest("[data-toggle-manual-open]");
      if (toggleManualBtn) {
        const code = toggleManualBtn.dataset.toggleManualOpen;
        app.manualOpenOpen[code] = !app.manualOpenOpen[code];
        app.domSigs["exec-body"] = "";
        app.domSigs["exec-struct"] = "";
        renderExec(currentStock());
        return;
      }
      const resumeBtn = ev.target.closest("[data-resume-pos]");
      if (resumeBtn) {
        const sid = Number(resumeBtn.dataset.resumePos);
        resumeBtn.disabled = true;
        try {
          const res = await postJson("/api/position/resume", { id: sid });
          if (res?.result && res.result !== "ok") notifyAction(res.result, "danger");
          else notifyAction("已退出待确认平仓态，恢复 3 秒实时盯盘。", "info");
          await refreshOnce();
        } catch (e) {
          notifyAction(`恢复盯盘失败：${e.message}`, "danger");
          resumeBtn.disabled = false;
        }
        return;
      }
      const ovBtn = ev.target.closest("[data-close-overnight]");
      if (ovBtn) {
        const ovId = Number(ovBtn.dataset.closeOvernight);
        const px = parseFloat($(`ov-close-px-${ovId}`)?.value || "0") || null;
        ovBtn.disabled = true;
        try {
          const res = await postJson("/api/close", { id: ovId, price: px });
          if (res?.result && res.result !== "ok") notifyAction(res.result, "danger");
          else notifyAction("已确认平仓并了结跨日单。", "info");
          await refreshOnce();
        } catch (e) {
          notifyAction(`了结跨日单失败：${e.message}`, "danger");
          ovBtn.disabled = false;
        }
        return;
      }
      const applyHangBtn = ev.target.closest("[data-apply-hang]");
      if (applyHangBtn) {
        const sid = Number(applyHangBtn.dataset.applyHang);
        const hp = parseFloat(applyHangBtn.dataset.price || "0");
        applyHangBtn.disabled = true;
        try {
          const res = await postJson("/api/position/hang", { id: sid, hang_price: hp });
          if (res?.result && res.result !== "ok") notifyAction(res.result, "danger");
          else notifyAction(`已同步券商新挂单价 ¥${hp}，系统已按新挂价实时盯盘。`, "info");
          await refreshOnce();
        } catch (e) {
          notifyAction(`同步挂单价失败：${e.message}`, "danger");
          applyHangBtn.disabled = false;
        }
        return;
      }
      const modeBtn = ev.target.closest("[data-pos-mode]");
      if (modeBtn) {
        const sid = Number(modeBtn.dataset.id);
        const mode = modeBtn.dataset.posMode;
        modeBtn.disabled = true;
        try {
          const res = await postJson("/api/position/mode", { id: sid, mode });
          if (res?.result && res.result !== "ok") notifyAction(res.result, "danger");
          else notifyAction(mode === "trailing" ? "已切换为移动止盈追踪模式（请确认已在券商撤掉原限价单）。" : "已切回预挂限价模式。", "info");
          await refreshOnce();
        } catch (e) {
          notifyAction(`切换持仓模式失败：${e.message}`, "danger");
          modeBtn.disabled = false;
        }
        return;
      }
      const revBtn = ev.target.closest("[data-pos-review]");
      if (revBtn) {
        const sid = Number(revBtn.dataset.posReview);
        const prevTxt = revBtn.textContent;
        revBtn.disabled = true;
        revBtn.textContent = "复核中…";
        try {
          const res = await postJson("/api/position/review", { id: sid });
          if (res?.error) notifyAction(res.error, "danger");
          else notifyAction(`AI 出场复核完成：${res.review?.action || "HOLD"}（${res.review?.reason || "--"}）`, "info");
          await refreshOnce();
        } catch (e) {
          notifyAction(`AI 出场复核失败：${e.message}`, "danger");
          revBtn.disabled = false;
          revBtn.textContent = prevTxt;
        }
        return;
      }
      const btn = ev.target.closest("button");
      if (!btn) return;
      if (btn.id === "btn-sync-hang") {
        const hp = parseFloat($("hang-px")?.value || "0");
        if (!hp || hp <= 0) {
          notifyAction("请输入有效的挂单价格。", "danger");
          return;
        }
        btn.disabled = true;
        try {
          const res = await postJson("/api/position/hang", { id: Number(btn.dataset.id), hang_price: hp });
          if (res?.result && res.result !== "ok") notifyAction(res.result, "danger");
          else notifyAction(`已同步券商挂单价 ¥${hp}。`, "info");
          await refreshOnce();
        } catch (e) {
          notifyAction(`同步挂单价失败：${e.message}`, "danger");
          btn.disabled = false;
        }
      } else if (btn.id === "btn-follow-signal") {
        const sid = Number(btn.dataset.id);
        const px = parseFloat($("follow-px")?.value || "0");
        const lots = parseInt($("follow-lots")?.value || "0", 10);
        const hp = parseFloat($("follow-hang")?.value || "0") || null;
        const sp = parseFloat($("follow-sl")?.value || "0") || null;
        if (!px || px <= 0 || !lots || lots <= 0) {
          notifyAction("请填写有效的实际成交价与正整数手数。", "danger");
          return;
        }
        btn.disabled = true;
        try {
          const res = await postJson("/api/signal/follow", {
            id: sid, price: px, lots, hang_price: hp, stop_price: sp,
          });
          if (res?.result && res.result !== "ok") notifyAction(res.result, "danger");
          else {
            app.followSignal = null;
            notifyAction(`已挂回指令 #${sid}，按 ${lots}手 (${lots * 100}股) 开启精确陪跑与邮箱提醒。`, "info");
          }
          await refreshOnce();
        } catch (e) {
          notifyAction(`跟单补录失败：${e.message}`, "danger");
          btn.disabled = false;
        }
      } else if (btn.id === "btn-manual-open") {
        const code = btn.dataset.code;
        const side = $("mopen-side")?.value || "BUY_T";
        const px = parseFloat($("mopen-px")?.value || "0");
        const lots = parseInt($("mopen-lots")?.value || "0", 10);
        const hp = parseFloat($("mopen-hang")?.value || "0") || null;
        const sp = parseFloat($("mopen-sl")?.value || "0") || null;
        if (!px || px <= 0 || !lots || lots <= 0) {
          notifyAction("请填写有效的实际成交价与正整数手数。", "danger");
          return;
        }
        btn.disabled = true;
        try {
          const res = await postJson("/api/position/open", {
            code, side, price: px, lots, hang_price: hp, stop_price: sp,
          });
          if (res?.result && res.result !== "ok") notifyAction(res.result, "danger");
          else {
            app.manualOpenOpen[code] = false;
            notifyAction(`已录入 ${lots}手 (${lots * 100}股) 自主持仓并开启 3 秒动态陪跑。`, "info");
          }
          await refreshOnce();
        } catch (e) {
          notifyAction(`自主录单失败：${e.message}`, "danger");
          btn.disabled = false;
        }
      } else if (btn.id === "btn-confirm") {
        const px = parseFloat($("confirm-px")?.value || "0") || null;
        const lots = parseInt($("confirm-lots")?.value || "0", 10) || null;
        const hp = parseFloat($("confirm-hang")?.value || "0") || null;
        btn.disabled = true;
        try {
          const res = await postJson("/api/confirm", { id: Number(btn.dataset.id), price: px, lots, hang_price: hp });
          if (res?.result && res.result !== "ok") notifyAction(res.result, "danger");
          else app.actionNotice = null;
          await refreshOnce();
        } catch (e) {
          notifyAction(`确认成交失败：${e.message}`, "danger");
          btn.disabled = false;
        }
      } else if (btn.id === "btn-dismiss") {
        btn.disabled = true;
        try {
          const res = await postJson("/api/dismiss", { id: Number(btn.dataset.id) });
          if (res?.result && res.result !== "ok") notifyAction(res.result, "danger");
          else app.actionNotice = null;
          await refreshOnce();
        } catch (e) {
          notifyAction(`放弃信号失败：${e.message}`, "danger");
          btn.disabled = false;
        }
      } else if (btn.id === "btn-close-pos") {
        const px = parseFloat($("close-px")?.value || "0") || null;
        btn.disabled = true;
        try {
          const res = await postJson("/api/close", { id: Number(btn.dataset.id), price: px });
          if (res?.result && res.result !== "ok") notifyAction(res.result, "danger");
          else notifyAction("已完成平仓记账，陪跑结束。", "info");
          await refreshOnce();
        } catch (e) {
          notifyAction(`平仓确认失败：${e.message}`, "danger");
          btn.disabled = false;
        }
      }
    });

    $("push-body").addEventListener("input", (ev) => {
      handlePushPanelInput(ev);
    });

    $("push-body").addEventListener("click", async (ev) => {
      await handlePushPanelClick(ev, $("push-body"), "push");
    });

    $("settings-body").addEventListener("input", (ev) => {
      if (app.settings.tab === "push") {
        handlePushPanelInput(ev);
        return;
      }
      if (app.settings.tab === "models" && app.settings.form) {
        pullSettingsFormDom();
        const row = $("settings-actions-row");
        if (row) {
          const dirty = isSettingsDirty(app.settings.form, app.settings.overview?.ai_cfg);
          row.classList.toggle("dirty", dirty);
          $("btn-llm-revert").hidden = !dirty;
          row.querySelector("[data-unsaved-note]").hidden = !dirty;
          row.querySelector("[data-saved-note]").hidden = dirty;
        }
      }
    });

    $("settings-body").addEventListener("change", (ev) => {
      if (app.settings.tab !== "models" || !app.settings.form) return;
      const f = app.settings.form;
      const ov = app.settings.overview || {};
      const id = ev.target.id;
      pullSettingsFormDom();

      if (id === "set-preset") {
        const pid = ev.target.value;
        const p = (ov.presets || []).find((x) => x.id === pid);
        f.preset_id = pid;
        if (p) {
          if (p.base_url) f.ai_base_url = p.base_url;
          if (p.api_key_env) f.ai_api_key_env = p.api_key_env;
        }
        app.settings.testRes = null;
        app.settings.feedback = null;
        loadLlmOverview({ resetForm: false, autoPickFirst: true, renderLoading: true });
        return;
      }
      if (id === "set-base-url" || id === "set-api-key-env") {
        app.settings.testRes = null;
        loadLlmOverview({ resetForm: false, autoPickFirst: true });
        return;
      }
      if (id === "set-live-vendor") {
        f.live_vendor = ev.target.value;
        const list = (ov.probe?.models || []).filter((m) => f.live_vendor === "__all__" || m.vendor === f.live_vendor);
        if (list.length && !list.some((m) => m.id === f.live_ai_model)) {
          f.live_ai_model = list[0].id;
        }
        if (f.formal_follow_live) {
          f.formal_vendor = f.live_vendor;
          f.model = f.live_ai_model;
        }
        renderSettingsModal();
        return;
      }
      if (id === "set-live-model") {
        f.live_ai_model = ev.target.value;
        if (f.formal_follow_live) f.model = f.live_ai_model;
        renderSettingsModal();
        return;
      }
      if (id === "set-formal-follow") {
        f.formal_follow_live = ev.target.checked;
        if (f.formal_follow_live) {
          f.formal_vendor = f.live_vendor;
          f.model = f.live_ai_model;
        }
        renderSettingsModal();
        return;
      }
      if (id === "set-formal-vendor") {
        f.formal_vendor = ev.target.value;
        const list = (ov.probe?.models || []).filter((m) => f.formal_vendor === "__all__" || m.vendor === f.formal_vendor);
        if (list.length && !list.some((m) => m.id === f.model)) {
          f.model = list[0].id;
        }
        renderSettingsModal();
        return;
      }
      if (id === "set-formal-model" || id === "set-fb-model" || id === "set-prompt-mode" || id === "set-shadow-enabled") {
        renderSettingsModal();
        return;
      }
      if (id === "set-fb-enabled") {
        f.ai_fallback_enabled = ev.target.checked;
        if (f.ai_fallback_enabled && !f.ai_fallback_model) {
          const fbProbe = ov.fallback_probe || ov.probe;
          const vds = sortedVendorsWithQuotas(fbProbe, ov.magpie);
          const altVendor = vds.find((v) => v.models?.some((m) => m.id !== f.live_ai_model));
          const altModel = altVendor?.models?.find((m) => m.id !== f.live_ai_model);
          if (altModel) {
            f.fb_vendor = altVendor.vendor;
            f.ai_fallback_model = altModel.id;
          }
        }
        renderSettingsModal();
        return;
      }
      if (id === "set-fb-preset") {
        const pid = ev.target.value;
        f.fb_preset_id = pid;
        if (pid === "same") {
          f.ai_fallback_base_url = "";
          f.ai_fallback_api_key_env = "";
        } else {
          const p = (ov.presets || []).find((x) => x.id === pid);
          if (p) {
            if (p.base_url) f.ai_fallback_base_url = p.base_url;
            if (p.api_key_env) f.ai_fallback_api_key_env = p.api_key_env;
          }
        }
        loadLlmOverview({ resetForm: false, autoPickFbFirst: true });
        return;
      }
      if (id === "set-fb-base-url" || id === "set-fb-key-env") {
        loadLlmOverview({ resetForm: false, autoPickFbFirst: true });
        return;
      }
      if (id === "set-fb-vendor") {
        f.fb_vendor = ev.target.value;
        const fbProbe = ov.fallback_probe || ov.probe;
        const list = (fbProbe?.models || []).filter((m) => f.fb_vendor === "__all__" || m.vendor === f.fb_vendor);
        if (list.length && !list.some((m) => m.id === f.ai_fallback_model)) {
          f.ai_fallback_model = list[0].id;
        }
        renderSettingsModal();
      }
    });

    $("settings-body").addEventListener("click", async (ev) => {
      if (app.settings.tab === "push") {
        await handlePushPanelClick(ev, $("settings-body"), "setpush");
        return;
      }
      const pBtn = ev.target.closest("[data-tok-period]");
      if (pBtn) {
        const nextP = pBtn.dataset.tokPeriod || "today";
        if (nextP === app.settings.period) return;
        app.settings.period = nextP;
        app.settings._periodOptimistic = true;
        const pTabs = $("settings-period-tabs");
        pTabs?.querySelectorAll("[data-tok-period]").forEach((b) => {
          const act = b === pBtn;
          b.classList.toggle("active", act);
          b.setAttribute("aria-pressed", String(act));
        });
        syncLiquidIndicator(pTabs);
        loadLlmOverview({ resetForm: false, renderLoading: false });
        return;
      }
      const quickBtn = ev.target.closest("[data-quick-vendor]");
      if (quickBtn && app.settings.form) {
        const [prefix, prov] = (quickBtn.dataset.quickVendor || "").split(":");
        const f = app.settings.form;
        const ov = app.settings.overview || {};
        if (prefix === "set-live" && prov) {
          f.live_vendor = prov;
          const list = (ov.probe?.models || []).filter((m) => prov === "__all__" || m.vendor === prov);
          if (list.length && !list.some((m) => m.id === f.live_ai_model)) {
            f.live_ai_model = list[0].id;
          }
          if (f.formal_follow_live) {
            f.formal_vendor = prov;
            f.model = f.live_ai_model;
          }
          renderSettingsModal();
        }
        return;
      }
      if (ev.target.closest("[data-goto-quota-tab]")) {
        pullSettingsFormDom();
        app.settings.tab = "tokens";
        app.settings._tabChanged = true;
        renderSettingsModal();
        return;
      }
      const routeJump = ev.target.closest("[data-route-jump]");
      if (routeJump) {
        if (app.settings.tab === "tokens") {
          app.settings.tab = "models";
          app.settings._tabChanged = true;
          renderSettingsModal();
        }
        const sec = $(routeJump.dataset.routeJump);
        if (sec) {
          sec.tabIndex = -1;
          sec.focus({ preventScroll: true });
          sec.scrollIntoView({ behavior: "instant", block: "start" });
        }
        return;
      }
      if (ev.target.id === "btn-llm-revert") {
        syncSettingsFormFromOverview(app.settings.overview, true);
        app.settings.testRes = null;
        app.settings.feedback = null;
        renderSettingsModal();
        return;
      }
      const useVendorBtn = ev.target.closest("[data-use-magpie-vendor]");
      if (useVendorBtn && app.settings.form) {
        const prov = useVendorBtn.dataset.useMagpieVendor;
        const f = app.settings.form;
        const ov = app.settings.overview || {};
        const magPreset = (ov.presets || []).find((x) => x.id === "magpie");
        f.preset_id = "magpie";
        f.ai_base_url = magPreset?.base_url || "http://127.0.0.1:3425/v1";
        f.ai_api_key_env = magPreset?.api_key_env || "MAGPIE_API_KEY";
        f.live_vendor = prov;
        app.settings.tab = "models";
        app.settings._tabChanged = true;
        app.settings.testRes = null;
        await loadLlmOverview({ resetForm: false });
        const provModels = (app.settings.overview?.probe?.models || []).filter((m) => m.vendor === prov);
        if (provModels.length) {
          f.live_ai_model = provModels[0].id;
          if (f.formal_follow_live) {
            f.formal_vendor = prov;
            f.model = provModels[0].id;
          }
        }
        app.settings.feedback = { level: "ok", text: `已选中厂商「${prov}」下的 ${f.live_ai_model || "--"}，点击「保存并立即热切换」即可生效。` };
        renderSettingsModal();
        return;
      }
      if (ev.target.id === "btn-llm-test") {
        pullSettingsFormDom();
        const f = app.settings.form;
        if (!f) return;
        const testBtn = $("btn-llm-test");
        testBtn.disabled = true;
        testBtn.textContent = "测试中…";
        try {
          app.settings.testRes = await postJson("/api/llm/test", {
            base_url: f.ai_base_url,
            api_key_env: f.ai_api_key_env,
            model: f.live_ai_model || f.model,
          });
        } catch (e) {
          app.settings.testRes = { ok: false, model: f.live_ai_model || f.model, ms: 0, error: e.message };
        }
        renderSettingsModal();
        return;
      }
      if (ev.target.id === "btn-llm-save") {
        pullSettingsFormDom();
        const f = app.settings.form;
        if (!f) return;
        if (!f.live_ai_model || !f.model) {
          app.settings.feedback = { level: "danger", text: "请先选择实时影子模型与正式审核模型。" };
          renderSettingsModal();
          return;
        }
        if (f.ai_fallback_enabled && !f.ai_fallback_model && !f.ai_fallback_base_url) {
          app.settings.feedback = { level: "danger", text: "已启用自动切换，但尚未选择备用模型。" };
          renderSettingsModal();
          return;
        }
        const saveBtn = $("btn-llm-save");
        saveBtn.disabled = true;
        saveBtn.textContent = "切换中…";
        try {
          const payload = {
            ai_base_url: f.ai_base_url,
            ai_api_key_env: f.ai_api_key_env,
            live_ai_model: f.live_ai_model,
            model: f.formal_follow_live ? f.live_ai_model : f.model,
            exit_ai_model: f.exit_ai_model || "",
            live_shadow_enabled: f.live_shadow_enabled,
            live_ai_prompt_mode: f.live_ai_prompt_mode,
            live_ai_max_tokens: f.live_ai_max_tokens,
            live_ai_timeout_sec: f.live_ai_timeout_sec,
            ai_max_tokens: f.ai_max_tokens,
            ai_timeout_sec: f.ai_timeout_sec,
            ai_fallback_enabled: f.ai_fallback_enabled,
            ai_fallback_base_url: f.fb_preset_id === "same" ? "" : f.ai_fallback_base_url,
            ai_fallback_api_key_env: f.fb_preset_id === "same" ? "" : f.ai_fallback_api_key_env,
            ai_fallback_model: f.ai_fallback_model,
            reset_breaker: true,
          };
          const res = await postJson("/api/settings/ai", payload);
          app.settings.feedback = {
            level: "ok",
            text: `已保存并立即热切换！当前影子：${res.ai_cfg?.live_ai_model} · 正式：${res.ai_cfg?.model}`,
          };
          await refreshOnce();
          await loadLlmOverview({ resetForm: true, useServerActive: true });
        } catch (e) {
          app.settings.feedback = { level: "danger", text: `保存失败：${e.message}` };
          renderSettingsModal();
        }
        return;
      }
      if (ev.target.id === "btn-restore-primary") {
        const btn = $("btn-restore-primary");
        btn.disabled = true;
        try {
          const res = await postJson("/api/settings/ai/restore_primary", {});
          app.settings.feedback = {
            level: "ok",
            text: `已切回原主模型：${res.ai_cfg?.live_ai_model}`,
          };
          await refreshOnce();
          await loadLlmOverview({ resetForm: true, useServerActive: true });
        } catch (e) {
          app.settings.feedback = { level: "danger", text: `切回失败：${e.message}` };
          renderSettingsModal();
        }
        return;
      }
      if (ev.target.id === "btn-retry-ai-notice") {
        const btn = $("btn-retry-ai-notice");
        btn.disabled = true;
        try {
          const res = await postJson("/api/settings/ai/notify_retry", {});
          app.settings.feedback = {
            level: "ok",
            text: res?.state === "sending" ? "已排队重发自动切备告警。" : "当前告警无需重发。",
          };
          await refreshOnce();
          await loadLlmOverview({ resetForm: false, renderLoading: false });
        } catch (e) {
          app.settings.feedback = { level: "danger", text: `重发告警失败：${e.message}` };
          renderSettingsModal();
        }
        return;
      }
      const trendCol = ev.target.closest("[data-trend-tip]");
      if (trendCol) highlightTrendCol(trendCol);
    });
    function highlightTrendCol(trendCol) {
      const card = trendCol?.closest(".trend-card");
      if (!card) return;
      card.querySelectorAll(".trend-col.active").forEach((c) => c.classList.remove("active"));
      trendCol.classList.add("active");
      const readout = card.querySelector("[data-trend-readout]");
      if (readout) readout.textContent = trendCol.dataset.trendTip || "";
    }
    $("settings-body")?.addEventListener("mouseover", (ev) => {
      const trendCol = ev.target.closest("[data-trend-tip]");
      if (trendCol) highlightTrendCol(trendCol);
    });
  }

  let refreshInFlight = null;

  async function refreshOnce() {
    if (refreshInFlight) return refreshInFlight;
    refreshInFlight = (async () => {
      const ctrl = typeof AbortController === "function" ? new AbortController() : null;
      const timer = ctrl ? setTimeout(() => ctrl.abort(), 8000) : null;
      try {
        const res = await fetch("/api/state", {
          cache: "no-store",
          signal: ctrl ? ctrl.signal : undefined,
        });
        if (!res.ok) return false;
        const next = await res.json();
        if (!next || !Array.isArray(next.stocks)) return false;
        app.liveData = next;
        app.sseConnected = true;
        $("sse-dot")?.classList.remove("offline");
        if (!app.replay.date) {
          app.data = next;
          renderAll();
        } else {
          if ($("push-count-badge")) $("push-count-badge").textContent = String((next.channels || []).length);
          if (app.replay.open) renderDatePopover();
        }
        return true;
      } catch (_) {
        return false;
      } finally {
        if (timer) clearTimeout(timer);
        refreshInFlight = null;
      }
    })();
    return refreshInFlight;
  }

  function connectStream() {
    let es = null;
    let pollTimer = null;

    const markStreamAlive = () => {
      app.sseConnected = true;
      app.lastStreamAt = Date.now();
      $("sse-dot")?.classList.remove("offline");
    };

    const openStream = () => {
      if (es) {
        try {
          es.close();
        } catch (_) {}
        es = null;
      }
      try {
        es = new EventSource("/api/stream?mode=notify&skip_initial=1");
        es.onopen = () => {
          markStreamAlive();
        };
        es.onmessage = (ev) => {
          markStreamAlive();
          try {
            const msg = JSON.parse(ev.data);
            if (msg && msg.type === "ready") {
              if (!app.data) refreshOnce().catch(() => {});
              return;
            }
            if (msg && msg.type === "tick") {
              refreshOnce().catch(() => {});
              return;
            }
            if (msg && Array.isArray(msg.stocks)) {
              app.liveData = msg;
              if (!app.replay.date) {
                app.data = msg;
                renderAll();
              }
            }
          } catch (_) {}
        };
        es.onerror = () => {
          app.sseConnected = false;
          $("sse-dot")?.classList.add("offline");
        };
      } catch (_) {
        es = null;
      }
    };

    openStream();

    if (pollTimer) clearInterval(pollTimer);
    pollTimer = setInterval(() => {
      const idleMs = app.lastStreamAt ? (Date.now() - app.lastStreamAt) : Infinity;
      const deadEs = !es || es.readyState === 2 || idleMs > 28000;
      if (!app.data || !app.sseConnected || idleMs > 12000) {
        refreshOnce().catch(() => {});
      }
      if (deadEs && typeof EventSource === "function") {
        openStream();
      }
    }, 4000);

    document.addEventListener("visibilitychange", () => {
      if (document.hidden) return;
      refreshOnce().catch(() => {});
      const idleMs = app.lastStreamAt ? (Date.now() - app.lastStreamAt) : Infinity;
      if (!es || es.readyState === 2 || idleMs > 12000) {
        openStream();
      }
    });

    window.addEventListener("online", () => {
      refreshOnce().catch(() => {});
      openStream();
    });
  }

  async function bootLoad() {
    let ok = await refreshOnce();
    if (!ok) {
      await new Promise((resolve) => setTimeout(resolve, 1200));
      ok = await refreshOnce();
    }
    loadReplayDays().catch(() => {});
    connectStream();
  }

  window.addEventListener("resize", () => {
    syncAllLiquidIndicators(true);
    const tabs = $("tabs");
    if (tabs && tabs.scrollWidth > tabs.clientWidth) {
      tabs.querySelector(".active")?.scrollIntoView({ behavior: "auto", inline: "center", block: "nearest" });
    }
  });

  window.addEventListener("DOMContentLoaded", () => {
    initTheme();
    bindEvents();
    bootLoad();
  });
})();
