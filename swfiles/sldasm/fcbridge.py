# SPDX-License-Identifier: LGPL-2.1-or-later
"""FreeCAD side of the native assembly reader and writer.

Open: read the file with ``reader.read`` and build it with the same
``asmrt.Opener`` the SOLIDWORKS-backed path uses, so components, grounding,
subassemblies and mates come out the same way. A snapshot of what was built
is kept in the document's Meta so Save As can tell what the user changed.

Save As: compare the document with that snapshot and write the supported
changes (mate values, limit ranges, component moves) into a copy of the
source file. Any other change is refused with the reason; nothing is written
then. Files the assembly references are copied next to a new location
unchanged, so SOLIDWORKS finds them.
"""

import hashlib
import math
import json
import os
import shutil

from .. import review053

MARKER = "FreeWorksNativeAssembly"
PROFILE_SKIP = ("ujoint.sldasm", "crank sub.sldasm")   # measured layouts with their own reader


# Added to every refusal that lists edits (the caller ends the sentence with a full stop).
REFUSED_HINT = (". Nothing was saved. Undo these changes or save as a FreeCAD file instead; KNOWN-LIMITATIONS-0.5.0-RC1.md"
                " (section \"SOLIDWORKS assembly files\") lists which assembly edits can be saved")


class Refused(ValueError):
    pass


_OMITTED = "FreeWorksUnloadedComponent"
_OMITTED_REASON = ("Some assembly components were not loaded. Restore missing files and reopen "
                   "the assembly before saving in SOLIDWORKS format.")


def mark_incomplete(doc):
    if doc.Meta.get(_OMITTED):
        return
    doc.Meta = dict(doc.Meta, **{_OMITTED: "1"})
    for obj in doc.Objects:
        if obj.TypeId == "Assembly::AssemblyObject" and not hasattr(obj, "FwIncompleteAssembly"):
            obj.addProperty("App::PropertyBool", "FwIncompleteAssembly", "FreeWorks",
                            "Missing components at import. Restore files and reopen the source.")
            obj.FwIncompleteAssembly = True
            obj.setEditorMode("FwIncompleteAssembly", 1)


def _guard_loaded(state):
    # The import snapshot distinguishes failed loads from later intentional removals.
    for item in [state, *(state.get("subs") or {}).values()]:
        expected = set(item.get("parts", ())) | set(item.get("subasms", ()))
        if expected.difference(item.get("fc", {}).get("components", {})):
            raise Refused(_OMITTED_REASON)


def _reference_snapshot(res, state):
    """Keep one digest per source and each parent-to-file resolution made at open."""
    from . import reader
    hashes = {reader._key(sub["source"]): sub["sha256"] for sub in state["subs"].values()}
    bindings = set()
    for tree in res["assemblies"].values():
        for row in tree["components"]:
            source = row.get("file")
            if not source or row.get("_load_issue"):
                continue
            key = reader._key(source)
            if key not in hashes:
                try:
                    hashes[key] = _sha(source)
                except OSError:
                    hashes[key] = None
            bindings.add((os.path.abspath(tree["file"]), row.get("stored_file") or source, key))
    return {"hashes": hashes, "bindings": sorted(bindings)}


def _check_references(state, target):
    from . import components, reader
    dest = reader._key(target)
    source_dir = os.path.dirname(os.path.abspath(state["source"]))
    pins = state.get("reference_snapshot", {})
    # Older saved documents only kept hashes of the nested assembly files.
    hashes = dict(pins.get("hashes", {}))
    for sub in state.get("subs", {}).values():
        hashes[reader._key(sub["source"])] = sub["sha256"]
    for parent, stored, original in pins.get("bindings", ()):
        current = components.resolve_file(stored, parent)
        if not current or reader._key(current) != original or original not in hashes:
            raise Refused("The reference to %s changed. Reopen the assembly before saving."
                          % components._basename(stored))
    targets = set()
    for source, digest in hashes.items():
        name = os.path.basename(source)
        output = reader._key(os.path.join(os.path.dirname(dest), _beside(source, source_dir)))
        if dest in (source, output) or output in targets:
            raise Refused("The save would replace a referenced file named %s. Choose another name or folder." % name)
        targets.add(output)
        try:
            current = _sha(source) if os.path.isfile(source) else None
        except OSError:
            current = None
        same = digest and current == digest
        if not same and digest and current and _accept_outside_change(name, source):
            refresh_reference(source, digest, current)
            hashes[source] = current
            same = True
        if not same:
            raise Refused("%s changed or is missing on disk. Reopen the assembly before saving." % name)
    return hashes


COMPONENT_FILES = "FreeWorksAssemblyReferences"


def remember_component_files(doc, path, parts, subfiles):
    """Pin resolved component files independently of the native mate snapshot."""
    from . import reader
    sources = {reader._key(p) for p in parts.values() if p}
    bindings = [(parent, stored, reader._key(local)) for parent, stored, local in sorted(subfiles)]
    sources.update(key for _, _, key in bindings)
    if not sources:
        return
    try:
        hashes = {key: _sha(key) for key in sorted(sources)}
        pin = {"source": os.path.abspath(path), "sha256": _sha(path),
               "reference_snapshot": {"hashes": hashes, "bindings": bindings}}
    except OSError:
        mark_incomplete(doc)
        return
    # A caller may import several files into one FreeCAD assembly. Preserve each
    # earlier snapshot even if the next import uses the same file or component.
    if COMPONENT_FILES in doc.Meta:
        try:
            previous = json.loads(doc.Meta[COMPONENT_FILES])
            earlier = previous.pop("earlier", [])
            if not isinstance(earlier, list) or not previous["reference_snapshot"]["hashes"]:
                raise ValueError
        except (AttributeError, KeyError, TypeError, ValueError):
            mark_incomplete(doc)
            return
        if previous != pin:
            earlier = [item for item in earlier if item != pin]
            earlier.append(previous)
        if earlier:
            pin["earlier"] = earlier
    doc.Meta = dict(doc.Meta, **{COMPONENT_FILES: json.dumps(pin)})


# review053 assemblies: components left out at open, shown once per document (R3).
_DROPPED = {}


def note_dropped(doc, text):
    """A component was left out at open because review053 could not verify it."""
    from .. import warn
    warn(text)
    _DROPPED.setdefault(getattr(doc, "Name", ""), []).append(text)


def report_dropped(doc, missing=0):
    """Once the open finished: say which components were left out and that a native save is blocked."""
    rows = _DROPPED.pop(getattr(doc, "Name", ""), [])
    if not rows and not missing:
        return
    from .. import tell
    count = max(len(rows), missing)
    text = ("%d component%s left out when this assembly was opened, so it can't be saved as a SOLIDWORKS assembly. "
            "It can still be viewed and saved as a FreeCAD file. Fix or restore the files, then open it again."
            % (count, " was" if count == 1 else "s were"))
    if rows:
        text += "\n\n" + "\n".join(rows[:12]) + ("\n..." if len(rows) > 12 else "")
    tell(text, icon="warning")


# review053 assemblies: files FreeCAD itself saved while an assembly that references them is open (A1).
def _refresh_hashes(node, key, before, after):
    """Replace before with after in every referenced-file hash table (reference_snapshot "hashes") under node.
    An assembly's own source hash ("source"/"sha256": the base its native save edits) is never refreshed: a save
    over an assembly or subassembly still needs a reopen, as in 0.5.4. Returns the number replaced."""
    count = 0
    if isinstance(node, dict):
        hashes = node.get("hashes")
        if isinstance(hashes, dict) and hashes.get(key) == before:
            hashes[key] = after
            count += 1
        for name, value in node.items():
            if name != "hashes":
                count += _refresh_hashes(value, key, before, after)
    elif isinstance(node, list):
        for value in node:
            count += _refresh_hashes(value, key, before, after)
    return count


def refresh_reference(path, before, after, documents=None):
    """FreeCAD wrote path: an open assembly that recorded the file as it was just before (hash before) now records
    after. A recorded hash that differs from before (the file was changed outside FreeCAD first) is left alone, so
    that change is still caught at save. Returns the names of the documents updated."""
    from . import reader
    if not before or not after or before == after:
        return []
    import FreeCAD as App
    key = reader._key(path)
    updated = []
    for doc in documents if documents is not None else App.listDocuments().values():
        meta = dict(doc.Meta)
        changed = False
        for name in (COMPONENT_FILES, MARKER):
            if name not in meta:
                continue
            try:
                data = json.loads(meta[name])
            except (TypeError, ValueError):
                continue
            if _refresh_hashes(data, key, before, after):
                meta[name] = json.dumps(data)
                changed = True
        if changed:
            doc.Meta = meta
            updated.append(doc.Name)
    if updated:
        App.Console.PrintLog("FreeCAD files: %s saved; open assemblies %s keep it as their reference\n"
                             % (os.path.basename(path), ", ".join(updated)))
    return updated


class own_write:
    """with own_write(path): ...  around a FreeCAD save of a SOLIDWORKS file that open assemblies may reference."""

    def __init__(self, path):
        self.path = str(path)
        self.before = None

    def __enter__(self):
        if review053.on("assemblies"):
            try:
                self.before = _sha(self.path) if os.path.isfile(self.path) else None
            except OSError:
                self.before = None
        return self

    def __exit__(self, kind, value, tb):
        if kind is None and self.before:
            try:
                refresh_reference(self.path, self.before, _sha(self.path))
            except OSError:
                pass
        return False


def _accept_outside_change(name, source):
    """The GUI asks whether to keep a referenced file that changed outside FreeCAD (R2). Headless: no."""
    import FreeCAD as App
    if not App.GuiUp:
        return False
    try:
        from PySide import QtGui
        box = QtGui.QMessageBox
        answer = box.question(
            None, "Save assembly",
            "%s changed on disk after this assembly was opened.\n\n"
            "Save the assembly anyway, referencing the changed file? The assembly keeps your unsaved changes, and "
            "the component keeps its old shape in this window until the assembly is opened again.\n\n"
            "Choose No to cancel the save; nothing is written." % name,
            box.Yes | box.No, box.No)
        return answer == box.Yes
    except Exception:
        return False


def guard_complete(doc, target=None):
    meta = doc.Meta
    if meta.get(_OMITTED) or meta.get("FreeWorksMissingPartPreview") or any(
            (o.TypeId == "Assembly::AssemblyObject" and hasattr(o, "FwIncompleteAssembly"))
            or (o.TypeId == "Mesh::Feature" and hasattr(o, "FwMissingInstance"))
            for o in doc.Objects):
        raise Refused(_OMITTED_REASON)
    if COMPONENT_FILES in meta and target is not None:
        try:
            pin = json.loads(meta[COMPONENT_FILES])
            earlier = pin.get("earlier", [])
            if not isinstance(earlier, list):
                raise Refused("Cannot verify earlier component imports. Reopen the assembly.")
            for item in [pin, *earlier]:
                if not item["reference_snapshot"]["hashes"]:
                    raise Refused("The component file list is empty. Reopen the assembly.")
                if "sha256" in item and _sha(item["source"]) != item["sha256"]:
                    raise Refused("%s changed on disk. Reopen the assembly before saving."
                                  % os.path.basename(item["source"]))
                _check_references(item, target)
        except Refused:
            raise
        except (AttributeError, KeyError, OSError, TypeError, ValueError) as exc:
            raise Refused("Cannot verify the assembly references. Reopen the assembly.") from exc
    if MARKER in meta:
        try:
            state = json.loads(meta[MARKER])
            _guard_loaded(state)
            if target is not None:
                _check_references(state, target)
        except Refused:
            raise
        except (AttributeError, KeyError, OSError, TypeError, ValueError) as exc:
            raise Refused("Cannot verify the original assembly component list.") from exc


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def handles(path, root=None):
    """Whether this reader should open path (not one of the measured layouts that have their own reader)."""
    if os.path.basename(path).lower() in PROFILE_SKIP and not _parts_missing(path):
        return False
    if root is not None and any(str(c.name).startswith("FreeWorks-") for c, _m in root.walk()):
        return False
    try:
        from . import components, container
        arch = container.read(path)
        components.as_zero(arch)
        return arch.get(components.TREE) is not None and arch.get(components.CONFIG) is not None
    except Exception:
        return False


def _parts_missing(path):
    """A component's file is not there: only this reader can show such a component."""
    from . import components, container
    try:
        comps = components.tree(container.read(path).get(components.TREE), os.path.basename(path))[2]
    except Exception:
        return False
    return any(components.resolve_file(c.file, path) is None for c in comps if not c.suppressed)


def _links(asm):
    return [o for o in asm.Group if o.TypeId in ("App::Link", "Assembly::AssemblyLink")]


def _name(link):
    # FreeCAD gives a label taken twice in one document a 3-digit suffix ("RtPin<1>001" when a subassembly's
    # copy already holds "RtPin<1>"); the file's component is still RtPin-1
    import re
    label = re.sub(r"(<\d+>)\d{3}$", r"\1", link.Label)
    base, _, rest = label.rpartition("<")
    return "%s-%s" % (base, rest.rstrip(">")) if base and rest.rstrip(">").isdigit() else link.Label


