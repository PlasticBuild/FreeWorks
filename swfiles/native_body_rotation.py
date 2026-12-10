# SPDX-License-Identifier: LGPL-2.1-or-later
"""Rewrite the rotation of a measured single-body Move/Copy feature."""

from hashlib import sha256
from math import isfinite, radians
from struct import pack_into, unpack_from
from xml.etree.ElementTree import ParseError

from .body_transform import MoveCopyBody, matches_result
from .native_body_mirror import DEPTH_COPIES, pad_depth, write_depth_index
from .native_body_position import CONFIG, HEADER, HISTORY, KEYWORDS, LIGHTWEIGHT, PARTITION, SEED, codecs, read_source
from .native_body_position import near, require, signature, write_bounds
from .native_body_rigid import Pose, axial_pose, envelope, transform_partition
from .native_counterbore_pmi import PMI, caption_offset
from .native_named_configuration_records import XML_PART, config_records
from .sldtree.archive import read_classes, read_names, read_scalars
from .sldtree.body_rotation import ANGLES, BASES, EDIT_LIMIT, MATRIX, PIVOT, SHIFT, decode_rotation
from .sldtree import vertex_rotation


MARKER = 'FreeWorksNativeBodyRotationState'
SOURCE = 'FreeWorksNativeBodyRotationSource'
AXES = ('X', 'Y', 'Z')


def recipe(archive):
    streams = {name: member.expanded for name, member in archive.streams.items()}
    configurations, _, _, files = config_records(streams, XML_PART, 'PART', expected_slots=(0,))
    require(configurations[0][0] == 'Default' and len(files) == 1, 'Expected the measured single Default part')
    history = streams[HISTORY]
    classes = read_classes(history)
    data, = (offset for offset, role in classes if role == 'moMoveCopyBodyData_c')
    feature, = (offset for offset, role in classes if role == 'moMoveCopyBody_c')
    rotation = decode_rotation(history, data)
    names = read_names(history)
    drive = pad_depth(history, names)
    terminal = [name for name in names if name.offset == feature + 6 + len('moMoveCopyBody_c')]
    labels = {name.object_id: name.value for name in names if name.object_id is not None}
    require(len(terminal) == 1 and feature < data
            and [labels.get(i) for i in (26, 34, 35, 42)] ==
                ['Sketch1', 'Boss-Extrude1', 'Sketch2', 'Cut-Extrude1'],
            'Expected the measured Sketch, Pad, Cut and terminal native rotation')
    vertex = None
    if rotation is None:
        vertex = vertex_rotation.decode_vertex_rotation(history)
        require(vertex is not None and vertex.data_offset == data and vertex.feature_id == terminal[0].object_id
                and near(vertex.pivot_mm[0], 0.) and near(vertex.pivot_mm[1], 20.)
                and near(vertex.pivot_mm[2], drive.value * 1000),
                'Expected the vertex-bound rotation and a live pivot on the driving Pad')
        rotation = {'rotation_axis': BASES[0], 'rotation_deg': vertex.rotation_deg,
                    'rotation_pivot_mm': vertex.pivot_mm, 'native_body_ids': vertex.native_body_ids}
    else:
        by_offset = {name.offset: name.value for name in names}
        # The mode-change layout keeps three dormant length dimensions from Move.
        scalars = [scalar for scalar in read_scalars(history, names) if scalar.name_offset > data + 531]
        require(terminal[0].object_id == 46 and [(scalar.object_id, by_offset[scalar.name_offset]) for scalar in scalars]
                == [(43, 'D1'), (44, 'D2'), (45, 'D3')]
                and all(scalar.offset + 591 <= len(history)
                        and unpack_from('<d', history, scalar.offset + 583) == (scalar.value,) for scalar in scalars),
                'Expected the measured rotation layout with dormant native Move dimensions')
    matrix, shift = (vertex_rotation.MATRIX, vertex_rotation.SHIFT) if vertex else (MATRIX, SHIFT)
    columns = unpack_from('<9d', history, data + matrix)
    pose = Pose(tuple(tuple(columns[index::3]) for index in range(3)), unpack_from('<3d', history, data + shift))
    require(streams[HEADER] == streams['Header2'], 'The native model header copies disagree')
    return streams, data, rotation, pose, drive, vertex


def rewrite_pad_pmi(payload, before, updated):
    require(len(payload) == 12288 and payload.startswith(b"unqlite\xdb|'\x12"),
            'Unexpected native Pad PMI page format')
    offset = caption_offset(payload, b'D1@Boss-Extrude1', b'<DIM>', dimension_type=1)
    require(unpack_from('>d', payload, offset) == (before,), 'Native Pad PMI disagrees with its driving depth')
    output = bytearray(payload)
    pack_into('>d', output, offset, updated)
    return bytes(output)


