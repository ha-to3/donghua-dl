"""v7.7 Qt checks (pytest-qt, offscreen): Find show TMDB flow (3 steps, editable offset, save content, no-key fallback)
and the progress-bar layout (label / bar / status never overlap or clip). Fixtures only; no network."""
import json
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

import pytest

pytest.importorskip("PyQt6")
from PyQt6.QtCore import QModelIndex, QRect, Qt
from PyQt6.QtGui import QFontMetrics

from donghua import planner, tmdb
from gui import model as m
from gui import tree as tr
from gui.app import FindDialog, MainWindow
from tests.qt.test_gui_v6 import FakeEngine as BaseEngine

FX = os.path.join(ROOT, "tests", "fixtures")


def fx(name):
    with open(os.path.join(FX, name), encoding="utf-8") as f:
        return json.load(f)


def fx_series():
    ser = tmdb.parse_series(fx("tmdb_tv_1001.json"), fx("tmdb_alt_1001.json"))
    for n in (1, 2, 3):
        tmdb.merge_season_json(ser, fx(f"tmdb_season_1001_{n}.json"))
    return ser


class TmdbEngine(BaseEngine):
    def __init__(self, key=True):
        super().__init__()
        self.key, self.calls, self.find_args, self.save_args = key, [], [], []

    def tmdb_available(self):
        return self.key

    def tmdb_search(self, q):
        self.calls.append(("search", q))
        hits = tmdb.parse_search(fx("tmdb_search.json"))
        tmdb.apply_details_to_hit(hits[0], fx("tmdb_tv_1001.json"))
        return hits

    def tmdb_show(self, tv_id):
        self.calls.append(("show", tv_id))
        return fx_series()

    def find_show(self, title, season, alt_titles=(), kinds=None):
        self.find_args.append((title, season, tuple(alt_titles)))
        res = super().find_show(title, season)
        res["lmanime"] = [{"title": "Jade Dynasty", "url": "https://lmanime.com/anime/jd/", "kind": "ONA", "status": ""}]
        return res

    def save_pick(self, title, season, picks, offsets=None, tmdb_id=None):
        self.save_args.append((title, season, dict(picks), offsets, tmdb_id))
        return super().save_pick(title, season, picks, offsets)


@pytest.fixture
def win(qtbot):
    w = MainWindow(TmdbEngine())
    qtbot.addWidget(w)
    w.show()
    return w


def settle(qtbot, dlg):
    qtbot.waitUntil(lambda: dlg.thread is None, timeout=5000)


def to_step3(qtbot, win, season_row=2):
    for cb in win.boxes.values():                          # v7.14: Find show searches the ticked boxes
        cb.setChecked(True)
    dlg = FindDialog(win)
    qtbot.addWidget(dlg)
    dlg.show()
    dlg.title.setText("jade dynasty")
    dlg.search()
    settle(qtbot, dlg)
    dlg.hits.setCurrentRow(0)
    settle(qtbot, dlg)
    dlg.seasons.setCurrentRow(season_row)
    settle(qtbot, dlg)
    return dlg


def test_step1_results_radio_rows_films_marked(win, qtbot):
    dlg = FindDialog(win)
    qtbot.addWidget(dlg)
    dlg.show()
    assert dlg.tmdb_on and dlg.season.isHidden() and not dlg.hits.isHidden()
    dlg.title.setText("jade dynasty")
    dlg.search()
    settle(qtbot, dlg)
    assert dlg.hits.count() == 3
    first = dlg.hits.item(0).text()
    assert "Jade Dynasty (2022)" in first and "Chinese animation" in first and "3 seasons" in first
    film = dlg.hits.item(2)
    assert "FILM" in film.text() and not (film.flags() & Qt.ItemFlag.ItemIsSelectable)
    assert dlg.seasons.count() == 0 and dlg.tree.topLevelItemCount() == 0


def test_step2_season_list_replaces_the_spin_box(win, qtbot):
    dlg = FindDialog(win)
    qtbot.addWidget(dlg)
    dlg.show()
    dlg.title.setText("jade dynasty")
    dlg.search()
    settle(qtbot, dlg)
    dlg.hits.setCurrentRow(0)
    settle(qtbot, dlg)
    assert dlg.hits.item(0).text().startswith("\u25cf") and dlg.hits.item(1).text().startswith("\u25cb")
    texts = [dlg.seasons.item(i).text() for i in range(dlg.seasons.count())]
    assert texts[0].startswith("Season 1   26 eps   2022-10 -> 2023-04")
    assert texts[2].startswith("Season 3   26 eps") and texts[-1] == "Season 0   4 eps   specials"
    assert dlg.season.isHidden()


def test_step3_search_uses_tmdb_name_and_prefills_editable_offset(win, qtbot):
    dlg = to_step3(qtbot, win, season_row=2)                    # Season 3
    eng = win.engine
    assert eng.find_args[-1] == ("Jade Dynasty", 3, ("\u8bdb\u4ed9", "Zhu Xian", "Zhu Xian Season 2"))
    assert dlg.offsets.text() == "lmanime=-46" and dlg.offsets.isEnabled()
    assert "from TMDB" in dlg.offset_note.text()
    dlg.offsets.setText("lmanime=-68")                         # the user types over it
    assert dlg.offsets.text() == "lmanime=-68"
    assert dlg.tree.topLevelItemCount() == 6


