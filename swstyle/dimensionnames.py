# SPDX-License-Identifier: LGPL-2.1-or-later
"""Dimension names hidden at first, as in SolidWorks.

SolidWorks shows a dimension's value only; its name shows when View >
Hide/Show > Dimension Names is on (viewtypes' SWStyle_ViewDimensionNames,
the same FreeCAD parameter). FreeCAD writes a named dimension as
"Name = value" by default (Mod/Sketcher ShowDimensionalName). The look turns
names off once; after that the toggle is the user's. The units after the values likewise
(SolidWorks' "Show units of dimensions" is off by default).
"""
import FreeCAD as App

SKETCHER = "User parameter:BaseApp/Preferences/Mod/Sketcher"
PARAMS = "User parameter:BaseApp/Preferences/Mod/FreeWorks"
KEY = "ShowDimensionalName"


def register():
    p = App.ParamGet(PARAMS)
    if not p.GetBool("DimensionNamesDefaultSet", False):
        App.ParamGet(SKETCHER).SetBool(KEY, False)
        p.SetBool("DimensionNamesDefaultSet", True)
    # SolidWorks: Document Properties > Dimensions > "Show units of dimensions" is off, a sketch
    # dimension reads 40, not 40 mm (FreeCAD's Sketcher HideUnits; Options > Show units after this)
    if not p.GetBool("DimensionUnitsDefaultSet", False):
        App.ParamGet(SKETCHER).SetBool("HideUnits", True)
        p.SetBool("DimensionUnitsDefaultSet", True)
