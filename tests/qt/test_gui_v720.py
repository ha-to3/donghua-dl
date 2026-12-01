"""v7.20 Qt checks (pytest-qt, offscreen, fake engines, no docker, no network): the download queue runs up to N rows at
once (N=1 = the old serial order), refills a slot as soon as a row finishes, cancels every running row and starts no
new one, keeps each row's progress lines apart; the "At once" spin box (1-5, default 2) saves when changed and is
disabled while a queue runs."""
import os
import sys
import threading
import time
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import pytest

pytest.importorskip("PyQt6")
from PyQt6.QtCore import Qt

from donghua import dlprogress as D
from donghua.settings import Settings
from gui import model as m
from gui import progress as P
from gui.app import MainWindow, QueueThread
from tests.qt.test_gui_v6 import FakeEngine as BaseEngine
from tests.qt.test_gui_v6 import items

MB = 1024 * 1024
WAIT = 10
DIRECT = Qt.ConnectionType.DirectConnection        # slots run in the emitting thread: no event loop needed here


class SchedEngine:
    """download_one is scripted per row: script(rid, on_pct, on_line) -> (state, detail). Records concurrency."""

    def __init__(self, script=None):
        self.script = script
        self.lock = threading.Lock()
        self.running = self.max_running = 0
        self.started, self.finished = [], []
        self.cancel_calls = 0
        self.cancelled = threading.Event()
        self.began = 0

    def begin_downloads(self):
        self.began += 1

    def cancel_downloads(self):
        self.cancel_calls += 1
        self.cancelled.set()

    def download_one(self, rid, on_pct, on_line=None):
        with self.lock:
            self.started.append(rid)
            self.running += 1
            self.max_running = max(self.max_running, self.running)
        try:
            return self.script(rid, on_pct, on_line) if self.script else (m.STAGED, "")
        finally:
            with self.lock:
                self.running -= 1
                self.finished.append(rid)


def make_queue(qapp, engine, n_rows, parallel):
    q = QueueThread(engine, list(range(n_rows)), [(f"S01E{i + 1:02d}", "animexin / ok.ru") for i in range(n_rows)],
                    parallel=parallel)
    q.states, q.done = {}, []
    q.row_status.connect(lambda rid, st, det: q.states.__setitem__(rid, (st, det)), DIRECT)
    q.queue_finished.connect(lambda info: q.done.append(info), DIRECT)
    return q


def run_in_thread(q):
    t = threading.Thread(target=q.run)
    t.start()
    return t


def wait_for(cond, timeout=WAIT):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_n1_is_serial_in_order(qapp):
    def script(rid, on_pct, on_line):
        time.sleep(0.02)
        return m.STAGED, ""
    eng = SchedEngine(script)
    q = make_queue(qapp, eng, 4, 1)
    q.run()
    assert eng.started == [0, 1, 2, 3]
    assert eng.finished == [0, 1, 2, 3]
    assert eng.max_running == 1
    assert q.done == [{"ran": [0, 1, 2, 3]}]
    assert eng.began == 1


def test_n3_runs_three_at_once(qapp):
    barrier = threading.Barrier(3, timeout=WAIT)

    def script(rid, on_pct, on_line):
        barrier.wait()                              # only passes when 3 rows are inside at the same time
        return m.STAGED, ""
    eng = SchedEngine(script)
    q = make_queue(qapp, eng, 3, 3)
    q.run()
    assert eng.max_running == 3
    assert all(q.states[r][0] == m.STAGED for r in range(3))


def test_parallel_larger_than_rows_and_cap(qapp):
    eng = SchedEngine()
    q = make_queue(qapp, eng, 2, 5)
    q.run()
    assert sorted(eng.started) == [0, 1]
    assert eng.max_running <= 2


