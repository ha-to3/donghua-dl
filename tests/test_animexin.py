import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from donghua import planner, quality, settings as settings_mod  # noqa: E402
from donghua.history import History  # noqa: E402
from donghua.sources import animexin as ax  # noqa: E402
from donghua.sources.animekhor import host_key  # noqa: E402


def fx(name):
    with open(os.path.join(HERE, "fixtures", name), encoding="utf-8") as f:
        return f.read()


class QualityRuleTests(unittest.TestCase):
    def test_width_or_height(self):
        self.assertTrue(quality.passes(1920, 816))      # cropped ultrawide
        self.assertTrue(quality.passes(1920, 804))
        self.assertTrue(quality.passes(1440, 1080))     # 4:3 1080p
        self.assertTrue(quality.passes(1920, 1080))
        self.assertFalse(quality.passes(1280, 720))
        self.assertFalse(quality.passes(848, 352))
        self.assertFalse(quality.passes(None, None))

    def test_strict_height(self):
        self.assertTrue(quality.passes(1920, 1080, "strict_height"))
        self.assertTrue(quality.passes(1440, 1080, "strict_height"))
        self.assertFalse(quality.passes(1920, 816, "strict_height"))

    def test_selector(self):
        self.assertIn("width>=1900", quality.format_selector())
        self.assertEqual(quality.format_selector("strict_height"), "bv*[height=1080]+ba/b[height=1080]")

    def test_machine_captions_are_not_soft_english(self):
        self.assertFalse(quality.has_manual_english({"und": [], "en-auto": []}))   # real dailymotion answer
        self.assertTrue(quality.has_manual_english({"en": []}))
        self.assertTrue(quality.has_manual_english({"en-US": [], "id": []}))
        self.assertFalse(quality.has_manual_english({"id": []}))
        self.assertFalse(quality.has_manual_english(None))

    def test_label_stays_1080p(self):
        from donghua import naming
        self.assertIn("WEBDL-1080p", naming.episode_base("Jade Dynasty", 3, 2, "X"))


class AnimexinPageTests(unittest.TestCase):
    def test_series_page(self):
        heading, posts, nxt = ax.parse_series(fx("amx_series_jd3.html"))
        self.assertEqual(heading, "Jade Dynasty Season 3")
        self.assertEqual(len(posts), 26)
        self.assertEqual(posts[0].title, "Jade Dynasty Season 3 Episode 26 END Subtitle")
        self.assertTrue(posts[-1].url.endswith("jade-dynasty-season-3-episode-1-indonesia-english-sub/"))
        rows, groups = planner.classify_entries(
            [planner.Entry(p.url, p.title, None, i, source="animexin") for i, p in enumerate(posts)], 3)
        self.assertEqual(sorted(groups), [(3, n) for n in range(1, 27)])
        self.assertEqual(rows, [])

    def test_labels_and_languages(self):
        ep = ax.parse_episode(fx("amx_episode_jd3_e2.html"))
        got = [(m.index, m.host, m.lang) for m in ep.mirrors]
        self.assertIn((1, "dailymotion", "en"), got)
        self.assertIn((2, "dailymotion", "id"), got)
        self.assertIn((4, "ok.ru", "en"), got)
        self.assertIn((3, "ok.ru", "id"), got)
        self.assertIn((8, "rumble", "en"), got)
        self.assertIn((6, "mega", "en"), got)
        self.assertIn((10, "rumble", "all"), got)
        self.assertEqual(ax.label_lang("Hardsub English Ok.ru"), "en")
        self.assertEqual(ax.label_lang("Hardsub Indonesia Mega"), "id")
        self.assertEqual(ax.label_lang("All Sub Player Dood"), "all")
        self.assertEqual(ax.label_lang("Server 2"), "unknown")

    def test_english_preferred_and_indonesian_never(self):
        ep = ax.parse_episode(fx("amx_episode_jd3_e2.html"))
        use, why = ax.select_mirrors(ep.mirrors)
        self.assertEqual([(m.host, m.lang) for m in use], [("ok.ru", "en"), ("dailymotion", "en"), ("rumble", "en")])
        self.assertEqual(why, "")
        self.assertEqual([m.ytdlp_url for m in use][0], "https://ok.ru/video/9852409416244")
        self.assertEqual([m.ytdlp_url for m in use][2], "https://rumble.com/embed/v6sh0bn/")
        use, _ = ax.select_mirrors(ep.mirrors, accept_ambiguous=True)
        self.assertEqual([m.lang for m in use], ["en", "en", "en", "all", "all"])   # vide0.net stays off
        self.assertNotIn("id", [m.lang for m in use])

    def test_indonesian_only_is_non_english(self):
        page = fx("amx_episode_jd3_e2.html")
        ep = ax.parse_episode(page)
        only_id = [m for m in ep.mirrors if m.lang == "id"]
        use, why = ax.select_mirrors(only_id)
        self.assertEqual(use, [])
        self.assertIn("non-English", why)
        e = planner.Entry("e2", "Jade Dynasty Season 3 Episode 2 Subtitle", None, 1, source="animexin",
                          non_english=True, probe_error=why)
        rows = planner.build_plan([e], series="Jade Dynasty", default_season=3, sonarr_eps={(3, 2): "T"})
        self.assertEqual(rows[0].status, "non-english")

    def test_mega_unsupported_and_rumble_enabled(self):
        self.assertEqual(host_key("https://mega.nz/embed/x#k"), "mega")
        self.assertEqual(host_key("https://rumble.com/embed/v1/"), "rumble")
        use, _ = ax.select_mirrors(ax.parse_episode(fx("amx_episode_jd3_e2.html")).mirrors, ("mega", "ok.ru"))
        self.assertTrue(all(m.host in ("mega", "ok.ru") for m in use))


