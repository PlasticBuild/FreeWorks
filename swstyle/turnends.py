# SPDX-License-Identifier: LGPL-2.1-or-later
"""A Revolve or Cut-Revolve Up To Surface ends where it should.

FreeCAD keeps the wrong pieces of the turn in two cases, and the feature reads as valid all the same:
- a cut that leaves the material, crosses a gap and ends on a round face goes right through the part that face belongs to;
- a profile with an edge on the axis, up to a plane that does not hold the axis, gets a second piece on the far side of it.

Right after such a rebuild, before anything that uses the feature is rebuilt, some points of the outline are followed round
the axis. When material is added or taken away past the picked face, or left out before it, the same feature is computed
once more over a plain angle, split at the face, and gets the pieces that lie before it. Its own settings are put back at
once. When that does not help either, the feature gets the mark of an extrude that ends at the wrong place (uptoends.mark).

Only points whose circle really meets the picked face are judged; a face that has to be extended is left to FreeCAD.

Offset From Surface: FreeCAD has no such end. The page works out the angle at which the middle of the profile stops, and a
turn over that angle ends flat, through the axis. A feature with EXACT set gets the end the name promises instead: on the
face moved by the offset, all of the outline at the same distance from the picked face.
"""
import math

import FreeCAD as App

from . import uptoends

TYPES = ("PartDesign::Revolution", "PartDesign::Groove")
UP_TO = "UpToFace"
PLANES = ("App::Plane", "PartDesign::Plane")
KEPT = ("Type", "Type2", "Angle", "Angle2")
OFFSET = "Offset From Surface"
EXACT = "SWEndExact"            # + "" or "2": this direction ends on the moved face (features made earlier: flat)
CROSS = "The offset face must cross the whole outline of the revolve. Change the offset or the outline, or pick another face."
SWITCH = "RevolveEndsOnFace"    # Mod/FreeWorks: off = FreeCAD's own result
FULL = 2.0 * math.pi
STEP = 0.02                     # mm before and after the face at which the turn is looked at
_seen = set()


def _fw_log(site, err):
    if site not in _seen:
        _seen.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


def enabled():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(SWITCH, True)


def _sides(obj):
    return (1, 2) if obj.SideType == "Two sides" else (1,)


def _which(n):
    return "2" if n == 2 else ""


def _moved(obj, n):
    """Whether Direction n ends on a face moved by an offset."""
    if not getattr(obj, EXACT + _which(n), False) or getattr(obj, "SWEndCondition" + _which(n), "") != OFFSET or \
            (obj.Type2 if n == 2 else obj.Type) != "Angle" or getattr(obj, "SWParallelOffset", False):
        return False
    from . import flipside
    return obj.TypeId != "PartDesign::Groove" or not flipside.is_flipped(obj)      # (that one is taken off all round)


def _end(obj, n):
    return UP_TO if _moved(obj, n) else obj.Type2 if n == 2 else obj.Type


def _target(obj, n):
    """(the face Direction n goes up to, whether it has no edges), or None when it is not one of this body."""
    import Part
    if _moved(obj, n):
        return _offset_target(obj, n)
    link = obj.UpToFace2 if n == 2 else obj.UpToFace
    if not link or link[0] is None:
        return None
    source, subs = link
    if source.getParentGeoFeatureGroup() is not obj.getParentGeoFeatureGroup():
        return None
    subs = [subs] if isinstance(subs, str) else list(subs)
    faces = Part.getShape(source, subs[0] if subs else "", needSubElement=True).Faces
    return (faces[0], source.TypeId in PLANES) if len(faces) == 1 else None


