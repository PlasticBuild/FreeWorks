# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: picking a revision cloud on the sheet opens the Revision Cloud PropertyManager on it. Cloud Shape,
Maximum arc radius, Line Format (line style, thickness) and Layer change it as they are set; OK keeps them, Cancel
takes them back (one undo step), a click off it closes the PM keeping them.

Off by default until the PC check passes: Preferences parameters "RevisionCloudPickPM" and "SymbolPickPM"
(Mod/FreeWorks/Drawings) = True (the pick goes through drawannotedit's symbol pick).

The cloud keeps its outline when it is made (SWCloudGeom: width and height of a rectangle or ellipse, the corner
points of an irregular polygon or freehand cloud) and its look (SWCloudLook): install() wraps RevisionCloudPanel.
A changed shape keeps the cloud's area: Rectangle / Ellipse take the outline's box; Irregular polygon / Freehand
take the rectangle's corners or points round the ellipse. A cloud made before that has no outline kept: a pick
opens nothing, as before.

Line Format is in this PM only on a placed cloud: a new cloud takes Document Properties > Revision Clouds as
before. "Document" in either list keeps that document setting.
"""

import json
import math

import FreeCAD as App
from PySide import QtCore, QtWidgets

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "RevisionCloudPickPM"
GEOM = "SWCloudGeom"
LOOK = "SWCloudLook"
DOCUMENT = "Document"
EDIT = []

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


def editable(obj):
    if getattr(obj, "SWAnnotation", "") != "RevisionCloud" or getattr(obj, "TypeId", "") != "TechDraw::DrawViewSymbol":
        return False
    return enabled() and bool(_geom(obj))


def _geom(obj):
    try:
        return json.loads(getattr(obj, GEOM, "") or "{}")
    except ValueError:
        return {}


def _look(obj):
    try:
        return json.loads(getattr(obj, LOOK, "") or "{}")
    except ValueError:
        return {}


def _keep(s, geom, arc):
    if GEOM not in s.PropertiesList:
        s.addProperty("App::PropertyString", GEOM, "FreeCAD", "the cloud's outline (sheet mm, about its centre)")
    setattr(s, GEOM, json.dumps(geom))
    if LOOK not in s.PropertiesList:
        s.addProperty("App::PropertyString", LOOK, "FreeCAD", "Revision Cloud PM settings")
    look = _look(s)
    look["arc"] = float(arc)
    setattr(s, LOOK, json.dumps(look))


def install(cls):
    """Wraps RevisionCloudPanel._polygon() and sheet_click() so a new cloud keeps its outline (drawannot calls this)."""
    if getattr(cls, "_fw_keep_cloud", False):
        return
    polygon0, click0 = cls._polygon, cls.sheet_click

    def _polygon(self, _polygon0=polygon0):
        pts = list(self.points)
        s = _polygon0(self)
        if s is not None and getattr(self, "editing", None) is None:
            try:
                cx = sum(q[0] for q in pts) / len(pts)
                cy = sum(q[1] for q in pts) / len(pts)
                _keep(s, {"shape": self.shape.currentText(),
                          "pts": [[q[0] - cx, -(q[1] - cy)] for q in pts]}, self.arc.value())
            except Exception as error:
                _fw_log("drawcloudedit keep polygon", error)
        return s

    def sheet_click(self, p, _click0=click0):
        n = len(self.made)
        out = _click0(self, p)
        if getattr(self, "editing", None) is None and len(self.made) > n and \
                self.shape.currentText() in ("Rectangle", "Ellipse"):
            s = self.made[-1]
            try:
                parts = s.SWCloud.split()          # "Rectangle 40 x 20"
                _keep(s, {"shape": parts[0], "w": float(parts[1]) / 2, "h": float(parts[3]) / 2},
                      self.arc.value())
            except Exception as error:
                _fw_log("drawcloudedit keep box", error)
        return out
    cls._polygon, cls.sheet_click = _polygon, sheet_click
    cls._fw_keep_cloud = True


def outline(geom, shape, arc):
    """The cloud's corner points (svg coordinates about its centre) for shape, keeping its area."""
    pts = geom.get("pts")
    if pts:
        w = max(abs(x) for x, _y in pts)
        h = max(abs(y) for _x, y in pts)
    else:
        w, h = float(geom.get("w", 5.0)), float(geom.get("h", 5.0))
    if shape in ("Irregular polygon", "Freehand"):
        if pts:
            return [tuple(q) for q in pts]
        if geom.get("shape") == "Ellipse":
            m = max(12, int(2 * math.pi * max(w, h) / (2 * arc)))
            return [(w * math.cos(2 * math.pi * i / m), h * math.sin(2 * math.pi * i / m)) for i in range(m)]
        return [(-w, -h), (w, -h), (w, h), (-w, h)]
    if shape == "Ellipse":
        m = max(12, int(2 * math.pi * max(w, h) / (2 * arc)))
        return [(w * math.cos(2 * math.pi * i / m), h * math.sin(2 * math.pi * i / m)) for i in range(m)]
    return [(-w, -h), (w, -h), (w, h), (-w, h)]


def stroke(doc, look):
    """(width mm, dash attribute) from the PM's Line Format, "Document" giving Document Properties'."""
    from . import drawannot as A, drawdocprops as DP
    th = look.get("thick", DOCUMENT)
    width = DP.thickness_mm(th, 0.35, doc) if th and th != DOCUMENT else A.cloud_width(doc)
    st = look.get("line", DOCUMENT)
    if st and st != DOCUMENT:
        d = A.CLOUD_DASHES.get(st, "")
        dash = ' stroke-dasharray="%s"' % d if d else ""
    else:
        dash = A.cloud_dash(doc)
    return width, dash


def redraw(pn, obj):
    from . import drawannot as A, drawannotedit as AE
    geom = _geom(obj)
    shape = pn.shape.currentText()
    arc = pn.arc.value()
    look = {"arc": arc, "line": pn.line.currentText(), "thick": pn.thick.currentText()}
    pts = outline(geom, shape, arc)
    width, dash = stroke(obj.Document, look)
    body = '<path d="%s" fill="none" stroke="#000" stroke-width="%g"%s/>' % (A.cloud_path(pts, 2 * arc), width, dash)
    reach = max(math.hypot(x, y) for x, y in pts) + arc
    at = (float(obj.X), float(obj.Y))
    AE._redraw(obj, lambda: A.svg_symbol(pn.page, "RevisionCloud", body, reach, at, obj.Label, "RevisionCloud"))
    if shape != geom.get("shape"):
        if shape in ("Rectangle", "Ellipse"):
            w = max(abs(x) for x, _y in pts)
            h = max(abs(y) for _x, y in pts)
            geom = {"shape": shape, "w": w, "h": h}
        else:
            geom = {"shape": shape, "pts": [list(q) for q in pts]}
        setattr(obj, GEOM, json.dumps(geom))
    if shape in ("Rectangle", "Ellipse"):
        obj.SWCloud = "%s %g x %g" % (shape, 2 * geom.get("w", 0), 2 * geom.get("h", 0))
    else:
        obj.SWCloud = "%s %d" % (shape, len(geom.get("pts") or []))
    setattr(obj, LOOK, json.dumps(look))


def _line_group(pn):
    from . import drawannot as A, drawdocprops as DP
    from . import drawings as D
    box, lay = D._group("Line Format", pn.form)
    grid = QtWidgets.QGridLayout()
    pn.line = QtWidgets.QComboBox(box)
    pn.line.setObjectName("SWCloudLineStyle")
    pn.line.addItems([DOCUMENT] + list(A.CLOUD_DASHES))
    pn.line.setToolTip("Line style (Document: Document Properties > Revision Clouds)")
    pn.thick = QtWidgets.QComboBox(box)
    pn.thick.setObjectName("SWCloudLineThickness")
    pn.thick.addItems([DOCUMENT] + list(DP.THICKNESS_NAMES))
    pn.thick.setToolTip("Line thickness (Document: Document Properties > Revision Clouds)")
    grid.addWidget(QtWidgets.QLabel("Line style:", box), 0, 0)
    grid.addWidget(pn.line, 0, 1)
    grid.addWidget(QtWidgets.QLabel("Line thickness:", box), 1, 0)
    grid.addWidget(pn.thick, 1, 1)
    lay.addLayout(grid)
    pn.lay.addWidget(box)


def _layer_of(pn, obj):
    if getattr(obj, "SWLayer", "") and getattr(pn, "layer", None) is not None:
        pn.layer.setCurrentText(obj.SWLayer)


def edit_cloud(obj, page=None):
    """The Revision Cloud PM on obj: its settings shown, each change drawn at once, OK keeps, Cancel takes back."""
    from . import drawannot as A, drawannotedit as AE, drawings as D
    if not editable(obj):
        return None
    if page is None:
        page = next((o for o in obj.InList if o.TypeId == "TechDraw::DrawPage"), None) or D.active_page()
    if page is None:
        return None
    pn = A.RevisionCloudPanel(page)
    pn.editing = obj
    pn.made = [obj]                                     # Layer acts on it
    pn.sheet_click = lambda p: False                    # clicks go on to the sheet while it is open
    pn.sheet_move = lambda p: None
    pn.finish = lambda: None                            # no half-drawn cloud to close
    _line_group(pn)
    geom, look = _geom(obj), _look(obj)
    widgets = [pn.shape, pn.arc, pn.line, pn.thick]
    for w in widgets:
        w.blockSignals(True)
    try:
        pn.shape.setCurrentText(geom.get("shape", "Rectangle"))
        pn.arc.setValue(float(look.get("arc", pn.arc.value())))
        pn.line.setCurrentText(look.get("line", DOCUMENT))
        pn.thick.setCurrentText(look.get("thick", DOCUMENT))
    finally:
        for w in widgets:
            w.blockSignals(False)
    _layer_of(pn, obj)
    message = "Change the revision cloud's settings, then OK."
    state = {"pending": False}

    def changed():
        state["pending"] = False
        try:
            redraw(pn, obj)
            pn.doc.recompute()
            pn.say(message)
        except Exception as error:
            pn.say("The revision cloud could not be drawn with these settings: %s" % error)

    def later(*_):
        if not state["pending"]:
            state["pending"] = True
            QtCore.QTimer.singleShot(0, changed)

    for w in (pn.shape, pn.line, pn.thick):
        w.currentTextChanged.connect(later)             # after _shape_changed's own message: this one replaces it
    pn.arc.valueChanged.connect(later)
    pn.say(message)
    D._show(pn)
    EDIT[:] = [pn]
    AE.EDIT[:] = [pn]                                   # a click off it (drawannotedit.close_edit) keeps the change
    return pn


def close_edit():
    from . import drawings as D
    import FreeCADGui as Gui
    if not EDIT:
        return
    pn = EDIT[0]
    EDIT[:] = []
    if D.SHOWN and D.SHOWN[0] is pn and Gui.Control.activeDialog():
        pn.accept()
