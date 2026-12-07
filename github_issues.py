"""Opens a GitHub Issue for each new alert, so GitHub emails the owner. Free."""
from __future__ import annotations

import os

import requests

from .flags import REASON_TEXT
from .log import get_logger, redact

log = get_logger()


def _money(v) -> str:
    return "n/a" if v is None else f"${v:,.2f}"


def _pct(v) -> str:
    return "n/a" if v is None else f"{v:+.1%}"


def issue_title(flag: dict) -> str:
    return (f"Warren alert: {flag['ticker']} - {REASON_TEXT[flag['reason']].lower()} "
            f"({_money(flag['price'])}, buy-below {_money(flag.get('buy_below'))})")


def issue_body(flag: dict, source: str, timestamp: str, owner: str | None) -> str:
    lines = [
        f"**{flag['ticker']}** ({flag.get('name', '')}) was flagged by the {source} check.",
        "",
        f"- Reason: {REASON_TEXT[flag['reason']]}: {flag['detail']}",
        f"- Price: {_money(flag['price'])}",
        f"- Buy-below price: {_money(flag.get('buy_below'))}",
        f"- Intrinsic value (scanner estimate): {_money(flag.get('intrinsic_value'))}",
        f"- Discount to intrinsic value: {_pct(flag.get('discount_to_value'))}",
        f"- Flagged at: {timestamp}",
        "",
        "This is a research flag from a mechanical screen, not a recommendation to buy. "
        "See ALERTS.md for every current flag.",
    ]
    if owner:
        lines += ["", f"@{owner}"]
    return "\n".join(lines)


def open_issue(title: str, body: str) -> bool:
    """Returns True if the issue was created. Needs GITHUB_TOKEN and GITHUB_REPOSITORY,
    which GitHub Actions provides automatically."""
    token = os.environ.get("GITHUB_TOKEN")
    repo = os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo:
        log.info("Not running on GitHub, so no issue opened: %s", title)
        return False
    api = os.environ.get("GITHUB_API_URL", "https://api.github.com")
    try:
        resp = requests.post(f"{api}/repos/{repo}/issues",
                             json={"title": title, "body": body},
                             headers={"Authorization": f"Bearer {token}",
                                      "Accept": "application/vnd.github+json"},
                             timeout=30)
    except requests.RequestException as exc:
        log.warning("Could not open issue %r: %s", title, redact(str(exc)))
        return False
    if resp.status_code == 201:
        log.info("Opened issue: %s", title)
        return True
    log.warning("Could not open issue %r: HTTP %s %s", title, resp.status_code, redact(resp.text[:200]))
    return False
