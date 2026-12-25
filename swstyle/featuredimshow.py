# SPDX-License-Identifier: LGPL-2.1-or-later
"""A feature's dimensions in the graphics area, as SolidWorks shows them.

- Double-click a face of the part (or a feature or sketch in the FeatureManager tree): the
  dimensions of the feature that made it are shown: its sketch's dimensions and its own (depth,
  angle, radius, distance, thickness). A click in empty space or Esc takes them away. FreeCAD
  would open the feature for editing on a double-click; SolidWorks edits with Edit Feature.
- Double-click a shown dimension (or one shown by Annotations > Show Feature Dimensions): the
  Modify box opens on it; its rebuild button and the check rebuild the part.
- Colours are the Options colour scheme's: Dimensions, Imported (Driving) for the dimensions
  that drive the model, Dimensions, Non Imported (Driven) for reference dimensions, which are
  shown but cannot be changed.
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

from . import viewpixel
import math
import time  # pkg443

import re

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets

from . import bossthrough, events, paths

PARAM = "DoubleClickShowsDimensions"
NODE = "FWShownFeatureDims"
SKETCH = "Sketcher::SketchObject"
DATUMS = ("Distance", "DistanceX", "DistanceY", "Radius", "Diameter", "Angle")
# a feature's own dimensions: (property, kind, label prefix)
OWN = (("Length", "Distance", ""), ("Length2", "Distance", ""), ("Angle", "Angle", ""),
       ("Angle2", "Angle", ""), ("Radius", "Radius", "R"), ("Size", "Distance", ""),
       ("Size2", "Distance", ""), ("Value", "Distance", ""), ("Offset", "Distance", ""),
       ("Height", "Distance", ""), ("Pitch", "Distance", ""), ("Spacing1", "Distance", ""), ("Spacing2", "Distance", ""))
# a pattern's numbers of instances: whole numbers, shown and changed like its spacing
COUNTS = ("Count1", "Count", "Occurrences", "Count2", "Occurrences2")
_HIDDEN_LENGTH = ("ThroughAll", "UpToFirst", "UpToFace", "UpToShape", "UpToLast")


def enabled():
    return paths.params().GetBool(PARAM, True)


def _color(key, default):
    try:
        u = App.ParamGet("User parameter:BaseApp/Preferences/View").GetUnsigned(key, 0)
    except Exception:
        u = 0
    if not u:
        return default
    return (((u >> 24) & 255) / 255.0, ((u >> 16) & 255) / 255.0, ((u >> 8) & 255) / 255.0)


DEPTH_OUTSIDE = "DepthDimOutside"   # dimlook r1, Mod/FreeWorks: a box's depth beside the part (SolidWorks)


def depth_outside():
    try:
        return paths.params().GetBool(DEPTH_OUTSIDE, True)
    except Exception:
        return True


def driving_color():
    return _color("ConstrainedDimColor", (0.0, 0.0, 0.0))


def driven_color():
    return _color("NonDrivingConstrDimColor", (0.5, 0.5, 0.5))


# ------------------------------------------------------------------ what a feature's dimensions are
class Dim:
    def __init__(self, obj, text, point, driving, index=None, prop=None, kind="Distance"):
        self.obj, self.text, self.point, self.driving = obj, text, point, driving
        self.index, self.prop, self.kind = index, prop, kind

    def __repr__(self):
        return "Dim(%s %s %s)" % (self.obj.Label, self.prop if self.prop else self.index, self.text)


def profile_sketches(feature):
    out = []
    for prop in ("Profile", "Sections", "Spine"):
        value = getattr(feature, prop, None)
        if value is None:
            continue
        links = value if isinstance(value, list) else [value]
        for link in links:
            obj = link[0] if isinstance(link, tuple) else link
            if getattr(obj, "TypeId", "") == SKETCH and obj not in out:
                out.append(obj)
    return out


def sketch_dims(sk):
    from . import featuredims
    doc = sk.Document
    pl = sk.getGlobalPlacement()
    out = []
    for i, c in enumerate(sk.Constraints):
        # a size that starts on a corner of the model (outside the sketch) shows as well: which end was picked first is no matter
        if c.Type not in DATUMS or c.First < 0 and c.Type not in ("DistanceX", "DistanceY") and \
                not (c.Type == "Distance" and c.FirstPos and c.Second >= 0):
            continue
        if c.InVirtualSpace:        # hidden, or a size a tool keeps for itself: not on the model either
            continue
        try:
            if c.Type in ("Distance", "DistanceX", "DistanceY") and c.Second >= 0 and c.Second != c.First:
                a = featuredims._geo_point(sk, c.First, c.FirstPos)
                b = featuredims._geo_point(sk, c.Second, c.SecondPos)
                p = (a + b) * 0.5 if a is not None and b is not None else a or b
            elif c.Type in ("Distance", "DistanceX", "DistanceY") and c.FirstPos and c.Second >= 0:
                p = featuredims._geo_point(sk, c.First, c.FirstPos)
            else:
                p = featuredims._geo_point(sk, c.First, 0)
        except Exception:
            p = None
        if p is None:
            continue
        p = featuredims._off(sk, p)
        out.append(Dim(sk, featuredims._styled(doc, sk, i, c), pl.multVec(p), bool(getattr(c, "Driving", True)),
                       index=i, kind=c.Type))
    return out


def _body_frame(feature):
    """Where the body (and the parts round it) stands: a feature's shape is in the body's coordinates."""
    return feature.getGlobalPlacement().multiply(feature.Placement.inverse())


def _pattern_line(link):
    """(point, unit direction), in the body's coordinates, of a pattern's direction or axis."""
    from . import patterns
    obj, subs = link[0] if isinstance(link, list) else link
    sub = subs[0] if isinstance(subs, (list, tuple)) and subs else (subs or "")
    if obj.TypeId == SKETCH and sub in ("H_Axis", "V_Axis", "N_Axis"):
        unit = App.Vector(*[1.0 if sub == n else 0.0 for n in ("H_Axis", "V_Axis", "N_Axis")])
        return obj.Placement.Base, obj.Placement.Rotation.multVec(unit)
    try:
        return patterns.axis_of(obj, sub)
    except RuntimeError:
        return App.Vector(), patterns.direction_of(obj, sub)       # a flat face: its normal, from anywhere


def _is_pattern(feature):
    """FreeCAD's own pattern, or FreeWorks' Linear, Circular, Curve Driven or Fill Pattern."""
    props = feature.PropertiesList
    return "Originals" in props or "Count1" in props or "Count" in props and "Curve" in props or "LoopSpacing" in props


def _pattern_step(feature, prop):
    """The seed's centre and how far its first copy is, as a function of the way there (0 the seed, 1 the copy). None
    when nothing says where the copy goes."""
    second = prop.endswith("2")
    if "LoopSpacing" in feature.PropertiesList:
        from . import patterns
        return patterns.fill_sizes(feature).get(prop)
    if "Originals" not in feature.PropertiesList:
        from . import patterns
        centre, one, two = patterns.next_to_seed(feature)
        copy = two if second else one
        if copy is None:
            return None
        centre = _on_profile(feature, centre)
        return lambda t: App.Placement().sclerp(copy, t).multVec(centre)
    # FreeCAD's own: the overall size, or the spacing
    count = max(int(getattr(feature, "Occurrences2" if second else "Occurrences", 1)), 1)
    size = "Angle" if "Axis" in feature.PropertiesList else "Length2" if second else "Length"
    if str(getattr(feature, "Mode2" if second else "Mode", "")) == "Spacing":
        step = getattr(feature, "Offset2" if second else "Offset").Value
    else:
        total = getattr(feature, size).Value
        step = total / (count if size == "Angle" and abs(abs(total) - 360.0) < 1e-6 else max(count - 1, 1))
    return lambda t: _along(feature, second, step * t)


def _on_profile(feature, centre):
    """The seed's centre on its sketch plane, where that is at the part: on the face a hole starts from, not halfway
    down the hole."""
    seeds = getattr(feature, "Originals", None) or getattr(feature, "Features", None) or ()
    sketches = profile_sketches(seeds[0]) if len(seeds) == 1 else ()
    base = getattr(feature, "BaseFeature", None)
    if len(sketches) != 1 or base is None:
        return centre
    at = sketches[0].Placement
    normal = at.Rotation.multVec(App.Vector(0, 0, 1))
    point = centre - normal * (centre - at.Base).dot(normal)
    box = base.Shape.BoundBox
    box.enlarge(1e-3 + box.DiagonalLength * .05)
    return point if box.isInside(point) else centre


def _along(feature, second, value):
    """The seed's centre carried value (mm or degrees) along a pattern's direction or round its axis."""
    from . import patterns
    seeds = getattr(feature, "Originals", None) or getattr(feature, "Features", None)
    if not seeds:
        return None
    seed = getattr(seeds[0], "AddSubShape", None)
    seed = seed if seed is not None and not seed.isNull() else seeds[0].Shape
    centre = seed.BoundBox.Center
    base = getattr(feature, "BaseFeature", None)
    if base is not None:
        centre = patterns.seen_center([seed], base.Shape, centre)      # a cut through all runs far past the part
    centre = _on_profile(feature, centre)
    if any(getattr(feature, n, False) for n in ("Reversed" + "2" * second, "Reverse2" if second else "Reverse1")):
        value = -value
    if getattr(feature, "Axis", None):
        point, unit = _pattern_line(feature.Axis)
        return point + App.Rotation(unit, value).multVec(centre - point)
    link = getattr(feature, "Direction2" if second else "Direction", None) or getattr(feature, "Direction1", None)
    return centre + _pattern_line(link)[1] * value


def _pattern_point(feature, prop):
    """A pattern's spacing half way to the first copy, as SolidWorks places it, and the number of instances at that copy.
    None when it is no pattern."""
    if not _is_pattern(feature):
        return None
    second = prop.endswith("2")
    count = prop in COUNTS
    try:
        way = _pattern_step(feature, prop)
        if way is not None:
            return way(1.0 if count else 0.5)
    except Exception as _fw_err:
        _fw_log("featuredimshow.py:pattern step", _fw_err)
    # one instance only, or a pattern with an error: along the direction by the value itself
    return _along(feature, second, 0.0 if count else getattr(feature, prop).Value / 2.0)


def _own_point(feature, prop, k):
    """Where a feature's own dimension stands: out along a depth, at a fillet's first edge."""
    try:
        if prop in ("Radius", "Size", "Size2") and getattr(feature, "Base", None):
            base, subs = feature.Base
            edge = base.Shape.getElement(subs[0])
            return _body_frame(feature).multVec(edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2.0))
        sks = profile_sketches(feature)
        if sks:
            sk = sks[0]
            # The shape already contains the sketch attachment. Only the
            # enclosing Body and Parts are missing from its bounding box.
            location = sk.getGlobalPlacement()
            frame = location.multiply(sk.Placement.inverse())
            centre = frame.multVec(sk.Shape.BoundBox.Center)
            n = location.Rotation.multVec(App.Vector(0, 0, 1))
            if (feature.TypeId == "PartDesign::Pocket") != bool(getattr(feature, "Reversed", False)):
                n = n * -1
            if prop in ("Length", "Length2"):
                depth = getattr(feature, prop).Value
                if prop == "Length2":
                    n, depth = n * -1, depth
                if getattr(feature, "Midplane", False) or str(getattr(feature, "SideType", "")) == "Symmetric":
                    depth /= 2.0
                return centre + n * (depth / 2.0)
            bb = sk.Shape.BoundBox
            return frame.multVec(App.Vector(bb.XMax, bb.YMax, bb.ZMax)) + n * 2.0 * (k + 1)
        try:
            at = _pattern_point(feature, prop)
        except Exception as _fw_err:
            _fw_log("featuredimshow.py:pattern dimension", _fw_err)
            at = None
        if at is None:
            if feature.Shape.isNull():
                return None         # rolled back: not built yet
            bb = feature.Shape.BoundBox
            at = App.Vector(bb.XMax, bb.YMax, bb.ZMax + 2.0 * k)
        return _body_frame(feature).multVec(at)
    except Exception:
        return None


_TAP_FIELDS = {"Depth": "depth", "Diameter": "tap_diameter",
               "DrillPointAngle": "tap_angle", "ThreadDepth": "tdepth"}


_SINK_FIELDS = {"Diameter": "bore_dia", "HoleCutDiameter": "cdia",
                "HoleCutCountersinkAngle": "cangle"}


_BORE_FIELDS = {"Diameter": "bore_dia", "HoleCutDiameter": "cdia", "HoleCutDepth": "cdepth"}


def _cut_fields(hole):
    return _BORE_FIELDS if hole.HoleCutType == "Counterbore" else _SINK_FIELDS


def _through_depth(hole, start, down):
    """Through All ignores Hole.Depth. Measure the stock along the picked axis."""
    from . import holeends
    frame = hole.getGlobalPlacement().multiply(hole.Placement.inverse()).inverse()
    shape = hole.BaseFeature.Shape
    origin = frame.multVec(start)
    axis = frame.Rotation.multVec(down)
    # A flat plate often ends at its exact outer extent. Use that bound
    # only if the drill ray actually touches stock there. Pockets, steps
    # and sloping faces still require the individual intersection.
    if shape.countElement("Face") <= 32:
        box = shape.optimalBoundingBox(False, False)
        corner = App.Vector(box.XMax if axis.x > 0 else box.XMin,
                            box.YMax if axis.y > 0 else box.YMin,
                            box.ZMax if axis.z > 0 else box.ZMin)
        reach = (corner - origin).dot(axis)
        if reach > 1.e-6 and shape.isInside(origin + axis * reach, 1.e-7, True):
            return reach
    hits = holeends._surface_hits(shape, origin, axis)
    return max(hits, default=None)


def _plain_bore(hole, spec):
    """A drilled hole with no thread and no head: a Hole Wizard Hole, or FreeCAD's own hole with its own diameter."""
    if hole.Threaded or str(hole.HoleCutType) != "None":
        return False
    if spec:
        return spec.get("kind") == "Hole"
    return str(hole.ThreadType) == "None" and "ReadOnly" not in hole.getEditorMode("Diameter")


