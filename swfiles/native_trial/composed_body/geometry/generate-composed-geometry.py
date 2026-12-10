# SPDX-License-Identifier: LGPL-2.1-or-later
"""Construct the measured three-body topology with a variable drilled rectangle."""

from collections import Counter
from functools import lru_cache
import json
from math import isfinite
from pathlib import Path
from runpy import run_path
from struct import pack
from zlib import compress


HERE = Path(__file__).resolve().parent
EDGE_CLEARANCE_M = 1e-6


@lru_cache(maxsize=1)
def resources():
    codec = run_path(str(HERE.parents[1] / "parasolid-13006-graph.py"))
    with (HERE / "three-body-topology.json").open(encoding="ascii") as stream:
        topology = json.load(stream)
    schemas = {int(kind): codec["Schema"](tuple(tuple(field) for field in fields), bytes.fromhex(descriptor))
               for kind, (descriptor, fields) in topology["schemas"].items()}
    return codec, topology, schemas


def check_parameters(depth_m, translation_m, factor, width_m, height_m, bore_center_m, bore_radius_m):
    if (not isfinite(depth_m) or depth_m <= EDGE_CLEARANCE_M
            or not isfinite(factor) or not 1. <= factor <= 1.625):
        raise ValueError("Expected a positive blind Pad depth and uniform Scale in the measured range")
    if len(bore_center_m) != 2 or not all(map(isfinite, (width_m, height_m, bore_radius_m, *bore_center_m))):
        raise ValueError("Expected finite rectangle and bore dimensions")
    x, y = bore_center_m
    edge = min(x, width_m - x, y, height_m - y) - bore_radius_m
    if bore_radius_m <= EDGE_CLEARANCE_M or edge <= EDGE_CLEARANCE_M:
        raise ValueError("The bore must stay strictly inside all four sides with clearance")
    if len(translation_m) != 3 or not all(map(isfinite, translation_m)):
        raise ValueError("Expected finite Copy XYZ translation")
    tx, ty, tz = translation_m
    if tx - 2 * width_m <= EDGE_CLEARANCE_M:
        raise ValueError("Copy X must leave clearance beyond the retained seed")
    if not all(isfinite(coordinate * factor) for coordinate in
               (tx, ty, ty + height_m, tz, tz + depth_m, height_m, depth_m)):
        raise ValueError("The scaled body positions must be finite")


def position(role, ix, iy, iz, slots, translation_m, factor):
    x = slots[0][ix]
    y = slots[1][iy]
    z = slots[2][iz]
    if role == "seed":
        coords = x, y, z
    elif role == "reflected":
        coords = -x, y, z
    elif role == "reflected_copy":
        tx, ty, tz = translation_m
        coords = -x + tx, y + ty, z + tz
    else:
        raise ValueError("Unexpected analytic body role")
    return [coordinate * factor for coordinate in coords]


def graph_for(depth_m, translation_m, factor, *, width_m=.030, height_m=.020,
              bore_center_m=None, bore_radius_m=.003):
    """Instantiate native topology references and calculate every position in metres."""
    if bore_center_m is None:
        bore_center_m = width_m / 2, height_m / 2
    check_parameters(depth_m, translation_m, factor, width_m, height_m, bore_center_m, bore_radius_m)
    center_x, center_y = bore_center_m
    slots = (0., center_x, width_m), (0., center_y, height_m), (0., depth_m)
    radius = bore_radius_m * factor
    codec, topology, schemas = resources()
    Reference, Node, Graph = (codec[name] for name in ("Reference", "Node", "Graph"))
    position_fields = topology["analytic_position_fields"]
    nodes = {}
    found = Counter()
    for identity, kind, length, stored in topology["nodes"]:
        values = []
        for (name, type_name, count, _), value in zip(schemas[kind].fields, stored, strict=True):
            if type_name == "p":
                value = Reference(value) if count == 1 else [Reference(item) for item in value]
            elif name == position_fields.get(str(kind)):
                role, ix, iy, iz = value
                value = position(role, ix, iy, iz, slots, translation_m, factor)
                found[role] += 1
            elif value == "bore_radius":
                value = radius
            values.append(value)
        if identity in nodes:
            raise ValueError("Duplicate typed topology identity")
        nodes[identity] = Node(kind, Reference(identity), length, values)
    if len(nodes) != 532 or found != {"seed": 29, "reflected": 29, "reflected_copy": 29}:
        raise ValueError("Expected the three measured seven-face topology roles")
    return Graph(topology["description"], topology["schema_name"], topology["maximum_type"], schemas, nodes, b"")


def primary(xt, depth_m, translation_m, factor, **section):
    graph = graph_for(depth_m, translation_m, factor, **section)
    codec, _, _ = resources()
    data = graph.encode(xt)
    decoded = codec["decode"](xt, data)
    if decoded.nodes != graph.nodes or decoded.encode(xt) != data:
        raise ValueError("Generated typed primary failed byte round trip")
    return data


def frame(xt, depth_m, translation_m, factor, *, width_m=.030, height_m=.020,
          bore_center_m=None, bore_radius_m=.003):
    """Write one native compressed primary Partition frame, with no old kernel delta."""
    codec, _, _ = resources()
    raw = primary(xt, depth_m, translation_m, factor, width_m=width_m, height_m=height_m,
                  bore_center_m=bore_center_m, bore_radius_m=bore_radius_m)
    zipped = compress(raw, 9)
    return (pack("<I", 32 + len(zipped)) + codec["ZLB_GUID"]
            + pack("<II", len(raw), len(zipped)) + zipped + bytes(8))
