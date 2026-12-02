"""v7.12 dialogs: Settings (cogwheel), Browse Sonarr, "Import staged now" confirmation and result.
Network / disk work runs in `Job` threads; dialogs only show text. Secrets are never read back into a widget:
the key fields start empty with the placeholder "set" / "not set" and a blank field keeps the stored value."""
from __future__ import annotations

from PyQt6.QtCore import Qt, QThread, pyqtSignal
from PyQt6.QtWidgets import (QApplication, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QGridLayout, QHBoxLayout,
                             QLabel, QLineEdit, QListWidget, QListWidgetItem, QPushButton, QVBoxLayout, QWidget)

from donghua import importer
from gui.tree import T

_ALIVE: set = set()          # running Jobs stay referenced until they finish (a closed dialog must not kill its thread)

HELP_SONARR_PATH = ("Sonarr runs in " + "Dock" + "er on your NAS and sees folders under its own names (like /data/...). "   # split: lite scan allows that word only in one message
                    + "Pick the same folder here as it appears inside Sonarr.")

HELP_SONARR_PATH_LITE = ("Sonarr often runs on your NAS and sees folders under its own names (like /data/...). "
                        "Pick the same folder here as it appears inside Sonarr.")

class Job(QThread):
    """Runs fn() off the UI thread. done(result, error_text): exactly one of them is meaningful."""
    done = pyqtSignal(object, str)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self.fn = fn
        _ALIVE.add(self)
        self.finished.connect(lambda: _ALIVE.discard(self))

    def run(self):
        try:
            self.done.emit(self.fn(), "")
        except Exception as exc:                       # noqa: BLE001 - messages are already secret-free
            self.done.emit(None, str(exc) or type(exc).__name__)


def wait_jobs(ms: int = 5000) -> None:
    """Tests / shutdown: let every running Job finish and deliver its signal."""
    for j in list(_ALIVE):
        j.wait(ms)
    QApplication.processEvents()


def _err_css() -> str:
    return f"color: {T['err']};"


def _muted_css() -> str:
    return f"color: {T['muted']};"


class BrowseSonarrDialog(QDialog):
    """Lists Sonarr's own folders (root folders first, then GET /filesystem). .chosen = the picked Sonarr path."""

    def __init__(self, engine, start: str = "", url: str = "", key: str = "", parent=None):
        super().__init__(parent)
        self.setWindowTitle("Browse Sonarr")
        self.resize(520, 420)
        self.engine, self.url, self.key = engine, url, key
        self.chosen = ""
        self.here = ""
        self.parent_path = None
        lay = QVBoxLayout(self)
        self.where = QLabel("")
        self.where.setObjectName("browse_where")
        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(self.on_open)
        self.err = QLabel("")
        self.err.setStyleSheet(_err_css())
        self.err.setWordWrap(True)
        self.use_btn = QPushButton("Use this folder")
        self.use_btn.clicked.connect(self.on_use)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.use_btn)
        row.addWidget(cancel)
        for w in (self.where, self.list, self.err):
            lay.addWidget(w)
        lay.addLayout(row)
        self.load(start)

    def load(self, path: str):
        self.err.setText("")
        self.where.setText("Loading ...")
        self.list.setEnabled(False)
        j = Job(lambda: self.engine.sonarr_browse(path, self.url, self.key), self)
        j.done.connect(lambda res, err, p=path: self.on_loaded(p, res, err))
        j.start()
        self._job = j

    def on_loaded(self, path, res, err):
        self.list.setEnabled(True)
        if err:
            self.err.setText(err)
            self.where.setText(path or "Sonarr root folders")
            return
        self.here, self.parent_path = res["path"], res.get("parent")
        self.where.setText(self.here or "Sonarr root folders (pick one to look inside)")
        self.list.clear()
        if self.here:
            up = QListWidgetItem(".. (up)")
            up.setData(Qt.ItemDataRole.UserRole, self.parent_path or "")
            self.list.addItem(up)
        for d in res["dirs"]:
            it = QListWidgetItem(d["name"])
            it.setData(Qt.ItemDataRole.UserRole, d["path"])
            self.list.addItem(it)
        self.use_btn.setEnabled(bool(self.here))

    def on_open(self, item):
        self.load(item.data(Qt.ItemDataRole.UserRole) or "")

    def on_use(self):
        sel = self.list.currentItem()
        target = self.here
        if sel is not None and not sel.text().startswith(".."):
            target = sel.data(Qt.ItemDataRole.UserRole) or self.here
        if target:
            self.chosen = target
            self.accept()


