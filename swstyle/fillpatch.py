# SPDX-License-Identifier: LGPL-2.1-or-later
"""What Filled Surface does with its patch: Merge result, Create solid and Reverse surface.

Merge result works on what the Patch Boundary's edges belong to:
- edges that go round a part of one solid: the patch takes the place of the faces on one side of them (the
  smaller side; Reverse direction takes the other), and the solid stays a solid. In a body the feature then
  stands in the body, like any other feature, so what follows is built on it;
- edges of surfaces: the patch is knit to those surfaces. When that closes a volume, Create solid is offered.

Reverse surface: a boundary in one plane, held tangent to faces that go past it, domes to one side of the plane.
The option domes it to the other side.
"""

import FreeCAD as App
import Part

from . import ownframe
from . import simplefeature as sf

V = App.Vector
IN_BODY = "FilledSurfaceInBody"
_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def note(obj, **values):
    """Keeps what a build found out, for the page's options. It stays with the feature itself: another file can have
    the same document and feature names."""
    obj.Proxy._found = values


def found(obj, what):
    """A fact of the last build: merges (Merge result has something to merge with), closes (the merged surface
    closes a volume), turns (the patch can dome to the other side). Works it out once after a file is opened."""
    if getattr(obj.Proxy, "_found", None) is None:
        obj.Proxy._found = {}
        try:
            spec = sf.SPECS[obj.SWStyleKind]
            with ownframe.reading(obj):
                spec.compute(obj, obj.BaseFeature.Shape if in_body(obj) and obj.BaseFeature is not None else None)
        except Exception as _fw_err:
            _fw_log("fillpatch.found", _fw_err)
    return bool(obj.Proxy._found.get(what))


def in_body(obj):
    return getattr(obj, "SWStyleKind", "") == IN_BODY


# --------------------------------------------------------------------------- the solid the boundary is on
def _indexes(shape, edges):
    """The places in shape.Edges of the given edges, or None when one of them is not there."""
    own = shape.Edges
    sizes = None
    out = []
    for e in edges:
        k = next((i for i, x in enumerate(own) if x.isSame(e)), None)
        if k is None:
            if sizes is None:
                sizes = [(x.Length, x.CenterOfMass) for x in own]
            length, centre = e.Length, e.CenterOfMass
            k = next((i for i, (a, c) in enumerate(sizes) if abs(a - length) < 1e-6 and c.distanceToPoint(centre) < 1e-6),
                     None)
        if k is None:
            return None
        out.append(k)
    return out


def host(obj, picked, edges, base=None):
    """(the solids, which one, the places of the boundary's edges in it) when the whole boundary is on one solid,
    else None. base: the part so far, for a feature that stands in the body."""
    if base is not None and not base.isNull():
        shape = base
    else:
        sources = {s.Name: s for s, _ in picked}
        if len(sources) != 1:
            return None
        shape = ownframe.shape(next(iter(sources.values())), obj)
    solids = shape.Solids
    for i, solid in enumerate(solids):
        places = _indexes(solid, edges)
        if places is not None:
            return solids, i, places
    return None


def _sides(solid, places):
    """The solid's faces on the two sides of the edges at places, the smaller side first, and the faces of its
    other shells (a hollow); None when the edges do not go all the way round."""
    faces = solid.Faces
    rim = [solid.Edges[i] for i in places]
    group = list(range(len(faces)))

    def top(i):
        while group[i] != i:
            group[i] = group[group[i]]
            i = group[i]
        return i

    met, beside = {}, set()
    for i, f in enumerate(faces):
        for e in f.Edges:
            if any(e.isSame(r) for r in rim):
                beside.add(i)
                continue
            rows = met.setdefault(e.hashCode(), [])
            first = next((k for x, k in rows if x.isSame(e)), None)
            if first is None:
                rows.append((e, i))
            else:
                group[top(i)] = top(first)
    sides = {}
    for i in range(len(faces)):
        sides.setdefault(top(i), []).append(i)
    touching = {top(i) for i in beside}
    if len(touching) != 2:
        return None
    pair = sorted(([faces[i] for i in sides[k]] for k in touching), key=lambda fs: sum(f.Area for f in fs))
    rest = [faces[i] for k, group_ in sides.items() if k not in touching for i in group_]
    return pair[0], pair[1], rest


def _crosses(face, others, loop):
    """The patch runs through one of the faces away from its own rim."""
    rim = Part.makeCompound(loop)
    near = 2e-3 * max(rim.BoundBox.DiagonalLength, face.BoundBox.DiagonalLength)
    for f in others:
        if not face.BoundBox.intersect(f.BoundBox):
            continue
        try:
            for e in face.section(f).Edges:
                middle = e.valueAt(0.5 * (e.FirstParameter + e.LastParameter))
                if rim.distToShape(Part.Vertex(middle))[0] > near:
                    return True
        except Exception as _fw_err:
            _fw_log("fillpatch.crosses", _fw_err)
    return False


