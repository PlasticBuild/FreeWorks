# SPDX-License-Identifier: LGPL-2.1-or-later
"""End caps, gussets, connection elements and mirrored or patterned members as bodies that later features can change.

A cut, Combine, Move/Copy and Delete/Keep Body reach them like the members. One such feature can hold several bodies (a cap
on each end): its k-th solid is "EndCap:k", as a member's body is "StructuralMember:k". The feature's own shape stays whole,
because a sketch on a cap or a bead along its edge names the face or edge by its number there. Once a later feature has
changed one of its bodies the feature itself is hidden, and each of its bodies is an object made by that later feature.
"""
import json

import FreeCAD as App

from . import wecopies, wetrim

KINDS = ("EndCap", "Gusset", "ConnectionElement", "ConnectionPattern")
GROUP = "Bodies"
PARTED = "BodiesChanged"
LOST = "BodiesGone"


def _kind(obj):
    return type(getattr(obj, "Proxy", None)).__name__


def makers(doc):
    """End caps, gussets, connection elements and copies, in the order made."""
    found = [o for o in doc.Objects if _kind(o) in KINDS and o not in wetrim._LEAVING]
    return sorted(found + [c for c, _link in wecopies.copies(doc)], key=lambda o: o.ID)


def holders(doc, before=None):
    """Those whose bodies later features can change (some copies in older files are left out: wecopies.is_body), and that
    were made before a feature, when one is given."""
    return [o for o in makers(doc) if is_holder(o) and (before is None or o.ID < wetrim.order(before))]


def is_holder(obj):
    return obj is not None and (_kind(obj) in KINDS or wecopies.is_body(obj))


def _solids(holder):
    return [] if holder.Shape.isNull() or getattr(holder, "Suppressed", False) else holder.Shape.Solids


def holder_of(doc, ref):
    """(the feature, the number of its solid) of a body reference; (None, 0) for a member's body."""
    name, k = wetrim.member_of(ref)
    obj = doc.getObject(name)
    return (obj, k) if is_holder(obj) else (None, 0)


def whole(doc, name, k):
    """The feature that holds the body "name:k", while there is such a body (wetrim.member_tip)."""
    obj = doc.getObject(name)
    return obj if is_holder(obj) and k < len(_solids(obj)) else None


class OneOf:
    """One body of a feature that holds several, for reading. body() makes the object that a later feature needs."""
    TypeId, Proxy = "", None

    def __init__(self, holder, k):
        self.Document, self.holder, self.k = holder.Document, holder, k
        self.Name, self.Label = holder.Name, "%s[%d]" % (holder.Label, k + 1)
        self.Shape = _solids(holder)[k]


def tip(doc, ref, before=None, deleted=False):
    """The newest shape of a member's or another body before a feature: an object, or a OneOf. None when it is gone."""
    found = wetrim.current_tip(doc, ref, before, deleted)
    if found is not None:
        holder, k = holder_of(doc, ref)
        if found is holder and len(_solids(holder)) > 1:
            return OneOf(holder, k)
    return found


def refs(doc, before=None):
    """The references of these bodies, each with the pieces and copies that later features made of it."""
    more = list(dict.fromkeys(r for te in wetrim.chain(doc) for r in wetrim._outputs(te) if "/" in r))
    out = []
    for holder in holders(doc, before):
        for k in range(len(_solids(holder))):
            ref = "%s:%d" % (holder.Name, k)
            out += [ref] + [r for r in more if r.startswith(ref + "/")]
    return out


def all_refs(doc, before=None):
    from . import wecut
    return wecut.all_refs(doc) + refs(doc, before)


def tip_ref(obj):
    """The reference of an object that is a member's shape, or a shape that a later feature made of one of these bodies."""
    ref = wetrim.ref_of(obj)
    if ref is None and obj is not None:
        ref = next((r for te in wetrim.chain(obj.Document) for r, name in wetrim._outputs(te).items()
                    if name == obj.Name), None)
    return ref


def ref_of(obj, sub=""):
    """The reference of the body that was clicked: obj, and the face, edge or vertex of it when obj holds several."""
    ref = tip_ref(obj)
    if ref is not None or not is_holder(obj):
        return ref
    solids = _solids(obj)
    k = 0 if len(solids) == 1 else None
    if k is None and sub:
        try:
            element = obj.Shape.getElement(sub.split(".")[-1])
            kind = {"Vertex": "Vertexes"}.get(element.ShapeType, element.ShapeType + "s")
            k = next((i for i, s in enumerate(solids) if any(e.isSame(element) for e in getattr(s, kind))), None)
        except Exception as _fw_err:
            wetrim._fw_log("weplates.py:ref_of", _fw_err)
    return None if k is None else "%s:%d" % (obj.Name, k)


def name_of(doc, ref):
    """How a page's list names the body, also one that a later feature took away. None for a member's."""
    holder, k = holder_of(doc, ref)
    if holder is None:
        return None
    pieces = [r for r in refs(doc) if wetrim.member_of(r) == (holder.Name, k)]
    n = pieces.index(ref) if ref in pieces else 0
    return holder.Label + ("[%d]" % (k + 1) if len(_solids(holder)) > 1 else "") + ("[%d]" % (n + 1) if n else "")


