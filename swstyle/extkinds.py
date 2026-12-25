# SPDX-License-Identifier: LGPL-2.1-or-later
"""Whether an outside edge of a sketch is projected or cut by the sketch's plane stays with that edge. FreeCAD keeps it in
ExternalTypes, one number for each link in their order, and leaves that list as it is when a link goes or comes back: the
edges behind it then take over each other's kind, and a projected edge that is read as a cut one is lost."""
import io
import re
import zipfile
from xml.sax.saxutils import unescape

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


_known = {}         # (doc, sketch) -> ([ids of the curves of each link], {id of a curve: kind})
_again = set()      # (doc, sketch): a curve that came back was made with another kind's number
_busy = set()


def _links(sketch):
    """[ids of the curves of each link], or None while links and curves don't belong together (one is written first)."""
    import Sketcher
    curves = {}
    for geo in list(sketch.ExternalGeo)[2:]:
        facade = Sketcher.ExternalGeometryFacade(geo)
        curves.setdefault(facade.Ref, []).append(facade.Id)
    xml = zipfile.ZipFile(io.BytesIO(bytes(sketch.dumpPropertyContent("ExternalGeometry")))).read("Persistence.xml").decode("utf-8")
    out, plain = [], {"&quot;": '"', "&apos;": "'"}
    for tag in re.findall(r"<Link\b[^>]*>", xml):
        at = {k: unescape(v, plain) for k, v in re.findall(r'\b(obj|sub|shadow)="([^"]*)"', tag)}
        ref = at.get("shadow", "").rpartition(".")[0] or at.get("sub", "")
        ids = curves.get("%s.%s" % (at.get("obj", ""), ref))
        if not ids:
            return None
        out.append(tuple(ids))
    return out


def _learn(sketch, me, links, types):
    old = _known.get(me, (None, {}))[1]
    _known[me] = links, {**old, **{i: t for ids, t in zip(links, types) for i in ids}}


def settled(doc):
    """After opening, Undo or Redo, before anything is rebuilt. The kind of a lost edge isn't kept in the sketch, but
    FreeCAD loses an edge that is still on the model only when the sketch's plane doesn't cut it any more: that one was cut."""
    import Sketcher
    for sketch in doc.findObjects("Sketcher::SketchObject"):
        lost = [f for f in map(Sketcher.ExternalGeometryFacade, list(sketch.ExternalGeo)[2:]) if f.testFlag("Missing")]
        kinds, names = {}, {}
        for facade in lost:
            name, _dot, element = facade.Ref.partition(".")
            if name not in names:
                shape = getattr(doc.getObject(name), "Shape", None)
                names[name] = {m.lstrip(";") for m in shape.ElementMap} if shape is not None else ()
            if element.lstrip(";") in names[name]:
                kinds[facade.Id] = 1
        links = _links(sketch) if kinds else None
        if links is not None:
            linked = {i for ids in links for i in ids}
            me = (doc.Name, sketch.Name)
            _known[me] = links, {i: kind for i, kind in kinds.items() if i not in linked}
            _learn(sketch, me, links, list(sketch.ExternalTypes))


def before(sketch):
    """The links or the curves are about to change."""
    me = (sketch.Document.Name, sketch.Name)
    if me in _known or me in _busy or not any(sketch.ExternalTypes):
        return
    links = _links(sketch)
    if links is not None:
        _learn(sketch, me, links, list(sketch.ExternalTypes))


def changed(sketch):
    """The links or the curves have changed: each edge gets its own kind again."""
    doc = sketch.Document
    me = (doc.Name, sketch.Name)
    if me in _busy:
        return
    if doc.Transacting or doc.Restoring:
        _known.pop(me, None)            # Undo brings the kinds back with the links
        return
    types = list(sketch.ExternalTypes)
    if me not in _known and not any(types):
        return
    links = _links(sketch)
    if links is None:
        return
    was, kinds = _known.get(me, (links, {}))
    if [ids[0] for ids in was] == [ids[0] for ids in links]:
        _learn(sketch, me, links, types)        # the same edges: FreeCAD or the user gave one another kind
        return
    right = []
    for k, ids in enumerate(links):
        kind = next((kinds[i] for i in ids if i in kinds), None)
        right.append(kind if kind is not None else types[k] if k < len(types) else 0)
    if right != types:
        had = {i for ids in was for i in ids}
        if any(right[k] != (types[k] if k < len(types) else 0) and not had.intersection(ids) for k, ids in enumerate(links)):
            _again.add(me)
        _busy.add(me)
        try:
            sketch.ExternalTypes = right
        finally:
            _busy.discard(me)
    _learn(sketch, me, links, right)


def off_plane(sketch, ref, element):
    """The curve kept under ref was cut by the sketch's plane, and that plane doesn't meet the element any more. FreeCAD
    takes a link that is put back to it as found, with the point where it was."""
    import Sketcher
    kinds = _known.get((sketch.Document.Name, sketch.Name), (None, {}))[1]
    ids = [f.Id for f in map(Sketcher.ExternalGeometryFacade, list(sketch.ExternalGeo)[2:]) if f.Ref == ref]
    if not ids or any(kinds.get(i) != 1 for i in ids):
        return False
    box = element.transformed(sketch.getGlobalPlacement().inverse().toMatrix(), True).optimalBoundingBox(False)
    return box.ZMin > 1e-6 or box.ZMax < -1e-6


def again(doc):
    """The sketches in which an edge came back and was made with the wrong kind: they need one more rebuild."""
    mine = {me for me in _again if me[0] == doc.Name}
    _again.difference_update(mine)
    return [o for o in (doc.getObject(name) for _doc, name in sorted(mine)) if o is not None]


def forget(doc=None, sketch=None):
    for me in [me for me in _known if me[0] == doc and sketch in (None, me[1])]:
        del _known[me]
    _again.difference_update([me for me in _again if me[0] == doc and sketch in (None, me[1])])


def observe(what, it):
    try:
        what(it)
    except Exception as err:
        _fw_log("extkinds.py:" + what.__name__, err)
