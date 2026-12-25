# SPDX-License-Identifier: LGPL-2.1-or-later
"""Opens a SolidWorks assembly (.sldasm) as a FreeWorks assembly.

The component tree and placements come from the file (sw2fc.assembly, no SolidWorks needed).
Each part used becomes a body in a hidden "Parts" folder of the assembly document, opened with
its feature tree when SolidWorks is installed (part.py); each component is an App::Link to that
body inside FreeCAD's Assembly object, named the SolidWorks way ("crank<1>"), placed where
SolidWorks has it. Editing a part's body changes every instance, as in SolidWorks.

Mates are read through the SolidWorks API when available. The standalone trial
also reads the measured origin-plane mate layout directly from the assembly.
"""
import os
import time

import FreeCAD as App

from . import doc_name, msg, params, warn
from . import native_datum_assembly
from . import part as partmod
from . import swapp
from . import review053
from .djb_import import _asm


def _placement(matrix):
    from . import djb_import
    return djb_import._placement(matrix)


def read_tree(path):
    return _asm.read_tree(path)


def resolve(leaves, path):
    from . import djb_import
    directory = os.path.dirname(os.path.abspath(path))
    siblings = {}
    other_leaves = []
    for component, matrix in leaves:
        stored = component.path
        relative = stored.replace("\\", "/")
        if (relative.startswith("./") and relative.count("/") == 1 and ":" not in relative
                and relative.lower().endswith(".sldprt")):
            candidate = os.path.join(directory, relative[2:])
            siblings[stored] = candidate if os.path.isfile(candidate) else None
        else:
            other_leaves.append((component, matrix))
    return {**djb_import._resolve_components(other_leaves, path), **siblings}


def _complex_bundle_siblings(root, leaves, path):
    """Bind the complete measured native kit to its adjacent companion files."""
    from pathlib import Path, PureWindowsPath
    from struct import error as StructError
    from . import native_mates

    components = [component for component, _matrix in leaves]
    names = {"FreeWorks-Mate-Fixed-R10", "FreeWorks-Complex-Component"}
    if (len(root.children) != 2 or len(components) != 2
            or {item.name for item in components} != names
            or any(item.children or item.instance != 1 for item in components)):
        return None, None
    stored = [PureWindowsPath(item.path) for item in components]
    if (stored[0].parent != stored[1].parent
            or any(member.name.casefold() != (item.name + ".sldprt").casefold()
                   for item, member in zip(components, stored, strict=True))):
        return None, None
    folder = Path(path).resolve().parent
    adjacent = [(folder / member.name).resolve() for member in stored]
    if any(candidate.parent != folder or not candidate.is_file() for candidate in adjacent):
        return None, None
    try:
        rows = native_mates.read_plane_mates(path)
    except (OSError, ValueError, StructError):
        return None, None
    owners = {name + "-1" for name in names}
    if (not rows or {(row.kind, row.plane) for row in rows} != {
            ("Coincident", "Right Plane"), ("Angle", "Front Plane")}
            or any(set(row.components) != owners for row in rows)):
        return None, None
    return {item.path: str(candidate) for item, candidate in zip(components, adjacent, strict=True)}, rows


def _nested_child_siblings(root, leaves, path):
    """Prefer local copies for the independently opened, verified nested child."""
    from pathlib import Path, PureWindowsPath
    from struct import error as StructError
    from xml.etree.ElementTree import ParseError
    from .native_nested_records import discover

    source = Path(path).resolve()
    names = {"FreeWorks-Mate-Fixed-R10", "FreeWorks-Mate-Moving-R12"}
    components = [item for item, _matrix in leaves]
    if (source.name.casefold() != "freeworks-nested-inner.sldasm"
            or len(root.children) != 2 or len(components) != 2
            or {item.name for item in components} != names
            or any(item.children or item.instance != 1 or item.config_name != "Default"
                   for item in components)):
        return None, None
    try:
        bundle = discover(source.with_name("FreeWorks-Nested-Carrier.SLDASM"))
    except (AttributeError, KeyError, OSError, ValueError, StructError, ParseError):
        return None, None
    if bundle.nested.leaf != source.name:
        return None, None
    expected = {entry.alias: entry.leaf for entry in (bundle.fixed, bundle.moving)}
    resolved = {}
    for item in components:
        leaf = PureWindowsPath(item.path).name
        if expected.get(f"{item.name}-{item.instance}") != leaf:
            return None, None
        candidate = source.with_name(leaf)
        if candidate.resolve() != candidate or not candidate.is_file():
            return None, None
        resolved[item.path] = str(candidate)
    return resolved, bundle.mates


