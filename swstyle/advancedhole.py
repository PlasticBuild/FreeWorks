# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks Advanced Hole: one hole made of a stack of elements.

SolidWorks: Insert > Features > Advanced Hole. Pick the near-side face; the Near Side and Far
Side element stacks list Counterbore, Countersink, Straight, Straight Tap and Tapered elements,
each with its own diameter and depth; Positions are sketch points on the face.

The PropertyManager shows SolidWorks' Near Side and Far Side element lists: Insert Element is a
flyout of the element types, each element row is edited in Element Specification (standard,
size, diameter, end condition, depth or angle), and the Far Side check turns the far stack on.
The lists are stored as a short text, one element per line, near side first:
    Counterbore 11 6.5
    Straight 6.6 through
    Countersink 12 90
A line "far" switches to the far-side stack (those elements are cut from the other side, the
first one at the far face). Each element is: kind, diameter, then depth (mm, or "through") or
the angle for a countersink. Instead of a diameter an element can name a standard and a size, as
SolidWorks' element list does from the Hole Wizard tables (holedata.py):
    Counterbore ISO M6            the head of an M6 socket head cap screw
    Straight ISO M6 through       its Normal clearance hole
    Tap ISO M6 12                 the tap drill, 12 deep
    Countersink ANSI-Inch 1/4     an 82 degree flat head countersink
    Tapered ANSI-Inch 1/4 12 taper=16     a pipe tap, 1 in 16 on the diameter as the standards have it
Without "taper=16" a tapered element is the cone of older versions, so parts made with them keep their shape.
Words after the depth hold the element's own end condition, baseline depth or custom diameter (advends.py).
"""
import math
from copy import copy

import FreeCAD as App
import Part

from . import pickwait, simplefeature as sf
from .i18n import tr
from .simplefeature import Field

V = App.Vector
KINDS = ("counterbore", "countersink", "straight", "tapered", "tap", "cone")   # longer names first
DEFAULT = "Counterbore 11 6.5\nStraight 6.6 through"
FIT_NAMES = ("Close", "Normal", "Loose")      # SolidWorks' Fit (holedata.FITS)
TAPER_TIP = 0.6                               # an old tapered element's radius at its end, of the one it starts with
PIPE = 16.0         # a pipe tap narrows 1 in 16 on the diameter, 1.79 degrees a side: ASME B1.20.1 (NPT), ISO 7-1 (BSPT)
PIPE_PARAM = "AdvancedHolePipeTaper"          # Mod/FreeWorks, on by default; off: new tapered taps get the old cone


def pipe_taps():
    """Whether a Tapered Tap element that is added or changed gets the standard taper."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PIPE_PARAM, True)
    except Exception:
        return True


def parse(text):
    """([(kind, diameter, depth_or_angle)], far stack). The kind of a tapered tap with the standard taper is "pipe"."""
    from . import advends
    near, far, stack = [], [], None
    stack = near
    for line in text.splitlines():
        words, tail = advends.split(line.replace(",", " ").split())
        if not words:
            continue
        head = words[0].lower()
        if head in ("far", "far:", "farside", "far-side"):
            stack = far
            continue
        if head in ("near", "near:"):
            stack = near
            continue
        kind = head if head in KINDS else \
            next((k for k in KINDS if k.startswith(head) or head.startswith(k)), None)
        if kind is None or len(words) < 2:
            raise RuntimeError("Hole element not understood: %s" % line.strip())
        made = kind
        if kind == "tapered" and "taper" in tail:
            if advends._float(tail["taper"], 0.0) != PIPE:
                raise RuntimeError("Hole element not understood: %s" % line.strip())
            made = "pipe"
        standard = _standard(words[1])
        if standard is not None and len(words) > 2:
            rest = words[3:]
            fit = "Normal"
            if rest and rest[0].capitalize() in FIT_NAMES:      # SolidWorks' Fit: Close / Normal / Loose
                fit = rest[0].capitalize()
                rest = rest[1:]
            diameter, value = from_standard(kind, standard, words[2].replace("_", " "), fit)
            if rest and rest[0].lower().startswith("through"):
                amount = None
            elif rest:
                amount = float(rest[0])
            else:
                amount = value
            stack.append((made, advends._float(tail.get("dia"), diameter), amount))
            continue
        diameter = float(words[1])
        if len(words) > 2 and words[2].lower().startswith("through"):
            amount = None
        else:
            amount = float(words[2]) if len(words) > 2 else (90.0 if kind == "countersink" else None)
        stack.append((made, diameter, amount))
    return near, far


def _standard(word):
    from . import holedata
    w = word.replace("-", " ").replace("_", " ").lower()
    alias = {"inch": "ANSI Inch", "ansi inch": "ANSI Inch", "metric": "ANSI Metric", "ansi metric": "ANSI Metric"}
    if w in alias:
        return alias[w]
    return next((s for s in holedata.STANDARDS if s.lower() == w), None)


def from_standard(kind, standard, size, fit="Normal"):
    """(diameter, depth or angle) of an element from the Hole Wizard tables; fit is SolidWorks'
    Close / Normal / Loose (clearance holes, counterbores and countersinks)."""
    from . import holedata
    if kind == "counterbore":
        t = holedata.types("Counterbore", standard)[0]
        d = holedata.dims("Counterbore", standard, t, size, fit)
        return d["head_d"], d["head_depth"]
    if kind == "countersink":
        t = holedata.types("Countersink", standard)[0]
        d = holedata.dims("Countersink", standard, t, size, fit)
        return d["head_d"], d["head_angle"]
    if kind in ("tap", "tapered", "pipe"):
        family = "Straight Tap" if kind == "tap" else "Tapered Tap"
        t = holedata.types(family, standard)[0]
        d = holedata.dims(family, standard, t, size)
        return d["tap_drill"], 2 * d["major"]
    return holedata.clearance(standard, size, fit), None


def _profile(stack, through):
    """Revolve profile points (radius, depth) going down the hole, depth positive into material."""
    points = []
    depth = 0.0
    radius_above = None
    for index, (kind, diameter, amount) in enumerate(stack):
        radius = diameter / 2.0
        if kind == "countersink":
            angle = math.radians(amount or 90.0)
            below = stack[index + 1][1] / 2.0 if index + 1 < len(stack) else radius * 0.5
            drop = (radius - below) / math.tan(angle / 2.0)
            points += [(radius, depth), (below, depth + drop)]
            depth += drop
            radius_above = below
            continue
        length = through if amount is None else amount
        if kind == "pipe":
            if radius_above is not None and abs(radius_above - radius) > 1e-9:
                points.append((radius_above, depth))
            length, tip = _pipe_tip(diameter, length, amount is None)
            points += [(radius, depth), (tip, depth + length)]
            depth += length
            radius_above = tip
            if amount is None:
                break
            continue
        if kind in ("tapered", "cone") and amount is not None:
            tip = radius * TAPER_TIP
            points += [(radius, depth), (tip, depth + length)]
        else:
            if radius_above is not None and abs(radius_above - radius) > 1e-9:
                points.append((radius_above, depth))
            points += [(radius, depth), (radius, depth + length)]
        depth += length
        radius_above = radius
        if amount is None:
            break
    return points, depth


