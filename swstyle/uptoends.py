# SPDX-License-Identifier: LGPL-2.1-or-later
"""Up To Surface, Offset From Surface, Up To Next and Up To Body end where they should.

FreeCAD makes such an extrude too long, cuts it with a 1 mm thick slice of the end face and keeps the piece it takes for
the first one. When the seam line of a cylinder, cone or sphere, or the line between the two faces an imported bore is
made of, lies inside the outline, it keeps the wrong ones: only the slice, an extrude right through the part, or one
that goes the other way. The feature reads as valid all the same.

Right after such a rebuild, before anything that uses the feature is rebuilt, its shape is looked at: it has to start
at its sketch and end on the face. When it does not, the same feature is computed once more over a plain depth, split
at the face, and gets the piece that starts at the sketch. Its own settings are put back at once.

When that cannot be made either (a part of the outline goes past the face), the feature has a red mark and a row in
What's Wrong, and OK keeps its page open and says why.

build() does that. draftends uses it too, for a draft up to a face that is not flat and square to the direction.

Offset From Surface: FreeCAD moves the face along the extrude. That is what Translate surface asks for. Without it the end
of a feature with EXACT set runs parallel to a round face: on the cylinder, cone or sphere whose radius is changed by the
offset (parallel()). FreeCAD's own end is then a wrong one, and build() gives the right one.
"""
import math

import FreeCAD as App

from . import nextfill, otherbody, weldnext

TYPES = ("PartDesign::Pad", "PartDesign::Pocket")
UP_TO = ("UpToFace", "UpToFirst", "UpToShape")
KEPT = ("Type", "Type2", "Length", "Length2", "TaperAngle", "TaperAngle2", "SideType", "Reversed", "StartOffset",
        "AlongSketchNormal")
SWITCH = "ExtrudeEndsOnFace"    # Mod/FreeWorks: off = FreeCAD's own result
SHORT = "FwOffsetShort"         # on a feature from an older file: its offset stops short of the face, see offset_way()
EXACT = "SWOffsetExact"         # + "" or "2": without Translate surface the end runs parallel to a round face too
MARK = "FwWrongEnd"             # on a feature that ends at the wrong place: the reason, saved with the file
PAST = "This feature does not end on what it goes up to: a part of its outline may go past it, or it lies the other " \
       "way. Pick another face or End Condition, change the outline or reverse the direction."
UNEVEN = "Up To Next could not follow the part here, so the end is flat: a part of the outline may go past the part. Use " \
         "another End Condition or change the outline."
GONE = "What this feature starts from or ends at in another body was deleted. Edit the feature and pick another face, vertex " \
       "or body."
AWAY = "This feature ends as if the other body it goes up to had not been moved or turned. Edit the feature and pick the face, " \
       "vertex or body again."
TOO_FAR = "The offset is larger than the radius of the round face. Use a smaller one, reverse it, or tick Translate surface."
START = "it does not start flat and square to the direction"
OPEN_END = "it gets wider than the face it goes up to"
CLOSES = "it closes before its end"
_busy = set()


def _fw_log(site, err):
    App.Console.PrintLog("FreeCAD: %s: %s\n" % (site, err))


def enabled():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(SWITCH, True)


def _number(value):
    return float(getattr(value, "Value", value))


def offset_way(obj, n):
    """1.0: a positive Offset of Direction n goes past the face, as FreeCAD means it. -1.0: it stops short of it. FreeCAD 26.3
    does that when the middle of the outline lies beside a flat face and the extrude goes its own way. A new feature goes
    past in both cases; one from a file keeps the end it was saved with (_learn_offsets)."""
    name = SHORT + ("2" if n == 2 else "")
    return -1.0 if getattr(obj, name, False) or name in _told.get(_key(obj), ()) else 1.0


def _offset(obj, n):
    """How far past its face Direction n ends."""
    return offset_way(obj, n) * _number(getattr(obj, "Offset2" if n == 2 else "Offset", 0.0))


def exact(obj, n):
    """Whether Direction n ends parallel to its face, also when that is round (its offset is not 0)."""
    two = "2" if n == 2 else ""
    return bool(getattr(obj, EXACT + two, False)) and not getattr(obj, "SWTranslateSurface" + two, True) and \
        end_of(obj, n) == "UpToFace" and abs(_offset(obj, n)) > 1e-9


def _type(obj, n):
    return obj.Type2 if n == 2 and obj.SideType == "Two sides" else obj.Type


def end_of(obj, n):
    """The End Condition of Direction n."""
    end = _type(obj, n)
    return "UpToFirst" if end == "Length" and weldnext.kept(obj, n) else end


# ------------------------------------------------------------------------------------------ looking at faces
def _grid(face, n=5):
    """Points (u, v) inside the face."""
    u0, u1, v0, v1 = face.ParameterRange
    spots = [(u0 + (u1 - u0) * (i + .5) / n, v0 + (v1 - v0) * (k + .5) / n) for i in range(n) for k in range(n)]
    return [p for p in spots if face.isPartOfDomain(*p)] or spots


def facing(face, way):
    """1.0 or -1.0: the face looks along way or against it. 0.0: a wall, along way. None: partly this, partly that."""
    if face.Surface.TypeId == "Part::GeomPlane":
        along = [face.normalAt(0, 0).dot(way)]
    else:
        along = [face.normalAt(u, v).dot(way) for u, v in _grid(face)]
    if max(abs(a) for a in along) < 1e-6:
        return 0.0
    return 1.0 if min(along) > -1e-6 else -1.0 if max(along) < 1e-6 else None


def flat(faces, up):
    """The height (see rise) of faces that are all flat, square to up and at one height, else None."""
    if not faces or any(f.Surface.TypeId != "Part::GeomPlane" or abs(abs(f.Surface.Axis.dot(up)) / up.Length - 1.0) > 1e-9
                        for f in faces):
        return None
    at = [f.CenterOfMass.dot(up) for f in faces]
    return at[0] if max(at) - min(at) < 1e-5 else None


def ends(tool, way, obj=None):
    """(the faces that end the extrude along way, those that end it the other way, those that do both). obj: the
    feature, whose own draft makes walls that lean."""
    lean = [abs(math.sin(math.radians(_number(getattr(obj, name, 0.0))))) for name in ("TaperAngle", "TaperAngle2")]
    ahead, behind, mixed = [], [], []
    for face in tool.Faces:
        looks = facing(face, way)
        if looks != 0.0 and not any(_leans(face, way, much) for much in lean if much > 1e-6):
            (mixed if looks is None else ahead if looks > 0 else behind).append(face)
    return ahead, behind, mixed


