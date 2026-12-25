# SPDX-License-Identifier: LGPL-2.1-or-later
"""What was put on a drawing view stays where it is on the part.

TechDraw keeps a view's thread circles, centerlines, sketched lines and points as distances from the middle of the view, and
the middle is that of the box round the part. A part made longer at one end has its middle elsewhere, so all of them slid
off their holes by half of what was added, in plain FreeCAD too. So did the area a detail view or a crop shows, and symbols
that are attached to the view, but not to a line of it (drawedgefollow does those).

Here each of them is known with the middle that the view had when it was put there. When the view is drawn around another
middle, it is moved by the difference. A part, or its group, that is moved as a whole takes these middles with it: the view
looks as before then. That is no Undo step: Undo can bring back a line or a place from before, and the
middle known with it says how far to move that one. The file keeps the middle for each view (SWLinesMiddle), for a part that
is changed while its drawing is closed."""
import hashlib
import json
import math

import FreeCAD as App

from . import cosmeticsafe
from . import savenote

PROP = "SWLinesMiddle"
NEAR = 1e-4                     # mm: the box of a curved part is that much off from one rebuild to the next
MOST = 8                        # things in a view
LISTS = "CosmeticEdges", "CosmeticVertexes"
# Attached symbols that are put on the geometry; a note or a frame without a leader stays where it is on the sheet
ON_GEOMETRY = ("Note", "GeometricTolerance", "DatumFeature", "DatumTarget", "SurfaceFinish", "WeldSymbol", "Caterpillar",
               "EndTreatment", "RevisionCloud", "RevisionSymbol", "StackedBalloon", "BendNote", "MultiJogLeader", "DowelPin",
               "Block", "InspectionFrame", "AreaHatch", "MagneticLine", "Balloon", "SectionLine")
ONLY_WITH_LEADER = "Note", "RevisionSymbol", "InspectionFrame"
_AT = {}        # (document, view's ID) -> {"last": middle, "lines": {tag: middle}, "places": {object's ID: {place: middle}}}
_NEW_LINES = {}         # {as in _AT: the view} that got or lost lines in the step under way
CHANGED = [0]           # counts the changes that can move the middle of a view's model
_OBSERVER = []


def _log(where, error):
    from .drawmaint import _fw_log
    _fw_log("drawstay.py:" + where, error)


# --------------------------------------------------------------------------- the middle of a view
def middle(view):
    """[how far the lines are turned by a parent view, x, y of the middle in the plane of the view, that plane], None when
    it can't be told (an aligned section)."""
    from . import drawmaint
    if view.TypeId == "TechDraw::DrawComplexSection" and view.ProjectionStrategy != "Offset":
        return None
    at = drawmaint._live_origin(view)
    if at is None:
        return None
    own = float(view.Rotation)
    x, y = drawmaint._turn(at[0], at[1], -own)
    plane = [round(q, 6) for d in (view.Direction, view.XDirection) for q in d]
    return [round(drawmaint._rotation(view) - own, 6), x, y, plane]


def _things(shapes, mirrors=()):
    """[(what a view shows, the planes it is mirrored in one after the other)], through the shapes that the drawing makes.
    None while one of those is still made from its model as it was."""
    from . import drawviews
    out = []
    for o in shapes:
        if drawviews.is_drawing_shape(o):
            inside = None if drawviews.is_old(o) else _things(o.Base, (((o.Origin, o.Normal),) if o.Kind == "Mirror" else ()) + mirrors)
            if inside is None:
                return None
            out += inside
        elif o is not None:
            out.append((o, mirrors))
    return out


def _over(p, origin, normal):
    n = App.Vector(normal).normalize()
    return p - n * (2 * (p - origin).dot(n))


def _mirrored(way, origin, normal):
    """How a mirrored part is moved when the part is moved this way."""
    return App.Placement(_over(way.multVec(_over(App.Vector(), origin, normal)), origin, normal),
                         App.Rotation(_over(way.Rotation.Axis, App.Vector(), normal), -math.degrees(way.Rotation.Angle)))