def _pipe_tip(diameter, length, through):
    """(length, radius at the end) of a pipe tap. One that goes through all ends before it closes."""
    closes = diameter * PIPE
    if through:
        length = min(length, 0.9 * closes)
    elif length >= closes:
        raise RuntimeError("A tapered tap %.4g mm wide narrows to nothing after %.4g mm, so it cannot be %.4g mm deep"
                           % (diameter, closes, length))
    return length, (diameter - length / PIPE) / 2.0


def _joined(near, far, thick, rise=0.0):
    """One profile, down from the near face, of a near and a far profile that meet in a part this thick; None when
    they do not. The wall of a tapered tap and a cone from the other side must not be left to a boolean: on one axis
    FreeCAD finds where two such solids meet only by chance (a copy lost its countersink)."""
    near = [(near[0][0], -0.01)] + near
    far = [(r, thick - d) for r, d in reversed(far)] + [(far[0][0], thick + rise + 0.01)]
    if near[-1][1] < far[0][1] - 1e-6:
        return None

    def lines(points):
        return [(z0, z1, r0, (r1 - r0) / (z1 - z0)) for (r0, z0), (r1, z1) in zip(points, points[1:]) if z1 - z0 > 1e-6]

    def at(line, z):
        return line[2] + line[3] * (z - line[0])

    ours, theirs = lines(near), lines(far)
    stops = {z for line in ours + theirs for z in line[:2]}
    for a in ours:
        for b in theirs:
            if abs(a[3] - b[3]) > 1e-12:
                z = (at(b, 0.0) - at(a, 0.0)) / (a[3] - b[3])
                if max(a[0], b[0]) < z < min(a[1], b[1]):
                    stops.add(z)
    levels = []
    for z in sorted(stops):
        if not levels or z - levels[-1] > 1e-6:
            levels.append(z)
    out, last = [], None
    for low, high in zip(levels, levels[1:]):
        middle = (low + high) / 2.0
        wall = max((line for line in ours + theirs if line[0] <= middle <= line[1]), key=lambda line: at(line, middle))
        if wall is not last:
            out.append((at(wall, low), low))
        else:
            out.pop()
        out.append((at(wall, high), high))
        last = wall
    return out


def _solid(points, top, down, start=0.0):
    """A solid of revolution about the axis through top along down."""
    if not points:
        return None
    outline = [V(0, 0, start)] + [V(r, 0, d) for r, d in points] + [V(0, 0, points[-1][1])]
    clean = [outline[0]]
    for p in outline[1:]:
        if (p - clean[-1]).Length > 1e-9:
            clean.append(p)
    wire = Part.makePolygon(clean + [clean[0]])
    solid = Part.Face(wire).revolve(V(0, 0, 0), V(0, 0, 1), 360)
    solid = Part.Solid(Part.Shell(solid.Faces)) if solid.ShapeType != "Solid" else solid
    if solid.Volume < 0:
        solid.reverse()
    solid.Placement = App.Placement(top, App.Rotation(V(0, 0, 1), down))
    return solid


def exit_point(top, down, base, through):
    """The far face: where a line down the axis from top leaves the part."""
    line = Part.LineSegment(top, top + down * through).toShape()
    hits = line.common(base)
    return max((v.Point for v in hits.Vertexes), key=lambda p: (p - top).Length) if hits.Vertexes else top + down * through


def _body_frame(obj):
    """From global coordinates to the body's own, which the part before the hole is in."""
    body = obj.getParentGeoFeatureGroup()
    return body.getGlobalPlacement().inverse() if body is not None else App.Placement()


def _points(obj, face):
    """The hole centres, in the body's coordinates."""
    sketch = obj.Positions
    if sketch is None:
        clicked = list(getattr(obj, "PositionPoints", []) or [])     # pkg468: Positions clicked on the face
        return [V(p) for p in clicked] or [face.CenterOfMass]
    placement = _body_frame(obj).multiply(sketch.getGlobalPlacement()) if hasattr(sketch, "getGlobalPlacement") \
        else sketch.Placement
    out = []
    for index, geometry in enumerate(sketch.Geometry):
        if sketch.getConstruction(index):
            continue
        if isinstance(geometry, Part.Point):
            out.append(placement.multVec(V(geometry.X, geometry.Y, geometry.Z)))
        elif isinstance(geometry, (Part.Circle, Part.ArcOfCircle)):
            out.append(placement.multVec(geometry.Center))
    return out or [face.CenterOfMass]


MOUTH = 0.01        # mm that a hole starts over its face, so that nothing is left on it


def _face_tool(stack, through, origin, inward, rise=0.0, walled=False):
    """Extend only the mouth outside the stock. Depth zero is the picked face. rise: see _far_rise. walled: see _walled."""
    points, _ = _profile(stack, through)
    if not points:
        return None
    if walled and not rise:
        return _solid(points, origin, inward)
    from .holeoptions import LEAST
    return _solid(raised(points, MOUTH + rise, 0.0 < rise <= LEAST), origin, inward, -MOUTH - rise if rise else 0.0)


def raised(points, high, widen=False):
    """The profile of a hole that starts this high over its face. widen: a countersink goes on at its angle, where
    nothing stands over the face. A straight piece on it would start on two points of a shaft's own surface."""
    radius = points[0][0]
    if widen and _slope(points):
        return [(radius + high * _slope(points), -high)] + points[1:]
    # Keep the on-face point on a sloped wall so the diameter of a
    # countersink or taper stays exact. A straight wall needs no seam.
    start = 1 if len(points) > 1 and points[1][0] == radius else 0
    return [(radius, -high)] + points[start:]


def _walled(obj, base, stack, top, out):
    """True when the part stands over the face beside the hole's mouth, as a pocket's wall over its floor. The hole
    starts exactly on the face then: the 0.01 mm that it starts higher elsewhere would leave a groove in the wall."""
    if not stack or not getattr(obj, "Walls", False):
        return False
    over = Part.makeCylinder(stack[0][1] / 2.0, MOUTH, top, out)
    if not base.BoundBox.intersect(over.BoundBox):
        return False
    return over.common(base).Volume > 1e-3 * over.Volume


def _slope(points):
    """How much a hole narrows per mm from its mouth on, 0 where it goes straight in."""
    if len(points) < 2 or points[1][1] <= points[0][1] or points[1][0] >= points[0][0]:
        return 0.0
    return (points[0][0] - points[1][0]) / (points[1][1] - points[0][1])


def _near_face(obj):
    """(the near side face, its outward normal), or (None, None) before it is picked."""
    picked = sf.elements(obj, "Face")
    if not picked:
        return None, None
    face = picked[0][1]
    if not isinstance(face.Surface, Part.Plane):
        raise RuntimeError("Advanced Hole needs a flat near-side face")
    return face, face.normalAt(*face.Surface.parameter(face.CenterOfMass))


def _far_rise(obj, base, top, down, far):
    """How far the part stands over the point where the hole comes out, inside the first far element: in a bore the
    face curves back over the hole, a sloped face rises on one side of it, and the element has to open that too."""
    if not far or not getattr(obj, "Mouth", False):
        return 0.0
    from . import holeoptions
    slopes = bool(getattr(obj, "Walls", False))
    return max([high for _at, high in holeoptions.rises(base, [top], down, far[0][1] / 2.0, slopes)] or [0.0])


