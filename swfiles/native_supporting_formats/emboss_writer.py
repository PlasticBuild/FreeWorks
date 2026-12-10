"""Experimental source-preserving native depth writer for the measured legacy emboss."""

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from math import isclose, sqrt
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into, unpack_from
from zlib import compress, decompress


HERE = Path(__file__).resolve().parent
SUPPORT = HERE.parent / "native_trial"
if not (SUPPORT / "standalone-feature-writer.py").is_file():
    SUPPORT = HERE.parents[2]
ARCHIVE = run_path(str(SUPPORT / "standalone-feature-writer.py"))
GRAPH = run_path(str(SUPPORT / "parasolid-13006-graph.py"))
BASELINE_SHA256 = "e829845483c840a76fcd835dbcb72dc477934791916f617cb4f6663f237596b6"
RETURN_SHA256 = "86a03ccb49829bfadf0fc84e442e8ef54ec00003a60a98513c400fb56cb859f5"
CONFIG = "Contents/Config-42"
HEADER = CONFIG + "-ModelHeader"
HISTORY = CONFIG + "-ResolvedFeatures"
LIGHTWEIGHT = CONFIG + "-LWDATA"
PARTITION = CONFIG + "-Partition"
KEYWORDS = "swXmlContents/KeyWords"
GUID = GRAPH["ZLB_GUID"]
INNER = .003
OUTER = .005
RADIUS = .025
EDITED_STREAMS = frozenset({CONFIG, HEADER, HISTORY, LIGHTWEIGHT, PARTITION, KEYWORDS, "Header2"})


@dataclass(frozen=True)
class Layout:
    depth: float
    display: bytes
    history_shift: int
    history_size: int
    config_bounds: int
    header_size: int
    primary_end: int


BASELINE = Layout(.005, b"5", 0, 46553, 2426, 3425, 2364)
RETURN = Layout(.005125, b"5.13", 31, 46582, 2456, 3489, 2377)
SOURCES = {BASELINE_SHA256: BASELINE, RETURN_SHA256: RETURN}


def immutable_fingerprint(archive):
    digest = sha256()
    for name, member in sorted(archive.streams.items()):
        if name not in EDITED_STREAMS:
            digest.update(name.encode("utf-8") + b"\0" + sha256(member.expanded).digest())
    return digest.hexdigest()


def known_layout(raw):
    """Admit the measured resaves and Open-only output with a measured immutable inventory."""
    digest = sha256(raw).hexdigest()
    native = SOURCES.get(digest)
    if native is not None:
        return native
    archive = ARCHIVE["parse_archive"](raw)
    active = archive.streams[PARTITION].expanded
    _, end = read_frame(active, 0)
    if end != len(active):
        return None
    return GENERATED_FAMILIES.get(immutable_fingerprint(archive))


