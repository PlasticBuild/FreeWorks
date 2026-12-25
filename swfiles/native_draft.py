# SPDX-License-Identifier: LGPL-2.1-or-later
"""Rebuild a SOLIDWORKS neutral-plane draft as an editable Draft on the faces the file names.

The file gives one point on every drafted face or its name, the drafted faces each of them meets, the neutral face or
plane, the direction and the angle (sldtree.native_draft). Each face must be the only one at its point or with its name,
the faces must meet the way the file says, and only the direction that leans them the way the file says is kept. Anything else raises, and the
feature is reported as not rebuilt."""
from __future__ import annotations

import math

import FreeCAD as App
import Part

_TOLERANCE = 1e-6


def _at(shape, draft, point):
    """The faces at a point that can be drafted: a round face can only when its axis runs along the direction."""
    vertex, along = Part.Vertex(App.Vector(*point)), App.Vector(*draft["neutral_normal"])
    return [number for number, face in enumerate(shape.Faces, 1) if face.distToShape(vertex)[0] < _TOLERANCE
            and not (isinstance(face.Surface, Part.Cylinder) and face.Surface.Axis.cross(along).Length > _TOLERANCE)]


def _meet(one, other):
    return any(a.isSame(b) for a in one.Edges for b in other.Edges)


def _with_points(rebuilder, shape, draft):
    """The draft with a point on each of its faces, for a file that gives the names of the faces only."""
    from .open_faces import numbers_of
    corner, along = App.Vector(*draft["neutral_point"]), App.Vector(*draft["neutral_normal"])
    points = []
    for row in draft["named"]:
        numbers = numbers_of(rebuilder, row)
        for other in row["near"] if len(numbers) > 1 else ():
            # a cut in between has left two pieces of the side: the one that meets the faces named beside it
            beside = [shape.Faces[number - 1] for number in numbers_of(rebuilder, other)]
            numbers = [number for number in numbers if any(_meet(shape.Faces[number - 1], face) for face in beside)] or numbers
        if len(numbers) != 1:
            raise ValueError("a drafted face is not one face of the body")
        face = shape.Faces[numbers[0] - 1]
        u0, u1, v0, v1 = face.ParameterRange
        on_face = [point for a in (.13, .31, .5, .69, .87) for b in (.13, .31, .5, .69, .87)
                   for point in [face.valueAt(u0 + a * (u1 - u0), v0 + b * (v1 - v0))] if face.isInside(point, 1e-6, False)]
        if not on_face:
            raise ValueError("a drafted face has no point to go by")
        points.append(max(on_face, key=lambda point: abs((point - corner).dot(along))))
    return {**draft, "faces": [list(point) for point in points]}


def _drafted_faces(shape, draft):
    """Face numbers in the order of the file."""
    found = [_at(shape, draft, point) for point in draft["faces"]]
    if any(len(numbers) != 1 for numbers in found):
        raise ValueError("a drafted face is not at the point the file gives")
    numbers = [row[0] for row in found]
    if len(set(numbers)) != len(numbers):
        raise ValueError("two points of the file are on the same drafted face")
    for own, beside in zip(numbers, draft["beside"], strict=True):
        if not all(_meet(shape.Faces[own - 1], shape.Faces[numbers[other] - 1]) for other in beside):
            raise ValueError("the drafted faces do not meet the way the file says")
    return numbers


def _neutral_face(shape, draft, drafted):
    """The one flat face on the neutral plane, facing the way the file says, that the drafted faces stand on."""
    corner, normal = App.Vector(*draft["neutral_point"]), App.Vector(*draft["neutral_normal"])
    standing = [shape.Faces[drafted[number] - 1] for number in draft["on_neutral"]]
    found = []
    for number, face in enumerate(shape.Faces, 1):
        if isinstance(face.Surface, Part.Plane) and (face.normalAt(0, 0) - normal).Length < _TOLERANCE \
                and abs((face.CenterOfMass - corner).dot(normal)) < _TOLERANCE and number not in drafted \
                and all(_meet(face, other) for other in standing):
            found.append(number)
    if len(found) != 1:
        raise ValueError("the neutral face of the draft is not one face of the body")
    return found[0]


