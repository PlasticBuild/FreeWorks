# SPDX-License-Identifier: LGPL-2.1-or-later
"""Which body, edge, vertex or face a body feature was given, after the part before it was rebuilt.

Combine, Move/Copy Body, Delete/Keep Body and Split keep the bodies picked for them as text (index, volume,
centre). An earlier feature edited later changes those numbers, and the body nearest to the old centre was
taken: two bodies with the same centre could not be told apart, and when a picked body was gone its neighbour
was used without a word. The feature now also keeps the list of all bodies it saw when they were picked
(Known). After a rebuild the bodies that did not change are matched first and the others by what is left, so
a picked body is found again or known to be gone; a feature that lost one fails and says so.

Move/Copy Body kept the direction, points and mate faces it was given as numbers, so the body stayed where it
was when they moved. It keeps links to them now and reads them at every rebuild.

The Bodies boxes of Scale, Flex and Deform, and the numbers of a Split's bodies, are followed the same way.

Switches (Mod/FreeWorks, default on): BodyPicksTracked, MoveBodyFollows, MoveBodyMateSides, BodyPageRefusesFault,
CombineSaysEmpty, CombineBodiesToKeep, ToolBodies, ScaleMassCentre.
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
import zlib

import FreeCAD as App
import Part

from . import bodynames

GONE = -1       # the index a picked body's text gets once the body is known to be gone


def on(name):
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(name, True)


# ---- bodies ------------------------------------------------------------------------------
def texts(pieces):
    from . import multibody
    return [multibody.ref_text(i, s) for i, s in enumerate(pieces)]


def states(pieces):
    """What is kept of the bodies to know them again: each one's text, its box and the names of its faces."""
    return ["%s|%s|%s" % (t, ",".join("%.6g" % v for v in (b.XMin, b.YMin, b.ZMin, b.XMax, b.YMax, b.ZMax)), _names(s))
            for t, b, s in zip(texts(pieces), (s.BoundBox for s in pieces), pieces)]


NAMES = 24      # so many faces of a body are enough to know it by


def _names(piece):
    """The names FreeCAD gives the faces of a body, short: they stay when a dimension of an earlier feature changes.
    A pattern's spacing can bring one copy to where its neighbour was, and only the names tell the two apart."""
    try:
        found = {"%08x" % zlib.crc32(name.encode()) for face, name in piece.ElementReverseMap.items()
                 if face.startswith("Face")}
    except Exception as _fw_err:
        _fw_log("bodyrefs.py:names", _fw_err)
        return ""
    return ",".join(sorted(found)[:NAMES])


def short(known):
    return [t.split("|")[0] for t in known]


def _read(state):
    """(volume, centre) and the box of a kept body."""
    from . import multibody
    text, box = (state.split("|") + [""])[:2]
    return multibody._ref_parse(text)[1], [float(v) for v in box.split(",")] if box else None


def _by_names(known, now):
    """{position in known: index in now} of the bodies whose faces have the same names, where only one fits."""
    a, b = ([set((t.split("|") + ["", ""])[2].split(",")) - {""} for t in states_] for states_ in (known, now))
    alike = {(k, i): len(x & y) / float(len(x | y)) for k, x in enumerate(a) if x for i, y in enumerate(b) if x & y}
    out = {}
    for (k, i), share in alike.items():
        if share >= 0.5 and all(share > other for (m, n), other in alike.items() if (m == k) != (n == i)):
            out[k] = i
    return out


def _cost(a, b):
    """How unlike two bodies are, 0 to 2: how little their boxes share, how far apart they are, and their volumes."""
    (want, box), (have, other) = a, b
    size = max(abs(want[0]), abs(have[0]), 1e-9) ** (1.0 / 3.0)
    way = math.sqrt(sum((p - q) ** 2 for p, q in zip(want[1:], have[1:]))) / size
    volume = abs(math.log(max(have[0], 1e-9) / max(want[0], 1e-9)))
    apart = 1.0
    if box and other:
        shared = whole = mine = 1.0
        for k in range(3):
            shared *= max(0.0, min(box[k + 3], other[k + 3]) - max(box[k], other[k]))
            mine *= box[k + 3] - box[k]
            whole *= other[k + 3] - other[k]
        apart = 1.0 - shared / max(mine + whole - shared, 1e-12)
    return apart + 0.5 * min(1.0, way) + 0.5 * min(1.0, volume)