def rewrite(source, xt, axis, degrees, pivot_mm, depth_mm=None):
    encoder, _graph = codecs()
    archive = encoder['parse_archive'](source)
    streams, at, before, old_pose, drive, vertex = recipe(archive)
    require(axis in AXES and isfinite(degrees) and len(pivot_mm) == 3 and all(map(isfinite, pivot_mm)),
            'Choose a finite native rotation axis, angle and pivot')
    angle = radians(degrees)
    require(1e-10 < abs(angle) <= EDIT_LIMIT, 'Choose a nonzero rotation in the measured ±180° range')
    axis_index = AXES.index(axis)
    depth = drive.value if depth_mm is None else depth_mm / 1000
    require(isfinite(depth) and depth > 1e-7, 'Choose a positive finite Pad depth')
    if vertex:
        expected_pivot = (0., 20., depth * 1000)
        require(axis == 'X' and angle > 0. and all(abs(a - b) <= 1e-7
                for a, b in zip(pivot_mm, expected_pivot, strict=True)),
                'The vertex-bound feature rotates about X at its original live Pad vertex')
        pivot_mm = expected_pivot
    rotated = (BASES[axis_index], degrees, pivot_mm) != (before['rotation_axis'], before['rotation_deg'], before['rotation_pivot_mm'])
    if not rotated and depth == drive.value:
        return source

    pivot = tuple(value / 1000 for value in pivot_mm)
    pose = axial_pose(axis_index, angle, pivot) if rotated else old_pose
    history = bytearray(streams[HISTORY])
    if rotated:
        columns = tuple(value for column in zip(*pose.rows, strict=True) for value in column)
        matrix, shift, angles = ((vertex_rotation.MATRIX, vertex_rotation.SHIFT, vertex_rotation.ANGLES)
                                 if vertex else (MATRIX, SHIFT, ANGLES))
        pack_into('<9d', history, at + matrix, *columns)
        pack_into('<3d', history, at + shift, *pose.shift)
        if vertex:
            # The selected top vertex and its backup follow the Pad. The separate
            # numeric rotation-origin cache remains as originally saved.
            for offset in (291, 377):
                pack_into('<d', history, at + offset + 16, depth)
        else:
            pack_into('<3d', history, at + PIVOT, *pivot)
        pack_into('<3d', history, at + angles, *(angle if i == axis_index else 0. for i in range(3)))
    if depth != drive.value:
        for offset, sign in DEPTH_COPIES:
            pack_into('<d', history, drive.offset + offset, sign * depth)

    old_bounds = envelope(old_pose, (*SEED[:2], drive.value))
    new_bounds = envelope(pose, (*SEED[:2], depth))
    header = write_bounds(streams[HEADER], (len(streams[HEADER]) - 160,), old_bounds, new_bounds)
    updates = {
        HISTORY: bytes(history),
        HEADER: header,
        'Header2': header,
        CONFIG: write_bounds(streams[CONFIG], range(2390, 2500 if vertex else 2450), old_bounds, new_bounds),
        LIGHTWEIGHT: write_bounds(streams[LIGHTWEIGHT], (4,), old_bounds, new_bounds),
        PARTITION: transform_partition(xt, streams[PARTITION], old_pose, pose, old_depth=drive.value, new_depth=depth),
    }
    if depth != drive.value:
        updates[KEYWORDS] = write_depth_index(streams[KEYWORDS], drive.value, depth)
        updates[PMI] = rewrite_pad_pmi(streams[PMI], drive.value, depth)
    output = encoder['rewrite_archive'](archive, updates, relocate=True)
    reread, _, after, _, written_drive, resolved = recipe(encoder['parse_archive'](output))
    require(after['rotation_axis'] == BASES[axis_index] and near(radians(after['rotation_deg']), angle)
            and after['native_body_ids'] == before['native_body_ids'], 'Edited native rotation did not reparse')
    require(reread == {**streams, **updates} and written_drive.value == depth,
            'The rotation and Pad export changed unrelated expanded streams')
    if vertex:
        require(resolved is not None and resolved.vertex_producer_stamp == vertex.vertex_producer_stamp
                and resolved.vertex_surface_ids == vertex.vertex_surface_ids
                and all(near(a, b) for a, b in zip(resolved.pivot_mm, pivot_mm, strict=True)),
                'The original vertex reference did not follow the edited driving Pad')
    return output


def remember(doc, body, path):
    tip = body.Tip
    if not isinstance(getattr(tip, 'Proxy', None), MoveCopyBody) or 'RotationAngle' not in tip.PropertiesList:
        return
    try:
        data = read_source(path)
        *_, vertex = recipe(codecs()[0]['parse_archive'](data))
        state = edit_signature(body, bool(vertex))
    except (AttributeError, KeyError, OSError, TypeError, ValueError, ParseError):
        return
    doc.Meta = {**doc.Meta, MARKER: state, SOURCE: sha256(data).hexdigest()}


def edit_signature(body, vertex):
    state = signature(body, include_depth=False)
    if not vertex:
        return state
    tip = body.Tip
    linked, (subelement,) = tip.RotationVertex
    require(linked == tip.BaseFeature and subelement.startswith('Vertex'),
            'The rotation must retain its original linked vertex on the through-cut result')
    return sha256(f'{state}\n{linked.Name}\n{subelement}'.encode()).hexdigest()


def write(doc, body, target):
    from . import part
    from .body_transform import rotation_vertex_point
    from .sw2fc import xt

    tip = body.Tip
    has_vertex = 'RotationVertex' in tip.PropertiesList and bool(tip.RotationVertex)
    require(edit_signature(body, has_vertex) == doc.Meta.get(MARKER)
            and tuple(tip.Translation) == (0., 0., 0.) and not tip.KeepOriginal,
            'This native Move/Copy Save As keeps its Sketch, Cut and Move settings')
    data = read_source(doc.Meta['FreeWorksSource'])
    require(sha256(data).hexdigest() == doc.Meta.get(SOURCE), 'The native rotation source changed since Open')
    pad = tip.BaseFeature.BaseFeature
    pivot = rotation_vertex_point(tip) if has_vertex else tip.RotationPivot
    result = rewrite(data, xt, str(tip.RotationAxis), tip.RotationAngle.Value, tuple(pivot), pad.Length.Value)
    with target.open('xb') as stream:
        stream.write(result)
    native = part.reference_shape(part.exact_bodies(str(target), use_bridge=False))
    require(matches_result(body.Shape, native, {'copy': False}), 'The native saved rotation disagrees with FreeCAD')
