# SPDX-License-Identifier: LGPL-2.1-or-later
"""Instances to Vary: any dimension of the seed with its own increment along Direction 1 and Direction 2.

SOLIDWORKS lists the dimensions of the features to pattern (a sketch size, a depth, a hole diameter) and each gets
an increment: instance (i, j) is the seed made again with every listed dimension changed by i times its Direction 1
increment plus j times its Direction 2 increment. The seed itself never changes, and it is never edited to find out:
its sketch is solved again on a copy (Sketcher.Sketch) and its solid is built again beside it.

A seed is only made again when the rebuild with nothing changed gives the seed as it is. Where that is not so (a
thin or lofted seed, a modeled thread) the pattern says which feature cannot vary; it never copies it unchanged.

Rows are kept in the pattern's VaryDims text: [{"o": object name, "p": property} or {"o": sketch name, "c": the
constraint's type and points, "i": its number, "w": what it measures}, with "1" and "2" the increments (mm or degrees) and "m" the
extra change of single instances, {"3,1": 2.0} (Modify Instance)].
"""

import json
import math
import re

import FreeCAD as App
import Part

from . import copynames, varyswept

V = App.Vector
SKETCH = "Sketcher::SketchObject"
DATUMS = ("Distance", "DistanceX", "DistanceY", "Radius", "Diameter", "Angle")
EXTRUDES = ("PartDesign::Pad", "PartDesign::Pocket")
TURNED = ("PartDesign::Revolution", "PartDesign::Groove")
HOLE = "PartDesign::Hole"


def _fw_log(site, err):
    try:
        App.Console.PrintLog("FreeCAD varydims %s: %s\n" % (site, err))
    except Exception:
        pass


# ------------------------------------------------------------------------------------- the rows
def parse(text):
    """The rows of a VaryDims text."""
    try:
        rows = json.loads(text) if text else []
        return [r for r in rows if isinstance(r, dict) and r.get("o") and ("p" in r or "c" in r)]
    except ValueError:
        return []


def rows_of(pattern):
    """A pattern's rows. Its VaryObjects are the same objects as links: a copied or pasted part gets new object
    names, and the links are what FreeCAD renames with it."""
    rows = parse(getattr(pattern, "VaryDims", "") or "")
    links = list(getattr(pattern, "VaryObjects", None) or [])
    if len(links) == len(rows):
        for row, link in zip(rows, links):
            row["o"] = link.Name
    for row in rows:
        sketch = pattern.Document.getObject(row["o"]) if "c" in row else None
        if sketch is not None and sketch.TypeId == SKETCH:
            _follow(row, sketch)
    return rows


def _follow(row, sketch):
    """The row as its dimension is now. Display As Diameter makes a radius dimension a diameter one: the
    increments are doubled with it, the instances stay as they are."""
    number, factor = find(sketch, row["c"], row.get("i"), where=row.get("w"))
    if number is None:
        return
    if factor != 1.0:
        for k in ("1", "2"):
            if k in row:
                row[k] = float(row[k] or 0.0) * factor
        if row.get("m"):
            row["m"] = {at: float(v or 0.0) * factor for at, v in row["m"].items()}
    c = sketch.Constraints[number]
    row["c"], row["i"], row["w"] = _key(c, _ids(sketch)), number, measures(sketch, c)


def store(pattern, rows):
    """Write the rows on a pattern, only when they changed."""
    text = dump(rows)
    if pattern.VaryDims != text:
        pattern.VaryDims = text
    links = [pattern.Document.getObject(r["o"]) for r in rows]
    if None in links:
        links = []
    if "VaryObjects" not in pattern.PropertiesList:
        if not links:
            return
        pattern.addProperty("App::PropertyLinkListHidden", "VaryObjects", "Instances to Vary",
                            "The objects whose dimensions vary, row by row")
        pattern.setEditorMode("VaryObjects", 2)
    if list(pattern.VaryObjects) != links:
        pattern.VaryObjects = links


def dump(rows):
    return json.dumps(rows, sort_keys=True, separators=(",", ":")) if rows else ""


def same(a, b):
    """Two rows name the same dimension."""
    return a["o"] == b["o"] and a.get("p") == b.get("p") and a.get("c") == b.get("c")


def _ids(sketch):
    """{index: number} of a sketch's geometry by the numbers it keeps when other lines are deleted; "x7" is an
    outside edge (its index is below -2 and moves when an outside edge before it is taken out)."""
    import Sketcher
    out = {i: Sketcher.GeometryFacade(g).Id for i, g in enumerate(sketch.Geometry)}
    for k, g in enumerate(getattr(sketch, "ExternalGeo", None) or []):
        if k > 1:                   # 0 and 1 are the axes
            out[-k - 1] = "x%d" % Sketcher.ExternalGeometryFacade(g).Id
    return out


def newest(ids):
    """The highest number in a sketch: geometry with a higher one was drawn later."""
    return max([int(str(n).lstrip("x")) for n in ids.values()] or [0])


def _key(c, ids):
    """What a dimension is on, by the geometry's own numbers: it holds when other lines are deleted."""
    out = [c.Type]
    for geo, pos in ((c.First, c.FirstPos), (c.Second, c.SecondPos), (c.Third, c.ThirdPos)):
        out += [ids.get(geo, geo), pos]
    return out