def open_assembly(path, doc=None, read_tree_api=None, *, configuration=None):
    from . import openquiet
    with openquiet.window():    # openquiet r1: per-recompute look work runs once, after the open
        opened = _open_assembly(path, doc, read_tree_api, configuration=configuration)
    held = opened or doc
    if held is not None:
        from . import partedits
        partedits.remember(held)        # Save As names a part changed since then instead of leaving the change out
    return opened


def _open_assembly(path, doc=None, read_tree_api=None, *, configuration=None):
    if read_tree_api is not False:
        try:                    # the whole tree through SolidWorks: subassemblies, patterns, folders...
            from . import asmrt
            if asmrt.available():
                return asmrt.open_assembly(path, doc, read_tree_api)
        except Exception as exc:
            warn("assembly tree not read through the other CAD program (%s); opening its components only" % exc)
    return open_components(path, doc, read_tree_api, configuration=configuration)


def open_assembly_template(path, *, document=None, new_name=None):
    layout = native_datum_assembly.read_template(path)
    if document is None:
        label = new_name or os.path.splitext(os.path.basename(path))[0]
        document = App.newDocument(doc_name(label))
        document.Label = label
    source = None if new_name is not None else path
    return native_datum_assembly.open_into(_make_assembly(document, document.Label), source, layout)


def _unresolved_subassembly(root, path, resolved=None):
    # The parent may still have inline leaf geometry after a referenced assembly goes missing.
    from .sldasm import components
    header = None
    stamps = {}
    for item in root.children:
        if item.suppressed or item.doc_type == "PART":
            continue
        if item.doc_type != "ASSEMBLY" or not item.path or not item.children:
            return True
        local = components.resolve_file(item.path, path)
        if not local or not os.path.isfile(local):
            return True
        from .sldasm import container
        try:
            if header is None:
                header = container.read(path).get("Header2") or b""
            expected = components.reference_stamp(header, item.path)
            if expected and local not in stamps:
                stamps[local] = components.model_stamp(container.read(local).get("ModelStamps"))
            actual = stamps.get(local)
        except (OSError, ValueError):
            return True
        if expected and actual and expected != actual:
            warn("%s: subassembly file ID differs from the stored reference. Native assembly save disabled." % item.name)
            return True
        if resolved is not None:
            resolved.add((os.path.abspath(path), item.path, os.path.abspath(local)))
        if _unresolved_subassembly(item, local, resolved):
            return True
    return False