def _hole_dims(hole):
    """A blind straight tap, a plain drilled hole or a supported ANSI Inch through cut."""
    from . import holespec, featuredims
    spec = holespec.stored(hole)
    plain = _plain_bore(hole, spec)
    if not spec and not plain:
        return []
    through = not plain and (holespec._custom_bore(spec) and spec.get("end") == "Through All"
               and hole.DepthType == "ThroughAll" and hole.HoleCutType == spec["kind"]
               and not spec.get("clearance"))
    if not through and not plain and (spec.get("kind") != "Straight Tap" or spec.get("end") != "Blind"
                     or hole.DepthType != "Dimension" or not hole.Threaded or hole.ModelThread):
        return []
    sk = profile_sketches(hole)[0]
    # Native holes use point and circle centres, not all sketch
    # endpoints. Avoid the all-pairs position scan on larger patterns.
    points = [App.Vector(g.X, g.Y, 0) if type(g).__name__ == "Point" else g.Center
              for g in sk.Geometry if type(g).__name__ in ("Point", "Circle")]
    if not points:
        return []
    pl = sk.getGlobalPlacement()
    start = pl.multVec(points[0])
    if len(points) > 1:
        picks = Gui.Selection.getSelectionEx()
        if len(picks) == 1 and picks[0].PickedPoints:
            click = App.Vector(picks[0].PickedPoints[0])
            if click.Length < 1.e-8 and picks[0].SubElementNames:
                source = picks[0].Object
                face = source.Shape.getElement(picks[0].SubElementNames[0])
                frame = source.getGlobalPlacement().multiply(source.Placement.inverse())
                click = frame.multVec(face.CenterOfMass)
            if click.Length > 1.e-8:
                start = min((pl.multVec(p) for p in points), key=lambda p: (p - click).Length)
    down = pl.Rotation.multVec(App.Vector(0, 0, 1 if hole.Reversed else -1))
    across = pl.Rotation.multVec(App.Vector(0, 1, 0))
    result = []
    if through:
        depth = _through_depth(hole, start, down)
        if depth is not None:
            text = featuredims._styled_value(hole.Document, depth, "Distance", "%g mm" % depth)
            d = Dim(hole, text, start, False, prop="Depth")
            d.tap = (start, down, across)
            d.stock_depth = depth
            result.append(d)
    blind = hole.DepthType == "Dimension"
    reach = _through_depth(hole, start, down) if plain and not blind else None
    fields = ("Depth", "Diameter")[not blind:] if plain else _cut_fields(hole) if through else _TAP_FIELDS
    for prop in fields:
        if prop == "DrillPointAngle" and str(hole.DrillPoint) != "Angled":
            continue
        if prop == "Diameter" and holespec.thread_removed(spec or {}):
            continue                    # the thread's own: its size is chosen on the page
        if prop == "ThreadDepth" and str(hole.ThreadDepthType) != "Dimension":
            continue
        amount = getattr(hole, prop)
        kind = "Angle" if prop.endswith("Angle") else "Distance"
        prefix = "Ø" if prop.endswith("Diameter") else ""
        text = featuredims._styled_value(hole.Document, amount.Value, kind, amount.UserString, prefix)
        d = Dim(hole, text, start, True, prop=prop, kind=kind)
        d.tap = (start, down, across)
        if through:
            d.stock_depth = depth
        if reach:
            d.reach = reach
        result.append(d)
    return result


def _axial_leader(d, view, start, unit):
    """Looking into a bore, the angle, depths and diameters would coincide."""
    right = (view.getPoint(100, 0) - view.getPoint(0, 0)).normalize()
    up = (view.getPoint(0, 100) - view.getPoint(0, 0)).normalize()
    left = d.prop in ("Depth", "HoleCutDiameter", "ThreadDepth")
    high = d.prop in ("HoleCutDiameter", "ThreadDepth", "HoleCutDepth") or d.kind == "Angle"
    side = -right if left else right
    ray = (side + (up if high else -up)).normalize()
    bore = d.obj.Diameter.Value * .5
    outer = d.obj.HoleCutDiameter.Value * .5 if hasattr(d, "stock_depth") else bore
    point = start + ray * (outer if high else bore)
    bend = start + ray * (outer + 49 * unit)
    foot = bend + side * (25 * unit)
    d.point = foot + side * (35 * unit)
    wing = (side - (up if high else -up)) * (1.4 * unit)
    base = point + ray * (8 * unit)
    return [[point, bend, foot], [base + wing, point, base - wing]]


def _hole_marks(coin, sep, d, view):
    """Place each measurement in the hole section or use an axial leader."""
    from . import holetipdepth
    hole = d.obj
    start, down, across = d.tap
    ratio = view.graphicsView().viewport().devicePixelRatioF()
    unit = (view.getPoint(0, 0) - view.getPoint(100, 0)).Length * ratio / 100.
    look = view.getViewDirection()
    axial = abs(down.dot(look)) > .88
    if not axial and abs(across.cross(down).dot(look)) < .35:
        # A front projection through the default section hides both rims.
        across = look.cross(down).normalize()
        d.tap = (start, down, across)
    radius = hole.Diameter.Value * .5
    reach = getattr(d, "reach", None)       # a plain hole right through: to the far side
    point = holetipdepth.tip_length(hole) if str(hole.DrillPoint) == "Angled" and not reach else 0.
    depth = reach or hole.Depth.Value
    sink = hasattr(d, "stock_depth")
    if sink:
        head = hole.HoleCutDiameter.Value * .5
        angle = hole.HoleCutCountersinkAngle.Value
        if hole.HoleCutType == "Countersink":
            tip = start + down * (head / math.tan(math.radians(angle / 2.)))
        bottom = shoulder = start + down * (d.stock_depth or 0.)
    else:
        angle = hole.DrillPointAngle.Value
        bottom = start + down * depth
        tip = bottom if hole.DrillForDepth else bottom + down * point
        shoulder = tip - down * point
    side = across * radius
    lines = []
    def heads(a, b, v):
        length = min((b - a).Length * .28, 8 * unit)
        for p, q in ((a, b), (b, a)):
            base = p + (q - p).normalize() * length
            wing = v * (length * .22)
            lines.append([base + wing, p, base - wing])
    if axial:
        lines = _axial_leader(d, view, start, unit)
    elif d.prop.endswith("Angle"):
        half = math.radians(angle / 2.)
        r = max(radius * 6., 202 * unit)
        if sink:
            r = max(r, min(345 * unit, 3. * head / math.sin(half)), (tip - start).Length + 183 * unit)
        arc = [tip + (across * math.sin(t) - down * math.cos(t)) * r
               for t in (half * (i / 24. - 1.) for i in range(49))]
        lines.extend(([arc[0], tip, arc[-1]], arc))
        for i, k in ((0, 1), (-1, -2)):
            w = (arc[i] - tip).normalize() * (unit * 1.5)
            lines.append([arc[k] + w, arc[i], arc[k] - w])
        d.point = arc[24] - down * (9 * unit)
    elif d.prop == "HoleCutDiameter":
        rim = across * head
        end = start - down * (90 * unit)
        a, b = end - rim, end + rim
        lines.append([start - rim, a, b, start + rim])
        heads(a, b, down)
        d.point = end - down * (22 * unit)
    elif d.prop == "Diameter":
        end = shoulder + down * max(radius * 2.5, 102 * unit if sink else 118 * unit)
        a, b = end - side, end + side
        lines.append([shoulder - side, a, b, shoulder + side])
        heads(a, b, down)
        lines.append([a, a - across * (23 * unit)])
        d.point = a - across * (51 * unit)
    else:
        if d.prop == "HoleCutDepth":
            end = start + down * hole.HoleCutDepth.Value
            shift = -across * (head + 69 * unit)
        elif d.prop == "ThreadDepth":
            end = start + down * hole.ThreadDepth.Value
            shift = -across * radius
        else:
            end = bottom
            shift = -across * max(radius * 5., unit * (273 if sink else 213))
        a, b = start + shift, end + shift
        lines.append([start, a, b, end])
        heads(a, b, across)
        d.point = (a + b) * .5 - across * (24 * unit)
    points = [tuple(p) for path in lines for p in path]
    coords = coin.SoCoordinate3()
    coords.point.setValues(0, len(points), points)
    stroke = coin.SoLineSet()
    stroke.setName(("FWSink" if sink else "FWTap") + d.prop)
    stroke.numVertices.setValues(0, len(lines), [len(line) for line in lines])
    font = coin.SoFont()
    font.name = "Arial"
    font.size = 14 * ratio
    for node in (coords, stroke, font):
        sep.addChild(node)


def _pattern_uses(feature, prop):
    """The pattern is made from this value (the other one of overall length and spacing is worked out from it)."""
    if "ReadOnly" in feature.getEditorMode(prop):
        return False
    if "Curve" in feature.PropertiesList or "LoopSpacing" in feature.PropertiesList or prop.startswith("Count"):
        from . import simplefeature
        spec = simplefeature.SPECS.get(getattr(feature, "SWStyleKind", ""))
        field = next((f for f in getattr(spec, "fields", ()) if f.name == prop), None)
        if field is None or field.shown is not None and not field.shown(feature):
            return False            # as its page: only what the pattern is made from
        return not prop.endswith("2") or bool(feature.UseDirection2)
    if "Count1" not in feature.PropertiesList:      # FreeCAD's own pattern
        return not prop.endswith("2") or bool(getattr(feature, "Direction2", None)) and int(getattr(feature, "Occurrences2", 1)) > 1
    if prop.endswith("2") and (not getattr(feature, "UseDirection2", False) or getattr(feature, "Symmetric", False)):
        return False
    if prop.startswith("Spacing"):
        from . import patterns
        return patterns._spacing_shown(int(prop[-1]))(feature)
    return True


def _on_page(feature, prop):
    """False for a value of a FreeWorks feature that its page doesn't show now."""
    from . import simplefeature
    spec = simplefeature.SPECS.get(getattr(feature, "SWStyleKind", ""))
    field = next((f for f in getattr(spec, "fields", ()) if f.name == prop), None)
    return field is None or field.shown is None or bool(field.shown(feature))


def own_dims(feature):
    from . import featuredims
    out = []
    if feature.TypeId == SKETCH or not feature.isDerivedFrom("PartDesign::Feature"):
        return out
    if feature.TypeId == "PartDesign::Hole":
        try:
            return _hole_dims(feature)
        except Exception as error:
            _fw_log("featuredimshow.tap", error)
    k = 0
    pattern = _is_pattern(feature)
    for prop, kind, prefix in OWN + (("Spacing", "Distance", ""), ("LoopSpacing", "Distance", "")) * pattern:
        if prop not in feature.PropertiesList:
            continue
        if pattern:
            if not _pattern_uses(feature, prop):
                continue
            if feature.getTypeIdOfProperty(prop) == "App::PropertyAngle":
                kind = "Angle"
        elif not _on_page(feature, prop):
            continue
        try:
            value = getattr(feature, prop)
        except Exception:
            continue
        if not hasattr(value, "Value") or not hasattr(value, "UserString"):
            continue
        if prop == "Length" and (getattr(feature, "Type", "") in _HIDDEN_LENGTH or getattr(feature, "SWUpToNext", False)):
            continue
        if bossthrough.owns(feature, prop) or prop == "Length2" and getattr(feature, "SWUpToNext2", False):
            continue
        if prop == "Length2" and str(getattr(feature, "Type", "")).lstrip("?") != "TwoLengths" and not (
                str(getattr(feature, "SideType", "")) == "Two sides" and str(getattr(feature, "Type2", "")) == "Length"
                and not getattr(feature, "FwNextBody2", "")):           # (Up To Next: the depth is worked out)
            continue
        if prop == "Angle2" and feature.TypeId in ("PartDesign::Revolution", "PartDesign::Groove"):
            from . import revside      # FreeCAD 26.3: two sides are SideType, not Type "TwoAngles"
            if not revside.angle2_used(feature):
                continue
        elif prop == "Angle2" and not pattern and getattr(feature, "Type", "") != "TwoAngles":
            continue
        if feature.TypeId == "PartDesign::Chamfer":
            # FreeCAD retains inactive values when switching chamfer
            # types. They are not model dimensions or Modify targets.
            if prop == "Angle" and feature.ChamferType != "Distance and Angle":
                continue
            if prop == "Size2" and feature.ChamferType != "Two distances":
                continue
        elif prop == "Size2" and getattr(feature, "ChamferType", "") == "Equal distance":
            continue
        if prop == "Offset" and abs(value.Value) < 1e-9:
            continue
        mode = feature.getEditorMode(prop) or ()
        if "Hidden" in mode:
            continue
        if feature.TypeId in ("PartDesign::LinearPattern", "PartDesign::PolarPattern"):
            if "ReadOnly" in mode:
                continue        # total size or spacing: FreeCAD keeps the one that is not in use, read-only
            if prop == "Offset" and feature.TypeId == "PartDesign::PolarPattern":
                kind = "Angle"
        p = _own_point(feature, prop, k)
        if p is None:
            continue
        number = value.Value
        text = featuredims._styled_value(feature.Document, number, kind, value.UserString, prefix)
        # one an equation or a linked value drives is a driving dimension still: it opens with its equation
        out.append(Dim(feature, text, p, True, prop=prop, kind=kind))
        k += 1
    for prop in COUNTS if pattern else ():
        if prop in feature.PropertiesList and _pattern_uses(feature, prop) and "Hidden" not in (feature.getEditorMode(prop) or ()):
            p = _own_point(feature, prop, k)
            if p is not None:
                out.append(Dim(feature, str(getattr(feature, prop)), p, True, prop=prop, kind="Count"))
                k += 1
    return out


