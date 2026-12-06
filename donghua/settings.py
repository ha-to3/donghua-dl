"""settings.ini loader."""
from __future__ import annotations

import configparser
import logging
import os
import re
from dataclasses import dataclass, field

from . import netsettings, subspref
from .quality import DEFAULT_RULE, RULES


KINDS = ("animexin", "animekhor", "lmanime", "animekill", "donghuastream", "youtube")
SITE_KINDS = KINDS[:-1]                     # the WordPress/Next.js episode sites (everything but youtube)
DISCOVERED_NAME = "shows_discovered.ini"   # "Find show" picks; merged under settings.ini (settings.ini wins)
YT_SEARCH_N = 40                            # how many YouTube search hits a search-spec source reads


@dataclass
class Source:
    name: str
    playlist_url: str           # youtube: playlist URL; animekhor: the /anime/<slug>/ series page URL
    series: str                 # Sonarr series title or numeric seriesId
    season: int = 1             # default season when a title has none
    season_offset: int = 0
    episode_offset: int = 0
    kind: str = "animekhor"     # animexin | animekhor | lmanime | animekill | donghuastream | youtube
    order: int = 0              # position of this kind inside its section's `source = a, b, c` list (try order)
    mirrors: tuple = ()         # per-show mirror priority override (empty = general mirror_priority)
    search: str = ""            # youtube without a playlist: search title (playlist_url is then empty)
    tmdb_id: int = 0            # v7.7: Find show saved the TMDB series id (0 = none); display names only
    # per-page seasons: a section with any `<site>_season` key covers every season its pages reach (per_page=True on
    # each of its sources). page_season: int (0 = specials) | "absolute" for a site page, None for the old form and
    # for youtube. page: 1 for the plain keys, n for `<site>_url_<n>` (a 2nd/3rd page of the same site).
    per_page: bool = False
    page_season: object = None
    page: int = 1
    season_starts: dict = field(default_factory=dict)   # absolute page: `<site>_season_starts` {season: episode}

    @property
    def yt_target(self) -> str:
        """What the worker's `flat` reads: the playlist URL, or a yt-dlp search for `<title> season <n>` (a per-page
        show: `<title>` only, the titles name their season)."""
        if self.playlist_url or not self.search:
            return self.playlist_url
        return f"ytsearch{YT_SEARCH_N}:{self.search}" + ("" if self.per_page else f" season {self.season}")


@dataclass
class Settings:
    staging_dir: str
    sonarr_url: str
    min_minutes: float
    max_minutes: float
    height: int
    allow_fallback: bool
    subtitles: bool
    cookies_file: str
    mirror_priority: tuple = ("ok.ru", "dailymotion", "rumble")
    min_1080_rule: str = DEFAULT_RULE   # width_or_height | strict_height
    accept_ambiguous_sub_label: bool = False   # use mirrors whose label does not say English ("All Sub ...")
    request_delay: float = 1.5      # seconds between site page requests (floor 1.5)
    max_page_requests: int = 40     # site page requests per source per run ([settings.ini] request_budget)
    sources: list = field(default_factory=list)
    probe_cache_days: float = 7.0   # v7.16: [settings.ini] probe_cache_days (read only) - TTL of a cached good probe
    max_parallel_sources: int = 4   # v7.16: [settings.ini] max_parallel_sources (read only); 1 = the old serial scan
    site_max_minutes: float = 70.0  # v7.18: [settings.ini] site_max_minutes - duration ceiling for site posts (YouTube: max_minutes)
    subs_preference: str = "any"    # v7.19: [settings.ini] subs_preference - any|prefer-soft|prefer-hard|soft-only|hard-only
    max_parallel_downloads: int = 2  # v7.20: [settings.ini] max_parallel_downloads, 1..5 (clamped); 1 = the old serial queue
    source_budgets: dict = field(default_factory=dict)   # v7.22: {kind: pages} from [network] <kind>_request_budget
    vpn: str = "gluetun"            # v7.23: [network] vpn - gluetun | external | none (missing = gluetun, the old behaviour)
    vpn_container: str = ""         # v7.23: [network] vpn_container - the container whose network `external` joins
    flaresolverr: str = "auto"      # v7.23: [network] flaresolverr - off | auto | always | http(s) URL (missing = auto)
    vpn_set: bool = False           # v7.23: True when settings.ini has a `vpn` key (setup_env.py asks when it has not)

    def budget(self, kind: str) -> int:
        """Episode-page request budget of one site source: its own `<kind>_request_budget`, else request_budget."""
        return self.source_budgets.get(kind) or self.max_page_requests


