"""v6: (A) every found source/mirror that passes is tickable (radio per episode), (B) Find show by title.
No network: site search pages are saved real pages (tests/fixtures/*_search_renegade.html), the YouTube search is
fixture data (tests/fixtures/yt_search_renegade.json).
"""
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import run  # noqa: E402
from donghua import planner, settings as settings_mod  # noqa: E402

try:                                   # new in v6; kept optional so every test fails on its own on older code
    from donghua import discovered
except ImportError:
    discovered = None
from donghua.sources import animekhor, animexin  # noqa: E402
from gui import model as m  # noqa: E402

EPS = {(3, 1): "One", (3, 2): "Two"}


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def fx(name):
    return read(os.path.join(HERE, "fixtures", name))


def site_entry(source, ep, mirror="ok.ru", has_1080=True, height=1080, alts=(), non_english=False, err=""):
    tag = "amx" if source == "animexin" else "ak"
    return planner.Entry(f"{tag}-jd3-{ep}", f"Jade Dynasty Season 3 Episode {ep}", 1300.0, ep, source=source,
                         mirror=mirror, mirror_url=f"https://{mirror}/{tag}{ep}", post_url=f"https://{source}.x/{ep}/",
                         label=f"{tag}:{ep}", has_1080=has_1080, max_height=height, non_english=non_english,
                         probe_error=err, mirror_label="English Sub", alts=list(alts))


def gui_scan(per_source, can_stage=True, done=lambda *a: False, sonarr=EPS):
    """What engine.scan does with the planner, without any I/O: sources in try order."""
    claimed, items, rows_all = {}, [], []
    for kind, entries in per_source:
        rows = planner.build_plan(entries, series="Jade Dynasty", default_season=3, sonarr_eps=sonarr,
                                  done_check=done, alternatives=True)
        planner.mark_alternatives(rows, "Jade Dynasty", kind, claimed)
        for row in rows:
            items.append(m.make_item(len(items), row, can_stage))
            rows_all.append(row)
    return items, rows_all


def by(items, source, ep, mirror=None):
    return [i for i in items if i.source == source and i.episode == ep and (mirror is None or i.mirror == mirror)]


OK_ALT = {"mirror": "dailymotion", "mirror_url": "https://dailymotion/x", "mirror_label": "English Sub",
          "has_1080": True, "max_height": 1080, "duration": 1290, "subs": "hardsub-unverified", "status": "new",
          "reason": ""}


class AlternativesTickable(unittest.TestCase):
    def test_other_source_passing_row_is_checkable_and_starts_unticked(self):
        items, _ = gui_scan([("animexin", [site_entry("animexin", 1)]), ("animekhor", [site_entry("animekhor", 1)])])
        win, = by(items, "animexin", 1)
        alt, = by(items, "animekhor", 1)
        self.assertTrue(win.checkable and win.ticked)
        self.assertTrue(alt.checkable, alt.reason)
        self.assertFalse(alt.ticked)                              # default ticks unchanged: alternatives start off
        self.assertTrue(alt.alt and alt.status == "new")
        self.assertEqual(m.status_text(alt), "alternative")
        self.assertIn("animexin", m.status_tooltip(alt))

    def test_other_mirror_of_same_post_is_checkable(self):
        items, _ = gui_scan([("animexin", [site_entry("animexin", 2, alts=[OK_ALT])])])
        win, = by(items, "animexin", 2, "ok.ru")
        alt, = by(items, "animexin", 2, "dailymotion")
        self.assertTrue(win.ticked and alt.checkable and not alt.ticked)

    def test_youtube_duplicate_upload_is_an_alternative(self):
        a = planner.Entry("y1", "Jade Dynasty Season 3 Episode 1", 1300, 1, source="youtube", has_1080=True, max_height=1080)
        b = planner.Entry("y2", "Jade Dynasty Season 3 Episode 1 re-upload", 1300, 2, source="youtube", has_1080=True,
                          max_height=1080)
        items, _ = gui_scan([("youtube", [a, b])])
        self.assertEqual([(i.ticked, i.checkable) for i in items if i.episode == 1], [(True, True), (False, True)])

    def test_cli_plan_unchanged_by_default(self):
        """run.py keeps calling build_plan without alternatives: losers stay dup-skipped, the winner is identical."""
        es = [site_entry("animexin", 1, alts=[OK_ALT])]
        cli = planner.build_plan(es, series="Jade Dynasty", default_season=3, sonarr_eps=EPS)
        self.assertEqual([(r.status, r.source_mirror) for r in cli], [("new", "animexin/ok.ru")])
        gui = planner.build_plan(es, series="Jade Dynasty", default_season=3, sonarr_eps=EPS, alternatives=True)
        self.assertEqual((gui[0].status, gui[0].target, gui[0].reason), (cli[0].status, cli[0].target, cli[0].reason))


