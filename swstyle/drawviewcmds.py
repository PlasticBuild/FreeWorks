# FreeWorks: the commands of SolidWorks' drawing view right-click menu (stock FreeCAD TechDraw).
"""Lock View Position, Alignment (Align Horizontal/Vertical to Origin or by Center, Break and Default Alignment),
Tangent Edge (Visible / With Font / Removed), Hide / Show, Open the model, and the view's Properties dialog.
They act on the views picked on the sheet; the right-click thread puts them in the menu."""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import math

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

from . import cosmeticsafe
from . import drawcrop
from . import drawings as D
from . import drawviews as DV

V = App.Vector


def picked_views():
    out = []
    for sel in Gui.Selection.getSelectionEx("", 0):
        o = sel.Object
        if o.isDerivedFrom("TechDraw::DrawView") and o not in out:
            out.append(o)
    v, _ = D.picked_view_and_edge()
    if v is not None and v not in out:
        out.append(v)
    return [o for o in out if o.isDerivedFrom("TechDraw::DrawViewPart")]


def _prop(o, name, kind="App::PropertyString", doc=""):
    if name not in o.PropertiesList:
        o.addProperty(kind, name, "FreeCAD", doc)


def model_centre_on_sheet(v):
    """Where the model origin of view v is on the sheet."""
    x0, y0 = D.view_position(v)
    k = DV.view_scale(v)
    d, x, y = D.view_frame(v)
    c = DV.placed_centre(v)
    u, w = c.dot(x) * k, c.dot(y) * k
    r = float(getattr(v, "Rotation", 0) or 0)
    if r:                       # a turned view (an Auxiliary View, Rotate View) turns its model about the view's centre
        cr, sr = math.cos(math.radians(r)), math.sin(math.radians(r))
        u, w = u * cr - w * sr, u * sr + w * cr
    return x0 - u, y0 - w


def view_centre(v):
    a, b, c, d = DV.view_box(v)
    return (a + c) / 2, (b + d) / 2


def align(view, target, axis, by="Center"):
    """Moves view so it lines up with target: axis Horizontal (same y) or Vertical (same x), by Center or Origin."""
    if by == "Origin":
        p, q = model_centre_on_sheet(view), model_centre_on_sheet(target)
    else:
        p, q = view_centre(view), view_centre(target)
    o = drawcrop.mover(view)
    if axis == "Horizontal":
        o.Y = float(o.Y) + (q[1] - p[1])
    else:
        o.X = float(o.X) + (q[0] - p[0])
    install_alignment()
    _prop(view, "SWAlignedTo", doc="the view this one is aligned with")
    _prop(view, "SWAlignment", doc="Horizontal/Vertical by Center/Origin")
    view.SWAlignedTo = target.Name
    view.SWAlignment = "%s %s" % (axis, by)
    if "SWAlignmentBroken" in view.PropertiesList:
        view.SWAlignmentBroken = False
    view.Document.recompute()


def default_parent(view):
    """The view a projected/section/auxiliary view was made from (SolidWorks' default alignment)."""
    for o in view.InList:
        if o.TypeId == "TechDraw::DrawProjGroup":
            anchor = getattr(o, "Anchor", None)
            return anchor if anchor is not None and anchor != view else None
    for name in ("BaseView", "SWParent"):
        p = getattr(view, name, None)
        if isinstance(p, str):
            try:
                p = view.Document.getObject(p)
            except Exception:
                p = None
        if p is not None:
            return p
    return None


# SolidWorks keeps a section view cut by an angled line (and an auxiliary view) in line with its parent along the
# arrows: it slides only that way and follows the parent; Default Alignment puts it back on that line. On: so here.
# Off: an angled section view is free, and Default Alignment lines such views up across or down.
ALIGN_ALONG_ARROWS = True
SECTION_TYPES = ("TechDraw::DrawViewSection", "TechDraw::DrawComplexSection")


PARENT_TURN = "SWParentTurn"


def note_turn(view, parent):
    """Keeps how far parent is turned on the sheet while view is made from it. The two are kept in line by that: a parent that
    is turned later leaves its views where they are."""
    from . import drawannot
    turn = drawannot.shown_turn(parent)
    if PARENT_TURN not in view.PropertiesList:
        if not turn:
            return
        view.addProperty("App::PropertyFloat", PARENT_TURN, "FreeCAD", "how far the view this one was made from was turned")
        view.setPropertyStatus(PARENT_TURN, "Hidden")
    setattr(view, PARENT_TURN, turn)


def _parent_frame(parent, view):
    """(direction to the viewer, sheet right, sheet up) of parent, turned as it was when view was made from it."""
    from . import drawannot
    return drawannot.turned_frame(parent, float(getattr(view, PARENT_TURN, 0.0) or 0.0))


def _along_arrows(view, parent):
    """ALIGN_ALONG_ARROWS: True when view's default alignment with parent is along its arrows (an auxiliary view, or
    a section view cut by a line that is neither across nor down)."""
    if not ALIGN_ALONG_ARROWS or parent is None:
        return False
    if not (getattr(view, "SWAuxiliary", "") or view.TypeId in SECTION_TYPES):
        return False
    return _along(view, parent) is not None and _axis_of(view, parent) is None


def _axis_of(view, parent):
    """Horizontal / Vertical when view looks straight across / down parent, else None."""
    try:
        dv = App.Vector(view.Direction)
        dv.normalize()
        pd, px, py = _parent_frame(parent, view)
        if abs(dv.dot(px)) > 0.999:
            return "Horizontal"
        if abs(dv.dot(py)) > 0.999:
            return "Vertical"
    except Exception as _fw_err:
        _fw_log("drawviewcmds.py:axis of", _fw_err)
    return None


def default_alignment(view):
    parent = default_parent(view)
    if parent is None:
        return False
    if _along_arrows(view, parent):
        for name in ("SWAlignedTo", "SWAlignment"):
            if name in view.PropertiesList:
                setattr(view, name, "")
        if "SWAlignmentBroken" in view.PropertiesList:
            view.SWAlignmentBroken = False
        install_alignment()
        keep_aligned(view)
        view.Document.recompute()
        return True
    px, py = D.view_position(parent)
    x, y = D.view_position(view)
    axis = "Horizontal" if abs(x - px) >= abs(y - py) else "Vertical"
    align(view, parent, axis, "Origin")
    return True


def break_alignment(view):
    for name in ("SWAlignedTo", "SWAlignment"):
        if name in view.PropertiesList:
            setattr(view, name, "")
    _prop(view, "SWAlignmentBroken", "App::PropertyBool", "alignment broken by the user")
    view.SWAlignmentBroken = True


# SolidWorks keeps aligned views in line: a projected view (or one aligned with Align Horizontal / Vertical)
# follows the view it is aligned with, and dragging it slides it along the alignment only, until Break Alignment.
def alignment_of(view):
    """(target, axis, by) the view is kept in line with, else None: an Align command's own alignment, else the
    default alignment of a projected / section view with its parent (by Origin, along the projection)."""
    doc = view.Document
    name = getattr(view, "SWAlignedTo", "") or ""
    if name:
        t = doc.getObject(name)
        axis, _, by = (getattr(view, "SWAlignment", "") or "Horizontal Center").partition(" ")
        return (t, axis, by or "Center") if t is not None and t is not view else None
    if getattr(view, "SWAlignmentBroken", False) or not view.isDerivedFrom("TechDraw::DrawViewPart"):
        return None
    if any(o.TypeId == "TechDraw::DrawProjGroup" for o in view.InList):
        return None                                 # TechDraw keeps its own projection groups in line
    if getattr(view, "SWFlatPattern", False) or view.TypeId == "TechDraw::DrawViewDetail":
        return None
    parent = default_parent(view)
    if parent is None or not parent.isDerivedFrom("TechDraw::DrawViewPart"):
        return None
    if ALIGN_ALONG_ARROWS and view.TypeId in SECTION_TYPES and _along_arrows(view, parent):
        return parent, "Along", "Origin"        # an angled section: in line along its arrows, as an auxiliary view
    if getattr(view, "SWAuxiliary", ""):
        # SolidWorks: an auxiliary view stays in line with its parent along its arrow (square to the reference
        # edge), slides only that way, and follows the parent
        return (parent, "Along", "Origin") if _along(view, parent) is not None else None
    try:
        dv = App.Vector(view.Direction)
        pd, px, py = _parent_frame(parent, view)
        dv.normalize()
        if abs(dv.dot(pd)) > 1e-6:
            return None                             # not looking across the parent (an iso, a detail...)
        if abs(dv.dot(px)) > 0.999:
            return parent, "Horizontal", "Origin"  # right / left (or a section cut by a vertical line)
        if abs(dv.dot(py)) > 0.999:
            return parent, "Vertical", "Origin"    # top / bottom
    except Exception as _fw_err:
        _fw_log("drawviewcmds.py:147", _fw_err)
    return None


