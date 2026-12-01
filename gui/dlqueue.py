"""Download queue progress model (v7.11). Qt-free, no network. Fed by the worker's `[dlprogress]` lines (or, with an
older image, yt-dlp's own `[download]  63.0% of ~ 123MiB at 4MiB/s` lines) plus explicit episode start / end calls.

Overall percent = work done / work total across the queue, in bytes:
  * episode size = yt-dlp's total (total_bytes / total_bytes_estimate, merged video + audio parts added up);
  * not known yet -> ESTIMATED as the average of the known sizes (finished episodes, or running ones that have
    reported a total); with none known, DEFAULT_BYTES (350 MiB: a ~20 min 1080p episode). The estimate is replaced
    by the real size as soon as it arrives, so the total is corrected while the queue runs;
  * post-download steps (ffprobe + subtitle check + atomic move) weigh POST_WEIGHT (3 %) of the episode size, done
    when the episode ends OK;
  * a failed or skipped (cancelled) episode counts as done: its remaining bytes leave the total (it keeps only what
    it already downloaded), so the bar still reaches the end.
The shown percent never goes backwards (it may stall while the total grows) and stays at 99 until finish().
ETA = remaining work / recent speed (v7.9 helpers: moving window, then smoothing; shown after MIN_SECONDS and
MIN_FRACTION of the work), text from progress.eta_text. Thread-safe: the queue thread feeds, the UI thread reads."""
from __future__ import annotations

import threading
import time
from collections import deque

from donghua import dlprogress
from gui.progress import MIN_FRACTION, MIN_SECONDS, SMOOTH, WINDOW_SECONDS, eta_text

DEFAULT_BYTES = 350 * 1024 * 1024
POST_WEIGHT = 0.03
PENDING, RUNNING, OK, FAILED, SKIPPED = "pending", "running", "done", "failed", "skipped"


class _Ep:
    def __init__(self, label: str, detail: str):
        self.label, self.detail = label, detail          # "S03E07", "animexin / ok.ru"
        self.state = PENDING
        self.total: float | None = None                  # real size (None = unknown)
        self.downloaded = 0.0
        self.post = False
        self.pct_hint: float | None = None               # old-format [download] percent
        self.speed: float | None = None                  # bytes/s of THIS episode's last progress line


