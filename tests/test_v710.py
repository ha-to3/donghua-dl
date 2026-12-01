"""v7.10: scan only what the user selects. shows_discovered.ini is a remembered-picks store (never a scan list);
the engine scans ONE selected section; run.py needs --source. Fixtures only, no network."""
import io
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import run  # noqa: E402
from donghua import discovered, settings as settings_mod  # noqa: E402
from gui import model as m  # noqa: E402
from gui.engine import Engine, EngineError  # noqa: E402
from tests.test_v72 import GENERAL, JADE, write  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COMMENTED = "; Disabled\n" + "".join("; " + ln + "\n" for ln in JADE.splitlines())


def disc(season, offset, tmdb=206484, kinds=("animexin", "lmanime")):
    urls = {"animexin": f"https://animexin.dev/jade-dynasty-season-{season}/",
            "lmanime": "https://lmanime.com/jade-dynasty/"}
    lines = [f"[source:jade-dynasty-s{season}]", "series = Jade Dynasty", f"default_season = {season}"]
    lines += [f"{k}_url = {urls[k]}" for k in kinds]
    lines += [f"lmanime_episode_offset = {offset}", f"tmdb_id = {tmdb}", "source = " + ", ".join(kinds), ""]
    return "\n".join(lines)


class Tmp(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        write(self.d, "settings.ini", GENERAL + COMMENTED)
        write(self.d, "shows_discovered.ini", disc(3, -68) + "\n" + disc(4, -94))
        self.eng = Engine(self.d)
        self.eng.log = lambda *_: None
        self.eng.load_config()


class RealOffsetsFile(unittest.TestCase):
    def test_offsets_after_step_1(self):
        # v7.15: a temp copy of the real settings.ini + a fixture with the same content as the real
        # shows_discovered.ini had (the GUI rewrites the real one, so it is never read here)
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d, True)
        shutil.copy(os.path.join(ROOT, "settings.ini"), os.path.join(d, "settings.ini"))
        s4 = disc(4, -94).replace("lmanime_episode_offset", "; S4 offset -94 unverified (S3 -68 + 26)\nlmanime_episode_offset")
        write(d, "shows_discovered.ini", disc(3, -68) + "\n" + s4)
        cp = discovered._read(os.path.join(d, "shows_discovered.ini"))
        self.assertEqual(cp["source:jade-dynasty-s3"]["lmanime_episode_offset"], "-68")
        self.assertEqual(cp["source:jade-dynasty-s4"]["lmanime_episode_offset"], "-94")
        with open(os.path.join(d, "shows_discovered.ini"), encoding="utf-8") as f:
            self.assertIn("; S4 offset -94 unverified (S3 -68 + 26)", f.read())
        # the file still loads (the comment line sits inside the section)
        s = settings_mod.load(os.path.join(d, "settings.ini"))
        self.assertEqual({x.episode_offset for x in s.sources if x.name == "jade-dynasty-s3" and x.kind == "lmanime"}, {-68})


class Selection(Tmp):
    def test_no_selection_at_launch_and_scan_refuses(self):
        self.assertIsNone(self.eng.selection)
        self.assertEqual(self.eng.default_sources(), ())
        with self.assertRaises(EngineError) as cm:
            self.eng.scan(m.SITE_KINDS)
        self.assertEqual(str(cm.exception), m.NO_SELECTION_TEXT)

    def test_recent_lists_discovered_and_settings_presets(self):
        write(self.d, "settings.ini", GENERAL + JADE)           # a settings.ini preset next to the remembered picks
        self.eng.load_config()
        got = {e["section"]: e for e in self.eng.recent()}
        # the preset shares its name with nothing remembered -> listed, not forgettable
        self.assertEqual(sorted(got), ["jade-dynasty", "jade-dynasty-s3", "jade-dynasty-s4"])
        self.assertFalse(got["jade-dynasty"]["remembered"])
        self.assertTrue(got["jade-dynasty-s3"]["remembered"])
        self.assertEqual(got["jade-dynasty-s3"]["label"], "Jade Dynasty - Season 3")
        self.assertIsNone(self.eng.selection)                   # listing is not selecting

    def test_select_s3_scans_only_s3(self):
        seen = []

        def fake_progress(call=None, line=None, args=()):
            if call == "begin":
                seen.append(args[0])
            raise RuntimeError("stop after begin")

        self.eng._progress = fake_progress
        label = self.eng.select("jade-dynasty-s3")
        self.assertEqual(label, "Jade Dynasty - Season 3")
        self.assertEqual(self.eng.default_sources(), ("animexin", "lmanime"))
        with self.assertRaises(RuntimeError):
            self.eng.scan(m.SITE_KINDS, self.eng.selection)
        self.assertEqual(seen, [[("jade-dynasty-s3", "animexin"), ("jade-dynasty-s3", "lmanime")]])
        self.assertFalse(any(n == "jade-dynasty-s4" for n, _ in seen[0]))

    def test_checkbox_kinds_still_filter_inside_the_selection(self):
        self.eng.select("source:jade-dynasty-s4")              # section name with prefix is accepted
        self.assertEqual([s.kind for s in m.filter_sources(m.section_sources(self.eng.cfg.sources, "jade-dynasty-s4"),
                                                           ["lmanime"])], ["lmanime"])
        self.assertEqual(self.eng.selection, "jade-dynasty-s4")

    def test_unknown_section_is_refused(self):
        with self.assertRaises(EngineError):
            self.eng.select("nope")

    def test_forget_removes_only_that_entry_and_deselects(self):
        self.eng.select("jade-dynasty-s3")
        self.assertTrue(self.eng.forget("jade-dynasty-s3"))
        self.assertIsNone(self.eng.selection)
        self.assertEqual([e["section"] for e in self.eng.recent()], ["jade-dynasty-s4"])
        self.assertEqual(discovered.sections(self.eng.discovered_path), ["source:jade-dynasty-s4"])
        self.assertFalse(self.eng.forget("jade-dynasty-s3"))

    def test_forget_never_touches_settings_presets(self):
        write(self.d, "settings.ini", GENERAL + JADE)
        self.eng.load_config()
        self.assertFalse(self.eng.forget("jade-dynasty"))
        self.assertIn("jade-dynasty", [e["section"] for e in self.eng.recent()])


