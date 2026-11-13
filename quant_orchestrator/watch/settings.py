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
    "rsi_oversold": 25,            # 1 分钟 RSI 低于它算急跌
    "leader_spread_trigger": 0.020,  # 龙头带动：底仓涨幅落后龙头超过它
    "leader_burst_speed": 0.022,   # 龙头 3 分钟急拉超过它
    "leader_burst_chg": 0.05,      # 或龙头涨幅已超过它（冲击涨停）
    "leader_vol_ratio": 3.0,       # 龙头 3 分钟成交量 >= 均量的几倍
    "leader_pullback": 0.015,      # 脉冲衰竭：龙头距日内高点回落超过它
    "target_profit_rate": 0.011,   # 止盈 +1.1%
    "hard_stop_loss": 0.015,       # 止损 -1.5%
}

DEFAULT: dict = {
    "profiles": [
        {"stock_code": "002555", "stock_name": "三七互娱", "base_volume": 0, "t_volume_limit": 0,
         "anchors": {"leader_code": "002558", "leader_name": "巨人网络",
                     "sector_etf": "sz159869", "sector_etf_name": "游戏ETF华夏",
                     "market_index": "sh000300", "market_index_name": "沪深300"}},
        {"stock_code": "600111", "stock_name": "北方稀土", "base_volume": 0, "t_volume_limit": 0,
         "anchors": {"leader_code": "600392", "leader_name": "盛和资源",
                     "sector_etf": "sh516150", "sector_etf_name": "稀土ETF嘉实",
                     "market_index": "sh000300", "market_index_name": "沪深300"}},
        {"stock_code": "002594", "stock_name": "比亚迪", "base_volume": 0, "t_volume_limit": 0,
         "anchors": {"leader_code": "601127", "leader_name": "赛力斯",
                     "sector_etf": "sh515030", "sector_etf_name": "新能源车ETF华夏",
                     "market_index": "sh000300", "market_index_name": "沪深300"}},
    ],
    # 时间窗口过滤：只在黄金时段开新信号；14:30 后严禁开新仓做正T
    "windows": ["09:35-10:30", "13:15-14:20"],
    "no_buy_after": "14:30",
    "force_close_at": "14:52",       # 尾盘强平守卫
    "pending_timeout_min": 3,        # 推送后 3 分钟没确认成交 = 放弃，回到 IDLE，绝不追高
    "max_t_per_day": 1,              # 每只票每天最多实做 1 次
    "max_signals_per_day": 3,        # 每只票每天最多推送几次信号（防刷屏）
    "ai_min_score": 75,              # AI 置信度低于它一律 PASS
    "ai_cooldown_min": 10,           # 同一个算子成功审核后，多久内不重复唤醒 AI
    "ai_error_cooldown_min": 1,      # AI 调用失败后的短冷却，避免一次 429 消耗整个上午
    "max_ai_calls_per_day": 20,      # 所有股票合计的 AI 唤醒硬上限（PASS 也计数）
    "manual_ask_cooldown_sec": 60,   # 网页“让 AI 看一眼”的最小间隔
    "max_ai_latency_sec": 90,        # 从触发到 AI 返回超过它，信号作废，避免追价
    "max_price_drift": 0.003,        # AI 返回时现价相对触发价的最大漂移
    "bias_quantile": 0.85,           # 校准用的极值分位
    "calib_days": 30,                # 阈值用最近多少个交易日
    "stats_days": 60,                # 历史胜率用最近多少个交易日
    "min_bars_per_day": 200,         # 少于这么多分钟的日子视为残缺（半天只有 120 根，必须丢掉）
    "assumed_notional": 20000,       # 未设置底仓股数时，成本按 2 万元名义金额估算
    "cost_round_trip": 0.0030,       # 兼容旧配置；watch 实际使用 costs.round_trip_pct()
    "max_minute_age_sec": 180,       # 最后一根分钟线超过它 = 数据过期，不产生新信号
    "max_minute_ahead_sec": 90,      # 腾讯分时用下一分钟标签表示进行中的一分钟，允许这个未来偏差
    "max_quote_age_sec": 90,         # 快照超过它 = 行情过期，不产生/管理信号
    "poll_sec": 3,                   # 行情轮询
    "minute_refresh_sec": 15,        # 分时序列刷新
    "model": "deepseek-chat",
    # OpenAI 兼容端点；指向 http://127.0.0.1:3425/v1 即可走本机 Magpie。
    "ai_base_url": "https://api.deepseek.com/v1",
    "ai_api_key_env": "DEEPSEEK_API_KEY",
    # 实时AI主判影子通道：独立于原规则审核，不推送、不进入正式信号状态机。
    # 每个真实行情变化都排队；队列深度公开，不静默改成1~3分钟采样。
    "live_shadow_enabled": True,
    "live_ai_model": "deepseek-chat",
    "live_ai_bars": 45,
    "live_ai_max_tokens": 700,
    "live_ai_timeout_sec": 20,
    "live_ai_max_latency_sec": 20,
    # 3秒行情 × 约7–10秒模型延迟：每只票要允许约3–4个请求在途，不能靠降采样。
    "live_ai_workers": 12,
    "live_ai_news_ttl_sec": 900,
    "push": {"feishu_webhook": "", "wecom_webhook": "", "serverchan_key": "",
             "email_user": "", "email_auth_code": "", "email_to": "",
             "email_smtp_host": "smtp.qq.com", "email_smtp_port": 587},
    "server_port": 8765,
}


def load(path: Path = CONFIG_PATH, calib_path: Path = CALIB_PATH) -> dict:
    cfg = copy.deepcopy(DEFAULT)
    if path.exists():
        disk = json.loads(path.read_text("utf-8"))
        cfg.update(disk)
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
