# SPDX-License-Identifier: LGPL-2.1-or-later
"""A file that is opened and not edited closes without "Save changes?".

Parts of the style bring an opened file up to date as it opens: SolidWorks' default names
(naming), the Solid Bodies folder (multibody). Those writes mark the document modified, so
closing a file nobody touched asked to save it (2026-10-27, the reference plate on every start).
Only clear a startup mark while the file and model remain unchanged. A propagated change
or a transaction still in progress may have no new Undo step.
Mod/FreeWorks KeepOpenedFilesClean false turns this off.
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

from . import viewpixel
import contextlib
import os

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

from . import paths

PARAM = "KeepOpenedFilesClean"
SETTLE_MS = (400, 1500, 4000, 8000, 15000)   # the updates run from timers after the file opens,
                                             # later ones while FreeCAD is still starting up
RETRIES = 25                    # x 200 ms: waits for the opened file's view document


def metadata_stamp(doc):
    """Copy document properties that can change without an object or Undo event."""
    try:
        return (doc.Comment, dict(doc.Meta))
    except Exception as error:
        _fw_log("cleanopen.py:metadata", error)
        return None  # Unreadable data must never qualify for a delayed reset.


def _references(dim):
    return [(view.Name, tuple(names)) for view, names in dim.References2D]


def enabled():
    return paths.params().GetBool(PARAM, True)


@contextlib.contextmanager
def unchanged(doc):
    """FreeWorks sets something in doc for itself: a file that was not edited still counts as not edited, also while it
    settles after opening. Gives a list: with anything in it at the end, the file has changed after all."""
    changed = []
    back = _as_they_are([doc.Name])
    try:
        yield changed
    finally:
        if not changed:
            back()


@contextlib.contextmanager
def none_changed():
    """The same for every open document: what shows in one changes the assemblies that link to it as well."""
    back = _as_they_are(list(App.listDocuments()))
    try:
        yield
    finally:
        back()


def _as_they_are(names):
    """What puts back that these documents count as not edited, for the ones that do so now. The main window is searched
    and the documents are listed once, not once for each document: an assembly can have hundreds of files."""
    keepers = Gui.getMainWindow().findChildren(CleanOpen)
    clean = [n for n in names if _gui(n) is not None and not _gui(n).Modified]
    kept = [(k, n, k.watch[n]) for k in keepers for n in names if k.watch.get(n)]
    untouched = [(k, n) for k in keepers for n in names if n not in k.edited]

    def back():
        there = App.listDocuments()
        for n in clean:
            if n in there and _gui(n).Modified:
                _gui(n).Modified = False
        for keeper, n, baseline in kept:
            if n in there and n in keeper.watch:
                keeper.watch[n] = baseline
        for keeper, n in untouched:
            if n in there:
                keeper.edited.discard(n)
    return back


def as_saved(doc):
    """FreeCAD finds the faces of a part with an assembly cut only a moment after the file is open, and calls the file
    changed for it. It is not, when nothing else has changed since and the parts are the ones it was saved with."""
    gui = _gui(doc.Name)
    if gui is None or not gui.Modified or not doc.FileName or not enabled() or _recovering():
        return
    keeper = next(iter(Gui.getMainWindow().findChildren(CleanOpen)), None)
    if keeper is None or doc.Name in keeper.edited or doc.Name in keeper.made:
        return
    try:
        touched = [o for o in doc.Objects if "Touched" in o.State and o.TypeId != "App::Link"]
        if not touched or not all(_stands_on_cut(o) for o in touched):
            return
        from . import saveas
        stamps = saveas._link_stamps(doc.FileName)
        there = {os.path.normcase(os.path.abspath(d.FileName)): d.LastModifiedDate
                 for d in App.listDocuments().values() if d.FileName}
        home = os.path.dirname(doc.FileName)
        if all(there.get(os.path.normcase(os.path.abspath(os.path.join(home, file)))) == stamp
               for file, stamp in stamps.items()):
            gui.Modified = False
    except Exception as error:
        _fw_log("cleanopen.py:as_saved", error)


def _stands_on_cut(obj):
    """A mate or sketch on a component with an assembly cut."""
    from . import asmfeature
    links = [getattr(obj, "Reference1", None), getattr(obj, "Reference2", None)]
    for on, names in filter(None, links + list(getattr(obj, "AttachmentSupport", None) or [])):
        if on is not None and on.TypeId != "App::Link":         # the assembly: the component comes first in the name
            on = obj.Document.getObject(names[0].split(".")[0]) if names else None
        if asmfeature.is_body(getattr(on, "LinkedObject", None)):
            return True
    return False


def include_referenced():
    """Options > General > Include documents opened from other documents (in the recent list)."""
    try:
        from . import optionspages
        return bool(optionspages.stored("General", "Include documents opened from other documents", False))
    except Exception:
        return False


def recent_add(path):
    """Puts path first in FreeCAD's recent files (what File > Open Recent and Std_RecentFiles show)."""
    if not path:
        return False
    p = App.ParamGet("User parameter:BaseApp/Preferences/RecentFiles")
    most = p.GetInt("RecentFiles", 12) or 12
    files = []
    for i in range(most):
        fn = p.GetString("MRU%d" % i, "")
        if fn and fn not in files:
            files.append(fn)
    norm = lambda s: s.replace("\\", "/").lower()
    files = [path] + [fn for fn in files if norm(fn) != norm(path)]
    for i, fn in enumerate(files[:most]):
        p.SetString("MRU%d" % i, fn)
    # File > Open Recent keeps its own copy of the list, read at start-up, and writes that copy back at exit
    # (so a file added here was missing from the menu and lost at exit). FreeCAD re-reads the list when the
    # RecentFiles count changes: change it and put it back.
    try:
        p.SetInt("RecentFiles", most + 1)
        p.SetInt("RecentFiles", most)
    except Exception as error:
        App.Console.PrintLog("FreeCAD: recent files menu not refreshed: %s\n" % error)
    return True


