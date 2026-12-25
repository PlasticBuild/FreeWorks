# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit Feature on reference geometry, as in SolidWorks: a plane, axis, coordinate system or point opens its own
PropertyManager again (Plane, Axis, Coordinate System, Point) with its references in the boxes, and a plane with
its constraints and values. The check puts the new references on the same feature (its name, its place in the
tree and what is built on it stay), in one Undo step; the cross leaves it as it was.

FreeCAD opened its own attachment dialog instead. That dialog cannot show a reference to an element of the body
(how these datums are attached), and its OK replaced the reference: the axis, coordinate system or point then
failed ("Null shape"), even with nothing changed.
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

from . import datumkeep

# what the check copies from the page's result onto the feature being edited, FreeCAD's mode last
ATTACH = ("AttachmentSupport", "MapReversed", "MapPathParameter", "AttachmentOffset", "MapMode")


def _origin_item(obj):
    return any(p.TypeId == "App::Origin" for p in obj.InList)


def can_edit(obj):
    return (obj is not None and obj.TypeId in datumkeep.KINDS and not _origin_item(obj)
            and all(p in obj.PropertiesList for p in ATTACH))


def _panel(obj):
    from . import refaxis, refgeom2, refplane
    doc, kind = obj.Document, datumkeep.KINDS[obj.TypeId]
    if kind == "axis":
        return refaxis.AxisPanel(doc, refplane.home_of(obj), editing=obj)
    if kind == "cs":
        return refgeom2.CoordinateSystemPM(doc, editing=obj)
    if kind == "point":
        return refgeom2.PointPM(doc, editing=obj)
    picks = ()
    if not datumkeep.data(obj):         # made in FreeCAD's own dialog: SolidWorks' first constraints for its picks
        picks = [(link, sub) for link, subs in obj.AttachmentSupport or [] for sub in subs or ("",)][:3]
    return refplane.PlanePanel(doc, refplane.home_of(obj), picks, editing=obj)


def _transfer(new, obj):
    obj.MapMode = "Deactivated"             # a new support may not suit the last mode
    for prop in ATTACH:
        setattr(obj, prop, getattr(new, prop))
    if new.MapMode in ("Deactivated", "Translate"):     # FreeCAD leaves it, or its turn, where it is put
        obj.Placement = new.Placement


def edit(obj):
    """Opens obj's PropertyManager to edit it; False when obj is not reference geometry this module edits."""
    if not can_edit(obj) or Gui.Control.activeDialog():
        return False
    doc = obj.Document
    shown = bool(obj.ViewObject.Visibility) if obj.ViewObject is not None else True
    try:
        panel = _panel(obj)
        opened = panel.state()
    except Exception as error:
        if doc.HasPendingTransaction:
            doc.abortTransaction()
        App.Console.PrintLog("FreeCAD: %s not opened in its PropertyManager: %s\n" % (obj.Label, error))
        return False
    if obj.ViewObject is not None:
        obj.ViewObject.Visibility = False        # the preview stands in for it while it is edited
    accept, reject = panel.accept, panel.reject

    def _restore():
        try:
            if doc.getObject(obj.Name) is not None and obj.ViewObject is not None:
                obj.ViewObject.Visibility = shown
        except Exception as _fw_err:
            _fw_log("refedit.py:restore", _fw_err)

    def _accept():
        if not panel.ok:
            return False
        new = panel.result()
        if panel.state() == opened and datumkeep.version(obj) < datumkeep.VERSION \
                and not new.Placement.isSame(obj.Placement, 1e-6):
            # made elsewhere or by an older version, and nothing changed on its page: it stays where it is
            return _reject()
        _transfer(new, obj)
        from . import refgeom2
        refgeom2.drop(doc, panel.body, new)
        panel.adopt(obj)
        _restore()
        return accept()

    def _reject():
        done = reject()
        _restore()
        return done

    panel.accept, panel.reject = _accept, _reject
    _not_new()      # rgedit-fix01
    Gui.Control.showDialog(panel)
    if hasattr(panel, "shown"):
        panel.shown()
    return True


def _not_new():
    """rgedit-fix01: the page starts with the datum's own values. Its preview datums are objects made just before
    the page opens, so the last-values helper (pmlast) took the page for a new feature and put the last value
    typed in that PM over the feature's own (Plane1 at 25 opened at 30, and OK moved it)."""
    try:
        from . import pmlast
        pmlast._created[0] = 0.0
    except Exception as _fw_err:
        _fw_log("refedit.py:pmlast", _fw_err)
