"""Generate and verify an analytic four-bore Exercise 18 Parasolid body."""

from argparse import ArgumentParser
from hashlib import sha256
from itertools import combinations
from math import degrees, hypot, isclose, isfinite
from pathlib import Path
from runpy import run_path
import sys

import FreeCAD as App
import Part
import Sketcher


HERE = Path(__file__).resolve().parent
TUTORIAL = HERE.parent
WORK = TUTORIAL.parent
DEFAULT_INPUT = WORK.parent / "outputs/FreeWorks-offline-examples/Exercise-18-First-Boss.FCStd"
BASE = TUTORIAL / "native-slot-top-release/entry-fw"
SLOT = run_path(str(TUTORIAL / "generate-slot-prism.py"))
CHECKPOINT = run_path(str(TUTORIAL / "video-first-boss/build-first-boss.py"))
DRILLED, GRAPH, CYLINDER = (SLOT[key] for key in ("DRILLED", "GRAPH", "CYLINDER"))
Role, Hole, HoleNodes = (DRILLED[key] for key in ("Role", "Hole", "HoleNodes"))


def measurements(doc):
    sketch, pad = doc.Sketch1, doc.BossExtrude1
    names = {item.Name: index for index, item in enumerate(sketch.Constraints) if item.Name}
    fields = ("CenterSpan", "SlotRadius", "BoreRadius", "BoreCenterOffset", "BoreCenterAngle")
    if names.keys() != set(fields):
        raise ValueError("Expected the five named Exercise 18 driving dimensions")
    span, radius, bore, offset, angle = (sketch.Constraints[names[key]].Value for key in fields)
    dims = CHECKPOINT["Dimensions"](span, radius, bore, offset, degrees(angle), pad.Length.Value)
    if (not doc.Body.Placement.isIdentity() or not sketch.Placement.isIdentity()
            or not pad.Placement.isIdentity() or pad.Reversed or pad.Midplane):
        raise ValueError("Expected the saved centered XY sketch and positive blind Pad")
    CHECKPOINT["validate"](doc, dims)
    holes = tuple(Hole(geo.Center.x, geo.Center.y, geo.Radius) for geo in sketch.Geometry[5:])
    return dims, holes


def check_holes(span, radius, depth, holes):
    limit = DRILLED["GEOMETRY_RESOLUTION_MM"]
    if not all(isfinite(value) and value > limit for value in (span, radius, depth)):
        raise ValueError("The slot and positive pad must exceed the model resolution")
    if len(holes) != 4:
        raise ValueError("This checkpoint requires four through-bores")
    for hole in holes:
        if not (hole.radius > limit and all(isfinite(v) for v in (hole.x, hole.y, hole.radius))):
            raise ValueError("The hole radius must be finite and exceed model resolution")
        axis_distance = hypot(max(abs(hole.x) - span / 2, 0), hole.y)
        if radius - axis_distance - hole.radius <= limit:
            raise ValueError("All four bores must lie strictly within the capsule")
    for first, second in combinations(holes, 2):
        gap = hypot(first.x - second.x, first.y - second.y) - first.radius - second.radius
        if gap <= limit:
            raise ValueError("Bores must be disjoint")


def references(graph):
    caps = {}
    for identity, node in graph.nodes.items():
        if node.kind != 14:
            continue
        surface = graph.nodes[graph.value(node, "surface").target]
        if surface.kind == 50:
            normal = tuple(graph.value(surface, "normal"))
            if normal in ((0, 0, 1), (0, 0, -1)):
                caps[normal[2]] = identity
    if caps.keys() != {-1, 1}:
        raise ValueError("Expected two planar cap roles on the capsule")

    def tail(kinds):
        item, = [identity for identity, node in graph.nodes.items()
                 if node.kind in kinds and graph.value(node, "next").target == 0]
        return item

    return (caps[1], caps[-1]), (tail({14}), tail({50, 51}), tail({16}), tail({30, 31}))


def append_hole(graph, caps, hole, depth, tails):
    add, point_to = DRILLED["add_node"], DRILLED["point_to"]
    previous_face, previous_surface, previous_edge, previous_curve = tails
    ids = HoleNodes.at(max(graph.nodes) + 1)
    radius = hole.radius / 1000
    bottom = (hole.x / 1000, hole.y / 1000, 0.0)
    top = (bottom[0], bottom[1], depth / 1000)
    for field in ("next", "next_front"):
        point_to(graph, previous_face, field, ids.wall_face)
    add(graph, ids.wall_face, 14, shell=Role.SOLID_SHELL, front_shell=Role.VOID_SHELL,
        loop=ids.top_wall_loop, surface=ids.wall_surface, sense="+",
        previous=previous_face, previous_front=previous_face)
    point_to(graph, previous_surface, "next", ids.wall_surface)
    add(graph, ids.wall_surface, 51, owner=ids.wall_face, previous=previous_surface,
        sense="-", pvec=top, axis=(0.0, 0.0, -1.0), radius=radius, x_axis=(-1.0, 0.0, 0.0))

    sides = (
        (caps[0], ids.top_cap_loop, ids.top_cap_fin, ids.top_wall_loop, ids.top_wall_fin,
         ids.top_edge, ids.top_circle, top, "-", ids.bottom_wall_loop),
        (caps[1], ids.bottom_cap_loop, ids.bottom_cap_fin, ids.bottom_wall_loop, ids.bottom_wall_fin,
         ids.bottom_edge, ids.bottom_circle, bottom, "+", 0),
    )
    for cap, cap_loop, cap_fin, wall_loop, wall_fin, edge, circle, center, sense, following in sides:
        prior = graph.value(graph.nodes[cap], "loop").target
        point_to(graph, cap, "loop", cap_loop)
        add(graph, cap_loop, 15, face=cap, fin=cap_fin, next=prior)
        add(graph, wall_loop, 15, face=ids.wall_face, fin=wall_fin, next=following)
        add(graph, cap_fin, 17, loop=cap_loop, forward=cap_fin, backward=cap_fin,
            other=wall_fin, edge=edge, sense=sense)
        add(graph, wall_fin, 17, loop=wall_loop, forward=wall_fin, backward=wall_fin,
            other=cap_fin, edge=edge, sense="-" if sense == "+" else "+")
        add(graph, edge, 16, owner=Role.BODY, curve=circle,
            fin=wall_fin if cap == caps[0] else cap_fin, previous=previous_edge)
        point_to(graph, previous_edge, "next", edge)
        add(graph, circle, 31, owner=edge, centre=center, normal=(0.0, 0.0, 1.0),
            x_axis=(1.0, 0.0, 0.0), radius=radius, sense="+", previous=previous_curve)
        point_to(graph, previous_curve, "next", circle)
        previous_edge, previous_curve = edge, circle
    return ids.wall_face, ids.wall_surface, previous_edge, previous_curve


