# SPDX-License-Identifier: LGPL-2.1-or-later
"""The configuration of the forming tool a Form Tool Feature presses in.

The tool's part can have configurations (a dimple in three sizes). SolidWorks' page lists them, and two features can use
two of them at once. The tool's own document stays as it is: another configuration than the one it shows is read from a
copy in a hidden working document, and only again when the tool changed (ToolStamp).
"""
import hashlib

import FreeCAD as App

from . import scratchdoc

GROUP = "Forming Tool"
VALUES = ("App::PropertyFloat", "App::PropertyLength", "App::PropertyDistance", "App::PropertyAngle", "App::PropertyBool",
          "App::PropertyInteger", "App::PropertyEnumeration", "App::PropertyVector", "App::PropertyVectorList",
          "App::PropertyPlacement", "App::PropertyLink", "App::PropertyLinkSub")


def add_props(obj):
    if "ToolConfiguration" not in obj.PropertiesList:
        obj.addProperty("App::PropertyString", "ToolConfiguration", GROUP,
                        "The forming tool's configuration (empty: the one its part shows)")
        obj.addProperty("App::PropertyString", "ToolStamp", GROUP, "The forming tool as it was read")
        obj.setEditorMode("ToolConfiguration", 1)
        obj.setEditorMode("ToolStamp", 2)


def names(tool):
    from . import configmanager     # not at the top: this file is loaded while FreeCAD starts, before the window
    t = configmanager.table(tool.Document) if tool is not None else None
    return t.names() if t is not None else []


def active(tool):
    from . import configmanager     # not at the top: this file is loaded while FreeCAD starts, before the window
    t = configmanager.table(tool.Document) if tool is not None else None
    return (t.active() or "") if t is not None else ""


def _stamp(body, table, name):
    """Changes with anything in the tool that can change its shape in configuration name."""
    row = table.row_of(name)
    text = [name] + [table.sheet.getContents("%s%d" % (c, row)) for c in table.columns()]
    for o in body.Group:
        text.append(o.Name)
        for prop in sorted(o.PropertiesList):
            if o.getTypeIdOfProperty(prop) in VALUES and prop not in ("Shape", "Visibility"):
                text.append("%s=%s" % (prop, getattr(o, prop)))
        if o.TypeId == "Sketcher::SketchObject":
            text += ["%s %s" % (c.Name, c.Value) for c in o.Constraints] + [str(g) for g in o.Geometry]
    return hashlib.md5("\n".join(str(x) for x in text).encode()).hexdigest()


def _bad(obj):
    """obj failed, or its result is marked as wrong: nobody sees that mark in the hidden working document."""
    if "Invalid" in obj.State:
        return True
    if not obj.TypeId.startswith("PartDesign::") or obj.TypeId == "PartDesign::Body":
        return False
    from . import importcheck, wildface
    # on an imported solid the mark comes a moment later: refusal() looks at once
    return bool(importcheck.text(obj) or importcheck.refusal(obj) or wildface.fault(obj))


def read(tool, body, name, stamp=""):
    """(the forming tool feature in its configuration name, a function to call when it was read, its stamp), or
    (None, None, stamp) when it is still the one stamp stands for. Nothing (ValueError) when it has no such
    configuration."""
    from . import configmanager, suppress     # not at the top: this file is loaded while FreeCAD starts, before the window
    table = configmanager.table(tool.Document)
    if not name or table is None or name == table.active():
        return tool, lambda: None, ""
    if name not in table.names():
        raise ValueError("The forming tool has no configuration %s." % name)
    now = _stamp(body, table, name)
    if now == stamp:
        return None, None, stamp
    shown = App.ActiveDocument
    work = scratchdoc.new("FormToolConfiguration")

    def close():
        App.closeDocument(work.Name)
        if shown is not None and shown.Name in App.listDocuments():
            App.setActiveDocument(shown.Name)
    try:
        work.UndoMode = 0
        work.copyObject(body, True)
        copy = configmanager.table(work)
        picks = suppress._picks_now(work)
        held = configmanager._suppress_first(copy, name)
        setattr(copy.sheet, copy.prop, name)
        work.recompute()
        configmanager._suppress_last(copy, held)
        if held:
            suppress._picks_again(work, picks)
        from . import smformingtool
        made = next(o for o in work.Objects if smformingtool.is_forming_tool(o))
        was = {o.Name for o in tool.Document.Objects if _bad(o)}
        needs = {o.Name for o in made.OutListRecursive}
        # a sketch that lost its face stops the rest: the forming tool would still have the shape of the configuration shown
        if any(_bad(o) and (o.Name not in was or o.Name in needs and "Invalid" in o.State) for o in work.Objects):
            raise ValueError("The forming tool cannot be made in its configuration %s. Show that configuration in the "
                             "forming tool's own file and save the file." % name)
        return made, close, now
    except Exception:
        close()
        raise
