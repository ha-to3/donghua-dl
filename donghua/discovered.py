"""shows_discovered.ini: the "Find show" picks of the GUI.

settings.ini is never rewritten. The picks go to a separate file in the project root that settings.load() merges
under settings.ini (any section/key present in settings.ini wins). A YouTube pick without a playlist is stored as
a search spec (`youtube_search = <title>` + the section's default_season), never as a fake playlist URL.
"""
from __future__ import annotations

import configparser
import os
from urllib.parse import urlparse

from .parser import classify, matches_show, name_key

SITE_HOSTS = {"animexin": "animexin.dev", "animekhor": "animekhor.org", "lmanime": "lmanime.com",
              "animekill": "animekill.com", "donghuastream": "donghuastream.org"}
HEADER = ("# Written by the Donghua DL GUI (Find show): REMEMBERED picks (URLs + offsets), never a scan list.\n"
          "# Nothing in here is scanned unless you select it (Recent list). settings.ini wins over anything in here:\n"
          "# a [source:*] section or key that also exists in settings.ini is ignored. Safe to edit or delete.\n")


def section_name(title: str, season: int) -> str:
    slug = name_key(title).replace(" ", "-") or "show"
    return f"source:{slug}-s{int(season)}"


def valid_site_url(kind: str, url: str) -> bool:
    """A picked series page must be an https/http URL on that site's own host (page content is data)."""
    u = urlparse(url or "")
    return (u.scheme in ("http", "https") and (u.hostname or "").lower() == SITE_HOSTS.get(kind)
            and "blackhole" not in url.lower())


def parse_offsets(text: str) -> dict:
    """Find show "episode offsets" field: 'lmanime=-68, animekill=0' -> {"lmanime": -68, "animekill": 0}.
    Empty -> {}. Raises ValueError on an unknown source or a non-integer."""
    from .settings import KINDS, parse_offset
    out = {}
    for part in (text or "").replace(";", ",").split(","):
        if not part.strip():
            continue
        kind, sep, val = part.partition("=")
        kind = kind.strip().lower()
        if not sep or kind not in KINDS:
            raise ValueError(f"episode offsets must look like 'lmanime=-68' with a source of {KINDS}, got {part.strip()!r}")
        out[kind] = parse_offset(val, 0, f"{kind} episode offset") if val.strip() else 0
    return out


def save_pick(path: str, title: str, season: int, picks: dict, offsets: dict | None = None,
              tmdb_id: int | None = None, pages: list | None = None) -> str:
    """picks: {"animexin": series_url, "animekhor": series_url, "lmanime": ..., "animekill": ..., "donghuastream": ...,
    "youtube": True}.
    offsets: optional {kind: episode_offset} for picked sources -> `<kind>_episode_offset` (same key settings.ini
    takes). tmdb_id (v7.7): saved as `tmdb_id` (title is then the TMDB series name). Writes `source =` in the default
    try order, YouTube always last. Writes/updates one section,
    keeps every other section of the file. -> section name. Raises ValueError on an empty or invalid pick.
    pages (per-page seasons, Find show): [{"kind", "url", "season": int | "absolute", "offset": int | None}] ->
    the per-page form, see save_pages; `season` is then not used."""
    title = " ".join((title or "").split())
    if not title:
        raise ValueError("empty show title")
    if not picks:
        raise ValueError("nothing picked")
    for kind, off in (offsets or {}).items():
        if kind not in picks:
            raise ValueError(f"episode offset for {kind}, but {kind} is not picked")
        if not isinstance(off, int) or isinstance(off, bool):
            raise ValueError(f"{kind} episode offset must be an integer, got {off!r}")
    if pages is not None:
        return save_pages(path, title, picks, pages, offsets, tmdb_id)
    cp = configparser.ConfigParser(interpolation=None)
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as f:
            cp.read_file(f)
    sec = section_name(title, season)
    if not cp.has_section(sec):
        cp.add_section(sec)
    c = cp[sec]
    c["series"] = title
    c["default_season"] = str(int(season))
    for kind, val in picks.items():
        if kind in SITE_HOSTS:
            if not valid_site_url(kind, val):
                raise ValueError(f"{kind}: not a {SITE_HOSTS[kind]} URL: {val!r}")
            c[f"{kind}_url"] = val
        elif kind == "youtube":
            c["youtube_search"] = title
        else:
            raise ValueError(f"unknown source {kind!r}")
    for kind, off in (offsets or {}).items():
        c[f"{kind}_episode_offset"] = str(off)
    if tmdb_id:
        c["tmdb_id"] = str(int(tmdb_id))
    # explicit try order, YouTube always last (every source this section has a URL / search for, picked now or before)
    have = [k for k in SITE_HOSTS if f"{k}_url" in c] + (["youtube"] if "youtube_search" in c else [])
    if have:
        c["source"] = ", ".join(have)
    _write(path, cp)
    return sec


def _write(path: str, cp) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(HEADER)
        cp.write(f)
    os.replace(tmp, path)


