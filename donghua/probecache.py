"""Mirror probe result cache (v7.16). Host-side only: the worker never reads or writes it, so it works with the
current image. Key = the mirror's exact ytdlp_url (no query parameter is dropped: none is proven volatile - the
embed URLs of ok.ru / dailymotion / rumble carry the video id in the path and no signed or expiring parameter).

Value = {sizes, pass, duration, subs_en, upload_date, probed_at}. Only SUCCESSFUL probes (a format list was read)
are stored; errors (dead upload, 403, timeout, rate limit) are never cached, because they are usually transient and
a cached error would hide a mirror that came back, while re-probing a dead mirror costs one probe. `pass` is kept
for the record, but readers recompute it from `sizes` with the current min_1080_rule.

The file is cache/probe_cache.json (cache/ is gitignored), written atomically (tmp + os.replace). A missing file
starts empty; a corrupt one starts empty with one log line. Thread-safe (parallel scan lanes share one instance)."""
from __future__ import annotations

import json
import os
import threading
import time

DAY = 86400.0
DEFAULT_DAYS = 7.0
FIELDS = ("sizes", "pass", "duration", "subs_en", "upload_date")


def cacheable(v: dict) -> bool:
    """A worker `tried` entry worth caching: a real format list, no error."""
    return isinstance(v, dict) and "error" not in v and isinstance(v.get("sizes"), list)


class ProbeCache:
    def __init__(self, path: str, days: float = DEFAULT_DAYS, log=lambda msg: None, clock=time.time):
        self.path, self.ttl, self.log, self.clock = path, max(0.0, float(days)) * DAY, log, clock
        self._lock = threading.Lock()
        self.data: dict = {}
        self.hits = self.stored = 0
        self._load()

    def _load(self) -> None:
        if not os.path.isfile(self.path):
            return
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError("not an object")
            self.data = {k: v for k, v in data.items() if isinstance(v, dict) and cacheable(v)}
        except (OSError, ValueError) as exc:
            self.data = {}
            self.log(f"probe cache unreadable ({type(exc).__name__}), starting empty: {os.path.basename(self.path)}")

    def get(self, url: str):
        """-> (entry dict, age in days) for a fresh entry, else None."""
        with self._lock:
            v = self.data.get(url)
            if not v:
                return None
            age = self.clock() - float(v.get("probed_at") or 0)
            if age < 0 or age >= self.ttl:
                return None
            self.hits += 1
            return dict(v), age / DAY

    def put(self, url: str, v: dict) -> bool:
        if not url or not cacheable(v):
            return False
        with self._lock:
            self.data[url] = {**{k: v.get(k) for k in FIELDS}, "upload_date": v.get("upload_date") or "",
                              "probed_at": self.clock()}
            self.stored += 1
            return True

    def save(self) -> None:
        """Atomic write; expired entries are dropped. Never raises (the cache is an optimisation)."""
        with self._lock:
            now = self.clock()
            keep = {k: v for k, v in self.data.items() if now - float(v.get("probed_at") or 0) < self.ttl}
            try:
                os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
                tmp = f"{self.path}.{os.getpid()}.{threading.get_ident()}.tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(keep, f)
                os.replace(tmp, self.path)
                self.data = keep
            except OSError as exc:
                self.log(f"probe cache not saved ({type(exc).__name__})")


def age_text(days: float) -> str:
    return f"(cached, {int(days)}d old)"
