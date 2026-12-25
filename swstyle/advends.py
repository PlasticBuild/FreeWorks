# SPDX-License-Identifier: LGPL-2.1-or-later
"""Advanced Hole end conditions: how far each element goes, beyond a typed depth and Through All.

SolidWorks gives every element of an Advanced Hole its own End Condition. Besides Blind and Through All:
- Up To Next: to where the whole element first comes out of the material;
- Up To Vertex: to the height of a picked vertex;
- Up To Surface: to where the hole's axis meets a picked face or plane;
- Offset From Surface: that far short of it (Reverse offset: past it);
- Up To Next Element: the last near side element goes to the innermost far side element (or the other way).
Every hole position is worked out on its own and again on every rebuild, so the hole follows the part.
Use baseline dimensions: a Blind depth is measured from the side's face instead of from the element before.

An element is a line of the feature's Elements text (advancedhole.py). What this module adds is a tail of
words after the depth, which older versions skip:
    Straight 6.6 12 end=surface ref=EndRef1        Up To Surface; the pick is in the property EndRef1
    Straight 6.6 11 end=offset ref=EndRef1 off=1 rev
    Straight 6.6 13.5 end=element
    Straight 6.6 5.5 base=12                       12 from the face (5.5 of its own)
    Straight ISO M6 through dia=7.2                a standard size with a diameter of its own
    Tapered ANSI-Inch 1/4 12 taper=16              a tapered tap with the standard taper (advancedhole.PIPE)
The depth before the tail is the last one worked out, so an older version still builds the same hole.

On by default. Off hides the added end conditions from the page (holes that have them keep them):
User parameter:BaseApp/Preferences/Mod/FreeWorks/AdvancedHoleEnds (bool; the next page).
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


import FreeCAD as App

PARAM = "AdvancedHoleEnds"
BLIND, THROUGH = "Blind", "Through All"
NEXT, VERTEX, SURFACE, OFFSET = "Up To Next", "Up To Vertex", "Up To Surface", "Offset From Surface"
NEXT_ELEMENT = "Up To Next Element"
WORDS = {"next": NEXT, "vertex": VERTEX, "surface": SURFACE, "offset": OFFSET, "element": NEXT_ELEMENT}
_WORD_OF = {v: k for k, v in WORDS.items()}
NEED_REF = (VERTEX, SURFACE, OFFSET)
REF = "EndRef"                        # EndRef1, EndRef2...: the picked end of an element
REF_TYPE = "App::PropertyLinkSubListGlobal"
DEPTHS = "ElementDepths"              # the depths worked out, position after position (-1: through all)
SHORTEST = 1e-3                       # an element shorter than this has no room
LEGACY = "Element depth"              # NearEnd / FarEnd of the first version of this switch: not set


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, True)
    except Exception:
        return True


def _ah():
    from . import advancedhole
    return advancedhole


# ---------------------------------------------------------------- the words of a line
def split(words):
    """(the element's own words, {tail word: value}) of a line's words."""
    plain, tail = [], {}
    for word in words:
        key, equals, value = word.partition("=")
        if equals:
            tail[key.lower()] = value
        elif word.lower() == "rev":
            tail["rev"] = "1"
        else:
            plain.append(word)
    return plain, tail


def _float(value, fallback):
    try:
        return float(value)
    except (TypeError, ValueError):
        return fallback


def read(row, tail):
    """Puts a line's tail on its row (advancedhole.element)."""
    row["end"] = WORDS.get(str(tail.get("end", "")).lower())
    row["ref"] = tail.get("ref") or None
    row["offset"] = _float(tail.get("off"), 1.0)
    row["reverse"] = "rev" in tail
    row["base"] = _float(tail.get("base"), None)
    row["custom"] = "dia" in tail
    row["taper"] = "taper" in tail
    return row


def write(row, number):
    """The tail of a row's line ("" when it is a plain element)."""
    out = []
    end = row.get("end") if row["type"] != "Countersink" else None
    if end in _WORD_OF:
        out.append("end=" + _WORD_OF[end])
        if end in NEED_REF and row.get("ref"):
            out.append("ref=" + row["ref"])
        if end == OFFSET:
            out.append("off=" + number(row.get("offset", 1.0)))
            if row.get("reverse"):
                out.append("rev")
    elif row.get("base") is not None and row["type"] != "Countersink" and row.get("amount") is not None:
        out.append("base=" + number(row["base"]))
    if row.get("custom") and row.get("standard"):
        out.append("dia=" + number(row["diameter"]))
    if row.get("taper") and row["type"] == "Tapered Tap":
        out.append("taper=" + number(_ah().PIPE))
    return "".join(" " + word for word in out)


def end_of(row):
    """The row's End Condition as the page shows it."""
    return row.get("end") or (THROUGH if row.get("amount") is None else BLIND)


def choices(near, far, side, index):
    """The End Condition list of an element: Up To Next Element for the last one of a side while the other
    side has elements (and does not itself go up to this one)."""
    rows, other = (near, far) if side == "near" else (far, near)
    own = rows[index].get("end") if 0 <= index < len(rows) else None
    out = [BLIND, THROUGH]
    if enabled():
        out += [NEXT, VERTEX, SURFACE, OFFSET]
        if index == len(rows) - 1 and other and not any(r.get("end") == NEXT_ELEMENT for r in other):
            out.append(NEXT_ELEMENT)
    if own and own not in out:
        out.append(own)
    return out


def dead_after(rows):
    """The index of the element that ends the side before its last element, else None: what comes after a
    Through All element cuts nothing."""
    for i, row in enumerate(rows[:-1]):
        if row["type"] != "Countersink" and end_of(row) == THROUGH:
            return i
    return None


# ---------------------------------------------------------------- the feature
def stacks(obj):
    """The near and far rows of a feature, with the end conditions of the first version (NearEnd / FarEnd)."""
    near, far = _ah().rows(obj.Elements)
    for side, rows in (("Near", near), ("Far", far)):
        kind = str(getattr(obj, side + "End", LEGACY))
        if rows and kind in _WORD_OF and not rows[-1].get("end"):
            offset = getattr(obj, side + "Offset", 1.0)
            rows[-1].update(end=kind, ref=side + "EndRef", offset=float(getattr(offset, "Value", offset)),
                            reverse=bool(getattr(obj, side + "Reverse", False)))
    return near, far


def adopt(obj):
    """The page opens: the first version's end conditions go to their elements."""
    changed = False
    for side in ("Near", "Far"):
        if str(getattr(obj, side + "End", LEGACY)) != LEGACY:
            changed = True
    if changed:
        near, far = stacks(obj)
        obj.Elements = _ah().text(near, far)
        for side in ("Near", "Far"):
            if side + "End" in obj.PropertiesList:
                setattr(obj, side + "End", LEGACY)
    return changed


def special(obj, near, far):
    """True when some depth has to be worked out position by position."""
    rows = list(near) + list(far)
    return any(r.get("end") for r in rows) or \
        (bool(getattr(obj, "BaselineDimensions", False)) and any(r.get("base") is not None for r in rows))


class StillToPick(RuntimeError):
    """The page is open and its end box is still empty: the hole waits for the click (pickwait)."""
    still_to_pick = True


def target(obj, name):
    """(feature, element) picked as an element's end, or None."""
    value = getattr(obj, name, None) if name else None
    if not value:
        return None
    source, subs = value[0]
    subs = subs if isinstance(subs, (list, tuple)) else [subs]
    return source, (subs[0] if subs else "")


def _column_exit(base, start, way, radius, axis_exit, column=None):
    """Up To Next: where the whole round of the element is out of the material. On a square exit that is
    where the axis comes out; on a sloped or stepped one it is further on. column: a function of the length that makes
    the cut's own form where it is not round (a slot); radius is then that of a circle round it."""
    import Part
    length = base.BoundBox.DiagonalLength * 2 + 1.0
    try:
        solids = (column(length) if column else Part.makeCylinder(radius, length, start, way)).common(base).Solids
        inside = [s for s in solids if s.isInside(start + way * min(axis_exit / 2.0, 0.05), 1e-6, True)]
        if not inside:
            return axis_exit
        size = radius * 4 + 1.0
        side = App.Vector(1, 0, 0) if abs(way.x) < 0.9 else App.Vector(0, 1, 0)
        x = side.cross(way).normalize()
        y = way.cross(x)
        corner = start + way * length - x * (size / 2.0) - y * (size / 2.0)
        far = Part.Face(Part.makePolygon([corner, corner + x * size, corner + x * size + y * size, corner + y * size,
                                          corner]))
        out = length - min(s.distToShape(far)[0] for s in inside)
    except Exception as _fw_err:
        _fw_log("advends.py:column", _fw_err)
        return axis_exit
    return axis_exit if out <= axis_exit + 1e-6 else out + 0.01


def _spans(base, start, way):
    """[(in, out)] distances along way where the axis runs in the material, nearest first."""
    from . import holeends
    out = []
    for edge in holeends._ray(start - way * 1e-6, way).common(base).Edges:
        ends = [(v.Point - start).dot(way) for v in (edge.Vertexes[0], edge.Vertexes[-1])]
        out.append((min(ends), max(ends)))
    return sorted(out)


def reach(obj, base, row, start, way):
    """How far from start along way the row's end condition ends it. RuntimeError when it cannot."""
    from . import holeends
    kind = row["end"]
    if kind == NEXT:
        first = [b for a, b in _spans(base, start, way) if a < 1e-3]
        if not first:
            raise RuntimeError("starts outside the material, so Up To Next finds no end")
        return _column_exit(base, start, way, row["diameter"] / 2.0, first[0])
    picked = target(obj, row.get("ref"))
    if picked is None:
        raise StillToPick("needs the %s it goes up to: pick it under End Condition"
                          % ("vertex" if kind == VERTEX else "face or plane"))
    source, sub = picked
    lost = "goes up to a %s that is no longer there: pick it again" % ("vertex" if kind == VERTEX else "face")
    if source is None or "?" in sub:
        raise RuntimeError(lost)
    if kind == VERTEX:
        try:
            shape = holeends._local_target(obj, source, sub)
            distance = (shape.Vertexes[0].Point - start).dot(way)
        except Exception:
            raise RuntimeError(lost)
        if distance <= SHORTEST:
            raise RuntimeError("goes up to a vertex that is not ahead of it")
        return distance
    try:
        face = holeends._surface(obj, source, sub)
    except Exception:
        raise RuntimeError(lost)
    hits = holeends._surface_hits(face, start, way)
    if not hits:
        raise RuntimeError("does not meet the picked face")
    distance = min(hits)
    if kind == OFFSET:
        distance += row.get("offset", 1.0) if row.get("reverse") else -row.get("offset", 1.0)
        if distance <= SHORTEST:
            raise RuntimeError("has no depth left: the offset is larger than the distance to the face")
    return distance


def _name(side, index, row):
    return "%s side element %d (%s)" % (side.title(), index + 1, row["type"])


def _side(obj, base, side, rows, start, way, through, baseline, last=None):
    """The side's stack [(kind, diameter, depth or angle)] with every depth worked out. last: the depth the
    innermost element goes to (Up To Next Element)."""
    ah = _ah()
    stack = []
    for index, row in enumerate(rows):
        kind, diameter, amount = ah.kind_of(row), row["diameter"], row["amount"]
        if kind != "countersink" and not any(k != "countersink" and a is None for k, _d, a in stack):
            wanted = None
            if row.get("end") == NEXT_ELEMENT:
                if index != len(rows) - 1:
                    raise RuntimeError("%s goes up to the next element, so nothing can follow it"
                                       % _name(side, index, row))
                wanted = last
            elif row.get("end"):
                try:
                    wanted = reach(obj, base, row, start, way)
                except RuntimeError as error:
                    raise type(error)("%s %s" % (_name(side, index, row), error))
            elif baseline and amount is not None and row.get("base") is not None:
                wanted = row["base"]
            if wanted is not None:
                before = ah._profile(stack + [(kind, diameter, 0.0)], through)[1]
                amount = wanted - before
                if amount < SHORTEST:
                    raise RuntimeError("%s has no depth left: it ends above the element before it"
                                       % _name(side, index, row))
        stack.append((kind, diameter, amount))
    return stack


def _total(rows, stack, side, through):
    if any(kind != "countersink" and amount is None for kind, _d, amount in stack):
        raise RuntimeError("Up To Next Element has no end: the %s side goes through all" % side)
    return _ah()._profile(stack, through)[1]


def resolve(obj, base, near, far, top, out, through, baseline=None):
    """(near stack, far stack, far start) of one hole position; top on the near face, out its normal."""
    if baseline is None:
        baseline = bool(getattr(obj, "BaselineDimensions", False))
    down = out * -1
    exit_point = _ah().exit_point(top, down, base, through) if far else None
    near_joins = any(r.get("end") == NEXT_ELEMENT for r in near)
    far_joins = any(r.get("end") == NEXT_ELEMENT for r in far)
    if near_joins and far_joins:
        raise RuntimeError("Only one side can go up to the next element")
    if (near_joins and not far) or (far_joins and not near):
        raise RuntimeError("Up To Next Element needs an element on the other side")
    sides = {"near": (near, top, down), "far": (far, exit_point, out)}
    order = ("far", "near") if near_joins else ("near", "far")
    made, length = {}, None
    for side in order:
        rows, start, way = sides[side]
        last = None
        if rows and any(r.get("end") == NEXT_ELEMENT for r in rows):
            other = order[0]
            length = (exit_point - top).dot(down)
            last = length - _total(sides[other][0], made[other], other, through)
        made[side] = _side(obj, base, side, rows, start, way, through, baseline, last) if rows else []
    return made["near"], made["far"], exit_point


def before(rows, index, through):
    """How deep the elements above rows[index] go, with the depths the rows have now."""
    ah = _ah()
    stack = [(ah.kind_of(r), r["diameter"], r["amount"]) for r in rows[:index]]
    return ah._profile(stack + [(ah.kind_of(rows[index]), rows[index]["diameter"], 0.0)], through)[1]


def measure_from_face(rows, through):
    """Use baseline dimensions goes on (or an element came in or went): each Blind depth from the face, the
    hole as it is."""
    for index, row in enumerate(rows):
        blind = row["type"] != "Countersink" and end_of(row) == BLIND
        row["base"] = round(before(rows, index, through) + row["amount"], 9) if blind else None


def settle(obj, base, near, far, top, out, through, baseline=None):
    """The rows' own depths as the first hole position works them out (what the lines keep)."""
    made = resolve(obj, base, near, far, top, out, through, baseline)
    for rows, stack in zip((near, far), made):
        for row, (kind, _diameter, amount) in zip(rows, stack):
            if kind != "countersink" and amount is not None:
                row["amount"] = round(amount, 9)


def want_depths(obj):
    if DEPTHS not in obj.PropertiesList:
        obj.addProperty("App::PropertyFloatList", DEPTHS, "Advanced Hole", "The depth of each element at each position")
        obj.setEditorMode(DEPTHS, 2)


def keep_depths(obj, per_position):
    """The depths of each position on the feature, for the hole callout and the page."""
    if DEPTHS not in obj.PropertiesList:
        return
    flat = [(-1.0 if amount is None else float(amount)) for stack in per_position for _k, _d, amount in stack]
    if list(getattr(obj, DEPTHS)) != flat:
        setattr(obj, DEPTHS, flat)


def kept_depths(obj, count):
    """[[depth or angle or None of each element] of each position] as the last build left them."""
    flat = list(getattr(obj, DEPTHS, []) or [])
    if not count or not flat or len(flat) % count:
        return []
    return [[None if a < 0 else a for a in flat[i:i + count]] for i in range(0, len(flat), count)]


# ---------------------------------------------------------------- the picks
def free_ref(obj, near, far):
    """The name of an EndRef property no element uses (made when there is none)."""
    used = {r.get("ref") for r in list(near) + list(far)}
    number = 1
    while True:
        name = "%s%d" % (REF, number)
        if name not in used:
            if name not in obj.PropertiesList:
                obj.addProperty(REF_TYPE, name, "Advanced Hole", "Face, plane or vertex an element goes up to")
                obj.setEditorMode(name, 2)
            elif getattr(obj, name):
                setattr(obj, name, [])
            return name
        number += 1


def drop_unused(obj, near, far):
    """The picks of elements that are gone or end another way: the hole no longer depends on them."""
    used = {r.get("ref") for r in list(near) + list(far) if r.get("end") in NEED_REF}
    for name in obj.PropertiesList:
        ours = (name.startswith(REF) and name[len(REF):].isdigit()) or name in ("NearEndRef", "FarEndRef")
        if ours and name not in used and getattr(obj, name):
            setattr(obj, name, [])


def picked(obj, kind, name, sub, point):
    """(feature, element) for a click while an element's end box is active, or None when it does not fit."""
    return pick(obj, ("Vertex" if kind == VERTEX else "Face",), name, sub, point)


def pick(obj, wanted, name, sub, point):
    """(feature, element) for a click on the screen while obj's page is open, or None when it does not fit.
    wanted: the kinds of element the box takes; a plane goes with "Face". The part on screen is obj's own result:
    a click on it is the same face of the part before obj, on the same surface and nearest to where it was clicked
    (a face the hole goes through is not the same size any more)."""
    from . import holeends
    doc = obj.Document
    path = (sub or "").split(".")
    element, holder = path[-1], doc.getObject(name)
    for part in path[:-1]:
        holder = doc.getObject(part) or holder
    if holder is None:
        return None
    if holder.TypeId in holeends.PLANES:
        return (holder, "") if "Face" in wanted else None
    if not element.startswith(tuple(wanted)):
        return None
    body = obj.getParentGeoFeatureGroup()
    base = obj.BaseFeature
    later = []
    if body is not None:
        group = list(body.Group)
        later = group[group.index(obj):] if obj in group else [obj]
    if holder == body or holder == obj or holder in later:
        if base is None:
            return None
        found = _before(base, holder.Tip if holder == body else holder, element, point, body)
        return (base, found) if found else None
    if obj in holder.OutListRecursive:
        return None
    return holder, element


def _before(base, holder, element, point, body):
    """The name in the part before the feature of the element of holder's shape that was clicked, or None."""
    import Part
    kind = element.rstrip("0123456789")
    items = {"Face": base.Shape.Faces, "Edge": base.Shape.Edges, "Vertex": base.Shape.Vertexes}[kind]
    try:
        mine = holder.Shape.getElement(element)
    except Exception:
        return None
    fits = [i for i, item in enumerate(items, 1) if _lies_on(mine, item, kind)]
    if not fits:
        return None
    if len(fits) > 1:
        at = App.Vector(*point) if point is not None else None
        if at is None:
            at = mine.Point if kind == "Vertex" else mine.CenterOfMass
        elif body is not None:
            at = body.getGlobalPlacement().inverse().multVec(at)
        spot = Part.Vertex(at)
        fits.sort(key=lambda i: items[i - 1].distToShape(spot)[0])
    return "%s%d" % (kind, fits[0])


def _lies_on(mine, item, kind, tol=1e-5):
    """mine (an element of the result) lies on the same surface, curve or point as item (one of the part before)."""
    try:
        if kind == "Vertex":
            return mine.Point.distanceToPoint(item.Point) < tol
        points = [v.Point for v in mine.Vertexes]
        if kind == "Face":
            u0, u1, v0, v1 = mine.ParameterRange
            points += [mine.valueAt(u0 + (u1 - u0) * a, v0 + (v1 - v0) * b) for a, b in ((0.3, 0.3), (0.7, 0.3), (0.5, 0.7))]
            surface = item.Surface
            return all(surface.value(*surface.parameter(p)).distanceToPoint(p) < tol for p in points)
        a, b = mine.ParameterRange
        points += [mine.valueAt(a + (b - a) * t) for t in (0.3, 0.6)]
        curve = item.Curve
        return all(curve.value(curve.parameter(p)).distanceToPoint(p) < tol for p in points)
    except Exception:
        return False
