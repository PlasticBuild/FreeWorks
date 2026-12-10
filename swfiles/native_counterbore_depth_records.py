# SPDX-License-Identifier: LGPL-2.1-or-later
"""Write the measured through-all counterbore depth from the source native records."""

from hashlib import sha256
from math import isfinite
from pathlib import Path
from struct import pack_into, unpack_from
from xml.etree.ElementTree import fromstring

from .native_counterbore_write_records import (
    CENTRE, COUNTERBORE, COUNTERBORE_DEPTH_MM, HISTORY, KEYWORDS, PARTITION, PLATE, SOURCE_SHA256, THROUGH,
    encode_partition, graph_differences, keyword_previous_text, near, partition_graph, require, tools, vector_near,
)


SOURCE_LAYOUTS = {
    SOURCE_SHA256: (COUNTERBORE_DEPTH_MM, 0),
    'b40642c360881df57a808ac3bf8c86ced6682a49d4628f9dd518fda9c5bce698': (6.875, 15),
}
REPLACEMENTS = (HISTORY, PARTITION, KEYWORDS)
RF_DEPTH = (21497, 21821, 38504, 41894, 41942, 44820, 44868, 46297, 46321, 46459, 46483)
DIMENSION_LABEL = "C'Bore Depth"
EDGE_FIELDS = ('point_1', 'point_2')


def validate_depth(depth_mm):
    require(isfinite(depth_mm) and 0 < depth_mm < PLATE[2],
            'Counterbore depth must be positive and smaller than the Pad thickness')


def history_edit(data, old, new, displacement):
    require(len(data) == 49076 + displacement and data.count(b'moHoleWzd_c') == 1,
            'Unexpected native counterbore depth history framing')
    result = bytearray(data)
    for offset in RF_DEPTH:
        at = offset + displacement
        require(near(unpack_from('<d', data, at)[0], old), f'Unmeasured recess depth at byte {at}')
        pack_into('<d', result, at, new)
    return bytes(result)


def keyword_edit(data, old, new):
    offset = data.index(b'<?xml')
    tree = fromstring(data[offset:])
    wizard = tree.find("./HoleWizard[@Name='Counterbore1']")
    sketch = tree.find("./Sketch[@Name='Sketch3']")
    require(wizard is not None and sketch is not None and wizard.get('id') == '39' and
            sketch.get('id') == '36' and wizard.get('DissectableChildren') == '36',
            'Unexpected counterbore depth dimension owners')
    row, = [entry for entry in sketch.findall('./Dimension') if entry.get('Name') == DIMENSION_LABEL]
    previous = keyword_previous_text(row.text,old)
    updated = f'{new / .0254:.2f}'
    prefix = b'<Dimension Name="C\'Bore Depth">'
    literal = prefix + previous.encode('ascii') + b'</Dimension>'
    begin = data.index(b'<Sketch id="36" Name="Sketch3"', offset)
    end = data.index(b'</Sketch>', begin)
    require(data.count(literal) == 1 and literal in data[begin:end], 'Unbound Sketch3 counterbore depth label')
    return data.replace(literal, prefix + updated.encode('ascii') + b'</Dimension>', 1)