def _neutral_plane(rebuilder, draft):
    """The reference plane the file names; one of the three planes of the origin when the part has no other of that name."""
    made = rebuilder.made.get(draft["neutral_plane"])
    planes = [made] if made is not None else [o for o in rebuilder.body.Origin.OriginFeatures if o.TypeId == "App::Plane"]
    corner, normal = App.Vector(*draft["neutral_point"]), App.Vector(*draft["neutral_normal"])
    found = []
    for plane in planes:
        axis = plane.Placement.Rotation.multVec(App.Vector(0, 0, 1))
        if axis.cross(normal).Length < _TOLERANCE and abs((plane.Placement.Base - corner).dot(normal)) < _TOLERANCE:
            found.append(plane)
    if len(found) != 1:
        raise ValueError("the neutral plane of the draft is not where the file has it")
    return found[0]


def _leaning_points(shape, draft, drafted):
    """Where the drafted face at each point must be afterwards: (point, outward normal)."""
    corner, along = App.Vector(*draft["neutral_point"]), App.Vector(*draft["neutral_normal"])
    if draft["reverse"]:
        along = along * -1
    angle, rows = draft["angle"], []
    for number, point in zip(drafted, draft["faces"], strict=True):
        face, point = shape.Faces[number - 1], App.Vector(*point)
        if not isinstance(face.Surface, (Part.Plane, Part.Cylinder)):
            raise ValueError("a drafted face is neither flat nor round")
        out = face.normalAt(*face.Surface.parameter(point))
        if abs(out.dot(along)) > _TOLERANCE:
            raise ValueError("a drafted face does not stand upright on the neutral plane")
        inward = (point - corner).dot(along) * math.tan(angle)
        rows.append((point - out * inward, out * math.cos(angle) + along * math.sin(angle)))
    return rows


def _leans(shape, rows):
    """Every drafted face has moved to where the file puts it."""
    if shape.isNull() or not shape.isValid():
        return False
    flat = [face for face in shape.Faces if isinstance(face.Surface, (Part.Plane, Part.Cone))]
    for point, out in rows:
        for face in flat:
            u, v = face.Surface.parameter(point)
            if (face.Surface.value(u, v) - point).Length < _TOLERANCE and (face.normalAt(u, v) - out).Length < _TOLERANCE:
                break
        else:
            return False
    return True


def _pairs(before, drafted, shape, rows):
    """[(face before, face after), ...] of the drafted faces, for the names that mean them (named_faces.py)."""
    pairs = []
    for number, (point, out) in zip(drafted, rows, strict=True):
        for face in shape.Faces:
            if isinstance(face.Surface, (Part.Plane, Part.Cone)):
                u, v = face.Surface.parameter(point)
                if (face.Surface.value(u, v) - point).Length < _TOLERANCE and (face.normalAt(u, v) - out).Length < _TOLERANCE:
                    pairs.append((before.Faces[number - 1], face))
                    break
    return pairs


def _walls_once(rows):
    """The rows without those of the second wall of a rib. The file numbers the two walls, but not which is which: that
    doesn't matter when both are drafted along the same sides, and _named gives both."""
    walls = {}
    for row in rows:
        if row.get("wall"):
            walls.setdefault(row["feature"], {}).setdefault(row["name"][2], []).append(row["across"]["name"])
    for sides in walls.values():
        if len(sides) != 2 or len({tuple(sorted(names)) for names in sides.values()}) != 1:
            raise ValueError("the walls of a rib are not drafted along the same edges")
    return [row for row in rows if not row.get("wall") or row["name"][2] == 1]


def _named(rebuilder, shape, row):
    """The numbers of the faces of the body that a row of the reader names; of a rib too, see _made_by_rib there."""
    from .open_faces import numbers_of, points_of, through
    rib = rebuilder.made.get(row["feature"])
    sk = getattr(rib, "Sketch", None)
    if sk is None:
        return numbers_of(rebuilder, row)
    if not row.get("wall"):
        points = points_of(rebuilder, sk, row["segments"][0])
        return [number for number, face in enumerate(shape.Faces, 1) if points and through(face, points)]
    normal = sk.Placement.Rotation.multVec(App.Vector(0, 0, 1))
    middles = [edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2) for edge in sk.Shape.Edges]
    walls = []
    for number, face in enumerate(shape.Faces, 1):
        if isinstance(face.Surface, Part.Plane) and face.Surface.Axis.cross(normal).Length < _TOLERANCE:
            away = normal * (face.Vertexes[0].Point - middles[0]).dot(normal)
            if away.Length < 1.001 * rib.Thickness.Value and any(
                    face.distToShape(Part.Vertex(point + away))[0] < 1e-5 for point in middles):
                walls.append(number)
    return walls if len(walls) == 2 else []


