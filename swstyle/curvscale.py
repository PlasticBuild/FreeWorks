# SPDX-License-Identifier: LGPL-2.1-or-later
"""curvscale-050: Document Properties > Model Display gets SolidWorks' Curvature... button, which sets the
curvature value each colour of the Curvature display stands for.

SolidWorks colours a model by curvature (View > Display > Curvature) from black (flat) through blue, green
and yellow to red (tight), and "to change the color range" its users go to "the Curvature button inside of
the Model Display section of the Document Properties" (GoEngineer, "Investigating Continuity and Curvature
in SOLIDWORKS (Part 3)", 2018; SolidWorks Help, "Setting Curvature Values"). FreeWorks' Curvature used a
fixed range (black at radius 1000 mm and more, red at 1 mm and less) and its Model Display page had no
Curvature button, so a small part (all of it red) or a large one (all of it black) could not be read.

With this on, Model Display has a Curvature... button (under Ignore feature colors). It opens Curvature
Scale: the five colours, Black, Blue, Green, Yellow and Red, each with the curvature it stands for
(1/mm) and the same value as a radius (mm); typing either one sets the other. The values must rise from
Black to Red. Reset puts back FreeWorks' range (Black 0.001, Blue 0.00562, Green 0.0316, Yellow 0.178,
Red 1 per mm: radius 1000, 178, 31.6, 5.62 and 1 mm). OK keeps the values in the document (its own
Document Properties, saved with the file) and redraws Curvature if it is on; colours between two
values blend, as before (on a log scale).

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/DocCurvatureScale (bool; the next time
Options opens).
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


import math
import time

import FreeCAD as App

PARAM = "DocCurvatureScale"
PAGE, TEXT = "Model Display", "Curvature scale"
NAMES = ("Black", "Blue", "Green", "Yellow", "Red")
COLOURS = ((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, 0.85, 0.0), (1.0, 1.0, 0.0), (1.0, 0.0, 0.0))
DEFAULTS = tuple(10.0 ** (-3.0 + 0.75 * i) for i in range(5))   # 1/mm: FreeWorks' fixed range (0.001 to 1, log steps)
BUTTON = "Curvature..."
_CACHE = [0.0, None, None]          # (time read, document name, stops): colour() runs for every mesh point


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


def parse(text):
    """Five rising curvatures from "a,b,c,d,e", else None."""
    try:
        vals = [float(t) for t in str(text or "").split(",")]
    except ValueError:
        return None
    if len(vals) != 5 or vals[0] <= 0 or any(b <= a for a, b in zip(vals, vals[1:])):
        return None
    return tuple(vals)


def encode(vals):
    return ",".join("%.6g" % v for v in vals)


def stops(doc=None):
    """The document's five curvatures (1/mm), the defaults when it keeps none."""
    doc = doc if doc is not None else App.ActiveDocument
    try:
        from . import optionspages
        got = parse(optionspages.doc_value(doc, PAGE, TEXT, ""))
    except Exception as _fw_err:
        _fw_log("curvscale.py:stops", _fw_err)
        got = None
    return got or DEFAULTS


def set_stops(vals, doc=None):
    from . import optionspages
    vals = parse(encode(vals))
    if vals is None:
        raise ValueError("the values must rise from Black to Red")
    doc = doc if doc is not None else App.ActiveDocument
    if doc is not None and doc is not App.ActiveDocument:
        meta = dict(doc.Meta)
        meta[optionspages.DOC_META + optionspages._store_key(PAGE, TEXT)] = encode(vals)
        doc.Meta = meta
    else:
        optionspages._doc_set(PAGE, TEXT, encode(vals))
    forget()


def forget():
    _CACHE[0], _CACHE[1], _CACHE[2] = 0.0, None, None


def _current():
    doc = App.ActiveDocument
    name = getattr(doc, "Name", None)
    now = time.monotonic()
    if _CACHE[2] is None or _CACHE[1] != name or now - _CACHE[0] > 1.0:
        _CACHE[0], _CACHE[1], _CACHE[2] = now, name, stops(doc)
    return _CACHE[2]


def colour_for(k, vals):
    """The colour of curvature k (1/mm) on the scale vals: black up to vals[0], red from vals[4], log blend."""
    k = abs(k)
    if k <= vals[0]:
        return COLOURS[0]
    if k >= vals[-1]:
        return COLOURS[-1]
    lk = math.log10(k)
    for i in range(4):
        if k <= vals[i + 1]:
            a0, a1 = math.log10(vals[i]), math.log10(vals[i + 1])
            t = (lk - a0) / (a1 - a0)
            c0, c1 = COLOURS[i], COLOURS[i + 1]
            return tuple(c0[j] + (c1[j] - c0[j]) * t for j in range(3))
    return COLOURS[-1]


def colour(k):
    """evaluate2.curvature_colour: the document's scale while the switch is on, else None (the fixed range)."""
    if not enabled():
        return None
    return colour_for(k, _current())


