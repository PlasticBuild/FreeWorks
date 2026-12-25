# SPDX-License-Identifier: LGPL-2.1-or-later
"""Centerlines, bolt circles and the lines between center marks go with their holes and edges.

A center mark follows its hole (drawannot). The lines that were drawn for the same holes stayed where they were: the circle
through the holes of a pattern, its radial lines and the mark in its middle, the line between two marks, and centerlines.

What is drawn between marks goes where the marks go: before the marks follow their holes it is noted which marks it runs
through. A centerline is kept with what it was drawn for: the round edges at the ends of its hole or shaft, or the two edges
it lies between, by the names FreeCAD has for them (drawnames). When the part changes, it runs between the same ones again,
with as much of it past their ends as before. When its hole is gone it takes the colour of a lost dimension and stays.

A centerline that was lengthened or moved by hand is taken as it is then. One on lines without a name (a cylinder from the Part
workbench, an imported part) stays where it is on the part, as before (drawstay)."""
import json
import math

import FreeCAD as App

from . import cosmeticsafe, savenote

PROP = "SWCenterlineSources"
LOST = "SWLostLines"
NEAR = 2e-3                     # mm of the part
EXACT = 0.02                    # as near do the ends of a centerline between two edges come to the length it is drawn with
MOST = 2000                     # round edges to name for one view
_ROWS = {}                      # (document, view's ID) -> {"look": what the view shows, "rows": {tag: row}}
_FACES = {}                     # the round faces of the view that is looked at just now
_PICKED = set()                 # tags of the centerlines that were drawn between two picked edges


def _log(where, error):
    from .drawmaint import _fw_log
    _fw_log("drawlinefollow.py:" + where, error)


# --------------------------------------------------------------------------- the lines
def _edge(view, tag):
    try:
        return view.getCosmeticEdge(tag)
    except ValueError:                  # taken off, or put away with its body
        return None


def _is_circle(line):
    try:
        return line.Radius > 0 and line.Center is not None
    except Exception:
        return False


def _shown_ends(view, line):
    return [cosmeticsafe.shown(view, p) for p in (line.Start, line.End)]


def _put(view, ends, circles):
    """The lines {tag: (from, to)} and circles {tag: (centre, radius)}, as they show, put there. In no Undo step."""
    touched, to = "Touched" in view.State, {}
    for tag, new in ends.items():
        line = _edge(view, tag)
        to[tag] = list(zip((App.Vector(line.Start), App.Vector(line.End)), [cosmeticsafe.flat(view, p) for p in new]))
    for tag, (centre, radius) in circles.items():
        line = _edge(view, tag)
        cosmeticsafe.resize(view, line, radius)
        to[tag] = [(App.Vector(line.Center), cosmeticsafe.flat(view, centre))]
    cosmeticsafe.move(view, lambda tag, p: next((new for was, new in to[tag] if (was - p).Length < 1e-6), p) if tag in to else None)
    view.requestPaint()
    for dim in cosmeticsafe.dimensions_on(view, set(to)):
        dim.recompute()
    if not touched:
        view.purgeTouched()


# --------------------------------------------------------------------------- lost
def _show_lost(view, lost, found):
    """The lines with the tags lost in the colour of a lost dimension, those of found in their own again."""
    from . import drawcosmeticfmt, drawmaint
    known = dict(row.split("|") for row in getattr(view, LOST, None) or [])
    todo = {t for t in lost if t not in known} | {t for t in found if t in known}
    if not todo:
        return
    with cosmeticsafe.editing(view):
        for tag in todo:
            style, weight, own = drawcosmeticfmt.get_format(view, tag)
            if tag in known:
                own = tuple(float(c) for c in known.pop(tag).split(","))
            else:
                known[tag] = "%g,%g,%g" % own
                own = drawmaint.dangling_color()
            drawcosmeticfmt.set_format(view, tag, (style, weight, own))
    view.requestPaint()
    if LOST not in view.PropertiesList:
        view.addProperty("App::PropertyStringList", LOST, "FreeCAD", "lines whose hole or edge is gone, and their colour")
        view.setPropertyStatus(LOST, ["Hidden"])
    savenote.note(view, LOST, sorted("|".join(row) for row in known.items()))


