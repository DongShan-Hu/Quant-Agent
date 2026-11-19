"""AI 通道的 OpenAI 兼容配置、本机 Magpie 探测、脱敏看板与故障切换。

默认仍走 DeepSeek 云端；把 ``ai_base_url`` 指向本机 Magpie 网关时，
无需真实 API Key，Magpie 自己管理上游账号和额度。
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime
from pathlib import Path

import requests

DEFAULT_BASE_URL = "https://api.deepseek.com/v1"
MAGPIE_BASE_URL = "http://127.0.0.1:3425/v1"
OLLAMA_BASE_URL = "http://127.0.0.1:11434/v1"
LOCAL_PREFIXES = ("http://127.0.0.1", "http://localhost", "http://[::1]", "http://0.0.0.0")

COMMON_API_KEY_ENVS = (
    "MAGPIE_API_KEY",
    "DEEPSEEK_API_KEY",
    "QO_AI_API_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "DASHSCOPE_API_KEY",
    "ZHIPU_API_KEY",
    "MOONSHOT_API_KEY",
    "HUNYUAN_API_KEY",
    "ARK_API_KEY",
    "SILICONFLOW_API_KEY",
    "GEMINI_API_KEY",
    "OLLAMA_API_KEY",
)

VENDOR_LABELS = {
    "marvis": "腾讯 Marvis",
    "codex": "Codex",
    "workbuddy": "WorkBuddy",
    "workbuddy-ai": "WorkBuddy AI",
    "qoder-cn": "Qoder CN",
    "codearts": "CodeArts",
    "deepseek": "DeepSeek",
    "openai": "OpenAI",
    "anthropic": "Anthropic",
    "ollama": "Ollama",
    "default": "默认",
}

PROVIDER_PRESETS = [
    {
        "id": "magpie",
        "label": "本机 Magpie 网关",
        "base_url": MAGPIE_BASE_URL,
        "api_key_env": "MAGPIE_API_KEY",
        "needs_key": False,
        "is_magpie": True,
        "desc": "自动读取本机路由厂商、剩余额度与全部模型",
        "default_models": [],
    },
    {
        "id": "deepseek",
        "label": "DeepSeek 官方直连",
        "base_url": DEFAULT_BASE_URL,
        "api_key_env": "DEEPSEEK_API_KEY",
        "needs_key": True,
        "is_magpie": False,
        "desc": "直接连接 api.deepseek.com（读 .env DEEPSEEK_API_KEY）",
        "default_models": ["deepseek-chat", "deepseek-reasoner"],
    },
    {
        "id": "ollama",
        "label": "本机 Ollama",
        "base_url": OLLAMA_BASE_URL,
        "api_key_env": "OLLAMA_API_KEY",
        "needs_key": False,
        "is_magpie": False,
        "desc": "本机局域离线模型服务（11434 端口）",
        "default_models": [],
    },
    {
        "id": "custom",
        "label": "自定义 OpenAI 兼容",
        "base_url": "",
        "api_key_env": "QO_AI_API_KEY",
        "needs_key": True,
        "is_magpie": False,
        "desc": "手动填入兼容 /v1/chat/completions 的服务端点",
        "default_models": [],
    },
]

_ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")


def is_local_url(url: str) -> bool:
    return str(url or "").strip().lower().startswith(LOCAL_PREFIXES)


def preset_for_url(base_url: str) -> str:
    b = str(base_url or "").strip().rstrip("/")
    for p in PROVIDER_PRESETS:
        if p["base_url"] and b == p["base_url"]:
            return p["id"]
    if ":3425" in b and is_local_url(b):
        return "magpie"
    if ":11434" in b and is_local_url(b):
        return "ollama"
    return "custom"


def _resolve_parts(base_url: str | None, api_key_env: str | None) -> tuple[str, str, str]:
    base = str(base_url or os.getenv("QO_AI_BASE_URL") or DEFAULT_BASE_URL).strip().rstrip("/")
    env_name = str(api_key_env or "DEEPSEEK_API_KEY").strip()
    key = os.getenv(env_name, "") or os.getenv("QO_AI_API_KEY", "")
    if not key and is_local_url(base):
        key = "local"       # Magpie / Ollama 本机网关不要求鉴权
    return base, key, env_name


def resolve(cfg: dict) -> tuple[str, str, str]:
    """返回 (base_url, api_key, 环境变量名)。本机回环地址允许无 Key。"""
    return _resolve_parts(cfg.get("ai_base_url"), cfg.get("ai_api_key_env"))


def available(cfg: dict) -> tuple[bool, str]:
    _base, key, env_name = resolve(cfg)
    if key:
        return True, ""
    return False, f"未配置 {env_name}"


def client(cfg: dict, timeout: float = 20):
    from openai import OpenAI

    base, key, _env_name = resolve(cfg)
    return OpenAI(api_key=key or "local", base_url=base, timeout=timeout, max_retries=0)


def _dotenv_presence() -> dict[str, bool]:
    """仅检测环境变量是否存在且非空，绝不向外部返回密钥明文。"""
    found: dict[str, bool] = {}
    root = Path(__file__).resolve().parent.parent
    try:
        from dotenv import dotenv_values
        for p in (root / ".env", root.parent / ".env"):
            if p.exists():
                for k, v in dotenv_values(p).items():
                    if k and _ENV_NAME_RE.match(k):
                        found[k] = found.get(k, False) or bool(v and str(v).strip())
    except Exception:
        pass
    return found


def detect_env_keys(extra_names: list[str] | tuple[str, ...] | None = None) -> list[dict]:
    """列出标准 API Key 环境变量配置状态（仅布尔值）。"""
    env_file_map = _dotenv_presence()
    names = list(COMMON_API_KEY_ENVS)
    for x in (extra_names or ()):
        s = str(x or "").strip()
        if s and _ENV_NAME_RE.match(s) and s not in names:
            names.append(s)
    out = []
    for name in names:
        ready = bool(os.getenv(name, "").strip()) or bool(env_file_map.get(name, False))
        out.append({"name": name, "configured": ready})
    return out


def vendor_of(item_or_id: dict | str) -> str:
    if isinstance(item_or_id, dict):
        owned = str(item_or_id.get("owned_by") or "").strip().lower()
        mid = str(item_or_id.get("id") or "").strip()
        if owned and owned not in ("openai-internal", "system", "model"):
            return owned
    else:
        mid = str(item_or_id or "").strip()
    if "/" in mid:
        prefix = mid.split("/", 1)[0].strip().lower()
        return "workbuddy" if prefix == "auto" else (prefix or "default")
    if mid.startswith("deepseek"):
        return "deepseek"
    return "default"


def vendor_label(vendor: str) -> str:
    v = str(vendor or "default").strip().lower()
    return VENDOR_LABELS.get(v, v or "默认")


def mask_account(user: str) -> str:
    """账号名脱敏（如 5399849@qq.com -> 53***@qq.com），兼顾辨识与 --lan 隐私安全。"""
    s = str(user or "").strip()
    if not s:
        return "--"
    if "@" in s:
        local, dom = s.split("@", 1)
        head = local[:2] if len(local) >= 2 else local[:1]
        return f"{head}***@{dom}"
    head = s[:2] if len(s) >= 2 else s[:1]
    return f"{head}***"


def _is_free_pricing(pricing: dict | None, model_id: str) -> bool:
    if isinstance(pricing, dict) and pricing:
        try:
            return float(pricing.get("prompt") or 0) == 0.0 and float(pricing.get("completion") or 0) == 0.0
        except (TypeError, ValueError):
            pass
    return "free" in str(model_id or "").lower()


def probe_models(base_url: str, api_key_env: str = "", timeout: float = 2.5) -> dict:
    """拉取指定 OpenAI 兼容端点的 /v1/models，并按厂商分组供下拉框联动选择。"""
    base, key, env_name = _resolve_parts(base_url, api_key_env)
    headers = {"Authorization": f"Bearer {key}"} if key and key != "local" else {}
    models: list[dict] = []
    err = ""
    try:
        r = requests.get(f"{base}/models", headers=headers, timeout=timeout)
        if r.status_code != 200:
            err = f"HTTP {r.status_code}"
        else:
            payload = r.json() or {}
            raw_list = payload.get("data") if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
            for item in raw_list or []:
                if not isinstance(item, dict) or not item.get("id"):
                    continue
                mid = str(item["id"]).strip()
                v = vendor_of(item)
                pricing = item.get("pricing") if isinstance(item.get("pricing"), dict) else None
                models.append({
                    "id": mid,
                    "name": str(item.get("display_name") or mid),
                    "vendor": v,
                    "vendor_label": vendor_label(v),
                    "label": str(item.get("magpie_label") or item.get("display_name") or mid),
                    "context_length": item.get("context_length") or item.get("context_window"),
                    "max_output_tokens": item.get("max_output_tokens"),
                    "is_free": _is_free_pricing(pricing, mid),
                    "pricing": pricing,
                    "routing_group": mid.startswith("auto/"),
                })
    except Exception as exc:
        err = f"{type(exc).__name__}: {str(exc)[:100]}"

    # 若云端官方暂未返回 /models（例如缺 Key 或网络限制），附带静态预设列表以便选择
    pid = preset_for_url(base)
    if not models and not err:
        err = "端点未返回模型列表"
    if not models:
        for p in PROVIDER_PRESETS:
            if p["id"] == pid and p["default_models"]:
                for mid in p["default_models"]:
                    v = vendor_of(mid)
                    models.append({
                        "id": mid, "name": mid, "vendor": v, "vendor_label": vendor_label(v),
                        "label": mid, "context_length": None, "max_output_tokens": None,
                        "is_free": False, "pricing": None, "routing_group": False,
                    })
                break

    grouped: dict[str, dict] = {}
    for m in models:
        v = m["vendor"]
        g = grouped.setdefault(v, {"vendor": v, "label": vendor_label(v), "count": 0, "free_count": 0, "models": []})
        g["count"] += 1
        if m["is_free"]:
            g["free_count"] += 1
        g["models"].append(m)

    return {
        "ok": not bool(err),
        "error": err,
        "base_url": base,
        "api_key_env": env_name,
        "key_ready": bool(key),
        "preset": pid,
        "models": models,
        "vendors": list(grouped.values()),
    }


def _magpie_root(base_url: str) -> str | None:
    b = str(base_url or "").strip().rstrip("/")
    if not is_local_url(b):
        return None
    if b.endswith("/v1"):
        b = b[:-3]
    return b.rstrip("/")


def _pick_account_remaining(windows: list[dict], has_error: bool) -> float | None:
    if has_error:
        return 0.0
    relevant = [w for w in windows if str(w.get("lane") or "").lower() != "images"
                and str(w.get("name") or "").lower() != "image generation"]
    if not relevant:
        return None
    for preferred in ("total credits", "总积分", "令牌用量"):
        for w in relevant:
            if str(w.get("name") or "").strip().lower() == preferred and w.get("remaining") is not None:
                try:
                    return round(float(w["remaining"]), 1)
                except (TypeError, ValueError):
                    pass
    vals = []
    for w in relevant:
        if w.get("remaining") is not None:
            try:
                vals.append(float(w["remaining"]))
            except (TypeError, ValueError):
                pass
    return round(min(vals), 1) if vals else None


def probe_magpie_telemetry(base_url: str, period: str = "today", timeout: float = 2.0) -> dict:
    """直连本机 Magpie 探测服务态、各厂商账户实时额度与 Token/费用流水。"""
    root = _magpie_root(base_url)
    p_norm = period if period in ("today", "7d", "30d") else "today"
    empty = {"available": False, "root": root or "", "version": "", "models_count": 0,
             "vendors": [], "accounts": [], "usage": None, "error": ""}
    if not root:
        empty["error"] = "当前使用远端端点，跳过本机 Magpie 额度探测"
        return empty
    try:
        r_info = requests.get(f"{root}/", timeout=timeout)
        info = r_info.json() if r_info.status_code == 200 else {}
        if not isinstance(info, dict) or info.get("name") != "magpie":
            empty["error"] = f"{root} 不是 Magpie 服务"
            return empty
    except Exception as exc:
        empty["error"] = f"本机 Magpie 未响应（{type(exc).__name__}）"
        return empty

    accounts: list[dict] = []
    vendor_map: dict[str, dict] = {}
    try:
        rq = requests.get(f"{root}/v1/magpie/quotas", timeout=timeout)
        qdata = (rq.json() if rq.status_code == 200 else {}).get("data") or []
        for item in qdata:
            if not isinstance(item, dict):
                continue
            prov = str(item.get("provider") or "unknown").strip().lower()
            err = str(item.get("error") or "")
            raw_wins = item.get("windows") or []
            wins = []
            for w in raw_wins:
                if not isinstance(w, dict):
                    continue
                if str(w.get("lane") or "").lower() == "images" or str(w.get("name") or "").lower() == "image generation":
                    continue
                wins.append({
                    "name": str(w.get("name") or ""),
                    "used": w.get("used"),
                    "remaining": w.get("remaining"),
                    "display": w.get("display"),
                    "resets_at": w.get("resetsAt"),
                })
            rem = _pick_account_remaining(raw_wins, bool(err))
            acc = {
                "provider": prov,
                "name": str(item.get("name") or vendor_label(prov)),
                "plan": str(item.get("plan") or ""),
                "account": mask_account(str(item.get("user") or "")),
                "error": "账号登录失效" if err else "",
                "remaining_pct": rem,
                "windows": wins,
            }
            accounts.append(acc)
            vm = vendor_map.setdefault(prov, {
                "provider": prov, "name": acc["name"], "total_accounts": 0,
                "usable_accounts": 0, "best_remaining_pct": None, "status": "unknown", "accounts": [],
            })
            vm["total_accounts"] += 1
            vm["accounts"].append(acc)
            if not err and (rem is None or rem > 0):
                vm["usable_accounts"] += 1
            if rem is not None:
                cur_best = vm["best_remaining_pct"]
                vm["best_remaining_pct"] = rem if cur_best is None else max(cur_best, rem)
    except Exception:
        pass

    for vm in vendor_map.values():
        best = vm["best_remaining_pct"]
        if vm["usable_accounts"] == 0:
            vm["status"] = "exhausted"
        elif best is not None and best < 15.0:
            vm["status"] = "low"
        else:
            vm["status"] = "ok"

    usage_summary = None
    try:
        ru = requests.get(f"{root}/v1/magpie/usage", params={"period": p_norm}, timeout=timeout)
        if ru.status_code == 200:
            ud = ru.json() or {}
            timed = int(ud.get("timed") or 0)
            avg_ttft = round(float(ud.get("ttft_ms") or 0) / timed) if timed > 0 else None
            raw_models = sorted(
                [m for m in (ud.get("models") or []) if isinstance(m, dict)],
                key=lambda x: (int(x.get("calls") or 0), int(x.get("input") or 0) + int(x.get("output") or 0)),
                reverse=True,
            )
            top_models = [{
                "model": f"{m.get('provider')}/{m.get('model')}" if m.get("provider") else str(m.get("model") or ""),
                "provider": str(m.get("provider") or ""),
                "host": mask_account(str(m.get("host") or "")),
                "calls": int(m.get("calls") or 0),
                "errors": int(m.get("errors") or 0),
                "input": int(m.get("input") or 0),
                "output": int(m.get("output") or 0),
                "cache_read": int(m.get("cache_read") or 0),
                "cost": round(float(m.get("cost") or 0), 4),
                "credits": round(float(m.get("credits") or 0), 2),
            } for m in raw_models[:12]]
            series = [{
                "label": s.get("label"),
                "calls": int(s.get("calls") or 0),
                "errors": int(s.get("errors") or 0),
                "input": int(s.get("input") or 0),
                "output": int(s.get("output") or 0),
                "cache_read": int(s.get("cache_read") or 0),
                "cost": round(float(s.get("cost") or 0), 4),
            } for s in (ud.get("series") or [])[-24:]]
            usage_summary = {
                "period": str(ud.get("period") or p_norm),
                "since": str(ud.get("since") or ""),
                "calls": int(ud.get("calls") or 0),
                "errors": int(ud.get("errors") or 0),
                "input": int(ud.get("input") or 0),
                "output": int(ud.get("output") or 0),
                "cache_read": int(ud.get("cache_read") or 0),
                "reasoning": int(ud.get("reasoning") or 0),
                "cost": round(float(ud.get("cost") or 0), 4),
                "credits": round(float(ud.get("credits") or 0), 2),
                "avg_ttft_ms": avg_ttft,
                "top_models": top_models,
                "series": series,
            }
    except Exception:
        pass

    return {
        "available": True,
        "root": root,
        "version": str(info.get("version") or ""),
        "models_count": int(info.get("models") or 0),
        "vendors": list(vendor_map.values()),
        "accounts": accounts,
        "usage": usage_summary,
        "error": "",
    }


def test_connection(base_url: str, api_key_env: str, model: str, timeout: float = 15.0) -> dict:
    """不改动配置的前提下试调 1 次最小 JSON 问答，核实连通性与延迟。"""
    from openai import OpenAI

    base, key, env_name = _resolve_parts(base_url, api_key_env)
    m = str(model or "").strip()
    if not m:
        return {"ok": False, "error": "请先选择要测试的模型", "ms": 0, "json_ok": False, "tokens": {}}
    if not key:
        return {"ok": False, "error": f"未配置环境变量 {env_name}", "ms": 0, "json_ok": False, "tokens": {}}
    t0 = time.perf_counter()
    try:
        cli = OpenAI(api_key=key or "local", base_url=base, timeout=timeout, max_retries=0)
        resp = cli.chat.completions.create(
            model=m,
            temperature=0.0,
            max_tokens=256,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": "只输出紧凑 JSON 对象：{\"ok\":true}"},
                {"role": "user", "content": "ping"},
            ],
        )
        ms = int((time.perf_counter() - t0) * 1000)
        raw = (resp.choices[0].message.content or "").strip()
        usage = getattr(resp, "usage", None)
        tokens = {k: int(getattr(usage, k, 0) or 0) for k in ("prompt_tokens", "completion_tokens", "total_tokens")} if usage else {}
        json_ok = False
        if raw:
            try:
                parsed = json.loads(raw[raw.find("{"): raw.rfind("}") + 1])
                json_ok = isinstance(parsed, dict)
            except Exception:
                json_ok = False
        return {"ok": True, "ms": ms, "json_ok": json_ok, "tokens": tokens, "model": m, "preview": raw[:120], "error": ""}
    except Exception as exc:
        ms = int((time.perf_counter() - t0) * 1000)
        return {"ok": False, "ms": ms, "json_ok": False, "tokens": {}, "model": m,
                "error": f"{type(exc).__name__}: {str(exc)[:180]}"}


def public_ai_state(cfg: dict) -> dict:
    """返回前端展示用的安全配置摘要（绝不包含 API Key 原文）。"""
    base, key, env_name = resolve(cfg)
    fb_base = str(cfg.get("ai_fallback_base_url") or "").strip().rstrip("/")
    fb_env = str(cfg.get("ai_fallback_api_key_env") or "").strip()
    _, fb_key, fb_resolved_env = _resolve_parts(fb_base or base, fb_env or env_name)
    return {
        "preset_id": preset_for_url(base),
        "ai_base_url": base,
        "ai_api_key_env": env_name,
        "ai_api_key_ready": bool(key),
        "model": str(cfg.get("model") or ""),
        "exit_ai_model": str(cfg.get("exit_ai_model") or ""),
        "live_ai_model": str(cfg.get("live_ai_model") or cfg.get("model") or ""),
        "live_shadow_enabled": bool(cfg.get("live_shadow_enabled", True)),
        "live_ai_prompt_mode": str(cfg.get("live_ai_prompt_mode") or "full").lower(),
        "live_ai_max_tokens": int(cfg.get("live_ai_max_tokens", 6000)),
        "live_ai_timeout_sec": float(cfg.get("live_ai_timeout_sec", 30)),
        "ai_max_tokens": int(cfg.get("ai_max_tokens", 3200)),
        "ai_timeout_sec": float(cfg.get("ai_timeout_sec", 30)),
        "ai_fallback_enabled": bool(cfg.get("ai_fallback_enabled", False)),
        "ai_fallback_base_url": fb_base,
        "ai_fallback_api_key_env": fb_env,
        "ai_fallback_key_ready": bool(fb_key),
        "ai_fallback_resolved_env": fb_resolved_env,
        "ai_fallback_model": str(cfg.get("ai_fallback_model") or ""),
        "ai_failover_last": cfg.get("ai_failover_last"),
    }


def apply_failover_plan(cfg: dict, reason: str, channel: str = "live",
                        now: datetime | None = None) -> dict | None:
    """若已开启备用故障切换且备用配置合法可用且不同于当前，则原位切换并返回变更记录。"""
    if not cfg.get("ai_fallback_enabled"):
        return None
    cur_base, _cur_key, cur_env = resolve(cfg)
    cur_model = str(cfg.get("model") or "").strip()
    cur_live = str(cfg.get("live_ai_model") or cur_model).strip()
    active_cur_model = cur_model if channel == "formal" else cur_live

    fb_base_raw = str(cfg.get("ai_fallback_base_url") or "").strip().rstrip("/")
    fb_env_raw = str(cfg.get("ai_fallback_api_key_env") or "").strip()
    fb_model_raw = str(cfg.get("ai_fallback_model") or "").strip()
    if not fb_model_raw and not fb_base_raw:
        return None

    to_base = fb_base_raw or cur_base
    to_env = fb_env_raw or cur_env
    to_model = fb_model_raw or active_cur_model

    if to_base == cur_base and to_env == cur_env and to_model == active_cur_model:
        return None

    _tb, to_key, _te = _resolve_parts(to_base, to_env)
    if not to_key:
        return None

    ts = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    info = {
        "ts": ts,
        "channel": channel,
        "reason": str(reason or "")[:140],
        "from_base_url": cur_base,
        "from_api_key_env": cur_env,
        "from_model": cur_model,
        "from_live_model": cur_live,
        "to_base_url": to_base,
        "to_api_key_env": to_env,
        "to_model": to_model,
    }
    cfg["ai_base_url"] = to_base
    cfg["ai_api_key_env"] = to_env
    if channel == "formal":
        cfg["model"] = to_model
        if cur_live == cur_model or to_base != cur_base:
            cfg["live_ai_model"] = to_model
    else:
        cfg["live_ai_model"] = to_model
        # 仅当正式与影子共用同一模型（或切换整条上游端点）时同步切正式模型；独立配置的正式模型不被影子切备拖垮。
        if cur_model == cur_live or to_base != cur_base:
            cfg["model"] = to_model
    cfg["ai_failover_last"] = info
    return info
