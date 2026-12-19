"""Smart Dimension drags, SolidWorks' way (relations package 36, study 09), for fwsketch's tool.

- With nothing picked yet, a press on an existing dimension (or relation glyph) and a drag moves
  it, and the tool stays on. FreeCAD's own sketch view drags constraints when no C++ tool runs, so
  the press, the moves and the release go to FreeCAD untouched: one "Drag Constraint" step.
- A press on sketch geometry dragged to empty space makes no dimension: the tooltip "A dimension
  could not be created from the selected items." by the pointer, and the tool and its picks stay.

dimension.DimensionTool._filter calls filter(tool, obj, event) first; None means "carry on as
before", True/False is the filter's answer.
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

import FreeCADGui as Gui

try:
    from PySide import QtCore, QtWidgets
except ImportError:  # pragma: no cover
    from PySide6 import QtCore, QtWidgets

NO_DIMENSION = "A dimension could not be created from the selected items."
DRAG_STEP = "Drag Constraint"


def _active_id():
    import FreeCAD
    active = FreeCAD.getActiveTransaction()
    return active[1] if active else None


def _drop_step(doc, owner):
    """abortTransaction leaves a step that recorded nothing armed in FreeCAD: the next change
    (anywhere) opens it under this tool's name and wipes Redo. Close it at application level too."""
    if owner is None or _active_id() != owner:
        return
    doc.abortTransaction()
    try:
        import FreeCAD
        if _active_id() == owner:
            FreeCAD.closeActiveTransaction(True, owner)
    except Exception as _fw_err:
        _fw_log("%s:drop step" % __name__, _fw_err)


def _pre(sketch):
    """FreeCAD's preselection in the sketch: ("constraint", index), ("geometry", sub) or None."""
    from .toolbase import preselected_subs
    subs = preselected_subs(sketch)
    sub = subs[0] if subs else ""
    if sub.startswith("Constraint"):
        try:
            return ("constraint", int(sub[len("Constraint"):]) - 1)
        except ValueError:
            return None
    if sub.startswith(("Edge", "Vertex", "RootPoint", "H_Axis", "V_Axis", "ExternalEdge")):
        return ("geometry", sub)
    return None


def _pick_identity(sketch, pick):
    # Edge and vertex numbers can be reused after a deletion or undo.
    if pick.geo >= 0:
        if pick.geo >= sketch.GeometryCount:
            return None
        if pick.name.startswith("Vertex"):
            vertex = sketch.getGeoVertexIndex(int(pick.name[6:]) - 1)
            if tuple(vertex) != (pick.geo, pick.pos):
                return None
        return sketch.getGeometryId(pick.geo)
    if pick.geo <= -3:
        return tuple((obj.Name, tuple(names)) for obj, names in sketch.ExternalGeometry)
    return pick.geo  # axes and origin


def _sketch_under(sketch):
    """True when Coin finds the sketch under the pointer. FreeCAD's preselection is no help at
    release: the tool keeps the drag's moves from FreeCAD, so it still names the pressed item."""
    try:
        view = Gui.ActiveDocument.ActiveView
        hits = view.getObjectsInfo(view.getCursorPos()) or []
    except Exception:
        return _pre(sketch) is not None
    return any(h.get("Object") == sketch.Name for h in hits)


def _global(event):
    try:
        return event.globalPosition().toPoint()
    except AttributeError:
        return event.globalPos()


def _past_drag_threshold(start, event):
    return (_global(event) - start).manhattanLength() >= QtWidgets.QApplication.startDragDistance()


class _State:
    def __init__(self):
        self.native = False      # FreeCAD has the press: a constraint drag
        self.native_start = None
        self.press = None        # (global point, preselection) of a press on geometry
        self.dragged = False
        self.tips = []           # tooltips shown, for tests
        self.owner = None
        self.label = None        # (index, LabelDistance, LabelPosition) at the press
        self.ending = False      # the release went to FreeCAD; the step closes in a moment
        self.swallow = False     # the release kept from the tool (it comes twice)
        self.clicked = []        # dimensions clicked (no drag): their Modify box, for tests


def state(tool):
    s = getattr(tool, "_fw_dimdrag", None)
    if s is None:
        s = tool._fw_dimdrag = _State()
    return s


def _pick_under(tool, points_only):
    """Points under labels, or points and edges under relation symbols."""
    try:
        from . import dimension as D
        p, px = tool.pointer()
        if p is None or not px:
            return False
        return D.element_under(tool.sketch, p, px * 6.0, points_only=points_only) is not None
    except Exception:
        return False