DEFAULT_REQUEST_BUDGET = 40
BUDGET_KINDS = ("donghuastream",)       # v7.22: sources with their own `<kind>_request_budget` key
DEFAULT_PARALLEL_DOWNLOADS, MIN_PARALLEL_DOWNLOADS, MAX_PARALLEL_DOWNLOADS = 2, 1, 5
log = logging.getLogger("donghua.settings")


def parse_parallel_downloads(raw, say=None) -> int:
    """v7.20: [settings.ini] max_parallel_downloads -> int clamped to 1..5. Empty / missing -> 2; text that is not a whole
    number -> 2 plus one log line; a number out of range is clamped (0 -> 1, 9 -> 5)."""
    v = str(raw if raw is not None else "").strip()
    if not v:
        return DEFAULT_PARALLEL_DOWNLOADS
    try:
        n = int(v)
    except ValueError:
        (say or log.warning)(f"max_parallel_downloads {raw!r} is not a whole number; using {DEFAULT_PARALLEL_DOWNLOADS}")
        return DEFAULT_PARALLEL_DOWNLOADS
    return max(MIN_PARALLEL_DOWNLOADS, min(MAX_PARALLEL_DOWNLOADS, n))


def _split(v: str) -> tuple:
    return tuple(x.strip().lower() for x in v.replace(";", ",").split(",") if x.strip())


def parse_offset(raw, default: int, what: str) -> int:
    """One integer offset (settings.ini `<kind>_episode_offset` / `<kind>_season_offset`, CLI --add-source @N).
    Empty/missing -> default. Raises ValueError naming `what`."""
    raw = "" if raw is None else str(raw).strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        raise ValueError(f"{what} must be an integer, got {raw!r}") from None


def source_offsets(c, kind: str, sec: str, season_offset: int, episode_offset: int) -> tuple:
    """Per-source offsets of one section: `<kind>_season_offset` / `<kind>_episode_offset` override the section's
    season_offset / episode_offset for that source only (e.g. lmanime numbers Jade Dynasty absolutely:
    lmanime_episode_offset = -68 -> episode 94 = S03E26). -> (season_offset, episode_offset)."""
    return (parse_offset(c.get(f"{kind}_season_offset"), season_offset, f"[{sec}] {kind}_season_offset"),
            parse_offset(c.get(f"{kind}_episode_offset"), episode_offset, f"[{sec}] {kind}_episode_offset"))


def merge_discovered(cp: configparser.ConfigParser, path: str) -> None:
    """Fold the [source:*] sections of the discovered file into cp. settings.ini always wins: an existing
    section only gains keys it does not have; [general] and other sections of the discovered file are ignored."""
    if not path or not os.path.isfile(path):
        return
    dp = configparser.ConfigParser(interpolation=None)
    with open(path, encoding="utf-8") as f:
        dp.read_file(f)
    for sec in dp.sections():
        if not sec.startswith("source:"):
            continue
        if not cp.has_section(sec):
            cp.add_section(sec)
        for k, v in dp[sec].items():
            if k not in cp[sec]:
                cp[sec][k] = v


SECTION_OF = {        # v7.21: where each key lives in settings.ini; the old [general] spot is always read as a fallback
    "staging_dir": "general", "sonarr_url": "general", "cookies_file": "general",
    "height": "quality", "min_1080_rule": "quality", "allow_lower_quality_fallback": "quality",
    "min_minutes": "quality", "max_minutes": "quality", "site_max_minutes": "quality",
    "download_subtitles": "subtitles", "subs_preference": "subtitles", "accept_ambiguous_sub_label": "subtitles",
    "mirror_priority": "mirrors",
    "request_delay": "network", "request_budget": "network", "max_page_requests": "network",
    "max_parallel_sources": "network", "max_parallel_downloads": "network", "probe_cache_days": "network",
    "donghuastream_request_budget": "network",
    "vpn": "network", "vpn_container": "network", "flaresolverr": "network",     # v7.23
}
_GETTERS = {"str": "get", "int": "getint", "float": "getfloat", "bool": "getboolean"}


