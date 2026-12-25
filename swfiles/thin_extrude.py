# SPDX-License-Identifier: LGPL-2.1-or-later
"""Rebuild a SOLIDWORKS thin extrusion or cut as an editable Pad or Pocket with Thin Feature on.

The file keeps the two model points its wall thickness is drawn between (sldtree/thin_wall.py). They say on which side
of the profile the wall lies, or that it lies on both, so the stored solid is not asked."""
from __future__ import annotations

import FreeCAD as App
import Part

_TOLERANCE = 1e-6


def wall(rebuilder, sketch, thin):
    """The Thin Feature settings that put the wall where the file draws it; ValueError when the points do not fit."""
    from swstyle.contours import thin_faces

    inverse = sketch.getGlobalPlacement().inverse()
    here, there = (inverse.multVec(App.Vector(*point)) for point in thin["points"])
    wires = [Part.Wire(edges) for edges in Part.sortEdges(rebuilder.profile_edges(sketch))]
    thickness = thin["thickness"]
    if not wires or abs(here.z) > _TOLERANCE or abs(there.z) > _TOLERANCE:
        raise ValueError("the wall is not drawn in the plane of the sketch")

    def drawn_from(point):
        return any(wire.distToShape(Part.Vertex(point))[0] < _TOLERANCE for wire in wires)

    if drawn_from((here + there) * 0.5):
        return {"ThinType": "Mid-Plane", "ThinT1": thickness}
    if not drawn_from(here):
        raise ValueError("the wall is not drawn from the profile")
    fits = [other for other in (False, True)
            if Part.makeCompound(thin_faces(wires, "One-Direction", thickness, thickness, other))
            .distToShape(Part.Vertex((here + there) * 0.5))[0] < _TOLERANCE]
    if len(fits) != 1:
        raise ValueError("the wall does not fit one side of the profile")
    return {"ThinType": "One-Direction", "ThinT1": thickness, "ThinReverse": fits[0]}


def build(rebuilder, f, sketch, cut):
    """The feature with its Thin Feature settings; an exception when it does not build."""
    from swstyle import contours

    if f.get("draft") or f.get("start"):
        raise ValueError("a thin wall with draft or a start offset is not read yet")
    settings = wall(rebuilder, sketch, f["thin"])

    def make(var):
        obj = rebuilder.body.newObject("PartDesign::Pocket" if cut else "PartDesign::Pad", "Feature")
        obj.Label = f["name"]
        obj.Profile = (sketch, [])
        obj.Refine = True
        obj.Reversed = var[1]
        rebuilder.set_extent(obj, cut, var[0], f, 2 * rebuilder.scale)      # measures from the plane of the sketch
        helper = contours.set_options(obj, Thin=True, CapEnds=False, AutoFillet=False, **settings)
        if not helper or contours.helper_of(obj) != helper or contours.sketch_of(obj) != sketch:
            raise ValueError("the thin wall was not made")
        return obj

    want = bool(f.get("reverse"))
    modes = rebuilder.extrude_modes(f, sketch)
    obj, err, var = rebuilder.try_variants(f["name"], make, [(mode, sense) for mode in modes for sense in (want, not want)])
    if obj is None:
        raise ValueError("; ".join(rebuilder.variant_errors[:3]) or "the thin wall did not build")
    sketch.Visibility = contours.helper_of(obj).Visibility = False
    rebuilder.made[f["name"]] = obj
    rebuilder.note(f["name"], "rebuilt", kind="cut thin" if cut else "boss thin", end=f.get("end"), built_as=var[0],
                   direction_as_solidworks=var[1] == want, wall=round(settings["ThinT1"], 4), wall_type=settings["ThinType"],
                   wall_from_tree=True, mismatch=rebuilder.pct(err))
