# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save the validated native layouts from the active FreeWorks document."""

from collections import Counter
from hashlib import sha256
import math
import os
from pathlib import Path
from runpy import run_path
import shutil
from tempfile import TemporaryDirectory, mkdtemp

import FreeCAD as App

from . import swapp


PROTOTYPE = Path(__file__).with_name("native_trial")
STRUCTURED = Path("cylinder_core/history-structure-expansion")
CORE_WRITER = STRUCTURED / "write-structured-cylinder.py"
CORE_CONFIG = STRUCTURED / "config/default-drafting-records.json"
RECTANGLE_WRITER = STRUCTURED / "rectangle/write-modern-rectangle.py"
EXPERIMENTAL_SLOT_WRITER = Path("cylinder_core/tutorial-slot/native-slot-qualification/write-mature-slot-control.py")
SLOT_BORE_WRITER = Path("cylinder_core/tutorial-slot/video-first-native/four-loop-analysis/compose-geometry-first-boss.py")
STEPPED_DEPTH_WRITER = Path("cylinder_core/tutorial-slot/video-first-native/selected-contour-trial/write-stepped-depth.py")
CENTER_DEPTH_WRITER = STEPPED_DEPTH_WRITER.parent / "center-boss-depth-analysis/write_center_depth.py"
LATERAL_DEPTH_WRITER = STEPPED_DEPTH_WRITER.parent / "lateral-boss-depth-analysis/write_lateral_depth.py"
TAB_DEPTH_WRITER = STEPPED_DEPTH_WRITER.parent / "tab-boss-depth-analysis/write_tab_depth.py"
CENTER_CUT_WRITER = STEPPED_DEPTH_WRITER.parent / "center-cut-diameter-analysis/write_center_cut_diameter.py"
DRILLED_HOLE_WRITER = STEPPED_DEPTH_WRITER.parent / "drilled-hole-depth-analysis/write_drill_depth.py"
CUT_WRITER = STRUCTURED / "cut-core/write-cut.py"
SERIES_WRITER = STRUCTURED / "cut-core/write-series.py"
FILLET_WRITER = STRUCTURED / "outer-fillet/write-fillet.py"
COMBINED_FILLET_WRITER = STRUCTURED / "series-fillet/patterned-reference/write-witnessed-combination.py"
LINKED_ASSEMBLY_WRITER = Path("cylinder_core/assembly-native-core/linked-writer/write-linked-assembly.py")
LINKED_ASSEMBLY_COMPONENTS = (
    ("FreeWorks-Mate-Fixed-R10", 10, "e56547e6571f485b9170d2cd1312cb783f95f19c37f98748881d1580645e2e02"),
    ("FreeWorks-Mate-Moving-R12", 12, "1034cd46ffd976c810c437104ca6f9bbea62145510b4aec554be742af618c4ad"),
)
PART_WRITERS = ("write-constrained-cylinder-typed-from-fcstd.py",
                "write-patterned-mirror-from-fcstd.py")
PART_MIRROR_REPLAY = (PART_WRITERS[1], "04-pattern.SLDPRT", "mirror-recipe.json")
ASSETS = {
    "sldprt": ("generate-parasolid-13006-cylinder.py",
               "generate-parasolid-13006-drilled-cylinder.py", CORE_WRITER, CORE_CONFIG),
    "prtdot": (CORE_WRITER, CORE_CONFIG),
    "sldasm": ("assembly/standalone-plane-mate-writer.py", "assembly/standalone-angle-mate-writer.py", PART_WRITERS[0],
               "constrained-cylinder-scaffold.SLDPRT"),
    "slddrw": ("drawing/standalone-note.py", "drawing/standalone-layout.py",
               "drawing/standalone-note-length.py", "drawing/standalone-projected-layout.py",
               "drawing/encode-right-view.py", "drawing/right-view-fields.py",
               "drawing/drawing-binding-fields.py", "drawing/write-typed-projection.py"),
}


def available(extension):
    extension = extension.lstrip(".").lower()
    if extension == "asmdot":
        from . import native_datum_assembly
        return native_datum_assembly.writer_path().is_file()
    if extension == "drwdot":
        from . import native_empty_drawing
        return native_empty_drawing.writer_path().is_file()
    if extension == "sldasm" and all((PROTOTYPE / name).is_file() for name in
                                      (LINKED_ASSEMBLY_WRITER, CORE_WRITER, CORE_CONFIG)):
        return True
    files = ASSETS.get(extension, ())
    return bool(files) and all((PROTOTYPE / name).is_file() for name in files)


def use_trial(extension):
    return available(extension) and (extension == "slddrw" or not swapp.use_solidworks())


def _require(condition, detail):
    if not condition:
        raise ValueError(detail)


def _near(actual, expected):
    return math.isclose(actual, expected, rel_tol=0, abs_tol=1e-7)


def _source(doc, kind):
    _require(doc.Meta.get("FreeWorksSourceKind") == kind, "A matching native source document is required")
    source = Path(doc.Meta.get("FreeWorksSource", ""))
    _require(source.is_file(), "The original native source document must still be accessible")
    return source


def _one_body(doc):
    return _unique(obj for obj in doc.Objects if obj.TypeId == "PartDesign::Body")


def _unique(values):
    value, = values
    return value


def _blind_pad(body):
    pad = body.Tip
    _require(pad is not None and pad.TypeId == "PartDesign::Pad", "Expected one blind Pad")
    sketch = pad.Profile[0]
    _require(sketch is not None and sketch.TypeId == "Sketcher::SketchObject",
             "Expected a Sketcher profile for the Pad")
    ignored = {"PartDesign::Plane", "PartDesign::Line"}
    _require([obj for obj in body.Group if obj.TypeId not in ignored] == [sketch, pad],
             "Expected exactly one Sketch and Pad")
    _require(pad.Type == "Length" and not pad.Reversed and not pad.Midplane,
             "Expected a one-direction blind Pad")
    return sketch, pad.Length.Value


def _cylinder_dimensions(body):
    sketch, depth = _blind_pad(body)
    _require(sketch.GeometryCount == 1,
             "Native cylinder authoring requires a sketch with one circular edge and a driving radius")
    circle = sketch.Geometry[0]
    _require(circle.TypeId == "Part::GeomCircle"
             and not sketch.getConstruction(0) and sketch.ConstraintCount == 1
             and sketch.Constraints[0].Type == "Radius" and sketch.Constraints[0].First == 0
             and sketch.getDriving(0), "Expected one circle with a driving radius")
    return circle.Radius, depth


def _cylinder(body, target):
    import swfiles

    _cylinder_dimensions(body)
    # The sw2fc schema comes from the exact base module used to open the model.
    module_directory = Path(swfiles.__file__).resolve().parent.parent
    # Release builds leave every .SLDPRT out; refuse cleanly instead of failing inside the writer.
    _require((PROTOTYPE / "constrained-cylinder-scaffold.SLDPRT").is_file(),
             "The cylinder scaffold resource is not in this build, so this assembly cannot be saved natively")
    writer = run_path(str(PROTOTYPE / PART_WRITERS[0]))
    writer["write_body"](body, module_directory, PROTOTYPE / "constrained-cylinder-scaffold.SLDPRT", target)


def _author_cylinder(body, target, *, partition=None):
    from .sw2fc import xt

    radius, depth = _cylinder_dimensions(body)
    if target.suffix.casefold() == ".prtdot":
        radius = body.Tip.Profile[0].getDatum(0).Value
    writer = run_path(str(PROTOTYPE / CORE_WRITER))
    writer["write"](target, radius, depth, Path(xt.__file__), partition=partition)
    _require(_same_solid(body, target), "The generated native cylinder differs from the FreeCAD model")


def _author_center_mark_cylinder(body, target):
    from .native_front_top_drawing import center_mark_partition

    radius, depth = _cylinder_dimensions(body)
    _author_cylinder(body, target, partition=center_mark_partition(radius, depth))


def _author_rectangle(body, target):
    from .sw2fc import xt

    sketch, depth = _blind_pad(body)
    lines = [line for index, line in enumerate(sketch.Geometry) if not sketch.getConstruction(index)]
    _require(len(lines) == sketch.GeometryCount == 4 and all(line.TypeId == "Part::GeomLineSegment" for line in lines),
             "Expected a four-line rectangle")
    size = {}
    for index, constraint in enumerate(sketch.Constraints):
        if constraint.Type in ("DistanceX", "DistanceY") and sketch.getDriving(index):
            size.setdefault(constraint.Type, []).append(abs(sketch.getDatum(index).Value))
    _require(set(size) == {"DistanceX", "DistanceY"} and all(len(values) == 1 for values in size.values()),
             "The rectangle writer requires one driving dimension on each axis")
    width, = size["DistanceX"]
    height, = size["DistanceY"]
    box = body.Shape.BoundBox
    actual = (box.XMin, box.YMin, box.ZMin, box.XMax, box.YMax, box.ZMax)
    _require(sketch.FullyConstrained and all(_near(a, b) for a, b in zip(actual, (0, 0, 0, width, height, depth))),
             "Expected a fully constrained corner rectangle at the Front Plane origin")
    _require((PROTOTYPE / RECTANGLE_WRITER).is_file(), "The standalone rectangle writer is unavailable")
    writer = run_path(str(PROTOTYPE / RECTANGLE_WRITER))
    writer["write"](width, height, depth, Path(xt.__file__), target)
    _require(_same_solid(body, target), "The generated native rectangle differs from the FreeCAD model")


def _slot_dimensions(body):
    sketch, depth = _blind_pad(body)
    profile = [(index, curve) for index, curve in enumerate(sketch.Geometry) if not sketch.getConstruction(index)]
    centers = [(index, curve) for index, curve in enumerate(sketch.Geometry) if sketch.getConstruction(index)]
    arcs = [(index, curve) for index, curve in profile if curve.TypeId == "Part::GeomArcOfCircle"]
    rails = [(index, curve) for index, curve in profile if curve.TypeId == "Part::GeomLineSegment"]
    _require(len(profile) == 4 and len(arcs) == len(rails) == 2 and len(centers) <= 1,
             "The experimental slot writer requires two rails, two semicircles, and at most one centerline")
    _require(sketch.FullyConstrained and sketch.Placement.isIdentity() and body.Placement.isIdentity()
             and not sketch.ExternalGeometry and not any(obj.ExpressionEngine for obj in (body, sketch, body.Tip)),
             "The experimental slot must be fully constrained on Front Plane with local driving dimensions")

    (li, left), (ri, right) = sorted(arcs, key=lambda entry: entry[1].Center.x)
    radius, half = left.Radius, right.Center.x
    span = 2 * half
    _require(half > 0 and radius > 0 and _near(right.Radius, radius)
             and (left.Center - App.Vector(-half, 0, 0)).Length < 1e-7
             and (right.Center - App.Vector(half, 0, 0)).Length < 1e-7,
             "Expected equal-radius caps centered symmetrically about the origin")

    def joins(line, x, y):
        ends = sorted((line.StartPoint, line.EndPoint), key=lambda point: point.x)
        return all((point - App.Vector(px, y, 0)).Length < 1e-7 for point, px in zip(ends, (-x, x)))

    ordered = sorted(rails, key=lambda entry: entry[1].StartPoint.y)
    _require(all(joins(line, half, y) for (_, line), y in zip(ordered, (-radius, radius))),
             "Expected upper and lower rails tangent to both caps")
    if centers:
        (_axis_id, axis), = centers
        _require(axis.TypeId == "Part::GeomLineSegment" and joins(axis, half, 0),
                 "The optional construction line must connect the two cap centers")
    for arc, side in ((left, -1), (right, 1)):
        wire = arc.toShape()
        x = side * (half + radius)
        mid = wire.valueAt((wire.FirstParameter + wire.LastParameter) / 2)
        _require(_near(wire.Length, math.pi * radius) and (mid - App.Vector(x, 0, 0)).Length < 1e-7,
                 "The cap arcs must be outward-facing semicircles")

    span_ids = {index for index, _ in (*rails, *centers)}
    driven = [(c.Type, c.First, sketch.getDatum(index).Value) for index, c in enumerate(sketch.Constraints)
              if c.Type in ("Distance", "Radius", "Diameter") and sketch.getDriving(index)]
    spans = [length for kind, operand, length in driven if kind == "Distance" and operand in span_ids]
    radii = [length if kind == "Radius" else length / 2
             for kind, operand, length in driven if kind in ("Radius", "Diameter") and operand in (li, ri)]
    _require(len(spans) == len(radii) == 1 and _near(spans[0], span) and _near(radii[0], radius),
             "The experimental slot needs a driving center span and one driving cap radius")
    return span, radius, depth


def _author_slot(body, target):
    from .sw2fc import xt

    measurements = _slot_dimensions(body)
    writer_path = PROTOTYPE / EXPERIMENTAL_SLOT_WRITER
    _require(writer_path.is_file(), "The experimental slotted boss writer is unavailable")
    writer = run_path(str(writer_path))
    writer["write"](target, Path(xt.__file__), *measurements)
    _require(_same_solid(body, target), "The generated native slot differs from the FreeCAD model")


