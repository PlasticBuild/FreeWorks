# SPDX-License-Identifier: LGPL-2.1-or-later
"""FreeWorks drawings: cosmetic lines, points and centerlines that Undo, Redo and Cancel can put back.

FreeCAD 26.3, with no add-ons: removeCosmeticEdge, removeCosmeticVertex and removeCenterLine delete the line itself
while the undo step still points at it, so the next Undo (or a Cancel, which undoes the open step) draws freed memory
and FreeCAD closes. Giving the view its list again without the line keeps the line alive for the undo step, so
drop_edges, drop_vertices and drop_centerlines do that.

Changing a cosmetic line in place (its Format, Start or End) changes the undo step's line as well: FreeCAD keeps one
object for both, so Undo brings nothing back. editing(view) notes the view's lines before and after such a change,
under a number kept in a hidden property of the view. The property goes back and forth with Undo and Redo, and the
observer then gives the lines the look and place noted under the number the view has again. The notes live only as
long as the session, like the undo steps.

A dimension on a cosmetic line: FreeCAD notes the measured line again whenever the dimension's reference changes, on
Undo too, but the view still has the numbers from before the Undo then. It noted a wrong line, and the next recompute
moved the dimension onto that line (another value). After Undo, Redo and Cancel the view's numbers are made again
first and such a dimension's reference is given once more.

A turned view (Rotate View): FreeCAD gives the view's edges and points as they show, turned, but takes and keeps
cosmetic lines as they lie before the turn, and turns them itself. shown and flat change one into the other; line,
circle, arc and point make a cosmetic from points as they show."""

import math
import uuid
from contextlib import contextmanager

import FreeCAD as App


def _fw_log(site, err):
    try:
        App.Console.PrintLog("FreeCAD: %s: %s\n" % (site, err))
    except Exception:
        pass


REV = "SWCosmeticRev"
FIELDS = ("Format", "Start", "End", "Center", "Radius", "Point")
PLACES = ("Start", "End", "Center", "Point")
LISTS = ("CosmeticEdges", "CosmeticVertexes")
_NOTES = {}         # {(document, view): {number: {tag: {field: value}}}}
_DEPTH = {}         # (document, view) with an editing block open
_INSTALLED = []


# --------------------------------------------------------------------------- making lines
def _turned(p, degrees):
    r = math.radians(degrees)
    c, s = math.cos(r), math.sin(r)
    return App.Vector(p.x * c - p.y * s, p.x * s + p.y * c, 0)


def _angle(view):
    return float(getattr(view, "Rotation", 0.0) or 0.0)


def shown(view, p):
    """A cosmetic line's kept point (or a model point's projection) as it shows in the turned view."""
    a = _angle(view)
    return _turned(p, a) if a else App.Vector(p.x, p.y, 0)


def flat(view, p):
    """A point as it shows (an edge's end, a circle's centre, a pointer place) as cosmetic lines keep it."""
    a = _angle(view)
    return _turned(p, -a) if a else App.Vector(p.x, p.y, 0)


def line(view, a, b):
    return view.makeCosmeticLine(flat(view, a), flat(view, b))


def circle(view, centre, radius):
    return view.makeCosmeticCircle(flat(view, centre), radius)


def arc(view, centre, radius, start, end):
    """start, end: degrees counterclockwise, as they show."""
    a = _angle(view)
    return view.makeCosmeticCircleArc(flat(view, centre), radius, start - a, end - a)


def point(view, p):
    return view.makeCosmeticVertex(flat(view, p))


# --------------------------------------------------------------------------- taking lines off
REMOVE = {"CosmeticEdges": "removeCosmeticEdge", "CosmeticVertexes": "removeCosmeticVertex", "CenterLines": "removeCenterLine"}


def _drop(view, prop, tags):
    tags = {tags} if isinstance(tags, str) else set(tags or ())
    tags.discard("")
    if not tags:
        return 0
    have = list(getattr(view, prop, None) or [])
    keep = [c for c in have if c.Tag not in tags]
    if len(keep) != len(have):
        measured = _measured(view)
        from . import fcprobe
        if fcprobe.cured("cosmetic"):           # FreeCAD 27.1: its own way can be undone
            for tag in [c.Tag for c in have if c.Tag in tags]:
                getattr(view, REMOVE[prop])(tag)
        else:
            setattr(view, prop, keep)
        refresh(view)
        _renumber(view, measured)
    return len(have) - len(keep)


