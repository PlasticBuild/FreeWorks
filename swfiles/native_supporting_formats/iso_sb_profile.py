# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read and save the driving root radius of the measured ISO SB weldment profile."""

from dataclasses import replace
from hashlib import sha256
from math import isclose, isfinite
from pathlib import Path
import re
from struct import pack, pack_into, unpack_from

from .iso_pipe_profile import require
from .iso_sb_geometry import ACTIVE, DRIVING_RADIUS, add_geometry, check_shape, constraints
from ..sldtree.archive import read_names
from ..sldtree.keywords import _parse_xml
from ..sldtree.legacy_markers import read_legacy_sketches


HISTORY = "Contents/Config-2-ResolvedFeatures"
DISPLAY = "Contents/DisplayLists"
CONFIG = "Contents/CnfgObjs"
PMI = "Contents/PMISemanticDataDB"
KEYWORDS = "swXmlContents/KeyWords"
NATIVE_PROFILE = "FreeWorksISOSBProfile"
SOURCE_HASH = "NativeWeldmentProfileSHA256"
SIZES = (("0", "80 x 6"), ("1", "100 x 8"), ("2", "120 x 12"))
LAYOUTS = {42063: (49, 6), 42112: (0, 0)}
CONFIG_DIGEST = "6c1c28c8827d0a53f00562e26f6faf8afa97d59a9f2151a0dbad2125d8a3f7a2"

# Offsets are from a SOLIDWORKS 2024 resave. Their sign records the mirrored
# coordinate on the negative side. The stock archive has two smaller layouts.
HISTORY_FIELDS = {
    "root_tangent_X": (-8487, -9272, 10042, 10812, -36914, -39209),
    "root_tangent_Y": (-8495, 9280, 10050, -10820, 36922, -39217),
    "root_centre_X": (-8664, -9130, 10204, 10670, -36192, -36240, 37713, 37737, 37761, 37785),
    "toe_centre_Y": (11286, 11570, 11874, -12036, -12340, 12482, -12644, -12968, 40669, 40717, 41359),
    "toe_tangent_Y": (11712, 12178, -12806, -13568, -39193, 41383),
    "RI": (16876, 36176, 36434, 36442),
}
DISPLAY_FIELDS = {
    "toe_centre_Y": (-3573, 3977, 4215, -4619, 5746, 5770, 5830, 5944, 5968, 6028,
                     -6118, -6166, -6226, -6316, -6364, -6424),
    "toe_tangent_Y": (-3656, 3894, 4298, -4536, 5722, 5920, -6142, -6340),
    "root_tangent_X": (-3672, -3862, 4314, 4504, -4922, -5144, 5318, 5540),
    "root_tangent_Y": (-3680, 3870, 4322, -4512, -4930, 5152, 5326, -5548),
    "root_centre_X": (-4970, -5030, -5168, -5228, 5366, 5426, 5564, 5624),
}
RADIUS_TEXT = rb'<Dimension Name="RI">R[0-9]+(?:\.[0-9]+)?</Dimension>'


def matches_layout(streams):
    return HISTORY in streams and len(streams[HISTORY]) in LAYOUTS


def section_for(radius):
    require(isfinite(radius) and radius >= .001, "Choose a positive beam root radius")
    section = replace(ACTIVE, root_radius=radius)
    points = section.quarter()
    require(points["toe_centre"][1] + .001 <= points["outer"][1]
            and points["root_tangent"][0] + .001 <= points["toe_tangent"][0],
            "The beam radius leaves insufficient straight flange or toe length")
    return section


def values(section):
    measured = {"RI": section.root_radius / 1000}
    for name, (x, y) in section.quarter().items():
        measured[name + "_X"] = x / 1000
        measured[name + "_Y"] = y / 1000
    return measured


def offsets(stream, history_shift, display_shift):
    by_name = HISTORY_FIELDS if stream == HISTORY else DISPLAY_FIELDS
    for name, positions in by_name.items():
        for signed in positions:
            at = abs(signed)
            if stream == HISTORY and at >= 13568:
                at -= history_shift
            elif stream == DISPLAY:
                at -= display_shift
            yield at, name, 1 if signed > 0 else -1


def check_fields(streams, section, layout):
    known = values(section)
    for key in (HISTORY, DISPLAY):
        for at, field, sign in offsets(key, *layout):
            actual, = unpack_from("<d", streams[key], at)
            require(isclose(actual, sign * known[field], rel_tol=0, abs_tol=2e-12),
                    f"The saved {field} does not agree with the native beam sketch")


