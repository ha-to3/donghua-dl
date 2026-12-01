"""v7.4: no show configured by default. Zero [source:*] sections and no shows_discovered.ini must not crash anywhere:
loader, CLI early exit (before any VPN/docker/network work), GUI engine/model. Fixtures only, no network."""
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
from donghua import settings as settings_mod  # noqa: E402
from gui import model as m  # noqa: E402
from tests.test_v72 import GENERAL, JADE, JADE_SOURCES, write  # noqa: E402

COMMENTED = "; Disabled\n" + "".join("; " + ln + "\n" for ln in JADE.splitlines())


class Tmp(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d, True)
        self.ini = write(self.d, "settings.ini", GENERAL + COMMENTED)


def cli(argv, home):
    """run.main() offline; any compose / IP lookup call fails the test. -> (exit code, output)."""
    out = []
    boom = mock.Mock(side_effect=AssertionError("network/VPN/docker work before the no-show exit"))
    keep = run.say
    try:
        run.say = lambda msg="": out.append(str(msg))
        with mock.patch.object(sys, "argv", ["run.py", "--settings", os.path.join(home, "settings.ini")] + argv), \
                mock.patch.object(run, "compose", boom), mock.patch.object(run, "host_real_ip", boom), \
                mock.patch.object(run.subprocess, "call", boom), redirect_stdout(io.StringIO()):
            rc = run.main()
    finally:
        run.say = keep
    return rc, "\n".join(out)


class ZeroShowLoader(Tmp):
    def test_commented_block_gives_no_sources(self):
        cfg = settings_mod.load(self.ini)
        self.assertEqual(cfg.sources, [])

    def test_no_discovered_file_no_error(self):
        self.assertFalse(os.path.exists(os.path.join(self.d, "shows_discovered.ini")))
        self.assertEqual(settings_mod.load(self.ini).sources, [])

    def test_uncommenting_restores_the_show(self):
        write(self.d, "settings.ini", GENERAL + JADE)
        self.assertEqual([s.kind for s in settings_mod.load(self.ini).sources], list(JADE_SOURCES))   # v7.22: JADE has 5

    def test_discovered_show_still_works(self):
        write(self.d, "shows_discovered.ini",
              "[source:found]\nsource = animexin\nanimexin_url = https://animexin.dev/x/\nseries = X\ndefault_season = 1\n")
        cfg = settings_mod.load(self.ini)
        self.assertEqual([(s.name, s.kind) for s in cfg.sources], [("found", "animexin")])


class ZeroShowCli(Tmp):
    def test_exits_cleanly_with_message_before_network(self):
        rc, text = cli([], self.d)
        self.assertEqual(rc, 0)
        self.assertEqual(text.strip(), settings_mod.NO_SHOWS_MESSAGE)

    def test_dry_run_same(self):
        rc, text = cli(["--dry-run"], self.d)
        self.assertEqual((rc, text.strip()), (0, settings_mod.NO_SHOWS_MESSAGE))

    def test_add_source_without_a_show_keeps_old_error(self):
        rc, text = cli(["--add-source", "lmanime=https://lmanime.com/x/"], self.d)
        self.assertEqual(rc, 2)
        self.assertIn("--add-source needs --source", text)
        self.assertNotIn("Traceback", text)

    def test_unknown_source_says_none_configured(self):
        rc, text = cli(["--source", "jade-dynasty"], self.d)
        self.assertEqual(rc, 2)
        self.assertIn("(none configured)", text)


class ZeroShowModel(Tmp):
    def test_default_sources_empty_and_all_tooltips_set(self):
        cfg = settings_mod.load(self.ini)
        self.assertEqual(m.default_sources(cfg.sources), ())
        for kind in m.SOURCES:
            self.assertIn("To enable", m.source_tooltip(kind, ()))

    def test_engine_scan_refuses_with_clear_message(self):
        from gui.engine import Engine, EngineError
        eng = Engine(self.d)
        eng.log = lambda *_: None
        eng.load_config()
        self.assertEqual(eng.default_sources(), ())
        with self.assertRaises(EngineError) as cm:
            eng.scan(m.SITE_KINDS)
        self.assertEqual(str(cm.exception), settings_mod.NO_SHOWS_MESSAGE)


if __name__ == "__main__":
    unittest.main()
