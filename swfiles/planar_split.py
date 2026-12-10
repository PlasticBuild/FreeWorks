# SPDX-License-Identifier: LGPL-2.1-or-later
"""Editable Split of a stock solid by its native datum plane."""

import FreeCAD as App
import Part

from .body_transform import matches_solid


class PlanarSplit:
    def __init__(self, feature, plane):
        feature.addProperty("App::PropertyLink", "Plane", "Split", "Datum used to split the stock solid")
        feature.Plane = plane
        feature.Proxy = self

    def execute(self, feature):
        try:
            feature.Shape = split_solids(feature.BaseFeature.Shape, feature.Plane.Placement)
        except (AttributeError, ValueError, Part.OCCError):
            feature.Shape = Part.Shape()
            raise

    def dumps(self):
        return None

    def loads(self, _state):
        pass


def split_solids(stock, plane):
    seed, = stock.Solids
    bounds = seed.BoundBox
    normal = plane.Rotation.multVec(App.Vector(0, 0, 1))
    u = plane.Rotation.multVec(App.Vector(1, 0, 0))
    v = plane.Rotation.multVec(App.Vector(0, 1, 0))
    centre = bounds.Center - normal * (bounds.Center - plane.Base).dot(normal)
    extent = bounds.DiagonalLength * 2
    face = Part.makePlane(2 * extent, 2 * extent, centre - (u + v) * extent, normal, u)
    _, fragments = seed.generalFuse([face])
    left, right = sorted((item for piece in fragments[0] for item in piece.Solids),
                         key=lambda solid: (solid.CenterOfMass - plane.Base).dot(normal))
    if (not left.isValid() or not right.isValid()
            or abs(left.Volume + right.Volume - seed.Volume) > max(1e-8, seed.Volume * 1e-10)):
        raise ValueError("The datum plane must split the complete stock into two valid solids")
    return Part.makeCompound([left, right])


def chamfer_edge(split, saved, distance):
    """Resolve the native edge against the split solid and saved chamfer result."""
    stock = split.Solids
    final = saved.Solids
    unchanged, = [(i, j) for i, source in enumerate(stock) for j, target in enumerate(final)
                  if matches_solid(source, target)]
    source = stock[1 - unchanged[0]]
    target = final[1 - unchanged[1]]
    candidates = []
    for index, edge in enumerate(split.Edges, 1):
        if (not any(edge.isSame(item) for item in source.Edges)
                or target.distToShape(Part.Vertex(edge.CenterOfMass))[0] < 1e-7):
            continue
        try:
            made = source.makeChamfer(distance, [edge])
        except Part.OCCError:
            continue
        if matches_solid(made, target):
            candidates.append(f"Edge{index}")
    candidate, = candidates
    return candidate
