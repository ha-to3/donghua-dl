"""Shared run helpers: the part of the old run.py that has nothing to do with Docker, compose or a VPN.

Both builds use it: run.py (Docker CLI) re-exports every name below, lite/cli.py and lite/engine.py use it directly.
Three things differ between the builds and are resolved LATE through `bind()`: the worker call (compose run vs the
lite worker process), the `say` output function and the work folder. run.py binds lambdas that read run.worker /
run.say / run.WORK at call time, so `patch.object(run, "worker", ...)` and the GUI engine's re-pointing keep working.
"""
from __future__ import annotations

import json
import os
import re
from collections import Counter

from . import naming, planner, quality, settings as settings_mod

VIDEO_EXTS = (".mkv", ".mp4", ".webm", ".avi")
# short id prefix of a site post in the plan ("amx:12")
SITE_TAGS = {"animexin": "amx", "animekhor": "ak", "lmanime": "lm", "animekill": "akl", "donghuastream": "dhs"}

# Paths of the engine that is bound (the lite engine sets them; run.py keeps its own copies and binds `work`).
HERE = ""
CACHE = ""
WORK = ""
SUBCHECK = ""

_hooks: dict = {"worker": None, "say": None, "work": None}


def bind(worker=None, say=None, work=None) -> None:
    """Install late-resolving hooks. Each argument is a zero-argument callable that RETURNS the current worker
    function / say function / work folder (so a later re-assignment of the underlying name is picked up)."""
    for k, v in (("worker", worker), ("say", say), ("work", work)):
        if v is not None:
            _hooks[k] = v


def hooks_snapshot() -> dict:
    return dict(_hooks)


def hooks_restore(snap: dict) -> None:
    _hooks.update(snap)


def say(msg: str = "") -> None:
    fn = _hooks["say"]
    if fn is None:
        print(msg, flush=True)
    else:
        fn()(msg)


def worker(env, *args) -> int:
    fn = _hooks["worker"]
    if fn is None:
        raise RuntimeError("no worker bound (runcore.bind)")
    return fn()(env, *args)


def _work() -> str:
    fn = _hooks["work"]
    return fn() if fn is not None else WORK


def read_env_value(name: str) -> str:
    """NAME=value from <HERE>/.env (HERE = the bound engine's home)."""
    p = os.path.join(HERE, ".env")
    if os.path.isfile(p):
        for line in open(p, encoding="utf-8"):
            if line.startswith(name + "="):
                return line.split("=", 1)[1].strip()
    return ""


def tmdb_titles(cache_dir: str, src) -> dict:
    """{(season, episode): name} from the cached TMDB season of this source (cache/tmdb/<id>.json, written by the
    Find show step) - {} when there is none. No credentials are involved."""
    from donghua import tmdb
    ser = tmdb_cached_series(cache_dir, getattr(src, "tmdb_id", 0))
    if ser is None:
        return {}
    if getattr(src, "per_page", False):           # a per-page show: every season it reaches
        return {(s.number, n): t for s in ser.seasons for n, t in s.names.items()}
    return {(src.season, n): t for n, t in tmdb.episode_names(ser, src.season).items()}


def tmdb_cached_series(cache_dir: str, tmdb_id):
    """The TMDB series Find show cached as cache/tmdb/<id>.json (tmdb.Series), None when there is none."""
    from donghua import tmdb
    if not tmdb_id:
        return None
    try:
        with open(os.path.join(cache_dir, "tmdb", f"{int(tmdb_id)}.json"), encoding="utf-8") as f:
            return tmdb.series_from_json(json.load(f))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def jload(name):
    with open(os.path.join(_work(), name), encoding="utf-8") as f:
        return json.load(f)