GENERATED_FAMILIES = {
    "23995cda904551e2cca2d2db92d85b56d715fa2303f9efca9e3738d0cb2db3bb": BASELINE,
    "22b3caa67566a9e1f3868bd712e0df2e5123010683edd3cd6f58d0fe221f5b26": RETURN,
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def measures(depth):
    tip_y = INNER - depth
    inner_radius = RADIUS - INNER
    stop_radius = inner_radius + sqrt((INNER + OUTER)**2 - (OUTER + tip_y)**2)
    join_ratio = OUTER / (INNER + OUTER)
    join_y = -OUTER + (OUTER + tip_y) * join_ratio
    join_radius = stop_radius + (inner_radius - stop_radius) * join_ratio
    return tip_y, stop_radius, join_y, join_radius


def patch_double(data, at, before, after):
    observed, = unpack_from("<d", data, at)
    require(isclose(observed, before, abs_tol=1e-14, rel_tol=0),
            f"Unexpected measured value at {at}: {observed!r}, expected {before!r}")
    pack_into("<d", data, at, after)


def read_frame(data, start):
    count, = unpack_from("<I", data, start)
    raw_size, packed_size = unpack_from("<II", data, start + 20)
    end = start + 4 + count
    require(data[start + 4:start + 20] == GUID and count == packed_size + 32 and end <= len(data)
            and data[end - 8:end] == bytes(8), "Unexpected Parasolid frame")
    payload = decompress(data[start + 28:end - 8])
    require(len(payload) == raw_size, "Unexpected expanded Parasolid frame size")
    return payload, end


def pack_frame(payload):
    packed = compress(payload, 9)
    return pack("<I", len(packed) + 32) + GUID + pack("<II", len(payload), len(packed)) + packed + bytes(8)


def graph_update(xt, payload, changes, expected_count, expected_faces):
    graph = GRAPH["decode"](xt, payload)
    require(graph.encode(xt) == payload and len(graph.nodes) == expected_count
            and sum(node.kind == 14 for node in graph.nodes.values()) == expected_faces,
            "Unexpected saved forming-tool geometry roster")
    for identity, kind, field, old, new in changes:
        node = graph.nodes[identity]
        stored = graph.value(node, field)
        old_components = [old] if isinstance(old, float) else old
        stored_components = [stored] if isinstance(stored, float) else stored
        require(node.kind == kind and len(old_components) == len(stored_components)
                and all(isclose(a, b, rel_tol=0, abs_tol=1e-14)
                        for a, b in zip(old_components, stored_components, strict=True)),
                f"Unexpected Parasolid node {identity} {field} {stored}")
        graph.set_value(node, field, new)
    encoded = graph.encode(xt)
    require(GRAPH["decode"](xt, encoded).nodes == graph.nodes, "Typed forming-tool graph failed exact readback")
    return encoded


def write_partition(xt, data, layout, after):
    primary, end = read_frame(data, 0)
    require(end == layout.primary_end and data[end + 4:end + 20] == GUID,
            "Expected the measured primary and delta frames")
    before = layout.depth
    tip, stop, join_y, join_radius = measures(before)
    new_tip, new_stop, new_join_y, new_join_radius = measures(after)
    payload = graph_update(xt, primary, (
        (7, 54, "major_radius", stop, new_stop),
        (8, 31, "centre", [0, join_y, 0], [0, new_join_y, 0]),
        (8, 31, "radius", join_radius, new_join_radius),
        (50, 31, "centre", [0, -before, 0], [0, -after, 0]),
        (61, 31, "radius", stop, new_stop),
        (73, 50, "pvec", [0, -before, 0], [0, -after, 0]),
        (49, 54, "centre", [0, tip, 0], [0, new_tip, 0]),
    ), expected_count=122, expected_faces=4)
    return pack_frame(payload)


def write_history(xt, payload, layout, after):
    shift, before = layout.history_shift, layout.depth
    require(len(payload) == layout.history_size
            and payload[21926 + shift:21950 + shift] == "Emboss Depth".encode("utf-16-le")
            and payload[40460 + shift:40496 + shift] == "Orientation sketch".encode("utf-16-le"),
            "ResolvedFeatures does not match the measured circular-emboss history")
    data = bytearray(payload)
    for at in (21972, 22361, 22385, 22531, 22555, 22563):
        patch_double(data, at + shift, before, after)
    patch_double(data, 22035 + shift, -before, -after)
    tip, old_stop, _, _ = measures(before)
    new_tip, new_stop, _, _ = measures(after)
    for at in (24648, 24672, 24797, 25610, 25634):
        sign = 1 if at in (24648, 24672) else -1
        patch_double(data, at + shift, tip * sign, new_tip * sign)
    for at in (28400, 28424, 28541, 29354, 29378, 41161):
        patch_double(data, at + shift, old_stop, new_stop)
    for offset in (40877, 41303, 43772, 43798):
        at = offset + shift
        x, y = unpack_from("<2d", data, at)
        require(isclose(sqrt(x * x + y * y), old_stop, rel_tol=0, abs_tol=1e-14)
                and x > 0 and y > 0, "The measured orientation sketch phase changed")
        pack_into("<2d", data, at, x * new_stop / old_stop, y * new_stop / old_stop)

    # The third embedded Parasolid snapshot is the orientation sketch support.
    # Its center and stop-plane topology are fixed, while its circular rim grows.
    start = 44440 + shift
    raw, tail = read_frame(payload, start)
    updated = graph_update(xt, raw, ((7, 31, "radius", old_stop, new_stop),),
                           expected_count=24, expected_faces=1)
    wrapper_length, = unpack_from("<I", data, start - 5)
    require(wrapper_length == tail - start + 1 and data[start - 1] == 0,
            "Unexpected orientation sketch snapshot envelope")
    frame = pack_frame(updated)
    pack_into("<I", data, start - 5, len(frame) + 1)
    return bytes(data[:start]) + frame + bytes(data[tail:])


def write_bounds(payload, start, before, after):
    before_stop = measures(before)[1]
    after_stop = measures(after)[1]
    data = bytearray(payload)
    for off, old, new in (
        (8, -.5 * before, -.5 * after),
        (24, before_stop, after_stop),
        (40, before_stop, after_stop),
        (48, -before_stop, -after_stop),
        (56, -before, -after),
        (64, -before_stop, -after_stop),
        (72, sqrt(2 * before_stop**2 + (before / 2)**2), sqrt(2 * after_stop**2 + (after / 2)**2)),
    ):
        patch_double(data, start + off, old, new)
    return bytes(data)


def write(source, output, schema, depth_mm):
    source, output = Path(source), Path(output)
    require(output.suffix.casefold() == ".sldftp" and not output.exists() and output.resolve() != source.resolve(),
            "Choose a new .SLDFTP destination")
    require(4.75 <= depth_mm <= 5.375, "Depth must be within 4.75–5.375 mm")
    archive = ARCHIVE["read_archive"](source)
    layout = SOURCES.get(sha256(archive.data).hexdigest())
    require(layout is not None, "Expected one of the exact qualified native resaves")
    streams = {name: entry.expanded for name, entry in archive.streams.items()}
    after = depth_mm / 1000
    if abs(after - layout.depth) <= 1e-14:
        result = archive.data
    else:
        xt = GRAPH["load_xt"](Path(schema))
        pending = {PARTITION: write_partition(xt, streams[PARTITION], layout, after)}
        pending[HISTORY] = write_history(xt, streams[HISTORY], layout, after)
        pending[CONFIG] = write_bounds(streams[CONFIG], layout.config_bounds, layout.depth, after)
        pending[LIGHTWEIGHT] = write_bounds(streams[LIGHTWEIGHT], 4, layout.depth, after)
        old_header = streams[HEADER]
        require(old_header == streams["Header2"] and len(old_header) == layout.header_size,
                "Expected identical measured headers")
        pending[HEADER] = pending["Header2"] = write_bounds(old_header, len(old_header) - 160, layout.depth, after)
        dimension = b'<Dimension Name="Emboss Depth">'
        anchor = dimension + layout.display + b"</Dimension>"
        require(streams[KEYWORDS].count(anchor) == 1, "The indexed emboss dimension is no longer unique")
        display = format(Decimal(str(depth_mm)).quantize(Decimal(".01"), rounding=ROUND_HALF_UP), "f")
        pending[KEYWORDS] = streams[KEYWORDS].replace(
            anchor, dimension + display.rstrip("0").rstrip(".").encode("ascii") + b"</Dimension>", 1
        )
        result = ARCHIVE["rewrite_archive"](archive, pending, relocate=True)
    require(source.read_bytes() == archive.data, "The native source changed during the standalone operation")
    with output.open("xb") as file:
        file.write(result)
