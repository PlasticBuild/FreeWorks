# SPDX-License-Identifier: LGPL-2.1-or-later
"""Angle-only changes to the measured 2021 annular-sector Revolve feature."""

import json
from collections import Counter
from hashlib import sha256
from math import cos, degrees, hypot, isclose, pi, radians, sin
from struct import error as StructError
from struct import pack_into, unpack_from
from zlib import decompressobj
from zlib import error as ZlibError

from .native_body_position import (
    CONFIG,
    HEADER,
    HISTORY,
    KEYWORDS,
    LIGHTWEIGHT,
    PARTITION,
    codecs,
    near,
    require,
)
from .native_partial_revolve_parameters import Sweep, edit_keywords
from .native_patterned_cut_radius_rollback import GUID, frame
from .native_revolve_archive import without_graphics
from .native_revolution_angle_record import read_angle, rewrite_partial
from .sldtree.archive import read_classes, read_names, read_scalars
from .sw2fc import xt

STATE = "FreeWorksPublicAnnularRevolve"
SCHEMA = "SCH_3201255_32001_13006"
GRAPHICS = {"Contents/DisplayLists", "Preview", "PreviewPNG", "_DL_VERSION_14000/DLUpdateStamp"}


def _history(raw):
    classes = dict(read_classes(raw))
    ends = [i for i, c in classes.items() if c == "moRevEndSpec_c"]
    revolutions = [i for i, c in classes.items() if c == "moRevolution_c"]
    require(len(ends) == len(revolutions) == 1, "Expected a single native reversible angular feature")
    (base,) = ends
    require(
        all(
            classes.get(base + d) == n
            for d, n in (
                (-245, "moLineRef_w"),
                (72, "moDisplayAngularDim_c"),
                (655, "moFeatureDimHandle_c"),
                (784, "AngleDim_c"),
                (804, "moAngleParameter_c"),
            )
        ),
        "Unknown 2021 angular record framing",
    )
    names = read_names(raw)
    owners = [n for n in names if n.offset == revolutions[0] + 20 and n.object_id]
    rows = [
        s
        for s in read_scalars(raw, names)
        if s.name_offset == base + 828 and s.offset == base + 860 and s.object_id
    ]
    require(
        len(owners) == len(rows) == 1 and any(n.offset == base + 828 and n.value == "D1" for n in names),
        "The native Revolve angle is not uniquely bound",
    )
    current = rows[0].value
    require(85 <= degrees(current) <= 95, "Unmeasured annular sector angle")
    scale = unpack_from("<d", raw, base + 860 + 71)[0]
    sign = 1 if scale > 0 else -1
    return Sweep(base, owners[0].object_id, owners[0].value, current), sign


def _operands(angle, sign):
    """Angular dimension, its drawing strokes, chord length and display orientation."""
    return {
        0: angle,
        55: 0.001 * cos(angle),
        71: sign * 0.001 * sin(angle),
        343: 0.001 * (cos(angle) - 1),
        351: 0.001 * sin(angle),
        513: 0.002 * sin(angle / 2),
        537: angle,
        962: -cos(angle),
        970: -sin(angle),
    }


def _edit_history(raw, sweep, sign, angle):
    offset = sweep.end_spec + 860
    original = _operands(sweep.radians, sign)
    require(
        all(near(unpack_from("<d", raw, offset + d)[0], v) for d, v in original.items()),
        "The typed 2021 angular caches disagree with D1",
    )
    owner = read_angle(raw, feature_id=sweep.feature_id)
    require((owner.end_spec, owner.name, owner.radians) ==
            (sweep.end_spec, sweep.feature_name, sweep.radians),
            "The native angular dimension no longer belongs to the selected feature")
    return rewrite_partial(raw, owner, angle)


