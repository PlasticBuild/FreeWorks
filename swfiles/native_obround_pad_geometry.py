# SPDX-License-Identifier: LGPL-2.1-or-later
"""Move the end cap of the measured single-sided native obround Pad, in metres."""
from collections import Counter, defaultdict
from math import cos, dist, isfinite, pi, sin

from .native_body_position import require
from .native_corner_pattern_pitch_geometry import _decoded
from .native_full_revolve_topology import attributes, walk
from .native_obround_bore_geometry import stages
from .native_patterned_cut_radius_rollback import frame
from .sw2fc import xt


def _sweep_magnitude(height):
    # Both the 6.5 and 11.25 mm native controls round one ULP below 1,
    # consistently across all nine independently owned extrusion directions.
    return height * (1.0 / height)


def _cap_and_sides(graph, state, height):
    """Join finite edges to the two cap faces and five original sketch-segment faces."""
    face_for_edge = defaultdict(set)
    vertices = defaultdict(set)
    supports = []
    sides = set()
    stamps = set()
    hole_radius = None
    for face in (n for n in state.values() if n.type == 14):
        producer, generation = attributes(graph, face.index)["FACE_ID_2001"]
        require(len(producer) >= 5 and producer[1] == 35 and producer[3] == 0 and generation[1] == 0,
                "Unknown native Pad face ancestry")
        stamps.add(producer[2])
        role = (producer[0], producer[4])
        require(role not in sides, "Two native faces have the same original Pad identity")
        sides.add(role)
        surf = state[face["surface"]]
        require(surf["owner"] == face.index, "The Pad face does not own its supporting surface")
        if role[0] == 40:
            require(len(producer) == 6 and producer[5] == 0 and role[1] in (0, 1)
                    and surf.type == 50 and surf["normal"] == [0, 0, 1]
                    and surf["pvec"] == [0, 0, height * role[1]], "Unknown native Pad start or end cap")
            if role[1]:
                supports.append((surf, "pvec"))
        else:
            require(role[0] == 74 and len(producer) == 5 and 1 <= role[1] <= 5, "Unexpected Pad side")
            index = role[1]
            x, y = {1:(0, -.005), 2:(.020, 0), 3:(.020, .005), 4:(0, 0), 5:(.010, 0)}[index]
            require(surf["pvec"] == [x, y, height], "The Pad side lies outside its original sketch profile")
            if index in (1, 3):
                sign = 1 if index == 1 else -1
                require(surf.type == 50 and surf["normal"] == [0, sign * _sweep_magnitude(height), 0],
                        "The straight Pad side points in a different direction")
                supports.append((surf, "normal"))
            else:
                require(surf.type == 51 and surf["axis"] == [0, 0, -_sweep_magnitude(height)],
                        "Expected an axial Pad cylinder")
                supports.append((surf, "axis"))
                if index == 5:
                    hole_radius = surf["radius"]
                    require(0 < hole_radius < .005, "The central bore intersects the outer boundary")
                else:
                    require(surf["radius"] == .005, "The original obround end radius has changed")
            supports.append((surf, "pvec"))
        for loop in walk(graph, face["loop"], "next"):
            require(state[loop]["face"] == face.index, "A trim loop belongs to another face")
            for fin_id in walk(graph, state[loop]["fin"], "forward"):
                fin = state[fin_id]
                edge, mate = fin["edge"], state[fin["other"]]
                require(fin["loop"] == loop and mate["edge"] == edge and mate["other"] == fin_id,
                        "A native edge does not connect the expected trims")
                face_for_edge[edge].add(role)
                if fin["vertex"]:
                    vertices[edge].add(fin["vertex"])
    require(len(sides) == 7 and len(stamps) == 1 and len(face_for_edge) == 14,
            "Unknown Pad face genealogy or edge count")
    return face_for_edge, vertices, supports, hole_radius


def _trim_field_changes(state, curve, trim, height, vertical, end):
    """Check both native endpoints against the edge basis and retain its X/Y coordinates exactly."""
    owner = state[curve["geometric_owner"]]
    require(owner.type == 141 and owner["owner"] == trim.index and owner["shared_geometry"] == curve.index
            and trim["basis_curve"] == curve.index, "Cached trim is not owned by this edge curve")
    start, stop = trim["parm_1"], trim["parm_2"]
    if curve.type == 30:
        require(start == 0 and stop == (height if vertical else .020), "Invalid native finite-line parameters")
    else:
        cx = curve["centre"][0]
        angle = {0.: (pi/2, 3*pi/2), .020: (3*pi/2, 5*pi/2), .010: (0., 2*pi)}[cx]
        require(abs(start-angle[0]) < 1e-12 and abs(stop-angle[1]) < 1e-12, "Invalid native arc or circle limits")
    changes = []
    for field, t in (("point_1", start), ("point_2", stop)):
        if curve.type == 30:
            expected = [v + t*d for v, d in zip(curve["pvec"], curve["direction"])]
        else:
            centre, rad = curve["centre"], curve["radius"]
            expected = [centre[0] + rad*cos(t), centre[1] + rad*sin(t), centre[2]]
        actual = trim[field]
        require(dist(actual, expected) < 1e-12, "A cached finite-edge endpoint is off its native basis curve")
        if end or (vertical and field == "point_1"):
            changes.append((trim, field))
    if vertical:
        changes.append((trim, "parm_2"))
    return changes


