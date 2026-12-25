# SPDX-License-Identifier: LGPL-2.1-or-later
"""A boss or cut that cannot be right is calculated a second time.

OpenCascade now and then loses a part of the model: a round cut that almost touches the rim of a fillet leaves an empty
part, a boss across a thread takes the rod away, a cut does nothing. The feature reads as valid all the same. Which
tolerance goes wrong depends on the case: some need FreeCAD's automatic one (autoslack), some none.

Right after a boss or cut was built, before anything that uses it, the volumes are compared: a cut cannot take away more
than its own shape, nor add anything; a boss cannot take anything away, nor add more than its own shape, nor less than
what lies outside the part's box. That takes some milliseconds. Only when it does not add up, or when nothing changed at
all, importcheck.verdict looks at the faces, and beside a broken solid (a modelled thread) raywitness looks at the meshes.
When that finds a fault, the feature is built again with another tolerance, and the best one stays: none, the automatic
one, and last one and two thousandths of a millimetre, for edges that lie closer together than that. So is one that turns a
sound part into a broken solid, away from threads: a cut across a pocket's rounded rim can. When all are wrong, the feature
has the red mark and a row in What's Wrong, and OK keeps its page open and says why, as on an imported body.

A tolerance someone typed is left alone. Switch (Mod/FreeWorks): SecondTry. FW_SECOND_TRY=0 for tests.
"""

import hashlib
import os

import FreeCAD as App

from . import autoslack, copiesagain, importcheck, raywitness, touchingcontours

TEXT = "FreeCAD could not calculate this feature: the result is missing a part of the model, or has material where there " \
       "should be none. Change its size or position a little."
EMPTY = "This feature leaves nothing of the part. Change its size or position."
BROKEN = "FreeCAD could not calculate this feature cleanly: it leaves a broken solid with a wrong volume, and later features " \
         "can fail on it. Change its size or position a little."
WRONG, FAULTY, ODD, RIGHT = range(4)        # how good a result is
SIDES = "XMin", "YMin", "ZMin", "XMax", "YMax", "ZMax"
SMALL = 1e-5                                # a boss or cut below this share of the part is small beside it
CLEAR = 0.1                                 # mm, between the boss or cut and a free-form face
WIDE = 0.00101, 0.00203                     # mm. Not values someone types: the next rebuild starts with the automatic one again

