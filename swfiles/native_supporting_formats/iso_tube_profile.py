# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit the native driving dimensions on the measured rounded ISO tube layouts."""

from dataclasses import dataclass
from hashlib import sha256
from math import hypot, isclose, isfinite
from pathlib import Path
import re
from struct import pack_into, unpack_from

from .iso_pipe_profile import require
from .iso_tube_geometry import DRIVERS, Tube, add_geometry, validate_sketch
from .iso_tube_layouts import RECT_FIELDS, SQUARE_FIELDS
from ..sldtree.archive import read_names
from ..sldtree.keywords import _parse_xml, read_history
from ..sldtree.legacy_markers import read_legacy_sketches


CONFIG = "Contents/CnfgObjs"
DISPLAY = "Contents/DisplayLists"
PMI = "Contents/PMISemanticDataDB"
KEYWORDS = "swXmlContents/KeyWords"
NATIVE_PROFILE = "FreeWorksISOTubeProfile"
SOURCE_HASH = "NativeWeldmentProfileSHA256"
PMI_VALUE = b"\xa5value\xcb"
DIMENSION_FIELDS = {"D1": "outer_radius", "Thickness": "thickness", "V_leg": "height", "H_leg": "width"}


@dataclass(frozen=True)
class Layout:
    square: bool
    slot: int
    catalog: tuple[tuple[str, str], ...]
    history_bytes: int
    display_bytes: int
    configuration_bytes: int
    unchanged_configuration_digest: str
    fields: dict

    @property
    def history(self):
        return f"Contents/Config-{self.slot}-ResolvedFeatures"


LAYOUTS = (
    Layout(True, 0, (("0", "20 x 20 x 2"), ("2", "30 x 30 x 2.6"), ("3", "40 x 40 x 4"), ("4", "80 x 80 x 5")),
           33134, 10019, 804, "13566c8254511c7ceca4e6c63421af6878c29929baaa18a987b8545361275a71", SQUARE_FIELDS),
    Layout(False, 1, (("1", "50 x 30 x 2.6"), ("2", "60 x 40 x 3.2"), ("3", "70 x 40 x 5"), ("4", "120 x 80 x 8")),
           33780, 9797, 964, "a6c98fe73805ab0239ab3a93a5868dcdc64c3c6c7727b5d36e96274779a9a4ef", RECT_FIELDS),
)


def match_layout(streams):
    for layout in LAYOUTS:
        if len(streams.get(layout.history, b"")) in (layout.history_bytes, layout.history_bytes + 49):
            return layout
    return None


def valid_section(section, square):
    width, height, radius, thickness = section.width, section.height, section.radius, section.thickness
    require(all(isfinite(n) for n in (width, height, radius, thickness))
            and thickness >= .001 and thickness + .001 <= radius and radius + .001 <= min(width, height) / 2
            and (not square or abs(width - height) < 1e-9),
            "The dimensions must leave straight edges and a positive inner corner radius")
    return section


def values(section):
    width, height, radius, thickness = section.width, section.height, section.radius, section.thickness
    x, y = section.quarter()
    sizes = {"width": width, "height": height, "outer_radius": radius, "thickness": thickness,
             "xext": width / 2, "yext": height / 2, "xctr": x, "yctr": y,
             "xint": width / 2 - thickness, "yint": height / 2 - thickness,
             "centre_distance": hypot(x, y), "diagonal": hypot(width, height) / 2}
    return {key: value / 1000 for key, value in sizes.items()}


def native_fields(stream, layout, stock_layout):
    for field, signed_offsets in layout.fields[stream].items():
        for entry in signed_offsets:
            at = abs(entry)
            # The initial OEM resave inserts header fields after the point
            # pool and after the display bounding box.
            if stock_layout:
                if stream == layout.history and at > 19000:
                    at -= 49
                elif stream == DISPLAY and at > 80:
                    at -= 6
            yield at, field, 1 if entry > 0 else -1


def related_dimensions(layout):
    return {label: ("width" if layout.square and label == "V_leg" else field)
            for label, field in DIMENSION_FIELDS.items() if not layout.square or label != "H_leg"}


def pmi_fields(data, numbers, layout):
    require(data.startswith(b"unqlite"), "Expected the native tube PMI record store")
    for name, field in related_dimensions(layout).items():
        label = (name + "@Sketch1").encode()
        anchor = bytes((0xa0 + len(label),)) + label
        require(data.count(anchor) == 1, f"Unexpected owner for tube annotation {name}")
        start = data.index(anchor)
        key = data.find(PMI_VALUE, start, start + 230)
        require(key > start, f"No native tube PMI value for {name}")
        at = key + len(PMI_VALUE)
        actual, = unpack_from(">d", data, at)
        require(isclose(actual, numbers[field], rel_tol=0, abs_tol=2e-12),
                f"Native tube PMI dimension {name} disagrees with the configuration")
        yield at, field