def _plain_top_labels(asm):
    """A top-level component shows its own name ("RtPin<1>"), as in SOLIDWORKS's tree: when a subassembly's copy
    of a component took that label first (FreeCAD keeps labels unique in a document), the two swap, so the
    copy carries the suffix (its tree row shows the subassembly's own name anyway, asmcore.source_label)."""
    import re
    top = _links(asm)
    doc = asm.Document
    for link in top:
        plain = re.sub(r"(<\d+>)\d{3}$", r"\1", link.Label)
        if plain == link.Label:
            continue
        holder = next((o for o in doc.getObjectsByLabel(plain)), None)
        if holder is None or holder in top or holder.TypeId not in ("App::Link", "Assembly::AssemblyLink"):
            continue
        if not any(p.TypeId == "Assembly::AssemblyLink" for p in holder.InList):
            continue            # only a subassembly's copy gives its label up
        was = link.Label
        holder.Label = plain + "~"
        link.Label = plain
        holder.Label = plain    # FreeCAD suffixes it now
        if link.Label != plain:
            link.Label = was


def _joints(asm):
    from swstyle import asmcore
    return [o for o in asmcore.joint_group(asm).Group]


def _joint_state(j):
    from swstyle import asmcore
    state = {"name": j.Name}
    lim = getattr(j, asmcore.LIMIT_PROP, None) if hasattr(asmcore, "LIMIT_PROP") else None
    if lim:
        state["limit"] = [float(lim[1]), float(lim[2])]
    if getattr(j, getattr(asmcore, "MATE_PROP", "FwMateType"), "") == "Gear":
        # FreeCAD's gear takes the two radii; the file holds the two diameters
        state["gear"] = [float(getattr(j.Distance, "Value", j.Distance)), float(getattr(j.Distance2, "Value", j.Distance2))]
        state["reverse"] = bool(getattr(j, getattr(asmcore, "REVERSE_PROP", "FwReverse"), False))
    elif hasattr(j, "Distance"):
        try:
            state["distance"] = asmcore.distance_value(j)
        except Exception:
            v = j.Distance
            state["distance"] = float(getattr(v, "Value", v))
    if hasattr(j, "Angle"):
        v = j.Angle
        state["angle"] = float(getattr(v, "Value", v))
    for prop in ("Activated",):
        if hasattr(j, prop):
            state[prop.lower()] = bool(getattr(j, prop))
    # suppressed from the mate's menu (FreeCAD's own Suppressed also marks mates in error)
    state["suppressed"] = bool(getattr(j, "FwUserSuppressed", False))
    state["kind"] = getattr(j, getattr(asmcore, "MATE_PROP", "FwMateType"), "")
    try:
        state["refs"] = [[r[0].Name, r[1][0]] for r in (j.Reference1, j.Reference2)]
        state["offset"] = any(getattr(j, "Offset%d" % k).Base.Length > 1e-9 for k in (1, 2))
    except Exception:
        state["refs"], state["offset"] = None, None
    try:
        d = asmcore._align_dot(j)
        state["aligned"] = None if d is None or abs(d) < 1e-6 else d > 0
    except Exception:
        state["aligned"] = None
    if state["aligned"] is None and getattr(j, getattr(asmcore, "MATE_PROP", "FwMateType"), "") == "Tangent":
        state["aligned"] = _tangent_side(j)
    state["more"] = _joint_more(j, asmcore)
    return state


LIMIT_NATIVE = ("EnableLengthMin", "EnableLengthMax", "LengthMin", "LengthMax",
                "EnableAngleMin", "EnableAngleMax", "AngleMin", "AngleMax")


def _num(v):
    v = getattr(v, "Value", v)
    try:
        return round(float(v), 9)
    except (TypeError, ValueError):
        return None


def _placement_key(p):
    try:
        b, q = p.Base, p.Rotation.Q
        return [round(float(x), 9) for x in (b.x, b.y, b.z)] + [round(float(x), 9) for x in q]
    except Exception:
        return None


def _joint_more(j, asmcore):
    """What FreeCAD lets a mate change that the writer does not write (silent-drop audit, 12-10): compared at
    save, so a change to one of these refuses instead of being left out of the file without a word. Lists,
    not tuples: the open snapshot comes back through JSON."""
    more = {}
    err = bool(getattr(j, getattr(asmcore, "ERROR_PROP", "FwMateError"), False))
    for name in ("is_misaligned", "is_redundant"):
        try:
            err = err or bool(getattr(asmcore, name)(j))
        except Exception:
            pass
    # FreeCAD's own Suppressed, unless the solver set it (a mate in error, misaligned or held twice)
    more["fcsup"] = None if err else bool(getattr(j, "Suppressed", False))
    if hasattr(j, "JointType"):
        more["jtype"] = str(j.JointType)
    host = getattr(j, getattr(asmcore, "LIMIT_PROP", "FwLimit"), None) or \
        getattr(j, getattr(asmcore, "LIMITED_PROP", "FwLimitedBy"), None)
    if not host and any(hasattr(j, p) for p in LIMIT_NATIVE):
        # a range mate's host gets these from the range mates (written through those): left out
        more["limits"] = [_num(getattr(j, p, None)) for p in LIMIT_NATIVE]
    for k in (1, 2):
        if hasattr(j, "Offset%d" % k):
            more["off%d" % k] = _placement_key(getattr(j, "Offset%d" % k))
        if hasattr(j, "Detach%d" % k):
            more["detach%d" % k] = bool(getattr(j, "Detach%d" % k))
    if hasattr(j, "Distance2"):
        more["distance2"] = _num(j.Distance2)
    lock = getattr(asmcore, "LOCK_PROP", "FwLockRotation")
    if hasattr(j, lock):
        more["lock"] = bool(getattr(j, lock))
    return more


def _tangent_side(j):
    """A plane-to-cylinder Tangent's alignment as FreeCAD holds it: which side of the plane face (its outward
    normal) the cylinder's axis is on. The two directions are square to each other, so the alignment can't be
    read from them; a Flip Mate Alignment puts the cylinder on the plane's other side. None for other pairs."""
    from swstyle import asmcore
    try:
        shapes = [asmcore.element(r[0], r[1][0]) for r in (j.Reference1, j.Reference2)]
        kinds = [s.Surface.TypeId for s in shapes]
        if sorted(kinds) != ["Part::GeomCylinder", "Part::GeomPlane"]:
            return None
        k = kinds.index("Part::GeomPlane")
        face, cyl = shapes[k], shapes[1 - k]
        u0, u1, v0, v1 = face.ParameterRange
        side = (cyl.Surface.Center - face.Surface.Position).dot(face.normalAt((u0 + u1) / 2.0, (v0 + v1) / 2.0))
        return None if abs(side) < 1e-6 else side > 0
    except Exception:
        return None


def _link_more(link):
    """A component's scale and element count: FreeCAD can change them, the writer doesn't write them."""
    more = {}
    sv = getattr(link, "ScaleVector", None)
    if sv is not None:
        try:
            more["scale"] = [round(float(x), 9) for x in (sv.x, sv.y, sv.z)]
        except Exception:
            pass
    elif hasattr(link, "Scale"):
        more["scale"] = _num(link.Scale)
    if hasattr(link, "ElementCount"):
        more["count"] = _num(link.ElementCount)
    return more


def _linked(link, target):
    """What a component shows: "document#object", without the document for one beside it (a FreeCAD file saved under
    another name opens as another document)."""
    return "%s#%s" % ("" if target.Document is link.Document else target.Document.Name, target.Name)


def _same_linked(b, n):
    """b as stored at open, by an earlier version with the document's name then."""
    return b == n or (n.startswith("#") and b.split("#")[-1] == n[1:])


def _patterns(asm):
    """{name: what it makes} of the component patterns and mirrors, for telling at Save As that one was changed."""
    from swstyle import asmcpattern
    out = {}
    for f in asmcpattern.patterns(asm):
        v = asmcpattern.data(f)
        out[f.Label] = {"kind": getattr(f, asmcpattern.KIND_PROP, ""), "seeds": sorted(_name(s) for s in asmcpattern.seeds(f)),
                        "copies": sorted(_name(i) for i in asmcpattern.instances(f)),
                        "values": [v.get("count"), round(float(v.get("angle") or 0.0), 6), v.get("equal"), sorted(v.get("skip") or ()),
                                   v.get("mirror_type"), sorted((v.get("flips") or {}).values()),
                                   v.get("n1"), v.get("s1"), v.get("n2"), v.get("s2")]}
    return out


def snapshot(asm):
    comps = {}
    for link in _links(asm):
        m = link.Placement.toMatrix()
        target = getattr(link, "LinkedObject", None)
        comps[_name(link)] = {"obj": link.Name, "t": [m.A14, m.A24, m.A34],
                              "r": [m.A11, m.A12, m.A13, m.A21, m.A22, m.A23, m.A31, m.A32, m.A33],
                              "linked": _linked(link, target) if target is not None else None,
                              "suppressed": bool(getattr(link, "FwComponentSuppressed", False) or
                                                 getattr(link, "Suppressed", False)),
                              "hidden": not bool(getattr(link, "Visibility", True)),
                              "more": _link_more(link)}
    mates = {j.Label: _joint_state(j) for j in _joints(asm)}
    feats = {}
    feats_error = None
    try:
        from swstyle import asmfeature
        for f in asmfeature.features(asm):
            d = getattr(f, "Depth", None)
            feats[f.Label] = {"depth": float(getattr(d, "Value", d)) if d is not None else None,
                              "end": str(getattr(f, "EndCondition", ""))}
    except Exception as exc:          # recorded, never taken as "no features": the save refuses on it
        feats, feats_error = None, "%s: %s" % (type(exc).__name__, exc)
    out = {"components": comps, "mates": mates, "features": feats, "patterns": _patterns(asm)}
    if feats_error:
        out["features_error"] = feats_error
    return out


def _facing_plane(shape, e):
    """The one planar face whose outward normal points the stored way (the stored point can be out of date)."""
    import FreeCAD as App
    d = App.Vector(*e["dir"])
    if d.Length < 1e-12:
        return None
    d.normalize()
    hits = []
    for i, f in enumerate(shape.Faces):
        if f.Surface.TypeId != "Part::GeomPlane":
            continue
        u0, u1, v0, v1 = f.ParameterRange
        n = f.normalAt((u0 + u1) / 2.0, (v0 + v1) / 2.0)
        if n.Length and abs(n.normalize().dot(d) - 1.0) < 1e-6:
            hits.append(i)
    return "Face%d" % (hits[0] + 1) if len(hits) == 1 else None


def _plane_confirmed(row, e, tol=1e-3):
    """True when a Coincident's other side is a stored point lying on this stored plane: the plane's stored
    place is then the one the file holds the parts at, not out of date (motion_path Coincident25)."""
    if row.get("type") != "COINCIDENT" or not any(e.get("dir") or ()):
        return False
    n = e["dir"]
    k = sum(x * x for x in n) ** 0.5
    for o in (row.get("entities") or [])[:2]:
        if o is e or o.get("ref") != "Point" or o.get("point") is None:
            continue
        gap = sum((o["point"][i] - e["point"][i]) * n[i] for i in range(3)) / k
        if abs(gap) < tol:
            return True
    return False


def _mm(x):
    return ("%.4f" % x).rstrip("0").rstrip(".")


def _offset_plane(shape, e):
    """(face, offset) for a datum plane the part opened without (motion_path clip2 "Plane2", a plane through
    the clip's middle): the nearest planar face parallel to it, its mate frame moved along the face's axis
    onto the stored plane. Else None."""
    import FreeCAD as App
    from .. import mates as matesmod
    V = App.Vector
    n, p = V(*e["dir"]), V(*e["point"])
    if n.Length < 1e-12:
        return None
    best = None
    for i, f in enumerate(shape.Faces):
        s = f.Surface
        if s.TypeId != "Part::GeomPlane" or not matesmod._parallel(V(s.Axis), n):
            continue
        axis = V(s.Axis).normalize()
        d = (p - V(s.Position)).dot(axis)
        if best is None or abs(d) < abs(best[1]):
            best = (i, d)
    if best is None:
        return None
    return "Face%d" % (best[0] + 1), V(0, 0, best[1])


def _vertex_near(comp, prefix, shape, e, reach=50.0):
    """(vertex sub, offset) standing for a stored point that is no vertex, edge or centre of the part FreeCAD
    opened (motion_path Coincident25: a sketch point on paddle-1): the nearest vertex, its mate frame moved
    onto the point in the part's axes. None when the part has no vertex within reach (mm)."""
    try:
        import FreeCAD as App
        p = App.Vector(*e["point"])
        best = min(((v.Point - p).Length, k) for k, v in enumerate(shape.Vertexes, 1))
        if best[0] > reach:
            return None
        name = "Vertex%d" % best[1]
        pl = comp.getSubObject(prefix + name, 3)
        if pl is None:
            return None
        return name, pl.Rotation.inverted().multVec(p - shape.Vertexes[best[1] - 1].Point)
    except Exception:
        return None


def _circle_vertex(comp, prefix, shape, sub):
    """(vertex sub, offset) standing for the centre of the circle edge sub, else None.

    A point on a plane (motion_path Coincident22/23: a pin's centre on clip2's plane) found as a circle
    edge's centre: FreeCAD takes a circle edge on a plane as one plane on the other and turns the pin a
    quarter turn. The circle's own vertex with its frame moved to the centre is a point, as in the file."""
    try:
        edge = shape.getElement(sub)
        c = edge.Curve
        if c.TypeId not in ("Part::GeomCircle", "Part::GeomArcOfCircle") or not edge.Vertexes:
            return None
        v = edge.Vertexes[0].Point
        k = next(i for i, w in enumerate(shape.Vertexes, 1) if (w.Point - v).Length < 1e-9)
        name = "Vertex%d" % k
        pl = comp.getSubObject(prefix + name, 3)
        if pl is None:
            return None
        return name, pl.Rotation.inverted().multVec(c.Center - v)
    except Exception:
        return None