# --------------------------------------------------------------------------- between center marks
def _between_marks(view):
    """The tags of the lines and circles that were drawn with the center marks and are none themselves."""
    marks = {t for row in getattr(view, "SWCenterMarkAnchors", None) or () for t in row.split("|")[0].split(",")}
    return [t for t in getattr(view, "SWCenterMarks", None) or () if t and t not in marks]


def _middles(view):
    from . import drawannot
    return [drawannot._middle_of_mark(view, row.split("|")[0].split(",")[0]) for row in getattr(view, "SWCenterMarkAnchors", None) or ()]


def _near(p, q):
    return p is not None and q is not None and math.dist((p.x, p.y), (q.x, q.y)) < NEAR


def _follow_marks(view, was):
    """The marks were at was, now they are on their holes."""
    from . import drawannot
    lines = {t: _edge(view, t) for t in _between_marks(view)}
    rows, now = list(getattr(view, "SWCenterMarkAnchors", None) or ()), _middles(view)
    if not any(lines.values()) or len(was) != len(now):
        return
    gone = drawannot._lost_marks(view)
    marks = [(a, b, row.split("|")[1] in gone, float(row.split("|")[2])) for a, b, row in zip(was, now, rows) if a and b]
    ends, circles, lost, found, centres = {}, {}, set(), set(), []
    for tag, line in lines.items():
        if line is None or not _is_circle(line):
            continue
        centre, radius = cosmeticsafe.shown(view, line.Center), line.Radius
        on = [m for m in marks if m[3] > 0 and abs(math.dist((m[0].x, m[0].y), (centre.x, centre.y)) - radius) < NEAR]
        if len(on) < 3:
            continue
        new = drawannot._circle_through([b for _a, b, away, _r in on if not away]) if sum(not m[2] for m in on) > 2 else None
        (lost if new is None else found).add(tag)
        if new is not None:
            centres.append((centre, new[0]))
            if not _near(centre, new[0]) or abs(radius - new[1]) > 1e-4:
                circles[tag] = new
    places = [(a, b, away) for a, b, away, r in marks if r > 0] + [(a, b, False) for a, b in centres] + \
             [(a, b, away) for a, b, away, r in marks if not r > 0 and not any(_near(a, c) for c, _new in centres)]
    for tag, line in lines.items():
        if line is None or _is_circle(line):
            continue
        at = [next((p for p in places if _near(p[0], q)), None) for q in _shown_ends(view, line)]
        if None in at:
            continue
        (lost if at[0][2] or at[1][2] else found).add(tag)
        if not all(_near(p[0], p[1]) for p in at) and not _near(at[0][1], at[1][1]):
            ends[tag] = at[0][1], at[1][1]
    if ends or circles:
        _put(view, ends, circles)
    for i, row in enumerate(rows):              # the mark in the middle of the circle
        new = next((new for c, new in centres if _near(was[i], c)), None)
        if new is not None and not float(row.split("|")[2]) > 0 and not _near(now[i], new):
            _mark_to(view, i, new)
    _show_lost(view, lost, found)


def _mark_to(view, i, g):
    """The center mark in row i without a circle of its own drawn at g."""
    from . import drawannot
    rows = drawannot.mark_rows(view)
    tags, p, radius, size, ext, gap, angle, font = rows[i].split("|")
    at = App.Vector(*[float(v) for v in p.split(",")])
    at += drawannot._anchor(view, g) - drawannot._anchor(view, drawannot._project_own(view, at))
    lines = drawannot._mark_lines(view, cosmeticsafe.flat(view, g), float(radius), float(size), bool(int(ext)), float(gap), float(angle))
    tags = [t for t in tags.split(",") if t]
    if len(tags) != len(lines) or None in [_edge(view, t) for t in tags]:
        return
    _put(view, {t: [cosmeticsafe.shown(view, q) for q in ends] for t, ends in zip(tags, lines)}, {})
    rows[i] = "|".join([",".join(tags), "%.9g,%.9g,%.9g" % (at.x, at.y, at.z), radius, size, ext, gap, angle, font])
    drawannot._set_mark_rows(view, rows)


# --------------------------------------------------------------------------- centerlines
def picked(tag):
    """The centerline with this tag was just drawn between two picked edges."""
    _PICKED.add(str(tag))


def _centerlines(view):
    return [t for t in getattr(view, "SWCenterlines", None) or () if t]


