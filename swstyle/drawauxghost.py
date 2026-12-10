# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: once the reference edge is picked, the Auxiliary View follows the pointer as a preview, held in
line with its parent square to that edge (it only slides that way), with the alignment line back to the parent.
The click puts the view where the preview shows it.

Before this, the Auxiliary View PM showed nothing while the pointer moved (the Projected View PM already had its
preview): the view appeared only at the click, and then jumped into line with its parent.

Off by default until the PC check passes: Preferences parameter "AuxiliaryViewPreview" (Mod/FreeWorks/Drawings)
= True.

The preview is the outline of the view's box on the sheet (turned as the view will be unfolded), the same
SheetClicks ghost the Projected View and Model View use.
"""

import math

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "AuxiliaryViewPreview"

_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def enabled():
    try:
        return App.ParamGet(PARAM_GROUP).GetBool(PARAM, False)
    except Exception:
        return False


def placed_at(panel, p):
    """(sheet point the auxiliary view goes to, direction, XDirection, Rotation) for pointer p: in line with the
    parent along the line of sight (square to the reference edge), at p's distance that way. The point is on p's side of the
    line through the parent square to that, so the frame the click then takes is the preview's."""
    from . import drawings as D
    parent = panel.parent
    bx, by = D.view_position(parent)
    dx, dy = p[0] - bx, p[1] - by
    d, x = D.auxiliary_frame(parent, panel.edge, dx, dy)
    flip = getattr(panel, "flip", None)
    if flip is not None and flip.isChecked():
        d, x = -d, -x
    turn, x = D.aux_turn(parent, panel.edge, d, x)
    _pd, px, py = D.view_frame(parent)
    n = (d.dot(px), d.dot(py))
    L = math.hypot(n[0], n[1])
    if L < 1e-9:
        return (p[0], p[1]), d, x, turn
    n = (n[0] / L, n[1] / L)                # as drawviewcmds keeps an auxiliary view in line (its _along)
    t = dx * n[0] + dy * n[1]               # p's distance that way (the click's side, flipped or not)
    return (bx + n[0] * t, by + n[1] * t), d, x, turn


def ghost_box(panel, d, x, turn):
    """(width, height) on the sheet of the auxiliary view turned by turn degrees: its outline's box."""
    from . import drawings as D
    parent = panel.parent
    w, h = D.ghost_size(parent.XSource or parent.Source, d, x, D.view_scale(parent))
    a = math.radians(turn)
    c, s = abs(math.cos(a)), abs(math.sin(a))
    return w * c + h * s, w * s + h * c


def sheet_move(panel, p):
    from . import drawings as D
    if getattr(panel, "edge", None) is None:
        return None
    at, d, x, turn = placed_at(panel, p)
    size = ghost_box(panel, d, x, turn)
    panel.clicks.ghost(at, size, (D.view_position(panel.parent), at))
    panel._fw_aux_at = at
    return at


def install(cls):
    """Gives AuxiliaryViewPanel its pointer preview, and puts the click's view where the preview showed it
    (drawannot calls this when it loads)."""
    if getattr(cls, "_fw_aux_ghost", False):
        return
    move0, click0 = cls.sheet_move, cls.sheet_click

    def sheet_move(self, p, _move0=move0):
        if enabled() and getattr(self, "edge", None) is not None:
            try:
                return globals()["sheet_move"](self, p)
            except Exception as error:
                _fw_log("drawauxghost move", error)
        return _move0(self, p)

    def sheet_click(self, p, _click0=click0):
        if enabled() and getattr(self, "edge", None) is not None:
            try:
                p = placed_at(self, p)[0]           # the click puts the view where the preview showed it
                self.clicks.ghost(None)
            except Exception as error:
                _fw_log("drawauxghost click", error)
        return _click0(self, p)
    cls.sheet_move, cls.sheet_click = sheet_move, sheet_click
    cls._fw_aux_ghost = True