def _routed(comp, prefix, shape, sub):
    """sub ("Face2") names an element of the component's whole shape. A part opened as several bodies in one
    App::Part has no "Face2" of its own, so the name goes through the body that holds it ("Body001.Face1")."""
    import Part
    try:
        holder = (comp.getSubObject(prefix, 1) if prefix else comp).getLinkedObject(True)
    except Exception:
        return sub
    if getattr(holder, "TypeId", "") != "App::Part":
        return sub
    try:
        want = shape.getElement(sub)
    except Exception:
        return sub
    kind = "".join(c for c in sub if c.isalpha())
    key = lambda el: (round(el.Mass if kind != "Vertex" else 0.0, 6),) + tuple(
        round(x, 6) for x in (el.CenterOfMass if kind != "Vertex" else el.Point))
    goal = key(want)
    for kid in holder.Group:
        if getattr(kid, "TypeId", "") not in ("PartDesign::Body", "Part::Feature"):
            continue
        try:
            part = Part.getShape(comp, prefix + kid.Name + ".", needSubElement=False, transform=True)
        except Exception:
            continue
        for i, el in enumerate(getattr(part, kind + "es" if kind == "Vertex" else kind + "s"), 1):
            if el.ShapeType == want.ShapeType and key(el) == goal:
                return "%s.%s%d" % (kid.Name, kind, i)
    return sub


_DATUM_ROLES = {"Front Plane": "XY_Plane", "Top Plane": "XZ_Plane", "Right Plane": "YZ_Plane",
                "Front": "XY_Plane", "Top": "XZ_Plane", "Right": "YZ_Plane",          # older templates
                "Plane1": "XY_Plane", "Plane2": "XZ_Plane", "Plane3": "YZ_Plane",    # templates named by number
                "Origin": "Origin"}                                                 # the part's origin point


def _datum_sub(comp, prefix, datum):
    """The subname of a component's own origin plane for SOLIDWORKS's Front/Top/Right Plane, else None."""
    role = _DATUM_ROLES.get(datum or "")
    if role is None:
        return None
    try:
        obj = comp.getSubObject(prefix, 1) if prefix else comp
        body = obj.getLinkedObject(True)
        origin = getattr(body, "Origin", None)
        if origin is None:
            return None
        feat = next((f for f in origin.OriginFeatures if getattr(f, "Role", "") == role), None)
        return None if feat is None else "%s.%s." % (origin.Name, feat.Name)
    except Exception:
        return None


def _datum_fits(comp, sub, e):
    """False when the entity has stored plane geometry and the origin plane named sub is not on it."""
    if e.get("ref") != "Plane" or not any(e.get("dir") or ()):
        return True
    try:
        import FreeCAD as App
        from .. import mates as matesmod
        V = App.Vector
        pl = comp.getSubObject(sub, 3)              # the datum plane's placement in the assembly
        if pl is None:
            return True
        axis = pl.Rotation.multVec(V(0, 0, 1))
        n, p = V(*e["dir"]), V(*e["point"])
        return matesmod._parallel(axis, n) and abs((p - pl.Base).dot(axis)) < matesmod.TOL
    except Exception:
        return True


def _tangent_sides(joints, notes):
    """Turn the plane side of each plane-to-cylinder Tangent so the cylinder lies in front of the plane.

    FreeCAD solves such a Tangent as "the cylinder's axis lies in the plane moved out by the radius along the
    plane's own direction". A face's direction is its surface normal, which can point away from the cylinder
    (U-Joint pin-2's end face). The mate then holds in the file pose only by its value, and the first solve
    after an edit pulls the pin through to the far side or gives up, leaving parts (even a fixed one) where
    it stopped. Turning the plane's frame half a turn keeps the same plane and puts the cylinder in front.
    """
    import FreeCAD as App
    import UtilsAssembly
    from swstyle import asmcore
    V = App.Vector
    turned = 0
    for j in joints.values():
        if getattr(j, asmcore.MATE_PROP, "") != "Tangent" or getattr(j, "JointType", "") != "Distance":
            continue
        try:
            refs = [j.Reference1, j.Reference2]
            surf = [r[0].getSubObject(r[1][0]).Surface.TypeId for r in refs]
            if sorted(surf) != ["Part::GeomCylinder", "Part::GeomPlane"]:
                continue
            k = surf.index("Part::GeomPlane")
            plane = UtilsAssembly.getJcsGlobalPlc(getattr(j, "Placement%d" % (k + 1)), refs[k])
            cyl = UtilsAssembly.getJcsGlobalPlc(getattr(j, "Placement%d" % (2 - k)), refs[1 - k])
            z = plane.Rotation.multVec(V(0, 0, 1))
            if (cyl.Base - plane.Base).dot(z) >= 0:
                continue
            prop = "Offset%d" % (k + 1)
            setattr(j, prop, getattr(j, prop).multiply(App.Placement(V(), App.Rotation(V(1, 0, 0), 180))))
            j.Proxy.updateJCSPlacements(j)
            turned += 1
            notes.append("%s: its plane faced away from the round face; turned so FreeCAD keeps the parts on "
                         "the side the file has them" % j.Label)
        except Exception as exc:
            App.Console.PrintLog("FreeCAD files: tangent side of %s not checked (%s)\n" % (j.Label, exc))
    return turned


def _distance_sides(joints, side_prop, notes, tol=1e-4):
    """Turn round each Distance whose sign disagrees with where the file places the parts, from geometry alone.

    FreeCAD holds a Distance between parallel faces at (JCS2 - JCS1) . z1 = Distance (every Distance of the
    corpus reads that way once open). When the file pose measures the same size with the other sign, the
    mate is turned round before any solve: the solve-based check below cannot see it when FreeCAD's solve
    leaves the parts where they are (the PC's U-Joint: Distance1 kept on the wrong side, then 3 mm after a
    1 mm edit). Returns how many were turned.
    """
    import FreeCAD as App
    from swstyle import asmcore
    turned = 0
    for j in joints.values():
        if getattr(j, "JointType", "") != "Distance" or getattr(j, asmcore.MATE_PROP, "") != "Distance":
            continue
        try:
            import UtilsAssembly
            raw = float(getattr(j.Distance, "Value", j.Distance))
            if abs(raw) < 1e-9:
                continue
            refs = [j.Reference1, j.Reference2]
            if any(getattr(getattr(r[0].getSubObject(r[1][0]), "Surface", None), "TypeId", "") != "Part::GeomPlane"
                   for r in refs):
                continue
            p1 = UtilsAssembly.getJcsGlobalPlc(j.Placement1, refs[0])
            p2 = UtilsAssembly.getJcsGlobalPlc(j.Placement2, refs[1])
            z1 = p1.Rotation.multVec(App.Vector(0, 0, 1))
            if abs(abs(z1.dot(p2.Rotation.multVec(App.Vector(0, 0, 1)))) - 1) > 1e-6:
                continue
            d = (p2.Base - p1.Base).dot(z1)
            if abs(abs(d) - abs(raw)) > tol or d * raw > 0:
                continue
            j.Distance = -raw
            side = getattr(j, side_prop, None)
            if side is not None:
                setattr(j, side_prop, -side)
            turned += 1
            notes.append("%s: FreeCAD held it on the other side; turned round so the parts stay where the "
                         "file has them" % j.Label)
        except Exception as exc:
            App.Console.PrintLog("FreeCAD files: distance side of %s not checked (%s)\n" % (j.Label, exc))
    return turned


def _hold_file_pose(asm, tree, links, joints, notes):
    """Solve from where the file places the components; a Distance held on the other side is turned round.

    The side a Distance holds on is measured when the mate is made; with a part whose face frames point
    the other way it can come out opposite, and the first solve then carries a component through to the
    far side (U-Joint Distance1: the crank 2 mm off on open, 3 mm after a 1 mm edit). Each such Distance is
    turned round only when that lets the whole assembly solve without moving anything from the file pose.
    """
    from swstyle import asmcore
    from .. import asmrt
    placed = {}
    for c in tree["components"]:
        link = links.get(c["name"])
        if link is not None and c.get("matrix"):
            placed[link] = asmrt._placement(c["matrix"])
    if not placed:
        return

    def moved():
        # A solve that fails leaves every component where it was, which would read as "held" (the PC's
        # U-Joint open: Distance1 kept on the wrong side, then 3 mm after a 1 mm edit); a failed solve
        # counts as not holding.
        reset()
        try:
            rc = asm.solve()     # FreeCAD's own solve: asmcore.solve skips a solve whose inputs it saw solved
        except Exception as exc:
            rc = exc
        if isinstance(rc, Exception) or (isinstance(rc, int) and not isinstance(rc, bool) and rc != 0):
            App.Console.PrintLog("FreeCAD files: hold file pose: solve failed (%s)\n" % (rc,))
            return float("inf")
        return max(max((l.Placement.Base - p.Base).Length for l, p in placed.items()),
                   max(l.Placement.Rotation.multVec(App.Vector(1, 1, 1)).sub(p.Rotation.multVec(App.Vector(1, 1, 1))).Length
                       for l, p in placed.items()))

    def reset():
        for l, p in placed.items():
            if not l.Placement.isSame(p, 1e-12):
                l.Placement = p

    import FreeCAD as App
    tol = 1e-4
    side_prop = getattr(asmcore, "DIST_SIDE_PROP", "FwDistanceSide")
    _distance_sides(joints, side_prop, notes)
    if moved() <= tol:
        reset()
        return
    for j in joints.values():
        if getattr(j, "JointType", "") != "Distance" or getattr(j, asmcore.MATE_PROP, "") != "Distance":
            continue
        raw = float(getattr(j.Distance, "Value", j.Distance))
        if abs(raw) < 1e-9:
            continue
        side = getattr(j, side_prop, None)
        j.Distance = -raw
        if side is not None:
            setattr(j, side_prop, -side)
        if moved() <= tol:
            notes.append("%s: FreeCAD held it on the other side; turned round so the parts stay where the "
                         "file has them" % j.Label)
            reset()
            return
        j.Distance = raw
        if side is not None:
            setattr(j, side_prop, side)
    reset()
    notes.append("FreeCAD's solve moves components away from where the file places them, or does not finish; "
                 "they are left where the file has them")


# SOLIDWORKS's assembly Front / Top / Right Plane and FreeCAD's assembly origin planes: (role, normal axis index)
_ASM_PLANES = (("Front Plane", "XY_Plane", 2), ("Top Plane", "XZ_Plane", 1), ("Right Plane", "YZ_Plane", 0))


def _assembly_side(row, tol=1e-4):
    """The assembly datum plane a one-sided mate is on, as an extra entity, else None.

    A mate to the assembly's own Front/Top/Right Plane stores only the component's side (valve_cam Coincident1,
    hydraulic assembly "Position Base 1", blade shaft Distance3). The component sits where the file places it,
    so its face lies on (Coincident) or at the mate's value from (Distance) exactly one of the three planes, or
    its point lies on exactly one of them (weldingrobot Coincident29, a sketch point on the Right Plane);
    any other case, or more than one plane that fits, is left as it was. A Parallel is left as well: with a
    stale face cache it can pick the wrong face and pull the part round (motion_path_tutorial Parallel2/3).
    """
    ents = row.get("entities") or []
    if len(ents) != 1 or ents[0].get("point") is None:
        return None
    kind = row.get("type")
    if kind not in ("COINCIDENT", "DISTANCE"):     # a Parallel's offset can't confirm which plane it is
        return None
    point = ents[0].get("ref") == "Point"
    if not point and (ents[0].get("ref") != "Plane" or not ents[0].get("dir")):
        return None
    if point and kind != "COINCIDENT":
        return None
    d, p = ents[0].get("dir"), ents[0]["point"]
    fits = []
    for datum, role, k in _ASM_PLANES:
        if not point and abs(abs(d[k]) - 1.0) > 1e-9:
            continue
        off = abs(p[k])
        if kind == "COINCIDENT" and off > tol:
            continue
        if kind == "DISTANCE" and (row.get("value") is None or abs(off - row["value"] * 1000.0) > tol):
            continue
        q = list(p)
        q[k] = 0.0
        n = [0.0, 0.0, 0.0]
        n[k] = 1.0
        fits.append({"component": None, "datum": datum, "assembly_plane": role, "ref": "Plane",
                     "point": q, "dir": n, "radius": 0.0, "text": datum})
    return fits[0] if len(fits) == 1 else None


def _assembly_plane(asm, role):
    """(asm, "Origin.XY_Plane.") for the assembly's own origin plane with this role, else None."""
    origin = getattr(asm, "Origin", None)
    if origin is None:
        return None
    feat = next((f for f in origin.OriginFeatures if getattr(f, "Role", "") == role), None)
    return None if feat is None else (asm, "%s.%s." % (origin.Name, feat.Name))


def _along_plane(asm, e):
    """The mate-frame offset that puts the origin plane of e on the plane it stands for (plane_offset, mm along +X,
    +Y or +Z); FreeCAD's own XZ plane faces -Y."""
    import FreeCAD as App
    feat = next(f for f in asm.Origin.OriginFeatures if getattr(f, "Role", "") == e["assembly_plane"])
    z = feat.Placement.Rotation.multVec(App.Vector(0, 0, 1))
    return App.Vector(0, 0, e["plane_offset"] * (1.0 if z.x + z.y + z.z > 0 else -1.0))


