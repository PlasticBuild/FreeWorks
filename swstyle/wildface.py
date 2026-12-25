# SPDX-License-Identifier: LGPL-2.1-or-later
"""A fillet or chamfer with a face that goes around and around: built again, and it doesn't freeze the program any more.

Now and then OpenCascade gives a fillet a round face that goes around twenty times, or some hundred million times. The feature
reads as right. With twenty turns the part has a wrong volume and a torn picture. With millions the next step, drawing the
body, counts them: the window freezes for good, and what wasn't saved is lost. It depends on the last digits of the part
before, so a fillet that was right for weeks can do it at any rebuild.

Right after a Fillet, Chamfer, Draft or Shell was built, before the body is drawn, the range of its faces is looked at (less
than a tenth of a millisecond for each). When one overlaps itself, the feature is built again on the part before it as that is
after saving and opening: a rebuild leaves noise behind the last digits, and that is what leads OpenCascade astray. When that
is no better, sizes up to 0.00002 mm larger or smaller are tried, until two results agree; its size itself stays as it was.
When none do, it has the red mark and a row in What's Wrong, and it stands for the part before it when the face goes around more than four times
or the solid doesn't pass FreeCAD's check: drawing it took 10 to 30 seconds at every rebuild.

FreeCAD draws a feature that is shown itself as soon as it is built, before anybody can look at it. So one that is shown counts
as hidden from the start of a rebuild until its faces were looked at. On the screen its old picture stays.
"""

import hashlib

import FreeCAD as App

KINDS = "PartDesign::Fillet", "PartDesign::Chamfer", "PartDesign::Draft", "PartDesign::Thickness"
SIZES = {"PartDesign::Fillet": "Radius", "PartDesign::Chamfer": "Size"}
ROUND = {"Part::GeomToroid": (0, 1), "Part::GeomCylinder": (0,), "Part::GeomCone": (0,), "Part::GeomSphere": (0,),
         "Part::GeomSurfaceOfRevolution": (0,)}         # which of its two directions goes around
ONCE = 7.85                                     # radians, one and a quarter turns: a right face with a notch at its seam goes a little over one
LONG = 25.0                                     # radians, four turns: a face with six took half a minute to draw, one with two 10 s
MANY = 1e4                                      # radians. FreeCAD counts them one by one when it draws the face
# mm. Which sizes come out right is chance: two right ones that agree are enough
STEPS = 1e-7, -1e-7, 2e-7, -2e-7, 1e-6, -1e-6, 5e-6, -5e-6, 1e-5, -1e-5, 2e-5, -2e-5
FRESH = 1e-7, 0.0       # its own size last: that shape stays
TEXT = "FreeCAD could not calculate this feature: one of its round faces overlaps itself. Change its size a little."

_busy = set()
_held = {}          # (document, feature) that is shown, but counts as hidden until it was looked at
_told = {}          # (document, feature) -> its shape, when no way was found
_none = {}          # (document, feature) -> FreeCAD's own result, for which no way was found


def _fw_log(site, err):
    try:
        from .diagnostics import swallowed
        swallowed(site, err)
    except Exception:
        pass


def _hold(obj):
    """FreeCAD doesn't draw it while it is built."""
    view = obj.ViewObject if App.GuiUp else None
    if view is None or not view.Visibility or (obj.Document.Name, obj.Name) in _held:
        return
    _held[obj.Document.Name, obj.Name] = True
    switch = view.SwitchNode
    child = switch.whichChild.getValue()
    view.Visibility = False
    switch.whichChild.setValue(child)           # its old picture stays on the screen


def _release(obj):
    if _held.pop((obj.Document.Name, obj.Name), None):
        obj.ViewObject.Visibility = True


def turns(shape):
    """How far the face that goes around the most goes around, in radians; 0 when none overlaps itself."""
    most = 0.0
    for face in shape.Faces:
        u0, u1, v0, v1 = face.ParameterRange
        ways = u1 - u0, v1 - v0
        if max(ways) > ONCE:            # (the kind of a surface takes longer to ask for)
            most = max([most] + [ways[i] for i in ROUND.get(face.Surface.TypeId, ()) if ways[i] > ONCE])
    return most


def _wrong(obj):
    """What the feature has to be built again for: a face overlaps itself. A thread's land does that rightly: in a
    part that had such a face before only endless ones count."""
    most = turns(obj.Shape)
    return most > MANY or most > 0.0 and not turns(obj.BaseFeature.Shape)


def _tries(obj, name, size, steps):
    """True when two of the results agree; the shape is the last one."""
    from . import arcfillet
    volumes = []
    for step in steps:
        setattr(obj, name, size + step)
        arcfillet.recompute(obj)    # a size as big as an arc in its path, or a hair off it, can close FreeCAD
        if "Invalid" in obj.State or obj.Shape.isNull() or _wrong(obj) or not obj.Shape.isValid():
            continue
        volume = obj.Shape.Volume
        if any(abs(volume - other) <= 1e-6 * abs(volume) for other in volumes):
            return True
        volumes.append(volume)
    return False


def _again(obj):
    """Builds it on the part before it read back, then with sizes that differ in the last digits. True when it is right."""
    name = SIZES.get(obj.TypeId)
    if name is None or any(path.lstrip(".") == name for path, _text in obj.ExpressionEngine):
        return False
    size = float(getattr(obj, name))
    try:
        return _freshen(obj.BaseFeature) and _tries(obj, name, size, FRESH) or _tries(obj, name, size, STEPS)
    finally:
        setattr(obj, name, size)