# ---------------------------------------------------------------- the objects a later feature makes
class PlateBody:
    """One body of a feature that holds several."""
    def __init__(self, obj):
        obj.addProperty("App::PropertyLink", "TrimmedBody", GROUP, "The feature that holds the body")
        obj.addProperty("App::PropertyInteger", "Number", GROUP, "Which of its bodies")
        obj.Proxy = self

    def execute(self, obj):
        from . import webodies
        solids = _solids(obj.TrimmedBody) if obj.TrimmedBody is not None else []
        if obj.Number < len(solids):
            obj.Shape = webodies._own(solids[obj.Number])

    def dumps(self):
        return None

    def loads(self, state):
        return None


def body(found, created):
    """tip()'s answer as an object to build on. One that is made for it goes to created."""
    if not isinstance(found, OneOf):
        return found
    from . import wecut, werebuild
    same = next((o for o in created if _kind(o) == "PlateBody" and o.TrimmedBody is found.holder and
                 o.Number == found.k), None)
    if same is not None:
        return same
    obj = found.Document.addObject("Part::FeaturePython", "PlateBody")
    PlateBody(obj)
    if App.GuiUp:
        wecut.ViewProviderCutBody(obj.ViewObject)
    obj.TrimmedBody, obj.Number = found.holder, found.k
    created.append(obj)
    werebuild.recompute(found.Document, [obj])
    return obj


def rest(op, created, outputs):
    """op changed some bodies: the others of the same features become objects too, since the feature itself is hidden."""
    doc = op.Document
    for holder in {h.Name: h for h in (holder_of(doc, ref)[0] for ref in list(outputs)) if h is not None}.values():
        for k in range(len(_solids(holder))):
            ref = "%s:%d" % (holder.Name, k)
            if ref not in outputs and isinstance(tip(doc, ref, op), OneOf):
                outputs[ref] = body(tip(doc, ref, op), created).Name


def renumber(holder, before, now):
    """The bodies of an End Cap or a pattern of connection elements changed: later features go with their body. before,
    now: what each body is for. One that is gone keeps a number that no body has, and gets its features back with it."""
    from . import werebuild
    lost = json.loads(getattr(holder, LOST, "") or "[]")
    where = {number: now.index(key) for key, number in lost if key in now}
    lost = [[key, number] for key, number in lost if key not in now]
    for k, key in enumerate(before):
        if key in now:
            where[k] = now.index(key)
        else:
            where[k] = max([number for _key, number in lost] or [8999]) + 1
            lost.append([key, where[k]])
    if all(k == new for k, new in where.items()):
        return
    werebuild._rename_refs(holder, where)
    if LOST not in holder.PropertiesList:
        holder.addProperty("App::PropertyString", LOST, "Base", "Bodies that are gone (JSON)")
        holder.setEditorMode(LOST, 2)
    setattr(holder, LOST, json.dumps(lost))


# ---------------------------------------------------------------- what is shown
def changed(doc):
    """{the feature's name: [(reference, its newest shape)]} of those whose bodies later features changed."""
    names = {wetrim.member_of(ref)[0] for te in wetrim.chain(doc) for ref in wetrim._outputs(te)}
    out = {h.Name: [] for h in holders(doc) if h.Name in names}
    if out:
        for ref in refs(doc):
            name = wetrim.member_of(ref)[0]
            found = wetrim.current_tip(doc, ref) if name in out else None
            if found is not None:
                out[name].append((ref, found))
    return out


def shown(doc):
    """Every object that shows bodies of these features."""
    parted = changed(doc)
    return [o for h in makers(doc) if not getattr(h, "Suppressed", False)
            for o in ([t for _ref, t in parted[h.Name]] if h.Name in parted else [h])]


def show(doc):
    """After a build: the names and the look of the changed bodies; a feature is hidden while its bodies are shown one by
    one. Returns the shapes to show."""
    parted, tips = changed(doc), []
    for holder in holders(doc):
        view = holder.ViewObject
        was, now = getattr(holder, PARTED, False), holder.Name in parted
        for ref, found in parted.get(holder.Name, []):
            if found is holder:         # it was only copied
                now = False
                tips.append(holder)
                continue
            name = name_of(doc, ref)
            found.Label = name + "[1]" if name == holder.Label else name
            tips.append(found)
            if App.GuiUp:
                found.ViewObject.ShapeAppearance = view.ShapeAppearance
        if now and not was:
            if PARTED not in holder.PropertiesList:
                holder.addProperty("App::PropertyBool", PARTED, "Base", "Later features show its bodies")
                holder.setEditorMode(PARTED, 2)
            setattr(holder, PARTED, True)
            view.Visibility = False
        elif was and not now:
            setattr(holder, PARTED, False)
            view.Visibility = True
    return tips


def on_visibility(vobj):
    """Show on a feature whose bodies later features changed (it is hidden itself): shows those, or hides them when they
    are all shown, as the Space key does."""
    holder = vobj.Object
    if not vobj.Visibility or not getattr(holder, PARTED, False) or holder.Document.Restoring or \
            holder.Document.Transacting:
        return
    vobj.Visibility = False
    vobj.hide()             # FreeCAD's Show turns the picture on before it sets Visibility
    views = [found.ViewObject for _ref, found in changed(holder.Document).get(holder.Name, [])]
    on = not all(view.Visibility for view in views)
    for view in views:
        view.Visibility = on
