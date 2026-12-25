# SPDX-License-Identifier: LGPL-2.1-or-later
"""Model edges keep their weight on high-DPI screens, as high-DPI Windows apps draw them.

FreeCAD draws a shape's edges LineWidth DEVICE pixels wide: 2 px at 100 % scaling, but also 2 px at 150 % and
200 %, where they look a third or half as thick (rendering pass vd197, 11-27). Here each shape's edge style node
(the SoDrawStyle its LineWidth feeds) is drawn at LineWidth x the screen's scale factor: 3 px at 150 %, 4 px at
200 %. Only the scene node changes: the LineWidth property, the file and the document's modified state stay as
they are (a file saved on a 4K screen opens with the same widths on a 100 % screen). SW read RQ-4K can tune the
factor later. Mod/<look> ScaleEdgeWidth false turns it off.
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

SETTING = "ScaleEdgeWidth"
PROFILE_STROKE = "FreeWorksProfileStroke"
_observer = None
_gui_observer = None
_generation = 0
_restore_callback = None
_screen_connection = None


def enabled():
    try:
        from . import paths
        return paths.params().GetBool(SETTING, True)
    except Exception:
        return True


def factor():
    """The 3D views' scale factor (the main window's screen; 1.0 at 100 %)."""
    if not enabled():
        return 1.0
    try:
        mw = Gui.getMainWindow()
        handle = mw.windowHandle() if mw is not None else None
        screen = handle.screen() if handle is not None else QtWidgets.QApplication.primaryScreen()
        return max(1.0, float(screen.devicePixelRatio()))
    except Exception:
        return 1.0


def _styles(root, want):
    """Acquire the visible provider's edge style nodes while the search owns its paths."""
    from pivy import coin

    sa = coin.SoSearchAction()
    sa.setType(coin.SoDrawStyle.getClassTypeId())
    sa.setInterest(coin.SoSearchAction.ALL)
    sa.setSearchingAll(True)
    sa.apply(root)
    paths = sa.getPaths()
    out, seen = [], set()
    for i in range(paths.getLength()):
        try:
            node = paths.get(i).getTail()
            identity = int(node.this)  # several paths can wrap one Coin node
            if identity in seen:
                continue
            width = float(node.lineWidth.getValue())
            if want <= 0 or not any(abs(width - want * f) < 1e-6
                                    for f in (1.0, 1.25, 1.5, 1.75, 2.0, 2.25, 2.5, 3.0)):
                continue
            # Preview geometry lives under the same provider. Its sketch
            # stroke has its own width and must not be kept as a model edge.
            if node.getName() == PROFILE_STROKE:
                continue
            node.ref()
        except Exception as error:
            _fw_log("edgescale.py:style-reference", error)
            continue
        seen.add(identity)
        out.append(node)
    return out


BODY_OWN = "EdgeScaleBodyOwn"
HIDDEN_LATER = "EdgeScaleHiddenLater"


def _switch(name):
    try:
        from . import paths
        return paths.params().GetBool(name, True)
    except Exception:
        return True


def _member_roots(obj):
    """speed-053t: scene roots of a Body's members whose own view sets their edges (scale() takes each of them)."""
    roots = {}
    try:
        gdoc = Gui.getDocument(obj.Document.Name)
        for member in obj.Group:
            vo = gdoc.getObject(member.Name)
            if (vo is None or "LineWidth" not in vo.PropertiesList or getattr(member, "Shape", None) is None
                    or _is_link(member)):
                continue
            root = vo.RootNode
            roots[int(root.this)] = root
    except Exception as error:
        _fw_log("edgescale.py:members", error)
        return {}
    return roots


def _body_styles(root, want, members):
    """speed-053t (EdgeScaleBodyOwn): a Body's scene holds every member's scene, so its search re-read all their
    style nodes (on a 41-object part 246 paths, ~24 ms at 150 %; 32 of its 33 nodes were already a member's own).
    Here the members' scenes are left out: the Body keeps only its own nodes and those of what it holds without a
    view of its own (Origin, datums). Each member sets its own nodes with its own LineWidth, as it already did after
    the Body. Falls back to the full search when the members are not all children of one group under the Body."""
    from pivy import coin

    if not members:
        return _styles(root, want)
    try:
        sa = coin.SoSearchAction()
        sa.setNode(next(iter(members.values())))
        sa.setInterest(coin.SoSearchAction.FIRST)
        sa.setSearchingAll(True)
        sa.apply(root)
        path = sa.getPath()
        if path is None or path.getLength() < 2:
            return _styles(root, want)
        above = [path.getNode(i) for i in range(path.getLength() - 1)]
        parent = above[-1]
        kids = {int(parent.getChild(i).this) for i in range(parent.getNumChildren())}
        if not set(members) <= kids:
            return _styles(root, want)
        above_ids = {int(node.this) for node in above}
    except Exception as error:
        _fw_log("edgescale.py:body-path", error)
        return _styles(root, want)
    out, seen = [], set()

    def walk(node):
        identity = int(node.this)
        if identity in members:
            return
        if identity in above_ids:
            for i in range(node.getNumChildren()):
                walk(node.getChild(i))
            return
        for found in _styles(node, want):
            key = int(found.this)
            if key in seen:
                found.unref()
                continue
            seen.add(key)
            out.append(found)

    try:
        walk(root)
    except Exception as error:
        _fw_log("edgescale.py:body-walk", error)
        for node in out:
            node.unref()
        return _styles(root, want)
    return out


