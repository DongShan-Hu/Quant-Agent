"""策略注册表 —— KHunter `StrategyRegistry` 的轻量替代.

原版每次 `get_strategy()` 都重读一遍 yaml、重新实例化、再往 stdout 打满进度条，
是给它那个 Flask 前端"改完参数立即生效"设计的。我们跑的是批量扫描：
**yaml 只在进程启动时读一次**，之后拿到的策略对象是纯计算的，可以安全地丢进子进程。

保留的原版行为只有一条：`ma_periods` 这类参数在 yaml 里可能写成 `"5,10,20"`
字符串，必须转成 int 列表，否则策略里对它做切片会静默算错。
"""

from __future__ import annotations

import importlib
import inspect
import pkgutil
from pathlib import Path

import yaml

from ..log import get_logger
from .vendor.base_strategy import BaseStrategy

logger = get_logger(__name__)

PARAMS_FILE = Path(__file__).resolve().parent / "params.yaml"

_CLASSES: dict[str, type[BaseStrategy]] | None = None
_PARAMS: dict[str, dict] | None = None


def _discover() -> dict[str, type[BaseStrategy]]:
    """扫 vendor.strategies 包，收集所有 BaseStrategy 子类，键为类名。"""
    global _CLASSES
    if _CLASSES is not None:
        return _CLASSES

    from .vendor import strategies as pkg

    found: dict[str, type[BaseStrategy]] = {}
    for mod_info in pkgutil.iter_modules(pkg.__path__):
        if mod_info.name.startswith("_"):
            continue
        try:
            module = importlib.import_module(f"{pkg.__name__}.{mod_info.name}")
        except Exception as exc:
            logger.error("策略模块 %s 导入失败: %s", mod_info.name, exc)
            continue
        for _, obj in inspect.getmembers(module, inspect.isclass):
            # 只认在本模块里定义的类，否则 `from ..base_strategy import BaseStrategy`
            # 这种 re-export 会把同一个类在每个模块里各收一遍。
            if (issubclass(obj, BaseStrategy) and obj is not BaseStrategy
                    and obj.__module__ == module.__name__):
                found[obj.__name__] = obj

    _CLASSES = found
    return found


def _all_params() -> dict[str, dict]:
    global _PARAMS
    if _PARAMS is not None:
        return _PARAMS
    try:
        with open(PARAMS_FILE, encoding="utf-8") as f:
            _PARAMS = (yaml.safe_load(f) or {}).get("strategies", {})
    except OSError as exc:
        logger.warning("读不到 %s（%s），全部策略用代码内默认参数", PARAMS_FILE.name, exc)
        _PARAMS = {}
    return _PARAMS


def _coerce(params: dict) -> dict:
    """yaml 里的松散写法 → 策略代码期望的 Python 类型。"""
    out = {}
    for key, value in (params or {}).items():
        if key == "ma_periods" and isinstance(value, str):
            value = [int(p) for p in value.strip("[] ").split(",") if p.strip()]
        elif value == "null":
            value = None
        out[key] = value
    return out


def available() -> list[str]:
    """全部可用策略类名。"""
    return sorted(_discover())


def describe() -> dict[str, dict]:
    """类名 → {display_name, description, icon}，用于 UI 下拉框。"""
    cfg = _all_params()
    out = {}
    for name, cls in _discover().items():
        meta = cfg.get(name, {})
        out[name] = {
            "display_name": meta.get("display_name") or getattr(cls(), "name", name),
            "description": meta.get("description", ""),
            "icon": meta.get("icon", ""),
        }
    return out


def build(names: list[str] | None = None,
          overrides: dict[str, dict] | None = None) -> list[BaseStrategy]:
    """实例化策略。`names=None` 表示全部。

    `overrides` 形如 `{"MorningStarStrategy": {"volume_ratio": 2.0}}`，
    覆盖 yaml 里的值（UI 上调参走这条路）。
    """
    classes = _discover()
    cfg = _all_params()
    wanted = names or sorted(classes)

    built = []
    for name in wanted:
        cls = classes.get(name)
        if cls is None:
            logger.warning("没有名为 %s 的策略，跳过（可用: %s）", name, ", ".join(sorted(classes)))
            continue
        params = _coerce(cfg.get(name, {}).get("params", {}))
        params.update((overrides or {}).get(name, {}))
        try:
            obj = cls(params=params)
        except Exception as exc:
            logger.error("策略 %s 实例化失败: %s", name, exc)
            continue
        obj.qo_key = name          # 类名，落库/去重用（strategy.name 是中文显示名）
        built.append(obj)
    return built
