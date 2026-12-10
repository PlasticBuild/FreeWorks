# SPDX-License-Identifier: LGPL-2.1-or-later
"""Keep an editable Loft and its through-all circular Cut in a native part."""

from hashlib import sha256
from struct import error as StructError
from zlib import error as CompressionError

import FreeCAD as App
import Part

from . import native_bored_loft_records as records, native_loft_save as common
from .native_loft_records import LoftSize, near, same_size
from .native_loft_save import require_new_destination
from .sldtree import read_tree


MARKER = "FreeWorksNativeBoredLoftSourcePin"
TYPES = ("Sketcher::SketchObject", "PartDesign::Plane", "Sketcher::SketchObject", "PartDesign::AdditiveLoft",
         "Sketcher::SketchObject", "PartDesign::Pocket")
ORIGIN_PLANES = ("Front Plane", "Top Plane", "Right Plane")


def is_candidate(tree):
    return [item["name"] for item in tree["features"] if item["name"] not in ORIGIN_PLANES] == list(records.LABELS)


def _values(tree):
    if tree is None or not is_candidate(tree):
        raise ValueError("Expected a Loft followed by one through-all Cut")
    first, datum, second, loft, sketch, cut = [item for item in tree["features"] if item["name"] in records.LABELS]
    common._require(loft.get("native_loft_profiles") and loft.get("parents") == ["Sketch1", "Sketch2"]
                    and first.get("parents") == sketch.get("parents") == ["Front Plane"]
                    and second.get("parents") == ["Plane1"] and cut.get("parents") == ["Sketch3"]
                    and cut.get("end") == "through_all" and cut.get("operation") == "cut" and cut.get("reverse")
                    and not (cut.get("both_directions") or cut.get("draft"))
                    and not any(item.get("suppressed") for item in (first, datum, second, loft, sketch, cut)))
    profiles = []
    for feature in (first, second, sketch):
        segment, = feature["sketch"]["segments"]
        common._require(segment.get("full_circle") and not segment.get("construction"))
        x, y, z = segment["center"]
        common._require(near(z, 0.))
        profiles.append(tuple(value / 1000 for value in (x, y, segment["radius"])))
    lower, upper, bore = profiles
    common._require(all(near(value, 0.) for value in (*lower[:2], *upper[:2])))
    return LoftSize(lower[2], upper[2], datum["native_z_offset"] / 1000), bore


def _signatures(tree):
    keys = common._tree_constraints(tree)
    sketch, = [row["sketch"] for row in tree["features"] if row["name"] == "Sketch3"]
    dims = sketch["dimensions"]
    common._require(len(dims) <= 1 and all(row.get("driving") and row.get("text", "").startswith("R") for row in dims)
                    and not sketch.get("relations"), "The bore uses an unsupported sketch constraint")
    return {**keys, "Sketch3": (False, bool(dims))}


def _measure(doc, body, expected):
    features = operations(body)
    common._require(tuple((obj.Label, obj.TypeId) for obj in features) == tuple(zip(records.LABELS, TYPES, strict=True)))
    common._check_restored_constraints(body, expected)
    return measure_stack(doc, body, features, features[1].D1.Value)


def operations(body):
    return tuple(item for item in body.Group if item.Label not in ORIGIN_PLANES or item.TypeId != "PartDesign::Plane")


def measure_stack(doc, body, features, height, *, tip=None):
    common.check_document(doc, body)
    a, datum, b, loft, sketch, cut = features
    common._require(cut.BaseFeature == loft and cut.Profile[0] == sketch and not cut.Profile[1]
                    and cut.Type == "ThroughAll" and cut.Reversed and cut.SideType == "One side"
                    and cut.AlongSketchNormal and not cut.UseCustomVector and not cut.Suppressed
                    and near(cut.TaperAngle.Value, 0.) and near(cut.Offset.Value, 0.) and cut.Refine
                    and not cut.ExpressionEngine and cut.Placement.isIdentity() and sketch.Placement.isIdentity()
                    and not sketch.ExpressionEngine and not sketch.ExternalGeometry,
                    "Preserve the original reversed through-all Pocket and its sketch support")
    low, high = common.measure_profiles(body, a, datum, b, loft, height, tip=cut if tip is None else tip)
    size = common.measure_centered(loft.Shape, (low, high))
    circle, = sketch.Geometry
    common._require(isinstance(circle, Part.Circle) and not sketch.getConstruction(0)
                    and near(circle.Axis.z, 1.) and near(circle.Center.z, 0.))
    bore = tuple(value / 1000 for value in (circle.Center.x, circle.Center.y, circle.Radius))
    records.check_fit(size, bore)
    shape = body.Shape if tip is None else cut.Shape
    common._require(shape.isValid() and shape.isClosed() and len(shape.Solids) == 1 and len(shape.Faces) == 4)
    tool = Part.makeCylinder(circle.Radius, height + 2., App.Vector(circle.Center.x, circle.Center.y, -1.))
    reference = loft.Shape.cut(tool)
    common._require(shape.cut(reference).Volume + reference.cut(shape).Volume < 1e-5,
                    "The live part differs from its Loft and through-all Cut")
    return size, bore


def remember(doc, body, path, tree):
    try:
        original = _values(tree)
        live = _measure(doc, body, _signatures(tree))
        if not _same(original, live):
            return
        payload = common._source(path)
        records.rewrite(payload, original[0], original[0], original[1], original[1])
    except (ValueError, OSError, KeyError, AttributeError, StructError, CompressionError, Part.OCCError):
        return
    doc.Meta = {**doc.Meta, MARKER: sha256(payload).hexdigest()}


def _same(left, right):
    return same_size(left[0], right[0]) and all(near(a, b) for a, b in zip(left[1], right[1], strict=True))


def write(doc, body, source, staged):
    payload = common._source(source)
    common._require(sha256(payload).hexdigest() == doc.Meta.get(MARKER), "The Loft and Cut source changed after Open")
    tree = read_tree(str(source))
    size, bore = _values(tree)
    expected = _signatures(tree)
    live, target = _measure(doc, body, expected)
    staged.write_bytes(records.rewrite(payload, size, live, bore, target))
    verify_staged(body, staged, (live, target), expected)
    common._require(common._source(source) == payload, "The Loft and Cut source changed during Save As")


def verify_staged(body, staged, proposed, expected):
    from .part import exact_bodies, reference_shape

    reopened = read_tree(str(staged))
    common._require(_same(proposed, _values(reopened)) and expected == _signatures(reopened),
                    "The saved Loft and Cut differ from their editable sketch values")
    shape = reference_shape(exact_bodies(str(staged), use_bridge=False))
    common._require(shape and shape.isClosed() and len(shape.Solids) == 1
                    and shape.cut(body.Shape).Volume + body.Shape.cut(shape).Volume < 1e-5,
                    "The saved native solid differs from the FreeCAD body")
