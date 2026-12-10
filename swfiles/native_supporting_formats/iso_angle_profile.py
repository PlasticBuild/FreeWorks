"""Round-trip the inner fillet of the measured ISO equal-angle SLDLFP profile."""

from dataclasses import dataclass
from hashlib import sha256
from math import isfinite, sqrt
from pathlib import Path
from struct import pack, pack_into, unpack_from
import re

from .iso_pipe_profile import require, same
from ..sldtree.keywords import _parse_xml


HISTORY = "Contents/Config-0-ResolvedFeatures"
DISPLAY = "Contents/DisplayLists"
CONFIG = "Contents/CnfgObjs"
PMI = "Contents/PMISemanticDataDB"
KEYWORDS = "swXmlContents/KeyWords"
CONFIGS = (("0", "20 x 20 x 3"), ("4", "25 x 25 x 4"), ("5", "35 x 35 x 5"))
HISTORY_LAYOUTS = {
    29369: (0, 0, "62c6dc2f8e0e56d796a06e711df49e7d4840c0aa432eb3a8edec16dc0fed0ac0"),
    29418: (49, 6, "962d944dfdd33b84b4dbfc4fdeadfafbb33da928a2f4c2f0f01a73c7d5cc0811"),
}
CONFIG_DIGEST = "b08eb8c872558323a78505e9dfea359f4a7ed8a8a7a15819ed99bf4382b8a746"
RADIUS_FIELDS = (11924, 24813, 25071, 25079)
CENTRE_FIELDS = (7871, 7879, 9067, 9237, 23353, 24829, 24837, 24877, 24885, 25535, 25551)
THICKNESS_FIELDS = (9075, 9229, 23361, 23523, 25527, 25559)
DISPLAY_FIELDS = (4459, 4534, 5241, 5273, 5289, 5297, 5349, 5357)
DISPLAY_THICKNESS_FIELDS = (4451, 4542, 5249, 5265)
STAMP_LOW_WORDS = (183, 385, 600, 1002, 1643, 2077, 2301, 2510, 2713, 2916, 3339,
                   3534, 4047, 4607, 5195, 6605, 6874)
RESAVE_SEQUENCE_FIELDS = ((94, 234), (296, 235), (511, 236), (913, 237), (1554, 238),
                          (1988, 240), (2212, 241), (2421, 242), (2624, 243), (2827, 244),
                          (3250, 245), (5106, 246), (6516, 247), (6785, 248), (7492, 247))
RADIUS = 12
CONSTRUCTION = (1, 4)
BLOCKED = (0, 1, 4, 5, 6, 7)
RELATIONS = (
    ("Vertical", 2), ("Horizontal", 3),
    ("Coincident", 2, 1, 7, 1), ("Coincident", 3, 2, 6, 2),
    ("Tangent", 2, 2, 8, 1), ("Tangent", 3, 1, 8, 2),
)
NATIVE_PROFILE = "FreeWorksISOAngleProfile"


@dataclass(frozen=True)
class Profile:
    radius_m: float
    history_shift: int
    display_shift: int


def validate_radius(radius_m):
    # Leave a straight wall between the root and each 3 mm toe radius.
    require(isfinite(radius_m) and 1e-6 <= radius_m <= .013999,
            "Choose an inner radius between 0.001 and 13.999 mm")


def near_m(actual, wanted):
    return isfinite(actual) and abs(actual - wanted) <= 1e-12


