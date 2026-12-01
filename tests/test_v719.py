"""v7.19: subtitle preference (Any / Prefer soft / Prefer hard / Soft only / Hard only).
Fixtures only: no network, no docker, never the user's live settings.ini / shows_discovered.ini / history.json."""
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import run  # noqa: E402
from donghua import planner, settings as settings_mod, subspref  # noqa: E402
from gui import model as m  # noqa: E402
from tests.test_v72 import JADE, write  # noqa: E402
from tests.test_v73 import GENERAL  # noqa: E402

SERIES = "Renegade Immortal"


def entry(src, ep, subs, mirror="ok.ru", **kw):
    return planner.Entry(f"{src}{ep}", f"Ep {ep}", 1300.0, source=src, mirror=mirror, has_1080=True,
                         max_height=1080, subs=subs, **kw)


def episode_items():
    """E1: animexin hardsub (try-order winner) + animekill soft-en (alternative) -> both kinds.
    E2: animexin + lmanime, both hardsub-unverified -> only hard. E3: animekill soft-en only."""
    rows = [planner.Row(entry("animexin", 1, "hardsub-unverified"), "new", 1, 1, series=SERIES),
            planner.Row(entry("animekill", 1, "soft-en"), "new", 1, 1, series=SERIES, alt=True),
            planner.Row(entry("animexin", 2, "hardsub-unverified"), "new", 1, 2, series=SERIES),
            planner.Row(entry("lmanime", 2, ""), "new", 1, 2, series=SERIES, alt=True),
            planner.Row(entry("animekill", 3, "soft-en"), "new", 1, 3, series=SERIES)]
    items = [m.make_item(i, r) for i, r in enumerate(rows)]
    m.default_picks(items)
    return items


def picks(items):
    return {key[2] if isinstance(key, tuple) else key: (items[n].source if n is not None else None)
            for key, idxs in m.group_episodes(items) for n in [m.picked(items, idxs)]}


def ep_idxs(items, ep):
    return next(idxs for key, idxs in m.group_episodes(items) if items[idxs[0]].episode == ep)


class Rules(unittest.TestCase):
    def test_kinds(self):
        self.assertTrue(subspref.hides("soft-only", "hardsub-unverified"))
        self.assertTrue(subspref.hides("soft-only", ""))           # empty / unknown counts as hard
        self.assertTrue(subspref.hides("soft-only", None))
        self.assertFalse(subspref.hides("soft-only", "soft-en"))
        self.assertTrue(subspref.hides("hard-only", "soft-en"))
        self.assertFalse(subspref.hides("hard-only", "weird"))
        for mode in ("any", "prefer-soft", "prefer-hard"):
            self.assertFalse(subspref.hides(mode, "soft-en") or subspref.hides(mode, ""))

    def test_reasons(self):
        self.assertEqual(subspref.none_reason("soft-only"), "no soft-sub mirror (Soft only)")
        self.assertEqual(subspref.none_reason("hard-only"), "no hard-sub mirror (Hard only)")


class DefaultTick(unittest.TestCase):
    def test_any_is_todays_pick(self):
        items = episode_items()
        self.assertEqual(picks(items)[1], "animexin")
        before = [(i.ticked, i.checkable, i.reason) for i in items]
        self.assertEqual(m.apply_subs_mode(items, "any"), 0)
        self.assertEqual([(i.ticked, i.checkable, i.reason) for i in items], before)

    def test_prefer_soft_ticks_animekill(self):
        items = episode_items()
        m.apply_subs_mode(items, "prefer-soft")
        p = picks(items)
        self.assertEqual(p[1], "animekill")
        self.assertEqual(p[2], "animexin")          # only hard there: existing order unchanged
        self.assertEqual(p[3], "animekill")
        self.assertTrue(all(i.checkable for i in items))   # nothing hidden

    def test_prefer_hard_ticks_animexin(self):
        items = episode_items()
        m.apply_subs_mode(items, "prefer-soft")
        m.apply_subs_mode(items, "prefer-hard")
        self.assertEqual(picks(items)[1], "animexin")
        self.assertEqual(picks(items)[3], "animekill")    # only soft there: still picked

    def test_prefer_keeps_order_within_kind(self):
        """Within the preferred kind the existing order applies (the first in try order, not an alt)."""
        rows = [planner.Row(entry("animexin", 1, "hardsub-unverified"), "new", 1, 1, series=SERIES),
                planner.Row(entry("animekill", 1, "soft-en", mirror="dailymotion"), "new", 1, 1, series=SERIES,
                            alt=True),
                planner.Row(entry("animekill", 1, "soft-en", mirror="ok.ru"), "new", 1, 1, series=SERIES, alt=True)]
        items = [m.make_item(i, r) for i, r in enumerate(rows)]
        self.assertEqual(m.default_pick(items, [0, 1, 2], mode="prefer-soft"), 1)

    def test_select_all_new_uses_mode(self):
        items = episode_items()
        m.clear_all(items)
        m.select_all_new(items, "prefer-soft")
        self.assertEqual(picks(items)[1], "animekill")
        m.clear_all(items)
        m.select_all_new(items)                          # default argument = today's behaviour
        self.assertEqual(picks(items)[1], "animexin")

    def test_manual_tick_still_works_under_prefer(self):
        items = episode_items()
        m.apply_subs_mode(items, "prefer-soft")
        m.set_tick(items, 0, True)
        self.assertEqual(picks(items)[1], "animexin")


