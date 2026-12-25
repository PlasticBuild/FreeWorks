# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' reorder by drag in the FeatureManager tree.

Drag a feature up or down the tree and drop it: it moves there, with the sketch it uses (the
sketch sits under it in the tree), and the part rebuilds in the new order. A drop where the
feature would come before something it is built on, or after something built on it, is refused
as SolidWorks refuses it (the no-entry pointer and a message saying what it depends on).

FreeCAD keeps a body's order in Body.Group and chains its solid features through BaseFeature;
the body rewires that chain itself when a feature is taken out and put back in (as FreeCAD's own
Move Feature In Tree does), so BaseFeature is not a dependency here. Everything else a feature
links to (its sketch, a face it is attached to, an expression) is.
"""

import re

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import FreeCAD as App

BODY = "PartDesign::Body"


def body_of(obj):
    try:
        for parent in obj.InList:
            if parent.TypeId == BODY and obj in parent.Group:
                return parent
    except Exception as _fw_err:
        _fw_log("reorder.py:37", _fw_err)
    return None


PICK_FIELDS = ("Base", "NeutralPlane", "PullDirection", "Faces")


def _picks(obj, base):
    """[(field, sub)] of obj's picks on base: a Fillet's, Chamfer's or Draft's Base edges, and the
    Faces of FreeWorks' own features (Dome, Move Face, Split Line...)."""
    out = []
    for name in PICK_FIELDS:
        try:
            value = getattr(obj, name, None)
        except Exception:
            continue
        if isinstance(value, tuple) and len(value) == 2 and hasattr(value[0], "Name"):
            value = [value]
        if not isinstance(value, (list, tuple)):
            continue
        for item in value:
            try:
                o, subs = item
            except Exception:
                continue
            if o is not base:
                continue
            for sub in ([subs] if isinstance(subs, str) else list(subs or ())):
                if sub:
                    out.append((name, sub))
    return out


def _picks_on(obj, base):
    """True when obj picks faces or edges of base: then base is its parent, as in SolidWorks, and
    not only the body's chain."""
    return bool(_picks(obj, base))


def _uses(obj):
    """What obj is built on (not the BaseFeature chain the body keeps)."""
    base = getattr(obj, "BaseFeature", None)
    return [d for d in obj.OutList if d is not base or _picks_on(obj, d)]


def _made_by(obj):
    """The features that made the edges and faces obj picks: its parents as SolidWorks has them,
    whatever feature FreeCAD links the picks to (a chamfer on a cut's rim, picked after a fillet,
    is linked to the fillet; the cut made the rim)."""
    try:
        from . import suppress
    except Exception:
        return []
    try:
        return [d for d in suppress._links(obj) if d is not obj and suppress._solid_feature(d)]
    except Exception:
        return []
    finally:
        suppress._elements.clear()


def unit(obj):
    """obj and the sketches only it uses, which go with it (they sit under it in the tree)."""
    body = body_of(obj)
    if body is None:
        return [obj]
    group = list(body.Group)
    out = []
    for d in _uses(obj):
        if d in group and d.isDerivedFrom("Sketcher::SketchObject") and \
                all(u is obj or u is body or u.TypeId in ("App::Origin",) or u.isDerivedFrom("App::DocumentObjectGroup")
                    for u in d.InList):
            out.append(d)
    out.sort(key=group.index)
    return out + [obj]


def new_order(objs, target, after):
    """The body's Group with objs' units moved before (or after) target's unit, or None."""
    objs = [o for o in objs if o is not None]
    if not objs or target is None:
        return None
    body = body_of(target)
    if body is None or any(body_of(o) is not body for o in objs):
        return None
    group = list(body.Group)
    moving = []
    for o in sorted(objs, key=group.index):
        for e in unit(o):
            if e not in moving:
                moving.append(e)
    if target in moving:
        return None
    rest = [o for o in group if o not in moving]
    tu = [e for e in unit(target) if e in rest]
    at = rest.index(tu[-1]) + 1 if after else rest.index(tu[0])
    return rest[:at] + moving + rest[at:]


