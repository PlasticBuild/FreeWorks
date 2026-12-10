# SPDX-License-Identifier: LGPL-2.1-or-later
"""Move the seed Pocket floors beneath a measured 2024 Front Plane feature Mirror."""
from collections import Counter
from hashlib import sha256
from math import isclose, isfinite
from struct import pack, pack_into, unpack_from

from . import corner_pocket_dual_depth
from .native_body_position import CONFIG, HISTORY, KEYWORDS, PARTITION, codecs, require
from .native_corner_pocket_journal import Journal, _NEW, bound_fields, stock_box
from .native_counterbore_pmi import PMI
from .native_cylinder_2022_parasolid import split_partition
from .native_cylinder_2024_records import _length_format
from .native_patterned_cut_radius_rollback import frame
from .part_save_version import format_from_streams
from .sldtree.archive import read_classes
from .sw2fc import xt


_CAPS = (-.015, .015)
# Four native insertions and four independently rebuilt native returns. Each
# signature includes every byte of both streams except the marked Z fields.
_QUALIFIED = {
    "b67989c282f88f36cfb1b6e8002fa0ebf72a03a964b436ef3937f0fd544dc738",
    "d83c631f7b403943f4e777db8e10ed4e8a35857f7519415a38cf7ccfc0af0db5",
    "35c5563377918cadef40ac39f2cba5707bd676e8b08b9912aa0f1734c45553d1",
    "ab29b1bcca9999dd7267540fb6f01911431fa18b12e058473a4cc96fa7bf766e",
    "081cd65463ca565f95c5e780381e4827b20a80da6f29f1e19dc1685fade91985",
    "1fdf2f28b74019e0f0944e9cb72bcfa514ff26ef777d5c4924a43b4d57424fdc",
    "b835e92baa3297d592cce9cb3b26e6302d885f32c866e846448d37c80d72a01a",
    "56db23e536ecac275f7c1b3268501a45e91f1eac4982d0d98d8e5b964dc6143c",
}

_DEFAULT_BODY_NAMES = ("Reflected pocket", "Dual-depth machining", "Two-sided stock")
# Signatures of independently saved SOLIDWORKS parts after replacing only the
# three typed, owner-checked body defaults with the names above. Keep the two
# dominance families separate. All other native fields remain part of the hash.
_NAMED_WITNESSES = {
    False: {  # D2 is greater: Japanese, Unicode and their respective native resaves
        "fe16532ffb271eeb09793bd35343660f15e6c509c469ed658fdd926d2cf63e31",
        "15ae272a5282b18bd6a2968d97a0f01859295916403cee0a06bcc0f5f9a859db",
        "6f54ca991e24b8acee6cf7cd39fecf37f7aca2a8109d6b6b16bfc01d113e070f",
        "b3a7a2684f5ea170ff3e88afc24a93cdf94cd2628734047a395f5acb107354b7",
    },
    True: {  # D1 is greater: the four already qualified native returned histories
        "543647a96d8bf39f97f88513122b770a8818e9c00d56d9a7f7ad21c9dc62a3dd",
        "24268c314167d1414af25a50ff6cd24d94c041efe9cf95126a8dd82306bb32e2",
        "b8dfeae15751a52aa4702f568f9593dcd60c2d4382e2bf80efeeed6e5c7bd56f",
        "185169fbfbbfceff6a78fdd877475d61985fb316824961365e245664317c779d",
    },
}


def _levels(a, b):
    require(all(isfinite(d) and 1e-8 < d < .015 - 1e-8 for d in (a, b)) and abs(a-b) > 1e-8,
            "Mirror floors must stay distinct between the sketch and the stock caps")
    return {"stock-": -.015, "stock+": .015, "seed-": -a, "seed+": b,
            "reflected-": -b, "reflected+": a}


def _state_rings(mark, negative_dominant):
    # All active (point, straight-line, planar-surface) origins at each level.
    origin_counts = {"stock-": (4, 8, 5), "stock+": (4, 4, 1)}
    if mark == 0 and negative_dominant:
        origin_counts.update({"seed-": (4, 4, 1), "reflected+": (4, 4, 1), "seed+": (0, 3, 2)})
    elif mark == 0:
        origin_counts.update({"reflected-": (4, 4, 1), "seed+": (4, 7, 3)})
    elif mark == 1:
        origin_counts.update({"seed-": (4, 4, 1), "seed+": (4, 7, 3)})
    return origin_counts


def _face_paths(state):
    by_face = {}
    for node in state.values():
        if node.type != 81 or state[node["owner"]].type != 14:
            continue
        if state[state[node["definition"]]["identifier"]]["string"] != "FACE_ID_2001":
            continue
        fields = node["fields"]
        require(len(fields) == 4 and fields[:2] == [0, 0] and all(state[i].type == 82 for i in fields[2:]),
                "Unrecognized Mirror face attribute")
        by_face.setdefault(node["owner"], []).append(state[fields[2]]["values"])
    return by_face


