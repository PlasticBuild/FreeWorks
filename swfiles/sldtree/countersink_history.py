"""Decode the measured ANSI Metric M6 through-all Countersink Wizard."""

from math import degrees, pi, tan
from struct import error as StructError, pack, unpack_from
from zlib import decompressobj, error as CompressionError

from .container import ZLB_GUID
from .counterbore_history import close, coincidence, native_string, object_at, position, require
from .selected_contour_records import declaration, node_name


FEATURES = ('Sketch1', 'Boss-Extrude1', 'Sketch2', 'Sketch3', '3DSketch1', 'Countersink1')
IDENTITIES = dict(zip(FEATURES, (26, 34, 35, 36, 37, 39), strict=True))
DIMENSIONS = ((38, 'Thru Hole Dia.', 41), (41, 'Thru Hole Depth', 1),
              (44, "Near C'Sink Dia.", 41), (47, "Near C'Sink Angle", 2))


def check_framing(payload, owners):
    placed, hole, derived, section = (owners[name] for name in ('Sketch2', 'Countersink1', '3DSketch1', 'Sketch3'))
    # The compressed Sketch2 cache changes size on native save. The typed tail
    # after that cache keeps the same feature order and owner-relative spans.
    start = placed + 673
    kind, span, guid, expanded, packed = unpack_from('<2I16s2I', payload, start)
    end = start + 32 + packed
    require((kind, guid, expanded) == (4, ZLB_GUID, 2250) and span == packed + 32 and hole == end + 1805,
            'Unexpected native countersink position-cache framing')
    decoder = decompressobj()
    cache = decoder.decompress(payload[start+32:end], expanded+1)
    require(decoder.eof and not decoder.unused_data and not decoder.unconsumed_tail and len(cache) == expanded,
            'Invalid native countersink position cache')
    require((derived-hole, section-derived, len(payload)-section) == (84, 1342, 32177),
            'Unexpected native countersink feature-tail framing')


def section(payload, owners, names, scalars, center):
    sketch = owners['Sketch3']
    labels = {row.offset: row.value for row in names}
    drives = []
    for object_id, label, kind in DIMENSIONS:
        fields = [row for row in scalars if row.offset > sketch and row.object_id == object_id and labels.get(row.name_offset) == label]
        require(len(fields) == 1, f'Missing countersink driving dimension {label}')
        field = fields[0]
        require(unpack_from('<BHI', payload, field.offset + 8) == (0, 0, object_id) and
                unpack_from('<4H', payload, field.offset + 29) == (0, kind, 0, 2),
                f'Unmeasured countersink dimension owner or driving form {label}')
        drives.append(field.value)
    through, height, mouth, angle = drives
    require(0 < through < mouth and 0 < angle < pi and close(height, center[2]),
            'Countersink dimensions disagree with the through-all Pad')
    junction = (mouth - through) / (2 * tan(angle / 2))
    require(0 < junction < height, 'Countersink cone does not end inside the measured part')
    for offset, x, y, role in (
        (419, 0, height, 0x20000), (723, through / 2, junction, 0x20000), (885, mouth / 2, 0, 0x20000),
        (1351, -through / 2, junction, 0x10000), (1493, -mouth / 2, 0, 0x10000),
    ):
        code, saved_x, saved_y, saved_role = unpack_from('<H2dI', payload, sketch + offset)
        require((code, saved_role) == (30, role) and close(saved_x, x) and close(saved_y, y),
                'Native countersink section points disagree with the driving dimensions')

    frame = object_at(payload, 'moFixedRefPlnData_c', sketch, len(payload))
    require(unpack_from('<6dB4d', payload, frame) == (*center, 1., 0., 0., 1, 0., 0., 1., -1.),
            'Unexpected native countersink section frame')
    catalog = (native_string('ANSI Metric') + native_string('Socket Countersunk Head Cap Screw - ANSI B18.3.5M')
               + native_string('M6'))
    require(payload.count(catalog, frame) == 1, 'Unmeasured countersink standard or series')
    mode = native_string('') + pack('<2I', 1, 1) + native_string('CSK for M6 SFHCS') + native_string('') + pack('<2I', 1, 35)
    require(payload.count(mode, payload.index(catalog, frame)) == 1, 'Unsupported countersink end mode')
    vertices = [(0, 0), (mouth / 2, 0), (through / 2, junction), (through / 2, height), (0, height)]
    return {'through_diameter_mm': through * 1000, 'through_depth_mm': height * 1000,
            'countersink_diameter_mm': mouth * 1000, 'countersink_angle_deg': degrees(angle),
            'vertices_mm': [(x * 1000, y * 1000) for x, y in vertices]}


