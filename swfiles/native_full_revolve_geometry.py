# SPDX-License-Identifier: LGPL-2.1-or-later
"""Emit a typed primary frame for the measured rounded revolve transition."""

from collections import Counter
from functools import lru_cache
import json
from math import isfinite
from pathlib import Path
from struct import error as StructError

from . import native_full_revolve_topology as topology
from . import native_partial_revolve_geometry as partial
from .native_partial_revolve_geometry import require


HERE = Path(__file__).resolve().parent
START, END = topology.START, topology.END
edge = topology.edge_role

SURFACES = {(74, 2): 7, (74, 3): 42, (74, 4): 139, (74, 5): 133, (74, 6): 140,
            START: 145, END: 138}
RINGS = {edge((74, 2), (74, 6)): 8, edge((74, 2), (74, 3)): 43,
         edge((74, 3), (74, 4)): 119, edge((74, 4), (74, 5)): 118,
         edge((74, 5), (74, 6)): 117}
MERIDIANS = {
    START: {2: 102, 3: 104, 4: 105, 5: 106, 6: 100},
    END: {2: 108, 3: 110, 4: 112, 5: 115, 6: 107},
}
CURVES = {**RINGS, **{edge(cap, (74, segment)): node
                      for cap, segments in MERIDIANS.items() for segment, node in segments.items()}}
POINTS = {
    (START, edge((74, 2), (74, 6))): 81, (END, edge((74, 2), (74, 6))): 68,
    (START, edge((74, 2), (74, 3))): 78, (END, edge((74, 2), (74, 3))): 67,
    (START, edge((74, 3), (74, 4))): 76, (END, edge((74, 3), (74, 4))): 66,
    (START, edge((74, 4), (74, 5))): 74, (END, edge((74, 4), (74, 5))): 44,
    (START, edge((74, 5), (74, 6))): 71, (END, edge((74, 5), (74, 6))): 9,
}
# Producer payload, independent face revision, downstream epoch, unchanged epoch.
FACE_ATTRIBUTES = {
    START: (151, 152, 185, 148), END: (155, 156, 158, 153),
    (74, 2): (177, 178, 180, 181), (74, 3): (172, 173, 175, 176),
    (74, 4): (165, 166, 168, 170), (74, 5): (160, 161, 163, 137),
    (74, 6): (182, 183, 184, 144),
}
# For both observed partial turns, the high word of SWEntUnchanged combines
# BODY_MATCH with a stable face role offset. The low word is the axis revision.
FACE_EPOCH_OFFSETS = {
    START: 89, END: 2, (74, 2): 109, (74, 3): 104, (74, 4): 99, (74, 5): 43, (74, 6): 114,
}
BODY_ATTRIBUTES = {
    "SDL/TYSA_TRANSLUCENCY_2": 37, "ENT_TIME_STAMP_2001": 193, "ATOM_ID_2001": 194,
    "LAST_BODY_MODIFYING_FEATURE_ID": 195, "SWIMPLICITBODYNAME_ID_U": 196,
    "BODY_MATCH": 197, "BODY_IN_LIGHTWEIGHT_PERM": 198, "SDL/TYSA_COLOUR_2": 199,
}
SURFACE_KINDS = {(74, 2): 50, (74, 3): 51, (74, 4): 54, (74, 5): 50, (74, 6): 51,
                 START: 50, END: 50}
CURVE_KINDS = {role: 31 if role in RINGS or (74, 4) in role else 30 for role in CURVES}
GEOMETRY_FIELDS = topology.GEOMETRY_FIELDS
DYNAMIC_FIELDS = {
    **{node: {"pvec"} for node in POINTS.values()},
    **{node: set(GEOMETRY_FIELDS[SURFACE_KINDS[role]]) for role, node in SURFACES.items()},
    **{node: set(GEOMETRY_FIELDS[CURVE_KINDS[role]]) for role, node in CURVES.items()},
    **{node: {"values"} for members in FACE_ATTRIBUTES.values() for node in members},
    **{node: {"values"} for node in BODY_ATTRIBUTES.values()},
    1: {"highest_id", "current_id"},
    2: {"highest_node_id"},
}
FIRST_PARTIAL_APPEARANCE = ((3, 13, 15), (14, 16, 18), (4, 36, 192), (37, 199, 198))


def _tools():
    from .sw2fc import xt

    return partial._graph_codec(), xt


@lru_cache(maxsize=1)
def _roster():
    """Enter the measured fixed typed topology with no copied geometric payloads."""
    with (HERE / "native_full_revolve_roster.jsonl").open(encoding="ascii") as stream:
        rows = tuple(json.loads(line) for line in stream)
    require(len(rows) == 199 and {row[0] for row in rows} == set(range(1, 200))
            and Counter(row[1] for row in rows) == partial.NODE_KINDS,
            "Unexpected partial-turn structural roster")
    return rows


