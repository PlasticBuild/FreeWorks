# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks habit: a PropertyManager starts with the values used the last time it was OK'd
(Fillet radius, Chamfer distance, Shell thickness, Draft angle, Revolve angle, pattern spacing...).

- remember(view): connects the page's OK (the task panel's accept button, which the header check,
  Enter and the right-click OK all press) so the page's number fields are written to
  Mod/<look>/PMLast/<title> when the page is accepted. Cancel keeps nothing.
- restore(view): once per page, when the page makes a new feature (an object was created just
  before it opened), sets its number fields to the remembered values. Edit Feature never changes
  anything: no object is created in its undo step.
Extrude and Cut keep their own last depth (pmkeys). Assembly, drawing and sketch pages are left alone.
pmlayout.install calls both on every refresh; both are idempotent. Off switch: Mod/<look> PMLastValues false.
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

import time

import FreeCAD as App
from PySide import QtCore, QtWidgets

from . import paths

PARAM = "PMLastValues"
DONE = "swPMLastDone"
HOOKED = "swPMLastHooked"
NEW_WINDOW = 4.0                 # s: an object created this long before the page opened = a new feature
SKIP_TITLES = ("Mate", "Move Component", "Rotate Component", "Insert Components", "Smart Dimension",
               "Model View", "Projected View", "Section View", "Detail View", "Note", "Balloon",
               "Bill of Materials", "Hole Callout", "Exploded View", "Measure", "Mass Properties")
# pmkeys and the Fillet, Chamfer and Draft panels load and commit these values
# themselves. Replaying another copy on a later layout tick can replace a
# typed value and start a second preview while the first one is visible.
OWN_FIELDS = frozenset((
    "lengthEdit", "SWDraftAngle",
    "SWFilletRadius", "SWFilletDistance1", "SWFilletDistance2", "SWFilletRho",
    "SWFilletConicRadius", "SWFilletSetbackDistance", "SWVarFilletRadius", "SWVarFilletRadius2",
    "SWChamferDistance", "SWChamferDistance2", "SWChamferDistance3", "SWChamferAngle",
))


_created = [0.0]


class _Watch:
    def __init__(self):
        self.transaction = None
        self.names = set()

    def slotCreatedObject(self, obj):
        # A file open emits this for every existing feature too.
        try:
            doc = obj.Document
            if doc.Restoring or getattr(doc, "Transacting", False):
                return
            _created[0] = time.time()
            active = App.getActiveTransaction()
            if not active:
                return
            key = (doc.Name, active[1])
            if key != self.transaction:
                self.names.clear()
                self.transaction = key
            self.names.add(obj.Name)
        except Exception as error:
            _fw_log("pmlast.py:created", error)

    def new_feature(self):
        """A recent creation elsewhere must never reset a feature being edited."""
        from . import editobj
        import FreeCADGui as Gui
        try:
            gui = Gui.ActiveDocument
            obj = editobj.of(gui.getInEdit()) if gui is not None else None
            active = App.getActiveTransaction()
            if obj is None:
                # A page of its own (Helix/Spiral, Curve Through XYZ Points...): the time window, unless its
                # step has made nothing yet. That is Edit Feature just after something else was made: the
                # last values went into the feature and OK kept them.
                return not active or gui is None or self.transaction == (gui.Document.Name, active[1])
            return bool(active and self.transaction == (obj.Document.Name, active[1])
                        and obj.Name in self.names)
        except Exception as error:
            _fw_log("pmlast.py:new-feature", error)
            return False

    def slotFinishRestoreDocument(self, doc):
        _created[0] = 0.0

    # Transaction replay also emits slotCreatedObject. Restored features
    # already own their dimensions, even when edited within four seconds.
    def slotUndoDocument(self, doc):
        _created[0] = 0.0

    def slotRedoDocument(self, doc):
        _created[0] = 0.0


_watch = None


def _start_watch():
    global _watch
    if _watch is None:
        _watch = _Watch()
        App.addDocumentObserver(_watch)


def _on():
    try:
        return paths.params().GetBool(PARAM, True)
    except Exception:
        return True


def _group(title):
    safe = "".join(c if c.isalnum() else "_" for c in title)[:60] or "Page"
    return paths.params().GetGroup("PMLast").GetGroup(safe)


def _fields(view):
    out, n = [], 0
    for w in view.findChildren(QtWidgets.QAbstractSpinBox):
        try:
            if not (w.isVisible() and w.isEnabled()) or w.isReadOnly():
                continue
        except RuntimeError:
            continue
        n += 1
        name = w.objectName()
        # The wizard restores the whole specification together. The same
        # spin box can mean a drill, a counterbore or a countersink. A file
        # open also creates objects, so the new-feature timer can fire on edit.
        if name in OWN_FIELDS or name.startswith(("qt_", "SWHoleSpec")):
            continue
        if isinstance(w, QtWidgets.QSpinBox):
            continue        # counts (pattern instances) start at the page's own: a count of 1 left from a
            # last run made Instances to Vary do nothing
        out.append((name or "#%d" % n, w))
    return out


def _skip(title):
    return not title or any(title.startswith(t) for t in SKIP_TITLES)


def _mate_page(view):
    """The Mate page takes the name of its mate (Coincident1) after the second pick, so SKIP_TITLES misses it.
    The last values then went into its Distance and Angle boxes like typed ones, and the first mate of the
    next assembly came out as an Angle or Distance instead of Coincident."""
    return view.findChild(QtWidgets.QDoubleSpinBox, "FW_MateDistance") is not None


def _accept_buttons(view):
    out = []
    for box in view.findChildren(QtWidgets.QDialogButtonBox):
        for b in box.buttons():
            if box.buttonRole(b) in (QtWidgets.QDialogButtonBox.AcceptRole, QtWidgets.QDialogButtonBox.YesRole):
                out.append(b)
    return out


def remember(view, title):
    if not _on() or _skip(title) or _mate_page(view):
        return
    _start_watch()
    for b in _accept_buttons(view):
        if b.property(HOOKED) == title:
            continue
        b.setProperty(HOOKED, title)
        b.pressed.connect(lambda v=view, t=title: _save(v, t))


def _save(view, title):
    from . import pmvalues
    try:
        g = _group(title)
        for key, w in _fields(view):
            try:
                g.SetFloat(key, float(pmvalues._value(w)))
            except Exception as _fw_err:
                _fw_log("pmlast.py:123", _fw_err)
    except Exception as error:
        App.Console.PrintLog("FreeCAD: PM last values: %r\n" % (error,))


def restore(view, title):
    if not _on() or _skip(title) or _mate_page(view):
        return
    _start_watch()
    buttons = _accept_buttons(view)
    if not buttons or buttons[0].property(DONE):
        return          # once per page: a new page has a new button box
    buttons[0].setProperty(DONE, True)
    if time.time() - _created[0] > NEW_WINDOW or not _watch.new_feature():
        return          # Edit Feature (or a page that makes nothing): its own values stay
    from . import pmvalues
    g = _group(title)
    try:
        have = {name for kind, name, _v in (g.GetContents() or []) if kind == "Float"}
    except Exception:
        have = set()
    for name, w in _fields(view):
        if name not in have:
            continue
        try:
            value = g.GetFloat(name)
            if abs(float(pmvalues._value(w)) - value) > 1e-12:
                pmvalues._set_value(w, value)
        except Exception as _fw_err:
            _fw_log("pmlast.py:152", _fw_err)
