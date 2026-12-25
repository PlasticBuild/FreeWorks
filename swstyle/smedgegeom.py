# SPDX-License-Identifier: LGPL-2.1-or-later
"""The Edge Flange options SheetMetal's wall (SMBendWall) has no setting for, worked out around its own build:

- Flange Position Bend from Virtual Sharp and Tangent to Bend (an Offset wall at the offset they give);
- Angle from a face, Perpendicular to face (SheetMetal's own reference angle covers Parallel to face);
- Flange Length Up To Vertex, Perpendicular to flange plane or Parallel to base flange;
- Flange Length Up To Edge And Merge, a wall to another body of the part (smedgemerge; not SheetMetal's build);
- Flange Position Offset: Blind, Up To Vertex, Up To Surface, Offset From Surface, measured from where the
  chosen position puts the flange;
- Edit Flange Profile: the flange's outline drawn in a sketch on the flange's outer face.
- Trim side bends: the wall's build cuts back the bends beside the new flange (the side bends) along with
  the sheet; that is Trim side bends on. Off, the default for a new flange as in SolidWorks, puts that
  material back, less a relief gap as wide as the flange's relief beside each end of the edge (when the
  part stays one valid solid). (Also used by the Miter Flange.)
  The material kept is not something SheetMetal's builds understand (a wall built on a flange that kept
  its side bends can fail), so each such flange also keeps its shape without it (SWTrimmedShape): the
  next flange is built on that shape and the kept material goes back on its result.

The wall's own build (original) is run once or more; these work out its settings from what it builds.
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

import contextlib
import math

import FreeCAD as App
import Part

from . import smedgemerge
from .facemerge import tidy

V = App.Vector
TOL = 1e-6
PROPS = {
    "SWAngleFaceMode": ("App::PropertyString", "Perpendicular to face"),
    "SWLengthEnd": ("App::PropertyString", "Blind"),
    "SWLengthVertex": ("App::PropertyLinkSub", None),
    "SWVertexMode": ("App::PropertyString", "Perpendicular to flange plane"),
    "SWMergeEdge": ("App::PropertyLinkSub", None),
    "SWPosition": ("App::PropertyString", ""),
    # Offset: how far the flange stands off its position (SWOffsetFrom). A flange made before these were there
    # has its Offset in SheetMetal's own offset only, which starts from Bend Outside.
    "SWOffsetOn": ("App::PropertyBool", False),
    "SWOffsetFrom": ("App::PropertyString", "Material Inside"),
    "SWOffsetEnd": ("App::PropertyString", "Blind"),
    "SWOffsetDistance": ("App::PropertyDistance", None),
    "SWOffsetReverse": ("App::PropertyBool", False),
    "SWOffsetRef": ("App::PropertyLinkSubGlobal", None),
    "SWTear": ("App::PropertyString", "Rip"),
    "SWProfile": ("App::PropertyLink", None),
    "SWTrimSideBends": ("App::PropertyBool", False),
    # SolidWorks 2025 Multi-length flange: each edge its own Flange Length (in the order of baseObject's edges)
    "SWMultiLength": ("App::PropertyBool", False),
    "SWEdgeLengths": ("App::PropertyFloatList", None),
}
LIVE = "SWSideBendsLive"     # set on flanges made since Trim side bends works: older ones keep their trimmed shape
TRIMMED = "SWTrimmedShape"   # the flange's shape without the side bends' material kept (by it or before it)
CLEARS = "SWOwnCutsOnly"      # set on flanges and hems made since they cut what is in their way, all of it and nothing else
VIRTUAL_SHARP, TANGENT = "Bend from Virtual Sharp", "Tangent to Bend"
OFFSET_ENDS = ("Blind", "Up To Vertex", "Up To Surface", "Offset From Surface")
PARALLEL_BASE = "Parallel to base flange"


def ensure(obj):
    for name, (kind, default) in PROPS.items():
        if name not in obj.PropertiesList:
            obj.addProperty(kind, name, "FreeCAD", "Edge Flange option")
            if default is not None:
                setattr(obj, name, default)


def _engine():
    import SheetMetalCmd
    return SheetMetalCmd


def _base(fp):
    return fp.baseObject[0], list(fp.baseObject[1])


def thickness(fp):
    base, subs = _base(fp)
    try:
        t, _d = _engine().sheet_thk(base.Shape.copy(), subs[0])
        return float(t)
    except Exception:
        return 1.0


def ref_angle(fp):
    """SheetMetal's angle that puts the wall parallel to the angle face (its RelativeAngleToRef 0)."""
    E = _engine()
    base, subs = _base(fp)
    sm_face, ref_edge, thk_face = E.GetSMComparisonFace(base, subs[0])
    obj, names = fp.AngleFaceReference
    if "Plane" in obj.TypeId:
        face = E.SheetMetalTools.smConvertPlaneToFace(obj.Shape)
    else:
        face = obj.Shape.getElement(names[0])
    a = E.relatAngleCalc(thk_face, ref_edge, face, sm_face)
    try:
        a = a[0]
    except Exception as _fw_err:
        _fw_log("smedgegeom.py:96", _fw_err)
    return float(a)