def check_history(history, profile, digest):
    shift = profile.history_shift
    radius = profile.radius_m
    centre = .003 + radius
    fields = {**dict.fromkeys(RADIUS_FIELDS, radius), **dict.fromkeys(CENTRE_FIELDS, centre),
              **dict.fromkeys(THICKNESS_FIELDS, .003), 25047: sqrt(2) * centre}
    normalized = bytearray(history)
    for at, expected in fields.items():
        at += shift
        require(near_m(unpack_from("<d", history, at)[0], expected),
                "A native angle profile sketch record disagrees with the driving radius")
        normalized[at:at + 8] = bytes(8)
    for at in (*STAMP_LOW_WORDS, 29193 + shift):
        normalized[at - 4:at + 4] = bytes(8)
    # The file creation/save paths carry different values at these two positions.
    require(unpack_from("<d", history, 6806)[0] in (0, .016),
            "Unrecognized angle profile archive state")
    normalized[6806:6814] = bytes(8)
    normalized[28699 + shift:28703 + shift] = bytes(4)
    if shift:
        # Subsequent native saves advance the sequence as a group, including the replayed Sketch1 ID.
        delta = unpack_from("<I", history, 94)[0] - 234
        require(delta >= 0 and delta % 16 == 0, "Unrecognized native angle save sequence")
        for at, initial in RESAVE_SEQUENCE_FIELDS:
            require(unpack_from("<I", history, at)[0] == initial + delta,
                    "The native angle sequence is inconsistent")
            pack_into("<I", normalized, at, initial)
        for at, initial in ((5962, 113), (29125, 127)):
            require(unpack_from("<I", history, at)[0] == initial + delta // 16,
                    "The native angle save counters are inconsistent")
            pack_into("<I", normalized, at, initial)
    require(sha256(normalized).hexdigest() == digest,
            "The native angle feature or sketch does not match the measured layout")


def check_keywords(data, radius):
    root = _parse_xml(data)
    require(tuple((row.get("id"), row.get("Name")) for row in root.findall("Configuration")) == CONFIGS,
            "The measured angle catalog configurations differ")
    for tag, ident, name in (("Feature", "58", "LibFeat1"), ("Sketch", "9", "Sketch1")):
        owners = [row for row in root.findall(tag) if row.get("id") == ident and row.get("Name") == name]
        require(len(owners) == 1, "The native angle radius has an unexpected feature owner")
        pairs = [(row.get("Name"), row.text) for row in owners[0].findall("Dimension")]
        dims = dict(pairs)
        require(len(pairs) == 4 and set(dims) == {"D1", "D2", "D3", "Radius_1"}
                and (dims["D1"], dims["D2"], dims["D3"]) == ("3", "R3", "20"),
                "Unexpected native angle dimensions")
        text = dims["Radius_1"] or ""
        require(re.fullmatch(r"R[0-9]+(?:\.[0-9]+)?", text) and abs(float(text[1:]) - radius * 1000) < .000051,
                "The native angle radius text and configuration disagree")


def pmi_field(data, radius):
    anchor = b"\xb0Radius_1@Sketch1\xa8dimItems"
    field = b"\xa5value\xcb" + pack(">d", radius) + b"\xa7dimText\xa6R<DIM>"
    require(data.startswith(b"unqlite") and data.count(anchor) == 1 and data.count(field) == 1
            and 0 < data.index(field) - data.index(anchor) < 150,
            "The angle radius PMI value has an unexpected owner or value")
    return field


def read_profile(streams):
    require({HISTORY, DISPLAY, CONFIG, PMI, KEYWORDS}.issubset(streams),
            "Expected the native ISO angle library profile records")
    history, configurations = streams[HISTORY], streams[CONFIG]
    layout = HISTORY_LAYOUTS.get(len(history))
    require(layout is not None and len(configurations) == 856,
            "Only the measured ISO angle library profile layout is supported")
    history_shift, display_shift, digest = layout
    radius, = unpack_from("<d", configurations, 92)
    validate_radius(radius)
    require(sha256(configurations[:92] + bytes(8) + configurations[100:]).hexdigest() == CONFIG_DIGEST,
            "The measured native angle catalog size table differs")
    profile = Profile(radius, history_shift, display_shift)
    check_history(history, profile, digest)
    display = streams[DISPLAY]
    require(len(display) == 8989 + display_shift and all(
        near_m(unpack_from("<d", display, field + display_shift)[0], expected)
        for fields, expected in ((DISPLAY_FIELDS, .003 + radius), (DISPLAY_THICKNESS_FIELDS, .003))
        for field in fields), "The native angle display points disagree with the sketch")
    check_keywords(streams[KEYWORDS], radius)
    pmi_field(streams[PMI], radius)
    return profile


