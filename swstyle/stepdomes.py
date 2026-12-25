# SPDX-License-Identifier: LGPL-2.1-or-later
"""Revolved arcs that end on the axis, in STEP files.

A dome, an egg or half an ellipse turned round the axis is written by FreeCAD (OpenCASCADE) as the whole circle or
ellipse turned round it: the file does not say which piece of the curve is meant, and an ellipse or a circle that does
not start on the axis is read back as an invalid solid or with another volume, without a message. The inside of a
shelled dome is written as an offset surface, which is read back wrong at the axis too.

mend() rewrites those surfaces in a file that was just written. A circle with one end on the axis gets that point as
its start. Every other arc is written as the exact spline of the piece the face uses, which ends where the arc ends.
An offset face becomes its section turned round the axis. All else in the file stays as it is.

A face that reaches the axis at both ends and has a hole in it is only read back right in two halves: needs_halves()
finds it, split() makes the copy to write. write() does all of this for one shape."""
import math
import os
import re
import tempfile

import FreeCAD as App
import Part

ON_AXIS = 1e-6              # mm: an arc that ends this near the axis ends on it
KINDS = {b"CIRCLE": "Circle", b"ELLIPSE": "Ellipse", b"PARABOLA": "Parabola", b"HYPERBOLA": "Hyperbola"}


class _Frame(object):
    """The plane a circle, ellipse, parabola or hyperbola lies in, with its size as the unit of length."""

    def __init__(self, origin, normal, x, size):
        self.origin, self.size = origin, size
        self.z = App.Vector(normal).normalize()
        self.x = (x - self.z * x.dot(self.z)).normalize()
        self.y = self.z.cross(self.x)

    def local(self, point):
        d = point - self.origin
        return tuple(d.dot(v) / self.size for v in (self.x, self.y, self.z))

    def point(self, local):
        return self.origin + (self.x * local[0] + self.y * local[1] + self.z * local[2]) * self.size

    def line(self, point, direction):
        """A line as (nearest point to the origin, direction), as seen in this frame."""
        d = App.Vector(direction).normalize()
        foot = point - d * (point - self.origin).dot(d)
        return self.local(foot) + tuple(d.dot(v) for v in (self.x, self.y, self.z))


class _Arc(object):
    """A revolved arc that ends on the axis, or would: which curve it is (key) and the piece in use."""

    def __init__(self, key, conic, frame, start, end, poles):
        self.key, self.conic, self.frame = key, conic, frame
        self.start, self.end, self.poles = start, end, poles
        self.side = self.beside((start + end) / 2.0) > 0        # of the axis

    def axis(self):
        """The axis: (a point on it, its direction)."""
        k, f = self.key, self.frame
        return f.point(k[2:5]), f.x * k[5] + f.y * k[6] + f.z * k[7]

    def beside(self, v):
        """How far the curve is from the axis at v, below 0 on the other side of it."""
        foot, axis = self.axis()
        return (self.conic.value(v) - foot).dot(axis.cross(self.frame.z))

    def crosses(self):
        """Whether the whole curve has a part on the other side of the axis (the tip of the dome is drilled away)."""
        reach = math.pi if self.key[0] == "Ellipse" else max(abs(self.start), abs(self.end))
        sides = [self.beside(reach * i / 32.0) for i in range(-32, 33)]
        return min(sides) < -ON_AXIS and max(sides) > ON_AXIS

    def meets(self, local):
        """Whether a point of the surface lies on the turned piece."""
        foot, axis = self.axis()
        away = self.frame.point(local) - foot
        height = axis * away.dot(axis)
        flat = foot + height + axis.cross(self.frame.z) * (away - height).Length * (1 if self.side else -1)
        v = self.conic.parameter(flat)
        if (self.conic.value(v) - flat).Length > 1e-5 * max(1.0, self.frame.size):
            return False
        if self.key[0] in ("Circle", "Ellipse"):
            v += 2 * math.pi * round(((self.start + self.end) / 2.0 - v) / (2 * math.pi))
        return self.start - 1e-5 < v < self.end + 1e-5


def _conic(curve):
    """(kind, the whole curve, its size, the second size over the first) or None."""
    for kind in KINDS.values():
        whole = curve if curve.TypeId == "Part::Geom" + kind else getattr(curve, kind, None)
        if whole is None or not hasattr(whole, "TypeId"):
            continue
        if kind == "Circle":
            return kind, whole, whole.Radius, 1.0
        if kind == "Parabola":
            return kind, whole, whole.Focal, 1.0
        return kind, whole, whole.MajorRadius, whole.MinorRadius / whole.MajorRadius
    return None


