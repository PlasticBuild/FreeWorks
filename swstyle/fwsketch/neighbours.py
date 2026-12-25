# SPDX-License-Identifier: LGPL-2.1-or-later
"""The other components' edges and corners as snap targets of a sketch in a part that is edited in its assembly.

An end put on one gets its relation through an in-context reference (asmextref), as Convert Entities makes it, so it
follows when the other component moves or changes. Nothing is offered while "Allow creation of references external to the
model" is off, or for a component that Options > External References does not let this part refer to.
Switch: Mod/Sketcher/Snap FwSnapNeighbours."""

import FreeCAD as App

from . import model as M

_FW_SEEN = set()
OPTION = "FwSnapNeighbours"
_KEPT = {}
EDGES_MAX = 3000        # of all components together, nearest first: a large assembly must not hold up the tool


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    if site not in _FW_SEEN:
        _FW_SEEN.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


def _context(sketch):
    """(assembly, component edited, its body) when sketch belongs to the part that is edited in its assembly."""
    try:
        if not App.ParamGet(M.SNAP_GROUP).GetBool(OPTION, True):
            return None
        from .. import asmincontext, asmrefopts
        ctx = asmincontext._context()
        if ctx is None or sketch.getParentGeoFeatureGroup() is not ctx[2] or ctx[0].Document is ctx[2].Document \
                or not asmrefopts.on(asmrefopts.ALLOW_EXTERNAL):
            return None
        return ctx
    except Exception as err:
        _fw_log("fwsketch/neighbours.py:context", err)
        return None


def is_neighbour(sketch, obj):
    return obj.Document is not sketch.Document


def _part(comp):
    return comp.getLinkedObject(True) if comp.TypeId == "App::Link" else comp


def _refers_to(part, body):
    """part is built on body already: a reference back would run in a circle."""
    return body is part or body in part.OutListRecursive


def _allowed(asm, edited, comp):
    if comp is edited or not comp.Visibility or getattr(comp, "Suppressed", False):
        return False
    from .. import optionswire
    return optionswire.refused(asm, edited, comp) is None


def _in_sketch(comp, part, edited, sketch):
    """Where the sketch stands in the coordinates of part.Shape."""
    own = getattr(part, "Placement", App.Placement())
    return own.multiply(comp.Placement.inverse()).multiply(edited.Placement).multiply(sketch.Placement)


def targets(sketch, seen, own_shape):
    """[(component, ModelElement)]; seen holds what the part itself offers, which comes first where both have an edge."""
    ctx = _context(sketch)
    if ctx is None:
        return []
    out = []
    try:
        for comp, el in _offered(sketch, ctx, own_shape):
            if not seen.contains(el.geometry):
                seen.add(el.geometry)
                out.append((comp, el))
    except Exception as err:
        _fw_log("fwsketch/neighbours.py:targets", err)
    return out


def _offered(sketch, ctx, own_shape):
    """What the shown components offer, nearest first; kept until one of them, or the sketch, has moved or changed
    (a tool asks each time it starts)."""
    from .. import asmcore
    asm, edited, body = ctx
    found, home = [], sketch.Placement.Base
    for comp in asmcore.components(asm):
        part = _part(comp)
        if part is None or not part.isDerivedFrom("Part::Feature") or not _allowed(asm, edited, comp) \
                or _refers_to(part, body):
            continue
        shape = part.Shape
        if not shape.Solids:
            continue
        found.append((comp, shape, _in_sketch(comp, part, edited, sketch)))
    if _KEPT and _KEPT["sketch"] is sketch and _same(_KEPT["own"], own_shape) \
            and _KEPT["plane"].isSame(sketch.Placement, 1e-9) and len(found) == len(_KEPT["found"]) \
            and all(a[0] is b[0] and a[1].isSame(b[1]) and a[2].isSame(b[2], 1e-9)
                    for a, b in zip(found, _KEPT["found"])):
        return _KEPT["elements"]
    elements = _elements(found, own_shape, sketch.Placement)
    _KEPT.update(sketch=sketch, own=own_shape, plane=App.Placement(sketch.Placement), found=found, elements=elements)
    return elements


def _same(a, b):
    return a is b or (a is not None and b is not None and a.isSame(b))


def _elements(found, own_shape, plane):
    def far(item):
        box = item[1].BoundBox
        return item[2].inverse().multVec(box.Center).Length - box.DiagonalLength / 2

    near, left = [], EDGES_MAX
    for item in sorted(found, key=far):
        left -= len(item[1].Edges)
        if left < 0:
            break
        near.append(item)
    covers = [M._Occluders(shape, place, 1e-6) for _comp, shape, place in near]
    if own_shape is not None:
        covers.append(M._Occluders(own_shape, plane, 1e-6))
    out = []
    for k, (comp, shape, place) in enumerate(near):
        others = covers[:k] + covers[k + 1:]
        out += [(comp, el) for el in M.model_elements(shape, place)
                if not M.is_silhouette(el) and not _hidden(el, shape, place, others)]
    return out


def _hidden(el, shape, place, others):
    """A flat face of another component, or of the edited part, lies over the element."""
    item = shape.getElement(el.name)
    if item.ShapeType == "Vertex":
        points = [item.Point]
    else:
        a, b = item.FirstParameter, item.LastParameter
        points = [item.valueAt(a + (b - a) * t) for t in (0.0, 0.5, 1.0)]
    to_sketch = place.inverse()
    points = [to_sketch.multVec(p) for p in points]
    return any(c.hides_any(points) for c in others)


def reference(sketch, comp, name):
    """geo of the reference to element name of comp; made when missing. None when it cannot be referenced."""
    from . import references
    ctx = _context(sketch)
    if ctx is None:
        return None
    asm, edited, body = ctx
    binder = _made(body, edited, comp, name)
    if binder is None:
        from .. import asmextref
        via = asmextref.in_context_items(sketch, comp, name)
        if not via:
            return None
        binder = via[0][0]
    return references.add(sketch, binder, "Vertex1" if name.startswith("Vertex") else "Edge1")


def _made(body, edited, comp, name):
    """The reference this part already has to that one element of comp."""
    from .. import asmextref
    part = _part(comp)
    for o in body.Group:
        if o.TypeId == "PartDesign::SubShapeBinder" and getattr(o, "FwRefComp", "") == comp.Name \
                and o.BindMode == "Synchronized" and getattr(o, asmextref.HOLDER_PROP, "") in ("", edited.Name) \
                and [(s, tuple(n)) for s, n in o.Support] == [(part, (name,))]:
            return o
    return None


def prune(sketch, names):
    """The in-context references called names have lost their curve in sketch: those that nothing else uses go too."""
    from .. import asmextref
    for name in names:
        o = sketch.Document.getObject(name)
        if o is not None and o.TypeId == "PartDesign::SubShapeBinder" and getattr(o, "FwRefComp", "") \
                and not asmextref.dependents(o):
            sketch.Document.removeObject(name)
