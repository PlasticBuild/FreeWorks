# SPDX-License-Identifier: LGPL-2.1-or-later
"""Feature Scope on the Curve Driven, Sketch Driven, Table Driven and Fill Pattern pages.

In a part of several bodies the copies change every body they reach. Linear Pattern, Circular Pattern and Mirror
let the user keep some bodies out (multibody's hidden step). These four are FreeWorks' own features, so the choice
is kept in the feature: All bodies, or Selected bodies with Auto-select or the bodies picked. The group shows in a
part of several bodies only."""
import FreeCAD as App
import Part
from PySide import QtCore

from . import bodynames
from . import simplefeature as sf

ALL, SOME = "All bodies", "Selected bodies"
BOX = "Feature Scope"


def _fw_log(site, err):
    try:
        App.Console.PrintLog("FreeCAD patternscope %s: %s\n" % (site, err))
    except Exception:
        pass


def several(obj):
    """The part before the feature has more than one body."""
    base = getattr(obj, "BaseFeature", None)
    try:
        return base is not None and len(base.Shape.Solids) > 1
    except Exception:
        return False


def selecting(obj):
    """The bodies are picked one by one (Selected bodies, Auto-select off)."""
    return getattr(obj, "Scope", ALL) == SOME and not getattr(obj, "ScopeAuto", True) and several(obj)


def fields():
    Field = sf.Field
    return [Field("Scope", "radio", BOX, ALL, values=[ALL, SOME], box=BOX, shown=several),
            Field("ScopeAuto", "bool", "Auto-select", True, box=BOX, tip="Every body the copies reach",
                  shown=lambda o: several(o) and o.Scope == SOME),
            Field("ScopeBodies", "pick", "Bodies to change", what=("Face", "Edge", "Vertex"), many=True, optional=True,
                  box=BOX, tip="Pick a face of each body the copies may change", shown=selecting)]


def _same_element(a, b):
    """The same face, edge or vertex in the same place. FreeCAD hands out a feature's elements with a placement of
    their own, so isSame() is no answer (and two like bodies can share an element, so isPartner() alone is none)."""
    return a.isSame(b) or (a.isPartner(b) and a.BoundBox.Center.isEqual(b.BoundBox.Center, 1e-6))


def _spot(face):
    """A point that is really on the face (the middle of a face with a hole is not) and the way out there."""
    u0, u1, v0, v1 = face.ParameterRange
    for n in (2, 5, 16, 50):
        for i in range(1, n):
            for k in range(1, n):
                u, v = u0 + (u1 - u0) * i / n, v0 + (v1 - v0) * k / n
                if face.isPartOfDomain(u, v):
                    return face.valueAt(u, v), face.normalAt(u, v)
    return None


def body_of(solids, pick):
    """The number of the body a picked face, edge or vertex is on, None when no body has it."""
    from .loftsweep import body_holds
    if not pick.Solids:
        kind = {"Face": "Faces", "Edge": "Edges", "Vertex": "Vertexes"}.get(pick.ShapeType)
        for i, solid in enumerate(solids):
            if any(_same_element(pick, e) for e in (getattr(solid, kind) if kind else [])):
                return i
        spot = _spot(pick) if kind == "Faces" else None
        if spot is not None:        # a face another feature shows: the body behind it (two bodies may touch there)
            for i, solid in enumerate(solids):
                if solid.distToShape(Part.Vertex(spot[0]))[0] < 1e-7 and solid.isInside(
                        spot[0] - spot[1] * 1e-4, 1e-7, False):
                    return i
    return next((i for i, solid in enumerate(solids) if body_holds(solid, pick)), None)


def split(obj, base):
    """([bodies the copies may change], [bodies that stay as they are], [True for each body of base that may
    change]), or None when all of them may."""
    if obj is None or not selecting(obj):
        return None
    solids, wanted = base.Solids, set()
    for _source, pick in sf.elements(obj, "ScopeBodies"):
        number = body_of(solids, pick)
        if number is None:
            raise RuntimeError("A body picked in Feature Scope is not in the part any more. Select it again.")
        wanted.add(number)
    if not wanted:
        raise RuntimeError("Select the bodies the pattern may change, or select All bodies.")
    keep = [i in wanted for i in range(len(solids))]
    return [s for s, k in zip(solids, keep) if k], [s for s, k in zip(solids, keep) if not k], keep


def joined(result, others, keep):
    """The changed bodies and the others as one part, in the order they had where each is still one body."""
    changed = list(result.Solids)
    if len(changed) == sum(keep):
        changed, others = iter(changed), iter(others)
        return bodynames.compound([next(changed) if k else next(others) for k in keep])
    return bodynames.compound(changed + others)


def _group(box):
    """The titled group of the task panel a box of the page sits in, None before the page is shown."""
    while box is not None and not box.inherits("QSint::ActionGroup"):
        box = box.parentWidget()
    return box


def tidy(page):
    """Groups with nothing to show are left out (a seed cut has no Bodies, one body has no Feature Scope)."""
    last = None
    for box in page.form:
        rows = [f for f in page.spec.fields if (f.box or page.spec.title) == box.windowTitle()]
        group = _group(box)
        if group is None:       # the page is not in the task panel yet
            if not getattr(page, "_fw_tidy", False):
                page._fw_tidy = True
                QtCore.QTimer.singleShot(0, lambda: tidy(page) if sf._widgets_alive(page) else None)
            return
        on = not rows or any(sf._on(f, page.obj) for f in rows) or getattr(box, "_fw_shown_always", False)
        if group.isHidden() == on:
            group.setVisible(on)
        last = box if on else last
    if last is not None and page.error.parentWidget() is not last:
        page.error.parentWidget().layout().removeWidget(page.error)     # the page's message stays in sight
        last.layout().addRow(page.error)