def _split(raw):
    frames = []
    start = 0
    while start < len(raw):
        require(
            start + 36 <= len(raw) and raw[start + 4 : start + 20] == GUID, "Invalid 2021 partition frame"
        )
        (length,) = unpack_from("<I", raw, start)
        expanded, compressed = unpack_from("<II", raw, start + 20)
        end = start + length + 4
        require(
            length == compressed + 32
            and end <= len(raw)
            and raw[end - 8 : end] == bytes(8)
            and 0 < expanded <= 65536,
            "Invalid 2021 frame bounds",
        )
        decoder = decompressobj()
        data = decoder.decompress(raw[start + 28 : end - 8], expanded + 1)
        require(
            len(data) == expanded and decoder.eof and not decoder.unused_data and len(frames) < 2,
            "Unexpected native graph or journal",
        )
        frames.append((start, end, data))
        start = end
    require(
        len(frames) == 2 and b"(deltas) created by modeller version 3201255" in frames[1][2][:80],
        "Expected 2021 annular sector rollback journal",
    )
    return frames


def _edit_partition(raw, old, new, sign):
    """Rotate the terminal radial cap and its incident boundaries about sketch Y."""
    primary, journal = _split(raw)
    api = codecs()[1]
    graph = api["decode"](xt, primary[2])
    require(
        graph.schema_name == SCHEMA
        and not graph.footer
        and len(graph.nodes) == 161
        and graph.encode(xt) == primary[2],
        "Unknown annular sector Parasolid layout",
    )
    counts = Counter(n.kind for n in graph.nodes.values())
    require(
        tuple(counts[k] for k in (12, 14, 16, 18, 29, 30, 31, 50, 51)) == (1, 6, 12, 8, 8, 8, 4, 4, 2),
        "Expected a six-face annular sector with twelve edges",
    )
    dx, dz = cos(old), sign * sin(old)
    delta = new - old

    def rotate(v):
        x, y, z = v
        return [cos(delta) * x - sign * sin(delta) * z, y, sign * sin(delta) * x + cos(delta) * z]

    ends = Counter()
    for node in graph.nodes.values():
        if node.kind not in (29, 30, 50):
            continue
        v = graph.value(node, "pvec")
        radius = hypot(v[0], v[2])
        if (
            (near(radius, 0.01) or near(radius, 0.02))
            and near(v[0], radius * dx)
            and near(v[2], radius * dz)
        ):
            require(near(v[1], 0) or near(v[1], 0.01), "Wrong sector height")
            ends[node.kind] += 1
            graph.set_value(node, "pvec", rotate(v))
            if node.kind == 30:
                graph.set_value(node, "direction", rotate(graph.value(node, "direction")))
        elif node.kind == 50:
            normal = graph.value(node, "normal")
            if abs(normal[0]) > 0.9 and near(normal[1], 0) and near(normal[0] * dx + normal[2] * dz, 0):
                for name in ("normal", "x_axis"):
                    graph.set_value(node, name, rotate(graph.value(node, name)))
                ends["radial cap"] += 1
    require(ends == {29: 4, 30: 4, 50: 2, "radial cap": 1}, "Ambiguous terminal sketch cap or edges")
    encoded = graph.encode(xt)
    require(api["decode"](xt, encoded).encode(xt) == encoded, "Annular sector graph failed exact reparse")
    return frame(encoded) + raw[journal[0] :]


def _bounds(angle, sign):
    """Tight solid bounds and orthographic bounds including the sketch centerline."""
    c = cos(angle)
    xmin = (0.01 if c >= 0 else 0.02) * c
    xmax = 0.02
    zfar = 0.02 * (sin(angle) if angle < pi / 2 else 1) * sign
    zmin, zmax = sorted((0.0, zfar))

    def box(axes):
        centers = [(lo + hi) / 2 for lo, hi in axes]
        return tuple(
            centers
            + [hi for _, hi in axes]
            + [lo for lo, _ in axes]
            + [hypot(*[(hi - lo) / 2 for lo, hi in axes])]
        )

    def padded(lo, hi):
        mid = (lo + hi) / 2
        rad = 0.55 * (hi - lo)
        return mid - rad, mid + rad

    x, z = padded(xmin, xmax), padded(zmin, zmax)
    y = padded(0, 0.06477204269630063)
    zero = (0.0, 0.0)
    return (
        box(((xmin, xmax), (0.0, 0.01), (zmin, zmax))),
        box((x, y, zero)),
        box((x, zero, z)),
        box((zero, y, z)),
    )