def references(dim):
    """[(view, "EdgeN")] of the dimension, one for each line or point (FreeCAD 26.3 gives a view's names together)."""
    return [(v, s) for v, subs in dim.References2D for s in ([subs] if isinstance(subs, str) else subs)]


def tag_of(view, sub):
    """The tag of the view's cosmetic line, centerline or cosmetic point "EdgeN" / "VertexN", None for a model's."""
    gets = (view.getCosmeticVertexBySelection,) if sub.startswith("Vertex") else \
        (view.getCosmeticEdgeBySelection, view.getCenterLineBySelection) if sub.startswith("Edge") else ()
    for get in gets:
        try:
            found = get(sub)
        except Exception:               # FreeCAD: ValueError for a model edge
            continue
        if found is not None:
            return found.Tag
    return None


def names(view):
    """{tag: "EdgeN" / "VertexN"} of the view's cosmetic lines, centerlines and points."""
    out = {}
    for kind, get in (("Edge", view.getEdgeBySelection), ("Vertex", view.getVertexBySelection)):
        i = 0
        while True:
            name = "%s%d" % (kind, i)
            try:
                get(name)
            except Exception:           # past the last one
                break
            tag = tag_of(view, name)
            if tag:
                out[tag] = name
            i += 1
    return out


def dimensions_on(view, tags=None):
    """The dimensions that measure a cosmetic line or point of view (one of tags, when given)."""
    out = []
    for d in view.Document.findObjects("TechDraw::DrawViewDimension"):
        found = [tag_of(v, s) for v, s in references(d) if v == view]
        if any(t and (tags is None or t in tags) for t in found):
            out.append(d)
    return out


def _measured(view):
    return [(d, [(v, s, tag_of(v, s) if v == view else None) for v, s in references(d)])
            for d in dimensions_on(view)]


def _renumber(view, measured):
    """The lines after one taken off move up a number: the dimensions on them name them by the new one (FreeCAD finds
    the line again by itself only while the old number is still some line's)."""
    if not measured:
        return
    now = names(view)
    for d, refs in measured:
        new = [(v, now.get(tag, s)) for v, s, tag in refs]
        if new != [(v, s) for v, s, _tag in refs]:
            d.References2D = new


def refresh(view):
    """The view's cosmetic geometry (the EdgeN and VertexN numbers a pick or a dimension uses) made again from its
    lists, as FreeCAD's own remove calls do; a list given back leaves the old numbers until the next recompute."""
    if not view.getVisibleEdges() and not view.getHiddenEdges():
        return                          # nothing drawn (its part's file is missing): FreeCAD 26.3 crashes on such a view
    try:
        view.refreshAllCosmetic()
    except Exception as error:
        _fw_log("cosmeticsafe refresh", error)


def redrawn(view):
    """The view worked out again, to the end: only then are its points and lines numbered for good."""
    from . import tdclose
    view.Document.recompute([view])
    tdclose.finish()


def drop_edges(view, tags):
    """The view's cosmetic lines with these tags (one or several) off the view. How many went."""
    return _drop(view, "CosmeticEdges", tags)


def drop_vertices(view, tags):
    """The view's cosmetic points with these tags off the view. How many went."""
    return _drop(view, "CosmeticVertexes", tags)


def drop_centerlines(view, tags):
    """The view's FreeCAD centerlines with these tags off the view. How many went."""
    return _drop(view, "CenterLines", tags)


# --------------------------------------------------------------------------- changing lines in place
def _key(view):
    return view.Document.Name, view.Name


def _state(view):
    """{tag: {field: value}} of the view's cosmetic lines and points as they are now."""
    out = {}
    for c in [c for prop in LISTS for c in (getattr(view, prop, None) or [])]:
        row = {}
        for f in FIELDS:
            try:
                v = getattr(c, f)
            except Exception:           # a line has no Center, a point no Start
                continue
            row[f] = dict(v) if isinstance(v, dict) else App.Vector(v) if isinstance(v, App.Vector) else v
        out[c.Tag] = row
    return out


