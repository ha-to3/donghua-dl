"""Per-page seasons: which season a ticked site page serves, and how its post numbers map to Sonarr's (season, episode).

Pure functions only (no network, no files). Used by settings.py (loader), discovered.py (Find show save), runcore.py
(run.py, lite/cli.py and the GUI engine share the scan code) and the GUI.

A page is one of:
  N >= 1      a season page ("Season 2"): post N -> (N, number + offset)
  0           a specials page ("Season 2.5 (Spacial)", "Movie", "Prelude"): post -> S00E(number + offset), only where
              Sonarr lists that special
  "absolute"  the whole show with a running episode count: number + offset -> Sonarr's absoluteEpisodeNumber
              (else cumulative episode counts of seasons >= 1, Sonarr's or TMDB's)
"""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass

from .parser import normalize

ABSOLUTE = "absolute"

_CN_DIGITS = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_SPECIAL_RE = re.compile(r"\bseason\s*\d+\s*\.\s*\d|\bspecials?\b|\bspacial\b|\bmovie\b|\bprelude\b|\bova\b", re.I)
_SEASON_RES = (
    re.compile(r"\bseason\s*0*(\d{1,2})(?:st|nd|rd|th)?\b", re.I),     # Season 2, Season 2nd
    re.compile(r"\b0*(\d{1,2})(?:st|nd|rd|th)\s+season\b", re.I),       # 2nd Season
    re.compile(r"\bs0*(\d{1,2})\b", re.I),                              # S2
)
_CN_SEASON_RE = re.compile(r"第\s*(\d{1,2}|[一二三四五六七八九十]{1,3})\s*季")


def _cn_number(text: str) -> int:
    if text.isdigit():
        return int(text)
    if text == "十":
        return 10
    if text.startswith("十"):
        return 10 + _CN_DIGITS.get(text[1:], 0)
    if "十" in text:
        a, _, b = text.partition("十")
        return _CN_DIGITS.get(a, 1) * 10 + _CN_DIGITS.get(b, 0)
    return _CN_DIGITS.get(text, 0)


def _named_season(text: str):
    m = _CN_SEASON_RE.search(text)
    if m and _cn_number(m.group(1)) > 0:
        return _cn_number(m.group(1))
    for rx in _SEASON_RES:
        m = rx.search(text)
        if m and int(m.group(1)) > 0:
            return int(m.group(1))
    return None


def _slug_words(url: str) -> str:
    """'https://x.org/anime/the-demon-hunter-season-2nd/' -> 'the demon hunter season 2nd' (last path part)."""
    path = re.sub(r"^[a-z]+://[^/]+", "", url or "", flags=re.I).strip("/")
    return re.sub(r"[-_]+", " ", path.rsplit("/", 1)[-1])


def detect_page_season(title: str, url: str = ""):
    """Season a site series page serves, from its title (then its URL slug): an int (0 = specials) or ABSOLUTE.
    Specials first (a decimal season, Special / Spacial / Movie / Prelude / OVA), then a named season ('Season 2',
    'S2', '2nd Season', 'Season 2nd', '第2季' / '第二季', slugs 'season-2', 'season-2nd', '-s2'), else ABSOLUTE."""
    t = normalize(title or "")
    if _SPECIAL_RE.search(t):
        return 0
    n = _named_season(t)
    if n is not None:
        return n
    slug = _slug_words(url)
    if _SPECIAL_RE.search(slug):
        return 0
    n = _named_season(slug)
    return n if n is not None else ABSOLUTE


def remembered_page_season(title: str, url: str, default):
    """A remembered page of an OLD section (no saved season): the same detection as a fresh pick; `default` (the old
    default_season) only when neither a title nor a URL slug gives anything to go on."""
    if not normalize(title or "").strip() and not _slug_words(url).strip():
        return default
    return detect_page_season(title, url)


def parse_page_season(raw):
    """Saved `<site>_season` value -> int >= 0 or ABSOLUTE. Raises ValueError on anything else."""
    v = str(raw if raw is not None else "").strip().lower()
    if v == ABSOLUTE:
        return ABSOLUTE
    if v.isdigit():
        return int(v)
    raise ValueError(f"must be 'absolute' or a season number (0 = specials), got {raw!r}")


def season_text(season) -> str:
    """Display / label text: 'absolute', 'Specials', 'Season 2'."""
    if season == ABSOLUTE:
        return "absolute"
    return "Specials" if season == 0 else f"Season {season}"