# ---------------------------------------------------------------- the dialog
def _dialog_class():
    from PySide import QtCore, QtGui, QtWidgets

    class CurvatureScale(QtWidgets.QDialog):
        def __init__(self, parent=None, doc=None):
            super().__init__(parent)
            self.setObjectName("SWCurvatureScale")
            self.setWindowTitle("Curvature Scale")
            self.doc = doc if doc is not None else App.ActiveDocument
            lay = QtWidgets.QVBoxLayout(self)
            grid = QtWidgets.QGridLayout()
            grid.addWidget(QtWidgets.QLabel("Color"), 0, 0, 1, 2)
            grid.addWidget(QtWidgets.QLabel("Curvature (1/mm)"), 0, 2)
            grid.addWidget(QtWidgets.QLabel("Radius (mm)"), 0, 3)
            self.curv, self.radius = [], []
            self._busy = False
            for i, name in enumerate(NAMES):
                sw = QtWidgets.QLabel()
                sw.setFixedSize(22, 14)
                r, g, b = (int(round(c * 255)) for c in COLOURS[i])
                sw.setStyleSheet("background: rgb(%d,%d,%d); border: 1px solid #666;" % (r, g, b))
                grid.addWidget(sw, i + 1, 0)
                grid.addWidget(QtWidgets.QLabel(name), i + 1, 1)
                c = QtWidgets.QDoubleSpinBox()
                c.setObjectName("SWCurvatureScale" + name)
                c.setDecimals(6)
                c.setRange(1e-6, 1e6)
                rr = QtWidgets.QDoubleSpinBox()
                rr.setObjectName("SWCurvatureScale%sRadius" % name)
                rr.setDecimals(4)
                rr.setRange(1e-6, 1e6)
                c.valueChanged.connect(lambda v, k=i: self._from_curv(k))
                rr.valueChanged.connect(lambda v, k=i: self._from_radius(k))
                grid.addWidget(c, i + 1, 2)
                grid.addWidget(rr, i + 1, 3)
                self.curv.append(c)
                self.radius.append(rr)
            lay.addLayout(grid)
            self.note = QtWidgets.QLabel("")
            self.note.setObjectName("SWCurvatureScaleNote")
            self.note.setWordWrap(True)
            lay.addWidget(self.note)
            row = QtWidgets.QHBoxLayout()
            self.reset = QtWidgets.QPushButton("Reset")
            self.reset.setObjectName("SWCurvatureScaleReset")
            self.reset.setToolTip("Puts back FreeCAD's curvature range")
            self.reset.clicked.connect(lambda _c=False: self.set_values(DEFAULTS))
            row.addWidget(self.reset)
            row.addStretch(1)
            box = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
            box.accepted.connect(self.accept)
            box.rejected.connect(self.reject)
            row.addWidget(box)
            lay.addLayout(row)
            self.set_values(stops(self.doc))

        def set_values(self, vals):
            self._busy = True
            for i, v in enumerate(vals):
                self.curv[i].setValue(v)
                self.radius[i].setValue(1.0 / v)
            self._busy = False
            self.note.setText("")

        def values(self):
            return tuple(c.value() for c in self.curv)

        def _from_curv(self, i):
            if self._busy:
                return
            self._busy = True
            v = self.curv[i].value()
            self.radius[i].setValue(1.0 / v if v > 0 else 0.0)
            self._busy = False

        def _from_radius(self, i):
            if self._busy:
                return
            self._busy = True
            v = self.radius[i].value()
            self.curv[i].setValue(1.0 / v if v > 0 else 0.0)
            self._busy = False

        def accept(self):
            vals = self.values()
            if parse(encode(vals)) is None:
                self.note.setText("The curvature must rise from Black to Red (a smaller radius each row).")
                return
            try:
                set_stops(vals, self.doc)
            except Exception as error:
                self.note.setText(str(error))
                return
            redraw()
            super().accept()

    return CurvatureScale


def dialog(parent=None, doc=None):
    return _dialog_class()(parent, doc)


def open_dialog(parent=None):
    if App.ActiveDocument is None:
        return None
    d = dialog(parent)
    d.exec()
    return d


def redraw():
    """New values: the Curvature display (if on) is drawn again with them."""
    try:
        from . import evaluate2
        evaluate2._MESH_CACHE.clear()
        if evaluate2.CURVATURE.on:
            evaluate2.CURVATURE.show()
    except Exception as _fw_err:
        _fw_log("curvscale.py:redraw", _fw_err)


# ---------------------------------------------------------------- Model Display's button
def add_button(pages):
    """optionspages.document_pages: Curvature... on Model Display (after Ignore feature colors)."""
    if not enabled():
        return pages
    try:
        from . import optionspages
        for page in pages:
            if page[0] != PAGE:
                continue
            groups = page[1]
            if not groups:
                return pages
            settings = groups[0][1]
            if any(getattr(s, "text", "") == BUTTON for s in settings):
                return pages
            at = len(settings)
            for i, s in enumerate(settings):
                if getattr(s, "text", "") == "Ignore feature colors":
                    at = i + 1
            settings.insert(at, optionspages.Button(BUTTON, open_dialog,
                                                    "Sets the curvature each colour of Curvature stands for"))
            return pages
    except Exception as _fw_err:
        _fw_log("curvscale.py:button", _fw_err)
    return pages


_installed = []


def install():
    """evaluate2.install: wrap optionspages.document_pages once (the switch is read each time Options opens)."""
    if _installed:
        return
    try:
        from . import optionspages
        base = optionspages.document_pages

        def document_pages(*args, **kw):
            return add_button(base(*args, **kw))
        document_pages._fw_curvscale = True
        optionspages.document_pages = document_pages
        _installed.append(base)
    except Exception as _fw_err:
        _fw_log("curvscale.py:install", _fw_err)
