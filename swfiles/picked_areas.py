# SPDX-License-Identifier: LGPL-2.1-or-later
"""Build a feature from the sketch areas the file says it uses ("Selected Contours").

The reader (sldtree/picked_areas.py) gives a feature the areas picked for it: the sketch segments round each
area and the centre and diagonal of its bounding box in model space.  Here each stored area is found among the
closed areas of the rebuilt sketch.  An area counts when every edge of its boundary lies on one of the named
segments and every named segment is used.  The box decides between several such areas, and it has to agree when
the area also ends on edges of the model, which the file does not name.  When any stored area is not found this
way the answer is None, and the rebuild chooses the areas against the stored solid as before.
"""

import FreeCAD as App
import Part

__all__ = ["axis_for", "faces_for", "link", "profile_for"]

_NEAR = 1e-4                    # mm: a boundary point on a segment
_BOX = 2e-3                     # mm: centre and diagonal of the bounding box


def _sketch_row(rebuilder, sk):
    for item in (getattr(rebuilder, "tree", None) or {}).get("features", ()):
        if item.get("name") == sk.Label and (item.get("sketch") or {}).get("segments"):
            return item["sketch"]
    return None


def _points(edge):
    a, b = edge.FirstParameter, edge.LastParameter
    return [edge.valueAt(a + (b - a) * part) for part in (0.17, 0.5, 0.83)]


def _on(points, shape, box=None):
    """`box`: the segment's own box, a little wider; it saves most of the distances."""
    if box is not None and not all(box.isInside(point) for point in points):
        return False
    return all(Part.Vertex(point).distToShape(shape)[0] <= _NEAR for point in points)


def _box(shape):
    box = shape.BoundBox
    box.enlarge(10 * _NEAR)
    return box


def _split(edges):
    """The closed areas between edges in the plane z = 0."""
    if not edges:
        return []
    box = Part.Compound(edges).BoundBox
    m = 0.1 * box.DiagonalLength + 1.0
    x0, y0, x1, y1 = box.XMin - m, box.YMin - m, box.XMax + m, box.YMax + m
    frame = Part.makePolygon([App.Vector(x, y, 0) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0))])
    pieces, _ = Part.Face(frame).generalFuse(edges)
    return [_closed(face) for face in pieces.Faces if face.distToShape(frame)[0] > 1e-7]


def _closed(face):
    """The face without the segments that end inside it."""
    if all(wire.isClosed() for wire in face.Wires):
        return face
    outer = face.OuterWire
    return Part.Face([outer] + [wire for wire in face.Wires if wire.isClosed() and not wire.isSame(outer)])


def _box_fits(face, area, placement):
    shape = face.copy()
    shape.Placement = placement.multiply(shape.Placement)
    box = shape.optimalBoundingBox(False, False)
    return (abs(box.DiagonalLength - area["diagonal"]) <= _BOX
            and (box.Center - App.Vector(*area["center"])).Length <= _BOX)


def _bounded_by(outline, named, model, boxes):
    """True when an outline (points on each edge) lies on the named segments, all of them, or else on model edges."""
    used = set()
    for points in outline:
        on = [number for number, shape in enumerate(named) if _on(points, shape, boxes[number])]
        if not on and not any(_on(points, shape) for shape in model):
            return False
        used.update(on)
    return len(used) == len(named)


def _model_edges(rebuilder, sk):
    """Edges of the solid so far that lie in the sketch plane, in sketch coordinates."""
    tip = rebuilder.tip_shape()
    if tip is None or tip.isNull():
        return []
    shape = tip.copy()
    shape.Placement = sk.Placement.inverse().multiply(shape.Placement)
    edges = []
    for edge in shape.Edges:
        try:
            if all(abs(point.z) <= 1e-6 for point in _points(edge)):
                edges.append(edge)
        except Exception:       # an edge without a curve
            continue
    return edges


