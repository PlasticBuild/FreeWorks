# SPDX-License-Identifier: LGPL-2.1-or-later
"""Up To Next over an uneven part: every part of the outline goes as far as it meets the part first.

FreeCAD's "To first" looks along one line from the middle of the outline and ends the whole extrude at the face it finds
there. Over a step, a pit, a rib or a round rim a boss hung in the air beside it, and a cut left material or went on past
a gap, without a message. As in SOLIDWORKS the boss now fills the space up to the part, and the cut takes the material up
to the next gap.

uptoends looks at the extrude after each rebuild and asks fill() when FreeCAD's own end is not wrong otherwise. The end is
made from a plain extrude right through the part, and FreeCAD's stays when a part of a boss's outline goes past the part,
or when it can't be told where the part is met.

Only for a feature that got Up To Next since this came: EACH (and EACH + "2" for Direction 2) is set then, and saved with
it. One of an older file, or of an opened SOLIDWORKS part, which is compared with the shape in the file, ends as it did.
"""
import FreeCAD as App

EACH = "FwNextEach"
SWITCH = "UpToNextUneven"       # Mod/FreeWorks: off = FreeCAD's own end
ROUND = ("Part::GeomCylinder", "Part::GeomSphere")
_before = {}                    # (document, feature, property) -> the End Condition it had


def enabled():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(SWITCH, True)


def on(obj, n):
    """Whether Direction n of the extrude is an Up To Next that follows the part."""
    from . import weldnext
    return bool(getattr(obj, EACH + ("2" if n == 2 else ""), False)) and weldnext._next(obj, n) and not weldnext.kept(obj, n)


def choose(obj, prop):
    """The End Condition of a direction has become Up To Next."""
    name = EACH + prop[4:]
    if name not in obj.PropertiesList:
        obj.addProperty("App::PropertyBool", name, "FreeCAD", "Up To Next follows an uneven part", 0, False, True)
    if not getattr(obj, name):
        setattr(obj, name, True)


def needed(obj, tool, body, begin, way, up, sides, least=0.0):
    """Whether the extrude ends in the air (a cut: in the material) somewhere, or goes on behind a gap. least: how large a
    face must be to count, for the slivers that a boolean operation leaves."""
    from . import uptoends
    cut = obj.TypeId == "PartDesign::Pocket"
    pieces = (tool.common(body) if cut else tool.cut(body)).Solids
    if not pieces:
        return True                     # FreeCAD's end is broken
    if body.countElement("Face") > 60:  # asking a large part for one point after the other is slow
        import Part
        box = App.BoundBox()
        for piece in pieces:
            box.add(piece.BoundBox)
        box.enlarge(1.0)
        near = body.common(Part.makeBox(box.XLength, box.YLength, box.ZLength, App.Vector(box.XMin, box.YMin, box.ZMin)))
        if near.Solids and near.isValid():
            body = near
    for piece in pieces:
        low, high = uptoends._reach(piece, up)
        if low > begin + 1e-5 or high < begin - 1e-5:
            return True
        for n, go in sides:
            for face in piece.Faces:
                looks = uptoends.facing(face, go)
                if looks == 0.0 or face.Area <= least:
                    continue
                if looks == 1.0 and face.Surface.TypeId in ROUND and sum(f.Area for f in _behind(face, go) or ()) > max(least, 1e-4):
                    looks = None            # a narrow part of it looks back
                if looks != 1.0:            # it looks back at the sketch, or a part of it does
                    level = uptoends._reach(face, up)
                    if (level[1] - begin if n == 1 else begin - level[0]) > 1e-5:
                        parts = _behind(face, go) if least else None
                        if parts is None or sum(f.Area for f in parts) > least:
                            return True
                    continue
                for at in uptoends._grid(face, 3):
                    point = face.valueAt(*at)
                    if (point.dot(up) - begin) * (1 if n == 1 else -1) > 1e-5 and face.normalAt(*at).dot(go) > 1e-3 \
                            and body.isInside(point + go * 1e-4, 1e-7, False) == cut:
                        return True
    return False