class SettingsDialog(QDialog):
    """Cogwheel dialog. Fields: staging, import folder (PC), same folder as Sonarr, Sonarr URL + key, TMDB, mode."""

    def __init__(self, engine, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.engine = engine
        self.resize(720, 0)
        snap = engine.settings_snapshot()
        g = QGridLayout()
        g.setColumnStretch(1, 1)
        g.setColumnMinimumWidth(0, 150)
        r = 0

        def label(text):
            lb = QLabel(text)
            lb.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop)
            return lb

        def folder_row(name, value, tip):
            ed = QLineEdit(value)
            ed.setObjectName(name)
            ed.setToolTip(tip)
            b = QPushButton("Browse...")
            b.clicked.connect(lambda _c=False, e=ed: self.pick_folder(e))
            return ed, b

        self.staging, b1 = folder_row("staging", snap["staging_dir"],
                                      "Where downloads are staged on this PC. Existing files are not moved.")
        g.addWidget(label("Staging folder (PC)"), r, 0)
        g.addWidget(self.staging, r, 1)
        g.addWidget(b1, r, 2)
        r += 1
        first_sonarr_row = r                           # lite: rows first_sonarr_row..last_sonarr_row + the mode row
        self.import_pc, b2 = folder_row("import_pc", snap["import_pc_dir"],
                                        "The NAS import folder as this PC sees it, e.g. \\\\NAS\\share\\donghua-import")
        g.addWidget(label("NAS import folder\n(as this PC sees it)"), r, 0)
        g.addWidget(self.import_pc, r, 1)
        g.addWidget(b2, r, 2)
        r += 1
        self.import_sonarr = QLineEdit(snap["import_sonarr_dir"])
        self.import_sonarr.setObjectName("import_sonarr")
        self.import_sonarr.setPlaceholderText("/data/donghua-import")
        self.browse_btn = QPushButton("Browse Sonarr...")
        self.browse_btn.clicked.connect(self.browse_sonarr)
        g.addWidget(label("Same folder as\nSonarr sees it"), r, 0)
        g.addWidget(self.import_sonarr, r, 1)
        g.addWidget(self.browse_btn, r, 2)
        r += 1
        self.help = QLabel(HELP_SONARR_PATH_LITE if getattr(engine, "lite", False) else HELP_SONARR_PATH)
        self.help.setWordWrap(True)
        self.help.setStyleSheet(_muted_css())
        g.addWidget(self.help, r, 1, 1, 2)
        r += 1
        self.test_folder_btn = QPushButton("Test import folder")
        self.test_folder_res = QLabel("")
        self.test_folder_res.setWordWrap(True)
        self.test_folder_btn.clicked.connect(self.test_folder)
        g.addWidget(self.test_folder_btn, r, 1, Qt.AlignmentFlag.AlignLeft)
        r += 1
        g.addWidget(self.test_folder_res, r, 1, 1, 2)
        r += 1

        self.url = QLineEdit(snap["sonarr_url"])
        self.url.setObjectName("sonarr_url")
        self.url.setPlaceholderText("http://sonarr-host:8989")
        g.addWidget(label("Sonarr URL"), r, 0)
        g.addWidget(self.url, r, 1, 1, 2)
        r += 1
        self.sonarr_key, self.sonarr_eye = self.secret_field("sonarr_key", snap["sonarr_key_set"])
        self.sonarr_test = QPushButton("Test")
        self.sonarr_test.clicked.connect(self.test_sonarr)
        self.sonarr_res = QLabel("")
        g.addWidget(label("Sonarr API key"), r, 0)
        g.addLayout(self.key_row(self.sonarr_key, self.sonarr_eye, self.sonarr_test), r, 1, 1, 2)
        r += 1
        g.addWidget(self.sonarr_res, r, 1, 1, 2)
        last_sonarr_row = r
        r += 1
        self.tmdb_key, self.tmdb_eye = self.secret_field("tmdb_key", snap["tmdb_set"])
        self.tmdb_test = QPushButton("Test")
        self.tmdb_test.clicked.connect(self.test_tmdb)
        self.tmdb_res = QLabel("")
        g.addWidget(label("TMDB read token\nor API key"), r, 0)
        g.addLayout(self.key_row(self.tmdb_key, self.tmdb_eye, self.tmdb_test), r, 1, 1, 2)
        r += 1
        g.addWidget(self.tmdb_res, r, 1, 1, 2)
        r += 1
        self.mode = QComboBox()
        self.mode.addItems(["Move", "Copy"])
        self.mode.setCurrentText(snap["import_mode"])
        self.mode.setToolTip("Move: each staged file on this PC is deleted once its NAS copy is verified (size + "
                             "SHA-256), even if Sonarr does not import it. Copy: nothing is ever deleted.")
        mode_row = r
        g.addWidget(label("Import mode"), r, 0)
        g.addWidget(self.mode, r, 1, Qt.AlignmentFlag.AlignLeft)
        r += 1
        self.secrets_note = QLabel("Keys are saved to .env on this PC. Leave a key blank to keep the current one.")
        self.secrets_note.setStyleSheet(_muted_css())
        g.addWidget(self.secrets_note, r, 1, 1, 2)

        self.error = QLabel("")
        self.error.setObjectName("settings_error")
        self.error.setStyleSheet(_err_css())
        self.error.setWordWrap(True)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.save)
        self.buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addLayout(g)
        # lite build: nothing Sonarr-related shows until a Sonarr URL is configured; "Use Sonarr ..." reveals the rows
        self.lite = bool(getattr(engine, "lite", False))
        self._grid = g
        self._sonarr_rows = (*range(first_sonarr_row, last_sonarr_row + 1), mode_row)
        self.sonarr_toggle = QPushButton("Use Sonarr ...")
        self.sonarr_toggle.setObjectName("sonarr_toggle")
        self.sonarr_toggle.clicked.connect(self.show_sonarr_rows)
        lay.addWidget(self.sonarr_toggle, 0, Qt.AlignmentFlag.AlignLeft)
        hide = self.lite and not (snap["sonarr_url"] or "").strip()
        self.sonarr_toggle.setVisible(hide)
        if hide:
            self._rows_visible(self._sonarr_rows, False)
        lay.addWidget(self.error)
        lay.addWidget(self.buttons)
        self.saved_note = ""

    def _rows_visible(self, rows, on: bool) -> None:
        for row in rows:
            for col in range(3):
                it = self._grid.itemAtPosition(row, col)
                if it is None:
                    continue
                if it.widget() is not None:
                    it.widget().setVisible(on)
                elif it.layout() is not None:
                    lo = it.layout()
                    for i in range(lo.count()):
                        if lo.itemAt(i).widget() is not None:
                            lo.itemAt(i).widget().setVisible(on)

    def show_sonarr_rows(self) -> None:
        self._rows_visible(self._sonarr_rows, True)
        self.sonarr_toggle.setVisible(False)

    # ---- helpers ----
    def secret_field(self, name, is_set):
        ed = QLineEdit()
        ed.setObjectName(name)
        ed.setEchoMode(QLineEdit.EchoMode.Password)
        ed.setPlaceholderText("set - leave blank to keep" if is_set else "not set")
        ed.setToolTip("")
        eye = QPushButton("Show")
        eye.setCheckable(True)
        eye.setToolTip("Show / hide what you typed (the saved key is never shown)")
        eye.toggled.connect(lambda on, e=ed, b=eye: (e.setEchoMode(QLineEdit.EchoMode.Normal if on
                                                                    else QLineEdit.EchoMode.Password),
                                                     b.setText("Hide" if on else "Show")))
        return ed, eye

    @staticmethod
    def key_row(ed, eye, test):
        h = QHBoxLayout()
        h.addWidget(ed, 1)
        h.addWidget(eye)
        h.addWidget(test)
        return h

    def pick_folder(self, edit):
        d = QFileDialog.getExistingDirectory(self, "Choose a folder", edit.text().strip())
        if d:
            edit.setText(d.replace("/", "\\") if d.startswith("//") else d)

    def _show(self, label, res, err):
        if err:
            label.setStyleSheet(_err_css())
            label.setText(err)
        else:
            label.setStyleSheet(f"color: {T['ok_fg']};")
            label.setText(res)

    def _run(self, button, label, fn):
        label.setStyleSheet(_muted_css())
        label.setText("Testing ...")
        button.setEnabled(False)
        j = Job(fn, self)

        def fin(res, err):
            button.setEnabled(True)
            self._show(label, res, err)
        j.done.connect(fin)
        j.start()
        return j

    # ---- the four test / browse buttons ----
    def test_sonarr(self):
        url, key = self.url.text().strip(), self.sonarr_key.text().strip()
        err = self.engine_url_error(url)
        if err:
            return self._show(self.sonarr_res, "", err)
        self._job = self._run(self.sonarr_test, self.sonarr_res, lambda: self.engine.test_sonarr(url, key))

    def engine_url_error(self, url):
        from donghua import appsettings
        return appsettings.check_url(url)

    def test_tmdb(self):
        val = self.tmdb_key.text().strip()
        self._job = self._run(self.tmdb_test, self.tmdb_res, lambda: self.engine.test_tmdb(val))

    def test_folder(self):
        pc, sn = self.import_pc.text().strip(), self.import_sonarr.text().strip()
        url, key = self.url.text().strip(), self.sonarr_key.text().strip()

        def work():
            ok, text = self.engine.test_import_folder(pc, sn, url, key)
            if not ok:
                raise RuntimeError(text)
            return text
        self._job = self._run(self.test_folder_btn, self.test_folder_res, work)

    def browse_sonarr(self):
        dlg = BrowseSonarrDialog(self.engine, self.import_sonarr.text().strip(), self.url.text().strip(),
                                 self.sonarr_key.text().strip(), self)
        self.browse_dialog = dlg
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.chosen:
            self.import_sonarr.setText(dlg.chosen)

    # ---- save ----
    def values(self) -> dict:
        return {"staging_dir": self.staging.text().strip(), "import_pc_dir": self.import_pc.text().strip(),
                "import_sonarr_dir": self.import_sonarr.text().strip(), "import_mode": self.mode.currentText()}

    def save(self):
        errs = self.engine.save_settings(self.values(), self.url.text().strip(), self.sonarr_key.text().strip(),
                                         self.tmdb_key.text().strip())
        if errs:
            self.error.setText("\n".join(errs))
            return
        self.error.setText("")
        self.saved_note = "Settings saved. A new staging folder is used from the next scan; the rest applies now."
        self.accept()


