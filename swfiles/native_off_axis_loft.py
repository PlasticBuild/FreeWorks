# SPDX-License-Identifier: LGPL-2.1-or-later
"""Rebuild a measured SOLIDWORKS circular loft with off-axis profiles."""

from math import hypot, isfinite, tau
from hashlib import sha256
from struct import error as StructError, unpack_from
from pathlib import Path

import FreeCAD as App
import Part

from .native_loft_records import PARTITION, _unframe, near
from .native_loft_save import require_new_destination
from .sldtree import read_tree
from .sldtree.container import read_streams
from .sldtree.reader import MAX_FILE_SIZE
from .sw2fc import xt, xtgeom


RECIPE = "native_off_axis_loft"
MARKER = "FreeWorksNativeOffAxisLoftSourcePin"


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _source_profile(sketch, height):
    segments = sketch["sketch"]["segments"]
    circle, = segments
    return (*[axis / 1000 for axis in circle["center"][:2]], height / 1000, circle["radius"] / 1000)


def _recipe(payload, source_profiles):
    size, = unpack_from("<I", payload, 20)
    _require(12500 <= size <= 16200, "Unsupported off-axis Loft partition")
    raw, end = _unframe(payload, 0, "partition", size)
    delta_size, = unpack_from("<I", payload, end+20)
    _, tail = _unframe(payload, end, "deltas", delta_size)
    _require(tail == len(payload), "Unexpected off-axis Loft partition framing")
    transmit = xt.parse(raw, binary=True)
    counts = transmit.counts()
    _require(all(counts.get(kind) == count for kind, count in (
        ("BODY", 1), ("FACE", 3), ("PLANE", 2), ("CIRCLE", 2), ("B_SURFACE", 1), ("EDGE", 2),
        ("SP_CURVE", 4), ("TRIMMED_CURVE", 6),
    )), "Unexpected off-axis Loft topology")
    surface, = (entity for entity in transmit.nodes.values() if entity.name == "B_SURFACE")
    wall = transmit[surface["owner"]]
    _require(wall.name == "FACE" and wall["surface"] == surface.index, "The Loft wall does not own the spline")
    edges = sorted((entity for entity in transmit.nodes.values() if entity.name == "EDGE"),
                   key=lambda edge: transmit[edge["curve"]]["point_1"][2])

    for level, (edge, profile) in enumerate(zip(edges, source_profiles, strict=True)):
        trim = transmit[edge["curve"]]
        circle = transmit[trim["basis_curve"]]
        _require(trim.name == "TRIMMED_CURVE" and circle.name == "CIRCLE"
                 and near(abs(trim["parm_2"]-trim["parm_1"]), tau)
                 and all(near(real, decoded) for real, decoded in zip(
                     (*circle["centre"], circle["radius"]), profile, strict=True))
                 and circle["normal"] == [0., 0., 1.], "The Loft rim does not match the editable profile")
        first_fin = transmit[edge["fin"]]
        other_fin = transmit[first_fin["other"]]
        fins = (first_fin, other_fin)
        faces = {transmit[fin["loop"]]["face"]: fin for fin in fins}
        _require(len(faces) == 2 and wall.index in faces, "A Loft rim has lost its wall or cap")
        cap_index, = (key for key in faces if key != wall.index)
        cap = transmit[transmit[cap_index]["surface"]]
        _require(cap.name == "PLANE" and near(cap["pvec"][2], profile[2])
                 and cap["normal"] == [0., 0., 1.], "The Loft cap disagrees with its sketch")
        fin_trim = transmit[faces[wall.index]["curve"]]
        surface_curve = transmit[fin_trim["basis_curve"]]
        _require(surface_curve.name == "SP_CURVE" and surface_curve["surface"] == surface.index,
                 "Missing Loft wall parameter curve")
        boundary, _ = xtgeom.nurbs_curve(transmit, transmit[surface_curve["b_curve"]])
        uv0, uv1 = boundary.eval(fin_trim["parm_1"]), boundary.eval(fin_trim["parm_2"])
        _require(near(abs(uv1[0] - uv0[0]), 1.) and near(min(uv0[0], uv1[0]), 0.)
                 and all(near(value, level) for value in (uv0[1], uv1[1])),
                 "The saved trim does not span the complete Loft wall")

    spline, fields = xtgeom.nurbs_surface(transmit, surface)
    polynomial = (spline.pu, spline.nu) == (3, 66) and not spline.rational
    circular = (spline.pu, spline.nu) == (2, 9) and spline.rational and not fields["u_periodic"] and (
        spline.uknots == [0., .25, .5, .75, 1.] and spline.umult == [3, 2, 2, 2, 3])
    _require((polynomial or circular) and (spline.pv, spline.nv) == (1, 2)
             and fields["u_closed"] and not fields["v_closed"]
             and spline.ucurve.U[spline.pu] == 0. and spline.ucurve.U[-spline.pu-1] == 1.
             and spline.vknots == [0., 1.] and spline.vmult == [2, 2], "Unsupported circular Loft spline basis")

    # Parasolid approximates the cap circles with spline boundaries, with
    # a tolerance on each rim. Keep that measured surface correspondence.
    for level, ((cx, cy, z, radius), edge) in enumerate(zip(source_profiles, edges, strict=True)):
        tolerance = min(8 * edge["tolerance"], 2e-5)
        for i in range(129):
            x, y, height = spline.eval(i / 128, level)
            _require(near(z, height) and abs(hypot(x-cx, y-cy) - radius) <= tolerance,
                     "The Loft spline boundary differs from its measured circular rim")

    poles, weights = spline.poles_weights()
    normalized = [[], []]
    for row in poles:
        for level, (point, profile) in enumerate(zip(row, source_profiles, strict=True)):
            x, y, z = point
            cx, cy, height, radius = profile
            _require(all(isfinite(v) for v in point) and near(z, height), "Unmeasured Loft spline pole")
            normalized[level].append(((x-cx)/radius, (y-cy)/radius, 0.))
    recipe = normalized, spline.uknots, spline.umult
    if not circular:
        return recipe
    _require(all(near(a, b) and a > 0. and isfinite(a) for a, b in weights)
             and all(_matches(a, b) for a, b in zip(*normalized, strict=True)),
             "The rational Loft does not align the two circles")
    return (*recipe, [row[0] for row in weights])


