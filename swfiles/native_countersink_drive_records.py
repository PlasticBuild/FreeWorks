# SPDX-License-Identifier: LGPL-2.1-or-later
"""Write the measured native Countersink Wizard drives and its precise solid."""

from decimal import Decimal, localcontext
from math import isfinite, radians
from pathlib import Path
from re import fullmatch
from struct import pack_into, unpack_from
from typing import NamedTuple
from xml.etree.ElementTree import fromstring
from xml.sax.saxutils import escape

from .native_counterbore_pmi import PMI, caption_offset
from .native_counterbore_write_records import (
    AXIS, CENTRE, HISTORY, KEYWORDS, PARTITION, PLATE, encode_partition,
    graph_differences, keyword_previous_text, near, partition_graph, require, tools, vector_near,
)
from .native_countersink_records import CAPTIONS, GHOST, HEIGHT, SIN_HALF, TAN_HALF, guard_ghost


class Dimensions(NamedTuple):
    through: float
    mouth: float
    angle: float


class Profile(NamedTuple):
    through: float
    mouth: float
    angle: float
    sine: float
    cosine: float
    tangent: float
    depth: float


def profile(values):
    through, mouth = values.through / 1000, values.mouth / 1000
    angle = radians(values.angle)
    if values.angle == 90.0:
        sine, cosine, tangent = SIN_HALF, float.fromhex('0x1.6a09e667f3bcdp-1'), TAN_HALF
    else:
        # Evaluate deterministically from the binary angle stored in the history.
        with localcontext() as context:
            context.prec = 50
            half = Decimal.from_float(angle / 2)
            square = half * half
            sin_term, cos_term = half, Decimal(1)
            sin_total, cos_total = sin_term, cos_term
            for index in range(1, 32):
                two = 2 * index
                sin_term *= -square / (two * (two + 1))
                cos_term *= -square / ((two - 1) * two)
                sin_total += sin_term
                cos_total += cos_term
            sine, cosine, tangent = float(sin_total), float(cos_total), float(sin_total / cos_total)
    return Profile(through, mouth, angle, sine, cosine, tangent, (mouth - through) / (2 * tangent))


def validate_dimensions(values):
    require(all(map(isfinite, values)), 'The countersink dimensions must be finite')
    through, mouth, angle = values
    x, y = AXIS
    clearance = min(x, y, PLATE[0] - x, PLATE[1] - y)
    require(0 < through < mouth < 2 * clearance and 0 < angle < 180,
            'The countersink must have a valid cone and fit within the original Pad')
    require(0 < profile(values).depth < HEIGHT, 'The countersink cone must end inside the Pad')


def history_fields(value):
    through, mouth = value.through, value.mouth
    return (
        ((40388, 45875, 45899, 50259), through),
        ((21469, 21935, 45705, 45729, 47148, 50113), through / 2),
        ((22097, 45657, 45681, 50065), -through / 2),
        ((41288, 48781, 48805), mouth),
        ((21631, 47100, 48563, 48587, 50089), mouth / 2),
        ((22239, 48611, 48635, 50041), -mouth / 2),
        ((21477, 22105, 45689, 45737, 50073, 50121), value.depth),
        ((41741, 50283), value.angle),
        ((50708,), value.sine),
        ((50684,), -value.sine),
        ((50692, 50716), -value.cosine),
        ((50145,), mouth / (2 * value.tangent)),
        ((50732, 50748), through / (2 * value.sine)),
        ((50740, 50756), mouth / (2 * value.sine)),
    )


def qualify_history(data, values, shift):
    require(len(data) == 52921 + shift and abs(shift) < 1024 and data.count(b'moHoleWzd_c') == 1,
            'Unexpected native countersink history framing')
    for positions, expected in history_fields(profile(values)):
        for at in positions:
            address = at + shift
            require(near(unpack_from('<d', data, address)[0], expected),
                    f'Unexpected native countersink value at byte {address}')


def history_edit(data, previous, updated, shift):
    qualify_history(data, previous, shift)
    changed = bytearray(data)
    for (positions, old), (_, new) in zip(
        history_fields(profile(previous)), history_fields(profile(updated)), strict=True
    ):
        if old != new:
            for at in positions:
                pack_into('<d', changed, at + shift, new)
    history = bytes(changed)
    qualify_history(history, updated, shift)
    return history


