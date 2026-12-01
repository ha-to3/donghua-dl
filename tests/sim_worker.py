"""v7.16 test / measurement helper: a synthetic VPN worker (no docker, no network) with timestamps.

series -> N synthetic posts "Jade Dynasty Season 3 Episode n"; pages -> one English mirror per page (host spread over
ok.ru / dailymotion / rumble); site-probe -> sleeps `probe_s` per mirror (yt-dlp + the per-probe pause) and returns
1920x1080 for each. Every call is recorded with start/end times; in-flight counters per site and per video host
record the highest concurrency ever seen."""
import itertools
import json
import os
import threading
import time
from collections import Counter

HOSTS = ("ok.ru", "dailymotion", "rumble")
KINDS = ("animexin", "animekhor", "lmanime", "animekill")


def settings_text(kinds=KINDS + ("youtube",), parallel=4, sonarr_url="", budget=40, delay=1.5, first=None):
    """[general] + one [source:jd] section with every kind (no offsets). first: a kind listed first (try order)."""
    kinds = list(kinds)
    if first:
        kinds.remove(first)
        kinds.insert(0, first)
    urls = {k: f"https://{k}.test/jade-dynasty-season-3/" for k in KINDS}
    urls["youtube"] = "https://www.youtube.com/playlist?list=PLsim"
    lines = ["[general]", "staging_dir = staging", f"sonarr_url = {sonarr_url}", f"max_page_requests = {budget}",
             f"request_delay = {delay}", f"max_parallel_sources = {parallel}", "",
             "[source:jd]", "source = " + ", ".join(kinds), "series = Jade Dynasty", "default_season = 3"]
    lines += [f"{k}_url = {urls[k]}" for k in kinds]
    return "\n".join(lines) + "\n"


class FakeSonarr:
    """GET-only stand-in for donghua.sonarr.Sonarr: S3E1..n, `owned` episodes have a file; down=True -> errors."""
    owned: set = set()
    n = 25
    down = False

    def __init__(self, url, key):
        self.url = url

    def find_series(self, name):
        return {"id": 7, "title": "Jade Dynasty", "seasons": [{"seasonNumber": 3}]}

    def episode_titles(self, sid):
        return {(3, e): f"Episode {e}" for e in range(1, self.n + 1)}

    def seasons(self, ser):
        return [3]

    def episode_rows(self, sid):
        if self.down:
            from donghua.sonarr import SonarrError
            raise SonarrError("connection refused")
        return [{"seasonNumber": 3, "episodeNumber": e, "hasFile": e in self.owned} for e in range(1, self.n + 1)]


