# SPDX-License-Identifier: LGPL-2.1-or-later
"""Hidden helper geometry: construction entities FreeWorks adds so that a SolidWorks relation
FreeCAD has no constraint for holds exactly (review 1119).

- An arc's Midpoint relation: a point on the arc stays at its middle. FreeCAD has no such
  constraint. The point gets On edge plus a hidden construction circle centred on it through
  both arc ends: the point is as far from one end as from the other.
- An arc slot's centre arc: centre on the slot centre and both ends on the cap centres is one
  equation more than the geometry needs (FreeCAD reports a partially redundant relation, and every
  solve of the sketch costs about 0.1 s more). One end goes on a hidden line from the slot centre
  to that cap's centre instead.

A helper is tagged (a GeometryStringExtension named TAG whose value is "kind:n", n being how many
relations hold it) and sits on the sketch's hidden visual layer, so it is not drawn and cannot be
picked. The relations lists leave out its relations, entity names do not count it, snapping does not
see it, and once its owner is deleted (fewer than n relations left) it is deleted too.
"""

import FreeCAD as App
import Part
import Sketcher

try:
    from PySide6 import QtCore
except ImportError:
    from PySide import QtCore

from . import inference as I

TAG = "fw-helper"
HIDDEN_LAYER = 2            # ViewProviderSketch's hidden visual layer
MIDPOINT_GROUP = "FWMidArc_"    # the arc Midpoint relation's constraints: one row in the relations lists
INTERSECTION_GROUP = "FWInter_"  # fix279: a point on two curves at their crossing, SolidWorks' Intersection


def name_intersections(sketch, first):
    """fix279: the point-on-curve pairs among the relations from index first that put one point
    on two different curves (a point placed where they cross) are SolidWorks' one Intersection
    relation: named FWInter_<k>_0/1 so the relations lists show one Intersection row."""
    try:
        cons = sketch.Constraints
        groups = {}
        for i in range(first, len(cons)):
            c = cons[i]
            if c.Type == "PointOnObject" and not c.Name:
                groups.setdefault((c.First, int(c.FirstPos)), []).append(i)
        names = {c.Name for c in cons}
        k = 0
        for members in groups.values():
            if len(members) != 2 or cons[members[0]].Second == cons[members[1]].Second:
                continue
            while any(nm.startswith("%s%d_" % (INTERSECTION_GROUP, k)) for nm in names):
                k += 1
            for j, i in enumerate(members):
                sketch.renameConstraint(i, "%s%d_%d" % (INTERSECTION_GROUP, k, j))
                names.add("%s%d_%d" % (INTERSECTION_GROUP, k, j))
    except Exception as err:
        _log("intersection", err)


def _log(where, err):
    try:
        App.Console.PrintLog("FreeCAD sketch helper %s: %s\n" % (where, err))
    except Exception:
        pass


def tag_of(g):
    """(kind, relations it needs) of a helper geometry, else None."""
    try:
        if not g.hasExtensionOfName(TAG):
            return None
        value = g.getExtensionOfName(TAG).Value
        kind, _, n = value.partition(":")
        return kind, int(n or 0)
    except Exception:
        return None


def is_helper(g):
    return tag_of(g) is not None


_IDS = {}       # sketch full name: ((geometry count, constraint count), helper ids)


def helper_ids(sketch, geometry=None):
    """The ids of the sketch's helpers (kept per sketch while its counts stay: the relations lists
    ask once per relation, and sk.Geometry copies every entity on each read)."""
    if geometry is not None:
        return {i for i, g in enumerate(geometry) if is_helper(g)}
    try:
        key, counts = sketch.FullName, (sketch.GeometryCount, sketch.ConstraintCount)
    except Exception:
        key, counts = None, None
    hit = _IDS.get(key)
    if hit is not None and hit[0] == counts:
        return hit[1]
    ids = {i for i, g in enumerate(sketch.Geometry) if is_helper(g)}
    if key is not None:
        if len(_IDS) > 64:
            _IDS.clear()
        _IDS[key] = (counts, ids)
    return ids


def _tagged(g, kind, needs):
    e = Part.GeometryStringExtension("%s:%d" % (kind, needs))
    e.Name = TAG
    g.setExtension(e)
    try:
        import SketcherGui
        v = SketcherGui.ViewProviderSketchGeometryExtension()
        v.VisualLayerId = HIDDEN_LAYER
        g.setExtension(v)
    except Exception as err:            # no GUI: tagged, not hidden
        _log("layer", err)
    return g


def add_helper(sketch, g, kind, needs):
    """Add g as a hidden construction helper of kind held by needs relations; returns its id."""
    watch()
    return sketch.addGeometry(_tagged(g, kind, needs), True)