def problem(order):
    """Why the order cannot be built (the first feature that would come before what it uses), or ''."""
    if order is None:
        return "Features can only move within their own body."
    place = {o.Name: i for i, o in enumerate(order)}

    def shown(o):
        """The tree's row for o: a sketch sits under the feature built on it."""
        if o.isDerivedFrom("Sketcher::SketchObject"):
            for u in o.InList:
                if u in order and o in unit(u):
                    return u.Label
        return o.Label
    for i, o in enumerate(order):
        for d in _uses(o):
            if d.Name in place and place[d.Name] > i and not _picks_found(o, d, order[:i]) \
                    and _support_face(o, d, order[:i]) is None:
                return "%s cannot come before %s: it is built on it." % (shown(o), shown(d))
        for d in o.OutList:
            if place.get(d.Name, -1) > i and not _comes_along(o, d, order[:i]):
                return "%s cannot come before %s: it is built on it." % (shown(o), shown(d))
        for d in _made_by(o):
            if d.Name in place and place[d.Name] > i:
                return "%s cannot come before %s: it is built on it." % (shown(o), shown(d))
    return ""


def _picks_found(obj, base, before):
    """True when obj only picks faces or edges of its chain base, and the solid it would be built
    on in the new order still has them: SolidWorks moves a shell or a fillet back above a feature
    that came after its faces (Shell1 below Rib1 and back), as only the picks tie them."""
    if base is not getattr(obj, "BaseFeature", None):
        return False
    solids = [o for o in before if o.isDerivedFrom("PartDesign::Feature") and o.TypeId != BODY]
    if not solids:
        return False
    try:
        from . import picksgeo
        subs = [sub.split(".")[-1].lstrip("?") for _f, sub in _picks(obj, base)]
        shape = solids[-1].Shape
        if "Invalid" in base.State:
            sigs = [sig for _sub, sig in (picksgeo.remembered(obj) or [])]
        else:
            sigs = [picksgeo.signature(base.Shape, sub) for sub in subs]
        if not sigs or None in sigs:
            return False
        return all(picksgeo.match(shape, sig) is not None for sig in sigs)
    except Exception:
        return False


def _support_face(sketch, base, before):
    """(solid, face name): the feature above sketch in the new order that still has the face sketch is
    drawn on, picked on base (a later feature). SolidWorks ties a sketch to the face, not to the
    feature it was picked on: Cut-Extrude1 drawn on the top face moves up above Fillet1, onto the
    top face of Boss-Extrude1. None when sketch is not on base's face or the face is not there."""
    try:
        if not sketch.isDerivedFrom("Sketcher::SketchObject"):
            return None
        support = list(sketch.AttachmentSupport or [])
    except Exception:
        return None
    if len(support) != 1 or support[0][0] is not base:
        return None
    subs = [x for x in (support[0][1] or []) if x]
    if len(subs) != 1 or not subs[0].startswith("Face"):
        return None
    solids = [o for o in before if o.isDerivedFrom("PartDesign::Feature") and o.TypeId != BODY]
    if not solids:
        return None
    try:
        from . import picksgeo
        sig = picksgeo.signature(base.Shape, subs[0])
        if sig is None:
            return None
        name = picksgeo.match(solids[-1].Shape, sig)
        return (solids[-1], name) if name else None
    except Exception:
        return None


def _reattach(order):
    """Sketches moved above the feature they were drawn on go onto the same face of the feature now
    above them."""
    for i, o in enumerate(order):
        try:
            support = list(o.AttachmentSupport or []) if o.isDerivedFrom("Sketcher::SketchObject") else []
        except Exception:
            continue
        if len(support) != 1 or support[0][0] not in order or order.index(support[0][0]) < i:
            continue
        got = _support_face(o, support[0][0], order[:i])
        if got is not None:
            o.AttachmentSupport = [(got[0], got[1])]


LINKS = ("App::PropertyLinkSub", "App::PropertyLinkSubList", "App::PropertyLinkSubGlobal", "App::PropertyLinkSubListGlobal")


# what some features keep of their picks as plain text, by number: of the solid their Base is on, or with its name ("Pad:Face3")
TEXTS = ("MultiFaces", "OtherFaces", "SetbackVertices", "SetbackEdges", "CornerFirst", "SetbackRefNames", "FwInnerRimEdges", "HoleEndTarget")
NAME = re.compile(r"(?:\b(\w+):)?((?:Face|Edge|Vertex)[0-9]+)\b")


def _links(obj):
    """[(property, its type, [(feature, [names])])] of obj's links to faces, edges and corners. Not the picks of a fillet,
    chamfer or draft and the Faces of FreeWorks' own features: those are found again after the rebuild."""
    out = []
    for prop in obj.PropertiesList:
        kind = obj.getTypeIdOfProperty(prop)
        if kind not in LINKS or prop == "Faces" or (prop == "Base" and obj.isDerivedFrom("PartDesign::DressUp")):
            continue
        value = getattr(obj, prop)
        rows = [value] if isinstance(value, tuple) else list(value or [])
        out.append((prop, kind, [(f, [names] if isinstance(names, str) else list(names)) for f, names in rows if f is not None]))
    return out