def read_key(cp, key: str, kind: str, default):
    """v7.21: one settings.ini value: its new section first, then [general] (the old layout), else `default`.
    kind: str | int | float | bool. A bad value raises ValueError naming `[section] key`."""
    sec = next((n for n in (SECTION_OF[key], "general") if cp.has_option(n, key)), None)
    if sec is None:
        return default
    try:
        return getattr(cp[sec], _GETTERS[kind])(key)
    except ValueError as exc:
        raise ValueError(f"[{sec}] {key}: {exc}") from None


def load(path: str, discovered: str | None = None) -> Settings:
    """discovered: path of the "Find show" file (default: shows_discovered.ini next to settings.ini, if present).
    v7.21: keys are read from their own section ([quality], [subtitles], [mirrors], [network]) with a fallback to
    [general], so a file in the old one-section layout loads to the same Settings. End-of-line `; comments` after a
    value are ignored (a `;` counts only after a space)."""
    cp = configparser.ConfigParser(interpolation=None, inline_comment_prefixes=(";",))
    with open(path, encoding="utf-8") as f:
        cp.read_file(f)
    base = os.path.dirname(os.path.abspath(path))
    merge_discovered(cp, discovered if discovered is not None else os.path.join(base, DISCOVERED_NAME))
    cookies = read_key(cp, "cookies_file", "str", "").strip()
    if cookies and not os.path.isabs(cookies):
        cookies = os.path.join(base, cookies)
    s = Settings(
        staging_dir=read_key(cp, "staging_dir", "str", "").strip() or "staging",   # run.py: DONGHUA_STAGING_DIR in .env wins
        sonarr_url=read_key(cp, "sonarr_url", "str", "").strip(),                  # run.py: SONARR_URL in .env wins
        min_minutes=read_key(cp, "min_minutes", "float", 8),
        max_minutes=read_key(cp, "max_minutes", "float", 35),
        site_max_minutes=read_key(cp, "site_max_minutes", "float", 70),
        height=read_key(cp, "height", "int", 1080),
        allow_fallback=read_key(cp, "allow_lower_quality_fallback", "bool", False),
        subtitles=read_key(cp, "download_subtitles", "bool", True),
        cookies_file=cookies,
        mirror_priority=_split(read_key(cp, "mirror_priority", "str", "ok.ru, dailymotion, rumble")) or ("ok.ru", "dailymotion", "rumble"),
        min_1080_rule=read_key(cp, "min_1080_rule", "str", DEFAULT_RULE).strip().lower(),
        accept_ambiguous_sub_label=read_key(cp, "accept_ambiguous_sub_label", "bool", False),
        request_delay=max(1.5, read_key(cp, "request_delay", "float", 1.5)),
        # request_budget (v7.3); the older key max_page_requests is still read when it is absent
        max_page_requests=read_key(cp, "request_budget", "int", read_key(cp, "max_page_requests", "int", DEFAULT_REQUEST_BUDGET)),
        probe_cache_days=max(0.0, read_key(cp, "probe_cache_days", "float", 7.0)),
        max_parallel_sources=max(1, read_key(cp, "max_parallel_sources", "int", 4)),
        subs_preference=subspref.normalize(read_key(cp, "subs_preference", "str", "")),     # invalid -> any + a log line
        max_parallel_downloads=parse_parallel_downloads(read_key(cp, "max_parallel_downloads", "str", "")),   # v7.20
    )
    s.vpn_container = read_key(cp, "vpn_container", "str", "").strip()          # v7.23: bad values log + fall back
    s.vpn = netsettings.parse_vpn(read_key(cp, "vpn", "str", ""), s.vpn_container)
    s.vpn_set = any(cp.has_option(n, "vpn") for n in (SECTION_OF["vpn"], "general"))
    s.flaresolverr = netsettings.parse_flaresolverr(read_key(cp, "flaresolverr", "str", ""))
    if s.min_1080_rule not in RULES:
        raise ValueError(f"min_1080_rule must be one of {RULES}, got {s.min_1080_rule!r}")
    for kind in BUDGET_KINDS:           # v7.22: empty / missing = the shared request_budget
        key = f"{kind}_request_budget"
        raw = read_key(cp, key, "str", "").strip()
        if raw:
            n = parse_offset(raw, 0, f"[network] {key}")
            if n < 1:
                raise ValueError(f"[network] {key} must be a whole number of 1 or more, got {raw!r}")
            s.source_budgets[kind] = n
    for sec in cp.sections():
        if not sec.startswith("source:"):
            continue
        c = cp[sec]
        # `source = animexin, animekhor, youtube` = try these in order per episode (first passing mirror wins).
        # A legacy section without `source` that only has playlist_url stays youtube; otherwise animekhor.
        # Default (no `source =`): animexin, animekhor, lmanime, animekill, donghuastream, youtube, limited to the sources whose
        # URL is configured (a `youtube_search` spec counts like a youtube URL).
        raw = c.get("source") or ", ".join(
            [k for k, on in (("animexin", "animexin_url" in c),
                             ("animekhor", "animekhor_url" in c or "series_url" in c),
                             ("lmanime", "lmanime_url" in c),
                             ("animekill", "animekill_url" in c),
                             ("donghuastream", "donghuastream_url" in c),
                             ("youtube", "youtube_url" in c or "playlist_url" in c or "youtube_search" in c)) if on]
            or ["animekhor"])
        kinds = _split(raw)
        if not kinds or any(k not in KINDS for k in kinds) or len(set(kinds)) != len(kinds):
            raise ValueError(f"[{sec}] source must be a list of {KINDS}, got {raw!r}")
        if is_per_page(c):
            s.sources += per_page_sources(c, sec, kinds)
            continue
        for n, kind in enumerate(kinds):
            search = ""
            if kind == "youtube":
                url = c.get("youtube_url", "") or c.get("playlist_url", "")
                search = "" if url else " ".join(c.get("youtube_search", "").split())
            elif kind == "animekhor":
                url = c.get("animekhor_url", "") or c.get("series_url", "")
            else:
                url = c.get(f"{kind}_url", "")
            if not url and not search:
                raise ValueError(f"[{sec}] source '{kind}' needs {kind}_url"
                                 + (" (or playlist_url / youtube_search)" if kind == "youtube" else " (or series_url)" if kind == "animekhor" else ""))
            s_off, e_off = source_offsets(c, kind, sec, c.getint("season_offset", 0), c.getint("episode_offset", 0))
            s.sources.append(Source(
                name=sec.split(":", 1)[1], playlist_url=url, series=c["series"],
                season=c.getint("default_season", 1), season_offset=s_off,
                episode_offset=e_off, kind=kind, order=n,
                mirrors=_split(c.get("mirrors", "")), search=search,
                tmdb_id=parse_offset(c.get("tmdb_id"), 0, f"[{sec}] tmdb_id")))
    return s