def measures(sketch, c):
    """[value, [what it is between]] of a dimension in the sketch: a point as [x, y], a line it runs from as [its point
    nearest to the origin, its direction]. A sketch fillet, Trim or Split puts a dimension on other geometry with other
    numbers, and it still measures the same between the same places."""
    out = []
    for geo, pos in ((c.First, c.FirstPos), (c.Second, c.SecondPos), (c.Third, c.ThirdPos)):
        if geo == -2000:
            continue
        if pos:
            points = [sketch.getPoint(geo, pos)]
        else:
            curve = sketch.Geometry[geo] if geo >= 0 else sketch.ExternalGeo[-geo - 1]
            if not isinstance(curve, Part.LineSegment):
                points = [getattr(curve, "Center", V())]
            elif c.Second == -2000 and c.Type != "Angle":
                points = [curve.StartPoint, curve.EndPoint]
            else:
                way = (curve.EndPoint - curve.StartPoint).normalize()
                foot = curve.StartPoint - way * curve.StartPoint.dot(way)
                out.append([foot.x, foot.y, way.x * way.x - way.y * way.y, 2 * way.x * way.y])
                continue
        out += [[q.x, q.y] for q in points]
    value = abs(c.Value) / (2.0 if c.Type == "Diameter" else 1.0)
    return [round(value, 6), [[round(n, 6) + 0.0 for n in item] for item in out]]


def _measures_same(a, b):
    def near(p, q):
        return len(p) == len(q) and all(abs(m - n) < 1e-4 for m, n in zip(p, q))
    left = list(b[1])
    for item in a[1]:
        k = next((k for k, other in enumerate(left) if near(item, other)), None)
        if k is None:
            return False
        left.pop(k)
    return not left and abs(a[0] - b[0]) < 1e-4


ROUND = {"Radius": ("Diameter", 2.0), "Diameter": ("Radius", 0.5)}     # {type: (it can become, its value times)}


def find(sketch, key, number=None, last=None, name="", where=None):
    """(number, factor) of the sketch dimension that had this _key, (None, 1.0) when it is gone. number and name:
    its own then. last: the newest() geometry then, for a tool that draws a line again with a new number: the
    dimension in the same place on a newer line is the same one. where: what it did measure (measures()). factor: what its values are multiplied by, for a
    radius that is shown as a diameter since then or the other way round."""
    ids, wanted = _ids(sketch), list(key)
    for k in (1, 3, 5):             # a row from 0.5.5 has the index of an outside edge
        if isinstance(wanted[k], int) and wanted[k] < 0:
            wanted[k] = ids.get(wanted[k], wanted[k])
    other, factor = ROUND.get(wanted[0], ("", 1.0))
    same, named, placed = [], [], []
    constraints = sketch.Constraints
    for i, c in enumerate(constraints):
        if c.Type not in (wanted[0], other):
            continue
        rank = (not c.Driving, c.Type == other, c.Name != name, i != number, i)
        if _key(c, ids)[1:] == wanted[1:]:
            same.append(rank)
        elif name and c.Name == name:
            named.append(rank)
        elif where and _measures_same(measures(sketch, c), where):
            placed.append(rank)
    if same or named or placed:
        i = min(same or named or placed)[-1]
    elif number is not None and last is not None and 0 <= number < len(constraints) and \
            _drawn_again(constraints[number], wanted, ids, last):
        i = number
    else:
        return None, 1.0
    return i, factor if constraints[i].Type == other else 1.0


def _drawn_again(c, wanted, ids, last):
    now = _key(c, ids)
    if now[0] != wanted[0] or (now[2], now[4], now[6]) != (wanted[2], wanted[4], wanted[6]):
        return False
    known = set(ids.values())
    for new, old in zip(now[1::2], wanted[1::2]):
        if new != old and (old in known or str(new).startswith("x") != str(old).startswith("x")
                           or not str(new).lstrip("x").isdigit() or int(str(new).lstrip("x")) <= last):
            return False
    return True


def constraint_of(row, sketch):
    """The number of the sketch dimension a row names now, None when it is gone or a driven one."""
    number = find(sketch, row["c"], row.get("i"), where=row.get("w"))[0]
    if number is None:
        return None
    c = sketch.Constraints[number]
    return number if c.Driving and getattr(c, "IsActive", True) else None


def _sketch(feature):
    """The seed's own sketch, or None (a face, a contour helper)."""
    profile = getattr(feature, "Profile", None)
    if isinstance(profile, (list, tuple)):
        profile = profile[0] if profile else None
    return profile if getattr(profile, "TypeId", "") == SKETCH else None


def place(feature, sketch):
    """How changes() names a dimension's sketch: a Sweep or Loft has several."""
    return sketch.Name if varyswept.takes(feature) else "sketch"


def sketches(feature):
    """The sketches with dimensions of the seed: its profile, and of a Sweep or Loft its path and guide curves too."""
    if varyswept.takes(feature):
        return varyswept.sketches(feature)
    sketch = _sketch(feature)
    return [sketch] if sketch is not None else []


