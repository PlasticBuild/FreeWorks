# SPDX-License-Identifier: LGPL-2.1-or-later
"""Editing a placed weld symbol, as SolidWorks does: the symbol's own Weld Symbol PM and Properties box open on
it, filled with what it shows (both sides' symbols, sizes, length-pitch, contours, finishes, groove angles, root
openings, Field/Site, All around, Stagger, Symmetric, the identification line, the process and the weld table
flag). OK draws the same symbol again in place: it keeps its name, position, leader tip and layer, so the weld
table and anything else that names it still find it. Cancel leaves it as it was. One undo step.

WELD_EDIT off: no menu entry, and Edit Feature on a weld symbol does what it did before.
"""

import re

import FreeCAD as App

WELD_EDIT = True

EDITING = []        # the open edit PM (one at a time)

_NUM = r"(-?[\d.]+(?:e[-+]?\d+)?)"
_LEADER = re.compile(r'<line [^>]*?x1="' + _NUM + r'" y1="0" x2="' + _NUM + r'" y2="' + _NUM + r'"')
_SCALE = re.compile(r'<g transform="scale\(' + _NUM + r'\)">')


def _log(site, err):
    try:
        App.Console.PrintLog("FreeCAD drawweldedit.py:%s: %s\n" % (site, err))
    except Exception:
        return


def _num(v):
    return float(getattr(v, "Value", v))


def is_weld(o):
    return getattr(o, "SWAnnotation", "") == "WeldSymbol" and "SWWeld" in getattr(o, "PropertiesList", ())


def leader_tip(svg, at):
    """The sheet point the weld symbol's leader ends on, read back from its drawing (at: the symbol's X, Y), or
    None when it has no leader. The leader leaves the reference line's end (x = +-9, y = 0); its other end, in
    svg units (y down) times the symbol's scale, is the tip relative to the symbol."""
    m = _SCALE.search(svg or "")
    f = float(m.group(1)) if m else 1.0
    for x1, tx, ty in _LEADER.findall(svg or ""):
        x1, tx, ty = float(x1), float(tx), float(ty)
        if abs(abs(x1) - 9.0) > 1e-6:
            continue
        if abs(ty) < 1e-9 and abs(tx + x1) < 1e-6:        # the reference line itself (-9, 0) to (9, 0)
            continue
        return at[0] + tx * f, at[1] - ty * f
    return None


def fields(o):
    """What the weld symbol o shows, by the PM's widget names (old symbols keep fewer SWWeldMore entries)."""
    w = (list(str(getattr(o, "SWWeld", "") or "").split("|")) + [""] * 6)[:6]
    more = list(getattr(o, "SWWeldMore", []) or [])
    keys = ("arrow_length", "arrow_contour", "other_length", "other_contour", "stagger", "ident", "process",
            "arrow_angle", "arrow_root", "other_angle", "other_root", "symmetric", "anchor", "arrow_finish",
            "other_finish")
    out = dict(arrow_kind=w[0] or "None", arrow_size=w[1], other_kind=w[2] or "None", other_size=w[3],
               field=w[4] == "True", around=w[5] == "True")
    for k, v in zip(keys, more):
        out[k] = v
    for k in ("stagger", "symmetric"):
        if k in out:
            out[k] = out[k] == "True"
    out["in_table"] = bool(getattr(o, "SWWeldInTable", True))
    return out


def load(panel, o):
    """Fill the Weld Symbol PM from the placed symbol o. Kind combos keep their signals (their buttons show the
    picked symbol); Symmetric goes last, quietly (both sides already hold what the symbol shows)."""
    f = fields(o)
    for k, v in f.items():
        w = getattr(panel, k, None)
        if w is None or k == "symmetric":
            continue
        quiet = not k.endswith("_kind")
        if quiet:
            w.blockSignals(True)
        try:
            if isinstance(v, bool):
                w.setChecked(v)
            elif hasattr(w, "setCurrentText"):
                if hasattr(w, "findText") and w.findText(v) < 0:
                    continue
                w.setCurrentText(v)
            else:
                w.setText(v)
        finally:
            if quiet:
                w.blockSignals(False)
    look = list(getattr(o, "SWWeldLook", []) or [])
    if len(look) == 6:
        use, line, thick, custom = panel.leader_look
        for w, v in zip((use, line, thick, custom, panel.doc_font, panel.font_family), look):
            w.blockSignals(True)
            if w is custom:
                w.setValue(float(v))
            elif hasattr(w, "setChecked"):
                w.setChecked(v == "True")
            else:
                (w.setCurrentText if hasattr(w, "setCurrentText") else w.setText)(v)
            w.blockSignals(False)
        custom.setVisible(thick.currentText() == "Custom Size")
    from . import drawpmparts as PP
    PP.fill_layers(panel.layer, o.Document, getattr(o, "SWLayer", "") or PP.NONE_LAYER)
    if "symmetric" in f and getattr(panel, "symmetric", None) is not None:
        panel.symmetric.blockSignals(True)
        panel.symmetric.setChecked(bool(f["symmetric"]))
        panel.symmetric.blockSignals(False)
    return f


