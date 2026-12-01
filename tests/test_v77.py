"""v7.7: TMDB parsing / auth / secrecy, offset suggestion, key-missing fallback, YouTube-last order, save_pick order.
Fixtures only (tests/fixtures/tmdb_*.json, hand-made from the documented TMDB schema); no network."""
import configparser
import datetime as dt
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from donghua import discovered, settings, tmdb  # noqa: E402

FX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
TOKEN, KEY = "TOKENSECRET-abc123-xyz", "APIKEYSECRET0123456789"


def fx(name):
    with open(os.path.join(FX, name), encoding="utf-8") as f:
        return json.load(f)


def series():
    ser = tmdb.parse_series(fx("tmdb_tv_1001.json"), fx("tmdb_alt_1001.json"))
    for n in (1, 2, 3):
        tmdb.merge_season_json(ser, fx(f"tmdb_season_1001_{n}.json"))
    return ser


class Search(unittest.TestCase):
    def test_hits_donghua_first_films_marked_people_and_nameless_dropped(self):
        hits = tmdb.parse_search(fx("tmdb_search.json"))
        self.assertEqual([h.id for h in hits], [1001, 2200, 1100])
        top = hits[0]
        self.assertEqual((top.name, top.year, top.hint, top.kind), ("Jade Dynasty", "2022", "Chinese animation", "tv"))
        self.assertTrue(hits[2].is_film)
        self.assertEqual(hits[2].hint, "Chinese animated film")
        self.assertIn("FILM", hits[2].line2)

    def test_season_count_from_details(self):
        h = tmdb.parse_search(fx("tmdb_search.json"))[0]
        tmdb.apply_details_to_hit(h, fx("tmdb_tv_1001.json"))
        self.assertEqual(h.seasons, 3)
        self.assertEqual(h.line2, "Chinese animation  \u00b7  3 seasons")

    def test_garbage_is_tolerated(self):
        self.assertEqual(tmdb.parse_search({}), [])
        self.assertEqual(tmdb.parse_search({"results": [None, 5, {"id": "x"}]}), [])
        with self.assertRaises(tmdb.TmdbError):
            tmdb.parse_series({"nope": 1})


class Seasons(unittest.TestCase):
    def test_order_specials_last_and_text(self):
        ser = series()
        self.assertEqual([s.number for s in ser.seasons], [1, 2, 3, 0])
        txt = [tmdb.season_text(s) for s in ser.seasons]
        self.assertEqual(txt[0], "Season 1   26 eps   2022-10 -> 2023-04   finished")
        self.assertEqual(txt[1], "Season 2   20 eps   2023-06 -> 2023-10   finished")
        self.assertEqual(txt[2], "Season 3   26 eps   2024-04 -> 2024-09   finished")
        self.assertEqual(txt[3], "Season 0   4 eps   specials")

    def test_airing_flag(self):
        ser = series()
        tmdb.mark_airing(ser, today=dt.date(2024, 6, 1))            # season 3 still has future episodes
        self.assertTrue(ser.seasons[2].airing and not ser.seasons[0].airing and not ser.seasons[3].airing)
        self.assertTrue(tmdb.season_text(ser.seasons[2]).endswith("airing"))

    def test_offset_is_sum_of_earlier_regular_seasons_without_specials(self):
        ser = series()
        self.assertEqual(tmdb.suggest_offset(ser, 1), 0)
        self.assertEqual(tmdb.suggest_offset(ser, 2), -26)
        self.assertEqual(tmdb.suggest_offset(ser, 3), -46)          # 26 + 20; the 4 specials never count
        self.assertEqual(tmdb.suggest_offset(ser, 0), 0)

    def test_episode_names(self):
        ser = series()
        self.assertEqual(tmdb.episode_names(ser, 3)[5], "Episode 5: Title 3-5")
        self.assertEqual(tmdb.episode_names(ser, 9), {})

    def test_series_json_roundtrip(self):
        ser = series()
        back = tmdb.series_from_json(json.loads(json.dumps(tmdb.series_to_json(ser))))
        self.assertEqual(tmdb.series_to_json(back), tmdb.series_to_json(ser))