def _look(view):
    from . import drawnames
    look = drawnames._look_of(view)
    return look and (look[0][:3] + look[0][4:], look[1], look[2])       # (its Scale changes nothing on the part)


def _known(view):
    key = view.Document.Name, view.ID
    if key not in _ROWS:
        rows = {}
        try:
            rows = json.loads(getattr(view, PROP, "") or "{}")
        except ValueError as error:
            _log("known", error)
        _ROWS[key] = {"look": None, "rows": rows}
    return _ROWS[key]


def _rims(view):
    """{key: [(middle, a point further along the axis, how near the viewer)]} of the round edges that the view sees from the side,
    in the terms of drawmaint's prints. None when there are too many."""
    from . import drawnames
    places, out = drawnames._places(view)[0], {}
    if sum(o.Shape.countElement("Edge") for o, _to, _path in places) > MOST:
        return None
    flat, look = drawnames._flat(view), App.Vector(view.Direction)
    for obj, to, path in places:
        zero = to.multVec(App.Vector())
        for name, kind, points, axis, _radius in drawnames._edges(obj.Shape):
            if kind != "Circle" or abs((to.multVec(axis) - zero).normalize().dot(look)) > 1e-6:
                continue
            own = drawnames.key(obj, name)
            if own:
                p = to.multVec(points[0])
                out.setdefault(path + own, []).append((flat(p), flat(to.multVec(points[0] + axis)), p.dot(look)))
    return out


def _of_line(view, tag, origin):
    """[from, to] of the centerline with this tag, in the terms of the prints."""
    line = _edge(view, tag)
    return None if line is None or _is_circle(line) else [(p.x + origin[0], p.y + origin[1]) for p in _shown_ends(view, line)]


def _along(a, b):
    """(unit vector from a to b, f(p) -> (how far along from a, how far beside))."""
    n = math.dist(a, b)
    u = (b[0] - a[0]) / n, (b[1] - a[1]) / n
    return u, lambda p: ((p[0] - a[0]) * u[0] + (p[1] - a[1]) * u[1], (p[1] - a[1]) * u[0] - (p[0] - a[0]) * u[1])


def _from_rims(rims, ends, over):
    """The row of a centerline along the axis of a hole or a shaft: the names of the round edges at both ends of it, and how much
    further the line goes. None when it is on no axis."""
    (_u, at), length = _along(*ends), math.dist(*ends)
    axes, more = {}, set()
    for key, places in rims.items():
        for middle, further, deep in places:
            (t, off), (_t, off2) = at(middle), at(further)
            if abs(off) < NEAR and abs(off2 - off) < 1e-5:
                if -NEAR < t < length + NEAR:
                    axes.setdefault(round(deep, 3), []).append((t, key))
                else:
                    more.add(round(deep, 3))        # other holes on this axis that the line doesn't go over
    best = None
    for deep, on in axes.items():
        low, high = min(on)[0], max(on)[0]
        past = low, length - high
        fits = round(sum(abs(p - over) for p in past), 2), -deep
        if best is None or fits < best[0]:
            best = fits, {"kind": "axis", "past": past, "at": sorted({k for t, k in on if min(t - low, high - t) < NEAR}),
                          "long": high - low, "part": deep in more}
    return best and best[1]


def _from_edges(view, ends, over):
    """The row of a centerline between two parallel edges with names, that is as long as they are."""
    from . import drawmaint, drawnames
    (_u, at), length = _along(*ends), math.dist(*ends)
    beside = []
    for pr in drawmaint.prints_now(view) or ():
        if drawmaint._kind(pr) == "Line":
            (t0, off0), (t1, off1) = (at(p) for p in drawmaint._ends(pr))
            if abs(off0 - off1) < NEAR and abs(off0) > NEAR:
                beside.append((off0, sorted((t0, t1)), pr))
    pairs = []
    for i, (off, span, pr) in enumerate(beside):
        for off2, span2, pr2 in beside[i + 1:]:
            low, high = min(span[0], span2[0]), max(span[1], span2[1])
            if abs(off + off2) < NEAR and max(abs(low - over), abs(length - high - over)) < EXACT:
                pairs.append((abs(off), pr, pr2, (low, length - high)))
    for _off, pr, pr2, past in sorted(pairs):
        names = [drawnames.keys_at(view, p) for p in (pr, pr2)]
        if all(names) and names[0] != names[1]:
            return {"kind": "edges", "past": past, "at": names}
    return None