def _referenced_elsewhere(doc):
    """True when another open document links to this one (it was opened as a reference)."""
    for other in App.listDocuments().values():
        if other.Name == doc.Name:
            continue
        for obj in other.Objects:
            try:
                for dep in obj.OutList:
                    if dep.Document.Name == doc.Name:
                        return True
            except Exception:
                continue
    return False


def _gui(name):
    try:
        return Gui.getDocument(name)
    except Exception:
        return None


def _defer_last_view_actions(closing):
    """Let the detached last view finish its queued destruction before action updates."""
    # FreeCAD 26.3 schedules the MDI window for deleteLater. Its active
    # view can still be non-null after the last camera has been detached.
    # An action check already due at that point can ask it for the camera.
    try:
        if QtCore.QCoreApplication.closingDown():
            return False
        active = App.ActiveDocument
        if active is not None and active is not closing:
            return False
        if any(d is not closing for d in App.listDocuments().values()):
            return False
        window = Gui.getMainWindow()
        if window is None:
            return False
        timer = window.findChild(QtCore.QTimer, "activityTimer")
        if (timer is None or timer.parent() is not window or not timer.isActive()
                or timer.isSingleShot() or timer.interval() != 150
                or timer.thread() != QtCore.QThread.currentThread()):
            return False
        # Continue the existing refresh on its usual interval. Never
        # disable commands or pump events inside a document observer.
        timer.start()
        return True
    except Exception as error:
        _fw_log("cleanopen.py:last view actions", error)
        return False


def _date(doc):
    try:
        return os.stat(doc.FileName).st_mtime_ns
    except OSError:
        return None


