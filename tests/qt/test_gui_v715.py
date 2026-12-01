"""v7.15 Qt checks (offscreen, fake engines, temp home, no network): source boxes usable with no show selected,
remembered in gui_prefs.json, plus the source row inside the Find show dialog."""
import json
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import pytest  # noqa: E402

pytest.importorskip("PyQt6")

from gui import model as m  # noqa: E402
from gui.app import NO_SOURCE_TICKED, FindDialog, MainWindow  # noqa: E402
from tests.qt.test_gui_v714 import ALL, CountEngine, search, tops  # noqa: E402


class FreeEngine(CountEngine):
    """No show selected at launch; home = temp dir (gui_prefs.json lives there)."""
    selection = None

    def __init__(self, home):
        super().__init__()
        self.home = str(home)

    def selection_label(self):
        return "Renegade Immortal - Season 1" if self.selection else ""

    def default_sources(self):
        return ("animexin", "youtube") if self.selection else ()

    def select(self, section):
        self.selection = section
        return self.selection_label()


def make(qtbot, home, prefs=None):
    if prefs is not None:
        (home / "gui_prefs.json").write_text(json.dumps(prefs), encoding="utf-8")
    w = MainWindow(FreeEngine(home))
    qtbot.addWidget(w)
    w.show()
    return w


def saved(home):
    p = home / "gui_prefs.json"
    return json.loads(p.read_text(encoding="utf-8")).get("free_sources") if p.exists() else None


def ticks(w):
    return {k: w.boxes[k].isChecked() for k in ALL}


def test_launch_no_show_boxes_enabled_defaults_scan_off(qtbot, tmp_path):
    w = make(qtbot, tmp_path)
    assert all(w.boxes[k].isEnabled() and w.boxes[k].toolTip() == m.FREE_SOURCES_TIP for k in ALL)
    assert ticks(w) == {"animexin": True, "animekhor": True, "lmanime": True, "animekill": True,
                        "donghuastream": True, "youtube": False}
    assert not w.scan_btn.isEnabled() and w.find_btn.isEnabled()
    assert m.FREE_SOURCES_TIP == "Sources used by Find show. Scan needs a show."


def test_remembered_ticks_restored_and_saved_on_tick(qtbot, tmp_path):
    w = make(qtbot, tmp_path, {"theme": "dark", "free_sources": {"lmanime": False, "youtube": True}})
    assert not w.boxes["lmanime"].isChecked() and w.boxes["youtube"].isChecked()
    w.boxes["animekill"].setChecked(False)
    assert saved(tmp_path)["animekill"] is False and saved(tmp_path)["youtube"] is True
    assert json.loads((tmp_path / "gui_prefs.json").read_text(encoding="utf-8"))["theme"] == "dark"
    w2 = make(qtbot, tmp_path)                     # next launch
    assert ticks(w2) == {"animexin": True, "animekhor": True, "lmanime": False, "animekill": False,
                         "donghuastream": True, "youtube": True}


def test_select_show_old_rules_then_clear_restores_free_ticks(qtbot, tmp_path):
    w = make(qtbot, tmp_path)
    w.boxes["animekhor"].setChecked(False)
    w.engine.select("show")
    w.apply_sources()
    assert w.boxes["animexin"].isEnabled() and w.boxes["animexin"].toolTip() == ""
    assert not w.boxes["animekhor"].isEnabled() and "no animekhor source" in w.boxes["animekhor"].toolTip()
    w.boxes["animexin"].setChecked(False)          # a selected-show tick is NOT remembered
    assert saved(tmp_path)["animexin"] is True
    w.engine.select(None)
    w.apply_sources()
    assert ticks(w) == {"animexin": True, "animekhor": False, "lmanime": True, "animekill": True,
                        "donghuastream": True, "youtube": False}
    assert all(w.boxes[k].isEnabled() and w.boxes[k].toolTip() == m.FREE_SOURCES_TIP for k in ALL)


def test_dialog_starts_from_main_ticks(qtbot, tmp_path):
    w = make(qtbot, tmp_path)
    w.boxes["lmanime"].setChecked(False)
    dlg = FindDialog(w)
    qtbot.addWidget(dlg)
    assert [k for k in ALL if dlg.src_boxes[k].isChecked()] == ["animexin", "animekhor", "animekill", "donghuastream"]
    assert list(dlg.src_boxes) == list(ALL) and list(dlg.src_boxes)[-1] == "youtube"


def test_two_way_sync_without_show(qtbot, tmp_path):
    w = make(qtbot, tmp_path)
    dlg = FindDialog(w)
    qtbot.addWidget(dlg)
    dlg.src_boxes["youtube"].setChecked(True)
    assert w.boxes["youtube"].isChecked() and saved(tmp_path)["youtube"] is True
    w.boxes["animexin"].setChecked(False)
    assert not dlg.src_boxes["animexin"].isChecked() and saved(tmp_path)["animexin"] is False


def test_dialog_ticks_with_show_do_not_touch_main(qtbot, tmp_path):
    w = make(qtbot, tmp_path)
    w.engine.select("show")
    w.apply_sources()
    before = ticks(w)
    dlg = FindDialog(w)
    qtbot.addWidget(dlg)
    dlg.src_boxes["animexin"].setChecked(False)
    assert ticks(w) == before and saved(tmp_path) is None
    search(qtbot, w, dlg)
    assert w.engine.requested[-1] == ("youtube",)


def test_search_uses_dialog_ticks_and_skipped_rows(qtbot, tmp_path):
    w = make(qtbot, tmp_path)
    dlg = FindDialog(w)
    qtbot.addWidget(dlg)
    dlg.src_boxes["lmanime"].setChecked(False)
    search(qtbot, w, dlg)
    assert w.engine.requested == [("animexin", "animekhor", "animekill", "donghuastream")]
    assert any("skipped (not ticked)" in t for t in tops(dlg))


def test_none_ticked_sends_nothing(qtbot, tmp_path):
    w = make(qtbot, tmp_path)
    dlg = FindDialog(w)
    qtbot.addWidget(dlg)
    for k in ALL:
        dlg.src_boxes[k].setChecked(False)
    search(qtbot, w, dlg)
    assert w.engine.requested == [] and dlg.thread is None and dlg.note.text() == NO_SOURCE_TICKED