def _parting_edges(rebuilder, shape, draft):
    """[(edge number, the drafted face beside it, the names of that face), ...]: every parting edge lies between two faces that the
    file names, the drafted one and the one across."""
    def between(row, across):
        own, across = ([shape.Faces[number - 1] for number in _named(rebuilder, shape, name)] for name in (row, across))
        return [(number, face) for number, edge in enumerate(shape.Edges, 1) for face in own
                if any(edge.isSame(other) for other in face.Edges)
                and any(edge.isSame(other) for beside in across for other in beside.Edges)]

    found = []
    for row in _walls_once(draft["named"]):
        across = row["across"]
        pairs = between(row, across)
        if not pairs:       # an extrusion's end and its side can have the same number: only one of them has such an edge
            ways = [between({**row, **one}, {**across, **other})
                    for one in ({}, {"end": True}, {"end": False}) for other in ({}, {"end": True}, {"end": False})
                    if (one or other) and not (one and row.get("wall")) and not (other and across.get("end"))]
            ways = {tuple(number for number, _face in way): way for way in ways if way}
            pairs = next(iter(ways.values())) if len(ways) == 1 else []
        if not pairs or len(pairs) != len({number for number, _face in pairs}):
            raise ValueError("a parting line is not an edge between the two faces the file names")
        names = {row["name"]} if not row.get("wall") else {
            other["name"] for other in draft["named"] if other.get("wall") and other["feature"] == row["feature"]}
        found += [(*pair, names) for pair in pairs]
    if len({number for number, _face, _names in found}) != len(found):
        raise ValueError("two parting lines of the file are the same edge")
    return found


def _wall_leans(shape, edge, face, along, angle):
    """The drafted wall that still runs through its parting edge and leans the way the file says: its faces there, [] when
    it does not."""
    walls = []
    for part in (.2, .5, .8):
        point = edge.valueAt(edge.FirstParameter + (edge.LastParameter - edge.FirstParameter) * part)
        out = face.normalAt(*face.Surface.parameter(point))
        if abs(out.dot(along)) > _TOLERANCE:
            raise ValueError("a drafted face does not stand upright on the neutral plane")
        vertex = Part.Vertex(point)
        for other in shape.Faces:
            if other.distToShape(vertex)[0] < 1e-4:
                now = other.normalAt(*other.Surface.parameter(point))
                if abs(now.dot(along) - math.sin(angle)) < 1e-5 and now.dot(out) > 0:
                    walls += [] if any(other.isSame(wall) for wall in walls) else [other]
                    break
        else:
            return []
    return walls


def _build_parting(rebuilder, f, draft, base, shape):
    """A Parting Line draft (swstyle.partingdraft) on the edges the file names."""
    from swstyle import partingcurve, partingdraft
    partingcurve.install()              # curved parting lines; the window has done it at its start
    edges = _parting_edges(rebuilder, shape, draft)
    along = App.Vector(*draft["neutral_normal"]) * (-1 if draft["reverse"] else 1)
    if "neutral_plane" in draft:
        pulls = (_neutral_plane(rebuilder, draft), [""])
    else:
        pulls = (base, ["Face%d" % _neutral_face(shape, {**draft, "on_neutral": []}, ())])
    names = ["Edge%d" % number for number, _face, _names in edges]
    obj = partingdraft.new(rebuilder.body)
    obj.Label = f["name"]
    obj.Base = (base, names)
    obj.PullPlane = pulls
    obj.Angle = math.degrees(draft["angle"])
    _point, pull = partingdraft.pull_of(pulls[0], pulls[1][0])
    obj.Reversed = pull.dot(along) < 0
    others = []
    for name, (number, face, _names) in zip(names, edges, strict=True):
        taken = partingdraft.drafted_face(shape, shape.Edges[number - 1], along)
        if taken is None or not taken.isSame(face):
            others.append(name)
    obj.OtherFaces = others
    if not rebuilder.recompute_ok(obj) or len(obj.Shape.Solids) != len(shape.Solids):
        raise ValueError(obj.getStatusString() or "the draft did not build")
    walls = [(named, _wall_leans(obj.Shape, shape.Edges[number - 1], face, along, draft["angle"])) for number, face, named in edges]
    if not all(faces for _named_so, faces in walls):
        raise ValueError("the draft does not lean the way the file draws it")
    if rebuilder.body.Tip != obj:
        rebuilder.body.Tip = obj
    rebuilder.made[f["name"]] = obj
    rebuilder.__dict__.setdefault("_drafted_walls", []).extend(walls)
    rebuilder.note(f["name"], "rebuilt", kind="draft", parting_lines=len(edges),
                   mismatch=rebuilder.pct(rebuilder.mismatch(rebuilder.tip_shape())))