def _pairs(costs):
    """Rows to different columns (no more rows than columns) with the least cost in all."""
    rows, columns = len(costs), len(costs[0]) if costs else 0
    if columns > 10:            # many changed bodies at once: the most alike pair first
        out = {}
        for _c, i, j in sorted((c, i, j) for i, row in enumerate(costs) for j, c in enumerate(row)):
            if i not in out and j not in out.values():
                out[i] = j
        return out
    best = {0: (0.0, ())}
    for i in range(rows):
        new = {}
        for taken, (cost, way) in best.items():
            for j in range(columns):
                if not taken >> j & 1:
                    key, total = taken | 1 << j, cost + costs[i][j]
                    if key not in new or total < new[key][0] - 1e-12:
                        new[key] = (total, way + (j,))
        best = new
    return dict(enumerate(min(best.values())[1]))


def match(known, pieces):
    """{position in known: index in pieces, or None when that body is gone}, and the pieces no known body took."""
    from . import multibody
    wants = [_read(t) for t in known]
    now = states(pieces)
    haves = [_read(t) for t in now]

    def unchanged(out):     # adds the bodies that did not change, each at its own place in the list first
        free = set(range(len(pieces))) - set(out.values())
        for same_place in (True, False):
            for k, (want, _box) in enumerate(wants):
                if k in out or not want:
                    continue
                i = next((i for i in ([k] if same_place else sorted(free))
                          if i in free and multibody._same_print(want, haves[i][0])), None)
                if i is not None:
                    out[k] = i
                    free.discard(i)
        return out, free
    out, free = unchanged({})
    if free and len(out) < len(known):      # not only put in another order, or fewer: something changed
        out, free = unchanged(_by_names(known, now))
    left, rest = [k for k, w in enumerate(wants) if w[0] and k not in out], sorted(free)
    if left and rest:
        cost = [[_cost(wants[k], haves[i]) for i in rest] for k in left]
        if len(left) <= len(rest):
            found = _pairs(cost)
        else:
            found = {k: i for i, k in _pairs([list(row) for row in zip(*cost)]).items()}
        for k, i in found.items():
            out[left[k]] = rest[i]
            free.discard(rest[i])
    for k in range(len(known)):
        out.setdefault(k, None)
    return out, sorted(free)


def indices(obj, picked, pieces):
    """The index in pieces of each picked body's text; None for one that is gone."""
    from . import multibody
    known = list(getattr(obj, "Known", None) or [])
    if not known or not on("BodyPicksTracked"):
        return [multibody.resolve(t, pieces) for t in picked]
    table, free = match(known, pieces)
    known = short(known)
    out = []
    for text in picked:
        index, want = multibody._ref_parse(text)
        if index == GONE:                   # back again when the edit that took it away is undone
            out.append(next((i for i in free if want and multibody._same_print(want, multibody._print(pieces[i]))), None))
        elif text in known:
            out.append(table[known.index(text)])
        else:
            k = next((k for k, t in enumerate(known) if want and multibody._same_print(want, multibody._ref_parse(t)[1])), None)
            out.append(multibody.resolve(text, pieces) if k is None else table[k])
    return out


def _picks(obj):
    main = getattr(obj, "MainBody", "") if "MainBody" in obj.PropertiesList else ""
    return list(obj.Bodies) + ([main] if main else [])


def learn(obj, pieces):
    """Keeps the list of bodies, once, while every picked body is still exactly as it was picked."""
    from . import multibody
    if getattr(obj, "Known", None) or not on("BodyPicksTracked") or "Known" not in obj.PropertiesList:
        return
    picked = _picks(obj)
    if not picked:
        return
    now = states(pieces)
    prints = [_read(t)[0] for t in now]
    if all(want and any(multibody._same_print(want, p) for p in prints)
           for want in (multibody._ref_parse(t)[1] for t in picked)):
        obj.Known = now


def keep_up(obj, pieces):
    """After a rebuild that found every picked body: the next one starts from the bodies as they are now."""
    if on("BodyPicksTracked") and list(getattr(obj, "Known", None) or []) and None not in indices(obj, _picks(obj), pieces):
        refresh(obj, pieces)