def _advanced_hole(obj, base):
    face, out = _near_face(obj)
    if face is None:
        return None, None
    from . import advends
    near, far = parse(obj.Elements)
    if not near and not far:
        raise RuntimeError("Add at least one hole element")
    near_rows, far_rows = advends.stacks(obj)
    through = _through(base)
    tools, depths = [], []
    stacks = _stacks(obj, base, face, out, (near, far), (near_rows, far_rows))
    for top, _out, near, far, far_top in stacks:
        depths.append(near + far)
        rise = _far_rise(obj, base, far_top, -out, far)
        if near and far and any(e[0] == "pipe" for e in near + far):
            whole = _joined(_profile(near, through)[0], _profile(far, through)[0], (far_top - top).Length, rise)
            if whole:
                tools.append(_solid(whole, top, -out, whole[0][1]))
                continue
        if near:
            tools.append(_face_tool(near, through, top, -out, walled=_walled(obj, base, near, top, out)))
        if far:
            tools.append(_face_tool(far, through, far_top, out, rise, _walled(obj, base, far, far_top, -out)))
    advends.keep_depths(obj, depths)
    tools = [t for t in tools if t is not None]
    if not tools:
        return None, None
    from . import holeoptions
    result = holeoptions.cut_all(base, tools, bool(getattr(obj, "Walls", False)))
    for top, out_, near, far, far_top in stacks:
        _check_closed(near, through, top, -out_, result)
        _check_closed(far, through, far_top, out_, result)
    _keep_threads(obj, result, stacks, near_rows, far_rows, through)
    return result, Part.makeCompound(tools)


def _check_closed(stack, through, origin, inward, result):
    """An error for a pipe tap Through All that narrows to nothing with material still ahead of it."""
    if not stack or stack[-1][0] != "pipe" or stack[-1][2] is not None:
        return
    points, end = _profile(stack, through)
    if end >= result.BoundBox.DiagonalLength:
        return
    ahead = Part.makeCylinder(points[-1][0], through - end, origin + inward * end, inward)
    if ahead.common(result).Volume > 1e-9:
        raise RuntimeError("A tapered tap %.4g mm wide narrows to nothing before it is through the part. Give it a "
                           "depth, or a larger size" % stack[-1][1])


def _through(base):
    """The depth of a Through All element: past the part wherever it starts."""
    return base.BoundBox.DiagonalLength * 2


def _stacks(obj, base, face, out, elements, element_rows):
    """(point on the near face, its normal, near elements, far elements, point on the far face) of each position."""
    from . import advends
    (near, far), (near_rows, far_rows) = elements, element_rows
    own_ends = advends.special(obj, near_rows, far_rows)
    through = _through(base)
    found = []
    for point in _points(obj, face):
        top = point - out * out.dot(point - face.Surface.Position)    # onto the face plane
        if own_ends:
            near, far, _exit = advends.resolve(obj, base, near_rows, far_rows, top, out, through)
        found.append((top, out, near, far, exit_point(top, -out, base, through) if far else None))
    return found


def _keep_threads(obj, result, stacks, near_rows, far_rows, through):
    """The cosmetic threads of the taps, on the feature (holethreads.py)."""
    from . import cosmeticthread, holethreads
    if not holethreads.enabled():
        return
    try:
        found = holethreads.build(result, stacks, near_rows, far_rows, through)
    except Exception as error:         # the hole is right all the same
        App.Console.PrintWarning("FreeCAD: no cosmetic thread on %s: %s\n" % (obj.Label, error))
        found = []
    holethreads.keep(obj, found)
    cosmeticthread._Overlay.poke()


def threads(obj, base, result):
    """The cosmetic threads of a hole as it was built from base (a file saved before holes kept them)."""
    from . import advends, holethreads
    face, out = _near_face(obj)
    if face is None:
        return []
    near_rows, far_rows = advends.stacks(obj)
    stacks = _stacks(obj, base, face, out, parse(obj.Elements), (near_rows, far_rows))
    return holethreads.build(result, stacks, near_rows, far_rows, _through(base))


# --------------------------------------------------------------------------- element lists
TYPES = ["Counterbore", "Countersink", "Straight", "Straight Tap", "Tapered Tap"]
_WORD = {"Counterbore": "Counterbore", "Countersink": "Countersink", "Straight": "Straight",
         "Straight Tap": "Tap", "Tapered Tap": "Tapered"}
_TYPE = {"counterbore": "Counterbore", "countersink": "Countersink", "straight": "Straight",
         "tap": "Straight Tap", "tapered": "Tapered Tap", "pipe": "Tapered Tap", "cone": "Tapered Tap"}
_FAMILY = {"Counterbore": "Counterbore", "Countersink": "Countersink", "Straight": "Hole",
           "Straight Tap": "Straight Tap", "Tapered Tap": "Tapered Tap"}
CUSTOM = "Custom size"


def element(type_name="Straight", standard=None, size="", diameter=6.6, amount=None, fit="Normal"):
    """One row of a Near Side / Far Side list. amount: depth (None = Through All) or a countersink's angle.
    end, ref, offset, reverse, base and custom: see advends.py. taper: a Tapered Tap with the standard taper."""
    return {"type": type_name, "standard": standard, "size": size, "diameter": float(diameter),
            "amount": amount, "fit": fit, "end": None, "ref": None, "offset": 1.0, "reverse": False,
            "base": None, "custom": False, "taper": False}


def kind_of(row):
    """The row's kind as parse() names it."""
    if row["type"] == "Tapered Tap":
        return "pipe" if row.get("taper") else "tapered"
    return {"Straight Tap": "tap"}.get(row["type"], row["type"].lower())


def renew(row):
    """A Tapered Tap that is added or changed is cut with the standard taper from then on."""
    if row["type"] == "Tapered Tap" and pipe_taps():
        row["taper"] = True


def has_fit(row):
    """SolidWorks shows Fit for a clearance hole, a counterbore and a countersink from a standard."""
    return bool(row.get("standard")) and row["type"] in ("Straight", "Counterbore", "Countersink")


def rows(text):
    """The Near Side and Far Side lists of an Elements text: ([element], [element])."""
    from . import advends
    near, far = [], []
    stack = near
    for line in (text or "").splitlines():
        words, tail = advends.split(line.replace(",", " ").split())
        if not words:
            continue
        head = words[0].lower()
        if head in ("far", "far:", "farside", "far-side"):
            stack = far
            continue
        if head in ("near", "near:"):
            stack = near
            continue
        (kind, diameter, amount), = parse(line)[0]
        standard = _standard(words[1]) if len(words) > 2 else None
        size = words[2].replace("_", " ") if standard else ""
        fit = words[3].capitalize() if standard and len(words) > 3 and words[3].capitalize() in FIT_NAMES else "Normal"
        stack.append(advends.read(element(_TYPE.get(kind, "Straight"), standard, size, diameter, amount, fit), tail))
    return near, far


def _number(value):
    # Elements is the feature definition. Preserve the editor precision.
    return ("%.10f" % value).rstrip("0").rstrip(".")


