# SPDX-License-Identifier: LGPL-2.1-or-later
"""Mates made again on other components: Form New Subassembly, Dissolve, and components moved between an assembly and
its subassemblies.

SOLIDWORKS keeps those mates as they are. Here each of the four tools made a plain mate of two picks in their place: a
Symmetric, a Path Mate and an InPlace were gone, a Hinge lost its angle limits, a Gear its ratio, a Concentric its Lock
rotation, a suppressed mate held again, and nothing told so. read() takes down all there is to a mate, make() makes it
again on the components pick() gives for its own, and returns the names of those it could not (0.5.5 reliable edits)."""
import re

import FreeCAD as App

from . import asmcore as ac

LOST_PROP = "FwLostEntity"      # Replace Components: the entity a mate has lost ("0:Face4"), for Mated Entities


def _log(site, err):
    App.Console.PrintLog("FreeCAD: asmremake %s: %s\n" % (site, err))


def _elements(ref):
    return [(ref[0].Name, x) for x in ref[1]] if ref and ref[0] is not None else []


def _named(texts):
    """[(component name, element)] of "Component002 Face3" texts."""
    return [tuple(t.split(" ", 1)) for t in texts or [] if " " in t]


def _whole(doc, p):
    """A pick on a part of a flexible subassembly names that part. Here it goes by the subassembly, as on a rigid one."""
    from . import asmexplode
    sub = asmexplode.holder(doc.getObject(p[0]))
    return p if sub is None else _whole(doc, (sub.Name, "%s.%s" % p))


def _part_at(comp, element):
    """(the component that has the element "Component003.Component001.Face4" of the subassembly comp, "Face4")."""
    head, dot, rest = element.partition(".")
    kid = next((g for g in getattr(comp, "Group", None) or [] if g.Name == head), None) if dot else None
    return _part_at(kid, rest) if kid is not None else (comp, element)


def _on_cut(doc, p):
    """The face or edge itself, for one on a component with a hole or cut of the assembly: its number counts there, and
    the component in its place shows the whole part, or a cut that is made anew. None for any other."""
    from . import asmfeature
    comp, element = _part_at(doc.getObject(p[0]), p[1])
    body = asmfeature.cut_body(comp) if comp is not None else None
    if body is None or not re.fullmatch(r"(Face|Edge|Vertex)[0-9]+", element):
        return None
    try:
        return asmfeature._local(body).getElement(element)
    except Exception as err:
        _log("cut " + element, err)
        return None


def _found(got, shape):
    """The pick got with the name that shape has on its component, or None."""
    from . import asmfeature
    comp, element = _part_at(*got)
    own = comp.LinkedObject
    whole = asmfeature._local(own)
    name = asmfeature._match(shape, shape.ShapeType, whole)
    if name is None:
        return None
    return got[0], got[1][:len(got[1]) - len(element)] + asmfeature._by_body(asmfeature._in_bodies(own), whole, [name])[0]


def _on_faces(asm, pick, shapes):
    """pick(), by what the element is where its number tells nothing (read())."""
    def out(p):
        got, shape = pick(p), shapes.get(p)
        if got is None or shape is None:
            return got
        found = _found(got, shape)
        if found is None:               # the wall of a hole that the assembly makes: it is not in the component yet
            from . import asmfeature
            for feat in asmfeature.features(asm)[:1]:
                asmfeature.update(feat, structure=True)
            found = _found(got, shape)
        return found
    return out


def _reaching(pick):
    """pick(), and a pick on a flexible subassembly names the part in it again."""
    def out(p):
        got = pick(p)
        while got is not None and ac.is_flexible(got[0]):
            head, _dot, rest = got[1].partition(".")
            part = next((g for g in ac.sub_components(got[0]) if g.Name == head), None)
            if part is None:
                break
            got = part, rest
        return got
    return out