def check_history(data, section):
    names = read_names(data)
    sketch_names = [item for item in names if item.value == "Sketch1" and item.object_id == 12]
    library_names = [item for item in names if item.value == "LibFeat1" and item.object_id == 18]
    require(len(sketch_names) == len(library_names) == 1
            and library_names[0].offset == 7834 and sketch_names[0].offset == 7908,
            "Expected the original SB library feature and its owned sketch")
    errors = []
    sketches = read_legacy_sketches(data, names, errors)
    require(not errors and len(sketches) == 1 and sketches[0].owner_offset == sketch_names[0].offset
            and not sketches[0].warnings, "The native SB point and curve records do not resolve")
    arcs, lines = section.curves()
    segments = sketches[0].segments
    require(len(segments) == len(arcs) + len(lines), "Unexpected native SB curve count")

    def same_point(actual, expected):
        return all(isclose(a, b, rel_tol=0, abs_tol=1e-6)
                   for a, b in zip(actual, (*expected, 0), strict=True))

    for native, (start, end, construction) in zip(segments[:len(lines)], lines, strict=True):
        require(native["kind"] == "line" and native["construction"] == construction
                and same_point(native["start"], start) and same_point(native["end"], end),
                "An owned native SB line has unexpected geometry")
    for native, (centre, start, end, radius) in zip(segments[len(lines):], arcs, strict=True):
        direction = ((start[0] - centre[0]) * (end[1] - centre[1])
                     - (start[1] - centre[1]) * (end[0] - centre[0]))
        require(native["kind"] == "arc" and not native["construction"] and not native["full_circle"]
                and native["direction"] == (1 if direction > 0 else -1)
                and abs(native["radius"] - radius) < 1e-6 and same_point(native["center"], centre)
                and same_point(native["start"], start) and same_point(native["end"], end),
                "An owned native SB arc has unexpected geometry")


def check_keywords(data, radius):
    root = _parse_xml(data)
    require(tuple((row.get("id"), row.get("Name")) for row in root.findall("Configuration")) == SIZES,
            "The native beam catalog has different sizes")
    fixed = {"BF": "60", "DEPTH": "120", "TW": "5", "D1": "86.66", "D3": "R4"}
    for tag, owner, ident in (("Sketch", "Sketch1", "12"), ("Feature", "LibFeat1", "18")):
        rows = [row for row in root.findall(tag) if row.get("Name") == owner and row.get("id") == ident]
        require(len(rows) == 1, "Unexpected beam keyword owner")
        pairs = [(row.get("Name"), row.text) for row in rows[0].findall("Dimension")]
        dims = dict(pairs)
        text = dims.get("RI", "")
        require(len(pairs) == 7 and set(dims) == {*fixed, "D2", "RI"} and all(
            dims[key] == value for key, value in fixed.items()) and dims["D2"].startswith("9.46"),
            "The native beam dimension roster differs")
        # SOLIDWORKS may round the keyword display value to two decimal places.
        require(re.fullmatch(r"R[0-9]+(?:\.[0-9]+)?", text) and abs(float(text[1:]) - radius) <= .0050001,
                "The native beam radius text disagrees with the active size")


def pmi_value(data, radius):
    anchor = b"\xaaRI@Sketch1"
    value = b"\xa5value\xcb" + pack(">d", radius) + b"\xa7dimText"
    require(data.startswith(b"unqlite") and data.count(anchor) == 1 and data.count(value) == 1
            and 0 < data.index(value) - data.index(anchor) < 150,
            "The named SB PMI radius does not match the stored configuration")
    return value


def read_profile(streams):
    require(matches_layout(streams) and {DISPLAY, CONFIG, PMI, KEYWORDS}.issubset(streams),
            "Expected a measured native SB profile layout")
    layout = LAYOUTS[len(streams[HISTORY])]
    config = streams[CONFIG]
    require(len(streams[DISPLAY]) == 9387 - layout[1] and len(config) == 880
            and sha256(config[:774] + bytes(8) + config[782:]).hexdigest() == CONFIG_DIGEST,
            "The measured SB catalog layout differs")
    radius, = unpack_from("<d", config, 774)
    section = section_for(radius * 1000)
    check_history(streams[HISTORY], section)
    check_fields(streams, section, layout)
    check_keywords(streams[KEYWORDS], section.root_radius)
    pmi_value(streams[PMI], radius)
    return radius, layout


