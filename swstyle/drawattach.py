# SPDX-License-Identifier: LGPL-2.1-or-later
"""FreeWorks drawings: annotations attached to a view or to the sheet, and Hide/Show Annotations.

Attach (SolidWorks): a note, GTol, datum, surface finish, weld symbol, revision cloud, block... made in a view (the
view with focus: Lock View Focus, else the view under it; none with Lock Sheet Focus) is attached to that view and
moves with it; one made on empty sheet is attached to the sheet. Shift+drag an annotation into another view attaches
it there; Shift+drag onto empty sheet attaches it to the sheet. Dimensions and balloons are TechDraw's own (they
always belong to their view).
The annotation keeps SWAttachedTo (the view's Name, '' = sheet) and SWAttachAt (where the view was), and the sheet
tick moves it by as much as the view moved.

Hide/Show Annotations (View > Hide / Show): the hidden annotations come back drawn faint; a click on an annotation
hides (faint) or shows it; Esc or the command again ends the mode and the faint ones go hidden."""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import re

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

from . import drawcrop
from . import drawings as D
from . import drawleaderstay
from . import userstep

FREE = ("Note", "GeometricTolerance", "DatumFeature", "DatumTarget", "SurfaceFinish", "WeldSymbol", "Caterpillar",
        "EndTreatment", "RevisionCloud", "RevisionSymbol", "StackedBalloon", "HoleTag", "PunchTag", "BendNote",
        "MultiJogLeader", "DowelPin", "Block", "InspectionFrame", "AreaHatch", "MagneticLine", "Balloon")
ANNOT_TYPES = ("TechDraw::DrawViewDimension", "TechDraw::DrawViewBalloon", "TechDraw::DrawLeaderLine",
               "TechDraw::DrawRichAnno", "TechDraw::DrawViewAnnotation", "TechDraw::DrawWeldSymbol")
FAINT = 0.3


# --------------------------------------------------------------------------- attach
def attachable(o):
    try:
        if o.TypeId != "TechDraw::DrawViewSymbol" or getattr(o, "SWAnnotation", "") not in FREE:
            return False
        return not any(p in ("X", "Y") for p, _e in (o.ExpressionEngine or []))
    except Exception:
        return False


def page_of(o):
    for p in o.InList:
        if p.TypeId == "TechDraw::DrawPage":
            return p
    return None


def attached_to(o):
    """The view o is attached to, None when it is attached to the sheet (or never was)."""
    name = getattr(o, "SWAttachedTo", "") or ""
    return o.Document.getObject(name) if name else None


def attach(o, view):
    """o attached to view (None: the sheet)."""
    if "SWAttachedTo" not in o.PropertiesList:
        o.addProperty("App::PropertyString", "SWAttachedTo", "FreeCAD", "the view the annotation is attached to")
        o.addProperty("App::PropertyVector", "SWAttachAt", "FreeCAD", "where that view was")
        for p in ("SWAttachedTo", "SWAttachAt"):
            o.setPropertyStatus(p, ["Hidden"])
    o.SWAttachedTo = view.Name if view is not None else ""
    o.SWAttachAt = App.Vector(*D.view_position(view), 0) if view is not None else App.Vector()
    return o


def attach_new(o):
    """A new annotation: attached to the view with focus where it was made, else to the sheet."""
    from . import drawviews as DV
    page = page_of(o)
    if page is None or not attachable(o) or "SWAttachedTo" in o.PropertiesList:
        return None
    points_into = o.Document.getObject(getattr(o, "SWView", "") or "-") if "Balloon" in o.SWAnnotation else None
    view = points_into or DV.focus_view(page, (float(o.X), float(o.Y)), margin=0.0)
    tip = getattr(o, "SWTip", None)
    if view is None and tip is not None and tip.z >= 0 and not getattr(page, "FWLockSheetFocus", False):
        # SolidWorks: a note (datum, GTol...) placed on the sheet with its leader on a view's edge belongs to
        # that view and moves with it
        view = DV.any_view_at(page, (float(tip.x), float(tip.y)), 3.0)     # an edge on the view's outline counts
    elif view is None and not getattr(page, "FWLockSheetFocus", False):
        kept = drawleaderstay.kept_tip(o)          # a symbol or stacked balloon: its PropertyManager keeps the end
        if kept is not None:
            view = DV.any_view_at(page, kept, 3.0)
    if view is None and not getattr(page, "FWLockSheetFocus", False):
        view = DV.any_view_at(page, (float(o.X), float(o.Y)), margin=0.0)       # a detail view, which focus_view leaves out
    attach(o, view)
    return view


