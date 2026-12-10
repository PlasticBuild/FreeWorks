"""Decode the measured SOLIDWORKS 2024 rectangular sketch block definitions."""

from hashlib import sha256
from math import dist, isclose, isfinite
from struct import unpack_from
from xml.etree import ElementTree

from swfiles.sldtree.archive import read_names

from .sldblk import Block, Circle, Line, require


HISTORY = "Contents/Config-0-ResolvedFeatures"
KEYWORDS = "swXmlContents/KeyWords"
POINTS = (4724, 4866, 5044, 5206, 5368, 5530, 5672)
GEOMETRY_START = 4510
GEOMETRY_END = 6000
LAYOUT = "48a51e958e8912af21b85ee53538f039292f13f14671b31d48a5ab6de2a67346"
INSTANCE_OFFSETS = {8213: 7710, 8409: 7906}


def close(a, b):
    return isclose(a, b, rel_tol=0, abs_tol=1e-12)


def read(archive):
    """Decode a verified definition; return None for unrelated block layouts."""
    stream = archive.streams.get(HISTORY)
    if stream is None or "_MO_VERSION_17000/History" not in archive.streams:
        return None
    history = stream.expanded
    instance = INSTANCE_OFFSETS.get(len(history))
    if instance is None:
        return None
    records = bytearray(history[GEOMETRY_START:GEOMETRY_END])
    for offset in POINTS:
        relative = offset - GEOMETRY_START
        records[relative:relative + 16] = bytes(16)
    if sha256(records).hexdigest() != LAYOUT:
        return None

    # The geometry mask leaves entity types, point frames, and references intact.
    # The same mask matched six controlled native saves and a native resave.
    classes = {3393: b"sgSketch", 4192: b"moSketchBlockInst_c", 4287: b"moSketchBlockDef_c",
               4892: b"sgLineHandle", 5698: b"sgArcHandle", instance: b"sgBlock"}
    require(all(history[offset:offset + len(tag)] == tag and history.count(tag) == 1
                for offset, tag in classes.items()), "The rectangular block class roster changed")
    names = {(row.offset, row.object_id): row.value for row in read_names(history)}
    name = names.get((4305, 18))
    require(name and names.get((4138, 17)) == "Sketch1" and names.get((4211, 19)) == name + "-1",
            "The rectangular block sketch, definition, or instance identity changed")
    check_keywords(archive.streams.get(KEYWORDS), name)

    points = tuple(unpack_from("<2d", history, offset) for offset in POINTS)
    require(all(isfinite(value) and 0 <= value < 1 for point in points for value in point),
            "Invalid rectangular block point")
    anchor, lower_left, lower_right, upper_right, upper_left, center, rim = points
    x0, y0 = lower_left
    x1, y1 = upper_right
    cx, cy = center
    radius = dist(center, rim)
    require(x0 < x1 and y0 < y1 and dist(anchor, lower_left) <= 1e-12
            and dist(lower_right, (x1, y0)) <= 1e-12 and dist(upper_left, (x0, y1)) <= 1e-12
            and 0 < radius < min(cx - x0, x1 - cx, cy - y0, y1 - cy),
            "Expected four connected rectangle edges surrounding a regular circle")

    # Native insertion can move the instance without moving any definition curves.
    ox, oy, oz = unpack_from("<3d", history, instance + 247)
    frame = unpack_from("<6d", history, instance + 199)
    expected = (ox + x1 / 2, oy + y1 / 2, oz, ox + x1, oy + y1, oz)
    require(all(close(a, b) for a, b in zip(frame, expected, strict=True)) and close(oz, 0),
            "The rectangular block's instance extents do not match its definition")
    return Block(
        tuple((x * 1000, y * 1000) for x, y in points),
        tuple(Line(start, end, 1) for start, end in ((1, 2), (2, 3), (3, 4), (4, 1))),
        (Circle(6, 5, radius * 1000),),
        False,
    )


def check_keywords(stream, name):
    data = stream.expanded if stream is not None else b""
    require(data.startswith(b"\x86<?xml") and len(data) <= 16_384
            and b"<!DOCTYPE" not in data, "Expected bounded rectangular block keyword records")
    try:
        root = ElementTree.fromstring(data[1:])
    except ElementTree.ParseError as error:
        raise ValueError("Malformed rectangular block keyword records") from error
    blocks = root.findall("Block")
    sketch = root.findall("Sketch[@id='17']")
    instances = root.findall("Feature[@id='19']")
    require(root.tag == "Keywords" and len(blocks) == len(sketch) == len(instances) == 1
            and blocks[0].get("id") == "18" and blocks[0].get("Name") == name
            and not len(blocks[0]) and not len(sketch[0]) and not len(instances[0])
            and sketch[0].get("Name") == "Sketch1" and instances[0].get("Name") == name + "-1",
            "Expected one plain rectangular block with matching sketch and instance owners")
