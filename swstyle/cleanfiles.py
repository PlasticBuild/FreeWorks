# SPDX-License-Identifier: LGPL-2.1-or-later
"""Saved parts open clean in FreeCAD without FreeWorks.

A Python feature stores its class (swstyle.multibody.SolidBodyRow, swstyle.simplefeature...) in
the file, and FreeCAD without the add-on then reports "blocked import of module swstyle..." for
each one. So while a document saves, every FreeWorks class is taken off its object and written
as plain text instead (FreeWorksClass / FreeWorksView properties); right after the save, and when
FreeWorks opens the file again, the classes go back on. Without FreeWorks the file opens with no
warnings: the saved shapes show and the objects simply do not rebuild.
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

import contextlib
import importlib
import json

import FreeCAD as App

try:
    import FreeCADGui as Gui
except ImportError:
    Gui = None

PREFIX = "swstyle."
APP_PROP, VIEW_PROP = "FreeWorksClass", "FreeWorksView"


def _ours(proxy):
    return proxy is not None and type(proxy).__module__.startswith(PREFIX)


def _state(proxy):
    for name in ("dumps", "__getstate__"):
        method = getattr(proxy, name, None)
        if callable(method):
            try:
                return method()
            except Exception:
                return None
    return None


def _text(proxy):
    cls = type(proxy)
    try:
        state = json.dumps(_state(proxy))
    except Exception:
        state = "null"
    return "%s:%s|%s" % (cls.__module__, cls.__name__, state)


def _instance(text):
    head, _, state = text.partition("|")
    module, _, name = head.partition(":")
    if not module.startswith(PREFIX):
        return None
    cls = getattr(importlib.import_module(module), name)
    proxy = cls.__new__(cls)
    try:
        value = json.loads(state) if state else None
    except Exception:
        value = None
    for method in ("loads", "__setstate__"):
        fn = getattr(proxy, method, None)
        if callable(fn) and value is not None:
            try:
                fn(value)
            except Exception as _fw_err:
                _fw_log("cleanfiles.py:78", _fw_err)
            break
    return proxy


def _mark(obj, prop, text):
    if prop not in obj.PropertiesList:
        obj.addProperty("App::PropertyString", prop, "FreeCAD", "FreeCAD class, put back on open")
        obj.setEditorMode(prop, 2)
    if getattr(obj, prop) != text:
        _swap(obj, prop, text)


_swapped = None  # (object, property, value) while the save itself writes it


def _swap(obj, prop, value):
    global _swapped
    previous = _swapped
    _swapped = (obj, prop, value)
    try:
        setattr(obj, prop, value)
    finally:
        _swapped = previous


def swapping(obj, prop):
    """This change is the save taking a class off or putting it back, not an edit made during the save."""
    if prop == "_LinkTouched":
        return _quiet[0] > 0    # a component of an object that is written without its class (the part of a cut)
    current = _swapped
    return (current is not None and current[0] is obj and current[1] == prop
            and getattr(obj, prop) == current[2])


_held = {}       # document name -> [(object, app proxy or None, view proxy or None)]
_quiet = [0]     # strip() or put_back() runs: FreeCAD touches the links to each object that changes


def _still(doc):
    """The links that wait for no rebuild, in doc and in the open assemblies that use it, and the star of those."""
    users = [d for d in App.listDocuments().values() if d is not doc and doc in d.getDependentDocuments(False)]
    links = [o for d in [doc] + users for o in d.Objects
             if o.hasExtension("App::LinkBaseExtension") and "Touched" not in o.State]
    return links, [(d, _modified(d)) for d in users]


def _as_before(still):
    links, stars = still
    for link in links:
        link.purgeTouched()
    for d, was in stars:
        _keep_modified(d, was)


def strip(doc):
    """Takes the FreeWorks classes off every object, for the save. An assembly with a cut in it showed its component
    as changed after each save, and the save warned about edits: the component is a link to the cut part."""
    still = _still(doc)
    _quiet[0] += 1
    try:
        _strip(doc)
    finally:
        _quiet[0] -= 1
        _as_before(still)


def _strip(doc):
    held = []
    for obj in doc.Objects:
        proxy = getattr(obj, "Proxy", None) if "Proxy" in obj.PropertiesList else None
        vobj = getattr(obj, "ViewObject", None) if App.GuiUp else None
        vproxy = getattr(vobj, "Proxy", None) if vobj is not None and "Proxy" in vobj.PropertiesList else None
        app = _ours(proxy)
        view = _ours(vproxy)
        if not app and not view:
            continue
        touched = "Touched" in obj.State
        try:
            if app:
                _mark(obj, APP_PROP, _text(proxy))
            if view:
                _mark(obj, VIEW_PROP, _text(vproxy))
            if app:
                _swap(obj, "Proxy", None)
            if view:
                vobj.Proxy = None
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: %s keeps its class in the file (%s)\n" % (obj.Label, error))
        if not touched:
            obj.purgeTouched()
        held.append((obj, proxy if app else None, vproxy if view else None))
    _held[doc.Name] = held
    _note_hidden(doc)


HIDDEN_KEY = "FreeWorksHidden"
SHOWN_KEY = "FreeWorksShown"


def _note_hidden(doc):
    """restorefix-1126: FreeCAD shows a class-less Python feature again when a file opens, so the FreeWorks objects the user hid
    are listed in the document Meta for the save and hidden again by the open."""
    try:
        hidden = [o.Name for o in doc.Objects
                  if getattr(o, "ViewObject", None) is not None and (APP_PROP in o.PropertiesList or VIEW_PROP in o.PropertiesList)
                  and not o.ViewObject.Visibility]
        shown = {"shown": [o.Name for b in _bodies(doc, hidden) for o in _solid_steps(b) if o.ViewObject.Visibility],
                 "of": [o.Name for o in doc.Objects if o.isDerivedFrom("PartDesign::Feature")]}
        meta = dict(doc.Meta or {})
        was = dict(meta)
        for key, value in ((HIDDEN_KEY, hidden), (SHOWN_KEY, shown if hidden else None)):
            if value:
                meta[key] = json.dumps(value)
            else:
                meta.pop(key, None)
        if meta != was:
            doc.Meta = meta
    except Exception as _fw_err:
        _fw_log("cleanfiles.py:hidden", _fw_err)


def _solid_steps(body):
    return [o for o in body.Group if o.isDerivedFrom("PartDesign::Feature") and getattr(o, "ViewObject", None) is not None]


def _bodies(doc, names):
    """The bodies that hold one of these solid features."""
    names = set(names)
    return [b for b in doc.Objects if b.TypeId == "PartDesign::Body" and any(o.Name in names for o in _solid_steps(b))]


def _shown_of(doc):
    """(the solid features that showed when the file was saved, all its solid features), or (None, None) when that is not
    known. Files from before SHOWN_KEY: read from the file itself."""
    try:
        meta = doc.Meta or {}
        if SHOWN_KEY in meta:
            note = json.loads(meta[SHOWN_KEY])
            return note["shown"], note["of"]
        import re
        import zipfile
        with zipfile.ZipFile(doc.FileName) as z:
            rows = z.read("GuiDocument.xml").decode("utf-8", "replace").split('<ViewProvider name="')[1:]
        shown, steps = [], []
        for row in rows:
            name = row.split('"', 1)[0]
            obj = doc.getObject(name)
            if obj is None or obj.isDerivedFrom("PartDesign::Feature"):     # None: deleted since
                steps.append(name)
                if re.search(r'<Property name="Visibility"[^>]*>\s*<Bool value="true"/>', row):
                    shown.append(name)
        return shown, steps
    except Exception as _fw_err:
        _fw_log("cleanfiles.py:shown", _fw_err)
        return None, None


def _hidden_of(doc):
    try:
        return json.loads((doc.Meta or {}).get(HIDDEN_KEY, "[]"))
    except Exception:
        return []


_settled = set()     # names of the documents whose screen is the user's own by now
_opening = {}        # document name -> a mark of its own while the document is opening
_by_hand = {}        # document name -> what was shown or hidden since the file was read, and not by the open itself
_own = [0]           # the open is at work: what shows and hides now is its doing


class _Hand:
    """Looks on only while a file with hidden FreeWorks objects opens. FreeCAD shows them while it reads the file, never
    after that: from then on every other change is the user's, and _rehide leaves it alone. The object is asked, not its
    view: a view that is still being made has no object yet, and reading view.Object then ends FreeCAD."""

    def slotChangedObject(self, obj, prop):
        try:
            if prop != "Visibility" or _own[0] or any(d.Restoring or d.Recomputing for d in App.listDocuments().values()):
                return
            hand = _by_hand.get(obj.Document.Name)
            if hand is not None:
                hand.add(obj.Name)
        except Exception as _fw_err:
            _fw_log("cleanfiles.py:by hand", _fw_err)


_hand = _Hand()


def _look_on(name):
    if not _by_hand:
        App.addDocumentObserver(_hand)
    _by_hand[name] = set()


def _look_off(name):
    if _by_hand.pop(name, None) is not None and not _by_hand:
        App.removeDocumentObserver(_hand)


def _settle(name, doc):
    if App.listDocuments().get(name) is doc:
        _settled.add(name)
        _opening.pop(name, None)
        _look_off(name)


def _wait(name, doc, mark, left=10):
    """The open asks for the classes more than once. It is over after ten turns of 100 ms, each started by the
    one before: while a large part keeps the window busy they do not pass."""
    if _opening.get(name) is not mark or App.listDocuments().get(name) is not doc:
        return
    if not left:
        _settle(name, doc)
        return
    from PySide import QtCore
    QtCore.QTimer.singleShot(100, lambda: _wait(name, doc, mark, left - 1))


def _just_opened(doc, steps):
    """What a save wrote down is for the open of that file. restore() runs again at every later change of the
    part (multibody.later): the old notes then hid a feature added after the save, or left the screen empty
    when the last feature was deleted. steps: the solid features in the file."""
    name = doc.Name
    if name in _settled:
        return False
    first = name not in _opening
    if first:
        _opening[name] = mark = object()
        _wait(name, doc, mark)
    now = {o.Name for o in doc.Objects if o.isDerivedFrom("PartDesign::Feature")}
    if steps is not None and now != set(steps) or not first and (doc.UndoCount or doc.HasPendingTransaction):
        _settle(name, doc)
        return False
    return True


def _rehide(doc):
    names = _hidden_of(doc)
    if not names or doc.Name in _settled:
        return
    shown, of = _shown_of(doc)
    if not _just_opened(doc, of):
        return
    hand = _by_hand.get(doc.Name, ())
    _own[0] += 1
    try:
        gdoc = Gui.getDocument(doc.Name)
        was = gdoc.Modified
        for name in names:
            obj = doc.getObject(name)
            vo = getattr(obj, "ViewObject", None) if obj is not None else None
            if vo is not None and vo.Visibility and name not in hand and not getattr(obj, "SourceName", ""):
                vo.Visibility = False
        # FreeCAD shows one solid feature of a body at a time, and shows the class-less ones on its own: that hid the feature
        # that showed the part, and a part with a FreeWorks feature before its last one opened with nothing on the screen
        bodies = [b for b in _bodies(doc, names) if not any(o.Name in hand for o in _solid_steps(b))]
        if bodies and shown is not None:
            steps = [o for b in bodies for o in _solid_steps(b)]
            for want in (False, True):
                for o in steps:
                    if (o.Name in shown) is want and o.ViewObject.Visibility is not want:
                        o.ViewObject.Visibility = want
        # a row of the Surface Bodies folder can be out of date when the file is saved: its surface says what shows
        from . import surfacebodies
        surfacebodies.follow(doc)
        if gdoc.Modified != was:
            gdoc.Modified = was
    except Exception as _fw_err:
        _fw_log("cleanfiles.py:rehide", _fw_err)
    finally:
        _own[0] -= 1


def put_back(doc):
    """After the save: the same class objects go straight back on."""
    still = _still(doc)
    _quiet[0] += 1
    try:
        _put_back(doc)
    finally:
        _quiet[0] -= 1
        _as_before(still)


def _put_back(doc):
    for obj, proxy, vproxy in _held.pop(doc.Name, []):
        touched = "Touched" in obj.State
        try:
            if proxy is not None:
                _swap(obj, "Proxy", proxy)
            if vproxy is not None:
                obj.ViewObject.Proxy = vproxy
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: could not put back %s's class (%s)\n" % (obj.Label, error))
        if not touched:
            obj.purgeTouched()


def _no_edits():
    """What is made again in a file is no edit of it, nor of the assemblies that show it."""
    if not App.GuiUp:
        return contextlib.nullcontext()
    from . import cleanopen
    return cleanopen.none_changed()


_making = [0]    # restore() runs


def classes_back():
    """The classes are put back into a file after it was opened. What changes meanwhile is no edit."""
    return _making[0] > 0


def restore(doc):
    """A file FreeWorks saved: makes each object's class again from its plain-text note."""
    _making[0] += 1
    try:
        with _no_edits():
            _restore(doc)
    finally:
        _making[0] -= 1


