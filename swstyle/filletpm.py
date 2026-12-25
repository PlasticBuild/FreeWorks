# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Fillet and Chamfer PropertyManagers.

SolidWorks opens Fillet and Chamfer with the Items box already taking picks: click edges,
faces or a feature in the tree, in any order, before or after typing the size; a second click
on an item takes it out again. The part stays on screen and a yellow preview shows the result
while the PropertyManager is open (Full preview, Partial preview = the last item only,
No preview), and a callout on the last picked item shows the size, which can be typed there.
FreeCAD's own panels need their "Select" button pressed first, hide the part while picking and
offer "Show final result" instead of the preview.

Shell and Draft work the same way (Faces to Remove; Neutral Plane then Faces to Draft).

These pages build FreeCAD's PartDesign::Fillet, ::Chamfer, ::Thickness and ::Draft in the active body, the same
objects FreeCAD makes. Any start of FreeCAD's Fillet or Chamfer (its ribbon button, the
context toolbar, Edit Feature, a double-click in the tree) ends on these pages: FreeCAD's own
panel is closed the moment it opens and this page takes its picks and values.

Editing a fillet offers Chamfer under Fillet Type, editing a chamfer offers Fillet under
Chamfer Type: the feature is replaced in place by the other kind with the same items, as in
SolidWorks.

    Fillet:  Items To Fillet -> Base (edges, faces); a feature in the tree -> Use all edges
             Radius -> Radius
    Chamfer: Angle Distance -> ChamferType "Distance and Angle" (Size, Angle)
             Distance Distance -> "Equal distance" (Symmetric) / "Two distances" (Asymmetric)
             Flip direction -> FlipDirection

Built in Python where FreeCAD has nothing: Multi Radius Fillet (multiradius.py), Vertex
chamfer (vertexchamfer.py), Shell multi-thickness (multishell.py), Select through faces.
Offset Face and Face Face chamfers (offsetchamfer.py), Asymmetric fillet and the Conic Rho /
Conic Radius / Curvature Continuous profiles (conicfillet.py). Setbacks, Partial Edge Parameters,
Round corners and Keep features off: setbackfillet.py; Overflow type: conicfillet.py. Tangent propagation off: conicfillet.py makes only the
picked edges. FreeCAD keeps features. The check keeps the feature as one Undo step; the cross or Esc takes it back.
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

from . import viewpixel
import math
import time

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets

from . import arcfillet, draftwait, keepover, paths, pmtakeover, refplane
from .widgets import alive

try:
    from pivy import coin
except ImportError:
    coin = None

Qt = QtCore.Qt
SLOW_PREVIEW = 0.5      # s: a preview build at least this long can be cancelled with Esc
TRIAL_AT_ONCE = 1.5     # s: a Shell worked out this soon shows its preview without a word before
TRIAL_LOOKS = 200       # ms between two looks at one that takes longer


class _EscCatcher(QtCore.QObject):
    """Held on the application for a moment after a slow preview build: the keys pressed during the
    build arrive then, and an Esc among them cancels the preview instead of closing the page."""

    def __init__(self, panel):
        super().__init__()
        self.panel = panel

    def eventFilter(self, obj, event):
        try:
            if event.type() in (QtCore.QEvent.KeyPress, QtCore.QEvent.ShortcutOverride) and \
                    event.key() == Qt.Key_Escape:
                if event.type() == QtCore.QEvent.KeyPress:
                    self.panel._cancel_preview()
                return True
        except Exception as _fw_err:
            _fw_log("filletpm.py:83", _fw_err)
        return False


_CATCHER = []


def _catch_esc(panel, ms=150):
    app = QtWidgets.QApplication.instance()
    if app is None:
        return
    for old in _CATCHER:            # a newer build re-arms it
        try:
            app.removeEventFilter(old)
        except Exception as _fw_err:
            _fw_log("filletpm.py:98", _fw_err)
    _CATCHER[:] = []
    catcher = _EscCatcher(panel)
    app.installEventFilter(catcher)
    _CATCHER.append(catcher)

    def done():
        try:
            app.removeEventFilter(catcher)
        except Exception as _fw_err:
            _fw_log("filletpm.py:108", _fw_err)
        if catcher in _CATCHER:
            _CATCHER.remove(catcher)
    QtCore.QTimer.singleShot(ms, done)
NOT_YET = "Not in FreeCAD yet"
PARAMS = paths.PARAM_PATH + "/FilletChamfer"     # shared with filletchamfer.py (last values)
FILLET, CHAMFER = "PartDesign::Fillet", "PartDesign::Chamfer"
SHELL, DRAFT = "PartDesign::Thickness", "PartDesign::Draft"
PREVIEWS = ("Full preview", "Partial preview", "No preview")
# Partial Edge Parameters conditions: (shown on the page as SolidWorks names them, stored on the feature)
# features-481: SolidWorks 2024's four (SW read 040b, FE-10): None, Distance Offset, Percentage Offset, Reference Offset
PARTIAL_SHOWN = (("None", "None"), ("Distance Offset", "Distance"), ("Percentage Offset", "Percentage"),
                 ("Reference Offset", "Reference"))
PARTIAL_PERCENT, PARTIAL_REFERENCE = 2, 3
PARTIAL_PURPLE = "#a03cc8"      # SW's purple-edged pick box of a Reference Offset
FILLET_TYPES = (    # (tooltip, icon family, command): Constant Size is this page
    ("Constant Size Fillet", "FEATURES_FILLET", None),
    ("Variable Size Fillet", "FEATURES_VARIABLE_FILLET", "SWStyle_VariableFillet"),
    ("Face Fillet", "FEATURES_FACE_FILLET", "SWStyle_FaceFillet"),
    ("Full Round Fillet", "FEATURES_FULL_ROUND_FILLET", "SWStyle_FullRoundFillet"),
)
CHAMFER_TYPES = (   # (tooltip, icon family, FreeCAD can make it)
    ("Angle Distance", "FEATURES_CHAMFER", True),
    ("Distance Distance", "FEATURES_CHAMFER_DISTANCE", True),
    ("Vertex", "FEATURES_CHAMFER_VERTEX", True),
    ("Offset Face", "FEATURES_CHAMFER_OFFSET_FACE", True),
    ("Face Face", "FEATURES_CHAMFER_FACE_FACE", True),
)
PICK_BLUE = "#cfe3ff"           # an active selection box
FACE_BLUE = (0.0, 146 / 255.0, 1.0)
EDGE_BLUE = (0.35, 0.65, 1.0)   # picked items in the view
PREVIEW_YELLOW = (1.0, 0.93, 0.45)
NEUTRAL_CYAN = (0.0, 0.85, 1.0)  # Draft's neutral plane, picked
FACES_PINK = (0.95, 0.35, 0.75)

# SW read 89 (sw-reads-1218/sw-89-draft-pm.jpg, Draft Manual, SW 2024): the face to draft is flat light pink 253,174,253,
# both picked faces have a thin blue rim, and the labels are white boxes with a thin dark edge on a thin leader with small
# open circles at its ends ("Neutral Plane", "Draft Face"). Mod/FreeWorks DraftPicksSW (default on); off = 1103s look.
DRAFT_SW_PARAM = "DraftPicksSW"
DRAFT_SW_PINK = (253 / 255.0, 174 / 255.0, 253 / 255.0)
DRAFT_SW_RIM = (0.35, 0.62, 0.96)
DRAFT_SW_LEADER = (0.25, 0.25, 0.25)


def draft_picks_sw():
    try:
        return paths.params().GetBool(DRAFT_SW_PARAM, True)
    except Exception:
        return True


_DRAFT_LABELS = {}


def _draft_label_image(text):
    """(w, h, RGBA bottom row first): SolidWorks' white label box with a thin dark edge."""
    key = text
    if key in _DRAFT_LABELS:
        return _DRAFT_LABELS[key]
    font = QtGui.QFont(QtWidgets.QApplication.font())
    font.setPixelSize(11)
    metrics = QtGui.QFontMetrics(font)
    w = metrics.horizontalAdvance(text) + 12
    h = metrics.height() + 8
    img = QtGui.QImage(w, h, QtGui.QImage.Format_RGBA8888)
    img.fill(QtGui.QColor("white"))
    painter = QtGui.QPainter(img)
    try:
        painter.setRenderHint(QtGui.QPainter.TextAntialiasing, True)
        painter.setPen(QtGui.QColor(100, 100, 100))
        painter.drawRect(0, 0, w - 1, h - 1)
        painter.setPen(QtGui.QColor(30, 30, 30))
        painter.setFont(font)
        painter.drawText(QtCore.QRect(0, 0, w, h), QtCore.Qt.AlignCenter, text)
    finally:
        painter.end()
    img = img.mirrored(False, True)
    data = b"".join(bytes((c.red(), c.green(), c.blue(), c.alpha()))
                    for y in range(h) for x in range(w) for c in (img.pixelColor(x, y),))
    _DRAFT_LABELS[key] = (w, h, data)
    return w, h, data

# lookgap-1217: a face in Shell's Faces to Remove box is drawn flat cyan #84FFFD in SolidWorks (study shot 52b, uniform
# over the face; the box's own strip stays blue). 1103j2 drew it #63c2ff (sky blue). Mod/FreeWorks ShellFaceColor (packed
# RGBA, default 0x84FFFDFF); 0 = the 1103j2 colour.
SHELL_FACE_PARAM = "ShellFaceColor"
SHELL_FACE_DEFAULT = 0x84FFFDFF
SHELL_FACE_OLD = (0.39, 0.76, 1.0)


def shell_face_colour():
    try:
        packed = paths.params().GetUnsigned(SHELL_FACE_PARAM, SHELL_FACE_DEFAULT)
        if not packed:
            return SHELL_FACE_OLD
        return ((packed >> 24) & 255) / 255.0, ((packed >> 16) & 255) / 255.0, ((packed >> 8) & 255) / 255.0
    except Exception:
        return SHELL_FACE_OLD


_current = None
_created = {}       # "doc.name" -> the undo step in which FreeCAD made a fillet or chamfer (its own command)
_observers = []


def current():
    return _current


def full_for_save(doc):
    """pagesave: the file is written while a page of ours is open in doc: what its quick preview left for OK is done."""
    page = _current
    if page is None or page.feature is None or page.feature.Document is not doc:
        return
    try:
        page._full_build()
        quick = getattr(page, "_quick_built", False) and page._fail_fast()
        if not page.ok and not quick and getattr(page, "_brep_fail", False) and page.try_passes(page.feature):
            page.update()       # as OK: OpenCascade refused the edges in one go
    finally:
        page._full = False      # the page goes on with its quick preview
    page._body_catch_up()


def params():
    return App.ParamGet(PARAMS)


# --------------------------------------------------------------------------- shapes
def _features(body):
    return [o for o in body.Group if o.isDerivedFrom("PartDesign::Feature") and hasattr(o, "AddSubShape")]


def _same_edge(a, b):
    try:
        if abs(a.Length - b.Length) > 1e-6 * max(1.0, a.Length):
            return False
        p0, p1 = a.FirstParameter, a.LastParameter
        for f in (0.25, 0.5, 0.75):
            if b.distToShape(_vertex(a.valueAt(p0 + (p1 - p0) * f)))[0] > 1e-6:
                return False
        return True
    except Exception:
        return False


def _is_sketch(obj):
    try:
        return obj.TypeId.startswith("Sketcher::") or obj.isDerivedFrom("Part::Part2DObject")
    except Exception:
        return False


def _edges_along(shape, sketch, sub):
    """Names of the shape's edges that lie on the sketch's edge (a seam the sketch split)."""
    try:
        line = sketch.Shape.getElement(sub)
    except Exception:
        return []
    out = []
    for i, e in enumerate(shape.Edges, 1):
        try:
            p0, p1 = e.FirstParameter, e.LastParameter
            if all(line.distToShape(_vertex(e.valueAt(p0 + (p1 - p0) * f)))[0] < 1e-5
                   for f in (0.0, 0.25, 0.5, 0.75, 1.0)):
                out.append("Edge%d" % i)
        except Exception:
            continue
    return out


def _preview_face_name(shape, element):
    """Prefer a complete copy, then a base face containing the trimmed preview."""
    area = element.Area
    bounds = element.BoundBox
    tol = 1e-6 * max(1.0, area)
    larger = []
    for i, face in enumerate(shape.Faces, 1):
        if not bounds.intersect(face.BoundBox):
            continue
        delta = face.Area - area
        if abs(delta) <= tol:
            if _contains_preview(face, element, area):
                return "Face%d" % i
        elif delta > tol:
            larger.append((i, face))
    if larger:
        inside = _point_inside(element)
        if inside is not None:
            for i, face in larger:
                if _on_face(face, inside) and _contains_preview(face, element, area):
                    return "Face%d" % i
    return None


def _contains_preview(face, element, area):
    # A point alone can also lie on a crossing wall. A face's centroid
    # need not be on the surface at all (rings and curved faces).
    try:
        common = face.common(element)
        return common.countElement("Face") > 0 and abs(common.Area - area) < 1e-7
    except Exception as error:
        _fw_log("filletpm.py:preview overlap", error)
        return False


def _vertex(p):
    import Part
    return Part.Vertex(p)


def _owned_edges(base, shape, feature):
    # A tool's AddSubShape can be in local coordinates or enclose edges
    # made by later pockets. Use the same provenance as Edit Feature.
    if not hasattr(base, "getElementHistory"):
        return None
    import Part
    from . import contextbar
    count = shape.countElement("Edge")
    selected = []
    for i in range(1, count + 1):
        name = "Edge%d" % i
        owner = contextbar.history_owner(base, name)
        if owner is None:
            return None
        if owner is feature:
            selected.append(i)
    if len(selected) >= 96 and 3 * len(selected) >= count:
        # Index incident faces once for a dense pick. A seam occurs twice
        # on one face, so only count distinct faces.
        wanted = set(selected)
        seen, shared = set(), set()
        for face in shape.Faces:
            indices = {shape.findSubShape(edge)[1] for edge in face.Edges}
            indices.intersection_update(wanted)
            shared.update(seen.intersection(indices))
            seen.update(indices)
        return ["Edge%d" % i for i in selected if i in shared]
    names = []
    for i in selected:
        name = "Edge%d" % i
        faces = shape.ancestorsOfType(shape.getElement(name), Part.Face)
        if len(faces) >= 2 and any(not f.isSame(faces[0]) for f in faces[1:]):
            names.append(name)
    return names


def feature_edges(base, feature):
    """The edges of base that feature made (on its own added or cut shape), as base's subnames, in
    order; None when none can be told (a dress-up feature has no shape of its own). Seams are left
    out: no fillet runs along one."""
    try:
        import Part
        own = feature.AddSubShape
        if own is None or own.isNull() or not own.countElement("Face"):
            return None
        shape = base.Shape
        try:
            names = _owned_edges(base, shape, feature)
        except Exception as error:
            _fw_log("filletpm.py:feature edge history", error)
            names = None
        if names is not None:
            return names
        names = []
        for i, e in enumerate(shape.Edges, 1):
            if len({f.hashCode() for f in shape.ancestorsOfType(e, Part.Face)}) < 2:
                continue
            p = e.valueAt(0.5 * (e.FirstParameter + e.LastParameter))
            if own.distToShape(_vertex(p))[0] < 1e-6:
                names.append("Edge%d" % i)
        return names or None
    except Exception:
        return None


def to_base(base, obj, sub):
    """The base feature's own name for an edge or face picked on another feature's shape
    (the same edge drawn by a later feature or the fillet itself), else None."""
    if obj is base and not sub.startswith("Vertex"):
        return sub
    try:
        element = obj.Shape.getElement(sub)
    except Exception:
        return None
    # A PartDesign Body exposes its Tip's indexed subshapes, but its copy
    # can have a different placement and no shared topological identity.
    if getattr(obj, "TypeId", "") == "PartDesign::Body" and obj.Tip is base:
        try:
            kind = element.ShapeType
            if (kind in ("Vertex", "Edge", "Face") and sub.startswith(kind)
                    and sub[len(kind):].isdigit() and base.Shape.getElement(sub).ShapeType == kind):
                return sub
        except Exception as error:
            _fw_log("filletpm.py:body tip pick", error)
    # A preview can reorder, shorten or split edges. Its same-type
    # history distinguishes touching solids and excludes generated bevels.
    source = obj.Tip if getattr(obj, "TypeId", "") == "PartDesign::Body" else obj
    if (getattr(source, "TypeId", "") in ("PartDesign::Chamfer", "PartDesign::Fillet")
            and getattr(source, "BaseFeature", None) is base):
        try:
            for owner, mapped, _ in source.getElementHistory(sub, sameType=True):
                if owner is base:
                    key = base.Shape.getElementIndexedName(mapped)
                    if key and key.startswith(element.ShapeType) and key[len(element.ShapeType):].isdigit():
                        return key
        except (AttributeError, TypeError, ValueError, RuntimeError) as error:
            _fw_log("filletpm.py:preview history", error)
    if sub.startswith("Vertex"):
        from .vertexchamfer import vertex_name
        return vertex_name(base.Shape, element)
    try:
        kind, index = base.Shape.findSubShape(element)
        if kind in ("Edge", "Face") and index and sub.startswith(kind):
            return "%s%d" % (kind, index)
    except (AttributeError, TypeError, RuntimeError):
        pass
    if sub.startswith("Edge"):
        for i, e in enumerate(base.Shape.Edges, 1):
            if _same_edge(element, e):
                return "Edge%d" % i
    elif sub.startswith("Face"):
        return _preview_face_name(base.Shape, element)
    return None


def _new_faces_exact():
    try:
        return App.ParamGet(PARAMS_FW).GetBool("NewFacesExact", True)
    except Exception:
        return True


def _ring_point(face):
    """Flat ring (one opening): the point halfway between its two edges, else None. A shell of a
    plate with 400 holes leaves 400 thin rings, which the grid below misses 45 times each."""
    if not _new_faces_exact() or face.countElement("Wire") != 2 or type(face.Surface).__name__ != "Plane":
        return None
    a, b = face.Wires[0].distToShape(face.Wires[1])[1][0]
    p = (a + b) * 0.5
    return p if face.isPartOfDomain(*face.Surface.parameter(p)) else None


def _same_lean(face, f, p):
    """Both faces have the same slope at the point p they share. A wall drafted from a plane through
    its middle still crosses the old wall there (NewFacesExact)."""
    try:
        a = face.normalAt(*face.Surface.parameter(p))
        b = f.normalAt(*f.Surface.parameter(p))
        return a.cross(b).Length < 1e-5
    except Exception:
        return True


def _point_inside(face):
    """A point well inside the face (its centre when that is on it), else None."""
    try:
        p = face.CenterOfMass
        u, v = face.Surface.parameter(p)
        if face.isPartOfDomain(u, v) and (App.Vector(face.Surface.value(u, v)) - p).Length < 1e-5:
            return p
        ring = _ring_point(face)
        if ring is not None:
            return ring
        u0, u1, v0, v1 = face.ParameterRange
        for fu in (0.5, 0.35, 0.65, 0.2, 0.8):
            for fv in (0.5, 0.35, 0.65, 0.2, 0.8):
                u, v = u0 + fu * (u1 - u0), v0 + fv * (v1 - v0)
                if face.isPartOfDomain(u, v):
                    return App.Vector(face.valueAt(u, v))
        # A narrow flange or washer can surround the entire sampling grid.
        # Probe toward the four sides before falling back to a point which
        # may lie in the central opening and look like a newly cut face.
        for margin in (0.05, 0.01, 0.002, 0.0004, 0.00008):
            for t in (margin, 1.0 - margin):
                for fu, fv in ((0.5, t), (t, 0.5)):
                    u, v = u0 + fu * (u1 - u0), v0 + fv * (v1 - v0)
                    if face.isPartOfDomain(u, v):
                        return App.Vector(face.valueAt(u, v))
    except Exception as _fw_err:
        _fw_log("filletpm.py:point inside", _fw_err)
    return None


_PIERCED = []       # [(face, outer face, [(box, wire, [its own face])])] of the last flat faces with many openings


def _in_pierced_face(f, p):
    """Is p, a point on the plane of f, on f? Only for flat faces with many openings, else None:
    OpenCascade walks every edge for each question (5 ms on a plate with 400 holes); here only the
    openings around the point are asked."""
    if f.countElement("Wire") < 40 or not _new_faces_exact() or type(f.Surface).__name__ != "Plane":
        return None
    import Part
    row = next((r for r in _PIERCED if r[0].isSame(f)), None)
    if row is None:
        outer, holes = f.OuterWire, []
        for w in f.Wires:
            if not w.isSame(outer):
                box = App.BoundBox(w.BoundBox)
                box.enlarge(1e-3)
                holes.append((box, w, []))
        row = (f, Part.Face(outer), holes)
        _PIERCED.insert(0, row)
        del _PIERCED[4:]
    if not row[1].isPartOfDomain(*row[1].Surface.parameter(p)):
        return False
    for box, wire, made in row[2]:
        if box.isInside(p):
            if not made:
                made.append(Part.Face(wire))
            if made[0].isPartOfDomain(*made[0].Surface.parameter(p)) and wire.distToShape(_vertex(p))[0] > 1e-5:
                return False
    return True


def _quick_borders():
    try:
        return App.ParamGet(PARAMS_FW).GetBool("NewFacesBorders", True)
    except Exception:
        return True


_BORDERS = []       # [(face, [(box, edge)])] of the last faces asked


def _border(f):
    row = next((r for r in _BORDERS if r[0].isSame(f)), None)
    if row is None:
        edges = []
        for e in f.Edges:
            box = App.BoundBox(e.BoundBox)
            box.enlarge(1e-4)
            edges.append((box, e))
        row = (f, edges)
        _BORDERS.insert(0, row)
        del _BORDERS[8:]
    return row[1]


def _on_face(f, p):
    """p lies on face f (within 1e-5): projected on its surface first (microseconds), the face's own
    domain asked only when the surface holds the point; distToShape (a millisecond) only if that fails."""
    try:
        surf = f.Surface
        u, v = surf.parameter(p)
        if (App.Vector(surf.value(u, v)) - p).Length > 1e-5:
            return False
        inside = _in_pierced_face(f, p)
        if inside is None:
            inside = f.isPartOfDomain(u, v)
        if inside:
            return True
        if _quick_borders():        # on the surface, but not on the face: then its border is what is nearest
            return any(box.isInside(p) and e.distToShape(_vertex(p))[0] <= 1e-5 for box, e in _border(f))
    except Exception as _fw_err:
        _fw_log("filletpm.py:237", _fw_err)
    try:
        return f.distToShape(_vertex(p))[0] <= 1e-5
    except Exception:
        return False


def _face_buckets(skin):
    """Index enlarged bounds along the widest axis for copied preview shapes."""
    try:
        bounds = App.BoundBox()
        for box, _face in skin:
            bounds.add(box)
        axis = max("XYZ", key=lambda a: getattr(bounds, a + "Length"))
        low = getattr(bounds, axis + "Min")
        span = getattr(bounds, axis + "Length")
        if not math.isfinite(span) or span <= 0:
            return None
        count = min(64, max(4, len(skin) // 8))
        bins = [[] for _ in range(count)]

        def index(value):
            return max(0, min(count - 1, int((value - low) / span * count)))

        for pair in skin:
            box = pair[0]
            first = index(getattr(box, axis + "Min"))
            last = index(getattr(box, axis + "Max"))
            for i in range(first, last + 1):
                bins[i].append(pair)
        def candidates(point):
            value = getattr(point, axis.lower())
            return bins[index(value)] if math.isfinite(value) else skin

        return candidates
    except (AttributeError, ValueError, OverflowError):
        return None


def _pick_lean_on():
    try:
        return App.ParamGet(PARAMS_FW).GetBool("FilletPickLean", True)
    except Exception:
        return True


def _paint_now(page):
    # FreeCAD 26.3 can hand back a stale viewport wrapper: paint the visible 3D widgets instead
    try:
        try:
            from PySide6.QtOpenGLWidgets import QOpenGLWidget as gl
        except ImportError:
            gl = getattr(QtWidgets, "QOpenGLWidget", None)
        if gl is None:
            return
        for w in Gui.getMainWindow().findChildren(gl):
            if w.isVisible():
                w.repaint()
    except Exception as _fw_err:
        _fw_log("filletpm.py:paint now", _fw_err)


def _paint_first():
    """The 3D view's paint, before the timers already queued (FilletOkPaintFirst). A plain repaint()
    of FreeCAD 26.3's GL view only marks it; the paint comes with the window's update request."""
    try:
        try:
            from PySide6.QtOpenGLWidgets import QOpenGLWidget as gl
        except ImportError:
            gl = getattr(QtWidgets, "QOpenGLWidget", None)
        if gl is None:
            return 0
        shown = [w for w in Gui.getMainWindow().findChildren(gl) if w.isVisible()]
        for w in shown:
            w.update()
        QtCore.QCoreApplication.sendPostedEvents(None, QtCore.QEvent.UpdateRequest)
        return len(shown)
    except Exception as _fw_err:
        _fw_log("filletpm.py:paint first", _fw_err)
        return 0


def _shown_face_mesh(overlay, face):
    """Reuse only the mesh built from this exact face on this overlay."""
    from . import multishell
    if not multishell.lean_on():
        return None
    cached = getattr(overlay, "_face_mesh", None)
    if cached is not None and cached[0].isEqual(face):
        return cached[1]
    mesh = _face_mesh(face)
    overlay._face_mesh = (face, mesh)
    return mesh


FOLD_FACES = 40             # from here on the preview is drawn before the look for a fold
FACE_MESH_EDGES = 60        # a face with more edges than this is meshed the quick way (FaceMeshLean)


def _face_mesh(face):
    """(points, triangles) of a face for a highlight or a preview. FreeCAD's tessellate() makes a
    very fine mesh whatever tolerance it is given: 10 s for a plate's top face with 400 holes. A face
    with many edges uses the triangles the 3D view already made on this very face, or a mesh of the
    view's usual fineness (1 s). Switch FaceMeshLean; other faces are meshed as before."""
    try:
        edges = face.countElement("Edge")
        if edges > FACE_MESH_EDGES and App.ParamGet(PARAMS_FW).GetBool("FaceMeshLean", True):
            # 12 triangles a round edge is about 30 degrees a side; a Body's own unseen mesh
            # (BODY_MESH) has 4 and shares its triangles with the feature's faces
            need = 12 * sum(1 for e in face.Edges if type(e.Curve).__name__ not in ("Line", "LineSegment"))
            if face.countTriangles() < max(need, 1):
                face.writeInventor(Mode=2, Deviation=0.2, Angle=0.14)
            if face.countTriangles() >= max(need, 1):
                mesh = face.tessellate(1e4)         # only reads the triangles the face has
                if mesh[1]:
                    return mesh
    except Exception as _fw_err:
        _fw_log("filletpm.py:face mesh", _fw_err)
    return face.tessellate(0.05)


def _known_valid(shape):
    try:
        from . import multiradius
        good = multiradius.known_valid(shape)
        if good and not any(v.isPartner(shape) for v in multiradius._VALID):
            multiradius._checked_valid(shape)       # the page asks about one result in several places
        return good
    except Exception:
        return shape.isValid()


def _exact_boxes_on():
    try:
        return App.ParamGet(PARAMS_FW).GetBool("FilletPreviewLean", True)
    except Exception:
        return True


PARAMS_FW = "User parameter:BaseApp/Preferences/Mod/FreeWorks"
BODY_MESH = (5.0, 90.0)     # Deviation, AngularDeflection (deg) of a Body's own unseen mesh (BodyOwnMeshLean)


def _base_face_index(base_shape):
    # only the base faces whose box holds the point can be at 1e-5 from it: a big part's result
    # face is measured against one or two faces, not the whole skin (1.3 s on a 60-feature part)
    skin = []
    exact = _exact_boxes_on()
    for f in base_shape.Faces:
        box = None
        if exact:
            # a face's BoundBox comes from its 3D mesh once it is shown, and falls short of a
            # curved face (a 12 mm hole wall's box ended 0.002-0.004 mm inside the wall): the
            # result's wall midpoint then fell outside it and the page painted all 400 hole walls
            # of a plate as new fillet faces (FilletPreviewLean)
            try:
                box = App.BoundBox(f.optimalBoundingBox(False, False))
            except Exception:
                box = None
        if box is None or not box.isValid():
            box = App.BoundBox(f.BoundBox)
        box.enlarge(1e-4)
        skin.append((box, f))
    kept = {}       # base faces the result still holds as they are (the boolean shares them): no measure
    for _box, f in skin:
        try:
            kept.setdefault(f.hashCode(), []).append(f)
        except Exception as _fw_err:
            _fw_log("filletpm.py:260", _fw_err)
    return skin, kept


def _preview_faces(panel):
    # Document Shape properties return independent handles. isEqual includes
    # location and orientation, unlike a hash or a shared underlying surface.
    base, result = panel.base.Shape, panel.feature.Shape
    previous = getattr(panel, "_last_face_search", None)
    if previous and base is not previous[0] and base.isEqual(previous[0]):
        index = previous[1]
        if result is not previous[2] and result.isEqual(previous[2]):
            return list(previous[3])
    else:
        index = _base_face_index(base)
    faces = new_faces(base, result, _index=index)
    panel._last_face_search = (base, index, result, tuple(faces))
    return faces


_NEW_FACES = []     # [(base, result, faces)]: the last answers for whole shapes (FilletPreviewLean)


def new_faces(base_shape, result_shape, names=False, *, _index=None):
    """The faces of the result that the fillet or chamfer made (not on the base's faces). The
    selection toolbar asks this for every feature of the body on each pick in the page, with the
    same shapes each time (0.3 s a pick on an 806-face plate): the answer is remembered."""
    if _index is not None or not _exact_boxes_on() or base_shape is None or result_shape is None:
        return _new_faces(base_shape, result_shape, names, _index=_index)
    try:
        for b, r, out in _NEW_FACES:
            if b.isEqual(base_shape) and r.isEqual(result_shape):
                return list(out[1] if names else out[0])
    except Exception as _fw_err:
        _fw_log("filletpm.py:new faces memo", _fw_err)
    faces = _new_faces(base_shape, result_shape, False)
    labels, numbers = [], {}
    for i, g in enumerate(result_shape.Faces if faces else (), 1):
        numbers.setdefault(g.hashCode(), []).append((i, g))
    for f in faces:
        k = next((i for i, g in numbers.get(f.hashCode(), ()) if g.isSame(f)), None)
        labels.append("Face%d" % k if k else None)
    if None in labels:
        return _new_faces(base_shape, result_shape, names) if names else faces
    _NEW_FACES.insert(0, (base_shape, result_shape, (tuple(faces), tuple(labels))))
    del _NEW_FACES[4:]
    return list(labels) if names else faces


def _new_faces(base_shape, result_shape, names=False, *, _index=None):
    import Part
    made = []
    skin, kept = _index if _index is not None else _base_face_index(base_shape)
    # Tree selection uses the result index directly. A second pass over
    # every result face against every bevel is expensive on perforated parts.
    buckets = None
    measured = 0
    exact = _new_faces_exact()
    for i, face in enumerate(result_shape.Faces, 1):
        try:
            if any(face.isSame(f) for f in kept.get(face.hashCode(), ())):
                continue
            u0, u1, v0, v1 = face.ParameterRange
            u, v = (u0 + u1) / 2.0, (v0 + v1) / 2.0
            # Both the parameter midpoint and centre of mass may be in a
            # hole. Sample the trimmed face before comparing with the base.
            p = face.valueAt(u, v) if face.isPartOfDomain(u, v) else _point_inside(face)
            if p is None:
                p = face.CenterOfMass
            # Shared topology usually leaves only a handful of changed
            # faces. Pay for an index only when many need measuring.
            measured += 1
            if measured == 12 and len(skin) >= 64:
                buckets = _face_buckets(skin)
            candidates = buckets(p) if buckets is not None else skin
            near = [f for box, f in candidates if box.isInside(p)]
            if not near:
                made.append("Face%d" % i if names else face)
                continue
            if not any(_on_face(f, p) and (not exact or _same_lean(face, f, p)) for f in near):
                made.append("Face%d" % i if names else face)
        except Exception as _fw_err:
            _fw_log("filletpm.py:299", _fw_err)
            continue
    return made


# --------------------------------------------------------------------------- the view overlay
def _face_mark(face):
    """The same for a face and its copy: its corners and the middles of its edges (its box is not: that of a face on the
    screen follows its mesh)."""
    at = [v.Point for v in face.Vertexes]
    at += [e.valueAt((e.FirstParameter + e.LastParameter) / 2) for e in face.Edges if not e.Degenerated]
    return type(face.Surface).__name__, tuple(sorted((round(p.x, 4), round(p.y, 4), round(p.z, 4)) for p in at))


def _heavy(face):
    """A free-form round along a curved edge can have 150 poles of degree 12: OpenCascade needs seconds to cut one such face with another."""
    s = face.Surface
    return type(s).__name__ == "BSplineSurface" and s.NbUPoles * s.NbVPoles * max(s.UDegree, s.VDegree) > 3500


def _meshes_cross(face, others):
    """Those of the others that face runs through, by their triangles: a common line that is no border of both of them."""
    import Mesh, Part
    import numpy
    fine = max(0.005, 1e-3 * face.BoundBox.DiagonalLength)
    mine, found = Mesh.Mesh(face.tessellate(fine)), []

    def border(one):
        """Points on the edges of one, and how far any other point of an edge can be from the next of them."""
        edges, points, gap = [e for e in one.Edges if not e.Degenerated], [], 0.0
        for e in edges:
            count = min(500, max(3, int(e.Length / fine / 4) + 2))
            try:
                points += [tuple(p) for p in e.discretize(Number=count)]
                gap = max(gap, e.Length / (count - 1) / 2)
            except Exception:       # OpenCascade can't divide this one: measure every point
                points += [tuple(v.Point) for v in e.Vertexes]
                gap = float("inf")
        return edges, numpy.array(points), 1.01 * gap

    def inside(rows, points):
        """One of points is farther than 4 * fine from all edges. The points on them mostly say so; if not, OpenCascade measures."""
        edges, near, gap = rows
        for p in points:
            d = numpy.sqrt(((near - p) ** 2).sum(1).min())
            if d - gap > 4 * fine or d > 4 * fine and min(e.distToShape(Part.Vertex(*p))[0] for e in edges) > 4 * fine:
                return True
        return False
    mine_too = border(face)
    for other in others:
        points = numpy.array([tuple(p) for line in mine.section(Mesh.Mesh(other.tessellate(fine))) for p in line])
        if len(points) and (inside(mine_too, points) or inside(border(other), points)):
            found.append(other)
    return found


def _fold_parts(shape, before, heavy=None):
    """What to look at for a fold that a round or chamfer on before made: the faces it made or changed, with the plain ones
    they can run into, then with each free-form one. Two free-form faces that were there before take OpenCascade
    long and say nothing new: a cast part with 270 faces took 15 to 30 seconds, at every value typed.
    heavy: a list that gets [a new face that is _heavy, the faces near it] instead."""
    import Part
    faces, old = shape.Faces, before.Faces
    kept = [any(f.isPartner(o) for o in old) for f in faces]       # FreeCAD's own Fillet gives every face a new hash
    if not any(kept):
        marks = {_face_mark(f) for f in old}        # a mended solid (filletrescue.repaired) is a copy
        kept = [_face_mark(f) in marks for f in faces]
    made = [(f, f.BoundBox) for f, same in zip(faces, kept) if not same]
    if heavy is not None:
        for f, box in [row for row in made if _heavy(row[0])]:
            heavy.append([f] + [g for g in faces if not g.isSame(f) and g.BoundBox.intersect(box)])
        slow = [row[0] for row in heavy]
        made = [row for row in made if not any(row[0].isSame(f) for f in slow)]
    plain, free = [], []
    for f, same in zip(faces, kept):
        if same:
            box = f.BoundBox
            box.enlarge(1e-3 + 0.01 * box.DiagonalLength)
            near = [m for m, other in made if other.intersect(box)]
            if near and type(f.Surface).__name__ in ("Plane", "Cylinder", "Cone", "Sphere", "Toroid"):
                plain.append(f)
            elif near:
                free.append(near + [f])
    return [Part.makeCompound(group) for group in [[m for m, _box in made] + plain] + free]


def _self_crossing(shape, most=400, *, inconclusive=False, before=None, points=True):
    """True when the solid folds through itself (OpenCascade's BOP check), on parts small
    enough to check while the page is open. before: only a fold that this shape has not.
    points=False: two corner points closer than their tolerance, at a tiny edge, are no fold."""
    try:
        if shape.isNull() or shape.countElement("Face") > most:
            return False
        import Part
        heavy = []
        parts = [shape] if before is None else _fold_parts(shape, before, heavy)
        for face, *near in heavy:       # its triangles first: they say in a tenth of the time that it runs through none
            crossed = _meshes_cross(face, near)
            if crossed:
                parts.append(Part.makeCompound([face] + crossed))
    except Exception:
        return inconclusive
    found = False
    for part in parts:
        try:
            part.check(True)
        except Exception as error:
            wrong = [line for line in str(error).splitlines() if "SelfIntersect" in line]
            if wrong and (points or "TooSmallEdge" not in str(error) or any("Vertex" not in line for line in wrong)):
                return True
            if not wrong:           # the corner points at a tiny edge are an answer: it is kept until the shape changes
                found = inconclusive
    return found


def _round_trims(face, surface, u0, u1):
    """Axial intervals where a circular section might need clipping.

    On a cylindrical round the straight generators at the U limits only
    touch the ends of the arc. Project all other boundary boxes on the
    cylinder axis. Outside those intervals no trim can cross the arc.
    """
    if type(surface).__name__ != "Cylinder" or not 1e-5 < u1 - u0 < 6.28:
        return None
    try:
        if face.countElement("Wire") != 1:
            return None
        start = surface.value(u0, 0.)
        stop = surface.value(u1, 0.)
        axis = surface.value(u0, 1.) - start
        if abs(axis.Length - 1.) > 1e-9:
            return None
        trims = []
        for edge in face.Edges:
            curve = edge.Curve
            if type(curve).__name__ == "Line" and curve.Direction.cross(axis).Length < 1e-10:
                pt = edge.valueAt(edge.FirstParameter)
                if min((pt - p).cross(axis).Length for p in (start, stop)) < 1e-7:
                    continue
            box = edge.BoundBox
            mid = (box.Center - start).dot(axis)
            extent = (abs(axis.x) * box.XLength + abs(axis.y) * box.YLength
                      + abs(axis.z) * box.ZLength) * .5 + 1e-5
            trims.append((mid - extent, mid + extent))
        return trims or None
    except Exception:
        return None


def _full_patch(face, surface, u0, u1, v0, v1):
    """A four-sided blend can be curved in 3D but an exact rectangle
    in parameter space. Prove all four sides before omitting any clip."""
    if type(surface).__name__ != "BSplineSurface":
        return False
    try:
        if (face.countElement("Wire") != 1 or face.countElement("Edge") != 4
                or surface.isUPeriodic() or surface.isVPeriodic()
                or min(u1 - u0, v1 - v0) < 1e-7):
            return False

        def corner(point):
            i = 0 if abs(point.x - u0) < 1e-12 else 1 if abs(point.x - u1) < 1e-12 else None
            j = 0 if abs(point.y - v0) < 1e-12 else 1 if abs(point.y - v1) < 1e-12 else None
            return None if i is None or j is None else i + 2*j

        sides = set()
        for edge in face.Edges:
            curve, a, b = face.curveOnSurface(edge)
            if type(curve).__name__ not in ("Line2d", "Line2dSegment"):
                return False
            first, last = corner(curve.value(a)), corner(curve.value(b))
            if first is None or last is None:
                return False
            sides.add((min(first, last), max(first, last)))
        return (sides == {(0, 1), (0, 2), (1, 3), (2, 3)}
                and face.isPartOfDomain((u0 + u1) * .5, (v0 + v1) * .5))
    except Exception:
        return False


_CLIP_CURVES = ("Line2d", "Line2dSegment", "BSplineCurve2d", "BezierCurve2d",
                "Circle2d", "ArcOfCircle2d", "Ellipse2d", "ArcOfEllipse2d")


def _section_clip_on():
    try:
        return App.ParamGet(PARAMS_FW).GetBool("FilletSectionClip2D", True)
    except Exception:
        return True


def _iso_clip(face, across_u, w, lo, hi):
    """The stretches of the iso line at w (u = w when across_u, else v = w) that lie on the face,
    worked out in the face's parameter plane: cross the line with each edge's 2D curve and keep
    the stretches whose middle is on the face. Returns None when unsure, so the caller lets
    OpenCascade clip it as before (a boundary lying along the line, a curve ending on it,
    a 2D curve type not listed, or any error)."""
    try:
        import Part
        span = hi - lo
        if not span > 0:
            return None
        pad = span * 1e-3 + 1e-6
        V2 = App.Base.Vector2d
        if across_u:
            line = Part.Geom2d.Line2dSegment(V2(w, lo - pad), V2(w, hi + pad))
        else:
            line = Part.Geom2d.Line2dSegment(V2(lo - pad, w), V2(hi + pad, w))
        cuts = []
        for edge in face.Edges:
            curve, a, b = face.curveOnSurface(edge)
            if type(curve).__name__ not in _CLIP_CURVES:
                return None
            ends = [curve.value(a), curve.value(b)]
            if any(abs((q.x if across_u else q.y) - w) < 1e-7 for q in ends):
                return None                      # touches the line at an end: unsure
            for pt in line.intersectCC(curve, 1e-9):
                t = curve.parameter(pt)
                if not a - 1e-9 <= t <= b + 1e-9:
                    q = curve.value(min(max(t, a), b))
                    if (q - pt).length() >= 1e-7:
                        continue                 # on the curve's line, past this edge
                cuts.append(pt.y if across_u else pt.x)
        stops = [lo] + sorted(c for c in cuts if lo < c < hi) + [hi]
        out = []
        for s0, s1 in zip(stops, stops[1:]):
            if s1 - s0 < 1e-9:
                continue
            m = (s0 + s1) * .5
            if face.isPartOfDomain(*((w, m) if across_u else (m, w))):
                if out and out[-1][1] == s0:
                    out[-1][1] = s1
                else:
                    out.append([s0, s1])
        return out
    except Exception:
        return None


def _section_curves(faces, count=6):
    """SolidWorks draws a fillet's preview with yellow cross-section curves across the round
    (ChatGPT F11-04): curves across each curved face, the short way."""
    out = []
    clip2d = _section_clip_on()
    for face in faces[:60]:
        try:
            if type(face.Surface).__name__ == "Plane":
                continue
            u0, u1, v0, v1 = face.ParameterRange
            su = face.Surface
            # the short way across: compare the length of a mid u-line and a mid v-line
            mid_u = su.uIso((u0 + u1) / 2.0).toShape(v0, v1)
            mid_v = su.vIso((v0 + v1) / 2.0).toShape(u0, u1)
            across_u = mid_u.Length <= mid_v.Length
            full = _full_patch(face, su, u0, u1, v0, v1)
            trims = None if across_u else _round_trims(face, su, u0, u1)
            for k in range(1, count):
                t = k / float(count)
                if across_u:
                    c = su.uIso(u0 + (u1 - u0) * t).toShape(v0, v1)
                else:
                    v = v0 + (v1 - v0) * t
                    c = su.vIso(v).toShape(u0, u1)
                    if trims and not any(lo <= v <= hi for lo, hi in trims):
                        try:
                            if face.isPartOfDomain((u0 + u1) / 2., v):
                                out.append(c)
                                continue
                        except Exception:
                            pass  # let the kernel clip uncertain cases
                if full:
                    out.append(c)
                    continue
                if clip2d:
                    # clip in the face's 2D parameter plane: about 15 times quicker than a kernel
                    # common() per line, same pieces (FilletSectionClip2D)
                    w = u0 + (u1 - u0) * t if across_u else v
                    pieces = _iso_clip(face, across_u, w, *((v0, v1) if across_u else (u0, u1)))
                    if pieces is not None:
                        out += [(su.uIso(w) if across_u else su.vIso(w)).toShape(a, b) for a, b in pieces]
                        continue
                part = c.common(face)            # trimmed to the face
                out += part.Edges or ([c] if face.isInside(c.valueAt((c.FirstParameter + c.LastParameter) / 2.0), 1e-3, True) else [])
        except Exception:
            continue
    return out


def _partial_faces(faces, edges, reach):
    """Keep faces within reach of the last item, preserving preview order."""
    if not edges:
        return []
    if len(faces) * len(edges) < 16:
        return [f for f in faces if any(f.distToShape(e)[0] < reach for e in edges)]

    def bounds(shape):
        try:
            box = shape.BoundBox
            if box.isValid():
                return (box.XMin, box.XMax, box.YMin, box.YMax, box.ZMin, box.ZMax)
        except Exception:
            pass
        return None

    # Separated boxes rule out distant pairs. Only the original kernel
    # distance can include a face, including for curved and trimmed edges.
    boxes = [(e, bounds(e)) for e in edges]
    out = []
    for face in faces:
        box = bounds(face)
        if box is not None:
            x0, x1, y0, y1, z0, z1 = box
            x0 -= reach
            x1 += reach
            y0 -= reach
            y1 += reach
            z0 -= reach
            z1 += reach
        for edge, b in boxes:
            if box is not None and b is not None and (
                    b[0] > x1 or b[1] < x0 or b[2] > y1 or b[3] < y0 or b[4] > z1 or b[5] < z0):
                continue
            if face.distToShape(edge)[0] < reach:
                out.append(face)
                break
    return out


def _bevel_limits(edge, anchor, faces, distance):
    """Find the two actual rims of a straight, equal-leg right-angle bevel."""
    if not faces or anchor is None or distance <= 0:
        return None
    try:
        if type(edge.Curve).__name__ != "Line":
            return None
        axis = edge.tangentAt(edge.FirstParameter)
        tol = 1e-6 * max(1., distance)
        reach = distance + tol
        match = None
        for face in faces:
            box = face.BoundBox
            box.enlarge(reach)
            if not box.isInside(anchor) or type(face.Surface).__name__ != "Plane":
                continue
            points = []
            for rim in face.Edges:
                if rim.Degenerated or type(rim.Curve).__name__ != "Line":
                    continue
                a, b = rim.valueAt(rim.FirstParameter), rim.valueAt(rim.LastParameter)
                along = b - a
                if along.Length <= tol or along.cross(axis).Length > 1e-7 * along.Length:
                    continue
                fraction = (anchor - a).dot(along) / along.dot(along)
                if not 0 <= fraction <= 1:
                    continue
                point = a + along * fraction
                if abs((point - anchor).Length - distance) <= tol:
                    points.append(point)
            if len(points) == 2 and abs((points[0]-anchor).dot(points[1]-anchor)) <= tol * distance:
                if match is not None:
                    return None
                match = tuple(points)
        return match
    except Exception as error:
        _fw_log("filletpm.py:bevel limits", error)
        return None


def _bevel_lines(faces, edge_preview=False):
    """Wire preview for flat four-sided bevels. Fall back on other topology."""
    segments = []
    for face in faces:
        try:
            if (type(face.Surface).__name__ != "Plane" or face.countElement("Wire") != 1
                    or face.countElement("Edge") != 4
                    or any(type(edge.Curve).__name__ != "Line" for edge in face.Edges)):
                return None
            p = [v.Point for v in face.OuterWire.OrderedVertexes]
            if len(p) != 4:
                return None
            # Join corresponding points of the two parallel sides. Never draw
            # across a trimmed opening or extend beyond the shorter side.
            sides = []
            for i in (0, 1):
                a, b, c, d = p[i:] + p[:i]
                u, v = b - a, c - d
                if u.dot(v) > 0 and u.cross(v).Length < 1e-7 * u.Length * v.Length:
                    sides.append((min(u.Length, v.Length), a, u, d, v))
            if not sides:
                return None
            length, a, u, d, v = max(sides, key=lambda row: row[0])
            span = (d - a).cross(u).Length / u.Length
            if span < 1e-7:
                return None
            # Fewer divisions on short facets keep small openings legible.
            count = max(1, min(10, round(length / span * 0.6)))
            segments.extend(zip(p, p[1:] + p[:1]))
            axis = u / u.Length
            start = (d - a).dot(axis)
            if edge_preview:
                # Four stations across the longer rim. Clip each section to
                # the sloping end walls, including narrow inside corners.
                if v.Length > u.Length:
                    a, u, d, v, start = d, v, a, u, -start
                end = start + v.Length
                for k in range(1, 5):
                    pos = u.Length * k / 5
                    if pos < start:
                        tip = a + (d - a) * (pos / start)
                    elif pos > end:
                        tip = a + u + (d + v - a - u) * ((u.Length - pos) / (u.Length - end))
                    else:
                        tip = d + axis * (pos - start)
                    segments.append((a + axis * pos, tip))
                continue
            lo, hi = max(0., start), min(u.Length, start + v.Length)
            if hi - lo > 1.e-7:
                for k in range(1, count):
                    pos = lo + (hi - lo) * k / count
                    segments.append((a + axis * pos, d + axis * (pos - start)))
        except Exception as error:
            _fw_log("filletpm.py:bevel lines", error)
            return None
    return segments


def on_screen(view, feature, point):
    """Where a point of the feature's shape is in the view: the body and the parts around it may be moved or turned."""
    return viewpixel.on_screen(view, shown_frame(feature).multVec(point))


def shown_frame(feature):
    """The placement the feature's shape is drawn with in the view in front. While its part is edited in an assembly
    (Edit Component) that is where the component sits, not the part's own origin."""
    frame = refplane._frame_of(feature)
    try:
        from . import asmtools
        if asmtools.editing() is not None:
            asm, comp = asmtools.editing()[:2]
            body = comp.getLinkedObject(True)
            if Gui.ActiveDocument.Document is asm.Document and feature.Document is body.Document is not asm.Document:
                placed = asm.getSubObject(comp.Name + ".", retType=3)
                return placed.multiply(body.getGlobalPlacement().inverse()).multiply(frame)
    except Exception as _fw_err:
        _fw_log("filletpm.py:shown_frame", _fw_err)
    return frame


class Overlay:
    """Picked items in blue and the preview in see-through yellow, drawn over the part and
    never picked (picks go to the part under them)."""

    def __init__(self, feature=None):
        self.root = None
        self.view = None
        self.frame = App.Placement()
        if coin is None:
            return
        try:
            self.view = Gui.ActiveDocument.ActiveView
            self.root = coin.SoSeparator()
            style = coin.SoPickStyle()
            style.style = coin.SoPickStyle.UNPICKABLE
            self.root.addChild(style)
            self.move = coin.SoTransform()
            self.root.addChild(self.move)
            self.stand_with(feature)
            self.preview = coin.SoSeparator()
            self.picks = coin.SoSeparator()
            self.hints = coin.SoSeparator()
            self.root.addChild(self.preview)
            self.root.addChild(self.picks)
            self.root.addChild(self.hints)
            self.view.getSceneGraph().addChild(self.root)
        except Exception:
            self.root = None

    def stand_with(self, feature):
        """Draw in the feature's coordinates (its body and the parts around it may be moved or turned)."""
        if self.root is None or feature is None:
            return
        self.frame = shown_frame(feature)
        self.move.translation.setValue(*self.frame.Base)
        self.move.rotation.setValue(*self.frame.Rotation.Q)

    def _lines(self, sep, edges, colour, width, segments=()):
        # One draw style per call. Each count starts a separate polyline,
        # including curves and disconnected or repeated edges.
        points, counts = [], []
        for pair in segments:
            counts.append(2)
            points.extend((p.x, p.y, p.z) for p in pair)
        for edge in edges:
            try:
                pts = edge.discretize(Deflection=0.02)
            except Exception:
                continue
            if len(pts) < 2:
                continue
            counts.append(len(pts))
            points.extend((p.x, p.y, p.z) for p in pts)
        if not counts:
            return
        node = coin.SoSeparator()
        mat = coin.SoBaseColor()
        mat.rgb = colour
        draw = coin.SoDrawStyle()
        draw.lineWidth = width
        coords = coin.SoCoordinate3()
        coords.point.setValues(0, len(points), points)
        for n in (mat, draw, coords):
            node.addChild(n)
        if sep is self.preview:
            # Coin sorts translucent geometry by shape. Keep the individual
            # line bounds so front edges stay in front of the tinted faces.
            start = 0
            for count in counts:
                line = coin.SoLineSet()
                line.startIndex = start
                line.numVertices.setValue(count)
                node.addChild(line)
                start += count
        else:
            line = coin.SoLineSet()
            line.numVertices.setValues(0, len(counts), counts)
            node.addChild(line)
        sep.addChild(node)

    def show_picks(self, edges):
        if self.root is None:
            return
        self.picks.removeAllChildren()
        # On top of the part's own edge lines.
        depth = coin.SoDepthBuffer()
        depth.test = False
        self.picks.addChild(depth)
        self._lines(self.picks, edges, EDGE_BLUE, 3)

    def show_hint(self, edges):
        """The edges a selection toolbar button would add, in magenta (SolidWorks)."""
        if self.root is None:
            return
        self.hints.removeAllChildren()
        if not edges:
            return
        depth = coin.SoDepthBuffer()
        depth.test = False
        self.hints.addChild(depth)
        from .selectiontoolbar import HINT_MAGENTA
        self._lines(self.hints, edges, HINT_MAGENTA, 3)

    def _layer(self, name):
        sep = getattr(self, name, None)
        if sep is None:
            sep = coin.SoSeparator()
            setattr(self, name, sep)
            marks = getattr(self, "marks", None)
            if name == "face_picks":
                self.root.insertChild(sep, self.root.findChild(self.preview))
            elif name != "marks" and marks is not None:
                self.root.insertChild(sep, self.root.findChild(marks))      # labels stay on top
            else:
                self.root.addChild(sep)
        sep.removeAllChildren()
        return sep

    def show_marks(self, edges, colour, texts=()):
        """Edges in a colour of their own and text callouts [(point, text)] over the part
        (Draft: the neutral plane's whole rim in cyan with its "Neutral Plane" label)."""
        if self.root is None:
            return
        sep = self._layer("marks")
        if not edges and not texts:
            return
        depth = coin.SoDepthBuffer()
        depth.test = False
        sep.addChild(depth)
        self._lines(sep, edges, colour, 3)
        for point, text, rgb in texts:
            node = coin.SoSeparator()
            mat = coin.SoBaseColor()
            mat.rgb = rgb
            move = coin.SoTranslation()
            move.translation = (point.x, point.y, point.z)
            font = coin.SoFont()
            font.size = 15
            font.name = "Arial:Bold"
            label = coin.SoText2()
            label.string = text
            for n in (mat, move, font, label):
                node.addChild(n)
            sep.addChild(node)

    def show_callouts(self, rims, rim_colour, callouts, layer="draft_sw"):
        """SolidWorks' picked-face rims and boxed labels: callouts [(point on the face, text, (dx, dy) px, align)].
        The label keeps its screen offset from the face point while the view is zoomed or turned, as in SolidWorks
        (a sensor on the camera moves the leader's far end and the label)."""
        self._callout_stop()
        if self.root is None:
            return
        sep = self._layer(layer)
        if not rims and not callouts:
            return
        depth = coin.SoDepthBuffer()
        depth.test = False
        sep.addChild(depth)
        if rims:
            self._lines(sep, rims, rim_colour, 2)
        leader = DRAFT_SW_LEADER
        try:
            from . import style as _style
            if _style.current_theme() not in ("Light", None):
                leader = (0.80, 0.80, 0.82)     # the thin dark leader would vanish on the dark gradient
        except Exception as error:
            _fw_log("filletpm.py:draft leader theme", error)
        placed = []
        for point, text, offset, align in callouts:
            node = coin.SoSeparator()
            colour = coin.SoBaseColor()
            colour.rgb = leader
            style = coin.SoDrawStyle()
            style.lineWidth = 1
            coords = coin.SoCoordinate3()
            coords.point.setValues(0, 2, [(point.x, point.y, point.z)] * 2)
            ends = coin.SoMarkerSet()
            ends.markerIndex = coin.SoMarkerSet.CIRCLE_LINE_5_5
            for n in (colour, style, coords, coin.SoLineSet(), ends):
                node.addChild(n)
            move = coin.SoTranslation()
            node.addChild(move)
            w, h, data = _draft_label_image(text)
            image = coin.SoImage()
            image.image.setValue(coin.SbVec2s(w, h), 4, data)
            image.horAlignment = coin.SoImage.CENTER if align == "above" else coin.SoImage.LEFT
            image.vertAlignment = coin.SoImage.BOTTOM if align == "above" else coin.SoImage.HALF
            node.addChild(image)
            sep.addChild(node)
            placed.append((point, offset, coords, move))
        self._callouts = placed
        self._callout_place()
        try:
            camera = self.view.getCameraNode()
            self._callout_sensor = coin.SoNodeSensor(lambda *a: self._callout_place(), None)
            self._callout_sensor.attach(camera)
            self._callout_camera = camera
        except Exception as error:
            _fw_log("filletpm.py:draft callout sensor", error)

    def _callout_place(self):
        """Each label's end of the leader at its screen offset from the face point, for the camera as it is now."""
        view = self.view
        if view is None:
            return
        try:
            camera = view.getCameraNode()
            if camera is not getattr(self, "_callout_camera", camera) and getattr(self, "_callout_sensor", None):
                self._callout_sensor.detach()           # the view swapped its camera (perspective/orthographic)
                self._callout_sensor.attach(camera)
                self._callout_camera = camera
        except Exception as error:
            _fw_log("filletpm.py:draft callout camera", error)
        for point, (dx, dy), coords, move in getattr(self, "_callouts", ()):
            try:
                x, y = viewpixel.on_screen(view, self.frame.multVec(point))
                end = self.frame.inverse().multVec(view.getPointOnFocalPlane((x + dx, y + dy)))
                coords.point.set1Value(1, end.x, end.y, end.z)
                move.translation.setValue(end.x, end.y, end.z)
            except Exception as error:
                _fw_log("filletpm.py:draft callout", error)

    def _callout_stop(self):
        sensor = getattr(self, "_callout_sensor", None)
        if sensor is not None:
            try:
                sensor.detach()
            except Exception as error:
                _fw_log("filletpm.py:draft callout stop", error)
        self._callout_sensor = None
        self._callouts = []

    def show_paint(self, painted, flat=False, layer="paint", reuse_face=False):
        """Faces filled each in its colour [(face, rgb)] (DraftXpert's Draft Analysis)."""
        if self.root is None:
            return
        sep = self._layer(layer)
        if not painted:
            return
        if flat:
            model = coin.SoLightModel()
            model.model = coin.SoLightModel.BASE_COLOR
            sep.addChild(model)
        for face, rgb in painted:
            try:
                mesh = _shown_face_mesh(self, face) if reuse_face else None
                points, triangles = mesh if mesh is not None else _face_mesh(face)
            except Exception:
                continue
            if not triangles:
                continue
            node = coin.SoSeparator()
            mat = coin.SoMaterial()
            mat.diffuseColor = rgb
            mat.emissiveColor = tuple(0.25 * c for c in rgb)
            offset = coin.SoPolygonOffset()     # over the part's own faces, not fighting them
            offset.factor = -1.0
            offset.units = -1.0
            coords = coin.SoCoordinate3()
            coords.point.setValues(0, len(points), [(p.x, p.y, p.z) for p in points])
            faceset = coin.SoIndexedFaceSet()
            index = []
            for t in triangles:
                index += [t[0], t[1], t[2], -1]
            faceset.coordIndex.setValues(0, len(index), index)
            for n in (mat, offset, coords, faceset):
                node.addChild(n)
            sep.addChild(node)

    def show_shell(self, removed, faces):
        """Shell highlights openings even with preview off. Draw offsets over the fill."""
        if self.root is None:
            return
        self.show_paint([(face, shell_face_colour()) for face in removed], flat=True, reuse_face=True)
        self._preview_style_nodes = None
        self.preview.removeAllChildren()
        if faces:
            depth = coin.SoDepthBuffer()
            depth.test = False
            depth.write = False
            self.paint.addChild(depth)
            self._lines(self.paint, [e for f in faces for e in f.Edges], (1.0, 0.91, 0.37), 1)

    def show_bevel(self, faces, faces_only):
        """Keep the blue face visible between bright yellow preview lines."""
        if self.root is None:
            return
        segments = _bevel_lines(faces, edge_preview=not faces_only)
        if not segments:
            self.show_preview(faces)
            return
        self._preview_style_nodes = None
        self.preview.removeAllChildren()
        wires = coin.SoSeparator()
        depth = coin.SoDepthBuffer()
        depth.test = False
        depth.write = False
        wires.addChild(depth)
        model = coin.SoLightModel()
        model.model = coin.SoLightModel.BASE_COLOR
        wires.addChild(model)
        self._lines(wires, [], (1.0, 1.0, 0.0), 2, segments)
        self.preview.addChild(wires)
        if faces_only:
            # The wide blue outline would cover the outer yellow boundary.
            self.picks.removeAllChildren()

    def show_preview(self, faces, sections=True, wall_layers=None, draft=False, mesh=None, outline=None):
        """sections: the fillet's yellow cross-section curves (SolidWorks draws them on a fillet's
        round, not on an extrude's preview)."""
        if self.root is None:
            return
        self._preview_style_nodes = None
        self.preview.removeAllChildren()
        if not faces:
            return
        mat = coin.SoMaterial()
        mat.diffuseColor = PREVIEW_YELLOW
        mat.emissiveColor = (0.35, 0.3, 0.05)
        mat.transparency = 0.64 if draft else 0.35
        hints = coin.SoShapeHints()
        hints.vertexOrdering = coin.SoShapeHints.COUNTERCLOCKWISE
        self.preview.addChild(mat)
        self.preview.addChild(hints)
        depth = coin.SoDepthBuffer()        # the new faces lie inside the part: draw them over it
        depth.test = False
        self.preview.addChild(depth)
        back = None
        if wall_layers:
            # Keep cap and wall order stable while rotating a transparent extrusion.
            blend = coin.SoTransparencyType()
            blend.value = coin.SoTransparencyType.DELAYED_BLEND
            self.preview.addChild(blend)
        for index_in_preview, face in enumerate(faces):
            if wall_layers and index_in_preview == wall_layers[0]:
                front_hint = coin.SoShapeHints()
                front_hint.shapeType = coin.SoShapeHints.SOLID
                front_hint.vertexOrdering = coin.SoShapeHints.COUNTERCLOCKWISE
                self.preview.addChild(front_hint)
                self.preview.addChild(wall_layers[1])
                back = coin.SoSeparator()
                back_hint = coin.SoShapeHints()
                back_hint.shapeType = coin.SoShapeHints.SOLID
                back_hint.vertexOrdering = coin.SoShapeHints.CLOCKWISE
                back.addChild(back_hint)
                back.addChild(wall_layers[2])
            try:
                points, triangles = mesh[index_in_preview] if mesh is not None else _face_mesh(face)
            except Exception as _fw_err:
                _fw_log("filletpm.py:504", _fw_err)
                continue
            if not triangles:
                continue
            coords = coin.SoCoordinate3()
            coords.point.setValues(0, len(points), [(p.x, p.y, p.z) for p in points])
            faceset = coin.SoIndexedFaceSet()
            index = []
            for t in triangles:
                index += [t[0], t[1], t[2], -1]
            faceset.coordIndex.setValues(0, len(index), index)
            self.preview.addChild(coords)
            self.preview.addChild(faceset)
            if back is not None:
                # Reuse the tessellation. Coin selects the visible side per triangle.
                back.addChild(coords)
                back.addChild(faceset)
        if back is not None:
            self.preview.addChild(back)
        if outline is None:
            outline = [e for f in faces for e in f.Edges]
        before_lines = self.preview.getNumChildren()
        self._lines(self.preview, outline + (_section_curves(faces) if sections else []),
                    (1.0, 0.96, 0.12) if draft else (0.85, 0.7, 0.0), 1)
        if not wall_layers and not draft and not sections:
            # Keep the styling nodes for this overlay only. A parent
            # transform inserted later changes indices but not the nodes.
            nodes = (mat, depth)
            if self.preview.getNumChildren() > before_lines:
                nodes += (self.preview.getChild(before_lines),)
            self._preview_style_nodes = nodes

    def remove(self):
        self._callout_stop()
        if self.root is not None:
            try:
                from . import scenedetach; scenedetach.detach_later(self.view.getSceneGraph(), self.root)   # issue #17: not mid-traversal
            except Exception as _fw_err:
                _fw_log("filletpm.py:500", _fw_err)
            self.root = None


class _ChamferDistanceGrip(QtWidgets.QWidget):
    """Drag along a projected bevel leg. Only release commits a rebuild."""
    def __init__(self, callout):
        super().__init__(callout.parentWidget())
        self.setObjectName("SWChamferDistanceGrip")
        self.setAccessibleName("Chamfer distance")
        self.setToolTip("Drag to change chamfer distance")
        self.setCursor(Qt.OpenHandCursor)
        self.setFocusPolicy(Qt.NoFocus)
        self.setFixedSize(28, 28)
        self.callout = callout
        self.drag = None
        self.direction = None
        self.hide()
        callout.destroyed.connect(self.deleteLater)

    def place(self, origin, rims, box):
        if self.drag is not None:
            return
        leg = max((p - origin for p in rims), key=lambda v: v.x()**2 + v.y()**2)
        span = math.hypot(leg.x(), leg.y())
        if span < 24:
            self.hide()
            return
        unit = QtCore.QPointF(leg) / span
        center = origin + (unit * min(23., span * .5)).toPoint()
        rect = QtCore.QRect(0, 0, 28, 28)
        rect.moveCenter(center)
        if not self.parentWidget().rect().contains(rect) or box.intersects(rect):
            self.hide()
            return
        scale = min(1., (span - 10) / 28.)
        if self.direction != unit or self.scale != scale:
            self.scale = scale
            self.direction = unit
            transform = QtGui.QTransform()
            transform.translate(14, 14)
            transform.rotate(math.degrees(math.atan2(unit.y(), unit.x())))
            transform.scale(scale, scale)
            self.setMask(QtGui.QRegion(transform.mapToPolygon(QtCore.QRect(-13, -8, 26, 16))))
            self.update()
        if any(self.mask().contains(p - rect.topLeft()) for p in [origin, *rims]):
            self.hide()
            return
        self.span = span
        self.setGeometry(rect)
        if self.isHidden():
            self.show()
            self.raise_()

    def paintEvent(self, event):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.translate(14, 14)
        p.rotate(math.degrees(math.atan2(self.direction.y(), self.direction.x())))
        p.scale(self.scale, self.scale)
        p.setPen(QtGui.QPen(QtGui.QColor("#68268e"), 1))
        p.setBrush(QtGui.QColor("#c464ef" if self.drag is None else "#ecadff"))
        p.drawPolygon(QtGui.QPolygon([QtCore.QPoint(x,y) for x,y in
                                     ((-11,-2),(1,-2),(1,-6),(12,0),(1,6),(1,2),(-11,2))]))
        p.end()

    def mousePressEvent(self, event):
        c = self.callout
        if (event.button() != Qt.LeftButton or event.modifiers() != Qt.NoModifier
                or any(edit.isModified() for _, edit in c.rows if edit.isVisible())):
            event.ignore()
            return
        if c.edit.hasFocus():
            c.edit.clearFocus()
        self.drag = (event.globalPosition(), c.panel.size(), c.edit.text())
        self.setCursor(Qt.ClosedHandCursor)
        self.update()
        event.accept()

    def _value(self, event):
        start, original, _ = self.drag
        delta = event.globalPosition() - start
        along = QtCore.QPointF.dotProduct(delta, self.direction)
        if abs(along) < 2:
            return original
        return max(1e-6, original * (1.0 + along / self.span))

    def mouseMoveEvent(self, event):
        if self.drag is None:
            event.ignore()
            return
        c = self.callout
        c.edit.setText(_LengthSpin.text_of(self._value(event), c._length_unit(),
                                          places=_LengthSpin._decimals(c._length_doc)))
        event.accept()

    def cancel(self):
        if self.drag is not None:
            text = self.drag[2]
            self.drag = None
            self.setCursor(Qt.OpenHandCursor)
            if alive(self.callout) and alive(self.callout.edit):
                self.callout.edit.setText(text)
            self.update()

    def hideEvent(self, event):
        self.cancel()
        super().hideEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.LeftButton or self.drag is None:
            event.ignore()
            return
        value, original = self._value(event), self.drag[1]
        self.cancel()
        event.accept()
        if value != original and self.callout.panel.size() == original:
            self.callout.panel.set_size(value)


class _CalloutLeader(QtWidgets.QWidget):
    """A click-through connector between a picked edge and its value."""
    def __init__(self, callout):
        super().__init__(callout.parentWidget())
        self.setObjectName("SWFilletLeader")
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.NoFocus)
        self.hide()
        self.lower()
        self.ends = None
        callout.destroyed.connect(self.deleteLater)

    def connect_pick(self, point, box, offset=0):
        if box.contains(point):
            self.hide()
            return
        if point.y() < box.top() or point.y() > box.bottom():
            x = min(box.right() - 5, max(box.left() + 5, point.x())) if box.height() < 32 else box.center().x()
            end = QtCore.QPoint(x + offset, box.top() if point.y() < box.top() else box.bottom())
        else:
            end = QtCore.QPoint(box.left() if point.x() < box.left() else box.right(), box.center().y() + (offset // 3))
        if self.ends != (point, end):
            self.ends = (point, end)
            self.setGeometry(QtCore.QRect(point, end).normalized().adjusted(-4, -4, 4, 4))
            self.update()
        if self.isHidden():
            self.show()

    def paintEvent(self, event):
        if not self.ends:
            return
        a, b = (p - self.pos() for p in self.ends)
        painter = QtGui.QPainter(self)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        painter.setPen(QtGui.QPen(QtGui.QColor(255, 255, 255, 210), 2.5))
        painter.drawLine(a, b)
        painter.setPen(QtGui.QPen(QtGui.QColor(65, 70, 76), 1))
        painter.drawLine(a, b)
        painter.setBrush(QtGui.QColor(255, 255, 255))
        painter.drawEllipse(a, 2, 2)
        painter.end()


class Callout(QtWidgets.QFrame):
    """SolidWorks' callout on the last picked item: "Radius: 10mm" (Fillet), "Distance: 10mm /
    Angle: 45deg" (Chamfer); click a value to type a new one."""

    def __init__(self, panel, view_widget, prior=()):
        super().__init__(view_widget)
        self.panel = panel
        self._length_doc = getattr(panel, "doc", None) or App.ActiveDocument
        from . import pmlength
        pmlength.watch_view_editor(self)
        self._leader = _CalloutLeader(self)
        self._second = None
        self._grip = None
        self.bevel_limits = None
        self.setObjectName("SWFilletCallout")
        self.setStyleSheet("QFrame#SWFilletCallout { background: white; border: 1px solid #7a7a7a; }"
                           "QLabel { color: black; padding: 0 3px; }"
                           "QLineEdit { border: none; border-left: 1px solid #b0b0b0; background: white;"
                           " color: black; padding: 0 3px; }")
        self.grid = QtWidgets.QGridLayout(self)
        self.grid.setContentsMargins(0, 0, 0, 0)
        self.grid.setSpacing(0)
        self.rows = []          # [(label, line edit)]
        self.setters = []       # [(unit, setter)]
        self.anchor = None
        self.hide()
        self.timer = QtCore.QTimer(self)
        from . import safetimer
        self.timer.timeout.connect(safetimer.calm(self.place))
        # Keep paired controls in the same placement pass. The first
        # callout stays alive even when its own rows are temporarily hidden.
        self._placed_rect = None
        self._prior_callouts = tuple(prior)
        if self._prior_callouts:
            self._prior_callouts[0].timer.timeout.connect(safetimer.calm(self.place))
        else:
            self.timer.start(60)

    # the first row, kept for older callers and the tests
    @property
    def label(self):
        return self.rows[0][0] if self.rows else None

    @property
    def edit(self):
        return self.rows[0][1] if self.rows else None

    def _row(self, i):
        while len(self.rows) <= i:
            label = QtWidgets.QLabel(self)
            edit = QtWidgets.QLineEdit(self)
            edit.setObjectName("SWFilletCalloutValue" if not self.rows else "SWFilletCalloutValue%d" % (len(self.rows) + 1))
            edit.setFixedWidth(64)
            n = len(self.rows)
            edit.editingFinished.connect(lambda n=n: self._typed(n))
            edit.textEdited.connect(lambda text, box=edit: self._start_correction(box))
            self.grid.addWidget(label, n, 0)
            self.grid.addWidget(edit, n, 1)
            self.rows.append((label, edit))
        return self.rows[i]

    def set(self, name, value, anchor, unit="mm"):
        self.set_rows([(name, value, unit, self.panel.set_size)], anchor)

    def _length_unit(self, active=None, display=None):
        if self._length_doc is None:
            return _LengthSpin._unit()
        if self._length_doc is not active or display is None:
            from . import pmlength
            display = pmlength.unit(self._length_doc)
        symbol, factor = display
        return factor, symbol

    def _show_length(self, edit, value, display, places=None):
        edit._size_mm = value
        edit._shown_unit = display
        if places is None:
            places = _LengthSpin._decimals(self._length_doc)
        edit._shown_places = places
        edit.setText("Unassigned" if value is None else _LengthSpin.text_of(value, display, places=places))
        edit.setProperty("fw_callout_shown", edit.text())

    def _show_angle(self, edit, value, unit, places=None):
        from . import pmlength
        edit._size_deg = value
        if places is None:
            places = pmlength._places(self._length_doc, "angle")
        edit._shown_places = places
        number = pmlength._shown(value, places)
        check = getattr(self.panel, "_callout_range", None)
        if (value and not float(number)) or (check and check(unit, float(number))):
            number = "%.8f" % value
        if "." in number:
            number = number.rstrip("0").rstrip(".")
        edit.setText(number + unit)
        edit.setProperty("fw_callout_shown", edit.text())

    def _refresh_document_units(self, active=None, display=None, precision=None):
        if self._grip is not None and self._grip.drag is not None:
            return
        current = self._length_unit(active, display)
        from . import pmlength
        resized = False
        for i, (unit, _) in enumerate(self.setters):
            edit = self.rows[i][1]
            if edit.isModified():
                continue
            if unit == "mm":
                places = pmlength._places(self._length_doc, "length", precision)
                if edit._shown_unit == current and edit._shown_places == places:
                    continue
                self._show_length(edit, edit._size_mm, current, places)
            elif unit in ("deg", "°"):
                places = pmlength._places(self._length_doc, "angle", precision)
                if edit._shown_places == places:
                    continue
                self._show_angle(edit, edit._size_deg, unit, places)
            else:
                continue
            resized = True
        if resized:
            self._fit_rows()
            self.place()

    def _start_correction(self, edit):
        if edit.property("fw_callout_error"):
            if edit.property("fw_callout_unit") == "mm":
                edit._shown_unit = self._length_unit()
            self._flag_input(edit)

    @staticmethod
    def _flag_input(edit, reason=""):
        if not reason and not edit.property("fw_callout_error"):
            return
        edit.setProperty("fw_callout_error", reason)
        edit.setToolTip(reason)
        edit.setStyleSheet("QLineEdit { background-color: #ffe3e3; color: #8e1111; }" if reason else "")

    def set_rows(self, rows, anchor):
        if self._grip is not None:
            self._grip.cancel()
        self.setters = []
        for i, (name, value, unit, setter) in enumerate(rows):
            label, edit = self._row(i)
            # Preserve unfinished input across preview refreshes, but never
            # transfer an angle into a distance when a mode reuses the row.
            changed = label.text() != name + ":" or edit.property("fw_callout_unit") != unit
            label.setText(name + ":")
            if (changed or (not edit.hasFocus() and not edit.property("fw_callout_error")) or
                    (unit == "mm" and not edit.isModified() and edit._size_mm != value) or
                    (unit in ("deg", "°") and not edit.isModified() and edit._size_deg != value)):
                self._flag_input(edit)
                edit.setProperty("fw_callout_unit", unit)
                if unit == "mm":
                    self._show_length(edit, value, self._length_unit())
                elif unit in ("deg", "°"):
                    self._show_angle(edit, value, unit)
                else:
                    edit.setText(_number(value) + unit)
                    edit.setProperty("fw_callout_shown", edit.text())
            label.show()
            edit.show()
            self.setters.append((unit, setter))
        for label, edit in self.rows[len(rows):]:
            # A hidden editor can retain focus. Force the next binding to
            # display its own value even when the label and unit match.
            edit.setProperty("fw_callout_unit", None)
            label.hide()
            edit.hide()
        self.unit = rows[0][2] if rows else "mm"
        self.anchor = anchor
        self._fit_rows()
        self.place()

    def _fit_rows(self):
        # Reserve the whole formatted number, unit and line-edit margins.
        # Use one width so the two chamfer entries finish at the same edge.
        active = self.rows[:len(self.setters)]
        width = max((edit.fontMetrics().horizontalAdvance(edit.text()) + 16
                     for _, edit in active), default=0)
        for _, edit in active:
            edit.setFixedWidth(max(64, width))
        self.adjustSize()

    @staticmethod
    def take_pending(editors):
        """Read the active viewport edit before the feature transaction ends."""
        for c in editors:
            if not alive(c) or not c.isVisible() or c.anchor is None:
                continue
            for i, (_, edit) in enumerate(c.rows):
                if edit.isVisible() and edit.isEnabled() and edit.isModified():
                    c._typed_now(i)
                    if alive(edit) and edit.isModified():
                        edit.setFocus()
                        edit.selectAll()
                        return False
                    # Another row can still contain an earlier rejected edit.
                    if not alive(c):
                        break
        return True

    def _typed(self, n=0):
        try:
            self._typed_now(n)
        except RuntimeError as _fw_err:
            # latepick050: the box lost focus after its page closed (the callout outlives the page): nothing to set
            _fw_log("filletpm.py:typed-late", _fw_err)

    def _typed_now(self, n=0):
        if n >= len(self.setters):
            return
        unit, setter = self.setters[n]
        edit = self.rows[n][1]
        if not edit.isModified() and edit.text() == edit.property("fw_callout_shown"):
            return
        if unit == "mm":
            value = _LengthSpin._parse_length(edit.text(), edit._shown_unit)
        else:
            # Chamfer labels degrees as deg, Draft as °. Let the quantity
            # parser check dimensions before taking the numeric result.
            from . import pmvalues
            try:
                if unit in ("", "%"):
                    # Pattern counts and variable fillet positions are
                    # dimensionless. P is displayed in percentage points.
                    text = edit.text().strip()
                    if unit == "%" and text.endswith("%"):
                        text = text[:-1].rstrip()
                    if "%" in text:
                        return
                    quantity = pmvalues._quantity(text)
                    if quantity.Unit != App.Units.Unit():
                        return
                    value = float(quantity.Value)
                    # Instance setters round into a Qt signed int.
                    if not unit and not -2147483648 <= value <= 2147483647:
                        return
                else:
                    value = pmvalues.evaluate(edit.text(), "deg")
            except (ValueError, OverflowError):
                value = None
        check = getattr(self.panel, "_callout_range", None)
        if check is not None:
            reason = check(unit, value)
            self._flag_input(edit, reason)
            if reason:
                edit.setModified(True)
                return
        if value is not None and math.isfinite(value):
            # A setter can synchronously refresh this row or move focus.
            # Consume this edit first so editingFinished cannot replay it.
            edit.setProperty("fw_callout_shown", edit.text())
            edit.setModified(False)
            if unit == "mm":
                self._show_length(edit, value, self._length_unit())
                self._fit_rows()
            elif unit in ("deg", "°"):
                self._show_angle(edit, value, unit)
                self._fit_rows()
            setter(value)

    def _free_slot(self, left, top, x, y, w, h):
        # Earlier rows have priority, independent of timer and stacking order.
        # Each row has already recorded its bounds on this timer tick.
        # Avoid querying Qt again for every pair of controls.
        occupied = [c._placed_rect for c in self._prior_callouts
                    if c._placed_rect is not None and c.anchor is not None]
        width, height = self.width(), self.height()
        key = (left, top, x, y, w, h, width, height, occupied)
        if getattr(self, "_slot_key", None) == key:
            return self._slot
        # During a pan the pick and all preceding rows can translate
        # together. Reuse the offset only if neither viewport boundary
        # could have removed or added a closer slot in either frame.
        margin = min(left, top, w - width - left, h - height - top)
        relative = (x - left, y - top, width, height,
                    [(a - left, b - top, c, d) for a, b, c, d in occupied])
        if getattr(self, "_relative_key", None) == relative and margin > self._slot_radius:
            dx, dy = self._slot_offset
            self._slot_key, self._slot = key, (left + dx, top + dy)
            return self._slot
        best, score = (left, top), float("inf")
        # Sweep the gaps in each column, preferring the side nearest the pick.
        columns = [left, x - width - 12, x + 12, 0, w - width]
        for a, _, c, _ in occupied:
            columns.extend((a + c + 4, a - width - 4))
        for col in dict.fromkeys(columns):
            if col < 0 or col + width > w or (col - left)**2 >= score:
                continue
            spans = [(b - 4, b + d + 4) for a, b, c, d in occupied
                     if col < a + c + 4 and col + width + 4 > a]
            if col <= x < col + width:
                spans.append((y - 2, y + 3))
            start = 0
            for end, after in sorted(spans) + [(h, h)]:
                if end - start >= height:
                    row = min(max(top, start), end - height)
                    cost = (col - left)**2 + (row - top)**2
                    if cost < score:
                        best, score = (col, row), cost
                start = max(start, after)
        self._slot_radius = math.sqrt(score)
        self._relative_key = relative if margin > self._slot_radius else None
        self._slot_offset = best[0] - left, best[1] - top
        self._slot_key, self._slot = key, best
        return best

    def hideEvent(self, event):
        if alive(self._leader):
            self._leader.hide()
        if self._second is not None and alive(self._second):
            self._second.hide()
        if self._grip is not None and alive(self._grip):
            self._grip.hide()
        self._placed_rect = None
        super().hideEvent(event)

    def place(self):
        if self.anchor is None or not alive(self):
            self.hide()
            return
        try:
            view = Gui.ActiveDocument.ActiveView
            part = getattr(self.panel, "base", None) or getattr(self.panel, "obj", None)
            x, y = on_screen(view, part, self.anchor)
        except Exception:
            self.hide()
            return
        parent = self.parentWidget()
        ratio = parent.devicePixelRatioF() if hasattr(parent, "devicePixelRatioF") else 1.0
        x, y = x / ratio, parent.height() - y / ratio
        w, h = parent.width(), parent.height()
        if not (0 <= x <= w and 0 <= y <= h):
            self.hide()
            return
        # Flip to the other side of a pick near the viewport border.
        left = x + 12 if x + 12 + self.width() <= w else x - 12 - self.width()
        top = y + 10 if y + 10 + self.height() <= h else y - 10 - self.height()
        left = max(0, min(int(left), w - self.width()))
        top = max(0, min(int(top), h - self.height()))
        center = getattr(self, "_group_center", None)
        if center is not None and x >= 12 + self.width():
            try:
                if x < on_screen(view, part, center)[0] / ratio:
                    left = int(x - 12 - self.width())
            except Exception:
                pass
        if (len(self.setters) == 2 and h >= 2 * (62 + self.height())
                and self.setters[1][0] == "deg"):
            # Keep the two-row Chamfer callout above the selection toolbar.
            gap = 62
            top = int(y - gap - self.height() if y >= gap + self.height() else y + gap)
        rims = None
        if self.bevel_limits and len(self.setters) == 2:
            try:
                projected = [on_screen(view, part, p) for p in self.bevel_limits]
                pts = [QtCore.QPoint(round(u/ratio), round(h-v/ratio)) for u, v in projected]
                if (all(parent.rect().contains(p) for p in pts)
                        and (pts[0]-pts[1]).manhattanLength() >= 8):
                    rims = sorted(pts, key=lambda p: (p.x(), p.y()))
                    above = min(p.y() for p in pts) - self.height() - 30
                    below = max(p.y() for p in pts) + 30
                    if above >= 0:
                        top = min(top, above)
                    elif below + self.height() <= h:
                        top = max(top, below)
            except Exception as error:
                _fw_log("filletpm.py:bevel projection", error)
        if self._prior_callouts:
            left, top = self._free_slot(left, top, int(x), int(y), w, h)
        self.move(left, top)
        if not self.isVisible():
            self.show()
            self.raise_()
        self._placed_rect = self.geometry().getRect() if self.isVisible() else None
        if self.isVisible() and rims and not any(self.geometry().contains(p) for p in rims):
            if self._second is None:
                self._second = _CalloutLeader(self)
            self._leader.connect_pick(rims[0], self.geometry(), -16)
            self._second.connect_pick(rims[1], self.geometry(), 16)
            if self._grip is None:
                self._grip = _ChamferDistanceGrip(self)
            self._grip.place(QtCore.QPoint(round(x), round(y)), rims, self.geometry())
        else:
            if self._grip is not None:
                self._grip.hide()
            if self._second is not None:
                self._second.hide()
            if self.isVisible():
                self._leader.connect_pick(QtCore.QPoint(round(x), round(y)), self.geometry())


def _number(value):
    text = ("%.2f" % value).rstrip("0").rstrip(".")
    return text or "0"


def _view_widget():
    """The 3D view's drawing widget (the QGraphicsView's viewport) of the active document."""
    mdi = Gui.getMainWindow().findChild(QtWidgets.QMdiArea)
    sub = mdi.activeSubWindow() if mdi is not None else None
    for root in ([sub.widget()] if sub is not None else []) + [Gui.getMainWindow()]:
        for w in root.findChildren(QtWidgets.QGraphicsView):
            if w.isVisible():
                return w.viewport()
    return None


# --------------------------------------------------------------------------- page parts
def _box(title, collapsed=False, bare=False):
    """One task box. bare: no title row (SolidWorks' Manual | FilletXpert tabs sit right
    under the check and cross, outside any group)."""
    w = QtWidgets.QWidget()
    w.setWindowTitle(title)
    w.setProperty("swstyle_pm_collapsed", collapsed)
    w.setProperty("swstyle_pm_bare", bare)
    QtWidgets.QVBoxLayout(w)
    return w


def box_visible(w, on):
    """Show or hide a page box with its task box frame and title row: hiding only the inner
    widget left the empty headers (FilletXpert, Change ...) on the Manual tab."""
    try:
        w.setVisible(on)
        g = w.parentWidget()
        while g is not None and not g.inherits("QSint::ActionGroup"):
            g = g.parentWidget()
        # isHidden, not isVisible: before the panel is first shown nothing is "visible", and the
        # frame was left on (PC run20: FilletXpert, Change ... headers on the Manual tab)
        if g is not None and g.isHidden() == on:
            g.setVisible(on)
    except RuntimeError as _fw_err:
        _fw_log("filletpm.py:647", _fw_err)


def name_headers(form):
    """Each task box header gets objectName "SWBoxHeader_<title>" (spaces as _), its fold button
    "SWBoxFold_<title>": checks that click like a person find them by name."""
    for w in form:
        try:
            title = (w.windowTitle() or "").replace(" ", "_")
            box = w
            while box is not None and not box.inherits("QSint::ActionGroup"):
                box = box.parentWidget()
            if box is None or not title:
                continue
            for header in box.findChildren(QtWidgets.QWidget):
                if header.inherits("QSint::TaskHeader"):
                    header.setObjectName("SWBoxHeader_" + title)
                    for b in header.findChildren(QtWidgets.QAbstractButton):
                        b.setObjectName("SWBoxFold_" + title)
                        break
                    break
        except RuntimeError:
            continue


def collapse_boxes(form):
    """Folds the boxes SolidWorks shows folded (Setback Parameters, Multi-thickness Settings):
    a click on the fold button of their task box header. A box the user left open on this
    page stays open (SolidWorks keeps each PropertyManager's folds)."""
    for w in form:
        try:
            folded, bare = w.property("swstyle_pm_collapsed"), w.property("swstyle_pm_bare")
            if not folded and not bare:
                continue
            box = w
            while box is not None and not box.inherits("QSint::ActionGroup"):
                box = box.parentWidget()
            if box is None:
                continue
            if folded and not bare and _left_open(box, w.windowTitle()):
                continue
            for header in box.findChildren(QtWidgets.QWidget):
                if not header.inherits("QSint::TaskHeader"):
                    continue
                if bare:
                    header.hide()
                    # fillettypes-1121: the group frame kept the height it had with the header (a 30 px
                    # gap above Manual | FilletXpert); it takes the bar's own height
                    frame = w.parentWidget()
                    if frame is not None and w.maximumHeight() < 200:
                        m = frame.layout().contentsMargins() if frame.layout() is not None else QtCore.QMargins()
                        frame.setFixedHeight(w.maximumHeight() + m.top() + m.bottom())
                        box.setFixedHeight(w.maximumHeight() + m.top() + m.bottom() + 1)    # + the 1 px top line
                    break
                if w.isHidden() or not w.isVisibleTo(box):
                    break       # folded already: the fold button toggles
                for b in header.findChildren(QtWidgets.QAbstractButton):
                    b.click()
                    break
                break
        except RuntimeError:
            continue


def _left_open(group, title):
    """The fold memory (propertymanager) says the user left this page's box open."""
    try:
        from . import propertymanager
        view = group.parentWidget()
        while view is not None and not view.inherits("Gui::TaskView::TaskView"):
            view = view.parentWidget()
        if view is None:
            return False
        return propertymanager.FOLDS.get((propertymanager._title(view)[0], title)) is True
    except Exception as _fw_err:
        _fw_log("filletpm.py:left_open", _fw_err)
        return False


def _greyed(widget, why=NOT_YET):
    widget.setEnabled(False)
    widget.setToolTip(why)
    return widget


FILLET_DRAWN = ("FEATURES_FILLET", "FEATURES_VARIABLE_FILLET", "FEATURES_FACE_FILLET", "FEATURES_FULL_ROUND_FILLET")
_drawn_cache = {}


def _fillet_type_icon(family):
    """pkg249: the four Fillet Type buttons drawn as shaded parts, each showing its fillet (the pack
    has one Fillet picture only, so all four looked the same). Our own drawings."""
    if family in _drawn_cache:
        return _drawn_cache[family]
    icon = QtGui.QIcon()
    for size in (24, 48):
        pm = QtGui.QPixmap(size, size)
        pm.fill(QtCore.Qt.transparent)
        p = QtGui.QPainter(pm)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.scale(size / 24.0, size / 24.0)
        top, side, front = QtGui.QColor("#c9d3de"), QtGui.QColor("#8a99ab"), QtGui.QColor("#a9b7c7")
        red = QtGui.QColor("#e0522f")
        p.setPen(QtGui.QPen(QtGui.QColor("#3c4652"), 0.8))
        path = QtGui.QPainterPath

        def poly(points, color):
            p.setBrush(color)
            p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(x, y) for x, y in points]))
        if family == "FEATURES_FULL_ROUND_FILLET":
            # a rib whose top is one round from side to side
            poly([(4, 20), (14, 20), (20, 16), (20, 10), (10, 10), (4, 14)], side)
            poly([(4, 14), (4, 20), (14, 20), (14, 14)], front)
            r = path(); r.moveTo(4, 14); r.cubicTo(4, 6, 14, 6, 14, 14); r.lineTo(4, 14)
            p.setBrush(red); p.drawPath(r)
            r2 = path(); r2.moveTo(4, 14); r2.cubicTo(4, 7, 14, 7, 14, 14); r2.lineTo(20, 10); r2.cubicTo(20, 3, 10, 3, 10, 10); r2.closeSubpath()
            p.setBrush(QtGui.QColor("#f08a6c")); p.drawPath(r2)
        else:
            # an L-block with the round between its top and its upright
            poly([(3, 21), (15, 21), (21, 17), (21, 13), (9, 13), (3, 17)], side)
            poly([(3, 17), (3, 21), (15, 21), (15, 17)], front)
            poly([(9, 13), (21, 13), (21, 4), (17, 4), (9, 4)], side)
            poly([(9, 4), (9, 13), (13, 13), (13, 4)], top)
            r = path()
            if family == "FEATURES_VARIABLE_FILLET":       # the round grows along the edge
                r.moveTo(13, 12); r.quadTo(13, 13, 14, 13); r.lineTo(21, 9); r.quadTo(17, 9, 17, 5); r.closeSubpath()
            elif family == "FEATURES_FACE_FILLET":          # a wide blend between two faces
                r.moveTo(9, 9); r.quadTo(9, 15, 15, 15); r.lineTo(21, 11); r.quadTo(15, 11, 15, 5); r.closeSubpath()
            else:                                           # constant size: the same round all along
                r.moveTo(13, 11); r.quadTo(13, 13, 15, 13); r.lineTo(21, 9); r.quadTo(19, 9, 19, 7); r.closeSubpath()
            p.setBrush(red); p.drawPath(r)
        p.end()
        icon.addPixmap(pm)
    _drawn_cache[family] = icon
    return icon


CHAMFER_DRAWN = ("FEATURES_CHAMFER", "FEATURES_CHAMFER_DISTANCE", "FEATURES_CHAMFER_VERTEX",
                 "FEATURES_CHAMFER_OFFSET_FACE", "FEATURES_CHAMFER_FACE_FACE")


def _chamfer_type_icon(family):
    """The five Chamfer Type buttons when no icon pack has them (a buttons of "..." before): a block, its bevel
    red, each type's own mark. Our own drawings, in the Fillet Type pictures' style."""
    key = "drawn:" + family
    if key in _drawn_cache:
        return _drawn_cache[key]
    icon = QtGui.QIcon()
    for size in (24, 48):
        pm = QtGui.QPixmap(size, size)
        pm.fill(QtCore.Qt.transparent)
        p = QtGui.QPainter(pm)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.scale(size / 24.0, size / 24.0)
        top, side, front = QtGui.QColor("#c9d3de"), QtGui.QColor("#8a99ab"), QtGui.QColor("#a9b7c7")
        red, dim = QtGui.QColor("#e0522f"), QtGui.QColor("#2f6fc4")
        p.setPen(QtGui.QPen(QtGui.QColor("#3c4652"), 0.8))

        def poly(points, color):
            p.setBrush(color)
            p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(x, y) for x, y in points]))

        def line(x0, y0, x1, y1, color, w=1.0, dash=False):
            pen = QtGui.QPen(color, w)
            if dash:
                pen.setStyle(QtCore.Qt.DashLine)
            p.setPen(pen)
            p.drawLine(QtCore.QPointF(x0, y0), QtCore.QPointF(x1, y1))
            p.setPen(QtGui.QPen(QtGui.QColor("#3c4652"), 0.8))
        if family == "FEATURES_CHAMFER_VERTEX":
            # a block with its top corner cut off by a small triangle
            poly([(3, 9), (3, 21), (15, 21), (15, 12), (12, 9)], front)
            poly([(15, 12), (15, 21), (21, 17), (21, 5), (18, 5)], side)
            poly([(3, 9), (9, 5), (18, 5), (12, 9)], top)
            poly([(12, 9), (18, 5), (15, 12)], red)
        elif family == "FEATURES_CHAMFER_FACE_FACE":
            # an L-block, the bevel between its two inside faces
            poly([(3, 21), (15, 21), (21, 17), (21, 13), (9, 13), (3, 17)], side)
            poly([(3, 17), (3, 21), (15, 21), (15, 17)], front)
            poly([(9, 13), (21, 13), (21, 4), (17, 4), (9, 4)], side)
            poly([(9, 4), (9, 13), (13, 13), (13, 4)], top)
            poly([(13, 9), (17, 13), (21, 9), (17, 5)], red)
        else:
            # a block, its front top edge bevelled
            poly([(3, 12), (3, 21), (15, 21), (15, 12), (12, 9), (6, 9)], front)
            poly([(15, 12), (15, 21), (21, 17), (21, 8)], side)
            poly([(6, 9), (12, 5), (18, 5), (12, 9)], top)
            poly([(12, 9), (18, 5), (21, 8), (15, 12)], red)
            if family == "FEATURES_CHAMFER":                # Angle Distance: a distance and an angle arc
                line(16, 14, 22, 10, dim)
                p.setPen(QtGui.QPen(dim, 1.0))
                p.setBrush(QtCore.Qt.NoBrush)
                p.drawArc(QtCore.QRectF(11, 5, 8, 8), 200 * 16, 70 * 16)
            elif family == "FEATURES_CHAMFER_DISTANCE":     # Distance Distance: two distances
                line(16, 14, 22, 10, dim)
                line(11, 3, 17, 3, dim)
            else:                                           # Offset Face: the faces moved in (dashed)
                line(3, 14, 15, 14, dim, dash=True)
                line(17, 5, 17, 13, dim, dash=True)
        p.end()
        icon.addPixmap(pm)
    _drawn_cache[key] = icon
    return icon


def _icon_button(parent, name, tip, family):
    from . import icons
    b = QtWidgets.QToolButton(parent)
    b.setObjectName(name)
    b.setToolTip(tip)
    b.setCheckable(True)
    b.setAutoRaise(True)
    icon = icons.family(family)       # icons-exact-1122: the pack's picture first; ours only for a type it has none for
    if icon.isNull() and family in FILLET_DRAWN:
        icon = _fillet_type_icon(family)
    if icon.isNull() and family in CHAMFER_DRAWN:
        icon = _chamfer_type_icon(family)     # no pack picture: ours (all five, so each shows its own type)
    if icon.isNull() and family != "FEATURES_FILLET":
        icon = icons.family("FEATURES_CHAMFER" if "CHAMFER" in family else "FEATURES_FILLET")
    if icon.isNull():
        b.setText(tip.split()[0])
    else:
        b.setIcon(icon)
        b.setIconSize(QtCore.QSize(24, 24))
    b.setFixedSize(34, 34)
    b.setProperty("fw_type_tile", True)
    try:
        from . import style
        if style.dark():
            # SolidWorks' dark look: light text, the checked one a dark blue tile with a light blue
            # line (the Light colours drew blue text on blue here, PM dark audit)
            b.setStyleSheet(DARK_TOGGLE)
        else:
            b.setStyleSheet(LIGHT_TOGGLE)
    except Exception as _fw_err:
        _fw_log("filletpm.py:782", _fw_err)
    return b


# fillettypes-1121 (desktop recording 2026-10-25): the type buttons are framed tiles set
# side by side, the pressed one filled; a greyed one has no frame
DARK_TOGGLE = ("QToolButton { color: #e8e8e8; background: #3a3a3a; border: 1px solid #626262;"
               " border-radius: 0px; }"
               " QToolButton:hover { background: #4a4a4a; border-color: #6a6a6a; }"
               " QToolButton:checked, QToolButton:pressed { color: #ffffff; background: #2f4f78;"
               " border-color: #6aa6e8; }"
               " QToolButton:disabled { color: #8a8a8a; background: transparent; border-color: transparent; }")
LIGHT_TOGGLE = ("QToolButton { color: #1e1e1e; background: #ffffff; border: 1px solid #a9a9a9; border-radius: 0px; }"
                " QToolButton:hover { background: #e5f1fb; border-color: #7eb4ea; }"
                " QToolButton:checked, QToolButton:pressed { background: #bdbdbd; border-color: #8c8c8c; }"
                " QToolButton:disabled { color: #9a9a9a; background: transparent; border-color: transparent; }")


def _xpert_title(tabs, index):
    """SolidWorks titles the page after the tab: "FilletXpert" / "DraftXpert" on the Xpert tab, the
    Manual title (Fillet, Draft1) back on Manual (swreads-1119/pm-heights-1120 filletxpert, draftxpert)."""
    try:
        page = tabs
        while page is not None and not page.property("swstyle_pm_title"):
            page = page.parentWidget()
        if page is None:
            return
        manual = page.property("fw_manual_title") or page.property("swstyle_pm_title")
        page.setProperty("fw_manual_title", manual)
        page.setProperty("swstyle_pm_title", tabs.tabText(index) if index == 1 else manual)
    except Exception as _fw_err:
        _fw_log("filletpm.py:xpert-title", _fw_err)


def _xpert_tabs(tabs):
    """Manual | FilletXpert (DraftXpert): two joined buttons centred under the check and cross, the
    current one pressed (fillettypes-1121, desktop recording 2026-10-25)."""
    try:
        from . import style
        dark = style.dark()
    except Exception:
        dark = False
    line, back, down, text = (("#626262", "#3a3a3a", "#2f4f78", "#e8e8e8") if dark else
                              ("#9a9a9a", "#f4f4f4", "#c3cfdf", "#1e1e1e"))
    tabs.setStyleSheet(
        "QTabBar::tab { color: %s; background: %s; border: 1px solid %s; padding: 2px 6px; margin: 0px;"
        " min-width: 0px; } QTabBar::tab:selected { background: %s; } QTabBar::tab:!selected { border-left: 0px; }"
        " QTabBar::tab:first:!selected { border-left: 1px solid %s; }"
        " QTabBar::tab:selected:!first { border-left: 0px; }" % (text, back, line, down, line))
    tabs.setProperty("fw_xpert_tabs", True)
    tabs.currentChanged.connect(lambda index, tabs=tabs: _xpert_title(tabs, index))
    bar = tabs.parentWidget()
    if bar is not None:
        bar.setFixedHeight(tabs.sizeHint().height() + 8)     # right under the check and cross, no gap


def _fw_retyped(spin):
    """True when the field's text is not what its value shows: a number typed and not taken yet.
    An untouched field is left alone (taking its rounded text again moved linked values: Flex's
    Radius 26.74 turned a typed Angle back to 89.99)."""
    try:
        return spin.text() != spin.prefix() + spin.textFromValue(spin.value()) + spin.suffix()
    except Exception:
        return True


class _SizeSpin(QtWidgets.QDoubleSpinBox):
    """Validate typed sizes before Qt restores a previous value on focus loss."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._typed_size = False
        self.lineEdit().textEdited.connect(self._mark_size)
        self.editingFinished.connect(self._clear_size)

    def _mark_size(self, text):
        self._typed_size = True
        if self.property("swInvalid"):
            self._valid_entry(text)

    def _clear_size(self):
        self._typed_size = False

    def _redisplay(self, places):
        # The text and its precision must change together. Otherwise
        # Enter can interpret an old rounded display as a new size.
        from . import pmvalues
        self._display_places = places
        edit = self.lineEdit()
        select = edit.hasSelectedText() and edit.selectedText() == edit.text()
        prefix = pmvalues.MARK if edit.text().startswith(pmvalues.MARK) else ""
        edit.setText(prefix + self.textFromValue(self.value()))
        if select:
            self.selectAll()

    def _valid_entry(self, text=None):
        """Validate before focus loss or OK can restore or clamp bad input."""
        from . import pmmessage, pmvalues
        if text is None:
            if not self._typed_size and not _fw_retyped(self):
                return True
            text = self.text()
            if not self.lineEdit().isModified() and text.startswith(pmvalues.MARK):
                return True       # a linked result
        value = self.parse(text)
        problem = (pmvalues._range_text(self, value) if value is not None else
                   self._invalid_example)
        if problem:
            pmmessage.invalid(self, problem)
            return False
        if self.property("swInvalid"):
            pmmessage.valid(self)
        return True

    def showEvent(self, event):
        if self.property("fw_validate_hidden") and self.lineEdit().isModified() and not self._valid_entry():
            return
        super().showEvent(event)

    def hideEvent(self, event):
        # An inactive Rules tab is still part of the settings being saved.
        if self.property("fw_validate_hidden") and not self._valid_entry():
            return
        super().hideEvent(event)

    def focusOutEvent(self, event):
        if (self.isVisible() or self.property("fw_validate_hidden")) and not self._valid_entry():
            return
        super().focusOutEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter) and not self._valid_entry():
            self.selectAll()
            event.accept()
            return
        super().keyPressEvent(event)

    def interpretText(self):
        # The green check and the Enter shortcut both pre-read dock fields.
        if self._valid_entry():
            super().interpretText()
            self._clear_size()

    def valueFromText(self, text):
        # Enter can reparse a rounded display (10 mm shown as 0.39in).
        if not self._typed_size and text.strip() == self.textFromValue(self.value()):
            return self.value()
        v = self.parse(text)
        return self.value() if v is None else v

    def validate(self, text, pos):
        from PySide import QtGui
        if self.parse(text) is not None:
            return (QtGui.QValidator.Acceptable, text, pos)
        return (QtGui.QValidator.Intermediate, text, pos)

    def fixup(self, text):
        self._typed_size = False
        return self.textFromValue(self.value())


class _LengthSpin(_SizeSpin):
    """A length field in the document's units, as SolidWorks shows them (0.13in in an IPS part,
    tester run05): value() and setValue() stay in mm; the text is FreeCAD's user string for the
    active document's unit system, and typed text may carry any unit (0.125, 0.125in, 3mm).
    The value keeps 6 decimals, so 0.125in is not cut to 0.12."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._length_doc = App.ActiveDocument
        self._display_unit = self._unit()
        self._display_places = self._decimals(self._length_doc)
        self.setProperty("fw_length_factor", self._display_unit[0])
        self.setDecimals(6)

    _invalid_example = "Enter a length, for example 12.7 mm."

    def _mark_size(self, text):
        replacement = getattr(self, "_replacement_unit", None)
        if replacement is not None:
            self._display_unit = replacement
            self.setProperty("fw_length_factor", replacement[0])
            self._replacement_unit = None
        super()._mark_size(text)

    def _clear_size(self):
        super()._clear_size()
        self._refresh_document_units()

    def _refresh_document_units(self, active=None, active_unit=None, precision=None):
        from . import pmlength
        owner = self._length_doc
        if owner is None:
            new = self._unit()
        else:
            symbol, factor = (active_unit if owner is active and active_unit is not None
                              else pmlength.unit(owner))
            new = factor, symbol
        places = pmlength._places(owner, "length", precision)
        if new == self._display_unit and places == self._display_places:
            self._replacement_unit = None
            return
        if new == getattr(self, "_replacement_unit", None) and self.lineEdit().isModified():
            return
        self._replacement_unit = None
        # An unfinished number belongs to the unit visible when typing
        # began. Qt will confirm it before editingFinished refreshes us.
        if self.lineEdit().isModified() and self._typed_size:
            if not self._valid_entry():
                # A rejected 0.0001 mm must not become a valid 0.0001 in
                # solely because the document changed units.
                self._replacement_unit = new
                return
            if self.hasFocus():
                return
        self._display_unit = new
        self.setProperty("fw_length_factor", new[0])
        self._redisplay(places)

    @staticmethod
    def _unit():
        """(factor to mm, unit text) of the document's length unit, as SolidWorks' unit system
        names it: inch in an Imperial part, mm in a metric one. FreeCAD's preferred unit for a
        small value is thou in the Imperial schema (tester run07: {39.37 thou}, and a typed 0.125
        read as thou), so the unit is the one FreeCAD picks for one inch."""
        try:
            if App.ActiveDocument is not None:
                from . import unitspage
                symbol, scale = unitspage.length_unit(App.ActiveDocument)
                return float(scale), symbol
        except Exception as error:
            _fw_log("filletpm.py:document unit", error)
        try:
            text, factor, unit = App.Units.Quantity(25.4, App.Units.Length).getUserPreferred()
            factor = float(factor) or 1.0
            if "'" in text and '"' in text:           # feet and inches together: use inches
                return 25.4, "in"
            unit = {'"': "in", "'": "ft"}.get(unit.strip(), unit.strip())
            return factor, unit or "mm"
        except Exception:
            return 1.0, "mm"

    @staticmethod
    def _decimals(doc=None):
        from . import pmlength
        return pmlength._places(doc, "length")

    @staticmethod
    def text_of(value, display_unit=None, box=None, places=None):
        """SolidWorks' way: the number in the document's unit, then the unit (0.125in, 10.00mm).
        The document's decimals, or more when the value needs them (0.125 is never 0.13)."""
        factor, unit = display_unit or _LengthSpin._unit()
        try:
            v = float(value) / factor
        except Exception:
            return "%.2fmm" % value
        if places is None:
            places = getattr(box, "_display_places", None)
        d = _LengthSpin._decimals() if places is None else places
        for extra in range(d, 7):
            if abs(round(v, extra) - v) < 1e-9:
                d = extra
                break
        from . import pmlength
        number = pmlength._shown(v, d)
        rounded = float(number) * factor
        outside = box is not None and (rounded < box.minimum() or rounded > box.maximum())
        if (v and not rounded) or outside:
            # The smallest legal edge radius (0.001 mm) read as zero
            # in inch and foot documents. Match the input range message.
            from . import pmvalues
            lower = rounded < box.minimum() if outside else v > 0
            return pmvalues._limit_text(float(value), factor, lower) + unit
        return number + unit

    @staticmethod
    def _parse_length(text, display_unit=None):
        """mm from typed text: a bare number is in the document's unit, else any length unit."""
        text = text.strip()
        if not text:
            return None
        from . import pmlength, pmvalues, unitbox
        factor, symbol = display_unit or _LengthSpin._unit()
        text = unitbox.length_text(text)
        if not text:
            return None
        simple = unitbox.parse_length(text, symbol, factor)
        if simple is not None:
            return simple
        try:
            q = pmvalues._quantity(pmlength.bare_terms(text, symbol))
            if q.Unit == App.Units.Length:
                value = float(q.Value)
            elif q.Unit == App.Units.Unit() and all(c in "0123456789.eE,+-*/^() " for c in text):
                value = float(q.Value) * factor
            else:
                return None
            return value if math.isfinite(value) else None
        except (ValueError, OverflowError):
            return None

    def textFromValue(self, value):
        return self.text_of(value, getattr(self, "_display_unit", None), self)

    def parse(self, text):
        return self._parse_length(text, getattr(self, "_display_unit", None))


class _ScalarSpin(_SizeSpin):
    """Dimensionless ratios and percentages, including conic fillet Rho."""
    _fw_scalar = True
    _invalid_example = "Enter a number without a length or angle unit."

    def __init__(self, suffix, digits, parent=None):
        self._mark = suffix.strip()
        self._places = digits
        super().__init__(parent)
        self.setDecimals(8)

    def textFromValue(self, value):
        whole, frac = ("%.8f" % value).split(".")
        frac = frac.rstrip("0").ljust(self._places, "0")
        text = whole + ("." + frac if frac else "")
        return text + (" " + self._mark if self._mark else "")

    def parse(self, text):
        from . import pmvalues
        text = text.strip()
        if self._mark and text.endswith(self._mark):
            text = text[:-len(self._mark)].rstrip()
        try:
            q = pmvalues._quantity(text)
            if q.Unit == App.Units.Unit() and math.isfinite(q.Value):
                return float(q.Value)
        except (ValueError, OverflowError):
            pass
        return None


class _AngleSpin(_SizeSpin):
    """Keep degrees in the model. Display the unit as part of the editable text."""
    _invalid_example = "Enter an angle, for example 45 deg."

    def __init__(self, parent=None):
        super().__init__(parent)
        self._angle_doc = App.ActiveDocument
        self._display_places = self._decimals()
        self.setProperty("fw_inline_angle", True)
        self.setDecimals(8)

    def _decimals(self):
        from . import pmlength
        return pmlength._places(self._angle_doc, "angle")

    def _refresh_document_units(self, active=None, active_unit=None, precision=None):
        from . import pmlength
        places = pmlength._places(self._angle_doc, "angle", precision)
        if places != self._display_places and not (self._typed_size and self.lineEdit().isModified()):
            self._redisplay(places)

    def _clear_size(self):
        super()._clear_size()
        self._refresh_document_units()

    def textFromValue(self, value):
        from . import pmlength
        places = getattr(self, "_display_places", 2)
        number = pmlength._shown(value, places)
        if (value and not float(number)) or not self.minimum() <= float(number) <= self.maximum():
            number = ("%.8f" % value).rstrip("0").rstrip(".")
        return number + "deg"

    @staticmethod
    def parse(text):
        from . import pmvalues
        try:
            value = pmvalues.evaluate(text, "deg")
            return value if math.isfinite(value) else None
        except (ValueError, OverflowError):
            return None


def _spin(parent, name, suffix, low, high, decimals=2):
    if suffix in ("mm", "°", "deg"):
        s = _LengthSpin(parent) if suffix == "mm" else _AngleSpin(parent)
        s.setObjectName(name)
        s.setRange(low, high)
        s.setKeyboardTracking(False)
        s.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        return s
    if name == "SWFilletRho":
        s = _ScalarSpin("", decimals, parent)
        s.setSingleStep(0.01)
    else:
        s = QtWidgets.QDoubleSpinBox(parent)
        s.setDecimals(decimals)
        s.setSuffix(suffix)
    s.setObjectName(name)
    s.setRange(low, high)
    s.setKeyboardTracking(False)
    s.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
    return s


class _ItemsList(QtWidgets.QListWidget):
    """The Items box: SolidWorks names (Edge<1>, Face<1>, the feature's name), light blue
    while it takes picks; right-click Clear Selections / Delete."""

    def __init__(self, panel, name):
        super().__init__()
        self.panel = panel
        self.setObjectName(name)
        self.setFixedHeight(56)            # SolidWorks' Items box is about 55 px at 1440x900 (read 16); the dot under it drags it taller
        self.setStyleSheet("QListWidget { background: %s; }" % PICK_BLUE)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)

    def _menu(self, pos):
        menu = QtWidgets.QMenu(self)
        clear = menu.addAction("Clear Selections")
        item = self.itemAt(pos)
        # the list is refilled by the preview while the menu is open, so the item goes: keep its row
        row = self.row(item) if item is not None else -1
        delete = menu.addAction("Delete") if item is not None else None
        chosen = menu.exec_(self.mapToGlobal(pos))
        if chosen is clear:
            self.panel.clear_items()
        elif delete is not None and chosen is delete and 0 <= row < len(self.panel.items):
            self.panel.remove_item(row)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Delete and self.currentRow() >= 0:
            self.panel.remove_item(self.currentRow())
            return
        super().keyPressEvent(event)


class _SetTwoList(_ItemsList):
    """Face Set 2 of a Face Face chamfer: its rows are the panel's items after Face Set 1's."""

    def __init__(self, panel, name):
        super().__init__(panel, name)
        self.setFixedHeight(42)

    def _menu(self, pos):
        menu = QtWidgets.QMenu(self)
        clear = menu.addAction("Clear Selections")
        item = self.itemAt(pos)
        delete = menu.addAction("Delete") if item is not None else None
        row = self.row(item) if item is not None else -1
        chosen = menu.exec_(self.mapToGlobal(pos))
        if chosen is clear:
            self.panel.items = self.panel.items[:self.panel.ff_split]
            self.panel.update()
        elif delete is not None and chosen is delete and row >= 0:
            self.panel.remove_item(self.panel.ff_split + row)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Delete and self.currentRow() >= 0:
            self.panel.remove_item(self.panel.ff_split + self.currentRow())
            return
        QtWidgets.QListWidget.keyPressEvent(self, event)


class _HoldList(_ItemsList):
    """The Hold Line box of a Face Face chamfer."""

    def __init__(self, panel, name):
        super().__init__(panel, name)
        self.setFixedHeight(42)

    def _menu(self, pos):
        menu = QtWidgets.QMenu(self)
        clear = menu.addAction("Clear Selections")
        if menu.exec_(self.mapToGlobal(pos)) is clear:
            self.panel.holds = []
            self.panel.update()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Delete and 0 <= self.currentRow() < len(self.panel.holds):
            del self.panel.holds[self.currentRow()]
            self.panel.update()
            return
        QtWidgets.QListWidget.keyPressEvent(self, event)


class _FaceSetClick(QtCore.QObject):
    """A click in Face Set 1 or Face Set 2 makes it the box the next face goes to (SolidWorks)."""

    def __init__(self, panel, n, widget):
        super().__init__(widget)
        self.panel, self.n = panel, n

    def eventFilter(self, watched, event):
        if not isinstance(event, QtCore.QEvent):
            return False
        try:
            if event.type() == QtCore.QEvent.MouseButtonPress and self.panel.mode() == "Face Face":
                self.panel.ff_set = self.n
                self.panel.active = "items"
                self.panel._fill()
        except Exception as _fw_err:
            _fw_log("filletpm.py:faceset", _fw_err)
        return False


class _ThroughEdges:
    """Geometry local to one open dress-up page. Never retain a camera or a screen point."""

    BATCH = 16
    MAX_SAMPLED = 4096  # keep fewer than 100,000 vectors even in very large parts

    def __init__(self, shape):
        self.shape = shape
        self.edges = shape.Edges
        self.points = {}
        self.boxes = {}

    def _corners(self, start, stop):
        if start not in self.boxes:
            try:
                box = App.BoundBox()
                for i in range(start, stop):
                    bound = self.edges[i].BoundBox
                    if not bound.isValid():
                        raise ValueError("invalid bounds")
                    box.add(bound)
                self.boxes[start] = [App.Vector(x, y, z)
                                     for x in (box.XMin, box.XMax)
                                     for y in (box.YMin, box.YMax)
                                     for z in (box.ZMin, box.ZMax)]
            except Exception:
                self.boxes[start] = []
        return self.boxes[start]

    def candidates(self, click, project, orthographic, reach):
        # An orthographic projection of a box stays inside the screen
        # rectangle of its eight corners. Perspective may cross the eye
        # plane, so always project the actual samples there.
        x, y = click[0], click[1]
        pad = reach + 2  # allow for the viewer rounding to pixels
        for start in range(0, len(self.edges), self.BATCH):
            stop = min(start + self.BATCH, len(self.edges))
            if orthographic:
                corners = self._corners(start, stop)
                if corners:
                    try:
                        pixels = [project(p) for p in corners]
                        if (all(p[0] < x - pad for p in pixels) or all(p[0] > x + pad for p in pixels) or
                                all(p[1] < y - pad for p in pixels) or all(p[1] > y + pad for p in pixels)):
                            continue
                    except Exception:
                        pass  # Unavailable bounds must never exclude a possible hit.
            for i in range(start, stop):
                pts = self.points.get(i)
                if pts is None:
                    try:
                        pts = self.edges[i].discretize(24)
                    except Exception:
                        continue
                    if len(self.points) < self.MAX_SAMPLED:
                        self.points[i] = pts
                if len(pts) >= 2:
                    yield i + 1, pts


def _seg_dist(p, a, b):
    """Screen distance from point p to segment ab (all (x, y))."""
    px, py = p[0], p[1]
    ax, ay, bx, by = a[0], a[1], b[0], b[1]
    dx, dy = bx - ax, by - ay
    L = dx * dx + dy * dy
    t = 0.0 if L < 1e-12 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / L))
    qx, qy = ax + t * dx, ay + t * dy
    return ((px - qx) ** 2 + (py - qy) ** 2) ** 0.5


# --------------------------------------------------------------------------- the pages
class DressUpPanel:
    """What Fillet and Chamfer share: the items, the feature, the preview, check and cross."""

    TYPE = None
    adopted = ""            # the body made around an imported solid for this page's new feature
    NUMBERED_TITLE = False  # pkg436: True where SolidWorks titles the new feature's PM with its name (Shell1)

    def _new_title(self, doc):
        """The PM title of a new feature: the feature's name-to-be where SolidWorks shows it, else TITLE."""
        if not self.NUMBERED_TITLE:
            return self.TITLE
        try:
            from . import naming
            return naming.next_label(doc, self.TITLE)
        except Exception as _fw_err:
            _fw_log("filletpm.py:new-title", _fw_err)
            return self.TITLE

    TITLE = None
    ICON = None
    ITEMS = None
    UNDO = None
    FACES_ONLY = False      # Shell and Draft take faces only
    UNIT = "mm"             # the callout's unit
    ASK_ALWAYS = False      # show what is missing even before the first pick

    def missing(self):
        """What must still be picked (shown above the first box), else None."""
        if not self.items and getattr(self, "_draft_hint", False):
            return "Select the edges or faces to fillet."
        return None if self.items else "Select items."

    def __init__(self, doc, body, picks=(), feature=None, values=None, transaction=True):
        self._vis_before = _shown_now(body)     # Cancel puts back what was shown (SolidWorks: Cancel changes nothing)
        global _current
        if self.TYPE != SHELL:
            _current = self
        self.doc, self.body = doc, body
        self.edit = feature                 # an existing feature being edited, else None
        self.feature = feature
        self._opened_as = (feature, keepover.as_opened(feature))
        self.items = []                     # base sub-element names ("Edge3", "Face2"), or "" = all edges
        self.ok = False
        self.closing = False
        self.converted = False
        if feature is not None:
            self.base = feature.Base[0] if feature.Base else feature.BaseFeature
            if getattr(feature, "UseAllEdges", False):
                self.items = [""]
            elif feature.Base:
                self.items = list(feature.Base[1])
        else:
            self.base = body.Tip
        self.before_tip = body.Tip
        self._body_before = None            # the Body's shape as the page opened, when it was up to date
        try:
            if self.TYPE in (SHELL, DRAFT) and "Touched" not in body.State \
                    and App.ParamGet(PARAMS_FW).GetBool("DressCancelNoRebuild", True):
                self._body_before = body.Shape
        except Exception as _fw_err:
            _fw_log("filletpm.py:body_before", _fw_err)
        if transaction and not App.getActiveTransaction():
            # the hidden scratch document the multi-radius, setback and offset fillets and chamfers
            # work in is made before this page's Undo step opens: a document made inside an open
            # step is what the Undo-step check flags (txnhook, offsetchamfer -> multiradius)
            try:
                from . import multiradius
                multiradius._scratch_doc()
            except Exception as _fw_err:
                _fw_log("filletpm.py:scratch-first", _fw_err)
        if self.TYPE == SHELL:
            self._views = []
            if not transaction:
                raise RuntimeError("Start Shell in a separate edit.")
            self._begin_shell_edit("Edit " + feature.Label if feature is not None else self.UNDO)
            _current = self
        elif transaction:
            doc.openTransaction("Edit " + feature.Label if feature is not None else self.UNDO)
        if feature is None and self.TYPE in (SHELL, DRAFT):
            from . import splitkeep
            picks = splitkeep.before_page(self, picks)      # the lines of a Split Line wait until this one is built
        self.form = self.make_boxes()
        first = self.form[0]
        first.setProperty("swstyle_pm_title", feature.Label if feature is not None else self._new_title(doc))
        first.setProperty("swstyle_pm_icon", self.ICON)
        # The tab row has a fixed height. Put errors inside the first
        # resizable section so the message cannot collapse beneath the tabs.
        host = self.form[1] if first.property("swstyle_pm_bare") and len(self.form) > 1 else first
        self.message = QtWidgets.QLabel("", host)
        self.message.setObjectName("SWDressUpMessage")
        self.message.setWordWrap(True)
        self.message.setStyleSheet("color: #c00000;")
        self.message.hide()
        host.layout().addWidget(self.message)
        self._repair_row(first)
        if values:
            self.take_values(values)
        self.start_with(picks)
        self.overlay = Overlay()
        view = _view_widget()
        self.callout = Callout(self, view) if view is not None else None
        self.strip = None
        if view is not None and hasattr(self, "toolbar_box"):
            from . import selectiontoolbar
            self.strip = selectiontoolbar.Strip(self, view)
        self._show_base()
        self._opening = True
        try:
            self.update()
        finally:
            self._opening = False
        if self.TYPE == SHELL and not self._shell_live():
            return
        Gui.Selection.clearSelection()
        Gui.Selection.addObserver(self)
        # FreeCAD can close the page without its check or cross (its "A dialog is already open"
        # Yes, a closed document): then nothing else would end this page (tester run11)
        first.destroyed.connect(self._form_gone)
        self._esc = _Escape(self)
        self._views = []
        # the task boxes exist only once the page is shown: fold boxes and hide the other tab's
        # frames then (a slow first show left them open on the PC, run20)
        self._when_shown(0)
        if view is not None:
            view.installEventFilter(self._esc)
            self._views.append(view)

    def start_with(self, picks):
        """The items picked before the command."""
        for obj, sub in picks:
            self._add(obj, sub)

    def _when_shown(self, tries):
        try:
            if not self.form:
                return      # latepick050: the page closed before it was shown (its form is gone)
            first = self.form[0]
            if self.closing or not alive(first) or getattr(self, "_shown_done", False):
                return
            # the page's first widget can sit in the PM title outside the task panel: wait for a
            # box of the panel itself to be on screen
            probe = self.form[1] if len(self.form) > 1 else first
            if tries == 0 and alive(probe):
                # the panel can come on screen late (a tab of the left pane shown later, a slow
                # PC): its first Show runs this too, whenever that is
                self._show_watch = _OnShow(probe, lambda: self._when_shown(-1))
            if tries >= 0 and not (alive(probe) and probe.isVisible()) and tries < 100:
                QtCore.QTimer.singleShot(50, lambda: self._when_shown(tries + 1))
                return
            if tries >= 0 and not (alive(probe) and probe.isVisible()):
                return      # never shown yet: its Show event does it
            self._shown_done = True
            name_headers(self.form)
            collapse_boxes(self.form)
            if getattr(self, "xpert", None) and hasattr(self, "tabs") and alive(self.tabs):
                index = self.tabs.currentIndex()
                if index == 0:
                    # the Manual tab the page opened on: its boxes only (the page is built already)
                    for w in self.manual:
                        box_visible(w, True)
                    for w in self.xpert:
                        box_visible(w, False)
                else:
                    self._tab(index)
            if hasattr(self, "_boxes_for_type"):
                self._boxes_for_type()      # Draft: the boxes of its type only
            QtCore.QTimer.singleShot(0, self._focus_value)
        except RuntimeError as _fw_err:
            _fw_log("filletpm.py:1058", _fw_err)

    # SolidWorks opens the page with the main value (radius, distance, thickness, angle) focused
    # and its text selected, so the first keystrokes replace it
    FOCUS = None

    def _focus_value(self):
        try:
            field = getattr(self, self.FOCUS, None) if self.FOCUS else None
            if field is None or self.closing or not alive(field) or not field.isVisible() or not field.isEnabled():
                return
            field.setFocus(QtCore.Qt.OtherFocusReason)
            field.selectAll()
        except RuntimeError as _fw_err:
            _fw_log("filletpm.py:1072", _fw_err)

    # --- what each page fills in
    def make_boxes(self):
        raise NotImplementedError

    def size(self):
        raise NotImplementedError

    def set_size(self, value):
        raise NotImplementedError

    def apply(self, f):
        raise NotImplementedError

    def take_values(self, values):
        pass

    def remember(self):
        pass

    # --- SolidWorks 2022+: Repair Missing References (Fillet and Chamfer)
    def _repair_row(self, box):
        self.repair_note = None
        if self.edit is None or self.edit.TypeId not in (FILLET, CHAMFER):
            return
        from . import dressrepair
        try:
            gone = dressrepair.missing(self.edit, self.base, [s for s in self.items if s])
        except Exception:
            gone = []
        if not gone:
            return
        row = QtWidgets.QWidget(box)
        row.setObjectName("SWDressUpRepairRow")
        lay = QtWidgets.QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        self.repair_note = QtWidgets.QLabel("Missing references: %s" % ", ".join(gone), row)
        self.repair_note.setObjectName("SWDressUpMissing")
        self.repair_note.setWordWrap(True)
        self.repair_note.setStyleSheet("color: #c00000;")
        self.repair_button = QtWidgets.QPushButton("Repair", row)
        self.repair_button.setObjectName("SWDressUpRepair")
        self.repair_button.setToolTip("Replace each missing edge or face by the one now in its place")
        self.repair_button.clicked.connect(self.repair_references)
        lay.addWidget(self.repair_note, 1)
        lay.addWidget(self.repair_button)
        box.layout().addWidget(row)
        self.repair_row = row

    def repair_references(self):
        from . import dressrepair
        old = [s for s in self.items if s]
        new, unmatched = dressrepair.repair(self.edit, self.base, old)
        self.items = new
        try:
            dressrepair.remap_stored(self.edit, old, new)
        except Exception as _fw_err:
            _fw_log("filletpm.py:1130", _fw_err)
        self._fill()
        self.update()
        if unmatched:
            self.repair_note.setText("No match found for: %s. Pick them again." % ", ".join(unmatched))
        else:
            self.repair_row.hide()
        return new, unmatched

    # --- visibility: the base is shown (picks land on it), the feature is drawn as the preview
    def _show_base(self):
        try:
            for f in _features(self.body):
                if f is not self.base and f.ViewObject.Visibility:
                    f.ViewObject.Visibility = False
            if self.base is not None:
                self.base.ViewObject.Visibility = True
        except Exception as _fw_err:
            _fw_log("filletpm.py:1148", _fw_err)

    def _restore(self):
        try:
            tip = self.body.Tip
            shown = _features(self.body)
            if tip is not None and tip not in shown:
                shown.append(tip)       # FreeWorks' own features (FeaturePython) have no AddSubShape
            for f in shown:
                want = f is tip
                if f.ViewObject.Visibility != want:
                    if want:
                        from . import quickmesh
                        quickmesh.show(f)       # its mesh is made now: the quick way for a plate of holes
                    else:
                        f.ViewObject.Visibility = False
        except Exception as _fw_err:
            _fw_log("filletpm.py:1161", _fw_err)

    def _cancel_rebuild(self):
        """Cancel's rebuild. The previews rebuild only the feature, so with it gone the Body still has the
        shape it opened with: FreeCAD's mark on it is taken off instead of having it mesh the whole part
        again (7 s on an 806-face plate). Switch DressCancelNoRebuild."""
        try:
            before = getattr(self, "_body_before", None)
            if before is not None and "Touched" in self.body.State and self.body.Tip is self.before_tip \
                    and before.isSame(self.body.Shape) and not any("Touched" in o.State for o in self.body.Group):
                self.body.purgeTouched()
        except Exception as _fw_err:
            _fw_log("filletpm.py:cancel_rebuild", _fw_err)
        self._taken_back = True     # what is rebuilt now is the step from before the page, not what the page asked for (seamturn)
        self._full = True       # no preview any more: a quick rebuild leaves Keep features and the rescue passes for OK, and
                                # the fillet that was there failed on Cancel
        from . import quickmesh
        with quickmesh.using(getattr(self.base, "Shape", None)):
            self.doc.recompute()

    # --- picks
    def addSelection(self, doc, name, sub, pnt):
        try:
            # (a part edited in an assembly is a file of its own: the click names that one, self.doc is the assembly)
            if current() is not self or self.closing or doc not in (self.doc.Name, self.base.Document.Name):
                return
            obj = App.getDocument(doc).getObject(name)
        except Exception:
            return
        if obj is None:
            return
        QtCore.QTimer.singleShot(0, lambda: self._picked(obj, sub, pnt))

    # --- Select through faces (Fillet and Chamfer Options): a click on a face near an edge
    # hidden behind it takes that edge, as SolidWorks does with the option on
    def _through_box(self, parent):
        self.through = QtWidgets.QCheckBox("Select through faces", parent)
        self.through.setObjectName("SWSelectThroughFaces")
        self.through.setToolTip("Select through faces: a click picks an edge hidden behind the faces")
        self.through.setChecked(params().GetBool("SelectThroughFaces", False))
        self.through.toggled.connect(lambda on: params().SetBool("SelectThroughFaces", on))
        return self.through

    def _edge_through(self, obj, sub, pnt, reach=6.0):
        """The base's edge nearest the click on screen (hidden ones too), within reach pixels."""
        through = getattr(self, "through", None)
        if through is None or not through.isChecked() or pnt is None or not sub.startswith("Face"):
            return None
        if obj is not self.base and obj.TypeId != "PartDesign::Body" and obj not in _features(self.body):
            return None
        try:
            view = Gui.ActiveDocument.ActiveView
            click = viewpixel.on_screen(view, App.Vector(*pnt))
        except Exception:
            return None
        best, name = reach, None
        frame = shown_frame(self.base)
        project = lambda p: viewpixel.on_screen(view, frame.multVec(p))
        try:
            orthographic = view.getCameraType() == "Orthographic"
        except Exception:
            orthographic = False
        shape = self.base.Shape
        data = getattr(self, "_through_edges", None)
        if data is None or not data.shape.isEqual(shape):
            self._through_edges = data = _ThroughEdges(shape)
        x, y = click[0], click[1]
        for i, pts in data.candidates(click, project, orthographic, reach):
            a = project(pts[0])
            for point in pts[1:]:
                b = project(point)
                if not ((a[0] < x - best and b[0] < x - best) or (a[0] > x + best and b[0] > x + best) or
                        (a[1] < y - best and b[1] < y - best) or (a[1] > y + best and b[1] > y + best)):
                    d = _seg_dist(click, a, b)
                    if d < best:
                        best, name = d, "Edge%d" % i
                        if d == 0:
                            return name
                a = b
        return name

    def _corner_near(self, obj, sub, pnt, pixels=8):
        """Vertex chamfer takes corners only, like SolidWorks' vertex filter: a click a few pixels from a corner
        of the edge or face under it picks that corner. FreeCAD gives the edge or face there (features-430)."""
        try:
            shape = obj.Shape
            edge = shape.getElement(sub)
            view = Gui.ActiveDocument.ActiveView
            at = viewpixel.on_screen(view, App.Vector(*pnt))
            try:
                dpr = float(QtWidgets.QApplication.instance().devicePixelRatio() or 1.0)
            except Exception:
                dpr = 1.0
            best = None
            for v in edge.Vertexes:
                s = on_screen(view, obj, v.Point)
                d = ((s[0] - at[0]) ** 2 + (s[1] - at[1]) ** 2) ** 0.5
                if d <= pixels * dpr and (best is None or d < best[0]):
                    best = (d, v)
            if best is None:
                return None
            from .vertexchamfer import vertex_name
            return vertex_name(shape, best[1])
        except Exception as _fw_err:
            _fw_log("filletpm.py:_corner_near", _fw_err)
        return None

    def _picked(self, obj, sub, pnt=None):
        if self.closing:
            return
        try:
            obj.Name
        except ReferenceError:
            return              # a step of the preview that went while the click waited for its turn
        r_obj, r_sub = refplane.resolve(obj, sub or "")
        edge = self._edge_through(r_obj, r_sub or "", pnt)
        if edge is not None:
            obj, sub = self.base, edge
        elif r_sub and r_sub.startswith(("Edge", "Face")) and pnt is not None and getattr(self, "TYPE", None) == CHAMFER \
                and self.vertex_mode():
            vtx = self._corner_near(r_obj, r_sub, pnt)
            if vtx is not None:
                obj, sub = r_obj, vtx
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("filletpm.py:1221", _fw_err)
        if self.TYPE == FILLET and hasattr(self, "xpert_bar"):
            from . import filletxpert
            if filletxpert.picked(self, obj, sub):
                return
        if self.TYPE == DRAFT and hasattr(self, "dx_bar"):
            from . import draftxpert
            if draftxpert.picked(self, obj, sub):
                return
        before = list(self.items)
        if self._add(obj, sub):
            self.update()
            if _pick_lean_on() and self.TYPE in (FILLET, CHAMFER):
                # the preview first, then the selection toolbar (its edge sets took 0.8-2.4 s on an
                # 806-face plate before anything was drawn): paint the view now, build the toolbar
                # on the next turn of the event loop (FilletPickLean)
                _paint_now(self)
                items = list(self.items)
                QtCore.QTimer.singleShot(0, lambda: self._strip_later(before, items))
            else:
                self._strip_after(before)

    def _strip_later(self, before, items):
        if self.closing or list(self.items) != items or _current is not self:
            return          # picked again, or closed, meanwhile: that pick placed its own toolbar
        self._strip_after(before)

    def _strip_after(self, before):
        """The selection toolbar next to a newly picked edge (SolidWorks), else away."""
        strip = getattr(self, "strip", None)
        if strip is None or not alive(strip):
            return
        added = [s for s in self.items if s not in before]
        box = getattr(self, "toolbar_box", None)
        kinds = ("Edge", "Face") if getattr(self, "face_accelerators", False) else ("Edge",)
        if box is not None and box.isChecked() and len(added) == 1 and added[0].startswith(kinds):
            strip.show_for(added[0])
        else:
            strip.close_strip()

    def _toolbar_toggled(self, name, on):
        params().SetBool(name + "SelectionToolbar", on)
        strip = getattr(self, "strip", None)
        if strip is not None and alive(strip):
            kinds = ("Edge", "Face") if getattr(self, "face_accelerators", False) else ("Edge",)
            if on and self.items and self.items[-1].startswith(kinds):
                strip.show_for(self.items[-1])
            else:
                strip.close_strip()

    def _add(self, obj, sub):
        """Adds (or, picked again, takes out) one item; True when the list changed."""
        obj, sub = refplane.resolve(obj, sub or "")
        if self.base is None:
            return False
        if self.other_pick(obj, sub):
            return True
        if not sub and self.TYPE == CHAMFER and getattr(obj, "TypeId", "") == "PartDesign::FeatureAdditivePython":
            from . import rib
            if rib.is_rib(obj):
                return False
        if not sub and self.FACES_ONLY:
            return False
        if not sub and self.TYPE in (FILLET, CHAMFER) and getattr(obj, "TypeId", None) == DRAFT:
            # Covers whole-row picks made after the page opened as well.
            # Avoid falling through to UseAllEdges on a dress-up feature.
            if self.TYPE == FILLET and not self.items:
                self._draft_hint = True
                self.ASK_ALWAYS = True
                return True
            return False
        if not sub:
            # A feature in the tree: the edges it made (SolidWorks' Features to Fillet); picked
            # again, they come out. The body, or a feature whose edges cannot be told: all edges.
            own = feature_edges(self.base, obj) if obj is not self.body and obj in _features(self.body) else None
            if own == []:
                # A feature with no surviving edges is not a whole-body pick.
                return False
            if own:
                if "" in self.items:
                    self.items.remove("")
                existing = set(self.items)
                if all(n in existing for n in own):
                    removing = set(own)
                    self.items = [n for n in self.items if n not in removing]
                else:
                    self.items += [n for n in own if n not in existing]
                return True
            if obj is self.body or obj in _features(self.body):
                if "" in self.items:
                    self.items.remove("")
                else:
                    self.items = [""]
                return True
            return False
        if not (sub.startswith("Edge") or sub.startswith("Face")):
            return False
        if self.FACES_ONLY and not sub.startswith("Face"):
            return False
        if obj is not self.base and obj.TypeId != "PartDesign::Body" and obj not in _features(self.body):
            return False
        name = to_base(self.base, obj, sub)
        if name is None:
            return False
        if "" in self.items:
            self.items.remove("")
        if name in self.items:
            self.items.remove(name)     # a second pick takes it out, as in SolidWorks
        else:
            if (self.edit is not None and self.edit.TypeId == "PartDesign::FeaturePython"
                    and self.TYPE in (FILLET, CHAMFER) and name.startswith("Edge")):
                from . import multiradius
                multiradius.repick_rim(self.edit, name)
            self.items.append(name)
        return True

    def other_pick(self, obj, sub):
        """A pick for another box of the page (Draft's Neutral Plane); True when it took it."""
        return False

    def clear_items(self):
        self.items = []
        self.update()

    def remove_item(self, row):
        if 0 <= row < len(self.items):
            del self.items[row]
            self.update()

    def item_names(self):
        """SolidWorks' names in the box: Edge<1>, Face<1>... in pick order."""
        counts, names = {}, []
        for sub in self.items:
            if not sub:
                names.append(self.base.Label if self.base is not None else "")
                continue
            kind = "Edge" if sub.startswith("Edge") else "Face"
            counts[kind] = counts.get(kind, 0) + 1
            names.append("%s<%d>" % (kind, counts[kind]))
        return names

    # --- the feature
    def _make(self):
        if self.feature is None:
            self.feature = self._new_native()
            try:
                self.feature.ViewObject.Visibility = False
            except Exception as _fw_err:
                _fw_log("filletpm.py:1325", _fw_err)
        return self.feature

    def _retype(self, old):
        """Switch Fillet or Chamfer implementation in the open edit transaction."""
        new = _swap_dressup(old, self.TYPE, self.base, self.items, self.apply, self._wanted())
        self.edit = self.feature = new
        return new

    def _new_native(self):
        """FreeCAD's own feature, named as SolidWorks (Draft1): the number is counted before
        it exists (FreeCAD labels it "Draft001" once a cancelled one held "Draft")."""
        label = None
        try:
            from . import naming
            label = naming.next_label(self.doc, self.TITLE)
        except Exception as _fw_err:
            _fw_log("filletpm.py:1336", _fw_err)
        f = self.body.newObject(self.TYPE, self.TITLE)
        if self.TYPE == SHELL:
            self._check_shell()
        if label:
            f.Label = label
        return f

    def _drop(self):
        if self.feature is not None and self.edit is None:
            name = self.feature.Name
            try:
                self.body.removeObject(self.feature)
            except Exception as _fw_err:
                _fw_log("filletpm.py:1348", _fw_err)
            if self.TYPE == SHELL and not self._shell_live():
                return
            try:
                self.doc.removeObject(name)
            except Exception as _fw_err:
                _fw_log("filletpm.py:1352", _fw_err)
            if self.TYPE == SHELL and not self._shell_live():
                return
            self.feature = None
            if self.before_tip is not None and self.before_tip in self.body.Group:
                self.body.Tip = self.before_tip
            if self.TYPE == DRAFT:
                from . import splitkeep
                splitkeep.line_back(self)

    def try_passes(self, f):
        return False

    def _source_built(self):
        """Nothing is picked and the page has made no feature, on a body whose features are all built: no
        rebuild is due. One had a Body that still waited for its own mesh the whole part (6-8 s on an
        806-face plate, Draft). Switch DressOpenNoRebuild."""
        try:
            return (self.TYPE in (SHELL, DRAFT) and App.ParamGet(PARAMS_FW).GetBool("DressOpenNoRebuild", True)
                    and self.base is not None and self.base.isValid()
                    and not any("Touched" in f.State for f in _features(self.body)))
        except Exception:
            return False

    def _base_crossing(self):
        """True when the part before the fillet already fails the fold check: OpenCascade flags some
        good PartDesign cuts (the triple clamp's slit), so only a fold the round makes counts."""
        shape = self.base.Shape if self.base is not None else None
        return shape is not None and self._checked_crossing(shape, base=True)

    def _fold_later(self, shape):
        """The look for a fold takes 0.3 to 1 s on a part with many rounds: while the page is open the preview is drawn first and
        the look comes right after it. OK and saving the file ask it before they go on. Switch FilletFoldAfterPreview."""
        self._fold_waits = None
        known = getattr(self, "_result_check", None)
        if (self is not _current or getattr(self, "_ok_build", False) or getattr(self, "_full", False) or getattr(self, "_fold_sure", False)
                or shape.countElement("Face") < FOLD_FACES or known is not None and shape.isEqual(known[0])
                or not App.ParamGet(PARAMS_FW).GetBool("FilletFoldAfterPreview", True)):
            return False
        self._fold_waits = shape
        QtCore.QTimer.singleShot(20, lambda: self._look_for_fold(True))
        return True

    def _look_for_fold(self, paint=False):
        """The look that _fold_later left. A fold is said as ever: the page is updated with what the look found."""
        shape, self._fold_waits = getattr(self, "_fold_waits", None), None
        if shape is None or self is not _current or self.feature is None or not self.feature.isValid() or self.feature.Shape.isNull():
            return
        shape = self.feature.Shape      # a rebuild from elsewhere makes a new one of the same size: that one is looked at
        if paint:
            _paint_first()
        if self._checked_crossing(shape) and not self._base_crossing():
            self._fold_sure = True
            try:
                self.update()
            finally:
                self._fold_sure = False

    def _checked_crossing(self, shape, *, base=False):
        """A repeated redraw can keep the exact same solid after recompute.
        Keep one result per shape role. A hash alone cannot identify a shape.
        """
        slot = "_base_check" if base else "_result_check"
        record = getattr(self, slot, None)
        if record is not None and shape.isEqual(record[0]):
            return record[1]
        result = _self_crossing(shape, inconclusive=None, before=None if base or self.base is None else self.base.Shape, points=base)
        # Retry on the next update if the kernel stopped for another reason.
        setattr(self, slot, None if result is None else (shape, result))
        return bool(result)

    def _preview_inputs_match(self, f):
        return self._native_inputs_match(f)

    def _native_inputs_match(self, f):
        """Even an identical Base or Size assignment dirties a native dress-up.
        Recompute the document as usual, but avoid rewriting unchanged inputs.
        """
        try:
            if (f.TypeId not in (FILLET, CHAMFER) or f.TypeId != self.TYPE
                    or not f.Base or f.ExpressionEngine or "Touched" in f.State
                    or not f.isValid() or f.Shape.isNull()):
                return False
            owner, names = f.Base
            all_edges = self.items == [""]
            if (owner is not self.base or f.UseAllEdges != all_edges
                    or list(names) != ([] if all_edges else list(self.items))):
                return False
            if self.TYPE == FILLET:
                from . import pmvalues
                return not pmvalues.pending(self.radius) and f.Radius.Value == self.radius.value()
            return (f.ChamferType == self.kind() and f.Size.Value == self.d1.value()
                    and f.Size2.Value == self.d2.value() and f.Angle.Value == self.angle.value()
                    and f.FlipDirection == self.flip.isChecked())
        except Exception:
            return False

    def update(self):
        if self.TYPE == SHELL and not self._shell_live():
            return
        self.ok = False
        self._brep_fail = False
        text = ""
        missing = self.missing()
        if missing:
            nothing_yet = self.feature is None and self._source_built()
            self._drop()
            if self.TYPE == SHELL and not self._shell_live():
                return
            if not nothing_yet:
                self.doc.recompute()
            text = missing if self.items or self.ASK_ALWAYS else ""
        else:
            # an edit opening on the feature as it is: it is built already, nothing to rebuild
            same = getattr(self, "_opening", False) and self.edit is not None and self.feature is self.edit
            if self.TYPE == CHAMFER:
                from . import seamturn
                if not hasattr(self, "_tight"):
                    self._tight = self.edit is not None and seamturn.tight(self.edit)     # an older one stays
            if self.TYPE == FILLET and not hasattr(self, "_into_corner"):
                self._into_corner = self.edit is not None and self._runs_into_corner(self.edit)     # an older one stays
            if same and self._mended():
                same = False
            try:
                f = self.feature if same else self._make()
                if self.TYPE == SHELL and not self._shell_live():
                    return
                if not same:
                    if not self._preview_inputs_match(f):
                        _dressup_base(f, self.base, self.items)
                        if self.TYPE == SHELL and not self._shell_live():
                            return
                        self.apply(f)
                        if f is self._opened_as[0]:
                            keepover.follow(f, self._opened_as[1])
                    if self.TYPE == SHELL and not self._shell_live():
                        return
                    held = self._base_tolerances(f)
                    self._build_preview()
                    if self.TYPE == SHELL and not self._shell_live():
                        return
                if self.TYPE == SHELL and not same and self._native_built(f):
                    return DressUpPanel.update(self)  # FreeCAD's failed: FreeWorks' shell (asked once per key)
                bad = "Invalid" in f.State or not f.isValid() or f.Shape.isNull()
                if bad and self.TYPE == FILLET and not same and getattr(self, "_quick_built", False):
                    self._skipped = set(getattr(self, "_skipped", ())) | {"hair"}   # tried on OK
                elif bad and self.TYPE == FILLET and self._hair_less(f):
                    bad = False
                elif bad and self.TYPE == CHAMFER and self._to_a_point(f):
                    bad = False
                if not bad and not same and self.TYPE in (FILLET, CHAMFER) and not self._sound(f, held):
                    # OpenCascade "made" it but the solid fails its own check (the wheel's four hub
                    # circles at R5): SolidWorks would round them, so OK tries it in passes
                    bad = True
                    self._brep_fail = True
                    text = ("The %s could not be made with these items at this size: try a "
                            "smaller value, or fewer items." % self.TITLE.lower())
                if not bad and not same and self.TYPE in (SHELL, DRAFT):
                    text = self._not_made(f)    # OpenCascade said "done" but the solid is broken or the same
                    bad = bool(text)
                if bad and not same and self.TYPE == DRAFT:
                    from . import splitkeep
                    if splitkeep.joined_instead(self):      # right after a Split Line: once more, without the line
                        return self.update()
                if not bad and not same and self.TYPE in (FILLET, CHAMFER) and not self._fold_later(f.Shape) and \
                        self._checked_crossing(f.Shape) and not self._base_crossing():
                    # OpenCascade's "valid" round wider than the wall folds through it (PM ff2):
                    # SolidWorks refuses it
                    bad = True
                    text = ("The %s could not be made with these items at this size: try a "
                            "smaller value, or fewer items." % self.TITLE.lower())
                if not bad and self.TYPE == FILLET and not self._into_corner and self._runs_into_corner(f):
                    bad = True
                    text = ("The fillet is wider than the face beside it, and the edge goes on round a corner too tight for it. "
                            "Try a smaller radius, or turn Tangent propagation off.")
                if not bad and self.TYPE == CHAMFER:
                    if not self._tight:
                        seamturn.refuse(f)
                    text = seamturn.left_out(f) or text     # its shape is the one of the step before it
                    bad = bool(text)
                status = f.getStatusString() if bad else ""
                smooth = self.TYPE in (FILLET, CHAMFER) and self.items != [""] and (
                    "No edges" in status or (not bad and self.unchanged(f)))
                if smooth:
                    # FreeCAD drops edges between tangent faces ("not C0 continuous"), then says
                    # "No edges specified" or makes nothing at all (tester run14)
                    bad = True
                    text = ("Cannot %s the picked edges: their faces meet tangentially (smooth "
                            "edges). Pick sharp edges." % self.TITLE.lower())
                elif bad and text:
                    pass
                elif bad and self.TYPE == DRAFT and draftwait.refused(f):
                    text = draftwait.REFUSED
                elif bad:
                    text = status or ("The %s could not be made." % self.TITLE.lower())
                    if any(w in text for w in ("BRep_API", "command not done", "ccess violation")) or arcfillet.refused(f, text):
                        # tried in passes on OK only: a live retry in passes was slow enough to eat
                        # the typed radius and Enter (PM thread, triple clamp at the default R10)
                        self._brep_fail = True
                        # OpenCascade's own words say nothing to a person (tester, hollow box)
                        text = ("The %s could not be made with these items at this size: try a "
                                "smaller value, or fewer items." % self.TITLE.lower())
                    elif self.TYPE == SHELL and any(w in text for w in ("Creation of solid failed", "failed",
                                                                         "Standard_", "OCC", "TopoDS", "Null shape")):
                        # OpenCascade's "Creation of solid failed: " showed in the Shell page while the
                        # default 10 mm wall was too thick for the part (features walk 418)
                        text = ("The shell could not be made at this thickness: try a smaller thickness, "
                                "or other faces to remove.")
                if bad and not smooth and self.TYPE == FILLET and f.TypeId == FILLET:
                    text += arcfillet.hint(f)
                self.ok = not bad
                if self._broken_before and not text:
                    text = "%s, before this one, came out broken. Edit %s and click OK, then edit this one." % ((self._broken_before,) * 2)
                if self.TYPE == SHELL and self._manual_shell and self.ok:
                    self._result_feature = f
                    self._result_shape = f.Shape
                if self.ok and self.TYPE == SHELL and getattr(getattr(f, "Proxy", None), "rounded", False):
                    text = "Some corners between walls are rounded: they could not be made sharp here."
                if self.ok and not text and self.TYPE in (FILLET, CHAMFER):
                    # FreeCAD leaves smooth picks out without a word (EX506: in Top view the upright's
                    # top edge, between a flat side and its round top, hides the foot edge under it)
                    soft = self._smooth_picks()
                    if soft:
                        text = ("%s %s between faces that meet tangentially (smooth), so %s nothing to round "
                                "and %s left out. Rotate the view to pick the edge you meant."
                                % (", ".join(soft), "lies" if len(soft) == 1 else "lie",
                                   "it has" if len(soft) == 1 else "they have", "is" if len(soft) == 1 else "are"))
            except Exception as error:
                text = str(error)
        if self.TYPE == SHELL and not self._shell_live():
            return
        waits = self.TYPE == SHELL and self._late()     # no error: there was no time for it yet
        by_passes = not self.ok and getattr(self, "_brep_fail", False) and not getattr(self, "_live_retry", False)
        if by_passes and getattr(self, "_quick_built", False):
            self._skipped = set(getattr(self, "_skipped", ())) | {"passes"}   # made in passes on OK
        if text and not self.ok and self._left_for_ok() and not missing and not waits:
            text += " FreeCAD tries other ways to make it when you click OK."
        self.message.setText(text)
        self.message.setVisible(bool(text))
        self.message.setStyleSheet("color: #c00000;" if self.ok is False and self.items and not missing and not waits else "")
        self._show_base()
        self._fill()
        if not (self.ok and self._ok_one_mesh()):       # built for OK: the page closes, no preview to draw
            self._draw()
        if by_passes and not getattr(self, "_quick_built", False):
            # a few edges OpenCascade refuses: SolidWorks previews them, so FreeWorks' own fillet
            # (passes, overflow, corner blend) is tried at once; many edges wait for OK (slow)
            try:
                few = len(self._edges_of_items()) <= 6
            except Exception:
                few = False
            if few and self.try_passes(self.feature):
                self._live_retry = True
                try:
                    self.update()
                finally:
                    self._live_retry = False

    def _runs_into_corner(self, f):
        """FreeWorks' own fillet, Overflow Default, that would stop where its edge goes on round a corner too tight for it."""
        if (f.TypeId == FILLET or self.base is None or "ItemRadii" not in f.PropertiesList or getattr(f, "StopAtTangent", False)
                or getattr(f, "Overflow", "Default") != "Default"):
            return False
        try:
            from . import filletrescue
            radii = list(f.ItemRadii)
            if len(radii) != len(self.items):
                radii = [f.Radius.Value] * len(self.items)
            return filletrescue.runs_into_corner(self.base.Shape, [
                (e, r) for sub, r in zip(self.items, radii) for e in self._edges_of_items_for(sub)])
        except Exception as _fw_err:
            _fw_log("filletpm.py:into_corner", _fw_err)
            return False

    def _to_a_point(self, f):
        """A chamfer as big as a rounded corner on its way ends in a point there. SolidWorks makes it (measured); FreeCAD does
        a millionth of a millimetre less. True when that worked."""
        names = [n for n in ("Size", "Size2") if n in f.PropertiesList]
        if f.TypeId != "PartDesign::Chamfer" or self.base is None or any(p.lstrip(".") in names for p, _rule in f.ExpressionEngine):
            return False
        try:
            from . import seamturn
            sizes = {seamturn._size(f, pick) for pick in (min, max)}
            path = arcfillet._path(self.base.Shape, self._edges_of_items())
            if not any(arcfillet._same_size(edge, size) for edge, _ends in path for size in sizes):
                return False
            typed = [(n, getattr(f, n).Value) for n in names]
            for less in (arcfillet.LESS, 0.0):
                for n, value in typed:
                    setattr(f, n, value - less)
                self.doc.recompute()
                if less and "Invalid" not in f.State and f.isValid() and not f.Shape.isNull():
                    return True
        except Exception as _fw_err:
            _fw_log("filletpm.py:to_a_point", _fw_err)
        return False

    def _hair_less_hopeless(self, f, r):
        """True when OpenCascade's plain fillet of the picked edges fails a hair less too, so the
        two retries (and the rebuild back to the typed radius) cannot help. Each retry rebuilds the
        whole feature with its rescue passes, tens of seconds on a large part; the plain fillet on
        the part before the feature is a few seconds at most. Switch FilletHairLessCheck."""
        try:
            if not App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("FilletHairLessCheck", True):
                return False
            radii = [float(x) for x in (getattr(f, "ItemRadii", None) or [])]
            if any(abs(x - r) > 1e-9 for x in radii if x > 0):
                return False                        # radii per item: keep the full retries
            edges = self._edges_of_items()
            if not edges or self.base is None:
                return False
            shape = self.base.Shape
            if getattr(f, "KeepFeatures", False):
                # Keep features: the rebuild fillets the part with the features under the round taken
                # off, which can take r less a hair where the raw part cannot (crown over a boss)
                from . import setbackfillet
                if setbackfillet.engulfed_faces(shape, edges, [r] * len(edges), whole=False):
                    return False
            for less in (1e-6, 1e-5):
                try:
                    out = arcfillet.make(shape, r - less, edges)
                    if out is not None and not out.isNull() and out.isValid():
                        return False
                except Exception:
                    pass
            return True
        except Exception as _fw_err:
            _fw_log("filletpm.py:hair_less_check", _fw_err)
            return False

    def _hair_less(self, f):
        """OpenCascade cannot make two fillets that meet exactly (R21 across a 42 mm wall, a
        full round crown) while SolidWorks does: the radius a micrometre less gives the same round
        (volume to 1e-3 mm3; closer than that the two rounds leave a sliver OpenCascade's own check
        calls self-crossing). True when that worked."""
        prop = "Radius" if "Radius" in f.PropertiesList else None
        if prop is None:
            return False
        r = float(getattr(f, prop))
        if r <= 1e-6:
            return False
        if self._hair_less_hopeless(f, r):
            return False
        try:
            for less in (1e-6, 1e-5):
                setattr(f, prop, r - less)
                self.doc.recompute()
                if not ("Invalid" in f.State or not f.isValid() or f.Shape.isNull()) and \
                        not _self_crossing(f.Shape):
                    return True
            setattr(f, prop, r)
            self.doc.recompute()
            return False
        except Exception as _fw_err:
            _fw_log("filletpm.py:1520", _fw_err)
            return False

    _broken_before = ""         # a fillet before this one whose own shape is broken (_mend_steps)
    _steps_seen = False

    def _mended(self):
        return False

    def _base_tolerances(self, f):
        """What a broken result of FreeCAD's own Fillet or Chamfer spoils in the steps before it (filletrescue.tolerances)."""
        if f.TypeId not in (FILLET, CHAMFER):
            return ()
        shape = self.base.Shape
        if getattr(self, "_held", None) is None or not shape.isEqual(self._held[0]):
            from . import filletrescue
            self._held = (shape, filletrescue.tolerances(shape))
        return self._held[1]

    def _sound(self, f, held):
        """The solid passes OpenCascade's check (one item, a chamfer: the faces it made or changed). held: _base_tolerances,
        put back when it does not."""
        from . import filletrescue
        many = self.TYPE == FILLET and len(self.items) > 1
        if f.TypeId in (FILLET, CHAMFER) and filletrescue.fills_hollow(self.base.Shape, f.Shape):
            return False
        if _known_valid(f.Shape) if many else filletrescue.sound(f.Shape, self.base.Shape):
            return True
        filletrescue.put_back(held)
        return not many and not filletrescue.whole(self.base.Shape)     # an imported part can be faulty itself

    def unchanged(self, f):
        """True when the feature's solid is the base's: nothing was cut or added."""
        try:
            a, b = f.Shape, self.base.Shape
            return a.countElement("Face") == b.countElement("Face") and abs(a.Volume - b.Volume) < 1e-9     # Volume is slow
        except Exception:
            return False

    def _not_made(self, f, final=False):
        """Shell and Draft: what to say when FreeCAD calls the feature done but its solid is broken (an
        outward Shell of an L-shaped part) or is the part as it was (a Draft whose parting line met no
        wall), else "". OK used to keep such a feature. A Draft on a big part is checked on OK only (final):
        it is built anew for every pick, and the check takes most of a second there. Switch DressResultCheck."""
        from . import multishell
        try:
            self._check_left = False
            if not App.ParamGet(PARAMS_FW).GetBool("DressResultCheck", True) or self.base is None:
                return ""
            if self.TYPE == DRAFT and not final and multishell.big(self.base.Shape):
                self._check_left = True
                return ""
            if not f.Shape.Solids or not _known_valid(f.Shape):
                if self.TYPE == SHELL:
                    return ("The shell could not be made at this thickness: try a smaller thickness, "
                            "or other faces to remove.")
                return "The draft could not be made at this angle: try a smaller angle, or fewer faces."
            if self.unchanged(f) and not new_faces(self.base.Shape, f.Shape):
                return self.NOTHING_MADE
        except Exception as _fw_err:
            _fw_log("filletpm.py:not_made", _fw_err)
        return ""

    NOTHING_MADE = "This changes nothing on the part: check the selections."

    def _pick_neighbours(self, shape, count):
        # Small sets are cheaper to query directly. Dense groups share
        # one topology index across the type and smooth-edge checks.
        record = getattr(self, "_pick_index", None)
        if record is not None and record[0].isEqual(shape):
            return record[1]
        if count < 96:
            return None
        try:
            from . import selectiontoolbar
            adjacent = selectiontoolbar._edge_faces(shape)
            self._pick_index = shape, adjacent
            return adjacent
        except Exception as error:
            _fw_log("filletpm.py:selection adjacency", error)
            return None

    def _smooth_picks(self):
        if self.base is None:
            return []
        shape = self.base.Shape
        names = tuple(n for n in self.items if n and n.startswith("Edge"))
        if not names:
            return []
        record = getattr(self, "_smooth_check", None)
        if record is not None and record[1] == names and record[0].isEqual(shape):
            return list(record[2])
        neighbours = self._pick_neighbours(shape, len(names))
        result = smooth_edges(shape, names, neighbours)
        self._smooth_check = shape, names, tuple(result)
        return result

    def _flat_can(self):
        """conicfillet's profiles (the flat chamfer too) make straight edges between flat faces only."""
        from . import conicfillet
        if self.base is None:
            return False
        try:
            shape = self.base.Shape
            names = tuple(self.items)
            record = getattr(self, "_flat_check", None)
            if record is not None and record[1] == names and record[0].isEqual(shape):
                return record[2]
            edges = self._edges_of_items()
            # A round rim can rule out this mode before building an index.
            if len(edges) >= 96 and any(e.Degenerated or e.Curve.__class__.__name__ not in ("Line", "LineSegment")
                                        for e in edges):
                result = False
            else:
                result = conicfillet.supported(shape, edges, self._pick_neighbours(shape, len(edges)))
            self._flat_check = shape, names, result
            return result
        except Exception as _fw_err:
            _fw_log("filletpm.py:1539", _fw_err)
            return False

    def _edges_of_items(self):
        edges = []
        if self.base is None:
            return edges
        shape = self.base.Shape
        for sub in self.items:
            try:
                if not sub:
                    edges += list(shape.Edges)
                else:
                    element = shape.getElement(sub)
                    edges += list(element.Edges) if sub.startswith("Face") else [element]
            except Exception as _fw_err:
                _fw_log("filletpm.py:1555", _fw_err)
                continue
        return edges

    def _build_preview(self):
        """The preview rebuild. SolidWorks: the status bar says "Press <ESC> to cancel Preview"
        while it builds, and Esc stops it. No events run during a rebuild, so an Esc pressed during
        a slow one (SLOW_PREVIEW) arrives just after it ends and is caught then: the preview is
        dropped, the page and its picks stay, and the green check still makes the feature."""
        from . import rebuildstatus, setbackfillet
        rebuildstatus.PREVIEW[0] = True
        quick = self._quick_preview()
        # a second preview with nothing changed builds nothing: what the first left for OK is still to do
        waiting = set() if self.feature is None or "Touched" in self.feature.State else set(getattr(self, "_skipped", ()))
        setbackfillet.SKIPPED.clear()
        setbackfillet.QUICK[0] = quick
        self._quick_built = quick
        began = time.monotonic()
        try:
            if (quick or self._ok_one_mesh()) and self._feature_only():
                # FilletPreviewFeatureOnly: the page shows the base and draws the new faces itself, so the
                # preview rebuilds only the feature. The Body's rebuild re-meshed the whole part on every
                # pick for nothing (its own mesh is not shown): 6 s a pick on an 806-face plate. OK rebuilds it.
                self.doc.recompute([self.feature])
                self._body_waits = True
            else:
                self.doc.recompute()
                self._body_waits = False
        finally:
            rebuildstatus.PREVIEW[0] = False
            setbackfillet.QUICK[0] = False
            self._skipped = waiting | setbackfillet.SKIPPED if quick else set()
        self._preview_cancelled = False
        if time.monotonic() - began >= SLOW_PREVIEW:
            _catch_esc(self)

    def _ok_one_mesh(self):
        """FilletOkOneMesh: what OK builds itself is only the feature too, and the Body follows with the coarse mesh
        OK gives it. With the whole document rebuilt there, FreeCAD meshed the whole part for the Body and once more
        for the finished feature (6 s each on an 806-face plate)."""
        return bool(getattr(self, "_ok_build", False)) and self.TYPE in (FILLET, CHAMFER) \
            and App.ParamGet(PARAMS_FW).GetBool("FilletOkOneMesh", True)

    def _feature_only(self):
        """A quick Fillet/Chamfer preview of a feature in this page's body rebuilds only that feature.
        Switch FilletPreviewFeatureOnly (off: the whole document, as before)."""
        f = getattr(self, "feature", None)
        if f is None or self.TYPE not in (FILLET, CHAMFER, SHELL, DRAFT):
            return False
        try:
            if not App.ParamGet(PARAMS_FW).GetBool("FilletPreviewFeatureOnly", True):
                return False
            if self.TYPE in (SHELL, DRAFT) and not App.ParamGet(PARAMS_FW).GetBool("DressPreviewFeatureOnly", True):
                return False        # Shell and Draft the same way (055 Shell/Draft pass); off: as before
            return (self.body is not None and f.Document.Name == self.doc.Name
                    and f.Name in [o.Name for o in self.body.Group])
        except Exception as _fw_err:
            _fw_log("filletpm.py:feature_only", _fw_err)
            return False

    def _lean_body_mesh(self):
        """BodyOwnMeshLean: the Body's own mesh is never shown in its usual "Through" display mode, yet
        FreeCAD re-meshes it after every rebuild at the part's fine curve setting (FreeWorks' 8°: 6 s on
        an 806-face plate). On OK, with no feature of the body shown, it gets a coarse mesh setting of
        its own (BODY_MESH). FreeCAD copies a Body's mesh setting to all its features, so each feature
        gets its own back at once; hidden, they are only marked for their next showing, no mesh is made.
        The setting is kept in the file, so this happens once per body."""
        body = self.body
        try:
            if body is None or not App.ParamGet(PARAMS_FW).GetBool("BodyOwnMeshLean", True):
                return False
            vo = body.ViewObject
            if vo is None or getattr(vo, "DisplayModeBody", "Through") != "Through":
                return False
            dev, ang = BODY_MESH
            if float(vo.Deviation) >= dev - 1e-9 and float(vo.AngularDeflection) >= ang - 1e-6:
                return False
            feats = [o for o in body.Group if getattr(o, "ViewObject", None) is not None
                     and "AngularDeflection" in o.ViewObject.PropertiesList
                     and "Deviation" in o.ViewObject.PropertiesList]
            base = self.base if self.base is not None and self.base in feats else None
            if base is not None and base.ViewObject.Visibility:
                base.ViewObject.Visibility = False      # hidden by OK's _restore anyway
            if any(o.ViewObject.Visibility for o in feats):
                return False                            # a shown feature would be re-meshed twice
            keep = [(o, float(o.ViewObject.Deviation), float(o.ViewObject.AngularDeflection)) for o in feats]
            _own_mesh.update({(o.Document.Name, o.Name): (d, a) for o, d, a in keep})     # for Undo and Redo
        except Exception as _fw_err:
            _fw_log("filletpm.py:lean_body_mesh", _fw_err)
            return False
        hidden = False
        try:
            if vo.Visibility:
                vo.Visibility = False       # no mesh of the old shape now: OK's rebuild gives the Body its new one
                hidden = True
            vo.AngularDeflection = ang
            vo.Deviation = dev
            for o, d, a in keep:
                if abs(float(o.ViewObject.Deviation) - d) > 1e-12:
                    o.ViewObject.Deviation = d
                if abs(float(o.ViewObject.AngularDeflection) - a) > 1e-9:
                    o.ViewObject.AngularDeflection = a
            return "hidden" if hidden else True
        except Exception as _fw_err:
            _fw_log("filletpm.py:lean_body_mesh", _fw_err)
            # half done: each feature gets its own setting back, and the Body is "hidden" so OK shows it again
            for o, d, a in keep:
                try:
                    if abs(float(o.ViewObject.Deviation) - d) > 1e-12:
                        o.ViewObject.Deviation = d
                    if abs(float(o.ViewObject.AngularDeflection) - a) > 1e-9:
                        o.ViewObject.AngularDeflection = a
                except Exception:
                    pass
            return "hidden" if hidden else False

    def _body_catch_up(self):
        """The Body (and what follows the feature) left for OK by a feature-only preview."""
        if getattr(self, "_body_waits", False):
            self._body_waits = False
            from . import quickmesh
            with quickmesh.using(self.feature.Shape if self.feature is not None else None,
                                 quickmesh.few_others()) as quick:
                self.doc.recompute()
            if quick:
                quickmesh.check(self.feature)

    def _quick_preview(self):
        """The live preview leaves Keep features' defeaturing and FreeWorks' rescue passes (and
        the hair-less retries) for OK, so a pick or a typed size never waits on them: on a part
        they cannot help they took 20 s to minutes per change. OK then builds it the full way.
        Switch FilletQuickPreview."""
        if getattr(self, "_full", False):
            return False
        try:
            return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("FilletQuickPreview", True)
        except Exception:
            return True

    def _left_for_ok(self):
        return bool(getattr(self, "_skipped", None)) and not self._fail_fast()

    def _fail_fast(self):
        """A big part (more faces than the FilletRescueMaxFaces setting, default 500) whose preview
        failed: OK shows the error at once, as SolidWorks does, instead of the full build with its
        rescue passes (107 s on an 806-face plate for a fillet that still could not be made). A
        preview that worked still gets its full build (Keep features) on OK."""
        if self.ok:
            return False
        try:
            limit = App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetInt("FilletRescueMaxFaces", 500)
            if limit <= 0 or self.base is None:
                return False
            return self.base.Shape.countElement("Face") > limit
        except Exception as _fw_err:
            _fw_log("filletpm.py:fail_fast", _fw_err)
            return False

    def _full_build(self):
        """OK after a quick preview that left work out: build the feature the full way once."""
        self._look_for_fold()
        if not self._left_for_ok() or self.feature is None:
            return
        self._full = True
        try:
            try:
                self.feature.touch()
            except Exception as _fw_err:
                _fw_log("filletpm.py:full touch", _fw_err)
            self.update()
        finally:
            self._skipped = set()

    def _cancel_preview(self):
        self._preview_cancelled = True
        try:
            self.overlay.show_preview([])
            Gui.getMainWindow().statusBar().showMessage("Preview canceled", 3000)
        except Exception as _fw_err:
            _fw_log("filletpm.py:1543", _fw_err)

    def _draw(self):
        edges = self._edges_of_items()
        manual_draft = self.TYPE == DRAFT and self._manual_plane()
        self.overlay.stand_with(self.base)
        self.overlay.show_picks([] if manual_draft else edges)
        painted = []
        if self.TYPE in (CHAMFER, FILLET):
            # Face selection stays visible even with the bevel preview off.
            # Draw only the trimmed faces, behind the result and edge lines.
            if self.base is not None:
                for sub in self.items:
                    if sub.startswith("Face"):
                        try:
                            painted.append((self.base.Shape.getElement(sub), FACE_BLUE))
                        except Exception as error:
                            _fw_log("filletpm.py:picked face", error)
            if painted or hasattr(self.overlay, "face_picks"):
                self.overlay.show_paint(painted, flat=True, layer="face_picks", reuse_face=True)
        faces = []
        mode = self.preview_mode()
        if getattr(self, "_preview_cancelled", False):
            mode = "No preview"
        if self.ok and self.feature is not None and mode != "No preview":
            try:
                faces = _preview_faces(self)
            except Exception:
                faces = []
            if mode == "Partial preview" and faces and self.items:
                last = self._edges_of_items_for(self.items[-1])
                reach = max(self.size(), 0.1) * 1.5
                faces = _partial_faces(faces, last, reach)
        if manual_draft:
            self._paint_draft(faces)
        elif self.TYPE == SHELL:
            removed = []
            if self.base is not None:
                for sub in self.items:
                    if sub.startswith("Face"):
                        try:
                            removed.append(self.base.Shape.getElement(sub))
                        except Exception as error:
                            _fw_log("filletpm.py:shell face", error)
            self.overlay.show_shell(removed, faces)
        elif (self.TYPE == CHAMFER and faces and hasattr(self.overlay, "show_bevel")
              and (painted or (self.items and all(sub.startswith("Edge") for sub in self.items)))):
            self.overlay.show_bevel(faces, len(painted) == len(self.items))
        else:
            self.overlay.show_preview(faces)
        if self.callout is not None:
            anchor = None
            if edges and self.items:
                last = self._edges_of_items_for(self.items[-1])
                if last:
                    e = last[0]
                    anchor = e.valueAt((e.FirstParameter + e.LastParameter) / 2.0)
            if self.TYPE == SHELL and not self.multi:
                anchor = None
            self.callout.bevel_limits = None
            if self.TYPE == CHAMFER and anchor is not None and faces and self.kind() == "Distance and Angle":
                self.callout.bevel_limits = _bevel_limits(e, anchor, faces, self.size())
            self.callout.set_rows(self.callout_rows(), anchor)
            try:
                from . import filletcallouts     # filletcallouts-050: a callout on every Multi Radius item
                filletcallouts.update(self)
            except Exception as _fw_err:
                _fw_log("filletpm.py:itemcallouts", _fw_err)
        try:
            # a redraw of the 3D view is asked for; Gui.updateGui() here ran the whole event loop
            # inside every preview (50-120 ms on a page open)
            Gui.ActiveDocument.ActiveView.redraw()
        except Exception as _fw_err:
            _fw_log("filletpm.py:1575", _fw_err)

    def _edges_of_items_for(self, sub):
        try:
            if not sub:
                return list(self.base.Shape.Edges)
            element = self.base.Shape.getElement(sub)
            return list(element.Edges) if sub.startswith("Face") else [element]
        except Exception as _fw_err:
            _fw_log("filletpm.py:1622", _fw_err)
            return []

    def callout_name(self):
        return "Radius"

    def callout_rows(self):
        """[(name, value, unit, setter)] shown in the callout."""
        return [(self.callout_name(), self.size(), self.UNIT, self.set_size)]

    def preview_mode(self):
        for b in self.preview_buttons:
            if b.isChecked():
                return b.text()
        return PREVIEWS[0]

    def _fill(self):
        self.list.blockSignals(True)
        self.list.clear()
        for n in self.item_names():
            self.list.addItem(n)
        if self.list.count():
            self.list.setCurrentRow(self.list.count() - 1)
        self.list.blockSignals(False)

    def _refill(self):
        # the preview refills the Items box after every change: the same rows keep their scroll and their
        # highlighted row. Scrolled to the last row, the box moved one row under the pointer, so a click on
        # the first row of a Multi Radius Fillet took the second (features-433, Triple Clamp TC18)
        try:
            same = [self.list.item(i).text() for i in range(self.list.count())] == list(self.item_names())
            scroll = self.list.verticalScrollBar().value()
            was = self.list.currentRow()
        except Exception:
            same, scroll, was = False, 0, -1
        DressUpPanel._fill(self)
        if same:
            self.list.blockSignals(True)
            if 0 <= was < self.list.count():
                self.list.setCurrentRow(was)
            self.list.verticalScrollBar().setValue(scroll)
            self.list.blockSignals(False)

    def _preview_rows(self, box, name):
        self.preview_buttons = []
        group = QtWidgets.QButtonGroup(box)
        chosen = params().GetString(name + "Preview", PREVIEWS[0])
        for text in PREVIEWS:
            r = QtWidgets.QRadioButton(text, box)
            r.setObjectName("SW%s%s" % (name, text.replace(" ", "")))
            r.setChecked(text == chosen)
            group.addButton(r)
            box.layout().addWidget(r)
            self.preview_buttons.append(r)
            r.toggled.connect(lambda on, t=text: on and self._preview_changed(name, t))

    def _preview_changed(self, name, text):
        params().SetString(name + "Preview", text)
        self._draw()

    # --- check and cross
    def getStandardButtons(self):
        return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel

    def _form_gone(self, *args):
        """The page's widgets were deleted by FreeCAD, not by the check or cross: end the page as
        its cross would (the feature being made goes), without touching its widgets."""
        global _current
        if self.closing:
            return
        self.closing = True
        self._through_edges = None
        if _current is self:
            _current = None
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("filletpm.py:1641", _fw_err)
        QtCore.QTimer.singleShot(0, self._after_gone)

    def _after_gone(self):
        for w in self._views:
            if alive(w):
                try:
                    w.removeEventFilter(self._esc)
                except Exception as _fw_err:
                    _fw_log("filletpm.py:1650", _fw_err)
        self._views = []
        try:
            from . import filletcallouts
            filletcallouts.remove(self)          # filletcallouts-050
        except Exception as _fw_err:
            _fw_log("filletpm.py:itemcallouts-gone", _fw_err)
        self._last_face_search = None
        for step in (lambda: self.overlay.remove(),
                     lambda: alive(self.strip) and self.strip.remove(),
                     lambda: alive(self.callout) and (self.callout.timer.stop(), self.callout.hide(),
                                                      self.callout.deleteLater())):
            try:
                step()
            except Exception as _fw_err:
                _fw_log("filletpm.py:1659", _fw_err)
        self.strip = self.callout = None
        if self.converted:
            return
        try:
            if self.TYPE == SHELL:
                self._discard_shell()
                return
            self.doc.abortTransaction()
            self.doc.recompute()
            self._restore()
        except Exception as _fw_err:
            _fw_log("filletpm.py:1668", _fw_err)

    def _close(self):
        global _current
        self.closing = True
        self._through_edges = None
        del _PIERCED[:]         # holds shapes of this part
        if _current is self:
            _current = None
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("filletpm.py:1678", _fw_err)
        for w in self._views:
            try:
                w.removeEventFilter(self._esc)
            except Exception as _fw_err:
                _fw_log("filletpm.py:1683", _fw_err)
        self._views = []
        self._last_face_search = None
        self.overlay.remove()
        try:
            from . import filletcallouts
            filletcallouts.remove(self)          # filletcallouts-050
        except Exception as _fw_err:
            _fw_log("filletpm.py:itemcallouts-close", _fw_err)
        strip = getattr(self, "strip", None)
        if strip is not None and alive(strip):
            strip.remove()
        self.strip = None
        if self.callout is not None and alive(self.callout):
            self.callout.timer.stop()
            # Focus loss during teardown must never write after commit or abort.
            for _, edit in self.callout.rows:
                edit.blockSignals(True)
            self.callout.hide()
            self.callout.deleteLater()
        self.callout = None
        Gui.Control.closeDialog()

    def _callout_range(self, unit, value):
        """Use the same limits as the size controls before calling a setter."""
        from . import pmvalues
        if unit == "mm":
            if value is None:
                return "Enter a length, for example 12.7 mm."
            size = (getattr(self, "radius", None) or getattr(self, "d1", None)
                    or getattr(self, "thickness", None))
        elif unit in ("°", "deg"):
            if value is None:
                return "Enter an angle, for example 45 deg."
            size = getattr(self, "angle", None)
        else:
            return ""
        return (pmvalues._range_text(size, value) or "") if size is not None else ""

    def _take_typed(self):
        """A number still being typed when the check is clicked counts, as in SolidWorks: the fields take
        their value when the typing ends (Enter, Tab), and a click on OK does not end it (R3 typed then
        OK made the fillet at R10)."""
        try:
            from . import pmvalues as _fw_pmv
            _fw_pmv.hide_lists()
        except Exception as _fw_err:
            _fw_log("filletpm.py:lists", _fw_err)
        boxes = self.form if isinstance(getattr(self, "form", None), list) else [getattr(self, "form", None)]
        for box in boxes:
            if box is None:
                continue
            try:
                for spin in box.findChildren(QtWidgets.QAbstractSpinBox):
                    if spin.keyboardTracking() or not spin.isVisible() or not spin.isEnabled():
                        continue
                    if isinstance(spin, _SizeSpin):
                        if not spin._valid_entry():
                            spin.setFocus()
                            spin.selectAll()
                            return False
                        if spin._typed_size or _fw_retyped(spin):
                            spin.interpretText()
                    elif _fw_retyped(spin):
                        spin.interpretText()
            except Exception as _fw_err:
                _fw_log("filletpm.py:typed", _fw_err)

        # Graphics callouts live in the viewport, outside the task forms.
        # A check click can leave focus there without editingFinished.
        editors = [getattr(self, "callout", None)]
        editors.extend(getattr(self, "_fw_item_callouts", {}).values())
        return Callout.take_pending(editors)

    def accept(self):
        if self.converted:
            return True
        if self._take_typed() is False:
            return False
        if self.TYPE == SHELL and not self._shell_live():
            return False
        need = self.missing()
        if need:
            # SolidWorks keeps the PropertyManager open until the picks are made, and says what is missing
            # in its red message (OK with nothing picked said nothing here)
            try:
                self.message.setText(need)
                self.message.setStyleSheet("color: #c00000;")
                self.message.setVisible(True)
            except Exception as _fw_err:
                _fw_log("filletpm.py:accept_missing", _fw_err)
            return False
        self._ok_build = True
        try:
            self._full_build()      # a quick preview left Keep features / rescue passes for OK
            if not self.ok and getattr(self, "_quick_built", False) and self._fail_fast():
                return False        # big part: the preview's error stands, no passes (FilletRescueMaxFaces)
            if not self.ok and getattr(self, "_brep_fail", False) and self.try_passes(self.feature):
                self.update()       # OpenCascade refused the edges in one go: made in passes (multiradius)
        finally:
            self._ok_build = False
        if not self.ok or (self.TYPE == SHELL and not self._shell_live()):
            return False
        if getattr(self, "_check_left", False):
            text = self._not_made(self.feature, final=True)
            if text:
                self.ok = False
                self.message.setText(text)
                self.message.setStyleSheet("color: #c00000;")
                self.message.show()
                return False
        lean = self._lean_body_mesh()
        caught = getattr(self, "_body_waits", False)
        try:
            self._body_catch_up()
        finally:
            if lean == "hidden" and (self.TYPE != SHELL or self._shell_live()):
                try:
                    from . import quickmesh
                    quickmesh.show(self.body, self.body.Tip)    # the finished feature's mesh is made now
                except Exception as _fw_err:
                    _fw_log("filletpm.py:lean_body_show", _fw_err)
        if caught and App.ParamGet(PARAMS_FW).GetBool("FilletOkPaintFirst", True):
            # FilletOkPaintFirst: OK's catch-up rebuild queues FreeWorks' after-rebuild work (seam
            # edges, picks, bodies, open edges); show the finished part first, as the preview did
            _paint_first()
        if self.TYPE == SHELL and not self._shell_live():
            return False
        from . import importcheck       # (0.5.5) a result that is wrong on an imported body
        text = importcheck.refusal(self.feature)
        if text:
            self.ok = False
            self.message.setText(text)
            self.message.setStyleSheet("color: #c00000;")
            self.message.show()
            return False
        if self.TYPE == SHELL and not self._result_current():
            self.update()
            return False
        self.remember()
        if self.feature is not None and self.TYPE in (FILLET, CHAMFER):
            try:
                _store_tangent(self.feature, self.tangent.isChecked())
                _store_options(self.feature, self.page_options())
            except Exception as error:
                _fw_log("filletpm.py:store options", error)
        if self.feature is not None and self.feature.TypeId in (FILLET, CHAMFER):
            try:
                from . import dressrepair
                dressrepair.store(self.feature)     # Repair Missing References finds them again
            except Exception as error:
                App.Console.PrintLog("FreeCAD: fillet references: %s\n" % error)
        if self.TYPE == SHELL:
            if not self._shell_live() or not self._result_current():
                return False
            self._shell_owner = None
        self.doc.commitTransaction()
        if self.TYPE == SHELL and not self._shell_idle():
            self._form_gone()
            return True
        self._restore()
        self._close()
        return True

    def reject(self):
        if self.converted:
            return True
        self.doc.abortTransaction()
        self._cancel_rebuild()
        self._restore()
        _show_again(self.doc, self._vis_before)
        self._close()
        _give_back(self)
        return True

    # --- Fillet <-> Chamfer
    def convert(self, other):
        """Replaces the edited feature in place by the other kind, keeping the items. It stays
        in this page's Undo step: the other page's check keeps it, its cross takes it back."""
        if self.edit is None or self.converted:
            return

        def stay(message):
            name = "SWFeatureTypeFillet" if self.TYPE == FILLET else "SWFeatureTypeChamfer"
            button = self.form[0].findChild(QtWidgets.QToolButton, name)
            if button is not None:
                button.setChecked(True)
            self.message.setText(message)
            self.message.setStyleSheet("color: #c00000;")
            self.message.show()

        if self._take_typed() is False:
            stay("Finish entering the size before switching feature type.")
            return
        label = self.edit.Label
        transaction = App.getActiveTransaction()

        def close_source():
            self.converted = True
            self._close()

        def rollback(error):
            if App.getActiveTransaction() == transaction:
                self.doc.abortTransaction()
                self.doc.recompute()
                _show_again(self.doc, self._vis_before)
            App.Console.PrintError("FreeCAD: %s could not be converted: %s\n" % (label, error))

        try:
            new = replace(self.edit, other.TYPE, self.base, list(self.items), self.size(),
                          before_insert=close_source)
        except Exception as error:
            if self.converted:
                rollback(error)
            else:
                stay(str(error))
            return

        def reopen():
            if App.getActiveTransaction() != transaction:
                return
            try:
                if not open_page(new, transaction=False):
                    rollback("Could not open the replacement feature.")
            except Exception as error:
                rollback(error)

        QtCore.QTimer.singleShot(0, reopen)


def _shown_now(body):
    """{name: shown} of the body's features as the page opens (a pattern left after the Tip stays shown)."""
    try:
        return {o.Name: bool(o.ViewObject.Visibility) for o in body.Group
                if o.ViewObject is not None and o.isDerivedFrom("Part::Feature")}
    except Exception as _fw_err:
        _fw_log("filletpm.py:shown_now", _fw_err)
        return {}


def _show_again(doc, shown):
    for name, on in (shown or {}).items():
        o = doc.getObject(name)
        try:
            if o is not None and o.ViewObject is not None and bool(o.ViewObject.Visibility) != on:
                o.ViewObject.Visibility = on
        except Exception as _fw_err:
            _fw_log("filletpm.py:show_again", _fw_err)


def _dressup_base(feature, base, items):
    # FreeCAD stores a body selection as an empty subelement list plus
    # UseAllEdges. FeaturePython lacks that flag. Persist explicit body
    # selections so reopening cannot confuse them with missing references.
    whole = items == [""]
    if whole and not hasattr(feature, "UseAllEdges"):
        feature.addProperty("App::PropertyBool", "UseAllEdges", "FreeCAD", "Use all body edges")
        feature.setEditorMode("UseAllEdges", 2)
    if hasattr(feature, "UseAllEdges"):
        feature.UseAllEdges = whole
    feature.Base = (base, [] if whole else list(items))


def _swap_dressup(old, type_id, base, items, apply, module=None, before_insert=None):
    """The fillet or chamfer old becomes one of another type in its place; what stands on it stays on it (swaplinks)."""
    from . import swaplinks
    new = old.Document.addObject(module.TYPE if module is not None else type_id, "Chamfer" if type_id == CHAMFER else "Fillet")
    if module is not None:
        module.setup_new(new)

    def fill(f):
        _dressup_base(f, base, items)
        apply(f)
    swaplinks.take_place(old, new, fill, before_insert)
    return new


def replace(old, type_id, base, items, size, before_insert=None):
    """Convert between Fillet and Chamfer within the caller's edit transaction."""
    def set_size(obj):
        if type_id == CHAMFER:
            obj.ChamferType = "Distance and Angle"
            obj.Size = size
            obj.Angle = 45.0
        else:
            obj.Radius = size

    doc = old.Document
    body = old.getParentGeoFeatureGroup()
    new = _swap_dressup(old, type_id, base, items, set_size, before_insert=before_insert)
    _dressup_base(new, base, items)
    set_size(new)
    new.Label = _next_label(doc, "Chamfer" if type_id == CHAMFER else "Fillet", new)
    doc.recompute()
    try:
        tip = body.Tip
        for f in _features(body):
            f.ViewObject.Visibility = f is tip
    except Exception as _fw_err:
        _fw_log("filletpm.py:1779", _fw_err)
    return new


def _next_label(doc, stem, new):
    used = {o.Label for o in doc.Objects if o is not new}
    n = 1
    while "%s%d" % (stem, n) in used:
        n += 1
    return "%s%d" % (stem, n)


class _Escape(QtCore.QObject):
    def __init__(self, panel):
        super().__init__()
        self.panel = panel

    def eventFilter(self, watched, event):
        if not isinstance(event, QtCore.QEvent):
            return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
        t = event.type()
        if t in (QtCore.QEvent.KeyPress, QtCore.QEvent.ShortcutOverride) and event.key() == Qt.Key_Escape \
                and not (event.modifiers() & (Qt.ShiftModifier | Qt.ControlModifier | Qt.AltModifier)):
            if t == QtCore.QEvent.KeyPress and current() is self.panel:
                grip = getattr(getattr(self.panel, "callout", None), "_grip", None)
                if grip is not None and grip.drag is not None:
                    grip.cancel()
                    return True
                QtCore.QTimer.singleShot(0, self.panel.reject)
            return True
        return False


def _feature_type_box(panel, kind):
    """SolidWorks' Feature Type box when a fillet or chamfer is edited: Chamfer and Fillet
    buttons, the feature's own one pressed; the other converts it in place."""
    box = _box("Feature Type")
    row = QtWidgets.QHBoxLayout()
    row.setSpacing(0)
    row.addStretch(1)
    group = QtWidgets.QButtonGroup(box)
    for name, family, tip, this in (
            ("SWFeatureTypeChamfer", "FEATURES_CHAMFER", "Chamfer", CHAMFER),
            ("SWFeatureTypeFillet", "FEATURES_FILLET", "Fillet", FILLET)):
        b = _icon_button(box, name, tip, family)
        group.addButton(b)
        b.setChecked(this == kind)
        if this == kind:
            b.clicked.connect(lambda checked=False, b=b: b.setChecked(True))
        else:
            other = "ChamferPanel" if this == CHAMFER else "FilletPanel"
            b.clicked.connect(lambda checked=False, o=other: panel.convert(globals()[o]))
        row.addWidget(b)
    row.addStretch(1)
    box.layout().addLayout(row)
    return box


_OPTIONS = "FwPageOptions"
_OPTION_DEFAULTS = {"KeepFeatures": True, "RoundCorners": False, "Overflow": "Default"}


def _option_of(feature, name):
    """An option of the fillet or chamfer being edited: its own property, else what OK noted beside it."""
    default = _OPTION_DEFAULTS[name]
    if feature is None:
        return default
    if name in feature.PropertiesList:
        return type(default)(getattr(feature, name))
    noted = (getattr(feature, _OPTIONS, None) or {}).get(name, str(default))
    return noted == "True" if isinstance(default, bool) else noted


def _store_options(feature, options):
    """Note the options the finished feature has no property for (they change nothing on this part), so an
    edit shows them again and a later size takes them up."""
    noted = {k: str(v) for k, v in options.items() if k not in feature.PropertiesList and v != _OPTION_DEFAULTS[k]}
    if _OPTIONS not in feature.PropertiesList:
        if not noted:
            return
        feature.addProperty("App::PropertyMap", _OPTIONS, "FreeCAD", "Options of the feature editor that change nothing here")
        feature.setPropertyStatus(_OPTIONS, ["Hidden", "Output", "NoRecompute"])
    if dict(getattr(feature, _OPTIONS)) != noted:
        setattr(feature, _OPTIONS, noted)


_NO_TANGENT = "FwNoTangentPropagation"


def _tangent_of(feature):
    """Native features have no flag when the choice leaves the shape unchanged."""
    if feature is None:
        return True
    if hasattr(feature, "TangentPropagation"):
        return bool(feature.TangentPropagation)
    if getattr(feature, "Mode", "") == "Face Face" and hasattr(feature, "FollowTangent"):
        from . import offsetchamfer
        return offsetchamfer.runs_on(feature)
    if hasattr(feature, "StopAtTangent"):
        return not feature.StopAtTangent
    return not getattr(feature, _NO_TANGENT, False)


def _store_tangent(feature, enabled):
    """Remember the choice of a feature without the property in its existing OK transaction.

    No geometry depends on this metadata. The page still decides whether
    a subsequent edit needs to switch to a custom feature.
    """
    if hasattr(feature, "TangentPropagation"):
        return
    if _NO_TANGENT not in feature.PropertiesList:
        if enabled:
            return
        feature.addProperty("App::PropertyBool", _NO_TANGENT, "FreeCAD",
                            "Tangent propagation disabled in the feature editor")
        feature.setPropertyStatus(_NO_TANGENT, ["Hidden", "Output", "NoRecompute"])
    if getattr(feature, _NO_TANGENT) != (not enabled):
        setattr(feature, _NO_TANGENT, not enabled)


class _ChamferFlat:
    """The chamfer that stops where Tangent propagation is off: conicfillet's."""
    from . import conicfillet as _cf
    TYPE = _cf.TYPE

    @staticmethod
    def new(body):
        from . import conicfillet
        f = conicfillet.new(body, "Chamfer")
        f.Kind = "Chamfer"
        return f

    @staticmethod
    def setup_new(obj):
        from . import conicfillet
        conicfillet.setup_new(obj)
        obj.Kind = "Chamfer"
        return obj


class FilletPanel(DressUpPanel):
    TYPE = FILLET
    TITLE = "Fillet"
    ICON = "FEATURES_FILLET"
    UNDO = "Fillet"

    FOCUS = "radius"

    def make_boxes(self):
        self.type_buttons = []
        if self.edit is not None:
            # Editing (SolidWorks): no Manual / FilletXpert tabs and no Fillet Type; a Feature
            # Type box with Chamfer and Fillet turns the fillet into a chamfer in place.
            boxes = [_feature_type_box(self, FILLET)]
        else:
            bar = _box("Fillet", bare=True)
            tabs = QtWidgets.QTabBar(bar)
            tabs.setObjectName("SWFilletTabs")
            tabs.addTab("Manual")
            tabs.addTab("FilletXpert")
            tabs.setExpanding(False)
            tabs.setDrawBase(False)
            self.tabs = tabs
            tabs.currentChanged.connect(self._tab)
            holder = QtWidgets.QHBoxLayout()
            holder.addStretch(1)
            holder.addWidget(tabs)          # centred joined buttons (fillettypes-1121, desktop recording)
            holder.addStretch(1)
            _xpert_tabs(tabs)
            bar.layout().addLayout(holder)
            top = _box("Fillet Type")
            row = QtWidgets.QHBoxLayout()
            row.setSpacing(0)
            for i, (tip, family, command) in enumerate(FILLET_TYPES):
                b = _icon_button(top, "SWFilletType%d" % i, tip, family)
                b.setChecked(i == 0)
                if i:
                    b.clicked.connect(lambda checked=False, c=command: self.switch(c))
                else:
                    b.clicked.connect(lambda checked=False, b=b: b.setChecked(True))
                row.addWidget(b)
                self.type_buttons.append(b)
            row.addStretch(1)
            top.layout().addLayout(row)
            boxes = [bar, top]

        items = _box("Items To Fillet")
        self.list = _ItemsList(self, "SWFilletItems")
        items.layout().addWidget(self.list)
        self.toolbar_box = QtWidgets.QCheckBox("Show selection toolbar", items)
        self.toolbar_box.setObjectName("SWFilletSelectionToolbar")
        self.toolbar_box.setChecked(params().GetBool("FilletSelectionToolbar", True))
        self.toolbar_box.toggled.connect(lambda on: self._toolbar_toggled("Fillet", on))
        items.layout().addWidget(self.toolbar_box)
        tangent = QtWidgets.QCheckBox("Tangent propagation", items)
        tangent.setObjectName("SWFilletTangent")
        tangent.setChecked(_tangent_of(self.edit))
        tangent.toggled.connect(lambda on: self._tangent_toggled())
        self.tangent = tangent
        items.layout().addWidget(tangent)
        self._preview_rows(items, "Fillet")

        parms = _box("Fillet Parameters")
        kind = QtWidgets.QComboBox(parms)
        kind.setObjectName("SWFilletSymmetric")
        kind.addItems(["Symmetric", "Asymmetric"])
        self.symmetric = kind
        parms.layout().addWidget(kind)
        self.radius = _spin(parms, "SWFilletRadius", "mm", 0.001, 1e6)
        self.radius.setValue(params().GetFloat("FilletRadius", 10.0) if self.edit is None else self.edit.Radius.Value)
        if self.edit is not None and "Radius" in self.edit.PropertiesList:
            from . import pmvalues
            pmvalues.show_pending_of(self.radius, self.edit, "Radius")
        self.radius.valueChanged.connect(self._radius_changed)
        self.list.currentRowChanged.connect(self._row_changed)
        r_row = QtWidgets.QHBoxLayout()
        r_icon = QtWidgets.QLabel("R", parms)
        r_icon.setToolTip("Radius")
        self.r_icon = r_icon
        r_row.addWidget(r_icon)
        r_row.addWidget(self.radius)
        parms.layout().addLayout(r_row)
        # Asymmetric: Distance 1 and Distance 2 along the two faces, Reverse direction swaps them
        p = params()
        form = QtWidgets.QFormLayout()
        self.fd1 = _spin(parms, "SWFilletDistance1", "mm", 0.001, 1e6)
        self.fd2 = _spin(parms, "SWFilletDistance2", "mm", 0.001, 1e6)
        self.fd1_label = QtWidgets.QLabel("D1", parms)
        self.fd2_label = QtWidgets.QLabel("D2", parms)
        form.addRow(self.fd1_label, self.fd1)
        form.addRow(self.fd2_label, self.fd2)
        parms.layout().addLayout(form)
        self.reverse = QtWidgets.QCheckBox("Reverse direction", parms)
        self.reverse.setObjectName("SWFilletReverse")
        parms.layout().addWidget(self.reverse)
        # Multi Radius Fillet: every item keeps a radius of its own; R is the highlighted item's
        from . import multiradius
        self.radii = {}
        self._row = None
        self.multi_box = QtWidgets.QCheckBox("Multi Radius Fillet", parms)
        self.multi_box.setObjectName("SWFilletMultiRadius")
        from . import setbackfillet
        # a plain fillet FreeWorks makes in passes (OpenCascade refused the edges in one go) opens
        # as the plain fillet it is
        self._split = bool(self.edit is not None and multiradius.is_multi_radius(self.edit)
                           and getattr(self.edit, "InPasses", False))
        if self.edit is not None and not self._split and (multiradius.is_multi_radius(self.edit) or (
                setbackfillet.is_setback_fillet(self.edit) and len(self.edit.ItemRadii))):
            self.multi_box.setChecked(True)
            subs = list(self.edit.Base[1]) if self.edit.Base else []
            for sub, r in zip(subs, self.edit.ItemRadii):
                self.radii[sub] = float(r)
            if subs and subs[-1] in self.radii:
                self.radius.blockSignals(True)
                self.radius.setValue(self.radii[subs[-1]])      # the row the list opens on
                self.radius.blockSignals(False)
        self.multi_box.toggled.connect(self._multi_toggled)
        parms.layout().addWidget(self.multi_box)
        parms.layout().addWidget(QtWidgets.QLabel("Profile:", parms))
        profile = QtWidgets.QComboBox(parms)
        profile.setObjectName("SWFilletProfile")
        profile.addItems(["Circular", "Conic Rho", "Conic Radius", "Curvature Continuous"])
        self.profile = profile
        parms.layout().addWidget(profile)
        form2 = QtWidgets.QFormLayout()
        self.rho = _spin(parms, "SWFilletRho", "", 0.01, 0.99)
        self.conic_radius = _spin(parms, "SWFilletConicRadius", "mm", 0.001, 1e6)
        self.rho_label = QtWidgets.QLabel("Rho", parms)
        self.conic_label = QtWidgets.QLabel("Conic radius", parms)
        form2.addRow(self.rho_label, self.rho)
        form2.addRow(self.conic_label, self.conic_radius)
        parms.layout().addLayout(form2)
        self._load_profile(p)
        for w in (self.fd1, self.fd2, self.rho, self.conic_radius):
            w.valueChanged.connect(lambda v: self.update())
        self.reverse.toggled.connect(lambda on: self.update())
        kind.activated.connect(lambda i: self._shape_changed())
        profile.activated.connect(lambda i: self._shape_changed())
        self._profile_rows()

        setback = self._setback_box()
        partial = self._partial_box()
        options = _box("Fillet Options", collapsed=True)     # SolidWorks opens Fillet with it folded (read 16)
        for text, on in (("Select through faces", False), ("Keep features", True), ("Round corners", False)):
            if text == "Select through faces":
                options.layout().addWidget(self._through_box(options))
                continue
            c = QtWidgets.QCheckBox(text, options)
            c.setChecked(on)
            if text == "Keep features":
                # off: the fillet rolls over the bosses and cuts inside its radius (setbackfillet)
                c.setObjectName("SWFilletKeepFeatures")
                c.setChecked(_option_of(self.edit, "KeepFeatures"))
                c.toggled.connect(lambda on: self.update())
                self.keep = c
                options.layout().addWidget(c)
                continue
            if text == "Round corners":
                # the fillets run round the corners where two of them meet (setbackfillet)
                c.setObjectName("SWFilletRoundCorners")
                c.setChecked(_option_of(self.edit, "RoundCorners"))
                c.toggled.connect(lambda on: self.update())
                self.round = c
                options.layout().addWidget(c)
                continue
            options.layout().addWidget(_greyed(c, NOT_YET))
        options.layout().addWidget(QtWidgets.QLabel("Overflow type:", options))
        # where the fillet would run past a face's edge: Keep edge squeezes the fillet's section
        # so the edge stays, Keep surface trims the fillet at the next face (conicfillet.py)
        self.overflow_buttons = []
        group = QtWidgets.QButtonGroup(options)
        chosen = _option_of(self.edit, "Overflow")
        for i, text in enumerate(("Default", "Keep edge", "Keep surface")):
            r = QtWidgets.QRadioButton(text, options)
            r.setObjectName("SWFilletOverflow%d" % i)
            r.setChecked(text == chosen)
            group.addButton(r)
            r.toggled.connect(lambda on: on and self.update())
            options.layout().addWidget(r)
            self.overflow_buttons.append(r)
        self.manual = boxes[1:] + [items, parms, setback, partial, options]
        if self.edit is not None:
            self.xpert = []
            return boxes + self.manual
        self.xpert = self._xpert_boxes()
        for w in self.xpert:
            w.setVisible(False)
        return boxes[:1] + self.manual + self.xpert

    # --- Partial Edge Parameters (setbackfillet.with_partial): the fillet runs only between a start
    # and an end offset along each edge
    PARTIAL = "SWFillet"

    def _partial_box(self):
        from . import setbackfillet
        name, what = self.PARTIAL, self.TITLE.lower()
        e = self.edit if "PartialStart" in getattr(self.edit, "PropertiesList", ()) else None
        # SolidWorks 2024 (read 16): the group starts open with its title check box off (features-464)
        box = _box("Partial Edge Parameters", collapsed=False)
        self.partial = {}
        self.partial_ref_box, self.partial_refs = {}, {}
        self.partial_tick = QtWidgets.QCheckBox("Partial Edge Parameters", box)
        self.partial_tick.setObjectName(name + "PartialOn")   # pmlayout puts it in the group title
        self.partial_tick.setToolTip("Partial Edge Parameters: the %s runs only part of the edge" % what)
        self.partial_tick.setChecked(e is not None and (setbackfillet.is_partial(e)
                                                        or bool(getattr(e, "PartialItems", []))))
        self.partial_tick.toggled.connect(self._partial_ticked)
        box.layout().addWidget(self.partial_tick)
        # SolidWorks 2024 (our shot fillet-manual-dark): "Start condition:" / "End condition:", each a
        # condition list (Distance Offset first) over its value; the feature keeps FreeCAD's names
        # (setbackfillet.PARTIAL_CONDITIONS), the page shows SolidWorks' (PARTIAL_SHOWN)
        for end in ("Start", "End"):
            label = QtWidgets.QLabel("%s condition:" % end, box)
            label.setObjectName(name + "Partial%sLabel" % end)
            box.layout().addWidget(label)
            kind = QtWidgets.QComboBox(box)
            kind.setObjectName(name + "Partial%s" % end)
            kind.addItems([shown for shown, _stored in PARTIAL_SHOWN])
            kind.setToolTip("%s condition: an offset from the %s of the edge, in mm or in %% of its length, or where "
                            "a reference meets the edge" % (end, "start" if end == "Start" else "end"))
            stored = str(getattr(e, "Partial" + end, "None")) if e is not None else "None"
            kind.setCurrentIndex({"Distance": 1, "Percentage": 2, "Reference": 3}.get(
                stored, 0 if self.partial_tick.isChecked() else 1))
            value = QtWidgets.QDoubleSpinBox(box)
            value.setObjectName(name + "Partial%sValue" % end)
            value.setRange(0.0, 1e6)
            value.setDecimals(2)
            value.setKeyboardTracking(False)      # taken when the typing ends (Enter, Tab, OK)
            value.setValue(float(getattr(e, "Partial%sValue" % end, 0.0)) if e is not None else 0.0)
            box.layout().addWidget(kind)
            box.layout().addWidget(value)
            self.partial[end] = (kind, value)
            # Reference Offset: a pick box in the value's place (a vertex, a point, a plane or a flat face)
            ref = QtWidgets.QListWidget(box)
            ref.setObjectName(name + "Partial%sRef" % end)
            ref.setToolTip("%s reference: a vertex, a point, a plane or a flat face" % end)
            ref.setFixedHeight(26)
            ref.installEventFilter(_Activate(self, "partial:" + end, ref))
            box.layout().addWidget(ref)
            self.partial_ref_box[end] = ref
            link = getattr(e, "Partial%sRef" % end, None) if e is not None else None
            self.partial_refs[end] = (link[0], (list(link[1]) or [""])[0]) if link and link[0] is not None else None
            kind.activated.connect(lambda i, end=end: self._partial_kind_picked(end, i))
            typed = set()       # the user typed in it (the value arrives once the focus has gone); used once
            value.lineEdit().textEdited.connect(lambda text, s=typed: s.add(1))
            value.valueChanged.connect(lambda v, w=value, s=typed: self._partial_value(w, s))
            value.editingFinished.connect(lambda s=typed: QtCore.QTimer.singleShot(0, s.clear))
        self.partial_flip = QtWidgets.QCheckBox("Flip edge direction", box)
        self.partial_flip.setObjectName(name + "PartialFlip")
        self.partial_flip.setChecked(bool(getattr(e, "PartialFlip", False)) if e is not None else False)
        self.partial_flip.toggled.connect(lambda on: self._partial_changed(self.partial_flip.hasFocus()))
        box.layout().addWidget(self.partial_flip)
        self.partial_note = QtWidgets.QLabel("", box)
        self.partial_note.setObjectName(name + "PartialNote")
        self.partial_note.setWordWrap(True)
        box.layout().addWidget(self.partial_note)
        # {None: the offsets of every edge, item: its own}; the fields show those of _partial_sub
        self._partial_sub = None
        self.partial_offsets = {None: self._partial_shown()}
        for sub, row in zip(self.items, getattr(e, "PartialItems", []) if e is not None else []):
            if setbackfillet.partial_of_row(row) is not None:
                self.partial_offsets[sub] = setbackfillet.partial_of_row(row)
        if len(self.partial_offsets) > 1:
            self._partial_item(len(self.items) - 1)      # the row the list opens on
        self.list.currentRowChanged.connect(self._partial_item)
        self.list.itemClicked.connect(lambda item: self._partial_item(self.list.row(item)))
        self._partial_rows()
        return box

    def _partial_shown(self):
        """((stored condition, value), (stored condition, value), flip) in the fields."""
        start, end = ((PARTIAL_SHOWN[max(0, kind.currentIndex())][1], float(value.value()))
                      for kind, value in (self.partial["Start"], self.partial["End"]))
        return start, end, self.partial_flip.isChecked()

    def _partial_item(self, row):
        """An item highlighted: the fields show, and set, the offsets of that edge alone."""
        parts = getattr(self, "partial", None)
        if not parts or any(not alive(k) for k, _v in parts.values()):
            return
        edges = [s for s in self.items if s.startswith("Edge")]
        sub = self.items[row] if 0 <= row < len(self.items) else None
        self._partial_sub = sub if self.partial_tick.isChecked() and sub in edges and len(edges) > 1 else None
        start, end, flip = self.partial_offsets.get(self._partial_sub, self.partial_offsets[None])
        for (kind, value), (stored, number) in ((parts["Start"], start), (parts["End"], end)):
            for w in (kind, value):
                w.blockSignals(True)
            kind.setCurrentIndex([x for _shown, x in PARTIAL_SHOWN].index(stored))
            value.setValue(number)
            for w in (kind, value):
                w.blockSignals(False)
        self.partial_flip.blockSignals(True)
        self.partial_flip.setChecked(flip)
        self.partial_flip.blockSignals(False)
        self._partial_rows()

    def _partial_kind_picked(self, end, index):
        """features-481: Reference Offset chosen: its pick box takes the next pick (SolidWorks)."""
        if index == PARTIAL_REFERENCE:
            self.active = "partial:" + end
            self._fill()
        self._partial_changed()

    def _partial_ref_rows(self):
        for end, ref in getattr(self, "partial_ref_box", {}).items():
            if not alive(ref):
                continue
            picked = self.partial_refs.get(end)
            text = ("%s%s" % (picked[0].Label, "." + picked[1] if picked[1] else "")) if picked else ""
            if [ref.item(i).text() for i in range(ref.count())] != ([text] if text else []):
                ref.clear()
                if text:
                    ref.addItem(text)
            ref.setStyleSheet("QListWidget { background: %s; border-left: 4px solid %s; }"
                              % (PICK_BLUE if getattr(self, "active", "") == "partial:" + end else "white", PARTIAL_PURPLE))

    def _partial_rows(self):
        for end, (kind, value) in self.partial.items():
            value.setSuffix(" %" if kind.currentIndex() == PARTIAL_PERCENT else " mm")
            by_ref = kind.currentIndex() == PARTIAL_REFERENCE
            value.setVisible(not by_ref)
            ref = getattr(self, "partial_ref_box", {}).get(end)
            if ref is not None and alive(ref):
                ref.setVisible(by_ref)
        self._partial_ref_rows()
        edges = [s for s in self.items if s.startswith("Edge")]
        if self._partial_sub not in edges:
            self._partial_sub = None
        if len(edges) < len(self.items):
            text = "The offsets go on picked edges, not on faces."
        elif self._partial_sub is not None:
            text = "These are the offsets of %s." % self.item_names()[self.items.index(self._partial_sub)]
        else:
            text = "These offsets go on every edge. Click an edge in the list to give it its own."
        self.partial_note.setText(text)
        self.partial_note.setVisible(self.partial_tick.isChecked() and (len(edges) > 1 or len(edges) < len(self.items)))

    def _partial_value(self, w, typed):
        """A value changed: by the user (the field has the focus, or its typing just ended) or by code
        (pmlast's last OK'd values, an edit opening). The typing counts once, then is forgotten."""
        by_user = w.hasFocus() or bool(typed)
        typed.clear()
        self._partial_changed(by_user)

    def _partial_changed(self, typed=False):
        """A condition or a value changed. Never greyed (NO DEAD CONTROLS): a value the user types
        while the title box is off ticks it, as they clearly want a partial edge (typed: the field
        had the focus; the last OK'd values put back by pmlast do not tick it)."""
        tick = getattr(self, "partial_tick", None)
        if typed and tick is not None and alive(tick) and not tick.isChecked() and any(
                v.value() > 0 for _k, v in self.partial.values()):
            self._partial_syncing = True
            try:
                tick.setChecked(True)
            finally:
                self._partial_syncing = False
        if getattr(self, "partial_offsets", None):
            self.partial_offsets[self._partial_sub] = self._partial_shown()
        self._partial_rows()
        self.update()

    def _partial_ticked(self, on):
        """The title check box: on runs the fillet between the two offsets, off along the whole edge."""
        parts = getattr(self, "partial", None) or {}
        if getattr(self, "_partial_syncing", False) or any(not alive(k) for k, _v in parts.values()):
            return
        self._partial_changed()

    def partial_on(self):
        """Partial Edge Parameters ticked, with an offset condition on at least one picked edge."""
        parts = getattr(self, "partial", None)
        if not parts or any(not alive(k) for k, _v in parts.values()) or not self.partial_tick.isChecked():
            return False
        rows = [self.partial_offsets.get(s, self.partial_offsets[None]) for s in self.items if s.startswith("Edge")]
        return any(cond[0] != "None" for row in rows for cond in row[:2])

    def _partial_pick(self, obj, sub):
        """features-481: a Reference Offset's box takes a vertex, a point, a plane or a flat face."""
        end = self.active.split(":", 1)[1]
        ok = (sub or "").startswith("Vertex") or (sub or "").startswith("Face") or (not sub and (
            obj.TypeId in ("App::Plane", "PartDesign::Plane", "PartDesign::Point", "App::Point")))
        if ok and (sub or "").startswith("Face"):
            try:
                ok = obj.Shape.getElement(sub).Surface.TypeId == "Part::GeomPlane"
            except Exception:
                ok = False
        if ok and obj is getattr(self, "feature", None):
            ok = False          # the fillet itself cannot be its own reference
        if ok:
            self.partial_refs[end] = (obj, sub or "")
            tick = getattr(self, "partial_tick", None)
            if tick is not None and alive(tick) and not tick.isChecked():
                tick.setChecked(True)
            self._partial_rows()
        return True

    def _put_partial(self, f):
        """The Partial Edge Parameters of the page on the feature."""
        from . import setbackfillet
        if not getattr(self, "partial", None):
            return
        if "StopAtTangent" not in f.PropertiesList:
            try:
                f.Proxy.setup(f)        # an older feature gets the newer rows
            except Exception as _fw_err:
                _fw_log("filletpm.py:partial_setup", _fw_err)
        on, common = self.partial_on(), self.partial_offsets[None]
        for end, (kind, value) in zip(("Start", "End"), common):
            setattr(f, "Partial" + end, kind if on else "None")
            setattr(f, "Partial%sValue" % end, value)
            picked = self.partial_refs.get(end)
            setattr(f, "Partial%sRef" % end, (picked[0], [picked[1]]) if picked else None)
        f.PartialFlip = common[2]
        own = [setbackfillet.partial_row(*self.partial_offsets[s]) if s in self.partial_offsets else "" for s in self.items]
        f.PartialItems = own if on and any(own) else []

    # --- Setback Parameters (setbackfillet.py): vertices where filleted edges meet, and one
    # setback distance per edge at each of them
    def _setback_box(self):
        from . import setbackfillet
        self.active = "items"
        self.list.installEventFilter(_Activate(self, "items", self.list))
        self.setbacks = []      # [vertex name, {edge name: distance or None}] in pick order
        e = self.edit if self.edit is not None and setbackfillet.is_setback_fillet(self.edit) else None
        if e is not None:
            for vname in e.SetbackVertices:
                self.setbacks.append([vname, {}])
            for key, d in zip(e.SetbackEdges, e.SetbackDistances):
                vname, _sep, ename = key.partition(setbackfillet.SEP)
                for entry in self.setbacks:
                    if entry[0] == vname:
                        entry[1][ename] = float(d)
        box = _box("Setback Parameters", collapsed=not self.setbacks)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("D", box))
        self.setback_distance = _spin(box, "SWFilletSetbackDistance", "mm", 0.001, 1e6)
        self.setback_distance.setToolTip("Distance")
        self.setback_distance.setValue(params().GetFloat("FilletSetbackDistance", 2.0 * self.radius.value()))
        self.setback_distance.valueChanged.connect(self._setback_value)
        row.addWidget(self.setback_distance)
        box.layout().addLayout(row)
        self.setback_list = _SetbackList(self, "SWFilletSetbackVertices", self.remove_setback, self.clear_setbacks)
        self.setback_list.setToolTip("Setback Vertices")
        self.setback_list.installEventFilter(_Activate(self, "setback", self.setback_list))
        self.setback_list.currentRowChanged.connect(lambda r: self._fill_distances())
        box.layout().addWidget(self.setback_list)
        self.distance_list = QtWidgets.QListWidget(box)
        self.distance_list.setObjectName("SWFilletSetbackDistances")
        self.distance_list.setToolTip("Setback Distances")
        self.distance_list.setFixedHeight(70)
        self.distance_list.currentRowChanged.connect(self._distance_row)
        box.layout().addWidget(self.distance_list)
        buttons = QtWidgets.QHBoxLayout()
        unassigned = QtWidgets.QPushButton("Set Unassigned", box)
        unassigned.setObjectName("SWFilletSetUnassigned")
        unassigned.clicked.connect(lambda: self._set_distances(False))
        every = QtWidgets.QPushButton("Set All", box)
        every.setObjectName("SWFilletSetAll")
        every.clicked.connect(lambda: self._set_distances(True))
        buttons.addWidget(unassigned)
        buttons.addWidget(every)
        box.layout().addLayout(buttons)
        return box

    def _vertex_name(self, obj, sub):
        """The base's own Vertex<n> for a vertex picked on any feature of the body, else None."""
        if obj is not self.base and obj.TypeId != "PartDesign::Body" and obj not in _features(self.body):
            return None
        try:
            return to_base(self.base, obj, sub)
        except Exception:
            return None

    def _edges_at(self, vname):
        """Names (in the base) of the edges that meet at the base's vertex vname."""
        from . import setbackfillet
        shape = self.base.Shape
        try:
            v = shape.getElement(vname)
        except Exception:
            return []
        out = []
        for e in setbackfillet.vertex_edges(shape, v):
            try:
                kind, i = shape.findSubShape(e)
            except (AttributeError, TypeError, RuntimeError):
                kind, i = None, 0
            if kind != "Edge" or not i:
                i = next((i for i, g in enumerate(shape.Edges, 1) if g.isSame(e)), None)
            if i is not None:
                out.append("Edge%d" % i)
        return out

    def other_pick(self, obj, sub):
        active = getattr(self, "active", "items")
        if active.startswith("partial:"):
            return self._partial_pick(obj, sub)
        if active != "setback":
            return False
        if not sub or not sub.startswith("Vertex") or self.base is None:
            return True         # the box takes vertices only
        name = self._vertex_name(obj, sub)
        if name is None:
            return True
        for entry in self.setbacks:
            if entry[0] == name:
                self.setbacks.remove(entry)     # a second pick takes it out, as in SolidWorks
                return True
        self.setbacks.append([name, dict((e, None) for e in self._edges_at(name))])
        self._setback_row = len(self.setbacks) - 1
        return True

    def _current_setback(self):
        row = self.setback_list.currentRow()
        return self.setbacks[row] if 0 <= row < len(self.setbacks) else None

    def _distance_row(self, row):
        entry = self._current_setback()
        if entry is None:
            return
        names = list(entry[1])
        if 0 <= row < len(names) and entry[1][names[row]] is not None:
            self.setback_distance.blockSignals(True)
            self.setback_distance.setValue(entry[1][names[row]])
            self.setback_distance.blockSignals(False)

    def _setback_value(self, value):
        params().SetFloat("FilletSetbackDistance", value)
        entry = self._current_setback()
        row = self.distance_list.currentRow()
        if entry is not None and 0 <= row < len(entry[1]):
            entry[1][list(entry[1])[row]] = value      # the highlighted edge takes the distance
            self.update()

    def _set_distances(self, every):
        """Set Unassigned: the edges with no distance yet take D; Set All: every edge does."""
        d = self.setback_distance.value()
        for _v, rows in self.setbacks:
            for name in rows:
                if every or rows[name] is None:
                    rows[name] = d
        self.update()

    def remove_setback(self, row):
        if 0 <= row < len(self.setbacks):
            del self.setbacks[row]
            self.update()

    def clear_setbacks(self):
        self.setbacks = []
        self.update()

    def setback_rows(self):
        """(vertex names, Vertex/Edge keys, distances) when every setback is set, else None."""
        from . import setbackfillet
        if not getattr(self, "setbacks", None):
            return None
        verts, keys, dists = [], [], []
        for vname, rows in self.setbacks:
            if not rows or any(d is None for d in rows.values()):
                return None
            verts.append(vname)
            for ename, d in rows.items():
                keys.append(vname + setbackfillet.SEP + ename)
                dists.append(float(d))
        return verts, keys, dists

    def missing(self):
        text = super().missing()
        if text or not getattr(self, "setbacks", None):
            return text
        if self.setback_rows() is None:
            return "Set the setback distances: Set Unassigned or Set All."
        return None

    def _fill_distances(self):
        dl = self.distance_list
        keep = dl.currentRow()
        dl.blockSignals(True)
        dl.clear()
        entry = self._current_setback()
        if entry is not None:
            for k, (ename, d) in enumerate(entry[1].items()):
                dl.addItem("Edge<%d>: %s" % (k + 1, _LengthSpin.text_of(d) if d is not None else ""))
                dl.item(k).setToolTip(ename)
            if 0 <= keep < dl.count():
                dl.setCurrentRow(keep)
        dl.blockSignals(False)

    def page_options(self):
        return {"KeepFeatures": self.keep.isChecked(), "RoundCorners": self.round.isChecked(), "Overflow": self.overflow()}

    def overflow(self):
        for r in getattr(self, "overflow_buttons", []):
            if r.isChecked():
                return r.text()
        return "Default"

    def overflow_needed(self):
        """Keep edge or Keep surface, and the fillet runs past an edge of one of its faces."""
        if self.overflow() == "Default" or self.base is None or self.multi_radius():
            return False
        from . import conicfillet
        try:
            import Part
            shape = self.base.Shape
            for e in self._edges_of_items():
                faces = shape.ancestorsOfType(e, Part.Face)
                if len(faces) != 2:
                    continue
                if conicfillet.overflows(shape, e, faces, self.fd1.value(), self.fd2.value(),
                                         None if self.asymmetric() else self.radius.value()):
                    return True
        except Exception as _fw_err:
            _fw_log("filletpm.py:2290", _fw_err)
            return False
        return False

    def rounds_corners(self):
        """Round corners on and two picked edges meet in a mitre."""
        box = getattr(self, "round", None)
        if box is None or not box.isChecked() or self.base is None or self.conic():
            return False
        from . import multiradius, setbackfillet
        try:
            base = self.base.Shape
            r = self.radius.value()
            radii = [self.radii.get(sub, r) for sub in self.items] if self.multi_radius() else []
            pairs = multiradius.edge_radii(base, base, list(self.items), radii, r)
            return bool(setbackfillet.mitre_corners(base, pairs))
        except Exception as _fw_err:
            _fw_log("filletpm.py:2307", _fw_err)
            return False

    def keeps_over(self):
        """Keep features on and a boss or cut inside the fillet's reach: SolidWorks rounds the
        edge as if the feature were not there and puts the feature back on (setbackfillet.py
        tries FreeCAD's own fillet first)."""
        keep = getattr(self, "keep", None)
        return keep is not None and keep.isChecked() and self._engulfs()

    def rolls_over(self):
        """Keep features off and a boss or cut inside the fillet's reach of the picked edges."""
        keep = getattr(self, "keep", None)
        return keep is not None and not keep.isChecked() and self._engulfs()

    def _engulfs(self):
        if self.base is None or self.conic():
            return False
        from . import setbackfillet
        try:
            shape = self.base.Shape
            inputs = tuple(zip(self.items, self._item_radii()))
            cached = getattr(self, "_reach_check", None)
            if cached and cached[1] == inputs and shape.isEqual(cached[0]):
                return cached[2]
            edges, radii = [], []
            for sub, radius in inputs:
                found = self._edges_of_items_for(sub)
                edges += found
                radii += [radius] * len(found)
            # Full feature expansion always retains the initial faces.
            # Only the geometry builder needs their neighbors.
            result = bool(setbackfillet.engulfed_faces(shape, edges, radii, whole=False))
            self._reach_check = shape, inputs, result
            return result
        except Exception:
            return False

    def _xpert_boxes(self):
        from . import filletxpert
        return filletxpert.boxes(self)

    def _tab(self, index):
        for w in self.manual:
            box_visible(w, index == 0)
        for w in self.xpert:
            box_visible(w, index == 1)
        try:
            from . import filletxpert
            filletxpert.tab_changed(self, index)
        except Exception as _fw_err:
            _fw_log("filletpm.py:2309", _fw_err)

    def size(self):
        if getattr(self, "symmetric", None) is not None and self.asymmetric():
            return max(self.fd1.value(), self.fd2.value())
        return self.radius.value()

    def set_size(self, value):
        if value > 0:
            self.radius.setValue(value)

    # --- Asymmetric and the fillet profiles (conicfillet.py)
    def _load_profile(self, p):
        from . import conicfillet
        e = self.edit if self.edit is not None and conicfillet.is_conic_fillet(self.edit) else None
        vals = ((self.fd1, e.Distance1.Value if e else p.GetFloat("FilletDistance1", 10.0)),
                (self.fd2, e.Distance2.Value if e else p.GetFloat("FilletDistance2", 5.0)),
                (self.rho, e.Rho if e else p.GetFloat("FilletRho", 0.5)),
                (self.conic_radius, e.ConicRadius.Value if e else p.GetFloat("FilletConicRadius", 10.0)))
        for w, v in vals:
            w.blockSignals(True)
            w.setValue(v)
            w.blockSignals(False)
        # a part from before the profiles followed round corners keeps its shape until these change
        self._stops_from = None if e is None or getattr(e, "FollowTangent", False) else \
            (list(e.Base[1]), bool(e.TangentPropagation), not e.Symmetric or e.Profile != "Circular")
        # a fillet that had one radius: Asymmetric starts with it on both sides
        self._from_radius = self.edit is not None and (e is None or e.Symmetric)
        if e is not None:
            self.symmetric.setCurrentIndex(0 if e.Symmetric else 1)
            self.profile.setCurrentIndex(max(0, self.profile.findText(e.Profile)))
            self.reverse.blockSignals(True)
            self.reverse.setChecked(bool(e.Reverse))
            self.reverse.blockSignals(False)

    def asymmetric(self):
        return self.symmetric.currentIndex() == 1

    def profile_name(self):
        return self.profile.currentText()

    def conic(self):
        """True when the fillet needs FreeWorks' own profile feature."""
        return self.asymmetric() or self.profile_name() != "Circular"

    def _profile_rows(self):
        asym = self.asymmetric()
        for w in (self.r_icon, self.radius):
            w.setVisible(not asym)
        for w in (self.fd1, self.fd2, self.fd1_label, self.fd2_label, self.reverse):
            w.setVisible(asym)
        prof = self.profile_name()
        for w in (self.rho, self.rho_label):
            w.setVisible(prof == "Conic Rho")
        for w in (self.conic_radius, self.conic_label):
            w.setVisible(prof == "Conic Radius")
        # one radius per item is for the circular symmetric fillet
        self.multi_box.setVisible(not self.conic())

    def _shape_changed(self):
        if self._from_radius and self.asymmetric():
            self._from_radius = False
            for w in (self.fd1, self.fd2):
                w.blockSignals(True)
                w.setValue(self.radius.value())
                w.blockSignals(False)
        self._profile_rows()
        self.update()

    def _tangent_toggled(self):
        self._profile_rows()
        self.update()

    def stops_at_tangent(self):
        """Tangent propagation off and a picked edge runs on into a tangent one: FreeWorks'
        own fillet makes only the picked edges."""
        if getattr(self, "tangent", None) is None or self.tangent.isChecked() or self.base is None:
            return False
        from . import conicfillet
        try:
            return conicfillet.tangent_continued(self.base.Shape, self._edges_of_items())
        except Exception as _fw_err:
            _fw_log("filletpm.py:2421", _fw_err)
            return False

    def _wanted(self):
        from . import conicfillet, multiradius
        from . import setbackfillet
        if self.conic():
            return conicfillet
        stops = self.stops_at_tangent()
        own = self.setback_rows() is not None or self.multi_radius()
        if (stops and not own or self.overflow_needed()) and self._flat_can():
            return conicfillet      # straight edges between flat faces
        if stops or self.setback_rows() is not None or self.rolls_over() or self.rounds_corners() \
                or self.keeps_over() or self.partial_on():
            return setbackfillet
        if self.multi_radius() or getattr(self, "_split", False):
            return multiradius
        return None

    def try_passes(self, f):
        """OpenCascade refused the edges in one go ("BRep_API: command not done"): SolidWorks
        still makes them, so the fillet becomes FreeWorks' own one that rounds a few chains at a
        time (multiradius.in_passes). True when it is worth building again."""
        if getattr(self, "_split", False) or self._wanted() is not None:
            return False
        if not any(s.startswith("Edge") or s.startswith("Face") for s in self.items):
            return False
        # one edge too: FreeWorks' fillet also tries the ways SolidWorks makes what OpenCascade
        # refuses (an overflowing fillet, a corner of three or more edges: filletrescue.py)
        self._split = True
        return True

    @staticmethod
    def _module_of(f):
        from . import conicfillet, multiradius, setbackfillet
        if conicfillet.is_conic_fillet(f):
            return conicfillet
        if setbackfillet.is_setback_fillet(f):
            return setbackfillet
        if multiradius.is_multi_radius(f):
            return multiradius
        return None

    # --- Multi Radius Fillet
    def multi_radius(self):
        return self.multi_box.isChecked() and not self.conic()

    def _highlighted(self):
        row = getattr(self, "_row", None)
        if row is None or not (0 <= row < len(self.items)):
            row = self.list.currentRow()
        return self.items[row] if 0 <= row < len(self.items) else None

    def _radius_changed(self, value):
        if self.multi_radius():
            sub = self._highlighted()
            if sub is not None:
                self.radii[sub] = value     # SolidWorks: R is the highlighted item's radius
        self.update()

    def _row_changed(self, row):
        if not self.multi_radius() or not (0 <= row < len(self.items)):
            return
        self._row = row
        r = self.radii.get(self.items[row])
        if r is not None:
            self.radius.blockSignals(True)
            self.radius.setValue(r)
            self.radius.blockSignals(False)
        self._draw()

    def _multi_toggled(self, on):
        if on:
            self._group_picks = None
            for sub in self.items:
                self.radii.setdefault(sub, self.radius.value())
        self.update()

    def _add(self, obj, sub):
        before = list(self.items)
        changed = super()._add(obj, sub)
        if changed:
            self._group_picks = None
        if changed and self.multi_radius():
            for name in self.items:
                if name not in before:
                    self.radii[name] = self.radius.value()      # a new item takes the R shown
            self._row = None
        return changed

    def _fill(self):
        self._refill()
        if self._row is not None and 0 <= self._row < self.list.count():
            self.list.blockSignals(True)
            self.list.setCurrentRow(self._row)
            self.list.blockSignals(False)
        sl = getattr(self, "setback_list", None)
        if sl is None or not alive(sl):
            return
        row = sl.currentRow()
        want = getattr(self, "_setback_row", None)
        self._setback_row = None
        sl.blockSignals(True)
        sl.clear()
        for i in range(len(self.setbacks)):
            sl.addItem("Vertex<%d>" % (i + 1))
            sl.item(i).setToolTip(self.setbacks[i][0])
        if want is not None:
            row = want
        if sl.count():
            sl.setCurrentRow(row if 0 <= row < sl.count() else sl.count() - 1)
        sl.blockSignals(False)
        self._fill_distances()
        self.list.setStyleSheet("QListWidget { background: %s; }" % (PICK_BLUE if self.active == "items" else "white"))
        sl.setStyleSheet("QListWidget { background: %s; }" % (PICK_BLUE if self.active == "setback" else "white"))
        if getattr(self, "partial_offsets", None):
            self._partial_rows()

    def _single_feature(self):
        return (getattr(self, "_group_picks", None) == tuple(self.items)
                and not self.multi_radius())

    def item_names(self):
        if self._single_feature():
            return [self._group_label]
        return super().item_names()

    def remove_item(self, row):
        if row == 0 and self._single_feature():
            self.clear_items()
            return
        self._row = None
        super().remove_item(row)

    def clear_items(self):
        self._group_picks = None
        self._row = None
        super().clear_items()

    def callout_rows(self):
        if self.asymmetric():
            return [("Distance 1", self.fd1.value(), self.UNIT, lambda v: v > 0 and self.fd1.setValue(v)),
                    ("Distance 2", self.fd2.value(), self.UNIT, lambda v: v > 0 and self.fd2.setValue(v))]
        if self.multi_radius():
            sub = self._highlighted()
            r = self.radii.get(sub, self.radius.value()) if sub is not None else self.radius.value()
            return [("Radius", r, self.UNIT, self.set_size)]
        return super().callout_rows()

    def _mended(self):
        """An older file: its fillet came out broken, and so did the steps it shares faces with. True when those are whole
        again and FreeWorks' own fillet makes the round."""
        from . import filletrescue
        try:
            if self.edit.TypeId != FILLET or filletrescue.sound(self.edit.Shape, self.base.Shape):
                return False
            return self._mend_steps() and self._native_breaks()
        except Exception as _fw_err:
            _fw_log("filletpm.py:mended", _fw_err)
            return False

    def _mend_steps(self):
        """Rebuilds the steps before this one that a broken fillet spoilt. False: one of them is broken itself."""
        from . import filletrescue
        steps, step = [], self.base
        while step is not None and not step.Shape.isNull() and not filletrescue.whole(step.Shape):
            steps.append(step)
            step = getattr(step, "BaseFeature", None)
        for step in reversed(steps):
            if step.TypeId == FILLET and filletrescue.breaks(step.BaseFeature.Shape, [
                    e for sub in step.Base[1] for e in step.BaseFeature.Shape.getElement(sub).Edges], step.Radius.Value):
                self._broken_before = step.Label
                return False
            step.touch()
            self.doc.recompute([step])
            if not filletrescue.whole(step.Shape):
                return False
        return True

    def _native_breaks(self):
        """FreeCAD's own Fillet would come out broken at these edges: FreeWorks' own one mends it (filletrescue.repaired)."""
        try:
            from . import filletrescue
            edges = self._edges_of_items()
            if not edges or not filletrescue.at_round_corner(self.base.Shape, edges):
                return False
            if self.edit is None and not self._steps_seen and not filletrescue.whole(self.base.Shape):
                self._mend_steps()          # a file whose broken fillet was deleted
                edges = self._edges_of_items()
            self._steps_seen = True
            return filletrescue.breaks(self.base.Shape, edges, self.radius.value())
        except Exception as _fw_err:
            _fw_log("filletpm.py:native breaks", _fw_err)
            return False

    def _make(self):
        f = self.feature
        wanted = self._wanted()
        if wanted is None and self._native_breaks():
            self._split = True
            wanted = self._wanted()
        if f is not None and self._module_of(f) is not wanted:
            if self.edit is None:
                self._drop()
                f = None
            else:
                f = self._retype(f)
        if f is None:
            f = wanted.new(self.body) if wanted is not None else self._new_native()
            try:
                f.ViewObject.Visibility = False
            except Exception as _fw_err:
                _fw_log("filletpm.py:2519", _fw_err)
            self.feature = f
        return f

    def _profile_inputs(self):
        return dict(Kind="Fillet", TangentPropagation=self.tangent.isChecked(),
                    Symmetric=not self.asymmetric(), Distance1=self.fd1.value(),
                    Distance2=self.fd2.value(), Reverse=self.reverse.isChecked(),
                    Profile=self.profile_name(), Overflow=self.overflow(),
                    Rho=self.rho.value(), ConicRadius=self.conic_radius.value(),
                    KeepFeatures=self.keep.isChecked(),
                    FollowTangent=getattr(self, "_stops_from", None) != (self.items, self.tangent.isChecked(), self.conic()))

    def _item_radii(self):
        r = self.radius.value()
        if not self.multi_radius():
            return [float(r)] * len(self.items)
        return [float(self.radii.get(sub, r)) for sub in self.items]

    def _preview_inputs_match(self, f):
        """Avoid dirtying a completed fillet, keeping recompute and all checks."""
        if f.TypeId == FILLET:
            return self._native_inputs_match(f)
        from . import conicfillet, multiradius, pmvalues, setbackfillet
        try:
            whole = self.items == [""]
            if (not f.Base or f.BaseFeature is not self.base or f.Base[0] is not self.base
                    or getattr(f, "UseAllEdges", False) != whole
                    or list(f.Base[1]) != ([] if whole else self.items)
                    or f.ExpressionEngine or "Touched" in f.State
                    or "Touched" in self.base.State or not f.isValid() or f.Shape.isNull()
                    or pmvalues.pending(self.radius) or f.Radius.Value != self.radius.value()):
                return False
            module = self._module_of(f)
            if module is conicfillet:
                for key, value in self._profile_inputs().items():
                    current = getattr(f, key)
                    if getattr(current, "Value", current) != value:
                        return False
                return not self.partial_on() and not setbackfillet.is_partial(f)
            if module is multiradius:
                return (f.InPasses == (not self.multi_radius())
                        and list(f.ItemRadii) == self._item_radii())
        except Exception:
            return False
        return False

    def apply(self, f):
        from . import multiradius, conicfillet, simplefeature
        from . import pmvalues
        if not pmvalues.pending(self.radius):
            simplefeature.put_value(f, "Radius", self.radius.value())    # a radius per configuration stays per configuration
        try:
            pmvalues.link_pending(self.radius, f, "Radius")      # "=R1": the radius follows the Global Variable (Σ)
        except Exception as error:
            _fw_log("filletpm.py:radius equation", error)
            simplefeature.put_value(f, "Radius", self.radius.value())
        if conicfillet.is_conic_fillet(f):
            for key, value in self._profile_inputs().items():
                setattr(f, key, value)
            self._put_partial(f)
            return
        from . import setbackfillet
        if setbackfillet.is_setback_fillet(f):
            r = self.radius.value()
            f.ItemRadii = [float(self.radii.get(sub, r)) for sub in self.items] if self.multi_radius() else []
            f.KeepFeatures = self.keep.isChecked()
            f.RoundCorners = self.round.isChecked()
            f.StopAtTangent = not self.tangent.isChecked()
            verts, keys, dists = self.setback_rows() or ([], [], [])
            f.SetbackVertices = verts
            f.SetbackEdges = keys
            f.SetbackDistances = dists
            self._put_partial(f)
            return
        if multiradius.is_multi_radius(f):
            f.ItemRadii = self._item_radii()
            if hasattr(f, "InPasses"):
                f.InPasses = not self.multi_radius()

    def take_values(self, values):
        if "Radius" in values:
            self.radius.blockSignals(True)
            self.radius.setValue(values["Radius"])
            self.radius.blockSignals(False)

    def remember(self):
        p = params()
        p.SetFloat("FilletRadius", self.radius.value())
        p.SetFloat("FilletDistance1", self.fd1.value())
        p.SetFloat("FilletDistance2", self.fd2.value())
        p.SetFloat("FilletRho", self.rho.value())
        p.SetFloat("FilletConicRadius", self.conic_radius.value())

    def switch(self, command):
        """Another Fillet Type: SolidWorks keeps the picked edges for the new type."""
        picks = [(self.base.Document.Name, self.base.Name, s) for s in self.items if s.startswith("Edge")]
        if self.adopted:        # the body made around an imported solid stays for the new type: the picks are on it
            from . import simplefeature
            simplefeature._adopted[self.doc.Name], self.adopted = self.adopted, ""
        self.reject()

        def start():
            Gui.Selection.clearSelection()
            for doc, name, sub in picks:
                try:
                    Gui.Selection.addSelection(doc, name, sub)
                except Exception as _fw_err:
                    _fw_log("filletpm.py:2604", _fw_err)
            try:
                Gui.runCommand(command, 0)
            except Exception as _fw_err:
                _fw_log("filletpm.py:2608", _fw_err)
        QtCore.QTimer.singleShot(150, start)


class ChamferPanel(DressUpPanel):
    TYPE = CHAMFER
    TITLE = "Chamfer"
    ICON = "FEATURES_CHAMFER"
    UNDO = "Chamfer"

    FOCUS = "d1"

    def make_boxes(self):
        from . import vertexchamfer
        editing_vertex = self.edit is not None and vertexchamfer.is_vertex_chamfer(self.edit)
        first = [_feature_type_box(self, CHAMFER)] if self.edit is not None and not editing_vertex else []
        # The five type buttons (Angle Distance, Distance Distance, Vertex, Offset Face, Face Face) sit
        # 3 + 2 as the E1 2024 and 2026 videos and the engine video show them (chamferrows-1121; AP3's one
        # row was not from a live read).
        top = _box("Chamfer Type")
        grid = QtWidgets.QGridLayout()
        grid.setSpacing(0)
        self.type_buttons = []
        group = QtWidgets.QButtonGroup(top)
        for i, (tip, family, can) in enumerate(CHAMFER_TYPES):
            b = _icon_button(top, "SWChamferType%d" % i, tip, family)
            group.addButton(b)
            if not can:
                _greyed(b, tip + ": " + NOT_YET)
            else:
                b.clicked.connect(lambda checked=False: self._type_changed())
            grid.addWidget(b, i // 3, i % 3)
            self.type_buttons.append(b)
        row = QtWidgets.QHBoxLayout()
        row.addStretch(1)
        row.addLayout(grid)
        row.addStretch(1)
        top.layout().addLayout(row)

        items = _box("Items To Chamfer")
        self.list = _ItemsList(self, "SWChamferItems")
        items.layout().addWidget(self.list)
        # Face Face: SolidWorks' Face Set 1 and Face Set 2 boxes; ff_split of the items are Face Set 1
        self.active = "items"
        self.ff_split = int(getattr(self.edit, "FaceSet1Count", 1))
        self.set1_label = QtWidgets.QLabel("Face Set 1", items)
        self.set1_label.setObjectName("SWChamferFaceSet1Label")
        items.layout().insertWidget(items.layout().indexOf(self.list), self.set1_label)
        self.set2_label = QtWidgets.QLabel("Face Set 2", items)
        self.set2_label.setObjectName("SWChamferFaceSet2Label")
        items.layout().addWidget(self.set2_label)
        self.list2 = _SetTwoList(self, "SWChamferFaceSet2")
        items.layout().addWidget(self.list2)
        self.ff_set = 1
        def watch():
            # installed last, so it sees the click before the page's own box filters (they take it)
            for n, box in ((1, self.list), (2, self.list2)):
                if alive(box):
                    box.viewport().installEventFilter(_FaceSetClick(self, n, box))     # the clicks land there
        watch()
        QtCore.QTimer.singleShot(0, watch)
        for w in (self.set1_label, self.set2_label, self.list2):
            w.setVisible(False)
        self.toolbar_box = QtWidgets.QCheckBox("Show selection toolbar", items)
        self.toolbar_box.setObjectName("SWChamferSelectionToolbar")
        self.face_accelerators = True       # SolidWorks 2024 SP2: face picks get accelerators too
        self.toolbar_box.setChecked(params().GetBool("ChamferSelectionToolbar", True))
        self.toolbar_box.toggled.connect(lambda on: self._toolbar_toggled("Chamfer", on))
        items.layout().addWidget(self.toolbar_box)
        tangent = QtWidgets.QCheckBox("Tangent propagation", items)
        tangent.setObjectName("SWChamferTangent")
        tangent.setChecked(_tangent_of(self.edit))
        tangent.toggled.connect(lambda on: self.update())
        self.tangent = tangent
        items.layout().addWidget(tangent)
        self._preview_rows(items, "Chamfer")

        parms = _box("Chamfer Parameters")
        self.flip = QtWidgets.QCheckBox("Flip direction", parms)
        self.flip.setObjectName("SWChamferFlip")
        self.flip.toggled.connect(lambda on: self.update())
        parms.layout().addWidget(self.flip)
        self.symmetric = QtWidgets.QComboBox(parms)
        self.symmetric.setObjectName("SWChamferSymmetric")
        self.symmetric.addItems(["Symmetric", "Asymmetric"])
        self.symmetric.activated.connect(lambda i: self._type_changed())
        parms.layout().addWidget(self.symmetric)
        form = QtWidgets.QFormLayout()
        self.d1 = _spin(parms, "SWChamferDistance", "mm", 0.001, 1e6)
        self.d2 = _spin(parms, "SWChamferDistance2", "mm", 0.001, 1e6)
        self.angle = _spin(parms, "SWChamferAngle", "°", 0.01, 179.99)
        for w in (self.d1, self.d2):
            w.valueChanged.connect(lambda v: self._size_typed())
        self.angle.valueChanged.connect(lambda v: self.update())
        self.d1_label = QtWidgets.QLabel("D1", parms)
        self.d2_label = QtWidgets.QLabel("D2", parms)
        self.angle_label = QtWidgets.QLabel("A", parms)
        # Vertex: Equal distance, then Distance 1, 2, 3 along the three edges at the corner
        self.equal = QtWidgets.QCheckBox("Equal distance", parms)
        self.equal.setObjectName("SWChamferEqualDistance")
        self.equal.toggled.connect(lambda on: self._type_changed())
        parms.layout().addWidget(self.equal)
        self.d3 = _spin(parms, "SWChamferDistance3", "mm", 0.001, 1e6)
        self.d3.valueChanged.connect(lambda v: self.update())
        self.d3_label = QtWidgets.QLabel("D3", parms)
        form.addRow(self.d1_label, self.d1)
        form.addRow(self.d2_label, self.d2)
        form.addRow(self.d3_label, self.d3)
        form.addRow(self.angle_label, self.angle)
        # Face Face: Chord Width (the width of the flat) and Hold Line (the line it runs out on)
        self.width = _spin(parms, "SWChamferChordWidth", "mm", 0.001, 1e6)
        self.width.setValue(self.edit.ChordWidth.Value if hasattr(self.edit, "ChordWidth")
                            else params().GetFloat("ChamferChordWidth", 10.0))
        self.width.valueChanged.connect(lambda v: self.update())
        self.width_label = QtWidgets.QLabel("W", parms)
        self.width_label.setToolTip("Chord width")
        form.addRow(self.width_label, self.width)
        parms.layout().addLayout(form)
        link = getattr(self.edit, "HoldLines", None)
        self.holds = list(link[1]) if link else []
        self.hold_label = QtWidgets.QLabel("Hold line:", parms)
        self.hold_list = _HoldList(self, "SWChamferHoldLine")
        self.hold_list.setToolTip("Hold line: a straight edge on a picked face, where the chamfer ends")
        self.hold_list.installEventFilter(_Activate(self, "hold", self.hold_list))
        parms.layout().addWidget(self.hold_label)
        parms.layout().addWidget(self.hold_list)
        # Offset Face: Multi Distance, every item its own distances (D is the highlighted item's)
        self.multi_box = QtWidgets.QCheckBox("Multi Distance Chamfer", parms)
        self.multi_box.setObjectName("SWChamferMultiDistance")
        own = list(getattr(self.edit, "ItemDistances", []))
        self.sizes = {s: pair for s, pair in zip(self.items, zip(own, getattr(self.edit, "ItemDistances2", [])))}
        self._row = None
        self.multi_box.setChecked(bool(own))
        self.multi_box.toggled.connect(self._multi_toggled)
        self.list.currentRowChanged.connect(self._size_row)
        self.list.itemClicked.connect(lambda item: self._size_row(self.list.row(item)))
        parms.layout().addWidget(self.multi_box)
        options = _box("Chamfer Options", collapsed=True)
        options.layout().addWidget(self._through_box(options))
        # off: the bosses and cuts the chamfer runs into are taken out (conicfillet's flat profile)
        c = QtWidgets.QCheckBox("Keep features", options)
        c.setObjectName("SWChamferKeepFeatures")
        c.setChecked(_option_of(self.edit, "KeepFeatures"))
        c.toggled.connect(lambda on: self.update())
        self.keep = c
        options.layout().addWidget(c)

        p = params()
        self.equal.blockSignals(True)
        self.equal.setChecked(p.GetBool("ChamferVertexEqual", True))
        self.equal.blockSignals(False)
        self.d3.blockSignals(True)
        self.d3.setValue(p.GetFloat("ChamferSize3", 10.0))
        self.d3.blockSignals(False)
        from . import offsetchamfer
        method = "Distances"
        if self.edit is not None and offsetchamfer.is_offset_chamfer(self.edit):
            kind = self.edit.Mode
            d1, d2, a = self.edit.Distance1.Value, self.edit.Distance2.Value, 45.0
            self.flip.blockSignals(True)
            self.flip.setChecked(bool(self.edit.FlipDirection))
            self.flip.blockSignals(False)
            sym = bool(self.edit.Symmetric)
            method = str(getattr(self.edit, "Method", method))
            if self.items and self.items[-1] in self.sizes:
                d1, d2 = self.sizes[self.items[-1]]     # Multi Distance: the row the list opens on
        elif editing_vertex:
            kind = "Vertex"
            d1, d2, a = self.edit.Distance1.Value, self.edit.Distance2.Value, 45.0
            for w, v in ((self.equal, self.edit.EqualDistance),):
                w.blockSignals(True)
                w.setChecked(bool(v))
                w.blockSignals(False)
            self.d3.blockSignals(True)
            self.d3.setValue(self.edit.Distance3.Value)
            self.d3.blockSignals(False)
        elif self.edit is not None and getattr(self.edit, "Kind", "") == "Chamfer":
            kind = "Distance and Angle" if self.edit.ChamferAngle.Value else (
                "Equal distance" if self.edit.Symmetric else "Two distances")
            d1, d2 = self.edit.Distance1.Value, self.edit.Distance2.Value
            a = self.edit.ChamferAngle.Value or 45.0
            self.flip.blockSignals(True)
            self.flip.setChecked(bool(self.edit.Reverse))
            self.flip.blockSignals(False)
        elif self.edit is not None:
            kind = self.edit.ChamferType
            d1, d2, a = arcfillet.typed(self.edit.Size.Value), arcfillet.typed(self.edit.Size2.Value), self.edit.Angle.Value
            self.flip.blockSignals(True)
            self.flip.setChecked(bool(getattr(self.edit, "FlipDirection", False)))
            self.flip.blockSignals(False)
        else:
            kind = p.GetString("ChamferType", "Distance and Angle")
            d1, d2, a = p.GetFloat("ChamferSize", 10.0), p.GetFloat("ChamferSize2", 10.0), p.GetFloat("ChamferAngle", 45.0)
            if self.edit is None and p.GetString("ChamferMode", "") in offsetchamfer.MODES:
                kind = p.GetString("ChamferMode", "")      # SolidWorks starts on the last type
                method = p.GetString("ChamferFaceMethod", method)
        for w, v in ((self.d1, d1), (self.d2, d2), (self.angle, a)):
            w.blockSignals(True)
            w.setValue(v)
            w.blockSignals(False)
        self.type_buttons[{"Distance and Angle": 0, "Vertex": 2, "Offset Face": 3, "Face Face": 4}.get(kind, 1)].setChecked(True)
        if kind in offsetchamfer.MODES:
            if self.edit is None:
                sym = p.GetBool("ChamferOffsetSymmetric", True)
            self._size_choices()
            self.symmetric.setCurrentIndex(self.symmetric.findText(method) if kind == "Face Face" and method != "Distances"
                                           else 0 if sym else 1)
        else:
            self.symmetric.setCurrentIndex(1 if kind == "Two distances" else 0)
        self.partial_box = self._partial_box()
        self._rows()
        return first + [top, items, parms, self.partial_box, options]

    def page_options(self):
        return {"KeepFeatures": self.keep.isChecked()}

    def vertex_mode(self):
        return len(self.type_buttons) > 2 and self.type_buttons[2].isChecked()

    def type_index(self):
        return next((i for i, b in enumerate(self.type_buttons) if b.isChecked()), 1)

    def mode(self):
        """SolidWorks' chamfer type: Angle Distance, Distance Distance, Vertex, Offset Face, Face Face."""
        return CHAMFER_TYPES[self.type_index()][0]

    def _mixed_chamfer_rim(self):
        from . import conicfillet
        if self.base is None or not self.items or self.items == [""]:
            return False
        angle = self.kind() == "Distance and Angle"
        editing_flat = conicfillet.is_conic_fillet(getattr(self, "edit", None))
        if not editing_flat:
            if angle and abs(self.angle.value() - 45.) < 1.e-9:
                return False
            if not angle and (self.kind() != "Two distances" or abs(self.d1.value() - self.d2.value()) < 1.e-9):
                return False
        try:
            return self._check_rim_sides(angle)
        except Exception as error:
            _fw_log("filletpm.py:chamfer sides", error)
            return False

    def _check_rim_sides(self, angle):
        from . import conicfillet
        shape, names = self.base.Shape, tuple(self.items)
        cached = getattr(self, "_mixed_check", None)
        if cached and cached[1:3] == (names, angle) and shape.isEqual(cached[0]):
            return cached[3]
        result = bool(conicfillet.rim_swaps(shape, self._edges_of_items(), angle))
        self._mixed_check = shape, names, angle, result
        return result

    def _wanted(self):
        """The Python feature module this type needs, else None (FreeCAD's Chamfer)."""
        from . import vertexchamfer, offsetchamfer, conicfillet
        wanted = {2: vertexchamfer, 3: offsetchamfer, 4: offsetchamfer}.get(self.type_index())
        if wanted is None and getattr(self, "_own_way", None) == self._own_inputs():
            return _ChamferFlat     # FreeCAD had refused these
        if wanted is None and self._flat_can() and (self._mixed_chamfer_rim() or self._engulfs_chamfer()):
            return _ChamferFlat     # a round edge (a hole's rim): FreeCAD's Chamfer makes it
        if wanted is None and getattr(self, "tangent", None) is not None and not self.tangent.isChecked() \
                and self.base is not None:
            try:
                if conicfillet.tangent_continued(self.base.Shape, self._edges_of_items()):
                    return _ChamferFlat
            except Exception as _fw_err:
                _fw_log("filletpm.py:2787", _fw_err)
        return wanted

    def _own_inputs(self):
        return (self.base, tuple(self.items), self.kind(), self.d1.value(), self.d2.value(), self.angle.value(), self.flip.isChecked(),
                self.keep.isChecked())

    def try_passes(self, f):
        """FreeCAD refuses many chamfers of a boss's or cut's own edges where another cut or its rounded rim runs into them.
        FreeWorks' own chamfer makes them on that boss's or cut's body. True when it is worth building again."""
        if f is None or f.TypeId != CHAMFER or not self.keep.isChecked():
            return False
        try:
            from . import inparts, ownround
            if ownround.remade(f) is None and inparts.made(f) is None:
                return False
        except Exception as error:
            _fw_log("filletpm.py:own chamfer", error)
            return False
        self._own_way = self._own_inputs()
        return True

    def _engulfs_chamfer(self):
        """A boss or cut inside the chamfer's reach of the picked edges: Keep features decides
        (on: chamfered as if it were not there and put back; off: taken out), as in SolidWorks."""
        if getattr(self, "keep", None) is None or self.base is None:
            return False
        from . import conicfillet, setbackfillet
        try:
            # Use the same search radius as the actual chamfer. A hidden D2
            # can remember a previous asymmetric edit and must not affect this.
            kind = self.kind()
            reach = self.d1.value()
            if kind == "Two distances":
                reach = max(reach, self.d2.value())
            elif kind == "Distance and Angle":
                reach = conicfillet._angle_reach(reach, self.angle.value())
            shape, names = self.base.Shape, tuple(self.items)
            cached = getattr(self, "_reach_check", None)
            if cached and cached[1:3] == (names, reach) and shape.isEqual(cached[0]):
                return cached[3]
            edges = self._edges_of_items()
            # Only presence matters here. Growing each seed to its full
            # feature cannot turn a nonempty result into an empty one.
            result = bool(setbackfillet.engulfed_faces(
                shape, edges, [reach] * len(edges), whole=False))
            self._reach_check = shape, names, reach, result
            return result
        except Exception as _fw_err:
            _fw_log("filletpm.py:2843", _fw_err)
            return False

    @staticmethod
    def _module_of(f):
        from . import vertexchamfer, offsetchamfer, conicfillet
        if vertexchamfer.is_vertex_chamfer(f):
            return vertexchamfer
        if offsetchamfer.is_offset_chamfer(f):
            return offsetchamfer
        if conicfillet.is_conic_fillet(f):
            return _ChamferFlat
        return None

    def kind(self):
        if self.vertex_mode():
            return "Vertex"
        if self.type_buttons[0].isChecked():
            return "Distance and Angle"
        return "Two distances" if self.symmetric.currentIndex() == 1 else "Equal distance"

    # Partial Edge Parameters (Offset Face): the Fillet page's own group
    PARTIAL = "SWChamfer"
    _partial_box = FilletPanel._partial_box
    _partial_shown = FilletPanel._partial_shown
    _partial_item = FilletPanel._partial_item
    _partial_kind_picked = FilletPanel._partial_kind_picked
    _partial_ref_rows = FilletPanel._partial_ref_rows
    _partial_rows = FilletPanel._partial_rows
    _partial_value = FilletPanel._partial_value
    _partial_changed = FilletPanel._partial_changed
    _partial_ticked = FilletPanel._partial_ticked
    _partial_pick = FilletPanel._partial_pick
    _put_partial = FilletPanel._put_partial

    def partial_on(self):
        return self.mode() == "Offset Face" and FilletPanel.partial_on(self)

    def _boxes_for_type(self):
        if getattr(self, "partial_box", None) is not None:
            box_visible(self.partial_box, self.mode() == "Offset Face")

    def method(self):
        """What sets the size of a Face Face chamfer (offsetchamfer.METHODS)."""
        text = self.symmetric.currentText()
        return text if self.mode() == "Face Face" and text in ("Chord Width", "Hold Line") else "Distances"

    def _size_choices(self):
        """Face Face has two more ways to give the size."""
        want = ["Symmetric", "Asymmetric"] + (["Chord Width", "Hold Line"] if self.mode() == "Face Face" else [])
        if self.symmetric.count() != len(want):
            index = self.symmetric.currentIndex()
            self.symmetric.blockSignals(True)
            self.symmetric.clear()
            self.symmetric.addItems(want)
            self.symmetric.setCurrentIndex(index if 0 <= index < len(want) else 0)
            self.symmetric.blockSignals(False)

    # --- Multi Distance (Offset Face)
    def multi_distance(self):
        return self.multi_box.isChecked() and self.mode() == "Offset Face"

    def _multi_toggled(self, on):
        if on:
            for sub in self.items:
                self.sizes.setdefault(sub, (self.d1.value(), self.d2.value()))
        self.update()

    def _size_typed(self):
        row = self.list.currentRow() if self._row is None else self._row
        if self.multi_distance() and 0 <= row < len(self.items):
            self.sizes[self.items[row]] = (self.d1.value(), self.d2.value())
        self.update()

    def _size_row(self, row):
        if not self.multi_distance() or not 0 <= row < len(self.items):
            return
        self._row = row
        for w, v in zip((self.d1, self.d2), self.sizes.get(self.items[row], (self.d1.value(), self.d2.value()))):
            w.blockSignals(True)
            w.setValue(v)
            w.blockSignals(False)
        self._draw()

    def _item_sizes(self):
        if not self.multi_distance():
            return [], []
        rows = [self.sizes.get(s, (self.d1.value(), self.d2.value())) for s in self.items]
        return [float(a) for a, _b in rows], [float(b) for _a, b in rows]

    def other_pick(self, obj, sub):
        active = getattr(self, "active", "items")
        if active.startswith("partial:"):
            return self._partial_pick(obj, sub)
        if active != "hold":
            return False
        if self.base is not None and (sub or "").split(".")[-1].startswith("Edge"):
            try:
                name = to_base(self.base, obj, sub)
            except Exception:
                name = None
            if name in self.holds:
                self.holds.remove(name)     # a second pick takes it out, as in SolidWorks
            elif name is not None:
                self.holds.append(name)
        return True         # the box takes edges only

    def _rows(self):
        kind = self.kind()
        self._size_choices()
        method = self.method()
        angle = kind == "Distance and Angle"
        vertex = kind == "Vertex"
        three = vertex and not self.equal.isChecked()
        self.symmetric.setVisible(not angle and not vertex)
        self.equal.setVisible(vertex)
        self.flip.setVisible(not vertex and method == "Distances")
        for w in (self.d1, self.d1_label):
            w.setVisible(method == "Distances")
        for w in (self.width, self.width_label):
            w.setVisible(method == "Chord Width")
        for w in (self.hold_label, self.hold_list):
            w.setVisible(method == "Hold Line")
        self.multi_box.setVisible(self.mode() == "Offset Face")
        self._boxes_for_type()
        self.d1_label.setText("D1" if kind == "Two distances" or three else "D")
        self.d2.setVisible(kind == "Two distances" or three)
        self.d2_label.setVisible(kind == "Two distances" or three)
        self.d3.setVisible(three)
        self.d3_label.setVisible(three)
        self.angle.setVisible(angle)
        self.angle_label.setVisible(angle)

    def _type_changed(self):
        # Vertex takes corners, Face Face faces, the other types edges and faces: the other kind
        # of item goes
        vertex = self.vertex_mode()
        self.items = [s for s in self.items if s.startswith("Vertex") == vertex]
        if self.mode() == "Face Face":
            self.items = [s for s in self.items if s.startswith("Face")]
            self.ff_split = min(max(self.ff_split, 1), max(len(self.items) - 1, 1))
            self.ff_set = 2 if len(self.items) == 1 else 1
        # the next pick goes to the hold line once both sets have a face
        self.active = "hold" if self.method() == "Hold Line" and len(self.items) > 1 and not self.holds else "items"
        self._row = None
        self._rows()
        self.update()
        self._fill()

    def start_with(self, picks):
        # the page opens on the last used type: where that one cannot take what is picked already, it
        # opens on the last one that can (edges were dropped by Face Face and Vertex)
        subs = [(sub or "").split(".")[-1] for _obj, sub in picks]
        corners = [s for s in subs if s.startswith("Vertex")]
        if self.mode() == "Face Face" and corners and len(corners) == len(subs):
            self.type_buttons[2].setChecked(True)
            self._rows()
        elif len(corners) < len(subs) and (self.vertex_mode() or (
                self.mode() == "Face Face" and any(not s.startswith("Face") for s in subs))):
            last = params().GetString("ChamferType", "Distance and Angle")
            self.type_buttons[0 if last == "Distance and Angle" else 1].setChecked(True)
            self._rows()
        super().start_with(picks)

    def missing(self):
        if self.vertex_mode():
            return None if self.items else "Select vertices to chamfer."
        if self.mode() == "Face Face":
            if not 0 < self.ff_split < len(self.items):
                return "Select two faces: Face Set 1, then Face Set 2."
            if self.method() == "Hold Line" and not self.holds:
                return "Select the hold line: an edge on one of the two faces."
            return None
        return super().missing()

    def remove_item(self, row):
        if self.mode() == "Face Face" and row < self.ff_split and len(self.items) > 1:
            self.ff_split = max(self.ff_split - 1, 0)
        self._row = None
        super().remove_item(row)

    def _add(self, obj, sub):
        if getattr(self, "active", "items") != "items":
            return self.other_pick(*refplane.resolve(obj, sub or ""))
        if not self.vertex_mode():
            last = (sub or "").split(".")[-1]
            if self.mode() == "Face Face":
                if not last.startswith("Face"):
                    return False
                key = to_base(self.base, *refplane.resolve(obj, sub or ""))
                split = min(self.ff_split, len(self.items))
                if key in self.items:
                    if self.items.index(key) < split:
                        self.ff_split = split - 1
                    return super()._add(obj, sub)       # picked again: it goes
                done = super()._add(obj, sub)
                if done and (self.ff_set == 1 or split == 0):
                    # the face goes to the end of Face Set 1, Face Set 2 stays
                    self.items.insert(split, self.items.pop())
                    self.ff_split = split + 1
                    if split == 0:
                        self.ff_set = 2     # the first face of Set 1: the next pick is Set 2's
                if done and self.method() == "Hold Line" and len(self.items) == 2 and not self.holds:
                    self.active = "hold"
                self._fill()
                return done
            if not last.startswith("Vertex"):
                before = list(self.items)
                done = super()._add(obj, sub)
                if done:
                    self._row = None
                    for name in self.items:
                        if name not in before:
                            self.sizes[name] = (self.d1.value(), self.d2.value())   # a new item takes the D shown
                return done
            if self.items or self.edit is not None:
                return False
            # a corner picked first (or before any edge): the Vertex chamfer it asks for
            self.type_buttons[2].blockSignals(True)
            self.type_buttons[2].setChecked(True)
            self.type_buttons[2].blockSignals(False)
            self._rows()
        obj, sub = refplane.resolve(obj, sub or "")
        if not sub or not sub.startswith("Vertex") or self.base is None:
            return False
        if obj is not self.base and obj.TypeId != "PartDesign::Body" and obj not in _features(self.body):
            return False
        try:
            name = to_base(self.base, obj, sub)
        except Exception:
            return False
        if name is None:
            return False
        if name in self.items:
            self.items.remove(name)
        else:
            self.items.append(name)
        return True

    def _fill(self):
        two = getattr(self, "list2", None)
        try:
            ff = two is not None and self.mode() == "Face Face"
        except Exception:
            ff = False
        if two is not None:
            for w in (self.set1_label, self.set2_label, two):
                w.setVisible(ff)
        active = getattr(self, "active", "items")
        if getattr(self, "partial_offsets", None):
            self._partial_rows()
        hold = getattr(self, "hold_list", None)
        if hold is not None:
            hold.blockSignals(True)
            hold.clear()
            hold.addItems(["Edge<%d>" % (i + 1) for i in range(len(self.holds))])
            hold.blockSignals(False)
            hold.setStyleSheet("QListWidget { background: %s; }" % (PICK_BLUE if active == "hold" else "white"))
        if not ff:
            self._refill()
            self.list.setStyleSheet("QListWidget { background: %s; }" % (PICK_BLUE if active == "items" else "white"))
            return
        names = self.item_names()
        for box, part, n in ((self.list, names[:self.ff_split], 1), (two, names[self.ff_split:], 2)):
            box.blockSignals(True)
            box.clear()
            for x in part:
                box.addItem(x)
            box.blockSignals(False)
            on = getattr(self, "ff_set", 1) == n and active == "items"
            box.setStyleSheet("QListWidget { background: %s; }" % (PICK_BLUE if on else "white"))

    def item_names(self):
        if self.vertex_mode():
            return ["Vertex<%d>" % (i + 1) for i in range(len(self.items))]
        return super().item_names()

    def _edges_of_items(self):
        if self.vertex_mode():
            return [e for sub in self.items for e in self._edges_of_items_for(sub)]
        return super()._edges_of_items()

    def _edges_of_items_for(self, sub):
        if sub.startswith("Vertex"):
            try:
                from .vertexchamfer import incident_edges
                shape = self.base.Shape
                return incident_edges(shape, shape.getElement(sub))
            except Exception as _fw_err:
                _fw_log("filletpm.py:2950", _fw_err)
                return []
        return super()._edges_of_items_for(sub)

    # --- the feature: FreeCAD's Chamfer, or a Python one (Vertex, Offset Face, Face Face)
    def _make(self):
        f = self.feature
        wanted = self._wanted()
        if f is not None and self._module_of(f) is not wanted:
            if self.edit is None:
                self._drop()
                f = None
            else:
                f = self._retype(f)
        if f is None:
            f = wanted.new(self.body) if wanted is not None else self._new_native()
            try:
                f.ViewObject.Visibility = False
            except Exception as _fw_err:
                _fw_log("filletpm.py:2925", _fw_err)
            self.feature = f
        return f

    def callout_name(self):
        return "Distance"

    def callout_rows(self):
        kind = self.kind()
        if self.method() == "Chord Width":
            return [("Chord width", self.width.value(), "mm", self.set_size)]
        if self.method() == "Hold Line":
            return []
        if kind == "Vertex":
            if self.equal.isChecked():
                return [("Distance", self.d1.value(), "mm", self.set_size)]
            return [("Distance 1", self.d1.value(), "mm", self.set_size),
                    ("Distance 2", self.d2.value(), "mm", self._set_d2),
                    ("Distance 3", self.d3.value(), "mm", lambda v: v > 0 and self.d3.setValue(v))]
        if kind == "Distance and Angle":
            return [("Distance", self.d1.value(), "mm", self.set_size),
                    ("Angle", self.angle.value(), "deg", self._set_angle)]
        if kind == "Two distances":
            return [("Distance 1", self.d1.value(), "mm", self.set_size),
                    ("Distance 2", self.d2.value(), "mm", self._set_d2)]
        return [("Distance", self.d1.value(), "mm", self.set_size)]

    def _set_angle(self, value):
        if 0 < value < 180:
            self.angle.setValue(value)

    def _set_d2(self, value):
        if value > 0:
            self.d2.setValue(value)

    def size(self):
        return self.width.value() if self.method() == "Chord Width" else self.d1.value()

    def set_size(self, value):
        if value > 0:
            (self.width if self.method() == "Chord Width" else self.d1).setValue(value)

    def _preview_inputs_match(self, f):
        """Skip identical assignments, never the document recompute or validity checks."""
        if f.TypeId == CHAMFER:
            return self._native_inputs_match(f)
        try:
            whole = self.items == [""]
            if (not f.Base or f.BaseFeature is not self.base or f.Base[0] is not self.base
                    or getattr(f, "UseAllEdges", False) != whole
                    or list(f.Base[1]) != ([] if whole else self.items)
                    or f.ExpressionEngine or "Touched" in f.State
                    or "Touched" in self.base.State or not f.isValid() or f.Shape.isNull()
                    or f.Distance1.Value != self.d1.value() or f.Distance2.Value != self.d2.value()):
                return False
            module = self._module_of(f)
            if module is _ChamferFlat:
                kind = self.kind()
                angle = self.angle.value() if kind == "Distance and Angle" else 0.0
                keep = self.keep.isChecked() if getattr(self, "keep", None) is not None else True
                return (f.Kind == "Chamfer" and f.TangentPropagation == self.tangent.isChecked()
                        and f.KeepFeatures == keep and f.Symmetric == (kind != "Two distances")
                        and f.ChamferAngle.Value == angle and f.Reverse == self.flip.isChecked())
            from . import offsetchamfer, setbackfillet, vertexchamfer
            if module is offsetchamfer:
                return (f.Mode == self.mode() and f.Symmetric == (self.symmetric.currentIndex() != 1)
                        and f.FlipDirection == self.flip.isChecked() and f.Method == self.method()
                        and f.ChordWidth.Value == self.width.value() and f.FaceSet1Count == self.ff_split
                        and f.KeepFeatures == self.keep.isChecked()
                        and f.StopAtTangent != self.tangent.isChecked() and f.FollowTangent == self.tangent.isChecked()
                        and (list(f.ItemDistances), list(f.ItemDistances2)) == self._item_sizes()
                        and self.method() != "Hold Line" and not self.partial_on() and not setbackfillet.is_partial(f))
            if module is vertexchamfer:
                return (f.EqualDistance == self.equal.isChecked() and f.Distance3.Value == self.d3.value()
                        and f.KeepFeatures == self.keep.isChecked())
        except Exception:
            return False
        return False

    def apply(self, f):
        from . import vertexchamfer, offsetchamfer, conicfillet
        if conicfillet.is_conic_fillet(f):
            kind = self.kind()
            f.Kind = "Chamfer"
            f.TangentPropagation = self.tangent.isChecked()
            if hasattr(f, "KeepFeatures"):
                f.KeepFeatures = self.keep.isChecked() if getattr(self, "keep", None) is not None else True
            f.Symmetric = kind != "Two distances"
            f.Distance1 = self.d1.value()
            f.Distance2 = self.d2.value()
            f.ChamferAngle = self.angle.value() if kind == "Distance and Angle" else 0.0
            f.Reverse = self.flip.isChecked()
            return
        if offsetchamfer.is_offset_chamfer(f):
            if "StopAtTangent" not in f.PropertiesList:
                f.Proxy.setup(f)        # an older feature gets the newer options
            f.Mode = self.mode()
            f.Symmetric = self.symmetric.currentIndex() != 1
            f.Distance1 = self.d1.value()
            f.Distance2 = self.d2.value()
            f.FlipDirection = self.flip.isChecked()
            f.KeepFeatures = self.keep.isChecked()
            f.StopAtTangent = not self.tangent.isChecked()
            f.FollowTangent = self.tangent.isChecked()
            f.Method = self.method()
            f.ChordWidth = self.width.value()
            f.HoldLines = (self.base, list(self.holds)) if self.method() == "Hold Line" else None
            f.FaceSet1Count = self.ff_split
            f.ItemDistances, f.ItemDistances2 = self._item_sizes()
            self._put_partial(f)
            return
        if vertexchamfer.is_vertex_chamfer(f):
            f.EqualDistance = self.equal.isChecked()
            f.Distance1 = self.d1.value()
            f.Distance2 = self.d2.value()
            f.Distance3 = self.d3.value()
            f.KeepFeatures = self.keep.isChecked()
            return
        f.ChamferType = self.kind()
        from . import simplefeature
        for name, box in (("Size", self.d1), ("Size2", self.d2), ("Angle", self.angle)):
            simplefeature.put_value(f, name, box.value())       # a value per configuration stays per configuration
        if hasattr(f, "FlipDirection"):
            f.FlipDirection = self.flip.isChecked()

    def take_values(self, values):
        if "Size" in values:
            self.d1.blockSignals(True)
            self.d1.setValue(values["Size"])
            self.d1.blockSignals(False)

    def remember(self):
        p = params()
        p.SetBool("ChamferVertexEqual", self.equal.isChecked())
        p.SetFloat("ChamferSize3", self.d3.value())
        from . import offsetchamfer
        p.SetString("ChamferMode", self.mode())
        if self.mode() in offsetchamfer.MODES:
            p.SetBool("ChamferOffsetSymmetric", self.symmetric.currentIndex() != 1)
            if self.mode() == "Face Face":
                p.SetString("ChamferFaceMethod", self.method())
                p.SetFloat("ChamferChordWidth", self.width.value())
            p.SetFloat("ChamferSize", self.d1.value())
            p.SetFloat("ChamferSize2", self.d2.value())
            return
        if self.kind() == "Vertex":
            p.SetFloat("ChamferSize", self.d1.value())
            return
        p.SetString("ChamferType", self.kind())
        p.SetFloat("ChamferSize", self.d1.value())
        p.SetFloat("ChamferSize2", self.d2.value())
        p.SetFloat("ChamferAngle", self.angle.value())


class ShellPanel(DressUpPanel):
    """SolidWorks' Shell: Parameters (thickness first, Faces to Remove, Shell outward, Show
    preview), Multi-thickness Settings (a thickness and the faces that get it). With no
    multi-thickness faces the feature is FreeCAD's Thickness; with some it is FreeWorks'
    multi-thickness shell (multishell.py), FreeCAD's Thickness having one wall thickness."""

    TYPE = SHELL
    TITLE = "Shell"
    NUMBERED_TITLE = True   # pkg436: SW 2024 titles a new Shell's PM "Shell1" (solidworks-study shot 52)
    ICON = "FEATURES_SHELL"
    UNDO = "Shell"
    FACES_ONLY = True
    ASK_ALWAYS = False      # SolidWorks' Shell PM has no message line (look audit Z8): OK alone hollows the part

    FOCUS = "thickness"
    _manual_shell = _building_shell = _on_ok = _again = _in_window = False
    _trial = _left = None
    _render_shell = True
    _request = _result_feature = _result_shape = None

    def __init__(self, *args, **kw):
        self.multi = []         # [[base face name, thickness], ...] in pick order
        self.active = "items"
        feature = kw.get("feature")
        if feature is not None and getattr(feature, "MultiFaces", None):
            self.multi = [[n, float(t)] for n, t in zip(feature.MultiFaces, feature.MultiValues)]
        # a closed hollow shell (no faces removed) opens as itself
        self._closed_ok = feature is not None and bool(getattr(feature, "Base", None)) and not [n for n in feature.Base[1] if n]
        from . import multishell
        # sharp corners for a new Shell; an edited one keeps the corners it was made with
        self._sharp = multishell.is_sharp(feature) if feature is not None else multishell.sharp_on()
        self._asked = feature is not None or not App.ParamGet(PARAMS_FW).GetBool("ShellErrorWaits", True)
        super().__init__(*args, **kw)

    def missing(self):
        # SolidWorks: OK with no faces to remove makes a closed hollow part (built on OK only, so
        # opening the page does not hollow the whole part at once; an edited closed shell rebuilds)
        if not self.items and getattr(self, "_closed_ok", False):
            return None
        return None if self.items else "Select faces to remove, or OK for a closed hollow part."

    def _begin_shell_edit(self, title):
        doc = self._shell_document = self.doc
        if doc.HasPendingTransaction or doc.getBookedTransactionID() or App.getActiveTransaction():
            raise RuntimeError("Finish the current edit before starting Shell.")
        doc.openTransaction(title)
        self._shell_owner = doc.getBookedTransactionID()
        if not self._shell_owner or doc.HasPendingTransaction:
            self._shell_owner = None
            raise RuntimeError("Could not start an independent Shell edit.")

    def _owns_shell(self):
        owner = getattr(self, "_shell_owner", None)
        try:
            return bool(owner and self.doc is self._shell_document and self.doc.getBookedTransactionID() == owner)
        except (ReferenceError, RuntimeError, AttributeError):
            return False

    def _shell_live(self):
        if self.closing:
            return False
        if _current is self and self._owns_shell():
            return True
        self.ok = False
        App.Console.PrintWarning("Shell stopped because the active edit changed. Check the part before retrying.\n")
        self._form_gone()  # detach this panel without closing a replacement dialog
        return False

    def _check_shell(self):
        if not self._shell_live():
            raise RuntimeError("The Shell edit changed.")

    def _shell_idle(self):
        try:
            return ((_current is None or _current is self) and not self.doc.HasPendingTransaction
                    and not self.doc.getBookedTransactionID() and not App.getActiveTransaction())
        except (ReferenceError, RuntimeError, AttributeError):
            return False

    def _discard_shell(self):
        # The delayed widget cleanup can run after another edit has already started.
        if not self._owns_shell():
            return False
        self._shell_owner = None
        self.doc.abortTransaction()
        if not self._shell_idle():
            return False
        self._cancel_rebuild()
        if not self._shell_idle():
            return False
        self._restore()
        if not self._shell_idle():
            return False
        _show_again(self.doc, self._vis_before)
        return True

    def reject(self):
        if self.converted or self.closing:
            return True
        if self._shell_live():
            if self._discard_shell() and self._shell_idle():
                self._close()
                _give_back(self)
            else:
                self._form_gone()
        return True

    def _shell_inputs(self):
        return (tuple(self.items), tuple(map(tuple, self.multi)), self.thickness.value(),
                self.outward.isChecked(), self._closed_ok)

    def _source_current(self):
        try:
            base, shape = self._shell_source
            return (App.ActiveDocument is self.doc and base is self.base and base.Document is self.doc
                    and base.isValid() and "Touched" not in base.State and shape.isEqual(base.Shape))
        except (RuntimeError, ReferenceError):
            return False

    def _result_current(self):
        if not self._manual_shell:
            return True
        if not self._shell_live() or not self.ok or not self._source_current() or self._request != self._shell_inputs():
            return False
        f = self.feature
        try:
            return (f is self._result_feature and self._result_shape.isEqual(f.Shape)
                    and f.isValid() and "Touched" not in f.State and f.Base[0] is self.base
                    and [n for n in f.Base[1] if n] == self.items
                    and f.Value.Value == self.thickness.value() and f.Reversed != self.outward.isChecked()
                    and list(getattr(f, "MultiFaces", ())) == [n for n, _ in self.multi]
                    and list(getattr(f, "MultiValues", ())) == [v for _, v in self.multi])
        except (RuntimeError, ReferenceError, TypeError, AttributeError):
            return False

    def _pending_shell(self):
        self.ok = False
        self._request = self._result_feature = self._result_shape = None
        current = self._source_current()
        self.refresh_shell.setEnabled(current and not self.missing())
        self.message.setText((self.missing() or "Large part. Choose Update preview or OK to build the shell.")
                             if current else "The part changed. Cancel Shell and select the faces again.")
        self.message.setStyleSheet("" if current else "color: #c00000;")
        self.message.show()
        if current:
            self._show_base()
            self._fill()
            super()._draw()
        else:
            self.overlay.show_picks([])
            self.overlay.show_shell([], [])
        self._show_diag()

    def update(self):
        if not self._manual_shell:
            return self._built()
        if self._shell_live():
            self._pending_shell()

    def _built(self):
        self._left, self._again = None, False
        super().update()
        if self._again:
            self._again = False
            super().update()

    def _draw(self):
        if self._manual_shell:
            if not self._shell_live():
                return
            if not self._source_current() or (self.ok and self._request != self._shell_inputs()):
                return self._pending_shell()
            if self.ok and not self._result_current():
                return self._pending_shell()
        super()._draw()
        self._say_or_wait()

    def _error_waits(self):
        """A new Shell opens with the thickness used last (10 mm at first). A thin part can't be shelled like that,
        and the page stood there with an error before anything was typed. SolidWorks says so on OK; here it also
        comes once a value is typed or Show preview is on. Switch Mod/FreeWorks ShellErrorWaits (on)."""
        return not (self._asked or self.ok or self.missing() or self.show_preview.isChecked()
                    or (self._manual_shell and self._request is None))

    def _say_or_wait(self):
        waits = self._error_waits()
        if waits or getattr(self, "_error_hidden", False):
            self.message.setVisible(not waits and bool(self.message.text()))
        self._error_hidden = waits
        self._show_diag()

    def _typed_value(self):
        self._asked = True

    def _build_shell(self, preview=False):
        if self._building_shell or not self._shell_live():
            return False
        if not self._source_current():
            self._pending_shell()
            return False
        if preview:
            with QtCore.QSignalBlocker(self.show_preview):
                self.show_preview.setChecked(True)
            self._preview_cancelled = False
        if self._result_current():
            if preview:
                self._draw()
            return self._result_current()
        self._request = self._shell_inputs()
        self._render_shell = preview
        self._building_shell = True
        self._full = not preview
        try:
            self._built()
        finally:
            self._full = False
            self._building_shell = False
            self._render_shell = True
        return self._shell_live() and self._result_current()

    def _ok_one_mesh(self):
        """A big part's Shell is built by OK or Update preview: only the feature here too, the Body follows with OK. With the whole
        document rebuilt, FreeCAD meshed the part once more for the Body (5 s on an 806-face plate)."""
        return self._building_shell and not self._render_shell

    # --- a Shell that takes long is tried in a FreeCAD of its own first (shelltrial), and the page goes on meanwhile
    def _build_preview(self):
        from . import multishell, shelltrial
        old, self._trial, self._left = self._trial, None, None
        text = None
        if self.feature is not None:
            multishell.forget_stop(self.feature)
        try:
            if multishell.is_multi_shell(self.feature) and shelltrial.limit():
                text = self._try_shell(old)
        finally:
            if old is not None and old is not self._trial:
                old.stop()
        if not self._shell_live():
            return
        if text:
            raise RuntimeError(text)        # nothing is rebuilt: the features after this one would fail
        super()._build_preview()

    def _ahead(self, waits):
        """multishell.ahead, with a window to cancel it where OK waits for the shell."""
        from . import multishell, shelltrial
        if not waits:
            return multishell.ahead(self.feature, "preview")
        self._in_window = True
        try:
            with shelltrial.Making(Gui.getMainWindow(), self.TITLE) as making:
                asked = multishell.ahead(self.feature, "ok")
        finally:
            self._in_window = False
        return shelltrial.STOPPED if making.ended else asked

    def _try_shell(self, old):
        """None: the part can be rebuilt with this shell. Else why it isn't now."""
        from . import multishell, shelltrial
        waits = self._on_ok or self._manual_shell
        asked = self._ahead(waits)
        if isinstance(asked, dict):
            trial = old if old is not None and shelltrial.same(old.job, asked) else shelltrial.Trial(asked)
            self._trial = trial
            self._in_window = waits
            try:
                answer = trial.window(Gui.getMainWindow(), self.TITLE) if waits else trial.wait(TRIAL_AT_ONCE)
            finally:
                self._in_window = False
            if answer is None:
                self._left = "trial"
                QtCore.QTimer.singleShot(TRIAL_LOOKS, self._look_at_trial)
                return multishell.WORKING
            self._trial = None
            if "stopped" in answer:
                self._left = "ok"
                return answer["error"]
            shelltrial.remember(asked, answer)
            if answer.get("native"):
                self._again = True          # FreeCAD's own Shell makes it: another feature
                return multishell.WORKING
            if not self._shell_live():
                return None
            asked = self._ahead(waits)
        if isinstance(asked, str):
            self._left = "ok"
            return asked
        return None

    def _look_at_trial(self):
        """The trial for the preview goes on: what has come of it?"""
        from . import shelltrial
        trial = self._trial
        if trial is None or self._on_ok:
            return
        if not self._shell_live():
            return self._end_trial()
        answer = trial.poll()
        if answer is None:
            QtCore.QTimer.singleShot(TRIAL_LOOKS, self._look_at_trial)
            return
        self._trial = None
        shelltrial.remember(trial.job, answer)
        try:
            self.feature.touch()
            self.update()
        except Exception as _fw_err:
            _fw_log("filletpm.py:trial", _fw_err)

    def _end_trial(self):
        trial, self._trial, self._left = self._trial, None, None
        if trial is not None:
            trial.stop()

    def _late(self):
        """There is no preview, but OK can make it."""
        return self._left is not None

    def _left_for_ok(self):
        return self._late() or super()._left_for_ok()

    def _full_build(self):
        if self._in_window:         # a timer saves the file while OK waits: OK is on its way already
            return
        if not self._late():
            super()._full_build()
        elif self._on_ok:         # not when the file is saved: that would take as long as OK
            super()._full_build()
            self._full = False      # after an OK that failed the page goes on with its previews

    def _refresh_shell(self):
        if self._shell_live() and self._take_typed() is not False and not self.missing():
            self._build_shell(preview=True)

    def _cancel_preview(self):
        if self._manual_shell:
            if self._shell_live():
                self._preview_cancelled = True
                self._draw()
            return
        super()._cancel_preview()

    def accept(self):
        if self._on_ok:
            return False
        self._on_ok = True
        try:
            done = self._accept()
        finally:
            self._on_ok = False
        if done:
            self._end_trial()
        elif self._trial is not None:
            self._look_at_trial()
        return done

    def _accept(self):
        if not self._shell_live() or self._building_shell:
            return False
        self._asked = True
        if getattr(self, "_error_hidden", False):
            self._say_or_wait()
        from . import multishell, shelltrial
        again = self.feature is not None and multishell.waits_for_ok(self.feature)
        if again:
            self.feature.touch()
        if again and not self._manual_shell and self.items:
            self.update()
            if not self._shell_live() or not self.ok and not self._late():
                return False
            if multishell.stopped(self.feature):
                self.message.setText(shelltrial.STOPPED)
                self.message.show()
                return False
        if self._manual_shell:
            if self._take_typed() is False or not self._shell_live():
                return False
            closed = not self.items and not self._closed_ok
            if closed:
                self._closed_ok = True
            if not self._build_shell():
                if closed:
                    self._closed_ok = False
                return False
        elif not self.items and not getattr(self, "converted", False) and not getattr(self, "_closed_ok", False):
            self._closed_ok = True
            self.update()
            if not self.ok:
                self._closed_ok = False
                return False
        return super().accept()

    def make_boxes(self):
        top = _box("Parameters")
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("D1", top))
        self.thickness = _spin(top, "SWShellThickness", "mm", 0.001, 1e6)
        value = self.edit.Value.Value if self.edit is not None else params().GetFloat("ShellThickness", 10.0)
        self.thickness.setValue(value)
        self.thickness.valueChanged.connect(lambda v: (self._typed_value(), self.update()))
        row.addWidget(self.thickness)
        top.layout().addLayout(row)
        self.list = _ItemsList(self, "SWShellFaces")
        self.list.installEventFilter(_Activate(self, "items", self.list))
        top.layout().addWidget(self.list)
        self.outward = QtWidgets.QCheckBox("Shell outward", top)
        self.outward.setObjectName("SWShellOutward")
        self.outward.setChecked(self.edit is not None and not self.edit.Reversed)
        self.outward.toggled.connect(lambda on: self.update())
        top.layout().addWidget(self.outward)
        self.show_preview = QtWidgets.QCheckBox("Show preview", top)
        self.show_preview.setObjectName("SWShellShowPreview")
        self.show_preview.setChecked(params().GetBool("ShellPreview", False))
        self.show_preview.toggled.connect(self._preview_toggled)
        top.layout().addWidget(self.show_preview)
        from . import multishell
        if self.base is not None:
            shape = self.base.Shape
            self._manual_shell = shape.countElement("Face") > 500 or multishell.big(shape)
            if self._manual_shell:
                self._shell_source = self.base, shape
                self.refresh_shell = QtWidgets.QPushButton("Update preview", top)
                self.refresh_shell.setObjectName("SWShellRefresh")
                self.refresh_shell.setAutoDefault(False)
                self.refresh_shell.setToolTip("Build the current shell once. Large parts may take several seconds.")
                self.refresh_shell.clicked.connect(self._refresh_shell)
                top.layout().addWidget(self.refresh_shell)
        self.preview_buttons = []
        # shellmulti-1121: open on a new Shell too, as the E1 SW 2024 and 2026 videos show it
        multi = _box("Multi-thickness Settings", collapsed=False)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("D1", multi))
        self.multi_thickness = _spin(multi, "SWShellMultiThickness", "mm", 0.001, 1e6)
        self.multi_thickness.setToolTip("Multi-thickness(es)")
        # SW read 040b (FE-3): a new Shell page's Multi-thickness starts at the wall thickness
        self.multi_thickness.setValue(self.multi[-1][1] if self.multi else value)
        self.multi_thickness.valueChanged.connect(self._multi_value)
        row.addWidget(self.multi_thickness)
        multi.layout().addLayout(row)
        self.multi_list = _MultiList(self, "SWShellMultiFaces")
        self.multi_list.setToolTip("Multi-thickness Faces")
        self.multi_list.installEventFilter(_Activate(self, "multi", self.multi_list))
        self.multi_list.currentRowChanged.connect(self._multi_row)
        multi.layout().addWidget(self.multi_list)
        from . import shelldiag
        self.diag = None
        if shelldiag.on():
            box = _box(shelldiag.TITLE)
            self.diag = shelldiag.Group(self, box)
            return [top, multi, box]
        return [top, multi]

    def _boxes_for_type(self):
        self._show_diag()

    def _show_diag(self):
        """Error Diagnostics is on the page only while the shell fails."""
        if getattr(self, "diag", None) is not None:
            self.diag.refresh()

    # --- Multi-thickness Faces: picks go there while its box is the active one
    def other_pick(self, obj, sub):
        if self.active != "multi":
            return False
        if not sub or not sub.startswith("Face"):
            return True     # the box takes faces only
        if obj is not self.base and obj.TypeId != "PartDesign::Body" and obj not in _features(self.body):
            return True
        name = to_base(self.base, obj, sub)
        if name is None or name in self.items:
            return True     # a face to remove has no wall
        for entry in self.multi:
            if entry[0] == name:
                self.multi.remove(entry)        # a second pick takes it out, as in SolidWorks
                return True
        self.multi.append([name, self.multi_thickness.value()])
        return True

    def _multi_value(self, value):
        row = self.multi_list.currentRow()
        if 0 <= row < len(self.multi):
            self._typed_value()
            self.multi[row][1] = value
            self.update()

    def _multi_row(self, row):
        if 0 <= row < len(self.multi):
            self.multi_thickness.blockSignals(True)
            self.multi_thickness.setValue(self.multi[row][1])
            self.multi_thickness.blockSignals(False)

    def clear_multi(self):
        self.multi = []
        self.update()

    def remove_multi(self, row):
        if 0 <= row < len(self.multi):
            del self.multi[row]
            self.update()

    def _add(self, obj, sub):
        changed = super()._add(obj, sub)
        if changed:
            # a face can't be removed and a multi-thickness wall at once
            self.multi = [m for m in self.multi if m[0] not in self.items]
        return changed

    def _fill(self):
        super()._fill()
        ml = self.multi_list
        ml.blockSignals(True)
        ml.clear()
        for i, (name, t) in enumerate(self.multi):
            ml.addItem("Face<%d>" % (i + 1))
            ml.item(i).setToolTip("%s: %s" % (name, _LengthSpin.text_of(t)))
        if ml.count():
            ml.setCurrentRow(ml.count() - 1)
        ml.blockSignals(False)
        self.list.setStyleSheet("QListWidget { background: %s; }" % (PICK_BLUE if self.active == "items" else "white"))
        ml.setStyleSheet("QListWidget { background: %s; }" % (PICK_BLUE if self.active == "multi" else "white"))

    # --- the feature: FreeCAD's Thickness, or the multi-thickness shell
    def _wanted_multi(self):
        return bool(self.multi) or not self.items or self._native_fails()

    def _native_fails(self):
        """FreeCAD's Thickness cannot shell this (an open face tangent to a fillet): FreeWorks' shell
        does it, as SolidWorks does."""
        from . import multishell
        try:
            if not self.items or self.base is None:
                return False
            solid, outward = self.base.Shape, self.outward.isChecked()
            key = self._shell_key()
            if getattr(self, "_native_key", None) != key and multishell.big(solid):
                # ShellLean: on a big part FreeCAD's own Thickness is built first instead of being
                # tried here and then built again (7 s each on an 806-face plate); update() turns to
                # FreeWorks' shell if it fails (_native_built)
                if getattr(self, "_join_key", None) != key:
                    self._native_way = multishell.joins(solid, [solid.getElement(n) for n in self.items],
                                                        outward, self._sharp)[0], False
                    self._join_key = key
                return False
            if getattr(self, "_native_key", None) != key:
                faces = [solid.getElement(n) for n in self.items]
                self._native_key = key
                # FreeCAD's Thickness as it is, or with Intersection on when only that gives a valid solid
                way = multishell.native_way(solid, faces, self.thickness.value(), outward, self._sharp,
                                            page="ok" if self._on_ok else "preview")
                if way == multishell.ASK:
                    way = self._native_key = None       # FreeWorks' shell for now, which has it tried
                self._native_way, self._native_bad = way or (multishell.ARC, False), way is None
            return self._native_bad
        except Exception as _fw_err:
            _fw_log("filletpm.py:native_fails", _fw_err)
            return False

    def _shell_key(self):
        return (self.base.Name, tuple(self.items), round(self.thickness.value(), 6), self.base.Shape.hashCode(),
                self.outward.isChecked(), self._sharp)

    def _is_multi(self, f):
        from . import multishell
        return multishell.is_multi_shell(f)

    def _native_built(self, f):
        """ShellLean on a big part: FreeCAD's Thickness was built without a try first. True when it
        failed and the page must build FreeWorks' shell instead (which is told, so it doesn't try
        FreeCAD's way again)."""
        from . import multishell
        try:
            if (f is None or self._is_multi(f) or not self.items or self.base is None
                    or not multishell.big(self.base.Shape)):
                return False
            solid = self.base.Shape
            key = self._shell_key()
            if getattr(self, "_native_key", None) == key:
                return False
            out = f.Shape
            failed = ("Invalid" in f.State or not f.isValid() or out.isNull() or not out.Solids
                      or abs(out.Volume - solid.Volume) <= 1e-7 * max(1.0, solid.Volume) or not _known_valid(out))
            self._native_key = key
            self._native_bad = failed
            if failed:
                faces = [solid.getElement(n) for n in self.items]
                multishell.remember_native(solid, faces, self.thickness.value(), self.outward.isChecked(),
                                           False, None, self._native_way[0])
            return failed
        except Exception as _fw_err:
            _fw_log("filletpm.py:native_built", _fw_err)
            return False

    def _make(self):
        from . import multishell
        f = self.feature
        if f is not None and self._is_multi(f) != self._wanted_multi():
            if self.edit is None:
                self._drop()
                self._check_shell()
                f = None
            else:
                f = self._retype(f)
        if f is None:
            if self._wanted_multi():
                f = multishell.new(self.body, self.TITLE)
                self._check_shell()
            else:
                f = self._new_native()
            try:
                f.ViewObject.Visibility = False
            except Exception as _fw_err:
                _fw_log("filletpm.py:3213", _fw_err)
            self.feature = f
        return f

    def _retype(self, old):
        """The edited shell becomes the other kind in its tree place (same label, children
        re-linked), inside this page's Undo step."""
        from . import multishell, swaplinks
        doc = self.doc
        if self._wanted_multi():
            new = doc.addObject(multishell.TYPE, "Shell")
            self._check_shell()
            multishell.MultiShellFeature(new)
            if App.GuiUp:
                multishell.MultiShellView(new.ViewObject)
        else:
            new = doc.addObject(self.TYPE, "Shell")
        self._check_shell()

        def fill(f):
            f.Base = (self.base, list(self.items))
            self.apply(f)
        swaplinks.take_place(old, new, fill)
        self._check_shell()
        self.edit = self.feature = new
        return new

    def _preview_toggled(self, on):
        if not self._shell_live():
            return
        params().SetBool("ShellPreview", on)
        self._draw()

    def preview_mode(self):
        return "Full preview" if self._render_shell and self.show_preview.isChecked() else "No preview"

    def item_names(self):
        return ["Face<%d>" % (i + 1) for i in range(len(self.items))]

    def callout_name(self):
        return "Thickness"

    def callout_rows(self):
        rows = [(self.callout_name(), self.size(), self.UNIT, self.set_size)]
        if self.active == "multi" and self.multi:
            rows.append(("Multi-thickness", self.multi_thickness.value(), self.UNIT,
                         self.multi_thickness.setValue))
        return rows

    def size(self):
        return self.thickness.value()

    def set_size(self, value):
        if value > 0:
            self.thickness.setValue(value)

    def apply(self, f):
        from . import multishell, simplefeature
        simplefeature.put_value(f, "Value", self.thickness.value())     # (a thickness per configuration stays that)
        self._check_shell()
        f.Reversed = not self.outward.isChecked()     # FreeCAD: Reversed = inward
        self._check_shell()
        if self._is_multi(f):
            f.MultiFaces = [m[0] for m in self.multi]
            self._check_shell()
            f.MultiValues = [float(m[1]) for m in self.multi]
            self._check_shell()
            f.SharpCorners = self._sharp
        else:
            f.Mode = "Skin"
            self._check_shell()
            self._native_fails()
            join, inter = getattr(self, "_native_way", (multishell.ARC, False))
            self._check_shell()
            f.Join = "Arc" if join == multishell.ARC else "Intersection"
            self._check_shell()
            f.Intersection = inter
            self._check_shell()
            multishell.mark_sharp(f, self._sharp)

    def remember(self):
        params().SetFloat("ShellThickness", self.thickness.value())
        if self.multi:
            params().SetFloat("ShellMultiThickness", self.multi_thickness.value())


class _SetbackList(QtWidgets.QListWidget):
    """The Setback Vertices box: Delete takes the vertex out, right-click Clear Selections."""

    def __init__(self, panel, name, remove, clear):
        super().__init__()
        self.panel, self.remove, self.clear_all = panel, remove, clear
        self.setObjectName(name)
        self.setFixedHeight(56)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)

    def _menu(self, pos):
        try:
            menu = QtWidgets.QMenu(self)
            menu.addAction("Delete", lambda: self.remove(self.currentRow()))
            menu.addAction("Clear Selections", self.clear_all)
            menu.exec_(self.mapToGlobal(pos))
        except Exception as _fw_err:
            _fw_log("filletpm.py:3304", _fw_err)

    def keyPressEvent(self, event):
        try:
            if event.key() in (Qt.Key_Delete, Qt.Key_Backspace):
                self.remove(self.currentRow())
                return
        except Exception as _fw_err:
            _fw_log("filletpm.py:3312", _fw_err)
        super().keyPressEvent(event)


class _MultiList(QtWidgets.QListWidget):
    """The Multi-thickness Faces box: Delete takes the face out, right-click Clear Selections."""

    def __init__(self, panel, name):
        super().__init__()
        self.panel = panel
        self.setObjectName(name)
        self.setFixedHeight(70)
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)
        self.setProperty("swpickbox", True)     # a selection box: SolidWorks' pink strip under the blue Faces to Remove

    def _menu(self, pos):
        try:
            menu = QtWidgets.QMenu(self)
            menu.addAction("Delete", lambda: self.panel.remove_multi(self.currentRow()))
            menu.addAction("Clear Selections", self.panel.clear_multi)
            menu.exec_(self.mapToGlobal(pos))
        except Exception as _fw_err:
            _fw_log("filletpm.py:3334", _fw_err)

    def keyPressEvent(self, event):
        try:
            if event.key() in (Qt.Key_Delete, Qt.Key_Backspace):
                self.panel.remove_multi(self.currentRow())
                return
        except Exception as _fw_err:
            _fw_log("filletpm.py:3342", _fw_err)
        super().keyPressEvent(event)


PROPAGATIONS = ("None", "Along Tangent", "All Faces", "Inner Faces", "Outer Faces")


def _faces_at(shape, edge):
    # Match the former face walk's index order, including a single entry
    # for a seam that touches the same cylindrical face twice.
    import Part
    try:
        indices = set()
        for face in shape.ancestorsOfType(edge, Part.Face):
            kind, index = shape.findSubShape(face)
            if kind != "Face" or not index:
                break
            indices.add(index)
        else:
            return sorted(indices)
    except Exception as error:
        _fw_log("filletpm.py:incident faces", error)
    return [i for i, f in enumerate(shape.Faces, 1) if any(e.isSame(edge) for e in f.Edges)]


def smooth_edges(shape, subs, adjacent=None):
    """The picked Edge names whose two faces meet tangentially: there is no corner there to round."""
    import Part
    out = []
    if shape is None:
        return out
    planes = {} if adjacent else None
    for sub in subs or ():
        if not sub or not sub.startswith("Edge"):
            continue
        try:
            e = shape.getElement(sub)
        except Exception as _fw_err:
            _fw_log("filletpm.py:3408", _fw_err)
            continue
        # Ask OCC for the two neighbours directly. Enumerating every
        # trimmed face and edge for every previous pick stalls the panel.
        try:
            faces = adjacent(e) if adjacent else shape.ancestorsOfType(e, Part.Face)
            if len(faces) == 2 and faces[0].isSame(faces[1]):
                continue  # a seam on a single face
        except Exception as error:
            _fw_log("filletpm.py:edge neighbours", error)
            faces = [shape.Faces[i-1] for i in _faces_at(shape, e)]
        if len(faces) == 2 and _tangent_faces(e, faces, planes):
            out.append(sub)
    return out


def _tangent_faces(edge, faces, planes=None):
    try:
        m = edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2.0)
        normals = []
        for f in faces:
            if planes is not None and id(f) in planes:
                normals.append(planes[id(f)][1])
                continue
            surface = f.Surface
            u, v = surface.parameter(m)
            normal = f.normalAt(u, v)
            if planes is not None and type(surface).__name__ == "Plane":
                planes[id(f)] = (f, normal)
            normals.append(normal)
        return normals[0].getAngle(normals[1]) < 1e-3
    except Exception as _fw_err:
        _fw_log("filletpm.py:3426", _fw_err)
        return False


def propagate(shape, picked, mode, plane=None):
    """SolidWorks' Face propagation for Draft: the face names to draft.

    None: the picked faces. Along Tangent: and every face joined to them tangentially. All Faces /
    Inner Faces / Outer Faces: the faces that run from the neutral plane (that share an edge with
    the part's faces lying in it), all of them, those on its inner loops (holes) or those on its
    outer loop; with their tangent faces, plus the picked ones."""
    names = list(picked)
    if mode == "None":
        return names
    faces = shape.Faces
    seeds = [int(n[4:]) for n in names if n.startswith("Face")]
    if mode in ("All Faces", "Inner Faces", "Outer Faces"):
        if plane is None:
            return names
        pf = plane.Faces[0] if plane.Faces else None
        if pf is None or pf.Surface.__class__.__name__ != "Plane":
            return names
        n = pf.normalAt(0, 0)
        p0 = pf.Vertexes[0].Point
        flat = []
        for i, f in enumerate(faces, 1):
            if f.Surface.__class__.__name__ != "Plane":
                continue
            fn = f.normalAt(0, 0)
            if fn.getAngle(n) < 1e-6 or fn.getAngle(n * -1) < 1e-6:
                if abs((f.Vertexes[0].Point - p0).dot(n)) < 1e-6:
                    flat.append(i)
        for i in flat:
            f = faces[i - 1]
            outer = f.OuterWire
            for w in f.Wires:
                is_outer = w.isSame(outer)
                if mode == "Inner Faces" and is_outer or mode == "Outer Faces" and not is_outer:
                    continue
                for e in w.Edges:
                    for j in _faces_at(shape, e):
                        g = faces[j - 1]
                        if j in flat or j in seeds:
                            continue
                        try:
                            u, v = g.Surface.parameter(e.valueAt((e.FirstParameter + e.LastParameter) / 2.0))
                            if abs(g.normalAt(u, v).dot(n)) > 0.999:
                                continue        # parallel to the neutral plane: not drafted
                        except Exception as _fw_err:
                            _fw_log("filletpm.py:3428", _fw_err)
                        seeds.append(j)
    # tangent chains
    todo = list(seeds)
    while todo:
        i = todo.pop()
        f = faces[i - 1]
        for e in f.Edges:
            for j in _faces_at(shape, e):
                if j != i and j not in seeds and _tangent_faces(e, (f, faces[j - 1])):
                    seeds.append(j)
                    todo.append(j)
    out = list(names)
    for i in seeds:
        name = "Face%d" % i
        if name not in out:
            out.append(name)
    return out


DRAFT_MIN_DEG, DRAFT_MAX_DEG = 0.018, 89.0


class DraftPanel(DressUpPanel):
    """SolidWorks' Draft (Manual): Type of Draft, Draft Angle, Neutral Plane (pink box, picked
    first) and Faces to Draft (blue box), Face propagation."""

    TYPE = DRAFT
    TITLE = "Draft"
    NUMBERED_TITLE = True   # SW 2024 titles a new Draft's Manual PM "Draft1" (swreads-1119/pm-heights-1120/draft-manual.jpg)
    ICON = "FEATURES_DRAFT"
    UNDO = "Draft"
    FACES_ONLY = True
    ASK_ALWAYS = False      # no "Select a neutral plane." line on opening (look audit Z8): the pink box asks

    FOCUS = "angle"

    def __init__(self, *args, **kw):
        self.plane = None       # (obj, sub)
        self.active = "plane"
        super().__init__(*args, **kw)

    def missing(self):
        if getattr(self, "type_radios", None) and self.parting():
            if self.plane is None:
                return "Select a direction of pull."
            return None if self.items else "Select parting lines."
        if self.plane is None:
            return "Select a neutral plane."
        if getattr(self, "propagation", None) is not None and \
                self.propagation.currentText() in ("All Faces", "Inner Faces", "Outer Faces"):
            return None if self.drafted_faces() else "No faces run from the neutral plane."
        return None if self.items else "Select faces to draft."

    def drafted_faces(self):
        """The faces the draft takes: the picked ones, grown by Face propagation."""
        mode = self.propagation.currentText() if getattr(self, "propagation", None) is not None else "None"
        try:
            return propagate(self.base.Shape, list(self.items), mode, self._plane_shape())
        except Exception as error:
            App.Console.PrintLog("FreeCAD: Draft face propagation: %s\n" % error)
            return list(self.items)

    def _plane_shape(self):
        if self.plane is None:
            return None
        obj, sub = self.plane
        try:
            return obj.Shape.getElement(sub) if sub else obj.Shape
        except Exception as _fw_err:
            _fw_log("filletpm.py:3540", _fw_err)
            return None

    def _picks(self):
        """The picked faces of the edited draft. They come first in its Base, before those Face propagation added, and Base
        follows an edit further up; SWPickedFaces is text with the numbers of the day it was written, so it only says how
        many there were. When those no longer give every drafted face (one of them is gone), the page lists the drafted ones."""
        drafted = list(self.edit.Base[1]) if self.edit.Base else []
        picks = drafted[:len(self.edit.SWPickedFaces)]
        try:
            grown = propagate(self.base.Shape, picks, self.edit.SWFacePropagation, self._plane_shape())
        except Exception as error:
            _fw_log("filletpm.py:picks", error)
            return drafted
        return picks if set(drafted) <= set(grown) else drafted

    def make_boxes(self):
        np = getattr(self.edit, "NeutralPlane", None) or getattr(self.edit, "PullPlane", None) \
            if self.edit is not None else None
        if np:
            self.plane = (np[0], np[1][0] if np[1] else "")
            self.active = "items"
        if self.edit is not None and getattr(self.edit, "SWPickedFaces", None) is not None and \
                "SWFacePropagation" in self.edit.PropertiesList:
            self.items = self._picks()
        # Manual | DraftXpert at the top of the page, outside any group, as Fillet's Manual | FilletXpert
        # (look audit Z8; they sat inside Type of Draft)
        bar = _box("Draft", bare=True)
        tabs = QtWidgets.QTabBar(bar)
        tabs.setObjectName("SWDraftTabs")
        tabs.addTab("Manual")
        tabs.addTab("DraftXpert")
        tabs.setExpanding(False)
        tabs.setDrawBase(False)
        holder = QtWidgets.QHBoxLayout()
        holder.addStretch(1)
        holder.addWidget(tabs)
        holder.addStretch(1)
        _xpert_tabs(tabs)
        bar.layout().addLayout(holder)
        self.draft_tabs = tabs
        kind = _box("Type of Draft")
        self.kind_box = kind
        from . import partingdraft
        parting_edit = self.edit is not None and partingdraft.is_parting_draft(self.edit)
        self.type_radios = []
        group = QtWidgets.QButtonGroup(kind)
        for i, text in enumerate(("Neutral Plane", "Parting Line", "Step Draft")):
            r = QtWidgets.QRadioButton(text, kind)
            r.setObjectName("SWDraftType%d" % i)
            r.setChecked(i == 0 if not parting_edit else text == self.edit.Mode)
            group.addButton(r)
            r.toggled.connect(lambda on: on and self._type_changed())
            kind.layout().addWidget(r)
            self.type_radios.append(r)
            if text == "Step Draft":
                # SolidWorks: Tapered steps / Perpendicular steps under the Step Draft type
                self.steps_widget = QtWidgets.QWidget(kind)
                steps_lay = QtWidgets.QVBoxLayout(self.steps_widget)
                steps_lay.setContentsMargins(24, 0, 0, 0)
                steps_group = QtWidgets.QButtonGroup(self.steps_widget)
                self.steps_radios = []
                for j, name in enumerate(partingdraft.STEPS):
                    sr = QtWidgets.QRadioButton(name, self.steps_widget)
                    sr.setObjectName("SWDraftSteps%d" % j)
                    sr.setChecked((str(self.edit.Steps) == name) if parting_edit else j == 0)
                    steps_group.addButton(sr)
                    sr.toggled.connect(lambda on: on and self.update())
                    steps_lay.addWidget(sr)
                    self.steps_radios.append(sr)
                kind.layout().addWidget(self.steps_widget)
        self.reduced = QtWidgets.QCheckBox("Allow reduced angle", kind)
        self.reduced.setObjectName("SWDraftReducedAngle")
        self.reduced.setToolTip("Where the full angle cannot be made, a smaller one is used")
        self.reduced.setChecked(bool(self.edit.ReducedAngle) if parting_edit else False)
        self.reduced.toggled.connect(lambda on: self.update())
        kind.layout().addWidget(self.reduced)
        angle_box = _box("Draft Angle")
        self.angle_box = angle_box
        value = self.edit.Angle.Value if self.edit is not None else params().GetFloat("DraftAngle", 1.0)
        # Store more than the displayed decimals. In particular, 0.018°
        # must survive a round trip through a two-decimal display.
        self.angle = _spin(angle_box, "SWDraftAngle", "°", 0.01, 89.99, decimals=8)
        self._angle_limits(parting_edit)
        self.angle.setValue(value)
        self.angle.valueChanged.connect(lambda v: self.update())
        angle_box.layout().addWidget(self.angle)
        # parting types: Direction 2 with its own angle, Symmetrical Draft
        self.dir2_widget = QtWidgets.QWidget(angle_box)
        dir2_lay = QtWidgets.QVBoxLayout(self.dir2_widget)
        dir2_lay.setContentsMargins(0, 0, 0, 0)
        self.direction2 = QtWidgets.QCheckBox("Direction 2", self.dir2_widget)
        self.direction2.setObjectName("SWDraftDirection2")
        self.direction2.setToolTip("Drafts the faces on the other side of the parting lines too, the other way")
        self.direction2.setChecked(bool(self.edit.Direction2) if parting_edit else False)
        self.direction2.toggled.connect(lambda on: self.update())
        dir2_lay.addWidget(self.direction2)
        self.angle2 = _spin(self.dir2_widget, "SWDraftAngle2", "°", 0.01, 89.99)
        self.angle2.setValue(self.edit.Angle2.Value if parting_edit else self.angle.value())
        self.angle2.valueChanged.connect(lambda v: self.update())
        dir2_lay.addWidget(self.angle2)
        self.symmetric = QtWidgets.QCheckBox("Symmetrical Draft", self.dir2_widget)
        self.symmetric.setObjectName("SWDraftSymmetric")
        self.symmetric.setToolTip("Direction 2 uses the Direction 1 angle")
        self.symmetric.setChecked(bool(self.edit.Symmetric) if parting_edit else False)
        self.symmetric.toggled.connect(lambda on: self.update())
        dir2_lay.addWidget(self.symmetric)
        angle_box.layout().addWidget(self.dir2_widget)
        neutral = _box("Neutral Plane")
        row = QtWidgets.QHBoxLayout()
        self.reverse = QtWidgets.QToolButton(neutral)
        self.reverse.setObjectName("SWDraftReverse")
        self.reverse.setCheckable(True)
        self.reverse.setText("⇅")
        try:
            from . import pmvalues
            self.reverse.setIcon(pmvalues.reverse_icon())     # the Reverse Direction picture, as the other PMs (no "⇅" text)
            self.reverse.setToolButtonStyle(QtCore.Qt.ToolButtonIconOnly)
        except Exception as _fw_err:
            _fw_log("filletpm.py:draft_reverse", _fw_err)
        self.reverse.setToolTip("Reverse Direction")
        self.reverse.setChecked(self.edit is not None and bool(self.edit.Reversed) != self._pull_turned())
        self.reverse.toggled.connect(lambda on: self.update())
        row.addWidget(self.reverse)
        self.plane_list = QtWidgets.QListWidget(neutral)
        self.plane_list.setObjectName("SWDraftNeutralPlane")
        self.plane_list.setFixedHeight(26)
        self.plane_list.installEventFilter(_Activate(self, "plane", self.plane_list))
        row.addWidget(self.plane_list)
        neutral.layout().addLayout(row)
        faces = _box("Faces to Draft")
        self.list = _ItemsList(self, "SWDraftFaces")
        self.list.installEventFilter(_Activate(self, "items", self.list))
        faces.layout().addWidget(self.list)
        faces.layout().addWidget(QtWidgets.QLabel("Face propagation:", faces))
        prop = QtWidgets.QComboBox(faces)
        prop.setObjectName("SWDraftFacePropagation")
        prop.addItems(list(PROPAGATIONS))
        chosen = getattr(self.edit, "SWFacePropagation", "None") if self.edit is not None else "None"
        prop.setCurrentIndex(max(0, prop.findText(chosen)))
        prop.activated.connect(lambda i: self.update())
        self.propagation = prop
        faces.layout().addWidget(prop)
        self.show_preview = QtWidgets.QCheckBox("Show preview", faces)
        self.show_preview.setObjectName("SWDraftShowPreview")
        self.show_preview.setChecked(False)   # SW read 040b: Draft opens with Show preview off
        self.show_preview.toggled.connect(self._preview_toggled)
        faces.layout().addWidget(self.show_preview)
        # Parting Line / Step Draft: Direction of Pull (a plane, Reverse) and Parting Lines (edges,
        # Other Face), Face propagation None / Along Tangent
        pull = _box("Direction of Pull")
        row = QtWidgets.QHBoxLayout()
        self.pull_reverse = QtWidgets.QToolButton(pull)
        self.pull_reverse.setObjectName("SWDraftPullReverse")
        self.pull_reverse.setCheckable(True)
        self.pull_reverse.setText("⇅")
        try:
            from . import pmvalues
            self.pull_reverse.setIcon(pmvalues.reverse_icon())     # the Reverse Direction picture, as the other PMs (no "⇅" text)
            self.pull_reverse.setToolButtonStyle(QtCore.Qt.ToolButtonIconOnly)
        except Exception as _fw_err:
            _fw_log("filletpm.py:draft_reverse", _fw_err)
        self.pull_reverse.setToolTip("Reverse Direction")
        self.pull_reverse.setChecked(bool(self.edit.Reversed) if parting_edit else False)
        self.pull_reverse.toggled.connect(lambda on: self.update())
        row.addWidget(self.pull_reverse)
        self.pull_list = QtWidgets.QListWidget(pull)
        self.pull_list.setObjectName("SWDraftDirectionOfPull")
        self.pull_list.setFixedHeight(26)
        self.pull_list.installEventFilter(_Activate(self, "plane", self.pull_list))
        row.addWidget(self.pull_list)
        pull.layout().addLayout(row)
        lines = _box("Parting Lines")
        self.edge_list = _ItemsList(self, "SWDraftPartingLines")
        self.edge_list.installEventFilter(_Activate(self, "items", self.edge_list))
        self.edge_list.currentRowChanged.connect(lambda r: self._draw())
        lines.layout().addWidget(self.edge_list)
        self.other_face = QtWidgets.QPushButton("Other Face", lines)
        self.other_face.setObjectName("SWDraftOtherFace")
        self.other_face.setToolTip("Drafts the face on the other side of the highlighted parting line")
        self.other_face.clicked.connect(self._other_face)
        lines.layout().addWidget(self.other_face)
        lines.layout().addWidget(QtWidgets.QLabel("Face propagation:", lines))
        self.line_propagation = QtWidgets.QComboBox(lines)
        self.line_propagation.setObjectName("SWDraftLinePropagation")
        self.line_propagation.addItems(["None", "Along Tangent"])
        if parting_edit and self.edit.AlongTangent:
            self.line_propagation.setCurrentIndex(1)
        self.line_propagation.activated.connect(lambda i: self.update())
        lines.layout().addWidget(self.line_propagation)
        self.others = list(self.edit.OtherFaces) if parting_edit else []
        self.FACES_ONLY = not parting_edit
        self.neutral_boxes = [neutral, faces]
        self.parting_boxes = [pull, lines]
        self.preview_buttons = []
        out = [kind, angle_box, neutral, faces, pull, lines]
        if self.edit is None:
            # DraftXpert (new drafts only, as SolidWorks: an edit shows Manual)
            from . import draftxpert
            out[1:1] = draftxpert.boxes(self)
            out.insert(0, bar)
            tabs.blockSignals(True)
            tabs.setCurrentIndex(1 if params().GetInt("DraftTab", 0) == 1 else 0)
            tabs.blockSignals(False)
            tabs.currentChanged.connect(lambda i: draftxpert.show(self))
        else:
            tabs.hide()
        return out

    # --- Parting Line / Step Draft (partingdraft.py)
    def draft_type(self):
        for r in getattr(self, "type_radios", []):
            if r.isChecked():
                return r.text()
        return "Neutral Plane"

    def parting(self):
        return self.draft_type() != "Neutral Plane"

    def _boxes_for_type(self):
        self._parting_rows()
        if getattr(self, "dx_bar", None) is not None:
            from . import draftxpert
            draftxpert.show(self)
            return
        on = self.parting()
        for w in self.neutral_boxes:
            box_visible(w, not on)
        for w in self.parting_boxes:
            box_visible(w, on)
        self._parting_rows()

    def _parting_rows(self):
        """The rows only the parting types have: steps, reduced angle, Direction 2."""
        on = self.parting()
        if getattr(self, "steps_widget", None) is not None:
            self.steps_widget.setVisible(self.draft_type() == "Step Draft")
        if getattr(self, "reduced", None) is not None:
            self.reduced.setVisible(on)
        if getattr(self, "dir2_widget", None) is not None:
            self.dir2_widget.setVisible(on)
            d2 = self.direction2.isChecked()
            self.angle2.setEnabled(d2 and not self.symmetric.isChecked())
            self.symmetric.setEnabled(d2)

    def _angle_limits(self, parting):
        lo, hi = (0.01, 89.99) if parting else (DRAFT_MIN_DEG, DRAFT_MAX_DEG)
        if self.edit is not None:
            # Opening a legacy feature must not silently change its angle.
            old = self.edit.Angle.Value
            lo, hi = min(old, lo), max(old, hi)
        was = self.angle.blockSignals(True)
        try:
            self.angle.setRange(lo, hi)
        finally:
            self.angle.blockSignals(was)

    def _type_changed(self):
        # faces for Neutral Plane, edges for the parting types: the other kind of item goes
        on = self.parting()
        self._angle_limits(on)
        self.FACES_ONLY = not on
        self.items = [x for x in self.items if x.startswith("Edge" if on else "Face")]
        from . import partingdraft
        if self.plane is not None and self.draft_type() != "Parting Line" and partingdraft.edge_as_pull(*self.plane):
            self.plane, self.active = None, "plane"     # an edge gives a direction, not a neutral plane
        self._boxes_for_type()
        self.update()

    def _other_face(self):
        row = self.edge_list.currentRow()
        if not (0 <= row < len(self.items)):
            row = len(self.items) - 1
        if row < 0:
            return
        sub = self.items[row]
        if sub in self.others:
            self.others.remove(sub)
        else:
            self.others.append(sub)
        self.update()

    def _wanted(self):
        from . import partingdraft
        return partingdraft if self.parting() else None

    @staticmethod
    def _module_of(f):
        from . import partingdraft
        return partingdraft if partingdraft.is_parting_draft(f) else None

    def _make(self):
        f = self.feature
        wanted = self._wanted()
        if f is not None and self._module_of(f) is not wanted:
            if self.edit is None:
                self._drop()
                f = None
            else:
                f = self._retype(f)
        if f is None:
            f = wanted.new(self.body) if wanted is not None else self._new_native()
            try:
                f.ViewObject.Visibility = False
            except Exception as _fw_err:
                _fw_log("filletpm.py:3742", _fw_err)
            self.feature = f
        return f

    def _retype(self, old):
        from . import swaplinks
        doc = self.doc
        wanted = self._wanted()
        if wanted is not None:
            new = wanted.setup_new(doc.addObject(wanted.TYPE, "Draft"))
        else:
            new = doc.addObject(self.TYPE, "Draft")

        def fill(f):
            f.Base = (self.base, list(self.items))
            self.apply(f)
        swaplinks.take_place(old, new, fill)
        self.edit = self.feature = new
        return new

    def preview_mode(self):
        box = getattr(self, "show_preview", None)
        return "No preview" if box is not None and not box.isChecked() else "Full preview"

    def _preview_toggled(self, on):
        self._draw()

    def _draw(self):
        super()._draw()
        if not self._manual_plane() and hasattr(self.overlay, "face_picks"):
            self.overlay.show_paint([], layer="face_picks")
        self._draw_neutral()
        if getattr(self, "dx_bar", None) is not None:
            from . import draftxpert
            draftxpert.paint(self)

    def _manual_plane(self):
        from . import draftxpert
        return not self.parting() and (self.edit is not None or not draftxpert.on(self))

    def _paint_draft(self, faces):
        """Shade trimmed picks on an unpickable layer, leaving the model materials intact."""
        plane = self._plane_shape() if self.plane and self.plane[1].startswith("Face") else None
        picked = []
        if plane is not None:
            picked.append((plane, (0.50, 0.88, 0.89) if faces else (0.52, 1.0, 1.0)))
            if faces:
                faces = faces + [plane]
        if self.base is not None:
            base = self.base.Shape
            for sub in self.items:
                try:
                    pink = (0.62, 0.34, 0.66) if faces else (
                        DRAFT_SW_PINK if self._manual_plane() and draft_picks_sw() else (1.0, 0.565, 0.89))
                    picked.append((base.getElement(sub), pink))
                except Exception as error:
                    _fw_log("filletpm.py:draft face", error)
        self.overlay.show_paint(picked, flat=True, layer="face_picks")
        self.overlay.show_preview(faces, sections=False, draft=True)

    def _pull_turned(self):
        from . import partingdraft
        return self.plane is not None and partingdraft.turned(*self.plane)

    def _pull_arrow(self, shape, at):
        """SolidWorks: the direction-of-pull arrow on the neutral plane; Reverse Direction flips it."""
        try:
            import Part
            from . import partingdraft
            face = shape.Faces[0] if getattr(shape, "Faces", None) else None
            if partingdraft.edge_as_pull(*self.plane):
                n = partingdraft.pull_of(*self.plane)[1]
            elif face is None:
                return []
            else:
                u0, u1, v0, v1 = face.ParameterRange
                n = face.normalAt((u0 + u1) / 2.0, (v0 + v1) / 2.0)
            box = self.base.Shape.BoundBox if self.base is not None else shape.BoundBox
            size = max(box.DiagonalLength * 0.25, 5.0)
            button = self.pull_reverse if self.parting() else self.reverse
            if self._manual_plane():
                size = max(box.DiagonalLength * 0.043, 0.01)
            if partingdraft.true_pull_on():
                # the way the walls really narrow, whichever way the picked face looks out
                if not self.parting():
                    n = partingdraft.neutral_pull(*self.plane) * (-1 if self._pull_turned() else 1)
                if button is not None and button.isChecked():
                    n = n * -1
            elif self._manual_plane():
                if button.isChecked():
                    n = n * -1
            elif button is None or not button.isChecked():
                n = n * -1
            tip = at + n * size
            side = n.cross(App.Vector(1, 0, 0))
            if side.Length < 1e-6:
                side = n.cross(App.Vector(0, 1, 0))
            side.normalize()
            head = size * 0.2
            back = tip - n * head
            return [Part.makeLine(at, tip), Part.makeLine(tip, back + side * head * 0.5),
                    Part.makeLine(tip, back - side * head * 0.5)]
        except Exception as error:
            App.Console.PrintLog("FreeCAD: Draft pull arrow: %s\n" % error)
            return []

    def _draw_neutral(self):
        """SolidWorks: the picked neutral plane's whole rim in cyan with a "Neutral Plane" label,
        and a "Faces to Draft" label on the faces (Parting Line: "Direction of Pull")."""
        edges, texts = [], []
        manual = self._manual_plane()
        ink = (0.20, 0.21, 0.24)
        try:
            shape = self._plane_shape()
            if self.plane is not None and shape is not None:
                if self.plane[1].startswith("Face"):
                    edges = list(shape.Edges)
                    longest = max(shape.OuterWire.Edges, key=lambda e: e.Length)
                    at = longest.valueAt((longest.FirstParameter + longest.LastParameter) / 2.0)
                elif self.plane[1].startswith("Edge"):
                    edges = [shape]
                    at = shape.valueAt((shape.FirstParameter + shape.LastParameter) / 2.0)
                elif hasattr(self.plane[0], "Placement"):
                    at = self.plane[0].Placement.Base
                    edges = [e for e in getattr(shape, "Edges", [])]
                else:
                    at = shape.BoundBox.Center
                if manual:
                    edges = []
                    texts.append((shape.BoundBox.Center, "Neutral Plane", ink))
                    if self.plane[1].startswith("Face") and longest.Vertexes and self.overlay.view is not None:
                        vertices = shape.OuterWire.Vertexes
                        at = min((v.Point for v in vertices),
                                 key=lambda p: on_screen(self.overlay.view, self.base, p)[0])
                else:
                    texts.append((at, "Direction of Pull" if self.parting() else "Neutral Plane", NEUTRAL_CYAN))
                edges += self._pull_arrow(shape, at)
            if self.items and not self.parting():
                face = self.base.Shape.getElement(self.items[0 if manual else -1])
                u0, u1, v0, v1 = face.ParameterRange
                spot = face.valueAt((u0 + u1) / 2.0, (v0 + v1) / 2.0)
                if manual:
                    spot.z -= face.BoundBox.ZLength * 0.12
                texts.append((spot, "Faces to Draft", ink if manual else FACES_PINK))
        except Exception as error:
            App.Console.PrintLog("FreeCAD: Draft marks: %s\n" % error)
        if manual and draft_picks_sw() and hasattr(self.overlay, "show_callouts"):
            # SW read 89: blue rims on both picks, boxed labels on leaders; only the pull arrow stays a plain mark
            texts = []
            ink = (0.55, 0.55, 0.56)     # SW's small pull arrow at the corner is grey
            self._draw_sw_callouts()
        elif hasattr(self.overlay, "show_callouts"):
            self.overlay.show_callouts([], None, [])
        self.overlay.show_marks(edges, ink if manual else NEUTRAL_CYAN, texts)

    def _draw_sw_callouts(self):
        rims, callouts = [], []
        try:
            shape = self._plane_shape()
            if self.plane is not None and shape is not None and self.plane[1].startswith("Face"):
                rims += list(shape.Edges)
                face = shape.Faces[0]
                u0, u1, v0, v1 = face.ParameterRange
                callouts.append((face.valueAt((u0 + u1) / 2.0, (v0 + v1) / 2.0), "Neutral Plane", (40, 150), "above"))
            if self.items and self.base is not None:
                for n, sub in enumerate(self.items):
                    face = self.base.Shape.getElement(sub)
                    rims += list(face.Edges)
                    if n == 0:
                        u0, u1, v0, v1 = face.ParameterRange
                        callouts.append((face.valueAt((u0 + u1) / 2.0, (v0 + v1) / 2.0), "Draft Face", (110, -10), "right"))
        except Exception as error:
            App.Console.PrintLog("FreeCAD: Draft callouts: %s\n" % error)
        self.overlay.show_callouts(rims, DRAFT_SW_RIM, callouts)

    def _fill(self):
        super()._fill()
        self.plane_list.clear()
        if self.plane is not None:
            obj, sub = self.plane
            self.plane_list.addItem("%s@%s" % (sub, obj.Label) if sub else obj.Label)
        self.plane_list.setStyleSheet("QListWidget { background: %s; }" % (PICK_BLUE if self.active == "plane" else "white"))   # look audit AP2: light blue as every page; the callout colour stays on the strip
        self.list.setStyleSheet("QListWidget { background: %s; }" % (PICK_BLUE if self.active == "items" else "white"))
        if hasattr(self, "pull_list"):
            self.pull_list.clear()
            for i in range(self.plane_list.count()):
                self.pull_list.addItem(self.plane_list.item(i).text())
            self.pull_list.setStyleSheet(self.plane_list.styleSheet())
            row = self.edge_list.currentRow()
            self.edge_list.blockSignals(True)
            self.edge_list.clear()
            for n in self.item_names():
                self.edge_list.addItem(n)
            if self.edge_list.count():
                self.edge_list.setCurrentRow(row if 0 <= row < self.edge_list.count() else self.edge_list.count() - 1)
            self.edge_list.blockSignals(False)
            self.edge_list.setStyleSheet(self.list.styleSheet())

    def other_pick(self, obj, sub):
        if self.active != "plane":
            return False
        if self._edge_pull(obj, sub):
            if sub and obj is not self.base:
                name = to_base(self.base, obj, sub)
                if name is not None:
                    obj, sub = self.base, name
                elif self.body is not None and obj in _features(self.body):
                    return False
            self.plane = (obj, sub)
            self.active = "items"
            return True
        if not (refplane.kind_of(obj, sub) == "plane"):
            return False
        if obj is not self.base and sub:
            name = to_base(self.base, obj, sub)
            if name is None:
                return False
            obj, sub = self.base, name
        self.plane = (obj, sub)
        self.active = "items"
        return True

    def _edge_pull(self, obj, sub):
        """Parting Line: the picked straight edge or axis gives the Direction of Pull (a Step Draft turns
        the faces about its plane, so it needs one). Switch DraftPullFromEdge."""
        from . import partingdraft
        try:
            return (self.draft_type() == "Parting Line" and partingdraft.edge_as_pull(obj, sub or "")
                    and App.ParamGet(PARAMS_FW).GetBool("DraftPullFromEdge", True))
        except Exception as _fw_err:
            _fw_log("filletpm.py:edge pull", _fw_err)
            return False

    def _add(self, obj, sub):
        """Parting Line / Step Draft: a pick on a sketch edge (the Split Line's sketch lying on
        the seam) takes the part's edges that run along it, as SolidWorks takes the solid edge
        (ChatGPT E13-21)."""
        try:
            o, s = refplane.resolve(obj, sub or "")
        except Exception:
            o, s = obj, sub or ""
        if self.base is not None and self.active == "items" and getattr(self, "type_radios", None) and \
                self.parting() and s.startswith("Edge") and _is_sketch(o):
            names = _edges_along(self.base.Shape, o, s)
            if names:
                if all(n in self.items for n in names):
                    self.items = [n for n in self.items if n not in names]
                else:
                    self.items += [n for n in names if n not in self.items]
                return True
            return False
        return super()._add(obj, sub)

    def item_names(self):
        if getattr(self, "type_radios", None) and self.parting():
            return ["Edge<%d>" % (i + 1) for i in range(len(self.items))]
        first = 2 if self.plane and self.plane[1].startswith("Face") else 1
        return ["Face<%d>" % (i + first) for i in range(len(self.items))]

    UNIT = "°"

    def callout_name(self):
        return "Angle"

    def size(self):
        return self.angle.value()

    def set_size(self, value):
        if value > 0:
            self.angle.setValue(value)

    def apply(self, f):
        obj, sub = self.plane
        from . import partingdraft, simplefeature
        if partingdraft.is_parting_draft(f):
            f.PullPlane = (obj, [sub] if sub else [""])
            simplefeature.put_value(f, "Angle", self.angle.value())     # (an angle per configuration stays that)
            f.Reversed = self.pull_reverse.isChecked()
            f.Mode = self.draft_type()
            self.others = [x for x in self.others if x in self.items]
            f.OtherFaces = list(self.others)
            f.AlongTangent = self.line_propagation.currentIndex() == 1
            f.Steps = next((r.text() for r in getattr(self, "steps_radios", []) if r.isChecked()), partingdraft.STEPS[0])
            f.ReducedAngle = self.reduced.isChecked()
            f.Direction2 = self.direction2.isChecked()
            simplefeature.put_value(f, "Angle2", self.angle2.value())
            f.Symmetric = self.symmetric.isChecked()
            partingdraft.mark_round(f)
            self._parting_rows()
            return
        mode = self.propagation.currentText()
        if "SWFacePropagation" not in f.PropertiesList:
            f.addProperty("App::PropertyString", "SWFacePropagation", "FreeCAD", "Face propagation")
            f.addProperty("App::PropertyStringList", "SWPickedFaces", "FreeCAD", "The faces picked (before propagation)")
        f.SWFacePropagation = mode
        f.SWPickedFaces = list(self.items)
        drafted = self.drafted_faces()
        if drafted != list(self.items):
            f.Base = (self.base, drafted)
        f.NeutralPlane = (obj, [sub] if sub else [""])
        simplefeature.put_value(f, "Angle", self.angle.value())
        f.Reversed = self.reverse.isChecked() != self._pull_turned()

    def remember(self):
        params().SetFloat("DraftAngle", self.angle.value())


class _OnShow(QtCore.QObject):
    """Calls back once, just after the watched widget is first shown."""

    def __init__(self, widget, callback):
        super().__init__(widget)
        self.callback = callback
        widget.installEventFilter(self)

    def eventFilter(self, watched, event):
        if not isinstance(event, QtCore.QEvent):
            return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
        try:
            if event.type() == QtCore.QEvent.Show and self.callback is not None:
                callback, self.callback = self.callback, None
                QtCore.QTimer.singleShot(0, callback)
        except Exception as _fw_err:
            _fw_log("filletpm.py:3960", _fw_err)
        return False


class _Activate(QtCore.QObject):
    """A click in a selection box makes it the one taking picks (SolidWorks)."""

    def __init__(self, panel, key, widget):
        super().__init__(widget)
        self.panel, self.key = panel, key

    def eventFilter(self, watched, event):
        if not isinstance(event, QtCore.QEvent):
            return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
        if event.type() in (QtCore.QEvent.FocusIn, QtCore.QEvent.MouseButtonPress):
            self.panel.active = self.key
            self.panel._fill()
        return False


PANELS = {FILLET: FilletPanel, CHAMFER: ChamferPanel, SHELL: ShellPanel, DRAFT: DraftPanel}


# --------------------------------------------------------------------------- starting the pages
def _body_of(obj):
    try:
        return obj.getParentGeoFeatureGroup()
    except Exception:
        return None


def _show_page(panel):
    """Lay out the selection group before the first visible checkbox paint."""
    if panel.TYPE == SHELL and not panel._shell_live():
        return
    dress = panel.TYPE in (CHAMFER, FILLET)
    if dress:
        try:
            # Reserve the glyph column before Qt measures the Items group.
            from . import pmlayout
            pmlayout._box_icons(panel.tangent.parentWidget())
        except Exception as error:
            _fw_log("filletpm.py:items glyph", error)
    Gui.Control.showDialog(panel)
    if not dress or panel.closing:
        return
    try:
        from . import propertymanager
        view = panel.tangent
        while view is not None and not view.inherits("Gui::TaskView::TaskView"):
            view = view.parentWidget()
        if view is None or not panel.tangent.isVisible():
            return
        # FreeCAD has attached the task boxes. Place the header on this page
        # now and let the normal styling pass use the actual field column.
        propertymanager.style(view)
        for box in panel.form:
            w = box
            while w is not None and w is not view:
                if w.layout() is not None:
                    w.layout().activate()
                if w.inherits("QSint::ActionPanel"):
                    break
                w = w.parentWidget()
    except Exception as error:
        _fw_log("filletpm.py:initial layout", error)


def open_page(feature, transaction=True):
    """Edit an existing fillet or chamfer on its SolidWorks page."""
    body = _body_of(feature)
    from . import multishell
    from . import vertexchamfer, multiradius, offsetchamfer, conicfillet, partingdraft, setbackfillet
    if multishell.is_multi_shell(feature):
        panel = ShellPanel
    elif vertexchamfer.is_vertex_chamfer(feature) or offsetchamfer.is_offset_chamfer(feature):
        panel = ChamferPanel
    elif conicfillet.is_conic_fillet(feature) and getattr(feature, "Kind", "") == "Chamfer":
        panel = ChamferPanel
    elif multiradius.is_multi_radius(feature) or conicfillet.is_conic_fillet(feature) or \
            setbackfillet.is_setback_fillet(feature):
        panel = FilletPanel
    elif partingdraft.is_parting_draft(feature):
        panel = DraftPanel
    else:
        panel = PANELS.get(feature.TypeId)
    if body is None or panel is None:
        return False
    _show_page(panel(feature.Document, body, feature=feature, transaction=transaction))
    return True


def _bore_wall(tip, name):
    """Uninterrupted cylindrical wall with two circular rims and a seam."""
    if not name.startswith("Face"):
        return False
    face = tip.Shape.getElement(name)
    if type(face.Surface).__name__ != "Cylinder":
        return False
    rims = [e for e in face.Edges if not e.isSeam(face)]
    return len(rims) == 2 and all(e.isClosed() and type(e.Curve).__name__ == "Circle" for e in rims)


def start_new(type_id, doc=None, picks=None):
    doc = doc or App.ActiveDocument
    if doc is None:
        return False
    if type_id == FILLET and picks is None:
        # edges of a surface body picked: SolidWorks' Fillet rounds surfaces on the same page
        try:
            from . import surfacefillet, surfacefilletpm
            edges, faces = surfacefillet._preselected()
            if edges and not faces and surfacefilletpm.enabled():
                return surfacefilletpm.open_new(doc, edges)
        except Exception as _fw_err:
            _fw_log("filletpm.py:surface-fillet", _fw_err)
    from . import simplefeature
    body = refplane.body_of(doc)
    adopted = body is not None and simplefeature._adopted.pop(doc.Name, None) == body.Name     # from another Fillet Type
    if body is None:
        from . import solidbody          # a Part or imported solid is the body, the SolidWorks way
        body = solidbody.adopt(doc)
        adopted = body is not None
        if adopted and picks is None:
            solidbody.move_picks(body)
    if body is None or (body.Tip is None and getattr(body, "BaseFeature", None) is None):
        return False
    group_row = None
    if picks is None:
        picks = []
        entries = Gui.Selection.getSelectionEx(doc.Name)
        from . import fmtree
        original = fmtree.history_row()
        if original is not None and original.Document is doc:
            # A through-cut row names a single Fillet target. Its wall on
            # the current tip supplies both rims. Chamfer waits for a pick.
            if (type_id == FILLET and original.TypeId == "PartDesign::Pocket"
                    and len(entries) == 1 and entries[0].Object is body.Tip
                    and len(entries[0].SubElementNames) == 1
                    and _bore_wall(body.Tip, entries[0].SubElementNames[0])):
                group_row = original
            else:
                entries = []
        for entry in entries:
            if type_id in (FILLET, CHAMFER) and entry.Object.TypeId == "PartDesign::FeatureAdditivePython":
                from . import fmtree
                if fmtree.is_rib_highlight(entry.Object, entry.SubElementNames):
                    # The reference accepts a single Rib1 in Fillet and
                    # ignores the same row in Chamfer. Preserve manual picks.
                    if type_id == CHAMFER:
                        continue
                    if len(entries) == 1:
                        group_row = entry.Object
            if type_id in (FILLET, CHAMFER) and entry.Object.TypeId == DRAFT:
                from . import fmtree
                if fmtree.is_draft_outline(entry.Object, entry.SubElementNames):
                    # The row outlines existing walls. It did not create these
                    # edges or ask to round every one of them.
                    picks.append((entry.Object, ""))
                    continue
            for sub in (entry.SubElementNames or ("",)):
                picks.append(refplane.resolve(entry.Object, sub))
    Gui.Selection.clearSelection()
    panel = PANELS[type_id](doc, body, picks)
    if group_row is not None and panel.base is entries[0].Object and panel.items:
        panel._group_label = group_row.Label
        panel._group_picks = tuple(panel.items)
        panel._fill()
    panel.adopted = body.Name if adopted else ""
    _show_page(panel)
    return True


def _give_back(panel):
    """SolidWorks: Cancel leaves nothing. The body made around an imported solid for this first feature goes again."""
    name, panel.adopted = panel.adopted, ""
    try:
        body = panel.doc.getObject(name) if name else None
        if body is not None:
            from . import simplefeature
            simplefeature._undo_adopt(panel.doc, body, "")
    except Exception as _fw_err:
        _fw_log("filletpm.py:give back", _fw_err)


def _native_cancel():
    for box in Gui.getMainWindow().findChildren(QtWidgets.QDialogButtonBox):
        button = box.button(QtWidgets.QDialogButtonBox.Cancel)
        if button is not None and box.window() is Gui.getMainWindow():
            return button
    return None


def take_over(obj, fresh):
    """FreeCAD's own Fillet or Chamfer panel just opened for obj: close it and open this page
    with the same picks (a new feature: fresh) or on the feature (an edit)."""
    if current() is not None or obj is None:
        return
    try:
        doc, name = obj.Document, obj.Name
        type_id = obj.TypeId
        picks = []
        values = {}
        if fresh:
            base = obj.Base[0] if obj.Base else None
            if getattr(obj, "UseAllEdges", False) and base is not None:
                picks = [(base, "")]
            elif base is not None:
                picks = [(base, s) for s in obj.Base[1]]
    except Exception:
        return
    from . import quietedit
    if fresh or not quietedit.close(obj):
        cancel = _native_cancel()
        if cancel is None:
            return
        cancel.click()      # FreeCAD's own cancel: a new feature goes, an edit is left unchanged

    def start():
        if Gui.Control.activeDialog():
            return
        if fresh:
            start_new(type_id, doc, picks)
        else:
            feature = doc.getObject(name)
            if feature is not None:
                open_page(feature)
    QtCore.QTimer.singleShot(0, start)


_own_mesh = {}      # (document, feature) -> Deviation, AngularDeflection it had when its Body got BODY_MESH


def _own_mesh_back(doc):
    """redomesh r1: Redo of a fillet (or Undo of a deleted body) sets the Body's coarse mesh setting again, and FreeCAD
    copies it to the features: round holes were drawn as octagons. Each feature gets its own setting back."""
    dev, ang = BODY_MESH

    def coarse(vo):
        return abs(float(vo.Deviation) - dev) < 1e-9 and abs(float(vo.AngularDeflection) - ang) < 1e-6

    try:
        for body in doc.findObjects("PartDesign::Body"):
            if body.ViewObject is None or not coarse(body.ViewObject):
                continue
            feats = [o for o in body.Group if getattr(o, "ViewObject", None) is not None
                     and "AngularDeflection" in o.ViewObject.PropertiesList
                     and "Deviation" in o.ViewObject.PropertiesList]
            fine = next(((float(o.ViewObject.Deviation), float(o.ViewObject.AngularDeflection)) for o in feats
                         if not coarse(o.ViewObject)), None)
            if fine is None:
                part = App.ParamGet("User parameter:BaseApp/Preferences/Mod/Part")
                fine = (part.GetFloat("MeshDeviation", 0.5), part.GetFloat("MeshAngularDeflection", 28.5))
            for o in feats:
                if coarse(o.ViewObject):
                    d, a = _own_mesh.get((doc.Name, o.Name), fine)
                    o.ViewObject.Deviation = d
                    o.ViewObject.AngularDeflection = a
    except Exception as _fw_err:
        _fw_log("filletpm.py:own_mesh_back", _fw_err)


class _AppObserver:
    def slotUndoDocument(self, doc):
        _own_mesh_back(doc)

    def slotRedoDocument(self, doc):
        _own_mesh_back(doc)

    def slotDeletedDocument(self, doc):
        for key in [k for k in _own_mesh if k[0] == doc.Name]:
            del _own_mesh[key]

    def slotCreatedObject(self, obj):
        try:
            if obj.TypeId in PANELS and current() is None and not obj.Document.Restoring:
                pmtakeover.note_new(_created, obj)
        except Exception as _fw_err:
            _fw_log("filletpm.py:4088", _fw_err)


def _view_changed(view_provider, prop):
    if prop != "DisplayModeBody":
        return
    try:
        doc, name = view_provider.Object.Document.Name, view_provider.Object.Name
    except Exception:
        return
    QtCore.QTimer.singleShot(0, lambda: _body_tip_fine(doc, name))


class _GuiObserver:
    def slotInEdit(self, view_provider):
        try:
            obj = view_provider.Object
        except Exception:
            return
        if obj.TypeId in PANELS and enabled() and "SWBreakPicks" not in obj.PropertiesList:
            # a sheet metal Break-Corner is a Chamfer/Fillet too: smbreakcorner opens its own PM
            if current() is None:
                from . import quietedit
                quietedit.note(obj)
            fresh = pmtakeover.is_new(_created, obj)        # asked now: FreeCAD's panel closes that step
            try:
                if not fresh:
                    # an edit never starts from the last values used: filletchamfer counts a
                    # feature as new for 30 s after it is made, and one edited that soon lost its
                    # own radius or chamfer type, Cancel or not (said now: FreeCAD's panel is
                    # dressed before take_over runs)
                    from . import filletchamfer
                    filletchamfer.not_fresh(obj)
            except Exception:
                pass
            QtCore.QTimer.singleShot(0, lambda: take_over(obj, fresh))


def _body_tip_fine(doc_name, name):
    """BodyOwnMeshLean: a Body switched to Tip display draws its own mesh, so it gets its features'
    mesh setting back instead of the coarse one it kept for the unseen mesh (lead review N1). FreeCAD
    copies the values to its features, which have them already."""
    try:
        body = App.getDocument(doc_name).getObject(name)
        vo = body.ViewObject if body is not None else None
        if vo is None or body.TypeId != "PartDesign::Body" or getattr(vo, "DisplayModeBody", "") != "Tip":
            return False
        dev, ang = BODY_MESH
        if abs(float(vo.Deviation) - dev) > 1e-9 or abs(float(vo.AngularDeflection) - ang) > 1e-6:
            return False        # not FreeWorks' coarse setting: the person's own, left alone
        src = body.Tip if body.Tip is not None else None
        svo = getattr(src, "ViewObject", None)
        if svo is None or "Deviation" not in svo.PropertiesList:
            src = next((o for o in body.Group if getattr(o, "ViewObject", None) is not None
                        and "Deviation" in o.ViewObject.PropertiesList), None)
            svo = src.ViewObject if src is not None else None
        if svo is None:
            want = (App.ParamGet("User parameter:BaseApp/Preferences/Mod/Part").GetFloat("MeshDeviation", 0.5),
                    App.ParamGet("User parameter:BaseApp/Preferences/Mod/Part").GetFloat("MeshAngularDeflection", 28.5))
        else:
            want = (float(svo.Deviation), float(svo.AngularDeflection))
        vo.AngularDeflection = want[1]
        vo.Deviation = want[0]
        return True
    except Exception as _fw_err:
        _fw_log("filletpm.py:body_tip_fine", _fw_err)
        return False


def enabled():
    return params().GetBool("SolidWorksPages", True)


COMMANDS = {"PartDesign_Fillet": FILLET, "PartDesign_Chamfer": CHAMFER, "PartDesign_Thickness": SHELL,
            "PartDesign_Draft": DRAFT}
_passing = [False]


def _run(name):
    """FreeCAD's Fillet or Chamfer command was started: open the SolidWorks page instead. A
    FreeWorks page already open goes first, as SolidWorks closes one PropertyManager for the next."""
    page = current()
    if page is not None and Gui.Control.activeDialog():
        try:
            page.reject()
        except Exception as _fw_err:
            _fw_log("filletpm.py:4122", _fw_err)
    if Gui.Control.activeDialog():
        return False
    try:
        made = start_new(COMMANDS[name])
        if made:
            _note(name)
        return made
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: %s page not opened: %s\n" % (name, error))
        return False


def _note(name):
    """Enter repeats it (Repeat Last Command): its button no longer reaches the view keys' hook."""
    try:
        from . import shell as shell_module
        sh = shell_module.shell()
        if sh is not None:
            sh.note_command(name)
    except Exception as _fw_err:
        _fw_log("filletpm.py:4143", _fw_err)


def run_native(name):
    original = getattr(Gui.runCommand, "freeworks_fillet_original", Gui.runCommand)
    _passing[0] = True
    try:
        original(name, 0)
    finally:
        _passing[0] = False


def _hook_commands():
    if not hasattr(Gui.runCommand, "freeworks_fillet_original"):
        original = Gui.runCommand

        def run_command(name, *args, **kw):
            if name in COMMANDS and not _passing[0] and enabled() and _run(name):
                return None
            return original(name, *args, **kw)
        run_command.freeworks_fillet_original = original
        for attr in dir(original):      # keep the marks of earlier wrappers (Confirm Delete)
            if attr.startswith("swstyle_") or attr.startswith("freeworks_"):
                try:
                    setattr(run_command, attr, getattr(original, attr))
                except Exception as _fw_err:
                    _fw_log("filletpm.py:4169", _fw_err)
        run_command.freeworks_fillet_original = original
        Gui.runCommand = run_command
    for name in COMMANDS:
        try:
            actions = Gui.Command.get(name).getAction()
        except Exception:
            actions = []
        for action in actions:
            if action is None or action.property("freeworks_fillet_page"):
                continue
            try:
                action.triggered.disconnect()
            except Exception as error:
                App.Console.PrintWarning("FreeCAD: %s not hooked: %s\n" % (name, error))
                continue
            action.setProperty("freeworks_fillet_page", True)
            action.triggered.connect(lambda checked=False, n=name: Gui.runCommand(n, 0))


def _workbench_changed(*args):
    # a workbench's command buttons (QActions) exist only once it is first opened: hook them then,
    # or the ribbon runs FreeCAD's own command first ("Chamfer1: No edges specified", run19)
    QtCore.QTimer.singleShot(0, _hook_commands)


_wb_hooked = []


def install():
    _hook_commands()
    try:
        from . import seamturn
        seamturn.install()      # FreeCAD's Fillet and Chamfer across the line where a cylinder starts
        from . import arcfillet
        arcfillet.install()     # a fillet as big as the arc it runs along closed FreeCAD
        draftwait.install()     # a draft of round walls that cross can stand still for good
    except Exception as _fw_err:
        _fw_log("filletpm.py:seamturn", _fw_err)
    if not _wb_hooked:
        try:
            Gui.getMainWindow().workbenchActivated.connect(_workbench_changed)
            _wb_hooked.append(True)
        except Exception as _fw_err:
            _fw_log("filletpm.py:4205", _fw_err)
    if _observers:
        return
    a, g = _AppObserver(), _GuiObserver()
    App.addDocumentObserver(a)
    Gui.addDocumentObserver(g)
    _observers.extend([a, g])
    from . import viewwatch
    viewwatch.listen(_view_changed)


def remove():
    from . import viewwatch
    viewwatch.unlisten(_view_changed)
    while _observers:
        o = _observers.pop()
        try:
            App.removeDocumentObserver(o)
        except Exception as _fw_err:
            _fw_log("filletpm.py:4220", _fw_err)
        try:
            Gui.removeDocumentObserver(o)
        except Exception as _fw_err:
            _fw_log("filletpm.py:4224", _fw_err)
    try:
        from . import seamturn
        seamturn.remove()
    except Exception as _fw_err:
        _fw_log("filletpm.py:seamturn off", _fw_err)