def keyword_edit(data, previous, updated):
    xml = data.index(b'<?xml')
    root = fromstring(data[xml:])
    wizard = root.find("./HoleWizard[@Name='Countersink1']")
    section = root.find("./Sketch[@Name='Sketch3']")
    require(wizard is not None and wizard.get('id') == '39'
            and (wizard.get('DissectableChildren') or '').split() == ['36']
            and section is not None and section.get('id') == '36',
            'Unexpected native countersink dimension owners')
    rows = (
        ('Thru Hole Dia.', previous.through, updated.through),
        ("Near C'Sink Dia.", previous.mouth, updated.mouth),
        ("Near C'Sink Angle", previous.angle, updated.angle),
    )
    for label, before, after in rows:
        row, = [item for item in section.findall('Dimension') if item.get('Name') == label]
        original = row.text or ''
        if label.endswith('Angle'):
            number = fullmatch(r'(\d+)(?:\.(\d{1,8}))?°', original)
            require(number is not None and abs(float(original[:-1]) - before) <=
                    .5 * 10 ** -len(number[2] or '') + 1e-9,
                    'Unexpected native countersink angle label')
            text = f'{after:.2f}'.rstrip('0').rstrip('.') + '°'
        else:
            keyword_previous_text(original, before / 1000, '<MOD-DIAM>')
            text = f'<MOD-DIAM>{round(after / 25.4 * 100) / 100:.2f}'
        prefix = f'<Dimension Name="{label}">'.encode()
        old_row = prefix + escape(original).encode() + b'</Dimension>'
        begin = data.index(b'<Sketch id="36" Name="Sketch3"', xml)
        end = data.index(b'</Sketch>', begin)
        require(data.count(old_row) == 1 and old_row in data[begin:end],
                'Unbound native countersink keyword row')
        if before != after:
            data = data.replace(old_row, prefix + escape(text).encode() + b'</Dimension>', 1)
    return data


def pmi_edit(data, previous, updated):
    require(len(data) == 12288 and data.startswith(b"unqlite\xdb|'\x12"),
            'Unexpected native countersink PMI pages')
    addresses = tuple(caption_offset(data, *caption) for caption in CAPTIONS)
    old, new = profile(previous), profile(updated)
    source_values = (old.through, HEIGHT, old.mouth, old.angle)
    target_values = (new.through, HEIGHT, new.mouth, new.angle)
    changed = bytearray(data)
    for address, before, after in zip(addresses, source_values, target_values, strict=True):
        require(near(unpack_from('>d', data, address)[0], before), 'Unexpected native countersink PMI value')
        if before != after:
            pack_into('>d', changed, address, after)
    return bytes(changed)


def geometry(graph, expanded, values):
    term = profile(values)
    require(len(expanded) == 10006 and len(graph.nodes) == 269, 'Unexpected native countersink graph size')
    kinds = {kind: [node for node in graph.nodes.values() if node.kind == kind]
             for kind in (12, 13, 14, 31, 50, 51, 52, 133)}
    require(tuple(map(len, kinds.values())) == (1, 2, 8, 3, 6, 1, 1, 11),
            'Expected the original eight-face native countersink topology')
    axis = (0., 0., 1.)
    roles = {}
    for role, radius, height in (
        ('bottom', term.through / 2, 0.),
        ('junction', term.through / 2, HEIGHT - term.depth),
        ('mouth', term.mouth / 2, HEIGHT),
    ):
        circle, = [node for node in kinds[31] if near(graph.value(node, 'radius'), radius)
                   and vector_near(graph.value(node, 'centre'), (*CENTRE, height))
                   and vector_near(graph.value(node, 'normal'), axis)]
        edge, = [node for node in kinds[133] if graph.value(node, 'basis_curve').target == circle.identity.target
                 and all(vector_near(graph.value(node, field), (CENTRE[0] + radius, CENTRE[1], height))
                         for field in ('point_1', 'point_2'))]
        roles[role] = circle.identity.target
        roles[role + '_edge'] = edge.identity.target
    cylinder, = kinds[51]
    cone, = kinds[52]
    for name, node, radius in (('cylinder', cylinder, term.through / 2), ('cone', cone, term.mouth / 2)):
        require(near(graph.value(node, 'radius'), radius)
                and vector_near(graph.value(node, 'pvec'), (*CENTRE, HEIGHT))
                and vector_near(graph.value(node, 'axis'), axis), 'Unexpected native countersink surface')
        roles[name] = node.identity.target
    require(vector_near(graph.value(cone, 'x_axis'), (1., 0., 0.))
            and near(graph.value(cone, 'sin_half_angle'), term.sine)
            and near(graph.value(cone, 'cos_half_angle'), term.cosine), 'Unexpected native cone angle')
    require({graph.value(node, 'surface').target for node in kinds[14]} ==
            {node.identity.target for node in (*kinds[50], cylinder, cone)}, 'Unexpected native face bindings')
    bounds = set()
    limits = tuple(mm / 1000 for mm in PLATE)
    for plane in kinds[50]:
        normal, point = (graph.value(plane, field) for field in ('normal', 'pvec'))
        at, = [index for index, coordinate in enumerate(normal) if near(abs(coordinate), 1.)]
        side, = [index for index, value in enumerate((0., limits[at])) if near(point[at], value)]
        require(all(-1e-12 <= coordinate <= limit + 1e-12 for coordinate, limit in zip(point, limits, strict=True)),
                'Native countersink face lies outside the original Pad')
        bounds.add((at, side))
    require(len(bounds) == 6, 'Unexpected native countersink Pad bounds')
    return roles


