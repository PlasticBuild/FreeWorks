# SPDX-License-Identifier: LGPL-2.1-or-later
"""Generate an analytic cylinder with disjoint parallel through-holes."""

from argparse import ArgumentParser
from dataclasses import dataclass
from hashlib import sha256
from itertools import combinations
import math
from pathlib import Path
import re
from runpy import run_path
import sys


CYLINDER = run_path(str(Path(__file__).with_name("generate-parasolid-13006-cylinder.py")))
GRAPH = CYLINDER["GRAPH"]
Reference = CYLINDER["Reference"]
Node = CYLINDER["Node"]
Role = CYLINDER["Role"]
GEOMETRY_RESOLUTION_MM = 1e-5


@dataclass(frozen=True)
class Hole:
    x: float
    y: float
    radius: float


@dataclass(frozen=True)
class HoleNodes:
    """The 14 roles added by each open-ended cylindrical hole."""

    wall_face: int
    wall_surface: int
    top_wall_loop: int
    bottom_wall_loop: int
    top_cap_loop: int
    bottom_cap_loop: int
    top_wall_fin: int
    bottom_wall_fin: int
    top_cap_fin: int
    bottom_cap_fin: int
    top_edge: int
    bottom_edge: int
    top_circle: int
    bottom_circle: int

    @classmethod
    def at(cls, first):
        return cls(*range(first, first + 14))


def validate_dimensions(radius, depth, holes):
    if not all(math.isfinite(value) and value > GEOMETRY_RESOLUTION_MM for value in (radius, depth)):
        raise ValueError("outer radius and depth must exceed the model resolution")
    if not holes:
        raise ValueError("At least one through-hole is required")
    for hole in holes:
        if not all(math.isfinite(value) for value in (hole.x, hole.y, hole.radius)):
            raise ValueError("hole center and radius must be finite")
        if hole.radius <= GEOMETRY_RESOLUTION_MM:
            raise ValueError("hole radius must exceed the model resolution")
        clearance = radius - math.hypot(hole.x, hole.y) - hole.radius
        if clearance <= GEOMETRY_RESOLUTION_MM:
            raise ValueError("holes must lie strictly inside the outer cylinder")
    for first, second in combinations(holes, 2):
        gap = math.hypot(first.x - second.x, first.y - second.y) - first.radius - second.radius
        if gap <= GEOMETRY_RESOLUTION_MM:
            raise ValueError("holes must be disjoint above the model resolution")


def add_node(graph, identity, kind, **operands):
    defaults = {"p": 0, "d": 0, "u": 0, "l": 0, "f": None}
    values = []
    for name, field_type, count, transmit in graph.schemas[kind].fields:
        if count != 1 or not transmit:
            raise ValueError(f"unexpected non-scalar {name}")
        if name == "node_id":
            value = identity
        elif name in operands:
            value = operands.pop(name)
        else:
            value = defaults[field_type]
        values.append(Reference(value) if field_type == "p" else value)
    if operands or identity in graph.nodes:
        raise ValueError(f"unexpected operands or duplicate identity for node {identity}")
    graph.nodes[identity] = Node(kind, Reference(identity), None, values)


def point_to(graph, node, field, target):
    graph.set_value(graph.nodes[node], field, Reference(target))


def add_hole(graph, hole, depth, previous_face, previous_surface,
             previous_edge, previous_circle):
    ids = HoleNodes.at(max(graph.nodes) + 1)
    radius = hole.radius / 1000
    bottom = (hole.x / 1000, hole.y / 1000, 0.0)
    top = (bottom[0], bottom[1], depth / 1000)

    for field in ("next", "next_front"):
        point_to(graph, previous_face, field, ids.wall_face)
    add_node(graph, ids.wall_face, 14, shell=Role.SOLID_SHELL,
             front_shell=Role.VOID_SHELL, loop=ids.top_wall_loop,
             surface=ids.wall_surface, sense="+", previous=previous_face,
             previous_front=previous_face)
    point_to(graph, previous_surface, "next", ids.wall_surface)
    add_node(graph, ids.wall_surface, 51, owner=ids.wall_face, previous=previous_surface,
             sense="-", pvec=top, axis=(0.0, 0.0, -1.0), radius=radius, x_axis=(-1.0, 0.0, 0.0))

    sides = (
        (Role.TOP_FACE, ids.top_cap_loop, ids.top_cap_fin, ids.top_wall_loop, ids.top_wall_fin,
         ids.top_edge, ids.top_circle, top, "-", ids.bottom_wall_loop),
        (Role.BOTTOM_FACE, ids.bottom_cap_loop, ids.bottom_cap_fin, ids.bottom_wall_loop,
         ids.bottom_wall_fin, ids.bottom_edge, ids.bottom_circle, bottom, "+", 0),
    )
    for cap, cap_loop, cap_fin, wall_loop, wall_fin, edge, circle, center, sense, following in sides:
        prior_loop = graph.value(graph.nodes[cap], "loop").target
        point_to(graph, cap, "loop", cap_loop)
        add_node(graph, cap_loop, 15, face=cap, fin=cap_fin, next=prior_loop)
        add_node(graph, wall_loop, 15, face=ids.wall_face, fin=wall_fin, next=following)
        add_node(graph, cap_fin, 17, loop=cap_loop, forward=cap_fin, backward=cap_fin,
                 other=wall_fin, edge=edge, sense=sense)
        add_node(graph, wall_fin, 17, loop=wall_loop, forward=wall_fin, backward=wall_fin,
                 other=cap_fin, edge=edge, sense="-" if sense == "+" else "+")
        add_node(graph, edge, 16, owner=Role.BODY, curve=circle,
                 fin=wall_fin if cap == Role.TOP_FACE else cap_fin, previous=previous_edge)
        point_to(graph, previous_edge, "next", edge)
        add_node(graph, circle, 31, owner=edge, centre=center, normal=(0.0, 0.0, 1.0),
                 x_axis=(1.0, 0.0, 0.0), radius=radius, sense="+", previous=previous_circle)
        point_to(graph, previous_circle, "next", circle)
        previous_edge, previous_circle = edge, circle
    return ids.wall_face, ids.wall_surface, previous_edge, previous_circle


