# SPDX-License-Identifier: LGPL-2.1-or-later
"""Reopen the measured 127-node rounded revolve at a new partial angle."""

from collections import Counter
from functools import lru_cache
import json
from math import isfinite
from pathlib import Path
from struct import error as StructError

from . import native_rebuild_full_geometry as full
from .native_partial_revolve_geometry import require


edit, inverse, topology, partial = full.edit, full.inverse, full.topology, full.partial
forward, later = full.forward, full.later
BODY_NODES = {
    "SDL/TYSA_TRANSLUCENCY_2": 39, "ENT_TIME_STAMP_2001": 196, "ATOM_ID_2001": 197,
    "LAST_BODY_MODIFYING_FEATURE_ID": 198, "SWIMPLICITBODYNAME_ID_U": 199,
    "BODY_MATCH": 200, "BODY_IN_LIGHTWEIGHT_PERM": 201, "SDL/TYSA_COLOUR_2": 202,
}
AUTOMATION_FIELDS = {17: {"type_id", "actions", "legal_owners", "fields"}, 20: {"string"}, 194: {"node_id"}}
DYNAMIC_FIELDS = {
    **{edit._slot(node): fields for node, fields in forward.DYNAMIC_FIELDS.items()
       if not (node in forward.BODY_ATTRIBUTES.values())},
    **{node: {"values"} for node in BODY_NODES.values()},
    **AUTOMATION_FIELDS,
}
FIRST_APPEARANCE = ((3, 13, 15), (14, 16, 18), (4, 38, 195), (39, 202, 201))


@lru_cache(maxsize=1)
def _roster():
    path = Path(__file__).with_name("native_rebuild_partial_roster.jsonl")
    with path.open(encoding="ascii") as stream:
        rows = tuple(json.loads(line) for line in stream)
    kinds = Counter(partial.NODE_KINDS) + Counter({79: 1, 80: 1, 81: 1})
    require(len(rows) == 202 and {row[0] for row in rows} == set(range(1, 203))
            and Counter(row[1] for row in rows) == kinds, "Unexpected measured 202-node return roster")
    return rows


def _check_full_model(graph):
    # The full circle supports keep the original analytic fields. For the two
    # axial planes, use the known unturned meridian as the anchor.
    slots = {forward.SURFACES[role]: identity for role, identity in inverse.SURFACES.items()}
    slots.update({forward.RINGS[role]: identity for role, identity in inverse.RINGS.items()})
    for identity, kind, field, expected in (*partial._static_geometry(), *partial._measured_motion(0.)):
        if identity not in slots:
            continue
        actual = partial._value(graph, slots[identity], kind, field)
        residuals = (tuple(a - b for a, b in zip(actual, expected, strict=True))
                     if isinstance(expected, tuple) else (actual - expected,))
        require(all(isfinite(value) and abs(value) < 3e-12 for value in residuals),
                "The generated full source differs from the measured rounded profile")


def _check_automation(graph):
    value, ref = topology.value, topology.reference
    definition, name, attribute = (full.AUTOMATION_DEFINITION, full.AUTOMATION_NAME, full.AUTOMATION_ATTRIBUTE)
    require(tuple((graph.nodes[key].kind, graph.nodes[key].length) for key in (definition, name, attribute))
            == ((80, 2), (79, 22), (81, 2))
            and value(graph, name, "string") == "BODY_AUTOMATION_2_2001"
            and value(graph, definition, "type_id") == 9000 and value(graph, definition, "fields") == [9, 1]
            and value(graph, definition, "actions") == [0, 0, 0, 0, 3, 6, 0, 0]
            and value(graph, definition, "legal_owners") == [0, 0, 1] + [0]*13
            and value(graph, attribute, "node_id") == 131
            and ref(graph, 5, "list_block") == 36
            and value(graph, 5, "list_length") == value(graph, 36, "n_entries") == 13,
            "Unexpected automation, definition or body-list binding in the full return")
    require(edit._automation_links(graph, {definition, name, attribute}) == {
        (13, "next", None, definition), (definition, "next", None, 15),
        (definition, "identifier", None, name), (36, "entries", 9, attribute),
        (116, "previous", None, attribute), (attribute, "definition", None, definition),
        (attribute, "owner", None, 2), (attribute, "next", None, 116),
        (attribute, "previous", None, 117), (117, "next", None, attribute),
    }, "Unexpected references to or from the full automation definition or attribute")


