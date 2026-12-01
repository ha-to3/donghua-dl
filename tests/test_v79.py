"""v7.9 scan progress model (gui/progress.py): weights, N estimates and their correction, monotonic percent, 100 % at
the end, ETA text, parsing of every worker / run.py line format, and the engine hooks. No network, no docker."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from gui import progress as P


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def tick(self, s):
        self.t += s


def make(sources=(("jd-lm", "lmanime"), ("jd-ak", "animekill")), budget=40):
    clk = Clock()
    sp = P.ScanProgress(clock=clk)
    sp.begin(list(sources), budget)
    return sp, clk


def status(sp):
    return dict(sp.snapshot()["sources"])


class Weights(unittest.TestCase):
    def test_weights_documented_values(self):
        self.assertEqual((P.W_VPN, P.W_SERIES, P.W_PAGE, P.W_PROBE), (15.0, 5.0, 2.0, 6.0))
        self.assertGreater(P.W_PROBE, P.W_PAGE)            # probes are slower than a page request

    def test_start_is_zero_and_vpn_stage(self):
        sp, _ = make()
        snap = sp.snapshot()
        self.assertEqual(snap["percent"], 0)
        self.assertTrue(snap["active"])
        self.assertEqual(snap["stage"], "Starting VPN and leak check")
        self.assertIn("estimating...", snap["text"])

    def test_vpn_check_ok_line_moves_bar(self):
        sp, _ = make()
        self.assertTrue(sp.feed("[vpn-check] OK: traffic leaves through the VPN."))
        self.assertGreater(sp.snapshot()["percent"], 0)

    def test_vpn_abort_does_not_count(self):
        sp, _ = make()
        self.assertFalse(sp.feed("[vpn-check] ABORT: REAL_IP not provided."))
        self.assertEqual(sp.snapshot()["percent"], 0)

    def test_pages_cap_follows_request_budget(self):
        sp, _ = make((("a", "lmanime"),), budget=6)
        sp.source_start("a")
        sp.feed("    'JD': 90 posts; fetching 80 episode pages ...")
        s = sp.sources[0]
        done, total = sp._source_weights(s)
        # pages weight uses the capped count (budget 6 -> 5 pages), not 80
        self.assertEqual(total, P.W_SERIES + P.W_PAGES_BASE + P.W_PAGE * 5 + P.W_PROBE_BASE + P.W_PROBE * 5)


class Estimates(unittest.TestCase):
    def test_unknown_n_estimated_then_corrected(self):
        sp, _ = make()
        sp.source_start("jd-lm")
        _d, t_est = sp.weights()
        sp.feed("[lmanime-series] 'Jade Dynasty': 90 posts, 1 request(s)")
        sp.feed("    'Jade Dynasty': 90 posts; fetching 4 episode pages ...")
        _d, t_real = sp.weights()
        self.assertLess(t_real, t_est)                     # DEFAULT_N (12) -> real 4: total corrected
        self.assertEqual(sp.sources[0].pages_n, 4)

    def test_next_source_estimate_uses_previous_page_count(self):
        sp, _ = make()
        sp.source_start("jd-lm")
        sp.feed("    'x': 9 posts; fetching 4 episode pages ...")
        sp.source_start("jd-ak")
        self.assertEqual(sp._est_n(), 4)

    def test_estimate_capped_by_budget(self):
        sp, _ = make(budget=5)
        self.assertEqual(sp._est_n(), 4)

    def test_never_decreases_when_total_grows(self):
        sp, clk = make()
        seen = [sp.percent]
        sp.feed("[vpn-check] OK: traffic leaves through the VPN.")
        sp.source_start("jd-lm")
        for line in ["[lmanime-series] 'JD': 9 posts, 1 request(s)",
                     "    'JD': 9 posts; fetching 2 episode pages ...",
                     "[lmanime-pages] 1/2 ep-1: ['ok.ru:en']", "[lmanime-pages] 2/2 ep-2: ['ok.ru:en']",
                     "    probing mirrors (ok.ru) for 30 episode(s) ...",       # N grows a lot: total grows
                     "[probe] 1/30 a: ['ok.ru'] -> ok.ru", "[probe] 2/30 b: ['ok.ru'] -> ok.ru"]:
            sp.feed(line)
            clk.tick(5)
            seen.append(sp.snapshot()["percent"])
        self.assertEqual(seen, sorted(seen))
        self.assertLess(seen[-1], 100)

    def test_never_decreases_when_a_source_stops(self):
        sp, _ = make()
        sp.feed("[vpn-check] OK: x")
        sp.source_start("jd-lm")
        sp.feed("    'x': 9 posts; fetching 4 episode pages ...")
        sp.feed("[lmanime-pages] 3/4 e: []")
        before = sp.percent
        sp.feed("[lmanime-pages] SOURCE STOPPED for this run: blocked")
        self.assertGreaterEqual(sp.snapshot()["percent"], before)

    def test_hundred_percent_only_at_finish(self):
        sp, _ = make()
        sp.feed("[vpn-check] OK: x")
        for n, k in (("jd-lm", "lmanime"), ("jd-ak", "animekill")):
            sp.source_start(n)
            sp.feed(f"[{k}-series] 'x': 3 posts, 1 request(s)")
            sp.feed("    'x': 3 posts; fetching 1 episode pages ...")
            sp.feed(f"[{k}-pages] 1/1 e: ['ok.ru:en']")
            sp.feed("    probing mirrors (ok.ru) for 1 episode(s) ...")
            sp.feed("[probe] 1/1 a: ['ok.ru'] -> ok.ru")
        self.assertLess(sp.snapshot()["percent"], 100)
        sp.finish()
        snap = sp.snapshot()
        self.assertEqual(snap["percent"], 100)
        self.assertFalse(snap["active"])
        self.assertTrue(all(st == P.DONE for st in status(sp).values()))

    def test_zero_pages_skips_pages_and_probes(self):
        sp, _ = make((("a", "lmanime"),))
        sp.source_start("a")
        sp.feed("    'x': 9 posts; fetching 0 episode pages ...")
        done, total = sp._source_weights(sp.sources[0])
        self.assertEqual(total, P.W_SERIES)


class Parsing(unittest.TestCase):
    def test_every_worker_format(self):
        sp, _ = make((("a", "animekill"),))
        sp.source_start("a")
        cases = [
            ("[animekill-series] 'Soul Land': 12 posts, 1 request(s)", "series page read"),
            ("[animekill-pages] 2/4 jade-dynasty-episode-69: ['dailymotion:en', 'ok.ru:en', 'rumble:all']",
             "episode pages 2/4"),
            ("[probe] 5/12 jade-dynasty-episode-69: ['ok.ru'] -> ok.ru", "probing mirrors 5/12"),
            ("[probe] 7/9 abc123: 1080", "probing mirrors 7/9"),
            ("    probing mirrors (ok.ru, dailymotion) for 12 episode(s) ...", "probing mirrors 0/12"),
        ]
        for line, stage in cases:
            self.assertTrue(sp.feed(line), line)
            self.assertEqual(sp.sources[0].stage, stage)
        self.assertEqual(sp.snapshot()["stage"], "animekill: probing mirrors 0/12")

    def test_stage_text_matches_the_documented_examples(self):
        sp, _ = make()
        sp.source_start("jd-lm")
        sp.feed("[lmanime-pages] 2/4 jade-dynasty-episode-69: ['dailymotion:en']")
        self.assertEqual(sp.snapshot()["stage"], "lmanime: episode pages 2/4")

    def test_source_stopped_worker_and_run_lines(self):
        for line in ("[lmanime-series] SOURCE STOPPED for this run: cloudflare",
                     "[lmanime-pages] SOURCE STOPPED for this run: blocked 403",
                     "    SOURCE STOPPED for this run (lmanime): blocked"):
            sp, _ = make()
            sp.source_start("jd-lm")
            sp.feed(line)
            self.assertEqual(status(sp)["lmanime"], P.STOPPED, line)
            sp.source_start("jd-ak")
            self.assertEqual(status(sp)["lmanime"], P.STOPPED)
            self.assertEqual(status(sp)["animekill"], P.RUNNING)

    def test_budget_cut_marks_source(self):
        sp, _ = make()
        sp.source_start("jd-lm")
        sp.feed("    lmanime: 12 episode pages not fetched: request budget (40)")
        self.assertEqual(status(sp)["lmanime"], P.BUDGET)
        sp.source_start("jd-ak")
        self.assertEqual(status(sp)["lmanime"], P.BUDGET)       # stays, not overwritten by "done"

    def test_failed_source_is_error(self):
        sp, _ = make()
        sp.source_start("jd-lm")
        sp.source_failed()
        self.assertEqual(status(sp)["lmanime"], P.ERROR)

    def test_unknown_and_garbage_lines_ignored(self):
        sp, _ = make()
        sp.source_start("jd-lm")
        for line in ("", "   ", "hello", "[download] 12.5% of 100MiB", "[lmanime-pages] x/y", "[probe] 1/",
                     "[fetch] 123 bytes", "\x00\xff", None):
            try:
                sp.feed(line)
            except Exception as exc:     # noqa: BLE001
                self.fail(f"feed({line!r}) raised {exc!r}")
        self.assertEqual(sp.snapshot()["stage"], "lmanime: reading series page")

    def test_lines_before_begin_or_after_finish_are_safe(self):
        sp = P.ScanProgress()
        self.assertFalse(sp.feed("[probe] 1/2 a: x"))
        sp.begin([("a", "lmanime")])
        sp.finish()
        sp.feed("[probe] 1/2 a: x")
        self.assertEqual(sp.snapshot()["percent"], 100)

    def test_youtube_flow(self):
        sp, _ = make((("yt", "youtube"),))
        sp.feed("[vpn-check] OK: x")
        sp.source_start("yt")
        self.assertEqual(sp.snapshot()["stage"], "youtube: reading playlist")
        sp.feed("    40 entries; probing formats of 6 candidate videos ...")
        sp.feed("[probe] 3/6 vid: 1080")
        self.assertEqual(sp.sources[0].stage, "probing mirrors 3/6")
        self.assertGreater(sp.percent, 0)


class Eta(unittest.TestCase):
    def test_eta_text(self):
        self.assertEqual(P.eta_text(None), "estimating...")
        self.assertEqual(P.eta_text(5), "less than a minute left")
        self.assertEqual(P.eta_text(59), "less than a minute left")
        self.assertEqual(P.eta_text(120), "about 2 min left")
        self.assertEqual(P.eta_text(61), "about 2 min left")
        self.assertEqual(P.eta_text(600), "about 10 min left")

    def test_estimating_until_enough_work(self):
        sp, clk = make()
        clk.tick(30)
        sp.feed("[vpn-check] OK: x")          # only the VPN (small share of the total) is done
        self.assertIn("estimating...", sp.snapshot()["text"])

    def test_eta_appears_and_falls(self):
        sp, clk = make((("a", "lmanime"),))
        sp.feed("[vpn-check] OK: x")
        sp.source_start("a")
        sp.feed("    'x': 9 posts; fetching 10 episode pages ...")
        for i in range(1, 6):
            clk.tick(3)
            sp.feed(f"[lmanime-pages] {i}/10 e: []")
        t1 = sp.snapshot()["text"]
        self.assertRegex(t1, r"^Scanning - \d+% - (about \d+ min|less than a minute) left$")
        e1 = sp.eta_seconds()
        clk.tick(4)
        self.assertLess(sp.eta_seconds(), e1)                 # ages between lines

    def test_text_format(self):
        sp, clk = make((("a", "lmanime"),))
        sp.feed("[vpn-check] OK: x")
        sp.source_start("a")
        sp.feed("    'x': 9 posts; fetching 20 episode pages ...")
        for i in range(1, 8):
            clk.tick(20)
            sp.feed(f"[lmanime-pages] {i}/20 e: []")
        self.assertRegex(sp.snapshot()["text"], r"^Scanning - \d+% - about \d+ min left$")


class EngineHooks(unittest.TestCase):
    def test_progress_never_breaks_the_engine(self):
        from gui.engine import Engine
        e = Engine.__new__(Engine)
        e.progress = P.ScanProgress()
        e.on_progress = lambda snap: 1 / 0               # a failing consumer must not propagate
        e._progress("[probe] 1/2 a: x")
        e._progress(call="nope")                          # unknown call name
        e.on_progress = None
        e._progress(None)

    def test_snapshots_reach_the_callback(self):
        from gui.engine import Engine
        e = Engine.__new__(Engine)
        e.progress, got = P.ScanProgress(), []
        e.on_progress = got.append
        e._progress(call="begin", args=([("a", "lmanime")], 40))
        e._progress("[vpn-check] OK: x")
        self.assertEqual([s["active"] for s in got], [True, True])
        self.assertGreater(got[-1]["percent"], got[0]["percent"])


if __name__ == "__main__":
    unittest.main()
