# SPDX-License-Identifier: LGPL-2.1-or-later
"""Parts saved with FreeCAD's shiny default look are shown matte too.

style.SETTINGS makes new parts matte (DefaultSpecularColor, DefaultShapeShininess), but a file keeps
the look its parts were made with, and FreeCAD's default (specular 0.53 at 90 % shininess) turns a
face seen square on white. When a file opens, every appearance still at that default gets the matte
shine; a colour or material the user picked is left alone. Opening counts as no edit (cleanopen.py
marks the file clean again). Mod/<look> MatteFaces false turns this off.

Round faces are drawn smooth too, as SolidWorks draws them: FreeCAD's angular deviation of 28.5°
makes a 10 mm hole a 13-sided polygon, and the orange hover outline (facehover.py), which follows
the true circle, then cuts in and out of it (owner, 2026-10-28). The default becomes 8° once (a value
picked on the Options page stays), and parts still at FreeCAD's 28.5° are redrawn at it on open.
Mod/<look> SmoothCurves false turns this off."""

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
from PySide import QtCore

from . import paths

PARAM = "MatteFaces"
SPECULAR = (0x1A / 255.0,) * 3
SHININESS = 0.10
_FREECAD_SPECULAR = 0x88 / 255.0      # FreeCAD's default specular grey
_FREECAD_SHININESS = 0.90
SMOOTH = "SmoothCurves"
ANGULAR = 8.0                         # degrees, the display's angular deviation
_FREECAD_ANGULAR = 28.5
PART = "User parameter:BaseApp/Preferences/Mod/Part"

_observer = None
changed = []          # (document, object) made matte, for checks


def enabled():
    return paths.params().GetBool(PARAM, True)


def shiny_default(material):
    spec = material.SpecularColor
    return (abs(material.Shininess - _FREECAD_SHININESS) < 0.02
            and all(abs(c - _FREECAD_SPECULAR) < 0.02 for c in spec[:3]))


def smooth_enabled():
    return paths.params().GetBool(SMOOTH, True)


def smooth_default():
    """New parts drawn at ANGULAR, once: Mod/Part's value is the Options page's own."""
    store = paths.params()
    if not smooth_enabled() or store.GetBool("SmoothCurvesDefaultSet", False):
        return
    part = App.ParamGet(PART)
    if abs(part.GetFloat("MeshAngularDeflection", _FREECAD_ANGULAR) - _FREECAD_ANGULAR) < 1e-6:
        part.SetFloat("MeshAngularDeflection", ANGULAR)
    store.SetBool("SmoothCurvesDefaultSet", True)


LAZY = "SmoothCurvesWhenShown"
_pending = {}           # document name -> True: its smooth redraw waits until one of its 3D views is on show
_watch = [None]         # docopen r2: event filter on the MDI area and its windows while something waits (no poll)
_due = [False]


def lazy_enabled():
    """docopen: a document opened with no 3D view on show (a drawing opens on its sheet) gets the smooth
    redraw when a 3D view of it is first shown, or before it is saved, instead of while it opens (1.3 s on
    a 4-view drawing of the Engine Block). The sheet is drawn from the exact shapes, not the 3D mesh.
    Mod/FreeWorks SmoothCurvesWhenShown, default on."""
    try:
        return paths.params().GetBool(LAZY, True)
    except Exception:
        return False


def _shown_3d(name):
    """True when a 3D view of document name is on screen; None when the document has no GUI side."""
    try:
        import FreeCADGui as Gui
        gdoc = Gui.getDocument(name)
    except Exception:
        return None
    if gdoc is None:
        return None
    try:
        views = gdoc.mdiViewsOfType("Gui::View3DInventor")
    except Exception:
        return True
    covered = False
    active = None
    try:
        from PySide import QtWidgets
        mdi = Gui.getMainWindow().findChild(QtWidgets.QMdiArea)
        sub = mdi.activeSubWindow() if mdi is not None else None
        active = sub.widget() if sub is not None else None
        # one window maximized (or the tabbed view): the windows behind it are not on show
        covered = sub is not None and (mdi.viewMode() == QtWidgets.QMdiArea.TabbedView or sub.isMaximized())
    except Exception as _fw_err:
        _fw_log("matte.py:mdi", _fw_err)
    for v in views:
        try:
            gv = v.graphicsView()
            if gv is None:
                return True
            if active is not None and (active is gv or active.isAncestorOf(gv)):
                return True
            if gv.isVisible() and gv.width() > 0 and gv.height() > 0:
                # r2: a window behind another (maximized sheet, other tab) has no visible part; tiled windows
                # in the tabbed mode do
                try:
                    if not gv.visibleRegion().isEmpty():
                        return True
                except Exception:
                    if not covered:
                        return True
        except Exception:
            return True
    return False