def refresh(obj, pieces):
    """The page opens: the picked bodies' texts are those of the bodies as they are now."""
    if not on("BodyPicksTracked") or "Known" not in obj.PropertiesList:
        return
    now = texts(pieces)
    if short(obj.Known) == now:
        return

    def fresh(text, i):
        return now[i] if i is not None else "%d:%s" % (GONE, text.split(":", 1)[1])
    bodies = [fresh(t, i) for t, i in zip(obj.Bodies, indices(obj, list(obj.Bodies), pieces))]
    main = getattr(obj, "MainBody", "") if "MainBody" in obj.PropertiesList else ""
    if main:
        main = fresh(main, indices(obj, [main], pieces)[0])
    if list(obj.Bodies) != bodies:
        obj.Bodies = bodies
    if main and obj.MainBody != main:
        obj.MainBody = main
    obj.Known = states(pieces)


def repick(obj, pieces):
    """The picks changed on the page: they are bodies of the part as it is now."""
    if on("BodyPicksTracked") and "Known" in obj.PropertiesList and short(obj.Known) != texts(pieces):
        obj.Known = states(pieces)


# ---- bodies named by a pick (Scale, Flex, Deform, Split's Bodies to split) ----------------
def several(obj):
    """The part has more than one body before this feature, so there is something to choose."""
    if not on("ToolBodies") or "Bodies" not in obj.PropertiesList:
        return False
    try:
        return bool(obj.Bodies) or obj.BaseFeature is not None and obj.BaseFeature.Shape.countElement("Solid") > 1
    except Exception as _fw_err:
        _fw_log("bodyrefs.py:several", _fw_err)
        return False


def held(obj, field, solids, keep=True):
    """Indexes of the bodies whose face, edge or vertex is picked in this field; [] with nothing picked. A face's
    number can go to another body when the part before is rebuilt, so the body found first is followed instead."""
    picks = flat(getattr(obj, field, None))
    if not picks:
        return []
    sign = ";".join("%s.%s" % (source.Name if source else "", sub) for source, sub in picks)
    memo = field + "Known"
    if memo not in obj.PropertiesList and keep:
        obj.addProperty("App::PropertyStringList", memo, "Bodies", "The bodies the picks are on")
        obj.setEditorMode(memo, 2)
    was = list(getattr(obj, memo, None) or [])
    if len(was) > 2 and (was[0] == sign or "?" in sign) and on("BodyPicksTracked"):
        table = match(was[2:], solids)[0]
        out = [table[int(k)] for k in was[1].split(",")]
        if None in out:
            raise RuntimeError("A body picked for this feature is gone. Edit the feature and pick the bodies again.")
    else:
        from . import simplefeature as sf
        from .loftsweep import body_holds
        shapes = [shape for _source, shape in sf.elements(obj, field)]
        out = [i for i, s in enumerate(solids) if any(body_holds(s, p) for p in shapes)]
        if not out:
            raise RuntimeError("The picked faces are not on a body of this part. Pick the bodies again.")
    now = [sign, ",".join(map(str, sorted(out)))]
    if keep and (now != was[:2] or short(was[2:]) != texts(solids)):
        setattr(obj, memo, now + states(solids))
    return sorted(out)


def part_of(obj, base, keep=True):
    """(the bodies picked in Bodies as one shape, what puts the changed ones back among the others), or
    (base, None) when the feature works on the whole part."""
    if not on("ToolBodies") or "Bodies" not in obj.PropertiesList or not obj.Bodies:
        return base, None
    solids = base.Solids
    picked = held(obj, "Bodies", solids, keep)
    if not picked or len(picked) == len(solids):
        return base, None

    def back_in(result):
        new, out = result.Solids, list(solids)
        if len(new) != len(picked):
            return bodynames.compound([s for i, s in enumerate(solids) if i not in picked] + new)
        for i, s in zip(picked, new):
            out[i] = s
        return bodynames.compound(out)
    return (solids[picked[0]] if len(picked) == 1 else bodynames.compound([solids[i] for i in picked])), back_in


# ---- the numbers of a Split's bodies ------------------------------------------------------
def holds_numbers(obj):
    """Some of the Split's bodies are chosen by number: to keep, or to save to a file."""
    return ((obj.Keep or "").strip().lower() not in ("", "all")
            or (getattr(obj, "Files", "") or "{}").strip() not in ("", "{}"))


def numbered(obj, pieces):
    """The bodies in the order their numbers were given in, new ones last."""
    known = list(getattr(obj, "KnownPieces", None) or [])
    if not known or not on("BodyPicksTracked") or not holds_numbers(obj) or short(known) == texts(pieces):
        return pieces
    table, free = match(known, pieces)
    return [pieces[i] for i in [table[k] for k in range(len(known)) if table[k] is not None] + free]