_found = {}         # (document, object) -> (provider owner, scene pointer, owned style references)
_deferred = {}      # speed-053t: (document, object) -> object, hidden when its document was swept: searched when shown
_dirty = set()      # shape or display-mode change under an existing scene root


def _styles_kept(vo, obj):
    """Reuse owned references until a provider, scene root or relevant property changes."""
    try:
        root = vo.RootNode
        identity = int(root.this)
        key = (obj.Document.Name, obj.Name)
    except Exception:
        return ()
    got = _found.get(key)
    if got is not None and got[0] is obj and got[1] == identity and got[2] and key not in _dirty:
        return got[2]
    if _body(obj) and _switch(BODY_OWN):
        nodes = _body_styles(root, float(vo.LineWidth), _member_roots(obj))
    else:
        nodes = _styles(root, float(vo.LineWidth))
    _drop(key)  # acquire first: old and new paths can name the same Coin node
    _found[key] = (obj, identity, nodes)
    try:
        _modes[key] = vo.DisplayMode     # speed-053s: the mode these nodes were found under
    except Exception:
        _modes.pop(key, None)
    return nodes


_modes = {}         # speed-053s: (document, object) -> DisplayMode when its nodes were found
_mode_check = set() # speed-053s: documents where some view's DisplayMode was set since the last sweep
MODE_CHECK = "EdgeScaleModeCheck"


def _mode_check_on():
    try:
        from . import paths
        return paths.params().GetBool(MODE_CHECK, True)
    except Exception:
        return True


def _changed_modes(name):
    """speed-053s: a DisplayMode set on any view used to mark every kept object of the document for a new scene
    search. On a part's open, FreeWorks' Solid Bodies rows set their own views' modes after the first sweep, and the
    whole part was searched again (~half the edge-scaling time at 150 %). Here only views whose DisplayMode now differs
    from the one their nodes were found under (or that cannot be read) are marked."""
    gdoc = None
    try:
        gdoc = Gui.getDocument(name)
    except Exception:
        gdoc = None
    for key in [k for k in _found if k[0] == name]:
        try:
            vo = gdoc.getObject(key[1]) if gdoc is not None else None
            if vo is None or key not in _modes or vo.DisplayMode != _modes[key]:
                _dirty.add(key)
        except Exception:
            _dirty.add(key)


def _drop(key):
    """Forgets one kept entry and lets go of its nodes."""
    got = _found.pop(key, None)
    _deferred.pop(key, None)
    _dirty.discard(key)
    _modes.pop(key, None)
    for node in (got[2] if got else ()):
        try:
            node.unref()
        except Exception as _fw_err:
            _fw_log("edgescale.py:unref", _fw_err)


def _is_link(obj):
    """A link draws another object's scene (often in another file): that object's own view sets its edges.
    Its nodes are freed when that file is closed or read again (an assembly loading a part fully on open),
    so keeping them under the link crashed FreeCAD (GitHub #6)."""
    try:
        return obj.hasExtension("App::LinkBaseExtension") or "LinkedObject" in obj.PropertiesList
    except Exception:
        return False


def _show_target(link):
    """speed-053t: a link draws its target's scene even when the target is hidden: set the target now."""
    if not _deferred:
        return
    try:
        target = link.getLinkedObject(True)
        if target is None or target is link:
            return
        key = (target.Document.Name, target.Name)
        if _deferred.get(key) is target:
            _deferred.pop(key, None)
            scale(Gui.getDocument(key[0]).getObject(key[1]), force=True)
    except Exception as error:
        _fw_log("edgescale.py:link-target", error)