class _Finder:
    def __init__(self, rebuilder, sk, row):
        self.rebuilder, self.sk = rebuilder, sk
        self.shapes, self.construction = {}, set()
        for segment in row["segments"]:
            geometry = rebuilder.segment(segment)
            if geometry is not None:
                self.shapes[segment["index"]] = geometry.toShape()
                if segment.get("construction"):
                    self.construction.add(segment["index"])
        self.drawn = [shape for index, shape in self.shapes.items() if index not in self.construction]
        self.arrangements = {}
        self.model = None

    def faces(self, extra, model):
        """The closed areas of the sketch, each with the points on its edges; `extra`: construction lines an area
        ends on (a revolve's axis)."""
        key = tuple(extra), bool(model)
        if key not in self.arrangements:
            split = _split(self.drawn + [self.shapes[index] for index in extra] + model)
            self.arrangements[key] = [(face, [_points(edge) for edge in face.Edges]) for face in split]
        return self.arrangements[key]

    def area(self, area):
        if any(index not in self.shapes for index in area["segments"]):
            return None
        model = []
        if area["model_edges"]:
            if self.model is None:
                self.model = _model_edges(self.rebuilder, self.sk)
            model = self.model
        named = [self.shapes[index] for index in area["segments"]]
        extra = sorted(self.construction.intersection(area["segments"]))
        boxes = [_box(shape) for shape in named]
        fits = [face for face, outline in self.faces(extra, model) if _bounded_by(outline, named, model, boxes)]
        if len(fits) > 1 or area["model_edges"]:
            fits = [face for face in fits if _box_fits(face, area, self.sk.Placement)]
        return fits[0] if len(fits) == 1 else None


def faces_for(rebuilder, f, sk):
    """The picked areas of feature `f` as faces in the coordinates of sketch `sk`, or None."""
    areas = f.get("picked_areas")
    row = _sketch_row(rebuilder, sk) if areas else None
    if row is None:
        return None
    cache = rebuilder.__dict__.setdefault("_picked_faces", {})
    tip = rebuilder.body.Tip if any(area["model_edges"] for area in areas) else None
    key = (f.get("name"), sk.Name, tip and tip.Name, tuple(round(value, 9) for value in sk.Placement.Matrix.A))
    if key not in cache:
        try:
            finder = _Finder(rebuilder, sk, row)
            faces = [finder.area(area) for area in areas]
            if any(face is None for face in faces) or any(
                    a.common(b).Area > 1e-6 for number, a in enumerate(faces) for b in faces[:number]):
                faces = None
        except Exception:       # an area OpenCascade cannot build: the choice against the stored solid stays
            faces = None
        cache[key] = faces
    return cache[key]


def _joined(faces):
    """Areas that touch, as one face: an outline must not run along the border between them. (OpenCascade's own union
    keeps a border that comes from an edge of the model.)"""
    edges = [edge for face in faces for edge in face.Edges]
    points = [_points(edge)[1] for edge in edges]
    alone = [edge for number, edge in enumerate(edges)
             if not any(other != number and point.isEqual(points[number], _NEAR) and _on(_points(edge), edges[other])
                        for other, point in enumerate(points))]
    if len(alone) == len(edges):
        return faces
    joined = Part.makeFace([Part.Wire(wire) for wire in Part.sortEdges(alone)], "Part::FaceMakerBullseye").removeSplitter()
    area = sum(face.Area for face in faces)
    return joined.Faces if joined.isValid() and abs(joined.Area - area) <= 1e-6 * area else faces


def outline(faces):
    """_joined, or the areas one by one where OpenCascade can't join them."""
    try:
        return _joined(faces)
    except Exception:
        return faces


def profile_for(rebuilder, f, sk, axes=False):
    """What feature `f` is built on: a sketch of its picked areas, or `sk` itself when the file picks none (or
    all of them, or one that is not found). With `axes` the sketch also gets the construction lines of `sk`, in
    their order, so "AxisN" means the same line on both."""
    faces = faces_for(rebuilder, f, sk)
    if not faces:
        return sk
    drawn = rebuilder.profile_edges(sk)
    if rebuilder.face_ok(sk) and sk.Label not in rebuilder.contour_sketches:
        whole = Part.makeFace([Part.Wire(edges) for edges in Part.sortEdges(drawn)], "Part::FaceMakerBullseye")
        if abs(whole.Area - sum(face.Area for face in faces)) <= 1e-7 * whole.Area:
            return sk
    profile = rebuilder.profile_sketch(sk, outline(faces), "%s (%s)" % (sk.Label, f["name"]))
    if axes:
        for index, geometry in enumerate(sk.Geometry):
            if isinstance(geometry, Part.LineSegment) and sk.getConstruction(index):
                profile.addGeometry(geometry, True)
    rebuilder.doc.recompute([profile])
    rebuilder.__dict__.setdefault("_picked_profiles", {})[profile.Name] = profile.Label
    return profile


