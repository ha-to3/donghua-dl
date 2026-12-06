"""donghua-dl orchestrator: plan -> (confirm) -> download, all YouTube traffic through Gluetun/AirVPN.

STAGE ONLY. Sonarr is used for read-only GETs (series + episode titles). Nothing is imported.

    python run.py --dry-run                    metadata only, print the plan
    python run.py                              plan, ask "Download N new episodes? [y/N]", download
    python run.py --yes --only S03E01          non-interactive, restricted to listed episodes
    python run.py --offline-titles ...         Sonarr unavailable: stage with placeholder title "TBA"

The Docker-free helpers (plan printing, probing, site_entries, ...) live in donghua/runcore.py and are re-exported
here, so `run.site_entries` etc. keep existing; runcore reaches run.worker / run.say / run.WORK through hooks.
"""
from __future__ import annotations

import argparse
import ipaddress
import os
import subprocess
import sys
import time
import urllib.request
from collections import Counter

from donghua import naming, netmode, planner, quality, runcore, seasons, settings as settings_mod, subspref   # noqa: F401
from donghua.history import History
from donghua.runcore import (SITE_TAGS, VIDEO_EXTS, _split_names, apply_claims, assemble_probe, budget_note,   # noqa: F401
                             cached_probe, duration_note, fmt_dur, jdump, jload, key_text, label_word, make_checks,
                             mirror_alts, mirror_keys, mirror_stats, origin, or_checks, owned_check, print_plan,
                             probe_ids, quality_summary, run_site_probe, select_sources, short_error, site_entries,
                             site_max_minutes, source_budget, sonarr_owned, staged_on_disk, subs_job_fields,
                             subs_skip, target_season, unknown_sources, youtube_entries)
from donghua.sonarr import Sonarr, SonarrError

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(HERE, "cache")
WORK = os.path.join(CACHE, "work")
SUBCHECK = os.path.join(CACHE, "subcheck")
COMPOSE = netmode.compose_command(HERE, netmode.DEFAULT_VPN, netmode.DEFAULT_FLARESOLVERR)   # apply_net() re-points it
IP_SERVICES = ("https://api.ipify.org", "https://ipv4.icanhazip.com", "https://v4.ident.me")
VPN_HEALTHY_TIMEOUT = "180"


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


def install_hooks() -> None:
    """runcore reaches worker / say / WORK of THIS module at call time (so patch.object(run, "worker", ...) and the GUI
    engine's re-pointing work). gui.engine.Engine calls it again in case a lite engine bound its own hooks."""
    runcore.bind(worker=lambda: worker, say=lambda: say, work=lambda: WORK)


if __name__ in ("run", "__main__"):     # not for a second copy loaded under another name (tests)
    install_hooks()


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
    ap.add_argument("--allow-ambiguous-subs", action="store_true",
                    help="for this run only: also use mirrors whose label does not say English (MULTI SUB, All Sub); "
                         "same as accept_ambiguous_sub_label = true in settings.ini [subtitles]. Their subtitles may "
                         "be another language or missing.")
    opts = ap.parse_args()

    cfg = settings_mod.load(opts.settings)
    if opts.allow_ambiguous_subs:
        cfg.accept_ambiguous_sub_label = True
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
    sdata, owned_by, said, rows_by = {}, {}, [], {}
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
            rows_by[src.name] = []                     # per-page seasons: the same rows map absolute numbers
            owned_by[src.name] = sonarr_owned(sonarr, ser["id"], lambda m: said or (said.append(m), say(m)),
                                              rows_out=rows_by[src.name])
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
    pages = []      # per-page seasons: (source, mapper, entries) for the post-date offset suggestion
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
            mapper = runcore.source_mapper(src, rows_by.get(src.name), CACHE, say,   # per-page seasons (else None)
                                           refs=runcore.has_season_pages(sources, src))

            if src.kind in settings_mod.SITE_KINDS:
                say(f"\n[3] Source '{src.name}' ({src.kind}): reading the series page through the VPN ...")
                entries = site_entries(env, src.kind, src, cfg, series_title, skip, only, wanted=eps, notes=notes,
                                       cache=pcache, fresh=opts.fresh, mapper=mapper)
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
                                      owned_check=owned, site_max_min=site_max_minutes(cfg), mapper=mapper)
            note, warn = runcore.plan_note(src, mapper, entries, rows, ignored, eps is not None)
            if note:
                say("    " + ("WARNING: " if warn else "") + note)
                notes.append(("WARNING: " if warn else "") + note)
            if mapper is not None:
                pages.append((src, mapper, entries))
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

        for src, hint in runcore.offset_hints(pages):      # per-page seasons: suggested, never applied
            line = seasons.suggestion_note(src.kind, hint)
            say("    " + line)
            notes.append(line)
        for _src, _res, lines in runcore.season_start_hints(pages):     # season starts by post date: notes only
            for line in lines:
                say("    " + line)
                notes.append(line)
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
