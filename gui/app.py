"""PyQt6 window: source select -> episode tree (v7, mockup A) -> live downloads. All work runs in QThreads.
Dark theme by default (View > Dark mode, saved in gui_prefs.json next to settings.ini - not in settings.ini)."""
from __future__ import annotations

import os
import threading
import time

from PyQt6.QtCore import QAbstractTableModel, QModelIndex, QSize, Qt, QThread, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import QActionGroup, QColor, QDesktopServices, QGuiApplication, QIcon, QPixmap
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMenu,
                             QMenuBar, QMessageBox, QProgressBar,
                             QPushButton, QSizePolicy, QSpinBox, QStackedWidget, QTreeWidget, QTreeWidgetItem,
                             QVBoxLayout, QWidget)

from gui import model as m
from gui import tree as tr
from gui.dlqueue import FAILED, OK, SKIPPED, QueueProgress
from gui.tree import T
from gui import settings_dialog as sd
from donghua import netsettings, subspref
from donghua.settings import NO_SHOWS_MESSAGE

TITLE = "Donghua DL"
LITE_TITLE = "donghua-dl"
COLUMNS = ("", "Show", "S/E", "Source", "Mirror", "Quality", "Status")   # PlanModel columns (data model, not shown)
STATUS_COL = 6
SOURCE_LABELS = {"animexin": "animexin", "animekhor": "animekhor", "lmanime": "lmanime", "animekill": "animekill",
                 "donghuastream": "donghuastream", "youtube": "YouTube"}


def _muted_css() -> str:
    return f"color: {T['muted']};"


# ---------------------------------------------------------------- threads
class ScanThread(QThread):
    scan_finished = pyqtSignal(list, bool)       # items, can_stage
    failed = pyqtSignal(str)

    def __init__(self, engine, kinds, selection=None, fresh=False):
        super().__init__()
        self.engine, self.kinds, self.selection, self.fresh = engine, tuple(kinds), selection, bool(fresh)

    def run(self):
        try:
            if self.fresh:          # v7.16 "Rescan fresh": the probe cache is ignored (and refreshed) for this scan
                res = self.engine.scan(self.kinds, self.selection, fresh=True)
            else:
                res = self.engine.scan(self.kinds, self.selection)
            self.scan_finished.emit(res.items, res.can_stage)
        except Exception as exc:                 # EngineError and anything unexpected: shown in the window, not a dialog
            self.failed.emit(str(exc) or type(exc).__name__)


class QueueThread(QThread):
    """The download queue. v7.20: up to `parallel` rows download at once: `parallel` worker threads (the QueueThread
    itself when it is 1 = exactly the old serial loop) each take the next row as soon as they are free, so a finished
    download refills its slot at once. Thread safety: the workers only call engine.download_one (safe to call
    concurrently) and emit Qt signals; the model, the widgets and the row states are touched on the GUI thread only
    (queued signal delivery). `queue` (QueueProgress) is internally locked."""
    row_progress = pyqtSignal(int, float)
    row_status = pyqtSignal(int, str, str)
    queue_finished = pyqtSignal(dict)
    progress = pyqtSignal(object)                # v7.11: overall queue progress snapshot (gui.dlqueue.QueueProgress)
    EMIT_EVERY = 0.25                            # at most ~4 snapshots per second

    def __init__(self, engine, row_ids, labels=None, parallel=1):
        super().__init__()
        self.engine, self.row_ids, self._cancel = engine, list(row_ids), False
        self.parallel = max(1, int(parallel or 1))       # the N this queue started with (fixed while it runs)
        self.queue = QueueProgress()
        self.queue.begin(labels if labels is not None else [(str(r), "") for r in self.row_ids])
        self._last_emit = 0.0
        self._emit_lock = threading.Lock()
        self._take_lock = threading.Lock()       # guards _next and _done
        self._next = 0                           # index of the next row to start
        self._done: list = []

    def cancel(self):
        """No new row starts and every running download is stopped (its worker process killed)."""
        self._cancel = True
        self.queue.cancel()
        self._emit(force=True)
        stop = getattr(self.engine, "cancel_downloads", None)
        if stop:                                 # `docker rm -f` can take a while: not on the GUI thread
            threading.Thread(target=stop, name="cancel-downloads", daemon=True).start()

    def _emit(self, force=False):
        with self._emit_lock:
            now = time.monotonic()
            if not (force or now - self._last_emit >= self.EMIT_EVERY):
                return
            self._last_emit = now
            snap = self.queue.snapshot()
        self.progress.emit(snap)

    def _on_line(self, i, line):
        """One worker line of row index i (that download's own callback: a line never reaches another row)."""
        if self.queue.feed(line, i):
            self._emit()

    def _take(self):
        with self._take_lock:
            if self._cancel or self._next >= len(self.row_ids):
                return None
            i = self._next
            self._next += 1
            return i

    def _work(self):
        while True:
            i = self._take()
            if i is None:
                return
            rid = self.row_ids[i]
            self.row_status.emit(rid, m.RUNNING, "")
            self.queue.start(i)
            self._emit(force=True)
            try:
                state, detail = self.engine.download_one(rid, lambda p, r=rid: self.row_progress.emit(r, p),
                                                         on_line=lambda ln, k=i: self._on_line(k, ln))
            except Exception as exc:
                state, detail = m.ERROR, str(exc) or type(exc).__name__
            if state == m.CANCELLED:             # stopped by Cancel before it staged anything
                self.queue.end(i, SKIPPED)
            else:
                with self._take_lock:
                    self._done.append(rid)
                self.queue.end(i, OK if state == m.STAGED else FAILED)
            self._emit(force=True)
            self.row_status.emit(rid, state, detail)

    def run(self):
        begin = getattr(self.engine, "begin_downloads", None)
        if begin:
            begin()
        self._emit(force=True)
        try:
            n = min(self.parallel, len(self.row_ids))
            if n <= 1:
                self._work()                     # N=1: the old serial loop, in this thread
            else:
                pool = [threading.Thread(target=self._work, name=f"download-{k}") for k in range(n)]
                for t in pool:
                    t.start()
                for t in pool:
                    t.join()
            for i in range(self._next, len(self.row_ids)):      # cancelled: the rows that never started
                self.queue.end(i, SKIPPED)
                self.row_status.emit(self.row_ids[i], m.CANCELLED, "")
        finally:
            self.queue.finish()
        self.queue_finished.emit({"ran": list(self._done)})


class CallThread(QThread):
    """Runs one short callable off the UI thread (VPN probe)."""
    done = pyqtSignal(object)

    def __init__(self, fn):
        super().__init__()
        self.fn = fn

    def run(self):
        try:
            self.done.emit(self.fn())
        except Exception:
            self.done.emit(None)


class ImportThread(QThread):
    """v7.12: copy staged episodes to the NAS import folder, ask Sonarr to import them, verify (off the UI thread)."""
    progress = pyqtSignal(str)
    finished_ok = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, engine, items):
        super().__init__()
        self.engine, self.items = engine, items

    def run(self):
        try:
            self.finished_ok.emit(self.engine.import_staged(self.items, self.progress.emit))
        except Exception as exc:     # noqa: BLE001 - engine/Sonarr messages never contain the key
            self.failed.emit(str(exc) or type(exc).__name__)


class ToolsThread(QThread):
    """Lite build: download / update the tools (engine.update_tools) off the UI thread, one progress line per step."""
    progress = pyqtSignal(str)
    finished_ok = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(self, engine):
        super().__init__()
        self.engine = engine

    def run(self):
        try:
            self.finished_ok.emit(self.engine.update_tools(progress=self.progress.emit)["ejs"])
        except Exception as exc:     # noqa: BLE001 - ToolError texts are plain words
            self.failed.emit(str(exc) or type(exc).__name__)


class FindThread(QThread):
    """Find show: one search per source through the VPN (engine.find_show)."""
    found = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self, engine, title, alt_titles=(), kinds=None):
        super().__init__()
        self.engine, self.title, self.alt_titles = engine, title, tuple(alt_titles)
        self.kinds = tuple(kinds) if kinds is not None else None    # v7.14: only the ticked sources are requested

    def run(self):
        try:
            kw = {"kinds": self.kinds} if self.kinds is not None else {}
            if self.alt_titles:
                kw["alt_titles"] = self.alt_titles
            res = self.engine.find_show(self.title, **kw)
            self.found.emit(res)
        except Exception as exc:
            self.failed.emit(str(exc) or type(exc).__name__)


class Bridge(QWidget):
    """Carries engine callbacks (called from worker threads) to the UI thread as queued signals."""
    vpn_state = pyqtSignal(str, bool, object)    # provider, connected, leak_ok (True / False / None = not checked)
    log = pyqtSignal(str)
    progress = pyqtSignal(object)                # scan progress snapshot dict (gui.progress.ScanProgress.snapshot)


class ScanProgressBox(QWidget):
    """v7.9: overall bar ("Scanning - 37% - about 2 min left"), the current stage and a per-source line.
    Hidden unless a scan runs. Heights follow the font (tr.min_row_height), so nothing clips at 125 / 150 %."""

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(3)
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        self.bar.setTextVisible(True)
        self.bar.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.stage = QLabel("")
        self.sources = QLabel("")
        for lb in (self.stage, self.sources):
            lb.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        for w in (self.bar, self.stage, self.sources):
            lay.addWidget(w)
        self._snap: dict = {}
        self.mode = "scan"
        self.restyle()
        self.setVisible(False)

    def restyle(self):
        fm = self.bar.fontMetrics()
        self.bar.setMinimumHeight(tr.min_row_height(fm))
        self.bar.setStyleSheet(
            f"QProgressBar {{ background: {T['track']}; color: {T['bar_text']}; border: 0; border-radius: 4px;"
            f" text-align: center; }} QProgressBar::chunk {{ background: {T['bar']}; border-radius: 4px; }}")
        self.stage.setStyleSheet(f"color: {T['text']};")
        self.sources.setStyleSheet(_muted_css())
        for lb in (self.stage, self.sources):
            lb.setMinimumHeight(fm.height() + 2)
        self.show_snapshot(self._snap)

    def show_snapshot(self, snap: dict):
        """Mode is explicit: snap["mode"] is "scan" (v7.9, per-source line) or "download" (v7.11, third line = counts)."""
        self._snap = snap or {}
        if not self._snap.get("active"):
            self.setVisible(False)
            return
        self.mode = self._snap.get("mode", "scan")
        self.bar.setValue(int(self._snap.get("percent", 0)))
        self.bar.setFormat(self._snap.get("text", ""))      # "37% - ..." : '%' + space is not a format token
        self._elide(self.stage, self._snap.get("stage", ""))
        if self.mode == "download":
            third = self._snap.get("detail", "")
        else:
            third = "  |  ".join(f"{name} {status}" for name, status in self._snap.get("sources", ()))
        self._elide(self.sources, third)
        self.setVisible(True)

    def _elide(self, label: QLabel, text: str):
        label.setToolTip(text)
        label.setText(label.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, max(200, label.width() or 900)))

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        if self._snap.get("active"):
            self.show_snapshot(self._snap)

    def reset(self):
        self.show_snapshot({})


