# SPDX-License-Identifier: LGPL-2.1-or-later
"""Mate PropertyManager: hold Alt to hide the face under the pointer (SW), face by face, off by default.

Customize option MateAltHideFace (default False). While the Mate PropertyManager is open and the option is on:
  - Alt pressed over the 3D view, or the pointer moving with Alt held: the face under the pointer (the first face of the pick ray that
    is not yet hidden) is made fully transparent through the part's per-face ShapeAppearance; the one it showed before comes back.
  - A left click with Alt held selects the face BEHIND the hidden one (the next face on the ray) and goes through the normal
    selection, so the Mate PropertyManager picks it like any other face.
  - Alt released, the PM closed, or the document closed: every face is restored.
FreeCAD has no per-instance face transparency: the change is on the part the component links to, so other instances of the same part
show the face hidden too while Alt is held. The appearance is restored from a saved copy; nothing is written to the document.
"""
import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

OPTION = "MateAltHideFace"
ERRORS = []     # filter errors, for the tests (also written to the Log level)


def _log(site, error):
    ERRORS.append("%s: %s" % (site, error))
    try:
        App.Console.PrintLog("FreeCAD asmaltface %s: %s\n" % (site, error))
    except Exception:
        pass


def enabled():
    try:
        from . import customizedlg
        return bool(customizedlg.option(OPTION, False))
    except Exception:
        return False


def copy_material(m):
    """App.Material has no copy constructor: carry the colours, shininess and transparency over."""
    c = App.Material()
    for name in ("DiffuseColor", "AmbientColor", "SpecularColor", "EmissiveColor", "Shininess", "Transparency"):
        try:
            setattr(c, name, getattr(m, name))
        except Exception:
            pass
    return c


def part_of(obj):
    """The object whose view provider paints the faces: a link's target, else the object."""
    try:
        linked = getattr(obj, "LinkedObject", None)
        return linked if linked is not None else obj
    except Exception:
        return obj


def face_number(component):
    """'Face6' -> 6, anything else (edges, vertices, '') -> None; an assembly path uses its last part."""
    leaf = (component or "").split(".")[-1]
    if leaf.startswith("Face") and leaf[4:].isdigit():
        return int(leaf[4:])
    return None


def pick_front(hits, hidden):
    """The first face hit not already hidden: (index in hits, hit), else None. hits: getObjectsInfo dicts."""
    for i, h in enumerate(hits or []):
        n = face_number(h.get("Component"))
        if n is not None and (h.get("Document"), h.get("Object"), n) not in hidden:
            return i, h
    return None


def pick_behind(hits, front_index):
    """The first face after the front one: the face selected by Alt + click."""
    for h in (hits or [])[front_index + 1:]:
        if face_number(h.get("Component")) is not None:
            return h
    return None


