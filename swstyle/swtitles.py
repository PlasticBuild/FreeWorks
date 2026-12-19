# SPDX-License-Identifier: LGPL-2.1-or-later
"""sidebyside-050 r3: a document window's title bar names the window as SolidWorks does.

SolidWorks (our side-by-side video, 2026-12-04): a restored document window's title is the document's
name, "Sketch4 of Part1 *" while a sketch of it is edited, ":1" / ":2" when the document has more than one
window (Window > New Window), and " *" when it has changes. FreeCAD's own title ("Part1 : 1[*]") is left
untouched on the window (other code reads it); only the text painted in the title bar changes
(docbuttons._TitleStyle asks text()).

The inactive window's title bar is already greyed by docbuttons._TitleStyle (pane colour, dimmed text).

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/SWWindowTitles (bool).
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


import os

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtWidgets

PARAM = "SWWindowTitles"
SHOWN = "fwSWTitle"         # the title last painted, kept on the sub-window to repaint on a change


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


def _area():
    try:
        return Gui.getMainWindow().findChild(QtWidgets.QMdiArea)
    except Exception:
        return None


def _sub_of(widget):
    w = widget
    while w is not None and not isinstance(w, QtWidgets.QMdiSubWindow):
        try:
            w = w.parentWidget()
        except Exception:
            return None
    return w


def _doc_name(doc):
    """SolidWorks shows the file name without its extension once saved, else the document's name."""
    try:
        if doc.FileName:
            return os.path.splitext(os.path.basename(doc.FileName))[0]
        return doc.Label
    except Exception:
        return None


def _in_edit(doc):
    """The label of the object of doc that is in edit (a sketch, a feature), or None."""
    try:
        gdoc = Gui.getDocument(doc.Name)
        vp = gdoc.getInEdit() if gdoc is not None else None
        obj = getattr(vp, "Object", None)
        return obj.Label if obj is not None else None
    except Exception:
        return None


def title_for(sub, subs=None):
    """The SolidWorks title for a document window, or None when it is not a document's window."""
    try:
        from . import windowmenu
        if windowmenu.sheet_windows_sw():
            sheet = windowmenu._sheet_name(sub, "")
            if sheet is not None:
                return sheet        # sheetwin r1: "Draw1 - Sheet1 *", never ":1" / ":2" (read sheetwindow 1)
        doc = windowmenu.document_of(sub)
        if doc is None:
            return None
        name = _doc_name(doc)
        if not name:
            return None
        if subs is None:
            area = _area()
            subs = list(area.subWindowList()) if area is not None else [sub]
        same = [s for s in subs if windowmenu.document_of(s) is doc and not s.property(windowmenu.EXTRA)]
        if len(same) > 1 and sub in same:
            name += ":%d" % (same.index(sub) + 1)
        edited = _in_edit(doc)
        if edited:
            name = "%s of %s" % (edited, name)
        name += windowmenu.read_only_mark(doc)
        if Gui.getDocument(doc.Name).Modified:
            name += " *"
        return name
    except Exception as _fw_err:
        _fw_log("swtitles.py:title", _fw_err)
        return None


def text(widget, fallback):
    """docbuttons._TitleStyle asks this for the text to paint in a document window's title bar."""
    if not enabled():
        return fallback
    sub = _sub_of(widget)
    if sub is None:
        return fallback
    return title_for(sub) or fallback


def tick():
    """activewin's layout tick: a window whose SolidWorks title changed (edit started or ended, a change
    made, a second window opened) repaints its title bar."""
    area = _area()
    if area is None:
        return
    on = enabled()
    try:
        subs = list(area.subWindowList())
        for sub in subs:
            want = (title_for(sub, subs) or "") if on else ""
            if (sub.property(SHOWN) or "") != want:
                sub.setProperty(SHOWN, want)
                sub.update()
    except Exception as _fw_err:
        _fw_log("swtitles.py:tick", _fw_err)
