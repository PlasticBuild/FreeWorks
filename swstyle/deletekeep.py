# SPDX-License-Identifier: LGPL-2.1-or-later
"""Delete takes away what is built on the deleted feature, not what only came after it (0.5.5).

SolidWorks ties a sketch or a picked edge to the feature that MADE the face or edge. FreeCAD links a pick to the part
as it was then, which is the last feature of that moment. So Delete on a Fillet also took every later Fillet, Chamfer
and Cut away, whatever edges and faces they were on.

children(target) is the list Confirm Delete shows and deletes: a feature stays when
 - each face or edge it has picked on a deleted feature is there on the solid below too (same place, same direction), and
 - none of its picks on the features that stay was made by a deleted one.
A link to the whole feature (a pattern's seed, a sketch a feature is made from) always counts as built on it.

retarget(plan(gone)) puts the picks of the features that stay on the solid below, before the deletion and in its Undo
step, and is called once more after it, because FreeCAD moves the chain while it takes features out.

Switch Mod/FreeWorks DeleteKeepsUnrelated (on)."""

import re

import FreeCAD as App

LINK_SUBS = ("App::PropertyLinkSub", "App::PropertyLinkSubGlobal", "App::PropertyLinkSubHidden")
LINK_LISTS = ("App::PropertyLinkSubList", "App::PropertyLinkSubListGlobal", "App::PropertyLinkSubListHidden")
ELEMENT = re.compile(r"(Face|Edge|Vertex)(\d+)$")
TOKEN = re.compile(r"(?<![A-Za-z0-9_])(Face|Edge|Vertex)(\d+)(?![A-Za-z0-9_])")
TOL = 1e-5


def _log(site, err):
    App.Console.PrintLog("FreeCAD deletekeep %s: %s\n" % (site, err))


def on():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("DeleteKeepsUnrelated", True)


def _leaf(sub):
    return str(sub).split(".")[-1]


def _links(obj):
    """[(property, type, [(object, [subs])])] of obj's links, without the body's order links."""
    from . import confirmdelete
    out = []
    for prop in obj.PropertiesList:
        if prop in confirmdelete.ORDER_LINKS:
            continue
        try:
            kind = obj.getTypeIdOfProperty(prop)
            if "Link" not in kind:
                continue
            refs = confirmdelete._refs(getattr(obj, prop))
        except Exception:
            continue
        if refs:
            out.append((prop, kind, refs))
    return out


def _below(obj, dead):
    """The solid the part has where obj was, once the features in dead are gone; None when there is none."""
    seen = set()
    while obj is not None and obj.Name in dead:
        if obj.Name in seen:
            return None
        seen.add(obj.Name)
        obj = getattr(obj, "BaseFeature", None)
    if obj is None or "Invalid" in obj.State:
        return None
    try:
        return obj if obj.Shape.Solids else None
    except Exception:
        return None


def _boxed(shape, kind, boxes):
    """[(element, its box)] of shape's faces, edges or vertexes. boxes: a cache for one question."""
    key = (shape.hashCode(), kind)
    if key not in boxes:
        rows = {"Face": shape.Faces, "Edge": shape.Edges, "Vertex": shape.Vertexes}[kind]
        boxes[key] = (shape, [(el, el.BoundBox) for el in rows])        # (shape: so that its address stays its own)
    return boxes[key][1]


def _on(p, el, bb, tol):
    import Part
    return (bb.XMin - 1e-3 <= p.x <= bb.XMax + 1e-3 and bb.YMin - 1e-3 <= p.y <= bb.YMax + 1e-3
            and bb.ZMin - 1e-3 <= p.z <= bb.ZMax + 1e-3 and el.distToShape(Part.Vertex(p))[0] <= tol)


def _direction(el, point):
    """A face's normal, an edge's tangent at point; None for a vertex."""
    if el.ShapeType == "Face":
        return el.normalAt(*el.Surface.parameter(point))
    return el.tangentAt(el.Curve.parameter(point)) if el.ShapeType == "Edge" else None


