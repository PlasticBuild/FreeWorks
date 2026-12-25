# SPDX-License-Identifier: LGPL-2.1-or-later
"""Hole callouts and the Hole Table for holes made by assembly features (Hole Wizard, Simple Hole, Hole Series).

A hole of a part reads its callout from the Hole Wizard's own choices on the hole (drawannot.wizard_callout). An assembly feature
keeps the same choices as its Spec (Hole Wizard, Hole Series) or its Diameter (Simple Hole): this reads them the same way, so a
drawing of the assembly calls out "4X ⌀6.60 THRU ALL" / "⌴ ⌀11.00 ↧ 6.40" / "M6x1 - 6H ↧ 12.00" for them as it does for a part:
in the drawing's unit and decimals, with the copies a pattern or a mirror makes, for a hole of a subassembly, and where an
exploded view shows the part.
"""
import json
import math

import FreeCAD as App

V = App.Vector
KINDS = ("Wizard", "Hole", "Series")


class _Q:
    def __init__(self, v):
        self.Value = float(v)


class _Shim:
    """What holespec.callout_lines reads from a hole: its HoleWizardSpec and the sizes the hole has."""

    def __init__(self, spec):
        from . import asmfeature as af, asmholekinds, holeoptions
        self.HoleWizardSpec = json.dumps(spec)
        if asmholekinds.thread_removed(spec):       # (called out with its tap drill all the same)
            spec = dict(spec, thread_option="cosmetic")
        self.SWStyleKind = holeoptions.HOLE_OPTIONS.internal
        self.Hole, self.InList = self, [self]       # (the Options' countersinks: a feature after the hole in a part)
        try:
            d = af.hole_dims(dict(spec))
            self.Diameter = _Q(d["diameter"])
            self.HoleCutDiameter = _Q(d["cut_diameter"])
            self.HoleCutDepth = _Q(d["cut_depth"])
            self.HoleCutCountersinkAngle = _Q(d["csk_angle"])
            if not d["through"]:
                self.Depth = _Q(d["depth"])
            if "legacy" in d:
                self.HoleType, self.ThroughAll, self.TaperAngle = d["legacy"], d["through"], d["taper"]
                self.HeadDiameter, self.HeadDepth, self.HeadAngle = d["cut_diameter"], d["cut_depth"], d["csk_angle"]
        except Exception as error:
            App.Console.PrintLog("FreeCAD: assembly hole sizes: %s\n" % error)


def _suppressed(o):
    try:
        return bool(getattr(o, "Suppressed", False))
    except Exception:
        return False


def _spec_dims(spec):
    """(through hole radius, rim radius) of one Hole Wizard choice: the circles its holes show in a view."""
    from . import asmfeature as af
    d = af.hole_dims(dict(spec))      # (a copy: the Hole Wizard's apply may touch the choices it is given)
    rs = [d["diameter"] / 2.0]
    if d["cut"] and d["cut_diameter"] > d["diameter"]:
        rs.append(d["cut_diameter"] / 2.0)
    for key in ("near", "under", "far"):
        if d.get(key):
            rs.append(d[key][0] / 2.0)
    return rs


def _parts(feat):
    """[(spec, circles' radii)] of the feature: one for a Wizard, the parts of a Series (first, middle, last); for a
    Simple Hole there is no spec."""
    from . import asmfeature as af
    kind = getattr(feat, af.FEATURE_PROP)
    if kind == "Hole":
        return [(None, [_value(feat, "Diameter") / 2.0])]
    spec = json.loads(feat.Spec or "{}")
    if not spec:
        return []
    if kind == "Wizard":
        return [(spec, _spec_dims(spec))]
    middle, last = af.series_parts(feat)
    parts = [spec]
    parts.append(dict(spec, **dict(middle, kind="Hole", type="Screw Clearances", end="Through All")))
    if last.get("kind") == "Straight Tap":
        parts.append(dict(spec, **dict(last, kind="Straight Tap", type=last.get("type") or "Tapped hole")))
    else:
        parts.append(dict(spec, **dict(last, kind="Hole", type=last.get("type") or "Screw Clearances")))
    return [(p, _spec_dims(p)) for p in parts]


def _value(feat, name):
    v = getattr(feat, name, 0.0)
    return float(getattr(v, "Value", v) or 0.0)


def _points(feat):
    """[(point, normal)] of the axes of a feature's holes. A slot has two, those of its round ends."""
    from . import asmfeature as af, asmholekinds
    if getattr(feat, af.FEATURE_PROP) == "Hole":
        return [(V(feat.Point), V(feat.Normal))]
    spec = json.loads(feat.Spec or "{}")
    pts = [V(p) for p in (feat.Points or [])]
    normals = [V(*n) for n in (spec.get("normals") or [])]
    if len(normals) != len(pts):
        normals = [V(feat.Normal)] * len(pts)
    if asmholekinds.slot(spec):
        dims = af.hole_dims(spec)
        return [(p + end, n) for p, n in zip(pts, normals) for end in asmholekinds.slot_ends(spec, dims, n)]
    return list(zip(pts, normals))


def _made(feat, asm):
    """[(the hole, point, direction)] of what a feature makes: its own holes, or a pattern's copies of others."""
    from . import asmfeature as af, asmfpattern, asmthreads
    if getattr(feat, af.FEATURE_PROP, "") in KINDS:
        return [(feat, p, n) for p, n in _points(feat)]
    if not asmfpattern.is_pattern(feat):
        return []
    seeds = [hole for f in feat.Sources if f is not feat for hole in _made(f, asm)]
    return [(f, *asmthreads.copied(move, p, n)) for move in (asmthreads.moves(feat, asm) if seeds else ()) for f, p, n in seeds]