def _along(view, target):
    """The sheet direction (unit, y up) from target to its auxiliary view: the auxiliary view's line of sight in
    target's frame. None when it does not look across target."""
    try:
        dv = App.Vector(view.Direction)
        dv.normalize()
        pd, px, py = _parent_frame(target, view)
        if abs(dv.dot(pd)) > 1e-6:
            return None
        n = (dv.dot(px), dv.dot(py))
        L = (n[0] ** 2 + n[1] ** 2) ** 0.5
        return (n[0] / L, n[1] / L) if L > 1e-9 else None
    except Exception:
        return None


def _runs_with(view, target):
    """True when what lies across view's arrows in target lies the same way in view: an auxiliary view is turned for that. A
    section along a slanted line stands upright beside it and an aligned section is unfolded: the model's origin in such a
    view says nothing about its line, so they are put in line by their centres."""
    if getattr(view, "ProjectionStrategy", "Offset") != "Offset":
        return False
    _d, x, _y = D.view_frame(view)
    _pd, px, py = D.view_frame(target)
    r = math.radians(float(getattr(view, "Rotation", 0) or 0) - float(getattr(target, "Rotation", 0) or 0))
    return math.hypot(x.dot(px) - math.cos(r), x.dot(py) - math.sin(r)) < 1e-3


def _mirrored(view, target, axis):
    """True when view runs the other way along the aligned axis (a section seen from the far side): the model
    origins of the two are not opposite each other, so the views are kept in line by their centres."""
    try:
        i = 2 if axis == "Horizontal" else 1
        return D.view_frame(view)[i].dot(_parent_frame(target, view)[i]) < -0.5
    except Exception:
        return False


def _offset(view, target, axis, by):
    from . import drawviewbodies
    if by == "Origin" and not _mirrored(view, target, axis):
        p, q = model_centre_on_sheet(view), model_centre_on_sheet(target)
    elif by == "Origin" and (drawviewbodies.partial(view) or drawviewbodies.partial(target)):
        p, q = D.view_position(view), D.view_position(target)       # as with all bodies: they keep their places
    else:
        p, q = view_centre(view), view_centre(target)
    return (q[1] - p[1]) if axis == "Horizontal" else (q[0] - p[0])


def keep_aligned(view):
    """Puts view back in line with the view it is aligned with (only the aligned coordinate). True if moved."""
    a = alignment_of(view)
    if a is None:
        return False
    target, axis, by = a
    if axis == "Along":
        n = _along(view, target)
        if n is None:
            return False
        side_by_side = _runs_with(view, target)
        p, q = (model_centre_on_sheet(view), model_centre_on_sheet(target)) if side_by_side else (view_centre(view), view_centre(target))
        perp = (-n[1], n[0])
        t = (p[0] - q[0]) * perp[0] + (p[1] - q[1]) * perp[1]       # off the line through the parent's origin
        if abs(t) < 1e-7:
            return False
        o = drawcrop.mover(view)
        o.X = float(o.X) - t * perp[0]
        o.Y = float(o.Y) - t * perp[1]
        return True
    try:
        delta = _offset(view, target, axis, by)
    except Exception:
        return False
    if abs(delta) < 1e-7:
        return False
    prop, o = "Y" if axis == "Horizontal" else "X", drawcrop.mover(view)
    setattr(o, prop, float(getattr(o, prop)) + delta)
    return True


def aligned_to(target):
    """The views kept in line with target."""
    out = []
    page = None
    for o in target.InList:
        if o.isDerivedFrom("TechDraw::DrawPage"):
            page = o
    for v in (D.views_of(page) if page is not None else target.Document.Objects):
        if v is not target and hasattr(v, "X"):
            a = alignment_of(v)
            if a is not None and a[0] is target:
                out.append(v)
    return out


def put(view, at):
    """Puts view at at (its X and Y), as near as its alignment lets it. Both values at once: an angled view is put in line with
    its parent after each change, so between the two it would slide away from where it is wanted."""
    before, _AlignObserver.busy = _AlignObserver.busy, True
    try:
        view.X, view.Y = at
    finally:
        _AlignObserver.busy = before
    if _ALIGN_OBS:
        _ALIGN_OBS[0].slotChangedObject(view, "Y")


class _AlignObserver:
    """A view moved (dragged, typed, scripted): it slides along its alignment only, and the views in line with it
    follow. Done just after the change, from the event loop: moving a view from inside TechDraw's own drag (its
    item change) ended FreeCAD on the PC (handcheck-viewalign-b, 11-13)."""
    busy = False
    scheduled = False
    pending = {}            # doc name -> view names moved

    def slotChangedObject(self, obj, prop):
        if prop == "SWParent" and TANGENT_FOLLOWS_PARENT:
            _tangents_later(obj)            # a view just made from another: its parent's tangent edges
            return
        if prop not in ("X", "Y") or _AlignObserver.busy:
            return
        try:
            doc = obj.Document
            if getattr(doc, "Restoring", False) or getattr(doc, "Transacting", False):   # loading, undo / redo
                return
            if obj.TypeId == "TechDraw::DrawProjGroupItem":
                return                          # TechDraw keeps a projection group's views in line itself
            if drawcrop.is_crop(obj):
                moved = {v.Name for v in obj.Views}
            elif not (obj.isDerivedFrom("TechDraw::DrawViewPart") or getattr(obj, "SWAlignedTo", "")) or \
                    drawcrop.mover(obj) is not obj:
                return                          # dimensions, notes...: nothing is aligned with them; a place in a crop
            else:
                moved = {obj.Name}
            _AlignObserver.pending.setdefault(doc.Name, set()).update(moved)
        except Exception:
            return
        try:
            dragging = QtWidgets.QApplication.mouseButtons() != QtCore.Qt.NoButton
        except Exception:
            dragging = False
        if not dragging:
            _flush_alignment()          # typed or scripted: at once, in the same Undo step
            return
        if not _AlignObserver.scheduled:
            _AlignObserver.scheduled = True
            QtCore.QTimer.singleShot(0, _flush_alignment)


def _tangents_later(obj):
    """After the view is finished (its style applied, still in the PM's Undo step): inherit_tangents."""
    try:
        key = (obj.Document.Name, obj.Name)
        if getattr(obj.Document, "Restoring", False) or getattr(obj.Document, "Transacting", False):
            return
    except Exception:
        return

    def run():
        try:
            v = App.getDocument(key[0]).getObject(key[1])
            if v is not None and inherit_tangents(v):
                v.Document.recompute()
        except Exception as _fw_err:
            _fw_log("drawviewcmds.py:inherit tangents", _fw_err)
    QtCore.QTimer.singleShot(0, run)


def _flush_alignment():
    pending, _AlignObserver.pending = _AlignObserver.pending, {}
    _AlignObserver.scheduled = False
    _AlignObserver.busy = True
    try:
        for dname, names in pending.items():
            try:
                doc = App.getDocument(dname)
            except Exception:
                continue
            for name in names:
                obj = doc.getObject(name)
                if obj is None:
                    continue
                try:
                    keep_aligned(obj)
                    todo, seen = [obj], {obj.Name}
                    while todo:                 # the views in line with it follow (and theirs in turn)
                        t = todo.pop()
                        for v in aligned_to(t):
                            if v.Name not in seen:
                                seen.add(v.Name)
                                keep_aligned(v)
                                todo.append(v)
                except Exception as error:
                    App.Console.PrintLog("FreeCAD: view alignment: %s\n" % error)
    finally:
        _AlignObserver.busy = False


