"""animekill.com source (a Next.js app; no WordPress theme).

The pages are server-rendered: the data sits in the React Server Components payload of the HTML
(`self.__next_f.push([1, "<json string>"])` script chunks), read here as DATA with json.loads - nothing executes.
    series page  /anime/<anime_id>    -> "anime":{name, anime_id, anime_type, ...} + episode records
                                         {"episode_id","number","title","url"} -> posts
    episode page /<anime_id>-episode-<n> -> the page's own episode record also carries
                                         "full_title" ("Renegade Immortal Episode 168 English Sub"), "video_host"
                                         and "video_path": only the DEFAULT player (dailymotion / ok.ru / youtube).
                                         full_title is the mirror label, so the shared English-only rule applies.
    server list  the other server buttons are not in the HTML: the page's own script GETs the JSON
                 /api/data/parser/<anime_id>/<number> -> {"data":[{"serverName":"animekhor.org - ok.ru [ENGLISH]",
                 "decodeUrl":"https://ok.ru/videoembed/..."}, ...]} (the site's name for scraped mirrors).
                 expand_servers() reads it as data (json.loads, no execution), one extra request per episode,
                 and returns default + every listed server; serverName is the label (language rule as usual).
    search       the site's /search page is filled in by JavaScript (no hits in the HTML), so Find show reads the
                 public sitemap of series pages (/sitemap-animes.xml, one request) and matches the show name on
                 the slug; the series page then tells the type.
Short dramas: animekill lists live-action/short dramas with anime_type "SHORT_DRAMA_ANIME" (and a "Short Drama"
shelf). They are not donghua: parse_series marks every post title with " (Short Drama)", which the shared
parser classifies as an extra (never planned, never matched to a show), and search_hit_type() lets Find show drop them.
"""
from __future__ import annotations

import json
import re
from urllib.parse import urlparse

from .animekhor import EpisodePage, Mirror, Post, SearchHit, _mirror_from_src, _text, host_key, label_lang  # noqa: F401
from .animekhor import ordered_mirrors, select_mirrors  # noqa: F401
from ..parser import matches_show, name_key

SITE_URL = "https://animekill.com/"
HOST = "animekill.com"
SITEMAP_URL = SITE_URL + "sitemap-animes.xml"
SHORT_DRAMA_TYPES = ("SHORT_DRAMA_ANIME", "SHORT_DRAMA")
SHORT_DRAMA_TAG = " (Short Drama)"
_ID = r"[a-z0-9][a-z0-9-]{0,200}"


def rsc_payload(page: str) -> str:
    """Concatenated RSC string chunks of a Next.js page (JSON string literals, decoded safely). '' if none."""
    out = []
    for m in re.finditer(r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)', page or "", re.S):
        try:
            out.append(json.loads(m.group(1)))
        except ValueError:
            continue
    return "".join(out)


def _anime(payload: str) -> dict:
    """The page's "anime":{...} header fields (strings only)."""
    m = re.search(r'"anime":\{"sno":\d+,(.*?)\}', payload, re.S)
    body = m.group(1) if m else ""
    out = {}
    for k in ("name", "anime_id", "anime_type", "status", "synonyms"):
        v = re.search(r'"%s":("(?:[^"\\]|\\.)*")' % k, body)
        if v:
            try:
                out[k] = json.loads(v.group(1))
            except ValueError:
                pass
    return out


def is_short_drama(anime_type: str) -> bool:
    return (anime_type or "").strip().upper() in SHORT_DRAMA_TYPES


def search_url(title: str = "") -> str:
    """Find show reads the series sitemap (the /search page is JS-only); the title filters it in parse_search."""
    return SITEMAP_URL


def _slug_title(slug: str) -> str:
    return " ".join(w.capitalize() for w in slug.split("-"))


def parse_search(page: str, title: str = "") -> list[SearchHit]:
    """sitemap-animes.xml -> [SearchHit] for series pages on animekill.com whose slug names the show.
    The type is unknown until the series page is read ("?"); see search_hit_type()."""
    hits, seen = [], set()
    want = name_key(title)
    for loc in re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", page or ""):
        u = urlparse(loc)
        m = re.fullmatch(r"/anime/(%s)/?" % _ID, u.path or "")
        if u.scheme not in ("http", "https") or (u.hostname or "").lower() != HOST or not m or "blackhole" in loc:
            continue
        t = _slug_title(m.group(1))
        if want and not matches_show(t, title):
            continue
        if loc not in seen:
            seen.add(loc)
            hits.append(SearchHit(t, loc, "?", ""))
    return hits


def search_hit_type(series_page: str) -> tuple:
    """-> (name, anime_type) from a series page, for Find show to label hits and drop short dramas."""
    a = _anime(rsc_payload(series_page))
    return (a.get("name") or "").strip(), (a.get("anime_type") or "").strip()


def find(title: str, get, max_series: int = 4) -> dict:
    """Find show: sitemap -> hits naming the show -> read up to max_series series pages for name/type and drop
    short dramas. get(url) -> html is the caller's polite fetcher. -> {hits:[SearchHit], short_dramas:[title]}"""
    hits = parse_search(get(SITEMAP_URL), title)
    out, dropped = [], []
    for n, h in enumerate(hits):
        if n < max_series:
            name, typ = search_hit_type(get(h.url))
            if is_short_drama(typ):
                dropped.append(name or h.title)
                continue
            h = SearchHit(name or h.title, h.url, typ or "?", "")
        out.append(h)
    return {"hits": out, "short_dramas": dropped}


