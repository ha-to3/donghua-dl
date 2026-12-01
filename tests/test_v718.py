"""v7.18: long (or short) single-numbered site episodes never vanish.
Site posts use [general] site_max_minutes (default 70); YouTube keeps max_minutes. A numbered site post outside the
window is held: listed with its reason (GUI greyed row, CLI one [duration] line), never picked by default.
Fixtures only (tests/fixtures/v718_sword_s2e1_probe.json, copied from the cached probe JSON): no network, no docker,
never the user's live settings.ini / shows_discovered.ini / history.json."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import run  # noqa: E402
from donghua import planner, settings as settings_mod  # noqa: E402
from donghua.sources.animekhor import classify_post  # noqa: E402
from gui import model as m  # noqa: E402
from tests.test_v72 import write  # noqa: E402
from tests.test_v73 import cli_scan  # noqa: E402

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIX = os.path.join(HERE, "tests", "fixtures", "v718_sword_s2e1_probe.json")
SERIES = "Sword of Coming"
TITLE = "Sword of Coming Season 2 Episode 1 Indonesia, English Sub"


def probe():
    with open(FIX, encoding="utf-8") as f:
        return json.load(f)


def sword_entries(alts=False):
    """The two cached S2 Episode 1 posts (animexin + animekhor), as site_entries leaves them after the probe."""
    out = []
    for kind, posts in probe().items():
        for pid, p in posts.items():
            e = planner.Entry(pid, TITLE, p["duration"], source=kind, mirror=p["mirror"].split("#")[0],
                              mirror_url=p["url"], post_url=f"https://{kind}.example/{pid}/", has_1080=p["has_1080"],
                              max_height=p["max_height"], upload_date=p["upload_date"], label=pid[:12])
            if alts:
                e.alts = [{"mirror": k.split("#")[0], "mirror_disp": k, "mirror_url": t["url"], "has_1080": True,
                           "max_height": 1080, "duration": t["duration"], "status": "new", "reason": ""}
                          for k, t in p["tried"].items() if t.get("pass") and k != p["mirror"]]
            out.append(e)
    return out


def ep2():
    return planner.Entry("s2e2", "Sword of Coming Season 2 Episode 2", 1300.0, source="animexin", mirror="ok.ru",
                         mirror_url="https://ok.ru/video/2", has_1080=True, max_height=1080)


def plan(entries, site_cap=70.0, max_min=35, **kw):
    return planner.build_plan(entries, series=SERIES, default_season=2, min_min=8, max_min=max_min,
                              site_max_min=site_cap, **kw)


class Fixture(unittest.TestCase):
    def test_fixture_is_the_cached_premiere(self):
        d = probe()
        self.assertEqual(sorted(d), ["animekhor", "animexin"])
        for posts in d.values():
            (pid, p), = posts.items()
            self.assertIn("season-2-episode-1-", pid)
            self.assertEqual(p["duration"], 2116)                       # 35.3 min > the old max_minutes 35


class SiteCeiling(unittest.TestCase):
    def test_settings_default_and_override(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        write(d, "a.ini", "[general]\nmax_minutes = 40\n")
        write(d, "b.ini", "[general]\nsite_max_minutes = 50\n")
        a = settings_mod.load(os.path.join(d, "a.ini"))
        b = settings_mod.load(os.path.join(d, "b.ini"))
        self.assertEqual((a.max_minutes, a.site_max_minutes), (40.0, 70.0))
        self.assertEqual((b.max_minutes, b.site_max_minutes), (35.0, 50.0))
        self.assertEqual(run.site_max_minutes(b), 50.0)

    def test_premiere_is_an_episode_group_with_the_default_site_cap(self):
        rows, groups = planner.classify_entries(sword_entries(), 2, max_min=35)
        self.assertEqual(rows, [])
        self.assertEqual(sorted(groups), [(2, 1)])
        self.assertEqual(len(groups[(2, 1)]), 2)

    def test_premiere_plans_as_new_s02e01(self):
        rows = plan(sword_entries())
        win = [r for r in rows if r.status == "new"]
        self.assertEqual([(r.season, r.episode) for r in win], [(2, 1)])
        self.assertIn("S02E01", win[0].target)

    def test_ids_to_probe_keeps_long_site_posts(self):
        ids = planner.ids_to_probe(sword_entries(), 2, 0, 0, 8, 35, lambda *a: False, SERIES, site_max_min=30)
        self.assertEqual(len(ids), 2)                                   # held, still probed for its row

    def test_youtube_one_number_at_50_min_is_still_a_compilation(self):
        e = planner.Entry("yt1", "Sword of Coming Season 2 Episode 7", 50 * 60.0, source="youtube")
        rows, groups = planner.classify_entries([e], 2, min_min=8, max_min=40, site_max_min=70)
        self.assertEqual(groups, {})
        self.assertEqual([(r.status, r.reason) for r in rows], [("compilation", "duration 50 min > 40")])
        ids = planner.ids_to_probe([e], 2, 0, 0, 8, 40, lambda *a: False, SERIES)
        self.assertEqual(ids, [])

    def test_title_rules_unchanged_for_sites(self):
        cases = {"Sword of Coming EP 01-78 Full": "compilation", "Sword of Coming Season 2 Episode 2.5": "extra",
                 "Sword of Coming Movie": "extra", "Sword of Coming The 13th Sword": "extra",
                 "Sword of Coming Episode 3 Preview": "extra"}
        for title, kind in cases.items():
            e = planner.Entry("x", title, 1500.0, source="animexin")
            rows, groups = planner.classify_entries([e], 2, site_max_min=70)
            self.assertEqual((groups, [r.status for r in rows]), ({}, [kind]), title)
            held = {}
            planner.classify_entries([e], 2, site_max_min=10, held=held)
            self.assertEqual(held, {}, title)                          # never held: stays out of the tree

    def test_movie_posts_never_become_episode_rows(self):
        for title, dur in (("Sword of Coming Movie", 5400.0), ("Sword of Coming The 13th Sword", 6000.0),
                           ("Sword of Coming Movie", None)):
            p = classify_post(title, dur)
            self.assertEqual((p.kind, p.episode), ("extra", None), title)
            e = planner.Entry("mv", title, dur, source="animekhor", has_1080=True, max_height=1080,
                              mirror_url="u")
            rows = plan([e], site_cap=200, alternatives=True)
            self.assertEqual([(r.status, r.season, r.episode) for r in rows], [("extra", None, None)])

    def test_duration_reason_text(self):
        self.assertEqual(planner.duration_reason(2116, 8, 35), "too long: 35.3 min > 35")
        self.assertEqual(planner.duration_reason(210, 8, 70), "too short: 3.5 min < 8")
        self.assertEqual(planner.duration_reason(2116, 8, 70), "")
        self.assertEqual(planner.duration_reason(None, 8, 70), "")


class Held(unittest.TestCase):
    def test_too_long_is_a_held_row_not_missing(self):
        rows = plan(sword_entries() + [ep2()], site_cap=30)
        by = {}
        for r in rows:
            by.setdefault((r.season, r.episode), []).append(r)
        self.assertIn((2, 1), by)
        first = by[(2, 1)][0]
        self.assertEqual((first.status, first.reason), (planner.HELD, "too long: 35.3 min > 30"))
        self.assertTrue(first.target.startswith("Sword of Coming/Season 02/"))
        self.assertEqual(by[(2, 2)][0].status, "new")

    def test_too_short_is_held_too(self):
        e = planner.Entry("short", "Sword of Coming Season 2 Episode 4", 300.0, source="lmanime", has_1080=True,
                          max_height=1080, mirror_url="u")
        (r,) = plan([e])
        self.assertEqual((r.status, r.season, r.episode, r.reason), (planner.HELD, 2, 4, "too short: 5 min < 8"))

    def test_held_row_with_failing_mirror_shows_that_reason(self):
        e = planner.Entry("nf", "Sword of Coming Season 2 Episode 1", 2116.0, source="animekill", has_1080=False,
                          max_height=720, probe_error="max height 720")
        (r,) = plan([e], site_cap=30)
        self.assertEqual(r.status, "no-1080p")
        self.assertEqual(r.reason, "max height 720; too long: 35.3 min > 30")

    def test_held_row_owned_or_out_of_season(self):
        rows = plan(sword_entries(), site_cap=30, owned_check=lambda *a: True)
        self.assertEqual([r.status for r in rows], ["owned"])
        ign = []
        rows = plan(sword_entries(), site_cap=30, target_season=3, ignored=ign)
        self.assertEqual((rows, len(ign)), ([], 2))

    def test_gui_item_is_greyed_tickable_unticked(self):
        rows = plan(sword_entries(alts=True), site_cap=30, alternatives=True)
        items = [m.make_item(i, r) for i, r in enumerate(rows)]
        s1 = [it for it in items if it.episode == 1]
        held = [it for it in s1 if it.status == m.HELD]
        self.assertTrue(held)
        for it in held:
            self.assertTrue(it.checkable)
            self.assertFalse(it.ticked)
            self.assertEqual(m.status_tone(it), "muted")
            self.assertTrue(m.status_text(it).endswith(" - tick to include"), m.status_text(it))
            self.assertTrue(m.status_tooltip(it).startswith("too long: "))
        # its other passing mirror (dailymotion, 27.7 min) is held too: the episode is never ticked by default
        dm = [it for it in s1 if it.mirror.startswith("dailymotion")]
        self.assertTrue(dm and all(it.status == m.HELD and not it.ticked for it in dm))

    def test_gui_tick_by_hand_picks_the_held_row(self):
        rows = plan(sword_entries(), site_cap=30, alternatives=True)
        items = [m.make_item(i, r) for i, r in enumerate(rows)]
        ((key, idxs),) = [g for g in m.group_episodes(items) if items[g[1][0]].episode == 1]
        self.assertTrue(m.held_only(items, idxs))
        self.assertIsNone(m.default_pick(items, idxs))                  # bulk/default actions never pick it
        self.assertEqual(m.include_episode(items, idxs), [])
        changed = m.include_episode(items, idxs, held=True)            # the user ticks the episode
        self.assertTrue(changed)
        n = m.picked(items, idxs)
        assert n is not None
        self.assertEqual(items[n].status, m.HELD)
        self.assertEqual(m.status_tone(items[n]), "normal")
        self.assertEqual(m.count_ticked(items), 1)
        m.clear_episode(items, idxs)
        self.assertIn("1 held for duration (tick to include)", m.tree_summary(items))

    def test_cli_dup_when_another_post_serves_the_episode(self):
        ok = planner.Entry("ok", "Sword of Coming Season 2 Episode 1", 1400.0, source="animexin", has_1080=True,
                           max_height=1080, mirror_url="u")
        long = planner.Entry("long", "Sword of Coming Season 2 Episode 1", 5000.0, source="animexin",
                             has_1080=True, max_height=1080, mirror_url="u2")
        rows = plan([ok, long])
        self.assertEqual(sorted((r.entry.id, r.status) for r in rows), [("long", "dup-skipped"), ("ok", "new")])


SETTINGS = """[general]
staging_dir = staging
sonarr_url =
site_max_minutes = 30

[source:sword-of-coming-s2]
source = animexin
animexin_url = https://animexin.example/sword-of-coming-season-2/
series = Sword of Coming
default_season = 2
"""


class Cli(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        write(self.d, ".env", "")
        write(self.d, "settings.ini", SETTINGS)

    def scan(self):
        ents = [e for e in sword_entries() if e.source == "animexin"] + [ep2()]
        with mock.patch.object(run, "site_entries", lambda *a, **k: ents):
            return cli_scan(self.d, source="animexin")

    def test_held_episode_gets_its_own_line_and_is_not_downloaded(self):
        rc, out, _ = self.scan()
        lines = [ln.strip() for ln in out.splitlines() if "[duration]" in ln]
        self.assertEqual(len(lines), 2, out[-2500:])                     # the plan log line + the summary line
        self.assertIn("S02E01", lines[0])
        self.assertIn("too long: 35.3 min > 30", lines[0])
        self.assertIn("not downloaded", lines[0])
        self.assertRegex(out, r"skipped-duration\s+1")
        self.assertRegex(out, r"skipped-compilation\s+0")
        self.assertIn("Plan summary: 1 new episode(s) to download.", out)


if __name__ == "__main__":
    unittest.main()
