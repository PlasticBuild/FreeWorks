"""The standard mates on round faces, edges and points, put where SolidWorks puts them.

FreeCAD's assembly solver holds a mate well once the components are near it, but from further away,
or with the two picks in the order it does not expect, it stops, lands elsewhere or crashes FreeCAD
(two circular edges, a cylinder's Distance, a vertex on an edge...). SolidWorks moves the free
component the least way onto the mate. That move is made here first and the solver then only
confirms it. Two flat faces, Concentric and Angle keep their own way (asmcore.add_mate).

A Distance is also turned into FreeCAD's number here: SolidWorks measures between axes (or to the
near or far sides, see KINDS), FreeCAD between the sides, and only to one side of a flat face."""
import math

import FreeCAD as App

from . import asmcore as ac

V = App.Vector

DIST_KIND_PROP = "FwDistanceKind"       # Distance on a round face: what is measured (empty: Center to Center)
FACE_PROP = "FwRoundPick"               # "1 Face3": the round face picked, where the joint names its circular edge
CENTRE = "Center to Center"
CUSTOM = "Custom Distance"
KINDS = {"Minimum Distance": "Minimum", "Maximum Distance": "Maximum"}
SIGN = {"Center": 0.0, "Minimum": 1.0, "Maximum": -1.0}      # times the radius: from what is typed to the axes

ON_LINE = 1e-4      # a point on an edge: at exactly 0 from it FreeCAD's solver has no way to turn and gives up

ORDER = ("plane", "cylinder", "cone", "line", "circle", "ball", "point")      # FreeCAD's solver: the first of a pair in this order
SPOTS = ("ball", "point")       # held by a place alone: the component is free to turn about it
TILT_PROP = "FwFreeTilt"        # a Concentric on such a pick lets its component tilt (tilts)


def element_kind(shape):
    """The pick as FreeCAD's solver tells them apart, or None for one this module leaves alone."""
    try:
        if shape.ShapeType == "Face":
            return {"Part::GeomPlane": "plane", "Part::GeomCylinder": "cylinder", "Part::GeomSphere": "ball",
                    "Part::GeomCone": "cone"}.get(shape.Surface.TypeId)
        if shape.ShapeType == "Edge":
            g = ac.geometry(shape)
            return None if g is None else "circle" if g[0] == "axis" else "line"
        return "point" if shape.ShapeType == "Vertex" else None
    except Exception:
        return None


def _kinds(refs):
    return [element_kind(ac.element(c, e)) for c, e in refs]


def _refs(joint):
    return [(r[0], r[1][0]) for r in (joint.Reference1, joint.Reference2)]


class _Ball(tuple):
    """asmcore.geometry() of a spherical face, with its radius."""
    radius = 0.0


def _seen(shape, kind=None):
    """asmcore.geometry(), and the radius of a spherical face with it."""
    g = ac.geometry(shape)
    if g is not None and (kind or element_kind(shape)) == "ball":
        g = _Ball(g)
        g.radius = float(shape.Surface.Radius)
    return g


def _radius(g, kind):
    return g[3] if kind in ("cylinder", "circle") else getattr(g, "radius", 0.0)


def holdable(kind, pair):
    """True when FreeCAD's solver has a joint that holds this mate on a spherical or conical face, or a point on
    an axis. For the other pairs it takes a flat face in place of the round one, and says that it solved."""
    pair = set(pair)
    if kind == "Concentric":
        return "plane" not in pair and pair != {"point"}
    if "cone" in pair:
        return kind in ("Parallel", "Perpendicular") and not pair & set(SPOTS) or kind == "Coincident" and pair == {"cone"}
    if kind == "Tangent":
        return pair <= {"plane", "cylinder", "ball"} or pair == {"cylinder", "line"}
    if "ball" in pair:
        return kind in ("Coincident", "Distance") and pair <= {"plane", "cylinder", "ball", "point"}
    return True


def joint_for(kind, ref1, ref2):
    """FreeCAD's joint for the Concentric of two spherical faces (or one and a point), and for two conical faces
    Coincident, one in the other as two circular edges are. None for any other mate."""
    pair = _pair(ref1, ref2)
    if kind == "Coincident":
        return "Revolute" if pair == ["cone", "cone"] else None
    return "Ball" if kind == "Concentric" and "ball" in pair and set(pair) <= set(SPOTS) else None


def tilts(joint):
    """A Concentric of a spherical face or a point with an axis: the component is free to tilt about it."""
    if ac.mate_type(joint) != "Concentric" or getattr(joint, "JointType", "") != "Cylindrical":
        return None
    kinds = _kinds(_refs(joint))
    spots = [i for i in (0, 1) if kinds[i] in SPOTS]
    return spots[0] if len(spots) == 1 and None not in kinds else None


def set_tilt(joint):
    """That noted on a mate made or edited now. (One from before 0.5.5 also holds the way the component stands,
    and goes on doing so: what it is part of was made with that.)"""
    if tilts(joint) is not None:
        if TILT_PROP not in joint.PropertiesList:
            joint.addProperty("App::PropertyBool", TILT_PROP, "FreeCAD", "Concentric on a point: free to tilt")
            joint.setPropertyStatus(TILT_PROP, "Hidden")
        setattr(joint, TILT_PROP, True)
        loosen(joint)
    elif getattr(joint, TILT_PROP, False):
        setattr(joint, TILT_PROP, False)
        with ac._frames_only():
            joint.Offset1 = App.Placement(joint.Offset1.Base, App.Rotation())
            joint.Offset2 = App.Placement(joint.Offset2.Base, App.Rotation())
            joint.Proxy.updateJCSPlacements(joint)


def loosen(joint):
    """Before a solve: FreeCAD's Cylindrical joint lines up the two mate frames, so the point's frame is turned
    along the axis from the way its component stands now. The solve then leaves the component standing like that."""
    try:
        i = tilts(joint) if getattr(joint, TILT_PROP, False) else None
        if i is None:
            return
        name, axis = "Offset%d" % (i + 1), ac.geometry(ac.element(*_refs(joint)[1 - i]))[2]
        z = _frame_axis(joint, i + 1)
        aim = V(axis).normalize() * (1 if z.dot(axis) >= 0 else -1)
        if (aim - z).Length < 1e-10:
            return
        off = getattr(joint, name)
        from . import leastturn
        turn = leastturn.onto(z, aim)
        own = _frame_turn(joint, i + 1).multiply(off.Rotation.inverted())       # the frame without its own turn
        with ac._frames_only():
            setattr(joint, name, App.Placement(off.Base, own.inverted().multiply(turn).multiply(own).multiply(off.Rotation)))
            joint.Proxy.updateJCSPlacements(joint)
    except Exception as error:
        App.Console.PrintLog("FreeCAD: free to tilt: %s\n" % error)


