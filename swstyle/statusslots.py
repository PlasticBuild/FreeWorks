# SPDX-License-Identifier: LGPL-2.1-or-later
"""Fixed slots for the right end of the status bar, as SOLIDWORKS keeps them.

SOLIDWORKS' status bar items (Editing Part, the unit system, Tags, the rebuild light, ? ...) each have one place
and stay there while you work. Ours were separate status bar widgets, and about ten modules each put "their"
item back in order by taking widgets off the bar and adding them again (Tags, Quick Tips, the Donate | Feedback
pill, the assembly line, a drawing's sheet scale, FreeCAD 26.3 re-adding its own items...). Every such pass
reshuffled the row for a moment, and a hidden rebuild light or a missing size grip (maximized window) shifted
everything left of it.

With the switch on (Mod/FreeWorks StatusSlotsSW, default True; read at start), those items live in ONE
container at the right end of the bar, in SOLIDWORKS' order (simplifiedui.ORDER + the sheet scale):
- adding one of them to the bar (addPermanentWidget / insertPermanentWidget, from any module) puts it in its
  slot instead; taking it off the bar leaves it where it is. Nothing else on the bar is affected.
- every item right of 'Editing Part' keeps its slot while hidden (rebuild light, no document) and never gets
  narrower than it has been, so nothing left of it moves.
- the row keeps the same distance from the window's right edge with or without the size grip.
- the container goes back to the right end when FreeCAD puts one of its own items after it.
Switch off: nothing here runs; the old per-module ordering is unchanged."""

_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


import FreeCAD as App
from PySide import QtCore, QtWidgets

PARAM = "User parameter:BaseApp/Preferences/Mod/FreeWorks"
KEY = "StatusSlotsSW"
NAME = "SWStatusSlots"
# items whose show/hide or width must not move the ones left of them: they keep their slot
# (a drawing's sheet scale is left out: it only exists in drawings, and a kept slot would leave a gap in parts)
KEEP = ("FWMouseNavigation", "SWUnits", "SWStatusTags", "SWRebuildIndicator",
        "SWFeedbackPill", "SWQuickTipsButton")
_state = {"bar": None, "box": None, "lay": None, "orig": {}, "filter": None, "queued": False}


def enabled():
    try:
        return App.ParamGet(PARAM).GetBool(KEY, True)
    except Exception:
        return True


def order():
    """SOLIDWORKS' order of the row (simplifiedui.ORDER + the assembly line + the sheet scale), cached until
    simplifiedui.ORDER changes (asmui adds the assembly line to it). Review N3: no import per event."""
    mod = _state.get("su")
    if mod is None:
        try:
            from . import simplifiedui as mod
        except Exception:
            mod = False
        _state["su"] = mod
    src = tuple(mod.ORDER) if mod else ()
    if _state.get("order_src") == src and _state.get("order"):
        return _state["order"]
    names = list(src) or ["FW_AssemblyStatus", "SWStatusInfo", "SWSimplifiedInterface", "FWMouseNavigation", "SWUnits",
                          "SWStatusTags", "SWRebuildIndicator", "SWFeedbackPill", "SWQuickTipsButton"]
    if "FW_AssemblyStatus" not in names:            # asmui adds it to simplifiedui.ORDER when an assembly opens
        names.insert(names.index("SWStatusInfo") if "SWStatusInfo" in names else 0, "FW_AssemblyStatus")
    if "SWSheetScaleStatus" not in names:           # a drawing's sheet scale goes just left of the units
        names.insert(names.index("SWUnits") if "SWUnits" in names else len(names), "SWSheetScaleStatus")
    _state["order_src"], _state["order"], _state["order_set"] = src, names, frozenset(names)
    return names


def active():
    box = _state.get("box")
    return box is not None and _alive(box)


def layout():
    return _state.get("lay") if active() else None


def _alive(w):
    try:
        import shiboken6
        return shiboken6.isValid(w)
    except Exception:
        return True


def _managed(w):
    try:
        order()
        return w is not None and w.objectName() in _state["order_set"]
    except RuntimeError:
        return False


def _row_widgets():
    """Our row's widgets in its layout's order. r4: no lay.itemAt(): every itemAt() makes a Python wrapper
    for a Qt layout item, and when Qt later deletes that item (26.3: the bar is rebuilt while a sketch tool
    shows its InputHintWidget) PySide releases the stale wrapper inside ~QBoxLayout and crashes. The
    widgets are found as children and placed by lay.indexOf(widget), which hands back only an int."""
    lay, box = _state["lay"], _state["box"]
    found = []
    for w in box.findChildren(QtWidgets.QWidget, options=QtCore.Qt.FindDirectChildrenOnly):
        i = lay.indexOf(w)
        if i >= 0:
            found.append((i, w))
    return [w for _i, w in sorted(found, key=lambda t: t[0])]