def _author_slot_bores(body, target):
    from .sw2fc import xt

    sketch, depth = _blind_pad(body)
    pad = body.Tip
    _require([obj.Label for obj in body.Group] == ["Front Plane", "Top Plane", "Right Plane", "Sketch1", "Boss-Extrude1"]
             and pad.Profile[1] == [] and sketch.MapMode == "Deactivated"
             and sketch.FullyConstrained and not sketch.ExternalGeometry
             and all(obj.Placement.isIdentity() and not obj.ExpressionEngine for obj in (body, sketch, pad)),
             "The four-bore slot requires its original fully constrained Front Plane sketch and blind pad")
    kinds = [curve.TypeId.removeprefix("Part::Geom") for curve in sketch.Geometry]
    _require(kinds == ["LineSegment", "ArcOfCircle", "LineSegment", "ArcOfCircle", "LineSegment", *(["Circle"] * 4)]
             and [index for index in range(sketch.GeometryCount) if sketch.getConstruction(index)] == [4],
             "The four-bore slot requires two rails, two semicircular caps, four bores and its construction arm")

    def signature(constraint):
        # FreeCAD uses -2000 as the empty geometry index.
        refs = tuple((edge, point) for edge, point in ((constraint.First, constraint.FirstPos),
                     (constraint.Second, constraint.SecondPos), (constraint.Third, constraint.ThirdPos)) if edge != -2000)
        return constraint.Type, refs

    dimensions = {"D1": ("Diameter", 1), "D2": ("Distance", 0),
                  "BoreRadius": ("Radius", 5), "BoreCenterOffset": ("Distance", 4),
                  "BoreCenterAngle": ("Angle", 4)}
    named = {constraint.Name: (index, constraint) for index, constraint in enumerate(sketch.Constraints) if constraint.Name}
    _require(named.keys() == dimensions.keys() and sketch.ConstraintCount == 20,
             "The four-bore writer requires all five named driving sketch dimensions")
    values = {}
    for label, (kind, operand) in dimensions.items():
        index, constraint = named[label]
        _require(signature(constraint) == (kind, ((operand, 0),)) and sketch.getDriving(index),
                 f"The four-bore writer requires the measured driving operand for {label}")
        values[label] = constraint.Value
    relations = [
        *(("Tangent", ((index, 2), ((index + 1) % 4, 1))) for index in range(4)),
        ("Horizontal", ((0, 0),)), ("Horizontal", ((2, 0),)),
        ("Symmetric", ((1, 3), (3, 3), (-1, 1))),
        ("Coincident", ((4, 1), (1, 3))), ("Coincident", ((4, 2), (5, 3))),
        ("Symmetric", ((5, 3), (6, 3), (-1, 0))),
        ("Symmetric", ((5, 3), (7, 3), (-2, 0))),
        ("Symmetric", ((7, 3), (8, 3), (-1, 0))),
        *(("Equal", ((5, 0), (index, 0))) for index in range(6, 9)),
    ]
    _require(Counter(signature(item) for item in sketch.Constraints if not item.Name) == Counter(relations),
             "The four-bore slot's original driving relations have changed")
    writer_path = PROTOTYPE / SLOT_BORE_WRITER
    _require(writer_path.is_file(), "The standalone four-bore slot writer is unavailable")
    writer = run_path(str(writer_path))
    data = (values["D2"], values["D1"] / 2, values["BoreCenterOffset"], math.degrees(values["BoreCenterAngle"]), depth)
    canonical = (100, 38, 25, 55, 15)
    reduced = tuple(base if _near(value, base) else value for value, base in zip(data, canonical, strict=True))
    span, cap, offset, angle, depth = reduced
    writer["write_drives"](target, Path(xt.__file__), span, cap, values["BoreRadius"], offset, angle, depth)
    _require(_same_solid(body, target), "The generated native four-bore slot differs from the FreeCAD model")


def _circle_profile(feature, *, driving_radius=False):
    sketch = feature.Profile[0]
    _require(sketch is not None and sketch.TypeId == "Sketcher::SketchObject",
             "Expected an editable Sketcher profile")
    expected_constraints = int(driving_radius)
    _require(sketch.GeometryCount == 1 and sketch.ConstraintCount == expected_constraints and not sketch.getConstruction(0)
             and sketch.Placement.isIdentity(), "Expected one editable circle on the Front Plane")
    circle = sketch.Geometry[0]
    _require(circle.TypeId == "Part::GeomCircle" and (circle.Axis - App.Vector(0, 0, 1)).Length < 1e-7,
             "Expected a planar circle")
    if driving_radius:
        constraint = sketch.Constraints[0]
        _require(constraint.Type == "Radius" and constraint.Name == "D1" and constraint.First == 0 and sketch.getDriving(0) and
                 _near(sketch.getDatum(0).Value, circle.Radius),
                 "Expected the original Sketch2 driving radius on its cut circle")
    return sketch, circle


def _cut_inputs(features, *, driving_cut=False):
    _require([obj.TypeId for obj in features] == [
        "Sketcher::SketchObject", "PartDesign::Pad", "Sketcher::SketchObject", "PartDesign::Pocket"],
        "Expected a Pad and a through-all Pocket, each with one editable sketch")
    base_sketch, pad, cut_sketch, pocket = features
    base_profile, outside = _circle_profile(pad)
    cut_profile, hole = _circle_profile(pocket, driving_radius=driving_cut)
    _require(base_profile == base_sketch and cut_profile == cut_sketch,
             "The Pocket and Pad must reference their respective sketches")
    _require(pad.Type == "Length" and not pad.Reversed and not pad.Midplane and outside.Center.Length < 1e-7,
             "Expected a centered blind Pad")
    _require(pocket.Type == "ThroughAll" and pocket.Reversed and not pocket.Midplane,
             "Expected the through-all Pocket to cut from the Front Plane into the Pad")
    return outside.Radius, pad.Length.Value, hole.Center.x, hole.Center.y, hole.Radius


def _author_cut(body, target):
    from .sw2fc import xt

    features = _model_operations(body)
    measurements = _cut_inputs(features)
    _require((PROTOTYPE / CUT_WRITER).is_file(), "The standalone through-all cut writer is unavailable")
    writer = run_path(str(PROTOTYPE / CUT_WRITER))
    writer["write"](target, *measurements, Path(xt.__file__))
    _require(_same_solid(body, target), "The generated native cut differs from the FreeCAD model")


def _model_operations(body):
    return [obj for obj in body.Group if obj.TypeId not in {"PartDesign::Plane", "PartDesign::Line"}]


def _pattern_inputs(features, *, driving_cut=False, instances=2):
    from .fctree import _spacing

    _require(len(features) == 5 and features[-1].TypeId == "PartDesign::LinearPattern",
             "Expected one Linear Pattern after the through-all cut")
    pattern = features[-1]
    pocket = features[-2]
    direction = pattern.Direction[0]
    normal = App.Vector(0, 0, 1)
    positive_x = App.Vector(1, 0, 0)
    is_x = direction is not None and (
        direction.Name == "X_Axis" or (direction.TypeId == "PartDesign::Line" and
                                      (direction.Placement.Rotation.multVec(normal) - positive_x).Length < 1e-8))
    _require(is_x and not pattern.Reversed and pattern.Occurrences == instances and instances >= 2
             and getattr(pattern, "Occurrences2", 1) == 1 and str(pattern.Mode) in ("Extent", "Spacing")
             and pattern.BaseFeature == pocket and list(pattern.Originals) == [pocket],
             f"Expected {instances} instances of the through-all cut along positive X")
    return (*_cut_inputs(features[:-1], driving_cut=driving_cut), _spacing(pattern, ""))


def _mirror_inputs(features, *, driving_cut=False, instances=2):
    pattern, mirror = features[-2:]
    plane = mirror.MirrorPlane[0]
    x_axis = App.Vector(1, 0, 0)
    normal = App.Vector(0, 0, 1)
    is_yz = plane is not None and (
        plane.Name == "YZ_Plane" or (
            plane.TypeId == "PartDesign::Plane" and abs(plane.Placement.Base.x) < 1e-8
            and abs(plane.Placement.Rotation.multVec(normal).dot(x_axis)) > 1 - 1e-10))
    _require(is_yz and mirror.BaseFeature == pattern and list(mirror.Originals) == [features[-3]],
             "Expected the through-all cut as the seed of the origin Right Plane mirror")
    return _pattern_inputs(features[:-1], driving_cut=driving_cut, instances=instances)


def _author_series(body, target, *, mirror=False):
    from .sw2fc import xt

    features = _model_operations(body)
    dimensions = _mirror_inputs(features) if mirror else _pattern_inputs(features)
    _require((PROTOTYPE / SERIES_WRITER).is_file(), "The standalone linear pattern writer is unavailable")
    writer = run_path(str(PROTOTYPE / SERIES_WRITER))
    writer["write"](target, Path(xt.__file__), *dimensions, mirror=mirror)
    _require(_same_solid(body, target), "The generated native patterned solid differs from the FreeCAD model")


def _top_circular_edge(feature, outer_radius, depth):
    matches = []
    for index, edge in enumerate(feature.Shape.Edges, 1):
        curve = edge.Curve
        if (curve.TypeId == "Part::GeomCircle" and _near(curve.Radius, outer_radius)
                and _near(curve.Center.x, 0) and _near(curve.Center.y, 0) and _near(curve.Center.z, depth)
                and _near(abs(curve.Axis.z), 1) and _near(edge.Length, 2 * math.pi * outer_radius)):
            matches.append(f"Edge{index}")
    _require(len(matches) == 1, "Expected one complete outer circular edge on the source feature")
    return matches[0]


def _author_fillet(body, target):
    from .sw2fc import xt

    features = _model_operations(body)
    measurements = _cut_inputs(features[:-1])
    pocket, fillet = features[-2:]
    base, edges = fillet.Base
    expected = _top_circular_edge(pocket, *measurements[:2])
    _require(base == pocket and list(edges) == [expected] and not getattr(fillet, "UseAllEdges", False),
             "Expected the fillet on the single top outer edge of the Pocket")
    writer_path = PROTOTYPE / FILLET_WRITER
    _require(writer_path.is_file(), "The standalone rounded boss writer is unavailable")
    writer = run_path(str(writer_path))
    writer["write"](target, Path(xt.__file__), *measurements, fillet.Radius.Value)
    _require(_same_solid(body, target), "The generated native fillet differs from the FreeCAD model")


def _combined_fillet_dimensions(body, *, driving_cut=False, instances=2):
    features = _model_operations(body)
    _require(len(features) == 7 and features[-2].TypeId == "PartDesign::Mirrored"
             and features[-1] == body.Tip and body.Placement.isIdentity()
             and not any(obj.ExpressionEngine for obj in (body, *features)),
             "Expected the seven-feature body at the origin with local dimensions")
    measurements = _mirror_inputs(features[:-1], driving_cut=driving_cut, instances=instances)
    mirror, fillet = features[-2:]
    base, edges = fillet.Base
    expected = _top_circular_edge(mirror, *measurements[:2])
    _require(base == mirror and list(edges) == [expected] and not getattr(fillet, "UseAllEdges", False),
             "The combined fillet must select only the top outer circle of the actual Mirror feature")
    return (*measurements, fillet.Radius.Value)


def _author_combined_fillet(body, target, *, reference_ready=None):
    from .sw2fc import xt

    features = _model_operations(body)
    driving_cut = len(features) == 7 and features[2].TypeId == "Sketcher::SketchObject" and features[2].ConstraintCount > 0
    instances = int(getattr(features[4], "Occurrences", 2)) if len(features) == 7 else 2
    measurements = _combined_fillet_dimensions(body, driving_cut=driving_cut, instances=instances)
    writer_path = PROTOTYPE / COMBINED_FILLET_WRITER
    _require(writer_path.is_file(), "The standalone combined fillet writer is unavailable")
    writer = run_path(str(writer_path))
    if reference_ready is None:
        reference_ready = driving_cut
    _require(not reference_ready or driving_cut, "The linked part requires the editable Sketch2 radius")
    if driving_cut:
        from .native_patterned_cut_radius_author import write_new

        write_new(writer, target, Path(xt.__file__), measurements, instances=instances, reference_ready=reference_ready)
    else:
        writer["write"](target, Path(xt.__file__), *measurements, instances=instances)
    _require(_same_solid(body, target), "The generated combined fillet differs from the FreeCAD model")


