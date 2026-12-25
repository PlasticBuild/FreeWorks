# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Variable Pattern, which FreeCAD does not have.

SolidWorks: pick the seed features, pick the dimensions to vary (sketch dimensions and the
feature's depth), and fill a table with one row per instance. Each instance is the seed rebuilt
with that row's values, so instances can differ in size and place, not only in place.

Here the pattern is a PartDesign feature of its own. For each row it copies each seed's sketch
into a hidden scratch document, sets the row's values on the copied dimensions, lets the
Sketcher solve it, and extrudes the result the way the seed's Extrude does (Boss adds, Cut
removes). Revolves, holes and Extrudes with a draft are made by varydims.Seed, as Instances to Vary makes them. The
seed sketch and the seed feature are never touched. A blank cell keeps the seed's value.

The table is kept as text in the Table property: the first line names the columns
("<feature or sketch name>:<dimension>", an unnamed sketch dimension is "c" and its place in the
sketch), each further line is one instance. Behind the columns the first line has a mark for each,
"@<column>=[what the sketch dimension is on, its place, the newest geometry, its name, what it measures]" or
"@<column>=[]" for a depth: the pattern finds the dimension by it when others are added or deleted before it. A table
written without marks (a macro, an older file) gets them when the file is opened or at its first
rebuild. TableObjects has the columns' sketches and features as links, for a copied part.
"""
import contextlib
import json
import math
from urllib.parse import quote, unquote

import FreeCAD as App
import FreeCADGui as Gui
import Part
from PySide import QtCore, QtGui, QtWidgets

from . import naming
from . import simplefeature as sf
from .simplefeature import Field
from . import copynames, geomkeep, ownframe, pmlength, scratchdoc, unitbox, varydims, varydress, varyswept
from .fwsketch import modifybox

V = App.Vector
COMMAND = "SWStyle_VariablePattern"
DIMENSIONS = ("Distance", "DistanceX", "DistanceY", "Radius", "Diameter", "Angle")
EXTRUDES = ("PartDesign::Pad", "PartDesign::Pocket")
SEEDS = EXTRUDES + varydims.TURNED + (varydims.HOLE,)


def _makes(feature):
    """A feature that is made again with other dimensions: an Extrude, Revolve, hole, Sweep or Loft."""
    return feature.TypeId in SEEDS or varyswept.takes(feature)


def takes(feature):
    """... or a fillet, chamfer, draft or dome on one."""
    return _makes(feature) or varydress.size(feature) is not None
SCRATCH = "FreeWorksVariablePattern"
_working = None


# --------------------------------------------------------------------------- the table
def parse(text):
    """(columns, rows); a row is a list of floats or None (blank, '-' or '*' = the seed's value)."""
    lines = [line for line in (text or "").splitlines() if line.strip()]
    if not lines:
        return [], []
    heads = lines[0].split()
    own = [i for i, head in enumerate(heads) if not head.startswith("@")]
    rows = []
    for line in lines[1:]:
        cells = line.replace(",", " ").split()
        row = []
        for i in own:
            cell = cells[i] if i < len(cells) else ""
            try:
                row.append(float(cell))
            except ValueError:
                row.append(None)
        rows.append(row)
    return [heads[i] for i in own], rows


def marks(text):
    """{column: [varydims key, place, newest geometry, name, what it measures], or [] for a depth} of a table's text."""
    out = {}
    for head in (text or "").split("\n", 1)[0].split():
        column, equals, mark = head[1:].partition("=")
        if head.startswith("@") and equals:
            try:
                mark = json.loads(mark)
                if not mark or len(mark) in (4, 5) and len(mark[0]) == 7:
                    out[column] = mark and (mark + [None])[:5]
            except (ValueError, TypeError) as _fw_err:
                App.Console.PrintLog("FreeCAD: variable pattern mark: %r\n" % (_fw_err,))
    return out


def write(columns, rows, marked=None):
    def cell(value):
        return "*" if value is None else ("%.10g" % value)
    heads = columns + ["@%s=%s" % (c, json.dumps(marked[c], separators=(",", ":")))
                       for c in columns if c in (marked or {})]
    return "\n".join([" ".join(heads)] + [" ".join(cell(v) for v in row) for row in rows])


# --------------------------------------------------------------------------- dimensions
def _sketch(feature):
    profile = getattr(feature, "Profile", None)
    sketch = profile[0] if isinstance(profile, (list, tuple)) and profile else profile
    return sketch if sketch is not None and sketch.TypeId == "Sketcher::SketchObject" else None


def _constraint_key(sketch, index):
    c = sketch.Constraints[index]
    return _written(c.Name) if c.Name else "c%d" % (index + 1)


def _written(name):
    """A dimension's name as the table has it: a name can have a space, and one like "c2" is no place in the sketch."""
    out = quote(name, safe="")
    return "%63" + out[1:] if out.startswith("c") and out[1:].isdigit() else out


def _constraint_index(sketch, key):
    constraints = sketch.Constraints
    for i, c in enumerate(constraints):
        if c.Name and key == _written(c.Name):
            return i
    index = int(key[1:]) - 1 if key.startswith("c") and key[1:].isdigit() else -1
    index = index if 0 <= index < len(constraints) else None
    if index is None or constraints[index].Name:
        for i, c in enumerate(constraints):
            if c.Name and key == c.Name:        # (written by hand, or by an earlier version)
                return i
    return index


def _name(sketch, index):
    """What the user knows the dimension by, D1 for a sketch's first (without "@Sketch1")."""
    end = "@%s" % sketch.Label
    name = varydims._label(sketch, "Constraints[%d]" % index, "D%d%s" % (index + 1, end))
    return name[:-len(end)] if name.endswith(end) else name


def _side(feature):
    side = getattr(feature, "SideType", None)
    if side is None:          # FreeCAD before 1.1
        side = "Symmetric" if getattr(feature, "Midplane", False) else (
            "Two sides" if getattr(feature, "Type", "") == "TwoLengths" else "One side")
    return side


PARAMS = (("Length", "Depth"), ("Length2", "Depth2"), ("Angle", "Angle"), ("Diameter", "Diameter"),
          ("Depth", "Depth"), ("HoleCutDiameter", "Head diameter"), ("HoleCutDepth", "Head depth"), ("Radius", "Radius"),
          ("Size", "Distance"), ("Distance", "Distance"), ("Thickness", "Thickness"), ("Thickness2", "Direction 2 thickness"))


def _feature_params(feature):
    """[(property, its label)] of the seed's own dimensions that can vary."""
    if feature.TypeId not in EXTRUDES:
        own = [param for param, _unit in varydims._own(feature)]
        return [row for row in PARAMS if row[0] in own]
    out = []
    if getattr(feature, "Type", "") == "Length":
        out.append(PARAMS[0])
    if _side(feature) == "Two sides" and getattr(feature, "Type2", "Length") == "Length":
        out.append(PARAMS[1])
    from . import bossthrough
    return [row for row in out if not bossthrough.owns(feature, row[0])]


def dimensions(features):
    """[(key, label, seed value, unit)] for the seeds' sketch dimensions and depths, in tree order."""
    out, seen = [], set()
    for feature in features:
        if not takes(feature):
            continue
        for sketch in varydims.sketches(feature):
            if sketch.Name in seen:
                continue        # the path of two sweeps
            seen.add(sketch.Name)
            for i, c in enumerate(sketch.Constraints):
                if feature.TypeId == varydims.HOLE and c.Type in ("Radius", "Diameter"):
                    continue        # a hole takes the centers of its sketch, not the size of the circles
                if c.Type in DIMENSIONS and c.Driving:
                    if c.Type == "Angle":
                        value, unit = math.degrees(c.Value), "deg"
                    else:
                        value, unit = c.Value, "mm"
                    out.append(("%s:%s" % (sketch.Name, _constraint_key(sketch, i)),
                                "%s@%s" % (_name(sketch, i), sketch.Label), value, unit))
        for param, label in _feature_params(feature):
            out.append(("%s:%s" % (feature.Name, param), "%s@%s" % (label, feature.Label),
                        float(getattr(feature, param)), "deg" if param == "Angle" else "mm"))
    return out


class Table:
    """A pattern's table with every column on the dimension it was made for, as the seeds are now.

    columns, rows: under the names the dimensions have now; a radius shown as a diameter since then has its values
    doubled. Per column: marks, owners (its sketch or feature) and lost (why it has no dimension now)."""

    def __init__(self, obj):
        seeds = _varying(obj)
        self.known = {o.Name: o for f in seeds for o in varydims.sketches(f) + [f]}
        columns, self.rows = parse(obj.Table)
        known = marks(obj.Table)
        links = list(getattr(obj, "TableObjects", None) or [])
        links = links if len(links) == len(columns) else [None] * len(columns)
        found = []
        for k, column in enumerate(columns):
            # a copied or pasted part has other object names: FreeCAD changes the links, not the text
            link = links[k] if column in known else None
            name = link.Name if link is not None else column.partition(":")[0]
            found.append(self._find(k, name, column, known.get(column)))
        # a lost column can have the name that another dimension has now
        taken = {column for column, _owner, _mark, why in found if not why}
        self.columns, self.owners, self.marks, self.lost = [], {}, {}, {}
        for column, owner, mark, why in found:
            while why and column in taken:
                column += "?"
            taken.add(column)
            self.columns.append(column)
            self.owners[column] = owner
            if mark is not None:
                self.marks[column] = mark
            if why:
                self.lost[column] = why

    def _find(self, k, name, column, mark):
        """(column, its sketch or feature, mark, why it has no dimension) of column k."""
        owner, key = self.known.get(name), column.partition(":")[2]
        if owner is None:
            return column, None, mark, "not in the features to pattern"
        if owner.TypeId != "Sketcher::SketchObject":
            known = key in [param for param, _label in _feature_params(owner)]
            return "%s:%s" % (name, key), owner, [], "" if known else "not used by the feature"
        factor, plain = 1.0, key.rstrip("?")
        if mark:
            index, factor = varydims.find(owner, *mark[:3], name=_own_name(plain), where=mark[4])
        else:
            index = _constraint_index(owner, plain)
        if index is None:           # (without its place: what is drawn there later is another dimension)
            return "%s:%s" % (name, key), owner, mark and [mark[0], None, None, mark[3], None], "gone"
        if not owner.Constraints[index].Driving or not getattr(owner.Constraints[index], "IsActive", True):
            return "%s:%s" % (name, key), owner, mark, "driven"
        if factor != 1.0:
            for row in self.rows:
                row[k] = None if row[k] is None else row[k] * factor
        return "%s:%s" % (name, _constraint_key(owner, index)), owner, _mark(owner, index), ""

    def missing(self):
        """The names of the dimensions that instances have values for and that are gone or driven now."""
        return [self.shown(c) for k, c in enumerate(self.columns)
                if self.lost.get(c) in ("gone", "driven") and any(row[k] is not None for row in self.rows)]

    def shown(self, column):
        name, _colon, key = column.partition(":")
        owner, mark = self.owners.get(column), self.marks.get(column)
        return "%s@%s" % (unquote(mark[3]) if mark else dict(PARAMS).get(key, key),
                          owner.Label if owner is not None else name)

    def angle(self, column):
        """True for a column of degrees, also when its dimension is gone."""
        mark = self.marks.get(column)
        return mark[0][0] == "Angle" if mark else column.endswith(":Angle")

    def text(self, columns, rows):
        """The text for these columns: its own, and dimensions of the seeds that are new in it."""
        marked = dict(self.marks)
        for column in columns:
            if column not in self.owners:
                name, _colon, key = column.partition(":")
                owner = self.owners[column] = self.known.get(name)
                sketch = owner is not None and owner.TypeId == "Sketcher::SketchObject"
                marked[column] = _mark(owner, _constraint_index(owner, key)) if sketch else []
        return write(columns, rows, marked) if columns else ""


def _followers(features, key):
    """The names of a seed's other dimensions that an equation makes from this one. The copies keep the seed's values of
    them: only what has a column changes."""
    name, _colon, own = key.partition(":")
    found = []
    for feature in features:
        for sketch in varydims.sketches(feature):
            if sketch.Name != name:
                continue
            index = _constraint_index(sketch, own)
            for obj in (sketch, feature):
                for path, text in getattr(obj, "ExpressionEngine", None) or []:
                    if index is not None and varydims.reads(text, sketch, index):
                        found.append(varydims._label(obj, path.lstrip("."), path.lstrip(".")))
    return list(dict.fromkeys(found))


def _own_name(key):
    """The name in a column's key, "" for a dimension without one ("c4")."""
    return "" if key.startswith("c") and key[1:].isdigit() else unquote(key)


def _mark(sketch, index):
    ids = varydims._ids(sketch)
    c = sketch.Constraints[index]
    return [varydims._key(c, ids), index, varydims.newest(ids), quote(_name(sketch, index)), varydims.measures(sketch, c)]


def _link(obj, owners):
    """Keep the columns' sketches and features as links."""
    owners = [] if None in owners else owners
    if "TableObjects" not in obj.PropertiesList:
        if not owners:
            return
        obj.addProperty("App::PropertyLinkListHidden", "TableObjects", "Variable Pattern",
                        "The sketch or feature of each column")
        obj.setEditorMode("TableObjects", 2)
    if list(obj.TableObjects) != owners:
        obj.TableObjects = owners


def settle(obj):
    """The Table of a pattern, written back when its dimensions have other places or names now, or no marks yet."""
    table = Table(obj)
    text = table.text(table.columns, table.rows)
    if text != obj.Table:
        obj.Table = text
        _link(obj, [table.owners[c] for c in table.columns])
    return table


def seed_values(features, columns):
    known = dict((key, value) for key, _, value, _ in dimensions(features))
    return [known.get(key) for key in columns]


# --------------------------------------------------------------------------- rebuilding a seed
def _scratch():
    global _working
    active = App.ActiveDocument
    if not scratchdoc.contains_only(_working):
        _working = scratchdoc.new(SCRATCH)
        scratchdoc.restore_active(active, _working)
    else:
        scratchdoc.match_units(_working, active, preview=True)
    if not scratchdoc.contains_only(_working):
        raise RuntimeError("The pattern preview document changed.")
    return _working


def close_scratch():
    global _working
    doc, _working = _working, None
    scratchdoc.close_temporary(doc)


def _copy_sketch(sketch):
    """The sketch's geometry and constraints in a scratch sketch with no links: external
    geometry becomes blocked construction geometry where it is now."""
    doc = _scratch()
    copy = doc.addObject("Sketcher::SketchObject", "Copy")
    if not scratchdoc.contains_only(doc, copy):
        raise RuntimeError("The pattern preview sketch changed.")
    try:
        return _fill_copy(sketch, copy)
    except Exception:
        _release_copy(doc, copy)
        raise


def _release_copy(doc, copy):
    if (doc is _working and scratchdoc.may_discard(doc, copy)
            and doc.getObject(copy.Name) is copy):
        doc.removeObject(copy.Name)


def _fill_copy(sketch, copy):
    geometry = list(geomkeep.read(sketch))
    count = len(geometry)
    external = list(getattr(sketch, "ExternalGeo", []))[2:]     # 0, 1 are the H and V axes
    mapped = {}
    for k, geo in enumerate(external):
        mapped[-(k + 3)] = count + k
        geometry.append(geo)
    copy.Geometry = geometry
    for index in range(count, len(geometry)):
        copy.setConstruction(index, True)
    constraints = []
    for c in sketch.Constraints:
        for attr in ("First", "Second", "Third"):
            if getattr(c, attr) in mapped:
                setattr(c, attr, mapped[getattr(c, attr)])
        constraints.append(c)
    copy.Constraints = constraints
    import Sketcher
    for index in range(count, len(geometry)):
        copy.addConstraint(Sketcher.Constraint("Block", index))
    return copy


def _moved(sketch, index, quantity):
    """True when the new value of a position moves an outline as it is, and it did. Set on its own, points of it that are
    free would stay behind, and an outline with one (a line that was split) folds over."""
    c = sketch.Constraints[index]
    alone = c.Second == -2000 and c.FirstPos != 0       # one point, from the origin
    if c.Type not in ("DistanceX", "DistanceY") or not alone and (c.First < 0) == (c.Second < 0):
        return False
    step = quantity.Value - c.Value
    if c.First >= 0 and not alone:
        step = -step                        # from the point to the origin
    way, value = V(step, 0, 0) if c.Type == "DistanceX" else V(0, step, 0), c.Value
    was, shifted = geomkeep.read(sketch), geomkeep.read(sketch)
    along = {max(c.First, c.Second)}        # what hangs together with it
    links = [{g for g in (k.First, k.Second, k.Third) if g >= 0} for k in sketch.Constraints]
    while any(link & along and not link <= along for link in links):
        along.update(*[link for link in links if link & along])
    for g in along:
        shifted[g].translate(way)
    try:
        sketch.Geometry = shifted
        sketch.setDatum(index, quantity)
        if sketch.solve() == 0 and all((p - q).Length < 1e-6 for p, q in zip(_ends(shifted), _ends(sketch.Geometry))):
            return True
    except Exception as err:
        App.Console.PrintLog("FreeCAD: variable pattern position: %r\n" % (err,))
    _back(sketch, index, value, was)        # something else holds a part of it
    return False


def _back(sketch, index, value, geometry):
    """Dimension index has value (mm or radians) again, and every line its place."""
    sketch.Geometry = geometry
    if sketch.Constraints[index].Value != value:
        sketch.setDatum(index, _quantity(sketch.Constraints[index], value))
    sketch.Geometry = geometry
    sketch.solve()


def _quantity(constraint, value):
    """value as its Value has it (mm or radians)."""
    if constraint.Type == "Angle":
        return App.Units.Quantity("%r deg" % math.degrees(value))
    return App.Units.Quantity(value, App.Units.Length)


def _typed(sketch, index, quantity):
    """Dimension index gets a new value as in the sketch. Where a corner turns over with it, or FreeCAD finds no way, the value
    goes there in small steps."""
    was, value, corners = geomkeep.read(sketch), sketch.Constraints[index].Value, varydims.corners(sketch.Geometry, sketch.Constraints)
    try:
        modifybox.set_datum(sketch, index, quantity)
        if sketch.solve() == 0 and varydims.corners(sketch.Geometry, sketch.Constraints) == corners:
            return
    except ValueError as err:
        App.Console.PrintLog("FreeCAD: variable pattern value: %r\n" % (err,))
    _back(sketch, index, value, was)
    c = sketch.Constraints[index]
    new = math.radians(quantity.Value) if c.Type == "Angle" else quantity.Value
    small = min([g.length() for g in was if isinstance(g, Part.LineSegment)] or [10.0])
    steps = 24 if c.Type == "Angle" else int(min(max(24.0, abs(new - value) / (0.2 * small + 1e-9)), 400.0))
    for k in range(1, steps + 1):
        sketch.setDatum(index, _quantity(c, value + (new - value) * k / steps))
    if "gone" in varydims.corners(sketch.Geometry, sketch.Constraints) and "gone" not in corners:
        raise RuntimeError("%s cannot be solved with these values" % sketch.Label)


def _ends(geometry):
    return [p for g in geometry for p in (getattr(g, "StartPoint", None), getattr(g, "EndPoint", None), getattr(g, "Center", None),
                                          V(g.X, g.Y, 0) if isinstance(g, Part.Point) else None) if p is not None]


@contextlib.contextmanager
def _with_values(sketch, values):
    """A copy of the sketch beside the part, with the dimensions in values ({key: number}) set."""
    copy = _copy_sketch(sketch)
    owner = _working
    if not scratchdoc.contains_only(owner, copy):
        raise RuntimeError("The pattern preview sketch changed.")
    try:
        for key, value in values.items():
            index = _constraint_index(sketch, key)
            if index is None:
                raise RuntimeError("%s has no dimension %s" % (sketch.Label, key))
            c = sketch.Constraints[index]
            quantity = App.Units.Quantity("%r %s" % (value, "deg" if c.Type == "Angle" else "mm"))
            if not _moved(copy, index, quantity):
                _typed(copy, index, quantity)
        if copy.solve() != 0:
            raise RuntimeError("%s cannot be solved with these values" % sketch.Label)
        yield copy
    finally:
        _release_copy(owner, copy)


def _profile(sketch, values):
    """The sketch's wires (in its extrude's coordinates) with the dimensions in values ({key: number}) set."""
    if not values:
        return [w.copy() for w in sketch.Shape.Wires]
    with _with_values(sketch, values) as copy:
        copy.recompute()
        wires = [w.copy() for w in copy.Shape.Wires]
    for wire in wires:          # (FreeCAD reads a sketch beside the body as if it stood in it, see ownframe)
        wire.Placement = sketch.Placement.multiply(wire.Placement)
    return wires


def _extent(feature, base):
    box = base.BoundBox if base is not None and not base.isNull() else None
    return 2.0 * box.DiagonalLength + 10.0 if box is not None else 1000.0


def rebuild(feature, sketch_values, params, base):
    """The seed Extrude's tool solid made with other values; (solid, subtractive)."""
    sketch = _sketch(feature)
    if sketch is None:
        raise RuntimeError("%s has no sketch" % feature.Label)
    wires = _profile(sketch, sketch_values)
    if not wires:
        raise RuntimeError("%s has no closed profile" % sketch.Label)
    face = Part.makeFace(wires, "Part::FaceMakerBullseye")
    normal = sketch.Placement.Rotation.multVec(V(0, 0, 1))
    subtractive = feature.TypeId == "PartDesign::Pocket"
    direction, slant = -normal if subtractive else V(normal), 1.0
    if getattr(feature, "UseCustomVector", False) or getattr(feature, "ReferenceAxis", None):
        direction = V(feature.Direction).normalize()        # (FreeCAD has the picked line's direction in it too)
        if getattr(feature, "AlongSketchNormal", False):
            slant = abs(direction.dot(normal))              # the depth is measured along the sketch's normal
            if slant < 1e-7:
                raise RuntimeError("%s is extruded along its sketch plane" % feature.Label)
    if getattr(feature, "Reversed", False):
        direction = -direction
    start = getattr(feature, "StartType", "Profile plane")
    if start not in ("Profile plane", "Offset"):
        raise RuntimeError("Variable Pattern cannot start an extrude at a face yet (%s)" % feature.Label)
    if abs(getattr(feature, "TaperAngle", App.Units.Quantity(0)).Value) > 1e-9 or \
            abs(getattr(feature, "TaperAngle2", App.Units.Quantity(0)).Value) > 1e-9:
        raise RuntimeError("Variable Pattern cannot vary a tapered extrude yet (%s)" % feature.Label)
    side = _side(feature)

    def depth(kind, param):
        if kind == "ThroughAll":
            return _extent(feature, base)
        if kind == "Length":
            return params.get(param, getattr(feature, param).Value) / slant
        raise RuntimeError("Variable Pattern needs Blind or Through All ends (%s is %s)" % (feature.Label, kind))
    first = depth(feature.Type, "Length")
    if side == "Symmetric":
        back, length = first / 2.0, first
    elif side == "Two sides":
        second = depth(getattr(feature, "Type2", "Length"), "Length2")
        back, length = second, first + second
    else:
        back, length = 0.0, first
    if length <= 0:
        raise RuntimeError("A depth must be more than 0")
    if start == "Offset":
        back -= feature.StartOffset.Value
    if back:
        face.translate(direction * -back)
    solid = face.extrude(direction * length)
    move = ownframe.placement(feature).multiply(feature.Placement.inverse())
    if not move.isIdentity(1e-9):               # a seed in another body
        solid.Placement = move.multiply(solid.Placement)
    return solid, subtractive


def _seeds(obj):
    return [f for f in (obj.Features or []) if _makes(f)]


def _varying(obj):
    """The features to pattern that have dimensions: the seeds, and the fillets and chamfers on them."""
    return [f for f in (obj.Features or []) if takes(f)]


def _plain(feature):
    """An Extrude that rebuild() makes: Blind or Through All, without a draft."""
    if feature.TypeId not in EXTRUDES or any(abs(float(getattr(feature, name, 0.0))) > 1e-9
                                             for name in ("TaperAngle", "TaperAngle2")):
        return False
    ends = [str(feature.Type)] + ([str(getattr(feature, "Type2", "Length"))] if _side(feature) == "Two sides" else [])
    return all(end in ("Length", "ThroughAll") for end in ends)


class _Again:
    """A seed that is not _plain, made again with the values of a row."""

    def __init__(self, feature):
        from . import patterns
        if feature.TypeId == varydims.HOLE and patterns.with_own_ends([feature]) != [feature]:
            raise RuntimeError("Variable Pattern cannot vary %s: its Hole Options give each position its own end. Take "
                               "it out of Features to Pattern" % feature.Label)
        self.feature, self.subtractive = feature, patterns._subtractive(feature)
        self.seed, self.values = varydims.Seed(feature, patterns.extruded, solve=self._geometry), {}

    def _geometry(self, sketch):
        """sketch: the one of a Sweep's or Loft's that changes (an Extrude, Revolve or hole has one only)."""
        sketch = sketch if varyswept.takes(self.feature) else _sketch(self.feature)
        with _with_values(sketch, self.values[sketch.Name]) as copy:
            return [g.copy() for g in list(copy.Geometry)[:sketch.GeometryCount]]

    def as_it_is(self):
        """The seed made again with nothing changed."""
        try:
            return self.seed.named(self.seed.make({}, 0.0, 1.0, App.Placement()))
        except RuntimeError as error:
            raise RuntimeError("%s: %s" % (self.feature.Label, error))

    def solid(self, values, params):
        """The seed with these values: a sketch dimension's by its sketch's name and its key, its own by the property."""
        change = {}
        for sketch in varydims.sketches(self.feature):
            for key, value in values.get(sketch.Name, {}).items():
                index = _constraint_index(sketch, key)
                if index is None:
                    raise RuntimeError("%s has no dimension %s" % (sketch.Label, key))
                c = sketch.Constraints[index]
                change[varydims.place(self.feature, sketch), index] = \
                    value - (math.degrees(c.Value) if c.Type == "Angle" else c.Value)
        for param, value in params.items():
            if value <= 0:
                raise RuntimeError("%s must be more than 0" % dict(PARAMS)[param])
            change[param] = value - float(getattr(self.feature, param))
        self.values = values
        return self.seed.named(self.seed.make({k: v for k, v in change.items() if abs(v) > 1e-12}, 0.0, 1.0,
                                              App.Placement()))


_computing = False


def compute(obj, base):
    global _computing
    if _computing:
        raise RuntimeError("A variable pattern preview is already being built.")
    _computing = True
    try:
        return _compute(obj, base)
    finally:
        _computing = False


def _compute(obj, base):
    seeds = _seeds(obj)
    if not seeds or not parse(obj.Table)[1]:
        return None, None
    table = settle(obj)
    columns, rows, missing = table.columns, table.rows, table.missing()
    if missing:
        raise RuntimeError("The pattern varies %s, which %s gone or driven now. Edit the pattern and take the tick "
                           "off, or undo the change in the sketch." % (", ".join(missing), "is" if len(missing) == 1
                                                                       else "are"))
    bad = [f.Label for f in (obj.Features or []) if not takes(f)]
    if bad:
        raise RuntimeError("Variable Pattern varies Extrudes, Revolves, Sweeps, Lofts and holes made from a sketch, with "
                           "the fillets, chamfers, drafts and domes on them (%s is not)"
                           % ", ".join(bad))
    from . import patterns
    adds, cuts = [], []
    dresses = [f for f in obj.Features if varydress.size(f)]
    again = {f.Name: _Again(f) for f in seeds if dresses or not _plain(f)}
    numbers = copynames.numbers(obj, rows) or range(len(rows))
    try:
        dressing = varydress.Dressing(seeds, dresses, {name: a.as_it_is() for name, a in again.items()}) if dresses else None
        for place, (number, row) in enumerate(zip(numbers, rows)):
            made, plain = {}, []
            for feature in seeds:
                sketches = {sketch.Name for sketch in varydims.sketches(feature)}
                values, params = {}, {}
                for key, value in zip(columns, row):
                    if value is None or ":" not in key:
                        continue
                    owner, name = key.split(":", 1)
                    if owner in sketches:
                        values.setdefault(owner, {})[name] = value
                    elif owner == feature.Name:
                        params[name] = value
                if not values and not params:
                    continue          # a row that changes nothing of this seed would sit on it
                try:
                    if feature.Name in again:
                        subtractive = again[feature.Name].subtractive
                        solid = again[feature.Name].solid(values, params)
                    else:
                        solid, subtractive = rebuild(feature, next(iter(values.values()), {}), params, base)
                except RuntimeError as error:
                    raise RuntimeError("Instance %d of %s: %s" % (place + 2, feature.Label, error))
                if dressing is not None:
                    made[feature.Name] = solid, subtractive
                    continue
                plain.append(patterns._tool(copynames.named(solid, obj, number), subtractive, feature))
            for solid, subtractive in patterns._in_order(plain) if patterns._copies_full(obj) else plain:
                (cuts if subtractive else adds).append(solid)
            if not made:
                continue
            change = {d.Name: value - known for d in dresses for param, _unit in varydims._own(d)
                      for known in [float(getattr(d, param))] for key, value in zip(columns, row)
                      if value is not None and key == "%s:%s" % (d.Name, param)}
            try:
                pieces = dressing.pieces(base, made, change)
            except RuntimeError as error:
                raise RuntimeError("Instance %d: %s" % (place + 2, error))
            for solid, subtractive in pieces:
                (cuts if subtractive else adds).append(copynames.named(solid, obj, number))
    finally:
        close_scratch()
    return patterns._combine(base, adds, cuts)


SPEC = sf.Spec(
    COMMAND, "Variable Pattern", "VarPattern",
    "Patterns features with instances that differ in their dimensions, from a table.",
    "FEATURES_VARIABLE_PATTERN", "PartDesign_LinearPattern",
    [Field("Features", "pick", "Features to Pattern", tip="Pick the Extrudes, Revolves, Sweeps, Lofts and holes to pattern, and the "
           "fillets, chamfers, drafts and domes on them",
           what="Feature", many=True),
     Field("Table", "text", "Pattern table", "", shown=lambda obj: False),
     Field("RowNumbers", "info", "", "", shown=lambda obj: False),
     *copynames.fields()],
    copynames.settling(compute))
SPEC.fields[0].fits = takes         # (a click on the Origin or a plane put it in the box, and the pattern failed)
SPEC.restored = settle          # before the seed's sketch can change (called by simplefeature when a file is opened)


# --------------------------------------------------------------------------- PropertyManager
_open = {"panel": None}


class _DimClicks(QtCore.QObject):
    """pkg466: a click on a shown seed dimension picks it for the table (not the face behind it)."""

    def __init__(self, panel):
        QtCore.QObject.__init__(self)
        self.panel = panel

    def eventFilter(self, widget, event):
        if event.type() not in (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseButtonRelease) or \
                event.button() != QtCore.Qt.LeftButton:
            return False
        try:
            from . import featuredimshow
            view = Gui.ActiveDocument.ActiveView
            x, y, ratio = featuredimshow._coin_pos(widget, event)
            dims = [d for s in getattr(self.panel, "_shown", []) for d in s.dims]
            d = featuredimshow.dim_at(view, x, y, ratio, dims)
        except Exception as _fw_err:
            App.Console.PrintLog("FreeCAD: variable pattern click: %r\n" % (_fw_err,))
            return False
        if d is None:
            return False
        if event.type() == QtCore.QEvent.MouseButtonPress:
            QtCore.QTimer.singleShot(0, lambda: _open["panel"] is self.panel and self.panel.dim_clicked(d))
        return True


def current():
    """The Variable Pattern PropertyManager that is open, or None."""
    return _open["panel"]


class Panel(sf.Panel):
    """The generic page (Features to Pattern) plus SolidWorks' Pattern Table box."""

    def __init__(self, obj):
        _open["panel"] = self
        sf.Panel.__init__(self, obj)
        # the Table text is kept behind the grid: hide its own row
        table = self.widgets["Table"]
        table.setVisible(False)
        for label in table.parentWidget().findChildren(QtWidgets.QLabel):
            if label.text() == "Pattern table":
                label.setVisible(False)
        self.table_box = QtWidgets.QWidget()
        self.table_box.setWindowTitle("Pattern Table")
        layout = QtWidgets.QVBoxLayout(self.table_box)
        layout.addWidget(QtWidgets.QLabel("Dimensions to vary"))
        self.dims = QtWidgets.QListWidget()
        self.dims.setObjectName("SWStyle_VariableDimensions")
        self.dims.setMaximumHeight(110)
        self.dims.itemChanged.connect(self._dims_changed)
        layout.addWidget(self.dims)
        self.grid = QtWidgets.QTableWidget()
        self.grid.setObjectName("SWStyle_VariableTable")
        self.grid.setMinimumHeight(140)
        self.grid.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents)
        self.grid.itemChanged.connect(self._cell_changed)
        layout.addWidget(self.grid)
        row = QtWidgets.QHBoxLayout()
        self.add_button = QtWidgets.QPushButton("Add Instance")
        self.add_button.setToolTip("Adds an instance; its values step on from the last two rows")
        self.add_button.clicked.connect(self.add_instance)
        self.delete_button = QtWidgets.QPushButton("Delete Instance")
        self.delete_button.clicked.connect(self.delete_instance)
        row.addWidget(self.add_button)
        row.addWidget(self.delete_button)
        layout.addLayout(row)
        self.note = QtWidgets.QLabel("")
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        forms = self.form if isinstance(self.form, list) else [self.form]
        self.form = forms + [self.table_box]
        self._fill()

    # what is in the table
    def _state(self):
        self.table = Table(self.obj)
        return list(self.table.columns), [list(row) for row in self.table.rows]

    def _store(self, columns, rows):
        text = self.table.text(columns, rows)
        if text == self.obj.Table:
            self._fill()
            return
        _link(self.obj, [self.table.owners[c] for c in columns])
        widget = self.widgets["Table"]
        widget.blockSignals(True)
        widget.setPlainText(text)
        widget.blockSignals(False)
        self._changed()
        self._fill()

    def _show(self):
        sf.Panel._show(self)
        if hasattr(self, "grid"):
            self._fill()

    def _fill(self):
        features = _varying(self.obj)
        available = dimensions(features)
        columns, rows = self._state()
        self.busy_table = True
        self.dims.blockSignals(True)
        self.dims.clear()
        for key, label, value, unit in available:
            item = QtWidgets.QListWidgetItem("%s  (%.6g %s)" % (label, value, unit))
            item.setData(QtCore.Qt.UserRole, key)
            item.setFlags(item.flags() | QtCore.Qt.ItemIsUserCheckable)
            item.setCheckState(QtCore.Qt.Checked if key in columns else QtCore.Qt.Unchecked)
            self.dims.addItem(item)
        labels = dict((key, label) for key, label, _, _ in available)
        # the cells are in the document's length unit, the table's text in millimeters
        sym, size = pmlength.unit(self.obj.Document)
        angles = {key for key, _, _, unit in available if unit == "deg"} | {c for c in columns if self.table.angle(c)}
        self.units = [("deg", 1.0) if c in angles else (sym, size) for c in columns]
        for column in columns:
            if column in self.table.lost:       # without a row here it could not be taken out
                labels[column] = self.table.shown(column)
                item = QtWidgets.QListWidgetItem("%s  (%s)" % (labels[column], self.table.lost[column]))
                item.setData(QtCore.Qt.UserRole, column)
                item.setFlags(item.flags() | QtCore.Qt.ItemIsUserCheckable)
                item.setCheckState(QtCore.Qt.Checked)
                item.setForeground(QtGui.QColor("#c00000"))
                item.setToolTip("Take the tick off to delete its column.")
                self.dims.addItem(item)
        self.dims.blockSignals(False)
        seed = seed_values(features, columns)
        self.grid.blockSignals(True)
        at = self.grid.currentRow(), self.grid.currentColumn()
        self.grid.clear()
        self.grid.setColumnCount(len(columns))
        self.grid.setRowCount(len(rows) + 1)
        self.grid.setHorizontalHeaderLabels([labels.get(k, k) for k in columns])
        self.grid.setVerticalHeaderLabels(["Seed"] + ["%d" % (i + 2) for i in range(len(rows))])
        for c, (_sym, size) in enumerate(self.units):
            item = QtWidgets.QTableWidgetItem("" if seed[c] is None else "%.6g" % (seed[c] / size))
            item.setFlags(item.flags() & ~QtCore.Qt.ItemIsEditable)
            item.setForeground(self.grid.palette().brush(QtGui.QPalette.Disabled, QtGui.QPalette.Text))
            self.grid.setItem(0, c, item)
            for r, row in enumerate(rows):
                value = seed[c] if row[c] is None else row[c]
                self.grid.setItem(r + 1, c, QtWidgets.QTableWidgetItem("" if value is None else "%.6g" % (value / size)))
        self.grid.setCurrentCell(*at)       # Tab goes on to the next cell
        self.grid.blockSignals(False)
        names = sorted(f.Name for f in features)
        if names != getattr(self, "_dims_for", None) or not getattr(self, "_shown", None):
            self._dims_for = names
            self._dims_on()
        # no grey buttons (NO DEAD CONTROLS): a click with nothing to act on says what to do first
        if not features:
            self.note.setText("Pick the seed features first.")
        elif not columns:
            self.note.setText("Click the dimensions to vary in the graphics area, then add instances.")
        elif self.table.missing():
            self.note.setText("Red dimensions are gone or driven now. Take their tick off, or undo the change in the "
                              "sketch.")
        else:
            self.note.setText("")
        self.busy_table = False

    def _dims_changed(self, item):
        key, name = item.data(QtCore.Qt.UserRole), item.text().split("  ")[0]
        columns, rows = self._state()
        if item.checkState() == QtCore.Qt.Checked and key not in columns:
            columns.append(key)
            rows = [row + [None] for row in rows]
        elif item.checkState() != QtCore.Qt.Checked and key in columns:
            i = columns.index(key)
            columns.pop(i)
            rows = [row[:i] + row[i + 1:] for row in rows]
        if not columns:
            rows = []
        self._store(columns, rows)
        follow = _followers(_varying(self.obj), key) if key in columns else []
        if follow:
            self._first("%s %s an equation with %s. The copies keep the seed's value of it: give it a column of its own."
                        % (", ".join(follow), "has" if len(follow) == 1 else "have", name))

    def _cell_changed(self, item):
        if getattr(self, "busy_table", False) or item.row() == 0:
            return
        columns, rows = self._state()
        r, c = item.row() - 1, item.column()
        if r >= len(rows) or c >= len(columns):
            return
        text, (sym, size) = item.text().strip().lstrip("="), self.units[c]
        value = None                # an empty cell: as the seed has it
        if text:
            value = unitbox.parse(text, "deg") if sym == "deg" else unitbox.parse_length(text, sym, size)
            if value is None:
                self._fill()
                self._first("\"%s\" is not %s." % (text, "an angle" if sym == "deg" else "a length"))
                return
        rows[r][c] = value
        self._store(columns, rows)

    def _first(self, text):
        self.note.setText(text)
        try:
            Gui.getMainWindow().statusBar().showMessage(text, 0)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: variable pattern note: %r\n" % (error,))

    def add_instance(self):
        columns, rows = self._state()
        if not columns:
            self._first("Pick the seed features first." if not _seeds(self.obj) else
                        "Tick the dimensions to vary first, then add instances.")
            return
        seed = seed_values(_varying(self.obj), columns)
        full = [seed] + [[s if v is None else v for v, s in zip(row, seed)] for row in rows]
        last = full[-1]
        before = full[-2] if len(full) > 1 else None
        new = []
        for i, value in enumerate(last):
            if value is None:
                new.append(None)
            elif before is not None and before[i] is not None:
                new.append(value + (value - before[i]))
            else:
                new.append(value)
        # the first instance starts as the seed's values, to be typed over (doubling the first column put an
        # X position of 802 mm at 1604 mm, far off the part)
        rows.append(new)
        self._store(columns, rows)

    def _close(self):
        _open["panel"] = None
        self._dims_off()
        sf.Panel._close(self)

    # pkg466: SolidWorks: the seed's dimensions show in the graphics area; click one to vary it
    def _dims_on(self):
        from . import featuredimshow
        self._dims_off()
        shown = []
        for feature in _varying(self.obj):
            known = featuredimshow.profile_sketches(feature)
            for source in [feature] + [k for k in varydims.sketches(feature) if k not in known]:    # (a sweep's guide curves)
                s = featuredimshow._Shown()
                try:
                    s.show(source)
                except Exception as _fw_err:
                    App.Console.PrintLog("FreeCAD: variable pattern dimensions: %r\n" % (_fw_err,))
                    continue
                shown.append(s)
        self._shown = shown
        if shown and getattr(self, "_dim_filter", None) is None:
            widget = featuredimshow._viewport()
            if widget is not None:
                self._dim_filter = _DimClicks(self)
                self._dim_widget = widget
                widget.installEventFilter(self._dim_filter)

    def _dims_off(self):
        for s in getattr(self, "_shown", []):
            try:
                s.hide()
            except Exception as _fw_err:
                App.Console.PrintLog("FreeCAD: variable pattern dimensions: %r\n" % (_fw_err,))
        self._shown = []
        f, w = getattr(self, "_dim_filter", None), getattr(self, "_dim_widget", None)
        if f is not None and w is not None:
            try:
                w.removeEventFilter(f)
            except RuntimeError as _fw_err:
                App.Console.PrintLog("FreeCAD: variable pattern dimensions: %r\n" % (_fw_err,))
        self._dim_filter = self._dim_widget = None

    def dim_clicked(self, d):
        """A shown dimension was clicked: it becomes a column of the table (a second click takes it out)."""
        key = None
        if d.prop is not None:
            key = "%s:%s" % (d.obj.Name, d.prop)
        elif d.index is not None:
            key = "%s:%s" % (d.obj.Name, _constraint_key(d.obj, d.index))
        for i in range(self.dims.count()):
            item = self.dims.item(i)
            if item.data(QtCore.Qt.UserRole) == key:
                item.setCheckState(QtCore.Qt.Unchecked if item.checkState() == QtCore.Qt.Checked else QtCore.Qt.Checked)
                return True
        self._first("That dimension cannot be varied. The list has those that can.")
        return True

    def delete_instance(self):
        columns, rows = self._state()
        if not rows:
            self._first("There is no instance to delete: add an instance first.")
            return
        r = self.grid.currentRow() - 1
        rows.pop(r if 0 <= r < len(rows) else len(rows) - 1)
        self._store(columns, rows)