def _shown(obj):
    """speed-053t: a hidden object passed over by a sweep was just shown: set its edges before it is drawn."""
    try:
        key = (obj.Document.Name, obj.Name)
        if _deferred.get(key) is not obj or not obj.Visibility:
            return
        _deferred.pop(key, None)
        scale(Gui.getDocument(key[0]).getObject(key[1]), force=True)
    except Exception as error:
        _fw_log("edgescale.py:shown", error)


def scale(vo, f=None, force=False, editing=False):
    """Draws vo's edges at LineWidth x f (the screen's factor). Returns the number of nodes set. editing: vo is in
    edit (053t r2, _edit_scan): searched now even when hidden or at 100 %."""
    if vo is None:
        return 0
    obj = getattr(vo, "Object", None)
    if obj is not None and _deferred and _is_link(obj):
        _show_target(obj)
    if "LineWidth" not in getattr(vo, "PropertiesList", ()):
        return 0
    if obj is None or getattr(obj, "Shape", None) is None or _is_link(obj):
        return 0
    f = factor() if f is None else f
    if f == 1.0 and not editing and _fast_on() and _plain_part(vo, obj):
        try:
            key = (obj.Document.Name, obj.Name)
        except Exception:
            key = None
        if key is not None and key not in _found:
            # speed053l: at 100 % FreeCAD already draws LineWidth, and none of this object's nodes were ever set by
            # us, so there is nothing to put back: no scene search (a search per object made opening a 41-object
            # part ~150 ms slower). Nodes set at another scale are in _found and still go back to LineWidth.
            return 0
    if not force and not editing and _switch(HIDDEN_LATER):
        try:
            key = (obj.Document.Name, obj.Name)
            if key not in _found and not vo.Visibility:
                # speed-053t: a hidden object draws nothing: its scene is searched when it is shown (_shown, from the
                # Visibility change, before the next frame). On open most features of a part are hidden (only the
                # tip shows): 39 searches -> a few. Nodes already set (in _found) are still kept up to date.
                _deferred[key] = obj
                return 0
        except Exception as _fw_err:
            _fw_log("edgescale.py:hidden", _fw_err)
    n = 0
    want = float(vo.LineWidth) * f
    for node in _styles_kept(vo, obj):
        try:
            if abs(node.lineWidth.getValue() - want) > 1e-6:
                node.lineWidth.setValue(want)
            n += 1
        except Exception as _fw_err:
            _fw_log("edgescale.py:scale", _fw_err)
    return n


def scale_document(doc, f=None):
    gdoc = Gui.getDocument(doc.Name) if doc is not None and App.GuiUp else None
    if gdoc is None:
        return 0
    n = 0
    for obj in doc.Objects:
        try:
            n += scale(gdoc.getObject(obj.Name), f)
        except Exception as _fw_err:
            _fw_log("edgescale.py:doc", _fw_err)
    return n


def scale_all(f=None):
    return sum(scale_document(d, f) for d in App.listDocuments().values())


def _defer(delay, callback, *args):
    generation = _generation

    def run():
        if _observer is not None and generation == _generation:
            callback(*args)

    QtCore.QTimer.singleShot(delay, run)


class _AppObserver:
    def slotFinishRestoreDocument(self, doc):
        if self is _observer:
            _defer(200, _later_doc, doc.Name, doc)

    def slotActivateDocument(self, doc):
        # once per document and scale factor (a sweep walks every object's scene: switching windows stays quick)
        if self is _observer and (doc.Name, factor()) not in _swept:
            if _opening(doc):
                return      # speed053l: the sweep after the open covers it (one search per object, not two)
            _defer(0, _later_doc, doc.Name, doc)

    def slotDeletedDocument(self, doc):
        if self is _observer:
            name = doc.Name
            _swept.difference_update(key for key in tuple(_swept) if key[0] == name)
            for key in [key for key in _found if key[0] == name]:
                _drop(key)
            _dirty.difference_update(key for key in tuple(_dirty) if key[0] == name)
            for key in [key for key in _deferred if key[0] == name]:
                _deferred.pop(key, None)
            if _pending.get(name) is doc:
                _pending.pop(name)

    def slotDeletedObject(self, obj):
        if self is not _observer:
            return
        try:
            _drop((obj.Document.Name, obj.Name))
        except Exception as _fw_err:
            _fw_log("edgescale.py:deleted", _fw_err)

    def slotCreatedObject(self, obj):
        # the view object is made after this signal: right after
        if self is _observer:
            document = obj.Document
            if _fast_on() and getattr(document, "Restoring", False):
                return      # speed053l: read from a file: the sweep after the open sets it
            _defer(0, _later_obj, document.Name, document, obj.Name, obj)

    def slotChangedObject(self, obj, prop):
        if self is not _observer:
            return
        if prop == "Visibility":
            if _deferred:
                _shown(obj)
            return
        if prop == "LinkedObject":
            if _deferred and _is_link(obj):
                _show_target(obj)
            return
        if prop not in ("Shape", "Group", "BaseFeature"):
            return
        document = obj.Document
        key = (document.Name, obj.Name)
        if key in _found and key not in _dirty:
            watched = ("Group", "BaseFeature") if _body(obj) else ("Shape",)
            if prop not in watched:
                # speed053o: a Body's edge styles are its own and those of the features and datums it holds; they
                # are made with each view object, never by a rebuild. A Body's scene is searched again when what it
                # holds changes (Group, BaseFeature), not on each new Shape (each rebuild, each Undo: ~30 ms per
                # search on a 41-object part, twice per sketch close). Other objects: on Shape, as before.
                return
            _dirty.add(key)
            _defer(0, _later_obj, key[0], document, key[1], obj)


