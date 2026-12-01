"""v7.12: `app_settings.json` (gitignored, next to settings.ini) - the paths and options the Settings dialog edits.

It overrides the matching settings.ini values; settings.ini itself is never written by the app. Secrets and the Sonarr
URL are NOT stored here (they go to .env, see envfile.py).
"""
from __future__ import annotations

import json
import os
import tempfile
import urllib.parse

NAME = "app_settings.json"
KEYS = ("staging_dir", "import_pc_dir", "import_sonarr_dir", "import_mode")
MODES = ("Move", "Copy")
DEFAULTS = {"staging_dir": "", "import_pc_dir": "", "import_sonarr_dir": "", "import_mode": "Move"}


def path_for(home: str) -> str:
    return os.path.join(home, NAME)


def load(home: str) -> dict:
    out = dict(DEFAULTS)
    try:
        with open(path_for(home), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return out
    if isinstance(data, dict):
        for k in KEYS:
            if isinstance(data.get(k), str):
                out[k] = data[k].strip()
    if out["import_mode"] not in MODES:
        out["import_mode"] = "Move"
    return out


def save(home: str, values: dict) -> None:
    data = {k: str(values.get(k, DEFAULTS[k])).strip() for k in KEYS}
    if data["import_mode"] not in MODES:
        data["import_mode"] = "Move"
    fd, tmp = tempfile.mkstemp(dir=home, prefix=".app_settings.", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
    os.replace(tmp, path_for(home))


def staging_override(home: str) -> str:
    """The staging folder chosen in the Settings dialog ('' = none: .env / settings.ini decide)."""
    return load(home)["staging_dir"]


# ---- validation (each returns '' when fine, else a plain-words error) ----
def check_folder(path: str, what: str, writable: bool = True) -> str:
    path = (path or "").strip()
    if not path:
        return f"{what}: choose a folder."
    if not os.path.isdir(path):
        return f"{what}: this folder does not exist."
    if writable:
        try:
            fd, tmp = tempfile.mkstemp(dir=path, prefix=".donghua-w-")
            os.close(fd)
            os.remove(tmp)
        except OSError:
            return f"{what}: this folder is not writable."
    return ""


def check_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        return ""
    u = urllib.parse.urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        return "Sonarr URL must look like http://sonarr-host:8989"
    return ""
