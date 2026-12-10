# SPDX-License-Identifier: LGPL-2.1-or-later
"""Reconstruct the measured SOLIDWORKS 2022 Pad depth and preserve its source version."""

from hashlib import sha256
from math import isclose, isfinite
from pathlib import Path
from struct import error as StructError
from xml.etree.ElementTree import ParseError
from zlib import error as ZlibError

import FreeCAD as App
import Part


MARKER = "FreeWorksNativeCylinder2022"
SOURCE_PIN = "FreeWorksNativeCylinder2022Source"
FEATURES = ("Sketch1", "Boss-Extrude1")
TYPES = ("Sketcher::SketchObject", "PartDesign::Pad")
UNSUPPORTED = ("Keep source version supports a depth edit of the measured SOLIDWORKS 2022 centered R10 "
               "cylinder with one blind Pad. Save other edits as FCStd.")


def _read(path):
    from .sldtree.reader import MAX_FILE_SIZE

    with Path(path).open("rb") as stream:
        payload = stream.read(MAX_FILE_SIZE + 1)
    if not 0 < len(payload) <= MAX_FILE_SIZE:
        raise ValueError("The native 2022 source exceeds the supported archive size.")
    return payload


def annotate(tree, path):
    """Recognize the 15000 driver from its own ordered records and feature ownership."""
    modeling = [feature for feature in tree["features"] if feature.get("kind") != "plane"]
    if [(feature.get("name"), feature.get("type")) for feature in modeling] != [
            (FEATURES[0], "ProfileFeature"), (FEATURES[1], "Extrusion")]:
        return None
    sketch, pad = modeling
    parsed_sketch = sketch.get("sketch", {})
    curves, dims = parsed_sketch.get("segments", []), parsed_sketch.get("dimensions", [])
    if (any(feature.get("suppressed") for feature in modeling)
            or sketch.get("parents") != ["Front Plane"] or pad.get("parents") != [FEATURES[0]]
            or pad.get("end") != "blind" or pad.get("operation") != "join"
            or any(pad.get(property) for property in ("reverse", "both_directions", "draft"))
            or len(curves) != 1 or len(dims) != 1 or dims[0].get("driving") is not None
            or dims[0].get("name") != "D1@Sketch1" or dims[0].get("system_value") != .01):
        return None
    curve = curves[0]
    if (curve.get("kind") != "arc" or not curve.get("full_circle") or curve.get("construction")
            or not _near(curve.get("radius", -1), 10) or curve.get("center") != [0, 0, 0]):
        return None
    try:
        from . import native_cylinder_2022_records as records

        payload = _read(path)
        archive = records.ARCHIVE["parse_archive"](payload)
        qualified = records.qualify_archive(archive)
        depth = qualified["depth_m"]
        if not _near(pad.get("depth", -1), depth * 1000):
            return None
        members = records.stream_data(archive)
        records.replacements(members, depth, depth)
        if not records.is_returned(members):
            records.geometry_evidence(members[records.PARTITION])
    except (OSError, KeyError, ValueError, ParseError, StructError, ZlibError, ImportError):
        return None
    for dim in (*sketch.get("dimensions", []), dims[0]):
        if dim.get("name") == "D1@Sketch1" and dim.get("system_value") == .01:
            dim["driving"] = True
    return sha256(payload).hexdigest()


def _near(actual, expected):
    return isclose(actual, expected, abs_tol=1e-7, rel_tol=0)


def _identity(placement):
    return placement.Base.Length < 1e-7 and placement.Rotation.isSame(App.Rotation(), 1e-7)


def _require(test, reason=UNSUPPORTED):
    if not test:
        raise ValueError(reason)


def _live_depth(body):
    features = [feature for feature in body.Group if feature.TypeId not in ("PartDesign::Plane", "PartDesign::Line")]
    _require(tuple(feature.TypeId for feature in features) == TYPES and body.Tip == features[-1])
    sketch, pad = features
    _require((sketch.Label, pad.Label) == FEATURES and all(
        _identity(obj.Placement) and not obj.ExpressionEngine and not getattr(obj, "Suppressed", False)
        for obj in (body, sketch, pad)))
    _require(sketch.GeometryCount == 1 and len(sketch.Constraints) == 1 and not sketch.getConstruction(0))
    curve = sketch.Geometry[0]
    dimension = sketch.Constraints[0]
    _require(isinstance(curve, Part.Circle) and _near(curve.Radius, 10) and curve.Center.Length < 1e-7
             and _near(curve.Axis.z, 1) and dimension.Type == "Radius" and dimension.First == 0
             and sketch.getDriving(0) and _near(sketch.getDatum(0).Value, 10))
    profile, refs = pad.Profile
    _require(profile == sketch and not refs and pad.Type == "Length" and pad.SideType == "One side"
             and not pad.Midplane and not pad.Reversed and pad.AlongSketchNormal and not pad.UseCustomVector
             and _near(pad.TaperAngle.Value, 0) and _near(pad.Offset.Value, 0))
    depth = pad.Length.Value
    _require(isfinite(depth) and 10 <= depth <= 25, "The qualified 2022 Pad depth interval is 10 to 25 mm.")
    shape = body.Shape
    _require(len(shape.Solids) == 1 and len(shape.Faces) == 3 and shape.isValid() and shape.isClosed())
    reference = Part.makeCylinder(10, depth)
    _require(shape.cut(reference).Volume + reference.cut(shape).Volume < 1e-8,
             "The live shape differs from the measured centered blind cylinder.")
    return depth


def remember(doc, body, source_pin):
    try:
        _live_depth(body)
    except ValueError:
        return
    doc.Meta = {**doc.Meta, MARKER: "1", SOURCE_PIN: source_pin}


def write(doc, body, source, target, same_solid):
    from . import native_cylinder_2022_records as records

    _require(doc.Meta.get(MARKER) == "1")
    try:
        payload = _read(source)
    except OSError as exc:
        raise ValueError("The original SOLIDWORKS 2022 source is unavailable.") from exc
    _require(sha256(payload).hexdigest() == doc.Meta.get(SOURCE_PIN),
             "The original SOLIDWORKS 2022 bytes changed after Open.")
    encoded = records.rewrite(payload, _live_depth(body))
    with target.open("xb") as output:
        output.write(encoded)
    _require(same_solid(body, target), "The staged 2022 file differs from the live cylinder shape.")
