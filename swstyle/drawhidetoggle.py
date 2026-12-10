# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: while Hide/Show Edges is running, the edges hidden so far stay on the sheet, drawn faint, and a click
on one shows it again (a click on a shown edge hides it, as before). Before this a hidden edge vanished: the only way
back was to find "EdgeN@View" in the PM's list and press Show.

Off by default until the PC check passes: Preferences parameter "HideShowEdgesToggle" (Mod/FreeWorks/Drawings) =
True.

The faint lines are scene items over the sheet (as the placing previews are), drawn from the view's own edge
geometry; they go when the PM closes, and are never saved. install() (drawannot calls it when it loads) wraps
drawviewcmds.HideShowEdgesPanel: sheet_click, fill (the list refresh after each change), accept and reject.
"""

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "HideShowEdgesToggle"
FAINT = "#9aa7b8"           # the hidden edges' faint colour while the tool runs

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


def _scene(panel):
    try:
        gv = panel.clicks.view
        return gv.scene() if gv is not None else None
    except Exception:
        return None


def clear(panel):
    scene = _scene(panel)
    for it in getattr(panel, "_fw_faint", []) or []:
        try:
            if scene is not None:
                scene.removeItem(it)
        except Exception:
            pass
    panel._fw_faint = []


def faint_paths(v):
    """[(view edge index, [sheet points])] of v's hidden edges."""
    from . import drawings as D, drawviews as DV, drawviewcmds as VC
    x0, y0 = D.view_position(v)
    k = DV.view_scale(v)
    out = []
    for i in VC.hidden_edges(v):
        try:
            e = v.getEdgeByIndex(int(i))
            pts = e.discretize(24)
        except Exception as error:
            _fw_log("drawhidetoggle edge", error)
            continue
        out.append((int(i), [(x0 + k * p.x, y0 + k * p.y) for p in pts]))
    return out


def draw(panel):
    """The hidden edges of every view on the sheet, faint and dashed."""
    from PySide import QtCore, QtGui, QtWidgets
    from . import drawings as D
    clear(panel)
    scene = _scene(panel)
    if scene is None:
        return 0
    pen = QtGui.QPen(QtGui.QColor(FAINT))
    pen.setCosmetic(True)
    pen.setWidthF(1.0)
    pen.setStyle(QtCore.Qt.DashLine)
    items = []
    for v in D.views_of(panel.page):
        for _i, pts in faint_paths(v):
            if len(pts) < 2:
                continue
            path = QtGui.QPainterPath()
            a = D.to_scene(*pts[0])
            path.moveTo(a.x(), a.y())
            for p in pts[1:]:
                q = D.to_scene(*p)
                path.lineTo(q.x(), q.y())
            it = QtWidgets.QGraphicsPathItem(path)
            it.setPen(pen)
            it.setZValue(1e6 - 1)
            it.setAcceptedMouseButtons(QtCore.Qt.NoButton)
            scene.addItem(it)
            items.append(it)
    panel._fw_faint = items
    return len(items)


def toggle_click(panel, p):
    """A click on a hidden edge shows it again. True when it did; None to let the PM's own click run."""
    from . import drawannot as DA, drawviews as DV, drawviewcmds as VC
    v = DV.view_at(panel.page, p)
    if v is None:
        return None
    hit = DA.edge_at(v, DV.to_geometry(v, p), 2.0 / DV.view_scale(v))
    if hit is None or hit[0] not in VC.hidden_edges(v):
        return None
    VC.set_edge_hidden(v, hit[0], False)
    panel.doc.recompute()
    panel.fill()
    panel.say("Edge shown again. Click edges to hide them, or a faint one to show it.")
    return True


def install(cls):
    if getattr(cls, "_fw_toggle", False):
        return
    click0, fill0, accept0, reject0 = cls.sheet_click, cls.fill, cls.accept, cls.reject

    def sheet_click(self, p, _click0=click0):
        if enabled():
            try:
                if toggle_click(self, p):
                    return True
            except Exception as error:
                _fw_log("drawhidetoggle click", error)
        return _click0(self, p)

    def fill(self, _fill0=fill0):
        out = _fill0(self)
        if enabled():
            from PySide import QtCore

            def later(pn=self):
                try:
                    draw(pn)
                except Exception as error:
                    _fw_log("drawhidetoggle draw", error)
            if getattr(self, "clicks", None) is None:
                QtCore.QTimer.singleShot(0, later)      # the first fill runs in build(), before the sheet is hooked
            else:
                later()
        return out

    def accept(self, _accept0=accept0):
        clear(self)
        return _accept0(self)

    def reject(self, _reject0=reject0):
        clear(self)
        return _reject0(self)
    cls.sheet_click, cls.fill, cls.accept, cls.reject = sheet_click, fill, accept, reject
    cls._fw_toggle = True
