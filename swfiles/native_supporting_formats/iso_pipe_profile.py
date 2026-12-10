"""Read the measured native ISO pipe weldment profile and expose an editable sketch."""

from dataclasses import dataclass
from hashlib import sha256
from math import dist, isclose
from pathlib import Path
import re
from struct import pack, unpack_from


@dataclass(frozen=True)
class PipeProfile:
    inside_mm: float
    outside_mm: float
    cardinal_points_mm: tuple[tuple[float, float, float], ...]
    configured_sizes_mm: tuple[tuple[float, float], ...]
    configuration_names: tuple[str, ...]
    source_hash: str


def require(condition, message):
    if not condition:
        raise ValueError(message)


def same(a, b):
    return isclose(a, b, rel_tol=0, abs_tol=1e-7)


def wide(label):
    return b"\xff\xfe\xff" + bytes([len(label)]) + label.encode("utf-16-le")


def positions(data, marker):
    return tuple(hit.start() for hit in re.finditer(re.escape(marker), data))


def class_end(data, name):
    marker = pack("<HHH", 0xffff, 1, len(name)) + name.encode("ascii")
    require(data.count(marker) == 1, f"Expected the native {name} class")
    return data.index(marker) + len(marker)


def diameter(payload, name, dimension_table):
    marker = b"\x04\x80" + wide(name)
    require(payload.count(marker) == 1, f"Expected one named {name} length parameter")
    at = payload.index(marker)
    structure = pack("<d", 2) + b"\xff" * 4 + bytes(4) + wide("") + bytes(2)
    field = at + len(marker)
    require(at >= dimension_table and payload[field:field + len(structure)] == structure,
            f"The {name} parameter header differs from the measured diameter record")
    value, = unpack_from("<d", payload, field + len(structure))
    require(0 < value < 1, f"The {name} diameter is outside the measured units")
    return value * 1000


def configurations(data):
    class_end(data, "moPartConfigObject_c")
    first_pair = class_end(data, "moParameterNameValuePair")
    template = pack("<IId", 0, 1, -1)
    values = {}
    for name in ("In_dia", "Out_dia"):
        marker = wide(name)
        roster = []
        for at in positions(data, marker):
            field = at + len(marker)
            if at != first_pair and data[at - 2:at] != b"\x03\x80":
                continue
            require(data[field + 8:field + 8 + len(template)] == template,
                    f"Malformed configuration parameter for {name}")
            value, = unpack_from("<d", data, field)
            require(0 < value < 1, f"Configuration parameter {name} is outside the measured units")
            roster.append(value * 1000)
        require(len(roster) == 3, "Expected the three configurations in the measured ISO pipe")
        values[name] = tuple(roster)
    result = tuple(zip(values["In_dia"], values["Out_dia"], strict=True))
    require(all(inner < outer for inner, outer in result), "A configured inner circle exceeds the outer circle")
    return result


def configuration_names(data, sizes):
    from swfiles.sldtree.keywords import _parse_xml

    root = _parse_xml(data)
    rows = root.findall("./Configuration")
    require(len(rows) == len(sizes), "Configuration names and numeric parameter pairs disagree")
    names = []
    for row, (inside, outside) in zip(rows, sizes, strict=True):
        name = row.get("Name", "")
        match = re.fullmatch(r"([0-9]+\.[0-9]+) x ([0-9]+\.[0-9]+)", name)
        require(match and same(float(match[1]), outside)
                and same(float(match[2]), (outside - inside) / 2),
                f"The catalog name {name!r} disagrees with the measured pipe section")
        names.append(name)
    return tuple(names)


