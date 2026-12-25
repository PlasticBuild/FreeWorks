# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Find/Modify (the Utilities' Find/Modify Features): find the sizes in the part by
kind and value, then change them all at once.

Find looks through the features' sizes and angles (an extrude's depth, a fillet's radius, a
pattern's spacing) and the sketches' driving dimensions, of the chosen kind of feature, whose
value lies between From and To. Each match is listed with a tick box. Modify then sets every
ticked one to a value, adds a value to it, or multiplies it by a factor: one "Find/Modify" Undo
step, and the part rebuilds. Sizes held by an expression are listed but left alone.
The window reads and shows lengths in the part's unit; entries() and modify() are in mm and degrees.
"""
import math

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

from . import evaluate, featurepaint

TITLE = "Find/Modify"
SIZES = ("App::PropertyLength", "App::PropertyDistance", "App::PropertyAngle", "App::PropertyFloat",
         "App::PropertyFloatConstraint", "App::PropertyQuantity", "App::PropertyQuantityConstraint")
DIMENSIONS = ("Distance", "DistanceX", "DistanceY", "Radius", "Diameter", "Angle")
SKETCH = "Sketch dimensions"
def _helper(obj):
    """The add-on's own tree rows (Solid Bodies, Material): not features."""
    return type(getattr(obj, "Proxy", None)).__name__.endswith(("Row", "Folder"))


def _modelling(doc):
    return [o for o in doc.Objects if not _helper(o)]


def _value(v):
    return float(v.Value) if hasattr(v, "Value") else float(v)


def _expressions(obj):
    return {path for path, _text in obj.ExpressionEngine}


def entries(doc, kind=None, low=None, high=None):
    """[(object, key, label, value, locked)]: key is a property name, or ("Constraints", i) for a
    sketch dimension; locked when an expression holds it."""
    out = []
    for obj in _modelling(doc):
        is_sketch = obj.isDerivedFrom("Sketcher::SketchObject")
        group = SKETCH if is_sketch else obj.TypeId.split("::")[-1]
        if kind and kind != group:
            continue
        held = _expressions(obj)
        if is_sketch:
            for i, c in enumerate(obj.Constraints):
                if c.Type not in DIMENSIONS or not c.Driving:
                    continue
                value = math.degrees(c.Value) if c.Type == "Angle" else c.Value
                name = c.Name or "%s%d" % (c.Type, i + 1)
                out.append((obj, ("Constraints", i), name, value,
                            ".Constraints.%s" % c.Name in held or ".Constraints[%d]" % i in held))
            continue
        for name in featurepaint.parameters(obj):
            if obj.getTypeIdOfProperty(name) not in SIZES:
                continue
            try:
                value = _value(getattr(obj, name))
            except Exception:
                continue
            out.append((obj, name, featurepaint.words(name), value, name in held))
    return [e for e in out if (low is None or e[3] >= low - 1e-9) and (high is None or e[3] <= high + 1e-9)]


def kinds(doc):
    found = []
    for obj in _modelling(doc):
        group = SKETCH if obj.isDerivedFrom("Sketcher::SketchObject") else obj.TypeId.split("::")[-1]
        if group not in found and (group == SKETCH or any(
                obj.getTypeIdOfProperty(n) in SIZES for n in featurepaint.parameters(obj))):
            found.append(group)
    return sorted(found)


def new_value(old, how, amount):
    if how == "add":
        return old + amount
    if how == "scale":
        return old * amount
    return amount


def is_length(obj, key):
    """The size is a length (the part's unit applies), not an angle or a plain number."""
    if isinstance(key, tuple):
        return obj.Constraints[key[1]].Type != "Angle"
    return getattr(getattr(obj, key), "Unit", None) == App.Units.Length