_busy = set()
_merged = {}                                # (document, feature) -> what was as broken without Refine
_tried = {}         # (document, feature) -> (sizes, the tolerance that was best for them)
_known = {}         # (document, feature) -> _Shape, what was found out about its shape; (document, feature, "tool") -> the boss's or cut's own
_right = {}         # (document, feature) -> its tolerance, the part before, the boss or cut and itself when it was right
_seen = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level)."""
    if site not in _seen:
        _seen.add(site)
        App.Console.PrintLog("FreeCAD secondtry %s: %s\n" % (site, err))


def on():
    if os.environ.get("FW_SECOND_TRY") == "0":
        return False
    return App.ParamGet(autoslack.PARAMS).GetBool("SecondTry", True)


def _key(obj):
    return obj.Document.Name, obj.Name


class _Shape(object):
    """What was found out about a shape, each thing once. FreeCAD names every corner, edge and face that it hands out, which
    takes longer than anything else here in a part with some hundred faces."""

    def __init__(self, shape):
        self.shape = shape
        self._volume = self._looks = self._free = self._sound = None
        self.exact = False          # its volume comes from the one before and the faces that changed
        self.changed = False        # the feature that it belongs to is not as it was at the last rebuild

    def volume(self):
        if self._volume is None:
            self._volume = float(self.shape.Volume) if self.shape.Solids else 0.0
        return self._volume

    def sound(self):
        if self._sound is None:
            self._sound = importcheck.sound(self.shape)
        return self._sound

    def size(self):
        """The volume of a boss or cut, which FreeCAD can turn inside out."""
        if self._volume is None:
            self._volume = abs(float(self.shape.Volume))
        return self._volume

    def take_as_sound(self):
        if self._sound is None:
            self._sound = True

    def looks(self):
        """What tells one shape from another."""
        if self._looks is None:
            self._looks = _looks(self.shape)
        return self._looks

    def sums(self):
        """Its volume, room and number of faces and edges."""
        box = self.shape.BoundBox
        return (self._volume or 0.0,) + tuple(getattr(box, side) for side in SIDES), \
            (self.shape.countElement("Face"), self.shape.countElement("Edge"))

    def free(self, *made_of):
        """The boxes of its threads and other free-form faces: FreeCAD's volume can be wrong when a solid with some is broken.
        made_of: the part before and the boss or cut; all faces come from them."""
        if self._free is None:
            self._free = [box for s in made_of for box in s.free()] if made_of else _free(self.shape)
        return self._free

    def winding(self):
        return bool(self.free())

    def clear_of(self, other):
        """No free-form face of it comes near the other shape."""
        box = other.shape.BoundBox
        box.enlarge(CLEAR)
        return not any(box.intersect(face) for face in self.free())


def _of(obj):
    """The _Shape of an object as it is now."""
    shape, row = obj.Shape, _known.get(_key(obj))
    if row is None or shape.isNull() or row.shape.isNull() or not row.shape.isSame(shape):
        row = _known[_key(obj)] = _Shape(shape)
    return row


def _looks(shape):
    return hashlib.md5(shape.exportBrepToString().encode()).digest() if not shape.isNull() else b""


def _free(shape):
    return [f.BoundBox for f in shape.Faces if f.Surface.TypeId == "Part::GeomBSplineSurface"]


def _winding(shape):
    """Threads or other free-form faces are in it."""
    return bool(_free(shape))


def _room(face):
    box = face.BoundBox
    return tuple(round(getattr(box, side), 6) for side in SIDES)


def _from(before, after):
    """The volume of the part after, from that of the part before and the faces that came and went; FreeCAD takes most of a
    second for that of a thread. None when a free-form face is not the same one any more."""
    gone, new = {}, []
    for face in before.shape.Faces:
        gone.setdefault(_room(face), []).append(face)
    for face in after.shape.Faces:
        same = [f for f in gone.get(_room(face), ()) if f.isPartner(face) and f.Orientation == face.Orientation]
        if same:
            gone[_room(face)].remove(same[0])
        else:
            new.append(face)
    gone = [face for faces in gone.values() for face in faces]
    if any(face.Surface.TypeId == "Part::GeomBSplineSurface" for face in gone + new):
        return None
    if not gone and not new:
        return before.volume()
    import Part         # the new faces with the ones that went, turned round, close the room between the two parts
    return before.volume() + Part.makeCompound(new + [face.reversed() for face in gone]).Volume


def noise(before, after, size):
    """How far the volumes of the part before and after can be off. size: the volume of the bosses and cuts between them.
    When those are small beside the part, only the faces that changed are measured: the volume of all of it is not exact
    enough to tell a cut engraved in a big plate from none."""
    small = size < SMALL * before.volume()
    if after._volume is None and not after.shape.isNull() and after.shape.Solids and small:
        after._volume = _from(before, after)
        after.exact = after._volume is not None
    return (1e-9 if small and after.exact else 1e-6) * before.volume()


def _tool(obj):
    """The _Shape of a boss or cut, where it stands in the part."""
    import Part
    key, raw = _key(obj) + ("tool",), obj.AddSubShape
    row = _known.get(key)
    if row is None or not row.raw.isSame(raw) or row.place != obj.Placement:
        shape = Part.Shape(raw)         # the same shape, not a copy
        shape.Placement = obj.Placement.multiply(shape.Placement)
        row = _known[key] = _Shape(shape)
        row.raw, row.place = raw, obj.Placement
    return row


def _shared(obj):
    """The volume of the room that the part before and the boss or cut have in common, at most: that of their boxes."""
    one, two = obj.BaseFeature.Shape.BoundBox, _tool(obj).shape.BoundBox
    if not one.intersect(two):
        return 0.0
    box = one.intersected(two)
    return box.XLength * box.YLength * box.ZLength


def doubt(obj):
    """"" when the volumes add up, "same" when nothing changed, "no" when they cannot be right."""
    before, after = _of(obj.BaseFeature).volume(), obj.Shape
    if before <= 0.0:
        return ""
    if after.isNull() or not after.Solids:
        return "no"
    row, tool = _of(obj), _tool(obj)
    if row._volume is None and _of(obj.BaseFeature).free() and not tool.free() and _of(obj.BaseFeature).clear_of(tool):
        row._volume = _from(_of(obj.BaseFeature), row)
    size = tool.size()
    near = 1e-3 * min(size, before) + noise(_of(obj.BaseFeature), row, size)
    now = row.volume()
    adds = importcheck._kind(obj) == "add"
    more = now - before if adds else before - now
    if abs(more - size) > near:         # (else all of it is new, or gone: no need to ask how much of it is in the part)
        shared = _shared(obj)
        least, most = (size - shared, size) if adds else (0.0, min(size, shared))
        if not max(least, 0.0) - near <= more <= most + near:
            return "no"
    return "same" if abs(more) <= near else ""


def _broken(obj):
    """The part before the feature or after it is a broken solid."""
    return not _of(obj).sound() or not _of(obj.BaseFeature).sound()


def _plain(obj, before, tool, after):
    """Volumes that add up are enough: there are no free-form faces, or the boss or cut stays clear of them in a sound part."""
    if not after.free(before, tool):
        return True
    if not tool.free() and before.clear_of(tool) and before.sound():
        after.take_as_sound()
        return True
    return not _broken(obj)


def judge(obj, unsure):
    """(how good the result is, why it is wrong or None)"""
    if "Invalid" in obj.State or obj.Shape.isNull():
        return WRONG, EMPTY
    whole = _of(obj).sound()
    if _broken(obj):
        right = raywitness.says(obj.BaseFeature.Shape, importcheck._tool(obj), obj.Shape, importcheck._kind(obj) == "add")
        if right is not None:       # verdict asks FreeCAD what is inside, and on a broken solid the answer is often wrong
            return (RIGHT if whole else FAULTY, None) if right else (WRONG, TEXT)
    found = importcheck.verdict(obj)
    if found and found[0] != "faulty":
        return WRONG, EMPTY if found[0] == "gone" else TEXT
    if found or not whole:
        return FAULTY, None
    return (ODD if unsure == "no" else RIGHT), None


def _measure(shape):
    box = shape.BoundBox
    return tuple(round(v, 7) for v in (shape.Volume, box.XMin, box.YMin, box.ZMin, box.XMax, box.YMax, box.ZMax))


def _as_it_was(before, tool, after, was):
    """Whether the part before, the boss or cut and the result look as they did when it was right."""
    if was is None or tool.looks() != was[2].looks():
        return False
    if before is not was[1] and (before.changed or before.looks() != was[1].looks()):
        return False
    return after.looks() == was[3].looks()


def near_by(mine, his):
    """Two rows of numbers are the same but for the last digits."""
    return len(mine) == len(his) and all(abs(a - b) <= 1e-9 * (1.0 + abs(a)) for a, b in zip(mine, his))


def _alike(rows, was):
    """The same as _as_it_was, when only the last digits of some numbers differ: a sketch is not solved to the last one."""
    for row, old in zip(rows, was):
        if row is not old:
            (mine, count), (his, his_count) = row.sums(), old.sums()
            if count != his_count or not near_by(mine, his):
                return False
    return True


def _unmerged(obj, before):
    """Builds a broken boss or cut on a sound part once more without merging its faces (Refine). In a part with a
    modelled thread the merge itself can break the wall of a round cut that came out right. True when that helped: then
    Refine stays off, so that the faces keep their names at the next size too."""
    if not getattr(obj, "Refine", False) or not before.sound() or importcheck.body_of(obj) is not None:
        return False
    key, sizes = _key(obj), (_measure(obj.BaseFeature.Shape), _measure(obj.AddSubShape))
    if _merged.get(key) == sizes:
        return False                # looked at before: no better without
    ours = key not in _busy
    _busy.add(key)
    try:
        obj.Refine = False
        obj.recompute()
        if "Invalid" not in obj.State and judge(obj, doubt(obj))[0] == RIGHT and _of(obj).sound():
            _merged.pop(key, None)
            App.Console.PrintLog("FreeCAD: %s: built again without merging its faces\n" % obj.Label)
            return True
        _merged[key] = sizes
        obj.Refine = True
        obj.recompute()
        return False
    finally:
        obj.purgeTouched()
        if ours:
            _busy.discard(key)


def look(obj):
    """Looks at a boss or cut that was just built, and builds it again when it is wrong. Returns why it still is, or None."""
    before, tool, after = _of(obj.BaseFeature), _tool(obj), _of(obj)
    was = _right.get(_key(obj))
    if was is not None and was[0] == obj.FuzzyTolerance and _as_it_was(before, tool, after, was):
        was[3].shape, _known[_key(obj)] = after.shape, was[3]       # built again as it was
        was[3].changed = False
        return None
    after.changed = True
    looks = obj.FuzzyTolerance, before, tool, after
    unsure = doubt(obj)
    if (unsure or after.free(before, tool)) and was is not None and was[0] == obj.FuzzyTolerance and _alike(looks[1:], was[1:]) \
            or not unsure and _plain(obj, before, tool, after):
        _right[_key(obj)] = looks
        return None
    good, why = judge(obj, unsure)
    if good == RIGHT:
        _right[_key(obj)] = looks
    first = best = last = obj.FuzzyTolerance
    tries = (autoslack.NONE, autoslack.AUTO) + WIDE
    # the right shape in a broken solid: no tolerance mends the part before, nor a thread
    plain = not tool.free() and before.clear_of(tool) and before.sound()
    if good == RIGHT:
        return why
    if good == FAULTY and before.free() and _unmerged(obj, before):
        return None                 # with a thread in the part the merge is the likely cause, and it takes one try
    if good == FAULTY and not plain or first not in tries:
        return why
    sizes = first, _measure(obj.BaseFeature.Shape), _measure(obj.AddSubShape)
    if _tried.get(_key(obj), (None,))[0] == sizes:
        tries = (_tried[_key(obj)][1],)
    _busy.add(_key(obj))
    try:
        for value in tries:
            if value == first:
                continue
            obj.FuzzyTolerance = last = value
            obj.recompute()
            better, words = judge(obj, doubt(obj)) if "Invalid" not in obj.State else (WRONG, why)
            if better > good:
                good, why, best = better, words, value
            if good == RIGHT:
                break
        if last != best:
            obj.FuzzyTolerance = best
            obj.recompute()
        if best != first:
            App.Console.PrintLog("FreeCAD: %s: built again with tolerance %g\n" % (obj.Label, best))
        obj.purgeTouched()
        _tried[_key(obj)] = sizes, best
        if good == FAULTY and plain and not before.free() and _unmerged(obj, before):
            return None
        if good == FAULTY and plain and doubt(obj) == "no":
            why = BROKEN
    finally:
        _busy.discard(_key(obj))
    return why


def _ours(obj):
    """A plain boss or cut that starts from something."""
    if not obj.TypeId.startswith(importcheck.ADDS + importcheck.CUTS) or getattr(obj, "Suppressed", False):
        return False
    base, tool = getattr(obj, "BaseFeature", None), getattr(obj, "AddSubShape", None)
    return base is not None and tool is not None and not base.Shape.isNull() and not tool.isNull()


def _half_done(obj):
    """Built for the way to its result only (a draft, or up to a face): the last one is looked at."""
    from . import uptoends
    return importcheck._half_done(obj) or uptoends.busy(obj)


class _Observer(object):
    def slotBeforeRecomputeDocument(self, doc):
        try:
            if not autoslack._busy(doc) and doc.isTouched():
                for obj in doc.findObjects("PartDesign::Feature"):
                    if getattr(obj, "FuzzyTolerance", None) in WIDE:
                        autoslack._set(obj, autoslack.AUTO)
        except Exception as err:
            _fw_log("before", err)

    def slotRecomputedObject(self, obj):
        try:
            if not obj.TypeId.startswith("PartDesign::") or _key(obj) in _busy or autoslack._busy(obj.Document):
                return
            why = None
            if "Invalid" not in obj.State and _ours(obj):
                if not on() or _half_done(obj):
                    return
                importcheck._sounds = []
                try:
                    why = look(obj)
                finally:
                    importcheck._sounds = None
            elif "Invalid" not in obj.State and on() and not copiesagain.look(obj, _of):
                why = TEXT
            if "Invalid" not in obj.State:
                why = touchingcontours.look(obj) or why
            if importcheck.body_of(obj) is None:        # importcheck marks what is built on an imported body
                touching = why == touchingcontours.TEXT
                if importcheck._mark(obj, why and ("lost", why), touching) and touching:
                    touchingcontours.announce(obj)
        except Exception as err:
            _fw_log("rebuilt", err)

    def slotDeletedDocument(self, doc):
        touchingcontours.forget(doc)
        for table in (_known, _tried, _right, _merged, copiesagain.idle):
            for key in [k for k in table if k[0] == doc.Name]:
                del table[key]


def install():
    if not _observers:
        _observers.append(_Observer())
        App.addDocumentObserver(_observers[0])


_observers = []