def _place(shape, sub):
    """(kind, [(point, direction)]): where shape's element sub is, by a few points on it. None when it has none."""
    from . import contextbar
    m = ELEMENT.match(sub)
    if m is None:
        return None
    try:
        el = shape.getElement(sub)
        points = contextbar._samples(el)
        if not points and m.group(1) == "Face":         # a thin rest of a face: points beside its edges
            points = [p for p in _beside_edges(el)][:3]
        return (m.group(1), [(p, _direction(el, p)) for p in points]) if points else None
    except Exception as err:
        _log("place", err)
        return None


def _beside_edges(face):
    """Points just inside face, next to the middle of its edges."""
    for edge in face.OuterWire.Edges:
        a, b = edge.ParameterRange
        p = edge.valueAt((a + b) / 2.0)
        side = edge.tangentAt((a + b) / 2.0).cross(_direction(face, p))
        for step in (1e-1, -1e-1, 1e-2, -1e-2):
            q = face.Surface.value(*face.Surface.parameter(p + side * step))
            if face.isInside(q, 1e-6, True):
                yield q
                break


def _at(new, place, boxes):
    """The name of new's element at place (each point on it, the same way there), else None."""
    kind, spots = place
    for i, (el, bb) in enumerate(_boxed(new, kind, boxes), 1):
        for p, way in spots:
            if not _on(p, el, bb, TOL):
                break
            if way is not None:
                now = _direction(el, p)
                if way.cross(now).Length > 1e-5 or (kind == "Face" and way.dot(now) < 0):
                    break
        else:
            return "%s%d" % (kind, i)
    return None


def _found(shape, sub, new, boxes):
    """The name in new of shape's element sub: the same place and direction, else None."""
    place = _place(shape, sub)
    try:
        return _at(new, place, boxes) if place is not None else None
    except Exception as err:
        _log("found", err)
        return None


def _names(obj):
    """[(property, items)] of the element names obj keeps as text beside its picks (setbacks, a second thickness)."""
    out = []
    for prop in obj.PropertiesList:
        try:
            if obj.getTypeIdOfProperty(prop) == "App::PropertyStringList":
                items = list(getattr(obj, prop))
                if items and all(TOKEN.match(i) for i in items):
                    out.append((prop, items))
        except Exception:
            continue
    return out


def _lies_on(points, shape, kind, boxes):
    """True when each point is on one of shape's faces (or edges, vertexes)."""
    rows = _boxed(shape, kind, boxes)
    return all(any(_on(p, el, bb, 1e-4) for el, bb in rows) for p in points)


def _made_by(obj, sub, dead, boxes):
    """True when a deleted feature made the face, edge or vertex sub of obj, a feature that stays.

    An edge or vertex is also made by the features of the faces that meet there: where a cut goes through a round, the
    edge between them is gone with the round."""
    import Part
    from . import contextbar
    shape = obj.Shape
    el = shape.getElement(sub)
    faces = [sub]
    if not sub.startswith("Face"):
        around = shape.ancestorsOfType(el, Part.Face)
        faces = ["Face%d" % i for i, f in enumerate(shape.Faces, 1) if any(f.isSame(a) for a in around)]
    for name in faces:
        maker = contextbar.history_owner(obj, name)
        if maker is not None and maker.Name in dead:
            return True
    # not every name says so (the end edge of a round is named after the solid below): it is there with the deleted
    # feature, and not before it
    kind = ELEMENT.match(sub).group(1)
    points = contextbar._samples(el)
    for name in dead:
        d = obj.Document.getObject(name)
        if not points or d is None or not contextbar._solid_feature(d) or "Invalid" in d.State:
            continue
        if _lies_on(points, d.Shape, kind, boxes):
            below = _below(d, dead)
            if below is None or not _lies_on(points, below.Shape, kind, boxes):
                return True
    return False


class _Tied(Exception):
    """obj is built on a deleted feature."""


