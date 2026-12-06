"""Episode tree (v7, mockup A) and the app theme. The tree is a VIEW over PlanModel.items: every pick goes
through gui.model (set_tick and the bulk helpers), the tree only renders it and forwards clicks."""
from __future__ import annotations

import json
import os

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QPainter, QPalette, QPen, QPolygonF
from PyQt6.QtWidgets import (QApplication, QProxyStyle, QStyle, QStyledItemDelegate, QStyleFactory,
                             QStyleOptionViewItem,
                             QTreeWidget, QTreeWidgetItem)

from gui import model as m


def shown_groups(items, idxs):
    """v7.19: the episode's source groups without the mirror rows the subs mode hid (empty groups dropped)."""
    out = []
    for src, sidx in m.source_groups(items, idxs):
        keep = [n for n in sidx if not items[n].hidden]
        if keep:
            out.append((src, keep))
    return out

# current theme colours (apply_theme() swaps the dict content; everything reads T[...] at paint time)
T: dict = {}
COL_EP, COL_PICK, COL_DETAIL, COL_STATUS = range(4)
TREE_COLUMNS = ("Episode", "Download from", "Quality \u00b7 subs", "Status / reason")
ROLE_KIND, ROLE_ITEM, ROLE_SORT = Qt.ItemDataRole.UserRole, Qt.ItemDataRole.UserRole + 1, Qt.ItemDataRole.UserRole + 2
PREFS_NAME = "gui_prefs.json"


# ---------------------------------------------------------------- theme
class ThemedStyle(QProxyStyle):
    """Fusion, but check indicators get a clearly visible border in both themes (Fusion's own outline is
    derived from the window colour and vanishes on a dark background)."""

    def drawPrimitive(self, pe, opt, painter, widget=None):
        P = QStyle.PrimitiveElement
        if pe not in (P.PE_IndicatorItemViewItemCheck, P.PE_IndicatorCheckBox) or not T:
            return super().drawPrimitive(pe, opt, painter, widget)
        S = QStyle.StateFlag
        on = bool(opt.state & S.State_On)
        enabled = bool(opt.state & S.State_Enabled)
        side = min(opt.rect.width(), opt.rect.height(), 16) - 2
        r = QRectF(opt.rect.x() + (opt.rect.width() - side) / 2, opt.rect.y() + (opt.rect.height() - side) / 2,
                   side, side)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        fill = QColor(T["highlight"] if on and enabled else T["base"])
        edge = QColor(T["highlight"] if on and enabled else T["muted"])
        if not enabled:
            edge.setAlphaF(0.45)
            fill = QColor(T["button"]) if on else fill
        painter.setPen(QPen(edge, 1.2))
        painter.setBrush(fill)
        painter.drawRoundedRect(r.adjusted(0.5, 0.5, -0.5, -0.5), 3, 3)
        if on:
            pen = QPen(QColor(T["hl_text"] if enabled else T["muted"]), 2)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            x, y, s = r.x(), r.y(), r.width()
            painter.drawPolyline(QPolygonF([QPointF(x + s * .25, y + s * .52), QPointF(x + s * .43, y + s * .70),
                                            QPointF(x + s * .76, y + s * .32)]))
        painter.restore()