def page_label(kind: str, season) -> str:
    """'animekhor (Season 2)', 'animexin (absolute)', 'lmanime (Specials)'."""
    return f"{kind} ({season_text(season)})"


# ---- absolute numbers -> (season, episode) ----------------------------------------------------------------------
def _rows(rows):
    for r in rows or ():
        if isinstance(r, dict) and isinstance(r.get("seasonNumber"), int) and isinstance(r.get("episodeNumber"), int):
            yield r


def absolute_map(sonarr_rows) -> dict:
    """{absolute number: (season, episode)} from Sonarr's episode list. When the regular episodes (season >= 1) carry
    absoluteEpisodeNumber (whatever the seriesType), it is used as is - an absolute number on a season-0 episode
    maps to S00Exx. Otherwise the running count of the episodes of seasons >= 1 (season 0 excluded)."""
    rows = list(_rows(sonarr_rows))
    if any(r["seasonNumber"] >= 1 and isinstance(r.get("absoluteEpisodeNumber"), int) for r in rows):
        return {r["absoluteEpisodeNumber"]: (r["seasonNumber"], r["episodeNumber"]) for r in rows
                if isinstance(r.get("absoluteEpisodeNumber"), int) and r["absoluteEpisodeNumber"] > 0}
    regular = sorted({(r["seasonNumber"], r["episodeNumber"]) for r in rows if r["seasonNumber"] >= 1})
    return {n: se for n, se in enumerate(regular, 1)}


def tmdb_absolute_map(series) -> dict:
    """Fallback without Sonarr: cumulative TMDB episode counts of seasons >= 1 (tmdb.Series)."""
    out, n = {}, 0
    for s in sorted((x for x in getattr(series, "seasons", ()) or () if x.number >= 1), key=lambda x: x.number):
        for e in range(1, int(s.episodes or 0) + 1):
            n += 1
            out[n] = (s.number, e)
    return out


def season_counts(sonarr_rows) -> dict:
    """{season: (episodes with a file, episodes)} from Sonarr's episode list (the tree's season headers)."""
    out: dict = {}
    for r in _rows(sonarr_rows):
        have, total = out.get(r["seasonNumber"], (0, 0))
        out[r["seasonNumber"]] = (have + bool(r.get("hasFile")), total + 1)
    return out


# ---- season starts of an absolute page (`<site>_season_starts = 2:27, 3:63`) ----------------------------------------
def check_starts(starts) -> dict:
    """{season: first absolute episode} -> the same dict sorted. Raises ValueError unless every season is >= 2, every
    start >= 2 (Season 1 starts at 1) and the starts rise strictly with the seasons."""
    out, last = {}, (1, 1)
    for s, e in sorted((starts or {}).items()):
        if not all(isinstance(x, int) and not isinstance(x, bool) for x in (s, e)):
            raise ValueError(f"season starts must be whole numbers, got {s!r}:{e!r}")
        if s < 2:
            raise ValueError(f"Season {s} needs no start (Season 1 starts at episode 1)")
        if e <= last[1]:
            raise ValueError(f"Season {s} starts at episode {e}, not after Season {last[0]} (episode {last[1]})")
        out[s], last = e, (s, e)
    return out