def _same(a, b):
    if isinstance(a, App.Vector) and isinstance(b, App.Vector):
        return (a - b).Length < 1e-9
    return a == b


def _number(view):
    return getattr(view, REV, "") or ""


@contextmanager
def editing(view):
    """with editing(view): ... change the view's cosmetic lines (Format, Start, End) or points (Point) in place ...
    Undo then restores them."""
    key = _key(view)
    if key in _DEPTH:                   # inside another block: that one takes the notes
        yield
        return
    install()
    notes = _NOTES.setdefault(key, {})
    before = None
    try:
        # a line taken off the view meanwhile keeps its note: Undo brings it back, and this number may come with it
        before = {**notes.get(_number(view), {}), **_state(view)}
        notes[_number(view)] = before
    except Exception as error:
        _fw_log("cosmeticsafe before", error)
    _DEPTH[key] = True
    try:
        yield
    finally:
        _DEPTH.pop(key, None)
        try:
            after = {**(before or {}), **_state(view)}
            if before is not None and after != before:
                refresh(view)
                if REV not in view.PropertiesList:      # not saved, hidden, no recompute
                    view.addProperty("App::PropertyString", REV, "FreeCAD", "cosmetic line edit number", 2 | 4 | 8)
                number = uuid.uuid4().hex
                notes[number] = after
                setattr(view, REV, number)
        except Exception as error:
            _fw_log("cosmeticsafe after", error)


def set_ends(line, a, b):
    """The cosmetic line's ends, one after the other: FreeCAD refuses one put where the other still is."""
    if (a - line.End).Length < 1e-6:
        line.End = b if (b - line.Start).Length > 1e-6 else b + (b - a)
    line.Start, line.End = a, b


def places(line, edge=None):
    """{field: place} of a cosmetic line, circle or point: its ends, its centre or the point. edge: it as the unturned view
    draws it. An opened file gives the centre of an arc upside down, until it is set."""
    out = {}
    for f in PLACES:
        try:
            out[f] = App.Vector(getattr(line, f))
        except Exception:               # a line has no Center, a point no Start
            continue
    if edge is not None and "Center" in out:
        out = dict.fromkeys(out, App.Vector(edge.Curve.Center))     # (a circle's Start and End are its centre too)
    return out


def move(view, moved):
    """The cosmetic lines and points put where moved(tag, place) says, None: left where they are. In no Undo step, so the notes
    of the steps change with them. {tag: its new one} of the arcs (new_arcs)."""
    drawn, notes, arcs = names(view), {}, {}
    for note in _NOTES.get(_key(view), {}).values():
        for tag, row in note.items():
            notes.setdefault(tag, {})[id(row)] = row
    for prop in LISTS:
        changed = False
        for c in getattr(view, prop, None) or []:
            kept, name = places(c), drawn.get(c.Tag, "")
            edge = view.getEdgeByIndex(int(name[4:])) if "Center" in kept and name.startswith("Edge") else None
            real = places(c, edge)
            if edge is not None:
                real = {f: flat(view, p) for f, p in real.items()}
            new = {f: moved(c.Tag, p) for f, p in real.items()}
            if None in new.values():
                continue
            if edge is not None and not edge.isClosed():
                arcs[c.Tag] = new["Center"], arc_turns(view, edge)
                continue
            changed = True
            if "Start" in new and "Center" not in new:
                set_ends(c, new["Start"], new["End"])
            else:
                f = "Center" if "Center" in new else "Point"
                setattr(c, f, new[f])
            for row in notes.get(c.Tag, {}).values():
                for f in new:
                    if f in row:
                        row[f] = App.Vector(new[f]) if _same(row[f], kept[f]) else moved(c.Tag, row[f])
        if changed:
            setattr(view, prop, list(getattr(view, prop)))
    refresh(view)
    return new_arcs(view, arcs)


