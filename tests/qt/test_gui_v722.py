"""v7.22 Qt checks (offscreen, fake VPN worker on the saved donghuastream fixtures, temp home, no network):
six source boxes, the greyed donghuastream box + tooltip, the Find show "Search on:" row, one tree row per mirror."""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import pytest  # noqa: E402

pytest.importorskip("PyQt6")

from gui import model as m  # noqa: E402
from gui.app import FindDialog, MainWindow  # noqa: E402
from tests.qt.test_gui_v714 import CountEngine, search, tops  # noqa: E402
from tests.test_v722 import JD4_URL, KIND, SECTION, DhsWorker, ini, write  # noqa: E402
from tests.test_v73 import gui_scan  # noqa: E402

TWO = SECTION.replace("source = donghuastream\n", "source = animexin, donghuastream\n"
                      "animexin_url = https://animexin.dev/jade-dynasty-season-4/\n")


@pytest.fixture
def scanned(tmp_path):
    write(str(tmp_path), ".env", "")
    write(str(tmp_path), "settings.ini", ini(section=TWO))
    res, eng, _, _ = gui_scan(str(tmp_path), DhsWorker, kinds=(KIND,))
    eng.vpn_probe = lambda: True
    eng.shutdown = lambda: None
    eng.selection = "jade-dynasty"
    return res, eng


def test_six_boxes_in_order_and_configured_ones_enabled(qtbot, scanned):
    _, eng = scanned
    w = MainWindow(eng)
    qtbot.addWidget(w)
    assert list(w.boxes) == list(m.SOURCES) and len(w.boxes) == 6
    assert list(w.boxes)[-2:] == [KIND, "youtube"]
    for kind in ("animexin", KIND):
        cb = w.boxes[kind]
        assert cb.isEnabled() and cb.isChecked() and cb.toolTip() == "", kind
    for kind in ("animekhor", "lmanime", "animekill", "youtube"):
        assert not w.boxes[kind].isEnabled() and not w.boxes[kind].isChecked(), kind


def test_unconfigured_donghuastream_is_greyed_with_a_tooltip(qtbot, scanned):
    _, eng = scanned
    eng.cfg.sources = [s for s in eng.cfg.sources if s.kind != KIND]
    w = MainWindow(eng)
    qtbot.addWidget(w)
    cb = w.boxes[KIND]
    assert not cb.isEnabled() and not cb.isChecked()
    tip = cb.toolTip()
    assert "donghuastream_url" in tip and "settings.ini" in tip and "Find show" in tip
    assert w.boxes["animexin"].isEnabled()


class DhsEngine(CountEngine):
    def find_show(self, title, season, kinds=None, alt_titles=()):
        out = super().find_show(title, season, kinds, alt_titles)
        if KIND in out:
            out[KIND] = [{"title": "Jade Dynasty Season 4", "url": JD4_URL, "kind": "", "status": "Ongoing"}]
        return out


def test_find_show_search_on_row_has_donghuastream(qtbot):
    eng = DhsEngine()
    eng.sources = m.SOURCES
    w = MainWindow(eng)
    qtbot.addWidget(w)
    w.show()
    for k in m.SOURCES:
        w.boxes[k].setChecked(True)
    dlg = FindDialog(w)
    qtbot.addWidget(dlg)
    assert list(dlg.src_boxes) == list(m.SOURCES)
    cb = dlg.src_boxes[KIND]
    assert cb.text() == "donghuastream" and cb.isChecked()
    dlg = search(qtbot, w, dlg)
    assert KIND in eng.requested[-1] and eng.requested[-1] == tuple(m.SOURCES)
    t = tops(dlg)
    assert t.index(next(x for x in t if x.startswith(KIND))) == len(m.SOURCES) - 2      # right before YouTube
    assert t[-1].startswith("YouTube")
    dlg.src_boxes[KIND].setChecked(False)
    dlg = search(qtbot, w, dlg)
    assert KIND not in eng.requested[-1]
    assert f"{KIND}: skipped (not ticked)" in tops(dlg)


def test_tree_shows_one_row_per_mirror(qtbot, scanned):
    res, eng = scanned
    w = MainWindow(eng)
    qtbot.addWidget(w)
    w.on_scan_finished(res.items, res.can_stage)
    items = [it for it in res.items if it.source == KIND and it.season == 4 and it.episode == 17]
    assert sorted(it.mirror for it in items) == ["dailymotion", "ok.ru", "rumble"]     # the enabled hosts of the page
    e17 = w.tree.episode_node("S04E17")
    assert e17 is not None
    groups = {e17.child(i).text(0): e17.child(i) for i in range(e17.childCount())}
    assert list(groups) == [KIND]
    rows = [w.tree.item_at(groups[KIND].child(i)) for i in range(groups[KIND].childCount())]
    assert all(r is not None and r.source == KIND and r.post_url.endswith("episode-17-multiple-subtitles/")
               for r in rows)
    assert sorted(r.mirror for r in rows) == ["dailymotion", "ok.ru", "rumble"]
    assert not any(it.episode is not None and it.episode < 1 for it in res.items)
