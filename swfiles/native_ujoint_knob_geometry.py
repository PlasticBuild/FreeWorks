# SPDX-License-Identifier: LGPL-2.1-or-later
"""Retarget the measured partial-turn crank knob's native geometry."""

from collections import Counter, defaultdict
from math import cos, isclose, isfinite, radians, sin
from struct import unpack_from

from . import native_full_revolve_topology as topology
from . import native_partial_revolve_geometry as packed
from .native_patterned_cut_radius_geometry import reader, xt


PARTITION = "Contents/Config-23-Partition"
PRIMARY_BYTES = 8974
ROLLBACK_BYTES = 1348
NATIVE_TRIMMED_PRIMARY_BYTES = 11798
NATIVE_TRIMMED_ROLLBACK_BYTES = 1620
START, END = topology.START, topology.END
SIDE = {role: (74, role) for role in range(2, 8)}
RINGS = {topology.edge_role(SIDE[left], SIDE[right]) for left, right in zip(range(2, 7), range(3, 8))}
AXIS = topology.edge_role(START, END)
PROFILE = {topology.edge_role(cap, side) for cap in (START, END) for side in SIDE.values()}
EDGE_ROLES = RINGS | PROFILE | {AXIS}
SURFACES = {SIDE[2]: 50, SIDE[3]: 54, SIDE[4]: 54, SIDE[5]: 50, SIDE[6]: 51, SIDE[7]: 50, START: 50, END: 50}
TOLERANCE = 1e-11
RING_PROFILE_MM = ((22.225, 11.1125), (12.7, 11.1125), (6.35, 4.7625), (6.35, 2.286), (0., 2.286))


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _rotate(vector, delta):
    x, y, z = vector
    c, s = cos(delta), sin(delta)
    return [c*x+s*z, y, -s*x+c*z]


def _on_meridian(vector, angle):
    x, _, z = _rotate(vector, -angle)
    return x >= -TOLERANCE and abs(z) <= TOLERANCE


def _same(left, right):
    return all(isclose(x, y, rel_tol=0, abs_tol=TOLERANCE) for x,y in zip(left,right,strict=True))


def _edges(graph, faces, ref, val):
    edges, endings = {}, defaultdict(list)
    for identity, face in faces.items():
        loop = ref(identity,"loop")
        _require(ref(loop,"face") == identity and ref(loop,"next") == 0,"Unexpected knob face loop")
        fins = list(topology.walk(graph,ref(loop,"fin"),"forward"))
        for previous, fin in zip(fins[-1:]+fins[:-1],fins,strict=True):
            edge = ref(fin,"edge")
            peer = ref(fin,"other")
            other = faces[ref(ref(peer,"loop"),"face")]
            role = topology.edge_role(face,other)
            start, end = ref(previous,"vertex"), ref(fin,"vertex")
            _require(ref(fin,"loop")==loop and ref(fin,"backward")==previous and ref(peer,"other")==fin
                     and ref(peer,"edge")==edge and start and end and start!=end,
                     "Wrong native knob fin, vertex or loop owner")
            prior = edges.setdefault(role,edge)
            _require(prior==edge,"Ambiguous knob edge owners")
            endings[role].append((start,end,val(fin,"sense")))
    _require(set(edges)==EDGE_ROLES and len(set(edges.values()))==18,"Unexpected knob edge roles")
    for a,b in endings.values():
        _require(a[:2]==b[1::-1] and {a[2],b[2]}=={"+","-"},"Inconsistent knob edge incidence")
    return edges,endings


def _face_bindings(graph, ref, val):
    face_roles, surfaces = {}, {}
    provenance = set()
    for identity,node in graph.nodes.items():
        if node.kind!=14:
            continue
        producer, revision = topology.attributes(graph,identity)["FACE_ID_2001"]
        kind, owner, owner_stamp, subowner, selector, *indirect = producer
        role = kind,selector
        provenance.add((owner,owner_stamp,subowner))
        _require(owner==6 and subowner==0 and role in SURFACES and role not in surfaces
                 and (indirect==[-1] if kind==40 else not indirect)
                 and len(revision)==2 and revision[1]==1,
                 "Wrong knob face producer identity")
        surface = ref(identity,"surface")
        _require(graph.nodes[surface].kind == SURFACES[role] and ref(surface,"owner")==identity,
                 "Wrong knob analytic surface owner")
        face_roles[identity] = role
        surfaces[role] = surface
    _require(len(provenance)==1 and set(surfaces)==set(SURFACES),"Incomplete knob face provenance")
    body = topology.attributes(graph,2)
    _require(body["LAST_BODY_MODIFYING_FEATURE_ID"]==[[6]] and body["ATOM_ID_2001"]==[[101]]
             and bytes(body["SWIMPLICITBODYNAME_ID_U"][0])==b"Base-Revolve",
             "Wrong knob body producer or atom")
    return face_roles,surfaces


