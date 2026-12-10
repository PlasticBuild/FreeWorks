# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: a saved table template keeps the table's look, and every kind of table can be made from one.

In SolidWorks Save As > table template (.sldtbt, .sldbomtbt, .sldrevtbt, .sldweldtbt, ...) keeps the table's
formatting: its column widths, row heights, merged cells, text formats (bold, italic, alignment), where the header
is, the title row and the text size. Each table's PM (General, BOM, Hole, Revision, Weld, Bend, Punch, Weldment Cut
List, Title Block) offers the saved templates of its kind under Table Template. Here Save as Template kept only the
text and column widths, and only the General Table PM listed saved templates: a BOM, revision or weld table saved
as a template could not be used again, and a General Table made from a template lost its merges, formats, row
heights and header.

On:
- Save as Template / Save As > table template also keeps the look ("look" in the .fwtbt file: row heights,
  merges, cell formats, Table Header Bottom, the title row, text size, Lock Column Width / Row Height). Older
  .fwtbt files without it still load as before.
- The General Table PM: a table made from a template gets that look too (its text as before).
- The other tables' PMs get a "Saved template" list under Table Template when templates of their kind are saved
  (none: no list). Chosen, the table is filled from the model as usual and then takes the template's look: its
  column widths (when the column count is the same), the header row's height, merges and formats, the body rows'
  height, the header place, the text size and the locks. Its rows stay the model's, as in SolidWorks.

BOM templates also fix the BOM's columns, as SolidWorks' BOM templates do, when "BomTemplateColumns" is on too: Save
as Template on a BOM keeps its columns (type, custom property, title, order: "bom_columns"), and a BOM made with that
saved template takes those columns and is filled from the model with them (User Defined columns come empty); its
look follows. A BOM's other settings (type, numbering, configurations) stay the PM's.

Off by default until the PC check passes: Preferences parameter "TableTemplateLook" (Mod/FreeWorks/Drawings) =
True, read live (off: templates as before). install() (drawtables calls it when it loads) wraps drawtables'
save_table_template, _template_group and _apply_border (every table PM calls it on the table it made).
"""

import json

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "TableTemplateLook"
PARAM_COLUMNS = "BomTemplateColumns"      # a BOM template also fixes the BOM's columns (needs TableTemplateLook)
NONE = "(none)"
PANEL_KINDS = {"BomPanel": "BOM", "BomEditPanel": "BOM", "HoleTablePanel": "Hole", "PunchTablePanel": "Punch",
               "RevisionTablePanel": "Revision", "WeldTablePanel": "Weld", "BendTablePanel": "Bend",
               "WeldmentCutListPanel": "CutList", "TitleBlockTablePanel": "TitleBlock"}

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


def columns_enabled():
    try:
        return enabled() and App.ParamGet(PARAM_GROUP).GetBool(PARAM_COLUMNS, False)
    except Exception:
        return False


def look_of(t):
    """The table's look, as kept in a template."""
    from . import drawtableedit as E, drawtables as DT
    return {"heights": E._row_heights(t), "merges": E.merges(t), "formats": E.formats(t),
            "header_bottom": E._flag(t, "SWHeaderBottom"), "title": DT.title_of(t),
            "text_size": float(getattr(t, "TextSize", 0.0) or 0.0),
            "lock_width": E._flag(t, "SWLockColumnWidth"), "lock_height": E._flag(t, "SWLockRowHeight")}


