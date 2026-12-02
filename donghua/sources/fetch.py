"""Polite HTTP fetcher: browser UA, minimum gap between requests, on-disk HTML cache, request budget,
challenge bypass through a FlareSolverr sidecar.

It runs inside the VPN container (worker.py), so every site request leaves through the tunnel; the
FlareSolverr sidecar shares the same Gluetun network namespace, so the bypass does too.
Page content is treated as data only. robots.txt is not used (owner decision); only the explicit
'blackhole' bot-trap URL check stays.

Status handling (one rule per case):
  - challenge page (Cloudflare / Turnstile markers, any status): solved through FlareSolverr, one retry;
    both attempts failing raises SourceBlocked.
  - bare 403 / 503 / 429 without challenge markers: SourceBlocked at once, no retry, no more requests.
  - any other HTTP error: a plain FetchError for that one page.
SourceBlocked means "stop this source for this run"; the caller keeps the other sources going.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from typing import Callable, Optional
from urllib.parse import urlsplit

from . import cffi_session

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/124.0.0.0 Safari/537.36")
FORBIDDEN = "blackhole"        # bot trap: never request such a URL
FLARE_OFF_TEXT = "enable flaresolverr to use this site"   # [network] flaresolverr = off and a challenge page was seen
LITE_BLOCK_TEXT = "needs Docker mode with FlareSolverr - see README"   # lite build (DONGHUA_LITE=1): no bypass exists
BLOCK_STATUS = (403, 503, 429)
# Markers of an interstitial challenge. Deliberately NOT '/cdn-cgi/challenge-platform' alone: Cloudflare injects
# that script into ordinary pages too.
CHALLENGE_MARKERS = ("<title>just a moment", "<title>attention required! | cloudflare", "cf-browser-verification",
                     "_cf_chl_opt", "checking your browser before accessing", "enable javascript and cookies to continue",
                     "challenges.cloudflare.com/turnstile/v0/api.js?onload=")


class FetchError(Exception):
    pass


class SourceBlocked(FetchError):
    """The site refuses us (bare 403/503/429, or a challenge we could not solve): stop this source for the run."""


def is_challenge(body: str, headers=None) -> bool:
    if headers is not None and str(headers.get("cf-mitigated", "")).lower() == "challenge":
        return True
    low = body[:200_000].lower()
    return any(m in low for m in CHALLENGE_MARKERS)


class FlareSolverr:
    """Client for a FlareSolverr sidecar (POST /v1 request.get). The sidecar shares Gluetun's netns."""

    def __init__(self, url: str, timeout_ms: int = 60_000, ready_wait: float = 60.0):
        self.url, self.timeout_ms, self.ready_wait = url, timeout_ms, ready_wait

    def fetch(self, page_url: str) -> str:
        payload = json.dumps({"cmd": "request.get", "url": page_url, "maxTimeout": self.timeout_ms}).encode()
        req = urllib.request.Request(self.url, data=payload, headers={"Content-Type": "application/json"})
        deadline = time.monotonic() + self.ready_wait
        while True:
            try:
                with urllib.request.urlopen(req, timeout=self.timeout_ms / 1000 + 15) as r:
                    data = json.loads(r.read(20_000_000).decode("utf-8", "replace"))
                break
            except urllib.error.URLError as exc:
                # the sidecar is "started" well before its browser is up: wait for the port instead of failing
                if isinstance(getattr(exc, "reason", None), ConnectionRefusedError) and time.monotonic() < deadline:
                    time.sleep(3)
                    continue
                raise FetchError(f"flaresolverr: {type(exc).__name__}: {exc}") from exc
            except Exception as exc:
                raise FetchError(f"flaresolverr: {type(exc).__name__}: {exc}") from exc
        sol = data.get("solution") or {}
        if data.get("status") != "ok" or not sol.get("response"):
            raise FetchError(f"flaresolverr: {str(data.get('message') or 'no solution')[:150]}")
        if int(sol.get("status") or 0) in BLOCK_STATUS or is_challenge(sol["response"]):
            raise FetchError(f"flaresolverr: challenge not solved (HTTP {sol.get('status')})")
        return sol["response"]


def default_bypass():
    url = os.environ.get("FLARESOLVERR_URL", "").strip()
    return FlareSolverr(url).fetch if url else None


