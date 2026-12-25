# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Plane PropertyManager (Insert > Reference Geometry > Plane).

Pick up to three references (faces, planes, edges, axes, vertices, points) and
give each a constraint, as in SolidWorks; the plane shows at once and the
message says when it is fully defined. The check keeps it (one Undo), the
cross takes it back. The plane is FreeCAD's datum plane (PartDesign::Plane)
in the active body, attached to the references:

    Offset distance from a plane or face  -> on the face, moved along its normal
                                             (Flip offset; Number of planes)
    At an angle to a plane, through an edge or axis
                                          -> on the face, turned about the edge
    Perpendicular to a plane, through an edge (an angle of 90)
    Parallel to a plane, through a point  -> on the face, moved to the point
    Mid Plane between two parallel planes -> on the first, half way to the second
    Through three points                  -> FreeCAD's three-point plane
    Through an edge or axis and a point   -> the same
    Normal to a curve (at a point on it)  -> FreeCAD's normal-to-edge plane
    Tangent to a cylinder, at a point     -> FreeCAD's tangent plane
    Mid Plane of two planes at an angle   -> the bisector, through the line they meet on
    Through an edge, parallel or perpendicular to another edge, through two edges in one plane,
    or through a point parallel to two edges  -> on the first edge (normal-to-edge), turned as made
    Parallel to Screen, through a point   -> at the point, facing the view as it was picked, with
                                             an optional offset distance
    Tangent to two round faces, or tangent to one through an edge along it; perpendicular to two
    planes, or perpendicular to one and parallel to an edge, through a point; and the other sets that
    fix a plane together                  -> worked out (_solved)
    Flip normal (first reference)         -> the plane turned over

Each plane keeps all its references and values, and follows them at every rebuild (settle, datumkeep.py).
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

import copy
import math

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets

from . import datumkeep


def _mark(box, active, need=False):
    try:
        from . import pmboxes
        pmboxes.mark(box, active, need=need)
    except Exception:
        box.setStyleSheet("QListWidget { background: %s; }" % ("#cfe3ff" if active else "white"))


def _error_css():
    try:
        from .propertymanager import error_css
        return error_css()
    except Exception:
        return "color: #c00000;"

PARAMS = "User parameter:BaseApp/Preferences/Mod/FreeWorks/RefPlane"
TITLE = "Plane"
Z = App.Vector(0, 0, 1)
OVER = App.Placement(App.Vector(), App.Rotation(App.Vector(1, 0, 0), 180))      # Flip normal: turned over

# constraint -> (label, FreeCAD constraint icon)
CONSTRAINTS = {
    "Coincident": ("Coincident", "Constraint_PointOnPoint"),
    "Parallel": ("Parallel", "Constraint_Parallel"),
    "Perpendicular": ("Perpendicular", "Constraint_Perpendicular"),
    "Tangent": ("Tangent", "Constraint_Tangent"),
    "Distance": ("Offset distance", "Constraint_Length"),
    "Angle": ("Angle", "Constraint_InternalAngle"),
    "MidPlane": ("Mid Plane", "Constraint_Symmetric"),
    "Project": ("Project", "Constraint_PointOnObject"),
    "ParallelScreen": ("Parallel to Screen", "Constraint_Parallel"),
}
# the constraints SolidWorks offers for each kind of reference
OFFERED = {
    "plane": ("Coincident", "Parallel", "Perpendicular", "Distance", "Angle", "MidPlane"),
    "line": ("Coincident", "Perpendicular", "Parallel"),
    "curve": ("Perpendicular", "Coincident"),
    "point": ("Coincident", "Project", "ParallelScreen"),
    "cylinder": ("Tangent",),
}


# SolidWorks' opening Message, also shown while one edge alone is picked (installed SW 2024 read, no period)
START_MESSAGE = "Select references and constraints"


class PlaneError(Exception):
    pass


def _params():
    return App.ParamGet(PARAMS)


# --------------------------------------------------------------------------- references
def shape_of(obj, sub):
    """The reference's shape in its body's coordinates (where the datum plane is attached)."""
    import Part
    if "." in sub:
        return Part.getShape(obj, sub, needSubElement=True)
    if sub:
        return obj.Shape.getElement(sub)
    return Part.getShape(obj)


def counted_in(obj, sub):
    """(shape, element, prefix) of a pick: the shape its element is counted in, read once (a component, App::Link, makes
    a new one on each .Shape, and isSame never matches across two), and what goes before the name of another
    element of that shape: "" or, for a pick through a component, "Pad."."""
    import Part
    if "." not in sub:
        return obj.Shape, sub, ""
    path, leaf = sub.rsplit(".", 1)
    return Part.getShape(obj, path + "."), leaf, path + "."


def kind_of(obj, sub):
    """'plane', 'line', 'curve', 'point', 'cylinder' or None."""
    try:
        s = shape_of(obj, sub)
    except Exception:
        return None
    if s is None or s.isNull():
        return None
    if s.ShapeType == "Face":
        name = type(s.Surface).__name__
        if name == "Plane":
            return "plane"
        if name in ("Cylinder", "Cone"):
            return "cylinder"
        # SolidWorks takes a plane tangent to any curved face (sphere, torus, spline) at a point
        return "cylinder" if name in ("Sphere", "Toroid", "BSplineSurface", "BezierSurface",
                                      "SurfaceOfRevolution", "SurfaceOfExtrusion", "OffsetSurface") else None
    if s.ShapeType == "Edge":
        return "line" if type(s.Curve).__name__ in ("Line", "LineSegment") else "curve"
    if s.ShapeType == "Vertex":
        return "point"
    return None


def _plane_of(obj, sub):
    f = shape_of(obj, sub).Faces[0]
    return App.Vector(f.Surface.Position), App.Vector(f.normalAt(0, 0)).normalize()


def _line_of(obj, sub):
    e = shape_of(obj, sub).Edges[0]
    if len(e.Vertexes) >= 2:
        p = e.Vertexes[0].Point
        d = e.Vertexes[-1].Point - p
    else:
        p, d = e.Curve.Location, e.Curve.Direction
    return App.Vector(p), App.Vector(d).normalize()


def resolve(obj, sub, home=None):
    """A pick made through a container (Body > Pad.Face3) as (Pad, 'Face3'). home: where the datum goes. In an
    assembly the pick stays on the component it was made through, (Component, 'Pad.Face3'): the Pad inside knows
    nothing of the component's place, and is in another file as a rule, which FreeCAD attaches nothing to."""
    if home is not None and not home.isDerivedFrom("PartDesign::Body"):
        return _on_member(getattr(home, "asm", home), obj, sub or "")
    if sub and "." in sub:
        prefix, leaf = sub.rsplit(".", 1)
        try:
            inner = obj.getSubObject(prefix + ".", retType=1)
        except Exception:
            inner = None
        if inner is not None:
            return inner, leaf
    return obj, sub


def resolve_placed(obj, sub):
    """resolve() for a pick with its whole path (selection mode 0). A face of an assembly's component comes back as
    (component, 'Face3'): the feature in the part's own file knows nothing of where the part sits."""
    from . import asmcore, asmmenu
    if sub and obj.isDerivedFrom("Assembly::AssemblyObject"):
        found = asmcore.reference(obj, obj, sub)
        if found is not None and found[1]:
            return found
    if asmmenu.is_component(obj) or asmcore._kid_parent(obj) is not None:      # or a part in a flexible subassembly
        return obj, sub
    return resolve(obj, sub)


def _on_member(home, obj, sub):
    """A pick as (object standing in home, path to the element in it)."""
    picked = obj, sub
    path = [name for name in sub.split(".") if not name.startswith(";")]     # FreeCAD's own long name of the element
    for i in range(1, len(path)):
        if obj != home and obj.getSubObject(".".join(path[:i]) + ".", retType=1) == home:
            obj, path = home, path[i:]
    if obj == home:
        while len(path) > 1 and (obj == home or obj.isDerivedFrom("App::DocumentObjectGroup")):
            member = home.Document.getObject(path[0])
            if member is None:
                return resolve(*picked)
            obj = member
            del path[0]
    else:
        top, names, owner = obj, [], obj.getParentGeoFeatureGroup()
        while owner is not None and owner != home:
            names.insert(0, top.Name)
            top, owner = owner, owner.getParentGeoFeatureGroup()
        if owner is None:
            return resolve(*picked)
        obj, path = top, names + path
    if obj.isDerivedFrom("App::Origin") and path[0]:
        return home.Document.getObject(path[0]) or obj, ""
    return obj, ".".join(path)


def listen(page):
    """Hands the picks to an open page. In an assembly as they are made, through the components: FreeCAD otherwise
    names the feature in the component's own file."""
    if page.body is not None and not page.body.isDerivedFrom("PartDesign::Body"):
        Gui.Selection.addObserver(page, 0)
    else:
        Gui.Selection.addObserver(page)


def name_of(obj, sub):
    """What a pick is called: Face3@Pad, Front Plane@Component001."""
    if "." not in sub:
        return "%s@%s" % (sub, obj.Label) if sub else obj.Label
    path, leaf = sub.rsplit(".", 1)
    if leaf:
        return "%s@%s" % (leaf, obj.Label)
    inner = obj.getSubObject(sub, retType=1)
    return "%s@%s" % (inner.Label if inner is not None else path.split(".")[-1], obj.Label)


def _frame_of(obj):
    """The global placement of the coordinates obj's shape is given in (its body or part, else the document; a file read
    as moved link groups: with theirs)."""
    try:
        from . import solidbody
        groups = solidbody.groups_of(obj)
        owner = (groups[0] if groups else obj).getParentGeoFeatureGroup()
        frame = owner.getGlobalPlacement() if owner is not None else App.Placement()
        for group in groups:
            frame = frame.multiply(group.Placement)
        return frame
    except Exception:
        return App.Placement()


# a whole datum or origin plane, axis or point as an element of its copy
WHOLE = {"plane": "Face1", "line": "Edge1", "point": "Vertex1"}
ROUND = "%s cannot be used here: it depends on the body you are editing, and the two would depend on each other. Pick " \
        "something else."


