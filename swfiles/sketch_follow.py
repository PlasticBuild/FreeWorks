# SPDX-License-Identifier: LGPL-2.1-or-later
"""A feature built from some areas of a sketch follows that sketch.

Opening a part gives such a feature its own copy of the areas, "Sketch1 (Boss-Extrude1)", when Selected Contours can't hold
them (a construction line closes the outline, two areas are drawn as one). The copy stood still when Sketch1 changed, without
a word. Here every line and arc of the copy is tied to the curve of Sketch1 it lies on, and every end to the point, or the
crossing of two curves, that it is at. When Sketch1 changes, the copy is drawn again from them, on the same edges. When one of
them can't be found any more, the copy stays as it was, a warning names it, and the tree and What's Wrong show it (not_followed).
A copy that can't be tied at all is named in the message on opening.
A copy the person has drawn in, or given relations of their own, is left as it is.

The tie is three hidden properties of the copy, so it lasts in a .FCStd file. Without the add-on the copy keeps the shape it had.

Switch: Mod/FreeWorks ImportCopiesFollow (default on); FW_COPIES_FOLLOW=0/1 wins.
"""
import json
import math
import os
import re

import FreeCAD as App
import Part
import Sketcher

V = App.Vector
NEAR = 1e-6                     # mm: a point this near is on a curve
SKETCH = "Sketcher::SketchObject"
LINK, SPEC, LOST = "FwFollows", "FwFollowSpec", "FwFollowLost"
_told = set()


def on():
    flag = os.environ.get("FW_COPIES_FOLLOW")
    if flag in ("0", "1"):
        return flag == "1"
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("ImportCopiesFollow", True)


def _ids(sketch):
    return [facade.Id for facade in sketch.GeometryFacadeList]


def _curve(g):
    """("line", p, q) or ("circle", centre, radius) in the sketch's own plane, None for other curves."""
    if isinstance(g, Part.LineSegment):
        return ("line", g.StartPoint, g.EndPoint) if (g.EndPoint - g.StartPoint).Length > NEAR else None
    if isinstance(g, (Part.Circle, Part.ArcOfCircle)):
        return ("circle", g.Center, g.Radius)
    return None


def _sources(sketch):
    """{key: (curve, geometry)} of the sketch: its own lines and circles by their ids, then what it takes from the model."""
    out = {}
    for ident, g in zip(_ids(sketch), sketch.Geometry):
        curve = _curve(g)
        if curve is not None:
            out["g%d" % ident] = (curve, g)
    for g in getattr(sketch, "ExternalGeo", ()) or ():
        curve, ident = _curve(g), Sketcher.GeometryFacade(g).Id     # not its place in the list: that moves when one is deleted
        if curve is not None and ident > 0:     # below 0 are the two axes
            out["e%d" % ident] = (curve, g)
    return out


def _off(curve, p):
    """How far the point is from the whole line or circle."""
    if curve[0] == "line":
        d = curve[2] - curve[1]
        return (p - curve[1]).cross(d).Length / d.Length
    return abs((p - curve[1]).Length - curve[2])


def _ends(g):
    if isinstance(g, (Part.LineSegment, Part.ArcOfCircle)):
        return ((1, g.StartPoint), (2, g.EndPoint))
    return ()


def _point_spec(p, keys, sources):
    """How an end p of the copy is found again, `keys` the curves of the pieces that meet there: a sketch point, or where
    two curves cross. Both pieces get the same answer, so they stay joined."""
    order = keys + sorted((k for k in sources if k not in keys), key=lambda k: (k[0] != "g", k))
    for k in order:
        for pos, q in _ends(sources[k][1]):
            if (p - q).Length <= NEAR:
                return ["v", k, pos]
    for i, key in enumerate(keys):
        for k in order[i + 1:]:
            curve = sources[k][0]
            if _off(curve, p) <= NEAR and not _same_curve(curve, sources[key][0]):
                return ["x", key, k, _which(_crossings(sources[key][0], curve), p),
                        _reaches(sources[key][1], p) and _reaches(sources[k][1], p)]
    return None


def _same_curve(a, b):
    if a[0] != b[0]:
        return False
    if a[0] == "line":
        return _off(a, b[1]) <= NEAR and _off(a, b[2]) <= NEAR
    return (a[1] - b[1]).Length <= NEAR and abs(a[2] - b[2]) <= NEAR


def _reaches(g, p):
    """The point of the whole line or circle is on the piece of it that is drawn."""
    if isinstance(g, Part.LineSegment):
        d = g.EndPoint - g.StartPoint
        along = (p - g.StartPoint).dot(d) / d.Length
        return -1e-5 <= along <= d.Length + 1e-5
    if isinstance(g, Part.ArcOfCircle):
        slack = 1e-5 / g.Radius
        at = math.atan2((p - g.Center).dot(g.YAxis), (p - g.Center).dot(g.XAxis))     # g.parameter() stops at the arc's ends
        turn = (at - g.FirstParameter + slack) % (2 * math.pi)
        return turn <= g.LastParameter - g.FirstParameter + 2 * slack
    return True