def _own(feature):
    """The seed's own dimensions that can vary: [(property, kind)]."""
    if varyswept.takes(feature):
        return varyswept.own(feature)
    kind = str(getattr(feature, "Type", ""))
    out = []
    if feature.TypeId in EXTRUDES:
        if kind in ("Length", "TwoLengths"):
            out.append(("Length", "mm"))
        if kind == "TwoLengths" or (str(getattr(feature, "SideType", "")) == "Two sides"
                                    and str(getattr(feature, "Type2", "")) == "Length"):
            out.append(("Length2", "mm"))
        from . import bossthrough
        out = [row for row in out if not bossthrough.owns(feature, row[0])]
    elif feature.TypeId in TURNED:
        if kind == "Angle":
            out.append(("Angle", "deg"))
    elif feature.TypeId == HOLE:
        names = ["Diameter"]
        if str(feature.DepthType) == "Dimension":
            names.append("Depth")
        if str(feature.HoleCutType) != "None":
            names += ["HoleCutDiameter", "HoleCutDepth"]
        for name in names:
            if "ReadOnly" not in feature.getEditorMode(name) and not (name == "Diameter" and feature.Threaded):
                out.append((name, "mm"))
        if "HoleCutDepth" in [n for n, _k in out] and not _flat_step(feature):
            out = [r for r in out if r[0] != "HoleCutDepth"]    # a countersink's depth follows its diameter
    else:
        from . import varydress
        name = varydress.size(feature)          # (a dome of 0 is tangent to the wall beside it: no dimension)
        if name and varydress.takes(feature) and float(getattr(feature, name)):
            out.append((name, "deg" if name == "Angle" else "mm"))
    return out


def _label(obj, path, fallback):
    try:
        from . import equations
        return equations.sw_name(obj, path) or fallback
    except Exception as err:
        _fw_log("name", err)
        return fallback


def dimensions(features):
    """Every dimension of the features to pattern that can vary: [(row, "D1@Sketch2", value, "mm" / "deg")]."""
    from . import varydress
    out, seen = [], set()
    for feature in features:
        if feature.TypeId not in EXTRUDES + TURNED + (HOLE,) and not varydress.size(feature) and not varyswept.takes(feature):
            continue
        for sketch in sketches(feature):
            if sketch.Name in seen:
                continue
            seen.add(sketch.Name)
            ids = _ids(sketch)
            for i, c in enumerate(sketch.Constraints):
                if c.Type not in DATUMS or not c.Driving or not getattr(c, "IsActive", True):
                    continue
                if feature.TypeId == HOLE and c.Type in ("Radius", "Diameter"):
                    continue        # a Hole takes the centers of its sketch, not the size of the circles
                value = math.degrees(c.Value) if c.Type == "Angle" else c.Value
                out.append(({"o": sketch.Name, "c": _key(c, ids), "i": i, "w": measures(sketch, c)},
                            _label(sketch, "Constraints[%d]" % i, "D%d@%s" % (i + 1, sketch.Label)),
                            value, "deg" if c.Type == "Angle" else "mm"))
        for prop, unit in _own(feature):
            out.append(({"o": feature.Name, "p": prop}, _label(feature, prop, "%s@%s" % (prop, feature.Label)),
                        float(getattr(feature, prop)), unit))
    return out


def describe(row, doc):
    """(name, value, unit) of a row's dimension now, or None when it is gone."""
    obj = doc.getObject(row["o"])
    if obj is None:
        return None
    if "p" in row:
        if row["p"] not in obj.PropertiesList:
            return None
        return (_label(obj, row["p"], "%s@%s" % (row["p"], obj.Label)), float(getattr(obj, row["p"])),
                "deg" if row["p"].startswith("Angle") else "mm")
    i = constraint_of(row, obj) if obj.TypeId == SKETCH else None
    if i is None:
        return None
    c = obj.Constraints[i]
    angle = c.Type == "Angle"
    return (_label(obj, "Constraints[%d]" % i, "D%d@%s" % (i + 1, obj.Label)),
            math.degrees(c.Value) if angle else c.Value, "deg" if angle else "mm")


def extra(row, key):
    """What Modify Instance adds to a row's dimension at one instance (its name as in Instances to Skip)."""
    return float((row.get("m") or {}).get("%d,%d" % tuple(key), 0.0))


def owners(features):
    """The names of the objects whose dimensions belong to these features: the features and their sketches."""
    return {o.Name for f in features for o in [f] + sketches(f)}


def changes(rows, features, i, j, key=None):
    """{feature name: {property or ("sketch", constraint number): change}} of instance (i, j), named key."""
    out = {}
    for row in rows:
        step = float(row.get("1") or 0.0) * i + float(row.get("2") or 0.0) * j + (extra(row, key) if key else 0.0)
        if abs(step) < 1e-12:
            continue
        taken = False
        for feature in features:
            if "p" in row:
                if feature.Name == row["o"]:
                    out.setdefault(feature.Name, {})[row["p"]] = step
                    taken = True
                continue
            sketch = next((s for s in sketches(feature) if s.Name == row["o"]), None)
            if sketch is None:
                continue
            number = constraint_of(row, sketch)
            if number is not None:
                out.setdefault(feature.Name, {})[place(feature, sketch), number] = step
                taken = True
        if not taken:
            raise RuntimeError("Instances to Vary: a dimension it changes is gone or driven. Edit the pattern and take it "
                               "out of the list, or select it again.")
    return out


