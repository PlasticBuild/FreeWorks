# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Hole Wizard Options that FreeCAD's Hole has no rows for: Near side countersink,
Under head countersink and Far side countersink (Head clearance is set on the Hole itself).

Each is a countersink cone of a diameter and an angle cut at one of the hole's edges: the near
side at the top (the counterbore's rim for a counterbore), under the head at the bottom of the
counterbore, the far side where the hole leaves the part. The feature sits right after the Hole
in the tree and reads the hole's points, direction and sizes from it, so moving a hole point
moves its countersinks.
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

from . import advancedhole
from . import simplefeature as sf
from .simplefeature import Field

V = App.Vector


def _points(hole):
    sketch = hole.Profile[0] if hole.Profile else None
    if sketch is None:
        return [], V(0, 0, 1)
    # Both the cut tools and the input solid must be in the owning body's
    # frame, even when the part or body has been moved or rotated.
    if hasattr(sketch, "getGlobalPlacement"):
        placement = sketch.getGlobalPlacement()
        body = hole.getParentGeoFeatureGroup()
        if body is not None:
            placement = body.getGlobalPlacement().inverse().multiply(placement)
    else:
        placement = sketch.Placement
    normal = placement.Rotation.multVec(V(0, 0, 1))
    out = []
    for index, geometry in enumerate(sketch.Geometry):
        try:
            if sketch.getConstruction(index):
                continue
        except Exception as _fw_err:
            _fw_log("holeoptions.py:47", _fw_err)
        if isinstance(geometry, Part.Point):
            out.append(placement.multVec(V(geometry.X, geometry.Y, geometry.Z)))
        elif isinstance(geometry, (Part.Circle, Part.ArcOfCircle)):
            out.append(placement.multVec(geometry.Center))
    return out, normal


def _cone(top, down, big, small, angle, up=0.0, walled=False):
    """A countersink cone: big radius at top, narrowing to small along down at the angle. up: it starts this far over
    it (see rises). walled: it starts exactly at top, see _walled."""
    if big <= small + 1e-6:
        return None
    drop = (big - small) / math.tan(math.radians(max(1.0, min(angle, 179.0))) / 2.0)
    if up:      # it ends without the small step below: where that met a round face, FreeCAD's cut took nothing away
        return advancedhole._solid(advancedhole.raised([(big, 0.0), (small, drop)], up, up <= LEAST), top, down, -up)
    if walled:
        return advancedhole._solid([(big, 0.0), (small, drop)], top, down)
    lip = 0.02
    return advancedhole._solid([(big + lip, 0.0), (big, lip), (small, lip + drop), (small, lip + drop + 0.01)],
                               top - down * lip, down)


def _walled(obj, base, top, out, radius):
    """True when the part stands over the face beside a countersink's mouth, as a pocket's wall over its floor. What the
    countersink starts higher elsewhere would leave a groove in that wall."""
    if not getattr(obj, "Walls", False):
        return False
    over = Part.makeCylinder(radius, 0.02, top, out)
    return base.BoundBox.intersect(over.BoundBox) and over.common(base).Volume > 1e-3 * over.Volume


OWN_ENDS_PARAM = "PMHoleOwnEnds"


def own_ends_on():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(OWN_ENDS_PARAM, True)
    except Exception:
        return True


def wants_own_ends(hole):
    """PMHoleOwnEnds on, an end condition whose positions can end at different depths, and more
    than one position."""
    try:
        from . import holeends
        return (own_ends_on() and getattr(hole, "HoleEnd", "") in holeends.OWN_ENDS
                and len(_points(hole)[0]) > 1)
    except Exception:
        return False


def _tip_length(hole, radius):
    """The drill point's length past the full diameter (0 for a flat bottom)."""
    if str(getattr(hole, "DrillPoint", "Flat")) != "Angled":
        return 0.0
    angle = float(getattr(hole, "DrillPointAngle", 118.0))
    return radius / math.tan(math.radians(max(1.0, min(angle, 179.0))) / 2.0)


def own_end_fills(hole, before):
    """Each position ends at its own depth: FreeCAD's one Hole goes as deep as the deepest
    position; here, for each shallower position, the part as it was before the hole, past where
    that position's hole ends (its drill point left open, as at the end of a FreeCAD hole). [] when
    every position goes as deep, or a position is so near another that its fill would close that one."""
    from . import holeends
    end = getattr(hole, "HoleEnd", "")
    if end not in holeends.OWN_ENDS or before is None or before.isNull():
        return []
    rows, d = holeends.position_depths(hole, end, getattr(hole, "HoleEndTarget", ""),
                                       float(getattr(hole, "HoleEndOffset", 0.0)),
                                       bool(getattr(hole, "HoleEndReverse", False)))
    known = [(p, t) for p, t in rows if t is not None]
    if len(known) < 2:
        return []
    full = float(hole.Depth)
    radius = float(hole.Diameter) / 2.0
    tip = _tip_length(hole, radius)
    for_depth = bool(getattr(hole, "DrillForDepth", False))
    cut = radius
    if getattr(hole, "ModelThread", False):
        cut = max(cut, float(hole.ThreadDiameter) / 2.0)
    wide = cut * 1.05 + 0.01          # the hole's cut, threads and all, inside this column
    reach = full + tip + max(before.BoundBox.DiagonalLength * 0.01, 1.0)
    fills = []
    for p, t in known:
        if t >= full - 1e-6:
            continue
        fill_radius = wide
        for q, _t in rows:
            if q is p:
                continue
            off = (q - p) - d * (q - p).dot(d)
            # Let each fill take at most a quarter of the free space.
            # Never overlap a neighboring bore or another fill.
            gap = off.Length - 2.0 * cut
            if gap <= 4e-6:
                fill_radius = 0.
                break
            fill_radius = min(fill_radius, cut + gap * 0.25)
        if not fill_radius:
            continue
        start = t - tip if for_depth else t          # where the full diameter ends
        column = Part.makeCylinder(fill_radius, reach - start, p + d * start, d)
        if tip > 1e-6:
            point = Part.makeCone(radius, 0.0, tip, p + d * start, d)
            column = column.cut(point)
        piece = before.common(column)
        # The column is a little wider than the hole. Where the hole cut nothing past this end, only that rim can meet
        # the part (a sloped far side): a sliver, which would rename the edges the threads and later features are on.
        if piece.Volume > 1e-9 and piece.common(Part.makeCylinder(cut, reach - start, p + d * start, d)).Volume > 1e-6:
            fills.append(piece)
    return fills


def _exit(hole, hits, top, down):
    """Where the hole at top leaves the part: the first way out for Up To Next, else the far side."""
    ways = sorted((v.Point - top).dot(down) for v in hits.Vertexes)
    if getattr(hole, "HoleEnd", "") == "Up To Next":
        for edge in hits.Edges:
            ends = sorted((v.Point - top).dot(down) for v in (edge.Vertexes[0], edge.Vertexes[-1]))
            if ends[0] < 1e-3:
                return top + down * ends[1]
    return top + down * ways[-1]


def _depths(hole, points):
    """How deep the hole goes at each of its positions, None for Through All."""
    from . import holeends
    end, full = getattr(hole, "HoleEnd", ""), float(hole.Depth)
    if end in holeends.OWN_ENDS:
        rows, _way = holeends.position_depths(hole, end, getattr(hole, "HoleEndTarget", ""),
                                              float(getattr(hole, "HoleEndOffset", 0.0)),
                                              bool(getattr(hole, "HoleEndReverse", False)))
        if len(rows) == len(points):
            return [full if depth is None else depth for _point, depth in rows]
    return [None if str(hole.DepthType) == "ThroughAll" else full] * len(points)


def _way_out(hole, before, top, down, depth=False):
    """Where the hole at top leaves the part it was drilled in; None when it does not. depth: how deep it goes there (None:
    through all). The last way out on its way counts, not a pocket that it only runs through. False: as before that."""
    line = Part.LineSegment(top, top + down * (before.BoundBox.DiagonalLength * 2)).toShape()
    try:
        hits = line.common(before)
    except Exception:
        return None
    if depth is not False:
        ways = [max((v.Point - top).dot(down) for v in edge.Vertexes) for edge in hits.Edges]
        ways = [way for way in ways if depth is None or way < depth + 0.02]
        return top + down * max(ways) if ways else None
    return _exit(hole, hits, top, down) if hits.Vertexes else None


def _opens(hole, spec):
    """True when the hole, or a countersink of the Type tab's choices, opens on a round face."""
    near = float(spec.get("near_dia") or 0.0) / 2.0 if spec.get("near") else 0.0
    if mouths(hole, max(_rim(hole), near)):
        return True
    if not spec.get("far") or hole.BaseFeature is None:
        return False
    points, normal = _points(hole)
    down = normal if getattr(hole, "Reversed", False) else -normal
    before, wide = hole.BaseFeature.Shape, float(spec.get("far_dia") or 7.0) / 2.0
    ends = [end for end in (_way_out(hole, before, top, down) for top in points) if end is not None]
    return bool(rises(before, ends, down, wide))


def insert_after(body, feature, kind, name):
    """A new feature of the body right after feature, also when other features follow it in the tree. The Tip is
    back before the next rebuild: features after the Tip count as rolled back and are frozen (rollbackhold)."""
    tip = body.Tip
    later = tip is not None and tip is not feature and feature in body.Group
    shown = later and App.GuiUp and tip.ViewObject is not None and tip.ViewObject.Visibility
    if later:
        body.Tip = feature
    try:
        return body.newObject(kind, name)
    finally:
        if later:
            body.Tip = tip
        if shown:
            tip.ViewObject.Visibility = True        # a new feature hides the one before it on the screen


# A drill for a round face starts at least this high over it (mm). Started level with the point it touches a shaft along
# a line: about one cut in thirty came out wrong or left the hole out, and FreeCAD said nothing.
LEAST = 0.05


def covered(sketch, shape, tops, out, rim):
    """[(top, height)] of the holes in shape that have to start higher than their plane. On a face that curves towards
    the drill (the inside of a bore) the part stands that high over the plane inside the rim, on any other round face it
    is LEAST. Nothing on a flat face. rim: the hole's radius there, or the offsets of points round it."""
    try:
        source, subs = sketch.AttachmentSupport[0]
        if subs[0].startswith("Face") and isinstance(source.Shape.getElement(subs[0]).Surface, Part.Plane):
            return []
    except Exception:       # not on a face
        pass
    return rises(shape, tops, out, rim)


def sloped(face, out):
    """True for a flat face that isn't square to out."""
    return isinstance(face.Surface, Part.Plane) and abs(face.Surface.Axis.dot(out)) < 1.0 - 1e-9


def rises(shape, tops, out, rim, slopes=False):
    """[(top, height)] of the points on the round faces of shape: how high it stands over the point, along out, inside
    the rim, and a little more, or LEAST. rim: a radius, or the offsets of points round it. slopes: also of those on
    flat faces that aren't square to out, which rise on one side of the point."""
    if not isinstance(rim, (list, tuple)):
        side = out.cross(V(1, 0, 0) if abs(out.x) < 0.9 else V(0, 1, 0)).normalize() * rim
        rim = [App.Rotation(out, 15.0 * k).multVec(side) for k in range(24)]
    faces = []
    for face in shape.Faces:
        if not isinstance(face.Surface, Part.Plane) or (slopes and sloped(face, out)):
            box = face.BoundBox        # of the drawn triangles, which can end short of a round face
            box.enlarge(box.DiagonalLength * 0.1 + 1e-3)
            faces.append((face, box))
    found = []
    for top in tops:
        high, flat, stands = 0.0, 0.0, False
        for face, box in faces:
            if not box.isInside(top) or face.distToShape(Part.Vertex(top))[0] > 1e-3:
                continue
            if isinstance(face.Surface, Part.Plane):
                lean = abs(face.Surface.Axis.dot(out))
                if lean > 0.1:      # (nearly along the hole, it has no height to speak of)
                    flat = max(flat, max(offset.Length for offset in rim) * math.sqrt(1.0 - lean * lean) / lean)
                    stands = True
                continue
            stands = True
            for start in [top + offset * k for offset in rim for k in (1.0, 0.6)]:
                try:
                    hits = Part.Line(start, start + out).intersectCS(face.Surface)[0]
                except Exception:       # beside the surface
                    continue
                ways = [(V(p.X, p.Y, p.Z) - start).dot(out) for p in hits]
                if ways:
                    high = max(high, min(ways, key=abs))
        if high > 1e-5:
            # a little more: a drill that starts level with the highest points only touches them, and the cut gets loose
            # edges there
            high = min(high, max(offset.Length for offset in rim)) * 1.05 + 0.01
        if flat > 1e-5:
            high = max(high, flat * 1.05 + 0.01)
        if stands:
            found.append((top, max(high, LEAST)))
    return found


def mouths(hole, rim=0.0):
    """covered() for a Hole Wizard hole."""
    sketch = hole.Profile[0] if hole.Profile else None
    before = hole.BaseFeature.Shape if hole.BaseFeature is not None else None
    if sketch is None or before is None or before.isNull():
        return []
    points, normal = _points(hole)
    return covered(sketch, before, points, -normal if getattr(hole, "Reversed", False) else normal, rim or _rim(hole))


def _rim(hole):
    cut = str(getattr(hole, "HoleCutType", "None")) != "None"
    return max(float(hole.Diameter), float(hole.HoleCutDiameter) if cut else 0.0) / 2.0


def _open_mouths(obj, hole, base):
    """(part, tools) with the holes on faces that curve towards the drill open up to the face. The part before the hole
    is cut anew: what the Hole itself left there hangs together along a line of no width, and cutting that again
    gave loose pieces or no valid solid."""
    down = _points(hole)[1] * (1 if getattr(hole, "Reversed", False) else -1)
    found = mouths(hole)
    if not found:
        return base, []
    if obj.BaseFeature is hole and not hole.AddSubShape.isNull():
        drill = hole.AddSubShape.copy()
        drill.Placement = hole.Placement.multiply(drill.Placement)
        before = hole.BaseFeature.Shape
        for extra in (0.0, 0.03, 0.07, 0.15, 0.3, 0.5):
            opened = _raised(drill, [(top, high + extra) for top, high in found], down, _rim(hole), extra)
            part = before.cut(opened)
            if not _left_out(before, part, opened):
                return part, opened
        if max(high for _top, high in found) <= LEAST and not _left_out(before, base, drill.Solids):
            return base, []
        raise RuntimeError("FreeCAD could not cut the hole here. Move it a little or change its size")
    opened = [Part.makeCylinder(_rim(hole), high, top, -down) for top, high in found if high > LEAST]
    return (base.cut(opened), opened) if opened else (base, [])


def cut_all(before, tools, checked=True):
    """before without all of tools. FreeCAD's cut can leave one of them out, where a countersink meets another one or an
    edge of the part, and says nothing. Then it is cut in other ways, until nothing is left standing. checked: False for
    a hole of an older file, which keeps its shape."""
    if not checked:
        return before.cut(tools, 1e-6)

    def one_by_one(fuzzy):
        part = before
        for tool in tools:
            part = part.cut(tool, fuzzy)
        return part

    sound = before.isValid()        # (an opened part can have a fault elsewhere, and is cut all the same)
    for way in (lambda: before.cut(tools, 1e-6),
                lambda: before.cut(tools[0].fuse(tools[1:]) if tools[1:] else tools[0].removeSplitter()),
                lambda: before.cut(tools, 1e-5), lambda: one_by_one(0.0), lambda: one_by_one(1e-5),
                lambda: before.cut(tools, 1e-4)):
        part = way()
        if (part.isValid() or not sound) and not _stands(part, tools):
            return part
    raise RuntimeError("FreeCAD could not cut the hole here. Move it a little or change its size")


def _stands(part, tools):
    """True when some of tools still stands in part: lines close to the round walls of the tools run through the part.
    (_left_out, below, asks for single points, and takes a wall that is only cut in part for a whole one.)"""
    lines = []
    for tool in tools:
        for face in tool.Faces:
            surface = face.Surface
            if not isinstance(surface, (Part.Cylinder, Part.Cone)):
                continue
            middle = surface.Center if isinstance(surface, Part.Cylinder) else surface.Apex
            u0, u1, v0, v1 = face.ParameterRange
            for u in (0.05, 0.3, 0.55, 0.8):
                ends = []
                for v in (0.05, 0.95):
                    point = face.valueAt(u0 + (u1 - u0) * u, v0 + (v1 - v0) * v)
                    axis = middle + surface.Axis * (point - middle).dot(surface.Axis)
                    ends.append(point + (axis - point) * 0.05)
                if ends[0].distanceToPoint(ends[1]) > 1e-4:
                    lines.append(Part.makeLine(*ends))
    if not lines:
        return False
    return any(edge.Length > 1e-3 and part.isInside(edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2.0), 1e-6, False)
               for edge in Part.makeCompound(lines).common(part).Edges)


