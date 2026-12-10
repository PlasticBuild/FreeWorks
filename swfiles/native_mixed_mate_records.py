# SPDX-License-Identifier: LGPL-2.1-or-later
"""Typed Concentric and axial Distance records for two editable cylindrical pads."""

from dataclasses import dataclass
from math import isclose, isfinite
from pathlib import Path, PureWindowsPath
import re
from struct import error as StructError, pack_into, unpack_from
from xml.etree.ElementTree import ParseError

from .native_concentric_mates import (
    ConcentricMate, CylinderReference, _COMPONENT, _part_owner, _STRING, _wide,
)
from .native_mates import MATES_STREAM, PlaneMate
from .sldtree.archive import read_classes, read_names, read_scalars
from .sldtree.container import read_streams


_CLASSES = (
    "moMateConcentric", "moCylinderRef_w", "moCompRefCylinder_c", "moFacetedData_c",
    "moRefCylinder_c", "moCompFace_c", "moChainComponent_c", "moReferenceChain_c",
    "moExtFeatureList_c", "moFaceRef_c", "moFromSktEntSurfIdRep_c", "moFR_c", "moExtObject_c",
    "moEndFaceSurfIdRep_c", "moMateDistanceDim_c", "moPlaneRef_w", "moAbsoluteRefPlnData_c",
    "moDisplayDistanceDim_c", "moFeatureDimHandle_c", "ParallelPlaneDistanceDim_c",
    "moLengthParameter_c", "moFavoriteHandle_c",
)
_MATE_FRAME = bytes.fromhex("0001000000000040")
_OPERANDS = bytes.fromhex("01000100000200000000000000")
_CYLINDER_END = b"\0" * 16 + b"\xff\xfe\xff\0" * 2 + b"\0" * 4 + b"\xff" * 4


@dataclass(frozen=True)
class MixedMateList:
    concentric: ConcentricMate
    distance: PlaneMate
    distance_id: int
    dimension_id: int
    heights_m: tuple[float, float]
    owner_paths: tuple[tuple[int, int], tuple[int, int]]
    distance_offsets: tuple[int, int]
    pose_offsets: tuple[int, ...]
    reverse_distance_offsets: tuple[int, ...]
    moving_top_offsets: tuple[int, ...]
    moving_height_offset: int


def _require(condition):
    if not condition:
        raise ValueError("Unsupported native Concentric and Distance mate records")


def _near(first, second):
    return isclose(first, second, rel_tol=1e-12, abs_tol=1e-12)


def _class_end(offset, name):
    return offset + 6 + len(name)


def _mate_frame(payload, row, class_offset, name):
    _require(_class_end(class_offset, name) == row.offset)
    _, end = _wide(payload, row.offset + 2)
    _require(payload.startswith(_MATE_FRAME, end)
             and payload.startswith(_OPERANDS, end + 163))
    return end


def _bound_name(payload, start, text):
    value, end = _wide(payload, start)
    _require(value == text)
    return end


