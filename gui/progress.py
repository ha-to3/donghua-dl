"""Scan progress model (v7.9). Qt-free, no network: it only reads the worker's existing output lines and a few
explicit calls from the engine, and turns them into a 0-100 % value, an ETA and a stage text.

Weights (abstract "cost units", about one second of a polite scan each; requests are >= 1.5 s, probes slower):
  VPN up + leak check          15      (compose up, image check, leak-check container)
  series page                   5      (container start + 1 request)
  episode pages stage           3 + 2 per page     (container start + request + lmanime server sub-pages)
  mirror probe stage            3 + 6 per episode  (container start + yt-dlp info per mirror)
  YouTube playlist read         5,  YouTube probe stage 3 + 6 per video
N is not known up front: until the real N arrives it is estimated (the page count of the previous source of this
scan, else DEFAULT_N), always capped by the request budget; the estimate is replaced by the real N when it is read
("fetching K episode pages", "probing mirrors ... for M episode(s)", "[probe] n/N"). The shown percent never
goes backwards (it may stall while the total grows) and stays below 100 until finish().
ETA = remaining weight / recent speed (moving window, then smoothed); shown once >= 8 % of the work and >= 10 s."""
from __future__ import annotations

import re
import time
from collections import deque

W_VPN, W_SERIES, W_PAGES_BASE, W_PAGE, W_PROBE_BASE, W_PROBE, W_FLAT = 15.0, 5.0, 3.0, 2.0, 3.0, 6.0, 5.0
DEFAULT_N = 12
MIN_FRACTION, MIN_SECONDS, WINDOW_SECONDS, SMOOTH = 0.08, 10.0, 60.0, 0.3

WAITING, RUNNING, DONE, STOPPED, BUDGET, ERROR = "waiting", "scanning", "done", "stopped", "stopped (budget)", "error"

_SERIES = re.compile(r"\[(?P<k>[\w.-]+)-series\]")
_PAGES = re.compile(r"\[(?P<k>[\w.-]+)-pages\]\s+(?P<n>\d+)/(?P<t>\d+)\b")
_PROBE = re.compile(r"\[probe\]\s+(?P<n>\d+)/(?P<t>\d+)\b")
_FETCHING = re.compile(r"fetching (?P<n>\d+) episode pages?")
_PROBING = re.compile(r"probing mirrors .*? for (?P<n>\d+) episode")
_FLAT_N = re.compile(r"probing formats of (?P<n>\d+) candidate")
_BUDGET = re.compile(r"\d+ episode pages? not fetched: request budget")


def eta_text(seconds: float | None) -> str:
    """'estimating...' (None) / 'less than a minute left' / 'about N min left'."""
    if seconds is None:
        return "estimating..."
    if seconds < 60:
        return "less than a minute left"
    return f"about {max(2, int(round(seconds / 60.0)))} min left"


class _Source:
    def __init__(self, name: str, kind: str, label: str):
        self.name, self.kind, self.label = name, kind, label
        self.status = WAITING
        self.series_done = False
        self.pages_n: int | None = None        # real N (None = estimate)
        self.pages_i = 0
        self.probe_n: int | None = None
        self.probe_i = 0
        self.pages_over = False                # stage finished (all pages answered)
        self.probe_over = False
        self.dead = False                      # stopped / error: the rest of its work is dropped
        self.stage = ""