_PAGE_KEY = re.compile(r"^(" + "|".join(SITE_KINDS) + r")_(?:season|url)(?:_(\d+))?$")


def is_per_page(c) -> bool:
    """A section with any `<site>_season` / `<site>_season_<n>` key is the per-page form (one section per show)."""
    return any((m := _PAGE_KEY.match(k)) and "_season" in k for k in c)


def per_page_sources(c, sec: str, kinds) -> list:
    """The Sources of a per-page section: one per ticked page. Page 1 of a site uses the plain keys
    (`<site>_url`, `<site>_season`, `<site>_episode_offset`); page n >= 2 the `_<n>` keys. A page without a season
    key gets the season detected from its URL. No default_season / season_offset: each page has its own season."""
    from . import seasons
    out = []
    name, series = sec.split(":", 1)[1], c["series"]
    tmdb_id = parse_offset(c.get("tmdb_id"), 0, f"[{sec}] tmdb_id")
    mirrors = _split(c.get("mirrors", ""))
    base_off = parse_offset(c.get("episode_offset"), 0, f"[{sec}] episode_offset")
    for order, kind in enumerate(kinds):
        if kind == "youtube":
            url = c.get("youtube_url", "") or c.get("playlist_url", "")
            search = "" if url else " ".join(c.get("youtube_search", "").split())
            if not url and not search:
                raise ValueError(f"[{sec}] source 'youtube' needs youtube_url (or playlist_url / youtube_search)")
            out.append(Source(name=name, playlist_url=url, series=series, kind=kind, order=order, mirrors=mirrors,
                              search=search, tmdb_id=tmdb_id, per_page=True))
            continue
        pages = sorted({int(m.group(2)) for k in c if (m := _PAGE_KEY.match(k)) and m.group(1) == kind and m.group(2)})
        for page in [1] + [p for p in pages if p >= 2]:
            sfx = "" if page == 1 else f"_{page}"
            url = c.get(f"{kind}_url{sfx}", "") or (c.get("series_url", "") if kind == "animekhor" and page == 1 else "")
            if not url:
                if page == 1:
                    raise ValueError(f"[{sec}] source '{kind}' needs {kind}_url")
                continue
            raw = c.get(f"{kind}_season{sfx}")
            try:
                sea = seasons.parse_page_season(raw) if raw not in (None, "") else seasons.detect_page_season("", url)
            except ValueError as exc:
                raise ValueError(f"[{sec}] {kind}_season{sfx} {exc}") from None
            off = parse_offset(c.get(f"{kind}_episode_offset{sfx}"), base_off, f"[{sec}] {kind}_episode_offset{sfx}")
            key = f"{kind}_season_starts{sfx}"
            starts = seasons.parse_season_starts(c.get(key), lambda m, k=key: log.warning("[%s] %s: %s", sec, k, m))
            out.append(Source(name=name, playlist_url=url, series=series, season=sea if isinstance(sea, int) and sea else 1,
                              episode_offset=off, kind=kind, order=order, mirrors=mirrors, tmdb_id=tmdb_id,
                              per_page=True, page_season=sea, page=page, season_starts=starts))
    return out


