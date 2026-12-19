# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Quick Mates: with no command running, Ctrl-pick two faces, edges or points on two
components of the active assembly and the context toolbar shows the mates that fit them
(Coincident, Parallel, Perpendicular, Tangent, Concentric, Lock, Distance, Angle, in the mate
pop-up's order). One click makes the mate at once, as the Mate PropertyManager would; Distance
and Angle take the current distance or angle. Tools > Customize > Toolbars > Quick Mates off: no
quick mates (the picks show nothing)."""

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

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets

from . import asmcore as ac


def picks():
    """(asm, [(component, element, shape)] two) for two picks on two components, else (None, [])."""
    try:
        sels = Gui.Selection.getSelectionEx("", 0)
    except Exception:
        return None, []
    out, asm = [], None
    for sel in sels:
        a = ac.assembly_of(sel.Object.Document)
        if a is None:
            return None, []
        asm = a
        for sub in sel.SubElementNames:
            if not sub:
                return None, []
            ref = ac.reference(asm, sel.Object, sub)
            if ref is None:
                return None, []
            shape = datum_shape(*ref) if sub.endswith(".") else ac.element(*ref)
            if shape is None:
                return None, []
            out.append((ref[0], ref[1], shape))
    if len(out) != 2 or out[0][0] is out[1][0]:
        return None, []
    return asm, out


def datum_shape(comp, sub):
    """A plane or axis picked in the FeatureManager tree (a component's Front Plane, Axis1): a face or
    edge where it lies in the assembly, so Quick Mates offer what the Mate PM would. None for a
    whole component or a feature."""
    import Part
    try:
        res = comp.getSubObject(sub, 2)     # retType 2: (sub object, its matrix in the assembly, ...)
        obj, mat = res[0], res[1]
    except Exception:
        return None
    if obj is None or mat is None or not hasattr(obj, "TypeId"):
        return None
    t = obj.TypeId
    plane = t in ("App::Plane", "PartDesign::Plane") or (t.endswith("Plane") and "Datum" in t)
    line = t in ("App::Line", "PartDesign::Line")
    if not (plane or line):
        return None
    pl = App.Placement(mat)
    base = pl.Base
    z = pl.Rotation.multVec(App.Vector(0, 0, 1))
    if plane:
        x = pl.Rotation.multVec(App.Vector(1, 0, 0))
        y = z.cross(x)
        size = 50.0
        pts = [base + x * size + y * size, base - x * size + y * size, base - x * size - y * size, base + x * size - y * size]
        return Part.Face(Part.makePolygon(pts + pts[:1]))
    d = pl.Rotation.multVec(App.Vector(1, 0, 0)) if t == "App::Line" else z     # an origin axis runs along its x
    return Part.LineSegment(base - d * 50.0, base + d * 50.0).toShape()


def kinds(s1, s2, refs=None):
    from .asmpm import POPUP_ORDER
    ok = ac.allowed(s1, s2, refs)
    return [k for k in POPUP_ORDER if k in ok]


def _direction(s):
    try:
        if s.ShapeType == "Face":
            u0, u1, v0, v1 = s.ParameterRange
            return s.normalAt((u0 + u1) / 2, (v0 + v1) / 2)
        if s.ShapeType == "Edge":
            return s.tangentAt(s.FirstParameter)
    except Exception as _fw_err:
        _fw_log("asmquickmates.py:99", _fw_err)
    return None


def current_value(kind, s1, s2):
    if kind == "Distance":
        try:
            n1, n2 = _direction(s1), _direction(s2)
            if s1.ShapeType == s2.ShapeType == "Face" and s1.Surface.TypeId == s2.Surface.TypeId == "Part::GeomPlane" \
                    and n1 is not None and n2 is not None and abs(abs(n1.dot(n2)) - 1) < 1e-9:
                return round(abs(n1.dot(s2.CenterOfMass - s1.CenterOfMass)), 6)    # parallel planes: apart along the normal
            return round(s1.distToShape(s2)[0], 6)
        except Exception:
            return 0.0
    if kind == "Angle":
        d1, d2 = _direction(s1), _direction(s2)
        if d1 is None or d2 is None:
            return 0.0
        return round(math.degrees(d1.getAngle(d2)), 6)
    return None


def make(asm, kind, p1, p2):
    doc = asm.Document
    doc.openTransaction("Quick Mate")
    try:
        joint = ac.add_mate(asm, kind, (p1[0], p1[1]), (p2[0], p2[1]), current_value(kind, p1[2], p2[2]))
        doc.recompute()
    finally:
        doc.commitTransaction()
    try:
        Gui.Selection.clearSelection()
    except Exception as _fw_err:
        _fw_log("asmquickmates.py:132", _fw_err)
    try:
        show_after(joint)
    except Exception as _fw_err:
        _fw_log("asmquickmates.py:after", _fw_err)
    return joint


# --------------------------------------------------------------------------- after a quick mate (quickmateafter r1)
# SolidWorks: Tools > Customize > Toolbars > Context toolbar "Show flip alignment and lock rotation after quick
# mates" (on by default, FINDINGS Session 2): after a quick mate a small toolbar beside the pointer offers Flip Mate
# Alignment, and Lock Rotation for a concentric mate. FreeWorks had the option but nothing behind it for quick mates
# (only the Mate PM's pop-up read it). Switch Mod/FreeWorks QuickMateAfterBar.
_AFTER = {"bar": None}


def after_on():
    try:
        if not App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("QuickMateAfterBar", True):
            return False
        from . import asmrefopts
        return bool(asmrefopts.customize("FlipAlignment"))
    except Exception:
        return False


class _AfterBar(QtWidgets.QFrame):
    def __init__(self, joint):
        from . import asmpm, asmmenu
        super().__init__(Gui.getMainWindow(), QtCore.Qt.Tool | QtCore.Qt.FramelessWindowHint)
        self.setObjectName("FW_QuickMateAfter")
        self.setAttribute(QtCore.Qt.WA_ShowWithoutActivating, True)
        t = asmpm._tokens()
        self.setStyleSheet("QFrame#FW_QuickMateAfter { background: %s; border: 1px solid %s; }" % (t["pane"], t["line_mid"]))
        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.setSpacing(2)
        self.joint = joint
        self.doc_name = joint.Document.Name
        flip = asmpm._square("FlipAlignment", "FW_AfterFlip", "Flip Mate Alignment", size=26)
        flip.setCheckable(False)
        flip.clicked.connect(lambda: self._run(asmmenu.flip_alignment))
        lay.addWidget(flip)
        self.lock = None
        try:
            concentric = ac.mate_type(joint) == "Concentric"
        except Exception:
            concentric = False
        if concentric:
            self.lock = asmpm._square("LockRotation", "FW_AfterLock", "Lock Rotation", size=26)
            self.lock.setCheckable(True)
            self.lock.setChecked(bool(getattr(joint, ac.LOCK_PROP, False)))
            self.lock.clicked.connect(lambda: self._run(asmmenu.toggle_lock))
            lay.addWidget(self.lock)
        # r2 (review F1): the bar goes when its mate does (Undo, Delete) or its document closes or loses focus
        self.alive = QtCore.QTimer(self)
        self.alive.setInterval(250)
        self.alive.timeout.connect(self._check)
        self.alive.start()
        # goes with the next click in the 3D view or Esc there, as a context toolbar does. An object filter on
        # the view only (never a new app-wide filter: the speed-053j rule), put on after this click is delivered
        self.view = None
        QtCore.QTimer.singleShot(0, self._watch)

    def joint_alive(self):
        try:
            doc = App.getDocument(self.doc_name)
            if doc.getObject(self.joint.Name) is not self.joint:
                return False
            removing = getattr(self.joint, "isRemoving", None)
            return not (callable(removing) and removing())
        except Exception:
            return False

    def _check(self):
        try:
            active = Gui.ActiveDocument.Document.Name if Gui.ActiveDocument is not None else None
        except Exception:
            active = None
        if not self.joint_alive() or active != self.doc_name:
            QtCore.QTimer.singleShot(0, hide_after)
            return
        self._sync_lock()

    def _sync_lock(self):
        """review M1: the Lock button shows the mate's own lock (an Undo of the Lock click turns it back)."""
        try:
            if self.lock is not None:
                locked = bool(getattr(self.joint, ac.LOCK_PROP, False))
                if self.lock.isChecked() != locked:
                    self.lock.setChecked(locked)
        except Exception as _fw_err:
            _fw_log("asmquickmates.py:sync_lock", _fw_err)

    def _run(self, fn):
        if not self.joint_alive():
            QtCore.QTimer.singleShot(0, hide_after)
            return          # a dead mate: nothing to do (no empty transaction, no ReferenceError)
        fn(self.joint)
        self._sync_lock()

    def _watch(self):
        try:
            self.view = Gui.ActiveDocument.ActiveView.graphicsView().viewport()
            self.view.installEventFilter(self)
        except Exception:
            self.view = None

    def eventFilter(self, obj, event):
        try:
            t = event.type()
            if t == QtCore.QEvent.MouseButtonPress or (t == QtCore.QEvent.KeyPress and event.key() == QtCore.Qt.Key_Escape):
                QtCore.QTimer.singleShot(0, hide_after)
        except RuntimeError:
            pass
        return False


def show_after(joint):
    hide_after()
    if joint is None or not after_on():
        return None
    bar = _AfterBar(joint)
    bar.adjustSize()
    bar.move(QtGui.QCursor.pos() + QtCore.QPoint(18, 18))
    bar.show()
    _AFTER["bar"] = bar
    return bar


def hide_after():
    bar = _AFTER.get("bar")
    _AFTER["bar"] = None
    if bar is None:
        return
    # r2: each step on its own - the 3D view is gone with its document, and its error must not keep the bar up
    for step in (lambda: bar.alive.stop(),
                 lambda: bar.view.removeEventFilter(bar) if bar.view is not None else None,
                 lambda: bar.hide(),
                 lambda: bar.deleteLater()):
        try:
            step()
        except (RuntimeError, AttributeError):
            pass


def entries(shell):
    from . import asmrefopts, contextbar, asmpm
    if not asmrefopts.customize("QuickMates"):
        return []
    asm, p = picks()
    if asm is None:
        return []
    refs = ((p[0][0], p[0][1]), (p[1][0], p[1][1]))
    out = []
    for kind in kinds(p[0][2], p[1][2], refs):
        out.append(contextbar.Entry("QuickMate" + kind, kind, asmpm.sw_icon(kind),
                                    contextbar._tip(kind, "Quick Mate: %s - %s" % (p[0][0].Label, p[1][0].Label)),
                                    lambda k=kind, a=asm, q=p: make(a, k, q[0], q[1]), True))
    return out


def install():
    from . import contextbar
    if getattr(contextbar, "_fw_quickmates", False):
        return
    original = contextbar.entries_for_selection

    def entries_for_selection(shell, *more, **named):
        try:
            if contextbar.sketch_in_edit() is None and not contextbar.dialog_open() \
                    and not contextbar.tool_running(shell):
                quick = entries(shell)
                if quick:
                    return "part", quick
        except Exception as error:
            App.Console.PrintLog("FreeCAD: quick mates: %s\n" % error)
        return original(shell, *more, **named)
    contextbar.entries_for_selection = entries_for_selection
    contextbar._fw_quickmates = True
