# SPDX-License-Identifier: LGPL-2.1-or-later
"""The solid below a Fillet or Chamfer, kept as it was when the Fillet or Chamfer fails.

When OCC's result is not valid, FreeCAD sets every tolerance in it to 1e-7. The faces, edges and corners the result
shares with the feature below get that too: that feature is no longer valid although nothing rebuilt it, and what is
built on it afterwards fails, the good radius that worked before included (model mania 2024 Fillet5: 2 mm, 3 mm, 2 mm)."""

__all__ = ["KINDS", "keep", "put_back", "before_rebuild", "rebuilt", "after_rebuild"]

KINDS = ("PartDesign::Fillet", "PartDesign::Chamfer")
CUT = 1.001e-7      # what FreeCAD cuts them down to

_held = {}      # document name -> {name of a Fillet or Chamfer: what keep() gave for it}


def _parts(shape):
    return [*shape.Vertexes, *shape.Edges, *shape.Faces]


def keep(feature):
    """What put_back needs: the solid the feature stands on, and the tolerances of its parts."""
    base = feature.Base[0] if feature.TypeId in KINDS and feature.Base else None
    if base is None or base.Shape.isNull() or base.Shape.getTolerance(1) <= CUT:
        return None             # nothing in it that could be cut down (asking each part takes 0.4 s on 1,200 holes)
    return base.Shape, base.Shape.getTolerance(0), [part.Tolerance for part in _parts(base.Shape)]


def put_back(kept):
    """True when something had to be put back."""
    if not kept or kept[0].getTolerance(0) == kept[1]:      # their average: as it was
        return False
    changed = [(part, tolerance) for part, tolerance in zip(_parts(kept[0]), kept[2]) if part.Tolerance != tolerance]
    for part, tolerance in changed:
        part.Tolerance = tolerance
    return bool(changed)


def before_rebuild(doc):
    """A rebuild of doc starts."""
    _held[doc.Name] = {obj.Name: keep(obj) for kind in KINDS for obj in doc.findObjects(kind) if "Touched" in obj.State}


def rebuilt(obj):
    """obj was just rebuilt, and nothing that stands on it yet. FreeCAD doesn't tell when obj failed."""
    held = _held.get(obj.Document.Name)
    if held is None:
        return
    if obj.TypeId in KINDS:
        put_back(held.pop(obj.Name, None))
    for user in obj.InList:
        if user.TypeId in KINDS and user.Base and user.Base[0] is obj:
            held[user.Name] = keep(user)


def after_rebuild(doc):
    """A rebuild of doc has ended: those still held failed, or were not rebuilt."""
    for kept in _held.pop(doc.Name, {}).values():
        put_back(kept)
