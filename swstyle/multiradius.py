# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Multi Radius Fillet: every picked edge (or face, or loop) keeps a radius of its
own, all made in one fillet so the corners where they meet blend.

FreeCAD's PartDesign Fillet has one radius, so a multi radius fillet is a
PartDesign::FeaturePython of its own (same tree place, icon and page as Fillet1). Its solid is
made by OpenCascade's fillet with a radius per edge, the one FreeCAD's Part Fillet uses, run in
a hidden scratch document.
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

import re

import FreeCAD as App
from . import arcfillet, scratchdoc

TYPE = "PartDesign::FeaturePython"
ICON = "FEATURES_FILLET"


def is_multi_radius(obj):
    try:
        return obj.TypeId == TYPE and isinstance(obj.Proxy, MultiRadiusFeature)
    except Exception:
        return False


def _same_edge(a, b):
    if a.isSame(b):
        return True
    try:
        if abs(a.Length - b.Length) >= 1e-7:
            return False
        # A common midpoint and length do not distinguish crossing lines
        # or circles in different planes. Also check the trimmed path.
        if (a.CenterOfMass - b.CenterOfMass).Length >= 1e-7:
            return False
        import Part
        return all(a.distToShape(Part.Vertex(b.valueAt(
            b.FirstParameter + t * (b.LastParameter - b.FirstParameter))))[0] < 1e-6
                   for t in (0.0, 0.25, 0.5, 0.75, 1.0))
    except Exception:
        return False


def sharp_edges(shape, face):
    """The edges a picked face rounds (SolidWorks): its edges where the next face meets it at an
    angle. A smooth edge (a flat wall running tangent into a rounded corner, a cylinder's seam)
    has nothing to round; OpenCascade refused the whole fillet over it (Triple Clamp, 25:00)."""
    import Part
    out = []
    edges = face.Edges
    # Each ancestorsOfType call walks the part. On a perforated face,
    # collect adjacent faces in one pass and discard the index after the pick.
    adjacent = None
    # Unpacking unrelated solids can cost more than the native queries.
    if len(edges) >= 96 and shape.countElement("Face") <= 2 * len(edges):
        adjacent = {}
        for other in shape.Faces:
            if not other.isSame(face):
                for candidate in other.Edges:
                    adjacent.setdefault(candidate.hashCode(), []).append((candidate, other))
    for e in edges:
        try:
            if e.isSeam(face):
                continue
        except Exception:
            pass
        try:
            if adjacent is None:
                others = [f for f in shape.ancestorsOfType(e, Part.Face) if not f.isSame(face)]
            else:
                others = [f for candidate, f in adjacent.get(e.hashCode(), ()) if candidate.isSame(e)]
            if len(others) == 1 and _smooth(face, others[0], e):
                continue
        except Exception as _fw_err:
            _fw_log("multiradius.py:sharp_edges", _fw_err)
        out.append(e)
    return out


def _smooth(f1, f2, edge, tol=1e-4):
    """The two faces are tangent along the edge (checked at three points)."""
    for s in (0.25, 0.5, 0.75):
        p = edge.valueAt(edge.FirstParameter + s * (edge.LastParameter - edge.FirstParameter))
        n1 = f1.normalAt(*f1.Surface.parameter(p))
        n2 = f2.normalAt(*f2.Surface.parameter(p))
        if abs(abs(n1.dot(n2)) - 1.0) > tol:
            return False
    return True


def _owner_center(shape, edge):
    import Part
    if not hasattr(shape, "ancestorsOfType"):
        return None
    owners = shape.ancestorsOfType(edge, Part.Solid)
    return owners[0].CenterOfMass if len(owners) == 1 else None


def _copied_match(base, source, edges, edge):
    matches = []
    for index, candidate in enumerate(edges, 1):
        if _same_edge(candidate, edge):
            matches.append(index)
            if hasattr(base, "countElement") and base.countElement("Solid") == 1:
                break
    if len(matches) > 1:
        center = _owner_center(source, edge)
        owned = []
        if center is not None:
            for index in matches:
                other = _owner_center(base, edges[index - 1])
                if other is not None and (other - center).Length < 1e-6:
                    owned.append(index)
        return owned[0] if len(owned) == 1 else None
    return matches[0] if matches else None


def _copy_index(base, source, edge):
    # A deep copy loses topology identity but preserves edge order. Check
    # the geometry before trusting the index on a rebuilt or reordered part.
    try:
        kind, index = source.findSubShape(edge)
        if kind != "Edge" or index <= 0:
            return None
        candidate = base.getElement("Edge%d" % index)
        if abs(candidate.Length - edge.Length) >= 1e-7:
            return None
        for fraction in (0.0, 0.25, 0.5, 0.75, 1.0):
            p = edge.valueAt(edge.FirstParameter + fraction * (edge.LastParameter - edge.FirstParameter))
            q = candidate.valueAt(candidate.FirstParameter + fraction * (candidate.LastParameter - candidate.FirstParameter))
            if (p - q).Length >= 1e-7:
                return None
        if base.countElement("Solid") > 1:
            center = _owner_center(source, edge)
            other = _owner_center(base, candidate)
            if center is None or other is None or (other - center).Length >= 1e-6:
                return None
        return index
    except Exception:
        return None


