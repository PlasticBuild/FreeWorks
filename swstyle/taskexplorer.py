# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: the Task Pane's File Explorer.
- Open in FreeCAD keeps up by itself: a document opened, closed, renamed or saved shows at once (before this the
  list was made once and went stale until Refresh);
- an open assembly (or drawing, or any document linking to others) has its referenced documents under it, as
  SolidWorks lists an assembly's parts under it;
- a document open only because another one uses it (loaded without a window) is a "hidden referenced document":
  it shows under the document using it, and at the top of the list only while Options > File Explorer > Hidden
  referenced documents is on;
- the pointer resting on a file shows its preview (the picture FreeCAD saved in the .FCStd) with its name and
  folder, as SolidWorks shows a file's preview in File Explorer.

Off by default until the PC check passes: Preferences parameter "ExplorerReferences"
(Mod/FreeWorks/TaskPane) = True. install() (taskpane calls it when it loads) wraps Explorer.__init__ and
Explorer.refresh.
"""

import os
import weakref

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/TaskPane"
PARAM = "ExplorerReferences"
OPEN_ROW = "Open in FreeCAD"
PREVIEW_PX = 128
_TREES = []          # weak references to the File Explorer trees
_OBSERVER = []

_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def enabled():
    try:
        return App.ParamGet(PARAM_GROUP).GetBool(PARAM, False)
    except Exception:
        return False


# --------------------------------------------------------------------------- what is open
def has_window(doc):
    """True when the document has a window of its own (not one loaded only because another uses it)."""
    try:
        import FreeCADGui as Gui
        g = Gui.getDocument(doc.Name)
        if g is None:
            return False
        return bool(g.mdiViewsOfType("Gui::MDIView"))
    except Exception as error:
        _fw_log("taskexplorer window", error)
        return True


def references(doc):
    """The other open documents doc uses (links to), in the order FreeCAD gives."""
    try:
        deps = doc.getDependentDocuments(False)
    except TypeError:
        deps = doc.getDependentDocuments()
    except Exception as error:
        _fw_log("taskexplorer deps", error)
        return []
    return [d for d in deps if d is not None and d.Name != doc.Name]


def open_rows(show_hidden):
    """[(doc, [referenced docs])] for the top of Open in FreeCAD: the documents with a window, and the hidden
    referenced ones only when show_hidden (a hidden one nobody uses is listed too: it can't be found otherwise)."""
    docs = list(App.listDocuments().values())
    used = set()
    refs = {}
    for d in docs:
        refs[d.Name] = references(d)
        used.update(r.Name for r in refs[d.Name])
    out = []
    for d in docs:
        if has_window(d) or show_hidden or d.Name not in used:
            out.append((d, refs[d.Name]))
    return out


# --------------------------------------------------------------------------- preview
def thumbnail(path):
    """The preview picture saved in an .FCStd (PNG bytes), else None."""
    if not path or not str(path).lower().endswith(".fcstd") or not os.path.isfile(path):
        return None
    import zipfile
    try:
        with zipfile.ZipFile(path) as z:
            for n in ("thumbnails/Thumbnail.png", "Thumbnail.png"):
                if n in z.namelist():
                    return z.read(n)
    except Exception as error:
        _fw_log("taskexplorer thumbnail", error)
    return None


_CACHE = {}


def preview_file(path):
    """A PNG of the file's preview on disk (for the tooltip's <img>), else ""."""
    try:
        stamp = os.path.getmtime(path)
    except Exception:
        return ""
    key = (os.path.normcase(os.path.abspath(path)), stamp)
    if key in _CACHE:
        return _CACHE[key]
    out = ""
    data = thumbnail(path)
    if data:
        import hashlib
        import tempfile
        folder = os.path.join(tempfile.gettempdir(), "FreeCAD-explorer-previews")
        try:
            os.makedirs(folder, exist_ok=True)
            out = os.path.join(folder, hashlib.md5(repr(key).encode()).hexdigest() + ".png")
            if not os.path.isfile(out):
                with open(out, "wb") as f:
                    f.write(data)
        except Exception as error:
            _fw_log("taskexplorer preview file", error)
            out = ""
    _CACHE[key] = out
    return out


def tooltip(path):
    """The rich tooltip of a file row: its preview (when it has one), its name and its folder."""
    import html
    name, folder = os.path.basename(path), os.path.dirname(path)
    img = preview_file(path)
    pic = '<img src="%s" width="%d"><br>' % (html.escape(img.replace("\\", "/")), PREVIEW_PX) if img else ""
    return "<qt>%s<b>%s</b><br>%s</qt>" % (pic, html.escape(name), html.escape(folder))


def entered(tree, item, ROLE):
    """The pointer on a row: a file's preview tooltip, made the first time."""
    if item is None or item.data(0, ROLE + 3):
        return
    path = item.data(0, ROLE)
    if not path or item.data(0, ROLE + 1) == "folder" or not os.path.isfile(path):
        return
    item.setToolTip(0, tooltip(path))
    item.setData(0, ROLE + 3, True)


# --------------------------------------------------------------------------- the Open in FreeCAD rows
def fill_open(TP, tree):
    """Open in FreeCAD made again: each document, its referenced documents under it."""
    ROLE = TP.ROLE
    top = None
    for i in range(tree.topLevelItemCount()):
        if tree.topLevelItem(i).text(0) == OPEN_ROW:
            top = tree.topLevelItem(i)
            break
    if top is None:
        return None
    was = {top.child(i).data(0, ROLE + 2) for i in range(top.childCount()) if top.child(i).isExpanded()}
    top.takeChildren()
    fam = TP.icons.family("PART")
    for doc, refs in open_rows(TP.explorer_option("Hidden referenced documents", True)):
        item = tree._node(top, doc.Label, doc.FileName or None, False, fam)
        item.setData(0, ROLE + 2, doc.Name)
        for r in refs:
            sub = tree._node(item, r.Label + ("" if has_window(r) else " (hidden)"), r.FileName or None, False, fam)
            sub.setData(0, ROLE + 2, r.Name)
        if doc.Name in was:
            item.setExpanded(True)
    top.setExpanded(True)
    return top


def refresh_all(TP):
    for ref in list(_TREES):
        tree = ref()
        if tree is None or not TP.alive(tree):
            _TREES.remove(ref)
            continue
        try:
            fill_open(TP, tree)
        except Exception as error:
            _fw_log("taskexplorer refresh", error)


class _Watcher(object):
    """Documents opened, closed, renamed or saved: Open in FreeCAD again (once, after the event)."""

    def __init__(self, TP):
        self.TP = TP
        self.pending = False

    def _soon(self, *_args):
        if self.pending or not enabled():
            return
        self.pending = True
        from PySide import QtCore

        def run():
            self.pending = False
            refresh_all(self.TP)
        QtCore.QTimer.singleShot(150, run)

    slotCreatedDocument = slotDeletedDocument = slotRelabelDocument = slotFinishSaveDocument = _soon
    slotActivateDocument = _soon


def watch(TP):
    if _OBSERVER:
        return
    w = _Watcher(TP)
    App.addDocumentObserver(w)
    _OBSERVER.append(w)


# --------------------------------------------------------------------------- into taskpane
def install(TP):
    E = TP.Explorer
    if getattr(E, "_fw_refs", False):
        return
    init0, refresh0 = E.__init__, E.refresh

    def __init__(self, parent=None, _init0=init0):
        _init0(self, parent)
        if not enabled():
            return
        try:
            _TREES.append(weakref.ref(self))
            self.setMouseTracking(True)
            self.itemEntered.connect(lambda item, _col=0: entered(self, item, TP.ROLE))
            watch(TP)
            fill_open(TP, self)
        except Exception as error:
            _fw_log("taskexplorer init", error)

    def refresh(self, _refresh0=refresh0):
        out = _refresh0(self)
        if enabled():
            try:
                fill_open(TP, self)
            except Exception as error:
                _fw_log("taskexplorer fill", error)
        return out
    open0 = E._open

    def _open(self, item, column=0, _open0=open0):
        if enabled() and item is not None:
            name = item.data(0, TP.ROLE + 2)
            doc = App.listDocuments().get(name) if name else None
            if doc is not None and not has_window(doc):
                try:
                    return show_hidden_doc(doc)
                except Exception as error:
                    _fw_log("taskexplorer open hidden", error)
        return _open0(self, item, column)
    E.__init__, E.refresh, E._open = __init__, refresh, _open
    E._fw_refs = True


def show_hidden_doc(doc):
    """A hidden referenced document opened in a window of its own (as a double-click on it does in SolidWorks)."""
    import FreeCADGui as Gui
    g = Gui.getDocument(doc.Name)
    if g is None:
        return False
    g.createView("Gui::View3DInventor")
    App.setActiveDocument(doc.Name)
    return True
