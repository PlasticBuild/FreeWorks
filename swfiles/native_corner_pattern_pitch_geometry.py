# SPDX-License-Identifier: LGPL-2.1-or-later
"""Change active Pocket copy positions while preserving the five native rollback states."""
from collections import Counter, defaultdict
from hashlib import sha256
from math import isclose, isfinite

from .native_body_position import codecs, require
from .native_corner_pocket_journal import Journal, _NEW, stock_box
from .native_cylinder_2022_parasolid import split_partition
from .native_full_revolve_topology import attributes, reference, value, walk
from .native_mirror_body_names import _attribute, set_active_name
from .native_corner_replay_input import _keys, _name
from .native_patterned_cut_radius_rollback import frame
from .sw2fc import xt


_COPIED_FACES = {(81, 0), (81, 1), (83, 2), (83, 3), (83, 4)}
_MEASURED_NAMES = ("Notch array", "Repeating notches", "Array Ω", "LinearPattern", "Pocket row 東京")
# Independent native insertions and repeated native edit/Save As controls.
# Each entry admits every supported pitch for the same retained reference
# history. No timestamps or opaque fields are removed from the check.
_FINGERPRINTS = {
    "1dd5c0c11061242089a2e6030d2c6bb136bf37259138bbba82ccf18bcfdaab29",
    "204e187d04634ed3374c6f005247af4307438338cb279261c12a726bb5d2c54f",
    "21072e8c670762ca56333c7f29338d994e204c655d61ebed27eedf5eb840b910",
    "3448d0ff47c6a4b8a7654fc4db619a222b8342e8746e7a0558cae92264228565",
    "35ab8737083117ecddcab9f32159a62abe7e63ce6569e03549af0ed5411aa680",
    "3ce123b83991eb5141b8f070416e677b3fa33d90eaa22a86a35e0663c60e4e68",
    "40a2445be68361feab37a45e223503fb3883689480665e64fd9987cb79522556",
    "45fc0e92d4f51063f7df5a2707b6557805551b4ad51f1861c2044252b223e0c7",
    "4eda0786e82a46de3302efcb93f98ae028b4946b73c86bd704fcc6613972bca4",
    "5057e9b201dcc719c172e6bba7977faa470132dc6c0cef33802364efc60c3a82",
    "5d1f359f93077512d1e164b3702f9288b7e81a488d3b3a6bc3c77237d19a6907",
    "7700e360a636db4c5fd82dc1e5ce66983ea5de2dc7f980eb087e45af49847dd5",
    "7c1b9b2d3fb620832aac5aff5fe27ba3ebfeb8418cb25cb2ab756b9092b8b76d",
    "7d8e3597b6501aa47b44913051fadf1d02c1acd464f384b793b451e249455fa3",
    "81246638d293c96536599d593b1da418d5c8790367bdbc9d61b46799efe3afb5",
    "838f9dfd871ffdf18b679fcec7e1878c8f08a4977bbe8141aefc45692babc305",
    "88fb47b76a5c10d2e432cfa8ffd43c1a0d3b2b40da419a3c0cb7d4472ffab19e",
    "8a7e91382b5ff12d373abe38d674fcee5fca926682f490d3931f0795a5fb1d84",
    "8bd52e3f6946be78876a5be058c400717a9e4549c2054b32d19005df2c934861",
    "974826f1417ee87891eabd10305c3ca16e3a1c0692028408bfa8fba61f0bdb08",
    "9a98f247fc14bb869065e2f6f384e65a4678a3de2adf67d62c6e4b498ee2b7dd",
    "b4d79c433be91c94ead4b72661b0e35866a59838b56f6574e9b968e816aea033",
    "bd7ad5e3e456fd952256efa0f1ee450659dac5f762b5fbf2d31362a9c0adac44",
    "c94f0447af0458c77d122cd4d3f3e3dc09cea1b900f076e12d89aac84b79d27e",
    "d09c51f4c8d84d3ba3cdcd03fc5c11a37c9f0ff9d5ccdbfdea0dff8e9fb2d361",
    "d99aba8cba6db801c9a25ee83e04aa14163867b038b4bc845cda880a6ec61266",
    "fc54f8bafd5e44d5e9173f0ef607afcec617069c76c5a1beaea1e7ff0089b7b1",
    # Cold-resaved two- and three-instance controls after a fractional pitch edit.
    "9d256bd6fe76a58261391bbbc06c91c6f0c2af098567d1519c937887eef2611b",
    "1f183fb91aa6d82924123920710530392945f1aba8b19b7d7b6f9a90ad022744",
    "30b34adfbb9204f92904d5c9c4783c85d13f47a3816ce7ee5557395763c0af4d",
    "81570563d8a27ae432f4e867d87b0156690180549ded115401c21930d9073032",
}