def before(fp):
    """Settings worked out before the wall's build: the position's offset, the perpendicular face angle."""
    if fp.AngleFaceReference is not None:
        if fp.SWAngleFaceMode == "Parallel to face":
            fp.RelativeAngleToRef = 0.0
        else:
            try:
                fp.RelativeAngleToRef = -90.0 if ref_angle(fp) > 90.0 else 90.0
            except Exception:
                fp.RelativeAngleToRef = 90.0
        fp.SupplAngleRef = False
    if getattr(fp, "SWOffsetOn", False):
        fp.BendType = "Offset"
        fp.offset = offsets(fp)[0]
    elif fp.SWPosition in (VIRTUAL_SHARP, TANGENT):
        fp.BendType = "Offset"
        fp.offset = position_offset(fp, fp.SWPosition)


def position_offset(fp, position):
    """Where a Flange Position puts the start of the bend, from the edge (SheetMetal's offset)."""
    r = float(fp.radius)
    if position == "Bend Outside":
        return 0.0
    if position == "Material Outside":
        return -r
    rt = r + thickness(fp)
    if position != VIRTUAL_SHARP:       # Material Inside, Tangent to Bend
        return -rt
    angle = float(fp.angle)
    if fp.AngleFaceReference is not None:
        try:
            angle = ref_angle(fp) + float(fp.RelativeAngleToRef)
        except Exception as _fw_err:
            _fw_log("smedgegeom.py:117", _fw_err)
    return -rt * math.tan(math.radians(min(max(angle, 0.0), 178.0) / 2.0))


def _body_placement(obj):
    obj = real(obj)
    for o in obj.InList:
        if o.TypeId == "PartDesign::Body" and obj in o.Group:
            return o.getGlobalPlacement()
    try:
        return obj.getGlobalPlacement() * obj.Placement.inverse()
    except Exception:
        return App.Placement()


def to_body(fp, obj):
    """The placement that takes obj's shape, or its own placement, into the coordinates of fp's body."""
    return _body_placement(fp).inverse() * _body_placement(obj)


def click(doc_name, name, sub, at):
    """Where an element was clicked, on the element and in the coordinates of its own shape. A click comes in the
    document's coordinates, which are not the part's own when its body or a group round it was moved or turned, and
    on a curved element it lies on the drawn facets, a little off. A point that is not near the element (nothing was
    clicked: a selection made by name has the origin) stays off it, so the tool can use its own default."""
    if at is None:
        return None
    try:
        obj = App.getDocument(doc_name).getObject(name)
        here = _body_placement(obj)
        points = [at] if here.isIdentity() else [here.inverse().multVec(at), at]
        element = obj.Shape.getElement(sub)
        found = [element.distToShape(Part.Vertex(p))[:2] for p in points]
        near = min(found, key=lambda f: f[0])
        return near[1][0][0] if near[0] <= 0.02 * element.BoundBox.DiagonalLength + 1e-3 else points[0]
    except Exception as _fw_err:
        _fw_log("smedgegeom.py:click", _fw_err)
        return at


def part_of(shape, face):
    """The numbers of the shape's faces that a picked face is only a part of: on the preview a flat face is smaller
    where the new feature has already changed it."""
    if face.Surface.TypeId != "Part::GeomPlane" or not face.Vertexes:
        return []
    return [i for i, f in enumerate(shape.Faces, 1) if f.Area > face.Area and f.Surface.TypeId == face.Surface.TypeId
            and all(f.distToShape(v)[0] < 1e-6 for v in face.Vertexes)]


def reference(fp, link):
    """The picked vertex, face or plane as a shape in the flange's own body (it may be in another body)."""
    obj, subs = link[0], [s for s in (link[1] or []) if s]
    shape = getattr(obj, "Shape", None)
    if subs:
        shape = shape.getElement(subs[0])
    elif shape is None or shape.isNull():
        shape = Part.Plane(obj.Placement.Base, obj.Placement.Rotation.multVec(V(0, 0, 1))).toShape()
    move = to_body(fp, obj)
    if not move.isSame(App.Placement(), 1e-9):
        shape = shape.copy()
        shape.transformShape(move.toMatrix(), True)
    return shape


def offsets(fp):
    """Offset: SheetMetal's offset for each edge, from where the position puts the flange."""
    base, subs = _base(fp)
    at = position_offset(fp, fp.SWOffsetFrom)
    side = -1.0 if fp.SWOffsetReverse else 1.0
    dist = float(fp.SWOffsetDistance)
    if fp.SWOffsetEnd == "Blind" or not fp.SWOffsetRef or fp.SWOffsetRef[0] is None:
        return [at + (side * dist if fp.SWOffsetEnd == "Blind" else 0.0)] * len(subs)
    ref = reference(fp, fp.SWOffsetRef)
    out = []
    for sub in subs:
        edge, face = _engine().smEdge(sub, base.Shape)[:2]
        start, n = edge.CenterOfMass, face.normalAt(0, 0)
        if ref.ShapeType == "Vertex":
            d = (ref.Point - start).dot(n)
        else:
            d = _along(start, n, ref.Faces[0])
            if fp.SWOffsetEnd == "Offset From Surface":
                d -= side * dist * (1.0 if d >= 0 else -1.0)
        out.append(at + d)
    return out


def _along(start, n, face):
    """How far the face is from start along n (a flat face goes on past its edges)."""
    surf = face.Surface
    if surf.TypeId == "Part::GeomPlane":
        k = n.dot(surf.Axis)
        if abs(k) > 1e-6:
            return (surf.Position - start).dot(surf.Axis) / k
    else:
        far = 2.0 * (face.BoundBox.DiagonalLength + face.BoundBox.Center.distanceToPoint(start)) + 1.0
        hits = face.common(Part.makeLine(start - n * far, start + n * far)).Vertexes
        hits = hits or face.section(Part.makeLine(start - n * far, start + n * far)).Vertexes
        if hits:
            return min(((v.Point - start).dot(n) for v in hits), key=abs)
    raise ValueError("Offset: the picked face isn't in the way the flange is offset. Pick another face or plane.")