class OnlyModes(unittest.TestCase):
    def test_soft_only_hides_animexin(self):
        items = episode_items()
        m.apply_subs_mode(items, "soft-only")
        e1 = ep_idxs(items, 1)
        self.assertEqual([items[n].source for n in e1 if not items[n].hidden], ["animekill"])
        self.assertEqual(picks(items)[1], "animekill")
        self.assertFalse(items[0].checkable or items[0].ticked)

    def test_hard_only_hides_animekill(self):
        items = episode_items()
        m.apply_subs_mode(items, "hard-only")
        e1 = ep_idxs(items, 1)
        self.assertEqual([items[n].source for n in e1 if not items[n].hidden], ["animexin"])
        self.assertEqual(picks(items)[1], "animexin")
        self.assertEqual(picks(items)[3], None)
        self.assertTrue(m.subs_hidden_only(items, ep_idxs(items, 3)))
        self.assertIn("no hard-sub mirror (Hard only)", m.episode_reason(items, ep_idxs(items, 3)))

    def test_soft_only_hardsub_episode_greyed_with_reason(self):
        items = episode_items()
        m.apply_subs_mode(items, "soft-only")
        e2 = ep_idxs(items, 2)
        self.assertEqual(len(e2), 2)                                  # the episode is still there
        self.assertIsNone(m.picked(items, e2))
        self.assertIsNone(m.default_pick(items, e2, held=True))       # not tickable
        self.assertEqual(m.include_episode(items, e2, held=True, mode="soft-only"), [])
        self.assertTrue(m.subs_hidden_only(items, e2))
        self.assertEqual(m.episode_reason(items, e2), "no soft-sub mirror (Soft only)")
        self.assertIn("1 no soft-sub mirror (Soft only)", m.tree_summary(items))

    def test_back_to_any_restores(self):
        items = episode_items()
        before = [(i.ticked, i.checkable, i.hidden) for i in items]
        m.apply_subs_mode(items, "soft-only")
        m.apply_subs_mode(items, "hard-only")
        m.apply_subs_mode(items, "any")
        self.assertEqual([(i.ticked, i.checkable, i.hidden) for i in items], before)