def _solid(profiles, normalized, knots, multiples, weights=()):
    columns = [[App.Vector(cx + x*radius, cy + y*radius, z) for x, y, _ in profile]
               for (cx, cy, z, radius), profile in zip(profiles, normalized, strict=True)]
    spline = Part.BSplineSurface()
    arguments = (list(map(list, zip(*columns, strict=True))), list(multiples), [2, 2],
                 list(knots), [0., 1.], False, False, 2 if weights else 3, 1)
    if weights:
        spline.buildFromPolesMultsKnots(*arguments, [[w, w] for w in weights])
    else:
        spline.buildFromPolesMultsKnots(*arguments)
    _require(spline.isUClosed() and not spline.isVClosed(), "Loft spline boundary did not close")
    side = spline.toShape()
    caps = [Part.Face(Part.Wire(spline.vIso(v).toShape())) for v in (0., 1.)]
    shell = Part.Shell([side, *caps])
    shell.sewShape(1e-4)
    solid = Part.makeSolid(shell)
    if solid.Volume < 0:
        solid.reverse()
    _require(solid.isValid() and solid.isClosed() and len(solid.Solids) == 1 and len(solid.Faces) == 3,
             "The rebuilt off-axis Loft did not form one closed solid")
    return solid


def reference(path, tree):
    """Provide a closed reference and the feature's surface correspondence."""
    features = [item for item in tree["features"] if item["name"] not in ("Front Plane", "Top Plane", "Right Plane")]
    if [item["name"] for item in features] != ["Sketch1", "Plane1", "Sketch2", "Loft1"]:
        return None
    lower, datum, upper, loft = features
    if not loft.get("native_loft_profiles") or any(item.get("suppressed") for item in features):
        return None
    profiles = (_source_profile(lower, 0.), _source_profile(upper, datum["native_z_offset"]))
    if all(near(a, b) for a, b in zip(profiles[0][:2], profiles[1][:2], strict=True)):
        return None

    try:
        with Path(path).open("rb") as source:
            data = source.read(MAX_FILE_SIZE + 1)
        _require(0 < len(data) <= MAX_FILE_SIZE, "Unsupported off-axis Loft size")
        _, streams = read_streams(data)
        _require([name for name in streams if name.endswith("-Partition")] == [PARTITION]
                 and "_MO_VERSION_17000/History" in streams, "Expected a single 2024 Loft configuration")
        recipe = _recipe(streams[PARTITION], profiles)
        dimensions = [tuple(value * 1000 for value in entry) for entry in profiles]
        shape = _solid(dimensions, *recipe)
    except (OSError, ValueError, AttributeError, KeyError, StructError, Part.OCCError):
        return None
    loft[RECIPE] = recipe
    return shape


