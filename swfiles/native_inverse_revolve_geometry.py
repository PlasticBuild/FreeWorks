# SPDX-License-Identifier: LGPL-2.1-or-later
"""Close the measured partial revolve into five full-turn surfaces."""

from collections import Counter
from functools import lru_cache
import json
from pathlib import Path
from struct import error as StructError

from . import native_full_revolve_geometry as forward
from . import native_full_revolve_topology as topology
from . import native_partial_revolve_geometry as partial
from .native_partial_revolve_geometry import require


FULL_BYTES = 4875
FULL_KINDS = {
    12: 1, 13: 2, 14: 5, 15: 10, 16: 5, 17: 10, 19: 2, 31: 5, 50: 2, 51: 2, 54: 1,
    70: 1, 74: 1, 79: 12, 80: 12, 81: 24, 82: 25, 83: 2, 98: 1, 101: 1,
}
edge = topology.edge_role
SURFACES = {(74, 2): 39, (74, 3): 74, (74, 4): 76, (74, 5): 77, (74, 6): 7}
RINGS = {
    edge((74, 2), (74, 6)): 8, edge((74, 2), (74, 3)): 40, edge((74, 3), (74, 4)): 52,
    edge((74, 4), (74, 5)): 53, edge((74, 5), (74, 6)): 54,
}
PLANE_POLES = {(74, 2): edge((74, 2), (74, 6)), (74, 5): edge((74, 4), (74, 5))}
FACE_NODES = {(74, 2): 41, (74, 3): 122, (74, 4): 127, (74, 5): 131, (74, 6): 39,
              forward.START: 94, forward.END: 130}
# Producer, revision, downstream, and SWEntUnchanged payload nodes.
FACE_ATTRIBUTES = {
    (74, 2): (98, 99, 101, 71), (74, 3): (94, 95, 97, 92), (74, 4): (90, 91, 105, 87),
    (74, 5): (85, 86, 106, 82), (74, 6): (102, 103, 104, 67),
}
FULL_EPOCH_OFFSETS = {(74, 2): 84, (74, 3): 75, (74, 4): 66, (74, 5): 57, (74, 6): 89}
PARTIAL_FACE_REVISIONS = {
    forward.START: 12, forward.END: 11, (74, 2): 14, (74, 3): 15,
    (74, 4): 16, (74, 5): 17, (74, 6): 13,
}
BODY_ATTRIBUTES = {
    "SDL/TYSA_TRANSLUCENCY_2": 35, "ENT_TIME_STAMP_2001": 118, "ATOM_ID_2001": 119,
    "LAST_BODY_MODIFYING_FEATURE_ID": 120, "SWIMPLICITBODYNAME_ID_U": 121,
    "BODY_MATCH": 122, "BODY_IN_LIGHTWEIGHT_PERM": 123, "SDL/TYSA_COLOUR_2": 124,
}
DYNAMIC_FIELDS = {
    **{node: set(topology.GEOMETRY_FIELDS[forward.SURFACE_KINDS[role]]) for role, node in SURFACES.items()},
    **{node: set(topology.GEOMETRY_FIELDS[31]) for node in RINGS.values()},
    **{node: {"values"} for fields in FACE_ATTRIBUTES.values() for node in fields},
    **{node: {"values"} for node in BODY_ATTRIBUTES.values()},
    1: {"highest_id", "current_id"},
    2: {"highest_node_id"},
}
FIRST_FULL_APPEARANCE = ((3, 11, 13), (12, 14, 16), (4, 34, 117), (35, 124, 123))


@lru_cache(maxsize=1)
def _roster():
    path = Path(__file__).with_name("native_inverse_revolve_roster.jsonl")
    with path.open(encoding="ascii") as stream:
        rows = tuple(json.loads(line) for line in stream)
    require(len(rows) == 124 and {row[0] for row in rows} == set(range(1, 125))
            and Counter(row[1] for row in rows) == FULL_KINDS, "Unexpected full-turn structural roster")
    return rows


def _source_epochs(source, *, producer=None, axis_revision=None):
    value = topology.value
    highest_node = value(source, 2, "highest_node_id")
    require(value(source, 1, "highest_id") == value(source, 1, "current_id") == 9
            and highest_node in (163, 165) and forward._highest_attribute_id(source) == highest_node,
            "Unexpected partial-turn allocation and appearance IDs")
    body = topology.attributes(source, 2)
    require(set(body) == {*BODY_ATTRIBUTES, "BODY_RECIPE_2001"} and body["BODY_RECIPE_2001"] == []
            and body["ENT_TIME_STAMP_2001"] == [[108]] and body["BODY_MATCH"] == [[1443]]
            and body["SWIMPLICITBODYNAME_ID_U"] == [list(b"Revolve1")],
            "Unexpected body provenance for the measured forward transition")
    faces = {role: topology.attributes(source, node) for role, node in FACE_NODES.items()}
    all_downstream = {tuple(attribute["DOWNSTREAM_FACE_ID"][0]) for attribute in faces.values()}
    all_axis_revisions = {attribute["SWEntUnchanged"][0][0] & 0xffff for attribute in faces.values()}
    require(len(all_downstream) == len(all_axis_revisions) == 1, "Partial faces have inconsistent source epochs")
    downstream, = all_downstream
    selected_revision, = all_axis_revisions
    require(len(downstream) == 6 and downstream[0] == 0 and downstream[3:] == (0, 0, 0)
            and selected_revision > 0, "Unexpected downstream sketch clock or axis revision")
    require(axis_revision is None or selected_revision == axis_revision,
            "The native body and revolve history disagree on the axis revision")
    for role, attrs in faces.items():
        require(attrs["FACE_ID_2001"][1] == [PARTIAL_FACE_REVISIONS[role], 0]
                and attrs["SWEntUnchanged"] == [[((1443 + forward.FACE_EPOCH_OFFSETS[role]) << 16) | selected_revision]],
                "Unexpected partial face revision payload")
        require(producer is None or tuple(attrs["FACE_ID_2001"][0][1:3]) == tuple(producer),
                "The native body and revolve history disagree on a face producer")
    return body, faces, list(downstream), selected_revision