class _Observer:
    def __init__(self, owner):
        self.owner = owner
        self._saving = {}
        self._fresh = {}
        self._loaded = {}       # assemblies FreeCAD marks as changed only because a part of theirs is loaded
        self._unsaved = None    # while a file is opened: the documents that had unsaved changes before
        self._due = {}          # the same: {assembly without changes: its objects that were due for a rebuild before}
        self._touched = {}      # {assembly in _loaded: the links that were not, and are now}
        self._files = {}        # {document: its file's date when it was read or saved}

    def slotStartSaveDocument(self, doc, path):
        # The Python App writer can leave the GUI asterisk on a new
        # assembly. Observe its actual write instead of guessing on a timer.
        name = doc.Name
        previous = self._saving.pop(name, None)
        if previous or self._fresh.pop(name, None) is not doc:
            return
        if (not path or path != doc.FileName or name in self.owner.seen
                or name in self.owner.made or not enabled() or doc.UndoCount
                or getattr(doc, "SWTempDrawing", "")
                or getattr(doc, "Restoring", False) or getattr(doc, "Partial", False)
                or getattr(doc, "HasPendingTransaction", False)):
            return
        from . import scratchdoc, saveas
        gui = _gui(name)
        if (gui is None or not gui.Modified or not saveas._is_assembly(doc)
                or scratchdoc.pending_save(doc)):
            return
        stamp = metadata_stamp(doc)
        if stamp is not None:
            self._saving[name] = (doc, path, stamp)

    def slotFinishSaveDocument(self, doc, path):
        if self._unsaved:
            self._unsaved.pop(doc.Name, None)
        self._files[doc.Name] = _date(doc)
        # Any object, property or transaction change has revoked the ticket.
        record = self._saving.pop(doc.Name, None)
        if not record or record[0] is not doc or record[1] != path:
            return
        from . import scratchdoc, saveas
        if (not self.owner._current(doc.Name, doc) or not enabled() or doc.UndoCount
                or getattr(doc, "HasPendingTransaction", False) or getattr(doc, "Restoring", False)
                or getattr(doc, "Recomputing", False) or doc.FileName != path
                or not saveas._bound_to_file(doc, path) or scratchdoc.pending_save(doc)
                or metadata_stamp(doc) != record[2]):
            return
        gui = _gui(doc.Name)
        if gui is not None:
            gui.Modified = False
            saveas._opened_clean(doc)

    def _changed(self, doc, *_):
        # Retain pending view fitting, but withdraw permission to clear Modified.
        watch = self.owner.watch
        if not watch and not self._saving:
            return
        try:
            name = doc.Name
            self._saving.pop(name, None)
            if watch.get(name) is not None and not getattr(doc, "Restoring", False):
                watch[name] = None
        except Exception:
            # A deleted object may no longer expose its document.
            self._saving.clear()
            for name in watch:
                watch[name] = None

    def slotChangedDocument(self, doc, *_):
        if doc.Name in self.owner.new and not App.isRestoring():
            self.owner.edited.add(doc.Name)
        self._changed(doc)

    slotRelabelDocument = slotOpenTransaction = _changed
    slotUndoDocument = slotRedoDocument = _changed

    def _part_loaded(self, obj):
        """A part that its assembly had loaded gets a window: FreeCAD loads the file in full, touches the links to it and
        marks the assembly as changed, though nobody edited it. True for such a touch, when the assembly was clean."""
        try:
            doc = obj.Document
            if not App.isRestoring() or getattr(doc, "Restoring", False) or not enabled():
                return False
            if self._loaded.get(doc.Name) is not doc:
                gui = _gui(doc.Name)
                if gui is None or gui.Modified:
                    return False
                self._loaded[doc.Name] = doc
                self._touched[doc.Name] = []
                self.owner._later(doc, 0, self._loaded.pop, None)       # never beyond the call that loads the part
            if obj.Name not in self._due.get(doc.Name, (obj.Name,)) and self._same_file(obj):
                self._touched[doc.Name].append(obj.Name)
            return True
        except Exception as error:
            _fw_log("cleanopen.py:part_loaded", error)
            return False

    def _same_file(self, link):
        """The part that the link shows was read from the same file before."""
        part = link.LinkedObject.Document
        return self._files.get(part.Name) == _date(part)

    def _note_unsaved(self):
        """A part that was changed while only its assembly showed it, and is then opened: FreeCAD loads it in full, keeps the
        changes and yet counts it as saved, so closing it lost them without a question. The first news of a file being
        opened comes before that."""
        self._unsaved, self._due = {}, {}
        try:
            for name, doc in App.listDocuments().items():
                gui = _gui(name)
                if gui is None or getattr(doc, "Restoring", False):
                    continue
                if gui.Modified:
                    self._unsaved[name] = doc
                else:
                    self._due[name] = {o.Name for o in doc.Objects if "Touched" in o.State}
        except Exception as error:
            _fw_log("cleanopen.py:note_unsaved", error)
        QtCore.QTimer.singleShot(0, self._forget_unsaved)       # never beyond the call that opens the file

    def _forget_unsaved(self):
        self._unsaved, self._due = None, {}

    def _still_unsaved(self, doc):
        if self._unsaved.pop(doc.Name, None) is doc and App.isRestoring():
            gui = _gui(doc.Name)
            if gui is not None and not gui.Modified:
                gui.Modified = True

    def _part_shown(self):
        """FreeCAD marks the assembly after it has told of the touch, and then activates the part, in the same call."""
        loaded, self._loaded = self._loaded, {}
        if not App.isRestoring():
            return
        for name, doc in loaded.items():
            if self.owner._current(name, doc) and _gui(name) is not None and _gui(name).Modified:
                _gui(name).Modified = False
            # nothing in it is due for a rebuild because of that: the next one solved all mates again, and marked it then
            for link in self._touched.pop(name, ()):
                obj = doc.getObject(link)
                if obj is not None:
                    obj.purgeTouched()

    def slotChangedObject(self, obj, *what):
        if self._unsaved is None and App.isRestoring():
            self._note_unsaved()
        if what and what[0] == "_LinkTouched" and self._part_loaded(obj):
            return
        if self._loaded:
            try:
                self._loaded.pop(obj.Document.Name, None)       # something else changes in it as well
            except Exception:
                self._loaded.clear()        # a deleted object may no longer have its document
        if self.owner.new:
            self.while_opening(obj)
        if not self.owner.watch and not self._saving:
            return
        try:
            if what and self.owner.drawn_again(obj, what[0]):
                return
            doc = obj.Document
        except Exception:
            doc = None
        self._changed(doc)

    slotCreatedObject = slotDeletedObject = slotChangedObject

    def slotFinishRestoreDocument(self, doc):
        self.owner.opened(doc)
        self.owner._document_ui.changed()

    def slotActivateDocument(self, doc):
        if self._unsaved:
            self._still_unsaved(doc)
        if self._loaded:
            self._part_shown()
        for name, other in App.listDocuments().items():         # (FreeCAD tells nothing of the parts it reads for an assembly)
            try:
                if name not in self._files and other.FileName:
                    self._files[name] = _date(other)
            except ReferenceError:
                pass            # a file that is just being closed is still in FreeCAD's list
        self.owner.activated(doc.Name)
        self.owner._document_ui.changed()
        # FreeCAD 1.1 may make the file the active one before it has finished opening
        if doc.FileName:
            self.owner.opened(doc)

    def while_opening(self, obj):
        """FreeCAD reports nothing while it loads a file, so this is a change to one that is open."""
        try:
            doc = obj.Document
            if doc.Name in self.owner.new and not App.isRestoring():
                self.owner.edited.add(doc.Name)
        except Exception as error:
            _fw_log("cleanopen.py:while_opening", error)

    def slotCreatedDocument(self, doc):
        if not doc.FileName and not getattr(doc, "Restoring", False):
            self._fresh[doc.Name] = doc
        # FreeCAD names an opened file only after it creates the document, in the same call: a
        # document still unnamed once events run again was made in this session (New, or a part
        # an assembly build makes and saves), not opened, so it needs no fit and no clean-up
        self.owner.new.add(doc.Name)
        self.owner._later(doc, 0, self.owner.created_here)
        self.owner._document_ui.changed()

    def slotDeletedDocument(self, doc):
        _defer_last_view_actions(doc)
        self._fresh.pop(doc.Name, None)
        self._saving.pop(doc.Name, None)
        self._files.pop(doc.Name, None)
        self.owner.closed(doc.Name)
        self.owner._document_ui.changed()


