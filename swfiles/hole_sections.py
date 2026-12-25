# SPDX-License-Identifier: LGPL-2.1-or-later
"""Build a Hole Wizard hole from what the file says about it.

A Hole Wizard feature has two sketches: its positions, and the section of its first hole.  The section is drawn
from the entry point down the axis (sketch y = depth, sketch x = radius) and is stored with its place in the
model.  So the size, the direction and the first position come from the file.  Further holes are taken only at
points of the hole's own position sketch, and only where the stored solid has a bore of this size.
"""

import math

import FreeCAD as App
import Part

__all__ = ["build", "section_of"]

_NEAR = 1e-5                    # mm
V = App.Vector


def _outline(segments):
    """[(radius, depth)] from the entry down, for a closed outline of lines beside the axis, or None."""
    lines = [segment for segment in segments if not segment.get("construction")]
    if len(lines) < 4 or any(segment.get("kind") != "line" for segment in lines):
        return None
    ends = [(tuple(segment["start"][:2]), tuple(segment["end"][:2])) for segment in lines]

    def same(a, b):
        return math.dist(a, b) <= _NEAR

    on_axis = [pair for pair in ends if abs(pair[0][0]) <= _NEAR and abs(pair[1][0]) <= _NEAR]
    if len(on_axis) != 1 or any(x < -_NEAR for pair in ends for x, _ in pair):
        return None
    ends.remove(on_axis[0])
    top, bottom = sorted(on_axis[0], key=lambda point: abs(point[1]))
    if abs(top[1]) > _NEAR or bottom[1] <= _NEAR:
        return None
    path = [top]
    while ends:
        step = [pair for pair in ends if same(pair[0], path[-1]) or same(pair[1], path[-1])]
        if len(step) != 1:
            return None
        ends.remove(step[0])
        path.append(step[0][1] if same(step[0][0], path[-1]) else step[0][0])
    return path if same(path[-1], bottom) else None


def section_of(rebuilder, f):
    """The first hole of feature f as the file draws it: axis (into the material), entry, segments
    [(depth from, depth to, radius from, radius to)] and depth; or None."""
    from .rebuild_api import sketch_placement

    found = []
    for item in rebuilder.tree.get("features", ()):
        sketch = item.get("sketch") if item.get("name") in (f.get("parents") or ()) else None
        if not sketch or not sketch.get("stored_transform_frame") or "to_model" not in sketch:
            continue
        path = _outline(sketch.get("segments") or ())
        if path is None:
            continue
        segments = [(a[1], b[1], a[0], b[0]) for a, b in zip(path, path[1:]) if b[1] - a[1] > _NEAR]
        if not segments or any(b[1] < a[1] - _NEAR for a, b in zip(path, path[1:])):
            continue                # an undercut: not a hole these pages can show
        place = sketch_placement(sketch["to_model"])
        found.append({"sketch": item["name"], "axis": place.Rotation.multVec(V(0, 1, 0)), "entry": place.Base,
                      "segments": segments, "depth": path[-1][1]})
    return found[0] if len(found) == 1 else None


def _bore(section):
    """(radius, depth of its end) of the narrowest straight part."""
    return min((a, t1) for _, t1, a, b in section["segments"] if abs(a - b) <= _NEAR)


def _bores(rebuilder, section):
    """Axis points of the stored solid's round faces with the radius of the hole's bore, along its axis."""
    radius = _bore(section)[0]
    found = []
    for face in rebuilder.ref.Faces:
        try:
            surface = face.Surface
        except Exception:
            continue
        if (isinstance(surface, Part.Cylinder) and abs(surface.Radius - radius) <= 1e-4
                and V(surface.Axis).cross(section["axis"]).Length <= 1e-6):
            found.append(V(surface.Center))
    return found


def _points(rebuilder, f, section):
    """Points of the sketches this hole stands on; None when the file's positions could not be read."""
    from .rebuild_api import sketch_placement

    out, read = [], False
    for item in rebuilder.tree.get("features", ()):
        sketch = item.get("sketch") if item.get("name") in (f.get("parents") or ()) else None
        if not sketch or item["name"] == section["sketch"] or "to_model" not in sketch:
            continue
        place = sketch_placement(sketch["to_model"])
        out += [place.multVec(V(*point["at"])) for point in sketch.get("points") or ()]
        read = read or bool(sketch.get("points"))
    return out if read else None