def _closed(faces):
    from . import sewtol
    shell = sewtol.sewn(faces, 1e-4)
    shells = shell.Shells
    if len(shells) != 1 or not shells[0].isClosed():
        return None
    solid = Part.Solid(shells[0])
    if solid.Volume < 0:
        solid = solid.reversed()
    if not solid.isValid():
        solid = solid.copy()
        solid.fix(1e-6, 1e-6, 1e-4)
    return solid if solid.isValid() and solid.ShapeType == "Solid" and solid.Volume > 1e-9 else None


def _mark(solid, place, faces):
    """How the faces of one side lie at an edge: (which way round their face runs along it, the way into that face)."""
    from . import surfacefeatures as surf
    edge = solid.Edges[place]
    for f in faces:
        for e in f.Edges:
            if e.isSame(edge):
                into = surf._out_at(f, edge, 0.5 * (edge.FirstParameter + edge.LastParameter)) * -1
                return e.Orientation == "Forward", into
    return None


def _chosen(obj, solid, picked, small, large):
    """(the side the patch replaces, the other). The first build takes the smaller one and keeps in PatchSide where it
    lies, so that a later change of size does not make the patch replace the other half of the part."""
    place = (_indexes(solid, picked[0][1].Edges[:1]) or [None])[0]
    marks = [_mark(solid, place, fs) for fs in (small, large)] if place is not None else [None]
    if None in marks:
        return small, large
    if "PatchSide" not in obj.PropertiesList:
        obj.addProperty("App::PropertyString", "PatchSide", "Filled Surface", "The side of the boundary the patch replaces", 4)
    if not obj.PatchSide:
        forward, into = marks[0]
        obj.PatchSide = "%d %.6f %.6f %.6f" % ((forward,) + tuple(into))
        return small, large
    was = obj.PatchSide.split()
    into = V(*(float(x) for x in was[1:]))
    by_run = marks[0][0] == bool(int(was[0]))
    by_way = marks[0][1].dot(into) >= marks[1][1].dot(into)
    if by_run != by_way:
        raise RuntimeError("Merge result: the part has changed too much to tell which side the patch replaces. Pick the "
                           "patch boundary again")
    return (small, large) if by_run else (large, small)


def patch_solid(where, face, other=False, obj=None, picked=()):
    """The solids with the patch in place of the faces on one side of its boundary."""
    solids, index, places = where
    solid = solids[index]
    sides = _sides(solid, places)
    if sides is None:
        raise RuntimeError("Merge result: these edges do not go all the way round a part of the body. Pick the edges "
                           "that close it off, or clear Merge result")
    small, large, rest = sides
    if obj is not None and picked:
        small, large = _chosen(obj, solid, picked, small, large)
    keep = small if other else large
    if _crosses(face, keep, [solid.Edges[i] for i in places]):
        raise RuntimeError("Merge result: the patch runs through other faces of the body. Try Reverse direction, or "
                           "clear Merge result")
    made = _closed(keep + [face])
    if made is None:
        raise RuntimeError("Merge result: the patch does not close the body here. Clear Merge result")
    for hollow in _hollows(rest):
        made = made.cut(hollow)
    out = [made if i == index else s for i, s in enumerate(solids)]
    return out[0] if len(out) == 1 else Part.makeCompound(out)


def _hollows(faces):
    """The hollow spaces inside a solid, as solids to take out of it again."""
    if not faces:
        return []
    from . import sewtol
    out = []
    for shell in sewtol.sewn(faces, 1e-4).Shells:
        solid = Part.Solid(shell)
        out.append(solid if solid.Volume > 0 else solid.reversed())
    return out


# --------------------------------------------------------------------------- Reverse surface
def _plane(edges):
    try:
        surface = Part.Wire(Part.__sortEdges__(list(edges))).findPlane()
        return None if surface is None else (surface.Position, V(surface.Axis).normalize())
    except Exception:
        return None


def domes(edges, face, levels):
    """(a point of the boundary's plane, its direction, the patch's top) when Reverse surface has something to turn:
    a boundary in one plane, held tangent or by curvature, and a patch that leaves that plane. Else None."""
    if not any(levels):
        return None
    flat = _plane(edges)
    if flat is None:
        return None
    at, n = flat
    size = Part.Compound(list(edges)).BoundBox.DiagonalLength
    u0, u1, v0, v1 = face.ParameterRange
    top, high = None, 0.0
    for i in range(1, 12):
        for j in range(1, 12):
            p = face.valueAt(u0 + (u1 - u0) * i / 12.0, v0 + (v1 - v0) * j / 12.0)
            h = (p - at).dot(n)
            if abs(h) > abs(high) and face.isInside(p, 1e-6, True):
                top, high = p, h
    return (at, n, top) if top is not None and abs(high) > 1e-4 * size else None


def _square(edges, owners, n):
    """The faces the patch is held to stand square to the boundary's plane."""
    for e, f in zip(edges, owners):
        if f is None:
            continue
        for k in (0.1, 0.5, 0.9):
            p = e.valueAt(e.FirstParameter + k * (e.LastParameter - e.FirstParameter))
            if abs(f.normalAt(*f.Surface.parameter(p)).dot(n)) > 1e-6:
                return False
    return True