class ScanProgress:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.reset()

    # ---- lifecycle ----
    def reset(self) -> None:
        self.active, self.finished = False, False
        self.sources: list[_Source] = []
        self.cur: _Source | None = None
        self.budget = 40
        self.vpn_done_flag = False
        self.shown = 0.0
        self.t0 = 0.0
        self.samples: deque = deque()
        self.eta: float | None = None
        self.last_known_pages: int | None = None
        self.stage_text = ""
        self.parallel = False

    def begin(self, sources, budget: int = 40, parallel: bool = False) -> None:
        """sources: [(name, kind)] in try order. Starts the clock; the first stage is the VPN.
        parallel (v7.16): several sources run at once - lines are fed with feed(line, source=name), a running
        source shows its own stage ("probing 5/27") instead of just "scanning"."""
        self.reset()
        self.parallel = bool(parallel)
        kinds = [k for _n, k in sources]
        for name, kind in sources:
            label = kind if kinds.count(kind) == 1 else f"{name} ({kind})"
            self.sources.append(_Source(name, kind, label))
        self.budget = max(1, int(budget or 40))
        self.active, self.t0 = True, self.clock()
        self.stage_text = "Starting VPN and leak check"
        self._sample()

    def vpn_done(self) -> None:
        self.vpn_done_flag = True
        self._sample()

    def source_start(self, name: str) -> None:
        self.vpn_done_flag = True
        if not self.parallel:
            self._close_current()
        self.cur = next((s for s in self.sources if s.name == name and s.status == WAITING), None)
        if self.cur:
            self.cur.status = RUNNING
            self.cur.stage = "reading series page" if self.cur.kind != "youtube" else "reading playlist"
            self.stage_text = f"{self.cur.label}: {self.cur.stage}"
        self._sample()

    def _named(self, name: str | None):
        if name is None:
            return self.cur
        return next((s for s in self.sources if s.name == name), None)

    def source_end(self, name: str | None = None) -> None:
        """v7.16 (parallel): this source finished its fetch/probe work (DONE unless it already stopped/failed)."""
        s = self._named(name)
        if s and s.status == RUNNING:
            s.status = DONE
        if s and s.pages_n is not None and not s.dead:
            self.last_known_pages = s.pages_n
        self._sample()

    def source_failed(self, name: str | None = None) -> None:
        """The source ended with an error (series page / playlist read failed)."""
        s = self._named(name)
        if s:
            s.status, s.dead = ERROR, True
        self._sample()

    def source_skipped(self, name: str | None = None) -> None:
        s = self._named(name)
        if s:
            s.status, s.dead = STOPPED, True
        self._sample()

    def cancelled(self) -> None:
        """v7.16: the scan was cancelled - every unfinished source shows 'stopped'."""
        for s in self.sources:
            if s.status in (WAITING, RUNNING):
                s.status, s.dead = STOPPED, True
        self.stage_text = "Scan cancelled"
        self._sample()

    def finish(self) -> None:
        self._close_current()
        self.vpn_done_flag, self.finished = True, True
        self.shown, self.eta = 100.0, 0.0
        self.stage_text = "Scan finished"
        for s in self.sources:
            if s.status in (WAITING, RUNNING):
                s.status = DONE

    def _close_current(self) -> None:
        s = self.cur
        if s and s.status == RUNNING:
            s.status = DONE
        if s and s.pages_n is not None and not s.dead:
            self.last_known_pages = s.pages_n

    # ---- worker lines ----
    def feed(self, line: str, source: str | None = None) -> bool:
        """One worker / run.py output line (source: the source it belongs to, v7.16 parallel scans; None = the
        current one). Unknown lines are ignored; never raises. True when anything changed."""
        try:
            return self._feed((line or "").strip(), source)
        except Exception:      # noqa: BLE001 - progress must never break a scan
            return False

    def _feed(self, ln: str, source: str | None = None) -> bool:
        if not ln or not self.active:
            return False
        s = self._named(source) if source is not None else self.cur
        if ln.startswith("[vpn-check]"):
            if " OK" in ln[:20]:
                self.vpn_done_flag = True
                self._sample()
                return True
            return False
        if s is None:
            return False
        if ln.startswith("["):
            m = _PAGES.match(ln)
            if m:
                total, n = int(m["t"]), int(m["n"])
                s.pages_n, s.pages_i = total, n
                s.series_done = True
                s.stage = f"episode pages {n}/{total}"
                if n >= total:
                    s.pages_over = True
                return self._upd(s)
            m = _PROBE.match(ln)
            if m:
                total, n = int(m["t"]), int(m["n"])
                s.series_done = s.pages_over = True
                s.probe_n, s.probe_i = total, n
                s.stage = f"probing mirrors {n}/{total}"
                if n >= total:
                    s.probe_over = True
                return self._upd(s)
            m = _SERIES.match(ln)
            if m:
                if "SOURCE STOPPED" in ln:
                    s.status, s.dead = STOPPED, True
                    s.stage = "stopped"
                else:
                    s.series_done = True
                    s.stage = "series page read"
                return self._upd(s)
            if "SOURCE STOPPED" in ln:           # [kind-pages] SOURCE STOPPED ...
                s.status, s.dead = STOPPED, True
                s.stage = "stopped"
                return self._upd(s)
            return False
        if "SOURCE STOPPED" in ln:               # run.py: "SOURCE STOPPED for this run (kind): ..."
            s.status, s.dead = STOPPED, True
            s.stage = "stopped"
            return self._upd(s)
        m = _FETCHING.search(ln)
        if m:
            s.series_done = True
            s.pages_n, s.pages_i = int(m["n"]), 0
            s.pages_over = s.pages_n == 0
            if s.pages_n == 0:
                s.probe_n, s.probe_over = 0, True
            s.stage = f"episode pages 0/{s.pages_n}"
            return self._upd(s)
        m = _PROBING.search(ln)
        if m:
            s.series_done = s.pages_over = True
            s.probe_n, s.probe_i, s.probe_over = int(m["n"]), 0, int(m["n"]) == 0
            s.stage = f"probing mirrors 0/{s.probe_n}"
            return self._upd(s)
        m = _FLAT_N.search(ln)
        if m:
            s.series_done = True
            s.probe_n, s.probe_i = int(m["n"]), 0
            s.stage = f"probing formats 0/{s.probe_n}"
            return self._upd(s)
        if _BUDGET.search(ln):
            s.status = BUDGET
            return self._upd(s)
        return False

    def _upd(self, s: _Source) -> bool:
        self.stage_text = f"{s.label}: {s.stage}" if s.stage else self.stage_text
        self._sample()
        return True

    # ---- weights ----
    def _cap(self) -> int:
        return max(1, self.budget - 1)

    def _est_n(self) -> int:
        return min(self._cap(), self.last_known_pages if self.last_known_pages is not None else DEFAULT_N)

    def _source_weights(self, s: _Source) -> tuple:
        """-> (done, total) weight of one source."""
        if s.kind == "youtube":
            n = s.probe_n if s.probe_n is not None else self._est_n()
            total = W_FLAT + (W_PROBE_BASE + W_PROBE * n if n else 0)
            if s.dead:
                return (self._done_dead(s, total), self._done_dead(s, total))
            done = (W_FLAT if s.series_done else 0.0) + (W_PROBE * min(s.probe_i, n) if s.probe_n is not None else 0.0)
            if s.probe_n is not None:
                done += W_PROBE_BASE if s.probe_n else 0
            if s.status == DONE:
                done = total
            return (done, total)
        pn = s.pages_n if s.pages_n is not None else self._est_n()
        pn_eff = min(pn, self._cap())               # pages beyond the request budget cost nothing
        qn = s.probe_n if s.probe_n is not None else pn_eff
        pages_w = (W_PAGES_BASE + W_PAGE * pn_eff) if pn_eff else 0.0
        probe_w = (W_PROBE_BASE + W_PROBE * qn) if qn else 0.0
        total = W_SERIES + pages_w + probe_w
        if s.dead:
            return (self._done_dead(s, total), self._done_dead(s, total))
        done = W_SERIES if s.series_done else 0.0
        if s.pages_over:
            done += pages_w
        elif s.pages_n is not None and pn_eff:
            done += W_PAGES_BASE + W_PAGE * min(s.pages_i, pn_eff)
        if s.probe_over:
            done += probe_w
        elif s.probe_n is not None and qn:
            done += W_PROBE_BASE + W_PROBE * min(s.probe_i, qn)
        if s.status == DONE:
            done = total
        return (done, total)

    @staticmethod
    def _done_dead(s: _Source, total: float) -> float:
        return 0.0        # a stopped / failed source counts as zero work (its total is dropped from both sides)

    def weights(self) -> tuple:
        done = W_VPN if self.vpn_done_flag else 0.0
        total = W_VPN
        for s in self.sources:
            d, t = self._source_weights(s)
            done, total = done + d, total + t
        return done, total

    # ---- percent / ETA ----
    def _sample(self) -> None:
        if not self.active:
            return
        done, total = self.weights()
        raw = 100.0 * done / total if total else 0.0
        self.shown = max(self.shown, min(raw, 99.0))
        t = self.clock()
        if not self.samples or self.samples[-1][1] != done:
            self.samples.append((t, done))
        while len(self.samples) > 2 and t - self.samples[0][0] > WINDOW_SECONDS:
            self.samples.popleft()
        elapsed = t - self.t0
        if done / total < MIN_FRACTION or elapsed < MIN_SECONDS or total <= done:
            return
        t_old, d_old = self.samples[0]
        rate = (done - d_old) / (t - t_old) if t - t_old >= MIN_SECONDS and done > d_old else done / elapsed
        if rate <= 0:
            return
        raw_eta = (total - done) / rate
        self.eta = raw_eta if self.eta is None else SMOOTH * raw_eta + (1 - SMOOTH) * self.eta

    @property
    def percent(self) -> int:
        return 100 if self.finished else int(self.shown)

    def eta_seconds(self) -> float | None:
        if self.eta is None or self.finished:
            return self.eta
        # the stored value was valid at the last sample: age it so the text keeps falling between lines
        last = self.samples[-1][0] if self.samples else self.t0
        return max(0.0, self.eta - (self.clock() - last))

    def text(self) -> str:
        if self.finished:
            return "Scan finished - 100%"
        return f"Scanning - {self.percent}% - {eta_text(self.eta_seconds())}"

    def snapshot(self) -> dict:
        self._sample()
        return {"mode": "scan", "active": self.active and not self.finished, "percent": self.percent, "text": self.text(),
                "stage": self.stage_text,
                "sources": [(s.label, self._status_text(s)) for s in self.sources]}

    def _status_text(self, s: _Source) -> str:
        """Serial: the plain status. Parallel (v7.16): a running source shows its own stage, shortened
        ("probing 5/27", "pages 3/12")."""
        if not getattr(self, "parallel", False) or s.status != RUNNING or not s.stage:
            return s.status
        return (s.stage.replace("probing mirrors", "probing").replace("probing formats", "probing")
                .replace("episode pages", "pages"))
