# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: picking an empty predefined view shows its Drawing View PM with Insert Model at the top: the open
parts and assemblies and Browse...; a pick there puts that model in the view, and in the views projected from it
(as Make Drawing does with a template's predefined views). OK keeps it, Cancel takes it out (one undo step with
the PM's other changes).

FreeWorks made empty predefined views (Predefined View with "Insert a model now" off) but nothing filled them
afterwards (only Replace Model, under another name). Off by default until the PC check passes: Preferences
parameter "PredefinedInsertModel" (Mod/FreeWorks/Drawings) = True.
"""

import types

import FreeCAD as App
from PySide import QtWidgets

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "PredefinedInsertModel"
TITLE = "Insert Model"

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
        return App.ParamGet(PARAM_GROUP).GetBool(PARAM, False)
    except Exception:
        return False


def empty_predefined(v):
    """True for a predefined view with no model in it yet."""
    if not getattr(v, "SWPredefined", False) or not v.isDerivedFrom("TechDraw::DrawViewPart"):
        return False
    return not list(getattr(v, "XSource", []) or []) and not list(getattr(v, "Source", []) or [])


def insert(v, source):
    """source's model into predefined view v and the views projected from it. Returns the views filled."""
    from . import drawings as D, drawlayout
    if not D.saved_source(source, v.Document):
        return []
    return drawlayout.replace_model([v], source)


def extend(panel):
    """The Insert Model group on the Drawing View PM of an empty predefined view (panel: drawselect's)."""
    from . import drawings as D
    v = panel.view
    if not enabled() or not empty_predefined(v):
        return None
    panel.browse = types.MethodType(D._SourcePick.browse, panel)
    panel.source = types.MethodType(D._SourcePick.source, panel)
    D._SourcePick.source_group(panel)
    box = panel.sources.parentWidget()
    while not isinstance(box, QtWidgets.QGroupBox) and box is not None:
        box = box.parentWidget()
    if box is not None:
        box.setTitle(TITLE)
        box.setObjectName("SWViewPMInsertModel")
        panel.lay.removeWidget(box)
        panel.lay.insertWidget(0, box)          # SolidWorks: first, above Reference Configuration
    note = QtWidgets.QLabel("", panel.sources.parentWidget())
    note.setObjectName("SWViewPMInsertModelNote")
    note.setWordWrap(True)
    note.hide()
    panel.sources.parentWidget().layout().addWidget(note)
    panel.sources.setCurrentRow(-1)             # nothing in it until a model is picked (no fill on opening)
    panel.filled = []

    def picked(*_):
        src = panel.source()
        if src is None:
            return
        done = []

        def fill():
            done.extend(insert(v, src))
        panel.change(fill)
        if done:
            panel.filled = [o.Name for o in done]
            if box is not None:
                box.hide()                      # filled: nothing more to insert (no dead control)
        else:
            note.setText("%s could not be put in the view: save it first." % src.Label)
            note.show()
    panel.sources.currentItemChanged.connect(picked)
    return box