def _slot_index(w):
    names = order()
    mine = names.index(w.objectName())
    lay = _state["lay"]
    for other in _row_widgets():
        if other is not w and other.objectName() in names and names.index(other.objectName()) > mine:
            return lay.indexOf(other)
    return lay.count()


def put(w):
    """w into its slot (moved there if it is elsewhere in the row)."""
    lay = _state["lay"]
    if lay.indexOf(w) >= 0:
        lay.removeWidget(w)
    lay.insertWidget(_slot_index(w), w)
    if _state.get("filter") is not None:
        w.installEventFilter(_state["filter"])     # its show/hide and width changes
    _keep(w)


def _keep(w):
    if w.objectName() not in KEEP:
        return
    try:
        pol = w.sizePolicy()
        keep = True
        if w.objectName() == "SWFeedbackPill":
            from . import feedbackpill        # the user turned the pill off: its slot goes too
            keep = feedbackpill.enabled() and not feedbackpill._state.get("session_hidden")
        if pol.retainSizeWhenHidden() != keep:
            pol.setRetainSizeWhenHidden(keep)
            w.setSizePolicy(pol)
        if keep and w.isVisible():
            hint = w.sizeHint().width()
            if hint > w.minimumWidth():
                w.setMinimumWidth(hint)       # never narrower than it has been: nothing left of it moves
    except Exception as _fw_err:
        _fw_log("statusslots.py:keep", _fw_err)


# ------------------------------------------------------------------ the bar's own calls, for our items
def _add(w, stretch=0):
    if active() and _managed(w):
        put(w)
        return None
    out = _state["orig"]["addPermanentWidget"](w, stretch)
    if active():
        _later()        # r3: another add-on's item now sits after the row (Qt appends): put the row back last
    return out


def _insert(index, w, stretch=0):
    if active() and _managed(w):
        put(w)
        return _state["lay"].indexOf(w)
    out = _state["orig"]["insertPermanentWidget"](index, w, stretch)
    if active():
        _later()
    return out


def _remove(w):
    if active() and _managed(w) and _state["lay"].indexOf(w) >= 0:
        return None         # stays in its slot; callers put it back and set its visibility themselves
    return _state["orig"]["removeWidget"](w)


def _layout_widgets():
    """The bar's widgets in its layout's order (the layouts nested in it walked in place)."""
    # r4: no walk of the bar's own layouts with itemAt() (see _row_widgets): the bar's direct child widgets,
    # left to right by where they sit now; a re-added item moves, a hidden one is flagged by _bar_shape
    bar = _state["bar"]
    kids = [w for w in bar.findChildren(QtWidgets.QWidget, options=QtCore.Qt.FindDirectChildrenOnly)
            if not isinstance(w, QtWidgets.QSizeGrip)]
    return sorted(kids, key=lambda w: (w.isHidden(), w.x()))


def _bar_shape():
    """What the bar holds, in its layout's order, and whether each item is hidden: cheap (about 15 items).
    Review N1: a status message makes the bar ask for a layout on most mouse moves; nothing to tidy then.
    r3: a walk that fails (a stale layout wrapper on 26.3) gives a value equal to nothing, so a tidy follows."""
    try:
        return tuple((id(w), w.isHidden()) for w in _layout_widgets())
    except Exception:
        return object()


class _Watch(QtCore.QObject):
    def eventFilter(self, obj, event):
        try:
            t = event.type()
            if t == QtCore.QEvent.LayoutRequest:
                if obj is _state["bar"]:
                    shape = _bar_shape()
                    if shape != _state.get("shape"):
                        _state["shape"] = shape
                        _later()
                elif _managed(obj):
                    _keep(obj)
            elif t in (QtCore.QEvent.ChildAdded, QtCore.QEvent.ChildRemoved):
                if obj is _state["bar"]:
                    _later()
            elif t == QtCore.QEvent.Resize:
                if obj is _state["bar"]:
                    _edge()
            elif t in (QtCore.QEvent.Show, QtCore.QEvent.Hide):
                if isinstance(obj, QtWidgets.QSizeGrip):
                    _edge()
                elif _managed(obj):
                    _keep(obj)
                    _later()
            elif t == QtCore.QEvent.WindowStateChange:
                _later()
        except Exception as _fw_err:
            _fw_log("statusslots.py:watch", _fw_err)
        return False


def _later():
    if not _state["queued"]:
        _state["queued"] = True
        QtCore.QTimer.singleShot(0, tidy)


