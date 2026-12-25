# SPDX-License-Identifier: LGPL-2.1-or-later
"""The sheet metal part's defaults (bend radius, Auto Relief) and the flanges that use them.

The part's first feature (Base Flange, Convert to Sheet Metal, Insert Bends) holds the defaults, as SolidWorks'
Sheet-Metal1 does. An Edge Flange, a Hem or a Miter Flange uses the default relief unless its Custom Relief Type is
on, and the default radius unless it has its own; those that use a default follow it when it changes.

Relief sizes: with Use relief ratio on, the relief is the ratio times the thickness wide and deep; off, it has a
width and a depth of its own.

Inner corners: SheetMetal builds a wall whose bend lies inside the edge (Material Inside, Material Outside, a
negative offset) along the whole sheet at that depth, so on an edge that ends at an inner corner the wall ran on
through the sheet beside it and cut the part in two. Here such a wall stops at the corner, and the Auto Relief is
cut beside its bend.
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

import math

import FreeCAD as App
import Part

from . import smtear

TOL = 1e-6
WIDTH, DEPTH = "SWReliefWidth", "SWReliefDepth"      # on the part's first feature, mm
CUSTOM = "SWCustomRelief"                            # on a flange: Custom Relief Type is on
TYPES = {"Rectangular": "Rectangle", "Obround": "Round", "Tear": "Rectangle"}
# a flange's own relief settings: type, use ratio, ratio, width, depth (Edge Flange and Hem; Miter Flange)
NAMES = (("reliefType", "UseReliefFactor", "ReliefFactor", "reliefw", "reliefd"),
         ("ReliefType", "UseReliefRatio", "ReliefRatio", "ReliefWidth", "ReliefDepth"))


# ---------------------------------------------------------------- the part's default relief
def ensure(root):
    """The default relief's width and depth on the part's first feature (parts made before had none)."""
    for name, text in ((WIDTH, "Relief width (Use relief ratio off)"), (DEPTH, "Relief depth (Use relief ratio off)")):
        if name not in root.PropertiesList:
            root.addProperty("App::PropertyFloat", name, "Sheet Metal", text)
            setattr(root, name, 1.0)


def load(root, params):
    """A new part's relief width and depth: the last ones used."""
    ensure(root)
    root.SWReliefWidth = params.GetFloat("ReliefWidth", 1.0)
    root.SWReliefDepth = params.GetFloat("ReliefDepth", 1.0)


def keep(root, params):
    params.SetFloat("ReliefWidth", float(getattr(root, WIDTH, 1.0)))
    params.SetFloat("ReliefDepth", float(getattr(root, DEPTH, 1.0)))


def default(root):
    """The part's default relief, or None when the part keeps none."""
    if root is None or "SWAutoRelief" not in root.PropertiesList:
        return None
    return {"kind": root.SWAutoRelief, "on": bool(root.SWUseReliefRatio), "ratio": float(root.SWReliefRatio),
            "w": float(getattr(root, WIDTH, 1.0)), "d": float(getattr(root, DEPTH, 1.0))}


# ---------------------------------------------------------------- a flange's relief
def _names(obj):
    return next((n for n in NAMES if all(p in obj.PropertiesList for p in n)), None)


def of(obj):
    kind, on, ratio, w, d = (getattr(obj, n) for n in _names(obj))
    torn = smtear.is_torn(float(w), on)
    return {"kind": "Tear" if torn else "Obround" if kind == "Round" else "Rectangular", "on": bool(on),
            "ratio": float(ratio), "w": float(w), "d": float(d)}


def same(a, b):
    """The two reliefs cut the same (a tear has no size, a ratio hides the width and depth)."""
    if a is None or b is None or a["kind"] != b["kind"]:
        return False
    if a["kind"] == "Tear":
        return True
    if a["on"] != b["on"]:
        return False
    keys = ("ratio",) if a["on"] else ("w", "d")
    return all(abs(a[k] - b[k]) < 1e-9 for k in keys)


