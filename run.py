"""donghua-dl orchestrator: plan -> (confirm) -> download, all YouTube traffic through Gluetun/AirVPN.

STAGE ONLY. Sonarr is used for read-only GETs (series + episode titles). Nothing is imported.

    python run.py --dry-run                    metadata only, print the plan
    python run.py                              plan, ask "Download N new episodes? [y/N]", download
    python run.py --yes --only S03E01          non-interactive, restricted to listed episodes
    python run.py --offline-titles ...         Sonarr unavailable: stage with placeholder title "TBA"
"""
from __future__ import annotations

import argparse
import glob
import ipaddress
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from collections import Counter

from donghua import naming, netmode, planner, quality, settings as settings_mod, subspref
from donghua.history import History
from donghua.sonarr import Sonarr, SonarrError

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "cache")
WORK = os.path.join(CACHE, "work")
SUBCHECK = os.path.join(CACHE, "subcheck")
COMPOSE = netmode.compose_command(HERE, netmode.DEFAULT_VPN, netmode.DEFAULT_FLARESOLVERR)   # apply_net() re-points it
IP_SERVICES = ("https://api.ipify.org", "https://ipv4.icanhazip.com", "https://v4.ident.me")
VPN_HEALTHY_TIMEOUT = "180"
VIDEO_EXTS = (".mkv", ".mp4", ".webm", ".avi")


def say(msg: str = "") -> None:
    print(msg, flush=True)


def read_env_value(name: str) -> str:
    p = os.path.join(HERE, ".env")
    if os.path.isfile(p):
        for line in open(p, encoding="utf-8"):
            if line.startswith(name + "="):
                return line.split("=", 1)[1].strip()
    return ""


def host_real_ip():
    for url in IP_SERVICES:
        try:
            with urllib.request.urlopen(url, timeout=10) as r:
                return str(ipaddress.ip_address(r.read(64).decode().strip()))
        except Exception:
            continue
    return None


def compose(*args, env=None, quiet=False) -> int:
    kw = {"stdout": subprocess.DEVNULL, "stderr": subprocess.STDOUT} if quiet else {}
    return subprocess.call([*COMPOSE, *args], env=env, **kw)


def apply_net(cfg) -> dict:
    """v7.23: point COMPOSE at the compose files cfg's `vpn` / `flaresolverr` need (netmode.compose_files).
    -> the environment values compose and the worker read (DONGHUA_VPN_MODE, VPN_CONTAINER, ...)."""
    global COMPOSE
    COMPOSE = netmode.compose_command(HERE, cfg.vpn, cfg.flaresolverr)
    return netmode.compose_env(cfg.vpn, cfg.vpn_container, cfg.flaresolverr)


def running_now(names) -> set:
    """Names of those containers that are running right now (read-only `docker inspect`, never raises)."""
    out = set()
    for n in names:
        try:
            p = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", n],
                               capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            continue
        if p.returncode == 0 and p.stdout.strip() == "true":
            out.add(n)
    return out


def stack_up(compose_fn, cfg, env, running=None) -> tuple:
    """v7.23: `compose up -d --wait` for the services the options need (netmode.up_services). Only the services that
    were NOT running before are recorded as started by us. compose_fn(*args) -> exit code.
    -> (exit code, [service names this call started]); nothing to start -> (0, [])."""
    services = netmode.up_services(cfg.vpn, cfg.flaresolverr)
    if not services:
        return 0, []
    names = netmode.container_names(cfg.vpn, cfg.flaresolverr)
    already = (running or running_now)(names.values())
    rc = compose_fn("up", "-d", "--wait", "--wait-timeout", VPN_HEALTHY_TIMEOUT, *services)
    return rc, [s for s in services if names[s] not in already]


def stack_down(compose_fn, started) -> None:
    """v7.23: stop and remove ONLY the services stack_up recorded as started here. Never `compose down` (that would
    also take containers the user started, orphans included)."""
    if started:
        compose_fn("stop", *started)
        compose_fn("rm", "-f", *started)


