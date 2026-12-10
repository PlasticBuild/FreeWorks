# SPDX-License-Identifier: LGPL-2.1-or-later
"""Rebuild the terminal boundary of the measured partial Groove in a revolved, rounded ring."""
from collections import Counter
from math import cos, dist, hypot, isfinite, radians, sin

from .native_body_position import codecs, require
from .native_corner_pocket_journal import Journal
from .native_cylinder_2022_parasolid import split_partition
from .native_patterned_cut_radius_rollback import frame
from .sw2fc import xt


class _GrooveJournal(Journal):
    # Unlike a blind rectangular pocket, the original stock carries axial
    # circles, two cylindrical walls and a toroidal fillet in its previous mark.
    image_types = Journal.image_types | {31, 51, 54}


def _rotate(v, a):
    x,y,z = v
    return [x*cos(a)+z*sin(a), y, z*cos(a)-x*sin(a)]


def _end(p, a):
    x,_,z = p
    r = hypot(x,z)
    require(r>1e-6, "Groove boundary falls on the selected rotation axis")
    for end,angle in ((False,0.), (True,a)):
        if hypot(x-r*cos(angle),z+r*sin(angle)) < 2e-12:
            return end
    raise ValueError("Groove boundary disagrees with its selected axis and driving angle")


def _equal(a,b):
    return abs(a-b)<2e-12


def _qualify(active, stock, angle):
    """Bind the four native end edges and all incident supporting planes using their fins."""
    counts = Counter(n.type for n in active.values())
    physical = {12:1,13:2,14:10,15:16,16:17,17:34,18:8,19:2,29:8,30:8,31:9,50:6,51:3,54:1}
    auxiliary = {70,74,79,80,81,82,83,98,101}
    require(counts.keys()-auxiliary == physical.keys() and all(counts[k]==v for k,v in physical.items()),
            "Unrecognized rounded blank or Groove topology")
    stock_counts = Counter(n.type for n in stock.values() if n.type not in auxiliary)
    require(stock_counts=={12:1,13:2,14:5,15:10,16:5,17:10,19:2,31:5,50:2,51:2,54:1},
            "Unrecognized pre-Groove rollback solid")
    body, = (n for n in active.values() if n.type==12)
    vertices, ends, fields = {}, {}, set()
    for vx in (n for n in active.values() if n.type==18):
        point = active[vx["point"]]
        require(point.type==29 and point["owner"]==vx.index and vx["owner"]==body.index, "Invalid Groove vertex")
        p = point["pvec"]
        require(any(_equal(hypot(p[0],p[2]),r) for r in (.00625,.009)) and
                any(_equal(p[1],h) for h in (.002,.004)), "Unrecognized Groove profile corner")
        vertices[vx.index], ends[vx.index] = p, _end(p,angle)
        if ends[vx.index]:
            fields.add((point.index,"pvec"))
    unique={(end,round(vertices[i][1],10),round(hypot(vertices[i][0],vertices[i][2]),10)) for i,end in ends.items()}
    require(len(unique)==8, "Duplicate or missing Groove profile corner")
    seen, edges, caps = set(), Counter(), Counter()
    for face in (n for n in active.values() if n.type==14):
        surface = active[face["surface"]]
        require(surface["owner"]==face.index, "Invalid Groove face surface")
        loop_index=face["loop"]
        boundaries=[]
        while loop_index:
            loop=active[loop_index]
            require(loop.type==15 and loop["face"]==face.index, "Invalid Groove face loop")
            first=fin_index=loop["fin"]
            ring=[]
            while fin_index not in seen:
                fin=active[fin_index]
                other,edge=active[fin["other"]],active[fin["edge"]]
                require(fin.type==17 and fin["loop"]==loop_index and other.type==17 and
                        other["other"]==fin_index and other["edge"]==edge.index and edge.type==16 and
                        edge["owner"]==body.index and active[fin["forward"]]["backward"]==fin_index and
                        not fin["curve"], "Invalid Groove edge incidence")
                seen.add(fin_index)
                a,b=fin["vertex"],other["vertex"]
                curve=active[edge["curve"]]
                require(curve["owner"]==edge.index, "Invalid Groove edge support")
                if not a or not b:
                    require(a==b==0 and curve.type==31 and curve.index in stock,
                            "Unrecognized closed circular edge in rounded stock")
                elif not edges[edge.index]:
                    p,q=vertices[a],vertices[b]
                    if ends[a]==ends[b]:
                        require(curve.type==30 and _end(curve["pvec"],angle)==ends[a], "Unknown Groove cap edge")
                        v=curve["direction"]
                        require(_equal(hypot(*v),1.), "Invalid Groove line direction")
                        for point in (p,q):
                            offset=[s-t for s,t in zip(point,curve["pvec"])]
                            dot=sum(s*t for s,t in zip(offset,v))
                            require(dist(offset,[dot*t for t in v])<2e-12, "Groove line misses its trim vertex")
                        if ends[a]:
                            fields.update(((curve.index,"pvec"),(curve.index,"direction")))
                    else:
                        require(curve.type==31 and _equal(p[1],q[1]) and dist(curve["centre"],(0.,p[1],0.))<2e-12
                                and all(_equal(curve["radius"],hypot(x[0],x[2])) for x in (p,q)) and
                                _equal(abs(curve["normal"][1]),1.), "Groove circular support misses a trim vertex")
                ring.append(a)
                edges[edge.index]+=1
                fin_index=fin["forward"]
            require(ring and fin_index==first, "Broken or repeated Groove face loop")
            boundaries.append(ring)
            loop_index=loop["next"]
        trimmed=[r for r in boundaries if any(r)]
        if not trimmed:
            require(face.index in stock and surface.index in stock, "Unrelated Groove face outside the cut")
            continue
        require(len(trimmed)==1 and len(set(trimmed[0]))==len(trimmed[0])==4, "Unknown groove face boundary")
        corners=trimmed[0]
        flags={ends[v] for v in corners}
        if len(flags)==1:
            end,=flags
            t=angle if end else 0.
            require(surface.type==50 and dist(surface["pvec"],(0.,0.,0.))<2e-12 and
                    dist(surface["normal"],_rotate((0.,0.,1.),t))<2e-12 and
                    dist(surface["x_axis"],_rotate((1.,0.,0.),t))<2e-12,
                    "Selected Groove cap frame differs from its sketch")
            caps[end]+=1
            if end:
                fields.update(((surface.index,"normal"),(surface.index,"x_axis")))
        elif surface.type==50:
            require(_equal(abs(surface["normal"][1]),1.) and _end(surface["pvec"],angle) and
                    all(_equal(surface["pvec"][1],vertices[v][1]) for v in corners), "Unknown Groove shoulder")
            fields.add((surface.index,"pvec"))
        else:
            require(surface.type==51 and _equal(abs(surface["axis"][1]),1.) and
                    hypot(surface["pvec"][0],surface["pvec"][2])<2e-12 and
                    all(_equal(surface["radius"],hypot(vertices[v][0],vertices[v][2])) for v in corners),
                    "Groove cylinder misses its boundary")
    require(caps=={False:1,True:1} and len(seen)==34 and len(edges)==17 and set(edges.values())=={2}
            and len(fields)==16, "Incomplete Groove shell")
    return fields