def _over(view, tag):
    """How far past the ends the centerline is drawn, in mm of the part."""
    from . import drawannot, drawmarkscale
    k, over = drawmarkscale.line_rows(view).get(tag, (drawmarkscale._scale(view), drawannot.CENTERLINE_OVER[0]))
    return over / k


def _learn(view, tag, ends, rims):
    """What the centerline was drawn for, {} when that has no names."""
    over = _over(view, tag)
    ways = [lambda: rims and _from_rims(rims, ends, over), lambda: _from_edges(view, ends, over)]
    for way in ways[::-1] if tag in _PICKED else ways:
        row = way()
        if row:
            row["past"] = [p - over for p in row["past"]]       # (the rest changes with the scale of the view)
            if row["kind"] == "axis":
                axes = _axes(row, rims, ends)
                if axes and axes[0] and axes[3] is not None:
                    row["of"] = [axes[3], len(axes[0])]
            return row
    return {}


def _axes(row, rims, was):
    """The axes that the row's names are on now: [[(how far along, how far beside, how near), ...]] from one side to the other, the
    way the line goes, f(p) as in _along, and which of them the line was drawn for (None: it can't be told). None without any.
    (Several copies in a pattern can have one name, and so can both ends of a hole.)"""
    found = [place for key in row["at"] for place in rims.get(key, ())]
    if not found:
        return None
    old = _along(*was)[0]
    ways = []
    for start, further, _deep in found:
        if math.dist(start, further) < 0.5:
            return [], None, None, None         # the view sees it from its end now
        u = _along(start, further)[0]
        ways.append(u if u[0] * old[0] + u[1] * old[1] >= 0 else (-u[0], -u[1]))
    if row.get("round") or any(abs(ways[0][0] * u[1] - ways[0][1] * u[0]) > 1e-4 for u in ways):
        # holes that go round a shaft: only the one that is still in the line's place is told from the others
        row["round"] = True
        found = [place for place, u in zip(found, ways)
                 if all(abs((p[0] - place[0][0]) * u[1] - (p[1] - place[0][1]) * u[0]) < NEAR for p in was)]
        ways = [old]
        if not found:
            return [None, None], old, None, None
    u, (x, y) = ways[0], found[0][0]
    at = _along((x, y), (x + u[0], y + u[1]))[1]
    axes = []
    for t, off, deep in sorted(((*at(p), deep) for p, _further, deep in found), key=lambda a: a[1:]):
        mine = next((a for a in axes if abs(a[0][1] - off) < NEAR and abs(a[0][2] - deep) < NEAR), None)
        if mine is None:
            axes.append([(t, off, deep)])
        else:
            mine.append((t, off, deep))
    here = [i for i, a in enumerate(axes) if all(abs(at(p)[1] - a[0][1]) < NEAR for p in was)]
    mine, count = row.get("of") or (None, None)
    if count == len(axes) or len(axes) == 1 and count is None:
        which = mine or 0                       # all of them went along
    else:
        which = here[-1] if here else None      # some came or went
    return axes, u, (lambda t, off: (x + u[0] * t - u[1] * off, y + u[1] * t + u[0] * off)), which


def _round_there(rims, was):
    """Something round is still on the axis that the line shows, whatever its name is."""
    at = _along(*was)[1]
    return any(abs(at(p)[1]) < NEAR and abs(at(further)[1]) < NEAR for places in rims.values() for p, further, _deep in places)


def _of_rims(view, row, rims, was):
    """([from, to] of what the row's line was drawn for, the way the line goes) now, "gone" when that is gone, None when it can't
    be told."""
    from . import drawnames
    now = _axes(row, rims, was)
    if now is None:
        return "gone" if drawnames.gone(view, row["at"]) or not _round_there(rims, was) else None
    axes, u, place, which = now
    if not axes:
        return None
    if which is None:
        return "gone"
    row["of"] = [which, len(axes)]
    along, off = [t for t, _off, _deep in axes[which]], axes[which][0][1]
    ends = [min(along), max(along)]
    if ends[1] - ends[0] > NEAR:
        if not row.get("part"):
            ends = _further(view, rims, place, axes[which][0], ends)
        row["long"] = ends[1] - ends[0]
        on = [t for t, _key in _on_axis(rims, place, axes[which][0])]
        row["part"] = min(on) < ends[0] - NEAR or max(on) > ends[1] + NEAR      # another hole was made on this axis, or is gone
    else:                                   # one end is another edge now: a blind hole goes through, a step was cut there
        ends = _new_end(view, row, rims, was, place, axes[which][0])
    return [place(t, off) for t in ends], u