class RadioAndQueue(unittest.TestCase):
    def setUp(self):
        self.items, self.rows = gui_scan([
            ("animexin", [site_entry("animexin", 1), site_entry("animexin", 2)]),
            ("animekhor", [site_entry("animekhor", 1, mirror="dailymotion"), site_entry("animekhor", 2)])])

    def test_ticking_alternative_unticks_the_winner(self):
        alt, = by(self.items, "animekhor", 1)
        win, = by(self.items, "animexin", 1)
        changed = m.set_tick(self.items, alt.row_id, True)
        self.assertTrue(alt.ticked)
        self.assertFalse(win.ticked)
        self.assertEqual(sorted(changed), sorted([alt.row_id, win.row_id]))
        self.assertEqual(sum(1 for i in self.items if i.episode == 1 and i.ticked), 1)
        self.assertTrue(by(self.items, "animexin", 2)[0].ticked)  # another episode is untouched

    def test_queue_has_one_item_per_episode_with_the_ticked_source_and_mirror(self):
        alt, = by(self.items, "animekhor", 1)
        m.set_tick(self.items, alt.row_id, True)
        ids = m.queue_ids(self.items)
        self.assertEqual(len(ids), 2)
        self.assertIn(alt.row_id, ids)
        row = self.rows[alt.row_id]                                # engine.jobs[rid] -> this Row is downloaded
        self.assertEqual((row.entry.source, row.entry.mirror, row.entry.mirror_url),
                         ("animekhor", "dailymotion", "https://dailymotion/ak1"))
        self.assertEqual(row.target, self.rows[by(self.items, "animexin", 1)[0].row_id].target)  # same file name

    def test_queue_ignores_a_second_tick_of_the_same_episode(self):
        for it in self.items:                                      # even if two got ticked by other means
            it.ticked = it.checkable
        ids = m.queue_ids(self.items)
        self.assertEqual(len({(self.items[i].season, self.items[i].episode) for i in ids}), len(ids))

    def test_unchecking_and_uncheckable_rows(self):
        win, = by(self.items, "animexin", 1)
        self.assertEqual(m.set_tick(self.items, win.row_id, False), [win.row_id])
        self.assertEqual(m.queue_ids(self.items).count(win.row_id), 0)


class FailingAlternativesStayUncheckable(unittest.TestCase):
    def test_reasons_are_shown(self):
        bad_alts = [dict(OK_ALT, mirror="rumble", status="no-1080p", has_1080=False, max_height=720,
                         reason="rumble: 1280x720"),
                    {"mirror": "ok.ru", "mirror_url": "", "mirror_label": "MULTI SUB", "has_1080": False,
                     "status": "non-english", "reason": "ok.ru#2: ambiguous mirror label 'MULTI SUB' - never staged"},
                    dict(OK_ALT, status="new", mirror_url="")]           # a pass flag without a stream URL: no
        items, _ = gui_scan([
            ("animexin", [site_entry("animexin", 1, alts=bad_alts)]),
            ("animekhor", [site_entry("animekhor", 1, has_1080=False, height=720, err="ok.ru: 1280x720"),
                           site_entry("animekhor", 2, non_english=True, err="only non-English-labeled mirrors")])])
        alts = [i for i in items if i.alt]
        self.assertTrue(alts)
        for it in alts:
            self.assertFalse(it.checkable, it)
            self.assertFalse(it.ticked)
            self.assertTrue(m.status_tooltip(it), it)
        rum, = by(items, "animexin", 1, "rumble")
        self.assertIn("720", m.status_tooltip(rum))
        amb = [i for i in items if "ambiguous" in i.reason]
        self.assertEqual(len(amb), 1)
        self.assertEqual(amb[0].status, "non-english")

    def test_staged_episode_and_no_sonarr(self):
        items, _ = gui_scan([("animexin", [site_entry("animexin", 1)]), ("animekhor", [site_entry("animekhor", 1)])],
                            done=lambda s, se, e, vid: e == 1)
        self.assertTrue(all(i.status == "staged" and not i.checkable for i in items))
        items, _ = gui_scan([("animexin", [site_entry("animexin", 1)]), ("animekhor", [site_entry("animekhor", 1)])],
                            can_stage=False, sonarr=None)
        self.assertTrue(all(not i.checkable and not i.ticked for i in items))
        self.assertEqual(m.status_text(by(items, "animekhor", 1)[0]), "alternative (plan only)")

    def test_mirror_alts_never_marks_ambiguous_or_failing_as_new(self):
        res = {"mirror": "ok.ru", "tried": {
            "ok.ru": {"sizes": [[1920, 1080]], "pass": True, "url": "u1"},
            "dailymotion": {"sizes": [[1920, 1080]], "pass": True, "url": "u2", "duration": 1300, "subs_en": False},
            "rumble": {"sizes": [[1280, 720]], "pass": False, "url": "u3"},
            "ok.ru#2": {"sizes": [[1920, 1080]], "pass": True, "url": "u4"},
            "dailymotion#2": {"error": "boom"}}}
        info = {"ok.ru": ("English", "en"), "dailymotion": ("English Sub", "en"), "rumble": ("English", "en"),
                "ok.ru#2": ("MULTI SUB", "all"), "dailymotion#2": ("English", "en")}
        alts = run.mirror_alts(res, info, [("rumble", "Indo", "id")])
        st = {(a["mirror"], a["mirror_label"]): a["status"] for a in alts}
        self.assertEqual(st, {("dailymotion", "English Sub"): "new", ("rumble", "English"): "no-1080p",
                              ("ok.ru", "MULTI SUB"): "non-english", ("dailymotion", "English"): "no-info",
                              ("rumble", "Indo"): "non-english"})


