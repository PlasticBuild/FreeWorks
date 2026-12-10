# SPDX-License-Identifier: LGPL-2.1-or-later
"""dimxpertcfg-050: DimXpert schemes per configuration, as SolidWorks keeps them.

SolidWorks keeps a DimXpert scheme per configuration: the DimXpertManager shows the scheme of the
configuration shown ("Part1 (Default)"), Copy Tolerance Scheme copies one configuration's scheme to
others, and Show Configuration shows that configuration's annotations.

FreeWorks had Copy Scheme (mbdtab.copy_scheme: each copy keeps the configuration it is for in its
Configurations list), but around it:

- the DimXpertManager listed every configuration's copies at once (after Copy Scheme to three
  configurations every dimension showed four times, under the same feature), while its top row
  named the configuration shown;
- Delete All (and Delete... on a row) took the annotations out of every configuration;
- an annotation made after Copy Scheme had an empty list, so it showed in every configuration;
- Show Configuration did not draw the annotations again, so the old configuration's copies could
  stay on screen until something else redrew them;
- Copy Scheme was only on the MBD Dimensions tab and the Tools menu, not on the DimXpertManager's
  tool row where SolidWorks has Copy Tolerance Scheme.

With this on:

- the DimXpertManager lists only the annotations of the configuration shown, and lists again on
  Show Configuration;
- Delete All and Delete... take annotations out of the configuration shown only: one that shows in
  every configuration (empty list) keeps showing in the others (its list becomes the others);
  one that shows only here is deleted. One Undo step, as before;
- once the part has per-configuration annotations (any annotation with a list), a new annotation
  belongs to the configuration shown;
- Show Configuration draws the annotations again (mbd.restyle_all), so each configuration shows
  its own;
- the DimXpertManager's tool row has Copy Scheme (the same box as the MBD Dimensions tab's).

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/DimXpertPerConfig (bool, at once).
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

PARAM = "DimXpertPerConfig"
COPY_CMD = "SWStyle_MBDCopyScheme"


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


def _table(doc):
    try:
        from . import configmanager
        return configmanager.table(doc)
    except Exception as _fw_err:
        _fw_log("dimxpertcfg.py:table", _fw_err)
        return None


def active(doc):
    """The configuration shown, or None when the part has no configuration table."""
    t = _table(doc)
    try:
        return t.active() if t is not None else None
    except Exception:
        return None


def names(doc):
    t = _table(doc)
    try:
        return list(t.names()) if t is not None else []
    except Exception:
        return []


def _cfgs(obj):
    return list(getattr(obj, "Configurations", []) or [])


def shows_here(obj, config):
    """The annotation shows in config (an empty list: every configuration)."""
    cfgs = _cfgs(obj)
    return not cfgs or config is None or config in cfgs


def shown(doc, items):
    """items cut to the configuration shown, while the switch is on (else items as they are)."""
    if not enabled() or doc is None:
        return list(items)
    config = active(doc)
    if config is None:
        return list(items)
    return [o for o in items if shows_here(o, config)]


def per_configuration(doc):
    """The part keeps annotations per configuration (Copy Scheme or this module gave one a list)."""
    try:
        from . import mbd
        return any(mbd.is_pmi(o) and _cfgs(o) for o in doc.Objects)
    except Exception:
        return False


def adopt(obj):
    """A new annotation (mbd.make): it belongs to the configuration shown once the part keeps
    annotations per configuration. Copy Scheme sets its copies' list after this, so they keep theirs."""
    if not enabled():
        return
    try:
        doc = obj.Document
        config = active(doc)
        if config is None or _cfgs(obj):
            return
        if any(o is not obj and _cfgs(o) for o in doc.Objects if _is_pmi(o)):
            obj.Configurations = [config]
    except Exception as _fw_err:
        _fw_log("dimxpertcfg.py:adopt", _fw_err)


def _is_pmi(o):
    try:
        from . import mbd
        return mbd.is_pmi(o)
    except Exception:
        return False


def plan_take_out(doc, objs):
    """(to delete, {object: configurations it keeps}) for Delete in the configuration shown."""
    gone, keep = [], {}
    config = active(doc)
    if not enabled() or config is None:
        return list(objs), {}
    every = names(doc)
    for o in objs:
        cfgs = _cfgs(o) or list(every)
        rest = [c for c in cfgs if c != config]
        if rest and len(every) > 1:
            keep[o] = rest
        else:
            gone.append(o)
    return gone, keep


def take_out(doc, objs, step="Delete"):
    """Delete objs from the configuration shown (all of them while the switch is off), one Undo step.
    Returns how many were deleted or taken out of the configuration."""
    objs = [o for o in objs if o is not None]
    if not objs:
        return 0
    gone, keep = plan_take_out(doc, objs)
    doc.openTransaction(step)
    try:
        for o, rest in keep.items():
            o.Configurations = rest
        for o in gone:
            doc.removeObject(o.Name)
        folder = doc.getObject("Annotations")
        if folder is not None and folder.TypeId == "App::DocumentObjectGroup" and not folder.Group:
            doc.removeObject(folder.Name)
    except BaseException:
        try:
            doc.abortTransaction()
        except Exception:
            pass
        raise
    doc.commitTransaction()
    doc.recompute()
    redraw(doc)
    return len(gone) + len(keep)


def redraw(doc):
    """Each annotation drawn again (shown or hidden for the configuration shown)."""
    try:
        from . import mbd
        mbd.restyle_all(doc)
    except Exception as _fw_err:
        _fw_log("dimxpertcfg.py:redraw", _fw_err)


def after_show(doc):
    """configmanager.show: the configuration's own annotations drawn, the DimXpertManager listed again."""
    if not enabled() or doc is None:
        return
    redraw(doc)
    refresh_pages()


def refresh_pages():
    try:
        from PySide import QtWidgets
        from .widgets import alive
        app = QtWidgets.QApplication.instance()
        if app is None:
            return
        for w in app.allWidgets():
            if w.objectName() == "SWDimXpertManager" and alive(w) and hasattr(w, "later"):
                w.later()
    except Exception as _fw_err:
        _fw_log("dimxpertcfg.py:refresh", _fw_err)


def tools():
    """Extra DimXpertManager tool-row entries while on: [(text, command)]."""
    return [("Copy Scheme", COPY_CMD)] if enabled() else []
