# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit Feature and then Cancel leaves the file as it was saved, and closing it doesn't ask "Save changes?".

FreeCAD marks a file as changed when a page opens, because the page hides the feature and shows the one before it. Cancel
takes all of that back, but not the mark. So when a step begins in a file with nothing to save, it is remembered; when the
step was given up and the page is closed, the mark goes away again.

It stays whenever anything could be different: a step was kept, something changed beside the steps (holewizard.Mark), a
feature came, went, is to be rebuilt or is shown or hidden otherwise than before, or the file was saved in between.
Mod/FreeWorks CancelKeepsFileClean false turns this off.
"""
import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore

PARAM = "CancelKeepsFileClean"
NOTES = "FreeWorksView", "FwFeat:"      # the view for the preview and the dates of the features: written by themselves (docstyle, featuredates)
MATERIAL = "DiffuseColor", "Transparency", "AmbientColor", "EmissiveColor", "SpecularColor", "Shininess", "Image", "ImagePath", "UUID"
LOOKS = 0, 300, 1500        # ms after the page closed: some views are brought up to date later, and mark the file again

_steps = {}                 # document name -> _Step
_watch = []
_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    if site not in _SEEN:
        _SEEN.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


def on():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, True)


def _state(doc):
    """What Cancel has to give back beside the features' properties: the features, which of them are shown and which wait for a
    rebuild, and the file's own properties, which aren't in a step."""
    own = [(name, str(getattr(doc, name, None))) for name in doc.PropertiesList if name not in ("LastModifiedDate", "TransientDir", "Meta")]
    own += [entry for entry in sorted(dict(doc.Meta or {}).items()) if not entry[0].startswith(NOTES)]
    return own, [(obj.ID, obj.Name, obj.Visibility, "Touched" in obj.State, _sketch(obj)) for obj in doc.Objects]


def _sketch(obj):
    """A sketch's relations, sizes and points: holewizard.Mark passes over all that a sketch writes when it is solved."""
    if not obj.isDerivedFrom("Sketcher::SketchObject"):
        return None
    points = []
    for index, geo in enumerate(obj.Geometry):
        points.append((str(geo), obj.getConstruction(index)))
        for pos in 1, 2, 3:
            try:
                points.append(tuple(round(v, 6) + 0.0 for v in obj.getPoint(index, pos)))
            except Exception:
                points.append(None)         # (a circle has no ends)
    return points, [(c.Type, c.Name, c.Value, c.Driving, c.IsActive, c.InVirtualSpace, c.First, c.FirstPos, c.Second, c.SecondPos, c.Third, c.ThirdPos)
            for c in obj.Constraints]


def _text(value):
    """To compare how something looks: a list of materials has no text of its own."""
    if isinstance(value, (list, tuple)):
        return [_text(entry) for entry in value]
    if isinstance(value, App.Material):
        return [str(getattr(value, name, None)) for name in MATERIAL]
    return str(value)


class _Look:
    """How one feature looks. FreeCAD writes these again when a feature is shown, mostly with what they were."""

    def __init__(self, view):
        self.view, self.changed = view, set()
        self.was = {name: getattr(view, name, None) for name in view.PropertiesList if name not in ("Visibility", "Proxy")}

    def same(self):
        return all(name in self.was and _text(self.was[name]) == _text(getattr(self.view, name, None)) for name in self.changed)


class _Step:
    def __init__(self, doc):
        from . import holewizard
        self.doc, self.name = doc, doc.Name
        self.state = _state(doc)
        self.mark = holewizard.Mark(doc)
        self.waiting = False
        self.looks = [_Look(obj.ViewObject) for obj in doc.Objects if obj.ViewObject is not None]

    def there(self):
        return _steps.get(self.name) is self and App.listDocuments().get(self.name) is self.doc

    def over(self):
        """The page is closed, and no step is open. (An assembly is always being edited, so that its parts can be dragged.)"""
        edited = Gui.getDocument(self.name).getInEdit()
        return not self.doc.HasPendingTransaction and not Gui.Control.activeDialog() \
            and (edited is None or edited.TypeId == "AssemblyGui::ViewProviderAssembly")

    def nothing_changed(self):
        return self.mark.saved and self.mark.count == 0 and not self.mark.lost and _state(self.doc) == self.state \
            and all(look.same() for look in self.looks)

    def look(self, times=LOOKS):
        if times:
            self.waiting = True
            QtCore.QTimer.singleShot(times[0], lambda: self._look(times[1:]))

    def _look(self, times):
        self.waiting = False
        try:
            if not self.there():
                return
            if not self.over():
                return self.look(times)     # (a page that opens anew: its end is seen again)
            view = Gui.getDocument(self.name)
            if self.nothing_changed():
                if view.Modified:
                    view.Modified = False
                if times:
                    return self.look(times)
        except Exception as err:
            _fw_log("editclean", err)
        if self.there():
            del _steps[self.name]


class _Watch:
    def slotOpenTransaction(self, doc, name):
        try:
            if doc.Name in _steps or doc.Temporary or not doc.FileName or not doc.UndoMode or not on() or Gui.getDocument(doc.Name).Modified:
                return
            _steps[doc.Name] = _Step(doc)
        except Exception as err:
            _fw_log("editclean begin", err)

    def slotCommitTransaction(self, doc):           # only for a step that changed something
        _steps.pop(doc.Name, None)

    def slotStartSaveDocument(self, doc, path):
        _steps.pop(doc.Name, None)

    def slotDeletedDocument(self, doc):
        _steps.pop(doc.Name, None)

    def slotAppendDynamicProperty(self, obj, prop):     # (holewizard.Mark sees a property when it is written, not when it comes or goes)
        doc = obj if isinstance(obj, App.Document) else obj.Document
        if not doc.HasPendingTransaction and not doc.Transacting:
            _steps.pop(doc.Name, None)

    slotRemoveDynamicProperty = slotAppendDynamicProperty

    def slotAbortTransaction(self, doc):
        step = _steps.get(doc.Name)
        if step is not None and not step.waiting:
            step.look()


class _Closed:
    """FreeCAD's window: a page that was open in edit mode is closed after its step."""

    def slotResetEdit(self, _view):
        for step in list(_steps.values()):
            if not step.waiting:
                step.look()


def _looks_changed(view, prop):
    """How something looks isn't seen by holewizard.Mark. (view isn't asked whose it is: one that is only being made, in
    any file, closes FreeCAD then.) Called through viewwatch, which keeps away while a new object's view is being built."""
    if prop == "Visibility":            # (_state has that one)
        return
    for step in _steps.values():
        if not step.doc.HasPendingTransaction and not step.doc.Transacting:
            for look in step.looks:
                if look.view is view:
                    look.changed.add(prop)


def install():
    if not _watch:
        _watch.extend((_Watch(), _Closed()))
        App.addDocumentObserver(_watch[0])
        Gui.addDocumentObserver(_watch[1])
        from . import viewwatch
        viewwatch.listen(_looks_changed)