def _solid_above(before):
    return next((o for o in reversed(before) if o.isDerivedFrom("PartDesign::Feature") and o.TypeId != BODY), None)


def _same_on(feature, name, above):
    """The name on above, a feature further up, of the face or edge name of feature, else None. It can have another size
    there (a later cut takes a piece of it), it lies on the same surface or curve."""
    from . import picksgeo
    kind = name.rstrip("0123456789")
    if above is None or kind not in ("Face", "Edge", "Vertex"):
        return None
    if kind == "Vertex":
        return _corner(above.Shape, feature.Shape, name)
    sig = picksgeo.signature(feature.Shape, name)
    got = sig and picksgeo.match(above.Shape, sig)
    if not got:
        return None
    a, b = feature.Shape.getElement(name), above.Shape.getElement(got)
    a, b = (a.Surface, b.Surface) if sig[0] == "Face" else (a.Curve, b.Curve)
    return got if a.TypeId == b.TypeId and abs(getattr(a, "Radius", 0) - getattr(b, "Radius", 0)) < 1e-6 else None


def _corner(shape, own, name):
    """The corner of shape at the place of own's corner name, or None."""
    at = own.getElement(name).Point
    got = [i for i, v in enumerate(shape.Vertexes, 1) if (v.Point - at).Length < 1e-6]
    return "Vertex%d" % got[0] if len(got) == 1 else None


def _comes_along(obj, feature, before):
    """obj goes above feature: every face and edge it has from there is on the solid it comes after then, and no equation
    of it reads feature. Otherwise each would need the other one first, and the rebuild leaves both as they were."""
    if any(re.search(r"(?<![\w.])%s\.|<<%s>>\." % (feature.Name, re.escape(feature.Label)), text) for _p, text in obj.ExpressionEngine):
        return False
    above = _solid_above(before)
    return all(_same_on(feature, name, above) for _p, _kind, rows in _links(obj) for f, names in rows if f is feature
               for name in names if name)


def _in_a_ring(objs):
    """One of objs needs itself, by way of the others."""
    names = {o.Name for o in objs}
    needs = {o.Name: {d.Name for d in o.OutList} & names for o in objs}
    while True:
        free = {n for n, on in needs.items() if not on}
        if not free:
            return bool(needs)
        needs = {n: on - free for n, on in needs.items() if n not in free}


def _twin(shape, sig):
    """The one face or edge of shape that has the place, direction and size of sig (picksgeo.signature), else None. Both
    shapes are of the same rebuild, so that is the same face or edge; its names say nothing, each feature gives its own."""
    from . import picksgeo
    import Part
    kind, point, _direction, size = sig
    at, got = Part.Vertex(point), []
    for i, el in enumerate(shape.Faces if kind == "Face" else shape.Edges, 1):
        if abs((el.Area if kind == "Face" else el.Length) - size) > 1e-6 * max(1.0, size):
            continue
        if el.distToShape(at)[0] < 1e-6 and picksgeo.match(el, sig):
            got.append("%s%d" % (kind, i))
    return got[0] if len(got) == 1 else None