class Remembered(Tmp):
    def test_remembered_offset_by_tmdb_id_and_season(self):
        r = self.eng.remembered(206484, 3, "Jade Dynasty")
        self.assertEqual(r["offsets"], {"lmanime": -68})
        self.assertEqual(r["section"], "source:jade-dynasty-s3")
        self.assertEqual(self.eng.remembered(206484, 4)["offsets"], {"lmanime": -94})
        self.assertEqual(self.eng.remembered(999, 3), {})
        self.assertEqual(self.eng.remembered(None, 3, "Jade Dynasty")["offsets"], {"lmanime": -68})   # title fallback

    def test_save_pick_updates_the_remembered_entry(self):
        discovered.save_pick(self.eng.discovered_path, "Jade Dynasty", 3,
                             {"animexin": "https://animexin.dev/jade-dynasty-season-3/"}, {}, 206484)
        self.assertEqual(self.eng.remembered(206484, 3)["offsets"], {"lmanime": -68})   # kept, not lost


class Cli(Tmp):
    def run_cli(self, argv, spy=None):
        out = []
        keep = run.say
        try:
            run.say = lambda msg="": out.append(str(msg))
            with mock.patch.object(sys, "argv", ["run.py", "--settings", os.path.join(self.d, "settings.ini")] + argv), \
                    mock.patch.object(run, "compose", mock.Mock(side_effect=AssertionError("docker"))), \
                    mock.patch.object(run, "host_real_ip", mock.Mock(side_effect=AssertionError("network"))), \
                    redirect_stdout(io.StringIO()):
                if spy is None:
                    return run.main(), out
                with mock.patch.object(run, "HERE", self.d), mock.patch.object(run, "read_env_value", lambda k: ""), \
                        mock.patch.object(run, "select_sources", spy):
                    try:
                        return run.main(), out
                    except StopIteration:
                        return "planned", out
        finally:
            run.say = keep

    def test_no_source_exits_2_and_lists_sections(self):
        rc, out = self.run_cli([])
        self.assertEqual(rc, 2)
        text = "\n".join(out)
        self.assertIn("--source", text)
        self.assertIn("jade-dynasty-s3", text)
        self.assertIn("jade-dynasty-s4", text)

    def test_source_s3_plans_only_s3(self):
        write(self.d, ".env", "")
        got = []

        def spy(sources, wanted):
            got.append([s.name for s in run.select_sources.__wrapped__(sources, wanted)] if False else
                       [s.name for s in sources if s.name in wanted.split(",")])
            raise StopIteration

        rc, _ = self.run_cli(["--dry-run", "--source", "jade-dynasty-s3"], spy)
        self.assertEqual(rc, "planned")
        self.assertEqual(set(got[0]), {"jade-dynasty-s3"})

    def test_select_sources_is_exact(self):
        cfg = settings_mod.load(os.path.join(self.d, "settings.ini"))
        names = {s.name for s in run.select_sources(cfg.sources, "jade-dynasty-s3")}
        self.assertEqual(names, {"jade-dynasty-s3"})


if __name__ == "__main__":
    unittest.main()