def dims_of(feature):
    if feature is None:
        return []
    if feature.TypeId == SKETCH:
        return sketch_dims(feature)
    out = []
    for sk in profile_sketches(feature):
        out += sketch_dims(sk)
    return out + own_dims(feature)


def all_dims(doc):
    out = []
    for o in doc.Objects:
        if o.isDerivedFrom("PartDesign::Feature") and o.TypeId != "PartDesign::Body":
            out += dims_of(o)
    return out


# ------------------------------------------------------------------ which feature made a face
def _point_on(face):
    try:
        pts, tris = face.tessellate(0.5)
        if tris:
            a, b, c = (pts[i] for i in tris[0])
            return (a + b + c) * (1.0 / 3.0)
    except Exception as _fw_err:
        _fw_log("featuredimshow.py:215", _fw_err)
    return face.CenterOfMass


def _on(shape, p, tol=1e-4):
    """p lies on one of the shape's faces (not merely inside the solid)."""
    try:
        import Part
        if shape is None or shape.isNull() or not shape.Faces:
            return False
        return Part.Compound(shape.Faces).distToShape(Part.Vertex(p))[0] < tol
    except Exception:
        return False


def feature_of(obj, sub):
    """The feature of a body that made the picked face (SolidWorks' double-click target)."""
    if obj is None:
        return None
    body = obj if obj.TypeId == "PartDesign::Body" else None
    if body is None:
        try:
            body = obj.getParentGeoFeatureGroup()
        except Exception:
            body = None
    if body is None or body.TypeId != "PartDesign::Body":
        return obj if obj.isDerivedFrom("PartDesign::Feature") else None
    if sub and sub.startswith("Face"):
        # A tessellation triangle's centroid is off the surface of a
        # cylinder. Use the same provenance as Edit Feature when it
        # exists. Keep the old geometric search for unmapped documents.
        from . import contextbar
        source = body.Tip if obj is body else obj
        if contextbar._solid_feature(source):
            from . import patterndelete
            copier = patterndelete.copier_of(source, sub)
            if copier is not None and own_dims(copier):
                return copier           # a pattern's copy shows the pattern's spacing and count
            owner = contextbar.history_owner(source, sub)
            if owner is not None:
                return owner
    try:
        face = obj.Shape.getElement(sub) if sub else None
    except Exception:
        face = None
    if face is None:
        return obj if obj is not body else body.Tip
    p = _point_on(face)
    features = [f for f in body.Group if f.isDerivedFrom("PartDesign::Feature") and f.TypeId != "PartDesign::Body"]
    tip = body.Tip
    if tip in features:
        features = features[:features.index(tip) + 1]
    for f in features:
        base = getattr(f, "BaseFeature", None)
        if _on(f.Shape, p) and not (base is not None and _on(base.Shape, p)):
            return f
    return obj if obj is not body else tip


# ------------------------------------------------------------------ drawing
def _start(feature, normal):
    """From the sketch to where the extrusion along normal starts (From: Offset); None where a straight line beside it
    isn't known: it starts at a face, or goes along a picked direction."""
    axis = getattr(feature, "ReferenceAxis", None)
    if axis and axis[0] is not None and list(axis[1]) != ["N_Axis"]:
        return None
    start = str(getattr(feature, "StartType", "Profile plane"))
    if start == "Offset":
        return normal * float(feature.StartOffset)
    return App.Vector() if start == "Profile plane" else None


def _round_depth(feature, dim):
    """Dimension a straight circular boss outside the rim, in model space."""
    if feature.TypeId != "PartDesign::Pad" or dim.prop != "Length" or feature.Type != "Length":
        return None
    try:
        import Part
        if (str(getattr(feature, "SideType", "One side")) != "One side"
                or getattr(feature, "UseCustomVector", False) or abs(float(feature.TaperAngle.Value)) > 1e-7):
            return None
        sk, = profile_sketches(feature)
        if len(sk.Shape.Edges) != 1 or sk.GeometryCount != 1:
            return None
        g = sk.Geometry[0]
        if not isinstance(g, Part.Circle):
            return None
        pl = sk.getGlobalPlacement()
        radial = pl.Rotation.multVec(App.Vector(1, 0, 0))
        normal = pl.Rotation.multVec(App.Vector(0, 0, -1 if feature.Reversed else 1))
        start = _start(feature, normal)
        if start is None:
            return None
        a = pl.multVec(g.Center) + radial * g.Radius + start
        b = a + normal * feature.Length.Value
        offset = radial * (g.Radius * 0.30)
        return a, a + offset, b + offset, b
    except Exception as exc:
        _fw_log("featuredimshow.round_depth", exc)
        return None


def _rect_depth(feature, dim, view):
    """Anchor a straight rectangular boss depth at the rightmost profile corner."""
    if feature.TypeId != "PartDesign::Pad" or dim.prop != "Length" or feature.Type != "Length":
        return None
    try:
        if (str(getattr(feature, "SideType", "One side")) != "One side"
                or getattr(feature, "UseCustomVector", False) or abs(float(feature.TaperAngle.Value)) > 1e-7):
            return None
        profiles = profile_sketches(feature)
        if len(profiles) != 1:
            return None
        sk = profiles[0]
        shape = sk.Shape
        if shape.countElement("Edge") != 4 or shape.countElement("Wire") != 1:
            return None
        wire = shape.Wires[0]
        if not wire.isClosed() or any(e.Curve.TypeId != "Part::GeomLine" for e in wire.Edges):
            return None
        pl = sk.getGlobalPlacement()
        frame = pl.multiply(sk.Placement.inverse())
        pts = [frame.multVec(v.Point) for v in wire.OrderedVertexes]
        if len(pts) != 4:
            return None
        edges = [pts[i] - pts[i-1] for i in range(4)]
        span = min(e.Length for e in edges)
        if span < 1.e-6 or any(abs(e.dot(edges[i-1])) > 1e-6 * e.Length * edges[i-1].Length
                               for i, e in enumerate(edges)):
            return None
        normal = pl.Rotation.multVec(App.Vector(0, 0, -1 if feature.Reversed else 1))
        start = _start(feature, normal)
        if start is None:
            return None
        pts = [p + start for p in pts]
        xy = [viewpixel.on_screen(view, p) for p in pts]
        k = max(range(4), key=lambda i: xy[i])
        j = max(((k + 1) % 4, (k - 1) % 4), key=lambda i: xy[i][1])
        a = pts[k]
        b = a + normal * feature.Length.Value
        # When looking along the extrusion, retain the flat label.
        if abs(normal.dot(view.getViewDirection())) > .995:
            return None
        offset = (pts[j] - a).normalize() * (span * .125)
        if depth_outside():
            # SolidWorks (Instant3D on a picked face, shot 12): the extension lines carry on past the
            # corner, along the profile edge, so the depth sits beside the part, not on its face
            offset = -offset
        return a, a + offset, b + offset, b
    except Exception as exc:
        _fw_log("featuredimshow.rect_depth", exc)
        return None


def _pattern_marks(coin, sep, feature, dim, lines, view):
    """A pattern's spacing as a dimension from the seed to the first copy (an angle: the arc they stand on, the whole
    way round for a total angle), its number of instances as a figure at that copy. The sizes are the screen's."""
    ratio = view.graphicsView().viewport().devicePixelRatioF()
    pixel = (view.getPoint(0, 0) - view.getPoint(100, 0)).Length * .01 * ratio
    dim.point = _own_point(feature, dim.prop, 0)
    if dim.prop not in COUNTS:
        second = dim.prop.endswith("2")
        way = _pattern_step(feature, dim.prop)
        if way is None:
            return False
        frame = _body_frame(feature).multVec
        if dim.kind == "Angle":
            reach = 1.0
            own = "Occurrences" in feature.PropertiesList and dim.prop == "Angle"      # FreeCAD's own, by its overall angle
            if own or getattr(feature, "EqualSpacing2" if second else "EqualSpacing", False):
                count = int(getattr(feature, "Occurrences" if own else "Count2" if second else "Count1"))
                whole = abs(abs(getattr(feature, dim.prop).Value) - 360.0) < 1e-6
                reach = float(count if whole else max(count - 1, 1))
            line = [frame(way(reach * i / 48.0)) for i in range(49)]
            runs = [line]
        else:
            last = 1.0
            if dim.prop.startswith("Length"):       # FreeCAD's own pattern by its overall length
                last = float(max(int(getattr(feature, "Occurrences2" if second else "Occurrences")) - 1, 1))
            a, b = frame(way(0.0)), frame(way(last))
            side = (b - a).cross(view.getViewDirection())
            if (b - a).Length < 1e-7 or side.Length < 1e-3 * (b - a).Length:
                return False            # seen from its end
            side = side.normalize() * (34 * pixel)
            if side.dot(view.getCameraOrientation().multVec(App.Vector(0, 1, 0))) > 0:
                side = -side            # under the row, as a rule clear of what stands on the face
            line = [a + side, b + side]
            runs = [[a, a + side * 1.2], [b, b + side * 1.2], line]
            dim.point = (a + b) * .5 + side * 1.5
        for tip, back in ((line[0], line[1]), (line[-1], line[-2])):
            along = (back - tip).normalize()
            wing = along.cross(view.getViewDirection())
            if wing.Length > 1e-3:
                wing = wing.normalize() * (3 * pixel)
                runs.append([tip + along * (10 * pixel) + wing, tip, tip + along * (10 * pixel) - wing])
        style = coin.SoDrawStyle()
        style.lineWidth = ratio
        coords = coin.SoCoordinate3()
        coords.point.setValues(0, sum(map(len, runs)), [tuple(p) for run in runs for p in run])
        marks = coin.SoLineSet()
        marks.setName("FWPatternDimension")
        marks.numVertices.setValues(0, len(runs), [len(run) for run in runs])
        for node in (style, coords, marks):
            sep.addChild(node)
    at = coin.SoTranslation()
    at.translation = tuple(dim.point)
    font = coin.SoFont()
    font.name = "Arial"
    font.size = 14 * ratio
    text = coin.SoText2()
    text.justification = coin.SoText2.CENTER
    text.string.setValues(0, len(lines), lines)
    for node in (at, font, text):
        sep.addChild(node)
    return True


def _hole_text(coin, sep, dim, lines, view):
    """Keep the labels in the section plane when that plane faces us."""
    from . import featuredims
    if featuredims.flat_to_screen() or len(lines) != 1:
        return None
    _, down, across = dim.tap
    if dim.prop in ("Depth", "ThreadDepth", "HoleCutDepth"):
        right, up = -down, -across
    else:
        right, up = across, -down
    facing = right.cross(up).dot(view.getViewDirection())
    if abs(facing) < .35 or abs(down.dot(view.getViewDirection())) > .88:
        return None
    if facing > 0:
        right = -right
    ratio = view.graphicsView().viewport().devicePixelRatioF()
    size = (view.getPoint(0, 0) - view.getPoint(100, 0)).Length * ratio * .195
    return _plane_text(coin, sep, dim, lines[0], right, up, size)


def _rect_text(coin, sep, dim, lines, run, view):
    """Follow the depth line in the annotation plane, respecting flat text mode."""
    from . import featuredims, previewstyle
    if featuredims.flat_to_screen() or len(lines) != 1 or not lines[0].isascii():
        return None
    across, axis = run[1] - run[0], run[2] - run[1]
    size = previewstyle._text_size(dim.obj) or across.Length * .35
    up = across.normalize()
    right = axis.normalize()
    normal = right.cross(up)
    facing = normal.dot(view.getViewDirection())
    if abs(facing) < .25:
        return None
    if facing > 0:
        right = -right
    if depth_outside():
        # dimlook r1: the depth now sits outside the corner, so read the text the way SolidWorks
        # does: left to right on screen (bottom to top when the line stands upright), never mirrored
        try:
            p0 = viewpixel.on_screen(view, run[1])
            pr = viewpixel.on_screen(view, run[1] + right)
            dx, dy = pr[0] - p0[0], pr[1] - p0[1]          # screen y grows upwards here
            if dx < -1e-6 * (abs(dx) + abs(dy)) or (abs(dx) <= 0.05 * abs(dy) and dy < 0):
                right = -right
            if right.cross(up).dot(view.getViewDirection()) > 0:
                up = -up
        except Exception as exc:
            _fw_log("featuredimshow.rect_text", exc)
    dim.point += up * (size * .8)
    return _plane_text(coin, sep, dim, lines[0], right, up, size)