def _line(row):
    from . import advends
    word = _WORD.get(row["type"], "Straight")
    amount = row.get("amount")
    if row["type"] == "Countersink":
        tail = _number(amount if amount is not None else 90.0)
    else:
        tail = "through" if amount is None else _number(amount)
    if row.get("standard") and row.get("size"):
        fit = row.get("fit", "Normal")
        fit = (" " + fit) if fit != "Normal" and has_fit(row) else ""
        tail += advends.write(row, _number)
        return "%s %s %s%s %s" % (word, row["standard"].replace(" ", "-"), row["size"].replace(" ", "_"), fit, tail)
    return "%s %s %s%s" % (word, _number(row["diameter"]), tail, advends.write(row, _number))


def text(near, far=()):
    """The Elements text of two lists."""
    lines = [_line(r) for r in near]
    if far:
        lines.append("far")
        lines += [_line(r) for r in far]
    return "\n".join(lines)


def sizes(type_name, standard):
    from . import holedata
    family = _FAMILY.get(type_name, "Hole")
    try:
        kinds = holedata.types(family, standard)
        if family == "Hole":
            kind = "Screw Clearances"
        else:
            kind = kinds[0] if kinds else ""
        return list(holedata.sizes(family, standard, kind))
    except Exception:
        return []


def with_size(row, standard, size):
    """The row with a standard size: its diameter and default depth / angle from the Hole Wizard tables."""
    out = dict(row, custom=False)
    if not standard or not size:
        out["standard"], out["size"] = None, ""
        return out
    diameter, value = from_standard(kind_of(row), standard, size, row.get("fit", "Normal") if has_fit(dict(row, standard=standard)) else "Normal")
    out.update(standard=standard, size=size, diameter=float(diameter))
    if row["type"] == "Countersink" or (value is not None and row.get("amount") is not None):
        out["amount"] = value
    return out


try:
    from PySide import QtCore, QtGui, QtWidgets
except ImportError:      # bench without a GUI
    QtWidgets = None


END_BOX = "ElementEnd"          # the active box while the Element Specification takes an end face or vertex


def _of_part(doc, name, sub):
    """A face, an edge or a corner of a part was clicked, not a sketch."""
    if not sub or not sub.split(".")[-1].startswith(("Face", "Edge", "Vertex")):
        return False
    top = App.getDocument(doc).getObject(name)
    owner = top.getSubObject(sub, retType=1) if top is not None else None
    return owner is None or not owner.getLinkedObject(True).isDerivedFrom("Sketcher::SketchObject")