# ------------------------------------------------------------------------------- the sketch again
def _with_value(constraint, value):
    """A copy of a sketch dimension with another value (Constraint.Value cannot be written)."""
    import io
    import zipfile
    import Sketcher
    source = zipfile.ZipFile(io.BytesIO(bytes(constraint.dumpContent())))
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w") as target:
        for name in source.namelist():
            text = source.read(name)
            if name == "Persistence.xml":
                text = re.sub(br' Value="[^"]*"', b' Value="%s"' % repr(float(value)).encode(), text, count=1)
            target.writestr(name, text)
    out = Sketcher.Constraint()
    out.restoreContent(bytearray(packed.getvalue()))
    return out


def _pins(index, g):
    """Constraints that hold a piece of geometry where it is, None when it cannot be held."""
    import Sketcher
    if isinstance(g, Part.LineSegment):
        points = [(1, g.StartPoint), (2, g.EndPoint)]
    elif isinstance(g, Part.Point):
        points = [(1, V(g.X, g.Y, 0))]
    elif isinstance(g, Part.Circle):
        points = [(3, g.Center)]
    elif isinstance(g, Part.ArcOfCircle):
        points = [(1, g.StartPoint), (2, g.EndPoint), (3, g.Center)]
    else:
        return None
    out = []
    for pos, p in points:
        out += [Sketcher.Constraint("DistanceX", index, pos, p.x), Sketcher.Constraint("DistanceY", index, pos, p.y)]
    if isinstance(g, Part.Circle):
        out.append(Sketcher.Constraint("Radius", index, g.Radius))
    return out


def reads(text, sketch, number):
    """True when an equation's text uses dimension number of the sketch."""
    name = sketch.Constraints[number].Name
    return bool(re.search(r"Constraints\[%d\]" % number, text) or
                name and re.search(r"Constraints\.%s\b" % re.escape(name), text))


def _tied(sketch, numbers):
    """The label of a varied dimension that an equation reads, else None: the equation would not follow."""
    for obj in [sketch] + list(sketch.InList):
        for _path, text in getattr(obj, "ExpressionEngine", None) or []:
            for i in numbers:
                if reads(text, sketch, i):
                    return _label(sketch, "Constraints[%d]" % i, "D%d@%s" % (i + 1, sketch.Label))
    return None


def _marks(shape):
    """Points that tell where an edge or a point is."""
    if shape.ShapeType == "Vertex":
        return [shape.Point]
    a, b = shape.FirstParameter, shape.LastParameter
    return [shape.valueAt(a + (b - a) * f) for f in (0.0, 0.3, 0.6, 1.0)]


def _points(g):
    """Points that tell where a line, an arc or a circle of a sketch is."""
    if isinstance(g, Part.Point):
        return [V(g.X, g.Y, 0)]
    radius = getattr(g, "Radius", None)
    return [p for p in (getattr(g, "StartPoint", None), getattr(g, "EndPoint", None), getattr(g, "Center", None),
                        V(radius, 0, 0) if radius is not None else None) if p is not None]


def corners(geometry, constraints):
    """How each corner between two lines turns: a cut corner that has turned over stands out of the shape, and a split line can
    fold back on itself or lose one of its halves, while all their dimensions still fit."""
    out = []
    for c in constraints:
        if c.Type not in ("Coincident", "Tangent") or min(c.First, c.Second) < 0 or c.FirstPos not in (1, 2) or c.SecondPos not in (1, 2):
            continue
        a, b = geometry[c.First], geometry[c.Second]
        if isinstance(a, Part.LineSegment) and isinstance(b, Part.LineSegment):
            a, b = [(g.EndPoint - g.StartPoint) * (1 if pos == 1 else -1) for g, pos in ((a, c.FirstPos), (b, c.SecondPos))]
            turn, size = a.x * b.y - a.y * b.x, a.Length * b.Length
            if min(a.Length, b.Length) < 1e-4:
                out.append("gone")
            else:
                out.append(turn > 0 if abs(turn) > 1e-6 * size else "on" if a.dot(b) < 0 else "back")
    return out


