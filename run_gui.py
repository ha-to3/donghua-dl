"""donghua-dl GUI entry point (window title: Donghua DL). run.py stays the CLI; this wraps the same planner / worker.

Hard startup failures (PyQt6 missing, .env missing, Docker not running) show ONE error dialog and exit 1.
Everything after that is shown inside the window.
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if not getattr(sys, "frozen", False) and HERE not in sys.path:
    sys.path.insert(0, HERE)


APP_ID = "donghua-dl.gui"
ICON_REL = os.path.join("gui", "assets", "app_icon.ico")


def icon_path() -> str:
    """App icon: next to the sources, or inside the PyInstaller one-file bundle (sys._MEIPASS)."""
    base = getattr(sys, "_MEIPASS", None) if getattr(sys, "frozen", False) else None
    return os.path.join(base or HERE, ICON_REL)


def set_app_id() -> None:
    """Windows only: own taskbar identity so the app icon shows (and is not grouped under python.exe)."""
    if os.name != "nt":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except Exception as exc:
        print(f"app icon: AppUserModelID not set ({exc})", file=sys.stderr)


def load_icon(path: str | None = None):
    """QIcon for the app, or None when the file is missing/unreadable. Never raises."""
    try:
        from PyQt6.QtGui import QIcon
        path = path or icon_path()
        if not os.path.isfile(path):
            print(f"app icon: file not found ({path})", file=sys.stderr)
            return None
        icon = QIcon(path)
        return None if icon.isNull() else icon
    except Exception as exc:
        print(f"app icon: not loaded ({exc})", file=sys.stderr)
        return None


def fatal(msg: str) -> int:
    """One-shot error dialog; works even when PyQt6 itself cannot be imported."""
    print("ERROR: " + msg, file=sys.stderr)
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, msg, "Donghua DL", 0x10)
        except Exception:
            pass
    return 1


def main() -> int:
    try:
        from PyQt6.QtWidgets import QApplication, QMessageBox
    except ImportError as exc:
        return fatal(f"PyQt6 could not be imported ({exc}). Install it with: pip install -r requirements.txt")
    from gui.engine import Engine
    from gui.app import MainWindow
    set_app_id()
    app = QApplication(sys.argv)
    app.setApplicationName("Donghua DL")
    icon = load_icon()
    if icon is not None:
        app.setWindowIcon(icon)
    engine = Engine()
    errs = engine.startup_errors()
    if not errs:
        try:
            engine.load_config()
        except Exception as exc:
            errs.append(f"settings.ini could not be read: {exc}")
    if errs:
        QMessageBox.critical(None, "Donghua DL", "\n\n".join(errs))
        return 1
    win = MainWindow(engine)
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
