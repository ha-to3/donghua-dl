"""Sonarr client. GET everywhere, plus ONE write (rule change 2026-11-30, v7.12):
POST /api/v3/command {"name": "DownloadedEpisodesScan", ...}, only when the user presses "Import staged now".
`_call` refuses every other method / path / command name, so nothing else can ever write to Sonarr."""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

COMMAND_PATH = "/api/v3/command"
SCAN_COMMAND = "DownloadedEpisodesScan"
SCAN_BODY_KEYS = {"name", "path", "importMode"}


class SonarrError(Exception):
    pass


class Sonarr:
    def __init__(self, base_url: str, api_key: str, timeout: float = 15):
        self.base, self.key, self.timeout = base_url.rstrip("/"), api_key, timeout

    def _call(self, method: str, path: str, params: dict | None = None, body: dict | None = None):
        if method == "POST":
            # v7.13 whitelist: the body has EXACTLY {name, path, importMode}, every value a string, path non-empty
            # (scan_import always sends the show folder). No query parameters on the write.
            if path != COMMAND_PATH or params or not isinstance(body, dict) or set(body) != SCAN_BODY_KEYS \
                    or not all(isinstance(v, str) for v in body.values()) or body["name"] != SCAN_COMMAND \
                    or body["importMode"] not in ("Move", "Copy") or not body["path"].strip():
                raise SonarrError("refused: the only Sonarr write allowed is DownloadedEpisodesScan")
        elif method != "GET":
            raise SonarrError(f"refused: {method} is never sent to Sonarr")
        elif body is not None:
            raise SonarrError("refused: a GET never carries a body")
        url = f"{self.base}{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        headers = {"X-Api-Key": self.key}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            code = exc.code
            exc.close()
            raise SonarrError(f"{method} {path} failed: HTTP {code}") from None
        except Exception as exc:  # never include the URL query/headers (key) in the message
            raise SonarrError(f"{method} {path} failed: {type(exc).__name__}") from None

    def _get(self, path: str, /, **params):
        return self._call("GET", path, params)

    # ---- v7.12 settings / import helpers ----
    def status(self) -> dict:
        return self._get("/api/v3/system/status")

    def rootfolders(self) -> list:
        return self._get("/api/v3/rootfolder")

    def filesystem(self, path: str, files: bool = False) -> dict:
        """Sonarr's own view of a folder: {parent, directories:[{name,path}], files:[{name,path}]}."""
        return self._get("/api/v3/filesystem", path=path, includeFiles="true" if files else "false",
                         allowFoldersWithoutTrailingSlashes="true")

    def scan_import(self, path: str, import_mode: str) -> dict:
        """THE one write: DownloadedEpisodesScan on `path` (a folder or file as Sonarr sees it)."""
        return self._call("POST", COMMAND_PATH, body={"name": SCAN_COMMAND, "path": path, "importMode": import_mode})

    def command(self, command_id: int) -> dict:
        return self._get(f"{COMMAND_PATH}/{int(command_id)}")

    def episode_rows(self, series_id: int) -> list:
        return self._get("/api/v3/episode", seriesId=series_id)

    def imported_history(self, series_id: int) -> list:
        return self._get("/api/v3/history/series", seriesId=series_id, eventType=3, includeEpisode="false")

    def find_series(self, name_or_id: str) -> dict:
        allseries = self._get("/api/v3/series")
        if str(name_or_id).isdigit():
            for s in allseries:
                if s["id"] == int(name_or_id):
                    return s
        want = str(name_or_id).casefold().strip()
        for s in allseries:
            if s["title"].casefold().strip() == want:
                return s
        raise SonarrError(f"series not found in Sonarr: {name_or_id}")

    def episode_titles(self, series_id: int) -> dict:
        eps = self._get("/api/v3/episode", seriesId=series_id)
        return {(e["seasonNumber"], e["episodeNumber"]): e.get("title") or "TBA" for e in eps}

    def seasons(self, series: dict) -> list:
        return sorted(s["seasonNumber"] for s in series.get("seasons", []))