def partition(xt, span, radius, depth, holes):
    check_holes(span, radius, depth, holes)
    graph, _ = SLOT["generate"](xt, span, 2 * radius, depth)
    original = len(graph.nodes)
    caps, tails = references(graph)
    for hole in holes:
        tails = append_hole(graph, caps, hole, depth, tails)
    highest = max(graph.nodes)
    graph.set_value(graph.nodes[Role.BODY], "highest_node_id", highest)
    for field in ("highest_id", "current_id"):
        graph.set_value(graph.nodes[Role.WORLD], field, highest)
    payload = graph.encode(xt)
    restored = GRAPH["decode"](xt, payload)
    if len(restored.nodes) != original + 14 * len(holes) or restored.encode(xt) != payload:
        raise ValueError("First-boss graph failed typed readback")
    return graph, payload


def near(first, second):
    return isclose(first, second, abs_tol=1e-8, rel_tol=1e-10)


def compare(original, candidate, dims, holes):
    if not (candidate.isValid() and len(candidate.Solids) == 1 and candidate.Solids[0].isClosed()):
        raise ValueError("The re-read exact body must be one closed valid solid")
    if len(candidate.Faces) != 10 or not near(candidate.Volume, original.Volume):
        raise ValueError("The independent body's topology or volume differs")
    caps = [face for face in candidate.Faces if isinstance(face.Surface, Part.Plane) and len(face.Wires) == 5]
    if len(caps) != 2:
        raise ValueError("Expected all four hole loops on each cap")
    carriers = [face.Surface for face in candidate.Faces if isinstance(face.Surface, Part.Cylinder)]
    if len(carriers) != 6:
        raise ValueError("Expected two capsule and four bore cylindrical surfaces")
    for hole in holes:
        matches = [surface for surface in carriers if near(surface.Center.x, hole.x)
                   and near(surface.Center.y, hole.y) and near(surface.Radius, hole.radius)]
        if len(matches) != 1 or any(candidate.isInside(
                App.Vector(hole.x, hole.y, plane * dims.depth), 1e-7, False) for plane in (.15, .5, .85)):
            raise ValueError("The exact analytic body lost a through-bore")
    remaining = original.cut(candidate).Volume + candidate.cut(original).Volume
    if remaining >= 1e-7:
        raise ValueError(f"Unexpected symmetric-difference volume: {remaining} mm³")
    return remaining


def run(source, output, base, bore_radius=None):
    if App.GuiUp or output.suffix.casefold() != ".x_b" or output.exists():
        raise ValueError("Use the headless runtime and a new .x_b output")
    sys.path.insert(0, str(base))
    from swfiles.sw2fc.convert import convert

    original_hash = sha256(source.read_bytes()).hexdigest()
    sys.addaudithook(CHECKPOINT["_blocked"])
    doc = App.openDocument(str(source))
    try:
        if bore_radius is not None:
            names = {item.Name: index for index, item in enumerate(doc.Sketch1.Constraints) if item.Name}
            doc.Sketch1.setDatum(names["BoreRadius"], App.Units.Quantity(f"{bore_radius} mm"))
        doc.recompute()
        dims, holes = measurements(doc)
        xt = GRAPH["load_xt"](base / "swfiles/sw2fc/xt.py")
        graph, payload = partition(xt, dims.span, dims.radius, dims.depth, holes)
        DRILLED["write_artifacts"](xt, graph, payload, output, None)
        results, _receipt = convert(str(output))
        (_, candidate, kind), = results
        original = doc.BossExtrude1.Shape
        delta = compare(original, candidate, dims, holes)
        print(f"Exact source driving dimensions and pad: {dims}")
        print(f"Circle centers and radii taken from the FCStd geometry: {holes}")
        print(f"Headless FreeCAD independent re-read: {kind}, one valid closed solid, {len(candidate.Faces)} faces, "
              f"{candidate.Volume:.12g} mm³, symmetric difference {delta:.12g} mm³.")
    finally:
        App.closeDocument(doc.Name)
    if sha256(source.read_bytes()).hexdigest() != original_hash:
        raise ValueError("The tutorial checkpoint changed")
    print("PASS exact neutral geometry with no native history conversion")


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--source", type=Path, default=DEFAULT_INPUT)
    parser.add_argument("--base", type=Path, default=BASE)
    parser.add_argument("--bore-radius", type=float, help="Set the common driving bore radius in memory, in mm")
    args = parser.parse_args()
    run(args.source.resolve(), args.output.resolve(), args.base.resolve(), args.bore_radius)
