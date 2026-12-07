"""Plain, readable logging that never prints API keys."""
from __future__ import annotations

import logging
import os
import re
import sys

_SECRET_ENV = ("FINNHUB_API_KEY", "MASSIVE_API_KEY", "GITHUB_TOKEN")
_QUERY_KEY = re.compile(r"((?:token|apiKey|apikey)=)[^&\s]+")


def redact(text: str) -> str:
    text = _QUERY_KEY.sub(r"\1***", str(text))
    for name in _SECRET_ENV:
        value = os.environ.get(name)
        if value and len(value) > 4:
            text = text.replace(value, "***")
    return text


class _RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.getMessage())
        record.args = ()
        return True


def get_logger(name: str = "warren") -> logging.Logger:
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%H:%M:%S"))
        handler.addFilter(_RedactingFilter())
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
    return logger


class Problems:
    """Collects data-source failures so a run can finish and report them at the end."""

    def __init__(self) -> None:
        self.items: list[str] = []

    def add(self, message: str) -> None:
        message = redact(message)
        self.items.append(message)
        get_logger().warning("PROBLEM: %s", message)

    def __bool__(self) -> bool:
        return bool(self.items)
