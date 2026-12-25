# SPDX-License-Identifier: LGPL-2.1-or-later
"""The Hole Wizard's slots, Legacy Holes, tapered taps and Remove thread in an assembly.

asmfeature.hole_dims and hole_solid make an assembly's round holes. These kinds come from here, with the sizes and the
shape that the same choices give in a part (holeslot, holelegacy, PartDesign's Hole).

MARK in a hole's choices says that it is made so. Up to 0.5.5 an assembly had a plain round hole for them: a hole without
the mark stays as it was saved, until its page is accepted again."""
import math

import FreeCAD as App
import Part

V = App.Vector
MARK = "as_part"
SLOTS = {"Slot": "", "Counterbore Slot": "cbore", "Countersink Slot": "csk"}
LEGACY = "Legacy Hole"
WORKED_OUT = ("Up To Next", "Up To Vertex", "Up To Surface", "Offset From Surface")
TIP = 118.0                 # degrees: a Legacy Hole's drill point


def slot(spec):
    return bool(spec.get(MARK)) and spec.get("kind") in SLOTS


def tapered(spec):
    """The hole gets narrower on its way down."""
    return bool(spec) and bool(spec.get(MARK)) and (spec.get("kind") == "Tapered Tap" or
                                                    spec.get("kind") == LEGACY and spec.get("legacy_type") == "Tapered")


def own_dims(spec):
    """The sizes of a slot or a Legacy Hole, or None for a kind that PartDesign's Hole measures. ValueError: they do not
    go together."""
    if not spec.get(MARK):
        return None
    plain = {"point_angle": 0.0, "near": None, "under": None, "far": None}
    if spec.get("kind") in SLOTS:
        from . import holespec
        kind, width, length, head, head_depth, angle, through, depth = holespec._slot_values(spec)
        return dict(plain, diameter=width, slot=length, cut=SLOTS[kind] if head > width else "", cut_diameter=head,
                    cut_depth=head_depth, csk_angle=angle, depth=depth, through=through)
    if spec.get("kind") == LEGACY:
        from . import holelegacy
        number = lambda key, default: float(spec.get(key) or default)
        kind = spec.get("legacy_type") if spec.get("legacy_type") in holelegacy.TYPES else "Simple"
        taper = number("legacy_taper", 5.0) if kind == "Tapered" else 0.0
        dims = dict(plain, legacy=kind, diameter=number("legacy_dia", 10.0), cut_diameter=number("legacy_head_dia", 16.0),
                    cut="cbore" if kind in ("Counterbored", "Counterdrilled") else "csk" if kind == "Countersunk" else "",
                    cut_depth=number("legacy_head_depth", 5.0), csk_angle=number("legacy_angle", 90.0), taper=taper,
                    depth=max(number("depth", 20.0), 0.01), through=spec.get("end") == "Through All")
        holelegacy.check_section(kind, dims["diameter"] / 2.0, dims["depth"], dims["cut_diameter"] / 2.0,
                                 dims["cut_depth"], dims["csk_angle"], taper)
        return dims
    return None


def finish(dims, spec):
    """What PartDesign's Hole gave for a tap, with its taper, or with the thread's diameter for Remove thread."""
    from . import holespec
    if spec.get(MARK) and spec.get("kind") == "Tapered Tap":
        dims.update(pipe=True, taper=90.0 - holespec.NPT_TAPER)
    if thread_removed(spec):
        dims["diameter"] = thread_diameter(spec)
    return dims


def thread_removed(spec):
    """Remove thread: SOLIDWORKS drills the hole at the thread's own diameter."""
    from . import holespec
    return bool(spec.get(MARK)) and (holespec.thread_removed(spec) or
                                     spec.get("kind") == "Straight Tap" and holespec.thread_option(spec) == "remove")


def thread_diameter(spec):
    from . import holedata
    return holedata.thread(spec["kind"], spec["standard"], spec["type"], spec["size"])[0]


def solid(dims, length, end=None):
    """The cavity of a slot, a Legacy Hole or a tapered tap, its top centre at the origin, going down -z, a slot along x; None
    for the other kinds. length: how far a hole through everything goes. end: how far down the last part ends, on the
    hole's axis. ValueError: there is no such hole."""
    if "slot" in dims:
        return _slot(dims, length)
    if "legacy" in dims:
        return _legacy(dims, length, end)
    if dims.get("pipe"):
        return _tap(dims, length)
    return None