def geometry_parameters(radius_mm):
    centre = 3 + radius_mm
    lines = (
        ((0, 0), (0, 20)), ((0, 10), (3, 10)), ((3, 17), (3, centre)),
        ((centre, 3), (17, 3)), ((10, 3), (10, 0)), ((20, 0), (0, 0)),
    )
    arcs = (
        ((20, 0), (17, 0), (17, 3)),
        ((3, 17), (0, 17), (0, 20)),
        ((3, centre), (centre, centre), (centre, 3)),
    )
    return lines, arcs


def arc_midpoint(start, centre, end):
    return centre + (start + end - 2 * centre) / sqrt(2)


def open_document(path, raw, streams):
    import FreeCAD as App
    import Part
    import Sketcher

    profile = read_profile(streams)
    doc = App.newDocument("WeldmentProfile")
    try:
        doc.Label = path.stem
        sketch = doc.addObject("Sketcher::SketchObject", "Profile")
        sketch.Label = "Sketch1"

        def vector(xy):
            return App.Vector(*xy, 0)

        lines, arcs = geometry_parameters(profile.radius_m * 1000)
        for index, (start, end) in enumerate(lines):
            sketch.addGeometry(Part.LineSegment(vector(start), vector(end)), index in CONSTRUCTION)
        for points in arcs:
            start, centre, end = map(vector, points)
            sketch.addGeometry(Part.Arc(start, arc_midpoint(start, centre, end), end), False)
        constraints = [Sketcher.Constraint("Block", index) for index in BLOCKED]
        constraints.extend(Sketcher.Constraint(*args) for args in RELATIONS)
        constraints.append(Sketcher.Constraint("Radius", 8, profile.radius_m * 1000))
        sketch.addConstraint(constraints)
        sketch.renameConstraint(RADIUS, "Radius_1")
        sketch.addProperty("App::PropertyStringList", "SourceConfigurations", "Weldment Profile",
                           "Native size names preserved by Save As")
        sketch.SourceConfigurations = [name for _, name in CONFIGS]
        sketch.setEditorMode("SourceConfigurations", 1)
        doc.recompute()
        edit_radius(doc)
        doc.Meta = {**doc.Meta, NATIVE_PROFILE: str(path),
                    "NativeWeldmentProfileSHA256": sha256(raw).hexdigest()}
        return doc
    except Exception:
        App.closeDocument(doc.Name)
        raise


def edit_radius(doc):
    import FreeCAD as App

    sketch = doc.getObject("Profile")
    require(sketch is not None and doc.Objects == [sketch] and sketch.TypeId == "Sketcher::SketchObject"
            and sketch.Label == "Sketch1" and sketch.Placement.isIdentity() and not sketch.ExpressionEngine,
            "Keep the original native angle sketch and placement")
    require(sketch.SourceConfigurations == [name for _, name in CONFIGS],
            "Keep the original angle size catalog")
    expected = [("Block", index) for index in BLOCKED] + list(RELATIONS) + [("Radius", 8)]
    layout = [(c.Type, c.First, c.FirstPos, c.Second, c.SecondPos) for c in sketch.Constraints]
    padded = [(kind, first, *(ends or (0, -2000, 0))) for kind, first, *ends in expected]
    require(layout == padded and sketch.Constraints[RADIUS].Name == "Radius_1"
            and all(c.Third == -2000 and c.ThirdPos == 0 for c in sketch.Constraints),
            "Keep the native angle constraint layout and its inner-radius driver")
    require(sketch.getDriving(RADIUS) and sketch.solve() == 0 and sketch.FullyConstrained,
            "The native angle sketch must solve with a driving inner radius")
    radius_mm = sketch.getDatum(RADIUS).Value
    validate_radius(radius_mm / 1000)
    geometry = sketch.Geometry
    require(tuple(item.TypeId for item in geometry) == ("Part::GeomLineSegment",) * 6 + ("Part::GeomArcOfCircle",) * 3
            and tuple(i for i in range(len(geometry)) if sketch.getConstruction(i)) == CONSTRUCTION,
            "Keep the original angle section and its two construction edges")
    lines, arcs = geometry_parameters(radius_mm)
    for i, (start, end) in enumerate((*lines, *((start, end) for start, _, end in arcs))):
        require(same((sketch.getPoint(i, 1) - App.Vector(*start, 0)).Length, 0) and
                same((sketch.getPoint(i, 2) - App.Vector(*end, 0)).Length, 0),
                "The angle section endpoints differ from the measured profile")
    for curve, points in zip(geometry[6:], arcs, strict=True):
        start, centre, end = (App.Vector(*xy, 0) for xy in points)
        middle = curve.value((curve.FirstParameter + curve.LastParameter) / 2)
        require(same((centre - curve.Center).Length, 0) and
                same((middle - arc_midpoint(start, centre, end)).Length, 0),
                "An arc differs from the measured angle section")
    shape = sketch.Shape
    require(shape.isValid() and len(shape.Wires) == 1 and len(shape.Edges) == 7 and shape.Wires[0].isClosed(),
            "The angle outline must form one valid closed wire")
    return radius_mm / 1000