def moves(known, pieces):
    """({number before: number now, or None}, {number of a new body: number before of the body nearest to it})."""
    table, free = match(known, pieces)
    wants, haves = [_read(t) for t in known], [_read(t) for t in states(pieces)]
    return table, {i: min(range(len(wants)), key=lambda k: _cost(wants[k], haves[i])) for i in free}


def nearest(known, piece):
    """The number before of the body nearest to a new one."""
    have = _read(states([piece])[0])
    return min(range(len(known)), key=lambda k: _cost(_read(known[k]), have))


# ---- picked geometry (Move/Copy Body) ----------------------------------------------------
LINES = ("App::Line", "PartDesign::Line")
PLANES = ("App::Plane", "PartDesign::Plane")
POINTS = ("App::Point", "PartDesign::Point")


def _derived(obj, kinds):
    return any(obj.isDerivedFrom(k) for k in kinds)


def _outer(obj, source):
    """What brings source's own coordinates (its Shape, its Placement) to those of obj's body."""
    try:
        body = obj.getParentGeoFeatureGroup()
        if body is None or source.getParentGeoFeatureGroup() == body:
            return None
        place = body.getGlobalPlacement().inverse() * source.getGlobalPlacement() * source.Placement.inverse()
        return None if place.isIdentity(1e-12) else place
    except Exception as _fw_err:
        _fw_log("bodyrefs.py:outer", _fw_err)
        return None


def flat(value):
    """[(object, sub)] of a link list, in the order it was given."""
    out = []
    for one in value or []:
        if isinstance(one, str):            # a structural member's (webodies)
            out.append((one, ""))
            continue
        source, subs = one
        for sub in (subs if isinstance(subs, (list, tuple)) else [subs]):
            out.append((source, sub))
    return out


def element(obj, source, sub):
    """The picked edge, vertex or face as it is now, in the coordinates of obj's body."""
    if source is None:
        raise RuntimeError("An edge, vertex or face picked for this feature is gone. Edit the feature and pick it again.")
    if isinstance(source, str):
        from . import webodies
        return webodies.element(obj, source)
    shape = source.Shape
    if sub:
        try:
            shape = shape.getElement(sub)
        except Exception:
            raise RuntimeError("%s of %s, picked for this feature, is gone. Edit the feature and pick it again."
                               % (sub.split(".")[-1].lstrip("?"), source.Label))
    place = _outer(obj, source)
    if place is not None:
        shape = shape.copy()
        shape.transformShape(place.toMatrix())
    return shape


def datum(source):
    """A reference line, plane or point: it is picked whole, whatever its drawn shape was hit at."""
    if isinstance(source, str):
        return False
    return source is not None and _derived(source, LINES + PLANES + POINTS)


def is_plane(source):
    """An origin plane or a reference plane."""
    return source is not None and not isinstance(source, str) and _derived(source, PLANES)


def geometry(obj, source, sub):
    """The picked item as mate geometry (multibody.entity); a reference line, plane or point too."""
    from . import multibody
    if datum(source):
        place = _outer(obj, source)
        place = source.Placement if place is None else place * source.Placement
        if _derived(source, POINTS):
            return ("point", place.Base)
        way = App.Vector(1, 0, 0) if source.isDerivedFrom("App::Line") else App.Vector(0, 0, 1)
        way = place.Rotation.multVec(way)
        return ("axis", place.Base, way, 0.0) if _derived(source, LINES) else ("plane", place.Base, way)
    return multibody.entity(element(obj, source, sub))


def direction(obj, source, sub, was):
    """The way an edge or a reference line runs now, kept on the side it had when it was picked."""
    if datum(source):
        way = geometry(obj, source, sub)[2]
    else:
        edge = element(obj, source, sub)
        way = edge.Vertexes[-1].Point - edge.Vertexes[0].Point
    if way.Length < 1e-9:
        raise RuntimeError("The edge picked for this feature has no direction any more. Edit the feature and pick another.")
    way = App.Vector(way)
    way.normalize()
    return way * -1 if way.dot(was) < 0 else way


def _point(obj, pick):
    return geometry(obj, *pick)[1]


def _differ(a, b):
    return (App.Vector(a) - App.Vector(b)).Length > 1e-9


def links(obj, prop):
    return flat(getattr(obj, prop, None)) if on("MoveBodyFollows") else []


