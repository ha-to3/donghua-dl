"""v7.9 Qt checks (offscreen): the scan progress area shows / hides and follows the engine's progress snapshots
(fake engine, no docker, no network); text never clips at 100 / 125 / 150 %, dark and light."""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import pytest

pytest.importorskip("PyQt6")
from gui import progress as P
from gui import tree as tr
from gui.app import MainWindow
from tests.qt.test_gui_v6 import FakeEngine as BaseEngine


class Eng(BaseEngine):
    def __init__(self):
        super().__init__()
        self.progress = P.ScanProgress()
        self.on_progress = lambda snap: None


def mid_scan(clock=None):
    sp = P.ScanProgress(clock=clock or (lambda: 0.0))
    sp.begin([("jd-ax", "animexin"), ("jd-lm", "lmanime"), ("jd-ak", "animekill")], 40)
    sp.feed("[vpn-check] OK: traffic leaves through the VPN.")
    sp.source_start("jd-ax")
    sp.feed("    'Jade Dynasty': 9 posts; fetching 2 episode pages ...")
    sp.source_start("jd-lm")
    sp.feed("    'Jade Dynasty': 12 posts; fetching 4 episode pages ...")
    sp.feed("[lmanime-pages] 2/4 jade-dynasty-episode-69: ['dailymotion:en', 'ok.ru:en']")
    return sp


@pytest.fixture
def win(qtbot):
    w = MainWindow(Eng())
    qtbot.addWidget(w)
    w.show()
    return w


def test_hidden_until_a_scan_runs(win):
    assert not win.progress_box.isVisible()


def test_shows_text_stage_and_sources_from_engine_signals(win, qtbot):
    win.set_busy(True)
    win.engine.on_progress(mid_scan().snapshot())          # the signal the real engine emits (queued Bridge signal)
    qtbot.waitUntil(lambda: win.progress_box.isVisible(), timeout=2000)
    box = win.progress_box
    assert box.bar.format().startswith("Scanning - ") and "%" in box.bar.format()
    assert box.bar.value() == mid_scan().snapshot()["percent"] > 0
    assert box.stage.text() == "lmanime: episode pages 2/4"
    assert "animexin done" in box.sources.text() and "animekill waiting" in box.sources.text()
    assert "lmanime scanning" in box.sources.text()


def test_updates_follow_new_snapshots_and_hide_when_scan_ends(win, qtbot):
    sp = mid_scan()
    win.set_busy(True)
    win.engine.on_progress(sp.snapshot())
    qtbot.waitUntil(lambda: win.progress_box.isVisible(), timeout=2000)
    before = win.progress_box.bar.value()
    sp.feed("[lmanime-pages] 3/4 jade-dynasty-episode-70: ['ok.ru:en']")
    win.engine.on_progress(sp.snapshot())
    qtbot.waitUntil(lambda: win.progress_box.bar.value() > before, timeout=2000)
    assert win.progress_box.stage.text() == "lmanime: episode pages 3/4"
    win.on_scan_finished([], True)                           # scan done -> the area disappears
    assert not win.progress_box.isVisible()


def test_hides_on_failed_scan_and_ignores_late_snapshots(win, qtbot):
    win.set_busy(True)
    win.engine.on_progress(mid_scan().snapshot())
    qtbot.waitUntil(lambda: win.progress_box.isVisible(), timeout=2000)
    win.on_scan_failed("boom")
    assert not win.progress_box.isVisible()
    win.on_progress(mid_scan().snapshot())                   # a queued snapshot that arrives after the end
    assert not win.progress_box.isVisible()


@pytest.mark.parametrize("dark", [True, False])
@pytest.mark.parametrize("scale", [1.0, 1.25, 1.5])
def test_nothing_clips_at_any_scale_or_theme(win, qtbot, scale, dark):
    from PyQt6.QtGui import QFont
    win.dark_action.setChecked(dark)
    f = QFont("Segoe UI")
    f.setPointSizeF(9 * scale)
    win.setFont(f)
    box = win.progress_box
    box.restyle()
    win.set_busy(True)
    win.on_progress(mid_scan().snapshot())
    win.resize(980, 620)
    qtbot.wait(50)
    fm = box.bar.fontMetrics()
    assert box.bar.height() >= tr.min_row_height(fm)
    assert box.bar.height() >= fm.height() + 8 - 1
    text = box.bar.format()
    assert fm.horizontalAdvance(text) < box.bar.width()
    for lb in (box.stage, box.sources):
        assert lb.height() >= lb.fontMetrics().height()
        assert lb.fontMetrics().horizontalAdvance(lb.text()) <= lb.width() + 2
    assert box.geometry().bottom() <= win.height()
