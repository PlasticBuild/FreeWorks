# SPDX-License-Identifier: LGPL-2.1-or-later
"""Recognize a new FreeCAD 608 bearing that matches the project-authored native model exactly.

The native records come from the independent blank-template master (native_bearing_author). Its
sketch was built with the same eighteen lines, four midpoints and six drivers that
native_bearing_profile rebuilds in Sketcher; only its two construction guides differ from the
research model (18.25 mm and 28 mm). A document is written only when every line, point,
constraint, label and the full turn match that master, so the saved file says what FreeCAD shows.
"""
from math import isclose

from .native_body_position import require

SKETCH = "Bearing section"
REVOLUTION = "Bearing revolution"
# Sketch points of the independent master in mm (Tube.cs NewBearing), keyed as in sldtree.bearing_profile.
_BORE, _HALF, _GROOVE, _OUTER_STEP, _INNER_STEP, _OUTER = 4., 3.5, .5, 1.35, 1.88, 11.
_HI, _LO = _OUTER - _OUTER_STEP, _BORE + _INNER_STEP
POINTS = {0: (0., 0.), 1: (0., 18.25), 3: (28., 0.),
          5: (_HALF, _HI), 6: (-_HALF, _HI), 7: (_HALF, _OUTER), 8: (-_HALF, _BORE), 9: (_HALF - _GROOVE, _LO),
          10: (-_HALF + _GROOVE, _HI), 11: (_HALF - _GROOVE, _HI), 12: (-_HALF, _LO), 13: (_HALF, _BORE),
          14: (-_HALF, _OUTER), 15: (_HALF, _LO), 16: (-_HALF + _GROOVE, _LO)}
MIDPOINTS = {17: (0., _LO), 18: (0., _HI), 19: (0., _BORE), 20: (0., _OUTER)}


def candidate(doc):
    """A new (not imported) document whose one Body is one 22-element sketch and its Revolution."""
    if doc.Meta.get("FreeWorksSourceKind"):
        return False
    bodies = [o for o in doc.RootObjects if o.TypeId == "PartDesign::Body"]
    if len(bodies) != 1:
        return False
    items = bodies[0].Group
    return ([o.TypeId for o in items] == ["Sketcher::SketchObject", "PartDesign::Revolution"]
            and items[0].GeometryCount == 22 and items[0].ConstraintCount == 52)


def measure(doc, body, drivers):
    """Refuse, in plain words, anything the bundled native model would not reproduce exactly."""
    import FreeCAD as App
    import Materials
    from swstyle.material import DEFAULT_UUID
    from .native_bearing_profile import constraint_rules
    from .native_pattern_mirror_save import _default_tree_rows
    from .sldtree.bearing_profile import CONSTRUCTION, ENDS
    from .sldtree.bearing_profile import MIDPOINTS as MIDPOINT_LINES

    require(candidate(doc), "The new 608 bearing needs one fully defined sketch and its Revolution")
    sk, turn = body.Group
    helpers = _default_tree_rows(doc, body)
    require([o for o in doc.RootObjects if o.Name not in helpers] == [body] and body.Tip == turn
            and body.Placement.isIdentity() and not body.BaseFeature and not turn.BaseFeature,
            "The bearing must be the only Body and end at its Revolution")
    require(sk.Label == SKETCH and turn.Label == REVOLUTION,
            'Name the sketch "%s" and the Revolution "%s" to save this bearing' % (SKETCH, REVOLUTION))
    require(not sk.MapReversed and sk.MapMode == "Deactivated" and not sk.AttachmentSupport
            and sk.AttachmentOffset.isIdentity() and sk.FullyConstrained and not sk.ExternalGeometry,
            "The bearing sketch must be fully defined, unattached and without external geometry")
    require(sk.Placement.Base.Length < 1e-9 and all((sk.Placement.Rotation.multVec(v) - want).Length < 1e-10
            for v, want in ((App.Vector(1, 0, 0), App.Vector(1, 0, 0)), (App.Vector(0, 1, 0), App.Vector(0, 0, -1)))),
            "The bearing sketch must lie on the Top Plane (FreeCAD XZ) at the origin")
    require(turn.Profile == (sk, []) and turn.ReferenceAxis == (sk, ["Axis1"]) and turn.Type == "Angle"
            and not turn.UpToShape and not turn.UpToFace and not turn.UpToShape2 and not turn.UpToFace2
            and turn.Angle2.Value == 0 and not turn.Reversed and not turn.Midplane and not turn.Suppressed
            and turn.Placement.isSame(sk.Placement, 1e-10) and turn.Refine and turn.Base.Length < 1e-10
            and turn.FuzzyTolerance in (-1, 0) and turn.AllowMultiFace and turn.FuseOrder == "BaseFirst",
            "Use a one-sided Revolution about the sketch's horizontal construction line")
    require(turn.Angle.Value == 360, "This first version saves the full 360-degree bearing only")
    mat = Materials.MaterialManager().getMaterial(DEFAULT_UUID)
    require(all(not o.Label2 and o.ShapeMaterial.UUID == DEFAULT_UUID
                and o.ShapeMaterial.PhysicalProperties == mat.PhysicalProperties for o in (body, sk, turn)),
            "Custom material or feature descriptions are outside the new-bearing layout")
    for o in (body, body.Origin, *body.Origin.OriginFeatures, sk, turn):
        require(not o.ExpressionEngine and not any(21 in o.getPropertyStatus(k)
                and "Transient" not in o.getTypeOfProperty(k) for k in o.PropertiesList),
                "The bearing has extra properties or expressions")

    index = {}
    for i, (first, last) in enumerate(ENDS):
        g = sk.Geometry[i]
        require(g.TypeId == "Part::GeomLineSegment" and sk.getConstruction(i) == (i in CONSTRUCTION)
                and (g.StartPoint - App.Vector(*POINTS[first], 0)).Length < 1e-7
                and (g.EndPoint - App.Vector(*POINTS[last], 0)).Length < 1e-7,
                "A bearing line, construction guide or size differs from the supported 608")
        index[i] = i
    mids = {}
    for i, (_, mid) in enumerate(MIDPOINT_LINES, len(ENDS)):
        g = sk.Geometry[i]
        require(g.TypeId == "Part::GeomPoint" and sk.getConstruction(i)
                and (sk.getPoint(i, 1) - App.Vector(*MIDPOINTS[mid], 0)).Length < 1e-7,
                "A bearing midpoint differs from the supported 608")
        mids[mid] = i
    dims = [("D%d" % n, value * 1000) for n, value in enumerate(drivers, 1)]
    expected, helper = constraint_rules(sk, dims, index, mids)
    first_driver = len(expected) - len(dims)
    props = ("Type", "First", "FirstPos", "Second", "SecondPos", "Third", "ThirdPos")
    for i, (actual, rule) in enumerate(zip(sk.Constraints, expected, strict=True)):
        name = dims[i - first_driver][0] if i >= first_driver else ""
        require(actual.IsActive and actual.Driving and actual.Name == name
                and actual.InVirtualSpace == (helper <= i < helper + 2)
                and all(getattr(actual, k) == getattr(rule, k) for k in props)
                and isclose(actual.Value, rule.Value, rel_tol=0, abs_tol=1e-7),
                "The bearing sketch has a different relation, dimension or dimension name (D1 to D6)")
    require(len(turn.Shape.Solids) == 1 and turn.Shape.isValid(), "The bearing Revolution does not form a valid solid")
    return turn.Angle.Value
