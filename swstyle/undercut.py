# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Undercut Analysis (Evaluate): which faces a two-part mould pulling apart along a
direction could not release.

Each face is sampled; from each sample a ray goes out along the direction of pull (direction 1)
and against it (direction 2), and a sample is seen from a side when its ray leaves the part
without hitting it. A face that faces direction 1 (its normal has a part along the pull) is:
- No undercut when every sample is seen from direction 1;
- Direction 1 undercut when only some are (the part hangs over it);
- Occluded undercut when none is.
Faces facing direction 2 are judged the same way from below (Direction 2 undercut). A face
whose normal turns from one side to the other is a Straddle undercut; a face along the pull
(a wall) is No undercut when seen whole from either side, and Occluded when some of it is seen
from neither. The faces are coloured while the window is open, with a count per class; as in
Draft Analysis, a planar face or a straight edge picked before Calculate sets the direction.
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
import Part
from PySide import QtWidgets

from . import calcprogress, evaluate, wallspread, wallthick

V = App.Vector
SAMPLES = 25        # points on a face, with three beside each edge
CLASSES = ("dir1", "dir2", "occluded", "straddle", "none")
LABELS = {"dir1": "Direction1 undercut", "dir2": "Direction2 undercut", "occluded": "Occluded undercut",
          "straddle": "Straddle undercut", "none": "No undercut"}
COLOURS = {"dir1": (0.85, 0.0, 0.0), "dir2": (1.0, 0.85, 0.0), "occluded": (0.55, 0.0, 0.75),
           "straddle": (0.2, 0.55, 1.0), "none": (0.0, 0.75, 0.0)}
LEGEND = ("Red faces face direction 1 but the part hangs over some of them, yellow the same for direction 2, purple "
          "faces cannot be seen from either side, blue faces turn from one side to the other, green faces release.")
TILT = 0.06         # degrees: a wall that leans less stands along the pull


def _samples(face):
    """(point, normal) spread over the face and close to its edges, where a small overhang begins."""
    out = []
    for u, v, _area in wallspread.points(face, SAMPLES):
        try:
            out.append((face.valueAt(u, v), face.normalAt(u, v)))
        except Exception:
            continue
    aside = max(5e-3, 1e-4 * face.BoundBox.DiagonalLength)
    for edge in face.Edges:
        first, last = edge.ParameterRange
        for share in (0.02, 0.5, 0.98):
            try:
                t = first + (last - first) * share
                p, along = edge.valueAt(t), edge.tangentAt(t)
                n = face.normalAt(*face.Surface.parameter(p))
                for way in (1.0, -1.0):
                    u, v = face.Surface.parameter(p + n.cross(along) * (aside * way))
                    if face.isPartOfDomain(u, v):
                        q = face.valueAt(u, v)
                        if (q - p).Length < 2.0 * aside:
                            out.append((q, face.normalAt(u, v)))
                            break
            except Exception:           # (the tip of a cone)
                continue
    return out


def _meets(start, pull, reach, box):
    """Whether the ray passes through a face's box (wallthick's rows: the six sides first)."""
    near, far = 0.0, reach
    for k in range(3):
        s, d = start[k], pull[k]
        if abs(d) < 1e-12:
            if not box[k] <= s <= box[k + 3]:
                return False
            continue
        a, b = (box[k] - s) / d, (box[k + 3] - s) / d
        near, far = max(near, min(a, b)), min(far, max(a, b))
        if near > far:
            return False
    return True


def _seen(solid, point, normal, pull, reach, tick=None):
    """Whether a ray from point (just off the face) along pull leaves the part untouched."""
    if tick is not None:
        tick()
    start = point + normal * 1e-3 + pull * 1e-3
    # the ray ends outside: when it passes no face's box, or passes its faces with a gap, it never met the part
    rows = [row for row in wallthick.boxes(solid, tick) if _meets(start, pull, reach, row)]
    if not rows:
        return True
    ray = Part.LineSegment(start, start + pull * reach).toShape()
    try:
        if ray.distToShape(wallthick.faces_shape(solid, rows))[0] > 5e-4:     # it starts 1e-3 off its own face
            return True
        inside = ray.common(solid)
    except Exception:
        return True
    return not inside.Edges or sum(e.Length for e in inside.Edges) < 1e-6


def _covers(solid, point, normal, way, reach):
    """The face of the solid that a ray from point along way meets first (its number), or None."""
    start = point + normal * 1e-3 + way * 1e-3
    ray = Part.LineSegment(start, start + way * reach).toShape()
    first = None
    for row in wallthick.boxes(solid):
        if _meets(start, way, reach, row):
            far, pairs = ray.distToShape(row[7])[:2]
            if far < 1e-6:
                at = min((a - start).dot(way) for a, _b in pairs)
                if first is None or at < first[0]:
                    first = at, row[6]
    return first[1] if first else None