def _rim_bounds(wire, count, center):
    # Store bounds relative to the face so translating a plate is harmless.
    box = wire.BoundBox
    return [count,
            box.XMin - center.x, box.YMin - center.y, box.ZMin - center.z,
            box.XMax - center.x, box.YMax - center.y, box.ZMax - center.z]


def _inner_rims(shape, picks, bounds=None):
    """Names of selected edges on an inner wire, in selection order."""
    names = {s: s.rsplit(".", 1)[-1] for s in picks}
    names = {s: n for s, n in names.items() if n.startswith("Edge") and n[4:].isdigit()}
    if not names or shape.countElement("Wire") <= shape.countElement("Face"):
        return []
    if len(names) <= 8:
        import Part
        out = []
        last_wire = last_box = None
        for sub, name in names.items():
            try:
                edge = shape.getElement(name)
            except Exception as err:
                raise RuntimeError("Select %s again. Its reference has changed." % sub) from err
            # A loop selection often supplies every edge of the same hole.
            if last_wire is not None and last_wire.findSubShape(edge)[0] == "Edge":
                out.append(sub)
                bounds[sub] = last_box
                continue
            for face in shape.ancestorsOfType(edge, Part.Face):
                if face.countElement("Wire") <= 1 or face.OuterWire.findSubShape(edge)[0] == "Edge":
                    continue
                out.append(sub)
                if bounds is not None:
                    last_wire = face.ancestorsOfType(edge, Part.Wire)[0]
                    last_box = _rim_bounds(last_wire, face.countElement("Wire"), face.BoundBox.Center)
                    bounds[sub] = last_box
                break
        return out
    # For broad selections walk the inner wires once instead of searching
    # the entire solid for every selected edge's adjacent faces.
    inside = {}
    wanted = set(names.values())
    for face in shape.Faces:
        count = face.countElement("Wire")
        if count <= 1:
            continue
        outer = face.OuterWire
        center = face.BoundBox.Center if bounds is not None else None
        for wire in face.Wires:
            if wire.isSame(outer):
                continue
            box = None
            for edge in wire.Edges:
                kind, index = shape.findSubShape(edge)
                name = "Edge%d" % index
                if kind == "Edge" and name in wanted:
                    if bounds is not None and box is None:
                        box = _rim_bounds(wire, count, center)
                    inside[name] = box
            if len(inside) == len(wanted):
                break
        if len(inside) == len(wanted):
            break
    if bounds is not None:
        bounds.update((sub, inside[name]) for sub, name in names.items() if name in inside)
    return [sub for sub, name in names.items() if name in inside]


def restored_rims(obj):
    """Read older files' saved picks without writing to the document on open."""
    if not hasattr(obj, "FwRimBounds") and obj.Base:
        try:
            # (while the file is read the feature itself always shows Touched; its parent shows
            # the state it was saved in)
            from . import persistrefs
            if persistrefs._saved_stale(obj, [obj.Base]) \
                    and any(s.rsplit(".", 1)[-1].lstrip("?").startswith("Edge") for s in obj.Base[1]):
                # Saved before it was rebuilt on a changed parent: the parent's edges now are
                # not the ones picked. Do not learn the picks from it; ask for them again.
                obj.Proxy._fw_stale = True
                _needs(obj, True)        # kept when saved: only a new pick clears it
                return
            bounds = {}
            obj.Proxy._original_rims = _inner_rims(obj.Base[0].Shape, obj.Base[1], bounds)
            obj.Proxy._original_bounds = {s: v for s, v in bounds.items() if v[0] > 1}
        except Exception as err:
            _fw_log("multiradius.restored_rims", err)


def _set_rims(obj, items):
    if not hasattr(obj, "FwInnerRimEdges"):
        obj.addProperty("App::PropertyStringList", "FwInnerRimEdges", "FreeCAD",
                        "Edges selected on an inner boundary")
        obj.setEditorMode("FwInnerRimEdges", 2)
    if list(obj.FwInnerRimEdges) != items:
        obj.FwInnerRimEdges = items


def repick_rim(obj, name):
    """An explicit new pick can reuse the number of a missing inner edge."""
    old = getattr(obj, "FwInnerRimEdges", getattr(obj.Proxy, "_original_rims", ()))
    if name in old:
        _set_rims(obj, [s for s in old if s != name])
    obj.Proxy._fw_explicit = set(getattr(obj.Proxy, "_fw_explicit", ())) | {name}
    obj.Proxy._fw_stale = False
    _needs(obj, False)


def _needs(obj, on):
    try:
        from . import persistrefs
        persistrefs._flag(obj, on)
    except Exception as err:
        _fw_log("multiradius._needs", err)


