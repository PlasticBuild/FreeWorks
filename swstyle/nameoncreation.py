# SPDX-License-Identifier: LGPL-2.1-or-later
"""nameoncreation-050: Options > FeatureManager > Name feature on creation, on the tree that is shown.

SolidWorks, with Name feature on creation ticked: when a feature is made, its name in the FeatureManager
tree is picked and opened for typing; Enter keeps the typed name, Escape the default one.

FreeWorks had the check box (optionsextras._new_feature), but:
- it opened the name in FreeCAD's own tree. That tree lies UNDER the SolidWorks-ordered tree (fmtree), so the
  box opened where nobody sees it: nothing seemed to happen, and keys typed next could rename the feature
  without the user knowing;
- it looked the row up by its label in every document's rows, so the same name in another open part could
  be the row opened;
- it also fired for every feature read from a file, and for each object a command makes on the way (the
  sketch of an Extruded Boss as well as the boss: the sketch could win).

With this on:
- the name opens in the shown tree (fmtree's row of that very object, scrolled into view and picked); FreeCAD's
  own tree only when the SolidWorks-ordered tree is off, and then only in that document's rows;
- one name per command: of the objects a command made, the last feature (a sketch only when nothing else
  was made), after its PropertyManager has closed;
- not for objects read from a file, nor brought back by Undo/Redo;
- if the tree is rebuilding at that moment (the row not there yet, or its rows reset right after the name
  opened), it is tried again a few times; once the user types, it is left alone.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/NameOnCreationShownTree (bool; read at start-up).
optionsextras.py is not edited: its _new_feature is replaced at start-up (_Watch looks it up at each call).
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
from PySide import QtCore, QtWidgets

PARAM = "NameOnCreationShownTree"
VIEW = "SWFeatureTree"                 # fmtree.FeatureTree's object name
SKETCH = "Sketcher::SketchObject"
SKIP = ("PartDesign::Body",)
WAIT_MS = 300                          # after the PropertyManager closes
TRIES = 60                             # x 500 ms: how long a PropertyManager may stay open
RETRIES = 3                            # the tree rebuilding: tried again this often, 400 ms apart
ORIGINAL = {}
PENDING = {}                           # document name -> [object names], in the order made
STATE = {"timer": False}
LAST = []                              # (where, object name) of the last name opened, for checks


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


def option_on():
    """Options > FeatureManager > Name feature on creation (off, as in SolidWorks)."""
    try:
        from . import optionspages
        return bool(optionspages.stored("FeatureManager", "Name feature on creation", False))
    except Exception:
        return False


def _replaying(doc):
    """True while the document is read from a file or Undo/Redo brings objects back."""
    if getattr(doc, "Restoring", False):
        return True
    for name in ("isPerformingTransaction", "isRestoring"):
        fn = getattr(doc, name, None)
        try:
            if callable(fn) and fn():
                return True
        except Exception as _fw_err:
            _fw_log("nameoncreation.replaying", _fw_err)
    return False


def wanted(obj):
    tid = getattr(obj, "TypeId", "")
    return tid.startswith(("PartDesign::", "Sketcher::")) and tid not in SKIP


def new_feature(obj):
    """optionsextras._Watch: an object was made."""
    if not option_on() or not wanted(obj):
        return
    doc = obj.Document
    if _replaying(doc):
        return
    PENDING.setdefault(doc.Name, []).append(obj.Name)
    if not STATE["timer"]:
        STATE["timer"] = True
        QtCore.QTimer.singleShot(WAIT_MS, lambda: _tick(TRIES))


def _tick(n):
    if Gui.Control.activeDialog() and n > 0:
        QtCore.QTimer.singleShot(500, lambda: _tick(n - 1))
        return
    STATE["timer"] = False
    fire()


def choose(doc, names):
    """The object to name: the last feature made, else the last sketch; None when all are gone."""
    objs = [o for o in (doc.getObject(n) for n in names) if o is not None]
    features = [o for o in objs if o.TypeId != SKETCH]
    pick = features or objs
    return pick[-1] if pick else None


def fire():
    pending = dict(PENDING)
    PENDING.clear()
    doc = App.ActiveDocument
    if doc is None or doc.Name not in pending:
        return None
    obj = choose(doc, pending[doc.Name])
    if obj is None:
        return None
    open_name(obj)
    return obj


def shown_view():
    """fmtree's tree when it is on screen, else None."""
    try:
        for view in Gui.getMainWindow().findChildren(QtWidgets.QTreeView, VIEW):
            if view.isVisible():
                return view
    except Exception as _fw_err:
        _fw_log("nameoncreation.view", _fw_err)
    return None


