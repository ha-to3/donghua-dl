"""First-run config of the lite build: a default settings.ini with settings only (no show is configured)."""
from __future__ import annotations

import os

from . import paths

# Settings only. Explanations live in the README (section "Settings"); the file keeps one comment line pointing there.
TEMPLATE = """; Every setting is explained in the README (section "Settings")
[general]
staging_dir = {staging}

[quality]
height = 1080
min_1080_rule = width_or_height
allow_lower_quality_fallback = false
min_minutes = 8
max_minutes = 35
site_max_minutes = 70

[subtitles]
download_subtitles = true
subs_preference = any
accept_ambiguous_sub_label = false

[mirrors]
mirror_priority = ok.ru, dailymotion, rumble

[network]
request_delay = 1.5
request_budget = 40
max_parallel_sources = 4
max_parallel_downloads = 2
probe_cache_days = 7
"""


def default_text(staging: str | None = None) -> str:
    return TEMPLATE.format(staging=staging or paths.default_staging())


def ensure_home() -> None:
    for d in (paths.home(), paths.cache_dir(), paths.work_dir(), paths.subcheck_dir()):
        os.makedirs(d, exist_ok=True)


def ensure_default_config(path: str | None = None) -> bool:
    """Create <home>/settings.ini from the template when it is missing. -> True when it was created now."""
    path = path or paths.settings_path()
    if os.path.isfile(path):
        return False
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(default_text())
    os.replace(tmp, path)
    return True