def write_fields(data, values):
    edited = bytearray(data)
    for offset, value in values:
        pack_into("<d", edited, offset, value)
    return bytes(edited)


def replacements_for(streams, profile, radius):
    centre = .003 + radius
    offset = profile.history_shift
    history = [(field + offset, radius) for field in RADIUS_FIELDS]
    history.extend((field + offset, centre) for field in CENTRE_FIELDS)
    history.append((25047 + offset, sqrt(2) * centre))
    display = [(field + profile.display_shift, centre) for field in DISPLAY_FIELDS]
    pmi = pmi_field(streams[PMI], profile.radius_m)
    pattern = rb'<Dimension Name="Radius_1">R[0-9]+(?:\.[0-9]+)?</Dimension>'
    value = f"{radius * 1000:.12f}".rstrip("0").rstrip(".")
    keyword, matches = re.subn(pattern, f'<Dimension Name="Radius_1">R{value}</Dimension>'.encode(), streams[KEYWORDS])
    require(matches == 2, "Expected two named native angle radius keyword values")
    return {HISTORY: write_fields(streams[HISTORY], history), DISPLAY: write_fields(streams[DISPLAY], display),
            CONFIG: write_fields(streams[CONFIG], ((92, radius),)),
            PMI: streams[PMI].replace(pmi, pmi.replace(pack(">d", profile.radius_m), pack(">d", radius))),
            KEYWORDS: keyword}


def export_document(doc, target):
    from ..native_configured_cut_records import tools

    source = Path(doc.Meta[NATIVE_PROFILE]).resolve()
    target = Path(target)
    require(target.name.casefold() != "pipe.sldlfp" and target.resolve() != source and not target.exists(),
            "Choose a new .SLDLFP path for the native angle profile")
    radius = edit_radius(doc)
    codec, _ = tools()
    archive = codec["read_archive"](source)
    require(sha256(archive.data).hexdigest() == doc.Meta["NativeWeldmentProfileSHA256"],
            "The native angle profile source changed")
    streams = {name: member.expanded for name, member in archive.streams.items()}
    profile = read_profile(streams)
    payload = archive.data
    if abs(radius - profile.radius_m) > 1e-14:
        replacements = replacements_for(streams, profile, radius)
        payload = codec["rewrite_archive"](archive, replacements)
        written = codec["parse_archive"](payload)
        output = {name: member.expanded for name, member in written.streams.items()}
        require(output == {**streams, **replacements} and near_m(read_profile(output).radius_m, radius),
                "The repacked angle library profile failed validation")
    require(source.read_bytes() == archive.data, "The native angle profile source changed during Save As")
    destination = target.open("xb")
    try:
        with destination:
            destination.write(payload)
    except OSError:
        target.unlink(missing_ok=True)
        raise
