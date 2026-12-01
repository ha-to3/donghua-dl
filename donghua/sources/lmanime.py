"""lmanime.com source (WordPress "animestream" theme, the animexin/animekhor family: eplister series page).

Difference: the episode page's <select class="mirror"> does not carry base64 iframes. Every <option> links to a
server sub-page of the same episode (<episode-url>/v/<n>/) whose only player iframe is that server, and the
option LABEL names the subtitle language: "English", "English Alternative", "Multisub", "Portugues ...".
The episode page itself embeds the selected (else the first) server. So:
    parse_episode(page)                  -> the embedded server, labeled with its option label
    server_links(page, page_url)         -> [(index, label, url)] of the other servers (same-host /v/<n>/ only)
    expand_servers(page, url, get, ...)  -> EpisodePage with every wanted server (get() is injected: the worker's
                                            polite fetcher, so all traffic stays in the VPN container)
Only English-labeled servers are fetched by default (Multisub/unlabeled ones only with accept_ambiguous_sub_label);
the shared animekhor selection then applies the English-only, ambiguous and mirror-priority rules unchanged.
Pure parsing (no network here). Page content is data: links are only followed on lmanime.com itself.
"""
from __future__ import annotations

import html as htmllib
import re
from urllib.parse import urlparse

from . import animekhor, animexin
from .animekhor import (EpisodePage, Mirror, Post, _mirror_from_src, _text, host_key, label_lang,  # noqa: F401
                        ordered_mirrors, select_mirrors)

SITE_URL = "https://lmanime.com/"
HOST = "lmanime.com"
_PLAYER_HOSTS = ("ok.ru", "dailymotion", "rumble")


def search_url(title: str) -> str:
    return animekhor.search_url(title, SITE_URL)


def parse_search(page: str):
    """Same theme: search cards -> [SearchHit] (series pages on lmanime.com only)."""
    return animekhor.parse_search(page, SITE_URL)


def parse_series(page: str, base_url: str = ""):
    """Same eplister markup as animexin: -> (heading, posts, next-url)."""
    return animexin.parse_series(page, base_url)


def _options(page: str) -> list:
    """-> [(index, label, url, selected)] from the server <select>; only http(s) URLs on lmanime.com."""
    out = []
    for sel in re.finditer(r'<select[^>]*class="mirror"[^>]*>(.*?)</select>', page, re.S):
        for o in re.finditer(r"<option([^>]*)>(.*?)</option>", sel.group(1), re.S):
            attrs = o.group(1)
            v = re.search(r'value="([^"]*)"', attrs)
            url = htmllib.unescape(v.group(1)) if v else ""
            u = urlparse(url)
            if u.scheme not in ("http", "https") or (u.hostname or "").lower() != HOST or "blackhole" in url.lower():
                continue
            idx = re.search(r'data-index="(\d+)"', attrs)
            out.append((int(idx.group(1)) if idx else len(out) + 1, _text(o.group(2)), url,
                        bool(re.search(r"\bselected\b", attrs))))
    return out


def _player_iframe(page: str) -> str:
    for m in re.finditer(r"""<iframe[^>]+src=["']([^"']+)["']""", page, re.I):
        if host_key(m.group(1)) in _PLAYER_HOSTS or "player" in m.group(1):
            return m.group(1)
    return ""


def _embedded_index(opts) -> int:
    return next((i for i, _, _, sel in opts if sel), opts[0][0] if opts else 0)


def parse_episode(page: str) -> EpisodePage:
    """The server embedded in this page, labeled with its option label (so its language is known)."""
    h1 = re.search(r"<h1[^>]*>(.*?)</h1>", page, re.S)
    ep = EpisodePage(_text(h1.group(1)) if h1 else "")
    opts = _options(page)
    cur = _embedded_index(opts)
    label = next((lab for i, lab, _, _ in opts if i == cur), "page iframe")
    src = _player_iframe(page)
    mi = _mirror_from_src(label, src) if src else None
    if mi:
        mi.lang = label_lang(htmllib.unescape(label)) if label != "page iframe" else "unknown"
        mi.index = cur or 1
        ep.mirrors.append(mi)
    return ep


def wanted_lang(lang: str, accept_ambiguous: bool = False) -> bool:
    """Which server sub-pages are worth a request: English, plus all/unknown when ambiguous labels are accepted."""
    return lang == "en" or (accept_ambiguous and lang in ("all", "unknown"))


def server_links(page: str, accept_ambiguous: bool = False) -> list:
    """-> [(index, label, url)] of the servers NOT embedded in this page whose label is worth fetching."""
    opts = _options(page)
    cur = _embedded_index(opts)
    return [(i, lab, url) for i, lab, url, _ in opts
            if i != cur and wanted_lang(label_lang(htmllib.unescape(lab)), accept_ambiguous)]


def expand_servers(page: str, get, accept_ambiguous: bool = False) -> EpisodePage:
    """Episode page + its wanted server sub-pages -> one EpisodePage with every server mirror (deduped).
    get(url) -> html is the caller's polite fetcher; its exceptions (budget, block) propagate."""
    ep = parse_episode(page)
    seen = {(m.host, m.ident or m.url) for m in ep.mirrors}
    for idx, label, url in server_links(page, accept_ambiguous):
        src = _player_iframe(get(url))
        mi = _mirror_from_src(label, src) if src else None
        if not mi or (mi.host, mi.ident or mi.url) in seen:
            continue
        seen.add((mi.host, mi.ident or mi.url))
        mi.lang, mi.index = label_lang(htmllib.unescape(label)), idx
        ep.mirrors.append(mi)
    ep.mirrors.sort(key=lambda m: m.index)
    return ep
