import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from donghua import planner  # noqa: E402
from donghua.history import History  # noqa: E402
from donghua.sources import animekhor as ak  # noqa: E402
from donghua.sources.fetch import FORBIDDEN, FetchError, Fetcher  # noqa: E402


def fx(name):
    with open(os.path.join(HERE, "fixtures", name), encoding="utf-8") as f:
        return f.read()


class SeriesPageTests(unittest.TestCase):
    def test_real_series_page_titles(self):
        heading, posts, nxt = ak.parse_series(fx("ak_series_jd3.html"))
        self.assertEqual(len(posts), 26)
        self.assertEqual(nxt, "")
        got = {}
        for p in posts:
            r = ak.classify_post(p.title)
            got[(r.season, r.episode)] = r.kind
        self.assertEqual(len(got), 26)
        self.assertTrue(all(k == "episode" for k in got.values()), got)
        self.assertIn((3, 2), got)
        self.assertIn((3, 26), got)

    def test_batch_and_extra_titles(self):
        for t in ("Monster Pet Evolution Season 3 Episodes 63 to 72 English Subbed",
                  "Dragon King Awakening Episodes 13 to 24"):
            self.assertEqual(ak.classify_post(t).kind, "compilation", t)
        for t in ("Jade Dynasty Season 3 Episode 5 Preview", "Shura Sword Sovereign Trailer", "Jade Dynasty PV"):
            self.assertNotEqual(ak.classify_post(t).kind, "episode", t)
        r = ak.classify_post("Shura Sword Sovereign Episode 156 English Subtitles")
        self.assertEqual((r.kind, r.episode), ("episode", 156))
        r = ak.classify_post("Something Episode 8 Subtitles [ENGLISH + INDONESIAN]")
        self.assertEqual((r.kind, r.episode), ("episode", 8))


class MirrorTests(unittest.TestCase):
    def test_decode_base64_mirrors(self):
        ep = ak.parse_episode(fx("ak_episode_jd3_e2.html"))
        hosts = [m.host for m in ep.mirrors]
        self.assertIn("ok.ru", hosts)
        self.assertIn("dailymotion", hosts)
        ok = next(m for m in ep.mirrors if m.host == "ok.ru")
        self.assertEqual(ok.ytdlp_url, "https://ok.ru/video/9057121012320")
        dm = next(m for m in ep.mirrors if m.host == "dailymotion")
        self.assertTrue(dm.ytdlp_url.startswith("https://www.dailymotion.com/video/"))

    def test_priority_and_disabled_hosts(self):
        ep = ak.parse_episode(fx("ak_episode_jd3_e2.html"))
        self.assertEqual([m.host for m in ak.ordered_mirrors(ep.mirrors)], ["ok.ru", "dailymotion", "rumble"])
        self.assertEqual([m.host for m in ak.ordered_mirrors(ep.mirrors, ("ok.ru", "dailymotion"))], ["ok.ru", "dailymotion"])
        self.assertEqual([m.host for m in ak.ordered_mirrors(ep.mirrors, ("dailymotion", "ok.ru"))],
                         ["dailymotion", "ok.ru"])
        self.assertEqual([m.host for m in ak.ordered_mirrors(ep.mirrors, ("ok.ru",))], ["ok.ru"])

    def test_fallback_to_next_mirror(self):
        ep = ak.parse_episode(fx("ak_episode_jd3_e2.html"))
        calls = []

        def probe(m):
            calls.append(m.host)
            return {"sizes": [(1920, 1080)] if m.host == "dailymotion" else [(1280, 720)]}

        m, tried = ak.choose_mirror(ep.mirrors, probe)
        self.assertEqual((m.host, calls), ("dailymotion", ["ok.ru", "dailymotion"]))
        self.assertEqual(tried["ok.ru"], "1280x720")
        m, _ = ak.choose_mirror(ep.mirrors, lambda m: {"sizes": [(1280, 720)]})
        self.assertIsNone(m)       # never silently take less than 1080p
        # cropped ultrawide 1920x816 passes the default width_or_height rule, but not strict_height
        m, _ = ak.choose_mirror(ep.mirrors, lambda m: {"sizes": [(1920, 816)]})
        self.assertEqual(m.host, "ok.ru")
        m, _ = ak.choose_mirror(ep.mirrors, lambda m: {"sizes": [(1920, 816)]}, rule="strict_height")
        self.assertIsNone(m)


class CrossSourceTests(unittest.TestCase):
    def test_youtube_staged_episode_is_staged_for_animekhor(self):
        with tempfile.TemporaryDirectory() as d:
            h = History(os.path.join(d, "history.json"))
            h.record("Jade Dynasty", 3, 1, "ytVideoId123", "Season 03/x.mkv", source="youtube")
            e = planner.Entry("jade-dynasty-season-3-episode-1", "Jade Dynasty Season 3 Episode 1", None, 1,
                              source="animekhor", has_1080=True, max_height=1080, mirror="ok.ru")
            rows = planner.build_plan([e], series="Jade Dynasty", default_season=3, season_offset=0,
                                      episode_offset=0, min_min=8, max_min=35, sonarr_eps=None,
                                      done_check=lambda s, se, ep, v: h.has_episode(s, se, ep) or h.has_video(v),
                                      allow_fallback=False)
            self.assertEqual(rows[0].status, "staged")
            h.record("Jade Dynasty", 3, 2, "ak-e2", "p", source="animekhor", mirror="ok.ru")
            self.assertTrue(h.has_episode("Jade Dynasty", 3, 2))
            self.assertEqual([v["mirror"] for v in h.data["episodes"].values() if v["source"] == "animekhor"], ["ok.ru"])


class FetcherTests(unittest.TestCase):
    def test_blackhole_refused_and_floor(self):
        with tempfile.TemporaryDirectory() as d:
            f = Fetcher(d, min_gap=0.1, max_requests=1)
            self.assertEqual(f.min_gap, 1.5)
            with self.assertRaises(FetchError):
                f.get(f"https://animekhor.org/x/{FORBIDDEN}/")
            self.assertEqual(f.requests, 0)

    def test_budget(self):
        with tempfile.TemporaryDirectory() as d:
            f = Fetcher(d, max_requests=0)
            with self.assertRaises(FetchError):
                f.get("https://animekhor.org/")


if __name__ == "__main__":
    unittest.main()