def put(obj, relief, radius, thickness):
    """Writes the relief into the flange, only what differs (nothing changed: nothing to rebuild)."""
    names = _names(obj)
    if names is None or relief is None:
        return
    if relief["kind"] == "Tear":
        tear = getattr(obj, smtear.PROP, "Rip") or "Rip"
        values = ("Rectangle", False, None, smtear.TEAR_WIDTH, smtear.depth(tear, radius, thickness))
    else:
        values = (TYPES[relief["kind"]], relief["on"], relief["ratio"], relief["w"], relief["d"])
    for name, v in zip(names, values):
        if v is None:
            continue
        old = getattr(obj, name)
        if (abs(float(old) - v) > 1e-12) if isinstance(v, float) else old != v:
            setattr(obj, name, v)


def is_custom(obj, root):
    """Custom Relief Type is on: as last set in its PropertyManager, else when its relief is not the part's."""
    if CUSTOM in obj.PropertiesList:
        return bool(getattr(obj, CUSTOM))
    d = default(root)
    return d is not None and _names(obj) is not None and not same(of(obj), d)


def set_custom(obj, on):
    if CUSTOM not in obj.PropertiesList:
        obj.addProperty("App::PropertyBool", CUSTOM, "FreeCAD", "Custom Relief Type")
        obj.setEditorMode(CUSTOM, 2)
    if bool(getattr(obj, CUSTOM)) != bool(on):
        setattr(obj, CUSTOM, bool(on))


def radius_of(obj):
    return float(getattr(obj, "radius", getattr(obj, "Radius", 0.0)))


def fill(panel, relief):
    """The panel's relief rows show relief, without it counting as a change made there."""
    busy, panel.busy = panel.busy, True
    try:
        panel.relief.setCurrentText(relief["kind"])
        panel.ratio_on.setChecked(relief["on"])
        panel.ratio.setValue(relief["ratio"])
        panel.relief_w.setValue(relief["w"])
        panel.relief_d.setValue(relief["d"])
    finally:
        panel.busy = busy


def show_custom(panel, obj, root):
    """Custom Relief Type as the flange has it, when its PropertyManager opens."""
    panel.custom_was = obj is not None and is_custom(obj, root)
    panel.custom_relief.setChecked(panel.custom_was)


def apply(panel, obj, root, thickness, *names):
    """A flange PropertyManager's relief into the flange: its own with Custom Relief Type on, else the part's."""
    custom = panel.custom_relief.isChecked()
    d = default(root)
    if panel.custom_was and not custom and d is not None:
        fill(panel, d)          # turned off: the rows go back to the part's relief
        panel._show()
    panel.custom_was = custom
    if not custom and d is not None:
        put(obj, d, radius_of(obj), thickness)
    elif custom:
        put(obj, {"kind": "Rectangular" if panel.relief.currentText() == "Tear" else panel.relief.currentText(),
                  "on": panel.ratio_on.isChecked(), "ratio": panel.ratio.value(), "w": panel.relief_w.value(),
                  "d": panel.relief_d.value()}, radius_of(obj), thickness)
        panel.tear.apply(obj, radius_of(obj), thickness, *names)
    if custom or CUSTOM in obj.PropertiesList or is_custom(obj, root):
        set_custom(obj, custom)


