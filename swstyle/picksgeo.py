# SPDX-License-Identifier: LGPL-2.1-or-later
"""Picked edges and faces by their geometry, to pick them again after the tree changed.

SolidWorks keeps a fillet's or chamfer's edges when a feature is reordered, suppressed and brought
back. FreeCAD names them (Edge4) and its naming can lose or swap them when the base under the
feature changes. signature() records where a pick is (a point in its middle, its direction or
normal, its size); match() finds the edge or face of the new base that holds that point and runs
the same way, the closest in size first.

1096: a pick is only found again on the SAME element (lostrefs: same birth in FreeCAD's element
history). When the picked face or edge was deleted, a look-alike nearby (another pocket's floor,
another hole's rim) is not taken: the feature keeps its error and asks for the pick again, as
SolidWorks does."""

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

TOL = 1e-5


def signature(shape, sub):
    """('Edge'|'Face', point, direction, size) for shape's sub-element, or None."""
    try:
        el = shape.getElement(sub)
    except Exception:
        return None
    try:
        if sub.startswith("Edge"):
            a, b = el.ParameterRange
            m = (a + b) / 2.0
            return ("Edge", el.valueAt(m), el.tangentAt(m), el.Length)
        if sub.startswith("Face"):
            u0, u1, v0, v1 = el.ParameterRange
            p = el.valueAt((u0 + u1) / 2.0, (v0 + v1) / 2.0)
            if not el.isInside(p, TOL, True):
                p = el.CenterOfMass
                if not el.isInside(p, TOL, True):
                    p = _on_face(el)
            return ("Face", p, el.normalAt(*el.Surface.parameter(p)), el.Area)
    except Exception:
        return None
    return None


def _on_face(face):
    """A point on a face whose middles are both in a hole of it (a ring): in the middle of its largest triangle."""
    points, triangles = face.tessellate(0.1)
    size = lambda t: (points[t[1]] - points[t[0]]).cross(points[t[2]] - points[t[0]]).Length
    a, b, c = (points[i] for i in max(triangles, key=size))
    return face.Surface.value(*face.Surface.parameter((a + b + c) / 3.0))


def _parallel(a, b):
    try:
        return abs(abs(a.normalize().dot(b.normalize())) - 1.0) < 1e-6
    except Exception:
        return False


def _elements(shape, kind, seen):
    """[(edge or face, its box a little larger, its size)] of shape. seen: a dictionary that keeps them for the next pick."""
    if seen is None:
        seen = {}
    if kind not in seen:
        rows = seen[kind] = []
        for el in (shape.Edges if kind == "Edge" else shape.Faces):
            try:
                box = el.BoundBox
                box.enlarge(0.01 + 0.5 * box.DiagonalLength)     # it comes from the display mesh, which cuts curves short
                rows.append((el, box if box.isValid() else None, el.Length if kind == "Edge" else el.Area))
            except Exception:
                rows.append((el, None, None))
    return seen[kind]


def match(shape, sig, seen=None):
    """The sub-element name in shape that is sig's pick, or None. seen: a dictionary to give again for shape's next pick."""
    kind, point, direction, size = sig
    best = None
    vertex = None
    try:
        import Part
        vertex = Part.Vertex(point)
    except Exception:
        return None
    for i, (el, box, got) in enumerate(_elements(shape, kind, seen)):
        try:
            if box is not None and not box.isInside(point) or el.distToShape(vertex)[0] > TOL:
                continue
            if kind == "Edge":
                d = el.tangentAt(el.Curve.parameter(point))
            else:
                d = el.normalAt(*el.Surface.parameter(point))
            if got is None or not _parallel(d, direction):
                continue
            score = abs(got - size)
            if best is None or score < best[0]:
                best = (score, "%s%d" % (kind, i + 1))
        except Exception:
            continue
    return best[1] if best else None


