# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: a placed revision symbol or stacked balloon opens its PropertyManager on a pick, as the other
symbols do (drawannotedit, symbolpick050).

- Revision Symbol: the Revision Symbol PM on it (the revision letter, the leader); each change redraws it in
  place, at its leader point.
- Stacked Balloon: the Stacked Balloon PM on it (items, stack direction, balloon style and size, quantity and its
  placement and denotation); each change redraws the stack in place. Clicking a component in a view adds its
  balloon to the stack, as when it was made.

Both follow drawannotedit's edit path: the pick opens the PM, OK keeps the changes as one undo step, Cancel takes
them back, and a click off it closes the PM, keeping the changes. One placed before this (no saved settings)
opens nothing, as before.

Before this a placed revision symbol or stacked balloon could not be changed: a pick opened nothing.

On by default. Switch: Preferences parameter "AnnotationSymbolEdit" (Mod/FreeWorks/Drawings)
= True, with drawannotedit's "SymbolPickPM" (its pick path). install() (drawannot calls it when it loads) adds
the two kinds to drawannotedit (KINDS, PANELS, editable, edit_symbol) and has their PMs keep their settings
(drawannotedit.install for RevisionSymbolPanel; StackedBalloonPanel.rebuild wrapped). Neither drawannotedit.py
nor drawtables.py is changed.

