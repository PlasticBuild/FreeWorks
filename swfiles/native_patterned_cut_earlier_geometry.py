# SPDX-License-Identifier: LGPL-2.1-or-later
"""Update the finalized neutral body and rollback in measured earlier patterned parts."""

from struct import pack, pack_into, unpack_from

from . import native_patterned_cut_radius_geometry as active
from . import native_patterned_cut_radius_rollback as rollback
from . import native_patterned_cut_topology as topology

FRAME_LAYOUTS = {
    (8238, 10483): (216, 2), (8238, 10443): (216, 2), (9014, 10777): (232, 2),
    (8238, 10673): (216, 2), (9014, 10737): (232, 2), (9406, 11105): (248, 3),
    (10386, 11698): (274, 4), (10386, 12052): (274, 4), (11550, 12148): (298, 4),
}

# Each tuple binds a radius to its bore ordinal and the serialized owner hop.
CIRCLES = (
    (2038, 0, "00330089"),
    (2142, 2, "00330088"),
    (2246, 1, "0032ff00"),
    (7688, 1, "00510000"),
    (9662, 2, "00510000"),
)
CYLINDERS = (
    (2717, 0, False, "001f0068"),
    (2821, 0, True, "001f0051"),
    (2925, 2, False, "001f0057"),
    (3029, 2, True, "001f004f"),
    (3133, 1, True, "00510000"),
    (4344, 1, False, "00510000"),
    (7608, 1, True, "00330088"),
    (9582, 2, True, "00330089"),
)
# An edited stock return loses a property cell late in rollback; the separate
# unchanged resave introduces more attributed topology near earlier owners.
ROLLBACK_LAYOUTS = {
    10483: (CIRCLES, CYLINDERS),
    10443: (
        (*CIRCLES[:-1], (9622, 2, "00510000")),
        (*CYLINDERS[:4], (3133, 1, True, "00520000"), (4344, 1, False, "0062ff00"),
         CYLINDERS[6], (9542, 2, True, "00330089")),
    ),
    10673: (
        ((1908, 0, "00330089"), (2012, 2, "00330088"), (2116, 1, "0032ff00"),
         (7918, 1, "00510000"), (9852, 2, "00510000")),
        (*CYLINDERS[:4], (3133, 1, True, "00520000"), (4574, 1, False, "00510000"),
         (7838, 1, True, "00330088"), (9772, 2, True, "00330089")),
    ),
    10777: (
        ((2102, 0, "00330091"), (2206, 2, "00330090"), (2310, 1, "0032ff00"),
         (7982, 1, "00510000"), (9956, 2, "00510000")),
        ((3011, 0, False, "001f0068"), (3115, 0, True, "001f0055"),
         (3219, 2, False, "001f005b"), (3323, 2, True, "001f0053"),
         (3427, 1, True, "00510000"), (4638, 1, False, "00510000"),
         (7902, 1, True, "00330090"), (9876, 2, True, "00330091")),
    ),
    10737: (
        ((1972, 0, "00330091"), (2076, 2, "00330090"), (2180, 1, "0032ff00"),
         (7982, 1, "00510000"), (9916, 2, "00510000")),
        ((2781, 0, False, "001f0068"), (2885, 0, True, "001f0055"), (2989, 2, False, "001f005b"),
         (3093, 2, True, "001f0053"), (3197, 1, True, "00520000"), (4638, 1, False, "00510000"),
         (7902, 1, True, "00330090"), (9836, 2, True, "00330091")),
    ),
    11105: (
        ((2150, 0, "003300a0"), (2254, 2, "0033009b"), (2358, 3, "0033009a"),
         (2462, 1, "0032ff00"), (8323, 1, "00510000"), (10290, 2, "00510000")),
        ((2983, 0, False, "001f006d"), (3087, 0, True, "001f0053"),
         (3191, 3, False, "001f0059"), (3295, 3, True, "001f006a"),
         (3399, 2, False, "001f0064"), (3503, 2, True, "001f0051"),
         (3607, 1, True, "00510000"), (4851, 1, False, "0062ff00"),
         (8243, 1, True, "0033009a"), (10210, 2, True, "003300a0")),
    ),
    11698: (
        ((2262, 0, "003300af"), (2366, 2, "003300aa"), (2470, 3, "003300a5"),
         (2574, 4, "003300a4"), (2678, 1, "0032ff00"), (8910, 1, "00510000"),
         (10877, 2, "00510000")),
        ((3249, 0, False, "001f006b"), (3353, 0, True, "001f0051"),
         (3457, 4, False, "001f0057"), (3561, 4, True, "001f0073"),
         (3665, 3, False, "001f006d"), (3769, 3, True, "001f0068"),
         (3873, 2, False, "001f0062"), (3977, 2, True, "001f004f"),
         (4081, 1, True, "00510000"), (5358, 1, False, "0062ff00"),
         (8830, 1, True, "003300a4"), (10797, 2, True, "003300af")),
    ),
    12052: (
        ((2072, 0, "003300af"), (2176, 2, "003300aa"), (2280, 3, "003300a5"),
         (2384, 4, "003300a4"), (2488, 1, "0032ff00"), (9264, 1, "00510000"),
         (11231, 2, "00510000")),
        ((3249, 0, False, "001f006b"), (3353, 0, True, "001f0051"), (3457, 4, False, "001f0057"),
         (3561, 4, True, "001f0073"), (3665, 3, False, "001f006d"), (3769, 3, True, "001f0068"),
         (3873, 2, False, "001f0062"), (3977, 2, True, "001f004f"), (4081, 1, True, "00520000"),
         (5694, 1, False, "00510000"), (9184, 1, True, "003300a4"), (11151, 2, True, "003300af")),
    ),
    12148: (
        ((2168, 0, "003300bb"), (2272, 2, "003300b6"), (2376, 3, "003300b1"),
         (2480, 4, "003300b0"), (2584, 1, "0032ff00"), (9360, 1, "00510000"),
         (11327, 2, "00510000")),
        ((3345, 0, False, "001f006c"), (3449, 0, True, "001f0055"), (3553, 4, False, "001f005b"),
         (3657, 4, True, "001f0075"), (3761, 3, False, "001f006e"), (3865, 3, True, "001f0065"),
         (3969, 2, False, "001f0063"), (4073, 2, True, "001f0053"), (4177, 1, True, "00520000"),
         (5790, 1, False, "00510000"), (9280, 1, True, "003300b0"), (11247, 2, True, "003300bb")),
    ),
}
RADIUS_FIELDS = {size: tuple(sorted(cell[0] for cell in (*circles, *walls)))
                 for size, (circles, walls) in ROLLBACK_LAYOUTS.items()}