# ---------------------------------------------------------------- the flange's frame
def flange_only(fp):
    base, _subs = _base(fp)
    return fp.Shape.cut(base.Shape)


def frame(fp, only=None):
    """The flange's frame: origin on the outer virtual sharp at the edge's start, x along the edge, y up
    the flange (away from the bend), z out of the outer face. Also the base's outward normal at the bend."""
    base, subs = _base(fp)
    only = only if only is not None else flange_only(fp)
    edge = base.Shape.getElement(subs[0])
    e = (edge.Vertexes[-1].Point - edge.Vertexes[0].Point)
    e.normalize()
    line = Part.Line(edge.Vertexes[0].Point, edge.Vertexes[0].Point + e)

    def same(c, f):
        return abs(c.Radius - f.Surface.Radius) < 1e-7 and c.Center.distanceToLine(
            f.Surface.Center, f.Surface.Axis) < 1e-7

    old = [f for f in base.Shape.Faces if f.Surface.TypeId == "Part::GeomCylinder"]
    cyls = [f for f in fp.Shape.Faces if f.Surface.TypeId == "Part::GeomCylinder"
            and abs(abs(f.Surface.Axis.dot(e)) - 1) < 1e-7 and not any(same(f.Surface, g) for g in old)]
    if not cyls:
        raise ValueError("The flange has no bend to measure from.")
    near = min(c.Surface.Center.distanceToLine(line.Location, e) for c in cyls)
    cyls = [c for c in cyls if c.Surface.Center.distanceToLine(line.Location, e) < near + 1e-6]
    outer = max(cyls, key=lambda f: f.Surface.Radius)
    p, ro = outer.Surface.Center, outer.Surface.Radius
    axis = outer.Surface.Axis

    def off_axis(q):
        w = q - p
        return w - axis * w.dot(axis)

    def tangent_planes(shape, near=1e-5):
        out = []
        for f in shape.Faces:
            if f.Surface.TypeId != "Part::GeomPlane":
                continue
            n = f.normalAt(0, 0)
            if abs(n.dot(e)) > 1e-6:
                continue
            dist = (f.CenterOfMass - p).dot(n)
            if abs(abs(dist) - ro) < 1e-5:
                n = n if dist > 0 else n * -1
                # the cylinder touches the face itself, not only its plane
                touch = Part.Line(p + n * ro, p + n * ro + axis).toShape(-1e4, 1e4)
                if f.distToShape(touch)[0] < near:
                    out.append((f, n))
        return out
    # a flange offset outward starts that far from the base's face
    bases = tangent_planes(base.Shape, 1e-5 + max(float(fp.offset) if fp.BendType == "Offset" else 0.0, 0.0))
    if not bases:
        raise ValueError("The base's face at the bend wasn't found.")
    walls = [x for x in tangent_planes(fp.Shape) if all(abs(x[1].dot(n)) < 0.9999 for _f, n in bases)]
    if not walls:
        raise ValueError("The flange has no flat face to sketch on.")
    wall, nw = max(walls, key=lambda x: x[0].Area)
    nb = bases[0][1]
    vs = p + (nb + nw) * (ro / (1.0 + nb.dot(nw)))
    origin = vs + e * (edge.Vertexes[0].Point - vs).dot(e)
    d = e.cross(nw)
    if (wall.CenterOfMass - origin).dot(d) < 0:
        d = d * -1
    z = e.cross(d)
    m = App.Matrix(e.x, d.x, z.x, origin.x, e.y, d.y, z.y, origin.y, e.z, d.z, z.z, origin.z, 0, 0, 0, 1)
    pl = App.Placement(m)
    flat = pl.inverse().multVec(p + nw * ro).y      # where the flat of the flange starts
    return pl, nb, edge.Length, flat


# ---------------------------------------------------------------- Up To Vertex
def _tip(only, u):
    return max(v.Point.dot(u) for v in only.Vertexes)


def up_to_vertex(fp, build):
    """Sets the length so the flange ends at the vertex: on the plane through it square to the flange
    (Perpendicular to flange plane) or parallel to the base (Parallel to base flange)."""
    target = reference(fp, fp.SWLengthVertex).Point
    only = flange_only(fp)
    pl, nb, _len, _flat = frame(fp, only)
    u = nb * -1 if fp.SWVertexMode == PARALLEL_BASE else pl.Rotation.multVec(V(0, 1, 0))
    l0 = float(fp.length)
    t0 = _tip(only, u)
    fp.length = l0 + 1.0
    build()
    t1 = _tip(flange_only(fp), u)
    slope = t1 - t0
    if abs(slope) < 1e-6:
        raise ValueError("Up To Vertex: the flange can't reach the vertex in that direction.")
    length = l0 + (target.dot(u) - t0) / slope
    if length <= 0.01:
        raise ValueError("Up To Vertex: the vertex is behind the bend.")
    fp.length = length
    build()


# ---------------------------------------------------------------- Edit Flange Profile
def _local_face(sketch):
    """The profile as a face in the sketch's own plane coordinates."""
    shape = sketch.Shape.copy()
    shape.transformShape(sketch.Placement.inverse().toMatrix(), True)
    wires = [w for w in shape.Wires if w.isClosed()]
    if not wires:
        raise ValueError("The flange profile must be one closed outline.")
    return Part.makeFace(wires, "Part::FaceMakerBullseye")


