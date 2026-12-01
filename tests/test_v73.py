"""v7.3: posts whose number + offset falls outside the target season (episode < 1, or another season) get no
plan/tree row at all and one summary line per source ("lmanime: 68 posts outside S3 ignored"), for every site
source, in the CLI and the GUI engine alike; episode pages cut off by the request budget are reported per source
("lmanime: N episode pages not fetched: request budget (40)"); the budget is [general] request_budget.
Offline: fixture pages and a fake VPN worker, no network."""
import io
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import run  # noqa: E402
from donghua import planner, settings as settings_mod  # noqa: E402
from gui import model as m  # noqa: E402
from tests.test_v72 import JADE, JADE_SOURCES, MODS, SERIES, FixtureWorker, fixture, write  # noqa: E402

JADE_SITES = JADE_SOURCES[:-1]      # v7.22: the four site sources of the JADE section (no donghuastream_url in it)

GENERAL = """[general]
staging_dir = staging
sonarr_url =
"""
# every site source gets an offset that maps its first posts below episode 1 (lmanime: 68 + 5)
ALL_SHIFTED = JADE.replace("lmanime_episode_offset = -68", "lmanime_episode_offset = -73\n"
                           "animexin_episode_offset = -5\nanimekhor_episode_offset = -5\n"
                           "animekill_episode_offset = -5")
RUN_GLOBALS = ("HERE", "CACHE", "WORK", "SUBCHECK", "COMPOSE", "worker", "say")


class BudgetWorker(FixtureWorker):
    """FixtureWorker whose `pages` answers like the real worker's budgeted Fetcher: every URL beyond spec["max"]
    gets the Fetcher's 'request budget of N per run reached' error. Records the page URLs asked for."""

    def __init__(self, work):
        super().__init__(work)
        self.asked, self.cut = {}, {}

    def __call__(self, env, cmd, *args):
        rc = super().__call__(env, cmd, *args)
        if cmd == "pages":
            kind = args[0]
            with open(os.path.join(self.work, f"{kind}_pages_in.json"), encoding="utf-8") as f:
                spec = json.load(f)
            path = os.path.join(self.work, f"{kind}_pages.json")
            with open(path, encoding="utf-8") as f:
                res = json.load(f)
            for u in spec["urls"][spec["max"]:]:
                res[u] = {"title": "", "mirrors": [], "error": f"request budget of {spec['max']} per run reached"}
            with open(path, "w", encoding="utf-8") as f:
                json.dump(res, f)
            self.asked[kind] = list(spec["urls"])
            self.cut[kind] = max(0, len(spec["urls"]) - spec["max"])
        return rc


def posts_of(kind):
    _, posts, _ = MODS[kind].parse_series(fixture(SERIES[kind]))
    return posts


def ep(p):
    """Parsed episode number of a single-episode post (None for compilations / extras)."""
    c = MODS["animekhor"].classify_post(p.title)
    return c.episode if c.kind == "episode" else None


def outside(p, offset, season=3):
    """Would this post map outside S<season> (episode + offset < 1, or a title naming another season)?"""
    c = MODS["animekhor"].classify_post(p.title)
    if c.kind != "episode":
        return False
    return (c.season if c.season is not None else season) != season or (c.episode or 0) + offset < 1


def gui_scan(home, worker_cls=FixtureWorker, kinds=m.SITE_KINDS):
    """-> (ScanResult, engine, worker); run.py's module globals are restored afterwards."""
    from gui.engine import Engine
    keep = {k: getattr(run, k) for k in RUN_GLOBALS}
    try:
        eng = Engine(home)
        fw = worker_cls(run.WORK)
        run.worker = fw
        eng._prepare_env = eng.bring_up_vpn = lambda: None
        logs = []
        eng.log = lambda msg: logs.append(msg)
        res = eng.scan(kinds, "jade-dynasty")
        return res, eng, fw, logs
    finally:
        for k, v in keep.items():
            setattr(run, k, v)


