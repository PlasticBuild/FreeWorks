# SPDX-License-Identifier: LGPL-2.1-or-later
"""Deform the stored five/six-stage curved Pocket stack from its actual stock-sketch outline."""
from math import asin, atan2, ceil, cos, dist, hypot, isfinite, pi, sin, sqrt

from .native_body_position import require
from .native_corner_pattern_pitch_geometry import _decoded
from .native_obround_pattern_depth import _pockets
from .native_obround_pattern_diameter import _parent_bore
from .native_obround_pattern_geometry import _surface_group
from .native_obround_pocket_geometry import _CurvedPocketJournal, _field_bytes, _geometry_fields
from .native_patterned_cut_radius_rollback import frame
from .sw2fc import xt


_VERTICES = {23: 0, 26: 1, 29: 3, 32: 4, 78: 0, 77: 1, 76: 3, 75: 4}
_SEAMS = {98: 0, 97: 1, 96: 3, 95: 4}
_LINES = {11: 0, 73: 0, 19: 3, 71: 3}
_ARCS = {15: 2, 72: 2, 7: 5, 74: 5}
# The typed stock-edge and solid-face identities of the two lines and two arcs.
_OWNERS = {
    3: 122, 70: 116, 91: 84, 92: 86, 93: 88, 94: 90, 144: 131, 147: 125, 148: 128,
    98: 82, 97: 81, 96: 80, 95: 79, 11: 9, 19: 17, 73: 58, 71: 50,
    15: 13, 72: 54, 7: 5, 74: 62, 32: 30, 29: 27, 78: 69, 77: 68,
    76: 67, 75: 66, 23: 21, 26: 24,
}
_TOL = 2e-12


def _outline(points):
    require(len(points) == 6 and all(len(p) in (2, 3) and all(isfinite(v) for v in p)
            and (len(p) == 2 or p[2] == 0) for p in points), "Six ordered XY stock sketch points are required")
    xy = [tuple(p[:2]) for p in points]
    require(xy[2][0] > xy[5][0] and xy[1][0] > xy[0][0] and xy[3][0] > xy[4][0],
            "The obround cap order or selected upper rail has reversed")
    rails = {}
    for start, end in ((0,1),(3,4)):
        dx, dy = xy[end][0]-xy[start][0], xy[end][1]-xy[start][1]
        length = hypot(dx,dy)
        require(length > _TOL, "Collapsed stock sketch line")
        rails[start] = (length,(dx/length, dy/length, 0.))
    arcs = {}
    for center, start, end in ((2,1,3),(5,4,0)):
        cx,cy = xy[center]
        radius = dist(xy[center],xy[start])
        require(radius > _TOL and abs(radius-dist(xy[center],xy[end])) < _TOL,
                "The two obround arc endpoints must lie on their stored circle")
        first = atan2(xy[start][1]-cy,xy[start][0]-cx) % (2*pi)
        last = atan2(xy[end][1]-cy,xy[end][0]-cx) % (2*pi)
        sweep = (last-first) % (2*pi)
        require(pi/2 < sweep < 3*pi/2, "Unmeasured major or minor obround cap")
        arcs[center] = (radius,first,first+sweep)
    require(xy[5][0]+arcs[5][0] < xy[2][0]-arcs[2][0] and
            min(xy[3][1],xy[4][1]) > max(xy[0][1],xy[1][1]),
            "The opposite stock arcs or straight rails overlap")
    for start in rails:
        end = start+1
        dx,dy = xy[end][0]-xy[start][0],xy[end][1]-xy[start][1]
        for c,(radius,first,last) in arcs.items():
            x,y = xy[start][0]-xy[c][0],xy[start][1]-xy[c][1]
            a,b = dx*dx+dy*dy, x*dx+y*dy
            discriminant = b*b-a*(x*x+y*y-radius*radius)
            if discriminant <= 0:
                continue
            for t in ((-b-sqrt(discriminant))/a,(-b+sqrt(discriminant))/a):
                if 1e-8 < t < 1-1e-8:
                    angle = (atan2(y+t*dy,x+t*dx)-first) % (2*pi)
                    require(angle <= 1e-8 or angle >= last-first-1e-8,
                            "A straight rail crosses the interior of a stock cap")
    return xy, rails, arcs