Weld symbols: drawannotedit opens its own Weld Symbol PM on a picked weld symbol, and drawweldedit (the SLDDRW
thread, switch WELD_EDIT) opens one from right-click Properties and Edit Feature. When WELD_EDIT is on, a pick goes
to drawweldedit.edit_weld too, so only drawweldedit's edit runs (it redraws through place() and also opens weld
symbols placed before either). With WELD_EDIT off, drawannotedit's path is unchanged. This part needs neither
AnnotationSymbolEdit nor anything else of this module.
"""

import json

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "AnnotationSymbolEdit"
STACK = "SWStackSettings"
REVISION_PANEL = "_fw_RevisionSymbolPanel"       # drawtables' panel, named on drawannot for drawannotedit.PANELS

_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def enabled():
    try:
        return App.ParamGet(PARAM_GROUP).GetBool(PARAM, True)
    except Exception:
        return False


def _stack_settings(obj):
    try:
        return json.loads(getattr(obj, STACK, "") or "{}") if STACK in obj.PropertiesList else {}
    except ValueError:
        return {}


# --------------------------------------------------------------------------- stacked balloons
def keep_stack(panel, s):
    """On a stack just drawn: its PM values, leader point, place and view, so a pick can open the PM on it."""
    from . import drawannotedit as AE
    _sym, tip, at, _items = panel.stack
    data = {"values": AE.capture(panel), "tip": [float(tip[0]), float(tip[1])],
            "at": [float(at[0]), float(at[1])], "view": getattr(getattr(panel, "view", None), "Name", "")}
    if STACK not in s.PropertiesList:
        s.addProperty("App::PropertyString", STACK, "FreeCAD", "Stacked Balloon PM settings it was made with")
    setattr(s, STACK, json.dumps(data))


def _wrap_stack(DA):
    P = DA.StackedBalloonPanel
    rebuild0 = P.rebuild
    if getattr(rebuild0, "_fw_stack_keep", False):
        return

    def rebuild(self, _rebuild0=rebuild0):
        obj = getattr(self, "editing", None)
        if obj is None:
            s = _rebuild0(self)
            if s is not None and enabled():
                try:
                    keep_stack(self, s)
                except Exception as error:
                    _fw_log("drawsymedit keep stack", error)
            return s
        # editing a placed stack: drawn into it (not a new symbol), at its own place
        from . import drawannotedit as AE
        if self.stack is None:
            return None
        _sym, tip, _at, items = self.stack
        at = (float(obj.X), float(obj.Y))
        self.stack = (None, tip, at, items)
        AE._redraw(obj, lambda: _rebuild0(self))
        self.stack = (None, tip, at, list(obj.SWItems))
        self.made = [obj]
        try:
            keep_stack(self, obj)
        except Exception as error:
            _fw_log("drawsymedit keep stack edit", error)
        return obj
    rebuild._fw_stack_keep = True
    P.rebuild = rebuild


def edit_stack(obj, page=None):
    """The Stacked Balloon PM on a placed stack: its settings shown, each change drawn at once."""
    from PySide import QtCore
    from . import drawannot as DA, drawannotedit as AE, drawings as D
    data = _stack_settings(obj)
    if not data:
        return None
    if page is None:
        page = next((o for o in obj.InList if o.TypeId == "TechDraw::DrawPage"), None) or D.active_page()
    if page is None:
        return None
    pn = DA.StackedBalloonPanel(page)
    pn.editing = obj
    pn.made = [obj]
    pn.view = page.Document.getObject(data.get("view", "")) if data.get("view") else None
    controls = AE._controls(pn)
    for _k, w in controls:
        w.blockSignals(True)
    try:
        AE.restore(pn, data.get("values") or {})
        pn.items.setText(", ".join(obj.SWItems))
    finally:
        for _k, w in controls:
            w.blockSignals(False)
    pn.stack = (None, tuple(data["tip"]), (float(obj.X), float(obj.Y)), list(obj.SWItems))
    if getattr(obj, "SWLayer", "") and getattr(pn, "layer", None) is not None:
        pn.layer.setCurrentText(obj.SWLayer)
    message = "Change the stacked balloon's settings, or click components to add balloons, then OK."

    def changed():
        pn._fw_pending = False
        try:
            if pn.typed():
                _sym, tip, at, _items = pn.stack
                pn.stack = (None, tip, at, pn.typed())
            pn.rebuild()
            pn.say(message)
        except Exception as error:
            pn.say("The stack could not be drawn with these settings: %s" % error)

    def later(*_):
        if not getattr(pn, "_fw_pending", False):
            pn._fw_pending = True
            QtCore.QTimer.singleShot(0, changed)
    for _k, w in controls:
        for sig in AE._changed_signals(w):
            sig.connect(later)
    add = pn.sheet_click

    def sheet_click(p):
        """A click on a component adds its balloon; on another annotation or beside the views it goes on to the sheet."""
        from . import drawselfilter as F, drawviews as DV
        if DV.view_at(page, p) is None or any(
                o.TypeId == "TechDraw::DrawViewSymbol" and F.drawn_at(o, p, 1.0) for o in page.Views):
            return False
        return add(p)
    pn.sheet_click = sheet_click
    pn.say(message)
    D.show_picked(pn, obj)
    AE.EDIT[:] = [pn]
    return pn


def weld_edit_on():
    """drawweldedit's switch (the SLDDRW thread's weld symbol edit), when that module is there."""
    try:
        from . import drawweldedit
        return bool(drawweldedit.WELD_EDIT)
    except Exception:
        return False


# --------------------------------------------------------------------------- into drawannotedit
def install(DA):
    if getattr(DA, "_fw_symbol_edit", False):
        return
    from . import drawannotedit as AE, drawtables as DT
    setattr(DA, REVISION_PANEL, DT.RevisionSymbolPanel)
    AE.PANELS["RevisionSymbol"] = REVISION_PANEL
    AE.KINDS = tuple(AE.KINDS) + tuple(k for k in ("RevisionSymbol", "StackedBalloon") if k not in AE.KINDS)
    AE.install(DT.RevisionSymbolPanel)          # keeps its settings when placed (SWPMSettings)
    _wrap_stack(DA)
    editable0, edit0 = AE.editable, AE.edit_symbol

    def editable(obj, _editable0=editable0):
        kind = getattr(obj, "SWAnnotation", "")
        if kind == "StackedBalloon":
            return enabled() and getattr(obj, "TypeId", "") == "TechDraw::DrawViewSymbol" and \
                bool(_stack_settings(obj))
        if kind == "RevisionSymbol" and not enabled():
            return False
        if kind == "WeldSymbol" and weld_edit_on():
            from . import drawweldedit
            return drawweldedit.is_weld(obj)
        return _editable0(obj)

    def edit_symbol(obj, page=None, _edit0=edit0):
        kind = getattr(obj, "SWAnnotation", "")
        if kind == "StackedBalloon":
            return edit_stack(obj, page) if editable(obj) else None
        if kind == "WeldSymbol" and weld_edit_on():
            from . import drawweldedit             # one path: drawweldedit's weld edit when its switch is on
            return drawweldedit.edit_weld(obj, page)
        return _edit0(obj, page)
    AE.editable, AE.edit_symbol = editable, edit_symbol
    DA._fw_symbol_edit = True
