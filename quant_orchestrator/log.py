"""Centralized logging setup for quant_orchestrator.

Usage in any module:
    from quant_orchestrator.log import get_logger
    logger = get_logger(__name__)
    logger.info("...")
"""

from __future__ import annotations

import logging
import sys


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

    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(fmt)

    root = logging.getLogger("quant_orchestrator")
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    root.propagate = False

    _CONFIGURED = True


def get_logger(name: str) -> logging.Logger:
    """Return a child logger under the quant_orchestrator namespace."""
    _configure_root()
    return logging.getLogger(name)