def covers(kind, refs):
    """True for a mate placed here."""
    if kind not in ("Coincident", "Distance", "Tangent", "Parallel", "Perpendicular", "Concentric"):
        return False
    if any(ac._datum_plane(c, e) is not None for c, e in refs):
        return False        # an origin plane has no face for the solver: its own ways are in asmcore
    pair = _kinds(refs)
    if None in pair or pair == ["plane", "plane"] or set(pair) == {"circle", "cylinder"}:
        return False
    if kind == "Concentric" and not set(pair) & set(SPOTS):
        return False
    return holdable(kind, pair)


def connectors(kind, refs):
    """[(component, element), ...] in the order FreeCAD's solver takes them, and the round face a circular
    edge stands in for ((1|2, its element) or None): the solver has no distance from a cylinder to a line,
    it has one from a circle to a line."""
    pair = _kinds(refs)
    refs = [refs[i] for i in sorted((0, 1), key=lambda i: ORDER.index(pair[i]))]
    if kind in ("Coincident", "Distance", "Tangent") and set(pair) == {"cylinder", "line"}:
        edge = ac.circle_edge(*refs[0])
        if edge is not None:
            return [refs[1], (refs[0][0], edge)], (2, refs[0][1])
    return refs, None


def _pair(ref1, ref2):
    try:
        return sorted(_kinds([(c, e if isinstance(e, str) else (e or [""])[0]) for c, e in (ref1, ref2)]))
    except Exception:       # a pick this module does not know (None among the kinds)
        return []


def two_circles(ref1, ref2):
    return _pair(ref1, ref2) == ["circle", "circle"]


def face_and_axis(ref1, ref2):
    return _pair(ref1, ref2) in (["cylinder", "plane"], ["circle", "plane"], ["line", "plane"], ["cone", "plane"])


def connect(joint, kind, refs):
    """The two picks on a joint FreeCAD's solver holds, no component moved."""
    refs, face = connectors(kind, refs)
    joint.Reference1, joint.Reference2 = [[c, [e, e]] for c, e in refs]
    note_face(joint, face)
    joint.Proxy.updateJCSPlacements(joint)


def reconnect(joint, kind):
    """The same for a mate changed to another type. True for a mate placed here."""
    try:
        if ac._offset_frames(joint) or _midpoints(joint):
            return False
        refs = picked(joint)
        placed = covers(kind, refs)
        if (connectors(kind, refs)[0] if placed else refs) != _refs(joint):
            with ac._no_creation_solve():
                if placed:
                    connect(joint, kind, refs)
                else:
                    joint.Reference1, joint.Reference2 = [[c, [e, e]] for c, e in refs]
                    note_face(joint, None)
                    joint.Proxy.updateJCSPlacements(joint)
        return placed
    except Exception as error:
        App.Console.PrintLog("FreeCAD: mate references: %s\n" % error)
        return False


def _midpoints(joint):
    """A Coincident of two points, one the middle of an edge: FreeCAD's Ball joint. (So is the Concentric of two
    spherical faces, which is placed here.)"""
    return getattr(joint, "JointType", "") == "Ball" and ac.mate_type(joint) != "Concentric"


def picked(joint):
    """The mate's two picks as they were picked: [(component, element), ...]."""
    refs = _refs(joint)
    note = str(getattr(joint, FACE_PROP, "") or "").split(" ", 1)
    if len(note) == 2 and note[0] in ("1", "2"):
        i = int(note[0]) - 1
        refs[i] = (refs[i][0], note[1])
    return refs


def note_face(joint, face):
    if face is None and FACE_PROP not in joint.PropertiesList:
        return
    if FACE_PROP not in joint.PropertiesList:
        joint.addProperty("App::PropertyString", FACE_PROP, "FreeCAD", "The round face picked")
        joint.setPropertyStatus(FACE_PROP, "Hidden")
    setattr(joint, FACE_PROP, "%d %s" % face if face else "")


# --------------------------------------------------------------------- Distance: SolidWorks' and FreeCAD's numbers
class Value(float):
    """A Distance as SolidWorks shows it, with what it measures: a mate made again from it is the same mate."""
    kind = None


def of_kind(value, kind):
    v = Value(value)
    v.kind = kind
    return v


def _measure(joint):
    """(picks' kinds, the radii FreeCAD adds, the radii Minimum / Maximum count from) or None."""
    try:
        refs = _refs(joint)
        shapes = [ac.element(c, e) for c, e in refs]
        kinds = [element_kind(s) for s in shapes]
        if None in kinds or "cone" in kinds or any(ac._datum_plane(c, e) is not None for c, e in refs):
            return None
        note = str(getattr(joint, FACE_PROP, "") or "")[:1]
        radii = [_radius(_seen(s, k), k) for s, k in zip(shapes, kinds)]
        faces = [r if k == "cylinder" or note == str(i) else 0.0 for i, (r, k) in enumerate(zip(radii, kinds), 1)]
        if "point" in kinds or "plane" in kinds:        # to a circular edge: from its plane or centre, no radius
            radii = [0.0 if k == "circle" else r for r, k in zip(radii, kinds)]
        return kinds, radii, faces
    except Exception:
        return None


def _never_held(joint, number, radii):
    """A Flip dimension between axes, edges or points saved before 0.5.5 is a number no two axes can be apart.
    FreeCAD's solver holds that much the other way round for some picks and nothing for the others: True there."""
    at = number + sum(radii)
    if at > -1e-6:
        return False
    return abs(_axes_apart(*[ac.geometry(ac.element(c, e)) for c, e in _refs(joint)]) + at) > 0.01