# ---- per-page seasons: one section per show, every season its ticked pages reach --------------------------------
def _page_keys(kind: str, page: int) -> tuple:
    sfx = "" if page == 1 else f"_{page}"
    return f"{kind}_url{sfx}", f"{kind}_season{sfx}", f"{kind}_episode_offset{sfx}"


def _starts_key(kind: str, page: int) -> str:
    return f"{kind}_season_starts" + ("" if page == 1 else f"_{page}")


def is_per_page(c) -> bool:
    from .settings import is_per_page as _is
    return _is(c)


def save_pages(path: str, title: str, picks: dict, pages: list, offsets: dict | None = None,
               tmdb_id: int | None = None) -> str:
    """The per-page form of a Find show pick (see save_pick). One section per show: the show's remembered section
    (per-page, or the ONE old `-sN` section of this show, which is then rewritten in the per-page form = migration),
    else a new `source:<slug>` section. Per ticked page: `<site>_url`, `<site>_season` (N / 0 / absolute),
    `<site>_episode_offset`, an absolute page's "starts" {season: episode} as `<site>_season_starts` (seasons.check_starts:
    invalid -> ValueError); a 2nd/3rd page of a site uses the `_2` / `_3` keys. A page without its own offset takes
    `offsets[kind]`. A remembered site that was not searched now keeps its URL and offset (an old section's page
    gets its old default_season). No default_season is written. -> section name."""
    from . import seasons
    from .settings import parse_offset
    by_kind: dict = {}
    for p in pages:
        kind, url = p.get("kind"), p.get("url")
        if kind not in SITE_HOSTS:
            raise ValueError(f"unknown site {kind!r}")
        if not valid_site_url(kind, url):
            raise ValueError(f"{kind}: not a {SITE_HOSTS[kind]} URL: {url!r}")
        sea = seasons.parse_page_season(p.get("season"))
        off = p.get("offset")
        if off is not None and (not isinstance(off, int) or isinstance(off, bool)):
            raise ValueError(f"{kind} episode offset must be an integer, got {off!r}")
        try:
            starts = seasons.check_starts(p.get("starts")) if sea == seasons.ABSOLUTE else {}
        except ValueError as exc:
            raise ValueError(f"{kind} season starts: {exc}") from None
        by_kind.setdefault(kind, []).append((url, sea, off, starts))
    for kind in picks:
        if kind != "youtube" and kind not in SITE_HOSTS:
            raise ValueError(f"unknown source {kind!r}")
    cp = _read(path)
    sec = _show_section(cp, tmdb_id, title) or "source:" + (name_key(title).replace(" ", "-") or "show")
    if not cp.has_section(sec):
        cp.add_section(sec)
    c = cp[sec]
    if not is_per_page(c):                     # migration of an old section: its other sites keep their season
        try:
            old = int(c.get("default_season", "1") or 1)
        except ValueError:
            old = 1
        for kind in SITE_HOSTS:
            if kind in by_kind or not (c.get(f"{kind}_url") or (kind == "animekhor" and c.get("series_url"))):
                continue
            try:
                s_off = parse_offset(c.get(f"{kind}_season_offset"), parse_offset(c.get("season_offset"), 0, ""), "")
            except ValueError:
                s_off = 0
            c[f"{kind}_url"] = c.get(f"{kind}_url") or c.get("series_url")
            c[f"{kind}_season"] = str(max(0, old + s_off))
        for k in [k for k in c if k in ("default_season", "season_offset", "series_url") or k.endswith("_season_offset")]:
            del c[k]
    c["series"] = title
    for kind, plist in by_kind.items():
        for k in [k for k in c if k.startswith(kind + "_") and k != f"{kind}_request_budget"]:
            del c[k]
        for n, (url, sea, off, starts) in enumerate(plist, 1):
            k_url, k_sea, k_off = _page_keys(kind, n)
            c[k_url], c[k_sea] = url, str(sea)
            if off is None and n == 1:
                off = (offsets or {}).get(kind)
            if off is not None:
                c[k_off] = str(off)
            if starts:                         # absolute page: confirmed / typed season starts
                c[_starts_key(kind, n)] = seasons.format_season_starts(starts)
    if "youtube" in picks:
        c["youtube_search"] = title
    if tmdb_id:
        c["tmdb_id"] = str(int(tmdb_id))
    have = [k for k in SITE_HOSTS if f"{k}_url" in c] + (["youtube"] if "youtube_search" in c else [])
    if have:
        c["source"] = ", ".join(have)
    _write(path, cp)
    return sec


def _show_section(cp, tmdb_id, title) -> str:
    """The remembered section of a show for a per-page save: its per-page section, else its ONE old section,
    else '' (two old seasons of a show are never merged)."""
    names = [s for s in cp.sections() if s.startswith("source:")]
    hits = [s for s in names if tmdb_id and cp[s].get("tmdb_id", "").strip() == str(int(tmdb_id))] \
        or [s for s in names if title and name_key(cp[s].get("series", "")) == name_key(title)]
    new = [s for s in hits if is_per_page(cp[s])]
    if new:
        return new[0]
    return hits[0] if len(hits) == 1 else ""