def test_slot_refill_starts_next_row_when_one_finishes(qapp):
    release = {i: threading.Event() for i in range(5)}
    started = {i: threading.Event() for i in range(5)}

    def script(rid, on_pct, on_line):
        started[rid].set()
        release[rid].wait(WAIT)
        return m.STAGED, ""
    eng = SchedEngine(script)
    q = make_queue(qapp, eng, 5, 2)
    t = run_in_thread(q)
    assert started[0].wait(WAIT) and started[1].wait(WAIT)
    time.sleep(0.1)
    assert not started[2].is_set()                  # N=2: the third row waits
    release[0].set()
    assert started[2].wait(WAIT)                    # ... and starts as soon as row 0 is done, row 1 still running
    assert not release[1].is_set() and not started[3].is_set()
    release[1].set()
    assert started[3].wait(WAIT)
    for r in release.values():
        r.set()
    t.join(WAIT)
    assert not t.is_alive()
    assert eng.max_running == 2
    assert sorted(eng.finished) == [0, 1, 2, 3, 4]
    assert q.done[0]["ran"] and sorted(q.done[0]["ran"]) == [0, 1, 2, 3, 4]


def test_cancel_stops_all_running_and_starts_no_new_row(qapp):
    both = threading.Barrier(2, timeout=WAIT)
    stop = threading.Event()

    def script(rid, on_pct, on_line):
        both.wait()
        stop.wait(WAIT)                             # the "worker process" runs until cancel_downloads()
        return m.CANCELLED, "cancelled"
    eng = SchedEngine(script)
    orig = eng.cancel_downloads

    def cancel():
        orig()
        stop.set()                                  # killing the workers ends the running downloads
    eng.cancel_downloads = cancel
    q = make_queue(qapp, eng, 5, 2)
    t = run_in_thread(q)
    assert wait_for(lambda: eng.running == 2)
    q.cancel()
    assert eng.cancelled.wait(WAIT)
    t.join(WAIT)
    assert not t.is_alive()
    assert eng.cancel_calls == 1
    assert sorted(eng.started) == [0, 1]                                 # no third row ever started
    assert {q.states[r][0] for r in range(5)} == {m.CANCELLED}          # running ones and the never-started ones
    assert q.done == [{"ran": []}]                                       # nothing counts as run / staged
    assert q.queue.counts()["skipped"] == 5
    assert q.queue.eps[0].state == "skipped"


def test_cancel_without_a_kill_hook_finishes_the_running_rows_only(qapp):
    """A fake engine without cancel_downloads (older engines): running rows finish, nothing new starts."""
    gate = threading.Event()

    def script(rid, on_pct, on_line):
        gate.wait(WAIT)
        return m.STAGED, ""
    eng = SchedEngine(script)
    eng.cancel_downloads = None
    q = make_queue(qapp, eng, 4, 2)
    t = run_in_thread(q)
    assert wait_for(lambda: eng.running == 2)
    q.cancel()
    gate.set()
    t.join(WAIT)
    assert sorted(eng.started) == [0, 1]
    assert q.states[2][0] == q.states[3][0] == m.CANCELLED
    assert q.states[0][0] == q.states[1][0] == m.STAGED


def test_lines_stay_with_their_row_and_overall_is_the_sum(qapp):
    both = threading.Barrier(2, timeout=WAIT)
    checked = threading.Event()
    seen = {}

    def script(rid, on_pct, on_line):
        on_line(D.format_line("e", (10 if rid == 0 else 80) * MB, 100 * MB, 1_000_000 * (rid + 1)))
        both.wait()                                 # both rows have reported
        if rid == 0:
            q = holder["q"]
            seen["eps"] = [(e.downloaded, e.speed) for e in q.queue.eps]
            seen["work"] = q.queue.work()
            seen["line"] = q.queue.current_line()
            checked.set()
        checked.wait(WAIT)
        return m.STAGED, ""
    eng = SchedEngine(script)
    holder = {}
    q = holder["q"] = make_queue(qapp, eng, 2, 2)
    q.run()
    assert seen["eps"] == [(10 * MB, 1_000_000), (80 * MB, 2_000_000)]
    assert seen["work"][0] == 90 * MB
    assert "S01E01 10%" in seen["line"] and "S01E02 80%" in seen["line"]
    assert q.queue.counts()["done"] == 2


