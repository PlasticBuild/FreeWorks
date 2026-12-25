# SPDX-License-Identifier: LGPL-2.1-or-later
"""Quicker pages for the body tools (Move/Copy Body, Combine, Delete/Keep Body, Split, Scale, Flex, Deform).

FreeCAD makes the display mesh of a part again each time its shape is set, also for the Body, whose own
mesh is not shown. On a plate with 800 faces that is 7 s each, so opening Delete Body took 15 s and every
pick 14 s. While a page is open only its feature is rebuilt; the Body and the steps after the feature
follow at OK, and after Cancel the Body is known to be as it was. Switch BodyPageQuick (on)."""
import contextlib

import FreeCAD as App

from . import bodyrefs
from . import simplefeature as sf

_before = {}        # {document name: (Body, its Tip, its shape, the edited feature, its shape)} as the page opened
_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def on():
    return App.GuiUp and bodyrefs.on("BodyPageQuick")


@contextlib.contextmanager
def _mesh(shape):
    """The quick mesh for a plate of holes, when that module is there (package shell-draft)."""
    try:
        from . import quickmesh
    except ImportError:
        yield False
        return
    with quickmesh.using(shape) as quick:
        yield quick


def _whole(obj):
    """After a quick mesh: a face left without triangles has the feature meshed again the default way."""
    from . import quickmesh
    try:
        view = obj.ViewObject
        if view.Visibility and not quickmesh.whole(obj.Shape):
            fine = float(view.AngularDeflection)
            view.AngularDeflection = fine * 1.01        # a changed setting meshes it again
            view.AngularDeflection = fine
    except Exception as error:
        _fw_log("bodyspeed.py:whole", error)


def _shape(obj):
    """The part before the feature: what decides how the mesh is made."""
    base = getattr(obj, "BaseFeature", None)
    return base.Shape if base is not None else None


def _same(one, other):
    """The Body shows this step: as many faces and the same volume."""
    if one.isNull() or other.isNull() or one.countElement("Face") != other.countElement("Face"):
        return False
    return abs(one.Volume - other.Volume) <= 1e-9 * max(abs(other.Volume), 1.0)


def opened(body, edited=None):
    """The page of a feature in this body opens: how the Body (and the feature, when it is edited) is now,
    for Cancel."""
    _before.pop(body.Document.Name, None)
    if on() and "Touched" not in body.State and (edited is None or "Touched" not in edited.State):
        _before[body.Document.Name] = (body, body.Tip, body.Shape, edited, edited and edited.Shape)


def _shows_body(obj):
    """Tip display: the view shows the Body itself, so the Body has to follow each preview."""
    body = obj.getParentGeoFeatureGroup()
    return getattr(getattr(body, "ViewObject", None), "DisplayModeBody", "Through") != "Through"


def preview(obj):
    """Rebuilds the feature for its open page."""
    if not on() or _shows_body(obj):
        obj.Document.recompute()
        return
    with _mesh(_shape(obj)) as quick:
        obj.Document.recompute([obj])
    if quick:
        _whole(obj)


def finish(obj):
    """OK: the Body and what follows the feature."""
    doc = obj.Document
    if not on():
        doc.recompute()
        return
    with _mesh(_shape(obj)) as quick:
        doc.recompute()
    if quick:
        _whole(obj)


def closed(doc):
    _before.pop(doc.Name, None)


def cancelled(doc):
    """The rebuild after Cancel. The previews left the Body alone, and an edited feature has all its values
    back: where the shapes are the ones from before, FreeCAD's mark on them is taken off."""
    body, tip, shape, edited, own = _before.pop(doc.Name, (None,) * 5)
    try:
        # one that failed while its page was open is built again: that takes its error off
        if (edited is not None and "Touched" in edited.State and "Invalid" not in edited.State
                and own.isSame(edited.Shape)):
            edited.purgeTouched()
        if (body is not None and "Touched" in body.State and body.Tip is tip and shape.isSame(body.Shape)
                and not any("Touched" in o.State for o in body.Group)):
            body.purgeTouched()
    except Exception as error:
        _fw_log("bodyspeed.py:cancelled", error)
    with _mesh(shape):
        doc.recompute()


@contextlib.contextmanager
def _still(doc):
    """Rebuilds asked for inside do nothing: one that builds only the feature follows."""
    was = doc.RecomputesFrozen
    doc.RecomputesFrozen = True
    try:
        yield
    finally:
        doc.RecomputesFrozen = was


class QuickPanel(sf.Panel):
    """The page of Scale, Flex, Deform and Split with these rebuilds."""

    def __init__(self, obj):
        body = obj.getParentGeoFeatureGroup()
        if body is not None and (obj.Document.Name, obj.Name) not in sf._made:
            opened(body, obj)
        super().__init__(obj)

    @staticmethod
    def first_build(obj):
        """A new feature, before its page opens. Its body is known for Cancel only when nothing in it was
        waiting for a rebuild and it still has the volume of the step before the feature."""
        body, base = obj.getParentGeoFeatureGroup(), getattr(obj, "BaseFeature", None)
        _before.pop(obj.Document.Name, None)
        if not on() or body is None or base is None:
            obj.Document.recompute()
            return
        if not any("Touched" in o.State for o in body.Group if o != obj) and _same(body.Shape, base.Shape):
            _before[obj.Document.Name] = (body, base, body.Shape, None, None)
        preview(obj)

    def _changed(self, *args):
        if self.busy or not on():
            super()._changed(*args)
            return
        with _still(self.obj.Document):
            super()._changed(*args)
        if getattr(self, "_fw_closed", False):
            return
        preview(self.obj)
        self._preview()
        self._show()

    def accept(self):
        doc = self.obj.Document
        if on():
            with _mesh(_shape(self.obj)) as quick:
                done = super().accept()
            if quick:
                _whole(self.obj)
        else:
            done = super().accept()
        if done:
            closed(doc)
        return done

    def reject(self):
        doc = self.obj.Document
        if not on():
            return super().reject()
        with _still(doc):
            done = super().reject()
        cancelled(doc)
        return done