# ---------------------------------------------------------------- table model + delegate
class PlanModel(QAbstractTableModel):
    changed = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.items: list = []
        self.locked = False                      # True while a scan / download runs: ticks cannot change
        self.subs_mode = "any"                   # v7.19: toolbar "Subs" (default picks, hidden mirrors)
        self.seasons = None                      # per-page show: {season: (with file, episodes)} -> season headers
        self.warnings: list = []                 # per-page show: pages that gave zero rows (greyed tree rows)
        self.downloaded = None                   # per-page show without Sonarr: {season: (downloaded, episodes | None)}
        self.gate = m.AmbiguousGate(lambda it: self.confirm_ambiguous(it))   # ticking an ambiguous-subs mirror asks once per session

    def confirm_ambiguous(self, item) -> bool:
        """The Yes/No box for the first ambiguous-mirror tick of the session (tests replace this method)."""
        box = QMessageBox(QMessageBox.Icon.Warning, "Unverified subtitles", m.ambiguous_prompt(item),
                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        return box.exec() == QMessageBox.StandardButton.Yes

    def set_items(self, items, seasons=None, warnings=(), downloaded=None):
        self.beginResetModel()
        self.seasons, self.warnings, self.downloaded = seasons, list(warnings), downloaded
        self.items = list(items)
        self.endResetModel()
        self.changed.emit()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.items)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return COLUMNS[section]
        return None

    def flags(self, index):
        f = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        it = self.items[index.row()]
        if index.column() == 0 and it.checkable and not self.locked:
            f |= Qt.ItemFlag.ItemIsUserCheckable
        return f

    def _cell(self, it):
        return (None, it.show, it.se, it.source, it.mirror, it.quality, m.status_text(it))

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        it, col = self.items[index.row()], index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            return None if col == 0 else self._cell(it)[col]
        if role == Qt.ItemDataRole.CheckStateRole and col == 0:
            return Qt.CheckState.Checked if it.ticked else Qt.CheckState.Unchecked
        if role == Qt.ItemDataRole.UserRole:     # sort key
            if col == 0:
                return int(it.ticked)
            if col == 2:
                return (it.season if it.season is not None else 99) * 1000 + (it.episode or 0)
            return (self._cell(it)[col] or "").casefold()
        if role == Qt.ItemDataRole.UserRole + 1:
            return it
        if role == Qt.ItemDataRole.ToolTipRole and col in (0, STATUS_COL):
            return m.status_tooltip(it) or None
        if role == Qt.ItemDataRole.ForegroundRole and it.state == m.IDLE and (
                not it.checkable or (m.is_held(it) and not it.ticked)):     # v7.18: held rows greyed until ticked
            return QColor(T["muted"])
        return None

    def apply(self, fn):
        """Run a gui.model bulk/episode helper on the items (it ticks via set_tick), then repaint everything."""
        if self.locked or not self.items:
            return None
        res = fn(self.items)
        self.dataChanged.emit(self.index(0, 0), self.index(len(self.items) - 1, len(COLUMNS) - 1))
        self.changed.emit()
        return res

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        if role == Qt.ItemDataRole.CheckStateRole and index.column() == 0:
            it = self.items[index.row()]
            if not it.checkable or self.locked:
                return False
            # radio per episode: ticking one found source/mirror unticks the other row(s) of that episode
            on = Qt.CheckState(value) == Qt.CheckState.Checked
            for n in m.set_tick(self.items, index.row(), on, self.gate):
                self.dataChanged.emit(self.index(n, 0), self.index(n, 0))
            self.changed.emit()
            return it.ticked == on                  # False: an ambiguous tick was declined (the view repaints unticked)
        return False

    def touch(self, rid):
        self.dataChanged.emit(self.index(rid, 0), self.index(rid, len(COLUMNS) - 1))
        self.changed.emit()


# ---------------------------------------------------------------- main window
class RecentMenu(QMenu):
    """Recent shows. Left click = select (normal action); right click on an entry = forget it (signal)."""
    forget_requested = pyqtSignal(str)

    def mouseReleaseEvent(self, ev):
        act = self.actionAt(ev.position().toPoint())
        if ev.button() == Qt.MouseButton.RightButton and act is not None and act.data():
            self.close()
            self.forget_requested.emit(act.data())
            return
        super().mouseReleaseEvent(ev)


