# SPDX-License-Identifier: LGPL-2.1-or-later
"""Rebuild the inlined occurrence hierarchy of a native SOLIDWORKS assembly."""

import os
from hashlib import file_digest
from pathlib import Path, PureWindowsPath

from . import msg, params, warn
from . import native_mates
from . import review053


def has_subassembly(root):
    return any(row.doc_type == "ASSEMBLY" and row.children and not row.suppressed for row in root.children)


def _set_configuration(link, occurrence):
    if occurrence.config_name is None:
        return
    link.addProperty("App::PropertyString", "FwNativeConfiguration", "Source file",
                     "Referenced configuration in the saved SOLIDWORKS assembly")
    link.FwNativeConfiguration = occurrence.config_name
    link.setEditorMode("FwNativeConfiguration", 1)


def _component(parent, occurrence, target):
    from .assembly import _placement

    nested = occurrence.doc_type == "ASSEMBLY"
    link = parent.newObject("Assembly::AssemblyLink" if nested else "App::Link", "Component")
    link.LinkedObject = target
    if nested:
        link.Rigid = True
    link.Label = f"{occurrence.name}<{occurrence.instance}>"
    link.Placement = _placement(occurrence.matrix)
    link.Visibility = not occurrence.hidden
    _set_configuration(link, occurrence)
    if (bound := getattr(occurrence, "native_binding", None)) is not None:
        link.Label = f"{bound.physical.stem}<{occurrence.instance}>"
        for kind, name, value in (
            ("App::PropertyInteger", "FwNativeOccurrenceId", bound.logical.identifier),
            ("App::PropertyString", "FwNativeOccurrenceAlias", bound.logical.alias),
            ("App::PropertyFile", "FwNativeComponentSource", str(bound.physical)),
        ):
            link.addProperty(kind, name, "Source file", "Qualified native CopyDocument component binding")
            setattr(link, name, value)
            link.setEditorMode(name, 1)
    return link


def _resolve_local(resolve, leaves, path):
    """Prefer this bundle's siblings to references back into another copy."""
    directory = Path(path).resolve().parent
    siblings = {}
    for file in directory.iterdir():
        if file.suffix.casefold()==".sldprt" and file.is_file():
            siblings.setdefault(file.name.casefold(),[]).append(file)
    found = {}
    unresolved = []
    for entry in leaves:
        occurrence,_matrix = entry
        leaf = PureWindowsPath(occurrence.path).name
        choices = siblings.get(leaf.casefold(),[])
        exact = next((file for file in choices if file.name==leaf),None)
        choice = exact or (choices[0] if len(choices)==1 else None)
        if choice is None:
            unresolved.append(entry)
        else:
            found[occurrence.path] = str(choice)
    return {**resolve(unresolved, path), **found} if unresolved else found


def _verify_copied_sources(copied):
    for path, expected in copied.pins.items():
        with path.open("rb") as source:
            if file_digest(source, "sha256").hexdigest() != expected:
                raise ValueError(f"The renamed CopyDocument bundle changed while opening {path.name}")


def _restore_copied_mates(top, links, definitions, copied):
    from swstyle import asmcore
    from .assembly import _fix

    if copied.child_alias is None:
        assembly = top
    else:
        assembly, links = definitions[copied.child_alias]
        _fix(assembly, next(iter(links.values())))
        assembly.Document.recompute()
    if native_mates.make_plane_mates(assembly, links, copied.mates) != len(copied.mates):
        raise ValueError("The renamed child lost a verified native mate")
    joints = {joint.Label: joint for joint in asmcore.joint_group(assembly).Group}
    for name, identity in copied.mate_ids.items():
        joint = joints[name]
        joint.addProperty("App::PropertyInteger", "FwNativeMateId", "Source file", "Native mate identity")
        joint.FwNativeMateId = identity
        joint.setEditorMode("FwNativeMateId", 1)


def _occurrence_rows(rows):
    return [(row.name, row.instance, row.doc_type, PureWindowsPath(row.path).name.casefold(),
             row.config_name, row.config_id, row.matrix, row.suppressed, row.hidden) for row in rows]


def _restore_mixed_mates(top, links, root, path, subassemblies, adapter):
    from . import native_assembly_mate_records as records
    from . import native_assembly_mate_restore as runtime

    path = Path(path).resolve()
    scopes = [(top, links, root, path)]
    for subassembly, local_links, occurrence in subassemblies:
        child = path.with_name(PureWindowsPath(occurrence.path).name)
        if child.name.casefold() not in records.PROFILES:
            continue
        try:
            local = adapter.read_tree(str(child))
            if _occurrence_rows(local.children) != _occurrence_rows(occurrence.children):
                raise ValueError("The adjacent subassembly differs from its inlined occurrences")
            scopes.append((subassembly, local_links, local, child))
        except (OSError, ValueError) as error:
            warn(f"{child.name}: mates not read: {error}")
    top_handled = False
    made = total = 0
    for assembly, components, tree, source in reversed(scopes):
        if source.name.casefold() not in records.PROFILES:
            continue
        try:
            roster = runtime.read(source, tree)
            if roster is None:
                continue
            mates, fixed = roster
            top_handled |= assembly == top
            restored, notes = runtime.restore(assembly, tuple(components.values()), mates, fixed=fixed)
            made += restored
            total += len(mates)
            for note in notes:
                warn(f"{source.name}: {note}")
        except (OSError, ValueError) as error:
            warn(f"{source.name}: mates not read: {error}")
    return top_handled, made, total