def _cylinder(payload, instance_end, path_offset, face_offset, index):
    # First operand declares the classes. The second uses the aliases in the same list.
    representation = face_offset + 38
    producer_alias = 0x80C3
    if index:
        _require(payload[face_offset - 2:face_offset] == b"\xc1\x80"
                 and unpack_from("<5H", payload, representation) == (producer_alias, 0, 0x80C5, 0x80C7, 0x800D))
    kind, zero, face_kind, size, selector, ns1, ns2 = unpack_from("<5I2Q", payload, face_offset)
    _require((kind, zero, face_kind, size) == (1, 0, 5, 512) and selector > 0
             and ns1 == ns2 == 0x54B249AD2594C37D)

    path, path_end = _wide(payload, path_offset)
    title, title_end = _wide(payload, path_end + 2)
    part = PureWindowsPath(path)
    _require(payload[path_end:path_end + 2] == b"\x0d\x80" and part.suffix.casefold() == ".sldprt"
             and part.stem.casefold() == title.casefold() and payload[title_end] == 2)
    owner_kind, created = unpack_from("<HI", payload, title_end + 1)
    _require(owner_kind == 0 and created > 0)
    config_end = _bound_name(payload, title_end + 37, "Default")
    tail_delta = 0 if index else 24
    producer = unpack_from("<II", payload, config_end + 16)
    _require(all(producer) and all(unpack_from("<II", payload, config_end + tail_delta + at) == producer
                                   for at in (36, 62)))

    geometry = instance_end + (359 if index else 378)
    tail = config_end + 262 + tail_delta
    vector = payload[geometry:geometry + 56]
    _require(payload[geometry - 14:geometry] == b"\4" + b"\0" * 13
             and vector == payload[geometry + 148:geometry + 204] == payload[tail:tail + 56])
    x, y, z, axis_x, axis_y, axis_z, radius = unpack_from("<7d", vector)
    height, = unpack_from("<d", payload, tail - 24)
    _require((x, y, axis_x, axis_y, axis_z) == (0, 0, 0, 0, -1)
             and all(isfinite(value) and value > 0 for value in (z, radius, height))
             and unpack_from("<H3d", payload, tail + 56) == (1, axis_x, axis_y, axis_z))
    return ((part, created, producer, selector, (x, y, z), (axis_x, axis_y, axis_z), radius),
            config_end, (path_offset, path_end), height, (geometry + 16, geometry + 164, tail + 16))


