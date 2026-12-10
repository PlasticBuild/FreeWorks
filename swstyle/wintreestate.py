# SPDX-License-Identifier: LGPL-2.1-or-later
"""wintreestate-050: each part window keeps its own FeatureManager tree place, and one click in a
tiled window's tree picks the row, as in SolidWorks.

SolidWorks, two parts tiled side by side (Ati's video, 12-04): each window's FeatureManager tree
stays where the user left it (scrolled down to Fillet3 in one window, at the top in the other), and
clicking a feature in the other window's tree makes that window active AND selects the feature in
one click.

FreeWorks before this:
  * the FeatureManager tree (fmtree.FeatureTree) is one widget that shows the active document; on a
    switch it put back the scroll position it had in the window being LEFT, so the second part's tree
    came up scrolled to wherever the first part's was (or past its end);
  * with the per-window panes on (winpanes, sidebyside-050), a click on another window's pane picture
    only made that window active: the row under the pointer was not picked, a second click was needed.

With this on:
  * the tree remembers its scroll position per document, and a document seen for the first time
    starts at the top (expanded rows were already kept per document: their keys start with the part's
    name);
  * a click on a row in a tiled window's pane picture makes the window active, then picks that row in
    the live tree once it has moved in (the picture is the same pane at the same width and the same
    scroll, so the row under the pointer is the row that was clicked). Ctrl / Shift add to the
    selection as in the tree. A click on anything else in the picture only activates, as before.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/PerWindowTreeState (bool; read at start-up).
fmtree.py and winpanes.py are not edited: FeatureTree.__init__ (new trees) and the live trees get two
extra slots; winpanes._Still.mousePressEvent and winpanes.sync are wrapped at start-up.
"""
import time

import FreeCAD as App

PARAM = "PerWindowTreeState"
ORIGINAL = {}
PENDING = {"click": None}      # (window sub, point in the pane, modifiers, time)
CLICK_LIFE = 3.0               # s: a click not replayed by then is dropped
SETTLE_MS = 120                # after the pane moved in: the tree's rebuild (fmtree.SOON 30 ms) and its scroll


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


# --------------------------------------------------------------------------- scroll per document (plain logic)
class ScrollMemory:
    """Scroll positions by document name. before(doc, value) when the tree is about to show another
    document; after(old, new) gives the value to put back, or None to leave the tree's own."""

    def __init__(self):
        self.by_doc = {}
        self.last = None

    def before(self, doc, value):
        if doc:
            self.by_doc[doc] = value
        self.last = doc

    def after(self, new):
        old, self.last = self.last, new
        if not new or new == old:
            return None                     # the same document rebuilt: fmtree's own restore stands
        return self.by_doc.get(new, 0)      # first time: the top, as a new window shows it

    def forget(self, doc):
        self.by_doc.pop(doc, None)


def _doc_name(tree):
    try:
        d = tree.fm.doc
        return d.Name if d is not None else None
    except Exception:
        return None


def hook_tree(tree):
    """Adds the per-document scroll to one FeatureTree (once)."""
    if getattr(tree, "_fw_scroll_memory", None) is not None:
        return False
    from PySide import QtCore
    memory = tree._fw_scroll_memory = ScrollMemory()
    memory.last = _doc_name(tree)

    def before(*_a):
        try:
            memory.before(_doc_name(tree), tree.verticalScrollBar().value())
        except Exception:
            pass

    def after(*_a):
        value = memory.after(_doc_name(tree))
        if value is None:
            return

        def put():
            try:
                bar = tree.verticalScrollBar()
                bar.setValue(min(value, bar.maximum()))
            except Exception:
                pass
        # after fmtree's own restore (a 0 ms timer queued by its slot, connected before this one)
        QtCore.QTimer.singleShot(0, put)
    tree.fm.modelAboutToBeReset.connect(before)
    tree.fm.rebuilt.connect(after)
    return True


def _init(self, *args, **kwargs):
    ORIGINAL["init"](self, *args, **kwargs)
    try:
        hook_tree(self)
    except Exception:
        pass


# --------------------------------------------------------------------------- one click in a tiled window's tree
def _still_press(self, event):
    try:
        from PySide import QtWidgets
        sub = self.window_sub()
        dock = self.parentWidget()
        while dock is not None and not isinstance(dock, QtWidgets.QDockWidget):
            dock = dock.parentWidget()
        if sub is not None and dock is not None:
            PENDING["click"] = (sub, self.mapTo(dock, event.pos()), event.modifiers(), time.time())
    except Exception:
        PENDING["click"] = None
    ORIGINAL["press"](self, event)


def _sync(*args):
    out = ORIGINAL["sync"](*args)
    click = PENDING["click"]
    if click is None:
        return out
    if time.time() - click[3] > CLICK_LIFE:
        PENDING["click"] = None
        return out
    try:
        from . import winpanes
        sh = winpanes._shell()
        dock = getattr(sh, "left_dock", None)
        if dock is None or not winpanes._same(dock.parentWidget(), winpanes._host_of(click[0])):
            return out              # not moved in yet (mouse still down): the next sync
        PENDING["click"] = None
        from PySide import QtCore
        QtCore.QTimer.singleShot(SETTLE_MS, lambda: replay(dock, click[1], click[2]))
    except Exception:
        PENDING["click"] = None
    return out


def replay(dock, point, modifiers):
    """Pick the FeatureManager row at point (pane coordinates) of the live pane. True when one was picked."""
    from PySide import QtCore, QtWidgets
    from . import fmtree
    where = dock.mapToGlobal(point)
    w = QtWidgets.QApplication.widgetAt(where)
    tree = None
    while w is not None:
        if isinstance(w, fmtree.FeatureTree):
            tree = w
            break
        w = w.parentWidget()
    if tree is None:
        return False
    index = tree.indexAt(tree.viewport().mapFromGlobal(where))
    if not index.isValid():
        return False
    sm = tree.selectionModel()
    flags = QtCore.QItemSelectionModel.Rows
    Qt = QtCore.Qt
    if modifiers & Qt.ControlModifier:
        sm.select(index, QtCore.QItemSelectionModel.Toggle | flags)
        sm.setCurrentIndex(index, QtCore.QItemSelectionModel.NoUpdate)
    elif modifiers & Qt.ShiftModifier and sm.currentIndex().isValid():
        sm.select(QtCore.QItemSelection(sm.currentIndex(), index), QtCore.QItemSelectionModel.Select | flags)
    else:
        sm.setCurrentIndex(index, QtCore.QItemSelectionModel.ClearAndSelect | flags)
    tree.setFocus()
    return True


def install():
    """Hook the trees and the tiled panes; True when on."""
    if not enabled():
        return False
    from . import fmtree
    cls = fmtree.FeatureTree
    if cls.__init__ is not _init:
        ORIGINAL.setdefault("init", cls.__init__)
        cls.__init__ = _init
    try:
        from PySide import QtWidgets
        app = QtWidgets.QApplication.instance()
        for top in (app.topLevelWidgets() if app is not None else []):
            for tree in top.findChildren(cls):
                hook_tree(tree)
    except Exception:
        pass
    try:
        from . import winpanes          # sidebyside-050; without it the scroll part still works
    except Exception:
        return True
    if winpanes._Still.mousePressEvent is not _still_press:
        ORIGINAL.setdefault("press", winpanes._Still.mousePressEvent)
        winpanes._Still.mousePressEvent = _still_press
    if winpanes.sync is not _sync:
        ORIGINAL.setdefault("sync", winpanes.sync)
        winpanes.sync = _sync
    return True