def _behind(face, go):
    """The parts of a face that look against go; None when they can't be told."""
    import Part
    from . import uptoends
    looks, surface = uptoends.facing(face, go), face.Surface
    if looks == 0.0 or looks is not None and surface.TypeId not in ROUND:
        return [face] if looks < 0 else []
    if surface.TypeId not in ROUND:
        return None
    # the line that divides a round face lies in a plane through its axis or its middle
    normal = go - surface.Axis * go.dot(surface.Axis) if surface.TypeId == ROUND[0] else App.Vector(go)
    if normal.Length < 1e-6:
        return []
    size = 2.0 * face.BoundBox.DiagonalLength + 1.0
    middle = face.BoundBox.Center
    normal.normalize()
    middle = middle - normal * (middle - surface.Center).dot(normal)
    turn = App.Rotation(App.Vector(0, 0, 1), normal)
    plane = Part.makePlane(size, size)
    plane.Placement = App.Placement(middle - turn.multVec(App.Vector(size / 2, size / 2, 0)), turn)
    parts = face.generalFuse([plane])[1][0] or [face]       # (empty: the plane does not meet the face)
    looks = [uptoends.facing(f, go) for f in parts]
    return None if None in looks else [f for f, look in zip(parts, looks) if look < 0]


def _without(piece, shadow, box):
    """piece less the shadow. The open kernel gives nothing at all for some faces that only touch: then in another way."""
    import Part
    block = Part.makeBox(box.XLength, box.YLength, box.ZLength, App.Vector(box.XMin, box.YMin, box.ZMin))
    for way in ("", "slack", "less of it", "the rest"):
        try:
            if way == "slack":
                left = piece.cut(shadow.Solids, 1e-5)
            elif way == "the rest":
                left = piece.common(block.cut(shadow.Solids).Solids)
            else:
                left = piece.cut((shadow.common(block) if way else shadow).Solids)
        except ValueError:
            continue
        if left.isValid():
            return left
    raise ValueError("no cut")


def _ahead(body, begin, up, sign, box):
    """The part of the body that lies on the far side of the sketch."""
    import Part
    size = body.BoundBox.united(box).DiagonalLength + 1.0
    way = up * (sign / up.Length)
    middle = box.Center
    middle = middle + way * (sign * begin / up.Length - middle.dot(way))
    turn = App.Rotation(App.Vector(0, 0, 1), way)
    block = Part.makeBox(2 * size, 2 * size, 2 * size)
    block.Placement = App.Placement(middle - turn.multVec(App.Vector(size, size, 0)), turn)
    return body.common(block)


def _first(run, body, begin, go, up, sign, far, cut):
    """The part of a long straight extrude up to where each part of the outline meets the part first, or None. sign: 1.0
    for Direction 1, -1.0 for Direction 2, which goes against up. far: how high the extrude goes."""
    from . import uptoends

    def low_high(shape):
        low, high = uptoends._reach(shape, up)
        return (low, high) if sign > 0 else (-high, -low)

    start = begin * sign
    out = [p for p in (run.common(body) if cut else run.cut(body)).Solids if low_high(p)[0] < start + 1e-5]
    if not out:
        return None
    # what lies behind a face that looks back at the sketch comes after a gap (a boss: after a ledge). The part's own faces
    # throw the shadows: cut to the outline, their shadows would have walls on the outline's walls
    box = App.BoundBox()
    for piece in out:
        box.add(piece.BoundBox)
    box.enlarge(1e-3)
    ahead = _ahead(body, begin, up, sign, box)
    behind, seen = [], go if cut else go * -1.0
    for face in ahead.Faces:
        if face.BoundBox.intersect(box) and low_high(face)[1] > start + 1e-5:
            some = _behind(face, seen)
            if some is None:
                return None
            behind += [f for f in some if low_high(f)[1] > start + 1e-5]
    for face in behind:
        shadow = face.extrude(go * (far - start + 1.0))
        if not shadow.Solids:
            return None
        rest = []
        for piece in out:
            if piece.BoundBox.intersect(shadow.BoundBox):
                rest += [p for p in _without(piece, shadow, box).Solids if low_high(p)[0] < start + 1e-5]
            else:
                rest.append(piece)
        out = rest
    if not out or any(not p.isValid() or not p.Volume > 0.0 for p in out):
        return None
    if not cut and any(low_high(p)[1] > far - 1e-3 for p in out):
        return None                         # a part of the outline goes past the part
    return out