def _leans(face, way, much):
    """Whether this is a drafted wall: it leans as much everywhere."""
    return all(abs(abs(face.normalAt(u, v).dot(way)) - much) < 1e-3 for u, v in _grid(face, 3))


def _reach(shape, up):
    """The (least, most) height of the shape, see rise."""
    turned = shape.copy()
    turned.Placement = App.Placement(App.Vector(), App.Rotation(up, App.Vector(0, 0, 1))).multiply(shape.Placement)
    box = turned.optimalBoundingBox(False)
    return box.ZMin * up.Length, box.ZMax * up.Length


# ------------------------------------------------------------------------------------------ the feature
def start_of(obj, d):
    """Where along d (the body's coordinates) both directions start, or None when that is a picked face."""
    kind = getattr(obj, "StartType", "Profile plane")
    lift = weldnext.start(obj, d) if kind == "Reference" else 0.0
    if lift is None:
        return None
    from . import upbody
    # (a binder's Placement does not say where its shape is)
    at = upbody.profile_shape(obj).Vertexes[0].Point.dot(rise(obj, d))
    return at + float(obj.StartOffset) if kind == "Offset" else at + lift      # FreeCAD's offset goes the extrude's way


def square(obj):
    """Whether the extrude goes square to its sketch."""
    if getattr(obj, "UseCustomVector", False):
        return False
    axis = getattr(obj, "ReferenceAxis", None)
    return not (axis and axis[0] is not None and (list(axis[1]) or [""])[0] not in ("N_Axis", ""))


def rise(obj, d):
    """What the height of a point p is measured with: p.dot(rise) grows by t on the way p + t d, and is the same all over
    the sketch. That is d itself, but for a slanted extrude: this starts flat on its sketch, not square to d."""
    if square(obj):
        return d
    from . import upbody
    outline = upbody.profile_shape(obj)
    plane = outline.Faces[0].Surface if outline.Faces else outline.findPlane()
    lean = plane.Axis.dot(d) if plane is not None and hasattr(plane, "Axis") else 0.0
    return plane.Axis * (1.0 / lean) if abs(lean) > 1e-6 else d


def _onto(p, way, up, start):
    """The point at the height start on the line through p along way."""
    return p + way * (start - p.dot(up))


def _targets(obj, n):
    """The faces Direction n may end on, in the body's coordinates."""
    two = "2" if n == 2 else ""
    end = end_of(obj, n)
    if end == "UpToFirst" and weldnext.kept(obj, n):
        return weldnext.faces(obj, n)
    refs = [getattr(obj, "UpToFace" + two)] if end == "UpToFace" else \
        list(getattr(obj, "UpToShape" + two) or []) if end == "UpToShape" else [(obj.BaseFeature, [])]
    faces = []
    for ref in refs:
        if ref and ref[0] is not None:
            for sub in [s for s in ([ref[1]] if isinstance(ref[1], str) else ref[1]) if s] or [""]:
                faces += _shape_of(ref[0], sub).Faces
    return faces


def _shape_of(obj, sub=""):
    import Part
    return Part.getShape(obj, sub, needSubElement=bool(sub))


def _ending(obj, n, go, faces=None):
    """(the faces that Direction n ends on, how far past them along the extrude it goes, which wall of a round one is
    meant: see _side, None when that is still open). go: the way of Direction n in the feature's own coordinates."""
    faces, offset = faces or _targets(obj, n), _offset(obj, n)
    if not faces or not exact(obj, n) or any(f.Surface.TypeId not in ROUND for f in faces):
        return faces, offset, None
    from . import upbody
    way, d = obj.Placement.Rotation.multVec(go), upbody.own_direction(obj)
    up, start = rise(obj, d), start_of(obj, d)
    rim = [p for edge in upbody.profile_shape(obj).Edges for p in edge.discretize(9)]
    middle = sum(rim, App.Vector()) * (1.0 / len(rim))
    start = middle.dot(up) if start is None else start
    spots = [_onto(middle + (p - middle) * part, d, up, start) for p in rim for part in (0.0, 0.5, 0.99)]
    side = _side(faces[0].Surface, faces, spots, way, start)
    return [parallel(f, offset * side) for f in faces], 0.0, side


def parallel(face, out):
    """A face at the distance out from this round one, everywhere (less than 0: on the side of its axis or middle)."""
    surface = face.Surface.copy()
    u0, u1, v0, v1 = face.ParameterRange
    if surface.TypeId != "Part::GeomCone":
        if surface.Radius + out < 1e-6:
            raise ValueError(TOO_FAR)
        surface.Radius += out
        return surface.toShape(u0, u1, v0, v1)
    lean, tip = surface.SemiAngle, surface.Apex
    tip = tip - surface.Axis * (out / math.sin(lean))       # each cone of the family is the first, moved along its axis
    far = max(abs(v0), abs(v1), 1.0) + abs(out / math.sin(lean)) + 1.0
    side = 1.0 if (surface.value(u0, 0.5 * (v0 + v1)) - surface.Apex).dot(surface.Axis) * lean > 0 else -1.0
    surface.Center = surface.Center + (tip - surface.Apex)
    at = -surface.Radius / math.sin(lean)                   # the tip's v
    return surface.toShape(u0, u1, *sorted((at + side * 1e-3, at + side * (2.0 * far + abs(at)))))


def _family(obj, n, picked):
    """The picked face and the others of its part on the same surface: a round wall is often made of two or more."""
    ref = getattr(obj, "UpToFace2" if n == 2 else "UpToFace")
    return [f for f in _shape_of(ref[0]).Faces if _same_surface(picked.Surface, f)] if ref else []


def _moved(face, back):
    face = face.copy()
    face.Placement = back.multiply(face.Placement)
    return face


# ------------------------------------------------------------------------------------------ surfaces
def _same_surface(surface, face):
    """Whether the face lies on the surface."""
    return face.Surface.TypeId == surface.TypeId and \
        all(_on(surface, face.valueAt(u, v), 1e-5) for u, v in _grid(face, 3))


def _on(surface, p, near):
    try:
        return (surface.value(*surface.parameter(p)) - p).Length < near
    except Exception:
        return False