def depth_roles(graph, expanded, depth_m):
    require(len(expanded) == 10689 and len(graph.nodes) == 289, 'Unexpected primary Parasolid graph')
    kinds = {kind: [node for node in graph.nodes.values() if node.kind == kind]
             for kind in (12, 13, 14, 31, 50, 51, 133)}
    require(tuple(map(len, kinds.values())) == (1, 2, 9, 4, 7, 2, 12),
            'Unexpected nine-face counterbore topology')
    top = PLATE[2] / 1000
    shoulder = top - depth_m
    axis = (0.0, 0.0, 1.0)
    changes = []
    for radius, other_height in ((THROUGH / 2, 0.0), (COUNTERBORE / 2, top)):
        for height in (shoulder, other_height):
            circle, = [node for node in kinds[31] if near(graph.value(node, 'radius'), radius)
                       and vector_near(graph.value(node, 'centre'), (*CENTRE, height))
                       and vector_near(graph.value(node, 'normal'), axis)]
            edge_point = (CENTRE[0] + radius, CENTRE[1], height)
            edge, = [node for node in kinds[133] if all(
                vector_near(graph.value(node, field), edge_point) for field in EDGE_FIELDS)]
            if height == shoulder:
                changes.append((circle.identity.target, 'centre'))
                changes.extend((edge.identity.target, field) for field in EDGE_FIELDS)
        cylinder, = [node for node in kinds[51] if near(graph.value(node, 'radius'), radius)
                     and vector_near(graph.value(node, 'pvec'), (*CENTRE, top))
                     and vector_near(graph.value(node, 'axis'), axis)]
        require(cylinder.identity.target > 0, 'Missing native counterbore cylinder')
    planes = [node for node in kinds[50] if abs(graph.value(node, 'normal')[2]) > 1 - 1e-12]
    require(len(planes) == 3 and all(near(value, expected) for value, expected in zip(
        sorted(graph.value(node, 'pvec')[2] for node in planes), (0., shoulder, top), strict=True)),
        'Unexpected counterbore shoulder or plate surfaces')
    point = (CENTRE[0] + THROUGH / 2, CENTRE[1], shoulder)
    plane, = [node for node in planes if vector_near(graph.value(node, 'pvec'), point)]
    changes.append((plane.identity.target, 'pvec'))
    return changes


def partition_edit(xt, data, old, new):
    _, graph_codec = tools()
    graph, expanded, tail = partition_graph(xt, data)
    fields = depth_roles(graph, expanded, old)
    edited = graph_codec['decode'](xt, expanded)
    new_height = PLATE[2] / 1000 - new
    for key, field in fields:
        node = edited.nodes[key]
        x, y, _ = edited.value(node, field)
        edited.set_value(node, field, [x, y, new_height])
    changes = graph_differences(graph, edited)
    require(sorted((key, field) for key, field, _, _ in changes) == sorted(fields),
            'Native depth edit changed fields outside the measured shoulder')
    updated, raw = encode_partition(xt, edited, expanded, tail)
    reopened, uncompressed, reopened_tail = partition_graph(xt, updated)
    require(reopened.nodes == edited.nodes and uncompressed == raw and reopened_tail == tail and
            depth_roles(reopened, uncompressed, new) == fields, 'The new counterbore depth failed exact graph readback')
    return updated


def build(archive, xt, depth_mm):
    validate_depth(depth_mm)
    layout = SOURCE_LAYOUTS.get(sha256(archive.data).hexdigest())
    require(layout is not None, 'Depth Save As requires a measured native counterbore source')
    old_mm, displacement = layout
    old, new = old_mm / 1000, depth_mm / 1000
    if near(old, new):
        return archive.data

    codec, _ = tools()
    base = {name: stream.expanded for name, stream in archive.streams.items()}
    require(all(name in base for name in REPLACEMENTS), 'The native source lost a counterbore stream')
    edits = {
        HISTORY: history_edit(base[HISTORY], old, new, displacement),
        KEYWORDS: keyword_edit(base[KEYWORDS], old, new),
        PARTITION: partition_edit(xt, base[PARTITION], old, new),
    }
    data = codec['rewrite_archive'](archive, edits, relocate=True)
    verified = codec['parse_archive'](data)
    require(verified.streams.keys() == base.keys() and all(
        stream.expanded == edits.get(name, base[name]) for name, stream in verified.streams.items()),
        'Counterbore depth archive failed exact stream readback')
    return data


def write(archive, target, xt, depth_mm):
    data = build(archive, xt, depth_mm)
    with Path(target).open('xb') as destination:
        destination.write(data)