def worker(env, *args) -> int:
    return compose("run", "--rm", "--no-deps", "downloader", *args, env=env)


def jload(name):
    with open(os.path.join(WORK, name), encoding="utf-8") as f:
        return json.load(f)


def jdump(name, obj):
    with open(os.path.join(WORK, name), "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)


def staged_on_disk(staging: str, series: str, season: int, episode: int) -> bool:
    d = os.path.join(staging, naming.season_dir(series, season))
    prefix = f"{naming.clean(series)} - S{season:02d}E{episode:02d} - "
    return any(f.startswith(prefix) and f.lower().endswith(VIDEO_EXTS)
               for f in (os.listdir(d) if os.path.isdir(d) else []))


def make_checks(hist, staging, claimed):
    """-> (done, skip). done: the episode is already known (shared history by video id or by episode, or a staged
    file on disk). skip: done OR already planned by an earlier source of this run (claimed) - no probing for those."""
    def done(series, s, e, vid):
        return (hist.has_video(vid) or hist.has_episode(series, s, e)
                or staged_on_disk(staging, series, s, e))

    def skip(series, s, e, vid):
        return done(series, s, e, vid) or (series.casefold(), s, e) in claimed
    return done, skip


def sonarr_owned(sonarr, series_id, say_fn=None) -> set:
    """v7.16: {(season, episode)} that already have a file in Sonarr (GET /api/v3/episode via the existing client,
    hasFile). Sonarr down / not configured -> empty set and one log line; never raises."""
    if sonarr is None or series_id is None:
        return set()
    try:
        rows = sonarr.episode_rows(series_id)
    except Exception as exc:      # noqa: BLE001 - SonarrError or anything odd: the scan goes on, staged-only skip
        (say_fn or say)(f"NOTE: Sonarr episode files unavailable ({type(exc).__name__}): skipping staged episodes only.")
        return set()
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


def probe_ids(entries, src, cfg, series_title, skip, only, wanted=None, season=None, later=None):
    """Entry ids worth a page fetch / probe, filtered BEFORE any request: single wanted episodes (number +
    offsets >= 1, in `season` when given, in Sonarr's `wanted` {(s, e): title} when known) whose S/E is not
    done/claimed, restricted by --only; not-yet-covered episodes first (see planner.ids_to_probe)."""
    args = (entries, src.season, src.season_offset, src.episode_offset, cfg.min_minutes, cfg.max_minutes)
    site_cap = site_max_minutes(cfg)
    ids = planner.ids_to_probe(*args, skip, series_title, wanted=wanted, season=season, later=later,
                               site_max_min=site_cap)
    if only:
        held = {}
        _, groups = planner.classify_entries(*args, site_max_min=site_cap, held=held)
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
    shown) but is always locked."""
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
            lock = f"locked: ambiguous subs ({label_word(label)} label)"
            a.update(status="non-english", reason=f"{q} - {lock}" if q else lock,
                     tip=f"{name}: ambiguous mirror label '{label}' - never staged"
                         + (f"; probe error: {v['error']}" if "error" in v else ""))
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
                    "tip": f"{key_text(key)}: {why} '{label}' - never staged"})
    if order:                                         # rows follow the page's mirror order
        pos = {k: n for n, k in enumerate(order)}
        out.sort(key=lambda a: pos.get((a["mirror_disp"] or a["mirror"]).replace(" #", "#"), len(pos)))
    return out


def youtube_entries(flat, src):
    """worker `flat` items -> [Entry]. A search-spec source (no playlist) keeps only the hits naming the show."""
    entries = [planner.Entry(i["id"], i["title"], i["duration"], i["index"]) for i in flat]
    return planner.search_entries(entries, src.search) if src.search and not src.playlist_url else entries


# short id prefix of a site post in the plan ("amx:12")
SITE_TAGS = {"animexin": "amx", "animekhor": "ak", "lmanime": "lm", "animekill": "akl", "donghuastream": "dhs"}


def source_budget(cfg, kind) -> int:
    """v7.22: episode-page request budget of one site source (`<kind>_request_budget`, else request_budget)."""
    return cfg.budget(kind) if hasattr(cfg, "budget") else cfg.max_page_requests


def target_season(src):
    """The one season a site series page serves (build_plan target_season); None for YouTube (titles say it)."""
    return src.season + src.season_offset if src.kind in settings_mod.SITE_KINDS else None


def budget_note(kind, n, budget) -> str:
    """Scan-log / status line for the episode pages the request budget cut off ('' when none)."""
    return f"{kind}: {n} episode {'page' if n == 1 else 'pages'} not fetched: request budget ({budget})" if n else ""


def run_site_probe(env, kind, items, tag=""):
    """One `worker site-probe` call on `items` -> {id: result} ({} when it wrote nothing). tag keeps the work file
    names of concurrent calls apart (v7.16 per-host probe calls: '_ok.ru')."""
    inp, out = f"{kind}_probe_in{tag}.json", f"{kind}_probe{tag}.json"
    jdump(inp, items)
    if os.path.isfile(os.path.join(WORK, out)):
        os.remove(os.path.join(WORK, out))
    worker(env, "site-probe", f"/work/{inp}", f"/work/{out}")
    return jload(out) if os.path.isfile(os.path.join(WORK, out)) else {}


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
                 notes=None, cache=None, fresh=False, probe_runner=None):
    """animexin / animekhor / lmanime / animekill / donghuastream: series page -> episode posts -> labeled mirrors -> probe on the
    usable mirrors. All traffic runs in the VPN container with a >=1.5 s gap and a request budget.
    The posts are filtered to this source's season and wanted episodes (wanted: Sonarr's {(s, e): title} when
    known; later: soft check, those episodes are fetched last) BEFORE any episode page is fetched, so the
    budget (source_budget: max_page_requests, or the source's own) is never spent on other seasons, numbers below 1 or done episodes.
    all_mirrors (GUI): probe every usable mirror, not only up to the first pass, and fill Entry.alts.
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
                             post_url=p["url"], label=f"{tag}:{p['number']}")
               for i, p in enumerate(ser["posts"], 1)]
    ids = probe_ids(entries, src, cfg, series_title, skip, only, wanted=wanted,
                    season=src.season + src.season_offset, later=later)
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
    if os.path.isfile(os.path.join(WORK, pages_file)):
        os.remove(os.path.join(WORK, pages_file))
    worker(env, "pages", kind, f"/work/{kind}_pages_in.json", f"/work/{pages_file}")
    pages = jload(pages_file) if os.path.isfile(os.path.join(WORK, pages_file)) else {}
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
        # are sent `alt_only` - never the winner, never tickable (accept_ambiguous_sub_label is untouched)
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


