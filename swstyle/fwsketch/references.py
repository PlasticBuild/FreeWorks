"""Automatic references to the part, kept the SolidWorks way on stock FreeCAD.

SolidWorks keeps no copy of a part edge or corner a sketch relation points at; FreeWorks' C++
had a hidden AutomaticReference flag on such external geometry (SketchObject.addAutomaticReference).
Stock FreeCAD has no such flag and always draws external geometry, so FreeWorks records which
references it made on its own, per sketch, in a hidden string-list property (saved with the file):
"Box.Edge2", "Sketch001.Edge1", ... The relations panel and the tools ask this module whether a
reference is automatic (to name it Edge<2>@Box, to drop it with its last relation) instead of the
flag. The C++ methods are used when present (the patched build), so both builds read the same.

API (geo = the sketch geoId of the external geometry, -3 for the first one):
    add(sketch, obj, element)        geo of a reference to element of obj, made automatic when new
    find(sketch, obj, element)       geo of an existing reference, or None
    ref_of(sketch, geo)              (object name, element) behind geo, or (None, None)
    is_automatic(sketch, geo)        True for a reference FreeWorks made on its own
    automatic(sketch)                the automatic references' geos
    mark(sketch, name, element, on)  records (or forgets) a reference as automatic
    prune(sketch)                    deletes automatic references no relation uses any more
"""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import collections

import FreeCAD as App

PROPERTY = "FreeWorksAutoRefs"


def _name(obj):
    return obj if isinstance(obj, str) else obj.Name


def _element(sub):
    """Edge2 from Edge2, ;g2;SKT.Edge2 or a mapped name."""
    return sub.rsplit(";", 1)[-1].rsplit(".", 1)[-1]


def _link_list(sketch):
    out = []
    for obj, subs in sketch.ExternalGeometry:
        for sub in (subs if isinstance(subs, (list, tuple)) else (subs,)):
            out.append((obj.Name, _element(sub)))
    return out


def _ref(geo):
    try:
        import Sketcher
        return Sketcher.ExternalGeometryFacade(geo).Ref
    except Exception:
        return ""


def _lost(geo):
    try:
        import Sketcher
        return bool(Sketcher.ExternalGeometryFacade(geo).testFlag("Missing"))
    except Exception:
        return False


Owner = collections.namedtuple("Owner", "obj sub link")


def _own_name(shape, name, sub):
    """The name a sketch keeps the curves of a link under: the object's, and the element's own when it has one."""
    short = _element(sub)
    try:
        own = shape.getElementMappedName(short)
    except Exception:
        own = None
    own = own[0] if isinstance(own, (tuple, list)) else own
    if own and own != short and not own.startswith(";"):
        own = ";" + own
    return "%s.%s" % (name, own or short)


def owners(sketch):
    """What each external geometry (-3, -4, ...) was taken from: (object, element, number of its link), the link None when
    FreeCAD has lost the element. ExternalGeometry has one link for all the edges of a face and none for a lost edge,
    whose curve stays where it was: the place in one list says nothing about the other. So they are paired by the name
    the curves carry; the order only counts for a name that is new since the last rebuild."""
    links, names, shapes = [], {}, {}
    for obj, subs in sketch.ExternalGeometry:
        for sub in (subs if isinstance(subs, (list, tuple)) else (subs,)):
            try:
                shape = shapes.get(obj.Name) or shapes.setdefault(obj.Name, obj.Shape)
                names.setdefault(_own_name(shape, obj.Name, sub), len(links))
            except Exception as _fw_err:
                _fw_log("fwsketch/references.py:owners", _fw_err)
            links.append((obj, sub))
    groups = []                                 # [ref, how many curves, lost, link]
    for geo in list(sketch.ExternalGeo)[2:]:
        ref, lost = _ref(geo), _lost(geo)
        if groups and ref and groups[-1][0] == ref and groups[-1][2] == lost:
            groups[-1][1] += 1
        else:
            groups.append([ref, 1, lost, None if lost else names.get(ref)])
    left = [k for k in range(len(links)) if k not in {g[3] for g in groups}]
    out = []
    for ref, count, lost, k in groups:
        if k is None and not lost and left:
            k = left.pop(0)
        if k is not None:
            out += [Owner(links[k][0], links[k][1], k)] * count
        else:
            name, _dot, element = ref.partition(".")
            out += [Owner(sketch.Document.getObject(name) if name else None, element, None)] * count
    return out


