# SPDX-License-Identifier: LGPL-2.1-or-later
"""Move the original obround Pad cap and its attached blind circular Pocket together."""
from collections import Counter
from math import isfinite

from .native_body_position import require
from .native_corner_pattern_pitch_geometry import _decoded
from .native_obround_pad_geometry import _sweep_magnitude
from .native_obround_pocket_edit_geometry import _close, _inspect
from .native_obround_pocket_geometry import (
    _CurvedPocketJournal, _check_clearance, _check_stages, _field_bytes, _geometry_fields,
)
from .native_patterned_cut_radius_rollback import frame
from .sw2fc import xt


def _original_changes(stock, before, after):
    changes = {}
    positions = Counter()
    directions = Counter()
    for key,fields in _geometry_fields(stock).items():
        kind,_ = key
        point = "centre" if kind==31 else "pvec"
        location = fields[point]
        if _close(location[2],before):
            changes[key,point] = [*location[:2],after]
            positions[kind] += 1
        else:
            require(_close(location[2],0), "An earlier native Pad support lies outside its two caps")
        field = {30:"direction",50:"normal",51:"axis"}.get(kind)
        if field:
            direction = fields[field]
            swept = (kind==30 and direction[2]!=0 or kind==50 and direction[2]==0 or kind==51)
            if swept:
                require(sum(v!=0 for v in direction)==1 and
                        _close(max(map(abs,direction)),_sweep_magnitude(before)),
                        "Unknown obround extrusion axis")
                magnitude = _sweep_magnitude(after)
                changes[key,field] = [(magnitude if v>0 else -magnitude) if v else v for v in direction]
                directions[kind] += 1
    require(positions=={29:4,30:6,31:3,50:3,51:3} and directions=={30:4,50:2,51:3},
            "Unrecognized inherited obround cap or side ownership")
    return changes


def resize_parent_height(partition, *, original_center_m, original_diameter_m, before_m, after_m,
                         pocket_center_m, pocket_diameter_m, pocket_depth_m):
    """Keep the original bore and Pocket depth fixed while moving the inherited support plane."""
    center = tuple(pocket_center_m)
    for h in (before_m,after_m):
        require(isfinite(h) and h>0, "The original Pad height must be positive and finite")
        _check_clearance(original_center_m,original_diameter_m,h,center,pocket_diameter_m,pocket_depth_m)
    graph,_,raw = _decoded(partition)
    _inspect(graph,raw,original_center_m,original_diameter_m,before_m,center,pocket_diameter_m,pocket_depth_m)
    journal = _CurvedPocketJournal(raw,graph)
    active, stock, *earlier = _check_stages(journal)
    if before_m==after_m:
        return partition
    require(not any(n.type in (133,141) for s in (active,stock,*earlier) for n in s.values()),
            "The existing curved Pocket contains finite-edge caches outside the measured Pad height controls")
    changes = _original_changes(stock,before_m,after_m)
    existing = _geometry_fields(active)
    for key, name, z in (
        ((51,217),"pvec",after_m-pocket_depth_m),
        ((50,219),"pvec",after_m-pocket_depth_m),
        ((31,220),"centre",after_m),
        ((31,221),"centre",after_m-pocket_depth_m),
    ):
        changes[key,name] = [*existing[key][name][:2],z]
    for n in active.values():
        if n.type not in (29,30,31,50,51):
            continue
        key = n.type,n["node_id"]
        for field in n.f:
            if (key,field) in changes:
                graph.set_value(graph.nodes[n.index],field,changes[key,field])
    rewritten = bytearray(raw)
    for (n,field),(start,end) in journal.geometry_spans.items():
        key = n.type,n["node_id"]
        if (key,field) in changes:
            require(raw[start:end]==_field_bytes(n[field]),"The saved lower rollback support has changed")
            rewritten[start:end] = _field_bytes(changes[key,field])
    out = frame(graph.encode(xt))+frame(rewritten)
    g,_,updated = _decoded(out)
    _inspect(g,updated,original_center_m,original_diameter_m,after_m,center,pocket_diameter_m,pocket_depth_m)
    return out

