# SPDX-License-Identifier: LGPL-2.1-or-later
"""Move a circular Pocket pattern copy and its optional mirror on the measured native obround Pad."""
from hashlib import sha256
from math import dist, isfinite

from .native_body_position import require
from .native_corner_pattern_pitch_geometry import _decoded
from .native_full_revolve_topology import attributes, reference, walk
from .native_obround_bore_geometry import _trimmed_rims
from .native_obround_pocket_geometry import _CurvedPocketJournal, _field_bytes
from .native_obround_pattern_owners import (GENERATIONS, PREFIX_NAMES, canonical_owners, reframe,
                                           relabel_solid_features, solid_feature_names)
from .native_patterned_cut_radius_rollback import frame
from .sw2fc import xt


# Whole primary/rollback layouts after assigning only the owned X positions to 17.5 mm.
_LAYOUTS = {
    # Native returns after a full standalone and SOLIDWORKS exchange.
    ("e9785bdee73657f8351a1edc08425dc42bae686e22c5e9216914d980a510cc9d",
     "92a0272e2790c58c16ded2ae992f0b5f25dee38fa9620c0f5b11c6467beee387"),
    ("535f81ab6c22e22776d934fce6f88bac48ab97b9aee53facfd54cfd0c6817f32",
     "384b6f15f862e09d736c4028cdd93c515a4003424ed2b9efcff7358b02855df5"),
    ("7b388fe21fab49a9a3fa05186201f1623a78f0a498ce815154388c6dd5d109c5",
     "2ff57ff693debc478007d6bfb8d0ae2b1aedde551e6a9a478f9ffe7e48714b43"),
    ("32fbafd8ed6a093661cc1325eb8a167762fc6372b8e3c560ea5b38e24916f71c",
     "0662180e8f1cfd7b99e398d68bab3c755da486ecf3c560bf5303e6aa87ecba83"),
    ("d66bf67e692a17ef2ee6c61cac8a839f2ef9a4c683fecdfbbeaef52ca9d3651d",
     "74e49c6b4c72a53f7756e31afb183f635323f1390dbf1f661db753573c035e59"),
    ("07c4804b0927ea3d36792965d673af0a4a7126327cda3f2505c94d73bbd1274f",
     "3790894af0b2fe7b4a2784599f6231d7c1042741f3687e4037701de0394eb2d0"),
    ("6404b05236c17027fb09c75f91dfaa865099758dda2379984eaafc8195607998",
     "abe30681c58e64955237676729513b7a28997cb5bb94ac3ddf5033594f81ce2c"),
    ("5442ee2c560142f0579da4661ef355c5f409c7b73506dab08bd672f2618e2dac",
     "8cce7e0b69a4ce89b7ced525fe1fe3c3a204f629a567543ac6a8fedaec3b63ed"),
    ("010f3e7e13a609484fd7ea3b3d1fc9d918aa1397d0dde0af874be5970128a69d",
     "3086f45dfc1b0c044f497e1e6279942f25894f3ec577d5210a3d13f871db06f7"),
    ("a6ff13da63b61921cf972a1ad0b7d8c32fcf7ecd3fe39c66d4620522d9661793",
     "8d239bc04106fd01bd797e24a64b927e49d0a4069248474be6e9812c6f4890cb"),
    ("eb83831ef1e20521cb5663c9be859ac1d49780a7d0fd13bd1a6a75a3c4ae3105",
     "5454c083fde46eab30be94d3bfebda5c442cee761bebcf80cacf707d998d34c5"),
    ("c724bfdfe6d27a37e32b5a078a35ee5de57e7bc64f80ae3b43dd976b295e2a4e",
     "56e253c25f6cce75a14ee6f362f00c25e85cf8673f50e9e2ed284c30e40c20e1"),
    ("0bfed66bf0eb1de1064f6e0ab0c5eadc0f787188599e603023e77c7ed8d049f4",
     "21a1a6dbed2d2140f1f94ed9abd3c2e163e3fb44bb5353169746a7c180022743"),
    ("0d18f76d993bf9dd539866b45478418c9b7ace9e694304be0561ce6598b386dd",
     "f7838eb9d1c74f05b2bd4ef42d32736b9d7f34a62562b69f94dba7fae7e1570a"),
    ("e23c474b20c5f9c02a05491560cfeee5a8af1acd19ea773bb4ca91cd58ddf4ab",
     "8135c32033ba9c5cb618fed90150edaabd4c3fe0572dc771f64f3d33ca49ca71"),
    ("d23d9a67c898dc7a0385e381b9c66368f6026e7b47aed71124d7c35d2c67e5a9",
     "75e8410efb5e1914c62f16fa44655c63b67a9be14bd9de2d00f219c6b64f1a69"),
}
_SEED_X = .003
_SEED_Y = .002125
_RADIUS = .00125