def _restore(doc):
    opened = _modified(doc)     # no edit: a file only just opened asked to be saved on Close
    views = []
    for obj in doc.Objects:
        props = obj.PropertiesList
        if APP_PROP in props and obj.getPropertyByName(APP_PROP) and \
                "Proxy" in props and not _ours(getattr(obj, "Proxy", None)):
            unmade = "Touched" in obj.State
            try:
                proxy = _instance(obj.getPropertyByName(APP_PROP))
                if proxy is not None:
                    obj.Proxy = proxy
                    if hasattr(proxy, "onDocumentRestored"):
                        proxy.onDocumentRestored(obj)
                else:
                    _first_try(doc, obj)        # not a FreeWorks class: never waited for again
            except Exception as error:
                if _first_try(doc, obj):
                    App.Console.PrintWarning("FreeCAD: %s could not get its class back (%s)\n" % (obj.Label, error))
            if not (unmade and getattr(obj.Proxy, "SAVED_UNMADE", False)):
                obj.purgeTouched()
            if _ours(getattr(obj, "Proxy", None)) and _lost_pick(obj):
                # F11: a rebuild that ran before the class was back (restorehook reports the open 100 ms or
                # more later) made nothing and marked the feature Valid: a FreeWorks Fillet whose pick is lost
                # (?Edge10) lost its error mark. Rebuilt now with its class, it shows the error again.
                was = _modified(doc)
                try:
                    obj.recompute()
                except Exception as _fw_err:
                    _fw_log("cleanfiles.py:lost pick", _fw_err)
                _keep_modified(doc, was)
        if VIEW_PROP in props and obj.getPropertyByName(VIEW_PROP):
            views.append(obj)
    _keep_modified(doc, opened)
    if (views or _hidden_of(doc)) and App.GuiUp:
        from PySide import QtCore
        names = (doc.Name, [o.Name for o in views])     # now: the document can be gone when the timer fires
        QtCore.QTimer.singleShot(0, lambda: _restore_views(*names))