def decode_geometry(payload, first_profile, first_dimension, inside, outside):
    from swfiles.sldtree import legacy_markers
    from swfiles.sldtree.archive import read_names

    profile, = [item for item in read_names(payload) if item.value == "Sketch1" and item.object_id is not None]
    require(first_profile <= profile.offset < first_dimension, "The measured library sketch has an unexpected owner")
    records, = legacy_markers._record_lists(payload)
    require(len(records.points) == 8 and len(records.curves) == 2
            and profile.offset < records.first < records.curves[-1] < first_dimension,
            "Expected one measured profile with eight native point records and two circles")
    points = tuple(legacy_markers._point_coordinates(payload, at) for at in records.points)
    require(points[0] == (0, 0, 0) and points[4] is None
            and all(points[index] is not None for index in (1, 2, 3, 5, 6, 7))
            and legacy_markers._external_record(payload, records.points[4]),
            "Unexpected origin or external point reference")
    for index, (at, expected) in enumerate(zip(records.curves, (inside, outside), strict=True), 1):
        fields = legacy_markers._curve_fields(payload, at)
        require(fields is not None and unpack_from("<H", payload, at + 37)[0] == 4
                and unpack_from("<H", payload, at + 29)[0] == 2
                and unpack_from("<HHIdiH4i", payload, fields) == (index, index, 1, -1, 1, 0, -2, -2, -2, -2),
                "The circle does not have the measured indexed center and radial record")
        require(same(2 * dist(points[0], points[index]), expected),
                "The solved circle disagrees with the native diameter parameter")
    quadrants = tuple(points[i] for i in (3, 5, 6, 7))
    radius = outside / 2
    require(all(same(a, b) for actual, expected in zip(
        quadrants, ((0, radius, 0), (-radius, 0, 0), (0, -radius, 0), (radius, 0, 0)), strict=True)
                for a, b in zip(actual, expected, strict=True)),
            "The four measured outer pierce candidates are not cardinal points")
    return quadrants


def read(path):
    from swfiles.sldtree.container import read_streams

    path = Path(path)
    require(path.suffix.casefold() == ".sldlfp" and 0 < path.stat().st_size <= 4 * 1024 * 1024,
            "Expected a bounded .SLDLFP library feature")
    data = path.read_bytes()
    family, streams = read_streams(data)
    require(family == "modern", "Expected the modern native weldment profile archive")
    resolved, = [key for key in streams if key.endswith("-ResolvedFeatures")]
    payload = streams[resolved]
    class_end(payload, "moLibFeatDimFolder_c")
    class_end(payload, "moLibFeatRefFolder_c")
    library = class_end(payload, "moLibraryFeature_c")
    profile = class_end(payload, "moProfileFeature_c")
    dimension_table = class_end(payload, "sgCircleDim")
    parameter_table = class_end(payload, "moLengthParameter_c")
    require(library < profile < dimension_table < parameter_table
            and payload[parameter_table:parameter_table + 2 + len(wide("In_dia"))] == b"\x04\x80" + wide("In_dia"),
            "Unexpected ownership of the native sketch and diameter parameters")
    inside = diameter(payload, "In_dia", parameter_table)
    outside = diameter(payload, "Out_dia", parameter_table)
    sizes = configurations(streams["Contents/CnfgObjs"])
    names = configuration_names(streams["swXmlContents/KeyWords"], sizes)
    require(any(same(a, inside) and same(b, outside) for a, b in sizes),
            "The active sketch diameters differ from the saved configuration table")
    candidates = decode_geometry(payload, profile, dimension_table, inside, outside)
    return PipeProfile(inside, outside, candidates, sizes, names, sha256(data).hexdigest())


def open_sketch(path):
    import FreeCAD as App
    import Part
    import Sketcher

    path = Path(path).resolve()
    profile = read(path)
    doc = App.newDocument("WeldmentProfile")
    doc.Label = f"{path.stem} — ISO weldment profile"
    try:
        sketch = doc.addObject("Sketcher::SketchObject", "Profile")
        sketch.Label = "Sketch1"
        zero = App.Vector()
        for label, diameter_mm in (("In_dia", profile.inside_mm), ("Out_dia", profile.outside_mm)):
            index = sketch.addGeometry(Part.Circle(zero, App.Vector(0, 0, 1), diameter_mm / 2), False)
            sketch.addConstraint(Sketcher.Constraint("Coincident", index, 3, -1, 1))
            dimension = sketch.addConstraint(Sketcher.Constraint("Diameter", index, diameter_mm))
            sketch.renameConstraint(dimension, label)
        for x, y, z in profile.cardinal_points_mm:
            index = sketch.addGeometry(Part.Point(App.Vector(x, y, z)), True)
            sketch.addConstraint(Sketcher.Constraint("PointOnObject", index, 1, 1))
            # Pick the sketch axis through the original cardinal position.
            axis = -1 if x else -2
            sketch.addConstraint(Sketcher.Constraint("PointOnObject", index, 1, axis))
        doc.recompute()
        require(sketch.solve() == 0 and sketch.FullyConstrained, "The reconstructed pipe profile did not solve")
        doc.Meta = {**doc.Meta, "NativeWeldmentProfile": str(path), "NativeWeldmentProfileSHA256": profile.source_hash}
        return doc
    except Exception:
        App.closeDocument(doc.Name)
        raise