def renew(joint):
    """That number made the one for the value typed, on the other side (before a solve)."""
    number = float(getattr(joint.Distance, "Value", joint.Distance))
    m = _measure(joint) if number < 0 else None
    if m is not None and not is_signed(m[0]) and number + sum(m[1]) < -1e-6:
        value = shown(joint, number, ac.distance_side(joint))
        ac.set_distance_side(joint, -1 if value < 0 else 1)
        joint.Distance = raw(joint, value, 1)


def is_signed(kinds):
    """FreeCAD's Distance has two sides only from a flat face (or a circular edge's plane)."""
    return "plane" in kinds or set(kinds) == {"circle", "point"}


def round_radii(refs):
    """The two picks' radii for the Center / Minimum / Maximum choices (None for a pick without a round
    face), or None when the picks have no such choice: SolidWorks shows it for a cylindrical face with
    another one, an axis, an edge or a point."""
    try:
        kinds = _kinds(refs)
        if "cylinder" not in kinds or None in kinds or set(kinds) & {"plane", "ball", "cone"}:
            return None
        return [ac.geometry(ac.element(c, e))[3] if k == "cylinder" else None for (c, e), k in zip(refs, kinds)]
    except Exception:
        return None


def distance_kind(joint):
    return str(getattr(joint, DIST_KIND_PROP, "") or CENTRE)


def _sides(kind):
    return (kind.partition(":")[2].split(",") + ["Center"] * 2)[:2]


def condition(joint):
    """What a Distance opened for editing measures: (the choice, [the side of each pick])."""
    kind = distance_kind(joint)
    return kind.partition(":")[0], [s if s in SIGN else "Center" for s in _sides(kind)]


def rule(kind, sides, refs):
    """The choice as the mate keeps it. Custom Distance has a side for each pick, in the joint's order."""
    if kind != CUSTOM:
        return kind
    if connectors("Distance", refs)[0][0][0] != refs[0][0]:
        sides = sides[::-1]
    return "%s:%s" % (kind, ",".join(sides))


def _axes_apart(g1, g2):
    """The shortest way between two axes, an axis and a point, or two points."""
    d, d1, d2 = g2[1] - g1[1], g1[2] if len(g1) > 2 else V(), g2[2] if len(g2) > 2 else V()
    if d1.cross(d2).Length > 1e-6 * max(1.0, d1.Length * d2.Length):
        return abs(d.dot(d1.cross(d2).normalize()))
    axis = d1 if d1.Length > 1e-9 else d2
    return d.cross(axis.normalize()).Length if axis.Length > 1e-9 else d.Length


def measured(refs, kind=CENTRE, sides=()):
    """The Distance the picks are at now, as round_radii()'s choices count it (None: not theirs)."""
    radii = round_radii(refs)
    if radii is None:
        return None
    apart = _axes_apart(*[ac.geometry(ac.element(c, e)) for c, e in refs])
    signs = [SIGN.get(s, 0.0) for s in sides] if kind == CUSTOM else [SIGN.get(KINDS.get(kind), 0.0)] * 2
    return max(0.0, apart - sum(s * (r or 0.0) for s, r in zip(signs, radii)))


def _signs(joint, kind):
    """How many radii of each pick lie between what is measured and the axes."""
    if kind.startswith(CUSTOM + ":"):
        return [SIGN.get(s, 0.0) for s in _sides(kind)]
    return [SIGN[KINDS[kind]] if kind in KINDS else 0.0] * 2


def set_kind(joint, kind):
    kind = "" if kind in (None, CENTRE) else kind
    if DIST_KIND_PROP not in joint.PropertiesList:
        if not kind:
            return
        joint.addProperty("App::PropertyString", DIST_KIND_PROP, "FreeCAD", "Distance: what is measured")
        joint.setPropertyStatus(DIST_KIND_PROP, "Hidden")
    setattr(joint, DIST_KIND_PROP, kind)


def raw(joint, value, side):
    """FreeCAD's number for SolidWorks' value (negative: Flip dimension) held on side (+1 / -1)."""
    if getattr(value, "kind", None) is not None:
        set_kind(joint, value.kind)
    m = _measure(joint)
    value = float(value or 0.0)
    if m is None or m[0] == ["plane", "plane"]:
        return value * side
    kinds, radii, faces = m
    if is_signed(kinds):
        # from a flat face to the near side of a round one, on either side of the face
        at = value * side
        return at if at >= 0 else at - 2.0 * sum(radii)
    if "ball" in kinds:
        return abs(value)       # between the two round faces, as FreeCAD counts it
    signs = _signs(joint, distance_kind(joint))
    centre = abs(abs(value) + sum(s * r for s, r in zip(signs, faces)))
    return centre - sum(radii)


def shown(joint, number, side):
    """SolidWorks' value for FreeCAD's number: the other way round of raw()."""
    m = _measure(joint)
    if m is None or m[0] == ["plane", "plane"]:
        return of_kind(number * side, None)
    kinds, radii, faces = m
    if is_signed(kinds):
        at = number if number >= 0 else min(0.0, number + 2.0 * sum(radii))
        return of_kind(at * side, None)
    kind = distance_kind(joint)
    if "ball" in kinds:
        return of_kind(abs(number) * side, None)
    if _never_held(joint, number, radii):
        return of_kind(number * side, kind)
    v = abs(number + sum(radii)) - sum(s * r for s, r in zip(_signs(joint, kind), faces))
    return of_kind(v * side, kind)


def signed(joint):
    m = _measure(joint)
    return m is None or is_signed(m[0])


def turned(joint):
    """Flip dimension on a Distance between axes and points: the other side of them."""
    return ac.mate_type(joint) == "Distance" and not signed(joint) and ac.distance_side(joint) < 0


def _hollow(shape):
    """A hole's face (its normal points to its axis)."""
    u0, u1, v0, v1 = shape.ParameterRange
    u, v = (u0 + u1) / 2.0, (v0 + v1) / 2.0
    s = shape.Surface
    out = shape.valueAt(u, v) - s.Center
    if s.TypeId != "Part::GeomSphere":
        out = _across(out, V(s.Axis).normalize())
    return shape.normalAt(u, v).dot(out) < 0


