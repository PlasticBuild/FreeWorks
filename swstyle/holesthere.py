# SPDX-License-Identifier: LGPL-2.1-or-later
"""Which of a hole's positions and copies are still in the part.

A callout says "4X". A copy that a pattern puts beside the part, or one that a later cut takes away, is no hole any more,
and SOLIDWORKS doesn't count it. A hole is there when a piece of one of its round walls is: also a half one at the part's edge.

The part is looked at after the last feature that leaves the walls where they are: Flex, Scale, a bend and the like move them.
"""

import itertools
import math

import FreeCAD as App

MOVING = "Flex", "Deform", "Freeform", "Scale", "Flatten", "InsertPart"         # SWStyleKind
NEAR = 1e-3         # mm

_last = []          # [the part's shape, its walls by place]: a sheet asks for the same part many times


def _stays(obj):
    """The feature adds or takes away material, but doesn't move the walls that are there."""
    if obj.TypeId == "PartDesign::Draft" or getattr(obj, "SWStyleKind", "") in MOVING:
        return False
    if type(getattr(obj, "Proxy", None)).__name__ == "MoveFaceFeature":
        return obj.Mode == "Offset"             # a hole moved aside is one of them still, one made wider is not
    if obj.TypeId != "PartDesign::FeaturePython" or getattr(obj, "SWStyleKind", ""):
        return True
    module = type(obj.Proxy).__module__.split(".")          # sheet metal bends; other add-ons' features
    return module[-2:-1] == ["swstyle"] and not module[-1].startswith("sm") and not hasattr(obj, "RotateAngles")


def _part(hole):
    """The part's shape with the hole and all its copies in it, or None when nobody can say."""
    from . import patterns
    body = hole.getParentGeoFeatureGroup()
    at, chain = body.Tip if body is not None and body.TypeId == "PartDesign::Body" else None, []
    while at is not None and at is not hole and at not in chain:
        chain.append(at)
        at = getattr(at, "BaseFeature", None)
    if at is None:
        return None
    last, moved = hole, False
    for f in reversed(chain):
        if getattr(f, "Suppressed", False):
            continue
        copier = patterns.is_copier(f)
        if copier and (moved or getattr(f, "VarySketch", False) or getattr(f, "VaryInstances", False)
                       or getattr(f, "SWStyleKind", "") == "VariablePattern"):
            return None                         # its copies can have another size
        moved = moved or not _stays(f)
        if not moved:
            last = f
    return None if last.Shape.isNull() else last.Shape


def _foot(at, along):
    return at - along * at.dot(along)


def _by_place(shape):
    """{where its axis passes the origin, in hundredths of a millimetre: [wall]}"""
    from . import drawviewbodies
    if not _last or not _last[0].isEqual(shape):
        found = {}
        for wall in drawviewbodies._walls(shape):
            foot = _foot(wall[2], wall[3])
            found.setdefault(tuple(math.floor(x * 100) for x in foot), []).append(wall[1:])
        _last[:] = shape, found
    return _last[1]


def _wall_there(places, kind, at, along, radius, lo, hi):
    foot = _foot(at, along)
    for key in itertools.product(*({math.floor((x - NEAR) * 100), math.floor((x + NEAR) * 100)} for x in foot)):
        for kind2, at2, along2, radius2, ends in places.get(key, ()):
            way = along2.dot(along)
            if kind2 != kind or abs(abs(way) - 1) > 1e-6 or (at2 - at).cross(along).Length > NEAR or \
                    radius is not None and abs(radius - radius2) > 1e-4:
                continue
            lo2, hi2 = ends if way > 0 else (-ends[1], -ends[0])
            if min(hi, hi2) - max(lo, lo2) > 1e-6:
                return True
    return False


def _walls_of(walls, spot):
    """The walls of a hole's tool that belong to one of its positions: the ones round it, or a slot's two ends."""
    off = [_foot(at - spot, along) for _face, _kind, at, along, _radius, _ends in walls]
    mine = [w for w, o in zip(walls, off) if o.Length < NEAR]
    return mine or [w for w, o in zip(walls, off)
                    if any(w[1] == w2[1] and w[4] == w2[4] and (o + o2).Length < NEAR for w2, o2 in zip(walls, off))]


def places(hole, tool, spots, moves):
    """[(move, spot)] of the holes that are in the part. All of them when it can't be told, or when not one is found (the
    walls of a thread cut into the model are no cylinders). tool: what the hole cuts; both in the body's coordinates."""
    from . import drawviewbodies
    every = [(move, spot) for move in moves for spot in spots]
    shape = _part(hole)
    if shape is None:
        return every
    there = _by_place(shape)
    walls, kept, known = drawviewbodies._walls(tool), [], False
    of = [_walls_of(walls, spot) for spot in spots]
    for move in moves:
        zero = move.multVec(App.Vector())
        for spot, mine in zip(spots, of):
            found = not mine
            for _face, kind, at, along, radius, (lo, hi) in mine:
                at2, along2 = move.multVec(at), move.multVec(along) - zero
                shift = at2.dot(along2) - at.dot(along)
                if _wall_there(there, kind, at2, along2, radius, lo + shift, hi + shift):
                    found = known = True
                    break
            if found:
                kept.append((move, spot))
    return kept if known else every
