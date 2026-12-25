# SPDX-License-Identifier: LGPL-2.1-or-later
"""Faces divided by a Split Line stay divided through later features, as in SOLIDWORKS.

FreeCAD joins all flush faces after every feature (Refine), so the line of a Split Line went with the next Pad, Pocket or
Fillet, and whatever was picked on one half went with it. Refine stays as it is: other flush faces join as before. After a
feature is built, only the lines that a Split Line made and that now lie inside one face are put back into that face.

OpenCascade often cannot draft or shell a part whose wall meets the end of such a line. So the feature right before a
Draft or a Shell stays joined, as it was before this fix, and the line comes back in the Draft or Shell itself. When a
later step uses one half of a divided face, the line stays there too.

Which edges are such lines is kept with each feature (hidden property FwSplitLines: edge numbers of its own shape), so the
next feature needs nothing but its base. Only features made since this fix have it; a saved feature is rebuilt as it was.
Switch SplitLineStays (Mod/FreeWorks, on).

A Draft made right after the Split Line itself has the same trouble. When it fails on whole faces, its page joins the
Split Line's faces too, tries again, and marks the Draft (hidden property FwUnderJoined): as long as it follows, the line
is not in the Split Line's own shape but in the Draft. A Draft of one half of a divided face is left as it is. Lines on
a flat wall go along when the wall is drafted. Switch SplitLineUnderDraft (on)."""

import math
import weakref

import FreeCAD as App
import Part

LINES = "FwSplitLines"
JOINED = "FwUnderJoined"        # on a Draft: built on the part without the line of the Split Line right before it
TOL = 1e-6
MANY = 100
GROWS = ("PartDesign::Draft", "PartDesign::Thickness")      # these move faces: the line is not where it was

_made = set()       # (document, feature) made in this session
_busy = set()       # being built again by _unjoined
_plain = {}         # (document, feature) -> (its shape with lines, the same shape as FreeCAD built it)
_ahead = {}         # (document, feature) -> (its joined shape, the lines it would have): right before a Draft or Shell
_pages = {}         # (document, feature) -> the open Draft or Shell page that works on it
_over = {}          # (document, Draft or Shell) -> the feature it was built on without lines


def _fw_log(site, err):
    try:
        App.Console.PrintLog("FreeCAD splitkeep %s: %s\n" % (site, err))
    except Exception:
        pass


def on(switch="SplitLineStays"):
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(switch, True)
    except Exception:
        return True


# ------------------------------------------------------------------------------------------------ geometry

def _mid(edge):
    return edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2.0)


def _box(shape):
    """The shape's box, with room: once a round face or edge has been drawn, FreeCAD gives the box of its flat pieces."""
    box = App.BoundBox(shape.BoundBox)
    box.enlarge(0.1 * box.DiagonalLength)
    return box


def _near(shape, point, tol=TOL):
    box = _box(shape)
    if not (box.XMin - tol <= point.x <= box.XMax + tol and box.YMin - tol <= point.y <= box.YMax + tol
            and box.ZMin - tol <= point.z <= box.ZMax + tol):
        return False
    return shape.distToShape(Part.Vertex(point))[0] <= tol


def _within(face, point):
    """On the face and not on its border."""
    return _near(face, point) and not any(_near(e, point) for e in face.Edges)


def _boxes_meet(a, b, tol=TOL):
    return _meet(_box(a), _box(b), tol)


def _meet(a, b, tol=TOL):
    return (a.XMin <= b.XMax + tol and b.XMin <= a.XMax + tol and a.YMin <= b.YMax + tol and b.YMin <= a.YMax + tol
            and a.ZMin <= b.ZMax + tol and b.ZMin <= a.ZMax + tol)


def _along(a, b):
    """The two edges run over each other, wholly or in part."""
    return _boxes_meet(a, b) and (_near(a, _mid(b)) or _near(b, _mid(a)))


def _normal(face, point):
    u, v = face.Surface.parameter(point)
    return face.normalAt(u, v)


