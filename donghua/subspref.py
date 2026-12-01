"""v7.19: subtitle preference (soft sub / hard sub) - pure rules shared by run.py, the GUI and the worker.

Modes ([general] subs_preference in settings.ini, GUI toolbar "Subs: <mode>", run.py --subs):
  any          today's behaviour, nothing changes
  prefer-soft  only the DEFAULT pick changes: an episode with both kinds among its usable mirrors ticks a soft one
  prefer-hard  same, ticking a hard one
  soft-only    mirrors that are not soft-en are hidden (GUI) / not planned (CLI); a download whose final verdict is
               not soft-en is deleted before staging and reported as "no English soft subs"
  hard-only    soft-en mirrors are hidden / not planned (no download-time check)
A mirror is soft only when the probe saw a manual English track ("soft-en"); "hardsub-unverified" and empty /
unknown subs count as hard.
"""
from __future__ import annotations

import logging
import os

MODES = ("any", "prefer-soft", "prefer-hard", "soft-only", "hard-only")
DEFAULT = "any"
LABELS = {"any": "Any", "prefer-soft": "Prefer soft", "prefer-hard": "Prefer hard",
          "soft-only": "Soft only", "hard-only": "Hard only"}
SOFT = "soft-en"
SKIPPED = "subs-skipped"            # planner / GUI status of a mirror (CLI) or episode (GUI) the mode left out
NO_SOFT_ERROR = "no English soft subs"

log = logging.getLogger("donghua.subspref")


def normalize(raw, say=None) -> str:
    """settings / CLI value -> one of MODES. Empty -> 'any'; an invalid value -> 'any' plus one log line."""
    v = (raw or "").strip().lower().replace("_", "-").replace(" ", "-")
    if not v:
        return DEFAULT
    if v in MODES:
        return v
    msg = f"subs_preference {raw!r} is not one of {', '.join(MODES)}; using 'any'"
    (say or log.warning)(msg)
    return DEFAULT


def is_soft(subs) -> bool:
    return (subs or "") == SOFT


def hides(mode: str, subs) -> bool:
    """True when the mode leaves this mirror out (soft-only: not soft-en; hard-only: soft-en)."""
    return (mode == "soft-only" and not is_soft(subs)) or (mode == "hard-only" and is_soft(subs))


def prefers(mode: str, subs) -> bool:
    """True when a prefer-* mode wants this mirror's kind (False for the other kind and for non-prefer modes)."""
    return (mode == "prefer-soft" and is_soft(subs)) or (mode == "prefer-hard" and not is_soft(subs))


def is_prefer(mode: str) -> bool:
    return mode in ("prefer-soft", "prefer-hard")


def none_reason(mode: str) -> str:
    """Reason of an episode whose every candidate mirror the only-mode hid (never silent, v7.18 lesson)."""
    return "no soft-sub mirror (Soft only)" if mode == "soft-only" else "no hard-sub mirror (Hard only)"


def skip_reason(mode: str, subs, where: str = "") -> str:
    """CLI plan row reason: 'hardsub-unverified on ok.ru skipped (Soft only)'."""
    kind = subs or "unknown subs"
    return f"{kind}{' on ' + where if where else ''} skipped ({LABELS.get(mode, mode)})"


def download_rejection(mode: str, verdict) -> str:
    """Download-time check (worker): under soft-only a file whose final verdict is not soft-en is rejected
    -> the error text, else ''. Hard-only and the other modes never reject."""
    return NO_SOFT_ERROR if mode == "soft-only" and not is_soft(verdict) else ""


def enforce(result: dict | None, mode: str, staging_host: str, remove=os.remove) -> dict | None:
    """Host-side guard on one worker result (also covers a worker image older than v7.19): a soft-only download
    that ended ok but not soft-en is turned into an error; its staged mkv (and only that file, inside the staging
    folder) is deleted. History must then record nothing (the caller only records ok results).
    -> the (possibly new) result dict. Results that are not ok, or modes other than soft-only, pass unchanged."""
    if not result or not result.get("ok") or not download_rejection(mode, result.get("subs")):
        return result
    out = dict(result, ok=False, nosoftsubs=True,
               error=f"{NO_SOFT_ERROR}: final verdict {result.get('subs') or 'unknown'} (Soft only); file deleted")
    path = staged_host_path(result.get("path", ""), staging_host)
    if path and os.path.isfile(path):
        try:
            remove(path)
        except OSError as exc:
            out["error"] = f"{NO_SOFT_ERROR} (Soft only); could not delete {path}: {exc}"
    out["path"] = ""
    return out


def staged_host_path(container_path: str, staging_host: str) -> str:
    """'/staging/Show/Season 01/x.mkv' -> '<staging_host>/Show/Season 01/x.mkv'; '' for anything outside
    /staging/ or escaping it (never touches history or other files)."""
    p = (container_path or "").replace("\\", "/")
    if not staging_host or not p.startswith("/staging/") or not p.endswith(".mkv"):
        return ""
    rel = p[len("/staging/"):]
    root = os.path.normpath(os.path.abspath(staging_host))
    full = os.path.normpath(os.path.join(root, *rel.split("/")))
    return full if full.startswith(root + os.sep) else ""