def profile_rectangle(fp):
    """The flange's outline in its frame (x along the edge from its start, y up from the virtual sharp)."""
    only = flange_only(fp)
    pl, _nb, _len, _flat = frame(fp, only)
    inv = pl.inverse()
    pts = [inv.multVec(v.Point) for v in only.Vertexes]
    walls = [p for p in pts if abs(p.z) < 1e-5]
    x0, x1 = min(p.x for p in walls), max(p.x for p in walls)
    y1 = max(p.y for p in walls)
    return pl, (x0, 0.0, x1, y1)


def apply_profile(fp, build):
    """Builds the flange so it covers the profile, then cuts it to the profile."""
    face = _local_face(fp.SWProfile)
    bb = face.BoundBox
    if not face.common(Part.makeLine(V(bb.XMin - 1, 0, 0), V(bb.XMax + 1, 0, 0))).Edges:
        raise ValueError("The flange profile's bottom must lie on the edge (the line y = 0 of its sketch).")
    pl, _nb, length, flat = frame(fp)
    # the bend keeps the profile's width where the flat starts; the sides run on from there
    at = min(max(flat, 0.0), bb.YMax - 1e-6)
    bottom = face.common(Part.makeLine(V(bb.XMin - 1, at, 0), V(bb.XMax + 1, at, 0)))
    if not bottom.Edges:
        raise ValueError("The flange profile is too low to clear the bend.")
    b0 = min(v.X for v in bottom.Vertexes)
    b1 = max(v.X for v in bottom.Vertexes)
    p0, p1 = bb.XMin, bb.XMax
    if b1 < TOL or b0 > length - TOL:
        raise ValueError("The flange profile's bottom must lie on the edge.")
    b0, b1 = max(b0, 0.0), min(b1, length)
    fp.LengthSpec = "Outer Sharp"
    fp.length = bb.YMax + 1.0

    def set_sides(swap):
        g1, g2 = max(b0, 0.0), max(length - b1, 0.0)
        x1, x2 = g1 - p0, p1 - b1
        if swap:
            g1, g2, x1, x2 = g2, g1, x2, x1
        fp.gap1, fp.gap2, fp.extend1, fp.extend2 = g1, g2, x1, x2
    set_sides(False)
    build()
    only = flange_only(fp)
    inv = pl.inverse()
    xs = [inv.multVec(v.Point).x for v in only.Vertexes]
    if abs(min(xs) - p0) > 1e-4 or abs(max(xs) - p1) > 1e-4:
        set_sides(True)
        build()
        only = flange_only(fp)
    big = 10.0 * (bb.XLength + bb.YLength + length + 10.0)
    upper = face.common(Part.makeFace(Part.makePolygon(
        [V(-big, at, 0), V(big, at, 0), V(big, big, 0), V(-big, big, 0), V(-big, at, 0)])))
    keep = upper.fuse(Part.makeFace(Part.makePolygon(
        [V(b0, at, 0), V(b1, at, 0), V(b1, -big, 0), V(b0, -big, 0), V(b0, at, 0)]))).removeSplitter()
    keep = keep.extrude(V(0, 0, 2 * big))
    keep.translate(V(0, 0, -big))
    keep.transformShape(pl.toMatrix(), True)
    waste = only.cut(keep)
    if waste.Volume > 1e-9:
        fp.Shape = tidy(fp.Shape.cut(waste))


def after(fp, build):
    """The options worked out from the wall's build."""
    if fp.SWProfile is not None:
        apply_profile(fp, build)
    elif fp.SWLengthEnd == "Up To Vertex" and fp.SWLengthVertex is not None:
        up_to_vertex(fp, build)


def mark_live(obj, trim="SWTrimSideBends"):
    """A new flange: Trim side bends takes effect, off to start with as in SolidWorks (the side bends keep
    their material up to the relief)."""
    if LIVE not in obj.PropertiesList:
        obj.addProperty("App::PropertyBool", LIVE, "FreeCAD", "Trim side bends takes effect")
        obj.setEditorMode(LIVE, 2)
    setattr(obj, LIVE, True)
    if trim in obj.PropertiesList:
        setattr(obj, trim, False)


def sheet_sides(obj):
    """with sheet_sides(obj): while obj is built, a new flange or hem leaves the sheet's other sides alone. The SheetMetal
    add-on's own engine, when that is installed, doesn't know this."""
    known = getattr(_engine(), "smSheetSides", None)
    return known(obj) if known else contextlib.nullcontext()


def mark_clears(obj):
    """This flange or hem cuts back what lies over the sheet in its way (see clear_way), and leaves the sheet's other
    sides alone (see smSheetSides in SheetMetal's wall build)."""
    if CLEARS not in obj.PropertiesList:
        obj.addProperty("App::PropertyBool", CLEARS, "FreeCAD", "Cuts all that is in its way, and nothing else")
        obj.setEditorMode(CLEARS, 2)
    if not getattr(obj, CLEARS):
        setattr(obj, CLEARS, True)


def settings(obj):
    """What a page can change of obj, for page_changed()."""
    def plain(v):
        if isinstance(v, (bool, int, str)):
            return v
        if isinstance(v, (tuple, list)):
            return tuple(plain(x) for x in v)
        if isinstance(v, App.DocumentObject):
            return v.Name
        value = getattr(v, "Value", v)
        return round(value, 6) if isinstance(value, float) else None
    return {} if obj is None else {
        name: plain(getattr(obj, name)) for name in obj.PropertiesList if name not in ("Label", "Label2", "Visibility", CLEARS)}