def _left_out(before, part, tools):
    """True when a cut of tools from before left part of a hole standing. FreeCAD's cut leaves a hole or its countersink
    out at some places, and says nothing. A wall of the drill that is no face of the part is looked at closer."""
    def wall(face):
        surface = face.Surface
        if isinstance(surface, Part.Cylinder):
            return surface.Radius, 0.0, surface.Center, surface.Axis
        if isinstance(surface, Part.Cone):
            return 0.0, abs(surface.SemiAngle), surface.Apex, surface.Axis
        return None

    def same(one, two):
        apart = two[2] - one[2]
        if one[1] == 0.0:
            apart = apart - one[3] * apart.dot(one[3])
        return abs(one[0] - two[0]) < 1e-5 and abs(one[1] - two[1]) < 1e-6 and apart.Length < 1e-3 \
            and abs(one[3].dot(two[3])) > 1.0 - 1e-9

    walls = [w for w in map(wall, part.Faces) if w is not None]
    for tool in tools:
        for face in tool.Faces:
            own = wall(face)
            if own is None or any(same(own, w) for w in walls):
                continue
            u0, u1, v0, v1 = face.ParameterRange
            for v in (0.1, 0.5, 0.9):
                for u in (0.05, 0.3, 0.55, 0.8):
                    point = face.valueAt(u0 + (u1 - u0) * u, v0 + (v1 - v0) * v)
                    middle = own[2] + own[3] * (point - own[2]).dot(own[3])
                    point = point + (middle - point) * 0.05
                    if part.isInside(point, 1e-6, False) and before.isInside(point, 1e-6, False) \
                            and tool.isInside(point, 1e-6, False):
                        return True
    return False


