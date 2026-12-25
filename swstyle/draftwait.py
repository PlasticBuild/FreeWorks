# SPDX-License-Identifier: LGPL-2.1-or-later
"""A Draft of round walls that cross must not stop FreeCAD for good.

FreeCAD's Draft turns a round wall into a cone. Where two of these meet in a corner (two pockets that overlap, crossing slots) its
kernel looks for the line between them, and for about one in ten of such drafts it never finds an end: the window stands still,
and what wasn't saved is lost. It depends on the last digits: a ten-millionth of a degree more or less, and the same draft is
made at once. (Where one of the two was drafted by the same angle before, what comes out then is mostly broken: refused.)

So such a Draft is tried in a second, invisible FreeCAD first (aside.py). Only when that one stands still, the angle here gets the
other last digits. A Draft that finds no end with any of them is refused with a message.
Switch DraftWaitGuard (Mod/FreeWorks, on)."""
import FreeCAD as App
import Part

from . import aside

DRAFT = "PartDesign::Draft"
STEPS = 1e-7, -1e-7, 1e-6       # degrees
SMOOTH = 1e-2                   # radians: one wall runs on into the other
ROUND = ("Cylinder", "Cone")
REFUSED = "FreeCAD finds no end drafting these round walls together. Try another angle, or draft all of them in one Draft."

_observer = None
_running = set()        # the documents that are being rebuilt
_held = {}              # (document, draft) -> its direction of pull, while a wrong one keeps FreeCAD from trying
_told = set()           # (document, draft) that was refused
_better = {}            # what stood still -> the angle that didn't, or None
_FW_SEEN = set()


def _fw_log(site, err):
    if site not in _FW_SEEN:
        _FW_SEEN.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


def _on():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("DraftWaitGuard", True)


def _kind(face):
    try:
        return type(face.Surface).__name__
    except TypeError:       # a kind of surface that FreeCAD has no name for
        return ""


def crossing(shape, picked):
    """Two round walls meet in a corner that are both cones after the draft. FreeCAD drafts what runs on from the picked faces too."""
    walls, waiting, corners = {f.hashCode(): f for f in picked}, list(picked), []
    while waiting:
        face = waiting.pop()
        for edge in face.Edges:
            if edge.Degenerated:
                continue
            for other in shape.ancestorsOfType(edge, Part.Face):
                if other.isSame(face):
                    continue
                at = edge.valueAt(sum(edge.ParameterRange) / 2.0)
                turn = face.normalAt(*face.Surface.parameter(at)).getAngle(other.normalAt(*other.Surface.parameter(at)))
                if turn >= SMOOTH:
                    corners.append((face, other))
                elif other.hashCode() not in walls:
                    walls[other.hashCode()] = other
                    waiting.append(other)
    return any(_kind(face) in ROUND and (_kind(other) == "Cone" or _kind(other) == "Cylinder" and other.hashCode() in walls)
               for face, other in corners)


def _neutral(draft):
    """The neutral plane for the trial: the face's name when it is one of the part, else where it stands. None: not known."""
    link = draft.NeutralPlane
    if not link or draft.PullDirection:
        return None
    obj, subs = link
    name = (subs[0] if subs else "").split(".")[-1]
    if name.startswith("Face"):
        if obj is draft.Base[0]:
            return [name]
        surface = obj.Shape.getElement(name).Surface
        return [tuple(surface.Position), tuple(surface.Rotation.Q)]
    if name:
        return None
    place = obj.Placement
    return [tuple(place.Base), tuple(place.Rotation.Q)]


