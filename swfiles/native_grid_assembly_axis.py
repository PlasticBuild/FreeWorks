# SPDX-License-Identifier: LGPL-2.1-or-later
"""Update the pin position and original concentric operands in a grid assembly."""

from itertools import product
from struct import error as StructError, pack, pack_into, unpack_from

from .native_complex_assembly_records import (
    CONFIG, HEADER, MATES, TREE, bindings, center_and_radius, codecs, compact_pose, compact_streams,
    equal, near, numeric, record_bounds, require, write_box, xml_attr,
)
from .native_linear_grid_plate import BOSS_HEIGHT


def _same_cylinder(copy, original):
    return (equal((*copy[:3], copy[6]), (*original[:3], original[6]))
            and (equal(copy[3:6], original[3:6]) or equal(copy[3:6], tuple(-val for val in original[3:6]))))


def _mate_points(payload, mate, pose):
    """Locate the paired cylinder copies and the three pin placement origins."""
    stock, pin = mate.references
    points = []
    for ref, tail in ((stock, pin.persistent.offset - 201), (pin, len(payload) - 114)):
        start = ref.geometry_offset
        copies = (start, start + 148, tail)
        first = unpack_from("<7d", payload, start)
        require(equal(first, (*ref.point_m, *ref.axis, ref.radius_m))
                and all(_same_cylinder(unpack_from("<7d", payload, at), first) for at in copies),
                "The native mate cylinder copies do not agree")
        points.extend(copies)

    token = pack("<13d", *pose)
    middle = payload[stock.geometry_offset + 204:pin.geometry_offset]
    require(middle.count(token) == 1, "Expected the solved pin placement between the mate operands")
    points.append(stock.geometry_offset + 204 + middle.index(token) + 72)

    # The first save keeps two insertion records with a translation and scale.
    # An ordinary SOLIDWORKS resave stores two more solved transforms here.
    last = len(payload) - 223
    if payload.startswith(token, last - 72):
        trailer = payload[pin.persistent.offset + 38:last - 72]
        require(trailer.count(token) == 1 and payload.count(token) == 3,
                "Expected three solved copies of the pin placement")
        other = pin.persistent.offset + 38 + trailer.index(token) + 72
    else:
        other = last - 36
        require(payload[other - 8:other] == bytes.fromhex("0094000000010000")
                and payload[last - 8:last] == bytes.fromhex("0000f03f00010000")
                and payload.count(token) == 1
                and equal(unpack_from("<4d", payload, other), (*pose[9:11], .003, 1.))
                and equal(unpack_from("<4d", payload, last), (*pose[9:11], .003, 1.)),
                "Expected both native pin insertion positions")
    points.extend((other, last))
    require(len(set(points)) == 9, "Native mate records overlap")
    return points


def _pin_pose(config, reference):
    pose = numeric(reference.attrib["swTransform"], 16)
    stamp = int(reference.attrib["swTransformStamp"])
    boundary = unpack_from("<I", config, 18)[0] + 22
    compact = compact_pose(pose)
    rotation = pack("<9d", *compact[:9])
    require(config[:boundary].count(rotation) == 1, "Expected one native pin placement")
    start = config.index(rotation, 0, boundary)
    cached = unpack_from("<13d", config, start)
    require(equal(cached, compact) and start + 228 <= boundary and 0 <= stamp < 0xffffffff
            and unpack_from("<I", config, start + 224)[0] == stamp,
            "The native pin placement disagrees with the assembly tree")
    return pose, stamp, boundary, start, cached


def supports(streams, mate):
    try:
        _, _, refs = bindings(streams[TREE])
        *_, cached = _pin_pose(streams[CONFIG], refs["25"])
        _mate_points(streams[MATES], mate, cached)
        return True
    except (KeyError, StructError, ValueError):
        return False


def _move_y_bounds(streams, config, boundary, xml, models, fixed, corners, pose, new_y):
    """Update the lower envelope while preserving the fixed member's fit camera."""
    original = models["2"].attrib["swBoundingBox"]
    world = numeric(original, 6)
    extent = min(x * pose[1] + y * pose[5] + z * pose[9] for x, y, z in corners)
    require(near(world[1], min(fixed[1], pose[13] + extent))
            and world[4] == fixed[4], "The native pin does not match the measured assembly envelope")
    bounds = (world[0], min(fixed[1], new_y + extent), *world[2:])
    center, radius = center_and_radius(fixed)
    old_record, new_record = (record_bounds(box, center=center, radius=radius) for box in (world, bounds))
    for delta in (165, 84):
        write_box(config, boundary - delta, old_record, new_record, "grid assembly")
    header = bytearray(streams[HEADER])
    write_box(header, len(header) - 160, old_record, new_record, "grid assembly model header")
    streams[HEADER] = bytes(header)
    return xml_attr(xml, b"swModel", "2", b"swBoundingBox", original,
                    " ".join(f"{value:.17g}" for value in bounds))


def _envelope(fixed, corners, pose):
    points = [[pose[12 + axis] + sum(point[i] * pose[4 * i + axis] for i in range(3))
               for axis in range(3)] for point in corners]
    return tuple(min(fixed[i], *(p[i] for p in points)) for i in range(3)) + tuple(
        max(fixed[3 + i], *(p[i] for p in points)) for i in range(3))


