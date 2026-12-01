"""v7.5: animekill lists ALL servers of an episode (JSON the page's own script reads), not only the default player.
Fixtures from a real Jade Dynasty S3 E6 page + its server list; no network."""
import json
import os
import sys
import tempfile
import unittest
from dataclasses import asdict
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import run  # noqa: E402
from donghua import planner  # noqa: E402
from donghua import settings as settings_mod  # noqa: E402
from donghua.sources import animekhor, animekill as akl, fetch  # noqa: E402
from gui import model as m  # noqa: E402
from tests.test_v71 import cfg  # noqa: E402

FX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
PRIORITY = ["ok.ru", "dailymotion", "rumble"]


def rd(name):
    with open(os.path.join(FX, name), encoding="utf-8", errors="replace") as f:
        return f.read()


E6, SERVERS = rd("akl_episode_jd3_e6.html"), rd("akl_servers_jd3_e6.json")
API = "https://animekill.com/api/data/parser/jade-dynasty-season-3/6"


def get_ok(url):
    assert url == API, url
    return SERVERS


class ParseServers(unittest.TestCase):
    def test_server_list_url_comes_from_the_page_record(self):
        self.assertEqual(akl.servers_url(E6), API)
        self.assertEqual(akl.servers_url("<html></html>"), "")

    def test_every_server_is_a_mirror_in_page_order(self):
        ep = akl.expand_servers(E6, get_ok)
        self.assertEqual([(x.host, x.index) for x in ep.mirrors],
                         [("dailymotion", 1), ("dailymotion", 2), ("ok.ru", 3), ("rumble", 4), ("emturbovid.com", 5),
                          ("animekhor.upns.live", 6), ("animekhor.p2pstream.vip", 7), ("listeamed.net", 8),
                          ("abyssplayer.com", 9)])
        dm1, dm2, ok, rb = ep.mirrors[:4]
        self.assertNotEqual(dm1.ytdlp_url, dm2.ytdlp_url)                 # two different dailymotion videos
        self.assertEqual(dm1.ytdlp_url, "https://www.dailymotion.com/video/k5B8v8d3C2idN9DlUxu")
        self.assertEqual(ok.ytdlp_url, "https://ok.ru/video/9113742215776")
        self.assertEqual(rb.ytdlp_url, "https://rumble.com/embed/v6tgi6v/")
        self.assertEqual([x.lang for x in ep.mirrors[:4]], ["en", "all", "en", "en"])   # MULTI SUB stays ambiguous
        self.assertIn("English Sub", dm1.label)

    def test_off_hosts_stay_off_and_priority_orders_the_rest(self):
        ep = akl.expand_servers(E6, get_ok)
        self.assertEqual([x.host for x in animekhor.ordered_mirrors(ep.mirrors, PRIORITY)],
                         ["ok.ru", "dailymotion", "dailymotion", "rumble"])    # same-host mirrors keep page order
        usable, why = animekhor.select_mirrors(ep.mirrors, PRIORITY)
        self.assertEqual([(x.host, x.index) for x in usable], [("ok.ru", 3), ("dailymotion", 1), ("rumble", 4)])
        self.assertEqual(why, "")
        usable, _ = animekhor.select_mirrors(ep.mirrors, PRIORITY, accept_ambiguous=True)
        self.assertEqual([(x.host, x.index) for x in usable], [("ok.ru", 3), ("dailymotion", 1), ("rumble", 4),
                                                              ("dailymotion", 2)])   # English first, ambiguous last

    def test_only_the_exact_same_video_is_deduped(self):
        dm = "https://www.dailymotion.com/embed/video/k5B8v8d3C2idN9DlUxu"      # the default player again
        raw = json.dumps({"data": [{"serverName": "x - Dailymotion [ENGLISH]", "decodeUrl": dm},
                                   {"serverName": "x - Dailymotion [ENGLISH]", "decodeUrl": dm + "?autoplay=1"},
                                   {"serverName": "x - Dailymotion [ENGLISH]",
                                    "decodeUrl": "https://www.dailymotion.com/embed/video/other1"}]})
        ep = akl.expand_servers(E6, lambda u: raw)
        self.assertEqual([x.ytdlp_url.rsplit("/", 1)[-1] for x in ep.mirrors], ["k5B8v8d3C2idN9DlUxu", "other1"])

    def test_untrusted_list_is_data_only(self):
        for raw in ("", "not json", "[]", '{"data": "x"}', '{"data": [1, null, {"decodeUrl": 5}, '
                    '{"serverName": "a", "decodeUrl": "javascript:alert(1)"}]}'):
            self.assertEqual(akl.parse_servers(raw), [], raw)
        many = json.dumps({"data": [{"serverName": "r", "decodeUrl": f"https://ok.ru/videoembed/{n}"}
                                    for n in range(1, 60)]})
        self.assertEqual(len(akl.parse_servers(many)), akl.MAX_SERVERS)

    def test_list_failure_keeps_the_default_player_but_budget_and_blocks_propagate(self):
        def bad(url):
            raise fetch.FetchError("HTTP 404")
        self.assertEqual(len(akl.expand_servers(E6, bad).mirrors), 1)
        for exc in (fetch.FetchError("request budget of 40 per run reached"), fetch.SourceBlocked("HTTP 403")):
            def boom(url, exc=exc):
                raise exc
            with self.assertRaises(fetch.FetchError):
                akl.expand_servers(E6, boom)

    def test_old_single_server_fixture_still_parses(self):
        page = rd("akl_episode_ri168.html")
        self.assertEqual(len(akl.parse_episode(page).mirrors), 1)
        self.assertEqual(len(akl.expand_servers(page, lambda u: '{"data": []}').mirrors), 1)


