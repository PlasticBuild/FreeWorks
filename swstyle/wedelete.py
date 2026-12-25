# SPDX-License-Identifier: LGPL-2.1-or-later
"""Confirm Delete for the features of a weldment.

A weldment feature stands beside the part's Body and makes its bodies again at every change, so what depends on it can't be
read from the document's links: those run to the bodies of the moment. FreeCAD's own Delete asked about them by their inner
names ("The following referencing objects might break: CutListItem002 ..."), and took a clicked member's body away alone.
Here a click on a member, plate or bead stands for the feature that made it, and the features that need it are the ones that
name its bodies: end caps, gussets, beads, trims, cuts, copies, and sketches on its faces.
"""
import re

from . import weattach, webodycut, wecopies, wecutlist, wemember, weplates, werebuild, wetrim, weweld

ROWS = ("CutListItem", "CutListFolder", "SubWeldment")


def _kind(obj):
    return type(getattr(obj, "Proxy", None)).__name__


def is_system(obj):
    return _kind(obj) == "StructureSystem"


def _inside(system):
    """What stands in a structure system and goes away with it: its members, its Corner Management."""
    return list(system.Primaries) + [o for o in wetrim.chain(system.Document) if getattr(o, "System", None) is system]


def is_feature(obj):
    return obj is not None and (wemember.is_structural_member(obj) or is_system(obj) or
                                obj in wetrim.chain(obj.Document) and not webodycut.is_follower(obj))


def is_copy(obj):
    """A mirrored or patterned body of a weldment: it stands for the Mirror or the pattern."""
    return obj is not None and any(obj is c for c, _link in wecopies.copies(obj.Document)) and \
        bool(wemember.structural_members(obj.Document))


def can_ask(obj):
    return is_feature(obj) or is_copy(obj)


def features(doc):
    """All weldment features, in the order they were made."""
    chain = set(wetrim.chain(doc))
    return sorted([o for o in doc.Objects if o in chain or wemember.is_structural_member(o)], key=wetrim.order)


def made_by(feature):
    """The objects a feature made itself."""
    out = [feature]
    for prop in ("Members", "Bodies") if wemember.is_structural_member(feature) else ("Created",):
        out += [o for o in getattr(feature, prop, None) or [] if o not in out]
    return out


def owner(obj):
    """The weldment feature that made obj, obj itself when it is one, else None."""
    if obj is None or getattr(obj, "Document", None) is None or not wemember.structural_members(obj.Document):
        return None
    if can_ask(obj):
        return obj
    found = next((f for f in features(obj.Document) if obj in made_by(f)), None)
    return found.CutFeature if webodycut.is_follower(found) else found


def is_row(obj):
    return _kind(obj) in ROWS


def rows_only():
    """True when cut list items are picked and nothing else: they can't be deleted, so there is nothing to ask."""
    import FreeCADGui as Gui
    picks = Gui.Selection.getSelectionEx()
    return bool(picks) and all(is_row(p.Object) for p in picks)