def _carry(known, things):
    """When all that the view shows was moved alike since the last look, the middles known until now go with it. (Not for many
    things: an assembly's parts are each moved for themselves.) So they do when Mirror View was changed, which turns the
    lines over itself."""
    from . import drawannot
    now = [(o.Name, drawannot._above(o).multiply(o.Placement)) for o, _m in things] if len(things) <= MOST else []
    if not now:                                 # (while a drawing is opened its part is not there yet)
        return
    was, known["stands"] = known["stands"], now
    before, known["mirrors"] = known.get("mirrors"), [mirrors for _o, mirrors in things]
    if [n for n, _p in was] != [n for n, _p in now]:
        return
    before = before or known["mirrors"]
    ways = [b.multiply(a.inverse()) for (_n, a), (_m, b) in zip(was, now)]
    for i, mirrors in enumerate(before):
        for plane in mirrors:
            ways[i] = _mirrored(ways[i], *plane)
    if not all(w.isSame(ways[0], 1e-6) for w in ways):
        return
    if not ways[0].isIdentity(1e-7):
        _go_with(known, lambda m: _gone(m, ways[0]))
    if before != known["mirrors"] and all(b == before[0] for b in before) and all(m == known["mirrors"][0] for m in known["mirrors"]):
        _go_with(known, lambda m: _turned_over(m, before[0][::-1] + known["mirrors"][0]))


def _go_with(known, new):
    done = {}

    def gone(m):
        if id(m) not in done:
            done[id(m)] = new(m), m
        return done[id(m)][0]
    known["last"] = gone(known["last"])
    for at in [known["lines"]] + list(known["places"].values()):
        for k in at:
            at[k] = gone(at[k])


def _gone(m, way):
    """The middle m of a view, for the part moved this way and the view turned with it."""
    from . import drawmaint
    look, right = (way.Rotation.multVec(App.Vector(*m[3][i:i + 3])) for i in (0, 3))
    x, y = drawmaint._turn(way.Base.dot(right), way.Base.dot(look.cross(right)), m[0])
    return [m[0], m[1] + x, m[2] + y, [q for d in (look, right) for q in d]]


def _turned_over(m, planes):
    """The middle m of a view, for the part mirrored in these planes, which stand square to the view."""
    from . import drawmaint
    look, right = (App.Vector(*m[3][i:i + 3]) for i in (0, 3))
    up = look.cross(right)
    x, y = drawmaint._turn(m[1], m[2], -m[0])
    p = right * x + up * y
    for origin, normal in planes:
        p = _over(p, origin, normal)
    return [m[0], *drawmaint._turn(p.dot(right), p.dot(up), m[0]), m[3]]


def _alike(a, b):
    """Two views look the same way."""
    return all(abs(p - q) < 2e-6 for p, q in zip(a[3], b[3]))


def _same(a, b):
    return a[0] == b[0] and _alike(a, b) and abs(a[1] - b[1]) < NEAR and abs(a[2] - b[2]) < NEAR


def _moved(p, was, now):
    """Point p of a view, as cosmetic lines keep it, with the middle was: the same place with the middle now."""
    if not _alike(was, now):                    # the view looks from another side
        return App.Vector(p)
    from . import drawmaint
    x, y = drawmaint._turn(p.x + was[1], p.y + was[2], now[0] - was[0])
    return App.Vector(x - now[1], y - now[2], 0)


def _shown_moved(view, x, y, was, now):
    """The same for a point as it shows."""
    p = cosmeticsafe.shown(view, _moved(cosmeticsafe.flat(view, App.Vector(x, y, 0)), was, now))
    return p.x, p.y


# --------------------------------------------------------------------------- what is on a view
def _tags(view):
    return [c.Tag for prop in LISTS for c in getattr(view, prop, None) or []]


def _free(o, *props):
    return not any(p.split(".")[0] in props for p, _e in o.ExpressionEngine or [])


