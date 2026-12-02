"""donghua-dl lite GUI entry point (windowed). Same window as the Docker build, minus the VPN, plus Get tools.

First run: a 3-step wizard (download folder -> first show via Find show -> Get tools). It opens only when no show is
configured or tools are missing, and can be skipped (Cancel). A missing tool never crashes the window.
"""
from __future__ import annotations

import os
import sys

if not getattr(sys, "frozen", False):      # run as a script from source: the project folder must be importable
    _ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if _ROOT not in sys.path:
        sys.path.insert(0, _ROOT)

APP_ID = "donghua-dl.lite"
ICON_REL = os.path.join("gui", "assets", "app_icon.ico")
TITLE = "donghua-dl"
STEPS = ("folder", "show", "tools")


def icon_path() -> str:
    """App icon: next to the sources, or inside the PyInstaller one-file bundle (sys._MEIPASS)."""
    base = getattr(sys, "_MEIPASS", None) if getattr(sys, "frozen", False) else None
    return os.path.join(base or os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ICON_REL)


def set_app_id() -> None:
    if os.name != "nt":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except Exception as exc:      # noqa: BLE001
        print(f"app icon: AppUserModelID not set ({exc})", file=sys.stderr)


def fatal(msg: str) -> int:
    print("ERROR: " + msg, file=sys.stderr)
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, msg, TITLE, 0x10)
        except Exception:         # noqa: BLE001
            pass
    return 1


def needs_wizard(engine) -> bool:
    """The wizard opens only for a first run: no show configured yet, or tools missing."""
    return not (engine.cfg and engine.cfg.sources) or bool(engine.tools_missing())


