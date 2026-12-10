# SPDX-License-Identifier: LGPL-2.1-or-later
"""Close the actual rebuilt rounded partial while keeping its automation attribute."""

from collections import Counter
from struct import error as StructError

from . import native_inverse_revolve_geometry as inverse
from . import native_later_revolve_geometry as later
from . import native_rebuild_partial_geometry as edit
from .native_partial_revolve_geometry import require


forward, topology, partial = edit.early, edit.topology, edit.partial
FULL_BYTES, FULL_TRANSMISSION = 4977, 7
AUTOMATION_DEFINITION, AUTOMATION_NAME, AUTOMATION_ATTRIBUTE = 125, 126, 127
FULL_KINDS = Counter(inverse.FULL_KINDS) + Counter({79: 1, 80: 1, 81: 1})


def _closed_fields(source):
    shifted = edit._slot
    shape = {node: topology.geometry(source, shifted(forward.SURFACES[role]))[1]
             for role, node in inverse.SURFACES.items()}
    rings = {role: topology.geometry(source, shifted(forward.RINGS[role])) for role in inverse.RINGS}
    for role, ring in inverse.PLANE_POLES.items():
        shape[inverse.SURFACES[role]]["pvec"] = topology.ring_pole(rings[ring])
    body = topology.attributes(source, 2)
    highest = topology.value(source, 2, "highest_node_id") - 31
    result = {
        **shape,
        **{node: rings[role][1] for role, node in inverse.RINGS.items()},
        **{node: {"values": body[label][0].copy()} for label, node in inverse.BODY_ATTRIBUTES.items()},
        1: {"highest_id": FULL_TRANSMISSION, "current_id": FULL_TRANSMISSION},
        2: {"highest_node_id": highest},
    }
    for role, (producer, revision, downstream, unchanged) in inverse.FACE_ATTRIBUTES.items():
        attrs = topology.attributes(source, edit.FACE_NODES[role])
        result.update({
            producer: {"values": attrs["FACE_ID_2001"][0]},
            revision: {"values": attrs["FACE_ID_2001"][1]},
            downstream: {"values": attrs["DOWNSTREAM_FACE_ID"][0]},
            unchanged: {"values": [((edit.BODY_MATCH + inverse.FULL_EPOCH_OFFSETS[role]) << 16) | edit.AXIS_REVISION]},
        })
    return result


def _retain_automation(graph, source, codec):
    """Copy the measured body-owned definition and rebind its three chain edges."""
    reference = codec["Reference"]
    generated = {}
    for original, identity in ((17, AUTOMATION_DEFINITION), (20, AUTOMATION_NAME), (194, AUTOMATION_ATTRIBUTE)):
        node = source.nodes[original]
        generated[identity] = codec["Node"](node.kind, reference(identity), node.length, node.values.copy())
    definition, attr = generated[AUTOMATION_DEFINITION], generated[AUTOMATION_ATTRIBUTE]
    nodes = graph.nodes

    require(topology.reference(graph, 13, "next") == 15 and topology.reference(graph, 117, "next") == 116
            and topology.reference(graph, 116, "previous") == 117,
            "Full recipient lacks the measured definition and body attribute chains")
    graph.set_value(nodes[13], "next", reference(AUTOMATION_DEFINITION))
    graph.set_value(definition, "next", reference(15))
    graph.set_value(definition, "identifier", reference(AUTOMATION_NAME))
    graph.set_value(nodes[117], "next", reference(AUTOMATION_ATTRIBUTE))
    graph.set_value(nodes[116], "previous", reference(AUTOMATION_ATTRIBUTE))
    graph.set_value(attr, "definition", reference(AUTOMATION_DEFINITION))
    graph.set_value(attr, "next", reference(116))
    graph.set_value(attr, "previous", reference(117))
    graph.set_value(attr, "node_id", topology.value(source, 194, "node_id") - 30)

    require(topology.reference(graph, 5, "list_block") == 36 and topology.value(graph, 5, "list_length") == 12
            and topology.value(graph, 36, "n_entries") == 12, "Unexpected full recipient private list layout")
    entries = topology.value(graph, 36, "entries").copy()
    require(entries[8:10] == [reference(116), reference(117)] and entries[12] == reference(0),
            "No measured slot is available in the full private list")
    entries[9:13] = [reference(AUTOMATION_ATTRIBUTE), *entries[9:12]]
    graph.set_value(nodes[36], "entries", entries)
    graph.set_value(nodes[36], "n_entries", 13)
    graph.set_value(nodes[5], "list_length", 13)

    # Match the source allocation relative to the body’s original 3 appearance
    # holders. The automation entry itself occupies an earlier private ID.
    for identity in (4, 34, 117):
        graph.set_value(nodes[identity], "node_id", topology.value(graph, identity, "node_id") + 1)
    graph.set_value(nodes[2], "highest_node_id", topology.value(source, 2, "highest_node_id") - 30)
    insert_after = {13: AUTOMATION_DEFINITION, 16: AUTOMATION_NAME, 116: AUTOMATION_ATTRIBUTE}
    ordered = {}
    for key, value in nodes.items():
        ordered[key] = value
        if key in insert_after:
            extra = insert_after[key]
            ordered[extra] = generated[extra]
    graph.nodes = ordered


def _check_result(graph, source):
    require(Counter(node.kind for node in graph.nodes.values()) == FULL_KINDS
            and forward._highest_attribute_id(graph) == topology.value(graph, 2, "highest_node_id"),
            "Unexpected full rebuild geometry or body allocation")
    references = [(node.kind, topology.value(graph, identity, "node_id"))
                  for identity, node in graph.nodes.items() if node.kind == 81]
    require(len(references) == len(set(references)), "Duplicate full rebuild body-local attribute ID")
    topology.extract_full(graph)
    roles, _ = topology.face_roles(graph)
    require(topology.attributes(graph, 2) == topology.attributes(source, 2)
            and topology.attributes(graph, 2)["BODY_AUTOMATION_2_2001"] == [],
            "The generated full body lost its native attributes")
    for owner, role in roles.items():
        original = topology.attributes(source, edit.FACE_NODES[role])
        emitted = topology.attributes(graph, owner)
        require(emitted["FACE_ID_2001"] == original["FACE_ID_2001"]
                and emitted["DOWNSTREAM_FACE_ID"] == original["DOWNSTREAM_FACE_ID"],
                "The generated full side lost its original producer or sketch clock")


def write_native_202_to_full_partition(payload, before_deg, *, producer, axis_revision):
    """Emit one full primary frame from the measured later 202-node return."""
    try:
        codec, xt, source, _ = edit._qualified_source(payload, before_deg, producer=producer,
                                                      axis_revision=axis_revision)
        schemas = {kind: source.schemas[kind] for kind in inverse.FULL_KINDS}
        result = later._materialize(codec, source, schemas, _closed_fields(source), inverse._roster(),
                                    inverse.DYNAMIC_FIELDS)
        if topology.value(result, 2, "highest_node_id") == 133:
            forward._apply_first_save_appearance(result, codec, inverse.FIRST_FULL_APPEARANCE)
        forward._check_source(result)
        _retain_automation(result, source, codec)
        _check_result(result, source)
        return later._frame(codec, xt, result, FULL_BYTES)
    except (AttributeError, IndexError, KeyError, StructError, TypeError) as error:
        raise ValueError("Unsupported full inverse from rebuilt native geometry") from error