def _arcs(faces):
    """The arcs in need of care among the faces, [(face, its surface)]."""
    out = []
    for face, surface in faces:
        if surface.TypeId == "Part::GeomOffsetSurface":
            surface = surface.BasisSurface
        if surface.TypeId != "Part::GeomSurfaceOfRevolution":
            continue
        curve = surface.BasisCurve
        found = _conic(curve)
        if found is None:
            continue
        kind, whole, size, ratio = found
        start, end = face.ParameterRange[2:]
        foot, axis = surface.Location, surface.Direction
        poles = [v for v in (start, end) if curve.value(v).distanceToLine(foot, axis) < ON_AXIS]
        if not poles and kind == "Circle":      # read back right
            continue
        if len(poles) == 1 and kind in ("Circle", "Ellipse") and abs(math.remainder(poles[0], 2 * math.pi)) < 1e-9:
            continue                    # starts on the axis: read back right as it is
        frame = _Frame(whole.Location, whole.Axis, whole.XAxis, size)
        arc = _Arc((kind, ratio) + frame.line(foot, axis), whole, frame, start, end, poles)
        if not poles and not arc.crosses():
            continue
        out.append(arc)
    return out


def _alike(one, two):
    return one[0] == two[0] and all(abs(a - b) < 1e-7 for a, b in zip(one[1:], two[1:]))


def _together(arcs):
    """One _Arc for each curve and side of the axis, over the pieces that all faces on it use."""
    out = []
    for arc in arcs:
        same = next((a for a in out if a.side == arc.side and _alike(a.key, arc.key)), None)
        if same is None:
            out.append(arc)
            continue
        turn = 0.0
        if arc.key[0] in ("Circle", "Ellipse"):
            turn = 2 * math.pi * round(((same.start + same.end) - (arc.start + arc.end)) / (4 * math.pi))
        same.start, same.end = min(same.start, arc.start + turn), max(same.end, arc.end + turn)
        same.poles += [p + turn for p in arc.poles if all(abs(p + turn - q) > 1e-9 for q in same.poles)]
    return out


def _real(x):
    text = "%.15G" % (0.0 if abs(x) < 1e-300 else x)
    if "E" in text:
        head, tail = text.split("E")
        return (head if "." in head else head + ".") + "E" + tail
    return text if "." in text else text + "."


class _File(object):
    """The entities of a STEP file as FreeCAD writes it: each starts on a line of its own."""

    HEAD = re.compile(rb"^#(\d+) ?= ?", re.M)
    CORNERS = (b"ADVANCED_FACE", b"FACE_BOUND", b"FACE_OUTER_BOUND", b"EDGE_LOOP", b"ORIENTED_EDGE", b"EDGE_CURVE",
               b"VERTEX_LOOP", b"VERTEX_POINT", b"CARTESIAN_POINT")

    def __init__(self, path):
        with open(path, "rb") as f:
            self.data = f.read()
        self.new, self.last, self.faces = [], None, None

    def surfaces(self):
        """[(span of the curve's number, number of the surface, of the curve, of the axis)]"""
        pattern = re.compile(rb"^#(\d+) ?= ?SURFACE_OF_REVOLUTION\(\s*'[^']*'\s*,\s*#(\d+)\s*,\s*#(\d+)\s*\)\s*;", re.M)
        return [(m.span(2), int(m.group(1)), int(m.group(2)), int(m.group(3))) for m in pattern.finditer(self.data)]

    def entities(self, numbers):
        """{number: (type, [references], [numbers in it])}"""
        want, out = set(numbers), {}
        for m in self.HEAD.finditer(self.data):
            n = int(m.group(1))
            if n in want:
                text = self.data[m.end():self.data.index(b";", m.end())]
                kind, _, rest = text.partition(b"(")
                rest = re.sub(rb"'[^']*'", b"", rest)
                out[n] = (kind.strip(), [int(x) for x in re.findall(rb"#(\d+)", rest)],
                          [float(x) for x in re.findall(rb"(?<![#\w.])[-+]?\d+\.?\d*(?:E[-+]?\d+)?", rest)])
                if len(out) == len(want):
                    break
        return out

    def corners(self, surface):
        """The points at the corners of the faces on a surface."""
        if self.faces is None:
            pattern = re.compile(rb"^#(\d+) ?= ?(" + b"|".join(self.CORNERS) + rb")\(([^;]*);", re.M)
            self.topo = {int(m.group(1)): (m.group(2), m.group(3)) for m in pattern.finditer(self.data)}
            self.faces = {}
            for kind, text in self.topo.values():
                if kind == b"ADVANCED_FACE":
                    refs = [int(x) for x in re.findall(rb"#(\d+)", text)]
                    self.faces.setdefault(refs[-1], []).extend(refs[:-1])
        out, todo = {}, list(self.faces.get(surface, ()))
        while todo:
            n = todo.pop()
            kind, text = self.topo.get(n, (None, b""))
            if kind == b"CARTESIAN_POINT":
                out[n] = App.Vector(*[float(x) for x in text[text.index(b"(") + 1:text.index(b")")].split(b",")])
            elif kind is not None:
                refs = [int(x) for x in re.findall(rb"#(\d+)", text)]
                todo += refs[:2] if kind == b"EDGE_CURVE" else refs
        return list(out.values())

    def add(self, text):
        if self.last is None:
            self.last = max(int(m.group(1)) for m in self.HEAD.finditer(self.data))
        self.last += 1
        self.new.append("#%d = %s;\n" % (self.last, text))
        return self.last

    def add_point(self, v, kind="CARTESIAN_POINT"):
        return self.add("%s('',(%s,%s,%s))" % (kind, _real(v.x), _real(v.y), _real(v.z)))

    def save(self, path, swaps):
        """swaps: [((start, end), bytes)], the places to change."""
        out, at = [], 0
        for (start, end), text in sorted(swaps):
            out += [self.data[at:start], text]
            at = end
        if not swaps:
            return
        close = self.data.rindex(b"ENDSEC;")
        out += [self.data[at:close], "".join(self.new).encode("ascii"), self.data[close:]]
        with open(path + ".tmp", "wb") as f:
            f.writelines(out)
        os.replace(path + ".tmp", path)


