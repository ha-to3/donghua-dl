"""LiteEngine: the shared EngineCore with a local worker process instead of compose containers, and no VPN.

`self.run` is donghua.runcore. The worker is `<lite cli> worker ...` (lite/worker_host.py); cancelling = terminating that
process. Tools (yt-dlp, ffmpeg, ffprobe, deno) must exist before a scan or download starts.
"""
from __future__ import annotations

import os

from donghua import runcore
from gui.engine_core import DownloadCancelled, EngineCore, EngineError, ScanCancelled

from . import paths, tools, worker_host


class LiteEngine(EngineCore):
    lite = True
    via = ""

    def __init__(self, home: str | None = None, tools_dir: str | None = None):
        super().__init__(os.path.abspath(home) if home else paths.home())
        self.tools_dir = tools_dir or paths.tools_dir()
        self.vpn_mode = "none"
        self.run = runcore
        self._bind_run()

    # ---- wiring ----
    def _bind_run(self) -> None:
        r, h = self.run, self.home
        r.HERE, r.CACHE = h, os.path.join(h, "cache")
        r.WORK, r.SUBCHECK = os.path.join(r.CACHE, "work"), os.path.join(r.CACHE, "subcheck")
        r.bind(worker=lambda: self._worker, say=lambda: self._say, work=lambda: r.WORK)

    def _apply_net(self, cfg) -> None:
        cfg.vpn, cfg.flaresolverr = "none", "off"        # the lite build has neither a VPN nor FlareSolverr

    # ---- startup ----
    def startup_errors(self) -> list:
        """Missing config / missing tools, in plain words (the GUI shows the tools one as a banner, never a crash)."""
        errs = []
        if not os.path.isfile(self.settings_path):
            errs.append(f"settings.ini is missing in {self.home}.")
        msg = tools.missing_text(self.tools_dir)
        if msg:
            errs.append(msg)
        return errs

    def tools_missing(self) -> str:
        return tools.missing_text(self.tools_dir)

    def update_tools(self, progress=None, opener=None) -> dict:
        return tools.update_tools(self.tools_dir, opener=opener, progress=progress)

    def shutdown(self) -> None:
        """Nothing to stop: no containers, no VPN."""

    # ---- worker process ----
    def _prepare_env(self) -> None:
        msg = self.tools_missing()
        if msg:
            raise EngineError(msg)
        r = self.run
        cookies = self.cfg.cookies_file if self.cfg.cookies_file and os.path.isfile(self.cfg.cookies_file) \
            else os.path.join(r.CACHE, "cookies.txt")
        if not os.path.isfile(cookies):
            open(cookies, "w").close()
        for d in (self.staging, r.WORK, r.SUBCHECK):
            os.makedirs(d, exist_ok=True)
        self.env = dict(os.environ, DONGHUA_LITE="1", DONGHUA_WORK=r.WORK, DONGHUA_STAGING=self.staging,
                        DONGHUA_SUBCHECK=r.SUBCHECK, COOKIES_FILE=cookies, DONGHUA_COOKIES=cookies,
                        MIN_1080_RULE=self.cfg.min_1080_rule, PYTHONIOENCODING="utf-8", PYTHONUTF8="1",
                        **tools.tools_env(self.tools_dir), **worker_host.env_extra())

    def _worker(self, env, *args, on_line=None, download: bool = False) -> int:
        """run.worker() replacement: `<lite cli> worker <args>` as a child process, output streamed line by line.
        `on_line` is this call's own callback (several downloads run at once); `download=True` follows the download
        cancel flag and registers the call so cancel_downloads() terminates exactly those processes."""
        cancel, exc = (self._dl_cancel, DownloadCancelled("Download cancelled")) if download else \
            (self._cancel, ScanCancelled("Scan cancelled"))
        with self._proc_lock:
            self._seq += 1
            name = f"lite-w{os.getpid()}-{self._seq}"
            if download:
                self._dl_names.add(name)
        try:
            if cancel.is_set():
                raise exc
            hook = (lambda ln: self._on_line(ln, on_line)) if on_line else self._on_line
            rc = self._stream(worker_host.command(*args), hook, name, cancel)
            if cancel.is_set():
                raise exc
            return rc
        finally:
            if download:
                with self._proc_lock:
                    self._dl_names.discard(name)