def _qualified_full(payload, *, producer, axis_revision):
    require(tuple(producer) == edit.PRODUCER and axis_revision == edit.AXIS_REVISION,
            "The full history and body producer or axis revision differ")
    codec, xt = forward._tools()
    raw, end = partial._unframe(payload, 0, "partition", full.FULL_BYTES)
    require(end == len(payload), "Expected the primary-only 127-node full return")
    graph = codec["decode"](xt, raw)
    require(graph.encode(xt) == raw and graph.schema_name == partial.SCHEMA and not graph.footer
            and Counter(node.kind for node in graph.nodes.values()) == full.FULL_KINDS
            and len(graph.nodes) == 127 and set(graph.schemas) == set(full.FULL_KINDS),
            "The 127-node full graph could not be authenticated")
    value, ref = topology.value, topology.reference
    highest = value(graph, 2, "highest_node_id")
    require(value(graph, 1, "current_id") == value(graph, 1, "highest_id") == full.FULL_TRANSMISSION
            and highest in (134, 136) and forward._highest_attribute_id(graph) == highest
            and ref(graph, 1, "body") == 2 and ref(graph, 2, "shell") == 6
            and value(graph, 2, "body_type") == 1, "Wrong full return body or allocation")
    _check_automation(graph)
    shape = topology.extract_full(graph)
    _check_full_model(graph)
    body = topology.attributes(graph, 2)
    require(set(body) == {*BODY_NODES, "BODY_RECIPE_2001", "BODY_AUTOMATION_2_2001"}
            and body["BODY_RECIPE_2001"] == body["BODY_AUTOMATION_2_2001"] == []
            and body["BODY_MATCH"] == [[edit.BODY_MATCH]] and body["ENT_TIME_STAMP_2001"] == [[edit.BODY_TIME]]
            and body["BODY_IN_LIGHTWEIGHT_PERM"] == [[1]], "Unexpected full return provenance")
    roles, _ = topology.face_roles(graph)
    for identity, role in roles.items():
        attrs = topology.attributes(graph, identity)
        unchanged = ((edit.BODY_MATCH + inverse.FULL_EPOCH_OFFSETS[role]) << 16) | axis_revision
        require(attrs["FACE_ID_2001"] == [[role[0], *producer, 0, role[1]], [edit.FACE_REVISIONS[role], 0]]
                and attrs["DOWNSTREAM_FACE_ID"] == [list(edit.DOWNSTREAM)] and attrs["SWEntUnchanged"] == [[unchanged]],
                "The full return lost its source face producer or sketch/axis clock")
    return codec, xt, graph, shape, body


def qualify_native_127_full_partition(payload, *, producer, axis_revision):
    """Return whether the full primary has the measured source geometry and metadata."""
    try:
        _qualified_full(payload, producer=producer, axis_revision=axis_revision)
    except (AttributeError, IndexError, KeyError, StructError, TypeError, ValueError):
        return False
    return True


def write_native_127_to_partial_partition(payload, target_degrees, *, producer, axis_revision):
    """Emit a primary frame with the retained native automation and topology epoch."""
    try:
        codec, xt, source, shape, body = _qualified_full(payload, producer=producer, axis_revision=axis_revision)
        partial._check_sweep(target_degrees)
        sector = topology.build_partial(shape, target_degrees)
        topology.check_incidence(sector)
        highest = topology.value(source, 2, "highest_node_id") + 30
        fields = {
            1: {"highest_id": edit.TRANSMISSION, "current_id": edit.TRANSMISSION},
            2: {"highest_node_id": highest},
            **{edit._slot(forward.SURFACES[role]): data for role, (_, data) in sector.surfaces.items()},
            **{edit._slot(forward.CURVES[role]): data for role, (_, data) in sector.curves.items()},
            **{edit._slot(forward.POINTS[role]): {"pvec": point} for role, point in sector.points.items()},
            **{node: {"values": body[label][0].copy()} for label, node in BODY_NODES.items()},
            17: {key: topology.value(source, full.AUTOMATION_DEFINITION, key) for key in AUTOMATION_FIELDS[17]},
            20: {"string": topology.value(source, full.AUTOMATION_NAME, "string")},
            194: {"node_id": topology.value(source, full.AUTOMATION_ATTRIBUTE, "node_id") + 30},
        }
        for role, native in forward.FACE_ATTRIBUTES.items():
            identity, ordinal, downstream, unchanged = map(edit._slot, native)
            fields.update({
                identity: {"values": list(sector.producers[role])},
                ordinal: {"values": [edit.FACE_REVISIONS[role], 0]},
                downstream: {"values": list(edit.DOWNSTREAM)},
                unchanged: {"values": [((edit.BODY_MATCH + forward.FACE_EPOCH_OFFSETS[role]) << 16) | axis_revision]},
            })
        schemas = dict(source.schemas)
        for kind in (18, 29, 30):
            descriptor = b"\xff"
            schemas[kind] = codec["Schema"](tuple(xt._read_schema(xt._Reader(descriptor, True), kind, True)), descriptor)
        result = later._materialize(codec, source, schemas, fields, _roster(), DYNAMIC_FIELDS)
        if highest == 164:
            forward._apply_first_save_appearance(result, codec, FIRST_APPEARANCE)
        edit._check_structure(result)
        edit._check_epoch(result, producer, axis_revision)
        edit._check_geometry(result, target_degrees)
        return later._frame(codec, xt, result, edit.PRIMARY_BYTES)
    except (AttributeError, IndexError, KeyError, StructError, TypeError) as error:
        raise ValueError("Unsupported full source for rebuilding its 202-node partial revolve") from error
