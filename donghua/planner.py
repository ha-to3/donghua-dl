"""Plan building: classify, dedupe, status. Pure functions; file checks come in via callback."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Callable

from . import naming
from .parser import classify, matches_show
from .quality import DEFAULT_RULE, passes
from .sources.animekhor import classify_post

STATUSES = ("new", "staged", "owned", "dup-skipped", "compilation", "extra", "no-1080p", "unmatched", "no-info", "non-english",
            "duration")


@dataclass
class Entry:
    id: str
    title: str
    duration: float | None
    index: int = 0
    upload_date: str = ""          # YYYYMMDD, from probe
    max_height: int | None = None  # from probe (None = unknown)
    has_1080: bool = False
    probe_error: str = ""
    source: str = "youtube"        # youtube | animekhor | animexin
    mirror: str = ""               # animekhor: chosen mirror host key (ok.ru, dailymotion)
    mirror_url: str = ""           # URL handed to yt-dlp for the download
    mirror_disp: str = ""          # display name when the page lists the host more than once ("dailymotion #2"), else ""
    post_url: str = ""
    label: str = ""                # short text for the plan table (defaults to id)
    non_english: bool = False      # page has enabled mirrors but none labeled English (never staged)
    subs: str = ""                 # soft-en | hardsub-unverified (soft-en only when the probe saw a manual English track)
    mirror_label: str = ""         # label of the chosen mirror on the page (e.g. "Hardsub English Ok.ru")
    tried: dict = field(default_factory=dict)   # mirror key -> "1920x816" sizes / "error: ..." (probe summary)
    # GUI only: the other mirrors of the same post (all-mirror probe), each {mirror, mirror_url, mirror_label,
    # status (new | no-1080p | no-info | non-english), reason, has_1080, max_height, duration, subs}
    alts: list = field(default_factory=list)
    post_date: str = ""            # site posts: the date the series page lists (per-page offset suggestion)


@dataclass
class Row:
    entry: Entry
    status: str
    season: int | None = None
    episode: int | None = None
    reason: str = ""
    target: str = ""         # path under staging, without extension
    height: int = 1080
    ep_title: str = ""
    series: str = ""
    alt: bool = False        # GUI only: a passing alternative of the episode's try-order winner (starts unticked)
    ambiguous: bool = False  # GUI only: ambiguous-label mirror (status stays non-english) the user may tick to download anyway

    @property
    def source_mirror(self) -> str:
        e = self.entry
        return f"{e.source}/{e.mirror_disp or e.mirror}" if e.mirror else e.source


def rank_key(e: Entry):
    """Dedupe rule (lowest sorts first = winner):
    1. has a real 1080p video format
    2. longer duration (more complete upload)
    3. earlier upload date (then earlier playlist position as a stable tie-break)"""
    return (0 if e.has_1080 else 1, -(e.duration or 0), e.upload_date or "99999999", e.index)


SITE_MAX_MINUTES = 70.0     # v7.18: default [general] site_max_minutes (site posts; YouTube keeps max_minutes)
HELD = "duration"           # v7.18: a single-episode site post outside the duration window (listed, never auto-picked)


def _mins_text(mins: float) -> str:
    return f"{mins:.1f}".rstrip("0").rstrip(".")


def duration_reason(duration_s, min_min, cap) -> str:
    """'' when the duration fits [min_min, cap] minutes (or is unknown), else 'too long: 35.3 min > 35' /
    'too short: 3.5 min < 8'."""
    if not duration_s:
        return ""
    mins = duration_s / 60
    if mins > cap:
        return f"too long: {_mins_text(mins)} min > {cap:g}"
    if mins < min_min:
        return f"too short: {_mins_text(mins)} min < {min_min:g}"
    return ""


def classify_entry(e: Entry, min_min=8, max_min=35, site_max_min=SITE_MAX_MINUTES):
    """-> (ParsedTitle, held reason). YouTube: parser.classify with the max_minutes guard (a long upload with one
    episode number is usually a compilation there). Site posts (animexin, animekhor, lmanime, animekill): the
    TITLE decides (range -> compilation, fractional / keyword / no number / short drama -> extra); a single
    episode number outside [min_min, site_max_min] stays an episode but comes back with a held reason
    ('too long: ...' / 'too short: ...') so the plan can list it instead of dropping it."""
    if e.source == "youtube":
        return classify(e.title, e.duration, min_min, max_min), ""
    p = classify_post(e.title, None)
    if p.kind != "episode":
        return p, ""
    return p, duration_reason(e.duration, min_min, site_max_min)


UNMAPPED = (-1, 0)          # per-page seasons: the key of a post that maps to no (season, episode) - never wanted


def classify_entries(entries, default_season, season_offset=0, episode_offset=0, min_min=8, max_min=35,
                     site_max_min=SITE_MAX_MINUTES, held=None, mapper=None):
    """-> (non-episode rows, groups {(season, episode): [Entry]}).
    held (a dict, when given) receives the duration-rejected single-episode site posts as
    {(season, episode): [(Entry, reason)]}; without it they become compilation / extra rows (old behaviour).
    mapper (per-page seasons, site posts): post number -> (season, episode) | None (seasons.PageMap; it applies the
    page's own offset); default_season / the offsets are then not used. None -> the UNMAPPED key."""
    rows, groups = [], {}
    for e in entries:
        p, why = classify_entry(e, min_min, max_min, site_max_min)
        if p.kind != "episode":
            rows.append(Row(e, p.kind, reason=p.reason))
            continue
        if mapper is not None and e.source != "youtube":
            key = mapper(p.episode) or UNMAPPED
        else:
            s = (p.season if p.season is not None else default_season) + season_offset
            key = (s, (p.episode or 0) + episode_offset)
        if why:
            if held is not None:
                held.setdefault(key, []).append((e, why))
            else:
                rows.append(Row(e, "compilation" if why.startswith("too long") else "extra", reason=why))
            continue
        groups.setdefault(key, []).append(e)
    return rows, groups


def _judge(row: Row, e: Entry, members, series, s, ep, sonarr_eps, done_check, allow_fallback,
           owned_check=None, titles=None, untitled=False) -> None:
    """The checks every downloadable row must pass (winner and alternatives alike): in Sonarr, not staged /
    in history, English-labeled mirror, a real 1080p stream (unless the fallback is on). Sets status/reason/target.
    titles ({(season, episode): name}, lite: TMDB) names episodes when Sonarr does not; untitled: see naming.episode_base."""
    if sonarr_eps is not None:
        if (s, ep) not in sonarr_eps:
            row.status, row.reason = "unmatched", "no such episode in Sonarr"
            return
        row.ep_title = sonarr_eps[(s, ep)]
    elif titles and titles.get((s, ep)):
        row.ep_title = titles[(s, ep)]
    if any(done_check(series, s, ep, m.id) for m in members):
        row.status = "staged"
    elif owned_check is not None and owned_check(series, s, ep, e.id):
        row.status, row.reason = "owned", "already in Sonarr"     # v7.16: Sonarr already has a file
    elif e.non_english:
        row.status, row.reason = "non-english", e.probe_error or "no English-labeled mirror"
    elif not e.has_1080 and e.max_height is None:
        row.status, row.reason = "no-info", e.probe_error or "formats not probed"
    elif not e.has_1080:
        if allow_fallback:
            row.height = min(e.max_height, 1080)
        else:
            row.status = "no-1080p"
            row.reason = (e.probe_error if e.source != "youtube" and e.probe_error
                          else f"max height {e.max_height}" + (f" ({e.probe_error})" if e.probe_error else ""))
    row.target = (f"{naming.season_dir(series, s)}/"
                  f"{naming.episode_base(series, s, ep, row.ep_title, row.height, untitled=untitled)}")


def _mirror_rows(row: Row, s, ep, series) -> list[Row]:
    """Rows for the other probed mirrors of the winner's post (GUI). Only English-labeled mirrors that passed
    the quality rule are `new` (tickable alternative); the rest keep the failing status and the reason."""
    out = []
    for a in row.entry.alts:
        e = replace(row.entry, mirror=a["mirror"], mirror_url=a.get("mirror_url", ""),
                    mirror_label=a.get("mirror_label", ""), mirror_disp=a.get("mirror_disp", ""), has_1080=bool(a.get("has_1080")),
                    max_height=a.get("max_height"), duration=a.get("duration") or row.entry.duration,
                    subs=a.get("subs", ""), probe_error=a.get("reason", ""), alts=[], tried={})
        status = a.get("status", "no-info")
        if status == "new" and not (e.has_1080 and e.mirror_url):
            status = "no-info"                      # never trust a pass flag without a stream URL
        reason = f"alternative to {row.source_mirror}" if status == "new" else (a.get("reason") or status)
        e.probe_error = a.get("tip") or e.probe_error
        # an ambiguous-label mirror that passed 1080p with a real stream URL may be ticked by hand (never by default)
        amb = bool(a.get("ambiguous")) and status == "non-english" and bool(e.has_1080 and e.mirror_url and row.target)
        out.append(Row(e, status, s, ep, reason=reason, target=row.target if status == "new" or amb else "",
                       height=row.height, ep_title=row.ep_title, series=series, alt=True, ambiguous=amb))
    return out


def build_plan(entries, *, series: str, default_season: int, season_offset=0, episode_offset=0,
               min_min=8, max_min=35, sonarr_eps: dict | None = None,
               done_check: Callable[[str, int, int, str], bool] = lambda *a: False,
               allow_fallback=False, alternatives=False, target_season=None, ignored=None,
               owned_check=None, site_max_min=SITE_MAX_MINUTES, titles: dict | None = None,
               untitled: bool = False, mapper=None) -> list[Row]:
    """sonarr_eps: {(season, episode): title}, or None when Sonarr is unavailable (titles become 'TBA').
    Lite build: titles = {(season, episode): name} from TMDB (used when Sonarr gives none); untitled=True names an
    episode without a known title `Show - S01E12` instead of using 'TBA' (default False = the Docker build's naming).
    done_check(series, season, episode, video_id) -> True if already in history or staging.
    alternatives (GUI): the non-winning entries / mirrors of an episode are judged with the same checks as the
    winner instead of becoming 'dup-skipped'; the passing ones are 'new' rows with alt=True. The winner row
    (status, reason, target) is identical either way, so the CLI plan (alternatives=False) is unchanged.
    v7.18: a single-episode site post outside [min_min, site_max_min] gets its own S/E row (see held_rows).
    mapper (per-page seasons): see classify_entries; posts it maps to nothing go to `ignored`."""
    held = {}
    rows, groups = classify_entries(entries, default_season, season_offset, episode_offset, min_min, max_min,
                                    site_max_min, held, mapper)
    # No row ever has an episode < 1: posts whose number + offset is below 1, or (target_season given: a site
    # series page is one season) whose season maps outside target_season, belong to other seasons - they get
    # no row and go to `ignored` (a list) when given (one log line per source: out_of_season_note).
    for (s, ep), members in groups.items():
        if not wanted_episode(s, ep, None, target_season):
            if ignored is not None:
                ignored.extend(members)
            continue
        members = sorted(members, key=rank_key)
        # every member gets the same checks; the default is the FIRST USABLE one in try order (rank order).
        # When the rank winner passes (the usual case) this is exactly the old plan; when nothing passes,
        # the rank winner stays the row that reports the episode's reason.
        judged = []
        for n, cand in enumerate(members):
            jr = Row(cand, "new", s, ep, series=series, ep_title="TBA", alt=n > 0)
            _judge(jr, cand, members, series, s, ep, sonarr_eps, done_check, allow_fallback, owned_check,
                   titles, untitled)
            judged.append(jr)
        pick = next((n for n, jr in enumerate(judged) if jr.status == "new"), 0)
        win, row = members[pick], judged[pick]
        row.alt = False
        alt_rows = []
        for n, (loser, jr) in enumerate(zip(members, judged)):
            if n == pick:
                continue
            if not alternatives:
                if n < pick:                          # an unusable rank winner keeps its own reason
                    jr.alt = False
                    alt_rows.append(jr)
                else:
                    alt_rows.append(Row(loser, "dup-skipped", s, ep, reason=f"duplicate of {win.id}"))
                continue
            jr.alt = True
            if jr.status == "new":
                jr.reason = f"alternative to {win.label or win.id}"
            alt_rows.append(jr)
        if alternatives and row.status == "new":
            alt_rows = _mirror_rows(row, s, ep, series) + alt_rows
        elif alternatives and row.status in ("no-info", "no-1080p", "non-english") and row.entry.alts:
            # nothing passed: the one joined row is replaced by one row per mirror the page lists (page order),
            # each with its own status and reason; ambiguous-label mirrors stay locked
            alt_rows = _mirror_rows(row, s, ep, series) + alt_rows
            row = alt_rows.pop(0)
        if alternatives and row.status in OWNED_STATUSES:
            rows.append(row)                          # v7.16: an owned episode is ONE locked row (no alternatives)
        elif alternatives:
            rows.append(row)
            rows += alt_rows
        else:                                         # CLI: rows in rank order (unchanged when pick == 0)
            rows += alt_rows[:pick] + [row] + alt_rows[pick:]
    rows += held_rows(held, groups, rows, series=series, sonarr_eps=sonarr_eps, done_check=done_check,
                      allow_fallback=allow_fallback, alternatives=alternatives, target_season=target_season,
                      ignored=ignored, owned_check=owned_check, min_min=min_min, site_max_min=site_max_min,
                      titles=titles, untitled=untitled)
    rows.sort(key=lambda r: (r.season if r.season is not None else 99,
                             r.episode if r.episode is not None else 999, r.entry.index))
    return rows


OWNED_STATUSES = ("staged", "owned")
FAIL_STATUSES = ("no-info", "no-1080p", "non-english")


def held_rows(held, groups, planned, *, series, sonarr_eps, done_check, allow_fallback, alternatives,
              target_season, ignored, owned_check, min_min=8, site_max_min=SITE_MAX_MINUTES,
              titles=None, untitled=False) -> list[Row]:
    """v7.18: rows for the duration-rejected single-episode site posts (held: {(s, e): [(Entry, reason)]}).
    Each post gets the same checks as any episode row (_judge). A post that passes them gets status HELD
    ('duration'): listed with its reason ('too long: 35.3 min > 35'), never picked by default, tickable in the GUI.
    A post that fails them keeps the failing status, with the duration reason appended.
    GUI (alternatives): a held post lists one row per probed mirror like any other post; its passing mirrors
    are HELD too (reason: their own duration, else the post's), so a held episode is never ticked by default.
    CLI: when another post already serves the episode, the held post is a 'dup-skipped' row (no held line).
    An episode that is already one locked owned/staged row in `planned` gets no extra rows.
    Out-of-season posts go to `ignored`."""
    out = []
    for (s, ep), posts in sorted(held.items()):
        if not wanted_episode(s, ep, None, target_season):
            if ignored is not None:
                ignored.extend(e for e, _ in posts)
            continue
        if any(r.season == s and r.episode == ep and r.status in OWNED_STATUSES for r in planned):
            continue
        members = list(groups.get((s, ep), ())) + [e for e, _ in posts]
        for e, why in posts:
            row = Row(e, "new", s, ep, series=series, ep_title="TBA")
            _judge(row, e, members, series, s, ep, sonarr_eps, done_check, allow_fallback, owned_check,
                   titles, untitled)
            if row.status in OWNED_STATUSES:
                out.append(row)
                break                                 # one locked row per owned episode
            passed = row.status == "new"
            if passed:
                row.status, row.reason = HELD, why
            else:
                row.reason = f"{row.reason}; {why}" if row.reason else why
            if not alternatives:
                if groups.get((s, ep)) or any(r.season == s and r.episode == ep for r in out):
                    row.status, row.reason = "dup-skipped", f"another post serves this episode ({why})"
                out.append(row)
                continue
            row.alt = bool(groups.get((s, ep))) or any(r.season == s and r.episode == ep for r in out)
            mirrors = _mirror_rows(replace(row, status="new"), s, ep, series) if e.alts else []
            for mr in mirrors:                        # the post is held: so are its passing mirrors (never a default)
                mr.ambiguous = False                  # an ambiguous mirror of a held post stays locked
                own = duration_reason(mr.entry.duration, min_min, site_max_min)
                if mr.status == "new":
                    mr.status, mr.reason = HELD, own or f"{why} (on {row.source_mirror})"
                elif own:
                    mr.reason = f"{mr.reason}; {own}"
            if not passed and mirrors:
                out += mirrors                        # the chosen mirror failed: one row per mirror, each with its reason
            else:
                out += [row] + mirrors
    return out


def apply_subs_mode(rows, mode: str) -> int:
    """v7.19 CLI: under soft-only / hard-only, every candidate row ('new' or duration-held) whose mirror is of the
    other kind becomes SUBS_SKIPPED (listed in the plan table with its reason, counted as skipped-subs, never
    downloaded, and it does not claim the episode, so a later source may still serve it). 'any' and the prefer
    modes change nothing here (the CLI plans one mirror per episode). -> rows changed."""
    from . import subspref
    n = 0
    for r in rows:
        if r.status in ("new", HELD) and subspref.hides(mode, r.entry.subs):
            r.status, r.reason = SUBS_SKIPPED, subspref.skip_reason(mode, r.entry.subs, r.source_mirror)
            n += 1
    return n


SUBS_SKIPPED = "subs-skipped"   # v7.19: = subspref.SKIPPED


def collapse_owned(rows, seen: set, series_title: str) -> list:
    """v7.16 (GUI, across sources in try order): an episode that is already staged / in Sonarr keeps only its
    first row; the later sources' rows of that episode are dropped. `seen` collects (series, s, e) keys."""
    out = []
    for r in rows:
        k = (series_title.casefold(), r.season, r.episode)
        if r.status in OWNED_STATUSES:
            if k in seen:
                continue
            seen.add(k)
        out.append(r)
    return out


def out_of_season_note(kind, n, season=None) -> str:
    """One summary line per source for the posts build_plan ignored ('' when none)."""
    if not n:
        return ""
    where = f"outside S{season}" if season is not None else "numbered below episode 1"
    return f"{kind}: {n} {'post' if n == 1 else 'posts'} {where} ignored"


def mark_alternatives(rows, series_title, kind, claimed) -> None:
    """GUI counterpart of run.apply_claims: an episode already planned by an earlier source keeps this source's
    rows with their own status, but its passing rows become alternatives (alt=True, start unticked).
    Then this source's default 'new' rows claim their episode."""
    for r in rows:
        k = (series_title.casefold(), r.season, r.episode)
        if k in claimed and r.status == "new" and not r.alt:
            r.alt, r.reason = True, f"alternative: the default for this episode is {claimed[k]}"
    for r in rows:
        if r.status == "new" and not r.alt:
            claimed.setdefault((series_title.casefold(), r.season, r.episode), kind)


def search_entries(entries, show: str):
    """YouTube search hits -> only the videos whose title names the show (normalized match, see
    parser.matches_show); search order becomes the playlist index."""
    out = [e for e in entries if matches_show(e.title, show)]
    for i, e in enumerate(out, 1):
        e.index = i
    return out


def wanted_episode(s, ep, wanted=None, season=None) -> bool:
    """Is (s, ep) an episode this source can serve at all? The parsed number plus the offsets must be a real
    episode: ep >= 1, in `season` when given (site series pages are one season), and a Sonarr episode when
    `wanted` (Sonarr's {(season, episode): title}) is known. Anything else would end 'unmatched' anyway."""
    if ep is None or ep < 1 or s is None or (season is not None and s != season):
        return False
    return wanted is None or (s, ep) in wanted


def ids_to_probe(entries, default_season, season_offset, episode_offset, min_min, max_min, done_check, series,
                 wanted=None, season=None, later=None, site_max_min=SITE_MAX_MINUTES, mapper=None):
    """Video ids worth a page fetch / format probe, BEFORE any request is spent: single episodes that are
    wanted (see wanted_episode) and whose S/E is not already done. Order = what the request budget should be
    spent on first: episodes not yet covered (later(series, s, e) False, e.g. no earlier source planned them),
    then the rest, each by season/episode. v7.18: a site post held for its duration is still probed (its row is
    listed with the probe's quality); YouTube uploads over max_minutes stay compilations and are not probed.
    mapper (per-page seasons): the filter runs on the MAPPED (season, episode), so an absolute page never spends
    the budget on owned / staged seasons, whatever order the site lists its posts in."""
    held = {}
    _, groups = classify_entries(entries, default_season, season_offset, episode_offset, min_min, max_min,
                                 site_max_min, held, mapper)
    for key, posts in held.items():
        groups.setdefault(key, []).extend(e for e, _ in posts)
    first, rest = [], []
    for (s, ep), members in sorted(groups.items()):
        if not wanted_episode(s, ep, wanted, season):
            continue
        if not any(done_check(series, s, ep, m.id) for m in members):
            (rest if later and later(series, s, ep) else first).extend(m.id for m in members)
    return first + rest
