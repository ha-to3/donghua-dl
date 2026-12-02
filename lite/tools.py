"""The lite build's tools: yt-dlp (zipapp), ffmpeg + ffprobe, deno, and the yt-dlp-ejs challenge scripts.

Pure stdlib (urllib). Everything goes to ONE folder (lite.paths.tools_dir()). Every download is written to a temp file
in that folder, verified (size > 0 and, where the publisher gives one, the SHA-256), then os.replace()d: a failed or
tampered download never leaves a half-written tool behind. `opener(url)` is injectable (tests use fake bytes).

    status() / missing()           what exists (GUI banner, CLI, scan/download guard)
    update_tools(...)              download everything (GUI "Get tools", CLI --update-tools)
    ensure_ytdlp_on_path()         put the yt-dlp zipapp (+ the ejs wheel) on sys.path and import yt_dlp
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import tarfile
import urllib.request
import zipfile
from dataclasses import dataclass

from . import paths

NAMES = ("yt-dlp", "ffmpeg", "ffprobe", "deno")
YTDLP = "yt-dlp"
EJS_WHEEL = "yt_dlp_ejs.whl"
UA = "donghua-dl"
YTDLP_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp"
YTDLP_SUMS_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/SHA2-256SUMS"
EJS_API_URL = "https://api.github.com/repos/yt-dlp/yt-dlp-ejs/releases/latest"
FFMPEG_BASE = "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/"
FFMPEG_SUMS_URL = FFMPEG_BASE + "checksums.sha256"
DENO_BASE = "https://github.com/denoland/deno/releases/latest/download/"
EJS_BUNDLED = "ejs: bundled in the zipapp"
EJS_SEPARATE = "ejs: fetched separately"


class ToolError(Exception):
    """A tool could not be installed / is missing; the text is meant for the user."""


@dataclass
class ToolStatus:
    name: str
    path: str
    present: bool
    detail: str = ""


def exe(name: str, platform: str | None = None) -> str:
    return name + (".exe" if (platform or sys.platform) == "win32" and name != YTDLP else "")


def tool_path(name: str, bin_dir: str | None = None) -> str:
    return os.path.join(bin_dir or paths.tools_dir(), exe(name))


def assets(platform: str | None = None) -> dict:
    """The per-platform release asset names."""
    win = (platform or sys.platform) == "win32"
    return {"ffmpeg": "ffmpeg-master-latest-win64-gpl.zip" if win else "ffmpeg-master-latest-linux64-gpl.tar.xz",
            "deno": "deno-x86_64-pc-windows-msvc.zip" if win else "deno-x86_64-unknown-linux-gnu.zip"}


# ---- status ----
def _ytdlp_version(path: str) -> str:
    """yt-dlp's version read from inside the zipapp (no import); the file's date when it cannot be read."""
    try:
        with zipfile.ZipFile(path) as z:
            m = re.search(r"__version__\s*=\s*['\"]([^'\"]+)['\"]", z.read("yt_dlp/version.py").decode("utf-8", "replace"))
            if m:
                return m.group(1)
    except (OSError, KeyError, zipfile.BadZipFile):
        pass
    try:
        import time
        return time.strftime("%Y-%m-%d", time.localtime(os.path.getmtime(path)))
    except OSError:
        return ""


def status(bin_dir: str | None = None) -> list:
    out = []
    for name in NAMES:
        p = tool_path(name, bin_dir)
        ok = os.path.isfile(p) and os.path.getsize(p) > 0
        out.append(ToolStatus(name, p, ok, (_ytdlp_version(p) if name == YTDLP and ok else "")))
    return out


def missing(bin_dir: str | None = None) -> list:
    return [s.name for s in status(bin_dir) if not s.present]


def missing_text(bin_dir: str | None = None) -> str:
    """'' when everything is there, else the message the scan / download guard shows."""
    names = missing(bin_dir)
    if not names:
        return ""
    return f"{', '.join(names)} missing - press Get tools / run donghua-dl-cli --update-tools"


# ---- yt-dlp on sys.path ----
def ensure_ytdlp_on_path(bin_dir: str | None = None):
    """Put the yt-dlp zipapp (and the separate ejs wheel, when there is one) on sys.path, then import yt_dlp.
    -> the yt_dlp module. ToolError when the zipapp is not installed."""
    d = bin_dir or paths.tools_dir()
    zp = os.path.join(d, YTDLP)
    if not os.path.isfile(zp):
        raise ToolError(f"yt-dlp is not installed ({zp}) - press Get tools / run donghua-dl-cli --update-tools")
    for p in (os.path.join(d, EJS_WHEEL), zp):          # zipapp first on the path (inserted last)
        if os.path.isfile(p) and p not in sys.path:
            sys.path.insert(0, p)
    import importlib
    return importlib.import_module("yt_dlp")


# ---- download helpers ----
def default_opener(url: str):
    """-> a binary file-like (read(n), close()). GitHub redirects to its CDN; urllib follows."""
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    return urllib.request.urlopen(req, timeout=60)


def _read_all(opener, url: str, limit: int = 5_000_000) -> bytes:
    r = opener(url)
    try:
        return r.read(limit)
    finally:
        getattr(r, "close", lambda: None)()


def parse_sums(text: str) -> dict:
    """`<sha256>  <file>` lines (a leading '*' on the file name = binary mode) -> {file: sha256}."""
    out = {}
    for ln in (text or "").splitlines():
        parts = ln.strip().split(None, 1)
        if len(parts) == 2 and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            out[os.path.basename(parts[1].strip().lstrip("*"))] = parts[0].lower()
    return out


def _single_sum(text: str, name: str) -> str:
    """The sha256 in a `<asset>.sha256sum` file: `<hash>  <file>`, the bare hash, or PowerShell `Hash : <hash>`."""
    got = parse_sums(text).get(name)
    if got:
        return got
    m = (re.match(r"\s*([0-9a-fA-F]{64})\b", text or "")
         or re.search(r"^Hash\s*:\s*([0-9a-fA-F]{64})\s*$", text or "", re.M))      # Windows: Get-FileHash text
    return m.group(1).lower() if m else ""


def _download(opener, url: str, bin_dir: str, label: str, progress, sha256: str = "") -> str:
    """Stream `url` into a temp file in bin_dir, verify size and (when given) the SHA-256. -> the temp path.
    A mismatch or an empty file deletes the temp file and raises ToolError."""
    os.makedirs(bin_dir, exist_ok=True)
    tmp = os.path.join(bin_dir, f".{label}.{os.getpid()}.part")
    h, total = hashlib.sha256(), 0
    progress(f"{label}: downloading ...")
    try:
        r = opener(url)
        try:
            with open(tmp, "wb") as f:
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
                    h.update(chunk)
                    total += len(chunk)
        finally:
            getattr(r, "close", lambda: None)()
    except ToolError:
        raise
    except Exception as exc:       # noqa: BLE001 - network / disk errors become one readable message
        _rm(tmp)
        raise ToolError(f"{label}: download failed ({type(exc).__name__}: {exc})") from exc
    if total <= 0:
        _rm(tmp)
        raise ToolError(f"{label}: the download is empty (0 bytes) - nothing was installed")
    if sha256 and h.hexdigest() != sha256.lower():
        _rm(tmp)
        raise ToolError(f"{label}: checksum mismatch (expected {sha256.lower()[:12]}..., got {h.hexdigest()[:12]}...) "
                        "- the download was discarded, nothing was installed")
    progress(f"{label}: {total / 1e6:.1f} MB" + (", checksum OK" if sha256 else ", no checksum published (size checked)"))
    return tmp


def _rm(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def _install(tmp: str, dest: str, label: str, executable: bool = False) -> None:
    """The last step of every tool: (chmod +x) and an atomic os.replace over the old file."""
    try:
        if executable and os.name != "nt":
            os.chmod(tmp, 0o755)
        os.replace(tmp, dest)
    except OSError as exc:
        _rm(tmp)
        raise ToolError(f"{label}: could not replace {dest} ({exc}) - is a download still running?") from exc


def _extract_member(archive: str, wanted: list, bin_dir: str, label: str) -> None:
    """Extract ONLY the files named in `wanted` (a list of base names) found under a `bin/` folder of a zip / tar.xz."""
    found = {}
    if archive.endswith(".zip") or zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as z:
            for info in z.infolist():
                parts = info.filename.replace("\\", "/").split("/")
                if parts[-1] in wanted and (len(parts) == 1 or parts[-2] == "bin") and parts[-1] not in found:
                    found[parts[-1]] = z.read(info)
    else:
        with tarfile.open(archive, "r:*") as t:
            for m in t.getmembers():
                parts = m.name.replace("\\", "/").split("/")
                if m.isfile() and parts[-1] in wanted and parts[-2:-1] == ["bin"] and parts[-1] not in found:
                    found[parts[-1]] = t.extractfile(m).read()
    for name in wanted:
        if not found.get(name):
            raise ToolError(f"{label}: {name} not found in the download - nothing was installed")
    for name in wanted:
        tmp = os.path.join(bin_dir, f".{name}.{os.getpid()}.part")
        with open(tmp, "wb") as f:
            f.write(found[name])
        _install(tmp, os.path.join(bin_dir, name), label, executable=True)


# ---- the tools ----
def install_ytdlp(bin_dir: str, opener, progress) -> str:
    """The zipapp release asset + its SHA2-256SUMS line. -> EJS_BUNDLED | EJS_SEPARATE."""
    try:
        sums = parse_sums(_read_all(opener, YTDLP_SUMS_URL).decode("utf-8", "replace"))
    except Exception as exc:       # noqa: BLE001
        raise ToolError(f"yt-dlp: could not read the checksum list ({type(exc).__name__}: {exc})") from exc
    want = sums.get(YTDLP)
    if not want:
        raise ToolError("yt-dlp: SHA2-256SUMS has no line for 'yt-dlp' - nothing was installed")
    tmp = _download(opener, YTDLP_URL, bin_dir, "yt-dlp", progress, want)
    if not zipfile.is_zipfile(tmp):
        _rm(tmp)
        raise ToolError("yt-dlp: the download is not a zipapp - nothing was installed")
    with zipfile.ZipFile(tmp) as z:
        bundled = any(n.startswith("yt_dlp_ejs/") for n in z.namelist())
    _install(tmp, os.path.join(bin_dir, YTDLP), "yt-dlp", executable=True)
    if bundled:
        _rm(os.path.join(bin_dir, EJS_WHEEL))          # an older separate copy is not needed any more
        progress("yt-dlp installed. " + EJS_BUNDLED)
        return EJS_BUNDLED
    install_ejs(bin_dir, opener, progress)
    progress("yt-dlp installed. " + EJS_SEPARATE)
    return EJS_SEPARATE


def install_ejs(bin_dir: str, opener, progress) -> None:
    """yt-dlp-ejs wheel (a zip) from the official GitHub release -> <bin>/yt_dlp_ejs.whl."""
    try:
        rel = json.loads(_read_all(opener, EJS_API_URL, 2_000_000).decode("utf-8", "replace"))
    except Exception as exc:       # noqa: BLE001
        raise ToolError(f"yt-dlp-ejs: could not read the release list ({type(exc).__name__}: {exc})") from exc
    assets_ = rel.get("assets") or []
    whl = next((a for a in assets_ if re.fullmatch(r"yt_dlp_ejs-.*\.whl", a.get("name", ""))), None)
    if not whl or not whl.get("browser_download_url"):
        raise ToolError("yt-dlp-ejs: the release has no wheel (yt_dlp_ejs-*.whl) - nothing was installed")
    sums = next((a for a in assets_ if re.search(r"sha2?-?256", a.get("name", ""), re.I)), None)
    if not sums or not sums.get("browser_download_url"):
        raise ToolError("yt-dlp-ejs: the release publishes no checksum list - nothing was installed")
    try:
        sha = parse_sums(_read_all(opener, sums["browser_download_url"]).decode("utf-8", "replace")).get(whl["name"], "")
    except Exception as exc:       # noqa: BLE001
        raise ToolError(f"yt-dlp-ejs: could not read the checksum list ({type(exc).__name__}: {exc}) - nothing was installed") from exc
    if not sha:
        raise ToolError("yt-dlp-ejs: the checksum list has no line for the wheel - nothing was installed")
    tmp = _download(opener, whl["browser_download_url"], bin_dir, "yt-dlp-ejs", progress, sha)
    if not zipfile.is_zipfile(tmp):
        _rm(tmp)
        raise ToolError("yt-dlp-ejs: the download is not a wheel (zip) - nothing was installed")
    _install(tmp, os.path.join(bin_dir, EJS_WHEEL), "yt-dlp-ejs")


def install_ffmpeg(bin_dir: str, opener, progress, platform: str | None = None) -> None:
    asset = assets(platform)["ffmpeg"]
    try:
        sha = parse_sums(_read_all(opener, FFMPEG_SUMS_URL).decode("utf-8", "replace")).get(asset, "")
    except Exception as exc:       # noqa: BLE001
        raise ToolError(f"ffmpeg: could not read the checksum list ({type(exc).__name__}: {exc}) - nothing was installed") from exc
    if not sha:
        raise ToolError("ffmpeg: the checksum list has no line for this download - nothing was installed")
    tmp = _download(opener, FFMPEG_BASE + asset, bin_dir, "ffmpeg", progress, sha)
    try:
        win = (platform or sys.platform) == "win32"
        _extract_member(tmp, [exe("ffmpeg", "win32" if win else "linux"), exe("ffprobe", "win32" if win else "linux")],
                        bin_dir, "ffmpeg")
    finally:
        _rm(tmp)
    progress("ffmpeg and ffprobe installed.")


def install_deno(bin_dir: str, opener, progress, platform: str | None = None) -> None:
    asset = assets(platform)["deno"]
    try:
        sha = _single_sum(_read_all(opener, DENO_BASE + asset + ".sha256sum").decode("utf-8", "replace"), asset)
    except Exception as exc:       # noqa: BLE001
        raise ToolError(f"deno: could not read the checksum ({type(exc).__name__}: {exc})") from exc
    if not sha:
        raise ToolError("deno: the checksum file has no SHA-256 - nothing was installed")
    tmp = _download(opener, DENO_BASE + asset, bin_dir, "deno", progress, sha)
    try:
        win = (platform or sys.platform) == "win32"
        _extract_member(tmp, [exe("deno", "win32" if win else "linux")], bin_dir, "deno")
    finally:
        _rm(tmp)
    progress("deno installed.")


def update_tools(bin_dir: str | None = None, opener=None, progress=None, platform: str | None = None) -> dict:
    """Download / refresh every tool (GUI "Get tools" / "Update tools", CLI --update-tools).
    -> {"ejs": EJS_BUNDLED | EJS_SEPARATE, "dir": bin_dir}. Raises ToolError at the first failure (what was installed
    before it stays, whole)."""
    bin_dir = bin_dir or paths.tools_dir()
    opener = opener or default_opener
    progress = progress or (lambda text: None)
    os.makedirs(bin_dir, exist_ok=True)
    progress(f"Tools folder: {bin_dir}")
    ejs = install_ytdlp(bin_dir, opener, progress)
    install_ffmpeg(bin_dir, opener, progress, platform)
    install_deno(bin_dir, opener, progress, platform)
    return {"ejs": ejs, "dir": bin_dir}


def tools_env(bin_dir: str | None = None) -> dict:
    """Environment values a worker process needs: the tools folder first on PATH (ffmpeg, ffprobe) and the deno path."""
    d = bin_dir or paths.tools_dir()
    return {"DONGHUA_TOOLS": d, "PATH": d + os.pathsep + os.environ.get("PATH", ""), "DONGHUA_DENO": tool_path("deno", d)}


__all__ = ["NAMES", "ToolError", "ToolStatus", "status", "missing", "missing_text", "update_tools", "ensure_ytdlp_on_path",
           "tools_env", "tool_path", "assets", "parse_sums", "EJS_BUNDLED", "EJS_SEPARATE"]