def _crossings(a, b):
    """Where two whole lines or circles cross or touch."""
    if a[0] == "circle" and b[0] == "line":
        a, b = b, a
    if a[0] == "line" and b[0] == "line":
        d, e, w = a[2] - a[1], b[2] - b[1], b[1] - a[1]
        turn = d.x * e.y - d.y * e.x
        if abs(turn) <= 1e-12 * d.Length * e.Length:
            return []
        return [a[1] + d * ((w.x * e.y - w.y * e.x) / turn)]
    if a[0] == "line":
        d = (a[2] - a[1]) * (1.0 / (a[2] - a[1]).Length)
        foot = a[1] + d * (b[1] - a[1]).dot(d)
        h = b[2] ** 2 - (foot - b[1]).Length ** 2
        if h < -1e-7 * max(b[2], 1.0):
            return []
        h = math.sqrt(max(h, 0.0))
        return [foot + d * h, foot - d * h]
    between = b[1] - a[1]
    far = between.Length
    if far <= NEAR:
        return []
    along = (a[2] ** 2 - b[2] ** 2 + far ** 2) / (2 * far)
    h = a[2] ** 2 - along ** 2
    if h < -1e-7 * max(a[2], 1.0):
        return []
    h = math.sqrt(max(h, 0.0))
    u = between * (1.0 / far)
    foot, side = a[1] + u * along, V(-u.y, u.x, 0)
    return [foot + side * h, foot - side * h]


def _point(spec, sources, before):
    """The point of a spec now, None when it is gone, or when the lines that crossed there no longer reach each other.
    `before` picks between two crossings that were one."""
    if spec[0] == "v":
        row = sources.get(spec[1])
        return dict(_ends(row[1])).get(spec[2]) if row else None
    a, b = sources.get(spec[1]), sources.get(spec[2])
    if not a or not b:
        return None
    found = _crossings(a[0], b[0])
    if not found:
        return None
    if spec[3] is not None and len(found) > spec[3]:
        p = found[spec[3]]          # not the nearest: a circle moved by more than its radius has the other one there
    else:
        p = min(found, key=lambda p: (p - before).Length)
    return p if not spec[4] or _reaches(a[1], p) and _reaches(b[1], p) else None


def _which(found, p):
    """Which of two crossings p is: they come in the same order after every change. None when they are one point."""
    if len(found) == 2 and (found[0] - found[1]).Length <= 1e-4:
        return None
    return min(range(len(found)), key=lambda i: (found[i] - p).Length) if found else None


def _curve_of(piece, sources):
    """The key of the sketch's curve that a piece of the copy lies on, one it covers whole when there is one."""
    curve = _curve(piece)
    if curve is None:
        return None
    keys = list(sources)
    if curve[0] == "line":
        keys = [k for k in keys if sources[k][0][0] == "line" and _off(sources[k][0], curve[1]) <= NEAR
                and _off(sources[k][0], curve[2]) <= NEAR]
    else:
        keys = [k for k in keys if _same_curve(sources[k][0], curve)]

    def whole(k):
        ends = [q for _pos, q in _ends(sources[k][1])]
        mine = [q for _pos, q in _ends(piece)]
        return len(ends) == len(mine) and all(any((p - q).Length <= NEAR for q in ends) for p in mine)

    return min(keys, key=lambda k: (not whole(k), k[0] != "g", k)) if keys else None


def _rows(pieces, sources):
    """One spec for each line, arc and circle of the copy, or None when one of them can't be tied."""
    keys = [_curve_of(piece, sources) for piece in pieces]
    if not keys or not all(keys):
        return None
    corners = []                                # [point, curves that meet there]
    for piece, key in zip(pieces, keys):
        for _pos, p in _ends(piece):
            corner = next((c for c in corners if (c[0] - p).Length <= 1e-6), None)
            if corner is None:
                corner = [p, []]
                corners.append(corner)
            if key not in corner[1]:
                corner[1].append(key)
    specs = [_point_spec(p, met, sources) for p, met in corners]
    if not all(specs):
        return None

    def spec(p):
        return specs[next(i for i, c in enumerate(corners) if (c[0] - p).Length <= 1e-6)]

    out = []
    for piece, key in zip(pieces, keys):
        if isinstance(piece, Part.Circle):
            out.append(["c", key])
        else:
            kind = "l" if isinstance(piece, Part.LineSegment) else "a"
            out.append([kind, key] + [spec(p) for _pos, p in _ends(piece)])
    return out