def _clearance(shape, centers):
    xy,rails,arcs = shape
    for index, (cx,cy,radius) in enumerate(centers):
        require(all(dist((cx,cy),(x,y)) > radius+r+_TOL for x,y,r in centers[:index]),
                "Two obround cuts would intersect")
        # Half-open ray crossings count each shared vertex once. The independent
        # outline clearance lets us displace a ray off a vertex without moving the cut.
        probe_y = cy+_TOL if any(abs(cy-p[1]) < _TOL for p in xy) else cy
        winding = 0
        for start, (length,(ux,uy,_)) in rails.items():
            a,b = xy[start],xy[start+1]
            t = min(length,max(0.,(cx-a[0])*ux+(cy-a[1])*uy))
            require(dist((cx,cy),(a[0]+t*ux,a[1]+t*uy)) > radius+_TOL,
                    "A cut crosses the original stock outline")
            if min(a[1],b[1]) <= probe_y < max(a[1],b[1]):
                hit_x = a[0]+(probe_y-a[1])*(b[0]-a[0])/(b[1]-a[1])
                if hit_x > cx:
                    winding += 1 if b[1]>a[1] else -1
        for c,(r,first,last) in arcs.items():
            x,y = xy[c]
            radial = (atan2(cy-y,cx-x)-first) % (2*pi)
            if radial <= last-first:
                require(abs(hypot(cx-x,cy-y)-r) > radius+_TOL, "A cut crosses the circular stock boundary")
            require(all(dist((cx,cy),(x+r*cos(t),y+r*sin(t))) > radius+_TOL for t in (first,last)),
                    "A cut reaches a stock corner")
            ordinate = (probe_y-y)/r
            if -1 < ordinate < 1:
                alpha = asin(ordinate)
                for t in (alpha, pi-alpha):
                    t += 2*pi*ceil((first-t)/(2*pi))
                    if first <= t < last and x+r*cos(t)>cx:
                        winding += 1 if cos(t)>0 else -1
        require(winding == 1, "The circular cut is outside the solved stock outline")


def _profile_fields(fields, shape, height, pitch, copies):
    xy, rails, arcs = shape
    result = {}
    for key, owned in fields.items():
        kind, num = key
        point = "centre" if kind == 31 else "pvec"
        source = owned[point]
        location = None
        if kind == 29:
            location = _VERTICES[num]
        elif num in _SEAMS:
            location = _SEAMS[num]
        elif num in _LINES:
            location = _LINES[num]
            result[key,"direction"] = list(rails[location][1])
        elif num in _ARCS or num in (92,94):
            location = _ARCS[num] if num in _ARCS else (2 if num==92 else 5)
            result[key,"radius"] = arcs[location][0]
        elif num in (91,93):
            location = 3 if num==91 else 0
            dx,dy,_ = rails[location][1]
            magnitude = height*(1/height)
            nx,ny = -dy*magnitude,dx*magnitude
            result[key,"normal"] = [nx,ny,0.]
            if nx == 0:
                tangent = [0.,0.,1. if ny>0 else -1.]
            elif ny == 0:
                tangent = [0.,0.,-1. if nx>0 else 1.]
            else:
                length = hypot(nx,ny)
                tangent = [-ny/length,nx/length,0.]
            result[key,"x_axis"] = tangent
        elif num in (3,70):
            location = 5
        if location is not None:
            result[key,point] = [*xy[location],source[2]]
        if key in copies:
            direction = rails[3][1]
            cx,cy = .003-pitch*direction[0], .002125-pitch*direction[1]
            result[key,point] = [cx,-cy if copies[key] else cy,source[2]]
    return result


def _bounds(active, trim, shape):
    xy,rails,arcs = shape
    basis = active[trim["basis_curve"]]
    num = basis["node_id"]
    use = active[basis["geometric_owner"]]
    require(use.type == 141 and use["owner"] == trim.index and use["shared_geometry"] == basis.index,
            "A finite obround edge lost its link to its basis")
    if num in _SEAMS:
        pos = xy[_SEAMS[num]]
        return {field:[*pos,trim[field][2]] for field in ("point_1","point_2")}
    if num in _LINES:
        a = _LINES[num]
        length,direction = rails[a]
        start = xy[a]
        return {"parm_1":0., "parm_2":length, "point_1":[*start,basis["pvec"][2]],
                "point_2":[start[0]+direction[0]*length,start[1]+direction[1]*length,basis["pvec"][2]]}
    if num in _ARCS:
        c = _ARCS[num]
        radius,start,end = arcs[c]
        def position(t):
            return [xy[c][0]+radius*cos(t),xy[c][1]+radius*sin(t),basis["centre"][2]]
        return {"parm_1":start,"parm_2":end,"point_1":position(start),"point_2":position(end)}
    return {}


def _near(value, expected):
    return dist(value,expected) < _TOL if isinstance(expected,list) else abs(value-expected) < _TOL