def _on_geometry(o):
    kind, names = getattr(o, "SWAnnotation", ""), o.PropertiesList
    if kind not in ON_GEOMETRY or "SWTagAt" in names or getattr(o, "SWEdgeLink", "") or "SWDrawnFor" in names:
        return False
    if getattr(o, "SWModelItemKey", "").startswith("weld:"):
        return False                            # drawweldfollow draws it again, with its leader to the bead
    tip = getattr(o, "SWTip", None)
    return kind not in ONLY_WITH_LEADER or tip is not None and tip.z >= 0


def _places(view):
    """[(object, its place on the view)]: detail circles, the view in its crop, attached symbols."""
    from . import drawcrop, drawdetailcircle
    out = []
    for o in dict.fromkeys(view.InList):
        if o.TypeId == "TechDraw::DrawViewDetail" and o.BaseView is view and _free(o, "AnchorPoint"):
            out.append((o, drawdetailcircle.place(o)))
        elif drawcrop.is_crop(o) and _free(view, "X", "Y"):
            out.append((view, (float(view.X), float(view.Y))))
    for o in view.Document.findObjects("TechDraw::DrawViewSymbol"):
        if getattr(o, "SWAttachedTo", "") == view.Name and _on_geometry(o) and _free(o, "X", "Y"):
            at = o.SWAttachAt
            out.append((o, (float(o.X) - at.x, float(o.Y) - at.y)))
    return out


def _put(view, o, place, was, now):
    """o, at place while the view had the middle was, on the same place of the part. Its new place."""
    from . import drawdetailcircle, drawleaderstay, drawviews
    if o.TypeId == "TechDraw::DrawViewDetail" and o is not view:
        drawdetailcircle.put(o, *_shown_moved(view, place[0], place[1], was, now), as_it_is=True)
        return drawdetailcircle.place(o)
    k = drawviews.view_scale(view)
    if o is view:                               # what shows in the middle of the crop
        x, y = _shown_moved(view, -place[0] / k, -place[1] / k, was, now)
        view.X, view.Y = -x * k, -y * k
        return float(view.X), float(view.Y)
    x, y = _shown_moved(view, place[0] / k, place[1] / k, was, now)
    dx, dy = x * k - place[0], y * k - place[1]
    o.X, o.Y = float(o.X) + dx, float(o.Y) + dy
    tip = getattr(o, "SWTip", None)
    if tip is not None and tip.z >= 0:
        o.SWTip = App.Vector(tip.x + dx, tip.y + dy, 0)
    drawleaderstay.carry(o, dx, dy)
    centre = getattr(o, "SWHatchCentre", None)
    if centre is not None:
        o.SWHatchCentre = App.Vector(centre.x + dx / k, centre.y + dy / k, 0)
    return float(o.X) - o.SWAttachAt.x, float(o.Y) - o.SWAttachAt.y


# --------------------------------------------------------------------------- following
def _key(view):
    return view.Document.Name, view.ID


def _note_place(o, new):
    """o has a place on a view. new: somebody has put it there now, else it is about to leave it."""
    try:
        if not o.isDerivedFrom("TechDraw::DrawView"):
            return
        if o.TypeId == "TechDraw::DrawViewDetail":
            view = o.BaseView
        else:
            view = o.Document.getObject(getattr(o, "SWAttachedTo", "") or "-") or o
        known = _AT.get(_key(view)) if view is not None else None
        if known is None:
            return
        for there, place in _places(view):
            if there is o:
                at = known["places"].setdefault(o.ID, {})
                at[place] = known["last"] if new else at.get(place, known["last"])
    except Exception as error:
        _log("place", error)


def _held(view):
    """The view's sheet is not updated: the view has no lines, or old ones."""
    from . import drawings
    page = drawings.page_of(view)
    return page is None or not page.KeepUpdated


def look(view):
    """The view was rebuilt: what was put on it since the last time was put there with the middle it had until now."""
    from . import drawviews
    now = None if _held(view) else middle(view)
    things = _things(drawviews.source_shapes(view)) if now else None
    if things is None:
        return None
    known = _AT.get(_key(view))
    if known is None:
        last, stood = _from_file(view)
        known = _AT[_key(view)] = {"last": last or now, "in line": last or now, "lines": {}, "places": {}, "stands": stood,
                                   "sure": last is not None or not _tags(view)}
    _carry(known, things)
    for tag in _tags(view):
        known["lines"].setdefault(tag, known["last"])
    for o, place in _places(view):
        known["places"].setdefault(o.ID, {}).setdefault(place, known["last"])
    if not _alike(known["last"], now):          # it shows another side: the lines stay where they are on the sheet
        known["sure"] = False
    known["last"] = now
    return known