def _beside_a_gap(run, body, some, up, sign):
    """Whether a cut would go on beside a gap that is narrower than its outline, and leave the material behind the gap.
    SOLIDWORKS goes up to what blocks the entire outline, so that end is not known to be right: FreeCAD's stays."""
    from . import uptoends

    def low_high(shape):
        low, high = uptoends._reach(shape, up)
        return (low, high) if sign > 0 else (-high, -low)

    left = run.common(body)
    for piece in some:
        left = left.cut(piece)
    left = [p for p in left.Solids if p.Volume > 1e-6 * run.Volume]
    return bool(left) and max(low_high(p)[1] for p in some) > min(low_high(p)[0] for p in left) + 1e-4


def look(obj, d):
    """What fill() needs when FreeCAD's end does not follow the part, else None. It changes nothing."""
    from . import uptoends, upbody
    base, tool = obj.BaseFeature, obj.AddSubShape.copy()
    if base is None or base.Shape.isNull() or tool.isNull() or obj.SideType == "Symmetric":
        return None
    count = 1 if obj.SideType == "One side" else 2
    if any(abs(uptoends._number(getattr(obj, name, 0.0))) > 1e-9 for name in ("TaperAngle", "TaperAngle2")[:count]):
        return None
    back = obj.Placement.inverse()
    way, up = back.Rotation.multVec(d), uptoends.rise(obj, d)
    lift = obj.Placement.Base.dot(up)
    up = back.Rotation.multVec(up)
    begin = uptoends.start_of(obj, d)
    begin = uptoends._start_seen(obj, tool, uptoends.ends(tool, way)[1], up) if begin is None else begin - lift
    if begin is None:
        return None
    body = base.Shape.copy()
    body.Placement = back.multiply(body.Placement)
    sides = [(n, way if n == 1 else way * -1.0) for n in range(1, count + 1) if on(obj, n)]
    if not sides or not needed(obj, tool, body, begin, way, up, sides):
        return None
    return tool, body, begin, back, up, sides, count


def fill(obj, found):
    """(the feature's shape, what it adds or takes away) in its own coordinates, following the part; None when that can't be
    made. It leaves the feature with plain depths: put its settings back."""
    from . import uptoends
    tool, body, begin, back, up, sides, count = found
    cut = obj.TypeId == "PartDesign::Pocket"
    low, high = uptoends._reach(body, up)
    if not uptoends.square(obj) and getattr(obj, "AlongSketchNormal", False):
        obj.AlongSketchNormal = False
    obj.SideType = "One side"
    made, runs = [], []
    for n, go in sides:
        sign = 1.0 if n == 1 else -1.0
        far = (high if n == 1 else -low) + 1.0 + 0.01 * (high - low)
        if far - begin * sign < 1e-3:
            return None
        if n == 2:
            uptoends.turn_round(obj)
        run = uptoends._run(obj, (far - begin * sign,), (0.0, 0.0), (False,))
        if n == 2:
            uptoends.turn_round(obj)
        if run is None:
            return None
        some = _first(run[1], body, begin, go, up, sign, far, cut)
        if some is None or cut and _beside_a_gap(run[1], body, some, up, sign):
            return None
        made += some
        runs.append(run[1])
    if count == 2:                      # the other direction stays as it is
        if len(sides) == 1:
            made += [p for p in tool.cut(runs[0]).Solids]
    whole = made[0] if len(made) == 1 else made[0].fuse(made[1:]).removeSplitter()
    outline = max(p.Volume for p in made) / (high - low)
    if needed(obj, whole, body, begin, None, up, sides, 1e-3 * outline):
        return None
    result = uptoends._result(obj, whole, back)
    return None if isinstance(result, str) else result