class _Moved(object):
    """A face moved by an offset, square to itself, toward where the turn comes from or past the face."""

    def __init__(self, obj, n, face, endless, offset, past):
        import Part
        from . import revolvepm
        turn = _Turn(obj)
        self.way = 1.0 if n == 1 else -1.0
        self.face, self.endless, self.past = face, endless, past
        middle = revolvepm._centre(obj)
        self.start = turn.meets(middle, face, endless, self.way)
        if self.start is None:
            raise ValueError(CROSS)
        q = turn.at(middle, self.start * self.way)
        out = face.normalAt(*face.Surface.parameter(q))
        going = self._going(turn, face.Surface, q)
        if abs(going) < 1e-9:
            raise ValueError(CROSS)
        self.enters = going > 0
        side = 1.0 if (out.dot(turn.axis.cross(q - turn.foot(q))) * self.way > 0) == past else -1.0
        self.flat = face.Surface.TypeId == "Part::GeomPlane"
        if offset < 1e-9:
            self.sheet = face.copy()
        elif self.flat:
            self.sheet = face.copy()
            self.sheet.translate(out * side * offset)
        else:
            want = q + out * side * offset
            for d in (side * offset, -side * offset):
                try:
                    self.sheet = face.makeOffsetShape(d, 1e-6).Faces[0]
                except (RuntimeError, IndexError):         # moved further than its radius: nothing is left of it
                    continue
                u, v = self.sheet.Surface.parameter(want)
                if (self.sheet.Surface.value(u, v) - want).Length < 1e-4:
                    break
            else:
                raise ValueError(CROSS)
        self.surface = self.sheet.Surface
        if self.surface.TypeId == "Part::GeomCylinder":     # as long as the turn
            axis, base = App.Vector(self.surface.Axis), App.Vector(self.surface.Center)
            along = [(p - base).dot(axis) for p in turn.rim + [turn.base]]
            size = 2.0 * max(turn.radius(p) for p in turn.rim) + 1.0
            low, high = min(along) - size, max(along) + size
            tube = Part.makeCylinder(self.surface.Radius, high - low, base + axis * low, axis)
            self.sheet = next(f for f in tube.Faces if f.Surface.TypeId == "Part::GeomCylinder")

    def _going(self, turn, surface, q):
        """How fast the turn goes along the surface's own normal at q."""
        out = surface.Axis if surface.TypeId == "Part::GeomPlane" else surface.normal(*surface.parameter(q))
        return out.dot(turn.axis.cross(q - turn.foot(q))) * self.way

    def met(self, turn, p):
        """The angle at which p stops: where it crosses the moved face the same way round as the middle does, next to it."""
        free = self.flat or self.surface.TypeId == "Part::GeomCylinder"
        found = []
        for angle in turn.crossings(p, self.surface, self.way):
            q = turn.at(p, angle * self.way)
            if abs(angle - self.start) < 0.5 * math.pi and (self._going(turn, self.surface, q) > 0) == self.enters and \
                    (free or self.sheet.distToShape(_vertex(q))[0] < 1e-4):
                found.append(angle)
        return min(found, key=lambda angle: abs(angle - self.start)) if found else None


def _vertex(p):
    import Part
    return Part.Vertex(p)


def _offset_target(obj, n):
    """(the moved face, False), or None when its reference is gone."""
    from . import revolvepm
    end = revolvepm.recall(obj, _which(n))
    if not end or not end[1]:
        return None
    (source, sub), offset, past = end[1], end[2], end[3]
    face = revolvepm._ref_shape(source, sub, obj)
    if face.ShapeType != "Face":
        face = face.Faces[0]
    return _Moved(obj, n, face, not sub, offset, past), False


def can_offset(obj, which):
    """"" when Direction 1 ("") or 2 ("2") can end on its face moved by the offset, else why not."""
    n = 2 if which else 1
    try:
        turn, target = _Turn(obj), _offset_target(obj, n)
        if target is None or any(turn.meets(p, target[0], False, target[0].way) is None for p in turn.rim):
            return CROSS
    except ValueError as err:
        return str(err)
    except Exception as err:
        _fw_log("turnends.py:offset", err)
        return CROSS
    return ""


def _outline(obj):
    """The faces of the profile, in the body's coordinates."""
    import Part
    from . import upbody
    shape = upbody.profile_shape(obj)
    return shape.Faces or Part.makeFace(shape.Wires, "Part::FaceMakerBullseye").Faces