class MainWindow(QWidget):
    free_tick_changed = pyqtSignal(str, bool)       # v7.15: a free (no show selected) tick changed in the main window

    def __init__(self, engine):
        super().__init__()
        self.engine = engine
        self.lite = bool(getattr(engine, "lite", False))     # the Docker-free lite build: no VPN anywhere, Get tools
        self.setWindowTitle(LITE_TITLE if self.lite else TITLE)
        self.resize(980, 620)
        self.busy = False
        self.can_stage = True
        self.after_text = ""
        self._threads = set()
        self._queue = None
        self._close_when_done = False
        self._scan_thread = None             # v7.16: the running ScanThread (cancel / Rescan fresh)
        self._tools_thread = None            # lite build: the running ToolsThread
        self._popups = []
        self.bridge = Bridge()
        engine.on_vpn = self.bridge.vpn_state.emit
        engine.log = self.bridge.log.emit
        engine.on_progress = self.bridge.progress.emit
        self.bridge.vpn_state.connect(self.on_vpn_state)
        self.bridge.log.connect(self.on_log)
        self.bridge.progress.connect(self.on_progress)
        home = getattr(engine, "home", None)
        tr.apply_theme(tr.load_prefs(home).get("theme", "dark") if home else "dark")
        self._applying = False
        self.free_ticks = m.free_ticks_from_prefs(tr.load_prefs(home) if home else {})
        self._build()
        self.apply_sources()
        self.refresh()
        if self.lite:
            self.refresh_tools()
            return
        self.on_vpn_state(engine.provider, False, None)
        self.vpn_timer = QTimer(self)
        self.vpn_timer.timeout.connect(self.poll_vpn)
        self.vpn_timer.start(20000)
        QTimer.singleShot(200, self.poll_vpn)

    # ---- layout ----
    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 6, 12, 8)
        root.setSpacing(8)
        bar = QMenuBar(self)
        view = bar.addMenu("View")
        self.dark_action = view.addAction("Dark mode")
        self.dark_action.setCheckable(True)
        self.dark_action.setChecked(T.get("name", "dark") == "dark")
        self.dark_action.toggled.connect(self.set_dark)
        self.settings_action = view.addAction("Settings...")
        self.settings_action.triggered.connect(self.open_settings)
        root.setMenuBar(bar)
        # v7.23: vpn = none -> a permanent banner (never hidden while the setting is none; themed in _restyle)
        self.banner = QLabel(netsettings.BANNER_TEXT)
        self.banner.setObjectName("direct_banner")
        self.banner.setWordWrap(True)
        self.banner.setMargin(6)
        self.banner.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.banner.setHidden(self.lite or getattr(self.engine, "vpn_mode", "gluetun") != "none")
        if not self.lite:                  # lite build: no VPN, so no banner (the label stays a hidden, unused widget)
            root.addWidget(self.banner)
        else:                              # lite build: what is missing (tools) instead
            self.tools_banner = QLabel("")
            self.tools_banner.setObjectName("tools_banner")
            self.tools_banner.setWordWrap(True)
            self.tools_banner.setMargin(6)
            self.tools_banner.setAlignment(Qt.AlignmentFlag.AlignCenter)
            root.addWidget(self.tools_banner)
        top = QHBoxLayout()
        self.show_title = QLabel("Show:")
        self.show_name = QLabel("")
        self.recent_btn = QPushButton("Recent")
        self.recent_btn.setToolTip("Shows you picked before (and settings.ini presets). Choosing one selects it and starts "
                                   "the scan. Right-click an entry to forget it.")
        self.recent_menu = RecentMenu(self)
        self.recent_menu.forget_requested.connect(self.forget_recent)
        self.recent_btn.setMenu(self.recent_menu)
        for w in (self.show_title, self.show_name, self.recent_btn):
            top.addWidget(w)
        top.addSpacing(14)
        self.boxes = {}
        for kind in m.SOURCES:
            cb = QCheckBox(SOURCE_LABELS[kind])
            cb.toggled.connect(lambda on, k=kind: self._box_toggled(k, on))
            cb.toggled.connect(self.refresh)
            self.boxes[kind] = cb
            top.addWidget(cb)
        top.addStretch(1)
        self.find_btn = QPushButton("Find show...")
        self.find_btn.setToolTip("Search a title on " + ", ".join(SOURCE_LABELS[k] for k in m.SOURCES)
                                 + " and pick the sources to use")
        self.find_btn.clicked.connect(self.open_find)
        top.addWidget(self.find_btn)
        # choosing a show scans it at once; "Rescan" scans the selected show again WITHOUT the probe cache
        # (v7.16 fresh scan); "Cancel scan" stops every source
        self.fresh_btn = QPushButton("Rescan")
        self.fresh_btn.setToolTip("Scan the selected show again without the cache (every mirror is probed again, "
                                  "the cache is refreshed)")
        self.fresh_btn.clicked.connect(lambda: self.start_scan(fresh=True))
        self.cancel_scan_btn = QPushButton("Cancel scan")
        self.cancel_scan_btn.setToolTip("Stop all sources now (no worker container is left running)")
        self.cancel_scan_btn.clicked.connect(self.cancel_scan)
        self.cancel_scan_btn.setVisible(False)
        self.dl_btn = QPushButton(m.download_label(0))
        self.dl_btn.clicked.connect(self.on_dl_clicked)
        self.import_btn = QPushButton("Import staged now")
        self.import_btn.clicked.connect(self.on_import_clicked)
        for b in (self.fresh_btn, self.dl_btn):
            b.setMinimumWidth(110)
            top.addWidget(b)
            if b is self.fresh_btn:
                top.addWidget(self.cancel_scan_btn)
        # v7.20: downloads at the same time; remembered in settings.ini [general] max_parallel_downloads
        self.parallel_spin = QSpinBox()
        self.parallel_spin.setRange(1, 5)
        self.parallel_spin.setPrefix("At once: ")
        self.parallel_spin.setKeyboardTracking(False)          # typing saves on Enter / focus out, not on every digit
        self.parallel_spin.setToolTip("How many episodes download at the same time (1-5). 1 = one at a time. "
                                      "Changing it takes effect for the next queue; it cannot be changed while "
                                      "downloads run.")
        # the loaded config's value (Settings default 2); an engine stub without a config runs one at a time
        self.parallel_spin.setValue(getattr(getattr(self.engine, "cfg", None), "max_parallel_downloads", 1) or 1)
        self.parallel_spin.valueChanged.connect(self.on_parallel_changed)
        top.addWidget(self.parallel_spin)
        top.addWidget(self.import_btn)
        if self.lite:                                  # Import only exists once a Sonarr URL is configured (refresh)
            self.import_btn.setVisible(False)
            self.tools_btn = QPushButton("Get tools")
            self.tools_btn.setObjectName("tools_btn")
            self.tools_btn.clicked.connect(self.on_tools_clicked)
            top.addWidget(self.tools_btn)
        self.settings_btn = QPushButton("⚙")          # cogwheel
        self.settings_btn.setObjectName("settings_btn")
        self.settings_btn.setToolTip("Settings (folders, Sonarr, TMDB)" if not self.lite
                                     else "Settings (download folder, TMDB, Sonarr)")
        self.settings_btn.setFixedWidth(34)
        self.settings_btn.clicked.connect(self.open_settings)
        top.addWidget(self.settings_btn)
        root.addLayout(top)

        self.model = PlanModel()
        self.tree = tr.EpisodeTree(self.model)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.on_context_menu)
        self.model.changed.connect(self.refresh)

        bulk = QHBoxLayout()
        self.all_btn = QPushButton("Select all new")
        self.all_btn.setToolTip("Give every episode that has a usable source its default pick")
        self.all_btn.clicked.connect(lambda: self.bulk(lambda items: m.select_all_new(items, self.model.subs_mode),
                                                       "Selected"))
        self.clear_btn = QPushButton("Clear")
        self.clear_btn.clicked.connect(lambda: self.bulk(m.clear_all, "Cleared"))
        self.prefer_btn = QPushButton("Prefer source \u25be")
        self.prefer_btn.setToolTip("Picked episodes switch to that source's best passing mirror where it has one")
        self.take_btn = QPushButton("Take all from \u25be")
        self.take_btn.setToolTip("Pick every episode the source can supply from it; untick the rest")
        self.prefer_menu, self.take_menu = QMenu(self), QMenu(self)
        for kind in m.SOURCES:
            self.prefer_menu.addAction(SOURCE_LABELS[kind]).triggered.connect(
                lambda _c=False, k=kind: self.prefer(k))
            self.take_menu.addAction(SOURCE_LABELS[kind]).triggered.connect(lambda _c=False, k=kind: self.take_all(k))
        self.prefer_btn.setMenu(self.prefer_menu)
        self.take_btn.setMenu(self.take_menu)
        # v7.19: subtitle preference, same look as "Prefer source"; remembered in settings.ini [general]
        self.model.subs_mode = getattr(getattr(self.engine, "cfg", None), "subs_preference", "any") or "any"
        self.subs_btn = QPushButton(self._subs_text(self.model.subs_mode))
        self.subs_btn.setToolTip("Subtitles: Prefer = which mirror is ticked by default when an episode has both "
                                 "kinds; Only = the other kind is hidden (soft = an English subtitle track, "
                                 "saved as .en.srt; hard = burned-in / unverified)")
        self.subs_menu = QMenu(self)
        self.subs_group = QActionGroup(self)
        self.subs_actions = {}
        for mode in subspref.MODES:
            a = self.subs_menu.addAction(subspref.LABELS[mode])
            a.setCheckable(True)
            a.setChecked(mode == self.model.subs_mode)
            self.subs_group.addAction(a)
            a.triggered.connect(lambda _c=False, md=mode: self.set_subs_mode(md))
            self.subs_actions[mode] = a
        self.subs_btn.setMenu(self.subs_menu)
        exp, col = QPushButton("Expand all"), QPushButton("Collapse all")
        exp.clicked.connect(self.tree.expandAll)
        col.clicked.connect(self.tree.collapseAll)
        self.bulk_btns = (self.all_btn, self.clear_btn, self.prefer_btn, self.take_btn)
        for w in self.bulk_btns:
            bulk.addWidget(w)
        bulk.addWidget(self.subs_btn)                  # v7.19: next to "Prefer source" / "Take all from"
        bulk.addStretch(1)
        bulk.addWidget(exp)
        bulk.addWidget(col)
        self.pane = QWidget()
        pl = QVBoxLayout(self.pane)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.setSpacing(6)
        pl.addLayout(bulk)
        pl.addWidget(self.tree, 1)

        self.hint = QLabel("Find a show or pick one from Recent: choosing it starts the scan.")
        self.hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.stack = QStackedWidget()
        self.stack.addWidget(self.hint)
        self.stack.addWidget(self.pane)
        root.addWidget(self.stack, 1)

        self.progress_box = ScanProgressBox()
        root.addWidget(self.progress_box)
        self.progress_timer = QTimer(self)             # keeps the ETA falling between worker lines
        self.progress_timer.timeout.connect(self.tick_progress)
        self.progress_timer.start(1000)
        self.message = QLabel("")
        self.message.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        root.addWidget(self.message)
        foot = QHBoxLayout()
        self.summary = QLabel("")
        self.vpn = QLabel("")
        foot.addWidget(self.summary)
        foot.addStretch(1)
        if self.lite:                      # no VPN strip in the lite build
            self.vpn.hide()
        else:
            foot.addWidget(self.vpn)
        root.addLayout(foot)
        self._restyle()

    # ---- theme ----
    def _restyle(self):
        self.hint.setStyleSheet(_muted_css())
        self.message.setStyleSheet(_muted_css())
        self.banner.setStyleSheet(f"color: {T['err']}; background: {T['alt']}; border: 1px solid {T['err']}; "
                                  "border-radius: 4px; font-weight: bold;")
        self.banner.setMinimumHeight(self.banner.fontMetrics().height() + 2 * self.banner.margin() + 6)
        if hasattr(self, "tools_banner"):
            self.tools_banner.setStyleSheet(f"color: {T['err']}; background: {T['alt']}; border: 1px solid {T['err']}; "
                                            "border-radius: 4px; font-weight: bold;")
        if hasattr(self, "progress_box"):
            self.progress_box.restyle()

    def set_dark(self, on):
        tr.apply_theme("dark" if on else "light")
        home = getattr(self.engine, "home", None)
        if home:
            prefs = tr.load_prefs(home)
            prefs["theme"] = T["name"]
            tr.save_prefs(home, prefs)
        self._restyle()
        self.tree.refresh_all()
        self.tree.viewport().update()
        if not self.lite:
            self.on_vpn_state(self.engine.provider, self.engine.connected, self.engine.leak_ok)

    # ---- bulk actions (gui.model does the picking; the tree repaints) ----
    def bulk(self, fn, verb):
        n = self.model.apply(fn)
        if n is not None:
            self.on_log(f"{verb} {m.plural(n, 'episode')}.")

    def prefer(self, kind):
        n = self.model.apply(lambda items: m.prefer_source(items, kind))
        if n is not None:
            self.on_log(f"Prefer {SOURCE_LABELS[kind]}: {m.plural(n, 'episode')} switched.")

    # ---- v7.20: parallel downloads ----
    def on_parallel_changed(self, n):
        save = getattr(self.engine, "save_parallel_downloads", None)
        if not save:
            return
        try:
            save(n)
        except (OSError, ValueError) as exc:
            self.on_log(f"Could not save the downloads-at-once setting: {exc}")

    # ---- v7.19: subtitle preference ----
    @staticmethod
    def _subs_text(mode) -> str:
        return f"Subs: {subspref.LABELS.get(mode, 'Any')}"     # the menu indicator draws the ▾ (like Prefer source)

    def set_subs_mode(self, mode, save=True):
        """Toolbar "Subs": re-render the tree from the scan's items (no rescan, no network) and remember the
        mode in settings.ini [general] subs_preference (the engine writes that one line)."""
        mode = subspref.normalize(mode, self.on_log)
        self.model.subs_mode = mode
        self.subs_btn.setText(self._subs_text(mode))
        self.subs_actions[mode].setChecked(True)
        if save:
            saver = getattr(self.engine, "save_subs_preference", None)
            if saver:
                try:
                    saver(mode)
                except (OSError, ValueError) as exc:
                    self.on_log(f"Could not save subs_preference to settings.ini: {exc}")
        if self.model.items and not self.model.locked:
            n = m.apply_subs_mode(self.model.items, mode)
            # model reset -> the tree rebuilds (hidden rows dropped; season headers / warnings kept)
            self.model.set_items(self.model.items, self.model.seasons, self.model.warnings, self.model.downloaded)
            self.on_log(f"Subs: {subspref.LABELS[mode]} - {m.plural(n, 'episode')} re-picked.")
        else:
            self.on_log(f"Subs: {subspref.LABELS[mode]}.")

    def take_all(self, kind):
        res = self.model.apply(lambda items: m.take_all_from(items, kind))
        if res is not None:
            self.on_log(f"Take all from {SOURCE_LABELS[kind]}: {m.plural(res[0], 'episode')} taken, "
                        f"{res[1]} cleared (not on {SOURCE_LABELS[kind]}).")

    # ---- state ----
    def free_mode(self):
        """v7.15: no show selected -> the source boxes are free (enabled, remembered ticks, feed Find show)."""
        return not self.engine.selection

    def _box_toggled(self, kind, on):
        """A tick while no show is selected is remembered in gui_prefs.json and mirrored to an open Find show."""
        if self._applying or not self.free_mode():
            return
        self.free_ticks[kind] = bool(on)
        home = getattr(self.engine, "home", None)
        if home:
            prefs = tr.load_prefs(home)
            prefs["free_sources"] = dict(self.free_ticks)
            tr.save_prefs(home, prefs)
        self.free_tick_changed.emit(kind, bool(on))

    def apply_sources(self, keep_ticks=False):
        """Source checkboxes. No show selected: all enabled, remembered free ticks. A show selected: enabled when
        that show has the source."""
        defaults = self.engine.default_sources()
        label = self.engine.selection_label()
        free = self.free_mode()
        self._applying = True
        try:
            for kind, cb in self.boxes.items():
                if free:
                    cb.setToolTip(m.FREE_SOURCES_TIP)
                    cb.setChecked(self.free_ticks[kind])
                    cb.setEnabled(not self.busy)
                    continue
                was = cb.isChecked()
                cb.setToolTip(m.source_tooltip(kind, defaults, label or None))
                cb.setChecked(kind in defaults and (was or not keep_ticks or not cb.isEnabled()))
                cb.setEnabled(kind in defaults)
        finally:
            self._applying = False
        self.show_name.setText(label or m.NO_SELECTION_TEXT)
        self.show_name.setStyleSheet(f"font-weight: bold; color: {T['text']};" if label else _muted_css())
        self.rebuild_recent()
        if not self.engine.recent():
            self.hint.setText(NO_SHOWS_MESSAGE)
            self.on_log(NO_SHOWS_MESSAGE)
        elif not label:
            self.hint.setText(m.NO_SELECTION_TEXT + " (or pick one from Recent): choosing a show starts the scan.")
        else:
            self.hint.setText(f"{label}: tick the sources, then press Rescan.")

    # ---- show selection (v7.10): one show+season, this session only ----
    def selection_locked(self):
        return self.busy or self._queue is not None

    def rebuild_recent(self):
        self.recent_menu.clear()
        entries = self.engine.recent()
        for e in entries:
            act = self.recent_menu.addAction(e["label"] + ("" if e["remembered"] else "  (settings.ini preset)"))
            act.setData(e["section"] if e["remembered"] else "")
            act.setCheckable(True)
            act.setChecked(e["section"] == self.engine.selection)
            act.triggered.connect(lambda _c=False, s=e["section"]: self.pick_show(s))
        if not entries:
            self.recent_menu.addAction("(nothing remembered yet - use Find show)").setEnabled(False)
        else:
            self.recent_menu.addSeparator()
            self.recent_menu.addAction("Right-click a remembered entry to forget it").setEnabled(False)

    def select_show(self, section):
        """Make this section THE selection. The tree of the previous show is cleared; refused while a scan or
        download runs (a running download is never interrupted)."""
        if self.selection_locked():
            return False
        if section != self.engine.selection:
            self.engine.select(section)
            self.model.set_items([])
            self.stack.setCurrentIndex(0)
            self.after_text = ""
            self.message.setText("")
            self.message.setToolTip("")
        self.apply_sources()
        self.refresh()
        return True

    def pick_show(self, section):
        """Recent pick / Find show "Use this show": select the show AND start the normal (cached) scan.
        Returns True when the scan started; otherwise the reason is on the status line (never silent)."""
        if self.selection_locked():
            self._refuse("A scan or download is running - wait for it to finish (or cancel it), then pick the show.")
            return False
        self.select_show(section)
        if not self.kinds():
            self._refuse(NO_SOURCE_TICKED + ", then press Rescan.")
            return False
        self.start_scan()
        return self.busy

    def _refuse(self, text):
        self.message.setText(text)
        self.message.setToolTip(text)
        self.on_log(text)

    def forget_recent(self, section):
        if self.selection_locked():
            return
        had = self.engine.selection
        self.engine.forget(section)
        if had and self.engine.selection is None:
            self.model.set_items([])
            self.stack.setCurrentIndex(0)
        self.apply_sources()
        self.refresh()
        self.on_log("Forgot the remembered pick " + section)

    def open_find(self):
        if self.busy:
            return
        dlg = FindDialog(self)
        dlg.setWindowModality(Qt.WindowModality.ApplicationModal)
        dlg.show()
        self._popups.append(dlg)

    def kinds(self):
        return [k for k, cb in self.boxes.items() if cb.isChecked() and cb.toolTip() == ""]

    def refresh(self, *_):
        n = m.count_ticked(self.model.items)
        queue = self._queue is not None
        if queue:
            self.dl_btn.setText("Cancel")
            self.dl_btn.setEnabled(not self._queue._cancel)
        else:
            self.dl_btn.setText(m.download_label(n))
            self.dl_btn.setEnabled(m.download_enabled(n, self.busy))
        self.fresh_btn.setEnabled(not self.busy and bool(self.engine.selection) and bool(self.kinds()))
        scanning = self.busy and getattr(self, "_scan_thread", None) is not None
        self.cancel_scan_btn.setVisible(scanning)
        self.fresh_btn.setVisible(not scanning)
        self.find_btn.setEnabled(not self.busy)
        self.refresh_import_button()
        if self.lite and hasattr(self, "tools_btn"):
            self.tools_btn.setEnabled(not self.busy and self._tools_thread is None)
        self.recent_btn.setEnabled(not self.selection_locked())
        for cb in self.boxes.values():
            cb.setEnabled(not self.busy and (self.free_mode() or cb.toolTip() == ""))
        for w in self.bulk_btns:
            w.setEnabled(not self.busy and bool(self.model.items))
        self.subs_btn.setEnabled(not self.busy)       # v7.19: no mode change while ticks are locked
        self.parallel_spin.setEnabled(not queue)      # v7.20: a running queue keeps the N it started with
        self.summary.setText(self.after_text or (m.tree_summary(self.model.items) + m.SEP
                                                 + m.footer_text(self.model.items) if self.model.items else ""))

    def refresh_import_button(self):
        if self.lite:                                     # no Sonarr URL = no Import button at all
            on = self.engine.sonarr_configured()
            self.import_btn.setVisible(on)
            if not on:
                return
        blocker = ""
        if hasattr(self.engine, "import_blocker"):
            blocker = self.engine.import_blocker()
        else:
            blocker = "Import is not available."
        self.import_btn.setEnabled(not self.busy and self._queue is None and not blocker)
        self.import_btn.setToolTip(blocker or "Copy the staged episodes to the NAS import folder and ask Sonarr to "
                                              "import them (you confirm first)")

    # ---- v7.12: settings + import ----
    def open_settings(self):
        dlg = sd.SettingsDialog(self.engine, self)
        self.settings_dialog = dlg
        if dlg.exec() == QDialog.DialogCode.Accepted:
            self.on_log(dlg.saved_note)
        self.refresh()

    def on_import_clicked(self):
        if self.busy or self._queue is not None or self.engine.import_blocker():
            return
        try:
            items = self.engine.staged_for_import()
        except Exception as exc:     # noqa: BLE001
            self.on_log("Import: could not read the staging folder (" + type(exc).__name__ + ")")
            return
        if not items:
            self.on_log("Nothing staged to import.")
            return
        from donghua import appsettings
        cfg = appsettings.load(self.engine.home)
        dlg = sd.ImportConfirmDialog(items, cfg["import_pc_dir"], cfg["import_mode"], self)
        self.import_dialog = dlg
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        self.after_text = ""
        self._import_mode = cfg["import_mode"]
        self.set_busy(True)
        t = ImportThread(self.engine, items)
        self._track(t)
        t.progress.connect(self.on_log)
        t.finished_ok.connect(self.on_import_done)
        t.failed.connect(self.on_import_failed)
        t.start()

    def on_import_done(self, results):
        from donghua import importer
        self.set_busy(False)
        imp, rej, skip = importer.summary(results)
        self.on_log(f"Import finished: imported {imp}, rejected {rej}, skipped {skip}.")
        for label in importer.left_on_nas(results):
            self.on_log(f"Import: {label} is {importer.ON_NAS_NOT_IMPORTED}.")
        dlg = sd.ImportResultDialog(results, getattr(self, "_import_mode", "Move"), self)
        self.result_dialog = dlg
        dlg.exec()

    def on_import_failed(self, msg):
        self.set_busy(False)
        self.message.setStyleSheet(f"color: {T['err']};")
        self.message.setText("Import failed: " + msg)

    def set_busy(self, busy):
        self.busy = busy
        if not busy:
            self.progress_box.reset()               # scan finished / failed: the bar goes away
        self.model.locked = busy
        self.tree.refresh_all()                 # include/mirror checkboxes are locked while busy
        self.refresh()

    def on_log(self, msg):
        if msg:
            self.message.setStyleSheet(_muted_css())
            self.message.setText(self.message.fontMetrics().elidedText(msg, Qt.TextElideMode.ElideRight, 900))

    def on_queue_progress(self, snap):
        if self._queue is not None:
            self.progress_box.show_snapshot(snap)

    def on_progress(self, snap):
        if self.busy and self._queue is None:
            self.progress_box.show_snapshot(snap)

    def tick_progress(self):
        if self._queue is not None:                 # download mode: keeps the ETA falling between worker lines
            if self.progress_box.isVisible():
                self.progress_box.show_snapshot(self._queue.queue.snapshot())
            return
        prog = getattr(self.engine, "progress", None)
        if self.busy and prog is not None and self.progress_box.isVisible():
            try:
                self.progress_box.show_snapshot(prog.snapshot())
            except Exception:      # noqa: BLE001 - cosmetic
                pass

    # ---- lite build: tools (yt-dlp, ffmpeg, ffprobe, deno) ----
    def refresh_tools(self):
        missing = self.engine.tools_missing()
        self.tools_banner.setText(missing)
        self.tools_banner.setVisible(bool(missing))
        self.tools_btn.setText("Get tools" if missing else "Update tools")
        self.tools_btn.setEnabled(not self.busy and getattr(self, "_tools_thread", None) is None)
        self.tools_btn.setToolTip("Download yt-dlp, ffmpeg, ffprobe and deno into the tools folder" if missing
                                  else "Check for newer versions of the tools and download them")

    def on_tools_clicked(self):
        if self.busy or getattr(self, "_tools_thread", None) is not None:
            return
        t = ToolsThread(self.engine)
        self._tools_thread = t
        self._track(t)
        t.progress.connect(self.on_log)
        t.finished_ok.connect(self.on_tools_done)
        t.failed.connect(self.on_tools_failed)
        self.tools_btn.setEnabled(False)
        self.on_log("Getting tools ...")
        t.start()

    def on_tools_done(self, ejs):
        self._tools_thread = None
        self.refresh_tools()
        self.on_log(f"Tools are ready ({ejs}).")

    def on_tools_failed(self, msg):
        self._tools_thread = None
        self.refresh_tools()
        self.message.setStyleSheet(f"color: {T['err']};")
        self.message.setText("Get tools failed: " + msg + " - press the button to try again.")

    def on_vpn_state(self, provider, connected, leak_ok):
        if self.lite:                                                   # no VPN in the lite build: nothing to show
            return
        if getattr(self.engine, "vpn_mode", "gluetun") == "none":       # v7.23: nothing to connect, nothing to check
            self.vpn.setText(m.vpn_text(provider, connected, leak_ok, mode="none"))
            self.vpn.setStyleSheet(_muted_css())
            return
        self.vpn.setText(m.vpn_text(provider, connected, leak_ok))
        self.vpn.setStyleSheet(f"color: {T['err']};" if leak_ok is False or not connected
                               else f"color: {T['ok_fg']};")

    def poll_vpn(self):
        if self.busy or getattr(self.engine, "vpn_mode", "gluetun") == "none":
            return
        t = CallThread(self.engine.vpn_probe)
        self._track(t)
        t.done.connect(self._probed)
        t.start()

    def _probed(self, up):
        if up is None or self.busy:
            return
        if up != self.engine.connected:
            self.engine.connected = up
            self.engine.leak_ok = None if not up else self.engine.leak_ok
            self.on_vpn_state(self.engine.provider, up, self.engine.leak_ok)
        elif not self.vpn.text() or "disconnected" in self.vpn.text() and up:
            self.on_vpn_state(self.engine.provider, up, self.engine.leak_ok)

    def _track(self, t):
        self._threads.add(t)
        t.finished.connect(lambda: self._threads.discard(t))

    # ---- scan ----
    def start_scan(self, fresh=False):
        if self.busy:
            self._refuse("A scan or download is already running - wait for it to finish (or cancel it).")
            return
        if not self.engine.selection:
            self._refuse(m.NO_SELECTION_TEXT)
            return
        if not self.kinds():
            self._refuse(NO_SOURCE_TICKED + ", then press Rescan.")
            return
        self.after_text = ""
        t = ScanThread(self.engine, self.kinds(), self.engine.selection, fresh=bool(fresh))
        self._scan_thread = t
        self.set_busy(True)
        self.on_log(f"Scanning {self.engine.selection_label()}" + (" (fresh, probe cache ignored)" if fresh else "")
                    + " ...")
        self._track(t)
        t.scan_finished.connect(self.on_scan_finished)
        t.failed.connect(self.on_scan_failed)
        t.start()

    def cancel_scan(self):
        """v7.16: stop the running scan (all sources); the ScanThread then reports 'Scan cancelled'."""
        if getattr(self, "_scan_thread", None) is None:
            return
        self.cancel_scan_btn.setEnabled(False)
        self.on_log("Cancelling the scan ...")
        cancel = getattr(self.engine, "cancel_scan", None)
        if cancel:
            cancel()

    def on_scan_finished(self, items, can_stage):
        self._scan_thread = None
        self.cancel_scan_btn.setEnabled(True)
        self.can_stage = can_stage
        m.default_picks(items)                         # default = first usable source/mirror in try order
        if self.model.subs_mode != "any":              # v7.19 (any: exactly the v7.18 picks)
            m.apply_subs_mode(items, self.model.subs_mode)
        # per-page show: season headers + zero-row warnings (None / [] for every other scan: the tree is unchanged)
        self.model.set_items(items, getattr(self.engine, "scan_seasons", None), getattr(self.engine, "scan_warnings", ()),
                             getattr(self.engine, "scan_downloaded", None))
        self.stack.setCurrentIndex(1)
        self.set_busy(False)
        note = "" if can_stage else "Sonarr is unavailable: plan only, nothing can be ticked."
        msg = m.scan_finished_text(note or ("Scan finished." if items else "Scan finished: no episodes found."),
                                   getattr(self.engine, "scan_notes", ()))
        self.on_log(msg)
        self.message.setToolTip(msg if msg != self.message.text() else "")

    def on_scan_failed(self, msg):
        self._scan_thread = None
        self.cancel_scan_btn.setEnabled(True)
        self.set_busy(False)
        if msg == "Scan cancelled":                 # v7.16: the user's own Cancel scan, not an error
            self.message.setStyleSheet("")
            self.message.setText("Scan cancelled - no worker left running.")
            return
        self.message.setStyleSheet(f"color: {T['err']};")
        self.message.setText("Scan failed: " + msg)

    # ---- downloads ----
    def on_dl_clicked(self):
        if self._queue is not None:
            self._queue.cancel()
            self.on_log("Cancelling: stopping the running downloads ...")
            self.refresh()
            return
        ids = m.queue_ids(self.model.items)            # one row per episode: the ticked source/mirror
        if not ids or self.busy:
            return
        self.after_text = ""
        for rid in ids:
            it = self.model.items[rid]
            it.state, it.pct, it.detail = m.QUEUED, 0.0, ""
            self.model.touch(rid)
        self.set_busy(True)
        q = QueueThread(self.engine, ids, [(self.model.items[r].se, f"{self.model.items[r].source} / "
                                                                     f"{self.model.items[r].mirror}") for r in ids],
                        parallel=self.parallel_spin.value())
        self._queue = q
        self.progress_box.show_snapshot(q.queue.snapshot())      # download mode replaces the scan view at once
        self._track(q)
        q.progress.connect(self.on_queue_progress)
        q.row_progress.connect(self.on_row_progress)
        q.row_status.connect(self.on_row_status)
        q.queue_finished.connect(self.on_queue_finished)
        q.start()
        self.refresh()

    def on_row_progress(self, rid, pct):
        it = self.model.items[rid]
        it.pct = pct
        self.model.touch(rid)

    def on_row_status(self, rid, state, detail):
        it = self.model.items[rid]
        it.state, it.detail = state, detail
        if state == m.RUNNING:
            it.pct = 0.0
        if state == m.STAGED:
            it.status, it.checkable, it.ticked = "staged", False, False    # it is staged now: no longer actionable
            for n, other in enumerate(self.model.items):                    # ... nor its other sources/mirrors
                if other is not it and other.key == it.key and other.status in ("new", m.HELD):
                    other.status, other.checkable, other.ticked = "staged", False, False
                    other.reason = f"staged from {it.source}/{it.mirror}"
                    self.model.touch(n)
        elif state in (m.ERROR, m.NO1080):
            it.ticked = False
        self.model.touch(rid)

    def on_queue_finished(self, _info):
        self._queue = None
        self.set_busy(False)
        self.after_text = m.summary_text(m.build_summary(self.model.items))
        self.refresh()
        self.on_log("Downloads finished.")
        if self._close_when_done:
            self.close()

    # ---- context menu ----
    def on_context_menu(self, pos):
        it = self.tree.item_at(self.tree.itemAt(pos))
        if it is None:
            return
        menu = QMenu(self)
        a_copy = menu.addAction("Copy S/E")
        a_open = menu.addAction("Open source page in browser")
        a_open.setEnabled(bool(it.post_url))
        a_why = menu.addAction("Why skipped?")
        a_why.setEnabled(it.status != "new")
        act = menu.exec(self.tree.viewport().mapToGlobal(pos))
        if act is a_copy:
            QGuiApplication.clipboard().setText(it.se)
        elif act is a_open:
            QDesktopServices.openUrl(QUrl(it.post_url))
        elif act is a_why:
            box = QMessageBox(QMessageBox.Icon.Information, "Why skipped?",
                              f"{it.show} {it.se}: {m.SKIP_LABELS.get(it.status, it.status)}\n\n{it.reason or '(no reason recorded)'}",
                              QMessageBox.StandardButton.Close, self)
            box.setWindowModality(Qt.WindowModality.NonModal)
            box.show()
            self._popups.append(box)

    # ---- close ----
    def closeEvent(self, event):
        if self._queue is not None:
            self._close_when_done = True
            self._queue.cancel()
            self.on_log("Closing once the running downloads are stopped ...")
            event.ignore()
            return
        if self.busy and getattr(self, "_scan_thread", None) is not None:   # v7.16: cancel, then close
            self.cancel_scan()
            self._scan_thread.wait(30000)
        elif self.busy:                            # a scan cannot be interrupted safely: wait for it
            self.on_log("Scan running - close again when it finishes.")
            event.ignore()
            return
        for t in list(self._threads):
            t.wait(3000)
        self.engine.shutdown()
        event.accept()