def _live_profile(sketch):
    circle, = sketch.Geometry
    _require(isinstance(circle, Part.Circle) and not sketch.getConstruction(0) and
             abs(circle.Axis.z - 1.) < 1e-8 and abs(circle.Center.z) < 1e-7,
             "Off-axis Loft needs a complete circle in each XY sketch")
    placement = sketch.Placement
    _require(placement.Rotation.isSame(App.Rotation(), 1e-8), "Off-axis Loft sketches must stay parallel to XY")
    center = placement.multVec(circle.Center)
    return center.x, center.y, center.z, circle.Radius


def remember(doc, path, tree):
    """Record the verified native source for the Save As route."""
    if RECIPE in tree["features"][-1]:
        from .native_loft_save import _source

        doc.Meta = {**doc.Meta, MARKER: sha256(_source(path)).hexdigest()}


def _profiles_from_tree(tree):
    first, plane, second, _ = tree["features"][-4:]
    return _source_profile(first, 0.), _source_profile(second, plane["native_z_offset"])


def _matches(left, right):
    return all(near(a, b) for a, b in zip(left, right, strict=True))


def _check_recipe(feature, recipe):
    columns, knots, multiples, *weights = recipe
    expected = weights[0] if weights else ()
    actual = getattr(feature, "Weights", ())
    _require(_matches(feature.Knots, knots) and list(feature.Multiplicities) == list(multiples)
             and len(actual) == len(expected) and _matches(actual, expected)
             and all(len(saved) == len(live) and all(_matches(tuple(a), b) for a, b in zip(live, saved, strict=True))
                     for live, saved in zip((feature.LowerPoles, feature.UpperPoles), columns, strict=True)),
             "The saved Loft profile alignment changed")


