"""v7.19 Qt checks (offscreen, fake engine, fixtures only): the toolbar "Subs: <mode> ▾" dropdown re-renders the
tree from the scan's items without a rescan or network, ticks the preferred kind under Prefer soft / Prefer hard,
hides the other kind under Soft only / Hard only, and keeps an all-hidden episode as a greyed, untickable row
with its reason. Saves donghua_v719_tree.png when DONGHUA_SHOT_DIR names an existing folder."""
import os
import socket
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QPA_FONTDIR", "C:/Windows/Fonts")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import pytest  # noqa: E402

pytest.importorskip("PyQt6")

from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtGui import QColor  # noqa: E402

from gui import model as m  # noqa: E402
from gui import tree as tr  # noqa: E402
from gui.app import MainWindow  # noqa: E402
from tests.qt.test_gui_v7 import FakeEngine  # noqa: E402
from tests.test_v719 import episode_items  # noqa: E402

SHOT = os.path.join(os.environ.get("DONGHUA_SHOT_DIR", os.path.join(os.path.dirname(__file__), "_no_shots")),
                    "donghua_v719_tree.png")


class SubsEngine(FakeEngine):
    def __init__(self, home=None):
        super().__init__(home)
        self.saved = []
        self.scans = 0

    def save_subs_preference(self, mode):
        self.saved.append(mode)

    def scan(self, *a, **k):                       # must never run on a mode change
        self.scans += 1
        raise AssertionError("rescan on a subs mode change")


@pytest.fixture
def win(qtbot, tmp_path, monkeypatch):
    def no_net(*a, **k):
        raise AssertionError("network on a subs mode change")
    monkeypatch.setattr(socket.socket, "connect", no_net)
    w = MainWindow(SubsEngine(str(tmp_path)))
    qtbot.addWidget(w)
    w.resize(1500, 560)
    w.show()
    w.on_scan_finished(episode_items(), True)
    return w


def node(w, se):
    n = w.tree.episode_node(se)
    assert n is not None, se                       # never vanish silently
    return n


def ticked_source(w, ep):
    got = [it.source for it in w.model.items if it.ticked and it.episode == ep]
    return got[0] if got else None


def mirror_sources(w, se):
    e = node(w, se)
    return sorted(e.child(i).text(tr.COL_EP).split()[0].lower() for i in range(e.childCount()))


def test_dropdown_next_to_prefer_source(win):
    p, s, t = win.prefer_btn.geometry(), win.subs_btn.geometry(), win.take_btn.geometry()
    assert s.y() == p.y() and s.height() == p.height()           # same row, same style
    assert s.x() > t.x() > p.x()                                  # Prefer source, Take all from, Subs
    assert win.subs_btn.text() == "Subs: Any"
    assert [a.text() for a in win.subs_menu.actions()] == ["Any", "Prefer soft", "Prefer hard", "Soft only",
                                                           "Hard only"]
    assert type(win.subs_btn) is type(win.prefer_btn)
    assert win.subs_btn.isEnabled() and win.subs_btn.menu() is win.subs_menu   # Qt draws the arrow


def test_any_is_todays_pick(win):
    assert ticked_source(win, 1) == "animexin"
    assert ticked_source(win, 2) == "animexin"
    assert ticked_source(win, 3) == "animekill"


def test_prefer_soft_then_hard(win):
    win.set_subs_mode("prefer-soft")
    assert win.subs_btn.text() == "Subs: Prefer soft"
    assert ticked_source(win, 1) == "animekill"
    assert node(win, "S01E01").childCount() >= 1
    assert win.engine.saved == ["prefer-soft"] and win.engine.scans == 0
    win.set_subs_mode("prefer-hard")
    assert ticked_source(win, 1) == "animexin"
    assert ticked_source(win, 3) == "animekill"


def test_menu_action_triggers_mode(win):
    win.subs_actions["prefer-soft"].trigger()
    assert win.model.subs_mode == "prefer-soft"
    assert ticked_source(win, 1) == "animekill"


def test_soft_only_hides_and_greys(win):
    win.set_subs_mode("soft-only")
    assert ticked_source(win, 1) == "animekill"
    assert all(it.source == "animekill" or it.hidden for it in win.model.items if it.episode == 1)
    e2 = node(win, "S01E02")
    assert e2.checkState(0) == Qt.CheckState.Unchecked
    assert not (e2.flags() & Qt.ItemFlag.ItemIsUserCheckable)
    assert e2.text(tr.COL_PICK) == "hidden by Subs"
    assert "no soft-sub mirror (Soft only)" in e2.text(tr.COL_STATUS)
    assert e2.foreground(tr.COL_EP).color() == QColor(tr.T["muted"])
    assert e2.childCount() == 0
    assert "1 no soft-sub mirror (Soft only)" in win.summary.text()
    assert win.dl_btn.text() == "Download 2"


def test_hard_only_hides_animekill(win):
    win.set_subs_mode("hard-only")
    assert ticked_source(win, 1) == "animexin"
    e3 = node(win, "S01E03")
    assert "no hard-sub mirror (Hard only)" in e3.text(tr.COL_STATUS)
    assert not (e3.flags() & Qt.ItemFlag.ItemIsUserCheckable)
    win.set_subs_mode("any")
    assert ticked_source(win, 3) == "animekill"
    assert node(win, "S01E03").flags() & Qt.ItemFlag.ItemIsUserCheckable


def test_select_all_new_uses_mode(win):
    win.set_subs_mode("prefer-soft")
    win.bulk(m.clear_all, "Cleared")
    win.all_btn.click()
    assert ticked_source(win, 1) == "animekill"


def test_screenshot_prefer_soft(win, qtbot):
    win.set_subs_mode("prefer-soft")
    if os.path.isdir(os.path.dirname(SHOT)):
        e1 = node(win, "S01E01")
        e1.setExpanded(True)
        for i in range(e1.childCount()):
            e1.child(i).setExpanded(True)
        qtbot.wait(50)
        assert win.grab().save(SHOT)