def _read_frame(curve, more):
    """The _Frame of a curve entity and its key without the axis, or None."""
    kind, refs, sizes = curve
    if kind not in KINDS or not refs or not sizes:
        return None
    place = more.get(refs[0])
    if place is None or len(place[1]) != 3:         # without its two directions: FreeCAD writes them always
        return None
    origin, normal, x = (App.Vector(*more[n][2][:3]) for n in place[1])
    ratio = sizes[1] / sizes[0] if len(sizes) > 1 else 1.0
    return _Frame(origin, normal, x, sizes[0]), (KINDS[kind], ratio)


def _start_there(file, arc, frame, size):
    """The circle, with its end on the axis as the start."""
    middle = frame.origin
    pole = arc.conic.value(arc.poles[0])
    toward = frame.point(arc.frame.local(pole)) - middle
    place = file.add("AXIS2_PLACEMENT_3D('',#%d,#%d,#%d)" % (
        file.add_point(middle), file.add_point(frame.z, "DIRECTION"), file.add_point(toward.normalize(), "DIRECTION")))
    return file.add("CIRCLE('',#%d,%s)" % (place, _real(size)))


def _piece(file, arc, frame, turn=0.0):
    """The piece of the curve in use, as a spline that is exactly that curve. turn: degrees round the axis."""
    ends, (foot, axis) = [], arc.axis()
    middle = (arc.start + arc.end) / 2.0
    for v in (arc.start, arc.end):
        if not any(abs(v - p) < 1e-9 for p in arc.poles):       # a little further than the edge that ends the face
            more = v + (v - middle) * 0.04
            v = more if arc.beside(more) * arc.beside(middle) > 0 else v
        ends.append(v)
    spline = arc.conic.toBSpline(*ends)
    points = spline.getPoles()
    for i, v in ((0, ends[0]), (-1, ends[1])):
        if any(abs(v - p) < 1e-9 for p in arc.poles):
            points[i] = foot + axis * (points[i] - foot).dot(axis)
    turned = App.Rotation(axis, turn)
    points = [foot + turned.multVec(p - foot) for p in points] if turn else points
    return _spline(file, spline, [frame.point(arc.frame.local(p)) for p in points])


def _spline(file, spline, points):
    """The spline with its poles at points."""
    refs = ",".join("#%d" % file.add_point(p) for p in points)
    reals = lambda values: ",".join(_real(x) for x in values)
    return file.add("( BOUNDED_CURVE() B_SPLINE_CURVE(%d,(%s),.UNSPECIFIED.,.F.,.F.)\n"
                    "B_SPLINE_CURVE_WITH_KNOTS((%s),(%s),.UNSPECIFIED.)\nCURVE() GEOMETRIC_REPRESENTATION_ITEM()\n"
                    "RATIONAL_B_SPLINE_CURVE((%s))\nREPRESENTATION_ITEM('') )" % (
                        spline.Degree, refs, ",".join(str(m) for m in spline.getMultiplicities()),
                        reals(spline.getKnots()), reals(spline.getWeights())))


