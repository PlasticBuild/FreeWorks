# SPDX-License-Identifier: LGPL-2.1-or-later
"""Extruded Cut in a sheet metal part, as SolidWorks: "Normal cut" (on by default for a new cut) with "Optimize
geometry": the cut's walls are made square to the sheet, so the part unfolds and is cut as a laser would. The Normal
Cut engine (smnormalcut) does the work in a Normal Cut feature right after the cut, made or updated when the page closes.

register() (smengine) switches this on; extrudepm calls install() as a cut's page opens. Nothing changes outside a
sheet metal part. ("Link to thickness" is linkthick.py.)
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
from PySide import QtCore, QtWidgets

from . import editobj, smnormalcut

NORMAL = "SWSMNormalCutBox"
GROUP = "Sheet Metal"
EPS = 1e-4


def body_of(feat):
    return next((p for p in feat.InList if p.TypeId == "PartDesign::Body"), None)


def sheet_root(feat):
    """The Base Flange of the feature's sheet metal part, or None."""
    from . import smflatten
    body = body_of(feat)
    return smflatten.root(body) if body is not None else None


def _props(feat):
    if not hasattr(feat, "SWNormalCut"):
        feat.addProperty("App::PropertyBool", "SWNormalCut", GROUP, "Make the cut's walls square to the sheet")
        feat.addProperty("App::PropertyBool", "SWOptimizeGeometry", GROUP, "Merge the faces the normal cut leaves")
        # on for a new cut; a cut that was made without the option (an import, a macro) stays as it is
        step = _made.pop((feat.Document.Name, feat.Name), None)
        feat.SWNormalCut = step is not None and step == App.getActiveTransaction()
        feat.SWOptimizeGeometry = True
    elif feat.SWNormalCut and normal_cut_of(feat) is None and slanted(feat):
        feat.SWNormalCut = False        # up to 0.5.4 the tick did nothing: the page shows what the saved part has
        _idle_tick.add((feat.Document.Name, feat.Name))
    if "SWNormalCutName" not in feat.PropertiesList:
        feat.addProperty("App::PropertyString", "SWNormalCutName", GROUP, "The Normal Cut doing it")
        feat.setEditorMode("SWNormalCutName", 2)


def normal_cut_of(feat):
    """The Normal Cut doing feat's Normal cut option, or None."""
    name = getattr(feat, "SWNormalCutName", "")
    if name:
        return feat.Document.getObject(name)
    return getattr(feat, "SWNormalCutFeature", None)    # parts saved before features-400


def set_normal_cut(feat, nc):
    """Keeps the Normal Cut by name: a link back to it made the cut and the Normal Cut (whose base is
    the cut) depend on each other, so after Unsuppress neither rebuilt."""
    if "SWNormalCutName" not in feat.PropertiesList:
        feat.addProperty("App::PropertyString", "SWNormalCutName", GROUP, "The Normal Cut doing it")
        feat.setEditorMode("SWNormalCutName", 2)
    feat.SWNormalCutName = nc.Name if nc is not None else ""
    if "SWNormalCutFeature" in feat.PropertiesList:
        feat.removeProperty("SWNormalCutFeature")


def _on(faces, p):
    """Point p lies on one of faces."""
    vertex, near = Part.Vertex(p), App.BoundBox(p, p)
    near.enlarge(EPS)
    return any(f.BoundBox.intersect(near) and f.distToShape(vertex)[0] < EPS for f in faces)


def _upright(face, n):
    """The face stands square to the sheet (normal n) all over, flat or round."""
    if smnormalcut._plane(face):
        return smnormalcut._square(face, n)
    u0, u1, v0, v1 = face.ParameterRange
    return all(abs(face.normalAt(u0 + (u1 - u0) * a, v0 + (v1 - v0) * b).dot(n)) < 1e-6
               for a in (0.1, 0.37, 0.63, 0.9) for b in (0.1, 0.5, 0.9))


