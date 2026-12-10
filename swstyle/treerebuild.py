# SPDX-License-Identifier: LGPL-2.1-or-later
"""treerebuild-050: SolidWorks' rebuild symbol in the FeatureManager tree.

SolidWorks: "Features, parts, and assemblies are preceded by the rebuild symbol when a change has been
made that requires the model to be rebuilt" (FeatureManager Design Tree Conventions). The symbol is the
same traffic light as the Rebuild button and the status bar's rebuild indicator (chrome.RebuildIndicator).

FreeCAD marks a feature that needs a recompute with its own blue arrows ("overlay_recompute", Tree.cpp
DocumentObjectItem::testStatus) at the top right of the row's icon, and marks nothing on the part's row.
FreeWorks showed FreeCAD's mark as it is (rollbackbar.row_icon draws the same one). With this on:

- the mark is SolidWorks' rebuild symbol: an overlay_recompute.svg made from the pack's STANDARD_REBUILD
  picture is put first in Qt's "icons" search path, where FreeCAD's BitmapFactory looks it up
  (pixmapFromSvg: QFileInfo("icons:overlay_recompute.svg")). FreeCAD keeps the pixmap once loaded
  (a static in Tree.cpp), so the switch takes effect at the next start;
- rollbackbar.row_icon draws the same symbol (it loads the mark through mark_pixmap());
- the part's row on top of the tree carries it too while anything in the part needs a rebuild (fmtree).

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/TreeRebuildSymbol (bool, at start).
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


import base64
import os

import FreeCAD as App
from PySide import QtCore, QtGui

PARAM = "TreeRebuildSymbol"
NAME = "overlay_recompute"          # FreeCAD's name for the mark
FAMILY = "STANDARD_REBUILD"         # the pack's rebuild traffic light (chrome.RebuildIndicator)

_state = {"installed": None, "dir": None, "marks": {}, "icons": {}}


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


def _symbol(size):
    """The rebuild symbol as a pixmap of size x size device pixels, or None."""
    try:
        from . import icons
        icon = icons.family(FAMILY)
        if icon is None or icon.isNull():
            return None
        pm = icon.pixmap(size, size)
        return None if pm.isNull() else pm
    except Exception as _fw_err:
        _fw_log("treerebuild.py:symbol", _fw_err)
        return None


def _svg_for(pixmap):
    """An SVG of 10 x 10 units holding the pixmap (FreeCAD's mark size), for BitmapFactory.pixmapFromSvg."""
    buf = QtCore.QBuffer()
    buf.open(QtCore.QIODevice.WriteOnly)
    pixmap.toImage().save(buf, "PNG")
    data = base64.b64encode(bytes(buf.data())).decode("ascii")
    return ('<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
            'width="10" height="10" viewBox="0 0 10 10">'
            '<image x="0" y="0" width="10" height="10" xlink:href="data:image/png;base64,%s"/></svg>\n' % data)


def _folder():
    try:
        base = App.getUserCachePath()
    except Exception:
        base = None
    if not base:
        base = os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "FreeWorks", "treemarks")


def install():
    """At start: with the switch on, FreeCAD's rebuild mark is looked up in our folder first."""
    if _state["installed"] is not None:
        return _state["installed"]
    _state["installed"] = False
    if not enabled():
        return False
    try:
        pm = _symbol(40)
        if pm is None:
            return False
        folder = _folder()
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, NAME + ".svg")
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(_svg_for(pm))
        paths = [p for p in QtCore.QDir.searchPaths("icons") if os.path.normcase(os.path.abspath(p))
                 != os.path.normcase(os.path.abspath(folder))]
        QtCore.QDir.setSearchPaths("icons", [folder] + paths)
        _state["dir"] = folder
        _state["installed"] = True
    except Exception as _fw_err:
        _fw_log("treerebuild.py:install", _fw_err)
    return _state["installed"]


def mark_pixmap(dpr=1.0):
    """The 10 px rebuild symbol for rollbackbar.row_icon, or None while the switch is off."""
    if not _state["installed"]:
        return None
    key = float(dpr)
    pm = _state["marks"].get(key)
    if pm is None:
        src = _symbol(max(10, int(round(10 * key))))
        if src is None:
            return None
        pm = src.scaled(int(round(10 * key)), int(round(10 * key)), QtCore.Qt.KeepAspectRatio,
                        QtCore.Qt.SmoothTransformation)
        pm.setDevicePixelRatio(key)
        _state["marks"][key] = pm
    return pm


def needs_rebuild(doc):
    """Anything in the part needs a rebuild (chrome.RebuildIndicator's test)."""
    if doc is None:
        return False
    try:
        if doc.isTouched():
            return True
        return any("Touched" in o.State for o in doc.Objects if "Invalid" not in o.State)
    except Exception:
        return False


def with_part_mark(icon, doc, size=16):
    """The part row's icon with the rebuild symbol at its top right while the part needs a rebuild."""
    if not _state["installed"] or icon is None or not needs_rebuild(doc):
        return icon
    try:
        key = icon.cacheKey()
        done = _state["icons"].get(key)
        if done is None:
            pm = icon.pixmap(size, size)
            dpr = pm.devicePixelRatio() or 1.0
            out = QtGui.QPixmap(pm.size())
            out.setDevicePixelRatio(dpr)
            out.fill(QtCore.Qt.transparent)
            p = QtGui.QPainter(out)
            p.drawPixmap(0, 0, pm)
            mark = mark_pixmap(dpr)
            if mark is not None:
                p.drawPixmap(size - 10, 0, 10, 10, mark)        # where FreeCAD puts its mark on a feature
            p.end()
            if len(_state["icons"]) > 100:
                _state["icons"].clear()
            done = _state["icons"][key] = QtGui.QIcon(out)
        return done
    except Exception as _fw_err:
        _fw_log("treerebuild.py:part", _fw_err)
        return icon