class Solved:
    """The seed's sketch solved again beside it, with some dimensions changed."""

    def __init__(self, sketch, solves=True):
        """solves: False when the geometry with the changes comes from elsewhere, and this only makes its shape."""
        self.sketch = sketch
        self.count = sketch.GeometryCount
        self.geometry = list(sketch.Geometry) + list(reversed(list(sketch.ExternalGeo)))
        self.plain = [not sketch.getConstruction(i) for i in range(self.count)]
        self.constraints = [c for c in sketch.Constraints]
        self.names = None
        if not solves:
            return
        used = set()
        for c in self.constraints:
            used.update(g for g in (c.First, c.Second, c.Third) if -2000 < g < 0)
        self.held = []
        total = len(self.geometry)
        blocked = {c.First for c in self.constraints if c.Type == "Block"}
        for index in range(total):
            outside = index >= self.count
            if not outside and index not in blocked:
                continue
            pins = _pins(index, self.geometry[index])
            if pins is None:
                if outside and index - total not in used:
                    continue
                raise RuntimeError("%s holds on to a curve that cannot be kept in place" % sketch.Label)
            self.held += pins

    def solve(self, change):
        """The geometry with {constraint number: change} (mm or degrees). Where a corner turns over with all of it at once, or
        there is no way, the changes come in small steps, and then with the point in a split line held where it was."""
        if not change:
            return self._solve(change, self.geometry)
        self._sizes(change)
        kept = [c for c in self.constraints if max(c.First, c.Second) < self.count]
        was, turned, error = corners(self.geometry, kept), None, None
        for split in ([], self._splits(kept)):
            for steps in (1, 24):
                if turned is not None and split:
                    break
                try:
                    out = self.geometry
                    for k in range(1, steps + 1):
                        out = self._settled({i: step * k / steps for i, step in change.items()}, out, split)
                        out = out + self.geometry[self.count:]
                except RuntimeError as err:
                    error = err
                    continue
                out = out[:self.count]
                now = corners(out, kept)
                if now == was:
                    return out
                if steps > 1 and "gone" not in now:
                    turned = out        # a dimension of the shape itself turns it
        if turned is None:
            raise error or RuntimeError("%s cannot be solved with it" % self.sketch.Label)
        return turned

    def _splits(self, constraints):
        """The shorter half of each split line keeps its length: nothing else may say where the line is split."""
        import Sketcher
        out = []
        for c, turn in zip([c for c in constraints if corners(self.geometry, [c])], corners(self.geometry, constraints)):
            if turn == "on" and c.Type == "Tangent":
                index = min((c.First, c.Second), key=lambda g: self.geometry[g].length())
                out.append(Sketcher.Constraint("Distance", index, self.geometry[index].length()))
        return out

    def _settled(self, change, geometry, split):
        """Solved, and solved again from there: the last of FreeCAD's solvers can say yes to a shape that is still a few tenths
        beside its sizes."""
        out = self._solve(change, geometry, split)
        for _again in range(5):
            was, out = out, self._solve(change, out + self.geometry[self.count:], split)
            if all((p - q).Length < 1e-6 for a, b in zip(was, out) for p, q in zip(_points(a), _points(b))):
                return out
        raise RuntimeError("%s cannot be solved with it" % self.sketch.Label)

    def _sizes(self, change):
        """Stops when a dimension would turn over."""
        for i, step in change.items():
            c = self.constraints[i]
            value = c.Value + (math.radians(step) if c.Type == "Angle" else step)
            if step and c.Driving and getattr(c, "IsActive", True) and (
                    value <= 1e-7 if c.Type in ("Distance", "Radius", "Diameter") else
                    abs(c.Value) > 1e-7 and value / c.Value <= 1e-7):
                angle = c.Type == "Angle"
                raise RuntimeError("%s would be %.4g%s" % (
                    _label(self.sketch, "Constraints[%d]" % i, "a dimension"),
                    abs(math.degrees(value) if angle else value) * (-1 if value * c.Value < 0 else 1),
                    "\u00b0" if angle else " mm"))

    def _solve(self, change, geometry, split=()):
        import Sketcher
        solver = Sketcher.Sketch()
        solver.addGeometry(geometry)
        solver.addConstraint(self.held)
        for i, c in enumerate(self.constraints):
            if c.Type == "Block" or not c.Driving or not getattr(c, "IsActive", True):
                continue
            step = change.get(i)
            if step:
                c = _with_value(c, c.Value + (math.radians(step) if c.Type == "Angle" else step))
            solver.addConstraint(c)
        for c in split:
            solver.addConstraint(c)
        if solver.solve() != 0:
            raise RuntimeError("%s cannot be solved with it" % self.sketch.Label)
        # (the solver gives a sketch point back as a vector: a Hole Wizard hole stands on such points)
        return [Part.Point(g) if isinstance(g, V) else g for g in list(solver.Geometries)[:self.count]]

    def check(self):
        """Solved with nothing changed it is the sketch as it is."""
        for was, now in zip(self.sketch.Geometry, self.solve({})):
            a, b = was.toShape(), now.toShape()
            if any(p.distanceToPoint(q) > 1e-5 for p, q in zip(_marks(a), _marks(b))):
                raise RuntimeError("%s cannot be solved again as it is" % self.sketch.Label)

    def shape(self, geometry):
        """The sketch's edges with that geometry, in the body's coordinates as Sketch.Shape has them."""
        edges = [g.toShape() for g, plain in zip(geometry, self.plain) if plain and not isinstance(g, Part.Point)]
        shape = Part.makeCompound([Part.Wire(group) for group in Part.sortEdges(edges)])
        shape.Placement = self.sketch.Placement
        if self.names is None:
            self.names = {}
            self.names = copynames.SeedNames(self.shape(self.sketch.Geometry), self.sketch.Shape)
        return self.names.put(shape) if self.names else shape


# --------------------------------------------------------------------------------- the solid again
def _turned_axis(feature, geometry):
    """(point, direction) of a Revolution's axis, in the body's coordinates."""
    sketch = _sketch(feature)
    link = getattr(feature, "ReferenceAxis", None)
    sub = (link[1][0] if link and link[1] else "") if link else ""
    if link and link[0] is sketch and geometry is not None and sub not in ("", "H_Axis", "V_Axis", "N_Axis") \
            and not sub.startswith("External"):
        number = _line_of(sketch, sub)
        if number is None:          # (with the axis where it was, the instance would be something else)
            raise RuntimeError("its axis is not a line of %s" % sketch.Label)
        if number >= 0:
            g = geometry[number]
            place = sketch.Placement
            return place.multVec(g.StartPoint), place.Rotation.multVec(g.EndPoint - g.StartPoint)
    return V(feature.Base), V(feature.Axis)