def _way_to(obj, body, groups=()):
    """(object, [way]): what a hidden copy of obj in body reads, so that every placement on the way counts."""
    path = "".join(o.Name + "." for o in list(groups[1:]) + [obj])
    owner = (groups[0] if groups else obj).getParentGeoFeatureGroup()
    holders = []
    up = body.getParentGeoFeatureGroup() if body is not None else None
    while up is not None:
        holders.append(up)
        up = up.getParentGeoFeatureGroup()
    if owner is None or owner in holders:
        # beside the body, in a part that holds it (or the document); through the link groups that move it
        return (groups[0], [path]) if groups else (obj, [""])
    path = groups[0].Name + "." + path if groups else path      # in another body: through it and its part
    up = owner.getParentGeoFeatureGroup()
    while up is not None and up not in holders:
        owner, path, up = up, owner.Name + "." + path, up.getParentGeoFeatureGroup()
    return owner, [path]


def made_from(obj, body, feature=None):
    """Whether what a hidden copy of obj in body would read is itself made from body: the copy would close a circle ("The
    graph must be a DAG"), and FreeCAD leaves what is on it to be rebuilt for good. In a part that is moved the copy
    reads that whole part, so any other body in it counts too."""
    from . import solidbody
    seen, left = set(), [_way_to(obj, body, solidbody.groups_of(obj))[0]]
    while left:
        o = left.pop()
        if o is body or o is feature:
            return True
        if o not in seen:
            seen.add(o)
            left.extend(o.OutList)
    return False


def refuse(obj):
    """Says on the page why a pick is not taken: see made_from."""
    try:
        from . import pmmessage
        owner = obj.getParentGeoFeatureGroup()
        pmmessage.notice(Gui.getMainWindow(), ROUND % (owner or obj).Label, 9000)
    except Exception as _fw_err:
        _fw_log("refplane.py:refuse", _fw_err)


def reads(copy):
    """Whether a hidden copy still reads what it was made of. FreeCAD forgets the way to a feature that was deleted, also
    when an Undo brings the feature back: the copy is one of the whole body then."""
    name = copy.FwDatumRef
    return copy.Document.getObject(name) is not None and any(
        name in (o.Name, *sub.split(".")) for o, subs in copy.Support or [] for sub in subs or [""])


def _from_here(copy, obj):
    """Where obj stands, seen from the body the hidden copy is in."""
    body, there = copy.getParentGeoFeatureGroup(), obj.getGlobalPlacement()
    return body.getGlobalPlacement().inverse().multiply(there) if body is not None else there


def off_its_way(copy):
    """Whether a body on the way to what a hidden copy reads was put into a part, or taken out of one, since the copy was
    made: it stands where it stood without that part. Only copies with FwStands (older ones keep their place)."""
    from . import solidbody
    obj = copy.Document.getObject(copy.FwDatumRef) if hasattr(copy, "FwStands") else None
    if obj is None:
        return False
    owner, path = _way_to(obj, copy.getParentGeoFeatureGroup(), solidbody.groups_of(obj))
    return [(o, [s for s in subs if s]) for o, subs in copy.Support or []] != [(owner, [s for s in path if s])]


def mend(doc, back=True):
    """The copies whose way to what they read is another one now take that; back: also those whose object is there again,
    after an Undo (before a rebuild it can be a new object with the old name)."""
    from . import solidbody
    for copy in doc.findObjects("PartDesign::SubShapeBinder"):
        if not getattr(copy, "FwDatumRef", ""):
            continue
        lost, body = not reads(copy), copy.getParentGeoFeatureGroup()
        obj = doc.getObject(copy.FwDatumRef) if (back if lost else off_its_way(copy)) else None
        if obj is not None and (lost or body is None or not made_from(obj, body)):
            copy.Support = [_way_to(obj, body, solidbody.groups_of(obj))]
        if not lost and hasattr(copy, "FwStands"):
            # FreeCAD makes it again when the other body moves, not when a part that holds only this body does
            now = _from_here(copy, doc.getObject(copy.FwDatumRef))
            if not copy.FwStands.isSame(now, 1e-9):
                copy.FwStands = now


def datum_ref(obj, sub, body, page=None, always=False):
    """A pick for a datum (plane, axis, point, coordinate system) going in body, as a reference the
    datum can be attached to. SolidWorks takes any edge, face, vertex or sketch centerline of the part;
    FreeCAD's attachment reads a reference in its own body's or part's coordinates, so a pick in
    another moved body (or a closed sketch's centerline, drawn by sketchcenterlines outside the body)
    came out off by that body's placement. Such a pick becomes the same element of a hidden
    SubShapeBinder of it in body (one per object, reused), which follows the object's changes. Without a body the
    datum goes in the document, and the binder with it. page: the open PropertyManager, whose undo step it joins.
    always: also while both bodies stand alike (one can be moved later), and for a body as a whole.
    (None, ""), with a message on the page, for a pick made from body itself: see made_from."""
    try:
        if obj is None or body is not None and not body.isDerivedFrom("PartDesign::Body"):
            return obj, sub
        kind = kind_of(obj, sub) if not sub else None
        if not sub and kind not in WHOLE and not always:
            return obj, sub
        if obj is body and getattr(body, "Tip", None) is not None and not sub.startswith("Origin"):
            # a face of the body itself: the datum sits in that body, so the body as its reference made a
            # cycle ("The graph must be a DAG", the body left touched); FreeCAD takes the tip feature's face
            return body.Tip, sub
        try:
            from . import sketchcenterlines as sc
            centerlines = sc.is_companion(obj)
        except Exception:
            centerlines = False
        from . import otherbody, solidbody
        groups = solidbody.groups_of(obj)
        if not centerlines:
            owner = obj.getParentGeoFeatureGroup()
            if owner is body and not groups or not always and _frame_of(obj).isSame(
                    body.getGlobalPlacement() if body is not None else App.Placement(), 1e-9):
                return obj, sub         # the same coordinates: FreeCAD attaches to it as it is
        elif body is None:
            return obj, sub
        whole, sub = sub, sub or WHOLE.get(kind, "")
        for o in body.Group if body is not None else obj.Document.RootObjects:
            if o.TypeId == "PartDesign::SubShapeBinder" and getattr(o, "FwDatumRef", "") and (
                    o.FwDatumRef == obj.Name or otherbody.source(o) is obj):
                # Do not change an existing binder that another feature may
                # already reference by its old, reordered edge numbers.
                if centerlines and getattr(o, "MakeFace", False):
                    continue
                return o, sub
        if body is not None and not centerlines and made_from(obj, body):
            if _frame_of(obj).isSame(body.getGlobalPlacement(), 1e-9):
                return obj, whole       # both stand alike: right as it is
            refuse(obj)
            return None, ""
        if page is not None:
            page.begin()
        binder = body.newObject("PartDesign::SubShapeBinder", "Reference") if body is not None else \
            obj.Document.addObject("PartDesign::SubShapeBinder", "Reference")
        if centerlines and hasattr(binder, "MakeFace"):
            # Making wires from touching construction lines can swap Edge1
            # and Edge2 and merge coincident endpoints. Retain the original
            # compound so a pick still refers to the same line and vertex.
            binder.MakeFace = False
        binder.Support = [_way_to(obj, body, groups)]
        binder.addProperty("App::PropertyString", "FwDatumRef", "FreeWorks", "The object this datum reference copies")
        binder.setEditorMode("FwDatumRef", 2)
        binder.FwDatumRef = obj.Name
        if not centerlines:
            binder.addProperty("App::PropertyPlacement", "FwStands", "FreeWorks", "Where the object stands, seen from here")
            binder.setEditorMode("FwStands", 2)
            binder.FwStands = _from_here(binder, obj)
        sketch = getattr(obj, "Sketch", None) if centerlines else None
        binder.Label = "%s centerlines" % sketch.Label if sketch is not None else "Reference (%s)" % obj.Label
        binder.recompute()
        try:
            binder.ViewObject.Visibility = False
            if (centerlines or always) and hasattr(binder.ViewObject, "ShowInTree"):
                binder.ViewObject.ShowInTree = False
        except Exception as _fw_err:
            _fw_log("refplane.py:datum_ref-hide", _fw_err)
        if binder.Shape.isNull() if kind is None else kind_of(binder, sub) is None:
            _remove(binder)                 # no copy of this one: attached to it as it is
            return obj, whole
        return binder, sub
    except Exception as _fw_err:
        _fw_log("refplane.py:datum_ref", _fw_err)
        return obj, sub


def _remove(obj):
    owner = obj.getParentGeoFeatureGroup()
    if owner is not None:
        owner.removeObject(obj)
    obj.Document.removeObject(obj.Name)


def tidy(doc, body):
    """The hidden copies of picks (datum_ref) that nothing uses any more go."""
    from . import refnest
    if refnest.busy():
        return          # the feature's page underneath may hold one it has not used yet
    for obj in list(body.Group if body is not None and hasattr(body, "Group") else doc.RootObjects):
        if obj.TypeId == "PartDesign::SubShapeBinder" and getattr(obj, "FwDatumRef", "") and \
                not [user for user in obj.InList if user != obj.getParentGeoFeatureGroup()]:
            _remove(obj)


def _point_of(obj, sub):
    return App.Vector(shape_of(obj, sub).Vertexes[0].Point)


class Ref:
    """One reference box: the pick, what it is, its constraint and its value."""

    def __init__(self, obj, sub):
        self.obj, self.sub = obj, sub
        self.kind = kind_of(obj, sub)
        self.constraint = None
        self.value = 0.0
        self.flip = False
        self.count = 1
        self.flip_normal = False
        self.on_curve = False       # Normal to curve through a point: Set origin on curve
        self.along_normal = False   # Tangent to a curved face at a sketch point: Project along sketch normal
        self.screen = None          # Parallel to Screen: the view's rotation (a quaternion) when picked, as the
                                    # coordinates the reference is given in see it

    def take(self, other):
        """The constraint and values of another reference."""
        for name in ("constraint", "value", "flip", "count", "flip_normal", "on_curve", "along_normal", "screen"):
            setattr(self, name, getattr(other, name))

    def support(self):
        return (self.obj, self.sub)

    def name(self):
        return name_of(self.obj, self.sub)