def write(doc, body, source, target):
    from . import native_loft_save, native_off_axis_loft_height

    native_loft_save.check_document(doc, body)
    data = native_loft_save._source(source)
    _require(sha256(data).hexdigest() == doc.Meta.get(MARKER), "The original off-axis Loft changed after Open")
    tree = read_tree(str(source))
    _require(tree and reference(source, tree) is not None, "The off-axis Loft source is unsupported")
    members = [obj for obj in body.Group
               if obj.Label not in ("Front Plane", "Top Plane", "Right Plane") or obj.TypeId != "PartDesign::Plane"]
    _require([obj.Label for obj in members] == ["Sketch1", "Plane1", "Sketch2", "Loft1"],
             "The off-axis Loft requires its original two sketches and offset datum")
    lower, datum, upper, loft = members
    _require(isinstance(loft.Proxy, OffAxisLoft) and body.Tip == loft
             and loft.Profile == lower and loft.Sections == [upper]
             and len(upper.AttachmentSupport) == 1 and upper.AttachmentSupport[0][0] == datum
             and upper.MapMode == "ObjectXY" and body.Placement.isIdentity() and loft.Placement.isIdentity()
             and loft.Shape.isValid() and not loft.Shape.isNull() and loft.Shape.isClosed(),
             "The live off-axis Loft has unsupported profile or body changes")
    _check_recipe(loft, tree["features"][-1][RECIPE])
    signatures = native_loft_save._tree_constraints(tree)
    native_loft_save._check_restored_constraints(body, signatures)
    original_lower, original_upper = _profiles_from_tree(tree)
    live_lower, live_upper = (tuple(value / 1000. for value in _live_profile(sketch)) for sketch in (lower, upper))
    _require(lower.Placement.isIdentity() and upper.AttachmentOffset.isIdentity()
             and near(upper.Placement.Base.x, 0.) and near(upper.Placement.Base.y, 0.),
             "Edit the circle centers inside the sketches and keep the original sketch placements")
    old = original_lower, original_upper
    new = live_lower, live_upper
    height = live_upper[2]
    _require(all(isfinite(value) for profile in new for value in profile)
             and near(live_lower[2], 0.) and height > 0 and not near(height, 0.)
             and near(height, datum.D1.Value / 1000.)
             and all(profile[3] > 0 and not near(profile[3], 0.) for profile in new),
             "Use positive circle radii and a positive upper sketch offset")
    _require(not _matches(live_lower[:2], live_upper[:2]),
             "The saved off-axis Loft needs distinct profile centers")
    new_data = data if all(_matches(a, b) for a, b in zip(old, new, strict=True)) else (
        native_off_axis_loft_height.rewrite(data, old, new))
    target.write_bytes(new_data)
    edited_tree = read_tree(str(target))
    _require(edited_tree is not None and reference(target, edited_tree) is not None,
             "Cannot reopen the off-axis Loft written by FreeWorks")
    _require(all(_matches(live, staged) for live, staged in zip(
                 (live_lower, live_upper), _profiles_from_tree(edited_tree), strict=True))
             and native_loft_save._tree_constraints(edited_tree) == signatures,
             "The off-axis Loft's native profile data did not match the FreeCAD feature")
    _check_recipe(loft, edited_tree["features"][-1][RECIPE])
    _require(native_loft_save._source(source) == data, "The original off-axis Loft changed during Save As")


class OffAxisLoft:
    """Parametric loft with the surface correspondence stored in the source part."""

    def __init__(self, feature, lower, upper, recipe):
        group = "Loft"
        feature.addProperty("App::PropertyLink", "Profile", group, "Lower circle sketch").Profile = lower
        feature.addProperty("App::PropertyLinkList", "Sections", group, "Upper circle sketch").Sections = [upper]
        bounds, knots, multiples, *weights = recipe
        for name, values in zip(("LowerPoles", "UpperPoles"), bounds, strict=True):
            feature.addProperty("App::PropertyVectorList", name, group, "Normalized saved surface poles")
            setattr(feature, name, [App.Vector(*point) for point in values])
            feature.setEditorMode(name, 2)
        feature.addProperty("App::PropertyFloatList", "Knots", group, "Saved surface knots").Knots = list(knots)
        feature.addProperty("App::PropertyIntegerList", "Multiplicities", group, "Saved surface knot multiplicities")
        feature.Multiplicities = list(multiples)
        feature.addProperty("App::PropertyFloatList", "Weights", group, "Saved rational surface weights")
        if weights:
            feature.Weights = weights[0]
        for name in ("Knots", "Multiplicities", "Weights"):
            feature.setEditorMode(name, 2)
        feature.Proxy = self

    def execute(self, feature):
        try:
            upper, = feature.Sections
            profiles = (_live_profile(feature.Profile), _live_profile(upper))
            _require(profiles[1][2] > profiles[0][2], "The upper Loft sketch must stay above the lower sketch")
            feature.Shape = _solid(profiles, (feature.LowerPoles, feature.UpperPoles),
                                   feature.Knots, feature.Multiplicities, getattr(feature, "Weights", ()))
        except (AttributeError, ValueError, Part.OCCError):
            feature.Shape = Part.Shape()
            raise

    def dumps(self):
        return None

    def loads(self, _state):
        pass

