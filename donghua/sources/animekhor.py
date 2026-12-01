"""animekhor.org source: series page -> episode posts -> mirrors.

Pure parsing/selection logic (no network); the polite fetching lives in fetch.py and runs in the
VPN container. Page content is data only: mirror iframes are never loaded, only their src URL is
read, and only hosts that yt-dlp handles natively (ok.ru, dailymotion by default) are probed.
"""
from __future__ import annotations

import base64
import html as htmllib
import re
from dataclasses import dataclass, field
from urllib.parse import parse_qs, urlparse

from ..parser import classify, normalize
from ..quality import DEFAULT_RULE, fmt_sizes, passes

DEFAULT_PRIORITY = ("ok.ru", "dailymotion", "rumble")
# hosts yt-dlp cannot read (mega.nz embeds: "Unsupported URL"); never enabled, listed so the plan can say why
UNSUPPORTED_HOSTS = ("mega",)
_EXTRA_WORDS = re.compile(r"\b(trailer|pv|preview|recap|teaser|promo|behind the scenes|making of)\b", re.I)


@dataclass
class Post:
    url: str
    number: str          # as shown in the list ("26")
    title: str           # "<series heading> <list title>" e.g. "Jade Dynasty Season 3 Episode 26"
    date: str = ""


@dataclass
class Mirror:
    label: str
    host: str            # normalized key: "ok.ru", "dailymotion", or the raw hostname
    url: str             # iframe src as found on the page (absolute)
    ytdlp_url: str       # URL handed to yt-dlp
    ident: str = ""
    lang: str = "en"     # subtitle language promised by the label: en | id | all | unknown (animexin labels it)
    index: int = 0       # position in the page's mirror list


@dataclass
class EpisodePage:
    title: str
    mirrors: list = field(default_factory=list)


# ---------------------------------------------------------------- series page

def _text(s: str) -> str:
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", "", s))).strip()


def parse_series(page: str, base_url: str = "") -> tuple[str, list[Post], str]:
    """-> (series heading, posts in page order, next-page URL or '')."""
    h1 = re.search(r"<h1[^>]*>(.*?)</h1>", page, re.S)
    heading = _text(h1.group(1)) if h1 else ""
    posts = []
    box = re.search(r'class="eplister"(.*?)</ul>', page, re.S)
    for m in re.finditer(r'<li[^>]*>\s*<a href="([^"]+)">(.*?)</a>\s*</li>', box.group(1) if box else "", re.S):
        href, inner = m.groups()
        num = re.search(r'class="epl-num">(.*?)</div>', inner, re.S)
        ttl = re.search(r'class="epl-title">(.*?)</div>', inner, re.S)
        dt = re.search(r'class="epl-date">(.*?)</div>', inner, re.S)
        number = _text(num.group(1)) if num else ""
        lt = _text(ttl.group(1)) if ttl else ""
        if not re.search(r"\bep", lt, re.I) and number.isdigit():
            lt = f"Episode {number}"
        posts.append(Post(href, number, f"{heading} {lt}".strip(), _text(dt.group(1)) if dt else ""))
    nxt = re.search(r'<link[^>]+rel="next"[^>]+href="([^"]+)"', page) or \
        re.search(r'<a[^>]+class="[^"]*\bnext\b[^"]*"[^>]+href="([^"]+)"', page)
    return heading, posts, (nxt.group(1) if nxt else "")


# ---------------------------------------------------------------- site search (WordPress /?s=<title>)

SITE_URL = "https://animekhor.org/"


@dataclass
class SearchHit:
    title: str           # series title as listed on the search page
    url: str             # series page URL (absolute, same host as the site)
    kind: str = ""       # theme badge: ONA, Movie, Special, ...
    status: str = ""     # Ongoing / Completed (when the card shows it)


def search_url(title: str, site_url: str = SITE_URL) -> str:
    from urllib.parse import quote_plus
    return f"{site_url.rstrip('/')}/?s={quote_plus(' '.join((title or '').split()))}"


