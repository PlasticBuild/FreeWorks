# SPDX-License-Identifier: LGPL-2.1-or-later
"""Up To Next of an extruded boss ends at a structural member, an end cap or a gusset that stands in its way.

FreeCAD's own "To first" looks at the solid of the extrude's Body and at nothing else: a boss went through a member up to
the solid behind it, without a message, or failed where there is no solid behind.

As in SOLIDWORKS, the next body is one that the whole outline runs into. The weldment's bodies that were made before the
boss count, each as it was then. When one of them comes before the solid, the boss keeps its reference in FwNextBody and
gets a plain depth (pmfields.is_up_to_next, so that its page goes on showing Up To Next); uptoends cuts it off at the
body's faces where they are not flat and square to the boss. The weldment makes its shapes again at every edit, so the boss
has no link to them: follow() looks again after each rebuild.

Direction 2 does the same on its own, with FwNextBody2, Type2 and Length2.

A boss in an older file ends where it did until something is changed on its page.
"""
import json

import FreeCAD as App
import Part

from . import nextside2

NEXT = "FwNextBody"
SECOND = "FwNextBody2"          # the same for Direction 2
SWITCH = "UpToNextMember"       # Mod/FreeWorks: off = only the solid of the extrude's own Body
NEAR = 1e-6
_SEEN = {}      # (document, extrude, direction) -> (what find() looked at, its shapes, the answer)


def _fw_log(site, err):
    App.Console.PrintLog("FreeCAD: %s: %s\n" % (site, err))


def enabled():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(SWITCH, True)


def _name(n):
    return SECOND if n == 2 else NEXT


def kept(obj, n=1):
    """{"ref": the body that Direction n of the extrude ends at, "at": how far each point of its outline goes}, or {}."""
    text = getattr(obj, _name(n), "") if obj is not None else ""
    if not text or getattr(obj, "Type2" if n == 2 else "Type", "") != "Length" or n == 2 and obj.SideType != "Two sides":
        return {}
    return json.loads(text)


def _keep(obj, value, n):
    name, text = _name(n), json.dumps(value) if value else ""
    if text == getattr(obj, name, ""):
        return
    for prop in [name] + [SECOND] * (n == 1 and _made_here(obj)):       # empty: Direction 2 looks at members too
        if prop not in obj.PropertiesList:
            obj.addProperty("App::PropertyString", prop, "FreeCAD", "The weldment's body that Up To Next ends at", 0, False, True)
    waiting = "Touched" in obj.State
    setattr(obj, name, text)
    if not waiting:                     # what changes its shape touches it by itself
        obj.purgeTouched()


def later(obj):
    """The first feature of the weldment that was made after the extrude. A member that is deleted, cut or moved there is
    whole when the extrude is made."""
    from . import wetrim
    return next((te for te in wetrim.chain(obj.Document) if wetrim.order(te) > obj.ID), None)


def _shape(obj, ref):
    """The body as it was before the extrude, in the coordinates of the extrude's Body. None when it is gone."""
    from . import weplace, weplates
    body = weplates.tip(obj.Document, ref, later(obj))
    if body is None or body.Shape.isNull():
        return None
    there = weplace.place_of(obj).inverse().multiply(weplace.place_of(obj.Document.getObject(body.Name)))
    return weplace.placed(body.Shape, there)


def faces(obj, n):
    """The faces of the body that Direction n ends at, for uptoends; [] when it does not end at one or this is gone."""
    ref = kept(obj, n).get("ref")
    shape = _shape(obj, ref) if ref else None
    return shape.Faces if shape is not None else []


def _spots(outline):
    """Points all over the outline's faces, also close to their edges."""
    out = []
    for face in outline:
        u0, u1, v0, v1 = face.ParameterRange
        grid = [face.valueAt(u0 + (u1 - u0) * (i + 0.5) / 7, v0 + (v1 - v0) * (k + 0.5) / 7) for i in range(7) for k in range(7)]
        out += [p for p in grid if face.isInside(p, 1e-7, False)]
        for wire in face.Wires:
            for edge in wire.Edges:
                for t in (0.02, 0.25, 0.5, 0.75, 0.98):
                    at = edge.FirstParameter + (edge.LastParameter - edge.FirstParameter) * t
                    p, along = edge.valueAt(at), edge.tangentAt(at)
                    side = along.cross(face.normalAt(0, 0)) * 1e-3
                    out += [q for q in (p + side, p - side) if face.isInside(q, 1e-7, False)][:1]
    return out