def read_sketch_radius(doc):
    sketch = doc.getObject("Profile")
    require(sketch is not None and doc.Objects == [sketch] and sketch.TypeId == "Sketcher::SketchObject"
            and sketch.Label == "Sketch1" and sketch.Placement.isIdentity() and not sketch.ExpressionEngine,
            "Keep the original SB profile sketch and placement")
    require(sketch.SourceConfigurations == [name for _, name in SIZES],
            "Keep the original SB size catalog")
    native_constraints = sketch.Constraints
    supported = tuple(constraints(ACTIVE))
    require(len(native_constraints) == len(supported) and native_constraints[DRIVING_RADIUS].Name == "RI",
            "Keep the original SB sketch constraints and its root radius")
    for i, (actual, (kind, first, *data)) in enumerate(zip(native_constraints, supported, strict=True)):
        if kind in ("Tangent", "Coincident"):
            ends = tuple(data)
        elif kind == "Equal":
            ends = (0, data[0], 0)
        else:
            ends = (0, -2000, 0)
        require((actual.Type, actual.First, actual.FirstPos, actual.Second, actual.SecondPos) == (kind, first, *ends)
                and actual.Third == -2000 and actual.ThirdPos == 0,
                "An SB sketch constraint was replaced")
        if kind in ("Angle", "Radius") and i != DRIVING_RADIUS:
            require(isclose(actual.Value, data[0], rel_tol=0, abs_tol=1e-8),
                    "Save As currently supports the SB root radius dimension")
    radius = sketch.getDatum(DRIVING_RADIUS).Value
    check_shape(sketch, section_for(radius))
    return radius / 1000


def open_document(path, raw, streams):
    import FreeCAD as App

    radius, _ = read_profile(streams)
    doc = App.newDocument("WeldmentProfile")
    try:
        doc.Label = path.stem
        sketch = doc.addObject("Sketcher::SketchObject", "Profile")
        sketch.Label = "Sketch1"
        add_geometry(sketch, section_for(radius * 1000))
        sketch.addProperty("App::PropertyStringList", "SourceConfigurations", "Weldment Profile",
                           "Native size names preserved by Save As")
        sketch.SourceConfigurations = [name for _, name in SIZES]
        sketch.setEditorMode("SourceConfigurations", 1)
        doc.recompute()
        read_sketch_radius(doc)
        doc.Meta = {**doc.Meta, NATIVE_PROFILE: str(path), SOURCE_HASH: sha256(raw).hexdigest()}
        return doc
    except Exception:
        App.closeDocument(doc.Name)
        raise


def updated_streams(streams, layout, old, radius):
    new_values = values(section_for(radius * 1000))
    updates = {}
    for key in (HISTORY, DISPLAY):
        updated = bytearray(streams[key])
        for offset, name, sign in offsets(key, *layout):
            pack_into("<d", updated, offset, sign * new_values[name])
        updates[key] = bytes(updated)
    updates[CONFIG] = streams[CONFIG][:774] + pack("<d", radius) + streams[CONFIG][782:]
    field = pmi_value(streams[PMI], old)
    updates[PMI] = streams[PMI].replace(field, b"\xa5value\xcb" + pack(">d", radius) + b"\xa7dimText")
    radius_text = f"{radius * 1000:.12f}".rstrip("0").rstrip(".")
    updates[KEYWORDS], n = re.subn(RADIUS_TEXT, f'<Dimension Name="RI">R{radius_text}</Dimension>'.encode(),
                                    streams[KEYWORDS])
    require(n == 2, "Expected two named native SB radius keyword values")
    return updates


def export_document(doc, target):
    from ..native_configured_cut_records import tools

    source = Path(doc.Meta[NATIVE_PROFILE]).resolve()
    target = Path(target)
    require(target.name.casefold() != "pipe.sldlfp" and source != target.resolve() and not target.exists(),
            "Choose a new .SLDLFP path for the native SB profile")
    radius = read_sketch_radius(doc)
    codec, _ = tools()
    archive = codec["read_archive"](source)
    require(sha256(archive.data).hexdigest() == doc.Meta[SOURCE_HASH], "The native SB source profile changed")
    streams = {key: item.expanded for key, item in archive.streams.items()}
    old, layout = read_profile(streams)
    body = archive.data
    if abs(old - radius) > 1e-14:
        updates = updated_streams(streams, layout, old, radius)
        body = codec["rewrite_archive"](archive, updates)
        generated = codec["parse_archive"](body)
        verified = {key: item.expanded for key, item in generated.streams.items()}
        require(verified == {**streams, **updates} and abs(read_profile(verified)[0] - radius) < 1e-14,
                "The repacked beam profile did not validate")
    require(source.read_bytes() == archive.data, "The native SB source changed during Save As")
    destination = target.open("xb")
    try:
        with destination:
            destination.write(body)
    except OSError:
        target.unlink(missing_ok=True)
        raise
