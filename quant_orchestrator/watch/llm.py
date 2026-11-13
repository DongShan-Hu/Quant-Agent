"""AI 通道的 OpenAI 兼容配置。

默认仍走 DeepSeek 云端；把 ``ai_base_url`` 指向本机 Magpie 网关时，
无需真实 API Key，Magpie 自己管理上游账号和额度。
"""
from __future__ import annotations

import os

DEFAULT_BASE_URL = "https://api.deepseek.com/v1"
LOCAL_PREFIXES = ("http://127.0.0.1", "http://localhost", "http://[::1]", "http://0.0.0.0")


def resolve(cfg: dict) -> tuple[str, str, str]:
    """返回 (base_url, api_key, 环境变量名)。本机回环地址允许无 Key。"""
    base = str(cfg.get("ai_base_url") or os.getenv("QO_AI_BASE_URL") or DEFAULT_BASE_URL).strip().rstrip("/")
    env_name = str(cfg.get("ai_api_key_env") or "DEEPSEEK_API_KEY")
    key = os.getenv(env_name, "") or os.getenv("QO_AI_API_KEY", "")
    if not key and base.startswith(LOCAL_PREFIXES):
        key = "local"       # Magpie 本机网关不要求鉴权
    return base, key, env_name


def available(cfg: dict) -> tuple[bool, str]:
    _base, key, env_name = resolve(cfg)
    if key:
        return True, ""
    return False, f"未配置 {env_name}"


def client(cfg: dict, timeout: float = 20):
    from openai import OpenAI

    base, key, _env_name = resolve(cfg)
    return OpenAI(api_key=key or "local", base_url=base, timeout=timeout, max_retries=0)
