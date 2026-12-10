# SPDX-License-Identifier: LGPL-2.1-or-later
"""Write an editable grid part beside its native two-part concentric assembly."""

from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path, PureWindowsPath

from swstyle import asmcore

from . import native_assembly_mate_records, native_assembly_mate_restore, native_linear_grid_save
from .native_complex_assembly_records import TREE, bindings, near, require
from .native_mates import MATES_STREAM
from .sldtree.container import read_streams


MARKER = "FreeWorksNativeGridAssembly"


def original_bundle(assembly, directory, mate):
    links = asmcore.components(assembly)
    require(len(links) == 2 and {link.Label for link in links} == {row.component_path[0] for row in mate.references},
            "The assembly needs both original component occurrences")
    members = []
    for operand in mate.references:
        link, = (item for item in links if item.Label == operand.component_path[0])
        body = link.LinkedObject
        path = Path(body.FwSourceFile).resolve(strict=True)
        require(path.parent == directory and path.name.casefold() == PureWindowsPath(operand.part).name.casefold(),
                "The assembly needs the original adjacent parts")
        members.append((body, path))
    return links, members


def grid_member(members):
    (grid, path), = ((body, path) for body, path in members if body.Tip.Label == "Mirror-Pin")
    data = path.read_bytes()
    archive, _ = native_linear_grid_save.tools()
    streams = archive["parse_archive"](data).streams
    _, stored = native_linear_grid_save.read_drivers(streams[native_linear_grid_save.HISTORY].expanded)
    require(native_linear_grid_save.read_format(path) == 17000, "Expected a 2024 native grid member")
    return grid, path, data, stored


def mate_identity(row):
    # Relocating component paths shifts record offsets inside the archive.
    refs = tuple(replace(ref, geometry_offset=0, persistent=replace(ref.persistent, offset=0))
                 for ref in row.references)
    return replace(row, references=refs)


def _qualified_mate(assembly, mate):
    joint, = asmcore.mates(assembly)
    require(getattr(joint, "FwNativeMateId", None) == mate.native_id and not joint.Suppressed
            and all(ref and ref[1] and all(sub.startswith("Face") for sub in ref[1])
                    for ref in (joint.Reference1, joint.Reference2)) and asmcore.satisfied(joint),
            "The original concentric mate must be satisfied")
    return joint


def _support_state(joint):
    """Fingerprint the native support while allowing FreeCAD's face alias to change."""
    data = json.loads(getattr(joint, native_assembly_mate_restore.SUPPORT))
    for item in data:
        if "grid" in item:
            item.pop("sub")
    return sha256(json.dumps(data, sort_keys=True).encode("utf-8")).hexdigest()


def _model(doc, moving, joint, axis_layout, tracked_support=False, *, restored=False, editable_stock=False):
    editable = {moving.Name: {"Placement", "LinkPlacement"},
                joint.Name: {"Placement1", "Placement2"}} if axis_layout else None
    if axis_layout and any("grid" in row for row in json.loads(getattr(joint, native_assembly_mate_restore.SUPPORT))):
        # A seam change remaps the FreeCAD face even when its visible index stays the same.
        # Save As verifies both live references against the selected native cell and its pin.
        editable[joint.Name].add("Reference1")
        if tracked_support:
            editable[joint.Name].add(native_assembly_mate_restore.SUPPORT)
    # The GUI adds its unassigned Material row after the assembly opens.
    # Any actual material assignment remains part of the saved-model check.
    material = doc.getObject("Material")
    placeholder = (getattr(getattr(material, "Proxy", None), "Type", None) == "SWStyle::Material"
                   and not (material.MaterialName or material.MaterialUUID or material.Density))
    return native_linear_grid_save.live_model(doc, reindexed_cap=True, additional_editable=editable, restored=restored,
                                             omitted_objects=(material.Name,) if placeholder else (),
                                             editable_stock=editable_stock)


def _pattern_cell(grid, operand):
    centers = grid.centers()
    cells = [cell for cell, center in centers.items() if cell != (0, 0) and all(
        near(a, b) for a, b in zip(center, operand.point_m[:2], strict=True))]
    require(len(cells) == 1, "The native concentric mate must select one patterned cylinder")
    return cells[0]