def pitch_m(count, millimetres):
    require(count in (2, 3) and isfinite(millimetres), "An editable Pocket pattern needs two or three instances")
    pitch = millimetres / 1000.
    require(pitch - .01 > 1.e-8 and .04 - (count-1) * pitch - .01 >= 5.e-7 - 1.e-15,
            "Separate the repeated 10 mm cuts and leave at least 0.0005 mm to the outer stock edge")
    return pitch


def _copies(graph, count):
    geometry = defaultdict(set)
    roles = defaultdict(list)
    fixed = Counter()
    for index, node in graph.nodes.items():
        if node.kind != 14:
            continue
        names = attributes(graph, index)
        require("FACE_ID_2001" in names and len(names["FACE_ID_2001"]) == 2, "Unexpected native face identification")
        producer = names["FACE_ID_2001"][0]
        require(len(producer) >= 5 and producer[1] in (34, 44, 51), "Unexpected native feature owner")
        if producer[1] != 51:
            fixed[producer[1]] += 1
            continue
        require(len(producer) == 13 and producer[0] == 57 and producer[7] == 44,
                "The patterned face no longer owns its original Pocket reference")
        copy = producer[4]
        roles[copy].append((producer[6], producer[10]))
        ids = geometry[copy]
        ids.add(reference(graph, index, "surface"))
        for loop in walk(graph, reference(graph, index, "loop"), "next"):
            for fin in walk(graph, reference(graph, loop, "fin"), "forward"):
                edge, vertex = (reference(graph, fin, field) for field in ("edge", "vertex"))
                ids.add(reference(graph, edge, "curve"))
                ids.add(reference(graph, vertex, "point"))
    require(fixed == {34: 6, 44: 4} and set(geometry) == set(range(1, count)), "The original stock or Pocket changed")
    owned = set()
    for copy, ids in geometry.items():
        require(len(roles[copy]) == 5 and set(roles[copy]) == _COPIED_FACES and owned.isdisjoint(ids)
                and Counter(graph.nodes[i].kind for i in ids) == {29: 8, 30: 12, 50: 5},
                "The copied Pocket has an unmeasured trimmed boundary")
        owned.update(ids)
    return geometry


def _orbit(graph, count, pitch):
    copies = _copies(graph, count)
    seed_offsets = {value(graph, i, "pvec")[0] for i, n in graph.nodes.items() if n.kind == 29
                    and value(graph, i, "pvec")[1] == .01 and abs(value(graph, i, "pvec")[0]) < 1.e-14}
    require(len(seed_offsets) == 1, "Missing skew of the original native sketch corner")
    skew, = seed_offsets
    positions = {}
    for copy, ids in copies.items():
        for index in ids:
            x, y, z = value(graph, index, "pvec")
            require(y in (0., .01) and any(isclose(z, v, rel_tol=0., abs_tol=2.e-15) for v in (-.005, .012)),
                    "The patterned native coordinate is off a measured Pocket boundary")
            # The lower intersection point and the top-left edge retain the
            # small native sketch skew. Other left origins lie exactly on D1.
            left = skew if y == .01 or (graph.nodes[index].kind == 29 and z < 0) else 0.
            base = .01 if x == copy * pitch + .01 else left
            require(x == copy * pitch + base, "The native instance location differs from its driving pitch")
            positions[index] = (copy, base, y, z)
    return positions