def cli_scan(home, worker_cls=FixtureWorker, source="animexin,animekhor,lmanime,animekill"):
    """run.main --dry-run offline: fake worker, no compose, no IP lookup. -> (exit code, output text, worker)."""
    keep = {k: getattr(run, k) for k in RUN_GLOBALS}
    cache = os.path.join(home, "cache")
    work = os.path.join(cache, "work")
    os.makedirs(work, exist_ok=True)
    fw = worker_cls(work)
    out = []
    try:
        run.HERE, run.CACHE, run.WORK, run.SUBCHECK = home, cache, work, os.path.join(cache, "subcheck")
        run.worker = fw
        run.say = lambda msg="": out.append(str(msg))
        argv = ["run.py", "--settings", os.path.join(home, "settings.ini"), "--dry-run", "--source", source]
        with mock.patch.object(sys, "argv", argv), mock.patch.object(run, "compose", lambda *a, **k: 0), \
                mock.patch.object(run, "running_now", lambda names: set()), \
                mock.patch.object(run, "host_real_ip", lambda: "198.51.100.7"), \
                mock.patch.object(run, "read_env_value", lambda name: ""), redirect_stdout(io.StringIO()):
            rc = run.main()
    finally:
        for k, v in keep.items():
            setattr(run, k, v)
    return rc, "\n".join(out), fw


