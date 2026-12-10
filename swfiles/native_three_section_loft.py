# SPDX-License-Identifier: LGPL-2.1-or-later
"""Rebuild the measured coaxial SOLIDWORKS Loft through three circular sections."""

from hashlib import sha256
from math import hypot, isclose, isfinite
from struct import error as StructError, unpack_from

import FreeCAD as App
import Part

from .native_loft_records import PARTITION, _unframe, require
from . import native_loft_save as common
from .native_loft_save import require_new_destination
from .native_off_axis_loft import _live_profile, _source_profile
from .part_save_version import format_from_streams
from .sldtree import read_tree
from .sldtree.container import read_streams
from .sldtree.loft_profiles import LOFT_RELEASES
from .sw2fc import xt, xtgeom


RECIPE = "native_three_section_loft"
MARKER = "FreeWorksNativeThreeSectionLoftSourcePin"
NAME_ORDER = ("Sketch1", "Plane1", "Sketch2", "Plane2", "Sketch3", "Loft1")


def _section_knot(profiles):
    z = [p[2] for p in profiles]
    radii = [p[3] for p in profiles]
    require(all(isfinite(h) for h in z) and z[0] < z[1] < z[2]
            and all(isfinite(r) and r > 0 for r in radii), "Loft needs three ordered, positive circular profiles")
    before = hypot(z[1] - z[0], radii[1] - radii[0])
    after = hypot(z[2] - z[1], radii[2] - radii[1])
    knot = before / (before + after)
    require(0. < knot < 1., "The three Loft profiles are too far apart to interpolate")
    return knot


def _interpolate(knot, start, middle, finish):
    # Natural cubic interpolation in chord-length parameter, with zero
    # second derivative at both endpoints. This is the five-pole form
    # with one simple interior knot.
    remaining = 1. - knot
    first = (middle - start) / knot
    second = (finish - middle) / remaining
    change = (second - first) / 2.
    lower = start + knot / 3. * (first - knot * change)
    upper = finish - remaining / 3. * (second + remaining * change)
    return start, lower, lower + (lower - start) / knot, upper, finish


def _surface_poles(profiles, rings):
    knot = _section_knot(profiles)
    height = _interpolate(knot, *(p[2] for p in profiles))
    radii = [p[3] for p in profiles]
    poles = []
    for row in zip(*rings, strict=True):
        x, y = ([point[axis] * radius for point, radius in zip(row, radii, strict=True)] for axis in (0, 1))
        poles.append(list(zip(_interpolate(knot, *x), _interpolate(knot, *y), height, strict=True)))
    return knot, poles


def _solid(profiles, rings, knots, multiples):
    knot, poles = _surface_poles(profiles, rings)
    sheet = Part.BSplineSurface()
    sheet.buildFromPolesMultsKnots(
        [[App.Vector(*point) for point in row] for row in poles],
        list(multiples), [4, 1, 4], list(knots), [0., knot, 1.], False, False, 3, 3)
    require(sheet.isUClosed() and not sheet.isVClosed(), "The three-profile Loft wall did not close")
    caps = [Part.Face(Part.Wire(sheet.vIso(v).toShape())) for v in (0., 1.)]
    shell = Part.Shell([sheet.toShape(), *caps])
    shell.sewShape(1e-4)
    solid = Part.makeSolid(shell)
    if solid.Volume < 0:
        solid.reverse()
    require(solid.isValid() and solid.isClosed() and len(solid.Solids) == 1 and len(solid.Faces) == 3,
            "The three-profile Loft did not form one closed solid")
    return solid


def _close(a, b):
    return isclose(a, b, rel_tol=1e-10, abs_tol=1e-12)