_ALIGN_OBS = []


def install_alignment():
    if not _ALIGN_OBS:
        _ALIGN_OBS.append(_AlignObserver())
        App.addDocumentObserver(_ALIGN_OBS[0])


class AlignPick(QtCore.QObject):
    """After an Align command: the next click on another view lines the picked views up with it."""
    current = None

    def __init__(self, page, views, axis, by):
        super().__init__()
        self.page, self.views, self.axis, self.by = page, views, axis, by
        self.clicks = D.SheetClicks(page, self)
        AlignPick.current = self
        _status("Select a view to align with.")

    def sheet_move(self, p):
        pass

    def sheet_click(self, p):
        target = DV.view_at(self.page, p)
        self.clicks.stop()
        AlignPick.current = None
        if target is None or target in self.views:
            _status("")
            return True
        self.page.Document.openTransaction("Align View")
        try:
            for v in self.views:
                align(v, target, self.axis, self.by)
        except BaseException:
            try:
                self.page.Document.abortTransaction()
            except Exception:
                pass
            raise
        self.page.Document.commitTransaction()
        _status("")
        return True


def _status(text):
    try:
        Gui.getMainWindow().statusBar().showMessage(text, 8000 if text else 1)
    except Exception as _fw_err:
        _fw_log("drawviewcmds.py:297", _fw_err)


TANGENT = ("Visible", "With Font", "Removed", "With Hidden Ends")


def tangent_mode(v):
    """The view's Tangent Edges row: Visible with Hide Ends on is With Hidden Ends (drawings-land285)."""
    mode = getattr(v, "SWTangentEdges", "") or ("Visible" if getattr(v, "SmoothVisible", False) else "Removed")
    if mode == "Visible" and getattr(v, "FWTangentHideEnds", False):
        return "With Hidden Ends"
    return mode


# SolidWorks: tangent edge display is part of a view's display style, so a projected, auxiliary or section view
# that uses its parent's style shows its parent's tangent edges: it takes them when it is made, and changing the
# parent's tangent edges changes theirs (and their children's in turn). A view whose style was set on its own keeps
# its own. Off: a new view takes System Options' tangent edges and a parent's change stays on the parent.
TANGENT_FOLLOWS_PARENT = True
_TANGENT_BUSY = []


def uses_parent_style(v):
    return getattr(v, "SWStyleFromParent", "1") == "1"


def style_children(v):
    """The views made from v (projected, auxiliary, section, a projection group's views) that use its style."""
    out = []
    for o in getattr(v, "Document", None).Objects if getattr(v, "Document", None) is not None else []:
        try:
            if o is v or not o.isDerivedFrom("TechDraw::DrawViewPart"):
                continue
        except Exception:
            continue
        if default_parent(o) is v and uses_parent_style(o):
            out.append(o)
    return out


def tangent_followers(v, children=None):
    """v's children that use its style, their children in turn (each once, v left out)."""
    children = children or style_children
    out, seen, todo = [], {id(v)}, [v]
    while todo:
        for c in children(todo.pop(0)):
            if id(c) not in seen:
                seen.add(id(c))
                out.append(c)
                todo.append(c)
    return out


def inherit_tangents(v):
    """A new child view takes its parent's tangent edges (when it uses the parent's style). True when changed."""
    parent = default_parent(v)
    if parent is None or not uses_parent_style(v):
        return False
    mode = tangent_mode(parent)
    if tangent_mode(v) == mode:
        return False
    set_tangent_edges(v, mode)
    return True


def set_tangent_edges(v, mode):
    """SolidWorks' Tangent Edge setting of a view: Visible (solid lines), With Font (the tangent edge line font,
    phantom and thin, as drawn here) or Removed. TANGENT_FOLLOWS_PARENT: the views using its style follow."""
    _set_tangent_edges(v, mode)
    if TANGENT_FOLLOWS_PARENT and not _TANGENT_BUSY:
        _TANGENT_BUSY.append(v)
        try:
            for c in tangent_followers(v):
                if tangent_mode(c) != mode:
                    _set_tangent_edges(c, mode)
        except Exception as _fw_err:
            _fw_log("drawviewcmds.py:tangent followers", _fw_err)
        finally:
            _TANGENT_BUSY.pop()


def _set_tangent_edges(v, mode):
    # SolidWorks' fourth row, Tangent Edges With Hidden Ends: visible tangent edges cut back at their ends (the
    # Hide Ends setting); the other three rows turn Hide Ends off (drawings-land285)
    ends = mode == "With Hidden Ends"
    if ends:
        mode = "Visible"
    try:
        if ends or getattr(v, "FWTangentHideEnds", False):
            _prop(v, "FWTangentHideEnds", "App::PropertyBool", "Tangent Edge Hide Ends")
            v.FWTangentHideEnds = ends
            v.ViewObject.IsoWidth = 0.09 if ends else 0.18      # as drawextras.toggle_tangent_hide_ends draws them
    except Exception as _fw_err:
        _fw_log("drawviewcmds.py:set_tangent_edges", _fw_err)
    _prop(v, "SWTangentEdges", doc="Visible / With Font / Removed")
    v.SWTangentEdges = mode
    v.SmoothVisible = mode == "Visible"          # With Font: TechDraw's own smooth lines give way to ours
    font_tangents(v, mode == "With Font")
    from . import drawnothingleft, tdclose
    tdclose.finish()
    drawnothingleft.redraw(v)


TANGENT_STYLE = 5          # TechDraw line style: dash-dot-dot (SolidWorks' tangent edge font is Phantom)
TANGENT_WEIGHT = 0.18


def _tangent_lines(v):
    """The view's visible tangent (smooth) edges in its own 2D frame (unscaled, centred, Y up): [[points]]."""
    import TechDraw
    shapes = []
    for o in DV.source_shapes(v):
        try:
            if not o.Shape.isNull():
                shapes.append(DV.placed_shape(o))
        except Exception as _fw_err:
            _fw_log("drawviewcmds.py:326", _fw_err)
    if not shapes:
        return []
    import Part
    sh = Part.makeCompound(shapes) if len(shapes) > 1 else shapes[0].copy()
    d, x, y = D.view_frame(v)
    c = sh.BoundBox.Center
    m = App.Matrix(x.x, x.y, x.z, 0, y.x, y.y, y.z, 0, d.x, d.y, d.z, 0, 0, 0, 0, 1)
    sh = sh.copy()
    sh.translate(-c)
    sh = sh.transformGeometry(m)
    try:
        smooth = TechDraw.projectEx(sh, App.Vector(0, 0, 1))[1]
    except Exception as _fw_err:
        _fw_log("drawviewcmds.py:348", _fw_err)
        return []
    out = []
    for e in smooth.Edges:
        try:
            pts = e.discretize(Deflection=0.05) if not e.Curve.TypeId.endswith("Line") else \
                [e.Vertexes[0].Point, e.Vertexes[-1].Point]
        except Exception:
            pts = [e.Vertexes[0].Point, e.Vertexes[-1].Point]
        out.append([App.Vector(p.x, p.y, 0) for p in pts])
    return out


def _doc_font():
    try:
        from . import drawdocprops as DP
        return bool(getattr(DP, "LINE_FONT_TANGENT", False))
    except Exception:
        return False


def tangent_font(v):
    """(TechDraw line style, weight mm) of the With Font tangent lines: Document Properties > Line Font > Tangent
    Edges With Font while drawdocprops.LINE_FONT_TANGENT is on, else phantom 0.18 mm, as before."""
    try:
        from . import drawdocprops as DP
        if getattr(DP, "LINE_FONT_TANGENT", False):
            return DP.tangent_font(v.Document)
    except Exception as _fw_err:
        _fw_log("drawviewcmds.py:tangent font", _fw_err)
    return TANGENT_STYLE, TANGENT_WEIGHT