def _selected_pad_features(doc, body, features, *, center_step=None, lateral_curves=None, tabs=False, cut_features=(), drill_features=()):
    from .slot_bores import selected_slot_profile

    center = center_step is not None
    lateral = lateral_curves is not None
    pads = features[1:4] if lateral else features[1:]
    sketch = features[0]
    first, second = pads[:2]
    labels = ["Front Plane", "Top Plane", "Right Plane", "Sketch1", "Boss-Extrude1", "Boss-Extrude2"]
    if center:
        labels.append("Boss-Extrude3")
    if lateral:
        labels.extend(("Six lateral selected regions", "Boss-Extrude4"))
    if tabs:
        labels.extend(("Eight upright tab regions", "Boss-Extrude5"))
    if cut_features:
        labels.extend(("Sketch2","Cut-Extrude1"))
    if drill_features:
        labels.extend(("Sketch3", "Drilled-Hole1"))
    tip = (drill_features or cut_features or features)[-1]
    _require(doc.Meta.get("FreeWorksTree") == "tree" and body.Tip == tip and
             [obj.Label for obj in body.Group] == labels,
             "Expected the original native shared-sketch stepped-bore feature tree")
    counts = (28,46) if lateral else (14,30) if center else (13,28)
    _require((lateral or sketch.FullyConstrained) and (sketch.GeometryCount, sketch.ConstraintCount) == counts and
             sketch.MapMode == "Deactivated" and not sketch.ExternalGeometry and
             all(obj.Placement.isIdentity() and not obj.ExpressionEngine for obj in (body, *features)),
             "The depth writer requires the measured original shared sketch")
    measures = {"D1": ("Diameter", 1, 76), "D2": ("Distance", 0, 100),
                "BoreRadius": ("Radius", 5, 10), "BoreCenterOffset": ("Distance", 4, 25),
                "BoreCenterAngle": ("Angle", 4, math.radians(55)), "TrialInnerRadius": ("Radius", 9, 5)}
    center_radius = 27.5 if center else None
    if center:
        measures["CenterBossRadius"] = ("Radius", 13, center_radius)
    if cut_features:
        depth_scope = ("The Hole Wizard writer supports editing only the drill depth" if drill_features else
                       "The center-cut writer supports editing only the cut sketch diameter")
        _require(all(_near(features[index].Length.Value,depth) for index,depth in ((3,65),(5,55),(7,25))),depth_scope)
    elif tabs:
        depth_scope = "The tab-depth writer supports editing only the fifth Pad depth"
        _require(_near(pads[2].Length.Value,65) and _near(features[5].Length.Value,55),depth_scope)
    elif lateral:
        depth_scope = "The lateral-depth writer supports editing only the fourth Pad depth"
        _require(_near(pads[2].Length.Value,65), depth_scope)
    else:
        depth_scope = ("The center-depth writer supports editing only the third Pad depth" if center else
                       "The stepped-depth writer supports editing only the second Pad depth")
    named = {constraint.Name: (index, constraint) for index, constraint in enumerate(sketch.Constraints)
             if constraint.Name}
    _require(named.keys() == measures.keys() and _near(first.Length.Value, 15) and
             (not center or _near(second.Length.Value, center_step)), depth_scope)
    for name, (kind, operand, value) in measures.items():
        index, constraint = named[name]
        _require((constraint.Type, constraint.First) == (kind, operand) and sketch.getDriving(index) and
                 _near(constraint.Value, value), depth_scope)

    def relation(constraint):
        return constraint.Type, tuple((edge, point) for edge, point in (
            (constraint.First, constraint.FirstPos), (constraint.Second, constraint.SecondPos),
            (constraint.Third, constraint.ThirdPos)) if edge != -2000)

    expected_relations = [
        *(("Tangent", ((index, 2), ((index + 1) % 4, 1))) for index in range(4)),
        ("Horizontal", ((0, 0),)), ("Horizontal", ((2, 0),)),
        ("Symmetric", ((1, 3), (3, 3), (-1, 1))),
        ("Coincident", ((4, 1), (1, 3))), ("Coincident", ((4, 2), (5, 3))),
        ("Symmetric", ((5, 3), (6, 3), (-1, 0))), ("Symmetric", ((5, 3), (7, 3), (-2, 0))),
        ("Symmetric", ((7, 3), (8, 3), (-1, 0))),
        *(("Equal", ((5, 0), (index, 0))) for index in range(6, 9)),
        *(("Coincident", ((index, 3), (index + 4, 3))) for index in range(5, 9)),
        *(("Equal", ((9, 0), (index, 0))) for index in range(10, 13)),
    ]
    if center:
        expected_relations.append(("Coincident", ((13, 3), (-1, 1))))
    if lateral:
        from .lateral_profile import FACE_NAMES, SixRegionProfile, lateral_relations, matches_native_geometry

        count = list(range(14,28))
        _require(matches_native_geometry(sketch,lateral_curves),depth_scope)
        profile, fourth = features[4:6]
        _require(selected_face_pad(fourth,pads[2],profile,sketch,SixRegionProfile,FACE_NAMES),
                 "Expected the original six-region sketch-backed lateral Pad profile")
        if tabs:
            from .tab_profile import FACE_NAMES as TAB_FACES, EightTabRegionProfile

            tab_profile, fifth = features[6:8]
            _require(selected_face_pad(fifth,fourth,tab_profile,sketch,EightTabRegionProfile,TAB_FACES),
                     "Expected the original eight-region sketch-backed tab Pad profile")
        expected_relations.extend(relation(item) for item in lateral_relations(sketch,count))
    _require(Counter(relation(item) for item in sketch.Constraints if not item.Name) == Counter(expected_relations),
             "The original shared sketch's driving relations have changed")

    for index, pad in enumerate(pads):
        profile, handles = pad.Profile
        _, expected = selected_slot_profile(sketch, 10, 5, index == 1, center_radius, index == 2)
        _require(profile == sketch and pad.Type == "Length" and not pad.Reversed and not pad.Midplane and
                 [handle.removeprefix("Wire") for handle in handles] == [handle.removeprefix("Wire") for handle in expected],
                 "The blind Pads must use the original contour selections from one sketch")


def selected_face_pad(pad, previous, profile, sketch, profile_class, faces):
    return (type(profile.Proxy) is profile_class and profile.MasterSketch == sketch and
            list(profile.ConstructionIndices) == list(range(14,28)) and pad.BaseFeature == previous and
            pad.Profile == (profile,faces) and pad.Type == "Length" and not pad.Reversed and not pad.Midplane)


def _author_stepped_depth(doc, body, features, target):
    from .sw2fc import xt

    _selected_pad_features(doc, body, features)
    source = _source(doc, "sldprt")
    writer_path = PROTOTYPE / STEPPED_DEPTH_WRITER
    _require(writer_path.is_file(), "The standalone selected-contour depth writer is unavailable")
    writer = run_path(str(writer_path))
    writer["write"](source, target, Path(xt.__file__), features[-1].Length.Value, compact=True)
    _require(_same_solid(body,target), "The emitted stepped native body differs from the active FreeCAD model")


def _author_center_depth(doc, body, features, target):
    from .sw2fc import xt

    source = _source(doc, "sldprt")
    writer_path = PROTOTYPE / CENTER_DEPTH_WRITER
    _require(writer_path.is_file(), "The standalone center-boss depth writer is unavailable")
    writer = run_path(str(writer_path))
    source_layout = writer["SOURCES"].get(sha256(source.read_bytes()).hexdigest())
    _require(source_layout is not None, "Expected a measured native three-boss source")
    _selected_pad_features(doc, body, features, center_step=source_layout.step_depth * 1000)
    writer["write"](source, target, Path(xt.__file__), features[-1].Length.Value)
    _require(_same_solid(body, target), "The emitted center-boss native body differs from the active FreeCAD model")


def _author_arranged_depth(doc, body, features, target, *, tabs=False):
    from .sldtree import read_tree
    from .sw2fc import xt

    source = _source(doc,"sldprt")
    writer_path = PROTOTYPE / (TAB_DEPTH_WRITER if tabs else LATERAL_DEPTH_WRITER)
    _require(writer_path.is_file(),"The standalone selected-region depth writer is unavailable")
    writer = run_path(str(writer_path))
    _require(sha256(source.read_bytes()).hexdigest() in writer["SOURCES"],"Expected a measured native selected-region source")
    native = read_tree(str(source))
    _require(native is not None,"The original lateral sketch history did not validate")
    sketch = _unique(item["sketch"] for item in native["features"] if item.get("sketch"))
    _selected_pad_features(doc,body,features,center_step=13,lateral_curves=sketch["lateral_curves"],tabs=tabs)
    writer["write"](source,target,Path(xt.__file__),features[-1].Length.Value)
    _require(_same_solid(body,target),"The emitted native body differs from the active FreeCAD model")


def _center_cut_diameter(doc, body, features, native, *, drill_features=()):
    import Part

    from .center_cut_profile import support_face

    master = _unique(item["sketch"] for item in native["features"] if item["name"] == "Sketch1")
    _selected_pad_features(doc,body,features[:-2],center_step=13,lateral_curves=master["lateral_curves"],
                           tabs=True,cut_features=features[-2:],drill_features=drill_features)

    producer, previous = features[3], features[7]
    sketch, pocket = features[-2:]
    _require(sketch.MapMode == "FlatFace" and sketch.AttachmentSupport == [(producer,(support_face(producer),))] and
             (sketch.Placement.Base-App.Vector(0,0,65)).Length < 1e-8 and
             sketch.Placement.Rotation.isSame(App.Rotation(),1e-8) and not sketch.ExpressionEngine and
             not sketch.ExternalGeometry and sketch.AttachmentOffset.isIdentity(),
             "Expected the original centered sketch on the third Pad's upper face")
    _require(pocket.Profile == (sketch,[]) and pocket.BaseFeature == previous and pocket.Type == "UpToFirst" and
             not pocket.Reversed and not pocket.Midplane and not pocket.ExpressionEngine and pocket.Placement.isIdentity(),
             "Expected the original Up To Next cut and its Sketch2 profile")
    _require((sketch.GeometryCount,sketch.ConstraintCount) == (1,2) and sketch.FullyConstrained and
             not sketch.getConstruction(0),"Expected the original fully constrained Sketch2 circle")
    circle, = sketch.Geometry
    fixed, drive = sketch.Constraints
    _require(type(circle) is Part.Circle and circle.Center.Length < 1e-8 and
             (fixed.Type,fixed.First,fixed.FirstPos,fixed.Second,fixed.SecondPos) == ("Coincident",0,3,-1,1) and
             (drive.Name,drive.Type,drive.First) == ("CenterCutDiameter","Diameter",0) and sketch.getDriving(1) and
             _near(drive.Value,2*circle.Radius),"Expected the centered driving Sketch2 diameter")
    return drive.Value


def _author_center_cut(doc,body,features,target):
    from .sldtree import read_tree
    from .sw2fc import xt

    source = _source(doc,"sldprt")
    writer_path = PROTOTYPE / CENTER_CUT_WRITER
    _require(writer_path.is_file(),"The standalone center-cut diameter writer is unavailable")
    writer = run_path(str(writer_path))
    _require(sha256(source.read_bytes()).hexdigest() in writer["SOURCES"],"Expected a measured native center-cut source")
    native = read_tree(str(source))
    _require(native is not None,"The original face sketch and cut history did not validate")
    writer["write"](source,target,Path(xt.__file__),_center_cut_diameter(doc,body,features,native))
    _require(_same_solid(body,target),"The emitted native center cut differs from the active FreeCAD model")


def _author_drilled_hole(doc, body, features, target):
    import Part

    from .drilled_hole_profile import _support_face
    from .sldtree import read_tree
    from .sw2fc import xt

    source = _source(doc, "sldprt")
    writer_path = PROTOTYPE / DRILLED_HOLE_WRITER
    _require(writer_path.is_file(), "The standalone Hole Wizard depth writer is unavailable")
    writer = run_path(str(writer_path))
    _require(sha256(source.read_bytes()).hexdigest() in writer["SOURCES"], "Expected a measured native two-position Hole Wizard source")
    native = read_tree(str(source))
    _require(native is not None, "The original Hole Wizard history did not validate")
    scope = "The Hole Wizard writer supports editing only the drill depth"
    _require(_near(_center_cut_diameter(doc, body, features[:-2], native, drill_features=features[-2:]),40), scope)

    cut, positions, hole = features[-3:]
    support = features[5]
    face = _support_face(support, App.Vector(50,0,55))
    _require(positions.MapMode == "FlatFace" and positions.AttachmentSupport == [(support,(face,))]
             and positions.AttachmentOffset.isIdentity() and not positions.ExpressionEngine
             and not positions.ExternalGeometry and positions.FullyConstrained
             and (positions.GeometryCount,positions.ConstraintCount) == (2,4), scope)
    for index, (name, x) in enumerate((("LeftHolePosition",-50), ("RightHolePosition",50))):
        point = positions.Geometry[index]
        axis, drive = positions.Constraints[2*index:2*index+2]
        _require(type(point) is Part.Point and not positions.getConstruction(index)
                 and (positions.Placement.multVec(point.toShape().Point) - App.Vector(x,0,55)).Length < 1e-7
                 and (axis.Type,axis.First,axis.FirstPos,axis.Second) == ("PointOnObject",index,1,-1)
                 and (drive.Name,drive.Type,drive.First,drive.FirstPos) == (name,"DistanceX",index,1)
                 and positions.getDriving(2*index+1), scope)
    _require(hole.BaseFeature == cut and hole.Profile == (positions,[]) and hole.Placement.isIdentity()
             and not hole.ExpressionEngine and hole.Refine and not hole.Reversed and not hole.Threaded
             and hole.DepthType == "Dimension" and hole.DrillPoint == "Angled" and not hole.DrillForDepth
             and hole.HoleCutType == "Countersink" and hole.HoleCutCustomValues
             and all(_near(getattr(hole, name).Value,value) for name,value in
                     (("Diameter",12),("HoleCutDiameter",12.05),("HoleCutCountersinkAngle",90),("DrillPointAngle",118))), scope)
    writer["write"](source,target,Path(xt.__file__),hole.Depth.Value)
    _require(_same_solid(body,target), "The emitted native Hole Wizard differs from the active FreeCAD model")


