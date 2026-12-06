"""JSON history: remembers staged episodes by (series, season, episode) and by video id."""
from __future__ import annotations

import json
import os
import tempfile
import threading


def ep_key(series: str, season: int, episode: int) -> str:
    return f"{series.casefold()}|S{season:02d}E{episode:02d}"


class History:
    def __init__(self, path: str):
        self.path = path
        self._lock = threading.RLock()     # v7.20: parallel downloads record from several threads; record + save are serialised
        self.data = {"episodes": {}, "videos": {}}
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as f:
                self.data = json.load(f)

    def has_episode(self, series, season, episode) -> bool:
        return ep_key(series, season, episode) in self.data["episodes"]

    def has_video(self, video_id: str) -> bool:
        return video_id in self.data["videos"]

    def record(self, series, season, episode, video_id, path, when: str = "",
               source: str = "youtube", mirror: str = "", subs: str = "", mirror_label: str = "",
               ambiguous_override: bool = False) -> None:
        """One entry per (series, season, episode) regardless of source: this is what dedupes across sources.
        ambiguous_override: the user ticked an ambiguous-subs mirror by hand (entry gets "ambiguous_subs_override")."""
        k = ep_key(series, season, episode)
        with self._lock:
            self.data["episodes"][k] = {"video_id": video_id, "path": path, "when": when,
                                        "source": source, "mirror": mirror, "subs": subs,
                                        "mirror_label": mirror_label,
                                        **({"ambiguous_subs_override": True} if ambiguous_override else {})}
            self.data["videos"][video_id] = k
            self.save()

    def save(self) -> None:
        with self._lock:                   # whole dump + replace under the lock: no half-written or lost entry
            os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(self.path)), suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(self.data, f, indent=1, ensure_ascii=False)
            os.replace(tmp, self.path)