class SourceOrderTests(unittest.TestCase):
    def _ini(self, text):
        d = tempfile.mkdtemp()
        p = os.path.join(d, "s.ini")
        open(p, "w", encoding="utf-8").write("[general]\nstaging_dir = x\n" + text)
        return settings_mod.load(p)

    def test_order_from_settings(self):
        cfg = self._ini("""[source:jd]
source = animexin, animekhor, youtube
animexin_url = https://animexin.dev/a/
series_url = https://animekhor.org/anime/a/
playlist_url = https://www.youtube.com/playlist?list=X
series = Jade Dynasty
default_season = 3
""")
        self.assertEqual([(s.kind, s.order) for s in cfg.sources], [("animexin", 0), ("animekhor", 1), ("youtube", 2)])
        self.assertEqual(cfg.min_1080_rule, "width_or_height")
        self.assertEqual(cfg.mirror_priority, ("ok.ru", "dailymotion", "rumble"))
        self.assertFalse(cfg.accept_ambiguous_sub_label)

    def _kinds(self, body):
        cfg = self._ini("[source:x]\n" + body + "series = X\n")
        return tuple(s.kind for s in cfg.sources)

    def test_default_source_all_three_urls(self):
        self.assertEqual(self._kinds("animexin_url = https://animexin.dev/a/\nanimekhor_url = https://animekhor.org/anime/a/\n"
                                     "youtube_url = https://www.youtube.com/playlist?list=X\n"),
                         ("animexin", "animekhor", "youtube"))

    def test_default_source_animexin_and_animekhor(self):
        self.assertEqual(self._kinds("animexin_url = https://animexin.dev/a/\nanimekhor_url = https://animekhor.org/anime/a/\n"),
                         ("animexin", "animekhor"))

    def test_default_source_legacy_playlist_only(self):
        self.assertEqual(self._kinds("playlist_url = https://www.youtube.com/playlist?list=X\n"), ("youtube",))

    def test_default_source_legacy_series_only(self):
        self.assertEqual(self._kinds("series_url = https://animekhor.org/anime/a/\n"), ("animekhor",))

    def test_explicit_source_respected(self):
        self.assertEqual(self._kinds("source = animekhor, youtube\nanimexin_url = https://animexin.dev/a/\n"
                                     "animekhor_url = https://animekhor.org/anime/a/\nyoutube_url = https://www.youtube.com/playlist?list=X\n"),
                         ("animekhor", "youtube"))

    def test_rule_selectable_and_validated(self):
        self.assertEqual(self._ini("min_1080_rule = strict_height\n").min_1080_rule, "strict_height")
        with self.assertRaises(ValueError):
            self._ini("min_1080_rule = nope\n")

    def test_project_settings_ini(self):
        from tests.test_v72 import JADE   # v7.4: settings.ini no longer holds the show; fixture copy of the block
        cfg = self._ini(JADE)
        jd = [s for s in cfg.sources if s.name == "jade-dynasty"]
        self.assertEqual([s.kind for s in jd], ["animexin", "animekhor", "lmanime", "animekill", "youtube"])
        self.assertEqual([s.episode_offset for s in jd], [0, 0, -68, 0, 0])   # v7.2: lmanime 94 = S03E26

    def test_first_source_with_passing_mirror_wins(self):
        """Plan rows of an earlier source claim the episode; the later source's row becomes dup-skipped (see run.py);
        here: build_plan per source gives no-1080p for animexin and new for animekhor, so animekhor can win."""
        kw = dict(series="Jade Dynasty", default_season=3, sonarr_eps={(3, 2): "T"})
        amx = planner.Entry("amx-2", "Jade Dynasty Season 3 Episode 2 Subtitle", None, 1, source="animexin",
                            max_height=720, has_1080=False)
        akh = planner.Entry("ak-2", "Jade Dynasty Season 3 Episode 2", None, 1, source="animekhor",
                            max_height=816, has_1080=True, mirror="ok.ru")
        self.assertEqual(planner.build_plan([amx], **kw)[0].status, "no-1080p")
        self.assertEqual(planner.build_plan([akh], **kw)[0].status, "new")


class CrossSourceStagedTests(unittest.TestCase):
    def test_animexin_episode_staged_by_other_source(self):
        with tempfile.TemporaryDirectory() as d:
            h = History(os.path.join(d, "history.json"))
            h.record("Jade Dynasty", 3, 2, "ak-e2", "p", source="animekhor", mirror="ok.ru", subs="hardsub-unverified")
            self.assertEqual(h.data["episodes"]["jade dynasty|S03E02"]["subs"], "hardsub-unverified")
            e = planner.Entry("amx-2", "Jade Dynasty Season 3 Episode 2 Subtitle", None, 1, source="animexin",
                              has_1080=True, max_height=816, mirror="ok.ru")
            rows = planner.build_plan([e], series="Jade Dynasty", default_season=3, sonarr_eps=None,
                                      done_check=lambda s, se, ep, v: h.has_episode(s, se, ep))
            self.assertEqual(rows[0].status, "staged")

    def test_history_records_subs(self):
        with tempfile.TemporaryDirectory() as d:
            h = History(os.path.join(d, "h.json"))
            h.record("Jade Dynasty", 3, 3, "amx-3", "p", source="animexin", mirror="ok.ru", subs="soft-en",
                     mirror_label="Hardsub English Ok.ru")
            h2 = History(os.path.join(d, "h.json"))
            self.assertEqual(h2.data["episodes"]["jade dynasty|S03E03"]["mirror_label"], "Hardsub English Ok.ru")


if __name__ == "__main__":
    unittest.main()