def _spread(some, many):
    step = max(1, len(some) // many)
    return some[::step]


class _Turn(object):
    """The turn of a feature: its axis, which way it goes and the points of its outline."""

    def __init__(self, obj):
        self.base, axis = App.Vector(obj.Base), App.Vector(obj.Axis)        # (copies: normalize() writes into a property)
        self.axis = axis.normalize() * (-1.0 if obj.Reversed else 1.0)
        self.faces = _outline(obj)
        self.inner = []
        for face in self.faces:
            points, threes = face.tessellate(max(0.05, 0.02 * face.BoundBox.DiagonalLength))
            middles = [(points[a] + points[b] + points[c]) * (1.0 / 3.0) for a, b, c in threes]
            self.inner += _spread([p for p in middles if self.radius(p) > 10 * STEP], 8)
        self.rim = [p for face in self.faces for edge in face.Edges for p in edge.discretize(7 if edge.Curve.TypeId == "Part::GeomLine" else 17) if self.radius(p) > 1e-6]

    def foot(self, p):
        return self.base + self.axis * (p - self.base).dot(self.axis)

    def radius(self, p):
        return (p - self.foot(p)).Length

    def at(self, p, angle):
        """Where p is after the angle, in Direction 1."""
        foot = self.foot(p)
        out = p - foot
        return foot + out * math.cos(angle) + self.axis.cross(out) * math.sin(angle)

    def meets(self, p, face, endless, way):
        """The first angle at which p gets to the face, going round one way (1.0 or -1.0), or None."""
        import Part
        if isinstance(face, _Moved):
            return face.met(self, p)
        for angle in self.crossings(p, face.Surface, way):
            if endless or face.distToShape(Part.Vertex(self.at(p, angle * way)))[0] < 1e-5:
                return angle
        return None

    def crossings(self, p, surface, way):
        """The angles at which p crosses the surface, going round one way, in order."""
        import Part
        foot = self.foot(p)
        out = p - foot
        r, side = out.Length, self.axis.cross(out)
        if surface.TypeId == "Part::GeomPlane":
            # n . (foot + out cos + side sin) = c
            n = surface.Axis
            a, b, c = n.dot(out), n.dot(side), (surface.Position - foot).dot(n)
            size = math.hypot(a, b)
            if size < 1e-9 or abs(c) > size:
                return []
            middle, half = math.atan2(b, a), math.acos(c / size)
            angles = [middle - half, middle + half]
        else:
            found = Part.Circle(foot, self.axis, r).intersectCS(surface)
            points = [App.Vector(q.X, q.Y, q.Z) for q in (found[0] if found else [])]
            angles = [math.atan2((q - foot).dot(side), (q - foot).dot(out)) for q in points]
        return [a for a in sorted((a * way) % FULL for a in angles) if 1e-7 < a < FULL - 1e-7]


def _ends(obj, turn, points):
    """{point number: [the angle of Direction 1, of Direction 2]} for the points that get to their faces."""
    out = {}
    plain = {1: math.radians(obj.Angle.Value), 2: math.radians(obj.Angle2.Value) if len(_sides(obj)) == 2 else 0.0}
    targets = {n: _target(obj, n) for n in _sides(obj) if _end(obj, n) == UP_TO}
    if any(target is None for target in targets.values()):
        return {}
    for i, p in enumerate(points):
        angles = [plain[n] if n not in targets else turn.meets(p, targets[n][0], targets[n][1], 1.0 if n == 1 else -1.0)
                  for n in (1, 2)]
        if None not in angles and sum(angles) < FULL - 1e-6:
            out[i] = angles
    return out


def _holds(solids, p):
    return any(s.BoundBox.isInside(p) and s.isInside(p, 1e-6, True) for s in solids)


def _wrong(obj, turn, ends, tool):
    """Whether the tool has something past the faces, or misses something before them."""
    own = tool.copy()
    own.Placement = obj.Placement.multiply(own.Placement)
    made = own.Solids
    base = obj.BaseFeature
    part = base.Shape.Solids if base is not None and not base.Shape.isNull() else []
    cuts = obj.TypeId == "PartDesign::Groove"
    for i, (one, two) in ends.items():
        p = turn.inner[i]
        step = STEP / turn.radius(p)
        rest = FULL - one - two
        if rest > 4 * step:
            # (FreeCAD's extra piece stops a few degrees before the start)
            for angle in (one + step, one + 0.25 * rest, one + 0.5 * rest, one + 0.75 * rest, one + 0.9 * rest,
                          FULL - two - min(0.07, 0.05 * rest), FULL - two - step):
                if _holds(made, turn.at(p, angle)):
                    return "past the face"
        if one + two > 4 * step:
            for angle in (one - step, 0.5 * (one - two), step - two):
                q = turn.at(p, angle)
                # (what a boss has in common with the part before may be left out, and so may a cut through the air)
                if not _holds(made, q) and _holds(part, q) == cuts:
                    return "not up to the face"
    return ""


def _sheet(turn, face, endless, way):
    """The face as wide as the turn, or itself when every point of the rim gets to it. None: it cannot be made wider."""
    import Part
    if isinstance(face, _Moved):
        if not face.flat:
            return face.sheet.copy()
        face, endless = face.sheet, True
    surface = face.Surface
    if not endless and all(turn.meets(p, face, False, way) is not None for p in turn.rim):
        return face
    if surface.TypeId != "Part::GeomPlane":
        return None
    n = App.Vector(surface.Axis)
    middle = turn.base - n * (turn.base - surface.Position).dot(n)
    size = 2.0 * max([(p - turn.base).Length for p in turn.rim]) + (middle - turn.base).Length + 1.0
    side = n.cross(App.Vector(1, 0, 0) if abs(n.x) < 0.9 else App.Vector(0, 1, 0)).normalize() * size
    other = n.cross(side)
    corners = [middle + side + other, middle - side + other, middle - side - other, middle + side - other]
    return Part.Face(Part.makePolygon(corners + corners[:1]))


def _lies_before(obj, turn, middle, targets):
    """Whether a piece none of the points followed runs through lies before the face, by its middle."""
    q = obj.Placement.multVec(middle)
    first = turn.inner[0] - turn.foot(turn.inner[0])
    out = q - turn.foot(q)
    if out.Length < 1e-6:
        return False
    angle = math.atan2(turn.axis.cross(first).dot(out), first.dot(out)) % FULL
    p = turn.at(q, -angle)
    for n, target in targets.items():
        far = target if isinstance(target, float) else turn.meets(p, target[0], target[1], 1.0 if n == 1 else -1.0)
        if far is not None and (angle if n == 1 else FULL - angle) < far - 1e-9:
            return True
    return False


def _build(obj, turn, ends):
    """(the feature's shape, its tool) in its own coordinates, or None. Leaves the feature with plain angles."""
    import Part
    angles, sheets, goals = [], [], []
    for n in _sides(obj):
        if _end(obj, n) != UP_TO:
            angles.append(math.radians((obj.Angle2 if n == 2 else obj.Angle).Value))
            goals.append(angles[-1])
            continue
        way, (face, endless) = 1.0 if n == 1 else -1.0, _target(obj, n)
        sheet = _sheet(turn, face, endless, way)
        if sheet is None:
            return None
        far = [turn.meets(p, face, False, way) if isinstance(face, _Moved) else turn.meets(p, sheet, True, way) if endless
               else turn.meets(p, face, False, way) or turn.meets(p, sheet, False, way) for p in turn.rim]
        if None in far:
            return None
        sheets.append(sheet)
        goals.append((face, endless))
        angles.append(max(far) + 0.1 * (max(far) - min(far)))       # (it may turn a little longer between the points)
    left = FULL - sum(angles)
    if left < 1e-4:
        return None
    more = min(0.02, 0.4 * left)
    for n, angle in zip(_sides(obj), angles):
        if _end(obj, n) == UP_TO:
            angle += more
        setattr(obj, "Type2" if n == 2 else "Type", "Angle")
        setattr(obj, "Angle2" if n == 2 else "Angle", math.degrees(angle))
    obj.recompute()
    if not obj.isValid():
        return None
    back = obj.Placement.inverse()
    for sheet in sheets:
        sheet.Placement = back.multiply(sheet.Placement)
    pieces = [p for solid in obj.AddSubShape.copy().Solids for p in uptoends._split(solid, sheets)]
    before = []
    for i, (one, two) in ends.items():
        for part in (0.02, 0.2, 0.4, 0.6, 0.8, 0.98):
            before.append(back.multVec(turn.at(turn.inner[i], one * part)))
            if two:
                before.append(back.multVec(turn.at(turn.inner[i], -two * part)))
    kept = [piece for piece in pieces if any(_holds([piece], q) for q in before) or
            _lies_before(obj, turn, piece.CenterOfMass, dict(zip(_sides(obj), goals)))]
    if not kept:
        return None
    tool = kept[0] if len(kept) == 1 else kept[0].multiFuse(kept[1:]).removeSplitter()
    if not tool.isValid():
        return None
    base, shape = obj.BaseFeature, tool
    single = obj.Shape.ShapeType == "Solid"
    if base is not None and not base.Shape.isNull():
        body = base.Shape.copy()
        body.Placement = back.multiply(body.Placement)
        shape = body.cut(tool) if obj.TypeId == "PartDesign::Groove" else body.fuse(tool)
    if getattr(obj, "Refine", False):
        shape = shape.removeSplitter()
    if len(shape.Solids) == 1 and single:
        shape = shape.Solids[0]
    if shape.isNull() or not shape.Solids or not shape.isValid() or single and shape.ShapeType != "Solid":
        return None
    shape.Placement = obj.Placement.multiply(shape.Placement)
    return shape, tool


def check(obj):
    """Looks at the revolve FreeCAD has just rebuilt, and gives it the right shape when it is wrong. Returns why that did not
    work, else ""."""
    import Part
    if getattr(obj, "Suppressed", False) or obj.SideType == "Symmetric" or obj.AddSubShape.isNull() or \
            not any(_end(obj, n) == UP_TO for n in _sides(obj)) or getattr(obj, "StartType", "Profile plane") != "Profile plane":
        return ""
    turn = _Turn(obj)
    if any(_moved(obj, n) for n in _sides(obj)):
        try:
            ends = _ends(obj, turn, turn.inner)
        except ValueError:
            ends = {}
        if len(ends) < len(turn.inner):
            return CROSS
        why = "offset"
    else:
        ends = _ends(obj, turn, turn.inner)
        why = _wrong(obj, turn, ends, obj.AddSubShape) if ends else ""
    if not why:
        return ""
    App.Console.PrintLog("FreeCAD: %s: made once more up to its face (%s)\n" % (obj.Label, why))
    key, made, own = uptoends._key(obj), None, (Part.Shape(obj.Shape), obj.AddSubShape)
    kept = [(name, getattr(obj, name)) for name in KEPT]
    kept = [(name, float(getattr(value, "Value", value)) if name.startswith("Angle") else value) for name, value in kept]
    formulas = [(e[0], e[1]) for e in obj.ExpressionEngine if e[0].lstrip(".") in KEPT]
    uptoends._busy.add(key)
    try:
        for name, _text in formulas:
            obj.setExpression(name, None)       # an angle driven by an equation would come back in the middle
        try:
            made = _build(obj, turn, ends)
            if made is not None and _wrong(obj, turn, ends, made[1]):
                made = None
        except Exception as err:
            _fw_log("turnends.py:build", err)
        finally:
            for name, value in kept:
                now = getattr(obj, name)
                if (float(now.Value) if name.startswith("Angle") else now) != value:
                    setattr(obj, name, value)
            for name, text in formulas:
                obj.setExpression(name, text)
        uptoends.give(obj, own if made is None else made)
        obj.purgeTouched()
    finally:
        uptoends._busy.discard(key)
    return "" if made is not None else CROSS if why == "offset" else uptoends.PAST


class _Watch:
    def slotRecomputedObject(self, obj):
        if getattr(obj, "TypeId", "") not in TYPES or uptoends.busy(obj):
            return
        try:
            if obj.isValid() and not obj.Document.Restoring:
                uptoends.mark(obj, check(obj) if enabled() else "")
        except Exception as err:
            _fw_log("turnends.py:recomputed", err)


_watch = []


def install():
    if not _watch:
        _watch.append(_Watch())
        App.addDocumentObserver(_watch[0])