def _point_on_line(refs):
    try:
        import Part
        line = next(r for r in refs if r.kind == "line")
        point = next(r for r in refs if r.kind == "point")
        return shape_of(*line.support()).distToShape(Part.Vertex(_point_of(*point.support())))[0] < 1e-6
    except Exception:
        return False


def _leaning(refs):
    """True when the edge or axis goes through the plane at a slant."""
    try:
        _p, d = _line_of(*next(r for r in refs if r.kind == "line").support())
        _o, n = _plane_of(*next(r for r in refs if r.kind == "plane").support())
        return 1e-7 < abs(d.dot(n)) < 1.0 - 1e-9
    except Exception:
        return False


def _line_in_plane(refs):
    """True when the edge or axis lies in the plane or face (an edge and the face it bounds)."""
    try:
        line = next(r for r in refs if r.kind == "line")
        flat = next(r for r in refs if r.kind == "plane")
        p, d = _line_of(*line.support())
        o, n = _plane_of(*flat.support())
        return abs(d.dot(n)) < 1e-7 and abs((p - o).dot(n)) < 1e-6
    except Exception:
        return False


def defaults(refs, distance=10.0, angle=45.0):
    """SolidWorks' first guess at the constraints, made again after each pick."""
    kinds = sorted(r.kind for r in refs)
    guess = {
        ("plane",): {"plane": "Distance"},
        ("line", "plane"): {"plane": "Angle", "line": "Coincident"},
        ("plane", "plane"): {"plane": "MidPlane"},
        ("plane", "point"): {"plane": "Parallel", "point": "Coincident"},
        ("line", "point"): {"line": "Coincident", "point": "Coincident"},
        ("curve",): {"curve": "Perpendicular"},
        ("curve", "point"): {"curve": "Perpendicular", "point": "Coincident"},
        ("cylinder", "point"): {"cylinder": "Tangent", "point": "Coincident"},
        ("cylinder", "plane"): {"cylinder": "Tangent", "plane": "Perpendicular"},
        ("plane", "point", "point"): {"plane": "Perpendicular", "point": "Coincident"},
        ("plane", "plane", "point"): {"plane": "Perpendicular", "point": "Coincident"},
        ("line", "plane", "point"): {"line": "Parallel", "plane": "Perpendicular", "point": "Coincident"},
        ("line", "point", "point"): {"line": "Parallel", "point": "Coincident"},
    }.get(tuple(kinds), {})
    if kinds and set(kinds) == {"point"}:
        guess = {"point": "Coincident"}
    if tuple(kinds) == ("line", "point") and _point_on_line(refs):
        guess = {"line": "Perpendicular", "point": "Coincident"}     # a line and its own point: normal to it
    if tuple(kinds) == ("line", "plane") and (_line_in_plane(refs) or _leaning(refs)):
        guess = {"line": "Coincident", "plane": "Perpendicular"}     # an edge and its own face: square to the face
    for r in refs:
        if r.kind in guess:
            r.constraint = guess[r.kind]
        elif r.constraint not in OFFERED.get(r.kind, ()):
            r.constraint = OFFERED[r.kind][0] if OFFERED.get(r.kind) else None
        if r.constraint == "Distance" and r.value <= 0:
            r.value = distance
        if r.constraint == "Angle" and (r.value <= 0 or r.value > 360):
            r.value = angle
    lines = [r for r in refs if r.kind == "line"]
    if tuple(kinds) == ("line", "line"):
        # two edges: through both when they lie in one plane, else through the first, parallel to the other
        try:
            (pa, da), (pb, db) = _line_of(*lines[0].support()), _line_of(*lines[1].support())
            cross = da.cross(db)
            flat = cross.Length < 1e-9 or abs((pb - pa).dot(cross.normalize())) < 1e-6
        except Exception:
            flat = True
        lines[0].constraint = "Coincident"
        lines[1].constraint = "Coincident" if flat else "Parallel"
    elif tuple(kinds) == ("line", "line", "point"):
        for r in lines:
            r.constraint = "Parallel"
        next(r for r in refs if r.kind == "point").constraint = "Coincident"


# --------------------------------------------------------------------------- what to attach
class Recipe:
    """How to attach each plane: support, FreeCAD map mode and a way to get its offset."""

    def __init__(self, support, mode, offsets=None, make_offset=None):
        self.support, self.mode = support, mode
        self.offsets = offsets or [App.Placement()]     # one plane per offset
        self.make_offset = make_offset                  # f(base placement) -> [offsets], when it needs the frame


def recipe(refs):
    """_recipe, with the first reference's Flip normal (the plane turned over, as SolidWorks does)."""
    rec = _recipe(refs)
    picked = [r for r in refs if r.kind]
    rec.flip_normal = bool(picked and picked[0].flip_normal)
    return rec


def _screen_rotation(obj):
    """The view's rotation in the coordinates obj's shape is given in (its body's)."""
    try:
        view = Gui.ActiveDocument.ActiveView.getCameraOrientation()
        return tuple(_frame_of(obj).Rotation.inverted().multiply(view).Q)
    except Exception:
        return (0.0, 0.0, 0.0, 1.0)