def _raised(drill, found, down, rim, extra=0.0):
    """The solids of a drill that starts higher at the tops of found; the last extra of it is not for the face. Each hole
    stays one solid: a cylinder set on top of the drill only touches it, and a cut with two such tools left edges
    millimetres off on imported parts."""
    solids = list(drill.Solids)
    for top, high in found:
        at = Part.Vertex(top)
        for index, solid in enumerate(solids):
            end = next((face for face in solid.Faces if isinstance(face.Surface, Part.Plane) and
                        abs(face.Surface.Axis.dot(down)) > 1.0 - 1e-9 and face.distToShape(at)[0] < 1e-5), None)
            if end is None:
                continue
            # where nothing stands over it, a countersink goes on at its angle
            wider = _wider(solid, end, top, down, high) if high <= LEAST + extra else None
            if wider is not None:
                longer = _turned(solid, wider, top, down, high) or solid.fuse(wider)
            else:
                more = end.extrude(down * -high)
                longer = Part.Solid(Part.Shell([f for f in solid.Faces + more.Faces if not f.isSame(end)]))
                if longer.Volume < 0:
                    longer.reverse()
            solids[index] = longer.removeSplitter()
            break
        else:       # two holes that run into each other are one solid, raised with the first
            if not any(solid.isInside(top, 1e-6, True) for solid in solids):
                solids.append(Part.makeCylinder(rim, high, top, -down))
    return solids