def _edit_bounds(streams, history, old, new, sign):
    before, after = _bounds(old, sign), _bounds(new, sign)
    lw = streams[LIGHTWEIGHT]
    header = streams[HEADER]
    config = streams[CONFIG]
    require(
        len(lw) == 1429
        and header == streams["Header2"]
        and header[-124:-44] == lw[4:84]
        and config.count(lw[4:84]) == 1,
        "Unexpected tight annular model bounds",
    )

    def patch(buf, pos, original, updated):
        observed = unpack_from("<10d", buf, pos)
        require(
            all(near(v, w) for v, w in zip(observed, original, strict=True)),
            "Unexpected cached 2021 bounds",
        )
        for k, (v, w) in enumerate(zip(original, updated, strict=True)):
            if not near(v, w):
                pack_into("<d", buf, pos + 8 * k, w)

    new_header, new_config, new_lw = map(bytearray, (header, config, lw))
    for buffer, at in ((new_header, len(header) - 124), (new_config, config.index(lw[4:84])), (new_lw, 4)):
        patch(buffer, at, before[0], after[0])

    plane_owners = {n.object_id: n.offset for n in read_names(history) if n.object_id in (2, 3, 4)}
    require(len(plane_owners) == 3, "Missing a standard reference-plane owner")
    new_history = bytearray(history)
    # Each source reference plane stores its two projected half-extents and
    # their world-space center. The lightweight projection keeps a second copy.
    planes = (
        (2, 341, 545, 434, 481, (0, 1)),
        (3, 735, 939, 477, 524, (0, 2)),
        (4, 1133, 1337, 481, 528, (2, 1)),
    )
    for index, (owner, box_at, lw_span, history_span, history_center, axes) in enumerate(planes, 1):
        old_box, new_box = before[index], after[index]
        patch(new_lw, box_at, old_box, new_box)
        for lane, axis in enumerate(axes):
            from_radius = (old_box[3 + axis] - old_box[6 + axis]) / 2
            to_radius = (new_box[3 + axis] - new_box[6 + axis]) / 2
            for buffer, at in ((new_lw, lw_span), (new_history, plane_owners[owner] + history_span)):
                offset = at + lane * 16
                observed = unpack_from("<2d", buffer, offset)
                require(
                    near(observed[0], from_radius) and near(observed[1], -from_radius),
                    "Unexpected saved reference-plane extent",
                )
                if not near(from_radius, to_radius):
                    pack_into("<2d", buffer, offset, to_radius, -to_radius)
        at = plane_owners[owner] + history_center
        center = unpack_from("<3d", history, at)
        require(
            all(near(x, y) for x, y in zip(center, old_box[:3], strict=True)),
            "Unexpected saved standard plane center",
        )
        for axis, old_coordinate in enumerate(center):
            if not near(old_coordinate, new_box[axis]):
                pack_into("<d", new_history, at + 8 * axis, new_box[axis])
    return {
        HEADER: bytes(new_header),
        "Header2": bytes(new_header),
        CONFIG: bytes(new_config),
        LIGHTWEIGHT: bytes(new_lw),
        HISTORY: bytes(new_history),
    }


def _omit_graphics(codec, archive):
    names = set(archive.streams)
    if names.isdisjoint(GRAPHICS):
        return archive.data
    return without_graphics(codec, archive, GRAPHICS)[0]


def rewrite(source, target_degrees):
    require(
        85 <= target_degrees <= 95, "Annular Revolve angle outside the measured interval around 90 degrees"
    )
    codec, _ = codecs()
    archive = codec["parse_archive"](source)
    streams = {n: s.expanded for n, s in archive.streams.items()}
    require("_MO_VERSION_14000/History" in streams, "Expected 2021 native document")
    sweep, sign = _history(streams[HISTORY])
    angle = radians(target_degrees)
    history = _edit_history(streams[HISTORY], sweep, sign, angle)
    geometry = _edit_partition(streams[PARTITION], sweep.radians, angle, sign)
    bounds = _edit_bounds(streams, history, sweep.radians, angle, sign)
    keyword = edit_keywords(streams[KEYWORDS], sweep, angle)
    if isclose(angle, sweep.radians, abs_tol=1e-14, rel_tol=0):
        return source
    updated = codec["rewrite_archive"](
        archive, {**bounds, PARTITION: geometry, KEYWORDS: keyword}, relocate=True
    )
    result = _omit_graphics(codec, codec["parse_archive"](updated))
    checked = codec["parse_archive"](result)
    check, orientation = _history(checked.streams[HISTORY].expanded)
    require(
        check.feature_id == sweep.feature_id and near(check.radians, angle) and orientation == sign,
        "Native angular definition failed readback",
    )
    return result