def partition_edit(xt, data, ghost, previous, updated):
    _, codec = tools()
    original, expanded, tail = partition_graph(xt, data)
    guard_ghost(ghost, expanded)
    roles = geometry(original, expanded, previous)
    old, new = profile(previous), profile(updated)
    graph = codec['decode'](xt, expanded)
    changes = {}
    through_changed = old.through != new.through
    mouth_changed = old.mouth != new.mouth
    depth_changed = old.depth != new.depth
    if through_changed:
        for role in ('bottom', 'junction', 'cylinder'):
            changes[roles[role], 'radius'] = new.through / 2
    if mouth_changed:
        for role in ('mouth', 'cone'):
            changes[roles[role], 'radius'] = new.mouth / 2
    if old.angle != new.angle:
        changes[roles['cone'], 'sin_half_angle'] = new.sine
        changes[roles['cone'], 'cos_half_angle'] = new.cosine
    junction = HEIGHT - new.depth
    if depth_changed:
        changes[roles['junction'], 'centre'] = [*CENTRE, junction]
    for role, radius, move_radial, move_axial in (
        ('bottom_edge', new.through / 2, through_changed, False),
        ('junction_edge', new.through / 2, through_changed, depth_changed),
        ('mouth_edge', new.mouth / 2, mouth_changed, False),
    ):
        if move_radial or move_axial:
            identity = roles[role]
            for field in ('point_1', 'point_2'):
                x, y, z = original.value(original.nodes[identity], field)
                changes[identity, field] = [CENTRE[0] + radius if move_radial else x, y,
                                            junction if move_axial else z]
    for (identity, field), value in changes.items():
        graph.set_value(graph.nodes[identity], field, value)
    actual = {(identity, field) for identity, field, _, _ in graph_differences(original, graph)}
    require(actual <= changes.keys(), 'Countersink geometry changed outside the measured surfaces and rims')
    partition, raw = encode_partition(xt, graph, expanded, tail)
    readback, checked, remaining = partition_graph(xt, partition)
    require(checked == raw and remaining == tail and geometry(readback, checked, updated) == roles,
            'The countersink geometry failed exact native readback')
    return partition


def build(archive, xt, previous, updated, shift):
    validate_dimensions(previous)
    validate_dimensions(updated)
    updated = Dimensions(*(before if abs(before - after) <= 1e-9 else after
                           for before, after in zip(previous, updated, strict=True)))
    if previous == updated:
        return archive.data
    codec, _ = tools()
    base = {name: record.expanded for name, record in archive.streams.items()}
    edits = {
        HISTORY: history_edit(base[HISTORY], previous, updated, shift),
        KEYWORDS: keyword_edit(base[KEYWORDS], previous, updated),
        PMI: pmi_edit(base[PMI], previous, updated),
        PARTITION: partition_edit(xt, base[PARTITION], base[GHOST], previous, updated),
    }
    result = codec['rewrite_archive'](archive, edits, relocate=True)
    readback = codec['parse_archive'](result)
    require({name: row.expanded for name, row in readback.streams.items()} == {**base, **edits},
            'The native countersink archive failed exact readback')
    return result


def write(archive, target, xt, previous, updated, shift):
    data = build(archive, xt, previous, updated, shift)
    with Path(target).open('xb') as destination:
        destination.write(data)