def jdump(name, obj):
    with open(os.path.join(_work(), name), "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)


def staged_on_disk(staging: str, series: str, season: int, episode: int) -> bool:
    """A video of this episode is in staging: `<Show> - S01E12 - <title> ...` (Docker build, lite with a title) or
    the untitled lite name `<Show> - S01E12.<ext>`. A neighbour (E1 vs E12) never matches."""
    d = os.path.join(staging, naming.season_dir(series, season))
    base = f"{naming.clean(series)} - S{season:02d}E{episode:02d}"
    for f in (os.listdir(d) if os.path.isdir(d) else []):
        if f.lower().endswith(VIDEO_EXTS) and (f.startswith(base + " - ") or os.path.splitext(f)[0] == base):
            return True
    return False


def make_checks(hist, staging, claimed):
    """-> (done, skip). done: the episode is already known (shared history by video id or by episode, or a staged
    file on disk). skip: done OR already planned by an earlier source of this run (claimed) - no probing for those."""
    def done(series, s, e, vid):
        return (hist.has_video(vid) or hist.has_episode(series, s, e)
                or staged_on_disk(staging, series, s, e))

    def skip(series, s, e, vid):
        return done(series, s, e, vid) or (series.casefold(), s, e) in claimed
    return done, skip


def sonarr_owned(sonarr, series_id, say_fn=None, rows_out=None) -> set:
    """v7.16: {(season, episode)} that already have a file in Sonarr (GET /api/v3/episode via the existing client,
    hasFile). Sonarr down / not configured -> empty set and one log line; never raises.
    rows_out (a list, per-page seasons): receives the same episode rows (absolute numbers, season counts) - no
    extra request."""
    if sonarr is None or series_id is None:
        return set()
    try:
        rows = sonarr.episode_rows(series_id)
    except Exception as exc:      # noqa: BLE001 - SonarrError or anything odd: the scan goes on, staged-only skip
        (say_fn or say)(f"NOTE: Sonarr episode files unavailable ({type(exc).__name__}): skipping staged episodes only.")
        return set()
    if rows_out is not None and isinstance(rows, list):
        rows_out.extend(rows)
    return {(int(r["seasonNumber"]), int(r["episodeNumber"])) for r in rows or ()
            if isinstance(r, dict) and r.get("hasFile") and r.get("seasonNumber") is not None
            and r.get("episodeNumber") is not None}


def owned_check(owned: set, series_title: str):
    """-> owned(series, s, e, vid) for planner.build_plan / ids_to_probe: (s, e) of this series has a Sonarr file."""
    key = (series_title or "").casefold()
    return lambda series, s, e, vid=None: bool(owned) and (series or "").casefold() == key and (s, e) in owned


def or_checks(*checks):
    return lambda *a: any(c(*a) for c in checks if c)


def apply_claims(rows, series_title, kind, claimed):
    """One file per (series, season, episode) across sources, earlier source wins: later duplicates become
    'dup-skipped'; then this source's 'new' rows claim their episode."""
    for r in rows:
        k = (series_title.casefold(), r.season, r.episode)
        if k in claimed and r.status in ("new", "no-info", "no-1080p", "non-english", planner.HELD):
            r.status, r.reason = "dup-skipped", f"already planned from {claimed[k]}"
    for r in rows:
        if r.status == "new":
            claimed.setdefault((series_title.casefold(), r.season, r.episode), kind)


def subs_skip(rows, mode, stats=None, per_source=None) -> int:
    """v7.19 --subs soft-only / hard-only: the plan's mirrors of the other kind become 'subs-skipped' (shown in
    the plan table with their reason, never downloaded) and are counted once as skipped-subs. -> rows skipped."""
    n = planner.apply_subs_mode(rows, mode)
    for c in (stats, per_source):
        if c is not None and n:
            c["skipped-subs"] += n
    return n


def subs_job_fields(mode, want_subs) -> dict:
    """v7.19: worker job fields for the subtitle preference. soft-only always asks for the English track (the
    verdict needs it) and sets soft_only, so the worker deletes a file without one before staging."""
    soft = mode == "soft-only"
    return {"subs": bool(want_subs) or soft, **({"soft_only": True} if soft else {})}


def origin(url: str) -> str:
    """'https://animexin.dev/some-episode/' -> 'https://animexin.dev/' (the Referer ok.ru gets)."""
    m = re.match(r"(https?://[^/]+)", url or "")
    return m.group(1) + "/" if m else ""


def unknown_sources(cfg_sources, wanted):
    """--source NAME that is neither a [source:<name>] section nor a source kind (animexin, animekhor, lmanime,
    animekill, donghuastream, youtube) -> an error text listing each known name once, else ''. NAME may be a comma list."""
    names = list(dict.fromkeys(s.name for s in cfg_sources))      # a multi-source section yields one Source per kind
    bad = [w for w in _split_names(wanted) if w not in names and w not in settings_mod.KINDS]
    if bad:
        return (f"unknown source '{', '.join(bad)}'. Known sources: {', '.join(names) or '(none configured)'}; "
                f"source kinds: {', '.join(settings_mod.KINDS)}")
    return ""


def _split_names(wanted) -> list:
    return [w.strip() for w in (wanted or "").split(",") if w.strip()]


def select_sources(cfg_sources, wanted) -> list:
    """--source filter: keep the sources whose section name OR kind is listed (no filter = all, settings order)."""
    names = set(_split_names(wanted))
    return [s for s in cfg_sources if not names or s.name in names or s.kind in names]


def fmt_dur(sec) -> str:
    if not sec:
        return "?"
    sec = int(sec)
    return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}" if sec >= 3600 else f"{sec // 60}:{sec % 60:02d}"


def site_max_minutes(cfg) -> float:
    """v7.18: [general] site_max_minutes (the duration ceiling for site posts; YouTube keeps max_minutes)."""
    return getattr(cfg, "site_max_minutes", planner.SITE_MAX_MINUTES)


def duration_note(kind, r) -> str:
    """v7.18: the one log / summary line of a held episode (a numbered post outside the duration window):
    not downloaded, but never silent."""
    return (f"[duration] {kind}: S{r.season:02d}E{r.episode:02d} {r.entry.label or r.entry.id} "
            f"({r.source_mirror}) not downloaded - {r.reason} (raise site_max_minutes / lower min_minutes "
            f"in settings.ini, or tick it in the GUI)")


def print_plan(rows, src_name):
    say(f"\n=== Plan: {src_name} ===")
    say(f"{'S/E':<8} {'video id':<12} {'duration':>8}  {'source/mirror':<20} {'subs':<19} {'status':<12} target / reason")
    for r in rows:
        se = f"S{r.season:02d}E{r.episode:02d}" if r.season is not None and r.episode is not None else "-"
        what = os.path.basename(r.target) + ".mkv" if r.target and r.status in ("new", "staged") else r.reason
        if r.status == "no-1080p":
            what = r.reason
        if r.status == "new" and r.entry.mirror_label:
            what += f"  [{r.entry.mirror_label}]"
        subs = r.entry.subs if r.status in ("new", "staged") and r.entry.subs else "-"
        say(f"{se:<8} {(r.entry.label or r.entry.id)[:12]:<12} {fmt_dur(r.entry.duration):>8}  "
            f"{r.source_mirror:<20} {subs:<19} {r.status:<12} {what[:110]}")


def probe_ids(entries, src, cfg, series_title, skip, only, wanted=None, season=None, later=None, mapper=None):
    """Entry ids worth a page fetch / probe, filtered BEFORE any request: single wanted episodes (number +
    offsets >= 1, in `season` when given, in Sonarr's `wanted` {(s, e): title} when known) whose S/E is not
    done/claimed, restricted by --only; not-yet-covered episodes first (see planner.ids_to_probe).
    mapper (per-page seasons): every check runs on the page's mapped (season, episode)."""
    args = (entries, src.season, src.season_offset, src.episode_offset, cfg.min_minutes, cfg.max_minutes)
    site_cap = site_max_minutes(cfg)
    ids = planner.ids_to_probe(*args, skip, series_title, wanted=wanted, season=season, later=later,
                               site_max_min=site_cap, mapper=mapper)
    if only:
        held = {}
        _, groups = planner.classify_entries(*args, site_max_min=site_cap, held=held, mapper=mapper)
        for k, posts in held.items():                 # v7.18: a held (too long / short) post can be --only'd too
            groups.setdefault(k, []).extend(e for e, _ in posts)
        wanted_ids = {m.id for (s, e), ms in groups.items() if f"S{s:02d}E{e:02d}" in only for m in ms}
        ids = [i for i in ids if i in wanted_ids]
    return ids


def mirror_keys(mirrors) -> dict:
    """{id(mirror): key} for the enabled mirrors of one page in try order. A host that appears once keeps its plain
    name ('ok.ru'); a host listed several times is numbered in page order ('dailymotion#1', 'dailymotion#2')."""
    total = Counter(m.host for m in mirrors)
    seen, out = Counter(), {}
    for m in mirrors:
        seen[m.host] += 1
        out[id(m)] = f"{m.host}#{seen[m.host]}" if total[m.host] > 1 else m.host
    return out


def key_text(key: str) -> str:
    """Display form of a mirror key: 'dailymotion#2' -> 'dailymotion #2'."""
    return key.replace("#", " #")


def short_error(text: str) -> str:
    """Short row text of a probe error: no URLs, no '(caused by ...)' tail, 'HTTP Error 403: Forbidden' -> 'HTTP 403'."""
    t = re.sub(r"https?://\S+", "", text or "")
    t = re.sub(r"\s*\(caused by.*$", "", t)
    t = re.sub(r"^.*?HTTP Error (\d+).*$", r"HTTP \1", t)
    t = " ".join(t.split(";")[0].split(" ...")[0].split()).rstrip(".:,- ")
    return (t if len(t) <= 48 else t[:45].rstrip() + "...") or "failed"


def quality_summary(sizes, passed) -> str:
    """'1080p (1920x816)' for a passing stream, '720p (1280x720)' otherwise, '' when nothing was read."""
    sizes = [tuple(x) for x in sizes or []]
    if not sizes:
        return ""
    w, h = max(sizes, key=lambda t: t[1])
    head = "1080p" if passed else f"{h}p"
    return f"{head} ({w}x{h})" if w else head


def label_word(label: str) -> str:
    """'VidPlayer [MULTI SUB]' -> 'MULTI SUB' (the bracket text names the language), else the label itself."""
    m_ = re.search(r"\[([^\]]+)\]", label or "")
    return (m_.group(1) if m_ else label or "no language").strip()


def mirror_alts(res, info, extra=(), order=()):
    """GUI alternatives of one post from an all-mirror probe result. res: the worker's site-probe result of the
    post; info: {mirror key: (label, lang)}; extra: [(key, label, lang)] ambiguous-label mirrors that were not
    probed; order: mirror keys in page order (rows follow it). Mirrors labeled another language are not listed.
    -> [alt dict] (see planner.Entry.alts): reason = short row text, tip = the full text for the tooltip.
    Only English-labeled mirrors that passed can be `new`; an ambiguous-label mirror is probed (its quality is
    shown); it carries `ambiguous: True` and, when it passed 1080p with a stream URL, the user may tick it (GUI
    confirm) to download anyway. One without a URL (`extra`) is never tickable. Another-language mirrors stay locked."""
    out = []
    for key, v in (res.get("tried") or {}).items():
        if key == res.get("mirror"):
            continue
        label, lang = info.get(key, ("", "unknown"))
        name, sizes = key_text(key), v.get("sizes") or []
        a = {"mirror": key.split("#")[0], "mirror_disp": key_text(key) if "#" in key else "", "mirror_url": v.get("url", ""),
             "mirror_label": label, "has_1080": bool(v.get("pass")), "duration": v.get("duration"),
             "max_height": max((h for _, h in sizes), default=0) if "sizes" in v else None,
             "subs": "soft-en" if v.get("subs_en") else "hardsub-unverified", "tip": ""}
        if lang != "en":
            q = quality_summary(sizes, v.get("pass"))
            amb = lang in ("all", "unknown")
            tickable = amb and bool(v.get("pass") and v.get("url")) and "error" not in v
            if tickable:                              # GUI: tick (with a confirm) to download anyway
                lock = f"unverified subs ({label_word(label)}) - tick to download anyway"
                tip = f"{name}: mirror label '{label}' does not say English; tick to download anyway (the subs may be another language or missing)"
            else:
                lock = f"locked: ambiguous subs ({label_word(label)} label)"
                tip = (f"{name}: ambiguous mirror label '{label}' - not downloadable (no 1080p stream)" if amb
                       else f"{name}: mirror label '{label}' is another language - never staged")
            a.update(status="non-english", reason=f"{q} - {lock}" if q else lock, ambiguous=amb,
                     tip=tip + (f"; probe error: {v['error']}" if "error" in v else ""))
        elif "error" in v:
            a.update(status="no-info", reason=f"skipped: error: {short_error(v['error'])}", tip=f"{name}: error: {v['error']}")
        elif v.get("pass") and v.get("url"):
            a.update(status="new", reason="")
        else:
            a.update(status="no-1080p", has_1080=False,
                     reason="skipped: no 1080p" + (f" ({quality_summary(sizes, False)})" if sizes else ""),
                     tip=f"{name}: " + quality.fmt_sizes([tuple(x) for x in sizes]))
        out.append(a)
    for key, label, lang in extra:
        why = "ambiguous mirror label" if lang in ("all", "unknown") else "not English-labeled"
        out.append({"mirror": key.split("#")[0], "mirror_disp": key_text(key) if "#" in key else "", "mirror_url": "",
                    "mirror_label": label, "has_1080": False, "duration": None, "max_height": None, "subs": "",
                    "status": "non-english", "reason": f"locked: ambiguous subs ({label_word(label)} label)",
                    "ambiguous": lang in ("all", "unknown"),     # no stream URL: never tickable, never staged
                    "tip": f"{key_text(key)}: {why} '{label}' - not probed, no stream URL, not downloadable"})
    if order:                                         # rows follow the page's mirror order
        pos = {k: n for n, k in enumerate(order)}
        out.sort(key=lambda a: pos.get((a["mirror_disp"] or a["mirror"]).replace(" #", "#"), len(pos)))
    return out


def youtube_entries(flat, src):
    """worker `flat` items -> [Entry]. A search-spec source (no playlist) keeps only the hits naming the show."""
    entries = [planner.Entry(i["id"], i["title"], i["duration"], i["index"]) for i in flat]
    return planner.search_entries(entries, src.search) if src.search and not src.playlist_url else entries


def source_budget(cfg, kind) -> int:
    """v7.22: episode-page request budget of one site source (`<kind>_request_budget`, else request_budget)."""
    return cfg.budget(kind) if hasattr(cfg, "budget") else cfg.max_page_requests


def target_season(src):
    """The one season a site series page serves (build_plan target_season); None for YouTube (titles say it) and
    for a per-page show (every page maps its own posts, see page_mapper)."""
    if getattr(src, "per_page", False):
        return None
    return src.season + src.season_offset if src.kind in settings_mod.SITE_KINDS else None


# ---- per-page seasons (shared by run.py, lite/cli.py and the GUI engine) ----------------------------------------
TMDB_FALLBACK_NOTE = "{kind}: absolute numbers mapped by TMDB season counts (Sonarr unavailable)"


def has_season_pages(sources, src) -> bool:
    """Does the per-page show of `src` have a ticked season-named page (Season N >= 1) next to it?"""
    return any(x is not src and x.name == src.name and getattr(x, "per_page", False)
               and isinstance(getattr(x, "page_season", None), int) and x.page_season >= 1 for x in sources)


def page_mapper(src, sonarr_rows=None, tmdb_series=None, say_fn=None, refs: bool = False):
    """seasons.PageMap of one per-page site source (None for the old form and for YouTube). sonarr_rows: Sonarr's
    episode list of the show (the rows sonarr_owned already fetched; None / empty = unavailable). An absolute page
    resolves its mapping by seasons.resolve_absolute: saved `<site>_season_starts`, else Sonarr's absolute numbers /
    counts, else TMDB's cumulative season counts (one log line). With none of them: refs (the show has a ticked
    season page, whose post dates may suggest the starts - logged after the scan, never applied) -> maps nothing, as
    before; else Season 1 continuous with a warning row (unknown_split_warning)."""
    from donghua import seasons
    if not getattr(src, "per_page", False) or src.kind not in settings_mod.SITE_KINDS or src.page_season is None:
        return None
    rows = list(sonarr_rows or ())
    pm = seasons.PageMap(src.kind, src.page_season, src.episode_offset,
                         specials={r["episodeNumber"] for r in rows if isinstance(r, dict) and r.get("seasonNumber") == 0
                                   and isinstance(r.get("episodeNumber"), int)} if rows else None)
    if src.page_season == seasons.ABSOLUTE:
        api, amap, _ = seasons.resolve_absolute(None, rows, tmdb_series)
        pm.source, pm.amap, pm.starts = seasons.resolve_absolute(getattr(src, "season_starts", None), rows, tmdb_series)
        if pm.source == seasons.SOURCE_MANUAL:
            pm.amap, pm.api_source = amap, api           # kept for the cross-check note only
        elif pm.source == seasons.SOURCE_TMDB:
            (say_fn or say)(TMDB_FALLBACK_NOTE.format(kind=src.kind))
        elif not pm.source and not refs:
            pm.starts, pm.warning = {}, seasons.unknown_split_warning(src.kind)
    return pm


def page_report(mapper, entries, rows, ignored, sonarr: bool) -> tuple:
    """(text, warning) of one per-page site source after build_plan: posts that map to nothing in Sonarr (mapped
    nowhere, or 'unmatched'), and a warning when the page gave zero episode rows (owned rows count)."""
    from donghua import seasons
    posts = [e for e in entries if planner.classify_entry(e)[0].kind == "episode"]
    useful = [r for r in rows if r.season is not None and r.episode is not None and r.status != "unmatched"]
    lost = {id(e) for e in ignored} | {id(r.entry) for r in rows if r.status == "unmatched"}
    return seasons.page_note(mapper.label, len(posts), len(lost), len(useful), mapper.reason if not useful else "",
                             sonarr)


def source_mapper(src, sonarr_rows, cache_dir, say_fn=None, refs: bool = False):
    """page_mapper with the CLI's TMDB fallback: the series Find show cached (cache/tmdb/<id>.json), read only when
    Sonarr gave no episode list. refs: see page_mapper (has_season_pages)."""
    if not getattr(src, "per_page", False):
        return None
    return page_mapper(src, sonarr_rows, None if sonarr_rows else tmdb_cached_series(cache_dir, src.tmdb_id), say_fn,
                       refs=refs)


def plan_note(src, mapper, entries, rows, ignored, sonarr: bool) -> tuple:
    """(text, warning) of one source after build_plan: per-page shows report posts that map to nothing (warning: the
    page gave zero rows, or an absolute page has no season split and is read as Season 1 continuous); the old form
    keeps its 'N posts outside S3 ignored' line."""
    if mapper is not None and mapper.warning:
        return mapper.warning, True
    if mapper is not None:
        return page_report(mapper, entries, rows, ignored, sonarr)
    return planner.out_of_season_note(src.kind, len(ignored), target_season(src)), False


def offset_hints(pages) -> list:
    """pages: [(src, mapper, entries)] of ONE per-page show. Pairs the season pages' posts with each absolute page's
    posts by date -> [(src, (offset, agreeing, paired))] for the absolute pages whose dates point at another offset.
    Never applied: the caller logs seasons.suggestion_note and the GUI shows it in Find show."""
    from donghua import seasons
    season_posts = []
    for src, pm, entries in pages:
        if pm is None or pm.season == seasons.ABSOLUTE:
            continue
        for e in entries:
            p = planner.classify_entry(e)[0]
            se = pm(p.episode) if p.kind == "episode" else None
            if se and e.post_date:
                season_posts.append((e.post_date, *se))
    out = []
    for src, pm, entries in pages:
        if pm is None or pm.season != seasons.ABSOLUTE or not pm.amap or pm.starts is not None:
            continue
        posts = [(e.post_date, p.episode) for e in entries
                 if e.post_date and (p := planner.classify_entry(e)[0]).kind == "episode"]
        hint = seasons.suggest_offset_by_date(season_posts, posts, pm.amap, current=src.episode_offset)
        if hint:
            out.append((src, hint))
    return out


def entry_posts(entries, mapper=None, offset: int = 0) -> list:
    """[(post date, number)] of the episode posts of one page: number + offset, or (mapper given) the post's mapped
    season-local episode. Posts without a date or a number are left out."""
    out = []
    for e in entries:
        p = planner.classify_entry(e)[0]
        if not e.post_date or p.kind != "episode" or p.episode is None:
            continue
        if mapper is None:
            out.append((e.post_date, p.episode + offset))
        elif (se := mapper(p.episode)) is not None:
            out.append((e.post_date, se[1]))
    return out


def season_start_hints(pages) -> list:
    """pages: [(src, mapper, entries)] of ONE per-page show after a scan. Every absolute page's posts are matched by
    date against the season pages of the scan (seasons.match_season_starts) -> [(src, results, notes)]. notes: a
    match that disagrees with the mapping in use (API list or saved starts - which still applies), the saved starts
    against the API list, and (no mapping at all) the suggestion. Nothing is ever applied here."""
    from donghua import seasons
    refs = [(seasons.ref_label(src.kind, pm.season), pm.season, entry_posts(entries, pm))
            for src, pm, entries in pages if pm is not None and isinstance(pm.season, int) and pm.season >= 1]
    out = []
    for src, pm, entries in pages:
        if pm is None or pm.season != seasons.ABSOLUTE:
            continue
        res = seasons.match_season_starts(entry_posts(entries, offset=pm.offset), refs) if refs else {}
        notes = []
        if pm.source == seasons.SOURCE_MANUAL:
            notes += seasons.cross_check_notes(src.kind, res, "saved season starts", starts=pm.starts)
            for s, st in sorted((pm.starts or {}).items()):
                api = seasons.amap_start(pm.amap, s)
                if api is not None and api != st:
                    notes.append(f"{src.kind}: saved season starts put Season {s} at episode {st}, {pm.api_source} "
                                 f"say {api} - saved season starts used")
        elif pm.source:
            notes += seasons.cross_check_notes(src.kind, res, pm.source, amap=pm.amap)
        else:
            notes += [seasons.starts_suggestion_note(src.kind, r) if r.ok else seasons.start_text(src.kind, r)
                      for _s, r in sorted(res.items())]
        out.append((src, res, notes))
    return out


def downloaded_seasons(hist, series: str, staged=(), tmdb_series=None) -> dict:
    """Without Sonarr (per-page show): {season: (episodes downloaded or staged, episodes | None)}. Counted from the
    app's own history (history.json, by series) plus `staged` {(season, episode)} (this scan's staged rows); the
    episode count is TMDB's when known."""
    import re
    have = set(staged or ())
    prefix = series.casefold() + "|"
    for k in ((getattr(hist, "data", None) or {}).get("episodes") or {}):
        m = re.match(r"S(\d+)E(\d+)$", k[len(prefix):]) if k.startswith(prefix) else None
        if m:
            have.add((int(m.group(1)), int(m.group(2))))
    totals = {s.number: int(s.episodes or 0) or None for s in getattr(tmdb_series, "seasons", None) or ()}
    out = {}
    for s in {s for s, _e in have} | set(totals):
        out[s] = (sum(1 for x, _e in have if x == s), totals.get(s))
    return out


# ---- Find show: episode LIST pages for the season-start date match ----------------------------------------------
def list_cache_name(kind: str, url: str) -> str:
    """Work file of one fetched episode list page (the cached series JSON reused by later matches)."""
    import hashlib
    return f"list_{kind}_{hashlib.sha1(url.encode('utf-8')).hexdigest()[:12]}.json"


def list_fetch_plan(absolute, refs) -> list:
    """The episode list pages a season-start match reads, in order: the absolute pages, then the ticked season pages,
    then the found-but-unticked season pages - at most ONE page per season per site (a ticked page wins).
    absolute: [{kind, url}]; refs: [{kind, url, season, ticked}] -> [page dict]."""
    out, seen, urls = [], set(), set()
    for p in absolute:
        if (p["kind"], p["url"]) not in urls:
            urls.add((p["kind"], p["url"]))
            out.append(p)
    for p in sorted(refs, key=lambda p: not p.get("ticked")):
        key = (p["kind"], p["season"])
        if key in seen or (p["kind"], p["url"]) in urls:
            continue
        seen.add(key)
        urls.add((p["kind"], p["url"]))
        out.append(p)
    return out


def list_entries(ser, kind: str) -> list:
    """Series JSON (worker `series`) -> [planner.Entry] with the post dates (no episode page is involved)."""
    return [planner.Entry(p["url"].rstrip("/").rsplit("/", 1)[-1], p["title"], None, i, source=kind, post_url=p["url"],
                          post_date=p.get("date") or "") for i, p in enumerate((ser or {}).get("posts") or (), 1)]


def budget_note(kind, n, budget) -> str:
    """Scan-log / status line for the episode pages the request budget cut off ('' when none)."""
    return f"{kind}: {n} episode {'page' if n == 1 else 'pages'} not fetched: request budget ({budget})" if n else ""


def run_site_probe(env, kind, items, tag=""):
    """One `worker site-probe` call on `items` -> {id: result} ({} when it wrote nothing). tag keeps the work file
    names of concurrent calls apart (v7.16 per-host probe calls: '_ok.ru')."""
    inp, out = f"{kind}_probe_in{tag}.json", f"{kind}_probe{tag}.json"
    jdump(inp, items)
    if os.path.isfile(os.path.join(_work(), out)):
        os.remove(os.path.join(_work(), out))
    worker(env, "site-probe", f"/work/{inp}", f"/work/{out}")
    return jload(out) if os.path.isfile(os.path.join(_work(), out)) else {}


def assemble_probe(mirrors, tried, rl, all_mode, upload_date=""):
    """The worker's site-probe result of one item rebuilt from per-mirror `tried` entries (cached and/or fresh),
    walking the mirrors in try order exactly like container/worker.py cmd_site_probe: the first passing mirror wins;
    all_mode keeps listing the rest (each with pass/url), an alt_only mirror is never the winner. `pass` is
    recomputed from the sizes with the current rule."""
    r = {"mirror": "", "url": "", "has_1080": False, "max_height": None, "duration": None,
         "upload_date": "", "subs_en": False, "tried": {}}
    for m in mirrors:
        v = tried.get(m["key"])
        if v is None:
            continue
        if "error" in v:
            r["tried"][m["key"]] = {"error": v["error"]}
            continue
        sizes = [list(x) for x in v.get("sizes") or []]
        ok = any(quality.passes(w, h, rl) for w, h in sizes)
        ent: dict = {"sizes": sizes}
        if all_mode:
            ent.update({"pass": ok, "url": v.get("url") or m["ytdlp_url"], "duration": v.get("duration"),
                        "subs_en": bool(v.get("subs_en"))})
        r["tried"][m["key"]] = ent
        if all_mode and (r["mirror"] or m.get("alt_only")):
            continue
        top = max((h for _, h in sizes), default=0)
        if r["max_height"] is None or top > r["max_height"]:
            r["max_height"], r["duration"] = top, v.get("duration")
            r["upload_date"] = v.get("upload_date") or upload_date or ""
        if ok:
            r.update(mirror=m["key"], url=m["ytdlp_url"], has_1080=True, duration=v.get("duration"),
                     subs_en=bool(v.get("subs_en")))
            if not all_mode:
                break
    return r


def cached_probe(env, kind, items, priority, cfg, cache=None, fresh=False, runner=None):
    """v7.16 probe step of one site source -> {id: site-probe result}. A mirror with a fresh cache entry (exact
    ytdlp_url) is NOT sent to the worker; only the others are probed (`runner(kind, items)` when given - the GUI's
    per-host probe lanes - else one `worker site-probe` call). Fresh good probes go back into the cache; errors
    never do. fresh=True ("Rescan fresh"): the cache is not read, but it is refreshed. cache=None: old behaviour."""
    from donghua.probecache import age_text
    need, have = [], {}
    for it in items:
        ct, todo, cut = {}, [], False
        for m in it["mirrors"]:
            hit = None if fresh or cache is None else cache.get(m["ytdlp_url"])
            if hit:
                v, age = hit
                ct[m["key"]] = {**v, "url": m["ytdlp_url"], "_age": age}
                rl_ok = any(quality.passes(w, h, cfg.min_1080_rule) for w, h in v.get("sizes") or [])
                if rl_ok and not it.get("all") and not m.get("alt_only"):
                    cut = True                   # first-pass mode: a cached winner ends the item, later mirrors not needed
            elif not cut:
                todo.append(m)
        if ct:
            have[it["id"]] = ct
            say(f"    [cache] {it['id'][:50]}: {', '.join(key_text(k) for k in ct)} "
                f"{age_text(max(v['_age'] for v in ct.values()))}")
        if todo:
            need.append({**it, "mirrors": todo})
    n_cached = sum(1 for it in items if it["id"] in have and not any(x["id"] == it["id"] for x in need))
    say(f"    probing mirrors ({', '.join(priority)}) for {len(need)} episode(s) ..."
        + (f" ({n_cached} from the probe cache)" if n_cached else ""))
    pr = (runner(kind, need) if runner else run_site_probe(env, kind, need)) if need else {}
    out = {}
    for it in items:
        ct, wr = have.get(it["id"], {}), pr.get(it["id"])
        w = wr or {}
        for k, v in (w.get("tried") or {}).items():   # store the fresh good probes (never the errors)
            m = next((x for x in it["mirrors"] if x["key"] == k), None)
            if cache is not None and m and "duration" in v:   # all-mode entries carry duration/subs (GUI scans)
                up = v.get("upload_date") or (w.get("upload_date") if w.get("mirror") == k else "")
                cache.put(m["ytdlp_url"], {**v, "upload_date": up})
            elif cache is not None and m and "sizes" in v and w.get("mirror") == k:   # first-pass mode: the winner
                cache.put(m["ytdlp_url"], {**v, "pass": True, "duration": w.get("duration"),
                                           "subs_en": w.get("subs_en"), "upload_date": w.get("upload_date")})
        if wr is None and not ct:
            continue
        if not ct and runner is None:
            out[it["id"]] = wr                    # nothing cached: the worker's own result, verbatim (old path)
            continue
        tried = {**{k: {x: y for x, y in v.items() if x != "_age"} for k, v in ct.items()}, **((wr or {}).get("tried") or {})}
        out[it["id"]] = assemble_probe(it["mirrors"], tried, cfg.min_1080_rule, bool(it.get("all")),
                                       (wr or {}).get("upload_date", ""))
    if cache is not None:
        cache.save()
    return out


def site_entries(env, kind, src, cfg, series_title, skip, only, all_mirrors=False, wanted=None, later=None,
                 notes=None, cache=None, fresh=False, probe_runner=None, mapper=None):
    """animexin / animekhor / lmanime / animekill / donghuastream: series page -> episode posts -> labeled mirrors -> probe on the
    usable mirrors. All traffic runs in the worker with a >=1.5 s gap and a request budget.
    The posts are filtered to this source's season and wanted episodes (wanted: Sonarr's {(s, e): title} when
    known; later: soft check, those episodes are fetched last) BEFORE any episode page is fetched, so the
    budget (source_budget: max_page_requests, or the source's own) is never spent on other seasons, numbers below 1 or done episodes.
    all_mirrors (GUI): probe every usable mirror, not only up to the first pass, and fill Entry.alts.
    mapper (per-page seasons, page_mapper): the filter runs on each post's mapped (season, episode).
    -> [Entry] (probe fields filled) or None on failure."""
    from donghua.sources import animekhor
    if worker(env, "series", kind, src.playlist_url, f"/work/{kind}_series.json", "5", str(cfg.request_delay)) != 0:
        say("    series page read failed (see messages above).")
        return None
    ser = jload(f"{kind}_series.json")
    if ser.get("blocked"):
        say(f"    SOURCE STOPPED for this run ({kind}): {ser['blocked']}")
        say("    No retry, other sources continue.")
        return None
    tag = SITE_TAGS.get(kind, kind)
    budget = source_budget(cfg, kind)
    entries = [planner.Entry(p["url"].rstrip("/").rsplit("/", 1)[-1], p["title"], None, i, source=kind,
                             post_url=p["url"], label=f"{tag}:{p['number']}", post_date=p.get("date") or "")
               for i, p in enumerate(ser["posts"], 1)]
    ids = probe_ids(entries, src, cfg, series_title, skip, only, wanted=wanted,
                    season=None if getattr(src, "per_page", False) else src.season + src.season_offset,
                    later=later, mapper=mapper)
    by_id = {e.id: e for e in entries}
    say(f"    '{ser['heading']}': {len(entries)} posts; fetching {len(ids)} episode pages ...")
    if not ids:
        return entries
    jdump(f"{kind}_pages_in.json", {"urls": [by_id[i].post_url for i in ids], "delay": cfg.request_delay,
                                    "max": max(0, budget - ser.get("requests", 1)),
                                    # lmanime: the ambiguous-label server sub-pages are fetched when accepted, and for the
                                    # GUI (all_mirrors) so their rows can be listed (locked, never staged)
                                    "ambiguous": bool(cfg.accept_ambiguous_sub_label) or all_mirrors})
    pages_file = f"{kind}_pages.json"
    if os.path.isfile(os.path.join(_work(), pages_file)):
        os.remove(os.path.join(_work(), pages_file))
    worker(env, "pages", kind, f"/work/{kind}_pages_in.json", f"/work/{pages_file}")
    pages = jload(pages_file) if os.path.isfile(os.path.join(_work(), pages_file)) else {}
    # notes (a list, when given) receives the budget line too: GUI status line, CLI summary
    cut = {i for i in ids if "request budget" in ((pages.get(by_id[i].post_url) or {}).get("error") or "")}
    note = budget_note(kind, len(cut), budget)
    if note:
        say("    " + note)
        if notes is not None:
            notes.append(note)
    priority = src.mirrors or cfg.mirror_priority
    items, labels, langs, order = [], {}, {}, {}
    for i in ids:
        e, pg = by_id[i], pages.get(by_id[i].post_url)
        if not pg or pg["error"]:
            e.probe_error = (f"page not fetched: request budget ({budget})" if i in cut
                             else (pg or {}).get("error") or "page not fetched")
            continue
        if pg["title"] and kind in ("animekhor", "animekill"):
            e.title = pg["title"]            # the post heading is authoritative (animekill: carries "(Short Drama)")
        ms = [animekhor.Mirror(**m) for m in pg["mirrors"]]
        usable, why = animekhor.select_mirrors(ms, priority, cfg.accept_ambiguous_sub_label)
        ordered = animekhor.ordered_mirrors(ms, priority)
        # GUI: ambiguous-label mirrors (MULTI SUB ...) are probed too so their row shows the real quality, but they
        # are sent `alt_only` - never the winner; a passing one is tickable by hand (confirm), never ticked by default
        amb = [m for m in ordered if m.lang in ("all", "unknown") and m not in usable] if all_mirrors else []
        if why:                               # enabled hosts exist but none is labeled English: never staged
            e.non_english, e.probe_error = True, why
            if not amb:
                continue
        elif not usable:
            e.max_height = 0
            e.probe_error = "no enabled mirror; page offers " + ",".join(sorted({m.host for m in ms}))
            continue
        keys = mirror_keys(ordered)           # numbered over ALL enabled mirrors of the page
        its = []
        for m in usable + amb:
            key = keys[id(m)]
            labels[(i, key)] = m.label
            langs[(i, key)] = m.lang
            its.append({"key": key, "host": m.host, "ytdlp_url": m.ytdlp_url, **({"alt_only": True} if m in amb else {})})
        order[i] = [keys[id(m)] for m in ordered]
        items.append({"id": i, "mirrors": its, "referer": origin(by_id[i].post_url), **({"all": True} if all_mirrors else {})})
    # compilations/extras found by the page heading need no probe
    items = [it for it in items if animekhor.classify_post(by_id[it["id"]].title).kind == "episode"]
    if items:
        pr = cached_probe(env, kind, items, priority, cfg, cache=cache, fresh=fresh, runner=probe_runner)
        for it in items:
            e, r = by_id[it["id"]], pr.get(it["id"])
            if not r:
                e.probe_error = "mirror probe did not run"
                continue
            e.upload_date = r["upload_date"]
            e.has_1080, e.max_height, e.duration = r["has_1080"], r["max_height"], r["duration"]
            e.mirror, e.mirror_url = r["mirror"].split("#")[0], r["url"]
            e.mirror_disp = key_text(r["mirror"]) if "#" in r["mirror"] else ""
            e.mirror_label = labels.get((it["id"], r["mirror"]), "")
            e.subs = "soft-en" if r.get("subs_en") else "hardsub-unverified"
            e.tried = {k: ("error: " + v["error"] if "error" in v else quality.fmt_sizes([tuple(x) for x in v["sizes"]]))
                       for k, v in r["tried"].items()}
            if not e.non_english:                 # a page of only ambiguous mirrors keeps its own reason
                e.probe_error = "" if r["has_1080"] else "; ".join(f"{key_text(k)}: {v}" for k, v in e.tried.items())
            if all_mirrors:
                e.alts = mirror_alts(r, {k: (labels.get((it["id"], k), ""), langs.get((it["id"], k), "unknown"))
                                         for k in r["tried"]}, order=order.get(it["id"], ()))
    return entries


def mirror_stats(entries):
    """{host: Counter(probed/pass/below/error)} from the probe summaries of one source."""
    out = {}
    for e in entries:
        for key, val in e.tried.items():
            host = key.split("#")[0]
            c = out.setdefault(host, Counter())
            c["probed"] += 1
            if val.startswith("error"):
                c["error"] += 1
            elif e.has_1080 and e.mirror == host:
                c["pass"] += 1
            else:
                c["below-1080"] += 1
    return out