def page_changed(panel, obj):
    """The open page changed a value of obj, or obj is new. An older flange that is only opened and closed with OK keeps its
    shape. The page sets opened_as = settings(obj) when it opens on one."""
    was = getattr(panel, "opened_as", None)
    now = settings(obj) if was else {}
    return not was or any(now.get(name) != value for name, value in was.items())


def trimmed_shape(obj):
    """obj's shape without any side bend material kept, for the builds made on it."""
    if obj is not None and TRIMMED in obj.PropertiesList:
        t = getattr(obj, TRIMMED)
        if not t.isNull():
            return t
    return obj.Shape


def kept_material(obj):
    """The side bends' material obj's shape kept (Trim side bends off, on it or on a flange before it)."""
    t = trimmed_shape(obj)
    if t is obj.Shape or obj.Shape.isNull():
        return []
    try:
        extra = obj.Shape.cut(t)
    except Exception:
        return []
    return [x for x in extra.Solids if x.Volume > 1e-9]


def remember_trimmed(obj, shape):
    if TRIMMED not in obj.PropertiesList:
        obj.addProperty("Part::PropertyPartShape", TRIMMED, "FreeCAD", "The shape without side bend material kept")
        obj.setEditorMode(TRIMMED, 2)
    setattr(obj, TRIMMED, shape)


def _same(a, b):
    if a.ShapeType != b.ShapeType or abs(a.Length - b.Length if a.ShapeType == "Edge" else a.Area - b.Area) > 1e-6:
        return False
    if a.ShapeType == "Edge":
        p, q = [v.Point for v in a.Vertexes], [v.Point for v in b.Vertexes]
        return len(p) == len(q) and (all((x - y).Length < 1e-6 for x, y in zip(p, q))
                                     or all((x - y).Length < 1e-6 for x, y in zip(p, reversed(q))))
    return (a.CenterOfMass - b.CenterOfMass).Length < 1e-6


def remap(src, dst, subs):
    """The names in dst of src's elements subs (the same edge or face), or None when one is not there."""
    out = []
    for sub in subs:
        if not sub.startswith(("Edge", "Face")):
            out.append(sub)
            continue
        el = src.getElement(sub)
        kind = "Edge" if sub.startswith("Edge") else "Face"
        items = dst.Edges if kind == "Edge" else dst.Faces
        hit = next((i for i, x in enumerate(items, 1) if _same(el, x)), None)
        if hit is None:
            return None
        out.append("%s%d" % (kind, hit))
    return out


def with_kept(shape, kept):
    """shape with the side bend material kept before it put back, when the part stays one valid solid."""
    if not kept:
        return shape
    try:
        out = tidy(shape.fuse(kept))
    except Exception:
        return shape
    if len(out.Solids) != 1 or not out.isValid():
        return shape
    return out.Solids[0]


def corner_base(base):
    """For a corner feature (Corner Relief, Closed Corner, Welded Corner): the base's trimmed shape to work
    on, and the side bend material it kept."""
    return trimmed_shape(base).copy(), kept_material(base)


def corner_result(obj, trimmed, result, kept, reach=0.5):
    """A corner feature's shape: its result on the trimmed shape, with the kept side bend material put back
    except at the corners it worked on (its own treatment takes the place of that material there)."""
    remember_trimmed(obj, result)
    if not kept:
        return result
    try:
        changed = [x for x in trimmed.cut(result).Solids + result.cut(trimmed).Solids if x.Volume > 1e-9]
    except Exception:
        changed = []
    stay = [k for k in kept if not any(k.distToShape(c)[0] < reach for c in changed)]
    return with_kept(result, stay)


def bend_pieces(shape):
    """The material of each bend of shape, between the bend's two ends."""
    from .smunfold import Bend, _coaxial, bends_of
    out = []
    for inner, outer in bends_of(shape):
        b = Bend(inner, outer, 0.5)
        try:
            res, _m = shape.generalFuse([b.seam_face(b.u0), b.seam_face(b.u1)])
        except Exception:
            continue
        for piece in res.Solids:
            if any(f.Surface.TypeId == "Part::GeomCylinder" and _coaxial(f, b.ref)
                   and min(abs(f.Surface.Radius - b.Ro), abs(f.Surface.Radius - b.Ri)) < TOL for f in piece.Faces):
                out.append(piece)
    return out


def _slab(p, out, gap, size=1000.0):
    """The slab from the plane through p normal to out, gap thick on out's side."""
    box = Part.makeBox(2 * size, 2 * size, gap, V(-size, -size, 0))
    box.Placement = App.Placement(p, App.Rotation(V(0, 0, 1), out))
    return box


def side_bend_material(base_shape, result, edges, gap, reach):
    """The material of base_shape's bends the build cut away beside the ends of edges, less a gap-wide
    relief next to each end: the solids to put back when Trim side bends is off."""
    removed = base_shape.cut(result)
    if removed.isNull() or removed.Volume < 1e-9:
        return []
    keep = []
    for piece in bend_pieces(base_shape):
        for s in removed.common(piece).Solids:
            if s.Volume < 1e-9:
                continue
            near = False
            for e in edges:
                a, b = e.Vertexes[0].Point, e.Vertexes[-1].Point
                if (b - a).Length < TOL:
                    continue
                d = (b - a).normalize()
                for p, out in ((a, d * -1), (b, d)):
                    if s.distToShape(Part.Vertex(p))[0] <= reach:
                        near = True
                        s = s.cut(_slab(p, out, gap))
            if near:
                keep += [x for x in s.Solids if x.Volume > 1e-9]
    return keep


