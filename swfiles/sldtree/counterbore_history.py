"""Decode a measured through-all counterbore's position and driving section."""

from math import isclose
from struct import error as StructError, pack, unpack_from

from .selected_contour_records import declaration, node_name


FEATURES = ('Sketch1', 'Boss-Extrude1', 'Sketch2', 'Sketch3', '3DSketch1', 'Counterbore1')
IDENTITIES = {'Sketch1': 26, 'Boss-Extrude1': 34, 'Sketch2': 35, 'Sketch3': 36, '3DSketch1': 37, 'Counterbore1': 39}
DIMENSIONS = ((16, 'Thru Hole Dia.', 41), (19, 'Thru Hole Depth', 1),
              (22, "C'Bore Dia.", 41), (25, "C'Bore Depth", 1))
LINKED_EDGES = (1, 4, 1, 2, 3)


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def native_string(label):
    return node_name(label)[2:]


def close(actual, expected):
    return isclose(actual, expected, rel_tol=0, abs_tol=1e-14)


def object_at(payload, label, first, last):
    tag = declaration(label)
    require(payload.count(tag, first, last) == 1, f'Missing typed counterbore {label}')
    return payload.index(tag, first, last) + len(tag)


def coincidence(first, second, alias_shift):
    return pack('<IHIHH', 9, 2, 0, 0xfffe, 0) + b''.join(pack('<HHii', 0x80b7 + alias_shift, i, -1, 0)
                                                        for i in (first, second))


def position(payload, owners, pad_depth, alias_shift, *, hole_name='Counterbore1'):
    sketch, hole, spatial = map(owners.get, ('Sketch2', hole_name, '3DSketch1'))
    count, x, y, role = unpack_from('<H2dI', payload, sketch + 257)
    require((count, role) == (30, 1), 'Expected one native planar position point')
    face = object_at(payload, 'moFaceRefPlnData_c', sketch, hole)
    require(unpack_from('<6dB', payload, face) == (0, 0, pad_depth, 0, 0, 1, 0),
            'Native counterbore position does not reference the top face')
    composite = object_at(payload, 'moCompFace_c', face, hole)
    require(payload.startswith(pack('<HIH', 0x802b, 2, 0x40), composite), 'Unexpected counterbore face selector')
    bind = pack('<2HI', 0x8107 + alias_shift, 0x010a + alias_shift, IDENTITIES['Boss-Extrude1'])
    relative = (130, 154, 174, 194, 214)
    for at, expected_edge in zip(relative, LINKED_EDGES, strict=True):
        require(payload.startswith(bind, composite + at) and
                unpack_from('<2I', payload, composite + at + 8)[0] > 0 and
                unpack_from('<I', payload, composite + at + 12)[0] == expected_edge,
                'The native placement sketch lost its Pad support face references')

    require(unpack_from('<H3dI', payload, spatial + 261) == (14, x, y, pad_depth, 1) and
            unpack_from('<H3dI', payload, spatial + 666) == (14, x, y, pad_depth, 6),
            'The native spatial and planar points disagree')
    require(unpack_from('<I', payload, spatial + 489)[0] == IDENTITIES['Sketch2'] and
            payload.startswith(pack('<H3d', 0x80d3 + alias_shift, x, y, pad_depth) + bytes(6) +
                               native_string('Point1@Sketch2'), spatial + 575),
            'The derived native placement point no longer refers to Sketch2')
    require(payload.count(coincidence(0, 1, alias_shift), spatial, owners['Sketch3']) == 1,
            'Missing actual native position coincidence')
    return x, y, pad_depth


def section(payload, owners, names, scalars, center):
    sketch = owners['Sketch3']
    labels = {row.offset: row.value for row in names}
    controls = []
    for object_id, label, kind in DIMENSIONS:
        found = [row for row in scalars if row.offset > sketch and row.object_id == object_id and labels.get(row.name_offset) == label]
        require(len(found) == 1, f'Missing owned counterbore dimension {label}')
        row = found[0]
        require(unpack_from('<BHI', payload, row.offset + 8) == (0, 0, object_id) and
                unpack_from('<HHHH', payload, row.offset + 29) == (0, kind, 0, 2),
                f'Counterbore dimension is not the qualified native drive {label}')
        controls.append(row.value)

    through, thickness, counterbore, recess = controls
    require(0 < through < counterbore and 0 < recess < thickness and close(thickness, center[2]),
            'Counterbore profile drives contradict the through-all Pad')
    expected = ((0, thickness), (through / 2, thickness), (through / 2, recess),
                (counterbore / 2, 0), (counterbore / 2, recess), (0, 0))
    vertices = []
    for displacement, (radius, depth) in enumerate(expected):
        count, actual_radius, actual_depth, role = unpack_from('<H2dH', payload, sketch + 419 + displacement * 162)
        require(count == 30 and role == (8 if displacement == 5 else 0) and
                close(actual_radius, radius) and close(actual_depth, depth),
                'The six native section vertices disagree with the driving dimensions')
        vertices.append((radius * 1000, depth * 1000))
    frame = object_at(payload, 'moFixedRefPlnData_c', sketch, len(payload))
    require(unpack_from('<6dB4d', payload, frame) == (*center, 1., 0., 0., 1, 0., 0., 1., -1.),
            'Unexpected native axial counterbore section frame')
    catalog = (native_string('ANSI Metric') + native_string('Socket Head Cap Screw - ANSI B18.3.1M')
               + native_string('M6'))
    require(payload.count(catalog, frame) == 1, 'Unexpected native counterbore standard or series')
    mode = native_string('') + pack('<2I', 1, 1) + native_string('CBORE for M6 SHCS')
    require(payload.count(mode, payload.index(catalog, frame)) == 1, 'Unqualified Hole Wizard end or counterbore mode')
    return {'through_diameter_mm': through * 1000, 'through_depth_mm': thickness * 1000,
            'counterbore_diameter_mm': counterbore * 1000, 'counterbore_depth_mm': recess * 1000,
            'vertices_mm': [vertices[index] for index in (5, 3, 4, 2, 1, 0)]}


