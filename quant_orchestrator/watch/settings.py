"""配置表驱动（Target Profile）：盯哪几只底仓票、各自的锚定物、阈值、纪律参数。

第一次运行写出 data/ai_watch.json，之后改那个文件（或在网页上改推送通道）即可。
阈值 historical_thresholds 不是拍脑袋定的：每天收盘后 `calibrate` 用这只票自己的分时历史
自动更新（偏离分时均线的 85% 极值分位），写到 data/ai_watch_calib.json，启动时覆盖默认值。
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG_PATH = ROOT / "data" / "ai_watch.json"
CALIB_PATH = ROOT / "data" / "ai_watch_calib.json"

# 默认阈值 —— 校准之前用；校准后按每只票自己的历史分位覆盖
DEFAULT_THRESHOLDS = {
    "vwap_bias_buy": -0.014,       # 急跌错杀：偏离分时均线 <= 它
    "vwap_bias_sell": 0.018,       # 脉冲衰竭：偏离分时均线 >= 它
    "rsi_oversold": 30,            # 1 分钟 RSI 低于它算急跌
    "leader_spread_trigger": 0.012,  # 龙头带动：底仓涨幅落后龙头超过它
    "leader_burst_speed": 0.008,   # 龙头 3 分钟急拉超过它
    "leader_burst_chg": 0.03,      # 或龙头涨幅已超过它（强势领涨）
    "leader_vol_ratio": 1.6,       # 龙头 3 分钟成交量 >= 近20分钟均量的几倍
    "leader_pullback": 0.008,      # 脉冲衰竭：龙头距日内高点回落超过它
    "target_profit_rate": 0.011,   # 止盈 +1.1%
    "hard_stop_loss": 0.015,       # 止损 -1.5%
}

DEFAULT: dict = {
    "profiles": [
        {"stock_code": "002555", "stock_name": "三七互娱", "base_volume": 0, "t_volume_limit": 1300,
         "anchors": {"leader_code": "002558", "leader_name": "巨人网络",
                     "sector_etf": "sz159869", "sector_etf_name": "游戏ETF华夏",
                     "market_index": "sh000300", "market_index_name": "沪深300"}},
        {"stock_code": "600111", "stock_name": "北方稀土", "base_volume": 0, "t_volume_limit": 600,
         "anchors": {"leader_code": "600392", "leader_name": "盛和资源",
                     "sector_etf": "sh516150", "sector_etf_name": "稀土ETF嘉实",
                     "market_index": "sh000300", "market_index_name": "沪深300"}},
        {"stock_code": "002594", "stock_name": "比亚迪", "base_volume": 0, "t_volume_limit": 300,
         "anchors": {"leader_code": "601127", "leader_name": "赛力斯",
                     "sector_etf": "sh515030", "sector_etf_name": "新能源车ETF华夏",
                     "market_index": "sh000300", "market_index_name": "沪深300"}},
    ],
    # 时间窗口过滤：只在黄金时段开新信号；14:30 后严禁开新仓做正T
    "windows": ["09:35-11:00", "13:15-14:20"],
    "no_buy_after": "14:30",
    "force_close_at": "14:52",       # 尾盘管理时间（未破日内硬止损的幸存单可转入隔夜接回）
    "overnight_hold_enabled": True,  # 尾盘 14:52 幸存单不强平，转入跨日按目标价接回
    "overnight_stop_loss": 0.020,    # 隔夜保护宽止损（默认 -2.0%，与原止损取较宽值）
    "overnight_sl_start_at": "09:40",  # 次日早盘 09:40 后启用隔夜宽止损，避开开盘前10分钟毛刺
    "overnight_max_days": 2,         # 跨日最大持有交易日数（满 N 个后续交易日尾盘限时了结）
    "pending_timeout_min": 3,        # 推送后 3 分钟没确认成交 = 放弃，回到 IDLE，绝不追高
    "max_t_per_day": 1,              # 每只票每天最多实做 1 次
    "max_signals_per_day": 3,        # 每只票每天最多推送几次信号（防刷屏）
    "ai_min_score": 60,              # AI 置信度 >= 60 自动放行；< 60 发预警并保留人工确认成交权
    "notify_on_rule_pass": True,     # 硬规则全达标但 AI 低分/PASS 时是否发送预警通知
    "ai_cooldown_min": 10,           # 同一个算子成功审核后，多久内不重复唤醒 AI
    "ai_error_cooldown_min": 1,      # AI 瞬时失败或切备成功后的短冷却
    "ai_hard_error_cooldown_min": 10,  # D-051：正式通道遇到 429/402/401/403/404 硬故障且无备胎时的长冷却，避免每分钟撞墙烧光日限额
    "max_ai_calls_per_day": 20,      # 所有股票合计的 AI 唤醒硬上限（PASS 也计数）
    "manual_ask_cooldown_sec": 60,   # 网页“让 AI 看一眼”的最小间隔
    "max_ai_latency_sec": 90,        # 从触发到 AI 返回超过它，信号作废，避免追价
    "ai_run_start": "09:15",         # 仅在 A 股开盘日该时间段内自动运行 AI，避免盘外空跑 token
    "ai_run_end": "15:30",
    "max_price_drift": 0.005,        # AI 返回时现价相对触发价的不利追价漂移自动放行上限（0.50%）；超限至 1.0% 内转预警可人工确认
    "max_favorable_drift": 0.015,    # 有利漂移（倒T涨更高 / 正T跌更低）自动放行上限（1.50%）；1.50%~2.50% 转复核预警，>2.50% 硬作废
    "op_lost_grace_drift": 0.0,      # D-040：AI 返回时算子跨分钟微抖消失的价差容错（默认 0 严格拦截兼容单测；线上可配 0.001 即 0.10% 内且 <=35s 放行）
    "signal_dedup_pct": 0.005,       # 同标的同方向活跃参考跟踪/近窗口同价位防重复价差上限（0.50%）
    "signal_dedup_min": 30,          # 同标的同方向放行后同价位防重复发单窗口（分钟）
    "op1_index_drop_block": -0.020,  # D-036：基准指数当日跌幅 <= -2.0%（系统性单边暴跌）禁止 OP1 正T接飞刀
    "op1_pm_etf_drop_block": -0.025, # D-036：午盘(>=13:00)非脱钩行业ETF <= -2.5% 且低于分时均线时禁止 OP1 弱反抽接飞刀
    "op1_etf_speed3_min_dev": -0.004, # D-039：OP1 非脱钩行业ETF在均线下方时，仅当偏离 >= -0.40% 才允许 3分涨速止跌旁路放行（深水砸盘拦截）
    "op1_max_chg": 0.0,              # D-039：OP1 仅允许非红盘（chg <= 0%）触发，禁止红盘高台跳水误报急跌错杀
    "op2_min_l_corr": 0.25,          # D-040：OP2 龙头补涨要求与对标龙头日内60分联动度 >= 0.25（脱钩禁追假补涨）
    "op2_min_e_corr": 0.25,          # D-040：OP2 龙头补涨要求与行业ETF日内60分联动度 >= 0.25（脱钩禁追假补涨）
    "op3_leader_pb_max_e_speed5": 0.002,  # D-038：OP3 仅凭龙头距日高回落触发时，若行业ETF 5分钟涨速 > +0.20% 视为早盘旧高/反攻陷阱
    "op3_sector_surge_etf_chg": 0.020,    # D-038：OP3 强联动下行业ETF日涨 >= +2.0% 且底仓落后龙头 >= +1.5% 时禁主升浪逆势倒T
    "op3_sector_surge_lag": 0.015,        # D-038：OP3 强板块主升禁倒T配套落后龙头幅度（+1.5%）
    "same_side_sl_block_day": True,       # D-038：同标的同方向当日已触发止损（实盘或参考跟踪）后，当日不再同方向重复开单
    "bias_quantile": 0.85,           # 校准用的极值分位
    "calib_days": 30,                # 阈值用最近多少个交易日
    "stats_days": 60,                # 历史胜率用最近多少个交易日
    "min_bars_per_day": 200,         # 少于这么多分钟的日子视为残缺（半天只有 120 根，必须丢掉）
    "assumed_notional": 20000,       # 未设置底仓股数时，成本按 2 万元名义金额估算
    # D-030 真实交易费率口径（万五佣金最低5元 + 卖出印花税万五，ETF 自动免印花税与过户费；限价挂单默认 0 滑点）
    "fee_commission_rate": 0.0005,   # 双边佣金费率：万五（0.05%）
    "fee_min_commission": 5.0,       # 单笔最低佣金 5 元（往返最低 10 元）
    "fee_stamp_duty": 0.0005,        # 卖出印花税：万五（A 股收取，ETF 自动免收）
    "fee_transfer_rate": 0.00001,    # 双边过户费：万0.1（A 股双边 0.002%，ETF 自动免收）
    "fee_slippage": 0.0,             # 实盘限价挂单默认滑点（0.0）
    "fee_stress_slippage": 0.001,    # 压力测试/含滑点对照单边滑点（双边 0.20%）
    # D-030/D-036/D-045 持仓陪跑「先挂再纠正」动态出场算子参数（完整版：纯规则零延迟监听）
    "dynamic_exit_enabled": True,       # 开启持仓陪跑动态出场算子
    "exit_arm_tp_ratio": 0.85,          # 保本激活默认比例兜底（向后兼容旧配置）
    "exit_arm_min_pct": 0.0060,         # 保本激活最低浮盈兜底（向后兼容旧配置）
    "exit_arm_tp_ratio_buy": 0.85,      # D-045：正T（BUY_T）保本激活比例 85%×TP，防洗盘毛刺震飞完整止盈
    "exit_arm_min_pct_buy": 0.0060,     # 正T保本激活最低浮盈门槛（+0.60%）
    "exit_arm_tp_ratio_sell": 0.85,     # D-045：倒T（SELL_T）保本激活比例 85%×TP，减少低波/常态股反抽震飞
    "exit_arm_min_pct_sell": 0.0060,    # 倒T保本激活最低浮盈门槛（+0.60%）
    "exit_breakeven_buffer": 0.0010,    # 保本位在真实往返费率之上多留的安全利润垫（+0.10%）
    "exit_stall_tp_ratio": 0.75,        # 冲高受阻判定门槛：最高浮盈 >= 原目标 75%
    "exit_stall_minutes": 3,            # 冲高受阻默认停滞时间（向后兼容）
    "exit_stall_minutes_buy": 5,        # 正T冲高受阻停滞时间（分钟，防洗盘误催贱卖）
    "exit_stall_minutes_sell": 3,       # 倒T深探停滞时间（分钟，倒T节奏快）
    "exit_strong_near_pct": 0.0020,     # 距预挂价 <= 0.20% 且脉冲强劲时提示可撤单转移动止盈追踪
    "exit_trail_drop_low_amp": 0.0025,  # 低波标的移动止盈最高点回吐触发幅度（0.25%）
    "exit_trail_drop_standard": 0.0030, # 标准/高波标的移动止盈最高点回吐触发幅度（0.30%）
    "exit_weak_hold_minutes": 45,       # 弱势久盘降级建议的最短持仓分钟数
    # D-032 交易闭环体验增强（1A 参考自动跟踪 + 2A 预挂止盈免报备/手动出场待核销）
    "ref_track_enabled": True,          # 未确认的放行信号默认开启后台参考动态跟踪并推送 [参考跟踪] 邮件；点放弃/不再跟踪即停
    "exit_confirm_manual_close": True,  # 预挂限价止盈触价自动结单免报备；保本/移动止盈/硬止损触发进入待确认平仓态防失联
    "vwap_bias_cap": 0.006,          # 低振幅保护：校准出的偏离阈值绝对值上限（None 表示不封顶）
    "auto_amp_tp_sl": True,          # 按标的近期日振幅中位分档配比止盈止损（<3% 用 0.7%/1.0%，否则 1.1%/1.5%）
    "max_minute_age_sec": 180,       # 最后一根分钟线超过它 = 数据过期，不产生新信号
    "max_minute_ahead_sec": 90,      # 腾讯分时用下一分钟标签表示进行中的一分钟，允许这个未来偏差
    "max_quote_age_sec": 90,         # 快照超过它 = 行情过期，不产生/管理信号
    "poll_sec": 3,                   # 行情轮询
    "minute_refresh_sec": 15,        # 分时序列刷新
    "model": "deepseek-chat",
    "exit_ai_model": "",             # 可选：持仓「AI 出场复核」独立模型（留空则沿用正式裁判 model；核心动态出场算子纯规则 0 延迟）
    # OpenAI 兼容端点；指向 http://127.0.0.1:3425/v1 即可走本机 Magpie。
    "ai_base_url": "https://api.deepseek.com/v1",
    "ai_api_key_env": "DEEPSEEK_API_KEY",
    "ai_max_tokens": 3200,         # 推理型模型的正式审核输出预算
    "ai_timeout_sec": 30,          # 正式审核单次请求超时
    # 实时AI主判影子通道：独立于原规则审核，不推送、不进入正式信号状态机。
    # 每个真实行情变化都排队；队列深度公开，不静默改成1~3分钟采样。
    "live_shadow_enabled": True,
    "live_ai_model": "deepseek-chat",
    "live_ai_prompt_mode": "full",  # full=完整事实包；trim=压缩事实包但保留完整判断协议
    "live_ai_trim_bars": 10,
    "live_ai_bars": 45,
    "live_ai_max_tokens": 6000,
    "live_ai_timeout_sec": 45,
    "live_ai_max_latency_sec": 45,
    # D-037：低并发错峰 + 公开可配智能节流（默认 0 兼容全量单测；线上可设 90s + 0.35% 异动直通）+ 并发超时同波去重防误熔断
    "live_ai_workers": 2,
    "live_ai_min_interval_sec": 0,        # 单票最小评估间隔秒数（0=不节流；线上可配 90 省 80% 额度）
    "live_ai_fast_move_pct": 0.0035,      # 节流期间价格异动 >= 0.35% / 规则触发 / CANDIDATE 态无视冷却秒发直通
    "live_ai_urgent_cooldown_sec": 30,    # D-038：规则触发 _urgent 破冷却直通的最小间隔秒数，防持续触发击穿 90s 节流
    "live_ai_timeout_wave_sec": 60,       # D-045：60s 内同波超时与在途重叠请求合并计为 1 波，防短时抖动 63s 误切备
    "live_ai_failover_timeout_waves": 3,  # 连续 3 个独立超时波次才切备（前 2 波仅短退避 15s/30s 重试；429/402 仍立刻切备）
    "live_ai_news_ttl_sec": 900,
    # 故障切换（A+B双轨：默认手动热切；开启后遇到429/402或连续熔断自动切去指定备用模型）
    "ai_fallback_enabled": False,
    "ai_fallback_base_url": "",
    "ai_fallback_api_key_env": "",
    "ai_fallback_model": "",
    "ai_failover_last": None,
    "push": {"feishu_webhook": "", "wecom_webhook": "", "serverchan_key": "",
             "email_user": "", "email_auth_code": "", "email_to": "",
             "email_smtp_host": "smtp.qq.com", "email_smtp_port": 587},
    "server_port": 8765,
}

AI_CONFIG_KEYS = (
    "model",
    "exit_ai_model",
    "ai_base_url",
    "ai_api_key_env",
    "ai_max_tokens",
    "ai_timeout_sec",
    "live_shadow_enabled",
    "live_ai_model",
    "live_ai_prompt_mode",
    "live_ai_max_tokens",
    "live_ai_timeout_sec",
    "ai_fallback_enabled",
    "ai_fallback_base_url",
    "ai_fallback_api_key_env",
    "ai_fallback_model",
    "ai_failover_last",
)


def _clamp_int(value, lo: int, hi: int, default: int) -> int:
    try:
        return max(lo, min(hi, int(float(value))))
    except (TypeError, ValueError):
        return default


def _clamp_float(value, lo: float, hi: float, default: float) -> float:
    try:
        return max(lo, min(hi, float(value)))
    except (TypeError, ValueError):
        return default


def normalize_ai_updates(updates: dict, current: dict | None = None) -> dict:
    """校验并规范化网页端传入的 AI 模型、参数与故障切换配置。"""
    cur = current or DEFAULT
    out: dict = {}
    for key in AI_CONFIG_KEYS:
        if key not in updates:
            continue
        val = updates[key]
        if key in ("live_shadow_enabled", "ai_fallback_enabled"):
            out[key] = bool(val) if isinstance(val, bool) else str(val).strip().lower() in ("1", "true", "yes", "on")
        elif key in ("ai_base_url", "ai_fallback_base_url"):
            s = str(val or "").strip().rstrip("/")
            if s and not (s.startswith("http://") or s.startswith("https://")):
                raise ValueError(f"{key} 必须以 http:// 或 https:// 开头")
            if key == "ai_base_url" and not s:
                raise ValueError("主服务地址 ai_base_url 不能为空")
            out[key] = s
        elif key in ("model", "live_ai_model"):
            s = str(val or "").strip()
            if not s:
                raise ValueError(f"{key} 不能为空")
            out[key] = s
        elif key == "exit_ai_model":
            out[key] = str(val or "").strip()
        elif key in ("ai_api_key_env", "ai_fallback_api_key_env", "ai_fallback_model"):
            out[key] = str(val or "").strip()
        elif key == "live_ai_prompt_mode":
            mode = str(val or "full").strip().lower()
            out[key] = mode if mode in ("trim", "full") else "full"
        elif key in ("ai_max_tokens", "live_ai_max_tokens"):
            fallback = int(cur.get(key, DEFAULT[key]))
            out[key] = _clamp_int(val, 400, 16000, fallback)
        elif key in ("ai_timeout_sec", "live_ai_timeout_sec"):
            fallback = float(cur.get(key, DEFAULT[key]))
            out[key] = _clamp_float(val, 5.0, 180.0, fallback)
        elif key == "ai_failover_last":
            out[key] = val if (isinstance(val, dict) or val is None) else None
    return out


def save_ai(cfg: dict, updates: dict, path: Path = CONFIG_PATH) -> dict:
    """只将校验后的 AI/模型/备用配置写回配置文件并同步到内存 cfg。"""
    clean = normalize_ai_updates(updates, cfg)
    on_disk = json.loads(path.read_text("utf-8")) if path.exists() else copy.deepcopy(DEFAULT)
    for k, v in clean.items():
        if v is None:
            on_disk.pop(k, None)
        else:
            on_disk[k] = v
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(on_disk, ensure_ascii=False, indent=2), "utf-8")
    cfg.update(clean)
    return clean


def load(path: Path = CONFIG_PATH, calib_path: Path = CALIB_PATH) -> dict:
    cfg = copy.deepcopy(DEFAULT)
    if path.exists():
        disk = json.loads(path.read_text("utf-8"))
        cfg.update(disk)
        cfg.pop("cost_round_trip", None)
        # push 段按 key 合并：老配置文件没有新通道时，也要拿到默认字段。
        cfg["push"] = {**DEFAULT["push"], **disk.get("push", {})}
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(DEFAULT, ensure_ascii=False, indent=2), "utf-8")
    calib = json.loads(calib_path.read_text("utf-8")) if calib_path.exists() else {}
    for p in cfg["profiles"]:
        th = dict(DEFAULT_THRESHOLDS)
        th.update(p.get("historical_thresholds", {}))
        c = calib.get(p["stock_code"], {})
        th.update(c.get("thresholds", {}))
        p["historical_thresholds"] = th
        p["calib"] = c
    return cfg


def save_push(cfg: dict, push: dict, path: Path = CONFIG_PATH) -> None:
    """网页上改推送通道时写回配置文件（只改 push 段）。"""
    on_disk = json.loads(path.read_text("utf-8")) if path.exists() else copy.deepcopy(DEFAULT)
    on_disk["push"] = {**on_disk.get("push", {}), **push}
    path.write_text(json.dumps(on_disk, ensure_ascii=False, indent=2), "utf-8")
    cfg["push"] = on_disk["push"]


def symbols_of(profile: dict) -> dict[str, str]:
    a = profile["anchors"]
    return {"stock": profile["stock_code"], "leader": a["leader_code"],
            "etf": a["sector_etf"], "index": a["market_index"]}


def all_symbols(cfg: dict) -> list[str]:
    out = []
    for p in cfg["profiles"]:
        for s in symbols_of(p).values():
            if s not in out:
                out.append(s)
    return out


def hm(text: str) -> int:
    """'14:30' -> 1430"""
    h, m = text.split(":")
    return int(h) * 100 + int(m)


def in_windows(t: int, windows: list[str]) -> bool:
    for w in windows:
        a, b = w.split("-")
        if hm(a) <= t <= hm(b):
            return True
    return False
