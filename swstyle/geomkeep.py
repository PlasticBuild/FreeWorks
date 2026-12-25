# SPDX-License-Identifier: LGPL-2.1-or-later
"""Reading a sketch's geometry for a later `sketch.Geometry = ...`.

FreeCAD's Python `sketch.Geometry` hands out each sketch point (Part.Point) without its sketch
state: assigned back, every construction point becomes a real point (PartDesign Hole then drills a
hole at it) and a spline's knot points stop being the spline's own. Lines, arcs, circles and curves
keep theirs. read() returns the same list with that state put back on the points, so whatever is
done with the items (changed in place, copied, reordered, some dropped) each point keeps it.

    geos = geomkeep.read(sketch); ...; sketch.Geometry = geos
"""
import Part

EXTENSION = "Sketcher::SketchGeometryExtension"


def read(sketch):
    """sketch.Geometry (a new list, as FreeCAD gives it) with every point's construction flag,
    internal type, id and blocked state attached."""
    geos = sketch.Geometry
    if not any(isinstance(g, Part.Point) for g in geos):
        return geos
    try:
        import Sketcher
        facades = sketch.GeometryFacadeList
    except Exception:
        return geos
    for g, f in zip(geos, facades):
        if not isinstance(g, Part.Point) or g.hasExtensionOfType(EXTENSION):
            continue
        try:
            e = Sketcher.SketchGeometryExtension()
            e.Construction = f.Construction
            e.InternalType = f.InternalType
            e.Id = f.Id
            e.Blocked = f.Blocked
            g.setExtension(e)
        except Exception:
            pass
    return geos


def like(old, new):
    """new, carrying old's sketch state (construction flag, internal type, id): for an entity that
    is rebuilt from scratch in place of old."""
    try:
        if old.hasExtensionOfType(EXTENSION) and not new.hasExtensionOfType(EXTENSION):
            new.setExtension(old.getExtensionOfType(EXTENSION))
    except Exception:
        pass
    return new


def numbers(sketch):
    """The ids of the sketch's solid entities, for hand_on()."""
    return {sketch.getGeometryId(i) for i in range(sketch.GeometryCount) if not sketch.getConstruction(i)}


def hand_on(sketch, solid, pairs=None):
    """Rounding a corner that is kept leaves a construction line in place of each side and draws the side again, shorter:
    the construction line had kept the side's id, and the faces and edges of the part are named after it. So a fillet, a
    later sketch or a mate on that side was lost. The side gets its own id back.

    solid is numbers() from before the change. pairs, a list, is given (construction line, side) of each. Returns how many ids were given back."""
    geos, count = sketch.Geometry, 0
    ids = [sketch.getGeometryId(i) for i in range(len(geos))]
    drawn = [i for i in range(len(geos)) if ids[i] not in solid and not sketch.getConstruction(i)]
    for old, number in enumerate(ids):
        if number not in solid or not sketch.getConstruction(old):
            continue
        sides = [i for i in drawn if _part_of(geos[old], geos[i])]
        if sides:
            side = max(sides, key=lambda i: geos[i].length())
            sketch.setGeometryIds([(old, ids[side]), (side, number)])
            drawn.remove(side)
            if pairs is not None:
                pairs.append((old, side))
            count += 1
    if count:
        from . import keepnumbers
        keepnumbers.seen(sketch)        # the line drawn last no longer has the highest number
    return count


def _part_of(old, new, tol=1e-4):
    """new lies on the same line or circle as old, and inside it or end to end with it."""
    if old.TypeId != new.TypeId or not hasattr(new, "StartPoint"):
        return False
    ends = (new.StartPoint, new.EndPoint)
    if isinstance(old, Part.LineSegment):
        along = old.EndPoint - old.StartPoint
        if along.Length < tol or any((p - old.StartPoint).cross(along).Length > tol * along.Length for p in ends):
            return False
    elif isinstance(old, Part.ArcOfCircle):
        if (old.Center - new.Center).Length > tol or abs(old.Radius - new.Radius) > tol:
            return False
    else:
        return False
    if any((p - q).Length < tol for p in ends for q in (old.StartPoint, old.EndPoint)):
        return True
    shape = old.toShape()
    return all(shape.distToShape(Part.Vertex(p))[0] < tol for p in ends)


# The sketch kernel has no infinite line. Record the explicit choice on
# the simulated segment itself, so a long finite part is never mistaken
# for one. Geometry extensions follow undo, save and sketch reordering.
_INFINITE = "fw-infinite-line"


DRAWN_INFINITE = "drawn"


def mark_infinite(segment, restore=DRAWN_INFINITE):
    span = restore if restore == DRAWN_INFINITE else "%.17g" % restore
    marker = Part.GeometryStringExtension("%.17g:%s" % (segment.length(), span))
    marker.Name = _INFINITE
    segment.setExtension(marker)
    return segment


def clear_infinite(segment):
    if segment.hasExtensionOfName(_INFINITE):
        segment.deleteExtensionOfName(_INFINITE)


def finite_span(segment):
    """Saved length, DRAWN_INFINITE for a new infinite line, or None for a finite line."""
    import math
    if not segment.hasExtensionOfName(_INFINITE):
        return None
    try:
        original, restore = segment.getExtensionOfName(_INFINITE).Value.split(":")
        original = float(original)
        if restore != DRAWN_INFINITE:
            restore = float(restore)
            if not math.isfinite(restore) or restore <= 0.:
                return None
    except (AttributeError, TypeError, ValueError):
        return None
    # A trim or an explicit length edit may have shortened the segment
    # without removing the extension. The old marker no longer applies.
    if math.isfinite(original) and abs(original - segment.length()) <= 1e-5:
        return restore
    return None