def check_keywords(data, numbers, layout):
    root = _parse_xml(data)
    roster = tuple((item.get("id"), item.get("Name")) for item in root.findall("Configuration"))
    require(roster == layout.catalog, "The native tube catalog does not match the measured sizes")
    labels = related_dimensions(layout)
    for tag, name, ident in (("Sketch", "Sketch1", "9"), ("Feature", "LibFeat1", "24")):
        owners = [row for row in root.findall(tag) if row.get("Name") == name and row.get("id") == ident]
        require(len(owners) == 1, "Unexpected tube feature for the driving dimensions")
        pairs = [(row.get("Name"), row.text or "") for row in owners[0].findall("Dimension")]
        dims = dict(pairs)
        require(len(pairs) == len(labels) and set(dims) == set(labels), "Unexpected native tube dimensions")
        for dim, field in labels.items():
            stored = dims[dim]
            require(re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", stored)
                    and abs(float(stored) - numbers[field] * 1000) <= .0050001,
                    f"Native tube keyword {dim} disagrees with the configuration")


def check_history(streams, section, layout):
    body = streams[layout.history]
    names = read_names(body)
    owner = [item for item in names if item.value == "Sketch1" and item.object_id == 9]
    require(len(owner) == 1, "Expected the original native tube Sketch1")
    errors = []
    history = read_history(streams, errors)
    sketches = read_legacy_sketches(body, names, errors, feature_history=history)
    matches = [sketch for sketch in sketches if sketch.owner_offset == owner[0].offset]
    require(not errors and len(matches) == 1 and not matches[0].warnings,
            "The stored tube curves are no longer owned by Sketch1")
    arcs, lines = section.curves()
    segments = matches[0].segments
    require(len(segments) == 16, "The stored tube must contain sixteen sketch curves")

    def point(actual, xy):
        return all(abs(a - b) < 1e-7 for a, b in zip(actual, (*xy, 0), strict=True))

    for curve, (start, end) in zip(segments[:8], lines, strict=True):
        require(curve["kind"] == "line" and not curve["construction"]
                and point(curve["start"], start) and point(curve["end"], end),
                "The stored tube line differs from its controlling dimensions")
    for curve, (centre, start, end, radius) in zip(segments[8:], arcs, strict=True):
        require(curve["kind"] == "arc" and not curve["construction"] and not curve["full_circle"]
                and curve["direction"] == 1 and abs(curve["radius"] - radius) < 1e-7
                and point(curve["center"], centre) and point(curve["start"], start) and point(curve["end"], end),
                "The stored tube arc differs from its controlling dimensions")


def read_profile(streams, layout):
    require({*layout.fields, PMI, KEYWORDS}.issubset(streams), "The native tube profile is missing records")
    stock = len(streams[layout.history]) == layout.history_bytes
    require(len(streams[layout.history]) in (layout.history_bytes, layout.history_bytes + 49)
            and len(streams[DISPLAY]) == layout.display_bytes + (0 if stock else 6)
            and len(streams[f"Contents/Config-{layout.slot}-LWDATA"]) == 1391,
            "The native tube sketch uses an unmeasured record layout")
    config = streams[CONFIG]
    require(len(config) == layout.configuration_bytes, "Unexpected native tube configuration size")
    untouched = bytearray(config)
    decoded = {}
    for at, key, sign in native_fields(CONFIG, layout, stock):
        decoded[key] = sign * unpack_from("<d", config, at)[0] * 1000
        untouched[at:at + 8] = bytes(8)
    require(sha256(untouched).hexdigest() == layout.unchanged_configuration_digest,
            "The native tube size table differs outside the active design dimensions")
    section = valid_section(Tube(decoded["width"], decoded.get("height", decoded["width"]),
                                 decoded["outer_radius"], decoded["thickness"]), layout.square)
    measured = values(section)
    for key in layout.fields:
        for offset, name, sign in native_fields(key, layout, stock):
            value, = unpack_from("<d", streams[key], offset)
            require(isclose(value, sign * measured[name], rel_tol=0, abs_tol=2e-12),
                    f"Stored tube field {name} disagrees with the saved geometry")
    check_history(streams, section, layout)
    check_keywords(streams[KEYWORDS], measured, layout)
    tuple(pmi_fields(streams[PMI], measured, layout))
    return section, stock


