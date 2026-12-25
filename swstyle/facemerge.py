# SPDX-License-Identifier: LGPL-2.1-or-later
"""The face merge at the end of a feature (FreeCAD's removeSplitter), safe for parts opened from another CAD system.

FreeCAD merges in place: it also changes corners and edges that the result shares with the part before the feature. On
a part from a SOLIDWORKS, STEP or IGES file that can stretch corners by centimetres without an error, and every later
feature is then wrong. Joining the pieces of a round wall that the feature divided can also break that wall in the part
before it, and that happens on parts drawn in FreeCAD too."""


def tidy(shape):
    """shape.removeSplitter() without the damage: the merge is tried on a copy. The shape as it is when no face goes
    away or the merged one is damaged; the merged copy when merging in place could hurt the part before the feature.
    A null shape raises, as removeSplitter does."""
    from . import importcheck
    if shape.isNull() or not importcheck.refine_on():
        return shape.removeSplitter()
    merged, harmless = importcheck._trial_merge(shape)
    if merged is None:
        return shape
    return shape.removeSplitter() if harmless else merged