def _line_of(sketch, sub):
    """The number of the sketch line a link names: "Axis1" is the second construction line, "Axis" (as FreeCAD keeps
    "Axis0") the first, "Edge4" a line of the profile. -1: an outside edge in the profile, which stays."""
    lines = [(n, g) for n, g in enumerate(sketch.Geometry) if isinstance(g, Part.LineSegment)]
    if sub.startswith("Axis"):
        lines = [n for n, _g in lines if sketch.getConstruction(n)]
        number = int(sub[4:]) if sub[4:].isdigit() else 0 if sub == "Axis" else len(lines)
        return lines[number] if number < len(lines) else None
    try:
        a, b = [sketch.Placement.inverse().multVec(v.Point) for v in sketch.Shape.getElement(sub).Vertexes]
    except Exception as err:
        _fw_log("axis", err)
        return None
    outside = [(-1, g) for g in list(sketch.ExternalGeo)[2:] if isinstance(g, Part.LineSegment)]
    for n, g in [(n, g) for n, g in lines if not sketch.getConstruction(n)] + outside:
        if min((a - g.StartPoint).Length + (b - g.EndPoint).Length,
               (b - g.StartPoint).Length + (a - g.EndPoint).Length) < 1e-5:
            return n
    return None


def _turned(feature, shape, geometry, change):
    if str(feature.Type) != "Angle" or (str(getattr(feature, "SideType", "One side") or "One side")
                                        not in ("One side", "Symmetric")):
        return None
    wires = [w for w in shape.Wires if w.isClosed()]
    if not wires:
        return None
    face = Part.makeFace(wires, "Part::FaceMakerBullseye")
    point, axis = _turned_axis(feature, geometry)
    angle = float(feature.Angle) + change.get("Angle", 0.0)
    if not 0 < angle <= 360.0 + 1e-9:
        raise RuntimeError("the angle would be %.4g\u00b0" % angle)
    if feature.Reversed:
        axis = axis * -1
    if getattr(feature, "Midplane", False) or str(getattr(feature, "SideType", "")) == "Symmetric":
        face = face.copy()
        face.rotate(point, axis, -angle / 2.0)
    return face.revolve(point, axis, min(angle, 360.0))


def _profile_of(solid, point, down):
    """The half outline of a drilled hole as [(radius, depth)], from its solid."""
    side = down.cross(V(1, 0, 0))
    if side.Length < 0.5:
        side = down.cross(V(0, 1, 0))
    side.normalize()
    far = solid.BoundBox.DiagonalLength * 2 + 1.0
    corners = [point - down * far, point - down * far + side * far, point + down * far + side * far, point + down * far]
    cut = solid.common(Part.Face(Part.makePolygon(corners + [corners[0]])))
    if len(cut.Faces) != 1 or any(not isinstance(e.Curve, Part.Line) for e in cut.Faces[0].OuterWire.Edges):
        return None
    out = []
    for vertex in cut.Faces[0].OuterWire.OrderedVertexes:
        off = vertex.Point - point
        out.append([off.dot(side), off.dot(down)])
    # from the top on the axis, around the outside, to the bottom on the axis
    on = [n for n, p in enumerate(out) if p[0] < 1e-6]
    if len(on) != 2:
        return None
    top = min(on, key=lambda n: out[n][1])
    turned = out[top:] + out[:top]
    if turned[1][0] < 1e-6:                  # the other way around: the axis edge came first
        turned = [turned[0]] + turned[:0:-1]
    return turned


def _hole_base(hole):
    """(solids of the hole, where each starts, the way down, half outline) or None."""
    if getattr(hole, "ModelThread", False) and hole.Threaded or getattr(hole, "Tapered", False):
        return None
    tool = hole.AddSubShape
    if tool.isNull() or not tool.Solids:
        return None
    sketch = _sketch(hole)
    if sketch is None:
        return None
    down = sketch.Placement.Rotation.multVec(V(0, 0, 1 if hole.Reversed else -1))
    solids, starts = tool.Solids, []
    level = max(solids[0].Vertexes, key=lambda v: -v.Point.dot(down)).Point.dot(down)
    for solid in solids:
        centre = V(solid.CenterOfMass)
        starts.append(centre + down * (level - centre.dot(down)))
    outline = _profile_of(solids[0], starts[0], down)
    return (solids, starts, down, outline) if outline else None


def _flat_step(hole):
    """True when the hole's top widens in a flat step (a counterbore), not in a cone."""
    try:
        base = _hole_base(hole)
        small = float(hole.Diameter) / 2.0
        points = base[3]
        n = next(k for k in range(1, len(points)) if abs(points[k][0] - small) < 1e-4)
        return n > 1 and abs(points[n][1] - points[n - 1][1]) < 1e-6
    except Exception:
        return False