# ---------------------------------------------------------------- the flanges that follow the defaults
class Followers:
    """The features of the part that use its default radius, relief and thickness, found when an edit of the
    defaults starts; apply() gives them the new ones."""

    def __init__(self, root):
        self.root = root
        self.items = []
        body = next((p for p in root.InList if p.TypeId == "PartDesign::Body"), None)
        relief = default(root)
        r, t = float(root.Radius), float(root.Thickness)
        for o in (body.Group if body is not None else []):
            if o is root:
                continue
            bound = {p for p, _e in o.ExpressionEngine}
            name = next((n for n in ("radius", "Radius") if n in o.PropertiesList), None)
            if name is not None and (name in bound or abs(float(getattr(o, name)) - r) > 1e-9
                                     or type(getattr(o, "Proxy", None)).__name__ not in RADIUS_FROM_PART):
                name = None
            thick = "Thickness" in o.PropertiesList and type(getattr(o, "Proxy", None)).__name__ == "SMBaseBend" \
                and "Thickness" not in bound and abs(float(o.Thickness) - t) < 1e-9
            reliefs = _names(o) is not None and relief is not None and not is_custom(o, root) \
                and same(of(o), relief) and not bound & set(_names(o))
            if name or thick or reliefs:
                self.items.append((o, name, thick, reliefs))

    def apply(self):
        r, t = float(self.root.Radius), float(self.root.Thickness)
        relief = default(self.root)
        for o, name, thick, reliefs in self.items:
            try:
                if name is not None and abs(float(getattr(o, name)) - r) > 1e-12:
                    setattr(o, name, r)
                if thick and abs(float(o.Thickness) - t) > 1e-12:
                    o.Thickness = t
                if reliefs:
                    put(o, relief, radius_of(o), t)
            except Exception as error:
                _fw_log("smrelief.py:follow", error)


RADIUS_FROM_PART = ("SMBendWall", "SWMiterFlange", "SMBaseBend", "SMFoldWall", "SWSketchedBend", "SWJog")


# ---------------------------------------------------------------- inner corners
_corners = []       # of the wall being built: (corner, out along the edge, FaceDir, thkDir, offset, angle)
_meets = {}         # {(wall number, end 0 or 1): (the open angle, the flange's own gap there)} where two picked edges
                    # meet at an inner corner


def _corner(cface, edge, point, out, face_dir):
    """The edge ends at an inner corner of the sheet at point: the sheet's outline runs on level with the edge or
    away from the sheet there, not back beside it."""
    for e in cface.Edges:
        if e.isSame(edge):
            continue
        ends = [v.Point for v in e.Vertexes]
        if not any((p - point).Length < TOL for p in ends):
            continue
        a, b = e.FirstParameter, e.LastParameter
        if (e.valueAt(a) - point).Length > TOL:
            a, b = b, a
        d = e.valueAt(a + (b - a) * 0.05) - point
        if d.Length < TOL:
            return False
        d.normalize()
        up = d.dot(face_dir)
        return up > 1e-6 or (abs(up) <= 1e-6 and d.dot(out) > 0)
    return False


def _picked(names, main):
    """The hash codes of the picked edges."""
    out = []
    for n in names:
        try:
            out.append(main.getElement(n))
        except Exception as error:
            _fw_log("smrelief.py:picked", error)
    return out


def _next_edge(picked, edge, point):
    """The direction from point along the other picked edge that ends there, else None."""
    for e in picked:
        if e.isSame(edge) or e.Curve.TypeId != "Part::GeomLine":
            continue
        a, b = e.valueAt(e.FirstParameter), e.valueAt(e.LastParameter)
        if (a - point).Length < TOL:
            return b - a
        if (b - point).Length < TOL:
            return a - b
    return None


def _meet(lists, mainlist, trimmed, kw):
    """smMiter's result with the walls that meet at an inner corner held apart: the gap past the other wall's
    bend, and mitred, so that the two lie beside each other in the flat pattern."""
    miters, gaps, extends = lists[0:2], lists[2:4], lists[4:6]
    radius, offset = float(kw.get("bendR", 1.0)), float(kw.get("offset", 0.0))
    for (i, end), (opening, own) in _meets.items():
        angle, thk = float(mainlist[i][8]), float(mainlist[i][2])
        reach = max(offset + (radius + thk) * math.sin(math.radians(min(angle, 90.0))),
                    offset + math.radians(angle) * (radius + thk / 2.0), 0.0)
        # square to the edge next door for a right corner; a wide corner needs less, a sharp one more
        room = reach / max(math.tan(math.radians(opening) / 2.0), 0.1) + float(kw.get("mingap", 0.1))
        # with an offset the wall's line is already cut where the other wall's line crosses it
        edge, line = mainlist[i][3], trimmed[i]
        at = [(e.valueAt(e.FirstParameter), e.valueAt(e.LastParameter)) for e in (edge, line)]
        along = (at[0][1] - at[0][0]).normalize()
        cut = abs((at[1][end] - at[0][end]).dot(along))
        gaps[end][i] = max(room + own - cut, 0.0)
        extends[end][i] = 0.0
        miters[end][i] = 90.0 - opening / 2.0
    for i in {number for number, _end in _meets}:
        need = gaps[0][i] + gaps[1][i] - extends[0][i] - extends[1][i]
        if need > trimmed[i].Length - TOL:      # its ends would pass each other: a loose piece beyond the corner
            edge = mainlist[i][3].Length
            raise ValueError("The flange does not fit on the edge of %g mm: its corners and gaps take up %g mm."
                             % (round(edge, 2), round(edge - trimmed[i].Length + need, 2)))
    return lists


