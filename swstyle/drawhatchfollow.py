# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: an area hatch belongs to the area between its lines. When the part changes, the hatch goes to where that area is
now and takes its new shape.

Each hatch knows the lines round its area, outside and round the islands, by the names that FreeCAD gives the edges of a part
(drawnames), and by place and size when an edge has none. When a view is drawn anew, the area with most of these lines round it
is the hatched one. A hatch whose area is gone is shown in the colour of a lost dimension until the area is back.

The copies of a pattern have the same names. On those a line is known by its copy, as dimensions are (drawcopyrefs), so a hatch
stays on its own copy when the pattern changes. When the copy can't be told, the hatch shows as lost rather than on another one.

This is no Undo step of its own: after Undo the view is looked at again. The names are written into the file when it is saved,
for a part that is changed while its drawing is closed. A hatch of a drawing sketch, and the hatch of a cut that FreeWorks draws,
have their own ways to follow."""
import json
import math

import FreeCAD as App

from . import savenote

PROP = "SWHatchEdges"
COPIES = 6              # so many of the lines round a copy of a pattern are looked up by their copy
NEAR = 1e-4
FOLLOW = True           # False: a hatch stays as it was drawn
_KNOWN = {}             # (document, hatch's ID) -> [[role, print, keys, side, copy]]: role "out" for the outline, "in" for an
#                         island; side: see _side; copy: drawcopyrefs.record of a line on a copy of a pattern, else ""
_LAST = {}              # (document, hatch's ID) -> (the prints of its view, the shape of its area) at the last look


def _log(where, error):
    from .drawmaint import _fw_log
    _fw_log("drawhatchfollow.py:" + where, error)


def hatches(view):
    from . import drawhatchedit
    return [o for o in view.Document.findObjects("TechDraw::DrawViewSymbol") if getattr(o, "SWHatchView", "") == view.Name and
            drawhatchedit.editable(o) and not getattr(o, "SWHatchSketch", False) and not getattr(o, "SWSectionHatch", False)]


# --------------------------------------------------------------------------- areas and the lines round them
def _side(face, edge):
    """On which side of this line round it the area lies: of a straight one the direction [x, y] towards the area, of a circle 1 for
    inside and -1 for outside, None for other curves."""
    try:
        curve, step = edge.Curve, min(1e-3, edge.Length * 1e-3)
        t = (edge.FirstParameter + edge.LastParameter) / 2
        at = edge.valueAt(t)
        if curve.TypeId == "Part::GeomLine":
            along = edge.tangentAt(t)
            to = App.Vector(-along.y, along.x, 0)
        elif curve.TypeId == "Part::GeomCircle":
            to = (curve.Center - at).normalize()
        else:
            return None
        inside = face.isInside(at + to * step, step * 1e-3, True)
        if inside == face.isInside(at - to * step, step * 1e-3, True):
            return None                         # (a line within the area, or an area thinner than the step)
        if curve.TypeId == "Part::GeomCircle":
            return 1 if inside else -1
        return [round(to.x, 6), round(to.y, 6)] if inside else [round(-to.x, 6), round(-to.y, 6)]
    except Exception as error:
        _log("side", error)
        return None


def _roles(face, made):
    """{number of a line of the view: ("out" or "in", side)} for the lines round face. made: {hash: [(piece of a line, its number)]}"""
    out, outline = {}, face.OuterWire
    for wire in face.Wires:
        role = "out" if wire.isSame(outline) else "in"
        for edge in wire.Edges:
            for piece, i in made.get(edge.hashCode(), ()):
                if piece.isSame(edge) and i not in out:
                    out[i] = role, _side(face, edge) if role == "out" else None
    return out


def _sides(face):
    """What tells the picture of one area from another: the box and the length of each closed line, from the middle of all."""
    c = face.BoundBox.Center
    return sorted((w.BoundBox.XMin - c.x, w.BoundBox.YMin - c.y, w.BoundBox.XMax - c.x, w.BoundBox.YMax - c.y, w.Length)
                  for w in face.Wires)


def _same(a, b):
    a, b = _sides(a), _sides(b)
    return len(a) == len(b) and all(abs(p - q) < NEAR for one, two in zip(a, b) for p, q in zip(one, two))


def _print_of(now, i):
    return now.all[0][i] if i < len(now.all[0]) else ""


def _rows(view, now, roles):
    """What to know of the lines round an area. None while their names can't be told."""
    from . import drawmaint, drawnames
    rows, copies = [], 0
    for i, (role, side) in roles.items():
        pr = _print_of(now, i)
        keys = drawnames.keys_at(view, pr) if pr and i < len(now.edges) else []
        if keys is None and drawnames._now(view) is not None:
            return None                         # TechDraw is still at work
        copy = ""
        if role == "out" and copies < COPIES and drawnames.copies(view, keys, pr.split("|")[0]):
            copy = drawmaint._copy_rec(view, "Edge%d" % i, pr)
            copies += 1
        rows.append([role, pr, keys or [], side, copy])
    return rows


