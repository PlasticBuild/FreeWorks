# SPDX-License-Identifier: LGPL-2.1-or-later
"""Move a camera plate's blind end without recreating its original hole and rim entities."""
from collections import Counter
from hashlib import sha256
from json import dumps
from math import dist, isfinite

from .native_body_position import codecs, require
from .native_blind_pad_trims import move_edge_trims
from .native_corner_pocket_journal import Journal
from .native_cylinder_2022_parasolid import split_partition
from .native_full_revolve_topology import attributes
from .native_patterned_cut_radius_rollback import frame
from .sw2fc import xt


def _face_loops(state, surface):
    face = state[surface["owner"]]
    require(face.type == 14 and face["surface"] == surface.index, "Unbound native camera face")
    loops = []
    loop_id = face["loop"]
    while loop_id and len(loops) < 5:
        loop = state[loop_id]
        require(loop.type == 15 and loop["face"] == face.index, "Unexpected camera face boundary")
        first = current = loop["fin"]
        edges = []
        while True:
            fin = state[current]
            edge = state[fin["edge"]]
            other = state[fin["other"]]
            vertex = state[fin["vertex"]]["node_id"] if fin["vertex"] else 0
            require(fin.type == 17 and fin["loop"] == loop_id and edge.type == 16 and
                    other["other"] == current and other["edge"] == fin["edge"] and
                    state[fin["forward"]]["backward"] == current and len(edges) < 4,
                    "Incorrect rectangular or circular trim on a camera face")
            edges.append((edge["node_id"], vertex, fin["sense"]))
            current = fin["forward"]
            if current == first:
                break
        require(len(edges) in (1,4), "Unknown finite camera face loop")
        canonical = min(edges[i:]+edges[:i] for i in range(len(edges)))
        loops.append((loop["node_id"], canonical))
        loop_id = loop["next"]
    require(not loop_id, "Unexpected additional camera face boundary")
    return face, sorted(loops)


def _source_profiles(sketch):
    width, height, dx, dy, offset, diameter = sketch["native_camera_board"]
    require(all(isfinite(x) and x>0 for x in (width,height,dx,dy,offset,diameter)) and
            width-dx>diameter and 2*offset>diameter and height-offset-dy>diameter/2 and
            min(dx,dy)>diameter, "Camera contours overlap or leave their outside profile")
    corners = [(0., 0.), (width, 0.), (0., -height), (width, -height)]
    holes = [(x, z) for x in ((width-dx)/2, (width+dx)/2)
            for z in (offset-height, offset+dy-height)]
    return ([(x/1000,z/1000) for x,z in corners],
            [(x/1000,z/1000) for x,z in holes], diameter/2000)


def _normalized_source(graph, state, sketch, old):
    corners, holes, radius = _source_profiles(sketch)
    records = []
    tops, frames = [], []
    for n in state.values():
        if n.type not in (29,30,31,50,51):
            continue
        point = "centre" if n.type == 31 else "pvec"
        x, y, z = n[point]
        require(y == 0. or y == old, "Camera support lies outside both extrusion ends")
        options = holes if n.type in (31,51) else corners
        roles = [i for i, xy in enumerate(options) if dist(xy,(x,z)) < 1e-12]
        require(len(roles) == 1, "Camera sketch and saved support locations disagree")
        if n.type in (31,51):
            require(abs(n["radius"]-radius)<1e-13, "Camera sketch and saved hole diameters disagree")
        owner = state[n["owner"]]
        backref = {29:"point", 30:"curve", 31:"curve", 50:"surface", 51:"surface"}[n.type]
        require(owner[backref] == n.index, "Unbound camera edge, point or surface")
        extra = []
        if n.type in (50,51):
            face, loops = _face_loops(state,n)
            producer, revision = attributes(graph, face.index)["FACE_ID_2001"]
            require(5 <= len(producer) <= 6 and producer[1] == 69 and len(revision) == 2,
                    "Unknown camera face identity")
            extra = [face["sense"], producer[:2]+producer[3:], loops]
        vectors = []
        for key in ("direction", "normal", "axis", "x_axis"):
            if key in n.f:
                vector = [0. if v==0 else v for v in n[key]]
                axial = ((n.type == 30 and key == "direction" and vector[1]) or
                         (n.type == 50 and key == "normal" and not vector[1]) or
                         (n.type == 51 and key == "axis"))
                if axial:
                    unit = old*(1./old)
                    require(any(vector) and all(abs(v) in (0.,unit) for v in vector),
                            "Invalid camera extrusion direction or wall frame")
                    vector = [v/unit for v in vector]
                    frames.append((n.index,key,n[key],vector))
                vectors.append((key, vector))
        records.append((n.type,n["node_id"],owner["node_id"],roles[0],y==old,vectors,extra))
        if y == old:
            tops.append((n.index,point,(x,z)))
    return sha256(dumps(sorted(records),separators=(",",":")).encode()).hexdigest(), tops, frames