def _check_faces(state, roles, mark, negative_dominant):
    paths = _face_paths(state)
    floors, walls, stock, mirrored = Counter(), set(), set(), 0
    for face in (n for n in state.values() if n.type == 14):
        local = set()
        role = roles[state[face["surface"]]]
        for path in paths[face.index]:
            reflected = path[:2] == [59, 45]
            if reflected:
                require(mark == 0 and path[3] == 0, "Unexpected Mirror attribution beneath the Mirror")
                path = path[4:]
                mirrored += 1
            tag, feature, _, zero, side = path[:5]
            require(zero == 0, "Unrecognized native face attribution")
            if tag in (40, 74):
                require(feature == 34 and not reflected and role == ("stock+" if tag == 40 and side == 1 else "stock-"),
                        "Stock face disagrees with its Pad ownership")
                stock.add((tag, side))
            elif tag == 81:
                require(feature == 44 and side in (0, 1), "Unrecognized seed Pocket floor attribution")
                expected = (("reflected-", "reflected+") if reflected else ("seed+", "seed-"))[side]
                require(role == expected, "Mirror floor disagrees with its source Pocket side")
                floors[role] += 1
            else:
                require(tag == 83 and feature == 44 and side in (2, 3) and role == "seed+",
                        "Unrecognized Pocket wall provenance or surface origin")
                local.add(side)
        require(len(local) <= 1, "Mirror wall has conflicting parent sides")
        walls.update(local)
    expected = ("seed-", "reflected+") if negative_dominant else ("reflected-", "seed+")
    require(stock == {(40,0), (40,1), (74,1), (74,2), (74,3), (74,4)}
            and floors == Counter(expected if mark == 0 else ("seed-", "seed+")) and walls == {2,3}
            and (mirrored in (1,3) if mark == 0 else mirrored == 0), "Unexpected Mirror or original Pocket faces")


def _roles(journal, levels, extra_body_matches=()):
    states = tuple(journal.replay())
    active, seed, stock, earlier, initial = states
    stock_box(stock, _CAPS, seed)
    stock_box(stock, _CAPS, active)
    bound_fields(seed, stock, fresh=True, extra_body_matches=extra_body_matches)
    for st in (earlier, initial):
        require({n.type for n in st.values()} == {79,80,101}
                and all(not n["body"] for n in st.values() if n.type == 101), "Solid before the Pad")
    by_image = {}
    negative_dominant = -levels["seed-"] > levels["seed+"]
    for mark, state in enumerate(states[:3]):
        populations = Counter(n.type for n in state.values())
        expected_topology = (1,6,12,8) if mark == 2 else (1,10,24,16)
        require(tuple(populations[k] for k in (12,14,16,18)) == expected_topology, "Unrecognized Mirror solid")
        expected = _state_rings(mark, negative_dominant)
        counts = Counter()
        for node in state.values():
            if node.type not in (29,30,50):
                continue
            z = node["pvec"][2]
            matches = [role for role in expected if isclose(z, levels[role], rel_tol=0, abs_tol=2e-15)]
            require(len(matches) == 1, "A Mirror geometry origin has no unique native depth role")
            role, = matches
            require(by_image.setdefault(node, role) == role, "A shared native image would need two different depths")
            counts[role, node.type] += 1
        require(all(tuple(counts[role,k] for k in (29,30,50)) == census for role,census in expected.items()),
                "Unexpected Mirror geometry at an end or Pocket level")
        if mark in (0, 1):
            _check_faces(state, by_image, mark, negative_dominant)
    require(all(n in by_image for n in journal.position_offsets), "Unbound rollback geometry image")
    return states, by_image


def _apply(raw, graph, journal, states, roles, levels, new):
    delta = bytearray(raw)
    for node, offset in journal.position_offsets.items():
        role = roles[node]
        if levels[role] != new[role]:
            pack_into(">d", delta, offset + 16, new[role])
    original_positions = []
    try:
        for index, node in states[0].items():
            if node not in roles:
                continue
            role = roles[node]
            if levels[role] != new[role]:
                owner = graph.nodes[index]
                previous = graph.value(owner, "pvec")
                original_positions.append((owner, previous))
                graph.set_value(owner, "pvec", [*previous[:2], new[role]])
        return graph.encode(xt), bytes(delta)
    finally:
        for owner, previous in original_positions:
            graph.set_value(owner, "pvec", previous)


def _signature(raw, graph, journal, states, roles, levels):
    # Normalize only the proven mutable depth coordinates. All XY components,
    # producer data, flags, node order and rollback contents retain their exact bytes.
    normalized = dict(levels)
    normalized.update({"seed-": -1., "seed+": 2., "reflected-": -2., "reflected+": 1.})
    subject, history = _apply(raw, graph, journal, states, roles, levels, normalized)
    return sha256(pack(">I", len(subject)) + subject + history).hexdigest()


