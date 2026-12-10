# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit the measured origin-anchored sketch dimensions beneath a native 2024 Mirror."""
from collections import Counter
from math import sin, sqrt, tau
from struct import pack_into, unpack_from

from .native_body_position import CONFIG, HISTORY, KEYWORDS, PARTITION, require
from .native_corner_mirror_depth import _apply, _depth_records, _inspect, _levels, _signature
from .native_corner_pocket_resize_annotations import rewrite_annotations
from .native_corner_pocket_resize_extents import replace_bounds
from .native_corner_pocket_resize_geometry import lengths_mm
from .native_corner_pocket_resize_history import rewrite_history
from .native_counterbore_pmi import PMI
from .native_cylinder_2022_parasolid import split_partition
from .native_formed_recipient_metadata import LIGHTWEIGHT
from .native_mirror_body_names import rename_partition
from .native_patterned_cut_radius_rollback import frame
from .part_save_version import format_from_streams
from .sldtree.archive import read_names
from .sw2fc import xt


# Four original SOLIDWORKS controls and five independently edited native
# returns whose complete stock lineage is understood. Only dimension coordinates
# and the three owner-checked display names were normalized for these digests.
_POCKET_WIDTH = {
    "281f789c9f4e38afe34fc04c37997bca214037df52915868757c1d47201b947a",
    "9e7dd0180040a6b582aba6d1adab9b824bf30aaae30a2c695adc2a377b850752",
    "1f20d293c311a04d70e361bc9cc8e072bc55ec6fc29d32e3064d6d658860407a",
    "47e252afe0961ff325eb8d561dfa44f9c761a009b00750b5a1420cdb0afea963",
    "53f987dd29b3d66e0ea291eeb28c0f48c9f2b2182b76ac67fbc3617569bc3236",
    "6cd4a1a8cec3730ee18b570526927c88aa9298cd2600f3b3a7bdc0e5ce559979",
    "0d5468aebe3d8c98fae30061be4613438f1e5c262d411f59794ef09c4aa1ff83",
    "450e38655075d91691657d7a9caaf159e2e741874a675037b5269bdcf49d54c2",
    "024b5fb556d4c56b3d7450bda9714069576a5c9db48ed33759432ecffb246b30",
}
# The same independently edited native Mirror and its three distinct native
# returns. A return with fresh native history has only qualified its own axis.
_OTHER_AXES = {
    "281f789c9f4e38afe34fc04c37997bca214037df52915868757c1d47201b947a": (0, 1, 3),
    "30283c9948df52ff9519f893fe3a9acccd9f02b2170b290f4d3553e147b0b4ac": (0,),
    "373c5a9a55f7b50637e248f58a958a6be52e38f68ecffecc69f8d1f8763557c6": (1,),
    "641aa1734abbd83e433e97faa9c1ecfbd3a167733a08ecbbbc2f2f4a446ccb42": (3,),
}
# Two measured native resaves stored the complete BODY_MATCH allocator word.
# All six face identities must still satisfy the source-bound wrapped equations.
_EXTENDED_BODY_MATCH = (78652, 99048)


def _edit(primary, delta, sizes, target, levels):
    graph, journal, states, roles = _inspect(primary, delta, levels, extra_body_matches=_EXTENDED_BODY_MATCH)
    original = lengths_mm(sizes)
    replacement = lengths_mm(target)
    changed = {}
    for mark, state in enumerate(states[:3]):
        count = Counter()
        rings = {}
        for node in state.values():
            if node.type not in (29, 30, 50):
                continue
            role = roles[node]
            sketch = int(not role.startswith("stock"))
            width, height = original[sketch]
            new_width, new_height = replacement[sketch]
            x, y, _ = node["pvec"]
            corner = (x, y)
            # The four solved lines sometimes store their closing turn as sin(2π).
            require(corner in ((0.0, 0.0), (width, 0.0), (width, height), (0.0, height),
                               (height * sin(tau), height)), "Unexpected native rectangular sketch corner")
            rings.setdefault(role, set()).add(corner)
            if x == width:
                count[sketch, 0, node.type] += 1
                new_x = new_width
            else:
                new_x = new_height * sin(tau) if x and y == height else x
            if y == height:
                count[sketch, 1, node.type] += 1
            new_xy = new_x, new_height if y == height else y
            if new_xy != corner:
                require(changed.setdefault(node, new_xy) == new_xy, "Conflicting shared native sketch coordinates")
        require(all(len(corners) == 4 for corners in rings.values()), "Incomplete native Mirror outline")
        expected = {(sketch, axis, kind): number for sketch in range(2 if mark < 2 else 1)
                    for axis in (0, 1) for kind, number in ((29, 4), (30, 4), (50, 1))}
        require(count == expected, "Unrecognized native sketch coordinate owners")
    for node in states[0].values():
        if node in changed:
            native = graph.nodes[node.index]
            graph.set_value(native, "pvec", [*changed[node], node["pvec"][2]])
    updated = bytearray(delta)
    for node, start in journal.position_offsets.items():
        if node in changed:
            pack_into(">dd", updated, start, *changed[node])
    return graph.encode(xt), bytes(updated)


