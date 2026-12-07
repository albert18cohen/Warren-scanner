"""Saves results back to the repository in the middle of a long run (GitHub Actions only)."""
from __future__ import annotations

import os
import subprocess
import time

from .log import get_logger

log = get_logger()

PATHS = ["ALERTS.md", "data"]


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], capture_output=True, text=True)


def save(message: str, tries: int = 3) -> bool:
    if not os.environ.get("GITHUB_ACTIONS"):
        return False
    _git("config", "user.name", "warren-scanner")
    _git("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
    _git("add", *PATHS)
    if _git("diff", "--cached", "--quiet").returncode == 0:
        return True
    if _git("commit", "-m", message).returncode != 0:
        log.warning("Could not commit results")
        return False
    for _ in range(tries):
        # If someone saved at the same moment, keep this run's fresh results.
        if _git("pull", "--rebase", "-X", "theirs").returncode == 0 and _git("push").returncode == 0:
            return True
        _git("rebase", "--abort")
        time.sleep(10)
    log.warning("Could not save results this time; the next save will include them")
    return False