def _build_wizard():
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import (QFileDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWizard,
                                 QWizardPage)

    from donghua import settings as settings_mod
    from gui.app import ToolsThread
    from lite import paths

    class FirstRunWizard(QWizard):
        def __init__(self, win, engine):
            super().__init__(win)
            self.win, self.engine = win, engine
            self._tools_thread = None
            self._threads = set()                 # a finished ToolsThread stays referenced until Qt is done with it
            self.setWindowTitle("Welcome to donghua-dl")
            self.setWizardStyle(QWizard.WizardStyle.ModernStyle)
            self.setOption(QWizard.WizardOption.NoBackButtonOnStartPage, True)
            self.setButtonText(QWizard.WizardButton.CancelButton, "Skip")
            self.steps = {}
            for sid, name in enumerate(STEPS):
                page = QWizardPage()
                page.setObjectName("page_" + name)
                self.steps[name] = page
                self.setPage(sid, page)
            self._folder_page(self.steps["folder"])
            self._show_page(self.steps["show"])
            self._tools_page(self.steps["tools"])

        # step 1: where the downloads go
        def _folder_page(self, page):
            page.setTitle("Step 1 of 3 - download folder")
            page.setSubTitle("Finished episodes are saved here.")
            lay = QVBoxLayout(page)
            row = QHBoxLayout()
            self.folder_edit = QLineEdit(self.engine.staging or paths.default_staging())
            self.folder_edit.setObjectName("folder_edit")
            browse = QPushButton("Browse...")
            browse.clicked.connect(self.pick_folder)
            row.addWidget(self.folder_edit, 1)
            row.addWidget(browse)
            lay.addLayout(row)
            self.folder_note = QLabel("")
            self.folder_note.setWordWrap(True)
            lay.addWidget(self.folder_note)

        def pick_folder(self):
            d = QFileDialog.getExistingDirectory(self, "Choose the download folder", self.folder_edit.text().strip())
            if d:
                self.folder_edit.setText(d)

        def save_folder(self) -> bool:
            """Write staging_dir to settings.ini (the existing one-line writer) and reload. -> False on a bad folder."""
            folder = self.folder_edit.text().strip()
            if not folder or not os.path.isabs(folder):
                self.folder_note.setText("Type a full folder path, for example " + paths.default_staging())
                return False
            try:
                os.makedirs(folder, exist_ok=True)
                settings_mod.save_key(self.engine.settings_path, "general", "staging_dir", folder)
                self.engine.load_config()
            except OSError as exc:
                self.folder_note.setText(f"That folder cannot be used ({exc.strerror or type(exc).__name__}).")
                return False
            self.folder_note.setText("")
            return True

        # step 2: the first show, through the existing Find show dialog
        def _show_page(self, page):
            page.setTitle("Step 2 of 3 - your first show")
            page.setSubTitle("Search the title and pick the sites to use. You can skip this and do it later.")
            lay = QVBoxLayout(page)
            self.find_btn = QPushButton("Find show...")
            self.find_btn.setObjectName("wizard_find")
            self.find_btn.clicked.connect(self.open_find)
            self.show_note = QLabel("")
            self.show_note.setWordWrap(True)
            lay.addWidget(self.find_btn, 0, Qt.AlignmentFlag.AlignLeft)
            lay.addWidget(self.show_note)

        def open_find(self):
            self.win.open_find()
            self.update_show_note()

        def update_show_note(self):
            try:
                self.engine.load_config()
            except Exception:       # noqa: BLE001
                return
            n = len({s.name for s in self.engine.cfg.sources})
            self.show_note.setText(f"{n} show(s) saved." if n else "")

        # step 3: the tools
        def _tools_page(self, page):
            page.setTitle("Step 3 of 3 - tools")
            page.setSubTitle("yt-dlp, ffmpeg and deno are downloaded once into the tools folder.")
            lay = QVBoxLayout(page)
            self.tools_btn = QPushButton("Get tools")
            self.tools_btn.setObjectName("wizard_tools")
            self.tools_btn.clicked.connect(self.run_tools)
            self.tools_status = QLabel(self.engine.tools_missing() or "All tools are installed.")
            self.tools_status.setWordWrap(True)
            lay.addWidget(self.tools_btn, 0, Qt.AlignmentFlag.AlignLeft)
            lay.addWidget(self.tools_status)

        def run_tools(self):
            if self._tools_thread is not None:
                return
            t = ToolsThread(self.engine)
            self._tools_thread = t
            self._threads.add(t)
            t.finished.connect(lambda t=t: self._threads.discard(t))
            self.tools_btn.setEnabled(False)
            t.progress.connect(self.tools_status.setText)
            t.finished_ok.connect(self._tools_done)
            t.failed.connect(self._tools_failed)
            t.start()

        def _tools_done(self, ejs):
            self._tools_thread = None
            self.tools_btn.setEnabled(True)
            self.tools_btn.setText("Update tools")
            self.tools_status.setText(f"Tools are ready ({ejs}).")
            self.win.refresh_tools()

        def _tools_failed(self, msg):
            self._tools_thread = None
            self.tools_btn.setEnabled(True)
            self.tools_btn.setText("Try again")                  # retry on failure
            self.tools_status.setText("Failed: " + msg)
            self.win.refresh_tools()

        def validateCurrentPage(self) -> bool:
            if self.currentId() == STEPS.index("folder"):
                return self.save_folder()
            return True

    return FirstRunWizard


def make_wizard(win, engine):
    return _build_wizard()(win, engine)


def main() -> int:
    try:
        from PyQt6.QtCore import QTimer
        from PyQt6.QtGui import QIcon
        from PyQt6.QtWidgets import QApplication, QMessageBox
    except ImportError as exc:
        return fatal(f"PyQt6 could not be imported ({exc}).")
    from gui.app import MainWindow
    from lite import config
    from lite.engine import LiteEngine
    set_app_id()
    app = QApplication(sys.argv)
    app.setApplicationName(TITLE)
    ip = icon_path()
    if os.path.isfile(ip):
        icon = QIcon(ip)
        if not icon.isNull():
            app.setWindowIcon(icon)
    try:
        config.ensure_home()
        config.ensure_default_config()
        engine = LiteEngine()
        engine.load_config()
    except Exception as exc:        # noqa: BLE001 - a broken settings.ini is explained, never a traceback
        QMessageBox.critical(None, TITLE, f"settings.ini could not be read: {exc}")
        return 1
    win = MainWindow(engine)
    win.show()
    if needs_wizard(engine):
        QTimer.singleShot(0, lambda: make_wizard(win, engine).exec())
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
