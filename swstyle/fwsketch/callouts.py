# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Sketch Relations Callouts (help: c_Sketch_Relations_Callouts), option RelationCallouts, off by default.

In an open sketch, double-clicking a sketch entity shows a callout for each of its relations: the relation's name
and the names of the entities it relates (Vertical0: Line1), coloured by the entity's status (blue for under
and fully defined, yellow over defined, red not solved). Clicking a callout selects it, Delete deletes its
relation, double-clicking it opens Display/Delete Relations, and clicking elsewhere or Escape clears them.

The callouts are painted by a see-through Qt widget over the 3D view (no Coin node is added), like the point
glyphs (pointglyphs.py); an event filter on the viewport does the double-click, click and key handling, and is
installed by pointglyphs.update() with every sketch redraw. With the option off nothing is installed or changed.
"""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

from .. import viewpixel
import FreeCAD as App
import FreeCADGui as Gui

try:
    from PySide import QtCore, QtGui, QtWidgets
except ImportError:  # pragma: no cover
    from PySide6 import QtCore, QtGui, QtWidgets

PARAMS = "User parameter:BaseApp/Preferences/Mod/FreeWorks/SketchTools"
OFFSET = (14, -14)          # logical pixels from the entity's middle to the first callout's corner
GAP = 2
BLUE, YELLOW, RED, BROWN = (70, 120, 230), (230, 190, 0), (210, 40, 40), (150, 100, 50)


def enabled():
    try:
        return App.ParamGet(PARAMS).GetBool("RelationCallouts", False)
    except Exception:
        return False


# --------------------------------------------------------------------------- what to show
def _middle(sketch, key):
    """The sketch point (App.Vector) a key's callout hangs by: a point itself, a curve's middle."""
    try:
        g = key[1]
        if key[0] == "e":
            if g < 0:
                return None
            geo = sketch.Geometry[g]
            t = 0.5 * (geo.FirstParameter + geo.LastParameter)
            return geo.value(t)
        return sketch.getPoint(g, int(key[2]))
    except Exception as _fw_err:
        _fw_log("fwsketch/callouts.py:middle", _fw_err)
        return None


def _colour(state):
    if state in ("Not Solved",):
        return RED
    if state in ("Over Defined", "Invalid"):
        return YELLOW
    return BLUE


def _entry(sketch, indices, name, colour):
    """One callout {indices, name, text, at (sketch point), colour} for a listed relation, or None."""
    from .. import relationspm
    try:
        keys = relationspm.constraint_keys(sketch, sketch.Constraints[indices[0]]) or []
        names = relationspm.entity_names(sketch, keys) if keys else []
    except Exception as _fw_err:
        _fw_log("fwsketch/callouts.py:names", _fw_err)
        return None
    spots = [v for v in (_middle(sketch, k) for k in keys) if v is not None]
    if not spots:
        return None
    at = App.Vector(sum(v.x for v in spots) / len(spots), sum(v.y for v in spots) / len(spots),
                    sum(v.z for v in spots) / len(spots))
    text = "%s: %s" % (name, ", ".join(names)) if names else name
    return {"indices": tuple(indices), "name": name, "text": text, "at": at, "colour": colour}


def _status_colour(sketch, indices):
    """The colour of one relation's own status (Display/Delete Relations' Information)."""
    from .. import relationspm
    try:
        status = relationspm.relation_status(sketch, list(indices))
    except Exception:
        status = ""
    return {"Not Solved": RED, "Over Defining": YELLOW, "Dangling": BROWN}.get(status, BLUE)


def compute(sketch, items):
    """The callouts of the relations of the picked items (relationspm.Item), coloured by the items' status."""
    from .. import relationspm
    colour = _colour(relationspm.defined_state(sketch, items))
    out = []
    for indices, name in relationspm.existing_relations(sketch, list(items), any_of=True):
        e = _entry(sketch, indices, name, colour)
        if e is not None:
            out.append(e)
    return out


def compute_all(sketch, only=None):
    """The callouts of every relation of the sketch (View > Sketch Relations), each by its own status;
    only: just the relation with these constraint indices (a row picked under Existing Relations)."""
    from .. import relationspm
    out = []
    for indices, name in relationspm.existing_relations(sketch, [], everything=True, dimensions=True):
        if only is not None and not set(only) <= set(indices):
            continue
        e = _entry(sketch, indices, name, _status_colour(sketch, indices))
        if e is not None:
            out.append(e)
    return out

