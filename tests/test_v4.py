"""v4 tests: fractional episodes, reserved names, ambiguous sub labels, fetcher status/challenge handling,
run.py cross-source logic, worker.py no-overwrite / ffprobe-delete / Referer. Network = a local 127.0.0.1 server only."""
import importlib.util
import json
import os
import sys
import tempfile
import threading
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from donghua import naming, parser  # noqa: E402
from donghua.history import History  # noqa: E402
from donghua.sources import animekhor, animexin  # noqa: E402
from donghua.sources import fetch as fetch_mod  # noqa: E402
from donghua.sources.fetch import FetchError, Fetcher, SourceBlocked  # noqa: E402


def load_module(name, rel):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, rel))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


run = load_module("donghua_run", "run.py")
worker = load_module("donghua_worker", os.path.join("container", "worker.py"))


def fixture(name):
    with open(os.path.join(HERE, "fixtures", name), encoding="utf-8") as f:
        return f.read()


# ------------------------------------------------------------------ 1. fractional episode numbers

class FractionalEpisode(unittest.TestCase):
    def test_episode_2_5_is_an_extra_not_episode_2(self):
        p = parser.classify("Jade Dynasty Season 3 Episode 2.5 Subtitle")
        self.assertEqual(p.kind, "extra")
        self.assertIsNone(p.episode)

    def test_whole_episode_still_parses(self):
        p = parser.classify("Jade Dynasty Season 3 Episode 2 Subtitle")
        self.assertEqual((p.kind, p.episode), ("episode", 2))

    def test_dedupe_prefers_whole_episode_over_fractional(self):
        from donghua import planner
        entries = [planner.Entry("frac", "Jade Dynasty Season 3 Episode 2.5", 1300, 1),
                   planner.Entry("whole", "Jade Dynasty Season 3 Episode 2", 1300, 2)]
        for e in entries:
            e.has_1080, e.max_height = True, 1080
        rows = planner.build_plan(entries, series="Jade Dynasty", default_season=3, done_check=lambda *a: False)
        new = [r for r in rows if r.status == "new"]
        self.assertEqual([(r.entry.id, r.episode) for r in new], [("whole", 2)])


# ------------------------------------------------------------------ 7. reserved Windows names

class ReservedNames(unittest.TestCase):
    def test_reserved_stems_get_underscore(self):
        for n in ("CON", "con", "PRN", "AUX", "NUL", "COM1", "com9", "LPT1", "lpt9", "NUL.txt", "Con.en.srt"):
            self.assertEqual(naming.clean(n), "_" + n, n)

    def test_normal_names_unchanged(self):
        for n in ("Console", "COM10", "Jade Dynasty", "Aux Show", "LPT"):
            self.assertEqual(naming.clean(n), n, n)

    def test_series_folder_and_file_prefix(self):
        self.assertTrue(naming.episode_base("NUL", 1, 2, "Pilot").startswith("_NUL - S01E02 - "))
        self.assertEqual(naming.season_dir("CON", 1).split("/")[0].split("\\")[0], "_CON")

    def test_episode_title_fragment_not_prefixed(self):
        # the title is only a fragment inside "Series - S01E02 - Title ...", so it is not a device name there
        self.assertIn(" - NUL ", naming.episode_base("Show", 1, 2, "NUL"))


# ------------------------------------------------------------------ 3. ambiguous sub labels (animekhor too)

class AmbiguousLabels(unittest.TestCase):
    def setUp(self):
        self.ms = animekhor.parse_episode(fixture("ak_episode_jd3_e2.html")).mirrors
        self.prio = ["ok.ru", "dailymotion", "rumble"]

    def test_multi_sub_mirror_is_not_english(self):
        dm = [m for m in self.ms if m.host == "dailymotion"][0]
        self.assertIn("MULTI SUB", dm.label)
        self.assertEqual(dm.lang, "all")

    def test_default_excludes_multi_sub(self):
        usable, _ = animekhor.select_mirrors(self.ms, self.prio, False)
        self.assertTrue(usable)
        self.assertTrue(all(m.lang == "en" for m in usable))
        self.assertNotIn("dailymotion", [m.host for m in usable])

    def test_only_multi_sub_page_is_not_staged(self):
        ms = [m for m in self.ms if m.host == "dailymotion"]
        usable, why = animekhor.select_mirrors(ms, self.prio, False)
        self.assertEqual(usable, [])
        self.assertTrue(why)

    def test_setting_on_adds_them_after_english(self):
        usable, _ = animekhor.select_mirrors(self.ms, self.prio, True)
        hosts = [m.host for m in usable]
        self.assertIn("dailymotion", hosts)
        self.assertEqual(usable[0].lang, "en")
        self.assertEqual([m.lang for m in usable], sorted((m.lang for m in usable), key=lambda x: x != "en"))

    def test_animexin_is_the_same_function(self):
        self.assertIs(animexin.select_mirrors, animekhor.select_mirrors)


