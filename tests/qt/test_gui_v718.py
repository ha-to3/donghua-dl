"""v7.18 Qt checks (offscreen, fake engine, fixtures only): a duration-held site episode (Sword of Coming S02E01,
35.3 min, site cap below it) is a greyed, unticked, tickable tree row with a 'too long' reason; ticking it
picks it like any usable row. Saves donghua_v718_tree.png when DONGHUA_SHOT_DIR names an existing folder."""
import os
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
from tests.test_v718 import ep2, plan, sword_entries  # noqa: E402

SHOT = os.path.join(os.environ.get("DONGHUA_SHOT_DIR", os.path.join(os.path.dirname(__file__), "_no_shots")),
                    "donghua_v718_tree.png")


def items():
    e3 = ep2()
    e3.id, e3.title, e3.mirror_url = "s2e3", "Sword of Coming Season 2 Episode 3", "https://ok.ru/video/3"
    rows = plan(sword_entries(alts=True) + [ep2(), e3], site_cap=30, alternatives=True)
    return [m.make_item(i, r) for i, r in enumerate(rows)]


@pytest.fixture
def win(qtbot, tmp_path):
    w = MainWindow(FakeEngine(str(tmp_path)))
    qtbot.addWidget(w)
    w.resize(1500, 560)
    w.show()
    w.on_scan_finished(items(), True)
    return w


def node(w, se):
    n = w.tree.episode_node(se)
    assert n is not None, se                                           # the v7.18 bug: no row at all
    return n


def test_held_episode_is_a_greyed_unticked_row(win, qtbot):
    e1 = node(win, "S02E01")
    assert e1.checkState(0) == Qt.CheckState.Unchecked
    assert e1.flags() & Qt.ItemFlag.ItemIsUserCheckable
    assert e1.text(tr.COL_PICK) == "held (duration)"
    assert e1.text(tr.COL_STATUS) == "too long: 35.3 min > 30 - tick to include", e1.text(tr.COL_STATUS)
    assert "too long: 35.3 min > 30" in e1.toolTip(tr.COL_STATUS)
    assert e1.foreground(tr.COL_STATUS).color() == QColor(tr.T["muted"])
    assert e1.foreground(tr.COL_EP).color() == QColor(tr.T["muted"])
    assert node(win, "S02E02").checkState(0) == Qt.CheckState.Checked
    assert win.dl_btn.text() == "Download 2"
    assert "1 held for duration (tick to include)" in win.summary.text()
    if os.path.isdir(os.path.dirname(SHOT)):
        e1.setExpanded(True)
        for i in range(e1.childCount()):
            e1.child(i).setExpanded(True)
        qtbot.wait(50)
        assert win.grab().save(SHOT)


def test_ticking_the_held_episode_picks_it(win):
    node(win, "S02E01").setCheckState(0, Qt.CheckState.Checked)
    picked = [it for it in win.model.items if it.ticked and it.episode == 1]
    assert len(picked) == 1 and picked[0].status == m.HELD
    assert node(win, "S02E01").checkState(0) == Qt.CheckState.Checked
    assert win.dl_btn.text() == "Download 3"
    node(win, "S02E01").setCheckState(0, Qt.CheckState.Unchecked)
    assert win.dl_btn.text() == "Download 2"


def test_bulk_select_never_picks_a_held_row(win):
    win.bulk(m.select_all_new, "Selected")
    assert not any(it.ticked and it.episode == 1 for it in win.model.items)