class _Shape(object):
    """A shape with its edges numbered and the faces on each side of them."""

    def __init__(self, shape):
        self.shape = shape
        self.faces = shape.Faces
        self.edges = shape.Edges
        self.number = {}
        for i, edge in enumerate(self.edges, 1):
            self.number.setdefault(edge.hashCode(), []).append(i)
        self._sides = None
        self._asked = 0

    def find(self, edge):
        """The number of this very edge, or 0."""
        for i in self.number.get(edge.hashCode(), ()):
            if self.edges[i - 1].isSame(edge):
                return i
        return 0

    def sides(self, number):
        if self._sides is None and self._asked < 20:
            self._asked += 1
            return self.shape.ancestorsOfType(self.edges[number - 1], Part.Face)
        if self._sides is None:
            self._sides = {}
            for face in self.faces:
                for edge in face.Edges:
                    i = self.find(edge)
                    if i:
                        self._sides.setdefault(i, []).append(face)
        return self._sides.get(number, [])

    def flush(self, number):
        """This edge divides two faces that go on into each other."""
        sides = self.sides(number)
        if len(sides) != 2 or sides[0].isSame(sides[1]):
            return False
        one, two = sides
        if type(one.Surface) is not type(two.Surface):
            return False
        point = _mid(self.edges[number - 1])
        try:
            return _normal(one, point).getAngle(_normal(two, point)) < 1e-5
        except Exception:
            return False

    def dividers(self):
        return [i for i in range(1, len(self.edges) + 1) if self.flush(i)]


# ------------------------------------------------------------------------------------------------ which edges

def _base(obj):
    return getattr(obj, "BaseFeature", None)


def _shape_of(obj):
    shape = getattr(obj, "Shape", None)
    return shape if shape is not None and not shape.isNull() and shape.Solids else None


def _key(obj):
    return obj.Document.Name, obj.Name


def grows(obj):
    """A Draft or a Shell, FreeCAD's own or FreeWorks'."""
    if obj.TypeId in GROWS:
        return True
    if obj.TypeId != "PartDesign::FeaturePython":
        return False
    from . import multishell, partingdraft
    return bool(multishell.is_multi_shell(obj) or partingdraft.is_parting_draft(obj))


def _next(obj, gone=None):
    for other in obj.InList:
        if other is not gone and other.isDerivedFrom("PartDesign::Feature") and _base(other) is obj:
            return other
    return None


def rests(obj, gone=None):
    """The lines wait for the Draft or Shell that comes right after this feature (or whose page is open on it)."""
    page = _pages.get(_key(obj))
    page = page() if page is not None else None
    if page is not None and not getattr(page, "closing", False):
        return True
    after = _next(obj, gone)
    return after is not None and grows(after) and (not is_split(obj) or getattr(after, JOINED, False))


def _lost(obj):
    """The links to this feature that point at nothing now."""
    out = set()
    for other in obj.InList:
        for name in other.PropertiesList:
            if "LinkSub" not in other.getTypeIdOfProperty(name):
                continue
            if "?" in str(getattr(other, name, "")):
                out.add((other.Name, name))
    return out


def is_split(obj):
    return getattr(obj, "SWStyleKind", "") == "SplitLine" and _base(obj) is not None


def _own(obj):
    """The edges a Split Line put into the faces of its base."""
    before, after = _shape_of(_base(obj)), _shape_of(obj)
    if before is None or after is None:
        return []
    new = _Shape(after)
    return [new.edges[i - 1] for i in _new_lines(_Shape(before), new)]


def _new_lines(old, new):
    kept = set()
    for face in new.faces:
        kept.add(face.hashCode())
    gone = [f for f in old.faces if f.hashCode() not in kept]
    out = []
    for i in range(1, len(new.edges) + 1):
        edge = new.edges[i - 1]
        if old.find(edge) or edge.Degenerated or not new.flush(i):
            continue
        point = _mid(edge)
        if any(_within(f, point) for f in gone):
            out.append(i)
    return out


def _divides(obj, made):
    """The lines a Split Line has in its shape when it does not wait: worked out once more."""
    from . import ownframe
    with ownframe.reading(obj):
        shape, _tool = obj.Proxy.spec(obj).compute(obj, _base(obj).Shape)
    here, old = _Shape(shape), _Shape(_shape_of(_base(obj)))
    return [here.edges[i - 1] for i in sorted(set(_numbers(here, made)) | set(_new_lines(old, here)))]


_older = {}         # (document, feature) -> (its shape, the lines found in it): features without the property