def _check_pending(*_args):
    if _args and _pending:
        # a window was activated: look on the next turn, so a document that is closing all its windows
        # (App.closeDocument closes the sheet, then the 3D view comes up for a moment) is gone by then
        QtCore.QTimer.singleShot(0, _check_pending)
        return
    try:
        from . import teardown
        if teardown.closing():
            _pending.clear()
            _unwatch()
            return
    except Exception as _fw_err:
        _fw_log("matte.py:closing", _fw_err)
    for name in list(_pending):
        doc = App.listDocuments().get(name)
        if doc is None:
            _pending.pop(name, None)
            continue
        shown = _shown_3d(name)
        if shown is None:
            _pending.pop(name, None)        # no GUI side any more: nothing to draw
        elif shown:
            try:
                smooth_now(name)
            except Exception as _fw_err:
                _pending.pop(name, None)
                _fw_log("matte.py:smooth later", _fw_err)
    if not _pending:
        _unwatch()


def _clean_gui(name):
    """The GUI document of name while nothing in it waits to be saved, else None."""
    try:
        import FreeCADGui as Gui
        gdoc = Gui.getDocument(name)
        return None if gdoc is None or gdoc.Modified else gdoc
    except Exception as _fw_err:
        _fw_log("matte.py:clean", _fw_err)
        return None


def smooth_now(name, keep_clean=True):
    """The waiting smooth redraw of document name, now. A document that was clean stays clean."""
    if _pending.pop(name, None) is None:
        return 0
    doc = App.listDocuments().get(name)
    if doc is None:
        return 0
    gdoc = _clean_gui(name) if keep_clean else None
    n = make_smooth(doc, lazy=False)
    if gdoc is not None:
        try:
            gdoc.Modified = False
        except Exception as _fw_err:
            _fw_log("matte.py:smooth_now clean", _fw_err)
    return n


class _Watch(QtCore.QObject):
    """docopen r2: no timer. A covered 3D view comes on show only when the MDI area or one of its windows
    changes (activation, restore from maximized, tabbed/sub-window mode, resize, a window shown, hidden or
    closed, undocked). Each such event asks for one look on the next turn and one 300 ms later."""
    KINDS = None

    def eventFilter(self, obj, ev):
        try:
            if ev.type() in _Watch.KINDS:
                _soon()
        except Exception as _fw_err:
            _fw_log("matte.py:watch", _fw_err)
        return False


def _soon(*_args):
    if _due[0] or not _pending:
        return
    _due[0] = True

    def go():
        _due[0] = False
        _check_pending()
    QtCore.QTimer.singleShot(0, go)
    QtCore.QTimer.singleShot(300, _check_pending)


def _mdi():
    import FreeCADGui as Gui
    from PySide import QtWidgets
    return Gui.getMainWindow().findChild(QtWidgets.QMdiArea)


def _watch_all():
    """Filter on the MDI area and every window in it (new windows are picked up when they are activated)."""
    w = _watch[0]
    mdi = _mdi()
    if mdi is None:
        return
    if w is None:
        E = QtCore.QEvent
        # not ChildRemoved / LayoutRequest: the MDI area gets those several times a second at rest
        _Watch.KINDS = {E.Show, E.Hide, E.Close, E.Resize, E.WindowStateChange, E.ParentChange}
        w = _Watch()
        w.setObjectName("FW_SmoothWhenShown")
        w._on = []
        _watch[0] = w
        mdi.subWindowActivated.connect(_activated)
    try:
        import shiboken6 as _sh
    except Exception:
        _sh = None
    if _sh is not None:
        w._on = [o for o in w._on if _sh.isValid(o)]
    for o in [mdi] + list(mdi.subWindowList()):
        if not any(o is x for x in w._on):
            o.installEventFilter(w)
            w._on.append(o)


def _activated(*_args):
    if not _pending:
        return
    try:
        _watch_all()
    except Exception as _fw_err:
        _fw_log("matte.py:activated", _fw_err)
    _check_pending(True)


