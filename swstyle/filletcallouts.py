# SPDX-License-Identifier: LGPL-2.1-or-later
"""filletcallouts-050: a Multi Radius Fillet shows a callout on every item, as SolidWorks does.

SolidWorks' Fillet PropertyManager with Multi Radius Fillet ticked puts a radius callout on each picked edge, face
or loop in the graphics area ("Radius: 5mm" on one, "Radius: 8mm" on the next), and each one can be clicked and
typed into to set that item's own radius. FreeWorks' Fillet page kept a radius per item, but only one callout, on
the last picked item and showing the radius of the item highlighted in Items To Fillet: the other items' radii
could only be seen and changed by clicking their rows one at a time.

With this on, while Multi Radius Fillet is ticked and two or more items are picked:
- every item has its own callout, "Radius: <its radius>", at the middle of its (first) edge;
- typing in an item's callout sets that item's radius (the R field follows when that item is the highlighted row)
  and the preview is redone;
- the single callout of the page is not shown then (it would repeat one of them).
One item, Multi Radius Fillet off, Asymmetric or a conic profile: the page's own callout, as before.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/FilletItemCallouts (bool; the next preview).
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

PARAM = "FilletItemCallouts"
ATTR = "_fw_item_callouts"          # the panel's {item: Callout}


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


def wanted(panel):
    """A callout per item: switch on, a Multi Radius Fillet (not asymmetric) with two items or more."""
    if not enabled():
        return False
    try:
        if not hasattr(panel, "multi_radius") or not panel.multi_radius():
            return False
        if hasattr(panel, "asymmetric") and panel.asymmetric():
            return False
        return len([s for s in panel.items if s]) >= 2
    except Exception as _fw_err:
        _fw_log("filletcallouts.py:wanted", _fw_err)
        return False


def radius_of(panel, sub):
    return float(panel.radii.get(sub, panel.radius.value()))


def set_radius(panel, sub, value):
    """An item's callout typed: that item's radius (the R field too when it is the highlighted row)."""
    if value is None or value <= 0:
        return
    panel.radii[sub] = float(value)
    try:
        if panel._highlighted() == sub:
            panel.radius.blockSignals(True)
            panel.radius.setValue(float(value))
            panel.radius.blockSignals(False)
    except Exception as _fw_err:
        _fw_log("filletcallouts.py:highlighted", _fw_err)
    panel.update()


def _anchor(panel, sub):
    try:
        edges = panel._edges_of_items_for(sub)
        if edges:
            e = edges[0]
            return e.valueAt((e.FirstParameter + e.LastParameter) / 2.0)
    except Exception as _fw_err:
        _fw_log("filletcallouts.py:anchor", _fw_err)
    return None


def update(panel):
    """DressUpPanel's preview, after the page's callout is set: the callouts of the items."""
    main = getattr(panel, "callout", None)
    have = getattr(panel, ATTR, None)
    if have is None:
        have = {}
        setattr(panel, ATTR, have)
    if main is None or not wanted(panel):
        remove(panel)
        return False
    items = [s for s in panel.items if s]
    for sub in list(have):
        if sub not in items:
            _drop(have.pop(sub))
    cls = type(main)
    parent = main.parentWidget()
    for i, sub in enumerate(items):
        c = have.get(sub)
        if c is None:
            c = cls(panel, parent)
            c.setObjectName("SWFilletItemCallout")
            c.setStyleSheet(main.styleSheet().replace("SWFilletCallout", "SWFilletItemCallout"))
            have[sub] = c
        c.setProperty("fw_item", sub)
        c.set_rows([("Radius", radius_of(panel, sub), "mm", lambda v, s=sub: set_radius(panel, s, v))],
                   _anchor(panel, sub))
        for _label, edit in c.rows:
            edit.setObjectName("SWFilletItemCalloutValue%d" % (i + 1))
    main.set_rows([], None)         # the page's single callout would repeat one of them
    return True


def _drop(c):
    try:
        for _label, edit in c.rows:
            edit.blockSignals(True)     # a value being typed would end on hide and call back in here
        c.timer.stop()
        c.hide()
        c.deleteLater()
    except Exception as _fw_err:
        _fw_log("filletcallouts.py:drop", _fw_err)


def remove(panel):
    """The page closes (or the item callouts are not wanted now): they go."""
    have = getattr(panel, ATTR, None) or {}
    gone = list(have.values())
    have.clear()
    for c in gone:
        _drop(c)