def _on_its_edges(rebuilder, f, draft, base, shape, drafted, neutral, rows):
    """The same draft as FreeWorks' own Draft along the edges where the drafted faces stand on the neutral plane, for walls
    that FreeCAD's Draft leans wrong or not at all (AX-110C Draft1: a round wall with flat ones running into it, that ends
    at two heights). None when an edge is missing or the walls don't lean the way the file says."""
    from swstyle import partingcurve, partingdraft
    partingcurve.install()
    corner, normal = App.Vector(*draft["neutral_point"]), App.Vector(*draft["neutral_normal"])
    along = normal * (-1 if draft["reverse"] else 1)
    names, others = [], []
    for number in drafted:
        face = shape.Faces[number - 1]
        own = [at for at, edge in enumerate(shape.Edges, 1) if any(edge.isSame(other) for other in face.Edges) and all(
            abs((edge.valueAt(edge.FirstParameter + (edge.LastParameter - edge.FirstParameter) * part) - corner).dot(normal)) < _TOLERANCE
            for part in (0.0, .3, .7, 1.0))]
        if not own:
            return None
        for at in own:
            names.append("Edge%d" % at)
            taken = partingdraft.drafted_face(shape, shape.Edges[at - 1], along)
            if taken is None or not taken.isSame(face):
                others.append(names[-1])
    if len(set(names)) != len(names):
        return None
    obj = partingdraft.new(rebuilder.body)
    obj.Label = f["name"]
    obj.Base = (base, names)
    obj.PullPlane = neutral
    obj.Angle = math.degrees(draft["angle"])
    _point, pull = partingdraft.pull_of(neutral[0], neutral[1][0])
    obj.Reversed = pull.dot(along) < 0
    obj.OtherFaces = others
    if not rebuilder.recompute_ok(obj) or len(obj.Shape.Solids) != len(shape.Solids) or not _leans(obj.Shape, rows):
        return None
    if rebuilder.body.Tip != obj:
        rebuilder.body.Tip = obj
    return obj


def build(rebuilder, f):
    draft, base = f["native_draft"], rebuilder.body.Tip
    before = set(o.Name for o in rebuilder.doc.Objects)
    try:
        shape = rebuilder.tip_shape()
        if base is None or shape is None or shape.isNull():
            raise ValueError("there is no body to draft")
        if any("across" in row for row in draft.get("named") or ()):
            _build_parting(rebuilder, f, draft, base, shape)
            return
        if draft.get("named"):
            draft = _with_points(rebuilder, shape, draft)
        drafted = _drafted_faces(shape, draft)
        if "neutral_plane" in draft:
            neutral = (_neutral_plane(rebuilder, draft), [""])
        else:
            neutral = (base, ["Face%d" % _neutral_face(shape, draft, drafted)])
        rows = _leaning_points(shape, draft, drafted)
        obj = rebuilder.body.newObject("PartDesign::Draft", "Feature")
        obj.Label = f["name"]
        obj.Base = (base, ["Face%d" % number for number in drafted])
        obj.NeutralPlane = neutral
        obj.Angle = math.degrees(draft["angle"])
        fits = []
        for reverse in (True, False):
            obj.Reversed = reverse
            if rebuilder.recompute_ok(obj) and len(obj.Shape.Solids) == len(shape.Solids) and _leans(obj.Shape, rows):
                fits.append(reverse)
        if len(fits) != 1:
            rebuilder._drop_new(before, base)
            obj = _on_its_edges(rebuilder, f, draft, base, shape, drafted, neutral, rows)
            if obj is None:
                raise ValueError("the draft does not lean the way the file draws it")
        elif obj.Reversed != fits[0]:
            obj.Reversed = fits[0]
            if not rebuilder.recompute_ok(obj):
                raise ValueError("the draft did not build")
        if rebuilder.body.Tip != obj:
            raise ValueError("the draft is not the last feature of the body")
    except Exception as exc:
        rebuilder._drop_new(before, base)
        rebuilder.note(f["name"], "not rebuilt", kind="draft", error=str(exc)[:200])
        return
    rebuilder.made[f["name"]] = obj
    rebuilder.__dict__.setdefault("_drafted_faces", []).extend(_pairs(shape, drafted, obj.Shape, rows))
    rebuilder.note(f["name"], "rebuilt", kind="draft", faces=len(drafted),
                   mismatch=rebuilder.pct(rebuilder.mismatch(rebuilder.tip_shape())))
