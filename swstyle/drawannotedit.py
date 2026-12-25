# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: picking a Surface Finish, Geometric Tolerance, Datum Feature, Weld Symbol or Datum Target on the sheet opens its
PropertyManager on it, with its settings. Each change redraws the symbol in place; OK keeps the changes (one undo
step), Cancel takes them back, a click off it closes the PM keeping them. Format and Layer act on it as when it
was placed. (Balloons: drawballoonedit.py.)

On by default. Switch: Preferences parameter "SymbolPickPM" (Mod/FreeWorks/Drawings) = True;
Datum Target also needs "DatumTargetPickPM" = True; Revision Cloud "RevisionCloudPickPM" = True (drawcloudedit.py). Its Datum Target PM shows Target area, size, height, the three
datum references, Target symbol, size outside and Bent leader, and redraws the target (symbol, leader and the
target area on the part) as they change.

A surface finish, tolerance or weld symbol keeps the PM's settings when it is placed (install() wraps the panels' place();
SWPMSettings: every named control's value, the leader end and jog points), so the PM can show and redraw it
exactly. One placed before that has no settings kept: a pick opens nothing, as before (its look and leader
cannot be read back from its drawing). A datum feature keeps what it needs in its own properties.
"""

import json

import FreeCAD as App
from PySide import QtCore, QtWidgets

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "SymbolPickPM"
# Datum Target: also opens on a pick when "DatumTargetPickPM" is on too (on by default)
PARAM_TARGET = "DatumTargetPickPM"
SETTINGS = "SWPMSettings"
KINDS = ("SurfaceFinish", "GeometricTolerance", "DatumFeature", "WeldSymbol", "DatumTarget", "RevisionCloud")
EDIT = []                       # the PM opened on a picked symbol
SKIP = ("SWLayerCombo",)        # Layer is the layer group's own (it acts on panel.made)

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


def target_enabled():
    try:
        return App.ParamGet(PARAM_GROUP).GetBool(PARAM_TARGET, True)
    except Exception:
        return False


def editable(obj):
    """True when obj is a FreeWorks symbol the PM can open on."""
    kind = getattr(obj, "SWAnnotation", "")
    if kind not in KINDS or getattr(obj, "TypeId", "") != "TechDraw::DrawViewSymbol":
        return False
    if kind == "RevisionCloud":         # its own PM (drawcloudedit, "RevisionCloudPickPM")
        from . import drawcloudedit
        return drawcloudedit.editable(obj)
    if kind == "DatumTarget" and not target_enabled():
        return False
    if kind == "DatumFeature":
        return bool(getattr(obj, "SWDatum", "")) and "SWTip" in obj.PropertiesList
    return bool(getattr(obj, SETTINGS, ""))


# ----------------------------------------------------------------------------------------------- the PM's values
def _controls(panel):
    """[(key, widget)] of the PM's named controls, in the order they were made (key: name#n for repeats); the
    Weld Symbol's Properties box (panel.props) too."""
    from . import drawannot as A
    seen, out = {}, []
    widgets = panel.form.findChildren(QtWidgets.QWidget)
    props = getattr(panel, "props", None)
    if isinstance(props, QtWidgets.QWidget):
        widgets += props.findChildren(QtWidgets.QWidget)
    for w in widgets:
        name = w.objectName()
        if not name.startswith("SW") or name in SKIP:
            continue
        if not isinstance(w, (QtWidgets.QLineEdit, QtWidgets.QPlainTextEdit, QtWidgets.QComboBox,
                              QtWidgets.QAbstractSpinBox, QtWidgets.QAbstractButton, QtWidgets.QGroupBox,
                              A._ButtonChoice)):
            continue
        if isinstance(w, QtWidgets.QAbstractButton) and isinstance(w.parentWidget(), A._ButtonChoice):
            continue                                    # its row is kept as one choice
        if isinstance(w, QtWidgets.QLineEdit) and isinstance(w.parentWidget(), QtWidgets.QAbstractSpinBox):
            continue
        if isinstance(w, QtWidgets.QAbstractButton) and not w.isCheckable():
            continue
        if isinstance(w, QtWidgets.QGroupBox) and not w.isCheckable():
            continue
        n = seen.get(name, 0)
        seen[name] = n + 1
        out.append(("%s#%d" % (name, n), w))
    return out


def _value(w):
    if isinstance(w, QtWidgets.QPlainTextEdit):
        return w.toPlainText()
    if isinstance(w, QtWidgets.QLineEdit):
        return w.text()
    if isinstance(w, QtWidgets.QComboBox) or hasattr(w, "currentText"):
        return w.currentText()
    if isinstance(w, QtWidgets.QAbstractSpinBox):
        return w.value()
    return bool(w.isChecked())


def capture(panel):
    return {k: _value(w) for k, w in _controls(panel)}