def shown(entry, unit, mm, decimals=3):
    """The value as the window lists it."""
    obj, key, _label, value, _locked = entry
    if is_length(obj, key):
        return "%.*f %s" % (decimals, value / mm, unit)
    angle = isinstance(key, tuple) or getattr(getattr(obj, key), "Unit", None) == App.Units.Angle
    return "%.3f%s" % (value, "\u00b0" if angle else "")


def modify(items, how, amount, unit=1.0):
    """Changes each (object, key, label, value, locked) not locked; how many changed. unit: what the amount
    of a length is in, in mm."""
    count = 0
    plain = amount
    for obj, key, _label, value, locked in items:
        if locked:
            continue
        amount = plain * unit if how != "scale" and is_length(obj, key) else plain
        v = new_value(value, how, amount)
        if isinstance(key, tuple):
            c = obj.Constraints[key[1]]
            from .fwsketch import modifybox
            modifybox.set_datum(obj, key[1], App.Units.Quantity(v, App.Units.Angle if c.Type == "Angle" else App.Units.Length), c.Type)
        else:
            if getattr(getattr(obj, key), "Unit", None) is not None and obj.getTypeIdOfProperty(key) == "App::PropertyAngle":
                setattr(obj, key, App.Units.Quantity("%.12g deg" % v))
            else:
                setattr(obj, key, v)
        count += 1
    return count


