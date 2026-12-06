"""donghua-dl CLI (standalone build): plan -> (confirm) -> download, on the normal connection, no Docker.

    donghua-dl-cli --update-tools             download yt-dlp, ffmpeg, ffprobe, deno (once, then to update them)
    donghua-dl-cli --source NAME --dry-run    metadata only, print the plan
    donghua-dl-cli --source NAME              plan, ask "Download N new episodes? [y/N]", download

Everything lives in the standalone home folder (lite/paths.py). A hidden `worker ...` subcommand is how the standalone build runs
its downloader (lite/worker_host.py): the same binary, started as a separate process.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from collections import Counter

if not getattr(sys, "frozen", False):      # run as a script from source: the project folder must be importable
    _ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if _ROOT not in sys.path:
        sys.path.insert(0, _ROOT)

from donghua import planner, runcore, seasons, settings as settings_mod, subspref  # noqa: E402
from donghua.history import History  # noqa: E402
from donghua.runcore import (apply_claims, duration_note, fmt_dur, jdump, jload, make_checks, mirror_stats,  # noqa: E402
                             or_checks, origin, owned_check, print_plan, probe_ids, select_sources, site_entries,
                             site_max_minutes, sonarr_owned, subs_job_fields, subs_skip, target_season,
                             unknown_sources, youtube_entries)
from lite import config, paths, tools, worker_host  # noqa: E402

def say(msg: str = "") -> None:
    print(msg, flush=True)


def call_worker(env, *args) -> int:
    """runcore's worker: `<this binary> worker <args>` as a child process (output goes straight to our console)."""
    return subprocess.call(worker_host.command(*args), env=env)


def _container_dir() -> str:
    return os.path.join(worker_host.project_root(), "container")