# --------------------------------------------------------------------------- the overlay
class Overlay(QtWidgets.QWidget):
    """The callouts over one view's viewport; repositioned on each repaint of the view."""

    def __init__(self, viewport, view):
        super().__init__(viewport)
        self.setObjectName("FwRelationCallouts")
        self.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(QtCore.Qt.WA_TranslucentBackground, True)
        self.setAttribute(QtCore.Qt.WA_NoSystemBackground, True)
        self.setFocusPolicy(QtCore.Qt.NoFocus)
        self.viewport, self.view = viewport, view
        self.callouts = []         # compute() entries to draw
        self.placed = []           # [(QRectF, callout)] of the last paint: the hit areas, and for tests
        self.selected = None       # indices of the selected callout
        self.sketch_name = None    # (document, sketch) the callouts belong to
        self._pending = False
        self.resize(viewport.size())
        viewport.installEventFilter(self)

    def eventFilter(self, obj, event):
        t = event.type()
        if t == QtCore.QEvent.Resize:
            self.resize(self.viewport.size())
        if t in (QtCore.QEvent.Paint, QtCore.QEvent.UpdateRequest, QtCore.QEvent.Resize) and self.callouts \
                and not self._pending:
            self._pending = True
            QtCore.QTimer.singleShot(0, self._again)
        return False

    def _again(self):
        self._pending = False
        try:
            self.update()
        except RuntimeError:
            pass

    def set_callouts(self, callouts, sketch=None):
        self.callouts = list(callouts)
        self.sketch_name = (sketch.Document.Name, sketch.Name) if sketch is not None else None
        if self.selected not in [c["indices"] for c in self.callouts]:
            self.selected = None
        self.setVisible(bool(self.callouts))
        if self.callouts:
            self.raise_()
        self.placed = [] if not self.callouts else self.placed
        self.update()

    def _screen(self, v):
        x, y = viewpixel.on_screen(self.view, v)[:2]
        ratio = self.viewport.devicePixelRatioF() if hasattr(self.viewport, "devicePixelRatioF") else 1.0
        return QtCore.QPointF(x / ratio, (self.viewport.height() * ratio - y) / ratio)

    def layout_rects(self, font=None):
        """[(QRectF, callout)]: each callout beside its entity's middle, moved down off any placed one."""
        sketch = _sketch_named(self.sketch_name)
        font = font or self.font()
        fm = QtGui.QFontMetricsF(font)
        placement = sketch.getGlobalPlacement() if sketch is not None else None
        out = []
        for c in self.callouts:
            try:
                v = placement.multVec(c["at"]) if placement is not None else c["at"]
                at = self._screen(v)
            except Exception:
                continue
            w, h = fm.horizontalAdvance(c["text"]) + 10, fm.height() + 4
            r = QtCore.QRectF(at.x() + OFFSET[0], at.y() + OFFSET[1] - h, w, h)
            for _ in range(40):
                hit = next((o for o, _c in out if o.intersects(r)), None)
                if hit is None:
                    break
                r.moveTop(hit.bottom() + GAP)
            out.append((r, c))
        return out

    def paintEvent(self, _event):
        self.placed = []
        if not self.callouts:
            return
        try:
            gdoc = Gui.ActiveDocument
            if gdoc is None or gdoc.getInEdit() is None:
                self.callouts = []
                self.hide()
                return
        except Exception as _fw_err:
            _fw_log("fwsketch/callouts.py:edit", _fw_err)
        p = QtGui.QPainter(self)
        try:
            p.setRenderHint(QtGui.QPainter.Antialiasing, True)
            self.placed = self.layout_rects(p.font())
            for r, c in self.placed:
                col = QtGui.QColor(*c["colour"])
                chosen = c["indices"] == self.selected
                p.setPen(QtGui.QPen(col, 2.0 if chosen else 1.0))
                p.setBrush(QtGui.QColor(255, 255, 225) if not chosen else QtGui.QColor(255, 244, 170))
                p.drawRoundedRect(r, 3, 3)
                p.setPen(col.darker(150))
                p.drawText(r, QtCore.Qt.AlignCenter, c["text"])
        finally:
            p.end()

    def callout_at(self, pos):
        for r, c in self.placed:
            if r.contains(QtCore.QPointF(pos)):
                return c
        return None