def _new_links(obj, dead, boxes):
    """[(property, new value)] that put obj's picks on what stays; _Tied when it is built on a deleted feature."""
    from . import contextbar, refpattern
    out = []
    source = target = None
    if getattr(refpattern.pattern_of(obj), "Name", None) in dead:
        raise _Tied(refpattern.COPIES)
    for prop, kind, refs in _links(obj):
        if not any(o.Name in dead for o, _s in refs):
            for o, subs in refs:
                for sub in subs:
                    if ELEMENT.match(_leaf(sub)) and contextbar._solid_feature(o) and "Invalid" not in o.State \
                            and _made_by(o, _leaf(sub), dead, boxes):
                        raise _Tied(prop)
            continue
        if prop == "ExternalGeometry" or kind not in LINK_SUBS + LINK_LISTS:
            raise _Tied(prop)
        new = []
        for o, subs in refs:
            if o.Name not in dead:
                new.append((o, tuple(subs)))
                continue
            below = _below(o, dead) if contextbar._solid_feature(o) else None
            if below is None or "Invalid" in o.State:
                raise _Tied(prop)
            if not [x for x in subs if x]:
                if prop == "Base" and getattr(obj, "UseAllEdges", False):
                    new.append((below, ()))
                    continue
                raise _Tied(prop)
            want = [_found(o.Shape, _leaf(x), below.Shape, boxes) for x in subs]
            if None in want or len(set(want)) != len(set(subs)):
                raise _Tied(prop)
            new.append((below, tuple(want)))
            if any(_made_by(below, w, dead, boxes) for w in want):
                raise _Tied(prop)
            source, target = o, below
        if kind in LINK_SUBS:
            out.append((prop, (new[0][0], list(new[0][1]))))
        else:
            out.append((prop, new))
    if source is not None:
        for prop, items in _names(obj):
            def swap(m):
                name = _found(source.Shape, m.group(0), target.Shape, boxes)
                if name is None:
                    raise _Tied(prop)
                return name
            texts = [TOKEN.sub(swap, i) for i in items]
            if texts != items:
                out.append((prop, texts))
    return out


def _reach(target):
    """Everything that links to target, straight or through others, in that order: [(object, used)]."""
    from . import confirmdelete
    out, seen, todo = [], {target.Name}, [target]
    while todo:
        cur = todo.pop(0)
        for obj in confirmdelete.users(cur):
            if obj.Name not in seen:
                seen.add(obj.Name)
                todo.append(obj)
                out.append((obj, cur))
    return out


def children(target):
    """confirmdelete.dependents(target) without the features that only came after it."""
    from . import confirmdelete, refpattern
    if not on():
        return confirmdelete.dependents(target)
    try:
        rows = _reach(target)
        dead, boxes = {target.Name}, {}
        grew = True
        while grew:
            grew = False
            for obj, _used in rows:
                if obj.Name in dead:
                    continue
                try:
                    _new_links(obj, dead, boxes)
                except _Tied:
                    dead.add(obj.Name)
                    grew = True
        return [(o, used) for o, used in rows if o.Name in dead and not confirmdelete._helper(o)
                and refpattern.pattern_of(o) is None]       # a patterned plane is no item of its own
    except Exception as err:
        _log("children", err)
        return confirmdelete.dependents(target)


def plan(gone):
    """[(object name, property, value, placement)] for the features that stay and have picks on a deleted one."""
    if not on() or not gone:
        return []
    from . import confirmdelete
    out = []
    dead = {o.Name for o in gone}
    seen = set()
    for g in gone:
        for obj in confirmdelete.users(g):
            if obj.Name in dead or obj.Name in seen:
                continue
            seen.add(obj.Name)
            try:
                rows = _new_links(obj, dead, {})
            except _Tied:
                continue            # Delete child features is off: it stays with its error, as before
            except Exception as err:
                _log("plan", err)
                continue
            if rows:
                place = obj.Placement if getattr(obj, "AttachmentSupport", None) else None
                out.append((obj, rows, place))
    return out


