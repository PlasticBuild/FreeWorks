# SPDX-License-Identifier: LGPL-2.1-or-later
"""The FreeWorks Loft and Sweep pages: what they have beyond their fields.

FreeCAD's own Loft and Sweep pages had SolidWorks' Curvature Display, and the Loft page its Sketch Tools
(Drag Sketch). Choosing a constraint, a guide curve or a thin wall there moves the feature over to the
FreeWorks Loft or Sweep, whose page had neither. They are on it now, and:
- a list offers only what applies: Default ends need three profiles, the guide twists need guide curves;
- a group none of whose settings apply (Feature Scope of a one-body part) is not shown.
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


from PySide import QtWidgets

from . import loftsweep
from . import simplefeature as sf


def offer(combo, values):
    """The list shows these values (the one the feature has stays, whatever it is)."""
    now = combo.currentText()
    values = [v for v in values]
    if now and now not in values:
        values.append(now)
    if [combo.itemText(i) for i in range(combo.count())] == values:
        return
    was = combo.blockSignals(True)
    combo.clear()
    combo.addItems(values)
    if now:
        combo.setCurrentText(now)
    combo.blockSignals(was)


def _box(title):
    box = QtWidgets.QWidget()
    box.setWindowTitle(title)
    lay = QtWidgets.QVBoxLayout(box)
    lay.setContentsMargins(4, 4, 4, 4)
    box.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Maximum)
    return box


def _drag_sketch(box, obj):
    class Drag(loftsweep._DragSketch):
        def profiles(self):
            f = self.feature()
            out = []
            for source, _subs in (getattr(f, "Profiles", None) or []) if f is not None else []:
                if source.TypeId == "Sketcher::SketchObject" and source not in out:
                    out.append(source)
            return out

        def _moved(self, value):
            super()._moved(value)
            f = self.feature()
            if f is not None and "Invalid" in f.State and hasattr(box, "_fw_page"):
                box._fw_page._show()            # the page says what the move broke
    return Drag(box, obj)


class Page(sf.Panel):
    """A Loft or Sweep page with Sketch Tools (Loft) and Curvature Display."""

    def __init__(self, obj):
        self.curv = self.drag = None
        self._profiles_seen = None
        super().__init__(obj)
        forms = list(self.form) if isinstance(self.form, list) else [self.form]
        try:
            if obj.SWStyleKind in ("Loft", "Cut-Loft"):
                tools = _box("Sketch Tools")
                self.drag = _drag_sketch(tools, obj)
                tools._fw_page = self
                at = next((i for i, b in enumerate(forms) if b.windowTitle() == "Options"), len(forms))
                forms.insert(at, tools)
            from . import curvdisplay
            curved = _box("Curvature Display")
            self.curv = curvdisplay.CurvatureDisplay(lambda: curvdisplay.shown(self.obj), curved)
            self.curv.setTitle("")
            self.curv.setFlat(True)
            curved.layout().addWidget(self.curv)
            forms.append(curved)
        except Exception as _fw_err:
            _fw_log("loftsweeppage.py:boxes", _fw_err)
        self.form = forms

    def _show(self):
        try:
            loftsweep.offered(self, offer)
        except Exception as _fw_err:
            _fw_log("loftsweeppage.py:offered", _fw_err)
        super()._show()

    def _close(self):
        for part, stop in ((self.curv, "close"), (self.drag, "_stop")):
            if part is not None:
                try:
                    getattr(part, stop)()
                except Exception as _fw_err:
                    _fw_log("loftsweeppage.py:close", _fw_err)
        return super()._close()


def install(specs):
    for spec in specs:
        spec.panel = Page