class Filter(QtCore.QObject):
    """Double-click, click and key handling on the viewport."""

    def __init__(self, overlay):
        super().__init__(overlay)
        self.overlay = overlay
        self._eat_release = False

    def eventFilter(self, obj, event):
        o = self.overlay
        try:
            if not enabled():
                return False
            t = event.type()
            if t in (QtCore.QEvent.MouseButtonDblClick, QtCore.QEvent.MouseButtonPress) \
                    and obj is o.viewport and event.button() == QtCore.Qt.LeftButton:
                c = o.callout_at(event.pos()) if o.callouts else None
                if c is not None:
                    if t == QtCore.QEvent.MouseButtonDblClick:
                        QtCore.QTimer.singleShot(0, lambda: open_display_delete(c))
                    else:
                        o.selected = c["indices"]
                        o.update()
                    self._eat_release = True
                    return True
                if t == QtCore.QEvent.MouseButtonDblClick:
                    QtCore.QTimer.singleShot(0, show_for_selection)
                elif o.callouts:
                    clear()
            elif t == QtCore.QEvent.MouseButtonRelease and self._eat_release and obj is o.viewport:
                self._eat_release = False
                return True
            elif t in (QtCore.QEvent.KeyPress, QtCore.QEvent.ShortcutOverride) and o.callouts:
                if t == QtCore.QEvent.ShortcutOverride:      # keep FreeCAD's own Delete / Esc shortcuts off while callouts are up
                    if event.key() in (QtCore.Qt.Key_Escape, QtCore.Qt.Key_Delete, QtCore.Qt.Key_Backspace):
                        event.accept()
                    return False
                if event.key() == QtCore.Qt.Key_Escape:
                    clear()
                    return True
                if event.key() in (QtCore.Qt.Key_Delete, QtCore.Qt.Key_Backspace) and o.selected is not None:
                    delete_selected()
                    return True
        except Exception as _fw_err:
            _fw_log("fwsketch/callouts.py:filter", _fw_err)
        return False


# --------------------------------------------------------------------------- the actions
_state = {"overlay": None, "filter": None}


def _sketch_named(ident):
    try:
        return App.getDocument(ident[0]).getObject(ident[1]) if ident else None
    except Exception:
        return None


def _sketch_in_edit():
    from .. import contextbar
    return contextbar.sketch_in_edit()


def overlay():
    return _state.get("overlay")


def attach(view, sketch=None):
    """Installs the overlay and the event filter on this view (once); removes them when the option is off.
    Called with every sketch redraw (pointglyphs.update); an open set of callouts is refreshed."""
    o = _state.get("overlay")
    if not enabled():
        if o is not None:
            detach()
        return None
    try:
        viewport = view.graphicsView().viewport()
    except Exception:
        return None
    try:
        if o is not None and o.viewport is viewport and o.isVisible() is not None:
            _sync(sketch)
            return o
    except RuntimeError:
        o = None
    detach()
    o = Overlay(viewport, view)
    f = Filter(o)
    viewport.installEventFilter(f)
    try:                    # key presses go to the view itself, not its viewport
        view.graphicsView().installEventFilter(f)
    except Exception as _fw_err:
        _fw_log("fwsketch/callouts.py:keys", _fw_err)
    _state["overlay"], _state["filter"] = o, f
    timer = QtCore.QTimer(o)           # the entity PM's list appears after the redraw: look for it now and then
    timer.setInterval(700)
    timer.timeout.connect(_connect_lists)
    timer.start()
    _sync(sketch)
    return o


def detach():
    o, f = _state.get("overlay"), _state.get("filter")
    _state["overlay"] = _state["filter"] = None
    try:
        if o is not None:
            if f is not None:
                o.viewport.removeEventFilter(f)
                try:
                    o.view.graphicsView().removeEventFilter(f)
                except Exception:
                    pass
            o.viewport.removeEventFilter(o)
    except (RuntimeError, AttributeError):
        pass
    for obj in (f, o):
        try:
            if obj is not None:
                obj.deleteLater()
        except RuntimeError:
            pass


def show_for_items(sketch, items):
    o = _state.get("overlay")
    if o is None:
        return []
    callouts = compute(sketch, items)
    o.set_callouts(callouts, sketch)
    _state["mode"] = ("items", list(items))
    return callouts


