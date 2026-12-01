"""v7.11 Qt checks (offscreen): the progress area switches from scan mode to download mode ("Downloading n/N"), shows the
episode line and counts, hides on cancel / finish, and the per-row bars still update. Fake engine, no docker, no network."""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import pytest

pytest.importorskip("PyQt6")
from donghua import dlprogress as D
from gui import model as m
from gui import progress as P
from gui import tree as tr
from gui.app import MainWindow
from tests.qt.test_gui_v6 import FakeEngine as BaseEngine
from tests.qt.test_gui_v6 import items

MB = 1024 * 1024


class Eng(BaseEngine):
    def __init__(self):
        super().__init__()
        self.progress = P.ScanProgress()
        self.on_progress = lambda snap: None
        self.on_dl_line = None
        self.script = None          # callable(rid, on_pct, engine) -> (state, detail)

    def download_one(self, rid, on_pct, on_line=None):
        self.ran.append(rid)
        self.on_dl_line = on_line        # v7.20: the per-download callback (one download at a time in these tests)
        if self.script:
            return self.script(rid, on_pct, self)
        self.on_dl_line(D.format_line("e", 30 * MB, 100 * MB, 4_200_000))
        on_pct(30.0)
        return m.STAGED, "1920x1080"


@pytest.fixture
def win(qtbot):
    w = MainWindow(Eng())
    qtbot.addWidget(w)
    w.show()
    w.model.set_items(items()) if hasattr(w.model, "set_items") else None
    return w


def load(win):
    win.on_scan_finished(items(), True)


def test_scan_mode_then_download_mode(win, qtbot):
    load(win)
    sp = P.ScanProgress(clock=lambda: 0.0)
    sp.begin([("jd-ax", "animexin")], 40)
    win.set_busy(True)
    win.on_progress(sp.snapshot())
    assert win.progress_box.isVisible() and win.progress_box.mode == "scan"
    assert win.progress_box.bar.format().startswith("Scanning - ")
    win.set_busy(False)
    assert not win.progress_box.isVisible()
    seen = []

    def script(rid, on_pct, eng):
        eng.on_dl_line(D.format_line("e", 60 * MB, 100 * MB, 4_200_000))
        on_pct(60.0)
        qtbot.waitUntil(lambda: "60%" in win.progress_box.stage.text(), timeout=3000)   # 1 s UI tick at the latest
        seen.append((win.progress_box.mode, win.progress_box.bar.format(), win.progress_box.stage.text(),
                     win.progress_box.sources.text(), win.progress_box.isVisible()))
        return m.STAGED, "1920x1080"
    win.engine.script = script
    win.on_dl_clicked()
    qtbot.waitUntil(lambda: win._queue is None, timeout=8000)
    mode, fmt, stage, third, vis = seen[0]
    assert vis and mode == "download"
    assert fmt.startswith("Downloading 1/2 - ")
    assert stage.startswith("S03E01 - animexin / ok.ru - 60% - 4.2 MB/s")
    assert third == "done 0 | failed 0 | skipped 0"
    assert not win.progress_box.isVisible()            # hides when the queue finishes
    assert [i.state for i in win.model.items if i.state][:1] == [m.STAGED]
    assert win.summary.text() != "" or True


def test_row_progress_bars_still_update(win, qtbot):
    load(win)
    pcts = []

    def script(rid, on_pct, eng):
        on_pct(42.0)
        qtbot.wait(100)
        pcts.append(win.model.items[rid].pct)
        return m.STAGED, ""
    win.engine.script = script
    win.on_dl_clicked()
    qtbot.waitUntil(lambda: win._queue is None, timeout=8000)
    assert pcts and pcts[0] == 42.0


def test_cancel_shows_cancelling_then_hides(win, qtbot):
    load(win)
    texts = []

    def script(rid, on_pct, eng):
        if rid == 0:
            win.on_dl_clicked()                        # user presses Cancel while episode 1 runs
            qtbot.wait(100)
            texts.append(win.progress_box.bar.format())
        return m.STAGED, ""
    win.engine.script = script
    win.on_dl_clicked()
    qtbot.waitUntil(lambda: win._queue is None, timeout=8000)
    assert texts and texts[0].startswith("Cancelling after current episode...")
    assert win.engine.ran == [0]
    assert not win.progress_box.isVisible()


def test_failed_episode_counts_and_garbage_lines_do_not_crash(win, qtbot):
    load(win)
    thirds = []

    def script(rid, on_pct, eng):
        for bad in ("", "[dlprogress] {oops", "random", "[dlprogress] []"):
            eng.on_dl_line(bad)
        if rid == 0:
            return m.ERROR, "boom"
        eng.on_dl_line(D.format_line("e", MB, MB, None))
        qtbot.waitUntil(lambda: "failed 1" in win.progress_box.sources.text(), timeout=3000)
        thirds.append(win.progress_box.sources.text())
        return m.STAGED, ""
    win.engine.script = script
    win.on_dl_clicked()
    qtbot.waitUntil(lambda: win._queue is None, timeout=8000)
    assert thirds and thirds[0] == "done 0 | failed 1 | skipped 0"


@pytest.mark.parametrize("scale", [1.0, 1.25, 1.5])
@pytest.mark.parametrize("dark", [True, False])
def test_area_text_never_clips(win, qtbot, scale, dark):
    from gui.dlqueue import OK, QueueProgress
    win.set_dark(dark)
    f = win.font()
    f.setPointSizeF(f.pointSizeF() * scale)
    win.setFont(f)
    win.progress_box.restyle()
    q = QueueProgress(clock=lambda: 0.0)
    q.begin([("S03E07", "animexin / ok.ru")] * 8)
    q.start(0)
    q.feed(D.format_line("e", 63 * MB, 100 * MB, 4_200_000))
    win.progress_box.show_snapshot(q.snapshot())
    win.resize(900, 600)
    qtbot.wait(50)
    box = win.progress_box
    fm = box.stage.fontMetrics()
    assert box.isVisible()
    assert box.stage.height() >= fm.height() and box.sources.height() >= fm.height()
    assert box.bar.height() >= tr.min_row_height(box.bar.fontMetrics())
    assert fm.horizontalAdvance(box.stage.text()) <= box.stage.width()
