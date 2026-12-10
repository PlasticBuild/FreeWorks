# SPDX-License-Identifier: LGPL-2.1-or-later
"""Write the measured post-Save3 renamed assembly with adjacent relative bindings."""

from collections import Counter
from hashlib import sha256
from math import degrees, isclose
from pathlib import Path, PureWindowsPath
from tempfile import TemporaryDirectory

from . import native_nested_angle_records as angle_records
from . import native_nested_copy_paths as paths
from . import native_nested_copy_save as copy_save
from . import native_nested_pose_records as pose_records
from . import native_nested_saved_refs as saved
from .native_nested_portability import archive_codec


MATES = saved.mates.MATES_STREAM
HEADER_STREAMS = (saved.records.HEADER, saved.copy.HEADER_COPY)
require = saved.copy.require
matches = saved.records.matches


def _counted_aliases(payload):
    """Map the measured eight CString slots to the existing typed angle codec."""
    source = saved.mates._references(payload)
    require(len(source) == 4, "The saved mate does not have four counted datum references")
    title = PureWindowsPath(saved.CHILD).stem
    tokens = []
    for (plane, alias, old_title), recognized in zip(
            source, (angle_records.FIXED, angle_records.MOVER) * 2, strict=True):
        old, new = f"{alias}@{old_title}", f"{recognized}@{title}"
        tokens.extend((saved._wide(f"{prefix}{old}"), saved._wide(f"{prefix}{new}"))
                      for prefix in ("", f"{plane}@"))
    return tuple(tokens)


def _substitute(payload, replacements):
    count = Counter(old for old, _ in replacements)
    require(all(payload.count(old) == quantity for old, quantity in count.items()),
            "Unexpected counted saved mate alias inventory")
    end = 0
    pieces = []
    for old, new in replacements:
        start = payload.find(old, end)
        require(start >= end, "The saved mate aliases are out of their typed record order")
        pieces.extend((payload[end:start], new))
        end = start + len(old)
    return b"".join((*pieces, payload[end:]))


def _relative_headers(streams, owner, expected):
    rows, _, paths_before, _ = saved._assembly(streams, owner, expected)
    destinations = {leaf: PureWindowsPath(leaf) for leaf in expected}
    edits = {key: paths._replace_header(streams[key], rows, destinations) for key in HEADER_STREAMS}
    after = (*map(PureWindowsPath, expected), paths_before[owner])
    require(all(saved.copy._model_header_paths(data, allow_relative_dependencies=True) == after
                for data in edits.values()), "The written saved assembly has different typed path roles")
    return edits


def assembly_replacements(streams, bundle, owner, angle, depth):
    """Return the exact measured assembly edit streams for the saved physical owner."""
    child = owner == saved.CHILD
    expected = (saved.FIXED, saved.MOVING) if child else (saved.FIXED, saved.CHILD)
    rows, _, _, _ = saved._assembly(streams, owner, expected)
    before_theta = copy_save._angle(bundle)
    rotated = not matches((before_theta,), (angle,))
    resized = not matches((bundle.moving_dimensions[1],), (depth,))
    if not (rotated or resized):
        return _relative_headers(streams, owner, expected)

    prepared = streams
    if child:
        raw = streams[MATES]
        decoded, _ = saved._saved_mates(raw, rows)
        require(decoded == bundle.mates, "The saved source changed its original child mate identities")
        alias = _counted_aliases(raw)
        reverse = tuple((new, old) for old, new in alias)
        normalized = _substitute(raw, alias)
        require(_substitute(normalized, reverse) == raw, "The saved child mate aliases failed exact normalization")
        prepared = {**streams, MATES: normalized}

    changes = pose_records.occurrence_replacements(prepared, bundle, owner, angle, depth, copied=True)
    if child and rotated:
        changes[MATES] = _substitute(changes[MATES], reverse)

    # The XML and configuration roles are already updated. Relocate the two
    # dependency fields in each independently saved header after updating bounds.
    changed = {**streams, **changes}
    changes.update(_relative_headers(changed, owner, expected))
    return changes