def _known(o):
    at = o.Document.Name, o.ID
    if at not in _KNOWN:
        try:
            _KNOWN[at] = [(q + [None, ""])[:5] for q in json.loads(getattr(o, PROP, "") or "[]")]
        except ValueError:
            _KNOWN[at] = []
    return _KNOWN[at]


def _find(view, now, rows):
    """([(the prints that each known line has now, whether they are its own)], number of lines that are gone). None for a line that is
    gone. Not its own are those of a name that several edges have: which copy of a pattern is it? None while the view isn't drawn."""
    from . import drawmaint, drawnames
    out, gone = [], 0
    for _role, pr, keys, _side_, copy in rows:
        kind, there, own = pr.split("|")[0], None, True
        if copy:
            name = drawmaint._copy_follow(view, json.loads(copy)[2], pr, copy)
            if name == "wait":
                return None
            there = set() if name == "gone" else {_print_of(now, int(name[4:]))} if name else None
            own = there is not None             # (None: nothing changed, or nothing is known)
        elif keys:
            there = drawnames.copies(view, keys, kind)
            own = there is None
            if own:
                there = drawnames.pieces(view, keys, kind)
        if there is None:
            name = now.name_of(pr) if pr else None
            there = {now.all[0][int(name[4:])]} if name else set()
        elif not there:
            gone, there = gone + 1, None
        out.append(None if there is None else (there, own))
    return out, gone


def _same_side(a, b):
    """False only when both are known and are opposite sides."""
    if a is None or b is None:
        return True
    if isinstance(a, (int, float)) or isinstance(b, (int, float)):
        return a == b
    return a[0] * b[0] + a[1] * b[1] > 0


def _alike(areas, rows, there, own):
    """[(number of lines, number of the area)] of the areas that at least half of these rows lie round, the best first. Each name counts
    once: an edge with notches is many lines. A line that became an island of an area says nothing about it.
    An area with other lines too must lie on the same side of the known ones as before: a pocket that breaks out through the edge gives
    the plate its lines, but the plate is outside of them. (Without other lines it may have been turned, or the view.)
    own: one of the lines must have a name of its own."""
    lines = {}
    for n, ((role, _p, keys, side, copy), at) in enumerate(zip(rows, there)):
        if role == "out" and at is not None:
            lines.setdefault(tuple(keys) or n, []).append((side, *at))
    known = {p for line in lines.values() for _side_, prints, _own in line for p in prints}
    found = []
    for n, (_face, roles, sides) in enumerate(areas):
        round_it, of, named = 0, len(lines), not own
        whole = all(p in known for p, role in roles.items() if role == "out")
        for line in lines.values():
            mine = [is_own for side, prints, is_own in line for p in prints
                    if roles.get(p) == "out" and (whole or _same_side(side, sides.get(p)))]
            round_it += bool(mine)
            named = named or any(mine)
            if not mine and any(roles.get(p) == "in" for _side_, prints, _own in line for p in prints):
                of -= 1
        if round_it and named and round_it * 2 >= of:
            found.append((-round_it, n))
    return sorted(found)


