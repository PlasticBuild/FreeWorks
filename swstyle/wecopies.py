# SPDX-License-Identifier: LGPL-2.1-or-later
"""Mirrored and patterned structural members stay with their member.

A copy (Mirror, or a Linear or Circular Pattern of bodies) is linked to the member's shape, and each change of a weldment
makes the members' shapes again: the link ran empty, a patterned copy vanished without a message and a mirrored one kept
its old shape. So a copy also keeps which member it repeats ("StructuralMember:2", as the weldment features do), and is
linked to that member's newest shape once the weldment is built.
"""
import FreeCAD as App
import Part

MIRROR, PATTERN = "WeldMirrorSource", "WeldPatternSource"       # the cut list counts bodies that have one of these
MEMBER = "WeldSourceMember"
OWN = "WeldBodyOfItsOwn"


def _fw_log(site, err):
    try:
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        pass


def is_copy(obj):
    return obj.TypeId == "Part::Mirroring" or obj.TypeId == "Part::FeaturePython" and PATTERN in obj.PropertiesList


def is_body(obj):
    """Later features cut, move and delete this copy itself, and what they do to its member is not done to it. A copy from
    an older file that already follows a later cut or trim of its member goes on with that: its shape would change."""
    return is_copy(obj) and getattr(obj, OWN, False)


def order(copy):
    """Its place among the features. A copy that a later edit of its pattern added is as old as that pattern: like the
    others it repeats its member from before the trims made since."""
    if "BodyPattern" not in copy.PropertiesList:
        return copy.ID
    from . import wepattern
    return min(copy.ID, (wepattern.data_of(copy) or {}).get("born") or copy.ID)


def _own(doc, copy, source, ref):
    """Makes a copy a body of its own, unless it follows a feature made after it."""
    from . import wetrim
    if OWN in copy.PropertiesList or is_copy(source) and not is_body(source) or \
            any(wetrim.order(te) > copy.ID and ref in wetrim._outputs(te) for te in wetrim.chain(doc)):
        return
    copy.addProperty("App::PropertyBool", OWN, "FreeCAD", "Later features change this body itself")
    copy.setEditorMode(OWN, 2)
    setattr(copy, OWN, True)


def copies(doc):
    """[(copy, the name of its link)], in the order they were made: a copy of a copy comes after it."""
    return [(o, "Source" if o.TypeId == "Part::Mirroring" else PATTERN)
            for o in sorted([o for o in doc.Objects if is_copy(o)], key=lambda o: o.ID)]


def source_of(copy):
    """The body under a copy, a copy of a copy, or a copied end cap or gusset; None when copy is none of these."""
    source, seen = None, set()
    while copy is not None and copy.Name not in seen:
        seen.add(copy.Name)
        copy = getattr(copy, MIRROR, None) or getattr(copy, PATTERN, None)
        source = copy or source
    return next(iter(getattr(source, "Sources", None) or []), source)


def _known(copy):
    """False for a copy that came without its member, from a file of 0.5.4 or before."""
    return MEMBER in copy.PropertiesList or OWN in copy.PropertiesList


def _lost_member(doc, copy):
    """0.5.4 lost the member of a mirrored copy as soon as the weldment was built again, and kept the copy's shape: the
    member whose mirror image is still that shape. The name decides between two."""
    from . import weplates
    try:
        if copy.Shape.isNull():
            return None
        found = []
        for ref in weplates.all_refs(doc):
            tip = weplates.tip(doc, ref)
            if tip is None or isinstance(tip, weplates.OneOf) or tip.Shape.isNull() or abs(
                    tip.Shape.Volume - copy.Shape.Volume) > 1e-6 * copy.Shape.Volume:
                continue
            image = tip.Shape.mirror(copy.Base, copy.Normal)
            if all(abs(getattr(image.BoundBox, k) - getattr(copy.Shape.BoundBox, k)) < 1e-3
                   for k in ("XMin", "YMin", "ZMin", "XMax", "YMax", "ZMax")) and \
                    image.common(copy.Shape).Volume > copy.Shape.Volume * (1 - 1e-4):
                found.append(tip)
        named = [t for t in found if copy.Label == "Mirror-" + t.Label]
        return (named or found)[0] if len(named) == 1 or len(found) == 1 else None
    except Exception as _fw_err:
        _fw_log("wecopies.py:lost member", _fw_err)
        return None


def _colour(copy, source):
    """A mirrored body takes its member's material along, and with it the look of FreeCAD's Steel, which is black. It gets
    the member's look then. A colour that was chosen for the copy stays: only the material's own look is that shiny."""
    try:
        look = copy.ViewObject.ShapeAppearance[0]
        if max(look.DiffuseColor[:3]) < 0.02 and min(look.SpecularColor[:3]) > 0.95:
            wanted = source.ViewObject.ShapeAppearance
            if max(wanted[0].DiffuseColor[:3]) >= 0.02:
                copy.ViewObject.ShapeAppearance = wanted
    except Exception as _fw_err:
        _fw_log("wecopies.py:colour", _fw_err)