def run_worker(argv) -> int:
    """The hidden `worker` subcommand: the shared container/worker.py, with the yt-dlp zipapp on sys.path first."""
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:      # noqa: BLE001
            pass
    try:
        tools.ensure_ytdlp_on_path()
    except tools.ToolError:
        pass                   # commands that need yt-dlp say so below; the page-only ones run without it
    except ImportError as exc:
        print(f"ERROR: yt-dlp could not be loaded ({exc})", flush=True)
    if not getattr(sys, "frozen", False) and os.path.isdir(_container_dir()) and _container_dir() not in sys.path:
        sys.path.insert(0, _container_dir())
    import worker as worker_mod            # container/worker.py (not a package; the frozen build bundles it)
    try:
        return worker_mod.main(list(argv))
    except ModuleNotFoundError as exc:
        print(f"ERROR: {exc.name} is missing - press Get tools / run donghua-dl-cli --update-tools", flush=True)
        return 1


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="donghua-dl-cli", description="donghua-dl (standalone build): plan, confirm, download.")
    ap.add_argument("--settings", default=None, help="settings file (default: <home>/settings.ini)")
    ap.add_argument("--dry-run", action="store_true", help="print the plan, download nothing")
    ap.add_argument("--fresh", action="store_true", help="ignore the probe cache for this run (and refresh it)")
    ap.add_argument("--yes", action="store_true", help="skip the confirmation prompt")
    ap.add_argument("--offline-titles", action="store_true",
                    help="accepted and ignored: episode titles are optional here, files without one are named "
                         "'Show - S01E12'")
    ap.add_argument("--only", action="append", default=[], metavar="SxxEyy", help="download only these episodes")
    ap.add_argument("--source", help="REQUIRED: the [source:<name>] section(s) to scan and/or source kinds "
                                     "(comma list), e.g. jade-dynasty-s3 or donghuastream")
    ap.add_argument("--subs", choices=subspref.MODES, default=None,
                    help="subtitle preference (default: settings.ini [subtitles] subs_preference, else any). "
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
    ap.add_argument("--update-tools", action="store_true",
                    help="download or update yt-dlp, ffmpeg, ffprobe and deno, then exit (works without a config)")
    return ap


def update_tools_command() -> int:
    try:
        res = tools.update_tools(progress=say)
    except tools.ToolError as exc:
        say(f"ERROR: {exc}")
        return 1
    say(res["ejs"])
    still = tools.missing()
    if still:
        say(f"ERROR: still missing: {', '.join(still)}")
        return 1
    say("All tools are installed.")
    return 0


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "worker":              # hidden: not in --help
        return run_worker(argv[1:])
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(errors="replace")
        except Exception:      # noqa: BLE001
            pass
    opts = build_parser().parse_args(argv)
    if opts.update_tools:
        return update_tools_command()

    home = paths.home()
    settings_file = opts.settings or paths.settings_path()
    if not os.path.isfile(settings_file):
        if opts.settings and os.path.abspath(opts.settings) != os.path.abspath(paths.settings_path()):
            say(f"ERROR: settings file not found: {settings_file}")
            return 2
        config.ensure_home()
        config.ensure_default_config(settings_file)
        say(f"Created a default config at {settings_file}.")
        say("No show is configured yet: run the GUI (donghua-dl) and use Find show, or add a "
            f"[source:<name>] section to {settings_file} (see the README, section \"Settings\"), then run this again with --source <name>.")
        return 0
    config.ensure_home()
    runcore.HERE, runcore.CACHE = home, paths.cache_dir()
    runcore.WORK, runcore.SUBCHECK = paths.work_dir(), paths.subcheck_dir()
    runcore.bind(worker=lambda: call_worker, say=lambda: say, work=lambda: runcore.WORK)

    cfg = settings_mod.load(settings_file)
    cfg.vpn, cfg.flaresolverr = "none", "off"
    if opts.allow_ambiguous_subs:
        cfg.accept_ambiguous_sub_label = True
    subs_mode = opts.subs or cfg.subs_preference
    bad = unknown_sources(cfg.sources, opts.source)
    if not bad and opts.add_source:
        try:
            for a in settings_mod.add_sources(cfg, opts.source, opts.add_source):
                say(f"NOTE: in-memory source for '{a.name}': {a.kind} (episode_offset {a.episode_offset})")
        except ValueError as exc:
            bad = str(exc)
    if bad:
        say("ERROR: " + bad)
        return 2
    if not cfg.sources:
        say(settings_mod.NO_SHOWS_MESSAGE)
        return 0
    if not (opts.source or "").strip():
        names = list(dict.fromkeys(s.name for s in cfg.sources))
        say("ERROR: --source <section> is required (nothing is scanned unless you name it). "
            f"Available sections: {', '.join(names)}")
        return 2
    msg = tools.missing_text()
    if msg:
        say(f"ERROR: {msg}")
        return 1

    from donghua import appsettings
    cfg.sonarr_url = runcore.read_env_value("SONARR_URL") or cfg.sonarr_url
    staging = appsettings.staging_override(home) or runcore.read_env_value("DONGHUA_STAGING_DIR") or cfg.staging_dir
    staging = os.path.normpath(staging if os.path.isabs(staging) else os.path.join(home, staging))
    only = {o.upper() for o in opts.only}
    if subs_mode != "any":
        say(f"Subs preference: {subspref.LABELS[subs_mode]}"
            + (" - the CLI plans one mirror per episode, so this only changes the GUI's default pick"
               if subspref.is_prefer(subs_mode) else ""))

    # ---- Sonarr: optional. Nothing Sonarr-related runs or is printed unless a URL AND a key are configured ----
    sonarr, key = None, runcore.read_env_value("SONARR_API_KEY")
    if cfg.sonarr_url and key:
        from donghua.sonarr import Sonarr
        sonarr = Sonarr(cfg.sonarr_url, key)
    elif cfg.sonarr_url:
        say("NOTE: SONARR_URL is set but there is no SONARR_API_KEY in .env - Sonarr is not used.")
    sources = select_sources(cfg.sources, opts.source)
    sdata, owned_by, said, rows_by = {}, {}, [], {}
    for src in sources:
        sdata[src.name], owned_by[src.name] = None, set()
        if sonarr:
            from donghua.sonarr import SonarrError
            try:
                ser = sonarr.find_series(src.series)
                sdata[src.name] = (ser["title"], sonarr.episode_titles(ser["id"]), sonarr.seasons(ser))
                say(f"Sonarr: '{ser['title']}' (id {ser['id']}), seasons {sdata[src.name][2]}")
            except SonarrError as exc:
                say(f"WARNING: Sonarr unavailable for '{src.series}': {exc}")
                continue
            rows_by[src.name] = []                     # per-page seasons: the same rows map absolute numbers
            owned_by[src.name] = sonarr_owned(sonarr, ser["id"], lambda m: said or (said.append(m), say(m)),
                                              rows_out=rows_by[src.name])
    plan_only = opts.dry_run

    hist = History(os.path.join(runcore.CACHE, "history.json"))
    from donghua.probecache import ProbeCache
    pcache = ProbeCache(os.path.join(runcore.CACHE, "probe_cache.json"), cfg.probe_cache_days, say)

    cookies = cfg.cookies_file if cfg.cookies_file and os.path.isfile(cfg.cookies_file) \
        else os.path.join(runcore.CACHE, "cookies.txt")
    if not os.path.isfile(cookies):
        open(cookies, "w").close()
    for d in (staging, runcore.WORK, runcore.SUBCHECK):
        os.makedirs(d, exist_ok=True)
    env = dict(os.environ, DONGHUA_LITE="1", DONGHUA_WORK=runcore.WORK, DONGHUA_STAGING=staging,
               DONGHUA_SUBCHECK=runcore.SUBCHECK, COOKIES_FILE=cookies, DONGHUA_COOKIES=cookies,
               MIN_1080_RULE=cfg.min_1080_rule, PYTHONIOENCODING="utf-8", PYTHONUTF8="1",
               **tools.tools_env(), **worker_host.env_extra())
    stats = Counter()
    per_source = {k: Counter() for k in settings_mod.KINDS}
    mstats = {}
    claimed = {}
    notes = []
    pages = []      # per-page seasons: (source, mapper, entries) for the post-date offset suggestion
    all_jobs = []
    rc = 0

    for src in sources:      # settings.ini order = try order per episode: the first source that can serve it wins
        sd = sdata.get(src.name)
        series_title = sd[0] if sd else src.series
        eps = sd[1] if sd else None
        if not sd and src.series.isdigit():
            say("    numeric seriesId needs Sonarr; skipping this source.")
            continue
        done, skip = make_checks(hist, staging, claimed)
        owned = owned_check(owned_by.get(src.name) or set(), series_title)
        skip = or_checks(skip, owned)
        mapper = runcore.source_mapper(src, rows_by.get(src.name), runcore.CACHE, say,   # per-page seasons (else None)
                                       refs=runcore.has_season_pages(sources, src))

        if src.kind in settings_mod.SITE_KINDS:
            say(f"\n[1] Source '{src.name}' ({src.kind}): reading the series page ...")
            entries = site_entries(env, src.kind, src, cfg, series_title, skip, only, wanted=eps, notes=notes,
                                   cache=pcache, fresh=opts.fresh, mapper=mapper)
            if entries is None:
                stats["errors"] += 1
                continue
            probe = {}
        else:
            say(f"\n[1] Source '{src.name}' (youtube): reading playlist ...")
            if call_worker(env, "flat", src.yt_target, "/work/flat.json") != 0:
                say("    playlist read failed (see messages above).")
                stats["errors"] += 1
                continue
            entries = youtube_entries(jload("flat.json"), src)
            ids = probe_ids(entries, src, cfg, series_title, skip, only, wanted=eps)
            say(f"    {len(entries)} entries; probing formats of {len(ids)} candidate videos ...")
            probe = {}
            if ids:
                jdump("ids.json", ids)
                call_worker(env, "probe", "/work/ids.json", "/work/probe.json")
                if os.path.isfile(os.path.join(runcore.WORK, "probe.json")):
                    probe = jload("probe.json")
        for e in entries:
            p = probe.get(e.id)
            if p:
                e.probe_error = p.get("error", "")
                e.upload_date = p.get("upload_date", "")
                e.has_1080 = bool(p.get("has_1080"))
                e.max_height = p.get("max_height")
                e.duration = e.duration or p.get("duration")
        titles = runcore.tmdb_titles(runcore.CACHE, src) if eps is None else None
        rows = planner.build_plan(entries, series=series_title, default_season=src.season,
                                  season_offset=src.season_offset, episode_offset=src.episode_offset,
                                  min_min=cfg.min_minutes, max_min=cfg.max_minutes, sonarr_eps=eps,
                                  done_check=done, allow_fallback=cfg.allow_fallback,
                                  target_season=target_season(src), ignored=(ignored := []),
                                  owned_check=owned, site_max_min=site_max_minutes(cfg),
                                  titles=titles or None, untitled=True, mapper=mapper)
        note, warn = runcore.plan_note(src, mapper, entries, rows, ignored, eps is not None)
        if note:
            say("    " + ("WARNING: " if warn else "") + note)
            notes.append(("WARNING: " if warn else "") + note)
        if mapper is not None:
            pages.append((src, mapper, entries))
        subs_skip(rows, subs_mode, stats, per_source[src.kind])
        apply_claims(rows, series_title, src.kind, claimed)
        print_plan(rows, f"{src.name} [{src.kind}]")
        if src.kind != "youtube":
            for host, c in mirror_stats(entries).items():
                mstats[(src.kind, host)] = mstats.get((src.kind, host), Counter()) + c
        for r in rows:
            if r.status == "dup-skipped":
                say(f"    [dedupe] dropped {r.entry.id} ({fmt_dur(r.entry.duration)}) for S{r.season:02d}E{r.episode:02d}: {r.reason}")
            if r.status == planner.HELD:
                line = duration_note(src.kind, r)
                say("    " + line)
                notes.append(line)
            key = {"dup-skipped": "skipped-duplicate", "compilation": "skipped-compilation",
                   "extra": "skipped-extra", planner.HELD: "skipped-duration",
                   planner.SUBS_SKIPPED: None}.get(r.status, r.status)
            if key is None:
                continue
            stats[key] += 1
            per_source[src.kind][key] += 1
        for r in rows:
            se = f"S{r.season:02d}E{r.episode:02d}" if r.season is not None and r.episode is not None else ""
            if r.status == "new" and (not only or se in only):
                all_jobs.append((r, src, series_title))
            elif r.status == planner.HELD and se in only:
                all_jobs.append((r, src, series_title))
                claimed.setdefault((series_title.casefold(), r.season, r.episode), src.kind)

    for src, hint in runcore.offset_hints(pages):          # per-page seasons: suggested, never applied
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
                job.update(subs_job_fields(subs_mode, cfg.subtitles))
                job["rule"] = cfg.min_1080_rule
                if e.source in settings_mod.SITE_KINDS:
                    job["url"] = e.mirror_url
                    if e.mirror == "ok.ru":       # a Referer breaks dailymotion; ok.ru is fine with it
                        job["referer"] = origin(e.post_url) or None
                jobs.append(job)
            jdump("jobs.json", jobs)
            if os.path.isfile(os.path.join(runcore.WORK, "results.json")):
                os.remove(os.path.join(runcore.WORK, "results.json"))
            say("\n[2] Downloading ...")
            try:
                rc = call_worker(env, "download", "/work/jobs.json", "/work/results.json")
            except KeyboardInterrupt:
                say("    interrupted")
                rc = 130
            res = ({x["id"]: x for x in jload("results.json")}
                   if os.path.isfile(os.path.join(runcore.WORK, "results.json")) else {})
            for r, src, st in all_jobs:
                x = subspref.enforce(res.get(r.entry.id), subs_mode, staging)
                if x and x["ok"]:
                    hist.record(st, r.season, r.episode, r.entry.id, x["path"], time.strftime("%Y-%m-%d %H:%M:%S"),
                                source=r.entry.source, mirror=r.entry.mirror, subs=x.get("subs", ""),
                                mirror_label=r.entry.mirror_label)
                    say(f"    OK S{r.season:02d}E{r.episode:02d} via {r.source_mirror} [{r.entry.mirror_label}] "
                        f"{x.get('size', '')} subs={x.get('subs', '')}"
                        + (f"  subcheck image: {os.path.join(runcore.SUBCHECK, os.path.basename(x['subcheck']))}"
                           if x.get("subcheck") else ""))
                    stats["downloaded"] += 1
                    per_source[r.entry.source]["downloaded"] += 1
                elif x and x.get("no1080"):
                    stats["no-1080p"] += 1
                    per_source[r.entry.source]["no-1080p"] += 1
                    say(f"    NO-1080P {r.entry.id} S{r.season:02d}E{r.episode:02d} via {r.source_mirror}: {x['error']}")
                else:
                    stats["errors"] += 1
                    say(f"    ERROR {r.entry.id} S{r.season:02d}E{r.episode:02d}: {(x or {}).get('error') or 'no result'}")
        else:
            say("Cancelled - nothing downloaded.")
    if rc not in (0, 130) and not stats["errors"]:
        stats["errors"] += 1

    say("\n" + "=" * 60)
    say("Summary")
    for k in ("downloaded", "staged", "skipped-duplicate", "skipped-compilation", "skipped-extra",
              "skipped-duration", "skipped-subs", "no-1080p", "non-english", "unmatched", "no-info", "errors"):
        if k == "skipped-subs" and subs_mode in ("any", "prefer-soft", "prefer-hard"):
            continue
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
    if sonarr:
        say("  Review the files, then import in Sonarr yourself.")
    say("=" * 60)
    return 1 if stats["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