def _bind_grid(joint, stock, operand, source_grid):
    """Keep the original row and column with the recovered cylindrical support."""
    pattern, = (feature for feature in stock.LinkedObject.Group
                if feature.TypeId == "PartDesign::LinearPattern" and feature.Label == native_linear_grid_save.PATTERN_NAME)
    data = json.loads(getattr(joint, native_assembly_mate_restore.SUPPORT))
    binding, = (item for item in data if item["root"] == stock.Name)
    binding["grid"] = {"pattern": pattern.Name, "cell": _pattern_cell(source_grid, operand)}
    setattr(joint, native_assembly_mate_restore.SUPPORT, json.dumps(data, sort_keys=True))


def bound_grid_point(stock, binding):
    """Evaluate the selected notch at the live pattern spacing."""
    model = stock.LinkedObject
    spec = binding["grid"]
    pattern = model.Document.getObject(spec["pattern"])
    require(pattern in model.Group and pattern.TypeId == "PartDesign::LinearPattern"
            and pattern.Mode == pattern.Mode2 == "Spacing",
            "The original mate pattern directions must stay in place")
    grid = native_linear_grid_save.Grid(
        (pattern.Occurrences, pattern.Occurrences2), (pattern.Offset.Value / 1000, pattern.Offset2.Value / 1000),
        0., native_linear_grid_save.forward_direction(pattern))
    cell = tuple(spec["cell"])
    centers = grid.centers()
    require(cell in centers, "The original mated pattern cell no longer intersects the plate")
    x, y = centers[cell]
    return (x * 1000, y * 1000, binding["point"][2])


def _axis_edit(assembly, links, streams, mate, old_grid, grid):
    """Resolve the original pattern cell and qualify the pin's solved translation."""
    from FreeCAD import Vector
    from .assembly import _placement
    from .sw2fc.assembly import parse_transform

    stock, pin = mate.references
    stock_link, moving = (next(link for link in links if link.Label == operand.component_path[0])
                          for operand in mate.references)
    _, _, refs = bindings(streams[TREE])
    require(stock_link.Placement.isIdentity() and set(asmcore.grounded(assembly)) == {stock_link},
            "The native grid must stay fixed at the assembly origin")
    cell = _pattern_cell(old_grid, stock)
    centers = grid.centers()
    require(cell in centers, "The original mated pattern cell must remain in the plate")
    xy = centers[cell]
    expected = _placement(parse_transform(refs["25"].attrib["swTransform"]))
    require(near(expected.Base.x / 1000, stock.point_m[0])
            and near(expected.Base.y / 1000, stock.point_m[1])
            and near(pin.point_m[0], stock.point_m[0]) and near(pin.point_m[1], stock.point_m[1])
            and (moving.Placement.Base - Vector(xy[0] * 1000, xy[1] * 1000, expected.Base.z)).Length < 1e-7
            and moving.Placement.Rotation.isSame(expected.Rotation, 1e-9),
            "The pin must follow its original cylinder along the plate without changing height or rotation")
    if all(near(a, b) for a, b in zip(xy, stock.point_m[:2], strict=True)):
        return mate, None
    edited = tuple(replace(operand, point_m=(
        *(old if near(old, new) else new for old, new in zip(operand.point_m[:2], xy, strict=True)),
        operand.point_m[2])) for operand in mate.references)
    return replace(mate, references=edited), xy


def remember(doc, assembly, path, rows, root):
    try:
        source = Path(path).resolve(strict=True)
        mate, = rows
        require(mate.kind == "Concentric" and not mate.suppressed, "Expected one active concentric mate")
        links, members = original_bundle(assembly, source.parent, mate)
        _, _, _, stored = grid_member(members)
        original = source.read_bytes()
        from .native_concentric_assembly import _portable
        from .native_grid_assembly_axis import supports

        _, streams = read_streams(_portable(original, source.name))
        relative_mate, = native_assembly_mate_records.decode_single_concentric(streams[MATES_STREAM], root)
        axis_layout = supports(streams, relative_mate)
        moving = next(link for link in links if link.Label == mate.references[1].component_path[0])
        joint = _qualified_mate(assembly, mate)
        if axis_layout:
            stock, = (link for link in links if link != moving)
            _bind_grid(joint, stock, mate.references[0], stored)
        model, active = _model(doc, moving, joint, axis_layout, tracked_support=axis_layout, restored=True,
                               editable_stock=axis_layout)
        require(active.matches(stored), "The native grid member differs from its editable tree")
        state = {"source": sha256(original).hexdigest(), "model": model, "model_version": 3 if axis_layout else 2,
                 "axis_layout": axis_layout,
                 "members": {member.name: sha256(member.read_bytes()).hexdigest() for _, member in members}}
        if axis_layout:
            state["support"] = _support_state(joint)
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        return
    doc.Meta = {**doc.Meta, MARKER: json.dumps(state, sort_keys=True)}