def _choose(areas, rows, there, gone, old, centre):
    """The one of areas [(face, {print: role}, {print: side})] that rows are round now, else None."""
    def off(face):
        c = face.BoundBox.Center
        return math.dist((c.x, c.y), (centre.x, centre.y))
    inner = lambda roles: sum(1 for row, at in zip(rows, there) if row[0] == "in" and at and any(roles.get(p) == "in" for p in at[0]))
    best = [(q, -inner(areas[n][1]), off(areas[n][0]), n) for q, n in _alike(areas, rows, there, True)]
    if best:
        return areas[min(best)[3]]
    if any(at and at[0] and at[1] for at in there):
        return None
    same = [areas[n] for _q, n in _alike(areas, rows, there, False)]
    if same:                                    # its names are those of several areas: the only one, or the one that did not move
        return same[0] if len(same) == 1 else next((a for a in same if off(a[0]) < NEAR and _same(a[0], old)), None)
    if gone or any(at and at[0] for at in there):
        return None
    # none of its lines has a name (an imported solid that was replaced): an area of the same kind at its place, or the only one
    kind = lambda roles: sorted((r, p.split("|")[0]) for p, r in roles.items())
    mine = sorted((row[0], row[1].split("|")[0]) for row in rows)
    alike = [a for a in areas if kind(a[1]) == mine and len(a[0].Wires) == len(old.Wires)]
    at_place = [a for a in alike if off(a[0]) < NEAR or a[0].isInside(centre, NEAR, True)]
    return at_place[0] if len(at_place) == 1 else alike[0] if len(alike) == 1 else None


def _areas(view, now):
    """[(face, {number of a line: (role, side)})] of all closed areas of the view."""
    from . import drawannot as DA
    faces, made = DA.closed_areas(view)
    return [(face, _roles(face, made)) for face in faces]


# --------------------------------------------------------------------------- drawing
def draw(o, view, face, settings, page=None):
    """The hatch o on face (as it lies before the view is turned) with these settings of its page."""
    from . import drawannot as DA, drawhatchedit as HE, drawpmparts, drawviews as DV, drawings as D
    page = page or D.page_of(o)
    if settings.get("fill") == "Solid":
        body, reach, at = DA.hatch_svg(face, view, pattern="Solid", color=settings.get("color", "#000000"))
    else:
        body, reach, at = DA.hatch_svg(face, view, 2.5 * float(settings.get("scale", 1.0)), 45.0 + float(settings.get("angle", 0.0)),
                                       settings.get("pattern", DA.hatch_defaults()[1]))
    if abs(float(o.Scale) - 1.0) > 1e-9:        # drawn at the view's scale: not enlarged a second time
        o.Scale = 1.0
    if "SWHatchK" in o.PropertiesList:
        o.SWHatchK = float(DV.view_scale(view))
    DA.svg_symbol(page, "AreaHatch", body, reach, at, o.Label, "AreaHatch", o)
    if "SWAttachAt" in o.PropertiesList:
        o.SWAttachAt = App.Vector(*D.view_position(view), 0)
    setattr(o, HE.FACE, face.copy())
    o.SWHatchArea, o.SWHatchCentre = face.Area, face.BoundBox.Center
    if getattr(o, "SWLayer", ""):
        drawpmparts.apply_layer(o)