def _copy_faces(graph, has_mirror):
    """Resolve the two patterned cut faces and any reflected counterparts."""
    groups = {False: {}, True: {}} if has_mirror else {False: {}}
    bore = None
    for index, face in graph.nodes.items():
        if face.kind != 14:
            continue
        names = attributes(graph, index).get("FACE_ID_2001", [])
        require(len(names) == 2, "A native face is missing its feature identity")
        producer = names[0]
        if producer[:2] == [74, 35] and producer[3:] == [0, 5]:
            bore = graph.nodes[reference(graph, index, "surface")]
        mirrored = producer[:2] == [59, 52]
        path = producer[4:] if mirrored else producer
        if path[:2] != [57, 51]:
            continue
        require(len(path) == 13 and path[3:6] == [0, 1, 0] and path[7] == 44, "The patterned face changed its original Pocket")
        role = (path[6], tuple(path[9:]))
        require(mirrored in groups and role in ((81, (0, 1, 0, 0)), (83, (0, 6, -1, 0)))
                and role[0] not in groups[mirrored],
                "Unexpected or duplicate floor or wall on the patterned Pocket")
        groups[mirrored][role[0]] = index
    require(bore is not None and bore.kind == 51 and all(set(faces) == {81, 83} for faces in groups.values()),
            "The two patterned holes or the original through-hole cannot be identified")
    return groups, bore


def _surface_group(graph, faces):
    """Return one cut's wall, floor and both bounding circles with verified native links."""
    geometry = set()
    for role, face in faces.items():
        surface = reference(graph, face, "surface")
        require(graph.nodes[surface].kind == (50 if role == 81 else 51) and reference(graph, surface, "owner") == face,
                "The native patterned Pocket no longer owns its floor or wall support")
        geometry.add(surface)
        for loop in walk(graph, reference(graph, face, "loop"), "next"):
            for fin in walk(graph, reference(graph, loop, "fin"), "forward"):
                edge = reference(graph, fin, "edge")
                curve = reference(graph, edge, "curve")
                require(graph.nodes[curve].kind == 31 and reference(graph, curve, "owner") == edge,
                        "The patterned Pocket edge no longer owns its circular support")
                geometry.add(curve)
    require(sorted(graph.nodes[i].kind for i in geometry) == [31, 31, 50, 51],
            "The patterned Pocket must have two circular rims, a wall and a floor")
    return geometry


def _check_pitch(mm, graph, bore, has_mirror):
    require(isfinite(mm), "The pattern pitch must be finite")
    pitch = mm / 1000
    x = _SEED_X + pitch
    center = graph.value(bore, "pvec")[:2]
    bore_radius = graph.value(bore, "radius")
    rows = (_SEED_Y, -_SEED_Y) if has_mirror else (_SEED_Y,)
    require(pitch > 2 * _RADIUS + 1e-10 and x <= .020 and
            all(dist((x, y), center) > _RADIUS + bore_radius + 1e-10 for y in rows),
            "Keep the two pattern copies on the straight section, separate from the seed and through-hole")
    return x


