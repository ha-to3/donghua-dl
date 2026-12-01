"""v7.12 "Import staged now": copy staged episodes to the NAS import folder, ask Sonarr to import them, verify, clean up.

Qt-free. The only Sonarr write is `Sonarr.scan_import` (DownloadedEpisodesScan), called once per show folder after the
user confirmed. Rules:
- only episodes in the download history whose file is still in staging (history is written only after ffprobe + the
  subtitle check passed; partial/temp files never count); v7.13: the real path must lie inside staging;
- v7.13: show folder and file names must be plain names (no "..", separators, ":", NUL, Windows reserved names) and
  the final NAS path must lie inside the NAS import folder;
- files are copied under a temporary hidden name and renamed after a size check, never over an existing file;
  v7.13: then read back from the NAS, size AND SHA-256 must equal the local file (hashed before the copy);
- v7.13 (decision 2026-11-30): Move mode deletes each local file (video and every sidecar on its own) once ITS
  NAS copy verified, whatever Sonarr did. Deletes run only after the Sonarr scan/poll step for that show finished or
  failed. A file that was already on the NAS before this run is never overwritten and its local copy is kept.
  Copy mode never deletes. Nothing on the NAS is ever deleted except a failed copy this run wrote.
"""
from __future__ import annotations

import hashlib
import os
import secrets
import shutil
import time
from dataclasses import dataclass, field

from donghua import naming
from donghua.history import History
from donghua.sonarr import SonarrError

SIDECAR_EXT = (".srt", ".ass", ".ssa", ".vtt", ".sub")
TEMP_EXT = (".part", ".tmp", ".ytdl", ".temp", ".download")
IMPORTED, REJECTED, SKIPPED = "imported", "rejected", "skipped"
NOT_IMPORTED = "not imported - check Sonarr > Activity"
ON_NAS_NOT_IMPORTED = "on NAS, not imported by Sonarr - handle in Sonarr"
DONE_STATES = ("completed", "failed", "aborted", "cancelled", "orphaned")
# per-file NAS states
VERIFIED, EXISTED, FAILED = "verified", "already on NAS", "verify failed"
RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


class VerifyError(OSError):
    """The NAS copy does not read back identical to the local file."""


@dataclass
class Staged:
    series_folder: str          # first folder under staging (the cleaned series title)
    season: int
    episode: int
    video: str                  # absolute local path
    sidecars: list = field(default_factory=list)
    subs: str = ""
    root: str = ""              # v7.13: the staging folder this item was listed from (delete guard)

    @property
    def se(self) -> str:
        return f"S{self.season:02d}E{self.episode:02d}"

    @property
    def label(self) -> str:
        return f"{self.series_folder} {self.se}"


@dataclass
class Result:
    item: Staged
    status: str = SKIPPED       # the Sonarr result: imported / rejected / skipped (Sonarr not asked)
    reason: str = ""
    deleted_local: bool = False  # video AND every sidecar deleted locally
    notes: list = field(default_factory=list)
    nas: dict = field(default_factory=dict)      # local path -> VERIFIED | EXISTED | FAILED (files tried only)
    deleted: list = field(default_factory=list)  # local paths deleted by this run

    @property
    def nas_state(self) -> str:
        """NAS verify result of the video: verified / already on NAS / verify failed / not copied."""
        return self.nas.get(self.item.video, "not copied")

    @property
    def on_nas_not_imported(self) -> bool:
        return self.status == REJECTED and self.nas_state == VERIFIED


def _key_parts(key: str):
    series, _, se = key.rpartition("|")
    return series, int(se[1:3]), int(se[4:])


def inside(root: str, path: str) -> bool:
    """True if `path` (after realpath) lies strictly inside `root` (after realpath). Any error -> False."""
    try:
        r, p = os.path.realpath(root), os.path.realpath(path)
        return os.path.normcase(p) != os.path.normcase(r) and \
            os.path.normcase(os.path.commonpath([r, p])) == os.path.normcase(r)
    except (ValueError, OSError, TypeError):
        return False


def bad_name(name) -> str:
    """'' if `name` is a safe single folder/file name, else the reason it is refused."""
    if not isinstance(name, str) or not name.strip():
        return "empty name"
    if name in (".", ".."):
        return f"name {name!r} is not allowed"
    if os.path.isabs(name) or any(c in name for c in "/\\:\x00"):
        return f"name {name!r} contains a path separator, ':' or NUL"
    if any(ord(c) < 32 for c in name):
        return f"name {name!r} contains a control character"
    if name[-1] in ". ":
        return f"name {name!r} ends with a dot or space"
    if name.split(".")[0].strip().upper() in RESERVED:
        return f"name {name!r} is a reserved Windows name"
    return ""