def dressups(objs):
    """[(feature, base, [(sub, signature)])] for the fillets, chamfers and drafts among objs."""
    out = []
    for obj in objs:
        try:
            if not obj.isDerivedFrom("PartDesign::DressUp") or "Invalid" in obj.State:
                continue
            base, subs = obj.Base
        except Exception:
            continue
        if base is None or not subs:
            continue
        key = (obj.Document.Name, obj.Name)
        if "Invalid" in base.State:
            # a failed base keeps an old shape: its faces are not the picks. The picks as they were
            # when it last built (a shell moved below a rib that then failed, and moved back)
            sigs = _good.get(key)
            if sigs:
                out.append((obj, base, sigs))
            continue
        sigs = [(sub, signature(base.Shape, sub)) for sub in subs]
        if all(s is not None for _sub, s in sigs):
            _good[key] = sigs
            _good_maps[key] = [_mapped(base.Shape, sub) for sub in subs]
            out.append((obj, base, sigs))
    return out


_good = {}      # (document, feature) -> its picks' signatures the last time its base built
_good_maps = {}  # (document, feature) -> its picks' history names (lostrefs) at that time


def _mapped(shape, sub):
    try:
        from . import lostrefs
        return lostrefs.mapped(shape, sub)
    except Exception:
        return None


def _allowed(old_map, shape, sub, exact, obj=None, prop="", old_sub="", quiet=False):
    """lostrefs's rule: sub may stand for the remembered pick (see lostrefs)."""
    try:
        from . import lostrefs
    except Exception:
        return exact            # no guard module: only exact matches
    if quiet:
        verdict = lostrefs.same(old_map, shape, sub)
        return verdict is True or (verdict is None and exact)
    return lostrefs.allow(old_map, shape, sub, exact, "picksgeo", getattr(obj, "Label", ""), prop, old_sub)


def _is_gone(obj, prop):
    """(0.5.5 reliable edits) The element's history says a pick of this link is gone from the model."""
    try:
        from . import persistrefs
        return persistrefs.is_gone(obj, prop)
    except Exception:
        return False


def _is_right(obj, prop):
    """(0.5.5 reliable edits) The picks of this link are on their elements: obj fails for another reason."""
    try:
        from . import persistrefs
        return persistrefs.still_right(obj, prop)
    except Exception:
        return False


def found_again(obj, base_shape, sigs, quiet=True):
    """[sub] for obj's remembered dress-up picks on base_shape, None where a pick is not found or is
    another element (lostrefs)."""
    maps = _good_maps.get((obj.Document.Name, obj.Name)) or [None] * len(sigs)
    out, seen = [], {}
    for (sub, sig), old_map in zip(sigs, maps):
        got = match(base_shape, sig, seen)
        exact = got is not None
        if got is None:
            got = match_near(base_shape, sig, seen=seen)
        if got is not None and not _allowed(old_map, base_shape, got, exact, obj, "Base", sub, quiet):
            got = None
        out.append(got)
    return out


def forget(obj):
    """(0.5.5 reliable edits) An Undo, Redo or Cancel put other picks back into obj."""
    key = (obj.Document.Name, obj.Name)
    for d in (_good, _good_maps, _links_good):
        d.pop(key, None)


def remembered(obj):
    """The picks' signatures of obj from when its base last built, or None."""
    return _good.get((obj.Document.Name, obj.Name))


def same(shape, sub, sig):
    """True when shape's sub is still sig's pick."""
    got = signature(shape, sub)
    return got is not None and match(shape, sig) == sub


