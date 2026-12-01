"""v7.22: donghuastream.org as a site source (same WordPress "animestream" theme as animexin / animekhor).
Parsers on the saved recon fixtures (dhs_*), per-host mirror numbering, per-source offsets, the pre-fetch filter with a
request counter, the per-source request budget + its summary line, and the wiring (kinds, CLI, default order, tooltip).
No network: a fake VPN worker answers from fixtures."""
import base64
import configparser
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import run  # noqa: E402
from donghua import discovered, planner, settings as settings_mod  # noqa: E402
from donghua.sources import animekhor, animexin, donghuastream  # noqa: E402
from gui import model as m  # noqa: E402
from tests.test_v72 import FixtureWorker, fixture, write  # noqa: E402
from tests.test_v73 import RUN_GLOBALS, cli_scan, gui_scan  # noqa: E402

KIND = "donghuastream"
JD4_URL = "https://donghuastream.org/anime/jade-dynasty-season-4-final-season/"
JD4_E17 = "https://donghuastream.org/jade-dynasty-season-4-episode-17-multiple-subtitles/"
GENERAL = "[general]\nstaging_dir = staging\nsonarr_url =\n"
SECTION = f"""[source:jade-dynasty]
source = donghuastream
donghuastream_url = {JD4_URL}
series = Jade Dynasty
default_season = 4
"""


def ini(network="", section=SECTION):
    return GENERAL + (f"[network]\n{network}\n" if network else "") + "\n" + section


def episode_numbers(posts):
    return sorted(planner_ep(p.title) for p in posts)


def planner_ep(title):
    return animekhor.classify_post(title).episode


