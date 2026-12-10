# SPDX-License-Identifier: LGPL-2.1-or-later
"""Update coupled Hole Wizard parameters in one native counterbore archive."""

from math import isfinite
from pathlib import Path
from typing import NamedTuple

from . import native_counterbore_depth_records as depth_records
from . import native_counterbore_through_records as through_records
from . import native_counterbore_write_records as outer_records
from .native_counterbore_pmi import PMI, rewrite_pmi
from .native_counterbore_write_records import (
    CENTRE, HISTORY, KEYWORDS, PARTITION, PLATE, encode_partition, graph_differences,
    near, partition_graph, require, tools, vector_near,
)


class Dimensions(NamedTuple):
    through: float
    recess: float
    depth: float


def source_layout(archive, xt):
    from .native_counterbore_layout import inspect_layout

    return inspect_layout({name: item.expanded for name, item in archive.streams.items()}, xt)


def validate_dimensions(values):
    through, recess, depth = values
    require(all(map(isfinite, values)), 'Native counterbore dimensions must be finite')
    x, y = outer_records.AXIS
    require(0 < through < recess and recess / 2 < min(x, y, PLATE[0] - x, PLATE[1] - y),
            'The through hole and counterbore must fit inside each other and the plate')
    depth_records.validate_depth(depth)


def geometry(graph, expanded, dimensions):
    require(len(expanded) == 10689 and len(graph.nodes) == 289, 'Unexpected native counterbore graph size')
    kinds = {kind: [node for node in graph.nodes.values() if node.kind == kind]
             for kind in (12, 13, 14, 31, 50, 51, 133)}
    require(tuple(map(len, kinds.values())) == (1, 2, 9, 4, 7, 2, 12),
            'Unexpected native counterbore topology')
    top = PLATE[2] / 1000
    shoulder = top - dimensions.depth / 1000
    axis = (0., 0., 1.)
    measures = {}
    for role, diameter, end in (('through', dimensions.through, 0.), ('recess', dimensions.recess, top)):
        radius = diameter / 2000
        end_point = CENTRE[0] + radius, CENTRE[1]
        cylinder, = [node for node in kinds[51] if near(graph.value(node, 'radius'), radius)
                     and vector_near(graph.value(node, 'pvec'), (*CENTRE, top))
                     and vector_near(graph.value(node, 'axis'), axis)]
        measures[(role, 'cylinder')] = cylinder.identity.target
        for side, z in (('shoulder', shoulder), ('end', end)):
            circle, = [node for node in kinds[31] if near(graph.value(node, 'radius'), radius)
                       and vector_near(graph.value(node, 'centre'), (*CENTRE, z))
                       and vector_near(graph.value(node, 'normal'), axis)]
            edge, = [node for node in kinds[133] if all(
                vector_near(graph.value(node, field), (*end_point, z))
                for field in ('point_1', 'point_2'))]
            measures[(role, side, 'circle')] = circle.identity.target
            measures[(role, side, 'edge')] = edge.identity.target
    horizontal = [node for node in kinds[50] if abs(graph.value(node, 'normal')[2]) > 1 - 1e-12]
    require(len(horizontal) == 3 and all(near(a, b) for a, b in zip(
        sorted(graph.value(node, 'pvec')[2] for node in horizontal), (0., shoulder, top), strict=True)),
        'Unexpected native counterbore end planes')
    plane, = [node for node in horizontal if vector_near(graph.value(node, 'pvec'),
              (CENTRE[0] + dimensions.through / 2000, CENTRE[1], shoulder))]
    measures[('shoulder', 'plane')] = plane.identity.target
    return measures


