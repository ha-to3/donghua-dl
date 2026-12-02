"""Our own small curl_cffi wrapper for the polite fetcher.

curl_cffi sends the TLS / HTTP2 fingerprint of a real Chrome (`impersonate="chrome"`), which many sites need before
they stop answering a plain urllib request with a 403. This module only does ONE thing: a GET with that session.
Everything polite (gap, budget, cache, the 403/503/429 stop rule, challenge handling) stays in fetch.Fetcher.

    available()                       -> True when curl_cffi can be imported
    get(url, headers, timeout)        -> (status, body_text, headers)   same contract as Fetcher._raw:
                                         HTTP error statuses are returned, network errors raise FetchError
    reset()                           -> forget the cached sessions (tests)
"""
from __future__ import annotations

import threading

IMPERSONATE = "chrome"
MAX_BODY = 5_000_000
_tl = threading.local()          # one Session per thread (a curl handle is not shared between threads)
_module = None                   # the imported curl_cffi.requests module (or False after a failed import)


def _requests():
    """curl_cffi.requests, or None when it cannot be imported."""
    global _module
    if _module is None:
        try:
            from curl_cffi import requests as mod
            _module = mod
        except Exception:        # noqa: BLE001 - ImportError, or a broken native library: fall back to urllib
            _module = False
    return _module or None


def available() -> bool:
    return _requests() is not None


def reset() -> None:
    global _module
    _module = None
    _tl.__dict__.clear()


def _session():
    sess = getattr(_tl, "session", None)
    if sess is None:
        sess = _requests().Session(impersonate=IMPERSONATE)
        _tl.session = sess
    return sess


def get(url: str, headers: dict | None = None, timeout: float = 30):
    """-> (status, body_text, headers). HTTP error statuses (403, 404, 503 ...) are returned, not raised."""
    from .fetch import FetchError            # late: fetch imports this module
    if not available():
        raise FetchError(f"{url}: curl_cffi is not available")
    try:
        r = _session().get(url, headers=dict(headers or {}), timeout=timeout)
        return int(r.status_code), str(r.text)[:MAX_BODY], r.headers
    except Exception as exc:                 # noqa: BLE001 - timeouts, DNS, TLS ... all become one FetchError
        raise FetchError(f"{url}: {type(exc).__name__}: {exc}") from exc
