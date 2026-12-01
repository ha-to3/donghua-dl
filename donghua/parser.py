"""Title parser for dirty YouTube playlist titles.

classify() returns a ParsedTitle whose `kind` is one of:
  episode      single episode (season/episode filled in)
  compilation  an episode range such as "EP 01-78" or "EP21-26"
  extra        no episode number (trailer, review, recap, PV, ...)
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

DASHES = "-\u2010\u2011\u2012\u2013\u2014~"
_SEASON_RE = re.compile(r"(?:\bseason|\bs)\s*0*(\d{1,2})(?!\d)", re.I)
_EP_RE = re.compile(
    r"\b(?:ep(?:isode)?s?)\.?\s*0*(\d{1,4})(?:\s*(?:[" + DASHES + r"]|\bto\b)\s*0*(\d{1,4}))?(?!\d)", re.I)
_EXTRA_RE = re.compile(
    r"\b(trailer|pv|preview|recap|review|behind the scenes|teaser|opening|ending|"
    r"ost|promo|making of|announcement|highlights?)\b", re.I)
# live-action / short dramas (animekill's "Short Drama" shelf): never a donghua episode, never the show
_SHORT_DRAMA_RE = re.compile(r"\bshort[\s_-]*drama\b", re.I)


@dataclass(frozen=True)
class ParsedTitle:
    kind: str                      # episode | compilation | extra
    season: int | None             # None -> use source default
    episode: int | None
    episode_end: int | None = None
    reason: str = ""


def normalize(title: str) -> str:
    # NFKC folds full-width punctuation (e.g. U+FF1A) to ASCII.
    return unicodedata.normalize("NFKC", title)


def classify(title: str, duration_s: float | None = None,
             min_minutes: float = 8, max_minutes: float = 35) -> ParsedTitle:
    t = normalize(title)
    sm = _SEASON_RE.search(t)
    season = int(sm.group(1)) if sm else None
    if _SHORT_DRAMA_RE.search(t):
        return ParsedTitle("extra", season, None, None, "short drama (not donghua)")
    em = _EP_RE.search(t)
    if not em:
        xm = _EXTRA_RE.search(t)
        return ParsedTitle("extra", season, None, None,
                           f"keyword '{xm.group(1)}'" if xm else "no episode number")
    if re.match(r"\.\d", t[em.end():]):
        # "Episode 2.5": a fractional number is a special/bonus, never episode 2 (it must not win the dedupe)
        return ParsedTitle("extra", season, None, None, f"fractional episode number {em.group(1)}{t[em.end():em.end() + 2]}")
    a = int(em.group(1))
    b = int(em.group(2)) if em.group(2) else None
    if b is not None and b != a:
        return ParsedTitle("compilation", season, a, b, f"range EP{a}-{b}")
    ep = ParsedTitle("episode", season, a)
    # Second guard: duration sanity.
    if duration_s:
        mins = duration_s / 60
        if mins > max_minutes:
            return ParsedTitle("compilation", season, a, None, f"duration {mins:.0f} min > {max_minutes:g}")
        if mins < min_minutes:
            return ParsedTitle("extra", season, a, None, f"duration {mins:.1f} min < {min_minutes:g}")
    return ep


def name_key(text: str) -> str:
    """Show-name comparison key: NFKC, casefolded, apostrophes dropped, other punctuation -> single spaces."""
    t = normalize(text or "").casefold().replace("'", "").replace("\u2019", "")
    return " ".join(re.sub(r"[^\w]+", " ", t).split())


def matches_show(title: str, show: str) -> bool:
    """True when the (normalized) show name appears as whole words in the title. Used to keep only the YouTube
    search hits that are really this show, not just any donghua the search returned."""
    k = name_key(show)
    if is_short_drama(title) and not is_short_drama(show):
        return False                      # a short drama never matches a donghua show of the same name
    return bool(k) and f" {k} " in f" {name_key(title)} "


def is_short_drama(title: str) -> bool:
    """animekill's live-action/short dramas ("Short Drama" shelf, tagged by its source module): not donghua."""
    return bool(_SHORT_DRAMA_RE.search(normalize(title or "")))
