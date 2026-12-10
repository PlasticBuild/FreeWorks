# SPDX-License-Identifier: LGPL-2.1-or-later
"""Move and resize the original obround bore beneath its existing circular Pocket."""
from math import dist, isclose

from .native_body_position import require
from .native_corner_pattern_pitch_geometry import _decoded
from .native_full_revolve_topology import attributes
from .native_obround_bore_geometry import _trimmed_rims
from .native_obround_hole_position import inside_straight_sides
from .native_obround_pocket_edit_geometry import _inspect
from .native_obround_pocket_geometry import _CurvedPocketJournal, _check_clearance, _check_stages, _field_bytes
from .native_patterned_cut_radius_rollback import frame
from .sw2fc import xt


_ORIGINAL_BORE = {(51,144):("pvec",131), (31,147):("centre",125), (31,148):("centre",128)}


def _bore_owners(graph, state, center, diameter, height):
    owned = {(n.type,n["node_id"]):n for n in state.values() if n.type in (31,51)}
    selected = {}
    for key,(field,owner_id) in _ORIGINAL_BORE.items():
        node = owned.get(key)
        require(node is not None, "Missing original curved Pad through-hole")
        owner = state[node["owner"]]
        require(owner["node_id"]==owner_id and abs(node["radius"]-diameter/2)<1e-12 and
                dist(node[field],[*center,0 if key==(31,147) else height])<1e-12,
                "The stored through-hole support differs from the original Pad and sketch")
        if key[0]==51:
            identity = attributes(graph,owner.index).get("FACE_ID_2001",[])
            require(len(identity)==2 and identity[0][:2]==[74,35] and identity[0][3:]==[0,5]
                    and owner.type==14 and owner["surface"]==node.index and node["axis"][2]<0,
                    "The through-hole is not the original fifth sketch segment's face")
        else:
            require(owner.type==16 and owner["curve"]==node.index and node["normal"]==[0,0,1]
                    and node["x_axis"]==[1,0,0],
                    "The stored through-hole circle no longer owns its original finite edge")
        selected[key] = node
    return selected


def edit_original_bore(partition, *, old_center_m, old_diameter_m, new_center_m, new_diameter_m,
                       original_pad_m, pocket_center_m, pocket_diameter_m, pocket_depth_m):
    """Edit the three owned bore supports in both the final body and the saved original Pad."""
    before, after = tuple(old_center_m), tuple(new_center_m)
    cut = tuple(pocket_center_m)
    for center, diameter in ((before,old_diameter_m),(after,new_diameter_m)):
        inside_straight_sides(center,diameter)
        _check_clearance(center,diameter,original_pad_m,cut,pocket_diameter_m,pocket_depth_m)
    graph,_,raw = _decoded(partition)
    _inspect(graph,raw,before,old_diameter_m,original_pad_m,cut,pocket_diameter_m,pocket_depth_m)
    images = _CurvedPocketJournal(raw,graph)
    active, stock, _, _ = _check_stages(images)
    nodes = _bore_owners(graph,active,before,old_diameter_m,original_pad_m)
    prior = _bore_owners(graph,stock,before,old_diameter_m,original_pad_m)
    require(all(nodes[k].index==prior[k].index for k in nodes), "The original through-hole changed native identity")
    moved = dist(before,after)>1e-15
    resized = not isclose(old_diameter_m,new_diameter_m,rel_tol=0,abs_tol=1e-15)
    if not (moved or resized):
        return partition
    trims = _trimmed_rims(graph,[graph.nodes[nodes[31,i].index] for i in (147,148)],old_diameter_m)
    require(not trims, "Editing a finite-trimmed through-hole beneath an existing Pocket needs another native control")
    values = {}
    for key,(field,_) in _ORIGINAL_BORE.items():
        node = nodes[key]
        if moved:
            values[key,field] = [*after,node[field][2]]
        if resized:
            values[key,"radius"] = new_diameter_m/2
    for (key,field),value in values.items():
        graph.set_value(graph.nodes[nodes[key].index],field,value)
    updated = bytearray(raw)
    for (node,field),(start,end) in images.geometry_spans.items():
        key = node.type,node["node_id"]
        if (key,field) in values:
            require(raw[start:end]==_field_bytes(node[field]), "Unexpected historical through-hole encoding")
            updated[start:end] = _field_bytes(values[key,field])
    result = frame(graph.encode(xt))+frame(updated)
    saved,_,delta = _decoded(result)
    _inspect(saved,delta,after,new_diameter_m,original_pad_m,cut,pocket_diameter_m,pocket_depth_m)
    current, original, _, _ = _check_stages(_CurvedPocketJournal(delta,saved))
    _bore_owners(saved,current,after,new_diameter_m,original_pad_m)
    _bore_owners(saved,original,after,new_diameter_m,original_pad_m)
    return result

