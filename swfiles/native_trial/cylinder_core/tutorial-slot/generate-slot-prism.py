"""Generate the exact analytic Parasolid geometry of a centered straight slot and pad."""

from argparse import ArgumentParser
from math import isfinite
from pathlib import Path
from runpy import run_path
import sys


WORK = Path(__file__).resolve().parent.parent
BOX = run_path(str(WORK / "history-structure-expansion/rectangle/generate-box.py"))
DRILLED = run_path(str(WORK / "generate-parasolid-13006-drilled-cylinder.py"))
CYLINDER, GRAPH = BOX["CYLINDER"], BOX["GRAPH"]
Reference, Node = GRAPH["Reference"], GRAPH["Node"]


def anchored_fields(graph, node):
    return {name: graph.value(node, name).target for name in ("owner", "next", "previous")}


def replace_analytic(graph, xt, old, kind, operands):
    identity = old.identity.target
    schema = graph.schemas.setdefault(kind, CYLINDER["make_schema"](xt, kind))
    defaults = {"p": 0, "d": 0, "u": 0, "l": 0, "f": None}
    fields = anchored_fields(graph, old) | operands | {"node_id": identity}
    values = []
    for name, cell, count, transmit in schema.fields:
        if count != 1 or not transmit:
            raise ValueError(f"Unexpected non-scalar analytic field {name}")
        value = fields.pop(name, defaults.get(cell))
        values.append(Reference(value) if cell == "p" else value)
    if fields:
        raise ValueError(f"Unexpected analytic inputs {fields}")
    graph.nodes[identity] = Node(kind, old.identity, None, values)


def endpoints(graph, edge):
    fin = graph.nodes[graph.value(edge, "fin").target]
    other = graph.nodes[graph.value(fin, "other").target]
    ends = []
    for current in (fin, other):
        vertex = graph.nodes[graph.value(current, "vertex").target]
        point = graph.nodes[graph.value(vertex, "point").target]
        ends.append(graph.value(point, "pvec"))
    return ends


def generate(xt, span, width, depth):
    """Return a typed graph and version-13006 partition from millimetre inputs."""
    if not all(isfinite(value) and value > 1e-5 for value in (span, width, depth)):
        raise ValueError("Positive finite slot dimensions above model resolution are required")
    rectangular = BOX["generate"](xt, span, width, depth)
    graph = GRAPH["decode"](xt, rectangular)
    half, radius = span / 2000, width / 2000
    for node in graph.nodes.values():
        if node.kind in (29, 30, 50):
            x, y, z = graph.value(node, "pvec")
            graph.set_value(node, "pvec", (x - half, y - radius, z))

    # The end faces share the prism's original loops, but their carriers become half cylinders.
    for plane in tuple(node for node in graph.nodes.values() if node.kind == 50):
        normal = graph.value(plane, "normal")
        if abs(normal[0]) == 1:
            x, _, _ = graph.value(plane, "pvec")
            replace_analytic(graph, xt, plane, 51, {"sense": "+", "pvec": (x, 0.0, 0.0),
                               "axis": (0.0, 0.0, 1.0), "radius": radius, "x_axis": (1.0, 0.0, 0.0)})

    # Replace the upper/lower end chords with circles whose positive sense follows the outward half.
    for edge in (node for node in graph.nodes.values() if node.kind == 16):
        first, second = endpoints(graph, edge)
        if first[0] != second[0] or first[2] != second[2] or first[1] == second[1]:
            continue
        x, z = first[0], first[2]
        direction = 1.0 if x > 0 else -1.0
        line = graph.nodes[graph.value(edge, "curve").target]
        replace_analytic(graph, xt, line, 31, {"sense": "+", "centre": (x, 0.0, z),
                           "normal": (0.0, 0.0, direction), "x_axis": (1.0, 0.0, 0.0), "radius": radius})

    payload = graph.encode(xt)
    reopened = GRAPH["decode"](xt, payload)
    limits = {31: 4, 51: 2, 14: 6, 16: 12}
    if any(sum(node.kind == kind for node in reopened.nodes.values()) != count for kind,count in limits.items()):
        raise ValueError("The slot prism lost an intended analytic carrier or topology node")
    if reopened.encode(xt) != payload:
        raise ValueError("The generated slot failed typed re-reading")
    return graph, payload


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("schema", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--carrier", type=Path)
    parser.add_argument("--span", type=float, default=24.0)
    parser.add_argument("--width", type=float, default=10.0)
    parser.add_argument("--depth", type=float, default=12.0)
    options = parser.parse_args()
    sys.addaudithook(CYLINDER["block_cad_sources"])
    xt = GRAPH["load_xt"](options.schema)
    graph, raw = generate(xt,options.span,options.width,options.depth)
    DRILLED["write_artifacts"](xt,graph,raw,options.output,options.carrier)