def lines(obj):
    """The edges of the feature's shape that are lines of a Split Line."""
    shape = _shape_of(obj)
    if shape is None:
        return []
    if getattr(obj, "Suppressed", False) and _base(obj) is not None:
        return lines(_base(obj))
    if LINES in obj.PropertiesList and not getattr(obj, LINES) and rests(obj):
        known = _ahead.get(_key(obj))
        if known is None or not known[0].isSame(shape):
            base = _base(obj)
            made = lines(base) if base is not None else []
            known = _ahead[_key(obj)] = (shape, _divides(obj, made) if is_split(obj) else _found(*restored(obj, made)))
        return known[1]
    if LINES in obj.PropertiesList:
        edges = shape.Edges
        return [edges[i - 1] for i in getattr(obj, LINES) if 0 < i <= len(edges)]
    # a feature from an older file: looked up where the Split Lines before it put theirs
    key = _key(obj)
    known = _older.get(key)
    if known is not None and known[0].isSame(shape):
        return known[1]
    made, step, seen = [], obj, set()
    while step is not None and step.Name not in seen:
        seen.add(step.Name)
        if LINES in step.PropertiesList:
            made += lines(step)
            break
        if is_split(step):
            made += _own(step)
        step = _base(step)
    found = []
    if made:
        here = _Shape(shape)
        found = [here.edges[i - 1] for i in _numbers(here, made)]
    _older[key] = (shape, found)
    return found


def _numbers(here, made):
    """The numbers of the dividing edges of a shape that run along the given lines."""
    out, rest = set(), []
    for line in made:
        i = here.find(line)
        if i:
            if here.flush(i):
                out.add(i)
        else:
            rest.append(line)
    if rest:
        for i, edge in enumerate(here.edges, 1):
            if i not in out and not edge.Degenerated and any(_along(line, edge) for line in rest) and here.flush(i):
                out.add(i)
    return sorted(out)


def _found(shape, made):
    """The lines as edges of the shape restored() gave."""
    if shape is None:
        return []
    here = _Shape(shape)
    return [here.edges[i - 1] for i in _numbers(here, made)]


# ------------------------------------------------------------------------------------------------ putting them back

def _pieces(face, made):
    """The parts of the given edges that run inside the face."""
    out, box = [], _box(face)
    for line in made:
        if not _meet(box, _box(line)):
            continue
        try:
            found = face.common(line).Edges
        except Exception:
            continue
        for edge in found:
            if edge.Length > TOL and _within(face, _mid(edge)) and not any(_along(edge, other) for other in out):
                out.append(edge)
    return out


def _loose_ends(face, pieces):
    """[(piece, point)] where a piece stops in the middle of the face."""
    out = []
    for piece in pieces:
        ends = [v.Point for v in piece.Vertexes]
        if len(ends) != 2:
            continue            # a closed line
        for point in ends:
            if any(_near(e, point) for e in face.Edges) or any(_near(p, point) for p in pieces if p is not piece):
                continue
            out.append((piece, point))
    return out


def _led_on(face, piece, point):
    """The line led on from its loose end to the border of the face, along its own curve (a free curve goes straight on)."""
    one, two = piece.FirstParameter, piece.LastParameter
    if piece.valueAt(two).distanceToPoint(point) <= TOL:
        end, sign = two, 1.0
    elif piece.valueAt(one).distanceToPoint(point) <= TOL:
        end, sign = one, -1.0
    else:
        return None
    curve = piece.Curve
    if curve.TypeId in ("Part::GeomCircle", "Part::GeomEllipse"):
        ahead = curve.toShape(two, one + 2.0 * math.pi)
    else:
        way = piece.tangentAt(end) * sign
        ahead = Part.makeLine(point, point + way * (face.BoundBox.DiagonalLength + 1.0))
    parts = [e for e in face.common(ahead).Edges if e.Length > TOL and _within(face, _mid(e))
             and any(v.Point.distanceToPoint(point) <= TOL for v in e.Vertexes)]
    if curve.TypeId in ("Part::GeomCircle", "Part::GeomEllipse") and len(parts) > 1:
        parts = [e for e in parts if _starts_along(e, point, piece.tangentAt(end) * sign)]
    return parts[0] if len(parts) == 1 else None


def _one(piece, ahead, point):
    """The line and what leads it on: one edge if it is straight."""
    if piece.Curve.TypeId != "Part::GeomLine":
        return [piece, ahead]
    ends = [v.Point for e in (piece, ahead) for v in e.Vertexes if v.Point.distanceToPoint(point) > TOL]
    return [Part.makeLine(*ends)] if len(ends) == 2 else [piece, ahead]


def _starts_along(edge, point, way):
    at = edge.FirstParameter if edge.valueAt(edge.FirstParameter).distanceToPoint(point) <= TOL else edge.LastParameter
    tangent = edge.tangentAt(at) * (1.0 if at == edge.FirstParameter else -1.0)
    return tangent.getAngle(way) < 1e-3


