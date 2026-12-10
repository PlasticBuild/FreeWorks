# SPDX-License-Identifier: LGPL-2.1-or-later
"""A Revolve / Groove's sides, on FreeCAD 1.1 and 26.3.

FreeCAD 1.1: Type "TwoAngles" (Angle and Angle2) or Midplane. FreeCAD 26.3: SideType (One side, Two sides,
Symmetric) with Type for side 1 and Type2 for side 2; "TwoAngles" is a hidden old value and Midplane is
deprecated (26.3 moves both over to SideType when a file opens, and when Midplane is set)."""


def _plain(value):
    return str(value or "").lstrip("?")


def side(feature):
    """'One side', 'Two sides' or 'Symmetric'."""
    if _plain(getattr(feature, "Type", "")) == "TwoAngles":
        return "Two sides"
    st = getattr(feature, "SideType", None)
    if st is not None and str(st) in ("One side", "Two sides", "Symmetric"):
        if str(st) == "One side" and getattr(feature, "Midplane", False):
            return "Symmetric"
        return str(st)
    return "Symmetric" if getattr(feature, "Midplane", False) else "One side"


def angle_used(feature):
    """Side 1 is a Blind angle (Angle is a dimension of the feature)."""
    return _plain(getattr(feature, "Type", "")) in ("Angle", "TwoAngles")


def angle2_used(feature):
    """Side 2 is a Blind angle (Angle2 is a dimension of the feature)."""
    if side(feature) != "Two sides":
        return False
    if _plain(getattr(feature, "Type", "")) == "TwoAngles" or "Type2" not in feature.PropertiesList:
        return True
    return _plain(getattr(feature, "Type2", "")) in ("Angle", "TwoAngles")


def midplane(feature):
    return side(feature) == "Symmetric"
