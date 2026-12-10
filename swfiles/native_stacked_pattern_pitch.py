# SPDX-License-Identifier: LGPL-2.1-or-later
"""Move native Pocket copies in both the terminal Mirror and the preceding linear-pattern state."""
from collections import Counter, defaultdict
from hashlib import sha256
from math import isclose
from struct import pack, pack_into

from .native_body_position import require
from .native_corner_mirror_depth import _face_paths
from .native_corner_pattern_pitch_geometry import _decoded, pitch_m
from .native_corner_pocket_journal import Journal, _NEW, stock_box
from .native_mirror_body_names import set_active_name
from .native_patterned_cut_radius_rollback import frame
from .sw2fc import xt


# Native control and cold-resave signatures. Only the verified copy X positions
# and the body-owned active Mirror name are normalized for source recognition.
_SIGNATURES = {
    "bd34cb5251ab73ca1f4fe86c1ec3f9b132bc2d53c7cc06d00791ffb2260e1713",
    "5e8d40c22a3a0f4d2982f6c9e42f62a060c32e9d82c8d3045cb70f61a9406a42",
    "4cd9b19ac2ef5ab17d811f505ff1ade7356fc074e585e5cab60a5d56d82ff6c9",
    "716eba1456cf79e3dc2eae3cf9cf3c518fe9d49f54a6a5ab3e8ad50b0dcabf04",
    "19eef42d19ebadafe533f0adc8e98c50ebd15c5c6eea429f992222c71dea5b1e",
    "b7a7d2389debc295f9baefc722e462f979ba91e02691127fd90b13f4c6253b35",
    "5beeedae887a4a3f7c58aaf667ff864ecfb1f8cd8c3a8e4d54db2d0bcff2bcd8",
    "4e71426b57cbe55c11167ff53bfd73473e89963d73f94ee9120813021ad429c5",
    "78ac721e17a9edd8070bcc53a3ee0bc23cdefe05d8bb3905f56a7805c52a141b",
    "bc7491e20a4ee92601e3adddcf15f27b6e6eaf4a13f6cb224a705e8a4febf72f",
    "ac6982c77b54e7f396593f5eba8ef357819eeb1e1139d1c047f3403d94bf73a9",
    "0da70a0fabe396844406a2df6a659d5646fb68f11210682fdcd4e034c641a937",
    "5b429706dd4e32b67d8994cb57b0fc0e05422ec17e2350e41fbbe59988ab82c7",
    "b0ad7bbb01ac7f5e114a76bae03fa2b36872dd12f95e56fa45abb98996b0d4d2",
    "c79e15bf39384c3ff66ae29952527ebda18af5d001932ff5a04d582700924064",
    "fcd308cdb15a44ed56d3975f774386823253813338819e227823e257ddc7293d",
    # Native reopen, D3 edit and Save As of four appended Mirrors and four
    # files returned through a second independent FreeWorks editing cycle.
    "b2fed8967b1f43eafa82645850cd4ec8da815b1a345cad42ba940f2b132f6b7b",
    "81702d69a1fac64ce18d2bb0471dd0abafc1dcd70e2b3ee9c1bb4fb5de41354f",
    "90f504008c4bc3d0a5f0f90300bd4a6042c665b3413b16136781dc13e190b809",
    "8c5946d8187e3de9509d88ebd7bbd7a9165c9d3188d134d8fcbffd55b80443ea",
    "aec35830b314c29bf636fd44c57b0540d4aeae04d7f56ecb9d2cc0709386737f",
    "9936bbc5ca425eeb839074756efdfd6f15d15aabdf5de0a84ab12c16a1b2e778",
    "863dfbcc6d186521ee3fc43dc219a40a4be7d95543292ec34378dba524dcf845",
    "e9fdb57c7ab0412cfff5f41bf1863e3776943bb75662a83a525813bef507920b",
    # SOLIDWORKS resaves of independently authored trees. The four body
    # names are checked against their owners before comparison.
    "dc511dd7363969542df6d3acf0aa3567c2bcb4debe89ce06cc507e56b74079db",
    "3b62b0e7053c8e2633ae67ecdf937f8665197f960e522b9d2a0e66d95c40b4a8",
    "f141f146f82adc14b185d1fe4a2da0d09dc1f7ade92d67acfd546244d8b3fdb3",
    "8676b2459d26b1506bd7bab6d9bddc2c792a40c4af75ae82b0c8baff962ac70b",
}