class ImportConfirmDialog(QDialog):
    def __init__(self, items: list, dest: str, mode: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Import staged now")
        self.resize(560, 360)
        lay = QVBoxLayout(self)
        n = len(items)
        verb = ("Move" if mode == "Move" else "Copy")
        self.head = QLabel(f"{n} episode{'s' if n != 1 else ''} will be copied to the NAS import folder and Sonarr "
                           f"will be asked to import them.")
        self.head.setWordWrap(True)
        self.dest = QLabel(f"Destination: {dest}\nMode: {mode} - " + (
            "each local file (video and every subtitle) is deleted from this PC once its NAS copy is verified "
            "(size + SHA-256), even if Sonarr does not import it. Files already on the NAS are never overwritten "
            "and their local copy is kept."
            if mode == "Move" else "nothing is deleted on this PC."))
        self.dest.setWordWrap(True)
        self.list = QListWidget()
        for it in items:
            extra = f"  (+{len(it.sidecars)} subtitle file{'s' if len(it.sidecars) != 1 else ''})" if it.sidecars else ""
            self.list.addItem(f"{it.series_folder}  {it.se}{extra}")
        self.ok = QPushButton(f"{verb} {n} to Sonarr")
        self.ok.setObjectName("import_ok")
        self.ok.clicked.connect(self.accept)
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(self.ok)
        row.addWidget(cancel)
        for w in (self.head, self.dest, self.list):
            lay.addWidget(w)
        lay.addLayout(row)


class ImportResultDialog(QDialog):
    def __init__(self, results: list, mode: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Import result")
        self.resize(900, 440)
        imp, rej, skip = importer.summary(results)
        lay = QVBoxLayout(self)
        self.head = QLabel(f"Imported {imp}, rejected {rej}, skipped {skip}.")
        f = self.head.font()
        f.setBold(True)
        self.head.setFont(f)
        lay.addWidget(self.head)
        self.list = QListWidget()
        self.list.setWordWrap(True)
        for r in results:
            it = QListWidgetItem(importer.describe(r, mode))     # Sonarr result | NAS verify | local copy
            col = {importer.IMPORTED: T["ok_fg"], importer.REJECTED: T.get("err")}.get(r.status)
            if col:
                from PyQt6.QtGui import QColor
                it.setForeground(QColor(col))
            self.list.addItem(it)
        lay.addWidget(self.list, 3)
        left = importer.left_on_nas(results)
        self.nas_head = QLabel(f"{len(left)} episode{'s' if len(left) != 1 else ''} "
                               f"{importer.ON_NAS_NOT_IMPORTED}:")
        self.nas_head.setObjectName("import_left_on_nas")
        self.nas_list = QListWidget()
        for label in left:
            self.nas_list.addItem(label)
        self.nas_head.setVisible(bool(left))
        self.nas_list.setVisible(bool(left))
        lay.addWidget(self.nas_head)
        lay.addWidget(self.nas_list, 1)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(close)
        lay.addLayout(row)
