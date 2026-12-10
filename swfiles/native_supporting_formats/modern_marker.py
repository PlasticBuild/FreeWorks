"""Read and edit the measured version-17000 native elevation marker."""

from hashlib import sha256
from math import hypot, isclose, isfinite
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into, unpack_from


HERE = Path(__file__).resolve().parent
SUPPORT = HERE.parent / "native_trial"
if not (SUPPORT / "standalone-feature-writer.py").is_file():
    SUPPORT = HERE.parents[4]
ARCHIVE = run_path(str(SUPPORT / "standalone-feature-writer.py"))
HISTORY = "Contents/Config-0-ResolvedFeatures"
KEYWORDS = "swXmlContents/KeyWords"
NATIVE_SOURCE_SHA256 = "abf1f3f545c001cc4d2b70f103ed177d9eb7e4e732e7b1a5173a1eb957c90766"
LINKED_SOURCE_SHA256 = "c2c8344610ca2c6360dfb0069a6508b1b48c824af5f7840bb4148698ac6c4967"
LAYOUTS = {
    "847896dd2de6b70b9062cd878c1bf5010b8a0830add7b30cecd240489b64261a": (11218, 10715),
    "ec4b1feded8fb6bc5d093f6e3c575a737fe535ef34ff0cb3f00e590cb89512b1": (11361, 10858),
}
NOTE = "38\nS1-2"
POSITIONS = (4878, 5020, 5198, 5360, 5522)
CENTRE, RADIAL = POSITIONS[0], POSITIONS[-1]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def fingerprint(archive):
    """Identify the exact measured expanded layout, excluding the two editable points."""
    digest = sha256()
    for name, member in sorted(archive.streams.items()):
        payload = member.expanded
        if name == HISTORY:
            data = bytearray(payload)
            data[CENTRE:CENTRE + 16] = data[RADIAL:RADIAL + 16] = bytes(16)
            payload = bytes(data)
        encoded = name.encode("utf-8")
        digest.update(pack("<I", len(encoded)) + encoded + sha256(payload).digest())
    return digest.hexdigest()


def geometry(payload):
    points = tuple(unpack_from("<2d", payload, offset) for offset in POSITIONS)
    centre, start, end, _, radial = points
    require(all(isfinite(value) and 0 <= value < .05 for point in points for value in point),
            "Unexpected modern marker sketch coordinates")
    dx, dy = end[0] - start[0], end[1] - start[1]
    baseline = hypot(dx, dy)
    require(baseline > .01 and dy < 0, "Unexpected modern marker baseline")
    normal = (-dy / baseline, dx / baseline)
    distance = (centre[0] - start[0]) * normal[0] + (centre[1] - start[1]) * normal[1]
    radius = hypot(radial[0] - centre[0], radial[1] - centre[1])
    require(.0055 <= radius <= .0065 and isclose(distance, radius, rel_tol=0, abs_tol=1e-12),
            "Modern marker circle is outside the measured tangent range")
    return points, normal, radius


def load_archive(path):
    path = Path(path)
    require(path.suffix.casefold() == ".sldblk" and 0 < path.stat().st_size < 256 * 1024,
            "Expected a bounded modern .SLDBLK")
    return ARCHIVE["read_archive"](path)


def read_archive(path, *, archive=None):
    from swfiles.sldtree.archive import read_names

    if archive is None:
        archive = load_archive(path)
    layout = LAYOUTS.get(fingerprint(archive))
    require(layout is not None, "Unsupported modern elevation-marker archive layout")
    length, instance_at = layout
    history = archive.streams[HISTORY].expanded
    require(len(history) == length
            and history[4192:4211] == b"moSketchBlockInst_c"
            and history[4293:4311] == b"moSketchBlockDef_c"
            and history[instance_at:instance_at + 7] == b"sgBlock"
            and all(history[offset - 2:offset] == b"\x1e\0" for offset in POSITIONS),
            "Modern block definition or point framing changed")
    names = {(row.offset, row.object_id): row.value for row in read_names(history)}
    require(names.get((4138, 17)) == "Sketch1" and names.get((4211, 19)) == "Native-Return-6p125-1"
            and names.get((4311, 18)) == "Native-Return-6p125",
            "The native block definition or instance identity changed")
    note = NOTE.replace("\n", "\r\n").encode("utf-8")
    expected = b'<Block id="18" Name="Native-Return-6p125" Dissectable="true"><Note>' + note + b"</Note></Block>"
    require(expected in archive.streams[KEYWORDS].expanded, "The measured native block note is missing")
    return archive, geometry(history)


def read(path, *, archive=None):
    from .sldblk import Block, Circle, Line

    _, (points, _, radius) = read_archive(path, archive=archive)
    return Block(
        tuple((x * 1000, y * 1000) for x, y in points), (Line(1, 2, 1), Line(2, 3, 1), Line(3, 1, 1)),
        (Circle(4, 0, radius * 1000),), True,
    )


def moved_points(points, normal, old_radius, new_radius):
    old_centre, old_radial = points[0], points[-1]
    centre = tuple(x + (new_radius - old_radius) * n for x, n in zip(old_centre, normal, strict=True))
    radial = tuple(c + (r - o) * new_radius / old_radius
                   for c, r, o in zip(centre, old_radial, old_centre, strict=True))
    return centre, radial


def write(source, target, radius_mm):
    source, target = Path(source), Path(target)
    require(target.suffix.casefold() == ".sldblk" and source.resolve() != target.resolve()
            and not target.exists(), "Choose a fresh .SLDBLK output")
    require(isfinite(radius_mm) and 5.5 <= radius_mm <= 6.5, "Marker radius must be within 5.5–6.5 mm")
    archive, (points, normal, before) = read_archive(source)
    after = radius_mm / 1000
    require(not isclose(before, after, rel_tol=0, abs_tol=1e-12), "The marker radius is unchanged")
    centre, radial = moved_points(points, normal, before, after)
    history = bytearray(archive.streams[HISTORY].expanded)
    pack_into("<2d", history, CENTRE, *centre)
    pack_into("<2d", history, RADIAL, *radial)
    _, _, measured = geometry(history)
    require(isclose(measured, after, rel_tol=0, abs_tol=1e-14), "Modern block radius failed typed readback")
    data = ARCHIVE["rewrite_archive"](archive, {HISTORY: bytes(history)}, relocate=True)
    require(fingerprint(ARCHIVE["parse_archive"](data)) == fingerprint(archive),
            "Modern block Save As changed unrelated archive records")
    require(source.read_bytes() == archive.data, "Source block changed while preparing Save As")
    with target.open("xb") as file:
        file.write(data)