class _Shelled(object):
    """An offset face (the inside of a shelled dome) that is turned round an axis it reaches."""

    COUNT = 81

    def __init__(self, face, surface):
        self.surface = surface
        self.u0, self.u1, self.start, self.end = face.ParameterRange
        try:
            self.usable = self._find_axis() and self._find_marks() and self._find_curve()
        except Exception:                       # a surface FreeCAD cannot evaluate here: written as it was
            self.usable = False

    def _height(self, point):
        return (point - self.foot).dot(self.axis)

    def _at(self, u, v):
        """A point of the face. On the axis the surface under it has no normal, and FreeCAD gives a point beside the
        right one: the point next to it is used there."""
        for end, inside in ((self.start, 3e-5), (self.end, -3e-5)):
            if v == end and self._radius(self.surface.BasisSurface.value(u, v)) < ON_AXIS:
                near = self.surface.value(u, v + inside * (self.end - self.start))
                return self.foot + self.axis * self._height(near)
        return self.surface.value(u, v)

    def _find_axis(self):
        """From the circle that a point of the face runs along."""
        value, middle = self.surface.value, (self.start + self.end) / 2.0
        a, b, c = (value(self.u0 + (self.u1 - self.u0) * t, middle) for t in (0.0, 0.3, 0.6))
        across = (b - a).cross(c - a)
        if across.Length < 1e-9:
            return False
        ring = Part.Circle(a, b, c)
        self.foot, self.axis = ring.Center, App.Vector(ring.Axis).normalize()
        for v in (self.start, middle, self.end):            # turned round it everywhere, not only there
            seen = [self._at(self.u0 + (self.u1 - self.u0) * t, v) for t in (0.0, 0.2, 0.7)]
            if max(self._height(p) for p in seen) - min(self._height(p) for p in seen) > 1e-6 or \
                    max(self._radius(p) for p in seen) - min(self._radius(p) for p in seen) > 1e-6:
                return False
        return min(self._radius(self._at(self.u0, v)) for v in (self.start, self.end)) < 1e-5

    def _radius(self, point):
        return point.distanceToLine(self.foot, self.axis)

    def _find_marks(self):
        """Points of the surface it is offset from, in an order that the file has too: they tell where it lies there."""
        basis = self.surface.BasisSurface
        if basis.TypeId == "Part::GeomBSplineSurface":
            self.marks = [p for row in basis.getPoles() for p in row]
            return True
        if basis.TypeId != "Part::GeomSurfaceOfRevolution":
            return False
        curve = basis.BasisCurve
        found = _conic(curve)
        if found is not None:
            frame = _Frame(found[1].Location, found[1].Axis, found[1].XAxis, found[2])
            self.marks = _conic_marks(frame, found[3])
        elif curve.TypeId == "Part::GeomBSplineCurve":
            self.marks = curve.getPoles()
        else:
            return False
        self.marks = self.marks + [basis.Location]
        return True

    def _find_curve(self):
        """The section of the face as a spline, with its end or ends on the axis."""
        width = self.end - self.start
        at = [self.start + width * i / (self.COUNT - 1.0) for i in range(self.COUNT - 1)] + [self.end]
        points = [self._at(self.u0, v) for v in at]
        for i in (0, -1):
            if self._radius(points[i]) < 1e-5:
                points[i] = self.foot + self.axis * self._height(points[i])
        self.curve = Part.BSplineCurve()
        self.curve.approximate(Points=points, Parameters=at, Tolerance=1e-7, DegMin=3, DegMax=8)
        middle = (self.start + self.end) / 2.0
        p, along = self.curve.value(middle), self.curve.tangent(middle)[0]
        if self.axis.cross(p - self.foot).cross(along).dot(self.surface.normal(self.u0, middle)) < 0:
            self.axis = self.axis * -1.0                    # the same side of the face stays its outside
        return max((self.curve.value(v) - self.surface.value(self.u0, v)).Length
                   for v in (self.start + width * (i + 0.5) / 57.0 for i in range(57))) < 1e-5


def _conic_marks(frame, ratio):
    return [frame.origin, frame.origin + frame.x * frame.size, frame.origin + frame.y * (frame.size * ratio)]


class _Move(object):
    """From the marks of a face to the same marks in the file, or not ok."""

    def __init__(self, here, there):
        self.ok = False
        if len(here) != len(there):
            return
        a = here[0]
        b = max(here, key=lambda p: (p - a).Length)
        size = (b - a).Length
        c = max(here, key=lambda p: (p - a).cross(b - a).Length)
        i, j = here.index(b), here.index(c)
        if size < 1e-9 or (c - a).cross(b - a).Length < 1e-9 * size:
            return
        self.a, self.b, self.scale = a, there[0], (there[i] - there[0]).Length / size
        self.one, self.two = self._axes(a, b, c), self._axes(there[0], there[i], there[j])
        self.ok = self.two is not None and all((self.point(p) - q).Length < 1e-6 * max(1.0, size * self.scale)
                                               for p, q in zip(here, there))

    @staticmethod
    def _axes(a, b, c):
        x, z = b - a, (b - a).cross(c - a)
        if x.Length < 1e-12 or z.Length < 1e-12:
            return None
        x, z = x.normalize(), z.normalize()
        return x, z.cross(x), z

    def direction(self, v):
        x, y, z = (v.dot(e) for e in self.one)
        return self.two[0] * x + self.two[1] * y + self.two[2] * z

    def point(self, p):
        return self.b + self.direction(p - self.a) * self.scale