def tidy():
    """Our items in their slots, the row at the right end, the grip's room kept."""
    _state["queued"] = False
    if not active():
        return
    _state["tidies"] = _state.get("tidies", 0) + 1
    bar, box, lay = _state["bar"], _state["box"], _state["lay"]
    try:
        for w in bar.findChildren(QtWidgets.QWidget, options=QtCore.Qt.FindDirectChildrenOnly):
            if w is not box and _managed(w):
                shown = not w.isHidden()
                _state["orig"]["removeWidget"](w)
                put(w)
                w.setVisible(shown)
        for w in _row_widgets():                # wrong order (an item renamed or ORDER changed)
            i = lay.indexOf(w)
            if _managed(w) and _slot_index(w) not in (i, i + 1):
                put(w)
        for w in _row_widgets():
            _keep(w)
        try:
            _edge()
        except Exception as _fw_err:         # r3: never let the grip room stop the row going back to the right end
            _fw_log("statusslots.py:edge", _fw_err)
        # FreeCAD 26.3 puts its items back in after ours: the row goes back to the right end
        if bar.isVisible() and box.isVisible():
            # r3: by the layout's order, not by x: an item re-added (remove + add) a moment ago still has its old
            # x until the bar lays out again, and the bar's shape is then already remembered (oa2 flake, 26.3)
            try:
                blay = bar.layout()               # stack-side fix (review F1): same guard as _bar_spacing,
                if isinstance(blay, QtWidgets.QLayout):   # 26.3 can hand back a stale wrapper of another type
                    blay.activate()               # current x for an item re-added a moment ago
            except Exception:
                pass
            def other(w):
                return w is not box and not w.isHidden() and not isinstance(w, QtWidgets.QSizeGrip)
            after = [w for w in bar.findChildren(QtWidgets.QWidget, options=QtCore.Qt.FindDirectChildrenOnly)
                     if other(w) and w.x() > box.x()]
            try:
                order = _layout_widgets()
                if box in order:
                    after += [w for w in order[order.index(box) + 1:] if other(w) and w not in after]
            except Exception:
                pass
            if after:
                _state["orig"]["removeWidget"](box)
                _state["orig"]["addPermanentWidget"](box, 0)
                box.show()
        _state["shape"] = _bar_shape()
    except Exception as _fw_err:
        _fw_log("statusslots.py:tidy", _fw_err)


def _bar_spacing(bar):
    """The bar layout's spacing. r3: on 26.3 bar.layout() can hand back a stale wrapper of another type
    (QSpacerItem, QWidgetItem: QStatusBar rebuilds its inner layouts on every add/remove), whose .spacing()
    raised inside tidy and skipped moving the row back to the right end (oa2 flake). Last good value kept."""
    try:
        lay = bar.layout()
        if isinstance(lay, QtWidgets.QLayout):
            _state["spacing"] = max(0, lay.spacing())
    except Exception:
        pass
    return _state.get("spacing", 6)


def _edge():
    """The size grip goes when the window is maximized: the row keeps its distance from the right edge.
    Run straight from the grip's Show/Hide and the bar's Resize, before anything is painted."""
    bar, box = _state["bar"], _state["box"]
    grip = next((g for g in bar.findChildren(QtWidgets.QSizeGrip) if g.parentWidget() is bar), None)
    if grip is not None and grip not in _state.setdefault("grips", []):
        _state["grips"].append(grip)
        grip.installEventFilter(_state["filter"])
    if grip is not None and not grip.isHidden():
        spacing = _bar_spacing(bar)
        _state["edge"] = max(grip.width(), grip.sizeHint().width()) + max(0, spacing)
    want = _state.get("edge", 0) if grip is None or grip.isHidden() else 0
    if box.contentsMargins().right() != want:
        box.setContentsMargins(0, 0, want, 0)
        box.layout().activate()


def install(bar):
    """Called once the status bar's items exist (shell). Returns the container, or None (switch off)."""
    if not enabled() or bar is None:
        return None
    if active():
        return _state["box"]
    try:
        _state["bar"] = bar         # one wrapper for the bar for the whole session: every caller gets our calls
        box = QtWidgets.QWidget(bar)
        box.setObjectName(NAME)
        lay = QtWidgets.QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(_bar_spacing(bar))
        lay.addStretch(1)       # room the row has for a moment (an item just hidden) goes left, never into an item
        # review N2: the row is exactly as wide as its items (its stretch only takes up room for a moment), so an
        # add-on's item left of the row does not move with it
        box.setSizePolicy(QtWidgets.QSizePolicy.Fixed, QtWidgets.QSizePolicy.Preferred)
        _state["box"], _state["lay"] = box, lay
        for n in ("addPermanentWidget", "insertPermanentWidget", "removeWidget"):
            _state["orig"][n] = getattr(bar, n)
        bar.addPermanentWidget = _add
        bar.insertPermanentWidget = _insert
        bar.removeWidget = _remove
        _state["orig"]["addPermanentWidget"](box, 0)
        box.show()
        watch = _state["filter"] = _Watch(box)
        bar.installEventFilter(watch)
        try:
            bar.window().installEventFilter(watch)
        except Exception:
            pass
        tidy()                      # the items already on the bar move into their slots
        return box
    except Exception as _fw_err:
        _fw_log("statusslots.py:install", _fw_err)
        return None
