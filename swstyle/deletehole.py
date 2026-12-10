# SPDX-License-Identifier: LGPL-2.1-or-later
"""deletehole-050: SolidWorks' Delete Hole, used the SolidWorks way.

FreeWorks had Delete Hole only as a menu/CommandManager command, and its feature could not be edited:
- Delete key: in SolidWorks, picking the edge of a hole in a surface body and pressing Delete asks whether
  to delete the hole(s) or the whole feature (Delete hole(s) is the default: Enter or OK). In FreeWorks the
  Delete key went on to FreeCAD's own Delete, which deleted the WHOLE surface body the edge was on;
- Edit Feature / double-click on the feature did nothing (it had no view provider), so a hole could not be
  added or taken back out, and the tree showed FreeCAD's plain icon and the label "Delete Hole";
- the command with nothing picked asked for picks in a bare pick page, with no preview.

With this on:
- Delete key with only hole edges of surface bodies picked: the Delete Hole Option box (Delete hole(s) /
  Delete feature, OK, Cancel). Delete hole(s) makes a Delete-Hole feature (one Undo step); Delete feature
  goes on to FreeCAD Confirm Delete with the whole body picked. Anything else picked: Delete as before;
- the Delete Hole PropertyManager (command with nothing picked, Edit Feature, double-click): a list of the
  hole edges (a picked face fills all its holes), click a hole edge again or Delete in the list to take it
  out, the fill worked out as each hole is picked (a hole that cannot be filled says so), OK / Cancel (one Undo step; Cancel leaves the feature as it was);
- the feature gets an icon and a numbered label (Delete-Hole1, Delete-Hole2), also in files made before.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/DeleteHoleSW (bool; read at start-up).
parttools.py and confirmdelete.py are not edited: confirmdelete.handle and parttools' Delete Hole command
are wrapped at start-up. The feature itself is still parttools.DeleteHole (files stay readable without it).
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

PARAM = "DeleteHoleSW"
TITLE = "Delete Hole"
LABEL = "Delete-Hole"                  # SolidWorks' tree name: Delete-Hole1, Delete-Hole2
COMMAND = "SWStyle_DeleteHole"
CHOICES = ("Delete hole(s)", "Delete feature")
ICONS = ("FREESHAPE_FILL_HOLE", "FEATURES_DELETE_FACE")
ORIGINAL = {}
LAST = []                              # the last option box / page, for checks


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


# ---- what a pick is ---------------------------------------------------------------------------

def is_surface_body(obj):
    shape = getattr(obj, "Shape", None)
    try:
        return shape is not None and not shape.isNull() and bool(shape.Faces) and not shape.Solids
    except Exception:
        return False


def hole_of(shape, edge_name):
    """(face index, wire) of the hole (an inner loop of a face) the edge is on, or None."""
    try:
        edge = shape.getElement(edge_name)
    except Exception:
        return None
    for i, face in enumerate(shape.Faces):
        outer = face.OuterWire
        for wire in face.Wires:
            if wire.isSame(outer):
                continue
            if any(e.isSame(edge) for e in wire.Edges):
                return i, wire
    return None


def resolve(obj, sub):
    """(object, element) a selection names: a sub path through a body ends at the object it names."""
    parts = (sub or "").split(".")
    holder = obj
    for name in parts[:-1]:
        found = obj.Document.getObject(name)
        if found is not None:
            holder = found
    return holder, parts[-1]


def hole_picks(selection=None):
    """[(surface body, [EdgeN, ...])] when every pick is an edge of a hole in a surface body, else None."""
    if selection is None:
        selection = Gui.Selection.getSelectionEx("", 0)
    out = []
    for sel in selection:
        subs = [s for s in sel.SubElementNames if s]
        if not subs:
            return None
        for sub in subs:
            obj, element = resolve(sel.Object, sub)
            if not element.startswith("Edge") or not is_surface_body(obj) or hole_of(obj.Shape, element) is None:
                return None
            for o, edges in out:
                if o is obj:
                    if element not in edges:
                        edges.append(element)
                    break
            else:
                out.append((obj, [element]))
    return out or None


# ---- the feature ------------------------------------------------------------------------------

def _icon():
    try:
        from . import icons
        for name in ICONS:
            path = icons.pixmap_path(name)
            if path:
                return path
    except Exception as _fw_err:
        _fw_log("deletehole.icon", _fw_err)
    return ""


class DeleteHoleView:
    """The tree icon, and Edit Feature / double-click opening the Delete Hole PropertyManager."""

    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object

    def getIcon(self):
        return _icon()

    def claimChildren(self):
        return []

    def doubleClicked(self, vobj):
        Gui.ActiveDocument.setEdit(vobj.Object.Name, 0)
        return True

    def setEdit(self, vobj, mode=0):
        if mode != 0:
            return False
        Gui.Control.showDialog(DeleteHolePanel(vobj.Object, editing=True))
        return True

    def unsetEdit(self, vobj, mode=0):
        Gui.Control.closeDialog()
        return True

    def dumps(self):
        return None

    def loads(self, state):
        return None


def _is_delete_hole(obj):
    try:
        from . import parttools
        return isinstance(getattr(obj, "Proxy", None), parttools.DeleteHole)
    except Exception:
        return False


def adopt(doc):
    """Delete Hole features made before (no view provider, label "Delete Hole"): icon, edit and SW label."""
    try:
        from . import naming
    except Exception:
        naming = None
    count = 0
    for obj in list(doc.Objects):
        if not _is_delete_hole(obj):
            continue
        vobj = getattr(obj, "ViewObject", None)
        if vobj is not None and not getattr(vobj, "Proxy", None):
            DeleteHoleView(vobj)
            count += 1
        if obj.Label == TITLE and naming is not None:
            obj.Label = naming.next_label(doc, LABEL)
    return count


def _new(doc):
    from . import parttools, naming
    obj = doc.addObject("Part::FeaturePython", "DeleteHole")
    parttools.DeleteHole(obj)
    if App.GuiUp and getattr(obj, "ViewObject", None) is not None:
        DeleteHoleView(obj.ViewObject)
    obj.Label = naming.next_label(doc, LABEL)
    return obj


def good(obj):
    try:
        return obj.isValid() and not obj.Shape.isNull()
    except Exception:
        return False


def _hide(picks):
    for link, _subs in picks:
        try:
            link.ViewObject.Visibility = False      # the surface body goes on in the filled one
        except Exception as _fw_err:
            _fw_log("deletehole.hide", _fw_err)


def _say(text):
    try:
        Gui.getMainWindow().statusBar().showMessage(text, 8000)
    except Exception as _fw_err:
        _fw_log("deletehole.say", _fw_err)


def make(doc, picks):
    """The Delete-Hole feature of picks, in one Undo step; None (nothing left) when it fails."""
    doc.openTransaction(TITLE)
    try:
        obj = _new(doc)
        obj.Faces = [(o, list(s)) for o, s in picks]
        doc.recompute()
        if not good(obj):
            raise ValueError("the holes could not be filled")
        _hide(picks)
    except Exception as error:
        doc.abortTransaction()
        _say("Delete Hole: %s." % error)
        return None
    doc.commitTransaction()
    return obj


# ---- the Delete key ---------------------------------------------------------------------------

class HoleOption(QtWidgets.QDialog):
    """Delete hole(s) (default) or Delete feature; OK, Cancel."""

    def __init__(self, count, parent=None):
        super().__init__(parent)
        self.setObjectName("SWStyle_DeleteHoleOption")
        self.setWindowTitle("Delete Hole Option")
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(QtWidgets.QLabel("The selected edge%s %s on a hole of a surface. Delete:"
                                       % ("s" if count > 1 else "", "are" if count > 1 else "is")))
        self.radios = []
        for i, text in enumerate(CHOICES):
            b = QtWidgets.QRadioButton(text)
            b.setObjectName("SWStyle_DeleteHoleOption_%d" % i)
            b.setChecked(i == 0)
            lay.addWidget(b)
            self.radios.append(b)
        box = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        lay.addWidget(box)
        LAST[:] = [self]

    def choice(self):
        for b, text in zip(self.radios, CHOICES):
            if b.isChecked():
                return text
        return CHOICES[0]


def ask(count):
    """The picked choice, or None (Cancel)."""
    try:
        parent = Gui.getMainWindow()
    except Exception:
        parent = None
    box = HoleOption(count, parent)
    return box.choice() if box.exec() else None


def handle():
    """confirmdelete.handle first sees hole edges of surface bodies picked; everything else as before."""
    original = ORIGINAL["handle"]
    try:
        gdoc = Gui.ActiveDocument
        busy = gdoc is None or gdoc.getInEdit() is not None or bool(Gui.Control.activeDialog())
        picks = None if busy else hole_picks()
    except Exception as _fw_err:
        _fw_log("deletehole.handle", _fw_err)
        picks = None
    if not picks:
        return original()
    choice = ask(sum(len(s) for _o, s in picks))
    if choice is None:
        return True                                  # Cancel: nothing deleted
    if choice == CHOICES[1]:
        Gui.Selection.clearSelection()
        for obj, _s in picks:
            Gui.Selection.addSelection(obj)
        return original()                            # Confirm Delete, or FreeCAD's Delete, on the bodies
    make(picks[0][0].Document, picks)
    return True


handle._fw_deletehole = True


# ---- the command and the PropertyManager ------------------------------------------------------

def command():
    """Delete Hole: with hole edges (or faces) picked, the feature at once; else the PropertyManager."""
    picks = hole_picks()
    if picks:
        return make(picks[0][0].Document, picks)
    doc = App.ActiveDocument
    if doc is None:
        return None
    panel = DeleteHolePanel(None, doc=doc)
    Gui.Control.showDialog(panel)
    return panel


command._fw_deletehole = True


def _row(obj, sub):
    return "%s<%s>@%s" % (sub[:4], sub[4:], obj.Label)        # SolidWorks' rows: Edge<3>@Surface-Extrude1


class DeleteHolePanel:
    """Selections: the hole edges (or faces) whose holes are filled, worked out as they are picked."""

    def __init__(self, obj, editing=False, doc=None):
        self.doc = obj.Document if obj is not None else doc
        self.editing = editing
        self.doc.openTransaction(("Edit " + obj.Label) if obj is not None else TITLE)
        self.obj = obj if obj is not None else _new(self.doc)
        self.picks = [(o, list(s)) for o, s in (self.obj.Faces or [])]
        self.shown = []
        # the feature is worked out as holes are picked (a fill that fails says so at once), but kept hidden
        # while the page is open: its edges lie on the surface's, and a click must reach the surface's hole
        self._visible(self.obj, False)
        if editing:
            # the surfaces it fills are hidden: shown while editing, so their holes can be picked
            for o, _s in self.picks:
                vobj = getattr(o, "ViewObject", None)
                if vobj is not None and not vobj.Visibility:
                    vobj.Visibility = True
                    self.shown.append(o)
        page = QtWidgets.QWidget()
        page.setWindowTitle("Selections")
        page.setProperty("swstyle_pm_title", TITLE)
        page.setProperty("swstyle_pm_icon", ICONS[0])
        lay = QtWidgets.QVBoxLayout(page)
        self.list = QtWidgets.QListWidget()
        self.list.setObjectName("SWStyle_DeleteHoles")
        self.list.setToolTip("Edges of the holes to delete (a face: all of its holes)")
        self.list.setMaximumHeight(100)
        lay.addWidget(self.list)
        self.message = QtWidgets.QLabel("")
        self.message.setWordWrap(True)
        self.message.setVisible(False)
        lay.addWidget(self.message)
        lay.addStretch(1)
        self.form = page
        try:
            from . import pmboxes
            pmboxes.mark(self.list, True)
            pmboxes.bind(self.list, remove=self._drop_row)
        except Exception as _fw_err:
            _fw_log("deletehole.pmboxes", _fw_err)
        self._fill()
        try:
            Gui.Selection.clearSelection()
            Gui.Selection.addObserver(self)
        except Exception as _fw_err:
            _fw_log("deletehole.observer", _fw_err)
        LAST[:] = [self]

    @staticmethod
    def _visible(obj, on):
        vobj = getattr(obj, "ViewObject", None)
        if vobj is not None:
            try:
                vobj.Visibility = on
            except Exception as _fw_err:
                _fw_log("deletehole.visible", _fw_err)

    # ---- the list
    def rows(self):
        return [(o, s) for o, subs in self.picks for s in subs]

    def _fill(self):
        self.list.clear()
        for o, s in self.rows():
            self.list.addItem(_row(o, s))

    def _show(self, text=""):
        self.message.setText(text)
        self.message.setVisible(bool(text))

    def _apply(self):
        self.picks = [(o, s) for o, s in self.picks if s]
        self._fill()
        self.obj.Faces = [(o, list(s)) for o, s in self.picks]
        self.doc.recompute()
        if self.picks and not good(self.obj):
            self._show("These holes cannot be filled. Take the last one out of the list.")
        else:
            self._show("")

    def _drop_row(self, row=None):
        if row is None:
            row = self.list.currentRow()
        rows = self.rows()
        if 0 <= row < len(rows):
            self.drop(*rows[row])

    def drop(self, obj, sub):
        for o, subs in self.picks:
            if o is obj and sub in subs:
                subs.remove(sub)
        self._apply()

    def _same_hole(self, obj, sub):
        """The listed edge on the same hole as sub, or None."""
        mine = hole_of(obj.Shape, sub)
        if mine is None:
            return None
        for o, s in self.rows():
            if o is obj and s.startswith("Edge"):
                other = hole_of(o.Shape, s)
                if other is not None and other[1].isSame(mine[1]):
                    return s
        return None

    def pick(self, obj, sub):
        """A click: a hole edge (again: out of the list) or a face of a surface body."""
        if obj is self.obj or not is_surface_body(obj):
            self._show("Pick an edge of a hole in a surface body.")
            return False
        if sub.startswith("Edge"):
            if hole_of(obj.Shape, sub) is None:
                self._show("This edge is not on a hole. Pick an edge of a hole (an inner loop of a face).")
                return False
            listed = self._same_hole(obj, sub)
            if listed is not None:
                self.drop(obj, listed)                   # SolidWorks: a second click takes the hole out
                return True
        elif not sub.startswith("Face"):
            self._show("Pick an edge of a hole in a surface body.")
            return False
        for o, subs in self.picks:
            if o is obj:
                if sub not in subs:
                    subs.append(sub)
                break
        else:
            self.picks.append((obj, [sub]))
        self._apply()
        return True

    def addSelection(self, doc, name, sub, pnt=None):
        try:
            d = App.getDocument(doc)
            obj, element = resolve(d.getObject(name), sub)
            if element:
                self.pick(obj, element)
        except Exception as _fw_err:
            _fw_log("deletehole.addSelection", _fw_err)

    # ---- OK / Cancel
    def getStandardButtons(self):
        return int(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)

    def _close(self):
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("deletehole.removeObserver", _fw_err)
        if self.editing:
            Gui.ActiveDocument.resetEdit()
        else:
            Gui.Control.closeDialog()

    def accept(self):
        if not self.picks:
            self._show("Pick the edges of the holes to delete.")
            return False
        if not good(self.obj):
            self._show("These holes cannot be filled. Take the last one out of the list.")
            return False
        _hide(self.picks)
        self._visible(self.obj, True)
        self.doc.commitTransaction()
        self._close()
        return True

    def reject(self):
        self.doc.abortTransaction()                    # a new feature goes, an edited one is as it was
        self.doc.recompute()
        _hide([(o, None) for o in self.shown])
        if self.editing:
            self._visible(self.obj, True)
        self._close()
        return True


# ---- start-up ---------------------------------------------------------------------------------

class _Restored:
    def slotFinishRestoreDocument(self, doc):
        try:
            adopt(doc)
        except Exception as _fw_err:
            _fw_log("deletehole.restored", _fw_err)


_observer = []


def install():
    """Wrap confirmdelete.handle and parttools' Delete Hole command; True when on."""
    if not enabled():
        return False
    from . import confirmdelete, parttools
    if not getattr(confirmdelete.handle, "_fw_deletehole", False):
        ORIGINAL["handle"] = confirmdelete.handle
        confirmdelete.handle = handle
    entry = parttools.COMMANDS.get(COMMAND)
    if entry is not None and not getattr(entry[2], "_fw_deletehole", False):
        ORIGINAL["command"] = entry[2]
        parttools.COMMANDS[COMMAND] = (entry[0], entry[1], command, entry[3])
    if not _observer:
        _observer.append(_Restored())
        App.addDocumentObserver(_observer[0])
        for doc in App.listDocuments().values():
            try:
                adopt(doc)
            except Exception as _fw_err:
                _fw_log("deletehole.adopt", _fw_err)
    return True