def _wider(solid, end, top, down, high):
    """The piece that lets a countersink go on at its angle over the end of its drill (see advancedhole.raised), or None
    when the drill starts straight."""
    edge = max(end.Edges, key=lambda e: e.Length)
    if type(edge.Curve).__name__ != "Circle":
        return None
    side = next((f for f in solid.ancestorsOfType(edge, Part.Face) if isinstance(f.Surface, Part.Cone)), None)
    if side is None:
        return None
    radius = edge.Curve.Radius
    return Part.makeCone(radius, radius + high * math.tan(abs(side.Surface.SemiAngle)), high, top, -down)


def _turned(solid, wider, top, down, high):
    """solid with the piece wider on it, turned from one outline, or None when it is no plain drill. With the piece set
    on, an edge stays right where a shaft touches the drill, and FreeCAD's cut lost the mouth there at some sizes, without
    an error."""
    outline = set()
    for edge in solid.Edges:
        if type(edge.Curve).__name__ == "Circle":
            outline.add((round(edge.Curve.Radius, 9), round((edge.Curve.Center - top).dot(down), 9)))
    outline = sorted(outline, key=lambda point: (point[1], -point[0]))
    last = max((vertex.Point - top).dot(down) for vertex in solid.Vertexes)
    if len(outline) < 2 or abs(outline[0][1]) > 1e-6:
        return None
    if last > outline[-1][1] + 1e-6:        # the drill's tip
        outline.append((0.0, last))
    try:
        whole = advancedhole._solid(advancedhole.raised(outline, high, True), top, down, -high)
    except Exception as error:
        _fw_log("holeoptions.py:turned", error)
        return None
    return whole if whole.isValid() and abs(whole.Volume - solid.Volume - wider.Volume) < 1e-6 * whole.Volume else None