class Settings(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.p = os.path.join(self.d, "settings.ini")

    def test_default_any(self):
        write(self.d, "settings.ini", GENERAL)
        self.assertEqual(settings_mod.load(self.p).subs_preference, "any")

    def test_invalid_falls_back_with_log(self):
        write(self.d, "settings.ini", GENERAL + "subs_preference = softest\n")
        with self.assertLogs("donghua.subspref", "WARNING") as cm:
            self.assertEqual(settings_mod.load(self.p).subs_preference, "any")
        self.assertIn("softest", cm.output[0])

    def test_round_trip_keeps_every_other_line(self):
        text = ("; my notes\r\n[general]\r\n# keep me\r\nstaging_dir = staging   ; inline\r\n"
                "download_subtitles = true\r\nsonarr_url =\r\n\r\n; trailing comment\r\n")
        with open(self.p, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        for mode in subspref.MODES:
            settings_mod.save_subs_preference(self.p, mode)
            self.assertEqual(settings_mod.load(self.p).subs_preference, mode)
        with open(self.p, encoding="utf-8", newline="") as f:
            after = f.read()
        # v7.21: the key lives in [subtitles]; the missing section is appended, nothing else changes
        self.assertEqual(after, text + "\r\n[subtitles]\r\nsubs_preference = hard-only " + settings_mod.SUBS_COMMENT + "\r\n")
        self.assertEqual(after.count("subs_preference ="), 1)

    def test_existing_key_replaced_in_place(self):
        write(self.d, "settings.ini", GENERAL + "subs_preference = any\n")
        settings_mod.save_subs_preference(self.p, "soft-only")
        with open(self.p, encoding="utf-8") as f:
            self.assertEqual(f.read(), GENERAL + "subs_preference = soft-only\n")

    def test_save_rejects_invalid(self):
        write(self.d, "settings.ini", GENERAL)
        with self.assertRaises(ValueError):
            settings_mod.save_subs_preference(self.p, "bogus")


class Cli(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        write(self.d, ".env", "")

    def test_subs_skip_counts(self):
        rows = [planner.Row(entry("animexin", 1, "hardsub-unverified"), "new", 1, 1),
                planner.Row(entry("animekill", 2, "soft-en"), "new", 1, 2),
                planner.Row(entry("lmanime", 3, ""), "dup-skipped", 1, 3)]
        from collections import Counter
        stats, per = Counter(), Counter()
        self.assertEqual(run.subs_skip(rows, "soft-only", stats, per), 1)
        self.assertEqual((rows[0].status, rows[1].status, rows[2].status), ("subs-skipped", "new", "dup-skipped"))
        self.assertIn("skipped (Soft only)", rows[0].reason)
        self.assertEqual((stats["skipped-subs"], per["skipped-subs"]), (1, 1))
        self.assertEqual(run.subs_skip(rows, "any", stats), 0)

    def test_parse_and_count(self):
        write(self.d, "settings.ini", GENERAL + JADE)
        for argv, want in ((["--subs", "soft-only"], "Soft only"), ([], None)):
            rc, out, _ = cli_scan_with(self.d, argv)
            self.assertEqual(rc, 0)
            if want:
                self.assertIn("Subs preference: Soft only", out)
                n = int(next(ln.split()[-1] for ln in out.splitlines() if ln.strip().startswith("skipped-subs")))
                self.assertGreater(n, 0)
                self.assertEqual(n, out.count(" subs-skipped "))
            else:                                   # any: no new lines
                self.assertNotIn("skipped-subs", out)
                self.assertNotIn("Subs preference", out)

    def test_settings_default_and_cli_override(self):
        write(self.d, "settings.ini", GENERAL + "subs_preference = hard-only\n" + JADE)
        _, out, _ = cli_scan_with(self.d, [])
        self.assertIn("Subs preference: Hard only", out)
        _, out, _ = cli_scan_with(self.d, ["--subs", "any"])
        self.assertNotIn("Subs preference", out)

    def test_bad_cli_value_rejected(self):
        write(self.d, "settings.ini", GENERAL + JADE)
        with self.assertRaises(SystemExit):
            cli_scan_with(self.d, ["--subs", "softest"])

    def test_job_fields(self):
        self.assertEqual(run.subs_job_fields("any", True), {"subs": True})
        self.assertEqual(run.subs_job_fields("hard-only", False), {"subs": False})
        self.assertEqual(run.subs_job_fields("soft-only", False), {"subs": True, "soft_only": True})


def cli_scan_with(home, extra):
    """tests.test_v73.cli_scan with extra argv (same offline fakes: fixture worker, no compose, no IP lookup)."""
    import io
    from contextlib import redirect_stdout
    from tests.test_v72 import FixtureWorker
    from tests.test_v73 import RUN_GLOBALS
    keep = {k: getattr(run, k) for k in RUN_GLOBALS}
    cache = os.path.join(home, "cache")
    work = os.path.join(cache, "work")
    os.makedirs(work, exist_ok=True)
    fw = FixtureWorker(work)
    out = []
    try:
        run.HERE, run.CACHE, run.WORK, run.SUBCHECK = home, cache, work, os.path.join(cache, "subcheck")
        run.worker = fw
        run.say = lambda msg="": out.append(str(msg))
        argv = ["run.py", "--settings", os.path.join(home, "settings.ini"), "--dry-run",
                "--source", "animexin,animekhor,lmanime,animekill"] + list(extra)
        with mock.patch.object(sys, "argv", argv), mock.patch.object(run, "compose", lambda *a, **k: 0), \
                mock.patch.object(run, "running_now", lambda names: set()), \
                mock.patch.object(run, "host_real_ip", lambda: "198.51.100.7"), \
                mock.patch.object(run, "read_env_value", lambda name: ""), redirect_stdout(io.StringIO()), \
                mock.patch("sys.stderr", io.StringIO()):
            rc = run.main()
    finally:
        for k, v in keep.items():
            setattr(run, k, v)
    return rc, "\n".join(out), fw


class SoftOnlyDownload(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.stage = os.path.join(self.d, "staging")
        os.makedirs(os.path.join(self.stage, "Show", "Season 01"))
        self.mkv = os.path.join(self.stage, "Show", "Season 01", "Show - S01E01.mkv")
        self.other = os.path.join(self.stage, "Show", "Season 01", "Show - S01E02.mkv")
        self.hist = os.path.join(self.d, "history.json")
        for p, body in ((self.mkv, b"x"), (self.other, b"y"), (self.hist, b"{}")):
            with open(p, "wb") as f:
                f.write(body)
        self.res = {"id": "e1", "ok": True, "path": "/staging/Show/Season 01/Show - S01E01.mkv",
                    "subs": "hardsub-unverified", "size": "1 MB"}

    def test_worker_decision(self):
        self.assertEqual(subspref.download_rejection("soft-only", "hardsub-unverified"), "no English soft subs")
        self.assertEqual(subspref.download_rejection("soft-only", ""), "no English soft subs")
        self.assertEqual(subspref.download_rejection("soft-only", "soft-en"), "")
        self.assertEqual(subspref.download_rejection("hard-only", "soft-en"), "")
        self.assertEqual(subspref.download_rejection("any", "hardsub-unverified"), "")

    def test_soft_only_hardsub_deleted_history_untouched(self):
        out = subspref.enforce(self.res, "soft-only", self.stage)
        self.assertFalse(out["ok"])
        self.assertTrue(out["error"].startswith("no English soft subs"))
        self.assertFalse(os.path.exists(self.mkv))
        self.assertTrue(os.path.exists(self.other))
        with open(self.hist, "rb") as f:
            self.assertEqual(f.read(), b"{}")
        self.assertTrue(self.res["ok"])                       # input dict untouched

    def test_soft_en_and_other_modes_pass(self):
        ok = dict(self.res, subs="soft-en")
        self.assertIs(subspref.enforce(ok, "soft-only", self.stage), ok)
        for mode in ("any", "prefer-soft", "prefer-hard", "hard-only"):
            self.assertIs(subspref.enforce(self.res, mode, self.stage), self.res)
        self.assertTrue(os.path.exists(self.mkv))

    def test_never_outside_staging(self):
        bad = dict(self.res, path="/staging/../history.json")
        out = subspref.enforce(bad, "soft-only", self.stage)
        self.assertFalse(out["ok"])
        self.assertTrue(os.path.exists(self.hist))
        self.assertEqual(subspref.staged_host_path("/work/x.mkv", self.stage), "")

    def test_engine_records_nothing(self):
        """gui.engine.download_one under Soft only with a hardsub verdict: ERROR, file deleted, no history."""
        from types import SimpleNamespace
        from gui import engine as eng_mod
        eng = eng_mod.Engine(self.d)
        eng.cfg = SimpleNamespace(subs_preference="soft-only", subtitles=True, height=1080, allow_fallback=False,
                                  min_1080_rule="height")
        eng.staging = self.stage
        eng.hist = mock.Mock()
        e = entry("animexin", 1, "soft-en")
        e.id = "e1"
        eng.jobs = {7: (planner.Row(e, "new", 1, 1, target="Show/Season 01/Show - S01E01"), None, "Show")}
        jobs = {}
        fake_run = mock.Mock(WORK=self.d, subs_job_fields=run.subs_job_fields)
        fake_run.jdump.side_effect = lambda name, data: jobs.setdefault(name, data)
        fake_run.jload.return_value = [self.res]
        eng.run = fake_run

        def fake_worker(*a, **kw):            # the worker writes its own results-<n>.json (v7.20: unique per download)
            with open(os.path.join(self.d, os.path.basename(a[-1])), "w") as f:
                f.write("[]")
        eng._worker = fake_worker
        state, detail = eng.download_one(7, lambda p: None)
        self.assertEqual(state, m.ERROR)
        self.assertTrue(detail.startswith("no English soft subs"))
        self.assertTrue(next(v for k, v in jobs.items() if k.startswith("jobs-"))[0]["soft_only"])
        eng.hist.record.assert_not_called()
        self.assertFalse(os.path.exists(self.mkv))
        self.assertTrue(os.path.exists(self.other))


if __name__ == "__main__":
    unittest.main()
