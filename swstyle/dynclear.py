# SPDX-License-Identifier: LGPL-2.1-or-later
"""dynclear-050: Move Component > Dynamic Clearance shown in the graphics area.

SolidWorks (Move Component PropertyManager > Dynamic Clearance): while a component is dragged, the least
clearance between the components picked for the check shows in the graphics area as a dimension between the two
closest points, its value following the drag; at the specified clearance (Stop at specified clearance) the drag
stops there. The dimension goes away when Dynamic Clearance is turned off or the PropertyManager closes.

FreeWorks before: the clearance showed only as a line of text in the PropertyManager ("Clearance: 12.34mm").

The dimension is plain Coin nodes on the 3D view's scene (a line with end marks and the value at its middle);
nothing is added to the document.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/DynamicClearanceInView (bool). No restart.
Hook: asmpm.MoveComponentPanel.clearance() / _finish().
"""

import FreeCAD as App

PARAM = "DynamicClearanceInView"
COLOR = (0.0, 0.45, 0.95)          # a SolidWorks dimension blue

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
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


def closest(comps):
    """(distance, point on one, point on the other) for the closest pair among comps, or None."""
    best = None
    for i, a in enumerate(comps):
        for b in comps[i + 1:]:
            try:
                d, pairs, _info = a.Shape.distToShape(b.Shape)
            except Exception:
                continue
            if not pairs:
                continue
            if best is None or d < best[0]:
                best = (d, App.Vector(pairs[0][0]), App.Vector(pairs[0][1]))
    return best


def text(d):
    return "%.2fmm" % d


class Dimension:
    """The clearance dimension on one 3D view."""

    def __init__(self, view):
        from pivy import coin
        self.view = view
        self.root = coin.SoSeparator()
        self.root.setName("FW_DynamicClearance")
        pick = coin.SoPickStyle()
        pick.style = coin.SoPickStyle.UNPICKABLE
        self.root.addChild(pick)
        top = coin.SoAnnotation()          # drawn over the parts, as a dimension is
        self.root.addChild(top)
        col = coin.SoBaseColor()
        col.rgb = COLOR
        top.addChild(col)
        style = coin.SoDrawStyle()
        style.lineWidth = 2
        style.pointSize = 7
        top.addChild(style)
        self.coords = coin.SoCoordinate3()
        top.addChild(self.coords)
        self.line = coin.SoLineSet()
        top.addChild(self.line)
        self.ends = coin.SoPointSet()
        top.addChild(self.ends)
        self.label_at = coin.SoTranslation()
        top.addChild(self.label_at)
        font = coin.SoFont()
        font.size = 14
        top.addChild(font)
        self.label = None
        try:            # FreeCAD's framed label: the value on a white box, readable over the line
            t = coin.SoType.fromName("SoFrameLabel")
            if not t.isBad():
                lab = t.createInstance()
                lab.string = ""
                lab.textColor = COLOR
                lab.backgroundColor = (1.0, 1.0, 1.0)
                lab.justification = 2       # centre
                self.label = lab
        except Exception as _fw_err:
            _fw_log("dynclear:framelabel", _fw_err)
        if self.label is None:
            self.label = coin.SoText2()
            self.label.justification = coin.SoText2.CENTER
        top.addChild(self.label)
        self.value = None
        self.points = None
        view.getSceneGraph().addChild(self.root)

    def set(self, d, p, q):
        self.value, self.points = d, (p, q)
        self.coords.point.setValues(0, 2, [(p.x, p.y, p.z), (q.x, q.y, q.z)])
        self.line.numVertices.setValue(2)
        m = (p + q) * 0.5
        self.label_at.translation = (m.x, m.y, m.z)
        self.label.string = text(d)

    def remove(self):
        try:
            self.view.getSceneGraph().removeChild(self.root)
        except Exception as _fw_err:
            _fw_log("dynclear:remove", _fw_err)


def _view(panel):
    try:
        import FreeCADGui as Gui
        g = Gui.getDocument(panel.asm.Document.Name)
        return g.activeView() if g is not None else None
    except Exception:
        return None


def show(panel, comps):
    """Called from the panel's clearance(): returns the least clearance (None with fewer than two), and draws it."""
    best = closest(comps)
    if best is None:
        clear(panel)
        return None
    if not enabled():
        clear(panel)
        return best[0]
    dim = getattr(panel, "_fw_dynclear", None)
    if dim is None:
        view = _view(panel)
        if view is None:
            return best[0]
        try:
            dim = Dimension(view)
        except Exception as _fw_err:
            _fw_log("dynclear:make", _fw_err)
            return best[0]
        panel._fw_dynclear = dim
    dim.set(*best)
    return best[0]


def clear(panel):
    dim = getattr(panel, "_fw_dynclear", None)
    if dim is not None:
        dim.remove()
        panel._fw_dynclear = None