def open_components(path, doc=None, read_tree_api=None, *, configuration=None):
    copied = None
    if doc is None and read_tree_api is not False and not swapp.use_solidworks():
        from pathlib import Path
        from . import native_linear_assembly, native_named_assembly
        from .native_nested_copy_refs import component_tree, discover_copy
        from .native_nested_saved_refs import discover_saved

        source = Path(path).resolve()
        pattern = native_linear_assembly.try_open(source)
        if pattern is not None:
            return pattern
        measured = native_named_assembly.measured_layout(source)
        if measured is not None:
            return native_named_assembly.open_layout(source, measured, configuration=configuration)
        copied = discover_copy(source)
        if copied is None:
            copied = discover_saved(source)
    base = os.path.splitext(os.path.basename(path))[0]
    root = None
    try:
        root = component_tree(copied) if copied is not None else read_tree(path)
    except _asm.AssemblyError as exc:
        if doc is not None or str(exc) != "no component tree found in the assembly":
            raise
        layout = native_datum_assembly.read_layout(path)
        if layout is None:
            raise
    else:
        layout = native_datum_assembly.read_layout(path) if doc is None and not root.children else None
    created = doc is None
    if created:
        doc = App.newDocument(doc_name(base))
        doc.Label = base
    if layout is not None:
        return native_datum_assembly.open_into(_make_assembly(doc, base), path, layout)
    if (created and copied is None and read_tree_api is not False and not swapp.use_solidworks()
            and params().GetBool("NativeAssemblyTree", True)):
        from .sldasm import fcbridge
        if fcbridge.handles(path, root):
            try:            # the whole tree without the other CAD program: mates, grounding, subassemblies
                return fcbridge.open_native(path, doc, read_tree_api)
            except Exception as exc:
                warn("assembly tree not read from the file (%s); opening its components only" % exc)
                App.closeDocument(doc.Name)
                doc = App.newDocument(doc_name(base))
                doc.Label = base
    if created:
        from . import native_nested_assembly
        if copied is not None or native_nested_assembly.has_subassembly(root):
            try:
                return native_nested_assembly.open_tree(doc, root, path, read_tree_api, copied=copied)
            except Exception:
                App.closeDocument(doc.Name)
                raise
    leaves = [(c, m) for c, m in root.walk() if c.doc_type == "PART"]
    files, cached_rows = (None, None)
    concentric = None
    mixed = None
    restored_mates = None
    nested_child = False
    if created and read_tree_api is not False and not swapp.use_solidworks():
        files, cached_rows = _complex_bundle_siblings(root, leaves, path)
        if files is None:
            files, cached_rows = _nested_child_siblings(root, leaves, path)
            nested_child = files is not None
        if files is None and params().GetBool("ReadMates", True):
            from . import native_assembly_mate_restore, native_concentric_mates, native_mixed_mate_records

            try:
                restored_mates = native_assembly_mate_restore.read(path, root)
            except ValueError as exc:
                warn("mates not read: %s" % exc)
            try:
                if restored_mates is None:
                    mixed, files = native_mixed_mate_records.read_bundle(path, root, leaves)
            except ValueError:
                App.closeDocument(doc.Name)
                raise
            try:
                if mixed is None and restored_mates is None:
                    concentric, files = native_concentric_mates.read_bundle(path, root, leaves)
            except ValueError as exc:
                warn("mates not read: %s" % exc)
    if files is None:
        if restored_mates:
            from .native_nested_assembly import _resolve_local
            files = _resolve_local(resolve, leaves, path)
        else:
            files = resolve(leaves, path)

    asm = _make_assembly(doc, base)
    folder = doc.addObject("App::DocumentObjectGroup", "Parts")
    folder.Label = "Parts"
    bodies = {}                 # (local file, configuration) -> body
    trees = {}
    guard = review053.on("assemblies")
    checked_slots, rejected_slots = {}, set()
    for comp, _m in leaves:
        local = files.get(comp.path)
        if (guard and local and not swapp.use_solidworks()
                and not _slot_agrees(checked_slots, local, comp.config_name, comp.config_id)):
            rejected_slots.add(id(comp))
            from .sldasm import fcbridge
            fcbridge.note_dropped(doc, "%s: configuration %r cannot be verified in slot %s" %
                                  (comp.name, comp.config_name, comp.config_id))
            continue
        key = (local, _wanted_configuration(comp, restored_mates))
        if not local or key in bodies:
            continue
        try:
            body, how = _configured_part_body(doc, local, read_tree_api, key[1], comp.name)
        except Exception as exc:
            warn("component %s: %s" % (comp.name, exc))
            bodies[key] = None
            continue
        _label_configuration(body, local, key[1], bodies)
        folder.addObject(body)
        body.Visibility = False
        bodies[key] = body
        trees[key] = how

    placed = missing = 0
    first = True
    links = {}                  # SolidWorks component name ("crank-1") -> link
    for comp, matrix in leaves:
        if id(comp) in rejected_slots:
            missing += 1
            continue
        body = bodies.get((files.get(comp.path), _wanted_configuration(comp, restored_mates)))
        if body is None:
            missing += 1
            continue
        link = asm.newObject("App::Link", "Component")
        link.LinkedObject = body
        link.Label = "%s<%d>" % (comp.name, comp.instance)
        link.Placement = _placement(matrix)
        if comp.hidden:
            link.Visibility = False
        if nested_child or restored_mates:
            native_nested_assembly._set_configuration(link, comp)
        links["%s-%d" % (comp.name, comp.instance)] = link
        if first:
            _fix(asm, link)
            first = False
        placed += 1
    if guard:
        from .sldasm import fcbridge
        subfiles = set()
        if missing or _unresolved_subassembly(root, path, subfiles):
            fcbridge.mark_incomplete(doc)
        else:
            fcbridge.remember_component_files(doc, path, files, subfiles)
        fcbridge.report_dropped(doc, missing)
    meta = dict(doc.Meta)
    meta.update({"FreeWorksSource": os.path.abspath(path), "FreeWorksSourceKind": "sldasm"})
    doc.Meta = meta
    doc.recompute()
    mated = ""
    native_rows = None
    if links and read_tree_api is not False and params().GetBool("ReadMates", True):
        try:
            if swapp.use_solidworks():
                from . import mates
                made, total, notes = mates.read(asm, links, path)
            elif restored_mates:
                rows, fixed = restored_mates
                made, notes = native_assembly_mate_restore.restore(asm, tuple(links.values()), rows, fixed=fixed)
                total = len(rows)
                if created and made == total == 1:
                    from . import native_grid_assembly

                    native_grid_assembly.remember(doc, asm, path, rows, root)
                elif created and made == total == 2:
                    from . import native_bore_assembly

                    native_bore_assembly.remember(doc, asm, path, rows, fixed)
            elif mixed is not None:
                from . import native_mixed_mate_assembly

                made, total, notes = native_mixed_mate_assembly.restore(doc, asm, path, links, mixed), 2, []
            elif concentric is not None:
                made, total, notes = native_concentric_mates.make(asm, links, concentric), 1, []
                if created:
                    from . import native_concentric_assembly

                    native_concentric_assembly.remember(doc, path, links, concentric)
            else:
                from . import native_mates
                native_rows = cached_rows if cached_rows is not None else native_mates.read_plane_mates(path)
                total = len(native_rows) if native_rows else 0
                made = native_mates.make_plane_mates(asm, links, native_rows) if total else 0
                notes = []
            mated = ", %d of %d mates" % (made, total) if total else ""
            for note in notes:
                warn(note)
        except Exception as exc:
            if mixed is not None:
                App.closeDocument(doc.Name)
                raise
            warn("mates not read: %s" % exc)
    if created and native_rows:
        from . import native_complex_assembly

        native_complex_assembly.restore(doc, path, native_rows)
    with_tree = sum(1 for h in trees.values() if h == "tree")
    msg("%s: %d components placed, %d parts (%d with their feature tree)%s%s" % (
        base, placed, len([b for b in bodies.values() if b]), with_tree, mated,
        ", %d left out (part file missing or unreadable, see above)" % missing if missing else ""))
    return doc