def _part(doc, target, *, experimental_slot=True, combined_fillet=True):
    from . import native_body_mirror, native_body_position, native_body_rotation, native_delete_patch
    from . import native_cylinder_2022, native_cylinder_2023
    from . import native_full_revolve, native_partial_revolve
    from . import native_bore_fillet_author, native_bored_loft_author, native_loft_author
    from . import native_three_section_loft_author
    from . import native_scale, native_tall_depth, native_upper_block
    from . import native_composed_body, native_configured_cut, native_counterbore_diameter, native_countersink, native_selected_configuration

    body = _one_body(doc)
    from . import native_corner_pocket_author
    if target.suffix.casefold() == ".sldprt" and native_corner_pocket_author.candidate(doc, body):
        native_corner_pocket_author.write(doc, body, target, _same_solid)
        return
    if target.suffix.casefold() == ".sldprt" and native_bore_fillet_author.fresh_candidate(doc):
        native_bore_fillet_author.write(doc, body, target)
        return
    if target.suffix.casefold() == ".sldprt" and native_bored_loft_author.candidate(doc):
        native_bored_loft_author.write(doc, body, target)
        return
    if target.suffix.casefold() == ".sldprt" and native_three_section_loft_author.candidate(doc, body):
        native_three_section_loft_author.write(doc, body, target)
        return
    if target.suffix.casefold() == ".sldprt" and native_loft_author.candidate(doc):
        native_loft_author.write(doc, body, target)
        return
    if target.suffix.casefold() == ".sldprt" and doc.Meta.get(native_cylinder_2022.MARKER):
        native_cylinder_2022.write(doc, body, _source(doc, "sldprt"), target, _same_solid)
        return
    if target.suffix.casefold() == ".sldprt" and doc.Meta.get(native_cylinder_2023.MARKER):
        native_cylinder_2023.write(doc, body, _source(doc, "sldprt"), target, _same_solid)
        return
    if target.suffix.casefold() == ".sldprt" and doc.Meta.get(native_full_revolve.MARKER):
        native_full_revolve.write(doc, body, target)
        return
    if target.suffix.casefold() == ".sldprt" and doc.Meta.get(native_partial_revolve.MARKER):
        native_partial_revolve.write(doc, body, target)
        return
    if native_countersink.remembered(doc) or native_countersink.supported_feature(body):
        native_countersink.write(doc, body, _source(doc, "sldprt"), target)
        return
    if native_counterbore_diameter.remembered(doc) or native_counterbore_diameter.supported_feature(body):
        native_counterbore_diameter.write(doc, body, _source(doc, "sldprt"), target)
        return
    if doc.Meta.get(native_selected_configuration.MARKER):
        native_selected_configuration.write(doc, body, _source(doc, "sldprt"), target)
        return
    if doc.Meta.get(native_composed_body.MARKER):
        native_composed_body.write(doc, body, target)
        return
    if doc.Meta.get(native_body_mirror.MARKER):
        native_body_mirror.write(doc,body,target)
        return
    if doc.Meta.get(native_body_position.MARKER):
        native_body_position.write(doc, body, target)
        return
    if doc.Meta.get(native_body_rotation.MARKER):
        native_body_rotation.write(doc, body, target)
        return
    tall_depth = doc.Meta.get(native_tall_depth.MARKER)
    if doc.Meta.get(native_configured_cut.MARKER) and (not tall_depth or native_configured_cut.changed(doc, body)):
        native_configured_cut.write(doc, body, _source(doc, "sldprt"), target)
        return
    if tall_depth:
        native_tall_depth.write(doc, body, _source(doc, "sldprt"), target)
        return
    if doc.Meta.get(native_scale.MARKER):
        native_scale.write(doc, body, target)
        return
    if doc.Meta.get(native_delete_patch.MARKER):
        native_delete_patch.write(doc,body,target)
        return
    if body.Tip is not None and body.Tip.TypeId == "PartDesign::FeaturePython":
        from . import native_fresh_delete_patch

        if native_fresh_delete_patch.candidate(body):
            native_fresh_delete_patch.write(doc, body, target)
            return
    if doc.Meta.get(native_upper_block.MARKER):
        native_upper_block.write(doc, body, target, _same_solid)
        return
    if native_composed_body.stack(body) is not None:
        from . import native_fresh_composed

        native_fresh_composed.write(doc, body, target)
        return
    features = _model_operations(body)
    feature_types = [obj.TypeId for obj in features]
    if "PartDesign::Thickness" in feature_types:
        from . import native_shell_save

        raise ValueError(native_shell_save.UNSUPPORTED)
    if experimental_slot and feature_types == ["Sketcher::SketchObject", "PartDesign::Pad", "PartDesign::Pad"]:
        _author_stepped_depth(doc, body, features, target)
        return
    if experimental_slot and feature_types == ["Sketcher::SketchObject", "PartDesign::Pad", "PartDesign::Pad", "PartDesign::Pad"]:
        _author_center_depth(doc, body, features, target)
        return
    face_pad = ["PartDesign::FeaturePython","PartDesign::Pad"]
    if experimental_slot and feature_types[:4] == ["Sketcher::SketchObject", *["PartDesign::Pad"]*3]:
        with_cut = face_pad*2 + ["Sketcher::SketchObject","PartDesign::Pocket"]
        if feature_types[4:] == with_cut + ["Sketcher::SketchObject","PartDesign::Hole"]:
            _author_drilled_hole(doc,body,features,target)
            return
        if feature_types[4:] == with_cut:
            _author_center_cut(doc,body,features,target)
            return
        if feature_types[4:] in (face_pad,face_pad*2):
            _author_arranged_depth(doc,body,features,target,tabs=len(features)==8)
            return
    if body.Tip is not None and body.Tip.TypeId == "PartDesign::Mirrored":
        sketches = [obj for obj in body.Group if obj.TypeId == "Sketcher::SketchObject"]
        if all(sketch.ConstraintCount == 0 for sketch in sketches):
            _author_series(body, target, mirror=True)
            return
        _require(all((PROTOTYPE / name).is_file() for name in PART_MIRROR_REPLAY),
                 "The legacy mirror replay resources are unavailable for this feature tree")
        writer = run_path(str(PROTOTYPE / PART_WRITERS[1]))
        writer["write_model"](doc, PROTOTYPE / "04-pattern.SLDPRT", PROTOTYPE / "mirror-recipe.json", target)
        return
    if body.Tip is not None and body.Tip.TypeId == "PartDesign::Pocket":
        _author_cut(body, target)
        return
    if body.Tip is not None and body.Tip.TypeId == "PartDesign::LinearPattern":
        _author_series(body, target)
        return
    if body.Tip is not None and body.Tip.TypeId == "PartDesign::Fillet":
        from . import native_patterned_cut_radius

        base, _edges = body.Tip.Base
        if combined_fillet and base is not None and base.TypeId == "PartDesign::Mirrored":
            if doc.Meta.get(native_patterned_cut_radius.MARKER):
                native_patterned_cut_radius.write(doc, body, _source(doc, "sldprt"), target,
                                                  _combined_fillet_dimensions, _same_solid, _author_combined_fillet,
                                                  instances=int(getattr(base.BaseFeature, "Occurrences", 2)))
            else:
                _author_combined_fillet(body, target)
        else:
            _author_fillet(body, target)
        return
    from .native_grid_pattern import SkippedGridPattern

    if any(isinstance(getattr(obj, "Proxy", None), SkippedGridPattern)
           and "SeedOnlyInDirection2" in obj.PropertiesList for obj in body.Group):
        raise ValueError("These changes to a seed-only or skipped Pocket pattern cannot be saved as a SOLIDWORKS "
                         "part. Save as FCStd to keep the editable feature tree.")
    sketch, _ = _blind_pad(body)
    if experimental_slot and any(curve.TypeId == "Part::GeomArcOfCircle" for curve in sketch.Geometry):
        circles = sum(curve.TypeId == "Part::GeomCircle" for curve in sketch.Geometry)
        if circles == 4:
            _author_slot_bores(body, target)
        elif circles:
            raise ValueError("Native Save As does not yet support this sketch's combination of arcs and holes. "
                             "Save as FCStd to keep its editable sketch and Pad.")
        else:
            _author_slot(body, target)
    elif sketch.GeometryCount == 4:
        _author_rectangle(body, target)
    else:
        _author_cylinder(body, target)


def _part_template(doc, target):
    from . import native_part_template

    body, operations = native_part_template.validate_document(doc)
    if len(operations) == 2 and operations[0].GeometryCount == 1:
        _author_cylinder(body, target)
        return
    if body.Tip.TypeId == "PartDesign::Mirrored":
        _require(all(sketch.ConstraintCount == 0 for sketch in operations
                     if sketch.TypeId == "Sketcher::SketchObject"),
                 "The native part template requires independently generated mirror history")
    with TemporaryDirectory(prefix="part-template-", dir=target.parent) as scratch:
        ordinary = Path(scratch) / target.with_suffix(".SLDPRT").name
        _part(doc, ordinary, experimental_slot=False, combined_fillet=False)
        native_part_template.write_from_generated_part(ordinary, target)


def _linked_planar_assembly(doc, source):
    from swstyle import asmcore
    from . import native_mates

    assemblies = [obj for obj in doc.Objects if obj.TypeId == "Assembly::AssemblyObject"]
    _require(len(assemblies) == 1, "It holds %d assemblies, and without SOLIDWORKS only a single assembly of two "
             "parts can be written." % len(assemblies))
    asm = assemblies[0]
    components = asmcore.components(asm)
    _require(len(components) == 2, "Expected the original pair of native component links")
    links = {component.Label: component for component in components}
    rows = native_mates.read_plane_mates(source)
    _require(rows is not None, "Unsupported native mate layout")
    group = asmcore.joint_group(asm)
    grounded = _unique(obj for obj in group.Group if hasattr(obj, "ObjectToGround"))
    first = grounded.ObjectToGround
    _require(first in components and len(group.Group) == len(rows) + 1,
             "The assembly's mate and ground structure has changed")
    second = _unique(link for link in components if link != first)
    joints = {obj.Label: obj for obj in group.Group if obj != grounded}
    for row in rows:
        joint = joints[row.name]
        _require(asmcore.mate_type(joint) == row.kind and asmcore.satisfied(joint),
                 f"Unsupported change to mate {row.name}")
        expected = set()
        for instance in row.components:
            name, _, number = instance.rpartition("-")
            link = links[f"{name}<{number}>"]
            expected.add(native_mates._origin_plane(link, native_mates.PLANES[row.plane]))
        current = {(ref[0], ref[1][0]) for ref in (joint.Reference1, joint.Reference2)}
        _require(current == expected, f"References changed on mate {row.name}")
    _require(first.Placement.Base.Length < 1e-7 and first.Placement.Rotation.isSame(App.Rotation(), 1e-7),
             "The grounded component must stay at the document origin")
    return first.LinkedObject, second.LinkedObject, second.Placement, {row.kind: joints[row.name] for row in rows}


def _same_solid(body, source):
    from .sw2fc.convert import convert

    (_, native, _), = convert(str(source), verbose=False)[0]
    current = body.Shape
    return (current.isValid() and len(current.Solids) == 1
            and current.cut(native).Volume + native.cut(current).Volume < 1e-8)


