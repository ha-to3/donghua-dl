"""v7.16 Qt checks (offscreen, fake engine, no network): "Rescan fresh" asks the engine for a cache-free scan,
"Cancel scan" stops a running scan and leaves the window usable, owned episodes are one locked row."""
import os
import sys
import threading

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import pytest  # noqa: E402

pytest.importorskip("PyQt6")

from donghua import planner  # noqa: E402
from gui import model as m  # noqa: E402
from gui import tree as tr  # noqa: E402
from gui.app import MainWindow  # noqa: E402
from gui.engine import ScanCancelled  # noqa: E402
from tests.qt.test_gui_v7 import FakeEngine  # noqa: E402


class Result:
    def __init__(self, items):
        self.items, self.can_stage = items, True


def owned_items():
    out = []
    for i, (ep, st, reason) in enumerate([(1, "owned", "already in Sonarr"), (2, "staged", "already staged"),
                                          (3, "new", "")]):
        e = planner.Entry(f"amx{ep}", f"Ep {ep}", 1300.0, source="animexin", mirror="ok.ru", has_1080=True,
                          max_height=1080)
        out.append(m.make_item(i, planner.Row(e, st, 1, ep, series="Renegade Immortal", reason=reason)))
    return out


class ScanEngine(FakeEngine):
    def __init__(self, home=None, block=False):
        super().__init__(home)
        self.calls, self.cancelled = [], 0
        self.gate = threading.Event()
        if not block:
            self.gate.set()

    def scan(self, kinds, selection=None, fresh=False):
        self.calls.append(fresh)
        self.gate.wait(10)
        if self.cancelled:
            raise ScanCancelled("Scan cancelled")
        return Result(owned_items())

    def cancel_scan(self):
        self.cancelled += 1
        self.gate.set()


def make(qtbot, tmp_path, **kw):
    w = MainWindow(ScanEngine(str(tmp_path), **kw))
    qtbot.addWidget(w)
    w.show()
    return w


def test_rescan_fresh_button_next_to_scan(qtbot, tmp_path):
    w = make(qtbot, tmp_path)
    assert w.fresh_btn.text() == "Rescan fresh" and w.fresh_btn.isVisible()
    assert w.fresh_btn.isEnabled() == w.scan_btn.isEnabled() is True
    assert "probe cache" in w.fresh_btn.toolTip()
    w.scan_btn.click()
    qtbot.waitUntil(lambda: not w.busy, timeout=5000)
    w.fresh_btn.click()
    qtbot.waitUntil(lambda: len(w.engine.calls) == 2 and not w.busy, timeout=5000)
    assert w.engine.calls == [False, True]


def test_cancel_scan_stops_and_window_stays_usable(qtbot, tmp_path):
    w = make(qtbot, tmp_path, block=True)
    w.scan_btn.click()
    qtbot.waitUntil(lambda: w.engine.calls == [False], timeout=5000)
    assert w.busy and w.cancel_scan_btn.isVisible() and not w.fresh_btn.isVisible()
    w.cancel_scan_btn.click()
    qtbot.waitUntil(lambda: not w.busy, timeout=5000)
    assert w.engine.cancelled == 1
    assert w.message.text() == "Scan cancelled - no worker left running."
    assert not w.cancel_scan_btn.isVisible() and w.fresh_btn.isVisible() and w.scan_btn.isEnabled()


def test_owned_row_is_locked_with_reason(qtbot, tmp_path):
    w = make(qtbot, tmp_path)
    w.scan_btn.click()
    qtbot.waitUntil(lambda: not w.busy, timeout=5000)
    rows = {i.episode: i for i in w.model.items}
    assert rows[1].status == "owned" and not rows[1].checkable
    assert m.SKIP_LABELS["owned"] == "already in Sonarr"
    assert rows[2].status == "staged" and not rows[2].checkable
    assert rows[3].checkable
    pick = w.tree.episode_node("S01E01").text(tr.COL_PICK)                  # one locked row with its reason
    assert pick == "already in Sonarr", pick
    assert w.tree.episode_node("S01E02").text(tr.COL_PICK) == "already staged"
