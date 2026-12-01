"""animexin.dev source (same WordPress theme as animekhor: eplister series page, base64 <option> mirrors).

Difference: every mirror <option> LABEL names the subtitle language, e.g.
    "Hardsub English Ok.ru", "Hardsub Indonesia Dailymotion", "All Sub Player Rumble".
Mirrors labeled Indonesian-only are never used; English ones are preferred; "All Sub" / unlabeled ones are
ambiguous and only used when the setting `accept_ambiguous_sub_label` is on.
Pure parsing/selection (no network); fetching runs in the VPN container.
"""
from __future__ import annotations

import re

from . import animekhor
from .animekhor import (EpisodePage, Mirror, Post, _text, host_key, label_lang, ordered_mirrors,  # noqa: F401
                        parse_episode as _parse_episode, select_mirrors)


SITE_URL = "https://animexin.dev/"


def search_url(title: str) -> str:
    return animekhor.search_url(title, SITE_URL)


def parse_search(page: str):
    """Same theme as animekhor: search cards -> [SearchHit] (series pages on animexin.dev only)."""
    return animekhor.parse_search(page, SITE_URL)


def parse_series(page: str, base_url: str = ""):
    """-> (heading, posts, next-url). Post titles are the list titles, which already contain the show name
    ('Jade Dynasty Season 3 Episode 26 END Subtitle'), so the heading is not prepended."""
    heading, posts, nxt = animekhor.parse_series(page, base_url)
    fixed = []
    box = re.search(r'class="eplister"(.*?)</ul>', page, re.S)
    for m in re.finditer(r'<li[^>]*>\s*<a href="([^"]+)">(.*?)</a>\s*</li>', box.group(1) if box else "", re.S):
        href, inner = m.groups()
        num = re.search(r'class="epl-num">(.*?)</div>', inner, re.S)
        ttl = re.search(r'class="epl-title">(.*?)</div>', inner, re.S)
        dt = re.search(r'class="epl-date">(.*?)</div>', inner, re.S)
        number = _text(num.group(1)) if num else ""
        title = _text(ttl.group(1)) if ttl else ""
        if not re.search(r"\bep", title, re.I) and number[:1].isdigit():
            title = f"{heading} Episode {number}".strip()
        fixed.append(Post(href, number, title, _text(dt.group(1)) if dt else ""))
    return heading, fixed, nxt


def parse_episode(page: str) -> EpisodePage:
    """Same page layout as animekhor; the shared parser already tags every mirror with its label language."""
    return _parse_episode(page)