HIDE_TOOL_RELATIONS = "FwHideToolRelations"     # Mod/Sketcher/General bool, default on


def hide_tool_relations_on():
    """(on by default) The relations a Slot or a Sketch Fillet makes for its own shape are kept but not
    drawn, as SolidWorks: a slot shows only its centreline's Horizontal (FINDINGS shot 43c, read 02 G8/G9/G25),
    a fillet only its two Tangent glyphs (read 02 F1). False = all drawn, as before."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/Sketcher/General").GetBool(HIDE_TOOL_RELATIONS, True)
    except Exception:
        return True


def hide_tool_relations(sketch, since, keep=None):
    """Put the relations from index since on into virtual space (kept, solved, not drawn), except those
    keep(constraint) says to show."""
    if not hide_tool_relations_on():
        return
    try:
        cons = sketch.Constraints
        ids = [i for i in range(since, len(cons)) if keep is None or not keep(cons[i])]
        if ids:
            sketch.setVirtualSpace(ids, True)
    except Exception as err:
        _log("hide tool relations", err)


def _hide_relations(sketch, indices):
    try:
        sketch.setVirtualSpace(list(indices), True)
    except Exception as err:
        _log("virtual space", err)


def _clean(sketch):
    try:
        sketch.solve()
        return not list(sketch.RedundantConstraints) and not list(sketch.ConflictingConstraints) \
            and not list(getattr(sketch, "MalformedConstraints", []) or [])
    except Exception:
        return False


# --- arc midpoint ------------------------------------------------------------------------------
def at_arc_midpoint(sketch, geo, pos, arc, tol=1e-7):
    """True when point (geo, pos) sits on the middle of circular arc arc."""
    try:
        a = sketch.Geometry[arc]
        if type(a) is not Part.ArcOfCircle:
            return False
        m = a.value((a.FirstParameter + a.LastParameter) / 2)
        p = sketch.getPoint(geo, pos)
        return (p - m).Length <= tol * (1.0 + a.Radius + a.Center.Length)
    except Exception:
        return False


def lock_arc_midpoint(sketch, geo, pos, arc, on_edge=None):
    """Hold point (geo, pos), already On edge of arc (constraint on_edge, found when None), at the
    arc's middle. Returns the helper id, or None when it would over-define the sketch (left as it was)."""
    C = Sketcher.Constraint
    if on_edge is None:
        on_edge = next((i for i, c in enumerate(sketch.Constraints) if c.Type == "PointOnObject" and c.First == geo
                        and int(c.FirstPos) == pos and c.Second == arc), None)
        if on_edge is None:
            return None
    a = sketch.Geometry[arc]
    p = sketch.getPoint(geo, pos)
    r = (p - sketch.getPoint(arc, I.START)).Length
    if r <= 1e-9:
        return None
    n0, g0 = len(sketch.Constraints), sketch.GeometryCount
    h = add_helper(sketch, Part.Circle(p, App.Vector(0, 0, 1), r), "arcmid", 3)
    sketch.addConstraint([C("Coincident", h, I.MID, geo, pos),
                          C("PointOnObject", arc, I.START, h), C("PointOnObject", arc, I.END, h)])
    if not _clean(sketch):
        sketch.delGeometry(h)       # its relations go with it
        sketch.solve()
        return None
    names = {c.Name for c in sketch.Constraints}
    k = 0
    while any(nm.startswith("%s%d_" % (MIDPOINT_GROUP, k)) for nm in names):
        k += 1
    for j, i in enumerate([on_edge] + list(range(n0, len(sketch.Constraints)))):
        try:
            sketch.renameConstraint(i, "%s%d_%d" % (MIDPOINT_GROUP, k, j))
        except Exception as err:
            _log("name", err)
    _hide_relations(sketch, range(n0, len(sketch.Constraints)))
    return h


def lock_new_arc_midpoints(sketch, suggestions, geo, pos, first_new):
    """After a tool's automatic relations on point (geo, pos): an On edge relation (added from
    index first_new) onto a circular arc whose middle the point sits on becomes SolidWorks' Midpoint.
    Not when the point is also held level with the arc's centre (a quadrant: already exact)."""
    if any(s.type in ("Horizontal", "Vertical") and s.pos == I.MID for s in suggestions):
        return
    for i in range(first_new, len(sketch.Constraints)):
        c = sketch.Constraints[i]
        if c.Type == "PointOnObject" and c.First == geo and int(c.FirstPos) == pos and c.Second >= 0 \
                and at_arc_midpoint(sketch, geo, pos, c.Second):
            lock_arc_midpoint(sketch, geo, pos, c.Second, i)
            return