class QueueProgress:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self._lock = threading.RLock()
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self.eps: list[_Ep] = []
            self.active = self.finished = self.cancelling = False
            self.cur = -1                                # last episode started (the serial queue's "current")
            self.shown = 0.0
            self.t0 = 0.0
            self.samples: deque = deque()
            self.eta: float | None = None

    @property
    def speed(self) -> float | None:
        """Overall speed = the sum over the RUNNING episodes' last known speeds (None while none reports one)."""
        with self._lock:
            known = [e.speed for e in self.eps if e.state == RUNNING and e.speed]
            return sum(known) if known else None

    def running(self) -> list:
        """Indexes of the episodes running right now (several with parallel downloads), in queue order."""
        with self._lock:
            return [i for i, e in enumerate(self.eps) if e.state == RUNNING]

    # ---- lifecycle ----
    def begin(self, labels) -> None:
        """labels: [(se, 'source / mirror')] in queue order."""
        with self._lock:
            self.reset()
            self.eps = [_Ep(*(x if isinstance(x, (tuple, list)) else (str(x), ""))) for x in labels]
            self.active, self.t0 = True, self.clock()
            self._sample()

    def start(self, i: int) -> None:
        with self._lock:
            if 0 <= i < len(self.eps):
                self.cur = i
                self.eps[i].state = RUNNING
                self.eps[i].speed = None
                self._sample()

    def end(self, i: int, state: str) -> None:
        """state: OK / FAILED / SKIPPED."""
        with self._lock:
            if not 0 <= i < len(self.eps):
                return
            ep = self.eps[i]
            ep.state = state
            if state == OK and not ep.total:
                ep.total = max(ep.downloaded, 1.0)
            if state != OK:
                ep.total = ep.downloaded                 # remaining bytes leave the total
            ep.speed = None
            self._sample()

    def cancel(self) -> None:
        with self._lock:
            self.cancelling = True

    def finish(self) -> None:
        with self._lock:
            for ep in self.eps:
                if ep.state in (PENDING, RUNNING):
                    ep.state = SKIPPED
                    ep.total = ep.downloaded
            self.finished, self.shown, self.eta = True, 100.0, 0.0
            self.active = False

    # ---- lines ----
    def feed(self, line: str, i: int | None = None) -> bool:
        """One worker output line of episode `i` (v7.20: with parallel downloads every worker's lines are fed with its
        own episode index, so they never mix; None = the last started episode, the serial queue). Unknown / garbage
        lines are ignored; never raises. True when anything changed."""
        try:
            with self._lock:
                return self._feed(line, self.cur if i is None else i)
        except Exception:      # noqa: BLE001 - progress must never break the queue
            return False

    def _feed(self, line: str, i: int) -> bool:
        if not self.active or not (0 <= i < len(self.eps)) or self.eps[i].state != RUNNING:
            return False
        ep = self.eps[i]
        d = dlprogress.parse_line(line)
        if d is not None:
            ep.downloaded = max(ep.downloaded, d["downloaded"])
            if d["total"]:
                ep.total = max(d["total"], ep.downloaded)
            ep.post = ep.post or d["phase"] == "post"
            if d["speed"]:
                ep.speed = d["speed"]
            self._sample()
            return True
        old = dlprogress.parse_ytdlp_line(line)
        if old is None:
            return False
        ep.pct_hint = old["pct"]
        if old["total"]:
            ep.total = max(ep.total or 0.0, old["total"])
            ep.downloaded = max(ep.downloaded, ep.total * old["pct"] / 100.0)
        if old["speed"]:
            ep.speed = old["speed"]
        self._sample()
        return True

    # ---- sizes / work ----
    def _estimate(self) -> float:
        known = [e.total for e in self.eps if e.total and e.state in (OK, RUNNING)]
        return sum(known) / len(known) if known else float(DEFAULT_BYTES)

    def _size(self, ep: _Ep, est: float) -> float:
        return max(ep.total if ep.total else est, ep.downloaded)

    def work(self) -> tuple:
        """-> (done, total) in bytes (post steps included as POST_WEIGHT of the size)."""
        est = self._estimate()
        done = total = 0.0
        for ep in self.eps:
            if ep.state in (FAILED, SKIPPED):
                done, total = done + ep.downloaded, total + ep.downloaded
                continue
            s = self._size(ep, est)
            total += s * (1 + POST_WEIGHT)
            if ep.state == OK:
                done += s * (1 + POST_WEIGHT)
            elif ep.state == RUNNING:
                done += min(ep.downloaded, s)
        return done, total

    def _sample(self) -> None:
        if not self.active:
            return
        done, total = self.work()
        raw = 100.0 * done / total if total else 0.0
        self.shown = max(self.shown, min(raw, 99.0))
        t = self.clock()
        if not self.samples or self.samples[-1][1] != done:
            self.samples.append((t, done))
        while len(self.samples) > 2 and t - self.samples[0][0] > WINDOW_SECONDS:
            self.samples.popleft()
        elapsed = t - self.t0
        if total <= done or done <= 0 or done / total < MIN_FRACTION or elapsed < MIN_SECONDS:
            return
        t_old, d_old = self.samples[0]
        rate = (done - d_old) / (t - t_old) if t - t_old >= MIN_SECONDS and done > d_old else done / elapsed
        if rate <= 0:
            return
        raw_eta = (total - done) / rate
        self.eta = raw_eta if self.eta is None else SMOOTH * raw_eta + (1 - SMOOTH) * self.eta

    # ---- output ----
    @property
    def percent(self) -> int:
        return 100 if self.finished else int(self.shown)

    def eta_seconds(self) -> float | None:
        with self._lock:
            if self.eta is None or self.finished:
                return self.eta
            last = self.samples[-1][0] if self.samples else self.t0
            return max(0.0, self.eta - (self.clock() - last))

    def counts(self) -> dict:
        c = {s: 0 for s in (OK, FAILED, SKIPPED)}
        for ep in self.eps:
            if ep.state in c:
                c[ep.state] += 1
        return c

    def text(self) -> str:
        if self.finished:
            return "Downloads finished - 100%"
        if self.cancelling:
            return f"Cancelling after current episode... - {self.percent}%"
        n = len(self.eps)
        ended = sum(1 for e in self.eps if e.state not in (PENDING, RUNNING))
        k = min(n, ended + max(1, sum(1 for e in self.eps if e.state == RUNNING)))   # serial: ended + 1
        return f"Downloading {k}/{n} - {self.percent}% - {eta_text(self.eta_seconds())}"

    def _pct_text(self, ep: _Ep) -> str:
        est = self._estimate()
        if ep.total and ep.downloaded:
            return f"{min(99, int(100.0 * ep.downloaded / max(ep.total, 1.0)))}%"
        if ep.pct_hint is not None:
            return f"{int(ep.pct_hint)}%"
        if ep.downloaded and est:
            return f"{min(99, int(100.0 * ep.downloaded / max(est, 1.0)))}%"
        return "starting"

    @staticmethod
    def _speed_text(speed) -> str:
        return f"{speed / 1e6:.1f} MB/s" if speed else "- MB/s"

    def current_line(self) -> str:
        """One running episode (the serial queue): 'S03E07 - animexin / ok.ru - 60% - 4.2 MB/s'. Several running
        (v7.20): 'S03E07 60% | S03E08 12% - 8.4 MB/s' (each episode's own percent, the speeds added up)."""
        run = [self.eps[i] for i in self.running()]
        if not run:
            return ""
        if len(run) > 1:
            parts = [f"{e.label} {'checking' if e.post else self._pct_text(e)}" for e in run]
            return f"{' | '.join(parts)} - {self._speed_text(self.speed)}"
        ep = run[0]
        head = " - ".join(x for x in (ep.label, ep.detail) if x)
        if ep.post:
            return f"{head} - checking the file"
        return f"{head} - {self._pct_text(ep)} - {self._speed_text(ep.speed)}"

    def snapshot(self) -> dict:
        with self._lock:
            if self.active:
                self._sample()
            c = self.counts()
            return {"mode": "download", "active": self.active and not self.finished, "percent": self.percent,
                    "text": self.text(), "stage": self.current_line(),
                    "detail": f"done {c[OK]} | failed {c[FAILED]} | skipped {c[SKIPPED]}",
                    "sources": []}