def _inspect(partition, before_mm, after_mm):
    graph, source_tail, raw = _decoded(partition)
    face_count = sum(node.kind == 14 for node in graph.nodes.values())
    require(face_count in (11, 15), "Unexpected number of faces on the patterned obround Pad")
    has_mirror = face_count == 15
    expected_faces = [15, 11, 9, 7, 0, 0] if has_mirror else [11, 9, 7, 0, 0]
    journal = _CurvedPocketJournal(raw, graph, count=len(expected_faces))
    states = list(journal.replay())
    require([sum(n.type == 14 for n in s.values()) for s in states] == expected_faces,
            "Unexpected modeling history on the obround pattern and mirror")
    groups, bore = _copy_faces(graph, has_mirror)
    old_x = _check_pitch(before_mm, graph, bore, has_mirror)
    new_x = _check_pitch(after_mm, graph, bore, has_mirror)
    points = {}
    trims = []
    for mirrored, faces in groups.items():
        y = -_SEED_Y if mirrored else _SEED_Y
        supports = _surface_group(graph, faces)
        rings = [graph.nodes[i] for i in supports if graph.nodes[i].kind == 31]
        for trim, _, axis in _trimmed_rims(graph, rings, 2 * _RADIUS):
            trim_id = trim.identity.target
            require(all(trim_id not in mark for mark in states[1:]),
                    "The patterned rim has an unmeasured earlier finite-edge cache")
            basis = graph.nodes[reference(graph, trim_id, "basis_curve")]
            offset = axis[0] * graph.value(basis, "radius")
            trims.append((trim, offset))
        for index in supports:
            node = graph.nodes[index]
            field = "centre" if node.kind == 31 else "pvec"
            point = graph.value(node, field)
            require(dist(point[:2], (old_x, y)) < 1e-12 and
                    (node.kind == 50 or abs(graph.value(node, "radius") - _RADIUS) < 1e-12),
                    "The original pattern pitch or circular Pocket radius differs from the saved geometry")
            points[index] = (field, point, mirrored)
    expected_fields = (8, 4, 0, 0, 0, 0) if has_mirror else (4, 0, 0, 0, 0)
    for i, expected in enumerate(expected_fields):
        owned = {index for index in points if index in states[i]}
        require(len(owned) == expected, "The circular copy exists outside its native operation")
        for index in owned:
            field, point, mirrored = points[index]
            require((i == 0 or not mirrored) and states[i][index][field] == point,
                    "The earlier pattern has a different identity or circle position")
    spans = []
    historical = []
    for (node, field), (start, end) in journal.geometry_spans.items():
        if node.index not in points or field != points[node.index][0]:
            continue
        require(not points[node.index][2] and node[field] == points[node.index][1] and
                raw[start:end] == _field_bytes(node[field]), "An explicit historical cut support has changed")
        spans.append((start, end, node[field]))
        historical.append((node.type, node["node_id"]))
    floor = {(50, 263), (31, 265)}
    measured = (floor, floor | {(51, 261), (31, 264)}) if has_mirror else (set(),)
    require(len(historical) == len(set(historical)) and set(historical) in measured,
            "Unmeasured explicit circular supports in the pre-Mirror pattern")
    return graph, raw, points, spans, trims, new_x, source_tail


def _frames(graph, raw, points, spans, trims, x):
    for index, (field, point, _) in points.items():
        graph.set_value(graph.nodes[index], field, [x, *point[1:]])
    for trim, offset in trims:
        for field in ("point_1", "point_2"):
            point = graph.value(trim, field)
            graph.set_value(trim, field, [x + offset, *point[1:]])
    delta = bytearray(raw)
    for start, end, point in spans:
        delta[start:end] = _field_bytes([x, *point[1:]])
    return graph.encode(xt), bytes(delta)


def _normalize_source(partition, pitch, count, line):
    base, original = reframe(partition, count, canonical_owners(line, count))
    graph, raw, points, spans, trims, _, _ = _inspect(base, pitch, 14.5)
    return _frames(graph, raw, points, spans, trims, .0175), original


def _known_reframed(partition, pitch, count, *, config=None):
    """Test the complete source with only qualified feature generations and body labels restored."""
    from .native_obround_pattern_revision import VERIFIED_RETURNS, signature

    names = solid_feature_names(partition, count=count)
    previous = {owner: names[owner] for owner in PREFIX_NAMES}
    if previous != PREFIX_NAMES:
        partition = relabel_solid_features(partition, count=count, before=previous, after=PREFIX_NAMES)
    candidates = []
    for line in GENERATIONS:
        sections, _ = _normalize_source(partition, pitch, count, line)
        if tuple(sha256(section).hexdigest() for section in sections) in _LAYOUTS:
            return True
        candidates.append(sections)
    for sections in candidates:
        try:
            if signature(*sections, count, config=config) in VERIFIED_RETURNS:
                return True
        except (ValueError, KeyError, IndexError):
            continue
    return False


def rewrite_partition(partition, before_mm, after_mm):
    """Change X spacing while preserving source-owned surfaces and the preceding modeling states."""
    return _rewrite_measured_pitch(partition, before_mm, after_mm, ())


def _rewrite_measured_pitch(partition, before_mm, after_mm, additional_layouts, *, config=None):
    graph, raw, points, spans, trims, new_x, source_tail = _inspect(partition, before_mm, after_mm)
    normal = _frames(graph, raw, points, spans, trims, .0175)
    pair = tuple(sha256(f).hexdigest() for f in normal)
    if pair not in _LAYOUTS and pair not in additional_layouts:
        require(_known_reframed(partition, before_mm, 6 if spans else 5, config=config),
                "Unmeasured obround pattern and mirror geometry or rollback")
    if before_mm == after_mm:
        return partition
    primary, delta = _frames(graph, raw, points, spans, trims, new_x)
    return frame(primary) + (frame(delta) if spans else source_tail)
