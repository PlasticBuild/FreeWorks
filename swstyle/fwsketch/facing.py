# SPDX-License-Identifier: LGPL-2.1-or-later
"""A sketch or plane on a slanted face keeps its direction on the face when the part is rebuilt.

FreeCAD takes the X direction on a flat face from the axis of the part feature that the face looks along most. On a face halfway between two
axes, every 45 degree chamfer, the last digits of its direction decide, and a new chamfer size could turn the sketch by 90
or 180 degrees, without a message. A slanted face that passes 45 degrees turned it too. keep() puts the direction back by
the attachment offset, on the axis that was used before. FreeCAD places these sketches again when it opens a file, and could
turn them there as well: opened() puts back what the file holds."""
import FreeCAD as App

V = App.Vector
FLAT = 0.2          # shorter than this, an axis says too little about directions on the face
SAME = 1e-5


def _along(axis, n):
    """FreeCAD's X direction on a face with the normal n, for the axis (0, 1, 2) the face looks along most."""
    x = V(1, 0, 0) if axis == 2 else V(-1 if n.y > 0 else 1, 0, 0) if axis == 1 else V(0, 1 if n.x > 0 else -1, 0)
    x = x - n * x.dot(n)
    return x.normalize() if x.Length > FLAT else None


def _axes(rotation):
    """The axes that explain this direction: of those the face looks along most (two or three when it is halfway)."""
    n, x = rotation.multVec(V(0, 0, 1)), rotation.multVec(V(1, 0, 0))
    most = max(abs(q) for q in n)
    ways = {axis: _along(axis, n) for axis in range(3) if abs(n[axis]) > most - SAME}
    return {axis for axis, way in ways.items() if way is not None and (way - x).Length < SAME}


def _turned(old, new, axes):
    """The rotation wanted instead of new: the old axis on the new face, else the old direction tilted with the face."""
    n = new.multVec(V(0, 0, 1))
    x = next((way for way in (_along(axis, n) for axis in sorted(axes)) if way is not None), None)
    if x is None:
        x = App.Rotation(old.multVec(V(0, 0, 1)), n).multVec(old.multVec(V(1, 0, 0)))
    return App.Rotation(x, n.cross(x), n, "ZXY")


def _own(obj):
    """The rotation of the feature the face belongs to: its axes count."""
    support = obj.AttachmentSupport
    return support[0][0].Placement.Rotation if support and hasattr(support[0][0], "Placement") else App.Rotation()


def _reversed(obj):
    """What "Map Reversed" adds between the direction on the face and the attachment offset."""
    return App.Placement(V(), App.Rotation(V(0, 1, 0), 180 if getattr(obj, "MapReversed", False) else 0))


def attached(obj):
    return getattr(obj, "MapMode", None) == "FlatFace" and hasattr(obj, "AttachmentOffset")


def elsewhere(obj, placement):
    """After Undo, Redo or Cancel. True when obj looks another way than at placement. The step puts a sketch back on its
    face by number while the part still has its later shape: it can stand on quite another face until the rebuild, and that
    direction is none to keep."""
    up = V(0, 0, 1)
    return (obj.Placement.Rotation.multVec(up) - placement.Rotation.multVec(up)).Length > 0.01


def keep(obj, placement, offset):
    """After a rebuild. placement, offset: as they were before it. True when the attachment offset changed."""
    if not attached(obj) or not obj.AttachmentOffset.isSame(offset, 1e-12):
        return False
    if any(path.lstrip(".").startswith("AttachmentOffset") for path, _formula in obj.ExpressionEngine):
        return False
    turn = _reversed(obj)
    back, own = offset.inverse().multiply(turn), App.Placement(V(), _own(obj)).inverse()    # all in the feature's own directions
    old, new = own.multiply(placement).multiply(back), own.multiply(obj.Placement).multiply(back)
    was, now = _axes(old.Rotation), _axes(new.Rotation)
    if not was or not now or was & now:
        return False
    want = App.Placement(new.Base, _turned(old.Rotation, new.Rotation, was))
    if want.isSame(new, SAME):
        return False
    obj.AttachmentOffset = turn.multiply(new.inverse()).multiply(want).multiply(turn).multiply(offset)
    return True


def _spun(obj, saved):
    """Placed on the same face at the same point as in the file, but in another direction."""
    now = obj.Placement
    up = V(0, 0, 1)
    return (saved.Rotation.multVec(up) - now.Rotation.multVec(up)).Length < SAME and not saved.isSame(now, SAME) \
        and (saved.multiply(obj.AttachmentOffset.inverse()).Base - now.multiply(obj.AttachmentOffset.inverse()).Base).Length < 1e-4


def opened(doc, saved):
    """saved: name of each attached object -> its placement in the file. After opening, before anything is rebuilt."""
    objects = [(obj, saved[obj.Name]) for obj in doc.Objects if obj.Name in saved and getattr(obj, "MapMode", "Deactivated") != "Deactivated"]
    back = [(obj, was) for obj, was in objects if attached(obj) and _spun(obj, was)]
    names, more = {obj.Name for obj, _was in back}, bool(back)
    while more:         # what is attached to them went along
        more = [(obj, was) for obj, was in objects if obj.Name not in names and not was.isSame(obj.Placement, SAME)
                and any(on.Name in names for on, _subs in obj.AttachmentSupport)]
        names.update(obj.Name for obj, _was in more)
        back += more
    if not back:
        return
    screen = None
    if App.GuiUp:
        import FreeCADGui as Gui
        screen = Gui.getDocument(doc.Name)
    changed = bool(screen and screen.Modified)
    for obj, was in back:
        touched = "Touched" in obj.State
        obj.Placement = was
        if not touched:
            obj.purgeTouched()
    if screen and not changed:
        screen.Modified = False