def _opener(res, read_tree_api):
    from .. import asmrt, mates as matesmod

    class NativeOpener(asmrt.Opener):  # noqa: D101
        """asmrt.Opener; a plane whose stored point is out of date falls back to the face facing the stored way."""

        def _refs(self, links, row, kind=None):
            self._ref_offsets = {}
            ents = row.get("entities") or []
            if (row.get("type") == "DISTANCE" and len(ents) >= 2
                    and all(e.get("datum") == "Origin" and e.get("ref") is None for e in ents)):
                # food_processor Distance4 (the gear centres 71.5 mm apart): FreeCAD's solver stops on a
                # distance between two points with an index error, and every solve after it fails
                return None, ("a distance between two part origins, which FreeCAD's solver cannot take; left "
                              "unmade, the parts stay where the file has them")
            out = []
            for e in row["entities"]:
                if e.get("assembly_plane"):
                    got = _assembly_plane(self._asm, e["assembly_plane"])
                    if got is None:
                        return None, "the assembly has no %s to mate to" % e["datum"]
                    if e.get("stand_in"):
                        self.notes.append("%s: its other side is the assembly's %s; its %s (facing the same way) "
                                          "stands in for it" % (row["name"], e["datum"], e["stand_in"]))
                    if e.get("plane_offset"):       # a plane the user made in the assembly, by its place
                        self._ref_offsets[len(out) + 1] = _along_plane(self._asm, e)
                    out.append(got)
                    continue
                named = _DATUM_ROLES.get(e.get("datum") or "")       # a part's own Front Plane or Origin needs no cache
                if e.get("ref") is None and named is None:
                    return None, "%s has no stored geometry for one side" % (e.get("component") or "the assembly")
                if str(e.get("component") or "").split("/")[0] in self._pictures(self._asm):
                    return None, WAITS
                got = self.resolve(links, e["component"]) if e.get("component") else None
                if got is None:
                    return None, "component %s is not in the assembly" % e.get("component")
                comp, prefix, shape = got
                e = self._moved_with(comp, e)
                sub = "Face1" if kind == "Lock" else _datum_sub(comp, prefix, e.get("datum"))
                if sub is not None and not _datum_fits(comp, prefix + sub, e):
                    sub = None      # a user plane named like a template one (motion_path clip2 "Plane2")
                if sub is None and e.get("ref") is None:
                    return None, "its %s on %s was not found" % (e.get("datum"), e["component"])
                if sub is None and kind != "Lock":
                    sub = matesmod.find(shape, e)
                if sub is None and e["ref"] == "Plane" and (e.get("datum") or e.get("solved") or
                                                                 _plane_confirmed(row, e)):
                    got = _offset_plane(shape, e)
                    if got is not None:
                        sub, self._ref_offsets[len(out) + 1] = got
                        self.notes.append("%s: %s on %s is not in the part FreeCAD opened; used the parallel "
                                          "face %s mm from it" % (row["name"], e.get("datum") or "its plane", e["component"],
                                                                  _mm(got[1].z)))
                if sub is None and e["ref"] == "Plane":
                    sub = _facing_plane(shape, e)
                    if sub is not None:
                        self.notes.append("%s: the stored position of its plane on %s was out of date; used the "
                                          "face that faces the same way" % (row["name"], e["component"]))
                if sub is None and e["ref"] == "Point" and row.get("type") == "COINCIDENT":
                    got = _vertex_near(comp, prefix, shape, e)
                    if got is not None:
                        sub, self._ref_offsets[len(out) + 1] = got
                        self.notes.append("%s: its point on %s is not an edge or corner FreeCAD has; used the "
                                          "nearest corner with the mate frame moved onto the point" % (
                                              row["name"], e["component"]))
                if sub is None:
                    return None, "its %s on %s was not found" % (e["ref"].lower(), e["component"])
                if (e["ref"] == "Point" and row.get("type") == "COINCIDENT" and sub.startswith("Edge")
                        and any(o is not e and o.get("ref") == "Plane" for o in row["entities"][:2])):
                    got = _circle_vertex(comp, prefix, shape, sub)
                    if got is not None:
                        sub, off = got
                        self._ref_offsets[len(out) + 1] = off
                if sub[:1] in "EFV" and sub[-1:].isdigit():
                    sub = _routed(comp, prefix, shape, sub)
                out.append((comp, prefix + sub))
            return out, None

        def _moved_with(self, comp, e):
            """The stored side is where the file has the part; when FreeCAD's solve has already turned the part
            on an earlier mate (a Hinge leaves it free to turn), the side moved with it."""
            was = getattr(self, "_file_pose", {}).get(comp.Name)
            if was is None or e.get("point") is None:
                return e
            import FreeCAD as App
            move = comp.Placement.multiply(was.inverse())
            if move.isIdentity(1e-9):
                return e
            e = dict(e)
            e["point"] = list(move.multVec(App.Vector(*e["point"])))
            if e.get("dir") is not None:
                e["dir"] = list(move.Rotation.multVec(App.Vector(*e["dir"])))
            return e

        def _pictures(self, asm):
            """{component: why} of the components of this assembly that are shown from its stored picture."""
            if not hasattr(self, "pictured"):
                self.pictured = {}
            return self.pictured.setdefault(self._asm_key(asm), {})

        def _picture(self, asm, c, why):
            """The component as the assembly last drew it, or None when it stores nothing for it."""
            from .. import asmpicture
            tree = next((t for t in self.trees.values() if any(x is c for x in t.get("components") or [])), None)
            if tree is None or c.get("suppressed") or not asmpicture.on():
                return None
            import FreeCAD as App
            from . import components, container, storedmesh
            try:
                if not hasattr(self, "_stored"):
                    self._stored = {}
                key = asmrt._key(tree["file"])
                if key not in self._stored:
                    arch = container.read(tree["file"])
                    comps = components.tree(arch.get(components.TREE), os.path.basename(tree["file"]))[2]
                    self._stored[key] = storedmesh.read(arch), {x.name: x for x in comps}, {}
                pictures, comps, made = self._stored[key]
                pieces = []

                def add(comp, name, place):
                    if comp.suppressed or (comp.hidden and len(name) > 1):
                        return
                    if comp.doc_type == "ASSEMBLY":
                        for kid in comp.children:
                            add(kid, name + (kid.name,), place.multiply(asmrt._placement(
                                components.to_matrix_mm(kid.transform)).toMatrix()))
                        return
                    faces = pictures[name].faces() if name in pictures else None
                    if faces is None:
                        raise ValueError("no picture of %s" % "/".join(name))
                    pieces.append((faces, pictures[name].colour, place))

                add(comps[c["name"]], (c["name"],), App.Matrix())
                if not pieces:
                    return None
                doc = asm.Document
                parts, _bodies = self.parts_of[doc.Name]
                # a subassembly used twice can stand open in two ways, or with other parts hidden: each gets its own picture
                file = (asmrt._key(c.get("stored_file") or c["name"]), c.get("config"),
                        tuple(round(v, 4) for _faces, _colour, place in pieces for v in place.A))
                holder = made.get(file)
                if holder is None:
                    label = str(c.get("stored_file") or c["name"]).replace("/", "\\").rpartition("\\")[2]
                    holder = asmpicture.make(doc, os.path.splitext(label)[0], pieces)
                    parts.addObject(holder)
                    holder.Visibility = False
                    made[file] = holder
            except Exception as exc:
                App.Console.PrintLog("FreeCAD files: %s: its stored picture was not used (%s)\n" % (c.get("name"), exc))
                return None
            link = asm.newObject("App::Link", "Component")
            link.LinkedObject = holder
            link.Label = asmrt._label(c["name"])
            link.Placement = asmrt._placement(c["matrix"])
            if c.get("hidden"):
                link.Visibility = False
            self._pictures(asm)[c["name"]] = why
            self.counts["components"] += 1
            return link

        def component(self, asm, c):
            guard = review053.on("assemblies")
            try:
                if guard and c.get("_load_issue"):
                    raise ValueError(c["_load_issue"])
                if guard and c.get("reference_conflict"):
                    raise ValueError("subassembly file ID differs from the stored reference; component omitted")
                if not os.path.isfile(c.get("file") or ""):
                    raise ValueError(NO_FILE)
                return self._load_component(asm, c)
            except Exception as exc:
                link = self._picture(asm, c, str(exc))
                if guard or link is not None:
                    mark_incomplete(self.top_doc)
                    mark_incomplete(asm.Document)
                if link is not None:
                    return link
                if guard:
                    note_dropped(self.top_doc, "%s: left out (%s)" % (c.get("name") or "component", exc))
                raise

        def _load_component(self, asm, c):
            try:
                return self._component(asm, c)
            except Exception as exc:
                if "no solid or surface geometry" not in str(exc):
                    raise
                link = self._path_holder(asm, c)    # motion_path chainpath: a part that is only a sketch
                if link is None:
                    raise
                return link

        def _path_holder(self, asm, c):
            """A part with no solid that a Path Mate runs along: the file keeps the path's curve with the
            first Path Mate (a Parasolid B-curve, in the assembly's coordinates), so the part comes in as
            that curve and the Path Mates can be made on it. None when the assembly stores no path."""
            tree = next((t for t in self.trees.values() if any(x is c for x in t.get("components") or [])), None)
            rows = [r for r in (tree or {}).get("mates") or [] if r.get("type") == "PATH" and r.get("path_blob")]
            if not rows or not tree.get("file"):
                return None
            import FreeCAD as App
            import Part
            from . import components, container, mateslist
            from ..sw2fc import xt, xtgeom
            try:
                arch = container.read(tree["file"])
                components.as_zero(arch)
                ml = arch.get("Contents/Config-0-MatesList")
                t = xt.parse(mateslist.path_transmit(ml, rows[0]["path_blob"]))
                edges = []
                for node in t.of_type(134):
                    nb, _nc = xtgeom.nurbs_curve(t, node)
                    if nb.dim != 3:
                        continue
                    poles, weights = nb.points_weights()
                    g = Part.BSplineCurve()
                    g.buildFromPolesMultsKnots([App.Vector(p[0] * 1000.0, p[1] * 1000.0, p[2] * 1000.0) for p in poles],
                                               nb.mults, nb.distinct, False, nb.p, weights if nb.rational else None)
                    edges.append(g.toShape())
            except Exception as exc:
                self.notes.append("%s: the path stored with %s could not be read (%s)" % (c["name"], rows[0]["name"], exc))
                return None
            if not edges:
                return None
            place = asmrt._placement(c["matrix"])
            shape = Part.Compound(edges)
            shape.transformShape(place.inverse().toMatrix())      # the link puts it back where the file has it
            doc = asm.Document
            parts, _bodies = self.parts_of[doc.Name]
            feat = doc.addObject("Part::Feature", "Path")
            feat.Shape = shape
            feat.Label = os.path.splitext(os.path.basename(c.get("file") or c["name"]))[0]
            parts.addObject(feat)
            feat.Visibility = False
            link = asm.newObject("App::Link", "Component")
            link.LinkedObject = feat
            link.Label = asmrt._label(c["name"])
            link.Placement = place
            if c.get("hidden"):
                link.Visibility = False
            if not hasattr(self, "_paths"):
                self._paths = {}
            self._paths[self._asm_key(asm)] = link
            self.counts["components"] += 1
            self.notes.append("%s: the part holds only a sketch; it came in as the path its Path Mates run along"
                              % c["name"])
            return link

        def standard(self, ac, asm, links, row):
            if row.get("type") != "PATH":
                return super().standard(ac, asm, links, row)
            return self._path_mate(asm, links, row)

        def _path_mate(self, asm, links, row):
            """Path Mate: the pin's round edge whose centre is on the path (the file keeps only the pin's
            point, not which edge), held Free along the path read from the file."""
            import Part
            holder = getattr(self, "_paths", {}).get(self._asm_key(asm))
            if holder is None:
                return "the path it runs along is not stored in a form FreeCAD can read"
            ents = [e for e in row.get("entities") or [] if e.get("component")]
            if len(ents) != 1:
                return "The other CAD program gave %d sides for it" % len(ents)
            got = self.resolve(links, ents[0]["component"])
            if got is None:
                return "component %s is not in the assembly" % ents[0]["component"]
            comp, prefix, shape = got
            path = Part.getShape(holder, "", needSubElement=False, transform=True)
            best = None
            for i, e in enumerate(shape.Edges, 1):
                if getattr(e.Curve, "TypeId", "") != "Part::GeomCircle":
                    continue
                d = path.distToShape(Part.Vertex(e.Curve.Center))[0]
                if best is None or d < best[0]:
                    best = (d, i)
            if best is None:
                return "%s has no round edge to put on the path" % ents[0]["component"]
            if best[0] > 0.01:
                return "no round edge of %s is on the path (the nearest is %.2f mm off)" % (ents[0]["component"], best[0])
            from swstyle import asmpath
            joint, msg = asmpath.make(asm, (comp, prefix + "Edge%d" % best[1]),
                                      [(holder, "Edge%d" % k) for k in range(1, len(path.Edges) + 1)])
            if joint is None:
                return msg
            if msg:
                self.notes.append("%s: %s" % (row["name"], msg))
            return None

        def _component(self, asm, c):
            """A part placed in a named configuration opens in that configuration ("SHORT" pin);
            several configurations of one file are kept as separate bodies."""
            config = c.get("config")
            if c["kind"] == "asm" or not config:
                return super().component(asm, c)
            from .. import assembly
            doc = asm.Document
            parts, bodies = self.parts_of[doc.Name]
            guard = review053.on("assemblies")
            if not hasattr(self, "_verified_slots"):
                self._verified_slots = {}
            if guard and not assembly._slot_agrees(self._verified_slots, c["file"], config, c.get("_config_id")):
                raise ValueError("%s: configuration %r cannot be verified in slot %s" %
                                 (c["name"], config, c.get("_config_id")))
            key = (asmrt._key(c["file"]), config)
            body = bodies.get(key)
            if body is None:
                # review053: a single saved configuration can still have the wrong name, and retrying
                # without the requested name can silently substitute geometry. Off: the 1103s fallbacks.
                import inspect
                if not guard and "configuration" not in inspect.signature(assembly._part_body).parameters:
                    return super().component(asm, c)        # a part opener without configurations
                try:
                    body, _how = assembly._part_body(doc, c["file"], self.read_tree_api, configuration=config)
                except Exception as exc:
                    if not guard and not self._configs_of(c["file"]) > 1:
                        return super().component(asm, c)
                    raise ValueError("%s: its configuration %s could not be opened (%s)" % (c["name"], config, exc))
                parts.addObject(body)
                body.Visibility = False
                bodies[key] = body
                if self._configs_of(c["file"]) > 1:
                    body.Label = "%s (%s)" % (body.Label, config)
            link = asm.newObject("App::Link", "Component")
            link.LinkedObject = body
            link.Label = asmrt._label(c["name"])
            link.Placement = asmrt._placement(c["matrix"])
            if c.get("hidden"):
                link.Visibility = False
            self.counts["components"] += 1
            return link

        def _standard_once(self, ac, asm, links, row):
            return super()._standard_once(ac, asm, links, dict(row, type="CONCENTRIC") if _rim_on_round(row) else row)

        def advanced(self, ac, asm, links, row):
            if row["type"] != "HINGE":
                return super().advanced(ac, asm, links, row)
            # a Hinge holds two round faces on one axis and two flat faces on each other; FreeCAD's
            # Revolute needs both pairs, or the parts slide along the axis away from where the file has them
            refs, why = self._refs(links, row)
            if refs is None:
                return why
            kinds = [e.get("ref") for e in row["entities"]]
            rounds = [r for r, k in zip(refs, kinds) if k == "Cylinder"]
            flats = [r for r, k in zip(refs, kinds) if k == "Plane"]
            if len(rounds) != 2 or len(flats) != 2:
                return "The other CAD program gave %d round and %d flat sides for it" % (len(rounds), len(flats))
            if {c for c, _e in flats} != {c for c, _e in rounds}:
                return "its flat faces are not on the two components it turns"
            before = set(o.Name for o in ac.joint_group(asm).Group)
            ac.add_mate(asm, "Hinge", rounds[0], rounds[1])
            new = [o for o in ac.joint_group(asm).Group if o.Name not in before
                   and not getattr(o, ac.PART_OF_PROP, "")]
            if not new:
                return "FreeCAD could not make it"
            if not ac.make_hinge(asm, new[-1], flats):
                self.notes.append("%s: FreeCAD could not hold its flat faces on each other" % row["name"])
            return None

        def mates(self, asm, tree, links):
            self._asm = asm
            import FreeCAD as App
            from . import matesides
            tree = matesides.used(tree)     # where the last solve left each side, not where it was picked
            self._file_pose = {l.Name: App.Placement(l.Placement) for l in links.values()}
            for row in tree.get("mates", []):
                got = _assembly_side(row)
                if got is not None:
                    row["entities"] = row["entities"] + [got]
                    self.notes.append("%s: its other side is the assembly's %s (the file stores no geometry for "
                                      "it; found from where the part sits)" % (row["name"], got["datum"]))
            self.DEFER_DROP = True
            joints = super().mates(asm, tree, links)
            _tangent_sides(joints, self.notes)
            if hasattr(self, "drop_unheld"):
                self.drop_unheld()      # after the Tangent sides are turned: they decide whether the assembly holds
            _hold_file_pose(asm, tree, links, joints, self.notes)
            return joints

        @staticmethod
        def _configs_of(path):
            """How many configurations the part file holds (1 when it can't be told)."""
            try:
                import re as _re
                from . import container
                xml = container.read(path).get("swXmlContents/Features") or b""
                return max(1, len(_re.findall(rb"<swConfiguration ", xml)))
            except Exception:
                return 1

    return NativeOpener(res, read_tree_api)


