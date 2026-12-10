# SPDX-License-Identifier: LGPL-2.1-or-later
"""Drawing View PropertyManager of a picked section or detail view: the SOLIDWORKS fields its Section View and
Detail View PropertyManagers have when a view is created (drawviews.SectionViewPanel / DetailViewPanel) and the
edit PropertyManager (drawselect.DrawingViewPanel) did not have yet:

  Section Line   Document font / Font...           (the label's own font, as when created)
  Section View   Partial section                   (only for a section made with a short cutting line, as SW)
                 Auto hatching (+ Randomize scale)
  Surface Bodies Display surface bodies
  Section Scope  Exclude fasteners                 (sections of assemblies)
  Detail Circle  Circle / Profile, Document font / Font...

OFF by default (ENABLED). drawselect calls section_more()/detail_more() at the end of its section/detail
groups when ENABLED; every control acts live inside the PM's one undo step (panel.change) and none is greyed."""


_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


import FreeCAD as App
from PySide import QtCore, QtWidgets

from . import drawings as D

ENABLED = False                 # off by default (coordinator 12-04 14:53Z)


def _group_named(panel, title):
    """The layout of the PM group already built with this title, or a new group."""
    for box in panel.form.findChildren(QtWidgets.QGroupBox):
        if box.title() == title and box.layout() is not None:
            return box, box.layout()
    return panel._group(title)


def _prop(o, name, kind, tip, value):
    if name not in o.PropertiesList:
        o.addProperty(kind, name, "FreeCAD", tip)
    setattr(o, name, value)


# ----------------------------------------------------------------------------- label font (both)
def _font_row(panel, lay, prefix, view):
    """Document font / Font... as the create PM has it, live on the picked view."""
    D.label_font_row(panel, lay, prefix)
    fam = getattr(view, "SWLabelFont", "") or ""
    size = float(getattr(view, "SWLabelSize", 0.0) or 0.0)
    own = bool(fam) and any(getattr(o, "SWLabelOf", "") == view.Name for o in _page_views(panel))
    if own:
        panel.label_font = (fam, size or 3.5)
    panel.doc_font.blockSignals(True)
    panel.doc_font.setChecked(not own)
    panel.doc_font.blockSignals(False)

    def apply(*_):
        def go():
            if panel.doc_font.isChecked() or not panel.label_font:
                drop_label_font(view)
            else:
                D.label_in_font(view, *panel.label_font)
        panel.change(go)
    panel.doc_font.toggled.connect(apply)
    # Font... unchecks Document font (label_font_row); a pick while it was already off applies here
    panel.font_button.clicked.connect(lambda: (not panel.doc_font.isChecked()) and apply())


def _page_views(panel):
    page = getattr(panel, "page", None)
    return list(page.Views) if page is not None else []


def drop_label_font(view):
    """Back to the document font: the own-font label goes and TechDraw's label shows again."""
    page = next((o for o in view.InList if o.TypeId == "TechDraw::DrawPage"), None)
    if getattr(view, "SWLabelFont", ""):            # only the own-font label (drawings.label_in_font) goes
        for o in (list(page.Views) if page is not None else []):
            if getattr(o, "SWLabelOf", "") == view.Name and o.Label == "%s label" % view.Label:
                view.Document.removeObject(o.Name)
    for name in ("SWLabelFont",):
        if name in view.PropertiesList:
            setattr(view, name, "")
    try:
        view.ViewObject.KeepLabel = True
    except Exception as _fw_err:
        _fw_log("drawpmgaps.py:drop_label_font", _fw_err)


# ----------------------------------------------------------------------------- section view
def section_more(panel, s):
    from . import drawviews as DV
    _box, lay = _group_named(panel, "Section Line")
    _font_row(panel, lay, "SWViewPMSection", s)
    box, lay = _group_named(panel, "Section View")
    # Partial section: SOLIDWORKS offers it only for a cutting line shorter than the model; the create PM
    # stores that line's span, so a section made without one has nothing to offer (row hidden, never greyed)
    span = list(getattr(s, "SWPartialSpan", []) or [])
    if s.TypeId == "TechDraw::DrawViewSection" and len(span) == 2:
        panel.partial = QtWidgets.QCheckBox("Partial section", box)
        panel.partial.setObjectName("SWViewPMSectionPartial")
        panel.partial.setChecked(bool(getattr(s, "SWPartialSection", False)))
        panel.partial.toggled.connect(lambda on: panel.change(lambda: (
            _prop(s, "SWPartialSection", "App::PropertyBool", "Partial section", bool(on)), DV._rebuild_twin(s))))
        lay.insertWidget(0, panel.partial)
    panel.auto_hatch = QtWidgets.QCheckBox("Auto hatching", box)
    panel.auto_hatch.setObjectName("SWViewPMSectionAutoHatching")
    panel.auto_hatch.setChecked(bool(getattr(s, "SWAutoHatch", False)))
    panel.randomize = QtWidgets.QCheckBox("Randomize scale", box)
    panel.randomize.setObjectName("SWViewPMSectionRandomizeScale")
    panel.randomize.setChecked(bool(getattr(s, "SWAutoHatchRandom", False)))
    panel.randomize.setVisible(panel.auto_hatch.isChecked())      # shown with Auto hatching on, as SW

    def auto(on):
        panel.randomize.setVisible(on)
        panel.change(lambda: DV.set_auto_hatch(s, on))

    def rnd(on):
        def go():
            _prop(s, "SWAutoHatchRandom", "App::PropertyBool", "Auto hatching: Randomize scale", bool(on))
            DV.auto_hatch(s)
        panel.change(go)
    panel.auto_hatch.toggled.connect(auto)
    panel.randomize.toggled.connect(rnd)
    lay.addWidget(panel.auto_hatch)
    lay.addWidget(panel.randomize)
    if s.TypeId != "TechDraw::DrawViewPart":
        box, lay = panel._group("Surface Bodies")
        panel.surfaces = QtWidgets.QCheckBox("Display surface bodies", box)
        panel.surfaces.setObjectName("SWViewPMSectionDisplaySurfaceBodies")
        panel.surfaces.setChecked(bool(getattr(s, "SWDisplaySurfaceBodies", True)))
        panel.surfaces.toggled.connect(lambda on: panel.change(lambda: (
            _prop(s, "SWDisplaySurfaceBodies", "App::PropertyBool", "Section: Display surface bodies", bool(on)),
            DV._rebuild_twin(s))))
        lay.addWidget(panel.surfaces)
    _scope(panel, s)


