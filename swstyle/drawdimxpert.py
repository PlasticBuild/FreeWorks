# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: the Dimension PM's DimXpert mode in drawings dimensions a picked feature, with its instance count.

In SolidWorks' drawings the Dimension PM has a DimXpert tab (and a DimXpert dimensioning choice): click a
feature's edge in a view and DimXpert recognises the feature and dimensions it: a hole gets its diameter with the
count of the same holes in the view ("4X ⌀6.60"), a fillet its radius with its count ("2X R5"), a slot its width
and its centre-to-centre length, a plain edge its length. A feature already dimensioned is not dimensioned again.
Here DimXpert was only a name: both the tab and the radio button opened Autodimension, which dimensions points
across and up the view, not features.

On, the DimXpert tab and the DimXpert choice open the DimXpert PM: each click on a view edge dimensions that
feature as above (TechDraw dimensions on the view's edges, the drawing's Document Properties applied, text beside
the click); OK keeps them (one undo step), Cancel takes them back, as the other PMs; the same size of hole or fillet in a view only once (as SolidWorks: its
count says how many). The Autodimension tab still opens Autodimension.

Location from datums (SolidWorks' DimXpert locates a hole or slot from the datums): with "DrawingDimXpertLocation" on
too, the DimXpert PM has a Location group: pick a vertical edge (or a vertex) of the view as the horizontal datum and
a horizontal edge (or vertex) as the vertical datum. Each hole or slot clicked in that view then also gets its
location: a horizontal dimension from the datum to its centre above the view and a vertical one right of the view,
stacked outward. A centre on the datum gets none; a hole located once is not located again.

On by default. Switch: Preferences parameter "DrawingDimXpert" (Mod/FreeWorks/Drawings) =
True, read live (off: DimXpert opens Autodimension, as before). install() (drawannot calls it when it loads)
wraps drawdimtools.SmartPickPanel.autodimension (what both DimXpert controls called) and adds the PM.
"""

import math

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "DrawingDimXpert"
PARAM_LOCATION = "DrawingDimXpertLocation"     # location dimensions from datum edges (needs DrawingDimXpert)
LOC_STEP_MM = 7.0          # location dimensions stacked this far apart outside the view
OFFSET_MM = 8.0            # the text this far from the click, away from the view's middle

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


def location_enabled():
    try:
        return enabled() and App.ParamGet(PARAM_GROUP).GetBool(PARAM_LOCATION, True)
    except Exception:
        return False


def _same(a, b):
    return abs(a - b) < 1e-6


def feature_of(DA, view, ent):
    """What DimXpert sees in entity ent (drawdimtools.entity_at's) of view:
    ("hole", (i, c, r), count), ("fillet", (i, c, r), count), ("slot", ((i1, c1, r), (i2, c2, r))),
    ("edge", ent) or None."""
    if ent is None or ent[0] == "vertex":
        return None
    if ent[0] == "line":
        return ("edge", ent)
    c, r = ent[2], ent[3]
    groups = DA.round_edges(view)

    def at(item):
        return abs(item[1].x - c[0]) < 1e-6 and abs(item[1].y - c[1]) < 1e-6 and _same(item[2], r)
    for pair in groups["slots"]:
        if at(pair[0]) or at(pair[1]):
            return ("slot", pair)
    for kind, key in (("hole", "holes"), ("fillet", "fillets")):
        hit = next((it for it in groups[key] if at(it)), None)
        if hit is not None:
            return (kind, hit, sum(1 for it in groups[key] if _same(it[2], r)))
    return None


def count_spec(spec, n, kind):
    """The dimension's format with SolidWorks' instance count in front: "4X ⌀%.2w", "2X R%.2w"."""
    from . import drawdimtools as DT
    spec = spec or "%.2w"
    if kind == "Diameter":
        spec = DT._diameter_spec(spec)
    elif kind == "Radius" and not spec.lstrip("(").startswith("R"):
        spec = "R" + spec
    return ("%dX " % n) + spec if n > 1 else spec


def text_at(view, p):
    """Beside the click, away from the view's middle (sheet mm)."""
    from . import drawings as D
    x0, y0 = D.view_position(view)
    dx, dy = p[0] - x0, p[1] - y0
    L = math.hypot(dx, dy) or 1.0
    return p[0] + dx / L * OFFSET_MM, p[1] + dy / L * OFFSET_MM


def _make(DA, page, view, kind, refs, at, n=1):
    from . import drawings as D
    x0, y0 = D.view_position(view)
    dim = DA.dimension(page, view, kind, refs, (at[0] - x0, at[1] - y0))
    try:
        from . import drawdocprops
        drawdocprops.apply_dimension(dim, dict(drawdocprops.defaults(), **drawdocprops.stored(page.Document)))
    except Exception as error:
        _fw_log("drawdimxpert docprops", error)
    if kind in ("Diameter", "Radius"):
        from . import drawdimpm
        drawdimpm.retext(dim, lambda text: count_spec(text, n, kind))
    dim.X, dim.Y = at[0] - x0, at[1] - y0
    if "SWDimXpert" not in dim.PropertiesList:
        dim.addProperty("App::PropertyString", "SWDimXpert", "FreeCAD", "the feature DimXpert dimensioned")
        dim.setPropertyStatus("SWDimXpert", "Hidden")
    return dim


def key_of(view, feat):
    if feat[0] in ("hole", "fillet"):
        return "%s|%s|%.6f" % (view.Name, feat[0], feat[1][2])
    if feat[0] == "slot":
        (_i1, c1, r), (_i2, c2, _r2) = feat[1]
        return "%s|slot|%.6f|%.6f" % (view.Name, r, (c2 - c1).Length)
    return "%s|edge|%d" % (view.Name, feat[1][1])


def done_keys(doc):
    return set(getattr(o, "SWDimXpert", "") for o in doc.Objects if "SWDimXpert" in getattr(o, "PropertiesList", ()))


def dimension_feature(DA, page, view, feat, p):
    """The feature's dimensions. [] when it was dimensioned already."""
    from . import drawdimtools as DT
    doc = page.Document
    key = key_of(view, feat)
    if key in done_keys(doc):
        return []
    at = text_at(view, p)
    made = []
    if feat[0] == "hole":
        made.append(_make(DA, page, view, "Diameter", ["Edge%d" % feat[1][0]], at, feat[2]))
    elif feat[0] == "fillet":
        made.append(_make(DA, page, view, "Radius", ["Edge%d" % feat[1][0]], at, feat[2]))
    elif feat[0] == "slot":
        (i1, c1, r), (_i2, c2, _r2) = feat[1]
        made.append(_make(DA, page, view, "Diameter", ["Edge%d" % i1], at))       # its width, across it
        along_x = abs((c2 - c1).x) >= abs((c2 - c1).y)
        DT.display_as_linear(made[-1], "DistanceY" if along_x else "DistanceX")
        made[-1].FormatSpec = made[-1].FormatSpec.replace("\u2300", "")
        a, b = DT._centre_ref(view, (c1.x, c1.y)), DT._centre_ref(view, (c2.x, c2.y))
        if a and b:
            at2 = (at[0] + 0.0, at[1] - 8.0)
            made.append(_make(DA, page, view, "Distance", [a, b], at2))           # centre to centre
    else:
        made.append(_make(DA, page, view, "Distance", ["Edge%d" % feat[1][1]], at))
    for d in made:
        d.SWDimXpert = key
    doc.recompute()
    return made


# --------------------------------------------------------------------------- location from a datum
def datum_from(ent, axis):
    """The datum value (view geometry x for axis 0, y for axis 1) of a picked entity: a straight edge square to
    the axis (a vertical edge for horizontal locations), or a vertex; with the point that stands for it. None
    when the entity cannot be that datum."""
    if ent is None:
        return None
    if ent[0] == "vertex":
        return ent[2][axis], ent[2]
    if ent[0] == "line":
        a, b = ent[2], ent[3]
        if abs(a[axis] - b[axis]) < 1e-6:
            return a[axis], a
    return None


def feature_centre(feat):
    """The point a feature's location is given to: a hole's centre, a slot's middle; None for the others."""
    if feat[0] == "hole":
        c = feat[1][1]
        return (c.x, c.y)
    if feat[0] == "slot":
        (_i1, c1, _r), (_i2, c2, _r2) = feat[1]
        return ((c1.x + c2.x) / 2.0, (c1.y + c2.y) / 2.0)
    return None


def _location_count(doc, view, axis):
    return sum(1 for o in doc.Objects if getattr(o, "SWDimXpertLoc", "") == "%s|%d" % (view.Name, axis))


def locate(DA, page, view, feat, datums):
    """The feature's location dimensions from the datum edges: datums {0: (x, point), 1: (y, point)} (either may
    be missing). Horizontal ones above the view, vertical ones right of it, stacked outward. [] when the feature
    has no centre, it sits on the datum, or no datum is set."""
    from . import drawdimtools as DT, drawings as D
    c = feature_centre(feat)
    if c is None or not datums:
        return []
    doc = page.Document
    x0, y0 = D.view_position(view)
    from . import drawviews as DV
    k = DV.view_scale(view) or 1.0
    bx0, by0, bx1, by1 = DT.view_box(view)
    made = []
    for axis, kind in ((0, "DistanceX"), (1, "DistanceY")):
        d = datums.get(axis)
        if d is None or abs(c[axis] - d[0]) < 1e-6:
            continue
        ref_d, ref_c = DT._point_ref(view, d[1]), DT._point_ref(view, c)
        if not ref_d or not ref_c:
            continue
        n = _location_count(doc, view, axis)
        if axis == 0:
            at = (x0 + (d[0] + c[0]) / 2.0 * k, by1 + OFFSET_MM + LOC_STEP_MM * n)
        else:
            at = (bx1 + OFFSET_MM + LOC_STEP_MM * n, y0 + (d[0] + c[1]) / 2.0 * k)
        dim = _make(DA, page, view, kind, [ref_d, ref_c], at)
        dim.SWDimXpert = "%s|loc%d|%.6f|%.6f" % (view.Name, axis, c[0], c[1])
        dim.addProperty("App::PropertyString", "SWDimXpertLoc", "FreeCAD", "a DimXpert location dimension")
        dim.setPropertyStatus("SWDimXpertLoc", "Hidden")
        dim.SWDimXpertLoc = "%s|%d" % (view.Name, axis)
        made.append(dim)
    doc.recompute()
    return made


def panel_class(DA):
    from PySide import QtCore
    from . import drawings as D, drawdimtools as DT

    class DimXpertPanel(D._Panel):
        """SolidWorks' DimXpert dimensioning in a drawing: click a feature in a view."""
        TITLE = "DimXpert"
        PIXMAP = "TechDraw_Dimension"
        LAYER = True
        HINT = "Click a hole, fillet, slot or edge in a view: DimXpert dimensions that feature."

        def build(self):
            self.say(self.HINT)
            self.datums = {}                    # axis -> (value, point) in the view's geometry
            self.datum_view = None
            self.picking = None
            if not location_enabled():
                return
            from PySide import QtWidgets
            box, lay = D._group("Location", self.form)
            self.loc_on = QtWidgets.QCheckBox("Location dimensions from datums", box)
            self.loc_on.setObjectName("SWDimXpertLocation")
            self.loc_on.setChecked(True)
            lay.addWidget(self.loc_on)
            self.datum_ui = {}
            for axis, text, tip in ((0, "Horizontal datum: none", "Click a vertical edge (or a vertex) as the datum "
                                     "horizontal locations are measured from"),
                                    (1, "Vertical datum: none", "Click a horizontal edge (or a vertex) as the datum "
                                     "vertical locations are measured from")):
                row = QtWidgets.QHBoxLayout()
                lab = QtWidgets.QLineEdit(text, box)
                lab.setReadOnly(True)
                lab.setObjectName("SWDimXpertDatum%s" % "XY"[axis])
                pick = QtWidgets.QToolButton(box)
                pick.setText("Pick")
                pick.setCheckable(True)
                pick.setToolTip(tip)
                pick.setObjectName("SWDimXpertDatumPick%s" % "XY"[axis])
                pick.toggled.connect(lambda on, a=axis: self.arm(a, on))
                row.addWidget(lab, 1)
                row.addWidget(pick)
                lay.addLayout(row)
                self.datum_ui[axis] = (lab, pick)
            self.lay.addWidget(box)

        def arm(self, axis, on):
            if on:
                other = self.datum_ui[1 - axis][1]
                if other.isChecked():
                    other.setChecked(False)
                self.picking = axis
                self.say("Click a %s edge or a vertex of the view as the datum." %
                         ("vertical" if axis == 0 else "horizontal"))
            elif self.picking == axis:
                self.picking = None
                self.say(self.HINT)

        def pick_datum(self, p):
            axis = self.picking
            view, ent = DT.entity_at(self.page, p)
            got = datum_from(ent, axis) if view is not None else None
            if got is None:
                self.say("Click a %s edge or a vertex of a view." % ("vertical" if axis == 0 else "horizontal"))
                return True
            if self.datum_view is not None and view is not self.datum_view:
                self.datums = {}                # datums of another view do not apply here
                for a, (lab, _pick) in self.datum_ui.items():
                    lab.setText(("Horizontal" if a == 0 else "Vertical") + " datum: none")
            self.datum_view = view
            self.datums[axis] = got
            lab, pick = self.datum_ui[axis]
            lab.setText("%s datum: %s%d@%s" % ("Horizontal" if axis == 0 else "Vertical",
                                               "Vertex" if ent[0] == "vertex" else "Edge", ent[1], view.Label))
            pick.setChecked(False)
            self.say("Datum set. " + self.HINT)
            return True

        def sheet_click(self, p):
            if self.picking is not None:
                return self.pick_datum(p)
            view, ent = DT.entity_at(self.page, p)
            if view is None:
                self.say("Click a feature inside a drawing view.")
                return True
            feat = feature_of(DA, view, ent)
            if feat is None:
                self.say("DimXpert dimensions holes, fillets, slots and edges: click one of their edges.")
                return True
            made = dimension_feature(DA, self.page, view, feat, p)
            located = []
            if getattr(self, "loc_on", None) is not None and self.loc_on.isChecked() and self.datums \
                    and view is self.datum_view:
                key = "%s|loc" % view.Name
                c = feature_centre(feat)
                done = c is not None and any(getattr(o, "SWDimXpert", "").startswith(key) and
                                             getattr(o, "SWDimXpert", "").endswith("|%.6f|%.6f" % c)
                                             for o in self.doc.Objects)
                if not done:
                    located = locate(DA, self.page, view, feat, self.datums)
            made += located
            if not made:
                self.say("That feature is dimensioned already.")
                return True
            self.made += made
            what = {"hole": "Hole", "fillet": "Fillet", "slot": "Slot", "edge": "Edge"}[feat[0]]
            self.say("%s dimensioned. Click another feature, or OK." % what)
            QtCore.QTimer.singleShot(150, lambda: DT.settle_labels(self.page))
            return True
    return DimXpertPanel


def install(DA):
    if hasattr(DA, "DimXpertPanel"):          # not _fw_dimxpert: drawannot has this module itself by that name
        return
    from . import drawdimtools as DT
    from PySide import QtCore
    P = DT.SmartPickPanel
    init0 = P.__init__
    cls = panel_class(DA)
    DA.DimXpertPanel = cls

    def open_dimxpert(self):
        from . import drawings as D
        import FreeCADGui as Gui
        page = self.page
        self._end_tool()
        try:
            Gui.Control.closeDialog()
        except Exception as error:
            _fw_log("drawdimxpert close", error)
        QtCore.QTimer.singleShot(0, lambda: D._show(cls(page)))

    def __init__(self, page, _init0=init0):
        _init0(self, page)
        if not enabled():
            return
        try:
            from PySide import QtWidgets
            self.dimx.toggled.disconnect()
            self.dimx.toggled.connect(lambda on, s=self: on and open_dimxpert(s))
            tab = self.form.findChild(QtWidgets.QToolButton, "SWDimPMTabDimXpert")
            if tab is not None:
                tab.setToolTip("DimXpert: click a feature to dimension it")
                tab.clicked.connect(lambda *_a, s=self: open_dimxpert(s))
        except Exception as error:
            _fw_log("drawdimxpert wire", error)
    P.__init__ = __init__