def _edit_in_view(view, obj):
    node = view._node_of(obj)
    index = view.fm.index_of(node) if node is not None else QtCore.QModelIndex()
    if not index.isValid():
        return False
    try:
        view.fm_reveal(obj)
    except Exception as _fw_err:
        _fw_log("nameoncreation.reveal", _fw_err)
    view.setCurrentIndex(index)
    return bool(view.edit(index, QtWidgets.QAbstractItemView.AllEditTriggers, None))


def _doc_item(tree, obj):
    """FreeCAD's tree row of obj, under its own document's row."""
    for i in range(tree.topLevelItemCount()):
        app = tree.topLevelItem(i)
        stack = [app.child(k) for k in range(app.childCount())]
        docs = [d for d in stack if d.text(0) in (obj.Document.Label, obj.Document.Name)] or stack
        for top in docs:
            todo = [top]
            while todo:
                item = todo.pop(0)
                if item.text(0) == obj.Label:
                    owner = _object_of(item)
                    if owner is None or owner is obj:
                        return item
                todo.extend(item.child(k) for k in range(item.childCount()))
    return None


def _object_of(item):
    """The document object behind a FreeCAD tree row, when FreeCAD tells (None: it does not)."""
    try:
        name = item.data(0, QtCore.Qt.UserRole)
        if isinstance(name, str):
            return App.ActiveDocument.getObject(name)
    except Exception as _fw_err:
        _fw_log("nameoncreation.item", _fw_err)
    return None


def _edit_in_freecad(obj):
    try:
        trees = [t for t in Gui.getMainWindow().findChildren(QtWidgets.QTreeWidget) if t.isVisible()]
    except Exception:
        trees = []
    for tree in trees:
        item = _doc_item(tree, obj)
        if item is not None:
            tree.setCurrentItem(item)
            tree.editItem(item, 0)
            return True
    return False


def open_name(obj, tries=RETRIES):
    """The row's name opened for typing in the tree on screen. True when it opened."""
    view = shown_view()
    if view is None:
        ok = _edit_in_freecad(obj)
        if ok:
            LAST[:] = [("freecad", obj.Name)]
        return ok
    ok = _edit_in_view(view, obj)
    name, doc = obj.Name, obj.Document.Name

    def again():
        d = App.listDocuments().get(doc)
        o = d.getObject(name) if d is not None else None
        if o is not None and App.ActiveDocument is d:
            open_name(o, tries - 1)
    if ok:
        LAST[:] = [("fmtree", obj.Name)]
        if tries > 0:
            # a rebuild of the tree soon after (a recompute right after OK) resets its rows and closes the box
            # before anything was typed: opened again then. Typing and Enter (no reset) are left alone.
            watch = {"on": True}

            def reset():
                if watch["on"]:
                    watch["on"] = False
                    QtCore.QTimer.singleShot(0, again)
            try:
                view.fm.modelAboutToBeReset.connect(reset)

                def stop():
                    watch["on"] = False
                    try:
                        view.fm.modelAboutToBeReset.disconnect(reset)
                    except Exception as _fw_err:
                        _fw_log("nameoncreation.disconnect", _fw_err)
                QtCore.QTimer.singleShot(1500, stop)
            except Exception as _fw_err:
                _fw_log("nameoncreation.watch", _fw_err)
    elif tries > 0:
        QtCore.QTimer.singleShot(400, again)       # the row is not there yet (the tree is rebuilding)
    return ok


def install():
    """Replace optionsextras._new_feature; True when on."""
    if not enabled():
        return False
    from . import optionsextras
    if optionsextras._new_feature is not new_feature:
        ORIGINAL.setdefault("new_feature", optionsextras._new_feature)
        optionsextras._new_feature = new_feature
    return True