def _recipe(payload, profiles):
    size, = unpack_from("<I", payload, 20)
    require(0 < size <= 20000, "Unexpected three-profile Loft partition size")
    raw, end = _unframe(payload, 0, "partition", size)
    delta_size, = unpack_from("<I", payload, end + 20)
    _, tail = _unframe(payload, end, "deltas", delta_size)
    require(tail == len(payload), "Unexpected three-profile Loft partition framing")
    transmit = xt.parse(raw, binary=True)
    counts = transmit.counts()
    require(all(counts.get(name) == count for name, count in (
        ("BODY", 1), ("FACE", 3), ("CIRCLE", 2), ("B_SURFACE", 1),
        ("PLANE", 2), ("EDGE", 2), ("SP_CURVE", 4), ("TRIMMED_CURVE", 6),
    )), "Unexpected three-profile Loft topology")
    section_rims = sorted((n for n in transmit.nodes.values() if n.name == "CIRCLE"),
                          key=lambda n: n["centre"][2])
    for rim, profile in zip(section_rims, (profiles[0], profiles[2]), strict=True):
        require(rim["normal"] == [0., 0., 1.] and all(_close(a, b) for a, b in zip(
            (*rim["centre"], rim["radius"]), profile, strict=True)), "The Loft rim does not match its sketch")
    surface, = (n for n in transmit.nodes.values() if n.name == "B_SURFACE")
    owner = transmit[surface["owner"]]
    require(owner.name == "FACE" and owner["surface"] == surface.index, "Unexpected three-profile Loft wall owner")
    spline, fields = xtgeom.nurbs_surface(transmit, surface)
    require((spline.pu, spline.pv, spline.nv) == (3, 3, 5) and not spline.rational
            and fields["u_periodic"] and fields["u_closed"] and not fields["v_closed"]
            and len(spline.vknots) == 3 and spline.vknots[::2] == [0., 1.]
            and spline.vmult == [4, 1, 4], "Unsupported three-profile Loft spline basis")
    poles, _ = spline.poles_weights()
    knot = spline.vknots[1]
    remaining = 1. - knot
    middle_weights = (remaining * remaining, 2 * knot * remaining, knot * knot)
    rings = [
        [(row[0][0] / profiles[0][3], row[0][1] / profiles[0][3]) for row in poles],
        [tuple(sum(p[axis] * w for p, w in zip(row[1:4], middle_weights, strict=True)) / profiles[1][3]
               for axis in (0, 1)) for row in poles],
        [(row[-1][0] / profiles[2][3], row[-1][1] / profiles[2][3]) for row in poles],
    ]
    calculated_knot, expected = _surface_poles(profiles, rings)
    require(_close(calculated_knot, knot) and all(
        all(_close(a, b) for a, b in zip(actual, point, strict=True))
        for row, other in zip(poles, expected, strict=True)
        for actual, point in zip(row, other, strict=True)),
        "The native Loft does not use the measured section interpolation")
    begin, finish = spline.ucurve.U[spline.pu], spline.ucurve.U[-spline.pu-1]
    for v, profile in zip((0., knot, 1.), profiles, strict=True):
        for sample in range(129):
            x, y, z = spline.eval(begin + (finish - begin) * sample / 128, v)
            require(abs(z - profile[2]) < 1e-10 and abs(hypot(x, y) - profile[3]) < 2e-5,
                    "The Loft surface does not pass through the circular sections")
    return rings, spline.uknots, spline.umult


def reference(path, tree):
    """Return a solid only after checking the saved poles against all three profiles."""
    features = tree["features"][-6:]
    if [f["type"] for f in features] != [
        "ProfileFeature", "RefPlane", "ProfileFeature", "RefPlane", "ProfileFeature", "Blend",
    ]:
        return None
    lower, middle_plane, middle, upper_plane, upper, loft = features
    if (not loft.get("native_loft_profiles")
            or loft["parents"] != [f["name"] for f in (lower, middle, upper)]
            or any(f.get("suppressed") for f in features)):
        return None
    try:
        profiles = _profiles(features)
        require(all(p[:2] == (0., 0.) for p in profiles), "The measured Loft sections must be coaxial")
        _, streams = read_streams(common._source(path))
        release = format_from_streams(streams)
        require([name for name in streams if name.endswith("-Partition")] == [PARTITION]
                and release in LOFT_RELEASES and f"_MO_VERSION_{release}/History" in streams,
                "Expected one measured Loft configuration")
        recipe = _recipe(streams[PARTITION], profiles)
        shape = _solid([tuple(value * 1000 for value in profile) for profile in profiles], *recipe)
    except (ValueError, KeyError, OSError, AttributeError, StructError, Part.OCCError):
        return None
    loft[RECIPE] = recipe
    return shape


def _profiles(features):
    lower, mid_datum, middle, upper_datum, upper, _ = features
    return (_source_profile(lower, 0.), _source_profile(middle, mid_datum["native_z_offset"]),
            _source_profile(upper, upper_datum["native_z_offset"]))


def remember(doc, path, tree):
    if RECIPE in tree["features"][-1]:
        payload = common._source(path)
        doc.Meta = {**doc.Meta, MARKER: sha256(payload).hexdigest()}


def _check_recipe(feature, recipe):
    rings, knots, multiples = recipe
    require(list(feature.Multiplicities) == multiples and len(feature.Knots) == len(knots)
            and all(_close(a, b) for a, b in zip(feature.Knots, knots, strict=True)),
            "The original three-profile knot basis changed")
    for name, points in zip(ThreeSectionLoft.POLE_PROPERTIES, rings, strict=True):
        actual = getattr(feature, name)
        require(len(actual) == len(points) and all(_close(a.x, x) and _close(a.y, y) and _close(a.z, 0.)
                for a, (x, y) in zip(actual, points, strict=True)), "The three-profile alignment changed")


def _radial_poles(profiles):
    return _interpolate(_section_knot(profiles), *(p[3] for p in profiles))


def _largest_at_base(profiles):
    radii = _radial_poles(profiles)
    return min(radii) > 0. and max(radii) == radii[0]