def _countersinks(obj, base):
    hole = obj.Hole
    if hole is None or hole.TypeId != "PartDesign::Hole":
        raise RuntimeError("Pick a Hole Wizard hole")
    points, normal = _points(hole)
    if not points:
        return None, None
    if getattr(obj, "Mouth", False):
        base, opened = _open_mouths(obj, hole, base)
    else:
        opened = []
    fills = []
    if getattr(obj, "OwnEnds", False):
        try:
            fills = own_end_fills(hole, hole.BaseFeature.Shape if hole.BaseFeature is not None else None)
        except Exception as error:
            raise RuntimeError("The holes could not end at their own depths: %s" % error)
        if fills:
            base = base.fuse(fills)
    down = normal if getattr(hole, "Reversed", False) else -normal
    radius = float(hole.Diameter) / 2.0
    cut = str(getattr(hole, "HoleCutType", "None")) != "None"
    rim = float(hole.HoleCutDiameter) / 2.0 if cut else radius
    cbore_depth = float(hole.HoleCutDepth) if cut and "ountersink" not in str(hole.HoleCutType) else 0.0
    before = hole.BaseFeature.Shape if hole.BaseFeature is not None else base
    tools = []

    def over(top, out, wide):
        found = rises(before, [top], out, wide) if getattr(obj, "Mouth", False) else []
        if getattr(obj, "Walls", False):
            found = found + rises(before, [top], out, wide, True)
        return max([high for _top, high in found] or [0.0])

    depths = _depths(hole, points) if obj.FarSide and getattr(obj, "Walls", False) else [False] * len(points)
    for top, depth in zip(points, depths):
        if obj.NearSide:
            wide = float(obj.NearDiameter) / 2.0
            tools.append(_cone(top, down, wide, rim, float(obj.NearAngle), over(top, -down, wide),
                               _walled(obj, before, top, -down, wide)))
        if obj.UnderHead and cbore_depth > 1e-6:
            tools.append(_cone(top + down * cbore_depth, down, float(obj.UnderDiameter) / 2.0, radius,
                               float(obj.UnderAngle)))
        if obj.FarSide:
            exit_point = _way_out(hole, before, top, down, depth)
            if exit_point is None:
                continue
            wide = float(obj.FarDiameter) / 2.0
            tools.append(_cone(exit_point, -down, wide, radius, float(obj.FarAngle), over(exit_point, down, wide),
                               _walled(obj, before, exit_point, down, wide)))
    tools = [t for t in tools if t is not None]
    if not tools:
        return (base, Part.makeCompound(fills + opened)) if fills or opened else (None, None)
    return cut_all(base, tools, bool(getattr(obj, "Walls", False))), Part.makeCompound(tools + opened)