class Tmp(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        write(self.d, ".env", "")


class OutOfSeasonGui(Tmp):
    def test_jade_no_rows_below_one_and_one_line_for_lmanime(self):
        """The v7.2 anomaly: lmanime absolute 1..68 became 68 unmatched rows S03E-67..S03E00."""
        write(self.d, "settings.ini", GENERAL + JADE)
        res, eng, _, logs = gui_scan(self.d)
        bad = [(it.source, it.season, it.episode) for it in res.items
               if it.episode is not None and (it.episode < 1 or it.season != 3)]
        self.assertEqual(bad, [])
        lm = [p for p in posts_of("lmanime") if ep(p) is not None and ep(p) <= 68]
        self.assertEqual(len(lm), 68)
        line = "lmanime: 68 posts outside S3 ignored"
        self.assertIn(line, logs)
        self.assertIn(line, eng.scan_notes)
        self.assertEqual(sum("lmanime: " in n and "outside" in n for n in eng.scan_notes), 1)   # one per source
        # one line per source with posts outside S3, nothing for the others (animekill lists an "Episode 0")
        want = {k: sum(outside(p, -68 if k == "lmanime" else 0) for p in posts_of(k)) for k in JADE_SITES}
        self.assertEqual(sorted(n for n in eng.scan_notes if "outside" in n),
                         sorted(f"{k}: {n} {'post' if n == 1 else 'posts'} outside S3 ignored"
                                for k, n in want.items() if n))
        self.assertTrue(any(it.source == "lmanime" and it.episode == 26 for it in res.items))  # in-season kept

    def test_every_site_source_drops_out_of_range_offsets(self):
        write(self.d, "settings.ini", GENERAL + ALL_SHIFTED)
        res, eng, _, _ = gui_scan(self.d)
        self.assertEqual([(it.source, it.episode) for it in res.items if it.episode is not None and it.episode < 1],
                         [])
        offs = {"animexin": -5, "animekhor": -5, "lmanime": -73, "animekill": -5}
        for kind in JADE_SITES:
            n = sum(1 for p in posts_of(kind) if outside(p, offs[kind]))
            self.assertGreater(n, 0, kind)
            self.assertIn(f"{kind}: {n} {'post' if n == 1 else 'posts'} outside S3 ignored", eng.scan_notes, kind)


class OutOfSeasonCli(Tmp):
    def test_cli_plan_has_no_rows_below_one_and_logs_the_line(self):
        write(self.d, "settings.ini", GENERAL.replace("staging_dir = staging", "staging_dir = " +
                                                      os.path.join(self.d, "staging").replace("\\", "/")) + JADE)
        rc, out, _ = cli_scan(self.d)
        self.assertEqual(rc, 0, out[-2000:])
        self.assertFalse(re.search(r"S03E(-\d+|00)\b", out), re.findall(r".*S03E(?:-\d+|00)\b.*", out)[:3])
        self.assertIn("lmanime: 68 posts outside S3 ignored", out)
        self.assertIn("S03E26", out)


class PlannerTargetSeason(unittest.TestCase):
    def entry(self, i, title, source="animexin"):
        return planner.Entry(f"p{i}", title, 1300, i, source=source, post_url=f"https://x/{i}/", has_1080=True,
                             max_height=1080)

    def test_other_season_and_below_one_ignored_for_each_site_kind(self):
        for kind in settings_mod.SITE_KINDS:
            es = [self.entry(1, "Show Season 2 Episode 5", kind), self.entry(2, "Show Episode 3", kind),
                  self.entry(3, "Show Episode 9", kind)]
            ignored = []
            rows = planner.build_plan(es, series="Show", default_season=3, episode_offset=-4, target_season=3,
                                      ignored=ignored)
            self.assertEqual([(r.season, r.episode) for r in rows if r.episode is not None], [(3, 5)], kind)
            self.assertEqual(sorted(e.id for e in ignored), ["p1", "p2"], kind)
        self.assertEqual(planner.out_of_season_note("lmanime", 68, 3), "lmanime: 68 posts outside S3 ignored")
        self.assertEqual(planner.out_of_season_note("lmanime", 0, 3), "")

    def test_no_row_below_one_even_without_target_season(self):
        rows = planner.build_plan([self.entry(1, "Show season 3 EP01", "youtube")], series="Show",
                                  default_season=3, episode_offset=-1)
        self.assertEqual([r for r in rows if r.episode is not None and r.episode < 1], [])


class BudgetLine(Tmp):
    def test_gui_scan_reports_pages_cut_by_budget_per_source(self):
        write(self.d, "settings.ini", GENERAL + "request_budget = 10\n" + JADE)
        res, eng, fw, logs = gui_scan(self.d, BudgetWorker)
        self.assertEqual(eng.cfg.max_page_requests, 10)
        self.assertGreater(fw.cut.get("lmanime", 0), 0)
        for kind, n in fw.cut.items():
            if n:
                line = f"{kind}: {n} episode {'page' if n == 1 else 'pages'} not fetched: request budget (10)"
                self.assertIn(line, eng.scan_notes)
                self.assertIn("    " + line, logs)
        cut = [it for it in res.items if "request budget (10)" in (it.reason or "")]
        self.assertTrue(cut)

    def test_no_request_spent_on_out_of_season_posts(self):
        write(self.d, "settings.ini", GENERAL + "request_budget = 10\n" + ALL_SHIFTED)
        _, _, fw, _ = gui_scan(self.d, BudgetWorker)
        offs = {"animexin": -5, "animekhor": -5, "lmanime": -73, "animekill": -5}
        for kind, urls in fw.asked.items():
            outside_urls = {p.url for p in posts_of(kind) if outside(p, offs[kind]) or ep(p) is None}
            self.assertFalse(set(urls) & outside_urls, kind)

    def test_cli_summary_has_the_budget_line(self):
        write(self.d, "settings.ini", GENERAL.replace("staging_dir = staging", "staging_dir = " +
                                                      os.path.join(self.d, "staging").replace("\\", "/"))
              + "request_budget = 10\n" + JADE)
        rc, out, fw = cli_scan(self.d, BudgetWorker, source="lmanime")
        n = fw.cut["lmanime"]
        self.assertGreater(n, 0)
        self.assertIn(f"  lmanime: {n} episode pages not fetched: request budget (10)", out.splitlines())

    def test_status_text_appends_notes(self):
        self.assertEqual(m.scan_finished_text("Scan finished.", ["lmanime: 3 episode pages not fetched: request "
                                                                 "budget (40)"]),
                         "Scan finished. lmanime: 3 episode pages not fetched: request budget (40).")
        self.assertEqual(m.scan_finished_text("Scan finished."), "Scan finished.")


class RequestBudgetKey(Tmp):
    def load(self, general_extra):
        return settings_mod.load(write(self.d, "settings.ini", GENERAL + general_extra + JADE),
                                 discovered=os.path.join(self.d, "none.ini"))

    def test_request_budget_key(self):
        self.assertEqual(self.load("").max_page_requests, 40)
        self.assertEqual(self.load("request_budget = 25\n").max_page_requests, 25)
        self.assertEqual(self.load("max_page_requests = 30\n").max_page_requests, 30)             # older key
        self.assertEqual(self.load("max_page_requests = 30\nrequest_budget = 12\n").max_page_requests, 12)

    def test_documented(self):
        with open(os.path.join(os.path.dirname(HERE), "README.md"), encoding="utf-8") as f:
            self.assertIn("request_budget", f.read())


if __name__ == "__main__":
    unittest.main()