def _freshen(base):
    """The part before the feature as it is after it was saved and opened: the same faces and names, but without the noise
    in the last digits that a rebuild leaves and that leads FreeCAD astray. (base.Shape = ... would rename all of them.)"""
    from . import seamturn
    waiting, key, was = "Touched" in base.State, (base.Document.Name, base.Name), base.Shape
    try:
        content = bytes(base.dumpPropertyContent("Shape", Compression=0))
        if was.Hasher:
            content = _own_names(content)
            if content is None:
                return False
        base.restorePropertyContent("Shape", bytearray(content))
        seamturn.same_again(base, was)      # its own marks hang on the shape they were given for
        if key in _told and _told[key].isPartner(was):
            _told[key] = base.Shape
        return True
    except Exception as err:
        _fw_log("wildface.freshen", err)
        return False
    finally:
        if not waiting:
            base.purgeTouched()


def _own_names(content):
    """The saved shape with the document's own table of names, or None. Read back alone it gets an empty table: its names look
    the same, but nobody can tell any more what they come from, and a pick that an earlier step cuts in two loses a piece. And
    its names are text only there, as FreeCAD writes them outside of a save: the table would drop what they stand for."""
    import io
    import re
    import zipfile
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(content)) as old, zipfile.ZipFile(out, "w") as new:
        for name in old.namelist():
            data = old.read(name)
            if name == "Persistence.xml":
                data, found = re.subn(rb'(<Part [^>]*HasherIndex=)"[0-9]+"', rb'\1"-1"', data)
                if found != 1 or b"SaveHasher" in data:
                    return None
            elif name.endswith(".Map.txt"):
                lines = data.decode().split("\n")
                count = int(lines[1].split("PostfixCount ")[1])
                inside = [re.findall("#([0-9a-f]+)", text) for text in lines[2:2 + count]]

                def entry(found):       # ;#6c:1.14 is a text, $#6c:1.14 an entry of the table; the ones in its ending follow it
                    more = inside[int(found[2], 16) - 1] if found[2] else ()
                    return "$" + found[0][1:] + "".join("." + number for number in more)
                rest = "\n".join(lines[2 + count:])
                rest = re.sub(r"(?<![^ \n]);#([0-9a-f]+(?::[0-9a-f]+)?)(?:\.([0-9a-f]+))?(?![^ \n])", entry, rest)
                data = ("\n".join(lines[:2 + count]) + "\n" + rest).encode()
            new.writestr(name, data)
    return out.getvalue()


def _digits(shape):
    """Tells one shape from another, to the last digit."""
    return hashlib.md5(shape.exportBrepToString().encode()).digest()


def look(obj):
    """Why the feature that was just built has to have a red mark, or None. It has no face afterwards that takes long to draw."""
    from . import arcfillet, seamturn
    key = obj.Document.Name, obj.Name
    if fault(obj):
        return TEXT             # heard of a second time for the same rebuild: importcheck built it once more meanwhile
    _told.pop(key, None)
    if not _wrong(obj):
        return None
    _hold(obj)
    _busy.add(key)
    try:
        own = _digits(obj.Shape)
        good = False
        if _none.get(key) != own:       # else a rebuild with nothing new: no way was found for just this one
            seamturn._busy.add(key)     # its cures take seconds on a broken solid: not after every try
            try:
                good = _again(obj)
            finally:
                seamturn._busy.discard(key)
        if not good:
            arcfillet.recompute(obj)    # as FreeCAD has it, with its own size, and seamturn's cures
            good = "Invalid" not in obj.State and not obj.Shape.isNull() and not _wrong(obj)
            if "Invalid" not in obj.State and not good and (turns(obj.Shape) > LONG or not obj.Shape.isValid()):
                obj.Shape = obj.BaseFeature.Shape
        elif obj.TypeId in SIZES and seamturn.enabled():
            seamturn.repair(obj)
        obj.purgeTouched()
        if good:
            _none.pop(key, None)
        else:
            _told[key], _none[key] = obj.Shape, own
    finally:
        _busy.discard(key)
    App.Console.PrintLog("FreeCAD: %s: one of its faces overlaps itself, %s\n" % (obj.Label, "built again" if good else "no way found"))
    return None if good else TEXT


def fault(obj):
    """What look() found, for importcheck, which marks the features on an imported body itself; None when the result is another."""
    shape = _told.get((obj.Document.Name, obj.Name))
    return TEXT if shape is not None and shape.isPartner(obj.Shape) and not getattr(obj, "Suppressed", False) else None


class _Observer(object):
    def slotBeforeRecomputeDocument(self, doc):
        try:
            if App.GuiUp and doc.isTouched():
                for obj in doc.findObjects("PartDesign::DressUp"):
                    if obj.TypeId in KINDS:
                        _hold(obj)
        except Exception as err:
            _fw_log("wildface.before", err)

    def slotRecomputedDocument(self, doc):
        for name in [name for held, name in _held if held == doc.Name]:
            try:
                obj = doc.getObject(name)
                if obj is None:
                    del _held[doc.Name, name]
                else:
                    _release(obj)
            except Exception as err:
                _fw_log("wildface.after", err)

    def slotDeletedDocument(self, doc):
        for table in (_held, _told, _none):
            for key in [key for key in table if key[0] == doc.Name]:
                del table[key]

    def slotRecomputedObject(self, obj):
        try:
            if obj.TypeId not in KINDS or (obj.Document.Name, obj.Name) in _busy or "Invalid" in obj.State \
                    or obj.Shape.isNull() or obj.BaseFeature is None:
                return
            why = look(obj)
            if why:
                from . import importcheck
                importcheck._mark(obj, ("lost", why))
        except Exception as err:
            _fw_log("wildface.rebuilt", err)
        finally:
            if (obj.Document.Name, obj.Name) in _held and (obj.Document.Name, obj.Name) not in _busy:
                _release(obj)


_observers = []


def install():
    if not _observers:
        _observers.append(_Observer())
        App.addDocumentObserver(_observers[0])