def _draw(row, piece, sources):
    """Puts the piece of the copy where its spec says it is now. False when that can't be done."""
    source = sources.get(row[1])
    if source is None:
        return False
    curve = source[0]
    if row[0] == "c":
        piece.Center, piece.Radius = curve[1], curve[2]
        return True
    old = dict(_ends(piece))
    p, q = _point(row[2], sources, old[1]), _point(row[3], sources, old[2])
    if p is None or q is None or (p - q).Length <= NEAR:
        return False
    if _off(curve, p) > 1e-5 or _off(curve, q) > 1e-5:
        return False                            # the sketch no longer joins there: the outline would be open or skew
    if row[0] == "l":
        piece.StartPoint, piece.EndPoint = p, q
        return True
    piece.Center, piece.Radius = curve[1], curve[2]
    x, y = piece.XAxis, piece.YAxis          # the arc's own, so it turns the way it did
    a, b = (math.atan2((s - curve[1]).dot(y), (s - curve[1]).dot(x)) for s in (p, q))
    if b <= a + 1e-12:
        b += 2 * math.pi
    piece.setParameterRange(a, b)
    return True


def _moved(a, b):
    ends_a, ends_b = dict(_ends(a)), dict(_ends(b))
    if ends_a:
        return any((ends_a[k] - ends_b[k]).Length > 1e-9 for k in ends_a)
    return (a.Center - b.Center).Length > 1e-9 or abs(a.Radius - b.Radius) > 1e-9


def _place(piece):
    """The numbers that say where a piece is."""
    ends = [c for _pos, p in _ends(piece) for c in (p.x, p.y)]
    if isinstance(piece, Part.LineSegment):
        return ends
    return ends + [piece.Center.x, piece.Center.y, piece.Radius]


def _theirs(copy, spec, pieces):
    """The person has drawn in the copy, or tied it with relations of their own: it is left to them."""
    if copy.ConstraintCount or len(pieces) != len(spec["pieces"]):
        return True
    for piece, at in zip(pieces, spec["at"]):
        now = _place(piece)
        if len(now) != len(at) or any(abs(a - b) > 1e-6 for a, b in zip(now, at)):
            return True
    return False


def update(copy):
    """Draws the copy again from the sketch it follows. False when a part of it can't be found."""
    source = getattr(copy, LINK, None)
    if source is None:
        return True
    spec = json.loads(getattr(copy, SPEC))
    sources = _sources(source)
    pieces = copy.Geometry
    if _theirs(copy, spec, pieces):
        _mark(copy, False)
        return True
    was = copy.Geometry
    for row, piece in zip(spec["pieces"], pieces):
        if not _draw(row, piece, sources):
            _warn(copy, source, "lost", "%s could not follow the change of %s and stays as it was. Edit the sketch of the "
                                        "feature, or change the size back." % (copy.Label, source.Label))
            _mark(copy, True)
            return False
    _mark(copy, False)
    if any(_moved(a, b) for a, b in zip(was, pieces)):
        copy.Geometry = pieces
        spec["at"] = [_place(piece) for piece in copy.Geometry]
        setattr(copy, SPEC, json.dumps(spec))       # in the same step as the lines, so Undo takes both back
    drawn = sorted(i for i, g in zip(_ids(source), source.Geometry) if not isinstance(g, Part.Point))
    if drawn != spec["drawn"]:
        _warn(copy, source, "drawn", "%s uses the areas of %s as they were when the part was opened: what you draw in %s "
                                     "now is not added to it." % (copy.Label, source.Label, source.Label))
    return True


def _mark(copy, lost):
    """Remembers in the copy whether it could follow the last change."""
    if bool(getattr(copy, LOST, False)) != lost:
        setattr(copy, LOST, lost)


def not_followed(copy):
    """Why a copy is not what its sketch shows, for the tree's yellow mark and What's Wrong; "" when it is."""
    if not getattr(copy, LOST, False):
        return ""
    source = getattr(copy, LINK, None)
    if source is None or _theirs(copy, json.loads(getattr(copy, SPEC)), copy.Geometry):
        return ""                               # the sketch is gone, or the copy was edited since: it is the person's own
    return ("This sketch holds the areas of %s that a feature uses, and could not follow the last change of %s. The feature "
            "still has its old outline. Edit this sketch, or change the size back." % (source.Label, source.Label))


def _warn(copy, source, kind, text):
    at = tuple((round(p.x, 6), round(p.y, 6)) for g in source.Geometry for _k, p in _ends(g))
    key = (copy.Document.Name, copy.Name, kind, hash(at))     # said once for each new shape of the sketch
    if key not in _told:
        _told.add(key)
        App.Console.PrintWarning(text + "\n")