def read(joint):
    """What the mate is, with a component's name and an element for each pick: it can be made again once its components
    are gone."""
    from . import asmcam, asmcomp, asmcopy, asmcoupler, asmhold, asmlink, asmmenu, asmmisalign, asmnewpart, asmpath, asmpose
    kind = ac.mate_type(joint)
    refs = [getattr(joint, p, None) for p in ("Reference1", "Reference2")]
    out = {"kind": kind, "name": joint.Label.split(" (")[0], "doc": joint.Document.Name, "joint": joint.Name,
           "off": asmmenu.suppressed(joint), "held": not joint.Suppressed or ac.mate_error(joint),
           "gone": getattr(joint, LOST_PROP, ""), "lock": bool(getattr(joint, ac.LOCK_PROP, False)),
           "picks": [_elements(r)[0] for r in refs if _elements(r)]}
    if kind == "Width":
        out["picks"] = _named(getattr(joint, ac.WIDTH_PROP)[:4])
        out["width"] = ac.width_values(joint)[2:]
    elif kind == "Slot":
        out["slot"], end = ac.slot_values(joint), asmhold.slot_end(joint)
        found = ac.slot_refs([(r[0], r[1][0]) for r in refs], end) if end else None
        out["end"] = (found[1][0].Name, end) if found else None
    elif kind in ac.LIMITS:
        out["limits"] = ac.limit_values(joint)[1:3]
    elif kind == "Symmetric":
        plane, held = ac.symmetric_sides(joint)
        out["picks"] = [(c.Name, e) for c, e in (plane, ac.symmetric_first(joint)[0], held)]
    elif kind == asmpath.KIND:
        out["picks"] = _elements(refs[0])[:1] + _elements(refs[1])
        out["path"], out["up"] = asmpath.values(joint), _elements(getattr(joint, asmpath.UP_PROP, None))[:1]
    elif kind == asmcoupler.KIND:
        out["coupler"] = asmcoupler.values(joint)
        out["frames"] = [(n, "") if n else None for n in asmcoupler.reference_names(joint)]
    elif kind == asmcam.KIND:
        out["cam"] = [(out["picks"][0][0], x) for x in asmcam.path_of(joint)]
    elif kind == asmnewpart.KIND:
        out["at"] = App.Placement(joint.Reference1[0].Placement)
    elif kind == "Hinge":
        rounds, flats = ac.hinge_picks(joint)
        out["hinge"] = [(c.Name, e) for c, e in rounds], [(c.Name, e) for c, e in flats]
        out["angles"] = _named(getattr(joint, ac.HINGE_ANGLE_PROP, None))
        out["ends"] = (float(joint.AngleMin), float(joint.AngleMax)) if joint.EnableAngleMin else None
    else:
        if len(out["picks"]) == 2:      # a round face, where the joint names its circular edge
            out["picks"] = [(c.Name, e) for c, e in asmpose.picked(joint)]
        out["value"] = asmcopy.full_value(joint)
        out["side"] = ac.distance_side(joint) if kind == "Distance" else None
        out["shared"], out["misalign"] = asmlink.tag(joint), asmmisalign.choice(joint)
        out["point"] = _elements(getattr(joint, ac.JOINT_POINT_PROP, None))[:1]
        turned = getattr(joint, ac.ANGLE_REF_PROP, "") or ""
        out["direction"] = [tuple(turned.split("\t", 1))] if "\t" in turned else []
        out["flip"] = bool(getattr(joint, ac.ANGLE_FLIP_PROP, False))
    if "Offset1" in joint.PropertiesList and kind not in ("Width", "Slot", "Symmetric", "Lock") + tuple(ac.LIMITS):
        out["offsets"] = asmcomp._offsets_of(joint)
    out["equations"] = [(n, x) for n, x in joint.ExpressionEngine if n in ("Distance", "Distance2", "Angle")]
    doc, shapes = joint.Document, {}

    def whole(p):
        shape, p = _on_cut(doc, p), _whole(doc, p)
        if shape is not None:
            shapes[p] = shape
        return p
    for key in ("picks", "up", "cam", "frames", "angles", "point", "direction"):
        if key in out:
            out[key] = [p and whole(p) for p in out[key]]
    if "hinge" in out:
        out["hinge"] = tuple([whole(p) for p in side] for side in out["hinge"])
    if out.get("end"):
        out["end"] = whole(out["end"])
    out["shapes"] = shapes
    return out


