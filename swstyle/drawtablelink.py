# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: a table cell linked to a property.

In SolidWorks a General Table (or a BOM's own cell) can show a property: Link to Property on the table's
Formatting toolbar puts $PRP:"Description" (the drawing's), $PRPSHEET:"PartNo" (the model in the sheet's view)
into the cell, and the cell shows the property's value, which changes when the property does. Here a cell only
held typed text: "$PRP:"Description"" showed as typed, and the in-place cell editor had no Link to Property.

On:
- the in-place cell editor's toolbar has Link to Property (SWCellLinkProperty): the Link to Property dialog of
  notes (Current document / Model in view, the property name) puts the link at the cursor;
- a cell whose text holds $PRP / $PRPSHEET links keeps them (hidden SWTableLinks, by row and column from the
  header) and shows the text with the properties' values in (drawannot.resolve_properties, as a note does);
  editing the cell shows the links again; typing text without a link over it ends the link;
- on the sheet tick (at most every 2 seconds) the values are read again, so a property changed in File > Properties shows.
Limit: an Insert / Delete Row or Column does not move the links; a cell whose shown value no longer matches (moved,
typed over) drops its link, its last value left as text.

Off by default until the PC check passes: Preferences parameter "TablePropertyLinks" (Mod/FreeWorks/Drawings) =
True, read live (off: no button, link text stays text; linked cells keep their last values). install() (drawannot
calls it when it loads) wraps drawtableedit.edit_cell and the cell editor's load (when they are loaded, else on
the first sheet tick), and drawattach.follow_scale.
"""

import json
import sys
import time

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "TablePropertyLinks"
LINKS = "SWTableLinks"            # {"r,c": {"f": text with links, "v": shown text}}
MARK = "$PRP"
EVERY = 2.0                       # seconds between reads of the properties on the sheet tick

_FW_SEEN = set()
_SIGS = {}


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


def links(t):
    try:
        return json.loads(getattr(t, LINKS, "") or "{}") if LINKS in t.PropertiesList else {}
    except ValueError:
        return {}


def store(t, data):
    if LINKS not in t.PropertiesList:
        if not data:
            return
        t.addProperty("App::PropertyString", LINKS, "FreeCAD", "the table's cells linked to properties")
        try:
            t.setPropertyStatus(LINKS, ["Hidden"])
        except Exception as error:
            _fw_log("drawtablelink hide", error)
    text = json.dumps(data, sort_keys=True)
    if getattr(t, LINKS) != text:
        setattr(t, LINKS, text)


def page_of(t):
    return next((p for p in getattr(t, "InList", ()) or () if p.TypeId == "TechDraw::DrawPage"), None)


def resolve(DA, t, text):
    page = page_of(t)
    if page is None:
        return text
    try:
        return DA.resolve_properties(page, text)
    except Exception as error:
        _fw_log("drawtablelink resolve", error)
        return text


def refresh(DA, DTE, t):
    """The table's linked cells read again; True when a cell was written."""
    data = links(t)
    if not data:
        return False
    rows = DTE.rows(t)
    changed = False
    for key in list(data):
        r, c = (int(x) for x in key.split(","))
        here = rows[r][c] if r < len(rows) and c < len(rows[r]) else None
        if here != data[key].get("v"):
            data.pop(key)                     # typed over, or moved: the link ends
            continue
        v = resolve(DA, t, data[key]["f"])
        data[key]["v"] = v
        if v != here:
            rows[r][c] = v
            changed = True
    if changed:
        DTE.write(t, rows, None, DTE._row_heights(t), DTE.merges(t))
    store(t, data)
    return changed


