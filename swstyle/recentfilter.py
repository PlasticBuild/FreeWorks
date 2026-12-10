# SPDX-License-Identifier: LGPL-2.1-or-later
"""recentfilter-050: the Recent Documents lists get SolidWorks' quick filter (Parts, Assemblies, Drawings),
and Browse Recent Documents (R) gets the right-click menu the Welcome dialog's list has.

SolidWorks 2019: the recent documents list "up to 100 of your recently opened documents", "each document
is displayed with its own preview", and "the new 'quick filter' can be used to refine the list by
displaying only parts, assemblies or drawings"; recent items can be removed (Javelin, "SOLIDWORKS 2019
Recent Documents dialog box improvements", 2018). FreeWorks' Welcome dialog (Recent tab) and Browse Recent
Documents listed every recent document with no way to show one kind only, and the R panel had no
right-click menu (no Remove from List, no Open File Location).

With this on:
- Welcome dialog > Recent > Documents and Browse Recent Documents (Documents tab) have three toggle buttons
  above the thumbnails: Parts, Assemblies, Drawings. With none pressed every document shows; with some
  pressed only those kinds show (a FreeCAD document's kind is read from the file without opening it; a
  SOLIDWORKS file goes by its extension; other files, STEP and the like, count as parts). Pinned
  documents are filtered the same way. The buttons pressed are kept for the next time.
- Browse Recent Documents: right-click a document for Open, Pin / Unpin, Remove from List and Open File
  Location, as in the Welcome dialog.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/RecentQuickFilter (bool; the next time
the list opens).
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

PARAM = "RecentQuickFilter"
KINDS_PARAM = "RecentQuickFilterKinds"
KINDS = (("part", "Parts"), ("assembly", "Assemblies"), ("drawing", "Drawings"))
BY_EXTENSION = {".sldprt": "part", ".prtdot": "part", ".sldasm": "assembly", ".asmdot": "assembly",
                ".slddrw": "drawing", ".drwdot": "drawing", ".dxf": "drawing", ".dwg": "drawing", ".pdf": "drawing"}
FLAG = "_fw_quick_filter"        # set on a list that has the buttons


def _p():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks")


def enabled():
    try:
        return _p().GetBool(PARAM, False)
    except Exception:
        return False


def chosen():
    """The kinds pressed ("" = none: every document shows)."""
    try:
        text = _p().GetString(KINDS_PARAM, "")
    except Exception:
        text = ""
    names = [k for k, _l in KINDS]
    return [k for k in text.split(",") if k in names]


def set_chosen(kinds):
    names = [k for k, _l in KINDS]
    try:
        _p().SetString(KINDS_PARAM, ",".join(k for k in names if k in kinds))
    except Exception as _fw_err:
        _fw_log("recentfilter.py:set", _fw_err)


def kind_of(path):
    """part / assembly / drawing for a recent document."""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".fcstd":
        try:
            from . import fcstdinfo
            k = fcstdinfo.kind(path)
            if k:
                return k
        except Exception as _fw_err:
            _fw_log("recentfilter.py:kind", _fw_err)
        return "part"               # missing or unreadable: listed with the parts
    return BY_EXTENSION.get(ext, "part")


def keep(path, kinds=None):
    """True when the document shows under the quick filter (switch off or no button pressed: all)."""
    if not enabled():
        return True
    kinds = chosen() if kinds is None else kinds
    return not kinds or kind_of(path) in kinds


def keep_on(widget, path):
    """keep() for a list that has the buttons; a list without them shows everything."""
    return keep(path) if getattr(widget, FLAG, False) else True


def add_row(layout, lst, refill, prefix):
    """The Parts / Assemblies / Drawings toggle buttons, added to layout above lst; refill() is called when
    one is pressed. None while the switch is off."""
    if not enabled():
        return None
    try:
        from PySide import QtWidgets
        row = QtWidgets.QWidget()
        row.setObjectName(prefix + "QuickFilter")
        h = QtWidgets.QHBoxLayout(row)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(QtWidgets.QLabel("Show:"))
        row.buttons = {}
        on = chosen()
        for kind, label in KINDS:
            b = QtWidgets.QToolButton(row)
            b.setObjectName(prefix + "QuickFilter" + label)
            b.setText(label)
            b.setCheckable(True)
            b.setAutoRaise(True)
            b.setChecked(kind in on)
            b.setToolTip("Show only %s (none pressed: every document)" % label.lower())
            b.toggled.connect(lambda _on, r=row: (set_chosen([k for k, bb in r.buttons.items() if bb.isChecked()]),
                                                  refill()))
            row.buttons[kind] = b
            h.addWidget(b)
        h.addStretch(1)
        layout.addWidget(row)
        setattr(lst, FLAG, True)
        return row
    except Exception as _fw_err:
        _fw_log("recentfilter.py:row", _fw_err)
        return None


# ---------------------------------------------------------------- Browse Recent Documents' right-click
def panel_menu(panel, pos, run=True):
    """recentdocs.RecentPanel: the right-click menu on a document tile (None off a tile, on Folders, or off)."""
    if not enabled():
        return None
    try:
        from PySide import QtCore, QtGui, QtWidgets
        from . import recentdocs
        if panel.tabs.currentIndex() != 0:
            return None
        item = panel.list.itemAt(pos)
        path = item.data(QtCore.Qt.UserRole) if item is not None else None
        if not path:
            return None
        m = QtWidgets.QMenu(panel)
        m.setObjectName("SWRecentDocumentMenu")
        if os.path.isfile(path):
            m.addAction("Open", lambda: panel._open(item))
        pinned = path in recentdocs.pinned(recentdocs.PIN_DOCS)
        m.addAction("Unpin" if pinned else "Pin", lambda: (recentdocs.toggle_pin(path, recentdocs.PIN_DOCS), panel.fill()))
        m.addAction("Remove from List", lambda: (forget(path), panel.fill()))
        folder = os.path.dirname(path)
        if os.path.isdir(folder):
            m.addAction("Open File Location",
                        lambda: QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(folder)))
        if run:
            m.exec(panel.list.viewport().mapToGlobal(pos))
        return m
    except Exception as _fw_err:
        _fw_log("recentfilter.py:menu", _fw_err)
        return None


def forget(path):
    """Remove from List: off the pins and off FreeCAD's recent list."""
    from . import recentdocs
    recentdocs.set_pinned([p for p in recentdocs.pinned(recentdocs.PIN_DOCS) if p != path], recentdocs.PIN_DOCS)
    recentdocs.remove_recent(path)
