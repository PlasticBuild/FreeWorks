# SPDX-License-Identifier: LGPL-2.1-or-later
"""viewicons-1218: SOLIDWORKS-style standard-view icons for the default (Recolored FreeCAD) icon choice.

SOLIDWORKS draws each standard view as a wire cube with the face that view shows filled in, so Front, Top,
Right and the rest can be told apart at a glance. The Recolored choice used FreeCAD's own view pictures: the
same cyan wire cube with small marks, which look alike at button size. This picks drawn cubes
(resources/viewicons/<light|dark>/VIEWORIENT_<VIEW>.svg) for every FreeWorks button and list row of these
views (the Orientation box and its Isometric drop-down, drawing view orientation buttons) and, from r2, for
FreeCAD's own view commands (View > Standard views, the View toolbar; NATIVES). The other icon choices already shade the face and keep theirs; the Stock FreeCAD
choice keeps FreeCAD's pictures. Switch: Mod/FreeWorks ShadedViewIcons (default on)."""

from . import paths

KEY = "ShadedViewIcons"
NAMES = frozenset("VIEWORIENT_%s" % v for v in ("FRONT", "BACK", "LEFT", "RIGHT", "TOP", "BOTTOM",
                                                  "ISOMETRIC", "TRIMETRIC", "DIAMETRIC"))
KEYS = frozenset(("ViewFront", "ViewBack", "ViewLeft", "ViewRight", "ViewTop", "ViewBottom", "ViewIsometric",
                  "ViewTrimetric", "ViewDimetric"))          # catalog commands that show these pictures
# viewicons r2: FreeCAD's own view commands (View > Standard views, the View toolbar) show the same cubes
NATIVES = {"Std_ViewFront": "VIEWORIENT_FRONT", "Std_ViewRear": "VIEWORIENT_BACK", "Std_ViewLeft": "VIEWORIENT_LEFT",
           "Std_ViewRight": "VIEWORIENT_RIGHT", "Std_ViewTop": "VIEWORIENT_TOP", "Std_ViewBottom": "VIEWORIENT_BOTTOM",
           "Std_ViewIsometric": "VIEWORIENT_ISOMETRIC", "Std_ViewTrimetric": "VIEWORIENT_TRIMETRIC",
           "Std_ViewDimetric": "VIEWORIENT_DIAMETRIC"}
for _v in ("Front", "Back", "Left", "Right", "Top", "Bottom", "Isometric", "Trimetric", "Dimetric"):
    NATIVES["SWStyle_Standard" + _v] = "VIEWORIENT_" + ("DIAMETRIC" if _v == "Dimetric" else _v.upper())
FOLDER = paths.ADDON_DIR / "swstyle" / "resources" / "viewicons"


def on():
    try:
        return paths.params().GetBool(KEY, True)
    except Exception:
        return True


def path(name, dark=False):
    """The drawn file for a view family, or None (not a view family, or the file is missing)."""
    if name not in NAMES:
        return None
    for theme in (("dark", "light") if dark else ("light",)):
        cand = FOLDER / theme / ("%s.svg" % name)
        if cand.is_file():
            return cand
    return None


def icon(name, dark=False):
    from PySide import QtGui

    file = path(name, dark)
    if file is None:
        return None
    result = QtGui.QIcon(str(file))
    return None if result.isNull() else result