class MirrorKeys(unittest.TestCase):
    def test_numbering_only_where_a_host_repeats(self):
        ms = animekhor.ordered_mirrors(akl.expand_servers(E6, get_ok).mirrors, PRIORITY)
        self.assertEqual(list(run.mirror_keys(ms).values()), ["ok.ru", "dailymotion#1", "dailymotion#2", "rumble"])
        self.assertEqual(run.key_text("dailymotion#2"), "dailymotion #2")


class FakeWorker:
    """series / pages (real animekill.expand_servers on the fixtures) / site-probe (scripted per mirror key)."""

    def __init__(self, work, script):
        self.work, self.script, self.probe_in = work, script, None

    def _out(self, name, obj):
        with open(os.path.join(self.work, name), "w", encoding="utf-8") as f:
            json.dump(obj, f)

    def __call__(self, env, cmd, *args):
        if cmd == "series":
            heading, posts, _ = akl.parse_series(rd("akl_series_jd3.html"))
            self._out("animekill_series.json", {"heading": heading, "posts": [asdict(p) for p in posts],
                                                "requests": 1, "blocked": ""})
        elif cmd == "pages":
            with open(os.path.join(self.work, "animekill_pages_in.json"), encoding="utf-8") as f:
                spec = json.load(f)
            res = {}
            for u in spec["urls"]:
                if u.endswith("-episode-6"):
                    ep = akl.expand_servers(E6, get_ok)
                    res[u] = {"title": ep.title, "mirrors": [asdict(x) for x in ep.mirrors], "error": ""}
                else:
                    res[u] = {"title": "", "mirrors": [], "error": "page not fetched (fixture)"}
            self._out("animekill_pages.json", res)
        elif cmd == "site-probe":
            with open(os.path.join(self.work, "animekill_probe_in.json"), encoding="utf-8") as f:
                self.probe_in = json.load(f)
            res = {}
            for it in self.probe_in:
                tried = {mm["key"]: dict(self.script[mm["key"]], url=mm["ytdlp_url"]) for mm in it["mirrors"]}
                alt_only = {mm["key"]: mm.get("alt_only") for mm in it["mirrors"]}     # the worker never makes these the winner
                win = next((k for k, v in tried.items() if v.get("pass") and not alt_only.get(k)), "")
                res[it["id"]] = {"mirror": win, "url": tried[win]["url"] if win else "", "has_1080": bool(win),
                                 "max_height": 1080 if win else 720, "duration": 1259, "upload_date": "",
                                 "subs_en": False, "tried": tried}
            self._out("animekill_probe.json", res)
        return 0


