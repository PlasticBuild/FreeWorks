# SPDX-License-Identifier: LGPL-2.1-or-later
"""Compare a positive-dominant Mirror resave to the typed geometry of its native parent."""
from hashlib import sha256
from math import nextafter

from .native_body_position import require
from .native_corner_replay_input import _keys, _literal, _operation, _optionals, _prior


_EDGE = "EDGE_AUTOMATION_2_2001"
_FACE = "FACE_AUTOMATION_2_2001"
_GEOMETRY = {13, 14, 15, 16, 17, 18, 19, 29, 30, 50}
_REBUILT_DIRECTIONS = {
    (30, 334): (0., 0., -1.), (30, 335): (0., 0., -1.), (30, 336): (0., 0., -1.),
    (50, 329): (-1., 0., 0.), (50, 330): (0., -1., 0.),
}
# Each full resaved encoding is bound to the ancestry read independently from
# the original native part *before* SOLIDWORKS installed the automation records.
_NATIVE_PARENTS = {
    "1a33fe8b78c5cf9a788dd39175064267bda77ef40c39023e54f9e8e14ce21244":
        "72fda3463cedbfd11b347cb632b7497aee261b58ff4813d9b2e6ebb1645f0991",
    "66910339757ec0ce525c8e97e1a6cdf2915a6c7edb20f7d8532967c354124f1d":
        "ea6a0dea534d7793a35427f855bd22228e5007f75aced91c1ab63e09b878d314",
    "8112228e868a514024cad6a7341bd81fd56a7f46f72654bae364a3a119779b3c":
        "bd1e12530abbe12c92119af4af0b64d1e435194a775dcf831fb4026bd30fe5f1",
    "93dded7383dac50694dc3e07cdcb08238fd77b42552d6d140bfc6632d5c90058":
        "5d7658163a2bbba3d69413b1c2ad73a9916d023c37a1cf6830dd0bf0ae97279d",
}


def _digest(rows):
    return sha256(repr(sorted(rows, key=repr)).encode("utf-8")).hexdigest()


def _owned_attributes(state, keys):
    """Walk both directions of each owner's native attribute chain, including automation."""
    assigned = {}
    all_attrs = {i for i, n in state.items() if n.type == 81}
    for owner in state.values():
        if "attributes_groups" not in owner.f:
            continue
        current, previous = owner["attributes_groups"], 0
        while current:
            require(current in all_attrs and current not in assigned, "Ambiguous Mirror attribute chain")
            node = state[current]
            require(node["owner"] == owner.index and node["previous"] == previous,
                    "Detached native Mirror attribute")
            assigned[current] = (keys[node["definition"]][1], keys[owner.index])
            previous, current = current, node["next"]
    require(assigned.keys() == all_attrs, "Unreachable native Mirror attributes")
    return assigned


def _owner_records(state, keys):
    records = {}
    automation = {}
    for index, (name, owner) in _owned_attributes(state, keys).items():
        node = state[index]
        if name in (_FACE, _EDGE):
            require(node["fields"] == [0, 0] and owner not in automation, "Duplicate or nonempty automation record")
            automation[owner] = (name, index)
            continue
        # Native attribute IDs can be reassigned when automation is installed.
        # Resolve by actual owner, definition and persistent FACE_ID producer.
        identity = tuple(state[node["fields"][2]]["values"]) if name == "FACE_ID_2001" else ()
        records.setdefault(owner, []).append((name, identity))
    return {k: tuple(sorted(v)) for k, v in records.items()}, automation


def _geometry(journal, state, keys, roles):
    attributes, automation = _owner_records(state, keys)
    rows = []
    rounded = set()
    for idx, node in state.items():
        if node.type not in _GEOMETRY:
            continue
        key = keys[idx]
        values = []
        for name, fmt, count, sent in journal.primary.schemas[node.type].fields:
            cell = node[name]
            if name == "attributes_groups":
                result = attributes.get(key, ())
            elif name == "pvec":
                result = (_literal(cell[0]), _literal(cell[1]), roles[node])
            elif name in ("direction", "normal") and key in _REBUILT_DIRECTIONS:
                expected = _REBUILT_DIRECTIONS[key]
                rebuilt = tuple(nextafter(c, 0.) if c == -1. else c for c in expected)
                require(tuple(cell) in (expected, rebuilt), "Unmeasured line direction or plane normal")
                if tuple(cell) == rebuilt:
                    rounded.add(key)
                result = expected
            elif fmt == "p" and sent:
                result = keys.get(cell) if count == 1 else tuple(keys.get(v) for v in cell)
            else:
                result = _literal(cell)
            values.append((name, result))
        rows.append((key, tuple(values)))
    # Include the body's actual attribute definitions alongside those of its
    # individual faces and edges. Parent and child have the same non-automation owners.
    rows.append(("body attributes", attributes.get((12,), ())))
    return _digest(rows), automation, rounded


def _ancestry(journal, states, roles):
    keys = tuple(_keys(s) for s in states)
    active, seed = (_geometry(journal, states[i], keys[i], roles) for i in (0, 1))
    records = _prior(journal, states[1:], keys[1:], ("Two-sided stock", "Dual-depth machining"))
    prior = tuple(_digest(mapping.items()) for mapping in records)
    ordered = []
    mark = journal.current
    while mark:
        ordered.append(journal.marks[mark])
        mark = ordered[-1].previous
    require([m.key for m in ordered] == [1,7,5,4,0], "Unmeasured generations in the native Mirror journal")
    transitions = tuple(_operation(journal, journal.changes[ordered[i].index], states[i], keys[i+1], keys[i], ())
                        for i in (1,2,3))
    return (active[0], seed[0], *prior, *transitions), active, seed, keys


def require_positive_lineage(signature, journal, states, roles):
    require(signature in _NATIVE_PARENTS, "Unqualified active Mirror or rollback layout")
    parent, active, seed, keys = _ancestry(journal, states, roles)
    actual = sha256(bytes.fromhex("".join(parent))).hexdigest()
    require(actual == _NATIVE_PARENTS[signature],
            "Geometry, owner, stock state, or earlier pointer differs from the original Mirror")
    require(active[2] == seed[2] == _REBUILT_DIRECTIONS.keys(), "The two live geometry states have unmatched rebuild rounding")
    defs = _optionals(states[0], keys[0])
    require(set(defs) == {_FACE, _EDGE}
            and all(_optionals(s,k) == defs for s,k in zip(states[1:],keys[1:],strict=True)),
            "The automation declarations differ between marks")
    records = active[1]
    faces, edges = ({k for k in keys[0].values() if k[0] == kind} for kind in (14,16))
    reflected_cap = set()
    for n in states[0].values():
        if n.type == 81 and keys[0][n["definition"]][1] == "FACE_ID_2001":
            path = states[0][n["fields"][2]]["values"]
            if path[:2] == [59,45] and path[4:6] == [81,44]:
                reflected_cap.add(keys[0][n["owner"]])
    require(len(reflected_cap) == 1 and {k for k,(kind,_) in records.items() if kind == _FACE} == faces-reflected_cap
            and {k for k,(kind,_) in records.items() if kind == _EDGE} == edges and len(records) == 33
            and not seed[1] and all(i in journal.changes[journal.current].removed for _,i in records.values()),
            "Native automation must belong to all 24 edges and the nine surviving source faces")