def _closed(face, pieces, border):
    """The pieces with no end left inside the face. Where the part has grown past the end of a line, the old border of
    the face leads it on to the new one (without a border, the line goes on by itself); a line that still ends nowhere
    divides nothing and is left out."""
    pieces = list(pieces)
    spare = None
    for _turn in range(200):
        loose = _loose_ends(face, pieces)
        if not loose:
            return pieces
        piece, point = loose[0]
        if border is None:
            ahead = _led_on(face, piece, point)
            pieces = [p for p in pieces if p is not piece]
            if ahead is not None and not any(_along(ahead, p) for p in pieces):
                pieces += _one(piece, ahead, point)
            continue
        if spare is None:
            spare = _pieces(face, border)
        more = [e for e in spare if not any(e is p for p in pieces) and any(v.Point.distanceToPoint(point) <= TOL for v in e.Vertexes)]
        if more:
            pieces.append(min(more, key=lambda e: e.Length))
        else:
            pieces = [p for p in pieces if p is not piece]
            spare = [e for e in spare if e is not piece]
    return []


def _divided(solid, pieces):
    """The solid with the pieces in its faces, or None. Checked are the faces that are new; the others are the very same."""
    result, _parts = solid.generalFuse(pieces, TOL)
    found = result.Solids
    if len(found) != 1:
        return None
    out = found[0]
    old, new = solid.Faces, out.Faces
    were, are = set(f.hashCode() for f in old), set(f.hashCode() for f in new)
    gone = [f for f in old if f.hashCode() not in are]
    came = [f for f in new if f.hashCode() not in were]
    before, after = sum(f.Area for f in gone), sum(f.Area for f in came)
    if len(came) <= len(gone) or abs(after - before) > 1e-9 * max(before, 1.0) or len(out.Shells) != len(solid.Shells) \
            or not all(shell.isClosed() for shell in out.Shells):
        return None
    # these two take seconds on a part or a face with hundreds of holes
    if len(old) < 3 * MANY and abs(out.Volume - solid.Volume) > 1e-9 * abs(solid.Volume):
        return None
    if not all(f.isValid() for f in came if len(f.Wires) < MANY):
        return None
    return out


def _moved(edge, place):
    edge = Part.Shape(edge)
    edge.Placement = place.multiply(edge.Placement)
    return edge


def _unjoined(obj):
    """The feature's shape before Refine, by building it once more without."""
    shape, key = obj.Shape, _key(obj)
    _busy.add(key)
    try:
        obj.purgeTouched()
        obj.Refine = False
        obj.recompute()
        return obj.Shape if obj.isValid() else None
    finally:
        obj.Refine = True
        obj.Shape = shape
        obj.purgeTouched()
        _busy.discard(key)


def _outward(known, here, made, thick):
    """The lines whose face a shell has moved outward, moved with it."""
    out = []
    for line in made:
        point = _mid(line)
        if any(_near(f, point) for f in here.faces):
            continue
        for face in known.faces:
            if type(face.Surface) is Part.Plane and _near(face, point):
                out.append(_moved(line, App.Placement(_normal(face, point) * thick, App.Rotation())))
                break
    return out


def _pull(obj):
    """The direction a Draft pulls in, in the coordinates of its body, or None."""
    try:
        plane, subs = obj.NeutralPlane
        name = subs[0] if subs else ""
        if name:
            return plane.Shape.getElement(name).normalAt(0, 0)
        return plane.Placement.Rotation.multVec(App.Vector(0, 0, 1))
    except Exception:
        return None


def _on_cone(wall, cone, line, pull):
    """The line of a round wall on the cone that a Draft made of the wall, each height as it was, or None."""
    axis, center = wall.Surface.Axis, wall.Surface.Center
    if abs(axis.dot(pull)) < 1.0 - 1e-9 or abs(cone.Axis.dot(axis)) < 1.0 - 1e-9 \
            or (cone.Center - center).cross(axis).Length > TOL:
        return None

    def over(point):
        middle = center + axis * (point - center).dot(axis)
        radius = abs((middle - cone.Apex).dot(axis) * math.tan(cone.SemiAngle))
        return middle + (point - middle).normalize() * radius
    curve = line.Curve
    if type(curve) is Part.Circle and abs(curve.Axis.dot(axis)) > 1.0 - 1e-9:
        ring = curve.copy()
        ring.Radius = over(_mid(line)).distanceToPoint(curve.Center)
        return ring.toShape(line.FirstParameter, line.LastParameter)
    if type(curve) is Part.Line:
        return Part.makeLine(over(line.firstVertex().Point), over(line.lastVertex().Point))
    points = [over(point) for point in line.discretize(400)]
    path = Part.BSplineCurve()
    if points[0].distanceToPoint(points[-1]) <= TOL:
        path.interpolate(points[:-1], PeriodicFlag=True)
    else:
        path.interpolate(points)
    return path.toShape()


