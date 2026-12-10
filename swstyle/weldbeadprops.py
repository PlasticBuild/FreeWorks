# SPDX-License-Identifier: LGPL-2.1-or-later
"""Weld Bead Properties (a weld bead's right-click menu, as in SOLIDWORKS): weld material, weld process, mass
per unit length, cost per unit mass, time per unit length and number of passes. Kept on the bead (the part
weldment's Weld Bead, or the assembly's Weld Bead feature) as JSON in WeldProperties; the Weld Table's WELD
MATERIAL column reads the material from it."""

import json

import FreeCAD as App

PROP = "WeldProperties"
FIELDS = (("material", "Weld material:", ""), ("process", "Weld process:", ""),
          ("mass_per_length", "Mass per unit length:", 0.0), ("cost_per_mass", "Cost per unit mass:", 0.0),
          ("time_per_length", "Time per unit length:", 0.0), ("passes", "Number of passes:", 1))
MATERIALS = ("", "E6013", "E7018", "ER70S-6", "ER308L", "ER4043", "ER5356")
PROCESSES = ("", "SMAW (stick)", "GMAW (MIG)", "GTAW (TIG)", "FCAW", "SAW")
UNITS = {"mass_per_length": "kg/m", "time_per_length": "min/m"}


def is_bead(obj):
    """A part weldment Weld Bead, or an assembly Weld Bead feature."""
    if type(getattr(obj, "Proxy", None)).__name__ == "WeldBead":
        return True
    try:
        from . import asmfeature
        return getattr(obj, asmfeature.FEATURE_PROP, "") == "Weld"
    except Exception:
        return False


def get(obj):
    out = {k: d for k, _t, d in FIELDS}
    try:
        out.update(json.loads(getattr(obj, PROP, "") or "{}"))
    except ValueError:
        pass
    return out


def put(obj, values):
    clean = {}
    for key, _t, default in FIELDS:
        v = values.get(key, default)
        try:
            clean[key] = type(default)(v)
        except (TypeError, ValueError):
            clean[key] = default
    if PROP not in obj.PropertiesList:
        obj.addProperty("App::PropertyString", PROP, "Weld Bead", "Weld Bead Properties (JSON)")
        obj.setEditorMode(PROP, 2)
    text = json.dumps(clean, sort_keys=True)
    if getattr(obj, PROP) != text:
        setattr(obj, PROP, text)
    return clean


def material(obj):
    """The bead's weld material, or "" when none is set."""
    return str(get(obj).get("material") or "")


def show(obj):
    """The Weld Bead Properties dialog; OK writes the values in one undo step."""
    import FreeCADGui as Gui
    from PySide import QtWidgets
    dlg = QtWidgets.QDialog(Gui.getMainWindow())
    dlg.setWindowTitle("Weld Bead Properties")
    dlg.setObjectName("FW_WeldBeadProperties")
    form = QtWidgets.QFormLayout(dlg)
    vals = get(obj)
    widgets = {}
    for key, text, default in FIELDS:
        if key in ("material", "process"):
            w = QtWidgets.QComboBox()
            w.setEditable(True)
            w.addItems(list(MATERIALS if key == "material" else PROCESSES))
            w.setCurrentText(str(vals.get(key) or ""))
        elif key == "passes":
            w = QtWidgets.QSpinBox()
            w.setRange(1, 999)
            w.setValue(int(vals.get(key) or 1))
        else:
            w = QtWidgets.QDoubleSpinBox()
            w.setRange(0.0, 1.0e9)
            w.setDecimals(4)
            if key in UNITS:
                w.setSuffix(" " + UNITS[key])
            w.setValue(float(vals.get(key) or 0.0))
        w.setObjectName("FW_WeldProp_" + key)
        form.addRow(text, w)
        widgets[key] = w
    buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
    buttons.accepted.connect(dlg.accept)
    buttons.rejected.connect(dlg.reject)
    form.addRow(buttons)
    if not dlg.exec_():
        return False
    new = {}
    for key, w in widgets.items():
        new[key] = w.currentText().strip() if isinstance(w, QtWidgets.QComboBox) else w.value()
    doc = obj.Document
    doc.openTransaction("Weld Bead Properties")
    try:
        put(obj, new)
    finally:
        doc.commitTransaction()
    try:
        _refresh_weld_tables()
    except Exception as error:
        App.Console.PrintLog("FreeCAD: weld tables after Weld Bead Properties: %s\n" % error)
    return True


def _refresh_weld_tables():
    from . import drawtables
    for doc in App.listDocuments().values():
        for t in doc.Objects:
            if getattr(t, "SWTable", "") == "Weld" and "SWWeldSignature" in t.PropertiesList:
                t.SWWeldSignature = ""          # read again on the next refresh
                drawtables.refresh_weld_table(t)