def _out(surface, p):
    """The way out of a cylinder, cone or sphere at the point p of it."""
    if surface.TypeId == "Part::GeomSphere":
        return (p - surface.Center).normalize()
    axis = surface.Axis
    out = p - surface.Center
    out = out - axis * out.dot(axis)
    if out.Length < 1e-9:
        return axis * -1.0
    out.normalize()
    if surface.TypeId == "Part::GeomCone":
        # Center + (R + v sin) out + v cos axis: the wall leans by the half angle
        lean = surface.SemiAngle
        out = out * math.cos(lean) - axis * math.sin(lean)
    return out


def _hits(surface, p, way):
    """[(t, 1.0 or -1.0)]: p + t way is on the surface, where way leaves it (1.0) or goes in (-1.0)."""
    kind = surface.TypeId
    if kind == "Part::GeomPlane":
        up = surface.Axis.dot(way)
        return [] if abs(up) < 1e-6 else [((surface.Position - p).dot(surface.Axis) / up, 1.0)]
    if kind == "Part::GeomSphere":
        q = p - surface.Center
        a, b, c = 1.0, q.dot(way), q.dot(q) - surface.Radius ** 2
    elif kind == "Part::GeomCylinder":
        axis, q = surface.Axis, p - surface.Center
        w, q = way - axis * way.dot(axis), q - axis * q.dot(axis)
        a, b, c = w.dot(w), q.dot(w), q.dot(q) - surface.Radius ** 2
    else:
        axis, q, cc = surface.Axis, p - surface.Apex, math.cos(surface.SemiAngle) ** 2
        wa, qa = way.dot(axis), q.dot(axis)
        a, b, c = wa * wa - cc, wa * qa - cc * q.dot(way), qa * qa - cc * q.dot(q)
    if abs(a) < 1e-12:
        found = [-c / (2.0 * b)] if abs(b) > 1e-12 else []
    else:
        root = b * b - a * c
        found = [(-b - math.sqrt(root)) / a, (-b + math.sqrt(root)) / a] if root >= 0 else []
    if kind == "Part::GeomCone":        # only the half of the double cone the face is on
        side = (surface.Center - surface.Apex).dot(surface.Axis)
        side = side if abs(side) > 1e-9 else math.copysign(1.0, surface.SemiAngle)
        found = [t for t in found if (p + way * t - surface.Apex).dot(surface.Axis) * side > 0]
    return [(t, 1.0 if _out(surface, p + way * t).dot(way) > 0 else -1.0) for t in sorted(found)]


ROUND = ("Part::GeomCylinder", "Part::GeomCone", "Part::GeomSphere")


def _side(surface, faces, spots, way, start):
    """Which wall of a round surface is meant: -1.0 the one way goes in at, 1.0 the one it comes out at."""
    looks = [_out(surface, f.valueAt(u, v)).dot(way) for f in faces for u, v in _grid(f)]
    looks = [a for a in looks if abs(a) > 1e-3]
    if looks and min(looks) * max(looks) > 0:
        return 1.0 if looks[0] > 0 else -1.0
    first = [_hits(surface, p, way) for p in spots]     # the faces go all round: the first wall after the sketch
    first = [t for hits in first for t, side in hits if side < 0]
    return -1.0 if first and min(first) > 1e-6 else 1.0


def _sheet(surface, side, box, back, way, up, start, grow, offset):
    """(a face on the surface as wide as the outline is there, how far along way it goes), or None.
    box: the outline's, with way as its Z; back turns it to the real place. grow: by how much a draft moves its sides
    out for each mm along way (less than 0: in, so the outline is smaller by the time it gets to the surface)."""
    far = near = start
    for _turn in range(40):
        wide = grow * max((far if grow > 0 else near) - start, 0.0) + 0.02 * box.DiagonalLength + 0.01
        x0, x1, y0, y1 = box.XMin - wide, box.XMax + wide, box.YMin - wide, box.YMax + wide
        if x1 <= x0 or y1 <= y0:
            return None
        spots = [_onto(back.multVec(App.Vector(x0 + (x1 - x0) * i / 10.0, y0 + (y1 - y0) * k / 10.0, 0.0)), way, up, start)
                 for i in range(11) for k in range(11)]
        found = [(p, t) for p in spots for t, s in _hits(surface, p, way) if s == side or surface.TypeId == "Part::GeomPlane"]
        if not found:
            return None
        high, low = start + max(t for _p, t in found), start + min(t for _p, t in found)
        if grow < 0:
            done, far = low <= near + 1e-4 * (1.0 + abs(near)), high
            near = max(near, low)
            if done:
                break
            continue
        if high <= far + 1e-6 * (1.0 + abs(far)):
            break
        if high - start > 1000.0 * (box.DiagonalLength + 1.0):
            return None                 # the outline grows faster than a slanted face goes away from it
        far = high
    sheet = _patch(surface, side, [p + way * t for p, t in found], (spots[0], spots[10], spots[120], spots[110]), way)
    if sheet is None:
        return None
    if side > 0 and surface.TypeId in ROUND:        # the top of a round wall can lie between the spots
        top = max(found, key=lambda some: some[1])[0]
        u, v = (back.multVec(App.Vector(*to)) * wide for to, wide in (((1, 0, 0), x1 - x0), ((0, 1, 0), y1 - y0)))
        for turn in range(6):
            part = 0.05 / 2 ** turn
            for p in [top + u * (part * i) + v * (part * k) for i in (-2, -1, 0, 1, 2) for k in (-2, -1, 0, 1, 2)]:
                p = _onto(p, way, up, start)
                t = max([t for t, s in _hits(surface, p, way) if s == side] or [-math.inf])
                if start + t > far:
                    far, top = start + t, p
    if abs(offset) > 1e-9:
        sheet.translate(way * offset)
    return sheet, far + offset


