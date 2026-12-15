# SPDX-License-Identifier: LGPL-2.1-or-later
"""extrudecallouts-050: the Extrude and Cut-Extrude preview gets SolidWorks' depth callouts at the drag arrows.

SolidWorks' Extrude PropertyManager shows, in the graphics area, a callout beside the handle of each direction
with a Blind depth ("Depth: 10mm"); the value can be clicked and typed there instead of in the PropertyManager,
and the preview follows (SolidWorks Help, "Callouts and Handles": callouts show a feature's values in the
graphics area and some can be edited in place). FreeWorks' Extrude and Cut pages had the grey drag arrows
(Direction 1 and Direction 2) and their ruler, but no callout: the depth could only be read and typed in the
panel's Depth field.

With this on, while an Extrude or Cut page is open:
- each direction whose End Condition is Blind (Mid Plane too: its whole depth) has a callout at its drag arrow,
  "Depth: <the depth>", in the document's length unit as the panel shows it;
- typing in a callout sets that direction's Depth field (the panel stays in charge of the feature and its Undo
  step), and the preview follows;
- an End Condition with no depth (Through All, Up To ...) has no arrow and no callout; while an arrow is being
  dragged its callout is hidden (the ruler and the arrow's own value show the depth then);
- the callouts go with the page.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/ExtrudeDepthCallouts (bool; the next Extrude
or Cut page).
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

PARAM = "ExtrudeDepthCallouts"
ATTR = "_fw_depth_callouts"         # the Arrows' {side: Callout}
NAME = "SWExtrudeDepthCallout"
LABEL = "Depth"


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


def _filletpm():
    from . import filletpm
    return filletpm


def install(arrows):
    """extrudepm.Arrows.__init__: the callouts follow the arrows while the page is open (switch on)."""
    if not enabled():
        return False
    try:
        from PySide import QtCore
        setattr(arrows, ATTR, {})
        timer = QtCore.QTimer(arrows)
        timer.timeout.connect(lambda: update(arrows))
        timer.start(120)
        arrows._fw_callout_timer = timer
        return True
    except Exception as _fw_err:
        _fw_log("extrudecallouts.py:install", _fw_err)
        return False


def depth_of(arrow):
    """(the depth, its anchor) of an arrow with a Blind depth, else None."""
    target = getattr(arrow, "target", None)
    if target is None:
        return None
    feat, prop, base = target[0], target[1], target[2]
    try:
        return float(getattr(feat, prop).Value), base
    except Exception as _fw_err:
        _fw_log("extrudecallouts.py:depth", _fw_err)
        return None


def set_depth(arrow, value):
    """A callout typed: that direction's Depth field (rawValue, as a drag of the arrow sets it)."""
    if value is None or value <= 0:
        return False
    spin = arrow.spin()
    if spin is None:
        return False
    spin.setProperty("rawValue", float(value))
    return True


def update(arrows):
    """Each arrow's callout: shown with its depth at the arrow, or gone."""
    have = getattr(arrows, ATTR, None)
    if have is None:
        return
    if not enabled():
        remove(arrows)
        return
    if have:
        # A replaced viewport destroys its child editors before the task
        # panel stops polling. Rebuild both sides as they share one timer.
        alive = _filletpm().alive
        if any(not alive(c) for c in have.values()):
            for c in have.values():
                if alive(c):
                    _drop(c)
            have.clear()
    for arrow in getattr(arrows, "arrows", []):
        got = None if getattr(arrow, "drag", None) is not None else depth_of(arrow)
        c = have.get(arrow.side)
        if got is None:
            if c is not None:
                c.set_rows([], None)
            continue
        if c is None:
            c = _make(arrows, arrow)
            if c is None:
                continue
            have[arrow.side] = c
        c.set_rows([(LABEL, got[0], "mm", lambda v, a=arrow: set_depth(a, v))], got[1])
        for _label, edit in c.rows:
            edit.setObjectName("%sValue%d" % (NAME, arrow.side))


def _make(arrows, arrow):
    fp = _filletpm()
    parent = fp._view_widget()
    if parent is None:
        return None
    c = fp.Callout(arrows, parent, getattr(arrows, ATTR, {}).values())
    c.setObjectName(NAME)
    c.setProperty("fw_side", arrow.side)
    c.setStyleSheet(c.styleSheet().replace("SWFilletCallout", NAME))
    return c


def _drop(c):
    try:
        if not _filletpm().alive(c):
            return
        for _label, edit in c.rows:
            edit.blockSignals(True)     # a value being typed would end on hide and call back
        c.timer.stop()
        c.hide()
        c.deleteLater()
    except Exception as _fw_err:
        _fw_log("extrudecallouts.py:drop", _fw_err)


def remove(arrows):
    """extrudepm.Arrows.stop (the page closes): the callouts go."""
    try:
        t = getattr(arrows, "_fw_callout_timer", None)
        if t is not None:
            t.stop()
    except Exception as _fw_err:
        _fw_log("extrudecallouts.py:timer", _fw_err)
    have = getattr(arrows, ATTR, None) or {}
    gone = list(have.values())
    have.clear()
    for c in gone:
        _drop(c)