def _generated_fields(source, *, producer, axis_revision):
    surface_geometry = {node: topology.geometry(source, forward.SURFACES[role])[1]
                        for role, node in SURFACES.items()}
    rings = {ring: topology.geometry(source, forward.RINGS[ring]) for ring in RINGS}
    for role, ring in PLANE_POLES.items():
        surface_geometry[SURFACES[role]]["pvec"] = topology.ring_pole(rings[ring])
    body, faces, downstream, axis_revision = _source_epochs(source, producer=producer, axis_revision=axis_revision)
    generated = {
        **surface_geometry,
        **{node: rings[ring][1] for ring, node in RINGS.items()},
        **{node: {"values": body[name][0].copy()} for name, node in BODY_ATTRIBUTES.items()},
        1: {"highest_id": 7, "current_id": 7},
        2: {"highest_node_id": topology.value(source, 2, "highest_node_id") - 30},
    }
    generated[BODY_ATTRIBUTES["BODY_MATCH"]]["values"][0] -= 413
    generated[BODY_ATTRIBUTES["ENT_TIME_STAMP_2001"]]["values"][0] -= 3
    body_match = generated[BODY_ATTRIBUTES["BODY_MATCH"]]["values"][0]
    for role, (producer, revision, downstream_node, unchanged) in FACE_ATTRIBUTES.items():
        produced, revised = faces[role]["FACE_ID_2001"]
        generated.update({
            producer: {"values": produced},
            revision: {"values": [revised[0] - 7, 0]},
            downstream_node: {"values": downstream},
            unchanged: {"values": [((body_match + FULL_EPOCH_OFFSETS[role]) << 16) | axis_revision]},
        })
    return generated


def _materialize(codec, source, *, producer=None, axis_revision=None):
    schemas = {kind: source.schemas[kind] for kind in FULL_KINDS}
    fields = _generated_fields(source, producer=producer, axis_revision=axis_revision)
    require({node: set(values) for node, values in fields.items()} == DYNAMIC_FIELDS,
            "The generated full shell lacks a typed node field")
    nodes, reference = {}, codec["Reference"]
    for identity, kind, length, fixed in _roster():
        live = fields.get(identity, {})
        require(not fixed.keys() & live.keys(), "Overlapping structural and generated node fields")
        payload = {**fixed, **live}
        members = schemas[kind].fields
        require(payload.keys() == {name for name, *_ in members}, "Invalid full-turn typed roster")
        values = []
        for name, code, count, _ in members:
            value = payload[name]
            if code == "p" and value is not None:
                value = reference(value) if count == 1 else [reference(item) for item in value]
            elif code == "v" and value is not None:
                value = list(value)
            values.append(value)
        nodes[identity] = codec["Node"](kind, reference(identity), length, values)
    graph = codec["Graph"](source.description, source.schema_name, source.max_types, schemas, nodes, b"")
    if topology.value(graph, 2, "highest_node_id") == 133:
        forward._apply_first_save_appearance(graph, codec, FIRST_FULL_APPEARANCE)
    return graph


def write_partial_to_full_partition(source_partition, source_degrees, *, producer=None, axis_revision=None,
                                    stock_clock=None):
    """Close the generated partial body and return its primary partition frame."""
    try:
        codec, xt = forward._tools()
        raw, delta, _ = partial._partition_frames(source_partition)
        require((not delta if stock_clock is None else len(delta) == 1216 and axis_revision == 132),
                "Unexpected kernel delta for the measured native partial source")
        source = codec["decode"](xt, raw)
        require(source.encode(xt) == raw, "Unexpected loss in decoding the native partial primary")
        partial._check_sweep(source_degrees)
        partial._check_graph_structure(source)
        partial._check_geometry(source, source_degrees)
        if stock_clock is not None:
            _, _, downstream, _ = _source_epochs(source, producer=producer, axis_revision=axis_revision)
            require(tuple(downstream[2:0:-1]) == stock_clock,
                    "The stock native body and revolve history disagree on the sketch revision")
        generated = _materialize(codec, source, producer=producer, axis_revision=axis_revision)
        forward._check_source(generated)
        topology.extract_full(generated)
        primary = generated.encode(xt)
        recovered = codec["decode"](xt, primary)
        require(len(primary) == FULL_BYTES and recovered.nodes == generated.nodes
                and recovered.encode(xt) == primary, "The inverse primary frame failed typed readback")
        return partial._frame(primary)
    except (AttributeError, IndexError, KeyError, StructError, TypeError) as error:
        raise ValueError("Unsupported inverse rounded revolve source") from error