def model_box(doc):
    """The bounding box of what is shown, or None."""
    box = None
    for obj in doc.Objects:
        try:
            if not obj.isDerivedFrom("Part::Feature"):
                continue
            if obj.ViewObject is None or not obj.ViewObject.isVisible() or obj.isDerivedFrom("Part::Part2DObject"):
                continue
            shape = obj.Shape
            if shape.isNull() or not shape.Faces:
                continue
            b = shape.BoundBox
            if not b.isValid():
                continue
            box = b if box is None else box.united(b)
        except Exception:
            continue
    return box


def off_screen(view, box):
    """True when none of the box's corners lands inside the view, or the model is a speck."""
    try:
        w, h = view.getSize()
    except Exception:
        return False
    xs, ys, inside = [], [], 0
    for cx in (box.XMin, box.XMax):
        for cy in (box.YMin, box.YMax):
            for cz in (box.ZMin, box.ZMax):
                try:
                    px, py = viewpixel.on_screen(view, App.Vector(cx, cy, cz))
                except Exception:
                    return False
                xs.append(px); ys.append(py)
                if 0 <= px <= w and 0 <= py <= h:
                    inside += 1
    if inside == 0:
        return True
    extent = max(max(xs) - min(xs), max(ys) - min(ys))
    return extent < 0.02 * max(w, h, 1)


