# SPDX-License-Identifier: LGPL-2.1-or-later
"""Change the Y pitch in a full two-row rectangular Pocket pattern and its native rollback."""
from collections import Counter, defaultdict
from hashlib import sha256
from itertools import product
from math import isclose
from struct import pack, pack_into

from .native_body_position import require
from .native_corner_mirror_depth import _face_paths
from .native_corner_pattern_pitch_geometry import _decoded, pitch_m
from .native_corner_pocket_journal import Journal, _NEW, stock_box
from .native_patterned_cut_radius_rollback import frame
from .native_stacked_pattern_pitch import _walk
from .sw2fc import xt


# Original measurements normalize only owner-bound second-row Y coordinates.
# _NATIVE_ROW_CORNERS also accounts for the seed edge's X slope during edits.
_LAYOUTS = {
    "67565028b6daf11510a9530d50112dfad549f563cab19ab78871c53422b2b479",
    "6b17d882c08770d3533e0a1a0ad8014bd444b72c4843ff0b8f9657cce51b8c18",
    "a0cb46e46c60779e88c2dc5ea61acdd653df59c30dd01439a3aabd06c736253e",
    "652311df1a7879e52f17e1d4873c3ea88abba844320db31bdf001dc83daa7b8a",
    # Four independent native D3 edits, normalized to the source's X pitch.
    # Checked every point, curve and plane coordinate, face path and boundary
    # edge in all states against the standalone X rewrite before enrollment.
    "84ec8c62f0fa52088444ff59663f96bc86d46d7a5464e82524ee28f29d42d7ae",
    "e76c17f20fb17a675d22837b3991a2284a84fc1d7eed9e7201b417ed22c797dd",
    "46dc8d4c3427c09143212c2d391ff3b5fc2b791bf323ad5d00306aa776846c93",
    "23c9c2a450ded707871222273c5ccae7aa2f7173bab74214d1c535e809bb0760",
}

