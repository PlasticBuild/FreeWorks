"""Generate the four stepped bores as a typed Parasolid 13006 graph."""

from argparse import ArgumentParser
from math import isfinite
from pathlib import Path
from runpy import run_path
from struct import pack
import sys
from zlib import compress

import FreeCAD as App


HERE = Path(__file__).resolve().parent
TUTORIAL = HERE.parents[1]
FIRST = run_path(str(HERE.parent / "generate-first-boss-geometry.py"))
SLOT, GRAPH, DRILLED = (FIRST[name] for name in ("SLOT", "GRAPH", "DRILLED"))
ROLE = DRILLED["Role"]
BASE = TUTORIAL / "native-slot-top-release/entry-fw"


def append_step(graph, caps, hole, inner_radius, depth, step, tails):
    prior_face, prior_surface, prior_edge, prior_curve = tails
    ids = iter(range(max(graph.nodes) + 1, max(graph.nodes) + 31))
    upper, lower, shoulder = (next(ids) for _ in range(3))
    upper_surface, lower_surface, shoulder_surface = (next(ids) for _ in range(3))
    upper_top, upper_step, lower_step, lower_bottom, shoulder_outer, shoulder_inner = (next(ids) for _ in range(6))
    upper_cap_loop, lower_cap_loop = next(ids), next(ids)
    xy = hole.x / 1000, hole.y / 1000
    bottom, middle, top = (*xy, 0.0), (*xy, step / 1000), (*xy, depth / 1000)
    outer_radius, inner_radius = hole.radius / 1000, inner_radius / 1000
    add, point_to = DRILLED["add_node"], DRILLED["point_to"]

    faces = ((upper, upper_surface, upper_top, 51, top, outer_radius),
             (lower, lower_surface, lower_step, 51, middle, inner_radius),
             (shoulder, shoulder_surface, shoulder_outer, 50, middle, 0.0))
    for face, surface, loop, kind, origin, radius in faces:
        point_to(graph, prior_face, "next", face)
        point_to(graph, prior_face, "next_front", face)
        add(graph, face, 14, shell=ROLE.SOLID_SHELL, front_shell=ROLE.VOID_SHELL,
            loop=loop, surface=surface, sense="+", previous=prior_face, previous_front=prior_face)
        point_to(graph, prior_surface, "next", surface)
        if kind == 51:
            add(graph, surface, kind, owner=face, previous=prior_surface, sense="-", pvec=origin,
                axis=(0.0, 0.0, -1.0), x_axis=(-1.0, 0.0, 0.0), radius=radius)
        else:
            add(graph, surface, kind, owner=face, previous=prior_surface, sense="+", pvec=origin,
                normal=(0.0, 0.0, 1.0), x_axis=(1.0, 0.0, 0.0))
        prior_face, prior_surface = face, surface

    cap_following = tuple(graph.value(graph.nodes[cap], "loop").target for cap in caps)
    point_to(graph, caps[0], "loop", upper_cap_loop)
    point_to(graph, caps[1], "loop", lower_cap_loop)
    rims = (
        (caps[0], upper_cap_loop, cap_following[0], upper, upper_top, upper_step, top, outer_radius, "-"),
        (shoulder, shoulder_outer, shoulder_inner, upper, upper_step, 0, middle, outer_radius, "+"),
        (shoulder, shoulder_inner, 0, lower, lower_step, lower_bottom, middle, inner_radius, "-"),
        (caps[1], lower_cap_loop, cap_following[1], lower, lower_bottom, 0, bottom, inner_radius, "+"),
    )
    for plane, plane_loop, plane_next, wall, wall_loop, wall_next, center, radius, sign in rims:
        plane_fin, wall_fin, edge, circle = (next(ids) for _ in range(4))
        add(graph, plane_loop, 15, face=plane, fin=plane_fin, next=plane_next)
        add(graph, wall_loop, 15, face=wall, fin=wall_fin, next=wall_next)
        add(graph, plane_fin, 17, loop=plane_loop, forward=plane_fin, backward=plane_fin,
            other=wall_fin, edge=edge, sense=sign)
        add(graph, wall_fin, 17, loop=wall_loop, forward=wall_fin, backward=wall_fin,
            other=plane_fin, edge=edge, sense="-" if sign == "+" else "+")
        add(graph, edge, 16, owner=ROLE.BODY, curve=circle, fin=plane_fin, previous=prior_edge)
        point_to(graph, prior_edge, "next", edge)
        add(graph, circle, 31, owner=edge, centre=center, normal=(0.0, 0.0, 1.0),
            x_axis=(1.0, 0.0, 0.0), radius=radius, sense="+", previous=prior_curve)
        point_to(graph, prior_curve, "next", circle)
        prior_edge, prior_curve = edge, circle
    return prior_face, prior_surface, prior_edge, prior_curve


