"""v7.6 tree: a failing source lists every mirror as its own row, in page order, locked, with its own text."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import pytest  # noqa: E402

pytest.importorskip("PyQt6")

from donghua import planner  # noqa: E402
from gui import model as m  # noqa: E402
from gui.app import MainWindow  # noqa: E402
from tests.test_v72 import GENERAL, JADE, write  # noqa: E402
from tests.test_v75 import scan  # noqa: E402
from tests.test_v76 import E6_SCRIPT, SE  # noqa: E402


def test_e6_four_mirror_rows_locked_in_page_order(qtbot, tmp_path):
    from gui.engine import Engine
    write(str(tmp_path), "settings.ini", GENERAL + JADE)
    eng = Engine(str(tmp_path))
    eng.load_config()
    eng.vpn_probe = lambda: True
    eng.shutdown = lambda: None
    w = MainWindow(eng)
    qtbot.addWidget(w)
    _, e6, _ = scan(E6_SCRIPT)
    rows = planner.build_plan([e6], series="Jade Dynasty", default_season=3, sonarr_eps=SE, alternatives=True,
                              target_season=3)
    w.model.set_items([m.make_item(n, r) for n, r in enumerate(rows)])
    ep = w.tree.topLevelItem(0)
    grp = ep.child(0)
    assert grp.text(3) == "0 of 4 usable"
    kids = [grp.child(i) for i in range(grp.childCount())]
    assert [k.text(0) for k in kids] == ["ok.ru", "dailymotion #1", "dailymotion #2", "rumble"]
    assert [k.text(3) for k in kids] == [
        "skipped: error: Unable to extract player", "skipped: error: Not found",
        "1080p (1920x816) - locked: ambiguous subs (MULTI SUB label)", "skipped: error: HTTP 403"]
    assert all(k.checkState(0) is None or not (k.flags() & k.flags().ItemIsUserCheckable) for k in kids)
    assert "HTTP Error 403" in kids[3].toolTip(3)