_BINDING = "23489dbc92d0a91ba80636abc244abf51c776959afa17a8d5ad5588b29a587b1"


def rewrite_length(partition, sketch, old, new):
    """Set the stored blind end from its original model-space values in metres."""
    require(all(isfinite(x) and x>0 for x in (old,new)), "Camera-board Pad must have positive thickness")
    base, tail = split_partition(partition)
    delta, end = split_partition(tail)
    graph = codecs()[1]["decode"](xt,base)
    require(not end and graph.schema_name in ("SCH_3000310_30000_13006","SCH_3501256_35102_13006")
            and graph.encode(xt)==base, "Unknown native schema on the camera board")
    states = list(Journal(delta,graph.schema_name,graph,expected_marks=3).replay())
    counts = Counter(n.type for n in states[0].values())
    require(not set(counts) - {12,13,14,15,16,17,18,19,29,30,31,50,51,70,74,79,80,81,82,83,98,101,133,141}
            and [counts[t] for t in (12,14,15,16,17,18,29,30,31,50,51)] == [1,10,22,20,40,8,8,12,8,6,4]
            and all(all(n.type in (79,80,101) for n in state.values()) for state in states[1:]),
            "Unknown body, edge cache or rollback geometry on the camera board")
    signature, tops, frames = _normalized_source(graph, states[0], sketch, old)
    require(signature == _BINDING, "Foreign geometry, ownership or edge/face topology on the camera board")
    move_edge_trims(graph, states[0], axis=1, before=old, after=new)
    if old == new:
        return partition
    for index, field, (x,z) in tops:
        graph.set_value(graph.nodes[index],field,[x,new,z])
    unit = new*(1./new)
    for index, field, original, vector in frames:
        value = [old_value if not v else v*unit for old_value,v in zip(original,vector)]
        if value != original:
            graph.set_value(graph.nodes[index],field,value)
    return frame(graph.encode(xt))+tail


def resize_holes(partition, sketch, depth, holes, *, centers=None):
    """Carry the four original wall and rim identities to their edited sketch circles."""
    base, tail = split_partition(partition)
    delta, end = split_partition(tail)
    graph = codecs()[1]["decode"](xt,base)
    require(not end and len(holes)==4, "Invalid saved camera topology or hole sketch")
    state = next(iter(Journal(delta,graph.schema_name,graph,expected_marks=3).replay()))
    signature, _, _ = _normalized_source(graph,state,sketch,depth)
    require(signature==_BINDING, "Foreign camera board or ownership while resizing holes")
    seen = Counter()
    circles = {}
    for n in state.values():
        if n.type not in (31,51):
            continue
        point = n["centre"] if n.type==31 else n["pvec"]
        index, = [i for i,(center,_,_) in enumerate(holes) if dist((point[0],point[2]),center)<1e-12]
        _,old,new = holes[index]
        require(abs(n["radius"]-old)<1e-17 and new>0,
                "Original camera hole surface and sketch boundary do not match")
        seen[index,n.type] += 1
        target = list(point)
        if centers is not None:
            source, _, _ = holes[index]
            for axis, dimension in ((0, 0), (2, 1)):
                if source[dimension] != centers[index][dimension]:
                    target[axis] = centers[index][dimension]
            graph.set_value(graph.nodes[n.index], "centre" if n.type == 31 else "pvec", target)
        if n.type==31:
            circles[n.index] = (target,new)
        graph.set_value(graph.nodes[n.index],"radius",new)
    require(seen==Counter({(i,t):count for i in range(4) for t,count in ((31,2),(51,1))}),
            "Missing camera hole wall or circular rim")
    # The Pad validation already checked the complete link, owner, finite parameter and
    # endpoint against its old basis. Change only the two stored seam witnesses on each rim.
    for trim in state.values():
        if trim.type!=133 or trim["basis_curve"] not in circles:
            continue
        curve = state[trim["basis_curve"]]
        center, radius = circles[curve.index]
        seam = [a+radius*b for a,b in zip(center,curve["x_axis"])]
        for field in ("point_1","point_2"):
            graph.set_value(graph.nodes[trim.index],field,seam)
    return frame(graph.encode(xt))+tail