class YoutubeSearch(unittest.TestCase):
    def flat(self):
        return json.loads(fx("yt_search_renegade.json"))

    def test_show_name_match(self):
        from donghua.parser import matches_show
        self.assertTrue(matches_show("RENEGADE IMMORTAL - Ep 101", "Renegade Immortal"))
        self.assertFalse(matches_show("Immortal Renegade Reacts", "Renegade Immortal"))
        self.assertFalse(matches_show("Renegade Immortals Episode 7", "Renegade Immortal"))
        self.assertFalse(matches_show("anything", ""))

    def test_search_entries_through_the_parser(self):
        src = settings_mod.Source("ri", "", "Renegade Immortal", 2, kind="youtube", search="Renegade Immortal")
        es = run.youtube_entries(self.flat(), src)
        self.assertEqual([e.id for e in es], ["yt00000001", "yt00000002", "yt00000003", "yt00000006"])
        rows = planner.build_plan(es, series="Renegade Immortal", default_season=2)
        st = sorted((r.entry.id, r.status, r.episode) for r in rows)
        self.assertEqual(st, [("yt00000001", "no-info", 101), ("yt00000002", "no-info", 102),
                              ("yt00000003", "compilation", None), ("yt00000006", "dup-skipped", 101)])

    def test_playlist_source_is_not_filtered(self):
        src = settings_mod.Source("ri", "https://www.youtube.com/playlist?list=X", "Renegade Immortal", 2, kind="youtube")
        self.assertEqual(len(run.youtube_entries(self.flat(), src)), 7)
        self.assertEqual(src.yt_target, "https://www.youtube.com/playlist?list=X")

    def test_find_show_candidates(self):
        c = discovered.youtube_candidates(self.flat(), "Renegade Immortal", 2)
        self.assertEqual([(x["id"], x["se"], x["kind"]) for x in c],
                         [("yt00000001", "S02E101", "episode"), ("yt00000002", "S02E102", "episode"),
                          ("yt00000003", "-", "compilation"), ("yt00000006", "S02E101", "episode")])
        self.assertTrue(all(x["url"].startswith("https://www.youtube.com/watch?v=") for x in c))


class SiteSearchPages(unittest.TestCase):
    def test_animexin_search_page(self):
        hits = animexin.parse_search(fx("amx_search_renegade.html"))
        self.assertIn(("Renegade Immortal", "https://animexin.dev/renegade-immortal/"), [(h.title, h.url) for h in hits])
        self.assertTrue(all(h.url.startswith("https://animexin.dev/") for h in hits))
        self.assertEqual(animexin.search_url(" Renegade   Immortal "), "https://animexin.dev/?s=Renegade+Immortal")

    def test_animekhor_search_page(self):
        hits = animekhor.parse_search(fx("ak_search_renegade.html"))
        self.assertIn(("Renegade Immortal", "https://animekhor.org/anime/renegade-immortal/"),
                      [(h.title, h.url) for h in hits])
        self.assertTrue(all(h.url.startswith("https://animekhor.org/") and "blackhole" not in h.url for h in hits))

    def test_foreign_and_trap_links_are_dropped(self):
        page = ('<div class="listupd"><article class="bs"><a href="https://evil.example/x/" title="Renegade Immortal">'
                '</a></article><article class="bs"><a href="https://animekhor.org/blackhole/" title="Trap"></a>'
                '</article><article class="bs"><a href="javascript:alert(1)" title="JS"></a></article></div>')
        self.assertEqual(animekhor.parse_search(page), [])