class View(sf.View):
    def setEdit(self, vobj, mode=0):
        if mode != 0:
            return None
        Gui.Control.showDialog(Panel(vobj.Object))
        return True


def make(doc=None, features=None, edit=True, table=""):
    doc = doc or App.ActiveDocument
    body = sf.body_of(doc) if doc is not None else None
    if body is None or body.Tip is None:
        App.Console.PrintWarning("FreeCAD: Variable Pattern needs a body with a solid\n")
        return None
    from . import asmincontext
    doc = asmincontext.begin(doc)       # the part's own file while it is edited in an assembly
    doc.openTransaction(SPEC.title)
    obj = body.newObject(SPEC.type, SPEC.internal)
    sf.Feature(obj, SPEC)
    if App.GuiUp and Gui.ActiveDocument is not None:
        View(obj.ViewObject)
    obj.Label = naming.next_label(doc, SPEC.label)
    if features:
        obj.Features = list(features)
    if table:
        obj.Table = table
    doc.recompute()
    if edit and App.GuiUp:
        Gui.Selection.clearSelection()
        asmincontext.open_page(obj)
    else:
        doc.commitTransaction()
    return obj


def _picked_features():
    out = []
    for sel in Gui.Selection.getSelectionEx("", 0):
        doc = sel.Object.Document
        for sub in sel.SubElementNames or [""]:
            holder = sel.Object
            for part in sub.split(".")[:-1]:
                found = doc.getObject(part)
                if found is not None:
                    holder = found
            if holder.TypeId == "Sketcher::SketchObject":
                users = [o for o in holder.InList if _makes(o)]
                holder = users[0] if users else holder
            if takes(holder) and holder not in out:
                out.append(holder)
    return out


class Command(sf.Command):
    def Activated(self):
        make(features=_picked_features())


def register():
    try:
        if COMMAND not in Gui.listCommands():
            Gui.addCommand(COMMAND, Command(SPEC))
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Variable Pattern command not added (%s)\n" % error)
