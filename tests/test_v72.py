"""v7.2: per-source offsets in one [source:*] section (`<kind>_episode_offset` / `<kind>_season_offset`), so one
show can mix lmanime's absolute numbering (94 = S03E26 -> -68) with the season numbering of the other sites;
Find show saves the same key; the greyed source checkbox tooltip says how to enable it; an offline GUI-engine
scan of Jade Dynasty S3 with all five sources (fixtures, fake VPN worker, no network)."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from dataclasses import asdict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import run  # noqa: E402
from donghua import discovered, settings as settings_mod  # noqa: E402
from donghua.sources import animekhor, animekill, animexin, lmanime  # noqa: E402
from gui import model as m  # noqa: E402

FIX = os.path.join(HERE, "fixtures")
MODS = {"animexin": animexin, "animekhor": animekhor, "lmanime": lmanime, "animekill": animekill}

GENERAL = """[general]
staging_dir = staging
sonarr_url =
max_page_requests = 40
"""
# the user's [source:jade-dynasty] after the v7.2 edit (same keys and values)
JADE = """[source:jade-dynasty]
source = animexin, animekhor, lmanime, animekill, youtube
animexin_url = https://animexin.dev/jade-dynasty-season-3/
animekhor_url = https://animekhor.org/anime/jade-dynasty-season-3/
lmanime_url = https://lmanime.com/jade-dynasty/
lmanime_episode_offset = -68
animekill_url = https://animekill.com/anime/jade-dynasty-season-3
youtube_url = https://www.youtube.com/playlist?list=PLtest
series = Jade Dynasty
default_season = 3
season_offset = 0
episode_offset = 0
"""


JADE_SOURCES = tuple(k for k in m.SOURCES if k != "donghuastream")      # the five sources JADE configures


def fixture(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as f:
        return f.read()


def write(d, name, text):
    p = os.path.join(d, name)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)
    return p


class Tmp(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)

    def load(self, text, disc=None):
        return settings_mod.load(write(self.d, "settings.ini", GENERAL + text),
                                 discovered=disc if disc is not None else os.path.join(self.d, "none.ini"))


class PerSourceOffsets(Tmp):
    def test_jade_section_five_sources_with_own_offsets(self):
        srcs = self.load(JADE).sources
        self.assertEqual([s.kind for s in srcs], ["animexin", "animekhor", "lmanime", "animekill", "youtube"])
        self.assertEqual({s.kind: s.episode_offset for s in srcs},
                         {"animexin": 0, "animekhor": 0, "lmanime": -68, "animekill": 0, "youtube": 0})
        self.assertEqual({s.season_offset for s in srcs}, {0})
        self.assertEqual(srcs[2].playlist_url, "https://lmanime.com/jade-dynasty/")
        self.assertEqual(srcs[3].playlist_url, "https://animekill.com/anime/jade-dynasty-season-3")

    def test_fallback_to_section_offsets(self):
        srcs = self.load("[source:x]\nsource = animexin, lmanime\nanimexin_url = https://animexin.dev/x/\n"
                         "lmanime_url = https://lmanime.com/x/\nseries = X\nepisode_offset = -26\nseason_offset = 1\n"
                         "lmanime_season_offset = 0\n").sources
        self.assertEqual([(s.kind, s.season_offset, s.episode_offset) for s in srcs],
                         [("animexin", 1, -26), ("lmanime", 0, -26)])

    def test_default_order_and_legacy_keys_take_per_source_offsets(self):
        srcs = self.load("[source:x]\nseries_url = https://animekhor.org/anime/x/\nplaylist_url = https://www.youtube.com/"
                         "playlist?list=P\nlmanime_url = https://lmanime.com/x/\nseries = X\n"
                         "lmanime_episode_offset = -68\nyoutube_episode_offset = 2\n").sources
        self.assertEqual([(s.kind, s.episode_offset) for s in srcs],
                         [("animekhor", 0), ("lmanime", -68), ("youtube", 2)])

    def test_bad_per_source_offset_names_the_key(self):
        with self.assertRaisesRegex(ValueError, r"\[source:x\] lmanime_episode_offset must be an integer"):
            self.load("[source:x]\nlmanime_url = https://lmanime.com/x/\nseries = X\nlmanime_episode_offset = abc\n")

    def test_add_source_same_parser(self):
        cfg = self.load(JADE.replace("lmanime, animekill, ", "").replace("lmanime_url", "; ")
                        .replace("animekill_url", "; "))
        added = settings_mod.add_sources(cfg, "jade-dynasty", ["lmanime=https://lmanime.com/jade-dynasty/@-68"])
        self.assertEqual(added[0].episode_offset, -68)
        with self.assertRaisesRegex(ValueError, "--add-source: episode offset must be an integer"):
            settings_mod.add_sources(cfg, "jade-dynasty", ["animekill=https://animekill.com/anime/x@zz"])

    def test_discovered_merge_accepts_per_source_offset(self):
        disc = write(self.d, "disc.ini", "[source:jade-dynasty]\nlmanime_episode_offset = -1\n"
                                         "[source:ri-s1]\nseries = Renegade Immortal\nlmanime_url = https://lmanime"
                                         ".com/renegade-immortal/\nlmanime_episode_offset = -5\n")
        srcs = self.load(JADE, disc).sources
        self.assertEqual(next(s for s in srcs if s.name == "jade-dynasty" and s.kind == "lmanime").episode_offset,
                         -68)                                       # settings.ini wins
        self.assertEqual([(s.name, s.kind, s.episode_offset) for s in srcs if s.name == "ri-s1"],
                         [("ri-s1", "lmanime", -5)])


class FindShowOffsets(Tmp):
    def test_parse_offsets(self):
        self.assertEqual(discovered.parse_offsets(" lmanime=-68 ; animekill = 0,"), {"lmanime": -68, "animekill": 0})
        self.assertEqual(discovered.parse_offsets(""), {})
        for bad in ("lmanime", "evil=-1", "lmanime=x"):
            with self.assertRaises(ValueError):
                discovered.parse_offsets(bad)

    def test_save_pick_writes_offset_key_and_loader_reads_it(self):
        disc = os.path.join(self.d, "shows_discovered.ini")
        sec = discovered.save_pick(disc, "Jade Dynasty", 3, {"lmanime": "https://lmanime.com/jade-dynasty/"},
                                   {"lmanime": -68})
        self.assertEqual(sec, "source:jade-dynasty-s3")
        srcs = self.load("", disc).sources
        self.assertEqual([(s.kind, s.season, s.episode_offset) for s in srcs], [("lmanime", 3, -68)])
        with self.assertRaisesRegex(ValueError, "not picked"):
            discovered.save_pick(disc, "X", 1, {"lmanime": "https://lmanime.com/x/"}, {"animekill": 1})


class GreyedTooltip(unittest.TestCase):
    def test_tooltip_says_how_to_enable(self):
        tip = m.source_tooltip("lmanime", ("animexin", "youtube"))
        self.assertIn("lmanime_url", tip)
        self.assertIn("settings.ini", tip)
        self.assertIn("source = line", tip)
        self.assertIn("Find show", tip)
        self.assertIn("youtube_url", m.source_tooltip("youtube", ()))
        self.assertEqual(m.source_tooltip("lmanime", ("lmanime",)), "")


# ---- offline GUI-engine scan: real Engine.scan / run.site_entries / planner, a fake VPN worker on fixtures ----
EP_PAGES = {"https://animexin.dev/jade-dynasty-season-3-episode-26-end-indonesia-english-sub/": "amx_episode_jd3_e2.html",
            "https://animekhor.org/jade-dynasty-season-3-episode-26-subtitles-english-indonesian/":
                "ak_episode_jd3_e2.html",
            "https://lmanime.com/jade-dynasty-episode-94/": "lm_episode_jd_e94.html",
            "https://animekill.com/jade-dynasty-season-3-episode-26": "akl_episode_ri168.html"}
SERIES = {"animexin": "amx_series_jd3.html", "animekhor": "ak_series_jd3.html", "lmanime": "lm_series_jd.html",
          "animekill": "akl_series_jd3.html"}


class FixtureWorker:
    """series -> the saved series page; pages -> the saved episode page for the S03E26 post of each site (the
    others: 'page not fetched'); site-probe -> every mirror 1920x1080 (all-mirror mode). Counts page requests."""

    def __init__(self, work):
        self.work, self.requests = work, {}

    def _out(self, name, obj):
        with open(os.path.join(self.work, name), "w", encoding="utf-8") as f:
            json.dump(obj, f)

    def __call__(self, env, cmd, *args):
        if cmd == "series":
            kind = args[0]
            heading, posts, _ = MODS[kind].parse_series(fixture(SERIES[kind]))
            self._out(f"{kind}_series.json", {"heading": heading, "posts": [asdict(p) for p in posts],
                                              "requests": 1, "blocked": ""})
        elif cmd == "pages":
            kind = args[0]
            with open(os.path.join(self.work, f"{kind}_pages_in.json"), encoding="utf-8") as f:
                spec = json.load(f)
            urls = spec["urls"][: spec["max"]]
            self.requests[kind] = 1 + len(urls)
            res = {}
            for u in urls:
                if u not in EP_PAGES:
                    res[u] = {"title": "", "mirrors": [], "error": "page not fetched (fixture)"}
                    continue
                page = fixture(EP_PAGES[u])
                ep = (lmanime.expand_servers(page, lambda _u: fixture("lm_server_ri168_v2.html"))
                      if kind == "lmanime" else MODS[kind].parse_episode(page))
                # the saved episode pages are other episodes/shows: keep each post's own title (animekhor and
                # animekill take the page heading as authoritative)
                res[u] = {"title": "", "mirrors": [asdict(x) for x in ep.mirrors], "error": ""}
            self._out(f"{kind}_pages.json", res)
        elif cmd == "site-probe":
            with open(os.path.join(self.work, args[0].rsplit("/", 1)[-1]), encoding="utf-8") as f:
                items = json.load(f)
            out = {}
            for it in items:
                ms = it["mirrors"]
                tried = {x["key"]: {"sizes": [[1920, 1080]], "pass": True, "url": x["ytdlp_url"], "duration": 1300,
                                    "subs_en": False} for x in ms}
                out[it["id"]] = {"mirror": ms[0]["key"], "url": ms[0]["ytdlp_url"], "has_1080": True,
                                 "max_height": 1080, "duration": 1300, "upload_date": "", "subs_en": False,
                                 "tried": tried}
            self._out(args[1].rsplit("/", 1)[-1], out)
        return 0


def fixture_scan(home, kinds=m.SITE_KINDS):
    """-> (ScanResult, engine, FixtureWorker). run.py's module globals are restored afterwards."""
    from gui.engine import Engine
    keep = {k: getattr(run, k) for k in ("HERE", "CACHE", "WORK", "SUBCHECK", "COMPOSE", "worker", "say")}
    try:
        eng = Engine(home)
        fw = FixtureWorker(run.WORK)
        run.worker = fw
        eng._prepare_env = eng.bring_up_vpn = lambda: None
        res = eng.scan(kinds, "jade-dynasty")
        return res, eng, fw
    finally:
        for k, v in keep.items():
            setattr(run, k, v)