def _lost_pick(obj):
    """obj links to an element FreeCAD marks lost (?Edge10)."""
    try:
        # Fillet face sets use LinkSubListGlobal. Only test active fillet inputs here.
        if getattr(obj, "SWStyleKind", "") in ("FullRoundFillet", "FaceFillet"):
            from .simplefeature import lost_fillet_pick
            if lost_fillet_pick(obj):
                return True
        for prop in obj.PropertiesList:
            if obj.getTypeIdOfProperty(prop) not in ("App::PropertyLinkSub", "App::PropertyLinkSubList",
                                                     "App::PropertyLinkSubHidden", "App::PropertyXLinkSub",
                                                     "App::PropertyXLinkSubList"):
                continue
            value = getattr(obj, prop)
            items = [value] if isinstance(value, tuple) and len(value) == 2 and not isinstance(value[0], tuple) \
                else list(value or [])
            for item in items:
                try:
                    _target, subs = item
                except Exception:
                    continue
                subs = [subs] if isinstance(subs, str) else list(subs or [])
                if any("?" in str(x) for x in subs):
                    return True
    except Exception as _fw_err:
        _fw_log("cleanfiles.py:lost pick test", _fw_err)
    return False


_tried = {}         # (r2) document name -> names of objects whose class could not come back (tried once)
_plain = set()      # (r2) documents with no FreeWorks class notes: nothing to wait for (checked once)