def remember(doc):
    """Each copy keeps its member, while it is linked to one. A copied end cap or gusset, or a copy of a copy, needs
    nothing: these objects stay when the weldment is built again. What a later feature made of one is made again."""
    from . import weplates, wesuppress
    for o, link in copies(doc):
        if wesuppress.off(o) or getattr(o, wesuppress.BUILT, False):        # it may mirror something else for now
            continue
        try:
            source = getattr(o, link)
            if source is None and link == "Source" and not _known(o):
                source = _lost_member(doc, o)
                if source is not None:
                    o.Source = source
                    if MIRROR in o.PropertiesList:
                        setattr(o, MIRROR, source)
            if source is not None and App.GuiUp:
                _colour(o, source)
            ref = weplates.tip_ref(source)
            if ref is None:
                if source is not None:
                    _own(doc, o, source, ref)
                continue
            if link == "Source" and MIRROR not in o.PropertiesList:         # made on the page for a part with a Body
                o.addProperty("App::PropertyLink", MIRROR, "FreeCAD", "The body this mirrors")
                setattr(o, MIRROR, source)
                o.setEditorMode(MIRROR, 2)
            if MEMBER not in o.PropertiesList:
                o.addProperty("App::PropertyString", MEMBER, "FreeCAD", "The structural member this repeats")
                o.setEditorMode(MEMBER, 2)
            if getattr(o, MEMBER) != ref:
                setattr(o, MEMBER, ref)
            _own(doc, o, source, ref)
        except Exception as _fw_err:
            _fw_log("wecopies.py:remember", _fw_err)


def made(doc):
    """Copies were made or taken away: they get their member, and the cut list counts them."""
    from . import wecutlist, wemember
    if wemember.structural_members(doc):
        remember(doc)
        wecutlist.update(doc)


def opened(doc):
    """A file saved before this: its copies get their member. That is no change of the file."""
    import FreeCADGui as Gui
    gui = Gui.getDocument(doc.Name)
    was, still = gui.Modified, [o for o, _link in copies(doc) if "Touched" not in o.State]
    remember(doc)
    for o in still:
        o.purgeTouched()
    gui.Modified = was


def _until(doc, copy):
    """The first feature made after the copy. What that does to the member is not done to its copy, as in SOLIDWORKS: the
    copy keeps the shape from before it. A cut through both cuts the copy itself."""
    from . import wetrim
    return None if not is_body(copy) else next((te for te in wetrim.chain(doc) if wetrim.order(te) > order(copy)), None)


def _singles(doc):
    """The bodies of _single()."""
    from . import wetrim
    made_by = {o for te in wetrim.chain(doc) for o in te.Created}
    return [o for o in doc.Objects if type(getattr(o, "Proxy", None)).__name__ == "PlateBody" and o not in made_by]


def _single(found):
    """A hidden object for the one end cap that a copy repeats, while the End Cap itself shows several."""
    from . import weplates
    obj = weplates.body(found, _singles(found.Document))
    if App.GuiUp:
        obj.ViewObject.Visibility = obj.ViewObject.ShowInTree = False
    return obj


def relink(doc, before=None):
    """Links each copy to its member's shape at its place in the order. A member that is gone leaves the copy without a
    source: it gets the tree's error mark. before: only the copies made before that feature, which is built next."""
    from . import weplates, werebuild, wesuppress, wetrim
    changed = []
    for o, link in copies(doc):
        if before is not None and order(o) > wetrim.order(before):
            continue
        if wesuppress.off(o):
            wesuppress.park(o, link)
            continue
        if getattr(o, wesuppress.BUILT, False):
            wesuppress.unpark(o)
            changed.append(o)
        ref = getattr(o, MEMBER, "")
        if not ref:
            if getattr(o, link) in changed:         # a copy of a copy
                changed.append(o)
            continue
        tip = weplates.tip(doc, ref, _until(doc, o), deleted=True)
        if isinstance(tip, weplates.OneOf):
            tip = _single(tip)
        if getattr(o, link) is not tip:
            setattr(o, link, tip)
            if link == "Source":
                setattr(o, MIRROR, tip)
            changed.append(o)
    if changed:
        werebuild.recompute(doc, changed)


def flag(doc):
    """The weldment was built: a copy whose member, end cap or gusset is gone or could not be made gets the error mark."""
    from . import werebuild, wesuppress
    for o in _singles(doc):
        if not o.InList:
            doc.removeObject(o.Name)
    for o, link in copies(doc):
        source = getattr(o, link)
        if not wesuppress.off(o) and (source is None or source.Shape.isNull()):
            werebuild.mark(o)
            if not o.Shape.isNull() and (link != "Source" or source is not None or _known(o)):
                o.Shape = Part.Shape()          # not the last one it had, beside a member that is gone
