# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Thickness Analysis (Evaluate): how thick the part is under each face, against a
target thickness.

The wall is measured at points spread over each face (wallspread.py): the biggest ball that touches the
face there and stays inside the part. A face has the colour of its thinnest place (for thick regions of
its thickest); the areas in the table are those of the places, so a wall that gets thinner counts only
as far as it is thin.
Show thin regions colours the faces thinner than the target from red (thinnest) to yellow (at the
target) and leaves the rest grey; Show thick regions colours the faces thicker than the target
from yellow (at the target) to blue (thickest). The table lists the thinnest and thickest walls
and how much of the part's area is under the target. As in SolidWorks the colours stay while the
window is open.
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

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtWidgets

from . import calcprogress, evaluate, wallspread, wallthick

SAMPLES = 36                    # points on a face
SAME = 1e-4                     # a wall this little thinner than the target is as thick as it
GREY = (0.75, 0.75, 0.75)


def analyse(shape, corners_zero=False, progress=None, spread=None):
    """[(face index, thinnest wall or None, area)] for each face of shape. progress: calcprogress.Progress,
    a step for each face. spread: a dict that takes, for a face's index, (its thickest wall, [(thickness, area) at each point])."""
    out = []
    for i, (face, got) in enumerate(zip(shape.Faces, wallspread.measure(shape, SAMPLES, corners_zero, progress))):
        out.append((i, got.least if got else None, face.Area))
        if spread is not None and got:
            spread[i] = got.most, got.spots
    return out


def _blend(a, b, t):
    t = max(0.0, min(1.0, t))
    return tuple(a[k] + (b[k] - a[k]) * t for k in range(3))


def colour(t, target, low, high, thin=True):
    """A face's colour: thin regions red to yellow up to the target, thick regions yellow to blue."""
    if t is None:
        return GREY
    if thin:
        if t >= target * (1.0 - SAME):
            return GREY
        return _blend((1.0, 0.0, 0.0), (1.0, 1.0, 0.0), (t - low) / (target - low) if target > low else 1.0)
    if t <= target * (1.0 + SAME):
        return GREY
    return _blend((1.0, 1.0, 0.0), (0.0, 0.3, 1.0), (t - target) / (high - target) if high > target else 1.0)