def _history(graph, delta):
    journal = Journal(delta, _NEW, graph, expected_marks=5)
    active, seed, stock, before_stock, initial = journal.replay()
    require(Counter(n.type for n in seed.values())[14] == 10 and Counter(n.type for n in seed.values())[16] == 24,
            "The pattern rollback did not recover the original Pocket")
    stock_box(stock, (-.015, .015), active)
    require(all({n.type for n in state.values()} == {79, 80, 101} for state in (before_stock, initial)),
            "A solid precedes the original stock")
    return (seed, stock, before_stock, initial)


def _set_positions(graph, owned, pitch):
    for index, (copy, base, y, z) in owned.items():
        graph.set_value(graph.nodes[index], "pvec", [copy*pitch+base, y, z])


def _decoded(partition):
    main, tail = split_partition(partition)
    delta, rest = split_partition(tail)
    require(not rest, "Unexpected additional native geometry frames")
    graph = codecs()[1]["decode"](xt, main)
    require(graph.schema_name == _NEW and graph.encode(xt) == main, "Unmeasured active native geometry schema")
    return graph, tail, delta


def _body_name(graph, delta):
    names = []
    for state in Journal(delta, _NEW, graph, expected_marks=5).replay():
        bodies = [node for node in state.values() if node.type == 12]
        fields = [node for node in state.values() if node.type == 98]
        require(len(fields) == len(bodies) == int(len(names) < 3), "Unexpected pattern body-name history")
        if fields:
            _attribute(state, _keys(state), fields[0], bodies[0])
            names.append((fields[0].index, _name(fields[0])))
        else:
            names.append((None, None))
    require([name for _, name in names[1:]] == ["Dual-depth machining", "Two-sided stock", None, None],
            "The pattern does not belong to the original named Pocket and stock")
    return names[0]


def rename_body(partition, *, allowed, name):
    """Change the terminal feature's implicit body name only, preserving exact earlier states."""
    graph, tail, delta = _decoded(partition)
    index, old = _body_name(graph, delta)
    if old == name:
        return partition
    require(old in allowed, "The patterned body has a separately assigned native name")
    set_active_name(graph, index, expected=old, name=name)
    require(_body_name(graph, delta) == (index, name), "The native pattern body-name owner changed")
    return frame(graph.encode(xt)) + tail


def _fingerprint(graph, owned, delta):
    # Normalize only the typed X components of the proven, original-Pocket
    # copy orbits. The complete rollback, ownership IDs, and every other
    # geometric field and encoded byte remain part of this signature.
    _set_positions(graph, owned, 0.)
    return sha256(sha256(graph.encode(xt)).digest() + sha256(delta).digest()).hexdigest()


def rewrite_partition(partition, count, before_mm, after_mm, *, label=None):
    before, after = pitch_m(count, before_mm), pitch_m(count, after_mm)
    graph, source_tail, delta = _decoded(partition)
    owned = _orbit(graph, count, before)
    older = _history(graph, delta)
    known = _fingerprint(graph, owned, delta) in _FINGERPRINTS
    if not known and label is not None:
        # A user-chosen feature name is also stored as a body-owned UTF-16
        # attribute. Qualify exactly one observed native name substitution.
        index, source_name = _body_name(graph, delta)
        require(source_name == label, "The custom pattern body name differs from the feature name")
        for measured in _MEASURED_NAMES:
            set_active_name(graph, index, expected=source_name, name=measured)
            known = _fingerprint(graph, owned, delta) in _FINGERPRINTS
            set_active_name(graph, index, expected=measured, name=source_name)
            if known:
                break
    require(known, "Unknown native pattern geometry or rollback record")
    _set_positions(graph, owned, after)
    require(_orbit(graph, count, after) == owned, "Native pattern reference ownership changed")
    for previous, result in zip(older, _history(graph, delta), strict=True):
        require(previous.keys() == result.keys() and all(
            (node.type, node.f) == (result[i].type, result[i].f) for i, node in previous.items()),
            "An earlier native modeling state moved with the pattern")
    return frame(graph.encode(xt)) + source_tail