def _first(shape, spots, d, swept):
    """How far along d each point goes until it runs into the shape; None when one passes it. swept: the box
    that they go through."""
    from . import uptoends
    if not shape.BoundBox.intersect(swept):
        return None
    known = uptoends.ROUND + ("Part::GeomPlane",)
    walls = [f for f in shape.Faces if f.BoundBox.intersect(swept) and uptoends.facing(f, d) != 0.0]
    out = []
    for p in spots:
        best = None
        for face in walls:
            if face.Surface.TypeId in known:
                hits = [(t, face.Surface.parameter(p + d * t)) for t in uptoends._through(face, p, d)]
            else:
                line = Part.makeLine(p, p + d * ((face.BoundBox.Center - p).Length + face.BoundBox.DiagonalLength + 1.0))
                gap, pairs, _more = line.distToShape(face)
                hits = [((q[0] - p).dot(d), face.Surface.parameter(q[1])) for q in pairs] if gap < NEAR else []
            for t, (u, v) in hits:
                if t > 1e-4 and (best is None or t < best) and face.normalAt(u, v).dot(d) < -NEAR:
                    best = t
        if best is None:
            return None
        out.append(best)
    return out


def lift(obj, outline, d):
    """How far along d from the sketch the extrude starts. None: its From face is gone, or the middle of the outline
    does not get to it."""
    kind = getattr(obj, "StartType", "Profile plane")
    if kind == "Offset":
        return float(obj.StartOffset)
    if kind != "Reference":
        return 0.0
    ref = obj.StartReference
    if not ref or ref[0] is None:
        return 0.0
    # FreeCAD starts flat at the height where the middle of the outline meets the face
    middle = sum((f.CenterOfMass * f.Area for f in outline), App.Vector()) * (1.0 / sum(f.Area for f in outline))
    face = Part.getShape(ref[0], (list(ref[1]) or [""])[0], needSubElement=True).Faces[0]
    hits = [(App.Vector(p.X, p.Y, p.Z) - middle).dot(d) for p in Part.Line(middle, middle + d).intersectCS(face.Surface)[0]]
    return min(hits, key=lambda t: (t < -NEAR, abs(t))) if hits else None


def start(obj, d):
    """lift() of an extrude that ends at one of the weldment's bodies, for uptoends; None for any other."""
    from . import pmfields
    outline = pmfields._profile_faces(obj) if kept(obj) or kept(obj, 2) else []
    return lift(obj, outline, d) if outline else None


def uneven(obj, n):
    """Whether the body that Direction n ends at is not flat and square to it over the whole outline."""
    at = kept(obj, n).get("at")
    return bool(at) and max(at) - min(at) > 1e-4


def before(obj):
    """The references of the weldment's bodies that were made before the extrude."""
    from . import weplates, wetrim
    doc = obj.Document
    return [r for r in weplates.all_refs(doc, obj) if doc.getObject(wetrim.member_of(r)[0]).ID < obj.ID] if enabled() else []


def find(obj, n=1):
    """{"ref", "at"} of the weldment's body that Up To Next of Direction n ends at, or {}: the solid comes first, or
    there is none."""
    from . import pmfields, upbody, weplace, weplates
    doc = obj.Document
    if obj.TypeId != "PartDesign::Pad" or getattr(obj, "SideType", "") == "Symmetric" or n == 2 and obj.SideType != "Two sides":
        return {}
    refs = before(obj)
    if not refs:
        return {}
    d = upbody.own_direction(obj)
    outline = pmfields._profile_faces(obj)
    if d is None or not outline:
        return {}
    off = lift(obj, outline, d)
    if off is None:
        return {}
    way, base = Part.makeCompound(outline).translated(d * off), obj.BaseFeature     # (both directions start there)
    if n == 2:
        d = d * -1.0
    until = later(obj)
    bodies = [(ref, weplates.tip(doc, ref, until)) for ref in refs]
    bodies = [(ref, body) for ref, body in bodies if body is not None and not body.Shape.isNull()]
    if not bodies:
        return {}
    solid = base.Shape if base is not None and not base.Shape.isNull() else None
    # looked at after each rebuild: with the same shapes in the same places the answer is the same
    look = [ref for ref, _body in bodies] + [solid is None] + [round(x, 9) for x in d] + [
        round(x, 9) for o in [obj] + [doc.getObject(body.Name) for _ref, body in bodies] for x in weplace.place_of(o).toMatrix().A] + [
        round(x, 9) for v in way.Vertexes for x in v.Point] + [round(x, 9) for e in way.Edges for x in (*e.CenterOfMass, e.Length)]
    shapes = [body.Shape for _ref, body in bodies] + ([solid] if solid else [])
    known = _SEEN.get((doc.Name, obj.Name, n))
    if known and known[0] == look and all(a.isSame(b) for a, b in zip(known[1], shapes)):
        return known[2]
    found = _find(obj, d, way, [ref for ref, _body in bodies], solid)
    _SEEN[doc.Name, obj.Name, n] = look, shapes, found
    return found


