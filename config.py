"""Loads settings.toml and the secrets that GitHub passes in as environment variables."""
from __future__ import annotations

import os
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SETTINGS = ROOT / "settings.toml"


def load_settings(path: Path | str | None = None) -> dict:
    with open(path or DEFAULT_SETTINGS, "rb") as fh:
        return tomllib.load(fh)


def secret(name: str) -> str | None:
    """Return a secret from the environment, or None if it is missing/blank."""
    value = os.environ.get(name, "").strip()
    return value or None
