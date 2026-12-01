"""v7.20: parallel downloads (max_parallel_downloads). Fakes only: no docker, no network, no real worker, never the
the user's live settings.ini / history.json / .env. The engine's `_stream` (the one place a docker process starts) is
replaced by FakeStream, so the real `_worker` (unique --name, compose command, cancel flags), `download_one` (locks,
unique job/result files, history) and the real History run. The queue scheduler (QueueThread) is in
tests/qt/test_gui_v720.py."""
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import run  # noqa: E402
from donghua import dlprogress as D  # noqa: E402
from donghua import planner, settings as settings_mod  # noqa: E402
from donghua.history import History  # noqa: E402
from gui import engine as eng_mod  # noqa: E402
from gui import model as m  # noqa: E402
from gui.dlqueue import FAILED, OK, SKIPPED, QueueProgress  # noqa: E402
from tests.test_v72 import write  # noqa: E402
from tests.test_v73 import GENERAL, RUN_GLOBALS  # noqa: E402

MB = 1024 * 1024
WAIT = 15            # seconds: generous upper bound for every wait (a test only waits that long when it fails)


def entry(eid, source="animexin", mirror="ok.ru"):
    return planner.Entry(eid, f"Ep {eid}", 1300.0, source=source, mirror=mirror, has_1080=True, max_height=1080,
                         subs="soft-en", mirror_url=f"https://host.example/{eid}", post_url="https://animexin.dev/ep/")


def target(n):
    return f"Show/Season 01/Show - S01E{n:02d}"