def inspect_delta(raw, radius, layout, count):
    active.require(len(raw) in ROLLBACK_LAYOUTS and raw.startswith(rollback.HEADER),
                   "Unknown patterned-filleted rollback grammar")
    centers = layout.bore_centers(count)
    circles, cylinders = ROLLBACK_LAYOUTS[len(raw)]
    for offset, index, owner in circles:
        position = unpack_from(">3d", raw, offset-48)
        expected = (*centers[index], layout.depth)
        active.require(all(active.close(a, b) for a, b in zip(position, expected, strict=True))
                       and (count == 2 or raw[offset-49] == (43 if index == 0 else 45))
                       and raw[offset-24:offset-8] == bytes(16)
                       and unpack_from(">d", raw, offset-8)[0] in rollback.NEGATIVE_UNIT_Z
                       and raw[offset+8:offset+36] == pack(">3d", -1.,0.,-0.) + bytes.fromhex(owner),
                       f"Unknown rollback circle owner at {offset}")
    for offset, index, upper, owner in cylinders:
        position = unpack_from(">3d", raw, offset-72)
        expected = (*centers[index], layout.depth if upper else 0.)
        axes = (-0.,-0.,-1.,-1.,0.,0.) if index == 0 else (0.,0.,1.,1.,0.,-0.)
        active.require(raw[offset-73] == 43 and all(active.close(a, b) for a, b in zip(position, expected, strict=True))
                       and raw[offset-48:offset] == pack(">6d", *axes)
                       and raw[offset+8:offset+12] == bytes.fromhex(owner),
                       f"Unknown rollback cylinder owner at {offset}")
    present = tuple(index for index in range(len(raw)-7) if active.close(unpack_from(">d", raw, index)[0], radius))
    active.require(present == RADIUS_FIELDS[len(raw)], "The rollback radii disagree with the driving sketch radius")


