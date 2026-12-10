# SPDX-License-Identifier: LGPL-2.1-or-later
"""Resize a circular blind Pocket and its finite Pattern/Mirror copies through native rollback."""
from itertools import combinations
from math import dist

from .native_body_position import require
from .native_corner_pattern_pitch_geometry import _decoded
from .native_full_revolve_topology import attributes, reference
from .native_obround_bore_geometry import _trimmed_rims
from .native_obround_pattern_depth import _DEPTH_LAYOUTS, _from_measured, _pockets
from .native_obround_pattern_geometry import _surface_group
from .native_obround_pocket_geometry import _CurvedPocketJournal, _check_clearance, _field_bytes
from .native_patterned_cut_radius_rollback import frame
from .sw2fc import xt


# Euclidean radius of the original native sketch's saved centre and rim, in metres.
_BASE_RADIUS = dist((.003,.002125),(.004195380944953794,.002490464630903422))
_DIAMETER_LAYOUTS = {
    ("480fdcee58b2ea1a5c48703206f75be93fe55ba138aa5e7b900788edc75b3ada",
     "14ea2cc46d0da81fdc790ffc1f2be5f33a63c22d39cd411e64d005b4b07979a2"),
    ("29b6c29c2fb221d48824f3f55b9b7bda6183ff7b92fbec1539e43e91ba3c7985",
     "0f5a542ed7cd1babf54f2c8b924d9bbc86a2682e5db795abc1647bc3711b556f"),
    ("dfe1536cc53958c80b7ed9e289cfaf6d209fb9482407c73eca998c49d55d2666",
     "2cd42871b5d295c4835413dc66de8619bc97b4cde800436b16be4846d8a99cea"),
    ("1c823ee9ca6e5c29196ae74f5ef2fbf303cc54dc244a967fe499d29823a287d3",
     "b76dc0404af282a6fff9a317b94efd639894c9db977fd3627425fb4c6d6e6476"),
    ("8a1d47b954ac57ea5199292388578a3fea93e9d22fe4a69ac57bd67465f18b68",
     "e121e5549cafe8fa9fc4c58f391752bd0ceeb1ba7a4a404a58102ca8c6adec79"),
    ("5a1b3c684db65f748f5e180663bc75527294e9d4967aa78604f16f855ae7a474",
     "0a169a2cc2b4898a0c731596d70e4c36d2f6047287b01adc75d7e0bacbf0f2ac"),
    ("78d9fb4568a12ccd3377211d0a2ab81b4a0d3abd49ddc67d68fc23380ec2ec6a",
     "aca4d6bb47a27f5c172d1c45064349d0e3aaa893fe6c17ee1b24dc09fadbe2bc"),
    ("9bf9af1b0e99c36e3257cbb0b50f6719e9004fd5211f6dfb585e9ad01fec3d34",
     "72d6106fb869cfc7537d8f599132464a33e7ceb2afc221972346651cf950f304"),
}


def _parent_bore(graph):
    holes = []
    for index, face in graph.nodes.items():
        if face.kind == 14:
            path = attributes(graph,index)["FACE_ID_2001"][0]
            if path[:2] == [74,35] and path[3:] == [0,5]:
                holes.append(graph.nodes[reference(graph,index,"surface")])
    require(len(holes) == 1 and holes[0].kind == 51, "Missing original obround through-hole")
    return graph.value(holes[0],"pvec")[:2], 2 * graph.value(holes[0],"radius")


def _resize(partition, pitch, depth, before, after, before_radius, wanted):
    require(abs(before_radius-before/2000) < 1e-12 and abs(wanted-after/2000) < 1e-12,
            "The driving diameter disagrees with its original or new sketch circle")
    graph, tail, raw = _decoded(partition)
    groups, height = _pockets(graph)
    bore, bore_diameter = _parent_bore(graph)
    count = 6 if len(groups) == 4 else 5
    journal = _CurvedPocketJournal(raw,graph,count)
    marks = list(journal.replay())
    cylinders = {}
    circles = []
    centers = []
    exact_radii = set()
    for (copied, mirrored), group in groups.items():
        center = (.003 + (pitch/1000 if copied else 0), -.002125 if mirrored else .002125)
        centers.append(center)
        for d in (before, after):
            _check_clearance(bore,bore_diameter,height,center,d/1000,depth/1000)
        rings = []
        for index in _surface_group(graph,group):
            node = graph.nodes[index]
            pos = graph.value(node, "centre" if node.kind == 31 else "pvec")
            require(dist(center,pos[:2]) < 1e-12, "The native circular cuts no longer follow the pattern")
            if node.kind == 50:
                require(abs(pos[2] - (height-depth/1000)) < 1e-12, "The seed depth differs from its floor")
                continue
            radius = graph.value(node, "radius")
            require(radius == before_radius, "The saved Pocket support differs from its sketch circle")
            exact_radii.add(radius)
            cylinders[index] = 52 if mirrored else 51 if copied else 44
            if node.kind == 31:
                rings.append(node)
        for trim, xyz, axis in _trimmed_rims(graph,rings,before/1000):
            require(all(trim.identity.target not in m for m in marks[1:]),
                    "Unexpected persisted finite trim in an earlier patterned Pocket state")
            circles.append((trim, xyz, axis))
    require(len(exact_radii) == 1 and all(dist(a,b) > max(before,after)/1000 + 1e-10
            for a,b in combinations(centers,2)), "The original or requested circular instances overlap or disagree")
    for i, mark in enumerate(marks):
        owner = (52,51,44,35,0,0)[6-count+i]
        for idx,maker in cylinders.items():
            require((idx in mark) == (owner >= maker)
                    and (idx not in mark or mark[idx]["radius"] in exact_radii),
                    "The patterned radius has a different earlier owner or value")
    if wanted == before_radius:
        return partition
    for idx in cylinders:
        graph.set_value(graph.nodes[idx],"radius",wanted)
    for trim, xyz, axis in circles:
        point = [c + a*wanted for c,a in zip(xyz,axis,strict=True)]
        for field in ("point_1","point_2"):
            graph.set_value(trim,field,point)
    delta = bytearray(raw)
    for (node,field),(start,end) in journal.geometry_spans.items():
        if node.index in cylinders and field == "radius":
            require(node[field] in exact_radii and raw[start:end] == _field_bytes(node[field]),
                    "The stored earlier Pocket radius is inconsistent")
            delta[start:end] = _field_bytes(wanted)
    return frame(graph.encode(xt)) + (tail if raw == delta else frame(bytes(delta)))


def rewrite_pocket(partition, *, before_pitch_mm, after_pitch_mm, before_depth_mm, after_depth_mm,
                   before_diameter_mm, after_diameter_mm, before_radius_m, after_radius_m):
    """Edit the seed diameter, blind depth and linear spacing as jointly supported by the original layout."""
    base = _resize(partition,before_pitch_mm,before_depth_mm,before_diameter_mm,2.5,before_radius_m,_BASE_RADIUS)
    part = _from_measured(base,before_pitch_mm,after_pitch_mm,before_depth_mm,after_depth_mm,
                          _DIAMETER_LAYOUTS | _DEPTH_LAYOUTS)
    if (before_pitch_mm,before_depth_mm,before_diameter_mm,before_radius_m) == (
            after_pitch_mm,after_depth_mm,after_diameter_mm,after_radius_m):
        return partition
    return _resize(part,after_pitch_mm,after_depth_mm,2.5,after_diameter_mm,_BASE_RADIUS,after_radius_m)
