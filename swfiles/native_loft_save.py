# SPDX-License-Identifier: LGPL-2.1-or-later
"""Qualify and stage native Loft saves from an editable FreeCAD document."""

from hashlib import sha256
from math import hypot
from pathlib import Path
from struct import error as StructError

import FreeCAD as App
import Part

from . import native_loft_records as records
from .sldtree import read_tree
from .sldtree.reader import MAX_FILE_SIZE


MARKER = "FreeWorksNativeCircularLoftSourcePin"
UNSUPPORTED = "Native Loft Save As requires the measured two-circle Loft and its original sketch and datum links."


def _require(value, detail=UNSUPPORTED):
    records.require(value, detail)


def _source(path):
    with Path(path).open("rb") as stream:
        data = stream.read(MAX_FILE_SIZE + 1)
    _require(0 < len(data) <= MAX_FILE_SIZE, "Unsupported native Loft source size")
    return data


def require_new_destination(source, target):
    _require(target.resolve() != source.resolve() and (not target.exists() or not target.samefile(source)),
             "Choose a new destination to preserve the original Loft source")


def _match(left, right):
    return all(not shape.isNull() and shape.isValid() and shape.isClosed()
               and len(shape.Solids) == 1 and len(shape.Faces) == 3 for shape in (left, right)) and (
        left.cut(right).Volume + right.cut(left).Volume < 1e-5)


def _measure(body):
    types = {"Sketch1": "Sketcher::SketchObject", "Plane1": "PartDesign::Plane",
             "Sketch2": "Sketcher::SketchObject", "Loft1": "PartDesign::AdditiveLoft"}
    relevant = [item for item in body.Group if item.Label not in {"Front Plane", "Top Plane", "Right Plane"}
                or item.TypeId != "PartDesign::Plane"]
    _require([(item.Label, item.TypeId) for item in relevant] == list(types.items()))
    first, datum, second, loft = relevant
    _require(second.MapMode == "ObjectXY")
    return measure(body, first, datum, second, loft, datum.D1.Value)


def measure(body, first, datum, second, loft, height):
    profiles = measure_profiles(body, first, datum, second, loft, height)
    return measure_centered(body.Shape, profiles)


def measure_centered(shape, profiles):
    _require(all(hypot(x, y) < 1e-10 for x, y, _, _ in profiles))
    low, high = profiles
    size = records.LoftSize(low[3], high[3], high[2])
    records.check_size(size)
    _require(_match(shape, Part.makeCone(size.lower * 1000, size.upper * 1000, size.height * 1000)),
             "The live Loft differs from its two source circles")
    return size


def measure_profiles(body, first, datum, second, loft, height, *, tip=None):
    _require(body.Tip == (loft if tip is None else tip) and loft.Profile[0] == first and not loft.Profile[1]
             and len(loft.Sections) == 1 and loft.Sections[0][0] == second
             and len(second.AttachmentSupport) == 1 and second.AttachmentSupport[0][0] == datum
             and second.MapMode in ("ObjectXY", "FlatFace") and loft.Refine and not loft.Closed
             and not loft.Suppressed and not any(obj.ExpressionEngine for obj in (first, second, loft, body)))
    for obj, z in ((body, 0.), (first, 0.), (datum, height), (second, height), (loft, 0.)):
        placement = obj.Placement
        _require(abs(placement.Base.x) < 1e-7 and abs(placement.Base.y) < 1e-7
                 and abs(placement.Base.z - z) < 1e-7 and placement.Rotation.isSame(App.Rotation(), 1e-7))
    profiles = []
    for sketch, z in ((first, 0.), (second, height)):
        _require(sketch.GeometryCount == 1 and not sketch.getConstruction(0))
        circle = sketch.Geometry[0]
        _require(isinstance(circle, Part.Circle) and abs(circle.Center.z) < 1e-7 and abs(circle.Axis.z - 1.) < 1e-7)
        profiles.append(tuple(value / 1000 for value in (circle.Center.x, circle.Center.y, z, circle.Radius)))
    return tuple(profiles)