def _all_there(mainlist, lines):
    for item, line in zip(mainlist, lines):
        if line is None or not line.Edges:
            raise ValueError("The flange does not fit on the edge of %g mm: the flanges beside it take up all of it."
                             % round(item[3].Length, 2))


def _rounded(cface, edge, point, out):
    """The sheet's outline goes on in a curve at point, outwards: a rounded corner of the sheet."""
    for e in cface.Edges:
        if e.isSame(edge) or e.Curve.TypeId == "Part::GeomLine" \
                or not any((v.Point - point).Length < TOL for v in e.Vertexes):
            continue
        a, b = e.FirstParameter, e.LastParameter
        if (e.valueAt(a) - point).Length > TOL:
            a, b = b, a
        return (e.valueAt(a + (b - a) * 0.05) - point).dot(out) > TOL
    return False


def _bend_details(engine, original, names, main, radius, angle, flipped, offset, gap1, gap2):
    """SheetMetal's getBendetail with the walls stopped at inner corners."""
    found = original(names, main, radius, angle, flipped, offset, gap1, gap2)
    del _corners[:]
    _meets.clear()
    mainlist = found[0]
    if offset > 0 and len(mainlist) > 1 and all(m[3].Curve.TypeId == "Part::GeomLine" for m in mainlist):
        outs, moved = [m[7] for m in mainlist], []
        for m in mainlist:
            moved.append(m[3].copy())
            moved[-1].translate(m[7] * offset)
        found = (mainlist, _inside_edges([engine.LineExtend(e, -gap1, -gap2) for e in moved], outs),
                 _inside_edges(moved, outs))
    picked = _picked(names, main)
    lines, changed = [], False
    for number, item in enumerate(mainlist):
        cface, edge, face_dir = item[0], item[3], item[7]
        if edge.Curve.TypeId != "Part::GeomLine":
            return found
        p0, p1 = edge.valueAt(edge.FirstParameter), edge.valueAt(edge.LastParameter)
        along = (p1 - p0).normalize()
        stops = []
        for p, out in ((p0, along * -1), (p1, along)):
            stop = _corner(cface, edge, p, out, face_dir)
            stops.append(stop)
            meets = _next_edge(picked, edge, p) if stop else None
            if meets is not None:       # the edge round the corner gets a flange too: they meet there in a gap
                end = len(stops) - 1
                _meets[(number, end)] = (math.degrees((out * -1).getAngle(meets)), (gap1, gap2)[end])
            elif stop:
                _corners.append((p, out, face_dir, item[6], offset, item[8]))
        shift = face_dir * offset
        lo, hi = 0.0, (p1 - p0).Length
        if offset < 0:
            dist = p0.distanceToPlane(App.Vector(), face_dir)
            best = None
            for w in cface.slice(face_dir, dist + offset):
                for s in w.Edges:
                    ends = sorted((v.Point - p0).dot(along) for v in s.Vertexes)
                    shared = min(ends[-1], hi) - max(ends[0], lo)
                    if shared > TOL:        # a hole beside the edge parts the line: the wall goes on past it
                        best = (shared, ends[0], ends[-1]) if best is None else \
                            (best[0] + shared, min(best[1], ends[0]), max(best[2], ends[-1]))
            if best is None:
                return found
            # sheet standing beside the edge, over a relief or a slot: the wall ends at its own edge there too
            beside = []
            for w in cface.slice(face_dir, dist - 1e-3):
                for s in w.Edges:
                    ends = sorted((v.Point - p0).dot(along) for v in s.Vertexes)
                    if min(ends[-1], hi) - max(ends[0], lo) <= TOL:
                        beside.append((ends[0], ends[-1]))
            for k, (p, out, a, b) in enumerate(((p0, along * -1, best[1], lo), (p1, along, hi, best[2]))):
                if not stops[k] and (any(min(y, b) - max(x, a) > TOL for x, y in beside)
                                     or b - a > TOL and _rounded(cface, edge, p, out)):
                    stops[k] = True
                    _corners.append((p, out, face_dir, item[6], offset, item[8]))
            lo = max(lo, best[1]) if stops[0] else best[1]
            hi = min(hi, best[2]) if stops[1] else best[2]
        lines.append(Part.LineSegment(p0 + shift + along * lo, p0 + shift + along * hi).toShape())
    if offset >= 0:
        _all_there(mainlist, found[2])
        return found
    inner = engine.InsideEdge(lines)
    _all_there(mainlist, inner)
    for old, new in zip(found[2], inner):
        if old is None:
            changed = True
            continue
        a, b = [v.Point for v in old.Vertexes], [v.Point for v in new.Vertexes]
        if not (all((x - y).Length < TOL for x, y in zip(a, b))
                or all((x - y).Length < TOL for x, y in zip(a, reversed(b)))):
            changed = True
    if not changed:
        return found
    return mainlist, engine.InsideEdge([engine.LineExtend(e, -gap1, -gap2) for e in lines]), inner


