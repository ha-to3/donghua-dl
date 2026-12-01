"""donghuastream.org source (v7.22): the same WordPress "animestream" theme as animexin.dev / animekhor.org.

Thin module: the series page, the base64 <select class="mirror"> options and the label -> subtitle language rules
are the shared theme code (animexin / animekhor); only the host differs. Its `epl-num` is free text
("17 (Good Sub)(4K)+(Download Link) (Also Test new player)"), so Post.number keeps just the leading number.
Pure parsing/selection (no network); fetching runs in the VPN container.
"""
from __future__ import annotations

import re
from dataclasses import replace

from . import animekhor, animexin
from .animekhor import (EpisodePage, Mirror, Post, _text, host_key, label_lang, ordered_mirrors,  # noqa: F401
                        select_mirrors)


SITE_URL = "https://donghuastream.org/"


def search_url(title: str) -> str:
    return animekhor.search_url(title, SITE_URL)


def parse_search(page: str):
    """Same theme as animekhor: search cards -> [SearchHit] (series pages on donghuastream.org only)."""
    return animekhor.parse_search(page, SITE_URL)


def parse_series(page: str, base_url: str = ""):
    """-> (heading, posts, next-url): the animexin list titles ('Jade Dynasty Season 4 Episode 17 Multiple Subtitles'),
    with the free-text epl-num cut down to its leading number ('17')."""
    heading, posts, nxt = animexin.parse_series(page, base_url)
    fixed = []
    for p in posts:
        m = re.match(r"\d+(?:\.\d+)?", p.number)
        fixed.append(replace(p, number=m.group(0)) if m else p)
    return heading, fixed, nxt


def parse_episode(page: str) -> EpisodePage:
    """Same page layout as animexin: every <option> is a mirror (its label names the subtitle language); the
    vikingfile 'Download' link of the page is not a mirror option and is never read."""
    return animexin.parse_episode(page)
