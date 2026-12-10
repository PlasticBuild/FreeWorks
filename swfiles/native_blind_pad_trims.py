# SPDX-License-Identifier: LGPL-2.1-or-later
"""Move the finite straight and circular trim witnesses of a source-owned blind Pad."""
from math import dist, tau

from .native_body_position import require


def move_edge_trims(graph, state, *, axis, before, after):
    trims = [n for n in state.values() if n.type == 133]
    links = {n.index for n in state.values() if n.type == 141}
    if not trims and not links:
        return
    edges = {n.index for n in state.values() if n.type == 16}
    cap_tolerance = min(1e-12, before*1e-6)
    require(len(trims) == len(links) == len(edges), "Incomplete saved blind-Pad edge trims")
    for trim in trims:
        curve = state[trim["basis_curve"]]
        link = state[curve["geometric_owner"]]
        edge = state[curve["owner"]]
        require(link.index in links and link["owner"] == trim.index and link["shared_geometry"] == curve.index
                and edge.index in edges and edge["curve"] == curve.index, "Unbound saved blind-Pad edge trim")
        links.remove(link.index)
        edges.remove(edge.index)
        params = (trim["parm_1"], trim["parm_2"])
        witnesses = (trim["point_1"], trim["point_2"])
        if curve.type == 30:
            direction, origin = curve["direction"], curve["pvec"]
            points = [[a+t*d for a,d in zip(origin,direction)] for t in params]
            fin = state[edge["fin"]]
            fins = (fin,state[fin["other"]])
            require(all(f["edge"] == edge.index and f["vertex"] for f in fins),
                    "Missing original trim endpoint on a blind Pad")
            ends = [state[state[f["vertex"]]["point"]]["pvec"] for f in fins]
            require(any(all(dist(p,q)<1e-12 for p,q in zip(witnesses,pair))
                        for pair in (ends,ends[::-1])), "Saved straight trim misses its actual edge")
            if direction[axis]:
                require(all(v==0 for i,v in enumerate(direction) if i!=axis)
                        and abs(abs(direction[axis])-1)<1e-13
                        and sum(v==0 for v in params)==1
                        and abs(abs(params[1]-params[0])-before)<1e-12,
                        "Unknown axial blind-Pad edge parameter")
                for field, value in zip(("parm_1","parm_2"), params):
                    if value:
                        graph.set_value(graph.nodes[trim.index],field,after if value>0 else -after)
        else:
            require(curve.type == 31 and params == (0.,tau) and
                    not state[edge["fin"]]["vertex"], "Unexpected finite circular blind-Pad edge")
            seam = [a+curve["radius"]*d for a,d in zip(curve["centre"],curve["x_axis"])]
            points = (seam,seam)
        for field, point, expected in zip(("point_1","point_2"),witnesses,points):
            require(dist(point,expected)<1e-12 and (abs(point[axis])<cap_tolerance or abs(point[axis]-before)<cap_tolerance),
                    "Stored blind-Pad trim endpoint is off its generating curve")
            if abs(point[axis]-before)<cap_tolerance:
                updated = list(point)
                updated[axis] = after
                graph.set_value(graph.nodes[trim.index],field,updated)