def _leaned(known, here, made, pull):
    """The lines on flat and round walls that a Draft has turned, moved over to the turned wall. The height over the
    neutral plane stays as it is."""
    out = []
    if pull is None:
        return out
    old = set(f.hashCode() for f in known.faces)
    turned = [f for f in here.faces if f.hashCode() not in old and type(f.Surface) is Part.Plane]
    cones = [f for f in here.faces if f.hashCode() not in old and type(f.Surface) is Part.Cone]
    for line in made:
        point = _mid(line)
        if any(_near(f, point) for f in here.faces):
            continue
        found = []
        for wall in known.faces:
            round_ = type(wall.Surface) in (Part.Cylinder, Part.Cone)
            if not round_ and type(wall.Surface) is not Part.Plane or not _near(wall, point):
                continue
            normal = _normal(wall, point)
            if round_:
                for face in cones:
                    edge = _on_cone(wall, face.Surface, line, pull)
                    if edge is not None and _normal(face, _mid(edge)).dot(normal) > 0.0 and face.common(edge).Edges:
                        found.append((_mid(edge).distanceToPoint(point), len(found), edge))
                break
            way = normal - pull * normal.dot(pull)
            if way.Length < 1e-6:
                continue
            for face in turned:
                if face.normalAt(0, 0).dot(normal) <= 0.0:
                    continue
                for edge in face.makeParallelProjection(line, way).Edges:
                    if edge.Length > TOL and _near(face, _mid(edge)):
                        found.append((_mid(edge).distanceToPoint(point), len(found), edge))
            break
        if found:
            nearest = min(found)[0]
            out += [edge for far, _n, edge in found if far <= nearest + max(1.0, nearest)]
    return out


def restored(obj, made):
    """(the shape with the lines back in its faces or None, the lines as they run now)."""
    shape, base = obj.Shape, _shape_of(_base(obj))
    here = _Shape(shape)
    missing = [line for line in made if not here.find(line)]
    if not missing:
        return None, made
    known = _Shape(base)
    missing = missing + _mirrored(obj, made) + _scaled(obj, missing)
    asis = _twins(here, known) if len(shape.Solids) > 1 or len(known.shape.Solids) > 1 or getattr(obj, "Proxy", None) else {}
    old = set(f.hashCode() for f in known.faces)
    changed = [f for f in here.faces if f.hashCode() not in old]
    border = [e for e in known.edges if not e.Degenerated]
    if grows(obj) and not any(known.find(line) for line in made):
        # built on the joined part: the lines are not in its faces yet
        changed, border = here.faces, None
        if obj.TypeId == "PartDesign::Thickness":
            missing = missing + _outward(known, here, missing, obj.Value.Value)
        elif obj.TypeId == "PartDesign::Draft" and on("SplitLineUnderDraft"):
            missing = missing + _leaned(known, here, missing, _pull(obj))
    elif obj.TypeId in GROWS and getattr(obj, "Refine", False):
        before = _unjoined(obj)
        if before is not None:
            loose = _Shape(before)
            missing = [loose.edges[i - 1] for i in loose.dividers()]
            made, border = made + missing, []
    added = []
    # worked out without the shape's placement, which goes back on: it is the feature's own as well
    bare, back = Part.Shape(shape), shape.Placement.inverse()
    bare.Placement = App.Placement()
    solids = bare.Solids
    changed = set(f.hashCode() for f in changed)
    boxed = [(line, _box(line)) for line in missing]
    for k, solid in enumerate(shape.Solids):
        if k in asis:
            continue            # its lines are still in it, wherever it went
        pieces = []
        for face in solid.Faces:
            if face.hashCode() not in changed:
                continue
            box = _box(face)
            inside = _pieces(face, [line for line, its in boxed if _meet(box, its)])
            if inside:
                pieces += _closed(face, inside, border)
        if not pieces:
            continue
        out = _divided(solids[k], [_moved(piece, back) for piece in pieces])
        if out is not None:
            solids[k] = out
            added += pieces
    if not added:
        return None, made
    whole = solids[0] if shape.ShapeType == "Solid" else Part.makeCompound(solids)
    if shape.ShapeType == "Solid":
        whole.Placement = shape.Placement.multiply(whole.Placement)
    else:
        whole.Placement = shape.Placement
    return whole, made + added