def add_look(path, t):
    """The look written into the saved template file at path."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    data["look"] = look_of(t)
    if getattr(t, "SWTable", "") == "BOM" and columns_enabled():
        from . import drawtables as DT
        data["bom_columns"] = DT.columns_of(t)     # SolidWorks' BOM template: which columns, in which order
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    return path


def read(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _header_only(look):
    """A template's look cut to what suits a table filled from the model: the header row's own, the body's
    height."""
    hs = look.get("heights") or []
    merges = []
    for m in look.get("merges") or []:
        r0, _c0, r1, _c1 = [int(v) for v in m.split(",")]
        if r0 == 0 and r1 == 0:
            merges.append(m)
    formats = {k: v for k, v in (look.get("formats") or {}).items() if k.split(",")[0] == "0"}
    return dict(look, merges=merges, formats=formats, heights=hs[:2], body_height=hs[1] if len(hs) > 1 else None)


def apply_look(t, data, content=True):
    """t takes the template's look. content: the table's text came from the template too (a General Table);
    else only what suits a table filled from the model (see _header_only)."""
    from . import drawtableedit as E, drawtables as DT
    look = data.get("look")
    if not look:
        return False
    if not content:
        look = _header_only(look)
    rs = E.rows(t)
    if not rs:
        return False
    nc = max(len(r) for r in rs)
    ws = data.get("widths")
    ws = ws if ws and len(ws) == nc else None
    hs = list(look.get("heights") or [])
    if not content and hs:
        cur = E._row_heights(t)
        body = look.get("body_height")
        hs = hs[:1] + [body if body else (cur[r] if r < len(cur) else hs[0]) for r in range(1, len(rs))]
    hs = hs if len(hs) == len(rs) else None
    E._set_flag(t, "SWHeaderBottom", bool(look.get("header_bottom")), "Table Header Bottom")
    if content and look.get("title") and look.get("title") != DT.title_of(t):
        DT.set_title(t, look["title"])
    fm = {k: v for k, v in (look.get("formats") or {}).items()
          if int(k.split(",")[0]) < len(rs) and int(k.split(",")[1]) < nc}
    E._store_formats(t, fm)
    E.write(t, rs, ws, hs, list(look.get("merges") or []))
    if look.get("text_size"):
        try:
            t.TextSize = float(look["text_size"])
        except Exception as error:
            _fw_log("drawtabletmpl text size", error)
    for name, key in (("width", "lock_width"), ("height", "lock_height")):
        if look.get(key):
            E.lock(t, name, True)
    t.Document.recompute()
    return True


def apply_columns(t, data):
    """A BOM made from a BOM template gets the template's columns (type, property, title, order) and is made
    again from the model with them; User Defined columns come empty, as in SolidWorks. True when changed."""
    from . import drawtables as DT
    cols = data.get("bom_columns")
    if getattr(t, "SWTable", "") != "BOM" or not cols or not columns_enabled():
        return False
    if cols == DT.columns_of(t) and getattr(t, "SWBomColumns", ""):
        return False
    DT.store_columns(t, [dict(c) for c in cols])
    DT.update_table(t)
    return True


def user_templates(kind):
    from . import drawtables as DT
    return DT.table_templates(kind)


def install(DT):
    if getattr(DT, "_fw_table_look", False):
        return
    save0, group0, border0 = DT.save_table_template, DT._template_group, DT._apply_border

    def save_table_template(t, path=None, _save0=save0):
        out = _save0(t, path)
        if enabled():
            try:
                add_look(out, t)
            except Exception as error:
                _fw_log("drawtabletmpl save", error)
        return out

    def _template_group(panel, items, default, _group0=group0):
        _group0(panel, items, default)
        kind = PANEL_KINDS.get(type(panel).__name__)
        if not enabled() or kind is None:
            return
        try:
            saved = user_templates(kind)
            if not saved:
                return                          # nothing saved of this kind: no list
            from PySide import QtWidgets
            box = panel.template.parentWidget()
            panel.user_template = QtWidgets.QComboBox(box)
            panel.user_template.setObjectName("SWTableUserTemplate")
            panel.user_template.setToolTip("A table template saved with Save as Template: the table is filled "
                                           "as usual and takes its look")
            panel.user_template.addItem(NONE, "")
            for name, path in saved.items():
                panel.user_template.addItem(name, path)
            box.layout().addWidget(QtWidgets.QLabel("Saved template:", box))
            box.layout().addWidget(panel.user_template)
        except Exception as error:
            _fw_log("drawtabletmpl group", error)

    def _apply_border(panel, t, _border0=border0):
        _border0(panel, t)
        if t is None or not enabled():
            return
        try:
            path, content = None, False
            if getattr(t, "SWTable", "") == "General" and hasattr(panel, "templates"):
                path, content = panel.templates.get(panel.template.currentText()), True
            elif getattr(panel, "user_template", None) is not None:
                path = panel.user_template.currentData() or None
            if path:
                data = read(path)
                if not content:
                    apply_columns(t, data)
                apply_look(t, data, content)
        except Exception as error:
            _fw_log("drawtabletmpl apply", error)
            App.Console.PrintWarning("FreeCAD: table template look not applied: %s\n" % error)

    DT.save_table_template, DT._template_group, DT._apply_border = save_table_template, _template_group, _apply_border
    DT._fw_table_look = True