NOTICE_LINES = 25
NOTICE_NAMES = 8
INFO_NOTE = "found from where the part sits)"


def quiet_notes(notes):
    """asmnotice r1: True when every note only reports how a made mate found its side (switch
    Mod/FreeWorks/SolidWorksFiles QuietMadeMateNotes, default on)."""
    try:
        import FreeCAD as App
        if not App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles").GetBool(
                "QuietMadeMateNotes", True):
            return False
    except Exception:
        pass
    return bool(notes) and all(str(n).endswith(INFO_NOTE) for n in notes)


WAITS = "one of its parts is missing"
NO_FILE = "component file was not resolved"


def picture_notes(op):
    """What the notice says about the components shown from their stored picture. Takes the notes out that only repeat it."""
    rows = [(name, why) for group in getattr(op, "pictured", {}).values() for name, why in group.items()]
    waiting = sum(1 for n in op.notes if n.endswith(WAITS))
    names = {name for name, _why in rows}
    op.notes = ["%s: %s" % row for row in rows if row[1] != NO_FILE] + [
        n for n in op.notes if not n.endswith((WAITS, NO_FILE))
        and not (n.endswith("was not found next to the assembly") and any(": %s: its file " % name in ": " + n for name in names))]
    if not rows:
        return ""
    files = sorted(names)
    one = len(rows) == 1
    text = "%s shown as the assembly last saved %s, because the part %s missing or can't be read: %s%s.\n" % (
        "1 component is" if one else "%d components are" % len(rows), "it" if one else "them", "file is" if one else "files are",
        ", ".join(files[:NOTICE_NAMES]), " and %d more" % (len(files) - NOTICE_NAMES) if len(files) > NOTICE_NAMES else "")
    text += ("You can view, move and hide %s, but not edit or mate %s, and the assembly can't be saved as a SOLIDWORKS assembly. "
             "Put the part %s beside the assembly and open it again to get everything." % (
                 ("it", "it", "file") if one else ("them", "them", "files")))
    if waiting:
        text += "\n%s left out because of %s." % ("1 mate was" if waiting == 1 else "%d mates were" % waiting, "it" if one else "them")
    return text


def _rim_on_round(row, tol=1e-3):
    """True for a Coincident of a circular edge and the round face of the same size it lies on: it holds the two axes on each
    other and lets the edge slide along the face, which is a Concentric (caster, bushing in its hole)."""
    sides = row.get("entities") or ()
    if row.get("type") != "COINCIDENT" or sorted(str(e.get("ref")) for e in sides) != ["Circle", "Cylinder"] \
            or any(not e.get("point") or not e.get("dir") for e in sides):
        return False
    a, b = sides
    gap = [q - p for p, q in zip(a["point"], b["point"])]
    along = sum(g * d for g, d in zip(gap, b["dir"]))
    return (abs(abs(sum(p * q for p, q in zip(a["dir"], b["dir"]))) - 1) < 1e-6 and abs(a["radius"] - b["radius"]) < tol
            and sum((g - along * d) ** 2 for g, d in zip(gap, b["dir"])) < tol * tol)


def open_notice(path, counts, notes, pictures=""):
    """One notice when the assembly did not come across whole: the mates not made and every note, so it never
    opens looking complete. A dialog in the GUI (as the drawing open and the assembly save do), warnings otherwise."""
    from .. import tell, warn
    head = []
    made, total = counts.get("mates_made", 0), counts.get("mates", 0)
    if pictures:
        head.append(pictures)
    if made < total:
        head.append("%d of %d mates were made%s." % (made, total, "; the others are listed below" if notes or not pictures else ""))
    for key, what in (("patterns", "patterns"), ("folders", "folders"), ("features", "assembly features")):
        if "%s_made" % key in counts and counts["%s_made" % key] < counts.get(key, 0):
            head.append("%d of %d %s were made." % (counts["%s_made" % key], counts[key], what))
    if not head and not notes:
        return False
    if not head and quiet_notes(notes):
        # asmnotice r1: every mate was made and the notes only say how a side was found (the assembly's
        # own plane, from where the part sits). Nothing was lost, so no warning box: Report view only.
        import FreeCAD as App
        for note in notes:
            App.Console.PrintMessage("FreeCAD files: %s: %s\n" % (os.path.basename(path), note))
        return False
    lines = list(notes[:NOTICE_LINES])
    if len(notes) > NOTICE_LINES:
        lines.append("... and %d more (all are in the Report view)." % (len(notes) - NOTICE_LINES))
        for note in notes[NOTICE_LINES:]:
            warn(note)
    text = "%s was opened, but not everything came across.\n\n%s" % (
        os.path.basename(path), "\n".join(head + ([""] if head and lines else []) + ["- " + n for n in lines]))
    tell(text, icon="warning")
    return True


TREE_DEADLINE = 420     # seconds for all the part feature trees of one assembly open (a 600 s limit leaves room)


def part_count(res):
    """How many different part files an assembly read (reader.read) brings in, for tree_deadline(parts=)."""
    files = set()
    for tree in (res or {}).get("assemblies", {}).values():
        for c in tree.get("components") or ():
            f = str(c.get("file") or "")
            if f.lower().endswith(".sldprt"):
                files.add(os.path.normcase(os.path.abspath(f)))
    return len(files)


def tree_deadline(seconds=TREE_DEADLINE, api=None, parts=None):
    """One shared deadline for every part feature-tree rebuild in an assembly open: past it, the remaining
    parts open as imported bodies (food_processor hung rebuilding its gears). A rebuild_api without
    tree_deadline (older install) gets a context that does nothing."""
    import contextlib
    try:
        if api is None:
            from .. import rebuild_api as api
        if parts:
            try:
                return api.tree_deadline(seconds, parts=parts)     # the time split evenly over the parts
            except TypeError:
                pass                                                # a rebuild_api without parts=
        return api.tree_deadline(seconds)
    except Exception:
        return contextlib.nullcontext()


def open_native(path, doc=None, read_tree_api=None):
    """Build the assembly from the file alone; returns the document."""
    import FreeCAD as App
    from .. import msg, warn
    from . import reader

    res = reader.read(path)
    guard = review053.on("assemblies")
    for tree in res["assemblies"].values() if guard else ():
        for row in tree.get("components", ()):
            expected = row.get("reference_stamp")
            if expected and row.get("file"):
                child = res["assemblies"].get(reader._key(row["file"]), {})
                if child.get("model_stamp") and child["model_stamp"] != expected:
                    row["reference_conflict"] = True
    op = _opener(res, read_tree_api)
    with tree_deadline(parts=part_count(res)):
        asm = op.build(path, doc)
    try:
        _plain_top_labels(asm)
    except Exception as exc:
        App.Console.PrintLog("FreeCAD files: component labels left as made (%s)\n" % exc)
    c = op.counts
    pictures = picture_notes(op)
    msg("%s: %d components (%d subassemblies), %d of %d mates, read without the other CAD program" % (
        os.path.basename(path), c["components"], c["subassemblies"], c["mates_made"], c["mates"]))
    open_notice(path, c, op.notes, pictures)
    state = _state(path, res["assemblies"][reader._key(path)], asm)
    subs = {}
    for key, sub in op.built.items():
        if key == reader._key(path) or key not in res["assemblies"]:
            continue
        tree = res["assemblies"][key]
        subs[key] = dict(_state(tree["file"], tree, sub), doc=sub.Document.Name, asm=sub.Name)
    state["subs"] = subs
    if guard:
        state["reference_snapshot"] = _reference_snapshot(res, state)
        report_dropped(asm.Document)
    d = asm.Document
    d.Meta = dict(d.Meta, **{MARKER: json.dumps(state),
                             "FreeWorksOpenReport": json.dumps({"counts": c, "notes": op.notes})})
    App.Console.PrintLog("FreeCAD files: native assembly snapshot kept for Save As\n")
    return d


def _suppressed_links(asm):
    """The components open suppressed in FreeCAD."""
    return {_name(l) for l in _links(asm) if getattr(l, "FwComponentSuppressed", False)}


def _state(path, tree, asm):
    return {"source": os.path.abspath(path), "sha256": _sha(path), "version": tree["version"],
            "mates": {m["name"]: {"type": m["type"], "value": m.get("value"),
                                  "hi": m.get("MaximumVariation"), "lo": m.get("MinimumVariation"),
                                  "limit": bool(m.get("limit")), "align": m.get("align"),
                                  "value2": m.get("value2"), "comps": list(m.get("components") or ()),
                                  "class": m.get("class"),
                                  "ents": [e.get("component") for e in m.get("entities") or ()],
                                  "edirs": [list(e.get("dir") or (0.0, 0.0, 0.0)) for e in m.get("entities") or ()]}
                      for m in tree["mates"]},
            "fixed": sorted(c["name"] for c in tree["components"] if c.get("fixed")),
            # the part components whose hidden / suppressed state can be written (cmgrstate.py). One suppressed in
            # the file opens suppressed (asmrt.Opener.build); if that failed it is only hidden here, and keeps the
            # old refusal
            "parts": sorted(c["name"] for c in tree["components"] if c.get("kind") == "part" and
                            (not c.get("suppressed") or c["name"] in _suppressed_links(asm))),
            "subasms": sorted(c["name"] for c in tree["components"] if c.get("kind") == "asm" and
                              (not c.get("suppressed") or c["name"] in _suppressed_links(asm))),
            "depths": sorted(f["name"] for f in tree.get("features") or () if f.get("depth") is not None),
            "fc": snapshot(asm)}


