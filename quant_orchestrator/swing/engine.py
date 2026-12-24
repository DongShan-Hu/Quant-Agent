"""QUANT·SWING V2.2 实时操盘守护引擎（P0/P1/P2 全量修补版）。

V2.2 审计修补：
  - P0-5：跨日 / 跨午休自动清空 tick_buffers，且非交易时段(evaluate_rules=False)严禁写入 tick_buffers；
  - P0-6：Fail-Closed 周期兜底（缺失 regime 默认 FREEZE 而非 PASS）+ 校验观察池过期（wl_date < prev_trade_day 时禁止发 BUY）；
  - P1：AI 盘中快核与 QQ/飞书推送全面丢进独立线程池异步执行，绝不阻塞主轮询线程拖延持仓 HARD_STOP 止损提醒；
  - P2：自动盘后扫描仅在成功后置位 + 启动时读取 last_scan_info 防重启重复发邮；open_manual_position 补 NaN/可用现金/单票硬上限校验；_bump() 全部放进锁内；update_settings 支持显式 clear_fields 清空通道。
"""
from __future__ import annotations

import json
import math
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

from ..log import get_logger
from ..watch import costs
from . import ai_judge, backtest, exit_rules, market_data, notify_cards, rules, scanner, settings, storage

logger = get_logger(__name__)


