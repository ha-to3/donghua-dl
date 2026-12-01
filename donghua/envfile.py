"""v7.12: write selected keys into `.env` without touching anything else.

Every other line, comment and blank line stays byte for byte; each line keeps its own line ending; a missing
key is appended in the file's dominant ending. The write is atomic (temp file in the same folder, then replace).
Values are never logged, printed or put in an exception: errors name the KEY only.
"""
from __future__ import annotations

import os
import re
import tempfile

_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class EnvError(Exception):
    pass


def _split_lines(raw: bytes) -> list:
    """-> [(content bytes, eol bytes)] keeping each original ending ('' for an unterminated last line)."""
    out = []
    for ln in raw.splitlines(keepends=True):        # bytes.splitlines only splits on \n, \r and \r\n
        body = ln.rstrip(b"\r\n")
        out.append((body, ln[len(body):]))
    return out


def update_env(path: str, updates: dict) -> list:
    """Set `updates` {KEY: value} in the .env at `path` (created when missing). A blank/None value means
    "keep the current one" and is skipped. -> the list of keys that were written (names only)."""
    todo = {}
    for k, v in updates.items():
        if v is None or str(v).strip() == "":
            continue
        if not _KEY_RE.match(k):
            raise EnvError(f"bad key name {k!r}")
        v = str(v).strip()
        if any(c in v for c in "\r\n\x00"):
            raise EnvError(f"the value for {k} has a line break or control character")
        todo[k] = v
    if not todo:
        return []
    raw = open(path, "rb").read() if os.path.isfile(path) else b""
    lines = _split_lines(raw)
    crlf, lf = raw.count(b"\r\n"), raw.count(b"\n") - raw.count(b"\r\n")
    eol = b"\r\n" if crlf > lf else b"\n"
    done = set()
    for i, (body, le) in enumerate(lines):
        s = body.lstrip()
        if s.startswith(b"#") or b"=" not in s:
            continue
        key = s.split(b"=", 1)[0].strip().decode("utf-8", "replace")
        if key in todo and key not in done:
            lead = body[:len(body) - len(s)]
            lines[i] = (lead + key.encode() + b"=" + todo[key].encode("utf-8"), le or eol)
            done.add(key)
    if lines and not lines[-1][1] and any(k not in done for k in todo):
        lines[-1] = (lines[-1][0], eol)               # terminate the old last line before appending
    for k in todo:
        if k not in done:
            lines.append((k.encode() + b"=" + todo[k].encode("utf-8"), eol))
            done.add(k)
    data = b"".join(b + e for b, e in lines)
    folder = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".env.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise EnvError("could not write .env (is it read-only or open elsewhere?)") from None
    return sorted(todo)


def read_keys(path: str) -> dict:
    """{KEY: value} for the keys in `path` (in memory only; callers show 'set'/'not set', never the value)."""
    out = {}
    if not os.path.isfile(path):
        return out
    for line in open(path, encoding="utf-8", errors="replace"):
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            k, v = s.split("=", 1)
            out[k.strip()] = v.strip().strip("'\"")
    return out