class Tmp(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        write(self.d, ".env", "")

    def load(self, text, disc=None):
        return settings_mod.load(write(self.d, "settings.ini", text),
                                 discovered=disc if disc is not None else os.path.join(self.d, "none.ini"))


# ---- parsers on the saved fixtures ------------------------------------------------------------------------------
class SeriesPages(unittest.TestCase):
    def test_jade_dynasty_s4_weird_epl_num(self):
        page = fixture("dhs_series_jd4.html")
        # the theme's epl-num is free text on this site ...
        _, raw, _ = animekhor.parse_series(page)
        self.assertTrue(any("(Good Sub)" in p.number for p in raw), [p.number for p in raw][:3])
        # ... so the shared parser's number is cut down to its leading number
        heading, posts, nxt = donghuastream.parse_series(page)
        self.assertEqual(len(posts), 17)
        self.assertTrue(all(p.number.isdigit() for p in posts), [p.number for p in posts])
        self.assertEqual(sorted(int(p.number) for p in posts), list(range(1, 18)))
        self.assertEqual(episode_numbers(posts), list(range(1, 18)))
        e17 = next(p for p in posts if p.number == "17")
        self.assertEqual(e17.title, "Jade Dynasty Season 4 Episode 17 Multiple Subtitles")
        self.assertEqual(e17.url, JD4_E17)
        c = animekhor.classify_post(e17.title)
        self.assertEqual((c.kind, c.season, c.episode), ("episode", 4, 17))
        self.assertTrue(all(p.url.startswith("https://donghuastream.org/") for p in posts))

    def test_soul_land_lists_only_three_posts(self):
        _, posts, _ = donghuastream.parse_series(fixture("dhs_series_soul_land.html"))
        self.assertEqual([planner_ep(p.title) for p in posts], [264, 263, 262])
        self.assertEqual([p.number for p in posts], ["264", "263", "262"])
        self.assertIn("Soul Land Episode 264 Subtitles", [p.title for p in posts])
        self.assertTrue(any("Multiple Subtitles – English, Indonesian" in p.title for p in posts))


class EpisodePage(unittest.TestCase):
    def setUp(self):
        self.page = fixture("dhs_episode_jd4_e17.html")
        self.ep = donghuastream.parse_episode(self.page)

    def test_every_option_is_read_and_the_download_link_is_not_a_mirror(self):
        self.assertEqual([x.label for x in self.ep.mirrors],
                         ["Dailymotion", "Rumble", "All Sub Player", "Ok ru English"])
        self.assertEqual([x.host for x in self.ep.mirrors],
                         ["dailymotion", "rumble", "play.streamplay.co.in", "ok.ru"])
        self.assertFalse(any("vikingfile" in x.url for x in self.ep.mirrors))
        self.assertEqual(self.ep.mirrors, animexin.parse_episode(self.page).mirrors)    # the shared theme code

    def test_languages_as_for_animexin(self):
        """Documents what the real page yields: only 'Ok ru English' is English; the plain host names are unknown
        and 'All Sub Player' is the ambiguous 'all'."""
        self.assertEqual([x.lang for x in self.ep.mirrors], ["unknown", "unknown", "all", "en"])
        self.assertEqual(donghuastream.label_lang("Ok ru English"), "en")
        self.assertEqual(donghuastream.label_lang("All Sub Player"), "all")
        self.assertEqual(donghuastream.label_lang("Dailymotion"), "unknown")

    def test_selection_with_the_default_priority(self):
        prio = ("ok.ru", "dailymotion", "rumble")
        usable, why = donghuastream.select_mirrors(self.ep.mirrors, prio, False)
        self.assertEqual([x.host for x in usable], ["ok.ru"])                  # English only by default
        usable, _ = donghuastream.select_mirrors(self.ep.mirrors, prio, True)
        self.assertEqual([x.host for x in usable], ["ok.ru", "dailymotion", "rumble"])   # + ambiguous when accepted
        self.assertEqual(why, "")


class SearchPage(unittest.TestCase):
    def test_hits_need_the_donghuastream_host(self):
        page = fixture("dhs_search_jade_dynasty.html")
        self.assertEqual(animexin.parse_search(page), [])                       # wrong host check: nothing
        hits = donghuastream.parse_search(page)
        self.assertTrue(hits)
        self.assertTrue(all(h.url.startswith("https://donghuastream.org/anime/") for h in hits), [h.url for h in hits])
        self.assertTrue(any(h.url == JD4_URL or "jade-dynasty" in h.url for h in hits))
        self.assertTrue(all("blackhole" not in h.url for h in hits))
        self.assertEqual(donghuastream.search_url(" jade   dynasty "), "https://donghuastream.org/?s=jade+dynasty")

    def test_foreign_and_bot_trap_links_are_dropped(self):
        card = '<div class="listupd"><article class="bs"><a href="{}" title="T">x</a></article></div>'
        for url in ("https://animexin.dev/anime/x/", "https://donghuastream.org/blackhole/x/", "javascript:alert(1)"):
            self.assertEqual(donghuastream.parse_search(card.format(url)), [], url)


class SameHostMirrors(unittest.TestCase):
    @staticmethod
    def option(label, frame):
        return f'<option value="{base64.b64encode(frame.encode()).decode()}">{label}</option>'

    def test_same_host_mirrors_are_numbered_per_host_and_only_identical_urls_dedupe(self):
        dm = '<iframe src="https://geo.dailymotion.com/player.html?video={}"></iframe>'
        page = ('<h1>Show Episode 1</h1><select class="mirror"><option value="">Select Video Server</option>'
                + self.option("Dailymotion A", dm.format("x9aaaaa"))
                + self.option("Dailymotion B", dm.format("x9bbbbb"))
                + self.option("Dailymotion A again", dm.format("x9aaaaa"))      # identical URL: dropped
                + self.option("Ok ru English", '<iframe src="https://ok.ru/videoembed/123456"></iframe>')
                + "</select>")
        ep = donghuastream.parse_episode(page)
        self.assertEqual([x.label for x in ep.mirrors], ["Dailymotion A", "Dailymotion B", "Ok ru English"])
        self.assertEqual([x.ytdlp_url for x in ep.mirrors],
                         ["https://www.dailymotion.com/video/x9aaaaa", "https://www.dailymotion.com/video/x9bbbbb",
                          "https://ok.ru/video/123456"])
        ordered = donghuastream.ordered_mirrors(ep.mirrors, ("ok.ru", "dailymotion", "rumble"))
        keys = run.mirror_keys(ordered)
        self.assertEqual([keys[id(x)] for x in ordered], ["ok.ru", "dailymotion#1", "dailymotion#2"])
        self.assertEqual(run.key_text("dailymotion#2"), "dailymotion #2")
        self.assertEqual(len({keys[id(x)] for x in ordered}), 3)


# ---- offsets -----------------------------------------------------------------------------------------------------
class Offsets(Tmp):
    TWO = (f"[source:a]\nsource = animexin, donghuastream\nanimexin_url = https://animexin.dev/a/\n"
           f"donghuastream_url = {JD4_URL}\nseries = A\nepisode_offset = -2\nseason_offset = 1\n"
           "donghuastream_episode_offset = -5\ndonghuastream_season_offset = 0\n"
           f"[source:b]\nsource = donghuastream\ndonghuastream_url = {JD4_URL}\nseries = B\nepisode_offset = -2\n")

    def test_per_source_key_beats_the_show_level_value(self):
        srcs = self.load(GENERAL + self.TWO).sources
        got = {(s.name, s.kind): (s.season_offset, s.episode_offset) for s in srcs}
        self.assertEqual(got[("a", "animexin")], (1, -2))
        self.assertEqual(got[("a", "donghuastream")], (0, -5))      # own keys win
        self.assertEqual(got[("b", "donghuastream")], (0, -2))      # no own key: the show-level offset

    def test_bad_offset_names_the_key(self):
        with self.assertRaisesRegex(ValueError, r"\[source:b\] donghuastream_episode_offset must be an integer"):
            self.load(GENERAL + self.TWO.replace("series = B\n", "series = B\ndonghuastream_episode_offset = x\n"))

    def test_cli_add_source_offset_and_find_show_offsets(self):
        cfg = self.load(GENERAL + "[source:jade-dynasty]\nanimexin_url = https://animexin.dev/x/\nseries = Jade Dynasty\n")
        added = settings_mod.add_sources(cfg, "jade-dynasty", [f"donghuastream={JD4_URL}@-3"])
        self.assertEqual([(a.kind, a.episode_offset, a.playlist_url) for a in added], [(KIND, -3, JD4_URL)])
        self.assertEqual(settings_mod.add_sources(cfg, "jade-dynasty", []), [])
        with self.assertRaisesRegex(ValueError, r"KIND in .*donghuastream"):
            settings_mod.add_sources(cfg, "jade-dynasty", ["nope=https://x/"])
        with self.assertRaisesRegex(ValueError, "already has a donghuastream source"):
            settings_mod.add_sources(cfg, "jade-dynasty", [f"donghuastream={JD4_URL}"])
        self.assertEqual(discovered.parse_offsets("donghuastream=-4, lmanime=-68"), {KIND: -4, "lmanime": -68})

    def test_find_show_saves_the_offset_key(self):
        disc = os.path.join(self.d, "shows_discovered.ini")
        sec = discovered.save_pick(disc, "Jade Dynasty", 4, {KIND: JD4_URL}, {KIND: -1})
        srcs = self.load(GENERAL, disc).sources
        self.assertEqual([(s.name, s.kind, s.season, s.episode_offset) for s in srcs],
                         [(sec.split(":", 1)[1], KIND, 4, -1)])


# ---- pre-fetch filter with a request counter ---------------------------------------------------------------------
class DhsWorker(FixtureWorker):
    """donghuastream `series` = the saved JD S4 series page, `pages` = the saved episode page for every URL it is
    asked for, with the budgeted Fetcher's 'request budget of N per run reached' error beyond spec["max"]."""
    series_file = "dhs_series_jd4.html"

    def __init__(self, work):
        super().__init__(work)
        self.fetched, self.cut = [], 0

    def __call__(self, env, cmd, *args):
        if cmd == "series" and args[0] == KIND:
            heading, posts, _ = donghuastream.parse_series(fixture(self.series_file))
            self._out(f"{KIND}_series.json", {"heading": heading, "posts": [p.__dict__ for p in posts],
                                              "requests": 1, "blocked": ""})
            return 0
        if cmd == "pages" and args[0] == KIND:
            with open(os.path.join(self.work, f"{KIND}_pages_in.json"), encoding="utf-8") as f:
                spec = json.load(f)
            ep = donghuastream.parse_episode(fixture("dhs_episode_jd4_e17.html"))
            res = {}
            for n, u in enumerate(spec["urls"]):
                if n < spec["max"]:
                    self.fetched.append(u)
                    res[u] = {"title": "", "mirrors": [x.__dict__ for x in ep.mirrors], "error": ""}
                else:
                    self.cut += 1
                    res[u] = {"title": "", "mirrors": [],
                              "error": f"request budget of {spec['max']} per run reached"}
            self._out(f"{KIND}_pages.json", res)
            return 0
        return super().__call__(env, cmd, *args)


class Site(Tmp):
    """run.site_entries on the donghuastream fixtures (no Docker, no network)."""

    def entries(self, text, skip=lambda *a: False, wanted=None, notes=None, source=0):
        cfg = self.load(text)
        src = cfg.sources[source]
        keep = {k: getattr(run, k) for k in RUN_GLOBALS}
        work = os.path.join(self.d, "work")
        os.makedirs(work, exist_ok=True)
        fw, said = DhsWorker(work), []
        try:
            run.WORK, run.worker, run.say = work, fw, lambda msg="": said.append(str(msg))
            ents = run.site_entries({}, KIND, src, cfg, "Jade Dynasty", skip, set(), wanted=wanted, notes=notes)
        finally:
            for k, v in keep.items():
                setattr(run, k, v)
        self.said = said
        return cfg, src, ents, fw


class PreFetchFilter(Site):
    def test_season_zero_and_done_posts_cost_no_request(self):
        _, src, ents, fw = self.entries(ini(section=SECTION + "episode_offset = -1\n"),
                                        skip=lambda series, s, e, vid: (s, e) == (4, 5))
        # post 1 -> episode 0, post 6 -> S04E05 (done): neither page is fetched; 15 of the 17 posts are
        self.assertEqual(len(ents), 17)
        urls = {e.id: e.post_url for e in ents}
        by_num = {planner_ep(e.title): e.post_url for e in ents}
        self.assertEqual(len(fw.fetched), 15)
        self.assertNotIn(by_num[1], fw.fetched)
        self.assertNotIn(by_num[6], fw.fetched)
        self.assertEqual(set(fw.fetched), set(urls.values()) - {by_num[1], by_num[6]})
        rows = planner.build_plan(ents, series="Jade Dynasty", default_season=4, episode_offset=-1, target_season=4)
        self.assertEqual([r.episode for r in rows if r.episode is not None and r.episode <= 0], [])

    def test_posts_of_another_season_cost_no_request(self):
        _, _, ents, fw = self.entries(ini(section=SECTION.replace("default_season = 4", "default_season = 3")))
        self.assertEqual(fw.fetched, [])                  # every post of the page names Season 4
        self.assertEqual(len(ents), 17)

    def test_sonarr_wanted_list_limits_the_pages(self):
        want = {(4, n): f"Episode {n}" for n in range(1, 4)}
        _, _, _, fw = self.entries(ini(), skip=lambda series, s, e, vid: (s, e) == (4, 2), wanted=want)
        self.assertEqual(sorted(planner_ep_of_url(u) for u in fw.fetched), [1, 3])

    def test_plan_has_one_row_per_mirror(self):
        _, _, ents, _ = self.entries(ini(), wanted={(4, 17): "x"})
        e17 = next(e for e in ents if e.post_url == JD4_E17)
        self.assertEqual(e17.mirror, "ok.ru")


def planner_ep_of_url(url):
    slug = url.rstrip("/").rsplit("/", 1)[-1]
    return int(slug.split("episode-")[1].split("-")[0])


# ---- per-source request budget -------------------------------------------------------------------------------------
class Budget(Site):
    def test_own_budget_cuts_the_pages_and_one_summary_line(self):
        notes = []
        cfg, _, _, fw = self.entries(ini("request_budget = 10\ndonghuastream_request_budget = 5"), notes=notes)
        self.assertEqual((cfg.max_page_requests, cfg.budget(KIND), cfg.budget("animexin")), (10, 5, 10))
        self.assertEqual((len(fw.fetched), fw.cut), (4, 13))          # 5 requests - 1 series page
        line = "donghuastream: 13 episode pages not fetched: request budget (5)"
        self.assertEqual(notes, [line])
        self.assertEqual(sum(1 for s in self.said if "not fetched: request budget" in s), 1)
        self.assertIn("    " + line, self.said)

    def test_empty_or_missing_key_falls_back_to_request_budget(self):
        for net in ("request_budget = 10", "request_budget = 10\ndonghuastream_request_budget =",
                    "request_budget = 10\ndonghuastream_request_budget = ; same as request_budget"):
            notes = []
            cfg, _, _, fw = self.entries(ini(net), notes=notes)
            self.assertEqual(cfg.budget(KIND), 10, net)
            self.assertEqual(notes, ["donghuastream: 8 episode pages not fetched: request budget (10)"], net)
        self.assertEqual(self.load(ini()).budget(KIND), settings_mod.DEFAULT_REQUEST_BUDGET)
        self.assertEqual(self.load(ini()).source_budgets, {})

    def test_old_one_section_layout_is_read_too(self):
        text = GENERAL + "donghuastream_request_budget = 7\n\n" + SECTION
        self.assertEqual(self.load(text).budget(KIND), 7)

    def test_invalid_value_names_the_key(self):
        for bad in ("0", "-3", "abc", "2.5"):
            with self.assertRaisesRegex(ValueError, r"\[network\] donghuastream_request_budget"):
                self.load(ini(f"donghuastream_request_budget = {bad}"))

    def test_no_note_when_nothing_is_cut(self):
        notes = []
        self.entries(ini("donghuastream_request_budget = 40"), notes=notes)
        self.assertEqual(notes, [])

    def test_gui_scan_status_line_and_log(self):
        write(self.d, "settings.ini", ini("request_budget = 40\ndonghuastream_request_budget = 6"))
        res, eng, fw, logs = gui_scan(self.d, DhsWorker)
        line = "donghuastream: 12 episode pages not fetched: request budget (6)"
        self.assertEqual([n for n in eng.scan_notes if "request budget" in n], [line])
        self.assertIn("    " + line, logs)
        self.assertIn(line, m.scan_finished_text("Scan finished.", eng.scan_notes))
        self.assertTrue(any(it.source == KIND and "request budget (6)" in (it.reason or "") for it in res.items))
        self.assertEqual({it.source for it in res.items}, {KIND})

    def test_cli_summary_has_the_line(self):
        write(self.d, "settings.ini", ini("donghuastream_request_budget = 6").replace(
            "staging_dir = staging", "staging_dir = " + os.path.join(self.d, "staging").replace("\\", "/")))
        rc, out, fw = cli_scan(self.d, DhsWorker, source="donghuastream")
        self.assertEqual(rc, 0, out[-1500:])
        line = "donghuastream: 12 episode pages not fetched: request budget (6)"
        self.assertIn("  " + line, out.splitlines())
        self.assertEqual([ln.strip() for ln in out.splitlines() if ln.strip() == line], [line, line])  # log + summary


# ---- wiring ------------------------------------------------------------------------------------------------------
class Wiring(Tmp):
    ALL = ("[source:all]\nseries = X\nyoutube_url = https://www.youtube.com/playlist?list=P\n"
           f"donghuastream_url = {JD4_URL}\nanimekill_url = https://animekill.com/anime/x\n"
           "lmanime_url = https://lmanime.com/x/\nanimekhor_url = https://animekhor.org/anime/x/\n"
           "animexin_url = https://animexin.dev/x/\n")

    def test_kinds(self):
        self.assertEqual(settings_mod.KINDS, ("animexin", "animekhor", "lmanime", "animekill", KIND, "youtube"))
        self.assertEqual(settings_mod.SITE_KINDS, settings_mod.KINDS[:-1])
        self.assertIn(KIND, settings_mod.SITE_KINDS)
        self.assertEqual(m.SOURCES, settings_mod.KINDS)
        self.assertEqual(m.SITE_KINDS, settings_mod.SITE_KINDS)
        self.assertEqual(list(discovered.SITE_HOSTS), list(settings_mod.SITE_KINDS))
        self.assertEqual(discovered.SITE_HOSTS[KIND], "donghuastream.org")
        self.assertEqual(run.SITE_TAGS[KIND], "dhs")
        self.assertTrue(m.FREE_DEFAULT_TICKS[KIND])
        self.assertFalse(m.FREE_DEFAULT_TICKS["youtube"])
        self.assertEqual(set(m.FREE_DEFAULT_TICKS), set(m.SOURCES))
        for theme in m.THEMES.values():
            self.assertIn(KIND, theme["src"])

    def test_default_order_without_a_source_line_youtube_last(self):
        kinds = [s.kind for s in self.load(GENERAL + self.ALL).sources]
        self.assertEqual(kinds, ["animexin", "animekhor", "lmanime", "animekill", KIND, "youtube"])

    def test_save_pick_writes_donghuastream_before_youtube(self):
        disc = os.path.join(self.d, "shows_discovered.ini")
        discovered.save_pick(disc, "Jade Dynasty", 4, {"youtube": True, KIND: JD4_URL,
                                                       "animexin": "https://animexin.dev/jade-dynasty-season-4/"})
        cp = configparser.ConfigParser(interpolation=None)
        cp.read(disc, encoding="utf-8")
        self.assertEqual(cp["source:jade-dynasty-s4"]["source"], "animexin, donghuastream, youtube")
        self.assertEqual(cp["source:jade-dynasty-s4"]["donghuastream_url"], JD4_URL)
        # a later pick of another source keeps the order, youtube still last
        discovered.save_pick(disc, "Jade Dynasty", 4, {"animekill": "https://animekill.com/anime/jd4"})
        cp.read(disc, encoding="utf-8")
        self.assertEqual(cp["source:jade-dynasty-s4"]["source"], "animexin, animekill, donghuastream, youtube")
        for bad in ("https://animexin.dev/x/", "https://donghuastream.org.evil.test/x/",
                    "https://donghuastream.org/blackhole/x/", "ftp://donghuastream.org/x/"):
            with self.assertRaises(ValueError, msg=bad):
                discovered.save_pick(disc, "Jade Dynasty", 4, {KIND: bad})

    def test_explicit_source_lines_are_never_reordered_or_extended(self):
        path = os.path.join(HERE, "fixtures", "v722_explicit_source.ini")
        with open(path, "rb") as f:
            before = f.read()
        disc = write(self.d, "disc.ini", f"[source:explicit-order]\nsource = donghuastream\n"
                                         f"donghuastream_url = {JD4_URL}\n[source:explicit-two]\n"
                                         f"source = youtube, donghuastream\n")
        srcs = settings_mod.load(path, discovered=disc).sources
        order = {}
        for s in srcs:
            order.setdefault(s.name, []).append(s.kind)
        self.assertEqual(order, {"explicit-order": ["lmanime", "animexin", "youtube"],
                                 "explicit-two": ["animekhor", "youtube"]})
        with open(path, "rb") as f:
            self.assertEqual(f.read(), before)                       # the file itself is untouched

    def test_cli_source_kind_and_error_text(self):
        write(self.d, "settings.ini", ini().replace("staging_dir = staging", "staging_dir = " +
                                                    os.path.join(self.d, "staging").replace("\\", "/")))
        rc, out, fw = cli_scan(self.d, DhsWorker, source="donghuastream")
        self.assertEqual(rc, 0, out[-1500:])
        self.assertIn("(donghuastream)", out)
        self.assertEqual(len(fw.fetched), 17)
        rc, out, _ = cli_scan(self.d, DhsWorker, source="nope")
        self.assertEqual(rc, 2)
        self.assertIn("source kinds: " + ", ".join(settings_mod.KINDS), out)
        self.assertIn("donghuastream", out)

    def test_cli_add_source_flag(self):
        write(self.d, "settings.ini", ini())
        cache = os.path.join(self.d, "cache")
        out = []
        keep = {k: getattr(run, k) for k in RUN_GLOBALS}
        try:
            run.HERE, run.CACHE, run.WORK = self.d, cache, os.path.join(cache, "work")
            run.say = lambda msg="": out.append(str(msg))
            argv = ["run.py", "--settings", os.path.join(self.d, "settings.ini"), "--dry-run", "--source",
                    "jade-dynasty", "--add-source", "donghuastream=https://animexin.dev/x@1"]
            with mock.patch.object(sys, "argv", argv), redirect_stdout(io.StringIO()):
                rc = run.main()
        finally:
            for k, v in keep.items():
                setattr(run, k, v)
        self.assertEqual(rc, 2)                                       # already has a donghuastream source
        self.assertIn("already has a donghuastream source", "\n".join(out))

    def test_greyed_tooltip_says_how_to_enable(self):
        tip = m.source_tooltip(KIND, ("animexin", "youtube"))
        for word in ("donghuastream_url", "settings.ini", "source = line", "Find show"):
            self.assertIn(word, tip)
        self.assertEqual(m.source_tooltip(KIND, (KIND,)), "")
        self.assertEqual(m.source_tooltip(KIND, (), None), m.NO_SELECTION_TEXT)

    def test_worker_and_spec_know_the_kind(self):
        with open(os.path.join(os.path.dirname(HERE), "container", "worker.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn('"donghuastream": donghuastream', src)
        with open(os.path.join(os.path.dirname(HERE), "donghua-dl-gui.spec"), encoding="utf-8") as f:
            self.assertIn("donghua.sources.donghuastream", f.read())

    def test_progress_shows_a_per_source_line(self):
        from gui.progress import ScanProgress
        p = ScanProgress()
        p.begin([("jade-dynasty", KIND), ("jade-dynasty", "youtube")], 40, False)
        p.source_start("jade-dynasty")
        self.assertTrue(p.sources and p.sources[0].label == KIND)


if __name__ == "__main__":
    unittest.main()
