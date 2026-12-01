"""Qt widget smoke test (pytest-qt, offscreen). Run with: pytest tests/qt
Not collected by `python -m unittest discover -s tests` (this folder is not a package) so the unittest run needs no Qt.
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import pytest

pytest.importorskip("PyQt6")
from PyQt6.QtCore import Qt

from donghua import planner
from gui import model as m
from tests.qt.fakes import SelectionMixin
from gui.app import MainWindow


class FakeEngine(SelectionMixin):
    provider, connected, leak_ok = "airvpn", True, True

    def __init__(self):
        self.on_vpn = lambda *a: None
        self.log = lambda s: None
        self.ran = []

    def default_sources(self):
        return ("animexin", "youtube")

    def vpn_probe(self):
        return True

    def download_one(self, rid, on_pct, on_line=None):
        on_pct(50.0)
        self.ran.append(rid)
        if rid == 2:
            return m.ERROR, "ERROR: [ok.ru] boom"
        return m.STAGED, "1920x1080 subs=soft-en"

    def shutdown(self):
        pass


def make_items():
    def row(status, ep):
        e = planner.Entry(f"e{ep}", f"Ep {ep}", 1300.0, source="animexin", mirror="ok.ru", has_1080=True, max_height=1080)
        return planner.Row(e, status, 3, ep, series="Jade Dynasty", reason="r")
    return [m.make_item(i, row(st, i + 1)) for i, st in enumerate(("new", "new", "new", "staged", "extra"))]


@pytest.fixture
def win(qtbot):
    w = MainWindow(FakeEngine())
    qtbot.addWidget(w)
    w.show()
    w.on_scan_finished(make_items(), True)
    return w


def test_initial_state_and_plan(win):
    assert win.windowTitle() == "Donghua DL"
    assert win.boxes["animekhor"].toolTip() != "" and not win.boxes["animekhor"].isChecked()   # not in settings
    assert win.boxes["animexin"].isChecked() and win.boxes["youtube"].isChecked()
    assert win.dl_btn.text() == "Download 3" and win.dl_btn.isEnabled()
    assert win.summary.text() == ("3 of 5 episodes picked \u00b7 animexin 3 \u00b7 1 without a usable source"
                                  " \u00b7 5 rows \u00b7 3 ticked \u00b7 1 already staged")
    flags = win.model.flags(win.model.index(3, 0))                                # staged row: not checkable
    assert not flags & Qt.ItemFlag.ItemIsUserCheckable
    assert not win.model.setData(win.model.index(3, 0), Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)


def test_untick_updates_button_and_sorting_works(win):
    assert win.model.setData(win.model.index(0, 0), Qt.CheckState.Unchecked, Qt.ItemDataRole.CheckStateRole)
    assert win.dl_btn.text() == "Download 2"
    win.tree.sortItems(0, Qt.SortOrder.DescendingOrder)            # v7: the episode tree sorts by S/E
    assert win.tree.topLevelItem(0).text(0).startswith("S03E05")


def test_download_queue_then_summary(win, qtbot):
    win.on_dl_clicked()
    assert win.dl_btn.text() == "Cancel"
    qtbot.waitUntil(lambda: win._queue is None, timeout=5000)
    states = [i.state for i in win.model.items[:3]]
    assert states == [m.STAGED, m.STAGED, m.ERROR]
    assert win.dl_btn.text() == "Download 0" and not win.dl_btn.isEnabled()
    assert win.summary.text().startswith("2 downloaded \u00b7 0 skipped-duplicate \u00b7 1 errors")
    assert win.model.items[2].detail == "ERROR: [ok.ru] boom"


def test_cancel_stops_after_current_row(win, qtbot):
    eng = win.engine
    orig = eng.download_one

    def slow(rid, on_pct, on_line=None):
        if rid == 0:
            win._queue.cancel()                       # user presses Cancel while row 0 runs
        return orig(rid, on_pct)
    eng.download_one = slow
    win.on_dl_clicked()
    qtbot.waitUntil(lambda: win._queue is None, timeout=5000)
    assert eng.ran == [0]                             # the running row finished, the rest never started
    assert [i.state for i in win.model.items[:3]] == [m.STAGED, m.CANCELLED, m.CANCELLED]
    assert win.dl_btn.text() == "Download 2"          # cancelled rows stay ticked