def parse_search(page: str, site_url: str = SITE_URL) -> list[SearchHit]:
    """Search result cards (<article class="bs"> ... <a href title> ... <div class="typez X">) -> hits in page
    order. Page content is data: only http(s) links on the site's own host are kept, never a bot-trap URL."""
    host = (urlparse(site_url).hostname or "").lower()
    box = re.search(r'class="listupd"(.*?)(?:class="pagination"|</main>|$)', page, re.S)
    hits, seen = [], set()
    for art in re.finditer(r'<article class="bs"[^>]*>(.*?)</article>', box.group(1) if box else "", re.S):
        inner = art.group(1)
        a = re.search(r'<a href="([^"]+)"[^>]*?title="([^"]*)"', inner)
        if not a:
            continue
        url, title = htmllib.unescape(a.group(1)), _text(a.group(2))
        u = urlparse(url)
        if u.scheme not in ("http", "https") or (u.hostname or "").lower() != host or "blackhole" in url.lower():
            continue
        if url in seen:
            continue
        seen.add(url)
        kind = re.search(r'class="typez[^"]*">(.*?)</div>', inner, re.S)
        st = re.search(r'class="status[^"]*">(.*?)</div>', inner, re.S) or re.search(r'class="epx">(.*?)</span>', inner, re.S)
        hits.append(SearchHit(title, url, _text(kind.group(1)) if kind else "", _text(st.group(1)) if st else ""))
    return hits


# ---------------------------------------------------------------- episode page

def host_key(url_or_name: str) -> str:
    """Canonical mirror key used in settings.ini and history: 'ok.ru', 'dailymotion', else the hostname."""
    s = (url_or_name or "").strip().lower()
    host = urlparse(s if "//" in s else "//" + s).hostname or s
    host = host.removeprefix("www.")
    if host.endswith("dailymotion.com") or host == "dai.ly" or host == "dailymotion":
        return "dailymotion"
    if host == "ok.ru" or host.endswith(".ok.ru") or host == "odnoklassniki.ru":
        return "ok.ru"
    if host == "rumble.com" or host.endswith(".rumble.com") or host == "rumble":
        return "rumble"
    if host == "mega.nz" or host.endswith(".mega.nz") or host in ("mega.io", "mega"):
        return "mega"
    return host


def _mirror_from_src(label: str, src: str) -> Mirror | None:
    src = htmllib.unescape(src.strip())
    if src.startswith("//"):
        src = "https:" + src
    if not re.match(r"https?://", src, re.I):
        return None
    host = host_key(src)
    u = urlparse(src)
    ident, yurl = "", src
    if host == "ok.ru":
        m = re.search(r"/(?:videoembed|video)/(\d+)", u.path)
        if m:
            ident, yurl = m.group(1), f"https://ok.ru/video/{m.group(1)}"
    elif host == "dailymotion":
        m = re.search(r"/(?:embed/)?video/([a-z0-9]+)", u.path, re.I)
        vid = m.group(1) if m else (parse_qs(u.query).get("video") or [""])[0]
        if vid:
            ident, yurl = vid, f"https://www.dailymotion.com/video/{vid}"
    elif host == "rumble":      # yt-dlp's RumbleEmbed extractor takes the embed URL as is
        m = re.search(r"/embed/([a-z0-9]+)", u.path, re.I)
        if m:
            ident, yurl = m.group(1), f"https://rumble.com/embed/{m.group(1)}/"
    elif host == "mega":        # unsupported by yt-dlp; kept only for reporting
        ident = u.path.rstrip("/").rsplit("/", 1)[-1] + (("#" + u.fragment[:8]) if u.fragment else "")
    return Mirror(label, host, src, yurl, ident)


def parse_episode(page: str) -> EpisodePage:
    h1 = re.search(r"<h1[^>]*>(.*?)</h1>", page, re.S)
    ep = EpisodePage(_text(h1.group(1)) if h1 else "")
    seen = set()

    def add(label, src):
        mi = _mirror_from_src(label, src)
        if mi and (mi.host, mi.ident or mi.url) not in seen:
            seen.add((mi.host, mi.ident or mi.url))
            ep.mirrors.append(mi)

    for sel in re.finditer(r'<select[^>]*class="mirror"[^>]*>(.*?)</select>', page, re.S):
        for o in re.finditer(r"<option([^>]*)>(.*?)</option>", sel.group(1), re.S):
            v = re.search(r'value="([^"]*)"', o.group(1))
            if not v or not v.group(1):
                continue
            try:
                raw = base64.b64decode(v.group(1) + "=" * (-len(v.group(1)) % 4)).decode("utf-8", "replace")
            except Exception:
                continue
            src = re.search(r"""<iframe[^>]+src=["']([^"']+)["']""", raw, re.I)
            if src:
                add(_text(o.group(2)), src.group(1))
    # the player embedded by default in the page body (not an ad frame)
    for m in re.finditer(r"""<iframe[^>]+src=["']([^"']+)["']""", page, re.I):
        if host_key(m.group(1)) in ("ok.ru", "dailymotion", "rumble") or "player" in m.group(1):
            add("page iframe", m.group(1))
    for i, m in enumerate(ep.mirrors, 1):
        m.lang = label_lang(htmllib.unescape(m.label)) if m.label != "page iframe" else "unknown"
        m.index = i
    return ep