def _plane_text(coin, sep, dim, value, right, up, size):
    light = coin.SoLightModel()
    light.model = coin.SoLightModel.BASE_COLOR
    at = coin.SoTranslation()
    at.translation = tuple(dim.point)
    rot = coin.SoRotation()
    rot.rotation.setValue(*App.Rotation(right, up, right.cross(up), "XYZ").Q)
    font = coin.SoFont()
    font.name = "Arial"
    font.size = size
    text = coin.SoAsciiText()
    text.justification = coin.SoAsciiText.CENTER
    text.string.setValue(value)
    for node in (light, at, rot, font, text):
        sep.addChild(node)
    return text


def _placed(coin, sep, dim, lines, view, memo):
    """A sketch's dimension where it was placed: extension lines, arrowheads, and the text in the sketch's plane
    (flat to the screen by option, or when that plane is seen from its edge). False: it can't be drawn so."""
    from . import featuredims, previewstyle
    sk = dim.obj
    if sk.Name not in memo:
        memo[sk.Name] = sk.Constraints, sk.getGlobalPlacement(), previewstyle._text_size(sk), {}
    constraints, pl, size, own = memo[sk.Name]
    if size is None:
        return False
    turn = pl.Rotation.multVec
    facing = turn(App.Vector(0, 0, 1)).dot(view.getViewDirection())
    flat = featuredims.flat_to_screen() or abs(facing) < .25
    layout = previewstyle.dim_layout(sk, dim.index, constraints[dim.index], size, flat, own)
    if layout is None:
        return False
    label, heading, runs = layout
    ratio = view.graphicsView().viewport().devicePixelRatioF()
    style = coin.SoDrawStyle()
    style.lineWidth = ratio
    coords = coin.SoCoordinate3()
    coords.point.setValues(0, sum(map(len, runs)), [tuple(pl.multVec(p)) for run in runs for p in run])
    marks = coin.SoLineSet()
    marks.setName("FWPlacedDimension")
    marks.numVertices.setValues(0, len(runs), [len(run) for run in runs])
    for node in (style, coords, marks):
        sep.addChild(node)
    lines = [line.replace("⌀", "Ø") for line in lines]
    dim.point = pl.multVec(label)
    if flat:
        at = coin.SoTranslation()
        at.translation = tuple(dim.point)
        font = coin.SoFont()
        font.name = "Arial"
        font.size = 14 * ratio
        text = coin.SoText2()
        text.justification = coin.SoText2.CENTER
        text.string.setValues(0, len(lines), lines)
        for node in (at, font, text):
            sep.addChild(node)
        return True
    a = math.radians(heading)
    right = turn(App.Vector(math.cos(a), math.sin(a), 0))
    up = turn(App.Vector(-math.sin(a), math.cos(a), 0))
    if facing > 0:
        right = -right      # seen from behind: not mirrored
    # Left to right on the screen, or bottom to top where the line stands upright.
    p, q = viewpixel.on_screen(view, dim.point), viewpixel.on_screen(view, dim.point + right * size)
    dx, dy = q[0] - p[0], q[1] - p[1]
    if dy < 0 if abs(dx) <= .05 * abs(dy) else dx < 0:
        dim.point += up * (.72 * size)      # turned round in its own place, clear of the line
        right, up = -right, -up
    dim.point += up * (size * (len(lines) - 1))
    _plane_text(coin, sep, dim, lines[0], right, up, size).string.setValues(0, len(lines), lines)
    dim.point += up * (size * (.36 - .5 * (len(lines) - 1)))
    dim.text_end = dim.point + right * (size * .33 * max(map(len, lines)))
    return True


def _round_cut(feature):
    """A single circular profile on the start plane of a straight blind cut."""
    if feature.TypeId != "PartDesign::Pocket" or feature.Type != "Length":
        return None
    try:
        import Part
        if (str(getattr(feature, "SideType", "One side")) != "One side"
                or getattr(feature, "UseCustomVector", False)
                or getattr(feature, "SWUpToNext", False)
                or abs(float(feature.TaperAngle.Value)) > 1e-7
                or str(getattr(feature, "StartType", "Sketch plane")) not in ("Profile plane", "Sketch plane", "SketchPlane")):
            return None
        sk, = profile_sketches(feature)
        if sk.GeometryCount != 1 or len(sk.Shape.Edges) != 1:
            return None
        circle = sk.Geometry[0]
        if isinstance(circle, Part.Circle):
            return sk, circle, sk.getGlobalPlacement()
    except Exception as exc:
        _fw_log("featuredimshow.round_cut", exc)
    return None


def _cut_depth(feature, detail):
    _, g, pl = detail
    radial = pl.Rotation.multVec(App.Vector(g.Radius, 0, 0))
    normal = pl.Rotation.multVec(App.Vector(0, 0, 1 if feature.Reversed else -1))
    a = pl.multVec(g.Center) + radial + (_start(feature, normal) or App.Vector())
    b = a + normal * feature.Length.Value
    offset = radial * 0.26
    return a, a + offset, b + offset, b


def _cut_outline(coin, root, feature):
    """Outline the selected opening and the bottom rim, including the hidden arc."""
    if not _cut_row or _cut_row[:2] != (feature.Document.Name, feature.Name) or len(_cut_row[2]) != 2:
        return
    from . import flatselect, style
    if (style.current_theme() != "Light" or not flatselect.enabled() or
            paths.params().GetUnsigned(flatselect.FACE_SETTING, flatselect.FACE_DEFAULT) != flatselect.FACE_DEFAULT):
        return
    try:
        # Use the selected wall itself. Open, clipped or overlapping profiles
        # must not acquire fictional outlines at the nominal cut depth.
        faces = [feature.Shape.getElement(name) for name in _cut_row[2]]
        wall, = [face for face in faces if type(face.Surface).__name__ == "Cylinder"]
        rims = [edge for edge in wall.Edges if edge.isClosed() and type(edge.Curve).__name__ == "Circle"]
        if len(rims) != 2:
            return
        placement = feature.getGlobalPlacement().multiply(feature.Placement.inverse())
        points = [tuple(placement.multVec(p)) for rim in rims for p in rim.discretize(Number=129)]
        if len(points) != 258:
            return
        node = coin.SoSeparator()
        node.setName("FWCutOutline")
        ink = coin.SoBaseColor()
        ink.rgb.setValue(0.16, 0.65, 1.)
        coords = coin.SoCoordinate3()
        coords.point.setValues(0, 258, points)
        lines = coin.SoLineSet()
        lines.numVertices.setValues(0, 2, [129, 129])
        for part in (ink, coords, lines):
            node.addChild(part)
        root.addChild(node)
    except Exception as error:
        _fw_log("featuredimshow.cut_outline", error)


def _cut_diameter(coin, sep, detail, dim, ratio):
    sk, g, pl = detail
    c = sk.Constraints[dim.index]
    centre, radius = g.Center, g.Radius
    heading = None
    from . import dimdisplay
    if ((c.LabelPosition, c.LabelDistance) == (10., 10.)
            or dimdisplay.flag(sk, dim.index, dimdisplay.LINEAR)):
        label, heading, runs = dimdisplay.diameter_layout(
            g, c, flat=True, styles=dimdisplay.diameter_styles(sk))
    else:
        ray = App.Vector(math.cos(c.LabelPosition), math.sin(c.LabelPosition), 0)
        across = App.Vector(-ray.y, ray.x, 0)
        a, b = centre - ray * radius, centre + ray * radius
        label = b + ray * c.LabelDistance
        runs = [(a, label if c.LabelDistance > 0 else b)]
        label = label + across * (0.065 * radius)
        h, w = ray * (0.09 * radius), across * (0.021 * radius)
        runs.extend(((a + h - w, a, a + h + w), (b - h - w, b, b - h + w)))
    points = [tuple(pl.multVec(p)) for run in runs for p in run]
    coords = coin.SoCoordinate3()
    coords.point.setValues(0, len(points), points)
    line = coin.SoLineSet()
    line.setName("FWCutDiameter")
    line.numVertices.setValues(0, len(runs), [len(run) for run in runs])
    font = coin.SoFont()
    font.name = "Arial"
    font.size = 15 * ratio
    for node in (coords, line, font):
        sep.addChild(node)
    dim.point = pl.multVec(label)
    return heading


def _cut_text(coin, sep, detail, dim, lines, view, heading):
    """Orient simple diameter labels along the witness dimension in its plane."""
    from . import featuredims
    if (heading is None or featuredims.flat_to_screen() or len(lines) != 1
            or not lines[0].replace("Ø", "D").isascii()):
        return False
    _, circle, pl = detail
    a = math.radians(heading)
    right = pl.Rotation.multVec(App.Vector(math.cos(a), math.sin(a), 0))
    up = pl.Rotation.multVec(App.Vector(-math.sin(a), math.cos(a), 0))
    facing = right.cross(up).dot(view.getViewDirection())
    if abs(facing) < .35:
        return False
    if facing > 0:
        right = -right
    ratio = view.graphicsView().viewport().devicePixelRatioF()
    size = (view.getPoint(0, 0) - view.getPoint(100, 0)).Length * ratio * .195
    # Keep both ends of the string inside the witness lines. At a nearly
    # invisible scale retain flat text, which can still be read and picked.
    half = size * .33 * len(lines[0])
    limit = circle.Radius - half - size * .25
    if limit < 0.:
        return False
    dim.flat_point = dim.point
    along = right.dot(dim.point - pl.multVec(circle.Center))
    shift = max(-limit, min(along, limit)) - along
    dim.point = dim.point + up * (size * .24 - circle.Radius * .19) + right * shift
    _plane_text(coin, sep, dim, lines[0], right, up, size)
    dim.text_end = dim.point + right * half
    return True


def _draft_run(feature, view):
    """Find a straight boundary that actually shows this draft angle.

    The edge shared by two drafted walls can lean at a different angle.
    Use the rightmost matching edge that starts at a picked wall's fixed
    corner. Keep the normal text fallback for curved or complex geometry.
    """
    from . import refplane
    if not feature.NeutralPlane or not feature.Base:
        return None
    plane_obj, refs = feature.NeutralPlane
    base, walls = feature.Base
    shape = feature.Shape
    if (plane_obj is not base or not refs or not refs[0].startswith("Face")
            or len(walls) > 32 or shape.countElement("Edge") > 512):
        return None
    plane = base.Shape.getElement(refs[0])
    if type(plane.Surface).__name__ != "Plane":
        return None
    frame = refplane._frame_of(feature)
    normal = plane.normalAt(0, 0)
    fixed = plane.CenterOfMass
    corners = []
    for sub in walls:
        if sub.startswith("Face"):
            wall = base.Shape.getElement(sub)
            if type(wall.Surface).__name__ == "Plane":
                corners.extend(v.Point for v in wall.Vertexes if abs((v.Point - fixed).dot(normal)) < 1e-6)
    if not corners or len(corners) > 128:
        return None
    angle = math.radians(abs(feature.Angle.Value))
    if angle < 1e-5:
        return None
    best = None
    for edge in shape.Edges:
        if edge.Degenerated or type(edge.Curve).__name__ != "Line" or len(edge.Vertexes) != 2:
            continue
        a, b = (v.Point for v in edge.Vertexes)
        if abs((a - fixed).dot(normal)) > 1e-6:
            a, b = b, a
        if abs((a - fixed).dot(normal)) > 1e-6 or not any((a - p).Length < 1e-5 for p in corners):
            continue
        along = normal if (b - a).dot(normal) > 0 else -normal
        if abs(along.getAngle(b - a) - angle) > 1e-6:
            continue
        origin = frame.multVec(a)
        end = frame.multVec(b)
        x, y = viewpixel.on_screen(view, origin)
        u, v = viewpixel.on_screen(view, end)
        if math.hypot(u - x, v - y) < 64 or (best and x <= best[0]):
            continue
        best = (x, origin, end, frame.Rotation.multVec(along))
    return best[1:] if best else None


def _draft_marks(coin, sep, run, ratio):
    """Two witness lines and a short arc, in the actual plane of taper."""
    origin, end, axis = run
    edge = end - origin
    radius = 0.29 * edge.Length
    edge.normalize()
    angle = axis.getAngle(edge)
    across = edge - axis * axis.dot(edge)
    across.normalize()

    def arc(t, factor=1.0):
        return origin + (axis * math.cos(t) + across * math.sin(t)) * (radius * factor)

    extra = 0.15
    points = [arc(0., 1.10), origin, arc(angle, 1.10)]
    points.extend(arc(-extra + (angle + 2 * extra) * k / 16.) for k in range(17))
    for at, sign in ((0., -1), (angle, 1)):
        points.extend((arc(at + sign * .09, .975), arc(at), arc(at + sign * .09, 1.025)))
    coords = coin.SoCoordinate3()
    coords.point.setValues(0, len(points), [tuple(p) for p in points])
    line = coin.SoLineSet()
    line.setName("FWDraftAngle")
    line.numVertices.setValues(0, 4, [3, 17, 3, 3])
    font = coin.SoFont()
    font.name = "Arial"
    font.size = 14 * ratio
    for node in (coords, line, font):
        sep.addChild(node)
    return arc(angle / 2., .83)


