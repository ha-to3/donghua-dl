"""v7.6: every mirror of a source is its own tree row (also when nothing passes); an ambiguous-label mirror
(MULTI SUB) is probed so its row shows the real quality, but it is locked and never queued.
Uses the real S03E06 fixtures (tests/fixtures/akl_episode_jd3_e6.html, akl_servers_jd3_e6.json); no network."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import run  # noqa: E402
from donghua import planner  # noqa: E402
from gui import model as m  # noqa: E402
from tests.test_v75 import scan  # noqa: E402

LONG = ("Unable to download JSON metadata: HTTP Error 403: Forbidden (caused by HTTPError('HTTP Error 403: "
        "Forbidden')); please report this issue on https://github.com/yt-dlp/yt-dlp/issues")
# what the live probe returned for S03E06; dailymotion #2 (VidPlayer [MULTI SUB]) passes 1920x816
E6_SCRIPT = {"ok.ru": {"error": "Unable to extract player"},
             "dailymotion#1": {"error": "Not found."},
             "dailymotion#2": {"sizes": [[1920, 816]], "pass": True},
             "rumble": {"error": LONG}}
SE = {(3, 6): "Episode 6"}


def items_for(entry, alternatives=True):
    rows = planner.build_plan([entry], series="Jade Dynasty", default_season=3, sonarr_eps=SE,
                              alternatives=alternatives, target_season=3)
    return rows, [m.make_item(n, r) for n, r in enumerate(rows)]


class E6Rows(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _, cls.entry, _ = scan(E6_SCRIPT)
        cls.rows, cls.items = items_for(cls.entry)

    def test_four_rows_in_mirror_order(self):
        self.assertEqual([i.mirror for i in self.items], ["ok.ru", "dailymotion #1", "dailymotion #2", "rumble"])
        self.assertEqual({i.source for i in self.items}, {"animekill"})

    def test_each_row_has_its_own_short_status(self):
        txt = {i.mirror: m.row_status_text(i) for i in self.items}
        self.assertEqual(txt["ok.ru"], "skipped: error: Unable to extract player")
        self.assertEqual(txt["dailymotion #1"], "skipped: error: Not found")
        self.assertEqual(txt["dailymotion #2"], "1080p (1920x816) - locked: ambiguous subs (MULTI SUB label)")
        self.assertEqual(txt["rumble"], "skipped: error: HTTP 403")
        for t in txt.values():
            self.assertNotIn("no info", t)
            self.assertNotIn("github", t)
            self.assertLessEqual(len(t), 75)

    def test_tooltip_keeps_the_full_text(self):
        tip = {i.mirror: i.tip for i in self.items}
        self.assertIn("HTTP Error 403: Forbidden", tip["rumble"])
        self.assertIn("github.com/yt-dlp", tip["rumble"])
        self.assertIn("Unable to extract player", tip["ok.ru"])
        self.assertIn("MULTI SUB", tip["dailymotion #2"])

    def test_counts_are_mirrors(self):
        _, idxs = m.group_episodes(self.items)[0]
        (src, sidx), = m.source_groups(self.items, idxs)
        self.assertEqual((src, len(sidx)), ("animekill", 4))
        self.assertEqual(m.usable_text(self.items, sidx), "0 of 4 usable")

    def test_ambiguous_row_shows_quality_but_is_locked(self):
        dm2 = next(i for i in self.items if i.mirror == "dailymotion #2")
        self.assertEqual((dm2.status, dm2.checkable, dm2.ticked, dm2.quality), ("non-english", False, False, "1080p"))
        self.assertFalse(any(i.checkable or i.ticked for i in self.items))
        for n in range(len(self.items)):
            self.assertEqual(m.set_tick(self.items, n, True), [])          # no input path ticks any row
        self.assertEqual(m.queue_ids(self.items), [])
        self.assertEqual(m.select_all_new(self.items), 0)

    def test_cli_planning_picks_nothing_from_animekill_e6(self):
        for all_mirrors in (False, True):
            _, e, _ = scan(E6_SCRIPT, accept_ambiguous=False) if all_mirrors else (None, scan_cli(), None)
            rows = planner.build_plan([e], series="Jade Dynasty", default_season=3, sonarr_eps=SE, target_season=3)
            self.assertEqual([r.status for r in rows if r.status == "new"], [])
            self.assertFalse(e.has_1080)


def scan_cli():
    """The CLI path: site_entries(all_mirrors=False) - ambiguous mirrors are not even probed."""
    import json
    import tempfile
    from unittest import mock
    from donghua import settings as settings_mod
    from tests.test_v71 import cfg
    from tests.test_v75 import FakeWorker
    src = settings_mod.Source("jade-dynasty", "https://animekill.com/anime/jade-dynasty-season-3", "Jade Dynasty",
                              season=3, kind="animekill")
    work = tempfile.mkdtemp()
    fw = FakeWorker(work, E6_SCRIPT)
    with mock.patch.object(run, "WORK", work), mock.patch.object(run, "worker", fw), \
            mock.patch.object(run, "say", lambda *a, **k: None):
        entries = run.site_entries({}, "animekill", src, cfg(), src.series, lambda *a: False, set(),
                                   all_mirrors=False, wanted=SE)
    assert [mm["key"] for mm in fw.probe_in[0]["mirrors"]] == ["ok.ru", "dailymotion#1", "rumble"]
    return next(e for e in entries if e.post_url.endswith("-episode-6"))


class RadioRulesUnchanged(unittest.TestCase):
    def test_a_passing_english_mirror_is_still_the_one_tickable_pick(self):
        script = dict(E6_SCRIPT, rumble={"sizes": [[1920, 1080]], "pass": True})
        _, e, _ = scan(script)
        rows, items = items_for(e)
        self.assertEqual([i.mirror for i in items], ["rumble", "ok.ru", "dailymotion #1", "dailymotion #2"])
        self.assertEqual([i.checkable for i in items], [True, False, False, False])
        self.assertEqual(m.queue_ids(items), [0])
        dm2 = items[3]
        self.assertEqual((dm2.status, dm2.checkable), ("non-english", False))     # still locked next to a winner
        self.assertEqual(m.set_tick(items, 3, True), [])

    def test_accepting_the_label_is_still_the_only_way_to_unlock(self):
        _, e, _ = scan(E6_SCRIPT, accept_ambiguous=True)
        _, items = items_for(e)
        self.assertEqual(sum(i.checkable for i in items), 1)                    # dailymotion #2 is the winner then


class ShortErrors(unittest.TestCase):
    def test_short_error(self):
        self.assertEqual(run.short_error(LONG), "HTTP 403")
        self.assertEqual(run.short_error("Unable to extract player; please report this issue on https://x"),
                         "Unable to extract player")
        self.assertEqual(run.short_error("Not found."), "Not found")
        self.assertEqual(run.short_error(""), "failed")


class YoutubeUnaffected(unittest.TestCase):
    def test_youtube_rows_have_no_mirror_expansion(self):
        e = planner.Entry("abc", "Jade Dynasty Season 3 Episode 6", 1259, 1, max_height=720)
        rows = planner.build_plan([e], series="Jade Dynasty", default_season=3, sonarr_eps=SE, alternatives=True)
        self.assertEqual([(r.status, r.alt) for r in rows], [("no-1080p", False)])


if __name__ == "__main__":
    unittest.main()