def _patch(surface, side, spots, corners, way):
    """A face on the surface over the spots, on the wall side says."""
    import Part
    kind = surface.TypeId
    if kind == "Part::GeomPlane":
        around = [p + way * _hits(surface, p, way)[0][0] for p in corners]
        return Part.Face(Part.makePolygon(around + around[:1]))
    if kind == "Part::GeomSphere":
        ball = Part.Sphere()
        ball.Radius, ball.Center = surface.Radius, surface.Center
        ball.Axis = way.cross(App.Vector(1, 0, 0) if abs(way.x) < 0.9 else App.Vector(0, 1, 0)).normalize()
        u = ball.parameter(surface.Center + way * (side * surface.Radius))[0]
        return ball.toShape(u - math.pi / 2, u + math.pi / 2, -math.pi / 2, math.pi / 2)
    axis = surface.Axis
    across = way - axis * way.dot(axis)
    lean = surface.SemiAngle if kind == "Part::GeomCone" else 0.0
    if across.Length < 1e-9:
        half, u = math.pi, 0.0
    else:
        turn = max(-1.0, min(1.0, math.tan(lean) * axis.dot(way) / across.Length))
        half = math.acos(turn) if side > 0 else math.pi - math.acos(turn)
        middle = across.normalize() * side
        if kind == "Part::GeomCone" and surface.Radius < 1e-9:
            at = surface.Apex + axis * math.copysign(1.0, lean) + middle * math.tan(abs(lean))
        else:
            at = surface.Center + middle * surface.Radius
        u = surface.parameter(at)[0]
    half = half - 1e-5 if half < math.pi - 1e-5 else math.pi
    along = [surface.parameter(p)[1] for p in spots]
    more = 0.05 * (max(along) - min(along)) + 0.1
    low, high = min(along) - more, max(along) + more
    if kind == "Part::GeomCone":            # not past its tip
        tip = -surface.Radius / math.sin(lean)
        low, high = (max(low, tip), high) if lean > 0 else (low, min(high, tip))
    return surface.toShape(u - half, u + half, low, high)


def _limits(obj, n, way, up, box, back_turn, start, grow, back, rim, met):
    """One after the other: (faces that end Direction n, how far along way they go). rim: points of the outline. met: the
    faces that end FreeCAD's straight extrude."""
    faces, offset, wall = _ending(obj, n, way)
    if not faces:
        return
    picked = [_moved(face, back) for face in faces]
    surface = picked[0].Surface
    if surface.TypeId in ROUND + ("Part::GeomPlane",) and end_of(obj, n) != "UpToFirst" \
            and all(_same_surface(surface, f) for f in picked[1:]):
        middle = [_onto(back_turn.multVec(App.Vector(box.XMin + (box.XMax - box.XMin) * i / 4.0,
                                                     box.YMin + (box.YMax - box.YMin) * k / 4.0, 0.0)), way, up, start)
                  for i in range(5) for k in range(5)]
        side = wall or (_side(surface, picked, middle, way, start) if surface.TypeId in ROUND else 1.0)
        if grow == 0.0 and not all(any(s == side for _t, s in _hits(surface, p, way)) for p in rim):
            return                      # a part of the outline goes past the surface, however far it is extended
        if wall and any(t < 1e-6 for p in rim for t, s in _hits(surface, _onto(p, way, up, start), way) if s == side):
            return                      # the offset end lies behind a part of the outline
        made = _sheet(surface, side, box, back_turn, way, up, start, grow, offset)
        if made is not None:
            yield [made[0]], made[1]
    if wall:
        return                          # (the moved face is as wide as the outline, or there is none)
    groups = [picked]
    if end_of(obj, n) == "UpToFace":
        groups.append([_moved(face, back) for face in _family(obj, n, faces[0])])
    for faces in groups:
        near = []
        for face in faces:
            if facing(face, way) == 0.0:
                continue
            low, high = _reach(face, up)
            if high > start + 1e-6 and flat([face], up) != start:
                near.append((face, high))
        if near:
            if abs(offset) > 1e-9:
                for face, _high in near:
                    face.translate(way * offset)
            far = max(high for _face, high in near) + offset
            yield [face for face, _high in near], far
            if any(len(face.Wires) > 1 for face, _high in near):        # a hole in the end face does not matter
                yield [_whole(face) for face, _high in near], far
    if grow != 0.0 and met and end_of(obj, n) == _type(obj, n) and met[0].Surface.TypeId in ROUND + ("Part::GeomPlane",) and \
            all(_same_surface(met[0].Surface, f) for f in met[1:]):
        # A draft made the extrude wider than what it ends on: that goes on past its edge, as with Up To Surface. Or it made
        # it close before the farthest of the part's faces: this one is the end. (Not for a boss that ends at a structural
        # member: FreeCAD gives that one a plain depth, so what ends it is not on the member.)
        side = 1.0 if met[0].Surface.TypeId == "Part::GeomPlane" else \
            _side(met[0].Surface, met, [_onto(p, way, up, start) for p in rim], way, start)
        made = _sheet(met[0].Surface, side, box, back_turn, way, up, start, grow, 0.0)
        if made is not None:
            yield [made[0]], made[1]


def _whole(face):
    """The face without its holes."""
    import Part
    if len(face.Wires) < 2:
        return face
    made = Part.Face(face.Surface, face.OuterWire)
    made.validate()
    return made if made.isValid() else face


# ------------------------------------------------------------------------------------------ the shape
def _plain(obj, depths, tapers):
    """The feature computed once over plain depths. True when that worked."""
    obj.Type = "Length"
    obj.Length = depths[0]
    obj.TaperAngle = tapers[0]
    if len(depths) > 1:
        obj.SideType = "Two sides"
        obj.Type2 = "Length"
        obj.Length2 = depths[1]
        obj.TaperAngle2 = tapers[1]
    obj.recompute()
    return obj.isValid() and not obj.AddSubShape.isNull()


def _run(obj, depths, tapers, closes):
    """(depths, the extrude over them), or None. A side that its draft closes early (closes) is made shorter: it may
    meet the nearer of its faces before that."""
    for _turn in range(9 if any(closes) else 1):
        if _plain(obj, depths, tapers):
            return depths, obj.AddSubShape.copy()
        depths = tuple(depth * 0.7 if short else depth for depth, short in zip(depths, closes))
    return None


def _begin(obj, way, up):
    """The height at which both directions start when that is a picked face, or None. FreeCAD starts flat there, also on a
    slanted or round face, so a short straight extrude tells."""
    settings = keep(obj)
    try:
        obj.SideType = "One side"
        # (one that stands free of a body for one solid only is refused, but it is made)
        if not _plain(obj, (1.0,), (0.0, 0.0)) and obj.AddSubShape.isNull():
            return None
        low, high = _reach(obj.AddSubShape, up)
        return flat(ends(obj.AddSubShape, way)[1], up) if high - low < up.Length + 1e-4 else None
    finally:
        put_back(obj, settings)