def _twins(here, known):
    """{number of a solid of here: number of the solid of known it is as it was, or moved, turned, mirrored or scaled}.
    Such a solid has its edges in the order of the one it came from."""
    def size(solid):
        return solid.countElement("Face"), solid.countElement("Edge"), solid.countElement("Vertex")
    olds = [(k, solid, size(solid)) for k, solid in enumerate(known.shape.Solids)]
    out = {}
    for n, solid in enumerate(here.shape.Solids):
        mine, lengths = size(solid), None
        for k, old, its in olds:
            if its != mine:
                continue
            if not solid.isSame(old):
                if lengths is None:
                    lengths = [e.Length for e in solid.Edges]
                before = [e.Length for e in old.Edges]
                scale = lengths[0] / before[0] if before[0] > TOL else 1.0
                if any(abs(a - b * scale) > 1e-6 * max(1.0, a) for a, b in zip(lengths, before)):
                    continue
            out[n] = k
            break
    return out


def _copied(here, known, made, have):
    """The numbers of the lines on bodies that were moved, copied, mirrored or scaled as they are."""
    solids, olds, out = here.shape.Solids, known.shape.Solids, []
    for n, k in _twins(here, known).items():
        its = [i for i, e in enumerate(olds[k].Edges) if any(e.isSame(line) for line in made)]
        numbers = [here.find(e) for i, e in enumerate(solids[n].Edges) if i in its]
        out += [i for i in numbers if i not in have and here.flush(i)]
    return out


def _mirrored(obj, made):
    """The lines about the mirror planes too, when whole bodies are mirrored and joined to their copies."""
    from . import multibody, patterns
    try:
        proxy = getattr(obj, "Proxy", None)
        if isinstance(proxy, multibody.MirrorBody):
            planes, second = [proxy.plane(obj)] if obj.Merge else [], []
        elif getattr(obj, "SWStyleKind", "") == patterns.MIRROR.internal and (obj.Whole or getattr(obj, "Bodies", None)):
            planes, second = patterns._planes_of(obj, "Plane"), patterns._planes_of(obj, "Plane2")
        else:
            return []
        out = [line.mirror(*planes[0]).Edges[0] for line in made] if planes and planes[0] else []
        for plane in second:
            out += [line.mirror(*plane).Edges[0] for line in made + ([] if getattr(obj, "SeedOnly", False) else out[:len(made)])]
        return out
    except Exception as err:
        _fw_log("mirror", err)
        return []


def _scaled(obj, missing):
    """The lines as a Scale has them. (Scaled along X, Y and Z by themselves, the faces are free ones: never joined.)"""
    if getattr(obj, "SWStyleKind", "") != "Scale" or not obj.Uniform:
        return []
    from . import directfeatures, ownframe
    try:
        with ownframe.reading(obj):
            center = directfeatures.scale_center(obj, _base(obj).Shape)
        out = [line.copy() for line in missing]
        for line in out:
            line.scale(obj.Factor, center)
        return out
    except Exception as err:
        _fw_log("scale", err)
        return []


# ------------------------------------------------------------------------------------------------ observer

def _store(obj, numbers):
    if LINES not in obj.PropertiesList:
        obj.addProperty("App::PropertyIntegerList", LINES, "Base", "Edges of this feature that are lines of a Split Line",
                        0, True, True)
    if list(getattr(obj, LINES)) != list(numbers):
        setattr(obj, LINES, list(numbers))


def keep(obj):
    """Called when a feature of a body was built."""
    base = _base(obj)
    marked = LINES in obj.PropertiesList
    if base is None and not marked:
        return
    if not marked and _key(obj) not in _made \
            and not (LINES in base.PropertiesList and getattr(base, LINES)):
        return
    if _shape_of(obj) is None or getattr(obj, "Suppressed", False):
        return
    made = lines(base) if base is not None else []
    if is_split(obj):
        here = _Shape(obj.Shape)
        found = set(_numbers(here, made)) | set(here.find(e) for e in _own(obj))
        if rests(obj):
            _join(obj, [here.edges[i - 1] for i in sorted(found - {0})])
        else:
            _store(obj, sorted(found - {0}))
        return
    if not made:
        if marked:
            _store(obj, [])
        return
    waiting = getattr(obj.Document, "Recomputing", False)
    plain = obj.Shape
    shape, now = restored(obj, made)
    rested = False
    if shape is None and getattr(_next(obj), JOINED, False) and grows(_next(obj)):
        _join(obj, now)             # a Draft that kept the line of the Split Line under it, right before one that can't
        return
    if shape is not None:
        wait = rests(obj)
        if wait:
            obj.Shape = plain       # set as before_page() does it, so that FreeCAD's names for the faces are the same
        lost = _lost(obj) if wait else ()
        if not wait or lost:
            obj.Shape = shape
            if lost and _lost(obj) >= lost:
                obj.Shape = plain       # they were lost before: the line would not bring them back
                lost = ()
        if wait and not lost:
            _ahead[_key(obj)] = (obj.Shape, _found(shape, now))
            _wait(obj)
            rested = True
        else:
            _plain[_key(obj)] = (obj.Shape, plain)
    numbers = []
    if not rested:
        here = _Shape(obj.Shape)
        numbers = _numbers(here, now)
        if len(here.shape.Solids) > 1 or getattr(obj, "Proxy", None):
            numbers = sorted(numbers + _copied(here, _Shape(_shape_of(base)), made, set(numbers)))
    _store(obj, numbers)
    if not waiting:
        obj.purgeTouched()