# ---------------------------------------------------------------- setting: parse, clamp, one-line writer
class Setting(unittest.TestCase):
    def setUp(self):
        saved = {k: getattr(run, k, None) for k in RUN_GLOBALS}     # Engine() re-points run.py's globals
        self.addCleanup(lambda: [setattr(run, k, v) for k, v in saved.items()])
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.p = os.path.join(self.d, "settings.ini")

    def test_parse_and_clamp(self):
        for raw, want in ((0, 1), (1, 1), (3, 3), (5, 5), (9, 5), (-2, 1), ("0", 1), (" 4 ", 4), ("9", 5), ("-2", 1),
                          ("", 2), (None, 2)):
            self.assertEqual(settings_mod.parse_parallel_downloads(raw), want, raw)

    def test_bad_text_is_default_with_one_log_line(self):
        said = []
        self.assertEqual(settings_mod.parse_parallel_downloads("abc", said.append), 2)
        self.assertEqual(settings_mod.parse_parallel_downloads("2.5", said.append), 2)
        self.assertEqual(len(said), 2)
        self.assertIn("max_parallel_downloads", said[0])
        quiet = []
        settings_mod.parse_parallel_downloads("3", quiet.append)
        settings_mod.parse_parallel_downloads("", quiet.append)
        self.assertEqual(quiet, [])

    def test_load_reads_the_general_key(self):
        for text, want in ((GENERAL, 2), (GENERAL + "max_parallel_downloads = 4\n", 4),
                           (GENERAL + "max_parallel_downloads = 0\n", 1), (GENERAL + "max_parallel_downloads = 99\n", 5),
                           (GENERAL + "max_parallel_downloads = abc\n", 2)):
            write(self.d, "settings.ini", text)
            cfg = settings_mod.load(self.p, os.path.join(self.d, "none.ini"))
            self.assertEqual(cfg.max_parallel_downloads, want, text)

    def test_writer_inserts_after_max_parallel_sources_and_keeps_every_other_byte(self):
        text = ("; my comment\r\n[general]\r\nstaging_dir = staging\r\nmax_parallel_sources = 4\r\n"
                "download_subtitles = true\r\n\r\n[other]\r\nx = 1\r\n")
        with open(self.p, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        self.assertEqual(settings_mod.save_parallel_downloads(self.p, 3), 3)
        with open(self.p, encoding="utf-8", newline="") as f:
            after = f.read()
        # v7.21: the key lives in [network]; the missing section is appended (no [source:...] section to go before)
        self.assertEqual(after, text + "\r\n[network]\r\nmax_parallel_downloads = 3 " + settings_mod.PARALLEL_COMMENT + "\r\n")
        self.assertEqual(settings_mod.load(self.p, os.path.join(self.d, "none.ini")).max_parallel_downloads, 3)
        self.assertFalse(os.path.exists(self.p + ".tmp"))

    def test_writer_replaces_in_place_and_clamps(self):
        text = GENERAL + "max_parallel_downloads = 2\nfoo = bar\n"
        write(self.d, "settings.ini", text)
        self.assertEqual(settings_mod.save_parallel_downloads(self.p, 9), 5)
        with open(self.p, encoding="utf-8") as f:                  # universal newlines: the helper writes text mode
            self.assertEqual(f.read(), GENERAL + "max_parallel_downloads = 5\nfoo = bar\n")
        with self.assertRaises(ValueError):
            settings_mod.save_parallel_downloads(self.p, "abc")

    def test_subs_writer_unchanged_by_the_shared_helper(self):
        write(self.d, "settings.ini", GENERAL + "download_subtitles = true\n")
        settings_mod.save_subs_preference(self.p, "soft-only")
        with open(self.p, encoding="utf-8") as f:
            self.assertEqual(f.read(), GENERAL + "download_subtitles = true\n\n[subtitles]\nsubs_preference = soft-only "
                             + settings_mod.SUBS_COMMENT + "\n")

    def test_engine_saves_and_updates_cfg(self):
        write(self.d, "settings.ini", GENERAL)
        eng = eng_mod.Engine(self.d)
        eng.cfg = SimpleNamespace(max_parallel_downloads=2)
        self.assertEqual(eng.parallel_downloads(), 2)
        self.assertEqual(eng.save_parallel_downloads(4), 4)
        self.assertEqual(eng.parallel_downloads(), 4)
        self.assertEqual(settings_mod.load(self.p, os.path.join(self.d, "none.ini")).max_parallel_downloads, 4)


# ---------------------------------------------------------------- history
class HistoryThreads(unittest.TestCase):
    def test_concurrent_records_all_land(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        path = os.path.join(d, "cache", "history.json")
        hist = History(path)
        go = threading.Barrier(8)

        def one(k):
            go.wait(WAIT)
            for j in range(5):
                hist.record("Show", 1, k * 10 + j, f"id-{k}-{j}", f"/staging/x{k}{j}.mkv", "now")
        threads = [threading.Thread(target=one, args=(k,)) for k in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(WAIT)
        self.assertFalse(any(t.is_alive() for t in threads))
        with open(path, encoding="utf-8") as f:                    # valid JSON, every entry on disk
            data = json.load(f)
        self.assertEqual(len(data["episodes"]), 40)
        self.assertEqual(len(data["videos"]), 40)
        self.assertEqual(len(History(path).data["episodes"]), 40)
        self.assertEqual([x for x in os.listdir(os.path.dirname(path)) if x.endswith(".tmp")], [])


# ---------------------------------------------------------------- queue progress with several active rows
class ProgressMany(unittest.TestCase):
    def setUp(self):
        self.q = QueueProgress(clock=lambda: 0.0)
        self.q.begin([("S01E01", "animexin / ok.ru"), ("S01E02", "lmanime / ok.ru"), ("S01E03", "animexin / ok.ru")])

    def test_lines_go_to_their_own_row(self):
        q = self.q
        q.start(0)
        q.start(1)
        self.assertEqual(q.running(), [0, 1])
        self.assertTrue(q.feed(D.format_line("a", 10 * MB, 100 * MB, 1_000_000), 0))
        self.assertTrue(q.feed(D.format_line("b", 80 * MB, 100 * MB, 2_000_000), 1))
        self.assertEqual((q.eps[0].downloaded, q.eps[1].downloaded), (10 * MB, 80 * MB))
        self.assertEqual((q.eps[0].speed, q.eps[1].speed), (1_000_000, 2_000_000))
        self.assertEqual(q.speed, 3_000_000)                      # overall speed = the rows added up
        done, total = q.work()
        self.assertEqual(done, 90 * MB)                           # overall = sum of the rows' bytes
        self.assertAlmostEqual(total, 2 * 100 * MB * 1.03 + 100 * MB * 1.03)   # row 3 estimated as the known average
        line = q.current_line()
        self.assertIn("S01E01 10%", line)
        self.assertIn("S01E02 80%", line)
        self.assertIn("3.0 MB/s", line)
        self.assertTrue(q.text().startswith("Downloading 2/3 - "))
        self.assertFalse(q.feed(D.format_line("c", MB, MB, None), 2))      # row 3 is not running: ignored

    def test_ending_one_row_keeps_the_other_running(self):
        q = self.q
        q.start(0)
        q.start(1)
        q.feed(D.format_line("a", 10 * MB, 100 * MB, 1_000_000), 0)
        q.feed(D.format_line("b", 80 * MB, 100 * MB, 2_000_000), 1)
        q.end(0, OK)
        self.assertEqual(q.running(), [1])
        self.assertEqual(q.speed, 2_000_000)
        self.assertTrue(q.current_line().startswith("S01E02 - lmanime / ok.ru - 80%"))
        q.end(1, FAILED)
        q.end(2, SKIPPED)
        q.finish()
        self.assertEqual(q.counts(), {OK: 1, FAILED: 1, SKIPPED: 1})
        self.assertEqual(q.percent, 100)

    def test_serial_feed_without_index_follows_the_last_started(self):
        q = self.q
        q.start(0)
        self.assertTrue(q.feed(D.format_line("a", 30 * MB, 100 * MB, 4_200_000)))
        self.assertEqual(q.eps[0].downloaded, 30 * MB)
        self.assertEqual(q.eps[1].state, "pending")
        self.assertTrue(q.current_line().startswith("S01E01 - animexin / ok.ru - 30% - 4.2 MB/s"))


# ---------------------------------------------------------------- engine: parallel download_one with a fake docker
class FakeStream:
    """Stands in for Engine._stream: reads the job file the engine wrote, optionally runs `behavior(job, line_cb, stop)`
    (stop = set by terminate(), like a killed compose client), writes the result file, records everything."""

    def __init__(self, eng, behavior=None):
        self.eng, self.behavior = eng, behavior
        self.lock = threading.Lock()
        self.running = self.max_running = 0
        self.jobs, self.names, self.files, self.cmds = [], [], [], []
        self.begun = threading.Semaphore(0)

    def __call__(self, cmd, line_cb, name="", cancel=None):
        args = cmd[cmd.index("downloader") + 1:]
        work = self.eng.run.WORK
        jobs_file, res_file = (os.path.join(work, os.path.basename(a)) for a in args[1:3])
        with open(jobs_file, encoding="utf-8") as f:
            job = json.load(f)[0]
        proc, stop = mock.Mock(), threading.Event()
        proc.terminate.side_effect = stop.set
        with self.eng._proc_lock:
            self.eng._procs[proc] = name
        if cancel is not None and cancel.is_set():                 # same check as the real _stream
            proc.terminate()
        with self.lock:
            self.jobs.append(job)
            self.names.append(name)
            self.files.append(tuple(args[1:3]))
            self.cmds.append(cmd)
            self.running += 1
            self.max_running = max(self.max_running, self.running)
        self.begun.release()
        try:
            verdict = self.behavior(job, line_cb, stop) if self.behavior else None
        finally:
            with self.lock:
                self.running -= 1
            with self.eng._proc_lock:
                self.eng._procs.pop(proc, None)
        if stop.is_set():
            return 143
        ok = verdict != "fail"
        res = {"id": job["id"], "ok": ok, "error": "" if ok else "boom", "path": "", "subs": "", "size": ""}
        if ok:
            res.update(path=f"{job['dest_dir']}/{job['base']}.mkv", size="1920x1080", subs="soft-en")
        with open(res_file, "w", encoding="utf-8") as f:
            json.dump([res], f)
        return 0


class ParallelEngine(unittest.TestCase):
    def setUp(self):
        self.saved = {k: getattr(run, k, None) for k in RUN_GLOBALS}
        self.addCleanup(lambda: [setattr(run, k, v) for k, v in self.saved.items()])
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)

    def engine(self, rows, behavior=None):
        """rows: [(episode id, episode number)] -> Engine with those rows as row ids 0..n-1, FakeStream, real History."""
        eng = eng_mod.Engine(self.d)
        os.makedirs(os.path.join(self.d, "cache", "work"), exist_ok=True)
        eng.cfg = SimpleNamespace(subs_preference="any", subtitles=True, height=1080, allow_fallback=False,
                                  min_1080_rule="height", max_parallel_downloads=3)
        eng.staging = os.path.join(self.d, "staging")
        self.hist_path = os.path.join(self.d, "cache", "history.json")
        eng.hist = History(self.hist_path)
        eng.jobs = {i: (planner.Row(entry(eid), "new", 1, ep, target=target(ep)), None, "Show")
                    for i, (eid, ep) in enumerate(rows)}
        self.fake = FakeStream(eng, behavior)
        eng._stream = self.fake
        return eng

    def start(self, eng, rids, results=None, pcts=None, lines=None):
        """One thread per row id -> (threads, results dict rid -> (state, detail))."""
        results = {} if results is None else results
        pcts = {} if pcts is None else pcts
        lines = {} if lines is None else lines

        def one(rid):
            pcts[rid], lines[rid] = [], []
            results[rid] = eng.download_one(rid, pcts[rid].append, lines[rid].append)
        threads = [threading.Thread(target=one, args=(rid,)) for rid in rids]
        for t in threads:
            t.start()
        return threads, results

    def join(self, threads):
        for t in threads:
            t.join(WAIT)
        self.assertFalse(any(t.is_alive() for t in threads), "a download thread hung")

    def leftovers(self, eng):
        return [f for f in os.listdir(eng.run.WORK) if f.startswith(("jobs", "results"))]

    # ---- unique containers and files, goes through compose
    def test_concurrent_downloads_get_unique_names_and_files(self):
        gate = threading.Barrier(3)

        def behavior(job, cb, stop):
            gate.wait(WAIT)                                       # all 3 are inside at once
        eng = self.engine([("a", 1), ("b", 2), ("c", 3)], behavior)
        threads, res = self.start(eng, [0, 1, 2])
        self.join(threads)
        self.assertEqual(self.fake.max_running, 3)
        self.assertEqual({r[0] for r in res.values()}, {m.STAGED})
        self.assertEqual(len(set(self.fake.names)), 3)
        self.assertTrue(all(n.startswith("donghua-w") for n in self.fake.names))
        self.assertEqual(len({f[0] for f in self.fake.files}), 3)  # own job file each
        self.assertEqual(len({f[1] for f in self.fake.files}), 3)  # own result file each
        for jobs_arg, res_arg in self.fake.files:
            self.assertRegex(jobs_arg, r"^/work/jobs-\d+\.json$")
            self.assertRegex(res_arg, r"^/work/results-\d+\.json$")
        for cmd, name in zip(self.fake.cmds, self.fake.names):    # still `compose run --rm --no-deps ... downloader download`
            self.assertEqual(cmd[:len(eng.run.COMPOSE)], eng.run.COMPOSE)
            tail = cmd[len(eng.run.COMPOSE):]
            self.assertEqual(tail[:3], ["run", "--rm", "--no-deps"])
            self.assertEqual(tail[tail.index("--name") + 1], name)
            self.assertEqual(tail[tail.index("downloader") + 1], "download")
        self.assertEqual(self.leftovers(eng), [])                 # removed after reading
        self.assertEqual(len(History(self.hist_path).data["episodes"]), 3)   # every concurrent finish landed

    def test_each_download_gets_its_own_targets(self):
        eng = self.engine([("a", 1), ("b", 2)])
        threads, _ = self.start(eng, [0, 1])
        self.join(threads)
        dests = sorted(f"{j['dest_dir']}/{j['base']}" for j in self.fake.jobs)
        self.assertEqual(dests, ["/staging/Show/Season 01/Show - S01E01", "/staging/Show/Season 01/Show - S01E02"])

    # ---- progress lines stay with their download
    def test_progress_lines_are_not_mixed(self):
        both_in = threading.Barrier(2)
        line = "[download]  {}% of ~ 50.00MiB at 1.00MiB/s"

        def behavior(job, cb, stop):
            first = job["id"] == "a"
            cb(line.format("10.0" if first else "90.0"))
            both_in.wait(WAIT)                                    # both workers have emitted before either goes on
            cb(f"note-{job['id']}")
        eng = self.engine([("a", 1), ("b", 2)], behavior)
        pcts, lines = {}, {}
        threads, res = self.start(eng, [0, 1], pcts=pcts, lines=lines)
        self.join(threads)
        self.assertEqual(res[0][0], m.STAGED)
        self.assertEqual(res[1][0], m.STAGED)
        self.assertEqual(self.fake.max_running, 2)
        self.assertIsNone(eng.line_hook)                          # no shared slot is used
        # lines / percents of row 0 are row 0's, of row 1 are row 1's
        self.assertEqual(pcts[0], [10.0])
        self.assertEqual(pcts[1], [90.0])
        self.assertEqual(lines[0], [line.format("10.0"), "note-a"])
        self.assertEqual(lines[1], [line.format("90.0"), "note-b"])

    # ---- the same episode / target never twice at once
    def test_same_episode_id_never_concurrent_and_second_is_skipped(self):
        def behavior(job, cb, stop):
            stop.wait(0.3)                                        # long enough to overlap if it were allowed
        eng = self.engine([("same", 1), ("same", 1), ("same", 1)], behavior)
        threads, res = self.start(eng, [0, 1, 2])
        self.join(threads)
        self.assertEqual(self.fake.max_running, 1)
        self.assertEqual(len(self.fake.jobs), 1)                  # the worker ran once
        states = sorted(r[0] for r in res.values())
        self.assertEqual(states, [m.STAGED] * 3)
        self.assertEqual(sum("already downloaded" in r[1] for r in res.values()), 2)
        self.assertEqual(len(History(self.hist_path).data["episodes"]), 1)

    def test_same_target_different_ids_never_concurrent(self):
        def behavior(job, cb, stop):
            stop.wait(0.3)
        eng = self.engine([("x1", 5), ("x2", 5)], behavior)       # two rows, one staged file
        threads, res = self.start(eng, [0, 1])
        self.join(threads)
        self.assertEqual(self.fake.max_running, 1)
        self.assertEqual(len(self.fake.jobs), 1)
        self.assertEqual(sum("already downloaded" in r[1] for r in res.values()), 1)

    def test_second_copy_retries_when_the_first_failed(self):
        def behavior(job, cb, stop):
            stop.wait(0.2)
            return "fail" if len(self.fake.jobs) == 1 else None   # the first run fails, the retry succeeds
        eng = self.engine([("same", 1), ("same", 1)], behavior)
        threads, res = self.start(eng, [0, 1])
        self.join(threads)
        self.assertEqual(self.fake.max_running, 1)
        self.assertEqual(len(self.fake.jobs), 2)
        self.assertEqual(sorted(r[0] for r in res.values()), [m.ERROR, m.STAGED])

    def test_different_episodes_do_run_together(self):
        gate = threading.Barrier(2)
        eng = self.engine([("a", 1), ("b", 2)], lambda job, cb, stop: gate.wait(WAIT))
        threads, res = self.start(eng, [0, 1])
        self.join(threads)
        self.assertEqual(self.fake.max_running, 2)
        self.assertEqual({r[0] for r in res.values()}, {m.STAGED})

    # ---- cancel
    def test_cancel_stops_every_running_download(self):
        eng = self.engine([("a", 1), ("b", 2), ("c", 3)], lambda job, cb, stop: stop.wait(WAIT))
        eng._rm_containers = mock.Mock()
        threads, res = self.start(eng, [0, 1, 2])
        for _ in range(3):
            self.assertTrue(self.fake.begun.acquire(timeout=WAIT))
        eng.cancel_downloads()
        self.join(threads)
        self.assertEqual({r[0] for r in res.values()}, {m.CANCELLED})
        self.assertEqual(History(self.hist_path).data["episodes"], {})        # nothing recorded
        self.assertFalse(os.path.exists(self.hist_path))
        eng._rm_containers.assert_called_once()
        removed = eng._rm_containers.call_args[0][0]
        self.assertEqual(sorted(removed), sorted(self.fake.names))              # every unique container name
        self.assertEqual(len(set(removed)), 3)
        self.assertFalse(eng._cancel.is_set())                    # the scan flag is not touched
        self.assertEqual(self.leftovers(eng), [])
        # no new worker starts once cancelled
        self.assertEqual(eng.download_one(0, lambda p: None)[0], m.CANCELLED)
        self.assertEqual(len(self.fake.jobs), 3)
        eng.begin_downloads()                                     # the next queue starts clean
        self.assertFalse(eng._dl_cancel.is_set())

    def test_download_cancelled_between_flag_check_and_start_is_stopped(self):
        eng = self.engine([("a", 1)])
        orig = eng._stream

        def late_cancel(cmd, line_cb, name="", cancel=None):
            eng._dl_cancel.set()                                  # cancel lands after _worker checked the flag
            return orig(cmd, line_cb, name, cancel)
        eng._stream = late_cancel
        self.assertEqual(eng.download_one(0, lambda p: None)[0], m.CANCELLED)
        self.assertEqual(History(self.hist_path).data["episodes"], {})

    def test_real_stream_terminates_a_process_started_after_cancel(self):
        eng = self.engine([("a", 1)])
        del eng._stream                                           # back to the real Engine._stream
        eng._rm_containers = mock.Mock()
        proc = mock.Mock()
        proc.stdout.read1.return_value = b""
        proc.wait.return_value = 143
        cancel = threading.Event()
        cancel.set()
        with mock.patch.object(eng_mod.subprocess, "Popen", return_value=proc):
            rc = eng._stream(["docker", "compose"], lambda ln: None, "donghua-w1-9", cancel)
        self.assertEqual(rc, 143)
        proc.terminate.assert_called_once()
        eng._rm_containers.assert_called_once_with(["donghua-w1-9"])
        self.assertEqual(eng._procs, {})

    def test_scan_cancel_leaves_downloads_alone_and_the_reverse(self):
        eng = self.engine([("a", 1)])
        eng._rm_containers = mock.Mock()
        dl, scan = mock.Mock(), mock.Mock()
        eng._procs[dl], eng._procs[scan] = "donghua-w1-1", "donghua-w1-2"
        eng._dl_names.add("donghua-w1-1")
        eng.cancel_scan()
        scan.terminate.assert_called_once()
        dl.terminate.assert_not_called()
        eng._rm_containers.assert_called_once_with(["donghua-w1-2"])
        self.assertFalse(eng._dl_cancel.is_set())
        eng._rm_containers.reset_mock()
        scan.terminate.reset_mock()
        eng.cancel_downloads()
        dl.terminate.assert_called_once()
        scan.terminate.assert_not_called()
        eng._rm_containers.assert_called_once_with(["donghua-w1-1"])

    def test_cancel_while_waiting_for_a_duplicate(self):
        started = threading.Event()

        def behavior(job, cb, stop):
            started.set()
            stop.wait(WAIT)
        eng = self.engine([("same", 1), ("same", 1)], behavior)
        eng._rm_containers = mock.Mock()
        results = {}
        t0, _ = self.start(eng, [0], results)
        self.assertTrue(started.wait(WAIT))
        t1, _ = self.start(eng, [1], results)                     # waits for row 0's lock
        eng.cancel_downloads()
        self.join(t0 + t1)
        self.assertEqual({r[0] for r in results.values()}, {m.CANCELLED})
        self.assertEqual(len(self.fake.jobs), 1)


if __name__ == "__main__":
    unittest.main()