def font_tangents(v, on=True):
    """Tangent Edges With Font: the view's tangent edges as phantom cosmetic lines (kept in SWTangentCosmetics)."""
    from . import drawannot as DA
    style, weight = tangent_font(v)
    if _doc_font() or "SWTangentFont" in getattr(v, "PropertiesList", ()):
        _prop(v, "SWTangentFont", doc="the Line Font the tangent lines were drawn in (style|weight)")
        v.SWTangentFont = "%d|%g" % (int(style), float(weight))
    _prop(v, "SWTangentCosmetics", "App::PropertyStringList", "the tangent edge lines (With Font)")
    cosmeticsafe.drop_edges(v, list(v.SWTangentCosmetics or []))
    tags = []
    if on and style:                         # Line Font NoLine: no tangent lines
        for pts in _tangent_lines(v):
            for a, b in zip(pts[:-1], pts[1:]):
                if (b - a).Length < 1e-6:
                    continue
                try:
                    tag = DA._styled(v, v.makeCosmeticLine(a, b), style)
                    ce = v.getCosmeticEdge(tag)
                    fmt = ce.Format
                    if isinstance(fmt, dict):
                        fmt = dict(fmt)
                        fmt["weight"] = weight
                        ce.Format = fmt
                        if hasattr(v, "replaceCosmeticEdge"):
                            v.replaceCosmeticEdge(ce)
                    tags.append(tag)
                except Exception as _fw_err:
                    _fw_log("drawviewcmds.py:379", _fw_err)
    v.SWTangentCosmetics = tags
    return tags


def refresh_tangents(v):
    """Update View: the With Font tangent lines made again from the model."""
    if getattr(v, "SWTangentEdges", "") == "With Font":
        font_tangents(v, True)
    if getattr(v, "SWShowHiddenOf", []):
        show_hidden_edges(v, list(v.SWShowHiddenOf))      # Show Hidden Edges follows the model too


def open_model(v):
    """Brings the model's window forward (SolidWorks: Open <part>)."""
    srcs = DV.source_shapes(v)
    if not srcs:
        return None
    show_model_window(srcs[0].Document)
    return srcs[0].Document


def show_model_window(doc):
    """doc's own 3D window in front, made first for a part loaded only for the drawing. True when it is."""
    try:
        App.setActiveDocument(doc.Name)
        # FreeCADGui has no activateDocument: the AttributeError sent every part loaded only for
        # the drawing to the error path, so Open Part did nothing for it
        gd = Gui.getDocument(doc.Name)
        if not gd.mdiViewsOfType("Gui::View3DInventor"):
            # A part loaded only for the drawing has no window. Std_ViewCreate acts on the active
            # window's document (the drawing) and made nothing, so Open Part did nothing; make the
            # part's own window, as asmmenu.open_part does.
            try:
                gd.createView("Gui::View3DInventor")
            except Exception:
                Gui.runCommand("Std_ViewCreate", 0)
        # by its document: a title can name it too ("Bracket Drawing" is not Bracket's window)
        Gui.getMainWindow().setActiveWindow(gd.mdiViewsOfType("Gui::View3DInventor")[0])
        Gui.setActiveDocument(doc.Name)
        return True
    except Exception as _fw_err:
        _fw_log("drawviewcmds.py:416", _fw_err)
        from . import fwtell
        fwtell.tell("Could not open a window for the model.", _fw_err)
    return False


HIDDEN_STYLE = 2           # TechDraw line style: dashed (SolidWorks' hidden line font)


def _frame_shape(v, shapes):
    """Shapes moved into the view's own frame (centred on the view's model, view direction +Z)."""
    import Part
    d, x, y = D.view_frame(v)
    whole = Part.makeCompound(shapes) if len(shapes) > 1 else shapes[0]
    c = DV.placed_centre(v)
    m = App.Matrix(x.x, x.y, x.z, 0, y.x, y.y, y.z, 0, d.x, d.y, d.z, 0, 0, 0, 0, 1)
    out = []
    for sh in shapes:
        s = sh.copy()
        s.translate(-c)
        out.append(s.transformGeometry(m))
    return out


def hidden_lines_of(v, names):
    """The hidden lines of the view's components named (SolidWorks' Show Hidden Edges): the whole view's hidden
    lines that lie on those components, in the view's 2D frame (unscaled, centred, Y up): [[points]]."""
    import Part
    import TechDraw
    comps = DV.components(DV.source_shapes(v))
    if not comps or not names:
        return []
    shapes = [c["shape"] for c in comps if c["shape"] is not None and not c["shape"].isNull()]
    if not shapes:
        return []
    framed = _frame_shape(v, shapes)
    whole = Part.makeCompound(framed)
    try:
        res = TechDraw.projectEx(whole, App.Vector(0, 0, 1))
    except Exception as _fw_err:
        _fw_log("drawviewcmds.py:466", _fw_err)
        return []
    hidden = [e for k in (5, 8) for e in (res[k].Edges if res[k] is not None and not res[k].isNull() else [])]
    mine = []
    for c, sh in zip([c for c in comps if c["shape"] is not None and not c["shape"].isNull()], framed):
        if c["name"] in names or c.get("label") in names:
            try:
                r = TechDraw.projectEx(sh, App.Vector(0, 0, 1))
                mine += [e for k in (0, 3, 5, 8) for e in (r[k].Edges if r[k] is not None and not r[k].isNull() else [])]
            except Exception as _fw_err:
                _fw_log("drawviewcmds.py:463", _fw_err)
    if not mine:
        return []
    foot = Part.makeCompound(mine)
    out = []
    for e in hidden:
        try:
            mid = e.valueAt((e.FirstParameter + e.LastParameter) / 2.0)
            if foot.distToShape(Part.Vertex(mid))[0] > 1e-4:
                continue
            pts = [e.Vertexes[0].Point, e.Vertexes[-1].Point] if e.Curve.TypeId.endswith("Line") else \
                e.discretize(Deflection=0.05)
        except Exception as _fw_err:
            _fw_log("drawviewcmds.py:489", _fw_err)
            continue
        out.append([App.Vector(p.x, p.y, 0) for p in pts])
    return out


def show_hidden_edges(v, names):
    """Drawing View Properties > Show Hidden Edges: the hidden lines of the components named drawn dashed in a
    view that removes hidden lines (cosmetic lines kept in SWHiddenOfCosmetics); [] takes them off."""
    from . import drawannot as DA
    _prop(v, "SWShowHiddenOf", "App::PropertyStringList", "Show Hidden Edges: the components")
    _prop(v, "SWHiddenOfCosmetics", "App::PropertyStringList", "the hidden lines shown (Show Hidden Edges)")
    cosmeticsafe.drop_edges(v, list(v.SWHiddenOfCosmetics or []))
    v.SWShowHiddenOf = list(names)
    tags = []
    seen = set()
    for pts in hidden_lines_of(v, names):
        for a, b in zip(pts[:-1], pts[1:]):
            if (b - a).Length < 1e-6:
                continue
            key = tuple(sorted([(round(a.x, 4), round(a.y, 4)), (round(b.x, 4), round(b.y, 4))]))
            if key in seen:
                continue            # front and back edges of a hidden face line up: one line
            seen.add(key)
            try:
                tags.append(DA._styled(v, v.makeCosmeticLine(a, b), HIDDEN_STYLE) or "")
            except Exception as _fw_err:
                _fw_log("drawviewcmds.py:506", _fw_err)
    v.SWHiddenOfCosmetics = [t for t in tags if t]
    v.Document.recompute()
    return v.SWHiddenOfCosmetics


# SolidWorks' Drawing View Properties > Hide/Show Components (assembly views): every component of the assembly, the
# ticked ones hidden in this view and the views drawn from it (the assembly itself is not changed). Off:
# no tab; components are hidden with the view right-click as before.
VIEW_HIDE_COMPONENTS = True