def other_side(edges, face, owners, dome, remake):
    """The patch domed to the other side of its boundary's plane. remake(): the patch built to that side."""
    at, n, top = dome
    if _square(edges, owners, n):
        return face.mirror(at, n).Faces[0]      # the same dome seen in the plane: it leaves the same faces tangent
    turned = remake()
    # on a wall that leans in, it first goes on along the wall and then over to the other side
    there = domes(edges, turned, [1]) if turned is not None else None
    if there is None or (there[2] - at).dot(n) * (top - at).dot(n) > 0:
        raise RuntimeError("Reverse surface: the patch cannot dome to the other side of these faces")
    return turned


# --------------------------------------------------------------------------- in the body, or beside it
def body_for(obj):
    """The body the feature belongs in: Merge result is on and the boundary goes round a part of the body's solid."""
    if in_body(obj) or not getattr(obj, "Merge", False) or not found(obj, "solid"):
        return None
    source = next((s for s, _ in sf.elements(obj, "Boundary")), None)
    if source is None:
        return None
    body = source if source.TypeId == "PartDesign::Body" else source.getParentGeoFeatureGroup()
    return body if body is not None and body.TypeId == "PartDesign::Body" and body.Tip is not None else None


def leaves_body(obj):
    return in_body(obj) and not getattr(obj, "Merge", False)


def _users(obj):
    """The labels of the features that use the patch itself (a sketch on it, a surface made from it)."""
    from . import surfacebodies
    names = []
    for user in obj.InList:
        if user.TypeId in ("PartDesign::Body", "App::Part", "App::Origin") or user.isDerivedFrom("App::DocumentObjectGroup") \
                or surfacebodies.source(user) is obj:
            continue
        links = [p for p in user.PropertiesList if user.getTypeIdOfProperty(p).startswith("App::PropertyLink")
                 or user.getTypeIdOfProperty(p).startswith("App::PropertyXLink")]
        for p in links:
            if p != "BaseFeature" and obj.Name in _linked(getattr(user, p)):
                names.append(user.Label)
                break
    return names


def _linked(value):
    """The names of the objects in a link property's value."""
    if isinstance(value, App.DocumentObject):
        return {value.Name}
    if isinstance(value, (list, tuple)):
        return set().union(*(_linked(v) for v in value)) if value else set()
    return set()


def _copy(old, new, body):
    for field in sf.SPECS[new.SWStyleKind].fields:
        if field.kind == "button" or field.name not in old.PropertiesList:
            continue
        value = getattr(old, field.name)
        if field.kind == "pick":
            # the body itself was picked: its last feature is the same shape, and a feature cannot use its own body
            value = [(body.Tip if s is body else s, subs) for s, subs in value]
        setattr(new, field.name, value)
    new.Label2 = old.Label2
    for path, expression in old.ExpressionEngine:
        new.setExpression(path, expression)
    text = getattr(old, "EdgeSettings", "")
    if text:
        new.addProperty("App::PropertyString", "EdgeSettings", "Filled Surface", "Per-edge curvature control")
        new.setEditorMode("EdgeSettings", 2)
        new.EdgeSettings = text


def move(obj, before=None):
    """Puts the feature into its body (Merge result on a solid), or takes it out again (Merge result cleared), in
    the page's own undo step. Returns the feature that takes its place; an error leaves everything as it was.
    before() runs once the new feature is good, just before the old one goes (FreeCAD closes its page then)."""
    doc = obj.Document
    users = _users(obj)
    if users:
        raise RuntimeError("Merge result cannot be changed while %s use%s this patch. Delete that first, or leave Merge "
                           "result as it was" % (", ".join(users), "s" if len(users) == 1 else ""))
    body = body_for(obj)
    if body is not None:
        new = body.newObject(sf.SPECS[IN_BODY].type, "FilledSurface")
        sf.Feature(new, sf.SPECS[IN_BODY])
    else:
        body = obj.getParentGeoFeatureGroup()
        from . import surfacefeatures as surf
        new = doc.addObject("Part::FeaturePython", surf.FILLED.internal)
        surf.SurfaceFeature(new, surf.FILLED)
    if App.GuiUp:
        sf.View(new.ViewObject)
    _copy(obj, new, body)
    tip = body.Tip
    doc.recompute()
    if "Invalid" in new.State or new.Shape.isNull():
        why = sf.why_failed(new)
        if in_body(new):
            body.removeObject(new)
        doc.removeObject(new.Name)
        doc.recompute()
        raise RuntimeError(why or "The patch could not be merged with the body")
    if before is not None:
        before()
    label = obj.Label
    if in_body(obj):
        base = obj.BaseFeature
        body.removeObject(obj)
        if tip is obj and body.Tip is not base:
            body.Tip = base
    doc.removeObject(obj.Name)
    new.Label = label
    doc.recompute()
    if App.GuiUp:
        for o in {new.Name: new, body.Tip.Name if body.Tip is not None else "": body.Tip}.values():
            if o is not None and o.ViewObject is not None:
                o.ViewObject.Visibility = True
    return new