def _recipe(refs):
    """The attachment for these references and constraints, else PlaneError with what is missing."""
    picked = [r for r in refs if r.kind]
    if not picked:
        raise PlaneError(START_MESSAGE)
    # a point's Project falls on the other references the way Coincident does here
    combo = sorted((r.kind, "Coincident" if r.constraint == "Project" else r.constraint) for r in picked)
    if combo == [("point", "ParallelScreen")]:
        point = picked[0]
        if point.screen is None:
            point.screen = _screen_rotation(point.obj)
        rot = App.Rotation(*point.screen)
        # FreeCAD's Translate mode keeps the global axes, so the plane is set at the point, facing
        # the view; the plane keeps its point and follows it after each rebuild (follow)
        at = _point_of(*point.support()) + rot.multVec(Z) * (-point.value if point.flip else point.value)
        return Recipe([point.support()], "Deactivated", [App.Placement(at, rot)])

    if combo == [("plane", "Distance")]:
        r = picked[0]
        sign = -1.0 if r.flip else 1.0
        return Recipe([r.support()], "FlatFace",
                      [App.Placement(App.Vector(0, 0, sign * r.value * k), App.Rotation()) for k in range(1, r.count + 1)])
    if combo == [("plane", "Coincident")]:
        return Recipe([picked[0].support()], "FlatFace")
    if combo in ([("line", "Coincident"), ("plane", "Angle")], [("line", "Coincident"), ("plane", "Perpendicular")]):
        plane = next(r for r in picked if r.kind == "plane")
        line = next(r for r in picked if r.kind == "line")
        step = 90.0 if plane.constraint == "Perpendicular" else plane.value
        sign = -1.0 if plane.flip else 1.0
        count = plane.count if plane.constraint == "Angle" else 1
        p, d = _line_of(line.obj, line.sub)
        if _leaning(picked):
            return _solved(picked)

        def turned(base):
            n = base.Rotation.multVec(Z)
            if abs(n.dot(d)) > 1e-6:
                raise PlaneError("The edge or axis must lie along the plane.")
            # the plane moved to hold the line, then turned about it
            shift = n * (p - base.Base).dot(n)
            held = App.Placement(base.Base + shift, base.Rotation)
            out = []
            for k in range(1, count + 1):
                turn = App.Rotation(d, sign * step * k)
                about = App.Placement(p, App.Rotation()) .multiply(App.Placement(App.Vector(), turn)) \
                    .multiply(App.Placement(-p, App.Rotation()))
                out.append(base.inverse().multiply(about.multiply(held)))
            return out
        return Recipe([plane.support()], "FlatFace", make_offset=turned)
    if combo == [("plane", "Parallel"), ("point", "Coincident")]:
        plane = next(r for r in picked if r.kind == "plane")
        point = _point_of(*next(r for r in picked if r.kind == "point").support())

        def moved(base):
            n = base.Rotation.multVec(Z)
            return [App.Placement(App.Vector(0, 0, (point - base.Base).dot(n)), App.Rotation())]
        return Recipe([plane.support()], "FlatFace", make_offset=moved)
    if combo == [("plane", "MidPlane"), ("plane", "MidPlane")]:
        a, b = picked[0], picked[1]
        pb, nb = _plane_of(b.obj, b.sub)

        def middle(base):
            n = base.Rotation.multVec(Z)
            if abs(abs(n.dot(nb)) - 1.0) > 1e-6:
                # two planes at an angle: SolidWorks' Mid Plane is the bisector, through the line
                # where they meet, half way round from the first to the second
                d = n.cross(nb)
                d.normalize()
                angle = math.degrees(math.acos(max(-1.0, min(1.0, n.dot(nb)))))
                # a point on both planes: the first plane's origin moved onto the second along the
                # first plane, at right angles to the meeting line
                along = d.cross(n)
                t = (pb - base.Base).dot(nb) / along.dot(nb)
                p = base.Base + along * t
                turn = App.Placement(p, App.Rotation()).multiply(App.Placement(App.Vector(), App.Rotation(d, angle / 2.0))) \
                    .multiply(App.Placement(-p, App.Rotation()))
                return [base.inverse().multiply(turn.multiply(base))]
            return [App.Placement(App.Vector(0, 0, (pb - base.Base).dot(n) / 2.0), App.Rotation())]
        return Recipe([a.support()], "FlatFace", make_offset=middle)
    if combo == [("point", "Coincident")] * 3:
        return Recipe([r.support() for r in picked], "ThreePointsPlane")
    if combo == [("line", "Coincident"), ("point", "Coincident")]:
        line = next(r for r in picked if r.kind == "line")
        point = next(r for r in picked if r.kind == "point")
        return Recipe([line.support(), point.support()], "ThreePointsPlane")
    if combo in ([("curve", "Perpendicular")], [("line", "Perpendicular")]):
        return Recipe([picked[0].support()], "NormalToEdge")
    if combo in ([("curve", "Perpendicular"), ("point", "Coincident")], [("line", "Perpendicular"), ("point", "Coincident")]):
        curve = next(r for r in picked if r.kind in ("curve", "line"))
        point = next(r for r in picked if r.kind == "point")
        rec = Recipe([curve.support(), point.support()], "NormalToEdge")
        if not curve.on_curve:
            # SolidWorks keeps the plane's origin at the point unless Set origin on curve is on;
            # FreeCAD puts it on the curve, so it is slid across the plane to the point
            at = _point_of(point.obj, point.sub)

            def to_point(base, at=at):
                if at is None:
                    return [App.Placement()]
                local = base.Rotation.inverted().multVec(at - base.Base)
                return [App.Placement(App.Vector(local.x, local.y, 0), App.Rotation())]
            rec.make_offset = to_point
        return rec
    if combo == [("line", "Coincident"), ("plane", "Parallel")]:
        # through the edge, parallel to the plane (the edge must run along the plane)
        plane = next(r for r in picked if r.kind == "plane")
        p, d = _line_of(*next(r for r in picked if r.kind == "line").support())

        def through_line(base):
            n = base.Rotation.multVec(Z)
            if abs(n.dot(d)) > 1e-6:
                raise PlaneError("The edge or axis must run parallel to the plane.")
            return [App.Placement(App.Vector(0, 0, (p - base.Base).dot(n)), App.Rotation())]
        return Recipe([plane.support()], "FlatFace", make_offset=through_line)
    if combo == [("plane", "Perpendicular"), ("point", "Coincident"), ("point", "Coincident")]:
        # through two points, at right angles to the plane
        plane = next(r for r in picked if r.kind == "plane")
        a, b = [_point_of(*r.support()) for r in picked if r.kind == "point"]

        def through_points(base):
            n = base.Rotation.multVec(Z)
            m = (b - a).cross(n)
            if m.Length < 1e-9:
                raise PlaneError("The two points lie along the plane's normal: pick points across it.")
            m.normalize()
            if plane.flip:
                m = -m
            return [base.inverse().multiply(App.Placement(a, App.Rotation(Z, m)))]
        return Recipe([plane.support()], "FlatFace", make_offset=through_points)
    if combo == [("curve", "Coincident")]:
        # the plane the circle or arc lies in (SolidWorks: Coincident to a planar curve)
        edge = shape_of(*picked[0].support()).Edges[0]
        if type(edge.Curve).__name__ in ("Circle", "ArcOfCircle", "Ellipse", "ArcOfEllipse"):
            return Recipe([picked[0].support()], "Concentric")
        raise PlaneError("Coincident needs a circle or arc here; pick Perpendicular for a plane across the curve.")
    if combo == [("cylinder", "Tangent"), ("plane", "Angle")]:
        face = next(r for r in picked if r.kind == "cylinder")
        flat = next(r for r in picked if r.kind == "plane")
        return Recipe([flat.support()], "FlatFace",
                      make_offset=lambda base: [_tangent_place(face, flat, base, k) for k in range(1, flat.count + 1)])
    if combo == [("cylinder", "Tangent"), ("point", "Coincident")]:
        face = next(r for r in picked if r.kind == "cylinder")
        point = next(r for r in picked if r.kind == "point")
        if face.along_normal and _sketch_point(point):
            # SolidWorks' Project along sketch normal: the point goes onto the face along its sketch's
            # normal (FreeCAD's tangent plane takes the nearest location: the other option)
            return Recipe([face.support(), point.support()], "TangentPlane",
                          make_offset=lambda base: [_along_normal(face, point, base)])
        return Recipe([face.support(), point.support()], "TangentPlane")
    if combo == [("cylinder", "Tangent")]:
        # SolidWorks shows a tangent plane on the first pick already; Flip takes the other side
        face = picked[0]
        whole, name, before = counted_in(face.obj, face.sub)
        shape = whole.getElement(name).Faces[0] if name else shape_of(face.obj, face.sub).Faces[0]
        names = ["%sVertex%d" % (before, i + 1) for i, v in enumerate(whole.Vertexes)
                 if any(v.isSame(w) for w in shape.Vertexes)]
        if not names:
            raise PlaneError("Select another reference to define the plane.")
        radius = getattr(shape.Surface, "Radius", 0.0)
        flip = [App.Placement(App.Vector(0, 0, -2 * radius), App.Rotation(App.Vector(1, 0, 0), 180))] \
            if face.flip and radius else None
        return Recipe([face.support(), (face.obj, names[0])], "TangentPlane", flip)
    if combo in ([("cylinder", "Tangent"), ("plane", "Perpendicular")], [("cylinder", "Tangent"), ("plane", "Parallel")]):
        face = next(r for r in picked if r.kind == "cylinder")
        flat = next(r for r in picked if r.kind == "plane")
        return Recipe([flat.support()], "FlatFace", make_offset=lambda base: [_tangent_place(face, flat, base)])
    made = _two_lines(picked, combo) or _solved(picked)
    if made is not None:
        return made
    if len(picked) == 1 and picked[0].kind == "point":
        raise PlaneError("Select two more points, or an edge or a plane, to define the plane.")
    if len(picked) == 1 and picked[0].kind == "line":
        raise PlaneError(START_MESSAGE)
    if len(picked) == 1:
        raise PlaneError("Select another reference to define the plane.")
    raise PlaneError("These references and constraints do not define a plane. Change a constraint or a reference.")


def _frame(at, x, n):
    """A placement at `at` with its Z along n and its X along x (made square to n)."""
    n = App.Vector(n).normalize()
    x = App.Vector(x) - n * App.Vector(x).dot(n)
    if x.Length < 1e-9:
        x = n.cross(App.Vector(1, 0, 0)) if abs(n.x) < 0.9 else n.cross(App.Vector(0, 1, 0))
    x.normalize()
    y = n.cross(x)
    m = App.Matrix(x.x, y.x, n.x, 0, x.y, y.y, n.y, 0, x.z, y.z, n.z, 0)
    return App.Placement(at, App.Rotation(m))


def _two_lines(picked, combo):
    """SolidWorks' planes from two edges or axes (Coincident to one, Parallel or Perpendicular to the
    other, or Coincident to both), or through a point Parallel to two lines. The plane is attached to
    the first line (it follows it) and placed from the other references as they were when made."""
    lines = [r for r in picked if r.kind == "line"]
    if len(lines) != 2:
        return None
    a, b = lines
    (pa, da), (pb, db) = _line_of(*a.support()), _line_of(*b.support())
    cross = da.cross(db)
    want = None
    if combo == [("line", "Coincident"), ("line", "Parallel")]:
        on = a if a.constraint == "Coincident" else b
        (p, d), (_q, e) = (_line_of(*on.support()), _line_of(*(b if on is a else a).support()))
        n = d.cross(e)
        if n.Length < 1e-9:
            raise PlaneError("The two lines are parallel: a plane through one parallel to the other is not defined. "
                             "Add a point.")
        want, holder = _frame(p, d, n), on
    elif combo == [("line", "Coincident"), ("line", "Coincident")]:
        gap = pb - pa
        if cross.Length < 1e-9:
            n = da.cross(gap)
            if n.Length < 1e-9:
                raise PlaneError("The two lines are on one line: select another reference.")
        else:
            if abs(gap.dot(cross.normalize())) > 1e-6:
                raise PlaneError("The two lines are not in one plane.")
            n = cross
        want, holder = _frame(pa, da, n), a
    elif combo == [("line", "Coincident"), ("line", "Perpendicular")]:
        on = a if a.constraint == "Coincident" else b
        other = b if on is a else a
        (p, d), (_q, e) = _line_of(*on.support()), _line_of(*other.support())
        if abs(d.dot(e)) > 1e-6:
            raise PlaneError("The lines are not at right angles: no plane through one is perpendicular to the other.")
        want, holder = _frame(p, d, e), on
    elif combo == [("line", "Parallel"), ("line", "Parallel"), ("point", "Coincident")]:
        if cross.Length < 1e-9:
            raise PlaneError("The two lines are parallel: select another reference.")
        point = next(r for r in picked if r.kind == "point")
        want, holder = _frame(_point_of(*point.support()), da, cross), a
    else:
        return None
    for r in lines:
        if r.flip:
            want = want.multiply(App.Placement(App.Vector(), App.Rotation(App.Vector(1, 0, 0), 180)))
            break
    return Recipe([holder.support()], "NormalToEdge", make_offset=lambda base: [base.inverse().multiply(want)])


TOGETHER = "No plane meets all these constraints. Change a constraint or a reference."