class FaceHider(QtCore.QObject):
    def __init__(self, enabled_fn=enabled, panel=None):
        super().__init__()
        self.panel = panel          # the Mate PropertyManager; when its form is gone the hider removes itself
        self.enabled = enabled_fn
        self.saved = {}          # part name -> (view provider, original ShapeAppearance tuple)
        self.hidden = set()      # (document, object, face number) hidden now
        self.shown = None        # the front hit currently hidden by the pointer
        self.pos = None          # last pointer position in the 3D view's own coordinates (bottom-left origin, device pixels)
        self.alt = False
        self.installed = False

    # ---- life
    def install(self):
        if not self.installed:
            QtWidgets.QApplication.instance().installEventFilter(self)
            self.installed = True

    def remove(self):
        if self.installed:
            try:
                QtWidgets.QApplication.instance().removeEventFilter(self)
            except Exception as error:
                _log("remove", error)
            self.installed = False
        self.restore()

    # ---- the view
    @staticmethod
    def view():
        gdoc = Gui.ActiveDocument
        return gdoc.ActiveView if gdoc is not None else None

    @staticmethod
    def _viewport(widget):
        """The 3D view's drawing widget for an event target, else None."""
        w = widget
        while w is not None:
            if "GL" in w.metaObject().className() or "Quarter" in w.metaObject().className():
                return w
            w = w.parent()
        return None

    def hits(self):
        view = self.view()
        if view is None or self.pos is None:
            return []
        try:
            return list(view.getObjectsInfo((int(self.pos[0]), int(self.pos[1]))) or [])
        except Exception as error:
            _log("hits", error)
            return []

    # ---- hide and restore (per face, through the part's ShapeAppearance)
    def _hide_face(self, hit):
        doc = App.getDocument(hit["Document"])
        obj = doc.getObject(hit["Object"])
        part = part_of(obj)
        vobj = getattr(part, "ViewObject", None)
        n = face_number(hit["Component"])
        if vobj is None or n is None or not hasattr(vobj, "ShapeAppearance"):
            return False
        faces = len(part.Shape.Faces)
        if n < 1 or n > faces:
            return False
        key = (hit["Document"], part.Name)
        if key not in self.saved:
            self.saved[key] = (vobj, tuple(vobj.ShapeAppearance))
        base = self.saved[key][1]
        mats = []
        for i in range(faces):
            m = copy_material(base[i] if i < len(base) else base[0])
            mats.append(m)
        current = tuple(vobj.ShapeAppearance)
        for i in range(faces):
            if i < len(current) and len(current) == faces and current[i].Transparency >= 1.0:
                mats[i].Transparency = 1.0          # keep the faces hidden already
        mats[n - 1].Transparency = 1.0
        vobj.ShapeAppearance = tuple(mats)
        self.hidden.add((hit["Document"], hit["Object"], n))
        return True

    def restore(self):
        for key, (vobj, original) in list(self.saved.items()):
            try:
                vobj.ShapeAppearance = original
            except Exception as error:
                _log("restore", error)
        self.saved.clear()
        self.hidden.clear()
        self.shown = None

    def update_front(self):
        """Alt held: the face under the pointer is hidden, the one hidden before comes back."""
        self.restore()
        found = pick_front(self.hits(), self.hidden)
        if found is None:
            return None
        if self._hide_face(found[1]):
            self.shown = found
        return self.shown

    def select_behind(self):
        """Alt + click: select the face behind the hidden one through the normal selection."""
        hits = self.hits()
        if not hits:
            return None
        front = self.shown[0] if self.shown else -1
        # hits are read with the front face still pickable (FreeCAD picks through transparency): the face behind is the next one
        behind = pick_behind(hits, front if front >= 0 else 0)
        if behind is None:
            return None
        Gui.Selection.addSelection(behind["Document"], behind["Object"], behind["Component"],
                                   behind["x"], behind["y"], behind["z"])
        return behind

    # ---- events
    def eventFilter(self, obj, event):
        try:
            if self.panel is not None and self.panel._gone():
                self.remove()
                return False
            if not self.enabled():
                if self.saved:
                    self.restore()
                return False
            t = event.type()
            E = QtCore.QEvent
            if t == E.MouseMove:
                vp = self._viewport(obj)
                if vp is not None:
                    r = vp.devicePixelRatioF()
                    p = event.position() if hasattr(event, "position") else event.pos()
                    self.pos = (p.x() * r, (vp.height() - p.y()) * r)
                    if self.alt:
                        self.update_front()
            elif t == E.KeyPress and event.key() == QtCore.Qt.Key_Alt and not event.isAutoRepeat():
                self.alt = True
                vp = self._viewport(obj) or self._viewport(QtWidgets.QApplication.focusWidget())
                if vp is not None:      # where the pointer is now, whether or not a move was seen first
                    from PySide import QtGui
                    p = vp.mapFromGlobal(QtGui.QCursor.pos()); r = vp.devicePixelRatioF()
                    if 0 <= p.x() < vp.width() and 0 <= p.y() < vp.height():
                        self.pos = (p.x() * r, (vp.height() - p.y()) * r)
                self.update_front()
            elif t == E.KeyRelease and event.key() == QtCore.Qt.Key_Alt and not event.isAutoRepeat():
                self.alt = False
                self.restore()
            elif t == E.MouseButtonPress and self.alt and event.button() == QtCore.Qt.LeftButton and self._viewport(obj) is not None:
                if self.select_behind() is not None:
                    self._swallow = True
                    return True         # the click is used: FreeCAD must not also pick the front face
            elif t == E.MouseButtonRelease and getattr(self, "_swallow", False) and event.button() == QtCore.Qt.LeftButton:
                self._swallow = False
                return True             # nor on the button coming up
            elif t == E.WindowDeactivate and self.alt:
                self.alt = False
                self.restore()
        except Exception as error:
            _log("eventFilter", error)
        return False


def start(panel):
    """Called by the Mate PropertyManager when it opens; the hider stays inert while the option is off."""
    hider = FaceHider(panel=panel)
    hider.install()
    return hider


def stop(panel):
    hider = getattr(panel, "_alt_hider", None)
    if hider is not None:
        hider.remove()
        panel._alt_hider = None