def _mend_offsets(file, faces):
    """[(place, text)] that writes the offset faces as what they are: a curve turned round the axis."""
    pattern = re.compile(rb"^#\d+ ?= ?(OFFSET_SURFACE\(\s*'[^']*'\s*,\s*#(\d+)\s*,[^;]*\))\s*;", re.M)
    found = [(m.span(1), int(m.group(2))) for m in pattern.finditer(file.data)]
    more = file.entities(basis for _span, basis in found)
    curves = file.entities(n for kind, refs, _sizes in more.values() if kind == b"SURFACE_OF_REVOLUTION" for n in refs)
    places = file.entities(n for kind, refs, _sizes in curves.values()
                           if kind in KINDS or kind == b"AXIS1_PLACEMENT" for n in refs[:1])
    points = file.entities([n for some in (more, curves, places) for entity in some.values() for n in entity[1]])
    more.update(curves)
    more.update(places)
    more.update(points)
    swaps, done = [], {}
    for span, basis in found:
        if basis not in done:
            done[basis] = None
            marks = _file_marks(more, basis)
            for face in faces if marks else ():
                move = _Move(face.marks, marks)
                if move.ok:
                    curve = _spline(file, face.curve, [move.point(p) for p in face.curve.getPoles()])
                    line = file.add("AXIS1_PLACEMENT('',#%d,#%d)" % (
                        file.add_point(move.point(face.foot)), file.add_point(move.direction(face.axis), "DIRECTION")))
                    done[basis] = b"SURFACE_OF_REVOLUTION('',#%d,#%d)" % (curve, line)
                    break
        if done[basis]:
            swaps.append((span, done[basis]))
    return swaps


def _file_marks(more, basis):
    """What _Shelled._find_marks gives, from the file."""
    at = lambda numbers: [App.Vector(*more[n][2][:3]) for n in numbers]
    kind, refs, _sizes = more[basis]
    if kind != b"SURFACE_OF_REVOLUTION":
        return at(refs) if kind in (b"", b"B_SPLINE_SURFACE_WITH_KNOTS") else None
    curve, line = (more[n] for n in refs)
    if curve[0] in KINDS:
        frame = _read_frame(curve, more)
        marks = frame and _conic_marks(frame[0], frame[1][1])
    else:
        marks = at(curve[1]) if curve[0] in (b"", b"B_SPLINE_CURVE_WITH_KNOTS") else None
    return marks and marks + at(line[1][:1])


def mend(path, shapes):
    """Rewrites the domes of the STEP file at path that would be read back wrong. shapes: what was written.
    Returns how many surfaces were changed.

    Half of a face with a hole over the cut between the halves can come back as the other half: the hole lies where
    the angle round the axis starts again. So these faces are written and read back first, and when they come back wrong the
    angle starts in the middle of the other half instead. When that does not help either, the report view says so."""
    faces = [(f, surface) for s in shapes if s is not None and not s.isNull() for f in s.Faces
             for surface in (f.Surface,)
             if surface.TypeId in ("Part::GeomSurfaceOfRevolution", "Part::GeomOffsetSurface")]
    careful = [(f, _arcs([(f, surface)])) for f, surface in faces]
    arcs = _together([arc for _f, found in careful for arc in found])
    shelled = [_Shelled(f, surface) for f, surface in faces if surface.TypeId == "Part::GeomOffsetSurface"]
    shelled = [f for f in shelled if f.usable]
    if not arcs and not shelled:
        return 0
    turns = _tried([f for f, found in careful if found or f.Surface.TypeId == "Part::GeomOffsetSurface"], arcs, shelled)
    whole = [s for s in shapes if s is not None and not s.isNull()]
    small = sum(len(s.Faces) for s in whole) < 100          # reading a large part back takes long
    with open(path, "rb") as file:
        before = file.read()
    count = _rewrite(path, arcs, shelled, turns)
    if small and not same_size(path, whole):
        with open(path, "rb") as file:
            after = file.read()
        with open(path, "wb") as file:                      # is it right as FreeCAD wrote it?
            file.write(before)
        if same_size(path, whole):
            return 0
        with open(path, "wb") as file:
            file.write(after)
        turns = False
    elif small:
        turns = None
    if turns is False:
        App.Console.PrintWarning("%s has a rounded face that may open with another shape in other programs.\n"
                                 % os.path.basename(path))
    return count