def _solved(picked):
    """The plane that references fix together where FreeCAD has no attachment for them: its normal from the
    directions they give, its place from a point or a round face. None when they leave it free."""
    normals, along, points, rounds, angles = [], [], [], [], []
    for r in picked:
        way = "Coincident" if r.constraint == "Project" else r.constraint
        if r.kind == "plane" and way != "MidPlane":
            o, n = _plane_of(*r.support())
            if way == "Angle":
                angles.append((n, r.value, r.flip))
            elif way == "Perpendicular":
                along.append(n)
            else:
                normals.append(n)
                if way != "Parallel":
                    points.append(o + n * (0.0 if way == "Coincident" else -r.value if r.flip else r.value))
        elif r.kind == "line":
            p, d = _line_of(*r.support())
            (normals if way == "Perpendicular" else along).append(d)
            if way == "Coincident":
                points.append(p)
        elif r.kind == "point" and way == "Coincident":
            points.append(_point_of(*r.support()))
        elif r.kind == "cylinder":
            surface = shape_of(*r.support()).Faces[0].Surface
            if type(surface).__name__ not in ("Cylinder", "Sphere"):
                raise PlaneError("Tangent here needs a cylindrical or a spherical face.")
            if hasattr(surface, "Axis") and type(surface).__name__ == "Cylinder":
                along.append(App.Vector(surface.Axis))
            rounds.append((App.Vector(surface.Center), surface.Radius, r.flip))
        else:
            return None
    along = [d.normalize() for d in along + [p - points[0] for p in points[1:]] if d.Length > 1e-9]
    if not points and not rounds:
        return None
    if normals:
        n = App.Vector(normals[0])
    else:
        other = next((d for d in along[1:] if d.cross(along[0]).Length > 1e-7), None)
        n = along[0].cross(other) if other is not None else _about(along[0], points, rounds, angles) if along else None
    if n is None:
        return None
    n.normalize()
    if points:
        at = points[0]
    else:
        centre, radius, flip = rounds[0]
        at = centre + n * (-radius if flip and (normals or len(rounds) == 1) else radius)
        if len(rounds) > 1:                 # half way between the two places it touches
            q = rounds[1][0]
            at = (at + q - n * (q - at).dot(n)) * 0.5
    if any(abs((p - at).dot(n)) > 1e-6 for p in points) or any(abs(d.dot(n)) > 1e-7 for d in along) or \
            any(m.cross(n).Length > 1e-7 for m in normals) or \
            any(abs(abs((q - at).dot(n)) - radius) > 1e-6 for q, radius, _flip in rounds) or \
            any(abs(abs(m.dot(n)) - abs(math.cos(math.radians(value)))) > 1e-7 for m, value, _flip in angles):
        raise PlaneError(TOGETHER)
    want = _frame(at, along[0] if along else App.Vector(1, 0, 0), n)
    holder = next((r for r in picked if r.kind == "plane"), None)
    if holder is not None:
        return Recipe([holder.support()], "FlatFace", make_offset=lambda base: [base.inverse().multiply(want)])
    holder = next((r for r in picked if r.kind == "line"), None)
    if holder is not None:
        return Recipe([holder.support()], "NormalToEdge", make_offset=lambda base: [base.inverse().multiply(want)])
    return Recipe([picked[0].support()], "Deactivated", [want])


def _about(d, points, rounds, angles):
    """The normal of a plane that holds the direction d and is turned about it by an angle to a plane, or until it
    touches a round face from a point, or two round faces. None when nothing says how far."""
    def square(v):
        return v - d * v.dot(d)

    def leaning(v, reach):
        """The unit vectors square to d that reach this far along v (which is square to d too)."""
        u, share = v / v.Length, reach / v.Length
        side = d.cross(u) * math.sqrt(max(0.0, 1.0 - share * share))
        return u * share + side, u * share - side

    if angles:
        normal, value, flip = angles[0]
        across, reach = square(normal), math.cos(math.radians(value))
        if across.Length < abs(reach) - 1e-9:
            raise PlaneError("The edge leans more than this angle to the plane. Use a larger angle.")
        return leaning(across, reach)[flip]
    if points and rounds:
        centre, radius, flip = rounds[0]
        way = square(centre - points[0])
        if way.Length < radius - 1e-9:
            raise PlaneError("No plane through this reference touches the round face: it runs inside it.")
        return leaning(way, -radius)[flip]
    if len(rounds) > 1:
        (a, ra, flip), (b, rb, across) = rounds[:2]
        way, reach = square(b - a), ra + rb if across else ra - rb
        if way.Length < abs(reach) - 1e-9 or way.Length < 1e-9:
            raise PlaneError("No plane touches both round faces on these sides. Clear Flip, or select another reference."
                             if across else "No plane touches both round faces: one lies inside the other.")
        return leaning(way, reach)[flip]
    return None


def _sketch_point(ref):
    """The point reference is a sketch's point (SolidWorks then offers the projection options)."""
    return ref is not None and ref.kind == "point" and getattr(ref.obj, "TypeId", "") == "Sketcher::SketchObject"


def _along_normal(face, point, base):
    """The tangent plane where the line through the sketch point along the sketch's normal meets the
    face, as an offset from FreeCAD's tangent-plane frame (at the nearest location)."""
    import Part
    shape = shape_of(face.obj, face.sub).Faces[0]
    p = _point_of(*point.support())
    n = point.obj.Placement.Rotation.multVec(App.Vector(0, 0, 1))
    reach = shape.BoundBox.DiagonalLength + (p - shape.BoundBox.Center).Length + 1.0
    line = Part.makeLine(p - n * reach, p + n * reach)
    dist, pairs, _info = shape.distToShape(line)
    if dist > 1e-6 or not pairs:
        raise PlaneError("The sketch normal through the point does not meet the face: "
                         "pick Project onto nearest location on surface.")
    q = min((App.Vector(a) for a, _b in pairs), key=lambda v: (v - p).Length)
    u, v = shape.Surface.parameter(q)
    normal = shape.normalAt(u, v)
    z = base.Rotation.multVec(App.Vector(0, 0, 1))
    if normal.dot(z) < 0:
        normal = normal * -1
    from . import leastturn
    rot = leastturn.onto(z, normal).multiply(base.Rotation)
    return base.inverse().multiply(App.Placement(q, rot))


def _tangent_place(face, flat, base, k=1):
    """The plane tangent to the cylinder and perpendicular (or parallel) to the flat reference, as
    an offset from the flat reference's frame."""
    surface = shape_of(face.obj, face.sub).Faces[0].Surface
    if type(surface).__name__ == "Sphere" and flat.constraint == "Parallel":
        _, m = _plane_of(flat.obj, flat.sub)
        m = -m if face.flip else m
        return base.inverse().multiply(App.Placement(App.Vector(surface.Center) + m * surface.Radius, App.Rotation(Z, m)))
    if not hasattr(surface, "Radius") or not hasattr(surface, "Axis"):
        raise PlaneError("Tangent here needs a cylindrical face.")
    axis, centre, radius = App.Vector(surface.Axis), App.Vector(surface.Center), surface.Radius
    _, n = _plane_of(flat.obj, flat.sub)
    if flat.constraint == "Angle":
        # turned from the flat reference's normal about the cylinder's axis by the angle: 0 is
        # parallel to it, 90 at right angles
        if abs(n.dot(axis)) > 1e-6:
            raise PlaneError("The cylinder's axis must run along the plane for a tangent plane at an angle.")
        m = App.Rotation(axis, (-flat.value if flat.flip else flat.value) * k).multVec(n)
    elif flat.constraint == "Perpendicular":
        m = n.cross(axis)
        if m.Length < 1e-9:
            raise PlaneError("The plane is at right angles to the cylinder's axis: any tangent plane is "
                             "perpendicular to it. Pick another reference.")
    else:
        if abs(n.dot(axis)) > 1e-6:
            raise PlaneError("A plane parallel to this one cannot touch the cylinder along its length.")
        m = App.Vector(n)
    m.normalize()
    if face.flip:
        m = -m
    # the tangent line nearest the flat reference's origin side unless flipped
    point = centre + m * radius
    target = App.Placement(point, App.Rotation(Z, m))
    return base.inverse().multiply(target)


def body_of(doc):
    try:
        body = Gui.ActiveDocument.ActiveView.getActiveObject("pdbody")
    except Exception:
        body = None
    if body is not None:
        return body
    bodies = [o for o in doc.Objects if o.TypeId == "PartDesign::Body"]
    return bodies[0] if len(bodies) == 1 else None


def home_of(datum):
    """Where a datum is, as its page takes it (body_of): its body, the assembly or part it is in, or None."""
    parent = datum.getParentGeoFeatureGroup()
    if parent is None or parent.TypeId == "PartDesign::Body":
        return parent
    from .asmrefgeom import AsmHolder
    return AsmHolder(parent)


def place(planes, rec):
    """Attaches the datum planes (one per offset); extra planes are hidden."""
    doc = planes[0].Document
    if rec.mode == "Deactivated":
        offsets = rec.offsets
        if getattr(rec, "flip_normal", False):
            offsets = [off.multiply(OVER) for off in offsets]
        for pl, off in zip(planes, offsets):
            pl.MapMode = "Deactivated"
            pl.AttachmentSupport = None
            pl.AttachmentOffset = App.Placement()
            pl.Placement = off
        doc.recompute()
        return len(offsets)
    for pl in planes:
        try:
            pl.MapMode = "Deactivated"      # a new support may not suit the last mode
            pl.AttachmentSupport = rec.support
            pl.MapMode = rec.mode
        except Exception as error:
            raise PlaneError(str(error))
        pl.AttachmentOffset = App.Placement()
    doc.recompute()
    offsets = rec.offsets
    if rec.make_offset is not None:
        offsets = rec.make_offset(planes[0].Placement)
    if getattr(rec, "flip_normal", False):
        offsets = [off.multiply(OVER) for off in offsets]
    for pl, off in zip(planes, offsets):
        pl.AttachmentOffset = off
    doc.recompute()
    bad = [pl for pl in planes if "Invalid" in pl.State]
    if bad:
        raise PlaneError(bad[0].getStatusString())
    return len(offsets)


# --------------------------------------------------------------------------- the PropertyManager
def _icon(name):
    """FreeCAD's Sketcher constraint icon (its resources load with SketcherGui)."""
    try:
        import SketcherGui  # noqa: F401
    except Exception as _fw_err:
        _fw_log("refplane.py:583", _fw_err)
    for path in (":/icons/constraints/%s.svg" % name, ":/icons/%s.svg" % name):
        if QtCore.QFile.exists(path):
            return QtGui.QIcon(path)
    return QtGui.QIcon()


