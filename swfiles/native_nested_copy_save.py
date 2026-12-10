# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save the measured renamed carrier with editable mates and adjacent parts."""

from hashlib import sha256
import json
from math import degrees, isclose
from pathlib import Path
from tempfile import TemporaryDirectory

from . import native_nested_layout
from .native_counterbore_write_records import tools
from .native_nested_copy_paths import relocate_copy_streams
from .native_nested_copy_refs import discover_copy
from .native_nested_pose_records import occurrence_replacements, pose_at
from .native_nested_records import Bundle, matches, require


MARKER = "FreeWorksCopyDocumentOwner"
SAVED_MARKER = "FreeWorksNativeSavedAssemblyOwner"
SOURCE_PINS = "FreeWorksCopyDocumentPins"


def pin_stamp(layout):
    return json.dumps({path.name: pin for path, pin in layout.pins.items()}, sort_keys=True)


def _angle(layout):
    angle, = [degrees(mate.value_si) for mate in layout.mates if mate.kind == "Angle"]
    return angle


def _dimensions(bound):
    _, _, bottom, radius, _, top = bound.logical.bounds
    require(matches((bottom,), (0.,)), "Expected the linked Pad to start from its sketch plane")
    return radius * 1000, top * 1000


def _motion_bundle(layout):
    direct, nested = layout.children
    fixed, moving = nested.children
    pins = {layout.logical_owner: layout.pins[layout.source]}
    pins.update({bound.logical.leaf: layout.pins[bound.physical] for bound in (nested, fixed, moving)})
    return Bundle(layout.source, direct.logical, nested.logical, fixed.logical, moving.logical,
                  layout.mates, _dimensions(fixed), _dimensions(moving), pins)


def _rewrite(archive, codec, edits):
    changed = {name: data for name, data in edits.items() if data != archive.streams[name].expanded}
    if not changed:
        return archive.data
    result = codec["rewrite_archive"](archive, changed, relocate=True)
    checked = codec["parse_archive"](result)
    require(tuple(checked.streams) == tuple(archive.streams)
            and all(row.expanded == changed.get(name, archive.streams[name].expanded)
                    for name, row in checked.streams.items()), "The renamed assembly archive failed readback")
    for name in archive.streams.keys() - changed.keys():
        original, written = archive.streams[name], checked.streams[name]
        require(archive.data[original.local:original.end] == result[written.local:written.end],
                f"The renamed assembly writer changed the original packed stream {name}")
    return result


def _check_destination(layout, target):
    require(target.name == layout.source.name and target.parent.parent.is_dir() and not target.parent.exists(),
            f"Keep the carrier filename {layout.source.name} and choose a new bundle folder")