# After neutralizing the original sketch edge's measured skew at one row-1
# corner, identify the exact same SOLIDWORKS save generation for the feature
# reader (including files produced before the skew correction).
_NATIVE_ROW_CORNERS = {
    "a8628e39d650ed30a879471de912127a6a6d769eb2f5f3bc6773227ce340221c": "e764b9a4d50a9571c55a0b342e5c3d1b636a707b44a0afb4220419bf6bb52136",
    "d44e4e272db343fb351b6bc5d5a4e0b3ab4223b7082e0e760535f5cf3d144071": "2ee1162e2edcda74d865484c0d061a2bd1cbc51f77b1feb65811b72c40da2e88",
    "eae6421b0755a62a8779afb711e1bc2976c4468e59421dd44ff337d029d1db3b": "d2a101d564c1b8cd962eccced23e0b25f82771c31f77954f51325804ff7c8f49",
    "9d23d0117d6e42cffd74a73bf862ec9610208029f181c3b79e9dc43263814f16": "6635f33fe217847699c1a218b136a38c060e3a07651b713861817f8307617d90",
    "5d8898c5854ec4ec94b32639925daba29d6c2f45544a2a09e492a65b7a997459": "be8e4d65b34e4606e11ad18634f34232eecff7bd568f0f521977587a08608eea",
    "19244677de5c076f76fc197154f0c9baac31c9e4bf16fba17df06ad717edf93b": "aaa6bb6a649a3de84fea33113f8a633c573b8521d80cbd40cb4c8107161eaaec",
    "baf2c56a2df771fb2faabe416814d6e8dbc11012d3c41f1b189e7b10fd618104": "8060a8dc34d33f34a642f6da8f2459c74220898e2718216993638acb26f3afea",
    "ad51414531e808a571f2ed8282c2c2f7ef750dc43d438017cf458dd2c4a6916d": "1ba27c5d0d597016df5ea43a8e9a69be55f48ea8dc89887904a7f2852fbf334e",
    "9fbdeff6395e4fe4aebc44bb5658d6760667ba0ac981b9ed88e9aed9ba3d4ec3": "4d2d69425c884d63f6113a4e4c4129fb074d3b12daedc9da0d241dad7186d8c2",
    "9f76abacc3317cbff51635a6d7a941d312087939c8a9b9439fbffbdd82bcb9a0": "185c040a6e3ccc466d998b4b035aeac6029e7aa55936d9be51da88c501ae8c3d",
    "33be32531097d3b25116c99e4737f2b3335c1fd979090e043acf50111061b1c2": "0b7b0f7a7667f00bb8a9a4db898f6078f11808fd4896c8153f693f1eee207330",
    "8eb393d4db7dcc7e38939253d1c92ad9cd503007e5271e2713a0a79599f5be5b": "8184480e834697c04ee10e0c2785adf9d15890d164559bf08a2b99d80dc76959",
    # Four fresh standalone models after a native mixed-spacing edit and cold reopen.
    "a01435dee197ddf78eec11f4ed1a6e7f013c6b95b4c8fa46e689a787072d3bac": "3ce60764fa984c93afdcca5d51983f64eef04f276a44e67bc3daa2761c9b94a8",
    "c22e60ab2c333a785fd029843f6c1db8f6ef7eff6d9d46dd45bd8fd9c93dc260": "56091075d4bde86d110161b926e8e97dcb075ce2de7cc68cce56265cbc3fe9fc",
    "3942cb0f9189460da1e88e196d417377e4482ef70260c6eac71d335a2d36715e": "dc3434ae92e4dace4324a127b54f5b913a50083a44d3f5e7ebd4a6a37945d615",
    "61094e057960bdfcbd3232d71b5b90cca1fa1005e4a88a52c90c599f2bba1c61": "40a34bf896fa93047218ca0e85c22e355d24b2cc05aae3a9aefaa1bf9ef29703",
    "e9d2815790c9d8404578eafabcb25b651daba636e35a04938edad5efd42d1400": "67d4dc45be9170a7dc27b101f96b62fa0331bfe00fecfbae2d03cf6988063c67",
    "c9f67db93fd8a0234e722b5a921d6ce0556ee38354ea9bf3aabef03708d01d62": "ec4f87a89e084388253e7b83165bad1b9990b0b85918226c3a67b397857b29f7",
    "ee81623aa40a6ba7b155bedaf0694022d2e700f46868f5fc8bf864bec05cb09d": "197fc73474c9ce19eff388766f71261a2f60d5b279566f81974ba31a6bc1b9b9",
    "01b88e16ffef394c6379f04d9c930f6642be443054eeac08a9b5ee2c3e79f0fb": "62a686343702c393ba2f81e133d732956f1022865c4b66eb9cf4165e2733464c",
    "786d0ca9d6efa885a17b4e142a267adf71fbc209ee3a9c5dc4275310764b84df": "0a7fc738123d26d3be072362df8c0d93adb2268f21326f68e8beaad88cded1ba",
    "767edfb54f10f4cbf4e892c5753d9105b809312eee2ff36e97cb4981101e2617": "dee1a8bb7156eca1a0df8b773c19fedb5edf02afb9d98d3e111ac5e5317b9552",
    "825212fb8314fcb2cca8e56f73bd603369dcab4a456372cf689afef4575fdff6": "23bac03c9364f2db9419a8f8ab29e952b0ece4804243f7a59a0d78c3441b8a39",
    "afa4d45bf9d2d2cf6bba17dbd88e994dbad2fe72b7246445aaec9fde00b1dfb5": "ae961ee449a1de0ba53546d4ddd20bea9931e646ae008dce8d398592f657fbd7",
    "a02d3a18a7b61be658ec2d32fd73b31b51635b326e9cd9c5e53a2438440211a9": "4cab6086c52d822273649354d5c74b566f7719351af1c82671b99899b7d712d1",
    "abdae6358de7756038ea3e88e561f64edbf523c1f578f315a0daa61fc4b225a7": "f904b4e58326bf378265869be2b668a4f81500ee1b9f7f299dca72118cb6d777",
    "6a20493e282f85adfa22f36e7722dd8f935802930cb68507ff404296e8ded17d": "21e1c761aab16372b901710b4725f729b81e70b028355aec40c0c76810f7e2b4",
    "864d889897fa2d9405d8371dfe7fd49c25f16dc94f0a55e11ee899d3a8321515": "f12ee8f3746efab66cf83fcecb10f7857dbcb77ed16f62b3684d5c479160f2c8",
    "2329133d5af6f0248813059c9c384a8177bf82e331cf688c5cfbfbda1e39a84e": "4e5b4db9de5008e3d69d201dbb11d239570cbf2d4b91d43e803da82e287e2f23",
    # A further native X edit and cold save on each of eight independent
    # joint X/Y outputs. Exact current and historical face trims and all
    # original active entity references were checked before enrollment.
    "7bf164f50c7e22cd54d3e658932d2226fb2af88e771993bc4e4faf5801338270": "c7c6ed2a33177e8da5faaae81fc49a266da944ec0786c1cf8fda5589b34b4abd",
    "f9ebfe9267bb7275ad3c881216136a82eedd531a874ba07e6f0f45ddb569fe00": "8cc207745fadc7023b3f35f784b574337ed8b06d88c9b522fafa1fa2ad38f060",
    "e77ebe6685198b68801821cf5251507cf5231d612316202550d89c9e8d2bcd63": "a240e7592b62eadb4f443ce264eaf2a0b076766e3a4a5b671dcfba15e0651545",
    "6d0fc01cedac5df7ac7ad509faf6b18027f6924aff18f6133cb2fe8adca8bb5a": "3e5156b9fcbc9e3ded3076f49c084e0e6155769f10467384319f3a7295f37fd1",
    "15a5687892d2665d31fb03107c08995247c7e21d50a7b0dcd2aa8a6ad9adf00d": "68df5be2b18cffc21ac4b0e51de5e8920f12ca2b07e760d36054cd82a6a0376d",
    "85d0a12fe12e3fd22ccf72368550f9073650d3c40ca497813dd7a3736c2190c4": "bdb62f4379ee97de369b823c4081e446c7c8e1407feb03a2f9b9cd1ab49574e0",
    "368225a717b64003d99e8e6c51dd8813d4572ffeede87e962c03172f8652c88e": "93b381207c6896ad6449094af3ba1c49cd57f30b4a43fe32ce551f4972eb3f9f",
    "766f959caa7ad114a1186a0c299f71b566503b977c218c32044d3d5e2fac5aea": "93bb01212eee7283aa0fd7b716dfe69c1f2e1d590393998ec0c8118752385043",
}
_LAYOUTS.update(_NATIVE_ROW_CORNERS.values())


