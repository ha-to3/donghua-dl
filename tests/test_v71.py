"""v7.1 QA fixes: site posts filtered to the target season / wanted episodes BEFORE any page fetch (request
counter on fixtures), deduped reason text, every painted colour pair >= 4.5:1, default pick = first usable."""
import json
import os
import re
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import run  # noqa: E402
from dataclasses import asdict  # noqa: E402
from donghua import planner, settings as settings_mod  # noqa: E402
from donghua.sources import animekhor, animekill, animexin, lmanime  # noqa: E402
from gui import model as m  # noqa: E402

FIX = os.path.join(HERE, "fixtures")
MODS = {"lmanime": lmanime, "animexin": animexin, "animekhor": animekhor, "animekill": animekill}


def fixture(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as f:
        return f.read()


def cfg(**kw):
    base = dict(staging_dir="", sonarr_url="", min_minutes=8, max_minutes=35, height=1080, allow_fallback=False,
                subtitles=True, cookies_file="")
    base.update(kw)
    return settings_mod.Settings(**base)


class FakeWorker:
    """Stands in for the VPN worker: `series` serves a saved series page, `pages` only COUNTS the episode page
    requests it is asked for (no network) and returns nothing, so every fetched id ends 'page not fetched'."""

    def __init__(self, work, kind, page):
        self.work, self.kind, self.page, self.page_urls = work, kind, page, []

    def __call__(self, env, cmd, *args):
        if cmd == "series":
            heading, posts, _ = MODS[self.kind].parse_series(self.page)
            with open(os.path.join(self.work, f"{self.kind}_series.json"), "w", encoding="utf-8") as f:
                json.dump({"heading": heading, "posts": [asdict(p) for p in posts], "requests": 1, "blocked": ""}, f)
        elif cmd == "pages":
            with open(os.path.join(self.work, f"{self.kind}_pages_in.json"), encoding="utf-8") as f:
                spec = json.load(f)
            self.page_urls += spec["urls"][: spec["max"]]          # what the budgeted fetcher would request
            with open(os.path.join(self.work, f"{self.kind}_pages.json"), "w", encoding="utf-8") as f:
                json.dump({}, f)
        return 0


def site_run(kind, page, src, wanted, done=(), claimed=(), budget=40):
    """-> (FakeWorker, entries) of one run.site_entries call with a request counter."""
    work = tempfile.mkdtemp()
    fw = FakeWorker(work, kind, page)
    done_set = set(done)

    def skip(series, s, e, vid):
        return (s, e) in done_set

    later = (lambda series, s, e: (s, e) in set(claimed)) if claimed else None
    extra = {} if wanted is None and later is None else {"wanted": wanted, "later": later}
    with mock.patch.object(run, "WORK", work), mock.patch.object(run, "worker", fw), \
            mock.patch.object(run, "say", lambda *a, **k: None):
        entries = run.site_entries({}, kind, src, cfg(max_page_requests=budget), src.series, skip, set(), **extra)
    return fw, entries


def ep_of(url, offset=0):
    n = re.search(r"episode-(\d+)", url)
    return int(n.group(1)) + offset if n else None


def sonarr(season, eps):
    return {(season, e): f"Episode {e}" for e in eps}


class SeasonFilterBeforeFetch(unittest.TestCase):
    """QA v7 blocking: lmanime (absolute numbering, episode_offset -68) spent the 40-request budget on
    episodes 1..68 (S03E<1) oldest-first and never reached S03E05/06/13/17."""

    def test_lmanime_fetches_only_season_3_and_needed_first(self):
        src = settings_mod.Source("jade-dynasty", "https://lmanime.com/jade-dynasty/", "Jade Dynasty", season=3,
                                  episode_offset=-68, kind="lmanime")
        page = fixture("lm_series_jd.html")
        _, posts, _ = lmanime.parse_series(page)
        self.assertGreater(len(posts), 40)                                    # more posts than the budget
        done = {(3, e) for e in (1, 2, 20)}                                   # staged / in history
        fw, entries = site_run("lmanime", page, src, sonarr(3, range(1, 27)), done=done)
        eps = [ep_of(u, -68) for u in fw.page_urls]
        self.assertTrue(fw.page_urls)
        self.assertTrue(all(e is not None and 1 <= e <= 26 for e in eps), eps)  # nothing outside S3
        self.assertFalse(set(eps) & {1, 2, 20})                               # done ones never fetched
        self.assertLessEqual(len(fw.page_urls), 39)                           # fits the budget (40 - series page)
        for e in (5, 6, 13, 17):                                              # the QA misses are now fetched
            self.assertIn(e, eps)
        self.assertEqual(eps, sorted(eps))                                    # needed episodes in S/E order
        self.assertEqual(len(entries), len(posts))                            # every post still listed

    def test_qa_repro_no_sonarr_list_counts_requests(self):
        """Exactly the QA call shape (no wanted list passed): the season / >= 1 filter alone keeps the budget
        on S03 - 26 page requests at most, none for absolute episodes 1..68."""
        src = settings_mod.Source("jade-dynasty", "https://lmanime.com/jade-dynasty/", "Jade Dynasty", season=3,
                                  episode_offset=-68, kind="lmanime")
        fw, _ = site_run("lmanime", fixture("lm_series_jd.html"), src, None)
        eps = [ep_of(u, -68) for u in fw.page_urls]
        self.assertTrue(eps)
        self.assertLessEqual(len(eps), 26)
        self.assertTrue(all(e is not None and e >= 1 for e in eps), eps[:10])

    def test_claimed_episodes_are_fetched_last(self):
        src = settings_mod.Source("jade-dynasty", "https://lmanime.com/jade-dynasty/", "Jade Dynasty", season=3,
                                  episode_offset=-68, kind="lmanime")
        fw, _ = site_run("lmanime", fixture("lm_series_jd.html"), src, sonarr(3, range(1, 27)),
                         claimed={(3, e) for e in range(1, 20)})
        eps = [ep_of(u, -68) for u in fw.page_urls]
        first_claimed = next(n for n, e in enumerate(eps) if e < 20)
        self.assertTrue(all(e >= 20 for e in eps[:first_claimed]) and first_claimed > 0, eps)

    def test_tight_budget_goes_to_uncovered_episodes(self):
        src = settings_mod.Source("jade-dynasty", "https://lmanime.com/jade-dynasty/", "Jade Dynasty", season=3,
                                  episode_offset=-68, kind="lmanime")
        fw, _ = site_run("lmanime", fixture("lm_series_jd.html"), src, sonarr(3, range(1, 27)),
                         claimed={(3, e) for e in range(1, 23)}, budget=5)
        eps = [ep_of(u, -68) for u in fw.page_urls]
        self.assertEqual(len(eps), 4)
        self.assertTrue(all(e >= 23 for e in eps), eps)

    def test_same_filter_for_every_site_source(self):
        cases = (("animexin", "amx_series_jd3.html", "https://animexin.dev/anime/jade-dynasty-season-3/"),
                 ("animekhor", "ak_series_jd3.html", "https://animekhor.org/anime/jade-dynasty-season-3/"),
                 ("animekill", "akl_series_jd3.html", "https://animekill.com/anime/jade-dynasty-season-3"))
        for kind, fx, url in cases:
            with self.subTest(kind=kind):
                src = settings_mod.Source("jade-dynasty", url, "Jade Dynasty", season=3, kind=kind)
                wanted = sonarr(3, range(20, 27))                              # Sonarr only knows E20-E26 here
                fw, _ = site_run(kind, fixture(fx), src, wanted, done={(3, 26)})
                eps = [ep_of(u) for u in fw.page_urls]
                self.assertTrue(eps, kind)
                self.assertTrue(all(e in range(20, 26) for e in eps), (kind, eps))
                self.assertFalse(any("/api/" in u or "/_next/" in u for u in fw.page_urls))

    def test_other_season_is_not_fetched(self):
        src = settings_mod.Source("jade-dynasty", "https://animexin.dev/anime/jade-dynasty-season-3/",
                                  "Jade Dynasty", season=3, season_offset=1, kind="animexin")   # maps to S04
        fw, _ = site_run("animexin", fixture("amx_series_jd3.html"), src, sonarr(3, range(1, 27)))
        self.assertEqual(fw.page_urls, [])

    def test_ids_to_probe_filters_numbers_below_one(self):
        es = [planner.Entry(f"e{n}", f"Jade Dynasty Episode {n}", None, n, source="lmanime") for n in (1, 68, 69, 94)]
        ids = planner.ids_to_probe(es, 3, 0, -68, 8, 35, lambda *a: False, "Jade Dynasty", season=3)
        self.assertEqual(ids, ["e69", "e94"])


class ReasonDedupe(unittest.TestCase):
    def item(self, status, reason):
        return m.PlanItem(0, "JD", 3, 1, "lmanime", "ok.ru", "-", status, reason=reason)

    def test_no_reason_type_repeats_its_label(self):
        for status, label in m.SKIP_LABELS.items():
            core = label.split(":", 1)[-1].strip()
            for reason in (core, core.upper(), label, f"  {core} "):
                with self.subTest(status=status, reason=reason):
                    self.assertEqual(m.row_status_text(self.item(status, reason)), label)

    def test_qa_case_and_extensions(self):
        self.assertEqual(m.row_status_text(self.item("non-english", "ambiguous subs")), "skipped: ambiguous subs")
        self.assertEqual(m.row_status_text(self.item("no-1080p", "no 1080p - only 720p")),
                         "skipped: no 1080p - only 720p")
        self.assertEqual(m.row_status_text(self.item("no-info", "ok.ru: error: Not found")),
                         "skipped: no info - ok.ru: error: Not found")
        self.assertEqual(m.row_status_text(self.item("unmatched", "no such episode in Sonarr")),
                         "skipped: not in Sonarr - no such episode in Sonarr")


class ContrastAllPairs(unittest.TestCase):
    def test_every_painted_pair_is_readable(self):
        labels = set()
        for name, t in m.THEMES.items():
            for label, fg, bg in m.contrast_pairs(t):
                labels.add(label)
                with self.subTest(theme=name, pair=label):
                    self.assertGreaterEqual(m.contrast(fg, bg), 4.5, (name, label, round(m.contrast(fg, bg), 2)))
        for need in ("bar_text/bar", "bar_text/track", "selected muted/highlight", "selected err/highlight",
                     "selected text/highlight", "selected src.animexin/highlight", "src.animexin/ok_bg"):
            self.assertIn(need, labels)


class FirstUsableDefault(unittest.TestCase):
    def entry(self, vid, idx, **kw):
        kw.setdefault("has_1080", True)
        kw.setdefault("max_height", 1080)
        return planner.Entry(vid, "Jade Dynasty Season 3 Episode 23", 900.0, idx, source="animexin", **kw)

    def plan(self, entries, alternatives=False):
        return planner.build_plan(entries, series="Jade Dynasty", default_season=3,
                                  sonarr_eps={(3, 23): "Episode 75"}, alternatives=alternatives)

    def test_cli_plan_unchanged_when_winner_usable(self):
        rows = self.plan([self.entry("a", 1), self.entry("b", 2)])
        self.assertEqual([(r.entry.id, r.status, r.reason, r.target) for r in rows],
                         [("a", "new", "", "Jade Dynasty/Season 03/Jade Dynasty - S03E23 - Episode 75 WEBDL-1080p"),
                          ("b", "dup-skipped", "duplicate of a", "")])
        gui = self.plan([self.entry("a", 1), self.entry("b", 2)], alternatives=True)
        self.assertEqual((gui[0].entry.id, gui[0].status, gui[0].alt), ("a", "new", False))
        self.assertEqual((gui[1].status, gui[1].alt), ("new", True))

    def test_unusable_winner_gives_way_to_first_usable(self):
        rows = self.plan([self.entry("a", 1, non_english=True), self.entry("b", 2), self.entry("c", 3)])
        self.assertEqual([(r.entry.id, r.status) for r in rows],
                         [("a", "non-english"), ("b", "new"), ("c", "dup-skipped")])
        self.assertEqual(rows[2].reason, "duplicate of b")
        gui = {r.entry.id: r for r in self.plan([self.entry("a", 1, non_english=True), self.entry("b", 2),
                                                 self.entry("c", 3)], alternatives=True)}
        self.assertEqual((gui["b"].status, gui["b"].alt), ("new", False))
        self.assertEqual((gui["c"].status, gui["c"].alt), ("new", True))

    def test_nothing_usable_stays_unpicked(self):
        rows = self.plan([self.entry("a", 1, non_english=True), self.entry("b", 2, has_1080=False, max_height=None)])
        self.assertEqual([(r.entry.id, r.status) for r in rows], [("a", "non-english"), ("b", "dup-skipped")])

    def items(self, spec):
        out = []
        for i, (src, st, alt) in enumerate(spec):
            e = planner.Entry(f"{src}{i}", "Episode 75", 900.0, source=src, mirror="ok.ru", has_1080=True,
                              max_height=1080)
            out.append(m.make_item(i, planner.Row(e, st, 3, 23, series="Jade Dynasty", alt=alt)))
        return out

    def test_gui_qa_case_s03e23(self):
        items = self.items([("animexin", "no-info", False), ("animekhor", "new", True), ("lmanime", "new", True)])
        self.assertIsNone(m.picked(items, [0, 1, 2]))                       # v7: nothing ticked
        self.assertEqual(m.default_picks(items), 1)
        self.assertEqual(m.picked(items, [0, 1, 2]), 1)                     # first usable in try order
        self.assertFalse(items[1].alt)
        self.assertEqual(m.status_text(items[1]), "new")

    def test_gui_unchanged_when_winner_usable_or_nothing_usable(self):
        items = self.items([("animexin", "new", False), ("animekhor", "new", True)])
        self.assertEqual(m.default_picks(items), 0)
        self.assertEqual((items[0].ticked, items[1].ticked), (True, False))
        items = self.items([("animexin", "no-info", False), ("animekhor", "no-1080p", True)])
        self.assertEqual(m.default_picks(items), 0)
        self.assertIsNone(m.picked(items, [0, 1]))


if __name__ == "__main__":
    unittest.main()