def _set_bounds(obj, current):
    import json
    if not hasattr(obj, "FwRimBounds"):
        obj.addProperty("App::PropertyString", "FwRimBounds", "FreeCAD",
                        "Selected hole boundaries on faces with several holes")
        obj.setEditorMode("FwRimBounds", 2)
    obj.FwRimBounds = json.dumps(current, separators=(",", ":"))


def _preserve_rims(obj):
    # A failed edit can still be saved. Keep the last valid picks from
    # older files before validation can reject the changed parent.
    if not hasattr(obj, "addProperty") or getattr(obj.Document, "Restoring", False):
        return
    if not hasattr(obj, "FwInnerRimEdges"):
        original = getattr(obj.Proxy, "_original_rims", ())
        if original:
            _set_rims(obj, original)
    if not hasattr(obj, "FwRimBounds"):
        bounds = getattr(obj.Proxy, "_original_bounds", {})
        if bounds:
            _set_bounds(obj, bounds)


RIM_TOL = 1e-3     # mm: a hole is the picked one only where its centre still is


def _same_hole(a, b):
    return all(abs((a[i] + a[i + 3]) - (b[i] + b[i + 3])) <= 2 * RIM_TOL for i in (1, 2, 3))


def _guard_bounds(obj, old, bounds, subs, mapped):
    """When one hole is deleted, another inner wire can inherit its number.

    A part without naming history (an imported or plain solid) names edges by number only: the
    number of a picked hole edge can then belong to another hole, the same size or not, whatever
    the count of holes. Such a pick is kept only where the hole's centre still is; otherwise the
    feature asks for a new pick, as SolidWorks reports a missing reference."""
    import json
    if hasattr(obj, "FwRimBounds"):
        previous = json.loads(obj.FwRimBounds or "{}")
    else:
        previous = dict(getattr(obj.Proxy, "_original_bounds", {}))
    stored = dict(previous)
    picked = previous.pop("*", None)
    explicit = getattr(obj.Proxy, "_fw_explicit", set())
    for name in set(old).intersection(previous, bounds):
        a, b = previous[name], bounds[name]
        if not mapped and name not in explicit and not _same_hole(a, b):
            raise RuntimeError("The hole at %s changed. Remove the missing pick and select again." % name)
        if b[0] < a[0] and any(a[i + 3] + 1e-6 < b[i] or b[i + 3] + 1e-6 < a[i]
                               for i in (1, 2, 3)):
            raise RuntimeError("The hole at %s changed. Remove the missing pick and select again." % name)
    # A hole pick renumbered without history: the new number must be on the same hole.
    vanished = [n for n in old if n not in subs and n not in explicit]
    if vanished and not mapped:
        known = set(picked if picked is not None else old)
        holes = [previous[n] for n in vanished if n in previous]
        for sub in subs:
            if sub in known or sub in explicit:
                continue
            if sub in bounds and any(_same_hole(bounds[sub], v) for v in holes):
                continue
            raise RuntimeError("The hole at %s changed. Remove the missing pick and select again."
                               % vanished[0])
    current = {s: v for s, v in bounds.items() if v[0] > 1}
    current["*"] = list(subs)
    if current != stored:
        _set_bounds(obj, current)
    obj.Proxy._fw_explicit = set()


def _guard_rims(obj, subs):
    # FreeCAD may leave a plain Edge10 when the hole owning it disappears.
    # An exterior Edge10 then exists but is not the previous selection.
    if not hasattr(obj, "addProperty"):
        return
    old = getattr(obj, "FwInnerRimEdges", getattr(obj.Proxy, "_original_rims", ()))
    bounds = {}
    shape = obj.Base[0].Shape
    now = _inner_rims(shape, subs, bounds)
    missing = set(old).intersection(subs).difference(now)
    if missing:
        raise RuntimeError("The inner boundary at %s changed. Remove the missing pick and select again."
                           % sorted(missing)[0])
    if old or now:
        _guard_bounds(obj, old, bounds, subs, _named(shape, subs))
        _set_rims(obj, now)


def _named(shape, subs):
    """True when FreeCAD names every picked edge through the features that made it (a tag after
    ;:H). A plain or imported solid has no names or only numbered ones (Edge10;:H,E)."""
    import re
    edges = [s.rsplit(".", 1)[-1].lstrip("?") for s in subs]
    edges = [n for n in edges if n.startswith("Edge")]
    try:
        return bool(edges) and all(re.search(r";:H-?[0-9a-fA-F]+", str(shape.getElementMappedName(n) or ""))
                                   for n in edges)
    except Exception:
        return False


def by_its_own(obj, base, pairs, make):
    """make()'s fillet of these (edge number, radius) pairs; or, where all have one radius and make() refuses them or is off, the
    one made on the boss or cut of these edges alone."""
    from . import ownround
    radii = [r for _i, r in pairs]
    if not radii or max(radii) - min(radii) > 1e-6:
        return make()
    return ownround.checked(ownround.Round(radii[0]), obj.BaseFeature, base, [base.Edges[i - 1] for i, _r in pairs], make)


