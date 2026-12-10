# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: picking a balloon on the sheet opens the Balloon PropertyManager on it. Style, Size, Padding, Balloon
text (and the split balloon's Lower text), Quantity, the Leader's arrow and Straight / Bent, and Layer change the
balloon as they are set; OK keeps them, Cancel takes them back (one undo step). More Properties... goes on to the
balloon's Note PM, as in SolidWorks.

Off by default until the PC check passes: Preferences parameter "BalloonPickPM" (Mod/FreeWorks/Drawings) = True.
Balloons made by the Balloon and Auto Balloon commands only (SWAnnotation "Balloon"); a balloon opened from a
SOLIDWORKS drawing is not one of them (its edits are saved natively, a separate path).
"""

import json

import FreeCAD as App
from PySide import QtCore

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "BalloonPickPM"
OPTIONS = "SWBalloonOptions"     # the settings the PM does not keep elsewhere (size, padding, lower text, ...)
EDIT = []                        # the Balloon PM opened on a picked balloon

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


def is_balloon(obj):
    return getattr(obj, "SWAnnotation", "") == "Balloon" and obj.TypeId == "TechDraw::DrawViewSymbol" \
        and bool(getattr(obj, "SWView", ""))


def options(b):
    """The balloon's settings: those it keeps (style, text kind) and the PM's others as made (or the PM's
    defaults for a balloon made before they were kept)."""
    try:
        o = json.loads(getattr(b, OPTIONS, "") or "{}")
    except ValueError:
        o = {}
    kind = getattr(b, "SWBalloonKind", "") or "Item Number"
    out = dict(shape=getattr(b, "SWBalloonShape", "") or "Circular", kind=kind,
               custom=getattr(b, "SWItem", "") if kind == "Text" else "", fit="2 Characters", pad=1.5,
               user=10.0, lower_kind="Quantity", lower_custom="", qty=None, arrow="Default", bent=False)
    qty = getattr(b, "SWBalloonQuantity", "") or ""
    if qty and "qty" not in o:
        out["qty"] = ["Right", "X", ""]
    out.update({k: v for k, v in o.items() if k in out})
    return out


def rebuild(b, o):
    """The balloon b drawn again in place with options o (its item number looked up again, as made)."""
    from . import drawannot as A, drawballoonpm as BP
    doc = b.Document
    view = doc.getObject(getattr(b, "SWView", "") or "")
    tip = A.balloon_tip(b)
    if view is None or tip is None:
        raise ValueError("the balloon's view or leader end was not found")
    at = (float(b.X), float(b.Y))
    comp = getattr(b, "SWBalloonComponent", "") or ""
    item = A.item_of_component(view, comp) if comp else None
    if not item:
        try:
            item, found = A.item_number(view, tip)
            comp = comp or found
        except Exception as error:
            _fw_log("drawballoonedit item", error)
            item = None
    item = item or getattr(b, "SWItem", "") or "1"
    text = A._balloon_text(view, item, o["kind"], o["custom"], comp or None) or item
    lower = A._balloon_text(view, item, o["lower_kind"], o["lower_custom"], comp or None) \
        if o["shape"] == "Circular Split Line" else ""
    qtext, place = "", "Right"
    if o["qty"]:
        place, denote, value = o["qty"]
        qtext = A._qty_text(value or A.quantity(view, item), denote)
    arrow0 = A._arrow
    if o["arrow"] != "Default" or o["bent"]:
        A._arrow = BP.leader_arrow(arrow0, o["arrow"], o["bent"])
    try:
        body, reach = A.balloon_svg(text, at, tip, "" if o["shape"] == "None" else o["shape"], fit=o["fit"],
                                    lower=lower, pad=o["pad"], user=o["user"], qty=qtext, qty_place=place)
    finally:
        A._arrow = arrow0
    font = A.doc_font(doc)
    if font:
        body = A.with_font(body, font)
    b.Symbol = A.symbol_svg(body, reach)
    b.SWItem = text
    b.SWBalloonShape = o["shape"]
    b.SWBalloonKind = o["kind"] if text == item else "Text"
    b.SWBalloonLower = lower
    if qtext or "SWBalloonQuantity" in b.PropertiesList:
        if "SWBalloonQuantity" not in b.PropertiesList:
            b.addProperty("App::PropertyString", "SWBalloonQuantity", "FreeCAD", "quantity text beside it")
        b.SWBalloonQuantity = qtext
    if OPTIONS not in b.PropertiesList:
        b.addProperty("App::PropertyString", OPTIONS, "FreeCAD", "balloon size, padding, lower text, leader")
    setattr(b, OPTIONS, json.dumps({k: o[k] for k in ("fit", "pad", "user", "lower_kind", "lower_custom", "qty",
                                                      "arrow", "bent")}))
    if getattr(b, "SWLayer", ""):
        from . import drawpmparts as PP
        PP.apply_layer(b)                       # the layer's look on the new drawing
    return b


def _read(pn):
    """The options the panel shows now."""
    from . import drawballoonpm as BP
    qty = None
    if pn.qty.isChecked():
        btn = pn.qty_place.checkedButton()
        qty = [btn.text() if btn is not None else "Right", pn.qty_denote.currentText(),
               pn.qty_value.text().strip() if pn.qty_override.isChecked() else ""]
    arrow, bent = BP.leader_choice(pn)
    return dict(shape=pn.shape.currentText(), kind=pn.kind.currentText(), custom=pn.custom.text(),
                fit=pn.fit.currentText(), pad=pn.pad.value(), user=pn.user.value(),
                lower_kind=pn.lower_kind.currentText(), lower_custom=pn.lower_custom.text(), qty=qty,
                arrow=arrow, bent=bent)


def _show(pn, o):
    """The panel set to options o without redrawing."""
    widgets = [pn.shape, pn.kind, pn.custom, pn.fit, pn.pad, pn.user, pn.lower_kind, pn.lower_custom, pn.qty,
               pn.qty_denote, pn.qty_override, pn.qty_value]
    widgets += [w for w in (getattr(pn, "arrow", None),) if w is not None]
    for w in widgets:
        w.blockSignals(True)
    try:
        pn.shape.setCurrentText(o["shape"])
        pn.kind.setCurrentText(o["kind"])
        pn.custom.setText(o["custom"])
        pn.fit.setCurrentText(o["fit"])
        pn.pad.setValue(float(o["pad"]))
        pn.user.setValue(float(o["user"]))
        pn.lower_kind.setCurrentText(o["lower_kind"])
        pn.lower_custom.setText(o["lower_custom"])
        pn.qty.setChecked(bool(o["qty"]))
        if o["qty"]:
            place, denote, value = o["qty"]
            for btn in pn.qty_place.buttons():
                btn.setChecked(btn.text() == place)
            pn.qty_denote.setCurrentText(denote)
            pn.qty_override.setChecked(bool(value))
            pn.qty_value.setText(value)
        if getattr(pn, "arrow", None) is not None:
            pn.arrow.setCurrentText(o["arrow"])
        if getattr(pn, "leader_display", None) is not None:
            for btn in pn.leader_display.buttons():
                btn.setChecked(btn.text() == ("Bent" if o["bent"] else "Straight"))
    finally:
        for w in widgets:
            w.blockSignals(False)


def edit_balloon(b, page=None):
    """The Balloon PM on balloon b: its settings shown, each change drawn at once, OK keeps, Cancel takes back."""
    from . import drawannot as A, drawings as D
    if page is None:
        page = next((o for o in b.InList if o.TypeId == "TechDraw::DrawPage"), None) or D.active_page()
    if page is None:
        return None
    pn = A.BalloonPanel(page)
    pn.editing = b
    pn.made = [b]                   # Layer and More Properties act on this balloon
    o = options(b)
    _show(pn, o)
    try:
        if getattr(b, "SWLayer", "") and getattr(pn, "layer", None) is not None:
            pn.layer.setCurrentText(b.SWLayer)
    except Exception as error:
        _fw_log("drawballoonedit layer", error)
    pn.flag_box.hide()              # a placed balloon is not turned into a flag note here (no dead control)
    pn.sheet_click = lambda p: False                    # clicks go on to the sheet while it is open
    pn.sheet_move = lambda p: None
    more = getattr(pn, "more", None)
    if more is not None:
        more.show()

    def changed(*_):
        try:
            rebuild(b, _read(pn))
            pn.doc.recompute()
            pn.say("Change the balloon's settings, then OK.")
        except Exception as error:
            pn.say("The balloon could not be drawn with these settings: %s" % error)

    def later(*_):
        QtCore.QTimer.singleShot(0, changed)

    for w in (pn.shape, pn.kind, pn.fit, pn.lower_kind, pn.qty_denote):
        w.currentTextChanged.connect(later)
    for w in (pn.custom, pn.lower_custom, pn.qty_value):
        w.editingFinished.connect(later)
    for w in (pn.pad, pn.user):
        w.valueChanged.connect(later)
    pn.qty.toggled.connect(later)
    pn.qty_override.toggled.connect(later)
    pn.qty_place.buttonClicked.connect(later)
    if getattr(pn, "arrow", None) is not None:
        pn.arrow.currentTextChanged.connect(later)
    if getattr(pn, "leader_display", None) is not None:
        pn.leader_display.buttonClicked.connect(later)
    pn.say("Change the balloon's settings, then OK.")
    D._show(pn)
    EDIT[:] = [pn]
    return pn


def close_edit():
    """A click off the picked balloon (the pick cleared) closes its Balloon PM, keeping the changes (SolidWorks)."""
    from . import drawings as D
    import FreeCADGui as Gui
    if not EDIT:
        return
    pn = EDIT[0]
    EDIT[:] = []
    if D.SHOWN and D.SHOWN[0] is pn and Gui.Control.activeDialog():
        pn.accept()