# --------------------------------------------------------------------------- following
def follow(view):
    """The lines of view are drawn: each hatch on the area that it belongs to. True when one changed."""
    if not FOLLOW:
        return False
    from . import drawannot as DA, drawhatchedit as HE, drawings as D, drawmaint, drawedgedangle as ED
    mine = hatches(view)
    if not mine or HE.EDIT and D.picked_pm() is HE.EDIT[0]:     # (its page is open: at the next look)
        return False
    changed, areas = [], None
    with drawmaint.one_look():
        now = drawmaint.prints_now(view)
        if not now:
            return False
        for o in mine:
            try:
                at, face = (o.Document.Name, o.ID), getattr(o, HE.FACE)
                look = now.all, _sides(face)
                if _LAST.get(at) == look:
                    continue
                if areas is None:
                    areas = _areas(view, now)
                    printed = [(f, {_print_of(now, i): r for i, (r, _s) in roles.items()},
                                {_print_of(now, i): s for i, (_r, s) in roles.items()}) for f, roles in areas]
                rows, centre = _known(o), App.Vector(o.SWHatchCentre)
                if not rows:                    # just made, or from an older file: the area that it is on
                    n = next((n for n, (f, _r, _s) in enumerate(printed) if (f.BoundBox.Center - centre).Length < 1e-3 and _same(f, face)), None)
                    rows = _rows(view, now, areas[n][1]) if n is not None else []       # (none: a boundary picked line by line)
                    if rows is not None:
                        _KNOWN[at], _LAST[at] = rows, look
                    continue
                found = _find(view, now, rows)
                if found is None:
                    continue
                hit = _choose(printed, rows, *found, face, centre)
                if hit is None:
                    if not ED.is_dangling(o):
                        ED.set_dangling(o, True)
                        changed.append(o)
                    _LAST[at] = look
                    continue
                n = next(n for n, a in enumerate(printed) if a is hit)
                new = _rows(view, now, areas[n][1])
                if ED.is_dangling(o):
                    ED.set_dangling(o, False)
                    changed.append(o)
                if not _same(hit[0], face):
                    draw(o, view, DA.own_face(hit[0]), HE._settings(o))
                    changed.append(o)
                elif (hit[0].BoundBox.Center - centre).Length > NEAR:
                    _place(o, view, hit[0])
                    changed.append(o)
                if new:
                    _KNOWN[at], _LAST[at] = new, (now.all, _sides(hit[0]))
            except Exception as error:
                _log("follow", error)
    if changed:
        view.Document.recompute(list(dict.fromkeys(changed)))
    return bool(changed)


def _place(o, view, face):
    from . import drawannot as DA, drawviews as DV, drawings as D
    k, c = float(DV.view_scale(view)), face.BoundBox.Center
    o.X, o.Y = DA.on_sheet(view, (c.x * k, c.y * k))
    if "SWAttachAt" in o.PropertiesList:
        o.SWAttachAt = App.Vector(*D.view_position(view), 0)
    o.SWHatchCentre = c


def later(view):
    """A hatch was made or changed on view: its lines are looked up once they are drawn."""
    from PySide import QtCore
    from . import drawready
    doc, name, vname = view.Document, view.Document.Name, view.Name

    def run():
        if App.listDocuments().get(name) is doc and doc.getObject(vname) is view:
            follow(view)
    QtCore.QTimer.singleShot(0, lambda: drawready.when_drawn(run))


def store_at_save(doc):
    for (dn, number), rows in list(_KNOWN.items()):
        o = doc.getObject(number) if dn == doc.Name else None
        text = json.dumps(rows) if rows else ""
        if o is None or getattr(o, PROP, "") == text:
            continue
        try:
            if PROP not in o.PropertiesList:
                o.addProperty("App::PropertyString", PROP, "FreeCAD", "the lines round the hatched area")
                o.setPropertyStatus(PROP, "Hidden")
            savenote.note(o, PROP, text)
        except Exception as error:
            _log("store_at_save", error)


def forget(doc_name):
    for kept in (_KNOWN, _LAST):
        for k in [k for k in kept if k[0] == doc_name]:
            del kept[k]