def signature(doc, body):
    from .fctree import sketch_data

    tip = body.Tip
    require(
        tip is not None
        and tip.TypeId == "PartDesign::Revolution"
        and tip.Type == "Angle"
        and not tip.Suppressed
        and not tip.Midplane
        and near(tip.Angle2.Value, 0)
        and tip.Refine
        and not tip.ExpressionEngine,
        "Keep the feature as a single active Revolution",
    )
    sketch = tip.Profile[0]
    require(
        sketch.TypeId == "Sketcher::SketchObject"
        and not tip.Profile[1]
        and tip.ReferenceAxis[0] == sketch
        and tuple(tip.ReferenceAxis[1]) in {("Axis",), ("Axis0",)}
        and sketch.GeometryCount == 5
        and [sketch.getConstruction(i) for i in range(5)] == [True, False, False, False, False]
        and not sketch.ExpressionEngine,
        "Keep the rectangular profile and original construction axis",
    )
    require(
        all(not obj.ExpressionEngine for obj in doc.Objects if hasattr(obj, "ExpressionEngine")),
        "Keep the expression-free annular sector",
    )
    constraints = [
        (
            c.Type,
            c.First,
            c.FirstPos,
            c.Second,
            c.SecondPos,
            c.Third,
            c.ThirdPos,
            c.Driving,
            c.Value,
            c.Name,
        )
        for c in sketch.Constraints
    ]
    roster = [(obj.Name, obj.TypeId, obj.Label, str(getattr(obj, "Placement", ""))) for obj in doc.Objects]
    state = (
        sketch_data(sketch),
        constraints,
        roster,
        [o.Name for o in body.Group],
        sketch.Name,
        tip.Name,
        tip.Reversed,
        str(tip.Base),
        str(tip.Axis),
        tip.AllowMultiFace,
        tip.FuseOrder,
        tip.FuzzyTolerance,
    )
    return sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()


def remember(doc, body, path, tree, marker, source_pin):
    from .native_partial_revolve import _read_source

    picked = [f for f in tree.get("features", ()) if f.get("kind") == "revolve"]
    if len(picked) != 1:
        return False
    try:
        if not 85 <= degrees(picked[0].get("angle", 0)) <= 95:
            return False
        data = _read_source(path)
        token = signature(doc, body)
        require(
            near(radians(body.Tip.Angle.Value), picked[0]["angle"])
            and body.Tip.Reversed == bool(picked[0].get("reverse"))
            and rewrite(data, body.Tip.Angle.Value) == data,
            "Source and editable sector disagree",
        )
    except (AttributeError, IndexError, KeyError, OSError, StructError, TypeError, ValueError, ZlibError):
        return False
    doc.Meta = {**doc.Meta, marker: token, source_pin: sha256(data).hexdigest(), STATE: "1"}
    return True


def write(doc, body, target, marker, source_pin):
    from .native_export import _same_solid
    from .native_partial_revolve import _read_source

    require(
        signature(doc, body) == doc.Meta.get(marker),
        "Keep the original sketch, sector direction and feature tree",
    )
    data = _read_source(doc.Meta["FreeWorksSource"])
    require(
        sha256(data).hexdigest() == doc.Meta.get(source_pin),
        "Reopen the current native source before saving",
    )
    result = rewrite(data, body.Tip.Angle.Value)
    with target.open("xb") as stream:
        stream.write(result)
    require(_same_solid(body, target), "The saved native annular sector disagrees with the edited body")
    require(_read_source(doc.Meta["FreeWorksSource"]) == data, "The source changed during export")
