"""Open and save qualified native ISO weldment profile sketches."""

from hashlib import sha256
from pathlib import Path
from runpy import run_path
from tempfile import TemporaryDirectory

from . import iso_angle_profile, iso_pipe_profile, iso_sb_profile, iso_tube_profile
from ..sldtree.container import read_streams


STOCK_SHA = "21b4bd5832947af5ec4650ce8f969260ef0659b9b51672845de2ac1f93e1d5b8"
EDITED_SHA = "5349467416f345feffaf61d0785117b48b541df87705d8bfc6b1005da609d89f"
FILE_NAME = "pipe.sldlfp"
SOURCE_PATH = "NativeWeldmentProfile"
SOURCE_HASH = "NativeWeldmentProfileSHA256"
GEOMETRY = ("Part::GeomCircle",) * 2 + ("Part::GeomPoint",) * 4


def known_profile(path):
    profile = iso_pipe_profile.read(path)
    if path.name.casefold() != FILE_NAME or profile.source_hash not in (STOCK_SHA, EDITED_SHA):
        raise ValueError("Expected the qualified ISO pipe.sldlfp profile")
    return profile


def catalog(profile):
    return [f"{name}: inside {inner:g} mm, outside {outer:g} mm"
            for name, (inner, outer) in zip(profile.configuration_names, profile.configured_sizes_mm, strict=True)]


def open_document(path):
    import FreeCAD as App

    path = Path(path).resolve()
    if path.name.casefold() != FILE_NAME:
        iso_pipe_profile.require(0 < path.stat().st_size < 4 * 1024 * 1024,
                                 "Expected a bounded native library profile")
        raw = path.read_bytes()
        family, streams = read_streams(raw)
        iso_pipe_profile.require(family == "modern", "Expected a modern native library profile")
        tube = iso_tube_profile.match_layout(streams)
        if tube is not None:
            return iso_tube_profile.open_document(path, raw, streams, tube)
        if iso_sb_profile.matches_layout(streams):
            return iso_sb_profile.open_document(path, raw, streams)
        return iso_angle_profile.open_document(path, raw, streams)
    profile = known_profile(path)
    doc = iso_pipe_profile.open_sketch(path)
    try:
        if doc.Meta[SOURCE_HASH] != profile.source_hash:
            raise ValueError("The native profile changed during Open")
        sketch = doc.Profile
        sketch.addProperty("App::PropertyStringList", "SourceConfigurations", "Weldment Profile",
                           "Native catalog dimensions as opened")
        sketch.SourceConfigurations = catalog(profile)
        sketch.setEditorMode("SourceConfigurations", 1)
        doc.Label = path.stem
        return doc
    except Exception:
        App.closeDocument(doc.Name)
        raise


def constraint_layout():
    for index, name in enumerate(("In_dia", "Out_dia")):
        yield "Coincident", "", index, 3, -1, 1
        yield "Diameter", name, index, 0, -2000, 0
    for index, axis in enumerate((-2, -1, -2, -1), start=2):
        yield "PointOnObject", "", index, 1, 1, 0
        yield "PointOnObject", "", index, 1, axis, 0


def edited_inside(doc, profile):
    require, same = iso_pipe_profile.require, iso_pipe_profile.same
    sketch = doc.Profile
    require(doc.Objects == [sketch] and sketch.TypeId == "Sketcher::SketchObject"
            and sketch.Label == "Sketch1" and sketch.Placement.isIdentity() and not sketch.ExpressionEngine,
            "Keep the original centered ISO pipe sketch")
    require(sketch.SourceConfigurations == catalog(profile), "Keep the original source size catalog")
    geometry = sketch.Geometry
    require(tuple(entity.TypeId for entity in geometry) == GEOMETRY
            and tuple(sketch.getConstruction(index) for index in range(len(geometry))) == (False, False) + (True,) * 4,
            "Keep both pipe circles and four construction pierce points")
    constraints = sketch.Constraints
    layout = ((item.Type, item.Name, item.First, item.FirstPos, item.Second, item.SecondPos)
              for item in constraints)
    require(tuple(layout) == tuple(constraint_layout()) and all(
        item.Third == -2000 and item.ThirdPos == 0 for item in constraints),
        "Keep the native pipe constraint layout")
    require(sketch.getDriving(1) and sketch.getDriving(3) and sketch.solve() == 0 and sketch.FullyConstrained,
            "Both pipe diameters must remain driving")
    inside, outside = (sketch.getDatum(index).Value for index in (1, 3))
    require(same(outside, profile.outside_mm), "Keep the outside diameter at 21.3 mm")
    for circle, diameter in zip(geometry[:2], (inside, outside), strict=True):
        require(same(circle.Center.Length, 0) and same(circle.Axis.x, 0) and same(circle.Axis.y, 0)
                and same(circle.Axis.z, 1) and same(2 * circle.Radius, diameter),
                "Expected the two measured origin-centered pipe circles")
    for point, expected in zip(geometry[2:], profile.cardinal_points_mm, strict=True):
        require(all(same(actual, measured) for actual, measured in zip((point.X, point.Y, point.Z), expected, strict=True)),
                "Keep all four outer pierce points")
    return inside


def export_profile(doc, target):
    if iso_tube_profile.NATIVE_PROFILE in doc.Meta:
        return iso_tube_profile.export_document(doc, target)
    if iso_sb_profile.NATIVE_PROFILE in doc.Meta:
        return iso_sb_profile.export_document(doc, target)
    if iso_angle_profile.NATIVE_PROFILE in doc.Meta:
        return iso_angle_profile.export_document(doc, target)
    require, same = iso_pipe_profile.require, iso_pipe_profile.same
    source = Path(doc.Meta[SOURCE_PATH]).resolve()
    target = Path(target)
    require(target.name.casefold() == FILE_NAME and source != target.resolve() and not target.exists(),
            "Choose pipe.SLDLFP in a new output folder")
    profile = known_profile(source)
    require(doc.Meta[SOURCE_HASH] == profile.source_hash, "The source ISO pipe profile changed")
    inside = edited_inside(doc, profile)
    if same(inside, profile.inside_mm):
        payload = source.read_bytes()
        require(sha256(payload).hexdigest() == profile.source_hash, "The source ISO profile changed during Save As")
    else:
        require(profile.source_hash == STOCK_SHA and same(inside, 15.5),
                "The qualified native edit changes the stock inside diameter from 16.7 mm to 15.5 mm")
        writer = (Path(__file__).resolve().parents[1] /
                  "native_trial/cylinder_core/supporting-types/library-profiles/write_iso_pipe_edit.py")
        with TemporaryDirectory(prefix="freeworks-iso-pipe-", dir=target.parent) as temporary:
            staged = Path(temporary) / target.name
            run_path(str(writer))["write"](source, staged)
            payload = staged.read_bytes()
        require(sha256(payload).hexdigest() == EDITED_SHA, "The native writer did not reproduce the qualified ISO pipe")
    output = target.open("xb")
    try:
        with output:
            output.write(payload)
    except OSError:
        target.unlink(missing_ok=True)
        raise
