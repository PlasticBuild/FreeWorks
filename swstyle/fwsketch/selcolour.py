# SPDX-License-Identifier: LGPL-2.1-or-later
"""A picked sketch entity turns light blue while the sketch is edited (SolidWorks): the Sketcher
draws picked lines in View > SelectionColor, the dark blue picked faces want, which on an under
defined (blue) line hardly shows. While a sketch is in edit, SelectionColor is the look's
SketchSelectionColor; it goes back when the edit ends (and at start-up, if FreeCAD stopped
while a sketch was open)."""
from .. import editobj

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
import FreeCADGui as Gui

VIEW = "User parameter:BaseApp/Preferences/View"
KEPT = "FreeWorksSelectionColorOutsideSketch"
DEFAULT = 0x53A9FFFF
ON_DARK = 0x60E6FFFF             # beside the light blue that lines have on a dark background, DEFAULT hardly shows


def _p():
    return App.ParamGet(VIEW)


def picked():
    """The colour of a picked line in an open sketch, as FreeCAD keeps colours. The look's own light blue gives way to a
    lighter one where the sketch's lines are drawn in nearly the same colour; one chosen in Options stays."""
    p = _p()
    want = p.GetUnsigned("SketchSelectionColor", DEFAULT)
    line = p.GetUnsigned("EditedEdgeColor", 0x0000FFFF)
    if want == DEFAULT and sum(abs((want >> s & 255) - (line >> s & 255)) for s in (24, 16, 8)) < 120:
        return ON_DARK
    return want


def swap_in():
    p = _p()
    want = picked()
    now = p.GetUnsigned("SelectionColor", 0x1CAD1CFF)
    if p.GetBool(KEPT + "Set", False):
        if now != want and now not in (DEFAULT, ON_DARK):          # changed in Options while a sketch was open: that is the new one
            p.SetUnsigned(KEPT, now)
    else:
        p.SetUnsigned(KEPT, now)
        p.SetBool(KEPT + "Set", True)
    if now != want:
        p.SetUnsigned("SelectionColor", want)


def swap_out():
    p = _p()
    if not p.GetBool(KEPT + "Set", False):
        return
    p.SetUnsigned("SelectionColor", p.GetUnsigned(KEPT, 0x0058C0FF))
    # cleaninstall-1120: outside a sketch nothing of FreeWorks stays in FreeCAD's View settings
    p.RemUnsigned(KEPT)
    p.RemBool(KEPT + "Set")


class _Watch:
    def slotInEdit(self, vp):
        try:
            if editobj.derived(vp, "Sketcher::SketchObject"):
                swap_in()
        except Exception as _fw_err:
            _fw_log("fwsketch/selcolour.py:60", _fw_err)

    def slotResetEdit(self, vp):
        try:
            if editobj.derived(vp, "Sketcher::SketchObject"):
                swap_out()
                doc = editobj.of(vp).Document
                from PySide import QtCore as _qc
                _qc.QTimer.singleShot(0, lambda: _prune(doc))
        except Exception as _fw_err:
            _fw_log("fwsketch/selcolour.py:70", _fw_err)


def _prune(doc):
    """Silhouette edges picked in the sketch but never used go (fwsketch/silhouette.py)."""
    from .. import teardown
    if not teardown.doc_alive(doc):
        return
    try:
        from . import silhouette
        silhouette.prune(doc)
    except Exception as _fw_err:
        _fw_log("fwsketch/selcolour.py:79", _fw_err)


_watch = []


def start():
    if _watch:
        return
    try:
        gdoc = Gui.ActiveDocument
        vp = gdoc.getInEdit() if gdoc else None
        sketching = vp is not None and editobj.derived(vp, "Sketcher::SketchObject")
    except Exception:
        sketching = False
    if sketching:
        swap_in()
    else:
        swap_out()          # FreeCAD stopped while a sketch was open: put the colour back
    w = _Watch()
    Gui.addDocumentObserver(w)
    _watch.append(w)