# --- midpoint line ------------------------------------------------------------------------------
MIDLINE_GROUPS = ("FWMidLnC_", "FWMidLnM_")     # one Coincident / Midpoint row in the relations lists


def lock_line_middle(sketch, line, middle, suggestions, add_relations):
    """Midpoint Line whose middle was placed on a curve, a line's midpoint or a quadrant: the centre
    of a hidden circle held at the line's middle (Symmetric about its ends) takes the relations the middle
    snapped to, listed as one Coincident (Midpoint on a line's midpoint) row. Returns the helper id,
    or None when nothing held or the sketch would be over-defined (left as it was)."""
    C = Sketcher.Constraint
    a, b = sketch.getPoint(line, I.START), sketch.getPoint(line, I.END)
    r = (b - a).Length / 2.0
    if r <= 1e-9:
        return None
    n0 = len(sketch.Constraints)
    # a hidden circle through the line's ends, centred on its middle (a sketch Point loses its
    # tag when added): its centre is the line's midpoint
    h = add_helper(sketch, Part.Circle((a + b) * 0.5, App.Vector(0, 0, 1), r), "midline", 3)
    sketch.addConstraint([C("Symmetric", line, I.START, line, I.END, h, I.MID), C("PointOnObject", line, I.START, h)])
    try:
        add_relations(list(suggestions), h)
    except Exception as err:
        _log("midline relations", err)
    if len(sketch.Constraints) - n0 < 3 or not _clean(sketch):
        sketch.delGeometry(h)       # its relations go with it
        sketch.solve()
        return None
    prefix = MIDLINE_GROUPS[1] if any(s.type == "Symmetric" for s in suggestions) else MIDLINE_GROUPS[0]
    names = {c.Name for c in sketch.Constraints}
    k = 0
    while any(nm.startswith("%s%d_" % (prefix, k)) for nm in names):
        k += 1
    for j, i in enumerate(range(n0, len(sketch.Constraints))):
        try:
            sketch.renameConstraint(i, "%s%d_%d" % (prefix, k, j))
        except Exception as err:
            _log("name", err)
    _hide_relations(sketch, range(n0, len(sketch.Constraints)))
    return h


# --- arc slot ----------------------------------------------------------------------------------
def slot_centre_line(sketch, centre, cap):
    """A hidden line from point centre (geo, pos) to cap's centre, held by two Coincidents.
    Returns its id and the relations added (to hide once the centre arc is on it)."""
    C = Sketcher.Constraint
    a, b = sketch.getPoint(*centre), sketch.getPoint(cap, I.MID)
    if (a - b).Length <= 1e-9:
        return None, []
    n0 = len(sketch.Constraints)
    h = add_helper(sketch, Part.LineSegment(a, b), "arcslot", 3)
    sketch.addConstraint([C("Coincident", h, I.START, centre[0], centre[1]), C("Coincident", h, I.END, cap, I.MID)])
    return h, list(range(n0, len(sketch.Constraints)))


def hide_helper_relations(sketch, h):
    _hide_relations(sketch, [i for i, c in enumerate(sketch.Constraints) if h in (c.First, c.Second, c.Third)])


# --- moved, copied, mirrored and patterned with their owner ------------------------------------
def with_helpers(sketch, entities):
    """entities plus the hidden helpers that belong to them (reviewer 11-19): a helper whose relations
    reach only entities (the arc slot's centre line) moves and is copied with them, or Move dropped it
    and loosened the slot, and a copy came without one. A helper that also reaches the rest of the
    sketch (a Midpoint Line's middle on a curve) stays: that relation is to an entity not picked."""
    ents = set(int(g) for g in entities)
    out = list(entities)
    try:
        hs = helper_ids(sketch, sketch.Geometry)
    except Exception:
        return out
    if not hs:
        return out
    cons = sketch.Constraints
    for h in sorted(hs):
        if h in ents:
            continue
        refs = set()
        for c in cons:
            r = [x for x in (c.First, c.Second, c.Third) if x is not None and x > -2000]
            if h in r:
                refs |= {x for x in r if x != h}
        if refs & ents and refs <= ents:
            out.append(h)
    return out


def hide_new(sketch, first_geo):
    """Hides the relations of the helpers from first_geo on (copies), as their originals' are."""
    try:
        for h in sorted(helper_ids(sketch, sketch.Geometry)):
            if h >= first_geo:
                hide_helper_relations(sketch, h)
    except Exception as err:
        _log("hide new", err)


# --- the relations lists -----------------------------------------------------------------------
def refers_to_helper(sketch, c, helpers=None):
    hs = helper_ids(sketch) if helpers is None else helpers
    return bool(hs) and any(g in hs for g in (c.First, c.Second, c.Third) if g is not None and g >= 0)