def _check_source(graph):
    nodes = graph.nodes
    values = topology.value
    highest_node = values(graph, 2, "highest_node_id")
    require(graph.schema_name == partial.SCHEMA and graph.max_types == 231 and not graph.footer
            and len(nodes) == 124 and set(graph.schemas) == set(partial.NODE_KINDS) - {18, 29, 30},
            "Expected the measured 124-node rounded full turn")
    require(nodes[1].kind == 101 and nodes[2].kind == 12 and nodes[6].kind == 13
            and values(graph, 1, "highest_id") == values(graph, 1, "current_id") == 7
            and highest_node in (133, 135)
            and values(graph, 2, "body_type") == 1 and values(graph, 2, "nom_geom_state") == 1,
            "Unexpected full-turn body or allocation epoch")
    require(Counter(node.kind for node in nodes.values() if node.kind in range(12, 20)) ==
            {12: 1, 13: 2, 14: 5, 15: 10, 16: 5, 17: 10, 19: 2},
            "The source is outside the measured vertexless full-turn topology")
    require(_highest_attribute_id(graph) == highest_node, "The full-turn source has inconsistent appearance IDs")


def _highest_attribute_id(graph):
    return max(graph.value(node, "node_id") for node in graph.nodes.values() if node.kind == 81)


def _attribute_fields(graph, sector):
    value = topology.value
    roles, _ = topology.face_roles(graph)
    body = topology.attributes(graph, 2)
    by_role = {role: topology.attributes(graph, owner) for owner, role in roles.items()}
    bottom_epoch = by_role[(74, 2)]["DOWNSTREAM_FACE_ID"]
    require(set(body) == {*BODY_ATTRIBUTES, "BODY_RECIPE_2001"} and body["BODY_RECIPE_2001"] == []
            and body["ENT_TIME_STAMP_2001"] == [[105]] and body["BODY_MATCH"] == [[1030]]
            and len(bottom_epoch) == 1 and len(bottom_epoch[0]) == 6
            and bottom_epoch[0][0] == 0 and bottom_epoch[0][3:] == [0, 0, 0]
            and all(attrs["DOWNSTREAM_FACE_ID"] == bottom_epoch for attrs in by_role.values()),
            "Unexpected full-turn body and downstream provenance")
    # The caller preserves the full-turn sketch header and selected-axis
    # revision in history. Keep both source-linked geometry epochs coherent.
    downstream = bottom_epoch[0].copy()
    unchanged_epochs = [attrs["SWEntUnchanged"] for attrs in by_role.values()]
    require(all(len(attr) == 1 and len(attr[0]) == 1 for attr in unchanged_epochs),
            "Unexpected source face epoch")
    axis_revisions = {attr[0][0] & 0xffff for attr in unchanged_epochs}
    require(len(axis_revisions) == 1, "The full-turn face attributes encode inconsistent axis revisions")
    axis_revision, = axis_revisions
    side_revisions = {role: attrs["FACE_ID_2001"][1][0] for role, attrs in by_role.items()}
    require(tuple(side_revisions[(74, segment)] for segment in (6, 2, 3, 4, 5)) == (6, 7, 8, 9, 10),
            "Unexpected face revision order for the full-turn source")
    last_revision = max(side_revisions.values())
    revisions = {**{role: revision + 7 for role, revision in side_revisions.items()},
                 END: last_revision + 1, START: last_revision + 2}
    fields = {
        1: {"highest_id": value(graph, 1, "highest_id") + 2, "current_id": value(graph, 1, "current_id") + 2},
        2: {"highest_node_id": value(graph, 2, "highest_node_id") + 30},
        **{node: {"values": body[name][0].copy()} for name, node in BODY_ATTRIBUTES.items()},
    }
    fields[BODY_ATTRIBUTES["ENT_TIME_STAMP_2001"]]["values"][0] += 3
    # The first native topology edit advances BODY_MATCH by 413 in this
    # measured history. This is scoped to the admitted full-turn epoch.
    fields[BODY_ATTRIBUTES["BODY_MATCH"]]["values"][0] += 413
    body_match = fields[BODY_ATTRIBUTES["BODY_MATCH"]]["values"][0]
    for role, (producer, revision, downstream_node, unchanged) in FACE_ATTRIBUTES.items():
        fields.update({
            producer: {"values": list(sector.producers[role])},
            revision: {"values": [revisions[role], 0]},
            downstream_node: {"values": downstream},
            unchanged: {"values": [((body_match + FACE_EPOCH_OFFSETS[role]) << 16) | axis_revision]},
        })
    return fields


