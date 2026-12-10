# SPDX-License-Identifier: LGPL-2.1-or-later
"""An editable SOLIDWORKS feature Mirror of a subtractive one-direction pattern."""
from .native_body_position import require


def is_pattern_mirror(feature):
    return isinstance(getattr(feature, "Proxy", None), PatternMirror)


def removed_material(pattern):
    pocket, = pattern.Originals
    return pocket.BaseFeature.Shape.cut(pattern.Shape)


class PatternMirror:
    """Keep the selected features in native order and recompute from the pattern's cuts."""

    def execute(self, feature):
        import FreeCAD as App
        from .native_grid_pattern import SkippedGridPattern

        body = feature.getParentGeoFeatureGroup()
        originals = list(feature.Originals)
        pattern = feature.BaseFeature
        require(pattern is not None and pattern in originals and
                (pattern.TypeId == "PartDesign::LinearPattern" or
                 isinstance(getattr(pattern, "Proxy", None), SkippedGridPattern)),
                "Select the original linear Pocket pattern")
        seeds = list(pattern.Originals)
        require(len(seeds) == 1 and seeds[0].TypeId == "PartDesign::Pocket",
                "The pattern must have one original Pocket")
        pocket = seeds[0]
        stock = pocket.BaseFeature
        require(body is not None and stock is not None and stock.TypeId == "PartDesign::Pad"
                and pattern.BaseFeature == pocket and feature.BaseFeature == pattern
                and originals in ([pattern], [pattern, pocket], [pocket, pattern])
                and all(o.getParentGeoFeatureGroup() == body for o in (pattern, pocket, stock)),
                "The original Pad, Pocket and linear pattern must belong to this Body")
        plane, subs = feature.MirrorPlane
        datum = plane is not None and plane.TypeId == "PartDesign::Plane" and plane in body.Group
        origin_plane = (plane is not None and plane in body.Origin.OriginFeatures
                        and getattr(plane, "Role", "") in ("XY_Plane", "XZ_Plane", "YZ_Plane"))
        require((datum or origin_plane)
                and all(not sub for sub in subs), "Select a whole datum plane in the same Body")
        if feature.GeometryPattern or originals == [pocket, pattern] or getattr(plane, "Role", "") == "YZ_Plane":
            stock_sketch = stock.Profile[0]
            seed_sketch = pocket.Profile[0]
            require(stock_sketch.GeometryCount == 5 and seed_sketch.GeometryCount == 1 and
                    seed_sketch.Geometry[0].TypeId == "Part::GeomCircle" and
                    pocket.Type == "Length" and pocket.SideType == "One side",
                    "These Mirror options require the obround Pad and its blind circular Pocket")
        require(all(not o.Shape.isNull() and o.Shape.isValid() and len(o.Shape.Solids) == 1
                    for o in (pocket, pattern, stock)), "A source feature has no valid solid")

        # SOLIDWORKS mirrors the original cut and the patterned copies even when only the
        # LinearPattern is explicitly selected. Its ordered selection list stays distinct.
        removed = removed_material(pattern)
        require(not removed.isNull() and removed.Volume > 0, "The pattern removes no material")
        support = plane.Placement
        normal = support.Rotation.multVec(App.Vector(0, 0, 1))
        solid = pattern.Shape.cut(removed.mirror(support.Base, normal)).removeSplitter()
        require(not solid.isNull() and solid.isValid() and len(solid.Solids) == 1,
                "The reflected cuts must leave a single valid solid")
        feature.Shape = solid.Solids[0]

    def dumps(self):
        return None

    def loads(self, state):
        pass


class PatternMirrorView:
    def doubleClicked(self, view):
        from swstyle import pmtakeover
        return pmtakeover.open_edit(view.Object)

    def dumps(self):
        return None

    def loads(self, state):
        pass


def create(body, originals, plane, label, *, geometry=False):
    require(originals and body.Tip in originals, "The source pattern must be the Body's tip")
    feature = body.newObject("PartDesign::FeaturePython", "Mirrored")
    feature.addProperty("App::PropertyLinkList", "Originals", "Mirror", "Ordered features selected for the Mirror")
    feature.addProperty("App::PropertyLinkSub", "MirrorPlane", "Mirror", "Datum plane of the feature Mirror")
    feature.addProperty("App::PropertyBool", "GeometryPattern", "Source file",
                        "Mirror geometry without recomputing the original features")
    feature.Originals = list(originals)
    feature.MirrorPlane = (plane, [""])
    feature.GeometryPattern = geometry
    feature.Label = label
    feature.Proxy = PatternMirror()
    if feature.ViewObject is not None:
        feature.ViewObject.Proxy = PatternMirrorView()
    body.Tip = feature
    return feature


def rebuild(builder, definition):
    originals = [builder.made[name] for name in definition["originals"]]
    plane = builder.made[definition["plane"]]
    feature = create(builder.body, originals, plane, definition["name"], geometry=bool(definition.get("geometry_pattern")))
    require(builder.recompute_ok(feature), builder.status_text(feature))
    for upstream in (*originals, plane):
        upstream.Visibility = False
    builder.made[feature.Label] = feature
    builder.note(feature.Label, "rebuilt", kind="mirror of linear Pocket pattern")

