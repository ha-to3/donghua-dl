"""Qt-free backend of the GUI, the part both builds share (no Docker, no compose, no VPN code).

`EngineCore` holds config loading, show selection, the scan (parallel lanes + merge), Find show, TMDB, saving a pick,
one download, and the settings / Sonarr / import methods. Two subclasses add the rest:
  gui.engine.Engine       Docker build: compose worker containers, VPN bring-up, leak guard (self.run = the run module)
  lite.engine.LiteEngine  lite build: the worker is a local process, no VPN (self.run = donghua.runcore)
`self.run` is the one attribute that provides site_entries, make_checks, jload, read_env_value, WORK, CACHE, ...

Unlike the CLI, a GUI scan keeps every found source/mirror of an episode (all-mirror probe, planner alternatives):
the try-order winner starts ticked, the passing alternatives are tickable (one tick per episode, see model.set_tick).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from donghua import appsettings, envfile, subspref
from gui import model
from gui.progress import ScanProgress


class EngineError(Exception):
    """A scan / queue step failed in a way the user should read (shown in the status line, never a dialog)."""


class ScanCancelled(EngineError):
    """v7.16: the user cancelled the scan (every source stopped, no worker container left running)."""


class DownloadCancelled(EngineError):
    """v7.20: the user cancelled the download queue (every running worker stopped, no new one starts)."""


class _NoLock:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


_NOLOCK = _NoLock()


def _flags() -> int:
    return 0x08000000 if os.name == "nt" else 0       # CREATE_NO_WINDOW: no console flash from the windowed exe


@dataclass
class ScanResult:
    items: list
    can_stage: bool
    stats: Counter = field(default_factory=Counter)


class EngineCore:
    lite = False                 # the lite engine sets True: titles optional, no Sonarr notes, no VPN wording
    via = " through the VPN"     # log wording of the network path; the lite engine uses ""

    def __init__(self, home: str):
        self.home = home
        self.settings_path = os.path.join(self.home, "settings.ini")
        from donghua.settings import DISCOVERED_NAME
        self.discovered_path = os.path.join(self.home, DISCOVERED_NAME)
        self.cfg = None
        self.selection: str | None = None   # v7.10: the ONE [source:<name>] section the user selected (None at launch)
        self.staging = ""
        self.env: dict | None = None
        self.jobs: dict = {}               # row_id -> (planner Row, Source, series_title)
        self.scan_notes: list = []         # last scan: per-source summary lines (shown in the status line)
        self.scan_seasons = None           # last scan of a per-page show: {season: (with file, episodes)}; else None
        self.scan_warnings: list = []      # last scan of a per-page show: pages that gave zero rows
        self.offset_hints: dict = {}       # per-page shows: {(kind, page url): (offset, agreeing, paired)} (Find show)
        self.scan_downloaded = None        # per-page show without Sonarr: {season: (downloaded, episodes | None)}
        self.start_hints: dict = {}        # absolute pages: {(kind, page url): {season: seasons.SeasonStart}} (Find show)
        self._mappers: dict = {}
        self._pages: list = []
        self.hist = None
        self.log = lambda msg: None
        self.on_vpn = lambda provider, connected, leak_ok: None
        self.line_hook = None              # called with every worker output line (legacy; downloads use a per-call callback)
        self.progress = ScanProgress()     # v7.9: scan progress model (fed by worker lines + scan() stage calls)
        self.on_progress = None            # called with a progress snapshot dict (from the scan thread)
        self.connected = False
        self.leak_ok = None
        self.vpn_mode = "none"
        self.provider = "unknown"
        # v7.16 parallel scan: per-site / per-host locks, cancel flag, the running worker processes (for cancel)
        self._cancel = threading.Event()
        self._tl = threading.local()       # .src: the source a lane thread works for (progress routing)
        self._locks: dict = {}
        self._locks_guard = threading.Lock()
        self._prog_lock = threading.RLock()
        self._procs: dict = {}             # Popen -> worker name ('' for a call without one)
        self._proc_lock = threading.Lock()
        self._seq = 0
        # v7.20 parallel downloads. Thread safety: every download runs in its own queue worker thread and touches only
        # its own job/result files, its own worker name and its own line callback. The shared state is
        # `_dl_names` / `_procs` / `_seq` (under `_proc_lock`), `_dl_staged` / `_job_seq` (under `_dl_lock`),
        # per-episode locks from `_lock()` and `hist` (internally locked). `_dl_cancel` is separate from the scan's
        # `_cancel`, so cancelling one never stops the other.
        self._dl_cancel = threading.Event()
        self._dl_names: set = set()        # names of the running download workers
        self._dl_lock = threading.Lock()
        self._dl_staged: set = set()       # dedupe keys (episode id / target path) staged during this queue
        self._job_seq = 0
        self.lane_starts: list = []        # (monotonic, source name) when each lane began (tests / diagnostics)

    # ---- hooks the subclasses fill in ----
    def _apply_net(self, cfg) -> None:
        """Called by load_config with the loaded settings (Docker: compose files + VPN mode; lite: forces no VPN)."""

    def _prepare_env(self) -> None:
        raise NotImplementedError

    def bring_up_vpn(self) -> None:
        """Docker: image build, VPN, leak guard. Lite: nothing to do."""

    def _rm_containers(self, names) -> None:
        """Docker: force-remove named worker containers. Lite: nothing (the process is terminated)."""

    def _emit_vpn(self) -> None:
        self.on_vpn(self.provider, self.connected, self.leak_ok)

    # ---- config ----
    def load_config(self) -> None:
        from donghua import settings as settings_mod
        r = self.run
        cfg = settings_mod.load(self.settings_path)
        cfg.sonarr_url = r.read_env_value("SONARR_URL") or cfg.sonarr_url      # same override rule as run.py
        # v7.12: the Settings dialog's staging folder (app_settings.json) wins over .env DONGHUA_STAGING_DIR and settings.ini
        staging = appsettings.staging_override(self.home) or r.read_env_value("DONGHUA_STAGING_DIR") or cfg.staging_dir
        self.staging = os.path.normpath(staging if os.path.isabs(staging) else os.path.join(self.home, staging))
        self.cfg = cfg
        self._apply_net(cfg)
        for sub in ("", "work"):
            os.makedirs(os.path.join(r.CACHE, sub), exist_ok=True)

    def save_subs_preference(self, mode: str) -> None:
        """v7.19: the toolbar "Subs" choice -> settings.ini [general] subs_preference (the one key the GUI writes;
        every other line and comment stays as it is). The loaded cfg follows, so downloads use it at once."""
        from donghua import settings as settings_mod
        settings_mod.save_subs_preference(self.settings_path, mode)
        if self.cfg is not None:
            self.cfg.subs_preference = mode

    def parallel_downloads(self) -> int:
        """v7.20: how many downloads a queue runs at once (settings.ini [general] max_parallel_downloads, 1..5)."""
        return int(getattr(self.cfg, "max_parallel_downloads", 2) or 1)

    def save_parallel_downloads(self, n: int) -> int:
        """v7.20: the main window's spin box -> settings.ini [general] max_parallel_downloads (same one-line writer
        as the Subs choice). The loaded cfg follows; the next queue uses it (a running queue keeps its own N)."""
        from donghua import settings as settings_mod
        n = settings_mod.save_parallel_downloads(self.settings_path, n)
        if self.cfg is not None:
            self.cfg.max_parallel_downloads = n
        return n

    def default_sources(self) -> tuple:
        """Kinds of the SELECTED show only (v7.10); () while nothing is selected."""
        return model.default_sources(model.section_sources(self.cfg.sources, self.selection))

    # ---- v7.10 selection: scanning only ever uses the section the user selected in this session ----
    def recent(self) -> list:
        from donghua import discovered
        return model.recent_entries(self.cfg.sources, discovered.sections(self.discovered_path))

    def select(self, section: str | None) -> str:
        """Select ONE show+season (a section name from recent()) or None. -> its label ('' for None)."""
        if section is None:
            self.selection = None
            return ""
        section = section.removeprefix("source:")
        src = model.section_sources(self.cfg.sources, section)
        if not src:
            raise EngineError(f"unknown show section '{section}'")
        self.selection = section
        return model.source_label(src[0])

    def selection_label(self) -> str:
        src = model.section_sources(self.cfg.sources, self.selection)
        return model.source_label(src[0]) if src else ""

    def forget(self, section: str) -> bool:
        """Drop a remembered pick from shows_discovered.ini (never touches settings.ini); a forgotten selection
        is deselected."""
        from donghua import discovered
        ok = discovered.forget(self.discovered_path, f"source:{section}")
        self.load_config()
        if self.selection == section and not model.section_sources(self.cfg.sources, section):
            self.selection = None
        return ok

    def remembered(self, tmdb_id, season: int | None = None, title: str = "") -> dict:
        from donghua import discovered
        return discovered.remembered(self.discovered_path, tmdb_id, season, title)

    # ---- worker output ----
    def _stream(self, cmd: list, line_cb, name: str = "", cancel: threading.Event | None = None) -> int:
        p = subprocess.Popen(cmd, env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, creationflags=_flags())
        with self._proc_lock:
            self._procs[p] = name
        if cancel is not None and cancel.is_set():       # cancelled between the flag check and the start: stop it now
            try:
                p.terminate()
            except OSError:
                pass
            self._rm_containers([name] if name else [])
        try:
            tail = ""
            while True:
                chunk = p.stdout.read1(4096)
                if not chunk:
                    break
                lines, tail = model.split_lines(tail + chunk.decode("utf-8", "replace"))
                for ln in lines:
                    line_cb(ln)
            if tail.strip():
                line_cb(tail)
            return p.wait()
        finally:
            with self._proc_lock:
                self._procs.pop(p, None)

    def _say(self, msg: str = "") -> None:
        self.log(msg)
        self._progress(msg)

    def _progress(self, line: str | None = None, call: str | None = None, args: tuple = ()) -> None:
        """Feed the progress model (a worker / run.py line, or a stage call by name) and publish a snapshot.
        Lines are routed to the source of the calling lane thread (v7.16). Never raises: progress is cosmetic."""
        try:
            tl = getattr(self, "_tl", None)
            with getattr(self, "_prog_lock", None) or _NOLOCK:
                if call:
                    getattr(self.progress, call)(*args)
                else:
                    self.progress.feed(self._probe_line(line or ""), getattr(tl, "src", None))
                snap = self.progress.snapshot()
            if self.on_progress:
                self.on_progress(snap)
        except Exception:      # noqa: BLE001
            pass

    _PROBE_N = re.compile(r"^\[probe\]\s+(\d+)/(\d+)\b")

    def _probe_line(self, line: str) -> str:
        """v7.16: a lane probes host by host (several worker calls); its '[probe] n/t' lines are renumbered over the
        whole source ("probing 5/27") so the progress bar does not restart per host."""
        off = getattr(getattr(self, "_tl", None), "probe_off", None)
        if off is None:
            return line
        m = self._PROBE_N.match(line.strip())
        if not m:
            return line
        return f"[probe] {off + int(m[1])}/{self._tl.probe_total}" + line.strip()[m.end():]

    def _on_line(self, line: str, hook=None) -> None:
        """hook: v7.20 per-call callback of the worker call that produced `line` (never another call's)."""
        self._progress(line)
        verdict = model.parse_leak_line(line)
        if verdict is not None:
            self.leak_ok = verdict
            self._emit_vpn()
        if self.line_hook:
            self.line_hook(line)
        if hook:
            hook(line)
        if model.parse_progress(line) is None and not model.is_dlprogress(line):   # progress spam stays out of the status line
            self.log(line.strip())

    # ---- v7.20 download cancel ----
    def begin_downloads(self) -> None:
        """A download queue starts: forget the previous queue's cancel flag and staged keys."""
        self._dl_cancel.clear()
        with self._dl_lock:
            self._dl_staged.clear()

    def cancel_downloads(self) -> None:
        """Stop every running download from any thread: no new worker starts, the running worker processes are
        terminated (Docker: and their named containers force-removed; the same mechanism as the scan cancel). A worker
        only moves a finished file into staging, so a killed one leaves nothing there under its final name (a cross-volume
        copy goes to a '.part' file first and is linked into place only when complete; never overwriting)."""
        self._dl_cancel.set()                      # first: a worker starting right now sees it (see _stream)
        with self._proc_lock:
            names = set(self._dl_names)
            procs = [p for p, n in self._procs.items() if n in names]
        for p in procs:
            try:
                p.terminate()
            except OSError:
                pass
        self._rm_containers(sorted(names))

    # ---- v7.16 scan cancel + parallel-lane locks ----
    def cancel_scan(self) -> None:
        """Stop a running scan from any thread: no new worker starts, the running worker processes are terminated
        (Docker: and their named one-off containers force-removed). v7.20: download workers are left alone."""
        self._cancel.set()
        self._kill_running()

    def _kill_running(self) -> None:
        with self._proc_lock:
            procs = [(p, n) for p, n in self._procs.items() if n not in self._dl_names]
        for p, _ in procs:
            try:
                p.terminate()
            except OSError:
                pass
        self._rm_containers([n for _, n in procs if n])

    def running_workers(self) -> list:
        """Names of the workers this engine started that are still running (empty after a clean scan)."""
        with self._proc_lock:
            return [n for n in self._procs.values() if n]

    def _lock(self, key: str) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(key, threading.Lock())

    def _site_lock(self, kind: str) -> threading.Lock:
        """At most one request in flight per SITE: a source holds its site's lock for its whole fetch/probe lane,
        so two sources of the same kind run one after another (each worker call is sequential inside)."""
        return self._lock("site:" + kind)

    def _host_lock(self, host: str) -> threading.Lock:
        """At most one probe in flight per VIDEO HOST across all sources (ok.ru, dailymotion, rumble, youtube, ...).
        All scan workers are started by this one process, so an in-process lock held for the whole
        `worker site-probe` call of that host is enough (no lock file: nothing else probes during a GUI scan)."""
        return self._lock("host:" + (host or "?").casefold())

    def _probe_by_host(self, kind: str, items: list) -> dict:
        """probe_runner for run.cached_probe (GUI, all-mirror mode): the items are split per video host and each host
        is probed by its own `worker site-probe` call while holding that host's lock; a free host goes first, a lane
        waits only when every host it still needs is busy. Inside a call the worker keeps its per-probe pause
        (2 s, dailymotion retry +4 s). -> {id: {"tried": {...}, "upload_date"}} (merged; assemble_probe rebuilds)."""
        hosts: dict = {}
        for it in items:
            for mm in it["mirrors"]:
                hosts.setdefault(mm.get("host") or "?", []).append(it["id"])
        todo = list(hosts)
        self._tl.probe_total = sum(len(set(v)) for v in hosts.values())
        self._tl.probe_off = 0
        out: dict = {}
        try:
            while todo:
                host = next((h for h in todo if self._host_lock(h).acquire(blocking=False)), None)
                if host is None:
                    host = todo[0]
                    self._host_lock(host).acquire()
                todo.remove(host)
                try:
                    sub = [{**it, "mirrors": [mm for mm in it["mirrors"] if (mm.get("host") or "?") == host]}
                           for it in items]
                    sub = [it for it in sub if it["mirrors"]]
                    res = self.run.run_site_probe(self.env, kind, sub, tag="_" + re.sub(r"[^\w.-]", "_", host))
                finally:
                    self._host_lock(host).release()
                self._tl.probe_off += len(sub)
                for i, r in res.items():
                    o = out.setdefault(i, {"tried": {}, "upload_date": ""})
                    o["tried"].update(r.get("tried") or {})
                    o["upload_date"] = o["upload_date"] or r.get("upload_date") or ""
        finally:
            self._tl.probe_off = None
        return out

    # ---- scan: the run.py planning loop, minus prompts ----
    def scan(self, kinds, selection: str | None = None, fresh: bool = False) -> ScanResult:
        """Scan ONLY the selected [source:<name>] section (v7.10; `selection`, default = the engine's selection).
        v7.16: the sources' fetch+probe lanes run concurrently (max_parallel_sources, default 4; 1 = the old serial
        loop), the plan is then built in try order exactly as before (YouTube stays the last fallback). Episodes
        already staged or already in Sonarr are skipped before their page fetch / probe. fresh=True ("Rescan
        fresh"): the probe cache is ignored for this scan and refreshed."""
        from donghua import settings as settings_mod
        from donghua.history import History
        from donghua.probecache import ProbeCache
        from donghua.sonarr import Sonarr, SonarrError
        r, cfg = self.run, self.cfg
        self.scan_notes = []      # this scan's per-source summary lines (out-of-season posts, budget cut-offs)
        self.scan_seasons = None  # per-page show: {season: (with file, episodes)} from Sonarr ({} without); else None
        self.scan_warnings = []   # per-page show: pages that gave zero rows (status line + a greyed tree row)
        self.scan_downloaded = None   # per-page show without Sonarr: {season: (downloaded, episodes | None)}
        self._pages = []          # per-page show: (source, mapper, entries) for the offset suggestion
        self.load_config()
        cfg = self.cfg
        selection = selection or self.selection
        if not cfg.sources:
            raise EngineError(settings_mod.NO_SHOWS_MESSAGE)
        if not selection:
            raise EngineError(model.NO_SELECTION_TEXT)
        key = r.read_env_value("SONARR_API_KEY")
        if key and not cfg.sonarr_url:
            if not self.lite:
                self.log("NOTE: SONARR_URL is empty (set it in .env) - no real titles available.")
            key = ""
        if not key and not self.lite:
            self.log("NOTE: SONARR_API_KEY is empty in .env - plan only.")
        sonarr = Sonarr(cfg.sonarr_url, key) if key else None    # lite: only with a URL AND a key, else nothing runs
        sources = model.filter_sources(model.section_sources(cfg.sources, selection), kinds)
        sources = sorted(sources, key=lambda x: x.kind == "youtube")   # v7.16: YouTube is always the last pick
        if not sources:
            raise EngineError(settings_mod.NO_SHOWS_MESSAGE if not cfg.sources else "no source ticked")
        workers = max(1, min(int(getattr(cfg, "max_parallel_sources", 4) or 1), len(sources)))
        self._cancel.clear()
        self.lane_starts = []
        self._progress(call="begin", args=([(x.name, x.kind) for x in sources],
                                                  max(r.source_budget(cfg, x.kind) for x in sources), workers > 1))
        sdata, owned_by, said, rows_by = {}, {}, [], {}

        def once(msg):                       # Sonarr episode files unavailable: ONE line per scan
            if not said:
                said.append(msg)
                self.log(msg)
        for src in sources:
            sdata[src.name], owned_by[src.name] = None, set()
            if sonarr:
                try:
                    ser = sonarr.find_series(src.series)
                    sdata[src.name] = (ser["title"], sonarr.episode_titles(ser["id"]), sonarr.seasons(ser))
                except SonarrError as exc:
                    self.log(f"WARNING: Sonarr unavailable for '{src.series}': {exc}")
                    continue
                # v7.16 skip-owned: Sonarr GET /api/v3/episode (hasFile); down -> one line, staged-only skip
                rows_by[src.name] = []       # per-page seasons: the same rows map absolute numbers (no extra GET)
                owned_by[src.name] = r.sonarr_owned(sonarr, ser["id"], once, rows_out=rows_by[src.name])
        self._mappers = self._page_mappers(sources, rows_by)
        can_stage = self.lite or all(v is not None for v in sdata.values())    # lite: titles are optional
        self.hist = History(os.path.join(r.CACHE, "history.json"))
        cache = ProbeCache(os.path.join(r.CACHE, "probe_cache.json"), getattr(cfg, "probe_cache_days", 7.0), self.log)
        if fresh:
            self.log("Rescan fresh: the probe cache is ignored for this scan (and refreshed).")
        try:
            self._prepare_env()
            self.bring_up_vpn()      # leak guard passes here - no lane (no site request) starts before it
            self._progress(call="vpn_done")
            stats, claimed, items, self.jobs = Counter(), {}, [], {}
            seen_owned: set = set()

            def merge(src, lane):
                self._merge_source(src, lane, sdata, claimed, items, stats, can_stage, seen_owned)

            if workers == 1:             # the old serial loop: lane, then plan, source after source
                for src in sources:
                    merge(src, self._lane(src, sdata, owned_by, claimed, cache, fresh, serial=True))
            else:
                with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="scan-lane") as pool:
                    futs = [pool.submit(self._lane, src, sdata, owned_by, None, cache, fresh, False) for src in sources]
                    lanes, err = [], None
                    for f in futs:
                        try:
                            lanes.append(f.result())
                        except BaseException as exc:      # noqa: BLE001 - one lane failed / cancelled:
                            err = err or exc              # stop the other lanes too, then report the first error
                            self.cancel_scan()
                            lanes.append(None)
                if err is not None and not isinstance(err, ScanCancelled):
                    raise err
                if self._cancel.is_set():
                    raise ScanCancelled("Scan cancelled")
                for src, lane in zip(sources, lanes):  # plan in TRY ORDER, whatever finished first
                    merge(src, lane)
            self._per_page_summary(sources, rows_by, items)
        except ScanCancelled:
            self._kill_running()
            self._progress(call="cancelled")
            self.log("Scan cancelled - all sources stopped.")
            raise
        except BaseException:
            self._kill_running()                       # an exception never leaves a worker behind
            raise
        finally:
            cache.save()
            self._cancel.clear()
        self._progress(call="finish")
        if cache.hits:
            self.log(f"Probe cache: {cache.hits} mirror(s) reused, {cache.stored} probed and stored.")
        return ScanResult(items, can_stage, stats)

    # ---- per-page seasons: one show, every season its ticked pages reach ----
    def _mapper_kw(self, src) -> dict:
        """{"mapper": PageMap} for a per-page site source, {} otherwise (the old call stays exactly as it was)."""
        pm = getattr(self, "_mappers", {}).get(id(src))
        return {"mapper": pm} if pm is not None else {}

    def _page_mappers(self, sources, rows_by) -> dict:
        """{id(source): seasons.PageMap} for the per-page site sources. Sonarr's episode rows (fetched for
        sonarr_owned) map absolute numbers; without them an absolute page falls back to TMDB's season counts (the
        series Find show cached, else fetched DIRECT like Find show does when a TMDB key is set)."""
        from donghua import runcore
        out, tmdb_ser = {}, {}
        for src in sources:
            if not getattr(src, "per_page", False) or src.kind not in model.SITE_KINDS:
                continue
            rows = rows_by.get(src.name)
            fallback = None
            if not rows and src.page_season == "absolute" and src.tmdb_id:
                if src.tmdb_id not in tmdb_ser:
                    tmdb_ser[src.tmdb_id] = runcore.tmdb_cached_series(self.run.CACHE, src.tmdb_id)
                    if tmdb_ser[src.tmdb_id] is None and self.tmdb_available():
                        try:
                            tmdb_ser[src.tmdb_id] = self.tmdb_show(src.tmdb_id)
                        except EngineError as exc:
                            self.log(f"{src.kind}: TMDB season counts unavailable: {exc}")
                fallback = tmdb_ser[src.tmdb_id]
            out[id(src)] = runcore.page_mapper(src, rows, fallback, self.log,
                                               refs=runcore.has_season_pages(sources, src))
        return out

    def _per_page_summary(self, sources, rows_by, items=()) -> None:
        """After a per-page show's plan: the tree's season header data (scan_seasons from Sonarr; without Sonarr
        scan_downloaded from the app's own history), the post-date offset suggestions and the season-start date
        matches (logged, kept in offset_hints / start_hints for Find show; never applied)."""
        from donghua import runcore, seasons
        if not any(getattr(s, "per_page", False) for s in sources):
            return
        rows = next((v for v in rows_by.values() if v), [])
        self.scan_seasons = seasons.season_counts(rows)
        if not rows:                                   # Sonarr absent / unreachable: history decides "downloaded"
            src = next(s for s in sources if getattr(s, "per_page", False))
            staged = {(it.season, it.episode) for it in items if it.status == "staged" and it.episode is not None}
            self.scan_downloaded = runcore.downloaded_seasons(
                self.hist, src.series, staged, runcore.tmdb_cached_series(self.run.CACHE, src.tmdb_id))
        hints = getattr(self, "offset_hints", None)
        if hints is None:
            hints = self.offset_hints = {}
        for src, hint in runcore.offset_hints(self._pages):
            line = seasons.suggestion_note(src.kind, hint)
            self.log(line)
            self.scan_notes.append(line)
            hints[(src.kind, src.playlist_url)] = hint
        starts = getattr(self, "start_hints", None)
        if starts is None:
            starts = self.start_hints = {}
        for src, res, notes in runcore.season_start_hints(self._pages):
            if res:
                starts[(src.kind, src.playlist_url)] = res
            for line in notes:
                self.log(line)
                self.scan_notes.append(line)

    def _lane(self, src, sdata, owned_by, claimed, cache, fresh, serial) -> dict | None:
        """Fetch + probe of ONE source (its own thread when parallel). Holds the site's lock for the whole lane.
        claimed (serial only): the episodes earlier sources already planned - their pages are fetched last.
        -> {"entries", "probe", "notes", "done", "owned"} or None (failed / skipped source)."""
        r, cfg = self.run, self.cfg
        self._tl.src = src.name
        try:
            with self._site_lock(src.kind):
                if self._cancel.is_set():
                    raise ScanCancelled("Scan cancelled")
                self.lane_starts.append((time.monotonic(), src.name))
                self._progress(call="source_start", args=(src.name,))
                sd = sdata.get(src.name)
                series_title = sd[0] if sd else src.series
                eps = sd[1] if sd else None
                if not sd and src.series.isdigit():
                    self.log("numeric seriesId needs Sonarr; skipping this source.")
                    self._progress(call="source_skipped", args=(src.name,))
                    return None
                # GUI: probe episodes already planned by an earlier source too (done, not skip) - they become
                # tickable alternatives instead of 'dup-skipped'.
                done, _skip = r.make_checks(self.hist, self.staging, {})
                owned = r.owned_check(owned_by.get(src.name) or set(), series_title)
                pre = r.or_checks(done, owned)        # v7.16: staged / in Sonarr -> no page fetch, no probe
                # budget first for episodes no earlier source covers (serial: earlier sources are planned already;
                # parallel: unknown yet, each source spends its own budget in episode order)
                later = (lambda series, s, e: (series.casefold(), s, e) in claimed) if claimed is not None else None
                notes: list = []
                probe = {}
                if src.kind in model.SITE_KINDS:
                    self.log(f"Source '{src.name}' ({src.kind}): reading the series page{self.via} ...")
                    entries = r.site_entries(self.env, src.kind, src, cfg, series_title, pre, set(), all_mirrors=True,
                                             wanted=eps, later=later, notes=notes, cache=cache, fresh=fresh,
                                             probe_runner=self._probe_by_host, **self._mapper_kw(src))
                    if entries is None:
                        self._progress(call="source_failed", args=(src.name,))
                        return {"failed": True, "notes": notes}
                else:
                    what = "playlist" if src.playlist_url else f"search '{src.search} season {src.season}'"
                    self.log(f"Source '{src.name}' (youtube): reading {what}{self.via} ...")
                    if self._worker(self.env, "flat", src.yt_target, "/work/flat.json") != 0:
                        self.log("playlist read failed (see messages above).")
                        self._progress(call="source_failed", args=(src.name,))
                        return {"failed": True, "notes": notes}
                    entries = r.youtube_entries(r.jload("flat.json"), src)
                    ids = r.probe_ids(entries, src, cfg, series_title, pre, set(), wanted=eps, later=later)
                    if ids:
                        r.jdump("ids.json", ids)
                        out = os.path.join(r.WORK, "probe.json")
                        if os.path.isfile(out):
                            os.remove(out)
                        with self._host_lock("youtube"):
                            self._worker(self.env, "probe", "/work/ids.json", "/work/probe.json")
                        if os.path.isfile(out):
                            probe = r.jload("probe.json")
                self._progress(call="source_end", args=(src.name,))
                return {"entries": entries, "probe": probe, "notes": notes, "done": done, "owned": owned}
        finally:
            self._tl.src = None

    def _merge_source(self, src, lane, sdata, claimed, items, stats, can_stage, seen_owned) -> None:
        """Plan ONE source's lane result into the tree items (main scan thread, sources in try order)."""
        from donghua import planner, runcore
        r, cfg = self.run, self.cfg
        if lane is None:
            return
        self.scan_notes.extend(lane.get("notes") or ())
        if lane.get("failed"):
            stats["errors"] += 1
            return
        sd = sdata.get(src.name)
        series_title = sd[0] if sd else src.series
        eps = sd[1] if sd else None
        entries, probe = lane["entries"], lane["probe"]
        for e in entries:
            p = probe.get(e.id)
            if p:
                e.probe_error = p.get("error", "")
                e.upload_date = p.get("upload_date", "")
                e.has_1080 = bool(p.get("has_1080"))
                e.max_height = p.get("max_height")
                e.duration = e.duration or p.get("duration")
        # lite: no Sonarr titles -> TMDB names (when a key is configured and the show was picked with it) go into the
        # file name; an episode with no title at all is named `Show - S01E12`
        tmdb_names = self.tmdb_episode_titles(src) if (self.lite and eps is None) else None
        rows = planner.build_plan(entries, series=series_title, default_season=src.season,
                                  season_offset=src.season_offset, episode_offset=src.episode_offset,
                                  min_min=cfg.min_minutes, max_min=cfg.max_minutes, sonarr_eps=eps,
                                  done_check=lane["done"], allow_fallback=cfg.allow_fallback, alternatives=True,
                                  target_season=r.target_season(src), ignored=(ignored := []),
                                  owned_check=lane["owned"], site_max_min=r.site_max_minutes(cfg),
                                  **({"titles": tmdb_names or None, "untitled": True} if self.lite else {}),
                                  **self._mapper_kw(src))
        mapper = self._mapper_kw(src).get("mapper")
        note, warn = runcore.plan_note(src, mapper, entries, rows, ignored, eps is not None)
        if note:
            self.log(("WARNING: " if warn else "") + note)
            self.scan_notes.append(("WARNING: " if warn else "") + note)
            if warn:
                self.scan_warnings.append(note)
        if mapper is not None:
            self._pages.append((src, mapper, entries))
        planner.mark_alternatives(rows, series_title, src.kind, claimed)
        for row in rows:                     # v7.18: a held (too long / too short) post is listed, and logged once
            if row.status == planner.HELD and not row.alt:
                self.log(r.duration_note(src.kind, row).replace("not downloaded", "not ticked"))
        rows = planner.collapse_owned(rows, seen_owned, series_title)   # v7.16: one locked row per owned episode
        if eps is None and not self.lite:    # no Sonarr titles: show TMDB episode names instead of TBA (display only)
            tmdb_names = self.tmdb_episode_titles(src)
            for row in rows:
                if row.ep_title == "TBA" and (row.season, row.episode) in tmdb_names:
                    row.ep_title = tmdb_names[(row.season, row.episode)]
        for row in rows:
            rid = len(items)
            item = model.make_item(rid, row, can_stage)
            if not row.series:
                item.show = series_title
            items.append(item)
            self.jobs[rid] = (row, src, series_title)
            stats[row.status] += 1

    # ---- TMDB (v7.8): steps 1-2 of "Find show" run DIRECT in the app process (decision 2026-11-29, TMDB
    # only): no VPN bring-up, no leak check. Site searches and downloads use the worker. ----
    def tmdb_env(self) -> dict:
        """The TMDB credentials from .env (or the process env) as {NAME: value} for the in-process client only.
        Never passed to a worker; never logged, printed or written."""
        from donghua import tmdb
        got = {}
        for k in tmdb.ENV_KEYS:
            v = self.run.read_env_value(k) or os.environ.get(k, "")
            if v.strip():
                got[k] = v.strip().strip("'\"")
        return got

    def tmdb_available(self) -> bool:
        from donghua import tmdb
        return tmdb.has_credentials(tmdb.credentials(self.tmdb_env()))

    def _tmdb_client(self):
        """In-process client (v7.8). Raises EngineError when no key is set."""
        from donghua import tmdb
        creds = tmdb.credentials(self.tmdb_env())
        if not tmdb.has_credentials(creds):
            raise EngineError(tmdb.MISSING_TEXT)
        return tmdb.Client(creds, log=lambda m: self.log(tmdb.scrub(m, creds))), creds

    def tmdb_search(self, query: str) -> list:
        """Step 1 (direct, no VPN): -> [tmdb.Hit] (poster_file = cached w92 file under cache/work/tmdb, or '')."""
        from donghua import tmdb
        query = " ".join((query or "").split())
        if not query:
            raise EngineError("type a show title first")
        c, creds = self._tmdb_client()
        self.log("Find show: TMDB search (direct, not through the VPN) ..." if not self.lite
                 else "Find show: TMDB search ...")
        try:
            res = tmdb.run_find(c, query, os.path.join(self.run.WORK, "tmdb"), log=c.log)
        except tmdb.TmdbError as exc:
            raise EngineError("TMDB: " + tmdb.scrub(exc, creds)) from None
        hits = [tmdb.Hit(**h) for h in res.get("hits") or []]
        return hits

    def tmdb_show(self, tv_id: int):
        """Step 2: -> tmdb.Series (seasons with dates / counts / episode names). Cached as cache/tmdb/<id>.json
        (series data only, no credentials) so the tree can show episode names later."""
        from donghua import tmdb
        c, creds = self._tmdb_client()
        self.log("Find show: TMDB series (direct, not through the VPN) ..." if not self.lite
                 else "Find show: TMDB series ...")
        try:
            res = tmdb.run_show(c, int(tv_id), log=c.log)
        except tmdb.TmdbError as exc:
            raise EngineError("TMDB: " + tmdb.scrub(exc, creds)) from None
        ser = tmdb.series_from_json(res)
        d = os.path.join(self.run.CACHE, "tmdb")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, f"{ser.id}.json"), "w", encoding="utf-8") as f:
            json.dump(tmdb.series_to_json(ser), f, ensure_ascii=False)
        return ser

    def tmdb_episode_titles(self, src) -> dict:
        """{(season, episode): name} from the cached TMDB season of this source ({} when none)."""
        from donghua.runcore import tmdb_titles
        return tmdb_titles(self.run.CACHE, src)

    # ---- "Find show": search all sources for a title (nothing is chosen here; the user picks) ----
    def find_show(self, title: str, kinds=model.SOURCES, alt_titles=()) -> dict:
        """-> {kind: [candidate dict] | "error text"}. Site candidates: {title, url, kind, status} from the
        site's own /?s= search (one polite fetch each; animekill, whose search is JS-only: its anime sitemap plus
        up to 4 series pages to drop short dramas, via `worker site-search`). YouTube: {id, title, url, kind, se}
        from a yt-dlp search, only hits naming the show. Docker build: all traffic goes through the VPN container
        (leak guard first). alt_titles (TMDB original / alternative names, v7.7): a source that finds nothing under
        `title` is asked again under each of them (in order, first non-empty answer wins)."""
        title = " ".join((title or "").split())
        if not title:
            raise EngineError("type a show title first")
        self.load_config()
        self._prepare_env()
        self.bring_up_vpn()
        names = [title] + [t for t in alt_titles if t and t != title]
        out = {}
        for kind in kinds:
            for n, name in enumerate(names):
                if n:
                    self.log(f"Find show: {kind}: nothing under the previous name, trying '{name}' ...")
                out[kind] = self._find_kind(kind, name)
                if out[kind]:
                    break
        return out

    def match_season_starts(self, absolute: list, refs: list) -> dict:
        """Find show: where each season starts on the ticked ABSOLUTE pages, by post date (no Sonarr / TMDB needed).
        absolute: [{kind, url, offset}]; refs: [{kind, url, season, offset, ticked}] - the show's season-named pages,
        ticked or only found. Only episode LIST pages are read (worker `series`, one list page: the same polite
        fetcher, VPN path and html cache as a scan's series page; never an episode page), at most one per season per
        site (runcore.list_fetch_plan), each counted against the site's request budget (source_budget). A list page
        fetched before (cached series JSON in the work dir, younger than probe_cache_days) is reused, free.
        -> {"results": {(kind, url): {season: SeasonStart}}, "texts": {(kind, url): [line]}, "fetched": [(kind, url)],
        "skipped": [(kind, url, why)]}. Suggestions only: nothing is saved or applied here."""
        from donghua import runcore, seasons
        self.load_config()
        r, cfg = self.run, self.cfg
        max_age = float(getattr(cfg, "probe_cache_days", 7.0) or 0) * 86400
        spent, fetched, skipped, lists, up = {}, [], [], {}, False
        for p in runcore.list_fetch_plan(absolute, refs):
            kind, url = p["kind"], p["url"]
            path = os.path.join(r.WORK, runcore.list_cache_name(kind, url))
            if os.path.isfile(path) and time.time() - os.path.getmtime(path) < max_age:
                lists[(kind, url)] = r.jload(os.path.basename(path))
                continue
            budget = r.source_budget(cfg, kind)
            if spent.get(kind, 0) + 1 > budget:
                skipped.append((kind, url, f"request budget ({budget})"))
                continue
            if not up:
                self._prepare_env()
                self.bring_up_vpn()
                up = True
            self.log(f"Find show: {kind} episode list {url}{self.via} ...")
            # the scan's own series-page path (site_entries calls the same module-level worker hook)
            rc = r.worker(self.env, "series", kind, url, "/work/" + os.path.basename(path), "1", str(cfg.request_delay))
            ser = r.jload(os.path.basename(path)) if rc == 0 and os.path.isfile(path) else None
            spent[kind] = spent.get(kind, 0) + max(1, int((ser or {}).get("requests", 1) or 1))
            if not ser or ser.get("blocked"):
                if os.path.isfile(path):
                    os.remove(path)                  # a failed / blocked read is never reused
                skipped.append((kind, url, (ser or {}).get("blocked") or "list page read failed"))
                continue
            fetched.append((kind, url))
            lists[(kind, url)] = ser
        ref_pages = []
        for p in refs:
            ser = lists.get((p["kind"], p["url"]))
            if ser is not None:
                posts = runcore.entry_posts(runcore.list_entries(ser, p["kind"]), offset=int(p.get("offset") or 0))
                ref_pages.append((seasons.ref_label(p["kind"], p["season"]), p["season"], posts))
        results, texts = {}, {}
        for p in absolute:
            ser = lists.get((p["kind"], p["url"]))
            if ser is None:
                continue
            posts = runcore.entry_posts(runcore.list_entries(ser, p["kind"]), offset=int(p.get("offset") or 0))
            res = seasons.match_season_starts(posts, ref_pages)
            results[(p["kind"], p["url"])] = res
            texts[(p["kind"], p["url"])] = [seasons.start_text(p["kind"], x) for _s, x in sorted(res.items())]
            for line in texts[(p["kind"], p["url"])]:
                self.log("Find show: " + line)
        return {"results": results, "texts": texts, "fetched": fetched, "skipped": skipped}

    def _find_kind(self, kind: str, title: str):
        """One source, one name -> [candidates] | [] (nothing) | "error text"."""
        from donghua import discovered
        from donghua.sources import animekhor, animexin, donghuastream, lmanime
        r = self.run
        if kind == "animekill":
            path = os.path.join(r.WORK, "find_animekill.json")
            if os.path.isfile(path):
                os.remove(path)
            self.log(f"Find show: animekill sitemap search{self.via} ...")
            if (self._worker(self.env, "site-search", kind, title, "/work/find_animekill.json", "6",
                             str(self.cfg.request_delay)) != 0 or not os.path.isfile(path)):
                return "search failed (see the log)"
            res = r.jload("find_animekill.json")
            return res["error"] and not res["hits"] and f"search failed: {res['error']}" or res["hits"]
        if kind in ("animexin", "animekhor", "lmanime", "donghuastream"):
            mod = {"animexin": animexin, "animekhor": animekhor, "lmanime": lmanime,
                   "donghuastream": donghuastream}[kind]
            url, dest = mod.search_url(title), f"find_{kind}.html"
            path = os.path.join(r.WORK, dest)
            if os.path.isfile(path):
                os.remove(path)
            self.log(f"Find show: {kind} search{self.via} ...")
            if self._worker(self.env, "fetch", url, f"/work/{dest}", "3", "0") != 0 or not os.path.isfile(path):
                return "search failed (see the log)"
            with open(path, encoding="utf-8", errors="replace") as f:
                return [vars(h) for h in mod.parse_search(f.read())]
        if kind == "youtube":
            self.log(f"Find show: YouTube search{self.via} ...")
            path = os.path.join(r.WORK, "find_yt.json")
            if os.path.isfile(path):
                os.remove(path)
            q = f"ytsearch20:{title}"
            if self._worker(self.env, "flat", q, "/work/find_yt.json") != 0 or not os.path.isfile(path):
                return "search failed (see the log)"
            return discovered.youtube_candidates(r.jload("find_yt.json"), title, None,
                                                 self.cfg.min_minutes, self.cfg.max_minutes)
        return "unknown source"

    def save_pick(self, title: str, season: int, picks: dict, offsets: dict | None = None,
                  tmdb_id: int | None = None, pages: list | None = None) -> str:
        """Persist the user's pick (+ optional per-source episode offsets, TMDB id) to shows_discovered.ini
        (settings.ini is never written) and reload. pages (Find show, per-page seasons): [{kind, url, season,
        offset}] -> the per-page form (one section per show, see discovered.save_pick)."""
        from donghua import discovered
        sec = discovered.save_pick(self.discovered_path, title, season, picks, offsets, tmdb_id, pages=pages)
        self.load_config()
        return sec

    # ---- one download (the CLI's job dict, one job per worker call so the queue can stop between rows) ----
    @staticmethod
    def _dl_keys(e, row) -> list:
        """What two downloads must never share: the episode id (the worker's temp folder is named after it) and the
        target path (the staged file). Sorted, so every download takes its locks in the same order."""
        tmp_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in str(e.id))
        return sorted({"id:" + tmp_name, "path:" + str(row.target).casefold()})

    def _hold_keys(self, keys: list) -> list:
        """Take the lock of every key (waiting for another download of the same episode / target to finish).
        Gives up with DownloadCancelled when the queue is cancelled meanwhile."""
        held = []
        try:
            for k in keys:
                lock = self._lock("dl:" + k)
                while not lock.acquire(timeout=0.2):
                    if self._dl_cancel.is_set():
                        raise DownloadCancelled("Download cancelled")
                held.append(lock)
        except BaseException:
            for lock in held:
                lock.release()
            raise
        return held

    def download_one(self, row_id: int, on_pct, on_line=None) -> tuple:
        """-> (state, detail). Runs `worker download` for exactly one job and streams yt-dlp's progress lines.
        v7.20: safe to call from several threads at once (parallel queue). `on_pct(percent)` and `on_line(line)` are
        THIS download's callbacks (bound to the worker call, never shared). The same episode id / target path is never
        downloaded twice at once: the second call waits, then reports 'already downloaded' when the first staged it."""
        row = self.jobs[row_id][0]
        keys = self._dl_keys(row.entry, row)
        try:
            held = self._hold_keys(keys)
        except DownloadCancelled:
            return model.CANCELLED, "cancelled"
        try:
            with self._dl_lock:
                if any(k in self._dl_staged for k in keys):
                    return model.STAGED, "already downloaded (staged by another row of this queue)"
            return self._download_locked(row_id, on_pct, on_line, keys)
        finally:
            for lock in held:
                lock.release()

    def _download_locked(self, row_id: int, on_pct, on_line, keys: list) -> tuple:
        r, cfg = self.run, self.cfg
        row, src, series_title = self.jobs[row_id]
        e = row.entry
        job = {"id": e.id, "height": cfg.height, "fallback": cfg.allow_fallback, "subs": cfg.subtitles,
               "dest_dir": f"/staging/{row.target.rsplit('/', 1)[0]}", "base": row.target.rsplit("/", 1)[1],
               "rule": cfg.min_1080_rule}
        mode = getattr(cfg, "subs_preference", "any")
        job.update(self.run.subs_job_fields(mode, cfg.subtitles))       # v7.19 (any: job unchanged)
        if e.source in model.SITE_KINDS:
            if row.ambiguous and not e.mirror_url:          # never hand the worker an empty URL
                return model.ERROR, "ambiguous-subs mirror has no stream URL (not probed)"
            job["url"] = e.mirror_url
            if e.mirror == "ok.ru":               # a Referer breaks dailymotion; ok.ru is fine with it
                job["referer"] = r.origin(e.post_url) or None
        with self._dl_lock:                       # v7.20: this download's OWN job + result files (never shared)
            self._job_seq += 1
            n = self._job_seq
        jobs_name, res_name = f"jobs-{n}.json", f"results-{n}.json"
        res_path = os.path.join(r.WORK, res_name)
        r.jdump(jobs_name, [job])
        if os.path.isfile(res_path):
            os.remove(res_path)

        def hook(line):
            pct = model.parse_progress(line)
            if pct is not None:
                on_pct(pct)
            if on_line:                           # v7.11: queue progress model (it ignores unknown lines)
                try:
                    on_line(line)
                except Exception:      # noqa: BLE001 - cosmetic, never breaks the download
                    pass
        cancelled = False
        try:
            try:
                self._worker(self.env, "download", f"/work/{jobs_name}", f"/work/{res_name}", on_line=hook, download=True)
            except DownloadCancelled:
                cancelled = True                  # a result that is already there (file staged) still counts below
            res = {x["id"]: x for x in r.jload(res_name)} if os.path.isfile(res_path) else {}
        finally:
            for name in (jobs_name, res_name):
                try:
                    os.remove(os.path.join(r.WORK, name))
                except OSError:
                    pass
        x = subspref.enforce(res.get(e.id), mode, self.staging)      # v7.19: Soft only -> no soft-en = deleted
        if x and x["ok"]:
            self.hist.record(series_title, row.season, row.episode, e.id, x["path"], time.strftime("%Y-%m-%d %H:%M:%S"),
                             source=e.source, mirror=e.mirror, subs=x.get("subs", ""), mirror_label=e.mirror_label,
                             ambiguous_override=row.ambiguous)
            if row.ambiguous:
                self.log(f"{model.se_text(row.season, row.episode)}: ambiguous-subs override ({e.mirror_label or e.mirror}) "
                         "- subtitles on this mirror are not labeled English")
            with self._dl_lock:
                self._dl_staged.update(keys)
            return model.STAGED, f"{x.get('size', '')} subs={x.get('subs', '')}".strip()
        if cancelled:                             # killed before it staged anything: skipped, nothing recorded
            return model.CANCELLED, "cancelled"
        if x and x.get("no1080"):
            return model.NO1080, x["error"]
        return model.ERROR, (x or {}).get("error") or "no result (leak guard/abort?)"   # v7.19: "no English soft subs: ..."

    # ---- v7.12: Settings dialog + "Import staged now" (no Qt here; every method is safe to call off the UI thread) ----
    TMDB_KEYS = ("TMDB_READ_TOKEN", "TMDB_API_KEY")

    def env_path(self) -> str:
        return os.path.join(self.home, ".env")

    def settings_snapshot(self) -> dict:
        """What the dialog shows: app_settings values, the Sonarr URL, and 'set' flags for the secrets (never values)."""
        env = envfile.read_keys(self.env_path())
        snap = appsettings.load(self.home)
        cfg_url = self.cfg.sonarr_url if self.cfg else ""
        snap["staging_dir"] = snap["staging_dir"] or env.get("DONGHUA_STAGING_DIR", "") or (self.staging or "")
        snap["sonarr_url"] = env.get("SONARR_URL", "") or cfg_url
        snap["sonarr_key_set"] = bool(env.get("SONARR_API_KEY"))
        snap["tmdb_set"] = any(env.get(k) for k in self.TMDB_KEYS)
        return snap

    @staticmethod
    def tmdb_env_name(value: str) -> str:
        v = (value or "").strip()
        return "TMDB_API_KEY" if len(v) == 32 and all(c in "0123456789abcdefABCDEF" for c in v) else "TMDB_READ_TOKEN"

    def save_settings(self, values: dict, sonarr_url: str = "", sonarr_key: str = "", tmdb_value: str = "") -> list:
        """Validate, then write: paths/options -> app_settings.json, URL + secrets -> .env (blank secret = keep).
        -> list of error strings (nothing is written when there are any)."""
        errs = []
        if values.get("staging_dir"):
            errs.append(appsettings.check_folder(values["staging_dir"], "Staging folder"))
        if values.get("import_pc_dir"):
            errs.append(appsettings.check_folder(values["import_pc_dir"], "Import folder (PC view)"))
        errs.append(appsettings.check_url(sonarr_url))
        errs = [e for e in errs if e]
        if errs:
            return errs
        appsettings.save(self.home, values)
        env_updates = {"SONARR_URL": sonarr_url, "SONARR_API_KEY": sonarr_key}
        if (tmdb_value or "").strip():
            env_updates[self.tmdb_env_name(tmdb_value)] = tmdb_value
        try:
            envfile.update_env(self.env_path(), env_updates)
        except envfile.EnvError as exc:
            return [str(exc)]
        return []

    def stored_secret(self, name: str) -> str:
        return self.run.read_env_value(name)

    def sonarr_url(self) -> str:
        return self.run.read_env_value("SONARR_URL") or (self.cfg.sonarr_url if self.cfg else "")

    def sonarr_configured(self) -> bool:
        """Is a Sonarr URL set? (lite: nothing Sonarr-related is shown or run without one)"""
        return bool(self.sonarr_url().strip())

    def sonarr_client(self, url: str = "", key: str = ""):
        from donghua.sonarr import Sonarr
        url = (url or self.sonarr_url()).strip()
        key = (key or self.stored_secret("SONARR_API_KEY")).strip()
        if not url or not key:
            raise EngineError("Sonarr URL and API key are needed first.")
        return Sonarr(url, key)

    def test_sonarr(self, url: str = "", key: str = "") -> str:
        from donghua.sonarr import SonarrError
        try:
            st = self.sonarr_client(url, key).status()
        except SonarrError as exc:
            raise EngineError(f"Sonarr test failed ({exc})") from None
        return f"OK - Sonarr {st.get('version', '?')}"

    def test_tmdb(self, value: str = "") -> str:
        from donghua import tmdb
        if (value or "").strip():
            env = {self.tmdb_env_name(value): value.strip()}
        else:
            env = self.tmdb_env()
        creds = tmdb.credentials(env)
        if not tmdb.has_credentials(creds):
            raise EngineError("TMDB key not set.")
        try:
            tmdb.Client(creds, log=lambda _m: None).get_json("/configuration")      # direct, not through the VPN (v7.8)
        except tmdb.TmdbError as exc:
            raise EngineError("TMDB test failed: " + tmdb.scrub(exc, creds)) from None
        return "OK - TMDB accepted the key"

    def sonarr_browse(self, path: str = "", url: str = "", key: str = "") -> dict:
        """-> {"path", "parent", "dirs": [{name, path}]}; an empty path lists Sonarr's root folders."""
        from donghua.sonarr import SonarrError
        s = self.sonarr_client(url, key)
        try:
            if not path:
                return {"path": "", "parent": None,
                        "dirs": [{"name": r["path"], "path": r["path"]} for r in s.rootfolders() if r.get("path")]}
            d = s.filesystem(path)
        except SonarrError as exc:
            raise EngineError(f"Sonarr could not list that folder ({exc})") from None
        return {"path": path, "parent": d.get("parent"), "dirs": [{"name": x["name"], "path": x["path"]}
                                                                   for x in d.get("directories", [])]}

    def test_import_folder(self, pc_dir: str, sonarr_dir: str, url: str = "", key: str = "") -> tuple:
        from donghua import importer
        err = appsettings.check_folder(pc_dir, "Import folder (PC view)")
        if err:
            return False, err
        if not (sonarr_dir or "").strip():
            return False, "Fill in the same folder as Sonarr sees it."
        return importer.test_import_folder(self.sonarr_client(url, key), pc_dir, sonarr_dir.strip())

    def import_blocker(self) -> str:
        """'' when "Import staged now" can run, else the plain-words reason (button tooltip)."""
        s = appsettings.load(self.home)
        missing = []
        if not s["import_pc_dir"]:
            missing.append("the import folder (PC view)")
        if not s["import_sonarr_dir"]:
            missing.append("the same folder as Sonarr sees it")
        if not self.stored_secret("SONARR_API_KEY"):
            missing.append("the Sonarr API key")
        if not self.sonarr_url():
            missing.append("the Sonarr URL")
        return ("Open Settings (cogwheel) and fill in: " + ", ".join(missing) + ".") if missing else ""

    def staged_for_import(self) -> list:
        from donghua import importer
        self.load_config()
        return importer.staged_episodes(os.path.join(self.run.CACHE, "history.json"), self.staging,
                                        log=lambda t: self.log(t))

    def import_staged(self, items: list, progress=lambda t: None) -> list:
        from donghua import importer
        s = appsettings.load(self.home)
        return importer.run_import(self.sonarr_client(), items, s["import_pc_dir"], s["import_sonarr_dir"],
                                   s["import_mode"], progress)