def _ask(page):
    """The link the Link to Property dialog gives ($PRP:"name"), None when cancelled."""
    from PySide import QtWidgets
    from . import drawannot as DA, drawpmparts as PP
    pick = PP.ASK.pop("property", None)
    if pick is None:
        dlg = DA.LinkPropertyDialog(page, None)
        if dlg.exec() != QtWidgets.QDialog.Accepted:
            return None
        pick = dlg.choice()
    where, _, key = pick.partition("  ")
    return '$%s:"%s"' % (DA.LINK_SOURCES.get(where, "PRP"), key.strip())


def _wrap(DA):
    from . import drawtableedit as DTE
    if not getattr(DTE, "_fw_table_link", False):
        edit0 = DTE.edit_cell

        def edit_cell(t, r, c, text, _edit0=edit0):
            key = "%d,%d" % (r, c)
            data = links(t)
            if enabled() and MARK in str(text) and not str(text).startswith("="):
                rows = DTE.rows(t)
                if DTE.is_locked(t, r, c, rows) or DTE.first_row_locked(t, r):
                    return _edit0(t, r, c, text)
                v = resolve(DA, t, str(text))
                out = _edit0(t, r, c, v)
                data[key] = {"f": str(text), "v": DTE.rows(t)[r][c]}
                store(t, data)
                return out
            if key in data:
                data.pop(key)
                store(t, data)
            return _edit0(t, r, c, text)
        DTE.edit_cell = edit_cell
        DTE._fw_table_link = True
    from . import drawtablecells as DTC
    if not getattr(DTC, "_fw_table_link", False):
        CE = DTC.CellEditor
        load0 = CE.load

        def load(self, _load0=load0):
            _load0(self)
            if not enabled():
                return
            try:
                e = links(self.t).get("%d,%d" % (self.r, self.c))
                if e:
                    self.original = e["f"]
                    self.line.setText(e["f"])
                    self.line.selectAll()
                if getattr(self, "_fw_link_button", None) is None:
                    from PySide import QtWidgets
                    b = QtWidgets.QToolButton(self.bar)
                    b.setObjectName("SWCellLinkProperty")
                    b.setText("Prop")
                    b.setToolTip("Link to Property")
                    b.setAutoRaise(True)
                    b.clicked.connect(lambda *_: link_into(self))
                    self.bar.layout().addWidget(b)
                    self.bar.adjustSize()
                    self._fw_link_button = b
            except Exception as error:
                _fw_log("drawtablelink load", error)
        CE.load = load
        DTC._fw_table_link = True


def link_into(editor):
    """Link to Property: the link put at the cell editor's cursor."""
    try:
        token = _ask(editor.page)
        if token:
            editor.line.insert(token)
        editor.line.setFocus()
    except Exception as error:
        _fw_log("drawtablelink ask", error)


def follow(DA, doc):
    from . import drawtableedit as DTE
    now = time.time()
    if now - _SIGS.get(doc.Name, 0.0) < EVERY:
        return []
    _SIGS[doc.Name] = now
    out = []
    for t in doc.Objects:
        if LINKS not in getattr(t, "PropertiesList", ()) or not getattr(t, LINKS, ""):
            continue
        try:
            if refresh(DA, DTE, t):
                out.append(t)
        except Exception as error:
            _fw_log("drawtablelink follow", error)
    return out


def install(DA):
    if getattr(DA, "_fw_table_link", False):
        return
    pkg = DA.__name__.rsplit(".", 1)[0]
    if pkg + ".drawtablecells" in sys.modules:
        try:
            _wrap(DA)
        except Exception as error:
            _fw_log("drawtablelink wrap", error)
    from . import drawattach as AT
    scale0 = AT.follow_scale

    def follow_scale(doc, _scale0=scale0):
        changed = _scale0(doc)
        try:
            _wrap(DA)
        except Exception as error:
            _fw_log("drawtablelink wrap", error)
        if enabled():
            try:
                changed = list(changed or []) + follow(DA, doc)
            except Exception as error:
                _fw_log("drawtablelink follow", error)
        return changed
    AT.follow_scale = follow_scale
    DA._fw_table_link = True