def _slot_agrees(cache, path, name, number):
    """Check known configuration names and slots before reusing a body."""
    if not name or number is None:
        return True
    from .native_named_configuration_records import active_part_scope
    key = (path, name)
    if key not in cache:
        try:
            scope = active_part_scope(path, name)
            cache[key] = scope[0] if scope else None
        except (OSError, ValueError):
            cache[key] = False
    slot = cache[key]
    # Legacy single Default configurations can carry nonzero reference IDs.
    return slot is not False and (slot is None or str(number) == str(slot))


def _wanted_configuration(comp, restored_mates=None):
    """The part configuration an assembly component uses: the measured configuration id where the
    mate restore read it, else the configuration name stored with the component (None: the part's own)."""
    if restored_mates:
        return comp.config_id
    name = getattr(comp, "config_name", None)
    return name or None


def _configured_part_body(doc, path, read_tree_api, configuration, component="", notes=None):
    """_part_body for the configuration the assembly asks for. When that configuration cannot be read
    from the part file (no such name, or its solid was not saved), the part opens in its saved active
    configuration, with a note, as it did before configurations were honoured. With review053 assemblies on and
    no SOLIDWORKS, the component is left out instead, so a native save stays blocked."""
    if configuration is None:
        return _part_body(doc, path, read_tree_api)
    before = set(o.Name for o in doc.Objects)
    try:
        return _part_body(doc, path, read_tree_api, configuration=configuration)
    except Exception as exc:
        for name in [o.Name for o in doc.Objects if o.Name not in before]:
            try:
                doc.removeObject(name)
            except Exception:
                pass
        if review053.on("assemblies") and not swapp.use_solidworks():
            raise ValueError("configuration %s of %s unavailable (%s)" % (
                configuration, os.path.basename(path), exc)) from exc
        note = ("%s: configuration %s of %s not read (%s); opened its saved configuration" % (
            component or "component", configuration, os.path.basename(path), exc))
        (notes.append if notes is not None else warn)(note)
        return _part_body(doc, path, read_tree_api)


def _label_configuration(body, path, configuration, bodies):
    """Name a second configuration of the same part file after its configuration, as SolidWorks'
    tree shows "pin (SHORT)"."""
    if body is None or configuration is None:
        return
    if any(k[0] == path and k[1] != configuration and v is not None for k, v in bodies.items()):
        body.Label = "%s (%s)" % (os.path.splitext(os.path.basename(path))[0], configuration)


