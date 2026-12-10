# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit the source-owned circular blind cut on the native 2024 obround Pad."""
from math import dist, isclose

from .native_body_position import require
from .native_corner_pattern_pitch_geometry import _decoded
from .native_full_revolve_topology import attributes, reference, walk
from .native_obround_bore_geometry import _trimmed_rims
from .native_obround_pocket_geometry import (
    _CurvedPocketJournal, _NEW_SUPPORT, _check_clearance, _check_stages,
    _geometry_fields, _new_surfaces,
)
from .native_patterned_cut_radius_rollback import frame
from .sw2fc import xt


def _close(a,b):
    return isclose(a,b,rel_tol=0,abs_tol=1e-12)


def _matches(stored, expected):
    if isinstance(expected,list):
        return dist(stored,expected)<1e-12
    return _close(stored,expected)


def _check_parent_faces(state, faces, center, diameter, height):
    """Confirm the capsule boundaries used to check clearance against both circles."""
    for level in (0,1):
        face = faces[40,35,level]
        surface = state[face["surface"]]
        require(surface.type==50 and surface["owner"]==face.index and surface["normal"]==[0,0,1]
                and _matches(surface["pvec"],[0,0,height*level]), "Unmeasured original Pad cap")
    sides = ((0.,-.005),(.020,0.),(.020,.005),(0.,0.),center)
    for number,(x,y) in enumerate(sides,1):
        face = faces[74,35,number]
        surface = state[face["surface"]]
        require(surface["owner"]==face.index and _matches(surface["pvec"],[x,y,height]),
                "Unmeasured original obround side or bore")
        if number in (1,3):
            require(surface.type==50 and _matches(surface["normal"],[0,1 if number==1 else -1,0]),
                    "Original straight wall orientation changed")
        else:
            require(surface.type==51 and _matches(surface["axis"],[0,0,-1])
                    and _close(surface["radius"],diameter/2 if number==5 else .005),
                    "Original semicircle or through-hole radius changed")


def _inspect(graph, delta, original_center, original_diameter, height, center, diameter, depth):
    journal = _CurvedPocketJournal(delta,graph)
    active, stock, empty, first = _check_stages(journal)
    earlier = (stock, empty, first)
    old_fields = _geometry_fields(stock)
    fields = _geometry_fields(active)
    require(len(old_fields)==29 and fields.keys()==old_fields.keys()|_NEW_SUPPORT and
            all(fields[key]==value for key,value in old_fields.items()),
            "The existing Pocket has an unverified parent geometry or earlier operation")
    expected = _new_surfaces(center,diameter,depth,height)
    nodes = {(n.type,n["node_id"]):n for n in active.values() if n.type in (31,50,51)}
    for key, wanted in expected.items():
        require(all(_matches(fields[key][k],v) for k,v in wanted.items()),
                "The saved Pocket diameter, center or blind extent differs from its native body")
    hole = fields.get((51,144),{})
    require(hole and dist(hole["pvec"],[*original_center,height])<1e-12 and
            _close(2*hole["radius"],original_diameter), "The original obround through-hole changed")
    faces = {}
    stamps = []
    for f in (n for n in active.values() if n.type==14):
        items = attributes(graph,f.index).get("FACE_ID_2001",[])
        require(len(items)==2 and len(items[0])>=5, "Missing persistent face identity in native Pocket")
        path = tuple(items[0])
        key = path[0],path[1],path[4]
        require(key not in faces and path[3]==0, "Duplicate native Pocket face identity")
        faces[key] = f
        if path[1]==44:
            stamps.append(path[2])
            require((path[0],path[4:]) in ((81,(1,0,0)),(83,(6,-1,0))) and
                    path[1]==44, "Unexpected circular Pocket face ancestry")
    expected_faces = {(40,35,0),(40,35,1),(81,44,1),(83,44,6)}|{(74,35,i) for i in range(1,6)}
    require(faces.keys()==expected_faces and len(set(stamps))==1, "Unknown original Pad or Pocket faces")
    _check_parent_faces(active,faces,original_center,original_diameter,height)
    wall,floor,top = (faces[k] for k in ((83,44,6),(81,44,1),(40,35,1)))
    require(wall["node_id"]==204 and floor["node_id"]==209 and
            wall["surface"]==nodes[51,217].index and floor["surface"]==nodes[50,219].index,
            "The circular pocket wall and floor must own the expected native surfaces")
    owners = {}
    for f in (n for n in active.values() if n.type==14):
        for loop in walk(graph,f["loop"],"next"):
            for fin in walk(graph,active[loop]["fin"],"forward"):
                owners.setdefault(active[fin]["edge"],set()).add(f.index)
    rings = []
    for curve_id,second in ((220,top),(221,floor)):
        n = nodes[31,curve_id]
        edge = active[n["owner"]]
        require(edge.type==16 and edge["curve"]==n.index and edge["node_id"] in (198,201) and
                owners[edge.index]=={second.index,wall.index} and n["normal"]==[0,0,1]
                and n["x_axis"]==[1,0,0],
                "The original blind Pocket rim no longer bounds its wall and cap")
        rings.append(graph.nodes[n.index])
    trims = _trimmed_rims(graph,rings,diameter)
    mutable = {nodes[k].index for k in _NEW_SUPPORT}|{n.identity.target for n,_,_ in trims}
    require(all(not mutable.intersection(s) for s in earlier),
            "The requested surfaces have independent earlier native owners")
    return nodes,trims


def edit_partition(partition, *, original_center_m, original_diameter_m, original_pad_m,
                   old_center_m, old_diameter_m, old_depth_m, new_center_m, new_diameter_m, new_depth_m):
    """Preserve all existing native identity, rollback and geometry outside the blind Pocket."""
    original = tuple(original_center_m)
    before, after = tuple(old_center_m), tuple(new_center_m)
    h = original_pad_m
    for xy,d,z in ((before,old_diameter_m,old_depth_m),(after,new_diameter_m,new_depth_m)):
        _check_clearance(original,original_diameter_m,h,xy,d,z)
    graph,tail,delta = _decoded(partition)
    nodes,trims = _inspect(graph,delta,original,original_diameter_m,h,before,old_diameter_m,old_depth_m)
    moved = dist(before,after)>1e-15
    resized = not isclose(old_diameter_m,new_diameter_m,rel_tol=0,abs_tol=1e-15)
    deepened = not isclose(old_depth_m,new_depth_m,rel_tol=0,abs_tol=1e-15)
    if not (moved or resized or deepened):
        return partition
    target = _new_surfaces(after,new_diameter_m,new_depth_m,h)
    for key,changes in target.items():
        node = graph.nodes[nodes[key].index]
        for field,value in changes.items():
            prior = graph.value(node,field)
            if field in ("centre","pvec"):
                value = [*(value[:2] if moved else prior[:2]),value[2] if deepened else prior[2]]
            elif (field=="radius" and not resized) or (field=="axis" and not deepened):
                continue
            graph.set_value(node,field,value)
    for trim,_,axis in trims:
        ring = graph.nodes[reference(graph,trim.identity.target,"basis_curve")]
        xyz = graph.value(ring,"centre")
        radius = graph.value(ring,"radius")
        for f in ("point_1","point_2"):
            graph.set_value(trim,f,[c+a*radius for c,a in zip(xyz,axis,strict=True)])
    result = frame(graph.encode(xt))+tail
    check,new_tail,raw = _decoded(result)
    require(tail==new_tail and raw==delta, "The existing curved Pocket rollback changed")
    _inspect(check,raw,original,original_diameter_m,h,after,new_diameter_m,new_depth_m)
    return result