_pending = {}  # document name -> expected document for a queued GUI sweep

FAST = "EdgeScaleFast"


def _fast_on():
    """Mod/FreeWorks EdgeScaleFast (default on): no scene search at 100 %, one sweep per document read."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(FAST, True)
    except Exception:
        return True


def _body(obj):
    """speed053o: a PartDesign Body (its scene holds its features' and datums' views)."""
    try:
        return obj.TypeId == "PartDesign::Body" and _fast_on()
    except Exception:
        return False


def _plain_part(vo, obj):
    """A plain shape's view (FreeCAD draws its edges at LineWidth). Not datum planes, lines, points or coordinate
    systems, nor a Body (its datum nodes): FreeCAD draws those at 1.5 x LineWidth and the pass puts them to
    LineWidth at 100 % too (053l r3; review: they stayed at 3 px with the fast path)."""
    try:
        return (vo.isDerivedFrom("PartGui::ViewProviderPartExt") and obj.TypeId != "PartDesign::Body"
                and not obj.isDerivedFrom("Part::Datum"))
    except Exception:
        return False


def _opening(doc):
    """True while restorehook still waits for this document to finish opening (it then calls
    slotFinishRestoreDocument, which sweeps the document once)."""
    if not _fast_on() or _restore_callback is None:
        return False
    try:
        from . import restorehook
        entry = restorehook._polling.get(doc.Name)
        return entry is not None and entry[0] is doc
    except Exception as _fw_err:
        _fw_log("edgescale.py:opening", _fw_err)
        return False
_swept = set()


class _GuiObserver:
    """Only the property's name is read here, and the active document is swept a moment later: FreeCAD can send this
    while a view provider is still being built (its Object not set yet; reading it there crashed FreeCAD 1.1.4)."""

    def slotInEdit(self, vp):
        # speed-053t r2: the view is complete here, but only the document is read now; the scene a moment later
        if self is not _gui_observer:
            return
        doc = App.ActiveDocument
        if doc is not None:
            _defer(0, _edit_scan, doc.Name, doc)

    def view_changed(self, vp, prop):
        if self is not _gui_observer or prop not in ("LineWidth", "DisplayMode"):
            return
        doc = App.ActiveDocument
        if doc is None:
            return
        name = doc.Name
        if prop == "DisplayMode":
            if _mode_check_on():
                _mode_check.add(name)   # speed-053s: which views changed is read in the sweep, not here (see above)
            else:
                _dirty.update(key for key in _found if key[0] == name)
        if _pending.get(name) is not doc:
            _pending[name] = doc
            _defer(0, _sweep_document, name, doc)


def _edit_scan(doc_name, doc):
    """speed-053t r2: a feature in edit (Revolve, Groove, Pad... panels) is hidden and shows FreeCAD's preview
    (SoPreviewShape, FreeCAD 1.1.4 and 26.3), whose edge style FreeCAD sets to 2 x LineWidth. Up to 053s the Body's
    search re-read every member's scene and set those nodes to LineWidth x factor, so profile lines in a preview had
    no wider grey edge beside them. With EdgeScaleBodyOwn / EdgeScaleHiddenLater the Body leaves the member out and
    the hidden feature is not searched, so the 2 x stroke showed (look shots: 1-px grey fringe in Revolve-axis and
    Groove previews). Here the feature taken into edit searches its own scene once, which puts those nodes back to
    the 1103s width at any scale. Only while one of the two 053t switches is on (both off = 053s exactly)."""
    if not (_switch(BODY_OWN) or _switch(HIDDEN_LATER)):
        return
    if App.listDocuments().get(doc_name) is not doc:
        return
    try:
        gdoc = Gui.getDocument(doc_name)
        vo = gdoc.getInEdit() if gdoc is not None else None
        obj = getattr(vo, "Object", None) if vo is not None else None
        if obj is None or obj.Document is not doc or _body(obj):
            return
        key = (doc_name, obj.Name)
        if key in _found:
            _dirty.add(key)     # its scene may hold nodes made since the last search: search again
        scale(vo, editing=True)
    except Exception as _fw_err:
        _fw_log("edgescale.py:edit", _fw_err)


def _sweep_document(name, doc):
    if _pending.get(name) is doc:
        _pending.pop(name)
        if App.listDocuments().get(name) is doc:
            if name in _mode_check:
                _mode_check.discard(name)
                _changed_modes(name)
            f = factor()
            if f != 1.0 or any(key[0] == name for key in _dirty):
                scale_document(doc, f)


def _later_doc(name, doc):
    if App.listDocuments().get(name) is doc:
        f = factor()
        scale_document(doc, f)
        _swept.add((name, f))


def _later_obj(doc_name, doc, obj_name, obj):
    if App.listDocuments().get(doc_name) is not doc or doc.getObject(obj_name) is not obj:
        return
    try:
        scale(Gui.getDocument(doc_name).getObject(obj_name))
    except Exception as _fw_err:
        _fw_log("edgescale.py:obj", _fw_err)


def _screen_changed(generation):
    if _observer is None or generation != _generation:
        return
    _swept.clear()
    _defer(0, scale_all)
    try:
        from . import previewstyle
        previewstyle.scale_profiles(factor())
    except Exception as error:
        _fw_log("edgescale.py:profile-screen", error)


def _connect_screen(retries=50):
    global _screen_connection
    if _observer is None or _screen_connection is not None:
        return
    try:
        # FreeCAD can load the add-on before creating the native window.
        window = Gui.getMainWindow()
        handle = window.windowHandle() if window is not None else None
        if handle is None:
            if retries:
                _defer(200, _connect_screen, retries - 1)
            return
        signal = handle.screenChanged
        generation = _generation
        callback = lambda *_: _screen_changed(generation)
        signal.connect(callback)
        _screen_connection = (signal, callback)
        if retries < 50:
            _screen_changed(generation)
    except Exception as _fw_err:
        _fw_log("edgescale.py:screen", _fw_err)


def install():
    global _observer, _gui_observer, _generation, _restore_callback
    if _observer is not None:
        return
    _generation += 1
    _observer, _gui_observer = _AppObserver(), _GuiObserver()
    try:
        App.addDocumentObserver(_observer)
    except Exception:
        _observer = _gui_observer = None
        raise
    try:
        Gui.addDocumentObserver(_gui_observer)
        from . import viewwatch
        viewwatch.listen(_gui_observer.view_changed)
    except Exception as _fw_err:
        _fw_log("edgescale.py:gui-observer", _fw_err)
    try:
        from . import restorehook
        _restore_callback = _observer.slotFinishRestoreDocument
        restorehook.on_restored(_restore_callback)
    except Exception as _fw_err:
        _fw_log("edgescale.py:restorehook", _fw_err)
    _connect_screen()
    scale_all()


def remove():
    """Style off: FreeCAD's own widths back."""
    global _observer, _gui_observer, _generation, _restore_callback, _screen_connection
    observer, gui_observer = _observer, _gui_observer
    restore_callback, connection = _restore_callback, _screen_connection
    _observer = _gui_observer = _restore_callback = _screen_connection = None
    _generation += 1
    if observer is not None:
        try:
            App.removeDocumentObserver(observer)
        except Exception as _fw_err:
            _fw_log("edgescale.py:remove", _fw_err)
    if gui_observer is not None:
        try:
            Gui.removeDocumentObserver(gui_observer)
            from . import viewwatch
            viewwatch.unlisten(gui_observer.view_changed)
        except Exception as _fw_err:
            _fw_log("edgescale.py:remove-gui", _fw_err)
    if restore_callback is not None:
        try:
            from . import restorehook

            restorehook.remove(restore_callback)
        except Exception as error:
            _fw_log("edgescale.py:remove-restorehook", error)
    if connection is not None:
        signal, callback = connection
        try:
            signal.disconnect(callback)
        except Exception as error:
            _fw_log("edgescale.py:remove-screen", error)
    try:
        scale_all(1.0)
    finally:
        for key in tuple(_found):
            _drop(key)
        _dirty.clear()
        _deferred.clear()
        _swept.clear()
        _pending.clear()
