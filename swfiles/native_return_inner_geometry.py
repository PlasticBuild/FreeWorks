# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit the inner wall of the native-resaved 145-node rounded revolve."""

from collections import Counter
from math import isfinite
from struct import error as StructError

from . import native_full_revolve_geometry as full
from . import native_full_revolve_topology as topology
from . import native_partial_revolve_geometry as partial
from .native_partial_revolve_geometry import require


PRIMARY_BYTES, DELTA_BYTES = 5518, 968
PRODUCER, AXIS_REVISION, TRANSMISSION = (31, 1795908433), 190, 16
BODY_MATCH, BODY_TIME = 2201, 126
DOWNSTREAM = [0, 506555624, 31293345, 0, 0, 0]
NODE_KINDS = {
    12: 1, 13: 2, 14: 5, 15: 10, 16: 5, 17: 10, 19: 2, 31: 5, 50: 2, 51: 2, 54: 1,
    70: 1, 74: 1, 79: 16, 80: 16, 81: 36, 82: 25, 83: 3, 98: 1, 101: 1,
}
FACE_NODES = {(74, 6): 45, (74, 2): 73, (74, 3): 76, (74, 4): 79, (74, 5): 69}
FACE_REVISIONS = {(74, 6): 68, (74, 2): 69, (74, 3): 70, (74, 4): 71, (74, 5): 72}
FACE_OFFSETS = {(74, 6): 89, (74, 2): 84, (74, 3): 75, (74, 4): 66, (74, 5): 57}
RADII = ((7, 51), (8, 31), (63, 31))
PLANE = 48
OLD_GEOMETRY_SLOTS = {7: 48, 8: 8, 43: 49, 117: 63, 118: 62, 119: 61, 133: 87, 140: 7, 42: 81, 139: 85}
ENGINE = (
    ("SDL/TYSA_DENSITY", 15, 18, 8004, 5, 2, [2, 3], ((136, 2),), [143, 0]),
    ("BODY_AUTOMATION_2_2001", 21, 24, 9000, 6, 2, [9, 1], ((135, 2),), [0, 0]),
    ("FACE_AUTOMATION_2_2001", 19, 22, 9000, 6, 4, [9, 1],
     ((72, 45), (75, 73), (91, 69), (89, 79), (78, 76)), [0, 0]),
    ("SURFACE_AUTOMATION_2001", 17, 20, 9000, 5, 9, [9, 1],
     ((47, 7), (83, 48), (84, 81), (86, 85), (88, 87)), [0, 0]),
)
BODY_ATTRIBUTES = {
    "ENT_TIME_STAMP_2001": [[BODY_TIME]], "ATOM_ID_2001": [[101]],
    "LAST_BODY_MODIFYING_FEATURE_ID": [[31]], "SWIMPLICITBODYNAME_ID_U": [list(b"Revolve1")],
    "BODY_MATCH": [[BODY_MATCH]], "BODY_RECIPE_2001": [], "BODY_AUTOMATION_2_2001": [],
    "SDL/TYSA_DENSITY": [[1.]], "BODY_IN_LIGHTWEIGHT_PERM": [[1]], "SDL/TYSA_TRANSLUCENCY_2": [[0.]],
    "SDL/TYSA_COLOUR_2": [[0.792156862745098, 0.8196078431372549, 0.9333333333333333]],
}


def _check_engine_attributes(graph):
    val, ref = topology.value, topology.reference
    for name, definition, identifier, type_id, action, owner_type, field_types, owners, payloads in ENGINE:
        require(tuple((graph.nodes[key].kind, graph.nodes[key].length) for key in (definition, identifier))
                == ((80, 2), (79, len(name)))
                and ref(graph, definition, "identifier") == identifier
                and ref(graph, definition, "field_names") == 0
                and val(graph, identifier, "string") == name and val(graph, definition, "type_id") == type_id
                and val(graph, definition, "actions") == [0, 0, 0, 0, 3, action, 0, 0]
                and val(graph, definition, "legal_owners") == [int(i == owner_type) for i in range(16)]
                and val(graph, definition, "fields") == field_types,
                "The native density or automation definition changed shape")
        for attribute, owner in owners:
            node = graph.nodes[attribute]
            require((node.kind, node.length) == (81, 2)
                    and ref(graph, attribute, "definition") == definition and ref(graph, attribute, "owner") == owner
                    and [item.target for item in val(graph, attribute, "fields")] == payloads,
                    "The native density or automation payload lost its original binding")
    for node in graph.nodes.values():
        for spec, entry in zip(graph.schemas[node.kind].fields, node.values, strict=True):
            if spec[1] == "p" and entry is not None:
                pointers = entry if isinstance(entry, list) else (entry,)
                require(all(pointer.target == 0 or pointer.target in graph.nodes for pointer in pointers),
                        "A native engine pointer does not resolve")


