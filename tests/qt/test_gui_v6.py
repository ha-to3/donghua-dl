"""v6 Qt checks (pytest-qt, offscreen): radio tick per episode, queue uses the ticked alternative, Find show dialog.
Run with: pytest tests/qt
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
from gui.app import FindDialog, MainWindow


class FakeEngine(SelectionMixin):
    provider, connected, leak_ok = "airvpn", True, True

    def __init__(self):
        self.on_vpn = lambda *a: None
        self.log = lambda s: None
        self.ran, self.saved = [], []
        self.sources = ("animexin", "youtube")

    def default_sources(self):
        return self.sources

    def vpn_probe(self):
        return True

    def download_one(self, rid, on_pct, on_line=None):
        self.ran.append(rid)
        return m.STAGED, "1920x1080"

    def find_show(self, title, season, kinds=None):
        return {"animexin": [{"title": "Renegade Immortal", "url": "https://animexin.dev/renegade-immortal/",
                              "kind": "ONA", "status": "Ongoing"},
                             {"title": "Renegade Immortal Movie", "url": "https://animexin.dev/ri-movie/",
                              "kind": "Movie", "status": ""}],
                "animekhor": "search failed (see the log)",
                "youtube": [{"id": "a", "title": "Renegade Immortal Episode 101", "url": "https://www.youtube.com/watch?v=a",
                             "kind": "episode", "se": "S02E101"}]}

    def save_pick(self, title, season, picks, offsets=None):
        self.saved.append((title, season, picks))
        self.saved_offsets = offsets
        self.sources = ("animexin", "animekhor", "youtube")
        return "source:renegade-immortal-s2"

    def shutdown(self):
        pass


def items():
    def row(source, ep, mirror, alt):
        e = planner.Entry(f"{source}{ep}", f"Ep {ep}", 1300.0, source=source, mirror=mirror, has_1080=True,
                          max_height=1080)
        return planner.Row(e, "new", 3, ep, series="Jade Dynasty", alt=alt)
    rows = [row("animexin", 1, "ok.ru", False), row("animekhor", 1, "dailymotion", True),
            row("animexin", 2, "ok.ru", False)]
    return [m.make_item(i, r) for i, r in enumerate(rows)]


@pytest.fixture
def win(qtbot):
    w = MainWindow(FakeEngine())
    qtbot.addWidget(w)
    w.show()
    w.on_scan_finished(items(), True)
    return w


def test_alternative_is_checkable_and_radio(win):
    md = win.model
    assert md.flags(md.index(1, 0)) & Qt.ItemFlag.ItemIsUserCheckable
    assert win.dl_btn.text() == "Download 2"
    assert md.setData(md.index(1, 0), Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)
    assert md.data(md.index(1, 0), Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Checked
    assert md.data(md.index(0, 0), Qt.ItemDataRole.CheckStateRole) == Qt.CheckState.Unchecked
    assert win.dl_btn.text() == "Download 2"                    # still one per episode
    assert "1 alternative to pick from" in win.summary.text()


def test_queue_downloads_the_ticked_alternative_and_retires_the_other_row(win, qtbot):
    win.model.setData(win.model.index(1, 0), Qt.CheckState.Checked, Qt.ItemDataRole.CheckStateRole)
    win.on_dl_clicked()
    qtbot.waitUntil(lambda: win._queue is None, timeout=5000)
    assert win.engine.ran == [1, 2]
    assert win.model.items[0].status == "staged" and not win.model.items[0].checkable


def test_find_show_lists_and_saves_only_the_picks(win, qtbot):
    assert not win.boxes["animekhor"].isEnabled()
    for cb in win.boxes.values():                          # v7.14: Find show searches the ticked boxes
        cb.setChecked(True)
    dlg = FindDialog(win)
    qtbot.addWidget(dlg)
    dlg.title.setText("Renegade Immortal")
    dlg.season.setValue(2)
    dlg.search()
    qtbot.waitUntil(lambda: dlg.thread is None, timeout=5000)
    tree = dlg.tree
    assert tree.topLevelItemCount() == 6                    # v7.22: animexin, animekhor, lmanime, animekill, donghuastream, youtube
    amx, ak, yt = (tree.topLevelItem(i) for i in (0, 1, 5))
    assert amx.childCount() == 2 and ak.text(0) == "animekhor: search failed (see the log)"
    assert all(amx.child(i).checkState(0) == Qt.CheckState.Unchecked for i in range(2))   # nothing auto-chosen
    assert yt.child(0).checkState(0) == Qt.CheckState.Checked     # v7.7: the YouTube fallback is ticked by default
    assert dlg.save.isEnabled()
    amx.child(0).setCheckState(0, Qt.CheckState.Checked)
    amx.child(1).setCheckState(0, Qt.CheckState.Checked)                                # one page per site
    assert amx.child(0).checkState(0) == Qt.CheckState.Unchecked
    assert yt.child(0).child(0).text(1) == "S02E101"
    dlg.save_picks()
    assert win.engine.saved == [("Renegade Immortal", 2, {"animexin": "https://animexin.dev/ri-movie/", "youtube": True})]
    assert win.boxes["animekhor"].isEnabled() and win.boxes["animekhor"].toolTip() == ""