def _join(obj, found):
    """The Split Line's own shape without lines; the Draft after it puts them back."""
    plain = obj.Shape.removeSplitter()
    if not plain.Placement.isSame(obj.Placement, 1e-9):
        raise RuntimeError("placement")
    obj.Shape = plain
    _ahead[_key(obj)] = (obj.Shape, found)
    _store(obj, [])
    _wait(obj)
    if not getattr(obj.Document, "Recomputing", False):
        obj.purgeTouched()


def _halves(shape, name):
    """The names of the faces that a line divides from this one, and those from them, itself included."""
    here = _Shape(shape)
    done, todo = set(), [shape.getElement(name)]
    names = dict((f.hashCode(), "Face%d" % i) for i, f in enumerate(here.faces, 1))
    while todo:
        face = todo.pop()
        its = names.get(face.hashCode())
        if its is None or its in done:
            continue
        done.add(its)
        for edge in face.Edges:
            i = here.find(edge)
            if i and here.flush(i):
                todo += here.sides(i)
    return done


def _holds_line(base):
    """A Split Line, or a Draft right after one with the line still in its shape."""
    return is_split(base) or base.TypeId == "PartDesign::Draft" and bool(getattr(base, LINES, None))


def joined_instead(page):
    """The Draft of an open page failed right after a Split Line, or after a Draft that kept its line: the faces are
    joined and the page builds once more. False when that is of no use: another feature is under it, or half a face is
    picked."""
    base, draft = page.base, page.feature
    try:
        if not on() or not on("SplitLineUnderDraft") or base is None or draft is None or draft.TypeId != "PartDesign::Draft" \
                or not _holds_line(base) or getattr(draft, JOINED, False):
            return False
        key, before = _key(base), base.Shape
        picks = [n for n in page.items if n.startswith("Face")]
        for name in picks:
            if not _halves(before, name) <= set(picks):
                return False
        found = lines(base)
        _join(base, found)
        _pages[key] = weakref.ref(page)
        draft.addProperty("App::PropertyBool", JOINED, "Base", "Built on the part without the line of the Split Line before it",
                          0, True, True)
        setattr(draft, JOINED, True)
        page.line_joined = True
        page.items = _renamed(before, base.Shape, page.items)
        if page.plane is not None and page.plane[0] is base:
            page.plane = (base, _renamed(before, base.Shape, [page.plane[1]])[0])
        return True
    except Exception as err:
        _fw_log("joined", err)
        return False


def line_back(page):
    """The page has taken its Draft away (another type of draft, or nothing picked): the Split Line has its line again."""
    base = page.base
    try:
        if base is None or not (is_split(base) or getattr(page, "line_joined", False)) or _pages.pop(_key(base), None) is None:
            return
        before = base.Shape
        base.recompute()
        base.purgeTouched()
        page.items = _renamed(before, base.Shape, page.items)
        if page.plane is not None and page.plane[0] is base:
            page.plane = (base, _renamed(before, base.Shape, [page.plane[1]])[0])
    except Exception as err:
        _fw_log("line back", err)


def _renamed(before, after, names):
    out = []
    for name in names:
        for new in _same_places(before, after, name):
            if new not in out:
                out.append(new)
    return out


def _same_places(before, after, name):
    """The names of the faces of `after` that `name` is in `before`: one, or the parts it is divided into."""
    whole = _same_place(before, after, name)
    if not name.startswith("Face"):
        return [whole]
    old = before.getElement(name)
    if whole != name or (whole[4:].isdigit() and int(whole[4:]) <= len(after.Faces)
                         and abs(after.getElement(whole).Area - old.Area) < TOL * max(1.0, old.Area)
                         and after.getElement(whole).CenterOfMass.distanceToPoint(old.CenterOfMass) < 1e-4):
        return [whole]
    parts = []
    for i, face in enumerate(after.Faces, 1):
        if _boxes_meet(face, old) and all(_near(old, _mid(e)) for e in face.Edges if not e.Degenerated):
            parts.append("Face%d" % i)
    return parts or [name]


