# SPDX-License-Identifier: LGPL-2.1-or-later
"""A large change of a size in one go. FreeCAD's solver takes it whole and can end in a shape that has every size but is
turned over in one place: solved, no message.

A Sketch Chamfer: its size is the distance from the corner that was cut off to the ends of the two lines, and that is met
on both sides of the corner. After a step of 8 to 30 mm a line can run past the corner, and the chamfer stands out of the
shape. mend(sketch) puts such an end back to its own side; holdstill uses it after every dimension that is set.

A line that points the other way: holdstill.set_datum watches for it when a dimension is typed or dragged. A size from
an equation, a configuration or a design table never comes by there, so settle(sketch, before) looks after both once the
part is rebuilt."""
import time

import FreeCAD as App

from . import facing, undoside

FAR = 1e-6          # mm past the corner before it counts

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def chamfers(sketch):
    """[(corner point, [(line, end), (line, end)])] the corners a chamfer has cut off: a point on two lines, with a
    distance to the end of one of them at least, and a line between those two ends."""
    on, near, joined = {}, set(), {}
    constraints = sketch.Constraints
    for c in constraints:
        if c.Type == "PointOnObject" and c.First >= 0 and c.Second >= 0:
            on.setdefault(c.First, set()).add(c.Second)
    if not on:
        return []
    for c in constraints:
        a, b = (c.First, int(c.FirstPos)), (c.Second, int(c.SecondPos))
        if c.Type == "Distance" and a[1] and b[1]:
            near.update(((a[0], b), (b[0], a)))
        elif c.Type == "Coincident":
            joined.setdefault(a, set()).add(b)
            joined.setdefault(b, set()).add(a)
    found = []
    for corner, lines in on.items():
        if len(lines) != 2:
            continue
        one, two = lines
        for a in ((one, 1), (one, 2)):
            for g, pos in joined.get(a, ()):
                for b in joined.get((g, 3 - pos), ()) if pos in (1, 2) else ():
                    if b[0] == two and ((corner, a) in near or (corner, b) in near):
                        found.append((corner, [a, b]))
    return [f for f in found if type(sketch.Geometry[f[0]]).__name__ == "Point"] if found else []


def _short(geometry, corner, end):
    """How far this end of the line is short of the corner; below zero when the line runs past it."""
    line, p = geometry[end[0]], geometry[corner]
    if type(line).__name__ != "LineSegment":
        return 0.0
    here, there = (line.StartPoint, line.EndPoint) if end[1] == 1 else (line.EndPoint, line.StartPoint)
    way = there - here
    return (here - App.Vector(p.X, p.Y, p.Z)).dot(way) / way.Length if way.Length > 1e-7 else 0.0


def mend(sketch, before=None):
    """Puts the ends of lines that run past the corner of their chamfer back to their own side, everything else as it
    is. True when the sketch changed. before: the geometry earlier on; what was past the corner then stays."""
    from .. import geomkeep
    from . import cutsize
    found = chamfers(sketch)
    if not found:
        return False
    geometry = geomkeep.read(sketch)
    if before is not None and len(before) != len(geometry):
        before = None
    past = [(corner, end) for corner, ends in found for end in ends if _short(geometry, corner, end) < -FAR
            and (before is None or _short(before, corner, end) > FAR)]
    if not past:
        return False
    try:
        moves = {end: sketch.getPoint(corner, 1) * 2 - sketch.getPoint(*end) for corner, end in past}
        cutsize._spread(sketch, geometry, cutsize._ties(sketch.Constraints), moves)
        for (g, pos), p in moves.items():
            curve = geometry[g]
            if type(curve).__name__ == "LineSegment" and pos in (1, 2):
                setattr(curve, "StartPoint" if pos == 1 else "EndPoint", p)
            elif type(curve).__name__ == "Point":
                curve.X, curve.Y = p.x, p.y
            else:
                return False
        if any(_short(geometry, corner, end) < FAR for corner, end in past):
            return False
    except cutsize._Cut:
        return False
    was = geomkeep.read(sketch)
    sketch.Geometry = geometry
    if sketch.solve() == 0 and all((sketch.getPoint(*at) - p).Length < 1e-5 for at, p in moves.items()):
        return True
    sketch.Geometry = was           # something else holds it there
    sketch.solve()
    return False