class Fetcher:
    def __init__(self, cache_dir: str, min_gap: float = 1.5, max_requests: int = 40, timeout: float = 30,
                 bypass="env", site: str = ""):
        """bypass: callable(url) -> html, None/False = none, 'env' = FlareSolverr from $FLARESOLVERR_URL if set.
        site: the source kind (animexin ...) named in the lite build's challenge message; default = the URL's host."""
        self.site = site
        self.cache_dir = cache_dir
        self.min_gap = max(1.5, min_gap)       # hard floor: never faster than 1.5 s
        self.max_requests = max_requests
        self.timeout = timeout
        self.requests = 0
        self.blocked = ""                       # why this source was stopped ('' = running)
        self.bypass: Optional[Callable[[str], str]] = (default_bypass() if isinstance(bypass, str) and bypass == "env"
                                                       else (bypass or None))  # type: ignore[assignment]
        self._last = 0.0
        os.makedirs(cache_dir, exist_ok=True)

    def _path(self, url: str) -> str:
        return os.path.join(self.cache_dir, hashlib.sha1(url.encode()).hexdigest()[:16] + ".html")

    def _spend(self):
        """One request of budget plus the polite gap."""
        if self.requests >= self.max_requests:
            raise FetchError(f"request budget of {self.max_requests} per run reached")
        wait = self.min_gap - (time.monotonic() - self._last)
        if wait > 0:
            time.sleep(wait)
        self.requests += 1

    def _raw(self, url: str, referer: Optional[str] = None):
        """-> (status, body, headers). HTTP error statuses are returned, not raised. A curl_cffi session that looks
        like Chrome is used when curl_cffi can be imported, else plain urllib (same headers, same contract)."""
        headers = {"User-Agent": UA, "Accept": "text/html,*/*;q=0.8", "Accept-Language": "en-US,en;q=0.9"}
        if referer:
            headers["Referer"] = referer
        if cffi_session.available():
            try:                       # the impersonated browser brings its own matching User-Agent
                return cffi_session.get(url, {k: v for k, v in headers.items() if k != "User-Agent"}, self.timeout)
            finally:
                self._last = time.monotonic()
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return (getattr(r, "status", 200),
                        r.read(5_000_000).decode(r.headers.get_content_charset() or "utf-8", "replace"), r.headers)
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read(1_000_000).decode("utf-8", "replace")
            except Exception:
                body = ""
            return exc.code, body, exc.headers
        except Exception as exc:
            raise FetchError(f"{url}: {type(exc).__name__}: {exc}") from exc
        finally:
            self._last = time.monotonic()

    def _stop(self, why: str) -> SourceBlocked:
        self.blocked = why
        return SourceBlocked(why)

    def _solve(self, url: str) -> str:
        """Challenge seen: FlareSolverr, one retry, then the source is stopped."""
        if os.environ.get("DONGHUA_LITE") == "1":            # lite build: no FlareSolverr exists, stop this source at once
            raise self._stop(f"{self.site or urlsplit(url).hostname or 'this site'} {LITE_BLOCK_TEXT}")
        if not self.bypass:
            if os.environ.get("DONGHUA_FLARESOLVERR_MODE", "").strip().lower() == "off":   # settings.ini flaresolverr = off
                raise self._stop(f"challenge page at {url} - {FLARE_OFF_TEXT}")
            raise self._stop(f"challenge page at {url} and no bypass configured (FLARESOLVERR_URL)")
        last = ""
        for _attempt in (1, 2):
            try:
                self._spend()
            except FetchError as exc:
                raise self._stop(f"challenge at {url}, {exc}") from exc
            try:
                body = self.bypass(url)
                self._last = time.monotonic()
                return body
            except Exception as exc:
                self._last = time.monotonic()
                last = str(exc)[:200]
        raise self._stop(f"challenge at {url} not solved after 2 attempts: {last}")

    def get(self, url: str, use_cache: bool = True, referer: Optional[str] = None) -> str:
        if FORBIDDEN in url.lower():
            raise FetchError(f"refusing to request a '{FORBIDDEN}' URL: {url}")
        p = self._path(url)
        if use_cache and os.path.isfile(p):
            with open(p, encoding="utf-8") as f:
                return f.read()
        if self.blocked:
            raise SourceBlocked(f"source stopped earlier in this run: {self.blocked}")
        self._spend()
        status, body, headers = self._raw(url, referer) if referer else self._raw(url)
        if is_challenge(body, headers):
            body = self._solve(url)
        elif status in BLOCK_STATUS:
            raise self._stop(f"HTTP {status} at {url}")
        elif status >= 400:
            raise FetchError(f"{url}: HTTP {status}")
        with open(p, "w", encoding="utf-8") as f:
            f.write(body)
        return body