SCRIPT = {"ok.ru": {"sizes": [[1280, 720]], "pass": False},
          "dailymotion#1": {"error": "Not found."},
          "dailymotion#2": {"sizes": [[1920, 1080]], "pass": True},
          "rumble": {"error": "HTTP Error 403"}}


def scan(script, accept_ambiguous=False):
    src = settings_mod.Source("jade-dynasty", "https://animekill.com/anime/jade-dynasty-season-3", "Jade Dynasty",
                              season=3, kind="animekill")
    work = tempfile.mkdtemp()
    fw = FakeWorker(work, script)
    with mock.patch.object(run, "WORK", work), mock.patch.object(run, "worker", fw), \
            mock.patch.object(run, "say", lambda *a, **k: None):
        entries = run.site_entries({}, "animekill", src, cfg(accept_ambiguous_sub_label=accept_ambiguous),
                                   src.series, lambda *a: False, set(), all_mirrors=True,
                                   wanted={(3, 6): "Episode 6"})
    e6 = next(e for e in entries if e.post_url.endswith("-episode-6"))
    return fw, e6, src


class ProbeAndTree(unittest.TestCase):
    def test_every_usable_mirror_is_probed_and_rows_carry_their_own_reason(self):
        fw, e, src = scan(SCRIPT)
        keys = [mm["key"] for mm in fw.probe_in[0]["mirrors"]]
        self.assertEqual(keys, ["ok.ru", "dailymotion#1", "rumble", "dailymotion#2"])   # English in try order, then the ambiguous one
        self.assertTrue(fw.probe_in[0]["all"])                                  # GUI: keep probing after a pass
        self.assertTrue(fw.probe_in[0]["mirrors"][-1]["alt_only"])              # ambiguous: probed for quality, never the winner
        self.assertIn("dailymotion #1: error: Not found.", e.probe_error)
        rows = planner._mirror_rows(planner.Row(e, "no-info", 3, 6, series="Jade Dynasty"), 3, 6, "Jade Dynasty")
        texts = {(r.entry.mirror_disp or r.entry.mirror): (r.status, r.reason) for r in rows}
        self.assertEqual(texts["ok.ru"][0], "no-1080p")
        self.assertEqual(texts["dailymotion #1"], ("no-info", "skipped: error: Not found"))
        self.assertEqual(texts["rumble"][0], "no-info")
        self.assertEqual(texts["dailymotion #2"][0], "non-english")             # MULTI SUB: listed, never staged
        self.assertIn("locked: ambiguous subs", texts["dailymotion #2"][1])
        self.assertEqual([m.make_item(n, r).mirror for n, r in enumerate(rows)],
                         [r.entry.mirror_disp or r.entry.mirror for r in rows])   # tree row text

    def test_a_passing_second_dailymotion_is_its_own_pickable_row(self):
        script = dict(SCRIPT, **{"dailymotion#1": {"error": "Not found."}, "rumble": {"sizes": [[1920, 1080]], "pass": True}})
        _, e, _ = scan(script)
        self.assertEqual((e.mirror, e.mirror_disp, e.has_1080), ("rumble", "", True))
        rows = planner._mirror_rows(planner.Row(e, "new", 3, 6, series="Jade Dynasty"), 3, 6, "Jade Dynasty")
        by = {r.entry.mirror_disp or r.entry.mirror: r for r in rows}
        self.assertEqual(set(by), {"ok.ru", "dailymotion #1", "dailymotion #2"})

    def test_accepting_ambiguous_labels_probes_dailymotion_2_too(self):
        fw, e, _ = scan(SCRIPT, accept_ambiguous=True)
        self.assertEqual([mm["key"] for mm in fw.probe_in[0]["mirrors"]],
                         ["ok.ru", "dailymotion#1", "rumble", "dailymotion#2"])
        self.assertEqual((e.mirror, e.mirror_disp), ("dailymotion", "dailymotion #2"))   # the pass is #2
        self.assertEqual(planner.Row(e, "new", 3, 6).source_mirror, "animekill/dailymotion #2")
        it = m.make_item(0, planner.Row(e, "new", 3, 6, series="Jade Dynasty"))
        self.assertEqual(it.mirror, "dailymotion #2")


if __name__ == "__main__":
    unittest.main()
