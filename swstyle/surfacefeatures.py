# SPDX-License-Identifier: LGPL-2.1-or-later
"""More of SolidWorks' Insert > Surface: Extend, Filled Surface, Chamfer, Flatten and Surface From Mesh.

Surfaces are not in a Body: each is a Part::FeaturePython at the top of the tree that rebuilds from its
links, with a PropertyManager made by simplefeature from the Spec's fields (tool first; double-click edits).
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

import math

import FreeCAD as App
import Part

from . import naming
from . import ownframe
from . import simplefeature as sf
from .simplefeature import Field
from .facemerge import tidy

try:
    import FreeCADGui as Gui
except ImportError:
    Gui = None

V = App.Vector
SPECS = {}


def missing_extension_pick(obj):
    """A vanished rim can share its old name with an unrelated edge after an edit."""
    groups = [obj.Edges]
    if obj.EndCondition != "Distance":
        groups.append(obj.UpTo)
    for group in groups:
        if not group:
            return True
        for source, subs in group:
            if source is None or not source.isValid() or "Touched" in source.State:
                return True
            if isinstance(subs, str):
                subs = [subs]
            if any("?" in sub for sub in subs):
                return True
    return False


class SurfaceFeature(sf.Feature):
    """A simplefeature Spec made as a free surface (Part::FeaturePython) instead of a Body feature. It is worked
    out in the coordinates of what it is made from and put there (ownframe)."""

    def FRAME_FROM(self, obj):
        return ownframe.picks_of(self.spec(obj))

    def __init__(self, obj, spec):
        # simplefeature's PropertyManager looks at BaseFeature: a surface has none
        obj.addProperty("App::PropertyLink", "BaseFeature", "Base", "Not used by surfaces")
        obj.setEditorMode("BaseFeature", 2)
        super().__init__(obj, spec)
        if spec is EXTEND:
            follow_rims(obj)

    @ownframe.worked
    def execute(self, obj):
        from . import pickwait
        spec = self.spec(obj)
        if spec is EXTEND and obj.Edges and missing_extension_pick(obj):
            obj.Shape = Part.Shape()
            raise RuntimeError("Extend Surface lost a reference. Restore the source or reselect the edge and end condition.")
        ckey = None
        try:
            if spec.cache:
                # a surface made from a part keys on the part's shape as it uses it (spec.held), so
                # a change after that point (a Flex preview further down the body) rebuilds nothing
                from . import fcache
                held = getattr(spec, "held", None)
                ckey = fcache.key(obj, held(obj) if held else None, getattr(spec, "cache_skip", ()))
                hit = fcache.get(ckey)
                if hit is not None:
                    pickwait.done(obj)
                    sf._nothing.discard(sf._key(obj))
                    ownframe.put(obj, hit[0])
                    return
            shape, _ = spec.compute(obj, None)
        except Exception as error:
            if not pickwait.waits(obj, error):
                raise
            obj.Shape = Part.Shape()        # the PM waits for its picks
            return
        pickwait.done(obj)
        # too few picks to make anything: OK says so (sf._still_waits) and leaves no empty feature
        (sf._nothing.discard if shape is not None else sf._nothing.add)(sf._key(obj))
        ownframe.put(obj, shape)
        if ckey is not None and shape is not None:
            # keyed on the inputs as the build leaves them (a build may set a property)
            fcache.put(fcache.key(obj, held(obj) if held else None, getattr(spec, "cache_skip", ())), shape)


def make(spec, doc=None, picks=None, edit=True, **values):
    doc = doc or App.ActiveDocument
    if doc is None:
        return None
    doc.openTransaction(spec.title)
    obj = doc.addObject("Part::FeaturePython", spec.internal)
    SurfaceFeature(obj, spec)
    if App.GuiUp and Gui.ActiveDocument is not None:
        sf.View(obj.ViewObject)
    obj.Label = naming.next_label(doc, spec.label)
    for name, value in (picks or {}).items():
        field = [f for f in spec.fields if f.name == name][0]
        if field.what in sf.WHOLE:
            setattr(obj, name, value)
        else:
            setattr(obj, name, [(o, [e]) for o, e in value])
    for name, value in values.items():
        setattr(obj, name, value)
    from . import pickwait
    with pickwait.opening(obj, edit and App.GuiUp):     # its PM opens next: empty picks wait for it
        doc.recompute()
    if spec is FILLED and App.GuiUp:
        fill_view(obj)
    if edit and App.GuiUp:
        Gui.Selection.clearSelection()
        Gui.ActiveDocument.setEdit(obj.Name)
    else:
        doc.commitTransaction()
    return obj


class Command:
    def __init__(self, spec):
        self.spec = spec

    def GetResources(self):
        return {"MenuText": self.spec.title, "ToolTip": self.spec.tip, "Pixmap": self.spec.pixmap}

    def IsActive(self):
        return App.ActiveDocument is not None and not Gui.Control.activeDialog()

    def Activated(self):
        make(self.spec, picks=sf.preselected(self.spec))


def _surface_faces(obj, field):
    """The faces of the surfaces (not of solids) the picked edges belong to."""
    seen, out = set(), []
    for source, _ in sf.elements(obj, field):
        if source.Name in seen:
            continue
        seen.add(source.Name)
        shape = ownframe.shape(source, obj)
        if not shape.Solids:
            out.extend(shape.Faces)
    return out


def _sew(faces, tol=1e-4):
    shell = Part.makeShell(faces)
    try:
        from . import sewtol
        return sewtol.sewn(faces, tol)
    except Exception:
        return shell


def _source_faces(obj, field):
    """The faces of the surfaces the picked edges belong to (each source's shape once)."""
    seen, out = set(), []
    for source, _ in sf.elements(obj, field):
        if source.Name in seen:
            continue
        seen.add(source.Name)
        out.extend(ownframe.shape(source, obj).Faces)
    return out


def _show_sources(obj, field):
    for source, _ in sf.elements(obj, field):
        _set_shown(source, True)


def _hide_sources(obj, field):
    for source, _ in sf.elements(obj, field):
        _set_shown(source, False)


def _take(obj, field):
    take(obj, [source for source, _ in sf.elements(obj, field)])


def begin(obj, sources=()):
    """Gives obj the list of what it has hidden (FwTaken). sources: what a feature made by an older version has
    taken in already; its view stays as it is."""
    if not hasattr(obj, "FwTaken"):
        obj.addProperty("App::PropertyStringList", "FwTaken", "SWStyle", "", 4)
        obj.FwTaken = sorted({source.Name for source in sources})


def take(obj, found):
    """Hides the surfaces and sketches obj has taken in, once for each: one that is shown again by hand stays shown
    when the feature is rebuilt, and one that is no longer picked comes back. FwTaken keeps their names."""
    sources = {source.Name: source for source in found}
    names = sorted(sources)
    stale = "Touched" in obj.State
    begin(obj, [] if obj.Shape.isNull() else found)
    had = sorted(obj.FwTaken)
    if had != names:
        for name in names:
            if name not in had:
                _set_shown(sources[name], False)
        for name in had:
            if name not in sources:
                let_go(obj, name)
        obj.FwTaken = names
    if not stale:
        obj.purgeTouched()      # the list is no setting: written at OK it left the feature waiting for a rebuild


def let_go(obj, name):
    """Shows a surface or sketch that obj had taken in, unless another feature has taken it in as well."""
    source = obj.Document.getObject(name)
    if source is None or any(name in getattr(o, "FwTaken", ()) and in_use(o) for o in source.InList if o is not obj):
        return
    from . import confirmdelete
    if any(source in confirmdelete.absorbed(o, True) for o in confirmdelete.shared(source, obj)):
        return                  # the sketch of an extrude or cut too
    _set_shown(source, True)


def in_use(obj):
    """False while obj is suppressed or under the rollback bar: what it has taken in is a surface body again then."""
    if getattr(obj, "Suppressed", False):
        return False
    body = obj.getParentGeoFeatureGroup()
    if body is None or body.TypeId != "PartDesign::Body":
        return True
    from . import rollbackbar
    return obj not in rollbackbar.Rolls.below(body)


def switched(obj):
    """obj was suppressed, unsuppressed or passed by the rollback bar: its surfaces show, or are taken in again."""
    names = getattr(obj, "FwTaken", ())
    if not names or getattr(obj.Document, "Restoring", False) or getattr(obj.Document, "Transacting", False):
        return
    on = in_use(obj)
    for name in names:
        if on:
            _set_shown(obj.Document.getObject(name), False)
        else:
            let_go(obj, name)


def give_back(obj):
    """obj is being deleted."""
    if hasattr(obj, "FwTaken"):
        names = list(obj.FwTaken)
    elif obj.SWStyleKind.startswith("FilledSurface"):
        from . import fillpatch
        if fillpatch.in_body(obj) or not obj.Merge or not fillpatch.found(obj, "merges"):
            return
        names = [s.Name for s, _ in sf.elements(obj, "Boundary")]
    elif obj.SWStyleKind.startswith("ReplaceFace"):
        from . import replaceface
        names = [s.Name for s in replaceface.taken_in(obj)]
    else:
        names = [s.Name for s, _ in sf.elements(obj, "Edges" if hasattr(obj, "Edges") else "Items")]
    for name in dict.fromkeys(names):
        let_go(obj, name)


def _set_shown(source, on):
    try:
        if source.ViewObject is not None and source.ViewObject.Visibility != on:
            source.ViewObject.Visibility = on
    except Exception as _fw_err:
        _fw_log("surfacefeatures.py:shown", _fw_err)


# --------------------------------------------------------------------------- Extend Surface
def _outward(face, edge):
    """The direction, in the face, pointing from the edge's middle away from the face."""
    return _out_at(face, edge, (edge.FirstParameter + edge.LastParameter) / 2.0)


def _side(face, edge):
    """Which parameter side (0: u min, 1: u max, 2: v min, 3: v max) of an untrimmed face the edge is on."""
    u0, u1, v0, v1 = face.ParameterRange
    u, v = face.Surface.parameter(edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2.0))
    gaps = [abs(u - u0) / max(u1 - u0, 1e-12), abs(u - u1) / max(u1 - u0, 1e-12),
            abs(v - v0) / max(v1 - v0, 1e-12), abs(v - v1) / max(v1 - v0, 1e-12)]
    best = min(range(4), key=lambda k: gaps[k])
    return best if gaps[best] < 1e-3 else None