def _apply_first_save_appearance(graph, codec, layout):
    """Apply the measured first-save definition order and allocation IDs."""
    def_ids, name_ids, attr_ids, value_ids = layout
    members_to_rotate = (2, 0, 1)
    nodes = graph.nodes
    key_fields = ("type_id", "legal_owners", "fields")
    definitions = [(nodes[node].length, [graph.value(nodes[node], key) for key in key_fields]) for node in def_ids]
    identifiers = [(nodes[node].length, graph.value(nodes[node], "string")) for node in name_ids]
    values = [nodes[node] for node in value_ids]
    for index, prior in enumerate(members_to_rotate):
        definition, name = nodes[def_ids[index]], nodes[name_ids[index]]
        definition.length, fields = definitions[prior]
        for key, value in zip(key_fields, fields, strict=True):
            graph.set_value(definition, key, value)
        name.length, string = identifiers[prior]
        graph.set_value(name, "string", string)
        old = values[prior]
        identity = nodes[value_ids[index]].identity
        nodes[value_ids[index]] = codec["Node"](old.kind, identity, old.length, old.values.copy())

    for identity, fields in zip(attr_ids, ((0, value_ids[0]), (value_ids[1],), (value_ids[2],)), strict=True):
        item = nodes[identity]
        item.length = len(fields)
        graph.set_value(item, "fields", [codec["Reference"](target) for target in fields])
        graph.set_value(item, "node_id", graph.value(item, "node_id") - 2)
    highest = graph.value(nodes[2], "highest_node_id")
    require(_highest_attribute_id(graph) == highest,
            "First-save appearance aliases exceed the native body allocation")


def _materialize(codec, xt, full, sector):
    schemas = dict(full.schemas)
    for kind in (18, 29, 30):
        descriptor = b"\xff"
        fields = xt._read_schema(xt._Reader(descriptor, True), kind, True)
        schemas[kind] = codec["Schema"](tuple(fields), descriptor)
    live = {
        **{SURFACES[role]: fields for role, (_, fields) in sector.surfaces.items()},
        **{CURVES[role]: fields for role, (_, fields) in sector.curves.items()},
        **{POINTS[role]: {"pvec": point} for role, point in sector.points.items()},
        **_attribute_fields(full, sector),
    }
    require({key: set(value) for key, value in live.items()} == DYNAMIC_FIELDS,
            "The generated shell lacks a typed geometry or provenance field")
    reference = codec["Reference"]
    nodes = {}
    for identity, kind, length, fixed in _roster():
        current = live.get(identity, {})
        require(not fixed.keys() & current.keys(), "Overlapping static and generated node fields")
        payload = {**fixed, **current}
        members = schemas[kind].fields
        require(payload.keys() == {name for name, *_ in members}, "Invalid typed roster fields")
        values = []
        for name, code, count, _ in members:
            value = payload[name]
            if code == "p" and value is not None:
                value = reference(value) if count == 1 else [reference(target) for target in value]
            elif code == "v" and value is not None:
                value = list(value)
            values.append(value)
        nodes[identity] = codec["Node"](kind, reference(identity), length, values)
    graph = codec["Graph"](full.description, full.schema_name, full.max_types, schemas, nodes, b"")
    if topology.value(graph, 2, "highest_node_id") == 163:
        _apply_first_save_appearance(graph, codec, FIRST_PARTIAL_APPEARANCE)
    return graph


def _qualified_target(source_partition, target_degrees):
    require(isfinite(target_degrees) and 180 < target_degrees < 270,
            "Choose a partial turn strictly inside the measured 180-270 degree sector")
    codec, xt = _tools()
    raw, split = partial._unframe(source_partition, 0, "partition", 4875)
    if split < len(source_partition):
        _, end = partial._unframe(source_partition, split, "deltas", 916)
        require(end == len(source_partition), "Unexpected trailing full-turn partition data")
    # The inverse emits one primary frame. Both layouts continue through
    # the exact full-turn topology, source provenance and geometry checks.
    source = codec["decode"](xt, raw)
    require(source.encode(xt) == raw, "Unexpected loss in decoding the full-turn primary graph")
    _check_source(source)
    normalized = topology.extract_full(source)
    sector = topology.build_partial(normalized, target_degrees)
    topology.check_incidence(sector)
    generated = _materialize(codec, xt, source, sector)
    partial._check_graph_structure(generated)
    partial._check_geometry(generated, target_degrees)
    return codec, xt, generated


def qualify_full_partition(payload):
    """Return whether the supplied bytes match the measured full-turn family."""
    try:
        _qualified_target(payload, 220)
    except (AttributeError, IndexError, KeyError, StructError, TypeError, ValueError):
        return False
    return True


def write_full_to_partial_partition(source_partition, target_degrees):
    """Create only the primary partition frame, from the supplied full turn."""
    try:
        codec, xt, generated = _qualified_target(source_partition, target_degrees)
    except (AttributeError, IndexError, KeyError, StructError, TypeError) as error:
        raise ValueError("Unsupported rounded full-turn geometry or incidence") from error
    primary = generated.encode(xt)
    readback = codec["decode"](xt, primary)
    require(len(primary) == partial.PRIMARY_BYTES and readback.nodes == generated.nodes
            and readback.encode(xt) == primary, "The synthesized primary graph failed readback")
    return partial._frame(primary)