def parse_series(page: str, base_url: str = ""):
    """-> (heading, posts, None). Posts are this series' own episodes (episode_id '<anime_id>-episode-<n>'),
    newest first as listed, titled '<name> Episode <n>'. A short drama gets ' (Short Drama)' on every title."""
    p = rsc_payload(page)
    a = _anime(p)
    name = " ".join((a.get("name") or "").split())
    aid = a.get("anime_id") or ""
    tag = SHORT_DRAMA_TAG if is_short_drama(a.get("anime_type", "")) else ""
    posts, seen = [], set()
    for m in re.finditer(r'\{"episode_id":"(%s)","number":(\d+(?:\.\d+)?),"title":"((?:[^"\\]|\\.)*)"'
                         r'(?:,"thumbnail":"(?:[^"\\]|\\.)*")?,"url":"(/%s)"' % (_ID, _ID), p):
        eid, num, _title, path = m.groups()
        if not aid or not eid.startswith(aid + "-episode-") or eid in seen:
            continue
        seen.add(eid)
        n = num[:-2] if num.endswith(".0") else num
        posts.append(Post(SITE_URL + path.lstrip("/"), n, f"{name} Episode {n}{tag}", ""))
    return name + tag, posts, None


def parse_episode(page: str) -> EpisodePage:
    """The page's own episode record (the only one with full_title) -> one mirror labeled with full_title."""
    p = rsc_payload(page)
    a = _anime(p)
    tag = SHORT_DRAMA_TAG if is_short_drama(a.get("anime_type", "")) else ""
    m = re.search(r'"full_title":("(?:[^"\\]|\\.)*"),"video_host":("(?:[^"\\]|\\.)*"),'
                  r'"video_path":("(?:[^"\\]|\\.)*")', p)
    if not m:
        h1 = re.search(r"<h1[^>]*>(.*?)</h1>", page or "", re.S)
        return EpisodePage((_text(h1.group(1)) if h1 else "") + tag)
    full, vhost, vpath = (json.loads(g) for g in m.groups())   # the page's DEFAULT server only; see expand_servers
    full = " ".join(full.split())
    ep = EpisodePage(full + tag)
    vhost = vhost.strip().lower()
    if re.fullmatch(r"[a-z0-9.-]+", vhost) and vpath.startswith("/"):
        mi = _mirror_from_src(full, f"https://{vhost}{vpath}")
        if mi:
            mi.lang, mi.index = label_lang(full), 1
            ep.mirrors.append(mi)
    return ep


API_PATH = "api/data/parser/"
MAX_SERVERS = 20


def _own_record(page: str):
    """-> (anime_id, number) of the page's own episode record (the one carrying full_title), or None."""
    m = re.search(r'"episode_id":"(%s)","number":(\d+(?:\.\d+)?),[^{}]*?"full_title"' % _ID, rsc_payload(page))
    if not m:
        return None
    eid, num = m.groups()
    aid = _anime(rsc_payload(page)).get("anime_id") or ""
    if not aid or not eid.startswith(aid + "-episode-") or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,200}", aid):
        return None
    return aid, (num[:-2] if num.endswith(".0") else num)


def servers_url(page: str) -> str:
    """The JSON the page's own script reads for its server buttons ('' when the page names no episode)."""
    rec = _own_record(page)
    return f"{SITE_URL}{API_PATH}{rec[0]}/{rec[1]}" if rec else ""


def parse_servers(raw: str) -> list:
    """{"data":[{"serverName","decodeUrl"}]} -> [Mirror] in listed order (lang from serverName). Data only."""
    try:
        data = json.loads(raw or "")
    except ValueError:
        return []
    rows = data.get("data") if isinstance(data, dict) else None
    out = []
    for r in (rows if isinstance(rows, list) else [])[:MAX_SERVERS]:
        if not isinstance(r, dict) or not isinstance(r.get("decodeUrl"), str):
            continue
        label = " ".join(str(r.get("serverName") or "").split())[:120]
        mi = _mirror_from_src(label, r["decodeUrl"])
        if mi:
            mi.lang = label_lang(label)
            out.append(mi)
    return out


def expand_servers(page: str, get, accept_ambiguous: bool = False) -> EpisodePage:
    """Episode page + its server list JSON -> one EpisodePage: the default player first, then every listed server
    in page order. Same-host servers stay separate mirrors; only the exact same video (host + id/url) is dropped.
    get(url) -> text is the caller's polite fetcher (budget / block exceptions propagate, except a plain
    FetchError on the list: the default player alone is still returned)."""
    ep = parse_episode(page)
    url = servers_url(page)
    if not url:
        return ep
    try:
        listed = parse_servers(get(url))
    except Exception as exc:
        if type(exc).__name__ != "FetchError" or "request budget" in str(exc):
            raise
        listed = []
    seen = {(m.host, m.ident or m.url) for m in ep.mirrors}
    for mi in listed:
        k = (mi.host, mi.ident or mi.url)
        if k not in seen:
            seen.add(k)
            ep.mirrors.append(mi)
    for i, m in enumerate(ep.mirrors, 1):
        m.index = i
    return ep
