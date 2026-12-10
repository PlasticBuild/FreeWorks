"""Typed geometry rewrite for the measured flat sheet and circular forming tool."""

from dataclasses import dataclass
from hashlib import sha256
from math import asin, isclose, pi, sqrt
from struct import pack, unpack_from
from zlib import compress, decompressobj, error as ZlibError

from .native_configured_cut_records import tools


PARTITION = "Contents/Config-0-Partition"
GUID = bytes.fromhex("231dd571da8148a2a85898b21b89ef99")
SCHEMA = "SCH_3501256_35102_13006"
TOPOLOGY = "e1b07ac54762b4554413506ccc39d73ca5ad0218a536fde705ccd80c64fd1ef0"
INITIAL_COUNTERS = {"highest_id": 46, "current_id": 44}
THICKNESS = .002
INSIDE = .003
OUTSIDE = .005
INNER_RIM = .025 - INSIDE
FIELDS = {
    107: (31, ("radius",)), 142: (54, ("major_radius",)), 143: (50, ("pvec",)),
    147: (54, ("centre",)), 151: (54, ("major_radius",)), 155: (54, ("centre",)),
    159: (50, ("pvec",)), 173: (31, ("centre",)), 175: (31, ("centre", "radius")),
    178: (31, ("radius",)), 179: (31, ("centre", "radius")), 180: (31, ("centre",)),
}


@dataclass(frozen=True)
class SheetGeometry:
    width_mm: float
    height_mm: float
    top_mm: float
    bottom_mm: float
    tip_top_mm: float
    tip_bottom_mm: float
    rim_radius_mm: float
    volume_mm3: float


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def graph_codec():
    return tools()[1]


def _read_frame(data, start, description):
    require(len(data) >= start + 36, "Truncated recipient geometry frame")
    count, = unpack_from("<I", data, start)
    expanded, packed = unpack_from("<II", data, start + 20)
    end = start + 4 + count
    require(data[start + 4:start + 20] == GUID and count == packed + 32 and end <= len(data)
            and data[end - 8:end] == bytes(8) and 0 < packed < 65536 and 0 < expanded < 65536,
            "Unsupported recipient geometry frame")
    reader = decompressobj()
    try:
        raw = reader.decompress(data[start + 28:end - 8], expanded + 1)
    except ZlibError as exc:
        raise ValueError("Invalid compressed recipient geometry") from exc
    require(reader.eof and not reader.unused_data and len(raw) == expanded and
            raw.startswith(b"PS\0\0") and f"TRANSMIT FILE ({description})".encode() in raw[:68],
            "Unsupported recipient Parasolid frame payload")
    return raw, end


def _frame(raw):
    packed = compress(raw, 9)
    return pack("<I", len(packed) + 32) + GUID + pack("<II", len(raw), len(packed)) + packed + bytes(8)


def _topology(graph):
    """Fingerprint stable field identities, wrappers, references and unmodified geometry."""
    root = graph.nodes.get(1)
    require(root is not None and root.kind == 101, "The measured sheet's partition state is missing")
    highest, current = (graph.value(root, field) for field in INITIAL_COUNTERS)
    require(isinstance(highest, int) and isinstance(current, int) and current >= 44 and highest == current + 2,
            "Invalid formed-sheet partition state counters")
    rows = []
    for identity, node in graph.nodes.items():
        excluded = FIELDS.get(identity, (None, ()))[1]
        opaque = node.kind in (82, 98)
        counters = INITIAL_COUNTERS if identity == 1 else {}
        values = () if opaque else tuple((field[0], counters.get(field[0], value)) for field, value in
                                       zip(graph.schemas[node.kind].fields, node.values, strict=True) if field[0] not in excluded)
        rows.append((identity, node.kind, node.identity, None if opaque else node.length, values))
    return sha256(repr(rows).encode("utf-8")).hexdigest()


def _partition(data, xt):
    raw, end = _read_frame(data, 0, "partition")
    graph = graph_codec()["decode"](xt, raw)
    require(graph.schema_name == SCHEMA and len(graph.nodes) == 284 and graph.encode(xt) == raw and
            _topology(graph) == TOPOLOGY,
            "The native formed-sheet topology differs from the measured layout")
    if end != len(data):
        _, final = _read_frame(data, end, "deltas")
        require(final == len(data), "Unexpected data after the recipient history delta")
    return graph, end


def _depth(depth_mm):
    require(4.75 <= depth_mm <= 5.375, "Unsupported centered forming-tool depth")
    return depth_mm / 1000


def _radius(depth):
    center_distance = INSIDE + OUTSIDE
    return INNER_RIM + sqrt(center_distance ** 2 - (center_distance - depth) ** 2)


def _values(depth):
    rim = _radius(depth)
    center_z = INSIDE - depth
    dx = (rim - INNER_RIM) / (INSIDE + OUTSIDE)
    dz = (-OUTSIDE - center_z) / (INSIDE + OUTSIDE)
    joins = [(INNER_RIM + (INSIDE + offset) * dx, center_z + (INSIDE + offset) * dz)
             for offset in (0, THICKNESS)]

    def point(z):
        return [0., 0., z]

    return {
        107: (rim,), 142: (rim,), 143: (point(-depth - THICKNESS),),
        147: (point(center_z),), 151: (rim,), 155: (point(center_z),),
        159: (point(-depth),), 173: (point(-depth),),
        175: (point(joins[0][1]), joins[0][0]), 178: (rim,),
        179: (point(joins[1][1]), joins[1][0]), 180: (point(-depth - THICKNESS),),
    }