def _measure_imported(doc, body, source, tree):
    common.check_document(doc, body)
    require(tree is not None and reference(source, tree) is not None, "The native three-profile Loft is unverified")
    features = tree["features"][-6:]
    members = [o for o in body.Group if not (o.TypeId == "PartDesign::Plane"
               and o.Label in ("Front Plane", "Top Plane", "Right Plane"))]
    require(tuple(o.Label for o in members) == tuple(f["name"] for f in features) == NAME_ORDER
            and body.Placement.isIdentity(), "Use the original three-profile Loft timeline")
    lower, mid_datum, middle, top_datum, upper, loft = members
    sketches = (lower, middle, upper)
    require(isinstance(loft.Proxy, ThreeSectionLoft) and body.Tip == loft and loft.Placement.isIdentity()
            and loft.Profile == lower and loft.Sections == [middle, upper]
            and lower.Placement.isIdentity() and all(
                sketch.MapMode == "ObjectXY" and sketch.AttachmentOffset.isIdentity()
                and len(sketch.AttachmentSupport) == 1 and sketch.AttachmentSupport[0][0] == datum
                and _close(sketch.Placement.Base.z, datum.D1.Value)
                for sketch, datum in zip(sketches[1:], (mid_datum, top_datum), strict=True)),
            "Retain the original Loft section and datum links")
    require(all(common.profile_constraints(sketch) == (
                bool(record["sketch"].get("native_circle_center_on_origin")), False)
                for sketch, record in zip(sketches, features[::2], strict=True)),
            "Retain the original free-radius Loft sketch constraints")
    recipe = features[-1][RECIPE]
    _check_recipe(loft, recipe)
    old = _profiles(features)
    live = tuple(tuple(v / 1000. for v in _live_profile(s)) for s in sketches)
    require(all(_close(a, b) for before, after in zip(old, live, strict=True)
                for a, b in zip(before[:2], after[:2], strict=True)),
            "Native three-profile Save As requires the original coaxial sketch centers")
    new = tuple(tuple(a if _close(a, b) else b for a, b in zip(before, after, strict=True))
                for before, after in zip(old, live, strict=True))
    require(min(_radial_poles(old)) > 0. and min(_radial_poles(new)) > 0.,
            "The Loft radial interpolation must stay clear of the axis")
    return old, new, recipe


def verify_staged(body, target, profiles):
    result = read_tree(str(target))
    solid = result and reference(target, result)
    require(solid is not None and all(
        _close(a, b) for left, right in zip(profiles, _profiles(result["features"][-6:]), strict=True)
        for a, b in zip(left, right, strict=True)) and common._match(body.Shape, solid),
        "The staged three-profile Loft differs from the live part")
    _check_recipe(body.Tip, result["features"][-1][RECIPE])
    return result


def write(doc, body, source, target):
    """Save the original profile radii and datum offsets with updated values."""
    from . import native_three_section_loft_records

    original = common._source(source)
    require(sha256(original).hexdigest() == doc.Meta.get(MARKER), "The original three-profile Loft changed after Open")
    old, new, recipe = _measure_imported(doc, body, source, read_tree(str(source)))
    changed = original
    if old != new:
        wall_bounds = not (_largest_at_base(old) and _largest_at_base(new))
        changed = native_three_section_loft_records.rewrite(
            original, old, new, _surface_poles(new, recipe[0]), wall_bounds=wall_bounds)
    target.write_bytes(changed)
    verify_staged(body, target, new)
    require(common._source(source) == original, "The original three-profile Loft changed during Save As")


class ThreeSectionLoft:
    """Editable parametric solid through the three original sketches."""

    POLE_PROPERTIES = ("LowerPoles", "MiddlePoles", "UpperPoles")

    def __init__(self, feature, sections, recipe):
        rings, knots, multiples = recipe
        group = "Loft"
        feature.addProperty("App::PropertyLink", "Profile", group, "Lower circle sketch").Profile = sections[0]
        feature.addProperty("App::PropertyLinkList", "Sections", group, "Middle and upper circle sketches")
        feature.Sections = sections[1:]
        for name, ring in zip(self.POLE_PROPERTIES, rings, strict=True):
            feature.addProperty("App::PropertyVectorList", name, group, "Native unit-circle spline poles")
            setattr(feature, name, [App.Vector(x, y, 0.) for x, y in ring])
            feature.setEditorMode(name, 2)
        feature.addProperty("App::PropertyFloatList", "Knots", group, "Native circular spline knots").Knots = list(knots)
        feature.addProperty("App::PropertyIntegerList", "Multiplicities", group, "Native circular knot multiplicities")
        feature.Multiplicities = list(multiples)
        for name in ("Knots", "Multiplicities"):
            feature.setEditorMode(name, 2)
        feature.Proxy = self

    def execute(self, feature):
        try:
            profiles = [_live_profile(sketch) for sketch in (feature.Profile, *feature.Sections)]
            require(len(profiles) == 3 and all(
                abs(profile[0]) < 1e-8 and abs(profile[1]) < 1e-8 for profile in profiles),
                "The original three circle sketches must stay on the same axis")
            rings = [[(pole.x, pole.y) for pole in getattr(feature, name)] for name in self.POLE_PROPERTIES]
            feature.Shape = _solid(profiles, rings, feature.Knots, feature.Multiplicities)
        except (ValueError, AttributeError, Part.OCCError):
            feature.Shape = Part.Shape()
            raise

    def dumps(self):
        return None

    def loads(self, _state):
        pass
