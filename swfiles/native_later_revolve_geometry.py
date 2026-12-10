# SPDX-License-Identifier: LGPL-2.1-or-later
"""Close and reopen the measured later stock rounded-revolve body."""

from struct import error as StructError

from . import native_inverse_revolve_geometry as inverse
from .native_partial_revolve_geometry import require


forward, topology, partial = inverse.forward, inverse.topology, inverse.partial
FULL_TRANSMISSION, PARTIAL_TRANSMISSION = 7, 11
BODY_MATCH, BODY_TIME = 1897, 111
PRODUCER = (31, 1795908433)
AXIS_REVISION = 148
DOWNSTREAM = (0, 854159, 31293328, 0, 0, 0)
SIDE_REVISIONS = {(74, 2): 21, (74, 3): 22, (74, 4): 23, (74, 5): 24, (74, 6): 20}
CAP_REVISIONS = {forward.START: 19, forward.END: 18}


def _bound_epochs(graph, owners, offsets, revisions, *, producer, axis_revision, transmission, highest):
    require(tuple(producer) == PRODUCER and axis_revision == AXIS_REVISION,
            "The later stock history has unexpected producer or axis identity")
    value = topology.value
    require(value(graph, 1, "highest_id") == value(graph, 1, "current_id") == transmission
            and value(graph, 2, "highest_node_id") == forward._highest_attribute_id(graph) == highest,
            "Unexpected later native allocation")
    body = topology.attributes(graph, 2)
    require(set(body) == {*inverse.BODY_ATTRIBUTES, "BODY_RECIPE_2001"} and body["BODY_RECIPE_2001"] == []
            and body["ENT_TIME_STAMP_2001"] == [[BODY_TIME]] and body["BODY_MATCH"] == [[BODY_MATCH]]
            and body["SWIMPLICITBODYNAME_ID_U"] == [list(b"Revolve1")]
            and body["LAST_BODY_MODIFYING_FEATURE_ID"] == [[producer[0]]]
            and body["ATOM_ID_2001"] == [[101]] and body["BODY_IN_LIGHTWEIGHT_PERM"] == [[1]],
            "The later native body lacks its measured provenance")
    faces = {}
    for role, owner in owners.items():
        attributes = topology.attributes(graph, owner)
        identity, revision = attributes["FACE_ID_2001"]
        expected_identity = [role[0], *producer, 0, role[1]]
        if role[0] == 40:
            expected_identity.append(0)
        require(set(attributes) == {"FACE_ID_2001", "SWEntUnchanged", "DOWNSTREAM_FACE_ID"}
                and identity == expected_identity and revision == [revisions[role], 0]
                and attributes["SWEntUnchanged"] == [[((BODY_MATCH + offsets[role]) << 16) | axis_revision]]
                and attributes["DOWNSTREAM_FACE_ID"] == [list(DOWNSTREAM)],
                "A later stock face lost its bound producer, revision or sketch and axis epoch")
        faces[role] = identity
    return body, faces


def _attributes(body, faces, body_nodes, face_nodes, offsets, revisions, transmission, highest):
    fields = {
        1: {"highest_id": transmission, "current_id": transmission},
        2: {"highest_node_id": highest},
        **{node: {"values": body[label][0].copy()} for label, node in body_nodes.items()},
    }
    for role, (producer, revision, downstream, unchanged) in face_nodes.items():
        fields.update({
            producer: {"values": list(faces[role])},
            revision: {"values": [revisions[role], 0]},
            downstream: {"values": list(DOWNSTREAM)},
            unchanged: {"values": [((BODY_MATCH + offsets[role]) << 16) | AXIS_REVISION]},
        })
    return fields


def _materialize(codec, source, schemas, dynamic, roster, keys):
    require({node: set(fields) for node, fields in dynamic.items()} == keys,
            "The generated later shell lacks a typed field")
    nodes, reference = {}, codec["Reference"]
    for identity, kind, length, fixed in roster:
        live = dynamic.get(identity, {})
        require(not fixed.keys() & live.keys(), "Overlapping static and generated later fields")
        payload = {**fixed, **live}
        members = schemas[kind].fields
        require(payload.keys() == {name for name, *_ in members}, "Invalid typed later-turn roster")
        values = []
        for name, code, count, _ in members:
            value = payload[name]
            if code == "p" and value is not None:
                value = reference(value) if count == 1 else [reference(item) for item in value]
            elif code == "v" and value is not None:
                value = list(value)
            values.append(value)
        nodes[identity] = codec["Node"](kind, reference(identity), length, values)
    return codec["Graph"](source.description, source.schema_name, source.max_types, schemas, nodes, b"")


