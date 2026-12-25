"""SolidWorks' texts for values, names and drags the sketch cannot take (relations packages 37 and
38, study 12, recordings 9f43dd60 and cd57c276), on stock FreeCAD.

- A dimension name with '@', '+', '-' or '=': the box "The characters '@', '+', '-' or '=' cannot
  be used in dimension's name." and the Modify box stays open with the old name (bad_name,
  name_box; modifybox.accept asks first).
- A typed value the solver cannot reach: the box "Changing this value would result in invalid
  geometry. The previous sketch state has been restored." and the old value stays (FreeCAD's
  setDatum says "Invalid constraint index" for a failed solve; value_error, value_box).
- A drag that makes invalid geometry (a line squeezed to no length, an arc to no radius, a
  curve's end put on its own other end, a spot the solver cannot reach): the tooltip "This drag
  created invalid geometry. The pre-drag sketch state will be restored." by the pointer while it
  lasts, and at release FreeCAD's "Drag Point" step is taken back (drag_moved, drop_invalid,
  restore; dragwatch calls them). FreeCAD solves a drag inside its C++ without showing the
  result to Python, so a spot the solver cannot reach shows at release only.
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

import FreeCAD as App
import FreeCADGui as Gui

try:
    from PySide import QtCore, QtWidgets
except ImportError:  # pragma: no cover
    from PySide6 import QtCore, QtWidgets

NAME_TEXT = "The characters '@', '+', '-' or '=' cannot be used in dimension's name."
VALUE_TEXT = ("Changing this value would result in invalid geometry. The previous sketch state "
              "has been restored.")
DRAG_TEXT = "This drag created invalid geometry. The pre-drag sketch state will be restored."
DRAG_STEP = "Drag Point"
START, END = 1, 2


def _box(icon, title, text, name, parent=None):
    """A box over the main window, not waiting (FreeCAD's dialogs go on behind it)."""
    box = QtWidgets.QMessageBox(icon, title, text, QtWidgets.QMessageBox.Ok,
                                parent or Gui.getMainWindow())
    box.setObjectName(name)
    box.setAttribute(QtCore.Qt.WA_DeleteOnClose)
    box.setWindowModality(QtCore.Qt.ApplicationModal)
    box.show()
    return box


# --- names and values ---------------------------------------------------------------------------
def bad_name(name):
    return any(c in name for c in "@+-=")


LINKED_NAME_TEXT = ("FreeCAD can lose this dimension's formula links when the file reopens. "
                    "Use a name such as WallGap or Wall_Gap, not one that is also a unit (W, H, T, min).")


def unsafe_linked_name(sketch, index, name, pending=False):
    """Renaming rewrites both named and indexed paths in saved expressions."""
    from .. import formulanames
    if not name or getattr(sketch, "TypeId", "") != "Sketcher::SketchObject" or formulanames.fits(sketch, name):
        return False
    old = sketch.Constraints[index].Name
    if old == name:
        return False
    if pending:
        return True
    import re
    keys = [r"\[%d\]" % index]
    if old:
        keys.append(r"\." + re.escape(old) + r"(?!\w)")
    ref = r"Constraints(?:" + "|".join(keys) + ")"
    local = re.compile(r"(?<![\w.])\.?" + ref)
    # Include references from features outside the sketch, without treating
    # another sketch's dimension with the same name as a reference to ours.
    sources = (re.escape(sketch.Name), re.escape("<<" + sketch.Label + ">>"))
    external = re.compile(r"(?<!\w)(?:" + "|".join(sources) + r")\." + ref)
    for path, expr in sketch.ExpressionEngine:
        if local.fullmatch(path) or local.search(expr) or external.search(expr):
            return True
    return any(external.search(expr) for obj in sketch.InList
               for _, expr in getattr(obj, "ExpressionEngine", ()))


def name_box(parent=None):
    return _box(QtWidgets.QMessageBox.Warning, "Dimension Name", NAME_TEXT, "DimensionNameCharacters",
                parent)


def value_error(error):
    """True when setDatum failed because the solver found no shape (FreeCAD's wording)."""
    return "Invalid constraint index" in str(error)


def value_box(parent=None):
    return _box(QtWidgets.QMessageBox.Information, "Modify", VALUE_TEXT, "DatumInvalidGeometry", parent)


# --- drags --------------------------------------------------------------------------------------
def _other(pos):
    return END if pos == START else START


def degenerate(sketch, tiny):
    """Indices of lines with no length and circles/arcs with no radius."""
    out = set()
    for k, g in enumerate(sketch.Geometry):
        name = type(g).__name__
        try:
            if name == "LineSegment" and (g.EndPoint - g.StartPoint).Length < tiny:
                out.add(k)
            elif name in ("Circle", "ArcOfCircle") and g.Radius < tiny:
                out.add(k)
        except Exception as _fw_err:
            _fw_log("fwsketch/invalid.py:91", _fw_err)
    return out


def _tiny(session, px=None):
    return max(1e-7, px if px else getattr(session, "_fw_px", 0.0) or 0.0)


def flat(session):
    """The lines and arcs of the dragged sketch that have no size on the screen."""
    x, y = session.pixel()
    return degenerate(session.sketch, _tiny(session, session.pixel_size(x, y)))


def drag_moved(session, global_point):
    """After each move of a point drag (dragwatch.DragSession.moved_to): the tooltip while the
    point sits on its own curve's other end."""
    if not session.dragged or session.pos is None:
        return
    sketch = session.sketch
    p, px = session.pointer()
    if p is None:
        return
    session._fw_px = px
    if not hasattr(session, "_fw_base"):
        session._fw_base = degenerate(sketch, _tiny(session, px))
    if session.pos not in (START, END):
        return
    try:
        end = sketch.getPoint(session.geo, _other(session.pos))
    except Exception:
        return
    on_own_end = (App.Vector(p[0], p[1], 0) - App.Vector(end.x, end.y, 0)).Length < _tiny(session, px)
    show_tip(session, on_own_end, global_point)


def note_before(session):
    """The lines and arcs that had no size before the drag of a whole curve (drag_moved does it for a point's drag)."""
    x, y = session.pixel()
    session._fw_px = session.pixel_size(x, y)
    session._fw_base = degenerate(session.sketch, _tiny(session))


def clash(sketch):
    """True when the solver reports relations that contradict each other or are spare."""
    return bool(list(sketch.ConflictingConstraints) or list(sketch.RedundantConstraints))


def show_tip(session, invalid, global_point):
    """The tooltip once per invalid spell (shown again on every move, Windows restarts its fade)."""
    was = getattr(session, "_fw_invalid", False)
    session._fw_invalid = invalid
    if invalid and not was:
        QtWidgets.QToolTip.showText(global_point + QtCore.QPoint(16, -36), DRAG_TEXT)
    elif was and not invalid:
        QtWidgets.QToolTip.hideText()


def drop_invalid(session):
    """After FreeCAD's drop: the drag left new invalid geometry, or a sketch the solver cannot
    solve (without a clash, which is the over-defined look's business)."""
    sketch = session.sketch
    if getattr(session, "_fw_invalid", False):
        return True
    base = getattr(session, "_fw_base", None)
    if base is not None and degenerate(sketch, _tiny(session)) - base:
        return True
    try:
        code = sketch.solve()
    except Exception:
        return False
    if code in (0, -2, -3) or list(sketch.ConflictingConstraints):
        # A drag adds nothing to a sketch that was right, so relations that clash after it mean a shape the solver can't
        # work with (a rounded corner dragged over the other end of its side): every later drag would fail
        return clash(sketch) and not session.clash_before and sketch.ConstraintCount == session.relations_before
    return True


def restore(session):
    """Takes FreeCAD's drag step back: the pre-drag sketch state, as SolidWorks restores it."""
    QtWidgets.QToolTip.hideText()
    session._fw_invalid = False
    sketch = session.sketch
    doc = sketch.Document
    names = list(doc.UndoNames)
    if names and names != session.names_before and names[0] in (
            DRAG_STEP, "Drag Curve", "Drag geometries",
            QtCore.QCoreApplication.translate("Command", DRAG_STEP)):
        doc.undo()
    sketch.solve()
    try:
        doc.recompute()
    except Exception as _fw_err:
        _fw_log("fwsketch/invalid.py:162", _fw_err)
    session.result = ("restored", True)
    return True
