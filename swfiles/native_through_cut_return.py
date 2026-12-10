# SPDX-License-Identifier: LGPL-2.1-or-later
"""Bind a measured earlier-format SOLIDWORKS through-cut to its native source."""

from hashlib import sha256
from math import isclose, isfinite
from pathlib import Path
from struct import error as StructError
from xml.etree.ElementTree import ParseError
from zlib import error as ZlibError


# Keep the keys used by documents opened before 2022 continuation was added.
MARKER = "FreeWorksNativeThroughCut2023"
SOURCE_PIN = "FreeWorksNativeThroughCut2023Source"
LABELS = ("Sketch1", "Boss-Extrude1", "Sketch2", "Cut-Extrude1")
UNSUPPORTED = ("Keep source version supports editing the hole radius of the measured SOLIDWORKS "
               "through-cut part. Save other edits as FCStd.")


def _near(first, second):
    return isclose(first, second, abs_tol=1e-7, rel_tol=0)


def _require(condition, message=UNSUPPORTED):
    if not condition:
        raise ValueError(message)


def _read(path):
    from .sldtree.reader import MAX_FILE_SIZE

    with Path(path).open("rb") as stream:
        data = stream.read(MAX_FILE_SIZE + 1)
    _require(0 < len(data) <= MAX_FILE_SIZE, "The original SOLIDWORKS part exceeds the supported archive size.")
    return data


def _circle(feature, center, radius):
    profile = feature.get("sketch", {})
    curves = profile.get("segments", [])
    if len(curves) != 1 or profile.get("dimensions"):
        return False
    curve = curves[0]
    return (curve.get("kind") == "arc" and curve.get("full_circle") and not curve.get("construction")
            and curve.get("center") == [*center, 0.]
            and _near(curve.get("radius", -1.), radius))


def annotate(tree, path):
    """Return a source pin when the decoded tree and native records agree."""
    features = [row for row in tree["features"] if row.get("kind") != "plane"]
    if tuple((row.get("name"), row.get("type")) for row in features) != tuple(zip(
            LABELS, ("ProfileFeature", "Extrusion", "ProfileFeature", "Cut"), strict=True)):
        return None
    base, pad, sketch, cut = features
    if (any(row.get("suppressed") for row in features)
            or base.get("parents") != ["Front Plane"] or sketch.get("parents") != ["Front Plane"]
            or pad.get("parents") != [LABELS[0]] or cut.get("parents") != [LABELS[2]]
            or pad.get("end") != "blind" or pad.get("operation") != "join"
            or cut.get("end") != "through_all" or cut.get("operation") != "cut" or cut.get("reverse") is not True
            or pad.get("reverse") or any(row.get(field) for row in (pad, cut) for field in ("both_directions", "draft"))):
        return None
    try:
        from .native_through_cut_return_records import source_parameters

        payload = _read(path)
        outer, depth, x, y, radius = source_parameters(payload)
        if (not _near(pad.get("depth", -1), depth) or not _circle(base, (0., 0.), outer)
                or not _circle(sketch, (x, y), radius)):
            return None
    except (OSError, KeyError, ValueError, ParseError, StructError, ZlibError):
        return None
    return sha256(payload).hexdigest()


def _live_inputs(body):
    import FreeCAD as App
    import Part
    from .native_export import _cut_inputs, _model_operations
    from .native_through_cut_return_records import SUPPORTED_LAYOUTS

    features = _model_operations(body)
    _require(tuple(feature.Label for feature in features) == LABELS and body.Tip == features[-1]
             and all(obj.Placement.isIdentity() and not obj.ExpressionEngine and not getattr(obj, "Suppressed", False)
                     for obj in (body, *features)))
    values = _cut_inputs(features)
    outer, depth, x, y, radius = values
    _require(any(all(_near(actual, expected) for actual, expected in zip(values[:4], layout.basis_mm, strict=True))
                 for layout in SUPPORTED_LAYOUTS))
    for feature in (features[1], features[3]):
        _require(not feature.Profile[1] and feature.SideType == "One side" and feature.AlongSketchNormal
                 and not feature.UseCustomVector and _near(feature.TaperAngle.Value, 0.)
                 and _near(feature.Offset.Value, 0.))
    _require(isfinite(radius) and 3 < radius < 8, "The qualified through-hole radius is strictly between 3 and 8 mm.")
    shape = body.Shape
    _require(len(shape.Solids) == 1 and len(shape.Faces) == 4 and shape.isClosed() and shape.isValid())
    reference = Part.makeCylinder(outer, depth).cut(Part.makeCylinder(radius, depth + 2, App.Vector(x, y, -1)))
    _require(shape.cut(reference).Volume + reference.cut(shape).Volume < 1e-7, "The live part differs from the measured through-cut solid.")
    return values


def remember(doc, body, source_pin):
    """Enable the standalone writer only on the qualified rebuilt feature tree."""
    try:
        _live_inputs(body)
    except ValueError:
        return
    doc.Meta = {**doc.Meta, MARKER: "1", SOURCE_PIN: source_pin}


def write(doc, body, source, target, same_solid):
    from .native_through_cut_return_records import rewrite

    _require(doc.Meta.get(MARKER) == "1")
    try:
        payload = _read(source)
    except OSError as exc:
        raise ValueError("The original SOLIDWORKS source is unavailable.") from exc
    _require(sha256(payload).hexdigest() == doc.Meta.get(SOURCE_PIN),
             "The original SOLIDWORKS bytes changed after Open.")
    *basis, radius = _live_inputs(body)
    encoded = rewrite(payload, radius, basis_mm=basis)
    with Path(target).open("xb") as output:
        output.write(encoded)
    _require(same_solid(body, target), "The staged native part differs from the live through-cut solid.")
