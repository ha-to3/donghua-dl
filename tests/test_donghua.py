import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from donghua import naming, planner  # noqa: E402
from donghua.history import History  # noqa: E402
from donghua.parser import classify  # noqa: E402


def load_fixture():
    out = []
    for line in open(os.path.join(HERE, "fixtures", "playlist_flat.txt"), encoding="utf-8"):
        idx, vid, _, dur, title = line.rstrip("\n").split("|", 4)
        out.append(planner.Entry(vid, title, float(dur), int(idx)))
    return out


class ParserTests(unittest.TestCase):
    def test_all_66_titles(self):
        entries = load_fixture()
        self.assertEqual(len(entries), 66)
        kinds = {}
        for e in entries:
            kinds.setdefault(classify(e.title, e.duration).kind, []).append(e)
        eps = kinds["episode"]
        self.assertEqual(len(kinds["extra"]), 2)           # "season 3" alone + Previous Season Review
        self.assertEqual({e.id for e in kinds["extra"]}, {"CO_7ui9g9AU", "ZNqqtN-HLpc"})
        self.assertEqual(len(kinds["compilation"]) + len(eps) + len(kinds["extra"]), 66)
        nums = sorted(classify(e.title).episode for e in eps)
        self.assertEqual(sorted(set(nums)), list(range(1, 27)))   # every ep 1..26 present
        for e in eps:
            self.assertEqual(classify(e.title).season, 3)
        for vid in ("NGzu2nAdaB4", "E-eIXXK8xOs", "1xL5aDYoLLE", "tKj34riVzqE", "SCIsvHom7bU", "psvXvbeZeYk"):
            self.assertIn(vid, {e.id for e in kinds["compilation"]})

    def test_variants(self):
        self.assertEqual(classify("Show season3\uff1a Previous Season Review").kind, "extra")
        p = classify("Show S2 Episode 5", 900)
        self.assertEqual((p.kind, p.season, p.episode), ("episode", 2, 5))
        p = classify("Show EP 05", 900)
        self.assertEqual((p.season, p.episode), (None, 5))
        self.assertEqual(classify("Show EP 01-78").kind, "compilation")
        self.assertEqual(classify("Show PV").kind, "extra")
        self.assertEqual(classify("Show EP07", 4000).kind, "compilation")   # duration guard
        self.assertEqual(classify("Show EP07", 120).kind, "extra")


class DedupeTests(unittest.TestCase):
    def plan(self, entries, **kw):
        return planner.build_plan(entries, series="Jade Dynasty", default_season=3,
                                  sonarr_eps={(3, 1): "Pilot", (3, 2): "Two"}, **kw)

    def test_rule_order(self):
        a = planner.Entry("a", "X season 3 EP01", 900, 1, "20240101", 1080, True)
        b = planner.Entry("b", "X season 3 EP01", 990, 2, "20240301", 720, False)   # longer but no 1080
        c = planner.Entry("c", "X season 3 EP01", 960, 3, "20240201", 1080, True)   # 1080 and longer than a
        d = planner.Entry("d", "X season 3 EP01", 960, 4, "20240101", 1080, True)   # same length, earlier upload
        rows = self.plan([a, b, c, d])
        win = [r for r in rows if r.status == "new"]
        self.assertEqual([r.entry.id for r in win], ["d"])
        self.assertEqual(sorted(r.entry.id for r in rows if r.status == "dup-skipped"), ["a", "b", "c"])

    def test_no_1080_and_unmatched_and_staged(self):
        e1 = planner.Entry("a", "X season 3 EP01", 900, 1, "20240101", 720, False)
        e2 = planner.Entry("b", "X season 3 EP09", 900, 2, "20240101", 1080, True)
        e3 = planner.Entry("c", "X season 3 EP02", 900, 3, "20240101", 1080, True)
        rows = {r.entry.id: r for r in self.plan([e1, e2, e3], done_check=lambda s, se, ep, v: ep == 2)}
        self.assertEqual(rows["a"].status, "no-1080p")
        self.assertEqual(rows["b"].status, "unmatched")
        self.assertEqual(rows["c"].status, "staged")
        rows = {r.entry.id: r for r in self.plan([e1], allow_fallback=True)}
        self.assertEqual(rows["a"].status, "new")
        self.assertIn("WEBDL-720p", rows["a"].target)

    def test_full_fixture_counts(self):
        entries = load_fixture()
        for e in entries:
            e.has_1080, e.max_height = True, 1080
        eps = {(3, n): f"Ep {n}" for n in range(1, 27)}
        rows = planner.build_plan(entries, series="Jade Dynasty", default_season=3, sonarr_eps=eps)
        from collections import Counter
        c = Counter(r.status for r in rows)
        self.assertEqual(c["new"], 26)
        self.assertEqual(c["extra"], 2)
        self.assertEqual(c["compilation"] + c["extra"] + c["new"] + c["dup-skipped"], 66)


class NamingTests(unittest.TestCase):
    def test_name(self):
        self.assertEqual(naming.episode_base("Jade Dynasty", 3, 1, "The Beginning"),
                         "Jade Dynasty - S03E01 - The Beginning WEBDL-1080p")
        self.assertEqual(naming.clean("Who: Me? A/B *x* <y> \"z\"."), "Who - Me! A+B -x- y z")
        self.assertEqual(naming.clean("Re:Zero"), "Re-Zero")
        self.assertEqual(naming.season_dir("Jade Dynasty", 3), "Jade Dynasty/Season 03")


class HistoryTests(unittest.TestCase):
    def test_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "h.json")
            h = History(p)
            self.assertFalse(h.has_episode("Jade Dynasty", 3, 1))
            h.record("Jade Dynasty", 3, 1, "vid1", "x.mkv")
            h2 = History(p)
            self.assertTrue(h2.has_episode("jade dynasty", 3, 1))
            self.assertTrue(h2.has_video("vid1"))
            self.assertFalse(h2.has_episode("Jade Dynasty", 3, 2))


class CollisionTests(unittest.TestCase):
    def test_no_overwrite_and_disk_counts_as_done(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("run_mod", os.path.join(os.path.dirname(HERE), "run.py"))
        run = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(run)
        with tempfile.TemporaryDirectory() as d:
            self.assertFalse(run.staged_on_disk(d, "Jade Dynasty", 3, 1))
            sd = os.path.join(d, "Jade Dynasty", "Season 03")
            os.makedirs(sd)
            open(os.path.join(sd, "Jade Dynasty - S03E01 - Anything WEBDL-1080p.mkv"), "w").close()
            self.assertTrue(run.staged_on_disk(d, "Jade Dynasty", 3, 1))
            self.assertFalse(run.staged_on_disk(d, "Jade Dynasty", 3, 2))

    def test_worker_refuses_overwrite(self):
        # worker.download() raises FileExistsError before moving when the target exists; check the guard text.
        src = open(os.path.join(os.path.dirname(HERE), "container", "worker.py"), encoding="utf-8").read()
        self.assertIn("if os.path.exists(final)", src)
        self.assertIn("FileExistsError", src)


if __name__ == "__main__":
    unittest.main(verbosity=0)
