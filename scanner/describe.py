"""One plain sentence on what each business does, for the emails, the digest and ALERTS.md.

Where the sentence comes from, best first:
  1. descriptions.toml at the top of the repository: written by hand, edit freely.
  2. data/descriptions.json: a cache the nightly grading fills for companies not in (1),
     with the first sentence of the company profile on Massive (the free key the
     nightly price check already uses), shortened.
  3. If Massive has nothing, SEC's industry name in plain words.

The cache means Massive is asked about each company once, not every run.
"""
from __future__ import annotations

import re
import tomllib
from datetime import date, timedelta
from pathlib import Path

from .config import ROOT
from .http import HttpError
from .log import Problems, get_logger
from .storage import read_json, write_json

log = get_logger()

CURATED_FILE = ROOT / "descriptions.toml"
CACHE = "descriptions.json"
DEFAULTS = {"max_fetch_per_run": 20, "max_words": 30, "retry_after_days": 30}


def curated(path: Path | None = None) -> dict[str, str]:
    try:
        with open(path or CURATED_FILE, "rb") as fh:
            data = tomllib.load(fh)
    except (FileNotFoundError, tomllib.TOMLDecodeError) as exc:
        log.warning("Could not read descriptions.toml: %s", exc)
        return {}
    return {str(k).upper(): str(v).strip() for k, v in (data.get("descriptions") or {}).items()
            if str(v).strip()}


def load(data_dir: Path, curated_path: Path | None = None) -> dict[str, str]:
    """{ticker: sentence}. Hand-written lines win over the cache."""
    out = {t: e["text"] for t, e in read_json(data_dir / CACHE, {}).items()
           if isinstance(e, dict) and e.get("text")}
    out.update(curated(curated_path))
    return out


# --------------------------------------------------------------------------- shortening
_ABBREV = {"inc", "co", "corp", "ltd", "llc", "plc", "no", "st", "mr", "mrs", "dr", "jr", "sr",
           "vs", "etc", "approx", "dept", "est", "u.s", "u.k", "s.a", "n.v", "l.p", "e.g", "i.e"}


def first_sentence(text: str) -> str:
    text = " ".join((text or "").split())
    for m in re.finditer(r"[.!?](?=\s+[A-Z0-9\"(])", text):
        word = text[:m.start()].rsplit(" ", 1)[-1].lower().strip("(\"")
        if word in _ABBREV or len(word) == 1 or re.fullmatch(r"(?:[a-z]\.)+[a-z]", word):
            continue
        return text[:m.end()]
    return text


def shorten(text: str, max_words: int = 30) -> str:
    """The first sentence, cut to about max_words words (at a comma where one fits)."""
    s = first_sentence(text).strip()
    words = s.split()
    if len(words) > max_words:
        cut = " ".join(words[:max_words])
        comma = max(cut.rfind(","), cut.rfind(";"))
        if comma > 0 and len(cut[:comma].split()) >= max_words // 2:
            s = cut[:comma] + "."
        else:
            s = cut.rstrip(",;:") + "..."
    if s and s[-1] not in ".!?":
        s += "."
    return s


# --------------------------------------------------------------------------- SEC fallback
_WORDS = {"cleang": "cleaning", "heatg": "heating", "equip": "equipment", "indl": "industrial",
          "comml": "commercial", "refrig": "refrigeration", "prods": "products", "matl": "materials",
          "finishd": "finished", "furnishgs": "furnishings", "clothg": "clothing", "meas": "measuring",
          "elec": "electrical", "sys": "systems", "purifing": "purifying", "metalworkg": "metalworking",
          "bldg": "building", "bldgs": "buildings", "misc": "miscellaneous", "contaners": "containers",
          "svcs": "services", "mfg": "manufacturing", "ofices": "offices"}


def plain_industry(label: str | None) -> str:
    """'Retail-Family Clothing Stores' -> 'family clothing stores'."""
    s = (label or "").strip()
    s = re.sub(r"\([^)]*\)", " ", s)
    s = re.sub(r",?\s*NEC\b", " ", s)
    s = re.sub(r"^(Services|Retail)-\s*", "", s)
    s = re.sub(r"^Wholesale-\s*", "wholesale ", s)
    s = s.replace("-", " ").replace("&", "and").replace("of fices", "offices")
    words = [_WORDS.get(w.lower().strip(","), w.lower()) for w in s.split()]
    return " ".join(words).strip(" ,")


def industry_sentence(stock: dict) -> str:
    label = plain_industry(stock.get("sic_description")) or (stock.get("industry") or "").lower()
    return f"Industry (from SEC): {label}." if label else ""


# --------------------------------------------------------------------------- nightly refresh
def refresh(data_dir: Path, stocks: list[dict], massive, settings: dict, problems: Problems,
            today: date, curated_path: Path | None = None) -> dict:
    """Make sure every company on the list has a sentence. Asks Massive about at most
    max_fetch_per_run companies a night (its free plan allows 5 calls a minute); the
    rest get SEC's industry for now and are asked about on a later night."""
    cfg = {**DEFAULTS, **(settings.get("descriptions") or {})}
    mine = curated(curated_path)
    path = data_dir / CACHE
    cache = read_json(path, {})
    retry_before = (today - timedelta(days=cfg["retry_after_days"])).isoformat()
    asked = added = 0
    for s in stocks:
        t = s["ticker"]
        if t in mine:
            continue
        e = cache.get(t) or {}
        if e.get("source") == "massive":
            continue
        tried_recently = e.get("tried") and e["tried"] > retry_before
        if massive is not None and asked < cfg["max_fetch_per_run"] and not tried_recently:
            asked += 1
            try:
                text = massive.ticker_description(t)
            except HttpError as exc:
                text = None
                if exc.status not in (404,):
                    problems.add(f"Massive company profile for {t}: {exc}")
            if text:
                cache[t] = {"text": shorten(text, cfg["max_words"]), "source": "massive",
                            "as_of": today.isoformat()}
                added += 1
                continue
            e = {**e, "tried": today.isoformat()}
        fallback = industry_sentence(s)
        if fallback:
            cache[t] = {**e, "text": fallback, "source": "sec_industry", "as_of": today.isoformat()}
    write_json(path, dict(sorted(cache.items())))
    log.info("Business descriptions: %d hand-written, %d asked of Massive (%d found), %d in the cache",
             sum(1 for s in stocks if s["ticker"] in mine), asked, added, len(cache))
    return {"asked": asked, "added": added}


def cell(text: str | None) -> str:
    """Safe inside a Markdown table."""
    return (text or "").replace("|", "/")