def write(doc, target, published):
    from .assembly import read_tree
    from .native_concentric_assembly import _portable
    from .native_export import _same_solid

    stamp = json.loads(doc.Meta[MARKER])
    source = Path(doc.Meta["FreeWorksSource"]).resolve(strict=True)
    require(published.name.casefold() == source.name.casefold() and published.parent.resolve() != source.parent,
            "Save the native grid assembly under its original name in a new directory")
    original = source.read_bytes()
    require(sha256(original).hexdigest() == stamp["source"], "The original assembly changed after Open")
    root = read_tree(str(source))
    _, streams = read_streams(original)
    mate, = native_assembly_mate_records.decode_single_concentric(streams[MATES_STREAM], root)
    assembly = asmcore.assembly_of(doc)
    links, members = original_bundle(assembly, source.parent, mate)
    snapshots = {member: member.read_bytes() for _, member in members}
    require({member.name: sha256(data).hexdigest() for member, data in snapshots.items()} == stamp["members"],
            "An original member changed after Open")

    moving = next(link for link in links if link.Label == mate.references[1].component_path[0])
    joint = _qualified_mate(assembly, mate)
    axis_layout = stamp.get("axis_layout", False)
    support = stamp.get("support")
    require(support is None or _support_state(joint) == support, "The original patterned mate support changed")
    version = stamp.get("model_version")
    model, active = _model(doc, moving, joint, axis_layout, tracked_support=support is not None,
                           restored=version in (2, 3), editable_stock=axis_layout and version == 3)
    require(model == stamp["model"], "Keep the original pattern and mirror, stock layout, and companion part")

    grid, grid_path, data, old_grid = grid_member(members)
    expected_mate, xy = _axis_edit(assembly, links, streams, mate, old_grid, active) if axis_layout else (mate, None)
    native = [native_assembly_mate_restore.reference(links, row) for row in expected_mate.references]
    require(all(ref[0] == owner and tuple(ref[1]) == (face, face)
                for ref, (owner, face) in zip((joint.Reference1, joint.Reference2), native, strict=True)),
            "The edit must keep the mate on its original physical cylinders")

    require(snapshots[grid_path] == data, "The grid member changed during the assembly save")
    native_linear_grid_save.write_member(grid, data, target.with_name(grid_path.name), active)
    (other, companion), = ((body, path) for body, path in members if body != grid)
    require(_same_solid(other, companion), "The second part must match its original native solid")
    target.with_name(companion.name).write_bytes(snapshots[companion])
    portable = _portable(original, published.name)
    sizes = ((old_grid.plate_size, active.plate_size)
             if any(not near(a, b) for a, b in zip(old_grid.plate_size, active.plate_size)) else None)
    require(sizes is None or (axis_layout and version == 3), "Reopen the native assembly to edit its stock dimensions")
    if xy is not None or sizes is not None:
        from . import native_grid_assembly_axis

        _, relative = read_streams(portable)
        relative_mate, = native_assembly_mate_records.decode_single_concentric(relative[MATES_STREAM], root)
        portable = native_grid_assembly_axis.rewrite(portable, relative_mate, xy, stock_sizes=sizes)
    target.write_bytes(portable)
    saved_root = read_tree(str(target))
    _, saved = read_streams(target.read_bytes())
    written, = native_assembly_mate_records.decode_single_concentric(saved[MATES_STREAM], saved_root)
    require(mate_identity(written) == mate_identity(expected_mate)
            and native_assembly_mate_restore.flat_grounding(saved, saved_root)
            == native_assembly_mate_restore.flat_grounding(streams, root), "The staged assembly changed the native mate")
    require(source.read_bytes() == original and all(path.read_bytes() == content for path, content in snapshots.items()),
            "An original file changed during native assembly Save As")