class Titles(unittest.TestCase):
    def test_candidates_main_first_then_original_and_alternatives_deduped(self):
        ser = series()
        self.assertEqual(tmdb.title_candidates(ser), ["Jade Dynasty", "\u8bdb\u4ed9", "Zhu Xian", "Zhu Xian Season 2"])
        self.assertEqual(tmdb.title_candidates(ser, cap=2), ["Jade Dynasty", "\u8bdb\u4ed9"])


class Auth(unittest.TestCase):
    def test_token_is_a_bearer_header_and_preferred(self):
        creds = tmdb.credentials({"TMDB_READ_TOKEN": f'"{TOKEN}"', "TMDB_API_KEY": KEY})
        url, headers = tmdb.build_request("/search/multi", {"query": "jade dynasty"}, creds)
        self.assertEqual(headers["Authorization"], "Bearer " + TOKEN)
        self.assertNotIn("api_key", url)
        self.assertEqual(urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["query"], ["jade dynasty"])

    def test_api_key_goes_in_the_query_only(self):
        creds = tmdb.credentials({"TMDB_API_KEY": KEY})
        url, headers = tmdb.build_request("/tv/1001", None, creds)
        self.assertEqual(urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["api_key"], [KEY])
        self.assertNotIn("Authorization", headers)

    def test_no_key(self):
        creds = tmdb.credentials({})
        self.assertFalse(tmdb.has_credentials(creds))
        with self.assertRaises(tmdb.TmdbError) as cm:
            tmdb.build_request("/tv/1", None, creds)
        self.assertIn("TMDB key missing", str(cm.exception))
        self.assertIn("TMDB_API_KEY", tmdb.MISSING_TEXT)
        self.assertIn("Using manual season", tmdb.MISSING_TEXT)

    def test_bad_path_refused(self):
        with self.assertRaises(tmdb.TmdbError):
            tmdb.build_request("/../x", None, tmdb.credentials({"TMDB_API_KEY": KEY}))

    def test_key_never_in_any_log_line_or_error(self):
        lines = []

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def opener(req, timeout=0):
            if "/tv/9" in req.full_url:
                raise OSError("boom " + req.full_url + " " + str(req.headers))
            return Resp(json.dumps(fx("tmdb_search.json")).encode())

        for env in ({"TMDB_READ_TOKEN": TOKEN}, {"TMDB_API_KEY": KEY}):
            creds = tmdb.credentials(env)
            c = tmdb.Client(creds, log=lines.append, delay=0, opener=opener, sleep=lambda s: None)
            c.get_json("/search/multi", {"query": "x"})
            with self.assertRaises(tmdb.TmdbError) as cm:
                c.get_json("/tv/9")
            lines.append(str(cm.exception))
            lines.append(tmdb.scrub("url https://x/?q=1 " + (f"api_key={KEY} " if "TMDB_API_KEY" in env else "") + (f"Bearer {TOKEN}" if "TMDB_READ_TOKEN" in env else ""), creds))
        blob = "\n".join(lines)
        self.assertNotIn(TOKEN, blob)
        self.assertNotIn(KEY, blob)
        self.assertIn("[tmdb] GET /search/multi", blob)

    def test_requests_are_spaced(self):
        sleeps = []
        c = tmdb.Client(tmdb.credentials({"TMDB_API_KEY": KEY}), log=lambda s: None, delay=1.5,
                        opener=lambda req, timeout=0: io.BytesIO(b"{}"), sleep=sleeps.append)
        c.get_json("/a")
        c.get_json("/b")
        self.assertTrue(len(sleeps) == 1 and 0 < sleeps[0] <= 1.5)

    def test_poster_path_is_validated_and_failure_is_soft(self):
        c = tmdb.Client(tmdb.credentials({"TMDB_API_KEY": KEY}), log=lambda s: None, delay=0,
                        opener=lambda req, timeout=0: (_ for _ in ()).throw(OSError("down")), sleep=lambda s: None)
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(c.get_poster("/../../etc/passwd", os.path.join(d, "a.jpg")))
            self.assertFalse(c.get_poster("/ok123.jpg", os.path.join(d, "a.jpg")))