def owners(rec):
    """The names of the components the mate is on."""
    return {c for c, _e in rec["picks"]}


def of(asm, names):
    """(the assembly's mates among the components of these names, those from one of them to another component)."""
    inside, across = [], []
    for joint in ac.mates(asm):
        try:
            rec = read(joint)
        except Exception as err:
            _log("read " + joint.Label, err)
            continue
        if owners(rec) and owners(rec) <= set(names):
            inside.append(rec)
        elif owners(rec) & set(names):
            across.append(rec)
    return inside, across


def names(comp):
    """What the components of a subassembly are called, all the way down: along() reads it once comp is gone."""
    return [(g.Name, names(g)) for g in getattr(comp, "Group", None) or []]


def along(old, new, element):
    """"Component003.Face4" of the subassembly old (or names() of it) by its name on new: FreeCAD names a
    subassembly's components anew in each place it is put."""
    head, dot, rest = element.partition(".")
    olds = old if isinstance(old, list) else names(old)
    for (name, inner), b in zip(olds, getattr(new, "Group", None) or []) if dot else ():
        if name == head:
            return "%s.%s" % (b.Name, along(inner, b, rest))
    return element


def onto(comps):
    """pick() of make() for {component: the one in its place}."""
    names = {c.Name: (c, link) for c, link in comps.items()}

    def pick(p):
        if p[0] not in names:
            return None
        old, link = names[p[0]]
        return link, along(old, link, p[1])
    return pick


def delete(recs):
    """The mates themselves, once they are made again (or are left behind). A flexible subassembly in the same file
    copies its mates anew each time one goes: no solve in the middle of that (FreeCAD could end)."""
    with ac._frames_only():
        for rec in recs:
            doc = App.listDocuments().get(rec["doc"])
            joint = doc.getObject(rec["joint"]) if doc is not None else None
            if joint is None:
                continue
            for part in [o for o in doc.Objects if getattr(o, ac.PART_OF_PROP, "") == rec["joint"]]:
                doc.removeObject(part.Name)
            doc.removeObject(rec["joint"])


def _hinge(asm, rec, picks, pick):
    from . import asmcomp
    rounds, flats = ([pick(p) for p in side] for side in rec["hinge"])
    made = ac.add_mate(asm, "Concentric", *(rounds if rounds and None not in rounds + flats else picks))
    if rounds and None not in rounds + flats:
        ac.make_hinge(asm, made, flats)
    else:                       # one from before 0.5.5: which flat faces it is on is not known, only where they were
        made.Proxy.setJointType(made, "Revolute")
        setattr(made, ac.MATE_PROP, "Hinge")
        asmcomp._keep_offsets(made, rec.get("offsets"))
    angles = [pick(p) for p in rec["angles"]]
    if len(angles) == 2 and None not in angles:
        ac.hinge_limits(made, None, angles)
    if rec["ends"]:             # FreeCAD's own two ends: the frames are the same
        ac.set_limits(made, rec["ends"])
    ac._mark(made, ac.solve(asm))
    return made


def _slot(asm, rec, picks, pick):
    from . import asmhold
    mode, value = rec["slot"]
    end = pick(rec["end"]) if rec["end"] else None
    if end is None or mode in ("Free", "Center in Slot"):
        return ac.make_slot(asm, picks, mode, value)[0]
    made = ac.make_slot(asm, picks, "Free", 0.0)[0]
    if made is not None:
        setattr(made, asmhold.START, "%d %s" % (1 if made.Reference1[0] is end[0] else 2, end[1]))
        ac.make_slot(asm, picks, mode, value, joint=made)
    return made