def generate(xt, dimensions, inner_radius, step):
    dims = dimensions
    resolution = DRILLED["GEOMETRY_RESOLUTION_MM"]
    if (not isfinite(inner_radius) or not isfinite(step) or not resolution < inner_radius < dims.bore - resolution
            or not resolution < step < dims.depth - resolution):
        raise ValueError("The stepped bore needs two resolved radii and an interior step between the caps")
    holes = tuple(FIRST["Hole"](x, y, dims.bore) for x, y in dims.centers())
    FIRST["check_holes"](dims.span, dims.radius, dims.depth, holes)
    graph, _ = SLOT["generate"](xt,dims.span,2*dims.radius,dims.depth)
    caps, tails = FIRST["references"](graph)
    for hole in holes:
        tails = append_step(graph,caps,hole,inner_radius,dims.depth,step,tails)
    highest = max(graph.nodes)
    graph.set_value(graph.nodes[ROLE.BODY], "highest_node_id", highest)
    for field in ("highest_id", "current_id"):
        graph.set_value(graph.nodes[ROLE.WORLD], field, highest)
    raw = graph.encode(xt)
    decoded = GRAPH["decode"](xt,raw)
    if decoded.encode(xt) != raw or sum(node.kind == 14 for node in decoded.nodes.values()) != 18:
        raise ValueError("The typed partition did not recover its 18-face stepped BRep")
    return graph, raw


def frame(raw):
    packed = compress(raw,9)
    return pack("<I",len(packed)+32) + GRAPH["ZLB_GUID"] + pack("<II",len(raw),len(packed)) + packed + bytes(8)


def verify(checkpoint, target, step):
    sys.path.insert(0,str(BASE))
    from swfiles.sw2fc.convert import convert

    doc = App.openDocument(str(checkpoint))
    try:
        doc.BossExtrude2.Length = step
        doc.recompute()
        original = doc.BossExtrude2.Shape
        results, _ = convert(str(target))
        (_, actual, _), = results
        if not (actual.isValid() and len(actual.Solids) == 1 and actual.Solids[0].isClosed() and len(actual.Faces) == 18):
            raise ValueError("The generated body did not reopen as one closed 18-face solid")
        difference = original.cut(actual).Volume + actual.cut(original).Volume
        if difference >= 1e-7:
            raise ValueError(f"The generated body differs from the actual FreeCAD model by {difference:.9g} mm³")
        print(f"R5/R10 stepped body at {step:g} mm matches the edited FreeCAD model. "
              f"18 faces, volume {actual.Volume:.9f} mm³, symmetric difference {difference:.9g} mm³.")
    finally:
        App.closeDocument(doc.Name)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path)
    parser.add_argument("--depth", type=float, required=True)
    parser.add_argument("--checkpoint", type=Path, required=True)
    args = parser.parse_args()
    if args.target.exists() or args.target.suffix.casefold() != ".x_b":
        parser.error("Supply a new x_b output")
    xt = GRAPH["load_xt"](BASE / "swfiles/sw2fc/xt.py")
    graph, raw = generate(xt,FIRST["CHECKPOINT"]["CHECKPOINT"],5,args.depth)
    DRILLED["write_artifacts"](xt,graph,raw,args.target,None)
    verify(args.checkpoint,args.target,args.depth)