def _links(sketch):
    """(object name, element) behind every external geometry, in geo order (-3, -4, ...); (None, None) for a lost one."""
    return [(o.obj.Name, _element(o.sub)) if o.link is not None else (None, None) for o in owners(sketch)]


def _record(sketch):
    try:
        return list(getattr(sketch, PROPERTY))
    except AttributeError:
        return []


def _store(sketch, keys):
    if not hasattr(sketch, PROPERTY):
        if not keys:
            return
        sketch.addProperty("App::PropertyStringList", PROPERTY, "FreeCAD",
                           "Part references FreeCAD made for relations (hidden)")
        try:
            sketch.setEditorMode(PROPERTY, 2)
        except Exception as _fw_err:
            _fw_log("fwsketch/references.py:98", _fw_err)
    if list(getattr(sketch, PROPERTY)) != keys:
        setattr(sketch, PROPERTY, keys)


def _key(name, element):
    return "%s.%s" % (name, _element(element))


def _binder_name(sketch, name):
    """The hidden ExtRef binder (convertentities.binder_for) that stands in for the object called
    name in this sketch's Body, when there is one: a Body's sketch cannot link outside its Body."""
    try:
        body = sketch.getParentGeoFeatureGroup()
        obj = sketch.Document.getObject(name)
        if body is None or obj is None:
            return None
        from .. import convertentities
        known = convertentities.extref_of(body, obj)
        return known.Name if known is not None else None
    except Exception as _fw_err:
        _fw_log("fwsketch/references.py:119", _fw_err)
    return None


def source_of(obj):
    """The object a reference really points at: the outside solid behind an ExtRef binder."""
    return getattr(obj, "FWExtRefOf", None) or obj


def find(sketch, obj, element):
    name, element = _name(obj), _element(element)
    links = _links(sketch)
    for k, link in enumerate(links):
        if link == (name, element):
            return -3 - k
    if any(link[1] == element for link in links):
        binder = _binder_name(sketch, name)
        if binder:
            for k, link in enumerate(links):
                if link == (binder, element):
                    return -3 - k
    return None


def ref_of(sketch, geo):
    if hasattr(sketch, "getExternalReference"):
        try:
            ref = sketch.getExternalReference(geo)[0]
            if "." in ref:
                name, element = ref.split(".", 1)
                return name, _element(element)
        except Exception as _fw_err:
            _fw_log("fwsketch/references.py:151", _fw_err)
    links = _links(sketch)
    k = -geo - 3
    if 0 <= k < len(links):
        return links[k]
    return None, None


def is_automatic(sketch, geo):
    if hasattr(sketch, "getExternalReference"):
        try:
            return bool(sketch.getExternalReference(geo)[1])
        except Exception as _fw_err:
            _fw_log("fwsketch/references.py:164", _fw_err)
    name, element = ref_of(sketch, geo)
    return name is not None and _key(name, element) in _record(sketch)


def automatic(sketch):
    return [-3 - k for k in range(len(_links(sketch))) if is_automatic(sketch, -3 - k)]


def mark(sketch, name, element, on=True):
    keys = _record(sketch)
    key = _key(_name(name), element)
    if on and key not in keys:
        keys.append(key)
    elif not on and key in keys:
        keys.remove(key)
    _store(sketch, keys)


