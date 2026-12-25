# SPDX-License-Identifier: LGPL-2.1-or-later
"""A pattern or mirror that comes out wrong is calculated a second time.

FreeCAD's Linear Pattern, Polar Pattern and Mirrored leave an empty part when a copied round cut ends within some
hundredths of a millimetre of a fillet's rim, and the pattern reads as valid. A cut or boss of its own can be built again
with another tolerance (secondtry); FreeCAD's patterns take none: they use a fixed one, about a ten thousandth of a
millimetre, whatever their Fuzzy tolerance says. So the copies are cut out of the part, or joined to it, here.

Only the volumes are compared: copies of cuts cannot take away more than their own volume, nor add anything; copies of
bosses cannot take anything away, nor add more than their own. That takes some milliseconds. A pattern that adds up is
left as FreeCAD made it, unless the round edge of a copy grazes one of the part: there a cut around a pocket with a fillet
took away a little too much, less than its own volume, so there the meshes are asked too. Beside modelled threads a volume takes up to seconds; there it is enough that every face away
from the copies is still the same one.
"""

import FreeCAD as App
import Part

from . import raywitness

idle = {}           # (document, feature) -> what a pattern that changes nothing was made of, when that was right
TRIES = 1e-6, 0.0, 0.00101, 0.00203         # mm, the first is what FreeWorks' own patterns use


GRAZE = 0.06                                # mm between two round edges that touch in passing; wrong ones were seen up to 0.03
ASKED = 12                                  # that many of the copies that do are looked at each by itself
FEW, BIG = 8, 300                           # copies that do, and faces of the part: with more, looking takes many seconds


def fits(before, after, added, taken):
    """Whether a part of the volume before can have the volume after, when bosses of the volume added are joined to it
    and cuts of the volume taken are made in it."""
    near = 1e-3 * min(added + taken, before) + 1e-6 * before
    return -taken - near <= after - before <= added + near


def _winding(shape):
    from . import secondtry
    return secondtry._winding(shape)


def _size(tool):
    """The volume of a copy at most: of a thread that of its box, because its own takes seconds and is often wrong."""
    if not _winding(tool):
        return abs(tool.Volume)
    box = tool.BoundBox
    return box.XLength * box.YLength * box.ZLength


def _kept(before, after, tools):
    """Every face of the part before that no tool comes near is in the part after, and something has changed. The same face
    has the same box; isSame says no to it when FreeCAD's pattern has put the part in its place again."""
    faces, known = after.Faces if after.Solids else [], {}
    for face in faces:
        known.setdefault(_box(face), []).append(face)
    boxes = [tool.BoundBox for tool in tools]
    for box in boxes:
        box.enlarge(0.01)
    kept = away = 0
    for face in before.Faces:
        same = any(face.isPartner(other) for other in known.get(_box(face), ()))
        far = not any(box.intersect(face.BoundBox) for box in boxes)
        if far and not same:
            return False
        kept += same
        away += far
    return away > 0 and kept < len(faces)


def lost(before, after, tools, adds):
    """Whether a result that doesn't add up is wrong: much of the part is gone (or it is much too big), also away from the
    tools, or the meshes say so."""
    if not after.Solids:
        return True
    if _kept(before, after, tools):
        return False
    size = sum(abs(tool.Volume) for tool in tools)
    return not before.Volume * 0.9 - size <= after.Volume <= before.Volume * 1.1 + size or \
        raywitness.says(before, Part.makeCompound(tools), after, adds) is False


def _box(face):
    box = face.BoundBox
    return tuple(round(v, 6) for v in (box.XMin, box.YMin, box.ZMin, box.XMax, box.YMax, box.ZMax))


def _volumes(tools):
    """The volumes of the tools together. Most are copies of each other."""
    known, out = {}, 0.0
    for tool in tools:
        key = len(tool.Faces), len(tool.Edges), round(tool.Length, 5), round(tool.Area, 5)
        if key not in known:
            known[key] = _size(tool)
        out += known[key]
    return out