def _read(payload, declarations):
    _require(payload[:6] == b"\xa7\x00\x00\x00\x02\x00"
             and tuple(name for _, name in declarations) == _CLASSES
             and declarations[0][0] == 6)
    classes = {name: offset for offset, name in declarations}
    names = read_names(payload)
    concentric, distance = (row for row in names if row.object_id is not None)
    _require(concentric.object_id != distance.object_id and concentric.value != distance.value)
    concentric_end = _mate_frame(payload, concentric, classes["moMateConcentric"], "moMateConcentric")
    distance_end = _mate_frame(payload, distance, classes["moMateDistanceDim_c"], "moMateDistanceDim_c")
    _require(classes["moCylinderRef_w"] == concentric_end + 176
             and classes["moCompRefCylinder_c"] == concentric_end + 197
             and classes["moPlaneRef_w"] == distance_end + 176)

    prefix_end = classes["moMateDistanceDim_c"]
    first_ref, second_ref = (match.end() - len(_STRING) for match in
                            re.finditer(re.escape(_COMPONENT + _STRING), payload[:prefix_end]))
    first_alias, first_end = _wide(payload, first_ref)
    second_alias, second_end = _wide(payload, second_ref)
    fixed, fixed_sep, title = first_alias.partition("@")
    mover, mover_sep, second_title = second_alias.partition("@")
    _require(fixed_sep and mover_sep and title and title == second_title and "@" not in title
             and fixed and mover and fixed.casefold() != mover.casefold()
             and classes["moRefCylinder_c"] == first_end + 58
             and payload[second_end + 58:second_end + 60] == b"\xb1\x80")

    first_face = _class_end(classes["moFaceRef_c"], "moFaceRef_c")
    first_path = _class_end(classes["moExtObject_c"], "moExtObject_c") + 2
    _require(classes["moFromSktEntSurfIdRep_c"] == first_face + 38
             and payload[first_path - 2:first_path] == b"\x0d\x80")
    fixed_data, fixed_config, fixed_path, fixed_height, fixed_top = _cylinder(payload, first_end, first_path, first_face, 0)
    _require(classes["moEndFaceSurfIdRep_c"] == fixed_config + 28)
    second_path = fixed_config + 535
    moving_data, moving_config, moving_path, moving_height, moving_top = _cylinder(
        payload, second_end, second_path, second_path - 48, 1)
    _require(payload[moving_top[-1] + 66:prefix_end] == _CYLINDER_END
             and _near(fixed_data[4][2], fixed_height) and fixed_data[0] != moving_data[0])

    fixed_plane_start = classes["moPlaneRef_w"] + 89
    fixed_plane_owner = _bound_name(payload, fixed_plane_start, first_alias)
    fixed_plane = _bound_name(payload, fixed_plane_owner + 46, "Front Plane@" + first_alias)
    _require(classes["moAbsoluteRefPlnData_c"] == fixed_plane + 313)
    moving_plane_start = fixed_plane + 765
    moving_plane_owner = _bound_name(payload, moving_plane_start, second_alias)
    moving_plane = _bound_name(payload, moving_plane_owner + 46, "Front Plane@" + second_alias)
    _require(all(payload[start - 14:start] == bytes.fromhex("ffff020000000000000001000000")
                 and payload[plane + 12:plane + 14] == b"\x8d\x80"
                 for start, plane in ((fixed_plane_start, fixed_plane), (moving_plane_start, moving_plane))))
    display = classes["moDisplayDistanceDim_c"]
    parameter = classes["moLengthParameter_c"]
    _require(display == moving_plane + 1440 and classes["moFeatureDimHandle_c"] == display + 580
             and classes["ParallelPlaneDistanceDim_c"] == display + 713 and parameter == display + 749)
    scalar, = read_scalars(payload, names)
    _require(any(row.value == "D1" and row.offset == scalar.name_offset == _class_end(parameter, "moLengthParameter_c")
                 for row in names) and scalar.offset == parameter + 57 and scalar.object_id > 0)
    _require(scalar.object_id not in (concentric.object_id, distance.object_id)
             and classes["moFavoriteHandle_c"] == scalar.offset + 595
             and len(payload) == classes["moFavoriteHandle_c"] + 476)

    drive = scalar.offset
    drive_offsets = (drive, drive + 583)
    pose_offsets = (second_end + 25, moving_config + 133, moving_config + 169, moving_plane_owner + 25,
                    *(moving_plane + relative for relative in (331, 572, 1181, 1217, 1326)), drive + 47, drive + 559)
    reverse_offsets = (moving_plane + 1375, drive + 228, drive + 389, drive + 413)
    pose_z, = unpack_from("<d", payload, pose_offsets[0])
    _require(isfinite(scalar.value) and scalar.value > 0 and _near(pose_z, scalar.value)
             and all(unpack_from("<d", payload, at)[0] == scalar.value for at in drive_offsets)
             and all(_near(unpack_from("<d", payload, at)[0], pose_z) for at in pose_offsets)
             and all(_near(unpack_from("<d", payload, at)[0], -pose_z) for at in reverse_offsets)
             and _near(moving_data[4][2], pose_z + moving_height))
    for end, z in ((first_end, 0.), (fixed_plane_owner, 0.), (second_end, pose_z), (moving_plane_owner, pose_z)):
        _require(unpack_from("<4d", payload, end + 9) == (0., 0., z, 1.))

    references = []
    for component, data in ((fixed, fixed_data), (mover, moving_data)):
        part, created, producer, selector, point, axis, radius = data
        _require(component.rpartition("-")[0].casefold() == part.stem.casefold())
        references.append(CylinderReference(component, title, part, created, "Boss-Extrude1", producer,
                                            selector, point, axis, radius))
    return MixedMateList(ConcentricMate(concentric.value, concentric.object_id, tuple(references)),
                         PlaneMate(distance.value, "Distance", "Front Plane", (fixed, mover), scalar.value),
                         distance.object_id, scalar.object_id, (fixed_height, moving_height), (fixed_path, moving_path),
                         drive_offsets, pose_offsets, reverse_offsets, moving_top, moving_top[-1] - 40)


def decode(payload):
    """Return the two fully qualified native mates, or None for other layouts."""
    try:
        return _read(payload, read_classes(payload))
    except (IndexError, KeyError, TypeError, ValueError, StructError):
        return None


