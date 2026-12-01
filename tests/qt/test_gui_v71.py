"""v7.1 GUI checks on the real MainWindow / EpisodeTree: first-usable default pick (QA S03E23 case), deduped
reason text in the Status column, selected rows painted with the highlight text colour."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import pytest  # noqa: E402

pytest.importorskip("PyQt6")
from PyQt6.QtCore import Qt  # noqa: E402
from PyQt6.QtGui import QPalette  # noqa: E402
from PyQt6.QtWidgets import QStyle, QStyleOptionViewItem  # noqa: E402

from donghua import planner  # noqa: E402
from gui import model as m  # noqa: E402
from gui import tree as tr  # noqa: E402
from gui.app import MainWindow  # noqa: E402
from tests.qt.test_gui_v7 import FakeEngine  # noqa: E402


def qa_items():
    # S03E23: try-order winner animexin no-info, animekhor the only usable source (QA shots.py shape)
    spec = [("animexin", 23, "no-info", False, "no info"), ("animekhor", 23, "new", True, ""),
            ("animexin", 24, "new", False, ""), ("lmanime", 24, "non-english", False, "ambiguous subs")]
    out = []
    for i, (src, ep, st, alt, reason) in enumerate(spec):
        e = planner.Entry(f"{src}{ep}", f"Ep {ep}", 1300.0, source=src, mirror="ok.ru", has_1080=True,
                          max_height=1080)
        out.append(m.make_item(i, planner.Row(e, st, 3, ep, series="Jade Dynasty", alt=alt, reason=reason)))
    return out


@pytest.fixture
def win(qtbot, tmp_path):
    w = MainWindow(FakeEngine(str(tmp_path)))
    qtbot.addWidget(w)
    w.show()
    w.on_scan_finished(qa_items(), True)
    return w


def test_first_usable_is_default_pick(win):
    e23 = win.tree.episode_node("S03E23")
    assert e23.checkState(0) == Qt.CheckState.Checked
    assert e23.text(1).startswith("\u25cf animekhor")
    assert "tick to include" not in e23.text(3)
    assert m.picked(win.model.items, [0, 1]) == 1
    assert win.dl_btn.text() == "Download 2"


def test_reason_not_duplicated_in_tree(win):
    e24 = win.tree.episode_node("S03E24")
    texts = []
    for g in range(e24.childCount()):
        for r in range(e24.child(g).childCount()):
            texts.append(e24.child(g).child(r).text(3))
    assert "skipped: ambiguous subs" in texts
    assert not any("ambiguous subs - ambiguous subs" in t for t in texts)


def test_selected_rows_use_highlight_text(win):
    t = win.tree
    node = t.episode_node("S03E24")
    t.expandAll()
    for col in range(4):
        idx = t.indexFromItem(node.child(1).child(0), col)          # lmanime muted / error row
        for selected in (False, True):
            opt = QStyleOptionViewItem()
            opt.initFrom(t)
            opt.state = opt.state | QStyle.StateFlag.State_Selected if selected else \
                opt.state & ~QStyle.StateFlag.State_Selected
            t.itemDelegateForIndex(idx).initStyleOption(opt, idx)
            if selected:
                for role in (QPalette.ColorRole.Text, QPalette.ColorRole.HighlightedText):
                    fg = opt.palette.color(role).name()   # the cell's own tone (muted/err/source) must not win
                    assert fg == tr.T["hl_text"], (col, role)
                    assert m.contrast(fg, tr.T["highlight"]) >= 4.5