def open_tree(doc, root, path, read_tree_api, *, copied=None, pin_source=True, read_mates=None):
    from . import assembly as adapter
    from . import native_nested_layout

    top = adapter._make_assembly(doc, doc.Label)
    parts = doc.addObject("App::DocumentObjectGroup", "Parts")
    definitions = doc.addObject("App::DocumentObjectGroup", "Subassemblies")
    leaves = [(child, matrix) for child, matrix in root.walk() if child.doc_type == "PART"]
    if copied is None:
        found = _resolve_local(adapter.resolve, leaves, path)
    else:
        _verify_copied_sources(copied)
        found = {child.path: child.path for child, _matrix in leaves}
    bodies = {}
    nested_definitions = {}
    guard = review053.on("assemblies")
    checked_slots = {}
    subassemblies = []
    hierarchy_count = 0
    placed = 0
    missing = 0

    def fill(assembly, components):
        nonlocal hierarchy_count, placed, missing
        links = {}
        for occurrence in components:
            if occurrence.suppressed:
                continue
            name = f"{occurrence.name}-{occurrence.instance}"
            if occurrence.doc_type == "ASSEMBLY" and occurrence.children:
                sub = doc.addObject("Assembly::AssemblyObject", "SubAssembly")
                sub.Type = "Assembly"
                sub.Label = Path(occurrence.path).stem if copied is not None else occurrence.name
                sub.newObject("Assembly::JointGroup", "Joints").Label = "Mates"
                definitions.addObject(sub)
                sub_links = fill(sub, occurrence.children)
                if copied is not None:
                    nested_definitions[name] = (sub, sub_links)
                else:
                    subassemblies.append((sub, sub_links, occurrence))
                links[name] = _component(assembly, occurrence, sub)
                sub.Visibility = False
                hierarchy_count += 1
                continue
            if occurrence.doc_type != "PART":
                missing += 1
                continue
            local = found.get(occurrence.path)
            if local is None:
                missing += 1
                continue
            config = occurrence.config_id
            if guard and copied is None:
                # review053: zero in the inline tree can accompany a named configuration.
                # Match the flat reader for that case and keep distinct names apart.
                if not adapter._slot_agrees(checked_slots, local, occurrence.config_name, config):
                    from .sldasm import fcbridge
                    fcbridge.note_dropped(doc, f"{name}: configuration {occurrence.config_name!r} "
                                               f"cannot be verified in slot {config}")
                    missing += 1
                    continue
                if not config and occurrence.config_name:
                    config = occurrence.config_name
            key = (os.path.normcase(os.path.realpath(local)), config)
            if key not in bodies:
                try:
                    result = adapter._part_body(doc, local, read_tree_api, configuration=config)
                except Exception as exc:
                    warn(f"{occurrence.name}: {exc}")
                    result = None
                if result is not None:
                    body, _mode = result
                    parts.addObject(body)
                    body.Visibility = False
                bodies[key] = result
            result = bodies[key]
            if result is None:
                missing += 1
                continue
            links[name] = _component(assembly, occurrence, result[0])
            placed += 1
        return links

    links = fill(top, root.children)
    if copied is not None:
        _verify_copied_sources(copied)
        if missing or len(bodies) != 2 or any(not result or result[1] != "tree" for result in bodies.values()):
            raise ValueError("The renamed native component feature trees did not reconstruct")
    unresolved = False
    if guard:
        from .sldasm import fcbridge
        subfiles = set()
        unresolved = copied is None and adapter._unresolved_subassembly(root, path, subfiles)
        if missing or unresolved:
            fcbridge.mark_incomplete(doc)
        elif copied is None:
            fcbridge.remember_component_files(doc, path, found, subfiles)
        fcbridge.report_dropped(doc, missing)
    doc.Meta = {**dict(doc.Meta), "FreeWorksSource":os.path.abspath(path), "FreeWorksSourceKind":"sldasm"}
    if copied is not None:
        from .native_nested_copy_save import MARKER, SAVED_MARKER, SOURCE_PINS, pin_stamp

        marker = MARKER if getattr(copied, "supports_copy_save", True) else SAVED_MARKER
        doc.Meta = {**dict(doc.Meta), marker: copied.logical_owner, SOURCE_PINS: pin_stamp(copied)}
    doc.recompute()
    if links:
        adapter._fix(top, next(iter(links.values())))
    made = total = 0
    if read_mates is None:
        read_mates = params().GetBool("ReadMates", True)
    if links and not unresolved and read_tree_api is not False and read_mates:
        if copied is not None:
            _restore_copied_mates(top, links, nested_definitions, copied)
        else:
            native_nested_layout.restore(doc,top,path)
            handled, made, total = _restore_mixed_mates(top, links, root, path, subassemblies, adapter)
            if not handled:
                try:
                    mates = native_mates.read_plane_mates(path)
                    if mates:
                        native_mates.make_plane_mates(top, links, mates)
                except Exception as exc:
                    warn(f"mates not read: {exc}")
    trees = sum(result[1] == "tree" for result in bodies.values() if result is not None)
    skipped = f", {missing} unresolved components" if missing else ""
    mates = f", {made} of {total} mates" if total else ""
    msg(f"{doc.Label}: {hierarchy_count} subassembly occurrences, {placed} part occurrences, "
        f"{trees} editable part configurations{mates}{skipped}")
    doc.recompute()
    if pin_source and made == total == 21:
        from . import native_ujoint_bundle

        try:
            native_ujoint_bundle.remember(doc, path)
        except (OSError, ValueError) as exc:
            warn(f"{doc.Label}: native bundle source unavailable: {exc}")
    return doc
