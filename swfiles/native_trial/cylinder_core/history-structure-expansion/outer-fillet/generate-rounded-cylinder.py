"""Generate the neutral partition of a drilled circular boss with one outer top round."""

from argparse import ArgumentParser
from dataclasses import dataclass
from math import hypot, isfinite
from pathlib import Path
from runpy import run_path
import sys


HERE = Path(__file__).resolve().parent
DRILLED = run_path(str(HERE.parent.parent / "generate-parasolid-13006-drilled-cylinder.py"))
CYLINDER = DRILLED["CYLINDER"]
GRAPH, ROLE, HOLE = DRILLED["GRAPH"], DRILLED["Role"], DRILLED["Hole"]
add_node, point_to = DRILLED["add_node"], DRILLED["point_to"]


@dataclass(frozen=True)
class RoundNodes:
    face: int
    torus: int
    lower_loop: int
    upper_loop: int
    lower_fin: int
    upper_fin: int
    lower_edge: int
    lower_circle: int


def link(graph, previous, following, *, next_field="next", previous_field="previous"):
    point_to(graph, previous, next_field, following)
    point_to(graph, following, previous_field, previous)


def generate_partition(xt, outer_radius, height, radius, holes):
    """Generate valid geometry from millimetres and parallel through-hole specifications."""
    holes = tuple(holes)
    minimum = DRILLED["GEOMETRY_RESOLUTION_MM"]
    DRILLED["validate_dimensions"](outer_radius, height, holes)
    if not isfinite(radius) or not minimum < radius < min(outer_radius, height) - minimum:
        raise ValueError("The round must be larger than resolution and fit the cylinder")
    if any(outer_radius - radius - hypot(hole.x, hole.y) - hole.radius <= minimum for hole in holes):
        raise ValueError("The through holes must clear the top round")

    graph, _ = DRILLED["generate_partition"](xt, outer_radius, height, holes)
    r, depth, minor = (value / 1000 for value in (outer_radius, height, radius))
    major, z = r - minor, depth - minor
    ids = RoundNodes(*range(max(graph.nodes) + 1, max(graph.nodes) + 9))
    body_tail = DRILLED["HoleNodes"].at(25 + 14 * (len(holes) - 1)).wall_face
    graph.schemas[54] = CYLINDER["make_schema"](xt, 54)
    add_node(graph, ids.face, 14, shell=ROLE.SOLID_SHELL, front_shell=ROLE.VOID_SHELL,
             loop=ids.lower_loop, surface=ids.torus, sense="+")
    link(graph, body_tail, ids.face)
    link(graph, body_tail, ids.face, next_field="next_front", previous_field="previous_front")
    add_node(graph, ids.torus, 54, owner=ids.face, sense="+", centre=(0.0, 0.0, z),
             axis=(0.0, 0.0, 1.0), major_radius=major, minor_radius=minor, x_axis=(1.0, 0.0, 0.0))
    link(graph, ids.torus, ROLE.CYLINDER)
    point_to(graph, ROLE.BODY, "boundary_surface", ids.torus)

    # The original top edge now bounds the top cap and torus. A new edge joins the barrel and torus.
    graph.set_value(graph.nodes[ROLE.TOP_CIRCLE], "radius", major)
    point_to(graph, ROLE.TOP_CAP_FIN, "other", ids.upper_fin)
    point_to(graph, ROLE.TOP_WALL_FIN, "other", ids.lower_fin)
    point_to(graph, ROLE.TOP_WALL_FIN, "edge", ids.lower_edge)
    graph.set_value(graph.nodes[ROLE.TOP_WALL_FIN], "sense", "+")
    add_node(graph, ids.lower_loop, 15, face=ids.face, fin=ids.lower_fin, next=ids.upper_loop)
    add_node(graph, ids.upper_loop, 15, face=ids.face, fin=ids.upper_fin)
    for fin, loop, other, edge in (
            (ids.lower_fin, ids.lower_loop, ROLE.TOP_WALL_FIN, ids.lower_edge),
            (ids.upper_fin, ids.upper_loop, ROLE.TOP_CAP_FIN, ROLE.TOP_EDGE)):
        add_node(graph, fin, 17, loop=loop, forward=fin, backward=fin, other=other, edge=edge, sense="-")
    add_node(graph, ids.lower_edge, 16, owner=ROLE.BODY, curve=ids.lower_circle, fin=ROLE.TOP_WALL_FIN)
    link(graph, ids.lower_edge, ROLE.TOP_EDGE)
    point_to(graph, ROLE.BODY, "edge", ids.lower_edge)
    add_node(graph, ids.lower_circle, 31, owner=ids.lower_edge, centre=(0.0, 0.0, z),
             normal=(0.0, 0.0, 1.0), x_axis=(1.0, 0.0, 0.0), radius=r, sense="-")
    link(graph, ROLE.BOTTOM_CIRCLE, ids.lower_circle)
    link(graph, ids.lower_circle, ROLE.TOP_CIRCLE)

    for owner, field in ((ROLE.BODY, "highest_node_id"), (ROLE.WORLD, "highest_id"), (ROLE.WORLD, "current_id")):
        graph.set_value(graph.nodes[owner], field, ids.lower_circle)
    raw = graph.encode(xt)
    reopened = GRAPH["decode"](xt, raw)
    if len(reopened.nodes) != 32 + 14 * len(holes) or reopened.encode(xt) != raw:
        raise ValueError("The generated rounded topology failed its binary readback")
    return graph, raw


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("schema", type=Path)
    parser.add_argument("transmit", type=Path)
    parser.add_argument("--carrier", type=Path, required=True)
    parser.add_argument("--outer", type=float, default=20.0)
    parser.add_argument("--height", type=float, default=12.0)
    parser.add_argument("--fillet-radius", type=float, default=2.35)
    parser.add_argument("--hole", nargs=3, action="append", type=float)
    options = parser.parse_args()
    sys.addaudithook(CYLINDER["block_cad_sources"])
    xt = GRAPH["load_xt"](options.schema)
    holes = [HOLE(*values) for values in (options.hole or [(5.0, 0.0, 4.0)])]
    graph, raw = generate_partition(xt, options.outer, options.height, options.fillet_radius, holes)
    DRILLED["write_artifacts"](xt, graph, raw, options.transmit, options.carrier)
