# SPDX-License-Identifier: LGPL-2.1-or-later
"""Change the blind seed depth through the measured native circular Pattern and optional Mirror."""
from math import dist, isfinite

from .native_body_position import require
from .native_corner_pattern_pitch_geometry import _decoded
from .native_full_revolve_topology import attributes, reference
from .native_obround_bore_geometry import _trimmed_rims
from .native_obround_pad_geometry import _sweep_magnitude
from .native_obround_pattern_geometry import _rewrite_measured_pitch, _surface_group
from .native_obround_pocket_geometry import _CurvedPocketJournal, _field_bytes
from .native_patterned_cut_radius_rollback import frame
from .sw2fc import xt


_BASIC_DEPTH = 2.25
_RADIUS = .00125
_Y = .002125
_DEPTH_LAYOUTS = {
    ("d617118783212c16ce4d0664e5b0356bf1f941080e8445e689c69ee0dcdde2a6",
     "8f082cb8222c4cbbf78abf6c3a4e5d95ed072ea97110e18f6efa4151d3e814f9"),
    ("1f0af1c9fd738e874f890f8ccacb7d05165414c548a9b46ee396a6f8d1ee80ee",
     "2990b6c63d013844477875ab8f56cbec2022c6d2c783e7d13bd039abbe6dcb7c"),
    ("2ea5e45fac0a128baec4948937eaa10bb4c65d93003fb56c81eb6879aaf7d4bc",
     "3bafdcebb0d2ea2baf16efaea5617510485cbe367b6f9e7b7025e00296c6022e"),
    ("91190f528c1bdccd102d4560d97fc303bd3bf12863db1f1573aee9629ca69f36",
     "c91a6b09cd41d570bc0b61af7406ae90de15b98b35d48e581ca84faa50bb83cc"),
    ("024b16a33717fedb5f0519ada7611137516b5fda38dbf824574d4fbfe93e4185",
     "109472ab0077e1bf308c2eda125e2d9495dea4feab424156e12a96ac813ee2d3"),
    ("203948b32f9726ce9d63f9e696fd99d4e1a5ff6b96e01be06efd0db1f164a25f",
     "c1370e68d892de1411808798f6f02aaa97e968669ba1a189f728603b25c22580"),
    ("82acfdbaa96dd9d993da28b8db8886e6cee6efe56833a39ef2a3bf400af441a2",
     "a9d086c3ed00d4e6cf6af1da33f11836b1e7a508a3c26c9c54d353aff7238357"),
    ("3de45dd9215dff8bb96c59d33f38ea9610cca29c04dd3a3ff4d4cd44587ce554",
     "502888878d28a006e2ae7cdc450614ff6ad6016ab4335aa579590370fab56ff6"),
}


def _pockets(graph):
    """Peel the Mirror and Pattern owner records down to the original ID44 wall/floor."""
    groups = {}
    height = None
    for index, face in graph.nodes.items():
        if face.kind != 14:
            continue
        ids = attributes(graph, index).get("FACE_ID_2001", ())
        require(len(ids) == 2, "Expected persisted face owners on the obround Pocket stack")
        path = ids[0]
        if path[:2] == [40, 35] and path[3:] == [0, 1, 0]:
            surface = graph.nodes[reference(graph, index, "surface")]
            require(height is None and surface.kind == 50, "Unmeasured top of the source obround Pad")
            height = graph.value(surface, "pvec")[2]
        mirrored = path[:2] == [59, 52]
        if mirrored:
            require(path[3] == 0, "Unexpected native mirror owner")
            path = path[4:]
        copied = path[:2] == [57, 51]
        if copied:
            require(path[3:6] == [0, 1, 0], "Unexpected direction or instance in the native linear pattern")
            path = path[6:]
        if path[1] == 35:
            continue
        role = path[0]
        require(len(path) == 7 and path[1] == 44 and path[3:] in ([0, 1, 0, 0], [0, 6, -1, 0])
                and (role, path[4]) in ((81, 1), (83, 6)), "Unrecognized circular Pocket face owner")
        group = groups.setdefault((copied, mirrored), {})
        require(role not in group, "Two native Pocket faces have the same role")
        group[role] = index
    expected = {(False, False), (True, False)}
    require(height is not None and set(groups) in (expected, expected | {(False, True), (True, True)})
            and all(set(group) == {81, 83} for group in groups.values()), "Unexpected patterned Pocket ancestry")
    return groups, height