NAMES = ("SWParent", "SWAlignedTo", "SWAttachedTo", "SWRevTable", "SWFlagBank", "SWBrokenSection", "SWInspectionFrame",
         "SWViewLabelAbove", "SWGtolDim", "SWCutOn")


def own_names(pairs, foreign=False):
    """Copies made together go with each other, not with the originals: views, labels and annotations keep the names of the
    things they belong to. pairs: (the original's name, its copy). foreign: from another drawing, where the same name is
    something else."""
    names = {name: c.Name for name, c in pairs}

    def new(name):
        return names.get(name, "" if foreign else name)
    for _name, c in pairs:
        for p in [p for p in c.PropertiesList if p.startswith("SW")]:
            value = getattr(c, p)
            if p == "SWMembers":
                now = [new(n) for n in value]
            elif not isinstance(value, str):
                continue
            elif p in NAMES or p.endswith(("Of", "View")):
                now = new(value)
            else:
                now = re.sub(r'"view": "(\w+)"', lambda m: '"view": "%s"' % new(m.group(1)), value)
            if now != value:
                setattr(c, p, now)


def follow(doc):
    """The sheet tick: annotations move with the views they are attached to. Returns the ones moved."""
    moved = []
    for o in doc.Objects:
        name = getattr(o, "SWAttachedTo", "") if o.TypeId == "TechDraw::DrawViewSymbol" else ""
        if not name:
            continue
        v = doc.getObject(name)
        if v is None:
            attach(o, None)                       # the view was deleted: the annotation stays, on the sheet
            continue
        try:
            _same_sheet(o, v)                     # the view went to another sheet: the annotation goes with it
            if "SWTagAt" in o.PropertiesList:
                continue                          # a table's tag goes with its hole or bend (drawtabletags)
            at, (x, y) = o.SWAttachAt, D.view_position(v)
            dx, dy = x - at.x, y - at.y
            if abs(float(v.X) - at.x) < 1e-6 and abs(float(v.Y) - at.y) < 1e-6 and (abs(dx) > 1e-6 or abs(dy) > 1e-6):
                o.SWAttachAt = App.Vector(x, y, 0)      # noted before 0.5.5 as the place in its group: nothing moved
                continue
            twice = [q for q in v.InList if q.TypeId == "TechDraw::DrawProjGroup"][1:]
            if twice and abs(dx + float(twice[0].X)) < 1e-6 and abs(dy + float(twice[0].Y)) < 1e-6:
                o.SWAttachAt = App.Vector(x, y, 0)      # noted before 0.5.5, with the group's place twice: nothing moved
                continue
            if abs(dx) > 1e-6 or abs(dy) > 1e-6:
                o.X, o.Y = float(o.X) + dx, float(o.Y) + dy
                o.SWAttachAt = App.Vector(x, y, 0)
                tip = getattr(o, "SWTip", None)
                if tip is not None and tip.z >= 0:      # its leader point went with it (drawn in its symbol)
                    o.SWTip = App.Vector(tip.x + dx, tip.y + dy, 0)
                drawleaderstay.carry(o, dx, dy)         # and the one its PropertyManager keeps
                moved.append(o)
        except Exception as _fw_err:
            _fw_log("drawattach.py:106", _fw_err)
    moved += follow_ties(doc)
    moved += follow_scale(doc)
    return moved


TIES = {"Ordinate": "SWOrdinateView", "ChamferDimension": "SWChamferView", "AngularRunning": "SWAngularView",
        "ArcLength": "SWArcLengthView"}