def _stepped(sketch, before, late):
    """The new sizes again, this time in small steps from the shape there was before, as a dragged arrow would take
    them. True when the sketch then has them all with nothing turned over; when not, it is as FreeCAD left it."""
    from .. import geomkeep
    from . import holdstill
    after = geomkeep.read(sketch)
    sketch.Geometry = before
    todo = holdstill.unmet(sketch)          # what changed: [(dimension, its new value, what the shape has)]
    if todo and not any(want * there < 0 for _i, want, there in todo):      # a new sign is meant to turn the line
        for steps in (8, 40):
            sketch.Geometry = before
            try:
                for k in range(1, steps + 1):
                    for i, want, there in todo:
                        sketch.setDatum(i, want if k == steps else there + (want - there) * k / steps)
                    if time.monotonic() > late:
                        break
                else:
                    mend(sketch, before)
                    if holdstill._sound(sketch) and not holdstill._turned(before, sketch.Geometry):
                        return True
            except Exception as err:
                _fw_log("fwsketch/bigstep.py:step", err)
    sketch.Geometry = after
    for i, want, _there in todo:
        if sketch.Constraints[i].Value != want:
            sketch.setDatum(i, want)
    sketch.Geometry = after
    sketch.solve()
    return False


def settle(sketch, before):
    """After a rebuild with new sizes: chamfers on their own side again, and no line turned round that was not before.
    True when the sketch changed."""
    from . import holdstill
    changed = mend(sketch, before)
    if len(before) == len(sketch.Geometry) and holdstill._turned(before, sketch.Geometry):
        changed = _stepped(sketch, before, time.monotonic() + 1.0) or changed
    return changed


def _other(before, after):
    """A line is somewhere else than before the rebuild."""
    return len(before) != len(after) or any(
        (a.StartPoint - b.StartPoint).Length > FAR or (a.EndPoint - b.EndPoint).Length > FAR
        for a, b in zip(before, after) if type(a).__name__ == type(b).__name__ == "LineSegment")


