"""Qt-free backend of the GUI: the same planner / worker / leak guard / history that run.py uses.

The helpers run.py exposes (site_entries, probe_ids, make_checks, youtube_entries, origin, ...) are reused; only
run.worker / run.say are re-pointed (in this process only) so that the worker's output is streamed to the GUI
instead of a console, and the project paths follow the exe location when frozen.
Unlike the CLI, a GUI scan keeps every found source/mirror of an episode (all-mirror probe, planner alternatives):
the try-order winner starts ticked, the passing alternatives are tickable (one tick per episode, see model.set_tick).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from donghua import appsettings, envfile, netmode, subspref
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


def project_home() -> str:
    env = os.environ.get("DONGHUA_HOME")
    if env:
        return os.path.abspath(env)
    if getattr(sys, "frozen", False):
        d = os.path.dirname(sys.executable)
        return os.path.dirname(d) if os.path.basename(d).lower() == "dist" else d
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _flags() -> int:
    return 0x08000000 if os.name == "nt" else 0       # CREATE_NO_WINDOW: no console flash from the windowed exe


@dataclass
class ScanResult:
    items: list
    can_stage: bool
    stats: Counter = field(default_factory=Counter)


class Engine:
    def __init__(self, home: str | None = None):
        self.home = home or project_home()
        self.settings_path = os.path.join(self.home, "settings.ini")
        from donghua.settings import DISCOVERED_NAME
        self.discovered_path = os.path.join(self.home, DISCOVERED_NAME)
        self.cfg = None
        self.selection: str | None = None   # v7.10: the ONE [source:<name>] section the user selected (None at launch)
        self.staging = ""
        self.env: dict | None = None
        self.jobs: dict = {}               # row_id -> (planner Row, Source, series_title)
        self.scan_notes: list = []         # last scan: per-source summary lines (shown in the status line)
        self.hist = None
        self.log = lambda msg: None
        self.on_vpn = lambda provider, connected, leak_ok: None
        self.line_hook = None              # called with every worker output line (legacy; downloads use a per-call callback)
        self.progress = ScanProgress()     # v7.9: scan progress model (fed by worker lines + scan() stage calls)
        self.on_progress = None            # called with a progress snapshot dict (from the scan thread)
        self.connected = False
        self.leak_ok = None
        self.started_vpn = False           # True when this process brought the VPN up (then it takes it down)
        self.started_services: list = []   # v7.23: the compose services this process started (the only ones it stops)
        self.vpn_mode = "gluetun"          # v7.23: [network] vpn of the loaded settings.ini
        self.net_env: dict = {}            # v7.23: DONGHUA_VPN_MODE etc. for compose and the worker container
        self.provider = "unknown"
        # v7.16 parallel scan: per-site / per-host locks, cancel flag, the running worker processes (for cancel)
        self._cancel = threading.Event()
        self._tl = threading.local()       # .src: the source a lane thread works for (progress routing)
        self._locks: dict = {}
        self._locks_guard = threading.Lock()
        self._prog_lock = threading.RLock()
        self._procs: dict = {}             # Popen -> container name ('' for compose build/up)
        self._proc_lock = threading.Lock()
        self._seq = 0
        # v7.20 parallel downloads. Thread safety: every download runs in its own queue worker thread and touches only
        # its own job/result files, its own container name and its own line callback. The shared state is
        # `_dl_names` / `_procs` / `_seq` (under `_proc_lock`), `_dl_staged` / `_job_seq` (under `_dl_lock`),
        # per-episode locks from `_lock()` and `hist` (internally locked). `_dl_cancel` is separate from the scan's
        # `_cancel`, so cancelling one never stops the other.
        self._dl_cancel = threading.Event()
        self._dl_names: set = set()        # container names of the running download workers
        self._dl_lock = threading.Lock()
        self._dl_staged: set = set()       # dedupe keys (episode id / target path) staged during this queue
        self._job_seq = 0
        self.lane_starts: list = []        # (monotonic, source name) when each lane began (tests / diagnostics)
        import run
        self.run = run
        self._bind_run()

    # ---- wiring ----
    def _bind_run(self) -> None:
        r, h = self.run, self.home
        r.HERE, r.CACHE = h, os.path.join(h, "cache")
        r.WORK, r.SUBCHECK = os.path.join(r.CACHE, "work"), os.path.join(r.CACHE, "subcheck")
        r.COMPOSE = netmode.compose_command(h, netmode.DEFAULT_VPN, netmode.DEFAULT_FLARESOLVERR)   # load_config re-points
        r.worker = self._worker            # site_entries() calls the module-level worker(env, *args)
        r.say = self._say
        self._read_provider()

    def _read_provider(self) -> None:
        """The VPN strip's provider name: Gluetun's VPN_SERVICE_PROVIDER from compose/vpn.yml; the other modes name themselves."""
        if self.vpn_mode != "gluetun":
            self.provider = netmode.vpn_label(self.vpn_mode)
            return
        try:
            with open(os.path.join(self.home, "compose", "vpn.yml"), encoding="utf-8") as f:
                self.provider = model.vpn_provider(f.read())
        except OSError:
            pass

    def _apply_net(self, cfg) -> None:
        """v7.23: follow settings.ini [network] vpn / vpn_container / flaresolverr (same builder as run.py)."""
        self.vpn_mode = cfg.vpn
        self.net_env = self.run.apply_net(cfg)
        self._read_provider()

    def _emit_vpn(self) -> None:
        self.on_vpn(self.provider, self.connected, self.leak_ok)

    # ---- startup ----
    def startup_errors(self) -> list:
        """Hard startup failures (shown once, in a dialog): missing .env / settings, Docker not running."""
        errs = []
        if not os.path.isfile(os.path.join(self.home, ".env")):
            errs.append(f".env is missing in {self.home}. Run `python setup_env.py` once.")
        if not os.path.isfile(self.settings_path):
            errs.append(f"settings.ini is missing in {self.home}.")
        try:
            ok = subprocess.run(["docker", "info"], capture_output=True, timeout=60, creationflags=_flags()).returncode == 0
        except (OSError, subprocess.SubprocessError):
            ok = False
        if not ok:
            errs.append("Docker is not running (or not installed). Start Docker Desktop and launch again.")
        return errs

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
        return model.show_label(src[0].series, src[0].season)

    def selection_label(self) -> str:
        src = model.section_sources(self.cfg.sources, self.selection)
        return model.show_label(src[0].series, src[0].season) if src else ""

    def forget(self, section: str) -> bool:
        """Drop a remembered pick from shows_discovered.ini (never touches settings.ini); a forgotten selection
        is deselected."""
        from donghua import discovered
        ok = discovered.forget(self.discovered_path, f"source:{section}")
        self.load_config()
        if self.selection == section and not model.section_sources(self.cfg.sources, section):
            self.selection = None
        return ok

    def remembered(self, tmdb_id, season: int, title: str = "") -> dict:
        from donghua import discovered
        return discovered.remembered(self.discovered_path, tmdb_id, season, title)

    def vpn_probe(self) -> bool:
        """Is the VPN up right now? gluetun: the container is healthy; external: the named container runs; none: no
        VPN to probe (always False, the strip says "direct connection"). Read-only docker inspect."""
        if self.vpn_mode == "none":
            return False
        if self.vpn_mode == "external":
            fmt, name, want = "{{.State.Running}}", getattr(self.cfg, "vpn_container", ""), "true"
        else:
            fmt, name, want = "{{.State.Health.Status}}", "donghua-gluetun", "healthy"
        try:
            p = subprocess.run(["docker", "inspect", "-f", fmt, name],
                               capture_output=True, text=True, timeout=30, creationflags=_flags())
            return p.returncode == 0 and p.stdout.strip() == want
        except (OSError, subprocess.SubprocessError):
            return False

    # ---- docker ----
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

    def _compose(self, *args) -> int:
        return self._stream([*self.run.COMPOSE, *args], self._on_line)

    def _worker(self, env, *args, on_line=None, download: bool = False) -> int:
        """run.worker() replacement: same `compose run --rm --no-deps downloader <args>`, output streamed (-T: no TTY).
        v7.16: every one-off container gets a unique --name, so a cancelled / crashed scan can `docker rm -f` it
        (`--rm` alone only removes it when the compose client lives until the container exits). No worker starts
        once the scan is cancelled.
        v7.20: `on_line` is this call's own line callback (several downloads run at once, so nothing is shared);
        `download=True` marks a download worker: it follows the download cancel flag instead of the scan's, and its
        container name is registered in `_dl_names` so cancel_downloads() can remove exactly those."""
        cancel, exc = (self._dl_cancel, DownloadCancelled("Download cancelled")) if download else \
            (self._cancel, ScanCancelled("Scan cancelled"))
        with self._proc_lock:
            self._seq += 1
            name = f"donghua-w{os.getpid()}-{self._seq}"     # unique under the lock: parallel calls never share one
            if download:
                self._dl_names.add(name)
        try:
            if cancel.is_set():
                raise exc
            hook = (lambda ln: self._on_line(ln, on_line)) if on_line else self._on_line
            rc = self._stream([*self.run.COMPOSE, "run", "--rm", "--no-deps", "-T", "--name", name, "downloader", *args],
                              hook, name, cancel)
            if cancel.is_set():
                raise exc
            return rc
        finally:
            if download:
                with self._proc_lock:
                    self._dl_names.discard(name)

    # ---- v7.20 download cancel ----
    def begin_downloads(self) -> None:
        """A download queue starts: forget the previous queue's cancel flag and staged keys."""
        self._dl_cancel.clear()
        with self._dl_lock:
            self._dl_staged.clear()

    def cancel_downloads(self) -> None:
        """Stop every running download from any thread: no new worker starts, the running compose clients are
        terminated and their named containers force-removed (the same mechanism as the scan cancel). A worker only
        moves a finished file into staging (atomic, never overwriting), so a killed one leaves nothing there."""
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
        """Stop a running scan from any thread: no new worker starts, the running compose clients are terminated and
        their named one-off containers force-removed. v7.20: download workers are left alone."""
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

    def _rm_containers(self, names) -> None:
        if not names:
            return
        try:
            subprocess.run(["docker", "rm", "-f", *names], capture_output=True, timeout=60, creationflags=_flags())
        except (OSError, subprocess.SubprocessError):
            pass

    def running_workers(self) -> list:
        """Names of the worker containers this engine started that are still running (empty after a clean scan)."""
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

    def _prepare_env(self) -> None:
        r = self.run
        if self.vpn_mode == "none":
            real_ip = ""                       # v7.23: direct connection, no leak check, so no real-IP lookup
        else:
            real_ip = r.host_real_ip()
            if not real_ip:
                raise EngineError("could not reach any IP service - aborting (leak check impossible)")
        cookies = self.cfg.cookies_file if self.cfg.cookies_file and os.path.isfile(self.cfg.cookies_file) \
            else os.path.join(r.CACHE, "cookies.txt")
        if not os.path.isfile(cookies):
            open(cookies, "w").close()
        os.makedirs(self.staging, exist_ok=True)
        os.makedirs(r.SUBCHECK, exist_ok=True)
        self.env = dict(os.environ, STAGING_DIR=self.staging, REAL_IP=real_ip, COOKIES_FILE=cookies,
                        MIN_1080_RULE=self.cfg.min_1080_rule,   # no TMDB values: TMDB runs in-process (v7.8)
                        **self.net_env)

    def bring_up_vpn(self) -> None:
        """Same path as run.py: build the image, `compose up -d --wait` for the services the options need (gluetun
        and / or the FlareSolverr sidecar), then the leak guard. vpn = none: no VPN step and no leak check."""
        self.log("Building the downloader image" + ("." if self.vpn_mode == "none" else " and bringing up the VPN ..."))
        if self._compose("build", "--quiet", "downloader") != 0:
            raise EngineError("image build failed")
        rc, started = self.run.stack_up(self._compose, self.cfg, self.env, running=self.run.running_now)
        for s in started:
            if s not in self.started_services:
                self.started_services.append(s)
        self.started_vpn = bool(self.started_services)
        if rc != 0:
            self.connected = False
            self._emit_vpn()
            raise EngineError("Gluetun did not become healthy" if self.vpn_mode == "gluetun"
                              else "a container did not become healthy")
        if self.vpn_mode == "none":
            self.connected, self.leak_ok = False, None      # direct connection: nothing to check
            self._emit_vpn()
            return
        self.connected = True
        self.leak_ok = None
        self._emit_vpn()
        # the worker runs its leak guard before anything else; an unknown command stops right after it
        self._worker(self.env, "leak-check")
        if self.leak_ok is not True:
            raise EngineError("leak guard FAILED - nothing was fetched")

    def shutdown(self) -> None:
        """Stop only the containers this process started (v7.23: `compose stop` + `rm -f` of those services, never a
        blanket `down`; containers that were already running are left alone)."""
        if self.started_services and self.env:
            self.run.stack_down(self._compose, self.started_services)
            self.started_services, self.started_vpn = [], False
            self.connected = False
            self._emit_vpn()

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
        self.load_config()
        cfg = self.cfg
        selection = selection or self.selection
        if not cfg.sources:
            raise EngineError(settings_mod.NO_SHOWS_MESSAGE)
        if not selection:
            raise EngineError(model.NO_SELECTION_TEXT)
        key = r.read_env_value("SONARR_API_KEY")
        if key and not cfg.sonarr_url:
            self.log("NOTE: SONARR_URL is empty (set it in .env) - no real titles available.")
            key = ""
        if not key:
            self.log("NOTE: SONARR_API_KEY is empty in .env - plan only.")
        sonarr = Sonarr(cfg.sonarr_url, key) if key else None
        sources = model.filter_sources(model.section_sources(cfg.sources, selection), kinds)
        sources = sorted(sources, key=lambda x: x.kind == "youtube")   # v7.16: YouTube is always the last pick
        if not sources:
            raise EngineError(settings_mod.NO_SHOWS_MESSAGE if not cfg.sources else "no source ticked")
        workers = max(1, min(int(getattr(cfg, "max_parallel_sources", 4) or 1), len(sources)))
        self._cancel.clear()
        self.lane_starts = []
        self._progress(call="begin", args=([(x.name, x.kind) for x in sources],
                                                  max(r.source_budget(cfg, x.kind) for x in sources), workers > 1))
        sdata, owned_by, said = {}, {}, []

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
                owned_by[src.name] = r.sonarr_owned(sonarr, ser["id"], once)
        can_stage = all(v is not None for v in sdata.values())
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
        except ScanCancelled:
            self._kill_running()
            self._progress(call="cancelled")
            self.log("Scan cancelled - all sources stopped.")
            raise
        except BaseException:
            self._kill_running()                       # an exception never leaves a worker container behind
            raise
        finally:
            cache.save()
            self._cancel.clear()
        self._progress(call="finish")
        if cache.hits:
            self.log(f"Probe cache: {cache.hits} mirror(s) reused, {cache.stored} probed and stored.")
        return ScanResult(items, can_stage, stats)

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
                    self.log(f"Source '{src.name}' ({src.kind}): reading the series page through the VPN ...")
                    entries = r.site_entries(self.env, src.kind, src, cfg, series_title, pre, set(), all_mirrors=True,
                                             wanted=eps, later=later, notes=notes, cache=cache, fresh=fresh,
                                             probe_runner=self._probe_by_host)
                    if entries is None:
                        self._progress(call="source_failed", args=(src.name,))
                        return {"failed": True, "notes": notes}
                else:
                    what = "playlist" if src.playlist_url else f"search '{src.search} season {src.season}'"
                    self.log(f"Source '{src.name}' (youtube): reading {what} through the VPN ...")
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
        from donghua import planner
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
        rows = planner.build_plan(entries, series=series_title, default_season=src.season,
                                  season_offset=src.season_offset, episode_offset=src.episode_offset,
                                  min_min=cfg.min_minutes, max_min=cfg.max_minutes, sonarr_eps=eps,
                                  done_check=lane["done"], allow_fallback=cfg.allow_fallback, alternatives=True,
                                  target_season=r.target_season(src), ignored=(ignored := []),
                                  owned_check=lane["owned"], site_max_min=r.site_max_minutes(cfg))
        note = planner.out_of_season_note(src.kind, len(ignored), r.target_season(src))
        if note:
            self.log(note)
            self.scan_notes.append(note)
        planner.mark_alternatives(rows, series_title, src.kind, claimed)
        for row in rows:                     # v7.18: a held (too long / too short) post is listed, and logged once
            if row.status == planner.HELD and not row.alt:
                self.log(r.duration_note(src.kind, row).replace("not downloaded", "not ticked"))
        rows = planner.collapse_owned(rows, seen_owned, series_title)   # v7.16: one locked row per owned episode
        if eps is None:                      # no Sonarr titles: show TMDB episode names instead of TBA (display only)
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
    # only): no VPN bring-up, no docker, no leak check. Site searches and downloads stay on the VPN. ----
    def tmdb_env(self) -> dict:
        """The TMDB credentials from .env (or the process env) as {NAME: value} for the in-process client only.
        Never passed to a container; never logged, printed or written."""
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
        self.log("Find show: TMDB search (direct, not through the VPN) ...")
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
        self.log("Find show: TMDB series (direct, not through the VPN) ...")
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
        from donghua import tmdb
        if not getattr(src, "tmdb_id", 0):
            return {}
        try:
            with open(os.path.join(self.run.CACHE, "tmdb", f"{src.tmdb_id}.json"), encoding="utf-8") as f:
                ser = tmdb.series_from_json(json.load(f))
        except (OSError, ValueError, KeyError, TypeError):
            return {}
        return {(src.season, n): t for n, t in tmdb.episode_names(ser, src.season).items()}

    # ---- "Find show": search all sources for a title (nothing is chosen here; the user picks) ----
    def find_show(self, title: str, season: int, kinds=model.SOURCES, alt_titles=()) -> dict:
        """-> {kind: [candidate dict] | "error text"}. Site candidates: {title, url, kind, status} from the
        site's own /?s= search (one polite fetch each; animekill, whose search is JS-only: its anime sitemap plus
        up to 4 series pages to drop short dramas, via `worker site-search`). YouTube: {id, title, url, kind, se}
        from a yt-dlp search, only hits naming the show. All traffic goes through the VPN container (leak guard
        first). alt_titles (TMDB original / alternative names, v7.7): a source that finds nothing under `title`
        is asked again under each of them (in order, first non-empty answer wins)."""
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
                out[kind] = self._find_kind(kind, name, season)
                if out[kind]:
                    break
        return out

    def _find_kind(self, kind: str, title: str, season: int):
        """One source, one name -> [candidates] | [] (nothing) | "error text"."""
        from donghua import discovered
        from donghua.sources import animekhor, animexin, donghuastream, lmanime
        r = self.run
        if kind == "animekill":
            path = os.path.join(r.WORK, "find_animekill.json")
            if os.path.isfile(path):
                os.remove(path)
            self.log("Find show: animekill sitemap search through the VPN ...")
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
            self.log(f"Find show: {kind} search through the VPN ...")
            if self._worker(self.env, "fetch", url, f"/work/{dest}", "3", "0") != 0 or not os.path.isfile(path):
                return "search failed (see the log)"
            with open(path, encoding="utf-8", errors="replace") as f:
                return [vars(h) for h in mod.parse_search(f.read())]
        if kind == "youtube":
            self.log("Find show: YouTube search through the VPN ...")
            path = os.path.join(r.WORK, "find_yt.json")
            if os.path.isfile(path):
                os.remove(path)
            q = f"ytsearch20:{title} season {int(season)}"
            if self._worker(self.env, "flat", q, "/work/find_yt.json") != 0 or not os.path.isfile(path):
                return "search failed (see the log)"
            return discovered.youtube_candidates(r.jload("find_yt.json"), title, season,
                                                 self.cfg.min_minutes, self.cfg.max_minutes)
        return "unknown source"

    def save_pick(self, title: str, season: int, picks: dict, offsets: dict | None = None,
                  tmdb_id: int | None = None) -> str:
        """Persist the user's pick (+ optional per-source episode offsets, TMDB id) to shows_discovered.ini
        (settings.ini is never written) and reload."""
        from donghua import discovered
        sec = discovered.save_pick(self.discovered_path, title, season, picks, offsets, tmdb_id)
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
                             source=e.source, mirror=e.mirror, subs=x.get("subs", ""), mirror_label=e.mirror_label)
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
