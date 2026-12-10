# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: dimensions keep a link to the Style they were given, and updating the style updates them.

In SolidWorks a style chosen in the Dimension PM's Style list is linked to the dimensions it went on. Add or Update
a Style with the name of an existing style asks what to do with the annotations linked to it: "Update all
annotations linked to this style" (they all take the new settings) or "Break all links to this style" (they keep
their look, unlinked). Here a style was only a set of values copied into the PM once: updating it changed
nothing already placed, and nothing remembered which dimensions used it.

On:
- Choosing a style in the Dimension PM's Style list (one dimension, or many picked together) links each of them to
  it (SWStyleLink: the style's name).
- Add or Update a Style with an existing name, then asks (as SolidWorks): Update all annotations linked to this
  style, or Break all links to this style. Update: every other dimension of the drawing linked to it takes the new
  settings, each through its own Dimension PM (built hidden, so its own rules apply), in the same undo step as the
  PM's edit. Break: their links are taken off; they keep their look.
- Delete a style: its links are taken off (SolidWorks: the annotations keep their look).
- <NONE> / Default in the Style list leaves the dimensions unlinked.

Off by default until the PC check passes: Preferences parameter "DimensionStyleLinks" (Mod/FreeWorks/Drawings) =
True, read live. install() (drawannot calls it when it loads) wraps drawpmparts' _apply_style and _style_action.
"""

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "DimensionStyleLinks"
LINK = "SWStyleLink"
KIND = "Dimension"
OWN = ("SWDimName", "SWDimValue", "SWDimOverride", "SWDimOverrideValue")
UPDATE, BREAK = "Update all annotations linked to this style", "Break all links to this style"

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


def set_link(o, name):
    if not name:
        if LINK in o.PropertiesList:
            o.removeProperty(LINK)
        return
    if LINK not in o.PropertiesList:
        o.addProperty("App::PropertyString", LINK, "FreeCAD", "the dimension style it is linked to")
        try:
            o.setPropertyStatus(LINK, "Hidden")
        except Exception as error:
            _fw_log("drawstylelink hide", error)
    if getattr(o, LINK) != name:
        setattr(o, LINK, name)


def linked(doc, name, skip=()):
    names = set(o.Name for o in skip)
    return [o for o in doc.Objects if o.TypeId == "TechDraw::DrawViewDimension" and
            getattr(o, LINK, "") == name and o.Name not in names]


def _targets(panel):
    return list(getattr(panel, "made_all", None) or [getattr(panel, "dim", None)])


def ask(name, count):
    """UPDATE or BREAK (SolidWorks' question when a linked style is updated); None: cancelled."""
    from . import drawpmparts as P
    got = P.ASK.pop("style_update", None)
    if got is not None:
        return {"update": UPDATE, "break": BREAK}.get(got, got)
    import FreeCADGui as Gui
    from PySide import QtWidgets
    box = QtWidgets.QMessageBox(Gui.getMainWindow())
    box.setWindowTitle("Add or Update a Style")
    box.setText("%d annotation%s linked to the style \"%s\"." % (count, " is" if count == 1 else "s are", name))
    up = box.addButton(UPDATE, QtWidgets.QMessageBox.AcceptRole)
    br = box.addButton(BREAK, QtWidgets.QMessageBox.DestructiveRole)
    box.addButton(QtWidgets.QMessageBox.Cancel)
    box.setDefaultButton(up)
    box.exec()
    return UPDATE if box.clickedButton() is up else BREAK if box.clickedButton() is br else None


def update_linked(panel, dims, vals):
    """Each dimension takes the style's values through its own Dimension PM, built hidden, its changes joining the
    open edit's undo step (one is opened when none is)."""
    from . import drawdimpm as DP, drawpmparts as P
    doc = panel.doc
    own = not getattr(panel, "started", False)
    if own:
        doc.openTransaction("Update Style")
    vals = {k: v for k, v in vals.items() if k not in OWN}      # a dimension's own name and value never travel
    done = 0
    try:
        for d in dims:
            try:
                pn = DP.DimensionPanel(d)
                pn.started = True                 # its changes go into the open transaction
                P.restore(pn, vals)
                pn.closing = True                 # never ends that transaction itself
                pn.form.deleteLater()
                done += 1
            except Exception as error:
                App.Console.PrintWarning("FreeCAD: style update %s: %s\n" % (d.Label, error))
    finally:
        if own:
            doc.commitTransaction()
    doc.recompute()
    return done


def install(DA):
    from . import drawpmparts as P
    if getattr(P, "_fw_style_links", False):
        return
    apply0, action0 = P._apply_style, P._style_action

    def _apply_style(panel, kind, _apply0=apply0):
        out = _apply0(panel, kind)
        if kind == KIND and enabled():
            name = panel.style_list.currentText()
            for o in _targets(panel):
                try:
                    set_link(o, "" if name == P.NONE_STYLE else name)
                except Exception as error:
                    _fw_log("drawstylelink link", error)
        return out

    def _style_action(panel, kind, key, _action0=action0):
        if kind != KIND or not enabled():
            return _action0(panel, kind, key)
        lst = panel.style_list
        before = lst.currentText()
        old = dict(P.styles(panel.doc, kind))
        out = _action0(panel, kind, key)
        name = lst.currentText()
        try:
            new = P.styles(panel.doc, kind).get(name)
            if key == "Add" and name != P.NONE_STYLE and new is not None and new != old.get(name):
                mine = _targets(panel)
                others = linked(panel.doc, name, mine)
                if name in old and others:
                    how = ask(name, len(others))
                    if how == UPDATE:
                        update_linked(panel, others, P.styles(panel.doc, kind)[name])
                    elif how == BREAK:
                        for o in others:
                            set_link(o, "")
                for o in mine:
                    set_link(o, name)            # the style made or updated from these: linked to them
            elif key == "Delete" and before != P.NONE_STYLE:
                for o in linked(panel.doc, before):
                    set_link(o, "")
            elif key == "Default":
                for o in _targets(panel):
                    set_link(o, "")
        except Exception as error:
            _fw_log("drawstylelink action", error)
        return out

    P._apply_style, P._style_action = _apply_style, _style_action
    P._fw_style_links = True