def restore(panel, values):
    """The panel's controls set to values (twice: a choice can show or fill another control)."""
    for _ in range(2):
        later = []
        for key, w in _controls(panel):
            if key not in values:
                continue
            v = values[key]
            try:
                if isinstance(w, QtWidgets.QPlainTextEdit):
                    if w.toPlainText() != v:
                        w.setPlainText(v)
                elif isinstance(w, QtWidgets.QLineEdit):
                    if w.text() != v:
                        w.setText(v)
                elif isinstance(w, QtWidgets.QComboBox) or hasattr(w, "setCurrentText"):
                    if w.currentText() != v:
                        w.setCurrentText(v)
                elif isinstance(w, QtWidgets.QAbstractSpinBox):
                    w.setValue(v)
                elif bool(v):
                    later.append(w)                     # checked ones last: an exclusive group unchecks the rest
                else:
                    w.setChecked(False)
            except Exception as error:
                _fw_log("drawannotedit restore %s" % key, error)
        for w in later:
            w.setChecked(True)


def _changed_signals(w):
    if isinstance(w, QtWidgets.QPlainTextEdit):
        return [w.textChanged]
    if isinstance(w, QtWidgets.QLineEdit):
        return [w.editingFinished]
    if isinstance(w, QtWidgets.QComboBox) or hasattr(w, "currentTextChanged"):
        return [w.currentTextChanged]
    if isinstance(w, QtWidgets.QAbstractSpinBox):
        return [w.valueChanged]
    return [w.toggled]


# ---------------------------------------------------------------------------------------------- kept at placing
def keep_settings(panel, s, p, tip):
    """On a symbol just placed: the PM's values, its leader end and jogs, so a pick can open the PM on it."""
    if s is None:
        return
    jogs = [list(j) for j in (getattr(panel, "_jogs", None) or ())]
    data = {"values": capture(panel), "tip": list(tip) if tip is not None else None, "jogs": jogs,
            "at": [float(p[0]), float(p[1])]}
    if SETTINGS not in s.PropertiesList:
        s.addProperty("App::PropertyString", SETTINGS, "FreeCAD", "PropertyManager settings it was made with")
    setattr(s, SETTINGS, json.dumps(data))


def install(*classes):
    """Wraps the place() of SurfaceFinishPanel, GeometricTolerancePanel, WeldSymbolPanel and DatumTargetPanel (drawannot
    calls this when it loads)."""
    for cls in classes:
        if getattr(cls, "_fw_keep", False):
            continue
        place0 = cls.place

        def place(self, p, tip, _place0=place0):
            s = _place0(self, p, tip)
            if getattr(self, "editing", None) is None:
                try:
                    keep_settings(self, getattr(s, "_o", s), p, tip)
                except Exception as error:
                    _fw_log("drawannotedit keep", error)
            return s
        cls.place = place
        cls._fw_keep = True


# ----------------------------------------------------------------------------------------------- redrawing
class _Same:
    """Stands in for the new symbol a panel's place() makes: the picked one, its drawing replaced."""

    def __init__(self, obj):
        object.__setattr__(self, "_o", obj)

    def addProperty(self, kind, name, *rest):
        if name not in self._o.PropertiesList:
            self._o.addProperty(kind, name, *rest)
        return self

    def __getattr__(self, name):
        return getattr(self._o, name)

    def __setattr__(self, name, value):
        setattr(self._o, name, value)


def _redraw(obj, make):
    """Run make() (which calls drawannot.svg_symbol once) with svg_symbol drawing on obj instead of a new one."""
    from . import drawannot as A
    svg0 = A.svg_symbol

    def svg_symbol(page, name, body, reach, at, label, kind):
        font = A.doc_font(page.Document)
        if font:
            body = A.with_font(body, font)
        obj.Symbol = A.symbol_svg(body, reach)
        return _Same(obj)
    A.svg_symbol = svg_symbol
    try:
        make()
    finally:
        A.svg_symbol = svg0
    if getattr(obj, "SWLayer", ""):
        from . import drawpmparts as PP
        PP.apply_layer(obj)                     # the layer's look on the new drawing


def _settings(obj):
    try:
        return json.loads(getattr(obj, SETTINGS, "") or "{}")
    except ValueError:
        return {}


def redraw_placed(panel, obj):
    """A surface finish or tolerance drawn again from the panel's values, at its place, to its leader end."""
    data = _settings(obj)
    tip = tuple(data["tip"]) if data.get("tip") else None
    at = (float(obj.X), float(obj.Y))                       # moved since: its leader end stays where it was
    try:
        if panel.leader_type() == "No Leader":
            tip = None                                      # SolidWorks: No Leader takes the leader off
    except Exception as error:
        _fw_log("drawannotedit leader", error)
    panel._jogs = [tuple(j) for j in data.get("jogs") or []]
    try:
        _redraw(obj, lambda: panel.place(at, tip))
    finally:
        panel._jogs = []
    data["values"] = capture(panel)
    setattr(obj, SETTINGS, json.dumps(data))