def _unwatch():
    w = _watch[0]
    if w is None:
        return
    for o in list(w._on):
        try:
            o.removeEventFilter(w)
        except Exception:
            pass        # window already deleted
    w._on = []


_export = [None]


def _wrap_export():
    """docopen r2 N2: VRML / Inventor export (Gui.export, used by Save As and macros) writes the 3D view's
    mesh, so a document still waiting gets its smooth redraw first, as it had it before docopen."""
    import FreeCADGui as Gui
    if _export[0] is not None:
        return
    orig = getattr(Gui, "export", None)
    if orig is None:
        return

    def export(objs, *args, **kw):
        if _pending:
            try:
                names = set()
                for o in (objs if isinstance(objs, (list, tuple)) else [objs]):
                    d = getattr(o, "Document", None)
                    if d is not None:
                        names.add(d.Name)
                for n in (names & set(_pending)) if names else list(_pending):
                    smooth_now(n)
            except Exception as _fw_err:
                _fw_log("matte.py:export", _fw_err)
        return orig(objs, *args, **kw)
    export.__doc__ = getattr(orig, "__doc__", None)
    export._fw_orig = orig
    _export[0] = export
    Gui.export = export


def _unwrap_export():
    try:
        import FreeCADGui as Gui
        if _export[0] is not None and getattr(Gui, "export", None) is _export[0]:
            Gui.export = _export[0]._fw_orig
    except Exception as _fw_err:
        _fw_log("matte.py:unwrap export", _fw_err)
    _export[0] = None


def _wait_for_view(name):
    _pending[name] = True
    try:
        _wrap_export()
        _watch_all()
    except Exception as _fw_err:
        _fw_log("matte.py:wait", _fw_err)
        _pending.pop(name, None)
        return False
    return True


def make_smooth(doc, lazy=True):
    """Redraws the parts of doc still at FreeCAD's 28.5° at the angular deviation of the Options."""
    if not smooth_enabled() or doc is None:
        return 0
    try:
        if "FreeWorks:Image_Quality_Angular_deviation" in dict(doc.Meta):     # QUALITY
            return 0        # the document keeps its own Image Quality (Document Properties): left as saved
    except Exception as _fw_err:
        _fw_log("matte.py:79", _fw_err)
    angular = App.ParamGet(PART).GetFloat("MeshAngularDeflection", _FREECAD_ANGULAR)
    if angular >= _FREECAD_ANGULAR - 1e-6:
        return 0
    if lazy and lazy_enabled() and _shown_3d(doc.Name) is False and _any_at_default(doc):
        if _wait_for_view(doc.Name):
            return 0
    n = 0
    for obj in doc.Objects:
        vo = getattr(obj, "ViewObject", None)
        try:
            if vo is None or not hasattr(vo, "AngularDeflection"):
                continue
            if abs(float(vo.AngularDeflection) - _FREECAD_ANGULAR) < 1e-6:
                vo.AngularDeflection = angular
                n += 1
        except Exception as _fw_err:
            _fw_log("matte.py:93", _fw_err)
    return n


def _any_at_default(doc):
    for obj in doc.Objects:
        vo = getattr(obj, "ViewObject", None)
        try:
            if vo is not None and hasattr(vo, "AngularDeflection") and abs(float(vo.AngularDeflection) - _FREECAD_ANGULAR) < 1e-6:
                return True
        except Exception:
            continue
    return False


# look-053: the FreeWorks blue-grey default part (style DefaultShapeColor 0x8F94AA) saved with FreeCAD's
# grey ambient (0.333) shows a grey shadow side under SOLIDWORKS' strong ambient light; it gets the
# default part's own shadow tone (style DefaultAmbientColor 0x51535F), as a part made now has.
_BLUE_GREY = (0x8F / 255.0, 0x94 / 255.0, 0xAA / 255.0)
_FREECAD_AMBIENT = 0x55 / 255.0
SHADOW_TONE = (0x51 / 255.0, 0x53 / 255.0, 0x5F / 255.0)


def grey_shadow_default(material):
    """An older part at the stock blue-grey with FreeCAD's grey ambient. Only on 26.3 and later,
    where the theme writes the SOLIDWORKS shadow tone for new parts (look-053 r2)."""
    try:
        if tuple(map(int, App.Version()[:2])) < (26, 3):
            return False
    except Exception:
        return False
    return (all(abs(c - _FREECAD_AMBIENT) < 0.02 for c in material.AmbientColor[:3])
            and all(abs(a - b) < 0.01 for a, b in zip(material.DiffuseColor[:3], _BLUE_GREY)))