def _hold(old, order):
    """The picks go with the faces and edges, as in SolidWorks, not with the feature they were picked on. A feature that
    moves up takes its shape with it, and what the features it passes have made is no longer in it: what picked that there
    has it on the last of those features now. What moves above the feature it picked on has it on the solid it comes after
    now. Before the rebuild, which would lose them. A pick that isn't certain stays as it is."""
    from . import picksgeo
    solids = [o for o in old if o.isDerivedFrom("PartDesign::Feature") and o.TypeId != BODY]
    now = [o for o in order if o in solids]
    before = {}         # feature -> (the one that has all it had, the one it comes after now)
    for i, m in enumerate(solids):
        last = max(solids[:i + 1], key=now.index)
        if last is not m and "Invalid" not in m.State + last.State:
            at = now.index(m)
            before[m] = last, now[at - 1] if at else None

    def there(o, m, name, beside=False):
        """(feature, name there) of the pick of o, else None: it stays. beside: another pick of the same link goes there."""
        if m not in solids or not name:
            return None
        at = order.index(o)
        if order.index(m) > at:
            above = _solid_above(order[:at])
            got = _same_on(m, name, above)
            return got and (above, got)
        if m not in before or name.rstrip("0123456789") not in ("Face", "Edge", "Vertex"):
            return None
        last, above = before[m]
        if order.index(last) >= at:
            return None
        if name.startswith("Vertex"):
            got = None if not beside and above is not None and _corner(above.Shape, m.Shape, name) else _corner(last.Shape, m.Shape, name)
            return got and (last, got)
        sig = picksgeo.signature(m.Shape, name)
        if sig is None or _twin(m.Shape, sig) != name or not beside and above is not None and _twin(above.Shape, sig):
            return None
        got = _twin(last.Shape, sig)
        return got and (last, got)

    for o in order:
        try:
            done = _hold_named(o, there, solids, order, before)
        except Exception as error:
            _fw_log("reorder.py:hold named", error)
            continue
        for prop, kind, rows in _links(o):
            if prop in done:
                continue
            try:
                picks = [(f, x) for f, names in rows for x in names]
                to = [there(o, f, x) for f, x in picks]
                if not any(to):
                    continue
                if "List" not in kind and not all(to):      # one link, one feature: the rest goes along
                    to = [there(o, f, x, True) for f, x in picks]
                if prop == "ExternalGeometry":          # read-only, and each has its curve
                    from . import persistrefs
                    for i, got in enumerate(to):
                        if got:
                            persistrefs._ext_rewrite(o, i, got[1], got[0])
                elif "List" in kind:
                    setattr(o, prop, [got or pick for got, pick in zip(to, picks)])
                elif all(to):
                    setattr(o, prop, (to[0][0], [x for _f, x in to]))
            except Exception as error:
                _fw_log("reorder.py:hold", error)


def _text_picks(objs):
    """[(feature, its links and texts, the solid of its Base, {name: signature})] for the features with picks as text."""
    from . import picksgeo
    out = []
    for o in objs:
        links = {p: (kind, rows) for p, kind, rows in _links(o)}
        have = {p: getattr(o, p) for p in TEXTS if p in o.PropertiesList and getattr(o, p) and p != "HoleEndTarget"}
        if not have or len(links.get("Base", (0, ()))[1]) != 1 or "Invalid" in o.State:
            continue
        source, names = links["Base"][1][0]
        lines = [t for value in have.values() for t in value]
        used = {x for x in names if x} | {m.group(2) for t in lines for m in NAME.finditer(t)}
        out.append((o, links, have, source, {x: ("Vertex", source.Shape.getElement(x).Point) if x.startswith("Vertex")
                                             else picksgeo.signature(source.Shape, x) for x in used}))
    return out


def _give_back(saved):
    """The body takes a moved feature's links along by itself (to the solid above it now), without the texts: as they were."""
    for o, links, _have, _source, _sigs in saved:
        for prop, (kind, rows) in links.items():
            if prop != "ExternalGeometry" and rows and next((x for p, _k, x in _links(o) if p == prop), None) != rows:
                setattr(o, prop, [(f, x) for f, names in rows for x in names] if "List" in kind else rows[0])


def _follow_texts(saved):
    """After the rebuild: a feature that lost its picks gets them on the solid it comes after now. Returns the changed."""
    from . import elementrefs, picksgeo
    changed = []
    for o, links, have, _source, sigs in saved:
        base = o.BaseFeature
        if base is None or "Invalid" not in o.State or "Invalid" in base.State or None in sigs.values():
            continue
        new = {x: next(iter(["Vertex%d" % i for i, v in enumerate(base.Shape.Vertexes, 1) if (v.Point - sig[1]).Length < 1e-6]), None)
               if sig[0] == "Vertex" else picksgeo.match(base.Shape, sig) for x, sig in sigs.items()}
        if None in new.values() or len(set(new.values())) < len(new):
            continue
        for prop in (elementrefs.LINK, elementrefs.NAMES):
            if prop in o.PropertiesList:
                setattr(o, prop, [])
        o.Base = base, [new.get(x, x) for x in links["Base"][1][0][1]]
        for prop, value in have.items():
            setattr(o, prop, [NAME.sub(lambda m: (m.group(1) + ":" if m.group(1) else "") + new[m.group(2)], t) for t in value])
        changed.append(o)
    return changed


