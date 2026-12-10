"""Read the measured native Base Flange / circular forming-tool recipient history."""

from dataclasses import asdict, dataclass
from math import isclose, isfinite
from pathlib import Path, PureWindowsPath
from struct import unpack_from

from .sldtree.archive import read_classes, read_names, read_scalars
from .sldtree.container import read_streams
from .sldtree.frames import read_sketch_frames
from .sldtree.raw_array_sketches import read_raw_array_sketches
from .native_forming_tool_path import read_tool_paths


RESOLVED = "Contents/Config-0-ResolvedFeatures"


@dataclass(frozen=True)
class FormedSheet:
    sketch_id: int
    sketch: str
    outline: tuple
    flange_id: int
    flange: str
    thickness: float
    form_id: int
    form: str
    tool_path: str
    depth: float
    diameter: float
    inside: float
    outside: float


def require(condition, message):
    if not condition:
        raise ValueError(message)


def _one(items, description):
    choices = tuple(items)
    require(len(choices) == 1, f"Expected one {description}")
    return choices[0]


def _named_class(classes, names_by_offset, name):
    offset = _one((position for position, cls in classes if cls == name), name)
    return names_by_offset[offset + 6 + len(name)]


def _dimensions(names, scalars, embedded_start, embedded_end):
    def value(owner, label, scalar_id):
        row = _one((item for item in names if item.value == owner and
                    embedded_start < item.offset < embedded_end), f"embedded {owner}")
        end = next((item.offset for item in names if item.offset > row.offset and item.object_id is not None), embedded_end)
        name = _one((item for item in names if row.offset < item.offset < end and item.value == label), label)
        scalar = _one((item for item in scalars if item.name_offset == name.offset and item.object_id == scalar_id), label)
        require(isfinite(scalar.value), f"Invalid embedded {label}")
        return scalar.value * 1000

    depth = value("Boss-Extrude1", "Emboss Depth", 22)
    diameter = value("Sketch3", "Diameter", 21)
    inside = value("Fillet", "Inside Fillet Radius", 27)
    outside = value("Fillet2", "Outside Fillet Radius", 36)
    require(4.75 <= depth <= 5.375 and (diameter, inside, outside) == (50, 3, 5),
            "Unsupported embedded circular tool dimensions")
    return depth, diameter, inside, outside


def _outline(lines):
    require(len(lines) == 4 and all(line["kind"] == "line" and not line["construction"] for line in lines),
            "The base flange does not have four profile lines")
    edges = {frozenset((tuple(line["start"]), tuple(line["end"]))) for line in lines}
    points = set().union(*edges)
    require(len(points) == 4 and all(len(point) == 3 and point[2] == 0 for point in points),
            "The base-flange profile is not planar")
    x = max(point[0] for point in points)
    y = max(point[1] for point in points)
    require(x > 32 and y > 32, "Unsupported sheet footprint")
    corners = ((-x, -y, 0), (x, -y, 0), (x, y, 0), (-x, y, 0))
    require(edges == {frozenset((point, corners[(index + 1) % 4])) for index, point in enumerate(corners)},
            "Expected a centered rectangular base flange")
    return corners