def hide_show_rows(v):
    """(rows [(name, label)], hidden names) of an assembly view's Hide/Show Components tab; None for a part view."""
    from . import asmdrawing as AD
    asm = AD.assembly_of_view(v)
    if asm is None:
        return None
    try:
        comps = DV.components([asm])
    except Exception as _fw_err:
        _fw_log("drawviewcmds.py:hide show rows", _fw_err)
        comps = []
    rows, seen = [], set()
    for c in comps:
        if c["name"] not in seen:
            seen.add(c["name"])
            rows.append((c["name"], c.get("label") or c["name"]))
    vm = AD.model_of(v)
    hidden = [n for n in (list(getattr(vm, "HiddenComponents", []) or []) if vm is not None else [])]
    for n in hidden:                    # a hidden component the list does not show (no shape now): still listed
        if n not in seen:
            o = asm.Document.getObject(n) if hasattr(asm.Document, "getObject") else None
            rows.append((n, getattr(o, "Label", n)))
            seen.add(n)
    return rows, hidden


def set_hidden_components(v, names):
    """The components named hidden in the assembly view v and the views drawn from it, inside the caller's undo
    step (the view model's parts are made or dropped now, as the right-click Hide Component does). False when
    nothing changes."""
    from . import asmdrawing as AD
    got = hide_show_rows(v)
    if got is None or set(names) == set(got[1]):
        return False
    AD.apply_view(AD._top(v), hidden=list(names))
    doc = v.Document
    doc.recompute()
    try:
        for vm in [o for o in doc.Objects if getattr(o, "FwKind", "") == "FwDrawingViewModel"]:
            if DV.splits(vm):
                DV.sync_parts(doc, vm)
        doc.recompute()
    except Exception as error:
        App.Console.PrintLog("FreeCAD: view model parts: %s\n" % error)
    return True


# SolidWorks' Hide Behind Plane (assembly drawing views): the components behind a plane (a model plane, or the
# view's own plane through the model's centre), moved by Distance and turned by Flip direction, are hidden in the view
# and the views drawn from it; "Partially behind" also hides the ones the plane cuts. Reached from Hide/Show
# Components (Hide Behind Plane...) and the FreeWorks_DrawHideBehindPlane command. Off: neither.
HIDE_BEHIND_PLANE = True
VIEW_PLANE = "View plane"


def _xyz(p):
    return (float(p.x), float(p.y), float(p.z))


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _unit(a):
    n = _dot(a, a) ** 0.5
    return (a[0] / n, a[1] / n, a[2] / n) if n > 1e-12 else None


def plane_choices(v):
    """[(name, (point, normal))] the Hide Behind Plane box offers for view v: the view's own plane (normal toward the
    viewer, through the model's centre), then the assembly's origin and datum planes (global placement)."""
    from . import asmdrawing as AD
    out = []
    try:
        d = _unit(_xyz(D.view_frame(v)[0]))
        c = _xyz(DV.model_centre(v))
        if d is not None:
            out.append((VIEW_PLANE, (c, d)))
    except Exception as _fw_err:
        _fw_log("drawviewcmds.py:view plane", _fw_err)
    asm = AD.assembly_of_view(v)
    doc = getattr(asm, "Document", None)
    for o in (list(getattr(doc, "Objects", []) or []) if doc is not None else []):
        if getattr(o, "TypeId", "") not in ("App::Plane", "PartDesign::Plane", "Part::DatumPlane"):
            continue
        try:
            pl = o.getGlobalPlacement() if hasattr(o, "getGlobalPlacement") else o.Placement
            n = _unit(_xyz(pl.Rotation.multVec(App.Vector(0, 0, 1))))
            if n is not None:
                out.append((o.Label, (_xyz(pl.Base), n)))
        except Exception as _fw_err:
            _fw_log("drawviewcmds.py:plane %s" % getattr(o, "Name", ""), _fw_err)
    return out


def _corners(box):
    return [(x, y, z) for x in (box.XMin, box.XMax) for y in (box.YMin, box.YMax) for z in (box.ZMin, box.ZMax)]


def behind_plane(comps, plane, distance=0.0, flip=False, partly=False, tol=1e-6):
    """The names of the components behind the plane (point, normal): on the side the normal points away from, the
    plane moved by distance along its normal (Flip direction turns both). Fully behind: every corner of the
    component's box is behind; partly: any corner is."""
    (p, n) = plane
    if flip:
        n = (-n[0], -n[1], -n[2])
    q = (p[0] + n[0] * distance, p[1] + n[1] * distance, p[2] + n[2] * distance)
    out = []
    for c in comps:
        sh = c.get("shape")
        try:
            ds = [_dot((x - q[0], y - q[1], z - q[2]), n) for x, y, z in _corners(sh.BoundBox)]
        except Exception as _fw_err:
            _fw_log("drawviewcmds.py:behind", _fw_err)
            continue
        if (min(ds) < -tol) if partly else (max(ds) < tol):
            if c["name"] not in out:
                out.append(c["name"])
    return out


def hide_behind_plane(v, plane, distance=0.0, flip=False, partly=False):
    """Hide Behind Plane on assembly view v: the components behind the plane join the ones already hidden, in one
    undo step. Returns the names newly hidden ([] when none, None for a part view)."""
    from . import asmdrawing as AD
    got = hide_show_rows(v)
    if got is None:
        return None
    asm = AD.assembly_of_view(v)
    comps = DV.components([asm])
    new = [n for n in behind_plane(comps, plane, distance, flip, partly) if n not in got[1]]
    if not new:
        return []
    doc = v.Document
    doc.openTransaction("Hide Behind Plane")
    try:
        set_hidden_components(v, list(got[1]) + new)
    except BaseException:
        try:
            doc.abortTransaction()
        except Exception:
            pass
        raise
    doc.commitTransaction()
    doc.recompute()
    return new


def tick_names(lst, names):
    """Tick the rows of a Hide/Show Components list whose component is named (the others stay as they are)."""
    n = 0
    for i in range(lst.count()):
        it = lst.item(i)
        if it.data(QtCore.Qt.UserRole) in names and it.checkState() != QtCore.Qt.Checked:
            it.setCheckState(QtCore.Qt.Checked)
            n += 1
    return n


class HideBehindPlaneDialog(QtWidgets.QDialog):
    """Hide Behind Plane: Plane, Distance, Flip direction, Fully / Partially behind plane."""

    def __init__(self, view, parent=None, apply=True):
        super().__init__(parent or Gui.getMainWindow())
        self.view = view
        self.apply = apply          # False (from the Hide/Show Components tab): only work out self.names
        self.names = []
        self.setObjectName("SWHideBehindPlane")
        self.setWindowTitle("Hide Behind Plane")
        self.planes = plane_choices(view)
        lay = QtWidgets.QFormLayout(self)
        self.plane = QtWidgets.QComboBox(self)
        self.plane.setObjectName("SWHideBehindPlanePlane")
        self.plane.addItems([n for n, _p in self.planes])
        self.distance = QtWidgets.QDoubleSpinBox(self)
        self.distance.setObjectName("SWHideBehindPlaneDistance")
        self.distance.setRange(-1e6, 1e6)
        self.distance.setDecimals(2)
        self.distance.setSuffix(" mm")
        self.flip = QtWidgets.QCheckBox("Flip direction", self)
        self.flip.setObjectName("SWHideBehindPlaneFlip")
        self.fully = QtWidgets.QRadioButton("Fully behind plane", self)
        self.fully.setObjectName("SWHideBehindPlaneFully")
        self.fully.setChecked(True)
        self.partly = QtWidgets.QRadioButton("Partially behind plane", self)
        self.partly.setObjectName("SWHideBehindPlanePartly")
        lay.addRow("Plane:", self.plane)
        lay.addRow("Distance:", self.distance)
        lay.addRow(self.flip)
        lay.addRow(self.fully)
        lay.addRow(self.partly)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel, self)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addRow(bb)

    def accept(self):
        i = self.plane.currentIndex()
        if 0 <= i < len(self.planes):
            try:
                args = (self.planes[i][1], self.distance.value(), self.flip.isChecked(), self.partly.isChecked())
                if self.apply:
                    self.names = hide_behind_plane(self.view, *args) or []
                else:
                    from . import asmdrawing as AD
                    self.names = behind_plane(DV.components([AD.assembly_of_view(self.view)]), *args)
            except Exception as error:
                App.Console.PrintWarning("FreeCAD: Hide Behind Plane: %s\n" % error)
        super().accept()


