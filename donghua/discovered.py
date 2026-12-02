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
              tmdb_id: int | None = None) -> str:
    """picks: {"animexin": series_url, "animekhor": series_url, "lmanime": ..., "animekill": ..., "donghuastream": ...,
    "youtube": True}.
    offsets: optional {kind: episode_offset} for picked sources -> `<kind>_episode_offset` (same key settings.ini
    takes). tmdb_id (v7.7): saved as `tmdb_id` (title is then the TMDB series name). Writes `source =` in the default
    try order, YouTube always last. Writes/updates one section,
    keeps every other section of the file. -> section name. Raises ValueError on an empty or invalid pick."""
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
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(HEADER)
        cp.write(f)
    os.replace(tmp, path)
    return sec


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
    "offsets": {kind: int}} ({} if none). "season" is the section's default_season (1 when unreadable)."""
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
    return {"section": sec, "season": sea, "urls": urls, "offsets": offsets}


def forget(path: str, section: str) -> bool:
    """Remove one remembered section from the file (other sections stay). -> True when it existed."""
    cp = _read(path)
    if not section.startswith("source:") or not cp.has_section(section):
        return False
    cp.remove_section(section)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(HEADER)
        cp.write(f)
    os.replace(tmp, path)
    return True