def _first_try(doc, obj):
    names = _tried.setdefault(doc.Name, set())
    if obj.Name in names:
        return False
    names.add(obj.Name)
    return True


def _modified(doc):
    try:
        return Gui.getDocument(doc.Name).Modified if App.GuiUp and Gui is not None else None
    except Exception:
        return None


def _keep_modified(doc, was):
    """Rebuilds FreeWorks does by itself right after an open do not make the file "modified" (no save
    prompt on close for a file the user did not change), as _rehide."""
    if was is False:
        try:
            gdoc = Gui.getDocument(doc.Name)
            if gdoc.Modified:
                gdoc.Modified = False
        except Exception as _fw_err:
            _fw_log("cleanfiles.py:keep modified", _fw_err)


def _waits(obj):
    try:
        props = obj.PropertiesList
        return APP_PROP in props and "Proxy" in props and bool(obj.getPropertyByName(APP_PROP)) \
            and not _ours(getattr(obj, "Proxy", None))
    except Exception:
        return False


def _waiting(doc):
    """Some object of doc still waits for its FreeWorks class (noted in the file, not on it yet), and was not
    tried already. A document with no class notes is checked once, then skipped (large files pay nothing)."""
    if doc.Name in _plain:
        return False
    objs = doc.Objects
    if not any(APP_PROP in o.PropertiesList for o in objs):
        _plain.add(doc.Name)
        return False
    tried = _tried.get(doc.Name, ())
    return any(o.Name not in tried and _waits(o) for o in objs)