def follow_ties(doc):
    """Ordinate, chamfer, angular running and arc length dimensions hang on their view by an expression (drawings.tie).
    When the view goes into a crop or a projection group, or out of it, its X and Y count from another place, and a group
    that is moved does not make them follow: they are tied again. Returns the ones moved."""
    moved = []
    for o in doc.Objects:
        key = TIES.get(getattr(o, "SWAnnotation", "")) if o.TypeId == "TechDraw::DrawViewSymbol" else None
        v = doc.getObject(getattr(o, key, "") or "-") if key else None
        tied = dict(o.ExpressionEngine) if v is not None else {}
        if "X" not in tied or "Y" not in tied:
            continue
        try:
            by = [float(m.group(1).replace(" ", "")) if m else 0.0
                  for m in (re.search(r"([+-]? ?[\d.]+(?:e[+-]?\d+)?) ?mm$", tied[p]) for p in ("X", "Y"))]
            x, y = D.view_position(v)
            if abs(float(o.X) - x - by[0]) > 1e-3 or abs(float(o.Y) - y - by[1]) > 1e-3:
                D.tie(o, v, *by)
                o.recompute()
                moved.append(o)
        except Exception as _fw_err:
            _fw_log("drawattach.py:ties", _fw_err)
    return moved


def follow_scale(doc):
    """Area Hatch/Fill follows its view's scale, as SolidWorks: when the view's scale changes, the hatch is
    scaled by as much and put back over its area (its centre in view geometry, SWHatchCentre). The scale it was
    last fitted to is kept in SWHatchK. Returns the hatches changed."""
    changed = []
    try:
        from . import drawviews as DV
        from . import drawings as D
    except Exception:
        return changed
    for o in doc.Objects:
        if o.TypeId != "TechDraw::DrawViewSymbol" or getattr(o, "SWAnnotation", "") != "AreaHatch":
            continue
        v = doc.getObject(getattr(o, "SWHatchView", "") or "")
        c = getattr(o, "SWHatchCentre", None)
        if v is None or c is None:
            continue
        try:
            k = float(DV.view_scale(v))
            if "SWHatchK" not in o.PropertiesList:
                o.addProperty("App::PropertyFloat", "SWHatchK", "FreeCAD", "the view scale the hatch was fitted to")
                o.setPropertyStatus("SWHatchK", ["Hidden"])
                o.SWHatchK = k
                continue
            k0 = float(o.SWHatchK)
            if k0 <= 0 or abs(k - k0) < 1e-9:
                continue
            if getattr(o, "ScaleType", "Custom") != "Custom":
                o.ScaleType = "Custom"
            o.Scale = float(o.Scale or 1.0) * k / k0
            o.SWHatchK = k
            from .drawannot import on_sheet
            x0, y0 = D.view_position(v)
            o.X, o.Y = on_sheet(v, (c.x * k, c.y * k))
            if "SWAttachAt" in o.PropertiesList:
                o.SWAttachAt = App.Vector(x0, y0, 0)
            changed.append(o)
        except Exception as _fw_err:
            _fw_log("drawattach.py:follow_scale", _fw_err)
    return changed


def _page(o):
    from . import drawings as D
    return D.page_of(o)


def _same_sheet(o, v):
    """SolidWorks: a view dragged onto another sheet (the tree) takes its annotations along; TechDraw moves its
    dimensions and balloons itself, the FreeWorks annotations attached to it follow here."""
    pv, po = _page(v), _page(o)
    if pv is None or po is None or pv is po:
        return False
    po.removeView(o)
    pv.addView(o)
    return True


def move_to_sheet(views, page):
    """Views onto sheet page, with their dimensions, balloons and attached annotations (as dragging them onto
    the sheet in the tree). Returns the objects moved."""
    moved = []
    doc = page.Document
    for v in views:
        old = _page(v)
        if old is None or old is page:
            continue
        deps = []
        for o in v.InList:          # InList can name a dimension twice (each reference): move it once
            if o not in deps and o.isDerivedFrom("TechDraw::DrawView") and _page(o) is old and \
                    (o.isDerivedFrom("TechDraw::DrawViewDimension") or o.isDerivedFrom("TechDraw::DrawViewBalloon")):
                deps.append(o)
        for o in drawcrop.whole([v]) + deps:            # a cropped view with its crop
            old.removeView(o)
            at = o.X, o.Y
            page.addView(o)
            if (o.X, o.Y) != at:                        # FreeCAD puts a view in a crop on the middle of the sheet
                o.X, o.Y = at
            moved.append(o)
        for o in doc.Objects:
            if getattr(o, "SWAttachedTo", "") == v.Name and _same_sheet(o, v):
                moved.append(o)
    doc.recompute()
    return moved