def _across(way):
    """Two directions square to way and to each other. (The same ones for way and against it.)"""
    big = max((way.x, way.y, way.z), key=abs)
    way = way * (-1.0 if big < 0 else 1.0)
    u = way.cross(V(1, 0, 0) if abs(way.x) < 0.9 else V(0, 1, 0)).normalize()
    return u, way.cross(u)


class Holes:
    """The holes made in the assemblies that a view shows, where it shows them."""
    CELL = 1.0          # mm

    def __init__(self, view):
        from . import asmfeature as af, drawannot, drawviews
        self.spots = {}         # {hole: the different places of it and its copies}
        self.parts = {}         # {hole: its _parts}
        self.lines = []         # [(which one: (hole, its number, assembly shown), point, direction)]
        self._cells = {}        # {direction: {cell across it: [(which one, u, v)]}}
        mirrored = drawviews.mirrors_of(view)       # (a mirrored view is a shape of the drawing's own)
        for source in drawviews.source_shapes(view) if mirrored else drawviews.whole_shapes(view):
            if source.TypeId == "PartDesign::Body":
                continue
            for asm, places in drawannot._shown_parts(source, view)[2].items():
                # (an assembly in it stands at each place once; the view's own one where an exploded view moved its parts)
                moved = asm is source
                self._add(asm, [(0 if moved else i, at) for i, at in enumerate(places)],
                          [f for f in af.features(asm) if not _suppressed(f)])

    def _add(self, asm, places, features):
        from . import asmholekinds
        for feat in features:
            try:
                made = [(f, p, n.normalize()) for f, p, n in _made(feat, asm) if n.Length > 1e-9]
                points = iter(made)
                for f, p, _n in points:
                    if f not in self.parts:
                        self.parts[f] = _parts(f)
                    here = [p]
                    if any(spec and asmholekinds.slot(spec) for spec, _radii in self.parts[f]):
                        here.append(next(points)[1])        # (a slot's other end follows it)
                    self.spots.setdefault(f, set()).add(frozenset(tuple(round(x + 0.00012345, 3) for x in q) for q in here))
                self.lines += [((f, (feat, i), k), at.multVec(p), at.Rotation.multVec(n))
                               for k, at in places for i, (f, p, n) in enumerate(made)]
            except Exception as error:
                App.Console.PrintLog("FreeCAD: assembly holes: %s\n" % error)

    def _on(self, at, way):
        """The holes on the line through at along way."""
        key = tuple(round(x, 5) for x in way)
        u, v = _across(way)
        if key not in self._cells:
            cells = self._cells[key] = {}
            for which, p, n in self.lines:
                if abs(abs(n.dot(way)) - 1) < 1e-4:
                    a, b = p.dot(u), p.dot(v)
                    cells.setdefault((round(a / self.CELL), round(b / self.CELL)), []).append((which, a, b))
        a, b = at.dot(u), at.dot(v)
        i, j = round(a / self.CELL), round(b / self.CELL)
        return [which for k in (i - 1, i, i + 1) for m in (j - 1, j, j + 1)
                for which, a2, b2 in self._cells[key].get((k, m), ()) if math.hypot(a2 - a, b2 - b) < 1e-3]

    def _find(self, at, way, radius):
        from . import asmholekinds
        here = [(which, spec, radii) for which in (self._on(at, V(way).normalize()) if self.lines else ())
                for spec, radii in self.parts[which[0]]]
        for which, spec, radii in here:
            if any(abs(r - radius) < 1e-4 for r in radii):
                return which, spec
        for which, spec, radii in here:             # the narrow end of a hole with a taper
            if radius < radii[0] and asmholekinds.tapered(spec):
                return which, spec
        return None, None

    def find(self, at, way, radius):
        """(hole, its choices) of the hole with a circle of that radius on the line, or None."""
        which, spec = self._find(at, way, radius)
        return (which[0], spec) if which else None

    def which(self, at, way, radius):
        """What tells that hole from the others and from its copies, or None."""
        return self._find(at, way, radius)[0]

    def radii(self):
        return [r for parts in self.parts.values() for _spec, rs in parts for r in rs]


def radii(view):
    """The radii of the circles the assembly features' holes show (drawannot._wizard_radii)."""
    return Holes(view).radii()


def _simple_lines(feat, factor, digits):
    from . import holespec
    depth = _value(feat, "Depth")
    through = (feat.EndCondition or "Through All") != "Blind" or depth <= 0
    size = lambda mm: holespec._length_text(mm, factor, digits)
    return ["⌀%s %s" % (size(_value(feat, "Diameter")), "THRU ALL" if through else "↧ %s" % size(depth))]


def callout(view, at, way, radius, digits=None, holes=None):
    """The hole callout text of the assembly feature's hole of that radius on a line of the document, or None. holes: the
    view's Holes, when they are known. digits: decimals, in the drawing's unit (None: two, in millimetres, as for a part)."""
    from . import drawannot, holespec
    holes = Holes(view) if holes is None else holes
    hit = holes.find(at, way, radius)
    if hit is None:
        return None
    hole, spec = hit
    options = {"factor": 1.0, "digits": 2} if digits is None else {"factor": drawannot._drawing_factor(view.Document), "digits": digits}
    lines = _simple_lines(hole, **options) if spec is None else holespec.callout_lines(_Shim(dict(spec)), **options)
    if not lines:
        return None
    count = len(holes.spots[hole])
    return "\n".join((["%dX %s" % (count, lines[0])] if count > 1 else lines[:1]) + lines[1:]).replace("%", "%%")


def owner(view, at, way, radius, holes=None):
    """The assembly feature whose hole shows the circle (a drill circle or a counterbore / countersink rim), or None."""
    hit = (Holes(view) if holes is None else holes).find(at, way, radius)
    return hit[0] if hit else None
