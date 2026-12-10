# SPDX-License-Identifier: LGPL-2.1-or-later
"""Qualify the earlier states of the fixed 40 mm stock/Pocket history for depth-only edits."""
from functools import lru_cache
from hashlib import sha256
from struct import pack

from .native_body_position import PARTITION, codecs, require
from .native_corner_pocket_journal import Journal, _NEW, bound_fields, stock_box
from .native_cylinder_2022_parasolid import split_partition
from .sw2fc import xt


_EDGE = "EDGE_AUTOMATION_2_2001"
_FACE = "FACE_AUTOMATION_2_2001"
_COLOR = "SDL/TYSA_COLOUR_2"
_DENSITY = "SDL/TYSA_DENSITY"
# Digests of the native rollback operations, not of a file or a compression frame.
# The two cut->stock variants update the Pad's implicit name in place or restore
# it at another index. The next two transitions also match the independent scaffold.
_CUT_TO_STOCK = {
    "23401d68a4ce9251563b809d105a78871872329caabe489970a5d45bc6258324",
    "7c397a7b09cdbe7363f38e781b49de7e263e05ebf40d4a9a5ff3548e42da040f",
}
_EARLIER = (
    "b9fd638056b0384f870e237e5e2faa6a93b7aa0fa0e2be0bb60e267689c135e7",
    "fca502063481071a78021a68da949f0451fe40bbac61c72d7a0d27af028a4c65",
)


def _keys(state):
    """Resolve allocator indexes to unique native object IDs or explicit owning fields."""
    keyed = {}
    for index, n in state.items():
        if n.type in (12, 74, 101):
            key = (n.type,)
        elif n.type == 79:
            key = (79, n["string"])
        elif n.type == 80:
            key = (80, state[n["identifier"]]["string"])
        elif n.type == 17:
            key = (17, state[n["edge"]]["node_id"], state[n["loop"]]["node_id"])
        elif "node_id" in n.f:
            key = (n.type, n["node_id"])
        else:
            require(n.type in (82, 83, 98), "Unknown rollback entity")
            continue
        keyed[index] = key
    for n in state.values():
        if n.type != 81:
            continue
        for slot, target in enumerate(n["fields"]):
            if target:
                require(target not in keyed and state[target].type in (82, 83, 98), "Shared or unexpected attribute field")
                keyed[target] = (state[target].type, n["node_id"], slot)
    require(keyed.keys() == state.keys() and len(set(keyed.values())) == len(state), "Ambiguous rollback entity identities")
    return keyed


def _name(n):
    units = n["values"]
    require(0 < len(units) <= 512 and all(type(v) is int and -32768 <= v <= 32767 for v in units),
            "Invalid implicit native body name")
    # Parasolid type 98 stores UTF-16 code units in signed 16-bit 'w' cells.
    text = b"".join(pack(">h", u) for u in units).decode("utf-16-be")
    require(text.strip() and not any(ord(c) < 32 for c in text), "Invalid text in implicit native body name")
    return text


def _optionals(state, keyed):
    by_key = {key: state[i] for i, key in keyed.items()}
    present = [name for name in (_FACE, _EDGE) if (80, name) in by_key]
    # A further native Save As reordered these same two well-typed declarations.
    if len(present) == 2 and keyed[by_key[80, _COLOR]["next"]] == (80, _EDGE):
        present.reverse()
    chain = [_COLOR, *present, _DENSITY]
    for owner, successor in zip(chain, chain[1:]):
        require(keyed[by_key[80, owner]["next"]] == (80, successor), "Unexpected native definition order")
    for name in present:
        n = by_key[80, name]
        owners = [0] * 16
        owners[4 if name == _FACE else 6] = 1
        expected = {"type_id": 9000, "actions": [0, 0, 0, 0, 3, 6, 0, 0], "field_names": 0,
                    "legal_owners": owners, "fields": [9, 1]}
        require({k: v for k, v in n.f.items() if k not in ("identifier", "next")} == expected
                and keyed[n["identifier"]] == (79, name), "Unknown automation attribute definition")
    return present