# ------------------------------------------------------------------ fetcher: 403/503/429, challenge, flaresolverr

CHALLENGE = "<html><head><title>Just a moment...</title></head><body>_cf_chl_opt</body></html>"
OK_PAGE = "<html><body><h1>real page</h1></body></html>"


class _Handler(BaseHTTPRequestHandler):
    routes = {}
    seen = []

    def log_message(self, *a):
        pass

    def do_GET(self):
        type(self).seen.append(self.path)
        status, body = type(self).routes.get(self.path, (404, "nope"))
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):             # fake FlareSolverr
        n = int(self.headers.get("Content-Length", 0))
        req = json.loads(self.rfile.read(n))
        type(self).seen.append("POST " + req["url"])
        mode = type(self).routes.get("/v1", ("ok", OK_PAGE))
        if mode[0] == "ok":
            out = {"status": "ok", "solution": {"status": 200, "response": mode[1]}}
        elif mode[0] == "still-challenge":
            out = {"status": "ok", "solution": {"status": 200, "response": CHALLENGE}}
        else:
            out = {"status": "error", "message": "timeout"}
        data = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class FetcherCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    def setUp(self):
        _Handler.routes, _Handler.seen = {}, []
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self._orig_sleep = fetch_mod.time.sleep
        fetch_mod.time.sleep = lambda s: None            # the 1.5 s floor is asserted separately, not slept through
        self.addCleanup(setattr, fetch_mod.time, "sleep", self._orig_sleep)

    def fetcher(self, **kw):
        return Fetcher(self.tmp.name, **kw)

    def test_bare_403_503_429_stop_the_source_without_retry(self):
        for code in (403, 503, 429):
            _Handler.routes, _Handler.seen = {"/a": (code, "denied"), "/b": (200, OK_PAGE)}, []
            f = self.fetcher(bypass=lambda u: self.fail("bypass must not run for a bare status"))
            with self.assertRaises(SourceBlocked, msg=code):
                f.get(self.base + "/a", use_cache=False)
            self.assertEqual(_Handler.seen, ["/a"], f"{code}: exactly one request, no retry")
            self.assertEqual(f.requests, 1)
            with self.assertRaises(SourceBlocked):         # the source stays stopped: no further requests
                f.get(self.base + "/b")
            self.assertEqual(_Handler.seen, ["/a"])

    def test_other_http_error_is_a_plain_page_error(self):
        _Handler.routes = {"/gone": (404, "gone"), "/ok": (200, OK_PAGE)}
        f = self.fetcher(bypass=None)
        with self.assertRaises(FetchError) as cm:
            f.get(self.base + "/gone")
        self.assertNotIsInstance(cm.exception, SourceBlocked)
        self.assertEqual(f.get(self.base + "/ok"), OK_PAGE)          # source keeps working

    def test_challenge_goes_to_bypass_and_result_is_cached(self):
        _Handler.routes = {"/c": (403, CHALLENGE)}
        calls = []
        f = self.fetcher(bypass=lambda u: (calls.append(u), OK_PAGE)[1])
        self.assertEqual(f.get(self.base + "/c"), OK_PAGE)
        self.assertEqual(len(calls), 1)
        self.assertEqual(f.get(self.base + "/c"), OK_PAGE)           # cached: no new request
        self.assertEqual(len(calls), 1)
        self.assertEqual(f.requests, 2)                               # the cheap try + the solver call, both budgeted

    def test_challenge_with_200_status_is_detected(self):
        _Handler.routes = {"/c": (200, CHALLENGE)}
        f = self.fetcher(bypass=lambda u: OK_PAGE)
        self.assertEqual(f.get(self.base + "/c"), OK_PAGE)

    def test_bypass_retried_once_then_source_stopped(self):
        _Handler.routes = {"/c": (503, CHALLENGE)}
        calls = []

        def bad(u):
            calls.append(u)
            raise FetchError("flaresolverr: timeout")
        f = self.fetcher(bypass=bad)
        with self.assertRaises(SourceBlocked):
            f.get(self.base + "/c")
        self.assertEqual(len(calls), 2)                               # first try + exactly one retry
        self.assertTrue(f.blocked)

    def test_no_bypass_configured_stops_the_source(self):
        _Handler.routes = {"/c": (200, CHALLENGE)}
        with self.assertRaises(SourceBlocked):
            self.fetcher(bypass=None).get(self.base + "/c")

    def test_flaresolverr_client_over_http(self):
        _Handler.routes = {"/c": (403, CHALLENGE), "/v1": ("ok", OK_PAGE)}
        f = self.fetcher(bypass=fetch_mod.FlareSolverr(self.base + "/v1").fetch)
        self.assertEqual(f.get(self.base + "/c"), OK_PAGE)
        self.assertIn("POST " + self.base + "/c", _Handler.seen)

    def test_flaresolverr_returning_challenge_again_is_failure(self):
        _Handler.routes = {"/c": (403, CHALLENGE), "/v1": ("still-challenge", "")}
        f = self.fetcher(bypass=fetch_mod.FlareSolverr(self.base + "/v1").fetch)
        with self.assertRaises(SourceBlocked):
            f.get(self.base + "/c")

    def test_flaresolverr_error_is_failure(self):
        _Handler.routes = {"/c": (403, CHALLENGE), "/v1": ("error", "")}
        f = self.fetcher(bypass=fetch_mod.FlareSolverr(self.base + "/v1").fetch)
        with self.assertRaises(SourceBlocked):
            f.get(self.base + "/c")

    def test_flaresolverr_waits_for_a_sidecar_that_is_still_starting(self):
        import socket
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()                                                # nothing listens: connection refused
        fs = fetch_mod.FlareSolverr(f"http://127.0.0.1:{port}/v1", ready_wait=0)
        with self.assertRaises(FetchError):
            fs.fetch("http://x.invalid/")
        sleeps = []

        def stop_after_first_wait(sec):
            sleeps.append(sec)
            raise KeyboardInterrupt                                 # leave the wait loop; proves it tried to wait
        fetch_mod.time.sleep = stop_after_first_wait
        fs = fetch_mod.FlareSolverr(f"http://127.0.0.1:{port}/v1", ready_wait=60)
        with self.assertRaises(KeyboardInterrupt):
            fs.fetch("http://x.invalid/")
        self.assertTrue(sleeps, "refused connection must be waited on, not failed at once")

    def test_budget_counts_bypass_calls(self):
        _Handler.routes = {"/c": (403, CHALLENGE)}
        f = self.fetcher(bypass=lambda u: OK_PAGE, max_requests=1)
        with self.assertRaises(SourceBlocked):                        # 1 request spent on the cheap try, none left
            f.get(self.base + "/c")

    def test_blackhole_url_never_requested_and_no_robots_fetch(self):
        f = self.fetcher(bypass=None)
        with self.assertRaises(FetchError):
            f.get(self.base + "/blackhole/x")
        _Handler.routes = {"/p": (200, OK_PAGE)}
        f.get(self.base + "/p")
        self.assertEqual(_Handler.seen, ["/p"])                       # no /robots.txt, no blackhole
        self.assertNotIn("robots", open(fetch_mod.__file__, encoding="utf-8").read().replace("robots.txt is not used", "")
                         .replace("robots.txt is not fetched", ""))

    def test_min_gap_floor_is_1_5_seconds(self):
        self.assertEqual(self.fetcher(min_gap=0.1).min_gap, 1.5)

    def test_ordinary_page_with_cloudflare_script_is_not_a_challenge(self):
        page = '<html><script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script><h1>Episode</h1></html>'
        self.assertFalse(fetch_mod.is_challenge(page))


