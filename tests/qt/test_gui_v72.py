"""v7.2 GUI: with the jade-dynasty section listing all five sources, every source checkbox is enabled and ticked;
an offline fixture scan (real Engine, fake VPN worker) shows lmanime and animekill as alternatives of S03E26."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import pytest  # noqa: E402

pytest.importorskip("PyQt6")

from gui import model as m  # noqa: E402
from gui.app import MainWindow  # noqa: E402
from tests.test_v72 import GENERAL, JADE, JADE_SOURCES, fixture_scan, write  # noqa: E402


@pytest.fixture
def scanned(tmp_path):
    write(str(tmp_path), "settings.ini", GENERAL + JADE)
    res, eng, _ = fixture_scan(str(tmp_path))
    eng.vpn_probe = lambda: True
    eng.shutdown = lambda: None
    eng.selection = "jade-dynasty"          # v7.10: nothing is scanned or enabled without a selection
    return res, eng


def test_all_five_boxes_enabled_and_ticked(qtbot, scanned):
    _, eng = scanned
    w = MainWindow(eng)
    qtbot.addWidget(w)
    for kind in JADE_SOURCES:                # v7.22: the JADE section has no donghuastream_url -> that box is greyed
        cb = w.boxes[kind]
        assert cb.isEnabled() and cb.isChecked() and cb.toolTip() == "", kind
    assert not w.boxes["donghuastream"].isEnabled() and "donghuastream_url" in w.boxes["donghuastream"].toolTip()


def test_greyed_box_tooltip_says_how(qtbot, scanned):
    _, eng = scanned
    eng.cfg.sources = [s for s in eng.cfg.sources if s.kind != "animekill"]
    w = MainWindow(eng)
    qtbot.addWidget(w)
    cb = w.boxes["animekill"]
    assert not cb.isEnabled() and not cb.isChecked()
    assert "animekill_url" in cb.toolTip() and "Find show" in cb.toolTip()


def test_tree_lists_lmanime_and_animekill_alternatives(qtbot, scanned):
    res, eng = scanned
    w = MainWindow(eng)
    qtbot.addWidget(w)
    w.on_scan_finished(res.items, res.can_stage)
    e26 = w.tree.episode_node("S03E26")
    assert e26 is not None
    groups = {e26.child(i).text(0): e26.child(i) for i in range(e26.childCount())}
    assert sorted(groups) == sorted(JADE_SOURCES[:-1])
    lm = groups["lmanime"]
    assert lm.childCount() >= 1
    lm_items = [w.tree.item_at(lm.child(i)) for i in range(lm.childCount())]
    assert all(it is not None and it.source == "lmanime" and it.post_url.endswith("episode-94/") for it in lm_items)
    assert groups["animekill"].childCount() >= 1
