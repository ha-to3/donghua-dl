"""Sonarr-compatible file naming.

Sonarr "Replace Illegal Characters" behaviour (Smart Replace for colons):
  ': ' -> ' - '    ':' -> '-'
  backslash and slash -> '+'   < and > -> removed   ? -> '!'   * -> '-'   | and " -> removed
Trailing dots/spaces are trimmed (Windows). Control characters are dropped.
"""
from __future__ import annotations

import re

_MAP = {"\\": "+", "/": "+", "<": "", ">": "", "?": "!", "*": "-", "|": "", '"': ""}


_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def is_reserved(name: str) -> bool:
    """Windows device names (CON, NUL, COM1 ...) are reserved with or without an extension, any case."""
    return name.split(".", 1)[0].rstrip(" ").upper() in _RESERVED


def clean(name: str, component: bool = True) -> str:
    """Sonarr-style cleaning. component=True: the result is used as a whole path component (series folder),
    so a reserved Windows device name gets a '_' prefix. component=False: a fragment inside a longer name."""
    s = name.replace(": ", " - ").replace(":", "-")
    s = "".join(_MAP.get(c, c) for c in s)
    s = re.sub(r"[\x00-\x1f]", "", s)
    s = re.sub(r"\s{2,}", " ", s).strip().rstrip(". ")
    if component and is_reserved(s):
        s = "_" + s
    return s or "_"


def quality_full(height: int | None) -> str:
    return f"WEBDL-{height}p" if height else "WEBDL-1080p"


def episode_base(series: str, season: int, episode: int, ep_title: str, height: int = 1080,
                 untitled: bool = False) -> str:
    """File name without extension: {Series} - S{ss}E{ee} - {Title} {Quality Full}
    untitled=True (lite build): a missing title ('' / 'TBA') gives just {Series} - S{ss}E{ee}; a real title keeps the full form."""
    if untitled and (not (ep_title or "").strip() or ep_title == "TBA"):
        return f"{clean(series)} - S{season:02d}E{episode:02d}"
    return f"{clean(series)} - S{season:02d}E{episode:02d} - {clean(ep_title, component=False)} {quality_full(height)}"


def season_dir(series: str, season: int) -> str:
    return f"{clean(series)}/Season {season:02d}"