def through(obj, n, d, start):
    """How far Direction n of a Through All goes: just past the part."""
    base = obj.BaseFeature
    if base is None or base.Shape.isNull():
        return None
    low, high = _reach(base.Shape, rise(obj, d))
    far = max(high - start if n == 1 else start - low, 0.0)
    return far + max(0.01, 0.002 * far)


def build(obj, d, tapers=None):
    """(the feature's shape, what it adds or takes away) in its own coordinates, or the reason there is none. It ends on
    its faces; tapers: the drafts of Direction 1 and 2. Leaves the feature with plain depths: put its settings back."""
    from . import upbody
    back = obj.Placement.inverse()
    way, up = back.Rotation.multVec(d), rise(obj, d)
    lift = obj.Placement.Base.dot(up)
    up = back.Rotation.multVec(up)
    both = obj.SideType != "One side"
    begin = start_of(obj, d)
    tool = obj.AddSubShape.copy()
    if begin is None:
        begin = None if both or tool.isNull() else _start_seen(obj, tool, ends(tool, way)[1], up)
        begin = _begin(obj, way, up) if begin is None else begin
        if begin is None:
            return START
        at = begin + lift
    else:
        at, begin = begin, begin - lift
    if tapers is None:
        tapers = [_number(getattr(obj, name)) if end_of(obj, n) == "Length" or weldnext.kept(obj, n) else 0.0
                  for n, name in ((1, "TaperAngle"), (2, "TaperAngle2"))]
    along = 1.0                         # a depth along the extrude, for each mm that a depth of the feature says
    if not square(obj) and getattr(obj, "AlongSketchNormal", False):
        along, obj.AlongSketchNormal = up.Length, False
    outline = upbody.profile_shape(obj)
    rim = [back.multVec(p) for edge in outline.Edges for p in edge.discretize(9)]
    middle = sum(rim, App.Vector()) * (1.0 / len(rim))
    rim = [p + (middle - p) * 1e-3 for p in rim]        # (one that only touches the surface counts)
    sides = []
    for n, sign in ((1, 1.0), (2, -1.0))[:2 if both else 1]:
        end = end_of(obj, n)
        go, start = way * sign, begin * sign
        if end in UP_TO:
            turn = App.Placement(App.Vector(), App.Rotation(go, App.Vector(0, 0, 1)))
            seen = outline.copy()
            seen.Placement = turn.multiply(back).multiply(outline.Placement)
            grow = math.tan(math.radians(tapers[n - 1]))
            if grow < 0.0:
                grow /= up.Length           # (seen along a slanted extrude the outline gets smaller by less)
            sides.append([(faces, far - start) for faces, far in
                          _limits(obj, n, go, up * sign, seen.optimalBoundingBox(False), turn.inverse(), start, grow, back,
                                  rim, [] if tool.isNull() else ends(tool, go, obj)[0])])
        elif end == "Length":
            sides.append([([], along * _number(obj.Length2 if n == 2 and obj.SideType == "Two sides" else obj.Length))])
        elif end == "ThroughAll":
            sides.append([([], through(obj, n, d, at) or 0.0)])
        else:                           # Up To Vertex: flat, and never wrong
            level = None if tool.isNull() else flat(ends(tool, go, obj)[0], up * sign)
            sides.append([] if level is None else [([], level - start)])
    if not all(sides):
        return OPEN_END
    why, runs = OPEN_END, {}
    straight = not any(abs(t) > 1e-9 for t in tapers)
    for turn in range(max(len(ways) for ways in sides)):
        ways = [some[min(turn, len(some) - 1)] for some in sides]
        # a draft that goes in can close early, so its run is as short as it can be; else one run does for all ways
        fars = [max(far for _f, far in some) if straight else way_[1] for some, way_ in zip(sides, ways)]
        depths = tuple(far + max(0.01, 0.002 * far) if faces else far for (faces, _far), far in zip(ways, fars))
        if min(depths) < 1e-6:
            continue
        if depths not in runs:
            runs[depths] = _run(obj, depths, tapers, [faces and t < -1e-9 for (faces, _far), t in zip(ways, tapers)])
        if runs[depths] is None:
            why = CLOSES
            continue
        whole = depths
        depths, run = runs[whole]
        made = _piece(run, [f for faces, _far in ways for f in faces], up, begin,
                      [depth if faces else None for (faces, _far), depth in zip(ways, depths)])
        if made is not None:
            return _result(obj, made, back)
        why = OPEN_END if depths == whole else CLOSES
    return why


def _split(solid, faces):
    near = [f for f in faces if f.BoundBox.intersect(solid.BoundBox)]
    return [p for some in solid.generalFuse(near)[1][0] for p in some.Solids] if near else [solid]


def _piece(run, faces, up, begin, stops):
    """The part of the long extrude from its start to the faces, or None when it goes past them."""
    import Part
    kept = []
    for piece in (p for one in run.copy().Solids for p in _split(one, faces)):
        low, high = _reach(piece, up)
        if low > begin + 1e-5 or high < begin - 1e-5:
            continue
        if stops[0] is not None and high > begin + stops[0] - 1e-3 or \
                len(stops) > 1 and stops[1] is not None and low < begin - stops[1] + 1e-3:
            return None
        kept.append(piece)
    if not kept or any(not p.isValid() for p in kept):
        return None
    return kept[0] if len(kept) == 1 else Part.makeCompound(kept)


def _result(obj, tool, back):
    base, kind = obj.BaseFeature, obj.Shape.ShapeType
    shape = tool
    if base is not None and not base.Shape.isNull():
        body = base.Shape.copy()
        body.Placement = back.multiply(body.Placement)
        shape = body.cut(tool) if obj.TypeId == "PartDesign::Pocket" else body.fuse(tool)
    if getattr(obj, "Refine", False):
        shape = shape.removeSplitter()
    if len(shape.Solids) == 1 and kind == "Solid":
        shape = shape.Solids[0]
    if shape.isNull() or not shape.isValid() or kind == "Solid" and shape.ShapeType != "Solid":
        return CLOSES
    shape.Placement = obj.Placement.multiply(shape.Placement)
    return shape, tool


def give(obj, made):
    """The feature gets this (shape, tool) in place of FreeCAD's."""
    shape, tool = made
    shape.Tag = obj.ID                  # its names stay as they are, as with a shape FreeCAD made for it
    obj.AddSubShape = tool
    obj.Shape = shape


