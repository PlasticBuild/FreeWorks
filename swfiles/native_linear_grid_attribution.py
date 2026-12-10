# SPDX-License-Identifier: LGPL-2.1-or-later
"""Retain native producer paths when the grid creates new cut faces."""

from .native_full_revolve_topology import reference, value, walk
from .native_patterned_cut_topology import assign, fields
from .native_straight_weldment_save import near
from .native_supporting_formats.iso_pipe_profile import require


def cut_faces(graph, centers):
    faces = {}
    for identity, node in graph.nodes.items():
        if node.kind != 51 or not near(value(graph, identity, "radius"), .004):
            continue
        xy = value(graph, identity, "pvec")[:2]
        cells = [cell for cell, center in centers.items() if all(near(a, b) for a, b in zip(xy, center, strict=True))]
        require(len(cells) == 1 and cells[0] not in faces, "A cut wall has an ambiguous pattern cell")
        faces[cells[0]] = reference(graph, identity, "owner")
    require(faces.keys() == centers.keys(), "The native part lost one or more cut faces")
    return faces


def face_identity(graph, face):
    records = []
    for attribute in walk(graph, reference(graph, face, "attributes_groups"), "next"):
        definition = reference(graph, attribute, "definition")
        name = value(graph, reference(graph, definition, "identifier"), "string")
        if name == "FACE_ID_2001":
            records.append(attribute)
    require(len(records) <= 1, "A native patterned face has more than one producer")
    return records[0] if records else None


def producer(graph, attribute):
    slots = value(graph, attribute, "fields")
    require(len(slots) == 4 and not any(ref.target for ref in slots[:2])
            and all(slots[i].target and graph.nodes[slots[i].target].kind == 82 for i in (2, 3)),
            "A native grid face ID has an unmeasured payload")
    return tuple(value(graph, slots[i].target, "values") for i in (2, 3))


def grid_identity(graph, centers):
    """Read the driver stamp and seed path from the original part's own faces."""
    seed = (0, 0)
    faces = cut_faces(graph, centers)
    seed_attr = face_identity(graph, faces[seed])
    require(seed_attr is not None, "The original cut face has no native producer")
    path, revision = producer(graph, seed_attr)
    require(len(path) == 7 and path[:2] == [83, 40] and len(revision) == 2,
            "The native producer path no longer describes the original hole")
    definition = reference(graph, seed_attr, "definition")
    prefixes = set()
    for cell, face in faces.items():
        if cell == seed:
            continue
        attribute = face_identity(graph, face)
        if attribute is None:
            continue
        generated, _ = producer(graph, attribute)
        require(generated[:2] == [57, 47] and generated[4:6] == list(cell) and generated[6:] == path
                and reference(graph, attribute, "definition") == definition,
                "A retained cut face does not belong to the original linear pattern")
        prefixes.add(tuple(generated[:4]))
    require(len(prefixes) == 1, "The native pattern producer stamp is ambiguous")
    prefix, = prefixes
    return definition, prefix, tuple(path), revision[0]


def attribute_cuts(graph, binding, centers, new_cells, notch_cells, rows):
    definition, prefix, seed_path, seed_revision = binding
    faces = cut_faces(graph, centers)
    require(graph.nodes[definition].kind == 80, "The native face producer uses an unexpected declaration")
    body, = (i for i, node in graph.nodes.items() if node.kind == 12)
    world = reference(graph, body, "owner")
    attributes = [i for i, node in graph.nodes.items()
                  if node.kind == 81 and reference(graph, i, "definition") == definition]
    tails = [i for i in attributes if not reference(graph, i, "next_of_type")]
    require(len(tails) == 1, "The native face ID list has no unique tail")
    tail, = tails
    attr_type = type(graph.nodes[tail])
    ref = type(graph.nodes[tail].identity)
    revisions = {producer(graph, attribute)[1][0] for attribute in attributes}
    payload = value(graph, tail, "fields")[2].target
    payload_type = type(graph.nodes[payload])
    highest = max(value(graph, body, "highest_node_id"),
                  *(value(graph, i, "node_id") for i, node in graph.nodes.items() if "node_id" in fields(graph, node)))
    last_revision = max(revisions)
    next_index = max(graph.nodes) + 1

    def emit_payload(words):
        nonlocal next_index
        index = next_index
        next_index += 1
        graph.nodes[index] = payload_type(82, ref(index), len(words), [words])
        return ref(index)

    for column, row in sorted(new_cells):
        cell = column, row
        face = faces[cell]
        require(not reference(graph, face, "attributes_groups"), "A new cut face already has native attributes")
        path = [*prefix, column, row, *seed_path]
        # The clipped layouts number instances in column order, eleven primary records apart.
        revision = seed_revision + 11 * (column * rows + row) - 2 if cell in notch_cells else 0
        if revision <= 0 or revision in revisions:
            last_revision += 1
            revision = last_revision
        last_revision = max(last_revision, revision)
        require(revision < 2**31, "The native face revision is outside its integer field")
        revisions.add(revision)
        payloads = [ref(0), ref(0), emit_payload(path), emit_payload([revision, 0, 0])]
        highest += 1
        attr = next_index
        next_index += 1
        graph.nodes[attr] = attr_type(81, ref(attr), len(payloads),
                                      [highest, ref(definition), ref(face), ref(0), ref(0), ref(0), ref(tail), payloads])
        assign(graph, graph.nodes[tail], "next_of_type", attr)
        assign(graph, graph.nodes[face], "attributes_groups", attr)
        tail = attr
        require(producer(graph, attr) == (path, [revision, 0, 0]), "A new cut face lost its producer identity")
    for index, field in ((body, "highest_node_id"), (world, "highest_id"), (world, "current_id")):
        graph.set_value(graph.nodes[index], field, max(value(graph, index, field), highest))