def touching(joint, kind):
    """FreeCAD's number for a Coincident or Tangent: a round face stays on the side of the flat face it is
    on (FreeCAD's 0 is always the front), a pin touches a wider hole from inside."""
    m = _measure(joint)
    if m is None:
        return 0.0
    if kind == "Coincident" and m[0] == ["line", "point"]:
        return ON_LINE
    if kind == "Tangent" and m[0] in (["cylinder", "cylinder"], ["cylinder", "ball"], ["ball", "ball"]):
        try:
            hollow = [_hollow(ac.element(c, e)) for c, e in _refs(joint)]
        except Exception:
            return 0.0
        if hollow[0] != hollow[1] and m[1][hollow.index(True)] > m[1][hollow.index(False)] - 1e-9:
            return max(ON_LINE, abs(m[1][0] - m[1][1])) - sum(m[1])
        return 0.0
    if kind != "Tangent" or set(m[0]) not in ({"plane", "cylinder"}, {"plane", "ball"}) or side_now(joint) != -1:
        return 0.0
    return -2.0 * sum(m[1])


def side_now(joint):
    """The side of the flat face the other pick is on now (+1 / -1), None where there is none to tell."""
    try:
        refs = _refs(joint)
        shapes = [ac.element(c, e) for c, e in refs]
        kinds, (g1, g2) = [element_kind(s) for s in shapes], [ac.geometry(s) for s in shapes]
        if kinds == ["plane", "plane"] or None in kinds or not is_signed(kinds):
            return None
        first = 0 if kinds[0] in ("plane", "circle") and kinds != ["circle", "plane"] else 1
        d = (g1, g2)[1 - first][1] - (g1, g2)[first][1]
        return -1 if _frame_axis(joint, first + 1).dot(d) < -1e-6 else 1
    except Exception:
        return None


def _frame_axis(joint, i):
    """The way FreeCAD's solver counts a distance from pick i (1 | 2): its joint frame's Z."""
    return _frame_turn(joint, i).multVec(V(0, 0, 1))


def _frame_turn(joint, i):
    """How pick i's joint frame is turned, in the assembly's coordinates like every element here (the assembly
    itself can be moved or turned)."""
    import UtilsAssembly
    ref = getattr(joint, "Reference%d" % i)
    out = UtilsAssembly.getJcsGlobalPlc(getattr(joint, "Placement%d" % i), ref).Rotation
    top = up = ref[0].getParentGeoFeatureGroup()
    while up is not None:           # through a flexible subassembly, whose components are moved one by one
        top, up = up, up.getParentGeoFeatureGroup() if up.TypeId == "Assembly::AssemblyLink" else None
    return out if top is None else top.getGlobalPlacement().Rotation.inverted().multiply(out)


def holds(joint, s1, s2, tol):
    """A Coincident, Distance or Tangent on round faces, edges and points holds where they are now; None for one not
    told here (two flat faces, an edge or a point on a flat face)."""
    kind, kinds = ac.mate_type(joint), [element_kind(s1), element_kind(s2)]
    g1, g2 = _seen(s1, kinds[0]), _seen(s2, kinds[1])
    if None in kinds or [ORDER.index(k) for k in kinds] != sorted(ORDER.index(k) for k in kinds) \
            or kinds == ["plane", "plane"]:
        return None
    if kind == "Coincident" and kinds in (["circle", "circle"], ["cone", "cone"]) and joint.JointType != "Revolute":
        return None             # made before 0.5.5: held side by side
    if ("ball" in kinds or "cone" in kinds) and not holdable(kind, kinds):
        return None             # made before 0.5.5: FreeCAD holds it by a plane of its own
    if kinds[0] == "plane" and (kinds[1] not in ("cylinder", "line") or kind != "Distance") and kinds[1] != "ball" \
            or kind == "Tangent" and "ball" not in kinds and kinds not in (["cylinder", "cylinder"], ["line", "circle"]):
        return None
    how, at = _target(joint, kind, kinds, g1, g2)
    d = g2[1] - g1[1]
    if how == "offset":
        return (len(g2) < 3 or abs(g1[2].dot(g2[2])) < tol) and abs(abs(d.dot(g1[2])) - abs(at)) < tol * 10
    if how == "meet":
        off = d.Length
    elif how == "apart":
        off = abs(d.Length - at)
    elif how == "along":
        off = abs(abs(d.dot(g1[2])) - abs(at))
    else:
        axis = g1[2] if kinds[0] not in SPOTS else g2[2]
        off = abs(d.cross(axis).Length - at)
    if off > tol * 10:
        return False
    if kinds == ["cone", "cone"]:
        return (_opening(s1) - _opening(s2)).Length < tol
    return bool(set(kinds) & set(SPOTS)) or g1[2].cross(g2[2]).Length < tol


def _opening(shape):
    """The way a conical face opens."""
    s = shape.Surface
    return (V(s.Center) - V(s.Apex)).normalize()


# --------------------------------------------------------------------- the least move
def _target(joint, kind, kinds, g1, g2):
    """What the two picks' places must be to each other: ("offset", h) h from the flat face along its
    normal, ("axes", c) c between the axes (or the axis and the point), ("apart", c) two points c apart,
    ("along", h) a point h from a circular edge's plane, ("meet", 0) one on the other; None: only directions."""
    if kind in ("Parallel", "Perpendicular", "Angle"):
        return None
    if kind == "Concentric":
        return ("meet" if set(kinds) <= set(SPOTS) else "axes"), 0.0
    number = float(getattr(joint.Distance, "Value", joint.Distance))
    if kinds in (["circle", "circle"], ["cone", "cone"]) and kind == "Coincident":
        return "meet", 0.0
    radii = [_radius(g, k) for k, g in zip(kinds, (g1, g2))]
    if "point" in kinds or "plane" in kinds:
        radii = [0.0 if k == "circle" else r for r, k in zip(radii, kinds)]
    if kinds[0] == "plane":
        return "offset", number + sum(radii)
    if kinds == ["circle", "point"]:
        return "along", number + sum(radii)
    at = number + sum(radii)
    if set(kinds) <= set(SPOTS):
        return ("apart", at) if at > 1e-9 else ("meet", 0.0)
    return "axes", abs(at)


def _angle(joint):
    return math.radians(float(getattr(joint.Angle, "Value", joint.Angle))) % math.pi


def _across(v, axis):
    return v - axis * v.dot(axis)


def _any_across(axis):
    return _across(V(1, 0, 0) if abs(axis.x) < 0.9 else V(0, 1, 0), axis).normalize()