def _points(element):
    """Points of a face, edge or vertex. A tube's end is a ring, and the middle of it is not on it."""
    from . import contextbar
    if element.ShapeType == "Face" and element.Surface.TypeId == "Part::GeomPlane":
        points, triangles = element.tessellate(1.0)
        return [(points[a] + points[b] + points[c]) / 3 for a, b, c in triangles[::max(1, len(triangles) // 8)]]
    return contextbar._samples(element)


def feature_of(obj, element=""):
    """The weldment feature a pick stands for. A face or edge of a trimmed member that was there before the trim is the
    member's."""
    found = owner(obj)
    if found is None or found is obj or not element:
        return found
    try:
        return _maker(obj, obj.Shape.getElement(element)) or found
    except Exception as _fw_err:
        wetrim._fw_log("wedelete.py: owner", _fw_err)
        return found


def _maker(obj, element):
    """The feature that made an element of a member's shape."""
    from . import contextbar
    found, points, below = owner(obj), _points(element), getattr(obj, "TrimmedBody", None)
    while below is not None and points:
        elements = getattr(below.Shape, {"Vertex": "Vertexes"}.get(element.ShapeType, element.ShapeType + "s"))
        if not elements or not contextbar._all_on(points, elements):
            break
        found = owner(below) or found
        below = getattr(below, "TrimmedBody", None)
    return found


# ---------------------------------------------------------------- what depends on a feature
def _needed(obj):
    """The texts in which obj names what it can't do without (as werebuild.lost_member)."""
    needs = getattr(getattr(obj, "Proxy", None), "needs", None)
    if needs is not None:
        return needs(obj)
    from . import wecutends
    return [getattr(obj, prop) for prop in werebuild.PICKS + (wecopies.MEMBER,)
            if prop in obj.PropertiesList and obj.getTypeIdOfProperty(prop) == "App::PropertyString"] + (
        wecutends.needed(obj) if _kind(obj) == "WeldmentCut" else [])


def _shapes(feature):
    """The feature's own bodies and what later features made of them."""
    out = made_by(feature)
    if wemember.is_structural_member(feature) or weplates.is_holder(feature):
        doc = feature.Document
        for later in wetrim.chain(doc):
            for ref, name in wetrim._outputs(later).items():
                shape = doc.getObject(name) if name and ref.startswith(feature.Name + ":") else None
                if shape is not None and shape not in out:
                    out.append(shape)
    return out


def _names(feature):
    """What the text of a feature holds when it was made on this one."""
    name = re.escape(feature.Name)
    if wemember.is_structural_member(feature):
        return re.compile(r"(?<![\w./])%s:\d" % name)
    plates = "|".join(re.escape(o.Name) for o in made_by(feature))
    return re.compile(r"(?<![\w./])%s:\d|/%s\.\d|\"obj\": *\"(?:%s)\"" % (name, name, plates))


def _bead_on(bead, feature, shapes):
    """True for a Weld Path along an edge that the feature made, or against a body of a member that goes."""
    paths = [p for p in weweld._load(bead.Paths, []) if p.get("mode") == "Weld Path" and p.get("edges")]
    sources = list(bead.Sources)
    if paths and wemember.is_structural_member(feature):
        return any(s in shapes for s in sources)
    for item in [i for p in paths for i in p["edges"]]:
        body, _shape, edge = weweld.resolve_edge(bead.Document, item, sources)
        if edge is not None and _maker(body, edge) is feature:
            return True
    return False


def in_tree(rows, target):
    """rows, the parents or children of target, with the weldment's features in place of what is inside them."""
    if not wemember.structural_members(target.Document):
        return rows
    out = []
    for obj in rows:
        while obj is not None and weattach.hands_on(obj):
            obj = next((o for o in obj.OutList if o.TypeId not in ("PartDesign::Body", "App::Origin")), None)
        obj = owner(obj) or obj
        if obj is not None and not is_row(obj) and obj is not target and obj not in out:
            out.append(obj)
    return out


def _built_on(shapes):
    """What stands on the bodies, without what is between: that is not in the tree, and the user knows nothing of it."""
    from . import confirmdelete
    between, out = list(shapes), []
    for shape in between:
        for obj in confirmdelete.users(shape):
            rows = between if weattach.hands_on(obj) else out
            if obj not in rows:
                rows.append(obj)
    return out


def left_over(gone):
    """The copies of faces that nothing stands on once these objects are gone."""
    from . import confirmdelete
    if not gone:
        return []
    doc, out = gone[0].Document, []
    names = {o.Name for o in gone}
    copies = [u for stay in weattach.stays(doc) for u in confirmdelete.users(stay) if weattach.hands_on(u)]
    for obj in copies + weattach.stays(doc):
        users = confirmdelete.users(obj)
        if users and obj.Name not in names and all(u.Name in names for u in users):
            names.add(obj.Name)
            out.append(obj)
    return out


def children(*gone):
    """[(object, the one it needs)] everything that can't be made without these features, in the order made."""
    from . import confirmdelete
    doc = gone[0].Document
    links = dict(wecopies.copies(doc))
    copies = list(links)
    out = [(o, f) for f in gone if is_system(f) for o in _inside(f)]
    seen, all_names = {f.Name for f in gone} | {o.Name for o, _f in out}, []
    todo = [f for f in gone if not is_system(f)] + [o for o, _f in out]
    while todo:
        cur = todo.pop(0)
        names, shapes = _names(cur), _shapes(cur)
        all_names.append(names)
        for obj in features(doc) + copies:
            if obj.Name in seen:
                continue
            cuts = wetrim._outputs(obj) if _kind(obj) == "WeldmentCut" else {}     # it can do with one of its bodies
            if any(names.search(text) for text in _needed(obj)) or getattr(obj, "Seed", None) is cur or \
                    weweld.is_weld_bead(obj) and _bead_on(obj, cur, shapes) or \
                    cuts and all(any(n.search(ref) for n in all_names) for ref in cuts) or \
                    obj in copies and not getattr(obj, wecopies.MEMBER, "") and wecopies.source_of(obj) in shapes or \
                    obj in copies and getattr(obj, links[obj]) is cur or \
                    wemember.is_structural_member(obj) and any(confirmdelete.links_to(obj, s) for s in shapes):
                seen.add(obj.Name)
                out.append((obj, cur))
                if is_feature(obj) or obj in copies:
                    todo.append(obj)
        for obj in _built_on(shapes):       # a sketch or plane on a face, and what is built on that
            if obj.Name in seen or is_row(obj) or _kind(obj) == "StructureSystem" or obj in copies or owner(obj) is not None:
                continue
            for o, used in [(obj, cur)] + confirmdelete.children(obj):
                if o.Name not in seen and (owner(o) is None or is_feature(o)) and not weattach.hands_on(o):
                    seen.add(o.Name)
                    out.append((o, used))
    return sorted(out, key=lambda row: row[0].ID)


def tidy(target, rows):
    """rows (deletekeep.children) of a sketch or plane that a weldment stands on, without the weldment's inner objects:
    features that need the target or a feature on it, and not every one that came later."""
    if not wemember.structural_members(target.Document):
        return rows
    known, inside, weld = {o.Name for o, _u in rows}, set(), []
    out, seen = [], {target.Name}
    for obj, used in rows:
        if used.Name in inside or used.Name not in seen and used.Name in known or is_row(obj):
            inside.add(obj.Name)
            continue
        feature = owner(obj)
        if feature is not None:
            inside.add(obj.Name)
            if feature is not obj:
                continue
            weld.append(obj)
        if obj.Name not in seen:
            seen.add(obj.Name)
            out.append((obj, used))
    return out + [row for row in (children(*weld) if weld else []) if row[0].Name not in seen]


# ---------------------------------------------------------------- the delete
def remove(gone):
    """Deletes the weldment features and copies among gone; the weldment is built once without them. Returns the rest."""
    systems = [o for o in gone if is_system(o)]
    weld = [o for o in gone if is_feature(o) and o not in systems]
    weld += [o for s in systems for o in _inside(s) if o not in weld]
    copies = [o for o in gone if is_copy(o)]
    gone = gone + left_over(gone)
    if not weld and not systems and not copies:
        return gone
    doc = (weld + systems + copies)[0].Document
    names = [o.Name for o in systems + weld]
    rest = [o.Name for o in gone if o not in weld + systems + copies]
    # first the faces that go too: they would get the error mark, and FreeWorks' question about it, in the middle of this
    for name in [o.Name for o in copies + [o for o in gone if weattach.is_stay(o)]]:
        doc.removeObject(name)
    if weld:
        wetrim.delete(*weld)
    elif copies:
        wecopies.flag(doc)          # a copy of the copy that goes
        wecutlist.update(doc)
    for name in reversed(names):
        if doc.getObject(name) is not None:
            doc.removeObject(name)
    return [o for o in map(doc.getObject, rest) if o is not None]


def settle(doc):
    """What a weldment stands on was deleted: it is built again in the same Undo step, not in one of its own."""
    if wemember.structural_members(doc):
        doc.recompute()
