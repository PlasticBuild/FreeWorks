# SPDX-License-Identifier: LGPL-2.1-or-later
"""Extrude and Cut on a big part: the page opens and closes without drawing the part several times over.

FreeCAD's command makes the new feature, rebuilds, sets the feature's axis and rebuilds a second time. Each of the two
rebuilds also draws the feature, which is hidden when the page opens, and the Body, whose own mesh is never shown. On a part
with 45 features and 430 faces only 0.7 s of the 5 s of one rebuild were the solid.

once(name) wraps the command:
- FeatureBuiltOnce: nothing is rebuilt until the axis is set, so there is one rebuild, with everything known.
- The new feature is drawn coarsely in that rebuild and gets its own quality back as soon as the page has hidden it.
- FeaturePageFirst: on a part with many faces not even that one rebuild. FreeCAD's page builds the feature itself when it opens, to
  show it, and once more at every change of a value; the body gets it with OK, as after such a change.
- lean() before it (BodyOwnMeshLean, as the Fillet page's OK does since 055l6): the Body of a part with many faces gets a coarse
  mesh setting of its own. It is kept in the file, so this happens once per body.
"""
import contextlib

import FreeCAD as App

PARAMS = "User parameter:BaseApp/Preferences/Mod/FreeWorks"
MAKES = {"PartDesign_Pad": "PartDesign::Pad", "PartDesign_Pocket": "PartDesign::Pocket"}
FACES = 100         # a part with fewer is drawn in no time
_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def _on(key):
    try:
        return App.ParamGet(PARAMS).GetBool(key, True)
    except Exception:
        return False


class _Once:
    def __init__(self, kind):
        self.kind, self.doc, self.name, self.quality = kind, None, None, None

    def slotCreatedObject(self, obj):
        try:
            if self.name is None and obj.TypeId == self.kind and not obj.Document.RecomputesFrozen:
                self.doc, self.name = obj.Document, obj.Name
                self.doc.RecomputesFrozen = True
        except Exception as err:
            _fw_log("quickfirst created", err)

    def slotChangedObject(self, obj, prop):
        if prop != "ReferenceAxis" or self.doc is None or obj.Name != self.name or obj.Document is not self.doc:
            return
        try:
            base = getattr(obj, "BaseFeature", None)
            big = base is not None and base.Shape.countElement("Face") >= FACES and obj.Shape.isNull()
            if big and _on("FeaturePageFirst"):
                return
            self.thaw()
            if self.quality is None and big:
                from .filletpm import BODY_MESH
                view = obj.ViewObject
                self.quality = float(view.Deviation), float(view.AngularDeflection)
                view.Deviation, view.AngularDeflection = BODY_MESH
        except Exception as err:
            _fw_log("quickfirst coarse", err)
            self.thaw()

    def thaw(self):
        if self.doc is not None:
            self.doc.RecomputesFrozen = False

    def built_by_page(self, obj):
        import FreeCADGui as Gui
        page = Gui.getDocument(self.doc.Name).getInEdit()
        return page is not None and page.Object is obj and not obj.Shape.isNull() and obj.Shape.countElement("Solid") > 0 and obj.isValid()

    def done(self):
        if self.doc is None:
            return
        try:
            frozen = self.doc.RecomputesFrozen
            self.thaw()
            obj = self.doc.getObject(self.name)
            if obj is None:
                return
            if self.quality is not None:
                obj.ViewObject.Deviation, obj.ViewObject.AngularDeflection = self.quality
            if frozen and self.built_by_page(obj):
                obj.purgeTouched()          # (the body is still marked for its rebuild)
            elif frozen and "Touched" in obj.State:
                self.doc.recompute()        # no page, or no axis was set: FreeCAD's rebuilds did nothing
        except Exception as err:
            _fw_log("quickfirst done", err)


@contextlib.contextmanager
def once(name):
    watch = _Once(MAKES[name]) if name in MAKES and _on("FeatureBuiltOnce") else None
    if watch is not None:
        lean()
        App.addDocumentObserver(watch)
    try:
        yield
    finally:
        if watch is not None:
            App.removeDocumentObserver(watch)
            watch.done()


def lean():
    """The active body gets its coarse mesh setting (filletpm.BODY_MESH). Before the command opens its undo step: within it, Undo
    would draw the whole part again for every feature's setting. The shown feature is drawn once more here, once per body."""
    try:
        import FreeCADGui as Gui
        from .filletpm import BODY_MESH, _own_mesh
        body = Gui.ActiveDocument.ActiveView.getActiveObject("pdbody")
        if body is None or body.TypeId != "PartDesign::Body" or App.getActiveTransaction() or not _on("BodyOwnMeshLean"):
            return False
        view = body.ViewObject
        if getattr(view, "DisplayModeBody", "Through") != "Through" or not view.Visibility:
            return False
        if (float(view.Deviation), float(view.AngularDeflection)) == BODY_MESH or body.Shape.countElement("Face") < FACES:
            return False
        views = [(o, o.ViewObject, float(o.ViewObject.Deviation), float(o.ViewObject.AngularDeflection)) for o in body.Group
                 if {"Deviation", "AngularDeflection"} <= set(getattr(getattr(o, "ViewObject", None), "PropertiesList", ()))]
        seen = [o for o, vo, _d, _a in views if vo.Visibility and o.isDerivedFrom("PartDesign::Feature")]
        _own_mesh.update({(o.Document.Name, o.Name): (d, a) for o, _vo, d, a in views})
        try:
            for o in seen:
                o.ViewObject.Visibility = False
            view.Visibility = False
            view.Deviation, view.AngularDeflection = BODY_MESH
        finally:
            for _o, vo, d, a in views:
                vo.Deviation, vo.AngularDeflection = d, a
            view.Visibility = True
            for o in seen:
                o.ViewObject.Visibility = True
        return True
    except Exception as err:
        _fw_log("quickfirst lean", err)
        return False
