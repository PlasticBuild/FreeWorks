# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: picking a center mark on the sheet opens the Center Mark PropertyManager on that mark. Mark size,
Extended lines, Centerline font, Use document defaults, Angle and Layer change the mark as they are set; OK keeps
them, Cancel takes them back (one undo step), a click off it closes the PM keeping them.

On by default. Switch: Preferences parameter "CenterMarkPickPM" (Mod/FreeWorks/Drawings) = True.

Center marks made by the Center Mark command and its auto inserts (rows of the view's SWCenterMarkAnchors). The
PM's insert groups (Manual Insert Options, Auto Insert) are hidden while a placed mark is edited: they add marks,
so they would act on something else (no dead controls). A mark on a SOLIDWORKS drawing that was opened is not one
of these (its center marks are saved natively, a separate path).
"""

import FreeCAD as App

from . import cosmeticsafe
from PySide import QtCore, QtWidgets

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "CenterMarkPickPM"
EDIT = []                       # the Center Mark PM opened on a picked mark
INSERT_GROUPS = ("Manual Insert Options", "Auto Insert")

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


def _rows(view):
    """[(row text, tags, radius, size, extended, gap, angle, font)] of the view's center marks still drawn."""
    live = set(getattr(view, "SWCenterMarks", []) or [])
    out = []
    for row in list(getattr(view, "SWCenterMarkAnchors", []) or []):
        try:
            tags, _p, radius, size, ext, gap, angle, font = row.split("|")
        except ValueError:
            continue
        tags = [t for t in tags.split(",") if t]
        if tags and all(t in live for t in tags):
            out.append((row, tags, float(radius), float(size), bool(int(ext)), float(gap), float(angle),
                        bool(int(font))))
    return out


def _tag_of(view, sub):
    """The cosmetic tag of the picked edge sub ("Edge12"), else None."""
    try:
        ce = view.getCosmeticEdgeBySelection(sub)
        if ce is not None:
            return ce.Tag
    except Exception as error:
        _fw_log("drawcmarkedit by selection", error)
    try:                    # by its ends: the picked edge against each center mark line
        e = view.getEdgeByIndex(int(sub[4:]))
        a, b = e.Vertexes[0].Point, e.Vertexes[-1].Point
        for t in list(getattr(view, "SWCenterMarks", []) or []):
            ce = view.getCosmeticEdge(t)
            if ce is None:
                continue
            s, f = cosmeticsafe.shown(view, ce.Start), cosmeticsafe.shown(view, ce.End)
            if ((s - a).Length < 1e-6 and (f - b).Length < 1e-6) or ((s - b).Length < 1e-6 and (f - a).Length < 1e-6):
                return t
    except Exception as error:
        _fw_log("drawcmarkedit by ends", error)
    return None


def mark_of(view, sub):
    """The center mark (a _rows entry) whose line is the picked edge sub of view, else None. A connection line,
    a circular set's circle or radial line is not a mark of its own (SolidWorks opens nothing on those here)."""
    tag = _tag_of(view, sub)
    if not tag:
        return None
    return next((r for r in _rows(view) if tag in r[1]), None)


def centre_of(view, row):
    """The mark's centre in view geometry: the middle of its first cross line (the cross is symmetric)."""
    ce = view.getCosmeticEdge(row[1][0])
    return cosmeticsafe.shown(view, (ce.Start + ce.End) * 0.5)


def _layer_of_mark(view, row):
    for t in list(getattr(view, "SWLayerTags", []) or []):
        tag, _sep, name = t.partition("|")
        if tag in row[1]:
            return name
    return None


def redraw(pn, view, centre, row):
    """The mark at centre drawn again with the panel's settings (radius and gap as made). Returns its new row."""
    from . import drawannot as A
    A.drop_center_mark(view, centre)
    A.center_mark(view, centre, row[2], pn.size.value(), pn.extended.isChecked(), row[5],
                  angle=pn.angle.value(), font=pn.font.isChecked())
    return next((r for r in _rows(view) if (centre_of(view, r) - centre).Length < 1e-6), row)


def edit_mark(view, row, page=None):
    """The Center Mark PM on the mark row of view: its settings shown, each change drawn at once, OK keeps,
    Cancel takes back."""
    from . import drawannot as A, drawings as D
    if page is None:
        page = next((o for o in view.InList if o.TypeId == "TechDraw::DrawPage"), None) or D.active_page()
    if page is None:
        return None
    centre = centre_of(view, row)
    pn = A.CenterMarkPanel(page)
    pn.editing = (view, centre)
    pn.sheet_click = lambda p: False                    # clicks go on to the sheet while it is open
    pn.sheet_move = lambda p: None
    for box in pn.form.findChildren(QtWidgets.QGroupBox):
        if box.title() in INSERT_GROUPS:
            box.hide()
    widgets = [pn.size, pn.extended, pn.font, pn.docdef, pn.angle]
    for w in widgets:
        w.blockSignals(True)
    try:
        _r, _tags, _radius, size, ext, _gap, angle, font = row
        pn.size.setValue(size)
        pn.extended.setChecked(ext)
        pn.font.setChecked(font)
        pn.angle.setValue(angle)
        pn.docdef.setChecked(abs(size - pn._doc_size) < 1e-6 and ext == pn._doc_ext)
    finally:
        for w in widgets:
            w.blockSignals(False)
    name = _layer_of_mark(view, row)
    if name and getattr(pn, "layer", None) is not None and pn.layer.findText(name) >= 0:
        pn.layer.setCurrentText(name)
    elif getattr(pn, "layer", None) is not None:
        from . import drawpmparts as PP
        pn.layer.setCurrentText(PP.NONE_LAYER)
    state = {"row": row, "pending": False}
    message = "Change the center mark's settings, then OK."

    def changed():
        state["pending"] = False
        try:
            state["row"] = redraw(pn, view, centre, state["row"])
            pn.doc.recompute()
            pn.say(message)
        except Exception as error:
            pn.say("The center mark could not be drawn with these settings: %s" % error)

    def later(*_):
        if not state["pending"]:
            state["pending"] = True
            QtCore.QTimer.singleShot(0, changed)

    pn.size.valueChanged.connect(later)
    pn.angle.valueChanged.connect(later)
    for w in (pn.extended, pn.font, pn.docdef):
        w.toggled.connect(later)
    if getattr(pn, "layer", None) is not None:
        pn.layer.activated.connect(later)              # its lines drawn again go on the layer at OK
    pn.say(message)
    D.show_picked(pn, view)
    EDIT[:] = [pn]
    return pn


def shows(view, row):
    """The open page is the one of this mark."""
    from . import drawings as D
    pn = D.picked_pm()
    if pn is None or not EDIT or EDIT[0] is not pn:
        return False
    return pn.editing[0] is view and (pn.editing[1] - centre_of(view, row)).Length < 1e-6


def close_edit():
    """A click off the picked mark (the pick cleared) closes its Center Mark PM, keeping the changes (SolidWorks)."""
    from . import drawings as D
    if not EDIT:
        return
    pn = EDIT[0]
    EDIT[:] = []
    if D.picked_pm() is pn:
        D.end_picked()