def _depth_marks(coin, sep, run):
    """A depth arrow at the sketch and a dot at the end of the extrusion.

    Offset the dimension line outwards. On a thin boss put the label and
    its pick target beyond the arrow, clear of both extension lines.
    """
    a, start, end, b = run
    across = start - a
    along = end - start
    if min(across.Length, along.Length) < 1e-7:
        return run
    shift = across * 0.19
    start, end = start + shift, end + shift
    length = min(0.32 * along.Length, 0.15 * across.Length)
    base = start + along * (length / along.Length)
    half = across * (0.23 * length / across.Length)
    detail = coin.SoSeparator()
    detail.setName("FWBossDepthMarks")
    unlit = coin.SoLightModel()
    unlit.model = coin.SoLightModel.BASE_COLOR
    tip = coin.SoCoordinate3()
    tip.point.setValues(0, 3, [tuple(v) for v in (start, base - half, base + half)])
    arrow = coin.SoFaceSet()
    arrow.numVertices.setValue(3)
    dot = coin.SoCoordinate3()
    dot.point.setValues(0, 1, [tuple(end)])
    mark = coin.SoMarkerSet()
    mark.markerIndex = coin.SoMarkerSet.CIRCLE_FILLED_9_9
    for child in (unlit, tip, arrow, dot, mark):
        detail.addChild(child)
    sep.addChild(detail)
    return a, start, end, b


def guide_line(dim):
    """Return the construction segment dimensioned along its own run."""
    if dim.index is None or dim.kind not in ("Distance", "DistanceX", "DistanceY"):
        return None
    sk = dim.obj
    c = sk.Constraints[dim.index]
    if c.First < 0 or c.FirstPos > 0 or c.Second >= 0 or not sk.getConstruction(c.First):
        return None
    import Part
    line = sk.Geometry[c.First]
    if not isinstance(line, Part.LineSegment):
        return None
    axis = line.EndPoint - line.StartPoint
    if (axis.Length < 1.e-7 or (dim.kind == "DistanceX" and abs(axis.y) > 1.e-6)
            or (dim.kind == "DistanceY" and abs(axis.x) > 1.e-6)):
        return None
    return c.First


def _guide_marks(coin, sep, dim, view, geo):
    """Extension lines keep the selectable text clear of the centerline."""
    sk = dim.obj
    line = sk.Geometry[geo]
    frame = sk.getGlobalPlacement()
    a, b = frame.multVec(line.StartPoint), frame.multVec(line.EndPoint)
    u = b - a
    span = u.Length
    u.normalize()
    normal = frame.Rotation.multVec(App.Vector(0, 0, 1))
    v = normal.cross(u)
    # Use the lower or right side of the segment in sketch coordinates.
    local = frame.Rotation.inverted().multVec(v)
    vertical = abs(local.x) > abs(local.y)
    if (local.x if vertical else -local.y) < 0:
        v = v * -1
    scale = view.graphicsView().viewport().devicePixelRatioF()
    px = (App.Vector(view.getPoint(1, 0)) - App.Vector(view.getPoint(0, 0))).Length * scale
    gap = max(21. * px, span * .068)
    leg = min(span * .15, 7. * px)
    p, q = a + v * gap, b + v * gap
    points = [a, p + v * (3 * px), b, q + v * (3 * px), p, q]
    for end, other in ((p, p + u * leg), (q, q - u * leg)):
        points.extend([other + v * (.25 * leg), end, other - v * (.25 * leg)])
    coords = coin.SoCoordinate3()
    coords.point.setValues(0, len(points), [tuple(x) for x in points])
    lines = coin.SoLineSet()
    lines.numVertices.setValues(0, 5, [2, 2, 2, 3, 3])
    font = coin.SoFont()
    font.name = "Arial"
    font.size = 14 * scale
    light = coin.SoLightModel()
    light.model = coin.SoLightModel.BASE_COLOR
    style = coin.SoDrawStyle()
    style.lineWidth = max(1.5, scale)
    ink = coin.SoMaterial()
    ink.diffuseColor.setValue(*(driving_color() if dim.driving else driven_color()))
    ink.setOverride(True)
    for node in (light, ink, style, coords, lines, font):
        sep.addChild(node)
    dim.point = (p + q) * .5 + v * ((19 if vertical else 13) * px)
    dim.text = dim.text.lstrip("-−")


def _bevel_section(feature):
    """Section of a straight chamfer at the original edge, in world coordinates.

    Recover the two setback directions from the finished face. This also
    identifies which side carries Size after a flip. Leave curved or
    oblique corners to the ordinary dimension display.
    """
    if feature.TypeId != "PartDesign::Chamfer":
        return None
    try:
        base, names = feature.Base
        if not names or not names[0].startswith("Edge"):
            return None
        edge = base.Shape.getElement(names[0])
        if edge.Curve.TypeId != "Part::GeomLine":
            return None
        mid = edge.CenterOfMass
        axis = edge.tangentAt(edge.FirstParameter)
        first = feature.Size.Value
        kind = feature.ChamferType
        other = first
        if kind == "Two distances":
            other = feature.Size2.Value
        elif kind == "Distance and Angle":
            other = first * math.tan(math.radians(feature.Angle.Value))
        if min(first, other) < 1.e-6:
            return None
        shape = feature.Shape
        if shape.countElement("Face") <= 32:
            faces = shape.Faces
        else:
            # A picked bevel on a large plate should not scan every face.
            picks = Gui.Selection.getSelectionEx()
            if len(picks) != 1 or picks[0].Object is not feature:
                return None
            subs = picks[0].SubElementNames
            if len(subs) != 1 or not subs[0].startswith("Face"):
                return None
            faces = [shape.getElement(subs[0])]
        frame = feature.getGlobalPlacement().multiply(feature.Placement.inverse())
        tol = max(1.e-5, 1.e-6 * max(first, other))
        for face in faces:
            if type(face.Surface).__name__ != "Plane" or face.countElement("Vertex") != 4:
                continue
            legs = []
            for v in face.Vertexes:
                delta = v.Point - mid
                radial = delta - axis * delta.dot(axis)
                if all((radial - old).Length > tol for old in legs):
                    legs.append(radial)
            if len(legs) != 2:
                continue
            a, b = legs
            if abs(a.dot(b)) > tol * min(first, other):
                continue
            if abs(a.Length - first) > tol:
                a, b = b, a
            if abs(a.Length - first) > tol or abs(b.Length - other) > tol:
                continue
            shift = (face.CenterOfMass - mid).dot(axis)
            if abs(shift) > .5 * edge.Length + tol:
                continue
            origin = mid + axis * shift
            return tuple(frame.multVec(p) for p in (origin, origin + a, origin + b))
    except Exception as error:
        _fw_log("featuredimshow.bevel", error)
    return None


def _bevel_marks(coin, sep, section, prop, view):
    """Witness lines and separate editable values for a chamfer section."""
    corner, a, b = section
    if prop == "Size2":
        a, b = b, a
    ratio = view.graphicsView().viewport().devicePixelRatioF()
    x, y = viewpixel.on_screen(view, corner)
    mm = (view.getPoint(x + 100, y) - view.getPoint(x, y)).Length * ratio / 100.
    span = (a - corner).Length
    u = (corner - a).normalize()
    v = (b - corner).normalize()
    paths = []
    if prop == "Angle":
        angle = u.getAngle(b - a)
        radius = max(.83 * span, 27 * mm)
        def point(t, k=1.):
            return a + (u * math.cos(t) + v * math.sin(t)) * (radius * k)
        paths.append([point(0., 1.08), a, point(angle, 1.08)])
        paths.append([point(i * angle / 24.) for i in range(25)])
        delta = min(.13, angle * .25)
        for t, sign in ((0., 1), (angle, -1)):
            paths.append([point(t + sign * delta, .97), point(t), point(t + sign * delta, 1.03)])
        label = a - (b - a).normalize() * (27 * mm) - v * (34 * mm)
        paths.append([a, a + (label - a) * .45])
    else:
        gap = max(span * 1.1, 68 * mm)
        start, end = a - v * gap, corner - v * gap
        paths.append([a, start, end, corner])
        head = min(.22 * span, mm * 8.)
        for pt, sign in ((start, 1), (end, -1)):
            tail = pt + u * (head * sign)
            paths.append([tail + v * (head * .22), pt, tail - v * (head * .22)])
        label = end + u * (51 * mm) - v * (19 * mm)
        paths.append([end, end + u * (27 * mm), end + (label - end) * .71])
    coords = coin.SoCoordinate3()
    points = [tuple(p) for line in paths for p in line]
    coords.point.setValues(0, len(points), points)
    lines = coin.SoLineSet()
    lines.setName("FWBevel" + prop)
    lines.numVertices.setValues(0, len(paths), [len(line) for line in paths])
    font = coin.SoFont()
    font.name = "Arial"
    font.size = 14 * ratio
    for node in (coords, lines, font):
        sep.addChild(node)
    return label


def _with_handles(sketch):
    """The numbers of the dimensions that Instant3D draws itself while the sketch is selected."""
    if not _instant3d_on():
        return set()
    from . import instant3d
    if instant3d.sketch_of(sketch) is not sketch or [o.Name for o in Gui.Selection.getSelection()] != [sketch.Name]:
        return set()
    return {h[0] for h in instant3d.dimension_handles(sketch) + instant3d.angle_handles(sketch)}