def _cached_open_part(doc, path, read_tree_api, configuration):
    """partcache r1: a part already rebuilt for an earlier assembly open (same bytes, same code, same FreeCAD) is
    merged from the cache; otherwise it is rebuilt and stored. Returns (new objects or None, how)."""
    from . import partcache
    k = parts = None
    if partcache.enabled():
        try:
            k, parts = partcache.key(path, configuration, read_tree_api)
            partcache._trace("key %s %s" % (k[:12], path))
            hit = partcache.load(doc, k)
            if hit is not None:
                partcache.replay(doc, path, k, hit[0])
                doc.recompute()
                _merged_bodies(doc, hit[0])
                partmod.attach_views(hit[0])
                return hit
        except Exception as exc:
            App.Console.PrintLog("FreeCAD files: part cache not used for %s (%s)\n" % (os.path.basename(path), exc))
            partcache._trace("not used %s: %r" % (os.path.basename(path), exc))
            k = None
    if k is None:
        _doc, how = partmod.open_part(path, doc, read_tree_api, configuration=configuration, assembly_context=True)
        return None, how
    before = set(o.Name for o in doc.Objects)
    t0 = time.monotonic()
    with partcache.watch_budget() as budget, partcache.watch_side_effects(doc) as effects:
        _doc, how = partmod.open_part(path, doc, read_tree_api, configuration=configuration, assembly_context=True)
    new = [o for o in doc.Objects if o.Name not in before]
    partcache.store(new, k, parts, how, budget, effects, seconds=time.monotonic() - t0)
    return new, how


def _merged_bodies(doc, objs):
    """What a rebuilt Body gets from FreeWorks when it is made (the Material row), which a merge skips because
    the document is importing."""
    if not any(o.TypeId == "PartDesign::Body" for o in objs):
        return
    try:
        from PySide import QtCore
        from swstyle import material
        from . import partcache
        name = doc.Name

        def first_body():
            # as material's observer does for a Body made while no panel is up: the document's Material row
            # (made once), then every body takes its material
            d = App.listDocuments().get(name)
            if d is None:
                return
            obj = material.row(d)
            if obj is None:
                obj = material._quiet_make(d)
            material._to_bodies(d, obj)
            partcache._trace("material row %s: %s" % (name, material.row(d) is not None))
        QtCore.QTimer.singleShot(0, first_body)
    except Exception as exc:
        App.Console.PrintLog("FreeCAD files: material row not scheduled (%s)\n" % exc)


def _part_body(doc, path, read_tree_api, *, configuration=None):
    """Opens a part file into doc and returns its single body (several solids: a Part holding
    them)."""
    before = set(o.Name for o in doc.Objects)
    new, how = _cached_open_part(doc, path, read_tree_api, configuration)
    if new is None:
        new = [o for o in doc.Objects if o.Name not in before]
    bodies = [o for o in new if o.TypeId == "PartDesign::Body"]
    name = os.path.splitext(os.path.basename(path))[0]
    # not the shape a body starts from: without a window nothing hides it, and it would count twice
    loose = [o for o in new if _loose_shape(o) and not set(o.InListRecursive) & set(bodies)]
    if len(bodies) == 1 and not loose:
        bodies[0].Label = name
        partmod.mark_source_body(bodies[0], path)   # Save As can hand back the file itself while unchanged
        return bodies[0], how
    holder = doc.addObject("App::Part", "Part")
    holder.Label = name
    for b in bodies + loose:
        holder.addObject(b)
    return holder, how


def _loose_shape(o):
    """A shape of the part outside any body: a part with solids and surfaces comes in as one object for each."""
    return (o.isDerivedFrom("Part::Feature") and not o.isDerivedFrom("Part::Part2DObject")
            and not o.isDerivedFrom("PartDesign::Body") and o.Visibility and bool(o.Shape.Faces)
            and o.getParentGeoFeatureGroup() is None and o.getParentGroup() is None)


def _make_assembly(doc, label):
    try:
        from swstyle import asmcore             # FreeWorks' own assemblies, when present
        asm = asmcore.make_assembly(doc)
    except Exception:
        asm = doc.addObject("Assembly::AssemblyObject", "Assembly")
        asm.Type = "Assembly"
        group = asm.newObject("Assembly::JointGroup", "Joints")
        group.Label = "Mates"
    asm.Label = label
    return asm


def _fix(asm, link):
    try:
        from swstyle import asmcore
        asmcore.fix(asm, link)
    except Exception:
        try:
            if not App.GuiUp:
                raise ImportError("no GUI")
            import UtilsAssembly  # noqa: F401  (Assembly workbench loaded)
            import CommandCreateJoint
            CommandCreateJoint.createGroundedJoint(link)
        except Exception:
            try:                    # without the GUI: the same grounded joint, no view provider
                import JointObject
                group = next(o for o in asm.Group if o.TypeId == "Assembly::JointGroup")
                ground = group.newObject("App::FeaturePython", "GroundedJoint")
                JointObject.GroundedJoint(ground, link)
            except Exception as exc:
                warn("first component not fixed: %s" % exc)