class _RefBox(QtWidgets.QWidget):
    """First, Second or Third Reference: the pick, the constraint buttons, the value."""

    def __init__(self, panel, index):
        super().__init__()
        self.panel, self.index = panel, index
        self.setWindowTitle(("First", "Second", "Third")[index] + " Reference")
        lay = QtWidgets.QVBoxLayout(self)
        self.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Maximum)   # no stretched gap (pkg124)
        self.pick = QtWidgets.QListWidget(self)
        self.pick.setObjectName("SWPlaneRef%d" % (index + 1))
        self.pick.setFixedHeight(26)
        lay.addWidget(self.pick)
        self.buttons = {}
        for key, (label, icon) in CONSTRAINTS.items():
            b = QtWidgets.QToolButton(self)
            b.setObjectName("SWPlane%s%d" % (key, index + 1))
            b.setText(label)
            b.setIcon(_icon(icon))
            b.setToolButtonStyle(QtCore.Qt.ToolButtonTextBesideIcon)
            b.setCheckable(True)
            b.setAutoRaise(True)
            b.clicked.connect(lambda _c=False, k=key: panel.set_constraint(self.index, k))
            lay.addWidget(b)
            self.buttons[key] = b
        row = QtWidgets.QHBoxLayout()
        from .pmspin import TrimSpin
        self.value = TrimSpin(self)
        self.value.setObjectName("SWPlaneValue%d" % (index + 1))
        self.value.setDecimals(3)
        self.value.setRange(0.0, 1e6)
        self.value.setKeyboardTracking(False)
        row.addWidget(self.value)
        lay.addLayout(row)
        self.flip = QtWidgets.QCheckBox("Flip offset", self)
        self.flip.setObjectName("SWPlaneFlip%d" % (index + 1))
        lay.addWidget(self.flip)
        row = QtWidgets.QHBoxLayout()
        self.count_label = QtWidgets.QLabel("Number of planes to create:", self)
        self.count = QtWidgets.QSpinBox(self)
        self.count.setObjectName("SWPlaneCount%d" % (index + 1))
        self.count.setRange(1, 100)
        row.addWidget(self.count_label)
        row.addWidget(self.count)
        lay.addLayout(row)
        self.flip_normal = QtWidgets.QCheckBox("Flip normal", self)
        self.flip_normal.setObjectName("SWPlaneFlipNormal%d" % (index + 1))
        lay.addWidget(self.flip_normal)
        self.on_curve = QtWidgets.QCheckBox("Set origin on curve", self)
        self.on_curve.setObjectName("SWPlaneOriginOnCurve%d" % (index + 1))
        lay.addWidget(self.on_curve)
        self.on_curve.toggled.connect(lambda on: panel.set_on_curve(self.index, on))
        # SolidWorks' projection options for a plane on a curved face at a sketch point
        self.nearest = QtWidgets.QRadioButton("Project onto nearest location on surface", self)
        self.nearest.setObjectName("SWPlaneProjectNearest%d" % (index + 1))
        self.along = QtWidgets.QRadioButton("Project along sketch normal", self)
        self.along.setObjectName("SWPlaneProjectNormal%d" % (index + 1))
        self.nearest.setChecked(True)
        for w in (self.nearest, self.along):
            lay.addWidget(w)
            w.setVisible(False)
        self.along.toggled.connect(lambda on: panel.set_along_normal(self.index, on))
        self.flip_normal.toggled.connect(lambda on: panel.set_flip_normal(self.index, on))
        self._k = 1.0                   # mm per unit shown: a Distance is in the part's unit (SolidWorks)
        self.value.valueChanged.connect(lambda v: panel.set_value(self.index, v * self._k))
        self.flip.toggled.connect(lambda on: panel.set_flip(self.index, on))
        self.count.valueChanged.connect(lambda n: panel.set_count(self.index, n))

    def show_ref(self, ref, active, need=False):
        self.pick.clear()
        if ref is not None:
            try:
                from . import refplanelook
                self.pick.addItem(refplanelook.sw_name(ref, self.panel.refs))
            except Exception as _fw_err:
                _fw_log("refplane.py:sw_name", _fw_err)
                self.pick.addItem(ref.name())
        _mark(self.pick, active, need=need)   # pink while the plane still waits for it (SolidWorks)
        offered = OFFERED.get(ref.kind, ()) if ref is not None else ()
        try:
            from . import refplanelook          # SolidWorks' order, Set origin on curve under Perpendicular
            refplanelook.order(self, offered, ref is not None and ref.kind in ("curve", "line"))
        except Exception as _fw_err:
            _fw_log("refplane.py:order", _fw_err)
        for key, b in self.buttons.items():
            b.setVisible(key in offered)
            b.setChecked(ref is not None and ref.constraint == key)
        valued = ref is not None and ref.constraint in DIM_TYPES
        self.value.setVisible(valued)
        tangent = ref is not None and ref.constraint == "Tangent"
        # at a point the round face has one tangent plane: no Flip
        self.flip.setVisible(valued or tangent and not any(r is not None and r.kind == "point" for r in self.panel.refs))
        if tangent:
            self.flip.blockSignals(True)
            self.flip.setText("Flip")
            self.flip.setChecked(ref.flip)
            self.flip.blockSignals(False)
        # a set of planes is made by a new plane; each is a plane of its own afterwards
        several = valued and ref.constraint != "ParallelScreen" and self.panel.editing is None
        self.count.setVisible(several)
        self.count_label.setVisible(several)
        # SolidWorks shows Flip normal under the first reference
        # SolidWorks shows Flip normal on the empty page too; ticked before a pick, the first
        # reference picked takes it (no greyed control: our rule)
        self.flip_normal.setVisible(self.index == 0)
        self.flip_normal.setEnabled(True)
        self.flip_normal.blockSignals(True)
        self.flip_normal.setChecked(ref.flip_normal if ref is not None else self.panel.flip_pending)
        self.flip_normal.blockSignals(False)
        point_too = any(r is not None and r.kind == "point" for r in self.panel.refs)
        projecting = bool(tangent and any(_sketch_point(r) for r in self.panel.refs))
        for w in (self.nearest, self.along):
            w.setVisible(projecting)
        if ref is not None:
            for w, on in ((self.nearest, not ref.along_normal), (self.along, ref.along_normal)):
                w.blockSignals(True)
                w.setChecked(on)
                w.blockSignals(False)
        curve = ref is not None and ref.kind in ("curve", "line") and ref.constraint == "Perpendicular"
        self.on_curve.setVisible(bool(curve and point_too))
        if ref is not None:
            self.on_curve.blockSignals(True)
            self.on_curve.setChecked(ref.on_curve)
            self.on_curve.blockSignals(False)
        if valued:
            for w in (self.value, self.flip, self.count):
                w.blockSignals(True)
            if ref.constraint != "Angle":       # in the part's unit (Document Properties > Units), kept in mm
                try:
                    from . import evaluate
                    sym, k = evaluate.doc_unit()
                except Exception as _fw_err:
                    _fw_log("refplane.py:unit", _fw_err)
                    sym, k = "mm", 1.0
                suffix, top, dec = " " + sym, 1e6 / k, (3 if k == 1.0 else 4)
            else:
                suffix, top, dec, k = "°", 360.0, 3, 1.0
            self._k = k
            self.value.setProperty("swmm", k)
            if self.value.decimals() != dec:
                self.value.setDecimals(dec)
            if self.value.suffix() not in (suffix, {" mm": "mm", " in": "in", "°": "deg"}.get(suffix)):   # pkg106: each setter re-renders the edit
                self.value.setSuffix(suffix)        # and would drop a value being typed
            if abs(self.value.maximum() - top) > 1e-9:
                self.value.setRange(0.0, top)
            if not _typing(self.value):
                self.value.setValue(ref.value / k)   # not over a value being typed (pkg106)
            self.flip.setText("Flip offset")
            self.flip.setChecked(ref.flip)
            self.count.setValue(ref.count)
            for w in (self.value, self.flip, self.count):
                w.blockSignals(False)


def _typing(spin):
    """The field holds typed text its value has not taken yet: a refresh must not wipe it
    (pkg106 real-use pass: 20 typed, a refresh before Enter put 10.000 mm back)."""
    try:
        edit = spin.lineEdit()
        return spin.hasFocus() and edit is not None and edit.isModified()
    except Exception:
        return False


_current = None


def current():
    """The open Plane PropertyManager, or None."""
    return _current


class _Escape(QtCore.QObject):
    """Esc in the graphics area is the cross, as in SolidWorks."""

    def __init__(self, panel):
        super().__init__()
        self.panel = panel

    def eventFilter(self, watched, event):
        if not isinstance(event, QtCore.QEvent):
            return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
        t = event.type()
        if t in (QtCore.QEvent.KeyPress, QtCore.QEvent.ShortcutOverride) and event.key() == QtCore.Qt.Key_Escape \
                and not (event.modifiers() & (QtCore.Qt.ShiftModifier | QtCore.Qt.ControlModifier | QtCore.Qt.AltModifier)):
            if t == QtCore.QEvent.KeyPress and current() is self.panel:
                QtCore.QTimer.singleShot(0, self.panel.reject)
            return True
        return False