def _part_dimensions(path, ref, height):
    _part_owner(path, ref)
    _, streams = read_streams(path.read_bytes())
    history = streams["Contents/Config-0-ResolvedFeatures"]
    names = read_names(history)
    sketch, = (row for row in names if row.value == "Sketch1" and row.object_id is not None)
    boss, = (row for row in names if row.value == ref.producer_name and row.object_id == ref.producer[0])
    radius, depth = read_scalars(history, names)
    _require(sketch.offset < radius.offset < boss.offset < depth.offset
             and _near(radius.value, ref.radius) and _near(depth.value, height))


def read_bundle(path, root, leaves):
    """Bind both mate rows to the exact adjacent part owners and component poses."""
    if len(leaves) != 2 or len(root.children) != 2 or root.config_name != "Default":
        return None, None
    path = Path(path)
    _, streams = read_streams(path.read_bytes())
    payload = streams.get(MATES_STREAM, b"")
    state = decode(payload)
    if state is None:
        return None, None

    try:
        _require(not any(re.match(r"Contents/Config-(?!0(?:-|$))\d+(?:-|$)", name) for name in streams))
        components = {f"{component.name}-{component.instance}": (component, matrix) for component, matrix in leaves}
        siblings = tuple(path.parent.iterdir())
        files = {}
        for index, (ref, height) in enumerate(zip(state.concentric.references, state.heights_m, strict=True)):
            component, matrix = components[ref.component]
            recorded = PureWindowsPath(component.path)
            _require(root.name.casefold() == ref.assembly.casefold() == path.stem.casefold()
                     and component.config_name == "Default" and not component.hidden and not component.suppressed
                     and (recorded == ref.part or recorded.name.casefold() == ref.part.name.casefold()
                          and (not recorded.parent.parts or not ref.part.parent.parts)))
            local, = (sibling for sibling in siblings if sibling.name.casefold() == ref.part.name.casefold()
                      and sibling.is_file() and not sibling.is_symlink())
            _part_dimensions(local, ref, height)
            z = state.distance.value_m if index else 0.
            expected = ((1., 0., 0., 0.), (0., 1., 0., 0.), (0., 0., 1., z), (0., 0., 0., 1.))
            _require(all(_near(a, b) for row, expected_row in zip(matrix, expected, strict=True)
                         for a, b in zip(row, expected_row, strict=True)))
            files[component.path] = str(local)
        _require(len(files) == 2)
    except (KeyError, OSError, TypeError, ValueError, StructError, ParseError) as error:
        raise ValueError("The native mixed mates need their original adjacent cylindrical parts and poses") from error
    return state, files


def rewrite_mates(payload, next_distance_m, moving_height_m, *, next_moving_height_m=None):
    """Update the driver, solved pose copies and the moved cylinder's world pick."""
    source = decode(payload)
    _require(source is not None and isfinite(next_distance_m) and next_distance_m > 0
             and _near(moving_height_m, source.heights_m[1]))
    height = source.heights_m[1] if next_moving_height_m is None else next_moving_height_m
    _require(isfinite(height) and height > 0.)
    moved = next_distance_m != source.distance.value_m
    resized = height != source.heights_m[1]
    if not moved and not resized:
        return payload
    updated = bytearray(payload)
    changes = [(source.moving_top_offsets, next_distance_m + height)]
    if moved:
        changes.extend(((source.distance_offsets, next_distance_m), (source.pose_offsets, next_distance_m),
                        (source.reverse_distance_offsets, -next_distance_m)))
    if resized:
        changes.append(((source.moving_height_offset,), height))
    for offsets, value in changes:
        for offset in offsets:
            pack_into("<d", updated, offset, value)
    result = bytes(updated)
    check = decode(result)
    _require(check is not None and check.distance.value_m == next_distance_m and check.heights_m[1] == height)
    return result
