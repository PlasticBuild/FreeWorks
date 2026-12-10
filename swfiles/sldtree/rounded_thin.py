# SPDX-License-Identifier: LGPL-2.1-or-later
"""Qualify an open, one-sided extrusion with native automatic corner rounds."""

from math import dist, isclose
from struct import unpack_from

from .archive import read_classes


_TOLERANCE = 1e-7


def _dot(left, right):
    return sum(a * b for a, b in zip(left, right, strict=True))


def _shift(point, origin):
    return tuple(a - b for a, b in zip(point, origin, strict=True))


def _scalar(names_by_offset, scalars, start, end, name):
    candidates = [scalar for scalar in scalars if start < scalar.name_offset < end
                  and names_by_offset[scalar.name_offset].value == name]
    return candidates[0] if len(candidates) == 1 else None


def _thin_ownership(payload, classes, names, scalars, feature, bounds):
    start, end = bounds
    declared = classes.get(start - 19)
    thin = [offset for offset, kind in classes.items() if start < offset < end and kind == "moThinSpec_c"]
    radius = [offset for offset, kind in classes.items() if start < offset < end and kind == "ThreeDRadiusDim_c"]
    if declared != "moExtruThin_c" or len(thin) != 1 or len(radius) != 1:
        return None
    thickness = _scalar(names, scalars, thin[0], radius[0], "D5")
    corner = _scalar(names, scalars, radius[0], end, "D7")
    if (thickness is None or corner is None or min(thickness.value, corner.value) <= 0.
            or not isclose(feature["thin"]["thickness"], 1000. * thickness.value, abs_tol=_TOLERANCE)):
        return None
    # The radial parameter belongs to the third ThinSpec dimension object.
    if corner.name_offset != radius[0] + 29 or "moDisplayRadialDim_c" not in {
            kind for offset, kind in classes.items() if thin[0] < offset < radius[0]}:
        return None
    return thickness.value, corner.value


def _thin_side(stream, owner, sketch, thickness, radius):
    from ..native_full_revolve_topology import attributes, reference, value
    from ..native_patterned_cut_radius_geometry import reader, xt
    from ..sw2fc.partition import sections

    primary, *_ = sections(stream)
    graph = reader()["decode"](xt, primary)
    planes, rounds = {}, {}
    for node, item in graph.nodes.items():
        if item.kind != 14:
            continue
        role = attributes(graph, node).get("FACE_ID_2001")
        if not role:
            continue
        category, producer, epoch, scope, local_id, *_ = role[0]
        if producer != owner or scope != 0 or category not in (74, 78):
            continue
        surface = reference(graph, node, "surface")
        kind = graph.nodes[surface].kind
        bank = planes if kind == 50 else rounds if kind == 51 else None
        if bank is None:
            continue
        pair = bank.setdefault((epoch, local_id), {})
        if category in pair:
            return None
        pair[category] = surface

    transform = sketch["to_model"]
    origin = [x / 1000. for x in transform["origin"]]
    u = transform["rotation"][:3]
    v = transform["rotation"][3:6]
    to_model = lambda x, y: tuple(a + (x * b + y * c) / 1000. for a, b, c in zip(origin, u, v, strict=True))
    def near(a, b):
        return isclose(a, b, rel_tol=0., abs_tol=_TOLERANCE / 1000.)

    sides = []
    for segment in sketch["segments"]:
        a, b = segment["start"], segment["end"]
        start, finish = to_model(*a[:2]), to_model(*b[:2])
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = dist(start, finish) * 1000.
        if length < _TOLERANCE:
            return None
        left = tuple((-dy * x + dx * y) / length for x, y in zip(u, v, strict=True))
        matches = []
        for pair in planes.values():
            if pair.keys() != {74, 78}:
                continue
            source, offset = pair[74], pair[78]
            plane = value(graph, source, "pvec")
            normal = value(graph, source, "normal")
            other_normal = value(graph, offset, "normal")
            displacement = _dot(_shift(value(graph, offset, "pvec"), plane), left)
            if (near(_dot(_shift(start, plane), normal), 0.) and near(_dot(_shift(finish, plane), normal), 0.)
                    and near(abs(_dot(normal, other_normal)), 1.) and near(abs(displacement), thickness)):
                matches.append(displacement > 0.)
        if len(matches) != 1:
            return None
        sides.extend(matches)

    proved_rounds = 0
    for pair in rounds.values():
        if pair.keys() != {74, 78}:
            continue
        inside, outside = pair[74], pair[78]
        if (near(value(graph, inside, "radius"), radius)
                and near(value(graph, outside, "radius"), radius + thickness)
                and near(dist(value(graph, inside, "pvec"), value(graph, outside, "pvec")), 0.)):
            proved_rounds += 1
    if len(set(sides)) != 1 or proved_rounds != len(sketch["segments"]) - 1:
        return None
    return sides[0]