def nas_target(pc_dir: str, folder: str, name: str) -> tuple:
    """-> (destination path, '') or ('', reason). The path is <pc_dir>/<folder>/<name>, contained in pc_dir."""
    why = bad_name(folder)
    if why:
        return "", f"show folder refused: {why}"
    why = bad_name(name)
    if why:
        return "", f"file name refused: {why}"
    dest = os.path.join(pc_dir, folder, name)
    if not inside(pc_dir, dest) or not inside(os.path.join(pc_dir, folder), dest):
        return "", "destination is outside the NAS import folder"
    return dest, ""


def staged_episodes(history_path: str, staging: str, log=lambda t: None) -> list:
    """Episodes recorded in the history whose finished file still sits in `staging` (real path inside it)."""
    out = []
    if not os.path.isfile(history_path):
        return out
    hist = History(history_path)
    for key, ent in hist.data.get("episodes", {}).items():
        p = (ent.get("path") or "").replace("\\", "/")
        if not p.startswith("/staging/"):
            continue
        local = os.path.normpath(os.path.join(staging, p[len("/staging/"):]))
        if not inside(staging, local):
            log(f"Import: skipped {key} - its file is outside the staging folder")
            continue
        base = os.path.basename(local)
        if base.startswith(".") or base.lower().endswith(TEMP_EXT) or not os.path.isfile(local):
            continue
        try:
            _s, season, ep = _key_parts(key)
        except ValueError:
            continue
        rel = os.path.relpath(local, staging).replace("\\", "/").split("/")
        folder = rel[0] if len(rel) > 1 else _s
        stem = os.path.splitext(local)[0]
        here = os.path.dirname(local)
        side = []
        for f in sorted(os.listdir(here)):
            sc = os.path.join(here, f)
            if not (f.lower().endswith(SIDECAR_EXT) and sc.startswith(stem + ".")):
                continue
            if not inside(staging, sc):
                log(f"Import: skipped subtitle {f} of {key} - it is outside the staging folder")
                continue
            side.append(sc)
        out.append(Staged(folder, season, ep, local, side, ent.get("subs", ""), staging))
    out.sort(key=lambda s: (s.series_folder.casefold(), s.season, s.episode))
    return out


def sonarr_join(base: str, name: str) -> str:
    sep = "\\" if "\\" in base and "/" not in base else "/"
    return base.rstrip("/\\") + sep + name