def classify(solid, face, pull, tick=None, hidden=None):
    """The face's class. Only the rays the answer needs are sent out. hidden: a list that takes the rays that ended on the part,
    (point, normal, direction): the face they meet is under this one there, however small this one is."""
    reach = solid.BoundBox.DiagonalLength * 2 + 1.0
    points = _samples(face)
    if not points:
        return "none"
    low, high = evaluate.draft_range(face, pull)
    up, down = high > TILT, low < -TILT

    def seen(p, n, way):
        free = _seen(solid, p, n, way, reach, tick)
        if not free and hidden is not None:
            hidden.append((p, n, way))
        return free
    if up and down:
        return "straddle"
    if up or down:
        way = pull if up else -pull
        free = [seen(p, n, way) for p, n in points]
        return "none" if all(free) else ("dir1" if up else "dir2") if any(free) else "occluded"
    # a wall: seen whole from one side, or every point from either
    first = [_seen(solid, p, n, pull, reach, tick) for p, n in points]
    if all(first):
        return "none"
    second = [_seen(solid, p, n, -pull, reach, tick) for (p, n), a in zip(points, first) if not a]
    return "none" if all(second) else "occluded"


def analyse(shape, pull, progress=None, base=None):
    """[class] per face of shape. base: a point of the parting line; a face above it is judged against
    direction 1, one below it against direction 2. progress: calcprogress.Progress, a step for each face."""
    out, hidden, place, under = [], [], {}, []
    for i, (f, solid) in enumerate(wallthick.pairs(shape)):
        place.setdefault(f.hashCode(), []).append((i, f))
        below = base is not None and (f.CenterOfMass - base).dot(pull) < 0
        under.append(below)
        rays = []
        kind = classify(solid, f, -pull if below else pull, progress.tick if progress else None, rays)
        out.append("dir2" if below and kind == "dir1" else kind)
        hidden += [(solid,) + ray for ray in rays]
        if progress:
            progress.done()
    # a wide face with a small overhang above it: none of its own points need to lie under that
    for solid, p, n, way in hidden:
        if progress:
            progress.tick()
        hit = _covers(solid, p, n, way, solid.BoundBox.DiagonalLength * 2 + 1.0)
        if hit is not None:
            under_it = solid.Faces[hit]         # (a face that two solids share is in the shape twice)
            for i in [i for i, f in place.get(under_it.hashCode(), ()) if f.isSame(under_it) and out[i] == "none"]:
                if evaluate.draft_range(under_it, -way)[0] > TILT:
                    out[i] = "dir1" if way.dot(pull) < 0 and not under[i] else "dir2"
    return out


class UndercutWindow(evaluate.ReportWindow):
    """SolidWorks: Evaluate > Undercut Analysis: Direction of Pull, then the face classes with
    their colours and counts."""

    def __init__(self):
        super().__init__("Undercut Analysis", ["Undercut faces", "Faces"])
        self.recalc.setText("Calculate")
        self.colours = evaluate.FaceColours()
        self.options.addWidget(QtWidgets.QLabel("Direction of pull:"))
        self.direction = QtWidgets.QLabel("Z axis")
        self.direction.setObjectName("SWUndercutDirection")
        self.options.addWidget(self.direction)
        self.reverse = QtWidgets.QCheckBox("Reverse")
        self.options.addWidget(self.reverse)
        self.options.addStretch(1)
        self.pull = V(0, 0, 1)
        self.reverse.toggled.connect(self.refresh)
        self.counts = {}
        self.kinds = {}

    def compute(self):
        pull, name = evaluate._pull_from_selection()
        if pull is not None:
            self.pull = pull
            self.direction.setText(name)
        pull = self.pull * (-1.0 if self.reverse.isChecked() else 1.0)
        if not self.judge(pull):
            return
        for obj in evaluate.visible_bodies():
            self.colours.paint(obj, [COLOURS[k] for k in self.kinds.get(obj.Name, ())])
        self.summary.setText(LEGEND + " Pick a planar face or a straight edge, then Calculate, to set the direction "
                             "of pull.")

    def judge(self, pull, base=None):
        """The classes of the visible bodies' faces and their counts, with progress. False: cancelled, the
        part is back in its own colours and nothing is counted."""
        self.colours.restore()
        self.counts, self.kinds = dict.fromkeys(CLASSES, 0), {}
        shapes = [(obj, evaluate.in_place(obj).Shape) for obj in evaluate.visible_bodies()]
        kinds = {}
        try:
            with calcprogress.Progress("Undercut Analysis", "Checking face %d of %d",
                                       sum(len(s.Faces) for _obj, s in shapes), self.summary) as progress:
                for obj, shape in shapes:
                    kinds[obj.Name] = analyse(shape, pull, progress, base)
        except calcprogress.Cancelled:
            calcprogress.stopped(self)
            return False
        finally:
            wallthick.forget()
        self.kinds = kinds
        for rows in kinds.values():
            for k in rows:
                self.counts[k] += 1
        self.set_rows([((LABELS[k], self.counts[k]), []) for k in CLASSES])
        return True

    def cleanup(self):
        self.colours.restore()


@evaluate.command("SWStyle_UndercutAnalysis", "Undercut Analysis",
                  "Colors the faces a two-part mold pulling along a direction could not release.")
def undercut_analysis():
    return evaluate._show(UndercutWindow)


def register():
    if Gui.Command.get("SWStyle_UndercutAnalysis") is None:
        Gui.addCommand("SWStyle_UndercutAnalysis", evaluate._Cmd("SWStyle_UndercutAnalysis"))