def _on_axis(rims, place, there):
    """[(how far along, key)] of all the round edges on the axis of the edge there."""
    off, deep = there[1:]
    at = _along(place(0.0, off), place(1.0, off))[1]
    return [(at(p)[0], key) for key, places in rims.items() for p, further, d in places
            if abs(at(p)[1]) < NEAR and abs(at(further)[1]) < NEAR and abs(d - deep) < NEAR]


def _round_faces(view):
    """[(middle, how near the viewer), ...] of the round edges of every round face, for one look at the view's lines."""
    if "faces" not in _FACES:
        from . import drawnames
        flat, look = drawnames._flat(view), App.Vector(view.Direction)
        _FACES["faces"] = faces = []
        for obj, to, _path in drawnames._places(view)[0]:
            for face in obj.Shape.Faces:
                if type(face.Surface).__name__ in ("Cylinder", "Cone", "Toroid"):
                    mids = [to.multVec(e.Curve.Location) for e in face.Edges if type(e.Curve).__name__ == "Circle"]
                    if len(mids) > 1:
                        faces.append([(flat(p), p.dot(look)) for p in mids])
    return _FACES["faces"]


def _further(view, rims, place, there, ends):
    """The ends with the round faces that go on from there: the edge of a hole that has a chamfer now is the inner one of the two."""
    on = [t for t, _key in _on_axis(rims, place, there)]
    if min(on) > ends[0] - NEAR and max(on) < ends[1] + NEAR:
        return ends
    off, deep = there[1:]
    at = _along(place(0.0, off), place(1.0, off))[1]
    spans = []
    for mids in _round_faces(view):
        along = [at(p) for p, _d in mids]
        if all(abs(a[1]) < NEAR and abs(d - deep) < NEAR for a, (_p, d) in zip(along, mids)):
            spans.append((min(along)[0], max(along)[0]))
    low, high = ends
    for _i in spans:
        for a, b in spans:
            if a < high + NEAR and b > low - NEAR:
                low, high = min(a, low), max(b, high)
    return [low, high]


def _new_end(view, row, rims, was, place, there):
    """Both ends of a hole of which only the edge there still has its name: over all the round edges on its axis, as when the line
    was drawn. The row gets the names that are there now."""
    t0, off, _deep = there
    if row.get("part"):                     # other holes on this axis: over this one only, or as long as it was
        ends = _further(view, rims, place, there, [t0, t0])
        if ends[1] - ends[0] > NEAR:
            return ends
        at = _along(place(0.0, off), place(1.0, off))[1]
        old, length = [at(p)[0] for p in was], row.get("long", 0.0)
        return [t0 - length, t0] if max(old) - t0 < t0 - min(old) else [t0, t0 + length]
    on = _on_axis(rims, place, there)
    ends = [min(on)[0], max(on)[0]]
    row["at"] = sorted({key for t, key in on if min(t - ends[0], ends[1] - t) < NEAR})
    row.pop("of", None)
    axes = _axes(row, rims, [place(t, off) for t in ends])
    if axes and axes[0] and axes[3] is not None:
        row["of"] = [axes[3], len(axes[0])]
    return ends


def _of_edges(view, row, was):
    """The same for the two edges of a row."""
    from . import drawmaint, drawnames
    found = [drawnames.where(view, keys, "Line") for keys in row["at"]]
    if drawnames.GONE in found:
        return "gone"
    if None in found:
        return None
    p, q = (drawmaint._ends(pr) for pr in found)
    u, at = _along(*p)
    v = _along(*q)[0]
    if abs(u[0] * v[1] - u[1] * v[0]) > 1e-3:
        return None                             # no longer parallel
    beside = (at(q[0])[1] + at(q[1])[1]) / 4
    along = [at(x)[0] for x in (*p, *q)]
    ends = [(p[0][0] + u[0] * t - u[1] * beside, p[0][1] + u[1] * t + u[0] * beside) for t in (min(along), max(along))]
    old = _along(*was)[0]
    if u[0] * old[0] + u[1] * old[1] < 0:
        ends, u = ends[::-1], (-u[0], -u[1])
    return ends, u


