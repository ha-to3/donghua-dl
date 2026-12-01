"""Structured download progress (v7.11). Shared by the worker (emits) and the GUI (parses). No network, no Qt.

The worker prints, in addition to every existing line, at most ~2 lines per second per episode:
    [dlprogress] {"id": "<job id>", "downloaded": <bytes>, "total": <bytes or null>, "speed": <bytes/s or null>,
                  "phase": "download" | "post"}
`downloaded` / `total` add up every part of the episode (merged video + audio). `total` is yt-dlp's total_bytes or
total_bytes_estimate (or the formats' filesize / filesize_approx when known up front), null while unknown.
phase "post" = ffprobe + subtitle check + atomic move. Parsing never raises: unknown lines give None.
"""
from __future__ import annotations

import json
import re
import time

PREFIX = "[dlprogress] "
INTERVAL = 0.5          # seconds between two emitted lines (~2 per second)

_UNITS = {"B": 1, "KIB": 1024, "MIB": 1024 ** 2, "GIB": 1024 ** 3, "TIB": 1024 ** 4,
          "KB": 1000, "MB": 1000 ** 2, "GB": 1000 ** 3, "TB": 1000 ** 4}
_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# classic yt-dlp line: "[download]  63.0% of ~ 123.40MiB at 4.20MiB/s ETA 00:12 (frag 3/9)"
_OLD = re.compile(r"\[download\]\s+(?P<pct>\d{1,3}(?:\.\d+)?)%(?:\s+of\s+~?\s*(?P<size>[\d.]+)\s*(?P<su>[KMGT]?i?B))?"
                  r"(?:\s+at\s+(?P<speed>[\d.]+)\s*(?P<vu>[KMGT]?i?B)/s)?", re.I)


def _num(v):
    """A finite non-negative number or None (bool / str / nan / inf / negative are rejected)."""
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v) if v == v and v not in (float("inf"), float("-inf")) and v >= 0 else None


def is_line(line: str) -> bool:
    return (line or "").lstrip().startswith(PREFIX.strip())


def format_line(job_id, downloaded, total, speed, phase="download") -> str:
    return PREFIX + json.dumps({"id": job_id, "downloaded": int(downloaded or 0),
                                "total": int(total) if total else None,
                                "speed": int(speed) if speed else None, "phase": phase}, separators=(",", ":"))


def parse_line(line: str):
    """[dlprogress] line -> {id, downloaded, total, speed, phase} or None."""
    try:
        s = (line or "").strip()
        if not s.startswith(PREFIX.strip()):
            return None
        d = json.loads(s[len(PREFIX.strip()):])
        if not isinstance(d, dict):
            return None
        downloaded = _num(d.get("downloaded"))
        if downloaded is None:
            return None
        phase = d.get("phase") if d.get("phase") in ("download", "post") else "download"
        return {"id": str(d.get("id", "")), "downloaded": downloaded, "total": _num(d.get("total")) or None,
                "speed": _num(d.get("speed")) or None, "phase": phase}
    except Exception:      # noqa: BLE001 - garbage in, None out
        return None


def parse_ytdlp_line(line: str):
    """Old `[download]  63.0% of ~123.4MiB at 4.2MiB/s` line -> {pct, total, speed} (total / speed may be None) or None."""
    try:
        m = _OLD.search(_ANSI.sub("", line or ""))
        if not m:
            return None
        pct = float(m["pct"])
        if not 0 <= pct <= 100:
            return None
        total = float(m["size"]) * _UNITS[m["su"].upper()] if m["size"] else None
        speed = float(m["speed"]) * _UNITS[m["vu"].upper()] if m["speed"] else None
        return {"pct": pct, "total": total, "speed": speed}
    except Exception:      # noqa: BLE001
        return None


class Tracker:
    """yt-dlp progress_hook adapter: sums the parts, throttles, calls emit(line). Never raises into yt-dlp."""

    def __init__(self, job_id, emit=print, clock=time.monotonic, interval: float = INTERVAL):
        self.job_id, self.emit, self.clock, self.interval = job_id, emit, clock, interval
        self.files: dict = {}          # filename -> [downloaded, total or None]
        self.expected = None           # sum of the selected formats' sizes when yt-dlp knows them up front
        self.speed = None
        self.last = None
        self.phase = "download"

    def _totals(self):
        down = sum(f[0] for f in self.files.values())
        seen = sum(f[1] for f in self.files.values() if f[1])
        total = max(self.expected or 0, seen) or None
        if total and total < down:
            total = down
        return down, total

    def hook(self, d) -> None:
        try:
            if self.phase == "post" or not isinstance(d, dict):
                return
            status = d.get("status")
            if status not in ("downloading", "finished"):
                return
            key = d.get("filename") or (d.get("info_dict") or {}).get("format_id") or "?"
            got = _num(d.get("downloaded_bytes")) or 0.0
            tot = _num(d.get("total_bytes")) or _num(d.get("total_bytes_estimate")) or None
            if status == "finished":
                tot = got or tot
            self.files[key] = [got, tot]
            self.speed = _num(d.get("speed")) if status == "downloading" else self.speed
            fmts = (d.get("info_dict") or {}).get("requested_formats")
            if fmts and self.expected is None:
                sizes = [_num(f.get("filesize")) or _num(f.get("filesize_approx")) or 0.0 for f in fmts]
                if all(sizes):
                    self.expected = float(sum(sizes))
            now = self.clock()
            if status == "downloading" and self.last is not None and now - self.last < self.interval:
                return
            self._send(now)
        except Exception:      # noqa: BLE001 - progress must never break a download
            pass

    def _send(self, now) -> None:
        down, total = self._totals()
        self.last = now
        self.emit(format_line(self.job_id, down, total, self.speed, self.phase))

    def post(self) -> None:
        """The download itself is over: ffprobe + subtitle check + move follow."""
        try:
            self.phase = "post"
            down, total = self._totals()
            self.emit(format_line(self.job_id, down, total or down, None, "post"))
        except Exception:      # noqa: BLE001
            pass
