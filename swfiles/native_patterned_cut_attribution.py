# SPDX-License-Identifier: LGPL-2.1-or-later
"""Attach native producer identities to a freshly authored patterned part."""

from functools import lru_cache
from pathlib import Path
from runpy import run_path

from .native_full_revolve_topology import attributes
from .native_patterned_cut_radius_geometry import close, geometry, linked, reader, require, xt
from .native_patterned_cut_radius_rollback import frame, frames


_SCHEMA_SOURCE = (Path(__file__).with_name("native_trial") / "cylinder_core/drawing-native-records" /
                  "front-top/center-mark-join/center-mark-cylinder-partition.py")
_NULL = (0, None)
_FILLET_BODY_ATOM = 104


@lru_cache(maxsize=1)
def _definition_schema():
    schemas, nodes = run_path(str(_SCHEMA_SOURCE))["attribute_nodes"](xt)
    definitions = []
    for row in nodes.values():
        if row.kind == 80:
            _, identifier, type_id, actions, _, owners, fields = row.values
            name = nodes[identifier.target].values[0]
            if name != "SWEntUnchanged":
                definitions.append((name, type_id, actions, owners, fields))
    return schemas, tuple(definitions)


def _one_node(graph, kind, matches=None):
    selected = [node for node in graph.nodes.values() if node.kind == kind and (matches is None or matches(node))]
    require(len(selected) == 1, f"Expected one authored primary node of kind {kind}")
    return selected[0]


def _face_roles(graph, layout, radius, instances):
    rim_roles = geometry(graph, radius, layout, instances)
    names = ("mirror", "seed", *(f"copy{index}" for index in range(1, instances)))
    faces = {role: linked(graph, graph.nodes[identity], "owner", 14)
             for role, identity in zip(names, rim_roles[::3], strict=True)}

    def at(node, *coordinates):
        return all(close(value, expected) for value, expected in
                   zip(graph.value(node, "pvec")[:len(coordinates)], coordinates, strict=True))

    for role, height in (("top", layout.depth), ("bottom", 0.)):
        plane = _one_node(graph, 50, lambda node: at(node, 0., 0., height))
        faces[role] = linked(graph, plane, "owner", 14)
    outer = _one_node(graph, 51, lambda node: at(node, 0., 0.))
    faces["outer"] = linked(graph, outer, "owner", 14)
    faces["fillet"] = linked(graph, _one_node(graph, 54), "owner", 14)
    require(len({face.identity.target for face in faces.values()}) == instances + 5,
            "Ambiguous primary face owners in the authored patterned part")
    return faces


def _face_recipes(author, instances):
    envelope = author["ENVELOPE"]
    boss, cut, pattern, mirror = (envelope[f"EPOCH_{role}"] for role in ("BOSS", "CUT", "PATTERN", "MIRROR"))
    seed = [83, 40, cut, 0, 1, -1, 0]
    # Native first-save allocation starts with the same cap trio. Each
    # additional patterned copy advances the mirror and fillet by 11.
    mirror_revision = 20 + 11 * (instances - 1)
    return {
        "top": ([40, 32, boss, 0, 1, 0], [3, 0], 32),
        "bottom": ([40, 32, boss, 0, 0, 0], [4, 0], 32),
        "outer": ([74, 32, boss, 0, 1], [5, 0], 32),
        "seed": (seed, [11, 0], 40),
        **{f"copy{index}": ([57, 47, pattern, 0, index, 0, *seed], [20 + 11 * (index - 1), 0, 0], 47)
           for index in range(1, instances)},
        "mirror": ([59, 48, mirror, 0, *seed], [mirror_revision, 0, 0], 48),
        "fillet": ([72, 50, author["ROUND_STATE"].created, 0, 1], [mirror_revision + 3, 0], 50),
    }


def _integers(values):
    return 82, values


def _signed_low_word(value):
    return value if value < 2**31 else value - 2**32