def view_alive(view):
    """rcmenus pkg270: True while view is a live, shown 3D view. A fit that waited on a timer (a turn, a
    viewport layout, a file settling) checks this first: a long chain of clicks can close or replace the
    view in the meantime, and fitAll on such a view crashed FreeCAD (bench sweep, assembly)."""
    try:
        if view is None or not hasattr(view, "fitAll"):
            return False
        w = view.graphicsView()
        if w is None:
            return False
        try:
            import shiboken6
            if not shiboken6.isValid(w):
                return False
        except ImportError:
            pass
        return w.isVisible() and w.width() > 1 and w.height() > 1
    except Exception:
        return False


def _in_front(gui):
    """True when gui is the document the user is looking at. A file opened in the background (a
    part an assembly loads, a referenced document) is fitted only when it is brought to the front:
    fitting every component of a 300-part assembly as it loaded cost 3.9 s (pkg179 profile)."""
    try:
        active = Gui.ActiveDocument
        return active is not None and active.Document.Name == gui.Document.Name
    except Exception:
        return True


def _fit_at_once(view):
    """Zoom to Fit without FreeCAD's animation. The animation runs events for 0.2 s, and a document that closes
    meanwhile takes the camera along: FreeCAD 26.3 then writes to the freed camera and crashes. This fit is started
    by a timer after a file opens, so a macro that closes or opens files can hit it."""
    animated = view.isAnimationEnabled()
    if animated:
        view.setAnimationEnabled(False)
    try:
        viewpixel.fit(view)
    finally:
        if animated:
            view.setAnimationEnabled(True)


def fit_if_off_screen(gui):
    """SolidWorks shows the whole model when a file opens; a FreeCAD file saved without its camera
    (no GuiDocument) opens looking at nothing (E15-01), so that one gets Zoom to Fit."""
    global _fitting
    if _fitting or _recomputing():
        return None             # inside another fit or a rebuild: tried again later (settle)
    _fitting = True
    try:
        doc = gui.Document
        from . import sheetfit
        sheet = sheetfit.opened(gui)
        if sheet is not None:
            return sheet
        box = model_box(doc)
        view = gui.ActiveView
        if box is None or view is None or not hasattr(view, "getPointOnScreen"):
            return False
        if not view_alive(view):
            return False
        if off_screen(view, box):
            _fit_at_once(view)
            return True
    except Exception as error:
        App.Console.PrintLog("FreeCAD: fit after open: %s\n" % error)
    finally:
        _fitting = False
    return False