def verify_partition(data, radius, layout, *, count=2):
    layout.check_radius(radius, instances=count)
    frames = rollback.frames(data, variable=True)
    sizes = tuple(len(row[2]) for row in frames)
    graph = active.reader()["decode"](active.xt, frames[0][2])
    active.require(graph.encode(active.xt) == frames[0][2], "Unexpected final patterned/filleted neutral graph")
    bores = active.geometry(graph, radius, layout, count)
    rims = active.fillet_roles(graph, layout)
    if len(frames) == 2:
        active.require(FRAME_LAYOUTS.get(sizes) == (len(graph.nodes), count),
                       "The native primary and rollback frames have unmeasured widths")
        inspect_delta(frames[1][2], radius, layout, count)
    else:
        for start in range(0, len(bores), 3):
            topology.bore_members(graph, bores[start:start+3], layout.depth)
    return frames, graph, bores, rims


def replace_bores(data, before_m, after_m, layout, target, *, source_count, count):
    """Update the source-owned bore geometry in its active and rollback frames."""
    old_frames, old_graph, bores, rims = verify_partition(data, before_m, layout, count=source_count)
    target.check_radius(after_m, instances=count)
    edited = active.reader()["decode"](active.xt, old_frames[0][2])
    # A size change supersedes the saved rollback body. Keep the feature records
    # and the attributed active body so SOLIDWORKS can regenerate rollback.
    original_delta = old_frames[1][2] if len(old_frames) == 2 and source_count == count else b""
    delta = bytearray(original_delta)
    common = min(source_count, count)
    retained = bores[:3*(common+1)]
    aliases = topology.trim_aliases(old_graph, (*bores[1::3], *bores[2::3]), match_endpoint=False)
    fields = set()
    if before_m != after_m:
        for identity in retained:
            edited.set_value(edited.nodes[identity], "radius", after_m)
            fields.add((identity, "radius"))
        for offset in RADIUS_FIELDS.get(len(delta), ()):
            pack_into(">d", delta, offset, after_m)
    if layout.pitch != target.pitch:
        circles, walls = ROLLBACK_LAYOUTS.get(len(delta), ((), ()))
        original = layout.bore_centers(common)
        moved = target.bore_centers(common)
        for ordinal in range(2, common + 1):
            old_x, new_x = original[ordinal][0], moved[ordinal][0]
            start = ordinal * 3
            for identity, field in zip(retained[start:start+3], ("pvec", "centre", "centre"), strict=True):
                active.move_vector(edited, identity, field, 0, new_x)
                fields.add((identity, field))
            targets = sorted([offset-48 for offset, bore, _ in circles if bore == ordinal] +
                             [offset-72 for offset, bore, _, _ in walls if bore == ordinal])
            found = [at for at in range(len(original_delta)-7)
                     if active.close(unpack_from(">d", original_delta, at)[0], old_x)]
            active.require(found == targets, "Unmeasured copied bore position carrier in rollback")
            for at in targets:
                pack_into(">d", delta, at, new_x)

    for rim, pairs in aliases.items():
        circle = edited.nodes[rim]
        point = list(edited.value(circle, "centre"))
        point[0] += edited.value(circle, "x_axis")[0] * edited.value(circle, "radius")
        for trim, _ in pairs:
            for field in ("point_1", "point_2"):
                if edited.value(edited.nodes[trim], field) != point:
                    edited.set_value(edited.nodes[trim], field, point)
                    fields.add((trim, field))
    if count < source_count:
        topology.remove(edited, bores[len(retained):], layout.depth)
    if count > source_count:
        topology.append(edited, target, after_m, source_count, count)

    primary = edited.encode(active.xt)
    rebuilt = rollback.frame(primary)
    if delta:
        rebuilt += rollback.frame(delta)
    recovered, graph, selected, fillet = verify_partition(rebuilt, after_m, target, count=count)
    active.require(selected[:len(retained)] == retained and fillet == rims and primary == recovered[0][2],
                   "The edited pattern lost a retained bore or fillet")
    topology.trim_aliases(graph, (*selected[1::3], *selected[2::3]))
    if count == source_count:
        active.require(set(active.graph_diff(old_graph, graph)) <= fields and
                       (not delta or bytes(delta) == recovered[1][2]),
                       "The source topology or rollback changed outside the supported bore operands")
    return rebuilt