def _changes(graph, journal, height):
    state, *earlier = stages(graph, journal)
    geometry_types = {12, 14, 15, 16, 17, 18, 29, 30, 31, 50, 51, 133, 141}
    require(all(n.type not in geometry_types for mark in earlier for n in mark.values()),
            "This Pad has earlier stored geometry")
    faces, vertices, changes, hole = _cap_and_sides(graph, state, height)
    trims = {n["basis_curve"]: n for n in state.values() if n.type == 133}
    types = Counter(n.type for n in state.values())
    require(types[133] == len(trims) == types[141] and len(trims) in (0, 14),
            "Only complete finite-edge caches are supported")
    seam_corners = set()
    cap_types = defaultdict(Counter)
    owned_points = {}
    owned_curves = set()
    corners = {(x,y) for x in (0., .020) for y in (-.005, .005)}
    for edge_id, sides in faces.items():
        edge = state[edge_id]
        curve = state[edge["curve"]]
        require(len(sides) == 2 and curve["owner"] == edge_id and curve.index not in owned_curves,
                "Expected a unique basis curve per Pad edge")
        owned_curves.add(curve.index)
        caps = [level for kind, level in sides if kind == 40]
        vertical = not caps
        end = caps == [1]
        for vertex_id in vertices[edge_id]:
            vertex = state[vertex_id]
            pt = state[vertex["point"]]
            require(pt.type == 29 and pt["owner"] == vertex_id and tuple(pt["pvec"][:2]) in corners
                    and pt["pvec"][2] in (0, height), "Invalid Pad vertex or point owner")
            owned_points[pt.index] = pt
        z = height if vertical or end else 0.
        points = [state[state[v]["point"]]["pvec"] for v in vertices[edge_id]]
        if vertical:
            xy = tuple(curve["pvec"][:2])
            require(curve.type == 30 and curve["direction"] == [0, 0, -_sweep_magnitude(height)] and xy in corners
                    and curve["pvec"][2] == height
                    and {tuple(p) for p in points} == {(*xy, 0.), (*xy, height)},
                    "Expected a seam from the end cap to the matching base vertex")
            seam_corners.add(xy)
            changes.append((curve, "direction"))
        else:
            require(len(caps) == 1 and all(p[2] == z for p in points), "A cap edge crosses an end plane")
            if curve.type == 30:
                p, d = curve["pvec"], curve["direction"]
                require((p, d) in (([0., -.005, z], [1,0,0]), ([.020, .005, z], [-1,0,0]))
                        and {tuple(v[:2]) for v in points} == {(0.,p[1]),(.020,p[1])}, "Unexpected cap line")
                cap_types[caps[0]]["line",p[1]] += 1
            else:
                require(curve.type == 31 and curve["normal"] == [0,0,1] and curve["x_axis"] == [1,0,0],
                        "Expected an axial cap arc or circle")
                x, y, cz = curve["centre"]
                expected_vertices = set() if x == .010 else {(x, -.005), (x, .005)}
                require(x in (0., .010, .020) and (y,cz) == (0,z) and
                        {tuple(v[:2]) for v in points} == expected_vertices and
                        abs(curve["radius"] - (hole if x == .010 else .005)) < 1e-12, "Unexpected cap circle or ends")
                cap_types[caps[0]]["circle",x] += 1
        if end or vertical:
            changes.append((curve, "centre" if curve.type == 31 else "pvec"))
        if trims:
            changes.extend(_trim_field_changes(state, curve, trims[curve.index], height, vertical, end))
        else:
            require(curve["geometric_owner"] == 0, "A native edge refers to an unexamined trim")
    expected = Counter({("line", -.005):1, ("line", .005):1, ("circle", 0.):1,
                        ("circle", .010):1, ("circle", .020):1})
    require(cap_types[0] == cap_types[1] == expected and seam_corners == corners and
            len(owned_points) == types[29] == 8 and len(owned_curves) == types[30]+types[31] == 14,
            "The two caps or four seams are incomplete")
    changes.extend((pt, "pvec") for pt in owned_points.values() if pt["pvec"][2] == height)
    return changes


def rewrite_partition(partition, before, after):
    """Rewrite only the original Pad's top, vertical seams and finite-edge cache; keep rollback bytes."""
    require(all(isfinite(h) and h > 0 for h in (before, after)), "Pad heights must be positive and finite")
    graph, tail, journal = _decoded(partition)
    changes = _changes(graph, journal, before)
    for node, field in changes:
        if field == "parm_2":
            value = after
        elif field in ("normal", "axis", "direction"):
            value = [(-1 if d < 0 else 1) * _sweep_magnitude(after) if d else d for d in node[field]]
        else:
            value = [*node[field][:2], after]
        graph.set_value(graph.nodes[node.index], field, value)
    output = frame(graph.encode(xt)) + tail
    updated, _, new_journal = _decoded(output)
    require(new_journal == journal and len(_changes(updated, new_journal, after)) == len(changes),
            "Pad ownership or rollback changed during native depth edit")
    return output