def _geometry(joint, shapes):
    """The two picks' geometry; a misaligned Concentric's with its part of the offset in it."""
    from . import asmmisalign
    return [asmmisalign.geometry(joint, k, _seen(s)) for k, s in enumerate(shapes)]


def _least(joint, kind, moving, other_side=False, over=False):
    """The least move (a placement) that puts pick `moving` (0 | 1) where the mate wants it. over: the other way round
    (two flat faces Aligned instead of Anti-Aligned, or the reverse)."""
    refs = _refs(joint)
    shapes = [ac.element(c, e) for c, e in refs]
    kinds, geo = [element_kind(s) for s in shapes], _geometry(joint, shapes)
    want = _target(joint, kind, kinds, *geo)
    m, f = geo[moving], geo[1 - moving]
    pivot, turn = V(m[1]), App.Rotation()
    if not set(kinds) & set(SPOTS):
        dm, df = V(m[2]).normalize(), V(f[2]).normalize()
        if kinds == ["cone", "cone"] and kind == "Coincident":
            dm, df = _opening(shapes[moving]), _opening(shapes[1 - moving])
        square = kinds[0] == "plane" and kinds[1] != "plane"    # a flat face with an axis: its normal square to it
        if kinds == ["plane", "circle"] and kind in ("Coincident", "Distance"):
            square = False                      # a circular edge lies in (or parallel to) the face
        if kind == "Perpendicular":
            square = not square
        if kind == "Angle":     # turned in the plane of the two, to the angle or what it leaves of 180: the nearer
            now, want_at = dm.getAngle(df), _angle(joint)
            to = min((want_at, math.pi - want_at), key=lambda a: abs(a - now))
            across = dm.cross(df)
            aim = App.Rotation(across if across.Length > 1e-9 else _any_across(df), math.degrees(now - to)).multVec(dm)
        elif square:
            aim = _across(dm, df)
            aim = aim.normalize() if aim.Length > 1e-9 else _any_across(df)
        elif kinds == ["cone", "cone"] and kind == "Coincident":
            aim = df        # one in the other: both open the same way
        else:
            aim = df if (dm.dot(df) >= 0) != over else df * -1
        if (aim - dm).Length > 1e-12:           # (no turn from a way to itself: the angle came out as no number)
            from . import leastturn
            turn = leastturn.onto(dm, aim)
        if want is None:                        # directions only: about the component's own middle
            try:
                pivot = refs[moving][0].Shape.BoundBox.Center
            except Exception:
                pivot = refs[moving][0].Placement.Base
    move = App.Placement(V(), turn, pivot)
    if want is None:
        return move
    how, at = want
    p, q = V(m[1]), V(f[1])                     # the turn is about p: it stays
    if how == "meet":
        slide = q - p
    elif how in ("offset", "along"):
        n = _frame_axis(joint, 1)               # the first pick: the flat face, or the circular edge
        if moving == 0:
            n = turn.multVec(n)
            slide = n * (n.dot(q - p) - at)
        else:
            slide = n * (at - n.dot(p - q))
    else:
        if how == "apart":
            w = p - q
            out = V(w) if w.Length > 1e-9 else V(0, 0, 1)
        else:
            axis = V(geo[0][2] if kinds[0] not in SPOTS else geo[1][2]).normalize()
            if kinds[moving] not in SPOTS:
                axis = turn.multVec(axis) if kinds[1 - moving] in SPOTS else V(f[2]).normalize()
            w = _across(p - q, axis)
            out = V(w) if w.Length > 1e-9 else _any_across(axis)
        out.normalize()
        slide = out * (-at if other_side else at) - w
    return App.Placement(slide, App.Rotation()).multiply(move)


def _movers(asm, joint):
    """Which picks (0 | 1) are on components free to move, the later one in the tree first."""
    comps = ac.bodies(asm)
    fixed = set(ac.grounded(asm)) or set(comps[:1])     # nothing fixed: the solve holds the first
    where = {c.Name: i for i, c in enumerate(comps)}
    cs = [r[0] for r in (joint.Reference1, joint.Reference2)]
    return sorted((i for i in (0, 1) if cs[i].Name in where and cs[i] not in fixed), key=lambda i: -where[cs[i].Name])


def settle(asm, joint, before, held=False, other_side=False):
    """The free component put the least way onto the mate, then solved. held: also a component other mates
    hold (tried after the plain solve could not). other_side: the other side of an axis or a point (Flip
    dimension). False, with everything back at before, when the mate does not hold that way."""
    kind = ac.mate_type(joint)
    try:
        for i in _movers(asm, joint):
            comp = (joint.Reference1, joint.Reference2)[i][0]
            if not held and ac._held_by_other(asm, joint, comp):
                continue
            ac._restore_placements(asm, before)
            comp.Placement = _least(joint, kind, i, other_side).multiply(comp.Placement)
            joint.Proxy.updateJCSPlacements(joint)
            if ac.solve(asm, before) and ac.satisfied(joint):
                return True
    except Exception as error:
        App.Console.PrintLog("FreeCAD: least move onto %s: %s\n" % (joint.Label, error))
    ac._restore_placements(asm, before)
    return False


def carry(asm, joint, before):
    """The first mate between what is fixed and components mated to each other: they go onto it as one, the
    least way (FreeCAD's solver often gives up on that). False, with nothing moved, for any other mate."""
    try:
        if not _known(joint):
            return False
        ac._restore_placements(asm, before)
        comps = [r[0] for r in (joint.Reference1, joint.Reference2)]
        movers = _movers(asm, joint)
        if len(movers) == 2 and any(not ac._held_by_other(asm, joint, c) for c in comps):
            return False        # a new component and a group that is not fixed: the solve brings the new one
        for i in movers:
            group = ac._tied(asm, comps[i], set(ac.grounded(asm)) | {comps[1 - i]}, joint)
            if group is None or len(group) < 2:
                continue
            move = _least(joint, ac.mate_type(joint), i)
            for c in group:
                c.Placement = move.multiply(c.Placement)
            if ac.solve(asm, before) and ac.satisfied(joint):
                return True
            ac._restore_placements(asm, before)
    except Exception as error:
        App.Console.PrintLog("FreeCAD: mated components onto %s: %s\n" % (joint.Label, error))
        ac._restore_placements(asm, before)
    return False


