"""Where the lite build keeps things. The ONLY module that decides lite paths; nothing is read next to the exe.

home   config + cache + history + .env + settings.ini + shows_discovered.ini + app_settings.json + gui_prefs.json
       Windows %APPDATA%\\donghua-dl | Linux $XDG_CONFIG_HOME/donghua-dl, else ~/.config/donghua-dl
       override: DONGHUA_LITE_HOME (tests and smoke runs)
tools  yt-dlp, ffmpeg, ffprobe, deno
       Windows %LOCALAPPDATA%\\donghua-dl\\bin | Linux <home>/bin | with DONGHUA_LITE_HOME set: <home>/bin
       override (wins over everything): DONGHUA_LITE_TOOLS
staging default  ~/Videos/donghua-dl
"""
from __future__ import annotations

import os
import sys

APP = "donghua-dl"
ENV_HOME = "DONGHUA_LITE_HOME"
ENV_TOOLS = "DONGHUA_LITE_TOOLS"


def _env(name: str) -> str:
    return os.environ.get(name, "").strip()


def home() -> str:
    override = _env(ENV_HOME)
    if override:
        return os.path.abspath(override)
    if sys.platform == "win32":
        base = _env("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming")
    else:
        base = _env("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, APP)


def tools_dir() -> str:
    override = _env(ENV_TOOLS)
    if override:
        return os.path.abspath(override)
    if _env(ENV_HOME) or sys.platform != "win32":
        return os.path.join(home(), "bin")
    base = _env("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
    return os.path.join(base, APP, "bin")


def default_staging() -> str:
    return os.path.join(os.path.expanduser("~"), "Videos", APP)


def settings_path() -> str:
    return os.path.join(home(), "settings.ini")


def cache_dir() -> str:
    return os.path.join(home(), "cache")


def work_dir() -> str:
    return os.path.join(cache_dir(), "work")


def subcheck_dir() -> str:
    return os.path.join(cache_dir(), "subcheck")