def boolean(cut, shape, tools, first=TRIES[0]):
    """(shape without the tools, or joined to them; whether it adds up). When the first tolerance gives something that
    cannot be right, the others are tried; when none is right, the result with the first one is returned."""
    if not shape.Solids:                # surfaces: their volume says nothing
        return (shape.cut(tools, first) if cut else shape.fuse(tools, first)), True
    given = sizes = None
    winding = _winding(shape)
    for value in (first,) + tuple(t for t in TRIES if t != first):
        result = shape.cut(tools, value) if cut else shape.fuse(tools, value)
        if winding and _kept(shape, result, tools):
            return result, True
        if sizes is None:
            given, volume = result, _volumes(tools)
            sizes = shape.Volume, 0.0 if cut else volume, volume if cut else 0.0
        if result.Solids and fits(sizes[0], result.Volume, *sizes[1:]):
            return result, True
    return given, False


def _changes(obj, seeds=None):
    """[boss volume, cut volume] of all copies FreeCAD's pattern or mirror should make, or None when it isn't known. seeds is
    filled with what it copies, as patterns._seeds_in gives it."""
    from . import patterns, refpattern
    if obj.TypeId not in patterns.STOCK_PATTERNS or getattr(obj, "TransformMode", "") == "Whole shape" or \
            obj.BaseFeature is None or getattr(obj, "Suppressed", False):
        return None
    way = refpattern.plain_moves(obj)
    if way is None:
        return None
    sums, found = [0.0, 0.0], patterns._seeds_in(obj)
    if seeds is not None:
        seeds += found
    for shape, cut in found:
        sums[cut] += _size(shape) * len(way[1])
    return sums if sums[0] or sums[1] else None


def _copies(obj, base, seeds=None):
    """[(shape, whether it is cut out)] of the copies that come near the part, in the coordinates of base."""
    from . import patterns
    return [(shape, cut) for shape, cut in patterns._stock_copies(obj, base, seeds or patterns._seeds_in(obj))
            if shape.BoundBox.intersect(base.BoundBox)]


def _circles(shape):
    """[centre, axis, radius] of the round edges of a shape, and of its cylinders' ends."""
    import numpy as np
    rows = set()
    for edge in shape.Edges:
        try:
            curve = edge.Curve
        except TypeError:               # an edge without a curve: the tip of a cone, the pole of a ball
            continue
        if curve.TypeId == "Part::GeomCircle":
            rows.add(tuple(round(v, 7) for v in (*curve.Center, *curve.Axis, curve.Radius)))
    return np.array(sorted(rows)).reshape(-1, 7)


def _graze(base, tools):
    """The tools of which a round edge passes one of the part at some hundredths of a millimetre, seen along their axis:
    from inside, or beside it."""
    import numpy as np
    known, out = _circles(base), []
    if not len(known):
        return out
    for tool in tools:
        box = tool.BoundBox
        box.enlarge(GRAZE)
        reach = known[:, 6]
        near = known[np.all([(known[:, i] + reach >= low) & (known[:, i] - reach <= high) for i, (low, high) in
                             enumerate(((box.XMin, box.XMax), (box.YMin, box.YMax), (box.ZMin, box.ZMax)))], axis=0)]
        if not len(near):
            continue
        for row in _circles(tool):
            along = near[:, 3:6] @ row[3:6]
            to = near[:, :3] - row[:3]
            apart = np.linalg.norm(to - np.outer(to @ row[3:6], row[3:6]), axis=1)
            touch = np.minimum(abs(apart - abs(near[:, 6] - row[6])), abs(apart - near[:, 6] - row[6]))
            if ((abs(along) > 0.999999) & (touch < GRAZE) & (apart > 1e-6)).any():
                out.append(tool)
                break
    return out


def _told(before, tools, after, adds, touching):
    """What the meshes say of the part after: of the copies that graze a round edge each by itself, because one wrong copy of
    many is little of what they all change; of more than ASKED, of all together too."""
    whole = Part.makeCompound(tools)
    return raywitness.says(before, whole, after, adds, (touching[:ASKED] + ([whole] if len(touching) > ASKED else [])) or None)


def _says(obj, base, copies, after, near):
    """What the meshes say of a pattern or mirror of FreeCAD whose copies graze round edges of the part. True when none does.
    Of many copies: whether the finest tolerance gives the same volume, which takes a second for hundreds of them."""
    tools = [shape for shape, _cut in copies]
    if len({cut for _shape, cut in copies}) != 1:
        return True
    touching = _graze(base, tools)
    if not touching:
        return True
    if len(touching) > FEW or len(base.Faces) > BIG:
        result = base.cut(tools, TRIES[0]) if copies[0][1] else base.fuse(tools, TRIES[0])
        return abs(result.Volume - after) <= near
    return _told(base, tools, obj.Shape, not copies[0][1], touching)