def _fields(journal, node):
    if node.type in journal.schemas:
        return journal.schemas[node.type]
    return journal.primary.schemas[node.type].fields


def _literal(value):
    if isinstance(value, list):
        return tuple(_literal(v) for v in value)
    if isinstance(value, float):
        return value.hex()
    return value


def _prior(journal, states, keys, names):
    active, stock, _, _ = states
    normalized = bound_fields(active, stock, fresh=True)
    all_records = []
    for state, keyed in zip(states[1:], keys[1:]):
        optional = _optionals(state, keyed)
        records = {}
        for index, node in state.items():
            key = keyed[index]
            if key[0] in (79, 80) and key[1] in optional:
                continue
            fields = []
            for name, fmt, count, transmitted in _fields(journal, node):
                v = node[name]
                if state is stock and index in normalized and name == "values":
                    # bound_fields compared these source-owned integer arrays and their active counterparts.
                    item = ("source-bound array", len(v))
                elif key == (98, 224, 0) and name == "values":
                    text = _name(node)
                    require(state is stock and (not names or text == names[0]), "Wrong rollback Pad name")
                    item = ("stock label",)
                elif key == (80, _COLOR) and name == "next":
                    item = (80, _DENSITY)   # _optionals checked the full chain before collapsing it.
                elif fmt == "p" and transmitted:
                    item = (keyed[v] if v else ()) if count == 1 else tuple(keyed[t] if t else () for t in v)
                else:
                    item = _literal(v)
                fields.append((name, item))
            records[key] = tuple(fields)
        all_records.append(records)
    return tuple(all_records)


@lru_cache(maxsize=1)
def _neutral_prior():
    from .native_corner_pocket_author import _records
    main, tail = split_partition(_records()[PARTITION])
    raw, rest = split_partition(tail)
    require(not rest, "Unexpected packaged neutral rollback")
    graph = codecs()[1]["decode"](xt, main)
    journal = Journal(raw, _NEW, graph)
    states = tuple(journal.replay())
    return _prior(journal, states, tuple(_keys(s) for s in states), None), graph.schemas


def _operation(journal, change, current, prior_keys, current_keys, automation):
    def attribute(n):
        definition = current_keys[n["definition"]][1]
        return ("attribute", definition, current_keys[n["owner"]])
    fields = {target: ("field", attribute(n), slot) for n in current.values() if n.type == 81
              for slot, target in enumerate(n["fields"]) if target}
    removed = []
    for index, kind in change.removed.items():
        if index in automation:
            continue
        if kind == 81:
            key = attribute(current[index])
        elif kind in (82, 83, 98):
            key = fields[index]
        else:
            key = current_keys[index]
        removed.append((kind, key))
    words = [("removed", key) for key in sorted(removed, key=repr)]
    for tag, group in (("older", change.older), ("restore", change.restored)):
        for index, n in sorted(group.items(), key=lambda entry: repr(prior_keys[entry[0]])):
            key = prior_keys[index]
            words.append((tag, key))
            encoded = dict(journal.image_bytes[n])
            for name, fmt, count, transmitted in journal.schemas[n.type]:
                if fmt != "p" or not transmitted:
                    continue
                reader = xt._Reader(encoded[name], True)
                targets = [n[name]] if count == 1 else n[name]
                for slot, expected in enumerate(targets):
                    target, status = reader.ptr(), reader.byte()
                    require(target == expected and status in (0, 1), "Inconsistent rollback pointer encoding")
                    words.append((tag, key, name, slot, prior_keys[target] if target else None, status))
                require(reader.p == len(encoded[name]), "Extra native pointer bytes")
    return sha256(repr(words).encode("ascii")).hexdigest()