def rewrite_partition(payload, before_degrees, after_degrees):
    require(all(isfinite(a) and 90 < a < 180 for a in (before_degrees,after_degrees)),
            "The qualified Groove sweep must stay between 90 and 180 degrees")
    raw,tail=split_partition(payload)
    delta,suffix=split_partition(tail)
    codec=codecs()[1]
    graph=codec["decode"](xt,raw)
    require(not suffix and graph.schema_name=="SCH_3501256_35102_13006" and graph.encode(xt)==raw,
            "Unrecognized Groove partition or trailing bytes")
    def states(graph):
        return tuple(_GrooveJournal(delta,graph.schema_name,graph,expected_marks=4).replay())
    original=states(graph)
    require(all({n.type for n in s.values()}=={79,80,101} for s in original[2:]),
            "Extra modeled features precede the rounded stock")
    fields=_qualify(original[0],original[1],radians(before_degrees))
    if before_degrees==after_degrees:
        return payload
    step=radians(after_degrees-before_degrees)
    for idx,field in fields:
        node=graph.nodes[idx]
        graph.set_value(node,field,_rotate(graph.value(node,field),step))
    result=graph.encode(xt)
    restored=states(codec["decode"](xt,result))
    require(_qualify(restored[0],restored[1],radians(after_degrees))==fields, "Groove cap lost its original owners")
    require(all({i:(n.type,n.f) for i,n in a.items()}=={i:(n.type,n.f) for i,n in b.items()}
                for a,b in zip(original[1:],restored[1:])), "Rewriting the Groove changed its rolled-back blank")
    return frame(result)+tail