def _resize_bounds(streams, config, boundary, xml, models, fixed, corners, pose, moved, sizes):
    previous, chosen = sizes
    require(equal(fixed[3:], (*previous[:2], previous[2] + BOSS_HEIGHT)),
            "The assembly stock bounds disagree with its native member")
    resized = (0., 0., 0., *chosen[:2], chosen[2] + BOSS_HEIGHT)
    original = models["2"].attrib["swBoundingBox"]
    world = numeric(original, 6)
    require(equal(world, _envelope(fixed, corners, pose)), "The assembly bounds disagree with its components")
    bounds = _envelope(resized, corners, moved)
    old_fixed = record_bounds(fixed)
    locations = [at for at in range(22, boundary - 79) if equal(unpack_from("<10d", config, at), old_fixed)]
    require(len(locations) == 1, "Expected one native fixed member bounding record")
    write_box(config, locations[0], old_fixed, record_bounds(resized), "grid assembly fixed member")
    old_center, old_radius = center_and_radius(fixed)
    new_center, new_radius = center_and_radius(resized)
    old_record = record_bounds(world, center=old_center, radius=old_radius)
    new_record = record_bounds(bounds, center=new_center, radius=new_radius)
    for delta in (165, 84):
        write_box(config, boundary - delta, old_record, new_record, "grid assembly")
    header = bytearray(streams[HEADER])
    write_box(header, len(header) - 160, old_record, new_record, "grid assembly model header")
    streams[HEADER] = bytes(header)
    for identity, box in (("5", resized), ("2", bounds)):
        xml = xml_attr(xml, b"swModel", identity, b"swBoundingBox", models[identity].attrib["swBoundingBox"],
                       " ".join(f"{value:.17g}" for value in box))
    return xml


def rewrite(payload, mate, xy, *, stock_sizes=None, pin_pose=None):
    """Carry the same mate and the solved pin pose to the translated cylinder."""
    reader, build = codecs()
    archive = reader["parse_archive"](payload)
    streams = compact_streams({name: stream.expanded for name, stream in archive.streams.items()})
    _, models, refs = bindings(streams[TREE])
    old_transform = refs["25"].attrib["swTransform"]
    old_stamp = refs["25"].attrib["swTransformStamp"]
    config = bytearray(streams[CONFIG])
    pose, stamp, boundary, start, cached = _pin_pose(config, refs["25"])
    fixed = numeric(models["5"].attrib["swBoundingBox"], 6)
    pin = numeric(models["8"].attrib["swBoundingBox"], 6)
    corners = tuple(product(*zip(pin[:3], pin[3:], strict=True)))
    if xy is None:
        xy = pose[12:14]
    changed = tuple(i for i, new in enumerate(xy) if not near(pose[12 + i], new))
    transform = list(pose if pin_pose is None else pin_pose)
    for axis in changed:
        transform[12 + axis] = xy[axis]
    width = stock_sizes[1][0] if stock_sizes else fixed[3]
    require(equal(pose[12:14], mate.references[1].point_m[:2])
            and all(fixed[0] <= a[12] + x * a[0] + y * a[4] + z * a[8] <= bound
                    for a, bound in ((pose, fixed[3]), (transform, width)) for x, y, z in corners),
            "The moving pin must stay within the assembly width")

    if pin_pose is None:
        for axis in changed:
            pack_into("<d", config, start + 72 + axis * 8, xy[axis])
    else:
        require(stock_sizes is not None and equal(pose[8:11], transform[8:11]) and equal(transform[12:14], xy),
                "The authored pin must keep the native axial orientation and follow the selected cylindrical face")
        pack_into("<13d", config, start, *compact_pose(transform))
    xml = streams[TREE]
    if changed or (pin_pose is not None and not equal(pose, transform)):
        pack_into("<I", config, start + 224, stamp + 1)
        xml = xml_attr(xml, b"swReference", "25", b"swTransform", old_transform,
                       " ".join(f"{value:.17g}" for value in transform), identity_name=b"swID")
        xml = xml_attr(xml, b"swReference", "25", b"swTransformStamp", old_stamp, str(stamp + 1),
                       identity_name=b"swID")
    if stock_sizes:
        xml = _resize_bounds(streams, config, boundary, xml, models, fixed, corners, pose, transform, stock_sizes)
    elif 1 in changed:
        xml = _move_y_bounds(streams, config, boundary, xml, models, fixed, corners, pose, xy[1])
    streams[TREE] = xml
    streams[CONFIG] = bytes(config)
    original_mates = streams[MATES]
    edited_mates = bytearray(original_mates)
    if pin_pose is not None:
        before = pack("<13d", *cached)
        require(original_mates.count(before) == 3, "Fresh assembly authoring needs three native pin transform records")
        delta_z = transform[14] - pose[14]
        for i, at in enumerate(_mate_points(original_mates, mate, cached)[:6]):
            z = unpack_from("<d", original_mates, at + 16)[0]
            pack_into("<3d", edited_mates, at, *transform[12:14], z + delta_z if i >= 3 else z)
        edited_mates = edited_mates.replace(before, pack("<13d", *compact_pose(transform)))
    elif changed:
        for at in _mate_points(original_mates, mate, cached):
            for axis in changed:
                pack_into("<d", edited_mates, at + axis * 8, xy[axis])
    streams[MATES] = bytes(edited_mates)
    result = build(streams)
    require({name: stream.expanded for name, stream in reader["parse_archive"](result).streams.items()} == streams,
            "The concentric assembly failed native archive readback")
    return result
