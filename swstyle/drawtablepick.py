# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: picking a Hole Table, a Revision Table or a general Table on the sheet shows its PropertyManager
(as picking a Bill of Materials already does, drawtables.BomEditPanel). The changes are made on that table at OK
(one undo step); picking the empty sheet closes the PM keeping them; Cancel leaves the table as it was.

- Hole Table: Table Template, Tag Type (A, B, C... / 1, 2, 3..., Start at), Scheme (Show ANSI inch letter and number
  drill sizes, Combine same tags, Combine same sizes), Table Position (Attach to anchor point, Stationary corner),
  Border, Text Format, Layer. A change of tags or scheme updates the table and the tags beside the holes.
- Revision Table: Options (Enable symbol when adding new revision, Lock first row), Table Position, Border, Text
  Format, Layer.
- Table (general): Table Position, Border, Text Format, Layer.

The groups that pick something new (the Hole Table's Holes and Show hole centers, a general table's Template and
Table Size, the Revision Table's Template, Symbol Shapes, Alpha/Numerical Control and Multi-sheet style, whose
change on a placed table is not made here) are hidden on a placed table: no dead controls.

Off by default until the PC check passes: Preferences parameter "TablePickPM" (Mod/FreeWorks/Drawings) = True.
"""

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "TablePickPM"
KINDS = ("Hole", "Revision", "General")
EDIT = []                       # the PM opened on a picked table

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


def editable(t):
    kind = getattr(t, "SWTable", "")
    if kind not in KINDS or getattr(t, "TypeId", "") != "TechDraw::DrawViewSpreadsheet":
        return False
    if kind == "Hole":
        return t.Document.getObject(getattr(t, "SWHoleView", "") or "") is not None and \
            "SWHoleOrigin" in t.PropertiesList
    return True


def _hide(panel, titles):
    for box in panel.form.findChildren(QtWidgets.QGroupBox):
        if box.title() in titles:
            box.hide()


def _corner_row(panel, t):
    """The existing table's Stationary corner (as the BOM's PM)."""
    from . import drawtables as DT
    DT.BomEditPanel.corner_row(panel, t)


def _load_common(panel, t):
    """Table Position, Border, Text Format and Layer as the table has them."""
    from . import drawtableedit as TE
    panel.attach.setChecked(bool(getattr(t, "SWAttachedToAnchor", False)))
    for c, name in ((panel.box_border, "SWBoxBorder"), (panel.grid_border, "SWGridBorder")):
        if name in t.PropertiesList:
            text = "%gmm" % float(getattr(t, name))
            if c.findText(text) < 0:
                c.addItem(text)
            c.setCurrentText(text)
    panel.border_doc.setChecked(bool(getattr(t, "SWBorderFromDoc", False)))
    panel.all_upper.setChecked(bool(getattr(t, "SWAllUppercase", False)))
    if getattr(t, "SWLayer", "") and getattr(panel, "layer", None) is not None:
        panel.layer.setCurrentText(t.SWLayer)
    try:
        cur = TE.anchor_corner(t)
        for b in panel.corner.buttons():
            b.setChecked(b.text() == cur)
    except Exception as error:
        _fw_log("drawtablepick corner", error)


def _common(panel):
    corner = panel.corner.checkedButton().text() if panel.corner.checkedButton() is not None else ""
    return {"attach": panel.attach.isChecked(), "box": panel.box_border.currentText(),
            "grid": panel.grid_border.currentText(), "border_doc": panel.border_doc.isChecked(),
            "upper": panel.all_upper.isChecked(), "corner": corner}


def _apply_common(panel, t, now):
    from . import drawtables as DT, drawtableedit as TE
    if now["corner"] and now["corner"] != panel.loaded.get("corner"):
        TE.set_anchor_corner(t, now["corner"])
    DT._apply_border(panel, t)                  # border, Use document settings, All uppercase, attached
    if now["attach"] and not panel.loaded.get("attach"):
        DT.attach(t)


class _EditMixin:
    """What the three edit PMs share: made on the picked table, nothing until OK, clicks go to the sheet."""

    def _start(self, t, hide):
        try:
            self.doc.abortTransaction()      # nothing until OK: picking the table and leaving is not an undo step
        except Exception as error:
            _fw_log("drawtablepick abort", error)
        _corner_row(self, t)
        _hide(self, hide)
        self.made = [t]                      # Layer goes on it at OK
        self.table = t
        self.load(t)
        self.loaded = self.settings()
        self.say("Change the table's settings, then OK.")

    def sheet_click(self, p):
        return False

    def finish(self):
        t = self.edit_table
        if t is None or t.Document is None:
            return
        now = self.settings()
        if now == self.loaded:
            return
        doc = t.Document
        doc.openTransaction(self.TITLE)
        try:
            self.apply(t, now)
        finally:
            doc.commitTransaction()
        doc.recompute()


# ----------------------------------------------------------------------------------------------- Hole Table
def _hole_opts(t):
    from . import drawtables as DT
    return DT.hole_options(t)


def tag_places(t, opts):
    """[(view, tag, centre, radius, (x, y))] of the tags beside the holes of Hole Table t with options opts: the
    places make_hole_table puts them."""
    from . import drawtables as DT, drawings as D, drawviews as DV
    doc = t.Document
    view = doc.getObject(t.SWHoleView)
    origin = DT.hole_origin(t, view)
    more = DT.more_sets(t)
    _rows, tags = DT.all_hole_rows(view, origin, more, **opts)
    first = {k: v for k, v in opts.items() if k != "ansi"}
    n_first = len(DT.hole_rows(view, origin, **first)[1])
    places = [(view, tg) for tg in tags[:n_first]]
    rest = tags[n_first:]
    for name, org, pk in more:
        v2 = doc.getObject(name)
        if v2 is None:
            continue
        n2 = len(DT.hole_rows(v2, org, picked=pk or None)[1])
        places += [(v2, tg) for tg in rest[:n2]]
        rest = rest[n2:]
    out = []
    for hv, (tag, c, r) in places:
        x0, y0 = D.view_position(hv)
        k = DV.view_scale(hv)
        out.append((hv, tag, c, r, (x0 + (c.x + r * 0.8) * k + 3, y0 + (c.y + r * 0.8) * k + 2)))
    return out


def retag(t, page, old_opts, new_opts):
    """The tags beside the holes made again for new_opts: the table's own (SWTagOf) and those still where
    make_hole_table put them for old_opts (a tag the user dragged away is left alone)."""
    from . import drawannot as DA
    doc = t.Document
    try:
        spots = [(tag, at) for _v, tag, _c, _r, at in tag_places(t, old_opts)]
    except Exception as error:
        _fw_log("drawtablepick old tags", error)
        spots = []
    for o in list(page.Views):
        if getattr(o, "SWAnnotation", "") != "HoleTag":
            continue
        mine = getattr(o, "SWTagOf", "") == t.Name
        if not mine and not getattr(o, "SWTagOf", ""):
            mine = any(tag == getattr(o, "SWHoleTag", "") and abs(float(o.X) - at[0]) < 0.5 and
                       abs(float(o.Y) - at[1]) < 0.5 for tag, at in spots)
        if mine:
            doc.removeObject(o.Name)
    for _v, tag, _c, _r, at in tag_places(t, new_opts):
        s = DA.svg_symbol(page, "HoleTag", '<text x="0" y="1.2" font-family="osifont, Arial" font-size="3.5" '
                          'text-anchor="middle">%s</text>' % DA._esc(tag), 3, at, "Hole Tag %s" % tag, "HoleTag")
        s.addProperty("App::PropertyString", "SWHoleTag", "FreeCAD", "Hole Table tag")
        s.SWHoleTag = tag
        s.addProperty("App::PropertyString", "SWTagOf", "FreeCAD", "the table this tag belongs to")
        s.SWTagOf = t.Name


def _hole_class():
    from . import drawtables as DT

    class HoleTableEditPanel(_EditMixin, DT.HoleTablePanel):
        def __init__(self, page, table):
            self.edit_table = table
            DT.HoleTablePanel.__init__(self, page)
            self._start(table, ("Holes",))
            self.centres.hide()              # Show hole centers puts center marks in at insert only

        def load(self, t):
            numeric = getattr(t, "SWHoleControl", "Alpha") == "Numerical"
            self.template.setCurrentText("standard hole table--numbers" if numeric else
                                         "standard hole table--letters")
            (self.numeric if numeric else self.alpha).setChecked(True)
            self.start.setText(str(getattr(t, "SWHoleStart", "") or ("1" if numeric else "A")))
            self.combine_sizes.setChecked(bool(getattr(t, "SWHoleCombineSizes", False)))
            self.combine_tags.setChecked(bool(getattr(t, "SWHoleCombineTags", False)))
            self.ansi.setChecked(bool(getattr(t, "SWHoleAnsi", False)))
            _load_common(self, t)

        def settings(self):
            out = _common(self)
            out.update(control="Numerical" if self.numeric.isChecked() else "Alpha",
                       start=self.start.text().strip() or ("1" if self.numeric.isChecked() else "A"),
                       combine_sizes=self.combine_sizes.isChecked(), combine_tags=self.combine_tags.isChecked(),
                       ansi=self.ansi.isChecked())
            return out

        def apply(self, t, now):
            old = _hole_opts(t)
            t.SWHoleControl = now["control"]
            t.SWHoleStart = now["start"]
            t.SWHoleCombineSizes = now["combine_sizes"]
            t.SWHoleCombineTags = now["combine_tags"]
            t.SWHoleAnsi = now["ansi"]
            if not now["combine_tags"] and "SWMerges" in t.PropertiesList and old["combine_tags"]:
                t.SWMerges = []              # the TAG cells merged for Combine same tags are split again
            DT.update_table(t)
            new = _hole_opts(t)
            if any(old[k] != new[k] for k in ("control", "start", "combine_sizes", "combine_tags")):
                retag(t, self.page, old, new)
            _apply_common(self, t, now)

    return HoleTableEditPanel


# ----------------------------------------------------------------------------------------------- Revision Table
def _revision_class():
    from . import drawtables as DT

    class RevisionTableEditPanel(_EditMixin, DT.RevisionTablePanel):
        def __init__(self, page, table):
            self.edit_table = table
            DT.RevisionTablePanel.__init__(self, page)
            self._start(table, ("Table Template", "Revision Symbol Shapes", "Alpha/Numerical Control",
                                "Multi-sheet style"))

        def load(self, t):
            from . import drawtableedit as TE
            self.auto_symbol.setChecked(bool(getattr(t, "SWRevAutoSymbol", True)))
            self.lock_first.setChecked(bool(getattr(t, TE.LOCK_FIRST, False)))
            _load_common(self, t)

        def settings(self):
            out = _common(self)
            out.update(auto_symbol=self.auto_symbol.isChecked(), lock_first=self.lock_first.isChecked())
            return out

        def apply(self, t, now):
            from . import drawtableedit as TE
            if "SWRevAutoSymbol" not in t.PropertiesList:
                t.addProperty("App::PropertyBool", "SWRevAutoSymbol", "FreeCAD", "Revision Table settings")
            t.SWRevAutoSymbol = now["auto_symbol"]
            if now["lock_first"] != self.loaded["lock_first"]:
                TE.lock_first_row(t, now["lock_first"])
            _apply_common(self, t, now)

        def make(self, at):
            return None                      # never a second table from this PM

    return RevisionTableEditPanel


# ----------------------------------------------------------------------------------------------- Table (general)
def _general_class():
    from . import drawtables as DT

    class GeneralTableEditPanel(_EditMixin, DT.GeneralTablePanel):
        def __init__(self, page, table):
            self.edit_table = table
            DT.GeneralTablePanel.__init__(self, page)
            self._start(table, ("Table Template", "Table Size"))

        def load(self, t):
            _load_common(self, t)

        def settings(self):
            return _common(self)

        def apply(self, t, now):
            _apply_common(self, t, now)

        def make(self, at):
            return None

    return GeneralTableEditPanel


CLASSES = {"Hole": _hole_class, "Revision": _revision_class, "General": _general_class}


def edit_table(t, page=None):
    """The PM of table t on it (Hole Table, Revision Table, Table)."""
    from . import drawings as D, drawtableedit as TE
    if not editable(t):
        return None
    page = page or TE.page_of(t) or D.active_page()
    if page is None:
        return None
    pn = CLASSES[t.SWTable]()(page, t)
    D._show(pn)
    EDIT[:] = [pn]
    return pn


def _open():
    from . import drawings as D
    if EDIT and D.SHOWN and D.SHOWN[0] is EDIT[0] and Gui.Control.activeDialog():
        return EDIT[0]
    return None


def close_edit():
    """The empty sheet picked: the PM closes keeping the changes (SolidWorks)."""
    pm = _open()
    EDIT[:] = []
    if pm is not None:
        pm.accept()


def on_pick(page, hit):
    """From drawtableedit's table press: True when the pick was this module's (a Hole, Revision or general table
    with TablePickPM on)."""
    if hit is None:
        if _open() is not None:
            QtCore.QTimer.singleShot(0, close_edit)
        return False                         # the BOM's PM closes too
    if not enabled():
        return False
    t = hit[0]
    if not editable(t):
        return False
    pm = _open()
    if pm is not None and pm.edit_table is t:
        return True
    if Gui.Control.activeDialog() and pm is None:
        return True                          # another PM is open (it keeps the click)

    def go():
        if _open() is not None:
            close_edit()
        edit_table(t, page)
    QtCore.QTimer.singleShot(0, go)
    return True