def _author_linked_assembly(doc, target, published_target):
    from swstyle import asmcore
    from . import native_mates

    def at_origin(placement):
        return placement.Base.Length < 1e-7 and placement.Rotation.isSame(App.Rotation(), 1e-7)

    writer_path = PROTOTYPE / LINKED_ASSEMBLY_WRITER
    _require(writer_path.is_file(), "The fresh linked assembly writer is unavailable")
    asm = asmcore.assembly_of(doc)
    _require(asm is not None and at_origin(asm.Placement) and not asm.ExpressionEngine,
             "Expected one assembly at the document origin")
    components = asmcore.components(asm)
    group = asmcore.joint_group(asm)
    _require(len(components) == 2 and all(link.TypeId == "App::Link" and link.LinkedObject
                                         for link in components)
             and set(asm.Group) <= {group, *components, *group.Group}
             and all(link in asm.Group for link in components),
             "Expected exactly two directly linked cylinder components")
    components = sorted(components, key=lambda link: link.LinkedObject.Label)
    fixed, moving = components
    sidecars = []
    fresh_parts = not any(getattr(link.LinkedObject,"FwSourceFile","") for link in components)
    moving_depth = 15
    for link, (name, radius, known_hash) in zip(components, LINKED_ASSEMBLY_COMPONENTS):
        body = link.LinkedObject
        _require(body.TypeId == "PartDesign::Body" and body.Label == name
                 and link.ScaleVector == App.Vector(1, 1, 1) and at_origin(body.Placement)
                 and not link.ExpressionEngine,
                 f"Expected the original unscaled cylinder linked as {name}")
        actual_radius, depth = _cylinder_dimensions(body)
        if fresh_parts:
            _require(_near(actual_radius, radius) and (15 <= depth <= 20 if link == moving else _near(depth, 15)),
                     f"Expected a fresh R{radius} driving cylinder with the measured Pad depth")
            if link == moving:
                moving_depth = depth
            sidecars.append(Path(name + ".SLDPRT"))
            continue
        source = Path(getattr(body, "FwSourceFile", ""))
        _require(source.name == name + ".SLDPRT" and source.is_file()
                 and sha256(source.read_bytes()).hexdigest() == known_hash,
                 f"Expected the verified native {name}.SLDPRT sidecar")
        _require(_near(actual_radius, radius) and _near(depth, 15) and _same_solid(body, source),
                 f"Expected the unchanged R{radius} × 15 mm driving cylinder")
        sidecars.append(source)
    previous_source = doc.Meta.get("FreeWorksSource")
    _require(not previous_source or Path(previous_source) in sidecars,
             "Expected a fresh assembly or document metadata from one of its two parts")

    _require(len(group.Group) == 3, "Expected two native plane mates and one ground")
    ground = _unique(obj for obj in group.Group if hasattr(obj, "ObjectToGround"))
    _require(ground.ObjectToGround == fixed and at_origin(fixed.Placement),
             "The fixed cylinder must be grounded at the document origin")
    mates = {asmcore.mate_type(joint): joint for joint in group.Group if joint != ground}
    _require(mates.keys() == {"Coincident", "Angle"},
             "Expected one coincident and one driving angle mate")
    labels = []
    for kind, plane in (("Coincident", "Right Plane"), ("Angle", "Front Plane")):
        joint = mates[kind]
        refs = {(ref[0], ref[1][0]) for ref in (joint.Reference1, joint.Reference2) if ref[1]}
        expected = {native_mates._origin_plane(link, native_mates.PLANES[plane]) for link in components}
        _require(refs == expected and asmcore.satisfied(joint) and not joint.ExpressionEngine
                 and at_origin(joint.Offset1) and at_origin(joint.Offset2),
                 f"Expected the solved {kind} mate on the two linked {plane} datums")
        _require(0 < len(joint.Label) <= 80 and joint.Label.isascii() and joint.Label.isprintable(),
                 "Expected a printable ASCII mate name of up to 80 characters")
        labels.append(joint.Label)
    degrees = mates["Angle"].Angle.Value
    _require(labels[0] != labels[1] and 30 <= degrees <= 45
             and (moving.Placement.Base - App.Vector(0, 0, 25)).Length < 1e-7
             and moving.Placement.Rotation.isSame(App.Rotation(App.Vector(1, 0, 0), degrees), 1e-7),
             "Expected unique mate names and a solved 30–45° positive X rotation at Z = 25 mm")

    writer = run_path(str(writer_path))
    assembly_path = published_target.name if fresh_parts else published_target
    native_paths = sidecars if fresh_parts else [published_target.with_name(part.name) for part in sidecars]
    writer["write_linked_assembly"](target, *native_paths, degrees, assembly_path=assembly_path,
                                    mate_labels=tuple(labels), moving_depth_mm=moving_depth)
    for link, source in zip(components, sidecars, strict=True):
        if fresh_parts:
            _author_cylinder(link.LinkedObject, target.with_name(source.name))
        else:
            shutil.copyfile(source, target.with_name(source.name))


def _assembly(doc, target, *, published_target=None):
    from . import native_complex_assembly, native_concentric_assembly, native_datum_assembly, native_linear_assembly
    from . import native_bore_assembly, native_grid_assembly, native_mixed_mate_assembly
    if doc.Meta.get(native_linear_assembly.MARKER):
        native_linear_assembly.write(doc, target, published_target)
        return
    layout = native_datum_assembly.layout_to_save(doc)
    if layout is not None:
        native_datum_assembly.write_layout(target, layout)
        return
    _require(target.suffix.lower() != ".asmdot", "Only an empty assembly can be saved as a native template")
    if doc.Meta.get(native_grid_assembly.MARKER):
        native_grid_assembly.write(doc, target, published_target)
        return
    if doc.Meta.get(native_bore_assembly.MARKER):
        native_bore_assembly.write(doc, target, published_target)
        return
    if doc.Meta.get(native_concentric_assembly.MARKER):
        native_concentric_assembly.write(doc, target, published_target)
        return
    if doc.Meta.get(native_mixed_mate_assembly.MARKER):
        native_mixed_mate_assembly.write(doc, target, published_target)
        return
    if doc.Meta.get("FreeWorksNamedAssemblyLayout"):
        from . import native_named_suppression

        native_named_suppression.write(doc, _source(doc, "sldasm"), target)
        return
    if doc.Meta.get(native_complex_assembly.MARKER):
        native_complex_assembly.write(doc, target, published_target)
        return
    if doc.Meta.get("FreeWorksSourceKind") in (None, "sldprt"):
        from . import native_fresh_grid_assembly, native_mixed_mate_authoring

        if native_fresh_grid_assembly.candidate(doc):
            native_fresh_grid_assembly.write(doc, target, published_target)
            return

        if native_mixed_mate_authoring.matches(doc):
            native_mixed_mate_authoring.write(doc, target, published_target)
            return
        _author_linked_assembly(doc, target, published_target)
        return
    source = _source(doc, "sldasm")
    fixed, moving, placement, mates = _linked_planar_assembly(doc, source)
    if "Angle" in mates:
        _angle_assembly(source, target, fixed, moving, placement, mates["Angle"].Angle.Value)
        return

    writer = run_path(str(PROTOTYPE / "assembly" / "standalone-plane-mate-writer.py"))
    distance = mates["Distance"].Distance.Value
    _require(placement.Rotation.isSame(App.Rotation(), 1e-7)
             and (placement.Base - App.Vector(0, 0, distance)).Length < 1e-7,
             "The part placements must be the solved origin-plane positions")
    fixed_radius, fixed_height = _cylinder_dimensions(fixed)
    moving_radius, moving_height = _cylinder_dimensions(moving)
    _require(0 < fixed_radius <= 12 and _near(fixed_height, 15)
             and _near(moving_radius, 12) and _near(moving_height, 15),
             "The component dimensions are outside the witnessed assembly layout")
    fixed_name = f"{writer['FIXED_PART']}.SLDPRT"
    moving_name = f"{writer['MOVING_PART']}.SLDPRT"
    moving_source = source.with_name(moving_name)
    _require(_same_solid(moving, moving_source), "The moving part geometry differs from the native source")
    writer["write_assembly"](source, target, distance, relative_parts=True)
    _cylinder(fixed, target.with_name(fixed_name))
    shutil.copyfile(moving_source, target.with_name(moving_name))


def _angle_assembly(source, target, fixed, moving, placement, degrees):
    _require(placement.Rotation.isSame(App.Rotation(App.Vector(1, 0, 0), degrees), 1e-7)
             and (placement.Base - App.Vector(0, 0, 25)).Length < 1e-7,
             "The angle must describe the solved right-handed rotation about the datum plane")
    writer = run_path(str(PROTOTYPE / "assembly" / "standalone-angle-mate-writer.py"))
    fixed_source = source.with_name(writer["FIXED"] + ".SLDPRT")
    moving_source = source.with_name(writer["MOVING"] + ".SLDPRT")
    fixed_radius, fixed_depth = _cylinder_dimensions(fixed)
    moving_radius, moving_depth = _cylinder_dimensions(moving)
    _require(_near(fixed_radius, 10) and _near(fixed_depth, 15) and _same_solid(fixed, fixed_source),
             "The angle layout requires the original fixed driving cylinder")
    _require(_near(moving_radius, 12) and 15 <= moving_depth <= 20,
             "The moving driving cylinder must have radius 12 mm and depth 15 to 20 mm")
    moving_target = target.with_name(moving_source.name)
    if _same_solid(moving, moving_source):
        shutil.copyfile(moving_source, moving_target)
    else:
        _author_cylinder(moving, moving_target)
    writer["write_assembly"](source, target, degrees, moving_depth_mm=moving_depth)
    shutil.copyfile(fixed_source, target.with_name(fixed_source.name))


def _projected_drawing(source, target, layout, page):
    from . import native_drawing

    group = _unique(obj for obj in page.Views if obj.TypeId == "TechDraw::DrawProjGroup")
    front = group.Anchor
    right = _unique(view for view in group.Views if view != front)
    note = _unique(obj for obj in page.Views if obj.TypeId == "TechDraw::DrawViewAnnotation")
    right_label = layout.right_view or "FreeWorks-Right"
    _require(len(page.Views) == 2 and len(group.Views) == 2
             and page.Label == layout.sheet and front.Label == layout.view and right.Label == right_label
             and _near(page.Scale, layout.view_scale) and _near(group.Scale, layout.view_scale)
             and _near(page.Template.Width.Value, 297) and _near(page.Template.Height.Value, 210)
             and group.ProjectionType == "Third angle" and _near(group.Rotation, 0)
             and front.Direction == App.Vector(0, 0, 1) and front.XDirection == App.Vector(1, 0, 0)
             and (right.Direction - App.Vector(1, 0, 0)).Length < 1e-8
             and (right.XDirection - App.Vector(0, 0, -1)).Length < 1e-8,
             "Expected the original Front/Right projection group")
    _require(_near(group.X.Value, layout.view_xy_mm[0]) and _near(front.X.Value, 0)
             and _near(front.Y.Value, 0) and _near(right.Y.Value, 0),
             "Projected drawing edits support the right view X and the shared Y")
    _require(note.Text == [layout.note] and _near(note.X.Value, layout.note_xy_mm[0])
             and _near(note.Y.Value, layout.note_xy_mm[1]), "Expected the original sheet note")
    model = native_drawing._model_path(source, layout.model_leaf)
    body = _unique(group.Source)
    radius, depth = _cylinder_dimensions(body)
    _require(_near(radius, 10) and _near(depth, 15) and _same_solid(body, model),
             "The drawing model must match the native source")
    x = group.X.Value + right.X.Value
    directory = PROTOTYPE / "drawing"
    if layout.right_view:
        writer = run_path(str(directory / "standalone-projected-layout.py"))
        writer["write_layout"](source, target, x, group.Y.Value)
    else:
        writer = run_path(str(directory / "write-typed-projection.py"))
        writer["write"](source, target, x, group.Y.Value, copy_model=False)
    shutil.copyfile(model, target.with_name(model.name))


def _drawing(doc, target):
    from . import native_drawing, native_empty_drawing

    if (target.suffix.lower() == ".drwdot" or doc.Meta.get(native_empty_drawing.MARKER)
            or not doc.Meta.get("FreeWorksSourceKind")):
        native_empty_drawing.write_blank(doc, target)
        return

    source = _source(doc, "slddrw")
    layout = native_drawing.read_drawing(source)
    page = _unique(obj for obj in doc.Objects if obj.TypeId == "TechDraw::DrawPage")
    if any(view.TypeId == "TechDraw::DrawProjGroup" for view in page.Views):
        _projected_drawing(source, target, layout, page)
        return
    view = _unique(obj for obj in page.Views if obj.TypeId == "TechDraw::DrawViewPart")
    note = _unique(obj for obj in page.Views if obj.TypeId == "TechDraw::DrawViewAnnotation")
    _require(len(page.Views) == 2 and page.Label == layout.sheet and view.Label == layout.view
             and _near(page.Scale, layout.view_scale) and _near(view.Scale, layout.view_scale)
             and _near(page.Template.Width.Value, 297) and _near(page.Template.Height.Value, 210)
             and view.Direction == App.Vector(0, 0, 1)
             and view.XDirection == App.Vector(1, 0, 0) and _near(view.Rotation, 0),
             "The tested drawing writer requires the original A4 sheet, front orientation and scale")
    moved = []
    for item, expected in ((view, layout.view_xy_mm), (note, layout.note_xy_mm)):
        position = (item.X.Value, item.Y.Value)
        moved.append(position if any(not _near(a, b) for a, b in zip(position, expected)) else None)
    view_position, note_position = moved
    model = native_drawing._model_path(source, layout.model_leaf)
    body = _unique(view.Source)
    _require(_cylinder_dimensions(body) == (10, 15) and _same_solid(body, model),
             "The drawing model must match the native source")
    new_text = _unique(note.Text)
    if view_position is not None or note_position is not None:
        writer = run_path(str(PROTOTYPE / "drawing" / "standalone-layout.py"))
        writer["write_layout"](source, target, view_position, note_position, note_text=new_text)
    elif new_text == layout.note:
        shutil.copyfile(source, target)
    else:
        writer = run_path(str(PROTOTYPE / "drawing" / "standalone-note-length.py"))
        writer["write"](source, target, new_text)
    shutil.copyfile(model, target.with_name(model.name))