def _scope(panel, s):
    """Section Scope > Exclude fasteners, for a section of an assembly (two or more components)."""
    from . import drawviews as DV
    base = getattr(s, "BaseView", None)
    if base is None:
        return
    real = App.ActiveDocument.getObject(getattr(base, "SWDepthTwinOf", "")) if getattr(base, "SWDepthTwinOf", "") \
        else base
    try:
        comps = DV.components(DV.source_shapes(real or base))
    except Exception as _fw_err:
        _fw_log("drawpmgaps.py:scope", _fw_err)
        return
    fasteners = [c["name"] for c in comps if DV.is_fastener(c)]
    if len(comps) < 2 or not fasteners:
        return
    box, lay = panel._group("Section Scope")
    excluded, hidden = DV.section_scope(s)
    panel.fasteners = QtWidgets.QCheckBox("Exclude fasteners", box)
    panel.fasteners.setObjectName("SWViewPMSectionScopeFasteners")
    panel.fasteners.setChecked(all(n in excluded for n in fasteners))

    def go(on):
        ex, hid = DV.section_scope(s)
        ex = [n for n in ex if n not in fasteners] + (fasteners if on else [])
        panel.change(lambda: DV.set_section_scope(s, ex, [n for n in hid if n in ex]))
    panel.fasteners.toggled.connect(go)
    lay.addWidget(panel.fasteners)


# ----------------------------------------------------------------------------- detail view
def detail_more(panel, dt):
    from . import drawviews as DV
    box, lay = _group_named(panel, "Detail Circle")
    row = QtWidgets.QHBoxLayout()
    panel.as_circle = QtWidgets.QRadioButton("Circle", box)
    panel.as_circle.setObjectName("SWViewPMDetailCircle")
    panel.as_profile = QtWidgets.QRadioButton("Profile", box)
    panel.as_profile.setObjectName("SWViewPMDetailProfile")
    prof = str(getattr(dt, "SWDetailProfile", "") or "")
    (panel.as_profile if prof else panel.as_circle).setChecked(True)
    row.addWidget(panel.as_circle)
    row.addWidget(panel.as_profile)
    lay.addLayout(row)

    def to_profile(on):
        if not on:
            return
        # SOLIDWORKS turns the circle into a sketched profile; here the profile starts as the circle's square
        # (the create PM's Profile clicks its own corners)
        panel.change(lambda: DV.detail_profile(panel.page, dt, _square_of(dt)))

    def to_circle(on):
        if on:
            panel.change(lambda: drop_profile(panel.page, dt))
    panel.as_profile.toggled.connect(to_profile)
    panel.as_circle.toggled.connect(to_circle)
    _font_row(panel, lay, "SWViewPMDetail", dt)


def _square_of(dt):
    """Sheet corners of the square around the detail circle on its parent view."""
    from . import drawviews as DV
    base = dt.BaseView
    k = DV.view_scale(base)
    cx, cy = D.view_position(base)
    a = App.Vector(dt.AnchorPoint)
    r = float(dt.Radius) * k
    x, y = cx + a.x * k, cy + a.y * k
    return [(x - r, y - r), (x + r, y - r), (x + r, y + r), (x - r, y + r)]


def drop_profile(page, dt):
    """Profile -> Circle: the drawn profile goes and TechDraw's circle shows again."""
    for o in list(page.Views):
        if getattr(o, "SWDetailProfileOf", "") == dt.Name:
            dt.Document.removeObject(o.Name)
    if "SWDetailProfile" in dt.PropertiesList:
        dt.SWDetailProfile = ""
    from . import drawviews as DV
    DV.detail_style(page, dt, getattr(dt, "SWDetailStyle", "") or "Per Standard")   # its circle line back