def redraw_datum(panel, obj):
    """A datum feature drawn again from the panel's label, style and text (DatumFeaturePanel.sheet_click's way)."""
    from . import drawannot as A
    letter = panel.label.text().strip() or obj.SWDatum
    if panel.doc_style.isChecked():
        frame, leader = A.doc_datum_style(obj.Document)
    else:
        frame, leader = panel.frame.currentText(), panel.leader_style.currentText()
    tip = (float(obj.SWTip.x), float(obj.SWTip.y))
    at = (float(obj.X), float(obj.Y))
    text = panel.text.toPlainText()
    body, reach = A.datum_svg(letter, at, tip, frame, leader, text)
    _redraw(obj, lambda: A.svg_symbol(panel.page, "DatumFeature", body, reach, at, obj.Label, "DatumFeature"))
    obj.SWDatum = letter
    obj.SWDatumStyle = "%s|%s" % (frame, leader)
    if "SWDatumDoc" in obj.PropertiesList:
        obj.SWDatumDoc = bool(panel.doc_style.isChecked())
    if text or "SWDatumText" in obj.PropertiesList:
        if "SWDatumText" not in obj.PropertiesList:
            obj.addProperty("App::PropertyString", "SWDatumText", "FreeCAD", "text under the datum frame")
        obj.SWDatumText = text


def _show_datum(panel, obj):
    panel.label.setText(obj.SWDatum)
    frame, _sep, leader = (getattr(obj, "SWDatumStyle", "") or "").partition("|")
    panel.doc_style.setChecked(bool(getattr(obj, "SWDatumDoc", True)))
    if frame:
        panel.frame.setCurrentText(frame)
    if leader:
        panel.leader_style.setCurrentText(leader)
    panel.doc_style.setChecked(bool(getattr(obj, "SWDatumDoc", True)))      # the leader pick turned it off
    panel.text.setPlainText(getattr(obj, "SWDatumText", "") or "")


# ----------------------------------------------------------------------------------------------- the PM
PANELS = {"SurfaceFinish": "SurfaceFinishPanel", "GeometricTolerance": "GeometricTolerancePanel",
          "DatumFeature": "DatumFeaturePanel", "WeldSymbol": "WeldSymbolPanel", "DatumTarget": "DatumTargetPanel"}


def edit_symbol(obj, page=None):
    """The symbol's PM on obj: its settings shown, each change drawn at once, OK keeps, Cancel takes back."""
    from . import drawannot as A, drawings as D
    if not editable(obj):
        return None
    if obj.SWAnnotation == "RevisionCloud":
        from . import drawcloudedit
        return drawcloudedit.edit_cloud(obj, page)
    if page is None:
        page = next((o for o in obj.InList if o.TypeId == "TechDraw::DrawPage"), None) or D.active_page()
    if page is None:
        return None
    kind = obj.SWAnnotation
    pn = getattr(A, PANELS[kind])(page)
    pn.editing = obj
    pn.made = [obj]                     # Format and Layer act on it
    pn.sheet_click = lambda p: False    # clicks go on to the sheet while it is open
    pn.sheet_move = lambda p: None
    controls = _controls(pn)
    for _k, w in controls:
        w.blockSignals(True)
    try:
        if kind == "DatumFeature":
            _show_datum(pn, obj)
        else:
            restore(pn, _settings(obj).get("values") or {})
    finally:
        for _k, w in controls:
            w.blockSignals(False)
    if kind == "DatumFeature":
        pn.frame.setVisible(not pn.doc_style.isChecked())
    if getattr(obj, "SWLayer", "") and getattr(pn, "layer", None) is not None:
        pn.layer.setCurrentText(obj.SWLayer)
    message = "Change the %s's settings, then OK." % pn.TITLE.lower()

    def changed():
        pn._fw_pending = False
        try:
            if kind == "DatumFeature":
                redraw_datum(pn, obj)
            else:
                redraw_placed(pn, obj)
            pn.doc.recompute()
            pn.say(message)
        except Exception as error:
            pn.say("The symbol could not be drawn with these settings: %s" % error)

    def later(*_):
        if not getattr(pn, "_fw_pending", False):
            pn._fw_pending = True
            QtCore.QTimer.singleShot(0, changed)

    for _k, w in controls:
        if kind == "RevisionSymbol" and w is pn.rev:
            # Apply the letter inside the current edit transaction. A queued
            # editingFinished could run after OK or Cancel had closed it.
            w.textChanged.connect(lambda _text: changed())
            continue
        if isinstance(w, QtWidgets.QLineEdit):
            # drawn as it is typed, as SolidWorks does. editingFinished waits for the focus to leave, which a click
            # on OK does not make happen, so the last value typed was lost.
            w.textChanged.connect(lambda _text: changed())
            continue
        for sig in _changed_signals(w):
            sig.connect(later)
    pn.say(message)
    D.show_picked(pn, obj)
    EDIT[:] = [pn]
    return pn


def close_edit():
    """A click off the picked symbol (the pick cleared) closes its PM, keeping the changes (SolidWorks)."""
    from . import drawings as D
    if not EDIT:
        return
    pn = EDIT[0]
    EDIT[:] = []
    if D.picked_pm() is pn:
        D.end_picked()