def _rise(cface, corner, width):
    """How far a curved outline runs on from the corner, away from the sheet, within the relief's width."""
    point, out, face_dir = corner[:3]
    for e in cface.Edges:
        if e.Curve.TypeId == "Part::GeomLine" or not any((v.Point - point).Length < TOL for v in e.Vertexes):
            continue
        at = [q - point for q in e.discretize(200)]
        if at[0].Length > at[-1].Length:
            at.reverse()
        for q in at:
            if q.dot(out) >= width:
                return max(q.dot(face_dir), 0.0)
    return 0.0


def _cutter(corner, width, deep, thickness, radius, kind, rise=0.0):
    """The relief beside a wall's bend at an inner corner: width into the sheet next to it, deep past the bend.
    rise: where a rounded corner of the sheet leaves the relief; one that stopped short of it left a sliver."""
    point, out, face_dir, thk_dir, offset, angle = corner
    outer = radius + thickness
    a = math.radians(min(max(angle, 1.0), 90.0))
    lift = outer * (1.0 - math.cos(a))
    if lift < thickness:            # a shallow flange: up to where it is clear of the sheet beside it
        reach = outer * math.sin(a) + (thickness - lift) / math.tan(a)
    else:
        reach = outer * math.sin(a)
    low, high = offset - deep, offset + reach
    if -TOL < high < rise:
        high = rise
    at = lambda u, v: point + out * u + face_dir * v
    if kind == "Round":
        r = width / 2.0
        mid = low + r
        shape = [Part.LineSegment(at(0, mid), at(0, high)), Part.LineSegment(at(0, high), at(width, high)),
                 Part.LineSegment(at(width, high), at(width, mid)), Part.Arc(at(width, mid), at(r, low), at(0, mid))]
        wire = Part.Wire([s.toShape() for s in shape])
    else:
        wire = Part.makePolygon([at(0, low), at(0, high), at(width, high), at(width, low), at(0, low)])
    return Part.Face(wire).extrude(thk_dir * thickness)


def _fills(mainlist, meets, offset, thickness):
    """Two walls that stand off from an inner corner leave the sheet's strips under them touching in one line: the
    piece between the strips."""
    ends = {}
    for number, end in meets:
        edge, face_dir, thk_dir = mainlist[number][3], mainlist[number][7], mainlist[number][6]
        p = edge.valueAt((edge.FirstParameter, edge.LastParameter)[end])
        ends.setdefault(tuple(round(x, 5) for x in p), []).append((p, face_dir, thk_dir))
    out = []
    for pair in ends.values():
        if len(pair) != 2:
            continue
        (p, n1, up), (_p, n2, _up) = pair
        if 1.0 + n1.dot(n2) < 1e-3:
            continue
        far = p + (n1 + n2) * (offset / (1.0 + n1.dot(n2)))
        out.append(Part.Face(Part.makePolygon([p, far - n1 * offset, far, far - n2 * offset, p])).extrude(up * thickness))
    return out