def generate_partition(xt, radius, depth, holes):
    validate_dimensions(radius, depth, holes)
    blank = CYLINDER["generate"](xt, radius, depth)
    graph = GRAPH["decode"](xt, blank)
    tails = (Role.BOTTOM_FACE, Role.TOP_PLANE, Role.BOTTOM_EDGE, Role.TOP_CIRCLE)
    for hole in holes:
        tails = add_hole(graph, hole, depth, *tails)
    highest = max(graph.nodes)
    graph.set_value(graph.nodes[Role.BODY], "highest_node_id", highest)
    for field in ("highest_id", "current_id"):
        graph.set_value(graph.nodes[Role.WORLD], field, highest)
    raw = graph.encode(xt)
    decoded = GRAPH["decode"](xt, raw)
    if len(decoded.nodes) != 24 + 14 * len(holes) or decoded.encode(xt) != raw:
        raise ValueError("drilled partition did not survive typed re-reading")
    return graph, raw


def transmit_header(filename):
    stem = re.sub(r"[^a-zA-Z0-9_.-]", "_", filename.stem)
    lines = [
        "**ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz**************************",
        "**PARASOLID !\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~0123456789**************************",
        "**PART1;",
        "MC=AMD64;",
        "MC_MODEL=unknown;",
        "MC_ID=unknown;",
        "OS=unknown;",
        "OS_RELEASE=unknown;",
        "FRU=Parasolid Version 35.1, build 256;",
        "APPL=FreeWorks;",
        "SITE=;",
        "USER=unknown;",
        "FORMAT=binary;",
        "GUISE=transmit;",
        f"KEY={stem};",
        f"FILE={stem}.x_b;",
        "DATE=Thu Jan 01 00:00:00 1970;",
        "**PART2;",
        "SCH=SCH_3501256_35102;",
        "USFLD_SIZE=0;",
        "**PART3;",
        "**END_OF_HEADER*****************************************************************",
    ]
    return ("\n".join(lines) + "\n").encode("ascii")


def write_artifacts(xt, graph, raw, transmit, carrier):
    if carrier is not None:
        with carrier.open("xb") as file:
            file.write(CYLINDER["geometry_carrier"](raw))
    part_graph = GRAPH["decode"](xt, raw)
    del part_graph.nodes[Role.WORLD]
    point_to(part_graph, Role.BODY, "owner", 0)
    part_graph.description = ": TRANSMIT FILE created by modeller version 3501256"
    payload = transmit_header(transmit) + part_graph.encode(xt)
    reopened = xt.parse(payload, binary=True)
    body = next(iter(reopened.nodes.values()))
    if body.type != 12 or body["owner"] != 0 or len(reopened.nodes) != len(graph.nodes) - 1:
        raise ValueError("standard transmit did not reread as a body-rooted graph")
    with transmit.open("xb") as file:
        file.write(payload)
    print(f"{transmit}: {len(reopened.nodes)} generated body-rooted nodes, "
          f"{len(payload)} bytes, SHA-256 {sha256(payload).hexdigest()}")


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--xt", type=Path, required=True)
    parser.add_argument("--radius-mm", type=float, required=True)
    parser.add_argument("--depth-mm", type=float, required=True)
    parser.add_argument("--hole", nargs=3, type=float, action="append", required=True,
                        metavar=("X_MM", "Y_MM", "R_MM"))
    parser.add_argument("--geometry-carrier", type=Path)
    parser.add_argument("transmit", type=Path)
    args = parser.parse_args()
    if args.transmit.exists() or args.geometry_carrier == args.transmit or (
        args.geometry_carrier is not None and args.geometry_carrier.exists()
    ):
        parser.error("output paths must be distinct and new")
    sys.addaudithook(CYLINDER["block_cad_sources"])
    xt = GRAPH["load_xt"](args.xt)
    graph, raw = generate_partition(xt, args.radius_mm, args.depth_mm, [Hole(*cells) for cells in args.hole])
    write_artifacts(xt, graph, raw, args.transmit, args.geometry_carrier)


if __name__ == "__main__":
    main()
