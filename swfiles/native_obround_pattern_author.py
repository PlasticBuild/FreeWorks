# SPDX-License-Identifier: LGPL-2.1-or-later
"""First native save of a measured obround Pad, blind Pocket, linear pattern and optional Mirror."""
from dataclasses import dataclass
from math import dist, isclose, isfinite

from .native_body_position import require
from .native_corner_pattern_append import check_pattern_options
from .native_corner_pocket_labels import _names
from .native_obround_author_profile import Profile, measure as measure_parent
from .native_obround_authored_outline import STANDARD_POINTS_MM, outline_roles
from .native_obround_hole_position import inside_straight_sides
from .native_obround_pattern_neutral import STOCK
from .native_obround_pocket_profile import PocketProfile, measure as measure_pocket, pattern_axis
from .native_pattern_mirror import is_pattern_mirror


@dataclass(frozen=True)
class PatternSpec:
    family: str
    parent: Profile
    pocket: PocketProfile
    pattern: str
    mirror: str | None
    pitch_mm: float
    outline_mm: tuple = STANDARD_POINTS_MM
    span_mm: float = 20.


def _stock_family(profile, mirrored):
    for family,(center,diameter,_) in STOCK.items():
        if dist(profile.center_mm,center)<1e-7 and abs(profile.diameter_mm-diameter)<1e-7:
            return family
    return "B" if mirrored else "A"


def candidate(doc):
    if doc.Meta.get("FreeWorksSourceKind"):
        return False
    bodies = [obj for obj in doc.RootObjects if obj.TypeId == "PartDesign::Body"]
    if len(bodies) != 1:
        return False
    group = list(bodies[0].Group)
    base_types = ["Sketcher::SketchObject", "PartDesign::Pad", "Sketcher::SketchObject",
                  "PartDesign::Pocket", "PartDesign::LinearPattern"]
    return (len(group) in (5,6) and [obj.TypeId for obj in group[:5]] == base_types
            and (len(group) == 5 or is_pattern_mirror(group[5]))
            and sorted(g.TypeId for g in group[0].Geometry) ==
                ["Part::GeomArcOfCircle"] * 2 + ["Part::GeomCircle"] + ["Part::GeomLineSegment"] * 2)


def describe(body):
    from swstyle.material import DEFAULT_UUID
    import Materials
    doc = body.Document
    require(candidate(doc), "Use a fresh obround Pad with its face-mounted Pocket and linear pattern")
    chain = list(body.Group)
    pattern = chain[4]
    mirror = chain[5] if len(chain) == 6 else None
    extra = {mirror.Name:{"Originals","MirrorPlane","GeometryPattern"}} if mirror else None
    roles, points, span = outline_roles(chain[0])
    parent = measure_parent(doc,body,following=chain[2:],permitted_properties=extra,outline_roles=roles)
    child = measure_pocket(body,following=chain[4:])
    _, pad, _, pocket = chain[:4]
    check_pattern_options(pattern)
    edge, reverse = pattern_axis(pad,[(*p,pad.Length.Value) for p in points[3:5]])
    require(body.Tip == chain[-1] and pattern.BaseFeature == pocket and list(pattern.Originals) == [pocket]
            and pattern.Occurrences == 2 and pattern.Occurrences2 == 1 and pattern.Direction
            and pattern.Direction[0] == pad and list(pattern.Direction[1]) == [edge] and pattern.Reversed == reverse
            and pattern.Mode in ("Spacing","Extent") and not pattern.ExpressionEngine and not pattern.Suppressed
            and pattern.Placement.isIdentity() and all(isclose(v,-1.,abs_tol=1e-10) for v in pattern.Spacings),
            "Select the original upper straight Pad edge for a two-instance +X pattern of the blind Pocket")
    material = Materials.MaterialManager().getMaterial(DEFAULT_UUID)
    for obj in chain[4:]:
        require(not obj.Label2 and obj.ShapeMaterial.UUID == DEFAULT_UUID
                and obj.ShapeMaterial.PhysicalProperties == material.PhysicalProperties,
                "Custom feature descriptions and materials are outside this native pattern writer")
    if mirror:
        plane, sub = mirror.MirrorPlane
        require(mirror.BaseFeature == pattern and list(mirror.Originals) == [pattern]
                and plane in body.Origin.OriginFeatures and getattr(plane,"Role","") == "XZ_Plane" and not any(sub)
                and not mirror.GeometryPattern and not mirror.ExpressionEngine and mirror.Placement.isIdentity()
                and not getattr(mirror,"Suppressed",False),
                "Select the pattern alone and the Body's XZ plane for this native Mirror")
    pitch = pattern.Offset.Value if pattern.Mode == "Spacing" else pattern.Length.Value
    require(isfinite(pitch) and pitch > 0, "Use a positive finite center spacing")
    require(dist(child.center_xy_mm,(3.,2.125)) < 1e-7, "Place the first circular blind Pocket at (3, 2.125)")
    _names([o.Label for o in chain] + ["Front Plane","Top Plane","Right Plane","Origin"])
    _names([parent.bore, parent.end_radius, parent.span])
    _names([child.diameter_name])
    return PatternSpec(_stock_family(parent,mirror is not None),parent,child,pattern.Label,mirror.Label if mirror else None,
                       pitch,points,span)