def load_prefs(home) -> dict:
    try:
        with open(os.path.join(home, PREFS_NAME), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def save_prefs(home, prefs: dict) -> None:
    if not home:
        return
    try:
        with open(os.path.join(home, PREFS_NAME), "w", encoding="utf-8") as f:
            json.dump(prefs, f, indent=1)
    except OSError:
        pass


def apply_theme(name: str = "dark", app=None) -> str:
    """Whole-app palette (Fusion + QPalette + a small stylesheet). Applies to every window and dialog,
    including QMessageBox, because it is set on the QApplication. -> the applied theme name."""
    name = name if name in m.THEMES else "dark"
    T.clear()
    T.update(m.THEMES[name], name=name)
    app = app or QApplication.instance()
    if app is None:
        return name
    if not isinstance(app.style(), ThemedStyle):
        app.setStyle(ThemedStyle(QStyleFactory.create("Fusion")))
    p = QPalette()
    c = QColor
    R = QPalette.ColorRole
    for role, key in ((R.Window, "window"), (R.Base, "base"), (R.AlternateBase, "alt"), (R.Button, "button"),
                      (R.WindowText, "text"), (R.Text, "text"), (R.ButtonText, "text"), (R.ToolTipBase, "base"),
                      (R.ToolTipText, "text"), (R.Highlight, "highlight"), (R.HighlightedText, "hl_text"),
                      (R.PlaceholderText, "muted"), (R.BrightText, "err"), (R.Link, "bar")):
        p.setColor(role, c(T[key]))
    for role in (R.WindowText, R.Text, R.ButtonText):
        p.setColor(QPalette.ColorGroup.Disabled, role, c(T["muted"]))
    app.setPalette(p)
    app.setStyleSheet(
        f"QToolTip {{ color: {T['text']}; background: {T['base']}; border: 1px solid {T['track']}; }}"
        f"QTreeView {{ alternate-background-color: {T['alt']}; }}"
        f"QHeaderView::section {{ background: {T['button']}; color: {T['text']}; border: 0; "
        f"border-right: 1px solid {T['track']}; padding: 4px 6px; }}")
    return name


# ---------------------------------------------------------------- delegate
BAR_PAD_X, BAR_PAD_Y = 6, 2          # cell -> bar inset (px); the bar keeps the full remaining height
ROW_EXTRA = 12                       # row height = font height + this (bar pad 2x2 + 8 px of bar around the text)


def min_row_height(fm) -> int:
    """Smallest row that fits a progress bar with its % text: font height + ROW_EXTRA (scales with the font, so
    it also holds at 125% / 150% display scaling)."""
    return fm.height() + ROW_EXTRA


def bar_rect(cell, fm) -> QRectF:
    """The bar / pill rectangle inside a status cell. Never shorter than the font height + 8."""
    r = QRectF(cell).adjusted(BAR_PAD_X, BAR_PAD_Y, -BAR_PAD_X, -BAR_PAD_Y)
    need = fm.height() + 8
    if r.height() < need:
        c = r.center().y()
        r.setTop(c - need / 2)
        r.setBottom(c + need / 2)
    return r


class SelectionDelegate(QStyledItemDelegate):
    """Selected rows are repainted with the highlight text colour: a cell's own foreground (muted, error,
    source colour) would otherwise sit on the selection highlight at 1.0-3.9:1 (see model.paint_fg).
    Every row is at least min_row_height tall, so the progress bar and its % text always fit (v7.7)."""

    def sizeHint(self, option, index):
        sz = super().sizeHint(option, index)
        sz.setHeight(max(sz.height(), min_row_height(option.fontMetrics)))
        return sz

    def initStyleOption(self, option, index):
        super().initStyleOption(option, index)
        if option.state & QStyle.StateFlag.State_Selected and T:
            c = QColor(m.paint_fg(T, "muted", True))
            for role in (QPalette.ColorRole.Text, QPalette.ColorRole.HighlightedText, QPalette.ColorRole.WindowText):
                option.palette.setColor(role, c)


class StatusDelegate(SelectionDelegate):
    """Status cell: a progress bar while running, a green pill when staged, coloured text for errors; else default."""

    def paint(self, painter, option, index):
        it = index.data(ROLE_ITEM)
        tone = m.status_tone(it) if isinstance(it, m.PlanItem) else "normal"
        if tone not in ("progress", "ok", "error"):
            return super().paint(painter, option, index)
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = ""
        style = opt.widget.style() if opt.widget else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        r = bar_rect(option.rect, option.fontMetrics)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        text = m.status_text(it)
        if tone == "progress":
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(T["track"]))
            painter.drawRoundedRect(r, 4, 4)
            painter.setBrush(QColor(T["bar"]))
            painter.drawRoundedRect(QRectF(r.left(), r.top(), max(r.width() * it.pct / 100.0, 0), r.height()), 4, 4)
            painter.setPen(QColor(T["bar_text"]))
            el = painter.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, int(r.width()) - 8)
            painter.drawText(r, Qt.AlignmentFlag.AlignCenter, el)
        elif tone == "ok":
            f = QFont(option.font)
            f.setBold(True)
            painter.setFont(f)
            w = min(painter.fontMetrics().horizontalAdvance(text) + 20, r.width())
            pill = QRectF(r.left(), r.top(), w, r.height())
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(T["ok_bg"]))
            painter.drawRoundedRect(pill, r.height() / 2, r.height() / 2)
            painter.setPen(QColor(T["ok_fg"]))
            el = painter.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, int(w) - 12)
            painter.drawText(pill, Qt.AlignmentFlag.AlignCenter, el)
        else:
            selected = bool(option.state & QStyle.StateFlag.State_Selected)
            painter.setPen(QColor(m.paint_fg(T, "err", selected)))
            el = painter.fontMetrics().elidedText(text, Qt.TextElideMode.ElideRight, int(r.width()))
            painter.drawText(r, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, el)
        painter.restore()