def put_back_side_bends(shape, base_shape, edges, gap, reach):
    """shape with the side bends' material put back (Trim side bends off)."""
    keep = side_bend_material(base_shape, shape, edges, gap, reach)
    if not keep:
        return shape
    try:
        out = tidy(shape.fuse(keep))
    except Exception:
        return shape
    if len(out.Solids) != 1 or not out.isValid():
        return shape            # the material cannot go back cleanly here: the trimmed build stands
    return out.Solids[0]


def relief_gap(thk, use_ratio, ratio, width):
    return max(float(ratio) * thk if use_ratio else float(width), 0.01)


def keep_side_bends(fp):
    """Trim side bends off on an Edge Flange made since it works: the side bends' material goes back."""
    if not getattr(fp, LIVE, False) or getattr(fp, "SWTrimSideBends", True):
        return
    base, subs = _base(fp)
    edges = [base.Shape.getElement(s) for s in subs if s.startswith("Edge")]
    edges = [e for e in edges if e.Curve.TypeId == "Part::GeomLine"]
    if not edges:
        return
    thk = thickness(fp)
    gap = relief_gap(thk, fp.UseReliefFactor, fp.ReliefFactor, fp.reliefw)
    fp.Shape = put_back_side_bends(fp.Shape, base.Shape, edges, gap, 3 * (float(fp.radius) + thk) + gap)


def _touching(a, b, but=()):
    """How much of the shapes a and b lies face to face, without the faces of a that have one of the edges but."""
    area = 0.0
    box = b.BoundBox
    box.enlarge(1e-4)
    for f in a.Faces:
        if but and any(e.isSame(x) for e in but for x in f.Edges):
            continue
        if f.Surface.TypeId != "Part::GeomPlane" or not box.intersect(f.BoundBox):
            continue
        for g in b.Faces:
            if g.Surface.TypeId == "Part::GeomPlane" and abs(f.Surface.Axis.dot(g.Surface.Axis)) > 1 - 1e-9 \
                    and abs((g.CenterOfMass - f.CenterOfMass).dot(f.Surface.Axis)) < 1e-5:
                area += f.common(g).Area
    return area


MANY = 40           # faces of a sheet from which on the walls just built are looked for in a part of it (_new_walls)


def _new_walls(base_shape, result, edges, room):
    """What the build has added to base_shape. On a sheet with many holes comparing the two whole takes a second, so
    only a box round the new edges is looked at."""
    if len(base_shape.Faces) > MANY:
        def at(v):
            return round(v.X, 5), round(v.Y, 5), round(v.Z, 5)
        known = {at(v) for v in base_shape.Vertexes}
        box = App.BoundBox()
        for e in edges:
            box.add(e.BoundBox)
        for e in result.Edges:
            new = [v for v in e.Vertexes if at(v) not in known]
            if len(new) == len(e.Vertexes):
                box.add(e.BoundBox)
            else:                       # a side of the sheet that was cut back, or one that runs on into the new wall
                for v in new:
                    box.add(v.Point)
        box.enlarge(room)
        part = Part.makeBox(box.XLength, box.YLength, box.ZLength, App.Vector(box.XMin, box.YMin, box.ZMin))
        result, base_shape = result.common(part), base_shape.common(part)
    return [s for s in result.cut(base_shape).Solids if s.Volume > 1e-6]


def clear_way(base_shape, result, edges, thk, radius):
    """base_shape with the leg of a hem (or another wall that comes back over the sheet) cut short where the wall just
    built runs into it, as far as the sheet and the hem's bend were cut, or a bend radius past the wall when it leans
    over the sheet; None when nothing is in the way. The two were joined into one piece there, metal in metal, and could
    not be unfolded any more."""
    new = _new_walls(base_shape, result, edges, radius + 2 * thk)
    if not any(_touching(base_shape, n, edges) > 1e-6 for n in new):
        return None                     # nearly always: the wall meets the part at its own edge only
    bends = bend_pieces(base_shape)
    if not bends:
        return None
    walls = [w for w in base_shape.cut(bends).Solids if w.Volume > 1e-6]
    out = base_shape
    for e in edges:
        a, b = e.Vertexes[0].Point, e.Vertexes[-1].Point
        d = (b - a).normalize()
        mid = Part.Vertex(e.CenterOfMass)
        sheet = next((w for w in walls if w.distToShape(mid)[0] < 1e-6), None)
        near = [f for f in (sheet.Faces if sheet else []) if f.Surface.TypeId == "Part::GeomPlane"
                and abs(f.Surface.Axis.dot(d)) < 1e-9 and f.distToShape(mid)[0] < 1e-6]
        if len(near) < 2:
            continue
        top = max(near, key=lambda f: f.Area)
        up = top.normalAt(0, 0)
        back = up.cross(d)              # from the edge into the sheet
        if back.dot(top.CenterOfMass - e.CenterOfMass) < 0:
            back = back * -1.0
        gone = [v.Point for s in base_shape.cut(result).Solids for v in s.Vertexes
                if -thk - 1e-6 < (v.Point - a).dot(up) < 1e-6 and -1e-6 < (v.Point - a).dot(d) < (b - a).Length + 1e-6]
        cut = max([(p - a).dot(back) for p in gone] or [0.0])
        for w in walls + bends:
            if w is sheet or not any(_touching(w, n) > 1e-6 for n in new):
                continue
            if w in bends and not any(_touching(w.common(result), n) > 1e-6 for n in new):
                continue                # the build has cut this bend back far enough
            high = [(v.Point - a).dot(up) for v in w.Vertexes]
            size = 2 * base_shape.BoundBox.DiagonalLength + 10.0
            layer = _slab(a + up * min(high), up, max(high) - min(high), size)
            deep = [(v.Point - a).dot(back) for n in new for v in n.common(layer).Vertexes]
            far = max(cut, max(deep or [0.0]) + max(radius, thk / 10.0))
            if far <= 1e-6 or min((v.Point - a).dot(back) for v in w.Vertexes) > far - 1e-6:
                continue
            out = out.cut(w.common(_slab(a + back * far, back * -1.0, size, size)))
    if out is base_shape:
        return None
    out = tidy(out)
    return out.Solids[0] if len(out.Solids) == 1 and out.isValid() else None