class Jobs(unittest.TestCase):
    def client(self, calls):
        routes = {"/search/multi": fx("tmdb_search.json"), "/tv/1001": fx("tmdb_tv_1001.json"),
                  "/tv/1001/alternative_titles": fx("tmdb_alt_1001.json"),
                  **{f"/tv/1001/season/{n}": fx(f"tmdb_season_1001_{n}.json") for n in (1, 2, 3)}}

        class C(tmdb.Client):
            def get_json(self, path, query=None):
                calls.append(path)
                if path not in routes:
                    raise tmdb.TmdbError(f"{path}: HTTP 404")
                return routes[path]

            def get_poster(self, p, dest):
                return False                                  # image fetch failed: text only
        return C(tmdb.credentials({"TMDB_API_KEY": KEY}), log=lambda s: None)

    def test_run_find_survives_failing_details_and_posters(self):
        calls = []
        with tempfile.TemporaryDirectory() as d:
            res = tmdb.run_find(self.client(calls), "jade dynasty", d)
        ids = [h["id"] for h in res["hits"]]
        self.assertEqual(ids, [1001, 2200, 1100])
        self.assertEqual(res["hits"][0]["seasons"], 3)
        self.assertEqual(res["hits"][0]["poster_file"], "")
        self.assertIsNone(res["hits"][2]["seasons"])
        self.assertIn("/tv/1001", calls)

    def test_run_show(self):
        calls = []
        res = tmdb.run_show(self.client(calls), 1001)
        ser = tmdb.series_from_json(res)
        self.assertEqual(tmdb.suggest_offset(ser, 3), -46)
        self.assertEqual(ser.alt_titles[0], "Zhu Xian")
        self.assertEqual(calls.count("/tv/1001/season/1"), 1)


class KeyMissing(unittest.TestCase):
    def test_engine_without_key_raises_the_missing_text(self):
        """v7.8: the key check is in the app process (the worker commands are gone)."""
        from unittest import mock
        from gui.engine import Engine, EngineError
        with tempfile.TemporaryDirectory() as d:
            eng = Engine(d)
            with mock.patch.object(eng.run, "read_env_value", return_value=""), \
                    mock.patch.dict(os.environ, {}, clear=False):
                for k in tmdb.ENV_KEYS:
                    os.environ.pop(k, None)
                self.assertFalse(eng.tmdb_available())
                with self.assertRaises(EngineError) as cm:
                    eng.tmdb_search("x")
        self.assertIn("TMDB key missing", str(cm.exception))


INI = """[general]
[source:demo]
series = Demo
default_season = 2
{extra}
"""


def load(extra, discovered_text=""):
    with tempfile.TemporaryDirectory() as d:
        ini = os.path.join(d, "settings.ini")
        open(ini, "w", encoding="utf-8").write(INI.format(extra=extra))
        disc = os.path.join(d, "shows_discovered.ini")
        if discovered_text:
            open(disc, "w", encoding="utf-8").write(discovered_text)
        return settings.load(ini, disc) if "discovered" in settings.load.__code__.co_varnames else settings.load(ini)