def test_per_row_progress_signal_carries_the_row_id(qapp):
    got = []

    def script(rid, on_pct, on_line):
        on_pct(10.0 * (rid + 1))
        return m.STAGED, ""
    eng = SchedEngine(script)
    q = make_queue(qapp, eng, 3, 3)
    q.row_progress.connect(lambda rid, pct: got.append((rid, pct)), DIRECT)
    q.run()
    assert sorted(got) == [(0, 10.0), (1, 20.0), (2, 30.0)]


def test_an_exception_in_one_row_does_not_stop_the_others(qapp):
    def script(rid, on_pct, on_line):
        if rid == 1:
            raise RuntimeError("boom")
        return m.STAGED, ""
    eng = SchedEngine(script)
    q = make_queue(qapp, eng, 3, 2)
    q.run()
    assert q.states[1] == (m.ERROR, "boom")
    assert q.states[0][0] == q.states[2][0] == m.STAGED
    assert q.queue.counts() == {"done": 2, "failed": 1, "skipped": 0}


# ---------------------------------------------------------------- the spin box in the main window
class ParEngine(BaseEngine):
    def __init__(self, parallel=None):
        super().__init__()
        self.progress = P.ScanProgress()
        self.on_progress = lambda snap: None
        self.par_saved = []
        self.gate = None
        if parallel is not None:
            self.cfg = SimpleNamespace(max_parallel_downloads=parallel)

    def save_parallel_downloads(self, n):
        self.par_saved.append(n)
        return n

    def download_one(self, rid, on_pct, on_line=None):
        self.ran.append(rid)
        if self.gate:
            self.gate.wait(WAIT)
        return m.STAGED, ""


def test_spin_box_range_default_and_save(qtbot):
    assert Settings.max_parallel_downloads == 2               # Config default (no key in settings.ini)
    win = MainWindow(ParEngine(parallel=Settings.max_parallel_downloads))
    qtbot.addWidget(win)
    win.show()
    spin = win.parallel_spin
    assert (spin.minimum(), spin.maximum()) == (1, 5)
    assert spin.value() == 2                                  # shows the config default
    assert "one at a time" in spin.toolTip()
    assert win.engine.par_saved == []                         # showing the stored value saves nothing
    spin.setValue(4)
    assert win.engine.par_saved == [4]
    spin.setValue(9)                                          # the box itself clamps
    assert spin.value() == 5 and win.engine.par_saved == [4, 5]


def test_engine_stub_without_config_runs_serially(qtbot):
    win = MainWindow(ParEngine())
    qtbot.addWidget(win)
    assert win.parallel_spin.value() == 1


def test_spin_box_shows_the_configured_value(qtbot):
    win = MainWindow(ParEngine(parallel=3))
    qtbot.addWidget(win)
    assert win.parallel_spin.value() == 3
    assert win.engine.par_saved == []


def test_spin_box_disabled_while_a_queue_runs_and_queue_keeps_its_n(qtbot):
    eng = ParEngine(parallel=3)
    win = MainWindow(eng)
    qtbot.addWidget(win)
    win.show()
    win.on_scan_finished(items(), True)
    assert win.parallel_spin.isEnabled()
    eng.gate = threading.Event()
    win.on_dl_clicked()
    qtbot.waitUntil(lambda: win._queue is not None and win._queue.isRunning(), timeout=5000)
    assert not win.parallel_spin.isEnabled()
    assert win._queue.parallel == 3
    eng.gate.set()
    qtbot.waitUntil(lambda: win._queue is None, timeout=8000)
    assert win.parallel_spin.isEnabled()


def test_window_queue_with_n1_runs_rows_in_order(qtbot):
    eng = ParEngine(parallel=1)
    win = MainWindow(eng)
    qtbot.addWidget(win)
    win.on_scan_finished(items(), True)
    win.on_dl_clicked()
    qtbot.waitUntil(lambda: win._queue is None, timeout=8000)
    assert eng.ran == sorted(eng.ran)                         # N=1: the old serial order
    assert [i.state for i in win.model.items[:1]] == [m.STAGED]
