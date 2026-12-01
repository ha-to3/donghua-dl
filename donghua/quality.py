"""The "is this 1080p?" rule.

width_or_height (default): a video counts as 1080p when width >= 1900 OR height >= 1060.
    This covers cropped ultrawide encodes such as 1920x816 / 1920x804 (letterbox bars removed).
strict_height: height == 1080 exactly (the original rule).

The quality label in file names stays WEBDL-1080p either way.
"""
from __future__ import annotations

RULES = ("width_or_height", "strict_height")
DEFAULT_RULE = "width_or_height"
MIN_WIDTH = 1900
MIN_HEIGHT = 1060


def passes(width, height, rule: str = DEFAULT_RULE) -> bool:
    w, h = int(width or 0), int(height or 0)
    if rule == "strict_height":
        return h == 1080
    return w >= MIN_WIDTH or h >= MIN_HEIGHT


def format_selector(rule: str = DEFAULT_RULE) -> str:
    """yt-dlp -f expression that only matches formats passing `rule` (best of those wins)."""
    if rule == "strict_height":
        return "bv*[height=1080]+ba/b[height=1080]"
    return (f"bv*[width>={MIN_WIDTH}]+ba/bv*[height>={MIN_HEIGHT}]+ba/"
            f"b[width>={MIN_WIDTH}]/b[height>={MIN_HEIGHT}]")


def collect_sizes(formats) -> list:
    """Sorted unique (width, height) of the real video formats of a yt-dlp info dict."""
    sizes = sorted({(int(f.get("width") or 0), int(f["height"])) for f in formats
                    if f.get("height") and f.get("vcodec") != "none"}, key=lambda t: (t[1], t[0]))
    return sizes


def fmt_sizes(sizes) -> str:
    return ",".join(f"{w}x{h}" if w else f"?x{h}" for w, h in sizes) or "none"


def has_manual_english(sub_langs) -> bool:
    """True when a yt-dlp `subtitles` dict (keys = language codes) has a real English track.
    Machine captions ('en-auto'), undetermined ('und') and other languages do not count."""
    for k in sub_langs or ():
        k = str(k).lower()
        if k.endswith("-auto") or k in ("und", ""):
            continue
        if k == "en" or k.startswith("en-") or k.startswith("en_"):
            return True
    return False
