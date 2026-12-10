# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: a placed chamfer dimension opens its PropertyManager on a pick, as the other symbols do
(drawannotedit, symbolpick050).

The Chamfer Dimension PM opens on the picked dimension with what it was made with: Chamfer Text Format
(1 X 45°, 45° X 1, 1 X 1, C1), precision, and the length and angle tolerances. Each change redraws it in place
(same object, same chamfer edges, the text where it is), OK keeps the changes as one undo step, Cancel takes them
back, and a click off it closes the PM keeping them. Layer acts on it as when it was placed. It still follows the
model afterwards (drawdimtools.refresh_chamfers reads the stored format, precision and tolerances).

Before this a placed chamfer dimension could not be changed: a pick opened nothing, so a wrong format or
tolerance meant deleting it and making it again.

Off by default until the PC check passes: Preferences parameter "ChamferDimensionEdit" (Mod/FreeWorks/Drawings)
= True, with drawannotedit's "SymbolPickPM" (its pick path). install() (drawannot calls it when it loads) adds the
kind to drawannotedit (KINDS, editable, edit_symbol). Neither drawannotedit.py nor drawdimtools.py is changed.
"""

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "ChamferDimensionEdit"
KIND = "ChamferDimension"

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


def _tolerances(obj):
    """((kind, max, min) length, (kind, max, min) angle) as stored on the dimension."""
    out = []
    for part in (str(getattr(obj, "SWChamferTolerance", "") or "").split(";") + ["", ""])[:2]:
        bits = part.split("|")
        try:
            out.append((bits[0] or "None", float(bits[1]), float(bits[2])))
        except (IndexError, ValueError):
            out.append(("None", 0.0, 0.0))
    return out[0], out[1]


def chamfer_of(obj):
    """(view, chamfer edge, lead-in edge) of a placed chamfer dimension, else None."""
    from . import drawdimtools as DT
    view = obj.Document.getObject(str(getattr(obj, "SWChamferView", "") or ""))
    edges = DT._edges_of(str(getattr(obj, "SWChamferEdges", "") or ""))
    if view is None or edges is None:
        return None
    return view, edges[0], edges[1]


def editable(obj):
    return (enabled() and getattr(obj, "SWAnnotation", "") == KIND and
            getattr(obj, "TypeId", "") == "TechDraw::DrawViewSymbol" and chamfer_of(obj) is not None)


def show(pn, obj):
    """The PM's controls set from the dimension."""
    from . import drawdimtools as DT
    fmt = str(getattr(obj, "SWChamferFormat", "") or DT.CHAMFER_FORMATS[0])
    i = DT.CHAMFER_FORMATS.index(fmt) if fmt in DT.CHAMFER_FORMATS else 0
    pn.fmt.button(i).setChecked(True)
    try:
        prec = int(getattr(obj, "SWChamferPrecision", "2") or 2)
    except ValueError:
        prec = 2
    pn.prec.setCurrentIndex(max(0, min(prec, pn.prec.count() - 1)))
    for key, tol in zip(("length", "angle"), _tolerances(obj)):
        kind, spins = pn.tols[key]
        kind.setCurrentText(tol[0])
        spins[0].setValue(tol[1])
        spins[1].setValue(tol[2])


def values(pn):
    from . import drawdimtools as DT
    lt, at = (tuple([k.currentText()] + [sp.value() for sp in spins]) for k, spins in
              (pn.tols["length"], pn.tols["angle"]))
    return DT.CHAMFER_FORMATS[max(0, pn.fmt.checkedId())], max(0, pn.prec.currentIndex()), lt, at


