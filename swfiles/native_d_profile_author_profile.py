# SPDX-License-Identifier: LGPL-2.1-or-later
"""Qualify an independently modeled vertical-chord sketch before generating its native Pad."""
from math import isclose, isfinite

from .native_body_position import require
from .native_corner_pocket_author import _check_feature
from .native_pattern_mirror_save import _default_tree_rows


def candidate(doc):
    if doc.Meta.get("FreeWorksSourceKind"):
        return False
    bodies = [obj for obj in doc.RootObjects if obj.TypeId == "PartDesign::Body"]
    if len(bodies) != 1:
        return False
    items = bodies[0].Group
    return ([o.TypeId for o in items] == ["Sketcher::SketchObject", "PartDesign::Pad"]
            and [g.TypeId for g in items[0].Geometry] == ["Part::GeomLineSegment", "Part::GeomArcOfCircle"]
            and {c.Type for c in items[0].Constraints if c.Name} == {"Radius", "Distance"})


def _standard_constraints(sketch):
    """Match the two driven dimensions and five positioning rules of a regular minor circular segment."""
    constraints = sketch.Constraints
    require(len(constraints) == 7 and all(c.IsActive for c in constraints),
            "The D-profile sketch has additional or inactive constraints")
    def one(kind, **references):
        matches = [i for i,c in enumerate(constraints) if c.Type == kind and
                   all(getattr(c, key) == value for key, value in references.items())]
        require(len(matches) == 1, "Unexpected D-profile constraint attachment")
        return matches[0]
    for point in (1, 2):
        one("Coincident", First=0, FirstPos=point, Second=1, SecondPos=point)
    one("Vertical", First=0)
    one("PointOnObject", First=0, FirstPos=1, Second=-2)
    anchor = one("DistanceY", First=0, FirstPos=1)
    radial = one("Radius", First=1)
    length = one("Distance", First=0, FirstPos=1, Second=0, SecondPos=2)
    require(all(sketch.getDriving(i) for i in (anchor, radial, length)),
            "The lower endpoint, radius and chord must be driving dimensions")
    return radial, length, sketch.getDatum(anchor).Value


def measure(doc, body):
    import FreeCAD as App
    import Materials
    from swstyle.material import DEFAULT_UUID
    from .native_d_profile_constraints import _points, _same, _slots

    require(candidate(doc), "Expected an independently modeled D-profile sketch followed by a blind Pad")
    sketch, pad = body.Group
    visible = set(_default_tree_rows(doc, body))
    require([o for o in doc.RootObjects if o.Name not in visible] == [body] and body.Tip == pad
            and body.Placement.isIdentity() and not body.BaseFeature and not pad.BaseFeature,
            "The D-profile Pad must be the only solid and feature in its body")
    material = Materials.MaterialManager().getMaterial(DEFAULT_UUID)
    require(all(not o.Label2 and o.ShapeMaterial.UUID == DEFAULT_UUID and
                o.ShapeMaterial.PhysicalProperties == material.PhysicalProperties for o in (body, sketch, pad)),
            "Custom material and description are outside the D-profile layout")
    extra = {sketch.Name: ("FreeWorksNativeDProfile",)} if getattr(sketch, "FreeWorksNativeDProfile", False) else None
    _check_feature(pad, sketch, permitted_properties=extra)
    require(pad.SideType == "One side" and isfinite(pad.Length.Value) and pad.Length.Value > 0
            and not pad.Suppressed and pad.Refine and not pad.ReferenceAxis, "Use a forward blind Pad of positive length")
    supports = sketch.AttachmentSupport
    xy = (len(supports) == 1 and supports[0][0] in body.Origin.OriginFeatures
          and getattr(supports[0][0], "Role", "") == "XY_Plane" and not any(supports[0][1])
          and sketch.MapMode in ("ObjectXY", "FlatFace"))
    require((xy or (not supports and sketch.MapMode == "Deactivated")) and sketch.Placement.isIdentity()
            and sketch.AttachmentOffset.isIdentity() and not sketch.MapReversed and sketch.MapPathParameter == 0
            and not sketch.ExpressionEngine and not sketch.ExternalGeometry and sketch.FullyConstrained,
            "Use a fully constrained local XY sketch")
    if sketch.ConstraintCount == 9:
        line, arc, radial, length, branches, y = _slots(sketch)
        require((line, arc) == (0, 1), "The chord must precede the circular arc")
    else:
        radial, length, y = _standard_constraints(sketch)
        branches = None
    radius, chord = (sketch.getDatum(i).Value for i in (radial, length))
    rows = sketch.Constraints
    require(y == -10 and {i for i,c in enumerate(rows) if c.Name} == {radial, length}
            and (not branches or rows[branches[0]].IsActive == (chord != 2 * radius)),
            "Expected a fixed lower endpoint with only the arc radius and chord length named")
    low, mid, high = _points(radius, chord, y)
    line, arc = sketch.Geometry
    require(not sketch.getConstruction(0) and not sketch.getConstruction(1)
            and _same(line.StartPoint, low) and _same(line.EndPoint, high)
            and _same(arc.StartPoint, low) and _same(arc.EndPoint, high) and _same(arc.Axis, App.Vector(0,0,1))
            and isclose(arc.Radius, radius, abs_tol=1e-7, rel_tol=0)
            and _same(arc.value((arc.FirstParameter + arc.LastParameter) / 2), mid),
            "The two driving dimensions must define the right-hand D-profile")
    return (sketch.Label, pad.Label, rows[radial].Name, rows[length].Name), (radius, chord)

