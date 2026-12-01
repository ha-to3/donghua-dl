"""v7.4 GUI with no show configured: launches, all source boxes greyed with the how-to tooltip, Scan disabled,
Find show enabled, clear status line. Fixture settings only, no network."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import pytest  # noqa: E402

pytest.importorskip("PyQt6")

from donghua.settings import NO_SHOWS_MESSAGE  # noqa: E402
from gui import model as m  # noqa: E402
from gui.app import MainWindow  # noqa: E402
from tests.test_v72 import GENERAL, JADE, write  # noqa: E402
from tests.test_v74 import COMMENTED  # noqa: E402


def window(qtbot, tmp_path, text):
    from gui.engine import Engine
    write(str(tmp_path), "settings.ini", text)
    eng = Engine(str(tmp_path))
    eng.load_config()
    eng.vpn_probe = lambda: True
    eng.shutdown = lambda: None
    w = MainWindow(eng)
    qtbot.addWidget(w)
    return w


def test_zero_shows_state(qtbot, tmp_path):
    w = window(qtbot, tmp_path, GENERAL + COMMENTED)
    for kind in m.SOURCES:                       # v7.15: free boxes (enabled, remembered ticks) with no show
        cb = w.boxes[kind]
        assert cb.isEnabled() and cb.isChecked() == (kind != "youtube")
        assert cb.toolTip() == m.FREE_SOURCES_TIP
    assert not w.scan_btn.isEnabled()
    assert w.find_btn.isEnabled()
    assert w.hint.text() == NO_SHOWS_MESSAGE
    assert w.message.text().startswith("No shows configured")   # may be elided by the font in a full run


def test_find_show_save_enables_sources(qtbot, tmp_path):
    w = window(qtbot, tmp_path, GENERAL + COMMENTED)
    write(str(tmp_path), "shows_discovered.ini",
          "[source:found]\nsource = animexin\nanimexin_url = https://animexin.dev/x/\nseries = X\ndefault_season = 1\n")
    w.engine.load_config()
    w.select_show("found")
    assert w.boxes["animexin"].isEnabled() and w.boxes["animexin"].isChecked()
    assert not w.boxes["lmanime"].isEnabled()
    assert w.scan_btn.isEnabled()
    assert w.hint.text() == "X - Season 1: pick the sources, then press Scan."


def test_with_a_show_nothing_is_selected_until_chosen(qtbot, tmp_path):
    w = window(qtbot, tmp_path, GENERAL + JADE)       # v7.10: a configured show is NOT auto-selected
    # v7.15: no show selected -> free boxes (enabled, default ticks), Scan still off
    assert all(cb.isEnabled() for cb in w.boxes.values()) and not w.boxes["youtube"].isChecked()
    assert not w.scan_btn.isEnabled()
    assert w.show_name.text() == m.NO_SELECTION_TEXT
    w.select_show("jade-dynasty")
    # v7.22: the JADE section has no donghuastream_url, so that box is greyed; the other five are on
    assert all(cb.isEnabled() and cb.isChecked() for k, cb in w.boxes.items() if k != "donghuastream")
    assert not w.boxes["donghuastream"].isEnabled()
    assert w.scan_btn.isEnabled()