def _next_cut(payload, classes, bounds):
    start, end = bounds
    if classes.get(start - 13) != "moCut_c":
        return False
    matches = []
    for offset in range(start, end - 110):
        if (unpack_from("<H", payload, offset)[0] & 0x8000
                and payload[offset + 2:offset + 18] == b"\0\0\1" + bytes(13)
                and unpack_from("<II", payload, offset + 18) == (2, 0)
                and payload[offset + 26:offset + 34] == b"\0\0\0\0\1\0\0\1"
                and payload[offset + 104] == 0x24 and payload[offset + 105] == 0x81):
            matches.append(offset)
    return len(matches) == 1


def annotate(tree, streams, resolved, names, scalars):
    """Bind radius, offset side and a compact Through Next from the same native body."""
    stream, payload = resolved
    by_offset = {name.offset: name for name in names}
    by_label = {name.value: name for name in names if name.object_id}
    classes = dict(read_classes(payload))
    features = tree["features"]
    for index, feature in enumerate(features):
        if feature.get("type") != "ExtruThin" or feature.get("end") != "mid_plane" or not feature.get("thin"):
            continue
        if not feature["parents"] or index < 1:
            continue
        sketch = features[index - 1]
        if sketch["name"] not in feature["parents"]:
            continue
        profile = sketch.get("sketch", {})
        segments = profile.get("segments", ())
        if not 2 <= len(segments) <= 32 or any(s["kind"] != "line" or s.get("construction") for s in segments):
            continue
        owner = by_label.get(feature["name"])
        if owner is None:
            continue
        end = min((record.offset for record in by_label.values() if record.offset > owner.offset), default=len(payload))
        sizes = _thin_ownership(payload, classes, by_offset, scalars, feature, (owner.offset, end))
        if sizes is None:
            continue
        try:
            side = _thin_side(streams[stream.replace("-ResolvedFeatures", "-Partition")], owner.object_id, profile, *sizes)
        except (AttributeError, KeyError, IndexError, ValueError):
            continue
        if side is None:
            continue
        feature["thin"].update(rounded_left=side, corner_radius=1000. * sizes[1])
        if index + 2 >= len(features):
            continue
        hole, cut = features[index + 1:index + 3]
        hole_segments = hole.get("sketch", {}).get("segments", ())
        if (hole["name"] not in cut["parents"] or cut.get("type") != "Cut" or cut.get("end") not in (None, "through_next")
                or len(hole_segments) != 1 or not hole_segments[0].get("full_circle")):
            continue
        consumer = by_label.get(cut["name"])
        if consumer is None:
            continue
        end = min((record.offset for record in by_label.values() if record.offset > consumer.offset), default=len(payload))
        if _next_cut(payload, classes, (consumer.offset, end)):
            cut.update(end="through_next", rounded_thin_through_next=True, parents=[hole["name"], feature["name"]])
            tree["errors"] = [entry for entry in tree["errors"] if entry["where"] != f"operation feature {consumer.offset}"
                              or entry["error"] not in ("operation has no supported native witness",
                                                        "compact end-spec layout is incomplete or unsupported")]