def safe(shape, faces, neutral, angle, back):
    """The angle with which FreeCAD's Draft comes to an end: this one, or other last digits, or None when there is none."""
    key = aside._key(shape, "draft", (faces, neutral, angle, back))
    if key in _better:
        return _better[key]
    ends = lambda value, least=None: aside.comes_back(shape, "draft", faces, neutral, value, back, least=least)
    soon = 5 + shape.countElement("Face") // 100        # as a rule it takes a tenth of a second
    if ends(angle, soon):
        return angle
    found = next((angle + step for step in STEPS if ends(angle + step, soon) is True), None)
    if found is None and ends(angle):       # only slow
        found = angle
    while len(_better) > 200:
        del _better[next(iter(_better))]
    _better[key] = found
    return found


def _pull_back(draft):
    key = draft.Document.Name, draft.Name
    if key in _held:
        draft.PullDirection = _held.pop(key)


def _give_back(doc, only=None):
    """The rebuild is over: a refused draft has its direction of pull again, and keeps the error."""
    for name in [name for where, name in _held if where == doc.Name and only in (None, name)]:
        draft = doc.getObject(name)
        if draft is None:
            del _held[doc.Name, name]
        else:
            _pull_back(draft)


def check(draft):
    """The feature is about to be rebuilt."""
    try:
        _told.discard((draft.Document.Name, draft.Name))
        _pull_back(draft)           # what it stands on is new since the first look
        if draft.TypeId != DRAFT or not draft.Base or getattr(draft, "Suppressed", False) or not _on():
            return
        shape, faces = draft.Base[0].Shape, [name.split(".")[-1] for name in draft.Base[1]]
        if shape.isNull() or not faces or not all(name.startswith("Face") for name in faces):
            return
        if not crossing(shape, [shape.getElement(name) for name in faces]):
            return
        neutral = _neutral(draft)
        if neutral is None:
            return
        rule = next((text for path, text in draft.ExpressionEngine if path.lstrip(".") == "Angle"), None)
        value = draft.Angle if rule is None else draft.evalExpression(rule)
        angle = float(getattr(value, "Value", value))
        other = safe(shape, faces, neutral, angle, bool(draft.Reversed))
        if other == angle:
            return
        if other is None:           # FreeCAD refuses a face for this at once
            _held[draft.Document.Name, draft.Name] = draft.PullDirection
            _told.add((draft.Document.Name, draft.Name))
            draft.PullDirection = (draft.Base[0], [faces[0]])
            return
        if rule is None:
            draft.Angle = other
        else:
            draft.setExpression("Angle", "(%s) + %.7f%s" % (rule, other - angle, " deg" if hasattr(value, "Value") else ""))
        App.Console.PrintLog("FreeCAD: %s: a draft of exactly %g degrees never ends here. It is made with %.7f.\n"
                             % (draft.Label, angle, other))
    except Exception as err:
        _fw_log("draftwait.py:check", err)


def recompute(draft):
    """draft.recompute(), which no observer hears of before."""
    check(draft)
    try:
        return draft.recompute()
    finally:
        _give_back(draft.Document, draft.Name)


def refused(obj):
    """check() kept FreeCAD from trying this draft."""
    return bool(_told) and getattr(obj, "TypeId", "") == DRAFT and (obj.Document.Name, obj.Name) in _told


class _Observer:
    def slotBeforeRecomputeDocument(self, doc):
        _give_back(doc)
        _running.add(doc.Name)
        for draft in doc.findObjects(DRAFT):
            if "Touched" in draft.State:
                check(draft)

    def slotRecomputedObject(self, obj):
        """What a draft stands on is new; the draft comes after it. Not after one step on its own: nothing would give back
        what check() took."""
        for user in obj.InList:
            if user.TypeId == DRAFT and user.Document.Name in _running:
                check(user)

    def slotRecomputedDocument(self, doc):
        _running.discard(doc.Name)
        _give_back(doc)

    def slotDeletedDocument(self, doc):
        _running.discard(doc.Name)
        for key in [key for key in _held if key[0] == doc.Name]:
            del _held[key]
        _told.difference_update([key for key in _told if key[0] == doc.Name])


def install():
    global _observer
    if _observer is None:
        _observer = _Observer()
        App.addDocumentObserver(_observer)