def keep(obj):
    """(the settings, their equations) that build() changes."""
    kept = {}
    for name in KEPT:
        value = getattr(obj, name)
        kept[name] = float(value.Value) if hasattr(value, "Value") else value
    formulas = [(e[0], e[1]) for e in obj.ExpressionEngine if e[0].lstrip(".") in KEPT]
    for name, _text in formulas:
        obj.setExpression(name, None)       # a depth driven by an equation would come back in the middle
    return kept, formulas


def turn_round(obj):
    """The extrude goes the other way from the same start."""
    obj.Reversed = not obj.Reversed
    if getattr(obj, "StartType", "") == "Offset":
        obj.StartOffset = -_number(obj.StartOffset)


def put_back(obj, settings):
    kept, formulas = settings
    for name, value in kept.items():
        now = getattr(obj, name)
        if (_number(now) if isinstance(value, float) else now) != value:
            setattr(obj, name, value)
    for name, text in formulas:
        obj.setExpression(name, text)


# ------------------------------------------------------------------------------------------ FreeCAD's result
def wrong(obj, d, back=False):
    """What is wrong with FreeCAD's extrude, "" when it goes from its start to its faces. back: against d."""
    begin = start_of(obj, d)
    seen = begin is None                # from a picked face: its shape tells where it starts
    if back:
        d, begin = -d, None if seen else -begin
    tool = obj.AddSubShape
    if tool.isNull() or not tool.Faces:
        return "empty"
    turn, up = obj.Placement.inverse().Rotation, rise(obj, d)
    lift = obj.Placement.Base.dot(up)
    way, up = turn.multVec(d), turn.multVec(up)
    ahead, behind, mixed = ends(tool, way, obj)
    if mixed or not ahead or not behind:
        return "no clear ends"
    if seen:
        begin = _start_seen(obj, tool, behind, up)
        if begin is None:
            return "starts elsewhere" if obj.SideType == "One side" else _runs_off(obj, tool, up, lift)
    else:
        begin -= lift
    near = 1e-4
    if obj.SideType == "One side":
        level = flat(behind, up)
        if level is None or abs(level - begin) > near:
            return "starts elsewhere"
    elif any(_reach(f, up)[1] > begin + near for f in behind):
        return "Direction 2 starts elsewhere"
    if any(_reach(f, up)[0] < begin - near for f in ahead if flat([f], up) is None or flat([f], up) < begin - near):
        return "goes back"
    whole = _area(obj)
    if whole is not None:               # is one of the outlines missing?
        found = sum(f.Area for f in behind) if obj.SideType == "One side" else _inside(tool.slice(up, begin))
        if abs(found - whole) > 1e-4 * whole:
            return "area %g, its outlines %g" % (found, whole)
    for n, faces, sign in ((1, ahead, 1.0), (2, behind, -1.0))[:1 if obj.SideType == "One side" else 2]:
        try:
            if end_of(obj, n) in UP_TO and not _reached(obj, n, faces, way * sign):
                return "Direction %d ends elsewhere" % n
        except ValueError as err:
            return str(err)
    for n, faces in ((1, ahead), (2, behind)):
        if weldnext.uneven(obj, n) and flat(faces, up) is not None:
            return "Direction %d ends flat" % n
    return ""


def _start_seen(obj, tool, behind, up):
    """Where an extrude from a picked face starts (it starts flat, whatever that face is), or None: a single direction at
    the end that it leaves, two directions where the one with a plain depth begins."""
    if obj.SideType == "One side":
        level = flat(behind, up)
        if level is not None:           # not the far end of FreeCAD's endless prism: it starts near the face
            ref = obj.StartReference
            face = _moved(_shape_of(ref[0], (list(ref[1]) or [""])[0]), obj.Placement.inverse())
            low, high = _reach(face, up)
            room = 100.0 * (1.0 + high - low)
            if not low - room < level < high + room:
                return None
        return level
    along = up.Length if not square(obj) and getattr(obj, "AlongSketchNormal", False) else 1.0
    if end_of(obj, 2) == "Length":
        return _reach(tool, up)[0] + along * float(obj.Length2)
    if end_of(obj, 1) == "Length":
        return _reach(tool, up)[1] - along * float(obj.Length)
    return None


def _runs_off(obj, tool, up, lift):
    """What is wrong with two directions from a picked face when neither tells where they start. FreeCAD can miss the next
    face and leave its endless prism, metres long: Up To Next never ends past the part."""
    base = obj.BaseFeature
    if base is None or base.Shape.isNull():
        return ""
    low, high = _reach(base.Shape, obj.Placement.Rotation.multVec(up))
    least, most = _reach(tool, up)
    for n, past in (1, most + lift - high), (2, low - least - lift):
        if end_of(obj, n) == "UpToFirst" and past > 1e-3 + 1e-6 * (high - low):
            return "Direction %d runs past the part" % n
    return ""


def _stands(obj, n):
    """The faces Direction n should end on when some are in another body that was moved or turned, where they really are;
    else []. FreeCAD reads them where they would be in this body (otherbody)."""
    two = "2" if n == 2 else ""
    end = end_of(obj, n)
    refs = [getattr(obj, "UpToFace" + two)] if end == "UpToFace" else list(getattr(obj, "UpToShape" + two) or []) if end == "UpToShape" else []
    faces, away = [], False
    for ref in refs:
        if not ref or ref[0] is None:
            continue
        found = [f for sub in [s for s in ([ref[1]] if isinstance(ref[1], str) else ref[1]) if s] or [""]
                 for f in _shape_of(ref[0], sub).Faces]
        way = otherbody.placed(obj, ref[0])
        if way is None and end == "UpToFace" and ref[0].TypeId == "PartDesign::Plane":
            # Up To Vertex: a hidden plane through the vertex
            held = list(ref[0].AttachmentSupport or [])
            if ref[0].MapMode == "Translate" and len(held) == 1 and any(s.startswith("Vertex") for s in held[0][1]):
                move = otherbody.placed(obj, held[0][0])
                if move is not None:
                    at = _shape_of(held[0][0], held[0][1][0]).Vertexes[0].Point
                    way = App.Placement(move.multVec(at) - at, App.Rotation())
        away = away or way is not None
        faces += found if way is None else [_moved(f, way) for f in found]
    return faces if away else []