# --- deleted with their owner ------------------------------------------------------------------
def orphans(sketch):
    """Helpers held by fewer relations than they need (their owner was deleted)."""
    helpers = {}
    for i, g in enumerate(sketch.Geometry):
        tag = tag_of(g)
        if tag is not None:
            helpers[i] = tag
    if not helpers:
        return []
    # Sketcher copies every constraint on each property read. Count each
    # relation once per helper, even if it mentions two ends of the same line.
    if len(helpers) == 1:
        # The common single-helper case needs no index.
        i, (kind, needs) = next(iter(helpers.items()))
        if kind != "ellsize":
            for c in sketch.Constraints:
                if i in (c.First, c.Second, c.Third):
                    needs -= 1
                    if needs <= 0:
                        return []
            return [i] if needs > 0 else []
    held = {}
    aligned = set()
    for c in sketch.Constraints:
        if c.Type == "InternalAlignment":
            aligned.add(c.First)
        for i in {c.First, c.Second, c.Third}:
            if i in helpers:
                held[i] = held.get(i, 0) + 1
    facades = None
    out = []
    for i, (kind, needs) in helpers.items():
        if kind == "ellsize":
            # Removing just the dimension is a constraints-only undo step.
            # Keep its internal axis so Undo can put the size back on it.
            # On owner deletion Sketcher drops the alignment but retains
            # the internal type, even if the size is still present.
            if i not in aligned:
                if facades is None:
                    facades = sketch.GeometryFacadeList
                if facades[i].InternalType in ("EllipseMajorDiameter", "EllipseMinorDiameter"):
                    out.append(i)
        elif held.get(i, 0) < needs:
            out.append(i)
    return out


def prune(sketch):
    """Delete orphaned helpers. Outside any undo step: Undo of the delete that orphaned them puts
    back the sketch as it was, helpers included."""
    out = []
    try:
        for _pass in range(8):      # a helper gone can leave the next one of its relation short
            stale = _stale_curvature(sketch)
            if stale:
                sketch.delConstraints(stale)
            gone = orphans(sketch)
            if gone:
                sketch.delGeometries(sorted(gone))
                out += gone
            if not stale and not gone:
                break
        if out:
            sketch.solve()
        return out
    except Exception as err:
        _log("prune", err)
        return out


CURVATURE_GROUP = "FWEqCurv_"       # fwsketch/eqcurv.py: Equal Curvature, the Tangent plus its helpers' relations


def _stale_curvature(sketch):
    """The relations of an Equal Curvature whose tangency is gone (the line or arc deleted)."""
    found = {}
    for i, c in enumerate(sketch.Constraints):
        if c.Name.startswith(CURVATURE_GROUP):
            found.setdefault(c.Name.rsplit("_", 1)[0], []).append((i, c.Type))
    out = []
    for members in found.values():
        if not any(t == "Tangent" for _i, t in members):
            out += [i for i, _t in members]
    return sorted(out)


_COUNTS = {}        # sketch full name: (geometry count, constraint count) last seen
_HAS = {}           # sketch full name: True once it had a helper


class _Watch:
    def slotChangedObject(self, obj, prop):
        if prop not in ("Constraints", "Geometry"):
            return
        try:
            if obj.TypeId != "Sketcher::SketchObject":
                return
            key = obj.FullName
            now = (obj.GeometryCount, obj.ConstraintCount)
        except Exception:
            return
        last = _COUNTS.get(key)
        _COUNTS[key] = now
        if last is None or (now[0] >= last[0] and now[1] >= last[1]):
            return          # nothing deleted
        if not _HAS.get(key):
            try:
                if not helper_ids(obj):
                    return
            except Exception:
                return
            _HAS[key] = True
        QtCore.QTimer.singleShot(0, lambda o=obj: _later(o))

    def slotDeletedDocument(self, doc):
        for k in [k for k in _COUNTS if k.startswith(doc.Name + "#")]:
            _COUNTS.pop(k, None)
            _HAS.pop(k, None)


def _later(obj):
    from .. import teardown
    if teardown.closing() or not teardown.alive(obj):
        return
    try:
        if App.getActiveTransaction():
            QtCore.QTimer.singleShot(50, lambda: _later(obj))       # still inside an undo step
            return
    except Exception:
        pass
    if prune(obj):
        try:
            _COUNTS[obj.FullName] = (obj.GeometryCount, obj.ConstraintCount)
        except Exception:
            pass


_WATCH = []


def watch():
    if not _WATCH:
        _WATCH.append(_Watch())
        App.addDocumentObserver(_WATCH[0])