def put_anew(view, tag):
    """The point or line with this tag was just put where it belongs in view as it is now (a travel dimension's end): it isn't
    moved for the change that the part has behind it."""
    try:
        known = look(view)
        if known is not None:
            known["lines"][str(tag)] = known["last"]
    except Exception as error:
        _log("put_anew", error)


def follow(view):
    """The lines of view are drawn: what is on it goes where it belongs. True when something moved."""
    if not view.getVisibleEdges() and not view.getHiddenEdges():
        return False
    known = look(view)
    if known is None:
        return False
    now, details = known["last"], []
    off = {t: known["lines"][t] for t in _tags(view) if not _same(known["lines"][t], now)}
    if off:
        new = _move_lines(view, off, now)       # (an arc has another tag now, the old one can come back with Undo)
        known["lines"].update({new.get(t, t): now for t in off})
    for o, place in _places(view):
        at = known["places"][o.ID]
        if not _same(at[place], now):
            at[_put(view, o, place, at[place], now)] = now
            details += [o] if o is not view and o.TypeId == "TechDraw::DrawViewDetail" else []
    if details:
        view.Document.recompute(details)
    if not _same(known["in line"], now):
        known["in line"] = now
        _sections_in_line(view)
    return bool(off or details)


def _sections_in_line(view):
    """FreeCAD 26.3 draws a section view around its SectionOrigin, a place on the part. Its parent view is drawn around the
    middle of the part: when that moves, the two are no longer in line."""
    from . import drawviewcmds
    for v in view.InList:
        if v.TypeId in drawviewcmds.SECTION_TYPES and v.BaseView is view:
            touched = "Touched" in v.State
            if drawviewcmds.keep_aligned(v):
                if not touched:                 # its lines are the same
                    v.purgeTouched()
                _riders_too(v)


def _riders_too(v):
    """What is tied to v (its hatch, its cutting line's letters) is on its new place now, not at the next rebuild."""
    tied = [o for o in v.InList if any(p in ("X", "Y") and v.Name in e for p, e in o.ExpressionEngine or [])]
    for o in tied:
        o.touch()
    if tied:
        v.Document.recompute(tied)


def _move_lines(view, off, now):
    """off: {tag: the middle it was put there with}. {tag: its new one} of arcs."""
    touched = "Touched" in view.State
    new = cosmeticsafe.move(view, lambda tag, p: _moved(p, off[tag], now) if tag in off else None)
    view.requestPaint()
    for dim in cosmeticsafe.dimensions_on(view, {new.get(t, t) for t in off}):
        dim.recompute()
    if not touched:
        view.purgeTouched()
    return new


# --------------------------------------------------------------------------- in the file
def _digest(view):
    """(When a file is opened FreeCAD gives every added line another tag, and has the arcs upside down for a moment.)"""
    lines = [(round(p.x, 3) + 0.0, abs(round(p.y, 3))) for prop in LISTS for c in getattr(view, prop, None) or []
             for p in cosmeticsafe.places(c).values()]
    text = repr((view.Name, lines, sorted((o.Name, round(x, 3) + 0.0, round(y, 3) + 0.0) for o, (x, y) in _places(view))))
    return hashlib.sha1(text.encode()).hexdigest()[:12]