def test_season_one_has_no_offset_suggestion(win, qtbot):
    dlg = to_step3(qtbot, win, season_row=0)
    assert dlg.offsets.text() == "" and dlg.offset_note.text() == ""


def test_save_writes_tmdb_name_season_id_offset_and_youtube_is_ticked_by_default(win, qtbot):
    dlg = to_step3(qtbot, win, season_row=2)
    yt = dlg.tree.topLevelItem(5)
    assert yt.child(0).checkState(0) == Qt.CheckState.Checked           # the fallback is ticked
    assert dlg.tree.topLevelItem(0).child(0).checkState(0) == Qt.CheckState.Unchecked    # sites are not
    assert dlg.save.isEnabled()
    lm = dlg.tree.topLevelItem(2).child(0)
    lm.setCheckState(0, Qt.CheckState.Checked)
    dlg.offsets.setText("lmanime=-68")
    dlg.save_picks()
    assert win.engine.save_args == [("Jade Dynasty", 3, {"lmanime": "https://lmanime.com/anime/jd/", "youtube": True},
                                     {"lmanime": -68}, 1001)]


def test_no_key_falls_back_to_manual_season(qtbot):
    w = MainWindow(TmdbEngine(key=False))
    qtbot.addWidget(w)
    w.show()
    dlg = FindDialog(w)
    qtbot.addWidget(dlg)
    dlg.show()
    assert not dlg.tmdb_on and not dlg.season.isHidden() and dlg.hits.isHidden() and dlg.seasons.isHidden()
    assert "TMDB key missing" in dlg.note.text() and "TMDB_READ_TOKEN" in dlg.note.text()
    assert "Using manual season" in dlg.note.text()
    dlg.title.setText("Renegade Immortal")
    dlg.season.setValue(2)
    dlg.search()
    settle(qtbot, dlg)
    assert w.engine.calls == [] and w.engine.find_args == [("Renegade Immortal", 2, ())]   # no TMDB call; old flow ran
    assert dlg.tree.topLevelItemCount() == 6


def test_tmdb_failure_falls_back_without_crashing(qtbot):
    class Down(TmdbEngine):
        def tmdb_search(self, q):
            raise RuntimeError("TMDB request failed (see the log)")
    w = MainWindow(Down())
    qtbot.addWidget(w)
    dlg = FindDialog(w)
    qtbot.addWidget(dlg)
    dlg.show()
    dlg.title.setText("x")
    dlg.search()
    settle(qtbot, dlg)
    assert not dlg.tmdb_on and "Using manual season" in dlg.note.text()


# ---------------------------------------------------------------- progress bar layout (Part 1)
def _items():
    def row(ep, status):
        e = planner.Entry(f"a{ep}", f"Ep {ep}", 1300.0, source="animexin", mirror="ok.ru", has_1080=True, max_height=1080)
        return planner.Row(e, status, 1, ep, series="Demo")
    return [m.make_item(i, row(i + 1, s)) for i, s in enumerate(("new", "new", "staged"))]


@pytest.mark.parametrize("scale", [1.0, 1.25, 1.5])
def test_bar_rect_fits_text_and_never_leaves_the_cell(qtbot, scale):
    from PyQt6.QtGui import QFont
    f = QFont("Segoe UI")
    f.setPointSizeF(9 * scale)
    fm = QFontMetrics(f)
    cell = QRect(0, 0, 260, tr.min_row_height(fm))
    r = tr.bar_rect(cell, fm)
    assert r.height() >= fm.height() + 8 - 0.01
    assert r.top() >= cell.top() and r.bottom() <= cell.bottom() + 0.01 and r.left() >= 0 and r.right() <= cell.right()
    tiny = tr.bar_rect(QRect(0, 0, 260, 10), fm)                      # even a squeezed cell keeps a readable bar
    assert tiny.height() >= fm.height() + 8 - 0.01


@pytest.mark.parametrize("scale", [1.0, 1.25, 1.5])
def test_status_rows_fit_label_bar_and_status_line(win, qtbot, scale):
    """The 'already staged' pill, the running bar (with its % text) and the 'queued' text each get a full row."""
    win.setFont(_scaled(win.font(), scale))
    win.tree.setFont(_scaled(win.tree.font(), scale))
    win.on_scan_finished(_items(), True)
    win.model.items[0].state, win.model.items[0].pct = m.RUNNING, 18
    win.model.items[1].state = m.QUEUED
    win.model.items[2].state = m.STAGED
    win.refresh()
    win.tree.expandAll()
    win.show()
    qtbot.wait(50)
    view, fm = win.tree, win.tree.fontMetrics()
    need = tr.min_row_height(fm)
    rects = []

    def walk(parent):
        for i in range(view.model().rowCount(parent)):
            idx = view.model().index(i, tr.COL_STATUS, parent)
            r = view.visualRect(idx)
            if r.isValid() and r.height() > 0:
                assert r.height() >= need, (r.height(), need)
                b = tr.bar_rect(r, fm)
                assert b.height() >= fm.height() + 8 - 0.01 and b.top() >= r.top() and b.bottom() <= r.bottom() + 0.01
                rects.append(r)
            walk(view.model().index(i, 0, parent))
    walk(view.rootIndex())
    assert len(rects) >= 3
    for a, b in zip(rects, rects[1:]):
        assert not a.intersects(b)                                  # no two rows share pixels


def _scaled(font, scale):
    f = type(font)(font)
    f.setPointSizeF(max(font.pointSizeF(), 9.0) * scale)
    return f