# ---------------------------------------------------------------- Find show dialog
plural = m.plural


class TmdbThread(QThread):
    """One TMDB step off the UI thread (engine.tmdb_search / engine.tmdb_show, direct, no VPN)."""
    done = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, fn, *args):
        super().__init__()
        self.fn, self.args = fn, args

    def run(self):
        try:
            self.done.emit(self.fn(*self.args))
        except Exception as exc:
            self.failed.emit(str(exc) or type(exc).__name__)


POSTER_W, POSTER_H = 46, 69          # w92 posters are shown at about this size


NO_SOURCE_TICKED = "Tick at least one source in the main window"
TITLE_ROLE = Qt.ItemDataRole.UserRole + 1     # Find show: the page title a site search gave ("" = remembered only)
STARTS_TIP = ("Absolute page: the episode number (after this page's offset) where a season begins; Season 1 starts at "
              "1. Saved as <site>_season_starts when you press Use this show.")


class StartsEditor(QWidget):
    """Find show, one ticked ABSOLUTE page: rows "Season N starts at episode [X]" (+ / - rows) and the post-date match
    text. Pre-filled from the saved `<site>_season_starts`, else from the date match (values + tooltip; a season the
    dates could not settle gets an empty row). Nothing is saved until Use this show."""

    def __init__(self, kind, parent=None):
        super().__init__(parent)
        self.kind, self.rows = kind, []
        self.saved = False                       # pre-filled from saved values: a later match never overwrites them
        self.touched = False                     # edited by hand: a later match only updates the text
        self.on_resize = lambda: None
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        self.rows_box = QVBoxLayout()
        self.rows_box.setSpacing(2)
        lay.addLayout(self.rows_box)
        bar = QHBoxLayout()
        self.add_btn = QPushButton("+ Season start")
        self.add_btn.setToolTip("Add a row 'Season N starts at episode X' for this absolute page.")
        self.add_btn.clicked.connect(self._user_add)
        self.match = QLabel("")
        self.match.setWordWrap(True)
        self.match.setStyleSheet(_muted_css())
        bar.addWidget(self.add_btn)
        bar.addWidget(self.match, 1)
        lay.addLayout(bar)

    def _touch(self, *_a):
        self.touched = True

    def _user_add(self):
        self.touched = True
        self.add_row()

    def add_row(self, season=None, value=None, placeholder="", tip=""):
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        spin = QSpinBox()
        spin.setRange(2, 99)
        spin.setPrefix("Season ")
        spin.setValue(season or max([r[1].value() for r in self.rows] + [1]) + 1)
        edit = QLineEdit()
        edit.setFixedWidth(110)
        edit.setPlaceholderText(placeholder or "episode")
        if value is not None:
            edit.setText(str(value))
        edit.setToolTip(tip or STARTS_TIP)
        rm = QPushButton("-")
        rm.setFixedWidth(28)
        rm.setToolTip("Remove this season start")
        row = (w, spin, edit)
        rm.clicked.connect(lambda: self.remove_row(row, user=True))
        spin.valueChanged.connect(self._touch)
        edit.textEdited.connect(self._touch)
        h.addWidget(spin)
        h.addWidget(QLabel("starts at episode"))
        h.addWidget(edit)
        h.addWidget(rm)
        h.addStretch(1)
        self.rows_box.addWidget(w)
        self.rows.append(row)
        self.on_resize()
        return row

    def remove_row(self, row, user=False):
        if row in self.rows:
            self.rows.remove(row)
            row[0].setParent(None)
            row[0].deleteLater()
            self.touched = self.touched or user
            self.on_resize()

    def clear_rows(self):
        for row in list(self.rows):
            self.remove_row(row)

    def fill(self, starts, saved=False):
        """Rows from {season: episode} (saved values: saved=True)."""
        self.clear_rows()
        for s, e in sorted((starts or {}).items()):
            self.add_row(s, e)
        self.saved = saved and bool(starts)

    def set_suggestions(self, results, texts):
        """The date match (seasons.SeasonStart per season) of this page: its text always; the rows only when they hold
        no saved value and were not edited."""
        from donghua.seasons import start_text
        self.match.setText("\n".join(texts))
        self.match.setToolTip("\n".join(texts))
        if self.saved or self.touched:
            return
        self.clear_rows()
        for s, r in sorted((results or {}).items()):
            text = start_text(self.kind, r)
            self.add_row(s, r.start, "" if r.ok else "needs a start", text + "\n" + STARTS_TIP)
        self.on_resize()

    def values(self) -> dict:
        """{season: episode} of the filled rows. ValueError on a non-number or a season given twice."""
        out = {}
        for _w, spin, edit in self.rows:
            text = edit.text().strip()
            if not text:
                continue
            try:
                ep = int(text)
            except ValueError:
                raise ValueError(f"{self.kind}: Season {spin.value()} start must be a whole number, got {text!r}") from None
            if spin.value() in out:
                raise ValueError(f"{self.kind}: Season {spin.value()} has two starts")
            out[spin.value()] = ep
        return out