def turn_side(joint, moving):
    """Flip Mate Alignment turns moving's flat face over where it is: what stands at a Distance from it is on the
    other side of the face then. True when the mate is one of these; its value stays."""
    if ac.mate_type(joint) != "Distance" or not _known(joint):
        return False
    kinds = _kinds(_refs(joint))
    if kinds.count("plane") != 1 or (joint.Reference1, joint.Reference2)[kinds.index("plane")][0] != moving:
        return False
    value = ac.distance_value(joint)
    with ac._no_creation_solve():
        ac.set_distance_side(joint, -ac.distance_side(joint))
        joint.Distance = raw(joint, value, ac.distance_side(joint))
    return True


SWEEPS = 80
KNOWN = ("Coincident", "Distance", "Tangent", "Parallel", "Perpendicular", "Concentric", "Angle")


def _known(joint):
    """A mate _least() can put a component onto."""
    kind = ac.mate_type(joint)
    from . import asmmisalign
    if kind not in KNOWN or ac._offset_frames(joint) and not asmmisalign.shifted(joint) \
            or _midpoints(joint):
        return False
    kinds = _kinds(_refs(joint))
    if None in kinds:
        return False
    if kind == "Concentric":
        return "plane" not in kinds and (not set(kinds) <= set(SPOTS) or "ball" in kinds)
    if kind == "Angle":
        return not set(kinds) & set(SPOTS)
    if set(kinds) & {"ball", "cone"} and not holdable(kind, kinds) or \
            kinds == ["cone", "cone"] and kind == "Coincident" and joint.JointType != "Revolute":
        return False
    order = [ORDER.index(k) for k in kinds]
    return order == sorted(order)


def _in_force(asm, tried=()):
    return [j for j in ac._all_mates(asm) if j in tried or not getattr(j, "Suppressed", False) and not ac.mate_error(j)]


def _off(joint):
    """How far (mm, and mm per radian at 100 mm) the picks are from where the mate wants them."""
    refs = _refs(joint)
    m = _least(joint, ac.mate_type(joint), 1)
    c = refs[1][0].Placement.Base
    x, y, z, _w = m.Rotation.Q
    return (m.multVec(c) - c).Length + 200.0 * math.asin(min(1.0, math.sqrt(x * x + y * y + z * z)))


def tangled(asm, joint, tried=()):
    """True when the mates that hold this mate's components have one of the kinds placed here among them:
    FreeCAD's solver crashes on some of these when they contradict each other."""
    try:
        comps = {r[0].Name for r in (joint.Reference1, joint.Reference2)}
        near_by = [j for j in _in_force(asm, tried) if j is joint or any(r and r[0].Name in comps
                   for r in (getattr(j, "Reference1", None), getattr(j, "Reference2", None)))]
        return len(near_by) > 1 and any(covers(ac.mate_type(j), _refs(j)) for j in near_by if _known(j))
    except Exception:
        return False


def project(asm, joint=None, tried=(), tol=1e-3):
    """Every component moved the least way onto each of its mates in turn, round after round, starting from
    joint (or from every mate that does not hold). True: they all hold now. False: they do not come any
    closer to it, so the mates contradict each other. "near": still on the way. None: not told (a mate of
    another type among them). The components are left where they came to."""
    try:
        rows = _in_force(asm, tried)
        at = {}
        for j in rows:
            for r in (getattr(j, "Reference1", None), getattr(j, "Reference2", None)):
                if r:
                    at.setdefault(r[0].Name, []).append(j)
        todo = [j for j in rows if joint is None and not ac.satisfied(j, tol)]
        if joint is not None:       # and the ones it may have been put off already
            todo = [joint] + [j for r in (joint.Reference1, joint.Reference2) for j in at.get(r[0].Name, []) if j is not joint]
        touched, known, last = {}, {}, None
        for turn in range(SWEEPS):
            left, todo, worst = todo, [], 0.0
            for j in left:
                if j.Name not in known:
                    known[j.Name] = _known(j)
                if not known[j.Name]:
                    return None
                touched[j.Name] = j
                movers = _movers(asm, j)
                if not movers:
                    if not ac.satisfied(j, tol):
                        return False        # both sides are fixed
                    continue
                if ac.satisfied(j, tol):
                    continue
                worst = max(worst, _off(j))
                i = movers[turn % len(movers)]
                comp = (j.Reference1, j.Reference2)[i][0]
                comp.Placement = _least(j, ac.mate_type(j), i).multiply(comp.Placement)
                for k in at.get(comp.Name, []):
                    if k not in todo:
                        todo.append(k)
            if not todo or worst == 0.0 and all(ac.satisfied(j, tol) for j in touched.values()):
                return True
            if turn % 10 == 9:
                if last is not None and worst > 0.05 and worst > 0.998 * last:
                    return False
                last = worst
        return "near"
    except Exception as error:
        App.Console.PrintLog("FreeCAD: mates put in place in turn: %s\n" % error)
    return None


def _equations(joint):
    """A mate _least() knows as numbers that are 0 where it holds: (component 1, component 2, f), with
    f(turn 1, place 1, turn 2, place 2) for the two components' placements as matrices."""
    import numpy as np
    kind, refs = ac.mate_type(joint), _refs(joint)
    shapes = [ac.element(c, e) for c, e in refs]
    kinds, geo = [element_kind(s) for s in shapes], _geometry(joint, shapes)
    want = _target(joint, kind, kinds, *geo)
    points, ways = [], []
    for (comp, _e), g in zip(refs, geo):
        back = comp.Placement.inverse()
        points.append(np.array(back.multVec(g[1])))
        ways.append(np.array(back.Rotation.multVec(g[2])) if len(g) > 2 else None)
    p1, p2, d1, d2 = points + ways
    n1 = np.array(refs[0][0].Placement.inverse().Rotation.multVec(_frame_axis(joint, 1)))
    square = (kinds[0] == "plane" and kinds[1] != "plane") != (kind == "Perpendicular")
    if kinds == ["plane", "circle"] and kind in ("Coincident", "Distance"):
        square = False
    how, at = want or (None, 0.0)

    def f(r1, t1, r2, t2):
        a, b = None if d1 is None else r1 @ d1, None if d2 is None else r2 @ d2
        out = []
        if kind == "Angle":
            out.append(50.0 * (abs(a.dot(b)) - abs(math.cos(_angle(joint)))))
        elif a is not None and b is not None:       # (a turn counts as its move 50 mm out)
            out += [50.0 * a.dot(b)] if square else list(50.0 * np.cross(a, b))
        d = r2 @ p2 + t2 - r1 @ p1 - t1
        if how in ("offset", "along"):
            out.append((r1 @ n1).dot(d) - at)
        elif how == "meet":
            out += list(d)
        elif how == "apart":
            out.append(np.linalg.norm(d) - at)
        elif how == "axes":
            axis = a if a is not None else b
            w = d - axis * d.dot(axis)
            out += list(w) if at < 1e-9 else [np.linalg.norm(w) - at]
        return out
    return refs[0][0], refs[1][0], f