def ends_wrong(obj, found):
    """Whether FreeCAD's end, which look() found and fill() could not better, is wrong by more than a sliver."""
    tool, body, begin, _back, up, sides, _count = found
    if not tool.Solids:
        return False                    # FreeCAD made no end at all: uptoends makes one, and asks again
    from . import uptoends
    low, high = uptoends._reach(tool, up)
    if obj.TypeId == "PartDesign::Pocket" and _in_a_gap(tool, body, begin, up, sides):
        return False                    # it goes past a gap that is narrower than its outline: nothing is left behind
    area = tool.Volume / max(high - low, 1e-6)
    return needed(obj, tool, body, begin, None, up, sides, 1e-3 * area)


def _in_a_gap(tool, body, begin, up, sides):
    """Whether a cut ends, in each direction that follows the part, where its whole outline has come free for the first
    time: behind the part or in a gap as wide as the outline."""
    from . import uptoends
    taken = [uptoends._reach(p, up) for p in tool.common(body).Solids]
    low, high = uptoends._reach(tool, up)
    first, last = uptoends._reach(body, up)
    for n, go in sides:
        sign = 1.0 if n == 1 else -1.0
        # (right through the part nothing can be left in front of the end: asking there finds slivers that are not there)
        through = high > last - 1e-4 if n == 1 else low < first + 1e-4
        ends = [] if through else [f for f in tool.Faces if uptoends.facing(f, go) != 0.0 and any(f.normalAt(*at).dot(go) > 1e-3 for at in uptoends._grid(f, 3))
                and max(sign * h for h in uptoends._reach(f, up)) > sign * begin + 1e-5]
        if not (ends or through) or any(f.extrude(go * 0.01).common(body).Volume > 1e-6 * f.Area for f in ends):
            return False
        reached = None
        for lo, hi in sorted((lo, hi) if n == 1 else (-hi, -lo) for lo, hi in taken):
            if hi <= sign * begin + 1e-5:
                continue
            if reached is not None and lo > reached + 1e-4:
                return False
            reached = hi if reached is None else max(reached, hi)
        if reached is None:
            return False
    return True


class _Watch:
    """Notes that an extrude was given Up To Next: not one that a file brings, nor in an undo or while a feature is computed
    in another way for a moment."""

    def slotBeforeChangeObject(self, obj, prop):
        if prop in ("Type", "Type2") and getattr(obj, "TypeId", "") in ("PartDesign::Pad", "PartDesign::Pocket"):
            _before[obj.Document.Name, obj.Name, prop] = getattr(obj, prop, "")

    def slotChangedObject(self, obj, prop):
        if prop not in ("Type", "Type2") or getattr(obj, "TypeId", "") not in ("PartDesign::Pad", "PartDesign::Pocket"):
            return
        try:
            was = _before.pop((obj.Document.Name, obj.Name, prop), "")
            if getattr(obj, prop) != "UpToFirst" or was == "UpToFirst":
                return
            from . import draftends, nextside2, rollbackhold, uptoends
            doc = obj.Document
            if doc.Restoring or doc.Transacting or doc.Recomputing or doc.Name in rollbackhold.building or uptoends.busy(obj) \
                    or draftends.busy(obj) or nextside2.has(obj) and prop == "Type2":
                return
            choose(obj, prop)
        except Exception as err:
            App.Console.PrintLog("FreeCAD: nextfill.py:end condition: %s\n" % err)


WATCH = [None]


def install():
    if WATCH[0] is None:
        WATCH[0] = _Watch()
        App.addDocumentObserver(WATCH[0])