def _wait(obj):
    after = _next(obj)
    if after is not None:
        _over[_key(after)] = obj.Name


def before_page(page, picks):
    """A Draft or Shell page opens on page.base: the feature under it is joined first, inside the page's own Undo step, so
    Cancel brings the line back. Returns the picks with their names in the joined shape."""
    picks = list(picks)
    base = page.base
    try:
        if base is None or not on() or is_split(base) or not getattr(base, LINES, None):
            return picks
        key, before, numbers = _key(base), base.Shape, list(getattr(base, LINES))
        lost = _lost(base)
        found = lines(base)
        known = _plain.get(key)
        _pages[key] = weakref.ref(page)
        if known is not None and known[0].isSame(before):
            base.Shape = known[1]
            _ahead[key] = (base.Shape, found)
            _store(base, [])
        else:
            base.recompute()
        if _lost(base) - lost or not base.isValid():
            del _pages[key]
            base.Shape = before
            _store(base, numbers)
        base.purgeTouched()
        if key not in _pages:
            return picks
        return [(obj, _same_place(before, base.Shape, sub) if obj is base or obj in base.InList else sub)
                for obj, sub in picks]
    except Exception as err:
        _fw_log("page", err)
        return picks


def _same_place(before, after, name):
    """The name of the face or edge of `after` that lies where `name` lies in `before`."""
    kind = name[:4]
    if kind not in ("Face", "Edge") or not name[4:].isdigit():
        return name
    try:
        old = before.getElement(name)
        new = after.Faces if kind == "Face" else after.Edges
        for i, other in enumerate(new, 1):
            if other.isSame(old):
                return "%s%d" % (kind, i)
        points = [_mid(e) for e in old.Edges if not e.Degenerated] if kind == "Face" else [_mid(old)]
        some = points[::max(1, len(points) // 8)]       # a face with hundreds of holes takes seconds with all of them
        found = [i for i, other in enumerate(new, 1) if all(_near(other, point) for point in some)]
        for i in found:
            if (len(found) == 1 and (kind == "Edge" or new[i - 1].Area > old.Area * (1.0 - 1e-9))) \
                    or all(_near(new[i - 1], point) for point in points):
                return "%s%d" % (kind, i)
    except Exception as err:
        _fw_log("pick", err)
    return name


class _Observer(object):
    def slotCreatedObject(self, obj):
        try:
            if obj.isDerivedFrom("PartDesign::Feature") and not getattr(obj.Document, "Restoring", False):
                _made.add(_key(obj))
        except Exception as err:
            _fw_log("new feature", err)

    def slotRecomputedObject(self, obj):
        try:
            if not obj.isDerivedFrom("PartDesign::Feature") or obj.TypeId in ("PartDesign::Body", "PartDesign::FeatureBase") \
                    or _key(obj) in _busy or "Invalid" in obj.State or not on():
                return
            keep(obj)
        except Exception as err:
            _fw_log("built", err)

    def slotAbortTransaction(self, doc):
        """Cancel on the page: its Undo step took the lines back into the feature under it."""
        for key in [k for k in _pages if k[0] == doc.Name]:
            del _pages[key]
            under = doc.getObject(key[1])
            if under is not None:
                under.purgeTouched()

    def slotDeletedObject(self, obj):
        try:
            key = _key(obj)
            _made.discard(key)
            for table in (_older, _plain, _ahead):
                table.pop(key, None)
            under = obj.Document.getObject(_over.get(key, "") or "-")
            if under is None and obj.isDerivedFrom("PartDesign::Feature") and grows(obj):       # not rebuilt since it was opened
                under = _base(obj)
                if under is not None and (LINES not in under.PropertiesList or getattr(under, LINES)):
                    under = None
            if under is not None and not rests(under, gone=obj) and not getattr(obj.Document, "Transacting", False):
                under.touch()       # its lines come back with the next rebuild
        except Exception as err:
            _fw_log("deleted", err)

    def slotDeletedDocument(self, doc):
        for key in [k for k in _made if k[0] == doc.Name]:
            _made.discard(key)
        for table in (_older, _plain, _ahead, _pages, _over):
            for key in [k for k in table if k[0] == doc.Name]:
                table.pop(key, None)


WATCH = [None]


def install():
    if WATCH[0] is None:
        WATCH[0] = _Observer()
        App.addDocumentObserver(WATCH[0])