def tie(copy, source):
    """Ties the copy to the source sketch. False when one of its pieces has no curve there."""
    sources = _sources(source)
    rows = _rows(copy.Geometry, sources)
    if not rows:
        return False
    pieces = copy.Geometry
    if not all(_draw(row, piece, sources) for row, piece in zip(rows, pieces)):
        return False
    if any(_moved(a, b) and max((x - y).Length for (_i, x), (_j, y) in zip(_ends(a), _ends(b))) > 1e-5
           for a, b in zip(copy.Geometry, pieces) if _ends(a)):
        return False
    drawn = sorted(i for i, g in zip(_ids(source), source.Geometry) if not isinstance(g, Part.Point))
    copy.addProperty("App::PropertyLink", LINK, "Source file", "The sketch whose areas this is a copy of")
    copy.addProperty("App::PropertyString", SPEC, "Source file", "How each line of the copy follows that sketch")
    copy.addProperty("App::PropertyBool", LOST, "Source file", "The copy could not follow the last change of that sketch")
    for name in (LINK, SPEC, LOST):
        copy.setEditorMode(name, 2)
    setattr(copy, SPEC, json.dumps({"pieces": rows, "drawn": drawn, "at": [_place(g) for g in copy.Geometry]}))
    setattr(copy, LINK, source)
    return True


def attach(body):
    """Ties every copy that a feature of the body was built from. Returns [(feature, sketch)] of those it could not."""
    loose = []
    if not on():
        return loose
    doc = body.Document
    sketches = {o.Label: o for o in body.Group if o.TypeId == SKETCH}
    for feature in body.Group:
        try:
            row = _attach_one(doc, feature, sketches)
        except Exception as err:                # never costs the opened part its features
            App.Console.PrintLog("FreeCAD files: the sketch copy of %s was not looked at (%s)\n" % (feature.Label, err))
            row = None
        if row:
            loose.append(row)
    return loose


def _copied_from(copy, feature, labels):
    """(sketch label, is a wall) of a copy made for the feature, (None, False) when it is not such a copy.

    "Sketch1 (Cut1)", "Sketch1 (Cut1) offset 3", "Sketch1 (Cut1) (Cut1)" (a second try built on the first) and
    "Sketch1 (Cut1 wall)" are copies of Sketch1."""
    own = re.match(r"(.+?) \(%s( wall)?\)( offset \S+)?$" % re.escape(feature), copy)
    if not own:
        return None, False
    base = own.group(1)
    others = "|".join(re.escape(label) for label in labels)
    while True:
        more = re.match(r"(.+?) \((?:%s)(?: wall)?\)(?: offset \S+)?$" % others, base)
        if not more:
            return base, bool(own.group(2))
        base = more.group(1)


def _attach_one(doc, feature, sketches):
    """(feature, sketch) when the feature's copy of a sketch can't be tied to it, else None."""
    profile = getattr(feature, "Profile", None)
    if isinstance(profile, (tuple, list)):     # a PartDesign feature: (sketch, its parts); others link the sketch itself
        profile = profile[0] if profile else None
    copy = profile
    if copy is None or getattr(copy, "TypeId", "") != SKETCH or LINK in copy.PropertiesList:
        return None
    base, wall = _copied_from(copy.Label, feature.Label, [o.Label for o in feature.getParentGeoFeatureGroup().Group])
    source = sketches.get(base) if base else None
    if source is None or source == copy:
        return None
    if wall:                                    # a thin wall's outline lies beside the sketch's lines, not on them
        return (feature.Label, source.Label)
    if not feature.isValid() or feature.Shape.isNull():
        return None                             # already shown as failed
    constraints, before = copy.Constraints, feature.Shape.Volume
    try:
        tied = tie(copy, source)
    except Exception as err:
        App.Console.PrintLog("FreeCAD files: %s not tied to %s (%s)\n" % (copy.Label, source.Label, err))
        tied = False
    if tied:
        copy.deleteAllConstraints()             # they would hold it where it was; the source says where it is
        doc.recompute()
        if not feature.isValid() or abs(feature.Shape.Volume - before) > 1e-6 * max(abs(before), 1.0):
            for name in (LINK, SPEC, LOST):
                copy.removeProperty(name)
            copy.Constraints = constraints
            doc.recompute()
            tied = False
    return None if tied else (feature.Label, source.Label)


class _Watch:
    """Draws the copies again when the sketch they follow has been solved."""

    def slotChangedObject(self, obj, prop):
        if prop != "Shape" or getattr(obj, "TypeId", "") != SKETCH:
            return
        try:
            doc = obj.Document
            if doc.Restoring or getattr(doc, "Transacting", False):
                return                          # Undo and Redo put the copy back themselves
            for copy in obj.InList:
                if getattr(copy, LINK, None) == obj:
                    update(copy)
        except Exception as err:
            App.Console.PrintLog("FreeCAD files: a copied sketch was not redrawn (%s)\n" % err)


_WATCH = _Watch()
App.addDocumentObserver(_WATCH)
