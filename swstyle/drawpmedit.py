# SPDX-License-Identifier: LGPL-2.1-or-later
"""Drawing View PropertyManager of a picked Broken view, Cropped view, view with a Broken-out Section, or
Alternate Position view: what SOLIDWORKS lets you change there after the view is made (its create
PropertyManagers are drawviews.BreakPanel / CropPanel / BrokenOutPanel and drawpalette.AlternatePositionPanel).

  Broken View          Gap size, Break line style (+ Shape intensity for Jagged Cut)       (SW: pick a break line)
  Crop View            Width, Height of the crop, Remove Crop                               (SW: Edit Crop / Remove Crop)
  Broken-out Section   Depth, Delete broken-out section                                     (SW: Edit Definition / Delete)
  Alternate Position   its configuration and moved components (shown; edited in the model)

OFF by default (ENABLED). drawselect calls view_more() after its own groups when ENABLED. Every control acts live
inside the PM's one undo step (panel.change); none is greyed (a field that does not apply is not shown)."""


_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


from PySide import QtWidgets

ENABLED = False                 # off by default (coordinator 12-04 15:22Z)


def view_more(panel, v):
    """The groups that apply to picked view v (any number of them, in SOLIDWORKS' order)."""
    if v.TypeId == "TechDraw::DrawBrokenView":
        broken_view(panel, v)
    clip = clip_of(v)
    if clip is not None:
        crop_view(panel, clip)
    bo = broken_out_of(v)
    if bo is not None:
        broken_out(panel, v, bo)
    if getattr(v, "SWAlternateOf", ""):
        alternate_position(panel, v)


def _spin(box, name, lo, hi, value, suffix="mm"):
    w = QtWidgets.QDoubleSpinBox(box)
    w.setObjectName(name)
    w.setRange(lo, hi)
    w.setDecimals(2)
    w.setSuffix(suffix)
    w.setValue(value)
    w.setKeyboardTracking(False)          # a typed value acts when done, not per key
    return w


# ----------------------------------------------------------------------------- Broken View
def broken_view(panel, bv):
    from . import drawviews as DV
    box, lay = panel._group("Broken View")
    k = DV.view_scale(bv) or 1.0
    row = QtWidgets.QHBoxLayout()
    row.addWidget(QtWidgets.QLabel("Gap size:", box))
    panel.break_gap = _spin(box, "SWViewPMBreakGap", 0.1, 1000, float(bv.Gap) * k)
    row.addWidget(panel.break_gap)
    lay.addLayout(row)
    lay.addWidget(QtWidgets.QLabel("Break line style:", box))
    panel.break_style = QtWidgets.QComboBox(box)
    panel.break_style.setObjectName("SWViewPMBreakStyle")
    panel.break_style.addItems(DV.BREAK_STYLES)
    panel.break_style.setCurrentText(getattr(bv, "SWBreakStyle", "") or "Zig Zag Cut")
    lay.addWidget(panel.break_style)
    panel.break_jagged = QtWidgets.QSpinBox(box)
    panel.break_jagged.setObjectName("SWViewPMBreakJagged")
    panel.break_jagged.setRange(1, 5)
    panel.break_jagged.setValue(int(getattr(bv, "SWBreakJagged", 3) or 3))
    panel.break_jagged.setPrefix("Shape intensity: ")
    panel.break_jagged.setVisible(panel.break_style.currentText() == "Jagged Cut")
    lay.addWidget(panel.break_jagged)

    def apply(*_):
        style = panel.break_style.currentText()
        panel.break_jagged.setVisible(style == "Jagged Cut")

        def go():
            bv.Gap = panel.break_gap.value() / (DV.view_scale(bv) or 1.0)
            for name, kind, val in (("SWBreakStyle", "App::PropertyString", style),
                                    ("SWBreakJagged", "App::PropertyInteger", panel.break_jagged.value())):
                if name not in bv.PropertiesList:
                    bv.addProperty(kind, name, "FreeCAD", "Broken View")
                setattr(bv, name, val)
            bv.Document.recompute()
            DV.set_break_style(bv, style)
        panel.change(go)
    panel.break_gap.valueChanged.connect(apply)
    panel.break_style.currentTextChanged.connect(apply)
    panel.break_jagged.valueChanged.connect(apply)


# ----------------------------------------------------------------------------- Crop View
def clip_of(v):
    """The crop (drawviews.make_crop's clip) holding view v, else None (Empty Views are clips too, never crops)."""
    for o in v.InList:
        if o.TypeId == "TechDraw::DrawViewClip" and v in list(o.Views) and o.Name.startswith("Crop"):
            return o
    return None