def _rewrite(path, arcs, shelled, turns=None):
    file = _File(path)
    swaps = _mend_offsets(file, shelled) if shelled else []
    swaps += _mend_arcs(file, arcs, turns or None) if arcs else []
    file.save(path, swaps)
    return len(swaps)


def _tried(faces, arcs, shelled):
    """Where the angle has to start for the two halves of a face, None for as it is, False when no way reads back right.
    Tried in a small file with these faces only: a large part takes long to read."""
    fd, path = tempfile.mkstemp(suffix=".step")
    os.close(fd)
    try:
        some = Part.makeCompound([f.copy() for f in faces])
        for turns in (None, (-90.0, 90.0), (90.0, -90.0)) if arcs else (None,):
            some.exportStep(path)
            _rewrite(path, arcs, shelled, turns)
            if reads_right(path, some):
                return turns
        return False
    finally:
        os.remove(path)


def reads_right(path, faces):
    """Whether the file holds these faces, each with its size and in its place."""
    try:
        got = Part.read(path)
        return got.isValid() and len(got.Faces) == len(faces.Faces) and all(
            abs(a.Area - b.Area) < 1e-4 * a.Area and (a.CenterOfMass - b.CenterOfMass).Length < 1e-4 * math.sqrt(a.Area)
            for a, b in zip(faces.Faces, got.Faces))
    except Exception:
        return False


def same_size(path, shapes):
    """Whether the bodies in the file have the volume of the shapes that were written."""
    try:
        want = sum(b.Volume for s in shapes for b in s.Solids)
        return abs(sum(b.Volume for b in Part.read(path).Solids) - want) < 2e-4 * abs(want) + 1e-6
    except Exception:
        return False


def try_mend(path, shapes):
    """mend(), or the file as FreeCAD wrote it when that fails."""
    try:
        return mend(path, shapes)
    except Exception as error:
        App.Console.PrintWarning("The rounded ends in %s are left as FreeCAD writes them: %s\n"
                                 % (os.path.basename(path), error))
        return 0


def _whole_egg(face):
    """Whether a turned face goes all the way round and reaches the axis at both ends."""
    surface = face.Surface
    if surface.TypeId != "Part::GeomSurfaceOfRevolution":
        return False
    u0, u1, v0, v1 = face.ParameterRange
    return u1 - u0 > 2 * math.pi - 1e-6 and \
        max(surface.value(u0, v).distanceToLine(surface.Location, surface.Direction) for v in (v0, v1)) < ON_AXIS


def _halving(face):
    """The edge that cuts a whole egg in two, or None. For one half ellipse in four FreeCAD does not divide the face but
    leaves a slit in it, and the STEP file then holds an empty body: such a face is left in one piece."""
    u0, u1, v0, v1 = face.ParameterRange
    for at in (0.5, 0.25, 0.375):
        edge = Part.Edge(face.Surface.uIso(u0 + (u1 - u0) * at).trim(v0, v1))
        if len(face.generalFuse([edge])[0].Faces) > 1:
            return edge
    return None


def _all_round(face):
    """Whether a face goes round in both directions, or round and to a point at both ends: a ball, an egg, a ring."""
    s = face.Surface
    if not hasattr(s, "bounds"):
        return False
    a, b, c, d = s.bounds()
    u0, u1, v0, v1 = face.ParameterRange
    if u1 - u0 < b - a - 1e-6 or v1 - v0 < d - c - 1e-6:        # the face may start anywhere: a ring runs from 180 to 540
        return False
    across = [(b - a) * i / 4.0 + a for i in range(4)], [(d - c) * i / 4.0 + c for i in range(4)]
    point = lambda row: all(p.isEqual(row[0], ON_AXIS) for p in row)
    return s.isUClosed() and (s.isVClosed() or all(point([s.value(u, v) for u in across[0]]) for v in (c, d))) or \
        s.isVClosed() and all(point([s.value(u, v) for v in across[1]]) for u in (a, b))


def closed_faces(shape):
    """The whole balls, eggs and rings, with or without holes in them. An IGES file of single faces says nothing about
    where such a face ends: nothing of it is read back, or just the piece that a hole took out of it."""
    return [face for face in shape.Faces if _all_round(face)]


def _middle(face):
    """A point of the face, well inside it."""
    points, triangles = face.tessellate(max(math.sqrt(face.Area) / 60, 0.01))
    corners = max(([points[i] for i in t] for t in triangles), key=lambda c: (c[1] - c[0]).cross(c[2] - c[0]).Length)
    surface = face.Surface
    return surface.value(*surface.parameter((corners[0] + corners[1] + corners[2]) / 3))


