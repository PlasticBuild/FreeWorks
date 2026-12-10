# SPDX-License-Identifier: LGPL-2.1-or-later
"""Generate the document, component and fit records for an axial two-cylinder assembly."""

from dataclasses import replace
from functools import lru_cache
from math import isfinite
from pathlib import Path, PureWindowsPath
from runpy import run_path
from struct import pack, pack_into, unpack_from

from .native_complex_assembly_records import CONFIG, HEADER, HISTORY, MANAGER, near, record_bounds, require, wide, write_box


ASSEMBLY_CREATED = 1795860289
ASSEMBLY_STAMP = 106
TRANSFORM_STAMP = 102
PART_CREATED = 1795852175
MATE_NAMES = ("FreeWorks-Pad-Walls-Concentric", "FreeWorks-Front-Plane-Distance")
FIXED_RADIUS = .010
MOVING_RADIUS = .012
FIXED_DEPTH = .015


@lru_cache(maxsize=1)
def _writers():
    path = (Path(__file__).with_name("native_trial") / "cylinder_core/assembly-native-core"
            / "linked-writer/write-linked-assembly.py")
    return run_path(str(path))


def _part_records(parts):
    if parts is None:
        return ((PART_CREATED, 148), (PART_CREATED, 148))
    fixed, moving = parts
    return tuple((part.created, part.model_revision + 14) for part in (fixed, moving))


def _local_box(radius, depth):
    return (-radius, -radius, 0., radius, radius, depth)


def _config(writers, assembly, fixed, moving, distance, fixed_box, mover_box, parts, bounds):
    writer = writers["CONFIG"]
    revision = replace(writer["RESAVE_30"], fixed_display_epoch=3814342688, fixed_last_saved=parts[0][1],
                       fixed_reference_revision=ASSEMBLY_CREATED + 1, fixed_generation=105,
                       moving_display_epoch=3814342672, moving_last_saved=parts[1][1],
                       moving_transform_revision=TRANSFORM_STAMP, moving_reference_revision=ASSEMBLY_CREATED + 1,
                       moving_generation=105, document_revision=ASSEMBLY_STAMP)
    generated = writer["make"](assembly.stem, str(assembly), fixed.stem, moving.stem, 0.,
                               revision=revision, moving_depth=mover_box[5])
    full_pose = pack("<13d", 1, 0, 0, 0, 1, 0, 0, -0., 1, 0, 0, .025, 1)
    require(generated.count(full_pose) == 1, "The generated moving reference has no unique pose")
    pose = generated.index(full_pose)
    section_end = unpack_from("<I", generated, 18)[0] + 22
    width = len(full_pose) - 32
    data = bytearray(generated[:pose] + pack("<4d", 0., 0., distance, 1.) + generated[pose + len(full_pose):])
    section_end -= width
    pack_into("<I", data, 18, section_end - 22)
    require(unpack_from("<I", data, section_end)[0] == len(data) - section_end - 4
            and data[pose - 1] == 1 and unpack_from("<I", data, pose + 152)[0] == TRANSFORM_STAMP,
            "The generated compact moving reference changed")
    data[pose - 1] = 0
    # Every linked component record retains its own local box in addition to the assembly fit.
    pack_into("<10d", data, pose + 34, *record_bounds(mover_box))
    owner = wide(str(assembly))
    require(data.count(owner) == 1 and data.index(owner) + len(owner) < pose,
            "The generated configuration has no unique moving cylinder owner")
    # The grounded occurrence's active configuration has the fresh default revision.
    fixed_reference = pack("<IBH", 0x1869, 0, 0x800d) + wide(fixed.stem + "-1")
    require(data.count(fixed_reference) == 1, "The generated configuration has no unique fixed cylinder owner")
    fixed_at = data.index(fixed_reference)
    data[fixed_at] = 101
    fixed_owner = writer["TAG"]("moReference_c") + pack("<H", 0x8006) + wide(fixed.stem + "-1")
    require(data.count(fixed_owner) == 1, "The grounded component has no unique native bounds owner")
    fixed_bounds_at = data.index(fixed_owner) + len(fixed_owner) + 179
    write_box(data, fixed_bounds_at, record_bounds(_local_box(FIXED_RADIUS, FIXED_DEPTH)),
              record_bounds(fixed_box), "fixed component")
    for offset in (165, 84):
        pack_into("<10d", data, section_end - offset, *bounds)
    return bytes(data)