def _owned_cell_positions(state, count, x_pitch, y_pitch, mirrored, *, cells=None):
    paths = _face_paths(state)
    require(set(paths) == {i for i, n in state.items() if n.type == 14}, "A native face has no feature owner")
    groups, faces = defaultdict(set), defaultdict(list)
    for index, originals in paths.items():
        sources = [(p[4:] if p[:2] == [59, 52] else p, p[:2] == [59, 52]) for p in originals]
        if sources[0][0][:2] != [57, 51]:
            require(all(p[1] in (34, 44) for p, _ in sources), "A stock or Pocket face has a different owner")
            continue
        require(all(len(p) == 13 and p[:2] == [57, 51] and p[7] == 44 and
                    (not reflected or mirrored) for p, reflected in sources),
                "A two-direction instance does not belong to the original Pocket pattern")
        cell = tuple(sources[0][0][4:6])
        require(all(tuple(p[4:6]) == cell for p, _ in sources), "A face crosses pattern instances")
        faces[cell].append(frozenset((p[6], p[10], reflected) for p, reflected in sources))
        face = state[index]
        group = groups[cell]
        group.add(state[face["surface"]])
        for loop in _walk(state, face["loop"], "next"):
            for fin in _walk(state, loop["fin"], "forward"):
                group.add(state[state[fin["edge"]]["curve"]])
                group.add(state[state[fin["vertex"]]["point"]])
    if cells is None:
        cells = set(product(range(count), range(2))) - {(0, 0)}
    require(set(groups) == cells, "A native Pocket grid has unexpected or missing instances")
    occupied = set()
    levels = (-.012 if mirrored else -.005, .012)
    for (column, row), nodes in groups.items():
        walls = {2, 3} | ({1} if row else set()) | ({4} if column else set())
        expected = {frozenset(((81, 0, False),)), frozenset(((81, 0, True) if mirrored else (81, 1, False),))}
        expected.update(frozenset(((83, w, False), (83, w, mirrored))) for w in walls)
        found = faces[column, row]
        require(len(found) == len(expected) and set(found) == expected and occupied.isdisjoint(nodes)
                and Counter(n.type for n in nodes) == {29: 8, 30: 12, 50: len(expected)},
                "A pattern instance has an unrecognized native trimmed boundary")
        occupied.update(nodes)
        corners = set()
        for node in nodes:
            x, y, z = node["pvec"]
            coordinates = ((column * x_pitch, column * x_pitch + .01), (row * y_pitch, row * y_pitch + .01), levels)
            sides = []
            for value, pair in zip((x, y, z), coordinates):
                matches = [i for i, limit in enumerate(pair) if isclose(value, limit, abs_tol=2.e-15, rel_tol=0.)]
                require(len(matches) == 1, "A trim, curve or plane lies outside its owned 10 mm cut")
                sides.append(matches[0])
            if node.type == 29:
                corners.add(tuple(sides))
            yield column, row, node, sides
        require(corners == set(product(range(2), repeat=3)), "A native Pocket has incomplete vertex incidence")