def _verify_staged(path, staged, original, angle, depth):
    new_root = saved.discover_saved(staged / path.name)
    new_child = saved.discover_saved(staged / saved.CHILD)
    require(new_root is not None and new_child is not None and new_root.child_alias == original.child_alias
            and new_root.logical_owner == original.logical_owner and new_child.logical_owner == saved.CHILD
            and new_root.mate_ids == new_child.mate_ids == original.mate_ids
            and len(new_root.pins) == 4 and len(new_child.pins) == 3,
            "The written native saved bundle lost its typed component or mate identity")
    before, after = map(copy_save._motion_bundle, (original, new_root))
    for old, new in zip((before.direct, before.nested, before.fixed, before.moving),
                        (after.direct, after.nested, after.fixed, after.moving), strict=True):
        require((old.alias, old.leaf, old.identifier) == (new.alias, new.leaf, new.identifier),
                "The written native saved bundle changed an occurrence ID or alias")
    require(matches((copy_save._angle(new_root), copy_save._angle(new_child)), (angle, angle))
            and matches(after.moving.pose, pose_records.pose_at(angle, .025))
            and matches(after.nested.pose, before.nested.pose)
            and matches(after.moving_dimensions, (before.moving_dimensions[0], depth), 1e-9)
            and matches(after.fixed_dimensions, before.fixed_dimensions, 1e-9)
            and new_root.pins[staged / saved.FIXED] == before.pins[saved.FIXED],
            "The written native saved bundle failed pose, angle or Pad readback")


def save_bundle(layout, target, angle, depth, *, verify_moving=None):
    """Publish a four-file same-leaf replacement from an authenticated native return."""
    require(isinstance(layout, saved.SavedLayout) and layout.child_alias,
            "Open the native saved carrier to save the complete bundle")
    require(30 <= angle <= 45 and 10 <= depth <= 35,
            "The child angle must be 30 to 45 degrees and its Pad depth 10 to 35 mm")
    target = Path(target).resolve()
    copy_save._check_destination(layout, target)
    original = saved.discover_saved(layout.source)
    require(original is not None and original.pins == layout.pins,
            "A native saved assembly source changed after Open")
    paths_before = {file.name: file for file in original.pins}
    originals = {leaf: file.read_bytes() for leaf, file in paths_before.items()}
    require(all(sha256(data).hexdigest() == original.pins[paths_before[leaf]] for leaf, data in originals.items()),
            "The native saved assembly source changed while reading")
    motion = copy_save._motion_bundle(original)
    codec = archive_codec()
    outputs = dict(originals)
    for leaf in (saved.CARRIER, saved.CHILD):
        archive = codec["parse_archive"](originals[leaf])
        streams = {name: record.expanded for name, record in archive.streams.items()}
        changes = assembly_replacements(streams, motion, leaf, angle, depth)
        outputs[leaf] = copy_save._rewrite(archive, codec, changes)

    previous_depth = motion.moving_dimensions[1]
    if not isclose(previous_depth, depth, abs_tol=1e-12, rel_tol=0.):
        from .native_nested_copy_pad import rewrite_moving_depth

        outputs[saved.MOVING] = rewrite_moving_depth(originals[saved.MOVING], previous_depth, depth)

    with TemporaryDirectory(prefix="fw-saved-assembly-", dir=target.parent.parent) as temporary:
        package = Path(temporary) / "bundle"
        package.mkdir()
        for leaf, data in outputs.items():
            (package / leaf).write_bytes(data)
        _verify_staged(target, package, original, angle, depth)
        if verify_moving is not None:
            require(verify_moving(package / saved.MOVING),
                    "The native saved moving part differs from the edited FreeCAD solid")
        require(not target.parent.exists() and all(paths_before[leaf].read_bytes() == data
                                                   for leaf, data in originals.items()),
                "The saved assembly source or destination changed before publication")
        package.rename(target.parent)