def _param_reach(face, side, distance):
    """How far past its side (0: u min, 1: u max, 2: v min, 3: v max) the face's parameter goes for the
    surface to run on by distance, measured on the surface across the middle. The surface's own pace at the
    edge counts, not its average: a loft with tangency at its ends runs slowly there, and the average gave
    a third of the length (Nozzle video N5: 3.5 mm for 10)."""
    u0, u1, v0, v1 = face.ParameterRange
    surface = face.Surface
    if side < 2:
        end, sign, span = (u0, -1.0, u1 - u0) if side == 0 else (u1, 1.0, u1 - u0)
        at = lambda t: surface.value(end + sign * t, (v0 + v1) / 2.0)
    else:
        end, sign, span = (v0, -1.0, v1 - v0) if side == 2 else (v1, 1.0, v1 - v0)
        at = lambda t: surface.value((u0 + u1) / 2.0, end + sign * t)

    def run(t, n=48):
        pts = [at(t * k / n) for k in range(n + 1)]
        return sum((pts[k + 1] - pts[k]).Length for k in range(n))
    h = span * 1e-4
    t = distance * h / max(run(h, 1), 1e-12)        # the pace at the edge
    for _ in range(8):
        got = run(t)
        if got <= 1e-12:
            break
        if abs(got - distance) < distance * 1e-4:
            break
        t *= distance / got
    return t


def _goes_round(face):
    """A round face (a tube's, a cone's, a ball's) that reaches all round and has no holes or cut edges."""
    if isinstance(face.Surface, (Part.Plane, Part.BSplineSurface, Part.BezierSurface)) or len(face.Edges) > 3:
        return False
    try:
        whole = face.Surface.toShape(*face.ParameterRange)
        return abs(whole.Area - face.Area) < 1e-6 * face.Area
    except Exception:
        return False


def _past_tip(surface, v0, v1):
    """True when a cone or a ball would be carried on past its tip."""
    if isinstance(surface, Part.Sphere):
        return v0 < -math.pi / 2 - 1e-9 or v1 > math.pi / 2 + 1e-9
    if isinstance(surface, Part.Cone):
        return min(surface.Radius + v * math.sin(surface.SemiAngle) for v in (v0, v1)) < 1e-6
    return False


def _same_surface(face, edges, distance, rims=False):
    """The face grown on its own surface past the given edges, or None when it cannot be."""
    if (len(face.Edges) != 4 and not (rims and _goes_round(face))) or isinstance(face.Surface, Part.Plane):
        return None
    u0, u1, v0, v1 = face.ParameterRange
    grow = [0.0, 0.0, 0.0, 0.0]
    for edge in edges:
        side = _side(face, edge)
        if side is None:
            return None
        spline = isinstance(face.Surface, (Part.BSplineSurface, Part.BezierSurface))
        grow[side] = 1.0 if spline else _param_reach(face, side, distance)
    if isinstance(face.Surface, (Part.BSplineSurface, Part.BezierSurface)):
        # a spline's own polynomial runs wild past its ends: grown on its curvature instead
        try:
            sides = [k for k in range(4) if grow[k] > 0]
            return _spline_grown(face, sides, distance)
        except Exception as _fw_err:
            _fw_log("surfacefeatures.spline_grow", _fw_err)
            return None
    for closes, span, more in ((face.Surface.isUPeriodic, u1 - u0, grow[0] + grow[1]),
                               (face.Surface.isVPeriodic, v1 - v0, grow[2] + grow[3])):
        if more and closes() and span + more > 6.283:
            raise RuntimeError("The surface would run all the way round into itself. Use a shorter distance")
    if rims and _past_tip(face.Surface, v0 - grow[2], v1 + grow[3]):
        raise RuntimeError(TOO_FAR)
    try:
        surface = face.Surface      # a B-spline cannot grow past its own knots: then None (linear)
        return surface.toShape(u0 - grow[0], u1 + grow[1], v0 - grow[2], v1 + grow[3])
    except Exception:
        return None


def _arc_on(p0, d1, d2, s):
    """The point at arc length s from p0 along the curve's circle of curvature (d1, d2: its first and second
    derivatives there): the surface goes on as it bends at the edge, curvature continuous. After a quarter turn it
    goes straight on, so that it never curls round into itself."""
    speed = d1.Length
    t = d1 * (1.0 / speed)
    k = (d2 - t * d2.dot(t)) * (1.0 / (speed * speed))
    kappa = k.Length
    if kappa < 1e-9:
        return p0 + t * s
    n = k * (1.0 / kappa)
    turn = min(kappa * s, math.pi / 2.0)
    rest = s - turn / kappa
    return p0 + t * (math.sin(turn) / kappa + math.cos(turn) * rest) + n * ((1.0 - math.cos(turn)) / kappa + math.sin(turn) * rest)


def _spline_grown(face, sides, distance, n=24):
    """A spline face grown by distance past the sides given (0: u min, 1: u max, 2: v min, 3: v max), one face: past an
    edge every row runs on along its circle of curvature there. One spline through it all, on the face's own
    parameters and knots. (Fitted freely it ran wild between its points: a 465 mm2 face grew to 5e9.)"""
    from .boundaryhold import _spline
    surf = face.Surface if isinstance(face.Surface, Part.BSplineSurface) else face.Surface.toBSpline()
    lo, hi = {}, {}
    lo["u"], hi["u"], lo["v"], hi["v"] = face.ParameterRange

    def slopes(axis, u, v):
        return (surf.getDN(u, v, 1, 0), surf.getDN(u, v, 2, 0)) if axis == "u" else \
               (surf.getDN(u, v, 0, 1), surf.getDN(u, v, 0, 2))

    def lines(axis, low, high):
        """The parameters to go through, and how far past the face's own they go."""
        a, b = lo[axis], hi[axis]
        knots = surf.getUKnots() if axis == "u" else surf.getVKnots()
        own = sorted(set([a, b] + [k for k in knots if a < k < b]))
        out = []
        for p, q in zip(own, own[1:]):
            m = max(2, int(round(n * (q - p) / (b - a))))
            out += [p + (q - p) * i / m for i in range(m)]
        out.append(b)
        other = "v" if axis == "u" else "u"
        reach = []
        for t, on in ((a, low), (b, high)):
            pace = [slopes(axis, *((t, w) if axis == "u" else (w, t)))[0].Length for w in
                    (lo[other] + (hi[other] - lo[other]) * k / 8.0 for k in range(9))]
            reach.append(distance / max(sum(pace) / len(pace), 1e-9) if on else 0.0)
        steps = [k / 8.0 for k in range(1, 9)]
        return ([a - reach[0] * s for s in reversed(steps)] if low else []) + out + \
               ([b + reach[1] * s for s in steps] if high else []), reach

    us, ru = lines("u", 0 in sides, 1 in sides)
    vs, rv = lines("v", 2 in sides, 3 in sides)

    def past(axis, t, reach, u, v):
        """The way from the edge's point (u, v) to the point t past it: its own pace at the edge, distance at the end."""
        a, b = lo[axis], hi[axis]
        d1, d2 = slopes(axis, u, v)
        if t < a:
            x, d1, whole = a - t, d1 * -1.0, reach[0]
        else:
            x, whole = t - b, reach[1]
        pace = min(d1.Length * whole, 2.0 * distance)
        s = x / whole
        return _arc_on(App.Vector(), d1, d2, pace * s + (distance - pace) * s * s)

    def sheet(u, v):
        uu, vv = min(max(u, lo["u"]), hi["u"]), min(max(v, lo["v"]), hi["v"])
        p = surf.value(uu, vv)
        if abs(u - uu) > 1e-12:
            p = p + past("u", u, ru, uu, vv)
        if abs(v - vv) > 1e-12:
            p = p + past("v", v, rv, uu, vv)
        return p
    out = _spline(sheet, us, vs).toShape()
    return out if out.isValid() else None


def _same_edge(a, b):
    return a.isSame(b) or (abs(a.Length - b.Length) < 1e-7 and a.CenterOfMass.distanceToPoint(b.CenterOfMass) < 1e-7)


def _owners(faces, edge):
    """Every face the edge borders (Alternate Face picks the second)."""
    return [f for f in faces if any(_same_edge(edge, e) for e in f.Edges)]


def edge_settings(obj):
    """Filled Surface per-edge settings {row: {"control": ..., "alternate": bool}} (rows of Patch Boundary)."""
    import json
    try:
        return json.loads(getattr(obj, "EdgeSettings", "") or "{}")
    except Exception:
        return {}


def set_edge_setting(obj, row, **values):
    import json
    if "EdgeSettings" not in obj.PropertiesList:
        obj.addProperty("App::PropertyString", "EdgeSettings", "Filled Surface", "Per-edge curvature control")
        obj.setEditorMode("EdgeSettings", 2)
    data = edge_settings(obj)
    data.setdefault(str(row), {}).update(values)
    obj.EdgeSettings = json.dumps(data)
    obj.touch()


def _owner(faces, edge):
    for face in faces:
        if any(edge.isSame(e) or (abs(e.Length - edge.Length) < 1e-7 and
                                  e.CenterOfMass.distanceToPoint(edge.CenterOfMass) < 1e-7) for e in face.Edges):
            return face
    return None


def follow_rims(obj):
    """Round and curved edges grow outward all along (hidden FwRims). An older version pushed the whole edge in one
    direction, so that a disk did not grow at all: what it made keeps its shape until it is edited."""
    if not hasattr(obj, "FwRims"):
        obj.addProperty("App::PropertyBool", "FwRims", "SWStyle", "", 4)
        obj.FwRims = True


def _ways_out(face, edge, params):
    """At each parameter of the edge the direction in the face, square to the edge, away from the face."""
    def across(t):
        d = face.normalAt(*face.Surface.parameter(edge.valueAt(t))).cross(edge.tangentAt(t))
        return d.normalize()
    mid = (edge.FirstParameter + edge.LastParameter) / 2.0
    sign = 1.0 if across(mid).dot(_out_at(face, edge, mid)) > 0 else -1.0
    return [across(t) * sign for t in params]