def _sub_edits(state, dst):
    """[(sub source, target path, plan)] for each subassembly changed since open.

    A changed subassembly is written beside the saved top assembly under its own name, where
    SOLIDWORKS looks first; saving into the source folder would overwrite it and is refused.
    """
    import FreeCAD as App
    out = []
    d_dir = os.path.dirname(os.path.abspath(dst))
    for key, sub in sorted((state.get("subs") or {}).items()):
        doc = App.listDocuments().get(sub["doc"])
        asm = doc.getObject(sub["asm"]) if doc is not None else None
        if asm is None:
            raise Refused("The subassembly %s was closed after opening; open the assembly again, then save."
                          % os.path.basename(sub["source"]))
        p = plan(asm, sub) + (component_states(sub, snapshot(asm)),)
        if not any(p):
            continue
        src = sub["source"]
        if not os.path.isfile(src) or _sha(src) != sub["sha256"]:
            raise Refused("%s changed on disk after it was opened. Open the assembly again, then save."
                          % os.path.basename(src))
        s_dir = os.path.dirname(os.path.abspath(state["source"]))
        rel = _beside(src, s_dir)
        target = os.path.join(d_dir, rel)
        if os.path.normcase(os.path.abspath(target)) == os.path.normcase(os.path.abspath(src)):
            raise Refused("The subassembly %s was changed; save the assembly to another folder so the original "
                          "subassembly file is kept." % os.path.basename(src))
        out.append((src, target, p))
    return out


def plan(asm, state):
    """(mate_values, limits, moves, aligns, depths, gears) from the changes since open; raises Refused for others."""
    if review053.on("assemblies"):
        guard_complete(asm.Document)
        _guard_loaded(state)
    now = snapshot(asm)
    return plan_states(state, _added(state, _unrenamed(state, now)), component_renames(state, now))


def component_adds(state, now):
    """{name in the file: (existing instance it is copied from, name in FreeCAD)} for components added in
    FreeCAD since open that use a part already in the assembly, when the writer can write it
    (FW_SLDASM_ADD_COMPONENT=1). The new instance takes the next free number of that part, as SOLIDWORKS
    numbers its own copies (MkPin<3> after MkPin<1>, <2>), whatever FreeCAD calls it. now: with renames
    already taken out (_unrenamed); with the adds already named (_added) it gives the same names back."""
    import re
    from . import writer
    if "add_components" not in writer.STRUCTURE:
        return {}
    before = state["fc"]
    ren = set(component_renames(state, now).values())
    out = {}

    def inst(n):
        m = re.match(r"^(.+)-(\d+)$", n)
        return (m.group(1), int(m.group(2))) if m else (n, 0)
    parts = state.get("parts")
    for key in sorted(now["components"], key=lambda k: (inst(k)[0], inst(k)[1], k)):
        if key in before["components"] or key in ren:
            continue
        linked = now["components"][key].get("linked")
        srcs = [n for n, b in before["components"].items() if linked and b.get("linked") and _same_linked(b["linked"], linked)
                and (parts is None or n in parts)]        # a subassembly's record is not copied yet
        if not srcs:
            continue
        src = max(srcs, key=lambda n: inst(n)[1])
        base = inst(src)[0]
        taken = {inst(n)[1] for n in list(before["components"]) + list(out) if inst(n)[0] == base}
        name = "%s-%d" % (base, max(taken | {0}) + 1)
        out[name] = (src, key)
    return out


def _added(state, now):
    """now with the added components under the names they will have in the file."""
    adds = component_adds(state, now)
    if not adds:
        return now
    back = {key: name for name, (_s, key) in adds.items()}
    return dict(now, components={back.get(k, k): v for k, v in now["components"].items()})


def component_renames(state, now):
    """{old: new} for top-level components renamed in FreeCAD since open, when the writer can write it
    (FW_SLDASM_RENAME=1). SOLIDWORKS keeps a component's instance number: a new name typed without one
    ("Pin" for MkPin<2>) takes the old one (Pin-2)."""
    import re
    from . import writer
    if "rename_components" not in writer.STRUCTURE:
        return {}
    before = state["fc"]
    by_obj = {v.get("obj"): k for k, v in now["components"].items() if v.get("obj")}
    out = {}
    for n, b in before["components"].items():
        if n in now["components"] or b.get("obj") not in by_obj:
            continue
        new = by_obj[b["obj"]]
        inst = re.match(r"^.+-(\d+)$", n)
        if inst and not re.match(r"^.+-\d+$", new):
            new = "%s-%s" % (new, inst.group(1))
        out[n] = new
    return out


def _unrenamed(state, now):
    """now with the renamed components under their names in the file: every other edit is planned against the
    file's names, and the rename is made last (writer.stage renames=)."""
    ren = component_renames(state, now)
    if not ren:
        return now
    back = {}
    for old, new in ren.items():
        by_obj = {v.get("obj"): k for k, v in now["components"].items()}
        back[by_obj[state["fc"]["components"][old]["obj"]]] = old
    return dict(now, components={back.get(k, k): v for k, v in now["components"].items()})


def _names(xs):
    xs = sorted(xs)
    return ", ".join(xs[:6]) + (" and %d more" % (len(xs) - 6) if len(xs) > 6 else "")


def structure(state, now):
    """(remove_mates, remove_components, why) for components and mates deleted, added or renamed since open.

    A deletion goes to the writer when it can write that kind of change (writer.STRUCTURE); everything else
    is a plain refusal naming what changed. A component can only go together with every mate on it."""
    from . import writer
    before = state["fc"]
    why = []
    gone_c = [n for n in before["components"] if n not in now["components"]]
    new_c = [n for n in now["components"] if n not in before["components"]]
    gone_m = [n for n in before["mates"] if n not in now["mates"]]
    new_m = [n for n in now["mates"] if n not in before["mates"]]
    by_obj = {v.get("obj"): k for k, v in now["components"].items() if v.get("obj")}
    renamed = {n: by_obj[before["components"][n].get("obj")] for n in gone_c
               if before["components"][n].get("obj") in by_obj}
    by_obj = {v.get("name"): k for k, v in now["mates"].items() if v.get("name")}
    renamed.update({n: by_obj[before["mates"][n].get("name")] for n in gone_m if before["mates"][n].get("name") in by_obj})
    comp_renames = component_renames(state, now)
    for old, new in sorted(renamed.items()):
        if old in comp_renames:
            continue            # written (writer.STRUCTURE has "rename_components"); checked there
        why.append("%s was renamed to %s; renaming is not written to SOLIDWORKS files yet" % (old, new))
    gone_c = [n for n in gone_c if n not in renamed]
    gone_m = [n for n in gone_m if n not in renamed]
    new_c = [n for n in new_c if n not in renamed.values()]
    new_m = [n for n in new_m if n not in renamed.values()]
    adds = component_adds(state, now)
    new_c = [n for n in new_c if n not in adds]
    if new_c:
        why.append("components were added (%s); adding components is not written to SOLIDWORKS files yet" % _names(new_c))
    if new_m:
        if "add_mates" in writer.STRUCTURE:
            why.extend(additions(state, now, new_m)[1])
        else:
            why.append("mates were added (%s); adding mates is not written to SOLIDWORKS files yet" % _names(new_m))
    src = state.get("mates", {})
    for c in gone_c:
        left = [m for m, d in src.items() if c in (d.get("comps") or ()) and m in now["mates"]]
        if left:
            why.append("%s was deleted but its %s %s %s still there; delete %s too" % (
                c, "mate" if len(left) == 1 else "mates", _names(left), "is" if len(left) == 1 else "are",
                "it" if len(left) == 1 else "them"))
    if gone_m and "remove_mates" not in writer.STRUCTURE:
        why.append("mates were deleted (%s); deleting mates is not written to SOLIDWORKS files yet" % _names(gone_m))
    if gone_c and "remove_components" not in writer.STRUCTURE:
        why.append("components were deleted (%s); deleting components is not written to SOLIDWORKS files yet"
                   % _names(gone_c))
    return sorted(gone_m), sorted(gone_c), why


ADD_CLASSES = {"Coincident": "moMateCoincident", "Concentric": "moMateConcentric", "Parallel": "moMateParallel"}
# The kinds SOLIDWORKS has opened as new mates (sw-mates-19b: Coincident). The others are written only with
# FW_SLDASM_MATE_ADD=all (a test switch) until a SOLIDWORKS run has checked them.
ADD_CHECKED = ("Coincident",)


def _instance(comp):
    """"MkPin-2" -> "MkPin<2>", as a mate's label in the roster names its components."""
    base, _, n = comp.rpartition("-")
    return "%s<%s>" % (base, n) if base and n.isdigit() else comp


def additions(state, now, names=None):
    """([add spec], why) for mates made in FreeCAD since open. A new mate is written by taking each of its two
    faces from a mate of the file that already holds that face (the face's references to the part are kept in
    the mate records; FreeCAD can't make them up), and its header from a file mate of the same kind."""
    before = state["fc"]
    file_mates = state.get("mates", {})
    if names is None:
        names = [n for n in now["mates"] if n not in before["mates"]]
    comp_of = {v.get("obj"): k for k, v in before["components"].items()}
    specs, why = [], []
    for name in sorted(names):
        j = now["mates"][name]
        kind = j.get("kind")
        cls = ADD_CLASSES.get(kind)
        if cls is not None and kind not in ADD_CHECKED and os.environ.get("FW_SLDASM_MATE_ADD") != "all":
            cls = None
        if cls is None:
            why.append("%s: adding a %s mate is not written to SOLIDWORKS files yet" % (name, kind or "this kind of"))
            continue
        if name in file_mates:
            why.append("%s: the file already has a mate of that name; rename the new mate" % name)
            continue
        same = [m for m, d in file_mates.items() if d.get("class") == cls]
        template = max(same, key=_mate_order) if same else None
        if template is None:
            why.append("%s: the file has no %s mate to take the layout from" % (name, kind))
            continue
        if j.get("offset") or not j.get("refs"):
            why.append("%s: its faces can't be told apart for the file" % name)
            continue
        sides, comps = [], []
        for obj, sub in j["refs"]:
            comp = comp_of.get(obj)
            donor = None
            for m, d in sorted(before["mates"].items()):
                fm = file_mates.get(m)
                if fm is None or d.get("offset") or not d.get("refs") or [obj, sub] not in d["refs"]:
                    continue
                hits = [i for i, c in enumerate(fm.get("ents") or ()) if c == comp]
                if len(hits) == 1:
                    donor = (m, hits[0])
                    break
            if donor is None:
                break
            sides.append(list(donor))
            comps.append(comp)
        # the layout comes from the newest mate of the kind, one of the donors when it can: plunger's oldest
        # Concentrics (1, 2, 6) keep a shorter first side, and a new Concentric laid out from Concentric2 with
        # newer sides listed no mates (sw-mates-23/25 w-conc), while one laid out from its donor passed (w-conc-b)
        mine = [m for m, _i in sides if file_mates.get(m, {}).get("class") == cls]
        if mine:
            template = max(mine, key=_mate_order)
        if len(sides) != 2:
            why.append("%s: one of its faces is not used by any mate in the file, and FreeCAD can't write a face "
                       "the file has no reference for yet" % name)
            continue
        # SOLIDWORKS's alignment compares the two stored directions (a face's outward normal, an axis's
        # direction) as the parts sit now: each turned with its component from where the file had it
        dirs = []
        for (m, i), comp in zip(sides, comps):
            d0 = file_mates[m]["edirs"][i]
            b, n = before["components"].get(comp), now["components"].get(comp)
            if b is None or n is None:
                break
            dirs.append(_mat_vec(_mat_mul(list(n["r"]), _transpose(list(b["r"]))), d0))
        dot = sum(x * y for x, y in zip(*dirs)) if len(dirs) == 2 else 0.0
        if abs(dot) < 1e-6:
            why.append("%s: its alignment can't be told from the faces" % name)
            continue
        specs.append({"name": name, "class": cls, "template": template, "sides": sides,
                      "align": 1 if dot > 0 else 2,
                      "label": "%s (%s,%s)" % (name, _instance(comps[0]), _instance(comps[1]))})
    return specs, why


FIXED_DRIFT_MAX = 0.05     # a fixed part turned further than this (about 3 degrees) by a solve is refused,
FIXED_SHIFT_MAX = 0.01     # and one shifted further than this (mm): turns seen are noise, shifts were all ~1e-20
FIXED_TURN_TOL = 1e-4      # largest change of a rotation-matrix entry of a fixed component taken as solver noise


def _mat_mul(a, b):
    return [sum(a[3 * i + k] * b[3 * k + j] for k in range(3)) for i in range(3) for j in range(3)]


def _mate_order(name):
    """A mate's place among its kind: the number SOLIDWORKS gives it ("Concentric13" -> 13)."""
    import re
    m = re.search(r"(\d+)$", name)
    return (int(m.group(1)) if m else -1, name)


def _mat_vec(a, v):
    return [sum(a[3 * i + k] * v[k] for k in range(3)) for i in range(3)]


def _transpose(a):
    return [a[3 * j + i] for i in range(3) for j in range(3)]