def _frame(codec, xt, graph, size):
    raw = graph.encode(xt)
    recovered = codec["decode"](xt, raw)
    require(len(raw) == size and recovered.nodes == graph.nodes and recovered.encode(xt) == raw,
            "The generated later native body failed typed readback")
    return partial._frame(raw)


def write_stock_245_to_full_partition(payload, *, producer, axis_revision):
    """Close the measured stock 245-degree body into its 360-degree primary."""
    try:
        codec, xt = forward._tools()
        raw, _, _ = partial._partition_frames(payload)
        source = codec["decode"](xt, raw)
        require(source.encode(xt) == raw, "Unexpected loss decoding the later stock partial primary")
        partial._check_graph_structure(source)
        partial._check_geometry(source, 245.)
        body, faces = _bound_epochs(source, inverse.FACE_NODES, forward.FACE_EPOCH_OFFSETS,
                                   {**SIDE_REVISIONS, **CAP_REVISIONS},
                                   producer=producer, axis_revision=axis_revision,
                                   transmission=PARTIAL_TRANSMISSION, highest=165)
        geometry = {node: topology.geometry(source, forward.SURFACES[role])[1]
                    for role, node in inverse.SURFACES.items()}
        rings = {role: topology.geometry(source, forward.RINGS[role]) for role in inverse.RINGS}
        for role, ring in inverse.PLANE_POLES.items():
            geometry[inverse.SURFACES[role]]["pvec"] = topology.ring_pole(rings[ring])
        fields = {
            **geometry,
            **{node: rings[role][1] for role, node in inverse.RINGS.items()},
            **_attributes(body, faces, inverse.BODY_ATTRIBUTES, inverse.FACE_ATTRIBUTES,
                          inverse.FULL_EPOCH_OFFSETS, SIDE_REVISIONS, FULL_TRANSMISSION, 135),
        }
        schemas = {kind: source.schemas[kind] for kind in inverse.FULL_KINDS}
        result = _materialize(codec, source, schemas, fields, inverse._roster(), inverse.DYNAMIC_FIELDS)
        forward._check_source(result)
        topology.extract_full(result)
        return _frame(codec, xt, result, inverse.FULL_BYTES)
    except (AttributeError, IndexError, KeyError, StructError, TypeError) as error:
        raise ValueError("Unsupported later stock partial geometry") from error


def write_later_full_to_partial_partition(payload, target_degrees, *, producer, axis_revision):
    """Reopen the exact later full-body epoch while retaining its source provenance."""
    try:
        codec, xt = forward._tools()
        raw, end = partial._unframe(payload, 0, "partition", inverse.FULL_BYTES)
        require(end == len(payload), "Expected the generated later full primary alone")
        source = codec["decode"](xt, raw)
        require(source.encode(xt) == raw, "Unexpected loss decoding the later full primary")
        forward._check_source(source)
        roles, _ = topology.face_roles(source)
        owners = {role: node for node, role in roles.items()}
        body, _ = _bound_epochs(source, owners, inverse.FULL_EPOCH_OFFSETS, SIDE_REVISIONS,
                                producer=producer, axis_revision=axis_revision,
                                transmission=FULL_TRANSMISSION, highest=135)
        partial._check_sweep(target_degrees)
        sector = topology.build_partial(topology.extract_full(source), target_degrees)
        topology.check_incidence(sector)
        fields = {
            **{forward.SURFACES[role]: values for role, (_, values) in sector.surfaces.items()},
            **{forward.CURVES[role]: values for role, (_, values) in sector.curves.items()},
            **{forward.POINTS[role]: {"pvec": point} for role, point in sector.points.items()},
            **_attributes(body, sector.producers, forward.BODY_ATTRIBUTES, forward.FACE_ATTRIBUTES,
                          forward.FACE_EPOCH_OFFSETS, {**SIDE_REVISIONS, **CAP_REVISIONS}, PARTIAL_TRANSMISSION, 165),
        }
        schemas = dict(source.schemas)
        for kind in (18, 29, 30):
            descriptor = b"\xff"
            schemas[kind] = codec["Schema"](tuple(xt._read_schema(xt._Reader(descriptor, True), kind, True)), descriptor)
        result = _materialize(codec, source, schemas, fields, forward._roster(), forward.DYNAMIC_FIELDS)
        partial._check_graph_structure(result)
        partial._check_geometry(result, target_degrees)
        return _frame(codec, xt, result, partial.PRIMARY_BYTES)
    except (AttributeError, IndexError, KeyError, StructError, TypeError) as error:
        raise ValueError("Unsupported later stock full geometry") from error