OFFSETS = {"Material Outside": lambda t, r, own: 0.0, "Material Inside": lambda t, r, own: -(t + r),
           "Thickness Outside": lambda t, r, own: -r, "Offset": lambda t, r, own: own}


def _seamed(main, names):
    """main and names, with the bends next to the picked edges split off the faces they run into.

    A feature that refines its result (a cut, a hole, Break Corner) joins a bend's end face with the ends of the
    sheet and the wall beside it. The wall builder then takes the whole bend for the end of the edge and cuts it
    away, which left the wall next to it loose."""
    ends = []
    for e in _picked(names, main):
        if getattr(e, "ShapeType", "") != "Edge" or e.Curve.TypeId != "Part::GeomLine":
            continue
        for f in main.ancestorsOfType(e, Part.Face):
            if f.Surface.TypeId == "Part::GeomPlane":
                arcs = [x for x in f.Edges if x.Curve.TypeId == "Part::GeomCircle"]
                ends += [v for v in e.Vertexes if any((v.Point - w.Point).Length < TOL for x in arcs for w in x.Vertexes)]
    if not ends:
        return main, names
    from .smedgegeom import remap
    from .smunfold import Bend, bends_of
    try:
        seams = []
        for inner, outer in bends_of(main):
            bend = Bend(inner, outer, 0.5)
            faces = [bend.seam_face(bend.u0), bend.seam_face(bend.u1)]
            if any(f.distToShape(v)[0] < TOL for f in faces for v in ends):
                seams += faces
        if not seams:
            return main, names
        pieces = main.generalFuse(seams)[0].Solids
        if len(pieces) < 2:
            return main, names
        split = pieces[0].multiFuse(pieces[1:])
        subs = remap(main, split, names)
        if subs is None or not split.isValid() or len(split.Solids) != len(main.Solids) \
                or abs(split.Volume - main.Volume) > 1e-6 * main.Volume:
            return main, names
        return split, subs
    except Exception as error:
        _fw_log("smrelief.py:seamed", error)
        return main, names


def _no_crumbs(solid, main, thickness, reach):
    """solid without the bits of the sheet's corner that the reliefs of two walls beside it cut loose."""
    try:
        loose = sorted(solid.Solids, key=lambda s: -s.Volume)[len(main.Solids):]
        if loose and all(s.Volume <= thickness * reach ** 2 and s.common(main).Volume > s.Volume * (1 - 1e-6) for s in loose):
            return solid.cut(loose)
    except Exception as error:
        _fw_log("smrelief.py:crumbs", error)
    return solid