def _fixed_drift(state, before, now):
    """(rotation, translation) that takes the most-drifted fixed component back to its open pose, else None.

    A solve can turn a grounded part a little with every other part following it (food_processor Parallel1
    flip: gear- caddy-1 turned 4.4e-05, then 5.1e-04 with other part trees). The file keeps the fixed
    part where it is, so every placement is carried back by the same rigid step before it is compared or
    written: what the other parts did relative to the fixed one is kept exactly."""
    worst, pick = 0.0, None
    for name in state.get("fixed", ()):
        b, n = before["components"].get(name), now["components"].get(name)
        if b is None or n is None:
            continue
        dr = max(abs(x - y) for x, y in zip(b["r"], n["r"]))
        dt = max(abs(x - y) for x, y in zip(b["t"], n["t"]))
        if dr > FIXED_DRIFT_MAX or dt > FIXED_SHIFT_MAX:
            return "too far"
        if dr <= FIXED_TURN_TOL and dt <= 1e-4:
            continue        # plain noise: ignored as before (carrying everything back would add moves)
        if max(dr, dt / 1000.0) > worst:
            worst, pick = max(dr, dt / 1000.0), (b, n)
    if pick is None or worst < 1e-12:
        return None
    b, n = pick
    rc = _mat_mul(list(b["r"]), _transpose(list(n["r"])))
    tc = [x - y for x, y in zip(b["t"], _mat_vec(rc, n["t"]))]
    return rc, tc


def _states_writable(state, name):
    """A component's hidden / suppressed state is written for a part component (cmgrstate.py) when the writer
    has it on (FW_SLDASM_STATE_CMGR=1). A save opened before the part list was kept is refused as before."""
    from . import writer
    if "states" not in writer.STRUCTURE:
        return False
    return name in (state.get("parts") or ()) or ("states_sub" in writer.STRUCTURE and name in (state.get("subasms") or ()))


def component_states(state, now):
    """{component: {"hidden": bool} and / or {"suppressed": bool}} for the part components hidden, shown,
    suppressed or resolved since open that the writer can write (the others plan_states refuses). A suppressed
    component's visibility is not written: SOLIDWORKS's own suppress leaves it, and resolving shows it again."""
    out = {}
    before = state["fc"]
    for name, b in before["components"].items():
        n = now["components"].get(name)
        if n is None or not _states_writable(state, name):
            continue
        st = {}
        if "suppressed" in b and "suppressed" in n and b["suppressed"] != n["suppressed"]:
            st["suppressed"] = bool(n["suppressed"])
        if not n.get("suppressed") and "hidden" in b and "hidden" in n and b["hidden"] != n["hidden"]:
            st["hidden"] = bool(n["hidden"])
        if st:
            out[name] = st
    return out


MATE_MORE = (("fcsup", "was suppressed or unsuppressed"), ("jtype", "became another kind of joint"),
             ("limits", "had its limits changed"), ("off1", "had its offset changed"),
             ("off2", "had its offset changed"), ("lock", "had Lock rotation changed"),
             ("distance2", "had its second distance changed"), ("detach1", "had a side detached or attached"),
             ("detach2", "had a side detached or attached"))
COMPONENT_MORE = (("scale", "was scaled"), ("count", "was made into an array"))
# mate kinds whose Offset2 FreeCAD's steps leave alone: a change with the same alignment and value is the
# user's (D1 top linkage 12-10: Offset2 alone was left out of the file on Parallel, Distance and Coincident)
OFFSET2_PLAIN = ("Coincident", "Parallel", "Distance", "Perpendicular")


def _same(a, b, tol=1e-7):
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(_same(x, y, tol) for x, y in zip(a, b))
    if isinstance(a, bool) or isinstance(b, bool) or not isinstance(a, (int, float)) or not isinstance(b, (int, float)):
        return a == b
    return abs(a - b) <= tol


def _more_changed(name, b, n, keys):
    """One reason per change the writer can't write yet. Each is read only when both snapshots hold it: a
    state kept from an older build has none, and nothing is refused for that."""
    if not b or not n:
        return []
    out = []
    for key, what in keys:
        if key in b and key in n and b[key] is not None and n[key] is not None and not _same(b[key], n[key]):
            line = "%s %s (not written to SOLIDWORKS files yet)" % (name, what)
            if line not in out:
                out.append(line)
    return out


def plan_states(state, now, renames=None):
    """renames: component renames already taken out of now (_unrenamed); their new names are checked here."""
    before = state["fc"]
    why = list(structure(state, now)[2])
    if renames:
        from . import rename as _rn
        for old, new in sorted(renames.items()):
            try:
                _rn.split(new)
                if _rn.split(new)[1] != _rn.split(old)[1]:
                    why.append("%s was renamed to %s; the new name must keep the instance number (-%d)"
                               % (old, new, _rn.split(old)[1]))
            except _rn.RenameError as exc:
                why.append("%s was renamed to %s: %s" % (old, new, exc))
    moves = {}
    drift = _fixed_drift(state, before, now)
    if drift == "too far":
        why.append("FreeCAD's solve moved a part that is fixed in the file (it would not move in the other CAD "
                   "program); check the mates, then save")
        drift = None
    if drift is not None:
        rc, tc = drift
        now = dict(now, components={
            k: dict(v, r=_mat_mul(rc, list(v["r"])), t=[x + y for x, y in zip(_mat_vec(rc, v["t"]), tc)])
            for k, v in now["components"].items()})
    for name, b in before["components"].items():
        n = now["components"].get(name)
        if n is None:
            continue
        if b.get("linked") and n.get("linked") and not _same_linked(b["linked"], n["linked"]):
            why.append("%s now uses another part or configuration (not written yet)" % name)
        # a component hidden, shown, suppressed or resolved since open: the file's own state for it is not
        # written yet, and saving would quietly keep the old one (round-trip check, 12-04)
        for key, what in (("suppressed", "suppressed or set to resolved"), ("hidden", "hidden or shown")):
            if key in b and key in n and b[key] != n[key]:
                if not _states_writable(state, name):
                    why.append("%s was %s (not written to SOLIDWORKS files yet)" % (name, what))
                break                   # suppressing also hides it: one reason is enough
        why.extend(_more_changed(name, b.get("more"), n.get("more"), COMPONENT_MORE))
        dr = max(abs(x - y) for x, y in zip(b["r"], n["r"]))
        dt = max(abs(x - y) for x, y in zip(b["t"], n["t"]))
        if name in state.get("fixed", ()):
            # after the drift step above, a second fixed part that moved against the first one is real
            if dr > FIXED_TURN_TOL or dt > 1e-4:
                why.append("%s is fixed in the file, but it moved in FreeCAD (by %.3g mm, turned %.3g); "
                           "it would not move in the other CAD program" % (name, dt, dr))
            continue            # solver noise on a fixed component: the file keeps its placement
        turned = dr > 1e-9
        if turned:
            a = n["r"]          # FreeCAD rows (column vectors) -> SOLIDWORKS rows (row vectors)
            moves[name] = {"t": tuple(v / 1000.0 for v in n["t"]),
                           "r": (a[0], a[3], a[6], a[1], a[4], a[7], a[2], a[5], a[8])}
        elif dt > 1e-7:
            moves[name] = tuple(v / 1000.0 for v in n["t"])
    # a new instance is written where the one it is copied from sits, then moved to where FreeCAD has it
    for name in component_adds(state, now):
        n = now["components"].get(name)
        if n is not None:
            a = n["r"]
            moves[name] = {"t": tuple(v / 1000.0 for v in n["t"]),
                           "r": (a[0], a[3], a[6], a[1], a[4], a[7], a[2], a[5], a[8])}
    values, limits, aligns, gears = {}, {}, {}, {}
    for name, b in before["mates"].items():
        n = now["mates"].get(name)
        if n is None:
            continue
        src = state["mates"].get(name, {})
        for key in ("suppressed", "activated"):
            if b.get(key) != n.get(key):
                why.append("%s was suppressed or unsuppressed (not written yet)" % name)
        if b.get("kind") != n.get("kind") and "kind" in b and "kind" in n:
            why.append("%s became another kind of mate (not written yet)" % name)
        bm, nm = dict(b.get("more") or {}), dict(n.get("more") or {})
        if b.get("suppressed") != n.get("suppressed") or b.get("activated") != n.get("activated"):
            bm.pop("fcsup", None)       # named above already
        if "gear" in b:
            bm.pop("distance2", None)   # the gear's second size: written as its ratio
        if not _same(bm.get("off2"), nm.get("off2")):
            # FreeCAD's solve and the flip/fix steps set both offsets together, or Offset2 alone (a flip, a
            # screw's start): only the first one changed on its own is the user's
            bm.pop("off1", None)
        if (n.get("kind") not in OFFSET2_PLAIN or b.get("aligned") != n.get("aligned")
                or not _same(b.get("distance"), n.get("distance")) or not _same(b.get("angle"), n.get("angle"))):
            bm.pop("off2", None)        # set by a flip, a value edit or the mate's own steps (written or held)
        if n.get("kind") != "Concentric":
            bm.pop("lock", None)        # Lock rotation means something on a Concentric only
        why.extend(_more_changed(name, bm, nm, MATE_MORE))
        if b.get("aligned") is not None and n.get("aligned") is not None and b["aligned"] != n["aligned"]:
            was = src.get("align")
            if not moves:
                # a flip turns a part; with every part where it was, the faces' directions read the other way
                # only because the shapes were made again (motion_path Hinge3 after a recompute, 12-04): the
                # file keeps its own alignment
                try:
                    import FreeCAD as App
                    App.Console.PrintLog("FreeCAD files: %s reads flipped, but no part moved; alignment kept\n" % name)
                except ImportError:
                    pass
            elif was not in ("ALIGNED", "ANTI_ALIGNED"):
                why.append("%s was flipped, and the file holds no alignment for it" % name)
            else:
                aligns[name] = "ANTI_ALIGNED" if was == "ALIGNED" else "ALIGNED"
        if "gear" in b:
            if b.get("reverse") != n.get("reverse"):
                why.append("%s: Reverse was changed (not written yet)" % name)
            if any(abs(x - y) > 1e-9 for x, y in zip(b["gear"], n.get("gear", b["gear"]))):
                if src.get("type") != "GEAR" or src.get("value") is None or src.get("value2") is None:
                    why.append("%s: its ratio is not stored where it can be changed" % name)
                elif min(n["gear"]) <= 0:
                    why.append("%s: a gear ratio needs two sizes above zero" % name)
                else:
                    gears[name] = (2.0 * n["gear"][0] / 1000.0, 2.0 * n["gear"][1] / 1000.0)
            continue
        if b.get("limit") != n.get("limit"):
            lo, hi = sorted(n["limit"]) if n.get("limit") else (None, None)
            if lo is None or not src.get("limit"):
                why.append("%s changed in a way not written yet" % name)
                continue
            d1 = src.get("value") or 0.0
            unit = 1000.0 if src["type"] == "DISTANCE" else 57.29577951308232
            lo_si, hi_si = lo / unit, hi / unit
            if not lo_si <= d1 <= hi_si:
                d1 = min(max(d1, lo_si), hi_si)
                values[name] = d1
            limits[name] = (hi_si - d1, lo_si - d1)
        elif src.get("limit"):
            continue
        elif "distance" in b and abs(b["distance"] - n.get("distance", b["distance"])) > 1e-9:
            if src.get("type") != "DISTANCE" or src.get("value") is None:
                why.append("%s changed in a way not written yet" % name)
            else:
                values[name] = n["distance"] / 1000.0
        elif "angle" in b and abs(b["angle"] - n.get("angle", b["angle"])) > 1e-9:
            if src.get("type") != "ANGLE" or src.get("value") is None:
                why.append("%s changed in a way not written yet" % name)
            else:
                values[name] = math.radians(abs(n["angle"]))
    depths = {}
    fb, fn = before.get("features", {}), now.get("features", {})
    if fb is None or fn is None:
        raise Refused("The assembly features (cuts, holes) could not be read %s (%s), so a change to them can't be "
                      "checked. Nothing was saved." % ("when the assembly was opened" if fb is None else "now",
                                                         (before if fb is None else now).get("features_error") or "?"))
    if set(fb) != set(fn):
        why.append("assembly features were added, removed or renamed")
    for name, b in fb.items():
        n = fn.get(name)
        if n is None or n == b:
            continue
        if n.get("end") != b.get("end"):
            why.append("%s: its end condition changed (not written yet)" % name)
        elif b.get("depth") is not None and n.get("depth") is not None and abs(n["depth"] - b["depth"]) > 1e-9:
            if name not in state.get("depths", ()):
                why.append("%s: its depth is not stored where it can be changed" % name)
            else:
                depths[name] = n["depth"] / 1000.0
    if "patterns" in before and not why:            # a deleted or added copy is named above already
        pb, pn = before["patterns"], now.get("patterns", {})
        changed = sorted(n for n in set(pb) | set(pn) if pb.get(n) != pn.get(n))
        if changed:
            why.append("the component pattern%s %s changed; changes to component patterns are not written to SOLIDWORKS files yet"
                       % ("" if len(changed) == 1 else "s", ", ".join(changed)))
    if why:
        raise Refused("; ".join(sorted(set(why))) + REFUSED_HINT)
    return values, limits, moves, aligns, depths, gears


def _beside(f, s_dir):
    """Where f goes relative to the saved assembly: its path below the source folder, or just its name when it
    is outside that folder or on another drive (Windows relpath can't cross drives). SOLIDWORKS looks in the
    assembly's own folder first, so a file kept beside it by name is found."""
    try:
        rel = os.path.relpath(os.path.abspath(f), s_dir)
    except ValueError:          # another drive
        return os.path.basename(f)
    return os.path.basename(f) if rel.startswith("..") or os.path.isabs(rel) else rel


def _same_bytes(a, b):
    if os.path.getsize(a) != os.path.getsize(b):
        return False
    with open(a, "rb") as fa, open(b, "rb") as fb:
        while True:
            x, y = fa.read(1 << 20), fb.read(1 << 20)
            if x != y:
                return False
            if not x:
                return True