def mate_links(obj):
    """[(moving pick or None, fixed pick or None)] of each mate. MateData keeps the name of each picked object, so
    the others keep their place when one of the objects is deleted; that one goes by the last numbers."""
    left, out = links(obj, "MateLinks"), []
    names = [(line.split("|") + ["", "", ""])[1:3] for line in (getattr(obj, "MateData", None) or [])]
    whole = sum(1 for pair in names for name in pair if name) == len(left)
    for pair in names:
        got = []
        for name in pair:
            hit = bool(name and left) and (whole or left[0][0].Name == name)
            got.append(left.pop(0) if hit else None)
        out.append(tuple(got))
    return out


def follow(obj):
    """Move/Copy Body: the stored direction, points and mates are those of the picked items as they are now."""
    from . import multibody
    if not on("MoveBodyFollows"):
        return
    if getattr(obj, "UseConstraints", False) and obj.Mates:
        lines = list(obj.Mates)
        for i, pair in enumerate(mate_links(obj)[:len(lines)]):
            if pair == (None, None):
                continue
            kind, a, b, value = lines[i].split("|")[:4]
            ends = [geometry(obj, *pick) if pick else multibody._dec(was) for pick, was in zip(pair, (a, b))]
            lines[i] = multibody.mate_text(kind, ends[0], ends[1], float(value))
        if lines != list(obj.Mates):
            obj.Mates = lines
        return
    picks = links(obj, "TranslateLinks")
    if obj.TranslateMode == "Along edge" and len(picks) == 1:
        now = direction(obj, picks[0][0], picks[0][1], App.Vector(obj.TranslateDir))
        old = App.Vector(obj.TranslateDir)
        if old.Length < 1e-12 or _differ(now, old * (1.0 / old.Length)):
            obj.TranslateDir = now
    elif obj.TranslateMode == "Vertex to vertex" and len(picks) == 2:
        for prop, pick in zip(("TranslateFrom", "TranslateTo"), picks):
            now = _point(obj, pick)
            if _differ(now, getattr(obj, prop)):
                setattr(obj, prop, now)
    picks = links(obj, "RotateLinks")
    if len(picks) == 1:
        if obj.RotateMode == "About edge":
            was = App.Vector(obj.RotateAxis)
            centre, way = geometry(obj, *picks[0])[1:3]
            way = way * -1 if way.dot(was) < 0 else way
            if _differ(way, was):
                obj.RotateAxis = way
        else:
            centre = _point(obj, picks[0])
        if _differ(centre, obj.RotateCenter):
            obj.RotateCenter = centre


def inside(obj, source):
    """Whether a pick on source can be followed: it belongs to the same body (or its origin) and comes before obj."""
    try:
        body = obj.getParentGeoFeatureGroup()
        return (body is not None and source is not obj and source.getParentGeoFeatureGroup() == body
                and obj not in source.OutListRecursive)
    except Exception as _fw_err:
        _fw_log("bodyrefs.py:inside", _fw_err)
        return False


def sources(count, picked, copy, copies):
    """Which body each solid of a Move/Copy's result comes from, in the order execute() makes them."""
    out = []
    for i in range(count):
        out += [i] * (1 + max(1, copies)) if copy and i in picked else [i]
    return out


def under(obj, sub, pieces, picked):
    """The pick on a Move/Copy's own preview as an element of the part before it: the same face, edge or vertex
    of the same body, where it was before the move. (index of the body, sub) or (None, None)."""
    try:
        shape = obj.Shape
        want = shape.getElement(sub.split(".")[-1])
        kind = want.ShapeType
        lists = {"Face": "Faces", "Edge": "Edges", "Vertex": "Vertexes"}
        made = shape.Solids
        come = sources(len(pieces), picked, bool(obj.Copy), int(obj.Copies))
        if len(come) != len(made):
            return None, None
        for r, solid in enumerate(made):
            k = next((k for k, e in enumerate(getattr(solid, lists[kind])) if e.isSame(want)), None)
            if k is None:
                continue
            body = pieces[come[r]]
            own = getattr(body, lists[kind])[k]
            base = obj.BaseFeature.Shape
            n = next(n for n, e in enumerate(getattr(base, lists[kind]), 1) if e.isSame(own))
            return come[r], "%s%d" % (kind, n)
    except Exception as _fw_err:
        _fw_log("bodyrefs.py:under", _fw_err)
    return None, None