def repick(saved):
    """Pick each feature's edges again where they no longer are the edges it had. Returns the
    features changed."""
    changed = []
    for obj, _old_base, sigs in saved:
        try:
            base, subs = obj.Base
            if base is None or "Invalid" in base.State:
                continue        # an old shape: matching on it would pick the wrong faces
            if _is_gone(obj, "Base"):
                continue        # its error stays: what is there now is another edge
            if len(subs) != len(sigs):
                continue        # remembered with other picks (one was gone then): writing them would drop one
            # where they are now: exact, else (an earlier feature changed size) the nearest like
            # edge; either only when it is the same element (1096: never another hole's)
            want = found_again(obj, base.Shape, sigs, quiet=False)
            if None in want:
                continue
            if list(subs) == want and "Invalid" not in obj.State:
                continue
            if list(subs) != want and _is_right(obj, "Base"):
                continue        # a chamfer too large for its hole must not go to the next one
            # (the same names on a failed feature: FreeCAD kept the names' history from the base it
            # had before the move, "Invalid edge link: ;#45:1;:H522,E.Edge1". Set again, they are
            # these edges of the base it has now.)
            obj.Base = (base, want)
            changed.append(obj)
        except Exception:
            continue
    return changed


# ---- any feature's picked faces and edges (Wrap, Split Line, Variable Fillet, ...) ---------------
# SolidWorks keeps a feature's picks through a modest size change of an earlier feature (an extrude
# 10% deeper): the face that moved is still the face picked. FreeCAD loses its name ("?Face32").
# The picks of every feature's face/edge links are remembered by geometry when the feature builds,
# and found again on the new shape: where the point still lies on a face, as match(); else the
# nearest face of the same kind that runs the same way and is close in size.

_links_good = {}     # (document, feature) -> {property: [(object name, sub, signature)]}


def picked_anew(obj, prop):
    """The user picked again in this link, or obj is new and has a deleted feature's name: where the picks were before
    is no place to look for them when obj can't be made (a fillet edited to another edge went back to the first one)."""
    key = (obj.Document.Name, obj.Name)
    if prop == "Base":
        _good.pop(key, None)
        _good_maps.pop(key, None)
    _links_good.get(key, {}).pop(prop, None)
SKIP = ("AttachmentSupport", "Support", "ExpressionEngine", "Profile", "ReferenceAxis", "Spine")


def _link_props(obj):
    out = []
    for p in obj.PropertiesList:
        if p in SKIP:
            continue
        try:
            t = obj.getTypeIdOfProperty(p)
        except Exception:
            continue
        if t in ("App::PropertyLinkSub", "App::PropertyLinkSubList", "App::PropertyLinkSubGlobal",
                 "App::PropertyLinkSubListGlobal"):
            out.append((p, t))
    return out


def _pairs(value):
    """[(object, sub)] of a LinkSub or LinkSubList value."""
    out = []
    if not value:
        return out
    if isinstance(value, tuple) and len(value) == 2 and hasattr(value[0], "Name"):
        value = [value]
    for item in value:
        try:
            o, subs = item
        except Exception:
            continue
        if isinstance(subs, str):
            subs = [subs]
        for s in subs or ():
            out.append((o, s))
    return out


def _clean(sub):
    return sub.split(".")[-1].lstrip("?")


def remember_links(objs):
    """Remembers the face/edge picks of the built features among objs (not the fillets: dressups())."""
    for obj in objs:
        try:
            if "Invalid" in obj.State or obj.isDerivedFrom("PartDesign::DressUp"):
                continue
            key = (obj.Document.Name, obj.Name)
            rec = {}
            for p, _t in _link_props(obj):
                got = []
                for o, sub in _pairs(getattr(obj, p)):
                    s = _clean(sub)
                    if not (s.startswith("Face") or s.startswith("Edge")) or o is None or "Invalid" in o.State:
                        got = None
                        break
                    sig = signature(o.Shape, s)
                    if sig is None:
                        got = None
                        break
                    got.append((o.Name, s, sig, _rel(o.Shape, sig[1]), _mapped(o.Shape, s)))
                if got:
                    rec[p] = got
            if rec:
                _links_good[key] = rec
        except Exception:
            continue