class OfflineJadeScan(Tmp):
    def test_lmanime_94_is_s03e26_and_alternatives_listed(self):
        write(self.d, "settings.ini", GENERAL + JADE)
        res, eng, fw = fixture_scan(self.d)
        cfg = eng.cfg
        assert cfg is not None
        self.assertEqual([s.kind for s in cfg.sources], list(JADE_SOURCES))     # v7.22: JADE has no donghuastream_url
        e26 = [it for it in res.items if it.season == 3 and it.episode == 26]
        self.assertEqual(sorted({it.source for it in e26}), sorted(JADE_SOURCES[:-1]))
        lm = [it for it in e26 if it.source == "lmanime"]
        self.assertTrue(lm and all("94" in it.post_url for it in lm), [(it.post_url, it.se) for it in lm])
        self.assertTrue(any(it.status == "new" for it in lm), [(it.status, it.reason) for it in lm])
        akl = [it for it in e26 if it.source == "animekill"]
        self.assertTrue(any(it.status == "new" for it in akl), [(it.status, it.reason) for it in akl])
        groups = dict(m.source_groups(res.items, [res.items.index(it) for it in e26]))
        self.assertIn("lmanime", groups)
        self.assertIn("animekill", groups)
        self.assertFalse(any(it.source == "lmanime" and (it.episode or 0) > 26 for it in res.items if it.season == 3))
        self.assertTrue(all(n <= 40 for n in fw.requests.values()), fw.requests)


if __name__ == "__main__":
    unittest.main()