def _again(obj, base, copies, after, near, doubt=False):
    """(what the pattern or mirror should be, whether it adds up), in the coordinates of base. after is the volume that
    FreeCAD's has: when this one has the same, the meshes aren't asked. doubt: it adds up as it is, only the meshes say no.
    So they are asked about each tolerance."""
    place = base.Placement
    result = Part.Shape(base)
    result.Placement = App.Placement()
    for shape, _cut in copies:
        shape.Placement = place.inverse().multiply(shape.Placement)
    good, steps = True, []
    for cut in (False, True):           # as FreeCAD does: first the bosses
        tools = [shape for shape, kind in copies if kind == cut]
        if tools:
            start = result
            for first in TRIES:         # (nearly always the first one: boolean tries the others itself when it cannot be)
                result, right = boolean(cut, start, tools, first)
                if not doubt:
                    break
                right = right and _told(start, tools, result, not cut, _graze(start, tools)) is not False
                if right:
                    break
            good = good and right
            steps.append((start, tools, result, not cut))
    if good and not doubt and abs(result.Volume - after) > near:
        good = all(raywitness.says(start, Part.makeCompound(tools), made, adds) is not False
                   for start, tools, made, adds in steps)
    if obj.Refine:
        result = result.removeSplitter()
    result.Placement = place
    return result, good


def _made_of(obj, of, copies):
    """The numbers that tell one pattern from another: the part before and after it, and where its copies stand."""
    out = []
    for row in of(obj.BaseFeature), of(obj):
        sums, count = row.sums()
        out += sums + count
    for shape, cut in copies:
        box = shape.BoundBox
        out += [box.XMin, box.YMin, box.ZMin, box.XMax, box.YMax, box.ZMax, float(cut), shape.countElement("Face"),
                shape.countElement("Edge")]
    return out


def look(obj, of):
    """Looks at a pattern or mirror of FreeCAD that was just built, and gives it the right shape when it is wrong.
    of(feature) keeps the volume of a feature's result. False when it is wrong and stays so."""
    seeds = []
    sums = _changes(obj, seeds)
    if sums is None:
        return True
    base = obj.BaseFeature.Shape
    if of(obj.BaseFeature).winding() and not obj.Shape.isNull() and \
            _kept(base, obj.Shape, [shape for shape, _cut in _copies(obj, base, seeds)]):
        return True
    from . import secondtry
    before = of(obj.BaseFeature).volume()
    if before <= 0.0:
        return True
    near = 1e-3 * min(sum(sums), before) + secondtry.noise(of(obj.BaseFeature), of(obj), sum(sums))
    after = of(obj).volume() if not obj.Shape.isNull() else 0.0
    wrong, doubt = after <= 0.0 or not fits(before, after, *sums), False
    copies = None
    if not wrong and abs(after - before) > near:
        copies = _copies(obj, base, seeds)
        if of(obj.BaseFeature).winding() or _says(obj, base, copies, after, near) is not False:
            return True
        doubt = True
    copies, key = copies or _copies(obj, base, seeds), (obj.Document.Name, obj.Name)
    if not copies:
        return not wrong
    made_of = _made_of(obj, of, copies) if not wrong and not doubt else ()
    if made_of and secondtry.near_by(made_of, idle.get(key, ())):
        return True
    result, good = _again(obj, base, copies, after, near, doubt)
    if doubt:
        if not good and abs(result.Volume - after) <= near:
            return True                 # the meshes say no to every tolerance, and they all give the same: it is right
        wrong = True
    if not good or len(result.Solids) > 1 and not getattr(obj.getParentGeoFeatureGroup(), "AllowCompound", True):
        return not wrong
    if wrong or abs(result.Volume - after) > near:
        obj.Shape = result
        obj.purgeTouched()
        App.Console.PrintLog("FreeCAD: %s: its copies were made again\n" % obj.Label)
    elif made_of:
        idle[key] = made_of
    return True