def _bend(engine, details, original, thk, *args, **kw):
    """SheetMetal's smBend, with the Auto Relief cut where a wall ends at an inner corner. The relief is cut before
    the bend goes on: the bend's end face then stays a face of its own, which the flat pattern needs."""
    main, names = kw.get("MainObject"), kw.get("selFaceNames")
    gaps = (kw.get("gap1", 0.0), kw.get("gap2", 0.0))
    if args or main is None or not names or kw.get("sketch") is not None or kw.get("unfold") or max(gaps) > TOL \
            or max(kw.get("extend1", 0.0), kw.get("extend2", 0.0)) > TOL:
        found = original(thk, *args, **kw)
        if args or main is None:
            return found
        inwards = -min(OFFSETS.get(kw.get("BendType", "Material Outside"), OFFSETS["Offset"])(
            thk, float(kw.get("bendR", 1.0)), kw.get("offset", 0.0)), 0.0)
        return (_no_crumbs(found[0], main, thk, max(gaps) + inwards),) + tuple(found[1:])
    main, names = _seamed(main, names)
    kw = dict(kw, MainObject=main, selFaceNames=names)
    if kw.get("UseReliefFactor", False):
        width = deep = thk * float(kw.get("ReliefFactor", 0.7))
    else:
        width, deep = float(kw.get("reliefW", 0.8)), float(kw.get("reliefD", 1.0))
    radius, angle = float(kw.get("bendR", 1.0)), kw.get("bendA", 90.0)
    offset = OFFSETS.get(kw.get("BendType", "Material Outside"), OFFSETS["Offset"])(thk, radius, kw.get("offset", 0.0))
    del _corners[:]
    _meets.clear()
    found = _bend_details(engine, details, names, main, radius, angle, kw.get("flipped", False), offset, *gaps)
    sheet, meets = main, dict(_meets)
    if _corners and width > TOL:
        kind, sheets = kw.get("reliefType", "Rectangle"), [item[0] for item in found[0]]
        cutters = [_cutter(c, width, deep, thk, radius, kind, max(_rise(f, c, width) for f in sheets)) for c in _corners]
        cut = main.cut(cutters)
        pieces = sorted(cut.Solids, key=lambda s: -s.Volume)[len(main.Solids):]
        # two reliefs that meet cut the corner of the sheet between them loose: it goes too
        if pieces and all(p.Volume <= thk * (abs(offset) + width) ** 2 for p in pieces):
            cut = main.cut(cutters + pieces)
        if not cut.isNull() and len(cut.Solids) == len(main.Solids):
            sheet = cut
    for part in (sheet, main):
        _ready.append(found)
        _meets.update(meets)
        try:
            solid, face = original(thk, **dict(kw, MainObject=part))
        except Exception as error:
            if part is main:
                raise
            _fw_log("smrelief.py:relief", error)
            continue
        finally:
            del _ready[:]
        if offset > TOL and meets:
            try:
                filled = solid.fuse(_fills(found[0], meets, offset, thk))
                if filled.isValid() and len(filled.Solids) == len(solid.Solids):
                    solid = filled
            except Exception as error:
                _fw_log("smrelief.py:fill", error)
        if part is main:
            return _no_crumbs(solid, main, thk, width - min(offset, 0.0)), face
        if not solid.isNull() and solid.isValid() and len(solid.Solids) == len(main.Solids):
            return solid, face


_ready = []         # the bend details smBend is to use (found on the sheet before its reliefs were cut)
def _near(box, other):
    return (box.XMin <= other.XMax + 1e-4 and other.XMin <= box.XMax + 1e-4 and box.YMin <= other.YMax + 1e-4
            and other.YMin <= box.YMax + 1e-4 and box.ZMin <= other.ZMax + 1e-4 and other.ZMin <= box.ZMax + 1e-4)


def _on_one_plane(a, b):
    """Two flat faces on one plane. Others can cross in a line, but they share no face."""
    p, q = getattr(a, "Surface", None), getattr(b, "Surface", None)
    if type(p) is not Part.Plane or type(q) is not Part.Plane:
        return True             # not looked at here
    return p.Axis.cross(q.Axis).Length < 1e-5 and abs((q.Position - p.Position).dot(p.Axis)) < 1e-4


# SheetMetal's searches intersect a face with every face of the part: only those that can meet it are left. In the
# window each intersection also runs FreeCAD's progress bar, which takes longer than the intersection
def _modified_face(Face, obj):
    box, face = Face.BoundBox, None
    for face in obj.Faces:
        if _near(box, face.BoundBox) and _on_one_plane(face, Face):
            met = face.common(Face)
            if met.Faces and face.Area == met.Faces[0].Area:
                break
    return face


def _get_face(Faces, obj):
    faces = [("Face%d" % i, f, f.BoundBox) for i, f in enumerate(obj.Faces, 1)]
    return [name for Face in Faces for box in (Face.BoundBox,) for name, f, b in faces
            if _near(box, b) and _on_one_plane(f, Face) and f.common(Face).Faces]