def _check_structure(graph, producer, axis_revision):
    ref, value = topology.reference, topology.value
    require(tuple(producer) == PRODUCER and axis_revision == AXIS_REVISION,
            "The source history has unexpected revolve or axis bindings")
    require(graph.schema_name == partial.SCHEMA and not graph.footer and len(graph.nodes) == 145
            and Counter(node.kind for node in graph.nodes.values()) == NODE_KINDS
            and set(graph.schemas) == set(NODE_KINDS), "Expected the measured 145-node full revolve primary")
    highest = value(graph, 2, "highest_node_id")
    require(ref(graph, 1, "body") == 2 and ref(graph, 2, "shell") == 6 and ref(graph, 6, "face") == 45
            and value(graph, 2, "body_type") == 1 and value(graph, 2, "nom_geom_state") == 1
            and value(graph, 1, "current_id") == value(graph, 1, "highest_id") == TRANSMISSION
            and highest in (145, 147) and full._highest_attribute_id(graph) == highest,
            "Unexpected native returned body allocation or shell")
    require(topology.attributes(graph, 2) == BODY_ATTRIBUTES, "Unexpected native returned body attributes")
    roles, _ = topology.face_roles(graph)
    require(roles == {identity: role for role, identity in FACE_NODES.items()},
            "Unexpected native returned full face producer roles")
    for role, owner in FACE_NODES.items():
        attrs = topology.attributes(graph, owner)
        expected = [role[0], *producer, 0, role[1]]
        unchanged = ((BODY_MATCH + FACE_OFFSETS[role]) << 16) | axis_revision
        require(attrs == {"FACE_ID_2001": [expected, [FACE_REVISIONS[role], 0]],
                          "SWEntUnchanged": [[unchanged]], "DOWNSTREAM_FACE_ID": [DOWNSTREAM],
                          "FACE_AUTOMATION_2_2001": []}, "A native returned face lost its geometry provenance")
    _check_engine_attributes(graph)
    shape = topology.extract_full(graph)
    require(len(shape.curves) == 5 and not shape.points and set(shape.senses.values()) == {"+"},
            "The native returned body is no longer a closed full sweep")
    for circle, edge, owners in ((8, 10, {45, 73}), (63, 65, {45, 69})):
        fin = ref(graph, edge, "fin")
        peer = ref(graph, fin, "other")
        actual = {ref(graph, ref(graph, item, "loop"), "face") for item in (fin, peer)}
        require(ref(graph, edge, "curve") == circle and ref(graph, circle, "owner") == edge
                and ref(graph, peer, "other") == fin and actual == owners,
                "A native inner ring lost its owning face or curve")
    require(ref(graph, 45, "surface") == 7 and ref(graph, 73, "surface") == PLANE,
            "The native bore cylinder and base plane lost their measured faces")


def _radius_fields(radius):
    return {**{(node, kind, "radius"): radius for node, kind in RADII},
            (PLANE, 50, "pvec"): (radius, 0., 0.)}


def _check_geometry(graph, radius):
    expected = {(OLD_GEOMETRY_SLOTS[node], kind, field): target
                for node, kind, field, target in (*partial._static_geometry(), *partial._measured_motion(0.))
                if node in OLD_GEOMETRY_SLOTS}
    expected.update(_radius_fields(radius))
    for (identity, kind, field), target in expected.items():
        actual = partial._value(graph, identity, kind, field)
        residual = (tuple(a - b for a, b in zip(actual, target, strict=True))
                    if isinstance(target, tuple) else (actual - target,))
        require(all(isfinite(value) and abs(value) < 3e-12 for value in residual),
                f"The measured native returned profile disagrees at {identity}.{field}")


def write_native_145_inner_radius_partition(payload, before_mm, after_mm, *, producer, axis_revision,
                                           primary_only=False):
    """Write the measured native return with a different inner-wall radius."""
    try:
        require(all(isfinite(radius) and 0 < radius < 7 for radius in (before_mm, after_mm)),
                "The inner radius must be positive and below the 7 mm lip center radius")
        codec, xt = full._tools()
        raw, split = partial._unframe(payload, 0, "partition", PRIMARY_BYTES)
        if split < len(payload):
            _, end = partial._unframe(payload, split, "deltas", DELTA_BYTES)
            require(end == len(payload), "Unexpected trailing native returned geometry")
        source = codec["decode"](xt, raw)
        require(source.encode(xt) == raw, "The native returned graph failed typed round-trip")
        _check_structure(source, producer, axis_revision)
        _check_geometry(source, before_mm / 1000.)
        if before_mm == after_mm:
            return payload[:split] if primary_only else payload
        for (identity, kind, field), value in _radius_fields(after_mm / 1000.).items():
            source.set_value(partial._node(source, identity, kind), field, list(value) if isinstance(value, tuple) else value)
        _check_geometry(source, after_mm / 1000.)
        output = source.encode(xt)
        require(len(output) == PRIMARY_BYTES and codec["decode"](xt, output).nodes == source.nodes,
                "The modified native returned primary failed typed readback")
        return partial._frame(output)
    except (AttributeError, IndexError, KeyError, StructError, TypeError) as error:
        raise ValueError("Unsupported native returned full revolve geometry") from error