def annotate_counterbore(tree, payload, names, scalars):
    nodes = tree['features'][-len(FEATURES):]
    if tuple(item['name'] for item in nodes) != FEATURES:
        return False
    outline, pad, sketch, profile, derived, hole = nodes
    if (hole.get('type') != 'HoleWzd' or hole.get('parents') != ['Sketch3', 'Boss-Extrude1']
            or pad.get('parents') != ['Sketch1'] or any(item.get('suppressed') for item in nodes)):
        return False
    try:
        owners = {}
        for name, identity in IDENTITIES.items():
            hits = [row.offset for row in names if row.value == name and row.object_id == identity]
            require(len(hits) == 1, 'Unexpected counterbore history identity')
            owners[name] = hits[0]
        alias, = unpack_from('<H', payload, owners['Sketch2'] - 2)
        alias_shift = alias - 0x80be
        require(alias_shift == 0 or (alias_shift == -1 and len(payload) == 49091),
                'Unmeasured native counterbore profile aliases')
        profile_tag = pack('<H', alias)
        for name, tag in (('Sketch2', profile_tag), ('Sketch3', profile_tag),
                          ('3DSketch1', declaration('mo3DProfileFeature_c')), ('Counterbore1', declaration('moHoleWzd_c'))):
            offset = owners[name]
            require(payload.startswith(tag + node_name(name), offset - len(tag)), 'Invalid native counterbore feature owner')
        require(owners['Sketch2'] < owners['Counterbore1'] < owners['3DSketch1'] < owners['Sketch3'],
                'Unrecognized native counterbore sketch order')
        projection = native_string('Point1@Origin')
        require(payload.count(projection, owners['Sketch1'], owners['Boss-Extrude1']) == 1, 'Missing native rectangle origin')
        projection_at = payload.index(projection, owners['Sketch1'], owners['Boss-Extrude1'])
        require(payload.count(coincidence(4, 0, alias_shift), projection_at, owners['Boss-Extrude1']) == 1 and
                outline['sketch']['points'][0]['at'] == [0., 0., 0.], 'Missing native rectangle corner coincidence')
        center = position(payload, owners, pad['depth'] / 1000, alias_shift)
        parameters = section(payload, owners, names, scalars, center)
        width, height = tuple(1000 * next(row['system_value'] for row in outline['dimensions'] if row['axis'] == axis)
                              for axis in ('x', 'y'))
        clearance = parameters['counterbore_diameter_mm'] / 2
        require(clearance < center[0] * 1000 < width - clearance and clearance < center[1] * 1000 < height - clearance,
                'The measured through counterbore is not enclosed by the supported plate')
    except (ValueError, IndexError, KeyError, StopIteration, TypeError, StructError):
        return False

    for item, parents in ((sketch, ['Boss-Extrude1']), (profile, ['Sketch2', 'Boss-Extrude1']), (derived, ['Sketch2']),
                          (hole, ['Sketch2', 'Sketch3', '3DSketch1', 'Boss-Extrude1'])):
        item['parents'] = parents
        item['native_object_id'] = IDENTITIES[item['name']]
    point = tuple(value * 1000 for value in center)
    outline['sketch']['corner_on_origin'] = True
    sketch.setdefault('sketch', {})['native_counterbore_position'] = point
    profile['sketch'] = {'native_counterbore_section': parameters}
    derived['sketch'] = {'native_counterbore_derived': point}
    hole['native_counterbore_parameters'] = parameters
    restored = {'Sketch2', 'Sketch3', '3DSketch1'}
    tree['errors'] = [error for error in tree['errors'] if error.get('where') not in restored]
    return True
