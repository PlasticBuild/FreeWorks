# SPDX-License-Identifier: LGPL-2.1-or-later
"""Update the measured nested occurrence and mate records as one native bundle."""

from itertools import product
from math import cos, degrees, hypot, isfinite, radians, sin
from struct import pack_into, unpack_from

from .native_complex_assembly_records import compact_pose, wide, xml_attr
from .native_counterbore_pmi import PMI, caption_offset
from .native_counterbore_write_records import tools
from .native_mates import MATES_STREAM
from .native_nested_angle_records import read_angle_mates, rewrite_angle_mates
from .native_nested_records import CONFIG, HEADER, XML_ASSEMBLY, _index, matches, require


DISPLAY = 'Contents/DisplayLists'
MANAGER = 'SwDocContentMgr/SwDocContentMgrInfo'


def pose_at(angle, z):
    sine, cosine = sin(radians(angle)), cos(radians(angle))
    return (1., 0., 0., 0., 0., cosine, sine, 0., 0., -sine, cosine, 0., 0., 0., z, 1.)


def compose(left, right):
    return tuple(sum(left[k * 4 + row] * right[column * 4 + k] for k in range(4))
                 for column in range(4) for row in range(4))


def transform_box(box, pose):
    corners = tuple(product(*zip(box[:3], box[3:], strict=True)))
    transformed = [
        tuple(pose[row + 12] + sum(pose[column * 4 + row] * point[column] for column in range(3))
              for row in range(3))
        for point in corners
    ]
    axes = tuple(zip(*transformed, strict=True))
    return tuple(map(min, axes)) + tuple(map(max, axes))


def union_boxes(first, second):
    return tuple(map(min, zip(first[:3], second[:3], strict=True))) + tuple(
        map(max, zip(first[3:], second[3:], strict=True)))


def fits_box(data, offset, box):
    packed = unpack_from('<10d', data, offset)
    require(matches(packed[3:9], (*box[3:], *box[:3]), 2e-12)
            and all(lo - 1e-12 <= value <= hi + 1e-12
                    for lo, value, hi in zip(box[:3], packed[:3], box[3:], strict=True))
            and isfinite(packed[-1]) and packed[-1] > 0, 'Unexpected native assembly bounds record')


def write_box(data, offset, old, new):
    fits_box(data, offset, old)
    if not matches(old, new):
        center = tuple((lo + hi) / 2 for lo, hi in zip(new[:3], new[3:], strict=True))
        radius = hypot(*(hi - value for hi, value in zip(new[3:], center, strict=True)))
        pack_into('<10d', data, offset, *center, *new[3:], *new[:3], radius)


def ref_to(node, model_id):
    endpoint, = [elem for elem in node if elem.tag.endswith('swReference')
                 and elem.get('swModelRef') == model_id]
    return endpoint


def model_id(models, leaf):
    return next(identity for identity, model in models.items()
                if model.get('swName') == leaf.rsplit('.', 1)[0])


def xml_numbers(values):
    return ' '.join(f'{value:.17g}' for value in values)


def update_index(streams, bundle, leaf, pose, moving_bounds, inner_bounds, own_bounds, child):
    root, models, _files = _index(streams, XML_ASSEMBLY, 'ASSEMBLY', leaf)
    inner = root if child else models[model_id(models, bundle.nested.leaf)]
    mover_id = model_id(models, bundle.moving.leaf)
    mover = ref_to(inner, mover_id)
    before = tuple(map(float, mover.attrib['swTransform'].split()))
    require(matches(before, bundle.moving.pose) and mover.get('swID') == str(bundle.moving.identifier),
            'Unexpected indexed moving child identity or pose')
    stamp = int(mover.attrib['swTransformStamp'])
    moved = not matches(before, pose)
    edits = {mover_id: moving_bounds, root.attrib['id']: own_bounds}
    if not child:
        edits[inner.attrib['id']] = inner_bounds
    data = streams[XML_ASSEMBLY]
    for identity, bounds in edits.items():
        previous = models[identity].attrib['swBoundingBox']
        if not matches(tuple(map(float, previous.split())), bounds):
            data = xml_attr(data, b'swModel', identity, b'swBoundingBox', previous, xml_numbers(bounds))
    if moved:
        for attribute, value in (('swTransform', xml_numbers(pose)), ('swTransformStamp', str(stamp + 1))):
            data = xml_attr(data, b'swReference', mover_id, attribute.encode(), mover.attrib[attribute], value,
                            identity_name=b'swModelRef')
    return data, stamp, tuple(map(float, root.attrib['swBoundingBox'].split()))


