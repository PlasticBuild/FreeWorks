# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read the actual profile and driving selections for a fresh single-hole obround Pad."""
from collections import Counter
from dataclasses import dataclass
from math import dist, isfinite, pi

from .native_body_position import require
from .native_corner_pocket_author import _check_feature
from .native_obround_hole_position import inside_straight_sides
from .native_pattern_mirror_save import _default_tree_rows


@dataclass(frozen=True)
class Profile:
    sketch: str
    pad: str
    end_radius: str
    bore: str
    span: str
    center_mm: tuple
    diameter_mm: float
    depth_mm: float


def candidate(doc):
    if doc.Meta.get("FreeWorksSourceKind"):
        return False
    bodies = [obj for obj in doc.RootObjects if obj.TypeId == "PartDesign::Body"]
    if len(bodies) != 1 or [obj.TypeId for obj in bodies[0].Group] != ["Sketcher::SketchObject", "PartDesign::Pad"]:
        return False
    return Counter(g.TypeId for g in bodies[0].Group[0].Geometry) == {
        "Part::GeomLineSegment": 2, "Part::GeomArcOfCircle": 2, "Part::GeomCircle": 1}


def _roles(sketch):
    # Directed endpoints also determine which real sketch endpoint each dimension owns.
    corners = {"lower": ((0,-5,0),(20,-5,0)), "upper": ((20,5,0),(0,5,0)),
               "right": ((20,-5,0),(20,5,0)), "left": ((0,5,0),(0,-5,0))}
    roles = {}
    for index, curve in enumerate(sketch.Geometry):
        require(not sketch.getConstruction(index), "The obround Pad requires five material profile curves")
        if curve.TypeId == "Part::GeomCircle":
            require(dist(curve.Axis,(0,0,1)) < 1e-9 and abs(curve.Center.z) < 1e-9,
                    "The through-hole circle must be in the XY sketch plane")
            kind = "hole"
        else:
            names = [key for key,(start,end) in corners.items()
                     if dist(curve.StartPoint,start) < 1e-7 and dist(curve.EndPoint,end) < 1e-7]
            require(len(names) == 1, "The native obround needs the original directed 20 mm sides and 5 mm end arcs")
            kind = names[0]
            if kind in ("lower", "upper"):
                require(curve.TypeId == "Part::GeomLineSegment", "Use straight lines for the two obround sides")
            else:
                cx = 20 if kind == "right" else 0
                outer = 25 if kind == "right" else -5
                require(curve.TypeId == "Part::GeomArcOfCircle" and abs(curve.Radius-5) < 1e-7
                        and dist(curve.Center,(cx,0,0)) < 1e-7 and dist(curve.Axis,(0,0,1)) < 1e-9
                        and abs(curve.LastParameter-curve.FirstParameter-pi) < 1e-8
                        and dist(curve.value((curve.FirstParameter+curve.LastParameter)/2),(outer,0,0)) < 1e-7,
                        "Both obround ends must be the outward 5 mm semicircles")
        require(kind not in roles, "Ambiguous original curve in the obround")
        roles[kind] = index
    require(roles.keys() == {"lower","upper","right","left","hole"}, "Incomplete obround sketch")
    return roles