def youtube_candidates(flat, title: str, season: int | None = None, min_min=8, max_min=35) -> list:
    """worker `flat` items of a `ytsearchN:<title>` search -> the hits naming the show, with the
    playlist parser's verdict: [{id, title, url, kind, se}]. Non-matching shows are dropped. Find show passes no
    season (a title without a season number reads as season 1); with a season, videos of another season are kept
    but labeled so the user sees them."""
    out = []
    for i in flat:
        t = i.get("title") or ""
        if not i.get("id") or not matches_show(t, title):
            continue
        p = classify(t, i.get("duration"), min_min, max_min)
        s = p.season if p.season is not None else int(season or 1)
        kind = p.kind if p.kind != "episode" or season is None or s == int(season) else "other season"
        se = f"S{s:02d}E{p.episode:02d}" if p.kind == "episode" and p.episode is not None else "-"
        out.append({"id": i["id"], "title": t, "url": f"https://www.youtube.com/watch?v={i['id']}",
                    "kind": kind, "se": se})
    return out


# ---- v7.10: shows_discovered.ini is a remembered-picks store, never a scan list ----------------------------------
def _read(path: str) -> configparser.ConfigParser:
    cp = configparser.ConfigParser(interpolation=None)
    if path and os.path.isfile(path):
        with open(path, encoding="utf-8") as f:
            cp.read_file(f)
    return cp


def sections(path: str) -> list:
    """Remembered [source:*] section names of the file (the Recent list; forgettable)."""
    return [s for s in _read(path).sections() if s.startswith("source:")]


def find_section(path: str, tmdb_id: int | None, season: int | None, title: str = "") -> str:
    """The remembered section for this pick: same tmdb_id + default_season when the id is known, else the
    title+season section name. '' when nothing was remembered. season=None (Find show no longer asks for one):
    the one section with this tmdb_id, else the one whose series name matches the title ('' when several)."""
    cp = _read(path)
    if season is None:
        by_id = [sec for sec in cp.sections() if sec.startswith("source:") and tmdb_id
                 and cp[sec].get("tmdb_id", "").strip() == str(int(tmdb_id))]
        by_name = [sec for sec in cp.sections() if sec.startswith("source:") and title
                   and name_key(cp[sec].get("series", "")) == name_key(title)]
        hits = by_id or by_name
        new = [sec for sec in hits if is_per_page(cp[sec])]     # per-page seasons: the one section of the show
        if new:
            return new[0]
        return hits[0] if len(hits) == 1 else ""      # two seasons of one show are ambiguous: remember nothing
    if tmdb_id:
        for sec in cp.sections():
            c = cp[sec]
            if sec.startswith("source:") and c.get("tmdb_id", "").strip() == str(int(tmdb_id)) \
                    and c.get("default_season", "").strip() == str(int(season)):
                return sec
    sec = section_name(title, season) if title else ""
    return sec if sec and cp.has_section(sec) else ""


def remembered(path: str, tmdb_id: int | None, season: int | None = None, title: str = "") -> dict:
    """Remembered pick of a show (+season when given) -> {"section", "season", "urls": {kind: url},
    "offsets": {kind: int}, "per_page": bool, "pages": [{"kind", "url", "season", "offset", "page", "starts"}]}
    ({} if none; "starts" = an absolute page's saved `<site>_season_starts`, {} otherwise).
    "season" is the section's default_season (1 when unreadable; 1 for a per-page section). "pages" lists every
    remembered page (per-page form: its saved season; old form: season None = detect it from the page)."""
    from .seasons import parse_page_season, parse_season_starts
    sec = find_section(path, tmdb_id, season, title)
    if not sec:
        return {}
    c = _read(path)[sec]
    urls = {k: c[f"{k}_url"] for k in SITE_HOSTS if c.get(f"{k}_url")}
    offsets = {}
    for k in SITE_HOSTS:
        try:
            if c.get(f"{k}_episode_offset", "").strip():
                offsets[k] = int(c[f"{k}_episode_offset"])
        except ValueError:
            pass
    try:
        sea = int(c.get("default_season", "1"))
    except ValueError:
        sea = 1
    per_page = is_per_page(c)
    pages = []
    for k in SITE_HOSTS:
        n = 1
        while c.get(_page_keys(k, n)[0]):
            k_url, k_sea, k_off = _page_keys(k, n)
            try:
                ps = parse_page_season(c[k_sea]) if per_page and c.get(k_sea, "").strip() else None
            except ValueError:
                ps = None
            try:
                off = int(c[k_off]) if c.get(k_off, "").strip() else None
            except ValueError:
                off = None
            starts = parse_season_starts(c.get(_starts_key(k, n))) if per_page and ps == "absolute" else {}
            pages.append({"kind": k, "url": c[k_url], "season": ps, "offset": off, "page": n, "starts": starts})
            n += 1
            if not per_page:
                break
    return {"section": sec, "season": sea, "urls": urls, "offsets": offsets, "per_page": per_page, "pages": pages}


def forget(path: str, section: str) -> bool:
    """Remove one remembered section from the file (other sections stay). -> True when it existed."""
    cp = _read(path)
    if not section.startswith("source:") or not cp.has_section(section):
        return False
    cp.remove_section(section)
    _write(path, cp)
    return True
