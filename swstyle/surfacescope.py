# SPDX-License-Identifier: LGPL-2.1-or-later
"""surfacescope-050: Feature Scope on Cut With Surface and Thickened Cut, as SolidWorks has it.

SolidWorks' Cut With Surface and Thickened Cut PropertyManagers end with Feature Scope in a multibody
part (All bodies / Selected bodies, Auto-select, the bodies to cut), as every other cut does. FreeWorks
gives Feature Scope to PartDesign's cuts and to Cut-Boundary (multibody.ScopeBox), but these two surface
cuts (directfeatures, simplefeature pages) had none, so they always cut every body. Cut With Surface also
fused the pieces it kept into one solid: in a part of two bodies, both cut by the surface, the two bodies
became one.

With this on:
- in a multibody part the two pages end with Feature Scope (multibody.ScopeBox: All bodies, Selected
  bodies, Auto-select, the bodies ticked in the list or clicked in the view). Selected bodies cuts only
  those; the others stay as they were;
- both cuts go through multibody's hidden step like PartDesign's cuts (multibody.is_cut knows them), so
  bodies that overlap are each cut on their own;
- Cut With Surface keeps each body's kept pieces as their own solids instead of fusing them all.
A part of one body is unchanged (SolidWorks shows Feature Scope in multibody parts only).

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/SurfaceCutScope (bool; the page at its
next opening, the cut at its next rebuild).
"""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


import FreeCAD as App

PARAM = "SurfaceCutScope"
KINDS = ("CutwithSurface", "ThickenedCut")      # simplefeature.Spec.internal of the two cuts
TITLE = "Feature Scope"


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


def is_scoped_cut(obj):
    """multibody.is_cut: one of the two surface cuts, while the switch is on."""
    return enabled() and getattr(obj, "SWStyleKind", "") in KINDS


def join_kept(kept, base):
    """Cut With Surface's result from the pieces it keeps. Off, or one body: fused into one, as before.
    On with several bodies: each piece stays its own solid (a compound), as SolidWorks keeps the bodies."""
    if not kept:
        return None
    if len(kept) == 1:
        return kept[0]
    try:
        many = len(base.Solids) > 1
    except Exception:
        many = False
    if enabled() and many:
        from . import bodynames
        return bodynames.compound(kept)
    return kept[0].fuse(kept[1:])


def scope_box(obj):
    """simplefeature's tail_box: the Feature Scope page for a multibody part, else None."""
    if not is_scoped_cut(obj):
        return None
    try:
        from . import multibody
        if len(multibody._base_solids(obj)) < 2:
            return None
        from PySide import QtWidgets
        page = QtWidgets.QWidget()
        page.setWindowTitle(TITLE)
        page.setObjectName("SWStyle_SurfaceCutScope")
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        scope = multibody.ScopeBox(page, obj)
        scope.box.setTitle("")          # the page carries the title, as the other PM groups
        scope.box.setFlat(True)
        lay.addWidget(scope.box)
        page._fw_scope = scope          # kept alive with the page
        return page
    except Exception as _fw_err:
        _fw_log("surfacescope.py:box", _fw_err)
        return None