def _past_label(tool, sub):
    """A curve or a part edge under a dimension's lines (not its text) that the dimension does
    not use: the press is Smart Dimension's pick, as the hover shows."""
    try:
        p, px = tool.pointer()
        if p is None or not px:
            return False
        return tool.label_yields(sub, p, px, tool.view.getCursorPos())
    except Exception as _fw_err:
        _fw_log("fwsketch/dimdrag.py:past-label", _fw_err)
        return False


def filter(tool, obj, event):
    if obj is not tool.viewport and obj is not getattr(tool, "quarter", None):
        return None
    t = event.type()
    s = state(tool)
    # the tool filters the view and its viewport, so each event can come twice
    if t == QtCore.QEvent.MouseButtonPress and event.button() == QtCore.Qt.LeftButton:
        if s.native:
            return False
        s.gesture = object()
        pre = _pre(tool.sketch)
        label = None
        if (tool.empty() and pre is not None and pre[0] == "constraint"
                and 0 <= pre[1] < tool.sketch.ConstraintCount):
            from . import dimension as D
            candidate = tool.sketch.Constraints[pre[1]]
            # Leave clicks over geometry to Smart Dimension, while a
            # symbol away from its geometry can still be dragged.
            if not _pick_under(tool, candidate.Type in D.DIMENSIONAL) \
                    and not _past_label(tool, "Constraint%d" % (pre[1] + 1)):
                label = candidate
        if label is not None:
            s.native = True
            s.native_start = _global(event)
            s.dragged = False
            from . import trace
            trace.note("dimdrag native press %d" % pre[1])
            c = label
            s.label = (pre[1], c.LabelDistance, c.LabelPosition)
            # stock FreeCAD drags the label without an undo step: SolidWorks' move is one
            tool.sketch.Document.openTransaction(DRAG_STEP)
            s.owner = _active_id()
            return False                       # FreeCAD drags the dimension
        s.press = (_global(event), pre) if pre is not None and pre[0] == "geometry" else None
        s.drag_pick = None
        if s.press is not None and tool.empty() and not tool.indexes:
            # dragdim-1127: what a click-drag starts from (the pressed element and where), see _drag_place
            try:
                from . import dimension as D
                start = tool.event_pixel(s.press[0])
                pick = D.preselected(tool.sketch)
                if pick is not None:
                    identity = _pick_identity(tool.sketch, pick)
                    if identity is not None:
                        s.drag_pick = (pick, tool.plane_point(*start), identity, _active_id(), s.gesture)
            except Exception as _fw_err:
                _fw_log("fwsketch/dimdrag.py:drag-pick", _fw_err)
        s.dragged = False
        return None
    if t == QtCore.QEvent.MouseMove:
        if s.native:
            if not s.dragged:
                s.dragged = _past_drag_threshold(s.native_start, event)
            return False
        if s.press is not None and not s.dragged:
            s.dragged = _past_drag_threshold(s.press[0], event)
        return None
    if t == QtCore.QEvent.MouseButtonRelease and event.button() == QtCore.Qt.LeftButton:
        if s.native:
            if not s.ending:
                s.dragged = s.dragged or _past_drag_threshold(s.native_start, event)
                s.ending = True
                QtCore.QTimer.singleShot(0, lambda: _after_native(tool))
            return False
        if s.swallow:
            return True
        press, s.press = s.press, None
        drag_pick, s.drag_pick = getattr(s, "drag_pick", None), None
        # Qt can deliver the release without an intervening mouse move.
        if press is not None and drag_pick is not None and not s.dragged:
            s.dragged = _past_drag_threshold(press[0], event)
        if press is not None and s.dragged and drag_pick is not None and drag_pick[0] is not None \
                and drag_pick[1] is not None:
            # dragdim-1127 (GitHub #2): SolidWorks' click-drag: press on a line (or point, circle...), drag, release:
            # the dimension of what was pressed is placed where the button comes up, then the Modify box. Before,
            # the drag made no dimension, so the dimension seemed to vanish until the line was clicked again.
            s.dragged = False
            s.swallow = True
            QtCore.QTimer.singleShot(0, lambda: setattr(s, "swallow", False))
            tool._press = None
            where = QtCore.QPoint(_global(event))      # the event is gone once this returns
            QtCore.QTimer.singleShot(0, lambda: _drag_place(tool, drag_pick, where))
            return True
        if press is not None and s.dragged and not _sketch_under(tool.sketch):
            s.dragged = False
            s.swallow = True
            QtCore.QTimer.singleShot(0, lambda: setattr(s, "swallow", False))
            tool._press = None
            s.tips.append(NO_DIMENSION)
            QtWidgets.QToolTip.showText(_global(event) + QtCore.QPoint(16, -36), NO_DIMENSION)
            return True                        # no pick, no dimension; the tool stays
        s.dragged = False
        return None
    return None