# ---------------------------------------------------------------- subtitle language of a mirror label

_EN = re.compile(r"\b(english|eng|en)\b", re.I)
_ID = re.compile(r"\b(indonesia|indonesian|indo|id)\b", re.I)
_ALL = re.compile(r"\b(all\s*sub|multi[\s-]*(?:sub|lang\w*)?)", re.I)


def label_lang(label: str) -> str:
    """'Hardsub English Ok.ru' / 'ok.ru [ENGLISH]' -> en ; 'Hardsub Indonesia Mega' -> id ;
    'All Sub Player X' / 'VidPlayer [MULTI SUB]' -> all ; else unknown. Only en is trusted by default."""
    en, idn = bool(_EN.search(label)), bool(_ID.search(label))
    if en and idn:
        return "all"           # "English + Indonesian" style label: both languages offered, not provably English-only
    if en:
        return "en"
    if idn:
        return "id"
    if _ALL.search(label):
        return "all"
    return "unknown"


def _lang_rank(lang: str) -> int:
    return {"en": 0, "all": 1, "unknown": 1}.get(lang, 9)


def select_mirrors(mirrors, priority=DEFAULT_PRIORITY, accept_ambiguous=False):
    """-> (usable mirrors in try order, why-not text or ''). English-labeled mirrors first (host priority inside),
    then ambiguous ones (MULTI SUB, All Sub, no language) only if accepted. Indonesian-only mirrors are never returned."""
    enabled = ordered_mirrors(mirrors, priority)
    usable = [m for m in enabled if m.lang == "en" or (accept_ambiguous and m.lang in ("all", "unknown"))]
    usable.sort(key=lambda m: _lang_rank(m.lang))   # stable: keeps host priority within a language class
    why = ""
    if enabled and not usable:
        why = "only non-English-labeled mirrors: " + ", ".join(f"{m.host}[{m.label}]" for m in enabled)
    return usable, why


# ---------------------------------------------------------------- selection

def classify_post(title: str, duration_s=None, min_minutes=8, max_minutes=35):
    """Like parser.classify, plus: preview/trailer/recap keywords next to an episode number = extra."""
    p = classify(title, duration_s, min_minutes, max_minutes)
    if p.kind == "episode":
        xm = _EXTRA_WORDS.search(normalize(title))
        if xm:
            from ..parser import ParsedTitle
            return ParsedTitle("extra", p.season, p.episode, None, f"keyword '{xm.group(1)}'")
    return p


def ordered_mirrors(mirrors, priority=DEFAULT_PRIORITY):
    """Enabled mirrors only (hosts listed in `priority`), in priority order. Others are OFF."""
    prio = [host_key(p) for p in priority if p.strip()]
    return sorted((m for m in mirrors if m.host in prio), key=lambda m: prio.index(m.host))


def choose_mirror(mirrors, probe, priority=DEFAULT_PRIORITY, rule=DEFAULT_RULE):
    """Walk the enabled mirrors in priority order; probe(mirror) -> {'sizes': [(w, h)], 'error'}.
    -> (chosen Mirror | None, {host: summary}). The first mirror with a stream passing the quality rule wins."""
    tried = {}
    for m in ordered_mirrors(mirrors, priority):
        r = probe(m) or {}
        sizes = r.get("sizes") or []
        tried[m.host] = r.get("error") or fmt_sizes(sizes)
        if any(passes(w, h, rule) for w, h in sizes):
            return m, tried
    return None, tried