class FindDialog(QDialog):
    """Find show (v7.7). With a TMDB key in .env: 1) title -> TMDB results (radio rows, posters), 2) the picked series
    runs the per-site search at once (TMDB name first, then its other titles). Without a key (or when TMDB fails) the
    typed title is searched on the sites directly. There is no show-wide season input: per-page seasons - each ticked
    site page shows the season detected from its title (Absolute / Specials (0) / Season N, editable) and its own
    episode offset; one site may have several ticked pages of different seasons. "Use this show" saves ONE per-page
    section for the show (an old `-sN` section of it is rewritten in that form). Nothing is auto-chosen except the
    YouTube fallback, which is ticked when it found the show; only the ticked picks (+ tmdb_id) are written to
    shows_discovered.ini."""

    def __init__(self, win):
        super().__init__(win)
        self.win, self.engine = win, win.engine
        self.setWindowTitle("Find show")
        self.resize(860, 760)
        self.thread = None
        self.series = None                       # tmdb.Series of the picked result
        self.tmdb_on = bool(getattr(self.engine, "tmdb_available", lambda: False)())
        self.hit_list = []
        lay = QVBoxLayout(self)
        row = QHBoxLayout()
        self.title = QLineEdit()
        self.title.setPlaceholderText("Show title, e.g. Renegade Immortal")
        self.title.returnPressed.connect(self.search)
        self.go = QPushButton("Search")
        self.go.clicked.connect(self.search)
        row.addWidget(self.title, 1)
        row.addWidget(self.go)
        lay.addLayout(row)
        srow = QHBoxLayout()                     # v7.15: the sources of the site search (start from the main window)
        srow.addWidget(QLabel("Search on:"))
        self.src_boxes = {}
        for kind in m.SOURCES:
            cb = QCheckBox(SOURCE_LABELS[kind])
            cb.setChecked(win.boxes[kind].isChecked())
            cb.toggled.connect(lambda on, k=kind: self._src_toggled(k, on))
            self.src_boxes[kind] = cb
            srow.addWidget(cb)
        srow.addStretch(1)
        lay.addLayout(srow)
        win.free_tick_changed.connect(self._from_main)
        self.hits = QListWidget()                # step 1: TMDB results
        self.hits.setIconSize(QSize(POSTER_W, POSTER_H))
        self.hits.setMinimumHeight(3 * (POSTER_H + 8))
        self.hits.itemSelectionChanged.connect(self.on_hit_picked)
        self.tree = QTreeWidget()                # step 2: per-site results
        self.tree.setColumnCount(5)
        self.tree.setHeaderLabels(["Found", "S/E / type", "URL", "Season", "Offset"])
        self.tree.setColumnWidth(0, 330)
        self.tree.setColumnWidth(1, 110)
        self.tree.setColumnWidth(2, 170)
        self.tree.setColumnWidth(3, 120)
        self._page_ctl = {}                      # per-page seasons: (kind, url) -> (season combo, offset edit) of a ticked page
        self._starts_ctl = {}                    # ticked absolute page: (kind, url) -> (child row, StartsEditor)
        self._match_thread, self._match_again = None, False   # season starts by post date (engine.match_season_starts)
        self._match_results, self._match_texts = {}, {}
        self.tree.itemChanged.connect(self.on_changed)
        lay.addWidget(self.hits, 2)
        lay.addWidget(self.tree, 4)
        self.note = QLabel()
        self.note.setWordWrap(True)
        self.note.setStyleSheet(_muted_css())
        lay.addWidget(self.note)
        self.offset_note = QLabel("")
        self.offset_note.setWordWrap(True)
        self.offset_note.setStyleSheet(_muted_css())
        lay.addWidget(self.offset_note)
        bot = QHBoxLayout()
        self.offsets = QLineEdit()
        self.offsets.setPlaceholderText("Episode offsets (optional), e.g. lmanime=-68")
        self.offsets.setToolTip("Per picked source: added to that site's episode numbers to match Sonarr "
                                "(lmanime numbers Jade Dynasty absolutely: 94 = S03E26 -> lmanime=-68). "
                                "Saved as <source>_episode_offset.")
        bot.addWidget(self.offsets, 1)
        bot.addStretch(1)
        self.save = QPushButton("Use this show")
        self.save.setToolTip("Select this show for scanning (with the ticked sites and offsets) and remember "
                             "the pick in shows_discovered.ini, then start the scan.")
        self.save.setEnabled(False)
        self.save.clicked.connect(self.save_picks)
        close = QPushButton("Close")
        close.clicked.connect(self.close)
        bot.addWidget(self.save)
        bot.addWidget(close)
        lay.addLayout(bot)
        self._query = ("",)
        self._season = 1                         # saved default_season of a new pick (not asked; see the class doc)
        self._tmdb_id = 0
        self._remembered = {}
        self._searched = tuple(m.SOURCES)
        self._set_mode(self.tmdb_on)
        self.note.setText("Type a title and press Search. TMDB lists the series; the sites are "
                          "searched" + ("." if getattr(win.engine, "lite", False) else " through the VPN.")
                          if self.tmdb_on else self._no_key_text())

    # ---- mode / text helpers ----
    @staticmethod
    def _no_key_text():
        from donghua import tmdb
        return tmdb.MISSING_TEXT

    def _set_mode(self, tmdb_on):
        """TMDB mode: results list, the picked series is searched. Manual mode: the typed title is searched."""
        self.tmdb_on = tmdb_on
        self.hits.setVisible(tmdb_on)
        if not tmdb_on:
            self.hits.clear()

    def _clear_tree(self):
        self._page_ctl = {}                      # the page controls go with their rows
        self._starts_ctl = {}
        self.tree.clear()

    def _busy(self, text):
        self.go.setEnabled(False)
        self.save.setEnabled(False)
        self.win.set_busy(True)
        self.note.setText(text)

    def _start(self, thread):
        self.thread = thread
        self.win._track(thread)
        thread.start()

    # ---- step 1: title -> TMDB results ----
    def search(self):
        t = " ".join(self.title.text().split())
        if not t or self.thread is not None:
            return
        if not self.tmdb_on:
            self._site_search(t)
            return
        self._clear_tree()
        self.hits.clear()
        self.series, self._tmdb_id, self._remembered, self._season = None, 0, {}, 1
        self.offset_note.setText("")
        self._busy(f"Searching TMDB for '{t}' ... (direct)")
        th = TmdbThread(self.engine.tmdb_search, t)
        th.done.connect(lambda hits, t=t: self.on_hits(t, hits))
        th.failed.connect(self.on_tmdb_failed)
        self._start(th)

    def on_tmdb_failed(self, msg):
        self._done()
        self._set_mode(False)
        self.note.setText(f"TMDB failed: {msg}. Searching the sites by title - press Search again.")

    def on_hits(self, query, hits):
        self.hit_list = list(hits)
        if not self.hit_list:
            self._done()
            self._set_mode(False)
            self.note.setText(f"TMDB found nothing for '{query}'. Searching the sites by title - press Search again.")
            return
        self.hits.blockSignals(True)
        for h in self.hit_list:
            it = QListWidgetItem(f"\u25cb  {h.line1}\n     {h.line2}")
            it.setSizeHint(QSize(100, POSTER_H + 8))
            it.setToolTip(h.overview or h.original_name or h.name)
            if h.poster_file and os.path.isfile(h.poster_file):
                pm = QPixmap(h.poster_file)
                if not pm.isNull():
                    it.setIcon(QIcon(pm.scaled(POSTER_W, POSTER_H, Qt.AspectRatioMode.KeepAspectRatio,
                                               Qt.TransformationMode.SmoothTransformation)))
            if h.is_film:
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsSelectable)    # a film is not a series
                it.setForeground(QColor(T["muted"]))
            it.setData(Qt.ItemDataRole.UserRole, h.id)
            self.hits.addItem(it)
        self.hits.blockSignals(False)
        self._done()
        self.note.setText("Pick the series (donghua first; films are marked FILM and cannot be picked).")

    # ---- step 2: picked series -> the per-site search ----
    def on_hit_picked(self):
        sel = self.hits.selectedItems()
        if not sel or self.thread is not None:
            return
        row = self.hits.row(sel[0])
        for i in range(self.hits.count()):                                 # radio look
            it = self.hits.item(i)
            it.setText(it.text().replace("\u25cf", "\u25cb", 1) if i != row else it.text().replace("\u25cb", "\u25cf", 1))
        self.series = None
        self._clear_tree()
        self.offset_note.setText("")
        self.save.setEnabled(False)
        hit = self.hit_list[row]
        self._tmdb_id = hit.id
        self._busy(f"Loading '{hit.name}' from TMDB ... (direct)")
        th = TmdbThread(self.engine.tmdb_show, hit.id)
        th.done.connect(self.on_series)
        th.failed.connect(self.on_tmdb_failed)
        self._start(th)

    def on_series(self, ser):
        from donghua import tmdb
        self.series = ser
        self._done()
        self.title.setText(ser.name)
        rem = self.engine.remembered(self._tmdb_id or ser.id, None, ser.name)    # any season: none is asked for
        self._remembered = rem
        self._season = rem.get("season") or 1
        if rem.get("offsets"):          # v7.10: what the user used last time
            self.offsets.setText(", ".join(f"{k}={v}" for k, v in rem["offsets"].items()))
            self.offset_note.setText("Offsets remembered from your last pick. Edit them if needed.")
        else:
            self.offsets.setText("")
            self.offset_note.setText("")
        self._site_search(ser.name, tmdb.title_candidates(ser)[1:])

    def _ticked_kinds(self):
        """v7.15: the sources ticked in THIS dialog's row (read at search start, m.SOURCES order, YouTube last)."""
        return [k for k in m.SOURCES if self.src_boxes[k].isChecked()]

    def _src_toggled(self, kind, on):
        """Dialog tick: with no show selected it is the main-window tick too (remembered); else search-only."""
        if self.win.free_mode() and self.win.boxes[kind].isChecked() != on:
            self.win.boxes[kind].setChecked(on)

    def _from_main(self, kind, on):
        cb = self.src_boxes[kind]
        if cb.isChecked() != on:
            cb.blockSignals(True)
            cb.setChecked(on)
            cb.blockSignals(False)

    def closeEvent(self, ev):
        try:
            self.win.free_tick_changed.disconnect(self._from_main)
        except (TypeError, RuntimeError):
            pass
        super().closeEvent(ev)

    def _site_search(self, title, alts=()):
        kinds = self._ticked_kinds()
        if not kinds:
            self._clear_tree()
            self.save.setEnabled(False)
            self.note.setText(NO_SOURCE_TICKED)      # nothing is sent: no thread, no VPN
            return
        self._clear_tree()
        self._query = (title,)
        self._searched = tuple(kinds)
        self._busy(f"Searching '{title}' on " + ", ".join(SOURCE_LABELS[k] for k in kinds) + " ...")
        self.thread = FindThread(self.engine, title, tuple(alts), kinds)
        self.win._track(self.thread)
        self.thread.found.connect(self.on_found)
        self.thread.failed.connect(self.on_failed)
        self.thread.start()

    def _done(self):
        self.thread = None
        self.go.setEnabled(True)
        self.win.set_busy(False)

    def on_failed(self, msg):
        self._done()
        self.note.setText("Search failed: " + msg)

    def on_found(self, res):
        self._done()
        self.tree.blockSignals(True)
        names = SOURCE_LABELS
        for kind in m.SOURCES:
            if kind not in self._searched:           # v7.14: unticked in the main window -> never asked, never "nothing found"
                top = QTreeWidgetItem([f"{names[kind]}: skipped (not ticked)"])
                top.setForeground(0, QColor(T["muted"]))
                self.tree.addTopLevelItem(top)
                top.setFirstColumnSpanned(True)
                continue
            got = res.get(kind)
            top = QTreeWidgetItem([names[kind]])
            top.setData(0, Qt.ItemDataRole.UserRole, ("group", kind, None))
            f = top.font(0)
            f.setBold(True)
            top.setFont(0, f)
            self.tree.addTopLevelItem(top)
            mine = {p["url"] for p in self._remembered.get("pages") or () if p["kind"] == kind} \
                | {u for k, u in (self._remembered.get("urls") or {}).items() if k == kind}
            if isinstance(got, str) or not got:
                top.setText(0, f"{names[kind]}: {got if isinstance(got, str) else 'nothing found'}")
                top.setFirstColumnSpanned(True)
                if kind == "youtube" or not mine:
                    continue
                got = []                             # the remembered pages of this site are still listed below
            if kind == "youtube":
                pick = QTreeWidgetItem([f"YouTube search: '{self._query[0]}' (fallback)",
                                        plural(sum(1 for v in got if v['kind'] == 'episode'), "episode"), ""])
                pick.setFlags(pick.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                # the fallback is ticked when it found the show (it is only ever used when no site has the episode)
                pick.setCheckState(0, Qt.CheckState.Checked)
                pick.setData(0, Qt.ItemDataRole.UserRole, ("pick", kind, True))
                top.addChild(pick)
                for v in got:
                    c = QTreeWidgetItem([v["title"], f"{v['se']} {v['kind'] if v['kind'] != 'episode' else ''}".strip(),
                                         v["url"]])
                    c.setForeground(0, QColor(T["text"] if v["kind"] == "episode" else T["muted"]))
                    pick.addChild(c)
                pick.setExpanded(True)
            else:
                for h in got:
                    c = QTreeWidgetItem([h["title"], " / ".join(x for x in (h.get("kind"), h.get("status")) if x),
                                         h["url"]])
                    c.setFlags(c.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    c.setCheckState(0, Qt.CheckState.Checked if h["url"] in mine
                                    else Qt.CheckState.Unchecked)       # remembered pick comes back ticked
                    c.setData(0, Qt.ItemDataRole.UserRole, ("pick", kind, h["url"]))
                    c.setData(0, TITLE_ROLE, h["title"])
                    c.setToolTip(2, h["url"])
                    top.addChild(c)
                    if h["url"] in mine:
                        self._page_controls(c)
                # a remembered page the search did not list (renamed / moved / not found): shown ticked, with the
                # season detected from its URL exactly like a fresh pick, so a re-save never writes a blind season
                shown = {h["url"] for h in got}
                order = [p["url"] for p in self._remembered.get("pages") or () if p["kind"] == kind] + \
                    [u for k, u in (self._remembered.get("urls") or {}).items() if k == kind]
                for url in [u for u in dict.fromkeys(order) if u not in shown]:
                    c = QTreeWidgetItem(["(remembered page, not in these results)", "", url])
                    c.setFlags(c.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    c.setCheckState(0, Qt.CheckState.Checked)
                    c.setData(0, Qt.ItemDataRole.UserRole, ("pick", kind, url))
                    c.setData(0, TITLE_ROLE, "")
                    c.setToolTip(0, "Remembered from your last pick; this search did not list it.")
                    c.setToolTip(2, url)
                    top.addChild(c)
                    self._page_controls(c)
            top.setExpanded(True)
        self.tree.blockSignals(False)
        self._queue_match()
        self.save.setEnabled(bool(self._picks()))
        self.note.setText("Tick the series page(s) to use, then Use this show. Each ticked page shows its season "
                          "(Absolute = the site counts episodes over the whole show); change it if it is wrong. Two pages "
                          "of one site are fine when they are different seasons. The YouTube search is ticked only as "
                          "the last fallback (used when none of the sites has an episode); nothing else is chosen for you.")

    # ---- per-page seasons: the season + offset controls of a ticked site page ----
    def _season_choices(self) -> list:
        """[(text, value)]: Absolute, Specials (0), Season 1..max(TMDB seasons, 10)."""
        top = max([s.number for s in getattr(self.series, "seasons", None) or () if s.number >= 1] + [10])
        return [("Absolute", "absolute"), ("Specials (0)", 0)] + [(f"Season {n}", n) for n in range(1, top + 1)]

    def _remembered_page(self, kind, url):
        return next((p for p in self._remembered.get("pages") or () if p["kind"] == kind and p["url"] == url), {})

    def _page_controls(self, item):
        """Create the Season combo + Offset field of a ticked site page (detected season, or the remembered one); an
        Absolute page also gets its season start rows (_sync_starts)."""
        from donghua.seasons import remembered_page_season
        _, kind, url = item.data(0, Qt.ItemDataRole.UserRole)
        if (kind, url) in self._page_ctl:
            return self._page_ctl[(kind, url)]
        rem = self._remembered_page(kind, url)
        season = rem.get("season")
        if season is None:              # a fresh pick, or a page of an OLD section: the same detection either way
            title = item.data(0, TITLE_ROLE)
            season = remembered_page_season(item.text(0) if title is None else title, url,
                                            self._remembered.get("season") or 1)
        combo = QComboBox()
        choices = self._season_choices()
        if isinstance(season, int) and season > len(choices) - 2:
            choices += [(f"Season {n}", n) for n in range(len(choices) - 1, season + 1)]
        for text, value in choices:
            combo.addItem(text, value)
        combo.setCurrentIndex(max(0, combo.findData(season)))
        combo.setToolTip("Season this page serves (detected from its title; Absolute = one running episode count "
                         "for the whole show). Saved as <site>_season.")
        combo.currentIndexChanged.connect(lambda _i, it=item: self._season_changed(it))
        edit = QLineEdit()
        edit.setPlaceholderText("0")
        if rem.get("offset") is not None:
            edit.setText(str(rem["offset"]))
        hint = (getattr(self.engine, "offset_hints", None) or {}).get((kind, url))
        tip = "Added to this page's episode numbers before they are matched to Sonarr. Saved as <site>_episode_offset."
        if hint:
            edit.setPlaceholderText(f"suggested {hint[0]}")
            tip += f"\nThe last scan's post dates suggest {hint[0]} ({hint[1]} of {hint[2]} match) - not applied."
        edit.setToolTip(tip)
        self.tree.setItemWidget(item, 3, combo)
        self.tree.setItemWidget(item, 4, edit)
        self._page_ctl[(kind, url)] = (combo, edit)
        self._sync_starts(item)
        return combo, edit

    def _drop_controls(self, item):
        d = item.data(0, Qt.ItemDataRole.UserRole)
        if self._page_ctl.pop((d[1], d[2]), None) is not None:
            self.tree.removeItemWidget(item, 3)
            self.tree.removeItemWidget(item, 4)
        self._sync_starts(item)

    def _season_changed(self, item):
        self._resolve_conflicts(item)
        self._sync_starts(item)
        self._queue_match()

    # ---- season starts of a ticked Absolute page (rows + the post-date match) ----
    def _sync_starts(self, item):
        """A ticked page set to Absolute has its StartsEditor row (pre-filled: saved starts, else the date match of
        this dialog or of the last scan); any other page has none."""
        d = item.data(0, Qt.ItemDataRole.UserRole)
        key = (d[1], d[2])
        ctl = self._page_ctl.get(key)
        want = ctl is not None and item.checkState(0) == Qt.CheckState.Checked and ctl[0].currentData() == "absolute"
        have = self._starts_ctl.get(key)
        if want and have is None:
            child = QTreeWidgetItem([""])
            child.setData(0, Qt.ItemDataRole.UserRole, ("starts", d[1], d[2]))
            child.setFlags(Qt.ItemFlag.ItemIsEnabled)
            item.addChild(child)
            child.setFirstColumnSpanned(True)
            ed = StartsEditor(d[1])
            ed.on_resize = lambda c=child, e=ed: c.setSizeHint(0, e.sizeHint())
            self.tree.setItemWidget(child, 0, ed)
            self._starts_ctl[key] = (child, ed)
            saved = self._remembered_page(*key).get("starts") or {}
            if saved:
                ed.fill(saved, saved=True)
                ed.match.setText("Saved season starts.")
            res = self._match_results.get(key) or (getattr(self.engine, "start_hints", None) or {}).get(key)
            if res:
                from donghua.seasons import start_text
                ed.set_suggestions(res, self._match_texts.get(key) or [start_text(d[1], r) for _s, r in sorted(res.items())])
            ed.on_resize()
            item.setExpanded(True)
        elif not want and have is not None:
            del self._starts_ctl[key]
            self.tree.removeItemWidget(have[0], 0)
            item.removeChild(have[0])

    def _match_request(self):
        """(absolute pages, season pages) for engine.match_season_starts: the ticked Absolute pages with their offset,
        and every season-named page of the show - ticked (its Season) or only found (season from its title)."""
        from donghua.seasons import detect_page_season
        absolute, refs = [], []
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            for j in range(top.childCount()):
                c = top.child(j)
                d = c.data(0, Qt.ItemDataRole.UserRole)
                if not d or d[0] != "pick" or d[1] == "youtube":
                    continue
                ctl = self._page_ctl.get((d[1], d[2]))
                ticked = c.checkState(0) == Qt.CheckState.Checked and ctl is not None
                try:
                    off = int(ctl[1].text().strip() or 0) if ticked else 0
                except ValueError:
                    off = 0
                season = ctl[0].currentData() if ticked else detect_page_season(c.data(0, TITLE_ROLE) or "", d[2])
                if ticked and season == "absolute":
                    absolute.append({"kind": d[1], "url": d[2], "offset": off})
                elif isinstance(season, int) and season >= 1:
                    refs.append({"kind": d[1], "url": d[2], "season": season, "offset": off, "ticked": ticked})
        return absolute, refs

    def _queue_match(self):
        """Run the post-date match of the ticked Absolute pages (one at a time; a change while it runs reruns it)."""
        if not callable(getattr(self.engine, "match_season_starts", None)) or not self._starts_ctl:
            return
        if self._match_thread is not None:
            self._match_again = True
            return
        absolute, refs = self._match_request()
        if not absolute:
            return
        if not refs:
            for _c, ed in self._starts_ctl.values():
                if not ed.match.text():
                    ed.match.setText("No season page of this show was found to match post dates with.")
            return
        for _c, ed in self._starts_ctl.values():
            if not ed.saved:
                ed.match.setText("Matching post dates with the season pages ...")
        th = TmdbThread(self.engine.match_season_starts, absolute, refs)
        th.done.connect(self.on_matched)
        th.failed.connect(self.on_match_failed)
        self._match_thread = th
        self.win._track(th)
        th.start()

    def _match_finished(self):
        self._match_thread = None
        if self._match_again:
            self._match_again = False
            self._queue_match()

    def on_matched(self, res):
        """Show each Absolute page's date match ('animexin: Season 2 starts at episode 31 (matched 9 posts by date
        with animekhor S2)') and pre-fill its rows (suggestions: saved only by Use this show)."""
        self._match_results.update(res.get("results") or {})
        self._match_texts.update(res.get("texts") or {})
        skipped = {(k, u): why for k, u, why in res.get("skipped") or ()}
        for key, (_c, ed) in self._starts_ctl.items():
            texts = list(self._match_texts.get(key) or [])
            if key in skipped:
                texts.append(f"{key[0]}: episode list not read: {skipped[key]}")
            elif key in self._match_results and not texts:
                texts.append(f"{key[0]}: no season page post matched by date")
            if key in self._match_results or texts:
                ed.set_suggestions(self._match_results.get(key) or {}, texts)
        self._match_finished()

    def on_match_failed(self, msg):
        for _c, ed in self._starts_ctl.values():
            ed.match.setText("Post-date match failed: " + msg)
        self._match_finished()

    def _page_season(self, item):
        d = item.data(0, Qt.ItemDataRole.UserRole)
        ctl = self._page_ctl.get((d[1], d[2]))
        return ctl[0].currentData() if ctl else None

    def _resolve_conflicts(self, item):
        """Two ticked pages of one site must serve different seasons, and an Absolute page (the whole show) stands
        alone: the other ticked pages of the site that clash with `item` are unticked."""
        if item.checkState(0) != Qt.CheckState.Checked:
            return
        mine = self._page_season(item)
        parent = item.parent()
        self.tree.blockSignals(True)
        for j in range(parent.childCount()):
            c = parent.child(j)
            if c is item or not c.data(0, Qt.ItemDataRole.UserRole) or c.checkState(0) != Qt.CheckState.Checked:
                continue
            other = self._page_season(c)
            if "absolute" in (mine, other) or mine == other:
                c.setCheckState(0, Qt.CheckState.Unchecked)
                self._drop_controls(c)
        self.tree.blockSignals(False)
        self.save.setEnabled(bool(self._picks()))

    def _picks(self):
        out = {}
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            for j in range(top.childCount()):
                c = top.child(j)
                d = c.data(0, Qt.ItemDataRole.UserRole)
                if d and d[0] == "pick" and c.checkState(0) == Qt.CheckState.Checked:
                    out.setdefault(d[1], d[2])       # a site with 2+ ticked pages: its first page
        return out

    def _ticked_pages(self) -> list:
        """[{kind, url, season, offset}] of the ticked site pages (tree order); offset None = the field is empty."""
        out = []
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            for j in range(top.childCount()):
                c = top.child(j)
                d = c.data(0, Qt.ItemDataRole.UserRole)
                if not d or d[0] != "pick" or d[1] == "youtube" or c.checkState(0) != Qt.CheckState.Checked:
                    continue
                combo, edit = self._page_controls(c)
                text = edit.text().strip()
                try:
                    off = int(text) if text else None
                except ValueError:
                    raise ValueError(f"{d[1]} offset must be a whole number, got {text!r}") from None
                st = self._starts_ctl.get((d[1], d[2]))
                out.append({"kind": d[1], "url": d[2], "season": combo.currentData(), "offset": off,
                            "starts": st[1].values() if st and combo.currentData() == "absolute" else {}})
        return out

    def on_changed(self, item, col):
        d = item.data(0, Qt.ItemDataRole.UserRole)
        if col == 0 and d and d[0] == "pick" and d[1] != "youtube":
            if item.checkState(0) == Qt.CheckState.Checked:
                self._page_controls(item)            # per-page seasons: its season (detected) + offset
                self._resolve_conflicts(item)        # same season / an absolute page: one page per site
            else:
                self._drop_controls(item)
            self._queue_match()                      # absolute pages: season starts by post date
        self.save.setEnabled(bool(self._picks()))

    def save_picks(self):
        picks = self._picks()
        if not picks:
            return
        try:
            from donghua import discovered
            from donghua.seasons import detect_page_season, remembered_page_season
            offsets = discovered.parse_offsets(self.offsets.text())
            # v7.14: a remembered offset of an unticked (not searched) source is left as stored, not rewritten
            offsets = {k: v for k, v in offsets.items() if k in self._searched or k in picks}
            pages = self._ticked_pages()
            for kind, url in picks.items():          # a pick without a tree row: its season from the URL
                if kind != "youtube" and not any(p["kind"] == kind for p in pages):
                    pages.append({"kind": kind, "url": url, "season": detect_page_season("", url), "offset": None})
            rem = self._remembered
            if rem and not rem.get("per_page"):      # an OLD section: its other remembered pages are kept, each with
                for p in rem.get("pages") or ():     # its own detected season (never the old default_season blindly)
                    if p["kind"] in m.SITE_KINDS and not any(x["kind"] == p["kind"] for x in pages):
                        pages.append({"kind": p["kind"], "url": p["url"], "offset": p.get("offset"),
                                      "season": remembered_page_season("", p["url"], rem.get("season") or 1)})
            if self.series is not None and self._tmdb_id:
                sec = self.engine.save_pick(self._query[0], self._season, picks, offsets, tmdb_id=self._tmdb_id,
                                            pages=pages)
            else:
                sec = self.engine.save_pick(self._query[0], self._season, picks, offsets, pages=pages)
        except Exception as exc:
            self.note.setText("Save failed: " + (str(exc) or type(exc).__name__))
            return
        started = self.win.pick_show(sec)        # this pick becomes THE selection and is scanned at once
        self.win.refresh()
        if started:
            self.note.setText(f"Using {self.engine.selection_label()} ({', '.join(picks)}); remembered in "
                              f"shows_discovered.ini. Scanning now - you can close this window.")
        else:
            self.note.setText(f"Remembered {self.engine.selection_label()} in shows_discovered.ini, but the scan "
                              f"did not start: {self.win.message.text()}")
        self.save.setEnabled(False)