def _witness(partition, sizes, levels, names):
    normalized = rename_partition(partition, expected=names, names=("Mirror", "Pocket", "Stock"))
    p, t = split_partition(normalized)
    d, remainder = split_partition(t)
    require(not remainder, "Unexpected native Mirror partition suffix")
    # Normalize only the owned sketch and depth components. Every unrelated
    # primary field, rollback field and pointer still contributes to the digest.
    p, d = _edit(p, d, sizes, (40., 40., 9., 10.), levels)
    bound = _inspect(p, d, levels, extra_body_matches=_EXTENDED_BODY_MATCH)
    return _signature(d, *bound, levels)


def rewrite_partition(partition, *, before_mm, after_mm, cut_depths_mm, names, after_cut_depths_mm=None):
    """Preserve the native solid identities through all five rollback states."""
    before, after = tuple(before_mm), tuple(after_mm)
    lengths_mm(before)
    lengths_mm(after)
    require(len(cut_depths_mm) == 2, "Missing Pocket depths for native Mirror")
    levels = _levels(*(v / 1000 for v in cut_depths_mm))
    next_depths = cut_depths_mm if after_cut_depths_mm is None else after_cut_depths_mm
    require(len(next_depths) == 2 and next_depths[1] > next_depths[0],
            "The edited Mirror must retain the dominant second Pocket direction")
    new_levels = _levels(*(v / 1000 for v in next_depths))
    require(cut_depths_mm[1] > cut_depths_mm[0], "Unmeasured Mirror depth direction for a sketch-width edit")
    witness = _witness(partition, before, levels, names)
    require(witness in _POCKET_WIDTH or witness in _OTHER_AXES, "Unmeasured native Mirror sketch lineage")
    allowed = _OTHER_AXES.get(witness, ()) + ((2,) if witness in _POCKET_WIDTH else ())
    require(all(a == b or i in allowed for i, (a, b) in enumerate(zip(before, after))),
            "Unqualified driving sketch dimension for this native Mirror lineage")
    if before == after and levels == new_levels:
        return partition
    primary, tail = split_partition(partition)
    delta, _ = split_partition(tail)
    if before != after:
        primary, delta = _edit(primary, delta, before, after, levels)
    if levels != new_levels:
        geometry = _inspect(primary, delta, levels, extra_body_matches=_EXTENDED_BODY_MATCH)
        primary, delta = _apply(delta, *geometry, levels, new_levels)
    changed = frame(primary) + frame(delta)
    require(_witness(changed, after, new_levels, names) == witness,
            "The edit changed a field outside the bound native sketch and Pocket coordinates")
    return changed


def _bounds(streams, history, before, after):
    updates = replace_bounds(streams, history, before, after)
    if LIGHTWEIGHT not in updates:
        return updates
    # Native Mirror plane display boxes derive their centers and radii from
    # the already-rounded high/low endpoints, independently of the solid box.
    def measured(row):
        pairs = tuple(zip(row[3:6], row[6:9]))
        return tuple((hi + lo) / 2 for hi, lo in pairs), sqrt(sum((hi - lo)**2 for hi, lo in pairs)) / 2

    changed = bytearray(updates[LIGHTWEIGHT])
    for start in (341, 735, 1133):
        old = unpack_from("<10d", streams[LIGHTWEIGHT], start)
        require(measured(old) == (old[:3], old[9]), "Unrecognized native Mirror display-plane bounds")
        center, radius = measured(unpack_from("<10d", changed, start))
        pack_into("<3d", changed, start, *center)
        pack_into("<d", changed, start + 72, radius)
    updates[LIGHTWEIGHT] = bytes(changed)
    return updates


def rewrite_streams(streams, *, before_mm, after_mm, cut_depths_mm, pocket=None, after_cut_depths_mm=None):
    """Return updated streams for the two measured native sketches in a single configuration."""
    require(tuple(k for k in streams if k.endswith("-ResolvedFeatures")) == (HISTORY,) and
            format_from_streams(streams) == 17000, "Unexpected native Mirror generation or configuration")
    body_ids = (45, 44, 34)
    rows = [record for record in read_names(streams[HISTORY]) if record.object_id in body_ids]
    by_id = {row.object_id: row.value for row in rows}
    require(len(rows) == len(by_id) == len(body_ids), "Missing or ambiguous Mirror ancestry")
    names = tuple(by_id[key] for key in body_ids)
    inputs = streams
    if after_cut_depths_mm is not None and tuple(after_cut_depths_mm) != tuple(cut_depths_mm):
        require(pocket is not None and pocket["name"] == names[1] and len(after_cut_depths_mm) == 2,
                "Missing native Pocket owner for the combined edit")
        records, old, after_cut_depths_mm = _depth_records(
            streams, pocket=pocket, new_mm=after_cut_depths_mm[0], second_mm=after_cut_depths_mm[1])
        require(tuple(cut_depths_mm) == old, "Unexpected original Pocket depths")
        inputs = {**streams, **records}
    changed = rewrite_partition(streams[PARTITION], before_mm=before_mm, after_mm=after_mm,
                                cut_depths_mm=cut_depths_mm, names=names, after_cut_depths_mm=after_cut_depths_mm)
    if changed is streams[PARTITION]:
        return {}
    history = rewrite_history(inputs[HISTORY], before_mm, after_mm)
    keywords, pmi = rewrite_annotations(inputs[HISTORY], inputs[CONFIG], inputs[KEYWORDS], inputs[PMI],
                                         before_mm, after_mm)
    bounds = _bounds(inputs, history, before_mm, after_mm)
    return {**bounds, KEYWORDS: keywords, PMI: pmi, PARTITION: changed}
