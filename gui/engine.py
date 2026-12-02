"""Docker build of the GUI backend: the same planner / worker / leak guard / history that run.py uses.

The scan / Find show / download / settings logic is shared with the lite build and lives in gui/engine_core.py
(EngineCore); this module adds what needs Docker: the compose worker containers, VPN bring-up + leak guard, the
container cancel. The helpers run.py exposes (site_entries, probe_ids, make_checks, youtube_entries, origin, ...) are
reused; only run.worker / run.say are re-pointed (in this process only) so that the worker's output is streamed to
the GUI instead of a console, and the project paths follow the exe location when frozen.
"""
from __future__ import annotations

import os
import subprocess
import sys

from donghua import netmode
from gui import model
from gui.engine_core import (DownloadCancelled, EngineCore, EngineError, ScanCancelled, ScanResult,   # noqa: F401
                             _NOLOCK, _flags)


def project_home() -> str:
    env = os.environ.get("DONGHUA_HOME")
    if env:
        return os.path.abspath(env)
    if getattr(sys, "frozen", False):
        d = os.path.dirname(sys.executable)
        return os.path.dirname(d) if os.path.basename(d).lower() == "dist" else d
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Engine(EngineCore):
    def __init__(self, home: str | None = None):
        super().__init__(home or project_home())
        self.started_vpn = False           # True when this process brought the VPN up (then it takes it down)
        self.started_services: list = []   # v7.23: the compose services this process started (the only ones it stops)
        self.vpn_mode = "gluetun"          # v7.23: [network] vpn of the loaded settings.ini
        self.net_env: dict = {}            # v7.23: DONGHUA_VPN_MODE etc. for compose and the worker container
        import run
        self.run = run
        self._bind_run()

    # ---- wiring ----
    def _bind_run(self) -> None:
        r, h = self.run, self.home
        r.install_hooks()                  # runcore -> this run module (a lite engine may have bound its own)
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

    def _rm_containers(self, names) -> None:
        if not names:
            return
        try:
            subprocess.run(["docker", "rm", "-f", *names], capture_output=True, timeout=60, creationflags=_flags())
        except (OSError, subprocess.SubprocessError):
            pass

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