class _Shown:
    def __init__(self):
        self.document = None
        self._turn_sensor = None
        self._zoom_sensor = None
        self._turn_timer = None
        self.feature = None
        self.dims = []
        self.root = None
        self.view = None
        self.window = None      # None: the window in front
        self.among = None       # the node with the dimensions of all features (featuredims._All); it follows the view
        self.seen = None        # what stands there already: two features can be made on one sketch

    def show(self, feature, own=False):
        self.hide()
        dims = own_dims(feature) if own else dims_of(feature)     # pkg443: own = the feature's own (depth) only
        if self.among is not None:
            dims = [d for d in dims if (d.obj.Name, d.index, d.prop) not in self.seen]
            self.seen.update((d.obj.Name, d.index, d.prop) for d in dims)
        if feature.TypeId == SKETCH:
            drawn = _with_handles(feature)
            dims = [d for d in dims if d.index not in drawn]
        if not dims:
            return []
        try:
            from pivy import coin
            view = self.window or Gui.getDocument(feature.Document.Name).ActiveView
            graph = view.getSceneGraph() if self.among is None else self.among
        except Exception:
            return []
        root = coin.SoAnnotation()
        root.setName(NODE)
        pick = coin.SoPickStyle()
        pick.style = coin.SoPickStyle.UNPICKABLE
        root.addChild(pick)
        font = coin.SoFont()
        font.size = 14
        root.addChild(font)
        cut = _round_cut(feature)
        bevel = _bevel_section(feature)
        memo = {}
        placed = False
        for d in dims:
            guide = None
            sep = coin.SoSeparator()
            col = coin.SoBaseColor()
            col.rgb.setValue(*(driving_color() if d.driving else driven_color()))
            at = coin.SoTranslation()
            at.translation.setValue(d.point.x, d.point.y, d.point.z)
            text = coin.SoText2()
            if feature.TypeId == "PartDesign::Pocket":
                try:
                    guide = guide_line(d)
                    if guide is not None:
                        _guide_marks(coin, sep, d, view, guide)
                        at.translation.setValue(*tuple(d.point))
                except Exception as error:
                    _fw_log("featuredimshow.py:guide dimension", error)
            lines = shown_lines(d)
            diameter = cut and d.kind == "Diameter" and d.obj is cut[0]
            if diameter:
                lines = [line.replace("⌀", "Ø") for line in lines]
            text.string.setValues(0, len(lines), lines)
            text.justification = coin.SoText2.CENTER
            sep.addChild(col)
            if d.index is not None and not diameter and guide is None:
                try:
                    if _placed(coin, sep, d, lines, view, memo):
                        placed = True
                        root.addChild(sep)
                        continue
                except Exception as error:
                    _fw_log("featuredimshow.placed", error)
            if d.prop is not None and _is_pattern(feature):
                try:
                    if _pattern_marks(coin, sep, feature, d, lines, view):
                        placed = True           # again after a turn or a zoom
                        root.addChild(sep)
                        continue
                except Exception as error:
                    _fw_log("featuredimshow.pattern_marks", error)
                at.translation.setValue(*tuple(d.point))
            if hasattr(d, "tap"):
                if d.driving and d.prop == "ThreadDepth" and driving_color() == (0., 0., 0.):
                    col.rgb.setValue(0., 0., 1.)
                if (hasattr(d, "stock_depth") and not d.driving
                        and all(abs(c - .5) < .003 for c in driven_color())):
                    col.rgb.setValue(*driving_color())
                _hole_marks(coin, sep, d, view)
                if hasattr(d, "stock_depth") and _hole_text(coin, sep, d, lines, view) is not None:
                    root.addChild(sep)
                    continue
                at.translation.setValue(*tuple(d.point))
            if bevel and d.prop in ("Angle", "Size", "Size2"):
                try:
                    if d.driving and driving_color() == (0., 0., 0.):
                        from . import style
                        col.rgb.setValue(*((0., 0., 1.) if style.current_theme() == "Light" else (.44, .78, 1.)))
                    d.point = _bevel_marks(coin, sep, bevel, d.prop, view)
                    at.translation.setValue(*tuple(d.point))
                except Exception as error:
                    _fw_log("featuredimshow.bevel_marks", error)
            elif feature.TypeId == "PartDesign::Chamfer" and d.prop in ("Size", "Size2"):
                # On a circular rim or a complex contour retain the edge
                # anchor, but do not put two edit targets at the same point.
                if d.prop == "Size2":
                    ratio = view.graphicsView().viewport().devicePixelRatioF()
                    d.point += view.getPoint(0, 0) - view.getPoint(0, round(32 * ratio))
                at.translation.setValue(*tuple(d.point))
            if feature.TypeId == "PartDesign::Draft" and d.prop == "Angle":
                try:
                    run = _draft_run(feature, view)
                    if run:
                        if d.driving and driving_color() == (0., 0., 0.):
                            from . import style
                            col.rgb.setValue(*((0., 0., 1.) if style.current_theme() == "Light" else (.44, .78, 1.)))
                        ratio = view.graphicsView().viewport().devicePixelRatioF()
                        d.point = _draft_marks(coin, sep, run, ratio)
                        at.translation.setValue(*tuple(d.point))
                except Exception as error:
                    _fw_log("featuredimshow.py:draft angle", error)
            if diameter:
                heading = _cut_diameter(coin, sep, cut, d, view.graphicsView().viewport().devicePixelRatioF())
                if _cut_text(coin, sep, cut, d, lines, view, heading):
                    root.addChild(sep)
                    continue
                at.translation.setValue(*tuple(d.point))
            cut_depth = cut and d.prop == "Length"
            run = _cut_depth(feature, cut) if cut_depth else _round_depth(feature, d)
            rectangle = _rect_depth(feature, d, view) if run is None else None
            if rectangle:
                run = rectangle
            if run is not None:
                stroke = run
                marked = (own or cut_depth or rectangle is not None) and d.driving
                if marked:
                    from . import style
                    if style.current_theme() == "Light" and driving_color() == (0., 0., 0.):
                        col.rgb.setValue(0., 0., 1.)
                    stroke = _depth_marks(coin, sep, run)
                coords = coin.SoCoordinate3()
                coords.point.setValues(0, 4, [tuple(v) for v in stroke])
                line = coin.SoLineSet()
                line.numVertices.setValue(4)
                face = coin.SoFont()
                face.name = "Arial"
                face.size = 14 * view.graphicsView().viewport().devicePixelRatioF()
                for node in (coords, line, face):
                    sep.addChild(node)
                d.point = (run[1] + run[2]) * 0.5
                if marked:
                    axis = stroke[1] - stroke[2]
                    gap = (run[1] - run[0]).Length
                    if 1e-7 < axis.Length < gap * 0.85:
                        out = axis * (gap / axis.Length)
                        d.point = stroke[1] + out * (0.85 if cut_depth else 0.45)
                        extension = coin.SoCoordinate3()
                        extension.point.setValues(0, 2, [tuple(stroke[1]), tuple(stroke[1] + out * 0.31)])
                        tail = coin.SoLineSet()
                        tail.numVertices.setValue(2)
                        sep.addChild(extension)
                        sep.addChild(tail)
                if rectangle:
                    if _rect_text(coin, sep, d, lines, run, view) is not None:
                        root.addChild(sep)
                        continue
                    # Keep horizontal and multiline values clear of the stroke too.
                    d.point += (run[1] - run[0]) * .72
                at.translation.setValue(*tuple(d.point))
            sep.addChild(at)
            sep.addChild(text)
            root.addChild(sep)
        if cut:
            _cut_outline(coin, root, feature)
        graph.addChild(root)
        self.document = feature.Document
        self.feature, self.dims, self.root, self.view = feature.Name, dims, root, view
        self.own = own
        if self.among is None and (cut or placed or any(hasattr(d, "tap") for d in dims)):
            try:
                if self._turn_timer is None:
                    self._turn_timer = QtCore.QTimer()
                    self._turn_timer.setSingleShot(True)
                    from . import safetimer
                    self._turn_timer.timeout.connect(safetimer.calm(self._turned))
                self._turn_sensor = coin.SoFieldSensor(self._turning, None)
                self._turn_sensor.setPriority(0)
                camera = view.getCameraNode()
                self._turn_sensor.attach(camera.orientation)
                if placed:      # the text has one size on the screen, as in the preview
                    self._zoom_sensor = coin.SoFieldSensor(self._turning, None)
                    self._zoom_sensor.setPriority(0)
                    self._zoom_sensor.attach(camera.height if hasattr(camera, "height") else camera.position)
            except Exception as error:
                _fw_log("featuredimshow.turn_sensor", error)
        return dims

    def _turning(self, *_args):
        # Rebuild after the orbit, never section the stock on every frame.
        if self._turn_sensor is not None:
            self._turn_timer.start(140)

    def _turned(self):
        if self.root is None or self._turn_sensor is None:
            return
        try:
            if (self.dims and self.dims[0].obj.Document is App.ActiveDocument
                    and Gui.ActiveDocument.ActiveView.getSceneGraph().findChild(self.root) >= 0):
                self.again()
        except Exception as error:
            _fw_log("featuredimshow.turned", error)

    def hide(self):
        if self._turn_timer is not None:
            self._turn_timer.stop()
        if self._turn_sensor is not None:
            self._turn_sensor.detach()
            self._turn_sensor = None
        if self._zoom_sensor is not None:
            self._zoom_sensor.detach()
            self._zoom_sensor = None
        if self.root is not None:
            try:
                graph = self.view.getSceneGraph()
                if graph is not None and graph.findChild(self.root) >= 0:
                    graph.removeChild(self.root)
            except Exception as _fw_err:
                _fw_log("featuredimshow.py:309", _fw_err)
        self.document = None
        self.feature, self.dims, self.root, self.view = None, [], None, None

    def again(self):
        """After a rebuild the dimensions move with the model; those of a feature that Undo took
        back, or that is suppressed now, go away with it."""
        doc = App.ActiveDocument
        name = self.feature
        if name and self.document is not None:
            try:
                feature = self.document.getObject(name)
                gone = feature is None or bool(getattr(feature, "Suppressed", False))
            except Exception:       # its document is closed
                gone = True
            if gone:
                self.hide()
                return
        if name and doc is not None and doc is self.document and doc.getObject(name) is not None:
            self.show(doc.getObject(name), getattr(self, "own", False))


SHOWN = _Shown()


def show(feature):
    return SHOWN.show(feature)


def hide():
    SHOWN.hide()


# ------------------------------------------------------------------ editing
class _Adapter:
    """A feature's own dimension dressed as a one-relation sketch for the Modify box."""

    class _C:
        def __init__(self, name, value, kind, driving):
            self.Name, self.Value, self.Type, self.Driving = name, value, kind, driving

    def __init__(self, feature, prop, kind):
        self.feature, self.prop = feature, prop
        value = getattr(feature, prop)
        value = value if kind == "Count" else value.Value
        # the Modify box names the dimension "<name>@<Label>": SolidWorks' D1@Boss-Extrude1 (the box read
        # sketch.Label, which this stand-in lacked: Enter then failed and the box stayed open)
        self.Label = feature.Label
        short = prop
        try:
            from . import equations
            short = equations.sw_name(feature, prop).rsplit("@", 1)[0] or prop
        except Exception as _fw_err:
            _fw_log("featuredimshow.py:dim name", _fw_err)
        self.Name = feature.Name
        self.Constraints = [self._C(short,      # "D1@Boss-Extrude1" is refused as a name here
                                    math.radians(value) if kind == "Angle" else value,
                                    kind if kind in ("Angle", "Count") else "Distance", True)]
        self.Document = feature.Document
        self.PropertiesList = []
        self.Geometry = []      # the Modify box's no-shape check (rv30) looks at the sketch's lines: a feature has none

    def setDatum(self, _index, quantity):
        q = App.Units.Quantity(quantity) if not isinstance(quantity, App.Units.Quantity) else quantity
        if self.Constraints[0].Type == "Count":
            setattr(self.feature, self.prop, int(round(q.Value)))
            self.Constraints[0].Value = getattr(self.feature, self.prop)
            return
        spec = None
        if self.feature.TypeId == "PartDesign::Hole":
            from . import holeends, holespec
            holeends.begin_edit(self.feature)
            spec = holespec.stored(self.feature)
            if spec and _plain_bore(self.feature, spec):
                # the page's own size: Show custom sizing for the diameter
                if self.prop == "Diameter":
                    self.feature.ThreadType = "None"        # a screw clearance with its own diameter is a plain hole
                    spec.update(custom=True, cdia=q.Value)
                else:
                    spec["depth"] = q.Value
                holespec.store(self.feature, spec)
        if spec and holespec._custom_bore(spec) and self.prop in _cut_fields(self.feature):
            # The catalog defaults may differ from the inactive custom
            # values. Preserve all three actual dimensions on first edit.
            self.feature.HoleCutCustomValues = True
            setattr(self.feature, self.prop, q.Value)
            spec["custom"] = True
            for name, field in _cut_fields(self.feature).items():
                spec[field] = getattr(self.feature, name).Value
            holespec.store(self.feature, spec)
        else:
            setattr(self.feature, self.prop, q.Value)
            if spec and spec.get("kind") == "Straight Tap" and self.prop in _TAP_FIELDS:
                spec[_TAP_FIELDS[self.prop]] = q.Value
                holespec.store(self.feature, spec)
                if holespec.threads_of(self.feature):
                    holespec.sync_threads(self.feature, spec)
        self.Constraints[0].Value = math.radians(q.Value) if self.Constraints[0].Type == "Angle" else q.Value

    def getDatum(self, _index):
        return getattr(self.feature, self.prop)

    @property
    def ExpressionEngine(self):
        """The feature's expression on this dimension, as the Modify box looks for it on a sketch: a
        linked value then opens with its value and a new value changes every dimension on it, an
        equation opens with its equation (SolidWorks)."""
        expr = dict(getattr(self.feature, "ExpressionEngine", []) or []).get(self.prop)
        return [("Constraints[0]", expr)] if expr else []

    def setExpression(self, _path, expr):
        self.feature.setExpression(self.prop, expr)

    def evalExpression(self, expr):
        return self.feature.evalExpression(expr)

    def renameConstraint(self, _index, _name):
        pass

    def solve(self):
        self.Document.recompute()
        return 0

    def recompute(self):
        self.Document.recompute()

    def addProperty(self, *_args):
        return self

    def setEditorMode(self, *_args):
        pass


def _depth_error(feature, prop, mm):
    """Check the dimension before previewing or committing a feature edit."""
    if (feature.TypeId == "PartDesign::Hole" and feature.HoleCutType in ("Countersink", "Counterbore")
            and prop in _cut_fields(feature)):
        if not math.isfinite(mm) or mm <= 0:
            return "Enter a positive value."
        if prop == "HoleCutDepth":
            stock = next((d.stock_depth for d in SHOWN.dims
                          if d.obj is feature and d.prop == "Depth" and hasattr(d, "stock_depth")), None)
            if stock is not None and mm >= stock:
                return "The counterbore depth must be less than the stock thickness."
        if prop == "HoleCutCountersinkAngle" and mm >= 180.:
            return "Enter a countersink angle between 0 and 180 degrees."
        if ((prop == "Diameter" and mm >= feature.HoleCutDiameter.Value)
                or (prop == "HoleCutDiameter" and mm <= feature.Diameter.Value)):
            return "The seat diameter must exceed the bore diameter."
        return ""
    if feature.TypeId == "PartDesign::Hole" and prop in ("Diameter", "Depth") and not feature.Threaded:
        return "" if math.isfinite(mm) and mm > 0 else "Enter a positive value."
    if feature.TypeId == "PartDesign::Hole" and prop in _TAP_FIELDS:
        if not math.isfinite(mm) or mm <= 0:
            return "Enter a positive value."
        if prop == "Diameter":
            from . import holespec
            spec = holespec.stored(feature)
            if spec and spec.get("size", "").startswith("M") and mm >= holespec.nominal(spec)[0]:
                return "Enter a tap drill diameter smaller than the nominal thread diameter."
        if prop == "DrillPointAngle" and mm >= 180.:
            return "Enter a drill angle between 0 and 180 degrees."
        values = {name: getattr(feature, name).Value for name in _TAP_FIELDS}
        values[prop] = mm
        shoulder = values["Depth"]
        if feature.DrillForDepth and str(feature.DrillPoint) == "Angled":
            shoulder -= .5 * values["Diameter"] / math.tan(math.radians(values["DrillPointAngle"] / 2.))
        if shoulder <= 0 or (str(feature.ThreadDepthType) == "Dimension" and values["ThreadDepth"] > shoulder + 1.e-6):
            return "The straight drill depth must cover the thread depth."
    if prop == "Angle" and feature.TypeId == "PartDesign::Draft":
        from .filletpm import DRAFT_MIN_DEG, DRAFT_MAX_DEG
        if not DRAFT_MIN_DEG - 1e-12 <= mm <= DRAFT_MAX_DEG + 1e-12:
            return "Enter a draft angle from %g° to %g°." % (DRAFT_MIN_DEG, DRAFT_MAX_DEG)
    if (prop == "Length" and feature.TypeId in ("PartDesign::Pad", "PartDesign::Pocket")
            and str(feature.Type).lstrip("?") == "Length"
            and getattr(feature, "SideType", "One side") != "Two sides"
            and (not math.isfinite(mm) or mm <= 0)):
        return "Enter a depth greater than zero."
    return ""