def _walk(state, first, link):
    index, visited = first, set()
    while index and index not in visited:
        visited.add(index)
        yield state[index]
        index = state[index][link]
    require(index in (0, first), "Invalid native loop or fin chain")


def _copy_geometry(state, count, mirrored):
    groups, faces = defaultdict(set), defaultdict(list)
    for owner, paths in _face_paths(state).items():
        source = [(p[4:] if p[:2] == [59, 52] else p, p[:2] == [59, 52]) for p in paths]
        if source[0][0][:2] != [57, 51]:
            require(all(p[1] in (34, 44) for p, _ in source), "Unexpected original stock or Pocket face")
            continue
        require(all(len(p) == 13 and p[:2] == [57, 51] and p[7] == 44 for p, _ in source),
                "The copy is detached from the original linear pattern and Pocket")
        ordinal = source[0][0][4]
        require(all(p[4] == ordinal for p, _ in source), "One face belongs to multiple pattern instances")
        faces[ordinal].append(frozenset((p[6], p[10], reflected) for p, reflected in source))
        face = state[owner]
        group = groups[ordinal]
        group.add(state[face["surface"]])
        for loop in _walk(state, face["loop"], "next"):
            for fin in _walk(state, loop["fin"], "forward"):
                group.add(state[state[fin["edge"]]["curve"]])
                group.add(state[state[fin["vertex"]]["point"]])
    expected = {frozenset({(81, 0, False)}), frozenset({(81, 0, True) if mirrored else (81, 1, False)})}
    for wall in (2, 3, 4):
        expected.add(frozenset([(83, wall, False), (83, wall, mirrored)]))
    require(set(groups) == set(range(1, count)), "Unrecognized pattern instances in the native state")
    occupied = set()
    for ordinal, nodes in groups.items():
        require(len(faces[ordinal]) == 5 and set(faces[ordinal]) == expected and occupied.isdisjoint(nodes)
                and Counter(n.type for n in nodes) == {29: 8, 30: 12, 50: 5},
                "A native copied Pocket has an unknown trimmed boundary")
        occupied.update(nodes)
    return groups


def _roles(journal, count, pitch):
    states = list(journal.replay())
    sizes = [Counter(n.type for n in st.values()) for st in states]
    require(all((s[12], s[14], s[16]) == (1, 10+5*(count-1), 24+12*(count-1)) for s in sizes[:2])
            and (sizes[2][14], sizes[2][16]) == (10, 24), "Unexpected native Mirror, pattern or Pocket topology")
    stock_box(states[3], (-.015, .015), states[0])
    require(all({n.type for n in st.values()} == {79, 80, 101} for st in states[4:]), "A solid precedes the Pad")
    roles = {}
    for mark, state in enumerate(states[:2]):
        mirrored = mark == 0
        seed_x = {n["pvec"][0] for n in state.values() if n.type == 29 and n["pvec"][1] == .01
                  and abs(n["pvec"][0]) < 1.e-14}
        require(len(seed_x) == 1, "The original Pocket no longer has a unique native sketch corner")
        skew, = seed_x
        for ordinal, nodes in _copy_geometry(state, count, mirrored).items():
            for n in nodes:
                x, y, z = n["pvec"]
                require(y in (0., .01) and any(isclose(z, level, abs_tol=2.e-15, rel_tol=0.)
                        for level in ((-.012 if mirrored else -.005), .012)), "Unexpected native cut point or surface")
                left = skew if y == .01 or (not mirrored and n.type == 29 and z < 0) else 0.
                base = .01 if x == ordinal*pitch+.01 else left
                role = (ordinal, base)
                require(x == ordinal*pitch+base and roles.setdefault(n, role) == role,
                        "Native active and rollback geometry disagree with the saved pitch")
    require(all(roles.keys().isdisjoint(st.values()) for st in states[2:]), "Moving a copy would change an original feature")
    return states, roles


