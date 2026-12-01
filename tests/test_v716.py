"""v7.16 faster scans: (A) probe cache, (B) skip episodes already owned, (C) sources scanned in parallel.
Fixtures + a synthetic timestamped worker only (tests/sim_worker.py): no docker, no network, no real Sonarr."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections import Counter
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import run  # noqa: E402
from donghua import planner, settings as settings_mod  # noqa: E402
from donghua.probecache import ProbeCache, age_text  # noqa: E402
from gui import engine as engine_mod  # noqa: E402
from gui.engine import Engine, ScanCancelled  # noqa: E402
from tests.sim_worker import KINDS, FakeSonarr, SimWorker, settings_text, sim_scan  # noqa: E402
from tests.test_v72 import write  # noqa: E402

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DAY = 86400.0
BACKUP = os.path.join(HERE, "_backup", "2026-11-30_before-v7.16-scan-speed")


def cfg_fixture(d):
    write(d, "fixture.ini", "[general]\n")
    return settings_mod.load(os.path.join(d, "fixture.ini"))


class Home(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.work = os.path.join(self.d, "cache", "work")
        os.makedirs(self.work, exist_ok=True)

    def home(self, **kw):
        write(self.d, "settings.ini", settings_text(**kw))


# ---------------------------------------------------------------- A. probe cache
class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


GOOD = {"sizes": [[1920, 1080]], "pass": True, "duration": 1300, "subs_en": True, "upload_date": "20261101"}


class ProbeCacheFile(Home):
    def path(self):
        return os.path.join(self.d, "cache", "probe_cache.json")

    def test_roundtrip_fields_and_atomic_file(self):
        c = ProbeCache(self.path(), 7, clock=Clock())
        self.assertTrue(c.put("https://ok.ru/video/1", GOOD))
        c.save()
        self.assertEqual([f for f in os.listdir(os.path.dirname(self.path())) if f.endswith(".tmp")], [])
        with open(self.path(), encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(set(data["https://ok.ru/video/1"]),
                         {"sizes", "pass", "duration", "subs_en", "upload_date", "probed_at"})
        v, age = ProbeCache(self.path(), 7, clock=Clock(1_000_000.0 + 3 * DAY)).get("https://ok.ru/video/1")
        self.assertEqual((v["sizes"], v["duration"], v["subs_en"], int(age)), ([[1920, 1080]], 1300, True, 3))
        self.assertEqual(age_text(age), "(cached, 3d old)")

    def test_ttl_7_days_and_settings_key(self):
        clk = Clock()
        c = ProbeCache(self.path(), 7, clock=clk)
        c.put("u", GOOD)
        clk.t += 7 * DAY - 1
        self.assertIsNotNone(c.get("u"))
        clk.t += 2
        self.assertIsNone(c.get("u"))
        write(self.d, "settings.ini", "[general]\nprobe_cache_days = 2\n")
        self.assertEqual(settings_mod.load(os.path.join(self.d, "settings.ini")).probe_cache_days, 2.0)
        write(self.d, "settings.ini", "[general]\n")
        cfg = settings_mod.load(os.path.join(self.d, "settings.ini"))
        self.assertEqual((cfg.probe_cache_days, cfg.max_parallel_sources), (7.0, 4))

    def test_errors_are_never_cached(self):
        c = ProbeCache(self.path(), 7, clock=Clock())
        for bad in ({"error": "HTTP Error 403"}, {"error": "timeout"}, {"sizes": None}, {}):
            self.assertFalse(c.put("u", bad))
        self.assertIsNone(c.get("u"))

    def test_corrupt_file_starts_empty_with_one_line(self):
        os.makedirs(os.path.dirname(self.path()), exist_ok=True)
        with open(self.path(), "w", encoding="utf-8") as f:
            f.write("{not json")
        lines = []
        c = ProbeCache(self.path(), 7, log=lines.append)
        self.assertEqual((c.data, len(lines)), ({}, 1))
        self.assertIn("starting empty", lines[0])


class CachedProbe(Home):
    """run.cached_probe: a cached mirror is not sent to the worker at all; fresh=True ignores and refreshes."""

    def items(self):
        return [{"id": "ep1", "all": True, "mirrors": [
            {"key": "ok.ru", "host": "ok.ru", "ytdlp_url": "https://ok.ru/v/1"},
            {"key": "dailymotion", "host": "dailymotion", "ytdlp_url": "https://dm.test/v/1"}]}]

    def runner(self, sent):
        def r(kind, items):
            sent.extend(m["ytdlp_url"] for it in items for m in it["mirrors"])
            return {it["id"]: {"tried": {m["key"]: {"sizes": [[1920, 1080]], "pass": True, "url": m["ytdlp_url"],
                                                    "duration": 1300, "subs_en": False} for m in it["mirrors"]},
                               "upload_date": "20261101"} for it in items}
        return r

    def run_probe(self, cache, fresh=False):
        sent, lines = [], []
        cfg = cfg_fixture(self.d)
        with mock.patch.object(run, "say", lines.append):
            out = run.cached_probe({}, "animexin", self.items(), ("ok.ru",), cfg, cache=cache, fresh=fresh,
                                   runner=self.runner(sent))
        return out, sent, lines

    def test_cached_mirror_is_not_requested_and_logged(self):
        clk = Clock()
        cache = ProbeCache(os.path.join(self.d, "pc.json"), 7, clock=clk)
        out, sent, _ = self.run_probe(cache)
        self.assertEqual(len(sent), 2)                       # cold: both mirrors probed and stored
        self.assertEqual(out["ep1"]["mirror"], "ok.ru")
        clk.t += 2 * DAY
        cache = ProbeCache(os.path.join(self.d, "pc.json"), 7, clock=clk)
        out2, sent2, lines = self.run_probe(cache)
        self.assertEqual(sent2, [])                          # warm: no request at all
        self.assertTrue(any("(cached, 2d old)" in ln for ln in lines))
        self.assertEqual((out2["ep1"]["mirror"], out2["ep1"]["has_1080"]), ("ok.ru", True))
        self.assertEqual(set(out2["ep1"]["tried"]), {"ok.ru", "dailymotion"})
        print("summary: cached probe cold=2 requests, warm=0 requests")

    def test_fresh_ignores_and_refreshes(self):
        clk = Clock()
        cache = ProbeCache(os.path.join(self.d, "pc.json"), 7, clock=clk)
        self.run_probe(cache)
        clk.t += 5 * DAY
        _, sent, _ = self.run_probe(cache, fresh=True)
        self.assertEqual(len(sent), 2)
        clk.t += 3 * DAY                                     # 8 days after the first probe, 3 after the refresh
        self.assertIsNotNone(cache.get("https://ok.ru/v/1"))

    def test_error_mirror_is_probed_again_next_time(self):
        cache = ProbeCache(os.path.join(self.d, "pc.json"), 7, clock=Clock())
        cfg = cfg_fixture(self.d)

        def r(kind, items):
            return {"ep1": {"tried": {"ok.ru": {"error": "HTTP Error 403"},
                                      "dailymotion": {"sizes": [[1920, 1080]], "pass": True, "duration": 1300,
                                                      "subs_en": False, "url": "x"}}, "upload_date": ""}}
        with mock.patch.object(run, "say", lambda *_: None):
            run.cached_probe({}, "animexin", self.items(), ("ok.ru",), cfg, cache=cache,
                             runner=r)
            sent = []
            run.cached_probe({}, "animexin", self.items(), ("ok.ru",), cfg, cache=cache,
                             runner=self.runner(sent))
        self.assertEqual(sent, ["https://ok.ru/v/1"])


# ---------------------------------------------------------------- B. skip owned
class SkipOwned(Home):
    def test_sonarr_owned_reads_hasfile_and_never_raises(self):
        class S(FakeSonarr):
            owned = {2, 5}
        self.assertEqual(run.sonarr_owned(S("u", "k"), 7), {(3, 2), (3, 5)})
        lines = []

        class Down(FakeSonarr):
            down = True
        self.assertEqual(run.sonarr_owned(Down("u", "k"), 7, lines.append), set())
        self.assertEqual(len(lines), 1)
        self.assertIn("staged episodes only", lines[0])
        self.assertEqual(run.sonarr_owned(None, 7), set())

    @unittest.skipUnless(os.path.isfile(os.path.join(BACKUP, "donghua", "sonarr.py")), "no v7.16 backup")
    def test_sonarr_client_guard_untouched(self):
        """The GET-only + single-POST guard lives in donghua/sonarr.py: v7.16 reuses it and changes nothing."""
        with open(os.path.join(HERE, "donghua", "sonarr.py"), "rb") as a, \
                open(os.path.join(BACKUP, "donghua", "sonarr.py"), "rb") as b:
            # v7.23 reworded the old owner wording in the docstring only; the code must still be byte for byte
            old = b.read().replace(b"(mas" + b"ter's rule change", b"(rule change").replace(
                b"when the mas" + b"ter presses", b"when the user presses")
            self.assertEqual(a.read(), old)

    def scan(self, owned, down=False, logs=None):
        self.home(sonarr_url="http://fake")

        class S(FakeSonarr):
            pass
        S.owned, S.down, S.n = set(owned), down, 6
        sim = SimWorker(self.work, n_eps=6)
        res, eng = sim_scan(self.d, sim, sonarr=S, kinds=KINDS, logs=logs)
        return res, sim, eng

    def test_owned_episodes_one_locked_row_no_page_no_probe(self):
        res, sim, _ = self.scan({1, 2})
        owned = [i for i in res.items if i.status == "owned"]
        self.assertEqual(sorted((i.season, i.episode) for i in owned), [(3, 1), (3, 2)])   # ONE row per episode
        self.assertTrue(all(not i.checkable and i.reason == "already in Sonarr" for i in owned))
        self.assertEqual(dict(sim.page_urls), {k: 4 for k in KINDS})          # episode pages 1+2 never fetched
        self.assertEqual(len(sim.probed), 16)                                 # and never probed
        self.assertFalse(any(u.endswith(("-1", "-2")) for u in sim.probed))
        print(f"summary: owned 2/6 -> pages {sum(sim.page_urls.values())}/24, probes {len(sim.probed)}/24")

    def test_sonarr_down_one_line_scan_continues(self):
        logs = []
        res, sim, _ = self.scan({1, 2}, down=True, logs=logs)
        self.assertEqual(sum("Sonarr episode files unavailable" in str(x) for x in logs), 1)
        self.assertEqual(Counter(i.status for i in res.items)["owned"], 0)
        self.assertEqual(sum(sim.page_urls.values()), 24)

    def test_planner_owned_status_after_staged(self):
        self.assertIn("owned", planner.STATUSES)
        rows = [mock.Mock(status="owned", season=3, episode=1), mock.Mock(status="owned", season=3, episode=1),
                mock.Mock(status="new", season=3, episode=2)]
        self.assertEqual(len(planner.collapse_owned(rows, set(), "JD")), 2)     # one locked row per episode

    def test_staged_still_skips_without_sonarr(self):
        done = mock.Mock(side_effect=lambda series, s, e, vid=None: e == 3)
        own = run.owned_check(set(), "Jade Dynasty")
        both = run.or_checks(done, own)
        self.assertEqual([both("Jade Dynasty", 3, e, "v") for e in (2, 3)], [False, True])
        own2 = run.owned_check({(3, 2)}, "Jade Dynasty")
        self.assertTrue(run.or_checks(done, own2)("jade dynasty", 3, 2, "v"))
        self.assertFalse(own2("Other Show", 3, 2, "v"))


# ---------------------------------------------------------------- C. parallel sources
def overlaps(a, b):
    return a[3] < b[4] and b[3] < a[4]


class Parallel(Home):
    def test_per_site_one_in_flight_and_delay_floor(self):
        self.home(delay=0.5)                                   # below the floor in settings.ini
        sim = SimWorker(self.work, n_eps=4, page_s=0.02, probe_s=0.01)
        sim_scan(self.d, sim)
        self.assertTrue(all(sim.max_in["site:" + k] == 1 for k in KINDS + ("youtube",)), sim.max_in)
        self.assertTrue(all(spec["delay"] >= 1.5 for spec in sim.specs.values()))
        self.assertFalse([u for spec in sim.specs.values() for u in spec["urls"]
                          if "/api/" in u or "/_next/" in u])     # never a blackhole URL
        for k in KINDS:                                       # series then pages of one site never overlap
            ev = [e for e in sim.events if e[1] == k and e[0] in ("series", "pages")]
            self.assertFalse(any(overlaps(a, b) for i, a in enumerate(ev) for b in ev[i + 1:]))
        cross = [e for e in sim.events if e[0] in ("series", "pages")]
        self.assertTrue(any(overlaps(a, b) and a[1] != b[1] for i, a in enumerate(cross) for b in cross[i + 1:]))
        print("summary: per-site max in flight", {k: sim.max_in["site:" + k] for k in KINDS})

    def test_per_host_one_probe_across_sources(self):
        self.home()
        sim = SimWorker(self.work, n_eps=6, probe_s=0.03)
        sim_scan(self.d, sim)
        probes = [e for e in sim.events if e[0] == "probe"]
        self.assertEqual(len(probes), 24)
        for h in ("ok.ru", "dailymotion", "rumble"):
            ev = sorted((e for e in probes if e[2] == h), key=lambda e: e[3])
            self.assertEqual(sim.max_in["host:" + h], 1)
            self.assertFalse(any(overlaps(a, b) for a, b in zip(ev, ev[1:])), h)
        self.assertTrue(any(overlaps(a, b) and a[2] != b[2] for i, a in enumerate(probes) for b in probes[i + 1:]))
        print("summary: per-host max probes in flight", {h: sim.max_in["host:" + h]
                                                         for h in ("ok.ru", "dailymotion", "rumble")})

    def test_budget_per_source(self):
        self.home(budget=5)
        sim = SimWorker(self.work, n_eps=12)
        res, eng = sim_scan(self.d, sim)
        self.assertEqual({k: s["max"] for k, s in sim.specs.items()}, {k: 4 for k in KINDS})   # 5 - series page
        self.assertEqual(dict(sim.page_urls), {k: 4 for k in KINDS})
        self.assertTrue(any("request budget" in n for n in eng.scan_notes))

    def test_guard_runs_before_the_first_request(self):
        self.home()
        order = []
        sim = SimWorker(self.work, n_eps=3)
        sim_scan(self.d, sim, order=order)
        self.assertEqual(len(order), 1)
        guard = order[0][1]                       # shared sequence number, not a clock (same-tick safe)
        requests = [c for c in sim.calls if c[1] != "vpn+leakcheck"]
        self.assertGreater(len({c[2] for c in requests if c[1] == "series"}), 1)   # several lanes ran
        self.assertTrue(requests)
        self.assertTrue(all(guard < n for n, _, _ in requests), (guard, requests[:3]))
        src = open(os.path.join(HERE, "gui", "engine.py"), encoding="utf-8").read()
        body = src[src.index("    def scan("):src.index("    def _lane(")]
        self.assertLess(body.index("self.bring_up_vpn()"), body.index("ThreadPoolExecutor("))
        worker = open(os.path.join(HERE, "container", "worker.py"), encoding="utf-8").read()
        main = worker[worker.index("def main(argv)"):]
        self.assertLess(main.index("leak_guard()"), main.index("cmd_site_probe"))

    def test_guard_failure_means_zero_requests_in_any_lane(self):
        self.home()
        sim = SimWorker(self.work, n_eps=3)
        with self.assertRaises(engine_mod.EngineError):
            sim_scan(self.d, sim, vpn_error=engine_mod.EngineError("leak check failed"))
        self.assertEqual([c[1] for c in sim.calls], ["vpn+leakcheck"])
        self.assertFalse(sim.events)
        self.assertFalse(sim.probed)

    def test_youtube_is_last_in_pick_order(self):
        self.home(first="youtube", parallel=1)
        sim = SimWorker(self.work, n_eps=3)
        res, eng = sim_scan(self.d, sim)                        # youtube is listed FIRST in settings.ini
        first_requests = [e[1] for e in sim.events if e[0] in ("series", "flat")]
        self.assertEqual(first_requests[-1], "youtube")
        self.assertEqual(first_requests[:4], list(KINDS))

    def test_max_parallel_1_equals_serial_order(self):
        self.home(parallel=1)
        sim = SimWorker(self.work, n_eps=4, probe_s=0.005)
        res1, _ = sim_scan(self.d, sim)
        site = [e for e in sim.events if e[0] in ("series", "pages", "flat")]
        self.assertFalse(any(overlaps(a, b) for i, a in enumerate(site) for b in site[i + 1:]))
        self.assertEqual([e[1] for e in site if e[0] in ("series", "flat")], list(KINDS) + ["youtube"])
        shutil.rmtree(os.path.join(self.d, "cache"), True)
        os.makedirs(self.work)
        self.home(parallel=4)
        res4, _ = sim_scan(self.d, SimWorker(self.work, n_eps=4, probe_s=0.005))
        key = lambda r: [(i.source, i.season, i.episode, i.status, i.mirror) for i in r.items]   # noqa: E731
        self.assertEqual(key(res1), key(res4))                 # same plan, same order

    def test_cancel_leaves_no_running_workers(self):
        self.home()
        keep = {k: getattr(run, k) for k in ("HERE", "CACHE", "WORK", "SUBCHECK", "COMPOSE", "worker", "say")}
        started, real_popen = [], subprocess.Popen

        def popen(*a, **kw):
            p = real_popen(*a, **kw)
            started.append(p)
            return p
        removed = []
        try:
            eng = Engine(self.d)
            eng.log = lambda msg: None
            eng._prepare_env = lambda: None
            eng.bring_up_vpn = lambda: None
            eng.env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
            run.COMPOSE = [sys.executable, "-c", "import time; time.sleep(60)"]     # a stand-in worker process
            eng._rm_containers = lambda names: removed.extend(names)                # no docker in tests
            box = {}

            def go():
                try:
                    eng.scan(KINDS, "jd")
                except BaseException as exc:      # noqa: BLE001
                    box["exc"] = exc
            with mock.patch.object(engine_mod.subprocess, "Popen", popen):
                t = threading.Thread(target=go)
                t.start()
                deadline = time.monotonic() + 20
                while len(eng.running_workers()) < 4 and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertEqual(len(eng.running_workers()), 4)       # 4 sources really in flight at once
                eng.cancel_scan()
                t.join(30)
        finally:
            for k, v in keep.items():
                setattr(run, k, v)
        self.assertFalse(t.is_alive())
        self.assertIsInstance(box.get("exc"), ScanCancelled)
        self.assertEqual(eng.running_workers(), [])
        self.assertTrue(all(p.poll() is not None for p in started))
        self.assertGreaterEqual(len(removed), 4)                      # named containers force-removed
        self.assertFalse([th for th in threading.enumerate() if th.name.startswith("scan-lane")])
        print(f"summary: cancel stopped {len(started)} worker processes, 0 running")


class CliFlags(unittest.TestCase):
    def test_fresh_flag_and_cache_wiring(self):
        src = open(os.path.join(HERE, "run.py"), encoding="utf-8").read()
        self.assertIn('"--fresh"', src)
        self.assertIn("cache=pcache, fresh=opts.fresh", src)
        self.assertIn("owned_check=owned", src)


if __name__ == "__main__":
    unittest.main()