def add(sketch, obj, element):
    """geo of the reference to element of obj; a new one is automatic. None when FreeCAD cannot
    reference it."""
    name = _name(obj)
    if hasattr(sketch, "addAutomaticReference"):
        try:
            return sketch.addAutomaticReference(name, _element(element))
        except Exception as _fw_err:
            _fw_log("fwsketch/references.py:191", _fw_err)
    geo = find(sketch, name, element)
    if geo is not None:
        return geo
    try:
        from .. import convertentities
        source = sketch.Document.getObject(name)
        if source is not None and convertentities.reads_off(sketch, source):
            raise ValueError
        sketch.addExternal(name, _element(element))
    except ValueError:
        # outside the sketch's Body: through its hidden ExtRef binder (same element names)
        try:
            from .. import convertentities
            source = sketch.Document.getObject(name)
            b = convertentities.binder_for(sketch, source) if source is not None else None
            if b is None:
                return None
            geo = find(sketch, b.Name, element)
            if geo is not None:
                return geo
            sketch.addExternal(b.Name, _element(element))
            name = b.Name
        except Exception:
            return None
    except Exception:
        return None
    geo = find(sketch, name, element)
    if geo is not None:
        mark(sketch, name, element, True)
    return geo


def _used(sketch):
    used = set()
    for c in sketch.Constraints:
        for g in (c.First, c.Second, c.Third):
            if g is not None and g <= -3:
                used.add(g)
    return used


def _drop_lost(sketch):
    """Deletes the curves of lost elements that no relation uses: nothing is left to repair, and the sketch would stay
    marked as dangling. A converted ellipse or spline (a defining reference) is a line of the sketch and stays."""
    import Sketcher
    count = 0
    while True:
        curves = [Sketcher.ExternalGeometryFacade(geo) for geo in list(sketch.ExternalGeo)[2:]]
        refs = {curves[-g - 3].Ref for g in _used(sketch) if 0 <= -g - 3 < len(curves)}
        k = next((k for k, curve in enumerate(curves) if curve.testFlag("Missing") and curve.Ref not in refs
                  and not curve.testFlag("Defining")), None)
        if k is None:
            break
        sketch.delExternal(k)               # all curves of a face go with one of them
        if len(sketch.ExternalGeo) - 2 >= len(curves):
            break
        count += 1
    if count:
        left = {_key(name, element) for name, element in _link_list(sketch)}
        lost = {o.obj.Name for o in owners(sketch) if o.link is None and o.obj is not None}
        _store(sketch, [key for key in _record(sketch) if key in left or key.split(".")[0] in lost])
    return count


def prune(sketch):
    """Deletes the automatic references no relation uses (SolidWorks keeps no copy of the edge);
    returns how many. Run it inside the caller's undo step, after a relation is deleted."""
    lost = 0
    try:
        lost = _drop_lost(sketch)
    except Exception as _fw_err:
        _fw_log("fwsketch/references.py:drop_lost", _fw_err)
    used = _used(sketch)
    links = _links(sketch)
    gone = {links[-g - 3] for g in automatic(sketch) if g not in used}
    gone -= {links[-g - 3] for g in used if 0 <= -g - 3 < len(links)}  # a link's other geometry is used
    if not gone:
        return lost
    keys = _record(sketch)
    order = _link_list(sketch)
    for k in sorted((order.index(link) for link in gone), reverse=True):
        name, element = order[k]
        types = list(sketch.ExternalTypes)
        sketch.delExternal(links.index((name, element)))        # by a curve's number; the others of its link go with it
        links = [link for link in links if link != (name, element)]
        if len(types) > k and list(sketch.ExternalTypes) == types:
            # stock 1.1.4 leaves ExternalTypes unshifted, so an intersection link would pass its
            # type to the next one (which then goes missing)
            sketch.ExternalTypes = types[:k] + types[k + 1:]
        if _key(name, element) in keys:
            keys.remove(_key(name, element))
    _store(sketch, keys)
    from . import neighbours
    neighbours.prune(sketch, {name for name, _element in gone})
    return lost + len(gone)
