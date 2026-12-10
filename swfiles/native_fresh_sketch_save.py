# SPDX-License-Identifier: LGPL-2.1-or-later
"""Find a standalone sketch in a new FreeCAD document for native authoring."""


def sketch_in(doc):
    if doc.Meta.get("FreeWorksSourceKind") == "sldprt" or len(doc.RootObjects) != 1:
        return None
    root, = doc.RootObjects
    if root.TypeId == "Sketcher::SketchObject":
        return root
    if (root.TypeId == "PartDesign::Body" and root.Tip is None and root.Shape.isNull()
            and root.Placement.isIdentity() and not root.ExpressionEngine and len(root.Group) == 1):
        sketch, = root.Group
        if sketch.TypeId == "Sketcher::SketchObject":
            return sketch
    return None


def build(sketch, leaf):
    if sketch.GeometryCount == 3 and all(curve.TypeId == "Part::GeomLineSegment" for curve in sketch.Geometry):
        if sketch.ConstraintCount == 2:
            from .native_fresh_free_orientation_polyline import build as build_free

            return build_free(sketch, leaf)
        if len(sketch.Constraints) == 3:
            from .native_fresh_undimensioned_polyline import build as build_undimensioned

            return build_undimensioned(sketch, leaf)
        from .native_fresh_loose_polyline import build as build_polyline

        return build_polyline(sketch, leaf)
    if sketch.GeometryCount == 2 and sketch.Geometry[0].TypeId == "Part::GeomEllipse":
        from .native_fresh_loose_ellipse import build as build_ellipse

        return build_ellipse(sketch, leaf)
    raise ValueError("Fresh sketch export supports a three-line chain or a measured full ellipse")
