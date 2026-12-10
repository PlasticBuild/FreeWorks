# SPDX-License-Identifier: LGPL-2.1-or-later
"""Create a new 13006 analytic cuboid using dimensions and neutral schemas."""

from argparse import ArgumentParser
from collections import defaultdict
from math import dist, isfinite
from pathlib import Path
from runpy import run_path
import sys


HERE = Path(__file__).resolve().parent
WORK = HERE.parent.parent
CYLINDER = run_path(str(WORK / "generate-parasolid-13006-cylinder.py"))
GRAPH = CYLINDER["GRAPH"]
Reference, Node, Graph = GRAPH["Reference"], GRAPH["Node"], GRAPH["Graph"]

FACE_VERTICES = (
    (0, 3, 2, 1),   # Bottom
    (4, 5, 6, 7),   # Top
    (0, 1, 5, 4),   # Low Y
    (1, 2, 6, 5),   # High X
    (2, 3, 7, 6),   # High Y
    (3, 0, 4, 7),   # Low X
)
NORMALS = ((0, 0, -1), (0, 0, 1), (0, -1, 0), (1, 0, 0), (0, 1, 0), (-1, 0, 0))


def neighbors(items, index):
    return {
        "previous": items[index - 1] if index else 0,
        "next": items[index + 1] if index + 1 < len(items) else 0,
    }


def direction(origin, target):
    length = dist(origin, target)
    return tuple((s - r) / length for r, s in zip(origin, target, strict=True))