def _header(writers, assembly, fixed, moving, parts, bounds, labels, author):
    writer = writers["HEADER"]
    out = writer["ARCHIVE"]()
    snapshot = ASSEMBLY_CREATED + 1
    template = writer["TEMPLATE_CREATED"]
    write_log = writer["write_log"]
    out.object("moHeader_c")
    out.write("I", 1)
    for identity in (author, ""):
        out.object("su_CStringArray", schema=0)
        out.write("H", 1)
        out.string(identity)
    out.object("suObList")
    out.write("H", len(writer["DEFAULT_ROLES"]) + 4)
    for object_id, name in writer["DEFAULT_ROLES"]:
        time = template if object_id <= 16 else ASSEMBLY_CREATED
        write_log(out, object_id, name, (time, time) if 3 <= object_id <= 6 else (time,))
    for object_id, path in ((24, fixed), (25, moving)):
        write_log(out, object_id, path.stem + "-1", (snapshot,))
    for object_id, label in zip((26, 28), labels, strict=True):
        write_log(out, object_id, label, (snapshot, snapshot))
    out.write("II", template, 29)
    out.object("moExtObjectList_c")
    out.write("H", 2)
    for ordinal, (path, (created, _)) in enumerate(zip((fixed, moving), parts, strict=True)):
        writer["part_record"](out, path, ordinal, created, snapshot)
    out.write("I", ASSEMBLY_STAMP)
    writer["external_object"](out, assembly, 3, ASSEMBLY_CREATED)
    out.write("BBIIIi", 0, 8, snapshot, 1, 0, -1)
    out.string("Default")
    out.write("16xI8xI14xIII", 101, ASSEMBLY_CREATED, 2, 4, snapshot)
    out.object("suObList")
    out.write("10xI", 1)
    out.write("10d", *bounds)
    out.write("I2iI60xI", 1, -1, -1, 2, 1)
    return bytes(out.data)


def _context_part(path, created, ordinal):
    return (pack("<2H", 0x801b, 0x8017) + wide(str(path)) + pack("<H", 0x8017) + wide(path.stem)
            + pack("<HBI", 2, 0, created) + wide("") * 3 + pack("<BB12xI", 0, 8, ordinal)
            + wide("Default") + bytes(12 if ordinal else 16))


def _manager(writers, assembly, fixed, moving, parts):
    writer = writers["MANAGER"]
    generated = writer["encode_config_manager"](assembly, fixed, moving, 0., revision=ASSEMBLY_STAMP,
                                                 created=ASSEMBLY_CREATED)
    # Follow both context chains with the two resolved external-object rows.
    before, tail = generated[:-118], bytearray(generated[-118:])
    require(tail[:24] == bytes(8) + wide("") + bytes(4) + writer["tag"]("suObList")[:8]
            and unpack_from("<H", tail, 56)[0] == 0x8025,
            "The generated linked configuration object list changed")
    pack_into("<H", tail, 56, 0x802b)
    tail_revision = wide(fixed.stem + "-1")
    require(before.count(tail_revision) == 1, "The generated configuration has no unique fixed occurrence")
    # Same resolved coaxial role as in Config-0, rather than the angle factory's fixed occurrence revision.
    resolved = bytearray(before)
    fixed_start = before.index(tail_revision)
    current = pack("<I", 0x1869)
    coordinate = fixed_start - 7
    require(before[coordinate:coordinate + len(current)] == current, "The generated fixed context role changed")
    resolved[coordinate] = 0x65
    paths = (_context_part(moving, parts[1][0], 0), _context_part(fixed, parts[0][0], 1))
    return bytes(resolved) + pack("<I", 2) + paths[0] + paths[1] + bytes(tail)