def look_of(panel):
    """The PM's leader style and text font, as SWWeldLook keeps them."""
    use, line, thick, custom = panel.leader_look
    return [str(use.isChecked()), line.currentText(), thick.currentText(), "%g" % custom.value(),
            str(panel.doc_font.isChecked()), panel.font_family.text()]


def typed(panel, o):
    """What the PM's fields for the symbol o hold."""
    out = {"look": look_of(panel), "layer": panel.layer.currentText()}
    for k in fields(o):
        w = getattr(panel, k, None)
        if w is not None:
            out[k] = w.isChecked() if hasattr(w, "isChecked") else w.currentText() if hasattr(w, "currentText") else w.text()
    return out


class _Same:
    """The placed symbol as the Weld Symbol PM's place() writes it: properties it already has are only set."""

    def __init__(self, o):
        object.__setattr__(self, "_o", o)

    def addProperty(self, kind, name, *a):
        if name not in self._o.PropertiesList:
            self._o.addProperty(kind, name, *a)
        return self._o

    def __getattr__(self, name):
        return getattr(self._o, name)

    def __setattr__(self, name, value):
        setattr(self._o, name, value)


def redraw(panel, o, DA=None):
    """Draw the weld symbol o again from the PM's fields, in place (same object, position, leader tip)."""
    if DA is None:
        from . import drawannot as DA
    at = (_num(o.X), _num(o.Y))
    tip = leader_tip(str(getattr(o, "Symbol", "") or ""), at)
    real = DA.svg_symbol

    def same(page, name, body, reach, p, label, kind):
        font = DA.doc_font(page.Document)
        if font:
            body = DA.with_font(body, font)
        o.Symbol = DA.symbol_svg(body, reach)
        return _Same(o)
    DA.svg_symbol = same
    try:
        panel.place(at, tip)
    finally:
        DA.svg_symbol = real
    try:
        o.touch()
    except Exception as err:
        _log("touch", err)
    return o


def _panel_class():
    from . import drawannot as DA

    class WeldEditPanel(DA.WeldSymbolPanel):
        """The Weld Symbol PM on a placed symbol: clicks go on to the sheet; OK draws it again in place."""
        AGAIN = "Edit the weld symbol, then OK."

        def sheet_click(self, p):
            return False

        def sheet_move(self, p):
            return None

        def finish(self):
            o = getattr(self, "editing", None)
            if o is not None and typed(self, o) != self.opened:
                try:
                    redraw(self, o)
                    self.made = [o]             # its font and layer are put on it as on a new one
                except Exception as err:
                    App.Console.PrintWarning("FreeCAD: Weld Symbol: %s\n" % err)
            EDITING[:] = []

        def reject(self):
            EDITING[:] = []
            return DA.WeldSymbolPanel.reject(self)

    return WeldEditPanel


def edit_weld(o, page=None):
    """Open the Weld Symbol PM on the placed weld symbol o. None when off or o is no weld symbol."""
    if not WELD_EDIT or not is_weld(o):
        return None
    from . import drawings as D
    if page is None:
        page = next((p for p in getattr(o, "InList", ()) if getattr(p, "TypeId", "") == "TechDraw::DrawPage"),
                    None) or D.active_page()
    if page is None:
        return None
    pn = _panel_class()(page)
    pn.editing = o
    load(pn, o)
    pn.opened = typed(pn, o)
    pn.say("Edit the weld symbol, then OK.")
    D.show_picked(pn, o)
    EDITING[:] = [pn]
    from . import drawannotedit
    drawannotedit.EDIT[:] = [pn]                # a click beside the symbol closes it, as the other symbols' pages
    return pn