def _same_file_bytes(left, right):
    with left.open("rb") as first, right.open("rb") as second:
        while (chunk := first.read(1024 * 1024)) == second.read(1024 * 1024):
            if not chunk:
                return True
    return False


def _publish(staged, target):
    main = staged / target.name
    _require(main.is_file(), "The staged main document is missing")
    backup = target.with_name(target.name + ".bak")
    members = sorted((item for item in staged.iterdir() if item != main), key=lambda item: item.name)
    writes = []
    for item in members:
        destination = target.with_name(item.name)
        _require(item.is_file() and destination != backup, f"Unexpected staged bundle member {item.name}")
        if os.path.lexists(destination):
            _require(destination.is_file() and _same_file_bytes(item, destination),
                     f"A different referenced file already exists at {destination}")
            continue
        writes.append((item, destination))

    journal = None
    if target.exists():
        _require(not os.path.lexists(backup) or (backup.is_file() and not backup.is_symlink()),
                 f"The backup path is occupied by another item at {backup}")
        journal = Path(mkdtemp(prefix=".freeworks-publish-", dir=target.parent))
    created = []
    backup_installed = False
    preserve_journal = False
    try:
        if journal is not None:
            pending_backup = journal / "pending"
            previous_backup = journal / "previous"
            shutil.copy2(target, pending_backup)
        for item, destination in writes:
            with destination.open("xb") as output:
                created.append((destination, os.fstat(output.fileno())))
                with item.open("rb") as source:
                    shutil.copyfileobj(source, output)
        if journal is not None:
            if backup.exists():
                os.replace(backup, previous_backup)
            os.replace(pending_backup, backup)
            backup_installed = True
        # Keep the original main document visible until every dependency is ready.
        os.replace(main, target)
    except Exception as error:
        cleanup_errors = []
        if journal is not None:
            try:
                if previous_backup.exists():
                    os.replace(previous_backup, backup)
                elif backup_installed:
                    backup.unlink()
            except OSError as cleanup_error:
                cleanup_errors.append(cleanup_error)
                preserve_journal = True
        for destination, identity in reversed(created):
            try:
                if os.path.lexists(destination) and os.path.samestat(destination.lstat(), identity):
                    destination.unlink()
            except OSError as cleanup_error:
                cleanup_errors.append(cleanup_error)
        if cleanup_errors:
            details = ", ".join(str(item) for item in cleanup_errors)
            recovery = f" Backup recovery files are in {journal}." if preserve_journal else ""
            raise OSError(f"{error}. Native save cleanup failed. {details}.{recovery}") from error
        raise
    finally:
        if journal is not None and not preserve_journal:
            shutil.rmtree(journal)