def rewrite_outline(partition, *, before_points_m, after_points_m, pitch_mm):
    """Rebuild the four outer stock segments and their dependent direction from solved sketch points."""
    before, after = _outline(before_points_m), _outline(after_points_m)
    require(isfinite(pitch_mm) and pitch_mm>0, "A positive obround pattern pitch is required")
    graph,tail,raw = _decoded(partition)
    groups,height = _pockets(graph)
    bore,diameter = _parent_bore(graph)
    seed = graph.nodes[graph.value(graph.nodes[groups[False,False][83]],"surface").target]
    radius = graph.value(seed,"radius")
    for profile in (before,after):
        dx,dy,_ = profile[1][3][1]
        cut_centers = [(*bore,diameter/2)]
        for copied,mirrored in groups:
            x = .003-pitch_mm/1000*dx*copied
            y = .002125-pitch_mm/1000*dy*copied
            cut_centers.append((x,-y if mirrored else y,radius))
        _clearance(profile,cut_centers)
    count = 5 if len(groups)==2 else 6
    journal = _CurvedPocketJournal(raw,graph,count)
    states = list(journal.replay())
    active, stock = states[0],states[-3]
    prior = _geometry_fields(stock)
    require({k[1] for k in prior} == set(_OWNERS), "Unknown original obround Pad surface or edge basis")
    for node in stock.values():
        if node.type in (29,30,31,50,51):
            require(stock[node["owner"]]["node_id"] == _OWNERS[node["node_id"]],
                    "An outer stock support lost its native owner")
    expected_faces = (15,11,9,7,0,0)[6-count:]
    require([sum(n.type==14 for n in st.values()) for st in states] == list(expected_faces),
            "The original filled Pad, Pocket, Pattern and Mirror must survive the saved rollback")
    copies = {}
    for (copied,mirror),faces in groups.items():
        if copied:
            for i in _surface_group(graph,faces):
                n = active[i]
                copies[n.type,n["node_id"]] = mirror
    changes = {}
    fields = _geometry_fields(active)
    old = _profile_fields(fields,before,height,pitch_mm/1000,copies)
    new = _profile_fields(fields,after,height,pitch_mm/1000,copies)
    require(old.keys()==new.keys(),"Inconsistent stock sketch support fields")
    for (key,field),value in old.items():
        require(_near(fields[key][field],value),"The original obround sketch and stored basis differ")
        if new[key,field] != value:
            changes[key,field] = new[key,field]
    for st in states[:-2]:
        values = _geometry_fields(st)
        require(all(k in values and values[k]==fields[k] for k in prior),
                "The saved stock sketch no longer owns the original Pad support through rollback")
    trims = [n for n in active.values() if n.type==133]
    require(len(trims) in (0,14+2*len(groups)) and
            all(not any(n.type==133 or n.type==141 for n in st.values()) for st in states[1:]),
            "Unknown finite-edge cache in a curved Pattern's material history")
    by_basis = {n["basis_curve"]:n for n in trims}
    require(len(by_basis)==len(trims),"Duplicate native finite edge")
    for trim in trims:
        old_bounds,new_bounds = _bounds(active,trim,before),_bounds(active,trim,after)
        basis=active[trim["basis_curve"]]
        ck=(basis.type,basis["node_id"])
        if ck in copies:
            old_center,new_center=old[ck,"centre"],new[ck,"centre"]
            for field in ("point_1","point_2"):
                axis=basis["x_axis"]
                old_bounds[field]=[v+u*basis["radius"] for v,u in zip(old_center,axis)]
                new_bounds[field]=[v+u*basis["radius"] for v,u in zip(new_center,axis)]
        for field, value in old_bounds.items():
            require(_near(trim[field],value),"A stored finite edge disagrees with its stock sketch")
            if new_bounds[field]!=value:
                graph.set_value(graph.nodes[trim.index],field,new_bounds[field])
    if before == after:
        return partition
    for n in active.values():
        if n.type in (29,30,31,50,51):
            key = n.type,n["node_id"]
            for field in n.f:
                if (key,field) in changes:
                    graph.set_value(graph.nodes[n.index],field,changes[key,field])
    amended = bytearray(raw)
    for (n,field),(start,stop) in journal.geometry_spans.items():
        key = n.type,n["node_id"]
        if (key,field) in changes:
            require(n[field]==active[n.index][field] and raw[start:stop]==_field_bytes(n[field]),
                    "Unexpected earlier unshared stock sketch or Pocket pattern basis")
            amended[start:stop] = _field_bytes(changes[key,field])
    return frame(graph.encode(xt)) + (tail if amended==raw else frame(bytes(amended)))