def _plain(asm, rec, picks, pick):
    from . import asmcomp, asmlink
    kind = rec["kind"]
    made = ac.add_mate(asm, kind, picks[0], picks[1], rec["value"], lock_rotation=rec["lock"], name=rec["name"],
                       side=rec["side"], misalign=rec["misalign"])
    if made is None:
        return None
    if asmcomp._keep_offsets(made, rec.get("offsets")):
        ac._unsuppress(made)            # solved again with them, its error checked again
        if ac.mate_error(made):
            setattr(made, ac.ERROR_PROP, False)
        ac._mark(made, ac.solve(asm))
    for point in [pick(p) for p in rec["point"]]:
        if point is not None:
            ac.set_joint_point(asm, made, point)
    for way in [pick(p) for p in rec["direction"]]:
        if way is not None:
            ac._prop(made, ac.ANGLE_REF_PROP, "App::PropertyString", "Angle: Reference Direction")
            setattr(made, ac.ANGLE_REF_PROP, "%s\t%s" % (way[0].Name, way[1]))
    if rec["flip"]:                     # it stands on that side already
        ac._prop(made, ac.ANGLE_FLIP_PROP, "App::PropertyBool", "Angle: Flip dimension")
        setattr(made, ac.ANGLE_FLIP_PROP, True)
    asmlink.give(made, rec["shared"])
    return made


def _one(asm, rec, pick):
    from . import asmcam, asmcoupler, asmnewpart, asmpath
    kind, picks = rec["kind"], [pick(p) for p in rec["picks"]]
    if None in picks or len(picks) < 2 and kind != asmnewpart.KIND or len({c.Name for c, _e in picks}) < len(owners(rec)):
        return None                     # one of its components does not come along, or two of them are one now
    if kind == "Width":
        return ac.make_width(asm, picks[:2], picks[2:], *rec["width"])[0]
    if kind == "Slot":
        return _slot(asm, rec, picks, pick)
    if kind in ac.LIMITS:
        return ac.make_limit(asm, kind, picks, *rec["limits"])[0]
    if kind == "Symmetric":
        return ac.make_symmetric(asm, picks[0], picks[1:])[0]
    if kind == asmpath.KIND:
        up = [pick(p) for p in rec["up"]]
        return asmpath.make(asm, picks[0], picks[1:], settings=rec["path"], up=up[0] if up and up[0] else None)[0]
    if kind == asmcoupler.KIND:
        frames = [pick(p) if p else None for p in rec["frames"]]
        v = rec["coupler"]
        return asmcoupler.make(asm, picks[0], picks[1], v["r1"], v["r2"], v["reverse"],
                               tuple(f[0].Name if f is not None and not f[1] else "" for f in frames))[0]
    if kind == asmcam.KIND:
        made = asmcam.make(asm, picks[0], picks[1])[0]
        faces = [pick(p) for p in rec["cam"]]
        if made is not None and faces and None not in faces:
            asmcam.set_path(made, [e for _c, e in faces])
        return made
    if kind == asmnewpart.KIND:
        part = picks[0]
        return None if part[1] else asmnewpart.place(asm, part[0], part[0].Placement, *(picks[1] if len(picks) > 1 else ()))
    if kind == "Hinge":
        return _hinge(asm, rec, picks, pick)
    return _plain(asm, rec, picks, pick)


def _back(asm, made, before):
    """The components were where this mate holds them already: they stay there."""
    now = ac._save_placements(asm)
    ac._restore_placements(asm, before)
    try:
        if ac.satisfied(made) and not ac.mate_error(made):
            for part in ac.rack_slides(asm):
                ac._rack_seat(part)
            if ac.mate_type(made) == "Screw":
                ac._screw_store(made)
            return
    except Exception as err:
        _log(made.Label, err)
    ac._restore_placements(asm, now)


