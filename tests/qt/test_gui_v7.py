"""v7 GUI: five source checkboxes, the episode tree (mockup A) over PlanModel, bulk buttons, dark mode."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import pytest

pytest.importorskip("PyQt6")
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

from donghua import planner
from gui import model as m
from gui import tree as tr
from tests.qt.fakes import SelectionMixin
from gui.app import MainWindow


class FakeEngine(SelectionMixin):
    provider, connected, leak_ok = "airvpn", True, True

    def __init__(self, home=None):
        self.on_vpn = lambda *a: None
        self.log = lambda s: None
        self.ran = []
        self.home = home

    def default_sources(self):
        return ("animexin", "lmanime", "animekill", "youtube")

    def vpn_probe(self):
        return True

    def download_one(self, rid, on_pct, on_line=None):
        self.ran.append(rid)
        return m.STAGED, "1920x1080"

    def shutdown(self):
        pass


def items():
    spec = [("animexin", 1, "new", False), ("lmanime", 1, "new", True), ("lmanime", 2, "new", False),
            ("animekill", 2, "new", True), ("animexin", 3, "no-1080p", False), ("animexin", 4, "staged", False)]
    out = []
    for i, (src, ep, st, alt) in enumerate(spec):
        e = planner.Entry(f"{src}{ep}", f"Ep {ep}", 1300.0, source=src, mirror="ok.ru" if i % 2 == 0 else "dailymotion",
                          has_1080=st != "no-1080p", max_height=1080 if st != "no-1080p" else 720)
        out.append(m.make_item(i, planner.Row(e, st, 1, ep, series="Renegade Immortal", alt=alt,
                                              reason="only 720p" if st == "no-1080p" else "")))
    return out


@pytest.fixture
def win(qtbot, tmp_path):
    w = MainWindow(FakeEngine(str(tmp_path)))
    qtbot.addWidget(w)
    w.show()
    w.on_scan_finished(items(), True)
    return w


def test_six_source_checkboxes(win):
    assert list(win.boxes) == ["animexin", "animekhor", "lmanime", "animekill", "donghuastream", "youtube"]
    assert win.boxes["lmanime"].isChecked() and win.boxes["animekill"].isEnabled()
    assert not win.boxes["animekhor"].isEnabled()


def test_tree_structure_and_badges(win):
    t = win.tree
    assert t.topLevelItemCount() == 4
    e1 = t.episode_node("S01E01")
    assert e1.checkState(0) == Qt.CheckState.Checked and e1.text(1).startswith("\u25cf animexin")
    assert e1.childCount() == 2 and e1.child(1).text(0) == "lmanime" and e1.child(1).text(3) == "1 of 1 usable"
    e3 = t.episode_node("S01E03")
    assert e3.text(1) == "no usable source" and not e3.flags() & Qt.ItemFlag.ItemIsUserCheckable
    mirror = e3.child(0).child(0)
    assert "only 720p" in mirror.text(3)                               # failing mirror shows its reason
    assert win.dl_btn.text() == "Download 2"


def test_mirror_pick_is_radio_and_episode_untick_skips(win):
    t = win.tree
    e1 = t.episode_node("S01E01")
    e1.child(1).child(0).setCheckState(0, Qt.CheckState.Checked)       # pick the lmanime mirror
    assert m.picked(win.model.items, [0, 1]) == 1 and e1.text(1).startswith("\u25cf lmanime")
    assert e1.child(0).child(0).checkState(0) == Qt.CheckState.Unchecked
    e1.setCheckState(0, Qt.CheckState.Unchecked)
    assert e1.text(1) == "skipped" and win.dl_btn.text() == "Download 1"
    e1.setCheckState(0, Qt.CheckState.Checked)
    assert m.picked(win.model.items, [0, 1]) == 0                      # default pick comes back


def test_bulk_buttons(win):
    win.take_all("animekill")
    assert win.dl_btn.text() == "Download 1" and win.tree.episode_node("S01E02").text(1).startswith("\u25cf animekill")
    win.bulk(m.select_all_new, "Selected")
    assert win.dl_btn.text() == "Download 2"
    win.prefer("lmanime")
    assert win.tree.episode_node("S01E01").text(1).startswith("\u25cf lmanime")
    assert win.summary.text().startswith("2 of 4 episodes picked " + m.SEP.strip() + " lmanime 2 ")
    win.bulk(m.clear_all, "Cleared")
    assert win.dl_btn.text() == "Download 0"


def test_download_updates_tree_and_locks(win, qtbot):
    win.on_dl_clicked()
    e1 = win.tree.episode_node("S01E01")
    assert not e1.flags() & Qt.ItemFlag.ItemIsUserCheckable or win._queue is None
    qtbot.waitUntil(lambda: win._queue is None, timeout=5000)
    assert sorted(win.engine.ran) == [0, 2]
    assert e1.text(3) == m.status_text(win.model.items[0]) and win.model.items[0].state == m.STAGED


def test_dark_mode_default_toggle_and_saved(win, tmp_path):
    pal = QApplication.instance().palette()
    assert win.dark_action.isChecked() and pal.base().color().name() == m.THEMES["dark"]["base"]
    win.dark_action.setChecked(False)
    assert QApplication.instance().palette().base().color().name() == m.THEMES["light"]["base"]
    assert tr.load_prefs(str(tmp_path)) == {"theme": "light"}
    win.dark_action.setChecked(True)
    assert tr.load_prefs(str(tmp_path)) == {"theme": "dark"}
    assert not os.path.exists(os.path.join(str(tmp_path), "settings.ini"))