def parse_season_starts(raw, warn=None) -> dict:
    """Saved `<site>_season_starts` ('2:27, 3:63') -> {2: 27, 3: 63}. An invalid entry (not `season:episode`, season
    < 2, seasons not ascending, starts not strictly ascending) is ignored with one warn() line each; never raises."""
    out, last = {}, (1, 1)
    for part in str(raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        s, sep, e = part.partition(":")
        try:
            s, e = int(s.strip()), int(e.strip())
        except ValueError:
            s = None
        if not sep or s is None or s < 2 or s <= last[0] or e <= last[1]:
            if warn:
                warn(f"season start {part!r} ignored (want 'season:episode', seasons >= 2 and both ascending)")
            continue
        out[s], last = e, (s, e)
    return out


def format_season_starts(starts) -> str:
    """{2: 27, 3: 63} -> '2:27, 3:63' (the saved form)."""
    return ", ".join(f"{s}:{e}" for s, e in sorted((starts or {}).items()))


def map_by_starts(starts, n):
    """Absolute n -> (S, n - start(S) + 1) for the highest S with start(S) <= n (Season 1 starts at 1); None below 1."""
    if n is None or n < 1:
        return None
    full = {1: 1, **(starts or {})}
    s = max(x for x, st in full.items() if st <= n)
    return s, n - full[s] + 1


# Precedence of an absolute page's mapping (resolve_absolute). Unsaved date matches are suggestions: never passed in.
SOURCE_MANUAL, SOURCE_SONARR_ABS, SOURCE_SONARR_COUNTS, SOURCE_TMDB, SOURCE_DATES = (
    "manual starts", "Sonarr absolute numbers", "Sonarr episode counts", "TMDB episode counts", "post dates")


def resolve_absolute(manual=None, sonarr_rows=None, tmdb_series=None, matched=None) -> tuple:
    """The ONE resolution of an absolute page -> (source, amap, starts), at most one of amap / starts set
    ('', None, None = nothing to map with). Order: manual starts > Sonarr absoluteEpisodeNumber > Sonarr cumulative
    counts > TMDB counts > date-matched starts."""
    if manual:
        return SOURCE_MANUAL, None, dict(manual)
    rows = list(_rows(sonarr_rows))
    amap = absolute_map(rows) if rows else {}
    if amap:
        has_abs = any(r["seasonNumber"] >= 1 and isinstance(r.get("absoluteEpisodeNumber"), int) for r in rows)
        return (SOURCE_SONARR_ABS if has_abs else SOURCE_SONARR_COUNTS), amap, None
    amap = tmdb_absolute_map(tmdb_series) if tmdb_series is not None else {}
    if amap:
        return SOURCE_TMDB, amap, None
    if matched:
        return SOURCE_DATES, None, dict(matched)
    return "", None, None


def unknown_split_warning(kind: str) -> str:
    """The warning of an absolute page with nothing to map by (treated as Season 1 continuous)."""
    return f"{kind}: season split unknown - set 'Season 2 starts at episode' in Find show"


@dataclass
class PageMap:
    """The mapping of ONE ticked page: post number -> (season, episode) or None (maps to nothing).
    offset (`<site>_episode_offset`) is added to the post number BEFORE the mapping. amap: {absolute: (s, e)}
    (absolute pages; None = no episode list). specials: Sonarr's season-0 episode numbers (None = Sonarr unknown).
    starts (absolute pages): {season: first episode} - used instead of amap when not None ({} = Season 1
    continuous). source: what the absolute mapping came from (resolve_absolute). warning: shown as a warning row."""
    kind: str
    season: object
    offset: int = 0
    amap: dict | None = None
    specials: set | None = None
    starts: dict | None = None
    source: str = ""
    warning: str = ""
    api_source: str = ""        # manual starts in use: where `amap` (kept for the cross-check note) came from

    def __call__(self, number):
        if number is None:
            return None
        n = number + self.offset
        if self.season == ABSOLUTE:
            if self.starts is not None:
                return map_by_starts(self.starts, n)
            return (self.amap or {}).get(n)
        if self.season == 0:
            return (0, n) if self.specials and n in self.specials else None
        return (int(self.season), n)

    @property
    def label(self) -> str:
        return page_label(self.kind, self.season)

    @property
    def reason(self) -> str:
        """Why this page can map nothing at all ('' when it can)."""
        if self.season == ABSOLUTE and not self.amap and self.starts is None:
            return "no Sonarr or TMDB episode list"
        if self.season == 0 and self.specials is None:
            return "specials need Sonarr's episode list"
        return ""


def page_note(label: str, posts: int, unmapped: int, rows: int, reason: str = "", sonarr: bool = True) -> tuple:
    """The scan line of one page -> (text, warning). warning=True when the page gives zero rows (not even owned
    ones): 'animekhor (Season 2): 0 of 36 posts map to a Sonarr episode' / 'animexin (absolute): no Sonarr or TMDB
    episode list'. Else the posts that map to nothing ('' when every post maps)."""
    if not rows:
        return f"{label}: " + (reason or f"0 of {posts} posts map to {'a Sonarr episode' if sonarr else 'an episode'}"), True
    if unmapped:
        return f"{label}: {unmapped} of {posts} posts map to nothing in Sonarr" if sonarr \
            else f"{label}: {unmapped} of {posts} posts map to no episode", False
    return "", False


# ---- offset suggestion by post date -----------------------------------------------------------------------------
_DATE_FORMATS = ("%B %d, %Y", "%b %d, %Y", "%Y-%m-%d", "%Y%m%d", "%d %B %Y")


def parse_date(text):
    t = " ".join(str(text or "").split())
    for f in _DATE_FORMATS:
        try:
            return dt.datetime.strptime(t, f).date()
        except ValueError:
            continue
    return None


def suggest_offset_by_date(season_posts, absolute_posts, mapping, current: int = 0, min_pairs: int = 3,
                           share: float = 0.8):
    """season_posts: [(date, season, episode)] of season-named pages (episode = its own number + offset);
    absolute_posts: [(date, raw post number)] of one absolute page; mapping: {absolute: (season, episode)}.
    Posts are paired by date (same day or +-1 day). For each absolute post, the shifts that would make it land on a
    paired season post are its candidates. When at least `min_pairs` posts agree on one shift (>= `share` of the
    paired posts) and it differs from `current`: -> (suggested <site>_episode_offset, agreeing, paired); else None.
    Never applied by itself: the caller logs it / shows it next to the offset field."""
    inverse = {se: n for n, se in (mapping or {}).items()}
    by_day: dict = {}
    for d, s, e in season_posts:
        day = parse_date(d) if not isinstance(d, dt.date) else d
        if day is not None and (s, e) in inverse:
            by_day.setdefault(day, set()).add(inverse[(s, e)])
    votes: dict = {}
    paired = 0
    for d, num in absolute_posts:
        day = parse_date(d) if not isinstance(d, dt.date) else d
        if day is None or num is None:
            continue
        cands = set()
        for k in (-1, 0, 1):
            cands |= by_day.get(day + dt.timedelta(days=k), set())
        if not cands:
            continue
        paired += 1
        for shift in {a - num for a in cands}:
            votes[shift] = votes.get(shift, 0) + 1
    if not votes:
        return None
    best, n = max(votes.items(), key=lambda kv: (kv[1], -abs(kv[0] - current)))
    if best == current or n < min_pairs or n < share * paired:
        return None
    return best, n, paired


def suggestion_note(kind: str, hint) -> str:
    """'lmanime: post dates suggest episode offset -16 (12 of 14 match) - not applied; set it in Find show'."""
    off, n, total = hint
    return f"{kind}: post dates suggest episode offset {off} ({n} of {total} match) - not applied; set it in Find show"


# ---- season starts by post date (works without Sonarr and TMDB) ------------------------------------------------
@dataclass
class SeasonStart:
    """Where one season starts on an absolute page, matched by post date. start None = needs a season start."""
    season: int
    start: int | None
    matched: int = 0            # reference posts that agree on `start`
    paired: int = 0             # reference posts with an absolute post within +-1 day
    ref: str = ""               # the reference page: 'animekhor S2'
    reason: str = ""            # needs a start: why

    @property
    def ok(self) -> bool:
        return self.start is not None


def _day(d):
    return d if isinstance(d, dt.date) else parse_date(d)


def _start_votes(abs_by_day, ref_posts) -> tuple:
    """Each reference post (date, e) votes once for every start n - e + 1 of the absolute posts n within +-1 day."""
    votes, paired = {}, 0
    for d, e in ref_posts:
        day = _day(d)
        if day is None or not isinstance(e, int):
            continue
        cands = set()
        for k in (-1, 0, 1):
            cands |= {n - e + 1 for n in abs_by_day.get(day + dt.timedelta(days=k), ())}
        if not cands:
            continue
        paired += 1
        for st in cands:
            votes[st] = votes.get(st, 0) + 1
    return votes, paired


def ref_label(kind: str, season) -> str:
    """'animekhor S2'."""
    return f"{kind} S{season}"


def match_season_starts(abs_posts, ref_pages, min_pairs: int = 3, share: float = 0.8) -> dict:
    """abs_posts: [(date, number)] of ONE absolute page (number = post number + the page's episode offset).
    ref_pages: [(label, season, [(date, episode)])] - the season-named pages of the same show (episode = the page's
    own number + its offset). For every season S >= 2 of a reference page, each reference episode e is paired with
    the absolute posts of the same date (+-1 day) and votes start(S) = n - e + 1. A page gives a start when at least
    `min_pairs` posts agree on it, >= `share` of its paired posts, with no tie (a constant shift is one consistent
    start). Pages of one season that give different starts conflict. Sanity: a start must come after the previous
    season's start + its episode count (the highest episode a reference page lists). -> {season: SeasonStart};
    never guesses: a conflict or too few matches is a SeasonStart with start None and the reason."""
    abs_by_day: dict = {}
    for d, n in abs_posts:
        day = _day(d)
        if day is not None and isinstance(n, int):
            abs_by_day.setdefault(day, set()).add(n)
    by_season: dict = {}
    counts: dict = {}
    for label, s, posts in ref_pages:
        if not isinstance(s, int) or isinstance(s, bool) or s < 1:
            continue
        counts[s] = max([counts.get(s, 0)] + [e for _d, e in posts if isinstance(e, int)])
        if s >= 2:
            by_season.setdefault(s, []).append((label, posts))
    out = {}
    for s in sorted(by_season):
        found, short = [], []
        for label, posts in by_season[s]:
            votes, paired = _start_votes(abs_by_day, posts)
            if not votes:
                short.append(SeasonStart(s, None, 0, 0, label, f"no post of {label} matched by date"))
                continue
            ranked = sorted(votes.items(), key=lambda kv: -kv[1])
            best, n = ranked[0]
            if n < min_pairs:
                short.append(SeasonStart(s, None, n, paired, label,
                                         f"only {n} posts matched by date with {label}, need {min_pairs}"))
            elif (len(ranked) > 1 and ranked[1][1] == n) or n < share * paired:
                short.append(SeasonStart(s, None, n, paired, label,
                                         f"post dates disagree with {label}: {n} of {paired} agree on episode {best}"))
            else:
                found.append(SeasonStart(s, best, n, paired, label))
        if len({r.start for r in found}) == 1:
            out[s] = max(found, key=lambda r: r.matched)
        elif found:
            out[s] = SeasonStart(s, None, 0, 0, ", ".join(r.ref for r in found),
                                 "pages disagree: " + ", ".join(f"{r.ref} says {r.start}" for r in found))
        else:
            out[s] = max(short, key=lambda r: r.matched)
    prev, prev_start = 1, 1                                  # Season 1 starts at 1
    for s in sorted(out):
        r = out[s]
        if not r.ok:
            continue
        end = prev_start + counts.get(prev, 0)
        if r.start <= prev_start or r.start < end:
            out[s] = SeasonStart(s, None, r.matched, r.paired, r.ref,
                                 f"episode {r.start} overlaps Season {prev} (episodes {prev_start}-{max(end - 1, prev_start)})")
            continue
        prev, prev_start = s, r.start
    return out


def start_text(kind: str, r: SeasonStart) -> str:
    """'animexin: Season 2 starts at episode 31 (matched 9 posts by date with animekhor S2)' /
    'animexin: Season 3 needs a season start (only 2 posts matched by date with animekhor S3, need 3)'."""
    if r.ok:
        return f"{kind}: Season {r.season} starts at episode {r.start} (matched {r.matched} posts by date with {r.ref})"
    return f"{kind}: Season {r.season} needs a season start ({r.reason})"


def matched_starts(results) -> dict:
    """{season: start} of the seasons the dates settled (the suggestion pre-filled in Find show)."""
    return {s: r.start for s, r in sorted((results or {}).items()) if r.ok}


def amap_start(amap, season):
    """The absolute number an API mapping gives episode 1 of `season` (None when it has none)."""
    hits = [n for n, se in (amap or {}).items() if se == (season, 1)]
    return min(hits) if hits else None


def cross_check_notes(kind: str, results, source: str, amap=None, starts=None) -> list:
    """Scan notes for an absolute page: date-matched starts that disagree with the mapping in use (an API list, or
    the saved starts). The mapping in use still applies; nothing is changed."""
    out = []
    for s, r in sorted((results or {}).items()):
        if not r.ok:
            continue
        have = (starts or {}).get(s) if starts is not None else amap_start(amap, s)
        if have is not None and have != r.start:
            out.append(f"{kind}: post dates put Season {s} at episode {r.start} ({r.ref}), {source} say {have} - "
                       f"{source} used")
    return out


def starts_suggestion_note(kind: str, r: SeasonStart) -> str:
    """Scan note of an unsaved date match: never applied at scan time."""
    return start_text(kind, r) + " - not applied; set it in Find show"
