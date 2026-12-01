"""v7.12 Qt checks (offscreen): cogwheel + View > Settings open the dialog, masked key fields, test / browse buttons,
"Import staged now" enable rules, confirmation dialog and result rows. A stub Sonarr on 127.0.0.1 stands in for the NAS stack."""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import pytest

pytest.importorskip("PyQt6")
from PyQt6.QtWidgets import QDialog, QLineEdit

from gui import settings_dialog as sd
from gui.app import MainWindow
from gui.engine import Engine
from tests.qt.test_gui_v6 import FakeEngine
from tests.test_v712 import SECRET, SPATH, Env


class Eng(FakeEngine):
    """The v6 fake (no docker / VPN) whose settings + import methods are the real Engine's."""

    def __init__(self, real):
        super().__init__()
        self.real, self.home = real, real.home
        self.progress = None

    def __getattr__(self, name):
        return getattr(self.real, name)


class Harness(Env):
    def runTest(self):
        pass


@pytest.fixture
def h():
    t = Harness()
    t.setUp()
    open(os.path.join(t.home, "settings.ini"), "w").write("[general]\nstaging_dir =\nsonarr_url =\n")
    real = Engine(home=t.home)
    real.save_settings({"staging_dir": t.staging, "import_pc_dir": t.nas, "import_sonarr_dir": SPATH,
                        "import_mode": "Move"}, t.url, SECRET, "t" * 40)
    t.real = real
    import run
    old, run.CACHE = run.CACHE, os.path.join(t.home, "cache")     # the import list reads this history, not the real one
    yield t
    run.CACHE = old
    t.tearDown()
    t.tmp.cleanup()


@pytest.fixture
def win(qtbot, h):
    w = MainWindow(Eng(h.real))
    w.vpn_timer.stop()
    qtbot.addWidget(w)
    return w


def capture_exec(monkeypatch, cls, result):
    seen = []

    def fake(self):
        seen.append(self)
        return result
    monkeypatch.setattr(cls, "exec", fake)
    return seen


def test_cogwheel_and_menu_open_settings(win, monkeypatch):
    seen = capture_exec(monkeypatch, sd.SettingsDialog, QDialog.DialogCode.Rejected)
    assert win.settings_btn.text() == "\u2699" and "Settings" in win.settings_btn.toolTip()
    win.settings_btn.click()
    win.settings_action.trigger()
    assert len(seen) == 2 and isinstance(seen[0], sd.SettingsDialog)


def test_secret_fields_masked_and_never_prefilled(win, h):
    dlg = sd.SettingsDialog(win.engine)
    for ed in (dlg.sonarr_key, dlg.tmdb_key):
        assert ed.echoMode() == QLineEdit.EchoMode.Password
        assert ed.text() == "" and ed.placeholderText().startswith("set")
    dlg.sonarr_key.setText("typed")
    dlg.sonarr_eye.click()
    assert dlg.sonarr_key.echoMode() == QLineEdit.EchoMode.Normal and dlg.sonarr_eye.text() == "Hide"
    dlg.sonarr_eye.click()
    assert dlg.sonarr_key.echoMode() == QLineEdit.EchoMode.Password
    seen = [w.text() + w.placeholderText() + w.toolTip() for w in dlg.findChildren(QLineEdit)]
    assert SECRET not in " ".join(seen) and "t" * 40 not in " ".join(seen)
    assert dlg.import_sonarr.text() == SPATH and "Docker on your NAS" in dlg.help.text()


def test_save_keeps_blank_secret_and_rejects_bad_input(win, h, qtbot):
    dlg = sd.SettingsDialog(win.engine)
    dlg.import_pc.setText(os.path.join(h.nas, "does-not-exist"))
    dlg.url.setText("not a url")
    dlg.save()
    assert dlg.result() != QDialog.DialogCode.Accepted
    assert "does not exist" in dlg.error.text() and "Sonarr URL" in dlg.error.text()
    dlg.import_pc.setText(h.nas)
    dlg.url.setText(h.url)
    dlg.mode.setCurrentText("Copy")
    dlg.save()
    assert dlg.result() == QDialog.DialogCode.Accepted and dlg.error.text() == ""
    assert SECRET in open(os.path.join(h.home, ".env")).read()            # blank = kept
    assert h.real.settings_snapshot()["import_mode"] == "Copy"