def attribute_partition(stream, layout, radius_m, instances, author):
    """Emit a packed authored primary with native face and body association records.

    The supported source is the compact one-frame authored body, with two to
    four positive-X occurrences, one mirrored seed and the upper outer fillet.
    Native save bookkeeping such as SWEntUnchanged and automation records is
    optional for this binding and is left to SOLIDWORKS on resave.
    """
    require(type(instances) is int and 2 <= instances <= 4, "Expected an authored pattern count from two to four")
    layout.check_radius(radius_m, instances=instances)
    packed = frames(stream, variable=True)
    require(len(packed) == 1, "Expected one compact authored primary partition")
    raw = packed[0][2]
    codec = reader()
    reference, node_type = codec["Reference"], codec["Node"]
    graph = codec["decode"](xt, raw)
    require(graph.encode(xt) == raw and not any(node.kind in (70, 74, 79, 80, 81, 82) for node in graph.nodes.values()),
            "Expected the lossless, unattributed fresh primary graph")
    world, body = _one_node(graph, 101), _one_node(graph, 12)
    world_id, body_id = world.identity.target, body.identity.target
    require(linked(graph, world, "body", 12) == body and linked(graph, body, "owner", 101) == world,
            "The fresh patterned primary lost its body ownership")
    faces = _face_roles(graph, layout, radius_m, instances)
    schemas, definitions = _definition_schema()
    graph.schemas.update(schemas)
    next_node = max(graph.nodes) + 1
    next_pk = graph.value(body, "highest_node_id")

    def emit(kind, operands):
        nonlocal next_node
        identity = next_node
        next_node += 1
        values = []
        variable_size = None
        for (_, field, size, _), value in zip(graph.schemas[kind].fields, operands, strict=True):
            if size == "*":
                variable_size = len(value)
            if field == "p":
                value = [reference(item) for item in value] if isinstance(value, list) else reference(value)
            values.append(value)
        graph.nodes[identity] = node_type(kind, reference(identity), variable_size, values)
        return identity

    def bind(identity, field, target):
        graph.set_value(graph.nodes[identity], field, reference(target))

    definition_ids = {}
    previous_definition = 0
    for name, type_id, actions, owners, fields in definitions:
        label = emit(79, [name])
        identity = emit(80, [0, label, type_id, actions, 0, owners, fields])
        definition_ids[name] = identity
        if previous_definition:
            bind(previous_definition, "next", identity)
        previous_definition = identity
    bind(world_id, "attrib_def", next(iter(definition_ids.values())))
    type_tails = {}

    def group(owner, entries):
        nonlocal next_pk
        allocated = []
        previous = 0
        for name, slots in entries:
            fields = [emit(kind, [value]) if kind else 0 for kind, value in slots]
            prior_type = type_tails.get(name, 0)
            next_pk += 1
            identity = emit(81, [next_pk, definition_ids[name], owner, 0, previous, 0, prior_type, fields])
            if prior_type:
                bind(prior_type, "next_of_type", identity)
            type_tails[name] = identity
            if previous:
                bind(previous, "next", identity)
            else:
                bind(owner, "attributes_groups", identity)
            previous = identity
            allocated.append(identity)
        return allocated

    state = author["ROUND_STATE"]
    clocks = {feature: (high, _signed_low_word(low)) for feature, high, low in state.stamps}
    recipes = _face_recipes(author, instances)
    face_groups = {}
    for role, face in faces.items():
        producer, revision, feature = recipes[role]
        high, low = clocks[feature]
        face_groups[role] = group(face.identity.target, (
            ("FACE_ID_2001", (_NULL, _NULL, _integers(producer), _integers(revision))),
            ("DOWNSTREAM_FACE_ID", (_integers([0, low, high, 0, 0, 0]), _NULL, _NULL)),
        ))

    body_group = group(body_id, (
        ("BODY_IN_LIGHTWEIGHT_PERM", (_NULL, _integers([1]))),
        ("ENT_TIME_STAMP_2001", (_NULL, _integers([state.header_mark]))),
        ("ATOM_ID_2001", (_NULL, _integers([_FILLET_BODY_ATOM]))),
        ("LAST_BODY_MODIFYING_FEATURE_ID", (_NULL, _integers([50]))),
        ("SWIMPLICITBODYNAME_ID_U", ((98, list(map(ord, "Fillet1"))), _NULL)),
        ("BODY_MATCH", (_integers([state.body_match]),)),
        ("BODY_RECIPE_2001", (_NULL, _NULL)),
        ("SDL/TYSA_COLOUR_2", ((83, [202/255, 209/255, 238/255]),)),
        ("SDL/TYSA_TRANSLUCENCY_2", ((83, [0.]),)),
    ))
    directory = [*face_groups["bottom"], *reversed(body_group)]
    capacity = 20
    block = emit(74, [len(directory), 0, 0, directory + [0] * (capacity - len(directory))])
    chain = emit(70, [0, 4, 1, body_id, 0, 0, len(directory), capacity, 1, block, block])
    bind(body_id, "attribute_chains", chain)
    graph.set_value(body, "highest_node_id", next_pk)

    result = frame(graph.encode(xt))
    checked = codec["decode"](xt, frames(result, variable=True)[0][2])
    require(checked.nodes == graph.nodes, "The attributed authored primary did not decode exactly")
    for role, face in _face_roles(checked, layout, radius_m, instances).items():
        producer, revision, _ = recipes[role]
        require(attributes(checked, face.identity.target).get("FACE_ID_2001") == [producer, revision],
                f"The authored {role} face lost its producer or revision")
    return result