HOLE_OPTIONS = sf.Spec(
    "SWStyle_HoleOptions", "Hole Options", "Hole Options",
    "Near side, under head and far side countersinks of a Hole Wizard hole.",
    "FEATURES_HOLE_WIZARD", "PartDesign_Hole",
    [Field("Hole", "pick", "Hole", what="Feature", tip="The Hole Wizard hole"),
     Field("NearSide", "bool", "Near side countersink", False),
     Field("NearDiameter", "length", "Near Side Countersink Diameter", 8.0, tip="Near Side countersink diameter"),
     Field("NearAngle", "angle", "Near Side Countersink Angle", 90.0, tip="Near Side countersink angle"),
     Field("UnderHead", "bool", "Under head countersink", False),
     Field("UnderDiameter", "length", "Under Head Countersink Diameter", 7.0, tip="Under Head countersink diameter"),
     Field("UnderAngle", "angle", "Under Head Countersink Angle", 90.0, tip="Under Head countersink angle"),
     Field("FarSide", "bool", "Far side countersink", False),
     Field("FarDiameter", "length", "Far Side Countersink Diameter", 7.0, tip="Far Side countersink diameter"),
     Field("FarAngle", "angle", "Far Side Countersink Angle", 90.0, tip="Far Side countersink angle"),
     Field("OwnEnds", "bool", "Each position ends at its own depth", False,
           shown=lambda o: own_ends_on(),
           tip="Up To Next, Up To Surface, Offset From Surface: each hole ends where its own end condition "
               "says (FreeCAD's Hole takes the deepest)"),
     Field("Mouth", "bool", "Open at the face", False, shown=lambda o: False,
           tip="On a face that curves towards the drill: the hole is open up to the face"),
     Field("Walls", "bool", "Follow the faces beside the hole", True, legacy=False, shown=lambda o: False,
           tip="The far side countersink is open up to a sloped face, and no groove is left in a wall beside the hole")],
    _countersinks, subtractive=True)