def strays(obj, d):
    """Whether the extrude ends beside a face of another body: saved with a plain link to it (FreeWorks 0.5.5 and older,
    FreeCAD), while that body is moved or turned."""
    try:
        targets = {n: _stands(obj, n) for n in (1, 2)[:1 if obj.SideType == "One side" else 2]}
        if not any(targets.values()):
            return False
        way = obj.Placement.inverse().Rotation.multVec(d)
        ahead, behind, _mixed = ends(obj.AddSubShape, way, obj)
        return any(faces and not _reached(obj, n, ahead if n == 1 else behind, way if n == 1 else way * -1.0, faces)
                   for n, faces in targets.items())
    except Exception as err:
        _fw_log("uptoends.py:strays", err)
        return False


def _reached(obj, n, faces, go, targets=None):
    """Whether these ends of the extrude lie on what Direction n goes up to (FreeCAD lets a face go on past its edge)."""
    targets, past, wall = _ending(obj, n, go, targets)
    offset = go * past
    left = []
    for face in faces:                  # (a moved face and a parallel one meet in the middle)
        left += [obj.Placement.multVec(face.valueAt(*at) - offset) for at in _grid(face, 3)[:None if wall else 1]]
    near = 1e-4
    if not targets:
        return True                     # nothing to compare with
    close = [t for t in targets if any(t.BoundBox.isInside(p) for p in left)] if len(targets) > 20 else []
    for target in close + targets:
        surface = target.Surface
        left = [p for p in left if not _on(surface, p, near)]
        if not left:
            return True
    return False


def _area(obj):
    """The area inside the profile's outlines, or None when it has only one outline or picks some of them."""
    from . import upbody
    if isinstance(obj.Profile, tuple) and any(obj.Profile[1]):
        return None
    shape = upbody.profile_shape(obj)
    if shape.Faces:
        return sum(f.Area for f in shape.Faces) if len(shape.Faces) > 1 else None
    return _inside(shape.Wires) if len(shape.Wires) > 1 and all(w.isClosed() for w in shape.Wires) else None


def _inside(wires):
    import Part
    return sum(f.Area for f in Part.makeFace(wires, "Part::FaceMakerBullseye").Faces) if wires else 0.0


def _key(obj):
    return obj.Document.Name, obj.Name


def busy(obj):
    return _key(obj) in _busy


def check(obj):
    """Looks at the extrude FreeCAD has just rebuilt, and gives it the right shape when it is wrong. Returns why that
    did not work, else ""."""
    if not getattr(obj, "Suppressed", False) and otherbody.gone(obj):
        return GONE
    sides = (1, 2)[:1 if obj.SideType == "One side" else 2]
    if getattr(obj, "Suppressed", False) or not any(end_of(obj, n) in UP_TO for n in sides):
        return ""
    import Part
    from . import upbody
    if _key(obj) in _opened and _opened[_key(obj)] != _choice(obj):
        del _opened[_key(obj)]
    d = upbody.own_direction(obj)
    follows = d is not None and nextfill.enabled() and any(nextfill.on(obj, n) for n in sides)
    followed = _follow_part(obj, d) if follows else None
    if followed:
        return ""
    why = wrong(obj, d) if d is not None else ""
    if why == TOO_FAR:
        return why
    if not why:
        if d is not None and strays(obj, d) or otherbody.astray(obj):
            return AWAY
        return UNEVEN if followed is False else ""
    # a single direction goes to its face also when that lies the other way
    turned = len(sides) == 1 and not wrong(obj, d, True)
    if turned and (start_of(obj, d) is None or not _ahead(obj, d, start_of(obj, d)) or _key(obj) in _opened):
        return ""
    App.Console.PrintLog("FreeCAD: %s: made once more up to its faces (%s)\n" % (obj.Label, why))
    key = _key(obj)
    made, own = OPEN_END, (Part.Shape(obj.Shape), obj.AddSubShape)
    _busy.add(key)
    try:
        settings = keep(obj)
        try:
            if len(sides) == 1 and end_of(obj, 1) != "UpToFirst" and not _ahead(obj, d, _measured(obj, d, own)):
                turn_round(obj)
                d = -d
            made = build(obj, d)
        except Exception as err:
            _fw_log("uptoends.py:build", err)
        finally:
            put_back(obj, settings)
        if isinstance(made, str):
            give(obj, own)              # FreeCAD's own again
        else:
            give(obj, made)
        obj.purgeTouched()
    finally:
        _busy.discard(key)
    if isinstance(made, str):
        return "" if turned else PAST
    return UNEVEN if follows and _follow_part(obj, d) is False else ""      # FreeCAD's broken end could not be judged


def _follow_part(obj, d):
    """Up To Next over an uneven part: FreeCAD's flat end is replaced (nextfill). None: it was right; False: it could not be
    made."""
    import Part
    found = nextfill.look(obj, d)
    if found is None:
        return None
    key, own, made = _key(obj), (Part.Shape(obj.Shape), obj.AddSubShape), None
    _busy.add(key)
    try:
        settings = keep(obj)
        try:
            made = nextfill.fill(obj, found)
        except Exception as err:
            _fw_log("uptoends.py:up to next", err)
        finally:
            put_back(obj, settings)
        give(obj, made or own)
        obj.purgeTouched()
    finally:
        _busy.discard(key)
    return made is not None or (None if not nextfill.ends_wrong(obj, found) else False)


def _measured(obj, d, own):
    """start_of, also from a picked face: a short extrude tells. own: the feature's shapes, given back to it."""
    start = start_of(obj, d)
    if start is None:
        turn, up = obj.Placement.inverse().Rotation, rise(obj, d)
        start = _begin(obj, turn.multVec(d), turn.multVec(up))
        give(obj, own)
        start = None if start is None else start + obj.Placement.Base.dot(up)
    return start


def _ahead(obj, d, start):
    """Whether a one-sided extrude finds what it goes up to in its own direction, not only behind its sketch. start: where
    it starts, None when that is not known."""
    from . import upbody
    if start is None:
        return True
    up = rise(obj, d)
    faces = _targets(obj, 1)
    if end_of(obj, 1) == "UpToFace" and len(faces) == 1 and faces[0].Surface.TypeId in ROUND + ("Part::GeomPlane",):
        rim = [p for edge in upbody.profile_shape(obj).Edges for p in edge.discretize(9)]
        middle = sum(rim, App.Vector()) * (1.0 / len(rim))
        level = d * (start - middle.dot(up))
        hits = [t for p in rim for part in (0.0, 0.5, 0.99)
                for t in _through(faces[0], middle + (p - middle) * part + level, d)]
        if hits:
            return max(hits) > 1e-6
        return faces[0].CenterOfMass.dot(up) > start        # the face has to be extended: FreeCAD's own rule
    return any(_reach(face, up)[1] > start + 1e-4 for face in faces)