class PlanePanel:
    """The task dialog, dressed as SolidWorks' Plane PropertyManager."""

    def __init__(self, doc, body, picks=(), editing=None):
        global _current
        _current = self
        self.doc, self.body = doc, body
        self.editing = editing          # the plane this page edits, None for a new one
        self.refs = [None, None, None]
        self.gone = {}                  # box: the reference the plane lost there, whose constraint the next pick takes
        self.flip_pending = False       # Flip normal ticked before the first reference is picked
        self.active = 0
        self.planes = []
        p = _params()
        self.distance = p.GetFloat("Distance", 10.0)
        self.angle = p.GetFloat("Angle", 45.0)
        self.opened = False
        self.ok = False
        self._filters = []
        message = QtWidgets.QWidget()
        message.setWindowTitle("Message")
        lay = QtWidgets.QVBoxLayout(message)
        self.message = QtWidgets.QLabel("", message)
        self.message.setObjectName("SWPlaneMessage")
        self.message.setWordWrap(True)
        lay.addWidget(self.message)
        message.setProperty("swstyle_pm_title", TITLE)
        message.setProperty("swstyle_pm_icon", "REFGEO_PLANE")
        self.boxes = [_RefBox(self, i) for i in range(3)]
        for i, box in enumerate(self.boxes):
            box.pick.installEventFilter(self._focus(i))
            try:
                # right-click Delete / Clear Selections and the Delete key take the reference out
                from . import pmboxes
                pmboxes.bind(box.pick, lambda row, i=i: self.clear_ref(i), lambda i=i: self.clear_ref(i))
            except Exception as _fw_err:
                _fw_log("refplane.py:769", _fw_err)
        # SolidWorks keeps Flip normal in its own Options group under the three references
        options = QtWidgets.QWidget()
        options.setWindowTitle("Options")
        QtWidgets.QVBoxLayout(options).addWidget(self.boxes[0].flip_normal)
        self.form = [message] + self.boxes + [options]
        for obj, sub in picks:
            self._add(obj, sub)
        kept = edit_refs(editing) if editing is not None else None
        if kept:
            self.refs = [r if r.kind else None for r in kept] + [None] * (3 - len(kept))
            self.gone = {i: r for i, r in enumerate(kept) if not r.kind}
            self.active = next((i for i, r in enumerate(self.refs) if r is None), 0)
        self.update(keep=bool(kept))
        Gui.Selection.clearSelection()
        listen(self)
        self._views = []
        self._esc = _Escape(self)
        try:
            # stock FreeCAD 1.1: findChildren(QOpenGLWidget) finds nothing from Python
            for w in [v for v in Gui.getMainWindow().findChildren(QtWidgets.QWidget) if v.inherits("QOpenGLWidget")]:
                w.installEventFilter(self._esc)
                self._views.append(w)
        except Exception as _fw_err:
            _fw_log("refplane.py:784", _fw_err)

    # --- picks
    def _focus(self, index):
        panel = self

        class F(QtCore.QObject):
            def eventFilter(self, watched, event):
                if not isinstance(event, QtCore.QEvent):
                    return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
                if event.type() in (QtCore.QEvent.FocusIn, QtCore.QEvent.MouseButtonPress):
                    panel.active = index
                    panel._show()
                return False
        f = F(self.boxes[index])
        self._filters.append(f)
        return f

    def addSelection(self, doc, name, sub, pnt):
        from . import asmincontext
        found = asmincontext.own_pick(self.doc, doc, name, sub)
        if found is None:
            return
        obj, sub = found
        if obj is None:
            return
        obj, sub = resolve(obj, sub, self.body)
        if obj in self.planes:
            return
        QtCore.QTimer.singleShot(0, lambda: self._picked(obj, sub))

    def _picked(self, obj, sub):
        if self._gone():
            return
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("refplane.py:819", _fw_err)
        before = [r is not None for r in self.refs]
        self.update(keep=self._add(obj, sub))
        if sum(r is not None for r in self.refs) > sum(before):
            self._focus_value()

    def _focus_value(self):
        """pkg108: after a reference is picked the keyboard goes to the shown value field of the
        last filled box (Distance / Angle), number selected, as SolidWorks."""
        def go():
            try:
                for b in reversed(self.boxes):
                    w = b.value
                    if w.isVisible() and w.isEnabled() and not w.isReadOnly():
                        w.setFocus(QtCore.Qt.OtherFocusReason)
                        w.selectAll()
                        return
            except Exception as _fw_err:
                _fw_log("refplane.py:838", _fw_err)
        QtCore.QTimer.singleShot(0, go)

    def _add(self, obj, sub):
        """Takes a pick; True when it stands in for a reference the plane lost, with the constraint that one had."""
        obj, sub = resolve(obj, sub or "", self.body)
        obj, sub = datum_ref(obj, sub, self.body, self)
        if obj is None or kind_of(obj, sub) is None:
            return False
        for i, r in enumerate(self.refs):
            if r is not None and r.obj == obj and r.sub == sub:
                self.refs[i] = None             # a second pick takes it out, as in SolidWorks
                self.active = i
                return False
        slot = self.active if self.refs[self.active] is None else \
            next((i for i, r in enumerate(self.refs) if r is None), self.active)
        ref, lost = Ref(obj, sub), self.gone.pop(slot, None)
        again = lost is not None and lost.constraint in OFFERED.get(ref.kind, ())
        if again:
            ref.take(lost)
        self.refs[slot] = ref
        if slot == 0 and self.flip_pending:
            self.refs[slot].flip_normal = True
            self.flip_pending = False
        self.active = next((i for i, r in enumerate(self.refs) if r is None), slot)
        return again

    def clear_ref(self, index):
        """Delete / Clear Selections in a reference box: that reference goes, the box takes the next pick."""
        self.refs[index] = None
        self.active = index
        self.update()

    # --- constraint edits from the boxes
    def set_constraint(self, index, key):
        r = self.refs[index]
        if r is None:
            return
        r.constraint = key
        if key == "ParallelScreen":
            r.screen = None             # the view as it is now
        if key == "Distance" and r.value <= 0:
            r.value = self.distance
        if key == "Angle" and (r.value <= 0 or r.value > 360):
            r.value = self.angle
        self.update(keep=True)

    def set_value(self, index, v):
        r = self.refs[index]
        if r is not None:
            r.value = v
            self.update(keep=True)

    def set_flip(self, index, on):
        r = self.refs[index]
        if r is not None:
            r.flip = on
            self.update(keep=True)

    def set_flip_normal(self, index, on):
        r = self.refs[index]
        if r is not None:
            r.flip_normal = on
            self.update(keep=True)
        elif index == 0:
            self.flip_pending = on

    def set_along_normal(self, index, on):
        r = self.refs[index]
        if r is not None:
            r.along_normal = on
            self.update(keep=True)

    def set_on_curve(self, index, on):
        r = self.refs[index]
        if r is not None:
            r.on_curve = on
            self.update(keep=True)

    def set_count(self, index, n):
        r = self.refs[index]
        if r is not None:
            r.count = n
            self.update(keep=True)

    # --- the planes
    def state(self):
        """What the user can change on the page."""
        return [r and (r.obj.Name, r.sub, r.constraint, r.value, r.flip, r.count, r.flip_normal, r.on_curve,
                       r.along_normal, r.screen) for r in self.refs]

    def result(self):
        return self.planes[0]

    def adopt(self, plane):
        """The page's result is this plane (the edited one)."""
        self.planes = [plane]

    def begin(self):
        """The page's undo step, opened with the first thing the page makes."""
        if not self.opened:
            self.doc.openTransaction(TITLE)
            self.opened = True

    def _planes(self, n):
        if n:
            self.begin()
        while len(self.planes) < n:
            from . import refgeom2
            pl = refgeom2.new_datum(self.doc, self.body, "PartDesign::Plane", "Plane")
            self.planes.append(pl)
        while len(self.planes) > n:
            pl = self.planes.pop()
            from . import refgeom2
            refgeom2.drop(self.doc, self.body, pl)

    def _gone(self):
        """The PM closed: a pick or update still queued (QTimer) must not touch its deleted labels."""
        try:
            import shiboken6 as shiboken
        except ImportError:
            try:
                import shiboken2 as shiboken
            except ImportError:
                return False
        try:
            return not shiboken.isValid(self.message)
        except Exception:
            return True

    def update(self, keep=False):
        if self._gone():
            return
        refs = [r for r in self.refs if r is not None]
        if not keep:
            defaults(refs, self.distance, self.angle)
        try:
            rec = recipe(refs)
            n = len(rec.offsets) if rec.make_offset is None else max(1, max((r.count for r in refs), default=1))
            self._planes(n)
            made = place(self.planes, rec)
            self._planes(made)
            self.message.setText("Fully defined")
            self.message.setStyleSheet("color: #2e7d32;")
            self.ok = True
        except PlaneError as error:
            self._planes(0)
            self.doc.recompute()
            self.message.setText(str(error))
            self.message.setStyleSheet("" if not refs or str(error) == START_MESSAGE else _error_css())
            self.ok = False
        self._show()
        try:
            from . import refplanelook          # green message, references in their colours, preview
            refplanelook.after_update(self)
        except Exception as _fw_err:
            _fw_log("refplane.py:look", _fw_err)

    def _show(self):
        for i, box in enumerate(self.boxes):
            box.show_ref(self.refs[i], i == self.active, need=i == self.active and self.refs[i] is None and not self.ok)
            box.setVisible(True)             # pkg124: SolidWorks shows all three reference boxes from the start

    # --- check and cross
    def getStandardButtons(self):
        return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel

    def _close(self):
        global _current
        _current = None
        try:
            from . import refplanelook
            refplanelook.close(self)
        except Exception as _fw_err:
            _fw_log("refplane.py:look-close", _fw_err)
        for w in self._views:
            try:
                w.removeEventFilter(self._esc)
            except Exception as _fw_err:
                _fw_log("refplane.py:970", _fw_err)
        self._views = []
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("refplane.py:975", _fw_err)
        Gui.Control.closeDialog()

    def accept(self):
        if not self.ok:
            return False
        p = _params()
        for r in self.refs:
            if r is not None and r.constraint == "Distance":
                p.SetFloat("Distance", r.value)
            if r is not None and r.constraint == "Angle":
                p.SetFloat("Angle", r.value)
        refs = [r for r in self.refs if r is not None]
        for k, pl in enumerate(self.planes):
            try:
                remember(pl, own_refs(refs, k))
            except Exception as error:
                App.Console.PrintLog("FreeCAD: plane references not kept: %s\n" % error)
        try:
            from . import refplanelook          # the plane kept takes its usual look
            refplanelook.restore_planes(self)
        except Exception as _fw_err:
            _fw_log("refplane.py:look-restore", _fw_err)
        tidy(self.doc, self.body)
        self.doc.recompute()                       # the new plane shows rebuilt, not touched
        self.doc.commitTransaction()
        self._close()
        return True

    def reject(self):
        if self.opened:
            from . import asmincontext
            asmincontext.cancel(self.doc)
        self.doc.recompute()
        self._close()
        return True


