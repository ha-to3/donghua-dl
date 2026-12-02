"""TMDB (v7.7): the data source of the Find show dialog. Pure parsing and request building, plus a small polite client.

Credentials come from `.env` only: TMDB_READ_TOKEN (v4 read token, sent as a Bearer header, preferred) or
TMDB_API_KEY (v3 key, sent as the api_key query parameter). The values are never logged, printed, or written:
every error text goes through `scrub`, and the container worker logs only the request PATH.
All requests (API and poster images) are made by the VPN container worker (`container/worker.py tmdb-find|tmdb-show`).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

from .parser import name_key

BASE = "https://api.themoviedb.org/3"
IMG_BASE = "https://image.tmdb.org/t/p"
POSTER_SIZE = "w92"
DELAY = 1.5                       # seconds between requests (project rule)
MAX_HITS = 10                     # search results shown
DETAIL_HITS = 6                   # results that get a details call (season count) and a poster
MAX_SEASONS = 15                  # season calls per show (episode dates / names)
ENV_KEYS = ("TMDB_READ_TOKEN", "TMDB_API_KEY")
MISSING_TEXT = ("TMDB key missing - add TMDB_API_KEY or TMDB_READ_TOKEN to .env. Searching the sites by title only.")
ANIMATION = 16                    # TMDB genre id
NATIONALITY = {"CN": "Chinese", "HK": "Chinese", "TW": "Taiwanese", "JP": "Japanese", "KR": "Korean",
               "US": "American", "GB": "British", "TH": "Thai"}
LANG = {"zh": "Chinese", "cn": "Chinese", "ja": "Japanese", "ko": "Korean", "en": "English"}
_POSTER_RE = re.compile(r"^/[A-Za-z0-9._-]{4,80}\.(?:jpg|jpeg|png)$")


class TmdbError(Exception):
    pass


# ---------------------------------------------------------------- credentials / auth
def credentials(env) -> dict:
    """env: any mapping (os.environ, or the values read from .env) -> {"token": str, "api_key": str}; both may be
    empty. Quotes around a value are stripped."""
    def val(k):
        return str(env.get(k, "") or "").strip().strip("'\"").strip()
    return {"token": val("TMDB_READ_TOKEN"), "api_key": val("TMDB_API_KEY")}


def has_credentials(creds: dict) -> bool:
    return bool(creds.get("token") or creds.get("api_key"))


def auth(creds: dict) -> tuple:
    """-> (headers, extra query params). The read token (Bearer header) is preferred over the v3 api_key."""
    if creds.get("token"):
        return {"Authorization": "Bearer " + creds["token"], "Accept": "application/json"}, {}
    if creds.get("api_key"):
        return {"Accept": "application/json"}, {"api_key": creds["api_key"]}
    raise TmdbError(MISSING_TEXT)


def build_request(path: str, query: dict | None, creds: dict) -> tuple:
    """-> (url, headers). The url carries the api_key query param in v3 mode: keep it in memory only."""
    if not path.startswith("/") or ".." in path:
        raise TmdbError(f"bad TMDB path {path!r}")
    headers, extra = auth(creds)
    q = {**(query or {}), **extra}
    return BASE + path + ("?" + urllib.parse.urlencode(q) if q else ""), headers


def scrub(text, creds: dict) -> str:
    """Remove every credential value from a text before it is logged or shown."""
    out = str(text)
    for v in (creds.get("token"), creds.get("api_key")):
        if v:
            out = out.replace(v, "***").replace(urllib.parse.quote(v), "***")
    return out


# ---------------------------------------------------------------- client (runs inside the VPN worker only)
class Client:
    def __init__(self, creds: dict, log=print, delay: float = DELAY, opener=None, sleep=time.sleep, timeout=20):
        self.creds, self.log, self.delay, self.sleep, self.timeout = creds, log, delay, sleep, timeout
        self._open = opener or urllib.request.urlopen
        self._last = 0.0

    def _wait(self):
        left = self._last + self.delay - time.monotonic()
        if left > 0 and self._last:
            self.sleep(left)
        self._last = time.monotonic()

    def get_json(self, path: str, query: dict | None = None) -> dict:
        url, headers = build_request(path, query, self.creds)
        self._wait()
        self.log(f"[tmdb] GET {path}")                      # path only: never the query (api_key) or headers
        try:
            with self._open(urllib.request.Request(url, headers=headers, method="GET"), timeout=self.timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise TmdbError(f"{path}: HTTP {exc.code}") from None
        except Exception as exc:
            raise TmdbError(scrub(f"{path}: {type(exc).__name__}", self.creds)) from None

    def get_poster(self, poster_path: str, dest: str) -> bool:
        """w92 poster -> dest (skipped when it already exists). Optional: False on any failure."""
        if not _POSTER_RE.match(poster_path or ""):
            return False
        if os.path.isfile(dest) and os.path.getsize(dest) > 0:
            return True
        self._wait()
        self.log(f"[tmdb] poster {POSTER_SIZE}{poster_path}")
        try:
            with self._open(urllib.request.Request(f"{IMG_BASE}/{POSTER_SIZE}{poster_path}", method="GET"),
                            timeout=self.timeout) as r:
                data = r.read(2_000_000)
            if not data.startswith((b"\xff\xd8", b"\x89PNG")):
                return False
            with open(dest, "wb") as f:
                f.write(data)
            return True
        except Exception as exc:
            self.log(f"[tmdb] poster failed: {type(exc).__name__}")
            return False


# ---------------------------------------------------------------- search results (step 1)
@dataclass
class Hit:
    id: int
    kind: str                     # "tv" | "film"
    name: str
    original_name: str = ""
    year: str = ""
    hint: str = ""                # "Chinese animation"
    overview: str = ""
    poster_path: str = ""
    seasons: int | None = None    # number_of_seasons (from the details call; None = not fetched)
    poster_file: str = ""         # local cached file, "" when none

    @property
    def is_film(self) -> bool:
        return self.kind == "film"

    @property
    def line1(self) -> str:
        return f"{self.name} ({self.year})" if self.year else self.name

    @property
    def line2(self) -> str:
        bits = [self.hint, "FILM" if self.is_film else ("" if self.seasons is None else plural(self.seasons, "season"))]
        return "  \u00b7  ".join(b for b in bits if b)


def plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def origin_hint(item: dict, genre_names: list | None = None) -> str:
    """'Chinese animation' / 'Japanese series' / 'Chinese film' from origin_country, original_language, genres."""
    codes = [c for c in (item.get("origin_country") or []) if isinstance(c, str)]
    nat = next((NATIONALITY[c.upper()] for c in codes if c.upper() in NATIONALITY), "")
    nat = nat or LANG.get(str(item.get("original_language") or "").lower(), "")
    ids = item.get("genre_ids") or []
    anim = ANIMATION in ids or "Animation" in (genre_names or [])
    film = item.get("media_type") == "movie" or item.get("kind") == "film"
    noun = "animation" if anim else ("film" if film else "series")
    if film and anim:
        noun = "animated film"
    return f"{nat} {noun}".strip() if (nat or anim) else ""


def _year(date: str) -> str:
    return (date or "")[:4] if re.match(r"^\d{4}", date or "") else ""


def parse_search(js: dict, limit: int = MAX_HITS) -> list:
    """/search/multi (or /search/tv) JSON -> [Hit]. TV first (Chinese animation on top), films after, people dropped.
    A result without a usable id or name is skipped."""
    hits = []
    for it in (js or {}).get("results") or []:
        if not isinstance(it, dict):
            continue
        mt = it.get("media_type") or ("tv" if "first_air_date" in it or "name" in it else "movie")
        if mt not in ("tv", "movie") or not isinstance(it.get("id"), int):
            continue
        name = (it.get("name") if mt == "tv" else it.get("title")) or ""
        if not name.strip():
            continue
        orig = (it.get("original_name") if mt == "tv" else it.get("original_title")) or ""
        date = (it.get("first_air_date") if mt == "tv" else it.get("release_date")) or ""
        hits.append(Hit(id=it["id"], kind="tv" if mt == "tv" else "film", name=name.strip(), original_name=orig.strip(),
                        year=_year(date), hint=origin_hint({**it, "media_type": mt}), overview=(it.get("overview") or "")[:400],
                        poster_path=it.get("poster_path") or ""))
    def rank(h):                                              # donghua TV first, other TV, then films (stable)
        return (h.kind != "tv", not (h.kind == "tv" and h.hint.startswith("Chinese animation")))
    hits.sort(key=rank)
    return hits[:limit]


def apply_details_to_hit(hit: Hit, details: dict) -> None:
    n = details.get("number_of_seasons")
    real = [s for s in details.get("seasons") or [] if isinstance(s, dict) and s.get("season_number", 0) >= 1]
    hit.seasons = n if isinstance(n, int) else (len(real) or None)
    names = [g.get("name") for g in details.get("genres") or [] if isinstance(g, dict)]
    if names:
        hit.hint = origin_hint({"origin_country": details.get("origin_country"),
                                "original_language": details.get("original_language"),
                                "media_type": "tv"}, names) or hit.hint


# ---------------------------------------------------------------- series + seasons (step 2)
@dataclass
class Season:
    number: int
    episodes: int = 0
    start: str = ""               # YYYY-MM-DD (first aired episode, else the season's air_date)
    end: str = ""                 # YYYY-MM-DD (last episode air_date)
    airing: bool = False
    names: dict = field(default_factory=dict)         # episode number -> name (when the season call was made)

    @property
    def special(self) -> bool:
        return self.number == 0


@dataclass
class Series:
    id: int
    name: str
    original_name: str = ""
    status: str = ""
    alt_titles: list = field(default_factory=list)
    seasons: list = field(default_factory=list)       # [Season], regular ones by number, specials last


def _alt_titles(js) -> list:
    out = []
    for r in (js or {}).get("results") or []:
        t = (r or {}).get("title") if isinstance(r, dict) else ""
        if t and t.strip():
            out.append(t.strip())
    return out


def parse_series(details: dict, alt_js: dict | None = None) -> Series:
    """/tv/{id} JSON (+ optional /tv/{id}/alternative_titles) -> Series with its seasons (dates still the season's
    air_date only; merge_season_json refines them). Specials (season 0) sort last."""
    if not isinstance(details, dict) or not isinstance(details.get("id"), int):
        raise TmdbError("unexpected TMDB answer for the series")
    seasons = []
    for s in details.get("seasons") or []:
        if not isinstance(s, dict) or not isinstance(s.get("season_number"), int):
            continue
        seasons.append(Season(number=s["season_number"], episodes=int(s.get("episode_count") or 0),
                              start=(s.get("air_date") or "")[:10]))
    ser = Series(id=details["id"], name=(details.get("name") or "").strip(),
                 original_name=(details.get("original_name") or "").strip(), status=details.get("status") or "",
                 alt_titles=_alt_titles(alt_js), seasons=sorted(seasons, key=lambda s: (s.special, s.number)))
    mark_airing(ser)
    return ser


def merge_season_json(ser: Series, js: dict) -> None:
    """One /tv/{id}/season/{n} JSON: exact dates, episode count and episode names."""
    if not isinstance(js, dict):
        return
    n = js.get("season_number")
    s = next((x for x in ser.seasons if x.number == n), None)
    eps = [e for e in js.get("episodes") or [] if isinstance(e, dict) and isinstance(e.get("episode_number"), int)]
    if s is None or not eps:
        return
    dates = sorted(d for d in ((e.get("air_date") or "")[:10] for e in eps) if d)
    s.episodes = len(eps) if not s.episodes else max(s.episodes, len(eps))
    if dates:
        s.start, s.end = dates[0], dates[-1]
    s.names = {e["episode_number"]: (e.get("name") or "").strip() for e in eps if (e.get("name") or "").strip()}
    mark_airing(ser)


def mark_airing(ser: Series, today: dt.date | None = None) -> None:
    """A season airs when an episode date is still in the future, or when it is the last regular season of a
    series TMDB reports as returning. Everything else is finished."""
    today = today or dt.date.today()
    regular = [s for s in ser.seasons if not s.special]
    last = regular[-1] if regular else None
    for s in ser.seasons:
        future = bool(s.end) and s.end > today.isoformat()
        returning = (s is last and ser.status in ("Returning Series", "In Production", "Planned")
                     and not (s.end and s.end < (today - dt.timedelta(days=45)).isoformat()))
        s.airing = (future or returning) and not s.special


def _ym(d: str) -> str:
    return d[:7]


def season_text(s: Season) -> str:
    """'Season 3   26 eps   2024-04 -> 2024-10   finished' / '...   airing' / 'Season 0   4 eps   specials'."""
    eps = f"{s.episodes} eps" if s.episodes != 1 else "1 ep"
    if s.special:
        return f"Season 0   {eps}   specials"
    if s.start and s.end and _ym(s.start) != _ym(s.end):
        span = f"{_ym(s.start)} -> {_ym(s.end)}"
    elif s.start:
        span = _ym(s.start) + (" -> ..." if s.airing and not s.end else "")
    else:
        span = "date TBA"
    return f"Season {s.number}   {eps}   {span}   {'airing' if s.airing else 'finished'}"


def suggest_offset(ser: Series, season: int) -> int:
    """lmanime numbers episodes absolutely: offset = -(episodes of all EARLIER regular seasons). Season 0 never
    counts; season 1 (or a special) needs none. A suggestion only: the dialog shows it editable."""
    if season <= 1:
        return 0
    return -sum(s.episodes for s in ser.seasons if 1 <= s.number < season)


def title_candidates(ser: Series, cap: int = 4) -> list:
    """Names to search the sites with: the TMDB name first, then the original name and alternative titles, de-duplicated
    on the normalized key. Only used further down the list when an earlier name found nothing on a site."""
    out, seen = [], set()
    for t in [ser.name, ser.original_name, *ser.alt_titles]:
        k = name_key(t or "")
        if k and k not in seen:
            seen.add(k)
            out.append(t.strip())
    return out[:cap]


def episode_names(ser: Series, season: int) -> dict:
    s = next((x for x in ser.seasons if x.number == season), None)
    return dict(s.names) if s else {}


# ---------------------------------------------------------------- JSON <-> dataclass (worker output / GUI)
def series_to_json(ser: Series) -> dict:
    return {"id": ser.id, "name": ser.name, "original_name": ser.original_name, "status": ser.status,
            "alt_titles": ser.alt_titles,
            "seasons": [{"number": s.number, "episodes": s.episodes, "start": s.start, "end": s.end,
                         "airing": s.airing, "names": {str(k): v for k, v in s.names.items()}} for s in ser.seasons]}


def series_from_json(d: dict) -> Series:
    ser = Series(id=int(d["id"]), name=d.get("name", ""), original_name=d.get("original_name", ""),
                 status=d.get("status", ""), alt_titles=list(d.get("alt_titles") or []))
    for s in d.get("seasons") or []:
        ser.seasons.append(Season(number=int(s["number"]), episodes=int(s.get("episodes") or 0),
                                  start=s.get("start", ""), end=s.get("end", ""), airing=bool(s.get("airing")),
                                  names={int(k): v for k, v in (s.get("names") or {}).items()}))
    return ser


# ---------------------------------------------------------------- the two worker jobs
def run_find(client: Client, query: str, out_dir: str, log=print) -> dict:
    """search/multi + details of the first DETAIL_HITS TV hits (season count, genres) + their posters.
    -> {"hits": [...], "error": ""}. Posters are cached in out_dir (w92_<file>)."""
    js = client.get_json("/search/multi", {"query": query, "include_adult": "false", "language": "en-US", "page": 1})
    hits = parse_search(js)
    os.makedirs(out_dir, exist_ok=True)
    for h in hits[:DETAIL_HITS]:
        if h.kind == "tv":
            try:
                apply_details_to_hit(h, client.get_json(f"/tv/{h.id}", {"language": "en-US"}))
            except TmdbError as exc:
                log(f"[tmdb] details failed: {exc}")
        if h.poster_path:
            dest = os.path.join(out_dir, f"{POSTER_SIZE}_{h.poster_path.lstrip('/')}")
            if client.get_poster(h.poster_path, dest):
                h.poster_file = dest
    return {"hits": [vars(h) for h in hits], "error": ""}


def run_show(client: Client, tv_id: int, log=print) -> dict:
    """/tv/{id} + alternative titles + one call per regular season (up to MAX_SEASONS): dates, counts, episode names."""
    ser = parse_series(client.get_json(f"/tv/{int(tv_id)}", {"language": "en-US"}))
    try:
        ser.alt_titles = _alt_titles(client.get_json(f"/tv/{int(tv_id)}/alternative_titles"))
    except TmdbError as exc:
        log(f"[tmdb] alternative titles failed: {exc}")
    for s in [x for x in ser.seasons if not x.special][:MAX_SEASONS]:
        try:
            merge_season_json(ser, client.get_json(f"/tv/{int(tv_id)}/season/{s.number}", {"language": "en-US"}))
        except TmdbError as exc:
            log(f"[tmdb] season {s.number} failed: {exc}")
    return series_to_json(ser)
