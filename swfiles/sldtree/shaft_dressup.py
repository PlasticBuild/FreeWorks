# SPDX-License-Identifier: LGPL-2.1-or-later
"""Identify the measured coaxial shaft's three native edge operations."""

from math import dist, isclose, pi, sqrt
from struct import error as StructError, unpack_from

from .selections import _MARKER


HISTORY = "Contents/Config-42-ResolvedFeatures"
PARTITION = "Contents/Config-42-Partition"
ROSTER = (
    ("Sketch1", 5, "ProfileFeature"), ("Base-Extrude", 6, "Extrusion"),
    ("Sketch3", 8, "ProfileFeature"), ("Boss-Extrude1", 9, "Extrusion"),
    ("Sketch4", 10, "ProfileFeature"), ("Cut-Extrude1", 11, "Cut"),
    ("Fillet1", 12, "Fillet"), ("Fillet2", 13, "Fillet"),
    ("Sketch5", 14, "ProfileFeature"), ("Cut-Extrude2", 15, "Cut"),
    ("Sketch7", 17, "ProfileFeature"), ("Cut-Extrude3", 18, "Cut"),
    ("Chamfer1", 19, "Chamfer"),
)
DRESSUPS = ("Fillet1", "Fillet2", "Chamfer1")
SELECTOR_LAYOUTS = (
    (0x55, 0x8043, 0x8035, 0x4D),
    (0x4B, 0x8035, 0x803E, 0x4F),
)


def inner_centre(small, large, shoulder, radius):
    """Place the inner round's endpoint at the shoulder rim."""
    if not 0 < large - small < radius:
        raise ValueError("The inner blend requires a radius wider than the shoulder")
    radial = small + radius
    return radial, shoulder + sqrt(radius**2 - (large - radial)**2)


def blend_centres(small, large, shoulder, inner, outer):
    """Set the second round tangent to the first round and the collar."""
    x1, y1 = inner_centre(small, large, shoulder, inner)
    if not 0 < outer < large:
        raise ValueError("The outer blend radius exceeds the collar")
    x2 = large - outer
    y2 = y1 - sqrt((inner + outer)**2 - (x1 - x2)**2)
    if not 0 < y2 < shoulder:
        raise ValueError("The outer round has no supported tangency below the shoulder")
    return (x1, y1), (x2, y2)


def _near(left, right):
    return isclose(left, right, rel_tol=0., abs_tol=1e-11)


def _selectors(payload, owners, epochs, layout):
    """Identify each selecting vector separately from the repeated face caches."""
    first_code, first_alias, second_alias, later_family = layout

    def markers(name):
        start, end = owners[name]
        return [offset for offset in range(start + 12, end - 98)
                if payload.startswith(_MARKER, offset)
                and payload[offset - 12:offset - 4] == b"\x04\0\0\0\0\x02\0\0"]

    for name, code, alias, family, selected in (
            ("Fillet1", first_code, first_alias, 0x3A, 0x1B6),
            ("Fillet2", 0x5A, second_alias, later_family, 0x1F4)):
        matches = 0
        for offset in markers(name):
            header = unpack_from("<6HIII", payload, offset + 16)
            if header != (0, code, alias, 0x13E, 0x8037, family, 9, epochs[9], 1):
                continue
            values = unpack_from("<4I", payload, offset + 40)
            if name == "Fillet1":
                if values[:2] != (0xFFFFFFFF, selected | (selected << 16)):
                    continue
            elif values[:2] != (selected | (selected << 16), 0):
                continue
            matches += 1
        if matches != 1:
            return False

    matches = 0
    for offset in markers("Chamfer1"):
        first = unpack_from("<HHHHHIII", payload, offset + 16)
        if first != (0, first_alias, 0x10D, 0x8037, later_family, 6, epochs[6], 1):
            continue
        if unpack_from("<I", payload, offset + 38)[0] != 0xFFFFFFFF:
            continue
        second = unpack_from("<4HIII", payload, offset + 42)
        third = unpack_from("<4HIII", payload, offset + 62)
        if (second, third) == ((second_alias, 0x10D, 0x8037, later_family, 6, epochs[6], 1),
                               (second_alias, 0x2DF, 0x8037, later_family, 18, epochs[18], 1)):
            matches += 1
    return matches == 1