def _on(joint, names):
    return any(r and r[0].Name in names for r in (getattr(joint, "Reference1", None), getattr(joint, "Reference2", None)))


def together(asm, joint, tried=(), only=None):
    """This mate's free components put where all the mates on them hold at once, by Newton's steps from where
    they are and from a few turns of it: moving onto one mate after the other (project()) does not find a place
    only a turn leads to. True when found; False when not, or when a mate there is not one of these.
    only: (components, mates) to place those by these mates instead."""
    try:
        import time
        import numpy as np
        until = time.time() + TOGETHER_SECONDS
        free = only[0] if only else [(joint.Reference1, joint.Reference2)[i][0] for i in _movers(asm, joint)]
        names = [c.Name for c in free]
        held = only[1] if only else [j for j in _in_force(asm, tried) if _on(j, names)]
        if not free or not all(_known(j) for j in held):
            return False
        rows = [_equations(j) for j in held]

        def mat(p):
            m = np.array(p.toMatrix().A).reshape(4, 4)
            return m[:3, :3], m[:3, 3]
        fixed = {c.Name: mat(c.Placement) for r in rows for c in r[:2]}
        placed = {c.Name: App.Placement(c.Placement) for c in free}

        def turn(w):
            a = np.linalg.norm(w)
            x = np.array([[0, -w[2], w[1]], [w[2], 0, -w[0]], [-w[1], w[0], 0]])
            return np.eye(3) if a < 1e-12 else np.eye(3) + np.sin(a) / a * x + (1 - np.cos(a)) / a ** 2 * x @ x

        def moved(at, x):
            """Each free component turned about its middle by x[3:6] and moved by x[0:3]."""
            out = {}
            for k, name in enumerate(names):
                r, t = at[name]
                q, m = turn(x[6 * k + 3:6 * k + 6]), r @ inner[k]
                out[name] = q @ r, t + m - q @ m + x[6 * k:6 * k + 3]
            return out

        def off(at):
            out = []
            for c1, c2, f in rows:
                out += f(*at.get(c1.Name, fixed[c1.Name]), *at.get(c2.Name, fixed[c2.Name]))
            return np.array(out)
        start = {n: fixed[n] for n in names}
        inner = [np.array(c.Placement.inverse().multVec(c.Shape.BoundBox.Center)) for c in free]
        size = 6 * len(names)
        unit = np.array(([1.0] * 3 + [0.02] * 3) * len(names))      # 1 mm, and its turn 50 mm out
        for first in _STARTS:
            x = np.zeros(size)
            x[3:6] = first
            at = moved(start, x)
            r = off(at)
            for _n in range(40):
                if time.time() > until:
                    return False
                if np.abs(r).max() < 1e-6:
                    for c in free:
                        q, t = at[c.Name]
                        c.Placement = App.Placement(App.Matrix(*[v for k in range(3) for v in (*q[k], t[k])], 0, 0, 0, 1))
                    if all(ac.satisfied(j) for j in held):
                        return True
                    for c in free:          # the wrong way round: from another start
                        c.Placement = placed[c.Name]
                    break
                jac = np.array([(off(moved(at, unit * 1e-5 * e)) - r) / 1e-5 for e in np.eye(size)]).T
                step = -np.linalg.lstsq(jac, r, rcond=1e-6)[0] * unit
                step /= max(1.0, *(np.linalg.norm(step[6 * k + 3:6 * k + 6]) / 0.6 for k in range(len(names))))
                for _half in range(6):
                    there = moved(at, step)
                    there_off = off(there)
                    if there_off.dot(there_off) < r.dot(r):
                        break
                    step = step * 0.5
                else:
                    break           # as close as it gets from this start
                at, r = there, there_off
    except Exception as error:
        App.Console.PrintLog("FreeCAD: mates solved together: %s\n" % error)
    return False


TOGETHER_SECONDS = 1.5
CHAIN = 8               # so many components at most are placed at once
_STARTS = ((0, 0, 0), (1.2, 0, 0), (-1.2, 0, 0), (0, 1.2, 0), (0, -1.2, 0), (0, 0, 1.2), (0, 0, -1.2), (2.6, 0.5, 0), (0, 0.5, 2.6))


def _chain(asm, joint, tried=()):
    """(components, mates): what is free to move with this mate's components, link by link up to what is fixed. None
    when that is only these components, or too many."""
    fixed = set(ac.grounded(asm)) or set(ac.bodies(asm)[:1])
    rows = [j for j in _in_force(asm, tried) if all(getattr(j, "Reference%d" % i, None) for i in (1, 2))]
    comps = [(joint.Reference1, joint.Reference2)[i][0] for i in _movers(asm, joint)]
    own = len(comps)
    for comp in comps:                  # (grows on the way)
        for j in rows:
            pair = [j.Reference1[0], j.Reference2[0]]
            if comp in pair:
                comps += [c for c in pair if c not in comps and c not in fixed]
        if len(comps) > CHAIN:
            return None
    names = [c.Name for c in comps]
    return (comps, [j for j in rows if _on(j, names)]) if len(comps) > own else None