def drag_done(page, p, copy):
    """Shift+drag of picked annotations that ended at sheet point p: attached to the view there, else the sheet."""
    if copy:
        return []
    from . import drawviews as DV
    out = []
    target = DV.any_view_at(page, p, margin=0.0)
    for o in Gui.Selection.getSelection():
        if attachable(o) and attached_to(o) is not target:
            attach(o, target)
            out.append(o)
    return out


# --------------------------------------------------------------------------- Hide/Show Annotations
def annotations(page):
    from . import drawmenus
    return [o for o in drawmenus.annotations_of(page)]


class HideShowMode(QtCore.QObject):
    """View > Hide / Show > Hide/Show Annotations."""

    current = None

    def __init__(self, page):
        super().__init__()
        self.page = page
        self.doc = page.Document
        self.faint = set()
        for o in annotations(page):
            try:
                if not o.ViewObject.Visibility:
                    self.faint.add(o.Name)
                    o.ViewObject.Visibility = True
            except Exception as _fw_err:
                _fw_log("drawattach.py:192", _fw_err)
        self.gv = D.page_view(page)
        self.vp = self.gv.viewport() if self.gv is not None else None
        if self.vp is not None:
            self.vp.installEventFilter(self)
        QtWidgets.QApplication.instance().installEventFilter(self)
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.paint)
        self.timer.start(250)
        HideShowMode.current = self
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("drawattach.py:205", _fw_err)
        _status("Hidden annotations are drawn faint. Click an annotation to hide or show it; Esc ends.")
        QtCore.QTimer.singleShot(0, self.paint)

    def items(self):
        out = {}
        if self.gv is None:
            return out
        try:
            for it in self.gv.scene().items():
                try:
                    n = it.data(1)
                except Exception:
                    continue
                if n:
                    out.setdefault(str(n), []).append(it)
        except Exception as _fw_err:
            _fw_log("drawattach.py:222", _fw_err)
        return out

    def paint(self):
        try:
            for n, its in self.items().items():
                o = self.doc.getObject(n)
                if o is None or not (o.TypeId in ANNOT_TYPES or o.TypeId == "TechDraw::DrawViewSymbol"):
                    continue
                want = FAINT if n in self.faint else 1.0
                for it in its:
                    if abs(it.opacity() - want) > 1e-3:
                        it.setOpacity(want)
        except Exception as _fw_err:
            _fw_log("drawattach.py:236", _fw_err)

    def toggle(self, o):
        if o.Name in self.faint:
            self.faint.discard(o.Name)
        else:
            self.faint.add(o.Name)
        self.paint()
        return o.Name in self.faint

    def eventFilter(self, obj, event):
        try:
            t = event.type()
            if t == QtCore.QEvent.KeyPress and event.key() == QtCore.Qt.Key_Escape:
                QtCore.QTimer.singleShot(0, self.finish)
                return True
            if obj is self.vp and t == QtCore.QEvent.MouseButtonRelease and event.button() == QtCore.Qt.LeftButton:
                QtCore.QTimer.singleShot(0, self.after_click)
        except Exception as _fw_err:
            _fw_log("drawattach.py:255", _fw_err)
        return False

    def after_click(self):
        names = {o.Name for o in annotations(self.page)}
        for o in Gui.Selection.getSelection():
            if o.Name in names:
                self.toggle(o)
                break
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("drawattach.py:267", _fw_err)

    def finish(self):
        if HideShowMode.current is not self:
            return
        HideShowMode.current = None
        self.timer.stop()
        try:
            if self.vp is not None:
                self.vp.removeEventFilter(self)
            QtWidgets.QApplication.instance().removeEventFilter(self)
        except Exception as _fw_err:
            _fw_log("drawattach.py:279", _fw_err)
        for its in self.items().values():
            for it in its:
                try:
                    it.setOpacity(1.0)
                except Exception as _fw_err:
                    _fw_log("drawattach.py:285", _fw_err)
        self.doc.openTransaction("Hide/Show Annotations")
        try:
            for n in self.faint:
                o = self.doc.getObject(n)
                if o is not None:
                    o.ViewObject.Visibility = False
        finally:
            self.doc.commitTransaction()
        _status("")


