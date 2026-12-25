"""After Undo, Redo or Cancel a sketch keeps to the side it was on.

FreeCAD remembers for a distance on which side of its line the point lies ("Orientation" of the constraint, seen from the
line's start to its end). An outside edge, or a line, can turn its direction round when the part changes; FreeCAD then turns
the remembered side too. Undo, Redo and Cancel bring the properties of a sketch back one after the other, in no fixed order:
the remembered side is worked out anew while the edge is still the later one, and is wrong once the edge is the old one
again. The next solve, which Undo does by itself, puts the circle or line on the other side of the edge, without a message.

Here the lines that the step brought back are noted. When the step is done they are put back if FreeCAD moved them, and each
remembered side is made the one that the drawing has.
"""
import io
import re
import zipfile

import FreeCAD as App

FAR = 1e-5          # mm: more than the solver's own rounding
_FW_SEEN = set()
_steps = {}         # document name -> {sketch name: [its lines as the step has them, the properties that came back]}
LEFT, RIGHT = 1, 2      # as FreeCAD keeps them in "Orientation"; its other bits say inside or outside
LINE = "Part::GeomLineSegment"
_WATCHED = "Geometry", "ExternalGeo", "Constraints"


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    if site not in _FW_SEEN:
        _FW_SEEN.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


def changed(sketch, prop):
    """A property of the sketch came back (called while the document is Transacting)."""
    if prop not in _WATCHED:
        return
    rows = _steps.setdefault(sketch.Document.Name, {})
    row = rows.get(sketch.Name)
    if row is None or prop == "Geometry":
        rows[sketch.Name] = row = [sketch.Geometry, row[1] if row else set()]
    row[1].add(prop)


def _moved(before, after):
    """Some line, arc or point is not where it was."""
    if len(before) != len(after):
        return False                    # not the same drawing: nothing to compare
    for a, b in zip(before, after):
        if a.TypeId != b.TypeId:
            return False
    for a, b in zip(before, after):
        for name in ("StartPoint", "EndPoint", "Center"):
            p, q = getattr(a, name, None), getattr(b, name, None)
            if p is not None and q is not None and (p - q).Length > FAR:
                return True
        for name in ("Radius", "MajorRadius", "MinorRadius", "X", "Y"):
            p, q = getattr(a, name, None), getattr(b, name, None)
            if p is not None and q is not None and abs(p - q) > FAR:
                return True
    return False


def _curve(sketch, lines, index):
    return lines[index] if index >= 0 else sketch.ExternalGeo[-index - 1]


def _spot(sketch, lines, index, pos):
    """The point of a relation: the end of a line, a center, a point. None for a curve as a whole without a center."""
    if index < 0:
        return sketch.getPoint(index, pos or 3)
    curve = lines[index]
    if pos in (1, 2) and hasattr(curve, "StartPoint"):
        # a sketch numbers the ends of an arc that runs clockwise the other way round
        clockwise = hasattr(curve, "Axis") and curve.Axis.z < 0
        return curve.StartPoint if (pos == 1) != clockwise else curve.EndPoint
    if hasattr(curve, "X"):
        return App.Vector(curve.X, curve.Y, 0)
    return getattr(curve, "Center", None)


def _side(sketch, lines, row):
    """LEFT or RIGHT: where the point or circle of this distance or tangency lies, seen along its line. None for another
    relation, 0 when the lines do not fit it."""
    if row.Type not in ("Distance", "Tangent") or row.Second == -2000:
        return None
    first, second = _curve(sketch, lines, row.First), _curve(sketch, lines, row.Second)
    if row.SecondPos == 0 and second.TypeId == LINE:
        line, other, spot = second, first, _spot(sketch, lines, row.First, row.FirstPos)
        size = 0.0 if row.FirstPos else getattr(other, "Radius", None)
    elif row.FirstPos == 0 and first.TypeId == LINE:
        line, other, spot = first, second, _spot(sketch, lines, row.Second, row.SecondPos)
        size = 0.0 if row.SecondPos else getattr(other, "Radius", None)
    else:
        return None
    if spot is None or size is None:
        return None
    along = line.EndPoint - line.StartPoint
    if along.Length < FAR:
        return 0
    away = along.normalize().cross(spot - line.StartPoint).z
    if row.Type == "Tangent":
        fits = abs(abs(away) - size) < FAR
    else:
        fits = not row.Driving or min(abs(abs(away) - size - row.Value), abs(abs(away) + size - row.Value),
                                      abs(size - abs(away) - row.Value)) < FAR
    return (LEFT if away > 0 else RIGHT) if fits and abs(away) > FAR else 0


def _put_right(sketch, lines):
    """The lines as the step has them, and each distance with the side it has in them. Not when the lines do not fit their
    sizes: they were not all part of the step."""
    rows, new = sketch.Constraints, []
    for row in rows:
        xml = zipfile.ZipFile(io.BytesIO(bytes(row.dumpContent()))).read("Persistence.xml").decode("utf-8")
        kept = re.search(r'\sOrientation="(\d+)"', xml)
        if kept is None or not int(kept.group(1)) & 3:
            continue                    # no side is remembered
        side = _side(sketch, lines, row)
        if side == 0:
            return
        was = int(kept.group(1))
        if side is not None and was & 3 != side:
            new.append((row, xml[:kept.start(1)] + str(was & ~3 | side) + xml[kept.end(1):]))
    if _moved(lines, sketch.Geometry):
        sketch.Geometry = lines
    if new:
        for row, xml in new:
            out = io.BytesIO()
            with zipfile.ZipFile(out, "w") as packed:
                packed.writestr("Persistence.xml", xml)
            row.restoreContent(bytearray(out.getvalue()))
        sketch.Constraints = rows       # each keeps its name and its equation


def done(doc):
    """The step is back as a whole: Undo, Redo or Cancel."""
    for name, (lines, props) in _steps.pop(doc.Name, {}).items():
        try:
            sketch = doc.getObject(name)
            if sketch is not None and props & {"Geometry", "ExternalGeo"}:
                _put_right(sketch, lines)
        except Exception as err:
            _fw_log("fwsketch/undoside.py:done", err)


def forget(doc):
    _steps.pop(doc.Name, None)


def keep_loose(doc):
    """A rebuild in an undo step is over, and a feature failed in it. It is put right a moment later, outside the step (a sketch
    whose face had to be found again), and Undo didn't bring back what that moved in a sketch that isn't fully defined.
    So such sketches go into the step as they are now."""
    if not doc.HasPendingTransaction or doc.Transacting or not any("Invalid" in o.State for o in doc.Objects):
        return
    for sketch in doc.findObjects("Sketcher::SketchObject"):
        if sketch.ExternalGeometry and not sketch.FullyConstrained:
            touched = "Touched" in sketch.State
            sketch.restorePropertyContent("Geometry", bytearray(sketch.dumpPropertyContent("Geometry")))
            if not touched:
                sketch.purgeTouched()