def _locked_apart(asm, joint, tried=()):
    """True when Locks hold this mate's two components to each other, or both to what is fixed, where the mate does
    not hold."""
    if not _known(joint) or ac.satisfied(joint):
        return False
    group = {c.Name: "" for c in set(ac.grounded(asm)) or set(ac.bodies(asm)[:1])}
    for j in _in_force(asm, tried):
        if ac.mate_type(j) == "Lock" and all(getattr(j, "Reference%d" % i, None) for i in (1, 2)) and ac.satisfied(j):
            a, b = (group.setdefault(r[0].Name, r[0].Name) for r in (j.Reference1, j.Reference2))
            group = {n: a if g == b else g for n, g in group.items()}
    a, b = (group.get(r[0].Name) for r in (joint.Reference1, joint.Reference2))
    return a is not None and a == b


def contradicts(asm, joint, before, tried=()):
    """True when this mate cannot hold together with the others on its components: it is then not solved at
    all (FreeCAD's solver can crash on that). Otherwise the components are left near where all of them hold,
    for the solve. tried: mates in error taken in again to see."""
    if _locked_apart(asm, joint, tried):
        return True
    if not tangled(asm, joint, tried):
        return False
    there = project(asm, joint, tried)
    if not there:
        ac._restore_placements(asm, before)
    if there in (False, "near") and together(asm, joint, tried):
        return False
    if there is False:
        chain = _chain(asm, joint, tried)
        return not (chain and together(asm, joint, tried, chain))
    return False


def find(asm, joint, before):
    """After FreeCAD's solver gave up on a mate from before (it does when a part has to turn about 90 degrees):
    the free components are put where all their mates hold, then solved. False, with nothing moved, when there
    is no such place."""
    ac._restore_placements(asm, before)
    if ac.mate_type(joint) in KNOWN and together(asm, joint) and ac.solve(asm, before) and ac.satisfied(joint):
        return True
    if carry(asm, joint, before):
        return True
    ac._restore_placements(asm, before)
    chain = _chain(asm, joint) if ac.mate_type(joint) in KNOWN else None
    if chain and together(asm, joint, only=chain) and ac.solve(asm, before) and ac.satisfied(joint):
        return True                     # the parts next to it have to come along: a link between two parts
    ac._restore_placements(asm, before)
    return False


SQUARE = 0.05       # the cosine under which two flat faces are about square to each other (3 degrees off)


def _onto_flats(asm, rows):
    """Two flat faces to be Coincident, or at a Distance: a component held by nothing else is put the least way onto
    the mate before the solve. From two faces about square to each other FreeCAD's solver can run on for good (about
    1 mate of 500, and 1 of 20 less than a degree off square), and FreeCAD has to be closed."""
    count = {}
    for j in rows:
        for r in (getattr(j, "Reference1", None), getattr(j, "Reference2", None)):
            if r:
                count[r[0].Name] = count.get(r[0].Name, 0) + 1
    for j in rows:
        kind = ac.mate_type(j)
        if kind not in ("Coincident", "Distance") or not any(count.get(c.Name) == 1 for c, _e in _refs(j)) \
                or not _known(j) or _kinds(_refs(j)) != ["plane", "plane"] or ac.satisfied(j):
            continue
        for i in _movers(asm, j):
            comp = _refs(j)[i][0]
            if count.get(comp.Name) == 1 and not ac._held_by_other(asm, j, comp):
                was, ways = App.Placement(comp.Placement), []
                middle = was.multVec(ac.extent(comp)[0])
                # about square: both ways are as near; else it keeps the way it faces, as when it is unsuppressed
                for over in (False, True) if abs(ac._align_dot(j) or 0.0) < SQUARE else (False,):
                    comp.Placement = App.Placement(V(), _least(j, kind, i, over=over).Rotation, middle).multiply(was)
                    comp.Placement = _least(j, kind, i).multiply(comp.Placement)    # turned where it is, now the slide
                    ways.append((ac.moved(comp, was), App.Placement(comp.Placement)))
                    comp.Placement = was
                comp.Placement = min(ways, key=lambda w: w[0])[1]
                break


def near(asm, start):
    """Before a solve: where a mate placed here does not hold (dragged or typed further than FreeCAD's solver
    can follow; it stops at a wrong place, or crashes), the components are put near their mates first. False
    when the mates cannot hold together: no solve then."""
    try:
        rows = _in_force(asm)
        _onto_flats(asm, rows)
        off = [j for j in rows if _known(j) and covers(ac.mate_type(j), _refs(j)) and not ac.satisfied(j)]
        if not off:
            return True
        there = project(asm)
        if not there:
            ac._restore_placements(asm, start)
        if there in (False, "near") and together(asm, off[0]) and all(ac.satisfied(j) for j in off):
            return True
        return there is not False
    except Exception as error:
        App.Console.PrintLog("FreeCAD: near the mates: %s\n" % error)
        return True


def _in_turn(asm, rows):
    """The components placed one after the other, from the fixed ones outward, each by its mates to the ones
    placed before it. False at one that has no place (mates in a ring: it takes them all at once)."""
    comps = ac.bodies(asm)
    there = {c.Name for c in ac.grounded(asm)} or {c.Name for c in comps[:1]}
    left = [c for c in comps if c.Name not in there]
    while left:
        best = max(left, key=lambda c: sum(_on(j, [c.Name]) and _on(j, there) for j in rows))
        mine = [j for j in rows if _on(j, [best.Name]) and _on(j, there)]
        if not all(ac.satisfied(j, 1e-6) for j in mine) and not together(asm, None, only=([best], mine)):
            return False
        there.add(best.Name)
        left.remove(best)
    return all(ac.satisfied(j) for j in rows)


def regain(asm, start):
    """After FreeCAD's solver did not get there from start (a part held by two bolt holes and a face, moved or
    with its holes moved: it says solved, with mates that do not hold): the components are put where all their
    mates hold. False, with everything back at start, when that place is not found."""
    ac._restore_placements(asm, start)
    try:
        off = [j for j in _in_force(asm) if not ac.satisfied(j)]
        if off and all(_known(j) for j in off):
            rows = _in_force(asm)
            for way in (lambda: all(_known(j) for j in rows) and _in_turn(asm, rows), lambda: project(asm, tol=1e-5),
                        lambda: all(ac.satisfied(j) or together(asm, j) for j in off)):
                way()
                if all(ac.satisfied(j) for j in rows):
                    return True
                ac._restore_placements(asm, start)
    except Exception as error:
        App.Console.PrintLog("FreeCAD: back onto the mates: %s\n" % error)
    ac._restore_placements(asm, start)
    return False