def hide_show(page):
    """The command: starts the mode, or ends the one running."""
    if HideShowMode.current is not None:
        HideShowMode.current.finish()
        return None
    return HideShowMode(page)


def _status(text):
    try:
        Gui.getMainWindow().statusBar().showMessage(text, 0 if text else 1)
    except Exception as _fw_err:
        _fw_log("drawattach.py:309", _fw_err)


# --------------------------------------------------------------------------- install
# An attached annotation's place and what the follow writes with it, after the user's step is closed
TOGETHER = ("X", "Y", "Rotation", "Scale", "Symbol", "SWTip", "SWAttachAt", "SWAttachRot", "SWTagAt", "SWHatchK",
            "SWEdgeLink") + drawleaderstay.SETTINGS


class _Observer:
    def __init__(self):
        self.together = set()           # the annotations this step has all of
        self.gone = userstep.Follow(_views_gone)

    def slotCreatedObject(self, obj):
        try:
            if obj.TypeId != "TechDraw::DrawViewSymbol":
                return
            dn, n = obj.Document.Name, obj.Name
        except Exception:
            return
        self.together.add((dn, n))      # made in this step: Undo takes the whole of it
        QtCore.QTimer.singleShot(0, lambda: _new(dn, n, 0))

    def slotDeletedObject(self, obj):
        if obj.isDerivedFrom("TechDraw::DrawView"):
            self.gone.add(obj.Document, obj.Name)

    def slotChangedObject(self, obj, prop):
        """An annotation dragged or edited, then its view moved: two quick Undos, before the sheet refreshes, gave back its
        place from before the view moved and left what the follow compares it with. A step that changes one has all."""
        if prop not in TOGETHER or obj.TypeId != "TechDraw::DrawViewSymbol":
            return
        doc, key = obj.Document, (obj.Document.Name, obj.Name)
        if key in self.together or not doc.HasPendingTransaction or doc.Transacting or doc.Restoring:
            return
        if getattr(obj, "SWAttachedTo", "") or "SWTagAt" in obj.PropertiesList:
            self.together.add(key)
            userstep.keep_together(obj, TOGETHER)

    def slotOpenTransaction(self, doc, _name):
        self.together = {k for k in self.together if k[0] != doc.Name}


def _views_gone(doc, names):
    """Views deleted: what was attached to them goes to the sheet in the same step, so Undo attaches it again."""
    for o in doc.Objects:
        name = getattr(o, "SWAttachedTo", "")
        if name in names and doc.getObject(name) is None:
            attach(o, None)


def _new(dn, n, tries):
    try:
        o = App.getDocument(dn).getObject(n)
    except Exception:
        return
    if o is None:
        return
    if page_of(o) is None or not getattr(o, "SWAnnotation", ""):
        if tries < 5:
            QtCore.QTimer.singleShot(50, lambda: _new(dn, n, tries + 1))
        return
    try:
        attach_new(o)
    except Exception as error:
        App.Console.PrintLog("FreeCAD: attach %s: %s\n" % (n, error))


_INSTALLED = []


def install():
    if _INSTALLED:
        return
    _INSTALLED.append(_Observer())
    App.addDocumentObserver(_INSTALLED[0])
    try:
        from . import drawselect as DS
        done0 = DS.drag_dimension_done

        def drag_dimension_done(page, p, copy):
            out = done0(page, p, copy)
            try:
                drag_done(page, p, copy)
            except Exception as error:
                App.Console.PrintLog("FreeCAD: attach on drag: %s\n" % error)
            return out
        DS.drag_dimension_done = drag_dimension_done
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: annotation attach: %s\n" % error)