def _cell_geometry(state, count, pitch, mirrored, *, x_pitch=None, cells=None):
    if x_pitch is None:
        x_pitch = {2: 0.017375, 3: 0.012125}[count]
    roles = {}
    for _, row, node, sides in _owned_cell_positions(state, count, x_pitch, pitch, mirrored, cells=cells):
        if row:
            base = .01 * sides[1]
            require(node["pvec"][1] == pitch + base, "The native row pitch has an unqualified coordinate encoding")
            roles[node] = base
    all_moved = {n for n in state.values() if n.type in (29, 30, 50) and n["pvec"][1] in (pitch, pitch + .01)}
    require(all_moved == set(roles), "A position at the second-row boundary lacks proven instance ownership")
    return roles


def _inspect(partition, count, pitch, mirrored, *, grid_reader=_cell_geometry):
    require(count in (2, 3), "Only two- and three-column full Pocket grids are qualified")
    graph, _, raw = _decoded(partition)
    # The six-mark three-column native control carries a 33,725-byte journal.
    journal = Journal(raw, _NEW, graph, expected_marks=5 + int(mirrored), max_bytes=65536)
    states = list(journal.replay())
    grid_states = 2 if mirrored else 1
    roles = {}
    for i, state in enumerate(states[:grid_states]):
        current = grid_reader(state, count, pitch, mirrored and i == 0)
        require(all(roles.get(n, side) == side for n, side in current.items()), "A native rollback changes a row's boundary ownership")
        roles.update(current)
    before = states[grid_states]
    counts = Counter(n.type for n in before.values())
    require((counts[12], counts[14], counts[16]) == (1, 10, 24), "Unexpected pre-pattern original Pocket")
    stock_box(states[grid_states + 1], (-.015, .015), states[0])
    require(all({n.type for n in st.values()} == {79, 80, 101} for st in states[grid_states + 2:]) and
            all(roles.keys().isdisjoint(st.values()) for st in states[grid_states:]),
            "A second-row edit would reach an earlier feature or a pre-Pad body")
    return raw, graph, journal, states, roles