def make(asm, recs, pick):
    """The mates (read()) made again in asm, in their order; a range after the mate whose limits it sets. pick:
    (component's name, element) -> (component, element) in asm, or None. Returns the names of those that could not."""
    lost, pick, freed = [], _reaching(pick), []
    for rec in recs:                    # their names are free for the new ones
        doc = App.listDocuments().get(rec["doc"])
        old = doc.getObject(rec["joint"]) if doc is not None else None
        if old is not None and doc is asm.Document:
            old.Label = "FwMadeAgain"
            freed.append((old.Name, rec["name"]))
    for rec in sorted(recs, key=lambda r: r["kind"] in ac.LIMITS):
        before, made = ac._save_placements(asm), None
        try:
            made = _one(asm, rec, _on_faces(asm, pick, rec["shapes"]))
        except Exception as err:
            _log(rec["name"], err)
        if made is None:
            lost.append(rec["name"])
            continue
        _back(asm, made, before)
        if made.Label != rec["name"]:
            made.Label = rec["name"]
        for name, text in rec["equations"]:
            if not _equation(made, name, text, rec["doc"] == asm.Document.Name):
                lost.append(_ValueOnly(rec["name"]))
        if rec["off"]:
            from . import asmmenu
            ac._prop(made, asmmenu.SUPPRESS_PROP, "App::PropertyBool", "Suppressed from the mate's menu")
            made.setPropertyStatus(asmmenu.SUPPRESS_PROP, "Hidden")
            setattr(made, asmmenu.SUPPRESS_PROP, True)
            made.Suppressed = True
            ac._restore_placements(asm, before)     # it did not hold them where they were
        elif _with_component(made) or not rec["held"]:      # Replace Components left it so: it held nothing
            made.Suppressed = True
            ac._restore_placements(asm, before)
        if rec["gone"]:
            _still_lost(made, rec["gone"])
    own = [g for g in asm.Group if g.TypeId == "Assembly::JointGroup"]
    for name, label in freed:
        old = asm.Document.getObject(name)
        if old is not None and not any(old in g.Group for g in own):
            old.Label = label       # deleted already, its name had gone to a mate of a flexible subassembly, which stays
    return lost


def _still_lost(made, told):
    """Mated Entities shows which entity the mate has lost, as before."""
    side = next((i for i, p in enumerate(("Reference1", "Reference2")) if not (getattr(made, p)[1] or [""])[0]), None)
    if side is not None:
        ac._prop(made, LOST_PROP, "App::PropertyString", "The mate entity lost in Replace Components")
        made.setEditorMode(LOST_PROP, 2)
        setattr(made, LOST_PROP, "%d:%s" % (side, told.partition(":")[2]))


def _with_component(made):
    """A mate on a suppressed component is suppressed with it, and comes back when the component does."""
    from . import asmcomp
    off = [c for c in {r[0] for r in (getattr(made, p, None) for p in ("Reference1", "Reference2")) if r}
           if asmcomp.is_suppressed(c)]
    for comp in off:
        taken = list(getattr(comp, asmcomp.SUPPRESSED_MATES_PROP, None) or [])
        if made.Name not in taken:
            setattr(comp, asmcomp.SUPPRESSED_MATES_PROP, taken + [made.Name])
    if off:
        made.Suppressed = True
    return bool(off)


class _ValueOnly(str):
    """The name of a mate that is kept with its value, but not with its equation."""


def _equation(made, name, text, here):
    """The mate's value reads the same equation again. One that reads other things ("<<Plate>>.Width") only does so
    in the file they are in: elsewhere a thing of that name could be another one."""
    if not here and re.search(r"<<|#|[^\W\d]\w*\s*(\.|\[)", text):
        return False
    try:
        made.evalExpression(text)
        made.setExpression(name, text)
        return True
    except Exception as err:
        _log("equation of " + made.Label, err)
        return False


def deleted(lost):
    return [x for x in lost if not isinstance(x, _ValueOnly)]


def tell(title, lost):
    """The mates that did not come along are named: SOLIDWORKS lists them too."""
    values, gone = [x for x in lost if isinstance(x, _ValueOnly)], deleted(lost)
    text = []
    if gone:
        text.append("These mates could not be kept and are deleted:\n%s" % "\n".join(gone))
    if values:
        text.append("These mates keep their value but not their equation, which uses something in the other file:\n%s"
                    % "\n".join(values))
    if text:
        from . import asmcomp
        asmcomp._tell(title, "\n\n".join(text))