def resize(view, circle, radius):
    """The cosmetic circle with another radius, in no Undo step, as move()."""
    was = circle.Radius
    for note in _NOTES.get(_key(view), {}).values():
        row = note.get(circle.Tag)
        if row and _same(row.get("Radius"), was):
            row["Radius"] = radius
    circle.Radius = radius


def arc_turns(view, edge, placed=lambda p: p):
    """The (from, to) in degrees for makeCosmeticCircleArc of an arc as view draws it, its points put where placed says."""
    first, last = edge.ParameterRange
    a, m, b = (math.degrees(math.atan2(q.y, q.x)) for q in (
        placed(flat(view, edge.valueAt(t) - edge.Curve.Center)) for t in (first, (first + last) / 2, last)))
    return (a, a + (b - a) % 360) if (m - a) % 360 < (b - a) % 360 else (b, b + (a - b) % 360)


def new_arcs(view, arcs):
    """New arcs in place of those with these tags, {tag: (centre, (from, to))}: FreeCAD makes a full circle of an arc whose
    centre changes. {tag: its new one}, which FreeWorks' lists have then too."""
    made = {}
    if arcs:
        from . import drawmaint, savenote
        measured = _measured(view)
        for tag, (centre, turns) in arcs.items():
            old = view.getCosmeticEdge(tag)
            made[tag] = view.makeCosmeticCircleArc(centre, old.Radius, *turns)
            view.getCosmeticEdge(made[tag]).Format = dict(old.Format)
        view.CosmeticEdges = [c for c in view.CosmeticEdges if c.Tag not in made]
        refresh(view)
        _renumber(view, [(d, [(v, s, made.get(t, t)) for v, s, t in refs]) for d, refs in measured])
        drawmaint.rename_tags(view.Document, made, savenote.note)
    return made


def put_back(view):
    """The view's cosmetic lines as noted under the number the view has now. True when one changed."""
    want = _NOTES.get(_key(view), {}).get(_number(view))
    if not want:
        return False
    changed = set()
    for prop in LISTS:
        for c in (getattr(view, prop, None) or []):
            note = want.get(c.Tag, {})
            for f, v in note.items():
                try:
                    if not _same(getattr(c, f), v):
                        if f in ("Start", "End") and "Start" in note and "End" in note:
                            set_ends(c, note["Start"], note["End"])
                        else:
                            setattr(c, f, v)
                        changed.add(prop)
                except Exception as error:
                    _fw_log("cosmeticsafe put back", error)
    for prop in changed:
        setattr(view, prop, list(getattr(view, prop)))      # the view draws them again
    if changed:
        refresh(view)
    return bool(changed)


def settle_dimensions(doc):
    """After Undo, Redo or Cancel: each changed dimension on a cosmetic line keeps the line it names."""
    fresh = set()
    for d in doc.findObjects("TechDraw::DrawViewDimension"):
        if "Touched" not in d.State:
            continue
        refs = references(d)
        for view, sub in refs:
            if view is None or not hasattr(view, "refreshAllCosmetic"):
                continue
            if not (view.CosmeticEdges or view.CosmeticVertexes or view.CenterLines):
                continue
            if view.Name not in fresh:
                fresh.add(view.Name)
                refresh(view)
            if tag_of(view, sub):
                d.References2D = refs
                break


class _Observer:
    """After Undo, Redo or Cancel: the lines as they were at that step."""

    def _back(self, doc):
        name = doc.Name
        try:
            settle_dimensions(doc)
        except Exception as error:
            _fw_log("cosmeticsafe dimensions", error)
        for dname, vname in [k for k in _NOTES if k[0] == name]:
            try:
                view = doc.getObject(vname)
                if view is not None:
                    put_back(view)
            except Exception as error:
                _fw_log("cosmeticsafe back", error)

    def slotUndoDocument(self, doc):
        self._back(doc)

    def slotRedoDocument(self, doc):
        self._back(doc)

    def slotAbortTransaction(self, doc):
        self._back(doc)

    def slotDeletedDocument(self, doc):
        for k in [k for k in _NOTES if k[0] == doc.Name]:
            del _NOTES[k]


def install():
    if not _INSTALLED:
        _INSTALLED.append(_Observer())
        App.addDocumentObserver(_INSTALLED[0])