def generate(xt, width_mm, height_mm, depth_mm):
    if not all(isfinite(value) and value > 0 for value in (width_mm, height_mm, depth_mm)):
        raise ValueError("Box dimensions must be finite positive millimetres")
    x, y, z = width_mm / 1000, height_mm / 1000, depth_mm / 1000
    points = ((0, 0, 0), (x, 0, 0), (x, y, 0), (0, y, 0), (0, 0, z), (x, 0, z), (x, y, z), (0, y, z))
    world, body, solid_shell, void_shell, void_region, solid_region = range(1, 7)
    faces, loops, fins = range(7, 13), range(13, 19), range(19, 43)
    edges, vertices, planes, lines, point_nodes = range(43, 55), range(55, 63), range(63, 69), range(69, 81), range(81, 89)
    schemas, nodes = {}, {}
    defaults = {"p": 0, "d": 0, "u": 0, "l": 0, "f": None}

    def add(identity, kind, **fields):
        if kind not in schemas:
            schemas[kind] = CYLINDER["make_schema"](xt, kind)
        values = []
        for name, cell, count, transmit in schemas[kind].fields:
            if count != 1 or not transmit:
                raise ValueError(f"Unexpected non-scalar field in node type {kind}: {name}")
            value = identity if name == "node_id" else fields.pop(name, defaults.get(cell))
            values.append(Reference(value) if cell == "p" else value)
        if fields or identity in nodes:
            raise ValueError(f"Invalid fields or repeated Parasolid identity {identity}")
        nodes[identity] = Node(kind, Reference(identity), None, values)

    uses, arrivals, directed = defaultdict(list), defaultdict(list), {}
    for face_index, perimeter in enumerate(FACE_VERTICES):
        for side in range(4):
            start, end = perimeter[side], perimeter[(side + 1) % 4]
            fin = fins[4 * face_index + side]
            key = tuple(sorted((start, end)))
            directed[fin] = key, end
            uses[key].append(fin)
            arrivals[end].append(fin)
    if len(uses) != 12 or any(len(pair) != 2 for pair in uses.values()) or any(len(inc) != 3 for inc in arrivals.values()):
        raise ValueError("Invalid closed cuboid topology")
    edge_positions = tuple(sorted(uses))
    edge_index = {key: index for index, key in enumerate(edge_positions)}

    count = point_nodes[-1]
    add(world, 101, body=body, alive=1, highest_id=count, current_id=count)
    add(body, 12, highest_node_id=count, owner=world, res_size=1000.0, res_linear=1e-8, state=1,
        body_type=1, nom_geom_state=1, shell=solid_shell, region=void_region, edge=edges[0],
        vertex=vertices[0], boundary_surface=planes[0], boundary_curve=lines[0], boundary_point=point_nodes[0])
    add(solid_shell, 13, body=body, face=faces[0], region=solid_region)
    add(void_shell, 13, region=void_region, front_face=faces[0])
    add(void_region, 19, body=body, next=solid_region, shell=void_shell, type="V")
    add(solid_region, 19, body=body, previous=void_region, shell=solid_shell, type="S")
    for index, face in enumerate(faces):
        adj = neighbors(faces, index)
        add(face, 14, shell=solid_shell, front_shell=void_shell, loop=loops[index], sense="+",
            surface=planes[index], next_front=adj["next"], previous_front=adj["previous"], **adj)
        add(loops[index], 15, face=face, fin=fins[4 * index])

    for fin in fins:
        index = fin - fins.start
        face_index, side = divmod(index, 4)
        key, end = directed[fin]
        opposite = next(peer for peer in uses[key] if peer != fin)
        at_vertex = arrivals[end]
        vertex_index = at_vertex.index(fin)
        add(fin, 17, loop=loops[face_index], forward=fins[4 * face_index + (side + 1) % 4],
            backward=fins[4 * face_index + (side - 1) % 4], vertex=vertices[end], other=opposite,
            edge=edges[edge_index[key]], next_at_vx=neighbors(at_vertex, vertex_index)["next"],
            sense="+" if end == key[1] else "-")

    for index, (pair, edge) in enumerate(zip(edge_positions, edges, strict=True)):
        positive = next(fin for fin in uses[pair] if directed[fin][1] == pair[1])
        add(edge, 16, owner=body, curve=lines[index], fin=positive, **neighbors(edges, index))
    for index, vertex in enumerate(vertices):
        add(vertex, 18, owner=body, fin=arrivals[index][0], point=point_nodes[index], **neighbors(vertices, index))
    for index, plane in enumerate(planes):
        a, b, *_ = FACE_VERTICES[index]
        add(plane, 50, owner=faces[index], pvec=points[a], normal=NORMALS[index], x_axis=direction(points[a], points[b]),
            sense="+", **neighbors(planes, index))
    for index, (a, b) in enumerate(edge_positions):
        add(lines[index], 30, owner=edges[index], pvec=points[a], direction=direction(points[a], points[b]),
            sense="+", **neighbors(lines, index))
    for index, point in enumerate(point_nodes):
        add(point, 29, owner=vertices[index], pvec=points[index], **neighbors(point_nodes, index))

    graph = Graph(CYLINDER["DESCRIPTION"], CYLINDER["SCHEMA_NAME"], CYLINDER["SCHEMA_MAX_TYPE"], schemas, nodes, b"")
    data = graph.encode(xt)
    restored = GRAPH["decode"](xt, data)
    if len(restored.nodes) != count or restored.encode(xt) != data:
        raise ValueError("Generated Parasolid graph does not re-encode exactly")
    return data


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("xt", type=Path, help="Path to the neutral sw2fc schema reader")
    parser.add_argument("width_mm", type=float)
    parser.add_argument("height_mm", type=float)
    parser.add_argument("depth_mm", type=float)
    parser.add_argument("transmit", type=Path)
    parser.add_argument("--carrier", type=Path, help="Optional one-stream archive for independent geometry inspection")
    args = parser.parse_args()
    sys.addaudithook(CYLINDER["block_cad_sources"])
    xt = GRAPH["load_xt"](args.xt)
    partition = generate(xt, args.width_mm, args.height_mm, args.depth_mm)
    with args.transmit.open("xb") as output:
        output.write(CYLINDER["transmit_file"](xt, partition, args.transmit.name))
    if args.carrier:
        with args.carrier.open("xb") as output:
            output.write(CYLINDER["geometry_carrier"](partition))
    print(f"Generated 88 new neutral topology/geometry nodes at {args.width_mm} × {args.height_mm} × {args.depth_mm} mm")


if __name__ == "__main__":
    main()