def _hole_caption(target):
    """Use the hole's profile label for display, keeping equation identifiers intact."""
    if not isinstance(target, _Adapter) or target.feature.TypeId != "PartDesign::Hole":
        return None
    from . import holespec
    spec = holespec.stored(target.feature) or {}
    kind = spec.get("kind")
    if kind == "Straight Tap":
        names = {"Diameter": "Tap Drill Dia.", "Depth": "Tap Drill Depth",
                 "DrillPointAngle": "Drill Angle", "ThreadDepth": "Thread Depth"}
    elif kind in ("Countersink", "Counterbore"):
        names = {"Diameter": "Thru Hole Dia.", "Depth": "Thru Hole Depth",
                 "HoleCutDiameter": "Near C'Sink Dia." if kind == "Countersink" else "C'Bore Dia.",
                 "HoleCutCountersinkAngle": "Near C'Sink Angle", "HoleCutDepth": "C'Bore Depth"}
    else:
        return None
    profiles = profile_sketches(target.feature)
    if target.prop in names and profiles:
        return names[target.prop] + "@" + profiles[0].Label
    return None


def _box_class(count=False):
    from .fwsketch import modifybox

    class PartModify(modifybox.ModifyBox):
        """The Modify box in a part: its rebuild button rebuilds the part, not just the sketch."""

        def __init__(self, target, index):
            super().__init__(target, index)
            caption = _hole_caption(target)
            if caption:
                # A feature adapter has no editable sketch constraint name.
                # Allow copying the caption and expose the actual equation path.
                self._hole_display = caption
                self.name.setToolTip(caption + "\n" + self.name.text())
                self.name.setText(caption)
                self.name.setReadOnly(True)
                self.name.setCursorPosition(0)
                width = self.name.fontMetrics().horizontalAdvance(caption) + 32
                self.setMinimumWidth(max(233, min(width, 480)))
                self.adjustSize()

        def _typed_name(self):
            if getattr(self, "_hole_display", None):
                return self.constraint.Name
            return super()._typed_name()

        def _equation_back(self):
            super()._equation_back()
            target = self.sketch
            if (isinstance(target, _Adapter) and target.prop == "Angle"
                    and target.feature.TypeId == "PartDesign::Draft"
                    and not getattr(self, "_user_typed", False)):
                # QuantitySpinBox rewrites the text with eight zeros on focus.
                edit = self.line_edit()
                if (edit and self._shown_text and edit.text().strip() == self._box_text
                        and self.current_value() == self.initial):
                    edit.setText(self._shown_text)

        def _error(self):
            return _depth_error(self.sketch.feature, self.sketch.prop, self.current_value())

        def _can_apply(self):
            target = self.sketch
            if not isinstance(target, _Adapter) or self.linked or self.expression():
                return True
            error = self._error()
            if not error:
                return True
            # Keep the transaction and the previous valid preview intact. This
            # also lets the user correct the entry without picking the label again.
            if not hasattr(self, "_depth_note"):
                self._depth_note = QtWidgets.QLabel(error, self)
                self._depth_note.setObjectName("ModifyDepthError")
                self._depth_note.setWordWrap(True)
                self.layout().addWidget(self._depth_note)
                self.line_edit().textChanged.connect(self._depth_note.hide)
            self._depth_note.show()
            self.adjustSize()
            self.select_number()
            return False

        def accept(self):
            if self._can_apply():
                super().accept()

        def rebuild(self):
            if not self._can_apply():
                return
            try:
                self.apply_value()
                self.sketch.Document.recompute()
            except Exception as error:
                self.value_failed(error)
            self.select_number()

        def apply_to_configurations(self):
            """A feature's own dimension (Depth, Angle...): This / All / Specify Configurations go to the
            feature's property, not to a sketch constraint (the adapter has no name or table column)."""
            target = self.sketch
            if not isinstance(target, _Adapter):
                return super().apply_to_configurations()
            from . import configs
            unit = "deg" if self.angle else "mm"
            configs.set_value(target.feature, target.prop, App.Units.Quantity(self.quantity_text()),
                              self.config_scope, old=App.Units.Quantity("%.8g %s" % (self.initial, unit)))

    class CountModify(PartModify):
        """The Modify box on a pattern's number of instances: a whole number from 1, without a unit."""

        def unit_helper(self):
            return None                 # no Units row: a count has none

        def make_value_widget(self):
            self._exact = float(self.constraint.Value)
            self.quantity = True
            box = Gui.UiLoader().createWidget("Gui::QuantitySpinBox")
            box.setParent(self)
            box.setProperty("unit", "")
            box.setProperty("decimals", 0)
            box.setProperty("minimum", 1.0)
            box.setProperty("rawValue", self._exact)
            box.setObjectName("DatumValue")
            box.setKeyboardTracking(False)
            return box

        def _full_value_text(self):
            self._box_text = self.line_edit().text().strip()     # no "4 mm": the arrow keys would keep that unit

        def set_increment(self, _step):
            self._step_factor = 1.0
            text = self.line_edit().text()
            self.value.setProperty("singleStep", 1.0)
            if self.line_edit().text() != text:
                self.line_edit().setText(text)
            self.increment_button.hide()        # it goes one by one

        def set_value(self, v):
            super().set_value(max(1.0, float(round(v))))

        def typed_value(self):
            text = self.line_edit().text().strip()
            if not text or text.startswith(("=", '"')) or self._as_opened(text):
                return None
            try:
                q = App.Units.Quantity(text)
                return float(q.Value) if q.Unit == App.Units.Unit() else math.nan
            except Exception:
                return math.nan

        def quantity_text(self):
            v = self.current_value()
            return "%d" % round(v) if math.isfinite(v) else self.line_edit().text().strip()

        def value_menu(self):
            menu = super().value_menu()
            for action in menu.actions():       # a count shares no size with other dimensions and has no unit
                if action.text() in ("Units", "Link Value..."):
                    menu.removeAction(action)
            return menu

        def _error(self):
            v = self.current_value()
            if not math.isfinite(v) or abs(v - round(v)) > 1e-9 or not 1 <= round(v) <= 10000:
                return "Enter a whole number from 1 to 10000."
            return ""

        def apply_to_configurations(self):
            from . import configs
            target = self.sketch
            configs.set_value(target.feature, target.prop, int(round(self.current_value())), self.config_scope,
                              old=int(round(self.initial)))
    return CountModify if count else PartModify


seen = []              # double-clicks the filter saw (for checks)
modified = []          # (object label, what, new text) for checks
auto_answer = None     # for checks: a value the box takes without showing


def modify(dim):
    """The Modify box on a shown dimension; True when the value was kept (the part rebuilt)."""
    if not dim.driving:
        try:
            Gui.getMainWindow().statusBar().showMessage(
                "A driven dimension shows a value; it cannot be changed.", 4000)
        except Exception as _fw_err:
            _fw_log("featuredimshow.py:415", _fw_err)
        return False
    doc = dim.obj.Document
    doc.openTransaction("Modify")
    try:
        target = dim.obj if dim.prop is None else _Adapter(dim.obj, dim.prop, dim.kind)
        index = dim.index if dim.prop is None else 0
        box = _box_class(dim.kind == "Count")(target, index)
        # the "Modify" step above holds only this box's change: Enter with the value as it was, or the
        # cross, drops it (no empty Undo step, Redo kept), as for a sketch dimension
        box.own_transaction = True
        if auto_answer is not None:
            box.set_value(auto_answer)
            box.accept()
            ok = box.success
            if not ok and hasattr(box, "_depth_note"):
                box.reject()
            box.deleteLater()
        else:
            ok = box.run()
        if ok:
            doc.recompute()
            modified.append((dim.obj.Label, dim.prop if dim.prop else dim.index, box.quantity_text()))
        QtCore.QTimer.singleShot(0, SHOWN.again)
        return ok
    except BaseException:
        try:
            doc.abortTransaction()
        except Exception:
            pass
        raise


# ------------------------------------------------------------------ the mouse
def _edit_label(dim):
    """Retire the previous value field before editing another part dimension."""
    try:
        from . import dimensionpm
        dimensionpm.close_part_value()
        modify(dim)
        if SHOWN.root is not None and dim.driving:
            if dim.prop == "Length":
                dimensionpm.show_depth(dim)
            elif dim.prop is None and dim.kind == "Diameter":
                dimensionpm.show_diameter(dim)
    except Exception as error:
        _fw_log("featuredimshow.py:edit_label", error)


def _viewport():
    from .instant3d import _viewport as vp
    return vp()


def _coin_pos(widget, event):
    g = event.globalPosition().toPoint() if hasattr(event, "globalPosition") else event.globalPos()
    q = widget.mapFromGlobal(g)
    r = widget.devicePixelRatioF()
    return q.x() * r, (widget.height() - q.y()) * r, r


def dim_at(view, x, y, ratio, dims):
    best, near = None, None
    for d in dims:
        try:
            px, py = viewpixel.on_screen(view, d.point)
        except Exception:
            continue
        w = max(22.0, len(d.text) * 4.5) * ratio
        dx, dy = abs(px - x), abs(py - y)
        h = 12 * ratio
        if hasattr(d, "text_end"):
            ex, ey = viewpixel.on_screen(view, d.text_end)
            w = max(w, abs(ex-px) + 4 * ratio)
            h = max(h, abs(ey-py) + 4 * ratio)
        if dx <= w and dy <= h:
            score = dx + dy
            if near is None or score < near:
                best, near = d, score
    return best


def _busy():
    try:
        from . import measure
        if measure.current() is not None:
            return True
        gdoc = Gui.ActiveDocument
        if gdoc is None or gdoc.getInEdit() is not None:
            return True
        return Gui.Control.activeDialog()
    except Exception:
        return True


def on_label(event):
    """The pointer is on the value of a dimension that is shown on the model."""
    widget = _viewport()
    if widget is None or SHOWN.root is None:
        return False
    x, y, ratio = _coin_pos(widget, event)
    return dim_at(Gui.ActiveDocument.ActiveView, x, y, ratio, SHOWN.dims) is not None


_label_press = None


def _handle(obj, event):
    global _label_press
    t = event.type()
    QE = QtCore.QEvent
    if t == QE.KeyPress:
        if event.key() == QtCore.Qt.Key_Escape and SHOWN.root is not None and not _busy():
            # The first Escape belongs to Modify (or its suggestion list).
            # Leave the feature dimensions available until the next Escape.
            from .fwsketch import modifybox
            if not modifybox.editor_open():
                hide()
        return False
    widget = _viewport()
    if t == QE.MouseButtonDblClick and len(seen) < 50:
        seen.append((type(obj).__name__, obj is widget, busy_reason()))
    if widget is None or obj is not widget or not enabled() or _busy():
        return False
    if hasattr(event, "button") and event.button() == QtCore.Qt.RightButton and SHOWN.root is not None:
        return _right(widget, event, t)
    if t == QE.ContextMenu and _swallow[0]:
        return True
    if not hasattr(event, "button") or event.button() != QtCore.Qt.LeftButton:
        return False
    doc = App.ActiveDocument
    if doc is None:
        return False
    view = Gui.ActiveDocument.ActiveView
    x, y, ratio = _coin_pos(widget, event)
    g = event.globalPosition().toPoint() if hasattr(event, "globalPosition") else event.globalPos()
    local = widget.mapFromGlobal(g)
    lx, ly = local.x(), local.y()
    if t == QE.MouseButtonRelease:
        pressed, _label_press = _label_press, None
        return pressed == id(widget)
    if t == QE.MouseButtonPress:
        _label_press = None
        # An existing text label owns the first press of a double-click.
        # Letting it reach the viewport deselects the feature and dismisses
        # its dimensions before the second click can start Modify.
        # Also for the dimensions a double-click in the tree showed.
        # An Instant3D arrow drawn over a value keeps its press.
        from . import featuredims, instant3d
        there = SHOWN.dims + featuredims.shown_dims(doc)
        if (there and not instant3d.on_any_handle(event)
                and dim_at(view, x, y, ratio, there) is not None):
            _label_press = id(widget)
            return True
        if SHOWN.root is not None and _picked_at(view, lx, ly)[0] is None \
                and dim_at(view, x, y, ratio, SHOWN.dims) is None:
            # Instant3D handles are overlays. A press there must reach
            # the drag filter with the displayed dimensions still alive.
            if not instant3d.on_any_handle(event):
                hide()         # a click in empty space takes the dimensions away
        return False
    if t != QE.MouseButtonDblClick:
        return False
    dims = list(SHOWN.dims)
    try:
        from . import featuredims
        if featuredims.on(doc):
            dims += featuredims.shown_dims(doc)
    except Exception as _fw_err:
        _fw_log("featuredimshow.py:513", _fw_err)
    d = dim_at(view, x, y, ratio, dims)
    if d is not None and _PICKED["ours"] and time.monotonic() - _PICKED["at"] < \
            QtWidgets.QApplication.doubleClickInterval() / 1000.0 + 0.15:
        return True    # pkg443: the first click of this double-click put the dimensions up; a face double-click
    if d is not None:
        _label_press = id(widget)
        QtCore.QTimer.singleShot(0, lambda: _edit_label(d))
        return True
    picked, sub = _picked_at(view, lx, ly)
    if picked is None:
        return False
    feature = feature_of(picked, sub)
    if feature is None or not dims_of(feature):
        return False
    show(feature)
    return True        # SolidWorks shows the dimensions; it edits with Edit Feature, not here