def export_document(doc, filename, *, part_year=None):
    from . import native_body_combine_save, native_body_mirror, native_body_position, native_body_rotation, native_delete_patch
    from . import native_combine_fillet_append, native_combine_fillet_remove, native_combine_fillet_save
    from . import native_fresh_combine, native_fresh_combine_fillet
    from . import native_cylinder_2022, native_cylinder_2023, native_cylinder_2024, native_double_bore
    from . import native_cylindrical_wrap_save, native_linear_grid_save
    from . import native_forming_recipient_save
    from . import native_full_revolve, native_loft_save, native_nested_copy_save, native_partial_revolve, native_planar_split_save, native_shell_save
    from . import native_bore_fillet, native_bore_fillet_author, native_bored_loft, native_bored_loft_author, native_off_axis_loft
    from . import native_three_section_loft
    from . import native_scale, native_tall_depth, native_upper_block
    from . import native_ujoint_bundle, native_ujoint_female_yoke, native_ujoint_shaft, native_ujoint_yoke
    from . import native_composed_body, native_configured_cut, native_counterbore_diameter, native_countersink, native_nested_layout, native_selected_configuration

    target = Path(filename).absolute()
    extension = target.suffix.lstrip(".").lower()
    _require(doc is not None and available(extension), "The standalone native writer is unavailable")
    from . import review053
    if extension in ("sldasm", "asmdot") and review053.on("assemblies"):
        from .sldasm import fcbridge
        try:
            fcbridge.guard_complete(doc, target)
        except fcbridge.Refused as exc:
            _require(False, str(exc))
    from . import native_fresh_sketch_save
    from .part import SKETCH_ONLY_SOURCE, SPARE_SKETCH_SOURCE

    sketch_marker = SKETCH_ONLY_SOURCE if doc.Meta.get(SKETCH_ONLY_SOURCE) else SPARE_SKETCH_SOURCE
    fresh_sketch = native_fresh_sketch_save.sketch_in(doc) if extension == "sldprt" else None
    if extension == "sldprt" and (doc.Meta.get(sketch_marker) or fresh_sketch is not None):
        from . import native_loose_sketch_save, part_save_version

        expected_version = part_save_version.plan(doc, target, part_year)
        source = None
        if fresh_sketch is not None:
            payload = native_fresh_sketch_save.build(fresh_sketch, target.name)
        else:
            source = _source(doc, "sldprt").resolve()
            _require(not target.exists() or target.resolve() == source or not target.samefile(source),
                     "The destination is another link to the open sketch part")
            original = source.read_bytes()
            _require(sha256(original).hexdigest() == doc.Meta[sketch_marker],
                     "The original sketch part changed on disk. Reopen it before saving")
            payload = native_loose_sketch_save.write_document(
                doc, _one_body(doc), original, spare=sketch_marker == SPARE_SKETCH_SOURCE)
        with TemporaryDirectory(prefix="freeworks-native-save-", dir=target.parent) as temp:
            staged = Path(temp)
            output = staged / target.name
            output.write_bytes(payload)
            part_save_version.validate(output, expected_version)
            if source is not None:
                _require(source.read_bytes() == original, "The original sketch part changed while saving")
            _publish(staged, target)
        if source == target.resolve():
            doc.Meta = {**doc.Meta, sketch_marker: sha256(payload).hexdigest()}
        return
    from . import native_corner_pocket, native_corner_pocket_append, native_side_plane_rect_pad, native_vertex_pad
    append_corner_source = None
    append_pattern_source = None
    pattern_state = None
    corner_mirror_source = None
    corner_mirror_state = None
    stack_source = None
    fresh_pattern_mirror = False
    fresh_two_direction = False
    stack_state = None
    fresh_corner_mirror = False
    side_pad_source = (_source(doc, "sldprt") if extension == "sldprt" and doc.Meta.get(native_side_plane_rect_pad.MARKER)
                       else None)
    side_pad_digest = None
    stepped_source = None
    stepped_digest = None
    sector_writer = None
    sector_source = None
    sector_digest = None
    tube_source = None
    tube_digest = None
    obround_source = None
    d_profile_source = None
    d_profile_state = None
    fresh_d_profile = False
    fresh_bearing = False
    obround_state = None
    obround_marker = None
    obround_pocket = False
    obround_pattern = False
    fresh_obround_pattern = False
    fresh_obround = False
    vertex_source = (_source(doc, "sldprt") if extension == "sldprt" and doc.Meta.get(native_vertex_pad.MARKER)
                     else None)
    vertex_digest = None
    corner_source = (_source(doc, "sldprt") if extension == "sldprt" and doc.Meta.get(native_corner_pocket.MARKER)
                     else None)
    corner_state = None
    part_version = None
    weldment_source = None
    frame_source = None
    split_source = None
    combine_source = None
    combine_fillet_source = None
    wrap_source = None
    grid_source = None
    shell_source = None
    loft_source = None
    appending_cut = False
    appending_fillet = False
    loft_writer = next((writer for writer in (native_bore_fillet, native_bored_loft, native_off_axis_loft, native_three_section_loft)
                        if doc.Meta.get(writer.MARKER)), native_loft_save)
    shaft_source = None
    yoke_source = None
    yoke_writer = None
    through_cut_source = None
    patterned_source = None
    cylinder_source = None
    double_bore_source = None
    compact_cylinder = False
    compact_cut = False
    compact_patterned = False
    fresh_grid = False
    earlier_loft = False
    earlier_three_loft = False
    converting_loft = False
    if extension == "sldprt":
        from . import native_fresh_cut, native_fresh_cylinder, native_fresh_grid, native_fresh_patterned, native_patterned_cut_radius
        from . import native_loft_year_convert, native_through_cut_return, part_save_version
        from . import native_straight_weldment_save, native_weldment_frame_save

        part_version = part_save_version.plan(doc, target, part_year)
        from . import native_bearing_revolve_save, native_groove_sector_save, native_stepped_pad_save, native_tube_save
        sectors = [writer for writer in (native_bearing_revolve_save, native_groove_sector_save)
                   if doc.Meta.get(writer.MARKER)]
        if sectors:
            sector_writer, = sectors
            sector_source = _source(doc, "sldprt")
            _require(not target.exists() or target == sector_source or not target.samefile(sector_source),
                     "The destination is another link to the open revolved part")
        if doc.Meta.get(native_tube_save.MARKER):
            tube_source = _source(doc, "sldprt")
            _require(not target.exists() or target == tube_source or not target.samefile(tube_source),
                     "The destination is another link to the open tube part")
        if doc.Meta.get(native_stepped_pad_save.MARKER):
            stepped_source = _source(doc, "sldprt")
            _require(not target.exists() or target == stepped_source or not target.samefile(stepped_source),
                     "The destination is another link to the open stepped part")
        from . import native_d_profile_save, native_obround_bore_save, native_obround_author_profile
        from . import native_d_profile_author_profile
        from . import native_bearing_author_profile
        fresh_bearing = native_bearing_author_profile.candidate(doc)
        if fresh_bearing:
            _require(part_version == 17000, "Save the new 608 bearing as a SOLIDWORKS 2024 part")
        fresh_d_profile = native_d_profile_author_profile.candidate(doc)
        if fresh_d_profile:
            _require(part_version == 17000, "Save the new D-profile Pad as a SOLIDWORKS 2024 part")
        if doc.Meta.get(native_d_profile_save.MARKER):
            _require(part_version == 17000, "Save this D-profile Pad as a SOLIDWORKS 2024 part")
            d_profile_source = _source(doc, "sldprt")
            _require(not target.exists() or target == d_profile_source or not target.samefile(d_profile_source),
                     "The destination is another link to the open D-profile source")
        from . import native_obround_pocket_save, native_obround_pocket_state, native_obround_pattern_save
        from . import native_obround_pattern_author
        fresh_obround_pattern = native_obround_pattern_author.candidate(doc)
        if fresh_obround_pattern:
            _require(part_version == 17000, "Save this new obround pattern as a SOLIDWORKS 2024 part")
        fresh_obround = native_obround_author_profile.candidate(doc)
        obround_pocket = native_obround_pocket_save.fresh_candidate(doc)
        if fresh_obround:
            _require(part_version == 17000, "Save this new obround Pad as a SOLIDWORKS 2024 part")
        if doc.Meta.get(native_obround_pattern_save.MARKER):
            obround_marker = native_obround_pattern_save.MARKER
            obround_pattern = True
            _require(part_version == 17000, "Save this obround pattern as a SOLIDWORKS 2024 part")
        elif doc.Meta.get(native_obround_pocket_state.MARKER):
            obround_marker = native_obround_pocket_state.MARKER
            obround_pattern = len(native_obround_pocket_save.stack(_one_body(doc))) > 4
            obround_pocket = not obround_pattern
        elif doc.Meta.get(native_obround_bore_save.MARKER):
            obround_marker = native_obround_bore_save.MARKER
            obround_pocket = getattr(_one_body(doc).Tip, "TypeId", None) == "PartDesign::Pocket"
        if obround_pattern:
            _require(part_version == 17000, "Save this obround pattern as a SOLIDWORKS 2024 part")
        if obround_pocket:
            _require(part_version == 17000, "Save this face-mounted obround Pocket as a SOLIDWORKS 2024 part")
        if obround_marker:
            obround_source = _source(doc, "sldprt")
            if (target != obround_source and Path(os.path.normpath(target)) == Path(os.path.normpath(obround_source))
                    and target.is_file() and target.samefile(obround_source)):
                target = obround_source
            _require(not target.exists() or target == obround_source or not target.samefile(obround_source),
                     "The destination is another link to the open obround source.")
        from . import native_corner_pattern_append
        from . import native_corner_mirror, native_pattern_mirror_save, native_pattern_mirror_author
        from . import native_corner_two_direction_author
        fresh_two_direction = not fresh_obround_pattern and native_corner_two_direction_author.candidate(doc)
        if fresh_two_direction:
            _require(part_version == 17000, "Save this new two-direction Pocket pattern as a SOLIDWORKS 2024 part")
        fresh_pattern_mirror = not (fresh_obround_pattern or fresh_two_direction) and native_pattern_mirror_author.candidate(doc)
        if fresh_pattern_mirror:
            _require(part_version == 17000, "Save this new patterned Pocket Mirror as a SOLIDWORKS 2024 part")
        if doc.Meta.get(native_pattern_mirror_save.MARKER) and native_pattern_mirror_save.candidate(doc, _one_body(doc)):
            stack_source = _source(doc, "sldprt")
            _require(part_version == 17000, "Use SOLIDWORKS 2024 for this Pocket pattern")
            _require(not target.exists() or target == stack_source or not target.samefile(stack_source),
                     "The destination aliases the original Pocket pattern file")
        fresh_corner_mirror = native_corner_mirror.fresh_candidate(doc)
        if fresh_corner_mirror:
            _require(part_version == 17000, "Save this new Pocket Mirror as a SOLIDWORKS 2024 part")
        if doc.Meta.get(native_corner_mirror.MARKER) and getattr(_one_body(doc).Tip, "TypeId", None) == "PartDesign::Mirrored":
            corner_mirror_source = _source(doc, "sldprt")
            _require(part_version == 17000, "Save the Pocket Mirror as a SOLIDWORKS 2024 part")
        if doc.Meta.get(native_corner_pattern_append.MARKER) and native_corner_pattern_append.candidate(doc, _one_body(doc)):
            append_pattern_source = _source(doc, "sldprt")
            _require(part_version == 17000, "Save the linear pattern as a SOLIDWORKS 2024 part.")
            _require(not target.exists() or target == append_pattern_source or not target.samefile(append_pattern_source),
                     "The destination aliases the original pattern source.")
        if doc.Meta.get(native_corner_pocket_append.MARKER) and native_corner_pocket_append.candidate(doc, _one_body(doc)):
            append_corner_source = _source(doc, "sldprt")
            _require(part_version == 17000 and target.resolve() != append_corner_source.resolve()
                     and (not target.exists() or not target.samefile(append_corner_source)),
                     "Save the appended Pocket to a new SOLIDWORKS 2024 part.")
        if doc.Meta.get(native_straight_weldment_save.MARKER):
            weldment_source = _source(doc, "sldprt")
            _require(target.resolve() != weldment_source.resolve()
                     and (not target.exists() or not target.samefile(weldment_source)),
                     "Use a new file for the native structural member length edit.")
        if doc.Meta.get(native_weldment_frame_save.MARKER):
            frame_source = _source(doc, "sldprt")
            _require(target.resolve() != frame_source.resolve()
                     and (not target.exists() or not target.samefile(frame_source)),
                     "Use a new file for the native weldment frame dimension edit.")
        if doc.Meta.get(native_planar_split_save.MARKER):
            split_source = _source(doc, "sldprt")
            _require(target.resolve() != split_source.resolve()
                     and (not target.exists() or not target.samefile(split_source)),
                     "Use a new file for the native Split chamfer edit.")
        if doc.Meta.get(native_body_combine_save.MARKER):
            combine_source = _source(doc, "sldprt")
            _require(target.resolve() != combine_source.resolve()
                     and (not target.exists() or not target.samefile(combine_source)),
                     "Use a new file for the native Combine pad-depth edit.")
        if doc.Meta.get(native_combine_fillet_save.MARKER):
            combine_fillet_source = _source(doc, "sldprt")
            _require(target.resolve() != combine_fillet_source.resolve()
                     and (not target.exists() or not target.samefile(combine_fillet_source)),
                     "Use a new file for the native Combine and Fillet edit.")
        if doc.Meta.get(native_cylindrical_wrap_save.MARKER):
            wrap_source = _source(doc, "sldprt")
            _require(target.resolve() != wrap_source.resolve() and (not target.exists() or not target.samefile(wrap_source)),
                     "Use a new file for the native Wrap depth edit.")
        if doc.Meta.get(native_linear_grid_save.MARKER):
            grid_source = _source(doc, "sldprt")
            _require(target.resolve() != grid_source.resolve() and (not target.exists() or not target.samefile(grid_source)),
                     "Use a new file for the native pattern pitch edit.")
        compact_cylinder = native_fresh_cylinder.qualifies(doc, part_version)
        compact_cut = not compact_cylinder and native_fresh_cut.qualifies(doc, part_version)
        compact_patterned = not (compact_cylinder or compact_cut) and native_fresh_patterned.qualifies(doc, part_version)
        from . import native_loft_year_author
        from . import native_three_section_loft_author

        earlier_loft = native_loft_year_author.candidate(doc, part_version)
        earlier_three_loft = native_three_section_loft_author.can_author(doc, part_version)
        converting_loft = part_year not in (None, "source") and native_loft_year_convert.candidate(doc, part_version)
        fresh_grid = grid_source is None and native_fresh_grid.candidate(doc, part_version)
        if doc.Meta.get(native_shell_save.MARKER):
            shell_source = _source(doc, "sldprt")
            native_shell_save.require_new_destination(shell_source, target)
        appending_cut = native_bored_loft_author.append_candidate(doc)
        appending_fillet = native_bore_fillet_author.append_candidate(doc)
        if doc.Meta.get(loft_writer.MARKER) or appending_cut:
            loft_source = _source(doc, "sldprt")
            loft_writer.require_new_destination(loft_source, target)
        if doc.Meta.get(native_ujoint_shaft.MARKER):
            shaft_source = _source(doc, "sldprt")
            native_ujoint_shaft.require_new_destination(shaft_source, target)
        yoke_writer = next((module for module in (native_ujoint_yoke, native_ujoint_female_yoke)
                            if doc.Meta.get(module.MARKER)), None)
        if yoke_writer is not None:
            yoke_source = _source(doc, "sldprt")
            yoke_writer.require_new_destination(yoke_source, target)
        if doc.Meta.get(native_through_cut_return.MARKER):
            through_cut_source = _source(doc, "sldprt")
            _require(target.resolve() != through_cut_source.resolve()
                     and (not target.exists() or not target.samefile(through_cut_source)),
                     "Use a new file for the native through-cut edit to preserve the original source.")
        if (part_version in native_fresh_patterned.RELEASES and not compact_patterned
                and doc.Meta.get(native_patterned_cut_radius.MARKER)):
            patterned_source = _source(doc, "sldprt")
            _require(target.resolve() != patterned_source.resolve()
                     and (not target.exists() or not target.samefile(patterned_source)),
                     "Use a new file for the earlier-format patterned edit to preserve the original source.")
        for codec, year in ((native_cylinder_2022, 2022), (native_cylinder_2023, 2023), (native_cylinder_2024, 2024)):
            if doc.Meta.get(codec.MARKER):
                source = _source(doc, "sldprt")
                _require(target.resolve() != source.resolve() and (not target.exists() or not target.samefile(source)),
                         f"Use a new file for this edit so the original SOLIDWORKS {year} source is preserved.")
                if year == 2024:
                    cylinder_source = source
        if doc.Meta.get(native_double_bore.MARKER):
            double_bore_source = _source(doc, "sldprt")
            _require(target.resolve() != double_bore_source.resolve()
                     and (not target.exists() or not target.samefile(double_bore_source)),
                     "Use a new file for the native circular through-cut edit to preserve the original source.")
    if extension == "sldprt" and native_forming_recipient_save.remembered(doc):
        doc.recompute()

        def verify_formed_part(body, staged_path):
            part_save_version.validate(staged_path, part_version)
            return _same_solid(body, staged_path)

        native_forming_recipient_save.publish(doc, target, verify_formed_part)
        return
    if extension == "sldprt" and native_countersink.remembered(doc):
        source = _source(doc, "sldprt")
        _require(target.resolve() != source.resolve() and (not target.exists() or not target.samefile(source)),
                 "Use a new file for the native Countersink mouth edit")
    if extension == "sldprt" and native_counterbore_diameter.remembered(doc):
        source = _source(doc, "sldprt")
        _require(target.resolve() != source.resolve() and (not target.exists() or not target.samefile(source)),
                 "Use a new file for the native counterbore dimension edit")
    if extension == "sldprt" and doc.Meta.get(native_upper_block.MARKER):
        _require(target.resolve() != _source(doc, "sldprt").resolve(), "Use a new file for the native Upper Block pitch edit")
    if extension == "sldprt" and doc.Meta.get(native_body_position.MARKER):
        _require(target.resolve() != _source(doc, "sldprt").resolve(), "Use a new file for the native body translation")
    if extension == "sldprt" and doc.Meta.get(native_body_rotation.MARKER):
        source = _source(doc, "sldprt")
        _require(target.resolve() != source.resolve() and (not target.exists() or not target.samefile(source)),
                 "Use a new file for the native body rotation")
    if extension == "sldprt" and (doc.Meta.get(native_partial_revolve.MARKER) or doc.Meta.get(native_full_revolve.MARKER)):
        source = _source(doc, "sldprt")
        _require(target.resolve() != source.resolve() and (not target.exists() or not target.samefile(source)),
                 "Use a new file for the native revolve angle edit")
    if extension == "sldprt" and doc.Meta.get(native_composed_body.MARKER):
        _require(target.resolve() != _source(doc, "sldprt").resolve(), "Use a new file for the native composed body edit")
    if extension == "sldprt" and doc.Meta.get(native_selected_configuration.MARKER):
        _require(target.resolve() != _source(doc, "sldprt").resolve(), "Use a new file for the active configuration change")
    if extension == "sldprt" and doc.Meta.get(native_configured_cut.MARKER):
        _require(target.resolve() != _source(doc, "sldprt").resolve(), "Use a new file for the active configuration edit")
    if extension == "sldprt" and doc.Meta.get(native_tall_depth.MARKER):
        _require(target.resolve() != _source(doc, "sldprt").resolve(), "Use a new file for the native Tall depth edit")
    if extension == "sldprt" and doc.Meta.get(native_scale.MARKER):
        _require(target.resolve() != _source(doc, "sldprt").resolve(), "Use a new file for the native Scale edit")
    if extension == "sldprt" and doc.Meta.get(native_body_mirror.MARKER):
        _require(target.resolve() != _source(doc, "sldprt").resolve(), "Use a new file for the native Body Mirror edit")
    if extension == "sldprt" and doc.Meta.get(native_delete_patch.MARKER):
        _require(target.resolve() != _source(doc, "sldprt").resolve(), "Use a new file for the native Delete and Patch edit")
    writer = {"sldprt": _part, "prtdot": _part_template, "sldasm": _assembly,
              "asmdot": _assembly, "slddrw": _drawing, "drwdot": _drawing}[extension]
    doc.recompute()
    if extension == "sldasm" and (doc.Meta.get(native_nested_copy_save.MARKER)
                                  or doc.Meta.get(native_nested_copy_save.SAVED_MARKER)):
        native_nested_copy_save.write(doc, target, _cylinder_dimensions, _same_solid)
        return
    if extension=="sldasm" and doc.Meta.get(native_nested_layout.MARKER):
        native_nested_layout.write(doc,target,_cylinder_dimensions,_same_solid,_author_cylinder)
        return
    with TemporaryDirectory(prefix="freeworks-native-save-", dir=target.parent) as temp:
        staged = Path(temp)
        if tube_source is not None:
            tube_digest = native_tube_save.write(doc, _one_body(doc), tube_source, staged / target.name, part_version)
        elif sector_source is not None:
            sector_digest = sector_writer.write(
                doc, _one_body(doc), sector_source, staged / target.name, part_version, _same_solid)
        elif stepped_source is not None:
            stepped_digest = native_stepped_pad_save.write(
                doc, _one_body(doc), stepped_source, staged / target.name, part_version, _same_solid)
        elif fresh_bearing:
            from . import native_bearing_author
            native_bearing_author.write(doc, _one_body(doc), staged / target.name, _same_solid)
        elif fresh_d_profile:
            from . import native_d_profile_author
            native_d_profile_author.write(doc, _one_body(doc), staged / target.name, _same_solid)
        elif d_profile_source is not None:
            d_profile_state = native_d_profile_save.write(doc, _one_body(doc), d_profile_source,
                                                         staged / target.name, _same_solid)
        elif fresh_obround_pattern:
            native_obround_pattern_author.write(_one_body(doc), staged / target.name, _same_solid)
        elif obround_pattern:
            obround_state = native_obround_pattern_save.write(doc, _one_body(doc), obround_source,
                                                             staged / target.name, _same_solid)
        elif obround_pocket:
            obround_state = native_obround_pocket_save.write(doc, _one_body(doc), staged / target.name,
                                                            _same_solid, obround_source)
        elif obround_source is not None:
            obround_state = native_obround_bore_save.write(doc, _one_body(doc), obround_source,
                                                         staged / target.name, _same_solid)
        elif weldment_source is not None:
            native_straight_weldment_save.write(doc, weldment_source, staged / target.name)
        elif frame_source is not None:
            native_weldment_frame_save.write(doc, frame_source, staged / target.name)
        elif split_source is not None:
            native_planar_split_save.write(doc, _one_body(doc), split_source, staged / target.name)
        elif combine_source is not None and native_combine_fillet_append.candidate(doc):
            native_combine_fillet_append.write(doc, _one_body(doc), combine_source, staged / target.name)
        elif combine_source is not None:
            native_body_combine_save.write(doc, _one_body(doc), combine_source, staged / target.name)
        elif combine_fillet_source is not None and native_combine_fillet_remove.candidate(doc):
            native_combine_fillet_remove.write(doc, _one_body(doc), combine_fillet_source, staged / target.name)
        elif combine_fillet_source is not None:
            native_combine_fillet_save.write(doc, _one_body(doc), combine_fillet_source, staged / target.name)
        elif part_version == 17000 and native_fresh_combine.result_bodies(doc, fillet=True):
            native_fresh_combine_fillet.write(doc, staged / target.name)
        elif part_version == 17000 and native_fresh_combine.result_bodies(doc):
            native_fresh_combine.write(doc, staged / target.name)
        elif wrap_source is not None:
            native_cylindrical_wrap_save.write(doc, _one_body(doc), wrap_source, staged / target.name)
        elif fresh_obround:
            from . import native_obround_author
            native_obround_author.write(doc, _one_body(doc), staged / target.name, _same_solid)
        elif fresh_two_direction:
            native_corner_two_direction_author.write(doc, _one_body(doc), staged / target.name, _same_solid)
        elif fresh_pattern_mirror:
            native_pattern_mirror_author.write(doc, _one_body(doc), staged / target.name, _same_solid)
        elif stack_source is not None:
            stack_state = native_pattern_mirror_save.write(doc, _one_body(doc), stack_source, staged / target.name, _same_solid)
        elif corner_mirror_source is not None:
            corner_mirror_state = native_corner_mirror.write(doc, _one_body(doc), corner_mirror_source,
                                                            staged / target.name, _same_solid)
        elif fresh_corner_mirror:
            native_corner_mirror.write_fresh(doc, _one_body(doc), staged / target.name, _same_solid)
        elif append_pattern_source is not None:
            pattern_state = native_corner_pattern_append.write(doc, _one_body(doc), append_pattern_source,
                                                            staged / target.name, _same_solid)
        elif append_corner_source is not None:
            native_corner_pocket_append.write(doc, _one_body(doc), append_corner_source, staged / target.name, _same_solid)
        elif vertex_source is not None:
            _require(not target.exists() or target == vertex_source or not target.samefile(vertex_source),
                     "The destination aliases the vertex-selected source file")
            vertex_digest = native_vertex_pad.write(doc, _one_body(doc), vertex_source, staged / target.name)
        elif side_pad_source is not None:
            _require(not target.exists() or target == side_pad_source or not target.samefile(side_pad_source),
                     "The destination aliases the source Pad file")
            side_pad_digest = native_side_plane_rect_pad.write(
                doc, _one_body(doc), side_pad_source, staged / target.name, _same_solid)
        elif corner_source is not None:
            corner_state = native_corner_pocket.write(doc, _one_body(doc), corner_source, staged / target.name, _same_solid)
        elif grid_source is not None:
            native_linear_grid_save.write(doc, _one_body(doc), grid_source, staged / target.name)
        elif fresh_grid:
            native_fresh_grid.write(doc, staged / target.name, target)
        elif shell_source is not None:
            native_shell_save.write(doc, _one_body(doc), shell_source, staged / target.name)
        elif converting_loft:
            native_loft_year_convert.write(doc, _one_body(doc), loft_source, staged / target.name, part_version)
        elif appending_cut:
            native_bored_loft_author.append(doc, _one_body(doc), loft_source, staged / target.name)
        elif appending_fillet:
            native_bore_fillet_author.append(doc, _one_body(doc), loft_source, staged / target.name)
        elif loft_source is not None:
            loft_writer.write(doc, _one_body(doc), loft_source, staged / target.name)
        elif shaft_source is not None:
            native_ujoint_shaft.write(doc, _one_body(doc), shaft_source, staged / target.name)
        elif yoke_source is not None:
            yoke_writer.write(doc, _one_body(doc), yoke_source, staged / target.name)
        elif through_cut_source is not None:
            native_through_cut_return.write(doc, _one_body(doc), through_cut_source, staged / target.name, _same_solid)
        elif cylinder_source is not None:
            native_cylinder_2024.write(doc, _one_body(doc), cylinder_source, staged / target.name, _same_solid)
        elif double_bore_source is not None:
            native_double_bore.write(doc, _one_body(doc), double_bore_source, staged / target.name, _same_solid)
        elif patterned_source is not None:
            native_patterned_cut_radius.write_earlier(doc, _one_body(doc), patterned_source, staged / target.name,
                                                     _combined_fillet_dimensions, _same_solid, release=part_version)
        elif compact_cylinder:
            native_fresh_cylinder.write(doc, staged / target.name, target, release=part_version)
        elif compact_cut:
            native_fresh_cut.write(doc, staged / target.name, target, release=part_version)
        elif compact_patterned:
            native_fresh_patterned.write(doc, staged / target.name, target, release=part_version)
        elif earlier_loft:
            native_loft_year_author.write(doc, _one_body(doc), staged / target.name, part_version)
        elif earlier_three_loft:
            native_three_section_loft_author.write(doc, _one_body(doc), staged / target.name, release=part_version)
        elif extension == "sldasm" and doc.Meta.get(native_ujoint_bundle.MARKER):
            native_ujoint_bundle.stage(doc, staged, target, _same_solid)
        elif extension == "sldasm":
            writer(doc, staged / target.name, published_target=target)
        elif extension == "slddrw":
            from . import native_bore_drawing_save, native_detail_set, native_drawing_copy_refs, native_drawing_detail
            from . import native_drawing_diameter, native_drawing_section, native_drawing_sheets, native_patterned_drawing
            from . import native_front_drawing, native_front_right_drawing, native_front_top_drawing, native_grid_drawing
            from . import native_fresh_grid_drawing, native_patterned_drawing_authoring
            if doc.Meta.get(native_patterned_drawing.TOP_MARKER) or doc.Meta.get(native_patterned_drawing.PROJECTED_TOP_MARKER):
                from . import native_patterned_two_view_save

                native_patterned_two_view_save.write(doc, staged / target.name, target)
            elif doc.Meta.get(native_patterned_drawing.MARKER):
                from . import native_patterned_drawing_save

                native_patterned_drawing_save.write(doc, staged / target.name, target)
            elif doc.Meta.get(native_grid_drawing.MARKER):
                from . import native_grid_drawing_save

                native_grid_drawing_save.write(doc, staged / target.name, target)
            elif doc.Meta.get(native_bore_drawing_save.MARKER):
                native_bore_drawing_save.write(doc, staged / target.name, target)
            elif doc.Meta.get(native_drawing_sheets.MARKER):
                from . import native_drawing_sheets_save

                native_drawing_sheets_save.write(doc, _source(doc, "slddrw"), staged / target.name,
                                                 _cylinder_dimensions, _same_solid, _author_center_mark_cylinder)
            elif doc.Meta.get(native_detail_set.MARKER):
                from . import native_detail_set_save

                native_detail_set_save.write(doc, staged / target.name, target, _cylinder_dimensions, _same_solid)
            elif doc.Meta.get(native_drawing_section.MARKER):
                from . import native_drawing_section_save

                native_drawing_section_save.write(doc, staged / target.name, target, _cylinder_dimensions, _same_solid)
            elif doc.Meta.get(native_drawing_detail.MARKER):
                from . import native_drawing_detail_save

                native_drawing_detail_save.write(doc, staged / target.name, target, _cylinder_dimensions, _same_solid)
            elif doc.Meta.get(native_drawing_copy_refs.MARKER):
                from . import native_renamed_drawing_save

                native_renamed_drawing_save.write(doc, staged / target.name, target, _cylinder_dimensions, _same_solid)
            elif doc.Meta.get(native_drawing_diameter.MARKER):
                native_drawing_diameter.write(doc, staged / target.name, target, _cylinder_dimensions, _same_solid,
                                              _author_center_mark_cylinder)
            elif native_fresh_grid_drawing.candidate(doc):
                native_fresh_grid_drawing.write(doc, staged / target.name)
            elif native_patterned_drawing_authoring.matches_authoring(doc):
                native_patterned_drawing_authoring.write(doc, staged / target.name)
            elif doc.Meta.get(native_front_top_drawing.MARKER) or native_front_top_drawing.matches_authoring(doc):
                native_front_top_drawing.write(
                    doc, staged / target.name, target, _author_center_mark_cylinder, _cylinder_dimensions, _same_solid
                )
            elif native_front_right_drawing.matches_authoring(doc):
                native_front_right_drawing.write(
                    doc, staged / target.name, target, _author_cylinder, _cylinder_dimensions
                )
            elif native_front_drawing.matches_authoring(doc):
                native_front_drawing.write(
                    doc, staged / target.name, target, _author_cylinder, _cylinder_dimensions,
                    author_marked_part=_author_center_mark_cylinder,
                )
            else:
                writer(doc, staged / target.name)
        else:
            writer(doc, staged / target.name)
        if part_version is not None:
            part_save_version.validate(staged / target.name, part_version)
            part_save_version.validate_destination(target, part_version)
        if shell_source is not None:
            native_shell_save.require_new_destination(shell_source, target)
        if loft_source is not None:
            loft_writer.require_new_destination(loft_source, target)
        if shaft_source is not None:
            native_ujoint_shaft.require_new_destination(shaft_source, target)
        if yoke_source is not None:
            yoke_writer.require_new_destination(yoke_source, target)
        if pattern_state and append_pattern_source == target:
            _require(sha256(append_pattern_source.read_bytes()).hexdigest() == doc.Meta[native_corner_pattern_append.MARKER],
                     "The original pattern source changed while saving.")
        if stack_state and stack_source == target:
            _require(sha256(stack_source.read_bytes()).hexdigest() == doc.Meta[native_pattern_mirror_save.MARKER],
                     "The original patterned Pocket Mirror changed while saving")
        if obround_source is not None:
            _require(sha256(obround_source.read_bytes()).hexdigest() == doc.Meta[obround_marker],
                     "The native obround source changed while saving.")
        if d_profile_source is not None:
            _require(sha256(d_profile_source.read_bytes()).hexdigest() == doc.Meta[native_d_profile_save.MARKER],
                     "The native D-profile source changed while saving")
        if sector_source is not None:
            _require(sha256(sector_source.read_bytes()).hexdigest() == doc.Meta[sector_writer.MARKER],
                     "The original revolved part changed while saving")
        if stepped_source is not None:
            _require(sha256(stepped_source.read_bytes()).hexdigest() == doc.Meta[native_stepped_pad_save.MARKER],
                     "The original stepped part changed while saving")
        if tube_source is not None:
            _require(sha256(tube_source.read_bytes()).hexdigest() == doc.Meta[native_tube_save.MARKER],
                     "The configured tube source changed while saving")
        _publish(staged, target)
        if sector_digest and target == sector_source:
            doc.Meta = {**doc.Meta, sector_writer.MARKER: sector_digest}
        if tube_digest and target == tube_source:
            doc.Meta = {**doc.Meta, native_tube_save.MARKER: tube_digest}
        if stepped_digest and target == stepped_source:
            doc.Meta = {**doc.Meta, native_stepped_pad_save.MARKER: stepped_digest}
        if d_profile_state and target == d_profile_source:
            doc.Meta = {**doc.Meta, **d_profile_state}
        if obround_state and target == obround_source:
            metadata = dict(doc.Meta)
            if obround_pattern:
                metadata.pop(native_obround_pocket_state.MARKER, None)
                metadata.pop(native_obround_pocket_state.STATE, None)
            if obround_pocket:
                metadata.pop(native_obround_bore_save.MARKER, None)
                metadata.pop(native_obround_bore_save.STATE, None)
            doc.Meta = {**metadata, **obround_state}
        if stack_state and stack_source == target:
            doc.Meta = {**doc.Meta, **stack_state}
        if pattern_state and append_pattern_source == target:
            doc.Meta = {**doc.Meta, **pattern_state}
        if corner_mirror_state and corner_mirror_source.resolve() == target.resolve():
            doc.Meta = {**doc.Meta, **corner_mirror_state}
        if vertex_digest and vertex_source == target:
            doc.Meta = {**doc.Meta, native_vertex_pad.MARKER: vertex_digest}
        if side_pad_digest and side_pad_source == target:
            doc.Meta = {**doc.Meta, native_side_plane_rect_pad.MARKER: side_pad_digest}
        if corner_state and corner_source.resolve() == target.resolve():
            doc.Meta = {**doc.Meta, **corner_state}