def _reference_plan(src, dst, written=()):
    """[(file, target)]: the files src references, to copy unchanged beside dst when saving to another folder.

    SOLIDWORKS looks beside the assembly first, so a different file of the same name already at a target would be
    opened in place of the real part: that is refused before anything is written. A target holding the same bytes
    is left as it is. written: targets this save writes itself (changed subassemblies), never copied over."""
    from . import reader
    s_dir, d_dir = os.path.dirname(os.path.abspath(src)), os.path.dirname(os.path.abspath(dst))
    if os.path.normcase(s_dir) == os.path.normcase(d_dir):
        return []
    skip = {os.path.normcase(os.path.abspath(t)) for t in written}
    skip.add(os.path.normcase(os.path.abspath(dst)))
    res = reader.read(src)
    out, seen = [], set()
    for tree in res["assemblies"].values():
        for c in tree["components"]:
            f = c.get("file")
            if not f or not os.path.isfile(f):
                continue
            rel = _beside(f, s_dir)
            target = os.path.join(d_dir, rel)
            key = os.path.normcase(os.path.abspath(target))
            if key in skip or key in seen:
                continue
            seen.add(key)
            if os.path.exists(target):
                if _same_bytes(f, target):
                    continue
                raise Refused("A different file named %s is already in %s. SOLIDWORKS would open it in place of the "
                              "assembly's own %s. Save to another folder, or move that file away first."
                              % (os.path.basename(target), os.path.dirname(target), os.path.basename(f)))
            out.append((f, target))
    return out


def _target_stamp(path):
    """Identify the destination as it was when saving began."""
    if not os.path.lexists(path):
        return None
    if not os.path.isfile(path) or os.path.islink(path):
        raise Refused("Cannot safely replace %s." % path)
    st = os.stat(path)
    return st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size, _sha(path)


def _check_target(path, stamp):
    if _target_stamp(path) != stamp:
        raise Refused("The destination %s changed during saving. Check it before trying again." % path)


def _install_assembly(writer, tmp, target, stamp):
    if stamp is not None:
        _check_target(target, stamp)
        writer.publish(tmp, target)
        return
    try:
        if os.name == "nt":
            os.rename(tmp, target)
        else:
            os.link(tmp, target)
            writer.discard(tmp)
    except FileExistsError as exc:
        raise Refused("The destination %s appeared during saving." % target) from exc


def _copy_planned(pairs):
    """Copy each (file, target) through a temp file; a target that appeared meanwhile must hold the same bytes."""
    import tempfile
    copied = []
    for f, target in pairs:
        if os.path.exists(target):
            if _same_bytes(f, target):
                continue
            raise Refused("A different file named %s appeared in %s during the save."
                          % (os.path.basename(target), os.path.dirname(target)))
        os.makedirs(os.path.dirname(target), exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".fw-", suffix=".tmp", dir=os.path.dirname(target))
        os.close(fd)
        try:
            shutil.copy2(f, tmp)
            os.replace(tmp, target)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        copied.append(target)
    return copied



def _copy_planned_review053(pairs, *, state=None, destination=None, written=(), targets=None, installed=None):
    """review053 assemblies: verify all staged references before installing any. Never replace a racing destination."""
    import tempfile
    from . import reader
    pending = {}
    copied = []
    try:
        for source, target in pairs:
            key = reader._key(target)
            if key in pending:
                raise Refused("Two references have the same destination.")
            directory = os.path.dirname(target)
            os.makedirs(directory, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".fw-", suffix=".tmp", dir=directory)
            os.close(fd)
            pending[key] = (source, target, tmp)
            shutil.copy2(source, tmp)

        if state is not None:
            # Copying can take time. Recheck the resolution and hashes once all copies exist.
            hashes = _check_references(state, destination)
            skipped = {reader._key(t) for t in written}
            source_dir = os.path.dirname(os.path.abspath(state["source"]))
            dest_dir = os.path.dirname(os.path.abspath(destination))
            for source, expected in hashes.items():
                output = reader._key(os.path.join(dest_dir, _beside(source, source_dir)))
                if reader._key(dest_dir) == reader._key(source_dir) or output == source or output in skipped:
                    continue
                # Previously identical targets were omitted from the plan. Check those too.
                check = pending[output][2] if output in pending else output
                if not os.path.isfile(check) or _sha(check) != expected:
                    raise Refused("Cannot verify the saved reference %s." % os.path.basename(output))
        else:
            hashes = {}

        ready = []
        for source, target, tmp in pending.values():
            if reader._key(source) not in hashes and not _same_bytes(source, tmp):
                raise Refused("The copy of %s did not match its source." % os.path.basename(target))
            if os.path.lexists(target):
                if _same_bytes(tmp, target):
                    continue
                raise Refused("A different file named %s appeared during the save." % os.path.basename(target))
            ready.append((target, tmp))

        for path, stamp in (targets or {}).items():
            _check_target(path, stamp)
        for target, tmp in ready:
            try:
                if os.name == "nt":
                    os.rename(tmp, target)  # Windows rename fails if target exists.
                    pending.pop(reader._key(target))
                else:
                    os.link(tmp, target)    # Atomic create without replacing anything.
            except FileExistsError as exc:
                raise Refused("A file named %s appeared during the save." % os.path.basename(target)) from exc
            copied.append(target)
            if installed is not None:
                installed.append(target)
        return copied
    finally:
        for _, _, tmp in pending.values():
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
            except PermissionError:
                # copy2 may have propagated the Windows read-only attribute to our temp.
                if os.name != "nt":
                    raise
                import stat
                os.chmod(tmp, stat.S_IWRITE)
                os.unlink(tmp)


def _copy_references(src, dst):
    """Copy the files src references next to dst (unchanged bytes); refuses a different file of the same name."""
    return _copy_planned(_reference_plan(src, dst))


CHECKED_VERSION = 17000      # newest swVersion whose layout the writer has been checked on (SOLIDWORKS 2024)


def _check_solved(asm):
    """Refuse a save while a mate does not hold: the file would get positions that break its own mates."""
    from swstyle import asmcore
    bad = []
    for j in asmcore.mates(asm):
        if getattr(j, "FwUserSuppressed", False):
            continue
        try:
            if not asmcore.satisfied(j):
                bad.append(j.Label)
        except Exception as exc:          # can't tell: not taken as holding
            bad.append("%s (could not be checked: %s)" % (j.Label, exc))
    if bad:
        raise Refused("FreeCAD could not solve the assembly: %s %s not hold. Change the values back or "
                      "fix the mates, then save." % (", ".join(sorted(bad)), "does" if len(bad) == 1 else "do"))


def hold_again(doc):
    """A mate whose face or edge lost its history takes the one it was opened with. FreeCAD writes "?Face1" then, for
    instance when a changed part is taken back with Undo, and such a mate reads as changed. Only for an assembly whose
    parts are what they were when it was opened: their faces have the same numbers."""
    import FreeCAD as App
    state = json.loads(doc.Meta[MARKER])
    opened = [(doc.RootObjects, state)]
    for sub in (state.get("subs") or {}).values():
        held = App.listDocuments().get(sub["doc"])
        if held is not None:
            opened.append(([held.getObject(sub["asm"])], sub))
    for tops, was in opened:
        for asm in (o for o in tops if o is not None and o.TypeId == "Assembly::AssemblyObject"):
            for joint in _joints(asm):
                refs = was["fc"]["mates"].get(joint.Label, {}).get("refs") or ()
                for prop, ref in zip(("Reference1", "Reference2"), refs):
                    now = getattr(joint, prop, None)
                    if now and now[0] and now[1] and now[1][0] == "?" + ref[1] and now[0].Name == ref[0]:
                        setattr(joint, prop, (now[0], [ref[1]] * len(now[1])))


def save_native(doc, path):
    """Save As SOLIDWORKS assembly for a document this reader opened."""
    from .. import msg
    from . import writer
    guard = review053.on("assemblies")
    if guard:
        targets = {path: _target_stamp(path)}
        guard_complete(doc, path)
    state = json.loads(doc.Meta[MARKER])
    src = state["source"]
    if not os.path.isfile(src):
        raise Refused("The original SOLIDWORKS assembly %s is no longer there; it is the base of the save." % src)
    if _sha(src) != state["sha256"]:
        raise Refused("%s changed on disk after it was opened. Open it again, then save." % os.path.basename(src))
    asm = next((o for o in doc.RootObjects if o.TypeId == "Assembly::AssemblyObject"), None)
    if asm is None:
        raise Refused("The document has no assembly to save.")
    try:
        _check_solved(asm)
        unsolved = None
    except Refused as exc:
        unsolved = exc          # stops a changed assembly below; an unchanged one is saved as an exact copy
    try:
        values, limits, moves, aligns, depths, gears = plan(asm, state)
    except Refused as exc:
        raise unsolved or exc
    renames = component_renames(state, snapshot(asm))
    remove_mates, remove_components, _why = structure(state, _added(state, _unrenamed(state, snapshot(asm))))
    adds_c = component_adds(state, _added(state, _unrenamed(state, snapshot(asm))))
    subs = _sub_edits(state, path)          # all planned before anything is written
    extra = {}
    if remove_mates:
        extra["remove_mates"] = remove_mates
    if remove_components:
        extra["remove_components"] = remove_components
    states = component_states(state, _unrenamed(state, snapshot(asm)))
    if states:
        extra["states"] = states
    if renames:
        extra["renames"] = renames
    if adds_c:
        extra["add_components"] = {n: src for n, (src, _key) in adds_c.items()}
    if "add_mates" in writer.STRUCTURE:
        adds = additions(state, _unrenamed(state, snapshot(asm)))[0]
        if adds:
            extra["add_mates"] = adds
    # Only the 2024 layout (swVersion 17000) and older have been checked against SOLIDWORKS; a newer file (2025
    # writes 18000) is saved only when nothing in it changes (that save is a byte copy)
    newest = max([state.get("version") or 0] + [s_.get("version") or 0 for s_ in state.get("subs", {}).values()])
    changed = (values or limits or moves or aligns or depths or gears or extra or any(any(e) for _s, _t, e in subs))
    if unsolved and changed:
        raise unsolved
    if newest > CHECKED_VERSION and changed:
        raise Refused("This assembly was saved by a newer SOLIDWORKS (file version %d) than FreeCAD has been "
                      "checked against, so changes to it are not written yet. Save it as a FreeCAD file instead."
                      % newest)
    # Nothing reaches the target folder until every file is built and verified: the subassemblies and the top are
    # staged as temp files beside their targets, a name clash with another file is refused up front, the
    # unchanged references are copied, then the subassemblies and last the top replace their targets.
    for sub_src, target, _ in subs if guard else ():
        stamp = _target_stamp(target)
        if stamp is not None and stamp[-1] != _sha(sub_src):
            raise Refused("A different file named %s already exists. Choose another folder." % target)
        targets[target] = stamp
    installed = []
    refs = _reference_plan(src, path, [t for _s, t, _p in subs])
    staged = []
    try:
        sub_reports = []
        for sub_src, target, (sv, sl, sm, sa, sd, sg, sst) in subs:
            os.makedirs(os.path.dirname(target), exist_ok=True)
            try:
                tmp, sub_report = writer.stage(sub_src, target, mate_values=sv, limits=sl, moves=sm, aligns=sa,
                                               depths=sd, gears=sg, states=sst or None)
            except writer.WriteError as exc:
                raise Refused("subassembly %s: %s" % (os.path.basename(sub_src), exc))
            staged.append((tmp, target))
            sub_reports.append((target, sub_report))
        try:
            top_tmp, report = writer.stage(src, path, mate_values=values, limits=limits, moves=moves, aligns=aligns,
                                           depths=depths, gears=gears, **extra)
        except writer.WriteError as exc:
            raise Refused(str(exc))
        staged.append((top_tmp, path))
        if guard:
            copied = _copy_planned_review053(refs, state=state, destination=path,
                                             written=[target for _, target, _ in subs], targets=targets,
                                             installed=installed)
        else:
            copied = _copy_planned(refs)
        while staged:
            tmp, target = staged[0]
            if guard:
                _install_assembly(writer, tmp, target, targets[target])
            else:
                writer.publish(tmp, target)
            staged.pop(0)
            installed.append(target)
    except (OSError, Refused) as exc:
        if guard and installed:
            raise Refused("Assembly save incomplete. Files already saved: %s. %s"
                          % (", ".join(map(str, installed)), exc)) from exc
        raise
    finally:
        for tmp, _t in staged:
            writer.discard(tmp)
    for target, sub_report in sub_reports:
        msg("Saved subassembly %s: %d mate values, %d limits, %d flipped mates, %d moved components" % (
            os.path.basename(target), len(sub_report["mates"]), len(sub_report["limits"]),
            len(sub_report["aligns"]), len(sub_report["moves"])))
    report["subassemblies"] = [t for _s, t, _p in subs]
    msg("Saved %s: %d mate values, %d limits, %d flipped mates, %d moved components%s%s%s" % (
        os.path.basename(path), len(report["mates"]), len(report["limits"]), len(report["aligns"]), len(report["moves"]),
        ", %d mates deleted" % len(report.get("removed_mates") or ()) if report.get("removed_mates") else "",
        ", %d components hidden, shown, suppressed or resolved" % len({d[0] for d in report["states"]})
        if report.get("states") else "",
        ", %d referenced files copied beside it" % len(copied) if copied else ""))
    return report