# SolidWorks' Drawing View Properties of an assembly view: Configuration information (the in-use or a named
# configuration), Display State and Show in exploded or model break state, as in the Drawing View PM. On: the dialog
# has them for assembly views and OK puts the view (and the views drawn from it) on them. Off: an
# assembly view's dialog has none of them (the PM does).
ASM_VIEW_PROPERTIES = True


def asm_choice(start, named, config, active, state, exploded_on, exploded_name):
    """What OK changes for an assembly view: {config, state, exploded} or None when nothing changed. start is the
    view's (configuration, display state, exploded view name)."""
    want = (config if named and config else active, state or start[1], exploded_name if exploded_on else "")
    if tuple(want) == (start[0] or active, start[1], start[2] or ""):
        return None
    return {"config": want[0], "state": want[1], "exploded": want[2]}


class ViewPropertiesDialog(QtWidgets.QDialog):
    """SolidWorks' Drawing View Properties: view name, model, scale, display style, tangent edges, hide/show."""

    def __init__(self, view, parent=None):
        super().__init__(parent or Gui.getMainWindow())
        self.view = view
        self.setObjectName("SWViewPropertiesDialog")
        self.setWindowTitle("Drawing View Properties")
        lay = QtWidgets.QVBoxLayout(self)
        tabs = QtWidgets.QTabWidget(self)
        lay.addWidget(tabs)
        page = QtWidgets.QWidget()
        tabs.addTab(page, "View Properties")
        g = QtWidgets.QGridLayout(page)
        self.name = QtWidgets.QLineEdit(view.Label, page)
        self.name.setObjectName("SWViewName")
        srcs = DV.source_shapes(view)
        model = QtWidgets.QLabel(", ".join("%s (%s)" % (o.Label, o.Document.Label) for o in srcs) or "-", page)
        model.setObjectName("SWViewModel")
        self.scale = QtWidgets.QLineEdit("%g" % DV.view_scale(view), page)
        self.scale.setObjectName("SWViewScale")
        self.style = QtWidgets.QComboBox(page)
        self.style.setObjectName("SWViewDisplayStyle")
        self.style.addItems(D.DISPLAY_STYLES)
        self.style.setCurrentText(getattr(view, "SWDisplayStyle", "") or "Hidden Lines Removed")
        self.tangent = QtWidgets.QComboBox(page)
        self.tangent.setObjectName("SWViewTangentEdges")
        self.tangent.addItems(TANGENT)
        self.tangent.setCurrentText(tangent_mode(view))      # OK writes it back: keep Hide Ends
        self.lock = QtWidgets.QCheckBox("Lock view position", page)
        self.lock.setObjectName("SWViewLock")
        self.lock.setChecked(bool(view.LockPosition))
        for n, (lab, w) in enumerate((("View name:", self.name), ("Model:", model), ("Scale:", self.scale),
                                      ("Display style:", self.style), ("Tangent edges:", self.tangent))):
            g.addWidget(QtWidgets.QLabel(lab, page), n, 0)
            g.addWidget(w, n, 1)
        g.addWidget(self.lock, 5, 0, 1, 2)
        self.config_group(page, g, 6)
        # Show Hidden Edges: the components (or bodies) whose hidden lines the view shows
        hp = QtWidgets.QWidget()
        tabs.addTab(hp, "Show Hidden Edges")
        hl = QtWidgets.QVBoxLayout(hp)
        hl.addWidget(QtWidgets.QLabel("Show the hidden edges of:", hp))
        self.hidden_list = QtWidgets.QListWidget(hp)
        self.hidden_list.setObjectName("SWViewShowHiddenEdges")
        on = set(getattr(view, "SWShowHiddenOf", []) or [])
        try:
            comps = DV.components(srcs)
        except Exception:
            comps = []
        for c in comps:
            it = QtWidgets.QListWidgetItem(c.get("label") or c["name"])
            it.setData(QtCore.Qt.UserRole, c["name"])
            it.setFlags(it.flags() | QtCore.Qt.ItemIsUserCheckable)
            it.setCheckState(QtCore.Qt.Checked if c["name"] in on else QtCore.Qt.Unchecked)
            self.hidden_list.addItem(it)
        hl.addWidget(self.hidden_list)
        self.hide_list = self.body_list = None
        if VIEW_HIDE_COMPONENTS:
            self.hide_tab(tabs)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel, self)
        bb.setObjectName("SWViewPropertiesButtons")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def hide_tab(self, tabs):
        """Hide/Show Components (assembly views only, as in SolidWorks): ticked = hidden in this view."""
        try:
            got = hide_show_rows(self.view)
        except Exception as _fw_err:
            _fw_log("drawviewcmds.py:hide tab", _fw_err)
            got = None
        if got is None:
            from . import drawviewbodies
            self.body_list = drawviewbodies.add_tab(self, tabs)
            return None
        rows, hidden = got
        cp = QtWidgets.QWidget()
        tabs.addTab(cp, "Hide/Show Components")
        cl = QtWidgets.QVBoxLayout(cp)
        cl.addWidget(QtWidgets.QLabel("Hide these components in this view:", cp))
        self.hide_list = QtWidgets.QListWidget(cp)
        self.hide_list.setObjectName("SWViewHideShowComponents")
        for name, label in rows:
            it = QtWidgets.QListWidgetItem(label)
            it.setData(QtCore.Qt.UserRole, name)
            it.setFlags(it.flags() | QtCore.Qt.ItemIsUserCheckable)
            it.setCheckState(QtCore.Qt.Checked if name in hidden else QtCore.Qt.Unchecked)
            self.hide_list.addItem(it)
        cl.addWidget(self.hide_list)
        if HIDE_BEHIND_PLANE:
            b = QtWidgets.QPushButton("Hide Behind Plane...", cp)
            b.setObjectName("SWViewHideBehindPlane")
            b.clicked.connect(self.hide_behind)
            cl.addWidget(b)
        return self.hide_list

    def hide_behind(self):
        """Hide Behind Plane from the tab: the components it hides get ticked (OK hides them, Cancel does not)."""
        dlg = HideBehindPlaneDialog(self.view, self, apply=False)
        if dlg.exec_() != QtWidgets.QDialog.Accepted:
            return None
        return tick_names(self.hide_list, dlg.names)

    def hidden_ticked(self):
        lst = self.hide_list
        return [lst.item(i).data(QtCore.Qt.UserRole) for i in range(lst.count())
                if lst.item(i).checkState() == QtCore.Qt.Checked]

    def config_group(self, page, g, row):
        """SolidWorks' Configuration information: the model's in-use configuration, or a named one (parts; an
        assembly's is the Drawing View PM's Reference Configuration)."""
        self.cfg_names, self.cfg_doc = [], None
        try:
            from . import drawpartcfg as PC
            doc, cur = PC.view_configuration(self.view)
            names, active = PC.configurations(doc)
        except Exception:
            doc, cur, names, active = None, "", [], None
        if not names:
            if ASM_VIEW_PROPERTIES:
                try:
                    self.asm_group(page, g, row)
                except Exception as _fw_err:
                    _fw_log("drawviewcmds.py:asm view props", _fw_err)
            return
        self.cfg_names, self.cfg_doc = names, doc
        box = QtWidgets.QGroupBox("Configuration information", page)
        box.setObjectName("SWViewConfigInfo")
        bl = QtWidgets.QVBoxLayout(box)
        self.cfg_in_use = QtWidgets.QRadioButton('Use model\'s "in-use" or last saved configuration', box)
        self.cfg_in_use.setObjectName("SWViewConfigInUse")
        self.cfg_named = QtWidgets.QRadioButton("Use named configuration:", box)
        self.cfg_named.setObjectName("SWViewConfigNamed")
        self.cfg_list = QtWidgets.QComboBox(box)
        self.cfg_list.setObjectName("SWViewConfigList")
        self.cfg_list.addItems(names)
        named = bool(cur)
        self.cfg_list.setCurrentText(cur if named else active)
        (self.cfg_named if named else self.cfg_in_use).setChecked(True)
        from . import drawlive as DL
        DL.sets(self.cfg_named, True, self.cfg_list)  # a configuration picked: Use named configuration (never greyed)
        for w in (self.cfg_in_use, self.cfg_named, self.cfg_list):
            bl.addWidget(w)
        g.addWidget(box, row, 0, 1, 2)

    def asm_group(self, page, g, row):
        """ASM_VIEW_PROPERTIES: an assembly view's Configuration information, Display State and Show in exploded
        state."""
        from . import asmdrawing as AD
        from . import drawlive as DL
        asm = AD.assembly_of_view(self.view)
        if asm is None:
            return None
        adoc = asm.Document
        c, s, e, _h = AD.view_state(self.view)
        names, active = AD.configurations(adoc)
        self.asm_doc, self.asm_active, self.asm_start = adoc, active, (c, s, e)
        box = QtWidgets.QGroupBox("Configuration information", page)
        box.setObjectName("SWViewAsmConfigInfo")
        bl = QtWidgets.QVBoxLayout(box)
        self.asm_in_use = QtWidgets.QRadioButton('Use model\'s "in-use" or last saved configuration', box)
        self.asm_in_use.setObjectName("SWViewAsmConfigInUse")
        self.asm_named = QtWidgets.QRadioButton("Use named configuration:", box)
        self.asm_named.setObjectName("SWViewAsmConfigNamed")
        self.asm_cfg = QtWidgets.QComboBox(box)
        self.asm_cfg.setObjectName("SWViewAsmConfigList")
        self.asm_cfg.addItems(names)
        named = bool(c) and c != active
        self.asm_cfg.setCurrentText(c if named else active)
        (self.asm_named if named else self.asm_in_use).setChecked(True)
        DL.sets(self.asm_named, True, self.asm_cfg)
        for w in (self.asm_in_use, self.asm_named, self.asm_cfg):
            bl.addWidget(w)
        bl.addWidget(QtWidgets.QLabel("Display State:", box))
        self.asm_state = QtWidgets.QComboBox(box)
        self.asm_state.setObjectName("SWViewAsmDisplayState")
        snames, _sact = AD.display_states(adoc, c)
        self.asm_state.addItems(snames)
        self.asm_state.setCurrentText(s if s in snames else _sact)
        bl.addWidget(self.asm_state)

        def config_picked(name):            # another configuration shows its own display state (SolidWorks)
            got, act = AD.display_states(adoc, name)
            self.asm_state.blockSignals(True)
            self.asm_state.clear()
            self.asm_state.addItems(got)
            self.asm_state.setCurrentText(act)
            self.asm_state.blockSignals(False)
        self.asm_cfg.currentTextChanged.connect(config_picked)
        self.asm_views = AD.exploded_views(asm)
        self.asm_exploded = self.asm_exploded_view = None
        if self.asm_views:                  # only an assembly with an exploded view has the box (no dead control)
            self.asm_exploded = QtWidgets.QCheckBox(AD.EXPLODED_TEXT, box)
            self.asm_exploded.setObjectName("SWViewAsmExploded")
            self.asm_exploded.setChecked(bool(e))
            bl.addWidget(self.asm_exploded)
            if len(self.asm_views) > 1:
                self.asm_exploded_view = QtWidgets.QComboBox(box)
                self.asm_exploded_view.setObjectName("SWViewAsmExplodedView")
                self.asm_exploded_view.addItems([x.Label for x in self.asm_views])
                self.asm_exploded_view.setCurrentText(
                    next((x.Label for x in self.asm_views if x.Name == e), self.asm_views[0].Label))
                DL.sets(self.asm_exploded, True, self.asm_exploded_view)
                bl.addWidget(self.asm_exploded_view)
        g.addWidget(box, row, 0, 1, 2)
        self.asm_box = box
        return box

    def asm_wanted(self):
        """asm_choice for the dialog as it is now."""
        views = getattr(self, "asm_views", []) or []
        on = self.asm_exploded is not None and self.asm_exploded.isChecked()
        name = ""
        if on:
            label = self.asm_exploded_view.currentText() if self.asm_exploded_view is not None else views[0].Label
            name = next((x.Name for x in views if x.Label == label), views[0].Name)
        elif self.asm_exploded is None:
            name, on = self.asm_start[2], bool(self.asm_start[2])      # no box: kept as it is
        return asm_choice(self.asm_start, self.asm_named.isChecked(), self.asm_cfg.currentText(), self.asm_active,
                          self.asm_state.currentText(), on, name)

    def accept(self):
        v = self.view
        doc = v.Document
        from . import drawviewbodies
        if self.body_list is not None and not drawviewbodies.ticked_off(self.body_list):
            QtWidgets.QMessageBox.information(self, "Drawing View Properties", drawviewbodies.LAST)
            return
        doc.openTransaction("Drawing View Properties")
        try:
            try:
                if getattr(self, "asm_box", None) is not None:
                    change = self.asm_wanted()
                    if change is not None:
                        from . import asmdrawing as AD
                        AD.apply_view(v, **change)
                if self.cfg_names:
                    from . import drawpartcfg as PC
                    want = self.cfg_list.currentText() if self.cfg_named.isChecked() else ""
                    _d, cur = PC.view_configuration(v)
                    if (want or "") != cur:
                        PC.apply_view(v, want)
                if self.name.text().strip():
                    v.Label = self.name.text().strip()
                text = self.scale.text().replace(" ", "")
                if ":" in text:
                    a, b = text.split(":", 1)
                    k = float(a) / float(b)
                else:
                    k = float(text)
                if k > 0 and abs(k - DV.view_scale(v)) > 1e-9:
                    v.ScaleType = "Custom"
                    v.Scale = k
                D.set_display_style(v, self.style.currentText())
                set_tangent_edges(v, self.tangent.currentText())
                v.LockPosition = self.lock.isChecked()
                names = [self.hidden_list.item(i).data(QtCore.Qt.UserRole) for i in range(self.hidden_list.count())
                         if self.hidden_list.item(i).checkState() == QtCore.Qt.Checked]
                if names or getattr(v, "SWShowHiddenOf", []):
                    show_hidden_edges(v, names)
                if VIEW_HIDE_COMPONENTS and getattr(self, "hide_list", None) is not None:
                    set_hidden_components(v, self.hidden_ticked())
                if self.body_list is not None:
                    drawviewbodies.show(v, drawviewbodies.ticked_off(self.body_list), keep=False)
            except Exception as error:
                App.Console.PrintWarning("FreeCAD: View Properties: %s\n" % error)
        except BaseException:
            try:
                doc.abortTransaction()
            except Exception:
                pass
            raise
        doc.commitTransaction()
        doc.recompute()
        super().accept()