def _drag_place(tool, drag_pick, where):
    """dragdim-1127: the pressed element is picked as a click at the press would pick it, the new dimension
    follows to where the button came up, and that counts as the placing click (Modify box)."""
    from . import toolbase as TB
    s = state(tool)
    try:
        pick, at, identity, owner, gesture = drag_pick
        if (TB.active() is not tool or s.gesture is not gesture
                or tool.pick_count() or tool.indexes or _active_id() != owner
                or _pick_identity(tool.sketch, pick) != identity):
            return
        tool.release(at, forced_pick=pick)
        if not tool.indexes:
            from . import dimension as D
            if not tool.forced and tool.pick_count() == 1 and tool.picks[D.POINT]:
                return
            s.tips.append(NO_DIMENSION)
            QtWidgets.QToolTip.showText(where + QtCore.QPoint(16, -36), NO_DIMENSION)
            return
        # This runs on a timer. The pointer may already be on the next
        # entity. Use the saved release for both projection and placement.
        if tool._move(where) and tool.indexes:
            tool.clear_hover()
            tool.finalize()
    except Exception as _fw_err:
        _fw_log("fwsketch/dimdrag.py:drag-place", _fw_err)


CENTRE_SNAP_PX = 8.0     # SolidWorks: dimension text dropped this near the middle snaps to it


def _centre_text(tool, index):
    """A length dimension's text dropped near the middle between its witness lines goes to the
    middle (SolidWorks' text snap)."""
    sk = tool.sketch
    c = sk.Constraints[index]
    if c.Type not in ("Distance", "DistanceX", "DistanceY") or abs(c.LabelPosition) <= 1e-12:
        return False
    try:
        _p, px = tool.pointer()
    except Exception:
        px = 0.0
    if not px or not px > 0.0 or abs(c.LabelPosition) > CENTRE_SNAP_PX * px:
        return False
    sk.setLabelPosition(index, 0.0)
    return True


def _after_native(tool):
    """FreeCAD has dropped the dimension: one "Drag Constraint" step when it moved, and the tool
    goes on with nothing picked."""
    s = state(tool)
    s.native = s.ending = False
    s.native_start = None
    dragged, s.dragged = s.dragged, False
    owner, s.owner = s.owner, None
    # The queued release can run after another edit has already started,
    # even in this sketch. Leave that edit and its selection untouched.
    if owner is None or _active_id() != owner:
        return
    try:
        doc = tool.sketch.Document
    except Exception:
        return
    clicked = None
    try:
        index, distance, position = s.label
        c = tool.sketch.Constraints[index]
        moved = abs(c.LabelDistance - distance) > 1e-9 or abs(c.LabelPosition - position) > 1e-9
        if dragged and moved:
            _centre_text(tool, index)
            if _active_id() != owner:
                return
            doc.commitTransaction()
        else:
            _drop_step(doc, owner)
            from .modifybox import DIMENSIONAL
            if not dragged and c.Type in DIMENSIONAL:
                clicked = index
    except Exception:
        _drop_step(doc, owner)
    from . import toolbase as TB
    if TB.active() is not tool or _active_id() is not None:
        return
    try:
        Gui.Selection.clearSelection()
        if clicked is not None:
            Gui.Selection.addSelection(tool.sketch, "Constraint%d" % (clicked + 1))
    except Exception as _fw_err:
        _fw_log("fwsketch/dimdrag.py:192", _fw_err)
    if clicked is not None:
        # SolidWorks: with Smart Dimension on, a click (no drag) on a placed dimension opens its Modify
        # box and the tool stays on (user report via owner 11-27: placed dimensions did not take clicks)
        sketch = tool.sketch
        s.clicked.append(clicked)

        expected = c.Content

        def edit():
            if TB.active() is not tool or _active_id() is not None:
                return
            try:
                if sketch.Constraints[clicked].Content != expected:
                    return
            except (IndexError, RuntimeError, ReferenceError):
                return  # sketch closed or the dimension was removed
            from . import dimedit
            if dimedit.edited_sketch()[1] == sketch:
                dimedit.edit(sketch, clicked)
        QtCore.QTimer.singleShot(0, edit)