class _Observer:
    """A size from an equation, a configuration or a design table comes into a sketch while the part is rebuilt, and
    FreeCAD's solver takes the whole change at once. Looks at the sketch right after, before the features on it are
    rebuilt."""

    def __init__(self):
        self.before, self.busy = {}, False
        self.outside = {}           # sketch -> (its geometry, its outside edges) before the rebuild moves these (farmove)
        self.placed = {}            # sketch or plane on a face -> (its placement, attachment offset) before the rebuild (facing)
        self.placing = set()        # those whose attachment was changed since the last rebuild: that is meant
        self.stepped = set()        # (document, sketch) whose attachment an Undo, Redo or Cancel brought back, until it is rebuilt
        self.saved = {}             # document -> {attached sketch or plane: its placement in the file}, until that is looked at (facing)
        self.moved = {}             # sketch -> its geometry at the last rebuild, once that has changed (inline.straighten)

    def slotBeforeChangeObject(self, obj, prop):
        if prop == "ExternalGeo":
            self._before_outside(obj)
        elif prop == "Placement":
            self._before_placed(obj)
        if prop != "Geometry" or self.busy or getattr(obj, "TypeId", "") != "Sketcher::SketchObject":
            return
        try:
            key, doc = (obj.Document.Name, obj.Name), obj.Document
            if key not in self.moved and not (doc.Recomputing or doc.Transacting or doc.Restoring):
                self.moved[key] = obj.Geometry
        except Exception as err:
            _fw_log("fwsketch/bigstep.py:before", err)

    def _before_outside(self, sketch):
        try:
            key, doc = (sketch.Document.Name, sketch.Name), sketch.Document
            if self.busy or key in self.outside or not doc.Recomputing or doc.Transacting or doc.Restoring \
                    or not sketch.GeometryCount or len(sketch.ExternalGeo) < 3:
                return
            from .. import geomkeep
            self.outside[key] = geomkeep.read(sketch), sketch.ExternalGeo
        except Exception as err:
            _fw_log("fwsketch/bigstep.py:outside", err)

    def _before_placed(self, obj):
        try:
            key, doc = (obj.Document.Name, obj.Name), obj.Document
            if not self.busy and doc.Recomputing and not (doc.Transacting or doc.Restoring) and key not in self.placed \
                    and facing.attached(obj):
                self.placed[key] = obj.Placement, obj.AttachmentOffset
        except Exception as err:
            _fw_log("fwsketch/bigstep.py:placed", err)

    def _new_place(self, obj):
        doc = obj.Document
        if doc.Transacting:
            self.stepped.add((doc.Name, obj.Name))
        elif not (self.busy or doc.Recomputing or doc.Restoring):
            self.placing.add((doc.Name, obj.Name))

    def _opened(self, doc):
        """The file is open: FreeCAD may have turned sketches on slanted faces while it opened them."""
        if doc.Name not in self.saved or doc.Restoring:
            return
        saved, busy = self.saved.pop(doc.Name), self.busy
        self.busy = True
        try:
            facing.opened(doc, saved)
        except Exception as err:
            _fw_log("fwsketch/bigstep.py:opened", err)
        finally:
            self.busy = busy

    # FreeCAD makes a file active as the last step of opening it; one opened behind an assembly or a drawing isn't
    slotActivateDocument = slotBeforeRecomputeDocument = _opened

    def slotStartSaveDocument(self, doc, _path=""):
        self._opened(doc)

    def slotChangedObject(self, obj, prop):
        if prop == "Placement" and obj.Document.Restoring and hasattr(obj, "MapMode"):
            self.saved.setdefault(obj.Document.Name, {}).setdefault(obj.Name, obj.Placement)    # the first is the file's own
        if prop in ("AttachmentOffset", "AttachmentSupport", "MapMode", "MapReversed", "MapPathParameter"):
            self._new_place(obj)
        if self.busy or getattr(obj, "TypeId", "") != "Sketcher::SketchObject":
            return
        try:
            if obj.Document.Transacting:
                undoside.changed(obj, prop)
                return
            if prop != "Constraints":
                return
            key = (obj.Document.Name, obj.Name)
            if obj.Document.Recomputing and key not in self.before:
                from .. import geomkeep
                self.before[key] = geomkeep.read(obj)       # the new value is there, the shape is still the old one
        except Exception as err:
            _fw_log("fwsketch/bigstep.py:changed", err)

    def slotRecomputedObject(self, obj):
        if self.busy or not (self.moved or self.before or self.outside or self.placed):
            return
        key = (obj.Document.Name, obj.Name)
        placed, meant, stepped = self.placed.pop(key, None), key in self.placing, key in self.stepped
        self.placing.discard(key)
        self.stepped.discard(key)
        if placed and not meant and not (stepped and facing.elsewhere(obj, placed[0])):
            self._keep_facing(obj, *placed)
        moved, before, outside = self.moved.pop(key, None), self.before.pop(key, None), self.outside.pop(key, None)
        if not (moved or before or outside):
            return
        self.busy = True
        try:
            from . import farmove, inline
            changed = bool(outside) and farmove.follow(obj, *outside)
            changed = bool(before) and settle(obj, before) or changed
            # not when every line is where it was (a forced rebuild, a sketch that was only opened, a new name, Cancel): a file whose
            # later sketches know the two edges keeps them
            if (changed or any(was and _other(was, obj.Geometry) for was in (moved, before))) and inline.straighten(obj) or changed:
                obj.recompute()     # its outline, for the features that come next
        except Exception as err:
            _fw_log("fwsketch/bigstep.py:rebuilt", err)
        finally:
            self.busy = False

    def _keep_facing(self, obj, *placed):
        self.busy = True
        try:
            if facing.keep(obj, *placed):
                obj.recompute()
        except Exception as err:
            _fw_log("fwsketch/bigstep.py:facing", err)
        finally:
            self.busy = False

    def slotRecomputedDocument(self, doc):
        self.busy = True
        try:
            undoside.keep_loose(doc)
        except Exception as err:
            _fw_log("fwsketch/bigstep.py:loose", err)
        finally:
            self.busy = False
        for kept in (self.before, self.outside, self.placed):
            for key in [k for k in kept if k[0] == doc.Name]:
                del kept[key]
        self.stepped = {key for key in self.stepped if key[0] != doc.Name}

    def slotDeletedDocument(self, doc):
        self.saved.pop(doc.Name, None)
        for key in [k for k in self.moved if k[0] == doc.Name]:
            del self.moved[key]
        self.placing = {key for key in self.placing if key[0] != doc.Name}
        undoside.forget(doc)

    def slotUndoDocument(self, doc):
        undoside.done(doc)
        self.slotDeletedDocument(doc)   # the lines are as they were at a rebuild

    slotRedoDocument = slotAbortTransaction = slotUndoDocument


_observer = _Observer()


def install():
    App.addDocumentObserver(_observer)