class DiscoveredFile(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.ini = os.path.join(self.d, "settings.ini")
        with open(self.ini, "w", encoding="utf-8") as f:
            f.write("[general]\nstaging_dir = x\n\n[source:jd]\nanimexin_url = https://animexin.dev/jd/\n"
                    "series = Jade Dynasty\ndefault_season = 3\n")
        self.disc = os.path.join(self.d, settings_mod.DISCOVERED_NAME)

    def write_disc(self, text):
        with open(self.disc, "w", encoding="utf-8") as f:
            f.write(text)

    def test_merge_with_settings_precedence(self):
        self.write_disc("[general]\nstaging_dir = HACKED\n\n[source:jd]\nanimexin_url = https://animexin.dev/other/\n"
                        "animekhor_url = https://animekhor.org/anime/jd/\nseries = Other\n\n"
                        "[source:ri-s2]\nseries = Renegade Immortal\ndefault_season = 2\n"
                        "youtube_search = Renegade Immortal\n")
        before = read(self.ini)
        cfg = settings_mod.load(self.ini)
        self.assertEqual(cfg.staging_dir, "x")                     # [general] of the discovered file is ignored
        jd = {s.kind: s for s in cfg.sources if s.name == "jd"}
        self.assertEqual(jd["animexin"].playlist_url, "https://animexin.dev/jd/")   # settings.ini key wins
        self.assertEqual(jd["animexin"].series, "Jade Dynasty")
        self.assertEqual(jd["animekhor"].playlist_url, "https://animekhor.org/anime/jd/")  # missing key added
        ri, = [s for s in cfg.sources if s.name == "ri-s2"]
        self.assertEqual((ri.kind, ri.playlist_url, ri.search, ri.season), ("youtube", "", "Renegade Immortal", 2))
        self.assertEqual(ri.yt_target, f"ytsearch{settings_mod.YT_SEARCH_N}:Renegade Immortal season 2")
        self.assertEqual(read(self.ini), before)   # settings.ini never rewritten

    def test_youtube_search_counts_for_default_sources(self):
        self.write_disc("[source:ri-s2]\nseries = Renegade Immortal\ndefault_season = 2\n"
                        "animekhor_url = https://animekhor.org/anime/renegade-immortal/\n"
                        "youtube_search = Renegade Immortal\n")
        cfg = settings_mod.load(self.ini)
        self.assertEqual([s.kind for s in cfg.sources if s.name == "ri-s2"], ["animekhor", "youtube"])
        self.assertEqual(m.default_sources(cfg.sources), ("animexin", "animekhor", "youtube"))
        self.assertEqual(m.source_tooltip("youtube", m.default_sources(cfg.sources)), "")

    def test_explicit_source_list_and_legacy_keys_unchanged(self):
        with open(self.ini, "a", encoding="utf-8") as f:
            f.write("\n[source:old]\nplaylist_url = https://www.youtube.com/playlist?list=Y\nseries = Old\n"
                    "\n[source:pick]\nsource = animexin\nanimexin_url = https://animexin.dev/p/\n"
                    "youtube_search = Pick\nseries = Pick\n")
        cfg = settings_mod.load(self.ini, discovered="")
        self.assertEqual([s.kind for s in cfg.sources if s.name == "old"], ["youtube"])
        self.assertEqual([s.kind for s in cfg.sources if s.name == "pick"], ["animexin"])

    def test_save_pick_writes_a_search_spec_not_a_url(self):
        before = read(self.ini)
        sec = discovered.save_pick(self.disc, "Renegade  Immortal", 2,
                                   {"animexin": "https://animexin.dev/renegade-immortal/", "youtube": True})
        self.assertEqual(sec, "source:renegade-immortal-s2")
        text = read(self.disc)
        self.assertIn("youtube_search = Renegade Immortal", text)
        self.assertNotIn("youtube_url", text)
        self.assertNotIn("playlist", text)
        self.assertEqual(read(self.ini), before)
        cfg = settings_mod.load(self.ini)
        self.assertEqual(sorted(s.kind for s in cfg.sources if s.name == "renegade-immortal-s2"), ["animexin", "youtube"])
        with self.assertRaises(ValueError):
            discovered.save_pick(self.disc, "X", 1, {"animekhor": "https://evil.example/anime/x/"})
        with self.assertRaises(ValueError):
            discovered.save_pick(self.disc, "X", 1, {})


if __name__ == "__main__":
    unittest.main()