def is_profile(rebuilder, sketch):
    """Whether `sketch` is one that profile_for made: it stays while the trials of its feature come and go."""
    return rebuilder.__dict__.get("_picked_profiles", {}).get(sketch.Name) == sketch.Label


def tidy(rebuilder):
    """Take out the sketches that profile_for made and no feature uses (the feature failed or was left out)."""
    for name in list(rebuilder.__dict__.get("_picked_profiles", ())):
        sketch = rebuilder.doc.getObject(name)
        if sketch is not None and is_profile(rebuilder, sketch):
            if any(user != rebuilder.body for user in sketch.InList):
                continue
            tip = rebuilder.body.Tip
            rebuilder.body.removeObject(sketch)
            rebuilder.doc.removeObject(name)
            rebuilder.body.Tip = tip
        del rebuilder._picked_profiles[name]


def axis_for(axis, sk, profile):
    """FreeCAD finds a sketch's own axes only on the feature's profile."""
    if profile is not sk and axis[0] is sk and axis[1] and "Axis" in axis[1][0]:
        return profile, list(axis[1])
    return axis


def _point_in(face):
    """A point well inside a flat face."""
    x0, x1, y0, y1 = face.ParameterRange
    surface, best, clear = face.Surface, None, 0.0
    for steps in (7, 23, 61):
        for i in range(1, steps):
            for j in range(1, steps):
                point = surface.value(x0 + (x1 - x0) * i / steps, y0 + (y1 - y0) * j / steps)
                if not face.isInside(point, 1e-7, False):
                    continue
                away = min(edge.distToShape(Part.Vertex(point))[0] for edge in face.Edges)
                if away > clear:
                    best, clear = point, away
        if best is not None:
            return best
    return None


def _same_shape(a, b):
    return (len(a.Faces) == len(b.Faces) and abs(a.Volume - b.Volume) <= 1e-7 * max(abs(a.Volume), 1.0)
            and abs(a.Area - b.Area) <= 1e-7 * max(a.Area, 1.0)
            and (a.CenterOfGravity - b.CenterOfGravity).Length <= 1e-6)


def link(rebuilder, f, feature, sk, profile, areas=None):
    """Let the finished feature use the areas of the file's own sketch (its Selected Contours) in place of the
    copied outline, so later edits of that sketch move it. True when the solid stays exactly the same; otherwise
    the feature keeps the copy. ``areas``: the faces the copy was made of, when the file names none."""
    if profile is sk or not feature.Profile or feature.Profile[0] is not profile:
        return False
    if areas is None and any(area["model_edges"] for area in f["picked_areas"]):
        return False            # ends on edges of the model that this sketch does not have
    from swstyle import contours

    regions, parts = contours.regions(sk), []            # [region, a point in it, area of the faces in it]
    for face in (faces_for(rebuilder, f, sk) if areas is None else areas) or ():
        point = _point_in(face)
        found = contours.region_at(regions, point) if point is not None else None
        if found is None:
            return False
        known = next((part for part in parts if part[0].isSame(found)), None)
        if known is None:
            parts.append([found, point, face.Area])
        else:
            known[2] += face.Area
    if not parts or any(abs(region.Area - area) > 1e-6 * area for region, _point, area in parts):
        return False            # one ends on a construction line, and its other half isn't picked too
    picks = ["R:%.9g,%.9g" % (point.x, point.y) for _region, point, _area in parts]
    body, tip, before = rebuilder.body, rebuilder.body.Tip, feature.Shape.copy()
    names = {item.Name for item in rebuilder.doc.Objects}
    axis = getattr(feature, "ReferenceAxis", None)
    try:
        feature.Profile = (sk, [])
        if axis and axis[0] is profile:
            feature.ReferenceAxis = (sk, list(axis[1]))
        helper = contours.set_picks(feature, picks)
        if (helper and contours.helper_of(feature) == helper and feature.isValid()
                and _same_shape(before, feature.Shape)):
            body.removeObject(profile)
            rebuilder.doc.removeObject(profile.Name)
            body.Tip = tip
            return True
    except Exception:
        pass
    feature.Profile = (profile, [])
    if axis:
        feature.ReferenceAxis = axis
    for item in [item for item in rebuilder.doc.Objects if item.Name not in names]:
        body.removeObject(item)
        rebuilder.doc.removeObject(item.Name)
    body.Tip = tip
    feature.recompute()
    return False