def _spline_round(face):
    """Whether a face lies on a spline that goes round, as a scaled ball or ring does, and still has all of it."""
    s = face.Surface
    if s.TypeId != "Part::GeomBSplineSurface" or not (s.isUClosed() or s.isVClosed()):
        return False
    a, b, c, d = s.bounds()
    u0, u1, v0, v1 = face.ParameterRange
    return s.isUClosed() and u1 - u0 > (b - a) * 0.999 or s.isVClosed() and v1 - v0 > (d - c) * 0.999


def _rims(face):
    """The edges of a face that are not there just because it goes round."""
    return [e for e in face.Edges if not e.Degenerated and not e.isSeam(face)]


def _on_own_surfaces(solid):
    """The solid with each such face in pieces that lie on a surface of their own, or None when that fails. A cut leaves
    both halves on the surface that goes round: with a hole over its seam an IGES file then holds a piece too few."""
    if solid.ShapeType != "Solid" or len(solid.Shells) != 1:
        return None
    faces = []
    for face in solid.Faces:
        if not _spline_round(face):
            faces.append(face)
            continue
        s = face.Surface
        a, b, c, d = s.bounds()
        us = (a, (a + b) / 2, b) if s.isUClosed() else (a, b)
        vs = (c, (c + d) / 2, d) if s.isVClosed() else (c, d)
        rims = _rims(face)
        for u in zip(us, us[1:]):
            for v in zip(vs, vs[1:]):
                own = s.copy()
                own.segment(u[0], u[1], v[0], v[1])
                piece = own.toShape()
                for part in piece.generalFuse(rims)[0].Faces if rims else [piece]:
                    p = _middle(part)
                    if face.isInside(p, 1e-4, True):
                        same = part.normalAt(*part.Surface.parameter(p)).dot(face.normalAt(*s.parameter(p))) > 0
                        faces.append(part if same else part.reversed())
    shell = Part.makeShell(faces)
    shell.sewShape(1e-3)
    new = Part.makeSolid(shell)
    right = new.isValid() and new.isClosed() and len(new.Shells) == 1 and \
        abs(new.Volume - solid.Volume) < 1e-2 * abs(solid.Volume) and abs(new.Area - solid.Area) < 1e-2 * solid.Area
    return new if right else None


def _tried_own(solid):
    """_on_own_surfaces(solid), None when the solid can't be made that way."""
    try:
        return _on_own_surfaces(solid)
    except Exception as error:
        App.Console.PrintLog("stepdomes: not on surfaces of their own: %s\n" % error)
        return None


def split(shape, faces=None):
    """The shape with each face that goes all the way round cut in two, or None when it has none.
    faces: a function that gives the faces to cut, when not all of them."""
    if shape.ShapeType in ("Compound", "CompSolid"):        # one by one: cut together, bodies that overlap lose metal
        old = shape.childShapes()
        new = [split(s, faces) for s in old]
        return Part.makeCompound([b or a for a, b in zip(old, new)]) if any(new) else None
    cutters = []
    for face in shape.Faces if faces is None else faces(shape):
        surface = face.Surface
        u0, u1, v0, v1 = face.ParameterRange
        if _whole_egg(face):
            edge = _halving(face)
            cutters += [edge] if edge is not None else []
        elif getattr(surface, "isUPeriodic", lambda: False)():
            cutters.append(Part.Edge(surface.uIso((u0 + u1) / 2.0).trim(v0, v1)))
        elif getattr(surface, "isVPeriodic", lambda: False)():
            cutters.append(Part.Edge(surface.vIso((v0 + v1) / 2.0).trim(u0, u1)))
    if not cutters:
        return None
    parts = shape.generalFuse(cutters)[0]
    parts = parts.Solids or parts.Shells or parts.Faces
    if any(_spline_round(face) and _rims(face) for face in shape.Faces):
        own = _tried_own(shape)
        if own is not None:
            return own
    return parts[0] if len(parts) == 1 else Part.makeCompound(parts)


def _drawn_size(shape, fine):
    """The area and the volume of what FreeCAD draws of the shape, as fine as that part of its size."""
    points, triangles = shape.copy(True, False).tessellate(max(shape.BoundBox.DiagonalLength * fine, 1e-4))
    corners = [[points[i] for i in t] for t in triangles]
    return sum((b - a).cross(c - a).Length for a, b, c in corners) / 2, sum(a.dot(b.cross(c)) for a, b, c in corners) / 6


def _meshed_area(shape, fine):
    import MeshPart
    size = max(shape.BoundBox.DiagonalLength * fine, 1e-4)
    return sum(MeshPart.meshFromShape(Shape=face, LinearDeflection=size, AngularDeflection=0.2).Area
               for face in shape.copy(True, False).Faces)