def _rel(shape, point):
    """point as a fraction of shape's bounding box on each axis (a top edge stays at the top)."""
    bb = shape.BoundBox
    out = []
    for p, lo, size in ((point.x, bb.XMin, bb.XLength), (point.y, bb.YMin, bb.YLength), (point.z, bb.ZMin, bb.ZLength)):
        out.append((p - lo) / size if size > 1e-9 else 0.5)
    return tuple(out)


def match_near(shape, sig, rel=None, seen=None):
    """match(), or else the nearest element of sig's kind that runs the same way, close in size.
    Only a clear winner is taken: when two are about as near, None (the error stays, as the feature
    can't tell them apart). rel (where the pick sat in its shape's box) is kept for later use."""
    seen = {} if seen is None else seen
    exact = match(shape, sig, seen)
    if exact:
        return exact
    kind, point, direction, size = sig
    rel_box = rel
    try:
        import Part
        vertex = Part.Vertex(point)
    except Exception as _fw_err:
        _fw_log("picksgeo.py:252", _fw_err)
        return None
    scored = []
    for i, (el, _box, got) in enumerate(_elements(shape, kind, seen)):
        try:
            rel = abs(got - size) / max(size, 1e-9)
            if rel > 0.6:
                continue
            near = el.distToShape(vertex)
            dist, foot = near[0], near[1][0][0]
            if kind == "Edge":
                d = el.tangentAt(el.Curve.parameter(foot))
            else:
                d = el.normalAt(*el.Surface.parameter(foot))
            if not _parallel(d, direction):
                continue
            if kind == "Face" and d.dot(direction) < 0:
                continue          # a face that faces the other way is not the one picked
            score = dist + rel * max(size, 1.0) ** (0.5 if kind == "Face" else 1.0)
            scored.append((score, "%s%d" % (kind, i + 1), dist))
        except Exception as _fw_err:
            _fw_log("picksgeo.py:275", _fw_err)
            continue
    if not scored:
        return None
    scored.sort()
    best = scored[0]
    if len(scored) > 1 and scored[1][0] < best[0] * 2.0 + 1e-6:
        return None             # two about as near: a guess could build on the wrong one; leave the error
    lim = max(shape.BoundBox.DiagonalLength * 0.25, 1.0)
    return best[1] if best[2] <= lim else None


def repick_links(objs):
    """Sets the remembered picks again, found on the shapes as they are now. Returns the changed."""
    changed = []
    for obj in objs:
        rec = _links_good.get((obj.Document.Name, obj.Name))
        if not rec:
            continue
        for p, items in rec.items():
            try:
                if _is_gone(obj, p) or len(_pairs(getattr(obj, p))) != len(items):
                    continue
                t = obj.getTypeIdOfProperty(p)
                doc = obj.Document
                new = []
                for item in items:
                    oname, sig = item[0], item[2]
                    rel = item[3] if len(item) > 3 else None
                    old_map = item[4] if len(item) > 4 else None
                    o = doc.getObject(oname)
                    if o is None or "Invalid" in o.State:
                        new = None
                        break
                    exact = match(o.Shape, sig)
                    m = exact or match_near(o.Shape, sig, rel)
                    if m is not None and not _allowed(old_map, o.Shape, m, exact is not None, obj, p, item[1]):
                        m = None        # 1096: another element; the feature keeps its error
                    if m is None:
                        new = None
                        break
                    new.append((o, m))
                if not new:
                    continue
                if [(o.Name, m) for o, m in new] != [(o.Name, _clean(s)) for o, s in _pairs(getattr(obj, p))] and \
                        _is_right(obj, p):
                    continue
                if t in ("App::PropertyLinkSub", "App::PropertyLinkSubGlobal"):
                    value = (new[0][0], [m for _o, m in new])
                else:
                    groups = []
                    for o, m in new:
                        if groups and groups[-1][0] is o:
                            groups[-1][1].append(m)
                        else:
                            groups.append((o, [m]))
                    value = [(o, tuple(ms)) for o, ms in groups]
                setattr(obj, p, value)
                changed.append(obj)
            except Exception:
                continue
    return changed