def _bindings(graph, angle):
    val = lambda identity,field: topology.value(graph,identity,field)
    ref = lambda identity,field: topology.reference(graph,identity,field)
    _require(not graph.footer and graph.max_types==231 and graph.schema_name == packed.SCHEMA
             and Counter(node.kind for node in graph.nodes.values() if node.kind in range(12,20))==
             {12:1,13:2,14:8,15:8,16:18,17:36,18:12,19:2},
             "Unexpected measured partial knob topology counts")
    faces,surfaces = _face_bindings(graph,ref,val)
    edges,endings = _edges(graph,faces,ref,val)
    curves,points = {}, {}
    for role,edge in edges.items():
        curve = ref(edge,"curve")
        _require(ref(curve,"owner")==edge,"Wrong knob analytic curve owner")
        kind = graph.nodes[curve].kind
        torus = SIDE[3] in role or SIDE[4] in role
        if role in RINGS or role in PROFILE and torus:
            _require(kind==31,"Expected circular knob boundary")
        else:
            _require(kind==30,"Expected straight knob boundary")
        curves[role] = curve
        for vertex in endings[role][0][:2]:
            point = ref(vertex,"point")
            _require(ref(point,"owner")==vertex,"Wrong knob point owner")
            points.setdefault(point,set()).add(role)

    for (left, right), (height, radius) in zip(zip(range(2, 7), range(3, 8)), RING_PROFILE_MM, strict=True):
        curve = curves[topology.edge_role(SIDE[left], SIDE[right])]
        _require(_same(val(curve, "centre"), (0., height / 1000, 0.))
                 and _same(val(curve, "normal"), (0., -1., 0.))
                 and isclose(val(curve, "radius"), radius / 1000, abs_tol=TOLERANCE, rel_tol=0.),
                 "The crank knob's five measured sweep rings changed")
    wall = surfaces[SIDE[6]]
    shoulder = surfaces[SIDE[5]]
    _require(_same(val(wall, "pvec"), (0., 0., 0.)) and _same(val(wall, "axis"), (0., -1., 0.))
             and isclose(val(wall, "radius"), .002286, rel_tol=0., abs_tol=TOLERANCE)
             and isclose(val(shoulder, "pvec")[1], .00635, rel_tol=0., abs_tol=TOLERANCE)
             and _same(val(shoulder, "normal"), (0., 1., 0.)),
             "The crank knob's two mated supports changed")

    tip_points = set()
    for point,roles in points.items():
        xyz = val(point,"pvec")
        if AXIS in roles:
            _require(abs(xyz[0])<=TOLERANCE and abs(xyz[2])<=TOLERANCE and len(roles)==3,
                     "Wrong knob sweep-axis vertex")
            continue
        start = any(START in edge for edge in roles)
        end = any(END in edge for edge in roles)
        _require(start != end and len(roles)==3 and sum(edge in RINGS for edge in roles)==1
                 and _on_meridian(xyz,angle if end else 0.),
                 "Sweep vertex disagrees with its physical meridian")
        if end:
            tip_points.add(point)
    _require(len(points)==12 and len(tip_points)==5 and len(set(curves.values()))==18,
             "Wrong knob finite boundary multiplicity")
    for cap,phase in ((START,0.),(END,angle)):
        surface = surfaces[cap]
        _require(_on_meridian(val(surface,"pvec"),phase)
                 and _same(val(surface,"normal"),_rotate([0.,0.,-1.],phase))
                 and _same(val(surface,"x_axis"),_rotate([-1.,0.,0.],phase)),
                 "Wrong knob clipping plane frame")
        for role,curve in curves.items():
            if cap not in role or role==AXIS:
                continue
            kind=graph.nodes[curve].kind
            position,direction=("centre","x_axis") if kind==31 else ("pvec","direction")
            _require(_on_meridian(val(curve,position),phase)
                     and abs(_rotate(val(curve,direction),-phase)[2])<=TOLERANCE,
                     "Native knob meridian curve disagrees with its sweep")
    return surfaces,curves,tip_points


def _decode(payload, degrees):
    _require(300. <= degrees <= 345., "The measured crank knob requires a partial sweep of 300 to 345 degrees")
    _require(len(payload) >= 36, "The native crank knob partition is truncated")
    size, = unpack_from("<I", payload, 20)
    rollback = {PRIMARY_BYTES: ROLLBACK_BYTES, NATIVE_TRIMMED_PRIMARY_BYTES: NATIVE_TRIMMED_ROLLBACK_BYTES}
    _require(size in rollback, "Unmeasured native crank knob partition layout")
    raw, split = packed._unframe(payload, 0, "partition", size)
    end = split
    if split < len(payload) or size == NATIVE_TRIMMED_PRIMARY_BYTES:
        _, end = packed._unframe(payload, split, "deltas", rollback[size])
    _require(end == len(payload), "Unexpected data after crank knob rollback frame")
    graph = reader()["decode"](xt, raw)
    trimmed = size == NATIVE_TRIMMED_PRIMARY_BYTES
    _require(graph.encode(xt) == raw and (bool({133, 141} & graph.schemas.keys()) == trimmed),
             "Loss in reading the native crank knob graph or trim layout")
    return graph, split, _bindings(graph, radians(degrees))


