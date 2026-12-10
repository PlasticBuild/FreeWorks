# SPDX-License-Identifier: LGPL-2.1-or-later
"""Move the stock end cap and all of its attached circular cut copies through native rollback."""
from math import cos, dist, isfinite, sin

from .native_body_position import require
from .native_corner_pattern_pitch_geometry import _decoded
from .native_obround_pattern_depth import _BASIC_DEPTH, _DEPTH_LAYOUTS, _change, _pockets
from .native_obround_pattern_diameter import _BASE_RADIUS, _DIAMETER_LAYOUTS, _parent_bore, _resize
from .native_obround_pad_geometry import _sweep_magnitude
from .native_obround_pattern_geometry import _rewrite_measured_pitch, _surface_group
from .native_obround_pocket_geometry import _CurvedPocketJournal, _field_bytes, _geometry_fields
from .native_obround_pocket_parent_height import _original_changes
from .native_patterned_cut_radius_rollback import frame
from .sw2fc import xt


# Pairs from the true height-only native edits and restored originals on both sketches.
_HEIGHT_LAYOUTS = {
    ("fac216cea5c5916068243d9a8c1ed1df3dc44562e8bd11069434d3aa41c8af9f",
     "ccefc31da1f87697cbed9b1f491a52cb42c5516f47115f16b42c01e559864027"),
    ("66bd8953dd1475c229c0945bfc96507924a6a378b08b3b5a57b9cf47bd27c3ea",
     "c25649646bb35e20c957c07a39c73806addb2a3827c16b4dbd0207ebdc5eaf0f"),
    ("60c095a48ea733ac0c920fca6d69f4f46daf0273ed36e0dacf16f1c52390a1f8",
     "82af8903b7abcff77c64ad0d50d03c24074c4499254bc6494fabbeaa229b3a7d"),
    ("b541eb018ab3a68232bf9c10651b90e01ab7a2d98348e1c5924e3d17e4e0c7a5",
     "2e3bdbe9bfac265c2236eaf62caab6a50098c930f6dd1c2773757f98a94e298f"),
    ("b52cd1a00b1716eae2a91282fc33d353239a0254f980825e164fb30b9c4b606c",
     "f0c657906897e6298bfc9c9609fbd8778fd6ac44c0db0036d5e21c6a419465db"),
    ("fb1dc0c1e5bcc87a34eca91e5b3352f3cecec0ed959fe235a571ba2b4d75e983",
     "eab7af4650580967069ecdba41852c5860ed05e7eb993f84a06e6a99174bc618"),
    ("2ef62119098ad92fe18cdf86c9b605c5d36c9eb709ea90e4fa6446a99fdffdec",
     "d5890eba90c451de8367355f80be7178d241f9f52c7ee61b36201d682b7c75a5"),
    ("889beef4592d4b30f919c99f579bca41e7f0906d94939b84fb5ab0fc8026c8e2",
     "6952f47f9657e83f4fcfddc15db62b45de9e4f553d3edd4a63901255fe5ff305"),
}


def _end_z(before, after, depth, current):
    if abs(current) < 1e-12:
        return current
    if abs(current - before) < 1e-12:
        return after
    require(abs(current - (before-depth)) < 1e-12, "Unexpected native Z on an obround cut or cap")
    return after-depth


def _finite_endpoints(active, trim, height, new_height, depth):
    basis = active[trim["basis_curve"]]
    use = active[basis["geometric_owner"]]
    require(use.type == 141 and use["owner"] == trim.index and use["shared_geometry"] == basis.index,
            "The finite edge no longer owns its original basis curve")
    require(basis.type in (30,31), "Unmeasured finite edge in the curved pattern")
    start, stop = trim["parm_1"],trim["parm_2"]
    vertical = basis.type == 30 and abs(basis["direction"][2]) > .5
    updates = {}
    if vertical:
        require(start == 0 and stop == height * _sweep_magnitude(height), "Unknown native vertical seam extent")
        updates["parm_2"] = new_height * _sweep_magnitude(new_height)
    for field, t in (("point_1",start),("point_2",stop)):
        point = trim[field]
        if basis.type == 30:
            predicted = [p + t*d for p,d in zip(basis["pvec"],basis["direction"])]
        else:
            x, normal = basis["x_axis"],basis["normal"]
            y = (normal[1]*x[2]-normal[2]*x[1],normal[2]*x[0]-normal[0]*x[2],normal[0]*x[1]-normal[1]*x[0])
            predicted = [c+basis["radius"]*(cos(t)*u+sin(t)*v) for c,u,v in zip(basis["centre"],x,y)]
        require(dist(predicted,point) < 1e-12, "A finite obround endpoint lies off its stored basis")
        z = _end_z(height,new_height,depth,point[2])
        if vertical and field == "point_2":
            require(point[2] == predicted[2] and basis["pvec"][2] == height
                    and basis["direction"][2] == -_sweep_magnitude(height),
                    "Unknown finite bottom endpoint on an original obround seam")
            z = new_height - updates["parm_2"] * _sweep_magnitude(new_height)
        updates[field] = [*point[:2],z]
    return updates