def _drivers(sketch, roles):
    expected = {frozenset(((roles[a],2),(roles[b],1))) for a,b in
                (("lower","right"), ("right","upper"), ("upper","left"), ("left","lower"))}
    selection = {"Distance": (roles["lower"],1,roles["lower"],2), "Radius": (roles["right"],0,-2000,0),
                 "Diameter": (roles["hole"],0,-2000,0)}
    labels = {}
    for i, constraint in enumerate(sketch.Constraints):
        kind = constraint.Type
        require(constraint.IsActive and not sketch.getVirtualSpace(i), "Each obround sketch constraint must be active")
        a, p, b, q = constraint.First, constraint.FirstPos, constraint.Second, constraint.SecondPos
        if kind == "Coincident":
            ends = frozenset(((a,p),(b,q)))
            require(not constraint.Name and ends in expected, "The obround must retain its four shared endpoints")
            expected.remove(ends)
            continue
        require(kind in selection and kind not in labels and selection[kind] == (a,p,b,q)
                and sketch.getDriving(i), "An obround dimension has a different driving selection")
        default_position = 0 if kind == "Distance" else 10
        require(sketch.getLabelPosition(i) == default_position and sketch.getLabelDistance(i) == 10,
                "The native obround does not support a custom dimension label position")
        labels[kind] = constraint.Name
    require(not expected and labels.keys() == selection.keys(), "Incomplete obround dimensional constraints")
    # SOLIDWORKS requires a name for each driving dimension. Keep every explicit
    # FreeCAD name and number only the unnamed dimensions within their sketch.
    used = {name.casefold() for name in labels.values() if name}
    for ordinal, kind in enumerate(("Distance", "Radius", "Diameter"), 1):
        if not labels[kind]:
            while f"d{ordinal}" in used:
                ordinal += 1
            labels[kind] = f"D{ordinal}"
            used.add(labels[kind].casefold())
    return labels


def measure(doc, body, *, following=(), permitted_properties=None, outline_roles=None):
    import Materials
    from swstyle.material import DEFAULT_UUID
    group = list(body.Group)
    require(not doc.Meta.get("FreeWorksSourceKind") and len(group) == 2+len(following)
            and [o.TypeId for o in group[:2]] == ["Sketcher::SketchObject","PartDesign::Pad"]
            and group[2:] == list(following), "Use the original five-curve obround sketch and blind Pad")
    sketch, pad = group[:2]
    display = set(_default_tree_rows(doc, body))
    require([o for o in doc.RootObjects if o.Name not in display] == [body] and body.Tip == group[-1]
            and body.Placement.isIdentity() and not body.BaseFeature and pad.BaseFeature is None,
            "The obround must be the only body with its original Pad")
    default = Materials.MaterialManager().getMaterial(DEFAULT_UUID)
    for obj in (body, sketch, pad):
        require(not obj.Label2 and obj.ShapeMaterial.UUID == DEFAULT_UUID
                and obj.ShapeMaterial.PhysicalProperties == default.PhysicalProperties,
                "The current obround writer cannot preserve a custom description or material")
    _check_feature(pad, sketch, permitted_properties=permitted_properties)
    require(pad.SideType == "One side" and not pad.Suppressed and not pad.ReferenceAxis and pad.Refine
            and isfinite(pad.Length.Value) and pad.Length.Value > 0, "Use an ordinary one-sided blind obround Pad")
    supports = sketch.AttachmentSupport
    standard_xy = len(supports) == 1 and supports[0][0] in body.Origin.OriginFeatures and (
        getattr(supports[0][0], "Role", "") == "XY_Plane" and not any(supports[0][1])
        and sketch.MapMode in ("ObjectXY","FlatFace"))
    require((standard_xy or (not supports and sketch.MapMode == "Deactivated")) and sketch.Placement.isIdentity()
            and sketch.AttachmentOffset.isIdentity() and not sketch.MapReversed and sketch.MapPathParameter == 0
            and not sketch.ExpressionEngine and not sketch.ExternalGeometry,
            "Use an untransformed XY sketch with local geometry and dimensions")
    roles = _roles(sketch) if outline_roles is None else outline_roles
    names = _drivers(sketch, roles)
    circle = sketch.Geometry[roles["hole"]]
    center = (circle.Center.x, circle.Center.y)
    diameter = 2*circle.Radius
    inside_straight_sides(tuple(v/1000 for v in center), diameter/1000)
    return Profile(sketch.Label, pad.Label, names["Radius"], names["Diameter"], names["Distance"],
                   center, diameter, pad.Length.Value)