def decode(streams):
    """Return outer-recipient semantic records for the measured three-feature sheet."""
    require("_DL_VERSION_17000/DLUpdateStamp" in streams, "Unsupported recipient archive version")
    data = streams[RESOLVED]
    classes = read_classes(data)
    names = read_names(data)
    lookup = {item.offset: item for item in names}
    flange = _named_class(classes, lookup, "moSMBaseFlange_c")
    form = _named_class(classes, lookup, "moFormToolInstance_c")
    tool = _one((position for position, cls in classes if cls == "moFormTool_c"), "embedded tool")
    flat = _one((position for position, cls in classes if cls == "moTemplateFlatPattern_c"), "sheet flat pattern")
    sheet = _named_class(classes, lookup, "moTemplateSheetMetal_c")
    sketch = _one((item for item in names if item.object_id == 26 and item.value == "Sketch1"
                   and item.offset < sheet.offset), "recipient sketch")
    require(sketch.offset < sheet.offset < flange.offset < form.offset < tool < flat
            and (sheet.object_id, flange.object_id, form.object_id) == (31, 46, 52),
            "Unsupported recipient feature order or ownership")
    require(form.offset - flange.offset == 2212 and flange.offset - sheet.offset == 7101,
            "Unsupported measured sheet-metal history framing")

    offsets = (-1803, -714, -690, -544, -520)
    thicknesses = [unpack_from("<d", data, flange.offset + relative)[0] * 1000 for relative in offsets]
    require(thicknesses == [2.0] * 5, "Base-flange thickness witnesses disagree")
    header = streams["Contents/Config-0-ModelHeader"]
    require(header == streams.get("Header2") and all(label.encode("utf-16le") in header
            for label in (flange.value, form.value)), "The active model header does not bind the recipient owners")

    # This scope has a duplicate Sketch1 ID elsewhere: restrict all sketch and tool scans
    # by owner offsets, not names or IDs taken from the embedded tool's Keywords.
    scalars = read_scalars(data, names)
    profiles = read_raw_array_sketches(data, names, [], scalars)
    base_profile = _one((profile for profile in profiles if profile.owner_offset == sketch.offset), "base-flange profile")
    frame = read_sketch_frames(data, names, [])[sketch.offset]["to_model"]
    require(frame == {"rotation": [1, 0, 0, 0, 1, 0, 0, 0, 1], "origin": [0, 0, 0], "scale": 1},
            "Unsupported base-flange support")
    require(not base_profile.relations and not base_profile.dimensions, "Unexpected base-flange sketch constraints")
    outline = _outline(base_profile.segments)
    placement = _one((profile for profile in profiles if profile.owner_offset < tool and
                      lookup[profile.owner_offset].object_id == 49 and profile.owner_offset > form.offset),
                     "form-tool placement sketch")
    guide = _one(placement.segments, "placement guide")
    require(guide["kind"] == "line" and guide["construction"] and guide["start"] == [0, 0, 0]
            and guide["end"][0] > 0 and guide["end"][1:] == [0, 0], "Unsupported form-tool placement")

    paths = read_tool_paths(data, manager=streams.get("Contents/CMgr"))
    path = paths.primary.text
    require(form.value.casefold() == (PureWindowsPath(path).stem + "1").casefold(),
            "The recipient tool name disagrees with its embedded source")
    depth, diameter, inside, outside = _dimensions(names, scalars, tool, flat)
    def stop_radius(tool_depth):
        return diameter / 2 - inside + ((inside + outside) ** 2 - (tool_depth - inside - outside) ** 2) ** 0.5

    actual_radius = guide["end"][0] * 2 ** 0.5
    # A native force rebuild updates the embedded tool and body while retaining
    # the prior centered construction guide. The caller checks the actual body.
    saved_prior_guide = paths.outer_alias is not None and stop_radius(4.75) <= actual_radius <= stop_radius(5.375)
    require(saved_prior_guide or isclose(actual_radius, stop_radius(depth), rel_tol=0, abs_tol=1e-8),
            "The placement guide disagrees with the embedded circular emboss")
    return FormedSheet(sketch.object_id, sketch.value, outline, flange.object_id, flange.value,
                      thicknesses[0], form.object_id, form.value, path, depth, diameter, inside, outside)


def read_recipient(path):
    source = Path(path)
    require(source.suffix.casefold() == ".sldprt" and 0 < source.stat().st_size <= 2 ** 20,
            "Expected one small forming-tool recipient part")
    _, streams = read_streams(source.read_bytes())
    return decode(streams)


def tree(source, record):
    return {"source": source, "units": "mm", "errors": [], "forming_recipient": asdict(record), "features": [
        {"name": record.sketch, "type": "ProfileFeature", "kind": "sketch", "native_id": record.sketch_id,
         "parents": [], "segments": [
             {"kind": "line", "construction": False, "start": point,
              "end": record.outline[(index + 1) % 4], "index": index}
             for index, point in enumerate(record.outline)]},
        {"name": record.flange, "type": "SMBaseFlange", "kind": "sheet_base_flange", "native_id": record.flange_id,
         "parents": [record.sketch], "thickness": record.thickness},
        {"name": record.form, "type": "FormToolInstance", "kind": "circular_forming_tool", "native_id": record.form_id,
         "parents": [record.flange], "depth": record.depth},
    ]}