def make_matte(doc):
    """Gives every appearance of doc still at FreeCAD's shiny default the matte shine (and its
    round faces the smooth drawing). A document that was clean stays clean: cleanopen.py can't clear
    the mark of an assembly, whose parts are loaded after it opens."""
    if doc is None:
        return 0
    gdoc = _clean_gui(doc.Name)
    make_smooth(doc)
    n = _make_matte(doc) if enabled() else 0
    if gdoc is not None and gdoc.Modified:
        try:
            gdoc.Modified = False
        except Exception as _fw_err:
            _fw_log("matte.py:keep clean", _fw_err)
    return n


def _make_matte(doc):
    n = 0
    for obj in doc.Objects:
        vo = getattr(obj, "ViewObject", None)
        if vo is None or not hasattr(vo, "ShapeAppearance"):
            continue
        try:
            looks = list(vo.ShapeAppearance)
        except Exception:
            continue
        if not looks or not any(shiny_default(m) or grey_shadow_default(m) for m in looks):
            continue
        for m in looks:
            if shiny_default(m):
                m.SpecularColor = SPECULAR + (1.0,)
                m.Shininess = SHININESS
            if grey_shadow_default(m):
                m.AmbientColor = SHADOW_TONE + (1.0,)
        try:
            vo.ShapeAppearance = looks
            changed.append((doc.Name, obj.Name))
            n += 1
        except Exception as _fw_err:
            _fw_log("matte.py:125", _fw_err)
    return n


class _Observer:
    def __init__(self):
        self.seen = set()

    def slotFinishRestoreDocument(self, doc):
        self.later(doc.Name)

    def slotActivateDocument(self, doc):
        # as cleanopen.py: FreeCAD 1.1 tells Python little when a file finishes opening
        if doc.FileName:
            self.later(doc.Name)

    def later(self, name):
        if name in self.seen:
            return
        self.seen.add(name)
        # once the view's looks are read back, and after cleanopen.py has seen the file open clean
        QtCore.QTimer.singleShot(300, lambda: make_matte(App.listDocuments().get(name)))

    def slotDeletedDocument(self, doc):
        self.seen.discard(doc.Name)
        _pending.pop(doc.Name, None)

    def slotStartSaveDocument(self, doc, filename):
        # a file saved before its 3D view was shown keeps what it saved before (the smooth angular value)
        if doc.Name in _pending:
            smooth_now(doc.Name, keep_clean=False)

    def slotCreatedObject(self, obj):
        # a shape made in a document with its own Image Quality is drawn at it (the view object is
        # made after this signal: right after)
        try:
            meta = obj.Document.Meta
            if not any(k in meta for k in QUALITY):
                return
        except Exception:
            return
        QtCore.QTimer.singleShot(0, lambda d=obj.Document.Name, n=obj.Name: document_quality(d, n))


QUALITY = {"FreeWorks:Image_Quality_Angular_deviation": "AngularDeflection",
           "FreeWorks:Image_Quality_Deviation": "Deviation"}


def document_quality(doc_name, obj_name):
    """Document Properties > Image Quality kept in the file, on one new object."""
    doc = App.listDocuments().get(doc_name)
    obj = doc.getObject(obj_name) if doc is not None else None
    vo = getattr(obj, "ViewObject", None)
    if vo is None:
        return
    meta = dict(doc.Meta)
    for key, prop in QUALITY.items():
        if key in meta and prop in vo.PropertiesList:
            try:
                setattr(vo, prop, float(meta[key]))
            except Exception as _fw_err:
                _fw_log("matte.py:180", _fw_err)


def install():
    global _observer
    if _observer is not None:
        return
    smooth_default()
    _observer = _Observer()
    App.addDocumentObserver(_observer)
    # FreeCAD 1.1 sends no restore signals to Python: restorehook reports opened files instead
    from . import restorehook
    restorehook.on_restored(_observer.slotFinishRestoreDocument)
    for doc in App.listDocuments().values():
        _observer.slotActivateDocument(doc)


def remove():
    global _observer
    _pending.clear()
    _unwatch()
    _unwrap_export()
    if _observer is not None:
        try:
            App.removeDocumentObserver(_observer)
        except Exception as _fw_err:
            _fw_log("matte.py:203", _fw_err)
    _observer = None