def _follow_part(view):
    """Where the centerlines of view belong now: ({tag: (from, to)}, tags of the lost ones, tags of the others)."""
    from . import drawmaint, drawnames
    tags = [t for t in _centerlines(view) if _edge(view, t) is not None]
    if not tags or drawnames._now(view) is None:
        return {}, (), ()
    known, look = _known(view), _look(view)
    rows, same = known["rows"], known["look"] == look
    origin = drawmaint._origin(view)
    lines = {t: _of_line(view, t, origin) for t in tags}
    if same and all(t in rows and rows[t].get("line") == _rounded(lines[t]) for t in tags):
        return {}, (), ()
    rims = _rims(view)
    _FACES.clear()
    ends, lost, found = {}, set(), set()
    for tag in tags:
        was, row = lines[tag], rows.get(tag)
        if was is None:
            continue
        if row is None or same and row.get("line") != _rounded(was):    # new, or changed by hand
            if row is None or not row.get("lost"):
                rows[tag] = dict(_learn(view, tag, was, rims), line=_rounded(was))
            continue
        if not row.get("kind"):
            continue
        now = (_of_rims(view, row, rims, was) if rims is not None else None) if row["kind"] == "axis" else _of_edges(view, row, was)
        row.pop("lost", None)
        if now == "gone":
            lost.add(tag)
            row["lost"] = True
        elif now is not None:
            found.add(tag)
            (a, b), u = now
            past = [p + _over(view, tag) for p in row["past"]]
            new = [(a[0] - u[0] * past[0], a[1] - u[1] * past[0]), (b[0] + u[0] * past[1], b[1] + u[1] * past[1])]
            if math.dist(*new) > NEAR and max(math.dist(p, q) for p, q in zip(new, was)) > 1e-4:
                ends[tag] = [App.Vector(p[0] - origin[0], p[1] - origin[1], 0) for p in new]
                was = new
        row["line"] = _rounded(was)
    known["look"] = look
    _FACES.clear()
    return ends, lost, found


def _rounded(ends):
    return ends and [round(q, 3) + 0.0 for p in ends for q in p]


# --------------------------------------------------------------------------- from outside
def waits(view):
    """None of the view's centerlines is found: an opened file hasn't got its tags back yet (drawmaint.restore_edge_tags)."""
    tags = _centerlines(view)
    return bool(tags and view.CosmeticEdges) and not any(_edge(view, t) is not None for t in tags)


def before(view):
    """The view is drawn anew, its marks don't follow yet: what follow() needs to know."""
    try:
        from . import drawmaint
        with drawmaint.one_look():
            part = _follow_part(view) if _centerlines(view) else ({}, (), ())
        return part, _middles(view) if _between_marks(view) else None
    except Exception as error:
        _log("before", error)
        return ({}, (), ()), None


def follow(view, known):
    """The view's marks are on their holes: the lines too."""
    (ends, lost, found), middles = known
    try:
        if ends:
            _put(view, ends, {})
        _show_lost(view, lost, found)
    except Exception as error:
        _log("centerlines", error)
    try:
        if middles:
            _follow_marks(view, middles)
    except Exception as error:
        _log("between marks", error)


def store_at_save(doc):
    for view in doc.findObjects("TechDraw::DrawViewPart"):
        known = _ROWS.get((doc.Name, view.ID))
        if known is None:
            continue
        try:
            rows = {t: known["rows"][t] for t in _centerlines(view) if known["rows"].get(t, {}).get("kind")}
            text = json.dumps(rows, sort_keys=True) if rows else ""
            if getattr(view, PROP, "") == text:
                continue
            if PROP not in view.PropertiesList:
                view.addProperty("App::PropertyString", PROP, "FreeCAD", "what its centerlines were drawn for")
                view.setPropertyStatus(PROP, "Hidden")
            savenote.note(view, PROP, text)
        except Exception as error:
            _log("store", error)


def renamed(doc, remap):
    """The lines with these tags have other ones now: a view can be drawn before an opened file has got its tags back."""
    for (name, _id), known in _ROWS.items():
        if name == doc.Name:
            known["rows"] = {remap.get(tag, tag): row for tag, row in known["rows"].items()}


def forget(doc_name):
    for key in [k for k in _ROWS if k[0] == doc_name]:
        del _ROWS[key]
