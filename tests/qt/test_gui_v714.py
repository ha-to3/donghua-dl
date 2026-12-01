"""v7.14 Qt checks (offscreen, fake engine, no network): Find show searches only the sources ticked in the main window."""
import configparser
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import pytest

pytest.importorskip("PyQt6")
from PyQt6.QtCore import Qt

from donghua import discovered
from gui.app import NO_SOURCE_TICKED, FindDialog, MainWindow
from tests.qt.test_gui_v6 import FakeEngine

HIT = {"title": "Renegade Immortal", "url": "https://animexin.dev/renegade-immortal/", "kind": "ONA", "status": ""}
ALL = ("animexin", "animekhor", "lmanime", "animekill", "donghuastream", "youtube")


class CountEngine(FakeEngine):
    """Counts what the worker would be asked: one entry per kind actually requested (like Engine.find_show's loop)."""

    def __init__(self, path=None):
        super().__init__()
        self.requested, self.path = [], path
        self.sources = ALL

    def find_show(self, title, season, kinds=None, alt_titles=()):
        kinds = ALL if kinds is None else kinds
        self.requested.append(tuple(kinds))
        out = {k: [] for k in kinds}
        if "animexin" in out:
            out["animexin"] = [HIT]
        if "youtube" in out:
            out["youtube"] = [{"id": "a", "title": "RI Episode 1", "url": "https://www.youtube.com/watch?v=a",
                               "kind": "episode", "se": "S01E01"}]
        return out

    def save_pick(self, title, season, picks, offsets=None, tmdb_id=None):
        self.saved_offsets = offsets
        return discovered.save_pick(self.path, title, season, picks, offsets, tmdb_id)

    def tmdb_available(self):
        return False


def tick(win, **states):
    for k, v in states.items():
        win.boxes[k].setChecked(v)


@pytest.fixture
def win(qtbot):
    w = MainWindow(CountEngine())
    qtbot.addWidget(w)
    w.show()
    for k in ALL:
        w.boxes[k].setChecked(True)
    return w


def search(qtbot, win, dlg=None):
    dlg = dlg or FindDialog(win)
    qtbot.addWidget(dlg)
    dlg.title.setText("renegade immortal")
    dlg.search()
    if dlg.thread is not None:
        qtbot.waitUntil(lambda: dlg.thread is None, timeout=5000)
    return dlg


def tops(dlg):
    return [dlg.tree.topLevelItem(i).text(0) for i in range(dlg.tree.topLevelItemCount())]


def test_only_ticked_kinds_are_requested(win, qtbot):
    tick(win, youtube=False, lmanime=False)
    dlg = search(qtbot, win)
    assert win.engine.requested == [("animexin", "animekhor", "animekill", "donghuastream")]


def test_busy_text_lists_only_ticked(win, qtbot):
    tick(win, youtube=False)
    dlg = FindDialog(win)
    qtbot.addWidget(dlg)
    dlg.title.setText("x")
    dlg.search()
    assert "YouTube" not in dlg.note.text() and "animexin" in dlg.note.text().lower()
    qtbot.waitUntil(lambda: dlg.thread is None, timeout=5000)


def test_greyed_but_ticked_counts(win, qtbot):
    win.boxes["lmanime"].setEnabled(False)
    win.boxes["lmanime"].setToolTip("No show uses lmanime")     # greyed like enabled_kinds() would drop it
    tick(win, youtube=False)
    assert win.boxes["lmanime"].toolTip() and not win.boxes["lmanime"].isEnabled() and win.boxes["lmanime"].isChecked()
    search(qtbot, win)
    assert win.engine.requested[-1] == ("animexin", "animekhor", "lmanime", "animekill", "donghuastream")


def test_none_ticked_sends_nothing_and_shows_note(win, qtbot):
    for k in ALL:
        win.boxes[k].setChecked(False)
    dlg = search(qtbot, win)
    assert win.engine.requested == [] and dlg.thread is None
    assert dlg.note.text() == NO_SOURCE_TICKED == "Tick at least one source in the main window"
    assert dlg.go.isEnabled() and dlg.tree.topLevelItemCount() == 0


def test_unticked_row_is_skipped_not_nothing_found(win, qtbot):
    tick(win, youtube=False, animekill=False)
    dlg = search(qtbot, win)
    t = tops(dlg)
    assert t[-1] == "YouTube: skipped (not ticked)" and t[3] == "animekill: skipped (not ticked)"
    assert not any("nothing found" in x and ("YouTube" in x or "animekill" in x) for x in t)
    assert dlg.tree.topLevelItem(5).childCount() == 0 and t[-1].startswith("YouTube")   # YouTube stays last


def test_state_change_while_dialog_open_applies_to_next_search(win, qtbot):
    # v7.15: the search reads the dialog's own boxes (a show is selected here, so main ticks are not mirrored)
    dlg = search(qtbot, win)
    assert win.engine.requested[-1] == ALL
    dlg.src_boxes["animekhor"].setChecked(False)
    dlg.src_boxes["youtube"].setChecked(False)
    search(qtbot, win, dlg)
    assert win.engine.requested[-1] == ("animexin", "lmanime", "animekill", "donghuastream")
    dlg.src_boxes["youtube"].setChecked(True)
    search(qtbot, win, dlg)
    assert win.engine.requested[-1] == ("animexin", "lmanime", "animekill", "donghuastream", "youtube")


def test_use_this_show_keeps_remembered_entries_for_unticked(win, qtbot, tmp_path):
    path = str(tmp_path / "shows_discovered.ini")
    discovered.save_pick(path, "Renegade Immortal", 1,
                         {"lmanime": "https://lmanime.com/anime/ri/", "youtube": True}, {"lmanime": -3})
    win.engine.path = path
    tick(win, lmanime=False, youtube=False)
    dlg = search(qtbot, win)
    dlg.offsets.setText("lmanime=-3")                      # remembered offset pre-fill of an unticked source
    top = dlg.tree.topLevelItem(0)
    top.child(0).setCheckState(0, Qt.CheckState.Checked)
    before = open(path, encoding="utf-8").read()
    dlg.save_picks()
    cp = configparser.ConfigParser(interpolation=None)
    cp.read(path, encoding="utf-8")
    sec = cp["renegade-immortal-s1"] if cp.has_section("renegade-immortal-s1") else cp[cp.sections()[0]]
    assert sec["animexin_url"] == HIT["url"]
    assert sec["lmanime_url"] == "https://lmanime.com/anime/ri/" and sec["lmanime_episode_offset"] == "-3"
    assert sec["youtube_search"] == "Renegade Immortal"
    assert sec["source"].split(", ")[-1] == "youtube"
    assert win.engine.saved_offsets == {} and before != ""


def test_settings_ini_is_not_touched(win, qtbot, tmp_path):
    ini = os.path.join(ROOT, "settings.ini")
    stamp = os.path.getmtime(ini) if os.path.isfile(ini) else None
    tick(win, youtube=False)
    search(qtbot, win)
    assert (os.path.getmtime(ini) if os.path.isfile(ini) else None) == stamp