class Panel(sf.Panel):
    """SolidWorks' Advanced Hole page: Near Side and Far Side element flyout lists and the
    Element Specification of the active element, in place of the Elements text."""

    def addSelection(self, doc, name, sub, point):
        from . import contextpick
        point = contextpick.point_in_file(doc, name, sub, point)
        if getattr(self, "active", None) == END_BOX:
            if self._alive() == doc:
                at = tuple(point) if point is not None else None
                QtCore.QTimer.singleShot(0, lambda: self._alive() and self._end_picked(name, sub, at))
            return
        if getattr(self, "active", None) == "Positions" and self._needs_flat_face():
            self._activate("Face")          # a round face was picked first: the click is the face the page asks for
        # pkg468: SolidWorks' Positions: with the Positions box active, each click on the part puts a hole
        # centre there (on the near side face's plane), as the Hole Wizard's Positions tab
        # An edge or a corner too: it was taken for the sketch with the points, and the holes were lost
        if getattr(self, "active", None) == "Positions" and point is not None and _of_part(doc, name, sub):
            p = App.Vector(*point)
            QtCore.QTimer.singleShot(0, lambda: self._alive() and self._place(p))
            return
        from . import advpositions
        self._click = advpositions.real(point)
        sf.Panel.addSelection(self, doc, name, sub, point)

    def _needs_flat_face(self):
        try:
            _near_face(self.obj)
            return False
        except RuntimeError:
            return True

    def _picked(self, doc_name, name, sub):
        """The hole stands where the near side face was clicked, until Positions says where."""
        from . import advpositions
        obj, point = self.obj, self._click
        first = (self.active == "Face" and point is not None and advpositions.enabled() and obj.Positions is None
                 and (self.temporary or not self._clicked("Positions")))
        self._click = None
        if not first:
            before = obj.Positions
            sf.Panel._picked(self, doc_name, name, sub)
            if self.active == "Positions" and before is obj.Positions is None:
                import FreeCADGui as Gui
                Gui.getMainWindow().statusBar().showMessage(tr("Click on the face, or select a sketch with points"), 6000)
            return
        face, was = list(obj.Face), (list(getattr(obj, "PositionPoints", []) or []), self.temporary)
        self._put([_body_frame(obj).multVec(point)])
        self.temporary = True
        sf.Panel._picked(self, doc_name, name, sub)
        if list(obj.Face) == face:          # the click was refused
            obj.PositionPoints, self.temporary = was

    def _put(self, points):
        if "PositionPoints" not in self.obj.PropertiesList:
            self.obj.addProperty("App::PropertyVectorList", "PositionPoints", "Advanced Hole",
                                 "Hole centres clicked on the near side face (Positions)")
        self.obj.PositionPoints = points

    def _place(self, point):
        """The clicked hole centres are kept on the feature while the page is open. OK makes them points of a sketch."""
        import FreeCADGui as Gui
        from . import advpositions
        obj = self.obj
        point = advpositions.on_face(obj, point) if advpositions.enabled() else _body_frame(obj).multVec(point)
        if obj.Positions is not None and advpositions.enabled():
            advpositions.add_point(obj, point)
        else:
            self._put(self._clicked("Positions") + [point])
        self.temporary = False
        try:
            Gui.Selection.clearSelection()
            count = len(_points(obj, _near_face(obj)[0]))
            Gui.getMainWindow().statusBar().showMessage(tr("%d hole position(s): click for another, or OK") % count, 6000)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: advanced hole position: %r\n" % (error,))
        self._changed()

    def _clicked(self, name):
        """The hole centres clicked on the face, while they are what the Positions box holds."""
        return list(getattr(self.obj, "PositionPoints", []) or []) if name == "Positions" and self.obj.Positions is None \
            and not self.temporary else []

    def remove_item(self, name, row):
        points = self._clicked(name)
        if not points:
            return sf.Panel.remove_item(self, name, row)
        if 0 <= row < len(points):
            del points[row]
            self.obj.PositionPoints = points
        self._activate(name)
        self._changed()

    def clear_items(self, name):
        if not self._clicked(name):
            return sf.Panel.clear_items(self, name)
        self.obj.PositionPoints = []
        self._activate(name)
        self._changed()

    def _show(self):
        sf.Panel._show(self)
        box = self.lists["Positions"]
        box.setMaximumHeight(64)
        box.blockSignals(True)
        box.addItems([tr("Position<%d>") % (i + 1) for i in range(len(self._clicked("Positions")))])
        box.blockSignals(False)

    def _add(self, form, field):
        # The shared specification also defines properties on the saved feature.
        display = copy(field)
        display.label = tr("Elements" if field.name == "Elements" else field.label)
        display.tip = tr(field.tip) if field.tip else ""
        super()._add(form, display)

    def __init__(self, obj):
        from . import advpositions, holesession, holewizard
        self.temporary = False          # the hole stands where its face was clicked: no position yet
        self._click = None
        super().__init__(obj)
        self.session = holesession.going_on(obj)                # back from its Positions tab
        self.before = holewizard.Mark(obj.Document)             # else where the Undo list was when this page opened
        first = advpositions.first_click(obj)
        if first is not None and obj.Positions is None:
            self._put([first])
            self.temporary = True
            obj.Document.recompute()
        text_box = self.widgets["Elements"]
        text_box.setVisible(False)
        layout = text_box.parentWidget().layout()
        label = layout.labelForField(text_box) if isinstance(layout, QtWidgets.QFormLayout) else None
        if label is not None:
            label.setVisible(False)
        from . import advends
        if advends.adopt(obj):
            text_box.blockSignals(True)
            text_box.setPlainText(obj.Elements)
            text_box.blockSignals(False)
        self.near, self.far = rows(obj.Elements)
        self.widgets["BaselineDimensions"].toggled.connect(self._baseline_toggled)
        self.side = "near"
        self.current = 0 if self.near else -1
        self.lists_ui = {}
        self._side_box(layout, "near")
        far_box = QtWidgets.QWidget()
        far_box.setWindowTitle("Far Side")
        far_layout = QtWidgets.QFormLayout(far_box)
        self.far_on = QtWidgets.QCheckBox(tr("Far Side"))
        self.far_on.setObjectName("SWAdvancedHole_FarSide")
        self.far_on.setToolTip(tr("Adds elements cut from the far side of the part"))
        self.far_on.setChecked(bool(self.far))
        self.far_on.toggled.connect(self._far_toggled)
        far_layout.addRow(self.far_on)
        self._kept_far = list(self.far)
        self._side_box(far_layout, "far")
        spec_box = QtWidgets.QWidget()
        spec_box.setWindowTitle("Element Specification")
        self._spec_box(QtWidgets.QFormLayout(spec_box))
        boxes = self.form if isinstance(self.form, list) else [self.form]
        at = next((i for i, b in enumerate(boxes) if b.windowTitle() == "Near Side"), 0) + 1
        boxes[at:at] = [far_box, spec_box]
        for box in boxes:
            box.setWindowTitle(tr(box.windowTitle()))
        self.form = boxes
        self._order = [id(row) for row in self.near + self.far]
        self._fill()
        from . import facehover
        facehover.faces_only(self, Panel._wants_faces)
        try:
            from . import advfav       # advfav-050: SolidWorks' Favorite group (switch)
            advfav.install(self)
        except Exception as _fw_err:
            App.Console.PrintLog("FreeCAD advancedhole.py:advfav: %s\n" % (_fw_err,))
        try:
            from . import advcallout   # advcallout-050: Hole Callout group, Customize Callout (switch)
            advcallout.install(self)
        except Exception as _fw_err:
            App.Console.PrintLog("FreeCAD advancedhole.py:advcallout: %s\n" % (_fw_err,))
        self.tabs = advpositions.install(self)

    # ---- the lists
    def _side_box(self, layout, side):
        lst = QtWidgets.QListWidget()
        lst.setObjectName("SWAdvancedHole_%sList" % side.title())
        lst.setToolTip(tr("Elements from the face into the part. Select one to edit it."))
        lst.setMaximumHeight(96)
        lst.setWordWrap(True)
        lst.setTextElideMode(QtCore.Qt.ElideNone)
        from . import pmlength
        # Render from the feature's exact sizes, even while another part
        # is active. The generic table converter must leave these rows alone.
        lst.setProperty(pmlength.KEEP, True)
        lst._refresh_document_units = self._refresh_element_units
        pmlength.watch_view_editor(lst)
        lst.currentRowChanged.connect(lambda row, s=side: self._pick_row(s, row))
        layout.addRow(lst)
        row = QtWidgets.QHBoxLayout()
        add = QtWidgets.QToolButton()
        add.setObjectName("SWAdvancedHole_%sInsert" % side.title())
        add.setText(tr("Insert Element"))
        add.setToolTip(tr("Insert element below active element"))
        add.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        menu = QtWidgets.QMenu(add)
        for type_name in TYPES:
            action = menu.addAction(tr(type_name))
            action.setObjectName("SWAdvancedHole_%sInsert_%s" % (side.title(), type_name.replace(" ", "")))
            action.triggered.connect(lambda checked=False, s=side, t=type_name: self.insert(s, t))
        add.setMenu(menu)
        delete = QtWidgets.QToolButton()
        delete.setObjectName("SWAdvancedHole_%sDelete" % side.title())
        delete.setText(tr("Delete Element"))
        delete.setToolTip(tr("Delete active element"))
        delete.clicked.connect(lambda checked=False, s=side: self.delete(s))
        row.addWidget(add)
        row.addWidget(delete)
        row.addStretch(1)
        holder = QtWidgets.QWidget()
        holder.setLayout(row)
        layout.addRow(holder)
        self.lists_ui[side] = (lst, add, delete, holder)

    def _stack(self, side):
        return self.near if side == "near" else self.far

    def insert(self, side, type_name):
        """Insert Element: a new element of type_name below the active element of that side."""
        if side == "far" and not self.far_on.isChecked():
            self.far_on.setChecked(True)
        stack = self._stack(side)
        before = stack[self.current] if self.side == side and 0 <= self.current < len(stack) else \
            (stack[-1] if stack else None)
        diameter = before["diameter"] * (0.6 if type_name in ("Straight", "Straight Tap") else 1.0) \
            if before else 6.6
        amount = {"Countersink": 90.0}.get(type_name, 5.0)
        at = (self.current + 1) if self.side == side and 0 <= self.current < len(stack) else len(stack)
        if type_name in ("Straight", "Straight Tap") and side == "near" and before is not None and at == len(stack):
            amount = None           # the last element goes through; one in the middle has a depth
        new = element(type_name, None, "", round(diameter, 3), amount)
        renew(new)
        stack.insert(at, new)
        self.side, self.current = side, at
        self._measure()
        self._write()

    def delete(self, side):
        stack = self._stack(side)
        if self.side != side or not (0 <= self.current < len(stack)):
            return
        if side == "near" and len(stack) == 1:
            self.error.setText(tr("The near side keeps at least one element"))
            self.error.setVisible(True)
            return
        del stack[self.current]
        self.current = min(self.current, len(stack) - 1)
        self._measure()
        self._write()

    def _far_toggled(self, on):
        if on:
            if not self.far:
                self.far[:] = self._kept_far or [element("Counterbore", None, "", 11.0, 5.0)]
        else:
            self._kept_far = list(self.far)
            self.far[:] = []
            if self.side == "far":
                self.side, self.current = "near", 0
            from . import advends
            for row in self.near:
                if row.get("end") == advends.NEXT_ELEMENT:      # there is no next element any more
                    row["end"], row["amount"] = None, None
        self._measure()
        self._write()

    def _pick_row(self, side, row):
        if getattr(self, "_filling", False) or row < 0:
            return
        self.side, self.current = side, row
        self._filling = True
        try:
            other = self.lists_ui["far" if side == "near" else "near"][0]
            other.clearSelection()
            other.setCurrentRow(-1)
        finally:
            self._filling = False
        self._show_spec()

    # ---- Element Specification
    def _spec_box(self, layout):
        self.e_type = QtWidgets.QComboBox()
        self.e_type.setObjectName("SWAdvancedHole_Type")
        for kind in TYPES:
            self.e_type.addItem(tr(kind), kind)
        self.e_standard = QtWidgets.QComboBox()
        self.e_standard.setObjectName("SWAdvancedHole_Standard")
        from . import holedata
        self.e_standard.addItem(tr(CUSTOM), CUSTOM)
        for standard in holedata.STANDARDS:
            self.e_standard.addItem(standard, standard)
        self.e_size = QtWidgets.QComboBox()
        self.e_size.setObjectName("SWAdvancedHole_Size")
        self.e_fit = QtWidgets.QComboBox()
        self.e_fit.setObjectName("SWAdvancedHole_Fit")
        for fit in FIT_NAMES:
            # Bare "Close" translates as a window command in many native locales.
            source = fit + " fit"
            caption = tr(source)
            self.e_fit.addItem(fit if caption == source else caption, fit)
        # A live valueChanged rewrites the whole element stack. Take
        # the complete edit before updating the preview, including units.
        from .filletpm import _spin
        self.e_custom = QtWidgets.QCheckBox(tr("Show custom sizing"))
        self.e_custom.setObjectName("SWAdvancedHole_CustomSizing")
        self.e_custom.setToolTip(tr("Give this standard size a diameter of its own"))
        self.e_diameter = _spin(None, "SWAdvancedHole_Diameter", "mm", 0.01, 10000.0)
        self.e_diameter.setDecimals(10)
        self.e_end = QtWidgets.QComboBox()
        self.e_end.setObjectName("SWAdvancedHole_End")
        self.e_ref = QtWidgets.QListWidget()
        self.e_ref.setObjectName("SWAdvancedHole_EndRef")
        self.e_ref.setMaximumHeight(40)
        self.e_ref.installEventFilter(self._focus_filter(END_BOX))
        self.e_ref.viewport().installEventFilter(self._focus_filter(END_BOX, click=True))
        sf.pmboxes.bind(self.e_ref, lambda _row: self._clear_end(), self._clear_end)
        self.lists[END_BOX] = self.e_ref
        self.e_ref_label = QtWidgets.QLabel("")
        self.e_offset = _spin(None, "SWAdvancedHole_Offset", "mm", 0.0, 10000.0)
        self.e_offset.setDecimals(10)
        self.e_reverse = QtWidgets.QCheckBox(tr("Reverse offset"))
        self.e_reverse.setObjectName("SWAdvancedHole_ReverseOffset")
        self.e_reverse.setToolTip(tr("Ends the element past the face instead of short of it"))
        self.e_note = QtWidgets.QLabel("")
        self.e_note.setObjectName("SWAdvancedHole_Note")
        self.e_note.setWordWrap(True)
        self.e_depth = _spin(None, "SWAdvancedHole_Depth", "mm", 0.01, 10000.0)
        self.e_depth.setDecimals(10)
        self.e_angle = _spin(None, "SWAdvancedHole_Angle", "deg", 0.01, 179.99999999)
        self.e_angle.setDecimals(10)
        self.e_amount = self.e_depth
        layout.addRow(tr("Element Type"), self.e_type)
        layout.addRow(tr("Standard"), self.e_standard)
        layout.addRow(tr("Size"), self.e_size)
        layout.addRow(tr("Fit"), self.e_fit)
        layout.addRow(self.e_custom)
        layout.addRow(tr("Diameter"), self.e_diameter)
        layout.addRow(tr("End Condition"), self.e_end)
        layout.addRow(self.e_ref_label)
        layout.addRow(self.e_ref)
        layout.addRow(tr("Offset Distance"), self.e_offset)
        layout.addRow(self.e_reverse)
        layout.addRow(tr("Depth"), self.e_depth)
        layout.addRow(tr("Angle"), self.e_angle)
        layout.addRow(self.e_note)
        self.e_layout = layout
        self.e_type.currentIndexChanged.connect(lambda *a: self._edit("type"))
        self.e_standard.currentIndexChanged.connect(lambda *a: self._edit("standard"))
        self.e_size.currentIndexChanged.connect(lambda *a: self._edit("size"))
        self.e_fit.currentIndexChanged.connect(lambda *a: self._edit("fit"))
        self.e_diameter.valueChanged.connect(lambda *a: self._edit("diameter"))
        self.e_end.currentIndexChanged.connect(lambda *a: self._edit("end"))
        self.e_custom.toggled.connect(lambda *a: self._edit("custom"))
        self.e_offset.valueChanged.connect(lambda *a: self._edit("offset"))
        self.e_reverse.toggled.connect(lambda *a: self._edit("reverse"))
        for box in (self.e_depth, self.e_angle):
            box.valueChanged.connect(lambda value, source=box: self._edit("amount") if source is self.e_amount else None)

    def active_element(self):
        stack = self._stack(self.side)
        return stack[self.current] if 0 <= self.current < len(stack) else None

    def _show_spec(self):
        from . import advends
        row = self.active_element()
        sink = row is not None and row["type"] == "Countersink"
        self.e_amount = self.e_angle if sink else self.e_depth
        end = advends.end_of(row) if row is not None and not sink else None
        needs = end in advends.NEED_REF
        shown = {self.e_depth: row is None or end == advends.BLIND, self.e_angle: sink, self.e_end: not sink,
                 self.e_offset: end == advends.OFFSET, self.e_reverse: end == advends.OFFSET,
                 self.e_ref: needs, self.e_ref_label: needs,
                 self.e_custom: row is not None and bool(row["standard"])}
        for box, visible in shown.items():
            box.setVisible(visible)
            label = self.e_layout.labelForField(box)
            if label is not None:
                label.setVisible(visible)
        widgets = (self.e_type, self.e_standard, self.e_size, self.e_fit, self.e_diameter, self.e_end, self.e_amount)
        for w in widgets:
            w.setEnabled(row is not None)
        if not needs and self.active == END_BOX:
            self._activate("Positions")
        if row is None:
            self.e_note.setVisible(False)
            return
        self._filling = True
        try:
            self.e_type.setCurrentIndex(self.e_type.findData(row["type"]))
            self.e_standard.setCurrentIndex(self.e_standard.findData(row["standard"] or CUSTOM))
            self.e_size.clear()
            if row["standard"]:
                self.e_size.addItems(sizes(row["type"], row["standard"]))
                self.e_size.setCurrentText(row["size"])
            self.e_size.setEnabled(bool(row["standard"]))
            self.e_fit.setCurrentIndex(self.e_fit.findData(row.get("fit", "Normal")))
            self.e_fit.setEnabled(has_fit(row))
            self.e_custom.setChecked(bool(row["custom"]))
            self.e_diameter.setValue(row["diameter"])
            self.e_diameter.setEnabled(not row["standard"] or bool(row["custom"]))
            if not sink:
                ends = advends.choices(self.near, self.far, self.side, self.current)
                if [self.e_end.itemData(i) for i in range(self.e_end.count())] != ends:
                    self.e_end.clear()
                    for name in ends:
                        self.e_end.addItem(tr(name), name)
                self.e_end.setCurrentIndex(self.e_end.findData(end))
            if row["amount"] is not None:
                from_face = self._baseline() and row["base"] is not None and not sink
                self.e_amount.setValue(row["base"] if from_face else row["amount"])
            self.e_offset.setValue(row["offset"])
            self.e_reverse.setChecked(bool(row["reverse"]))
            self.e_ref_label.setText(tr("Vertex" if end == advends.VERTEX else "Face/Plane"))
            self.e_ref.clear()
            picked = getattr(self.obj, row["ref"], None) if row["ref"] else None
            for item in picked or []:
                self.e_ref.addItems(sf._pick_text(item))
        finally:
            self._filling = False
        if needs and not picked and self.active != END_BOX:
            self._activate(END_BOX)
        self._say()

    def _say(self, text_=""):
        """The line under the element: a pick that does not fit, or elements that cut nothing."""
        from . import advends
        if not text_:
            rows_ = self._stack(self.side)
            at = advends.dead_after(rows_)
            if at is not None:
                text_ = tr("Element %d goes through all, so the elements after it cut nothing. Give it a depth, "
                           "or delete them.") % (at + 1)
            else:
                row = self.active_element()
                if row is not None and kind_of(row) == "tapered" and pipe_taps():
                    text_ = tr("This tapered tap is from an earlier version and keeps the shape it was made with. Change "
                               "one of its values to cut it with the standard taper, 1.79 degrees a side.")
        self.e_note.setText(text_)
        self.e_note.setVisible(bool(text_))

    # ---- the end face or vertex
    def _wants_faces(self):
        """True while the active box takes faces and no edges (a click by an edge then stays on the face)."""
        if getattr(self, "active", None) != END_BOX:
            return sf.Panel._takes_faces_only(self)
        from . import advends
        row = self.active_element()
        return self._alive() is not None and row is not None and row.get("end") in (advends.SURFACE, advends.OFFSET)

    def _end_picked(self, name, sub, point):
        import FreeCADGui as Gui
        from . import advends
        row = self.active_element()
        if row is None or row.get("end") not in advends.NEED_REF:
            return
        found = advends.picked(self.obj, row["end"], name, sub, point)
        Gui.Selection.clearSelection()
        if found is None:
            self._say(tr("Pick a vertex of the part." if row["end"] == advends.VERTEX else
                         "Pick a face of the part before this hole, or a plane."))
            return
        setattr(self.obj, row["ref"], [(found[0], [found[1]])])
        renew(row)
        self._write()

    def _clear_end(self):
        row = self.active_element()
        if row is not None and row.get("ref"):
            setattr(self.obj, row["ref"], [])
            self._activate(END_BOX)
            self._write()

    # ---- Use baseline dimensions
    def _baseline(self):
        return bool(self.obj.BaselineDimensions)

    def _through(self):
        base = self.obj.BaseFeature
        return base.Shape.BoundBox.DiagonalLength * 2 if base is not None else 1e4

    def _measure(self):
        """An element came in or went: the others keep their own lengths, measured from the face again."""
        from . import advends
        for rows_ in (self.near, self.far):
            if self._baseline():
                advends.measure_from_face(rows_, self._through())
            else:
                for row in rows_:
                    row["base"] = None

    def _baseline_toggled(self, on):
        if not on:
            self._settle(baseline=True)
        self._measure()
        self._write()

    def _settle(self, baseline=None):
        """Each element's own depth as the part gives it at the first hole position."""
        from . import advends
        if not advends.special(self.obj, self.near, self.far) and not baseline:
            return
        advends.want_depths(self.obj)
        try:
            base = self.obj.BaseFeature.Shape
            face, out = _near_face(self.obj)
            if face is not None:
                point = _points(self.obj, face)[0]
                top = point - out * out.dot(point - face.Surface.Position)
                advends.settle(self.obj, base, self.near, self.far, top, out, self._through(), baseline)
        except Exception as error:      # the build says why on the page
            App.Console.PrintLog("FreeCAD: advanced hole depths: %s\n" % (error,))

    def _edit(self, what):
        if getattr(self, "_filling", False):
            return
        row = self.active_element()
        if row is None:
            return
        from . import advends
        before = (row["type"], row["amount"], row["end"])
        old = dict(row)
        if what == "type":
            row["type"] = self.e_type.currentData()
            row["standard"], row["size"], row["custom"] = None, "", False
            if row["type"] == "Countersink":
                row["amount"], row["end"] = 90.0, None
            elif row["amount"] is not None and row["amount"] > 60:
                row["amount"] = 5.0
        elif what == "standard":
            standard = self.e_standard.currentData()
            if standard == CUSTOM:
                row["standard"], row["size"], row["custom"] = None, "", False
            else:
                choices = sizes(row["type"], standard)
                if choices:
                    keep = row["size"] if row["size"] in choices else choices[min(len(choices) // 2, len(choices) - 1)]
                    row.update(with_size(row, standard, keep))
        elif what == "size" and row["standard"]:
            if self.e_size.currentText():
                row.update(with_size(row, row["standard"], self.e_size.currentText()))
        elif what == "fit":
            row["fit"] = self.e_fit.currentData()
            if row["standard"] and row["size"]:
                row.update(with_size(row, row["standard"], row["size"]))
        elif what == "custom":
            if self.e_custom.isChecked():
                row["custom"] = True
            elif row["standard"] and row["size"]:
                row.update(with_size(row, row["standard"], row["size"]), amount=row["amount"])
        elif what == "diameter":
            row["diameter"] = self.e_diameter.value()
        elif what == "end":
            self._set_end(row, self.e_end.currentData())
        elif what == "offset":
            row["offset"] = self.e_offset.value()
        elif what == "reverse":
            row["reverse"] = self.e_reverse.isChecked()
        elif what == "amount":
            if self._baseline() and self.e_amount is self.e_depth:
                row["base"] = self.e_amount.value()
            else:
                row["amount"] = self.e_amount.value()
        if row != old:
            renew(row)
        if self._baseline() and what != "amount" and (row["type"], row["amount"], row["end"]) != before:
            stack = self._stack(self.side)      # its depth is new; the elements after it keep theirs from the face
            blind = row["type"] != "Countersink" and advends.end_of(row) == advends.BLIND
            row["base"] = advends.before(stack, self.current, self._through()) + row["amount"] if blind else None
        self._write()

    def _set_end(self, row, end):
        from . import advends
        if row["amount"] is not None:
            row["blind_depth"] = row["amount"]
        if end == advends.THROUGH:
            row["end"], row["amount"] = None, None
            return
        # The shared spin box may still show another element's depth or countersink angle.
        row["amount"] = row.get("blind_depth", 5.0)
        row["end"] = None if end == advends.BLIND else end
        if end not in advends.NEED_REF:
            return
        if not row["ref"]:
            row["ref"] = advends.free_ref(self.obj, self.near, self.far)
        else:
            picked = advends.target(self.obj, row["ref"])
            if picked and picked[1].startswith("Vertex") != (end == advends.VERTEX):
                setattr(self.obj, row["ref"], [])       # a vertex is not a face, nor the other way

    def _take_dimensions(self):
        # These custom rows are outside simplefeature.Panel.widgets.
        # The green check can arrive before Qt moves keyboard focus.
        for box in (self.e_diameter, self.e_offset, self.e_amount):
            if box.isHidden() or not box.isEnabled():
                continue
            if not box._valid_entry():
                box.setFocus()
                box.selectAll()
                return False
            if box._typed_size or box.lineEdit().isModified():
                box.interpretText()
        return True

    def accept(self):
        if not self._take_dimensions():
            return False
        from . import advends
        self._settle()
        elements = text(self.near, self.far)
        if elements != self.obj.Elements:
            self._write()
        advends.drop_unused(self.obj, self.near, self.far)
        if not super().accept():
            return False
        if self.session is not None:
            self.session.done()
        return True

    def _fw_before_commit(self):
        from . import advpositions
        obj = self.obj
        if advpositions.enabled() and obj.Positions is None and getattr(obj, "PositionPoints", None):
            advpositions.make_sketch(obj)
            obj.Document.recompute()
        return super()._fw_before_commit()

    def reject(self):
        if self.session is None:
            return super().reject()
        # Positions was open on the way: everything since the page opened first goes, not only the step of this page
        self._drop_observer()
        self._close()
        self.session.cancel()
        return True

    def leave(self):
        """The Positions tab: this page goes, the hole stays."""
        doc = self.obj.Document
        if doc.HasPendingTransaction:
            doc.commitTransaction()
        sf._made.discard((doc.Name, self.obj.Name))
        self._drop_observer()
        self._close()

    # ---- the stored text
    def _write(self):
        self._settle()
        order = [id(row) for row in self.near + self.far]
        if order != self._order:
            from . import advcallout
            advcallout.moved(self.obj, self._order, order)
            self._order = order
        elements = text(self.near, self.far)
        if elements != self.obj.Elements:       # an older hole keeps its shape until it is changed
            self.obj.Mouth = self.obj.Walls = True
        self.obj.Elements = elements
        self.widgets["Elements"].blockSignals(True)
        self.widgets["Elements"].setPlainText(self.obj.Elements)
        self.widgets["Elements"].blockSignals(False)
        self._fill()
        self.obj.Document.recompute()
        self._preview()
        self._show()
        if getattr(self, "callout_buttons", None):
            from . import advcallout
            advcallout.sync(self)

    def _element_units(self, active=None, display=None, precision=None):
        from . import pmlength
        owner = self.obj.Document
        unit = display if owner is active and display else pmlength.unit(owner)
        return (unit, pmlength._places(owner, "length", precision),
                pmlength._places(owner, "angle", precision))

    def _refresh_element_units(self, active=None, display=None, precision=None):
        settings = self._element_units(active, display, precision)
        if settings == getattr(self, "_list_units", None):
            return
        for side, (lst, *_rest) in self.lists_ui.items():
            for i, row in enumerate(self._stack(side)):
                item = lst.item(i)
                if item is not None:
                    label = _row_text(row, settings, self._baseline())
                    item.setText(label)
                    item.setToolTip(label)
        self._list_units = settings

    def _fill(self):
        self._list_units = self._element_units()
        self._filling = True
        try:
            for side in ("near", "far"):
                lst, add, delete, holder = self.lists_ui[side]
                lst.clear()
                for r in self._stack(side):
                    label = _row_text(r, self._list_units, self._baseline())
                    item = QtWidgets.QListWidgetItem(label)
                    item.setToolTip(label)
                    lst.addItem(item)
                if side == "far":
                    on = self.far_on.isChecked()
                    lst.setVisible(on)
                    holder.setVisible(on)
            lst = self.lists_ui[self.side][0]
            if 0 <= self.current < lst.count():
                lst.setCurrentRow(self.current)
        finally:
            self._filling = False
        self._show_spec()


def _row_text(row, settings, baseline=False):
    from . import pmlength
    from .filletpm import _LengthSpin
    (symbol, factor), places, degrees = settings

    def length(value):
        return _LengthSpin.text_of(value, (factor, symbol), places=places)

    if row["type"] == "Countersink":
        angle = row["amount"] if row["amount"] is not None else 90.0
        end = pmlength._shown(angle, degrees) + "deg"
    elif row.get("end"):
        end = tr(row["end"])
    else:
        depth = row["base"] if baseline and row.get("base") is not None else row["amount"]
        end = tr("Through All") if row["amount"] is None else (tr("%s deep") % length(depth)).replace(" ", "\u00a0")
    size = ("%s %s" % (row["standard"], row["size"])) if row["standard"] else "\u00d8" + length(row["diameter"])
    if row["standard"] and row.get("custom"):
        size += " \u00d8" + length(row["diameter"])
    return "%s  %s  %s" % (tr(row["type"]), size, end)


ADVANCED_HOLE = sf.Spec(
    "SWStyle_AdvancedHole", "Advanced Hole", "Advanced Hole",
    "A hole made of a stack of elements (counterbore, countersink, straight, tapered) from both sides.",
    "FEATURES_ADVANCED_HOLE", "PartDesign_Hole",
    [Field("Face", "pick", "Near side face", what=("Face",), box="Near Side"),
     Field("BaselineDimensions", "bool", "Use baseline dimensions", False, box="Near Side",
           tip="Measure the depth of every element from the face of its side, not from the element before it"),
     Field("Elements", "text", "Elements (near side first; a line 'far' starts the far side)", DEFAULT,
           box="Near Side",
           tip="One per line: Counterbore D depth / Countersink D angle / Straight D depth|through / "
               "Tapered D depth taper=16"),
     Field("Positions", "pick", "Hole positions (click on the face, or a sketch with points)", what="Feature", box="Positions",
           optional=True),
     Field("Mouth", "bool", "Open at the far face", True, legacy=False, shown=lambda *args: False,
           tip="Where the hole comes out in a bore: the far side elements are open up to the face"),
     Field("Walls", "bool", "Keep the walls beside the face", True, legacy=False, shown=lambda *args: False,
           tip="On the floor of a pocket the hole starts exactly at the face, with no groove in the wall beside it")],
    _advanced_hole, subtractive=True, first_pick="Face", panel=Panel if QtWidgets is not None else None)
ADVANCED_HOLE.absorbs = ("Positions",)      # under the hole in the tree
next(f for f in ADVANCED_HOLE.fields if f.name == "Positions").kinds = ("Sketcher::",)     # a boss has no points
ADVANCED_HOLE.need = pickwait.message       # OK says which element still waits for its end


class Command(sf.Command):
    def Activated(self):
        from . import advpositions
        advpositions.note_selection()
        super().Activated()


def register():
    try:
        from . import advcallout               # advcallout-050: drawing callouts (switch)
        advcallout.extend(ADVANCED_HOLE)
    except Exception as _fw_err:
        App.Console.PrintLog("FreeCAD advancedhole.py:advcallout: %s\n" % (_fw_err,))
    sf.register(ADVANCED_HOLE, Command)