def _encode(source, pitch, *, corner=None, corner_x=None):
    raw, graph, journal, states, roles = source
    rollback = bytearray(raw)
    for node, offset in journal.position_offsets.items():
        if node in roles:
            pack_into(">d", rollback, offset + 8, pitch + roles[node])
            if node is corner:
                pack_into(">d", rollback, offset, corner_x)
    previous = []
    try:
        for index, node in states[0].items():
            if node in roles:
                active = graph.nodes[index]
                xyz = graph.value(active, "pvec")
                previous.append((active, xyz))
                graph.set_value(active, "pvec", [corner_x if node is corner else xyz[0], pitch + roles[node], xyz[2]])
        return graph.encode(xt), bytes(rollback)
    finally:
        for node, value in previous:
            graph.set_value(node, "pvec", value)


def _fingerprint(source, *, corner=None, corner_x=None):
    primary, rollback = _encode(source, 0., corner=corner, corner_x=corner_x)
    return sha256(pack(">I", len(primary)) + primary + rollback).hexdigest()


def _row_corner(source, pitch, mirrored):
    _, _, _, states, roles = source
    pattern = states[int(mirrored)]
    seed = {n["pvec"][0] for n in pattern.values() if n.type == 29
            and n["pvec"][1] == .01 and abs(n["pvec"][0]) < 1.e-14}
    corners = [n for n in pattern.values() if n.type == 29 and n in roles and
               roles[n] == .01 and n["pvec"][1] == pitch + .01 and
               abs(n["pvec"][0]) < 1.e-14 and n["pvec"][2] < 0.]
    require(len(seed) == len(corners) == 1, "The second row lacks its original sketch-edge intersection")
    return corners[0], seed.pop() / .01


def _recognized(source, pitch, count, mirrored):
    exact = _fingerprint(source)
    if exact in _LAYOUTS:
        return exact
    corner, slope = _row_corner(source, pitch, mirrored)
    if corner["pvec"][0] == slope * (pitch + .01):
        native_y = .01525 if count == 2 else .0145
        key = _fingerprint(source, corner=corner, corner_x=slope * (native_y + .01))
        generation = _NATIVE_ROW_CORNERS.get(key, key)
        if generation in _LAYOUTS:
            return generation
    return None


def observed_partition_signature(partition, pitch_mm, *, count, mirrored=False):
    """Return the qualified geometry history identifier for pairing with native feature records."""
    try:
        pitch = pitch_m(2, pitch_mm)
        if pitch_mm >= 10.0005:
            return _recognized(_inspect(partition, count, pitch, mirrored), pitch, count, mirrored)
    except (ValueError, KeyError, IndexError):
        pass
    return None


def qualifies_partition(partition, pitch_mm, *, count, mirrored=False):
    """Bind an observed D4 value to a measured full-grid geometry and all prior states."""
    return observed_partition_signature(partition, pitch_mm, count=count, mirrored=mirrored) is not None


def rewrite_partition(partition, before_mm, after_mm, *, count, mirrored=False):
    before, after = pitch_m(2, before_mm), pitch_m(2, after_mm)
    # All four native controls retained every trimmed shell and valid OCCT solid at
    # this separation. A 0.0002 mm gap sewed incorrectly under stock FreeCAD 1.1.4.
    require(min(before_mm, after_mm) >= 10.0005, "Leave 0.0005 mm between the two rows")
    source = _inspect(partition, count, before, mirrored)
    signature = _recognized(source, before, count, mirrored)
    require(signature is not None, "Unknown full two-direction pattern geometry or history")
    if before == after:
        return partition
    corner, slope = _row_corner(source, before, mirrored)
    current, rollback = _encode(source, after, corner=corner, corner_x=slope * (after + .01))
    result = frame(current) + frame(rollback)
    require(_recognized(_inspect(result, count, after, mirrored), after, count, mirrored) == signature,
            "The Y-pitch edit altered an unrelated coordinate or history field")
    return result