def _values(tree):
    _require(tree is not None and tree["features"][-1].get("native_loft_profiles"))
    features = {item["name"]: item for item in tree["features"]}
    lower, upper = (features[name]["sketch"]["segments"][0]["radius"] / 1000 for name in ("Sketch1", "Sketch2"))
    return records.LoftSize(lower, upper, features["Plane1"]["native_z_offset"] / 1000)


def profile_constraints(sketch):
    """Check the sketch contract and return its supported relation and drive."""
    center = radial = False
    for index, constraint in enumerate(sketch.Constraints):
        if (constraint.Type == "Coincident" and not center
                and {(constraint.First, constraint.FirstPos), (constraint.Second, constraint.SecondPos)}
                == {(0, 3), (-1, 1)} and not constraint.Name):
            center = True
        elif (constraint.Type == "Radius" and not radial and constraint.First == 0
              and sketch.getDriving(index) and constraint.Name in ("", "D1")):
            radial = True
        else:
            raise ValueError(UNSUPPORTED)
    return center, radial


def _tree_constraints(tree, *, names=("Sketch1", "Sketch2")):
    signatures = {}
    for feature in tree["features"]:
        if feature["name"] in names:
            sketch = feature["sketch"]
            dimensions = sketch["dimensions"]
            radial = any(dim.get("driving") is True and dim.get("text", "").startswith("R") for dim in dimensions)
            _require(len(dimensions) == int(radial))
            signatures[feature["name"]] = (bool(sketch.get("native_circle_center_on_origin")), radial)
    _require(set(signatures) == set(names))
    return signatures


def _check_restored_constraints(body, expected, *, allow_sizing_constraint=False):
    for obj in body.Group:
        if obj.TypeId != "Sketcher::SketchObject" or obj.Label not in expected:
            continue
        center, radial = profile_constraints(obj)
        old_center, old_radial = expected[obj.Label]
        _require(center == old_center and (radial == old_radial or allow_sizing_constraint and radial))


def remember(doc, body, path, tree):
    if not tree["features"] or not tree["features"][-1].get("native_loft_profiles"):
        return
    try:
        dims = _values(tree)
        _require(records.same_size(_measure(body), dims))
        _check_restored_constraints(body, _tree_constraints(tree))
        payload = _source(path)
        records.qualify(payload, dims)
    except (OSError, AttributeError, KeyError, ValueError, StructError):
        return
    doc.Meta = {**doc.Meta, MARKER: sha256(payload).hexdigest()}


def write(doc, body, source, staged):
    _require(doc.Meta.get("FreeWorksSourceKind") == "sldprt" and doc.Meta.get("FreeWorksTree") == "tree")
    check_document(doc, body)
    data = _source(source)
    _require(sha256(data).hexdigest() == doc.Meta.get(MARKER), "The original native Loft source changed after Open")
    tree = read_tree(str(source))
    source_size = _values(tree)
    live = _measure(body)
    expected = _tree_constraints(tree)
    _check_restored_constraints(body, expected, allow_sizing_constraint=True)
    edited = records.rewrite(data, source_size, live)
    staged.write_bytes(edited)
    verify_staged(body, staged, live, expected)
    _require(_source(source) == data, "The original native Loft source changed while saving")


def check_document(doc, body):
    contained = {body, *body.Group, body.Origin, *body.Origin.OriginFeatures}
    _require(not any(obj not in contained and (obj.TypeId in {"App::Part", "App::Link"}
                 or hasattr(obj, "Shape") and not obj.Shape.isNull()) for obj in doc.Objects),
             "Remove other geometry before saving this native Loft")


def verify_staged(body, staged, live, expected):
    from .sw2fc.convert import convert

    solids = convert(str(staged), verbose=False)[0]
    _require(len(solids) == 1 and _match(body.Shape, solids[0][1]), "The staged native Loft differs from the live solid")
    tree = read_tree(str(staged))
    reread = _values(tree)
    _require(records.same_size(reread, live),
             "The staged native Loft profile values differ from the live tree")
    _require(_tree_constraints(tree) == expected, "The staged Loft did not preserve the original sketch constraints")

