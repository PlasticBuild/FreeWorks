# SPDX-License-Identifier: LGPL-2.1-or-later
"""Retarget the coaxial assembly, its component bounds and portable links."""

from math import isfinite
from pathlib import PureWindowsPath
from struct import pack_into, unpack_from

from . import native_mixed_mate_records as mates
from .native_complex_assembly_records import (
    CONFIG, HEADER, HISTORY, MANAGER, MATES, TREE, XML_POSE_FIXED, bindings, codecs, compact_streams, equal,
    near, numeric, record_bounds, replace_unique, require, wide, write_box, xml_attr,
)


EXTERNAL_HEADER = "Header2"


def _move(pose, distance):
    return (*pose[:14], distance, pose[15])


def _relative(payload, original, leaf, context):
    old, new = wide(original), wide(leaf)
    if old == new or old not in payload:
        require(payload.count(new) == 1, f"Expected one adjacent owner in {context}")
        return payload
    return replace_unique(payload, old, new, context)


def _config(payload, owner, leaf, old, new, stamp, before, after, *, mover_bounds=None):
    end = unpack_from("<I", payload, 18)[0] + 22
    require(22 <= end <= len(payload) - 4 and unpack_from("<I", payload, end)[0] == len(payload) - end - 4,
            "The native configuration lengths disagree")
    data = bytearray(payload)
    # The moving component stores a compact XYZ/scale frame rather than the
    # full rotation used in the XML occurrence tree.
    positions = [at for at in range(22, end - 155)
                 if payload[at + 24:at + 32] == b"\0\0\0\0\0\0\xf0\x3f"
                 and equal(unpack_from("<4d", payload, at), (0., 0., old, 1.))
                 and unpack_from("<I", payload, at + 152)[0] == stamp]
    require(len(positions) == 1 and 0 < stamp < 0xffffffff,
            "The moving component placement and stamp do not match Config-0")
    pose, = positions
    if not near(old, new):
        pack_into("<d", data, pose + 16, new)
        pack_into("<I", data, pose + 152, stamp + 1)
    for gap in (165, 84):
        write_box(data, end - gap, before, after, CONFIG)
    if mover_bounds is not None:
        # The compact occurrence stores its local bounds directly after the pose.
        mover_at = pose + 34
        require(mover_at + 80 < end - 165, "The moving component bounds overlap the assembly summary")
        write_box(data, mover_at, *mover_bounds, "moving component")
    require(wide(owner) not in data[end:], "Unexpected assembly path in the configuration tail")
    prefix = bytearray(_relative(bytes(data[:end]), owner, leaf, CONFIG))
    pack_into("<I", prefix, 18, len(prefix) - 22)
    return bytes(prefix) + bytes(data[end:])


def _history(payload, previous_top, next_top):
    require(len(payload) == 5292, "Expected the measured coaxial assembly feature roster")
    old_center, new_center = previous_top / 2, next_top / 2
    old_extent, new_extent = old_center * 1.1, new_center * 1.1
    values = (
        ((3331,), old_center - old_extent, new_center - new_extent),
        ((3525, 4079), old_extent, new_extent), ((3533, 4087), -old_extent, -new_extent),
        ((3572, 4142), old_center, new_center), ((3901,), old_center + old_extent, new_center + new_extent),
    )
    data = bytearray(payload)
    for offsets, before, after in values:
        for at in offsets:
            require(near(unpack_from("<d", payload, at)[0], before), "The assembly feature bounds disagree")
            if not near(before, after):
                pack_into("<d", data, at, after)
    return bytes(data)


def _xml(payload, files, models, refs, leaves, world, pose, stamp, moved, *, moving_box=None):
    result = payload
    for key, row in files.items():
        result = xml_attr(result, b"swFile", key, b"swPath", row.attrib["swPath"], leaves[key])
    if moved or moving_box is not None:
        old_box = models["2"].attrib["swBoundingBox"]
        result = xml_attr(result, b"swModel", "2", b"swBoundingBox", old_box, " ".join(map(str, world)))
    if moving_box is not None:
        old_box = models["8"].attrib["swBoundingBox"]
        result = xml_attr(result, b"swModel", "8", b"swBoundingBox", old_box, " ".join(map(str, moving_box)))
    if not moved:
        return result
    for name, target in (("swTransform", " ".join(format(value, ".17g") for value in pose)),
                         ("swTransformStamp", str(stamp + 1))):
        result = xml_attr(result, b"swReference", "25", name.encode("ascii"), refs["25"].attrib[name], target,
                          identity_name=b"swID")
    return result