class FindModifyWindow(QtWidgets.QDialog):
    def __init__(self):
        super().__init__(Gui.getMainWindow())
        self.setWindowTitle(TITLE)
        self.setObjectName("SWEvaluate_FindModify")
        self.resize(620, 520)
        lay = QtWidgets.QVBoxLayout(self)
        find = QtWidgets.QGroupBox("Find")
        form = QtWidgets.QFormLayout(find)
        self.kind = QtWidgets.QComboBox()
        self.kind.setObjectName("SWFindKind")
        form.addRow("Feature type:", self.kind)
        self.low = self._number("SWFindFrom", 0.0)
        self.high = self._number("SWFindTo", 1000.0)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.low)
        row.addWidget(QtWidgets.QLabel("to"))
        row.addWidget(self.high)
        self.find_unit = QtWidgets.QLabel()
        row.addWidget(self.find_unit)
        form.addRow("Value from:", row)
        self.find = QtWidgets.QPushButton("Find")
        self.find.setObjectName("SWFindRun")
        self.find.clicked.connect(self.refresh)
        form.addRow(self.find)
        lay.addWidget(find)
        self.table = QtWidgets.QTreeWidget()
        self.table.setObjectName("SWFindResults")
        self.table.setHeaderLabels(["Feature", "Size", "Value"])
        self.table.setRootIsDecorated(False)
        lay.addWidget(self.table, 1)
        mod = QtWidgets.QGroupBox("Modify")
        mrow = QtWidgets.QHBoxLayout(mod)
        self.how = QtWidgets.QComboBox()
        self.how.setObjectName("SWModifyHow")
        self.how.addItem("Set to", "set")
        self.how.addItem("Add", "add")
        self.how.addItem("Multiply by", "scale")
        self.amount = self._number("SWModifyAmount", 1.0)
        self.apply = QtWidgets.QPushButton("Modify")
        self.apply.setObjectName("SWModifyRun")
        self.apply.clicked.connect(self.modify)
        mrow.addWidget(self.how)
        mrow.addWidget(self.amount)
        self.amount_unit = QtWidgets.QLabel()
        mrow.addWidget(self.amount_unit)
        self.how.currentIndexChanged.connect(lambda _i: self.show_unit())
        mrow.addWidget(self.apply)
        mrow.addStretch(1)
        lay.addWidget(mod)
        self.summary = QtWidgets.QLabel("")
        self.summary.setWordWrap(True)
        lay.addWidget(self.summary)
        close = QtWidgets.QPushButton("Close")
        close.clicked.connect(self.close)
        lay.addWidget(close, 0, QtCore.Qt.AlignRight)
        self.found = []
        self.fill_kinds()

    def _number(self, name, value):
        box = QtWidgets.QDoubleSpinBox()
        box.setObjectName(name)
        box.setRange(-1e9, 1e9)
        box.setDecimals(3)
        box.setValue(value)
        return box

    def unit(self):
        """(symbol, mm) of the part's length unit."""
        from . import equations
        return equations._doc_length(App.ActiveDocument) if App.ActiveDocument else ("mm", 1.0)

    def show_unit(self):
        """The unit beside the boxes, and as many decimals as it needs (3 in mm, 4 in inches)."""
        name, mm = self.unit()
        self.decimals = 3 + max(0, round(math.log10(mm)))
        for box in (self.low, self.high, self.amount):
            box.setDecimals(self.decimals)
            box.setToolTip("Lengths in %s, angles in degrees" % name)
        self.find_unit.setText(name)
        self.amount_unit.setText("" if self.how.currentData() == "scale" else name)

    def fill_kinds(self):
        doc = App.ActiveDocument
        self.show_unit()
        self.kind.clear()
        self.kind.addItem("All", "")
        for k in kinds(doc) if doc else []:
            self.kind.addItem(k, k)

    def refresh(self):
        doc = App.ActiveDocument
        self.table.clear()
        if doc is None:
            self.found = []
            return
        self.show_unit()
        name, mm = self.unit()
        low, high, near = self.low.value(), self.high.value(), .5 * 10. ** -self.decimals
        self.found = [e for e in entries(doc, self.kind.currentData() or None)
                      if low - near <= e[3] / (mm if is_length(e[0], e[1]) else 1.) <= high + near]
        for entry in self.found:
            obj, _key, label, _value, locked = entry
            item = QtWidgets.QTreeWidgetItem([obj.Label, label, shown(entry, name, mm, self.decimals)
                                              + ("  (expression)" if locked else "")])
            item.setFlags(item.flags() | QtCore.Qt.ItemIsUserCheckable)
            item.setCheckState(0, QtCore.Qt.Unchecked if locked else QtCore.Qt.Checked)
            if locked:
                item.setFlags(item.flags() & ~QtCore.Qt.ItemIsEnabled)
            self.table.addTopLevelItem(item)
        for i in range(3):
            self.table.resizeColumnToContents(i)
        self.summary.setText("%d sizes found." % len(self.found))

    def chosen(self):
        return [e for i, e in enumerate(self.found)
                if self.table.topLevelItem(i).checkState(0) == QtCore.Qt.Checked]

    def modify(self):
        doc = App.ActiveDocument
        items = self.chosen()
        if doc is None or not items:
            self.summary.setText("Find the sizes to change first, and tick them.")
            return
        doc.openTransaction(TITLE)
        try:
            count = modify(items, self.how.currentData(), self.amount.value(), self.unit()[1])
            doc.recompute()
        except Exception as error:
            # a size the part cannot have: none is changed
            doc.abortTransaction()
            doc.recompute()
            self.refresh()
            self.summary.setText("No size changed: %s" % error)
            return
        doc.commitTransaction()
        self.refresh()
        self.summary.setText("%d sizes changed." % count)

    def closeEvent(self, event):
        evaluate._OPEN.pop(type(self).__name__, None)
        super().closeEvent(event)


@evaluate.command("SWStyle_FindModify", TITLE,
                  "Finds the part's sizes by feature type and value, and changes them all at once.")
def find_modify():
    win = evaluate._OPEN.get(FindModifyWindow.__name__)
    if win is None or not win.isVisible():
        win = FindModifyWindow()
        evaluate._OPEN[FindModifyWindow.__name__] = win
    else:
        win.fill_kinds()
    win.show()
    win.raise_()
    win.activateWindow()
    return win


def register():
    if Gui.Command.get("SWStyle_FindModify") is None:
        Gui.addCommand("SWStyle_FindModify", evaluate._Cmd("SWStyle_FindModify"))