def partition_edit(xt, data, previous, updated):
    _, graph_codec = tools()
    graph, raw, tail = partition_graph(xt, data)
    roles = geometry(graph, raw, previous)
    changed = graph_codec['decode'](xt, raw)
    fields = set()
    depth_changed = updated.depth != previous.depth
    shoulder = PLATE[2] / 1000 - updated.depth / 1000

    def set_value(key, field, value):
        changed.set_value(changed.nodes[key], field, value)
        fields.add((key, field))

    for role in ('through', 'recess'):
        radius = getattr(updated, role) / 2000
        diameter_changed = getattr(updated, role) != getattr(previous, role)
        if diameter_changed:
            set_value(roles[(role, 'cylinder')], 'radius', radius)
        for side in ('shoulder', 'end'):
            circle = roles[(role, side, 'circle')]
            edge = roles[(role, side, 'edge')]
            move_shoulder = side == 'shoulder' and depth_changed
            if diameter_changed:
                set_value(circle, 'radius', radius)
            if move_shoulder:
                x, y, _ = graph.value(graph.nodes[circle], 'centre')
                set_value(circle, 'centre', [x, y, shoulder])
            if diameter_changed or move_shoulder:
                for field in ('point_1', 'point_2'):
                    x, y, z = graph.value(graph.nodes[edge], field)
                    set_value(edge, field, [CENTRE[0] + radius if diameter_changed else x,
                                            y, shoulder if move_shoulder else z])
    if updated.through != previous.through or depth_changed:
        key = roles[('shoulder', 'plane')]
        x, y, z = graph.value(graph.nodes[key], 'pvec')
        set_value(key, 'pvec', [CENTRE[0] + updated.through / 2000 if updated.through != previous.through else x,
                                y, shoulder if depth_changed else z])
    require({(key, field) for key, field, _, _ in graph_differences(graph, changed)} == fields,
            'Native counterbore edit changed an unmeasured graph field')
    partition, edited = encode_partition(xt, changed, raw, tail)
    readback, reopened, unmodified_tail = partition_graph(xt, partition)
    require(reopened == edited and unmodified_tail == tail and geometry(readback, reopened, updated) == roles,
            'The edited native counterbore did not retain its precise edge and solid geometry')
    return partition


def build(archive, xt, updated):
    validate_dimensions(updated)
    layout = source_layout(archive, xt)
    previous, displacement = layout.dimensions, layout.displacement
    updated = Dimensions(*(a if abs(a - b) <= 1e-9 else b for a, b in zip(previous, updated, strict=True)))
    if previous == updated:
        return archive.data

    codec, _ = tools()
    original = {name: row.expanded for name, row in archive.streams.items()}
    history, keywords = original[HISTORY], original[KEYWORDS]
    for field, edit_history, edit_keyword in (
        ('through', through_records.history_edit, through_records.keyword_edit),
        ('recess', outer_records.history_diameter, outer_records.keywords_diameter),
        ('depth', depth_records.history_edit, depth_records.keyword_edit),
    ):
        old, new = getattr(previous, field) / 1000, getattr(updated, field) / 1000
        if old == new:
            continue
        history = edit_history(history, old, new, displacement)
        keywords = edit_keyword(keywords, old, new)
    pmi = rewrite_pmi(original[PMI], {'through': updated.through / 1000,
                                    'counterbore': updated.recess / 1000, 'depth': updated.depth / 1000})
    edits = {HISTORY: history, KEYWORDS: keywords, PMI: pmi,
             PARTITION: partition_edit(xt, original[PARTITION], previous, updated)}
    result = codec['rewrite_archive'](archive, edits, relocate=True)
    readback = codec['parse_archive'](result)
    require(readback.streams.keys() == original.keys() and all(
        row.expanded == edits.get(name, original[name]) for name, row in readback.streams.items()),
        'Native counterbore archive readback failed')
    verified = source_layout(readback, xt)
    require(all(abs(a - b) <= 1e-9 for a, b in zip(verified.dimensions, updated, strict=True)),
            'The new counterbore dimensions did not survive native layout readback')
    return result


def write(archive, target, xt, updated):
    result = build(archive, xt, updated)
    with Path(target).open('xb') as stream:
        stream.write(result)