# ------------------------------------------------------------------ run.py: cross-source staged detection

class RunCrossSource(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.hist = History(os.path.join(self.tmp.name, "h.json"))
        self.staging = os.path.join(self.tmp.name, "staging")

    def stage(self, series, s, e, ext=".mkv"):
        d = os.path.join(self.staging, naming.season_dir(series, s))
        os.makedirs(d, exist_ok=True)
        open(os.path.join(d, f"{naming.clean(series)} - S{s:02d}E{e:02d} - Title WEBDL-1080p{ext}"), "w").close()

    def test_staged_on_disk_matches_episode_not_neighbour(self):
        self.stage("Jade Dynasty", 3, 2)
        self.assertTrue(run.staged_on_disk(self.staging, "Jade Dynasty", 3, 2))
        self.assertFalse(run.staged_on_disk(self.staging, "Jade Dynasty", 3, 3))
        self.assertFalse(run.staged_on_disk(self.staging, "Jade Dynasty", 2, 2))
        self.assertFalse(run.staged_on_disk(self.staging, "Other Show", 3, 2))

    def test_srt_alone_is_not_a_staged_episode(self):
        self.stage("Jade Dynasty", 3, 4, ext=".en.srt")
        self.assertFalse(run.staged_on_disk(self.staging, "Jade Dynasty", 3, 4))

    def test_done_sees_history_by_video_and_by_episode_and_disk(self):
        claimed = {}
        done, skip = run.make_checks(self.hist, self.staging, claimed)
        self.assertFalse(done("Jade Dynasty", 3, 1, "vid1"))
        self.hist.record("Jade Dynasty", 3, 1, "vid1", "x.mkv")
        self.assertTrue(done("Jade Dynasty", 3, 1, "other-id"))      # same episode, other source's id
        self.assertTrue(done("Jade Dynasty", 3, 9, "vid1"))          # same video id
        self.stage("Jade Dynasty", 3, 2)
        self.assertTrue(done("Jade Dynasty", 3, 2, "zzz"))

    def test_skip_includes_claimed_by_earlier_source_case_insensitive(self):
        claimed = {("jade dynasty", 3, 5): "animexin"}
        done, skip = run.make_checks(self.hist, self.staging, claimed)
        self.assertFalse(done("Jade Dynasty", 3, 5, "v"))
        self.assertTrue(skip("Jade Dynasty", 3, 5, "v"))
        self.assertFalse(skip("Jade Dynasty", 3, 6, "v"))

    def test_apply_claims_earlier_source_wins(self):
        R = types.SimpleNamespace
        claimed = {}
        a = [R(season=3, episode=1, status="new", reason=""), R(season=3, episode=2, status="no-1080p", reason="")]
        run.apply_claims(a, "Jade Dynasty", "animexin", claimed)
        self.assertEqual(claimed, {("jade dynasty", 3, 1): "animexin"})   # only 'new' rows claim
        b = [R(season=3, episode=1, status="new", reason=""), R(season=3, episode=2, status="new", reason=""),
             R(season=3, episode=3, status="compilation", reason="")]
        run.apply_claims(b, "Jade Dynasty", "animekhor", claimed)
        self.assertEqual([r.status for r in b], ["dup-skipped", "new", "compilation"])
        self.assertIn("animexin", b[0].reason)
        self.assertEqual(claimed[("jade dynasty", 3, 2)], "animekhor")

    def test_origin(self):
        self.assertEqual(run.origin("https://animexin.dev/jade-dynasty-episode-2/"), "https://animexin.dev/")
        self.assertEqual(run.origin("https://animekhor.org/x/y/"), "https://animekhor.org/")
        self.assertEqual(run.origin(""), "")

    def test_unknown_source_is_reported_with_known_names(self):
        srcs = [types.SimpleNamespace(name="jade-dynasty"), types.SimpleNamespace(name="other")]
        msg = run.unknown_sources(srcs, "nope")
        self.assertIn("nope", msg)
        self.assertIn("jade-dynasty", msg)
        self.assertIn("other", msg)
        self.assertEqual(run.unknown_sources(srcs, "other"), "")
        self.assertEqual(run.unknown_sources(srcs, None), "")

    def test_main_exits_2_on_unknown_source_before_any_network(self):
        import subprocess
        r = subprocess.run([sys.executable, os.path.join(ROOT, "run.py"), "--dry-run", "--source", "no-such-source"],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("Known sources", r.stdout)
        self.assertNotIn("real public IP", r.stdout)                 # it never got as far as the leak-guard step


# ------------------------------------------------------------------ worker.py

class WorkerMove(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def path(self, n, data=b""):
        p = os.path.join(self.tmp.name, n)
        with open(p, "wb") as f:
            f.write(data)
        return p

    def test_moves_when_target_absent(self):
        src, dst = self.path("a", b"new"), os.path.join(self.tmp.name, "b")
        worker.move_no_replace(src, dst)
        self.assertEqual(open(dst, "rb").read(), b"new")
        self.assertFalse(os.path.exists(src))

    def test_refuses_existing_target_and_keeps_both(self):
        src, dst = self.path("a", b"new"), self.path("b", b"OLD")
        with self.assertRaises(FileExistsError):
            worker.move_no_replace(src, dst)
        self.assertEqual(open(dst, "rb").read(), b"OLD")
        self.assertTrue(os.path.exists(src))

    def test_fallback_copy_path_when_hardlink_unsupported(self):
        real = os.link

        def nolink(a, b):
            raise OSError(18, "cross-device")
        worker.os.link = nolink
        try:
            src, dst = self.path("a", b"new"), os.path.join(self.tmp.name, "b")
            worker.move_no_replace(src, dst)
            self.assertEqual(open(dst, "rb").read(), b"new")
            self.assertFalse(os.path.exists(src))
            src2, dst2 = self.path("c", b"x"), self.path("d", b"OLD")
            with self.assertRaises(FileExistsError):
                worker.move_no_replace(src2, dst2)
            self.assertEqual(open(dst2, "rb").read(), b"OLD")
        finally:
            worker.os.link = real

    def test_race_between_check_and_move_cannot_overwrite(self):
        """A writer creates FINAL after any exists() check but before the move: the move must still refuse."""
        src, dst = self.path("a", b"mine"), os.path.join(self.tmp.name, "final")
        real = os.path.exists
        state = {"n": 0}

        def racing_exists(p):
            r = real(p)
            if p == dst and state["n"] == 0:
                state["n"] = 1
                with open(dst, "wb") as f:          # the other writer wins right after our check said "absent"
                    f.write(b"THEIRS")
            return r
        worker.os.path.exists = racing_exists
        try:
            self.assertFalse(worker.os.path.exists(dst))   # our check: absent ...
            with self.assertRaises(FileExistsError):       # ... but the move refuses
                worker.move_no_replace(src, dst)
        finally:
            worker.os.path.exists = real
        self.assertEqual(open(dst, "rb").read(), b"THEIRS")


class _FakeYDL:
    created = []

    def __init__(self, opts):
        self.opts = opts
        _FakeYDL.created.append(opts)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def download(self, urls):
        d = os.path.dirname(self.opts["outtmpl"])
        with open(os.path.join(d, "video.mkv"), "wb") as f:
            f.write(b"VIDEO")


class WorkerDownload(unittest.TestCase):
    """cmd_download with a fake yt_dlp: no network, no ffmpeg."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dest = os.path.join(self.tmp.name, "staging", "Show", "Season 01")
        self.jobs = os.path.join(self.tmp.name, "jobs.json")
        self.out = os.path.join(self.tmp.name, "results.json")
        self.saved = (sys.modules.get("yt_dlp"), worker.WORK_TMP, worker.video_size, worker.make_subcheck)
        sys.modules["yt_dlp"] = types.SimpleNamespace(YoutubeDL=_FakeYDL)
        worker.WORK_TMP = os.path.join(self.tmp.name, "tmp")
        worker.make_subcheck = lambda *a, **k: None
        _FakeYDL.created = []
        self.addCleanup(self.restore)

    def restore(self):
        mod, worker.WORK_TMP, worker.video_size, worker.make_subcheck = self.saved
        if mod is None:
            sys.modules.pop("yt_dlp", None)
        else:
            sys.modules["yt_dlp"] = mod

    def run_job(self, size=(1920, 1080), **extra):
        worker.video_size = lambda p: size
        job = {"id": "v1", "height": 1080, "fallback": False, "subs": False, "dest_dir": self.dest,
               "base": "Show - S01E01 - T WEBDL-1080p", "url": "https://example.invalid/v", "rule": "width_or_height"}
        job.update(extra)
        json.dump([job], open(self.jobs, "w"))
        worker.cmd_download(self.jobs, self.out)
        return json.load(open(self.out))[0]

    def test_stages_new_file(self):
        r = self.run_job()
        self.assertTrue(r["ok"], r)
        self.assertEqual(open(os.path.join(self.dest, "Show - S01E01 - T WEBDL-1080p.mkv"), "rb").read(), b"VIDEO")

    def test_existing_staged_file_is_never_overwritten(self):
        os.makedirs(self.dest)
        final = os.path.join(self.dest, "Show - S01E01 - T WEBDL-1080p.mkv")
        open(final, "wb").write(b"KEEP ME")
        r = self.run_job()
        self.assertFalse(r["ok"])
        self.assertIn("already exists", r["error"])
        self.assertEqual(open(final, "rb").read(), b"KEEP ME")

    def test_below_1080_is_deleted_not_staged(self):
        r = self.run_job(size=(1280, 720))
        self.assertFalse(r["ok"])
        self.assertTrue(r.get("no1080") or "no1080" in r or "no-1080p" in r["error"], r)
        self.assertIn("no-1080p", r["error"])
        self.assertFalse(os.path.exists(os.path.join(self.dest, "Show - S01E01 - T WEBDL-1080p.mkv")))
        left = [f for _, _, fs in os.walk(os.path.join(self.tmp.name, "tmp")) for f in fs]
        self.assertEqual(left, [], "the rejected download must be deleted, not left behind")

    def test_fallback_allows_lower_quality(self):
        r = self.run_job(size=(1280, 720), fallback=True)
        self.assertTrue(r["ok"], r)

    def test_referer_is_passed_per_job(self):
        self.run_job(referer="https://animexin.dev/")
        self.assertEqual(_FakeYDL.created[-1]["http_headers"], {"Referer": "https://animexin.dev/"})

    def test_no_referer_header_when_none_given(self):
        self.run_job()
        self.assertNotIn("http_headers", _FakeYDL.created[-1])


class WorkerReferers(unittest.TestCase):
    def test_probe_uses_the_item_referer_for_ok_ru_only(self):
        seen = []

        class Y:
            def __init__(self, opts):
                self.hdr = opts.get("http_headers", {})

            def extract_info(self, url, download=False):
                seen.append((url, self.hdr.get("Referer", "")))
                h = 1080 if "ok.invalid" in url else 720      # dailymotion first, too small: ok.ru gets probed
                return {"formats": [{"width": h * 16 // 9, "height": h, "vcodec": "avc1"}], "duration": 1300,
                        "upload_date": "20260101", "subtitles": {}}
        saved = sys.modules.get("yt_dlp")
        sys.modules["yt_dlp"] = types.SimpleNamespace(YoutubeDL=Y)
        real_sleep, worker.time.sleep = worker.time.sleep, lambda x: None
        self.addCleanup(setattr, worker.time, "sleep", real_sleep)
        tmp = tempfile.TemporaryDirectory()
        try:
            inp, out = os.path.join(tmp.name, "i.json"), os.path.join(tmp.name, "o.json")
            json.dump([{"id": "e1", "referer": "https://animexin.dev/",
                        "mirrors": [{"key": "dailymotion", "host": "dailymotion", "ytdlp_url": "https://dm.invalid/1"},
                                    {"key": "ok.ru", "host": "ok.ru", "ytdlp_url": "https://ok.invalid/1"}]}],
                      open(inp, "w"))
            worker.cmd_site_probe(inp, out)
        finally:
            tmp.cleanup()
            if saved is None:
                sys.modules.pop("yt_dlp", None)
            else:
                sys.modules["yt_dlp"] = saved
        refs = dict(seen)
        self.assertEqual(refs.get("https://dm.invalid/1", ""), "")
        self.assertIn("https://ok.invalid/1", refs)
        self.assertEqual(refs["https://ok.invalid/1"], "https://animexin.dev/")


if __name__ == "__main__":
    unittest.main()