def feature_subs(obj):
    """Read persisted picks before resolving any shape or expanding a body pick."""
    _preserve_rims(obj)
    if not obj.Base:
        raise RuntimeError("Select the items again. The reference is missing.")
    subs = list(obj.Base[1])
    for sub in subs:
        # A lost FreeCAD reference can still name a real edge on a
        # different surface. Leave repair to the reference tools.
        if sub.startswith("?") or sub.rsplit(".", 1)[-1].startswith("?"):
            raise RuntimeError("Select %s again. Its reference has changed." % sub)
    if getattr(getattr(obj, "Proxy", None), "_fw_stale", False) or getattr(obj, "FwNeedsRepick", False):
        raise RuntimeError("The part changed before this file was saved. Edit the feature and select "
                           "the edges again.")
    _guard_rims(obj, subs)
    return subs


def edge_radii(base, source, subs, radii, default):
    """[(edge index in base, 1-based, radius)] for the picked items, a later pick winning."""
    out = {}
    find = getattr(base, "findSubShape", None)
    edges = None
    same_count = None
    for k, sub in enumerate(subs):
        r = radii[k] if k < len(radii) else default
        name = sub.split(".")[-1].lstrip("?")
        try:
            if not name:
                picked = list(source.Edges)
            else:
                g = source.getElement(name)
                picked = sharp_edges(source, g) if name.startswith("Face") else [g]
        except Exception as err:
            raise RuntimeError("Select %s again. Its reference has changed." % sub) from err
        for e in picked:
            # Coincident edges can belong to different solids. Prefer the
            # exact edge in the base shape before comparing copied geometry.
            if find is not None:
                kind, index = find(e)
                if kind == "Edge" and index > 0:
                    out[index] = r
                    continue
            if same_count is None:
                same_count = (hasattr(base, "countElement") and hasattr(source, "countElement")
                              and base.countElement("Edge") == source.countElement("Edge"))
            if same_count:
                index = _copy_index(base, source, e)
                if index is not None:
                    out[index] = r
                    continue
            if edges is None:
                edges = base.Edges
            i = _copied_match(base, source, edges, e)
            if i is None:
                raise RuntimeError("Select %s again. Its edge could not be identified on this part."
                                   % (sub or "the part"))
            out[i] = r
    return sorted(out.items())


_scratch = None
_scratch_name = None
_members = {}
_preview_busy = False


def _private(doc, name):
    if doc is None or not name:
        return False
    try:
        if App.getDocument(name) is not doc:
            return False
    except NameError:
        return False
    return bool(getattr(doc, "Temporary", False) and not doc.FileName
                and not getattr(doc, "Partial", False) and not getattr(doc, "Restoring", False))


def _same_members(doc, expected):
    objs = doc.Objects
    return len(objs) == len(expected) and all(expected.get(o.Name) is o for o in objs)


def _require_preview(doc, *, complete=True):
    if doc is not _scratch or not _private(doc, _scratch_name):
        raise RuntimeError("The preview document changed. Keep the open models for review.")
    if complete and not _same_members(doc, _members):
        raise RuntimeError("The preview objects changed. Start the preview again.")


def _remember_preview(doc, *objects):
    """Only explicit creation results and their native child objects can join the preview."""
    _require_preview(doc, complete=False)
    additions = {}
    for item in objects:
        key = item.Name
        if doc.getObject(key) is not item or (key in _members and _members[key] is not item):
            raise RuntimeError("A preview object was replaced.")
        additions[key] = item
    if not _same_members(doc, {**_members, **additions}):
        raise RuntimeError("Another object appeared in the preview document.")
    _members.update(additions)


def _add_preview(doc, type_id, name):
    _require_preview(doc)
    item = doc.addObject(type_id, name)
    _remember_preview(doc, item)
    return item


def _remove_preview(doc, item):
    """Never remove another callback's object, even if it reused our internal name."""
    _require_preview(doc)
    key = next((name for name, obj in _members.items() if obj is item), None)
    if key is None or doc.getObject(key) is not item or item.InList:
        raise RuntimeError("Cannot safely remove this preview object.")
    doc.removeObject(key)
    _require_preview(doc, complete=False)
    if doc.getObject(key) is not None or _members.get(key) is not item:
        raise RuntimeError("The preview object changed during removal.")
    del _members[key]
    _require_preview(doc)


def _scratch_doc():
    """Keep the preview open. Closing it during an edit can commit the active Undo step."""
    global _preview_busy
    if _preview_busy:
        raise RuntimeError("The preview is being prepared.")
    _preview_busy = True
    try:
        return _prepare_preview()
    finally:
        _preview_busy = False