# ---------------------------------------------------------------- tree
class Node(QTreeWidgetItem):
    """Sorts on ROLE_SORT (episode order = season*10000+episode), not on the display text."""

    def __lt__(self, other):
        a, b = self.data(0, ROLE_SORT), other.data(0, ROLE_SORT)
        if a is not None and b is not None:
            try:
                return a < b
            except TypeError:                 # a warning row (int key) next to an episode (show name key): first
                return isinstance(a[0], int)
        return super().__lt__(other)


class EpisodeTree(QTreeWidget):
    """Top level = episode (include checkbox, chosen-source badge, status); children = source groups with
    'n of m usable'; grandchildren = that source's mirrors, pick-one (radio behaviour from model.set_tick)."""

    def __init__(self, plan_model, parent=None):
        super().__init__(parent)
        self.pm = plan_model
        self.ep_nodes: dict = {}          # ep key -> (Node, [item index])
        self.row_nodes: dict = {}         # item index -> mirror Node
        self.row_ep: dict = {}            # item index -> ep key
        self.group_nodes: dict = {}       # (ep key, source) -> group Node
        self._syncing = False
        self.setColumnCount(len(TREE_COLUMNS))
        self.setHeaderLabels(list(TREE_COLUMNS))
        self.setUniformRowHeights(True)
        self.setIndentation(22)
        self.setAlternatingRowColors(True)
        self.setSortingEnabled(True)
        self.setItemDelegate(SelectionDelegate(self))
        self.setItemDelegateForColumn(COL_STATUS, StatusDelegate(self))
        for c, w in enumerate((300, 210, 170, 300)):
            self.setColumnWidth(c, w)
        self.itemChanged.connect(self._on_item_changed)
        plan_model.modelReset.connect(self.rebuild)
        plan_model.dataChanged.connect(self._on_data_changed)

    # ---- build ----
    def rebuild(self):
        self._syncing = True
        self.setSortingEnabled(False)
        self.clear()
        self.ep_nodes, self.row_nodes, self.row_ep, self.group_nodes = {}, {}, {}, {}
        items = self.pm.items
        bold = QFont(self.font())
        bold.setBold(True)
        # per-page show (pm.seasons not None): zero-row page warnings first (greyed), then one header per season
        # "Season N  x of y in Sonarr - k new"; a fully owned season is collapsed and greyed. Else: as before.
        seasons = getattr(self.pm, "seasons", None)
        self.season_nodes, self.grey_eps = {}, set()
        for n, text in enumerate(getattr(self.pm, "warnings", None) or ()):
            w = Node([f"⚠ {text}", "", "", ""])
            w.setData(0, ROLE_KIND, ("warning", n))
            w.setData(0, ROLE_SORT, (-1, n))
            w.setFlags(Qt.ItemFlag.ItemIsEnabled)
            w.setToolTip(COL_EP, text)
            w.setForeground(COL_EP, QColor(T["muted"]))
            self.addTopLevelItem(w)
            w.setFirstColumnSpanned(True)
        if seasons is None:
            groups = [(None, False, m.group_episodes(items))]
        else:
            groups = []
            # no Sonarr: pm.downloaded (the app's own history) gives "x of y downloaded" headers and the greying
            for s, text, owned, eps in m.season_sections(items, seasons, getattr(self.pm, "downloaded", None)):
                h = Node([text, "", "", ""])
                h.setData(0, ROLE_KIND, ("season", s, owned))
                h.setData(0, ROLE_SORT, (999 if s is None else s, 0))
                h.setFlags(Qt.ItemFlag.ItemIsEnabled)
                h.setFont(COL_EP, bold)
                if owned:
                    h.setForeground(COL_EP, QColor(T["muted"]))
                self.addTopLevelItem(h)
                h.setFirstColumnSpanned(True)
                self.season_nodes[s] = h
                groups.append((h, owned, eps))
        for header, owned, eps in groups:
            for key, idxs in eps:
                self._add_episode(key, idxs, header, bold)
                if owned:
                    self.grey_eps.add(key)
        self.setSortingEnabled(True)
        self.sortItems(COL_EP, Qt.SortOrder.AscendingOrder)
        for h in self.season_nodes.values():           # fully owned seasons collapsed, the rest open
            h.setExpanded(not h.data(0, ROLE_KIND)[2])
        self._syncing = False
        self.refresh_all()

    def _add_episode(self, key, idxs, header, bold):
        """One episode node (top level, or under its season header) with its source groups and mirror rows."""
        items = self.pm.items
        first = items[idxs[0]]
        title = first.title if first.title and first.title != "TBA" else ""
        ep = Node([f"{first.se}   {title}".rstrip() if first.se != "-" else f"-   {first.show}", "", "", ""])
        ep.setData(0, ROLE_KIND, ("ep", key))
        ep.setData(0, ROLE_SORT, (first.show.casefold(), 99 if first.season is None else first.season,
                                  first.episode or 0, idxs[0]))
        ep.setFont(COL_EP, bold)
        if header is None:
            self.addTopLevelItem(ep)
        else:
            header.addChild(ep)
        self.ep_nodes[key] = (ep, idxs)
        for src, sidx in shown_groups(items, idxs):
            g = Node([src, "", "", m.usable_text(items, sidx)])
            g.setData(0, ROLE_KIND, ("group", key))
            g.setData(0, ROLE_SORT, (sidx[0],))          # source groups and mirrors keep plan (try / page) order
            g.setFlags(Qt.ItemFlag.ItemIsEnabled)
            ep.addChild(g)
            self.group_nodes[(key, src)] = g
            for n in sidx:
                it = items[n]
                c = Node([it.mirror, "", "", ""])
                c.setData(0, ROLE_KIND, ("row", n))
                c.setData(0, ROLE_SORT, (n,))
                c.setData(0, ROLE_ITEM, it)
                c.setData(COL_STATUS, ROLE_ITEM, it)
                g.addChild(c)
                self.row_nodes[n] = c
                self.row_ep[n] = key

    # ---- render ----
    def refresh_all(self):
        for key in self.ep_nodes:
            self.refresh_episode(key)

    def _on_data_changed(self, top, bottom, *_):
        keys = {self.row_ep.get(r) for r in range(top.row(), bottom.row() + 1)}
        for k in keys - {None}:
            self.refresh_episode(k)

    def refresh_episode(self, key):
        ep, idxs = self.ep_nodes[key]
        items, locked = self.pm.items, self.pm.locked
        self._syncing = True
        muted, err, text = QColor(T["muted"]), QColor(T["err"]), QColor(T["text"])
        pick = m.picked(items, idxs)
        held = m.held_only(items, idxs)               # v7.18: only duration-held rows: greyed, 'tick to include'
        usable = m.default_pick(items, idxs) is not None or held
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if usable and not locked:
            flags |= Qt.ItemFlag.ItemIsUserCheckable
        ep.setFlags(flags)
        if usable:
            ep.setCheckState(COL_EP, Qt.CheckState.Checked if pick is not None else Qt.CheckState.Unchecked)
        else:
            ep.setData(COL_EP, Qt.ItemDataRole.CheckStateRole, None)
        # the row the episode reports: the one running / finished, else the pick
        rep = next((n for n in idxs if items[n].state != m.IDLE), pick)
        ep.setData(COL_STATUS, ROLE_ITEM, items[rep] if rep is not None else None)
        if pick is not None or rep is not None:
            it = items[pick if pick is not None else rep]
            ep.setText(COL_PICK, f"\u25cf {it.source} / {it.mirror}")
            ep.setToolTip(COL_PICK, f"{it.source} / {it.mirror}")
            ep.setForeground(COL_PICK, QColor(T["src"].get(it.source, T["text"])))
            ep.setText(COL_DETAIL, self._detail(it))
            st = m.status_text(items[rep]) if rep is not None else ""
            if rep is not None and items[rep].state == m.IDLE:
                st = "will download" if items[rep].checkable else st
            ep.setText(COL_STATUS, st)
            ep.setForeground(COL_STATUS, QColor(T["ok_fg"]) if st == "will download" else text)
            ep.setToolTip(COL_STATUS, m.status_tooltip(items[rep]) if rep is not None else "")
        else:
            reason = m.episode_reason(items, idxs)
            staged = any(items[n].status == "staged" or items[n].state == m.STAGED for n in idxs)
            owned = any(items[n].status == "owned" for n in idxs)          # v7.16
            hidden = not staged and not owned and m.subs_hidden_only(items, idxs)   # v7.19: never silent
            ep.setText(COL_PICK, "held (duration)" if held else "skipped" if usable else "already staged" if staged
                       else "already in Sonarr" if owned else "hidden by Subs" if hidden else "no usable source")
            ep.setForeground(COL_PICK, muted if usable or staged or owned or hidden else err)
            ep.setText(COL_DETAIL, "")
            if held:
                first = items[m.default_pick(items, idxs, held=True)]
                ep.setText(COL_STATUS, m.held_text(first.reason))
                ep.setToolTip(COL_STATUS, "; ".join(dict.fromkeys(
                    items[n].reason for n in idxs if items[n].reason)))
            else:
                ep.setText(COL_STATUS, "unticked - tick to include" if usable else reason)
                ep.setToolTip(COL_STATUS, "" if usable else "; ".join(dict.fromkeys(
                    items[n].reason for n in idxs if items[n].reason)))
            ep.setForeground(COL_STATUS, muted)
        for c in (COL_EP, COL_DETAIL):
            ep.setForeground(c, text if usable and not (held and pick is None) else muted)
        for src, sidx in shown_groups(items, idxs):
            g = self.group_nodes[(key, src)]
            g.setForeground(COL_EP, QColor(T["src"].get(src, T["text"])))
            g.setForeground(COL_STATUS, muted)
            g.setText(COL_STATUS, m.usable_text(items, sidx))
            for n in sidx:
                self._render_row(n)
        if key in getattr(self, "grey_eps", ()):         # per-page show: an episode of a fully owned season
            for c in range(len(TREE_COLUMNS)):
                ep.setForeground(c, muted)
        self._syncing = False

    @staticmethod
    def _detail(it) -> str:
        return m.SEP.join(x for x in (it.quality if it.quality != "-" else "", it.subs) if x)

    def _render_row(self, n):
        it, c = self.pm.items[n], self.row_nodes[n]
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if it.checkable and not self.pm.locked:
            flags |= Qt.ItemFlag.ItemIsUserCheckable
        c.setFlags(flags)
        if it.checkable:
            c.setCheckState(COL_EP, Qt.CheckState.Checked if it.ticked else Qt.CheckState.Unchecked)
        else:
            c.setData(COL_EP, Qt.ItemDataRole.CheckStateRole, None)
        c.setText(COL_DETAIL, self._detail(it))
        st = m.row_status_text(it)                         # failing mirror: reason visible (deduped), not only in the tooltip
        c.setText(COL_STATUS, st)
        c.setToolTip(COL_STATUS, it.tip or it.reason or it.detail or "")
        c.setToolTip(COL_EP, it.reason if not it.checkable else "")
        muted = QColor(T["muted"])
        if it.checkable and m.is_held(it) and not it.ticked:   # v7.18: a held row stays greyed until ticked
            for col in (COL_EP, COL_DETAIL, COL_STATUS):
                c.setForeground(col, muted)
            c.setToolTip(COL_EP, it.reason)
        elif it.checkable:
            for col in (COL_EP, COL_DETAIL, COL_STATUS):
                c.setForeground(col, QColor(T["text"]))
        else:
            c.setForeground(COL_EP, muted)
            c.setForeground(COL_DETAIL, muted)
            c.setForeground(COL_STATUS, QColor(T["err"]) if it.status not in ("staged", "owned") else muted)

    # ---- interactions (forwarded to the model; the model decides) ----
    def _on_item_changed(self, node, col):
        if self._syncing or col != COL_EP:
            return
        kind = node.data(0, ROLE_KIND)
        if not kind:
            return
        on = node.checkState(COL_EP) == Qt.CheckState.Checked
        if kind[0] == "row":
            if not self.pm.setData(self.pm.index(kind[1], 0), Qt.CheckState.Checked if on else Qt.CheckState.Unchecked,
                                   Qt.ItemDataRole.CheckStateRole):
                self.refresh_episode(self.row_ep[kind[1]])
        elif kind[0] == "ep":
            _, idxs = self.ep_nodes[kind[1]]
            mode = getattr(self.pm, "subs_mode", "any")                                     # v7.19
            self.pm.apply(lambda items: (m.include_episode(items, idxs, held=True, mode=mode) if on   # v7.18: by
                                         else m.clear_episode(items, idxs)))    # hand, a held row may be picked

    def item_at(self, node):
        """Context-menu target: a mirror row -> its PlanItem; an episode -> its pick (else its first row)."""
        kind = node.data(0, ROLE_KIND) if node else None
        if not kind or kind[0] not in ("row", "ep", "group"):     # a season header / warning row: no item
            return None
        if kind[0] == "row":
            return self.pm.items[kind[1]]
        _, idxs = self.ep_nodes[kind[1]]
        n = m.picked(self.pm.items, idxs)
        return self.pm.items[idxs[0] if n is None else n]

    # ---- test / screenshot hooks ----
    def episode_node(self, se: str):
        return next((n for n, _ in self.ep_nodes.values() if n.text(COL_EP).startswith(se)), None)