def crop_view(panel, clip):
    from . import drawviews as DV
    box, lay = panel._group("Crop View")
    grid = QtWidgets.QGridLayout()
    panel.crop_w = _spin(box, "SWViewPMCropWidth", 1, 100000, float(clip.Width))
    panel.crop_h = _spin(box, "SWViewPMCropHeight", 1, 100000, float(clip.Height))
    grid.addWidget(QtWidgets.QLabel("Width:", box), 0, 0)
    grid.addWidget(panel.crop_w, 0, 1)
    grid.addWidget(QtWidgets.QLabel("Height:", box), 1, 0)
    grid.addWidget(panel.crop_h, 1, 1)
    lay.addLayout(grid)
    profile = bool(getattr(clip, "SWCropProfile", "") and any(
        getattr(o, "SWCropMaskOf", "") == clip.Name for o in clip.Document.Objects))
    if profile:
        # a crop to a closed profile keeps its profile: its box is not resized here (rows hidden, never greyed)
        for w in (panel.crop_w, panel.crop_h):
            w.setVisible(False)
        for i in range(grid.count()):
            grid.itemAt(i).widget().setVisible(False)
        lay.addWidget(QtWidgets.QLabel("Cropped to a closed profile.", box))

    def resize(*_):
        def go():
            clip.Width, clip.Height = panel.crop_w.value(), panel.crop_h.value()
            clip.Document.recompute()
        panel.change(go)
    panel.crop_w.valueChanged.connect(resize)
    panel.crop_h.valueChanged.connect(resize)
    remove = QtWidgets.QPushButton("Remove Crop", box)
    remove.setObjectName("SWViewPMRemoveCrop")

    def drop():
        panel.change(lambda: DV.remove_crop(clip))
        remove.setVisible(False)            # done: the crop rows go with it
        for w in (panel.crop_w, panel.crop_h):
            w.setVisible(False)
    remove.clicked.connect(drop)
    lay.addWidget(remove)


# ----------------------------------------------------------------------------- Broken-out Section
def broken_out_of(v):
    for o in list(getattr(v, "Source", []) or []):
        if getattr(o, "Kind", "") == "BrokenOut":
            return o
    return None


def broken_out(panel, v, bo):
    from . import drawviews as DV
    box, lay = panel._group("Broken-out Section")
    row = QtWidgets.QHBoxLayout()
    row.addWidget(QtWidgets.QLabel("Depth:", box))
    panel.bo_depth = _spin(box, "SWViewPMBrokenOutDepth", 0.01, 100000, float(bo.Depth))
    row.addWidget(panel.bo_depth)
    lay.addLayout(row)
    page = next((o for o in v.InList if o.TypeId == "TechDraw::DrawPage"), None)

    def depth(*_):
        def go():
            bo.Depth = panel.bo_depth.value()
            bo.recompute()
            try:
                before = len(v.getVisibleEdges() or [])
            except Exception:
                before = -1
            v.Document.recompute()
            if page is not None:
                DV.hatch_broken_out_later(page, v, bo, before)
        panel.change(go)
    panel.bo_depth.valueChanged.connect(depth)
    delete = QtWidgets.QPushButton("Delete Broken-out Section", box)
    delete.setObjectName("SWViewPMBrokenOutDelete")

    def go_delete():
        panel.change(lambda: delete_broken_out(v, bo))
        delete.setVisible(False)
        panel.bo_depth.setVisible(False)
    delete.clicked.connect(go_delete)
    lay.addWidget(delete)


def delete_broken_out(v, bo):
    """SOLIDWORKS' Delete on a Broken-out Section: the view shows the whole model again."""
    from . import drawings as D
    doc = v.Document
    for o in [o for o in doc.Objects if getattr(o, "SWBrokenOutHatch", "") == bo.Name]:
        doc.removeObject(o.Name)
    src = list(getattr(v, "SWOriginalSource", []) or bo.Base or [])
    try:
        from . import drawviews as DV
        DV._shape_swapped(v)
    except Exception as _fw_err:
        _fw_log("drawpmedit.py:shape swapped", _fw_err)
    v.Source = []
    D.link_source(v, src)
    doc.removeObject(bo.Name)
    doc.recompute()


# ----------------------------------------------------------------------------- Alternate Position
def alternate_position(panel, v):
    box, lay = panel._group("Alternate Position")
    base = v.Document.getObject(v.SWAlternateOf)
    lay.addWidget(QtWidgets.QLabel("Configuration: %s" % v.Label, box))
    if base is not None:
        lay.addWidget(QtWidgets.QLabel("Of view: %s" % base.Label, box))
    moved = list(getattr(v, "SWAltMoves", []) or [])
    if moved:
        lay.addWidget(QtWidgets.QLabel("Moved components:", box))
        for name in moved:
            lay.addWidget(QtWidgets.QLabel("    " + name, box))