def _slot(dims, length):
    from . import holeslot
    top, down, u = V(), V(0, 0, -1), V(1, 0, 0)
    width, long, head = dims["diameter"], dims["slot"], dims["cut_diameter"]
    depth = length if dims["through"] else dims["depth"]
    out = holeslot.prism(top, u, -down, down, long, width, depth, lip=0.0)
    wide = long + head - width
    if dims["cut"] == "cbore":
        if dims.get("limited") and dims["cut_depth"] >= depth:
            raise ValueError("The counterbore extends past the selected end.")
        out = out.fuse(holeslot.prism(top, u, -down, down, wide, head, dims["cut_depth"], lip=0.0))
    elif dims["cut"] == "csk":
        angle = max(1.0, min(dims["csk_angle"], 179.0))
        if dims.get("limited") and (head - width) / (2.0 * math.tan(math.radians(angle / 2.0))) >= depth:
            raise ValueError("The countersink extends past the selected end.")
        out = out.fuse(holeslot.funnel(top, u, -down, down, wide, head, width, angle, lip=0.0))
    return out.removeSplitter()


def _legacy(dims, length, end):
    from . import advancedhole, holelegacy
    radius, depth = dims["diameter"] / 2.0, length if dims["through"] else dims["depth"]
    if dims["through"] and dims["taper"]:
        slope = math.tan(math.radians(dims["taper"]))
        if radius <= (length if end is None else end) * slope + 1e-6:
            raise ValueError("The taper closes before passing through the part. Reduce the angle or increase the diameter.")
        depth = min(depth, (radius - 1e-6) / slope)
    points = holelegacy.profile(dims["legacy"], radius, depth, dims["through"], dims["cut_diameter"] / 2.0,
                                dims["cut_depth"], dims["csk_angle"], dims["taper"], TIP,
                                limited=bool(dims.get("limited")))
    return advancedhole._solid([(r, -d) for r, d in points], V(), V(0, 0, 1))


def _tap(dims, length):
    """The drilled cone of a pipe tap. Through everything it ends short of the cone's point, as in a part."""
    radius, slope = dims["diameter"] / 2.0, math.tan(math.radians(dims["taper"]))
    depth, tip = (min(length, 0.9 * radius / slope), 0.0) if dims["through"] else (dims["depth"], dims["point_angle"])
    low = radius - depth * slope
    if low <= 1e-6:
        raise ValueError("The taper closes before the selected depth.")
    out = Part.makeCone(radius, low, depth, V(), V(0, 0, -1))
    if tip > 0:             # (PartDesign gives the point the length it has under a hole that is not tapered)
        out = out.fuse(Part.makeCone(low, 0, radius / math.tan(math.radians(tip / 2.0)), V(0, 0, -depth), V(0, 0, -1)))
    return out


def along(normal, angle=0.0):
    """The way a slot runs on a face with this normal: level, and along X on a face that is level itself; turned by its
    angle, as in a part's positions sketch."""
    u = V(0, 0, 1).cross(normal)
    u = u.normalize() if u.Length > 1e-6 else V(1, 0, 0)
    return App.Rotation(normal, angle).multVec(u)


def turned(spec, normal, out):
    """The rotation that puts solid() on a face: its z on out (the normal, or against it for Reverse direction)."""
    if not slot(spec):
        return App.Rotation(V(0, 0, 1), out)
    u = along(normal, angle_of(spec, normal))
    return App.Rotation(u, out.cross(u), out, "ZXY")


def angle_of(spec, normal):
    """slot_angles: [normal, angle] of slots that have not all the same one, since a face of theirs turned."""
    from . import holeposition
    for way, angle in spec.get("slot_angles") or ():
        if (V(*way) - normal).Length < 1e-6:
            return angle
    return holeposition.slot_angle(spec)


def turn(spec, ways):
    """The slots go with their faces. ways: [(normal as placed, normal up to now, normal from now on)] of each."""
    angles = []
    for placed, was, now in ways:
        long = App.Rotation(placed, was).inverted().multVec(along(was, angle_of(spec, was)))
        long, zero = App.Rotation(placed, now).multVec(long), along(now)
        angles.append([list(now), round(math.degrees(math.atan2(zero.cross(long).dot(now), zero.dot(long))), 9) % 360.0])
    spec["slot_angle"] = angles[0][1]
    spec.pop("slot_angles", None)
    if any(abs(angle - angles[0][1]) > 1e-9 for _way, angle in angles):
        spec["slot_angles"] = angles


def slot_ends(spec, dims, normal):
    """From the middle of a slot to the axes of its two round ends."""
    half = along(normal, angle_of(spec, normal)) * ((dims["slot"] - dims["diameter"]) / 2.0)
    return half, half * -1.0