def main() -> int:
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(errors="replace")
        except Exception:
            pass
    ap = argparse.ArgumentParser()
    ap.add_argument("--settings", default=os.path.join(HERE, "settings.ini"))
    ap.add_argument("--dry-run", action="store_true", help="print the plan, download nothing")
    ap.add_argument("--fresh", action="store_true", help="v7.16: ignore the probe cache for this run (and refresh it)")
    ap.add_argument("--yes", action="store_true", help="skip the confirmation prompt")
    ap.add_argument("--offline-titles", action="store_true",
                    help="allow staging with episode title 'TBA' when Sonarr is unavailable")
    ap.add_argument("--only", action="append", default=[], metavar="SxxEyy", help="download only these episodes")
    ap.add_argument("--source", help="REQUIRED (v7.10): the [source:<name>] section(s) to scan and/or source kinds "
                                     "(comma list), e.g. jade-dynasty-s3 or donghuastream")
    ap.add_argument("--subs", choices=subspref.MODES, default=None,
                    help="v7.19 subtitle preference (default: settings.ini [general] subs_preference, else any). "
                         "soft-only / hard-only skip the mirrors of the other kind (count: skipped-subs); soft-only "
                         "also deletes a download without an English soft track. The prefer modes only change "
                         "the GUI's default pick (the CLI plans one mirror per episode).")
    ap.add_argument("--add-source", action="append", default=[], metavar="KIND=URL[@EPISODE_OFFSET]",
                    help="in memory only (settings.ini is not written): add a site series page to the ONE "
                         "section named with --source, tried after its configured sources")
    opts = ap.parse_args()

    cfg = settings_mod.load(opts.settings)
    subs_mode = opts.subs or cfg.subs_preference      # v7.19
    bad = unknown_sources(cfg.sources, opts.source)
    if not bad and opts.add_source:
        try:
            for a in settings_mod.add_sources(cfg, opts.source, opts.add_source):
                say(f"NOTE: in-memory source for '{a.name}': {a.kind} (episode_offset {a.episode_offset})")
        except ValueError as exc:
            bad = str(exc)
    if bad:                                   # before anything touches the network or the VPN
        say("ERROR: " + bad)
        return 2
    if not cfg.sources:                       # no show configured: exit 0 before any VPN/docker/network work
        say(settings_mod.NO_SHOWS_MESSAGE)
        return 0
    if not (opts.source or "").strip():       # v7.10: never scan every configured/remembered show by default
        names = list(dict.fromkeys(s.name for s in cfg.sources))
        say("ERROR: --source <section> is required (nothing is scanned unless you name it). "
            f"Available sections: {', '.join(names)}")
        return 2
    # private values live in .env (git-ignored), not in settings.ini
    cfg.sonarr_url = read_env_value("SONARR_URL") or cfg.sonarr_url
    from donghua import appsettings    # v7.12: the Settings dialog value wins
    staging = appsettings.staging_override(HERE) or read_env_value("DONGHUA_STAGING_DIR") or cfg.staging_dir
    staging = os.path.normpath(staging if os.path.isabs(staging) else os.path.join(HERE, staging))
    only = {o.upper() for o in opts.only}
    if subs_mode != "any":                    # v7.19 (any: output unchanged)
        say(f"Subs preference: {subspref.LABELS[subs_mode]}"
            + (" - the CLI plans one mirror per episode, so this only changes the GUI's default pick"
               if subspref.is_prefer(subs_mode) else ""))
    for sub in ("", "work"):
        os.makedirs(os.path.join(CACHE, sub), exist_ok=True)
    if not os.path.isfile(os.path.join(HERE, ".env")):
        say("ERROR: .env is missing. Run `python setup_env.py` once.")
        return 1

    # ---- Sonarr (read-only GET) ----
    key = read_env_value("SONARR_API_KEY")
    if key and not cfg.sonarr_url:
        say("NOTE: SONARR_URL is empty (set it in .env) - no real titles available.")
        key = ""
    sonarr = Sonarr(cfg.sonarr_url, key) if key else None
    if not key:
        say("NOTE: SONARR_API_KEY is empty in .env - no real titles available.")
    sources = select_sources(cfg.sources, opts.source)
    sdata, owned_by, said = {}, {}, []
    for src in sources:
        sdata[src.name], owned_by[src.name] = None, set()
        if sonarr:
            try:
                ser = sonarr.find_series(src.series)
                sdata[src.name] = (ser["title"], sonarr.episode_titles(ser["id"]), sonarr.seasons(ser))
                say(f"Sonarr: '{ser['title']}' (id {ser['id']}), seasons {sdata[src.name][2]}")
            except SonarrError as exc:
                say(f"WARNING: Sonarr unavailable for '{src.series}': {exc}")
                continue
            # v7.16 skip-owned (GET /api/v3/episode hasFile); unavailable -> ONE line, staged-only skip
            owned_by[src.name] = sonarr_owned(sonarr, ser["id"], lambda m: said or (said.append(m), say(m)))
    can_stage = all(v is not None for v in sdata.values()) or opts.offline_titles
    if not can_stage and not opts.dry_run:
        say("Sonarr data is unavailable: showing the PLAN ONLY, nothing will be downloaded.")
        say("(Use --offline-titles to stage with placeholder title 'TBA'.)")
    plan_only = opts.dry_run or not can_stage

    hist = History(os.path.join(CACHE, "history.json"))
    from donghua.probecache import ProbeCache      # v7.16: host-side probe cache (cache/probe_cache.json)
    pcache = ProbeCache(os.path.join(CACHE, "probe_cache.json"), cfg.probe_cache_days, say)

    # ---- VPN ----
    net_env = apply_net(cfg)                    # v7.23: compose files + env from [network] vpn / flaresolverr
    if cfg.vpn == "none":
        say("\n" + netmode.BANNER_TEXT)
        say("[1] vpn = none: no VPN and no leak check.")
        real_ip = ""
    else:
        say("\n[1] Detecting host's real public IP ...")
        real_ip = host_real_ip()
        if not real_ip:
            say("    could not reach any IP service - aborting (leak check impossible).")
            return 1
        say(f"    host real IP: {real_ip}")
    cookies = cfg.cookies_file if cfg.cookies_file and os.path.isfile(cfg.cookies_file) else os.path.join(CACHE, "cookies.txt")
    if not os.path.isfile(cookies):
        open(cookies, "w").close()
    os.makedirs(staging, exist_ok=True)
    os.makedirs(SUBCHECK, exist_ok=True)
    env = dict(os.environ, STAGING_DIR=staging, REAL_IP=real_ip, COOKIES_FILE=cookies, MIN_1080_RULE=cfg.min_1080_rule,
               **net_env)
    stats = Counter()
    per_source = {k: Counter() for k in settings_mod.KINDS}
    mstats = {}
    claimed = {}    # (series, season, episode) -> source kind that already planned it in this run
    notes = []      # per-source summary lines: posts outside the season, pages cut off by the request budget
    all_jobs = []   # (row, source, series_title)
    rc = 0
    started = []    # v7.23: the services THIS run brought up; only these are stopped at the end
    say("[2] Building the downloader image" + ("." if cfg.vpn == "none" else " and bringing up the VPN ..."))
    try:
        if compose("build", "--quiet", "downloader", env=env) != 0:
            say("    image build failed")
            return 1
        rc_up, started = stack_up(lambda *a: compose(*a, env=env), cfg, env)
        if rc_up != 0:
            if cfg.vpn == "gluetun":
                say("    Gluetun did not become healthy. Last log lines:")
                subprocess.call(["docker", "logs", "--tail", "25", "donghua-gluetun"])
            else:
                say("    a container did not become healthy (see the messages above).")
            return 1
        if cfg.vpn != "none":
            say("    VPN is healthy." if cfg.vpn == "gluetun" else f"    using the network of container '{cfg.vpn_container}'.")

        for src in sources:   # settings.ini order = try order per episode: the first source that can serve it wins
            sd = sdata.get(src.name)
            series_title = sd[0] if sd else src.series
            eps = sd[1] if sd else None
            if not sd and src.series.isdigit():
                say("    numeric seriesId needs Sonarr; skipping this source.")
                continue

            done, skip = make_checks(hist, staging, claimed)
            owned = owned_check(owned_by.get(src.name) or set(), series_title)
            skip = or_checks(skip, owned)          # v7.16: owned in Sonarr -> no page fetch, no probe

            if src.kind in settings_mod.SITE_KINDS:
                say(f"\n[3] Source '{src.name}' ({src.kind}): reading the series page through the VPN ...")
                entries = site_entries(env, src.kind, src, cfg, series_title, skip, only, wanted=eps, notes=notes,
                                       cache=pcache, fresh=opts.fresh)
                if entries is None:
                    stats["errors"] += 1
                    continue
                probe = {}
            else:
                say(f"\n[3] Source '{src.name}' (youtube): reading playlist through the VPN ...")
                if worker(env, "flat", src.yt_target, "/work/flat.json") != 0:
                    say("    playlist read failed (see messages above).")
                    stats["errors"] += 1
                    continue
                entries = youtube_entries(jload("flat.json"), src)
                ids = probe_ids(entries, src, cfg, series_title, skip, only, wanted=eps)
                say(f"    {len(entries)} entries; probing formats of {len(ids)} candidate videos ...")
                probe = {}
                if ids:
                    jdump("ids.json", ids)
                    worker(env, "probe", "/work/ids.json", "/work/probe.json")
                    if os.path.isfile(os.path.join(WORK, "probe.json")):
                        probe = jload("probe.json")
            for e in entries:
                p = probe.get(e.id)
                if p:
                    e.probe_error = p.get("error", "")
                    e.upload_date = p.get("upload_date", "")
                    e.has_1080 = bool(p.get("has_1080"))
                    e.max_height = p.get("max_height")
                    e.duration = e.duration or p.get("duration")
            rows = planner.build_plan(entries, series=series_title, default_season=src.season,
                                      season_offset=src.season_offset, episode_offset=src.episode_offset,
                                      min_min=cfg.min_minutes, max_min=cfg.max_minutes, sonarr_eps=eps,
                                      done_check=done, allow_fallback=cfg.allow_fallback,
                                      target_season=target_season(src), ignored=(ignored := []),
                                      owned_check=owned, site_max_min=site_max_minutes(cfg))
            note = planner.out_of_season_note(src.kind, len(ignored), target_season(src))
            if note:
                say("    " + note)
                notes.append(note)
            subs_skip(rows, subs_mode, stats, per_source[src.kind])     # v7.19: before the claims
            apply_claims(rows, series_title, src.kind, claimed)
            print_plan(rows, f"{src.name} [{src.kind}]")
            if src.kind != "youtube":
                for host, c in mirror_stats(entries).items():
                    mstats[(src.kind, host)] = mstats.get((src.kind, host), Counter()) + c
            for r in rows:
                if r.status == "dup-skipped":
                    say(f"    [dedupe] dropped {r.entry.id} ({fmt_dur(r.entry.duration)}) for S{r.season:02d}E{r.episode:02d}: {r.reason}")
                if r.status == planner.HELD:                # v7.18: never silent - one line per held episode
                    line = duration_note(src.kind, r)
                    say("    " + line)
                    notes.append(line)
                key = {"dup-skipped": "skipped-duplicate", "compilation": "skipped-compilation",
                       "extra": "skipped-extra", planner.HELD: "skipped-duration",
                       planner.SUBS_SKIPPED: None}.get(r.status, r.status)
                if key is None:                  # v7.19: counted once by subs_skip as skipped-subs
                    continue
                stats[key] += 1
                per_source[src.kind][key] += 1
            for r in rows:
                se = f"S{r.season:02d}E{r.episode:02d}" if r.season is not None and r.episode is not None else ""
                if r.status == "new" and (not only or se in only):
                    all_jobs.append((r, src, series_title))
                elif r.status == planner.HELD and se in only:     # v7.18: --only S02E01 names it: opt-in
                    all_jobs.append((r, src, series_title))
                    claimed.setdefault((series_title.casefold(), r.season, r.episode), src.kind)

        n = len(all_jobs)
        say(f"\nPlan summary: {n} new episode(s) to download.")
        if plan_only or n == 0:
            say("Nothing to download." if n == 0 else "Plan only - not downloading.")
        else:
            go = opts.yes
            if not go:
                try:
                    go = input(f"Download {n} new episodes? [y/N] ").strip().lower() in ("y", "yes")
                except EOFError:
                    go = False
            if go:
                jobs = []
                for r, src, st in all_jobs:
                    e = r.entry
                    job = {"id": e.id, "height": cfg.height, "fallback": cfg.allow_fallback,
                           "subs": cfg.subtitles, "dest_dir": f"/staging/{r.target.rsplit('/', 1)[0]}",
                           "base": r.target.rsplit("/", 1)[1]}
                    job.update(subs_job_fields(subs_mode, cfg.subtitles))     # v7.19
                    job["rule"] = cfg.min_1080_rule
                    if e.source in settings_mod.SITE_KINDS:
                        job["url"] = e.mirror_url
                        if e.mirror == "ok.ru":       # a Referer breaks dailymotion; ok.ru is fine with it
                            job["referer"] = origin(e.post_url) or None
                    jobs.append(job)
                jdump("jobs.json", jobs)
                if os.path.isfile(os.path.join(WORK, "results.json")):
                    os.remove(os.path.join(WORK, "results.json"))
                say("\n[4] Downloading (inside the VPN namespace) ...")
                try:
                    rc = worker(env, "download", "/work/jobs.json", "/work/results.json")
                except KeyboardInterrupt:
                    say("    interrupted")
                    rc = 130
                res = {x["id"]: x for x in jload("results.json")} if os.path.isfile(os.path.join(WORK, "results.json")) else {}
                for r, src, st in all_jobs:
                    x = subspref.enforce(res.get(r.entry.id), subs_mode, staging)   # v7.19: soft-only guard
                    if x and x["ok"]:
                        hist.record(st, r.season, r.episode, r.entry.id, x["path"], time.strftime("%Y-%m-%d %H:%M:%S"),
                                    source=r.entry.source, mirror=r.entry.mirror, subs=x.get("subs", ""),
                                    mirror_label=r.entry.mirror_label)
                        say(f"    OK S{r.season:02d}E{r.episode:02d} via {r.source_mirror} [{r.entry.mirror_label}] "
                            f"{x.get('size', '')} subs={x.get('subs', '')}"
                            + (f"  subcheck image: {os.path.join(SUBCHECK, os.path.basename(x['subcheck']))}" if x.get("subcheck") else ""))
                        stats["downloaded"] += 1
                        per_source[r.entry.source]["downloaded"] += 1
                    elif x and x.get("no1080"):   # ffprobe says the file is not 1080p: deleted, reported, not an error
                        stats["no-1080p"] += 1
                        per_source[r.entry.source]["no-1080p"] += 1
                        say(f"    NO-1080P {r.entry.id} S{r.season:02d}E{r.episode:02d} via {r.source_mirror}: {x['error']}")
                    else:
                        stats["errors"] += 1
                        say(f"    ERROR {r.entry.id} S{r.season:02d}E{r.episode:02d}: {(x or {}).get('error') or 'no result (leak guard/abort?)'}")
            else:
                say("Cancelled - nothing downloaded.")
        if rc not in (0, 130) and not stats["errors"]:
            stats["errors"] += 1
    finally:
        if started:
            say("\nStopping the containers this run started ...")
            stack_down(lambda *a: compose(*a, env=env, quiet=True), started)

    say("\n" + "=" * 60)
    say("Summary")
    for k in ("downloaded", "staged", "skipped-duplicate", "skipped-compilation", "skipped-extra",
              "skipped-duration", "skipped-subs", "no-1080p", "non-english", "unmatched", "no-info", "errors"):
        if k == "skipped-subs" and subs_mode in ("any", "prefer-soft", "prefer-hard"):
            continue                       # v7.19: only the only-modes skip anything (any: summary unchanged)
        say(f"  {k:<20} {stats[k]}")
    for kind, c in per_source.items():
        if c:
            say(f"  [{kind}] " + ", ".join(f"{k} {v}" for k, v in sorted(c.items())))
    for (kind, host), c in sorted(mstats.items()):
        say(f"  [{kind}/{host}] " + ", ".join(f"{k} {v}" for k, v in sorted(c.items())))
    for note in notes:
        say(f"  {note}")
    say(f"  quality rule: {cfg.min_1080_rule}")
    say(f"  staging folder: {staging}")
    say("  Review the files, then import in Sonarr yourself (see README).")
    say("=" * 60)
    return 1 if stats["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