class on_trimmed:
    """While the wall builds: its base shows its trimmed shape (the side bend material it kept taken off)
    and the wall's edges are named in it; afterwards both are as they were. .kept is that material."""

    def __init__(self, fp):
        self.fp = fp
        self.base, self.subs = _base(fp)
        self.kept = kept_material(self.base) if self.base is not None else []
        self.swapped = False
        self.names = self.subs

    def __enter__(self):
        if not self.kept:
            return self
        full, trimmed = self.base.Shape, trimmed_shape(self.base)
        subs = remap(full, trimmed, self.subs)
        if subs is None:            # an edge of the kept material: the wall is built on the whole shape
            self.kept = []
            return self
        self.full = full.copy()
        self._show(trimmed, subs)
        return self

    def _show(self, shape, subs):
        self.base.Shape = shape
        self.fp.baseObject = (self.base, subs)
        self.swapped, self.names = True, subs

    def clear(self, result):
        """Takes away what is in the way of the wall just built (result). True when it has to be built again."""
        shape = self.base.Shape
        edges = [shape.getElement(s) for s in self.names if s.startswith("Edge")]
        edges = [e for e in edges if e.Curve.TypeId == "Part::GeomLine"]
        out = clear_way(shape, result, edges, thickness(self.fp), float(self.fp.radius)) if edges else None
        subs = out and remap(shape, out, self.names)
        if not subs:
            return False
        if not self.swapped:
            self.full = shape.copy()
        self._show(out, subs)
        return True

    def __exit__(self, *exc):
        if self.swapped:
            self.base.Shape = self.full
            self.fp.baseObject = (self.base, self.subs)
            for o in (self.base, self.fp):
                try:
                    o.purgeTouched()
                except Exception as _fw_err:
                    _fw_log("smedgegeom.py:518", _fw_err)
        return False


def edge_groups(fp):
    """[(edge name, length, offset)] when the edges' lengths (Multi-length flange) or offsets (Offset up to a
    vertex or face) differ, else None."""
    _b, subs = _base(fp)
    n = len(subs)
    lengths = [float(fp.length)] * n
    if getattr(fp, "SWMultiLength", False) and fp.SWProfile is None and fp.SWLengthEnd != "Up To Vertex":
        vals = list(getattr(fp, "SWEdgeLengths", []) or [])
        lengths = [vals[i] if i < len(vals) and vals[i] > 0 else lengths[i] for i in range(n)]
    offs = offsets(fp) if getattr(fp, "SWOffsetOn", False) else [float(fp.offset)] * n
    out = [(s, a, b) for s, a, b in zip(subs, lengths, offs) if s.startswith("Edge")]
    if len(out) < 2 or len({(round(a, 6), round(b, 6)) for _s, a, b in out}) < 2:
        return None
    return out


def _same_edge(shape, edge):
    """The edge of shape lying on edge's line inside its span (an edge a flange beside it shortened by
    its gap or relief): the longest such, else None."""
    if edge.Curve.TypeId != "Part::GeomLine":
        for i, e in enumerate(shape.Edges, 1):
            if abs(e.Length - edge.Length) < TOL and e.CenterOfMass.distanceToPoint(edge.CenterOfMass) < TOL:
                return "Edge%d" % i
        return None
    a, b = edge.Vertexes[0].Point, edge.Vertexes[-1].Point
    d = b - a
    n = d.Length
    d = d * (1.0 / n)
    best, length = None, 0.0
    for i, e in enumerate(shape.Edges, 1):
        if e.Degenerated or e.Curve.TypeId != "Part::GeomLine":
            continue
        ok = True
        for v in (e.Vertexes[0].Point, e.Vertexes[-1].Point):
            t = (v - a).dot(d)
            if t < -TOL or t > n + TOL or (a + d * t - v).Length > TOL:
                ok = False
                break
        if ok and e.Length > length + TOL:
            best, length = "Edge%d" % i, e.Length
    return best


class _Base:
    """A stand-in for the wall's base object: only its shape (what the build reads)."""

    def __init__(self, obj, shape):
        self._obj, self.Shape = obj, shape

    def __getattr__(self, name):
        return getattr(self._obj, name)