def _trim_bindings(graph, angle, curves):
    if 133 not in graph.schemas and 141 not in graph.schemas:
        return {}
    ref = lambda identity, field: topology.reference(graph, identity, field)
    value = lambda identity, field: topology.value(graph, identity, field)
    trims = list(topology.walk(graph, ref(2, "curve"), "next"))
    trim_nodes = {identity for identity, node in graph.nodes.items() if node.kind == 133}
    joins = {identity for identity, node in graph.nodes.items() if node.kind == 141}
    _require(len(trims) == len(trim_nodes) == len(joins) == len(curves) == 18 and set(trims) == trim_nodes,
             "Unexpected crank knob trim or shared-geometry link count")
    by_basis = {}
    for previous, trim in zip([0, *trims[:-1]], trims, strict=True):
        basis = ref(trim, "basis_curve")
        _require(ref(trim, "owner") == 2 and ref(trim, "previous") == previous
                 and ref(trim, "geometric_owner") == ref(trim, "attributes_groups") == 0
                 and value(trim, "sense") == "+" and basis in curves.values() and basis not in by_basis,
                 "Wrong shared basis owner or body trim curve")
        by_basis[basis] = trim
    _require({ref(join, "owner") for join in joins} == trim_nodes
             and all(ref(join, "owner") == by_basis.get(ref(join, "shared_geometry"))
                     and ref(join, "next") == ref(join, "previous") == join for join in joins),
             "The crank knob trim no longer uniquely shares its original boundary curve")

    bindings = {}
    for role, basis in curves.items():
        trim = by_basis[basis]
        fin = ref(ref(basis, "owner"), "fin")
        peer = ref(fin, "other")
        vertices = {ref(ref(boundary, "vertex"), "point") for boundary in (fin, peer)}
        _require(len(vertices) == 2, "The crank knob trim lost its two incident vertices")
        ends = []
        for field in ("point_1", "point_2"):
            matches = [point for point in vertices if _same(value(point, "pvec"), value(trim, field))]
            _require(len(matches) == 1, "A crank knob trim endpoint disagrees with its incident vertex")
            ends.append(matches[0])
        lo, hi = value(trim, "parm_1"), value(trim, "parm_2")
        _require(ends[0] != ends[1] and isfinite(lo) and isfinite(hi) and lo < hi,
                 "The crank knob trim lost its nonzero parameter interval")
        if role in RINGS:
            _require(isclose(lo, radians(450. - angle), rel_tol=0., abs_tol=1e-12)
                     and isclose(hi, radians(450.), rel_tol=0., abs_tol=1e-12),
                     "The crank knob ring trim disagrees with the original revolution angle")
        bindings[role] = (trim, *ends)
    return bindings


def qualify(payload, degrees):
    """Validate the native profile and topology without changing its angle."""
    graph, _, (_, curves, _) = _decode(payload, degrees)
    _trim_bindings(graph, degrees, curves)


def resize(payload, before_degrees, after_degrees):
    """Rebuild the moving meridian, preserving native IDs and the rollback frame."""
    _require(300. <= after_degrees <= 345., "The target crank knob sweep must be 300 to 345 degrees")
    graph, split, (surfaces, curves, points) = _decode(payload, before_degrees)
    trims = _trim_bindings(graph, before_degrees, curves)
    before, after = radians(before_degrees), radians(after_degrees)
    delta=after-before

    def modify(identity, fields):
        node=graph.nodes[identity]
        for field in fields:
            graph.set_value(node,field,_rotate(graph.value(node,field),delta))

    for point in points:
        modify(point,("pvec",))
    for role,surface in surfaces.items():
        if role==END:
            modify(surface,("pvec","normal","x_axis"))
        elif role in SIDE.values() and SURFACES[role]==50:
            modify(surface,("pvec",))
    for role,curve in curves.items():
        if END not in role or role==AXIS:
            continue
        if graph.nodes[curve].kind==31:
            modify(curve,("centre","normal","x_axis"))
        else:
            modify(curve,("pvec","direction"))
    for role, (identity, start, finish) in trims.items():
        node = graph.nodes[identity]
        for field, point in (("point_1", start), ("point_2", finish)):
            if point in points:
                graph.set_value(node, field, topology.value(graph, point, "pvec"))
        if role in RINGS:
            graph.set_value(node, "parm_1", radians(450. - after_degrees))
    encoded=graph.encode(xt)
    check=reader()["decode"](xt,encoded)
    _require(check.nodes==graph.nodes and check.encode(xt)==encoded,"Loss in writing the native knob graph")
    _, checked_curves, _ = _bindings(check, after)
    _require(_trim_bindings(check, after_degrees, checked_curves) == trims,
             "The updated crank knob trim lost its original basis or vertices")
    return packed._frame(encoded)+payload[split:]