def openings(shape, before):
    """The openings a cut made in the sheet (before: the shape without the cut) that have a slanted wall: [(points on
    the walls, True when it can be squared)]. It can on a flat wall of the sheet, not across a bend."""
    faces, old = shape.Faces, before.Faces
    points = {i: smnormalcut.inside_point(f) for i, f in enumerate(faces)}
    left = {i for i, p in points.items() if not _on(old, p)}
    out = []
    while left:
        walls, todo, around = set(), [left.pop()], set()
        while todo:
            i = todo.pop()
            walls.add(i)
            for j in smnormalcut.neighbours(shape, i):
                if j in left:
                    left.discard(j)
                    todo.append(j)
                elif j not in walls:
                    around.add(j)
        around -= walls
        top = smnormalcut.sheet_face(shape, sorted(walls))
        if top is None:
            continue
        n = faces[top].normalAt(0, 0)
        depth = [points[j].dot(n) for j in around if smnormalcut._side(faces[j], n)]
        if max(depth) - min(depth) < EPS or any(smnormalcut._side(faces[i], n) for i in walls):
            continue                                                # it ends inside the sheet
        axes = [faces[j].Surface.Axis for j in around if smnormalcut._bend(faces[j], n)]
        across = any(not smnormalcut._plane(faces[i]) or faces[i].normalAt(0, 0).cross(axis).Length > 1e-7
                     for axis in axes for i in walls)               # a wall along the sheet is square to its bends too
        if across or not all(_upright(faces[i], n) for i in walls):
            flat = all(smnormalcut._side(faces[j], n) or smnormalcut._square(faces[j], n) for j in around)
            out.append(([points[i] for i in sorted(walls)], flat))
    return out


def _seen_from(face, n):
    """The area of a face as seen along n."""
    pts, tris = face.tessellate(0.01)
    return sum(abs((pts[b] - pts[a]).cross(pts[c] - pts[a]).dot(n)) / 2 for a, b, c in tris)


def squared(cut, shape, thickness, optimize):
    """shape (the cut's, as the Normal Cut gets it) with every slanted opening of the cut made square to the sheet."""
    done = True
    for points, flat in openings(shape, cut.BaseFeature.Shape) if cut.BaseFeature is not None else ():
        try:
            walls = [smnormalcut.face_at(shape, p) for p in points]
            n = shape.Faces[smnormalcut.sheet_face(shape, walls)].normalAt(0, 0)
            new = smnormalcut.normal_cut(shape, walls, thickness, optimize=optimize) if flat else None
            most = thickness * sum(_seen_from(shape.Faces[i], n) for i in walls)     # what squaring them can take away
            if new is not None and new.isValid() and -EPS < shape.Volume - new.Volume < most * 1.01 + EPS and \
                    len(new.Solids) == len(shape.Solids):
                shape = new
                continue
        except Exception as _fw_err:
            _fw_log("smextrude.squared", _fw_err)
        done = False
    if not done:
        _left(cut)
    return shape


def _left(cut):
    App.Console.PrintWarning("FreeCAD: %s: Normal cut works on the flat walls of the sheet. An opening of this cut is not "
                             "on one, or reaches a bend, and stays as it was cut.\n" % cut.Label)


def slanted(feat):
    """The cut has an opening that Normal cut changes; None: only openings that it leaves as they are."""
    base = feat.BaseFeature
    if base is None or feat.Shape.isNull():
        return False
    flat = [ok for _points, ok in openings(feat.Shape, base.Shape)]
    return any(flat) or (None if flat else False)


def finish(feat):
    """The cut's page closes with OK: make, update or remove its Normal Cut, in the page's undo step."""
    doc, body, nc = feat.Document, body_of(feat), normal_cut_of(feat)
    if feat.SWNormalCut:
        if nc is None:
            todo = slanted(feat)
            if todo is None:
                _left(feat)
            if not todo:
                return
            nc = smnormalcut.make(body, feat)
            set_normal_cut(feat, nc)
            smnormalcut.hide_row(nc)        # SolidWorks shows only the Extruded Cut
        elif nc.OptimizeGeometry == feat.SWOptimizeGeometry:
            return
        nc.OptimizeGeometry = feat.SWOptimizeGeometry
    elif nc is None:
        return
    else:
        from . import handover
        set_normal_cut(feat, None)
        tip = body.Tip is nc
        picks = handover.Picks(nc)
        body.removeObject(nc)
        picks.give(feat)            # what later features have picked on it is on the cut now
        doc.removeObject(nc.Name)
        if tip:
            body.Tip = feat
            feat.ViewObject.Visibility = True
    doc.recompute()