def redraw(pn, obj):
    """The dimension drawn again from the PM's values, on its chamfer, its text where it is."""
    from . import drawannot as DA, drawannotedit as AE, drawdimtools as DT
    got = chamfer_of(obj)
    if got is None:
        return False
    view, chamfer, lead = got
    fmt, prec, lt, at_tol = values(pn)
    text = DT.chamfer_text(chamfer, lead, fmt, prec, lt, at_tol)
    at = (float(obj.X), float(obj.Y))
    body, reach = DT._chamfer_body(pn.page, view, chamfer, lead, at, text)
    AE._redraw(obj, lambda: DA.svg_symbol(pn.page, KIND, body, reach, at, obj.Label, KIND))
    obj.SWChamferText = text
    obj.SWChamferFormat = fmt
    obj.SWChamferPrecision = str(prec)
    obj.SWChamferTolerance = "%s;%s" % ("|".join(str(x) for x in lt), "|".join(str(x) for x in at_tol))
    return True


def _signals(pn):
    out = [b.toggled for b in pn.fmt.buttons()]
    out.append(pn.prec.currentIndexChanged)
    for key in ("length", "angle"):
        kind, spins = pn.tols[key]
        out.append(kind.currentTextChanged)
        out += [sp.valueChanged for sp in spins]
    return out


def edit_chamfer(obj, page=None):
    """The Chamfer Dimension PM on a placed chamfer dimension: its settings shown, each change drawn at once."""
    from PySide import QtCore
    from . import drawannotedit as AE, drawdimtools as DT, drawings as D
    if not editable(obj):
        return None
    if page is None:
        page = next((o for o in obj.InList if o.TypeId == "TechDraw::DrawPage"), None) or D.active_page()
    if page is None:
        return None
    pn = DT.ChamferDimensionPanel(page)
    pn.editing = obj
    pn.made = [obj]                     # Layer acts on it
    pn.sheet_click = lambda p: False    # clicks go on to the sheet while it is open
    pn.sheet_move = lambda p: None
    sigs = _signals(pn)
    widgets = [pn.prec] + list(pn.fmt.buttons()) + [w for k in ("length", "angle")
                                                     for w in [pn.tols[k][0]] + list(pn.tols[k][1])]
    for w in widgets:
        w.blockSignals(True)
    try:
        show(pn, obj)
    finally:
        for w in widgets:
            w.blockSignals(False)
    for key in ("length", "angle"):                   # the spins shown for the stored tolerance kind
        kind, spins = pn.tols[key]
        spins[0].setVisible(kind.currentText() in ("Bilateral", "Symmetric", "Limit"))
        spins[1].setVisible(kind.currentText() in ("Bilateral", "Limit"))
    if getattr(obj, "SWLayer", "") and getattr(pn, "layer", None) is not None:
        pn.layer.setCurrentText(obj.SWLayer)
    message = "Change the chamfer dimension's settings, then OK."

    def changed():
        pn._fw_pending = False
        try:
            redraw(pn, obj)
            pn.doc.recompute()
            pn.say(message)
        except Exception as error:
            pn.say("The chamfer dimension could not be drawn with these settings: %s" % error)

    def later(*_):
        if not getattr(pn, "_fw_pending", False):
            pn._fw_pending = True
            QtCore.QTimer.singleShot(0, changed)
    for sig in sigs:
        sig.connect(later)
    pn.say(message)
    D._show(pn)
    AE.EDIT[:] = [pn]
    return pn


def install(DA):
    if getattr(DA, "_fw_chamfer_edit", False):
        return
    from . import drawannotedit as AE
    if KIND not in AE.KINDS:
        AE.KINDS = tuple(AE.KINDS) + (KIND,)
    editable0, edit0 = AE.editable, AE.edit_symbol

    def editable_(obj, _editable0=editable0):
        if getattr(obj, "SWAnnotation", "") == KIND:
            return editable(obj)
        return _editable0(obj)

    def edit_symbol(obj, page=None, _edit0=edit0):
        if getattr(obj, "SWAnnotation", "") == KIND:
            return edit_chamfer(obj, page)
        return _edit0(obj, page)
    AE.editable, AE.edit_symbol = editable_, edit_symbol
    DA._fw_chamfer_edit = True
