# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' menus while a drawing is in front (File, Edit, View, Tools; Insert is the features thread's), one for one with
SolidWorks 2024's drawing menu (the menu resource dump, rcmenus/swmenus/menus-sldresu.txt MENU 33), and the
drawing commands those menus need that the other drawing modules do not have.

DRAWING_MENUS is the menu layout: (label, entries) per top menu; an entry is (label, command name),
(label, [entries]) for a submenu, or None for a separator. Command names are FreeCAD commands; the menu
builder (interface swmenus) shows the drawing menus from it while a drawing is in front. Entries SolidWorks
has that FreeWorks cannot do at all (other products: eDrawings, 3DEXPERIENCE, PDM, Costing, video) are left
out rather than shown dead."""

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
from PySide import QtCore, QtGui, QtWidgets

from . import drawings as D
from . import drawleaderstay
from . import symbolbox
from .drawtdtools import MENU as TD_MENU     # the FreeCAD drawing tools SolidWorks has no button for

PARAM = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"



def _fw_xs(v):
    """v's XSource as its model(s) (drawviews.xsource: an assembly view's model parts read back as the model)."""
    from . import drawviews as DV
    return DV.xsource(v)

def _views(page):
    return D.views_of(page)


def picked_page_objects(page):
    return [o for o in Gui.Selection.getSelection() if o in page.Views]


# =========================================================================== Edit
def update_all_views(page):
    """Edit > Update All Views: every view on every sheet of the drawing made again from the model."""
    doc = page.Document
    try:
        from . import drawdocprops
        drawdocprops.release(doc)          # sheets held on open (auto-update off) follow again
    except Exception as _fw_err:
        _fw_log("drawmenus.py:58", _fw_err)
    from . import drawviews
    views = [o for o in doc.Objects if o.isDerivedFrom("TechDraw::DrawViewPart")]
    for o in views + drawviews.old_shapes(views):
        o.touch()
    doc.recompute()
    return len(views)


# =========================================================================== View
DISPLAY = {"FreeWorks_DrawDisplayWireframe": "Wireframe", "FreeWorks_DrawDisplayHiddenVisible": "Hidden Lines Visible",
           "FreeWorks_DrawDisplayHiddenRemoved": "Hidden Lines Removed",
           "FreeWorks_DrawDisplayShadedEdges": "Shaded With Edges", "FreeWorks_DrawDisplayShaded": "Shaded"}


# View > Display on a drawing, as SOLIDWORKS: views whose Display Style says Use parent style follow their parent's new
# style (and their own children that do too), and a picked child given a style of its own stops using its parent's.
# Off: only the views picked (else all the sheet's) change; children keep the style they had.
DISPLAY_FOLLOWS_PARENT = True


def style_targets(views, picked, parent_of, children_of, uses_parent):
    """(views to restyle, views that stop using their parent's style). views: the ones View > Display acts on;
    picked: True when they were picked (not the whole sheet)."""
    out, seen = [], set()

    def add(v):
        if id(v) in seen:
            return
        seen.add(id(v))
        out.append(v)
        for c in children_of(v):
            if uses_parent(c):
                add(c)
    for v in views:
        add(v)
    ids = {id(v) for v in views}
    own = [v for v in views if picked and parent_of(v) is not None and id(parent_of(v)) not in ids
           and uses_parent(v)]                    # a parent picked with it: same style, the link stays
    return out, own


def set_style(style):
    from . import drawselect
    if not DISPLAY_FOLLOWS_PARENT:
        return drawselect.display_style(style)
    page = D.active_page()
    if page is None:
        return []
    picked = drawselect.picked_views()
    views = picked or list(D.views_of(page))
    if not views:
        return []
    uses = lambda v: getattr(v, "SWStyleFromParent", "1") == "1"
    targets, own = style_targets(views, bool(picked), drawselect.parent_of, drawselect.children_of, uses)
    doc = page.Document
    doc.openTransaction("Display Style")
    try:
        for v in own:
            drawselect._set(v, "SWStyleFromParent", "0")
        for v in targets:
            D.set_display_style(v, style)
    except BaseException:
        try:
            doc.abortTransaction()
        except Exception:
            pass
        raise
    doc.commitTransaction()
    doc.recompute()
    return targets


def draft_quality(page, on=None):
    """Draft Quality HLR/HLV: the picked views (else all) drawn coarse (TechDraw's CoarseView)."""
    from . import drawselect
    views = drawselect.picked_views() or _views(page)
    if on is None:
        on = not all(getattr(v, "CoarseView", False) for v in views)
    for v in views:
        try:
            v.CoarseView = on
        except Exception as _fw_err:
            _fw_log("drawmenus.py:89", _fw_err)
    page.Document.recompute()
    return on


def select_tool():
    """Tools > Selection > Select: the pointer back to picking (a running sheet tool ends, as Esc does)."""
    ended = False
    try:
        from . import drawdimtools
        if drawdimtools.SMART:
            drawdimtools.SMART[0].done()
            ended = True
    except Exception as _fw_err:
        _fw_log("drawmenus.py:103", _fw_err)
    try:
        from . import drawhud
        if drawhud.ACTIVE:
            drawhud.ACTIVE[0].done()
            ended = True
    except Exception as _fw_err:
        _fw_log("drawmenus.py:110", _fw_err)
    return ended


def _picked_or_all(page):
    from . import drawselect
    return drawselect.picked_views() or _views(page)


def lightweight(page, on):
    """Edit > Lightweight / Resolve: the picked views (else all) made lightweight (drawn coarse, the view keeps an
    SWLightweight mark) or resolved (drawn in full, then updated)."""
    views = _picked_or_all(page)
    for v in views:
        if "SWLightweight" not in v.PropertiesList:
            v.addProperty("App::PropertyBool", "SWLightweight", "FreeCAD", "Lightweight view (Edit > Resolve)")
        v.SWLightweight = bool(on)
        try:
            v.CoarseView = bool(on)
        except Exception as _fw_err:
            _fw_log("drawmenus.py:130", _fw_err)
        if not on:
            try:
                v.touch()
            except Exception as _fw_err:
                _fw_log("drawmenus.py:135", _fw_err)
    page.Document.recompute()
    return views


def sheet_dxf(page):
    """The sheet as DXF text, as File > Save As DXF writes it."""
    import os
    import tempfile
    from . import drawexport
    with tempfile.TemporaryDirectory(prefix="fw_dxf_", ignore_cleanup_errors=True) as folder:
        out = drawexport.write_dxf(page.Document, os.path.join(folder, "sheet.dxf"), [page])[0]
        with open(out, "r", encoding="utf-8", errors="replace") as f:
            return f.read()


def copy_to_dwg(page):
    text = sheet_dxf(page)
    data = QtCore.QMimeData()
    data.setText(text)
    for kind in ("image/vnd.dxf", "application/dxf"):
        data.setData(kind, QtCore.QByteArray(text.encode("utf-8")))
    QtWidgets.QApplication.clipboard().setMimeData(data)
    return text


def sheet_svg(page):
    import os
    import tempfile
    from . import drawexport
    with tempfile.TemporaryDirectory(prefix="fw_svg_", ignore_cleanup_errors=True) as folder:
        out = drawexport.write_svg(os.path.join(folder, "sheet.svg"), page)
        with open(out, "r", encoding="utf-8", errors="replace") as f:
            return f.read()


def copy_to_illustrator(page):
    text = sheet_svg(page)
    data = QtCore.QMimeData()
    data.setText(text)
    data.setData("image/svg+xml", QtCore.QByteArray(text.encode("utf-8")))
    QtWidgets.QApplication.clipboard().setMimeData(data)
    return text


def zoom_to_sheet(page):
    view = D.page_view(page)
    if view is None:
        return False
    w, h = D.sheet_size(page)
    view.fitInView(QtCore.QRectF(D.to_scene(0, h), D.to_scene(w, 0)).normalized(), QtCore.Qt.KeepAspectRatio)
    return True


def sheets(doc):
    return [o for o in doc.Objects if o.TypeId == "TechDraw::DrawPage"]


def step_sheet(page, step):
    """Previous Sheet / Next Sheet: the drawing's other sheet in front."""
    from . import drawsheet
    all_ = sheets(page.Document)
    if len(all_) < 2:
        return page
    nxt = all_[(all_.index(page) + step) % len(all_)]
    drawsheet.show_page(nxt)
    return nxt


ANNOTATION_TYPES = ("TechDraw::DrawViewDimension", "TechDraw::DrawViewBalloon", "TechDraw::DrawViewAnnotation",
                    "TechDraw::DrawRichAnno", "TechDraw::DrawLeaderLine", "TechDraw::DrawWeldSymbol",
                    "TechDraw::DrawTileWeld")


# The sheet's own annotations only (View > Hide/Show > Annotations and the Hide/Show Annotations click mode); off:
# every annotation of the drawing, whatever sheet it is on.
ANNOTATIONS_PER_SHEET = True


def annotations_of(page):
    out = []
    for o in page.Document.Objects:
        if ANNOTATIONS_PER_SHEET and not any(p is page for p in getattr(o, "InList", [])):
            continue
        if o.TypeId in ANNOTATION_TYPES:
            out.append(o)
        elif o.TypeId == "TechDraw::DrawViewSymbol" and getattr(o, "SWAnnotation", "") not in (
                "", "Block", "AutoBorder", "SheetSketch", "Markup", "MarkupNote", "ZoneLines", "ViewArrow"):
            out.append(o)
    return out


def _flag(page, name):
    return bool(getattr(page, name, True))


def _set_flag(page, name, on):
    if name not in page.PropertiesList:
        page.addProperty("App::PropertyBool", name, "FreeCAD", "View > Hide/Show")
    setattr(page, name, bool(on))


# View > Hide/Show > Annotations as SOLIDWORKS' display filter: it acts on this sheet only, and turning it back on
# shows only what it hid; annotations hidden one by one (Hide, Hide/Show Annotations, Hide dangling) stay hidden.
# Off: every annotation of the drawing (all sheets) is shown or hidden.
ANNOTATION_FILTER_KEEPS_HIDDEN = True
FILTER_MARK = "SWHiddenByFilter"


def filter_plan(items, on):
    """[(object, visible now, hidden by the filter)] -> (to hide, to show) for View > Hide/Show > Annotations."""
    if on:
        return [], [o for o, vis, by in items if by and not vis]
    return [o for o, vis, _by in items if vis], []


def _on_page(o, page):
    return any(p is page for p in getattr(o, "InList", []))


def _show_annotations_filtered(page, on):
    items = []
    for o in annotations_of(page):
        if not _on_page(o, page):
            continue
        try:
            items.append((o, bool(o.ViewObject.Visibility), bool(getattr(o, FILTER_MARK, False))))
        except Exception as _fw_err:
            _fw_log("drawmenus.py:annotation filter", _fw_err)
    hide, show = filter_plan(items, on)
    for o in hide:
        try:
            if FILTER_MARK not in o.PropertiesList:
                o.addProperty("App::PropertyBool", FILTER_MARK, "FreeCAD", "hidden by View > Hide/Show > Annotations")
                o.setPropertyStatus(FILTER_MARK, ["Hidden"])
            setattr(o, FILTER_MARK, True)
            o.ViewObject.Visibility = False
        except Exception as _fw_err:
            _fw_log("drawmenus.py:annotation filter hide", _fw_err)
    for o in show:
        try:
            setattr(o, FILTER_MARK, False)
            o.ViewObject.Visibility = True
        except Exception as _fw_err:
            _fw_log("drawmenus.py:annotation filter show", _fw_err)
    if on:
        for o, _vis, by in items:
            if by and o not in show:
                try:
                    setattr(o, FILTER_MARK, False)    # hidden again some other way meanwhile: that hide stays
                except Exception as _fw_err:
                    _fw_log("drawmenus.py:annotation filter mark", _fw_err)
    return on


def show_annotations(page, on=None):
    """View > Hide/Show > Annotations: every annotation on the sheet shown or hidden."""
    if on is None:
        on = not _flag(page, "SWShowAnnotations")
    _set_flag(page, "SWShowAnnotations", on)
    if ANNOTATION_FILTER_KEEPS_HIDDEN:
        return _show_annotations_filtered(page, on)
    for o in annotations_of(page):
        try:
            o.ViewObject.Visibility = on
        except Exception as _fw_err:
            _fw_log("drawmenus.py:242", _fw_err)
    return on


def show_markups(page, on=None):
    from . import drawmarkup
    if on is None:
        on = not _flag(page, "SWShowMarkups")
    _set_flag(page, "SWShowMarkups", on)
    for o in drawmarkup.markups_of(page):
        try:
            o.ViewObject.Visibility = on
        except Exception as _fw_err:
            _fw_log("drawmenus.py:255", _fw_err)
    return on


def show_link_variables(page, on=None):
    """View > Hide/Show > Annotation Link Variables (SolidWorks 2026: the text expressions of annotation links):
    notes linked to properties show their links ($PRP:"Description") instead of the values, until turned off."""
    from . import drawannot as DA
    if on is None:
        on = not bool(getattr(page, "SWShowLinkVariables", False))
    _set_flag(page, "SWShowLinkVariables", on)
    n = 0
    for o in list(page.Views):
        raw = getattr(o, "SWText", "") or ""
        if getattr(o, "SWAnnotation", "") != "Note" or "$PRP" not in raw:
            continue
        try:
            DA.redraw_note(o, raw if on else None)
            if "SWLinkedText" in o.PropertiesList:
                o.SWLinkedText = ""            # read again when the values come back
            n += 1
        except Exception as error:
            App.Console.PrintLog("FreeCAD: link variables: %s\n" % error)
    page.Document.recompute()
    return on


def show_grid(page, on=None):
    """View > Hide/Show > Grid: the sheet grid (TechDraw's page grid)."""
    vo = page.ViewObject
    if on is None:
        on = not bool(getattr(vo, "ShowGrid", False))
    try:
        vo.ShowGrid = on
    except Exception as _fw_err:
        _fw_log("drawmenus.py:290", _fw_err)
    return on


def zone_lines_svg(page):
    """Dashed zone lines across the sheet from its Automatic Border's zones (else 4 x 8)."""
    from . import drawmarkup
    w, h = D.sheet_size(page)
    rows, cols = 4, 8
    for o in drawmarkup.borders_of(page):
        try:
            rows, cols = (int(x) for x in o.SWBorderZones.split("x"))
        except Exception as _fw_err:
            _fw_log("drawmenus.py:303", _fw_err)
    m, t = 10.0, 5.0
    x0, y0, x1, y1 = m + t, m + t, w - m - t, h - m - t
    out = []
    for i in range(1, cols):
        x = x0 + (x1 - x0) * i / cols
        out.append('<line x1="%g" y1="%g" x2="%g" y2="%g"/>' % (x, y0, x, y1))
    for j in range(1, rows):
        y = y0 + (y1 - y0) * j / rows
        out.append('<line x1="%g" y1="%g" x2="%g" y2="%g"/>' % (x0, y, x1, y))
    return symbolbox.whole('<svg xmlns="http://www.w3.org/2000/svg" width="%gmm" height="%gmm" viewBox="0 0 %g %g">'
                           '<g stroke="#4080c0" stroke-width="0.18" stroke-dasharray="3 2" fill="none">%s</g></svg>'
                           % (w, h, w, h, "".join(out)))


def zone_lines(page, on=None):
    """View > User Interface > Zone Lines: the sheet's zones drawn across it (not printed in SolidWorks; here
    a symbol the user can hide again)."""
    doc = page.Document
    have = [o for o in page.Views if getattr(o, "SWAnnotation", "") == "ZoneLines"]
    if on is None:
        on = not have
    for o in have:
        try:
            page.removeView(o)
        except Exception as _fw_err:
            _fw_log("drawmenus.py:329", _fw_err)
        doc.removeObject(o.Name)
    if on:
        w, h = D.sheet_size(page)
        s = doc.addObject("TechDraw::DrawViewSymbol", "ZoneLines")
        s.Symbol = zone_lines_svg(page)
        page.addView(s)
        s.X, s.Y = w / 2.0, h / 2.0
        s.Label = "Zone Lines"
        s.addProperty("App::PropertyString", "SWAnnotation", "FreeCAD", "")
        s.SWAnnotation = "ZoneLines"
        try:
            s.LockPosition = True
        except Exception as _fw_err:
            _fw_log("drawmenus.py:343", _fw_err)
    doc.recompute()
    return on


# =========================================================================== File
_PRINTER = []


def printer():
    """The printer set up by File > Page Setup (paper, orientation), kept for Print."""
    if not _PRINTER:
        from .drawprint import print_support
        QtPrintSupport = print_support()
        p = QtPrintSupport.QPrinter(QtPrintSupport.QPrinter.HighResolution)
        prm = App.ParamGet(PARAM)
        if prm.GetBool("PageLandscape", True):
            p.setPageOrientation(QtGui.QPageLayout.Landscape)
        _PRINTER.append(p)
    return _PRINTER[0]


def page_setup():
    try:
        from . import drawprint
        page = D.active_page()
        if page is not None:
            return bool(drawprint.PageSetupDialog(page.Document).exec_())
    except Exception as error:
        App.Console.PrintLog("FreeCAD: Page Setup: %s\n" % error)
    from .drawprint import print_support
    QtPrintSupport = print_support()
    p = printer()
    dlg = QtPrintSupport.QPageSetupDialog(p, Gui.getMainWindow())
    dlg.setObjectName("SWPageSetup")
    if dlg.exec_():
        App.ParamGet(PARAM).SetBool("PageLandscape",
                                    p.pageLayout().orientation() == QtGui.QPageLayout.Landscape)
        return True
    return False


# =========================================================================== Insert
def add_hyperlink(page, url, obj=None, at=None):
    """Insert > Hyperlink: the picked note gets the link (blue, underlined; Ctrl+double-click opens it), or a
    new note with the link's text."""
    from . import drawblocks
    if obj is None:
        from . import drawannot as DA
        at = at or (D.sheet_size(page)[0] / 2.0, D.sheet_size(page)[1] / 2.0)
        body, reach = DA.note_svg(url, at, doc=page.Document)
        obj = DA.svg_symbol(page, "Note", body, reach, at, "Note%d" % (1 + len(
            [o for o in page.Document.Objects if getattr(o, "SWAnnotation", "") == "Note"])), "Note")
        obj.addProperty("App::PropertyString", "SWText", "FreeCAD", "note text")
        obj.SWText = url
    if "SWHyperlink" not in obj.PropertiesList:
        obj.addProperty("App::PropertyString", "SWHyperlink", "FreeCAD", "hyperlink")
    obj.SWHyperlink = url
    if "<text" in obj.Symbol and 'fill="#0000ee"' not in obj.Symbol:
        obj.Symbol = obj.Symbol.replace("<text ", '<text fill="#0000ee" text-decoration="underline" ')
    page.Document.recompute()
    return obj


def open_hyperlink(obj):
    url = getattr(obj, "SWHyperlink", "")
    if url:
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromUserInput(url))
        return True
    return False


def _sheet_items(doc):
    """A sheet metal part's cut list items (smcutlist), else []."""
    try:
        from . import smcutlist
        box = smcutlist.update(doc) if smcutlist.sheet_bodies(doc) else None
    except Exception as _fw_err:
        _fw_log("drawmenus.py:651", _fw_err)
        return []
    return list(box.Items) if box is not None else []


def weldment_views(page):
    from . import drawtables
    out = []
    for v in _views(page):
        for s in _fw_xs(v):
            if drawtables.cut_list_items(s.Document) or _sheet_items(s.Document):
                out.append((v, s.Document))
                break
    return out


def cut_list_rows(part):
    """The Weldment Cut List rows of a weldment (or sheet metal) part."""
    from . import drawtables
    rows = [["ITEM NO.", "QTY.", "DESCRIPTION", "LENGTH"]]
    for n, (name, desc, count, mat) in enumerate(drawtables.cut_list_items(part), 1):
        d, _, length = desc.partition(", LENGTH ")
        rows.append([str(n), str(count), d, length])
    sheets = _sheet_items(part) if len(rows) == 1 else []
    if sheets:
        # a sheet metal part's cut list: SolidWorks' sheet metal properties
        rows = [["ITEM NO.", "QTY.", "DESCRIPTION", "BOUNDING BOX LENGTH", "BOUNDING BOX WIDTH",
                 "SHEET METAL THICKNESS", "MATERIAL"]]
        for n, it in enumerate(sheets, 1):
            L, W, T = float(it.BoundingBoxLength or 0), float(it.BoundingBoxWidth or 0), float(it.SheetMetalThickness or 0)
            if not (L and W and T):
                L, W, T = _flat_size(it, (L, W, T))
            rows.append([str(n), "1", "Sheet", "%g" % L, "%g" % W, "%g" % T, it.Material or "-"])
    return rows


def _flat_size(item, have):
    """Bounding box length, width and thickness of a sheet metal body from its flat pattern view's shape, when the
    cut list item has not been computed (PC 11-11: 0 / 0 / 0)."""
    body = getattr(item, "Body", None)
    try:
        from . import smflatview
        fv = smflatview.flat_view(body.Document if body is not None else item.Document, create=False)
        bb = fv.Shape.BoundBox
        dims = sorted((bb.XLength, bb.YLength, bb.ZLength), reverse=True)
        t = have[2]
        if not t:
            from . import smflatten
            root = smflatten.root(body) if body is not None else None
            t = float(getattr(root, "Thickness", 0) or 0) or dims[2]
        return round(dims[0], 4), round(dims[1], 4), t
    except Exception as _fw_err:
        _fw_log("drawmenus.py:703", _fw_err)
        return have


def weldment_cut_list(page, view=None, at=None):
    """Insert > Tables > Weldment Cut List: ITEM NO., QTY., DESCRIPTION, LENGTH of the view's weldment."""
    from . import drawtables
    found = weldment_views(page)
    if view is not None:
        found = [f for f in found if f[0] is view] or found
    if not found:
        return None
    v, part = found[0]
    rows = cut_list_rows(part)
    w, h = D.sheet_size(page)
    at = at or (w - 80, h - 30)
    t = drawtables.make_table(page, rows, at, "Cut List%d" % (1 + len(
        [o for o in page.Document.Objects if getattr(o, "SWTable", "") == "CutList"])), "CutList",
        (60, 50, 220, 80) if len(rows[0]) == 4 else (40, 30, 50, 60, 60, 60, 60))
    t.addProperty("App::PropertyString", "SWTableView", "FreeCAD", "the view the table lists")
    t.SWTableView = v.Name
    t.addProperty("App::PropertyString", "SWTablePart", "FreeCAD", "the part document the cut list lists")
    t.SWTablePart = part.Name
    try:
        drawtables.remember_signature(t)
    except Exception as _fw_err:
        _fw_log("drawmenus.py:726", _fw_err)
    return t


# =========================================================================== Tools > Align (annotations)
def align(objs, how):
    """Tools > Align: Left, Right, Top, Bottom (the edges of texts and symbols, whatever their leaders do), Horizontal, Vertical
    (their middles) of the picked annotations and dimension texts; Space Evenly Across / Down."""
    from . import annobox
    objs = [o for o in objs if hasattr(o, "X") and hasattr(o, "Y")]
    if len(objs) < 2:
        return 0
    boxes = {o.Name: annobox.of(o) for o in objs}
    at = {o.Name: annobox.place(o) for o in objs}         # on the sheet: a dimension's own X, Y go by its view
    held = drawleaderstay.hold(objs)

    def to(o, value, k):
        by = value - at[o.Name][k]
        annobox.shift(o, 0.0 if k else by, by if k else 0.0)
    if how in ("Left", "Right", "Top", "Bottom"):
        side = {"Left": 0, "Bottom": 1, "Right": 2, "Top": 3}[how]
        v = (min if side < 2 else max)(b[side] for b in boxes.values())
        for o in objs:
            to(o, at[o.Name][side % 2] + v - boxes[o.Name][side], side % 2)
    elif how in ("Horizontal", "Vertical"):
        k = 1 if how == "Horizontal" else 0
        for o in objs[1:]:
            to(o, at[objs[0].Name][k], k)
    elif how in ("Across", "Down"):
        k = 0 if how == "Across" else 1
        objs = sorted(objs, key=lambda o: at[o.Name][k])
        a, b = at[objs[0].Name][k], at[objs[-1].Name][k]
        for i, o in enumerate(objs):
            to(o, a + (b - a) * i / (len(objs) - 1), k)
    elif how in ("TightAcross", "TightDown"):
        # Space Tightly: each one put against the one before, edge to edge, from the first
        k, lo, hi = (0, 0, 2) if how == "TightAcross" else (1, 1, 3)
        objs = sorted(objs, key=lambda o: at[o.Name][k])
        edge = boxes[objs[0].Name][hi]
        for o in objs[1:]:
            b = boxes[o.Name]
            to(o, at[o.Name][k] + edge - b[lo], k)
            edge += b[hi] - b[lo]
    elif how == "BetweenLines":
        # Align Between Lines: the inner ones centred between the outermost two (left and right)
        objs = sorted(objs, key=lambda o: at[o.Name][0])
        if len(objs) >= 3:
            mid = (at[objs[0].Name][0] + at[objs[-1].Name][0]) / 2.0
            for o in objs[1:-1]:
                to(o, mid, 0)
    elif how == "Stagger":
        # Stagger: every other one stepped out, so stacked dimension texts do not sit on each other
        objs = sorted(objs, key=lambda o: at[o.Name][1])
        step = max(3.5, max(boxes[o.Name][2] - boxes[o.Name][0] for o in objs) + 2.0)
        for i, o in enumerate(objs):
            to(o, at[objs[0].Name][0] + (step if i % 2 else 0.0), 0)
    drawleaderstay.put(held)
    objs[0].Document.recompute()
    return len(objs)


ALIGN = {"FreeWorks_DrawAlignLeft": "Left", "FreeWorks_DrawAlignRight": "Right", "FreeWorks_DrawAlignTop": "Top",
         "FreeWorks_DrawAlignBottom": "Bottom", "FreeWorks_DrawAlignHorizontal": "Horizontal",
         "FreeWorks_DrawAlignVertical": "Vertical", "FreeWorks_DrawSpaceEvenlyAcross": "Across",
         "FreeWorks_DrawSpaceEvenlyDown": "Down",
         "FreeWorks_DrawSpaceTightlyAcross": "TightAcross", "FreeWorks_DrawSpaceTightlyDown": "TightDown",
         "FreeWorks_DrawAlignBetweenLines": "BetweenLines", "FreeWorks_DrawStagger": "Stagger",
         "FreeWorks_DrawAlignDimTextTop": "Top", "FreeWorks_DrawAlignDimTextBottom": "Bottom",
         "FreeWorks_DrawAlignDimTextLeft": "Left", "FreeWorks_DrawAlignDimTextRight": "Right"}
ALIGN_NAMES = {"Across": "Space Evenly Across", "Down": "Space Evenly Down", "TightAcross": "Space Tightly Across",
               "TightDown": "Space Tightly Down", "BetweenLines": "Align Between Lines", "Stagger": "Stagger"}


# =========================================================================== Tools > Align Drawing View
def picked_edge():
    """(view, edge) of a picked view edge, else (None, None)."""
    for s in Gui.Selection.getSelectionEx():
        o = s.Object
        if o.isDerivedFrom("TechDraw::DrawViewPart"):
            for sub in s.SubElementNames:
                if sub.startswith("Edge"):
                    try:
                        from . import drawannot as DA
                        return o, DA.edge(o, int(sub[4:]))
                    except Exception as _fw_err:
                        _fw_log("drawmenus.py:830", _fw_err)
    return None, None


def align_edge(view, edge, horizontal=True):
    """Align Drawing View > Horizontal Edge / Vertical Edge: the view turned so the edge lies flat (upright)."""
    import math
    a, b = edge.Vertexes[0].Point, edge.Vertexes[-1].Point
    ang = math.degrees(math.atan2(b.y - a.y, b.x - a.x))
    target = 0.0 if horizontal else 90.0
    turn = target - ang
    while turn > 90:
        turn -= 180
    while turn < -90:
        turn += 180
    view.Rotation = (float(view.Rotation) + turn) % 360.0
    view.Document.recompute()
    return turn


def projected_angle(view):
    """Align Drawing View > Projected Angle: a view turned on the sheet (Horizontal/Vertical Edge, Horizontal to
    Sheet, Rotate View) goes back to the angle its projection gives it."""
    if abs(float(view.Rotation) % 360.0) < 1e-9:
        return False
    view.Rotation = 0.0
    view.Document.recompute()
    return True


def rotate_view(view, deg):
    view.Rotation = (float(view.Rotation) + deg) % 360.0
    view.Document.recompute()


# =========================================================================== the menus
S = None
DRAWING_MENUS = (
    ("&File", (
        ("New...", "SWStyle_NewDocument|Std_New"), ("Open...", "SWStyle_Open|Std_Open"), ("Open Recent", "fn:recent"),
        ("Close", "Std_CloseActiveWindow"), S,
        ("Save", "SWStyle_Save|Std_Save"), ("Save As...", "SWStyle_SaveAs|Std_SaveAs"),
        ("Save Sheet Format...", "FreeWorks_DrawSaveSheetFormat"), ("Save All", "Std_SaveAll"), S,
        ("Page Setup...", "FreeWorks_DrawPageSetup"), ("Print Preview...", "FreeWorks_DrawPrintPreview|SWStyle_PrintPreview|Std_PrintPreview"),
        ("Print...", "FreeWorks_DrawPrint|SWStyle_Print|Std_Print"), S,
        ("Publish to 3D Viewer", "SWStyle_PublishViewer"), S,
        ("Share", "SWStyle_Share"), ("Pack and Go...", "FreeWorks_DrawPackAndGo"), ("Send To...", "SWStyle_SendTo"), S,
        ("Reload...", "Std_Revert"), ("Find References...", "FreeWorks_DrawFindReferences"),
        ("Properties...", "Std_ProjectInfo"), S,
        ("Exit", "Std_Quit"),
    )),
    ("&Edit", (
        ("Undo", "Std_Undo"), ("Redo", "Std_Redo"), ("Repeat Last Command", "SWStyle_RepeatLastCommand|Std_RepeatLastCommand"), S,
        ("Select All", "FreeWorks_DrawSelectAll|Std_SelectAll"), ("Cut", "FreeWorks_DrawCut|Std_Cut"),
        ("Copy", "FreeWorks_DrawCopy|Std_Copy"), ("Paste", "FreeWorks_DrawPaste|Std_Paste"),
        ("Delete", "FreeWorks_DrawDelete|Std_Delete"), S,
        ("Rebuild", "SWStyle_Rebuild|Std_Refresh"), ("Update View", "FreeWorks_DrawUpdateView"),
        ("Update All Views", "FreeWorks_DrawUpdateAllViews"),
        ("Object", (("Display Content", "SWStyle_ObjectDisplayContent"), ("Display as Icon", "SWStyle_ObjectDisplayIcon"),
                    ("Reset Size", "SWStyle_ObjectResetSize"))), S,
        ("Sheet", "FreeWorks_DrawEditSheet"), ("Sheet Format", "FreeWorks_DrawEditSheetFormat"), S,
        ("Lightweight", "FreeWorks_DrawLightweight"), ("Resolve", "FreeWorks_DrawResolve"),
        ("Resolve Drawing", "FreeWorks_DrawResolveDrawing"), S,
        ("Properties...", "FreeWorks_DrawViewProperties"),
        ("Copy to DWG format", "FreeWorks_DrawCopyToDWG"), S,
        ("Copy to Adobe Illustrator", "FreeWorks_DrawCopyToIllustrator"),
    )),
    ("&View", (
        ("Redraw", "SWStyle_Redraw|TechDraw_RedrawPage"),
        ("Screen Capture", (("Image Capture", "Std_ViewScreenShot"),
                            # mbar-1126: SW MENU 33 has the video pair too; only the one that applies shows
                            ("Record Video...", "SWStyle_RecordVideo"),
                            ("Stop Video Record", "SWStyle_StopVideoRecord"))), S,
        ("Display", (
            ("Wireframe", "FreeWorks_DrawDisplayWireframe"),
            ("Hidden Lines Visible", "FreeWorks_DrawDisplayHiddenVisible"),
            ("Hidden Lines Removed", "FreeWorks_DrawDisplayHiddenRemoved"),
            ("Shaded With Edges", "FreeWorks_DrawDisplayShadedEdges"), ("Shaded", "FreeWorks_DrawDisplayShaded"), S,
            ("Draft Quality HLR/HLV", "FreeWorks_DrawDraftQuality"), S,
            ("Tangent Edges Visible", "FreeWorks_DrawTangentVisible"),
            ("Tangent Edges With Font", "FreeWorks_DrawTangentWithFont"),
            ("Tangent Edges Removed", "FreeWorks_DrawTangentRemoved"), S,      # mbar-1126: MENU 33 separator
            ("Tangent Edges With Hidden Ends", "FreeWorks_DrawTangentWithHiddenEnds"),
        )),
        ("Modify", (
            ("Zoom to Fit", "SWStyle_ZoomFit|Std_ViewFitAll"), ("Zoom to Sheet", "FreeWorks_DrawZoomToSheet"),
            ("Zoom to Area", "FreeWorks_DrawZoomArea|Std_ViewBoxZoom"), ("Zoom In/Out", "FreeWorks_DrawZoomInOut|Std_ViewZoomIn"),     # drawrows-1126: Drawings land352 drag tool
            ("Zoom to Selection", "Std_ViewFitSelection"), ("Zoom to Markup View", "FreeWorks_DrawZoomToMarkup"),
            ("Zoom About Screen Center", "FreeWorks_DrawZoomAboutCenter"), ("Pan", "FreeWorks_DrawPan"),
            ("Rotate View...", "FreeWorks_DrawRotateView"),
            ("Previous View", "FreeWorks_DrawPreviousView"), ("3D Drawing View", "FreeWorks_Draw3DDrawingView"),
        )), S,
        ("Hide / Show", (
            ("Markups", "FreeWorks_DrawShowMarkups"), S,
            ("Grid", "FreeWorks_DrawShowGrid"), S,
            ("Annotations", "FreeWorks_DrawShowAnnotations"),
            ("Annotation Link Variables", "FreeWorks_DrawShowLinkVariables"),
            ("Hide/Show Annotations", "FreeWorks_DrawHideShowAnnotations"),
            ("Hidden Views", "FreeWorks_DrawShowHiddenViews"),
        )), S,
        ("Previous Sheet", "FreeWorks_DrawPreviousSheet"), ("Next Sheet", "FreeWorks_DrawNextSheet"), S,
        ("Toolbars", "fn:sw_toolbars"), ("Workspace", "fn:workspace"),
        ("User Interface", (("Zone Lines", "FreeWorks_DrawZoneLines"),)),
        ("Full Screen", "Std_MainFullscreen"),
    )),
    # Insert: the features thread's drawing Insert menu (features/45, MENU 33 order); its drawing-only entries
    # from here: Annotations > Block... FreeWorks_DrawInsertBlock, Tables > Weldment Cut List
    # FreeWorks_DrawWeldmentCutList, Weld / Bend / Punch Table, Make Section Line, Hyperlink... on a drawing
    # FreeWorks_DrawHyperlink.
    ("&Tools", (
        ("FreeCAD Applications", (("FreeCAD Task Scheduler...", "SWStyle_TaskScheduler"),)),
        ("Lifecycle and Collaboration", (("Lock", "SWStyle_MakeReadOnly"), ("Unlock", "SWStyle_GetWriteAccess"),
                                         ("Reload from Server", "Std_Revert"), ("Properties", "Std_ProjectInfo"))),
        ("Xpress Products", (("Design Automation...", "SWStyle_DriveWorksXpress"),)), S,
        ("Selection", (("Select", "FreeWorks_DrawSelectTool"), ("Magnified Selection", "SWStyle_MagnifiedSelection"),
                       ("Box Selection", "SWStyle_BoxSelection"), ("Lasso Selection", "SWStyle_LassoSelection"),
                       ("Select over Geometry", "FreeWorks_DrawSelectOverGeometry|SWStyle_BoxSelection|Std_BoxSelection"),     # SW 2024: after Lasso; drawrows-1126: land353 T
                       ("Select All", "FreeWorks_DrawSelectAll|Std_SelectAll"),
                       ("Invert Selection", "SWStyle_InvertSelection"))), S,
        ("Compare", (
            ("DrawCompare...", "SWStyle_DrawCompare"), ("Documents...", "SWStyle_CompareDocuments"),
            ("Features...", "SWStyle_CompareFeatures"), ("Geometry...", "SWStyle_CompareGeometry"),
            ("BOM...", "SWStyle_CompareBOM"),
            ("3D PMI...", "SWStyle_Compare3DPMI"), S, ("Report Manager...", "SWStyle_CompareReportManager"),
        )),
        ("Find/Modify", (("Find and Replace Annotation...", "SWStyle_FindReplaceAnnotation"),)),
        ("Design Checker", (
            ("Check Active Document", "SWStyle_DesignCheckActive"),
            ("Check Against Existing File...", "SWStyle_DesignCheckFile"),
            ("Build Checks", "SWStyle_DesignCheckBuild"), ("Learn Checks Wizard", "SWStyle_DesignCheckLearn"),
        )),
        ("Spell Checker...", "FreeWorks_DrawSpellChecker"), ("Format Painter...", "FreeWorks_DrawFormatPainter"), S,
        ("Drawing Tools", TD_MENU), S,
        ("Replace Model...", "FreeWorks_DrawReplaceModel"),
        ("Align Drawing View", (
            ("Horizontal Edge", "FreeWorks_DrawAlignHorizontalEdge"),
            ("Vertical Edge", "FreeWorks_DrawAlignVerticalEdge"),
            ("Horizontal To Another View", "FreeWorks_DrawAlignHorizontalCenter"),
            ("Vertical To Another View", "FreeWorks_DrawAlignVerticalCenter"),
            ("Break Alignment", "FreeWorks_DrawBreakAlignment"), S,
            ("Horizontal to Sheet Clockwise", "FreeWorks_DrawRotateClockwise"),
            ("Horizontal to Sheet Counterclockwise", "FreeWorks_DrawRotateCounterclockwise"),
            ("Projected Angle", "FreeWorks_DrawProjectedAngle"), S,
            ("Default Alignment", "FreeWorks_DrawDefaultAlignment"),
        )), S,
        ("Align", (
            ("Align Left", "FreeWorks_DrawAlignLeft"), ("Align Right", "FreeWorks_DrawAlignRight"),
            ("Align Top", "FreeWorks_DrawAlignTop"), ("Align Bottom", "FreeWorks_DrawAlignBottom"),
            # menubar-1121: in SolidWorks' order (sldresu MENU 33): Align Between Lines before the first line, Space
            # Evenly and Align Collinear by those names, the DimText rows in the same group; Align Parallel/Concentric
            # is under Tools > Dimensions there. Break Alignment (FreeCAD's own) stays, after Stagger.
            ("Align Horizontal", "FreeWorks_DrawAlignHorizontal"), ("Align Vertical", "FreeWorks_DrawAlignVertical"),
            ("Align Between Lines", "FreeWorks_DrawAlignBetweenLines"), S,
            ("Space Evenly Across", "FreeWorks_DrawSpaceEvenlyAcross"),
            ("Space Evenly Down", "FreeWorks_DrawSpaceEvenlyDown"),
            ("Space Tightly Across", "FreeWorks_DrawSpaceTightlyAcross"),
            ("Space Tightly Down", "FreeWorks_DrawSpaceTightlyDown"), S,
            ("Auto Arrange", "FreeWorks_DrawDimAutoArrange"),
            ("Space Evenly", "FreeWorks_DrawDimSpaceEvenly"),
            ("Align Collinear", "FreeWorks_DrawDimAlignCollinear"),
            ("Stagger", "FreeWorks_DrawStagger"), ("Break Alignment", "FreeWorks_DrawDimBreakAlignment"),
            ("Align DimText Top", "FreeWorks_DrawAlignDimTextTop"),
            ("Align DimText Bottom", "FreeWorks_DrawAlignDimTextBottom"),
            ("Align DimText Left", "FreeWorks_DrawAlignDimTextLeft"),
            ("Align DimText Right", "FreeWorks_DrawAlignDimTextRight"), S,
            ("Group", (("Group", "FreeWorks_DrawDimAlignParallel"),
                       ("Remove From Group", "FreeWorks_DrawDimBreakAlignment"),
                       ("Ungroup", "FreeWorks_DrawDimBreakAlignment"))),
        )), S,
        ("Sketch Entities", (      # SolidWorks' drawing Tools > Sketch Entities, in its order (land88)
            ("Line", "FreeWorks_DrawSketchLine"), ("Corner Rectangle", "FreeWorks_DrawSketchRectangle"),
            ("Center Rectangle", "FreeWorks_DrawSketchCenterRectangle"),
            ("3 Point Corner Rectangle", "FreeWorks_DrawSketch3PointCornerRect"),
            ("3 Point Center Rectangle", "FreeWorks_DrawSketch3PointCenterRect"),
            ("Parallelogram", "FreeWorks_DrawSketchParallelogram"), ("Straight Slot", "FreeWorks_DrawSketchSlot"),
            ("Centerpoint Straight Slot", "FreeWorks_DrawSketchCenterSlot"),
            ("3 Point Arc Slot", "FreeWorks_DrawSketchArcSlot"),
            ("Centerpoint Arc Slot", "FreeWorks_DrawSketchCenterArcSlot"), ("Polygon", "FreeWorks_DrawSketchPolygon"),
            S, ("Circle", "FreeWorks_DrawSketchCircle"), ("Perimeter Circle", "FreeWorks_DrawSketchPerimeterCircle"),
            ("Centerpoint Arc", "FreeWorks_DrawSketchArc"), ("Tangent Arc", "FreeWorks_DrawSketchTangentArc"),
            ("3 Point Arc", "FreeWorks_DrawSketchThreePointArc"), S,
            ("Ellipse", "FreeWorks_DrawSketchEllipse"), ("Partial Ellipse", "FreeWorks_DrawSketchPartialEllipse"),
            ("Parabola", "FreeWorks_DrawSketchParabola"), ("Conic", "FreeWorks_DrawSketchConic"),
            ("Spline", "FreeWorks_DrawSketchSpline"), ("Style Spline", "FreeWorks_DrawSketchStyleSpline"),
            ("Point", "FreeWorks_DrawSketchPoint"), ("Centerline", "FreeWorks_DrawSketchCenterline"),
            ("Midpoint Line", "FreeWorks_DrawSketchMidpointLine"), ("Plane", "cat:Plane"),
        )),
        ("Sketch Tools", (
            ("Fillet...", "FreeWorks_DrawSketchFillet"), ("Chamfer...", "FreeWorks_DrawSketchChamfer"),
            ("Offset Entities...", "FreeWorks_DrawOffsetEntities"), ("Convert Entities", "FreeWorks_DrawConvertEntities"),
            ("Silhouette Entities", "cat:SilhouetteEntities"), ("Intersection Curve", "cat:IntersectionCurve"),
            ("Face Curves", "cat:FaceCurves"), S,
            ("Segment...", "FreeWorks_DrawSegment"), ("Trim", "FreeWorks_DrawTrimEntities"),
            ("Extend", "FreeWorks_DrawExtend"), ("Split Entities", "FreeWorks_DrawSplitEntities"),
            ("Jog Line", "FreeWorks_DrawJogLine"), ("Construction Geometry", "FreeWorks_DrawConstructionGeometry"),
            ("Make Path", "FreeWorks_DrawMakePath"), S,
            ("Mirror", "FreeWorks_DrawMirrorEntities"), ("Dissolve", "FreeWorks_DrawDissolve"),
            ("Dynamic Mirror", "FreeWorks_DrawDynamicMirror"), ("Stretch Entities...", "FreeWorks_DrawStretchEntities"),
            ("Move...", "FreeWorks_DrawMoveEntities"), ("Rotate...", "FreeWorks_DrawRotateEntities"),
            ("Scale...", "FreeWorks_DrawScaleEntities"), ("Copy...", "FreeWorks_DrawCopyEntities"),
            ("Replace Entity...", "cat:ReplaceEntity"),
            ("Linear Pattern...", "FreeWorks_DrawLinearSketchPattern"),
            ("Circular Pattern...", "FreeWorks_DrawCircularSketchPattern"), S,
            ("Edit Polygon...", "FreeWorks_DrawEditPolygon"), S,
            ("SketchXpert...", "cat:SketchXpert"),
            ("Align", (("Sketch", "cat:AlignSketch"), ("Align Grid/Origin...", "cat:AlignGridOrigin"))),
            ("Modify...", "FreeWorks_DrawModifySketch"), ("Close Sketch to Model", "cat:CloseSketchToModel"), S,
            ("Sketch Picture...", "cat:SketchPicture"), ("Area Hatch/Fill", "FreeWorks_DrawAreaHatch"),
        )),
        ("Sketch Settings", (
            ("Automatic Relations", "SWStyle_AutomaticRelations"), ("Automatic Solve", "SWStyle_AutomaticSolve"),
            ("Enable Snapping", "SWStyle_QuickSnapsToggle"), ("Shaded Sketch Contours", "cat:ShadedSketchContours"),
            ("No Solve Move", "cat:NoSolveMove"), ("Detach Segment on Drag", "cat:DetachSegmentOnDrag"),
            ("Override Dims on Drag/Move", "cat:OverrideDimsOnDrag"),
        )),
        ("Spline Tools", (
            ("Add Tangency Control", "cat:AddTangencyControl"), ("Add Curvature Control", "cat:AddCurvatureControl"),
            ("Insert Spline Point", "FreeWorks_DrawInsertSplinePoint"),
            ("Insert Control Vertex", "cat:InsertControlVertex"), ("Simplify Spline...", "cat:SimplifySpline"),
            ("Convert to Style Spline...", "cat:ConvertToStyleSpline"),
            ("Convert to Generic Spline...", "cat:ConvertToGenericSpline"), ("Convert to Spline...", "cat:ConvertToSpline"),
            ("Fit Spline...", "cat:FitSpline"), S,
            ("Show Spline Handles", "cat:ShowSplineHandles"), ("Show Spline Control Polygon", "cat:ShowSplineControlPolygon"),
            ("Show Inflection Points", "cat:ShowInflectionPoints"),
            ("Show Minimum Radius of Curvature", "cat:ShowMinimumRadius"), ("Show Curvature", "cat:ShowCurvatureCombs"),
        )),
        ("Dimensions", (
            ("Smart", "FreeWorks_DrawSmartDimension|FreeWorks_SmartDimension"), ("Horizontal", "FreeWorks_DrawHorizontalDimension|TechDraw_HorizontalDimension"),
            ("Vertical", "FreeWorks_DrawVerticalDimension|TechDraw_VerticalDimension"), ("Baseline", "FreeWorks_DrawBaselineDimension"),
            ("Chain", "FreeWorks_DrawChainDimension|TechDraw_ExtensionCreateHorizChainDimension"),
            ("Symmetric", "FreeWorks_DrawSymmetricDiameter"),
            ("Ordinate", "FreeWorks_DrawOrdinateDimension"),
            ("Horizontal Ordinate", "FreeWorks_DrawHorizontalOrdinate"),
            ("Vertical Ordinate", "FreeWorks_DrawVerticalOrdinate"),
            ("Angular Running Dimension", "FreeWorks_DrawAngularRunning"),
            ("Path Length", "TechDraw_ExtensionArcLengthAnnotation"),
            ("Chamfer", "FreeWorks_DrawChamferDimension"), S,
            ("Attach Dimensions", "TechDraw_DimensionRepair"),
            ("Align Collinear/Radial", "FreeWorks_DrawDimAlignCollinear"),       # menubar-1121: as SolidWorks
            ("Align Parallel/Concentric", "FreeWorks_DrawDimAlignParallel"),
            ("Dangling Annotations...", "FreeWorks_DrawDanglingAnnotations"), S,
            ("Autodimension...", "FreeWorks_DrawAutodimension"),
        )),
        ("Relations", (
            ("Add...", "FreeWorks_DrawAddRelation"), ("Display/Delete...", "FreeWorks_DrawDisplayDeleteRelations"),
            ("Scan Equal...", "FreeWorks_DrawScanEqual"), ("Constrain All", "FreeWorks_DrawConstrainAll"),
            ("Quick Snaps", "fn:draw_quick_snaps"),     # toolsins-1126: a submenu, as SolidWorks (MENU 33)
        )),
        ("Block", (
            ("Make", "FreeWorks_DrawMakeBlock"), ("Edit", "FreeWorks_DrawEditBlock"),
            ("Insert...", "FreeWorks_DrawInsertBlock"), ("Add/Remove Entities", "FreeWorks_DrawBlockAddRemove"),
            ("Rebuild", "FreeWorks_DrawRebuildBlock"), ("Save...", "FreeWorks_DrawSaveBlock"),
            ("Explode", "FreeWorks_DrawExplodeBlock"),
        )), S,
        ("Large Assembly Settings", "SWStyle_LargeAssemblyMode"), S,
        ("Macro", (("Edit...", "SWStyle_MacroEdit"), ("New...", "SWStyle_MacroNew"), ("Record", "Std_DlgMacroRecord"),
                   ("Run...", "SWStyle_MacroRun"), ("Stop", "SWStyle_MacroStop"), ("Macros...", "Std_DlgMacroExecute"))), S,   # extapps91
        ("Evaluate", (("Measure...", "SWStyle_Measure|Std_Measure"), ("Markup View", "FreeWorks_DrawShowMarkups"), ("Section Properties...", "FreeWorks_DrawSectionProperties"),
                      ("Performance Evaluation", "cat:PerformanceEvaluation"),
                      ("Previous Release Check", "SWStyle_PreviousReleaseCheck"))), S,
        ("Add-Ins...", "SWStyle_AddIns|Std_AddonMgr"), ("Save/Restore Settings...", "SWStyle_SaveRestoreSettings"),
        ("Customize...", "SWStyle_Customize|Std_DlgCustomize"), ("Options...", "SWStyle_Options|Std_DlgPreferences"),
    )),
)


def command_for(target):
    """The first of "A|B" alternatives that FreeCAD has (SWStyle_ commands come from the interface)."""
    have = Gui.listCommands()
    for t in target.split("|"):
        if t.startswith("cat:"):
            for n in _catalog_natives(t[4:]):
                if n in have:
                    return n
        elif t in have:
            return t
    return None


def _catalog_natives(key):
    """The commands the CommandManager catalog runs for key (the part menus' entries: "cat:Key" here)."""
    try:
        from . import catalog
        for c in getattr(catalog, "_ALL", ()):
            if c.key == key:
                return list(c.natives)
    except Exception as _fw_err:
        _fw_log("drawmenus.py:1100", _fw_err)
    return []


def menu_commands():
    """Every FreeCAD command DRAWING_MENUS names, "A|B" as written (for the checks)."""
    out = []

    def walk(entries):
        for e in entries:
            if e is None:
                continue
            label, target = e
            if isinstance(target, (tuple, list)):
                walk(target)
            elif not target.startswith("fn:"):
                out.append(target)
    for _title, entries in DRAWING_MENUS:
        walk(entries)
    return out


# =========================================================================== commands
COMMANDS = {
    "FreeWorks_DrawSelectTool": ("Select", "edit-select-all",
                                 "Back to picking: ends the sheet tool that is running (Smart Dimension, Zoom to Area)."),
    "FreeWorks_DrawLightweight": ("Lightweight", "TechDraw_View",
                                  "Makes the picked views (else all) lightweight: drawn coarse, quicker to work with."),
    "FreeWorks_DrawResolve": ("Resolve", "TechDraw_View",
                              "Resolves the picked lightweight views (else all): drawn in full again."),
    "FreeWorks_DrawCopyToDWG": ("Copy to DWG format", "TechDraw_ExportPageDXF",
                                "Copies the sheet to the clipboard as a DXF drawing, to paste into a 2D CAD program."),
    "FreeWorks_DrawCopyToIllustrator": ("Copy to Adobe Illustrator", "TechDraw_ExportPageSVG",
                                        "Copies the sheet to the clipboard as vector art (SVG)."),
    "FreeWorks_DrawUpdateAllViews": ("Update All Views", "TechDraw_View", "Updates every view on every sheet."),
    "FreeWorks_DrawDraftQuality": ("Draft Quality HLR/HLV", "TechDraw_View", "Draws the views coarse, faster."),
    "FreeWorks_DrawZoomToSheet": ("Zoom to Sheet", "TechDraw_View", "Zooms to show the whole sheet."),
    "FreeWorks_DrawPreviousSheet": ("Previous Sheet", "TechDraw_PageDefault", "Shows the previous sheet."),
    "FreeWorks_DrawNextSheet": ("Next Sheet", "TechDraw_PageDefault", "Shows the next sheet."),
    "FreeWorks_DrawShowAnnotations": ("Annotations", "TechDraw_Annotation", "Shows or hides the annotations."),
    "FreeWorks_DrawHideShowAnnotations": ("Hide/Show Annotations", "TechDraw_Annotation",
                                          "Hidden annotations are drawn faint: click one to hide or show it."),
    "FreeWorks_DrawShowMarkups": ("Markups", "TechDraw_Annotation", "Shows or hides the markups."),
    "FreeWorks_DrawShowLinkVariables": ("Annotation Link Variables", "TechDraw_Annotation",
                                        "Shows the text expressions of linked notes ($PRP...) instead of their values."),
    "FreeWorks_DrawShowGrid": ("Grid", "TechDraw_PageDefault", "Shows or hides the sheet grid."),
    "FreeWorks_DrawZoneLines": ("Zone Lines", "TechDraw_PageTemplate", "Shows or hides the sheet's zone lines."),
    "FreeWorks_DrawFindReferences": ("Find References...", "TechDraw_View", "Lists the files the drawing uses."),
    "FreeWorks_DrawPackAndGo": ("Pack and Go...", "TechDraw_View",
                                "Copies the drawing and the files it uses into one folder."),
    "FreeWorks_DrawPageSetup": ("Page Setup...", "TechDraw_PageDefault", "Paper and orientation for printing."),
    "FreeWorks_DrawHyperlink": ("Hyperlink...", "TechDraw_Annotation", "Adds a hyperlink to a note."),
    "FreeWorks_DrawWeldmentCutList": ("Weldment Cut List", "TechDraw_Spreadsheet",
                                      "Adds the weldment's cut list table."),
    "FreeWorks_DrawAlignHorizontalEdge": ("Horizontal Edge", "TechDraw_View",
                                          "Turns the view so the picked edge is horizontal."),
    "FreeWorks_DrawAlignVerticalEdge": ("Vertical Edge", "TechDraw_View",
                                        "Turns the view so the picked edge is vertical."),
    "FreeWorks_DrawProjectedAngle": ("Projected Angle", "TechDraw_View",
                                     "Turns the picked view back to its projected angle."),
    "FreeWorks_DrawRotateClockwise": ("Horizontal to Sheet Clockwise", "TechDraw_View",
                                      "Turns the picked view 90 degrees clockwise."),
    "FreeWorks_DrawRotateCounterclockwise": ("Horizontal to Sheet Counterclockwise", "TechDraw_View",
                                             "Turns the picked view 90 degrees counterclockwise."),
}
for _n, _s in DISPLAY.items():
    COMMANDS[_n] = (_s, "TechDraw_View", "%s on the picked views (all views when none is picked)." % _s)
for _n, _h in ALIGN.items():
    COMMANDS[_n] = (("Align DimText " + _h) if "DimText" in _n else ALIGN_NAMES.get(_h, "Align " + _h),
                    "TechDraw_Annotation", "Lines up the picked annotations.")

TOGGLES = {"FreeWorks_DrawShowAnnotations": "SWShowAnnotations", "FreeWorks_DrawShowMarkups": "SWShowMarkups"}


def save_first(doc, what):
    """SolidWorks keeps Pack and Go / Find References live on a new drawing and asks to save it first."""
    r = QtWidgets.QMessageBox.question(Gui.getMainWindow(), what,
                                       "%s needs the drawing saved. Save it now?" % what,
                                       QtWidgets.QMessageBox.Save | QtWidgets.QMessageBox.Cancel,
                                       QtWidgets.QMessageBox.Save)
    if r != QtWidgets.QMessageBox.Save:
        return False
    try:
        Gui.setActiveDocument(doc.Name)
        if D.temp_path(doc):
            return bool(D.save_as_first(doc)) and not D.temp_path(doc)   # a new drawing: its first Save
        return D.save_model(doc)                 # the FreeWorks Save As box, not Std_SaveAs's native one
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: %s: %s\n" % (what, error))
    return bool(doc.FileName)


class _Command:
    def __init__(self, name):
        self.name = name
        self.text, self.pixmap, self.tip = COMMANDS[name]

    def GetResources(self):
        r = {"MenuText": self.text, "ToolTip": self.tip, "Pixmap": D.pixmap(self.pixmap)}
        if self.name in TOGGLES or self.name in ("FreeWorks_DrawShowGrid", "FreeWorks_DrawZoneLines",
                                                 "FreeWorks_DrawShowLinkVariables"):
            r["Checkable"] = True
        return r

    def IsActive(self):
        page = D.active_page()
        if page is None or D.busy() or not D.sheet_shown(page):
            return False
        n = self.name
        if n in ("FreeWorks_DrawPreviousSheet", "FreeWorks_DrawNextSheet"):
            return len(sheets(page.Document)) > 1
        if n in ALIGN:
            return len(picked_page_objects(page)) >= 2
        if n in ("FreeWorks_DrawAlignHorizontalEdge", "FreeWorks_DrawAlignVerticalEdge"):
            return picked_edge()[0] is not None
        if n in ("FreeWorks_DrawRotateClockwise", "FreeWorks_DrawRotateCounterclockwise"):
            from . import drawselect
            return bool(drawselect.picked_views())
        if n == "FreeWorks_DrawProjectedAngle":
            from . import drawselect
            return bool(drawselect.picked_views())
        if n == "FreeWorks_DrawWeldmentCutList":
            return bool(weldment_views(page))
        if n in ("FreeWorks_DrawUpdateAllViews", "FreeWorks_DrawDraftQuality") or n in DISPLAY:
            return bool(_views(page))
        if n == "FreeWorks_DrawLightweight":
            return any(not getattr(v, "SWLightweight", False) for v in _picked_or_all(page))
        if n == "FreeWorks_DrawResolve":
            return any(getattr(v, "SWLightweight", False) for v in _picked_or_all(page))
        return True

    def Activated(self, checked=None):
        page = D.active_page()
        if page is None:
            return
        doc = page.Document
        n = self.name
        if n in ("FreeWorks_DrawFindReferences", "FreeWorks_DrawPackAndGo") and not doc.FileName \
                and not save_first(doc, self.GetResources()["MenuText"].replace("&", "").rstrip(".")):
            return
        if n in DISPLAY:
            set_style(DISPLAY[n])
        elif n == "FreeWorks_DrawUpdateAllViews":
            update_all_views(page)
        elif n == "FreeWorks_DrawDraftQuality":
            draft_quality(page)
        elif n == "FreeWorks_DrawSelectTool":
            select_tool()
        elif n == "FreeWorks_DrawLightweight":
            doc.openTransaction("Lightweight")
            try:
                lightweight(page, True)
            except BaseException:
                try:
                    doc.abortTransaction()
                except Exception:
                    pass
                raise
            doc.commitTransaction()
        elif n == "FreeWorks_DrawResolve":
            doc.openTransaction("Resolve")
            try:
                lightweight(page, False)
            except BaseException:
                try:
                    doc.abortTransaction()
                except Exception:
                    pass
                raise
            doc.commitTransaction()
        elif n in ("FreeWorks_DrawCopyToDWG", "FreeWorks_DrawCopyToIllustrator"):
            from . import drawready
            if not drawready.blocked(self.GetResources()["MenuText"].replace("&", ""), doc, [page]):
                (copy_to_dwg if n == "FreeWorks_DrawCopyToDWG" else copy_to_illustrator)(page)
        elif n == "FreeWorks_DrawZoomToSheet":
            zoom_to_sheet(page)
        elif n == "FreeWorks_DrawPreviousSheet":
            step_sheet(page, -1)
        elif n == "FreeWorks_DrawNextSheet":
            step_sheet(page, 1)
        elif n == "FreeWorks_DrawShowAnnotations":
            show_annotations(page)
        elif n == "FreeWorks_DrawHideShowAnnotations":
            from . import drawattach
            drawattach.hide_show(page)
        elif n == "FreeWorks_DrawShowMarkups":
            show_markups(page)
        elif n == "FreeWorks_DrawShowGrid":
            show_grid(page)
        elif n == "FreeWorks_DrawShowLinkVariables":
            show_link_variables(page)
        elif n == "FreeWorks_DrawZoneLines":
            zone_lines(page)
        elif n in ("FreeWorks_DrawFindReferences", "FreeWorks_DrawPackAndGo"):
            # fh198: the one Find References / Pack and Go of the File menu, as SolidWorks has one for
            # parts, assemblies and drawings (this drawing-only box had no Include, Flatten or Help)
            from . import filecmds
            App.setActiveDocument(doc.Name)
            box = filecmds.FindReferencesDialog if n == "FreeWorks_DrawFindReferences" else filecmds.PackAndGoDialog
            box().exec()
        elif n == "FreeWorks_DrawPageSetup":
            page_setup()
        elif n == "FreeWorks_DrawHyperlink":
            picked = [o for o in picked_page_objects(page) if getattr(o, "SWText", None) is not None]
            url, ok = QtWidgets.QInputDialog.getText(Gui.getMainWindow(), "Hyperlink", "Address:",
                                                     text=getattr(picked[0], "SWHyperlink", "") if picked else "")
            if ok and url.strip():
                doc.openTransaction("Hyperlink")
                try:
                    add_hyperlink(page, url.strip(), picked[0] if picked else None)
                except BaseException:
                    try:
                        doc.abortTransaction()
                    except Exception:
                        pass
                    raise
                doc.commitTransaction()
        elif n == "FreeWorks_DrawWeldmentCutList":
            from . import drawtables       # SolidWorks' Weldment Cut List PM, then click to place
            D._show(drawtables.WeldmentCutListPanel(page))
        elif n in ALIGN:
            doc.openTransaction(COMMANDS[n][0])
            try:
                align(picked_page_objects(page), ALIGN[n])
            except BaseException:
                try:
                    doc.abortTransaction()
                except Exception:
                    pass
                raise
            doc.commitTransaction()
        elif n in ("FreeWorks_DrawAlignHorizontalEdge", "FreeWorks_DrawAlignVerticalEdge"):
            v, e = picked_edge()
            if v is not None:
                doc.openTransaction(COMMANDS[n][0])
                try:
                    align_edge(v, e, n.endswith("HorizontalEdge"))
                except BaseException:
                    try:
                        doc.abortTransaction()
                    except Exception:
                        pass
                    raise
                doc.commitTransaction()
        elif n == "FreeWorks_DrawProjectedAngle":
            from . import drawselect
            doc.openTransaction(COMMANDS[n][0])
            try:
                for v in drawselect.picked_views():
                    projected_angle(v)
            except BaseException:
                try:
                    doc.abortTransaction()
                except Exception:
                    pass
                raise
            doc.commitTransaction()
        elif n in ("FreeWorks_DrawRotateClockwise", "FreeWorks_DrawRotateCounterclockwise"):
            from . import drawselect
            doc.openTransaction(COMMANDS[n][0])
            try:
                for v in drawselect.picked_views():
                    rotate_view(v, -90.0 if n.endswith("Clockwise") and "Counter" not in n else 90.0)
            except BaseException:
                try:
                    doc.abortTransaction()
                except Exception:
                    pass
                raise
            doc.commitTransaction()


class _HyperlinkClick(QtCore.QObject):
    """Ctrl+double-click on a note with a hyperlink opens it."""

    def eventFilter(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False          # a stale PySide wrapper can arrive here
        try:
            if event.type() == QtCore.QEvent.MouseButtonDblClick and \
                    QtWidgets.QApplication.keyboardModifiers() & QtCore.Qt.ControlModifier:
                page = D.active_page()
                view = D.page_view(page) if page is not None else None
                if view is not None and obj is view.viewport():
                    from . import drawblocks
                    p = D.to_sheet(view.mapToScene(event.position().toPoint()))
                    o = drawblocks.symbol_at(page, p)
                    if o is not None and open_hyperlink(o):
                        return True
        except Exception as _fw_err:
            _fw_log("drawmenus.py:1327", _fw_err)
        return False


_FILTER = []


def register():
    try:
        from . import drawprint
        drawprint.register()            # SolidWorks' Page Setup, Print Preview and Print for a drawing
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: drawing print: %s\n" % error)
    for name in COMMANDS:
        if name not in Gui.listCommands():
            Gui.addCommand(name, _Command(name))
    try:
        from . import drawrotate            # View > Modify > Rotate View (Rotate Drawing View dialog)
        drawrotate.install()
        from . import drawmodify            # Sketch Tools > Modify... (Modify Sketch dialog)
        drawmodify.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Rotate View: %s\n" % error)
    try:
        from . import drawlineformat        # the Line Format toolbar on a drawing
        drawlineformat.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: drawing Line Format: %s\n" % error)
    try:
        from . import drawdimlines          # Hide Dimension Line / Hide Extension Line
        drawdimlines.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: hidden dimension lines: %s\n" % error)
    try:
        from . import drawpartcfg           # a part's configurations in its drawing views
        drawpartcfg.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: part configurations in drawings: %s\n" % error)
    try:
        from . import drawrcmore            # Show in Exploded / Collapsed State on a view's right-click
        drawrcmore.install()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: view right-click: %s\n" % error)
    try:
        from . import drawtemplates          # Save As > Drawing / Part / Assembly Templates
        drawtemplates.install()
    except Exception as error:
        App.Console.PrintLog("FreeCAD: document templates: %s\n" % error)
    try:
        from . import drawlibrary            # Design Library annotations dragged onto a sheet
        drawlibrary.install()
    except Exception as error:
        App.Console.PrintLog("FreeCAD: design library on drawings: %s\n" % error)
    try:
        from . import drawmaint              # changed dimensions coloured on open (Options > Colors)
        drawmaint.install()
    except Exception as error:
        App.Console.PrintLog("FreeCAD: changed dimensions: %s\n" % error)
    if not _FILTER:
        _FILTER.append(_HyperlinkClick())
        try:
            from . import events            # the add-on's one application filter
            events.register("draw.hyperlink", (QtCore.QEvent.MouseButtonDblClick,), _FILTER[0].eventFilter)
        except ImportError:
            QtWidgets.QApplication.instance().installEventFilter(_FILTER[0])
