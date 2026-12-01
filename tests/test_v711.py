"""v7.11 unit tests: [dlprogress] parser / old yt-dlp lines / worker-side tracker and throttle / queue progress model
(sizes known and unknown, correction, never decreasing, failed + skipped, cancel, 100 % at the end, ETA text, post-step
weight). No network, no docker."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from donghua import dlprogress as D
from gui import dlqueue as Q

MB = 1024 * 1024


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def line(done, total=None, speed=None, phase="download", id_="e1"):
    return D.format_line(id_, done, total, speed, phase)


def queue(n=4, clock=None):
    q = Q.QueueProgress(clock=clock or Clock())
    q.begin([(f"S01E0{i + 1}", "animexin / ok.ru") for i in range(n)])
    return q


class ParserTests(unittest.TestCase):
    def test_roundtrip(self):
        d = D.parse_line(line(1000, 5000, 250, "post"))
        self.assertEqual((d["id"], d["downloaded"], d["total"], d["speed"], d["phase"]), ("e1", 1000, 5000, 250, "post"))

    def test_null_total_and_speed(self):
        d = D.parse_line(line(10))
        self.assertIsNone(d["total"])
        self.assertIsNone(d["speed"])

    def test_garbage_is_ignored(self):
        for bad in ("", None, "[dlprogress]", "[dlprogress] {", "[dlprogress] []", "[dlprogress] {\"downloaded\": \"x\"}",
                    "[dlprogress] {\"downloaded\": -5}", "[dlprogress] {\"downloaded\": true}", "hello",
                    "[download] 5.0% of 10MiB"):
            self.assertIsNone(D.parse_line(bad), bad)

    def test_is_line(self):
        self.assertTrue(D.is_line(line(1)))
        self.assertFalse(D.is_line("[download] 1.0%"))

    def test_old_ytdlp_line(self):
        d = D.parse_ytdlp_line("[download]  63.0% of ~ 123.40MiB at 4.20MiB/s ETA 00:12 (frag 3/9)")
        self.assertAlmostEqual(d["pct"], 63.0)
        self.assertAlmostEqual(d["total"], 123.4 * MB)
        self.assertAlmostEqual(d["speed"], 4.2 * MB)

    def test_old_ytdlp_line_minimal_and_ansi(self):
        d = D.parse_ytdlp_line("\x1b[0;94m[download]\x1b[0m  12.5% of 1.00GiB")
        self.assertEqual(d["pct"], 12.5)
        self.assertAlmostEqual(d["total"], 1024 * MB)
        d = D.parse_ytdlp_line("[download]  12.5%")
        self.assertEqual((d["pct"], d["total"], d["speed"]), (12.5, None, None))
        self.assertIsNone(D.parse_ytdlp_line("[download] Destination: x.mp4"))
        self.assertIsNone(D.parse_ytdlp_line("[download] 140.0% of 1MiB"))


class TrackerTests(unittest.TestCase):
    def tracker(self, **kw):
        self.out, self.clock = [], Clock()
        return D.Tracker("e1", self.out.append, clock=self.clock, **kw)

    def test_throttled_to_two_per_second(self):
        t = self.tracker()
        for i in range(100):                       # 100 callbacks in 1 s (10 ms apart)
            self.clock.t = i * 0.01
            t.hook({"status": "downloading", "filename": "v.mp4", "downloaded_bytes": i * 1000,
                    "total_bytes": 200000, "speed": 5e6})
        self.assertLessEqual(len(self.out), 3)
        self.assertGreaterEqual(len(self.out), 2)

    def test_finished_and_post_are_never_dropped(self):
        t = self.tracker()
        t.hook({"status": "downloading", "filename": "v", "downloaded_bytes": 10, "total_bytes": 100})
        t.hook({"status": "finished", "filename": "v", "downloaded_bytes": 100})
        t.post()
        self.assertEqual(len(self.out), 3)
        self.assertEqual(D.parse_line(self.out[-1])["phase"], "post")
        self.assertEqual(D.parse_line(self.out[-2])["downloaded"], 100)

    def test_video_plus_audio_parts_are_added_up(self):
        t = self.tracker()
        self.clock.t = 1
        t.hook({"status": "finished", "filename": "v.f1", "downloaded_bytes": 800, "total_bytes": 800})
        self.clock.t = 2
        t.hook({"status": "downloading", "filename": "a.f2", "downloaded_bytes": 50, "total_bytes_estimate": 200})
        d = D.parse_line(self.out[-1])
        self.assertEqual((d["downloaded"], d["total"]), (850, 1000))

    def test_expected_total_from_requested_formats(self):
        t = self.tracker()
        fm = [{"filesize": 700}, {"filesize_approx": 300}]
        t.hook({"status": "downloading", "filename": "v", "downloaded_bytes": 10, "total_bytes": 700,
                "info_dict": {"requested_formats": fm}})
        self.assertEqual(D.parse_line(self.out[-1])["total"], 1000)

    def test_bad_input_never_raises(self):
        t = self.tracker()
        for d in (None, 5, {}, {"status": "downloading", "downloaded_bytes": "x"}, {"status": "error"}):
            t.hook(d)

    def test_emit_failure_never_raises(self):
        t = D.Tracker("e1", lambda s: 1 / 0)
        t.hook({"status": "finished", "filename": "v", "downloaded_bytes": 5})
        t.post()


class ModelTests(unittest.TestCase):
    def feed_ep(self, q, i, total, frac=1.0, speed=None):
        q.start(i)
        q.feed(line(int(total * frac), total, speed))

    def test_known_sizes_percent(self):
        q = queue(2)
        q.start(0)
        q.feed(line(100 * MB, 400 * MB))
        q.feed(line(400 * MB, 400 * MB))
        q.end(0, Q.OK)
        q.start(1)
        q.feed(line(200 * MB, 400 * MB))
        done, total = q.work()
        w = 1 + Q.POST_WEIGHT
        self.assertAlmostEqual(done, 400 * MB * w + 200 * MB)
        self.assertAlmostEqual(total, 800 * MB * w)       # ep 2 size is the average of the known (400) = its own total

    def test_unknown_size_uses_default_then_average(self):
        q = queue(3)
        self.assertAlmostEqual(q.work()[1], 3 * Q.DEFAULT_BYTES * (1 + Q.POST_WEIGHT))   # nothing known: documented default
        q.start(0)
        q.feed(line(10 * MB, 100 * MB))
        # episodes 2 and 3 are estimated from the one known size (100 MB), not from the default
        self.assertAlmostEqual(q.work()[1], 300 * MB * (1 + Q.POST_WEIGHT))

    def test_estimate_is_corrected_when_real_size_arrives(self):
        q = queue(2)
        q.start(0)
        before = q.work()[1]
        q.feed(line(MB, 1000 * MB))                      # real size is far bigger than the default
        self.assertGreater(q.work()[1], before)

    def test_never_decreases_and_caps_at_99(self):
        q = queue(3)
        last = 0
        q.start(0)
        for done, total in ((10, 100), (50, 100), (90, 900), (100, 900), (900, 900)):   # total grows: raw falls
            q.feed(line(done * MB, total * MB))
            self.assertGreaterEqual(q.percent, last)
            last = q.percent
        q.end(0, Q.OK)
        self.assertLessEqual(q.percent, 99)
        for i in (1, 2):
            q.start(i)
            q.feed(line(100 * MB, 100 * MB))
            q.end(i, Q.OK)
            self.assertGreaterEqual(q.percent, last)
            last = q.percent
        self.assertEqual(q.percent, 99)                  # everything done, not finished yet
        q.finish()
        self.assertEqual(q.percent, 100)

    def test_failed_and_skipped_count_as_done(self):
        q = queue(4)
        q.start(0)
        q.feed(line(50 * MB, 100 * MB))
        q.end(0, Q.FAILED)                               # remaining 50 MB leave the total
        done, total = q.work()
        self.assertAlmostEqual(done, 50 * MB + 0)        # failed ep: counted as done up to what it downloaded
        q.end(1, Q.SKIPPED)
        q.end(2, Q.SKIPPED)
        q.start(3)
        q.feed(line(100 * MB, 100 * MB))
        q.end(3, Q.OK)
        done, total = q.work()
        self.assertAlmostEqual(done, total)              # the bar can reach the end
        self.assertEqual(q.counts(), {Q.OK: 1, Q.FAILED: 1, Q.SKIPPED: 2})
        q.finish()
        self.assertEqual(q.percent, 100)

    def test_post_step_weight(self):
        q = queue(1)
        q.start(0)
        q.feed(line(100 * MB, 100 * MB))
        self.assertAlmostEqual(q.work()[0], 100 * MB)                       # download done, post not yet
        q.feed(line(100 * MB, 100 * MB, phase="post"))
        self.assertIn("checking the file", q.current_line())
        self.assertAlmostEqual(q.work()[0], 100 * MB)
        q.end(0, Q.OK)
        self.assertAlmostEqual(q.work()[0], 100 * MB * (1 + Q.POST_WEIGHT))
        self.assertAlmostEqual(q.work()[0], q.work()[1])

    def test_cancel_text_then_finish(self):
        q = queue(3)
        q.start(0)
        q.feed(line(MB, 10 * MB))
        q.cancel()
        self.assertIn("Cancelling after current episode...", q.snapshot()["text"])
        q.end(0, Q.OK)
        q.end(1, Q.SKIPPED)
        q.end(2, Q.SKIPPED)
        q.finish()
        snap = q.snapshot()
        self.assertFalse(snap["active"])
        self.assertEqual(q.percent, 100)

    def test_text_and_second_line(self):
        q = queue(8)
        for i in range(2):
            q.start(i)
            q.feed(line(10 * MB, 10 * MB))
            q.end(i, Q.OK)
        q.end(2, Q.SKIPPED)
        q.start(3)
        q.feed(line(63 * MB, 100 * MB, 4.2e6))
        s = q.snapshot()
        self.assertTrue(s["text"].startswith("Downloading 4/8 - "), s["text"])
        self.assertEqual(s["stage"], "S01E04 - animexin / ok.ru - 63% - 4.2 MB/s")
        self.assertEqual(s["detail"], "done 2 | failed 0 | skipped 1")
        self.assertEqual(s["mode"], "download")
        self.assertTrue(s["active"])

    def test_eta_estimating_then_minutes_then_less_than_a_minute(self):
        clk = Clock()
        q = queue(4, clk)
        q.start(0)
        q.feed(line(MB, 100 * MB))
        self.assertIn("estimating...", q.text())         # too early, too little data
        for t in range(1, 21):                           # steady 4 MB/s for 20 s on a 4 x 100 MB queue
            clk.t = float(t)
            q.feed(line(4 * t * MB, 100 * MB))
        self.assertRegex(q.text(), r"about \d+ min left")
        q1 = Q.QueueProgress(clock=clk)                  # one 100 MB episode, 80 % done after 20 s at 4 MB/s
        clk.t = 0.0
        q1.begin([("S01E01", "x")])
        q1.start(0)
        for t in range(1, 21):
            clk.t = float(t)
            q1.feed(line(4 * t * MB, 100 * MB))
        self.assertTrue(q1.text().endswith("less than a minute left"), q1.text())
        self.assertEqual(Q.eta_text(None), "estimating...")
        self.assertEqual(Q.eta_text(12 * 60), "about 12 min left")

    def test_old_format_lines_still_drive_the_model(self):
        q = queue(2)
        q.start(0)
        self.assertTrue(q.feed("[download]  50.0% of ~ 200.00MiB at 3.00MiB/s ETA 00:10"))
        self.assertGreater(q.work()[0], 0)
        self.assertIn("50%", q.current_line())
        self.assertIn("MB/s", q.current_line())

    def test_garbage_and_foreign_lines_do_nothing(self):
        q = queue(2)
        q.start(0)
        for bad in ("", "random worker log", "[dlprogress] {not json", "[download] Destination: a.mp4", None):
            self.assertFalse(q.feed(bad))
        q.end(0, Q.OK)
        self.assertFalse(q.feed(line(5)))                # no episode running: ignored


class WorkerWiringTests(unittest.TestCase):
    def test_worker_emits_dlprogress_and_keeps_old_lines(self):
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "container", "worker.py")
        with open(path, encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("dlprogress.Tracker", src)
        self.assertIn("progress_hooks", src)
        self.assertIn("tracker.post()", src)
        self.assertIn('print(f"[download] {j[\'id\']}:', src)         # the old result line is unchanged
        self.assertIn("[download] format list incomplete", src)

    def test_json_line_is_single_line(self):
        self.assertNotIn("\n", line(1, 2, 3))
        json.loads(line(1, 2, 3)[len("[dlprogress] "):])


if __name__ == "__main__":
    unittest.main()