def _prepare_preview():
    global _scratch, _scratch_name, _members
    active = App.ActiveDocument
    reuse = (_scratch is not None and _private(_scratch, _scratch_name)
             and _same_members(_scratch, _members))
    if reuse:
        doc, name, members = _scratch, _scratch_name, _members
        if getattr(doc, "Recomputing", False):
            raise RuntimeError("The preview is still recomputing.")
    else:
        # FreeCAD can return an existing temporary document for a requested name.
        before = dict(App.listDocuments())
        name = "FreeWorksMultiRadius"
        if name in before:
            import uuid
            name += "_" + uuid.uuid4().hex
        doc = App.newDocument(name, hidden=True, temp=True)
        if (name in before or any(obj is doc for obj in before.values())
                or not _private(doc, name) or doc.Objects):
            raise RuntimeError("FreeCAD did not create a separate empty preview document.")
        members = {}

    def current():
        if (not _private(doc, name) or not _same_members(doc, members)
                or (active is not None and not scratchdoc.is_open(active))
                or (App.ActiveDocument is not None and App.ActiveDocument is not active
                    and App.ActiveDocument is not doc)):
            raise RuntimeError("A document changed while preparing the preview.")

    if not reuse:
        current()
    align = (active is not None and active is not doc and hasattr(active, "UnitSystem")
             and doc.UnitSystem != active.UnitSystem)
    if reuse and not align:
        return doc
    if align:
        scratchdoc.match_units(doc, active)
        current()
    if not reuse:
        doc.UndoMode = 0
        for type_id, key in (("Part::Feature", "Base"), ("Part::Fillet", "Fillet"),
                             ("Part::Chamfer", "Chamfer")):
            current()
            item = doc.addObject(type_id, key)
            members[key] = item
            current()
            if key != "Base":
                item.Base = members["Base"]
    current()
    if active is not None and App.ActiveDocument is not active:
        App.setActiveDocument(active.Name)
        current()
        if App.ActiveDocument is not active:
            raise RuntimeError("The original model is no longer active.")
    if not reuse:
        _scratch, _scratch_name, _members = doc, name, members
    _not_modified(doc)
    _require_preview(doc)
    return doc


def per_edge(shape, kind, edges):
    """shape filleted ("Fillet") or chamfered ("Chamfer") edge by edge: edges = [(edge index
    in shape, 1-based, size 1, size 2)]. A chamfer's size 1 is on the edge's first face
    (shape.ancestorsOfType(edge, Part.Face)[0])."""
    global _preview_busy
    if kind not in ("Fillet", "Chamfer"):
        raise ValueError("Choose Fillet or Chamfer.")
    scratch = _scratch_doc()
    # Setting Shape and Edges calls observers synchronously, even outside
    # recompute. A second request must not overwrite or empty our Base.
    _preview_busy = True
    try:
        return _edge_preview(scratch, shape, kind, edges)
    finally:
        _preview_busy = False


def _edge_preview(scratch, shape, kind, edges):
    b, f = _members["Base"], _members[kind]
    if f.Base is not b:
        raise RuntimeError("The preview feature no longer uses its original base.")
    plain = _plain(shape)
    rows = [(i, float(r1), float(r2)) for i, r1, r2 in edges]
    if kind == "Fillet":
        rows = arcfillet.safe_rows(plain, rows)
    elif arcfillet.endless(plain, [plain.Edges[i - 1] for i, *_sizes in rows], (), rows):
        raise RuntimeError(arcfillet.REFUSED_CHAMFER)
    _hide_scratch(b, f)
    _require_preview(scratch)
    try:
        b.Shape = plain
        _require_preview(scratch, complete=False)
        f.Edges = rows
        _require_preview(scratch)
        try:
            scratch.recompute([f])
        except Exception:
            _require_preview(scratch)
            scratch.recompute()
        _require_preview(scratch)
        out = f.Shape
        if kind == "Fillet" and f.isValid():
            from . import filletrescue
            out = filletrescue.repaired(out, plain)
        out = out.copy()
        ok = f.isValid() and not out.isNull() and out.isValid()
        if ok:
            _checked_valid(out)
    finally:
        _require_preview(scratch)
        b.Shape = Part_empty()
        _not_modified(scratch)
    if ok:
        from . import filletrescue
        try:
            # Shape.Edges materializes every edge. Do that once per result,
            # even when a picked face contributed hundreds of entries.
            available = shape.Edges
            ok = filletrescue.plausible(shape, out, [available[i - 1] for i, r1, r2 in edges])
        except Exception as _fw_err:
            _fw_log("multiradius.py:126", _fw_err)
    if not ok:
        raise RuntimeError("The %s could not be made at these sizes: try smaller ones." % kind.lower())
    if len(out.Solids) == 1:
        out = out.Solids[0]
    return _own_names(out, shape, b.ID, f.ID)


_NAME = re.compile(r"(?<!\w)(Edge|Face|Vertex)([0-9]+)(?!\w)|;:H(-?[0-9a-f]+)(?::([0-9a-f]+))?(,[FEVW])?")


def _written_out(hasher, name, depth=0):
    """name with every id of hasher's table written out ("#1a:2" is the table's text for 1a with a 2 behind its first
    word)."""
    if hasher is None or "#" not in name or depth > 60:
        return name

    def one(m):
        text, number = hasher.getID(int(m.group(1), 16)).Data, m.group(2)
        if number:
            head, mark, rest = text.partition(";")
            text = head + (number if head.endswith(":") else str(int(number, 16))) + mark + rest
        return _written_out(hasher, text, depth + 1)
    return re.sub(r"#([0-9a-f]+)(?::([0-9a-f]+))?", one, name)