# --------------------------------------------------------------------------- commands
ALIGN = {
    "FreeWorks_DrawAlignHorizontalOrigin": ("Align Horizontal to Origin", "Horizontal", "Origin"),
    "FreeWorks_DrawAlignVerticalOrigin": ("Align Vertical to Origin", "Vertical", "Origin"),
    "FreeWorks_DrawAlignHorizontalCenter": ("Align Horizontal by Center", "Horizontal", "Center"),
    "FreeWorks_DrawAlignVerticalCenter": ("Align Vertical by Center", "Vertical", "Center"),
}
COMMANDS = {
    "FreeWorks_DrawLockViewPosition": ("Lock View Position", "TechDraw_View",
                                       "Locks (or unlocks) the picked view in place."),
    "FreeWorks_DrawBreakAlignment": ("Break Alignment", "TechDraw_View", "The picked view no longer follows its parent."),
    "FreeWorks_DrawDefaultAlignment": ("Default Alignment", "TechDraw_View",
                                       "Lines the picked view up with the view it was made from again."),
    "FreeWorks_DrawTangentVisible": ("Tangent Edges Visible", "TechDraw_View", "Shows tangent edges."),
    "FreeWorks_DrawTangentWithFont": ("Tangent Edges With Font", "TechDraw_View", "Shows tangent edges, thin."),
    "FreeWorks_DrawTangentRemoved": ("Tangent Edges Removed", "TechDraw_View", "Hides tangent edges."),
    "FreeWorks_DrawTangentWithHiddenEnds": ("Tangent Edges With Hidden Ends", "TechDraw_View",
                                            "Shows tangent edges with their ends cut back."),
    "FreeWorks_DrawHideView": ("Hide", "TechDraw_View", "Hides the picked view."),
    "FreeWorks_DrawShowHiddenViews": ("Show Hidden Views", "TechDraw_View", "Shows the sheet's hidden views."),
    "FreeWorks_DrawOpenModel": ("Open Model", "TechDraw_View", "Opens the model the picked view shows."),
    "FreeWorks_DrawViewProperties": ("Properties...", "TechDraw_View", "The picked view's properties."),
}
if HIDE_BEHIND_PLANE:
    COMMANDS["FreeWorks_DrawHideBehindPlane"] = ("Hide Behind Plane...", "TechDraw_View",
                                                 "Hides the components behind a plane in the picked assembly view.")
