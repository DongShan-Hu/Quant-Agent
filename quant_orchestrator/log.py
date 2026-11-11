"""Centralized logging setup for quant_orchestrator.

Usage in any module:
    from quant_orchestrator.log import get_logger
    logger = get_logger(__name__)
    logger.info("...")
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path


_CONFIGURED = False


def _configure_root() -> None:
    """Set up the root logger once with a sensible format."""
    global _CONFIGURED
    if _CONFIGURED:
        return

    fmt = logging.Formatter(
        "[%(asctime)s] %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )

    root = logging.getLogger("quant_orchestrator")
    root.setLevel(logging.INFO)

    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(fmt)
    root.addHandler(handler)

    # 长跑批把 stderr 重定向到文件时，我们的 logging 和 qlib 的 loguru 同时往那个
    # 句柄写，实测会丢行（丢过整段 —— 于是"日志里没有告警"被误当成"没触发告警"）。
    # 设 QO_LOG_FILE 就额外写一份独占的文件，验证行为时以它为准。
    log_file = os.getenv("QO_LOG_FILE")
    if log_file:
        try:
            path = Path(log_file).expanduser()
            path.parent.mkdir(parents=True, exist_ok=True)
            fh = logging.FileHandler(path, encoding="utf-8")
            fh.setFormatter(fmt)
            root.addHandler(fh)
        except OSError as exc:      # 落不了盘也不能把主流程带崩
            sys.stderr.write(f"[log] 无法写入 QO_LOG_FILE={log_file}: {exc}\n")

    root.propagate = False
    _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    """Return a child logger under the quant_orchestrator namespace.

    ⚠️ `python -m quant_orchestrator.x.y` 会让该模块的 `__name__` 变成 `"__main__"`，
    于是 `get_logger(__name__)` 拿到的是根命名空间外的 logger —— 挂在
    "quant_orchestrator" 上的 handler 对它无效，**INFO 级别全部静默消失**
    （WARNING 还能靠 logging.lastResort 漏出来，所以现象是"只丢一部分"）。
    实测因此丢过整段日志，并据此做出过错误判断。这里把它接回命名空间。
    """
    _configure_root()
    if name == "__main__":
        name = "quant_orchestrator.__main__"
    return logging.getLogger(name)