def _own_names(out, shape, given, made):
    """out with the names of shape's faces and edges, as FreeCAD's own fillet has them. It was made from a copy without
    names (_plain) in another document, so its names say "the 4th edge of" that copy, and after a cut before the fillet
    the 4th edge is another one: a later fillet or chamfer went there. given: the id of the copy there, made: that of the
    result."""
    try:
        try:
            from .picktrail import expand
        except ImportError:
            expand = _written_out       # a build without the pick guard
        base, hasher, names = {}, out.Hasher, {}
        tag = "%x" % shape.Tag if shape.Tag else ""

        def own(name):
            new, end, moved = "", 0, [(0, 0)]       # moved: (place in name, place in new) after each change
            for m in _NAME.finditer(name):
                new += name[end:m.start()]
                end = m.end()
                if m.group(1):
                    sub = m.group(1) + m.group(2)
                    if sub not in base:
                        got = shape.getElementMappedName(sub) if shape.ElementMapSize else sub
                        base[sub] = (got[0] if isinstance(got, (tuple, list)) else got) or sub
                    new += base[sub]
                elif int(m.group(3), 16) == made:
                    continue                        # (the feature's own id: FreeCAD writes it when it is used further)
                elif int(m.group(3), 16) != given:
                    new += m.group(0)
                else:
                    if m.group(4):                  # how much text in front of it the last step wrote
                        at = m.start() - int(m.group(4), 16)
                        was, now = next(x for x in reversed(moved) if x[0] <= at)
                        new += ";:H%s:%x%s" % (tag, len(new) - (now + at - was), m.group(5) or "")
                    elif tag:
                        new += ";:H%s%s" % (tag, m.group(5) or "")
                moved.append((end, len(new)))
            return new + name[end:]

        for name, element in out.ElementMap.items():
            names[own(expand(hasher, name))] = element
        if names:
            named = out.copy()
            named.ElementMap = {}
            if shape.Hasher is not None:
                named.Hasher = shape.Hasher
            named.Tag = 0
            named.ElementMap = names
            return named
    except Exception as err:
        _fw_log("multiradius.py:own_names", err)
    return out


def _hide_scratch(*items):
    """The scratch document's members are never shown, but FreeCAD made their 3D look whenever
    their Shape changed (an 806-face plate: 0.5 s per pick in the Fillet page). Hidden, the
    look is not made (FilletQuickLean)."""
    try:
        if not App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("FilletQuickLean", True):
            return
    except Exception:
        return
    for item in items:
        try:
            vo = getattr(item, "ViewObject", None)
            if vo is not None and vo.Visibility:
                vo.Visibility = False
        except Exception as _fw_err:
            _fw_log("multiradius.py:hide scratch", _fw_err)


_VALID = []     # shapes OpenCascade's check passed (FilletPickLean): the page checks the same result again


def _pick_lean_on():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("FilletPickLean", True)
    except Exception:
        return True


def _checked_valid(shape):
    if not _pick_lean_on():
        return
    _VALID.insert(0, shape)
    del _VALID[4:]


def known_valid(shape):
    """shape.isValid(), without checking again a shape this preview checked already (same TShape:
    isPartner; validity does not depend on placement). 1 s on an 848-face plate result."""
    if _pick_lean_on():
        try:
            if any(v.isPartner(shape) for v in _VALID):
                return True
        except Exception as _fw_err:
            _fw_log("multiradius.py:known valid", _fw_err)
    from . import soundshape
    return soundshape.sound(shape)


def _plain(shape):
    """shape without the element names of the feature that made it: Part::Fillet looks its
    edges up by those names and finds none for a shape filleted once already (Corner tab)."""
    import Part
    try:
        out = Part.Shape()
        out.importBrepFromString(shape.exportBrepToString())
        return out
    except Exception:
        return shape


def _single_fillet(shape, index, radius):
    """Try the same constant-radius kernel operation without a document rebuild.

    A failed temporary Part::Fillet reports a document error to the user
    even when the following overflow construction succeeds.
    """
    from . import filletrescue, soundshape
    plain = _plain(shape)
    plain.Tag = 1
    try:
        out = filletrescue.repaired(arcfillet.make(plain, radius, [plain.Edges[index - 1]]), plain)
        if (not out.isNull() and soundshape.sound(out) and len(out.Solids) == 1
                and filletrescue.plausible(shape, out, [shape.Edges[index - 1]])):
            return _own_names(out.Solids[0], shape, 1, 0)
    except Exception as err:
        _fw_log("multiradius.single", err)
    from . import setbackfillet as _sb
    if _sb.quick_skip("rescue"):
        raise RuntimeError("The fillet could not be made at these sizes: try smaller ones.")
    try:
        return filletrescue.rescue(shape, [(index, radius)])[0]
    except Exception as err:
        raise RuntimeError("The fillet could not be made at these sizes: try smaller ones.") from err