_swallow = [False]
LAST_MENU = [None]


def path_of(d):
    """(object, expression path) of a shown dimension."""
    if d.prop is not None:
        return d.obj, d.prop
    return d.obj, "Constraints[%d]" % d.index


def _right(widget, event, t):
    """Right-click on a shown dimension: Link Values / Unlink Value (SolidWorks' dimension menu)."""
    QE = QtCore.QEvent
    if t == QE.MouseButtonRelease and _swallow[0]:
        return True
    if t != QE.MouseButtonPress:
        return False
    view = Gui.ActiveDocument.ActiveView
    x, y, ratio = _coin_pos(widget, event)
    d = dim_at(view, x, y, ratio, SHOWN.dims)
    if d is not None and not d.driving:
        from . import equations
        if equations.linked_name(*path_of(d)) is None:
            d = None
    if d is None:
        _swallow[0] = False
        return False
    _swallow[0] = True
    g = event.globalPosition().toPoint() if hasattr(event, "globalPosition") else event.globalPos()
    QtCore.QTimer.singleShot(0, lambda: dim_menu(d, g))
    QtCore.QTimer.singleShot(400, lambda: _swallow.__setitem__(0, False))
    return True


def dim_menu(d, global_pos=None):
    from . import equations
    obj, path = path_of(d)
    menu = QtWidgets.QMenu(Gui.getMainWindow())
    menu.setObjectName("SWFeatureDimensionMenu")
    linked = equations.linked_name(obj, path)
    act = menu.addAction("Link Values...")
    act.setObjectName("LinkValues")
    act.triggered.connect(lambda: link_dialog(d))
    un = menu.addAction("Unlink Value")
    un.setObjectName("UnlinkValue")
    un.setEnabled(linked is not None)
    un.triggered.connect(lambda: _do(obj.Document, "Unlink Value", lambda: equations.unlink_value(obj, path)))
    LAST_MENU[0] = menu
    menu.popup(global_pos or QtGui.QCursor.pos())
    return menu


def _do(doc, title, fn):
    doc.openTransaction(title)
    try:
        fn()
    except Exception as error:
        doc.abortTransaction()
        QtWidgets.QMessageBox.warning(Gui.getMainWindow(), title, str(error))
        return
    doc.commitTransaction()
    SHOWN.again()


def link_dialog(d, name=None):
    """SolidWorks' Shared Values box: a name (new, or one of the part's linked values)."""
    from . import equations
    obj, path = path_of(d)
    doc = obj.Document
    if name is None:
        names = equations.linked_values(doc)
        name, ok = QtWidgets.QInputDialog.getItem(Gui.getMainWindow(), "Shared Values", "Name:",
                                                  names or [""], 0, True)
        if not ok:
            return
    name = (name or "").strip()
    if name:
        _do(doc, "Link Values", lambda: equations.link_value(obj, path, name))


def _picked_at(view, x, y):
    """The object and face under the pointer (the preselection, else a pick at the point).
    x, y: the pointer in the viewport widget, from its top left (getObjectInfo's way)."""
    doc = App.ActiveDocument
    pre = Gui.Selection.getPreselection()
    try:
        if pre.ObjectName:
            return doc.getObject(pre.ObjectName), (pre.SubElementNames[0] if pre.SubElementNames else "")
    except Exception as _fw_err:
        _fw_log("featuredimshow.py:618", _fw_err)
    try:
        info = view.getObjectInfo((int(x), int(y)))
    except Exception:
        info = None
    if not info:
        return None, ""
    obj = doc.getObject(info.get("Object", "")) if doc is not None else None
    sub = info.get("Component", "") or ""
    # a pick in an assembly or a link may name the sub path: keep the last element
    if "." in sub:
        sub = sub.split(".")[-1]
    return obj, sub


def busy_reason():
    try:
        gdoc = Gui.ActiveDocument
        if gdoc is None:
            return "no document"
        if gdoc.getInEdit() is not None:
            return "editing"
        if Gui.Control.activeDialog():
            return "task dialog"
    except Exception as error:
        return repr(error)
    return ""


def tree_double_click(obj):
    """fmtree: a double-click on a feature or sketch row shows its dimensions. True when shown."""
    if not enabled() or obj is None or _busy():
        return False
    if not (obj.TypeId == SKETCH or obj.isDerivedFrom("PartDesign::Feature")) or obj.TypeId == "PartDesign::Body":
        return False
    shown = show(obj)
    _PICKED["ours"] = False     # they stay until an empty click or Esc
    return bool(shown) or obj.TypeId == SKETCH and bool(_with_handles(obj))


class _Watch:
    def slotRecomputedDocument(self, doc):
        # Catalog lookups create short-lived documents that can contain
        # another object named Hole. They do not own the visible labels.
        if SHOWN.root is not None and doc is SHOWN.document:
            QtCore.QTimer.singleShot(0, SHOWN.again)

    slotUndoDocument = slotRedoDocument = slotRecomputedDocument

    def slotDeletedDocument(self, doc):
        if doc is SHOWN.document:
            hide()


# pkg443: SolidWorks with Instant3D on: a face picked in the graphics area shows the dimensions of the
# feature that made it (its sketch's and its own, the depth: SW study shot 12, videos), and a feature
# picked in the FeatureManager tree shows its own dimension (the depth, shot 14; its sketch's
# dimensions are Instant3D's handles). Another pick, or nothing picked, takes them away again; the
# dimensions a double-click showed stay until a click in empty space or Esc, as before.
_PICKED = {"key": None, "ours": False, "at": 0.0}


def _instant3d_on():
    try:
        from . import instant3d
        return instant3d.enabled()
    except Exception:
        return False


_cut_row = None


def picked_cut_row(obj, faces):
    """The tree replaced a single Cut row with its generated faces for highlighting."""
    global _cut_row
    _cut_row = (obj.Document.Name, obj.Name, frozenset(faces))


def cut_row_picks(picks):
    """Return the cut as one seed only for its unchanged tree highlight.

    The next native selection event clears _cut_row. A real face, an edge
    added to the cut, or a selection in another document stays explicit.
    """
    if _cut_row and picks:
        obj = picks[0][0]
        if (obj.TypeId == "PartDesign::Pocket" and all(o is obj for o, sub in picks)
                and _cut_row == (obj.Document.Name, obj.Name, frozenset(sub for o, sub in picks))):
            return [(obj, "")]
    return picks


def tree_row(sel):
    """The feature whose row was clicked in the tree, which selected its faces (any feature, like the cut above)."""
    from . import fmtree
    row = fmtree.highlighted_feature(sel)
    return row if row is not None and row.isDerivedFrom("PartDesign::Feature") else None


def _pick_changed():
    try:
        if not enabled() or not _instant3d_on() or App.ActiveDocument is None or _busy():
            key = None
            target = None
        else:
            sel = Gui.Selection.getSelectionEx()
            target = None
            if len(sel) == 1:
                obj = sel[0].Object
                subs = [s for s in sel[0].SubElementNames if s]
                leaf = subs[0].split(".")[-1] if len(subs) == 1 else ""
                row = tree_row(sel)
                if row is not None and row is not obj:
                    target = (row, False)       # its faces, on a later feature's shape
                elif (_cut_row is not None and len(subs) > 1 and obj.TypeId == "PartDesign::Pocket"
                        and _cut_row == (obj.Document.Name, obj.Name, frozenset(subs))):
                    # Instant3D doesn't supply the sketch handles for a multi-face
                    # selection. Draw the profile dimensions with the depth here.
                    target = (obj, False)
                elif obj.TypeId == "PartDesign::Hole" and len(subs) > 1:
                    from . import fmtree
                    if fmtree.highlighted_hole(sel) is obj:
                        target = (obj, True)
                elif obj.TypeId == "PartDesign::Draft" and subs and not leaf.startswith("Face"):
                    from . import fmtree
                    if fmtree.is_draft_outline(obj, subs):
                        target = (obj, True)
                elif row is not None:
                    target = (row, False)
                elif len(subs) == 1 and leaf.startswith("Face"):
                    feature = feature_of(obj, leaf)
                    if feature is not None and feature.TypeId != SKETCH:
                        target = (feature, False)
                elif not subs and obj.isDerivedFrom("PartDesign::Feature") and obj.TypeId not in (SKETCH, "PartDesign::Body"):
                    target = (obj, True)
            key = (target[0].Document.Name, target[0].Name, target[1]) if target else None
            if target and target[0].TypeId == "PartDesign::Hole":
                key += (tuple(subs),)
        # A clear followed by an immediate re-pick can coalesce into one
        # event. Rebuild if the display colors changed in the meantime.
        colors = (driving_color(), driven_color()) if target else None
        if key == _PICKED["key"] and colors == _PICKED.get("colors"):
            return
        _PICKED["colors"] = colors
        _PICKED["key"] = key
        if target is None:
            if _PICKED["ours"]:
                _PICKED["ours"] = False
                hide()
            return
        if SHOWN.root is not None and not _PICKED["ours"]:
            hide()          # a pick replaces what a double-click showed, as SolidWorks
        _PICKED["ours"] = bool(SHOWN.show(target[0], own=target[1]))
        _PICKED["at"] = time.monotonic()
    except Exception as _fw_err:
        _fw_log("featuredimshow.py:pick", _fw_err)


class _PickWatch:
    def _changed(self, *a):
        global _cut_row
        _cut_row = None
        QtCore.QTimer.singleShot(0, _pick_changed)

    addSelection = removeSelection = setSelection = clearSelection = _changed


_watch = []


def install():
    if _watch:
        return
    _watch.append(_Watch())
    try:
        _watch.append(_PickWatch())
        Gui.Selection.addObserver(_watch[-1])        # pkg443: a pick shows the feature's dimensions (Instant3D)
    except Exception as _fw_err:
        _fw_log("featuredimshow.py:pickwatch", _fw_err)
    App.addDocumentObserver(_watch[0])
    events.register("featuredimshow", (QtCore.QEvent.MouseButtonDblClick, QtCore.QEvent.MouseButtonPress,
                                       QtCore.QEvent.MouseButtonRelease, QtCore.QEvent.KeyPress), _handle)


def _equation_driven(d, shown=False):
    """The dimension's value comes from an equation (an expression on its property or constraint). shown: a value of the
    configuration table is none."""
    try:
        from . import configmanager
        obj, path = path_of(d)
        names = {path}
        if d.prop is None:
            c = obj.Constraints[d.index]
            if c.Name:
                names.add("Constraints." + c.Name)
        return any(p.lstrip(".") in names and not (shown and configmanager.is_link(obj.Document, e))
                   for p, e in (obj.ExpressionEngine or []))
    except Exception:
        return False


def names_on():
    """System Options > General > Show dimension names, the same switch as View > Hide/Show > Dimension
    Names (FreeCAD's Sketcher ShowDimensionalName, which the sketches in edit follow)."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/Sketcher").GetBool("ShowDimensionalName", False)
    except Exception:
        return False


def dim_name(d):
    """SolidWorks' name of a shown dimension (D1@Sketch1, D1@Boss-Extrude1)."""
    try:
        from . import equations
        return equations.sw_name(*path_of(d))
    except Exception:
        return ""


def shown_lines(d):
    """The text of a shown dimension, line by line: its name above the value with Show dimension names."""
    text = shown_text(d) if d.driving else "(%s)" % shown_text(d)
    name = dim_name(d) if names_on() else ""
    return [name, text] if name else [text]


def shown_text(d):
    """The value as Document Properties > Dimensions shows it: 'Include leading zero for values
    less than 1\" off writes .50\" for 0.50\" (inch values only); with System Options > Display > Display unique equation
    identifier on, a value an equation drives gets SolidWorks' sigma in front."""
    from . import optionspages as op
    text = d.text
    try:
        inch = text.rstrip().endswith('"') or text.rstrip().endswith(" in")
        if inch and not op.doc_value(App.ActiveDocument, "Dimensions", 'Include leading zero for values less than 1"', False):
            text = re.sub(r"(?<![\d.])0(\.\d)", r"\1", text)
        if _equation_driven(d, shown=True) and op.stored("Display", "Display unique equation identifier", True):
            text = "\u03a3" + text
    except Exception as _fw_err:
        _fw_log("featuredimshow.py:729", _fw_err)
    return text