def build_spec(spec, leaf):
    """Build a complete native archive from an independently measured FreeCAD feature chain."""
    from pathlib import PureWindowsPath

    from .native_body_position import CONFIG
    from .native_corner_mirror_labels import document_stamp, model_leaf
    from .native_loft_author import _check_leaf, _encoders
    from .native_obround_pattern_dimensions import resize
    from .native_obround_pattern_labels import relabel
    from .native_obround_pattern_neutral import LEAF, PITCH, POCKET_DEPTH, POCKET_DIAMETER, build_streams
    from .native_obround_pocket_records import reframe_title
    from .native_obround_pocket_save import INDEX, MANAGER, _index

    _check_leaf(leaf)
    require(spec.family == _stock_family(spec.parent,spec.mirror is not None), "Unknown obround stock lineage")
    require(len(spec.outline_mm)==6 and all(len(point)==2 for point in spec.outline_mm)
            and isclose(dist(*spec.outline_mm[:2]),spec.span_mm,rel_tol=0,abs_tol=1e-8),
            "The six authored stock points must agree with the named lower rail dimension")
    center, diameter, height = STOCK[spec.family]
    inside_straight_sides(tuple(v/1000 for v in spec.parent.center_mm),spec.parent.diameter_mm/1000)
    require(isfinite(spec.parent.depth_mm) and dist(spec.pocket.center_xy_mm,(3.,2.125))<1e-7
            and isfinite(spec.pocket.diameter_mm) and spec.pocket.diameter_mm>0 and 0<spec.pocket.depth_mm<spec.parent.depth_mm,
            "The authored stock or Pocket differs from the measured native family")
    mirrored = spec.mirror is not None
    base = build_streams(spec.family, mirrored=mirrored)
    stock_changed = dist(spec.parent.center_mm,center)>1e-8 or abs(spec.parent.diameter_mm-diameter)>1e-8
    streams = resize(base, before_pitch_mm=PITCH, after_pitch_mm=spec.pitch_mm,
                     before_height_mm=height, after_height_mm=spec.parent.depth_mm,
                     before_depth_mm=POCKET_DEPTH, after_depth_mm=spec.pocket.depth_mm,
                     before_diameter_mm=POCKET_DIAMETER, after_diameter_mm=spec.pocket.diameter_mm,
                     stock_hole=(spec.parent.center_mm,spec.parent.diameter_mm) if stock_changed else None)
    streams = relabel(streams,spec)
    if any(dist(a,b)>1e-9 for a,b in zip(spec.outline_mm,STANDARD_POINTS_MM,strict=True)):
        from .native_obround_pattern_outline_records import resize_outline
        def metres(points):
            return tuple((x/1000,y/1000) for x,y in points)
        streams = resize_outline(streams,before_points_m=metres(STANDARD_POINTS_MM),
                                 after_points_m=metres(spec.outline_mm),
                                 after_span_m=spec.span_mm/1000,pitch_mm=spec.pitch_mm)
    renamed = model_leaf(streams,leaf)
    stem,renamed[CONFIG] = reframe_title(streams[CONFIG],renamed[CONFIG],solid_features=4 if mirrored else 3)
    require(stem == PureWindowsPath(LEAF).stem, "Unexpected internal native model title")
    codec = _encoders()
    manager = codec["manager"]
    owner = 52 if mirrored else 51
    configuration = manager["Configuration"](PureWindowsPath(leaf).stem,body_id=owner+52,producer_id=owner)
    renamed[MANAGER] = manager["encode"](configuration)
    stamp = document_stamp(streams)
    renamed[INDEX] = _index(streams[INDEX],leaf,stamp,stamp)
    return codec["build"](dict(sorted(renamed.items())))


def build(body, leaf):
    return build_spec(describe(body),leaf)


def write(body, target, same_solid):
    from .native_obround_pattern_save import definition
    from .native_obround_pocket_state import definition as stock_features, equivalent
    from .sldtree import read_tree

    spec = describe(body)
    with target.open("xb") as stream:
        stream.write(build_spec(spec, target.name))
    tree = read_tree(str(target))
    chain = definition(tree)
    parent, pocket = stock_features({**tree, "features": chain[:4]},expected_span_mm=spec.span_mm)
    expected = spec.parent
    upper,right,left,_,lower = chain[0]["sketch"]["segments"]
    written_points = (lower["start"],lower["end"],right["center"],upper["start"],upper["end"],left["center"])
    require([f["name"] for f in chain] == [o.Label for o in body.Group]
            and all(dist(native[:2],requested)<1e-8 for native,requested in zip(written_points,spec.outline_mm,strict=True))
            and (parent.end_radius, parent.bore, parent.span) == (expected.end_radius, expected.bore, expected.span)
            and dist(parent.center_mm, expected.center_mm) < 1e-7
            and abs(parent.depth_mm - expected.depth_mm) < 1e-7
            and abs(parent.diameter_mm - expected.diameter_mm) < 1e-7
            and equivalent(pocket, spec.pocket)
            and abs(chain[4]["D1Spacing"] - spec.pitch_mm) < 1e-7 and same_solid(body, target),
            "The authored native obround feature tree, dimensions or solid differ from FreeCAD")