def _spread(edge, count):
    a, b = edge.FirstParameter, edge.LastParameter
    return [a + (b - a) * k / (count - 1.0) for k in range(count)]


def _one_way(outs):
    return all((d - outs[0]).Length < 1e-6 for d in outs)


TOO_FAR = "The surface would run into itself. Use a shorter distance"


def _strip(face, edge, d):
    """What the face gets past the edge: straight on by d, square to the edge all along it."""
    params = _spread(edge, 17)
    outs = _ways_out(face, edge, params)
    if _one_way(outs):
        return edge.extrude(_outward(face, edge) * d).Faces
    flat = isinstance(face.Surface, Part.Plane)
    points = [edge.valueAt(t) for t in params]
    closed = edge.isClosed()
    if isinstance(edge.Curve, Part.Circle):
        axis, centre = App.Vector(edge.Curve.Axis).normalize(), edge.Curve.Center
        rays = [(p - centre).normalize() for p in points]
        out, up = outs[0].dot(rays[0]), outs[0].dot(axis)
        if all(abs(o.dot(r) - out) < 1e-6 and abs(o.dot(axis) - up) < 1e-6 for o, r in zip(outs, rays)):
            if edge.Curve.Radius + out * d < 1e-6 * edge.Curve.Radius:
                raise RuntimeError(TOO_FAR)
            if not flat:            # a cone: the line across the edge taken round
                line = Part.makeLine(points[0], points[0] + outs[0] * d)
                return line.revolve(centre, axis, math.degrees(edge.LastParameter - edge.FirstParameter)).Faces
            if closed:
                far = Part.Circle(centre, axis, edge.Curve.Radius + out * d).toShape()
            else:
                far = Part.Arc(*[points[k] + outs[k] * d for k in (0, 8, 16)]).toShape()
            return _between(edge, far, closed)
    count = 65
    while True:
        params = _spread(edge, count)
        points = [edge.valueAt(t) for t in params]
        ends = [p + o * d for p, o in zip(points, _ways_out(face, edge, params))]
        if any((ends[k + 1] - ends[k]).dot(points[k + 1] - points[k]) <= 0 for k in range(count - 1)):
            raise RuntimeError(TOO_FAR)
        curve = Part.BSplineCurve()
        if closed:
            curve.interpolate(Points=ends[:-1], Parameters=params, PeriodicFlag=True)
        else:
            curve.interpolate(Points=ends, Parameters=params)
        between = [(a + b) / 2.0 for a, b in zip(params, params[1:])]
        off = max((curve.value(t) - edge.valueAt(t) - o * d).Length for t, o in zip(between, _ways_out(face, edge, between)))
        if off < 1e-5 or count > 1000:
            break
        count = 2 * count - 1
    if flat:
        # the two arms of a C: each side grows into the other one
        if any(edge.distToShape(Part.Vertex(p))[0] < 0.999 * d for p in ends[::count // 64]):
            raise RuntimeError(TOO_FAR)
        return _between(edge, curve.toShape(), closed)
    return Part.makeRuledSurface(edge, curve.toShape()).Faces


def _once(face, strips):
    """Flat strips without the parts that lie on each other or on the face: two sides of a gap, extended by more than
    half of it, made a surface that was there twice in the middle."""
    try:
        whole = (strips[0].fuse(strips[1:]) if len(strips) > 1 else strips[0]).cut(face)
        if sum(f.Area for f in strips) - whole.Area < 1e-6 * whole.Area:
            return strips
        return tidy(whole).Faces
    except Exception as _fw_err:
        _fw_log("surfacefeatures.once", _fw_err)
        return strips


def _between(edge, far, closed):
    """The flat face between an edge and the curve beside it."""
    if closed:
        return Part.makeFace([Part.Wire(edge), Part.Wire(far)], "Part::FaceMakerBullseye").Faces
    a, b = edge.valueAt(edge.FirstParameter), edge.valueAt(edge.LastParameter)
    c, d = far.valueAt(far.FirstParameter), far.valueAt(far.LastParameter)
    if a.distanceToPoint(c) + b.distanceToPoint(d) > a.distanceToPoint(d) + b.distanceToPoint(c):
        c, d = d, c
    return [Part.Face(Part.Wire(Part.sortEdges([edge, Part.makeLine(b, d), far, Part.makeLine(a, c)])[0]))]


def _reach(obj, face, edge):
    """How far the edge goes out for Up To Point: along the face's way out at the edge's middle, to the point (its
    distance ahead). A curved edge goes out by the point's distance from its nearest spot."""
    mid = edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2.0)
    out = _outward(face, edge)
    target = sf.elements(obj, "UpTo")
    if not target:
        raise RuntimeError("Pick the point to extend up to")
    shape = target[0][1]
    p = shape.Vertexes[0].Point if shape.Vertexes else shape.BoundBox.Center
    if hasattr(obj, "FwRims") and not _one_way(_ways_out(face, edge, _spread(edge, 17))):
        mid = edge.distToShape(Part.Vertex(p))[1][0][0]
        out = _ways_out(face, edge, [edge.Curve.parameter(mid)])[0]
    d = (p - mid).dot(out)
    if d <= 1e-7:
        raise RuntimeError("The point must be beyond the edges")
    return d


ENDLESS = 1e9       # mm; the face of a reference plane is larger than this


def _up_to_tool(target, near):
    """The face or surface to extend up to, a flat one carried on past its own edges."""
    if len(target.Faces) == 1 and isinstance(target.Faces[0].Surface, Part.Plane):
        plane = target.Faces[0].Surface
        middle = near.BoundBox.Center
        away = (middle - plane.Position).dot(plane.Axis)
        foot = middle - plane.Axis * away
        if target.BoundBox.DiagonalLength < ENDLESS:
            box = App.BoundBox(target.BoundBox)
            box.add(near.BoundBox)
            size = box.DiagonalLength * 2.0 + 10.0
        else:       # a reference plane has no edges: as far as a surface that leans towards it can need
            size = (near.BoundBox.DiagonalLength + abs(away)) * 20.0 + 10.0
        return Part.Plane(foot, plane.Axis).toShape(-size, size, -size, size)
    return target


def _up_to_start(face, edges, tool):
    """(how far to extend first, the most to try) before the surface to go up to cuts it: the farthest point where a
    line on from the edges meets it. One line that runs nearly along that surface does not set the first try."""
    size = max(tool.BoundBox.DiagonalLength, face.BoundBox.DiagonalLength, 1.0) * 10
    far, near = [], []
    for edge in edges:
        a, b = edge.FirstParameter, edge.LastParameter
        for k in range(9):
            t = a + (b - a) * (0.001 + 0.998 * k / 8.0)
            p = edge.valueAt(t)
            near.append(tool.distToShape(Part.Vertex(p))[0])
            ray = Part.LineSegment(p, p + _out_at(face, edge, t) * size).toShape()
            dist, pairs, _info = ray.distToShape(tool)
            if dist < 1e-4:
                far.append(min((q - p).Length for q, _on in pairs))     # a round target is met twice
    if max(near) <= 1e-7:
        raise RuntimeError("The surface must be beyond the edges")
    if not far or max(far) <= 1e-7:
        far = near
    return min(max(far), 3.0 * max(sorted(far)[len(far) // 2], 1e-3)), max(far)


def _stop_at(shape, faces, tool, distance):
    """The extended surface cut off where it meets tool: the part of it with the faces it grew from. None when it
    does not reach across (or tool is behind the edges)."""
    from . import trimsurface
    # the far edges of the part added: when one of them is still there, tool did not cut all the way across
    ends = [e for e in shape.Edges if all(
        min(f.distToShape(Part.Vertex(e.valueAt(e.FirstParameter + (e.LastParameter - e.FirstParameter) * k)))[0]
            for f in faces) > 0.2 * distance for k in (0.02, 0.5, 0.98))]
    # a spline surface is fitted again when it is extended: within 0.001 mm of the one it grew from
    points = [p for own in faces for p in _points_inside(own)]
    kept = []
    for piece in trimsurface.split([shape], [tool]):
        if any(f.distToShape(Part.Vertex(p))[0] < 5e-3 for p in points for f in piece):
            kept.extend(piece)
    if not kept:
        return None
    for e in ends:
        for k in (0.02, 0.25, 0.5, 0.75, 0.98):
            p = Part.Vertex(e.valueAt(e.FirstParameter + (e.LastParameter - e.FirstParameter) * k))
            if min(f.distToShape(p)[0] for f in kept) < 1e-5:
                return None
    return kept


def _points_inside(face, n=6):
    """Points spread over the face, none on its edges."""
    u0, u1, v0, v1 = face.ParameterRange
    out = []
    for i in range(n):
        for j in range(n):
            p = face.Surface.value(u0 + (u1 - u0) * (i + 0.5) / n, v0 + (v1 - v0) * (j + 0.5) / n)
            if face.isInside(p, 1e-6, False):
                out.append(p)
    return out or [face.CenterOfMass]


def _one_plane_face(face, merged):
    """The coplanar faces of merged (a plane grown by strips and corners) as one face: its free
    edges make the outline; None when the plane has holes or the outline is not one loop."""
    try:
        if len(face.Wires) != 1:
            return None
        counts = {}
        for f in merged.Faces:
            for e in f.Edges:
                key = None
                for k in counts:
                    if counts[k][0].isSame(e) or (counts[k][0].Length - e.Length < 1e-7 and counts[k][0].CenterOfMass.distanceToPoint(e.CenterOfMass) < 1e-7):
                        key = k
                        break
                if key is None:
                    counts[len(counts)] = [e, 1]
                else:
                    counts[key][1] += 1
        free = [v[0] for v in counts.values() if v[1] == 1]
        wires = Part.sortEdges(free)
        if len(wires) != 1:
            return None
        wire = Part.Wire(wires[0])
        grown = Part.Face(wire)
        if not grown.isValid() or abs(grown.Area - merged.Area) > 1e-6 * max(1.0, merged.Area):
            return None
        if grown.normalAt(0, 0).dot(face.normalAt(0, 0)) < 0:
            grown.reverse()
        return grown
    except Exception as _fw_err:
        _fw_log("surfacefeatures.one_plane_face", _fw_err)
        return None


def _plane_corners(face, edges, d, rims=False):
    """The corner patches where two extended edges of a plane meet, so the plane grows as one face
    (a rectangle extended on all four edges is a bigger rectangle, corners included). rims: at the end of a curved
    edge too, which goes straight on there."""
    out = []
    for i, e1 in enumerate(edges):
        for e2 in edges[i + 1:]:
            shared = [a.Point for a in e1.Vertexes for b in e2.Vertexes if a.Point.distanceToPoint(b.Point) < 1e-7]
            lines = e1.Curve.__class__.__name__ == "Line" and e2.Curve.__class__.__name__ == "Line"
            if not shared or not (lines or rims):
                continue
            for v in shared[:1] if lines else shared:
                if lines:
                    o1, o2 = _outward(face, e1), _outward(face, e2)
                else:
                    o1, o2 = [_ways_out(face, e, [min((e.FirstParameter, e.LastParameter), key=lambda t: e.valueAt(
                        t).distanceToPoint(v))])[0] for e in (e1, e2)]
                det = 1.0 - o1.dot(o2) ** 2
                if det < 1e-9:
                    continue
                # the point p with p.o1 = d and p.o2 = d
                a = d * (1.0 - o1.dot(o2)) / det
                p = v + o1 * a + o2 * a
                try:
                    out.append(Part.Face(Part.makePolygon([v, v + o1 * d, p, v + o2 * d, v])))
                except Exception as _fw_err:
                    _fw_log("surfacefeatures.plane_corner", _fw_err)
    return out


def _extend(obj, base):
    picked = sf.elements(obj, "Edges")
    if not picked:
        return None, None
    distance = float(obj.Distance)
    condition = getattr(obj, "EndCondition", "Distance")
    if condition == "Distance" and distance <= 0:
        raise RuntimeError("The distance must be more than 0")
    faces = _source_faces(obj, "Edges")
    if hasattr(obj, "FwRims"):      # an older feature keeps what it was saved as
        # (a picked face of a solid has no free edge: OK says so already)
        for source, element in picked:
            if element.ShapeType == "Edge" and any(_owner(solid.Faces, element) is not None
                                                   for solid in ownframe.shape(source, obj).Solids):
                raise RuntimeError("Extend Surface makes surfaces bigger: pick an edge of a surface. "
                                   "The edge picked belongs to a solid.")
    by_face = {}
    for _, edge in picked:
        if edge.ShapeType == "Face":
            # SolidWorks: a picked face extends across all its outer edges
            index = next((i for i, f in enumerate(faces) if f.isSame(edge) or (
                abs(f.Area - edge.Area) < 1e-7 and f.CenterOfMass.distanceToPoint(edge.CenterOfMass) < 1e-7)), None)
            if index is None:
                raise RuntimeError("Pick edges or faces of a surface")
            own = faces[index]
            others = [f for i, f in enumerate(faces) if i != index]
            free = [e for e in own.OuterWire.Edges if not any(_owner([o], e) for o in others)]
            by_face.setdefault(index, []).extend(free)
            continue
        if edge.ShapeType != "Edge":
            continue
        owner = _owner(faces, edge)
        if owner is None:
            raise RuntimeError("Pick edges of a surface")
        by_face.setdefault(faces.index(owner), []).append(edge)
    by_face = {k: v for k, v in by_face.items() if v}
    if not by_face:
        return None, None
    if condition == "Up To Surface":
        shape = _extend_up_to(obj, faces, by_face)
    else:
        shape = _extended(obj, faces, by_face, condition, distance)
    before = sum(f.Area for f in faces)
    if hasattr(obj, "FwRims") and shape.Area - before < 1e-6 * before:
        raise RuntimeError("The surface cannot be made bigger past these edges")
    _take(obj, "Edges")
    return shape, None


def _extend_up_to(obj, faces, by_face):
    """Up To Surface: every point of the edges goes on to the surface (it went one distance, from the middle of the
    edge, so against a tilted or curved surface it stopped short on one side and ran through it on the other)."""
    target = sf.elements(obj, "UpTo")
    if not target:
        raise RuntimeError("Pick the surface to extend up to")
    target = target[0][1]
    if not target.Faces:
        raise RuntimeError("Pick a surface or a face to extend up to")
    near = Part.makeCompound(faces)
    tool = _up_to_tool(target, near)
    starts = [_up_to_start(faces[i], es, tool) for i, es in by_face.items()]
    distance, most = max(a for a, _b in starts) * 1.05, max(b for _a, b in starts) * 5.0
    for _try in range(9):
        try:
            grown = _extended(obj, faces, by_face, "Distance", distance)
            kept = _stop_at(grown, [faces[i] for i in by_face], tool, distance)
        except Exception as _fw_err:
            _fw_log("surfacefeatures.up_to", _fw_err)
            kept = None
        if kept is not None:
            return kept[0] if len(kept) == 1 else _sew(kept)
        if distance >= most:
            break
        distance = min(distance * 1.6, most)
    raise RuntimeError("The surface to extend up to is not ahead of the edges, or does not reach all the way across")


def _extended(obj, faces, by_face, condition, distance):
    rims = hasattr(obj, "FwRims")
    result = list(faces)
    added = []
    for index, edges in by_face.items():
        face = faces[index]
        if condition != "Distance":
            distance = max(_reach(obj, face, e) for e in edges)
        grown = _same_surface(face, edges, distance, rims) if obj.Type == "Same surface" else None
        if grown is not None:
            result[index] = grown
            continue
        strips = []
        for edge in edges:
            d = _reach(obj, face, edge) if condition != "Distance" else distance
            strips.extend(_strip(face, edge, d) if rims else edge.extrude(_outward(face, edge) * d).Faces)
        if rims and strips and isinstance(face.Surface, Part.Plane) and obj.Type == "Linear":
            strips = _once(face, strips)
        if obj.Type == "Same surface" and isinstance(face.Surface, Part.Plane) and strips:
            # a plane grows on its own plane: one face, as SolidWorks gives
            try:
                if condition == "Distance":
                    strips = strips + _plane_corners(face, edges, distance, rims)
                merged = tidy(face.fuse(strips))
                if len(merged.Faces) == 1 and merged.Faces[0].isValid():
                    result[index] = merged.Faces[0]
                    continue
                one = _one_plane_face(face, merged)
                if one is not None:
                    result[index] = one
                    continue
            except Exception as _fw_err:
                _fw_log("surfacefeatures.extend_plane", _fw_err)
        added.extend(strips)
    return _sew(result + added)


class ExtendPanel(sf.Panel):
    def __init__(self, obj):
        super().__init__(obj)
        if not hasattr(obj, "FwRims"):      # made by an older version: worked out the present way from now on
            follow_rims(obj)
            obj.touch()
            self._changed()


def _extend_needs(obj):
    """What is said instead of an OK that would leave an empty feature."""
    if obj.Edges and obj.Shape.isNull() and "Invalid" not in obj.State:
        return "No edge of the picked face is free: each one meets another face. Pick an edge or a face of a surface."
    return None


EXTEND = sf.Spec(
    "SWStyle_ExtendSurface", "Extend Surface", "Surface-Extend", "Makes a surface bigger past its edges.",
    "SURFACES_EXTEND_SURFACE", "Surface_ExtendFace",
    # SolidWorks 2024: three groups, Edges/Faces to Extend, End Condition and Extension Type
    [Field("Edges", "pick", "Edges/Faces to Extend", tip="Edges or faces of a surface", what=("Edge", "Face"), many=True,
           box="Edges/Faces to Extend"),
     Field("EndCondition", "radio", "End Condition", "Distance", tip="End Condition",
           values=["Distance", "Up To Point", "Up To Surface"], box="End Condition"),
     Field("Distance", "length", "Distance", 10.0, shown=lambda o: getattr(o, "EndCondition", "Distance") == "Distance",
           box="End Condition"),
     Field("UpTo", "pick", "Point or surface to extend up to", what=("Vertex", "Face", ""), optional=True,
           shown=lambda o: getattr(o, "EndCondition", "Distance") != "Distance", box="End Condition"),
     Field("Type", "radio", "Extension Type", "Same surface", tip="Extension Type", values=["Same surface", "Linear"],
           box="Extension Type")],
    _extend, needs_body=False, panel=ExtendPanel)
EXTEND.need = _extend_needs


# --------------------------------------------------------------------------- Filled Surface
def _out_at(face, edge, t):
    """At parameter t of the edge: the direction in the face, square to the edge, pointing away
    from the face (the way the face would carry on past the edge)."""
    p = edge.valueAt(t)
    tangent = edge.tangentAt(t)
    u, v = face.Surface.parameter(p)
    side = face.normalAt(u, v).cross(tangent)
    side.normalize()
    step = edge.Length * 1e-3 + 1e-4

    def on(way):
        # the probe is put back on the surface: beside a bent face it stands off it, and was never "inside".
        # Past the end of a surface that stops at the edge it comes back to the edge: that is off the face
        probe = p + way * step
        q = face.Surface.value(*face.Surface.parameter(probe))
        return q.distanceToPoint(probe) < 0.5 * step and face.isInside(q, 1e-6, True)
    if not on(side):
        return side
    return side * -1


def _carry_on_points(edges, owners, size):
    """Curvature: points a short way past each boundary edge on the neighbour face's own surface,
    so the patch keeps bending the way that face bends (the filler's own G2 mode does nothing)."""
    out = []
    for edge, face in zip(edges, owners):
        if face is None:
            continue
        n = max(6, int(edge.Length / max(size / 10.0, 1e-6)))
        for i in range(n):
            t = edge.FirstParameter + (edge.LastParameter - edge.FirstParameter) * (i + 0.5) / float(n)
            p = edge.valueAt(t)
            try:
                guess = p + _out_at(face, edge, t) * (size * 0.08)
                u, v = face.Surface.parameter(guess)
                q = face.Surface.value(u, v)
            except Exception:
                continue
            if (q - p).Length > size * 0.02 and not face.isInside(q, size * 1e-4, True):
                out.append(q)       # a point back on the face itself (a surface that ends at the edge) is no carry-on
    return out


def _whole_loop(edges, faces):
    """A picked part of a face's loop (a round hole a trim split into two edges) stands for the whole loop, as
    SolidWorks' Patch Boundary takes the hole's edge: the loop's edges in order. Else the edges as picked."""
    try:
        if Part.Wire(Part.__sortEdges__(list(edges))).isClosed():
            return edges
    except Exception:
        pass
    for f in faces:
        for w in f.Wires:
            we = w.OrderedEdges
            if all(any(_same_edge(e, x) for x in we) for e in edges) and w.isClosed():
                return we
    return edges


def _close_gaps(edges, tol=1e-6):
    """Fix up boundary: straight lines across the gaps between the picked edges' ends."""
    try:
        return Part.Wire(Part.__sortEdges__(edges)).OrderedEdges
    except Exception as _fw_err:
        _fw_log("surfacefeatures.py:340", _fw_err)
    ends = [(e, e.Vertexes[0].Point, e.Vertexes[-1].Point) for e in edges]
    chain = [ends.pop(0)]
    out = [chain[0][0]]
    tip = chain[0][2]
    start = chain[0][1]
    while ends:
        k, flip = min(((i, f) for i in range(len(ends)) for f in (0, 1)),
                      key=lambda x: (ends[x[0]][1 + x[1]] - tip).Length)
        e, a, b = ends.pop(k)
        if flip:
            a, b = b, a
        if (a - tip).Length > tol:
            out.append(Part.LineSegment(tip, a).toShape())
        out.append(e)
        tip = b
    if (start - tip).Length > tol:
        out.append(Part.LineSegment(tip, start).toShape())
    return out


LEVELS = {"Contact": 0, "Tangent": 1, "Curvature": 2}


# SolidWorks' Resolution control slider (Filled Surface > Options): coarse .. fine patch
RESOLUTION = {1: (3, 6, 1), 2: (3, 10, 2), 3: (3, 15, 3), 4: (3, 20, 3), 5: (3, 25, 4)}   # (Degree, NbPtsOnCur, NbIter)


def _carry_on(edge, face, t):
    """At edge parameter t: the direction across the edge leading off the face (its surface carried on)."""
    p = edge.valueAt(t)
    u, v = face.Surface.parameter(p)
    d = edge.tangentAt(t).cross(face.normalAt(u, v))
    if d.Length < 1e-9:
        return None
    d.normalize()
    size = max(edge.Length * 1e-3, 1e-4)
    if face.isInside(p + d * size, 1e-6, True):
        d = d * -1
    return d


def _bulge_point(edges, owners, levels, face):
    """A point to dome the patch out to, when the patch came back without the tangency the edges ask
    for (None when it holds it, or when the faces round the opening do not lean one way)."""
    off, aims, rim = 0.0, App.Vector(), []
    for e, f, lv in zip(edges, owners, levels):
        if not lv or f is None:
            continue
        for k in (0.25, 0.5, 0.75):
            t = e.FirstParameter + k * (e.LastParameter - e.FirstParameter)
            p = e.valueAt(t)
            try:
                uf, vf = f.Surface.parameter(p)
                up, vp = face.Surface.parameter(p)
                a, b = f.normalAt(uf, vf), face.normalAt(up, vp)
                off = max(off, min(a.getAngle(b), a.getAngle(b * -1)))
                d = _carry_on(e, f, t)
            except Exception:
                continue
            if d is not None:
                aims += d
                rim.append(p)
    if off < 0.09 or len(rim) < 3:      # within about 5 degrees: the patch holds the tangency
        return None
    aim = aims * (1.0 / len(rim))
    if aim.Length < 0.3:
        return None                     # the faces lean every way (a flat flange): no way to dome
    centre = sum(rim, App.Vector()) * (1.0 / len(rim))
    reach = sum((p - centre).Length for p in rim) / len(rim)
    return centre + App.Vector(aim).normalize() * (0.3 * reach)


def _points_along(edge, count):
    first, last = edge.FirstParameter, edge.LastParameter
    return [edge.valueAt(first + (last - first) * i / (count - 1.0)) for i in range(count)]


def _plate(edges, points, owners, levels, curves, resolution, light):
    """OpenCascade's plate through the boundary, the curves and the points, tangent to the owners of the edges whose
    level is not 0; None when it cannot make one. light: Optimize surface's lighter patch."""
    try:
        fill = Part.BRepOffsetAPI.MakeFilling()
        degree, points_on, iters = RESOLUTION.get(int(resolution or 3), RESOLUTION[3])
        if light:
            fill.setResolParam(Degree=min(degree, 3), NbPtsOnCur=max(6, points_on - 5), NbIter=1)
        else:
            fill.setResolParam(Degree=degree, NbPtsOnCur=points_on, NbIter=iters)
        for e, f, lv in zip(edges, owners, levels):
            if lv and f is not None:
                fill.add(next((x for x in f.Edges if _same_edge(x, e)), e), f, 1)   # the face's own edge has its pcurve
            else:
                fill.add(e, 0)
        # never give add() its last argument: see plate_face
        for p in [p for e in curves for p in _points_along(e, 41)] + list(points):
            fill.add(App.Vector(p))
        fill.build()
        face = fill.shape().Faces[0]
        if not face.isValid():
            face = face.copy()
            face.fix(1e-7, 1e-7, 1e-7)
        return face if face.isValid() and face.Area > 1e-9 else None
    except Exception as _fw_err:
        _fw_log("surfacefeatures.py:plate", _fw_err)
        return None


def plate_face(edges, points=(), owners=None, order="Contact", optimize=False, curves=(), resolution=3):
    """SolidWorks' Filled Surface: an N-sided patch through the boundary (and the constraint
    curves and points). Tangent and Curvature hold G1 / G2 to the face beside each edge; order is
    one control for every edge or a list, one per edge."""
    orders = list(order) if isinstance(order, (list, tuple)) else [order] * len(edges)
    levels = [LEVELS.get(o, 0) for o in orders] + [0] * max(0, len(edges) - len(orders))
    level = max(levels) if levels else 0
    owners = list(owners or [None] * len(edges))
    try:
        fill = Part.BRepOffsetAPI.MakeFilling()
        degree, points_on, iters = RESOLUTION.get(int(resolution or 3), RESOLUTION[3])
        if optimize:          # Optimize surface: a lighter patch at the same resolution
            fill.setResolParam(Degree=min(degree, 3), NbPtsOnCur=max(6, points_on - 5), NbIter=1)
        else:
            fill.setResolParam(Degree=degree, NbPtsOnCur=points_on, NbIter=iters)
        extra = []
        if level == 2:
            size = Part.Compound(list(edges)).BoundBox.DiagonalLength
            curving = [(e, f) for e, f, lv in zip(edges, owners, levels) if lv == 2]
            extra = _carry_on_points([e for e, _f in curving], [f for _e, f in curving], size)
        for e, f, lv in zip(edges, owners, levels):
            if lv and f is not None:
                own = [x for x in f.Edges if x.isSame(e) or (abs(x.Length - e.Length) < 1e-7 and
                       x.CenterOfMass.distanceToPoint(e.CenterOfMass) < 1e-7)]
                fill.add(own[0] if own else e, f, 1)   # the face's own edge carries its pcurve
            else:
                fill.add(e, 0)
        # Never give add() its last argument (IsBound): FreeCAD 26.3 then writes over Python's own True, and any
        # "if not f():" can go the wrong way for the rest of the session. Bound is the default. A constraint curve
        # is not bound, so it goes in as points along it (as close to the curve as the curve itself).
        for e in curves:
            for p in _points_along(e, 41):
                fill.add(p)
        for p in list(points) + extra:
            fill.add(App.Vector(p))
        fill.build()
        face = fill.shape().Faces[0]
        if not face.isValid():
            face = face.copy()
            face.fix(1e-7, 1e-7, 1e-7)     # a mixed G0 / G1 boundary can come back with a misoriented wire
        if level and not points and face.isValid():
            guide = _bulge_point(edges, owners, levels, face)
            if guide is not None:
                # OpenCascade's plate gives up the tangency where the faces round the opening carry on
                # steeply (a loft that leaves its end square, a cylinder's end): it comes back flat. A
                # point a little way on, where SolidWorks' patch domes out, lets it hold the tangency
                return plate_face(edges, [guide], owners, orders, optimize, curves, resolution)
        if face.isValid() and face.Area > 0:
            return face
    except Exception as _fw_err:
        _fw_log("surfacefeatures.py:407", _fw_err)
    if curves and points:
        # OpenCascade's plate can refuse a free constraint curve together with points (BRep_API: command not
        # done); SolidWorks takes both. The curve goes in as points along it, so the patch still passes through
        # the curve and the points
        along = [p for e in curves for p in _points_along(e, 13)]
        try:
            return plate_face(edges, list(points) + along, owners, order, optimize, (), resolution)
        except Exception as _fw_err:
            _fw_log("surfacefeatures.py:plate curve points", _fw_err)
    return Part.makeFilledFace(list(edges) + list(curves))


def _hole_loops(edges, faces):
    """A hole cut by Trim Surface can come out as two or three edges where SolidWorks gives one:
    a pick on part of a hole loop (and nothing that closes it) takes the whole loop."""
    try:
        if Part.Wire(Part.__sortEdges__(list(edges))).isClosed():
            return edges
    except Exception:
        pass
    out = list(edges)
    for f in faces:
        for w in f.Wires:
            if w.isSame(f.OuterWire):
                continue
            mine = [e for e in w.Edges if any(_same_edge(e, p) for p in edges)]
            if mine and len(mine) < len(w.Edges):
                out.extend(e for e in w.Edges if not any(_same_edge(e, p) for p in out))
    return out


def _filled(obj, base):
    picked = sf.elements(obj, "Boundary")
    if not picked:
        return None, None
    edges = [e for _, s in picked for e in (s.Edges if s.ShapeType != "Edge" else [s])]
    if getattr(obj, "FixUp", True):
        edges = _hole_loops(edges, _source_faces(obj, "Boundary"))
    points = [s.Point for _, s in sf.elements(obj, "Points") if s.ShapeType == "Vertex"]
    curves = []
    for source, s in sf.elements(obj, "Curves"):
        if s.ShapeType != "Vertex" and getattr(source, "TypeId", "") == "Sketcher::SketchObject":
            # a sketch's own points are not in its shape: read them from its geometry
            for g in source.Geometry:
                if type(g).__name__ == "Point":
                    points.append(ownframe.placement(source, obj).multVec(App.Vector(g.X, g.Y, g.Z)))
        if s.ShapeType == "Vertex":
            points.append(s.Point)
        else:
            # a sketch can hold a spline and points together: SolidWorks takes both. A point is a vertex that
            # is not on any of the sketch's edges
            curves.extend(s.Edges)
            for v in s.Vertexes:
                if not any(e.distToShape(v)[0] < 1e-6 for e in s.Edges):
                    points.append(v.Point)
    edges = _whole_loop(edges, _source_faces(obj, "Boundary"))
    if getattr(obj, "FixUp", True):
        edges = _close_gaps(edges)
    else:
        try:
            loop = Part.Wire(Part.__sortEdges__(edges))
        except Exception:
            loop = None
        if loop is None or not loop.isClosed():
            raise RuntimeError("The patch boundary is not closed: close the gaps or check Fix up boundary")
        edges = loop.OrderedEdges   # the filler needs the loop in order
    order = getattr(obj, "CurvatureControl", "Contact")
    neighbours = _source_faces(obj, "Boundary")
    per_edge = edge_settings(obj)
    orders, owners = [], []
    for e in edges:
        # the Patch Boundary row the edge came from (a gap closed by Fix up has none: Contact)
        k = next((i for i, (_o, p) in enumerate(picked) if any(_same_edge(q, e) for q in p.Edges)), None)
        own = per_edge.get(str(k), {}) if k is not None else {}
        orders.append(order if getattr(obj, "ApplyAll", True) or k is None else own.get("control", order))
        faces = _owners(neighbours, e)
        alt = k is not None and own.get("alternate", False) and len(faces) > 1
        owners.append(faces[1] if alt else (faces[0] if faces else None))
    order = orders

    light, fineness = getattr(obj, "Optimize", False), getattr(obj, "Resolution", 3)
    levels = [LEVELS.get(o, 0) if f is not None else 0 for o, f in zip(orders, owners)]
    from . import fillhold, fillpatch

    def plate(more, coarse, held):
        return _plate(edges, points + list(more), owners, held, curves, fineness, coarse)

    def patch(turn=False):
        return fillhold.patch(plate, edges, owners, levels, light, turn, not points and not curves)
    face, told = None, ""
    try:
        if getattr(obj, "HoldRule", 1) < 2 and not getattr(obj, "OtherSide", False):
            face = plate_face(edges, points, owners, order, light, curves, fineness)    # as older versions made it
        else:
            face, levels, told = patch()
    except Exception as _fw_err:
        _fw_log("surfacefeatures.py:filled", _fw_err)
    if face is None:
        try:
            face = Part.makeFilledFace(edges + curves)
        except Exception:
            raise RuntimeError("The patch boundary must be a closed loop of edges (Fix up boundary closes small gaps)")
    if face is None or face.isNull() or not face.isValid() or face.Area < 1e-6:
        raise RuntimeError("The patch boundary must be a closed loop of edges: pick every edge round the opening")
    dome = None if points or curves else fillpatch.domes(edges, face, levels)
    if dome is not None and getattr(obj, "OtherSide", False):
        face = fillpatch.other_side(edges, face, owners, dome, lambda: patch(True)[0])
    if getattr(obj, "Told", told) != told:
        obj.Told = told
    where = fillpatch.host(obj, picked, edges, base)
    beside = [] if where is not None else _surface_faces(obj, "Boundary")
    shape = face.reversed() if getattr(obj, "ReverseSurface", False) else face
    facts = dict(merges=where is not None or bool(beside), solid=where is not None, turns=dome is not None, closes=False)
    if obj.Merge and where is not None:
        fillpatch.note(obj, **facts)
        shape = fillpatch.patch_solid(where, face, getattr(obj, "ReverseSurface", False), obj, picked)
        if fillpatch.in_body(obj):
            return shape, None
    elif obj.Merge and beside:
        from . import boundarysurface
        shape = _sew(beside + [shape])
        facts["closes"] = boundarysurface.closes(shape)
        if obj.Solid and facts["closes"]:
            try:
                solid = boundarysurface.as_solid(shape)
                if solid.isValid() and solid.Volume > 0:
                    shape = solid
            except Exception as _fw_err:
                _fw_log("surfacefeatures.py:461", _fw_err)
    elif fillpatch.in_body(obj):
        fillpatch.note(obj, **facts)
        return base, shape          # Merge result cleared: OK takes the feature out of the body, a surface again
    fillpatch.note(obj, **facts)
    return shape, None


def fill_view(obj, before=False):
    """Merge result takes in the bodies the boundary is on: they are hidden, and show again when it is cleared.
    Called where the choice is made, inside its undo step (not from a rebuild, whose view changes Undo would not
    take back). before: whether Merge result was on until now."""
    from . import fillpatch
    if fillpatch.in_body(obj):
        return
    if obj.Merge and fillpatch.found(obj, "merges"):
        _hide_sources(obj, "Boundary")
    elif before and not obj.Merge:
        _show_sources(obj, "Boundary")


def _fill_found(what, also=""):
    """Whether the last build of a Filled Surface found that an option has something to do (or it is on already)."""
    def shown(obj):
        from . import fillpatch
        return bool(also and getattr(obj, also, False)) or fillpatch.found(obj, what)
    return shown


FILLED = sf.Spec(
    "SWStyle_FilledSurface", "Filled Surface", "Surface-Fill", "Fills a closed loop of edges with a patch.",
    "SURFACES_FILLED_SURFACE", "Surface_Filling",
    [Field("Boundary", "pick", "Patch Boundary", tip="Edges or a sketch that close a loop", what=("Edge", ""),
           many=True, box="Patch Boundary"),
     Field("AlternateFace", "button", "Alternate Face", box="Patch Boundary",
           tip="Tangent / Curvature to the other face at the picked edge"),
     Field("OtherSide", "bool", "Reverse surface", False, box="Patch Boundary", shown=_fill_found("turns", "OtherSide"),
           tip="The patch domes to the other side of its boundary (a boundary in one plane, held tangent)"),
     Field("CurvatureControl", "enum", "Edge settings:", "Contact", values=["Contact", "Tangent", "Curvature"],
           box="Patch Boundary",
           tip="How the patch meets the face beside the picked edge (every edge with Apply to all edges)"),
     Field("ApplyAll", "bool", "Apply to all edges", False, box="Patch Boundary",
           tip="One curvature control for every boundary edge; off: pick an edge in the list to set its own"),
     Field("Told", "info", "", "", box="Patch Boundary", shown=lambda o: bool(getattr(o, "Told", ""))),
     Field("Optimize", "bool", "Optimize surface", True, box="Patch Boundary"),
     # 1: the patch as versions before 0.5.5 made it (their parts keep it until an edge setting is changed); 2: fillhold
     Field("HoldRule", "int", "Patch rule", 2, low=1, high=2, legacy=1, shown=lambda o: False),
     Field("ShowPreview", "bool", "Show preview", True, box="Patch Boundary",
           tip="Show the patch while the PropertyManager is open"),
     # SolidWorks' boxes: Patch Boundary, Constraint Curves, Options, Resolution Control
     # look-audit AA4: SolidWorks has one Constraint Curves box, which takes sketched points as well as curves;
     # the separate Constraint Points box shows only for a part saved with points in it
     Field("Curves", "pick", "Constraint Curves", what=("Edge", "Vertex", ""), many=True, optional=True,
           box="Constraint Curves", tip="Curves or points the patch must pass through (sketched points or splines)"),
     Field("Points", "pick", "Constraint Points", what=("Vertex",), many=True, optional=True,
           box="Constraint Curves", shown=lambda o: bool(getattr(o, "Points", None))),
     # SolidWorks 2024 (Surfaces basics video, 16:30 to 19:00): Fix up boundary and Merge result start unticked;
     # each Filled Surface is its own body until Knit (or Merge result) joins it
     Field("FixUp", "bool", "Fix up boundary", False, box="Options"),
     Field("Merge", "bool", "Merge result", False, box="Options", shown=_fill_found("merges", "Merge"),
           tip="On the edges of a solid the patch takes the place of the faces it closes off; on the edges of "
               "surfaces it is knit to them"),
     Field("Solid", "bool", "Create solid", False, box="Options",
           shown=lambda o: o.Merge and _fill_found("closes")(o),
           tip="The merged surfaces close a volume: make it a solid"),
     Field("ReverseSurface", "bool", "Reverse direction", False, box="Options",
           tip="The patch faces the other way; merged with a solid, it takes the place of the faces on the other side"),
     Field("Resolution", "int", "Resolution control", 3, low=1, high=5, legacy=3, box="Resolution Control",
           shown=lambda o: not o.Optimize,
           tip="1 = coarse, light patch; 5 = fine patch that follows the boundary more closely")],
    _filled, needs_body=False, panel=None)

# Merge result on a body's own edges: the same feature standing in the body (fillpatch.move)
FILLED_IN_BODY = sf.Spec(FILLED.command, FILLED.title, FILLED.label, FILLED.tip, FILLED.icon, FILLED.pixmap,
                         FILLED.fields, _filled, refine=False)
FILLED_IN_BODY.internal = "FilledSurfaceInBody"
sf.SPECS[FILLED_IN_BODY.internal] = FILLED_IN_BODY
sf.SPECS[FILLED.internal] = FILLED


if Gui is not None:
    from PySide import QtWidgets as _Qw

    class FilledPanel(sf.Panel):
        """Filled Surface's PropertyManager: with Apply to all edges off, the edge picked in Patch
        Boundary takes its own Contact / Tangent / Curvature, and Alternate Face flips which face
        beside that edge the patch follows (SolidWorks). Each row shows its control."""

        def __init__(self, obj):
            self.row = None
            super().__init__(obj)
            form = self.form[0] if isinstance(self.form, list) else self.form
            form.setProperty("swstyle_pm_title", "Fill Surface")     # the PropertyManager's title (SW read 11-20)
            box = self.lists.get("Boundary")
            if box is not None:
                box.currentRowChanged.connect(self._row)
            try:
                self._edge_settings_rows()
            except Exception as error:
                App.Console.PrintLog("FreeCAD: Fill Surface rows: %r\n" % error)
            self.patch = None           # the patch drawn on its own, while the feature's shape is the whole part
            self.curv = None
            try:
                self._curvature_display()
            except Exception as error:
                App.Console.PrintLog("FreeCAD: Fill Surface curvature display: %r\n" % error)

        def _curvature_display(self):
            from . import curvdisplay
            page = _Qw.QWidget()
            page.setWindowTitle("Curvature Display")
            _Qw.QVBoxLayout(page)
            self.curv = curvdisplay.CurvatureDisplay(lambda: curvdisplay.shown(self.obj))
            self.curv.setTitle("")          # the group's title already says Curvature Display
            self.curv.setFlat(True)
            page.layout().addWidget(self.curv)
            self.form.append(page)

        def _fw_before_commit(self):
            """Merge result on a body's edges puts the feature into the body; cleared again, it stands beside it."""
            from . import fillpatch
            if fillpatch.body_for(self.obj) is None and not fillpatch.leaves_body(self.obj):
                return None
            was = self.obj.Document.Name, self.obj.Name
            try:
                new = fillpatch.move(self.obj, self._stop_display)
            except Exception as error:
                self.error.setText(str(error))
                self.error.setVisible(True)
                return False
            self.obj = new
            sf._made.discard(was)
            return None

        def _stop_display(self):
            if self.curv is not None:
                self.curv.close()
            self.curv = None

        def _close(self):
            self._stop_display()
            super()._close()

        def _edge_settings_rows(self):
            """filledge-1121: Patch Boundary reads as the Surfaces video shows it: "Edge settings:" on a
            row of its own, the Alternate Face button centred under it at its own width, then the combo
            across the full width (before: the label sat beside the combo, under a full-width button)."""
            combo, alt = self.widgets.get("CurvatureControl"), self.widgets.get("AlternateFace")
            lay = combo.parentWidget().layout() if combo is not None and combo.parentWidget() else None
            if alt is None or not isinstance(lay, _Qw.QFormLayout) or alt.parentWidget() is not combo.parentWidget():
                return
            label = lay.labelForField(combo)
            row = lay.getWidgetPosition(combo)[0]
            arow = lay.getWidgetPosition(alt)[0]
            if label is None or row < 0 or arow < 0 or arow > row:
                return
            lay.takeRow(row)
            lay.takeRow(arow)
            label.setObjectName("SWStyle_EdgeSettingsLabel")
            holder = _Qw.QWidget(combo.parentWidget())
            holder.setObjectName("SWStyle_AlternateFaceRow")
            line = _Qw.QHBoxLayout(holder)
            line.setContentsMargins(0, 0, 0, 0)
            line.addStretch(1)
            line.addWidget(alt)
            line.addStretch(1)
            alt.setMinimumWidth(max(alt.sizeHint().width() + 24, 120))
            alt.setSizePolicy(_Qw.QSizePolicy.Fixed, alt.sizePolicy().verticalPolicy())
            lay.insertRow(arow, label)
            lay.insertRow(arow + 1, holder)
            lay.insertRow(arow + 2, combo)
            for w in (label, holder, alt, combo):
                w.show()

        def _repick(self, act, *args):
            """Another boundary: which of its sides Merge result replaces is chosen anew."""
            was = self.obj.Boundary
            act(*args)
            if getattr(self.obj, "PatchSide", "") and self.obj.Boundary != was:
                self.obj.PatchSide = ""
                self.obj.touch()
                self.obj.Document.recompute()
                self._show()

        def _picked(self, *args):
            self._repick(super()._picked, *args)

        def remove_item(self, *args):
            self._repick(super().remove_item, *args)

        def clear_items(self, *args):
            self._repick(super().clear_items, *args)

        def _row(self, row):
            self.row = row if row >= 0 else None
            self._sync_combo()

        def _control(self, row):
            if getattr(self.obj, "ApplyAll", True) or row is None:
                return self.obj.CurvatureControl
            return edge_settings(self.obj).get(str(row), {}).get("control", self.obj.CurvatureControl)

        def _sync_combo(self):
            combo = self.widgets.get("CurvatureControl")
            if combo is not None:
                combo.blockSignals(True)
                combo.setCurrentText(self._control(self.row))
                combo.blockSignals(False)

        def _changed(self, *args):
            if self.busy:
                return
            combo = self.widgets["CurvatureControl"]
            apply_all = self.widgets["ApplyAll"].isChecked()
            merged = self.obj.Merge
            if any(value != getattr(self.obj, name) for name, value in (
                    ("ApplyAll", apply_all), ("OtherSide", self.widgets["OtherSide"].isChecked()),
                    ("Optimize", self.widgets["Optimize"].isChecked()),
                    ("Resolution", self.widgets["Resolution"].value()))) or \
                    combo.currentText() != self._control(None if apply_all else self.row):
                self._new_rule()
            if not apply_all and self.row is not None and combo.currentText() != self._control(self.row):
                set_edge_setting(self.obj, self.row, control=combo.currentText())
                combo.blockSignals(True)
                combo.setCurrentText(self.obj.CurvatureControl)   # the all-edges value stays as it was
                combo.blockSignals(False)
            super()._changed(*args)
            if not getattr(self, "_fw_closed", False):
                fill_view(self.obj, merged)

        def _new_rule(self):
            """A patch from an older version is built the present way once its edge settings are changed."""
            if self.obj.HoldRule < 2:
                rule = self.widgets["HoldRule"]
                rule.blockSignals(True)
                rule.setValue(2)
                rule.blockSignals(False)
                self.obj.HoldRule = 2

        def _run(self, field):
            if field.name != "AlternateFace":
                return super()._run(field)
            rows = [self.row] if self.row is not None else list(range(self.lists["Boundary"].count()))
            for row in rows:
                now = edge_settings(self.obj).get(str(row), {}).get("alternate", False)
                set_edge_setting(self.obj, row, alternate=not now)
            self._new_rule()
            self.obj.touch()
            self.obj.Document.recompute()
            self._preview()
            self._show()

        def _show(self):
            super()._show()
            box = self.lists.get("Boundary")
            if box is None:
                return
            box.blockSignals(True)
            settings = edge_settings(self.obj)
            for i in range(box.count()):
                item = box.item(i)
                tag = self._control(i) if not getattr(self.obj, "ApplyAll", True) else ""
                if settings.get(str(i), {}).get("alternate"):
                    tag = (tag + ", " if tag else "") + "alternate face"
                if tag:
                    item.setText("%s <%s>" % (item.text(), tag))
            if self.row is not None and self.row < box.count():
                box.setCurrentRow(self.row)
            box.blockSignals(False)
            self._sync_combo()

    FILLED.panel = FILLED_IN_BODY.panel = FilledPanel


# --------------------------------------------------------------------------- Surface Chamfer
def _chamfer(obj, base):
    picked = sf.elements(obj, "Items")
    if not picked:
        return None, None
    sources = {s.Name: s for s, _ in picked}
    if len(sources) != 1:
        raise RuntimeError("Pick edges of one surface body")
    source = list(sources.values())[0]
    shape = ownframe.shape(source, obj)
    edges = []
    for _, e in picked:
        found = [x for x in shape.Edges if x.isSame(e) or (abs(x.Length - e.Length) < 1e-7 and
                                                        x.CenterOfMass.distanceToPoint(e.CenterOfMass) < 1e-7)]
        if found:
            edges.append(found[0])
    d1 = float(obj.Distance)
    d2 = float(obj.Distance2) if obj.Type == "Distance distance" else d1
    if d1 <= 0 or d2 <= 0:
        raise RuntimeError("The chamfer distance must be more than 0")
    from . import arcfillet         # its guard: some of these go on for ever, or come out broken
    try:
        result = arcfillet.fitting_chamfer(shape, d1, d2, edges)
    except Exception:
        raise RuntimeError("The chamfer does not fit these edges")
    _take(obj, "Items")
    return result, None


CHAMFER = sf.Spec(
    "SWStyle_SurfaceChamfer", "Chamfer", "Surface-Chamfer", "Bevels edges where surfaces meet.",
    "SURFACES_CHAMFER", "Part_Chamfer",
    [Field("Items", "pick", "Items To Chamfer", tip="Edges between two faces of a surface body", what=("Edge",),
           many=True),
     Field("Type", "enum", "Chamfer Type", "Equal distance", values=["Equal distance", "Distance distance"]),
     Field("Distance", "length", "Distance", 2.0),
     Field("Distance2", "length", "Distance 2", 2.0, shown=lambda o: o.Type == "Distance distance")],
    _chamfer, needs_body=False)


# --------------------------------------------------------------------------- Flatten
def _unwrap(face, accuracy):
    """(flat face in the XY plane, map) for one face: map takes a 3D point on the face to its place on the flat."""
    if isinstance(face.Surface, Part.Plane):
        rot = App.Rotation(face.Surface.Axis, V(0, 0, 1))
        flat = face.copy()
        flat.Placement = App.Placement(V(), rot).multiply(flat.Placement)
        return flat, lambda p: rot.multVec(p)
    import flatmesh
    nurbs = face.copy(True, False).toNurbs().Faces[0].Surface       # with its mesh a lofted face comes out without a surface
    nurbs.setUNotPeriodic()
    nurbs.setVNotPeriodic()
    bs = nurbs.toBSpline(accuracy, "C0", "C0", 3, 3, 10)
    tess = bs.toShape()
    tess.tessellate(accuracy)
    unwrapper = flatmesh.FaceUnwrapper(tess)
    unwrapper.findFlatNodes(5, 0.99)
    poles = unwrapper.interpolateFlatFace(tess)
    fs = bs.copy()
    nu, nv = len(bs.getPoles()), len(bs.getPoles()[0])
    i = 0
    for u in range(nu):
        for v in range(nv):
            fs.setPole(u + 1, v + 1, V(poles[i][0], poles[i][1], 0))
            i += 1

    def place(p):
        u, v = bs.parameter(p)
        q = fs.value(u, v)
        return V(q.x, q.y, 0)
    # the face's own boundary (its trims, holes and relief cuts) carried onto the flat surface
    wires = []
    for wire in face.Wires:
        edges = []
        for edge in wire.OrderedEdges:
            if edge.Degenerated or edge.Length < 1e-9:      # a sphere's pole: no edge on the flat
                continue
            n = max(8, min(200, int(edge.Length / max(accuracy * 20, 0.05))))
            pts = [place(x) for x in edge.discretize(n)]
            if len(pts) > 1 and pts[0].distanceToPoint(pts[-1]) > 1e-9:
                edges.append(Part.makePolygon(pts) if not isinstance(edge.Curve, Part.Line) else
                             Part.LineSegment(pts[0], pts[-1]).toShape())
        if edges:
            try:
                w = Part.Wire(Part.__sortEdges__([e for x in edges for e in x.Edges]))
                if not w.isClosed():
                    w = Part.Wire(w.Edges + [Part.LineSegment(w.Vertexes[-1].Point, w.Vertexes[0].Point).toShape()])
                wires.append(w)
            except Exception as _fw_err:
                _fw_log("surfacefeatures.py:660", _fw_err)
    flat = None
    if wires:
        try:
            flat = Part.makeFace(wires, "Part::FaceMakerBullseye")
        except Exception:
            flat = None
    if flat is None or flat.isNull() or flat.Area < 1e-9:
        flat = fs.toShape()
    return flat, place


def _frame(face, point):
    """The face's normal and a tangent at point."""
    u, v = face.Surface.parameter(point)
    n = face.normalAt(u, v)
    try:
        du = next((t for t in face.Surface.tangent(u, v) if t is not None and t.Length > 1e-12), None)
    except Exception:
        du = None
    if du is None:          # a pole: any direction in the tangent plane
        du = n.cross(V(1, 0, 0)) if abs(n.x) < 0.9 else n.cross(V(0, 1, 0))
    return n, du


def _pieces(obj, face):
    """Relief cuts: the face split along the picked sketch or curves (projected onto it)."""
    picked = sf.elements(obj, "ReliefCuts") if "ReliefCuts" in obj.PropertiesList else []
    edges = []
    for _o, shape in picked:
        edges += list(shape.Edges)
    if not edges:
        return [face], 0
    try:
        cut = face.project(edges)
        result, _map = face.generalFuse([cut], 1e-7)
        faces = [f for f in result.Faces if f.Area > 1e-9]
    except Exception:
        faces = []
    return (faces, len(edges)) if len(faces) > 1 else ([face], len(edges))


def _flatten(obj, base):
    picked = sf.elements(obj, "Faces")
    if not picked:
        return None, None
    try:
        import flatmesh  # noqa: F401
    except ImportError:
        raise RuntimeError("Flatten needs FreeCAD's flatmesh module")
    accuracy = float(obj.Accuracy)
    flats, x, notes = [], 0.0, []
    anchor = _anchor_point(obj)
    for n_face, (_, face) in enumerate(f for f in picked if f[1].ShapeType == "Face"):
        pieces, n_cuts = _pieces(obj, face)
        if n_cuts and len(pieces) == 1:
            notes.append("the relief cut does not split the face (it must run to the face's edge)")
        # the piece with the vertex first; the others follow it across the cuts they share
        here = anchor if anchor is not None and n_face == 0 else face.Vertexes[0].Point
        pieces.sort(key=lambda f: f.distToShape(Part.Vertex(here))[0])
        laid = []
        for k, piece in enumerate(pieces):
            flat, place = _unwrap(piece, accuracy)
            if k:
                # turn and move the piece in the plane so a cut edge it shares with a laid piece meets it
                for done, done_place, done_flat in laid:
                    shared = [e for e in piece.Edges for d in done.Edges if e.isSame(d) or
                              (abs(e.Length - d.Length) < 1e-6 and e.CenterOfMass.distanceToPoint(d.CenterOfMass) < 1e-6)]
                    if shared:
                        a, b = shared[0].Vertexes[0].Point, shared[0].Vertexes[-1].Point
                        if a.distanceToPoint(b) < 1e-9:
                            a, b = shared[0].valueAt(shared[0].FirstParameter), shared[0].CenterOfMass
                        a1, b1 = place(a), place(b)
                        a0, b0 = done_place(a), done_place(b)
                        ang = math.atan2((b0 - a0).y, (b0 - a0).x) - math.atan2((b1 - a1).y, (b1 - a1).x)
                        rot = App.Rotation(V(0, 0, 1), math.degrees(ang))
                        move = App.Placement(a0 - rot.multVec(a1), rot)
                        flat = flat.transformGeometry(move.toMatrix())
                        place = (lambda f, m: (lambda p: m.multVec(f(p))))(place, move)
                        break
            laid.append((piece, place, flat))
        group = [f for _p, _pl, f in laid]
        shape = group[0] if len(group) == 1 else Part.makeCompound(group)
        first, first_place = laid[0][0], laid[0][1]
        if n_face == 0:
            # SolidWorks lays the flat surface tangent to the face at the vertex (or point on an edge)
            # it flattens from, with that point staying where it is
            p3 = here if first.distToShape(Part.Vertex(here))[0] < 1e-4 else first.Vertexes[0].Point
            n3, t3 = _frame(first, p3)
            p2 = first_place(p3)
            t3 = t3 - n3 * t3.dot(n3)
            if t3.Length > 1e-12:
                t3.normalize()
            q2 = first_place(first.Surface.projectPoint(p3 + t3 * 1e-3 * max(first.BoundBox.DiagonalLength, 1.0))) - p2
            if t3.Length < 1e-12 or q2.Length < 1e-12:
                t3, q2 = V(1, 0, 0), V(1, 0, 0)
            t3.normalize(); q2.normalize()
            z = V(0, 0, 1)
            r2 = App.Rotation(q2, z.cross(q2), z, "ZXY")
            r3 = App.Rotation(t3, n3.cross(t3), n3, "ZXY")
            rot = r3.multiply(r2.inverted())
            shape = shape.transformGeometry(App.Placement(p3 - rot.multVec(p2), rot).toMatrix())
        else:
            box = shape.BoundBox
            shape.translate(V(x - box.XMin, -box.YMin, -box.ZMin))
        x += shape.BoundBox.XLength + float(obj.Spacing)
        flats.append(shape)
    if not flats:
        return None, None
    if "Info" in obj.PropertiesList:
        area = sum(f.Area for f in flats)
        text = "Flat area %.2f mm2" % area + ("; " + "; ".join(notes) if notes else "")
        if obj.Info != text:
            obj.Info = text
    return (flats[0] if len(flats) == 1 else Part.makeCompound(flats)), None


def _anchor_point(obj):
    picked = sf.elements(obj, "Anchor")
    if not picked:
        return None
    shape = picked[0][1]
    if shape.ShapeType == "Vertex":
        return shape.Point
    if shape.ShapeType == "Edge":         # a point on an edge: its middle
        return shape.valueAt(shape.FirstParameter + 0.5 * (shape.LastParameter - shape.FirstParameter))
    return None


FLATTEN = sf.Spec(
    "SWStyle_Flatten", "Flatten", "Surface-Flatten", "Lays a curved face or surface out flat.",
    "SURFACES_FLATTEN", "MeshPart_CreateFlatFace",
    [Field("Faces", "pick", "Face/Surface to Flatten", what=("Face",), many=True),
     Field("Anchor", "pick", "Vertex or point on edge to flatten from", what=("Vertex", "Edge"), optional=True),
     Field("Accuracy", "float", "Accuracy", 0.05, tip="Smaller: finer", low=0.001, high=1.0),
     Field("ReliefCuts", "pick", "Sketch or curve to create relief cut", what=("Edge", ""), many=True,
           optional=True, box="Relief Cuts"),
     Field("Spacing", "length", "Spacing", 5.0),
     Field("Info", "info", "Messages", "")],
    _flatten, needs_body=False)


# --------------------------------------------------------------------------- Surface From Mesh
def _from_mesh(obj, base):
    mesh_obj = obj.Mesh
    if mesh_obj is None:
        return None, None
    mesh = getattr(mesh_obj, "Mesh", None)
    if mesh is None:
        raise RuntimeError("Pick a mesh body")
    shape = Part.Shape()
    shape.makeShapeFromMesh(mesh.Topology, float(obj.Tolerance))
    if obj.Refine:
        try:
            shape = shape.removeSplitter()
        except Exception as _fw_err:
            _fw_log("surfacefeatures.py:817", _fw_err)
    if obj.Solid:
        try:
            from . import safesolid
            solid = safesolid.solid(Part.Shell(shape.Faces))
            if solid.isValid():
                shape = solid
        except Exception as _fw_err:
            _fw_log("surfacefeatures.py:824", _fw_err)
    return shape, None


FROM_MESH = sf.Spec(
    "SWStyle_SurfaceFromMesh", "Surface From Mesh", "Surface-Mesh", "Makes surfaces (or a solid) from a mesh.",
    "SURFACES_FROM_MESH", "Part_ShapeFromMesh",
    [Field("Mesh", "pick", "Mesh body", what="Object"),
     Field("Tolerance", "float", "Sewing tolerance", 0.1, low=0.0, high=10.0),
     Field("Refine", "bool", "Merge flat triangles into faces", True),
     Field("Solid", "bool", "Make a solid when the mesh is closed", True)],
    _from_mesh, needs_body=False)


ALL = [EXTEND, FILLED, CHAMFER, FLATTEN, FROM_MESH]


def register():
    for spec in ALL:
        try:
            if spec.command not in Gui.listCommands():
                Gui.addCommand(spec.command, Command(spec))
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: %s command not added (%s)\n" % (spec.title, error))