def multi_fillet(shape, pairs):
    """shape with a fillet of radius r on edge i for every (i, r)."""
    if not pairs:
        raise RuntimeError("Select items to fillet.")
    if min(r for i, r in pairs) <= 0:
        raise RuntimeError("Radii must be more than zero.")
    if len(pairs) == 1:
        return _single_fillet(shape, *pairs[0])
    try:
        return per_edge(shape, "Fillet", [(i, r, r) for i, r in pairs])
    except RuntimeError:
        # SolidWorks makes some that OpenCascade refuses: an overflowing fillet (Default picks
        # Keep surface / Keep edge), three or more edges into one corner (filletrescue.py)
        from . import filletrescue, setbackfillet as _sb
        if _sb.quick_skip("rescue"):
            raise
        try:
            return filletrescue.rescue(shape, pairs)[0]
        except Exception as _fw_err:
            _fw_log("multiradius.py:161", _fw_err)
        raise


def _chains(shape, idx, edges=None):
    """idx (1-based edge indices) in groups of edges that touch end to end: a loop or a tangent
    chain is rounded in one go."""
    groups = []
    if edges is None:
        edges = shape.Edges
    for i in idx:
        pts = [v.Point for v in edges[i - 1].Vertexes]
        hit = [g for g in groups if any(p.distanceToPoint(q) < 1e-6 for p in pts for q in g[1])]
        new = ([i], list(pts))
        for g in hit:
            new[0].extend(g[0])
            new[1].extend(g[1])
            groups.remove(g)
        groups.append(new)
    return [sorted(g[0]) for g in groups]


def _mid(e):
    return e.valueAt((e.FirstParameter + e.LastParameter) / 2)


def _find(shape, point, bounds=None):
    """Return only a unique edge through the original midpoint after a rebuild."""
    import Part
    if bounds is None:
        bounds = _edge_bounds(shape)
    v, match = Part.Vertex(point), None
    for j, (e, center, reach) in enumerate(bounds, 1):
        if (center - point).Length > reach:
            continue
        if e.distToShape(v)[0] < 1e-5:
            if match is not None:
                return None
            match = j
    return match


def _edge_bounds(shape):
    return [(e, bb.Center, bb.DiagonalLength / 2 + 1e-4)
            for e in shape.Edges for bb in (e.BoundBox,)]


def _pass(shape, found):
    """One pass: OpenCascade's own fillet straight on the shape when the radii are the same (no
    scratch document: inside a recompute its later rounds came back refused), else multi_fillet."""
    radii = set(r for j, r in found)
    if len(radii) > 1:
        return multi_fillet(shape, found)
    available = shape.Edges
    edges = [available[j - 1] for j, r in found]
    from . import filletrescue
    out = filletrescue.repaired(arcfillet.make(shape, radii.pop(), edges), shape)
    if out.isNull() or not out.isValid() or not out.Solids:
        raise RuntimeError("refused")
    if not filletrescue.plausible(shape, out, edges):
        raise RuntimeError("refused")
    return out.Solids[0] if len(out.Solids) == 1 else out


def _healed(shape):
    """shape, or a fixed copy when OpenCascade's check finds it broken (a body's base feature
    copied from an imported part came back "Unorientable" and refused every fillet; SolidWorks
    heals such a body on import)."""
    try:
        if shape.isValid():
            return shape
        fixed = shape.copy()
        fixed.fix(1e-7, 1e-7, 1e-7)
        if fixed.isValid():
            return fixed
    except Exception as _fw_err:
        _fw_log("multiradius.py:228", _fw_err)
    return shape


def in_passes(shape, pairs):
    """OpenCascade refuses some sets of edges in one go that it rounds a few chains at a time
    (an alloy wheel's hub circles; SolidWorks makes them as one fillet). The chains are halved
    until each part works, every part on the result of the last. Returns (shape, passes); raises
    naming the edges it cannot round, alone or after the others."""
    radius = dict(pairs)
    edges = shape.Edges
    if not radius or any(i < 1 or i > len(edges) for i in radius):
        raise RuntimeError("Select the edges to fillet again.")
    chains = [[(_mid(edges[i - 1]), radius[i], i) for i in c]
              for c in _chains(shape, list(radius), edges)]
    state = {"shape": _healed(shape), "passes": 0, "bad": []}

    def run(groups):
        cur = state["shape"]
        items = [x for g in groups for x in g]
        # Midpoints can coincide on touching parts. Keep the actual
        # selection until an earlier pass or a repair changes the topology.
        if cur is shape:
            found = [(i, r) for p, r, i in items]
        else:
            bounds = _edge_bounds(cur)
            found = [(_find(cur, p, bounds), r) for p, r, i in items]
        resolved = (all(j is not None for j, r in found)
                    and len({j for j, r in found}) == len(found))
        if resolved:
            try:
                state["shape"] = _pass(cur, found)
                state["passes"] += 1
                return
            except Exception as _fw_err:
                _fw_log("multiradius.py:251", _fw_err)
        if len(groups) == 1:
            if resolved:
                from . import filletrescue
                try:
                    state["shape"] = filletrescue.rescue(cur, found)[0]
                    state["passes"] += 1
                    return
                except Exception as _fw_err:
                    _fw_log("multiradius.py:260", _fw_err)
            state["bad"] += [i for p, r, i in items]
            return
        h = len(groups) // 2
        run(groups[:h])
        run(groups[h:])

    run(chains)
    if state["bad"]:
        bad = ["Edge%d" % i for i in sorted(state["bad"])]
        names = ", ".join(bad[:8]) + (" and %d more" % (len(bad) - 8) if len(bad) > 8 else "")
        one = len(bad) == 1
        raise RuntimeError("The fillet could not be made at this size on %s: try a smaller value, or leave %s out."
                           % (names, "it" if one else "them"))
    return state["shape"], state["passes"]