def read_sketch(doc, layout):
    sketch = doc.getObject("Profile")
    require(sketch is not None and doc.Objects == [sketch] and sketch.TypeId == "Sketcher::SketchObject"
            and sketch.Label == "Sketch1" and sketch.Placement.isIdentity(),
            "Keep the original tube profile sketch and placement")
    require(sketch.SourceConfigurations == [name for _, name in layout.catalog],
            "Keep the original tube size catalog")
    measured = {}
    for dim in related_dimensions(layout):
        quantity = sketch.getDatum(DRIVERS[dim])
        measured[dim] = quantity.Value
    height = measured["V_leg"]
    section = valid_section(Tube(measured.get("H_leg", height), height, measured["D1"], measured["Thickness"]),
                            layout.square)
    validate_sketch(sketch, section, layout.square)
    return section


def open_document(path, raw, streams, layout):
    import FreeCAD as App

    section, _ = read_profile(streams, layout)
    doc = App.newDocument("WeldmentProfile")
    try:
        doc.Label = path.stem
        sketch = doc.addObject("Sketcher::SketchObject", "Profile")
        sketch.Label = "Sketch1"
        add_geometry(sketch, section, layout.square)
        sketch.addProperty("App::PropertyStringList", "SourceConfigurations", "Weldment Profile",
                           "Native size names preserved by Save As")
        sketch.SourceConfigurations = [value for _, value in layout.catalog]
        sketch.setEditorMode("SourceConfigurations", 1)
        doc.recompute()
        read_sketch(doc, layout)
        doc.Meta = {**doc.Meta, NATIVE_PROFILE: str(path), SOURCE_HASH: sha256(raw).hexdigest()}
        return doc
    except Exception:
        App.closeDocument(doc.Name)
        raise


def changes(streams, layout, stock, old, new):
    previous, wanted = values(old), values(new)
    updated = {}
    for member in layout.fields:
        body = bytearray(streams[member])
        for at, field, sign in native_fields(member, layout, stock):
            if previous[field] != wanted[field]:
                pack_into("<d", body, at, sign * wanted[field])
        if body != streams[member]:
            updated[member] = bytes(body)
    pmi = bytearray(streams[PMI])
    for at, field in pmi_fields(pmi, previous, layout):
        if previous[field] != wanted[field]:
            pack_into(">d", pmi, at, wanted[field])
    updated[PMI] = bytes(pmi)
    keywords = streams[KEYWORDS]
    for dim, field in related_dimensions(layout).items():
        if previous[field] == wanted[field]:
            continue
        prefix = f'<Dimension Name="{dim}">'.encode()
        text = f"{wanted[field] * 1000:.12f}".rstrip("0").rstrip(".").encode()
        keywords, n = re.subn(re.escape(prefix) + rb"[^<>]+</Dimension>", prefix + text + b"</Dimension>", keywords)
        require(n == 2, f"Expected two saved values for native tube dimension {dim}")
    updated[KEYWORDS] = keywords
    return updated


def export_document(doc, target):
    from ..native_configured_cut_records import tools

    source = Path(doc.Meta[NATIVE_PROFILE]).resolve()
    target = Path(target)
    require(target.name.casefold() != "pipe.sldlfp" and target.resolve() != source and not target.exists(),
            "Choose a new .SLDLFP path for the native tube profile")
    codec, _ = tools()
    archive = codec["read_archive"](source)
    require(sha256(archive.data).hexdigest() == doc.Meta[SOURCE_HASH], "The native tube profile source changed")
    streams = {name: member.expanded for name, member in archive.streams.items()}
    layout = match_layout(streams)
    require(layout is not None, "The original tube format could not be determined")
    before, stock = read_profile(streams, layout)
    after = read_sketch(doc, layout)
    body = archive.data
    previous, wanted = values(before), values(after)
    if any(abs(value - previous[field]) > 1e-14 for field, value in wanted.items()):
        updated = changes(streams, layout, stock, before, after)
        body = codec["rewrite_archive"](archive, updated)
        written = codec["parse_archive"](body)
        result = {name: member.expanded for name, member in written.streams.items()}
        require(result == {**streams, **updated}, "The repacked native tube altered unrelated streams")
        observed, _ = read_profile(result, layout)
        require(all(isclose(value, wanted[field], rel_tol=0, abs_tol=1e-14)
                    for field, value in values(observed).items()), "The written tube differs from the edited sketch")
    require(source.read_bytes() == archive.data, "The native tube source changed during Save As")
    destination = target.open("xb")
    try:
        with destination:
            destination.write(body)
    except OSError:
        target.unlink(missing_ok=True)
        raise