class SwingEngine:
    def __init__(
        self,
        cfg: dict | None = None,
        store: storage.SwingStore | None = None,
        config_path: Path | None = None,
    ):
        self._lock = threading.RLock()
        self.config_path = config_path or settings.SWING_CONFIG_PATH
        self.cfg = cfg or settings.load(self.config_path)
        self.store = store or storage.SwingStore()
        self.live_spots: dict[str, dict[str, Any]] = {}
        self.indices: dict[str, dict[str, Any]] = {}
        self.bank_chg: float = 0.0
        self.tick_buffers: dict[str, deque] = {}
        self._tick_date: str = ""
        self._tick_session: str = ""
        self.scanning: bool = False
        self.backtesting: bool = False
        self.watchlist_stale: bool = False
        self.last_poll_at: str = ""
        self.last_error: str = ""
        self._stop_evt = threading.Event()
        self._thread: threading.Thread | None = None
        # P2：启动时读取当日是否已扫，防止 16:00 重启后重复全量扫描并重复推邮件
        last_scan = self.store.get_meta("last_scan_info") or {}
        self._auto_scanned_date: str = str(last_scan.get("date") or "") if last_scan.get("scan_mode") == "POST_CLOSE" else ""
        self._last_auto_scan_try_ts: float = 0.0
        self._state_version: int = 1
        self._backtest_cache: dict[str, Any] | None = self._load_backtest_cache()
        self._async_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="swing-async")

    def _load_backtest_cache(self) -> dict[str, Any] | None:
        if settings.SWING_BACKTEST_CACHE.exists():
            try:
                return json.loads(settings.SWING_BACKTEST_CACHE.read_text(encoding="utf-8"))
            except Exception:
                return None
        return None

    def _bump(self) -> None:
        with self._lock:
            self._state_version += 1

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_evt.clear()
        self._thread = threading.Thread(target=self._loop, name="swing-engine", daemon=True)
        self._thread.start()
        logger.info("QUANT·SWING V2.2 引擎后台轮询已启动")

    def stop(self) -> None:
        self._stop_evt.set()
        if self._thread:
            self._thread.join(timeout=3.0)
        try:
            self._async_pool.shutdown(wait=False)
        except Exception:
            pass

    def _loop(self) -> None:
        try:
            self.poll_once(evaluate_rules=False)
        except Exception as exc:
            logger.debug("首次同步异常: %s", exc)

        last_idx_ts = 0.0
        while not self._stop_evt.is_set():
            poll_sec = max(2.0, float(self.cfg.get("poll_sec", 3.0)))
            now = datetime.now()
            phase = market_data.current_market_phase(now)
            today = now.strftime("%Y-%m-%d")
            hhmm = now.strftime("%H:%M")

            try:
                if phase in ("集合竞价", "早盘交易", "午盘交易"):
                    self.poll_once(evaluate_rules=True, now=now)
                    if time.monotonic() - last_idx_ts >= 15.0:
                        self._refresh_indices()
                        last_idx_ts = time.monotonic()
                else:
                    if time.monotonic() - last_idx_ts >= 45.0:
                        self._refresh_indices()
                        self.poll_once(evaluate_rules=False, now=now)
                        last_idx_ts = time.monotonic()

                # P2：盘后自动扫描仅在扫描成功后置位 _auto_scanned_date，失败间隔 10 分钟可重试
                auto_hhmm = str(self.cfg.get("auto_scan_after_close") or "15:35")
                if (
                    phase == "已收盘"
                    and hhmm >= auto_hhmm
                    and self._auto_scanned_date != today
                    and not self.scanning
                    and (time.monotonic() - self._last_auto_scan_try_ts) >= 600.0
                ):
                    self._last_auto_scan_try_ts = time.monotonic()
                    self.trigger_scan_async(
                        use_ai=bool(self.cfg.get("ai_enabled", True)),
                        send_push=True,
                        mark_auto_date=today,
                    )
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {str(exc)[:80]}"
                logger.warning("SWING 轮询异常: %s", self.last_error)

            self._stop_evt.wait(poll_sec if phase in ("集合竞价", "早盘交易", "午盘交易") else 5.0)

    def _refresh_indices(self) -> None:
        idx, bank = market_data.fetch_indices_and_banks()
        if idx:
            with self._lock:
                self.indices = idx
                self.bank_chg = bank
                self._state_version += 1

    def _reset_ticks_if_session_changed(self, today: str, hhmm: str) -> None:
        """P0-5：跨交易日或跨午休（早盘→午盘）清空 tick_buffers，杜绝旧日跌停/内外盘污染。"""
        sess = "AM" if hhmm < "12:00" else "PM"
        if self._tick_date != today or self._tick_session != sess:
            self.tick_buffers.clear()
            self._tick_date = today
            self._tick_session = sess

    def _record_tick(self, code: str, spot: dict[str, Any]) -> list[dict[str, float]]:
        buf = self.tick_buffers.setdefault(code, deque(maxlen=50))
        entry = {
            "ts": time.monotonic(),
            "px": float(spot.get("最新价") or 0),
            "out_vol": float(spot.get("外盘_手") or 0),
            "in_vol": float(spot.get("内盘_手") or 0),
            "ask1_vol": float(spot.get("卖一量") or 0),
        }
        buf.append(entry)
        return list(buf)

    def _dispatch_buy_async(
        self,
        sid: int,
        sig: dict[str, Any],
        item: dict[str, Any],
        reg: dict[str, Any],
    ) -> None:
        """P1：在独立线程池执行盘中 AI 快核与推送，绝不阻塞 3 秒主监控循环。"""
        try:
            ai_rev = ai_judge.review_intraday_signal(sig, item, reg, self.cfg)
            new_state = "ABORTED" if ai_rev["action"] == "ABORT" else "PENDING"
            self.store.update_signal_ai(sid, ai_rev["action"], ai_rev["score"], ai_rev["note"], new_state)
            sig_copy = {**sig, "ai_action": ai_rev["action"], "ai_score": ai_rev["score"], "ai_note": ai_rev["note"]}
            if ai_rev["action"] != "ABORT":
                notify_cards.send_entry_signal(self.cfg, self.store, sig_copy)
            self._bump()
        except Exception as exc:
            logger.warning("异步买点复核/推送异常: %s", exc)

    def _dispatch_exit_push_async(self, al: dict[str, Any]) -> None:
        try:
            notify_cards.send_exit_alert(self.cfg, self.store, al)
            self._bump()
        except Exception as exc:
            logger.warning("异步出场推送异常: %s", exc)

    def poll_once(self, evaluate_rules: bool = True, now: datetime | None = None) -> None:
        """同步快照，并在交易时段运行 0 延迟出场风控与入场规则（Fail-Closed + 异步推送）。"""
        wl_date, watchlist = self.store.get_watchlist()
        open_pos = self.store.list_positions(state="OPEN")
        # P0-6 Fail-Closed：库内无周期记录时默认 FREEZE，绝不默认 PASS！
        reg = self.store.latest_regime() or {"state": "FREEZE", "date": ""}

        codes: set[str] = set()
        for it in watchlist:
            codes.add(it["code"])
            for a in (it.get("anchors") or []):
                if a.get("code"):
                    codes.add(str(a["code"]))
        for pos in open_pos:
            codes.add(pos["code"])

        cur_dt = now or datetime.now()
        today = cur_dt.strftime("%Y-%m-%d")
        hhmm = cur_dt.strftime("%H:%M")

        # P0-6：校验观察池时效（昨日收盘前未成功扫描 → 标记过期，禁止发新 BUY 信号！）
        expected_wl = market_data.prev_trade_day(today)
        stale = (not wl_date) or (wl_date < expected_wl)

        if not codes:
            with self._lock:
                self.watchlist_stale = stale
                self.last_poll_at = cur_dt.strftime("%H:%M:%S")
            return

        spots = market_data.fetch_spots(sorted(codes), batch_size=80, workers=4)
        if not spots:
            return

        with self._lock:
            self.watchlist_stale = stale
            self.live_spots.update(spots)
            self.last_poll_at = cur_dt.strftime("%H:%M:%S")
            self.last_error = ""
            # P0-5：仅交易时段写入 tick_buffers，且跨日/跨午休强制清零
            if evaluate_rules:
                self._reset_ticks_if_session_changed(today, hhmm)
                for c, sp in spots.items():
                    self._record_tick(c, sp)
            self._state_version += 1

        if not evaluate_rules:
            return

        # 1. 出场风控永远最高优先级（不受观察池过期影响，推送异步化绝不卡顿）
        for pos in open_pos:
            sp = self.live_spots.get(pos["code"])
            if not sp:
                continue
            ticks = list(self.tick_buffers.get(pos["code"]) or [])
            alerts = exit_rules.evaluate_position_exit(pos, sp, ticks, today, hhmm, self.cfg)
            for al in alerts:
                self.store.mark_position_alert(pos["id"], al["alert_key"])
                self.store.add_signal({
                    "date": today,
                    "time": cur_dt.strftime("%H:%M:%S"),
                    "code": al["code"],
                    "name": al["name"],
                    "sector": al["sector"],
                    "strategy": al["strategy"],
                    "direction": al["direction"],
                    "trigger_reason": f"[{al['action_ratio']}] {al['trigger_reason']}",
                    "trigger_px": al["trigger_px"],
                    "trigger_chg": al["trigger_chg"],
                    "vwap": al["vwap"],
                    "weibi": al["weibi"],
                    "active_buy_ratio": al["active_buy_ratio"],
                    "seal_decay_rate": al["seal_decay_rate"],
                    "anchor_status": f"持仓T+{al['hold_days']} | 浮盈{al['pnl_pct']:+.2f}%",
                    "state": "PENDING",
                })
                self._async_pool.submit(self._dispatch_exit_push_async, al)
                self._bump()

        # 2. 盘中入场评估：观察池过期时 Fail-Closed 禁止一切新开仓信号！
        if stale:
            return

        for it in watchlist:
            if it.get("status") != "ACTIVE" or it.get("ai_verdict") == "REJECT":
                continue
            sp = self.live_spots.get(it["code"])
            if not sp:
                continue
            ticks = list(self.tick_buffers.get(it["code"]) or [])
            sig = rules.evaluate_intraday_entry(
                item=it, spot=sp, ticks=ticks, live_spots=self.live_spots,
                open_positions=open_pos, regime_state=str(reg.get("state") or "FREEZE"),
                hhmm=hhmm, cfg=self.cfg,
            )
            if not sig:
                continue
            if self.store.has_recent_signal(today, sig["code"], sig["direction"]):
                continue
            sig["date"] = today
            sig["time"] = cur_dt.strftime("%H:%M:%S")

            if sig["direction"] == "BUY":
                sig["ai_action"] = "CHECKING"
                sig["ai_score"] = -1.0
                sig["ai_note"] = "AI异步快核中..."
                sig["state"] = "PENDING"
                sid = self.store.add_signal(sig)
                self._async_pool.submit(self._dispatch_buy_async, sid, sig, dict(it), dict(reg))
            else:
                sig["state"] = "INFO"
                self.store.add_signal(sig)
            self._bump()

    # ------------------------------------------------------------------ #
    # Async Scan & Backtest Triggers
    # ------------------------------------------------------------------ #
    def trigger_scan_async(
        self,
        use_ai: bool = True,
        send_push: bool = False,
        mark_auto_date: str = "",
    ) -> bool:
        with self._lock:
            if self.scanning:
                return False
            self.scanning = True
            self._state_version += 1

        def _worker():
            try:
                res = scanner.run_daily_scan(cfg=self.cfg, store=self.store, use_ai=use_ai, send_push=send_push)
                if res.get("data_ok", True):
                    if mark_auto_date:
                        self._auto_scanned_date = mark_auto_date
                    logger.info(
                        "SWING 扫描完成：%s 周期=%s 候选=%d AI=%s (%.1fs)",
                        res["date"], res["regime"]["state"], len(res["candidates"]), res["ai_status"], res["elapsed_sec"],
                    )
                    self.poll_once(evaluate_rules=False)
                else:
                    self.last_error = res["regime"].get("summary", "扫描数据异常")
            except Exception as exc:
                self.last_error = f"扫描失败: {type(exc).__name__}: {str(exc)[:80]}"
                logger.exception("SWING 扫描异常")
            finally:
                with self._lock:
                    self.scanning = False
                    self._state_version += 1

        threading.Thread(target=_worker, name="swing-scan", daemon=True).start()
        return True

    def trigger_backtest_async(self) -> bool:
        with self._lock:
            if self.backtesting:
                return False
            self.backtesting = True
            self._state_version += 1

        def _worker():
            try:
                rep = backtest.run_full_backtest(cfg=self.cfg, save_cache=True)
                with self._lock:
                    self._backtest_cache = rep
            except Exception as exc:
                self.last_error = f"回测失败: {type(exc).__name__}: {str(exc)[:80]}"
                logger.exception("SWING 回测异常")
            finally:
                with self._lock:
                    self.backtesting = False
                    self._state_version += 1

        threading.Thread(target=_worker, name="swing-bt", daemon=True).start()
        return True

    # ------------------------------------------------------------------ #
    # Manual Ledger Actions (真实 watch.costs 扣费 + P2 资金与硬上限校验)
    # ------------------------------------------------------------------ #
    def open_manual_position(self, req: dict[str, Any]) -> dict[str, Any]:
        code = settings.clean_code(req.get("code", ""))
        if not code:
            raise ValueError("缺少股票代码")
        try:
            entry_px = float(req.get("entry_px") or 0)
            shares = int(req.get("shares") or 0)
        except (TypeError, ValueError):
            raise ValueError("成交价与股数必须为有效数字")
        if (not math.isfinite(entry_px)) or entry_px <= 0 or shares <= 0 or shares % 100 != 0:
            raise ValueError("成交价必须为有限正数且股数必须为100的整数倍")

        open_pos = self.store.list_positions(state="OPEN")
        if len(open_pos) >= int(self.cfg.get("max_positions", 3)):
            raise ValueError(f"已达最大持仓数上限({self.cfg.get('max_positions', 3)}只)，请先了结旧仓")

        cap = float(self.cfg.get("account_capital", 200_000.0))
        used_cost = sum(float(x.get("entry_px", 0)) * int(x.get("remaining_shares", 0)) for x in open_pos)
        order_amt = entry_px * shares
        avail_cash = max(0.0, cap - used_cost)
        hard_pct = float(self.cfg.get("hard_max_single_pos_pct", 0.40))
        if not req.get("ignore_capital_guard"):
            if order_amt > cap * hard_pct * 1.02:
                raise ValueError(f"单笔金额¥{order_amt:,.0f}超过单票硬上限{hard_pct*100:.0f}%(¥{cap*hard_pct:,.0f})")
            if order_amt > avail_cash * 1.01:
                raise ValueError(f"单笔金额¥{order_amt:,.0f}超过当前可用现金¥{avail_cash:,.0f}")

        _, wl = self.store.get_watchlist()
        wl_map = {x["code"]: x for x in wl}
        w = wl_map.get(code) or {}
        sp = self.live_spots.get(code) or {}
        strat = str(req.get("strategy") or w.get("strategy") or "A_deep_dip")
        p = self.cfg.get("params") or {}
        sl_pct = float(w.get("sl_pct") or (p.get("c_sl_pct", -0.070) if strat == "C_ma_swing" else p.get("hard_stop_loss", -0.055)))
        tp_pct = float(w.get("tp_pct") or (p.get("c_tp_pct", 0.100) if strat == "C_ma_swing" else p.get("take_profit_target", 0.075)))

        sector = str(req.get("sector") or w.get("sector") or settings.load_sector_map().get(code, "未知板块"))
        if sector and sector != "未知板块":
            same_sec = sum(1 for x in open_pos if x.get("sector") == sector)
            if same_sec >= int(self.cfg.get("max_same_sector_pos", 2)):
                raise ValueError(f"同板块({sector})已持仓{same_sec}只，触及集中度红线")

        now = datetime.now()
        pid = self.store.open_position({
            "code": code,
            "name": str(req.get("name") or w.get("name") or sp.get("名称") or code),
            "sector": sector,
            "strategy": strat,
            "entry_date": str(req.get("entry_date") or now.strftime("%Y-%m-%d")),
            "entry_time": str(req.get("entry_time") or now.strftime("%H:%M:%S")),
            "entry_px": round(entry_px, 3),
            "shares": shares,
            "key_resistance": float(req.get("key_resistance") or w.get("key_resistance") or round(entry_px * 1.08, 2)),
            "t1_key_level": float(req.get("t1_key_level") or w.get("t1_key_level") or round(entry_px * 0.99, 2)),
            "stop_loss_px": float(req.get("stop_loss_px") or round(entry_px * (1.0 + sl_pct), 2)),
            "take_profit_px": float(req.get("take_profit_px") or round(entry_px * (1.0 + tp_pct), 2)),
            "max_hold_days": int(req.get("max_hold_days") or w.get("max_hold_days") or (5 if strat == "C_ma_swing" else 1)),
            "is_defensive": bool(req.get("is_defensive", w.get("is_defensive", False))),
            "anchors": w.get("anchors") or [],
            "ma10": w.get("ma10"),
            "ma20": w.get("ma20"),
            "notes": str(req.get("notes") or ""),
        })
        if req.get("signal_id"):
            self.store.update_signal_state(int(req["signal_id"]), "FOLLOWED")
        self._bump()
        return self.store.get_position(pid) or {}

    def close_manual_position(self, pid: int, req: dict[str, Any]) -> dict[str, Any]:
        pos = self.store.get_position(pid)
        if not pos or pos["state"] != "OPEN":
            raise ValueError("持仓不存在或已平仓")
        try:
            exit_px = float(req.get("exit_px") or 0)
            rem = int(pos["remaining_shares"])
            sell_shares = int(req.get("shares") or rem)
        except (TypeError, ValueError):
            raise ValueError("卖出价与股数必须为有效数字")
        if (not math.isfinite(exit_px)) or exit_px <= 0 or sell_shares <= 0 or sell_shares > rem:
            raise ValueError(f"卖出价须为有限正数且股数须在 1~{rem} 之间")

        # 严格调用 watch.costs（已核实 commission/transfer 为双边各最低5元、stamp 为卖出单边）
        entry_px = float(pos["entry_px"])
        buy_notional = entry_px * sell_shares
        sell_notional = exit_px * sell_shares
        buy_fb = costs.fee_breakdown(self.cfg, price=entry_px, shares=sell_shares, slippage=0.0, code=pos["code"])
        sell_fb = costs.fee_breakdown(self.cfg, price=exit_px, shares=sell_shares, slippage=0.0, code=pos["code"])
        comm_yuan = round(float(buy_fb["commission_yuan"]) / 2.0 + float(sell_fb["commission_yuan"]) / 2.0, 2)
        stamp_yuan = round(float(sell_fb["stamp_yuan"]), 2)
        transfer_yuan = round(float(buy_fb["transfer_yuan"]) / 2.0 + float(sell_fb["transfer_yuan"]) / 2.0, 2)
        total_fee = round(comm_yuan + stamp_yuan + transfer_yuan, 2)
        fee_info = {
            "buy_notional": round(buy_notional, 2),
            "sell_notional": round(sell_notional, 2),
            "commission_yuan": comm_yuan,
            "stamp_yuan": stamp_yuan,
            "transfer_yuan": transfer_yuan,
            "total_yuan": total_fee,
            "total_pct": round(total_fee / buy_notional, 6) if buy_notional > 0 else 0.0,
        }
        gross_yuan = sell_notional - buy_notional
        net_yuan = gross_yuan - total_fee
        net_pct = (net_yuan / buy_notional * 100.0) if buy_notional > 0 else 0.0

        now = datetime.now()
        updated = self.store.close_or_reduce_position(
            pid=pid,
            sell_shares=sell_shares,
            exit_px=round(exit_px, 3),
            exit_date=str(req.get("exit_date") or now.strftime("%Y-%m-%d")),
            exit_time=str(req.get("exit_time") or now.strftime("%H:%M:%S")),
            exit_reason=str(req.get("exit_reason") or "手动兑现"),
            net_yuan_delta=net_yuan,
            net_pct=net_pct,
        )
        self._bump()
        return {"position": updated, "fee_breakdown": fee_info, "net_yuan_delta": round(net_yuan, 2)}

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            cur = settings.load(self.config_path) if self.config_path.exists() else dict(self.cfg)
            patch_copy = json.loads(json.dumps(patch))
            clear_fields = set(patch_copy.pop("clear_push_fields", None) or [])
            patch_copy.pop("lan_access_token_set", None)
            if "lan_access_token" in patch_copy:
                raw_tok = patch_copy.get("lan_access_token")
                if raw_tok is None or str(raw_tok).startswith("***") or str(raw_tok).strip() == "":
                    patch_copy.pop("lan_access_token", None)
                else:
                    patch_copy["lan_access_token"] = str(raw_tok).strip()
            if isinstance(patch_copy.get("push"), dict):
                p_in = patch_copy["push"]
                for sk in ("email_auth_code", "feishu_webhook", "wecom_webhook", "serverchan_key"):
                    if sk in clear_fields:
                        p_in[sk] = ""
                        continue
                    v = p_in.get(sk)
                    if v is None or str(v).startswith("***") or str(v) == "":
                        p_in.pop(sk, None)
            elif clear_fields:
                patch_copy["push"] = {sk: "" for sk in clear_fields if sk in ("email_auth_code", "feishu_webhook", "wecom_webhook", "serverchan_key")}

            merged = settings._deep_merge(cur, patch_copy)
            settings.save(merged, path=self.config_path)
            self.cfg = merged
            self._state_version += 1
            return settings.redacted_view(self.cfg)

    # ------------------------------------------------------------------ #
    # Frontend State Payload
    # ------------------------------------------------------------------ #
    def payload(self) -> dict[str, Any]:
        wl_date, watchlist = self.store.get_watchlist()
        open_pos = self.store.list_positions(state="OPEN")
        closed_pos = self.store.list_positions(state="CLOSED", limit=40)
        signals = self.store.list_signals(limit=50)
        reg = self.store.latest_regime()
        today = datetime.now().strftime("%Y-%m-%d")

        with self._lock:
            spots_snap = dict(self.live_spots)
            idx_snap = dict(self.indices)
            bank_snap = self.bank_chg
            tick_lens = {k: len(v) for k, v in self.tick_buffers.items()}
            ticks_copy = {k: list(v) for k, v in self.tick_buffers.items()}
            ver = self._state_version
            stale = self.watchlist_stale

        enriched_wl = []
        for it in watchlist:
            sp = spots_snap.get(it["code"])
            item = dict(it)
            if sp and sp.get("最新价"):
                micro = rules.compute_microstructure(ticks_copy.get(it["code"]) or [], sp, cfg=self.cfg)
                _, anch_txt = rules.evaluate_anchor_resonance(it.get("anchors") or [], spots_snap)
                item["live"] = {
                    "price": micro["px"],
                    "chg": round(micro["chg"] * 100.0, 2),
                    "vwap": micro["vwap"],
                    "active_buy_ratio": round(micro["active_buy_ratio"] * 100.0, 1),
                    "seal_decay_rate": round(micro["seal_decay_rate"] * 100.0, 1),
                    "anchor_status": anch_txt,
                    "tick_samples": tick_lens.get(it["code"], 0),
                }
            else:
                item["live"] = None
            enriched_wl.append(item)

        enriched_open = []
        total_mkt_val = 0.0
        total_unrealized = 0.0
        for pos in open_pos:
            p_copy = dict(pos)
            sp = spots_snap.get(pos["code"])
            epx = float(pos["entry_px"])
            sh = int(pos["remaining_shares"])
            cur_px = float(sp["最新价"]) if (sp and sp.get("最新价")) else epx
            mkt_v = cur_px * sh
            unr = (cur_px - epx) * sh
            total_mkt_val += mkt_v
            total_unrealized += unr
            p_copy["live_px"] = round(cur_px, 2)
            p_copy["live_chg"] = round(float(sp.get("涨跌幅") or 0), 2) if sp else 0.0
            p_copy["unrealized_yuan"] = round(unr, 2)
            p_copy["unrealized_pct"] = round((cur_px / epx - 1.0) * 100.0, 2) if epx > 0 else 0.0
            p_copy["hold_days"] = exit_rules.count_hold_trade_days(pos["entry_date"], today)
            enriched_open.append(p_copy)

        cap = float(self.cfg.get("account_capital", 200_000.0))
        cost_used = sum(float(p["entry_px"]) * int(p["remaining_shares"]) for p in open_pos)
        return {
            "version": ver,
            "now": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "phase": market_data.current_market_phase(),
            "last_poll_at": self.last_poll_at,
            "scanning": self.scanning,
            "backtesting": self.backtesting,
            "watchlist_stale": stale,
            "last_error": self.last_error,
            "last_scan_info": self.store.get_meta("last_scan_info"),
            "account": {
                "capital": cap,
                "used_cost": round(cost_used, 2),
                "market_value": round(total_mkt_val, 2),
                "cash_avail": round(max(0.0, cap - cost_used), 2),
                "position_pct": round((cost_used / cap * 100.0) if cap > 0 else 0.0, 1),
                "unrealized_yuan": round(total_unrealized, 2),
                "max_positions": int(self.cfg.get("max_positions", 3)),
                "open_count": len(enriched_open),
            },
            "indices": idx_snap,
            "bank_chg": bank_snap,
            "regime": reg,
            "watchlist_date": wl_date,
            "watchlist": enriched_wl,
            "positions_open": enriched_open,
            "positions_closed": closed_pos,
            "signals": signals,
            "journal": self.store.journal_summary(),
            "pushes": self.store.recent_pushes(25),
            "backtest_summary": self._compact_backtest_summary(),
            "config": settings.redacted_view(self.cfg),
        }

    def _compact_backtest_summary(self) -> dict[str, Any] | None:
        bt = self._backtest_cache
        if not bt:
            return None
        return {
            "version": bt.get("version"),
            "generated_at": bt.get("generated_at"),
            "universe_stocks": bt.get("universe_stocks"),
            "cost_model": bt.get("cost_model"),
            "IS_signal_limit": (bt.get("IS") or {}).get("signal_level_limit"),
            "IS_portfolio_limit": {
                k: v for k, v in ((bt.get("IS") or {}).get("portfolio_limit") or {}).items()
                if k != "equity_curve"
            },
            "OOS_signal_limit": (bt.get("OOS") or {}).get("signal_level_limit"),
            "OOS_portfolio_limit": {
                k: v for k, v in ((bt.get("OOS") or {}).get("portfolio_limit") or {}).items()
                if k != "equity_curve"
            },
        }