def annotate_countersink(tree, payload, names, scalars):
    nodes = tree['features'][-len(FEATURES):]
    if tuple(item['name'] for item in nodes) != FEATURES:
        return False
    outline, pad, placed, profile, derived, hole = nodes
    if (hole.get('type') != 'HoleWzd' or hole.get('parents') != ['Sketch3', 'Boss-Extrude1'] or
            pad.get('parents') != ['Sketch1'] or any(item.get('suppressed') for item in nodes)):
        return False
    try:
        owners = {}
        for name, identity in IDENTITIES.items():
            hits = [record.offset for record in names if record.value == name and record.object_id == identity]
            require(len(hits) == 1, 'Unexpected native countersink history identity')
            owners[name] = hits[0]
        for name, tag in (('Sketch2', b'\xbe\x80'), ('Sketch3', b'\xbe\x80'),
                          ('3DSketch1', declaration('mo3DProfileFeature_c')), ('Countersink1', declaration('moHoleWzd_c'))):
            off = owners[name]
            require(payload.startswith(tag + node_name(name), off - len(tag)), 'Invalid native countersink owner')
        check_framing(payload, owners)
        projection = native_string('Point1@Origin')
        require(payload.count(projection, owners['Sketch1'], owners['Boss-Extrude1']) == 1, 'Missing native rectangle origin')
        projected = payload.index(projection, owners['Sketch1'], owners['Boss-Extrude1'])
        require(payload.count(coincidence(4, 0, 0), projected, owners['Boss-Extrude1']) == 1 and
                outline['sketch']['points'][0]['at'] == [0., 0., 0.], 'Missing native rectangle corner coincidence')
        center = position(payload, owners, pad['depth'] / 1000, 0, hole_name='Countersink1')
        parameters = section(payload, owners, names, scalars, center)
        width, length = (1000 * next(row['system_value'] for row in outline['dimensions'] if row['axis'] == axis)
                         for axis in ('x', 'y'))
        clearance = parameters['countersink_diameter_mm'] / 2
        require(clearance < center[0] * 1000 < width - clearance and clearance < center[1] * 1000 < length - clearance,
                'Native countersink is not enclosed by the measured plate')
    except (ValueError, IndexError, KeyError, StopIteration, TypeError, StructError, CompressionError):
        return False

    for item, parents in ((placed, ['Boss-Extrude1']), (profile, ['Sketch2', 'Boss-Extrude1']), (derived, ['Sketch2']),
                          (hole, ['Sketch2', 'Sketch3', '3DSketch1', 'Boss-Extrude1'])):
        item.update(parents=parents, native_object_id=IDENTITIES[item['name']])
    point = tuple(value * 1000 for value in center)
    outline['sketch']['corner_on_origin'] = True
    placed.setdefault('sketch', {})['native_countersink_position'] = point
    profile['sketch'] = {'native_countersink_section': parameters}
    derived['sketch'] = {'native_countersink_derived': point}
    hole['native_countersink_parameters'] = parameters
    resolved = {'Sketch2', 'Sketch3', '3DSketch1'}
    tree['errors'] = [entry for entry in tree['errors'] if entry.get('where') not in resolved]
    return True