def _rebuild_again(name, doc):
    if App.listDocuments().get(name) is doc:
        was = _modified(doc)
        try:
            doc.recompute()
        except Exception as _fw_err:
            _fw_log("cleanfiles.py:rebuild again", _fw_err)
        _keep_modified(doc, was)


def restore_named(name):
    doc = App.listDocuments().get(name)
    if doc is not None:
        restore(doc)


def _restore_views(doc_name, names):
    doc = App.listDocuments().get(doc_name)
    if doc is None:
        return
    opened = _modified(doc)
    _own[0] += 1
    try:
        with _no_edits():
            _give_views(doc, names)
            _reclaim(doc_name, names)
            from . import fmtree
            fmtree._own_icons(doc)      # (restorehook called it before the classes were back)
    finally:
        _own[0] -= 1
    with _no_edits():
        _rehide(doc)
    _keep_modified(doc, opened)


def _give_views(doc, names):
    for name in names:
        obj = doc.getObject(name)
        vobj = getattr(obj, "ViewObject", None)
        if vobj is None or _ours(getattr(vobj, "Proxy", None)):
            continue
        try:
            proxy = _instance(obj.getPropertyByName(VIEW_PROP))
            if proxy is not None:
                try:
                    proxy.Object = obj      # claimChildren / getIcon read it before attach() runs (restorefix-1126)
                except Exception:
                    pass
                vobj.Proxy = proxy
                _attach(vobj, proxy)
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: %s's view could not get its class back (%s)\n" % (obj.Label, error))