for _n, (_t, _a, _b) in ALIGN.items():
    COMMANDS[_n] = (_t, "TechDraw_View", "Click a view to line the picked view up with.")


class _Command:
    def __init__(self, name):
        self.name = name
        self.text, self.pixmap, self.tip = COMMANDS[name]

    def GetResources(self):
        return {"MenuText": self.text, "ToolTip": self.tip, "Pixmap": D.pixmap(self.pixmap)}

    def IsActive(self):
        page = D.active_page()
        if page is None:
            return False
        if self.name == "FreeWorks_DrawShowHiddenViews":
            return any(not v.ViewObject.Visibility for v in D.views_of(page) if v.ViewObject
                       and getattr(v, "SWPhantomOf", "") == "" and not getattr(v, "SWAlternateOf", ""))
        views = picked_views()
        if not views:
            return False
        if self.name == "FreeWorks_DrawDefaultAlignment":
            return any(default_parent(v) is not None for v in views)
        return True

    def _hide_behind(self, v):
        if hide_show_rows(v) is None:
            _status("Hide Behind Plane: pick an assembly view.")
            return None
        return HideBehindPlaneDialog(v).exec_()

    def Activated(self):
        page = D.active_page()
        views = picked_views()
        n = self.name
        if n == "FreeWorks_DrawShowHiddenViews":
            for v in D.views_of(page):
                if v.ViewObject and not v.ViewObject.Visibility and not getattr(v, "SWAlternateOf", ""):
                    v.ViewObject.Visibility = True
            return
        if not views:
            return
        doc = views[0].Document
        if n in ALIGN:
            _, axis, by = ALIGN[n]
            AlignPick(page, views, axis, by)
            return
        if n == "FreeWorks_DrawOpenModel":
            open_model(views[0])
            return
        if n == "FreeWorks_DrawViewProperties":
            ViewPropertiesDialog(views[0]).exec_()
            return
        if n == "FreeWorks_DrawHideBehindPlane":
            self._hide_behind(views[0])
            return
        doc.openTransaction(self.text)
        try:
            for v in views:
                if n == "FreeWorks_DrawLockViewPosition":
                    v.LockPosition = not v.LockPosition
                elif n == "FreeWorks_DrawBreakAlignment":
                    break_alignment(v)
                elif n == "FreeWorks_DrawDefaultAlignment":
                    default_alignment(v)
                elif n == "FreeWorks_DrawTangentVisible":
                    set_tangent_edges(v, "Visible")
                elif n == "FreeWorks_DrawTangentWithFont":
                    set_tangent_edges(v, "With Font")
                elif n == "FreeWorks_DrawTangentRemoved":
                    set_tangent_edges(v, "Removed")
                elif n == "FreeWorks_DrawTangentWithHiddenEnds":
                    set_tangent_edges(v, "With Hidden Ends")
                elif n == "FreeWorks_DrawHideView":
                    v.ViewObject.Visibility = False
        except BaseException:
            try:
                doc.abortTransaction()
            except Exception:
                pass
            raise
        doc.commitTransaction()
        doc.recompute()


# --------------------------------------------------------------------------- Hide/Show Edges
def hidden_edges(v):
    return list(getattr(v, "SWHiddenEdges", []) or [])


def set_edge_hidden(v, index, hidden=True):
    """Hides (or shows again) model edge index of view v (SolidWorks' Hide/Show Edges)."""
    if "SWHiddenEdges" not in v.PropertiesList:
        v.addProperty("App::PropertyIntegerList", "SWHiddenEdges", "FreeCAD", "Hide/Show Edges: hidden edges")
    keep = [i for i in hidden_edges(v) if i != index]
    if hidden:
        keep.append(index)
    v.SWHiddenEdges = keep
    try:
        from . import drawlineformat          # the edge keeps its Line Format colour, thickness and style
        drawlineformat.apply_edge(v, index)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Hide/Show Edges: %s\n" % error)
    v.touch()


class HideShowEdgesPanel(D._Panel):
    TITLE = "Hide/Show Edges"
    PIXMAP = "TechDraw_View"

    def build(self):
        self.say("Click edges in a view to hide them. Pick a hidden edge in the list and Show to bring it back.")
        box, lay = D._group("Hidden Edges", self.form)
        self.list = QtWidgets.QListWidget(box)
        self.list.setObjectName("SWHiddenEdgesList")
        lay.addWidget(self.list)
        self.show_btn = QtWidgets.QPushButton("Show", box)
        self.show_btn.setObjectName("SWHiddenEdgesShow")
        self.show_btn.clicked.connect(self.show_picked)
        lay.addWidget(self.show_btn)
        self.lay.addWidget(box)
        self.changed = []
        self.fill()

    def fill(self):
        self.list.clear()
        for v in D.views_of(self.page):
            for i in hidden_edges(v):
                it = QtWidgets.QListWidgetItem("Edge%d@%s" % (i + 1, v.Label))
                it.setData(QtCore.Qt.UserRole, (v.Name, i))
                self.list.addItem(it)

    def sheet_click(self, p):
        from . import drawviews as DV, drawannot as DA
        v = DV.any_view_at(self.page, p)
        if v is None:
            self.say("Click an edge inside a drawing view.")
            return True
        hit = DA.edge_at(v, DV.to_geometry(v, p), 2.0 / DV.view_scale(v))
        if hit is None:
            self.say("Click on an edge.")
            return True
        set_edge_hidden(v, hit[0], True)
        self.changed.append((v.Name, hit[0]))
        self.doc.recompute()
        self.fill()
        return True

    def show_picked(self):
        for it in self.list.selectedItems():
            name, i = it.data(QtCore.Qt.UserRole)
            v = self.doc.getObject(name)
            if v is not None:
                set_edge_hidden(v, i, False)
        self.doc.recompute()
        self.fill()

    def reject(self):
        for name, i in self.changed:
            v = self.doc.getObject(name)
            if v is not None:
                set_edge_hidden(v, i, False)
        self.doc.recompute()
        return D._Panel.reject(self) if hasattr(D._Panel, "reject") else True


class _HideShowCommand:
    def GetResources(self):
        return {"MenuText": "Hide/Show Edges", "ToolTip": "Hides the model edges you click in a drawing view, or "
                "shows hidden ones again.", "Pixmap": D.pixmap("TechDraw_View")}

    def IsActive(self):
        page = D.active_page()
        return page is not None and bool(D.views_of(page)) and not D.busy()

    def Activated(self):
        page = D.active_page()
        if page is not None:
            D._show(HideShowEdgesPanel(page))


def register():
    install_alignment()
    if "FreeWorks_DrawHideShowEdges" not in Gui.listCommands():
        Gui.addCommand("FreeWorks_DrawHideShowEdges", _HideShowCommand())
    for name in COMMANDS:
        if name not in Gui.listCommands():
            Gui.addCommand(name, _Command(name))