_fitting = False        # a fit is running: fitAll runs events, which can start another settle


def _recomputing():
    """A document is being rebuilt now (a fit then would draw a half-built model)."""
    try:
        from . import asmgen
        return bool(asmgen._busy)
    except Exception:
        return False


def _recovering():
    """FreeCAD's Document Recovery box is open after a crash. It opens a file, and marks it as changed only after that:
    it holds work that the file on disk has not got. Counted as opened clean, it lost the mark, and Close did not ask."""
    box = Gui.getMainWindow().findChild(QtWidgets.QDialog, "Gui__Dialog__DocumentRecovery")
    return box is not None and box.isVisible()


class CleanOpen(QtCore.QObject):
    def __init__(self, shell):
        super().__init__(shell.window)
        self.seen = set()
        self.fitted = set()        # document names whose view was checked after opening
        self.made = set()          # documents made in this session (not opened from a file)
        self.pending = set()       # opened in the background: fitted when first brought to the front
        self.watch = {}            # (opening Undo count, metadata), or None for view fitting only
        self.references = {}       # {document: {dimension: what it measured in the file}}
        self.new = set()           # documents that opened a moment ago
        self.edited = set()        # those of them where something changed since they were loaded
        from . import nodocstate
        self._document_ui = nodocstate.Updates(shell, self)
        self.observer = _Observer(self)
        App.addDocumentObserver(self.observer)
        from . import restorehook       # the one working "file opened" signal (FreeCAD 1.1 sends none)
        # Keep the exact bound method. restorehook unregisters by identity.
        self._restored = restorehook.on_restored(self.opened)
        # a file opened while FreeCAD starts (a start-up macro, a file given to FreeCAD) is
        # open before this exists
        for doc in App.listDocuments().values():
            if doc.FileName:
                self.opened(doc)

    def _current(self, name, doc):
        if self.observer is None:
            return False
        try:
            return App.getDocument(name) is doc
        except Exception:
            return False  # closed while waiting for the GUI

    def _later(self, doc, delay, callback, *args):
        # Reopening the same file can reuse its internal name immediately.
        # An old timer must never fit it, clear Modified, or end its watch.
        name = doc.Name

        def run():
            if self._current(name, doc):
                callback(name, *args)

        QtCore.QTimer.singleShot(delay, run)

    def created_here(self, name):
        if self.observer is not None:
            self.observer._fresh.pop(name, None)
        doc = App.listDocuments().get(name)
        if doc is not None and not doc.FileName and name not in self.seen:
            self.made.add(name)
            self.new.discard(name)

    def opened(self, doc, tries=0):
        name = doc.Name
        if self.observer is None or name in self.seen or name in self.made or not enabled():
            return
        gui = _gui(name)
        if gui is None:
            if tries < RETRIES:
                self._later(doc, 200, self._retry, tries + 1)
            return
        self.seen.add(name)
        from . import scratchdoc
        if scratchdoc.pending_save(doc):
            return
        if include_referenced() and doc.FileName:
            self._later(doc, 400, self._recent)
        rescued = _recovering()
        if rescued:
            self.edited.add(name)       # as_saved must not clear it later either
        as_saved(doc)
        protected = (gui.Modified or getattr(doc, "HasPendingTransaction", False) or getattr(doc, "Partial", False)
                     or rescued)
        stamp = None if protected else metadata_stamp(doc)
        self.watch[name] = None if stamp is None else (doc.UndoCount, stamp)
        self.references[name] = {d.Name: _references(d) for d in doc.findObjects("TechDraw::DrawViewDimension")}
        if stamp is not None and not getattr(doc, "Restoring", False):
            # Record a clean restored owner before any cosmetic notifications.
            from . import saveas
            saveas._opened_clean(doc)
        for delay in SETTLE_MS:
            self._later(doc, delay, self.settle, doc.FileName)
        self._later(doc, SETTLE_MS[-1] + 50, self.watch.pop, None)
        self._later(doc, SETTLE_MS[-1] + 50, self.new.discard)

    def drawn_again(self, obj, prop):
        """True when TechDraw wrote prop by itself: when the view of a dimension is drawn it puts the shapes and the
        references it already had in again."""
        if prop not in ("SavedGeometry", "BoxCorners", "References2D") or not obj.isDerivedFrom("TechDraw::DrawViewDimension"):
            return False
        return prop != "References2D" or self.references.get(obj.Document.Name, {}).get(obj.Name) == _references(obj)

    def activated(self, name):
        """A file opened in the background gets its one fit when it first comes to the front."""
        if name not in self.pending:
            return
        self.pending.discard(name)

        def later(name):
            gui = _gui(name)
            if gui is None or name in self.fitted or not _in_front(gui):
                return
            self.fitted.add(name)
            fit_if_off_screen(gui)
        doc = App.listDocuments().get(name)
        if doc is not None:
            self._later(doc, 0, later)

    def _recent(self, name):
        doc = App.listDocuments().get(name)
        if doc is not None and doc.FileName and _referenced_elsewhere(doc):
            recent_add(doc.FileName)

    def _retry(self, name, tries):
        doc = App.listDocuments().get(name)
        if doc is not None:
            self.opened(doc, tries)

    def closed(self, name):
        self.seen.discard(name)        # the same file opened again is watched again
        self.made.discard(name)
        self.fitted.discard(name)
        self.pending.discard(name)
        self.watch.pop(name, None)
        self.references.pop(name, None)
        self.edited.discard(name)
        self.new.discard(name)

    def settle(self, name, opened_file=None):
        doc = App.listDocuments().get(name)
        gui = _gui(name)
        if doc is None or gui is None or name not in self.watch:
            return
        if name not in self.fitted:
            if _in_front(gui):
                result = fit_if_off_screen(gui)
                # fitAll may process close, reopen or disable events.
                if not self._current(name, doc) or name not in self.watch:
                    return
                if result is None:
                    self.pending.add(name)          # busy: fitted when next brought to the front
                else:
                    self.fitted.add(name)
                    self.pending.discard(name)
            else:
                self.pending.add(name)
        if not doc.FileName:
            self.watch.pop(name, None)     # a new document (a file's name is set once it has opened)
            return
        if name not in self.watch:         # fitting the view let the document close or settle
            return
        from . import scratchdoc
        if scratchdoc.pending_save(doc):
            self.watch.pop(name, None)
            return
        baseline = self.watch[name]
        if (baseline is None or doc.UndoCount != baseline[0]
                or (opened_file is not None and opened_file != doc.FileName)
                or getattr(doc, "HasPendingTransaction", False) or getattr(doc, "Partial", False)
                or not enabled()):
            self.watch.pop(name, None)
            return
        if getattr(doc, "Restoring", False) or getattr(doc, "Recomputing", False):
            return
        if gui.Modified:
            if metadata_stamp(doc) != baseline[1]:
                self.watch.pop(name, None)
                return
            try:
                gui.Modified = False
            except Exception as error:
                App.Console.PrintLog("FreeCAD: %s left modified: %s\n" % (name, error))

    def remove(self):
        if self.observer is None:
            return
        from . import restorehook
        observer, self.observer = self.observer, None
        self._document_ui.remove()
        restorehook.remove(self._restored)
        self._restored = None
        try:
            App.removeDocumentObserver(observer)
        except Exception as _fw_err:
            _fw_log("cleanopen.py:308", _fw_err)
        self.watch.clear()
        self.pending.clear()