class Order(unittest.TestCase):
    def kinds(self, extra):
        return [s.kind for s in load(extra).sources]

    def test_default_order_youtube_last_whatever_the_key_order(self):
        extra = ("youtube_url = https://www.youtube.com/playlist?list=PL1\nanimekill_url = https://animekill.com/a/\n"
                 "lmanime_url = https://lmanime.com/a/\nanimexin_url = https://animexin.dev/a/\n"
                 "animekhor_url = https://animekhor.org/anime/a/\n")
        self.assertEqual(self.kinds(extra), ["animexin", "animekhor", "lmanime", "animekill", "youtube"])

    def test_default_with_search_spec(self):
        self.assertEqual(self.kinds("youtube_search = Demo\nanimexin_url = https://animexin.dev/a/\n"),
                         ["animexin", "youtube"])

    def test_explicit_source_line_is_respected(self):
        extra = ("source = youtube, animexin\nyoutube_url = https://www.youtube.com/playlist?list=PL1\n"
                 "animexin_url = https://animexin.dev/a/\n")
        self.assertEqual(self.kinds(extra), ["youtube", "animexin"])

    def test_tmdb_id_is_read(self):
        s = load("animexin_url = https://animexin.dev/a/\ntmdb_id = 1001\n")
        self.assertEqual(s.sources[0].tmdb_id, 1001)


class SavePick(unittest.TestCase):
    def test_writes_source_order_youtube_last_tmdb_id_and_offset(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "shows_discovered.ini")
            sec = discovered.save_pick(p, "Jade Dynasty", 3, {"youtube": True, "lmanime": "https://lmanime.com/anime/jd/",
                                                              "animexin": "https://animexin.dev/jd/"},
                                       {"lmanime": -46}, tmdb_id=1001)
            cp = configparser.ConfigParser(interpolation=None)
            cp.read(p, encoding="utf-8")
            c = cp[sec]
            self.assertEqual(c["source"], "animexin, lmanime, youtube")
            self.assertEqual((c["tmdb_id"], c["lmanime_episode_offset"], c["series"]), ("1001", "-46", "Jade Dynasty"))

    def test_later_site_pick_keeps_youtube_last(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "shows_discovered.ini")
            discovered.save_pick(p, "Demo", 1, {"youtube": True})
            sec = discovered.save_pick(p, "Demo", 1, {"animekill": "https://animekill.com/a/"})
            cp = configparser.ConfigParser(interpolation=None)
            cp.read(p, encoding="utf-8")
            self.assertEqual(cp[sec]["source"], "animekill, youtube")


if __name__ == "__main__":
    unittest.main()


class YoutubeLastPick(unittest.TestCase):
    """Per episode the default pick is the first usable source in try order; YouTube only when no site is usable."""

    def plan(self, site_status):
        from donghua import planner
        from gui import model as m
        claimed, items = {}, []
        for kind in ("animexin", "animekhor", "lmanime", "animekill", "youtube"):
            status = site_status.get(kind, "new")
            e = planner.Entry(f"{kind}1", "Ep 1", 1300.0, source=kind, mirror="" if kind == "youtube" else "ok.ru",
                              has_1080=status == "new", max_height=1080 if status == "new" else 720)
            rows = [planner.Row(e, status, 1, 1, series="Demo")]
            planner.mark_alternatives(rows, "Demo", kind, claimed)
            items += [m.make_item(len(items) + i, r) for i, r in enumerate(rows)]
        m.default_picks(items)
        return [(i.source, i.ticked) for i in items]

    def test_site_wins_when_usable(self):
        got = dict(self.plan({}))
        self.assertTrue(got["animexin"])
        self.assertFalse(got["youtube"])

    def test_next_site_before_youtube(self):
        got = dict(self.plan({"animexin": "no-1080p", "animekhor": "no-1080p"}))
        self.assertEqual([k for k, v in got.items() if v], ["lmanime"])

    def test_youtube_only_when_no_site_is_usable(self):
        got = dict(self.plan({k: "no-1080p" for k in ("animexin", "animekhor", "lmanime", "animekill")}))
        self.assertEqual([k for k, v in got.items() if v], ["youtube"])
