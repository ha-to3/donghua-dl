"""v7.8: TMDB (API + posters) is called DIRECT from the app process - no VPN bring-up, no docker, no leak check.
Site searches (step 3) still bring up the VPN first. Fixtures only; no network."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from donghua import tmdb  # noqa: E402
from gui.engine import Engine, EngineError  # noqa: E402

FX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")
TOKEN = "TOKENSECRET-abc123-xyz"
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def fx(name):
    with open(os.path.join(FX, name), encoding="utf-8") as f:
        return json.load(f)


ROUTES = {"/search/multi": fx("tmdb_search.json"), "/tv/1001": fx("tmdb_tv_1001.json"),
          "/tv/1001/alternative_titles": fx("tmdb_alt_1001.json"),
          **{f"/tv/1001/season/{n}": fx(f"tmdb_season_1001_{n}.json") for n in (1, 2, 3)}}


class Direct(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.eng = Engine(self.tmp.name)
        self.logs = []
        self.eng.log = self.logs.append
        self.paths = []
        p = mock.patch.object(self.eng.run, "read_env_value",
                              side_effect=lambda k: TOKEN if k == "TMDB_READ_TOKEN" else "")
        p.start()
        self.addCleanup(p.stop)

        def get_json(client, path, query=None):
            self.paths.append(path)
            if path not in ROUTES:
                raise tmdb.TmdbError(f"{path}: HTTP 404")
            return ROUTES[path]
        for target, kw in ((mock.patch.object(tmdb.Client, "get_json", get_json), {}),
                           (mock.patch.object(tmdb.Client, "get_poster", lambda *a, **k: False), {})):
            target.start()
            self.addCleanup(target.stop)
        # anything that would touch the VPN / docker must not be reached
        self.forbidden = {}
        for name in ("bring_up_vpn", "_prepare_env", "_compose", "_worker", "_stream", "vpn_probe"):
            self.forbidden[name] = mock.patch.object(self.eng, name, side_effect=AssertionError(name)).start()
        self.addCleanup(mock.patch.stopall)
        self.popen = mock.patch("subprocess.Popen", side_effect=AssertionError("subprocess")).start()

    def test_search_is_direct(self):
        hits = self.eng.tmdb_search("jade dynasty")
        self.assertEqual([h.id for h in hits][:1], [1001])
        self.assertIn("/search/multi", self.paths)
        for m in self.forbidden.values():
            m.assert_not_called()
        self.popen.assert_not_called()
        self.assertTrue(any("direct" in s for s in self.logs))

    def test_show_is_direct_and_cached_without_the_token(self):
        ser = self.eng.tmdb_show(1001)
        self.assertEqual(ser.id, 1001)
        for m in self.forbidden.values():
            m.assert_not_called()
        self.popen.assert_not_called()
        cache = os.path.join(self.eng.run.CACHE, "tmdb", "1001.json")
        self.assertTrue(os.path.isfile(cache))
        self.assertNotIn(TOKEN, open(cache, encoding="utf-8").read())
        self.assertNotIn(TOKEN, "\n".join(self.logs))

    def test_error_text_never_contains_the_token(self):
        with mock.patch.object(tmdb.Client, "get_json", side_effect=tmdb.TmdbError(f"boom {TOKEN}")):
            with self.assertRaises(EngineError) as cm:
                self.eng.tmdb_search("x")
        self.assertNotIn(TOKEN, str(cm.exception))


class Container(unittest.TestCase):
    def test_token_is_not_in_the_container_env(self):
        with tempfile.TemporaryDirectory() as d:
            eng = Engine(d)
            eng.load_config = lambda: None
            os.makedirs(eng.run.CACHE)
            eng.staging = os.path.join(d, "staging")
            eng.cfg = mock.Mock(cookies_file="", min_1080_rule="width_or_height")
            with mock.patch.object(eng.run, "read_env_value", return_value=TOKEN), \
                    mock.patch.object(eng.run, "host_real_ip", return_value="203.0.113.9"):
                for k in tmdb.ENV_KEYS:
                    os.environ.pop(k, None)
                eng._prepare_env()
            self.assertNotIn(TOKEN, "".join(eng.env.values()))
            self.assertFalse([k for k in tmdb.ENV_KEYS if k in eng.env])
            self.assertEqual(eng.env["STAGING_DIR"], eng.staging)

    def test_compose_and_worker_do_not_carry_tmdb(self):
        compose = open(os.path.join(HERE, "docker-compose.yml"), encoding="utf-8").read()
        worker = open(os.path.join(HERE, "container", "worker.py"), encoding="utf-8").read()
        self.assertNotIn("TMDB", compose)
        self.assertNotIn("tmdb", worker.lower())


class Step3(unittest.TestCase):
    def test_site_search_still_brings_up_the_vpn_with_the_leak_check_first(self):
        with tempfile.TemporaryDirectory() as d:
            eng = Engine(d)
            order = []
            eng.load_config = lambda: order.append("config")
            eng._prepare_env = lambda: order.append("env")
            eng.bring_up_vpn = lambda: order.append("vpn+leakcheck")
            eng._find_kind = lambda kind, name, season: (order.append("find:" + kind) or [])
            eng.find_show("Jade Dynasty", 3, kinds=("animexin",))
        self.assertEqual(order, ["config", "env", "vpn+leakcheck", "find:animexin"])

    def test_bring_up_runs_the_leak_guard(self):
        src = open(os.path.join(HERE, "gui", "engine.py"), encoding="utf-8").read()
        body = src[src.index("def bring_up_vpn"):]
        body = body[:body.index("\n    def ", 10)]
        self.assertIn("leak", body.lower())


if __name__ == "__main__":
    unittest.main()