# --------------------------------------------------------------------------- every reference kept
# FreeCAD attaches the datum plane to one reference (or a mode's own set); SolidWorks keeps all of
# them and rebuilds the plane from them. So each plane keeps its references and constraints too
# (plain properties, safe in stock FreeCAD), and at each rebuild it is worked out again from all of
# them (settle, called by datumkeep.py), so it follows the model.
KEEP = datumkeep.GROUP


def own_refs(refs, k=0):
    """The references of the plane number k of a set made in one go: a plane of its own, with its own distance
    or angle, as SolidWorks makes them."""
    out = []
    for ref in refs:
        ref = copy.copy(ref)
        if ref.constraint in ("Distance", "Angle"):
            ref.value *= k + 1
            if ref.constraint == "Angle" and ref.value > 360:
                ref.value = ref.value % 360 or 360.0
        ref.count = 1
        out.append(ref)
    return out


def remember(plane, refs):
    import json
    before = datumkeep.data(plane)
    for i, prop in enumerate(datumkeep.PICKS):
        datumkeep.put_pick(plane, prop, refs[i].support() if i < len(refs) else None, "Plane reference %d" % (i + 1),
                           hidden=False)
    if "Constraints" not in plane.PropertiesList:
        plane.addProperty("App::PropertyString", "Constraints", KEEP, "Constraint, value and flip of each reference")
        plane.setEditorMode("Constraints", 1)
    plane.Constraints = json.dumps({"v": datumkeep.VERSION, "index": 0, "refs": [
        {"constraint": r.constraint, "value": r.value, "flip": r.flip, "count": r.count,
         "flip_normal": r.flip_normal, "on_curve": r.on_curve, "screen": r.screen,
         "along_normal": r.along_normal} for r in refs]})
    _keep_dims(plane, refs, int(before.get("index", 0)) + 1)
    datumkeep.say(plane, "")


# SolidWorks' D1@Plane1 (the offset distance) and D1@Plane2 (the angle): dimensions equations,
# configurations and design tables drive. Each reference with a value keeps it in a property of its
# own, SWPlaneD1, SWPlaneD2 (refdims-fix01); the kept references read it back, so a value an equation
# or a configuration writes moves the plane at the next rebuild. (The plane's Length and Width are only
# its display size: no dimension in SolidWorks.)
DIM_TYPES = {"Distance": "App::PropertyLength", "Angle": "App::PropertyAngle", "ParallelScreen": "App::PropertyLength"}


def _valued(data):
    return [item for item in data.get("refs", []) if item.get("constraint") in DIM_TYPES]


def _keep_dims(plane, refs, times=1):
    """times: what a plane of an older version's set counts its shared distance or angle by."""
    valued = [r for r in refs if r.constraint in DIM_TYPES]
    for n, r in enumerate(valued, 1):
        prop = "SWPlaneD%d" % n
        if prop in plane.PropertiesList and plane.getTypeIdOfProperty(prop) != DIM_TYPES[r.constraint]:
            try:
                plane.setExpression(prop, None)
            except Exception as _fw_err:
                _fw_log("refplane.py:dims", _fw_err)
            plane.removeProperty(prop)
        if prop not in plane.PropertiesList:
            plane.addProperty(DIM_TYPES[r.constraint], prop, KEEP, "Dimension D%d of the plane" % n)
        driven = next((text for path, text in plane.ExpressionEngine if path.lstrip(".") == prop), None)
        if driven and times > 1:
            plane.setExpression(prop, "(%s) * %d" % (driven, times))
        if not driven and abs(getattr(plane, prop).Value - r.value) > 1e-9:
            setattr(plane, prop, r.value)
    n = len(valued) + 1
    while "SWPlaneD%d" % n in plane.PropertiesList:
        try:
            plane.setExpression("SWPlaneD%d" % n, None)
        except Exception as _fw_err:
            _fw_log("refplane.py:dims", _fw_err)
        plane.removeProperty("SWPlaneD%d" % n)
        n += 1


def plane_dims(plane, make=True):
    """["SWPlaneD1", ...]: the plane's dimensions (made for a plane kept before refdims-fix01 when make)."""
    import json
    if plane.TypeId != "PartDesign::Plane" or "Constraints" not in plane.PropertiesList or not plane.Constraints:
        return []
    try:
        valued = _valued(json.loads(plane.Constraints))
    except Exception:
        return []
    out = []
    for n, item in enumerate(valued, 1):
        prop = "SWPlaneD%d" % n
        if prop not in plane.PropertiesList:
            if not make:
                break
            plane.addProperty(DIM_TYPES[item["constraint"]], prop, KEEP, "Dimension D%d of the plane" % n)
            setattr(plane, prop, float(item.get("value", 0.0)))
        out.append(prop)
    return out


def _kept(plane):
    """(references, index in its set) as the plane keeps them. One that is gone from the model has no kind."""
    data = datumkeep.data(plane)
    refs = []
    for i, item in enumerate(data.get("refs", [])):
        r = Ref(*(datumkeep.pick_of(plane, "Reference%d" % (i + 1)) or (None, "")))
        r.constraint, r.value = item.get("constraint"), float(item.get("value", 0.0))
        r.flip, r.count = bool(item.get("flip")), int(item.get("count", 1))
        r.flip_normal = bool(item.get("flip_normal"))
        r.on_curve = bool(item.get("on_curve", True))   # planes kept before 149 sat on the curve
        r.along_normal = bool(item.get("along_normal", False))
        r.screen = tuple(item["screen"]) if item.get("screen") else None
        refs.append(r)
    valued = [r for r in refs if r.constraint in DIM_TYPES]
    for n, r in enumerate(valued, 1):       # D1, D2 as an equation or a configuration set them
        prop = "SWPlaneD%d" % n
        if prop in plane.PropertiesList and plane.getTypeIdOfProperty(prop) == DIM_TYPES[r.constraint]:
            v = getattr(plane, prop).Value
            if v > 0 or r.constraint == "ParallelScreen":
                r.value = float(v)
    return refs, int(data.get("index", 0))


def edit_refs(plane):
    """The plane's references for its own page, [] for a plane made otherwise."""
    refs, index = _kept(plane)
    if refs and refs[0].flip_normal and datumkeep.version(plane) < datumkeep.VERSION and all(r.kind for r in refs):
        try:
            want = _wanted(plane, refs, index)
            refs[0].flip_normal = want is None or _over(getattr(plane, want[0]), want[1])
        except PlaneError as _fw_err:
            _fw_log("refplane.py:edit_refs", _fw_err)
    return own_refs(refs, index)


def _over(now, place):
    """True when a plane that stands at now has its normal turned over from place."""
    return now.Rotation.multVec(Z).dot(place.Rotation.multVec(Z)) < 0


def _wanted(plane, refs, index):
    """(property, placement) that puts the plane where its references want it, before Flip normal; None when
    FreeCAD's attachment alone does."""
    rec = recipe(refs)
    free = rec.mode == "Deactivated"        # Parallel to Screen and two round faces: no attachment
    if rec.make_offset is not None:
        offsets = rec.make_offset(plane.Placement.multiply(plane.AttachmentOffset.inverse()))
    elif free or "SWPlaneD1" in plane.PropertiesList or datumkeep.version(plane) >= datumkeep.VERSION:
        offsets = rec.offsets
    else:
        return None
    return ("Placement" if free else "AttachmentOffset", offsets[index]) if index < len(offsets) else None


def settle(plane):
    """Works a kept plane out again from all its references; True when it moved."""
    older = datumkeep.version(plane) < datumkeep.VERSION
    if older and plane.TypeId != "PartDesign::Plane":
        return False                        # a plane beside the bodies did not follow
    refs, index = _kept(plane)
    want = _wanted(plane, refs, index) if refs else None
    if want is None:
        return False
    prop, place = want
    now = getattr(plane, prop)
    # an older plane's rebuild turned a flipped normal back: it keeps the side it is on
    if refs[0].flip_normal and (not older or _over(now, place)):
        place = place.multiply(OVER)
    if place.isSame(now, 1e-7):
        return False
    setattr(plane, prop, place)
    return True


def _picks_before(doc, body=None):
    """What was selected before the page opened. body: where the datum goes; in an assembly the picks as they were
    made, through their components."""
    outside = body is not None and not body.isDerivedFrom("PartDesign::Body")
    out = []
    if doc is not App.ActiveDocument:       # a part edited in the assembly
        from . import asmincontext
        picked = asmincontext.own_selection(doc)
    else:
        picked = Gui.Selection.getSelectionEx(doc.Name, 0) if outside else Gui.Selection.getSelectionEx(doc.Name)
    for entry in picked:
        subs = entry.SubElementNames or ("",)
        for sub in subs:
            out.append(resolve(entry.Object, sub, body))
    return out[:3]


class PlaneCommand:
    def GetResources(self):
        return {"Pixmap": "PartDesign_Plane", "MenuText": TITLE,
                "ToolTip": "Adds a plane placed by up to three references"}

    def IsActive(self):
        return App.ActiveDocument is not None and not Gui.Control.activeDialog()

    def Activated(self):
        from . import asmincontext
        doc = asmincontext.begin(App.ActiveDocument)
        body = body_of(doc)
        # no body (an imported part, a plain Part solid): SolidWorks still adds the plane, so it
        # goes in the document (Part::DatumPlane) instead of asking for an active body
        picks = _picks_before(doc, body)
        QtCore.QTimer.singleShot(0, lambda: Gui.Control.showDialog(PlanePanel(doc, body, picks)))


COMMAND = "SWStyle_RefPlane"


def register():
    datumkeep.install()
    try:
        from . import refnest       # notes the feature pages' selection observers from start-up (nesting)
    except Exception as _fw_err:
        _fw_log("refplane.py:refnest", _fw_err)
    try:
        if COMMAND not in Gui.listCommands():
            Gui.addCommand(COMMAND, PlaneCommand())
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: %s not added: %s\n" % (COMMAND, error))