def configuration(data, occurrence, old_bounds, bounds, old_world, world, pose=None, stamp=None):
    boundary = unpack_from('<I', data, 18)[0] + 22
    require(22 <= boundary <= len(data) - 4 and unpack_from('<I', data, boundary)[0] == len(data) - boundary - 4,
            'Unexpected native configuration framing')
    owner = wide(occurrence.alias)
    require(data.count(owner) == 2, 'Expected the native component configuration alias pair')
    end = data.index(owner) + len(owner)
    position = end + 145
    require(end + 373 < boundary and unpack_from('<I', data, end + 8)[0] == occurrence.identifier
            and data[end + 137:end + 145] == bytes.fromhex('0500010000000101')
            and matches(unpack_from('<13d', data, position), compact_pose(occurrence.pose)),
            'The native component configuration pose disagrees with its owner')
    updated = bytearray(data)
    write_box(updated, end + 251, old_bounds, bounds)
    for delta in (165, 84):
        write_box(updated, boundary - delta, old_world, world)
    if pose is not None and not matches(pose, occurrence.pose):
        require(unpack_from('<I', data, end + 369)[0] == stamp and 0 <= stamp < 0xffffffff,
                'Unexpected native child transform stamp')
        pack_into('<13d', updated, position, *compact_pose(pose))
        pack_into('<I', updated, end + 369, stamp + 1)
    return bytes(updated)


def change_pose_cache(data, previous, new):
    if matches(previous, new):
        return data
    old, current = compact_pose(previous), compact_pose(new)
    slots = [offset for offset in range(len(data) - 103)
             if matches(unpack_from('<13d', data, offset), old)]
    require(len(slots) == 1, 'Expected one cached native moving component transform')
    result = bytearray(data)
    pack_into('<13d', result, slots[0], *current)
    return bytes(result)


def angle_pmi(data, previous, angle):
    caption = b'D1@FreeWorks-Front-Plane-Angle'
    address = caption_offset(data, caption, b'<DIM>', b'Angle', dimension_type=1)
    require(matches((unpack_from('>d', data, address)[0],), (radians(previous),)),
            'The child angle annotation disagrees with the measured mate')
    edited = bytearray(data)
    pack_into('>d', edited, address, radians(angle))
    return bytes(edited)


def occurrence_replacements(streams, bundle, owner, angle, depth_mm, *, copied=False):
    """Edit native occurrences using their logical names, independently of paths on disk."""
    require(30 <= angle <= 45 and 10 <= depth_mm <= 35, 'The native child angle and Pad must stay in their measured ranges')
    previous, = [degrees(mate.value_si) for mate in bundle.mates if mate.kind == 'Angle']
    require(matches(bundle.moving.pose, pose_at(previous, .025), 1e-10),
            'Expected the original child motion about +X and 25 mm offset')
    rotated = not matches((previous,), (angle,))
    pose = pose_at(angle, .025) if rotated else bundle.moving.pose
    r = bundle.moving_dimensions[0] / 1000
    new_mover = (-r, -r, 0., r, r, depth_mm / 1000)
    inner_box = union_boxes(bundle.fixed.bounds, transform_box(new_mover, pose))
    world_box = union_boxes(bundle.direct.bounds, transform_box(inner_box, bundle.nested.pose))
    world_old, world_new = (compose(bundle.nested.pose, value) for value in (bundle.moving.pose, pose))
    child = owner == bundle.nested.leaf
    own = inner_box if child else world_box
    tree, stamp, old_world = update_index(streams, bundle, owner, pose, new_mover, inner_box, own, child)
    occurrence = bundle.moving if child else bundle.nested
    component_box = new_mover if child else inner_box
    edits = {XML_ASSEMBLY: tree,
             CONFIG: configuration(streams[CONFIG], occurrence, occurrence.bounds, component_box,
                                   old_world, own, pose if child else None, stamp)}
    require(copied or streams[HEADER] == streams['Header2'], 'Native assembly headers disagree')
    for name in (HEADER, 'Header2'):
        header = bytearray(streams[name])
        write_box(header, len(header) - 160, old_world, own)
        edits[name] = bytes(header)
    old_cache, new_cache = (bundle.moving.pose, pose) if child else (world_old, world_new)
    edits[DISPLAY] = change_pose_cache(streams[DISPLAY], old_cache, new_cache)
    if child:
        title = owner.rsplit('.', 1)[0]
        require(matches((read_angle_mates(streams[MATES_STREAM], title),), (previous,)),
                'The source mate differs from the original child pose')
        if rotated:
            edits[MATES_STREAM] = rewrite_angle_mates(streams[MATES_STREAM], title, previous, angle)
            edits[MANAGER] = change_pose_cache(streams[MANAGER], old_cache, new_cache)
            edits[PMI] = angle_pmi(streams[PMI], previous, angle)
    return edits


def write_bundle_assemblies(bundle, target, angle, depth_mm):
    codec, _ = tools()
    for leaf in (bundle.source.name, bundle.nested.leaf):
        archive = codec['read_archive'](bundle.source.with_name(leaf))
        streams = {name: record.expanded for name, record in archive.streams.items()}
        edits = occurrence_replacements(streams, bundle, leaf, angle, depth_mm)
        result = codec['rewrite_archive'](archive, edits, relocate=True)
        checked = codec['parse_archive'](result)
        require({key: value.expanded for key, value in checked.streams.items()} == {**streams, **edits},
                'Native nested assembly archive failed exact readback')
        with (target / leaf).open('xb') as destination:
            destination.write(result)