def _analytic_bindings(stream, features):
    from ..native_full_revolve_topology import attributes, reference, value
    from ..native_patterned_cut_radius_geometry import reader, xt
    from ..sw2fc.partition import sections

    primary, *_ = sections(stream)
    graph = reader()["decode"](xt, primary)
    surfaces, epochs = {}, {}
    face_nodes = [node for node, item in graph.nodes.items() if item.kind == 14]
    if len(face_nodes) != 13:
        return None
    for node in face_nodes:
        producer, _ = attributes(graph, node)["FACE_ID_2001"]
        cat, owner, stamp, scope, local, *_ = producer
        if scope != 0 or epochs.setdefault(owner, stamp) != stamp or (cat, owner, local) in surfaces:
            return None
        surface = reference(graph, node, "surface")
        if reference(graph, surface, "owner") != node:
            return None
        surfaces[cat, owner, local] = surface

    shaft, collar, inside, outside, cone, end, flat = (
        surfaces[key] for key in ((74, 6, 1), (74, 9, 1), (72, 12, 1), (72, 13, 1),
                                  (72, 19, 1), (40, 6, 1), (74, 18, 1))
    )
    if [graph.nodes[s].kind for s in (shaft, collar, inside, outside, cone, end, flat)] != [51, 51, 54, 54, 52, 50, 50]:
        return None
    get = lambda node, key: value(graph, node, key)
    if (not all(dist(get(s, "axis"), (0, -1, 0)) < 1e-10 for s in (shaft, collar, inside, outside, cone))
            or not all(_near(get(s, "pvec")[0], 0) and _near(get(s, "pvec")[2], 0)
                       for s in (shaft, collar, cone, end))
            or dist(get(end, "normal"), (0, 1, 0)) > 1e-10
            or dist(get(flat, "normal"), (1, 0, 0)) > 1e-10):
        return None
    first, second, chamfer = (features[name] for name in DRESSUPS)
    small, large = (get(s, "radius") for s in (shaft, collar))
    shoulder, top = (get(s, "pvec")[1] for s in (collar, end))
    radius1, radius2 = first["radius"] / 1000, second["radius"] / 1000
    distance = chamfer["distance"] / 1000
    if not (0 < small < large and 0 < shoulder < top and 0 < distance < small):
        return None
    centres = blend_centres(small, large, shoulder, radius1, radius2)
    for surface, radius, (radial, axial) in zip((inside, outside), (radius1, radius2), centres, strict=True):
        if (not _near(get(surface, "minor_radius"), radius) or not _near(get(surface, "major_radius"), radial)
                or dist(get(surface, "centre"), (0, axial, 0)) > 1e-11):
            return None
    if (not _near(get(cone, "radius"), small - distance) or not _near(get(cone, "pvec")[1], top)
            or not _near(get(cone, "sin_half_angle"), get(cone, "cos_half_angle"))
            or not _near(chamfer["angle"], pi / 4)):
        return None
    return epochs


def annotate(tree, streams, resolved, names):
    """Mark only a shaft whose selection vectors and measured face owners agree."""
    if resolved is None or resolved[0] != HISTORY or PARTITION not in streams:
        return
    modeled = [item for item in tree["features"] if item.get("kind") != "plane"]
    roster = tuple((item["name"], item["type"]) for item in modeled)
    if roster != tuple((name, kind) for name, _, kind in ROSTER) or any(row.get("suppressed") for row in modeled):
        return
    payload = resolved[1]
    ordered = sorted((record for record in names if record.object_id is not None), key=lambda row: row.offset)
    windows = {row.value: (row.offset, ordered[index+1].offset if index+1 < len(ordered) else len(payload))
               for index, row in enumerate(ordered)}
    observed = tuple((row.value, row.object_id) for row in ordered if row.value in {item[0] for item in ROSTER})
    if observed != tuple((name, identity) for name, identity, _ in ROSTER):
        return
    features = {feature["name"]: feature for feature in modeled}
    try:
        epochs = _analytic_bindings(streams[PARTITION], features)
        if epochs is None or sum(_selectors(payload, windows, epochs, layout) for layout in SELECTOR_LAYOUTS) != 1:
            return
    except (ArithmeticError, IndexError, KeyError, StructError, ValueError):
        return
    for name, role in zip(DRESSUPS, ("inner", "outer", "chamfer"), strict=True):
        features[name]["native_shaft_dressup"] = role
        features[name]["native_object_id"] = next(identity for label, identity, _ in ROSTER if label == name)
    tree["errors"] = [row for row in tree["errors"] if not (
        row["where"] in DRESSUPS and row["error"].endswith("unsupported or ambiguous framing")
        or row["where"] == HISTORY and any(row["error"].startswith(name + ": no native edge reference") for name in DRESSUPS)
    )]
