# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: a datum feature symbol stands square on its model edge, and datum feature and datum target symbols
stay on their edge when the model changes.

- Placement: in SolidWorks the datum feature's triangle sits on the edge (or on its extension), with the leader
  square to it, wherever the label is put. Here the leader ran from the label straight to the first click, at
  any angle, so the triangle stood tilted on the edge. On, when the first click is on a straight view edge, the
  triangle goes to the point of that edge's line square below the label (the label stays where it is clicked; past
  the edge's end the triangle sits on its extension, as SolidWorks allows).
- Follow: the symbol is linked to the edge as drawedgefollow links surface finish and weld symbols (SWEdgeLink),
  and drawedgefollow's follow moves it with the edge after a model change (that part needs drawedgefollow's
  switch "SymbolEdgeFollow" too). Datum targets are linked the same way (the target point on the part).

The datum label sequence already matches SolidWorks (next free letter, I, O and Q left out, after Z comes AA:
drawannot.next_datum), so it is not changed.

Off by default until the PC check passes: Preferences parameter "DatumEdgeAttach" (Mod/FreeWorks/Drawings) = True,
read live. install() (drawannot calls it when it loads, after drawedgefollow) wraps DatumFeaturePanel.sheet_click
and DatumTargetPanel.place, and adds the two kinds to drawedgefollow.KINDS.
"""

import math

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "DatumEdgeAttach"
KINDS = ("DatumFeature", "DatumTarget")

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


def foot(a, b, g):
    """The point of line a-b (extended) square below g; None for a line of no length."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    n2 = dx * dx + dy * dy
    if n2 < 1e-18:
        return None
    t = ((g[0] - a[0]) * dx + (g[1] - a[1]) * dy) / n2
    return a[0] + dx * t, a[1] + dy * t


def square_tip(DA, page, tip, p):
    """The datum triangle's place: on the straight view edge under tip, square below the label at p (sheet mm).
    tip unchanged when tip is not on a straight edge."""
    from . import drawviews as DV, drawings as D
    view = DV.view_at(page, tip, 3.0)
    if view is None:
        return tip
    k = DV.view_scale(view) or 1.0
    hit = DA.edge_at(view, DV.to_geometry(view, tip), 2.0 / k)
    if hit is None:
        return tip
    e = hit[1]
    if type(e.Curve).__name__ not in ("Line", "LineSegment") or len(e.Vertexes) < 2:
        return tip
    a, b = e.Vertexes[0].Point, e.Vertexes[-1].Point
    f = foot((a.x, a.y), (b.x, b.y), DV.to_geometry(view, p))
    if f is None:
        return tip
    x0, y0 = D.view_position(view)
    out = (x0 + f[0] * k, y0 + f[1] * k)
    if math.hypot(out[0] - p[0], out[1] - p[1]) < 1e-6:
        return tip                                  # the label on the edge itself: no leader to square
    return out


def install(DA):
    if getattr(DA, "_fw_datum_edge", False):
        return
    from . import drawedgefollow as EF
    EF.KINDS = tuple(EF.KINDS) + tuple(k for k in KINDS if k not in EF.KINDS)
    F = DA.DatumFeaturePanel
    click0 = F.sheet_click

    def sheet_click(self, p, _click0=click0):
        if self.tip is None or not enabled():
            return _click0(self, p)
        try:
            self.tip = square_tip(DA, self.page, self.tip, p)
        except Exception as error:
            _fw_log("drawdatumedge square", error)
        tip = self.tip
        n = len(self.made)
        out = _click0(self, p)
        if len(self.made) > n:
            try:
                EF.link(self.made[-1], DA, self.page, p, tip)
            except Exception as error:
                _fw_log("drawdatumedge link", error)
        return out
    F.sheet_click = sheet_click
    T = DA.DatumTargetPanel
    place0 = T.place

    def place(self, p, tip, _place0=place0):
        s = _place0(self, p, tip)
        if s is not None and getattr(self, "editing", None) is None and enabled():
            try:
                EF.link(getattr(s, "_o", s), DA, self.page, p, tip)
            except Exception as error:
                _fw_log("drawdatumedge target link", error)
        return s
    T.place = place
    DA._fw_datum_edge = True