def _same_place(a, b):
    return a["axis"].cross(b["axis"]).Length <= 1e-6 and (a["entry"] - b["entry"]).cross(b["axis"]).Length <= 1e-3


def _claimed(rebuilder, f, section):
    """(sections of the other holes, circles of the bore's size that other sketches draw)."""
    from .rebuild_api import sketch_placement

    sections, circles, radius = [], [], _bore(section)[0]
    for item in rebuilder.tree.get("features", ()):
        if item is f or item.get("suppressed"):
            continue
        if item.get("kind") == "hole":
            other = section_of(rebuilder, item)
            if other is not None:
                sections.append(other)
        sketch = item.get("sketch")
        if not sketch or "to_model" not in sketch or item["name"] in (f.get("parents") or ()):
            continue
        for segment in sketch.get("segments") or ():
            if segment.get("full_circle") and not segment.get("construction") and abs(segment["radius"] - radius) <= 1e-4:
                place = sketch_placement(sketch["to_model"])
                circles.append({"axis": place.Rotation.multVec(V(0, 0, 1)), "entry": place.multVec(V(*segment["center"]))})
    return sections, circles


def _shows(rebuilder, section, entry):
    """True when the stored solid has a hole of this section at entry, whole or with a part taken away by a later cut,
    and the part built so far does not have it yet."""
    axis, segments = section["axis"], section["segments"]
    for face in rebuilder.ref.Faces:
        try:
            surface = face.Surface
        except Exception:
            continue
        if not isinstance(surface, (Part.Cylinder, Part.Cone)) or V(surface.Axis).cross(axis).Length > 1e-6 \
                or (V(surface.Center) - entry).cross(axis).Length > 1e-3:
            continue
        depths = [(vertex.Point - entry).dot(axis) for vertex in face.Vertexes]
        if isinstance(surface, Part.Cylinder):
            its = [(a, b) for a, b, r0, r1 in segments if abs(r0 - r1) <= _NEAR and abs(r0 - surface.Radius) <= 1e-4]
        else:
            its = [(a, b) for a, b, r0, r1 in segments if abs(r0 - r1) > _NEAR
                   and abs(math.atan(abs(r1 - r0) / (b - a)) - abs(surface.SemiAngle)) <= 1e-4]
        if not any(all(a - 1e-3 <= depth <= b + 1e-3 for depth in depths) for a, b in its):
            return False            # another hole on the same axis
    inside = [entry + axis * (a + (b - a) * part) for a, b, _, _ in segments for part in (0.01, 0.25, 0.5, 0.75, 0.99)]
    tip = rebuilder.tip_shape()
    return (not any(rebuilder.ref.isInside(point, 1e-7, False) for point in inside)
            and any(tip.isInside(point, 1e-7, False) for point in inside))


def _copied(rebuilder, f):
    """A pattern or mirror later in the tree copies this hole."""
    return any(f["name"] in (item.get("parents") or ()) and any(word in str(item.get("type")) for word in ("Pattern", "Mirror"))
               for item in rebuilder.tree.get("features", ()))