def file_sha256(path: str, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def copy_no_overwrite(src: str, dest_dir: str, verify: bool = True) -> str:
    """-> 'copied' | 'exists'. Temp name first, size check, then rename: a half-written file never has its final name.
    verify=True (v7.13): the local file is hashed first; after the rename the NAS file is read back and must match
    size + SHA-256, else the copy THIS call wrote is removed and VerifyError is raised. 'exists' touches nothing."""
    os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(dest_dir, os.path.basename(src))
    if os.path.exists(dest):
        return "exists"
    want_size = os.path.getsize(src)
    want_sha = file_sha256(src) if verify else ""
    tmp = os.path.join(dest_dir, f".donghua-{secrets.token_hex(4)}.tmp")
    try:
        shutil.copyfile(src, tmp)
        if os.path.getsize(tmp) != want_size:
            raise OSError("size mismatch after copy")
        if os.path.exists(dest):               # appeared meanwhile: still never overwrite
            os.remove(tmp)
            return "exists"
        os.rename(tmp, dest)                   # Windows refuses to rename over an existing file
    except OSError:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    if verify:
        try:
            got_size = os.path.getsize(dest)
            why = "size" if got_size != want_size else ("SHA-256" if file_sha256(dest) != want_sha else "")
        except OSError as exc:
            why = f"read-back ({type(exc).__name__})"
        if why:
            try:
                os.remove(dest)                # the file this call just wrote, never a pre-existing one
            except OSError:
                pass
            raise VerifyError(f"NAS verify failed: {why} mismatch")
    return "copied"


def resolve_series(sonarr, folder: str, cache: dict) -> dict:
    if "all" not in cache:
        cache["all"] = sonarr._get("/api/v3/series")
    want = folder.casefold().strip()
    for s in cache["all"]:
        t = s.get("title", "")
        if t.casefold().strip() == want or naming.clean(t).casefold().strip() == want:
            return s
    raise SonarrError(f"series not found in Sonarr: {folder}")


def test_import_folder(sonarr, pc_dir: str, sonarr_dir: str, tries: int = 3, sleep=time.sleep) -> tuple:
    """Write a marker into the PC folder, check that Sonarr lists it in its own folder. -> (ok, text)."""
    name = f"donghua-test-{secrets.token_hex(4)}.txt"
    marker = os.path.join(pc_dir, name)
    try:
        with open(marker, "w", encoding="utf-8") as f:
            f.write("donghua-dl test marker - safe to delete\n")
    except OSError:
        return False, "Could not write a test file into the PC folder (not writable?)."
    try:
        for i in range(tries):
            try:
                listing = sonarr.filesystem(sonarr_dir, files=True)
            except SonarrError as exc:
                return False, f"Sonarr could not list that folder ({exc}). Check the Sonarr path."
            if any(f.get("name") == name for f in listing.get("files", [])):
                return True, "OK - Sonarr sees the test file in that folder."
            if i + 1 < tries:
                sleep(1.0)
        return False, ("Sonarr can't see this folder - check the path or that the folder is inside a volume "
                       "Sonarr's container mounts.")
    finally:
        try:
            os.remove(marker)
        except OSError:
            pass


def _copy_episode(r: Result, pc_dir: str) -> bool:
    """Copy + verify the video, then each sidecar on its own. -> True if the video's NAS copy verified."""
    it = r.item
    dest, why = nas_target(pc_dir, it.series_folder, os.path.basename(it.video))
    if why:
        r.status, r.reason = SKIPPED, why
        return False
    dest_dir = os.path.dirname(dest)
    try:
        state = copy_no_overwrite(it.video, dest_dir)
    except VerifyError as exc:
        r.nas[it.video] = FAILED
        r.status, r.reason = SKIPPED, f"{exc} - the bad NAS copy was removed, local copy kept"
        return False
    except OSError as exc:
        r.status, r.reason = SKIPPED, f"copy failed ({type(exc).__name__}) - local copy kept"
        return False
    if state == "exists":
        r.nas[it.video] = EXISTED
        r.status, r.reason = SKIPPED, ("a file with this name was already in the import folder (not overwritten)"
                                       " - local copy kept")
        return False
    r.nas[it.video] = VERIFIED
    for sc in it.sidecars:
        base = os.path.basename(sc)
        sdest, why = nas_target(pc_dir, it.series_folder, base)
        if why:
            r.notes.append(f"subtitle {base} not copied: {why}")
            continue
        try:
            if copy_no_overwrite(sc, os.path.dirname(sdest)) == "exists":
                r.nas[sc] = EXISTED
                r.notes.append(f"subtitle {base} already in the import folder, not overwritten - local copy kept")
            else:
                r.nas[sc] = VERIFIED
        except VerifyError as exc:
            r.nas[sc] = FAILED
            r.notes.append(f"subtitle {base}: {exc} - bad NAS copy removed, local copy kept")
        except OSError as exc:
            r.notes.append(f"subtitle {base} copy failed ({type(exc).__name__}) - local copy kept")
    return True


def run_import(sonarr, items: list, pc_dir: str, sonarr_dir: str, mode: str, progress=lambda t: None,
               timeout: float = 300, poll: float = 3.0, sleep=time.sleep, clock=time.monotonic) -> list:
    """Import `items` (list of Staged). -> list of Result, one per item, in order."""
    results = [Result(it) for it in items]
    cache: dict = {}
    by_series: dict = {}
    for r in results:
        why = bad_name(r.item.series_folder)          # hostile folder names never reach Sonarr or the NAS
        if why:
            r.status, r.reason = SKIPPED, f"show folder refused: {why}"
            continue
        try:
            ser = resolve_series(sonarr, r.item.series_folder, cache)
        except SonarrError as exc:
            r.status, r.reason = SKIPPED, str(exc)
            continue
        by_series.setdefault(ser["id"], (ser, []))[1].append(r)
    for sid, (ser, group) in by_series.items():
        folder = group[0].item.series_folder
        title = ser.get("title", folder)
        try:
            before_rows = {(e["seasonNumber"], e["episodeNumber"]): e for e in sonarr.episode_rows(sid)}
            before_hist = {h.get("id") for h in sonarr.imported_history(sid)}
        except SonarrError as exc:
            for r in group:
                r.status, r.reason = SKIPPED, f"could not read Sonarr before importing ({exc})"
            continue
        copied = []
        for r in group:
            progress(f"Copying {r.item.label} to the import folder ...")
            if _copy_episode(r, pc_dir):
                copied.append(r)
        if copied:
            _sonarr_step(sonarr, sid, title, sonarr_join(sonarr_dir, folder), copied, before_rows, before_hist,
                         mode, progress, timeout, poll, sleep, clock)
        # Deletes only now: the Sonarr scan/poll step for this show has finished or failed (a crash before this
        # line leaves every local copy in place).
        if mode == "Move":
            for r in group:
                _delete_verified(r)
    for r in results:
        if r.status == IMPORTED:
            progress(f"Imported {r.item.label}")
    return results


def _sonarr_step(sonarr, sid, title, spath, copied, before_rows, before_hist, mode,
                 progress, timeout, poll, sleep, clock) -> None:
    """One DownloadedEpisodesScan for the show folder, poll, verify per episode. Sets status/reason only."""
    progress(f"Asking Sonarr to import {title} ({len(copied)} episode(s)) ...")
    message = ""
    try:
        cmd = sonarr.scan_import(spath, mode)
        cid, t0 = cmd.get("id"), clock()
        state = cmd.get("status", "queued")
        message = cmd.get("message") or ""
        while state not in DONE_STATES and cid is not None:
            if clock() - t0 > timeout:
                break
            progress(f"Sonarr is importing {title} ({state}) ...")
            sleep(poll)
            cmd = sonarr.command(cid)
            state, message = cmd.get("status", state), cmd.get("message") or message
        timed_out = state not in DONE_STATES
    except SonarrError as exc:
        for r in copied:
            r.status, r.reason = REJECTED, f"Sonarr command failed ({exc}). The copy stays in the import folder."
        return
    try:
        after_rows = {(e["seasonNumber"], e["episodeNumber"]): e for e in sonarr.episode_rows(sid)}
        new_ids = {h.get("episodeId") for h in sonarr.imported_history(sid) if h.get("id") not in before_hist}
    except SonarrError as exc:
        for r in copied:
            r.status, r.reason = REJECTED, f"could not verify with Sonarr ({exc})"
        return
    for r in copied:
        k = (r.item.season, r.item.episode)
        row, was = after_rows.get(k), before_rows.get(k)
        ok = bool(row) and ((row.get("hasFile") and not (was or {}).get("hasFile")) or row.get("id") in new_ids)
        if ok:
            r.status = IMPORTED
        else:
            r.status = REJECTED
            if timed_out:
                r.reason = f"Sonarr did not finish within {int(timeout)} s - {NOT_IMPORTED}"
            else:
                r.reason = (message.strip() if message and state != "completed" else "") or NOT_IMPORTED


def _delete_verified(r: Result) -> None:
    """Move mode: delete each local file whose OWN NAS copy verified this run. Only inside staging."""
    files = [r.item.video, *r.item.sidecars]
    for p in files:
        if r.nas.get(p) != VERIFIED:
            continue
        if not r.item.root or not inside(r.item.root, p):
            r.notes.append(f"{os.path.basename(p)} not deleted: outside the staging folder")
            continue
        try:
            os.remove(p)
            r.deleted.append(p)
        except OSError:
            r.notes.append(f"could not delete {os.path.basename(p)} locally")
    r.deleted_local = all(p in r.deleted for p in files)


def local_state(r: Result, mode: str) -> str:
    if not r.deleted:
        return "kept (Copy mode)" if mode == "Copy" else "kept"
    if r.deleted_local:
        return "deleted"
    kept = [os.path.basename(p) for p in [r.item.video, *r.item.sidecars] if p not in r.deleted]
    return "partly deleted, kept " + ", ".join(kept)


def describe(r: Result, mode: str) -> str:
    """One result-dialog row: Sonarr result, NAS verify result, local copy state, notes."""
    text = f"{r.item.series_folder}  {r.item.se}   -   {r.status}"
    if r.status == IMPORTED:
        text += " (staged copy deleted)" if r.deleted_local else (
            " (staged copy partly deleted)" if r.deleted else " (staged copy kept)")
    elif r.reason:
        text += f": {r.reason}"
    sonarr = {IMPORTED: "imported", REJECTED: "not imported"}.get(r.status, "not asked")
    text += f"   |   NAS: {r.nas_state}   |   Sonarr: {sonarr}   |   local copy: {local_state(r, mode)}"
    for n in r.notes:
        text += f" [{n}]"
    return text


def left_on_nas(results: list) -> list:
    """Labels of episodes verified on the NAS that Sonarr did not import (they stay in the import folder)."""
    return [r.item.label for r in results if r.on_nas_not_imported]


def summary(results: list) -> tuple:
    n = {IMPORTED: 0, REJECTED: 0, SKIPPED: 0}
    for r in results:
        n[r.status] += 1
    return n[IMPORTED], n[REJECTED], n[SKIPPED]
