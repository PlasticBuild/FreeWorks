# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit the original sketch bore beneath the measured circular pattern and its mirror."""
from .native_body_position import require
from .native_corner_pattern_pitch_geometry import _decoded
from .native_full_revolve_topology import attributes, reference
from .native_obround_bore_geometry import _trimmed_rims
from .native_obround_hole_position import inside_straight_sides
from .native_obround_pattern_depth import _pockets
from .native_obround_pocket_geometry import _CurvedPocketJournal, _check_clearance, _field_bytes
from .native_obround_pocket_original_bore import _bore_owners, _ORIGINAL_BORE
from .native_patterned_cut_radius_rollback import frame
from .sw2fc import xt


def _move_original_bore(partition, old_xy, old_radius, new_xy, new_radius):
    """Change the original Pad wall, both rings and their finite bounds, in metres."""
    graph, tail, raw = _decoded(partition)
    groups, height = _pockets(graph)
    for center, radius in ((old_xy,old_radius),(new_xy,new_radius)):
        inside_straight_sides(center, 2*radius)
        for faces in groups.values():
            wall = graph.nodes[reference(graph, faces[83], "surface")]
            require(wall.kind == 51, "Expected a circular wall on each Pocket instance")
            position = graph.value(wall, "pvec")
            _check_clearance(center, 2*radius, height, position[:2],
                             2*graph.value(wall, "radius"), height-position[2])
    count = 5 if len(groups) == 2 else 6
    journal = _CurvedPocketJournal(raw, graph, count)
    states = list(journal.replay())
    expected = [(15,22),(11,18),(9,16),(7,14),(0,0),(0,0)][6-count:]
    require([(sum(n.type == 14 for n in s.values()),sum(n.type == 16 for n in s.values()))
             for s in states] == expected, "The original obround feature history differs")
    active = _bore_owners(graph,states[0],old_xy,2*old_radius,height)
    for state in states[:-2]:
        prior = _bore_owners(graph,state,old_xy,2*old_radius,height)
        for key,node in active.items():
            field = _ORIGINAL_BORE[key][0]
            require(prior[key].index == node.index and prior[key][field] == node[field]
                    and prior[key]["radius"] == old_radius and tuple(node[field][:2]) == tuple(old_xy),
                    "The original Pad bore differs from its stored sketch or earlier state")
    require(all(node.index not in state for node in active.values() for state in states[-2:]),
            "The original bore already exists before the Pad")
    rings = [graph.nodes[active[31,n].index] for n in (147,148)]
    trims = _trimmed_rims(graph,rings,2*old_radius)
    changes = {}
    for key,node in active.items():
        field = _ORIGINAL_BORE[key][0]
        changes[node.index,field] = [*new_xy,node[field][2]]
        changes[node.index,"radius"] = new_radius
    for trim,center,axis in trims:
        require(all(trim.identity.target not in s for s in states[1:]),
                "Unmeasured finite bound in an earlier obround Pad")
        endpoint = [c+a*new_radius for c,a in zip((*new_xy,center[2]),axis)]
        for field in ("point_1","point_2"):
            changes[trim.identity.target,field] = endpoint
    if old_radius == new_radius and tuple(old_xy) == tuple(new_xy):
        return partition
    for (index,field),value in changes.items():
        graph.set_value(graph.nodes[index],field,value)
    delta = bytearray(raw)
    for (node,field),(start,end) in journal.geometry_spans.items():
        if (node.index,field) in changes:
            require(raw[start:end] == _field_bytes(node[field]) and node[field] == states[0][node.index][field],
                    "The earlier native bore field differs from its source")
            delta[start:end] = _field_bytes(changes[node.index,field])
    return frame(graph.encode(xt)) + (tail if raw == delta else frame(bytes(delta)))


_STOCK_BORES = {
    1796286781: ((.010, 0.), .003062500000000001),
    1796286793: ((.01275, -.0008125), .0024375),
}


def is_original_stock_bore(center_m, radius_m):
    """Check the exact physical radius, including the source sketch's rounding."""
    return (tuple(center_m), radius_m) in _STOCK_BORES.values()


def _canonical_bore(graph):
    """Resolve the measured stock lineage from the persisted blind seed, independent of current bore XY."""
    groups, _ = _pockets(graph)
    seed = groups[False,False]
    stamps = {attributes(graph,index)["FACE_ID_2001"][0][2] for index in seed.values()}
    require(len(stamps) == 1 and next(iter(stamps)) in _STOCK_BORES,
            "The original seed does not own one of the measured obround stocks")
    return _STOCK_BORES[stamps.pop()]


def rewrite_bore(partition, *, before_center_m, after_center_m, before_bore_radius_m, after_bore_radius_m,
                 **stock_dimensions):
    """Edit sketch 26's original bore while retaining the already qualified stock and followers."""
    from .native_obround_pattern_height import rewrite_stock

    graph, _, _ = _decoded(partition)
    center, radius = _canonical_bore(graph)
    baseline = _move_original_bore(partition,before_center_m,before_bore_radius_m,center,radius)
    target = rewrite_stock(baseline,**stock_dimensions)
    if target == baseline and tuple(before_center_m) == tuple(after_center_m) and before_bore_radius_m == after_bore_radius_m:
        return partition
    return _move_original_bore(target,center,radius,after_center_m,after_bore_radius_m)