def _crossing(edge, other):
    """The point where two edges cross, or None."""
    import SheetMetalCmd as engine
    if hasattr(engine, "lineMeet"):         # not in the SheetMetal add-on, when that is installed
        return engine.lineMeet(edge, other)
    found = edge.section(other).Vertexes
    return found[0].Point if found else None


def _beyond(edge, other, out):
    """The part of edge that lies on the out side of other, which crosses it."""
    meets = _crossing(edge, other)
    a, b = edge.Vertexes[0].Point, edge.Vertexes[-1].Point
    if (b - a).dot(out) > 0:
        a = meets
    else:
        b = meets
    return Part.makeLine(a, b) if (b - a).Length > TOL else None


def _inside_edges(edges, outs=None):
    """The moved edges stopped where they cross each other. With the way out of each, the part beyond the other flange
    stays: the longest one was kept, on a short edge the wrong one."""
    import BOPTools.JoinAPI
    out = []
    for i, e in enumerate(edges):
        for j, other in enumerate(edges):
            if i != j and e is not None and _near(e.BoundBox, other.BoundBox) \
                    and _crossing(e, other) is not None:
                if outs is not None and abs(outs[j].dot((e.Vertexes[-1].Point - e.Vertexes[0].Point).normalize())) > TOL:
                    e = _beyond(e, other, outs[j])
                    continue
                try:
                    e = BOPTools.JoinAPI.cutout_legacy(e, other, tolerance=0.0)     # None: nothing is left of it
                except ValueError:          # two parts of one length
                    e = e.cut(other).Edges[0]
        out.append(e)
    return out


def _runs_in(edge, other):
    """A straight edge in the plane of a flat face, or on the line of another straight edge. Any other one can cross
    it, but no part of the edge lies on it."""
    ends = [v.Point for v in edge.Vertexes]
    line, on = edge.Curve, getattr(other, "Surface", None) or getattr(other, "Curve", None)
    if type(line) is Part.Line and type(on) is Part.Plane:
        return all(abs((p - on.Position).dot(on.Axis)) < 1e-4 for p in ends)
    if type(line) is Part.Line and type(on) is Part.Line:
        return all((p - on.Location).cross(on.Direction).Length < 1e-4 for p in ends)
    return True                 # not looked at here


def _intersecting_edge(Face, obj):
    box, edge = Face.BoundBox, None
    for edge in obj.Edges:
        if not edge.Degenerated and _near(box, edge.BoundBox) and _runs_in(edge, Face) and edge.common(Face).Edges:
            break
    return edge


_patched = {}


def patch():
    """Puts the inner corners right in SheetMetal's wall builder (Edge Flange, Miter Flange, Hem)."""
    if _patched:
        return
    import SheetMetalCmd as engine
    details, bend, miter = engine.getBendetail, engine.smBend, engine.smMiter
    _patched["getBendetail"], _patched["smBend"], _patched["smMiter"] = details, bend, miter

    def getBendetail(names, main, radius, angle, flipped, offset, gap1, gap2):
        if _ready:
            return _ready[0]
        return _bend_details(engine, details, names, main, radius, angle, flipped, offset, gap1, gap2)

    def smBend(thk, *args, **kw):
        try:
            return _bend(engine, details, bend, thk, *args, **kw)
        finally:
            _meets.clear()

    def smMiter(mainlist, trimedgelist, **kw):
        if not _meets:
            return miter(mainlist, trimedgelist, **kw)
        try:
            lists = miter(mainlist, trimedgelist, **kw)
        except Exception as error:
            _fw_log("smrelief.py:miter", error)
            lists = tuple([0.0] * len(mainlist) for _k in range(6))
        return _meet(lists, mainlist, trimedgelist, kw)
    engine.getBendetail, engine.smBend, engine.smMiter = getBendetail, smBend, smMiter
    engine.smModifiedFace, engine.smGetFace, engine.InsideEdge = _modified_face, _get_face, _inside_edges
    engine.SheetMetalTools.smGetIntersectingEdge = _intersecting_edge
    try:
        import SheetMetalHem
        SheetMetalHem.smBend = smBend
    except Exception as error:
        _fw_log("smrelief.py:hem", error)