def save_bundle(layout, target, angle, depth, *, verify_moving=None):
    """Publish four authenticated native files, using their existing physical leaf names."""
    require(layout is not None and layout.child_alias, "Open the renamed carrier to save the complete bundle")
    require(30 <= angle <= 45 and 10 <= depth <= 35,
            "The child mate must be 30° to 45° and its Pad depth 10 to 35 mm")
    _check_destination(layout, target)
    _, nested = layout.children
    fixed, moving = nested.children
    originals = {path: path.read_bytes() for path in layout.pins}
    require(all(sha256(data).hexdigest() == layout.pins[path] for path, data in originals.items()),
            "The renamed assembly source changed during Save As")
    motion = _motion_bundle(layout)
    previous_angle, previous_depth = _angle(layout), motion.moving_dimensions[1]
    rotated = not matches((previous_angle,), (angle,))
    resized = not matches((previous_depth,), (depth,))
    codec, _ = tools()
    paths = layout.source, nested.physical
    logical = layout.logical_owner, nested.logical.leaf
    archives = [codec["parse_archive"](originals[path]) for path in paths]
    streams = [{name: row.expanded for name, row in archive.streams.items()} for archive in archives]
    edits = [occurrence_replacements(data, motion, owner, angle, depth, copied=True) if rotated or resized else {}
             for data, owner in zip(streams, logical, strict=True)]
    posed = [{**data, **changes} for data, changes in zip(streams, edits, strict=True)]
    relative = relocate_copy_streams(*posed)
    outputs = {path.name: data for path, data in originals.items()}
    for path, archive, changes, references in zip(paths, archives, edits, relative, strict=True):
        outputs[path.name] = _rewrite(archive, codec, {**changes, **references})
    if resized:
        from .native_nested_copy_pad import rewrite_moving_depth

        outputs[moving.physical.name] = rewrite_moving_depth(originals[moving.physical], previous_depth, depth)

    with TemporaryDirectory(prefix="fw-copied-assembly-", dir=target.parent.parent) as temporary:
        package = Path(temporary) / "bundle"
        package.mkdir()
        for name, data in outputs.items():
            (package / name).write_bytes(data)
        result = discover_copy(package / layout.source.name)
        inner = discover_copy(package / nested.physical.name)
        require(result is not None and inner is not None
                and result.logical_owner == layout.logical_owner
                and result.mate_ids == inner.mate_ids == layout.mate_ids
                and len(result.pins) == 4 and len(inner.pins) == 3
                and result.pins[package / fixed.physical.name] == layout.pins[fixed.physical],
                "The renamed native bundle failed occurrence and dependency readback")
        current = _motion_bundle(result)
        expected_pose = pose_at(angle, .025) if rotated else motion.moving.pose
        require(matches((_angle(result), _angle(inner)), (angle, angle))
                and matches(current.moving.pose, expected_pose)
                and matches(current.nested.pose, motion.nested.pose)
                and matches(current.moving_dimensions, (motion.moving_dimensions[0], depth), 1e-9)
                and matches(current.fixed_dimensions, motion.fixed_dimensions, 1e-9),
                "The renamed native bundle failed driving dimension and position readback")
        for after, before in zip((current.direct, current.nested, current.fixed, current.moving),
                                 (motion.direct, motion.nested, motion.fixed, motion.moving), strict=True):
            require((after.alias, after.identifier, after.leaf) == (before.alias, before.identifier, before.leaf),
                    "A renamed occurrence lost its native instance identity")
        if verify_moving is not None:
            require(verify_moving(package / moving.physical.name),
                    "The native moving part differs from the edited FreeCAD solid")
        require(not target.parent.exists() and all(path.read_bytes() == data for path, data in originals.items()),
                "A renamed source or destination changed before Save As publication")
        package.rename(target.parent)


def write(doc, target, dimensions, same_solid):
    from swstyle import asmcore

    source = Path(doc.Meta["FreeWorksSource"]).resolve()
    if SAVED_MARKER in doc.Meta:
        from .native_nested_saved_refs import discover_saved
        from .native_nested_saved_write import save_bundle as publish

        layout = discover_saved(source)
        owner = doc.Meta[SAVED_MARKER]
    else:
        layout = discover_copy(source)
        publish = save_bundle
        owner = doc.Meta[MARKER]
    require(layout is not None and layout.child_alias
            and layout.logical_owner == owner, "Open the renamed carrier to save the complete bundle")
    require(doc.Meta.get(SOURCE_PINS) == pin_stamp(layout),
            "A renamed native source changed after Open. Reopen the original bundle before saving")
    motion = _motion_bundle(layout)
    direct_role, nested_role = layout.children
    fixed_role, moving_role = nested_role.children
    top = asmcore.assembly_of(doc)
    direct, inner, fixed, moving = native_nested_layout._components(
        top, motion, check_moving_pose=False, part_paths=(fixed_role.physical, moving_role.physical))
    nested, = [link for link in asmcore.components(top) if link.TypeId == "Assembly::AssemblyLink"]
    for link, bound in zip((direct, nested, fixed, moving),
                           (direct_role, nested_role, fixed_role, moving_role), strict=True):
        require(link.FwNativeOccurrenceId == bound.logical.identifier
                and link.FwNativeOccurrenceAlias == bound.logical.alias
                and Path(link.FwNativeComponentSource).resolve() == bound.physical,
                "Keep the original logical and physical component bindings")
    angle = native_nested_layout._check_mates(top, direct, inner, fixed, moving, motion, native_ids=layout.mate_ids)
    expected_pose = motion.moving.pose if isclose(_angle(layout), angle, abs_tol=1e-9, rel_tol=0) else pose_at(angle, .025)
    require(native_nested_layout._same_pose(moving, expected_pose),
            "Solve the child angle at the original 25 mm offset before saving")
    require(matches(dimensions(fixed.LinkedObject), motion.fixed_dimensions, 1e-9)
            and same_solid(fixed.LinkedObject, fixed_role.physical), "Keep the original shared fixed part")
    radius, depth = dimensions(moving.LinkedObject)
    require(isclose(radius, motion.moving_dimensions[0], abs_tol=1e-9, rel_tol=0),
            "Keep the original moving sketch radius for this native edit")
    publish(layout, target, angle, depth, verify_moving=lambda path: same_solid(moving.LinkedObject, path))