class SimWorker:
    def __init__(self, work, n_eps=25, probe_s=0.0, page_s=0.0, block=None):
        self.work, self.n, self.probe_s, self.page_s = work, n_eps, probe_s, page_s
        self.block = block                       # threading.Event: every call waits on it (cancel tests)
        self.events = []                          # (what, kind, host, t0, t1)
        self.specs = {}                           # kind -> the pages_in spec the host sent
        self.page_urls = Counter()                # kind -> episode pages fetched
        self.probed = []                          # ytdlp_urls actually probed
        self._lock = threading.Lock()
        self.seq = itertools.count()              # ONE ordering for guard + every request (no clock ticks)
        self.calls = []                           # (seq, cmd, first arg) in the order calls started
        self._in = Counter()
        self.max_in = Counter()                   # "site:<kind>" / "host:<host>" -> highest in-flight count

    def _enter(self, key):
        with self._lock:
            self._in[key] += 1
            self.max_in[key] = max(self.max_in[key], self._in[key])

    def _leave(self, key):
        with self._lock:
            self._in[key] -= 1

    def _out(self, name, obj):
        with open(os.path.join(self.work, name.rsplit("/", 1)[-1]), "w", encoding="utf-8") as f:
            json.dump(obj, f)

    def _rec(self, what, kind, host, t0):
        with self._lock:
            self.events.append((what, kind, host, t0, time.monotonic()))

    def stamp(self, what, arg=""):
        """Take the next shared sequence number under the lock; -> it."""
        with self._lock:
            n = next(self.seq)
            self.calls.append((n, what, arg))
            return n

    def __call__(self, env, cmd, *args):
        if self.block is not None:
            self.block.wait(30)
        self.stamp(cmd, args[0] if args else "")
        t0 = time.monotonic()
        if cmd == "series":
            kind = args[0]
            self._enter("site:" + kind)
            time.sleep(self.page_s)
            posts = [{"url": f"https://{kind}.test/jade-dynasty-season-3-episode-{e}/",
                      "title": f"Jade Dynasty Season 3 Episode {e} English Sub", "number": e}
                     for e in range(1, self.n + 1)]
            self._out(args[2], {"heading": "Jade Dynasty Season 3", "posts": posts, "requests": 1, "blocked": ""})
            self._leave("site:" + kind)
            self._rec("series", kind, "", t0)
        elif cmd == "pages":
            kind = args[0]
            self._enter("site:" + kind)
            with open(os.path.join(self.work, args[1].rsplit("/", 1)[-1]), encoding="utf-8") as f:
                spec = json.load(f)
            self.specs[kind] = spec
            res = {}
            for u in spec["urls"][spec["max"]:]:      # like the worker's Fetcher: the rest is cut by the budget
                res[u] = {"title": "", "mirrors": [], "error": f"request budget of {spec['max']} per run reached"}
            for u in spec["urls"][: spec["max"]]:
                time.sleep(self.page_s)
                self.page_urls[kind] += 1
                e = int(u.rstrip("/").rsplit("-", 1)[-1])
                host = HOSTS[(e + KINDS.index(kind)) % len(HOSTS)]
                res[u] = {"title": "", "error": "", "mirrors": [
                    {"label": "English", "host": host, "url": f"https://{host}.test/embed/{kind}-{e}",
                     "ytdlp_url": f"https://{host}.test/v/{kind}-{e}", "ident": "", "lang": "en", "index": 0}]}
            self._out(args[2], res)
            self._leave("site:" + kind)
            self._rec("pages", kind, "", t0)
        elif cmd == "site-probe":
            with open(os.path.join(self.work, args[0].rsplit("/", 1)[-1]), encoding="utf-8") as f:
                items = json.load(f)
            out = {}
            for it in items:
                tried = {}
                for mm in it["mirrors"]:
                    key = "host:" + mm["host"]
                    self._enter(key)
                    t1 = time.monotonic()
                    time.sleep(self.probe_s)
                    with self._lock:
                        self.probed.append(mm["ytdlp_url"])
                    self._leave(key)
                    self._rec("probe", it["id"], mm["host"], t1)
                    tried[mm["key"]] = {"sizes": [[1920, 1080]], "pass": True, "url": mm["ytdlp_url"],
                                        "duration": 1300, "subs_en": False, "upload_date": "20261101"}
                k0 = it["mirrors"][0]["key"]
                out[it["id"]] = {"mirror": k0, "url": it["mirrors"][0]["ytdlp_url"], "has_1080": True,
                                 "max_height": 1080, "duration": 1300, "upload_date": "20261101", "subs_en": False,
                                 "tried": tried}
            self._out(args[1], out)
        elif cmd == "flat":
            self._enter("site:youtube")
            time.sleep(self.page_s)
            self._out(args[1], [])
            self._leave("site:youtube")
            self._rec("flat", "youtube", "", t0)
        return 0


def sim_scan(home, sim, fresh=False, sonarr=None, order=None, kinds=KINDS + ("youtube",), logs=None,
             vpn_error=None):
    """Run the REAL Engine.scan on `home` with `sim` as the worker. order: list that receives 'vpn+leakcheck'
    when the (stubbed) VPN + leak guard runs, with its sim.seq number; vpn_error: the guard raises it. sonarr: a FakeSonarr subclass or None. -> (ScanResult, engine)."""
    from unittest import mock

    import run
    from gui.engine import Engine
    keep = {k: getattr(run, k) for k in ("HERE", "CACHE", "WORK", "SUBCHECK", "COMPOSE", "worker", "say")}
    try:
        eng = Engine(home)
        eng.log = (lambda msg: logs.append(str(msg))) if logs is not None else (lambda msg: None)
        run.worker = sim
        eng._worker = sim                         # the YouTube lane calls the engine's worker directly
        eng._prepare_env = lambda: None

        def vpn():
            n = sim.stamp("vpn+leakcheck")
            if order is not None:
                order.append(("vpn+leakcheck", n))
            if vpn_error is not None:
                raise vpn_error
        eng.bring_up_vpn = vpn
        patches = []
        if sonarr is not None:
            patches = [mock.patch("donghua.sonarr.Sonarr", sonarr),
                       mock.patch.object(run, "read_env_value", lambda k: "x" if k == "SONARR_API_KEY" else "")]
        for p in patches:
            p.start()
        try:
            res = eng.scan(kinds, "jd", fresh=fresh)
        finally:
            for p in patches:
                p.stop()
        return res, eng
    finally:
        for k, v in keep.items():
            setattr(run, k, v)