def _hole_outline(hole, points, change):
    """The half outline with Diameter, Depth, HoleCutDiameter and HoleCutDepth changed (mm)."""
    points = [list(p) for p in points]
    small, large = float(hole.Diameter) / 2.0, float(hole.HoleCutDiameter) / 2.0
    first = next((n for n in range(1, len(points)) if abs(points[n][0] - small) < 1e-4), None)
    if first is None or first + 1 >= len(points) or abs(points[first + 1][0] - small) > 1e-4:
        return None
    last = first + 1
    head = first - 1 if first > 1 else None
    slope = 0.0
    if head is not None:
        if abs(points[head][0] - large) > 1e-4:
            return None
        slope = (points[first][1] - points[head][1]) / (points[head][0] - points[first][0])
    grown = change.get("HoleCutDiameter", 0.0) / 2.0
    if grown and head is None:
        return None
    if grown:
        for n in range(1, first):
            points[n][0] += grown
        points[first][1] += grown * slope
    deeper = change.get("HoleCutDepth", 0.0)
    if deeper:
        if head is None or abs(slope) > 1e-9:
            return None
        points[head][1] += deeper
        points[first][1] += deeper
    wider = change.get("Diameter", 0.0) / 2.0
    tip = points[last + 1][1] - points[last][1] if last + 1 < len(points) else 0.0
    if wider:
        points[first][0] += wider
        points[last][0] += wider
        points[first][1] -= wider * slope
        more = tip * wider / small
        if last + 1 < len(points):
            points[last + 1][1] += more
        if getattr(hole, "DrillForDepth", False) and str(hole.DrillPoint) == "Angled":
            points[last][1] -= more         # the depth is measured to the tip
            for n in range(last + 1, len(points)):
                points[n][1] -= more
    longer = change.get("Depth", 0.0)
    for n in range(last, len(points)):
        points[n][1] += longer
    if points[first][0] <= 1e-7:
        raise RuntimeError("the diameter would be %.4g mm" % (2 * points[first][0]))
    if points[last][1] <= points[first][1] + 1e-7:
        raise RuntimeError("the hole would have no depth")
    if head is not None and (points[head][0] <= points[first][0] or points[first][1] <= 1e-9):
        raise RuntimeError("the hole would be wider than its counterbore or countersink")
    return points


def _hole(hole, change, moved):
    """The hole's solids again. moved(start) is where a hole that starts there goes (sketch dimensions)."""
    base = _hole_base(hole)
    if base is None:
        return None
    _solids, starts, down, points = base
    points = _hole_outline(hole, points, change)
    if points is None:
        return None
    side = down.cross(V(1, 0, 0))
    if side.Length < 0.5:
        side = down.cross(V(0, 1, 0))
    side.normalize()
    out = []
    for start in starts:
        at = moved(start)
        outline = [at + side * r + down * z for r, z in points]
        out.append(Part.Face(Part.makePolygon(outline + [outline[0]])).revolve(at, down, 360.0))
    return out[0] if len(out) == 1 else Part.makeCompound(out)


def _hole_mover(sketch, geometry):
    """Where the hole at a point goes when the sketch's points and circles do."""
    def spots(items):
        out = []
        for g in items:
            if isinstance(g, Part.Point):
                out.append(V(g.X, g.Y, 0))
            elif isinstance(g, (Part.Circle, Part.ArcOfCircle)):
                out.append(V(g.Center))
            else:
                out.append(None)
        return out
    before = spots(list(sketch.Geometry))
    after = spots(geometry)
    normal = sketch.Placement.Rotation.multVec(V(0, 0, 1))

    def moved(start):
        best = None
        for a, b in zip(before, after):
            if a is None:
                continue
            off = start - sketch.Placement.multVec(a)
            gap = (off - normal * off.dot(normal)).Length
            if best is None or gap < best[0]:
                best = (gap, a, b)
        if best is None or best[0] > 1e-4:
            raise RuntimeError("its holes are not on the points of %s" % sketch.Label)
        return start + sketch.Placement.Rotation.multVec(best[2] - best[1])
    return moved


def has_depth(feature):
    """The depth increment changes it: a Blind extrude or cut, a hole with a depth."""
    if feature.TypeId in EXTRUDES:
        return str(feature.Type) in ("Length", "TwoLengths")
    return feature.TypeId == HOLE and str(feature.DepthType) == "Dimension"


def can_grow(feature):
    """The size increment changes it."""
    return feature.TypeId in EXTRUDES + TURNED or feature.TypeId == HOLE and not feature.Threaded