def _automation(state, keyed, removed):
    definitions = _optionals(state, keyed)
    require(_EDGE in definitions, "Unmeasured stock revision before edge automation")
    automation = set()
    for name in definitions:
        owner_type, count = (14, 10) if name == _FACE else (16, 24)
        attrs = [n for n in state.values() if n.type == 81 and keyed[n["definition"]] == (80, name)]
        owners = {idx for idx, n in state.items() if n.type == owner_type}
        require(len(attrs) == len(owners) == count and {n["owner"] for n in attrs} == owners
                and all(n["fields"] == [0, 0] and n.index in removed for n in attrs),
                "Unexpected active face or edge automation ownership")
        automation.update(n.index for n in attrs)
    return automation


def require_source(journal, states, stock_limits, *, feature_names=None):
    """Qualify a source for terminal Pocket depth edits that preserve the entire journal verbatim."""
    try:
        require(journal.primary.schema_name == _NEW and tuple(stock_limits) == (-.015, .015), "Unknown two-sided stock")
        states = tuple(states)
        require(len(states) == len(journal.marks) == 4, "Expected all four native rollback states")
        active, stock, _, _ = states
        keys = tuple(_keys(s) for s in states)
        definitions = _optionals(active, keys[0])
        require(all(_optionals(state, keyed) == definitions for state, keyed in zip(states[1:], keys[1:])),
                "The declared automation chain changes across rollback marks")
        stock_box(stock, .015, active)
        reference, schemas = _neutral_prior()
        require(all(k in schemas and schema.fields == schemas[k].fields for k, schema in journal.primary.schemas.items())
                and all(k in schemas and fields == schemas[k].fields for k, fields in journal.schemas.items()),
                "Unknown primary or rollback entity schema")
        owner, = [n for n in active.values() if keys[0][n.index] == (81, 224)]
        active_names = [n for n in active.values() if n.type == 98]
        require(keys[0][owner["definition"]] == (80, "SWIMPLICITBODYNAME_ID_U") and keys[0][owner["owner"]] == (12,)
                and len(active_names) == 1 and keys[0][active_names[0].index] == (98, 224, 0), "Wrong implicit name owner")
        name = _name(active_names[0])
        if feature_names is not None:
            require(len(feature_names) == 2 and name == feature_names[1], "Wrong active Pocket name")
        require(_prior(journal, states, keys, feature_names) == reference, "Stock or earlier native state differs")
        marks = []
        index = journal.current
        while index and len(marks) < 4:
            marks.append(journal.marks[index])
            index = marks[-1].previous
        first, second, third, fourth = marks
        require(not index and first.index == max(active) + 2 and second.index == first.index + 1
                and third.index == fourth.index + 1 and (first.key, second.key, third.key, fourth.key) == (1, 5, 4, 0)
                and first.identifier == second.identifier + 3 and second.identifier > third.identifier == 3
                and fourth.identifier == 1 and second.counts == (158, 0, 0)
                and third.counts == fourth.counts == (0, 0, 0), "Unrecognized rollback mark chain")
        change = journal.changes[first.index]
        automation = _automation(active, keys[0], change.removed)
        restored_name = int(any(n.type == 98 for n in change.restored.values()))
        require(first.counts == (146 + 2 * len(automation) + restored_name, 24 + restored_name, 31)
                and fourth.index == first.index + len(change.restored) + 2 and journal.map_ends == [66-restored_name, 1, 1],
                "Rollback allocator counts or map terminators disagree")
        signatures = [_operation(journal, journal.changes[m.index], states[i], keys[i+1], keys[i],
                                 automation if i == 0 else ()) for i, m in enumerate(marks[:3])]
        require(signatures[0] in _CUT_TO_STOCK and tuple(signatures[1:]) == _EARLIER,
                "Rollback images, pointer flags, or removal map differ from their native owners")
    except (KeyError, TypeError, IndexError, UnicodeError) as error:
        raise ValueError("Invalid two-sided stock rollback source") from error
