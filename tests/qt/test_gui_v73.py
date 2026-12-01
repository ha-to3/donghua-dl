"""v7.3 GUI: after an offline Jade Dynasty scan the tree has no episode row below 1 (lmanime absolute 1..68 are
ignored), and the status line carries the per-source lines: posts outside S3 and pages cut by the request budget."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import pytest  # noqa: E402

pytest.importorskip("PyQt6")

from gui.app import MainWindow  # noqa: E402
from tests.test_v72 import JADE, write  # noqa: E402
from tests.test_v73 import GENERAL, BudgetWorker, gui_scan  # noqa: E402


@pytest.fixture
def scanned(tmp_path):
    write(str(tmp_path), ".env", "")
    write(str(tmp_path), "settings.ini", GENERAL + "request_budget = 10\n" + JADE)
    res, eng, fw, _ = gui_scan(str(tmp_path), BudgetWorker)
    eng.vpn_probe = lambda: True
    eng.shutdown = lambda: None
    return res, eng, fw


def test_tree_has_no_episode_below_one(qtbot, scanned):
    res, eng, _ = scanned
    w = MainWindow(eng)
    qtbot.addWidget(w)
    w.on_scan_finished(res.items, res.can_stage)
    eps = [w.tree.topLevelItem(i).text(0) for i in range(w.tree.topLevelItemCount())]
    assert eps and not [t for t in eps if t.startswith(("S03E-", "S03E00"))], eps[:5]
    assert w.tree.episode_node("S03E26") is not None


def test_status_line_has_budget_and_out_of_season_lines(qtbot, scanned):
    res, eng, fw = scanned
    w = MainWindow(eng)
    qtbot.addWidget(w)
    w.on_scan_finished(res.items, res.can_stage)
    full = w.message.toolTip() or w.message.text()
    n = fw.cut["lmanime"]
    assert n > 0
    assert f"lmanime: {n} episode pages not fetched: request budget (10)." in full
    assert "lmanime: 68 posts outside S3 ignored." in full
    assert full.startswith(("Scan finished.", "Sonarr is unavailable"))