class Seed:
    """One feature to pattern, made again with its dimensions changed."""

    def __init__(self, feature, extrude, again=None, solve=None):
        """extrude(feature, sketch shape or None, change, longer, grow, placement): patterns' own Pad / Pocket.
        solve({constraint number: change}): the sketch's geometry with the changes, None: Solved.solve makes it.
        again(feature, placement): the seed as the pattern makes it at every instance when nothing varies, None where
        that is a copy of the seed."""
        self.feature, self.extrude, self.again, self.solve = feature, extrude, again, solve
        self.solved, self.solves, self.curves = None, {}, {}
        self.checked = False
        self.names = None

    def _build(self, change, longer, grow, placement):
        """The seed's material at an instance, None when this kind of feature is not made here."""
        made = self._material(change, longer, grow, placement)
        if made is not None and self.feature.TypeId not in EXTRUDES:
            made.Placement = placement.multiply(made.Placement)
        return made

    def _material(self, change, longer, grow, placement):
        feature, sketch = self.feature, _sketch(self.feature)
        if varyswept.takes(feature):
            return self._swept(change, longer, grow)
        numbers = {key[1]: step for key, step in change.items() if isinstance(key, tuple)}
        own = {key: step for key, step in change.items() if not isinstance(key, tuple)}
        shape = geometry = None
        if numbers and self.solve:
            self.solved = self.solved or Solved(sketch, solves=False)
            geometry = self.solve(numbers)
        elif numbers:
            tied = _tied(sketch, numbers)
            if tied:
                raise RuntimeError("an equation uses %s" % tied)
            if self.solved is None:
                self.solved = Solved(sketch)
                self.solved.check()
            geometry = self.solved.solve(numbers)
        if feature.TypeId == HOLE:
            if longer:
                own["Depth"] = own.get("Depth", 0.0) + longer
            if grow != 1.0:
                own["Diameter"] = own.get("Diameter", 0.0) + float(feature.Diameter) * (grow - 1.0)
                if str(feature.HoleCutType) != "None":
                    own["HoleCutDiameter"] = own.get("HoleCutDiameter", 0.0) + float(feature.HoleCutDiameter) * (grow - 1.0)
            return _hole(feature, own, _hole_mover(sketch, geometry) if geometry else lambda start: start)
        if geometry is not None:
            shape = self.solved.shape(geometry)
        if feature.TypeId in TURNED:
            shape = shape if shape is not None else (sketch.Shape if sketch is not None else None)
            if shape is None:
                return None
            shape = copynames.scaled(shape, grow)
            return _turned(feature, shape, geometry, own)
        if feature.TypeId in EXTRUDES:
            for name, more in (("Length", longer), ("Length2", 0.0)):
                value = float(getattr(feature, name)) + own.get(name, 0.0) + more
                if (more or own.get(name)) and value <= 1e-7:
                    raise RuntimeError("the length would be %.4g mm" % value)
            return self.extrude(feature, shape, own, longer, grow, placement)
        return None

    def _swept(self, change, _longer, _grow):
        """A Sweep or Loft. change: {(sketch name, constraint number) or own property: how much more}."""
        geometry = {}
        for sketch in sketches(self.feature):
            numbers = {key[1]: step for key, step in change.items() if isinstance(key, tuple) and key[0] == sketch.Name}
            if not numbers:
                continue
            if self.solve:
                geometry[sketch.Name] = self.solve(sketch)
                continue
            tied = _tied(sketch, numbers)
            if tied:
                raise RuntimeError("an equation uses %s" % tied)
            if sketch.Name not in self.solves:
                self.solves[sketch.Name] = Solved(sketch)
                self.solves[sketch.Name].check()
            geometry[sketch.Name] = self.solves[sketch.Name].solve(numbers)
        curves = {s.Name: self.curves.setdefault(s.Name, varyswept.Curves(s)) for s in sketches(self.feature)}
        return varyswept.made(self.feature, geometry, lambda sketch, some: curves[sketch.Name].shape(some),
                              {key: step for key, step in change.items() if not isinstance(key, tuple)})

    def make(self, change, longer, grow, placement):
        """The changed seed. Raises RuntimeError (why) when it cannot be made. (Its names: named.)"""
        if not self.checked:
            self._check()
            self.checked = True
        made = self._build(change, longer, grow, placement)
        if made is None or made.isNull() or made.Volume < 1e-9:
            raise RuntimeError("the changed dimensions give no solid")
        return made

    def named(self, made):
        """made with the names that the instance has when nothing varies: the picks on it stay."""
        if self.names is None:
            try:
                plain = self._build({}, 0.0, 1.0, App.Placement())
            except RuntimeError:        # (an instance with nothing changed does not need it)
                plain = None
            if plain is None or plain.isNull():
                return made
            tool = self.again(self.feature, App.Placement()) if self.again else None
            self.names = copynames.SeedNames(plain, tool or self._tool())
        return self.names.put(made)

    def _tool(self):
        tool = self.feature.AddSubShape.copy()
        tool.Placement = self.feature.Placement.multiply(tool.Placement)
        return tool

    def _check(self):
        """Made again with nothing changed it is the seed: else a copy would be something else."""
        feature = self.feature
        made = self._build({}, 0.0, 1.0, App.Placement())
        if made is None or made.isNull():
            raise RuntimeError("it cannot be made again with other dimensions")
        tool, kind = self._tool(), str(getattr(feature, "Type", ""))
        before = getattr(feature, "BaseFeature", None)
        if feature.TypeId == "PartDesign::Pocket" and kind not in ("Length", "TwoLengths") and before is not None:
            made, tool = made.common(before.Shape), tool.common(before.Shape)     # through: how far it runs on is free
        size = max(abs(tool.Volume), 1e-9)
        if abs(made.Volume - tool.Volume) > 1e-5 * size or _apart(made, tool) > 1e-4 * max(1.0, size ** (1.0 / 3.0)):
            raise RuntimeError("it cannot be made again with other dimensions")


def _apart(a, b):
    def middle(shape):
        total, volume = V(), 0.0
        for solid in shape.Solids:
            total, volume = total + V(solid.CenterOfMass) * solid.Volume, volume + solid.Volume
        return total * (1.0 / volume) if volume else total
    return (middle(a) - middle(b)).Length