def remember(gone):
    """[(object, property, type, [(link, sub, place, signature, history name)], placement)]: the picks of the features after
    the deleted ones, on the features that stay. Their names can change with the deleted feature (Edge7 was named as an
    edge that a chamfer had shortened); follow() finds them again by their place."""
    if not on() or not gone:
        return []
    from . import confirmdelete, picksgeo
    out = []
    dead = {o.Name for o in gone}
    for body in {b.Name: b for b in (confirmdelete.body_of(o) for o in gone) if b is not None}.values():
        group = list(body.Group)
        for obj in group[min(i for i, o in enumerate(group) if o.Name in dead):]:
            if obj.Name in dead:
                continue
            for prop, kind, refs in _links(obj):
                if prop == "ExternalGeometry" or kind not in LINK_SUBS + LINK_LISTS:
                    continue
                picks = []
                for o, subs in refs:
                    if o.Name in dead or "Invalid" in o.State or not hasattr(o, "Shape"):
                        picks = []
                        break
                    for sub in subs:
                        leaf = _leaf(sub)
                        place = _place(o.Shape, leaf)
                        sig = picksgeo.signature(o.Shape, leaf) if place and not leaf.startswith("Vertex") else None
                        picks.append((o, sub, place, sig, picksgeo._mapped(o.Shape, leaf) if sig is not None else None))
                if any(pick[2] is not None for pick in picks):
                    out.append((obj, prop, kind, picks, obj.Placement if prop == "AttachmentSupport" else None))
    return out


def _again(obj, prop, kind, picks, place):
    """Sets obj's lost picks again, found by their place. True when it changed something."""
    from . import confirmdelete, picksgeo
    now = [(o, sub) for o, subs in confirmdelete._refs(getattr(obj, prop)) for sub in subs]
    if len(now) != len(picks) or not any("?" in str(sub) for _o, sub in now):
        return False
    new = []
    for (o, sub), (was, _old, spot, sig, history) in zip(now, picks):
        if o is not was or "Invalid" in o.State:
            return False                # its base is not built yet: the next round
        if "?" in str(sub):
            if spot is None:
                return False
            name = _at(o.Shape, spot, {})
            if name is None and sig is not None:
                name = picksgeo.match_near(o.Shape, sig)
                if name is not None and not picksgeo._allowed(history, o.Shape, name, False, obj, prop, _leaf(sub), True):
                    name = None
            if name is None:
                return False            # it is not there: the feature keeps its error
            sub = name
        new.append((o, sub))
    groups = []
    for o, sub in new:
        if groups and groups[-1][0] is o:
            groups[-1][1].append(sub)
        else:
            groups.append((o, [sub]))
    if kind in LINK_SUBS:
        setattr(obj, prop, (groups[0][0], groups[0][1]))
    else:
        setattr(obj, prop, [(o, tuple(subs)) for o, subs in groups])
    if place is not None:
        _keep_place(obj, place)
    return True


def follow(memo, doc):
    """Rebuilds after the deletion and finds the picks of remember() again. A feature that fails stops the ones after it,
    so each round goes on from there: together they are about one rebuild."""
    if not memo:
        return
    for _round in range(len(memo) + 1):
        doc.recompute()
        changed = False
        for obj, prop, kind, picks, place in memo:
            try:
                changed = _again(obj, prop, kind, picks, place) or changed
            except Exception as err:
                _log("follow %s.%s" % (obj.Name, prop), err)
        if not changed:
            break


def _same(obj, prop, value):
    try:
        from . import confirmdelete
        return confirmdelete._refs(getattr(obj, prop)) == confirmdelete._refs(value) if not isinstance(value[0], str) \
            else list(getattr(obj, prop)) == value
    except Exception:
        return False


def _keep_place(obj, place):
    """An attached sketch or plane stays where it is: the solid below can have another origin than the deleted one."""
    obj.positionBySupport()
    if obj.Placement.isSame(place, 1e-7) or any(p.startswith(".AttachmentOffset") or p.startswith("AttachmentOffset")
                                                for p, _e in obj.ExpressionEngine):
        return
    frame = obj.Placement.multiply(obj.AttachmentOffset.inverse())
    obj.AttachmentOffset = frame.inverse().multiply(place)
    obj.positionBySupport()


def retarget(rows):
    """Puts the picks of plan() in place (inside the caller's Undo step)."""
    for obj, links, place in rows:
        for prop, value in links:
            try:
                if not _same(obj, prop, value):
                    setattr(obj, prop, value)
            except Exception as err:
                _log("retarget %s.%s" % (obj.Name, prop), err)
        if place is not None:
            try:
                _keep_place(obj, place)
            except Exception as err:
                _log("place %s" % obj.Name, err)