def _not_modified(doc):
    """The scratch document never asks to be saved (the close prompt lists modified ones)."""
    try:
        _require_preview(doc)
        import FreeCADGui as Gui
        g = Gui.getDocument(_scratch_name)
        if g is not None:
            _require_preview(doc)
            g.Modified = False
    except Exception as _fw_err:
        _fw_log("multiradius.py:285", _fw_err)


def Part_empty():
    import Part
    return Part.Shape()


class MultiRadiusFeature:
    def __init__(self, obj):
        self.setup(obj)
        obj.Proxy = self

    def setup(self, obj):
        props = obj.PropertiesList
        if "Base" not in props:
            obj.addProperty("App::PropertyLinkSub", "Base", "Fillet", "Items to fillet")
        if "Radius" not in props:
            obj.addProperty("App::PropertyLength", "Radius", "Fillet", "Radius of a new item")
            obj.Radius = 1.0
        if "ItemRadii" not in props:
            obj.addProperty("App::PropertyFloatList", "ItemRadii", "Fillet",
                            "Each item's radius, in mm, in the order of Base")
        if "InPasses" not in props:
            obj.addProperty("App::PropertyBool", "InPasses", "Fillet",
                            "A plain fillet FreeCAD makes a few chains at a time where OpenCascade "
                            "refuses all the edges in one go")
            obj.setEditorMode("InPasses", 2)

    def execute(self, obj):
        base = obj.BaseFeature.Shape if obj.BaseFeature is not None else None
        if base is None or base.isNull():
            raise RuntimeError("Fillet needs a part")
        source = obj.Base[0] if obj.Base else obj.BaseFeature
        subs = feature_subs(obj)
        if obj.Base and not subs and getattr(obj, "UseAllEdges", True):
            # Older features stored a linked whole body without the flag.
            subs = [""]
        pairs = edge_radii(base, source.Shape, subs, list(obj.ItemRadii), obj.Radius.Value)
        self.passes = 1

        def make():
            try:
                return multi_fillet(base, pairs)
            except RuntimeError:
                if len(pairs) < 2:
                    raise
                out, self.passes = in_passes(base, pairs)
                return out
        shape = by_its_own(obj, base, pairs, make)
        # A failed rebuild shows the base (rebuildretry), which also gives this feature the base's placement:
        # take the result's own placement, or the result would be moved by it (Undo of a hole delete).
        if hasattr(shape, "Placement"):
            obj.Placement = shape.Placement
        obj.Shape = shape

    def onDocumentRestored(self, obj):
        self.setup(obj)
        obj.Proxy = self
        restored_rims(obj)

    def dumps(self):
        return None

    def loads(self, state):
        return None


class MultiRadiusView:
    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object

    def getIcon(self):
        try:
            from . import icons
            icon = icons.family(ICON)
            if not icon.isNull():
                return icon
        except Exception as _fw_err:
            _fw_log("multiradius.py:357", _fw_err)
        return ""

    def claimChildren(self):
        return []

    def setEdit(self, vobj, mode=0):
        if mode != 0:
            return None
        import FreeCADGui as Gui
        from . import filletpm
        if Gui.Control.activeDialog():
            return False
        return bool(filletpm.open_page(vobj.Object))

    def unsetEdit(self, vobj, mode=0):
        return True

    def doubleClicked(self, vobj):
        import FreeCADGui as Gui
        from . import filletpm
        if not Gui.Control.activeDialog():
            filletpm.open_page(vobj.Object)
        return True

    def dumps(self):
        return None

    def loads(self, state):
        return None


def setup_new(obj):
    MultiRadiusFeature(obj)
    if App.GuiUp:
        MultiRadiusView(obj.ViewObject)
    return obj


def new(body, name="Fillet"):
    label = None
    try:
        from . import naming
        # counted before the object exists: its own FreeCAD label ("Fillet001" once a removed
        # one held "Fillet") read as Fillet1 and made it Fillet2
        label = naming.next_label(body.Document, "Fillet")
    except Exception as _fw_err:
        _fw_log("multiradius.py:404", _fw_err)
    obj = body.newObject(TYPE, name)
    setup_new(obj)
    if label:
        obj.Label = label
    return obj