class Rows(QtCore.QObject):
    """Normal cut and Optimize geometry on the page of an Extruded Cut."""

    def __init__(self, feat, under):
        self.box = QtWidgets.QWidget(under.parentWidget())
        super().__init__(self.box)
        self.doc, self.name = feat.Document.Name, feat.Name
        _props(feat)
        self.box.setObjectName(NORMAL)
        lay = QtWidgets.QVBoxLayout(self.box)
        lay.setContentsMargins(0, 0, 0, 0)
        self.normal = QtWidgets.QCheckBox("Normal cut", self.box)
        self.normal.setObjectName("SWSMNormalCut")
        self.normal.setChecked(feat.SWNormalCut)
        self.optimize = QtWidgets.QCheckBox("Optimize geometry", self.box)
        self.optimize.setObjectName("SWSMOptimizeGeometry")
        self.optimize.setChecked(feat.SWOptimizeGeometry)
        self.optimize.setVisible(feat.SWNormalCut)
        lay.addWidget(self.normal)
        row = QtWidgets.QHBoxLayout()
        row.addSpacing(18)
        row.addWidget(self.optimize)
        lay.addLayout(row)
        from . import extrudepm
        extrudepm._place_after(under, self.box, align_field=True)
        self.normal.toggled.connect(self._normal)
        self.optimize.toggled.connect(self._optimize)

    def feat(self):
        try:
            return App.getDocument(self.doc).getObject(self.name)
        except Exception:
            return None

    def _normal(self, on):
        f = self.feat()
        if f is not None:
            f.SWNormalCut = on
        self.optimize.setVisible(on)

    def _optimize(self, on):
        f = self.feat()
        if f is not None:
            f.SWOptimizeGeometry = on


def install(feat, under):
    """extrudepm: puts the rows under Flip side to cut as the page opens."""
    if _watch and feat.TypeId == "PartDesign::Pocket" and sheet_root(feat) is not None:
        Rows(feat, under)


_watch = []
_made = {}          # (document, cut) names -> the undo step that made it
_idle_tick = set()  # (document, cut) names of cuts from up to 0.5.4 whose page took off a tick that never did anything


class _Cuts:
    """Deleting an Extruded Cut takes its Normal Cut (which has no row of its own) with it."""

    def slotCreatedObject(self, obj):
        if obj.TypeId == "PartDesign::Pocket" and not obj.Document.Restoring and not obj.Document.Transacting:
            _made[obj.Document.Name, obj.Name] = App.getActiveTransaction()

    def slotDeletedObject(self, obj):
        try:
            nc = normal_cut_of(obj) if hasattr(obj, "SWNormalCut") else None
        except Exception:
            return
        if nc is None:
            return
        doc, name = nc.Document.Name, nc.Name
        from . import calmpanel as _calm      # (Pad-close audit) after the panel's close
        _calm.calm(lambda: _drop(doc, name), nc.Document, nc, tries=3000)    # 10 min (review N1)

    def slotFinishRestoreDocument(self, doc):
        name = doc.Name
        from . import calmpanel as _calm
        _calm.calm(lambda: _opened(name), doc)


class _Close:
    def slotResetEdit(self, vp):
        """After OK the page's undo step is still open here; after Cancel it is undone and nothing is left to do."""
        feat = editobj.of(vp)
        if feat is None or feat.TypeId != "PartDesign::Pocket" or "SWNormalCut" not in feat.PropertiesList:
            return
        key = (feat.Document.Name, feat.Name)
        if key in _idle_tick:
            _idle_tick.discard(key)
            if App.getActiveTransaction() is None:
                return              # Cancel: undo put the old tick back, and the cut stays as it was saved
        try:
            finish(feat)
        except Exception as err:
            App.Console.PrintError("FreeCAD: Normal cut: %s\n" % err)


def _opened(doc_name):
    """A part opened: its Normal Cuts that do a cut's Normal cut option lose their rows (older parts:
    the cut's link to them becomes a name)."""
    try:
        doc = App.getDocument(doc_name)
    except Exception:
        return
    for o in doc.Objects:
        if smnormalcut.is_normal_cut(o):
            smnormalcut._hide_later(doc_name, o.Name)


def _drop(doc_name, name):
    try:
        doc = App.getDocument(doc_name)
        nc = doc.getObject(name)
    except Exception:
        return
    if nc is None:
        return
    if smnormalcut.owner(nc) is not None:
        return
    own = App.getActiveTransaction() is None        # all of it is one step for Undo
    if own:
        doc.openTransaction("Delete")
    try:
        _take_out(doc, nc)
    finally:
        if own:
            doc.commitTransaction()


def _take_out(doc, nc):
    body = body_of(nc)
    tip = body is not None and body.Tip is nc
    base = nc.BaseFeature
    if body is not None:
        from . import handover
        picks = handover.Picks(nc)
        body.removeObject(nc)
        if base is not None:
            picks.give(base)
    doc.removeObject(nc.Name)
    if tip and base is not None:
        body.Tip = base
        try:
            base.ViewObject.Visibility = True
        except Exception as _fw_err:
            _fw_log("smextrude._drop", _fw_err)
    doc.recompute()


def register():
    if _watch:
        return
    try:
        _watch.append(_Cuts())
        App.addDocumentObserver(_watch[-1])
        _watch.append(_Close())
        Gui.addDocumentObserver(_watch[-1])
    except Exception as _fw_err:
        _fw_log("smextrude.register", _fw_err)