def _attach(vobj, proxy):
    """A view whose class goes back on after the file opened: FreeCAD does not call attach() for it, so
    its display mode (made in attach) was missing and the saved one could not be set. The row then
    showed greyed as if hidden, and a folder knew no object to list rows for (look audit AD1:
    Solid Bodies gone, the body row loose at the bottom, Material grey)."""
    try:
        if vobj.DisplayMode:
            return              # attached already (a document FreeCAD itself restored with the class)
        attach = getattr(proxy, "attach", None)
        if callable(attach):
            attach(vobj)
        mode = None
        default = getattr(proxy, "getDefaultDisplayMode", None)
        if callable(default):
            mode = default()
        modes = vobj.listDisplayModes()
        if mode not in modes:
            mode = modes[0] if modes else None
        if mode:
            try:
                vobj.DisplayMode = mode
            except Exception:
                # the mode list was made while the view had no class: give it the class's modes
                vobj.DisplayMode = list(modes)
                vobj.DisplayMode = mode
    except Exception as _fw_err:
        _fw_log("cleanfiles.py:attach", _fw_err)


def _reclaim(doc_name, names):
    """The tree asked the folders for their rows before the classes were back: it is asked again (each
    such row shown afresh). The document stays as it was (unmodified after an open)."""
    try:
        gdoc = Gui.getDocument(doc_name)
        doc = App.getDocument(doc_name)
    except Exception:
        return
    was = gdoc.Modified
    for name in names:
        obj = doc.getObject(name)
        vobj = getattr(obj, "ViewObject", None)
        if vobj is None or not callable(getattr(getattr(vobj, "Proxy", None), "claimChildren", None)):
            continue
        try:
            shown = vobj.ShowInTree
            vobj.ShowInTree = not shown
            vobj.ShowInTree = shown
        except Exception as _fw_err:
            _fw_log("cleanfiles.py:reclaim", _fw_err)
    if gdoc.Modified != was:
        gdoc.Modified = was


class _Observer:
    def slotDeletedDocument(self, doc):
        _tried.pop(doc.Name, None)      # (r2) a later document of the same name starts clean
        _settled.discard(doc.Name)
        _opening.pop(doc.Name, None)
        _look_off(doc.Name)
        _plain.discard(doc.Name)

    def slotStartSaveDocument(self, doc, filename):
        _settle(doc.Name, doc)
        strip(doc)

    def slotFinishSaveDocument(self, doc, filename):
        put_back(doc)

    def slotRecomputedDocument(self, doc):
        # F11: a rebuild ran before the classes were back (restorehook reports an opened file 100 ms or
        # more later; the user can delete a hole before that, or FreeCAD rebuilds at once): each class-less
        # FreeWorks feature made nothing and read Valid, with a stale shape and a lost pick (?Edge10) not
        # shown. The classes go back now and those features are rebuilt with them.
        try:
            if doc.Restoring or not _waiting(doc):
                return
            names = [o.Name for o in doc.Objects if _waits(o)]
            was = _modified(doc)
            restore(doc)
            back = []
            for name in names:
                obj = doc.getObject(name)
                if obj is not None and _ours(getattr(obj, "Proxy", None)):
                    obj.touch()
                    back.append(name)
            # (r2) rebuilt again only when a class did come back: one that cannot (a newer file's class, a
            # renamed one, another add-on's) is tried once per document and then left, never a rebuild loop
            if back:
                _keep_modified(doc, was)
                from PySide import QtCore
                QtCore.QTimer.singleShot(0, lambda n=doc.Name, d=doc: _rebuild_again(n, d))
        except Exception as _fw_err:
            _fw_log("cleanfiles.py:recomputed", _fw_err)

    def slotFinishRestoreDocument(self, doc):
        _settled.discard(doc.Name)      # File > Revert reads the file into the same document
        _opening.pop(doc.Name, None)
        _look_off(doc.Name)
        # FreeCAD sets the saved (empty) Proxy values after this signal: put the classes on after it
        if App.GuiUp:
            if _hidden_of(doc):
                _look_on(doc.Name)
            from PySide import QtCore
            name = doc.Name
            QtCore.QTimer.singleShot(0, lambda: restore_named(name))
        else:
            restore(doc)


_observer = None


def install():
    global _observer
    if _observer is None:
        _observer = _Observer()
        App.addDocumentObserver(_observer)
        # FreeCAD 1.1 sends no restore signals to Python: restorehook reports opened files instead
        from . import restorehook
        restorehook.on_restored(_observer.slotFinishRestoreDocument)