def _floor_fields(graph, states, groups, height, floor, pitch):
    fields = {}
    histories = {}
    for (copied, mirrored), group in groups.items():
        xy = (.003 + (pitch/1000 if copied else 0), -_Y if mirrored else _Y)
        supports = _surface_group(graph, group)
        rings = []
        base_ring = None
        for index in supports:
            node = graph.nodes[index]
            field = "centre" if node.kind == 31 else "pvec"
            pos = graph.value(node, field)
            require(dist(pos[:2], xy) < 1e-12, "The native pattern disagrees with its Pocket locations")
            if node.kind == 31:
                rings.append(node)
                if abs(pos[2] - height) < 1e-12:
                    continue
                require(base_ring is None, "A circular cut has two lower edges")
                base_ring = index
            require(abs(pos[2] - floor) < 1e-12, "The native circular copy disagrees with the seed's blind depth")
            key = (index, field)
            fields[key] = (pos, "floor")
            histories[key] = (copied, mirrored)
            if node.kind == 51:
                axis = graph.value(node, "axis")
                require(dist(axis, (0, 0, 1)) < 1e-12, "A patterned wall is not parallel to the Pad")
                fields[index, "axis"] = (axis, "axis")
                histories[index, "axis"] = (copied, mirrored)
        require(len(rings) == 2 and base_ring is not None, "One of the patterned Pocket rims is missing")
        for trim, _, _ in _trimmed_rims(graph, rings, 2*_RADIUS):
            index = trim.identity.target
            require(all(index not in s for s in states[1:]), "Unsupported historical finite rim in the Pocket stack")
            if reference(graph, index, "basis_curve") == base_ring:
                for field in ("point_1", "point_2"):
                    fields[index, field] = (graph.value(trim, field), "floor")
    # Each original/copy is present exactly at and after its own generating feature.
    for i, state in enumerate(states):
        operation = (52, 51, 44, 35, 0, 0)[6-len(states)+i]
        for (index, field), (copied, mirrored) in histories.items():
            owner = 52 if mirrored else 51 if copied else 44
            require((index in state) == (operation >= owner), "A changed cut extends into an unrelated rollback state")
            if index in state:
                require(state[index][field] == fields[index,field][0], "Earlier native cut geometry is inconsistent")
    return fields


def _change(data, pitch, old_mm, new_mm):
    graph, original_tail, raw = _decoded(data)
    groups, height = _pockets(graph)
    require(all(isfinite(mm) and 0 < mm / 1000 < height for mm in (old_mm, new_mm)),
            "Keep the circular Pocket blind within the obround Pad")
    marks = 6 if len(groups) == 4 else 5
    journal = _CurvedPocketJournal(raw, graph, count=marks)
    states = list(journal.replay())
    counts = [(sum(n.type == 14 for n in s.values()), sum(n.type == 16 for n in s.values())) for s in states]
    require(counts == [(15,22),(11,18),(9,16),(7,14),(0,0),(0,0)][6-marks:],
            "The native circular pattern has an unmeasured feature sequence")
    fields = _floor_fields(graph, states, groups, height, height-old_mm/1000, pitch)
    values = {"floor":height-new_mm/1000, "axis":_sweep_magnitude(new_mm/1000)}
    def translated(point, role):
        return [*point[:2], values[role]]
    for (index, name), (point, role) in fields.items():
        graph.set_value(graph.nodes[index], name, translated(point, role))
    delta = bytearray(raw)
    for (node, field), (start, end) in journal.geometry_spans.items():
        recorded = fields.get((node.index, field))
        if recorded is not None:
            point, role = recorded
            require(node[field] == point and raw[start:end] == _field_bytes(point),
                    "Unexpected explicit Pocket geometry inside a native transaction")
            delta[start:end] = _field_bytes(translated(point, role))
    return frame(graph.encode(xt)) + (original_tail if delta == raw else frame(bytes(delta)))


def rewrite_depth(partition, *, pitch_mm, before_mm, after_mm):
    """Move the floors of the seed, linear copy and its optional reflected holes in every native state."""
    return rewrite_depth_pitch(partition, before_pitch_mm=pitch_mm, after_pitch_mm=pitch_mm,
                               before_depth_mm=before_mm, after_depth_mm=after_mm)


def rewrite_depth_pitch(partition, *, before_pitch_mm, after_pitch_mm, before_depth_mm, after_depth_mm):
    """Change the seed depth and X spacing independently, using the same source-owned copies and references."""
    return _from_measured(partition, before_pitch_mm, after_pitch_mm, before_depth_mm, after_depth_mm,
                          _DEPTH_LAYOUTS)


def _from_measured(partition, before_pitch_mm, after_pitch_mm, before_depth_mm, after_depth_mm, layouts):
    canonical = partition
    if before_depth_mm != _BASIC_DEPTH:
        canonical = _change(partition, before_pitch_mm, before_depth_mm, _BASIC_DEPTH)
    pitched = _rewrite_measured_pitch(canonical, before_pitch_mm, after_pitch_mm, layouts)
    if before_pitch_mm == after_pitch_mm and before_depth_mm == after_depth_mm:
        return partition
    if after_depth_mm == _BASIC_DEPTH:
        return pitched
    return _change(pitched, after_pitch_mm, _BASIC_DEPTH, after_depth_mm)
