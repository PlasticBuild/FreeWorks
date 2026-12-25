# SPDX-License-Identifier: LGPL-2.1-or-later
"""Coordinates of part geometry picked while sketching.

An object's Shape is in the coordinates of the body, part or group the object sits in. A sketch's
getGlobalPlacement(), its normal and everything drawn over the view are in the document's. The two are the
same until a body, or a group holding it, is moved or turned; after that a pick, a silhouette or a crossing
point taken from one and used in the other is in the wrong place."""

import FreeCAD as App


def container_placement(obj):
    """Where the body, part or group that obj sits in is in the document."""
    if hasattr(obj, "getGlobalPlacement"):
        return obj.getGlobalPlacement().multiply(obj.Placement.inverse())
    # a component of an assembly is a link, which has no such call; its Shape has the link's own place in it
    holder = obj.getParentGeoFeatureGroup()
    return App.Placement() if holder is None else holder.getGlobalPlacement()


def in_document(obj, shape):
    """shape, a part of obj's Shape, moved to the document's coordinates."""
    holder = container_placement(obj)
    if holder.isIdentity():
        return shape
    shape = shape.copy()
    shape.Placement = holder.multiply(shape.Placement)
    return shape


def direction_in(obj, direction):
    """A direction in the document, in the coordinates of obj's Shape."""
    return container_placement(obj).Rotation.inverted().multVec(direction)


def placed(shape, place):
    """shape moved by place: the same shape when place moves nothing. Edges and faces are told apart by isSame: take
    them from one result, not from two calls."""
    if place.isIdentity(1e-10):
        return shape
    return shape.transformed(place.toMatrix())