def store_at_save(doc):
    """A middle for each view with something on it. A line that did not follow yet (its view is still being drawn) is left
    out by the digest: at the next opening it is taken as it is."""
    for view in doc.findObjects("TechDraw::DrawViewPart"):
        known = _AT.get(_key(view))
        if known is None:
            continue
        text = ""
        if known["lines"] or known["places"] or any(getattr(v, "SectionOrigin", None) and v.BaseView is view for v in view.InList):
            settled = all(_same(known["lines"].get(t, known["last"]), known["last"]) for t in _tags(view))
            text = json.dumps([known["last"], _digest(view), [[n] + [round(q, 9) for q in (*p.Base, *p.Rotation.Q)]
                                                                   for n, p in known["stands"]]]) if settled else ""
        if getattr(view, PROP, "") == text:
            continue
        try:
            if PROP not in view.PropertiesList:
                view.addProperty("App::PropertyString", PROP, "FreeCAD", "the middle its added lines are drawn around")
                view.setPropertyStatus(PROP, "Hidden")
            savenote.note(view, PROP, text)
        except Exception as error:
            _log("store", error)


def _from_file(view):
    """(the middle, where the things on the view stood), (None, []) when the file has none or the lines are other ones now."""
    try:
        was, digest, stood = json.loads(getattr(view, PROP, "") or "[null, null, []]")
        if digest == _digest(view):
            return was, [(p[0], App.Placement(App.Vector(*p[1:4]), App.Rotation(*p[4:]))) for p in stood]
    except Exception as error:
        _log("from file", error)
    return None, []


def lines_hold(view):
    """The view's added lines are on their place on the part as it was at the last look. (Not known for a drawing from before
    0.5.5 whose part was changed while it was closed.)"""
    known = _AT.get(_key(view))
    return known is not None and known["sure"]


def lines_are_right(view):
    """What follows its holes by itself (center marks) was put on them now."""
    if _key(view) in _AT:
        _AT[_key(view)]["sure"] = True


# --------------------------------------------------------------------------- when
def _all_later(doc):
    """After Undo, Redo and Cancel: lines and places from before the part changed can be back."""
    from PySide import QtCore
    from . import drawhatchfollow, drawready
    name = doc.Name

    def run():
        if App.listDocuments().get(name) is not doc:
            return
        for view in doc.findObjects("TechDraw::DrawViewPart"):
            try:
                if _key(view) in _AT and "Touched" not in view.State:
                    follow(view)
                    drawhatchfollow.follow(view)
            except Exception as error:
                _log("undo", error)
    if any(k[0] == name for k in _AT):
        QtCore.QTimer.singleShot(0, lambda: drawready.when_drawn(run))


def _is_place(obj, prop):
    """prop says where obj is on its view. (With SWCircleAt a detail's AnchorPoint only says what FreeCAD has to be told.)"""
    return prop in ("X", "Y", "SWCircleAt") or prop == "AnchorPoint" and "SWCircleAt" not in obj.PropertiesList


class _Observer:
    """A place that is changed is known with the middle until now, so that Undo and Redo can bring it back."""

    def slotBeforeChangeObject(self, obj, prop):
        if _is_place(obj, prop):
            _note_place(obj, new=False)

    def slotChangedObject(self, obj, prop):
        if not prop.startswith(("SW", "Cosmetic")) and (
                obj.isDerivedFrom("TechDraw::DrawViewPart") or not obj.isDerivedFrom("TechDraw::DrawView")):
            CHANGED[0] += 1
        if _is_place(obj, prop):
            _note_place(obj, new=not obj.Document.Transacting)
        elif prop in LISTS:
            _NEW_LINES[_key(obj)] = obj

    def slotCommitTransaction(self, doc):
        for key in [k for k in _NEW_LINES if k[0] == doc.Name]:
            view = _NEW_LINES.pop(key)
            if key in _AT and view in doc.Objects:
                for tag in _tags(view):
                    _AT[key]["lines"].setdefault(tag, _AT[key]["last"])

    def slotUndoDocument(self, doc):
        _all_later(doc)

    slotRedoDocument = slotAbortTransaction = slotUndoDocument

    def slotDeletedObject(self, obj):
        CHANGED[0] += 1

    def slotFinishRestoreDocument(self, doc):
        CHANGED[0] += 1

    def slotDeletedDocument(self, doc):
        CHANGED[0] += 1
        for k in [k for k in _AT if k[0] == doc.Name]:
            del _AT[k]


def install():
    if not _OBSERVER:
        _OBSERVER.append(_Observer())
        App.addDocumentObserver(_OBSERVER[0])