class _Wall:
    """The wall as one build of a Multi-length flange sees it: its own base (the shape built so far),
    edges, length and offset; the shape it builds is kept here, and nothing is written to the document."""

    _OWN = ("baseObject", "length", "offset", "Shape", "LengthList", "bendAList")

    def __init__(self, fp, base, names, length, offset):
        d = self.__dict__
        d["_fp"] = fp
        d["baseObject"] = (base, list(names))
        d["length"] = App.Units.Quantity(float(length), App.Units.Length)
        d["offset"] = App.Units.Quantity(float(offset), App.Units.Length)
        d["Shape"] = None

    def __getattr__(self, name):
        return getattr(self.__dict__["_fp"], name)

    def __setattr__(self, name, value):
        if name in self._OWN:
            self.__dict__[name] = value
        else:
            setattr(self.__dict__["_fp"], name, value)


def build_multi_length(fp, build, groups):
    """Each group of edges (same length and offset) built in turn, the next on what the last one built. The
    builds run on a stand-in of the wall (_Wall) whose base shows the shape built so far, so the
    document's objects are not changed while it builds; the wall gets the last shape."""
    base, subs = _base(fp)
    shape = base.Shape.copy()
    edges = {sub: shape.getElement(sub) for sub, _l, _o in groups}
    order = []
    for sub, val, off in groups:
        for g in order:
            if abs(g[0] - val) < 1e-9 and abs(g[2] - off) < 1e-6:
                g[1].append(sub)
                break
        else:
            order.append((val, [sub], off))
    for k, (val, names, off) in enumerate(order):
        if k:
            names = [_same_edge(shape, edges[n]) for n in names]
            if None in names:
                raise RuntimeError("Edge-Flange: an edge could not be found after the flange beside it")
        wall = _Wall(fp, _Base(base, shape), names, val, off)
        build(wall)
        if wall.Shape is None:
            raise RuntimeError("Edge-Flange: the flange on one of the edges could not be built")
        shape = wall.Shape.copy()
    fp.Shape = shape


STAGE = "SWStage"


class Staged:
    """A sheet metal feature while it builds: a shape it writes on the way to the last one is kept in a hidden property,
    not in Shape. Each new Shape makes FreeCAD look again for the faces and edges that later features have picked on it,
    by their names, which each write makes longer, and else by their place. Between the first and the last write a face
    that had moved was not found by its name, and the one now in its place was taken (two walls that move by as much as
    they are apart). Read back from a property the names come out as they always were, so older files keep their picks."""

    def __init__(self, fp):
        self.__dict__.update(_fp=fp, _last=None, _read=False)

    def __getattr__(self, name):
        d = self.__dict__
        if name == "Shape" and d["_last"] is not None:
            fp = d["_fp"]
            if not d["_read"]:
                if STAGE not in fp.PropertiesList:      # not saved, not shown
                    fp.addProperty("Part::PropertyPartShape", STAGE, "FreeCAD", "The shape while it is built", 2 | 4 | 8)
                setattr(fp, STAGE, d["_last"])
                d["_read"] = True
            return getattr(fp, STAGE)
        return getattr(d["_fp"], name)

    def __setattr__(self, name, value):
        if name == "Shape":
            self.__dict__.update(_last=value, _read=False)
        else:
            setattr(self.__dict__["_fp"], name, value)

    def finish(self):
        """The last shape written becomes the feature's own."""
        if self.__dict__["_last"] is not None:
            self.__dict__["_fp"].Shape = self.__dict__["_last"]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        fp = self.__dict__["_fp"]
        self.__dict__.update(_last=None, _read=False)
        if STAGE in fp.PropertiesList:
            setattr(fp, STAGE, Part.Shape())
        return False


def real(fp):
    """The feature itself, also when it is given as it stands while it builds (Staged)."""
    return fp.__dict__["_fp"] if isinstance(fp, Staged) else fp


_patched = {}


def patch():
    """Runs SheetMetal's wall build through before() and after() for walls that carry the options."""
    cls = _engine().SMBendWall
    if "execute" in _patched:
        return
    _patched["execute"] = cls.execute

    def execute(self, fp, original=_patched["execute"]):
        with sheet_sides(fp):
            return build_wall(self, fp, original)

    def build_wall(self, fp, original):
        if "SWPosition" not in fp.PropertiesList:
            return original(self, fp)
        if smedgemerge.is_on(fp):
            try:
                fp.Shape = smedgemerge.build(fp)
            except ValueError as e:
                raise RuntimeError(str(e))
            if getattr(fp, LIVE, False):
                remember_trimmed(fp, fp.Shape)
            return None
        with Staged(fp) as now, on_trimmed(fp) as built:
            def build():
                groups = edge_groups(fp)
                if groups:
                    build_multi_length(now, lambda wall: original(self, wall), groups)
                else:
                    original(self, now)
            try:
                before(fp)
                try:
                    build()
                except Exception:
                    if getattr(fp, "SWOffsetOn", False) and offsets(fp)[0] < position_offset(fp, fp.SWOffsetFrom) - 1e-9:
                        raise ValueError("Offset: the sheet isn't long enough for the flange to move back that far.")
                    raise
                shaped = fp.SWProfile is not None or (fp.SWLengthEnd == "Up To Vertex" and fp.SWLengthVertex is not None)
                if shaped:
                    after(now, build)
                for _i in range(3):     # with the leg gone the wall can still meet the hem's bend
                    if not getattr(fp, CLEARS, False) or not built.clear(now.Shape):
                        break
                    build()
                    if shaped:
                        after(now, build)
            except ValueError as e:
                raise RuntimeError(str(e))
            wall = now.Shape
            keep_side_bends(now)
            whole = now.Shape
        if getattr(fp, LIVE, False):
            remember_trimmed(fp, wall)      # the wall as built on the trimmed base
        fp.Shape = with_kept(whole, built.kept)
        return None
    cls.execute = execute
