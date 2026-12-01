"""v7.23 Qt checks (offscreen, fake engine, no network): vpn = none shows a permanent "Direct connection" banner,
themed (light and dark), never clipped; the other modes show none and keep their VPN strip."""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import pytest  # noqa: E402

pytest.importorskip("PyQt6")
from PyQt6.QtCore import QRect, Qt  # noqa: E402

from donghua import netmode  # noqa: E402
from gui import model as m  # noqa: E402
from gui.app import MainWindow  # noqa: E402
from gui.tree import T  # noqa: E402
from tests.qt.test_gui_v6 import FakeEngine  # noqa: E402


class NoneEngine(FakeEngine):
    vpn_mode = "none"
    provider, connected, leak_ok = "none (direct)", False, None


def window(qtbot, engine):
    w = MainWindow(engine)
    qtbot.addWidget(w)
    w.show()
    qtbot.waitExposed(w)
    return w


def test_banner_text_is_the_agreed_sentence():
    assert netmode.BANNER_TEXT == "Direct connection - your IP is visible to these sites"


def test_banner_is_visible_in_none_mode_in_dark_and_light(qtbot):
    w = window(qtbot, NoneEngine())
    assert w.banner.isVisible() and w.banner.text() == netmode.BANNER_TEXT
    for dark in (False, True, False):
        w.set_dark(dark)
        assert w.banner.isVisible()
        assert T["err"] in w.banner.styleSheet() and T["alt"] in w.banner.styleSheet()
        assert m.contrast(T["err"], T["alt"]) >= 4.5, T["name"]


def test_banner_is_not_clipped(qtbot):
    w = window(qtbot, NoneEngine())
    for width in (980, 520, 320):               # wide window and narrow ones where the text wraps
        w.resize(width, 620)
        qtbot.wait(20)
        b = w.banner
        fm = b.fontMetrics()
        need = fm.boundingRect(QRect(0, 0, max(1, b.width() - 2 * b.margin() - 2), 10000),
                               int(Qt.TextFlag.TextWordWrap), b.text()).height() + 2 * b.margin()
        assert b.height() >= need, (width, b.height(), need)
        assert b.height() >= fm.height() + 2 * b.margin()


def test_banner_stays_while_a_scan_is_busy_and_the_strip_says_direct(qtbot):
    w = window(qtbot, NoneEngine())
    w.busy = True
    w.on_vpn_state("none (direct)", False, None)
    assert w.banner.isVisible()
    assert "direct connection" in w.vpn.text() and "disconnected" not in w.vpn.text()
    w.busy = False


def test_no_banner_for_gluetun_or_external(qtbot):
    for mode in ("gluetun", "external"):
        eng = FakeEngine()
        eng.vpn_mode = mode
        w = window(qtbot, eng)
        assert not w.banner.isVisible(), mode
    w = window(qtbot, FakeEngine())             # an engine without the attribute = gluetun
    assert not w.banner.isVisible()
    assert w.vpn.text().startswith("VPN: airvpn")


def test_none_mode_does_not_poll_the_vpn(qtbot):
    eng = NoneEngine()
    eng.probed = 0
    eng.vpn_probe = lambda: (setattr(eng, "probed", eng.probed + 1) or True)
    w = window(qtbot, eng)
    w.poll_vpn()
    qtbot.wait(50)
    assert eng.probed == 0