NO_SHOWS_MESSAGE = "No shows configured - use Find show or add a [source:...] block to settings.ini."


def add_sources(s: Settings, section: str, specs) -> list:
    """CLI --add-source KIND=URL[@EPISODE_OFFSET]: in-memory extra site sources for ONE existing section
    (settings.ini is never written). Appended after that section's configured kinds (= last in try order) and
    sharing its series/season/season_offset; the optional offset is this source's own episode_offset (e.g. a site
    that numbers a show absolutely: lmanime Jade Dynasty 94 = S03E26 -> @-68). -> the new Sources."""
    if not specs:
        return []
    base = [x for x in s.sources if x.name == (section or "").strip()]
    if not base:
        raise ValueError("--add-source needs --source <one [source:<name>] section> to attach to")
    added = []
    for spec in specs:
        kind, sep, rest = (spec or "").partition("=")
        kind, rest = kind.strip().lower(), rest.strip()
        url, _, off = rest.partition("@") if "@" in rest.rsplit("/", 1)[-1] else (rest, "", "")
        if not sep or kind not in SITE_KINDS or not url.startswith(("https://", "http://")):
            raise ValueError(f"--add-source must be KIND=URL[@EPISODE_OFFSET] with KIND in {SITE_KINDS}, got {spec!r}")
        if any(x.kind == kind for x in base + added):
            raise ValueError(f"--add-source: [source:{base[0].name}] already has a {kind} source")
        b = base[0]
        offset = parse_offset(off, b.episode_offset, "--add-source: episode offset")
        src = Source(name=b.name, playlist_url=url, series=b.series, season=b.season, season_offset=b.season_offset,
                     episode_offset=offset, kind=kind, order=max(x.order for x in base + added) + 1, mirrors=b.mirrors)
        if b.per_page:                        # a per-page show: the new page's season comes from its URL
            from .seasons import detect_page_season
            src.per_page, src.page_season, src.tmdb_id = True, detect_page_season("", url), b.tmdb_id
        added.append(src)
    last = max(i for i, x in enumerate(s.sources) if x.name == base[0].name)
    s.sources[last + 1:last + 1] = added
    return added


SUBS_COMMENT = "; any | prefer-soft | prefer-hard | soft-only | hard-only"
PARALLEL_COMMENT = "; 1-5, 1 = one at a time"
_KEY_LINE = re.compile(r"\s*[^\s;#\[=:][^=:]*[=:]")