def _history(writers, top, enclosing_radius):
    writer = writers["FEATURES"]
    center = top / 2
    radial = enclosing_radius + enclosing_radius * .1
    bounds = writer["DisplayBounds"](radial, radial, center * 1.1, 0., center)
    group = bytearray(writer["linked_mate_group"]())
    # The axial mate folder carries unit scale rather than the angle factory marker.
    require(group[-98:-90] == pack("<d", 2.), "The generated mate folder scale changed")
    group[-98:-90] = pack("<d", 1.)
    return writer["linked_folders"]() + writer["linked_planes"](bounds) + writer["linked_origin"]() + bytes(group)


def make_non_mate_streams(assembly, fixed, moving, distance_m, moving_depth_m, part_revisions=None, *,
                          author="FWAuth", labels=MATE_NAMES):
    """Build relative assembly streams from typed authored part metadata and live geometry."""
    assembly, fixed, moving = map(PureWindowsPath, (assembly, fixed, moving))
    require(all(str(path) == path.name for path in (assembly, fixed, moving))
            and assembly.suffix.casefold() == ".sldasm"
            and fixed.suffix.casefold() == moving.suffix.casefold() == ".sldprt"
            and fixed.stem.casefold() != moving.stem.casefold(),
            "Use one native assembly leaf and two distinct adjacent part leaves")
    require(all(isfinite(value) and value > 0 for value in (distance_m, moving_depth_m)),
            "The coaxial gap and Pad depth must be positive and finite")
    require(len(labels) == 2 and all(isinstance(label, str) and 0 < len(label) <= 80
            and label.isascii() and label.isprintable() for label in labels), "Use two printable native mate labels")
    parts = _part_records(part_revisions)
    require(all(0 < created < 0xffffffff and 0 < stamp < 0xffffffff for created, stamp in parts),
            "The part creation and model revisions are outside the native scalar range")
    if part_revisions is None:
        fixed_radius, fixed_depth = FIXED_RADIUS, FIXED_DEPTH
        mover_radius, mover_depth = MOVING_RADIUS, moving_depth_m
    else:
        fixed_part, mover_part = part_revisions
        fixed_radius, fixed_depth = fixed_part.radius_mm / 1000, fixed_part.depth_mm / 1000
        mover_radius, mover_depth = mover_part.radius_mm / 1000, mover_part.depth_mm / 1000
        require(fixed_part.leaf == fixed.name and mover_part.leaf == moving.name
                and near(mover_depth, moving_depth_m)
                and all(isfinite(value) and value > 0 for value in (fixed_radius, fixed_depth, mover_radius, mover_depth)),
                "The assembly component records disagree with their authored sidecars")
    enclosing_radius = max(fixed_radius, mover_radius)
    top = max(fixed_depth, distance_m + mover_depth)
    world = _local_box(enclosing_radius, top)
    bounds = record_bounds(world)
    writers = _writers()
    header = _header(writers, assembly, fixed, moving, parts, bounds, labels, author)
    document = writers["DOCUMENT"]
    return {
        CONFIG: _config(writers, assembly, fixed, moving, distance_m,
                        _local_box(fixed_radius, fixed_depth), _local_box(mover_radius, mover_depth), parts, bounds),
        HEADER: header,
        "Header2": header,
        MANAGER: _manager(writers, assembly, fixed, moving, parts),
        HISTORY: _history(writers, top, enclosing_radius),
        "Contents/Definition": document["complete_definition"](),
        "_MO_VERSION_17000/History": document["history"](),
        "_MO_VERSION_17000/Biography": document["empty_biography"](),
    }
