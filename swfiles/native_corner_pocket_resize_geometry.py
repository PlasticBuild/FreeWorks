# SPDX-License-Identifier: LGPL-2.1-or-later
"""Resize the two independent XY outlines of the measured origin-anchored corner Pocket."""
from math import isfinite, isclose
from struct import pack_into

from .native_body_position import codecs, require
from .native_corner_pocket_journal import Journal, _NEW, _FRESH_LAYOUTS, verify_source_journal, stock_box
from .native_cylinder_2022_parasolid import split_partition
from .native_patterned_cut_radius_rollback import frame
from .sw2fc import xt


def lengths_mm(values):
    require(len(values)==4 and all(isfinite(v) for v in values), "Missing sketch lengths")
    w,h,p,q=(v/1000 for v in values)
    require(1e-8<p<w-1e-8 and 1e-8<q<h-1e-8, "Pocket must occupy one outer stock corner")
    return (w,h),(p,q)


def rescale(primary, delta, before, after, cut_depths, stock_limits=(-.015, .015)):
    graph=codecs()[1]["decode"](xt,primary)
    journal=Journal(delta,_NEW,graph)
    active,stock,earlier,initial=journal.replay()
    stock_box(stock,stock_limits,active)
    d1,d2=(x/1000 for x in cut_depths)
    require(1e-8 < d1 < -stock_limits[0]-1e-8 and 1e-8 < d2 < stock_limits[1]-1e-8,"Unmeasured terminal positions")
    levels=(*stock_limits,-d1,d2)
    rings=[set() for z in levels]

    def ring_id(z):
        matches=[i for i,t in enumerate(levels) if isclose(z,t,rel_tol=0,abs_tol=2e-15)]
        require(len(matches)==1,"Unmatched geometric level")
        return matches[0]

    for n in active.values():
        if n.type==29:
            x,y,z=n["pvec"]
            rings[ring_id(z)].add((x,y))
    require(rings[0]==rings[1] and rings[2]==rings[3] and len(rings[0])==len(rings[2])==4,
            "Open or unmatched rectangular ends")
    orig=lengths_mm(before)
    target=lengths_mm(after)
    coordinate_maps=[]
    for ring, (width,height), (new_w,new_h) in zip((rings[0],rings[2]),orig,target):
        left=[x for x,y in ring if y==height and abs(x)<=2e-15]
        require(len(left)==1, "Unexpected upper-left sketch position")
        x=left[0]
        require(ring=={(0.,0.),(width,0.),(width,height),(x,height)},"Native sketch bounds differ from its driving sizes")
        coordinate_maps.append({(0.,0.):(0.,0.),(width,0.):(new_w,0.),(width,height):(new_w,new_h),
                                (x,height):(x/height*new_h,new_h)})
    for n in graph.nodes.values():
        if n.kind not in (29,30,50):continue
        x,y,z=graph.value(n,"pvec")
        mapping=coordinate_maps[ring_id(z)//2]
        require((x,y) in mapping,"Curve or surface origin outside the outline")
        new_xy=mapping[(x,y)]
        if new_xy!=(x,y):
            graph.set_value(n,"pvec",[*new_xy,z])
    patched=bytearray(delta)
    for n,offset in journal.position_offsets.items():
        x,y,z=n["pvec"]
        require(stock.get(n.index) is n and z in stock_limits and (x,y) in rings[0],
                "Unqualified coordinate in an earlier state")
        nx,ny=coordinate_maps[0][x,y]
        if (nx,ny)!=(x,y):
            pack_into(">dd",patched,offset,nx,ny)
    return graph.encode(xt),bytes(patched)


def rewrite_partition(partition, *, before_mm, after_mm, cut_depths_mm, stock_limits=(-.015, .015)):
    main,journal=split_partition(partition)
    raw,rest=split_partition(journal)
    require(not rest and len(raw) in _FRESH_LAYOUTS,"Unknown XY layout")
    verify_source_journal(main, raw, _NEW, stock_limits, False, True)
    new_main, new_rollback = rescale(main, raw, before_mm, after_mm, cut_depths_mm, stock_limits)
    if tuple(before_mm)==tuple(after_mm):
        return partition
    verify_source_journal(new_main, new_rollback, _NEW, stock_limits, False, True)
    return frame(new_main)+(journal if new_rollback==raw else frame(new_rollback))