def test_test_buttons_and_browse(win, h, qtbot, monkeypatch):
    dlg = sd.SettingsDialog(win.engine)
    dlg.test_sonarr()
    qtbot.waitUntil(lambda: dlg.sonarr_res.text().startswith("OK"), timeout=8000)
    assert "4.0.9" in dlg.sonarr_res.text() and SECRET not in dlg.sonarr_res.text()
    dlg.test_folder()
    qtbot.waitUntil(lambda: dlg.test_folder_res.text().startswith("OK"), timeout=8000)
    assert os.listdir(h.nas) == []                          # marker removed
    h.fs.sees_folder = False
    dlg.test_folder()
    qtbot.waitUntil(lambda: "can't see this folder" in dlg.test_folder_res.text(), timeout=15000)
    b = sd.BrowseSonarrDialog(win.engine, "", h.url, "", dlg)
    qtbot.waitUntil(lambda: b.list.count() == 2, timeout=8000)
    assert [b.list.item(i).text() for i in range(2)] == ["/data", "/tv"]
    b.on_open(b.list.item(0))
    h.fs.sees_folder = True
    qtbot.waitUntil(lambda: b.here == "/data", timeout=8000)
    assert b.list.item(1).text() == "imp"
    b.list.setCurrentRow(1)
    b.on_use()
    assert b.chosen == SPATH


def test_import_button_rules(win, h, qtbot):
    assert win.import_btn.isEnabled() and "Copy the staged" in win.import_btn.toolTip()
    win.set_busy(True)
    assert not win.import_btn.isEnabled()
    win.set_busy(False)
    assert win.import_btn.isEnabled()
    os.remove(os.path.join(h.home, "app_settings.json"))
    win.refresh()
    assert not win.import_btn.isEnabled()
    assert "Open Settings" in win.import_btn.toolTip() and "import folder (PC view)" in win.import_btn.toolTip()
    assert SECRET not in win.import_btn.toolTip()


def test_confirm_cancel_sends_nothing_then_import_shows_rows(win, h, qtbot, monkeypatch):
    h.stage((1, 2, 3))
    h.fs.accept = {(3, 1), (3, 2)}
    confirms = capture_exec(monkeypatch, sd.ImportConfirmDialog, QDialog.DialogCode.Rejected)
    win.import_btn.click()
    assert len(confirms) == 1 and "3 episodes" in confirms[0].head.text() and "Move" in confirms[0].dest.text()
    assert confirms[0].list.count() == 3 and "+1 subtitle file" in confirms[0].list.item(0).text()
    assert [r for r in h.fs.requests if r[0] != "GET"] == [] and len(h.items()) == 3
    capture_exec(monkeypatch, sd.ImportConfirmDialog, QDialog.DialogCode.Accepted)
    results = capture_exec(monkeypatch, sd.ImportResultDialog, QDialog.DialogCode.Accepted)
    monkeypatch.setattr("donghua.importer.time.sleep", lambda s: None)
    win.import_btn.click()
    assert win.busy and not win.import_btn.isEnabled()
    qtbot.waitUntil(lambda: bool(results), timeout=30000)
    res = results[0]
    assert res.head.text() == "Imported 2, rejected 1, skipped 0."
    texts = [res.list.item(i).text() for i in range(res.list.count())]
    assert "S03E01" in texts[0] and "imported (staged copy deleted)" in texts[0]
    assert "rejected: not imported - check Sonarr > Activity" in texts[2]
    assert not win.busy
    # v7.13 Move rule: E03 was rejected by Sonarr but its NAS copy verified, so the local copy is deleted too
    assert "local copy: deleted" in texts[2] and res.nas_list.count() == 1
    assert [i.se for i in h.items()] == []
    assert {r[0] for r in h.fs.requests} == {"GET", "POST"}