def rewrite(original, title, distance, *, moving_height_m=None):
    """Preserve native mate identities while writing the new gap and optional Pad depth."""
    codec, build = codecs()
    archive = codec["parse_archive"](original)
    streams = {name: entry.expanded for name, entry in archive.streams.items()}
    files, models, refs = bindings(streams[TREE])
    paths = {key: file.attrib["swPath"] for key, file in files.items()}
    leaves = {key: PureWindowsPath(path).name for key, path in paths.items()}
    require(leaves["3"].casefold() == title.casefold() and len(set(leaves.values())) == 3,
            "Keep the original assembly filename and its two distinct adjacent parts")
    layout = mates.decode(streams[MATES])
    require(layout is not None and isfinite(distance) and 0. < distance < 10.,
            "Expected an original mixed mate list and a positive finite distance")
    old = layout.distance.value_m
    moved = not near(old, distance)
    if not moved:
        distance = old
    pose = numeric(refs["25"].attrib["swTransform"], 16)
    stamp = int(refs["25"].attrib["swTransformStamp"])
    require(equal(pose, _move(XML_POSE_FIXED, old))
            and equal(numeric(refs["24"].attrib["swTransform"], 16), XML_POSE_FIXED),
            "The native occurrences do not match the driving axial mate")
    fixed, moving, world = (numeric(models[key].attrib["swBoundingBox"], 6) for key in ("5", "8", "2"))
    require(near(fixed[2], 0.) and near(moving[2], 0.) and near(world[2], 0.)
            and near(moving[5], layout.heights_m[1])
            and near(world[5], old + moving[5]) and fixed[5] < world[5],
            "The two component envelopes do not match the axial native pose")
    height = moving[5] if moving_height_m is None else moving_height_m
    require(isfinite(height) and height > 0., "Expected a positive finite moving Pad depth")
    resized = not near(moving[5], height)
    if not resized:
        height = moving[5]
    resized_box = (*moving[:5], height)
    edited = (*world[:5], distance + height)
    require(edited[5] > fixed[5], "The moving cylinder must still define the upper assembly bounds")
    old_box, new_box = record_bounds(world), record_bounds(edited)

    output = compact_streams(streams)
    mover_bounds = (record_bounds(moving), record_bounds(resized_box)) if resized else None
    output[CONFIG] = _config(output[CONFIG], paths["3"], leaves["3"], old, distance, stamp, old_box, new_box,
                             mover_bounds=mover_bounds)
    output[HISTORY] = _history(output[HISTORY], world[5], edited[5])
    for key in (HEADER, EXTERNAL_HEADER, MANAGER):
        payload = streams[key]
        if key != MANAGER:
            header = bytearray(payload)
            write_box(header, len(header) - 160, old_box, new_box, key)
            payload = bytes(header)
        for index in ("3", "6", "9"):
            payload = _relative(payload, paths[index], leaves[index], key)
        output[key] = payload
    payload = output[MATES]
    if moved or resized:
        payload = mates.rewrite_mates(payload, distance, moving[5], next_moving_height_m=height if resized else None)
    for ref, (start, end) in reversed(tuple(zip(layout.concentric.references, layout.owner_paths, strict=True))):
        payload = payload[:start] + wide(ref.part.name) + payload[end:]
    output[MATES] = payload
    output[TREE] = _xml(output[TREE], files, models, refs, leaves, edited, _move(pose, distance), stamp, moved,
                        moving_box=resized_box if resized else None)

    decoded = mates.decode(output[MATES])
    new_files, new_models, new_refs = bindings(output[TREE])
    require(decoded is not None and near(decoded.distance.value_m, distance) and near(decoded.heights_m[1], height)
            and (decoded.concentric.native_id, decoded.distance_id) == (layout.concentric.native_id, layout.distance_id)
            and all(new_files[key].attrib["swPath"] == leaf for key, leaf in leaves.items())
            and equal(numeric(new_refs["25"].attrib["swTransform"], 16), _move(pose, distance))
            and equal(numeric(new_models["2"].attrib["swBoundingBox"], 6), edited)
            and equal(numeric(new_models["8"].attrib["swBoundingBox"], 6), resized_box),
            "The written mixed-mate assembly failed its native placement and identity checks")
    saved = build(output)
    require({name: entry.expanded for name, entry in codec["parse_archive"](saved).streams.items()} == output,
            "The written mixed-mate assembly failed its archive readback")
    return saved