def _hold_named(o, there, solids, order, before):
    """The picks of a feature that has some of them as text (TEXTS), by the number they have on the solid its Base is on: that
    link and the texts go together or not at all, else a number means another face. Returns the properties that are done."""
    have = {p: getattr(o, p) for p in TEXTS if p in o.PropertiesList and getattr(o, p)}
    base = next((rows[0] for p, _kind, rows in _links(o) if p == "Base" and len(rows) == 1), None)
    if base is None and not have:
        return ()
    lines = [t for value in have.values() for t in ([value] if isinstance(value, str) else value)]
    known = {m.Name: m for m in solids}
    source, names = base if base is not None else (None, [])
    whole = base is not None and not any(names)             # the solid itself: a Shell that stays closed
    if not whole and not have:
        return ()
    new = {}                                                # (feature, name) -> (feature, name) after the move
    picks = [(source, x) for x in names if x]
    picks += [(known.get(m.group(1), source), m.group(2)) for t in lines for m in NAME.finditer(t)]
    if whole and source in solids:
        if order.index(source) > order.index(o):
            new[(source, "")] = _solid_above(order[:order.index(o)]), ""
        elif source in before and order.index(before[source][0]) < order.index(o):
            new[(source, "")] = before[source][0], ""
    for f in {f for f, _x in picks if f is not None}:
        mine = {x for g, x in picks if g is f}
        if (f, "") in new or any(there(o, f, x) for x in mine):
            got = {x: there(o, f, x, True) for x in mine}
            if not all(got.values()):
                return [p for p, _kind, _rows in _links(o)]     # it stays as it was, and says that its picks are gone
            new.update({(f, x): y for x, y in got.items()})
    if not new:
        return ()

    def text(m):
        f = known.get(m.group(1), source)
        got = new.get((f, m.group(2)))
        if got is None:
            return m.group(0)
        return ("%s:" % (got[0].Name if m.group(1) in known else m.group(1)) if m.group(1) else "") + got[1]
    done = []
    for prop, kind, rows in _links(o):
        if prop == "ExternalGeometry":
            continue
        to = [new.get((f, x)) for f, some in rows for x in some]
        if to and all(to):
            setattr(o, prop, to if "List" in kind else (to[0][0], [x for _f, x in to]))
            done.append(prop)
    for prop, value in have.items():
        now = NAME.sub(text, value) if isinstance(value, str) else [NAME.sub(text, t) for t in value]
        if now != value:
            setattr(o, prop, now)
    return done


def can_move(objs, target, after=False):
    order = new_order(objs, target, after)
    return order is not None and order != list(body_of(target).Group) and not problem(order)


def why_not(objs, target, after=False):
    order = new_order(objs, target, after)
    if order is not None and order == list(body_of(target).Group):
        return "The features are there already."
    if order is None and target is not None and body_of(target) is not None and \
            all(body_of(o) is body_of(target) for o in objs if o is not None):
        return "%s goes with %s: it cannot move next to itself." % (target.Label, objs[0].Label)
    return problem(order)


def _solids(body):
    return [o for o in body.Group if o.isDerivedFrom("PartDesign::Feature") and o.TypeId != BODY]


def move(objs, target, after=False):
    """Reorder (one Undo step) and rebuild. Returns True when the features moved."""
    order = new_order(objs, target, after)
    if order is None or problem(order) or order == list(body_of(target).Group):
        return False
    body = body_of(target)
    doc = body.Document
    old = list(body.Group)
    tip = body.Tip
    tip_at_end = bool(_solids(body)) and tip is _solids(body)[-1]
    moving = [o for o in order if o in set(old) and (o in objs or o in sum((unit(x) for x in objs), []))]
    from . import picksgeo
    saved = picksgeo.dressups(old)          # SolidWorks keeps a fillet's edges when it moves
    faces = _face_picks(old)
    texts = _text_picks(old)
    ring = _in_a_ring(old)
    doc.openTransaction("Reorder")
    try:
        for e in moving:
            body.removeObject(e)
        for e in moving:
            i = order.index(e)
            # next to what is in the body already: a block moved to the top has no row before it,
            # and the row after it may be one of the moving ones, not put back yet
            group = list(body.Group)
            before = next((order[j] for j in range(i - 1, -1, -1) if order[j] in group), None)
            if before is not None:
                body.insertObject(e, before, True)
            else:
                later = next((order[j] for j in range(i + 1, len(order)) if order[j] in group), None)
                if later is not None:
                    body.insertObject(e, later, False)
                else:
                    body.addObject(e)
        _reattach(order)
        _give_back(texts)
        _hold(old, order)
        if not ring and _in_a_ring(order):
            doc.abortTransaction()
            App.Console.PrintWarning("%s stays where it is: the features need each other.\n" % objs[0].Label)
            return False
        # the rollback bar stays where it was: at the end, or under the same feature
        solids = _solids(body)
        if tip_at_end and solids:
            body.Tip = solids[-1]
        elif tip is not None and tip in body.Group:
            body.Tip = tip
        doc.recompute()
        for _round in range(4):       # a repaired fillet renames the edges of the features after it
            if not picksgeo.repick(saved) and not _follow_faces(faces, body) and not _follow_texts(texts):
                break
            doc.recompute()
        _leave_folders(body, moving)
    except Exception:
        doc.abortTransaction()
        raise
    doc.commitTransaction()
    return [o.Name for o in body.Group] == [o.Name for o in order]