def _inspect(primary, raw, levels, *, extra_body_matches=()):
    try:
        graph = codecs()[1]["decode"](xt, primary)
        require(graph.schema_name == _NEW and graph.encode(xt) == primary, "Cannot reproduce the native Mirror encoding")
        journal = Journal(raw, _NEW, graph, expected_marks=5)
        states, roles = _roles(journal, levels, extra_body_matches)
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError("Incomplete geometry, producer data or rollback fields in the native Mirror") from exc
    return graph, journal, states, roles


def _require_witness(partition, signature, bound, levels, body_names):
    from .native_corner_mirror_lineage import _NATIVE_PARENTS, require_positive_lineage

    if signature in _QUALIFIED:
        return
    negative = -levels["seed-"] > levels["seed+"]
    if body_names is not None and signature not in _NATIVE_PARENTS:
        from .native_mirror_body_names import rename_partition

        # Validate exact feature names and each attribute's native owner before
        # masking them. This temporary partition is used only for comparison.
        canonical = rename_partition(partition, expected=body_names, names=_DEFAULT_BODY_NAMES)
        primary, tail = split_partition(canonical)
        raw, rest = split_partition(tail)
        require(not rest, "Unexpected further canonical Mirror partition data")
        bound = _inspect(primary, raw, levels)
        signature = _signature(raw, *bound, levels)
        if signature in _NAMED_WITNESSES[negative] or signature in _QUALIFIED:
            return
    require(not negative, "Unqualified negative-dominant Mirror resave")
    require_positive_lineage(signature, *bound[1:])


def rewrite_partition(partition, before_mm, after_mm, *, body_names=None):
    old = _levels(*(v/1000 for v in before_mm))
    new = _levels(*(v/1000 for v in after_mm))
    require((before_mm[0] > before_mm[1]) == (after_mm[0] > after_mm[1]),
            "Changing which side dominates a Pocket Mirror needs a different topology")
    primary, tail = split_partition(partition)
    raw, rest = split_partition(tail)
    require(not rest, "Unexpected further Mirror partition data")
    bound = _inspect(primary, raw, old)
    signature = _signature(raw, *bound, old)
    _require_witness(partition, signature, bound, old, body_names)
    if old == new:
        return partition
    edited, delta = _apply(raw, *bound, old, new)
    checked = _inspect(edited, delta, new)
    require(_signature(delta, *checked, new) == signature,
            "The edited Mirror changed a native field outside its certified depth coordinates")
    primary_frame = frame(edited) if edited != primary else partition[:len(partition)-len(tail)]
    return primary_frame + (frame(delta) if delta != raw else tail)


def _depth_records(streams, *, pocket, new_mm, second_mm):
    require(format_from_streams(streams) == 17000 and [k for k in streams if k.endswith("-ResolvedFeatures")] == [HISTORY]
            and pocket.get("type") == "Cut" and pocket.get("both_directions") and not pocket.get("reverse")
            and pocket.get("end") == "blind", "Expected an original two-sided blind 2024 Pocket")
    history = streams[HISTORY]
    rows = corner_pocket_dual_depth.owned_depth_rows(history, feature_id=44, name=pocket["name"],
                                                       version=17000, following_profile_id=45)
    before = (pocket["depth"], pocket["depth2"])
    for key, depth, sign, expected_id in zip(("D1", "D2"), before, (-1, 1), (39, 40), strict=True):
        offset, dimension_id, length = rows[key]
        require(dimension_id == expected_id and (length * 1000 == depth or length == depth / 1000)
                and unpack_from("<d", history, offset + 71)[0] == sign * length,
                "Mirror seed depth disagrees with the original Pocket")
    config = streams[CONFIG]
    unit, places = _length_format(config, read_classes(config))
    out, index, pmi = corner_pocket_dual_depth.rewrite_depths(
        history, streams[KEYWORDS], streams[PMI], feature_id=44, name=pocket["name"], rows=rows,
        new_mm={"D1":new_mm,"D2":second_mm}, display_places=places, display_unit=unit, following_profile_id=45)
    after = tuple(old if unpack_from("<d", out, rows[key][0])[0] == rows[key][2] else requested
                  for key, old, requested in zip(("D1", "D2"), before, (new_mm, second_mm), strict=True))
    return {k: v for k, v in ((HISTORY, out), (KEYWORDS, index), (PMI, pmi)) if v != streams[k]}, before, after


def rewrite_depths(streams, *, pocket, new_mm, second_mm, body_names=None):
    updates, before, after = _depth_records(streams, pocket=pocket, new_mm=new_mm, second_mm=second_mm)
    partition = rewrite_partition(streams[PARTITION], before, after, body_names=body_names)
    if partition != streams[PARTITION]:
        updates[PARTITION] = partition
    return updates
