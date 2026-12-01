"""v7.17 app icon checks (offscreen, fixtures only: no settings.ini/.env/history is read)."""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import pytest  # noqa: E402

pytest.importorskip("PyQt6")

import run_gui  # noqa: E402
from PyQt6.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def test_icon_path_exists():
    assert os.path.isfile(run_gui.icon_path())


def test_frozen_path_uses_meipass(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert run_gui.icon_path() == str(tmp_path / "gui" / "assets" / "app_icon.ico")


def test_icon_loads_with_16_and_256(qapp):
    icon = run_gui.load_icon()
    assert icon is not None and not icon.isNull()
    sizes = {(s.width(), s.height()) for s in icon.availableSizes()}
    assert (16, 16) in sizes and (256, 256) in sizes


def test_missing_icon_does_not_raise(qapp, tmp_path):
    assert run_gui.load_icon(str(tmp_path / "nope.ico")) is None
    bad = tmp_path / "bad.ico"
    bad.write_bytes(b"not an icon")
    assert run_gui.load_icon(str(bad)) is None