def _encode(raw, graph, journal, states, roles, pitch):
    delta = bytearray(raw)
    for image, offset in journal.position_offsets.items():
        if image in roles:
            ordinal, base = roles[image]
            pack_into(">d", delta, offset, ordinal*pitch+base)
    originals = []
    try:
        for i, image in states[0].items():
            if image in roles:
                ordinal, base = roles[image]
                node = graph.nodes[i]
                previous = graph.value(node, "pvec")
                originals.append((node, previous))
                graph.set_value(node, "pvec", [ordinal*pitch+base, *previous[1:]])
        return graph.encode(xt), bytes(delta)
    finally:
        for node, position in originals:
            graph.set_value(node, "pvec", position)


def _inspect(partition, count, pitch):
    graph, _, raw = _decoded(partition)
    journal = Journal(raw, _NEW, graph, expected_marks=6)
    states, roles = _roles(journal, count, pitch)
    return raw, graph, journal, states, roles


def _signature(raw, graph, journal, states, roles):
    primary, rollback = _encode(raw, graph, journal, states, roles, 0.)
    return sha256(pack(">I", len(primary))+primary+rollback).hexdigest()


def _known_source(signature, source, mirror_name):
    from .native_pattern_mirror_save import _body_labels
    raw, graph = source[:2]
    names, owner = _body_labels(graph, raw)
    require(mirror_name is None or names[0] == mirror_name,
            "The stacked Mirror feature and its implicit solid body have different names")
    canonical = "Mirrored pattern"
    if names[0] == canonical:
        return signature in _SIGNATURES
    set_active_name(graph, owner, expected=names[0], name=canonical)
    try:
        return _signature(*source) in _SIGNATURES
    finally:
        set_active_name(graph, owner, expected=canonical, name=names[0])


def rewrite_partition(partition, old_mm, new_mm, *, count, mirror_name=None, body_names=None):
    old, new = pitch_m(count, old_mm), pitch_m(count, new_mm)
    if count == 2:
        # Native geometry has the correct mass properties even closer to the
        # seed. Stock Open CASCADE could not verify the mirrored finite solid
        # at gaps through 0.0001 mm after reconstruction from the stored faces.
        require(min(old_mm, new_mm) >= 10.0002, "Leave 0.0002 mm between these two mirrored Pocket instances")
    source = _inspect(partition, count, old)
    signature = _signature(*source)
    known = _known_source(signature, source, mirror_name)
    if not known and body_names is not None:
        # A newly authored document may name all four distinct implicit bodies.
        # Check the same complete geometry signature after removing only those
        # four owner-bound strings. Encode the edit on the original geometry.
        from .native_pattern_mirror_author import rename_bodies
        standard = ("Mirrored pattern", "Notch array" if count == 2 else "Repeating notches",
                    "Dual-depth machining", "Two-sided stock")
        neutral = rename_bodies(partition, body_names, standard)
        known = _signature(*_inspect(neutral, count, old)) in _SIGNATURES
    require(known, "Unknown native stacked pattern geometry or rollback history")
    if new == old:
        return partition
    active, rollback = _encode(*source, new)
    output = frame(active)+frame(rollback)
    validated = _inspect(output, count, new)
    # Removing only the proven pitch offsets must reproduce every other byte
    # of the entire native primary and six-state rollback document.
    require(_signature(*validated) == signature, "The pitch edit altered native feature ownership or an older state")
    return output