def make(hole, spec):
    """The Hole Options feature after hole, from the Type tab's choices; None when none are on."""
    on = [k for k in ("near", "under", "far") if spec.get(k)]
    ends, mouth = wants_own_ends(hole), _opens(hole, spec)
    if not on and not ends and not mouth:
        return None
    doc = hole.Document
    body = None
    for parent in hole.InList:
        if parent.TypeId == "PartDesign::Body":
            body = parent
    if body is None:
        return None
    obj = insert_after(body, hole, HOLE_OPTIONS.type, HOLE_OPTIONS.internal)
    sf.Feature(obj, HOLE_OPTIONS)
    if App.GuiUp and hole.ViewObject is not None:
        sf.View(obj.ViewObject)
    obj.Label = hole.Label + " Countersinks"
    obj.Hole = hole
    obj.NearSide, obj.UnderHead, obj.FarSide = bool(spec.get("near")), bool(spec.get("under")), bool(spec.get("far"))
    obj.OwnEnds, obj.Mouth = ends, mouth
    for key, prop in (("near", "Near"), ("under", "Under"), ("far", "Far")):
        if spec.get(key + "_dia"):
            setattr(obj, prop + "Diameter", float(spec[key + "_dia"]))
        if spec.get(key + "_angle"):
            setattr(obj, prop + "Angle", float(spec[key + "_angle"]))
    if on:
        _tell_patterns(hole, obj)
    _row(obj, on)
    return obj