def show_for_selection():
    """The double-click: callouts for every relation of the picked entities of the sketch in edit."""
    sketch = _sketch_in_edit()
    if sketch is None or _state.get("overlay") is None:
        return []
    from .. import relationspm
    items = relationspm.items_of(sketch, relationspm.picked_subs(sketch))
    if not items:
        clear()
        return []
    return show_for_items(sketch, items)


def show_row(sketch, indices):
    """A relation picked under Existing Relations (or in Display/Delete Relations): its callout, selected."""
    o = _state.get("overlay")
    if o is None or sketch is None:
        return []
    callouts = compute_all(sketch, only=indices)
    o.set_callouts(callouts, sketch)
    _state["mode"] = ("row", tuple(indices))
    if callouts:
        o.selected = callouts[0]["indices"]
        o.update()
    return callouts


def all_wanted():
    """Option RelationCalloutsAll (off by default) with View > Hide/Show > Sketch Relations on: every callout."""
    try:
        if not App.ParamGet(PARAMS).GetBool("RelationCalloutsAll", False):
            return False
        from .. import sketchview
        return bool(sketchview.shown("Relations"))
    except Exception:
        return False


def _sync(sketch):
    """With every redraw: all callouts when wanted, else refresh the open ones; and watch the relation lists."""
    o = _state.get("overlay")
    if o is None:
        return
    mode = _state.get("mode")
    if all_wanted() and sketch is not None:
        o.set_callouts(compute_all(sketch), sketch)
        _state["mode"] = ("all",)
    elif mode is not None and mode[0] == "all":
        _state["mode"] = None
        o.set_callouts([], None)
    elif o.callouts:
        refresh()
    _connect_lists()


def _connect_lists():
    """Raise the callout of a relation picked in an Existing Relations list (relationspm's SWExistingRelations)."""
    try:
        for lw in Gui.getMainWindow().findChildren(QtWidgets.QListWidget, "SWExistingRelations"):
            if lw.property("fwCallouts"):
                continue
            lw.setProperty("fwCallouts", True)
            lw.currentRowChanged.connect(lambda _row, lw=lw: _row_changed(lw))
    except Exception as _fw_err:
        _fw_log("fwsketch/callouts.py:lists", _fw_err)


def _row_changed(lw):
    if not enabled() or _state.get("overlay") is None:
        return
    try:
        entry = lw.currentItem()
        sketch = _sketch_in_edit()
        if entry is None or sketch is None:
            mode = _state.get("mode")
            if mode is not None and mode[0] == "row":
                clear()
            return
        indices = entry.data(QtCore.Qt.UserRole)
        if indices:
            show_row(sketch, indices)
    except Exception as _fw_err:
        _fw_log("fwsketch/callouts.py:row", _fw_err)


def refresh():
    """After the sketch changed: the same callouts again (gone ones drop out)."""
    o = _state.get("overlay")
    sketch = _sketch_named(o.sketch_name) if o is not None else None
    mode = _state.get("mode")
    if o is None or sketch is None or not mode:
        return
    try:
        if mode[0] == "items":
            o.set_callouts(compute(sketch, mode[1]), sketch)
        elif mode[0] == "row":
            o.set_callouts(compute_all(sketch, only=mode[1]), sketch)
        elif mode[0] == "all":
            o.set_callouts(compute_all(sketch), sketch)
    except Exception as _fw_err:
        _fw_log("fwsketch/callouts.py:refresh", _fw_err)
        o.set_callouts([], None)


def clear():
    o = _state.get("overlay")
    if _state.get("mode") is not None and _state["mode"][0] == "all":
        return                      # every callout stays while View > Sketch Relations asks for them
    _state["mode"] = None
    if o is not None:
        o.selected = None
        o.set_callouts([], None)

def delete_selected():
    """Delete on a selected callout: its relation is deleted (the entity stays)."""
    o = _state.get("overlay")
    sketch = _sketch_named(o.sketch_name) if o is not None else None
    if o is None or sketch is None or o.selected is None:
        return False
    from .. import relationspm
    relationspm.delete_relations(sketch, o.selected)
    o.selected = None
    refresh()
    return True


def open_display_delete(callout=None):
    """Double-clicking a callout: Display/Delete Relations, on the picked entities."""
    try:
        from .. import shell as shell_module
        owner = getattr(shell_module.shell(), "relations_pm", None)
        if owner is not None:
            return bool(owner.display_delete())
    except Exception as _fw_err:
        _fw_log("fwsketch/callouts.py:open dd", _fw_err)
    return False