def _find(obj, d, way, refs, solid):
    spots, best = _spots(way.Faces), None
    far = max(way.BoundBox.Center.distanceToPoint(shape.BoundBox.Center) + shape.BoundBox.DiagonalLength
              for shape in [_shape(obj, ref) for ref in refs] + ([solid] if solid else []))
    swept = way.BoundBox
    swept.add(way.translated(d * (far + way.BoundBox.DiagonalLength)).BoundBox)
    for ref in refs:
        at = _first(_shape(obj, ref), spots, d, swept)
        if at and (best is None or sum(at) < sum(best[1]) - NEAR):
            best = ref, at
    if best is None:
        return {}
    at = _first(solid, spots, d, swept) if solid else None
    if at and sum(at) < sum(best[1]) + NEAR:
        return {}
    return {"ref": best[0], "at": [round(t, 7) for t in best[1]]}


def give(obj, found, n=1):
    """Direction n ends at this body. True when that is new."""
    from . import pmfields
    kind, length, depth = ("Type2", "Length2", max(found["at"])) if n == 2 else ("Type", "Length", max(found["at"]))
    if kept(obj, n) == found and abs(float(getattr(obj, length)) - depth) < NEAR:
        return False
    setattr(obj, kind, "Length")
    setattr(obj, length, depth)
    _keep(obj, found, n)
    if n == 1:
        pmfields.mark_up_to_next(obj, True)
    else:
        nextside2.mark(obj, False)      # (it ended at the solid until now)
    return True


def drop(obj, n=1):
    """Direction n does not end at one of the weldment's bodies any more."""
    if getattr(obj, _name(n), ""):
        _keep(obj, {}, n)


def update(obj, n=1):
    """Up To Next of Direction n for the weldment as it is now. None: no body of the weldment is next, and none was; else
    whether the extrude changed."""
    from . import pmfields
    found = find(obj, n) if may_end(obj, n) else {}
    if found:
        return give(obj, found, n)
    if not kept(obj, n):
        return None
    drop(obj, n)
    if n == 2:
        obj.Type2 = "UpToFirst"         # the solid is next again, or nothing: FreeCAD says so
    else:
        pmfields.mark_up_to_next(obj, False)
        obj.Type = "UpToFirst"
    return True


def closed(name):
    for key in [k for k in _SEEN if k[0] == name]:
        del _SEEN[key]


def waits(obj):
    """follow() looks after this extrude: the weldment may be half built when the part has been."""
    from . import weplace
    return bool(kept(obj)) and bool(weplace._ours(obj.Document))


def _made_here(obj):
    """Whether the boss was made since its file was opened, or is on its page now."""
    from . import webodycut
    return obj.Name in webodycut._NEW.get(obj.Document.Name, ()) or obj is webodycut._editing(obj.Document)


def may_end(obj, n=1):
    """Whether Direction n of the boss may end at a member: not one of an older file that went on without the weldment until
    now. (The first builds that looked at members did so for Direction 1 only: then there is no FwNextBody2.)"""
    return bool(getattr(obj, SECOND, "") or getattr(obj, NEXT, "") and (n == 1 or SECOND in obj.PropertiesList)) or _made_here(obj)


def _next(obj, n):
    """Whether Direction n goes Up To Next."""
    from . import pmfields
    if n == 2:
        return obj.SideType == "Two sides" and (obj.Type2 == "UpToFirst" or nextside2.has(obj) or bool(kept(obj, 2)))
    return obj.Type == "UpToFirst" or pmfields.is_up_to_next(obj)


def follow(doc):
    """The part was rebuilt, and its weldment with it: the bosses that end at a member that has changed, or at another one
    now, are rebuilt too. Also the one whose page is open: what the page writes is put right in the same rebuild."""
    from . import pmfields, weplace, werebuild
    if not enabled():
        return
    frame = bool(weplace._ours(doc))
    for _turn in range(4):              # one of these bosses can stand on another
        moved = []
        for obj, n in [(o, n) for o in doc.Objects if o.TypeId == "PartDesign::Pad" and not getattr(o, "Suppressed", False)
                       for n in (1, 2) if getattr(o, _name(n), "") or frame and _next(o, n)]:
            try:
                if not may_end(obj, n):
                    continue
                if getattr(obj, _name(n), "") and not (obj.Type2 == "Length" if n == 2 else
                                                       pmfields.is_up_to_next(obj) and obj.Type == "Length"):
                    drop(obj, n)        # another End Condition was picked
                    continue
                if update(obj, n) or kept(obj, n) and "Touched" in obj.State:
                    obj.touch()
                    moved.append(obj)
            except Exception as err:
                _fw_log("weldnext.py:follow", err)
        if not moved:
            return
        werebuild.recompute(doc)