def _row(obj, on):
    """SolidWorks has one row for a hole. The step that only opens it at a round face, or lets it end at its own depth,
    gets none; with countersinks it has its own."""
    view = obj.ViewObject if App.GuiUp else None
    if view is not None and view.ShowInTree != bool(on):
        view.ShowInTree = bool(on)


def _tell_patterns(hole, obj):
    """The patterns and mirrors of a hole that got its countersinks later copy them too."""
    for pattern in hole.InList:
        # FreeCAD's own pattern can only repeat a cut, not the holes that end or open in their own way
        prop = next((p for p in ("Features", "Originals") if p in pattern.PropertiesList), None)
        if prop is None or (prop == "Originals" and (obj.OwnEnds or obj.Mouth)):
            continue
        copied = list(getattr(pattern, prop) or [])
        if hole in copied and obj not in copied:
            setattr(pattern, prop, copied + [obj])


def existing(hole):
    """The Hole Options feature of hole, or None."""
    for obj in hole.InList:
        if getattr(obj, "SWStyleKind", "") == HOLE_OPTIONS.internal and getattr(obj, "Hole", None) is hole:
            return obj
    return None


def sync(hole, spec):
    """Edit Feature: the Hole Options feature follows the Type tab's choices (made, changed or removed)."""
    on = [k for k in ("near", "under", "far") if spec.get(k)]
    obj = existing(hole)
    ends, mouth = wants_own_ends(hole), _opens(hole, spec)
    if obj is not None and "OwnEnds" in obj.PropertiesList and (ends or own_ends_on()):
        obj.OwnEnds = ends
    if obj is not None and "Mouth" in obj.PropertiesList and obj.Mouth != mouth:
        obj.Mouth = mouth
    if not on and not mouth and not (ends or (obj is not None and getattr(obj, "OwnEnds", False))):
        if obj is not None:
            from . import handover
            doc = obj.Document
            body = None
            for parent in obj.InList:
                if parent.TypeId == "PartDesign::Body":
                    body = parent
            picks = handover.Picks(obj, [each for each in obj.InList if "SizeFor" in each.PropertiesList])
            if body is not None:
                was_tip = body.Tip is obj
                body.removeObject(obj)
                if was_tip:
                    body.Tip = hole
            picks.give(hole)
            doc.removeObject(obj.Name)
            if App.GuiUp and hole.ViewObject is not None:
                hole.ViewObject.Visibility = True
        return None
    if obj is None:
        obj = make(hole, spec)
        if obj is not None and App.GuiUp and hole.ViewObject is not None and obj.ViewObject is not None:
            for prop in ("ShapeAppearance", "LineColor", "PointColor", "Transparency", "DisplayMode"):
                try:
                    setattr(obj.ViewObject, prop, getattr(hole.ViewObject, prop))
                except Exception as _fw_err:
                    _fw_log("holeoptions.py:182", _fw_err)
            body = obj.getParentGeoFeatureGroup()
            shown = hole.ViewObject.Visibility or (body is not None and body.Tip is obj)
            hole.ViewObject.Visibility = False
            obj.ViewObject.Visibility = shown
        return obj
    was = _chosen(obj)
    obj.NearSide, obj.UnderHead, obj.FarSide = bool(spec.get("near")), bool(spec.get("under")), bool(spec.get("far"))
    for key, prop in (("near", "Near"), ("under", "Under"), ("far", "Far")):
        if spec.get(key + "_dia"):
            setattr(obj, prop + "Diameter", float(spec[key + "_dia"]))
        if spec.get(key + "_angle"):
            setattr(obj, prop + "Angle", float(spec[key + "_angle"]))
    if "Walls" in obj.PropertiesList and _chosen(obj) != was:       # an older hole keeps its shape until it is changed
        obj.Walls = True
    if on:
        _tell_patterns(hole, obj)
    _row(obj, on)
    return obj


def _chosen(obj):
    """The countersinks of a Hole Options feature."""
    return [float(getattr(obj, side + name)) for side in ("Near", "Under", "Far") for name in ("Diameter", "Angle")] \
        + [obj.NearSide, obj.UnderHead, obj.FarSide]


def register():
    sf.register(HOLE_OPTIONS)
