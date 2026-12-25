# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: picking an area hatch on the sheet opens the Area Hatch/Fill PropertyManager on it. Hatch / Solid /
None, Color, Pattern, Pattern scale, Pattern angle and Layer change it as they are set; OK keeps them, Cancel takes
them back (one undo step), a click off it closes the PM keeping them. None takes the hatch off at OK, as in
SolidWorks.

On by default. Switch: Preferences parameter "HatchPickPM" (Mod/FreeWorks/Drawings) = True.

The hatched area is kept on the hatch when it is made (SWHatchFace, the face in view geometry, and SWHatchSettings),
so the PM draws exactly that area again: install() wraps AreaHatchPanel.hatch(). A hatch made before that has no
area kept: a pick opens nothing, as before (its area cannot be read back from its drawing reliably). The Area to
Hatch group (Region / Boundary) picks a new area, so it is hidden while a placed hatch is edited (no dead controls).
"""

import json

import FreeCAD as App
from PySide import QtCore, QtGui, QtWidgets

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "HatchPickPM"
FACE = "SWHatchFace"
SETTINGS = "SWHatchSettings"
EDIT = []                       # the Area Hatch/Fill PM opened on a picked hatch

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
        return App.ParamGet(PARAM_GROUP).GetBool(PARAM, True)
    except Exception:
        return False


def editable(obj):
    if getattr(obj, "SWAnnotation", "") != "AreaHatch" or getattr(obj, "TypeId", "") != "TechDraw::DrawViewSymbol":
        return False
    try:
        face = getattr(obj, FACE, None)
        return face is not None and not face.isNull() and bool(getattr(obj, SETTINGS, "")) and \
            obj.Document.getObject(getattr(obj, "SWHatchView", "") or "") is not None
    except Exception:
        return False


def settings_of(panel):
    return {"fill": panel.fill_kind(), "pattern": panel.pattern.currentText(), "scale": panel.scale.value(),
            "angle": panel.angle.value(), "color": panel.color.name()}


def keep(panel, s, face):
    """On a hatch just made: its area and the PM's settings, so a pick can open the PM on it."""
    __import__("Part")                      # Part::PropertyPartShape is Part's
    if FACE not in s.PropertiesList:
        s.addProperty("Part::PropertyPartShape", FACE, "FreeCAD", "the hatched area (view geometry)")
        s.setPropertyStatus(FACE, ["Hidden"])
    setattr(s, FACE, face.copy())
    if SETTINGS not in s.PropertiesList:
        s.addProperty("App::PropertyString", SETTINGS, "FreeCAD", "Area Hatch/Fill settings it was made with")
    setattr(s, SETTINGS, json.dumps(settings_of(panel)))
    from . import drawhatchfollow
    drawhatchfollow.later(s.Document.getObject(s.SWHatchView))


def install(cls):
    """Wraps AreaHatchPanel.hatch() (drawannot calls this when it loads)."""
    if getattr(cls, "_fw_keep", False):
        return
    hatch0 = cls.hatch

    def hatch(self, view, face, _hatch0=hatch0):
        n = len(self.made)
        out = _hatch0(self, view, face)
        if getattr(self, "editing", None) is None and len(self.made) > n:
            try:
                keep(self, self.made[-1], face)
            except Exception as error:
                _fw_log("drawhatchedit keep", error)
        return out
    cls.hatch = hatch
    cls._fw_keep = True


def _settings(obj):
    try:
        return json.loads(getattr(obj, SETTINGS, "") or "{}")
    except ValueError:
        return {}