def _span(lines, name):
    """(header index, index after the section's last line) of `[name]`, or None."""
    start = next((i for i, ln in enumerate(lines) if ln.strip() == f"[{name}]"), None)
    if start is None:
        return None
    return start, next((i for i in range(start + 1, len(lines)) if re.match(r"\s*\[", lines[i])), len(lines))


def save_key(path: str, section: str, key: str, value: str, comment: str = "", anchors: tuple = (),
             old_sections: tuple = ("general",)) -> None:
    """v7.21: the one-line settings.ini writer for the values the GUI remembers (subs_preference,
    max_parallel_downloads). Sets `key = value`:
    - the key already exists in `section`, else in one of `old_sections` (the old one-section layout): its line is
      updated in place (an end-of-line comment on it is kept), so a key is never duplicated;
    - otherwise a new `key = value ; comment` line goes right after the first of `anchors` found in `section`, else
      after the section's last key line, else right under its header; a missing `[section]` is created (before the
      first [source:...] section, else at the end). No comment block is ever written.
    Every other line and the line endings stay byte for byte; atomic replace."""
    with open(path, encoding="utf-8", newline="") as f:
        text = f.read()
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)

    def find(span, name):
        pat = re.compile(rf"\s*{re.escape(name)}\s*[=:]", re.I)
        return next((i for i in range(span[0] + 1, span[1]) if pat.match(lines[i])), None)
    done = False
    for name in dict.fromkeys((section,) + tuple(old_sections)):
        span = _span(lines, name)
        hit = None if span is None else find(span, key)
        if hit is not None:
            eol = lines[hit][len(lines[hit].rstrip("\r\n")):] or nl
            rest = re.split(r"[=:]", lines[hit].rstrip("\r\n"), maxsplit=1)[1]
            note = re.search(r"(^|\s);.*$", rest)
            lines[hit] = f"{key} = {value}" + (f" {note.group(0).strip()}" if note else "") + eol
            done = True
            break
    if not done:
        new = f"{key} = {value}" + (f" {comment}" if comment else "") + nl
        span = _span(lines, section)
        if span is None:
            at = next((i for i, ln in enumerate(lines) if re.match(r"\s*\[source:", ln)), len(lines))
            if at and not lines[at - 1].endswith(("\n", "\r")):
                lines[at - 1] += nl
            block = ([nl] if at and lines[at - 1].strip() else []) + [f"[{section}]{nl}", new] \
                + ([nl] if at < len(lines) else [])
            lines[at:at] = block
        else:
            anchor = next((i for i in (find(span, a) for a in anchors) if i is not None), None)
            if anchor is None:
                anchor = max((i for i in range(span[0] + 1, span[1]) if _KEY_LINE.match(lines[i])), default=span[0])
            if not lines[anchor].endswith(("\n", "\r")):
                lines[anchor] += nl
            lines[anchor + 1:anchor + 1] = [new]
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        f.write("".join(lines))
    os.replace(tmp, path)


def save_general_key(path: str, key: str, value: str, comment: str, anchors: tuple = (), section: str = "general") -> None:
    """Kept name (v7.19/v7.20 callers): save_key into `section` (default [general]); see save_key."""
    save_key(path, section, key, value, comment, anchors)


def save_subs_preference(path: str, mode: str) -> None:
    """Remember the GUI's subtitle preference as `subs_preference = <mode>` in [subtitles] (or in place where an
    old-layout file has it in [general]). A new key goes right after `download_subtitles`. See save_key."""
    if mode not in subspref.MODES:
        raise ValueError(f"subs_preference must be one of {subspref.MODES}, got {mode!r}")
    save_key(path, "subtitles", "subs_preference", mode, SUBS_COMMENT, ("download_subtitles",))


def save_parallel_downloads(path: str, n) -> int:
    """Remember the GUI spin box as `max_parallel_downloads = <1..5>` in [network] (clamped; in place where an
    old-layout file has it in [general]; a new key goes right after `max_parallel_sources`). -> the value written."""
    try:
        n = int(n)
    except (TypeError, ValueError):
        raise ValueError(f"max_parallel_downloads must be a whole number, got {n!r}") from None
    n = max(MIN_PARALLEL_DOWNLOADS, min(MAX_PARALLEL_DOWNLOADS, n))
    save_key(path, "network", "max_parallel_downloads", str(n), PARALLEL_COMMENT, ("max_parallel_sources",))
    return n