def _through(face, p, way):
    """[t]: p + t way lies on the face itself."""
    surface = face.Surface
    return [t for t, _side in _hits(surface, p, way) if face.isPartOfDomain(*surface.parameter(p + way * t))]


_opened = {}        # {(document, feature): its choices}: saved going against its own direction
_looked = set()     # documents looked through for those
_unsure = set()     # (document, feature) from a file whose shape did not tell which way its offset goes
_told = {}          # {(document, feature): its marks} learnt at a later rebuild: Undo of that step takes them off the feature


def _choice(obj):
    ref = obj.UpToFace
    return obj.Reversed, obj.Type, obj.SideType, (ref[0].Name, tuple(ref[1])) if ref and ref[0] else None


def _offset_sides(obj):
    """The directions that end at an offset from a face."""
    return [n for n in (1, 2)[:1 if obj.SideType == "One side" else 2]
            if end_of(obj, n) in UP_TO and abs(_offset(obj, n)) > 1e-9 and not exact(obj, n)]


def _learn_offsets(obj):
    """Which way the offsets of a feature from a file go, told by its shape, is kept with the feature. False when the shape
    does not tell."""
    from . import upbody
    d = upbody.own_direction(obj) if obj.isValid() and not obj.AddSubShape.isNull() else None
    if d is None:
        return False
    names = [SHORT + ("2" if n == 2 else "") for n in _offset_sides(obj)]
    was = [bool(getattr(obj, name, False)) for name in names]
    ways = [[bool(k >> i & 1) != old for i, old in enumerate(was)] for k in range(2 ** len(names))]
    backs = (False, True) if obj.SideType == "One side" else (False,)
    for way in ways:                    # as it is now first
        try:
            for name, short in zip(names, way):
                _short(obj, name, short)
            if any(not wrong(obj, d, back) for back in backs):
                return True
        except Exception as err:
            _fw_log("uptoends.py:offset", err)
    for name, short in zip(names, was):
        _short(obj, name, short)
    return False


def _short(obj, name, on):
    """The mark that an offset stops short, without a sign of a change."""
    if bool(getattr(obj, name, False)) == on:
        return
    waiting, gui = "Touched" in obj.State, None
    if App.GuiUp:
        import FreeCADGui as Gui
        gui = Gui.getDocument(obj.Document.Name)
        changed = gui.Modified
    if on:
        if name not in obj.PropertiesList:
            obj.addProperty("App::PropertyBool", name, "Offset From Surface",
                            "A positive offset stops short of the face, as when this file was made", 0, False, True)
        setattr(obj, name, True)
    else:
        obj.removeProperty(name)
    if not waiting:
        obj.purgeTouched()
    if gui is not None:
        gui.Modified = changed


def _look_at(doc):
    """An opened file, before anything in it changes. FreeCAD now and then goes backwards to a face that lies on both sides
    of the sketch. A new feature goes its own way; one saved the other way stays as it is until it is edited."""
    from . import upbody
    if doc.Name in _looked or not enabled():
        return
    _looked.add(doc.Name)
    if doc.FileName:                    # (a new document has no older features)
        for obj in doc.Objects:
            if obj.TypeId in TYPES and _offset_sides(obj):
                try:
                    if not _learn_offsets(obj):
                        _unsure.add(_key(obj))
                except Exception as err:
                    _fw_log("uptoends.py:offsets", err)
    for obj in doc.Objects:
        if obj.TypeId in TYPES and obj.SideType == "One side" and end_of(obj, 1) in UP_TO and obj.isValid() \
                and not obj.AddSubShape.isNull():
            d = upbody.own_direction(obj)
            if d is not None and wrong(obj, d) and not wrong(obj, d, True):
                _opened[_key(obj)] = _choice(obj)


def _forget(doc):
    _looked.discard(doc.Name)
    for key in [k for k in _opened if k[0] == doc.Name]:
        del _opened[key]
    for known in (_unsure, _told):
        for key in [k for k in known if k[0] == doc.Name]:
            _drop(key)


def _drop(key):
    _unsure.discard(key)
    _told.pop(key, None)


def text(obj):
    """Why this feature ends at the wrong place, "" when it does not. FreeCAD's own error has its own words."""
    words = getattr(obj, MARK, "")
    return words if words and "Invalid" not in obj.State else ""


def mark(obj, words):
    if words == getattr(obj, MARK, ""):
        return
    waiting = "Touched" in obj.State
    if MARK not in obj.PropertiesList:
        obj.addProperty("App::PropertyString", MARK, "Part Design", "Why the end is wrong", 0, False, True)
    setattr(obj, MARK, words)
    if not waiting:
        obj.purgeTouched()
    if words:
        App.Console.PrintWarning("FreeCAD: %s: %s\n" % (obj.Label, words))


class _Watch:
    def slotBeforeRecomputeDocument(self, doc):
        try:
            _look_at(doc)
        except Exception as err:
            _fw_log("uptoends.py:opened", err)

    def slotDeletedDocument(self, doc):
        _forget(doc)

    def slotCreatedObject(self, obj):
        if (_unsure or _told) and not getattr(obj.Document, "Transacting", False):
            _drop(_key(obj))        # a new one with the name of one that was deleted

    def slotRecomputedObject(self, obj):
        if getattr(obj, "TypeId", "") not in TYPES or busy(obj):
            return
        try:
            from . import draftends
            if obj.isValid() and not draftends.busy(obj):       # (it computes the feature over plain depths too)
                if enabled() and not obj.Document.Restoring:
                    _look_at(obj.Document)
                    if _key(obj) in _unsure:            # FreeCAD's end, as it was made until now
                        _unsure.discard(_key(obj))
                        if _learn_offsets(obj):
                            _told[_key(obj)] = [name for name in (SHORT, SHORT + "2") if getattr(obj, name, False)]
                    for name in _told.get(_key(obj), ()):
                        _short(obj, name, True)
                mark(obj, check(obj) if enabled() else "")
        except Exception as err:
            _fw_log("uptoends.py:recomputed", err)


WATCH = [None]


def install():
    if WATCH[0] is None:
        WATCH[0] = _Watch()
        App.addDocumentObserver(WATCH[0])
        if App.GuiUp:
            from . import restorehook
            restorehook.on_restored(_look_at)