def redraw(pn, obj):
    """The hatch drawn again on its kept area with the panel's settings. None hides it (taken off at OK)."""
    from . import drawedgedangle as ED, drawhatchfollow
    k = pn.fill_kind()
    if k == "None":
        obj.Visibility = False
        return
    view = obj.Document.getObject(obj.SWHatchView)
    face, centre = getattr(obj, FACE).copy(), getattr(obj, "SWHatchCentre", None)
    if centre is not None:                      # (the part got longer: the same area, elsewhere from the middle of the view)
        face.translate(centre - face.BoundBox.Center)
    if ED.is_dangling(obj):
        ED.set_dangling(obj, False)             # (its own picture; the next look says whether its area is there)
    drawhatchfollow.draw(obj, view, face, settings_of(pn), pn.page)
    obj.Visibility = True
    obj.SWHatchPattern = "Solid" if k == "Solid" else pn.pattern.currentText()
    setattr(obj, SETTINGS, json.dumps(settings_of(pn)))


def _show(pn, o):
    widgets = list(pn.fill) + [pn.pattern, pn.scale, pn.angle]
    for b in pn.fill:
        b.setChecked(b.text() == o.get("fill", "Hatch"))       # toggled: the rows shown for that kind
    for w in widgets:
        w.blockSignals(True)
    try:
        pn.pattern.setCurrentText(o.get("pattern", pn.pattern.currentText()))
        pn.scale.setValue(float(o.get("scale", pn.scale.value())))
        pn.angle.setValue(float(o.get("angle", pn.angle.value())))
        pn.color = QtGui.QColor(o.get("color", "#000000"))
    finally:
        for w in widgets:
            w.blockSignals(False)


def edit_hatch(obj, page=None):
    """The Area Hatch/Fill PM on hatch obj: its settings shown, each change drawn at once, OK keeps (None takes it
    off), Cancel takes back."""
    from . import drawings as D
    if not editable(obj):
        return None
    if page is None:
        page = next((o for o in obj.InList if o.TypeId == "TechDraw::DrawPage"), None) or D.active_page()
    if page is None:
        return None
    from . import drawannot as A
    pn = A.AreaHatchPanel(page)
    pn.editing = obj
    pn.made = [obj]                                     # Layer acts on it
    pn.sheet_click = lambda p: False                    # clicks go on to the sheet while it is open
    pn.sheet_move = lambda p: None
    for box in pn.form.findChildren(QtWidgets.QGroupBox):
        if box.title() == "Area to Hatch":
            box.hide()
    _show(pn, _settings(obj))
    if getattr(obj, "SWLayer", "") and getattr(pn, "layer", None) is not None:
        pn.layer.setCurrentText(obj.SWLayer)
    message = "Change the hatch's settings, then OK."
    state = {"pending": False}

    def changed():
        state["pending"] = False
        try:
            redraw(pn, obj)
            pn.doc.recompute()
            pn.say("The hatch is taken off at OK." if pn.fill_kind() == "None" else message)
        except Exception as error:
            pn.say("The hatch could not be drawn with these settings: %s" % error)

    def later(*_):
        if not state["pending"]:
            state["pending"] = True
            QtCore.QTimer.singleShot(0, changed)

    for b in pn.fill:
        b.toggled.connect(later)
    pn.pattern.currentTextChanged.connect(later)
    pn.scale.valueChanged.connect(later)
    pn.angle.valueChanged.connect(later)
    pn.color_button.clicked.connect(later)              # after the colour dialog (connected first) has set it
    accept0 = pn.accept

    def accept():
        try:
            if pn.fill_kind() == "None" and obj.Document is not None:
                pn.made = []
                obj.Document.removeObject(obj.Name)     # SolidWorks: None takes the hatch off
        except Exception as error:
            _fw_log("drawhatchedit none", error)
        return accept0()
    pn.accept = accept
    pn.say(message)
    D.show_picked(pn, obj)
    EDIT[:] = [pn]
    return pn


def close_edit():
    """A click off the picked hatch (the pick cleared) closes its PM, keeping the changes (SolidWorks)."""
    from . import drawings as D
    if not EDIT:
        return
    pn = EDIT[0]
    EDIT[:] = []
    if D.picked_pm() is pn:
        D.end_picked()