class ThicknessWindow(evaluate.ReportWindow):
    """SolidWorks: Evaluate > Thickness Analysis: target thickness, thin or thick regions, then
    the colours and the results."""

    def __init__(self):
        super().__init__("Thickness Analysis", ["Result", "Value"])
        self.recalc.setText("Calculate")
        self.colours = evaluate.FaceColours()
        self.options.addWidget(QtWidgets.QLabel("Target thickness:"))
        self.target = QtWidgets.QDoubleSpinBox()
        self.target.setObjectName("SWThicknessTarget")
        self.target.setRange(0.001, 1e6)
        self.target.setDecimals(3)
        self.target.setSuffix(" mm")
        self.target.setValue(1.0)
        evaluate.unit_spin(self.target)                     # shown in the part's units (SolidWorks)
        self.options.addWidget(self.target)
        self.thin = QtWidgets.QRadioButton("Show thin regions")
        self.thin.setObjectName("SWThicknessThin")
        self.thin.setChecked(True)
        self.thick = QtWidgets.QRadioButton("Show thick regions")
        self.thick.setObjectName("SWThicknessThick")
        self.options.addWidget(self.thin)
        self.options.addWidget(self.thick)
        self.options.addStretch(1)
        self.thin.toggled.connect(self._paint)
        self.results = {}
        self.walls = {}
        self.spread = {}

    def compute(self):
        if self.measure(evaluate.visible_bodies()):
            self._paint()

    def measure(self, bodies, corners_zero=False):
        """The walls of bodies, with progress. False: cancelled, the part is back in its own colours and
        nothing is measured."""
        self.walls, self.spread = {}, {}
        shapes = [(obj, obj.Shape) for obj in bodies]
        walls, spread = {}, {}
        with calcprogress.Progress("Thickness Analysis", "Measuring the wall under face %d of %d",
                                   sum(len(s.Faces) for _obj, s in shapes), self.summary) as progress:
            try:
                for obj, shape in shapes:
                    spread[obj.Name] = {}
                    walls[obj.Name] = (obj, analyse(shape, corners_zero, progress, spread[obj.Name]))
            except calcprogress.Cancelled:
                self.results = {}
                self.colours.restore()
                calcprogress.stopped(self, " A lower Resolution, or one body picked, takes less time.")
                return False
            finally:
                wallthick.forget()
        self.walls, self.spread = walls, spread
        return True

    def spots(self):
        """[(thickness, area)] of every place that was measured."""
        return [spot for faces in self.spread.values() for _most, spots in faces.values() for spot in spots]

    def limits(self):
        """(the thinnest wall, the thickest), or None when nothing was measured."""
        thin = [t for _obj, rows in self.walls.values() for _i, t, _a in rows if t is not None]
        return (min(thin), max([most for faces in self.spread.values() for most, _spots in faces.values()] or [max(thin)])) \
            if thin else None

    def shown(self, name, i, least, thin):
        """The wall a face is coloured by: its thinnest place for thin regions, its thickest for thick ones."""
        return least if thin or least is None else max(least, self.spread.get(name, {}).get(i, (least,))[0])

    def _paint(self, *args):
        self.colours.restore()
        target = evaluate.mm_of(self.target)
        limits = self.limits()
        if limits is None:
            self.results = {}
            self.set_rows([(("Thinnest wall", "-"), [])])
            self.summary.setText("No visible solid to analyze.")
            return
        low, high = limits
        thin = self.thin.isChecked()
        thinnest = thickest = None
        for name, (obj, rows) in self.walls.items():
            self.colours.paint(obj, [colour(self.shown(name, i, t, thin), target, low, high, thin) for i, t, _a in rows])
            for i, t, _area in rows:
                if t is None:
                    continue
                if thinnest is None or t < thinnest[0]:
                    thinnest = (t, obj, i)
                most = self.shown(name, i, t, False)
                if thickest is None or most > thickest[0]:
                    thickest = (most, obj, i)
        spots = self.spots()
        area = sum(a for _t, a in spots)
        share = 100.0 * sum(a for t, a in spots if t < target * (1.0 - SAME)) / area if area else 0.0
        doc = App.ActiveDocument.Name if App.ActiveDocument else ""
        self.results = {"thinnest": thinnest[0], "thickest": thickest[0], "under": share}
        self.set_rows([
            (("Thinnest wall", evaluate.len_text(thinnest[0])), [(doc, thinnest[1].Name, "Face%d" % (thinnest[2] + 1))]),
            (("Thickest wall", evaluate.len_text(thickest[0])), [(doc, thickest[1].Name, "Face%d" % (thickest[2] + 1))]),
            (("Target thickness", evaluate.len_text(target)), []),
            (("Area thinner than the target", "%.1f %%" % share), []),
        ])
        self.summary.setText("Red faces are the thinnest, yellow are at the target, gray are outside the range "
                             "shown." if thin else
                             "Yellow faces are at the target, blue are the thickest, gray are thinner than the "
                             "target.")

    def cleanup(self):
        self.colours.restore()


@evaluate.command("SWStyle_ThicknessAnalysis", "Thickness Analysis",
                  "Colors the faces by the wall thickness under them, against a target thickness.")
def thickness_analysis():
    return evaluate._show(ThicknessWindow)


def register():
    if Gui.Command.get("SWStyle_ThicknessAnalysis") is None:
        Gui.addCommand("SWStyle_ThicknessAnalysis", evaluate._Cmd("SWStyle_ThicknessAnalysis"))