def holes_of(rebuilder, f):
    """Every hole of feature f, as rebuild_api's hole cavities, or []."""
    section = section_of(rebuilder, f)
    if section is None or not any(abs(a - b) <= _NEAR for _, _, a, b in section["segments"]):
        return []
    axis, tip = section["axis"], rebuilder.tip_shape()
    if tip is None or tip.isNull():
        return []
    places = [section["entry"]]
    bores = _bores(rebuilder, section)
    points = _points(rebuilder, f, section)

    def new(place):
        return all((place - other).Length > 1e-3 for other in places)

    if points is not None:
        for point in points:
            if (abs((point - section["entry"]).dot(axis)) <= 1e-4       # in the plane of its entry
                    and new(point) and any((point - bore).cross(axis).Length <= 1e-3 for bore in bores)):
                places.append(point)
    elif not _copied(rebuilder, f):
        # the file's positions are unread: the holes of this section that the stored solid shows in the same plane
        sections, circles = _claimed(rebuilder, f, section)
        for bore in bores:
            place = bore - axis * (bore - section["entry"]).dot(axis)
            if (new(place) and not any(_same_place({"axis": axis, "entry": place}, other) for other in sections + circles)
                    and _shows(rebuilder, section, place)):
                places.append(place)
    out = []
    for entry in places:
        hole = {"axis": axis, "entry": entry, "segments": section["segments"], "depth": section["depth"],
                "through": not any(tip.isInside(entry + axis * (section["depth"] + step), 1e-7, False)
                                   for step in (1e-3, 0.5, 2.0))}
        hole["spec"] = rebuilder.hole_spec(hole)
        if hole["spec"] is None and hole["through"]:        # a blind hole whose drill point ends in the open
            hole["through"] = False
            hole["spec"] = rebuilder.hole_spec(hole)
        out.append(hole)
    return out


def _same_size(a, b):
    """The same kind of hole.  Its depth can differ: a step or a later cut takes a part of it away."""
    if a["spec"] is None or b["spec"] is None:
        return (a["spec"] is b["spec"] and len(a["segments"]) == len(b["segments"])
                and all(abs(x - y) <= 1e-3 for one, two in zip(a["segments"], b["segments"]) for x, y in zip(one, two)))
    a, b = a["spec"], b["spec"]
    return (a["cut"] == b["cut"] and abs(a["diameter"] - b["diameter"]) <= 1e-3
            and abs(a.get("cut_diameter", 0.0) - b.get("cut_diameter", 0.0)) <= 1e-3)


def _whole(cavity, hole):
    """True when the stored solid shows this hole as the file draws it."""
    return (_same_place(cavity, hole) and (cavity["entry"] - hole["entry"]).Length <= 1e-3
            and abs(cavity["depth"] - hole["depth"]) <= 1e-3
            and abs(cavity["spec"].get("cut_depth", 0.0) - hole["spec"].get("cut_depth", 0.0)) <= 1e-3)


def _elsewhere(rebuilder, f, holes, own):
    """The cavities in own that are holes of f too, on another face than its section."""
    section = section_of(rebuilder, f)
    points = _points(rebuilder, f, section)
    rest = [c for c in own if not any(_same_place(c, hole) for hole in holes)]
    if points is not None:
        return [c for c in rest if any((c["entry"] - point).Length <= 1e-3 for point in points)]
    sections, circles = _claimed(rebuilder, f, section)
    return [c for c in rest if not any(_same_place(c, other) for other in circles)
            and not any(c["axis"].cross(other["axis"]).Length <= 1e-6 and (
                _same_place(c, other) or abs((c["entry"] - other["entry"]).dot(other["axis"])) <= 1e-3)
                for other in sections)]


def build(rebuilder, f, cavities):
    """Build f from its own section and return None.  Otherwise the cavities of the stored solid to choose from:
    those of the section's size when they are f's holes as the file draws them, or all."""
    holes = holes_of(rebuilder, f)
    if not holes:
        return cavities
    first, spec = holes[0], holes[0]["spec"]
    own = [c for c in cavities if _same_size(c, first)]
    if _copied(rebuilder, f):
        if spec is not None and any(_same_place(c, first) for c in own):
            return own
        more = []
    else:
        more = _elsewhere(rebuilder, f, holes, own)
        if spec is not None and not more and len(own) == len(holes) and all(any(_whole(c, hole) for c in own) for hole in holes):
            return own
    count = len(rebuilder.log)
    if spec is not None:
        done = rebuilder.build_hole(f, holes)
        if done:
            for depth in sorted(set(round(c["depth"], 3) for c in more)):       # a Hole has one size and one face
                for group in rebuilder.hole_face_groups([c for c in more if round(c["depth"], 3) == depth]):
                    rebuilder.build_hole(f, group)
    else:
        rebuilder.build_groove_holes(f, holes + more)
        done = f["name"] in rebuilder.made
    if done:
        return None
    del rebuilder.log[count:]
    return own or cavities