def _shift_height(partition, before, after, depth):
    graph, tail, raw = _decoded(partition)
    groups, source_height = _pockets(graph)
    require(abs(before-source_height) < 1e-12 and all(isfinite(v) and v > depth > 0 for v in (before,after)),
            "Keep the circular cuts blind and supply the original obround Pad height")
    count = 5 if len(groups) == 2 else 6
    journal = _CurvedPocketJournal(raw,graph,count)
    marks = list(journal.replay())
    active, stock = marks[0], marks[-3]
    expected = [(15,22),(11,18),(9,16),(7,14),(0,0),(0,0)][6-count:]
    require([(sum(n.type == 14 for n in s.values()), sum(n.type == 16 for n in s.values())) for s in marks] == expected,
            "Unexpected feature ancestry in the curved patterned Pad")
    stock_fields = _geometry_fields(stock)
    require(len(stock_fields) == 29, "Unexpected support geometry on the original Pad")
    changes = _original_changes(stock,before,after)
    interfaces = {}
    for (copied, mirrored), faces in groups.items():
        for index in _surface_group(graph,faces):
            node = active[index]
            key = node.type, node["node_id"]
            field = "centre" if node.type == 31 else "pvec"
            interfaces[key] = 52 if mirrored else 51 if copied else 44
            changes[key,field] = [*node[field][:2],_end_z(before,after,depth,node[field][2])]
    for i,mark in enumerate(marks):
        owner = (52,51,44,35,0,0)[6-count+i]
        geometry = _geometry_fields(mark)
        wanted = set(stock_fields) if owner else set()
        wanted.update(k for k, maker in interfaces.items() if maker <= owner)
        require(set(geometry) == wanted and all(geometry[k] == stock_fields[k] for k in stock_fields if owner),
                "The original obround topology or support fields differ across rollback")
    cache = [n for n in active.values() if n.type == 133]
    require(len(cache) in (0,expected[0][1])
            and all(not any(n.type in (133,141) for n in mark.values()) for mark in marks[1:]),
            "Unqualified historical finite-edge cache on the obround pattern")
    for trim in cache:
        for field, value in _finite_endpoints(active,trim,before,after,depth).items():
            graph.set_value(graph.nodes[trim.index],field,value)
    for n in active.values():
        if n.type in (29,30,31,50,51):
            key = n.type,n["node_id"]
            for field in n.f:
                if (key,field) in changes:
                    graph.set_value(graph.nodes[n.index],field,changes[key,field])
    delta = bytearray(raw)
    for (node,field),(start,end) in journal.geometry_spans.items():
        key = (node.type,node["node_id"]),field
        if key in changes:
            require(raw[start:end] == _field_bytes(node[field]), "Unexpected stored geometry in the Pad rollback")
            delta[start:end] = _field_bytes(changes[key])
    return frame(graph.encode(xt)) + (tail if delta == raw else frame(bytes(delta)))


def rewrite_stock(partition, *, before_height_mm, after_height_mm, before_pitch_mm, after_pitch_mm,
                  before_depth_mm, after_depth_mm, before_diameter_mm, after_diameter_mm,
                  before_radius_m, after_radius_m, config=None):
    """Edit the original obround Pad under the blind seed, its linear copy and optional Mirror."""
    graph, _, _ = _decoded(partition)
    bore, diameter = _parent_bore(graph)
    originals = {(.01, 0., .003062500000000001): 10.75, (.01275, -.0008125, .0024375): 7.25}
    standard = originals.get((*bore, diameter/2))
    require(standard is not None, "The obround stock contains a different original through-hole")
    _, height = _pockets(graph)
    require(abs(before_height_mm/1000-height) < 1e-12 and 0 < before_depth_mm < before_height_mm
            and 0 < after_depth_mm < after_height_mm,
            "Provide the saved obround Pad height and keep each cut blind")
    # Normalize only the measured supports so all other geometry, history and identities
    # still participate in the complete partition admission check.
    base = _resize(partition,before_pitch_mm,before_depth_mm,before_diameter_mm,2.5,before_radius_m,_BASE_RADIUS)
    if before_depth_mm != _BASIC_DEPTH:
        base = _change(base,before_pitch_mm,before_depth_mm,_BASIC_DEPTH)
    if before_height_mm != standard:
        base = _shift_height(base,before_height_mm/1000,standard/1000,_BASIC_DEPTH/1000)
    pitched = _rewrite_measured_pitch(base,before_pitch_mm,after_pitch_mm,
                                      _HEIGHT_LAYOUTS | _DEPTH_LAYOUTS | _DIAMETER_LAYOUTS, config=config)
    if (before_height_mm,before_pitch_mm,before_depth_mm,before_diameter_mm,before_radius_m) == (
            after_height_mm,after_pitch_mm,after_depth_mm,after_diameter_mm,after_radius_m):
        return partition
    if after_height_mm != standard:
        pitched = _shift_height(pitched,standard/1000,after_height_mm/1000,_BASIC_DEPTH/1000)
    if after_depth_mm != _BASIC_DEPTH:
        pitched = _change(pitched,after_pitch_mm,_BASIC_DEPTH,after_depth_mm)
    return _resize(pitched,after_pitch_mm,after_depth_mm,2.5,after_diameter_mm,_BASE_RADIUS,after_radius_m)