def _face_picks(objs):
    """[(feature, base name, [(sub, signature)])]: the Faces a FreeWorks feature picked on the
    feature it is built on (its BaseFeature), before the move."""
    from . import picksgeo
    out = []
    for obj in objs:
        base = getattr(obj, "BaseFeature", None)
        if base is None or "Faces" not in obj.PropertiesList or obj.isDerivedFrom("PartDesign::DressUp"):
            continue
        picks = [sub for f, sub in _picks(obj, base) if f == "Faces"]
        if not picks or any("?" in sub for sub in picks):       # a lost face's old number may be any face now
            continue
        try:
            shape = base.Shape
            got = []
            for sub in picks:
                plain = sub.split(".")[-1].lstrip("?")
                got.append((plain, picksgeo.signature(shape, plain), len(shape.Faces), shape.getElement(plain).Surface.TypeId,
                            picksgeo._mapped(shape, plain)))
        except Exception:
            continue
        if all(sig is not None for _s, sig, _n, _k, _m in got):
            out.append((obj, base.Name, got))
    return out


def _follow_faces(saved, body):
    """A feature now built on another feature (the move changed what is above it) picks the same
    faces on it, as SolidWorks keeps a pick when the tree is reordered. Returns the changed."""
    from . import picksgeo
    changed = []
    for obj, old_base, picks in saved:
        base = getattr(obj, "BaseFeature", None)
        if base is None or base.Name == old_base or "Invalid" in base.State:
            continue
        try:
            value = list(getattr(obj, "Faces", None) or [])
            if not value or any((item[0] if isinstance(item, tuple) else item) is base for item in value):
                continue
        except Exception:
            continue
        shape = base.Shape
        names = []
        for plain, sig, count, kind, old_map in picks:
            exact = picksgeo.match(shape, sig)
            name = exact or picksgeo.match_near(shape, sig)
            if name is not None and not picksgeo._allowed(old_map, shape, name, exact is not None, obj, "Faces", plain):
                name = None     # 1096: another face (history differs): no look-alike, and no number fallback
                break
            if name is None:
                # a Scale or Move Face above changed the face's size or place but not the part's
                # faces: the same face by number, when it is the same kind of surface
                try:
                    if len(shape.Faces) == count and shape.getElement(plain).Surface.TypeId == kind \
                            and picksgeo._allowed(old_map, shape, plain, False, obj, "Faces", plain):
                        name = plain    # (1096: only when its history says it is the same face)
                except Exception:
                    name = None
            if name is None:
                break
            names.append(name)
        if len(names) != len(picks):
            continue
        try:
            obj.Faces = [(base, tuple(names))]
            changed.append(obj)
        except Exception as error:
            _fw_log("reorder.py:follow faces", error)
    return changed


def _leave_folders(body, moving):
    """A feature dragged away from the rest of its folder leaves the folder (SolidWorks keeps a
    folder's features together)."""
    try:
        from . import treefolders
    except Exception:
        return
    group = [o.Name for o in body.Group]
    for folder in treefolders.folders(body.Document):
        names = [n for n in folder.Items if n in group]
        if not names:
            continue
        rows = sorted(group.index(n) for n in names)
        solids = [n for n in group if body.Document.getObject(n).isDerivedFrom("PartDesign::Feature")]
        feat = [n for n in solids if n in names]
        if not feat:
            continue
        span = solids[solids.index(feat[0]):solids.index(feat[-1]) + 1]
        strays = [n for n in span if n not in names]
        if not strays:
            continue
        # keep the larger run of the folder's features together, the moved ones go out
        out = [o.Name for o in moving if o.Name in names]
        if out:
            folder.Items = [n for n in folder.Items if n not in out]