def _comes_back(shape, want):
    """Whether the shape is drawn whole when it has been written as IGES, as faces and as a solid, and opened again.
    want: its area and volume. A face can be missing in a fine picture and be there in a coarse one."""
    from . import saveas
    with tempfile.TemporaryDirectory(prefix="fw_iges_", ignore_cleanup_errors=True) as folder:
        path = os.path.join(folder, "try.igs")
        for mode in (b"Faces", b"BRep"):
            saveas._with_static(b"write.iges.brep.mode", mode, lambda: shape.exportIges(path))
            back = Part.read(path)
            for fine, off in ((2e-3, 3e-2), (7e-4, 1e-2), (2.5e-4, 5e-3)):
                got = _drawn_size(back, fine)
                if abs(got[0] - want[0]) > off * want[0] or abs(abs(got[1]) - abs(want[1])) > off * abs(want[1]):
                    return False
            for fine in (2e-3, 7e-4):               # and with small angles between the facets: other pieces go then
                if abs(_meshed_area(back, fine) - want[0]) > 1e-2 * want[0]:
                    return False
    return True


def holed_round(shape):
    """Whether the shape has a ball, ring or egg with a hole in it, or one that is cut off slanted: not a plain band
    between two circles, as a round corner on a turned part is."""
    for face in shape.Faces:
        kind, rims = face.Surface.TypeId, _rims(face)
        if rims and any(e.isSeam(face) for e in face.Edges) and kind in (
                "Part::GeomSphere", "Part::GeomToroid", "Part::GeomSurfaceOfRevolution", "Part::GeomBSplineSurface") and (
                len(rims) > 2 or not all(e.isClosed() for e in rims) or _all_round(face)):
            return True
    return False


def as_splines(solid):
    """A solid with a ball or ring that has a hole, its round faces cut in two and each face and edge a spline, for an IGES
    file. With a hole over its seam such a body is read back with a piece too few in some forms, and others take FreeCAD
    minutes to draw: the first form that comes back whole is taken. ValueError when none does."""
    want = _drawn_size(solid, 2.5e-4)
    splines = lambda s: s.copy(True, False).toNurbs()       # with the mesh it is shown by, toNurbs can end FreeCAD
    for form in (lambda: _tried_own(splines(solid)), lambda: splines(split(solid) or solid), lambda: splines(solid)):
        try:
            new = form()
            if new is not None and _comes_back(new, want):
                return new
        except Exception as error:
            App.Console.PrintLog("stepdomes: as splines: %s\n" % error)
    raise ValueError("no form comes back whole")


def needs_halves(shape):
    """Whether a turned face reaches the axis at both ends and has more edges than the one it is closed with."""
    return any(_whole_egg(face) and len([e for e in face.Edges if not e.Degenerated]) > 1 for face in shape.Faces)


def write(shape, path):
    """shape.exportStep() for a shape that may have such faces."""
    if needs_halves(shape):
        try:
            shape = split(shape) or shape
        except Exception as error:
            App.Console.PrintLog("stepdomes: not cut in halves: %s\n" % error)
    done = shape.exportStep(path)
    try_mend(path, [shape])
    return done


def _mend_arcs(file, arcs, turns=None):
    """[(place, number)] for the turned arcs. turns: where the angle starts for the two halves of a face."""
    surfaces = file.surfaces()
    more = file.entities(n for _span, _surface, curve, axis in surfaces for n in (curve, axis))
    at_once = lambda kinds, some: more.update(file.entities(
        n for kind, refs, _sizes in list(more.values()) if kind in kinds for n in refs[:some]))
    at_once(list(KINDS) + [b"AXIS1_PLACEMENT"], 2)      # where the curves lie, and the lines they turn round
    at_once([b"AXIS2_PLACEMENT_3D"], 3)
    swaps, halves = [], {}
    for span, surface, curve, axis in surfaces:
        found = _read_frame(more[curve], more)
        line = more[axis][1]
        if found is None or len(line) != 2:
            continue
        frame, key = found
        foot, direction = (App.Vector(*more[n][2][:3]) for n in line)
        key += frame.line(foot, direction)
        found = [a for a in arcs if _alike(a.key, key)]
        if len(found) > 1:                      # both sides of the axis are in use: which one is this?
            corners = [frame.local(p) for p in file.corners(surface)]
            found = [a for a in found if all(a.meets(p) for p in corners)]
        if not found:
            continue
        arc = found[0]
        if key[0] == "Circle" and len(arc.poles) == 1:
            number = _start_there(file, arc, frame, more[curve][2][0])
        else:
            halves[id(arc)] = halves.get(id(arc), 0) + 1
            number = _piece(file, arc, frame, turns[halves[id(arc)] % 2] if turns else 0.0)
        swaps.append((span, b"%d" % number))
    return swaps