def _close(actual, expected):
    if isinstance(expected, list):
        return isinstance(actual, list) and len(actual) == len(expected) and all(
            isclose(left, right, rel_tol=0, abs_tol=1e-14) for left, right in zip(actual, expected, strict=True))
    return isclose(actual, expected, rel_tol=0, abs_tol=1e-14)


def write_partition(payload, xt, before_mm, after_mm, *, keep_delta=False):
    """Replace measured primary geometry, still using the original topology and attributes."""
    old, new = (_values(_depth(depth)) for depth in (before_mm, after_mm))
    graph, split = _partition(payload, xt)
    for identity, (kind, fields) in FIELDS.items():
        node = graph.nodes[identity]
        require(node.kind == kind, f"Unexpected native geometry class at {identity}")
        for field, previous, updated in zip(fields, old[identity], new[identity], strict=True):
            require(_close(graph.value(node, field), previous), f"Unexpected native geometry at {identity}/{field}")
            graph.set_value(node, field, updated)
    if before_mm == after_mm:
        return payload
    encoded = graph.encode(xt)
    result = _frame(encoded) + (payload[split:] if keep_delta else b"")
    check, _ = _partition(result, xt)
    require(check.nodes == graph.nodes, "The rewritten typed geometry did not round trip")
    return result


def _arc_integral(radius, center_r, center_z, start, end, sign):
    def primitive(r):
        u = r - center_r
        height = sqrt(max(0, radius * radius - u * u))
        angle = asin(max(-1, min(1, u / radius)))
        return center_z * r * r / 2 + sign * (
            -height ** 3 / 3 + center_r * (u * height + radius * radius * angle) / 2)

    return primitive(end) - primitive(start)


def read_geometry(payload, xt):
    """Measure the actual decoded flat-sheet and revolved profiles without a CAD kernel."""
    graph, _ = _partition(payload, xt)

    def get(identity, field):
        return graph.value(graph.nodes[identity], field)

    planes = [(graph.value(node, "pvec"), graph.value(node, "normal"))
              for node in graph.nodes.values() if node.kind == 50]
    x = sorted(point[0] for point, normal in planes if abs(normal[0]) == 1)
    y = sorted(point[1] for point, normal in planes if abs(normal[1]) == 1)
    section = sorted(point[2] for point, normal in planes if abs(normal[2]) == 1)
    require(len(x) == len(y) == 2 and len(section) == 4, "Unrecognized face planes of the formed sheet")
    tip_bottom, tip_top, bottom, top = section
    require(_close([tip_bottom, tip_top, bottom, top], [get(143, "pvec")[2], get(159, "pvec")[2], -.002, 0.]),
            "The decoded signed sheet planes disagree")
    width, height = x[1] - x[0], y[1] - y[0]
    rim = get(107, "radius")
    require(_close(get(178, "radius"), rim), "Upper and lower rim circles are not concentric in radius")

    def skin(tip, inner, outer, join, flat, terminal, rim_node):
        za = get(tip, "centre")[2]
        ra = get(tip, "radius")
        rb = get(join, "radius")
        zb = get(join, "centre")[2]
        ic, oc = (get(node, "centre")[2] for node in (inner, outer))
        ir, oradius = (get(node, "minor_radius") for node in (inner, outer))
        require(_close(get(inner, "major_radius"), ra) and _close(get(outer, "major_radius"), rim)
                and _close(get(rim_node, "centre")[2], flat) and ra < rb < rim,
                "A native circular edge no longer matches its supporting torus")
        iv = ((rb - ra) / ir, (zb - ic) / ir)
        ov = ((rim - rb) / oradius, (oc - zb) / oradius)
        tangent = (isclose(iv[0], ov[0], rel_tol=0, abs_tol=2e-14)
                   and isclose(iv[1], ov[1], rel_tol=0, abs_tol=2e-14)
                   and isclose(iv[0] ** 2 + iv[1] ** 2, 1, rel_tol=0, abs_tol=2e-14))
        require(_close(za, terminal) and _close(za, ic - ir) and _close(flat, oc + oradius) and
                tangent,
                "The actual decoded meridian does not close on its support surfaces")
        return (za * ra * ra / 2 + _arc_integral(ir, ra, ic, ra, rb, -1)
                + _arc_integral(oradius, rim, oc, rb, rim, 1))

    upper = skin(173, 155, 142, 175, top, tip_top, 107)
    lower = skin(180, 147, 151, 179, bottom, tip_bottom, 178)
    thickness = top - bottom
    volume = thickness * width * height + 2 * pi * (upper - lower - thickness * rim * rim / 2)
    return SheetGeometry(width * 1000, height * 1000, top * 1000, bottom * 1000,
                         tip_top * 1000, tip_bottom * 1000, rim * 1000, volume * 1e9)
