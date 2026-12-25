# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Document Properties for a drawing (Options > Document Properties with a drawing in front), Detailing
mode, and Virtual Sharps.

Pages, in SolidWorks' order: Drafting Standard (Annotations: Balloons, Datums, Geometric Tolerances, Notes, Revision
Clouds, Surface Finishes, Weld Symbols; Dimensions; Centerlines/Center Marks; Tables: Bill of Materials, Hole,
Revision; Views: Auxiliary, Detail, Section; Virtual Sharps), Detailing, Drawing Sheets, Grid/Snap,
Units, Line Font, Line Style, Line Thickness, Image Quality, Sheet Metal (bend notes and their style, grain direction and bounding box on
flat pattern views). Every setting does something:
- the drafting standard sets the sheets' projection and the dimensions' ISO / ASME style;
- annotation, centre mark and table settings are the defaults the PMs open with (by the PM widgets' names) and
  the text height of new annotations;
- dimension settings are written on new dimensions (and on OK, on every dimension still on the document's
  defaults): font height, arrows, line thickness, extension line gap, precision, tolerance, dual dimension,
  parentheses, units;
- Views: the label under new section, detail and auxiliary views (SECTION A-A, SCALE 1:2);
- Virtual Sharps: the mark the Virtual Sharp tool draws;
- Detailing: what goes into a new view by itself (centre marks, centerlines, cosmetic threads, the dimensions
  marked for drawing, balloons);
- Drawing Sheets: the sheet format of new sheets; Grid/Snap: the sheet grid; Line Font: the views' visible and
  hidden edge thickness and the detail circle, section and break line styles; Line Style: new dash patterns that
  join the line style lists of the annotation and sketch PMs; Image Quality: the shaded views' picture resolution
  and draft quality (TechDraw CoarseView) for new views;
- Drafting Standard: Rename, Save to External File / Load From External File (.fwstd, the Drafting Standard page
  and every page under it).
The values are kept in the drawing (its first sheet, SWDocProps). Nothing changes until they are set once.

Detailing mode (rough): the sheets stop following the models (TechDraw's Keep Updated off), so a big drawing opens
and is annotated without rebuilding its views; turning it off updates them."""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import json
import math
import re
import sys

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets

from . import cosmeticsafe
from . import metastep
from . import drawings as D
from .i18n import tr
from . import drawpmparts as P

STANDARDS = ("ANSI", "ISO", "DIN", "JIS", "BSI", "GOST", "GB")
# SolidWorks: a drafting standard whose settings differ from its base standard shows as "ANSI-MODIFIED", at the top
# of every page under Drafting Standard and in the title; picking another base standard puts every page under it
# back to that standard; Save to / Load From External File keep the standard's name. Off: as before.
STANDARD_MODIFIED = True
MODIFIED = "-MODIFIED"
ARROWS = ("Filled arrow", "Open arrow", "Tick", "Dot", "Open circle", "Fork", "Filled triangle", "None")
PRECISIONS = ("None", ".1", ".12", ".123", ".1234", ".12345")
TOLS = ("None", "Basic", "Bilateral", "Symmetric")
UNIT_SYSTEMS = (("MKS (meter, kilogram, second)", "m"), ("CGS (centimeter, gram, second)", "cm"),
                ("MMGS (millimeter, gram, second)", "mm"), ("IPS (inch, pound, second)", "in"))
SHARPS = ("Plus", "Plus with lines", "Star", "Dot", "Hollow dot", "Witness lines")     # SolidWorks' order
CLOUD_STYLES = ("Solid", "Dashed", "Phantom")
THICKNESS_NAMES = ("Thin", "Normal", "Thick", "Thick(2)", "Thick(3)", "Thick(4)", "Thick(5)", "Thick(6)")
THICKNESS_MM = {"Thin": 0.18, "Normal": 0.25, "Thick": 0.35, "Thick(2)": 0.5, "Thick(3)": 0.7, "Thick(4)": 1.0,
                "Thick(5)": 1.4, "Thick(6)": 2.0}       # SolidWorks' line thickness names (Line Thickness page)


# What the overall drafting standard sets on its pages (Drafting Standard combo: the pages under it take these,
# as when another base standard is picked): arrows, the annotation font, datum and view label styles, projection.
_EN = {"dim_arrow": "Filled arrow", "datum_frame": "Square", "datum_leader": "Filled triangle",
       "ann_font": "Century Gothic", "lbl_section": "SECTION", "lbl_detail": "DETAIL", "lbl_aux": "VIEW"}
_ISO = dict(_EN)          # SolidWorks keeps SECTION / DETAIL / VIEW labels under ISO too
STANDARD_PRESETS = {
    "ANSI": _EN,
    "ISO": _ISO,
    "DIN": _ISO,
    "BSI": _ISO,
    "JIS": dict(_ISO, ann_font="MS Gothic"),
    "GOST": dict(_ISO, ann_font="GOST type A", datum_leader="Filled triangle with shoulder"),
    "GB": dict(_ISO, ann_font="FangSong", datum_frame="Round", datum_leader="Filled triangle with shoulder"),
}


def standard_preset(standard):
    return dict(STANDARD_PRESETS.get(str(standard), _EN))


def _th_key(name):
    return "th_" + re.sub(r"[^A-Za-z0-9]", "", name)
BALLOON_LAYOUTS = ("Square", "Circular", "Top", "Bottom", "Left", "Right")
ZERO_QTY = ("0", "-", "Blank")
MISSING = ("Display with strikethrough", "Hide the row")
HOLE_CONTROL = ("A, B, C...", "1, 2, 3...")
ORIGIN_MARKS = ("Per Standard", "None")
BEND_NOTE_STYLES = ("Above Bend Line", "With Leader", "Inline")
# tests answer the file dialogs here: {"std_save_path": str, "std_load_path": str, "style_name": str}
ASK = {}
STD_FILTER = "FreeCAD drafting standards (*.fwstd)"
LIN_FILTER = "FreeCAD line styles (*.fwlin)"
# Line Style: SolidWorks' own styles (drawpmparts' sketch/annotation line styles) and the ones a drawing adds
BUILTIN_STYLES = ("Solid", "Dashed", "Phantom", "Chain", "Center", "Stitch")


TRAILING = ("Smart", "Show", "Remove", "Standard")
# rows of this dialog that the code reads by their Document Properties page and text
ROW_KEYS = {("Dimensions", "Leading zeroes"): "dim_lead", ("Dimensions", "Trailing zeroes, dimensions"): "dim_trail",
            ("Dimensions", "Trailing zeroes, tolerances"): "dim_trail_tol",
            ("Dimensions", "Trailing zeroes, properties"): "dim_trail_prop"}


def row(doc, page, text, default, key=None):
    """A Document Properties row: the drawing's own value (key, this dialog) when it has one, else the row of
    the FreeWorks Document Properties pages (the part's, kept in the document or as the default for new ones)."""
    key = key if key is not None else ROW_KEYS.get((page, text))
    if key is not None:
        v = stored(doc)
        if key in v:
            return v[key]
    try:
        from . import optionspages
        return optionspages.doc_value(doc, page, text, default)
    except Exception as _fw_err:
        _fw_log("drawdocprops.py:114", _fw_err)
        return default


def thickness_mm(name, default=0.18, doc=None):
    """The thickness (mm) of a SolidWorks line thickness name: the drawing's Line Thickness page, else the
    SolidWorks default."""
    name = str(name)
    if name not in THICKNESS_MM:
        return default
    try:
        doc = doc or App.ActiveDocument
        if doc is not None:
            v = stored(doc)
            if _th_key(name) in v:
                return float(v[_th_key(name)])
    except Exception as _fw_err:
        _fw_log("drawdocprops.py:129", _fw_err)
    return THICKNESS_MM[name]


LINE_STYLES = ("Visible", "Hidden", "Center", "Phantom", "Section", "CuttingPlane", "Chain", "NoLine")
THICK = ("0.18mm", "0.25mm", "0.35mm", "0.5mm", "0.7mm", "1mm", "1.4mm")


EXCLUSIONS = "m;mm;cm;km;um;\u00b5m;nm;s;Hz;Pa;"     # SolidWorks' Drafting Standard > Uppercase > Exclusion list


def exclusions(doc=None):
    """The words All uppercase leaves as typed (unit symbols)."""
    text = EXCLUSIONS
    if doc is not None:
        try:
            text = prop(doc, "upper_exclude") or ""
        except Exception as _fw_err:
            _fw_log("drawdocprops.py:147", _fw_err)
    return tuple(w for w in str(text).split(";") if w)


def upper_text(text, doc=None):
    ex = exclusions(doc)
    return re.sub(r"[^\s]+", lambda m: m.group(0) if m.group(0) in ex else m.group(0).upper(), text)


REV_SHAPES = ("Circle", "Triangle", "Square", "Hexagon")          # as drawtables' Revision Table PM
REV_CONTROL = ("A, B, C...", "1, 2, 3...")
REV_MULTI = ("See Sheet 1", "Linked", "Independent")


# Dimensions > Arrows > Size (as SOLIDWORKS: the arrowhead's width along the dimension line, ISO/ANSI-MM 3 mm).
# Off: the row is not shown and the dimensions keep TechDraw's own arrow size.
DIM_ARROW_SIZE = True
ARROW_SIZE_DEFAULT = 3.0
# Dimensions > Offset distances (from model 10 mm, between dimensions 6 mm: Smart Dimension's drag snap,
# drawdimtools.offsets) and Dimensions > Dual precision (unit and tolerance precision of the dual value). The values
# are the document's own Dimensions rows (doc.Meta, as the part Document Properties keep them); off: not shown here,
# and dual dimensions keep .123.
DIM_OFFSET_ROWS = True
DIM_DUAL_PRECISION = True
DUAL_PRECISIONS = ("0", ".1", ".12", ".123", ".1234", ".12345")
# Dimensions > Tolerance font > Font scale, as SOLIDWORKS (Use dimension font = 1: tolerances as tall as the value).
# TechDraw draws tolerance texts at its Tolerance text scale (0.5 by default, half the value's height), one setting
# for the session: the drawing in front sets it. Off: the row is not shown and TechDraw's own scale stays.
DIM_TOL_FONT = True
TOL_FONT_SCALE_DEFAULT = 1.0
TD_DIMENSIONS = "User parameter:BaseApp/Preferences/Mod/TechDraw/Dimensions"
DUAL_TOL_PRECISIONS = ("Same as nominal", "0", ".1", ".12", ".123")


def _read051():
    try:
        from . import optionspages
        return optionspages.read051()
    except Exception:
        return False


LOC_TEXTS = ("Sheet", "Zone", "None")
LOC_SIZES = ("Tight Fit", "1 Character", "2 Characters", "3 Characters", "4 Characters", "5 Characters")


def _location_label_sw():
    try:
        from . import drawannot
        return drawannot.location_label_sw()
    except Exception:
        return False


def S(key, text, kind, default, more=None):
    return {"key": key, "text": text, "kind": kind, "default": default, "more": more}


# SolidWorks' Dimensions and Tables sub-pages of a drawing: the same rows as a part's (optionspages.SUB_PAGES), kept
# in the drawing document (doc.Meta, where the dimensions and tables read them: row() and optionspages.doc_value)
DIM_SUBS = ("Angle", "Angular Running", "Arc Length", "Chamfer", "Diameter", "Hole Callout", "Linear", "Ordinate",
            "Radius")
TABLE_SUBS = ("Bend", "General", "Title Block Table")
ROW = "row:"


def _part_rows(page):
    """[(heading, [setting])] of a part sub-page as this dialog's settings (key row:<page>:<text>)."""
    try:
        from . import optionspages as OP
    except Exception:
        return []
    out = []
    for head, items in OP.SUB_PAGES.get(page, ()):
        ss = []
        for text, default in items:
            if (page, text) in getattr(OP, "UNREAD", ()):
                continue
            key = "%s%s:%s" % (ROW, page, text)
            choices = OP.CHOICES.get((page, text)) or OP.TEXT_CHOICES.get(text)
            if isinstance(default, bool):
                ss.append(S(key, text, "bool", default))
            elif choices:
                ss.append(S(key, text, "combo", default, list(choices) + ([] if str(default) in choices else [str(default)])))
            elif isinstance(default, (int, float)):
                ss.append(S(key, text, "num", float(default), (-1e4, 1e4, "")))
            else:
                ss.append(S(key, text, "text", default))
        if ss:
            out.append((head, ss))
    return out


def _row_key(key):
    page, _sep, text = key[len(ROW):].partition(":")
    return page, text


def _balloon_choices():
    from . import drawannot as DA
    return DA.BalloonPanel.SHAPES, DA.BALLOON_SIZES


def _layout_rows(kind):
    """Label layout rows of a Views page (LABEL_LAYOUT), per view type as SolidWorks has them; none when off."""
    if not LABEL_LAYOUT:
        return []
    return [S("lbl_%s_delim" % kind, "Scale delimiter", "combo", "X : X", LABEL_DELIMITERS),
            S("lbl_%s_stack" % kind, "Stacking", "combo", "Stacked", LABEL_STACKING),
            S("lbl_%s_above" % kind, "Display label above view", "bool", False)]


def pages():
    """(title, [(heading, [setting])], children) in SolidWorks' order."""
    from . import drawannot as DA
    shapes, sizes = _balloon_choices()
    annotations = ("Annotations", [
        ("Text", [S("ann_font", "Font", "text", "Century Gothic"),
                  S("ann_height", "Font height", "num", 3.5, (0.5, 50.0, "mm"))]),
        ("Leader", [S("pm:Note:SWNoteBorder", "Note border", "combo", "None", DA.NOTE_BORDERS)]),
    ], [
        ("Balloons", [("Single balloon", [S("pm:Balloon:SWBalloonStyle", "Style", "combo", "Circular", shapes),
                                          S("pm:Balloon:SWBalloonSize", "Size", "combo", "2 Characters", sizes),
                                          S("pm:Balloon:SWBalloonPadding", "Padding", "num", 1.5, (0, 50, "mm"))]),
                      ("Auto Balloon", [S("pm:Auto Balloon:SWBalloonStyle", "Style", "combo", "Circular", shapes),
                                        S("pm:Auto Balloon:SWBalloonSize", "Size", "combo", "2 Characters", sizes),
                                        S("pm:Auto Balloon:SWAutoBalloonLayout", "Auto balloon layout", "combo",
                                          "Square", BALLOON_LAYOUTS)])],
         []),
        ("Datums", [("Datum feature display type", [
            S("datum_frame", "Frame style", "combo", "Square", DA.DATUM_FRAMES),
            S("datum_leader", "Leader style", "combo", "Filled triangle", DA.DATUM_LEADERS)])] + ([
            # docprops051 (SOLIDWORKS 2024 read): Datum features > Next label, the letter of the next datum symbol
            ("Datum features", [S(ROW + "Datums:Next label", "Next label", "text", "A")])] if _read051() else []), []),
        ("Geometric Tolerances", [("Leader", [S("pm:Geometric Tolerance:SWAnnotArrow", "Leader style", "combo",
                                                 "Filled arrow", ("Filled arrow", "Open arrow", "Dot", "Filled triangle", "None"))])], []),
    ] + ([
        # loclabel r1 (SOLIDWORKS 2024 read): Annotations > Location Label
        ("Location Label", [("Text", [S("loc_upper", "Upper", "combo", "Sheet", LOC_TEXTS),
                                      S("loc_lower", "Lower", "combo", "Zone", LOC_TEXTS),
                                      S("loc_same", "Don't add same sheet number", "bool", True)]),
                            ("Style", [S("loc_size", "Size", "combo", "2 Characters", LOC_SIZES)])], []),
    ] if _location_label_sw() else []) + [
        ("Notes", [(None, [S("pm:Note:SWNoteFontSize", "Font height", "num", 3.5, (0.5, 50.0, "mm")),
                           S("pm:Note:SWNoteUpper", "All uppercase", "bool", False),
                           S("note_align", "Text alignment", "combo", "Left", NOTE_ALIGNS)]),
                   ("Leader anchor", [S("note_anchor", "Anchor", "combo", "Closest", NOTE_ANCHORS)]),
                   ("Leader display", [S("note_leader", "Leader", "combo", "Bent", NOTE_LEADER_LOOKS)])], []),
        ("Revision Clouds", [(None, [S("pm:Revision Cloud:SWCloudShape", "Shape", "combo", "Rectangle",
                                       ("Rectangle", "Ellipse", "Irregular polygon")),
                                     S("pm:Revision Cloud:SWCloudArc", "Maximum arc radius", "num", 3.0,
                                       (0.5, 100.0, "mm")),
                                     S("cloud_line", "Line style", "combo", "Solid", CLOUD_STYLES)])], []),
        ("Surface Finishes", [("Surface texture standard", [S("pm:Surface Finish:SWFinishStandard", "Standard",
                                                               "combo", "ISO 1302", DA.FINISH_STANDARDS)]),
                              ("Leader", [S("pm:Surface Finish:SWAnnotArrow", "Leader style", "combo", "Filled arrow",
                                            ("Filled arrow", "Open arrow", "Dot", "Filled triangle", "None"))])], []),
        ("Weld Symbols", [(None, [S("weld_fixed", "Fixed size weld symbols", "bool", True),
                                  S("weld_bead", "Weld bead display", "combo", "Simplified", ("Simplified", "Full"))])],
         []),
    ])
    dimensions = ("Dimensions", [
        ("Text", [S("dim_height", "Font height", "num", 3.5, (0.5, 50.0, "mm"))]),
        (None, [S("dim_dual", "Dual dimensions display", "bool", False),
                S("dim_parens", "Add parentheses by default", "bool", False),
                S("dim_center", "Center between extension lines", "bool", False),
                S("dim_broken", "Show dimensions as broken in break views", "bool", True),
                S("dim_reduce", "Reduce spacing when dimensions are deleted or edited", "bool", True)]),
        ("Primary precision", [S("dim_precision", "Unit precision", "combo", ".12", PRECISIONS),
                               S("dim_tolerance", "Tolerance", "combo", "None", TOLS),
                               S("dim_plus", "Maximum variation", "num", 0.1, (-100, 100, "mm")),
                               S("dim_minus", "Minimum variation", "num", -0.1, (-100, 100, "mm"))]),
    ] + ([("Dual precision", [S(ROW + "Dimensions:Dual precision", "Unit precision", "combo", ".123",
                                  DUAL_PRECISIONS),
                                S(ROW + "Dimensions:Dual tolerance precision", "Tolerance precision", "combo",
                                  "Same as nominal", DUAL_TOL_PRECISIONS)])] if DIM_DUAL_PRECISION else []) + [
        ("Zeroes", [S("dim_lead", "Leading zeroes", "combo", "Standard", ("Standard", "Show", "Remove")),
                    S("dim_trail", "Trailing zeroes, dimensions", "combo", "Smart", TRAILING),
                    S("dim_trail_tol", "Trailing zeroes, tolerances", "combo", "Smart", TRAILING),
                    S("dim_trail_prop", "Trailing zeroes, properties", "combo", "Smart", TRAILING)]),
        ("Arrows", [S("dim_arrow", "Style", "combo", "Filled arrow", ARROWS),
                    S("dim_arrows", "Placement", "combo", "Smart", ("Smart", "Inside", "Outside"))]
                   + ([S("dim_arrow_size", "Size", "num", ARROW_SIZE_DEFAULT, (0.1, 50.0, "mm"))]
                      if DIM_ARROW_SIZE else [])),
    ] + ([("Tolerance font", [S("dim_tol_scale", "Font scale", "num", TOL_FONT_SCALE_DEFAULT, (0.1, 2.0, ""))])]
         if DIM_TOL_FONT else []) + [
        ("Extension lines", [S("dim_gap", "Gap", "num", 0.75, (0.0, 10.0, "")),
                             S("dim_beyond", "Beyond dimension line", "num", 0.0, (0.0, 20.0, "mm")),
                             S("dim_line", "Line thickness", "combo", "0.25mm", THICK)]),
        ("Break dimension/extension lines", [S("dim_break_gap", "Gap", "num", 1.0, (0.0, 20.0, "mm")),
                                             S("dim_break_arrows", "Break around dimension arrows only", "bool",
                                               False)]),
    ] + ([("Offset distances", [S(ROW + "Dimensions:Offset from model", "Offset from model", "num", 10.0,
                                    (0.1, 500.0, "mm")),
                                  S(ROW + "Dimensions:Offset between dimensions", "Offset between dimensions",
                                    "num", 6.0, (0.1, 500.0, "mm"))])] if DIM_OFFSET_ROWS else []) + [
        ("Hole Callout", [S("pm:Hole Callout:SWHolePrecision", "Precision", "combo", ".12", DA.PRECISIONS)]),
    ], [(p, _part_rows(p), []) for p in DIM_SUBS])
    centers = ("Centerlines/Center Marks", [
        ("Center marks", [S("pm:Center Mark:SWCenterMarkSize", "Size", "num", 2.5, (0.1, 100.0, "mm")),
                          S("pm:Center Mark:SWCenterMarkExtended", "Extended lines", "bool", True)]),
        ("Centerlines", [S("cl_over", "Extension", "num", 2.0, (0.0, 50.0, "mm"))]),
    ], [])
    tables = ("Tables", [("Text", [S("tbl_height", "Font height", "num", 3.5, (0.5, 50.0, "mm"))]),
                         ("Border", [S("tbl_line", "Line thickness", "combo", "0.18mm", THICK),     # SW: 0.0071 in
                                     S("tbl_box", "Box thickness", "combo", "Thin", THICKNESS_NAMES),
                                     S("tbl_grid", "Grid thickness", "combo", "Thin", THICKNESS_NAMES)])], [
        ("Bill of Materials", [(None, [S("bom_noqty", "Do not add QTY next to configuration name", "bool", False),
                                       S("bom_zero", "Zero quantity display", "combo", "0", ZERO_QTY),
                                       S("bom_missing", "Missing component", "combo", MISSING[0], MISSING)])], []),
        ("Hole", [(None, [S("hole_alpha", "Alpha/numerical control", "combo", HOLE_CONTROL[0], HOLE_CONTROL),
                          S("hole_origin", "Origin indicator", "combo", ORIGIN_MARKS[0], ORIGIN_MARKS)])], []),
    ] + ([
        # docprops051: Tables > Punch (SOLIDWORKS 2024 read): what the Punch Table and its tags use
        ("Punch", [("Location precision", [S("punch_prec", "Precision", "combo", ".12", PRECISIONS)]),
                   ("Alpha/numerical control", [S("punch_alpha", "Tags", "combo", HOLE_CONTROL[0], HOLE_CONTROL)]),
                   ("Tag angle/offset from profile center", [
                       S("punch_tag_angle", "Angle", "num", 45.0, (-360.0, 360.0, "\u00b0")),
                       S("punch_tag_offset", "Offset", "num", 7.874, (0.0, 100.0, "mm"))])], []),
    ] if _read051() else []) + [
        ("Revision", [("Revision symbol shapes", [S("rev_shape", "Shape", "combo", "Triangle", REV_SHAPES)]),
                      ("Alpha/numerical control", [S("rev_control", "Start with", "combo", REV_CONTROL[0],
                                                     REV_CONTROL)]),
                      ("Multi-sheet style", [S("rev_multi", "Style", "combo", REV_MULTI[0], REV_MULTI)]),
                      (None, [S("pm:Revision Table:SWRevAutoSymbol", "Enable symbol when adding new revision", "bool",
                                True)])], []),
    ] + ([
        # weldqty r1 (SOLIDWORKS 2024 read): Tables > Weld
        ("Weld", [(None, [S("weld_both_one", "Set the quantity of 'Both Sides' weld bead as 1", "bool", False)])], []),
    ] if _read051() else []) + [
    ] + [(p, _part_rows(p), []) for p in TABLE_SUBS])
    views = ("Views", [   # SolidWorks: Views, with a page for each view type under it
        (None, [S("lbl_on", "Display labels under new views", "bool", True)]),
    ], [
        ("Auxiliary", [("Label", [S("lbl_aux", "Name", "text", "VIEW")] + _layout_rows("aux"))], []),
        ("Detail", [("Label", [S("lbl_detail", "Name", "text", "DETAIL"),
                               S("lbl_detail_scale", "Scale", "bool", True)] + _layout_rows("detail"))], []),
        ("Orthographic", [("Label", [S("lbl_ortho_on", "Display label", "bool", False),
                                     S("lbl_ortho", "Name", "text", "VIEW"),
                                     S("lbl_ortho_scale", "Scale", "bool", False)] + _layout_rows("ortho"))], []),
        ("Other", [("Label", [S("lbl_other_on", "Display label", "bool", False),
                              S("lbl_other", "Name", "text", "VIEW"),
                              S("lbl_other_scale", "Scale", "bool", True)] + _layout_rows("other"))], []),
        ("Section", [("Label", [S("lbl_section", "Name", "text", "SECTION"),
                                S("lbl_section_scale", "Scale", "bool", True)] + _layout_rows("section"))], []),
    ])
    sharps = ("Virtual Sharps", [(None, [S("sharp_style", "Virtual sharp style", "combo", "Witness lines", SHARPS)])], [])
    drafting = ("Drafting Standard", [
        (None, [S("standard", "Overall drafting standard", "combo", "ANSI", STANDARDS)]),
        ("Uppercase", [S("upper_notes", "All uppercase for notes", "bool", False),
                       S("upper_dims", "All uppercase for dimensions and hole callouts", "bool", False),
                       S("upper_tables", "All uppercase for tables", "bool", False),
                       S("upper_exclude", "Exclusion list", "text", EXCLUSIONS)]),
    ], [annotations, dimensions, centers, tables, views, sharps])
    detailing = ("Detailing", [
        ("Auto insert on view creation", [
            S("auto_holes", "Center marks-holes -part", "bool", True),
            S("auto_fillets", "Center marks-fillets -part", "bool", False),
            S("auto_slots", "Center marks-slots -part", "bool", False),
            S("auto_holes_asm", "Center marks-holes -assembly", "bool", False),
            S("auto_fillets_asm", "Center marks-fillets -assembly", "bool", False),
            S("auto_slots_asm", "Center marks-slots -assembly", "bool", False),
            S("auto_centerlines", "Centerlines", "bool", False),
            S("auto_threads", "Cosmetic threads", "bool", False),
            S("auto_dims", "Dimensions marked for drawing", "bool", False),
            S("auto_balloons", "Balloons", "bool", False)]),
        ("Detailing mode", [S("detail_cache", "Include detailing mode data when saving", "bool", False)]),
        ("Selection", [S("highlight_refs", "Highlight associated elements on reference dimension selection", "bool",
                         True)]),
        ("Display data", [S("save_tess", "Save tessellated data for drawings with shaded and draft quality views",
                            "bool", True)]),
    ] + ([
        # docprops051 (SOLIDWORKS 2024 read): rows the drawing already uses
        (None, [S(ROW + "Detailing:Hide dangling dimensions and annotations", "Hide dangling dimensions and annotations",
                  "bool", False)]),
        ("View break lines", [S("vb_gap", "Gap", "num", 10.0, (0.1, 1000.0, "mm"))]),
    ] if _read051() else []), [])
    sheets = ("Drawing Sheets", [("Sheet format/size", [
        S("sheet_own", "Use different sheet format for new sheets", "bool", False),
        S("sheet_format", "Sheet format", "combo", "A (ANSI) Landscape", _sheet_names())]),
        ("Multi-sheet custom properties source", [
            S("sheet_props_all", "Use custom property values from this sheet on all sheets", "bool", False),
            S("sheet_props_number", "Sheet number", "num", 1.0, (1.0, 999.0, ""))])], [])
    grid = ("Grid/Snap", [("Grid", [S("grid_on", "Display grid", "bool", False),
                                    S("grid_major", "Major grid spacing", "num", 10.0, (0.5, 500.0, "mm"))])], [])
    units = ("Units", [(None, [S("units", "Unit system", "combo", "mm", [u for _t, u in UNIT_SYSTEMS])])], [])
    font = ("Line Font", [
        # SolidWorks 2024 Line Font: Visible Edges Normal (0.25mm), Hidden Edges Thin (0.18mm)
        ("Visible Edges", [S("lf_visible", "Thickness", "combo", "0.25mm", THICK)]),
        ("Hidden Edges", [S("lf_hidden", "Thickness", "combo", "0.18mm", THICK)]),
        ("Detail Circle", [S("lf_detail", "Style", "combo", "Hidden", LINE_STYLES)]),
        ("Section Line", [S("lf_section", "Style", "combo", "Center", LINE_STYLES)]),
        ("Break Lines", [S("lf_break", "Style", "combo", "Visible", LINE_STYLES)]),
    ] + ([("Tangent Edges With Font", [S("lf_tangent_style", "Style", "combo", "Phantom", LINE_STYLES),
                                       S("lf_tangent_thick", "Thickness", "combo", "0.18mm", THICK)])]
         if LINE_FONT_TANGENT else []) + ([
        ("Crosshatch", [S("lf_hatch_thick", "Thickness", "combo", "0.18mm", THICK)]),
        ("Cosmetic Thread", [S("lf_thread_thick", "Thickness", "combo", "0.18mm", THICK)]),
    ] if LINE_FONT_MORE else []), [])
    thickness = ("Line Thickness", [(None, [S(_th_key(n), n, "num", THICKNESS_MM[n], (0.01, 10.0, "mm"))
                                            for n in THICKNESS_NAMES])], [])
    linestyle = ("Line Style", [("Line styles", [S("line_styles", "Line style", "linestyles", {})])], [])
    quality = ("Image Quality", [
        ("Shaded and draft quality HLR/HLV resolution", [
            S("iq_shaded", "Resolution (Low 1 - 10 High)", "num", 5.0, (1.0, 10.0, ""))]),
        ("Wireframe and high quality HLR/HLV resolution", [
            S("iq_wire", "Resolution (Low 1 - 10 High)", "num", 5.0, (1.0, 10.0, "")),
            S("iq_draft_new", "Draft quality for new views", "bool", False)])], [])
    sheetmetal = ("Sheet Metal", [("Bend notes", [
        S("sm_bend_notes", "Display sheet metal bend notes", "bool", True),
        S("sm_note_style", "Style", "combo", "Above Bend Line", BEND_NOTE_STYLES),
        S("sm_note_format", "Format (<direction> <angle> <radius> <order>)", "text",
          "<direction>  <angle>°  R <radius>")]),
        ("Flat pattern", [S("sm_grain", "Display grain direction", "bool", False),
                          S("sm_bbox", "Display bounding box", "bool", False)]),
        ("Flat pattern colors", [S("sm_col_up", "Bend Lines - Up Direction", "color", "#000000"),
                                 S("sm_col_down", "Bend Lines - Down Direction", "color", "#000000"),
                                 S("sm_col_bbox", "Bounding Box", "color", "#000000")])], [])
    return _with_layer_rows([drafting, detailing, sheets, grid, units, font, linestyle, thickness, quality,
                             sheetmetal])


# SolidWorks' Document Properties > Annotations (Balloons, Datums, Geometric Tolerances, Notes, Revision Clouds,
# Surface Finishes, Weld Symbols), Dimensions, Centerlines/Center Marks and Tables each have a Layer: a new item of
# that type goes on it (else on the current layer, as before). Off: no Layer rows; new dimensions and
# balloons go on the current layer, as before.
LAYER_PER_TYPE = True
LAYER_PAGES = {"Balloons": "layer_balloon", "Datums": "layer_datum", "Geometric Tolerances": "layer_gtol",
               "Notes": "layer_note", "Revision Clouds": "layer_cloud", "Surface Finishes": "layer_finish",
               "Weld Symbols": "layer_weld", "Dimensions": "layer_dim", "Centerlines/Center Marks": "layer_center",
               "Tables": "layer_table"}
LAYER_OF_KIND = {"Note": "layer_note", "MultiJogLeader": "layer_note", "Balloon": "layer_balloon",
                 "StackedBalloon": "layer_balloon", "DatumFeature": "layer_datum",
                 "GeometricTolerance": "layer_gtol", "SurfaceFinish": "layer_finish", "WeldSymbol": "layer_weld",
                 "RevisionCloud": "layer_cloud"}
LAYER_LINES = ("SWCenterMarks", "SWCenterlines")      # a view's center marks and centerlines (cosmetic lines)


def _layer_choices():
    """-None- and the layers of the drawing in front (the one Document Properties is open on)."""
    names = [P.NONE_LAYER]
    try:
        doc = App.ActiveDocument
        names += [L["name"] for L in P.layers(doc) if L.get("name")] if doc is not None else []
    except Exception as _fw_err:
        _fw_log("drawdocprops.py:layer choices", _fw_err)
    return names


def _with_layer_rows(tree):
    """The pages with a Layer group on each annotation type's page (LAYER_PER_TYPE)."""
    if not LAYER_PER_TYPE:
        return tree
    choices = _layer_choices()

    def walk(items):
        out = []
        for title, groups, children in items:
            key = LAYER_PAGES.get(title)
            if key:
                groups = list(groups) + [("Layer", [S(key, "Layer", "combo", P.NONE_LAYER, list(choices))])]
            out.append((title, groups, walk(children)))
        return out
    return walk(tree)


def type_layer_key(obj):
    """The Document Properties Layer setting for obj's type, or None."""
    tid = getattr(obj, "TypeId", "")
    if tid == "TechDraw::DrawViewDimension":
        return "layer_dim"
    if tid == "TechDraw::DrawViewBalloon":
        return "layer_balloon"
    if tid == "TechDraw::DrawViewSpreadsheet" and getattr(obj, "SWTable", ""):
        return "layer_table"
    if tid == "TechDraw::DrawViewSymbol":
        return LAYER_OF_KIND.get(getattr(obj, "SWAnnotation", ""))
    return None


def type_layer(doc, obj):
    """The layer Document Properties give obj's type, when it is a layer of the drawing, else None."""
    key = type_layer_key(obj)
    if key is None:
        return None
    name = stored(doc).get(key, P.NONE_LAYER)
    return name if name and name != P.NONE_LAYER and P.layer(doc, name) is not None else None


def layer_lines(view):
    """New center marks and centerlines of a view go on the Centerlines/Center Marks layer."""
    if not LAYER_PER_TYPE:
        return 0
    doc = view.Document
    name = stored(doc).get("layer_center", P.NONE_LAYER)
    if not name or name == P.NONE_LAYER or P.layer(doc, name) is None:
        return 0
    done = {t.partition("|")[0] for t in list(getattr(view, "SWLayerTags", []) or [])}
    n = 0
    for prop in LAYER_LINES:
        for tag in list(getattr(view, prop, []) or []):
            if tag and tag not in done:
                P.layer_cosmetic(view, tag, name)
                done.add(tag)
                n += 1
    return n


def keep_without_layer(doc):
    """The center marks and centerlines there are stay where they are: the layer being set is for new ones."""
    for view in doc.findObjects("TechDraw::DrawViewPart"):
        rows = list(getattr(view, "SWLayerTags", []) or [])
        done = {t.partition("|")[0] for t in rows}
        for prop in LAYER_LINES:
            for tag in getattr(view, prop, []) or []:
                if tag and tag not in done:
                    P.layer_cosmetic(view, tag, P.NONE_LAYER)


def _layer_lines_later(dname, name):
    try:
        view = App.getDocument(dname).getObject(name)
        if view is not None:
            layer_lines(view)
    except Exception as _fw_err:
        _fw_log("drawdocprops.py:layer lines", _fw_err)


def _sheet_names():
    try:
        from . import drawsheet
        return [s[0] for s in drawsheet.SIZES]
    except Exception:
        return ["A (ANSI) Landscape"]


def all_settings():
    out = []

    def walk(items):
        for title, groups, children in items:
            for _h, ss in groups:
                out.extend(ss)
            walk(children)
    walk(pages())
    return out


_DEFAULTS = {}


def defaults():
    """{key: default} of every Document Properties setting. Worked out once: the settings tree is the same all
    session, and prop() asks for it often (the sheet's 1 s tick: 20 ms of a 28 ms tick on the engine drawing)."""
    if not _DEFAULTS:
        _DEFAULTS.update({s["key"]: s["default"] for s in all_settings()})
    return dict(_DEFAULTS)


# --------------------------------------------------------------------------- the store
def stored(doc):
    """The drawing's own values ({} until Document Properties were set once). Until then its drafting standard is
    the sheets' own (an ISO sheet in first angle is ISO): the ANSI default made OK in Document Properties put a
    new ISO drawing's projected views on the other side of their parent."""
    if doc is None:
        return {}
    v = P._get(doc, "SWDocProps", {}) or {}
    if "standard" not in v:
        std = sheet_standard(doc)
        if std:
            v = dict(v, standard=std)
    return v


def sheet_standard(doc):
    """The drafting standard the drawing's first sheet was made with: as last applied, else its projection's."""
    try:
        pages = doc.findObjects("TechDraw::DrawPage")
    except Exception:
        return None
    if not pages:
        return None
    std = getattr(pages[0], "SWDraftStandard", "") or ""
    if std in STANDARDS:
        return std
    return "ISO" if getattr(pages[0], "ProjectionType", "") == "First angle" else "ANSI"


def units(doc):
    """Document Properties > Units of the drawing: as set, else the document's own unit system (an IPS
    document's drawing is IPS)."""
    v = stored(doc)
    if v.get("units") in [u for _t, u in UNIT_SYSTEMS]:
        return v["units"]
    try:
        from . import unitspage
        symbol = unitspage.length_unit(doc)[0]
    except Exception:
        symbol = "mm"
    return {"ft": "in"}.get(symbol, symbol) if {"ft": "in"}.get(symbol, symbol) in [u for _t, u in UNIT_SYSTEMS] \
        else "mm"


def prop(doc, key):
    v = stored(doc)
    if key in v:
        return v[key]
    if not _DEFAULTS:
        defaults()
    return _DEFAULTS.get(key)


def set_props(doc, values):
    P._set(doc, "SWDocProps", values, "Document Properties")


# --------------------------------------------------------------------------- Drafting Standard to a file
STANDARD_PAGES = ("Drafting Standard",)


def standard_keys():
    """The settings a drafting standard file holds: the Drafting Standard page and every page under it."""
    out = []

    def walk(items, inside):
        for title, groups, children in items:
            now = inside or title in STANDARD_PAGES
            if now:
                for _h, ss in groups:
                    out.extend(s["key"] for s in ss)
            walk(children, now)
    walk(pages(), False)
    return out


def save_standard(values, path):
    keys = standard_keys()
    data = {"FreeWorksDraftingStandard": 1, "standard": values.get("standard"),
            "values": {k: values[k] for k in keys if k in values}}
    if STANDARD_MODIFIED:
        data["name"] = standard_label(values)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, sort_keys=True)
    return path


def base_values(standard):
    """{key: value} of the Drafting Standard page and the pages under it as the base standard sets them."""
    out = dict(defaults())
    out.update(standard_preset(standard))
    out["standard"] = str(standard)
    return {k: out[k] for k in standard_keys() if k in out}


def _same(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return bool(a) == bool(b)
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) < 1e-9
    return str(a) == str(b)


def modified_keys(values):
    """The keys under Drafting Standard whose value is not the base standard's."""
    base = base_values(values.get("standard") or "ANSI")
    return [k for k, v in base.items() if k != "standard" and k in values and not _same(values[k], v)]


def standard_label(values, name=None):
    """What SolidWorks shows as the overall drafting standard: its own name (Rename, or loaded from a file), else
    the base standard, with -MODIFIED when a setting under it is not the base standard's."""
    name = name if name is not None else values.get("std_name")
    if name:
        return str(name)
    std = str(values.get("standard") or "ANSI")
    return std + MODIFIED if modified_keys(values) else std


def under_standard():
    """The titles of the Drafting Standard page and every page under it."""
    out = []

    def walk(items, inside):
        for title, _groups, children in items:
            now = inside or title in STANDARD_PAGES
            if now:
                out.append(title)
            walk(children, now)
    walk(pages(), False)
    return out


def standard_file_name(path):
    """The name a drafting standard file keeps (Save to External File), else the file's own name."""
    import os
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        name = str(data.get("name") or "").strip() if isinstance(data, dict) else ""
    except Exception as _fw_err:
        _fw_log("drawdocprops.py:standard name", _fw_err)
        name = ""
    if not name:
        name = os.path.splitext(os.path.basename(path))[0]
    if name in STANDARDS or name.endswith(MODIFIED):
        return None                     # a base standard (or one only modified): no name of its own
    return name


def load_standard(path):
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, dict) or "values" not in data:
        raise ValueError("not a drafting standard file")
    keys = set(standard_keys())
    return {k: v for k, v in data["values"].items() if k in keys}


# --------------------------------------------------------------------------- Line Style / Image Quality
def _pattern(text):
    """'6, 1.5, 1' -> '6,1.5,1' (dash, gap, dash... in mm; '' is a solid line)."""
    nums = [float(x) for x in re.split(r"[,;\s]+", str(text).strip()) if x]
    if any(n < 0 for n in nums) or (nums and len(nums) % 2):
        raise ValueError("a line style is pairs of dash and gap lengths")
    return ",".join(("%g" % n) for n in nums)


def line_styles(doc=None):
    """{name: dash pattern} of every line style: SolidWorks' own and the drawing's (Line Style page)."""
    out = {k: P.DASHES.get(k, "") for k in BUILTIN_STYLES}
    own = prop(doc, "line_styles") if doc is not None else {}
    out.update(own or {})
    return out


def apply_line_styles(doc):
    """The drawing's line styles go into the style lists of the annotation and sketch PMs."""
    own = (prop(doc, "line_styles") or {}) if doc is not None else {}
    for k in list(P.DASHES):
        if k not in BUILTIN_STYLES and k not in own:
            del P.DASHES[k]
    P.DASHES.update(own)
    P.LINE_STYLES = tuple(BUILTIN_STYLES) + tuple(k for k in own if k not in BUILTIN_STYLES)


def shaded_ppm(doc=None):
    """Shaded views: picture pixels per sheet mm from Image Quality (5 = 20 px/mm, 10 = 40, 1 = 4)."""
    try:
        return 4.0 * max(1.0, min(10.0, float(prop(doc, "iq_shaded"))))
    except Exception:
        return 20.0


def draft_new_views(doc):
    """New views open in draft quality (TechDraw CoarseView) when Image Quality says so or the wireframe
    resolution is at its lowest."""
    if not stored(doc):
        return None
    return bool(prop(doc, "iq_draft_new")) or float(prop(doc, "iq_wire")) <= 1.0


# --------------------------------------------------------------------------- applying
# SolidWorks' Line Font > Tangent Edges With Font: the style and thickness of the tangent edges of views set to
# Tangent Edges With Font. Changing them redraws those views' tangent lines. Off: no such row; the lines
# are phantom, 0.18 mm, as before.
LINE_FONT_TANGENT = True

# a Line Font style -> TechDraw cosmetic line style (0 none, 1 solid, 2 dashed, 3 dotted, 4 dash-dot, 5 dash-dot-dot)
CE_STYLES = {"Visible": 1, "Hidden": 2, "Center": 4, "Phantom": 5, "Section": 1, "CuttingPlane": 4, "Chain": 4,
             "NoLine": 0}


def tangent_font(doc):
    """(TechDraw line style, thickness in mm) of the Tangent Edges With Font lines in doc."""
    return CE_STYLES.get(str(prop(doc, "lf_tangent_style") or "Phantom"), 5), \
        _thick(str(prop(doc, "lf_tangent_thick") or "0.18mm"))


# SolidWorks' Line Font > Crosshatch and Cosmetic Thread: the thickness of section and area hatch lines, and of
# cosmetic thread lines (their visible / hidden style stays). New ones take it too. Off: no such rows;
# hatches keep TechDraw's weight and thread lines are drawn thin, as before.
LINE_FONT_MORE = True

HATCH_TIDS = ("TechDraw::DrawViewSection", "TechDraw::DrawComplexSection", "TechDraw::DrawGeomHatch")
THREAD_LINES = "SWThreadLines"          # a view's cosmetic thread lines (drawannot.cosmetic_threads)


def hatch_weight(obj, v):
    """Line Font > Crosshatch on a section view's or area hatch's hatch lines. True when set."""
    vo = getattr(obj, "ViewObject", None)
    if vo is None or not hasattr(vo, "WeightPattern"):
        return False
    w = _thick(str(v.get("lf_hatch_thick") or "0.18mm"))
    if abs(float(vo.WeightPattern) - w) > 1e-9:
        vo.WeightPattern = w
    return True


def thread_weight(view, v):
    """Line Font > Cosmetic Thread on the view's cosmetic thread lines (their style kept). The lines changed."""
    if not getattr(view, THREAD_LINES, None):
        return 0
    with cosmeticsafe.editing(view):
        return _thread_weight(view, v)


def _thread_weight(view, v):
    w = _thick(str(v.get("lf_thread_thick") or "0.18mm"))
    n = 0
    for tag in list(getattr(view, THREAD_LINES, []) or []):
        try:
            ce = view.getCosmeticEdge(tag)
        except Exception:
            continue
        if ce is None:
            continue
        fmt = ce.Format
        if isinstance(fmt, dict):
            if abs(float(fmt.get("weight", 0.0)) - w) <= 1e-9:
                continue
            fmt = dict(fmt)
            fmt["weight"] = w
        elif isinstance(fmt, (list, tuple)) and len(fmt) > 1:
            if abs(float(fmt[1]) - w) <= 1e-9:
                continue
            fmt = list(fmt)
            fmt[1] = w
            fmt = tuple(fmt)
        else:
            continue
        ce.Format = fmt
        if hasattr(view, "replaceCosmeticEdge"):
            view.replaceCosmeticEdge(ce)
        n += 1
    return n


def _line_font_later(dname, name):
    try:
        doc = App.getDocument(dname)
        obj = doc.getObject(name) if doc is not None else None
        if obj is None:
            return
        v = dict(defaults(), **stored(doc))
        if obj.TypeId in HATCH_TIDS:
            hatch_weight(obj, v)
        if thread_weight(obj, v) if THREAD_LINES in getattr(obj, "PropertiesList", ()) else 0:
            doc.recompute([obj])
    except Exception as _fw_err:
        _fw_log("drawdocprops.py:line font later", _fw_err)


def tangent_font_tag(font):
    return "%d|%g" % (int(font[0]), float(font[1]))


def _thick(text):
    try:
        return float(text[:-2])
    except Exception:
        return 0.35


def apply_page(page, v):
    want = "Third angle" if v["standard"] == "ANSI" else "First angle"
    was = getattr(page, "SWDraftStandard", None)
    if "SWDraftStandard" not in page.PropertiesList:
        page.addProperty("App::PropertyString", "SWDraftStandard", "FreeCAD", "drafting standard last applied")
    page.SWDraftStandard = v["standard"]
    if was == v["standard"]:
        pass                                # the sheet keeps its own projection (Sheet Properties)
    elif page.ProjectionType != want:
        page.ProjectionType = want
        try:
            D.flip_projected(page)          # the projected views go to the other side of their parent
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: projection type: %s\n" % error)
    for o in page.Views:
        if o.TypeId == "TechDraw::DrawProjGroup":
            o.ProjectionType = page.ProjectionType
    try:
        page.ViewObject.ShowGrid = bool(v["grid_on"])
        page.ViewObject.GridSpacing = float(v["grid_major"])
    except Exception as _fw_err:
        _fw_log("drawdocprops.py:492", _fw_err)


def apply_view(view, v):
    vo = getattr(view, "ViewObject", None)
    if vo is None:
        return
    for name, value in (("LineWidth", _thick(v["lf_visible"])), ("HiddenWidth", _thick(v["lf_hidden"])),
                        ("HighlightLineStyle", v["lf_detail"]), ("SectionLineStyle", v["lf_section"]),
                        ("BreakLineStyle", v["lf_break"])):
        if hasattr(vo, name):
            try:
                setattr(vo, name, value)
            except Exception as _fw_err:
                _fw_log("drawdocprops.py:506", _fw_err)
    if LINE_FONT_MORE:
        try:
            hatch_weight(view, v)
            thread_weight(view, v)
        except Exception as _fw_err:
            _fw_log("drawdocprops.py:line font more", _fw_err)
    if LINE_FONT_TANGENT and getattr(view, "SWTangentEdges", "") == "With Font":
        try:
            if getattr(view, "SWTangentFont", "") != tangent_font_tag(tangent_font(view.Document)):
                from . import drawviewcmds         # the tangent lines drawn again in the new font
                drawviewcmds.font_tangents(view, True)
        except Exception as _fw_err:
            _fw_log("drawdocprops.py:tangent font", _fw_err)


PLAIN = re.compile(r"^([\u2300R]?)%\.\d+[wf]$")      # the plain value, a diameter's or radius's with its sign


def _upper_spec(spec):
    """Uppercase outside the %... value tokens."""
    parts = re.split(r"(%[-+ #0]*\d*(?:\.\d+)?[wfgGeE])", spec)
    return "".join(p if i % 2 else upper_text(p) for i, p in enumerate(parts))


upper_spec = _upper_spec        # public name (dimtextsave's settle re-record compares with it)


# ------------------------------------------------------------------ notelook r1
NOTE_TYPES = ("TechDraw::DrawViewAnnotation", "TechDraw::DrawViewBalloon", "TechDraw::DrawLeaderLine")
LEADER_MM = 0.18                # SOLIDWORKS ISO note / balloon leader thickness (SW read drwlook055: 0.0071 in)


def _note_look_on():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("DocPropsNoteLook", True)
    except Exception:
        return True


def _td_label_defaults():
    """(font, size mm, leader width mm) TechDraw gives a new note, balloon and leader."""
    font, size = "osifont", 5.0
    try:
        g = App.ParamGet("User parameter:BaseApp/Preferences/Mod/TechDraw/Labels")
        font = g.GetString("LabelFont", "osifont") or "osifont"
        size = g.GetFloat("LabelSize", 5.0) or 5.0
    except Exception as _fw_err:
        _fw_log("drawdocprops.py:notelook defaults", _fw_err)
    return font, float(size), 0.35


def _mm(q):
    return float(getattr(q, "Value", q))


def apply_note_look(obj, v):
    """notelook r1: a note, balloon or leader that still has TechDraw's own look (osifont 5 mm, 0.35 mm leader) takes
    the drawing's annotation font and height and a thin leader, as in SOLIDWORKS (Document Properties > Annotations:
    ISO Century Gothic 3.5 mm, leaders 0.18 mm; SW read drwlook055). A font, size or width set on the item itself
    (by the file or the user) is kept. Switch Mod/FreeWorks DocPropsNoteLook (on)."""
    if not _note_look_on():
        return
    font0, size0, width0 = _td_label_defaults()
    font, size = v.get("ann_font") or "", v.get("ann_height")
    vo = getattr(obj, "ViewObject", None)
    tid = obj.TypeId
    if tid == "TechDraw::DrawViewAnnotation":
        if font and (obj.Font or "") in (font0, "osifont") and obj.Font != font:
            obj.Font = font
        if size and abs(_mm(obj.TextSize) - size0) < 1e-6 and abs(size - size0) > 1e-6:
            obj.TextSize = float(size)
        return
    if vo is None:
        return
    if tid == "TechDraw::DrawViewBalloon":
        if font and hasattr(vo, "Font") and (vo.Font or "") in (font0, "osifont") and vo.Font != font:
            vo.Font = font
        if size and hasattr(vo, "Fontsize") and abs(_mm(vo.Fontsize) - size0) < 1e-6 and abs(size - size0) > 1e-6:
            vo.Fontsize = float(size)
        try:
            apply_balloon_size(obj)
        except Exception as _fw_err:
            _fw_log("drawdocprops.py:balloon size", _fw_err)
    if hasattr(vo, "LineWidth") and abs(_mm(vo.LineWidth) - width0) < 1e-6:
        vo.LineWidth = LEADER_MM


BALLOON_DIA_MM = 10.16          # SOLIDWORKS balloon circle, "2 Characters" (SW read drwlook055: 0.400 in)


def _balloon_size_on():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("DocPropsBalloonSize", True)
    except Exception:
        return True


def letter_size(font, height):
    """The font-size (mm) for letters as high as TechDraw's at a font size of height: TechDraw makes the capitals that
    high (QGIView::exactFontSize), a font-size counts the whole letter with the room above and below it."""
    f = QtGui.QFont(font or "osifont")
    f.setPixelSize(200)
    cap = QtGui.QFontMetricsF(f).capHeight() / 200.0
    return float(height) / cap if 0.4 < cap < 1.0 else float(height) / 0.7


def balloon_text_radius(text, font, size_mm):
    """The radius (mm) TechDraw 26.3 gives a circular balloon at ShapeScale 1: half the diagonal of its label's box.
    The label font is sized so its capital height is the font size (QGIView::exactFontSize), and the label box has
    TechDraw's 4-unit text margin on each side (Rez: 10 scene units per mm). Measured on 26.3: 1, 12, 123, A1 within
    0.1 mm of this."""
    import math
    px = max(1, int(round(float(size_mm) * 10.0)))
    f = QtGui.QFont(font or "osifont")
    f.setPixelSize(px)
    cap = QtGui.QFontMetricsF(f).capHeight() or px * 0.7
    f.setPixelSize(max(1, int(round(px * px / cap))))
    fm = QtGui.QFontMetricsF(f)
    w = fm.horizontalAdvance(text or " ")
    return math.hypot(w / 2.0 + 4.0, fm.height() / 2.0 + 4.0) / 10.0


def apply_balloon_size(b):
    """balloonsize r1: a circular balloon that still has ShapeScale 1 is drawn at SOLIDWORKS' "2 Characters" circle
    (10.16 mm) when its text fits; longer text keeps TechDraw's tight circle (SOLIDWORKS grows it too).
    Switch Mod/FreeWorks DocPropsBalloonSize (on)."""
    if not _balloon_size_on() or getattr(b, "BubbleShape", "") != "Circular":
        return
    if abs(float(getattr(b, "ShapeScale", 1.0)) - 1.0) > 1e-9:
        return
    vo = getattr(b, "ViewObject", None)
    if vo is None or not hasattr(vo, "Fontsize"):
        return
    a = balloon_text_radius(str(b.Text or ""), getattr(vo, "Font", ""), _mm(vo.Fontsize))
    k = (BALLOON_DIA_MM / 2.0) / a if a > 0 else 1.0
    if k > 1.0 + 1e-6:
        b.ShapeScale = round(k, 4)


def _note_look_later(dname, name):
    try:
        doc = App.getDocument(dname)
        obj = doc.getObject(name)
        if obj is not None:
            apply_note_look(obj, dict(defaults(), **stored(doc)))
    except Exception as error:
        _fw_log("drawdocprops.py:notelook", error)


def _own_tolerance(dim):
    """drwwait r2: True when dim shows a tolerance or a basic box that Document Properties did not give it, so its text
    is not "the plain value" to restyle. A SOLIDWORKS drawing's dimensions are made with the file's tolerances while
    it opens; restyling them to the document's tolerance (None) dropped those in the GUI (headless never restyles).
    Switch Mod/FreeWorks DocPropsKeepOwnTolerance (on)."""
    try:
        if not App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("DocPropsKeepOwnTolerance", True):
            return False
        return bool(dim.TheoreticalExact or getattr(dim, "ArbitraryTolerances", False)
                    or abs(float(dim.OverTolerance)) > 1e-12 or abs(float(dim.UnderTolerance)) > 1e-12)
    except Exception:
        return False


def apply_dimension(dim, v):
    """The document's dimension settings on dim (its value text only while it is still the plain value and has
    no options of its own from the Dimension PM)."""
    from . import drawdimpm as DP
    vo = getattr(dim, "ViewObject", None)
    if vo is not None:
        try:
            if not getattr(dim, "SWFont", ""):
                vo.Fontsize = float(v["dim_height"])
                font = v.get("ann_font", "")
                page = TEXT_PAGES.get(dim.Type, "Linear")
                from . import optionspages as OP
                # A type's explicit font row is more specific than the global annotation font.
                if OP.DOC_META + OP._store_key(page, "Font") in dict(getattr(dim.Document, "Meta", {}) or {}):
                    font = row(dim.Document, page, "Font", font)
                if font and hasattr(vo, "Font"):
                    vo.Font = font                    # the document font (else TechDraw's osifont)
            vo.ArrowStyle = v["dim_arrow"]
            size = arrow_size(v)
            if size is not None and hasattr(vo, "Arrowsize") and abs(float(vo.Arrowsize) - size) > 1e-9:
                vo.Arrowsize = size
            vo.LineWidth = _thick(v["dim_line"])
            if set_tolerance_scale(tolerance_scale(v)) and (dim.OverTolerance or dim.UnderTolerance or
                                                           getattr(dim, "ArbitraryTolerances", False)):
                dim.touch()                       # drawn again at the new tolerance height
            if getattr(dim, "SWDocGap", "1") != "0":
                vo.GapFactorISO = float(v["dim_gap"])
                vo.GapFactorASME = float(v["dim_gap"])
            if not getattr(dim, "SWArrows", ""):
                placement = v.get("dim_arrows", "Smart")
                page = TEXT_PAGES.get(dim.Type, "Linear")
                from . import optionspages as OP
                # The dimension type's explicitly set row is more specific than the document-wide placement.
                if OP.DOC_META + OP._store_key(page, "Arrows") in dict(getattr(dim.Document, "Meta", {}) or {}):
                    placement = row(dim.Document, page, "Arrows", placement)
                vo.FlipArrowheads = placement == "Outside"
            vo.StandardAndStyle = "ASME Inlined" if v["standard"] == "ANSI" else "ISO Oriented"
            text_position(dim, vo, v["standard"])
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: Document Properties: %s\n" % error)
    own = DP.options_of(dim) and getattr(dim, "SWDocDefaults", "") != "1"
    if own:
        try:     # the Dimension PM's "(Document)" precision follows the new Primary precision
            DP.follow_document_precision(dim)
        except Exception as _fw_err:
            _fw_log("drawdocprops.py:follow precision", _fw_err)
        return
    from . import breakkeep, drawmaint
    if drawmaint._shown_lost(dim) or DP.typed_over(dim):
        return              # its last size, or a text of the user's own
    plain = PLAIN.match(breakkeep.own_text(dim)[0] or "")
    if plain and getattr(dim, "SWDocDefaults", "") != "1" and _own_tolerance(dim):
        plain = None        # drwwait r2: its tolerance is its own (read from the file, or set in TechDraw): kept
    if plain:
        if "SWDocPrefix" not in dim.PropertiesList:
            dim.addProperty("App::PropertyString", "SWDocPrefix", "FreeCAD", "the sign before the value (diameter, radius)")
            dim.setPropertyStatus("SWDocPrefix", ["Hidden"])
        if dim.SWDocPrefix != plain.group(1):
            dim.SWDocPrefix = plain.group(1)
    prefix = getattr(dim, "SWDocPrefix", "") or ""
    if not (plain or getattr(dim, "SWDocDefaults", "") == "1"):
        if v["upper_dims"] and (dim.FormatSpec or "") != _upper_spec(dim.FormatSpec or ""):
            dim.FormatSpec = _upper_spec(dim.FormatSpec)
        return
    angle = dim.Type in ("Angle", "Angle3Pt")
    chosen = units(dim.Document)
    try:
        from . import unitspage
        own = unitspage.length_unit(dim.Document)[0]
    except Exception:
        own = "mm"
    # the document's own unit: TechDraw writes it (with the schema's own format); another unit: worked out here
    units_now = chosen if chosen != own and not angle else "Document"
    tolerance = v["dim_tolerance"]
    page = TEXT_PAGES.get(dim.Type, "Linear")
    from . import optionspages as OP
    # PM options returned above; an explicit type row supplies the default tolerance mode.
    if OP.DOC_META + OP._store_key(page, "Tolerance") in dict(getattr(dim.Document, "Meta", {}) or {}):
        tolerance = row(dim.Document, page, "Tolerance", tolerance)
    DP.apply(dim, tol=tolerance, plus=float(v["dim_plus"]), minus=float(v["dim_minus"]),
             precision=v["dim_precision"], parens=bool(v["dim_parens"]), dual=bool(v["dim_dual"]),
             dual_unit="mm" if chosen == "in" else "in", units=units_now, from_doc=True, text=prefix + DP.DIM,
             **dual_precision_of(dim.Document))
    if row(dim.Document, "Dimensions", "Center between extension lines", False, "dim_center"):
        DP.center_text(dim)


def dual_precision_of(doc):
    """{"dual_precision": the document's Dimensions > Dual precision} while DIM_DUAL_PRECISION is on, else {}
    (drawdimpm.apply then keeps its own .123)."""
    if not DIM_DUAL_PRECISION:
        return {}
    v = str(row(doc, "Dimensions", "Dual precision", ".123"))
    if v not in DUAL_PRECISIONS:
        return {}
    return {"dual_precision": "None" if v == "0" else v}     # drawdimpm's name for no decimals


def tolerance_scale(v):
    """Dimensions > Tolerance font > Font scale (tolerance text height / value height), None while the switch is
    off or the value is not a usable number."""
    if not DIM_TOL_FONT:
        return None
    try:
        k = float(v.get("dim_tol_scale", TOL_FONT_SCALE_DEFAULT))
    except (TypeError, ValueError):
        return None
    return k if 0.05 <= k <= 5.0 else None


def set_tolerance_scale(k, params=None):
    """TechDraw's Tolerance text scale set to k. True when it changed (None: left as it is)."""
    if k is None:
        return False
    try:
        p = params if params is not None else App.ParamGet(TD_DIMENSIONS)
        if abs(p.GetFloat("TolSizeAdjust", 0.5) - k) < 1e-9:
            return False
        p.SetFloat("TolSizeAdjust", float(k))
        return True
    except Exception as _fw_err:
        _fw_log("drawdocprops.py:tolerance scale", _fw_err)
        return False


def follow_tolerance_scale(doc, v):
    """TechDraw has one Tolerance text scale for the session: it is doc's while doc's drawing is in front."""
    if set_tolerance_scale(tolerance_scale(v)):
        for dim in doc.findObjects("TechDraw::DrawViewDimension"):
            if float(dim.OverTolerance) or float(dim.UnderTolerance) or dim.ArbitraryTolerances:
                dim.recompute()         # drawn again: no Undo step, and the drawing is not marked as changed


def arrow_size(v):
    """The Arrows > Size the dimensions take (mm), None while the switch is off or the value is not a number."""
    if not DIM_ARROW_SIZE:
        return None
    try:
        size = float(v.get("dim_arrow_size", ARROW_SIZE_DEFAULT))
    except (TypeError, ValueError):
        return None
    return size if size > 0 else None


TEXT_PAGES = {"Diameter": "Diameter", "Radius": "Radius", "Angle": "Angle", "Angle3Pt": "Angle"}
TEXT_DEFAULTS = {"Diameter": "Broken leader, horizontal text", "Radius": "Broken leader, horizontal text",
                 "Angle": "Solid leader, aligned text", "Linear": "Solid leader, aligned text"}


# isodims r1: SOLIDWORKS' ISO default draws diameter and radius text along a straight leader with no shoulder
# (SW read drwlook055, item 8: "single straight leader ... text at the far end, no shoulder", aligned)
TEXT_DEFAULTS_ISO = dict(TEXT_DEFAULTS, Diameter="Solid leader, aligned text", Radius="Solid leader, aligned text")


def text_default(page, standard):
    """The Text position a dimension type has until its row is set: ANSI's, or ISO's for the other standards.
    Switch Mod/FreeWorks DocPropsIsoTextDefaults (on; off = ANSI's for every standard, as before)."""
    try:
        iso = App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("DocPropsIsoTextDefaults", True)
    except Exception:
        iso = True
    return (TEXT_DEFAULTS_ISO if iso and standard and standard != "ANSI" else TEXT_DEFAULTS)[page]


def text_position(dim, vo, standard):
    """Document Properties > Dimensions > <type> > Text position (and Diameter's Display second outside arrow)
    as TechDraw's dimension style. Linear and Angle keep the standard's style unless their row was changed."""
    own = getattr(dim, "SWTextPosition", "")
    if own:                                      # the dimension's own Custom Text Position (as DimensionPM.retextpos)
        vo.StandardAndStyle = {"Solid leader, aligned text": "ISO Oriented", "Broken leader, aligned text": "ISO Referencing"}.get(
            own, "ASME Referencing" if standard == "ANSI" else "ISO Referencing")
        return
    page = TEXT_PAGES.get(dim.Type, "Linear")
    default = text_default(page, standard)
    want = row(dim.Document, page, "Text position", default)
    if page in ("Linear", "Angle") and want == default:
        pass
    elif want == "Broken leader, horizontal text":
        vo.StandardAndStyle = "ASME Referencing" if standard == "ANSI" else "ISO Referencing"
    elif want == "Solid leader, aligned text":
        vo.StandardAndStyle = "ISO Oriented"
    elif want == "Broken leader, aligned text":
        vo.StandardAndStyle = "ISO Referencing" if standard != "ANSI" else "ASME Inlined"
    if dim.Type == "Diameter" and "RenderingExtent" in vo.PropertiesList and \
            not row(dim.Document, "Diameter", "Display second outside arrow", True):
        vo.RenderingExtent = "Reduced"          # one arrow outside, as SolidWorks with the option off


def apply_table(t, v):
    try:
        if hasattr(t, "TextSize"):
            # look-audit tablefont-1121: Font height is in mm, a table's TextSize in its own units (1/96 in)
            t.TextSize = float(v["tbl_height"]) / (25.4 / 96.0 * float(getattr(t, "Scale", 1.0) or 1.0))
        if hasattr(t, "LineWidth"):
            t.LineWidth = _thick(v["tbl_line"])
        # look-audit AR2: a table's text is in the document font (SolidWorks: Tables > Font, else the annotation font),
        # not TechDraw's osifont; a font picked for the table itself (drawtablecells) stays
        if hasattr(t, "Font"):
            font = v.get("ann_font", "")
            from . import optionspages as OP
            if OP.DOC_META + OP._store_key("Tables", "Font") in dict(getattr(t.Document, "Meta", {}) or {}):
                font = row(t.Document, "Tables", "Font", font)
            if font and t.Font in ("", "osifont", getattr(t, "SWDocFont", "")) and t.Font != font:
                t.Font = font
            if font and t.Font == font and getattr(t, "SWDocFont", None) != font:
                if "SWDocFont" not in t.PropertiesList:
                    t.addProperty("App::PropertyString", "SWDocFont", "FreeCAD", "The document font the table follows")
                    t.setEditorMode("SWDocFont", 2)
                t.SWDocFont = font
    except Exception as _fw_err:
        _fw_log("drawdocprops.py:606", _fw_err)


def apply_annotation(sym, v):
    """An annotation (note, datum, GTol, balloon... a FreeWorks SVG symbol) on the document's style: the document
    font (where it has none of its own) and, for a datum on the document's style, its frame and leader."""
    from . import drawannot as DA
    if getattr(sym, "SWAnnotation", "") == "DatumFeature" and getattr(sym, "SWDatumDoc", False):
        DA.restyle_datum(sym, v["datum_frame"], v["datum_leader"])
    text = sym.Symbol or ""
    font = v.get("ann_font", "")
    kind = getattr(sym, "SWAnnotation", "")
    if kind in ("Note", "DatumFeature"):
        from . import optionspages as OP
        # These annotations use their explicit page font only when no custom font is already in the SVG.
        page = "Notes" if kind == "Note" else "Datums"
        if OP.DOC_META + OP._store_key(page, "Font") in dict(getattr(sym.Document, "Meta", {}) or {}):
            font = row(sym.Document, page, "Font", font)
    new = DA.with_font(text, font)
    if new != text:
        sym.Symbol = new


def apply_all(doc):
    """OK in Document Properties: the drawing takes the values."""
    v = dict(defaults(), **stored(doc))
    flats, tables = [], []
    for o in doc.Objects:
        try:
            if o.TypeId == "TechDraw::DrawPage":
                apply_page(o, v)
            elif o.isDerivedFrom("TechDraw::DrawViewPart"):
                apply_view(o, v)
                if getattr(o, "SWFlatPattern", False):
                    flats.append(o)
            elif o.TypeId == "TechDraw::DrawViewDimension":
                apply_dimension(o, v)
            elif o.TypeId == "TechDraw::DrawViewSpreadsheet":
                apply_table(o, v)
                tables.append(o)
            elif o.TypeId == "TechDraw::DrawViewSymbol" and getattr(o, "SWAnnotation", ""):
                apply_annotation(o, v)
                from . import symbolbox
                whole = symbolbox.whole(o.Symbol)       # (one of an older FreeWorks: as large as the new ones beside it)
                if whole != o.Symbol:
                    o.Symbol = whole
            elif o.TypeId in NOTE_TYPES:
                apply_note_look(o, v)
            elif LINE_FONT_MORE and o.TypeId == "TechDraw::DrawGeomHatch":
                hatch_weight(o, v)
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: Document Properties %s: %s\n" % (o.Name, error))
    for o in tables:
        try:
            from . import drawtables
            drawtables.follow_zeroes(o)
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: Document Properties %s: %s\n" % (o.Name, error))
    if LABELS_FOLLOW:
        relabel_views([o for o in doc.Objects if o.isDerivedFrom("TechDraw::DrawViewPart")], v)
    for o in flats:                     # Sheet Metal: bend note style, grain direction, bounding box
        try:
            from . import drawtables
            drawtables.flat_pattern_extras(o, v)
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: flat pattern display %s: %s\n" % (o.Name, error))
    try:
        from . import drawdimtools
        drawdimtools.restyle(doc)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Document Properties, dimensions: %s\n" % error)
    sync(doc)
    doc.recompute()


_SYNCED = [None]


def sync(doc):
    """The module defaults that follow the drawing in front (annotation text height, centerline extension)."""
    from . import drawannot as DA
    v = dict(defaults(), **stored(doc)) if doc is not None else defaults()
    DA.TEXT_SIZE = float(v["ann_height"]) if doc is not None and stored(doc) else 3.5
    DA.CENTERLINE_OVER[0] = float(v["cl_over"]) if doc is not None and stored(doc) else 2.0
    try:
        apply_line_styles(doc)
        if doc is not None and stored(doc):
            follow_tolerance_scale(doc, v)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: line styles: %s\n" % error)
    _SYNCED[0] = (doc.Name if doc is not None else None, json.dumps(stored(doc), sort_keys=True))


def sync_active():
    try:
        page = D.active_page() if D.in_drawing() else None
        doc = page.Document if page is not None else None
        key = (doc.Name if doc is not None else None, json.dumps(stored(doc), sort_keys=True))
        if key != _SYNCED[0]:
            sync(doc)
    except Exception as _fw_err:
        _fw_log("drawdocprops.py:683", _fw_err)


def _option_rows(panel, title):
    """Document Properties rows (Tools > Options > Document Properties) that set a PM's opening values, where
    they differ from SolidWorks' default: Balloons > Balloon text Upper / Lower; Notes and Linear > Use bent
    leaders (a note's leader Bent or Straight)."""
    out = {}
    doc = getattr(panel, "doc", None)
    try:
        if title in ("Balloon", "Auto Balloon", "Stacked Balloon"):
            up = row(doc, "Balloons", "Upper", "Item Number")
            if up != "Item Number":
                out["SWBalloonText"] = up
            low = row(doc, "Balloons", "Lower", "Quantity")
            if low != "Quantity":
                out["SWBalloonLowerText"] = low
        elif title == "Note":
            bent = None
            try:
                from . import optionspages as OP
                if doc is not None and OP.DOC_META + OP._store_key("Notes", "Use bent leaders") in dict(doc.Meta):
                    bent = row(doc, "Notes", "Use bent leaders", True)   # only when the document sets it
            except Exception:
                bent = None
            anchor = row(doc, "Notes", "Leader anchor", "Closest")
            if anchor in ("Left", "Right"):
                out["SWNoteAttach" + anchor] = True
            if bent is not None:
                out["SWNoteLeaderBent" if bent else "SWNoteLeaderStraight"] = True
    except Exception as _fw_err:
        _fw_log("drawdocprops.py:714", _fw_err)
    return out


NOTE_ALIGNS = ("Left", "Center", "Right")
NOTE_ANCHORS = ("Left", "Closest", "Right")
NOTE_LEADER_LOOKS = ("Straight", "Bent", "Underlined")


class _ColorButton(QtWidgets.QPushButton):
    """A colour row (SolidWorks' colour swatch + Edit...): the swatch shows the colour, a click picks another."""

    def __init__(self, color, text, parent=None):
        super().__init__(parent)
        self.label = text
        self.set_color(color)
        self.clicked.connect(self.pick)

    def set_color(self, color):
        c = QtGui.QColor(color)
        self.color = c.name() if c.isValid() else "#000000"
        pix = QtGui.QPixmap(28, 12)
        pix.fill(QtGui.QColor(self.color))
        self.setIcon(QtGui.QIcon(pix))
        self.setText(tr("Edit..."))
        self.setToolTip("%s: %s" % (self.label, self.color))

    def pick(self):
        c = QtWidgets.QColorDialog.getColor(QtGui.QColor(self.color), self, self.label)
        if c.isValid():
            self.set_color(c.name())


def hex_rgb(text, default=(0.0, 0.0, 0.0)):
    """'#rrggbb' -> (r, g, b) 0..1."""
    try:
        t = str(text).lstrip("#")
        return tuple(int(t[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    except Exception:
        return default


def pm_defaults(panel):
    """A drawing PM opens with the document's defaults for it (by its widgets' names)."""
    vals = stored(panel.doc) or {}
    title = getattr(panel, "TITLE", "")
    mine = {k.split(":", 2)[2]: v for k, v in vals.items() if k.startswith("pm:%s:" % title)}
    mine.update(_option_rows(panel, title))
    if title in ("Balloon", "Auto Balloon", "Stacked Balloon"):
        from . import optionspages as OP
        for text, default in (("Style", "Circular"), ("Size", "2 Characters")):
            key = ("SWStack" if title == "Stacked Balloon" else "SWBalloon") + text
            if key in mine:
                continue
            stored_as = ("Stacked " + text) if title == "Stacked Balloon" else text
            if OP.DOC_META + OP._store_key("Balloons", stored_as) in dict(getattr(panel.doc, "Meta", {}) or {}):
                mine[key] = row(panel.doc, "Balloons", stored_as, default)
    if title == "Datum Feature" and getattr(panel, "doc_style", None) is not None:
        from . import optionspages as OP
        frame = vals.get("datum_frame", "Square")
        if "datum_frame" not in vals and OP.DOC_META + OP._store_key("Datums", "Frame style") in dict(getattr(panel.doc, "Meta", {}) or {}):
            frame = row(panel.doc, "Datums", "Frame style", frame, "datum_frame")
        mine.update({"SWDatumFrame": frame,
                     "SWDatumLeaderStyle": vals.get("datum_leader", "Filled triangle")})
    if title == "Note" and vals.get("upper_notes"):
        mine["SWNoteUpper"] = True
    if title == "Note":                  # SolidWorks' Annotations > Notes: alignment, leader anchor and display
        if vals.get("note_align") in NOTE_ALIGNS:
            mine["SWNoteAlign" + vals["note_align"]] = True
        if vals.get("note_anchor") in NOTE_ANCHORS:
            mine["SWNoteAttach" + {"Closest": "Nearest"}.get(vals["note_anchor"], vals["note_anchor"])] = True
        from . import optionspages as OP
        for text, key, default in (("Style", "SWNoteBorder", "None"), ("Size", "SWNoteBorderSize", "Tight Fit")):
            if key in mine:
                continue
            if OP.DOC_META + OP._store_key("Notes", text) in dict(getattr(panel.doc, "Meta", {}) or {}):
                mine[key] = row(panel.doc, "Notes", text, default)
        leader = vals.get("note_leader")
        if "note_leader" not in vals and panel.doc is not None:
            from . import optionspages as OP
            # An explicitly set document row supplies the PM default; leave unset drawing defaults alone.
            if OP.DOC_META + OP._store_key("Notes", "Leader style") in dict(getattr(panel.doc, "Meta", {}) or {}):
                leader = row(panel.doc, "Notes", "Leader style", "Straight")
        if leader in NOTE_LEADER_LOOKS:
            mine["SWNoteLeader" + leader] = True
    if title == "Revision Table":        # SolidWorks' Tables > Revision: the PM's radio and shape buttons
        if vals.get("rev_shape") in REV_SHAPES:
            mine["SWRevShape" + vals["rev_shape"]] = True
        if vals.get("rev_control") in REV_CONTROL:
            mine["SWRevNumeric" if vals["rev_control"] == REV_CONTROL[1] else "SWRevAlpha"] = True
        if vals.get("rev_multi") in REV_MULTI:
            mine["SWRevMulti" + vals["rev_multi"].replace(" ", "")] = True
    if not mine:
        return
    for w in panel.form.findChildren(QtWidgets.QWidget):
        n = w.objectName()
        if n not in mine:
            continue
        val = mine[n]
        try:
            if isinstance(w, QtWidgets.QComboBox):
                w.setCurrentText(str(val))
            elif isinstance(w, (QtWidgets.QSpinBox, QtWidgets.QDoubleSpinBox)):
                w.setValue(float(val))
            elif isinstance(w, QtWidgets.QAbstractButton) and w.isCheckable():
                w.setChecked(bool(val))
        except Exception as _fw_err:
            _fw_log("drawdocprops.py:821", _fw_err)


# --------------------------------------------------------------------------- new objects
LABEL_OF = {"TechDraw::DrawViewSection": ("lbl_section", "lbl_section_scale"),
            "TechDraw::DrawComplexSection": ("lbl_section", "lbl_section_scale"),
            "TechDraw::DrawViewDetail": ("lbl_detail", "lbl_detail_scale")}


def _scale_text(view):
    """A view label's scale as SolidWorks writes it under a view: 1 : 2 (spaces round the colon)."""
    try:
        return D.scale_text(float(view.Scale)).replace(":", " : ")
    except Exception:
        return "%g" % float(view.Scale)


DRIVEN_GREY = (0.5, 0.5, 0.5)


def driven_color():
    """Options > Colors > Dimensions, Non Imported (Driven): the colour of dimensions added in the drawing (the
    model's own, brought in by Model Items, stay black)."""
    try:
        u = App.ParamGet("User parameter:BaseApp/Preferences/View").GetUnsigned("NonDrivingConstrDimColor", 0)
        try:
            # look-audit dimgrey-1121: the sheet stays white in every theme, so Dark's grey lifted for the dark
            # 3D view is drawn as SolidWorks' grey on paper (the Light value)
            from . import style as _style
            if u and u == dict(_style.DARK_SKETCH_COLORS).get("NonDrivingConstrDimColor"):
                u = dict(_style.SKETCH_COLORS).get("NonDrivingConstrDimColor", u)
        except Exception as _fw_err:
            _fw_log("drawdocprops.py:dimgrey", _fw_err)
        if u:
            return ((u >> 24) & 255) / 255.0, ((u >> 16) & 255) / 255.0, ((u >> 8) & 255) / 255.0
    except Exception as _fw_err:
        _fw_log("drawdocprops.py:849", _fw_err)
    return DRIVEN_GREY


def paint_driven(dim):
    """SolidWorks shows dimensions added in a drawing grey and the model's dimensions (Model Items) black."""
    vo = getattr(dim, "ViewObject", None)
    if vo is None or "Color" not in vo.PropertiesList:
        return
    props = dim.PropertiesList
    if "SWModelItem" in props or "SWDangleColor" in props or "SWOverColor" in props or "SWDrivenPainted" in props:
        return
    if max(tuple(vo.Color)[:3]) > 0.2:
        return                      # a colour of the user's own (the default is black, or near black by theme)
    try:
        dim.addProperty("App::PropertyBool", "SWDrivenPainted", "FreeCAD", "drawn in the driven color")
        dim.setPropertyStatus("SWDrivenPainted", "Hidden")
        dim.SWDrivenPainted = True
        vo.Color = driven_color()
    except Exception as _fw_err:
        _fw_log("drawdocprops.py:869", _fw_err)


def _orthographic(view):
    """True for a view looking straight along a model axis (Front, Top, Right... and their projections)."""
    try:
        d = view.Direction
        return max(abs(d.x), abs(d.y), abs(d.z)) > 1 - 1e-6
    except Exception:
        return False


def _label_plain(view, v):
    """SolidWorks' View Labels > Orthographic / Other: off by default; on, the view is labelled VIEW A (its
    own letter from the sheet's Next view label), with SCALE under it when asked."""
    kind = "ortho" if _orthographic(view) else "other"
    if getattr(view, "SWFlatPattern", False) or not v.get("lbl_%s_on" % kind, False):
        return
    page = next((o for o in view.InList if o.TypeId == "TechDraw::DrawPage"), None)
    if page is None:
        grp = next((o for o in view.InList if o.TypeId == "TechDraw::DrawProjGroup"), None)
        page = next((o for o in (grp.InList if grp else []) if o.TypeId == "TechDraw::DrawPage"), None)
    letter = getattr(view, "SWViewLetter", "")
    if not letter and page is not None:
        from . import drawviews as DV
        letter = DV.take_label(page)
        view.addProperty("App::PropertyString", "SWViewLetter", "FreeCAD", "its View Labels letter")
        view.setPropertyStatus("SWViewLetter", ["Hidden"])
        view.SWViewLetter = letter
    text = ("%s %s" % (v.get("lbl_" + kind, "VIEW"), letter)).strip()
    if v.get("lbl_%s_scale" % kind, False):
        text += "\nSCALE %s" % _scale_text(view)
    _caption(view, text, v)


def label_view(view, v):
    """Views: the label under a new section or detail view (SECTION A-A, SCALE 1:2)."""
    keys = LABEL_OF.get("TechDraw::DrawViewSection" if _is_section(view) else view.TypeId)
    if getattr(view, "SWAuxiliary", ""):
        if v["lbl_on"]:
            _caption(view, "%s %s" % (v["lbl_aux"], view.SWAuxiliary), v)
        return
    if keys is None and view.TypeId in ("TechDraw::DrawViewPart", "TechDraw::DrawProjGroupItem") and v["lbl_on"]:
        _label_plain(view, v)
        return
    if keys is None or not v["lbl_on"]:
        if keys is not None and getattr(view, "TypeId", "") == "TechDraw::DrawViewDetail":
            try:
                if caption_blank(view) and native_caption(str(getattr(view, "Caption", "") or "")):
                    view.Caption = ""   # labels off: no 26.3 caption either
            except NameError:
                pass                    # tests may load this function alone
        return
    name = v[keys[0]]
    letter = getattr(view, "SectionSymbol", "") or getattr(view, "Reference", "") or ""
    text = "%s %s" % (name, ("%s-%s" % (letter, letter)) if _is_section(view) and letter else letter)
    if v[keys[1]] and not _section_at_parent_scale(view):
        text += "\nSCALE %s" % _scale_text(view)
    _caption(view, text.strip(), v)


# SolidWorks' view labels stay tied to the view: SCALE follows a new view scale (and a section's scale shows or
# hides as it parts from or meets its parent's), and new Document Properties > Views names and Scale settings
# reach the labels already on the sheet. A label typed over by hand is left alone. Off: a label is
# written once, when the view is made.
LABELS_FOLLOW = True


# SolidWorks 2021+ Document Properties > Views label layout: the scale's delimiter (1:2, 1 : 2, 1/2, 1=2), the
# name and scale stacked or on one line, and the label above the view instead of under it (a label note of its own
# that keeps its place above the view as the view moves or changes size). Off: no Label layout rows,
# labels as before.
LABEL_LAYOUT = True
LABEL_DELIMITERS = ("X : X", "X:X", "X/X", "X=X")
LABEL_STACKING = ("Stacked", "Single line")
LABEL_GAP = 4.0          # mm between the view and a label above it


def _is_section(view):
    """A section view, a half or a removed section too (those are drawn from a shape that the drawing makes)."""
    return "Section" in getattr(view, "TypeId", "") or hasattr(view, "SWCutOn")


def layout_kind(view):
    """The Views page whose Label layout a view's label takes: section, detail, aux, ortho or other."""
    tid = getattr(view, "TypeId", "")
    if _is_section(view):
        return "section"
    if "Detail" in tid:
        return "detail"
    if getattr(view, "SWAuxiliary", ""):
        return "aux"
    return "ortho" if _orthographic(view) else "other"


def layout_of(view, v):
    """{delim, stack, above} of the view's type (the common lbl_delim / lbl_stack / lbl_above, if a drawing has
    them, are the fallback)."""
    v = v or {}
    k = layout_kind(view)
    return {"lbl_delim": v.get("lbl_%s_delim" % k, v.get("lbl_delim", "X : X")),
            "lbl_stack": v.get("lbl_%s_stack" % k, v.get("lbl_stack", "Stacked")),
            "lbl_above": v.get("lbl_%s_above" % k, v.get("lbl_above", False))}


def layout_text(text, v):
    """The label text in the Label layout settings: the SCALE line's delimiter, stacked or on one line."""
    delim = (v or {}).get("lbl_delim", "X : X")
    sep = {"X:X": ":", "X/X": "/", "X=X": "="}.get(delim)
    lines = text.split("\n")
    if sep:
        lines = [re.sub(r"^(SCALE\s+[\d.]+)\s*:\s*([\d.]+)$", r"\1%s\2" % sep, ln) if ln.upper().startswith("SCALE")
                 else ln for ln in lines]
    if (v or {}).get("lbl_stack", "Stacked") == "Single line":
        return "  ".join(ln for ln in lines if ln)
    return "\n".join(lines)


def _page_of(view):
    for o in getattr(view, "InList", ()):
        if o.TypeId == "TechDraw::DrawPage":
            return o
        if o.TypeId == "TechDraw::DrawProjGroup":
            return next((p for p in o.InList if p.TypeId == "TechDraw::DrawPage"), None)
    return None


def above_note(view):
    """The label note a view shows above it (Display label above view), else None."""
    try:
        for o in view.Document.Objects:
            if getattr(o, "SWViewLabelAbove", "") == view.Name:
                return o
    except Exception as _fw_err:
        _fw_log("drawdocprops.py:above note", _fw_err)
    return None


def shown_label(view):
    note = above_note(view)
    return str(getattr(note, "SWNoteText", "") or "") if note is not None else str(getattr(view, "Caption", "") or "")


def _above_at(view, text):
    from . import drawviews as DV, drawannot as DA
    x0, y0, x1, y1 = DV.view_box(view, fresh=True)
    n = len(text.split("\n"))
    return (x0 + x1) / 2.0, y1 + LABEL_GAP + n * DA.TEXT_SIZE * 0.75


def place_above(view, text):
    """The view's label as a note centred above it: made, or drawn again in place with the new text."""
    from . import drawannot as DA
    page = _page_of(view)
    if page is None:
        return None
    at = _above_at(view, text)
    body, reach = DA.note_svg(text, at, align="Center", doc=page.Document)
    note = above_note(view)
    if note is None:
        note = DA.svg_symbol(page, "Note", body, reach, at, "%s label" % view.Label, "Note")
        for name, val in (("SWViewLabelOf", view.Name), ("SWViewLabelAbove", view.Name), ("SWNoteText", text)):
            if name not in note.PropertiesList:
                note.addProperty("App::PropertyString", name, "FreeCAD", "the view label above the view")
            setattr(note, name, val)
        return note
    font = DA.doc_font(page.Document)
    note.Symbol = DA.symbol_svg(DA.with_font(body, font) if font else body, reach)
    note.X, note.Y = at
    note.SWNoteText = text
    return note


def follow_above(view):
    """A view moved or changed size: its label above it keeps its place."""
    note = above_note(view)
    if note is None:
        return False
    at = _above_at(view, str(getattr(note, "SWNoteText", "") or ""))
    if abs(float(note.X) - at[0]) > 1e-6 or abs(float(note.Y) - at[1]) > 1e-6:
        note.X, note.Y = at
        return True
    return False


def _caption(view, text, v=None):
    if LABEL_LAYOUT:
        if v is None:
            v = dict(defaults(), **stored(view.Document))
        lay = layout_of(view, v)
        text = layout_text(text, lay)
        if lay["lbl_above"]:
            view.Caption = ""
            place_above(view, text)
        else:
            note = above_note(view)
            if note is not None:
                view.Document.removeObject(note.Name)      # back under the view
            view.Caption = text
    else:
        view.Caption = text
    if getattr(view, "TypeId", "") == "TechDraw::DrawViewDetail":
        try:
            _remember_detail(view, text)        # 26.3 Detail captions (below); tests may load _caption alone
        except Exception:
            pass
    if not LABELS_FOLLOW:
        return
    try:
        if "SWLabelAuto" not in view.PropertiesList:
            view.addProperty("App::PropertyString", "SWLabelAuto", "FreeCAD",
                             "the view label as Document Properties wrote it (it follows them while unedited)")
            view.setPropertyStatus("SWLabelAuto", ["Hidden"])
        view.SWLabelAuto = text
    except Exception as _fw_err:
        _fw_log("drawdocprops.py:label auto", _fw_err)


def _follow_later(dname, name):
    """Once the view is drawn in its new place, turn or scale."""
    def follow():
        try:
            view = App.getDocument(dname).getObject(name)
            if view is not None:
                follow_above(view)
        except Exception as _fw_err:
            _fw_log("drawdocprops.py:follow above", _fw_err)
    from . import drawready
    drawready.when_drawn(follow)


def _follow_step(doc, changed):
    """What follows a change of a view, in the Undo step that changes it (userstep): its label's scale and letter, the
    label above it, and the layers and line fonts of new annotations, center marks and thread lines."""
    from . import userstep
    for what in ("label", "reference", "current", "layer", "font", "above", "gone"):
        for name in [n for w, n in changed if w == what]:
            view = doc.getObject(name)
            if what == "gone":
                _drop_above_later(doc.Name, name)
            elif view is None:
                continue
            elif what == "label":
                relabel_views([view])
            elif what == "reference":
                detail_reference_changed(view)
            elif what == "current":
                _on_current_layer(doc.Name, name)
                if view.TypeId == "TechDraw::DrawViewSpreadsheet" and "Touched" in view.State:
                    view.recompute()            # a table is drawn with its layer's color then
            elif what == "layer":
                layer_lines(view)
            elif what == "font":
                _line_font_later(doc.Name, name)
            elif above_note(view) is not None:
                follow_above(view)          # and again when its lines are drawn (_follow_later): kept for Undo
                userstep.keep_together(above_note(view), ("X", "Y"))


_FOLLOW = []


def _in_step(what, view):
    if not _FOLLOW:
        from . import userstep
        _FOLLOW.append(userstep.Follow(_follow_step))
    _FOLLOW[0].add(view.Document, (what, view.Name))


def _drop_above_later(dname, name):
    """A view deleted: its label above it goes too."""
    try:
        doc = App.getDocument(dname)
        for o in list(doc.Objects):
            if getattr(o, "SWViewLabelAbove", "") == name and doc.getObject(name) is None:
                doc.removeObject(o.Name)
    except Exception as _fw_err:
        _fw_log("drawdocprops.py:drop above", _fw_err)


# FreeCAD 26.3: a Detail view writes its own Caption the first time its Reference changes ("DETAIL <REF>", and
# "SCALE <SCALE>" with the scale relative to the sheet, not the view's own scale as SolidWorks shows it), and can
# add a second SCALE line on a later change. The SolidWorks label is kept: what was written is remembered on the
# Detail view (SWDetailLabel), a caption that is only 26.3's text counts as empty for the default label, and after
# a Reference change (the Detail View page's letter box) a label that is still ours is written again with the new
# letter (also on 1.1.4, where the old letter stayed). A caption typed over by hand is left alone.
DETAIL_GUARD = "DetailCaptionGuard"             # Mod/FreeWorks, default on
DETAIL_MEMO = "SWDetailLabel"
NATIVE_TAGS = ("<REF>", "<SCALE>")


def detail_guard_on():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(DETAIL_GUARD, True)
    except Exception:
        return False


def native_caption(text):
    """A caption FreeCAD 26.3 wrote by itself (its tags are in it)."""
    return any(t in (text or "") for t in NATIVE_TAGS)


def caption_blank(view):
    """No caption, or only 26.3's own one: a default label still goes on. (A view of an opened SOLIDWORKS drawing has a
    note of the drawing as its label.)"""
    if getattr(view, "SWLabelNote", ""):
        return False
    text = str(getattr(view, "Caption", "") or "")
    if not text.strip():
        return True
    return detail_guard_on() and getattr(view, "TypeId", "") == "TechDraw::DrawViewDetail" and native_caption(text)


def _remember_detail(view, text):
    if getattr(view, "TypeId", "") != "TechDraw::DrawViewDetail" or not detail_guard_on():
        return
    try:
        if DETAIL_MEMO not in view.PropertiesList:
            view.addProperty("App::PropertyString", DETAIL_MEMO, "FreeCAD", "the view label as FreeCAD wrote it")
            view.setPropertyStatus(DETAIL_MEMO, ["Hidden"])
        setattr(view, DETAIL_MEMO, text)
    except Exception as _fw_err:
        _fw_log("drawdocprops.py:detail label memo", _fw_err)


def detail_label_ours(view):
    """The Detail view's caption is the label we wrote (maybe with 26.3's text put in or added), or is empty
    because the label is a note above the view."""
    memo = str(getattr(view, DETAIL_MEMO, "") or "")
    if not memo:
        return False
    text = str(getattr(view, "Caption", "") or "")
    if text == memo or native_caption(text):
        return True
    return not text and above_note(view) is not None


def detail_reference_changed(view, v=None):
    """After a Detail view's Reference changed: its label written again when it is still ours. True when written."""
    if not detail_guard_on() or getattr(view, "TypeId", "") != "TechDraw::DrawViewDetail" \
            or not detail_label_ours(view):
        return False
    if v is None:
        v = dict(defaults(), **stored(view.Document))
    label_view(view, v)
    return True


def _detail_reference_later(dname, name):
    try:
        view = App.getDocument(dname).getObject(name)
        if view is not None:
            detail_reference_changed(view)
    except Exception as _fw_err:
        _fw_log("drawdocprops.py:detail reference", _fw_err)


def relabel(view, v=None):
    """The view's label written again from Document Properties and its scale, when it is still the one they
    wrote (Caption == SWLabelAuto). True when it changed."""
    if not LABELS_FOLLOW:
        return False
    auto = str(getattr(view, "SWLabelAuto", "") or "")
    shown = shown_label(view) if LABEL_LAYOUT else str(getattr(view, "Caption", "") or "")
    if not auto or shown != auto:
        return False
    if v is None:
        v = dict(defaults(), **stored(view.Document))
    was = (str(getattr(view, "Caption", "") or ""), above_note(view) is not None) if LABEL_LAYOUT else None
    label_view(view, v)
    now = shown_label(view) if LABEL_LAYOUT else view.Caption
    if now == auto and (was is None or was == (str(view.Caption or ""), above_note(view) is not None)):
        return False
    view.SWLabelAuto = now
    return True


def relabel_views(views, v=None):
    """relabel each view, and the sections drawn from it (a section shows SCALE only off its parent's scale)."""
    done = []
    for view in views:
        kids = [o for o in getattr(view, "InList", ()) if getattr(o, "BaseView", None) is view]
        for o in [view] + kids:
            if o not in done:
                done.append(o)
                try:
                    relabel(o, v)
                except Exception as _fw_err:
                    _fw_log("drawdocprops.py:relabel", _fw_err)
    return done


def _relabel_later(dname, name):
    try:
        view = App.getDocument(dname).getObject(name)
    except Exception:
        return
    if view is not None:
        relabel_views([view])


def _section_at_parent_scale(view):
    """SolidWorks labels a section at its parent's scale "SECTION A-A" alone; the scale shows when it differs."""
    if not _is_section(view):
        return False
    base = getattr(view, "BaseView", None) or view.Document.getObject(getattr(view, "SWCutOn", "") or "")
    try:
        from . import drawviews as DV
        return base is not None and abs(DV.view_scale(view) - DV.view_scale(base)) < 1e-9
    except Exception as _fw_err:
        _fw_log("drawdocprops.py:section scale", _fw_err)
        return False


SAVING_MS = 200


def _later(doc, ms, call, name, *args):
    """call(doc's name, name, *args) in ms, on this document only: another one can be open under its name by then.
    While its file is being written the call waits: the save would report what it adds as an edit."""
    dname = doc.Name

    def run():
        if App.listDocuments().get(dname) is not doc:
            for rows in (_RESTORED, _NOT_YET_SOURCE):
                rows.discard((dname, name, id(doc)))
            return
        saveas = sys.modules.get(__package__ + ".saveas")
        if saveas is not None and saveas.writing(doc):
            QtCore.QTimer.singleShot(SAVING_MS, run)
            return
        call(dname, name, *args)

    QtCore.QTimer.singleShot(ms, run)


def _plain_label_later(dname, name):
    """A new plain view is labelled once its direction is set (View Labels > Orthographic / Other)."""
    try:
        doc = App.getDocument(dname)
        obj = doc.getObject(name)
        if obj is None or getattr(obj, "SWAuxiliary", ""):
            return
        label_view(obj, dict(defaults(), **stored(doc)))
    except Exception as error:
        App.Console.PrintLog("FreeCAD: view label: %s\n" % error)


class _Observer:
    """New dimensions, tables and views on a drawing with Document Properties set take them."""

    def slotCreatedObject(self, obj):
        try:
            doc = obj.Document
        except Exception:
            return
        tid = obj.TypeId
        if getattr(doc, "Restoring", False):
            return      # extapps/69: read from the file, not new: it keeps its own settings, layer and labels
        if tid in ("TechDraw::DrawViewDimension", "TechDraw::DrawViewBalloon") or \
                (LAYER_PER_TYPE and tid in ("TechDraw::DrawViewSymbol", "TechDraw::DrawViewSpreadsheet")):
            QtCore.QTimer.singleShot(0, lambda n=obj.Name, dn=doc.Name: _on_current_layer(dn, n))
            _in_step("current", obj)
        if tid in NOTE_TYPES and stored(doc):          # notelook r1: a new note, balloon or leader
            QtCore.QTimer.singleShot(0, lambda n=obj.Name, dn=doc.Name: _note_look_later(dn, n))
        if LINE_FONT_MORE and tid == "TechDraw::DrawGeomHatch" and stored(doc):     # a new area hatch
            QtCore.QTimer.singleShot(0, lambda n=obj.Name, dn=doc.Name: _line_font_later(dn, n))
        if tid not in ("TechDraw::DrawViewDimension", "TechDraw::DrawViewSpreadsheet", "TechDraw::DrawViewPart",
                       "TechDraw::DrawProjGroupItem", "TechDraw::DrawViewSection", "TechDraw::DrawComplexSection",
                       "TechDraw::DrawViewDetail"):
            return
        name, dname = obj.Name, doc.Name
        if getattr(doc, "Restoring", False) and tid in ("TechDraw::DrawViewPart", "TechDraw::DrawProjGroupItem"):
            _RESTORED.add((dname, name, id(doc)))     # a view read from a file: nothing is auto inserted into it again
        elif tid in ("TechDraw::DrawViewPart", "TechDraw::DrawProjGroupItem") and doc.Transacting:
            return                                    # Undo or Redo gives a view back with its lines
        elif tid in ("TechDraw::DrawViewPart", "TechDraw::DrawProjGroupItem") and not _from_solidworks(doc):
            _NOT_YET_SOURCE.add((dname, name, id(doc)))  # if the document turns out to be a SOLIDWORKS drawing being opened
        if not stored(doc):
            if tid == "TechDraw::DrawViewDimension":
                _later(doc, 0, _broken_later, name, 0)
            elif tid in LABEL_OF:
                # a drawing whose Document Properties were never set still labels a new section or detail
                # view (SECTION A-A) as SolidWorks' default Display labels under new views does
                _later(doc, 0, _default_label, name, 0)
            elif tid in ("TechDraw::DrawViewPart", "TechDraw::DrawProjGroupItem"):
                # SolidWorks' default Detailing > Auto insert on view creation (Center marks-holes -part)
                _later(doc, 300, _auto_insert, name, 0)
            return
        _later(doc, 0, _created, name, 0)


    def slotChangedObject(self, obj, prop):
        if LINE_FONT_MORE and prop == THREAD_LINES:       # new cosmetic thread lines take Line Font's thickness
            try:
                if not getattr(obj.Document, "Restoring", False) and stored(obj.Document):
                    dname, name = obj.Document.Name, obj.Name
                    QtCore.QTimer.singleShot(0, lambda: _line_font_later(dname, name))
                    _in_step("font", obj)
            except Exception as _fw_err:
                _fw_log("drawdocprops.py:thread lines hook", _fw_err)
        if LAYER_PER_TYPE and prop in LAYER_LINES:
            try:
                if not getattr(obj.Document, "Restoring", False):
                    dname, name = obj.Document.Name, obj.Name
                    QtCore.QTimer.singleShot(0, lambda: _layer_lines_later(dname, name))
                    _in_step("layer", obj)
            except Exception as _fw_err:
                _fw_log("drawdocprops.py:layer lines hook", _fw_err)
        if prop == "Reference" and getattr(obj, "TypeId", "") == "TechDraw::DrawViewDetail":
            try:
                if not getattr(obj.Document, "Restoring", False) and detail_guard_on():
                    dname, name = obj.Document.Name, obj.Name
                    QtCore.QTimer.singleShot(0, lambda: _detail_reference_later(dname, name))
                    _in_step("reference", obj)
            except Exception as _fw_err:
                _fw_log("drawdocprops.py:detail reference hook", _fw_err)
        if not (LABELS_FOLLOW or LABEL_LAYOUT) or prop not in ("Scale", "X", "Y", "Rotation"):
            return
        try:
            if not obj.isDerivedFrom("TechDraw::DrawViewPart") or getattr(getattr(obj, "Document", None),
                                                                          "Restoring", False):
                return
            dname, name = obj.Document.Name, obj.Name
        except Exception:
            return
        if LABELS_FOLLOW and prop == "Scale":
            QtCore.QTimer.singleShot(0, lambda: _relabel_later(dname, name))
            _in_step("label", obj)
        if LABEL_LAYOUT:
            QtCore.QTimer.singleShot(50, lambda: _follow_later(dname, name))
            _in_step("above", obj)

    def slotDeletedObject(self, obj):
        if LABEL_LAYOUT:
            try:
                if obj.isDerivedFrom("TechDraw::DrawViewPart"):
                    dname, name = obj.Document.Name, obj.Name
                    QtCore.QTimer.singleShot(0, lambda: _drop_above_later(dname, name))
                    _in_step("gone", obj)
            except Exception as _fw_err:
                _fw_log("drawdocprops.py:deleted view", _fw_err)
        try:
            if obj.TypeId != "TechDraw::DrawViewDimension" or not prop(obj.Document, "dim_reduce"):
                return
            info = _stack_info(obj)
        except Exception:
            return
        if info:
            QtCore.QTimer.singleShot(0, lambda: reduce_spacing(*info))

    def slotFinishRestoreDocument(self, doc):     # FreeCAD 1.1 never sends it: restorehook (start) does this
        pass

    def slotStartSaveDocument(self, doc, path):
        try:
            store_pictures(doc)
        except Exception as _fw_err:
            _fw_log("drawdocprops.py:store pictures", _fw_err)


def _restored(doc):
    try:
        name = doc.Name
    except Exception:
        return
    from .restorehook import later_in_document
    later_in_document(doc, 0, hold_on_open)
    later_in_document(doc, 500, _remake_pictures)
    later_in_document(doc, 900, warn_missing_models)
    later_in_document(doc, 400, _hatch_files)


def _hatch_files(name):
    """Sections saved with an ANSI hatch FreeCAD's own pattern file lacks: drawn with it (drawviews.ANSI_PAT)."""
    try:
        from . import drawviews
        drawviews.fix_hatch_files(name)
    except Exception as _fw_err:
        _fw_log("drawdocprops.py:hatch files", _fw_err)


def missing_models(doc):
    """[(view, model file)] for the drawing's views whose model file cannot be found."""
    import os
    if doc is None or not doc.FileName:
        return []
    views = [o for o in doc.Objects if o.isDerivedFrom("TechDraw::DrawViewPart") and
             o.TypeId not in ("TechDraw::DrawViewSection", "TechDraw::DrawViewDetail", "TechDraw::DrawComplexSection")]
    if not views:
        return []
    from . import saveas
    links = saveas.drawing_models(doc.FileName)
    here = os.path.dirname(doc.FileName)
    out = []
    for v in views:
        shown = list(getattr(v, "Source", []) or []) + list(getattr(v, "XSource", []) or [])
        files = set()
        for o in [o for o in shown if o.Document is doc] if shown else [v]:     # shapes for the view, or its own links
            files.update(f for prop, f, _name in links.get(o.Name, []) if not getattr(o, prop, None))
        for f in sorted(files):
            full = f if os.path.isabs(f) else os.path.normpath(os.path.join(here, f))
            if not os.path.isfile(full):
                out.append((v, full))
    return out


# Only this synchronous assignment refreshes the saved fallback picture.
# Other callbacks, including edits to the view itself, remain observable.
_picture_write = None


def _writing_picture(view):
    current = _picture_write
    return current is not None and current[0] is view and view.SWLastPicture == current[1]


def _store_picture(view, text):
    global _picture_write
    previous = _picture_write
    _picture_write = (view, text)
    try:
        from . import savenote
        savenote.note(view, "SWLastPicture", text)
    finally:
        _picture_write = previous


def _own_lines(view, edges, k):
    """SVG of the view's center marks and other added lines: they come last among its edges, and TechDraw's SVG has none."""
    n = len(view.CosmeticEdges or []) + len(view.CenterLines or [])
    out = []
    for e in edges[-n:] if n else ():
        points = [p.Point for p in e.Vertexes] if type(e.Curve).__name__.startswith("Line") else e.discretize(36)
        out.append("M %s" % " L ".join("%.6g %.6g" % (p.x * k, p.y * k) for p in points))
    return '<path d="%s" />' % " ".join(out) if out else ""


def store_pictures(doc):
    """Each drawn view's lines kept in the drawing (SWLastPicture) when it is saved, so a drawing whose model is
    gone still shows its views (SolidWorks keeps a missing model's views as last saved). A view with no lines
    (its model already missing) keeps the picture it has."""
    try:
        import TechDraw
    except Exception as _fw_err:
        _fw_log("drawdocprops.py:pictures import", _fw_err)
        return 0
    if doc is None or not any(o.TypeId == "TechDraw::DrawPage" for o in doc.Objects):
        return 0
    n = 0
    for v in doc.Objects:
        try:
            if not v.isDerivedFrom("TechDraw::DrawViewPart") or getattr(v, "SWModelMissing", ""):
                continue
            es = v.getVisibleEdges()
            if not es:
                continue
            svg = TechDraw.viewPartAsSvg(v)
            if "<path" not in svg:
                continue
            k = float(v.Scale)
            svg += _own_lines(v, es, k)
            xa, xb = min(e.BoundBox.XMin for e in es), max(e.BoundBox.XMax for e in es)
            ya, yb = min(e.BoundBox.YMin for e in es), max(e.BoundBox.YMax for e in es)
            m = 5.0
            box = (xa * k - m, -yb * k - m, (xb - xa) * k + 2 * m, (yb - ya) * k + 2 * m)
            text = "%.4f %.4f %.4f %.4f|%s" % (box + (svg,))
            if "SWLastPicture" not in v.PropertiesList:
                v.addProperty("App::PropertyString", "SWLastPicture", "FreeCAD", "the view's lines when last saved")
                v.setEditorMode("SWLastPicture", 2)
            if v.SWLastPicture != text:
                _store_picture(v, text)
            n += 1
        except Exception as _fw_err:
            _fw_log("drawdocprops.py:store picture", _fw_err)
    return n


def _arc_points(p0, rx, ry, turned, large, sweep, p1):
    """Points along an SVG arc from p0 to p1 (its A command), p1 included."""
    import math
    a = math.radians(turned)
    c, s = math.cos(a), math.sin(a)
    dx, dy = (p0[0] - p1[0]) / 2.0, (p0[1] - p1[1]) / 2.0
    x, y = c * dx + s * dy, c * dy - s * dx                 # half the way, along the axes of the ellipse
    if rx < 1e-9 or ry < 1e-9 or math.hypot(dx, dy) < 1e-12:
        return [p1]
    small = math.hypot(x / rx, y / ry)
    if small > 1:                                           # too small to reach both ends: as large as it has to be
        rx, ry = rx * small, ry * small
    k = math.sqrt(max((rx * ry) ** 2 / ((rx * y) ** 2 + (ry * x) ** 2) - 1.0, 0.0)) * (1 if large != sweep else -1)
    mx, my = k * rx * y / ry, -k * ry * x / rx
    t0 = math.atan2((y - my) / ry, (x - mx) / rx)
    turn = (math.atan2((-y - my) / ry, (-x - mx) / rx) - t0) % (2 * math.pi)
    if not sweep and turn > 0:
        turn -= 2 * math.pi
    n = max(8, int(abs(turn) * 24))
    ox, oy = c * mx - s * my + (p0[0] + p1[0]) / 2.0, s * mx + c * my + (p0[1] + p1[1]) / 2.0
    out = []
    for i in range(1, n):
        u, v = rx * math.cos(t0 + turn * i / n), ry * math.sin(t0 + turn * i / n)
        out.append((ox + c * u - s * v, oy + s * u + c * v))
    return out + [p1]


def _svg_path(svg):
    """A QPainterPath of a view's SVG lines (TechDraw's M, L, C, Q and A commands, its whole circles and ellipses)."""
    import re as _re
    path = QtGui.QPainterPath()
    for kind, rest in _re.findall(r"<(circle|ellipse)\b([^>]*)", svg):
        at = {k: float(v) for k, v in _re.findall(r'\b(cx|cy|rx|ry|r)\s*=\s*"([-+0-9.eE]+)"', rest)}
        r = at.get("r", 0.0)
        turned = _re.search(r"rotate\(\s*([-+0-9.eE]+)", rest)
        whole = QtGui.QPainterPath()
        whole.addEllipse(QtCore.QPointF(0, 0), at.get("rx", r), at.get("ry", r))
        path.addPath(QtGui.QTransform().translate(at.get("cx", 0.0), at.get("cy", 0.0)).rotate(
            float(turned.group(1)) if turned else 0.0).map(whole))
    for d in _re.findall(r'd="([^"]*)"', svg):
        toks = _re.findall(r"[MLCQAZmlcqaz]|-?\d*\.?\d+(?:[eE][-+]?\d+)?", d)
        i, cmd, cur = 0, None, QtCore.QPointF(0, 0)

        def num():
            nonlocal i
            v = float(toks[i])
            i += 1
            return v
        while i < len(toks):
            if toks[i].isalpha():
                cmd = toks[i].upper()
                i += 1
                if cmd == "Z":
                    path.closeSubpath()
                continue
            try:
                if cmd == "M":
                    cur = QtCore.QPointF(num(), num())
                    path.moveTo(cur)
                    cmd = "L"
                elif cmd == "L":
                    cur = QtCore.QPointF(num(), num())
                    path.lineTo(cur)
                elif cmd == "C":
                    a, b, cur = QtCore.QPointF(num(), num()), QtCore.QPointF(num(), num()), QtCore.QPointF(num(), num())
                    path.cubicTo(a, b, cur)
                elif cmd == "Q":
                    a, cur = QtCore.QPointF(num(), num()), QtCore.QPointF(num(), num())
                    path.quadTo(a, cur)
                elif cmd == "A":
                    rx, ry, turned, large, sweep, x, y = num(), num(), num(), num(), num(), num(), num()
                    p1 = QtCore.QPointF(x, y)
                    for q in _arc_points((cur.x(), cur.y()), abs(rx), abs(ry), turned, bool(large), bool(sweep), (x, y)):
                        path.lineTo(*q)
                    cur = p1
                else:
                    i += 1
            except (IndexError, ValueError):
                break
    return path


def show_last_pictures(doc):
    """The views that draw nothing (model missing) show their last saved lines on the sheet, until the drawing
    is opened again with its model back. Plain path items (no QObject): the sheet's scene owns them and they go
    with it. Returns how many were shown."""
    if doc is None or not App.GuiUp:
        return 0
    try:
        import TechDrawGui
    except Exception as _fw_err:
        _fw_log("drawdocprops.py:pictures gui", _fw_err)
        return 0
    n = 0
    for v in doc.Objects:
        try:
            pic = str(getattr(v, "SWLastPicture", "") or "")
            if not pic or not v.isDerivedFrom("TechDraw::DrawViewPart") or v.getVisibleEdges():
                continue
            page = next((o for o in v.InList if o.TypeId == "TechDraw::DrawPage"), None)
            if page is None:
                continue
            _head, svg = pic.split("|", 1)
            scene = _tdscene().scene_for_page(page)
            if scene is None:
                continue
            if any(str(it.data(1) or "") == "SWLastPicture:" + v.Name for it in scene.items()):
                continue
            group = next((it for it in scene.items() if it.data(1) == v.Name), None)
            at = group.scenePos() if group is not None else D.to_scene(float(v.X), float(v.Y))
            item = QtWidgets.QGraphicsPathItem(_svg_path(svg))
            pen = QtGui.QPen(QtGui.QColor("#000000"))
            pen.setWidthF(0.35)
            item.setPen(pen)
            item.setScale(10.0)                       # the sheet's scene draws 10 units to the mm
            item.setPos(at)
            item.setToolTip("Last saved view of %s: the model is not found" % v.Label)
            item.setData(1, "SWLastPicture:" + v.Name)
            scene.addItem(item)
            n += 1
        except Exception as _fw_err:
            _fw_log("drawdocprops.py:show picture", _fw_err)
    return n


def models_found(doc):
    """The views whose model is there again lose the mark of the missing one, and the picture shown in its place."""
    if doc is None:
        return
    from . import drawmodeldocs
    for v in doc.Objects:
        if not getattr(v, "SWLastPicture", "") or drawmodeldocs.lost(v):
            continue
        if getattr(v, "SWModelMissing", ""):
            v.SWModelMissing = ""
        if v.Label2.startswith("Model not found"):
            v.Label2 = ""
        page = next((o for o in v.InList if o.TypeId == "TechDraw::DrawPage"), None)
        scene = _tdscene().scene_for_page(page) if page is not None and App.GuiUp else None
        for item in [it for it in (scene.items() if scene is not None else ())
                     if str(it.data(1) or "") == "SWLastPicture:" + v.Name]:
            scene.removeItem(item)


def warn_missing_models(dname):
    """SolidWorks tells you when a drawing's model cannot be found (the views keep their place): the views are
    marked and a box names the file. Put the file back and open the drawing again to see them."""
    try:
        doc = App.getDocument(dname) if dname in App.listDocuments() else None
        gone = missing_models(doc)
        if gone:
            from . import saveas
            saveas._models_near(doc, doc.FileName)       # beside the drawing, before anything is said
            gone = missing_models(doc)
    except Exception as _fw_err:
        _fw_log("drawdocprops.py:missing models", _fw_err)
        return
    try:
        models_found(doc)
    except Exception as _fw_err:
        _fw_log("drawdocprops.py:models found", _fw_err)
    if not gone:
        return
    for v, f in gone:
        try:
            if "SWModelMissing" not in v.PropertiesList:
                v.addProperty("App::PropertyString", "SWModelMissing", "FreeCAD", "the model file this view cannot find")
            v.SWModelMissing = f
            if not str(v.Label2).startswith("Model not found"):
                v.Label2 = "Model not found: %s" % f
        except Exception as _fw_err:
            _fw_log("drawdocprops.py:mark missing", _fw_err)
    try:
        show_last_pictures(doc)
    except Exception as _fw_err:
        _fw_log("drawdocprops.py:last pictures", _fw_err)
    files = sorted(set(f for _v, f in gone))
    text = ("The drawing's model cannot be found:\n\n%s\n\nThe view%s %s as last saved until the file is back in "
            "that folder. Nothing in the drawing is lost: put the file back and open the drawing again."
            % ("\n".join(files), "s" if len(gone) > 1 else "", "show" if len(gone) > 1 else "shows"))
    App.Console.PrintWarning("FreeCAD: %s: model not found: %s\n" % (doc.Label, ", ".join(files)))
    if App.GuiUp:
        box = QtWidgets.QMessageBox(QtWidgets.QMessageBox.Warning, "FreeCAD", text, QtWidgets.QMessageBox.Ok,
                                    Gui.getMainWindow())
        box.setObjectName("SWModelMissingBox")
        box.setModal(False)
        box.show()


def _remake_pictures(dname):
    """A drawing saved with reduced display data: its shaded views' pictures made again."""
    try:
        from . import drawshade
        drawshade.remake_missing(App.getDocument(dname))
    except Exception as error:
        App.Console.PrintLog("FreeCAD: shaded pictures on open: %s\n" % error)


STACKED = {"DistanceX": "Y", "DistanceY": "X", "Distance": None}


def _stack_info(dim):
    """(doc name, view name, type, axis, offset, name) of a linear dimension, for Reduce spacing."""
    refs = dim.References2D or []
    if not refs or dim.Type not in ("DistanceX", "DistanceY"):
        return None
    axis = STACKED[dim.Type]
    return (dim.Document.Name, refs[0][0].Name, dim.Type, axis, float(getattr(dim, axis)), dim.Name)


def reduce_spacing(dname, vname, kind, axis, at, gone):
    """Document Properties > Dimensions > Reduce spacing when dimensions are deleted: the dimensions stacked
    beyond the deleted one (same view, same direction, same side) close up, each taking the place of the one
    before it. Returns the dimensions moved."""
    try:
        doc = App.getDocument(dname)
    except Exception:
        return []
    side = 1 if at >= 0 else -1
    stack = []
    for o in doc.Objects:
        if o.Name == gone or o.TypeId != "TechDraw::DrawViewDimension" or o.Type != kind:
            continue
        refs = o.References2D or []
        if not refs or refs[0][0].Name != vname:
            continue
        off = float(getattr(o, axis))
        if off * side > at * side:
            stack.append((off * side, o))
    stack.sort(key=lambda t: t[0])
    place, moved = at, []
    for off, o in stack:
        if getattr(o, "LockPosition", False):
            break
        old = off * side
        setattr(o, axis, place)
        moved.append(o)
        place = old
    if moved:
        doc.recompute()
    return moved


def auto_update_on_open():
    """System Options > Drawings > Performance > Allow auto-update when opening drawings."""
    return bool(D.system_option("Performance", "Allow auto-update when opening drawings", True))


def hold_on_open(dname):
    """With auto-update off, an opened drawing's sheets keep what was saved until a rebuild (Ctrl+B or Update)."""
    try:
        doc = App.getDocument(dname)
    except Exception:
        return
    if auto_update_on_open():
        return
    from . import cleanopen
    with cleanopen.unchanged(doc):
        for o in doc.Objects:
            if o.TypeId != "TechDraw::DrawPage" or getattr(o, "SWDetailing", False):
                continue
            if "SWHeldOnOpen" not in o.PropertiesList:
                o.addProperty("App::PropertyBool", "SWHeldOnOpen", "FreeCAD", "views wait for a rebuild")
            o.SWHeldOnOpen = True
            o.KeepUpdated = False


def held(doc):
    return [o for o in doc.Objects if o.TypeId == "TechDraw::DrawPage" and getattr(o, "SWHeldOnOpen", False)]


def release(doc):
    """The rebuild that brings held sheets up to date."""
    from . import drawviews
    pages = held(doc)
    for p in pages:
        drawviews.end_hold(p)
        p.SWHeldOnOpen = False
        p.KeepUpdated = True
    if pages:
        for o in doc.Objects:
            if o.isDerivedFrom("TechDraw::DrawView"):
                o.touch()
        doc.recompute()
    return bool(pages)


# --------------------------------------------------------------------------- broken dimensions
def _gaps(view, horizontal):
    """The empty bands of a broken view (view geometry, along x when horizontal else y): where its pieces part."""
    spans = []
    i = 0
    while True:
        try:
            e = view.getEdgeByIndex(i)
        except Exception as _fw_err:
            _fw_log("drawdocprops.py:1095", _fw_err)
            break
        i += 1
        bb = e.BoundBox
        spans.append((bb.XMin, bb.XMax) if horizontal else (bb.YMin, bb.YMax))
    spans.sort()
    out, reach = [], None
    for lo, hi in spans:
        if reach is not None and lo > reach + 0.5:
            out.append((reach, lo))
        reach = hi if reach is None else max(reach, hi)
    return out


def _dim_ends(dim):
    from . import drawannot as DA
    view = dim.References2D[0][0] if dim.References2D else None
    pts = []
    for sub in (dim.References2D[0][1] if dim.References2D else []):
        try:
            if sub.startswith("Vertex"):
                p = view.getVertexByIndex(int(sub[6:])).Point
                pts.append((p.x, p.y))
            elif sub.startswith("Edge"):
                e = view.getEdgeByIndex(int(sub[4:]))
                for v in (e.Vertexes[0], e.Vertexes[-1]):
                    pts.append((v.Point.x, v.Point.y))
        except Exception as _fw_err:
            _fw_log("drawdocprops.py:1112", _fw_err)
    return view, pts


def _broken_later(dname, name, tries):
    try:
        doc = App.getDocument(dname)
        obj = doc.getObject(name)
    except Exception:
        return
    if obj is None:
        return
    if not obj.References2D:
        if tries < 20:
            _later(doc, 100, _broken_later, name, tries + 1)
        return
    paint_driven(obj)
    if any(r[0].TypeId == "TechDraw::DrawBrokenView" for r in obj.References2D):
        doc.recompute()
        broken_marks(doc)


def broken_marks(doc):
    """Show dimensions as broken in break views: a zigzag on each linear dimension line where it crosses a break
    gap of its broken view (kept as sheet symbols SWBrokenDimMark, made again on each call)."""
    from . import drawannot as DA
    from . import drawviews as DV
    for o in [o for o in doc.Objects if getattr(o, "SWAnnotation", "") == "BrokenDimMark"]:
        try:
            doc.removeObject(o.Name)
        except Exception as _fw_err:
            _fw_log("drawdocprops.py:1143", _fw_err)
    made = []
    for dim in [o for o in doc.Objects if o.TypeId == "TechDraw::DrawViewDimension"]:
        if dim.Type not in ("DistanceX", "DistanceY", "Distance"):
            continue
        view, pts = _dim_ends(dim)
        if view is None or view.TypeId != "TechDraw::DrawBrokenView" or len(pts) < 2:
            continue
        page = next((p for p in view.InList if p.TypeId == "TechDraw::DrawPage"), None)
        if page is None or not row(doc, "Dimensions", "Show dimensions as broken in break views", True,
                                   "dim_broken"):
            continue
        horizontal = dim.Type == "DistanceX" or (dim.Type == "Distance" and abs(pts[1][0] - pts[0][0]) >=
                                                 abs(pts[1][1] - pts[0][1]))
        a, b = sorted((pts[0][0], pts[-1][0]) if horizontal else (pts[0][1], pts[-1][1]))
        k = DV.view_scale(view)
        x0, y0 = D.view_position(view)
        for lo, hi in _gaps(view, horizontal):
            if not (a < lo and hi < b):
                continue
            c = (lo + hi) / 2.0
            at = (x0 + c * k, y0 + float(dim.Y)) if horizontal else (x0 + float(dim.X), y0 + c * k)
            body = ('<polyline points="-2,0 -0.8,0 -0.3,-1.5 0.3,1.5 0.8,0 2,0" fill="none" stroke="#000" '
                    'stroke-width="0.25"%s/>' % ("" if horizontal else ' transform="rotate(90)"'))
            m = DA.svg_symbol(page, "BrokenDimMark", '<rect x="-1.2" y="-2" width="2.4" height="4" fill="#fff"/>' + body,
                              2.5, at, "Broken dimension %s" % dim.Label, "BrokenDimMark")
            made.append(m)
    return made


def _on_current_layer(dname, name):
    """SolidWorks puts a new dimension or balloon on the current layer (a PM that picks a layer wins later)."""
    try:
        doc = App.getDocument(dname)
        obj = doc.getObject(name)
        if obj is None:
            return
        cur = P.current_layer(doc)
        if LAYER_PER_TYPE:
            if type_layer_key(obj) is None and obj.TypeId not in ("TechDraw::DrawViewDimension",
                                                                   "TechDraw::DrawViewBalloon"):
                return                          # not an annotation type with a Layer setting
            cur = type_layer(doc, obj) or cur   # its type's layer, else the current one
        if getattr(obj, "SWLayer", "") or cur == P.NONE_LAYER or P.layer(doc, cur) is None:
            return
        P.apply_layer(obj, cur)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: current layer: %s\n" % error)


def _default_label(dname, name, tries):
    try:
        doc = App.getDocument(dname)
        obj = doc.getObject(name)
    except Exception:
        return
    if obj is None or stored(doc):
        return                          # set meanwhile: _created labels it from the stored values
    if not (getattr(obj, "SectionSymbol", "") or getattr(obj, "Reference", "")):
        if tries < 20:
            _later(doc, 150, _default_label, name, tries + 1)
        return
    try:
        try:
            blank = caption_blank(obj)
        except NameError:               # tests may load this function alone
            blank = not str(getattr(obj, "Caption", "") or "").strip()
        if blank:
            label_view(obj, defaults())
    except Exception as error:
        _fw_log("drawdocprops.py:default_label", error)


def _created(dname, name, tries):
    try:
        doc = App.getDocument(dname)
        obj = doc.getObject(name)
    except Exception:
        return
    if obj is None:
        return
    v = dict(defaults(), **stored(doc))
    try:
        if obj.TypeId == "TechDraw::DrawViewDimension":
            if not obj.References2D and tries < 20:
                _later(doc, 100, _created, name, tries + 1)
                return
            apply_dimension(obj, v)
            paint_driven(obj)
            if any(r[0].TypeId == "TechDraw::DrawBrokenView" for r in obj.References2D):
                broken_marks(doc)
        elif obj.TypeId == "TechDraw::DrawViewSpreadsheet":
            apply_table(obj, v)
        else:
            apply_view(obj, v)
            draft = draft_new_views(doc)
            if draft and hasattr(obj, "CoarseView") and tries == 0:
                obj.CoarseView = True          # else System Options > Display Style decides (drawings.new_view)
            if obj.TypeId in LABEL_OF:
                if not (getattr(obj, "SectionSymbol", "") or getattr(obj, "Reference", "")) and tries < 20:
                    _later(doc, 150, _created, name, tries + 1)
                    return
                label_view(obj, v)
            elif obj.TypeId in ("TechDraw::DrawViewPart", "TechDraw::DrawProjGroupItem"):
                if v.get("lbl_ortho_on") or v.get("lbl_other_on"):
                    _later(doc, 400, _plain_label_later, name)
                _later(doc, 300, _auto_insert, name, 0)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Document Properties (new %s): %s\n" % (name, error))


AUTO_KEYS = ("auto_holes", "auto_fillets", "auto_slots", "auto_holes_asm", "auto_fillets_asm", "auto_slots_asm",
             "auto_centerlines", "auto_threads", "auto_dims", "auto_balloons")


def _assembly_view(view):
    """True for a view of an assembly (SolidWorks keeps the center mark auto insert of part and assembly views
    apart)."""
    from . import drawviews as DV
    try:
        return any(o.TypeId.startswith("Assembly::") or o.TypeId == "App::Part" for o in DV.source_shapes(view))
    except Exception:
        return False


def _marked(view):
    """The model points of the view's center marks (SWCenterMarkAnchors)."""
    from .drawannot import mark_rows
    out = []
    for row in mark_rows(view):
        try:
            out.append(App.Vector(*[float(t) for t in row.split("|")[1].split(",")]))
        except Exception:
            pass
    return out


# Auto insert's Center marks-slots, as SolidWorks: a slot's two end marks joined by the slot's center line (the
# Center Mark PM's slot marks already join them). Off: the end marks only, as before.
SLOT_CONNECT = True


def _has_line(view, a, b):
    """True when the view's center marks already hold a line from view point a to b (either way round)."""
    try:
        for t in list(getattr(view, "SWCenterMarks", []) or []):
            ce = view.getCosmeticEdge(t)
            if ce is None:
                continue
            s, e = cosmeticsafe.shown(view, ce.Start), cosmeticsafe.shown(view, ce.End)
            for p, q in ((a, b), (b, a)):
                if abs(s.x - p.x) < 1e-3 and abs(s.y - p.y) < 1e-3 and \
                        abs(e.x - q.x) < 1e-3 and abs(e.y - q.y) < 1e-3:
                    return True
    except Exception as _fw_err:
        _fw_log("drawdocprops.py:has_line", _fw_err)
    return False


def _has_mark(view, have, c):
    """True when the view already has a center mark at view point c (auto insert never marks a hole twice)."""
    try:
        # a live mark already centred there (view coordinates): the model point can be stale when the part
        # changed before this delayed auto insert ran (drawings-land282: e2e242 got two marks per hole)
        for t in list(getattr(view, "SWCenterMarks", []) or []):
            ce = view.getCosmeticEdge(t)
            if ce is None:
                continue
            m = cosmeticsafe.shown(view, (ce.Start + ce.End) * 0.5)
            if abs(m.x - c.x) < 1e-3 and abs(m.y - c.y) < 1e-3:
                return True
    except Exception as _fw_err:
        _fw_log("drawdocprops.py:has_mark", _fw_err)
    if not have:
        return False
    try:
        from . import drawannot as DA, drawings as D, drawviews as DV
        _d, x, y = D.view_frame(view)
        c = DA._as_parent(view, cosmeticsafe.flat(view, c), -1)
        p = DV.model_centre(view) + x * c.x + y * c.y
        return any((p - q).Length < 1e-3 for q in have)
    except Exception as _fw_err:
        _fw_log("drawdocprops.py:has_mark", _fw_err)
        return False


def auto_insert(view, v):
    """Detailing > Auto insert on view creation."""
    from . import drawannot as DA
    page = None
    for o in view.InList:
        if o.TypeId == "TechDraw::DrawPage":
            page = o
        elif o.TypeId == "TechDraw::DrawProjGroup":
            page = next((p for p in o.InList if p.TypeId == "TechDraw::DrawPage"), page)
    if page is None:
        return []
    done = []
    sfx = "_asm" if _assembly_view(view) else ""
    on = {k: bool(v.get(k + sfx, False)) for k in ("auto_holes", "auto_fillets", "auto_slots")}
    kinds = DA.round_edges(view) if any(on.values()) else {}
    # one center mark per centre, as SolidWorks: a counterbore's or countersink's circles (and a slot end's)
    # share one mark, sized on the outer circle
    marks = {}

    def want(c, r):
        key = (round(c.x, 4), round(c.y, 4))
        if key not in marks or r > marks[key][1]:
            marks[key] = (c, r)
    for key, kind in (("auto_holes", "holes"), ("auto_fillets", "fillets")):
        if on[key]:
            for _i, c, r in kinds.get(kind, []):
                want(c, r)
            done.append(kind)
    if on["auto_slots"]:
        for pair in kinds.get("slots", []):
            for _i, c, r in pair:
                want(c, r)
        done.append("slots")
    have = _marked(view)
    for c, r in marks.values():
        if not _has_mark(view, have, c):
            DA.center_mark(view, c, r)
    if SLOT_CONNECT and on["auto_slots"]:
        for (_i1, c1, _r1), (_i2, c2, _r2) in kinds.get("slots", []):
            if not _has_line(view, c1, c2):
                DA.connection_line(view, c1, c2)     # a slot's center marks joined, as SolidWorks does
    if v["auto_centerlines"]:
        DA.auto_centerlines(view)
        done.append("centerlines")
    if v["auto_threads"]:
        DA.cosmetic_threads(page, [view])
        done.append("threads")
    if v["auto_dims"]:
        DA.model_items(page, [view])
        done.append("dimensions")
    if v["auto_balloons"]:
        try:
            DA.auto_balloon(page, view)
            done.append("balloons")
        except Exception as _fw_err:
            _fw_log("drawdocprops.py:1287", _fw_err)
    view.Document.recompute()
    return done


_RESTORED = set()
_NOT_YET_SOURCE = set()


def _from_solidworks(doc):
    """True for a document opened from a SOLIDWORKS drawing (the drawing readers set this when they finish; while
    they work, the document may carry the Source of the part they opened into it)."""
    try:
        return str((doc.Meta or {}).get("FreeWorksSourceKind", "")).startswith("slddrw")
    except Exception:
        return False


def _auto_insert(dname, name, tries):
    try:
        doc = App.getDocument(dname)
        view = doc.getObject(name)
    except Exception:
        return
    key = (dname, name, id(doc))
    if key in _RESTORED:
        _RESTORED.discard(key)
        return
    if view is None:
        _NOT_YET_SOURCE.discard(key)
        return
    if key in _NOT_YET_SOURCE and _from_solidworks(doc):
        # a view the SOLIDWORKS drawing reader made while opening the file: SolidWorks inserts nothing into the
        # views of a drawing it opens (and Save As would see the marks as added cosmetic lines)
        _NOT_YET_SOURCE.discard(key)
        return
    v = dict(defaults(), **stored(doc))
    if not any(v[k] for k in AUTO_KEYS):
        _NOT_YET_SOURCE.discard(key)
        return
    from . import drawannot as DA
    if not DA.edges(view) and tries < 30:
        _later(doc, 200, _auto_insert, name, tries + 1)
        return
    _NOT_YET_SOURCE.discard(key)
    try:
        with DA.quiet_view(view):           # one redraw of the view at the end, not one per line
            auto_insert(view, v)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Auto insert: %s\n" % error)


_OBSERVER = []


def start():
    if not _OBSERVER:
        _OBSERVER.append(_Observer())
        App.addDocumentObserver(_OBSERVER[0])
        try:
            from . import drawdetail         # Detailing mode data written on save
            drawdetail.install()
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: Detailing mode data: %s\n" % error)
        try:
            from . import restorehook        # "the file has opened", as FreeCAD 1.1 sends it
            restorehook.on_restored(_restored)
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: Document Properties on open: %s\n" % error)


# --------------------------------------------------------------------------- Line Style page
class _LineStyleEditor(QtWidgets.QWidget):
    """SolidWorks' Line Style page: the styles, the selected one's dash pattern, a preview, New / Delete."""

    def __init__(self, own, parent=None):
        super().__init__(parent)
        self._own = dict(own)
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.list = QtWidgets.QListWidget(self)
        self.list.setObjectName("SWDPLineStyleList")
        lay.addWidget(self.list)
        form = QtWidgets.QFormLayout()
        self.pattern = QtWidgets.QLineEdit(self)
        self.pattern.setObjectName("SWDPLineStylePattern")
        self.pattern.setToolTip(tr("Line length and spacing values in mm: dash, gap, dash, gap... (empty = solid)"))
        form.addRow(tr("Line length and spacing values:"), self.pattern)
        self.preview = QtWidgets.QLabel(self)
        self.preview.setObjectName("SWDPLineStylePreview")
        self.preview.setMinimumHeight(18)
        form.addRow(tr("Preview:"), self.preview)
        lay.addLayout(form)
        row_ = QtWidgets.QHBoxLayout()
        self.new_b = QtWidgets.QPushButton(tr("New..."), self)
        self.new_b.setObjectName("SWDPLineStyleNew")
        self.del_b = QtWidgets.QPushButton(tr("Delete"), self)
        self.del_b.setObjectName("SWDPLineStyleDelete")
        self.load_b = QtWidgets.QPushButton(tr("Load..."), self)
        self.load_b.setObjectName("SWDPLineStyleLoad")
        self.save_b = QtWidgets.QPushButton(tr("Save..."), self)
        self.save_b.setObjectName("SWDPLineStyleSave")
        for b in (self.new_b, self.del_b, self.load_b, self.save_b):
            row_.addWidget(b)
        row_.addStretch(1)
        lay.addLayout(row_)
        self.note = QtWidgets.QLabel("", self)            # no greyed Delete: the button says why it did nothing
        self.note.setObjectName("SWDPLineStyleNote")
        self.note.setWordWrap(True)
        lay.addWidget(self.note)
        self.new_b.clicked.connect(self.new_style)
        self.del_b.clicked.connect(self.delete_style)
        self.load_b.clicked.connect(self.load_styles)
        self.save_b.clicked.connect(self.save_styles)
        self.list.currentTextChanged.connect(self._show)
        self.pattern.editingFinished.connect(self._edited)
        self._fill()

    def styles(self):
        out = {k: P.DASHES.get(k, "") for k in BUILTIN_STYLES}
        out.update(self._own)
        return out

    def own(self):
        self._edited()
        return dict(self._own)

    def set_own(self, own):
        self._own = dict(own)
        self._fill()

    def _fill(self, pick=None):
        self.list.blockSignals(True)
        self.list.clear()
        self.list.addItems(list(self.styles()))
        self.list.blockSignals(False)
        names = list(self.styles())
        self.list.setCurrentRow(names.index(pick) if pick in names else 0)
        self._show(self.list.currentItem().text() if self.list.currentItem() else "")

    def _show(self, name):
        builtin = name in BUILTIN_STYLES
        self.pattern.setText(self.styles().get(name, ""))
        self.pattern.setReadOnly(builtin)          # SolidWorks' own styles can't be changed or deleted
        self.note.setText("A built-in style cannot be changed or deleted: New... makes your own from it." if builtin else "")
        self._draw(self.pattern.text())

    def _draw(self, pattern):
        from . import hidpi as _hidpi   # hidpi-1119: drawn at the screen's scale
        pix = _hidpi.canvas(240, 12)
        pix.fill(QtCore.Qt.white)
        p = QtGui.QPainter(pix)
        pen = QtGui.QPen(QtCore.Qt.black, 2)
        try:
            nums = [float(x) for x in _pattern(pattern).split(",") if x]
        except Exception:
            nums = []
        if nums:
            pen.setDashPattern([max(0.1, n * 4 / 2.0) for n in nums])
        p.setPen(pen)
        p.drawLine(4, 6, 236, 6)
        p.end()
        self.preview.setPixmap(pix)

    def _edited(self):
        it = self.list.currentItem()
        if it is None or it.text() in BUILTIN_STYLES:
            return
        try:
            self._own[it.text()] = _pattern(self.pattern.text())
        except Exception:
            self.pattern.setText(self._own.get(it.text(), ""))
        self._draw(self.pattern.text())

    def new_style(self):
        name = ASK.pop("style_name", None)
        if name is None:
            name, ok = QtWidgets.QInputDialog.getText(self, tr("New Line Style"), tr("Name:"))
            if not ok:
                return None
        name = str(name).strip()
        if not name or name in self.styles():
            return None
        self._own[name] = "4,1"
        self._fill(name)
        return name

    def save_styles(self):
        """Save...: the drawing's own line styles to a line style file (.fwlin)."""
        path = ASK.pop("lin_save_path", None)
        if path is None:
            path, _ = QtWidgets.QFileDialog.getSaveFileName(self, tr("Save Line Styles"), "linestyles.fwlin", LIN_FILTER)
        if not path:
            return None
        if not path.lower().endswith(".fwlin"):
            path += ".fwlin"
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"FreeWorksLineStyles": 1, "styles": self.own()}, f, indent=1, sort_keys=True)
        return path

    def load_styles(self):
        """Load...: the styles of a line style file join the drawing's (same names are replaced)."""
        path = ASK.pop("lin_load_path", None)
        if path is None:
            path, _ = QtWidgets.QFileDialog.getOpenFileName(self, tr("Load Line Styles"), "", LIN_FILTER)
        if not path:
            return None
        try:
            with open(path, encoding="utf-8") as f:
                styles = json.load(f).get("styles", {})
            got = {str(k): _pattern(v) for k, v in styles.items() if str(k) not in BUILTIN_STYLES}
        except Exception as error:
            QtWidgets.QMessageBox.warning(self, tr("Line Style"), tr("Could not load %s:\n%s") % (path, error))
            return None
        self._own.update(got)
        self._fill(next(iter(got), None))
        return got

    def delete_style(self):
        it = self.list.currentItem()
        if it is None:
            return None
        if it.text() in BUILTIN_STYLES:
            self.note.setText(tr("Built-in line styles cannot be deleted."))
            return None
        name = it.text()
        self._own.pop(name, None)
        self._fill()
        return name


# --------------------------------------------------------------------------- the dialog
def _combo_value(box, index=None):
    """i18n-050: a drop-down's stored value (its item data); the shown text is translated."""
    i = box.currentIndex() if index is None else index
    data = box.itemData(i) if i >= 0 else None
    return box.itemText(i) if data is None else data


class DocumentPropertiesDialog(QtWidgets.QDialog):
    """Document Properties for the drawing: the page tree on the left, the page on the right."""

    def __init__(self, doc, parent=None, start_page=None):
        super().__init__(parent or Gui.getMainWindow())
        self.doc = doc
        self.setObjectName("SWDocProps")
        self.setWindowTitle(tr("Document Properties") + " - %s" % tr(str(stored(doc).get("std_name") or prop(doc, "standard"))))
        self.values = dict(defaults(), **stored(doc))
        self.values["units"] = units(doc)
        try:
            from . import optionspages as OP
            for key, default in defaults().items():
                if key.startswith(ROW):
                    page, text = _row_key(key)
                    v = OP.doc_value(doc, page, text, default)
                    self.values[key] = float(v) if isinstance(default, float) else v
        except Exception as _fw_err:
            _fw_log("drawdocprops.py:part rows", _fw_err)
        self.widgets = {}
        outer = QtWidgets.QVBoxLayout(self)
        split = QtWidgets.QHBoxLayout()
        self.tree = QtWidgets.QTreeWidget(self)
        self.tree.setObjectName("SWDocPropsTree")
        self.tree.setHeaderHidden(True)
        self.tree.setMinimumWidth(220)
        self.stack = QtWidgets.QStackedWidget(self)
        self.stack.setObjectName("SWDocPropsPages")
        split.addWidget(self.tree)
        split.addWidget(self.stack, 1)
        outer.addLayout(split, 1)
        self.items = {}
        self._add(pages(), self.tree.invisibleRootItem())
        self.tree.expandAll()
        self.tree.currentItemChanged.connect(lambda it, _old: it is not None and self.stack.setCurrentIndex(
            it.data(0, QtCore.Qt.UserRole)))
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel, self)
        bb.accepted.connect(self.ok)
        bb.rejected.connect(self.reject)
        outer.addWidget(bb)
        self.tree.setCurrentItem(self.items.get(start_page) or self.tree.topLevelItem(0))
        self._loading = False
        if "standard" in self.widgets:
            box = self.widgets["standard"][1]      # i18n-050: labels translated, the item data is the standard's name
            box.currentIndexChanged.connect(lambda i, b=box: self.standard_changed(_combo_value(b, i)))
        self.resize(820, 560)
        if STANDARD_MODIFIED:
            self.mark_standard()

    def standard_changed(self, name):
        """Another overall drafting standard: the pages under it take that standard's values."""
        if self._loading:
            return
        if STANDARD_MODIFIED:                    # SolidWorks: every page under it goes back to the base standard
            self._loading = True
            try:
                for k, val in base_values(name).items():
                    if k in self.widgets and k != "standard":
                        self.put(k, val)
            finally:
                self._loading = False
        for k, val in standard_preset(name).items():
            if k in self.widgets:
                self.put(k, val)
        self.std_name = None
        self.values.pop("std_name", None)
        self.setWindowTitle(tr("Document Properties") + " - %s" % tr(str(name)))
        if STANDARD_MODIFIED:
            self.mark_standard()

    def standard_shown(self):
        """The overall drafting standard as SolidWorks shows it now (name, or BASE / BASE-MODIFIED)."""
        name = getattr(self, "std_name", None)
        if name is None:
            name = self.values.get("std_name")
        return standard_label(self.read(), name or "")

    def mark_standard(self, *args):
        """The overall drafting standard at the top of every page under Drafting Standard and in the title."""
        if getattr(self, "_loading", False) or "standard" not in getattr(self, "widgets", {}):
            return None
        text = self.standard_shown()
        for box in getattr(self, "std_shown", []):
            box.setText(tr(text) if text in STANDARDS else text)
        self.setWindowTitle(tr("Document Properties") + " - %s" % (tr(text) if text in STANDARDS else text))
        return text

    def _add(self, items, parent):
        for title, groups, children in items:
            it = QtWidgets.QTreeWidgetItem(parent, [tr(title)])
            it.setData(0, QtCore.Qt.UserRole + 1, title)      # the English title: start pages, Options box
            page = QtWidgets.QWidget(self.stack)
            page.setObjectName("SWDocPropsPage_" + re.sub(r"\W", "", title))
            lay = QtWidgets.QVBoxLayout(page)
            if STANDARD_MODIFIED and title in self._std_titles():
                top = QtWidgets.QFormLayout()
                shown = QtWidgets.QLineEdit(page)
                shown.setReadOnly(True)
                shown.setObjectName("SWDPStdShown_" + re.sub(r"\W", "", title))
                top.addRow(tr("Overall drafting standard:"), shown)
                lay.addLayout(top)
                if not hasattr(self, "std_shown"):
                    self.std_shown = []
                self.std_shown.append(shown)
            for heading, ss in groups:
                box = QtWidgets.QGroupBox(tr(heading) if heading else "", page)
                bl = QtWidgets.QFormLayout(box)
                for s in ss:
                    w = self._widget(s, box)
                    if s["kind"] == "bool":
                        bl.addRow(w)
                    else:
                        bl.addRow(tr(s["text"] + ":"), w)
                lay.addWidget(box)
            if not groups:
                lay.addWidget(QtWidgets.QLabel(tr("See the pages under %s.") % tr(title), page))
            if title == "Drafting Standard":
                row_ = QtWidgets.QHBoxLayout()
                for text, name, fn in (("Rename...", "SWDPStdRename", self.rename_standard),
                                       ("Load From External File...", "SWDPStdLoad", self.load_standard),
                                       ("Save to External File...", "SWDPStdSave", self.save_standard)):     # optl24 L4
                    b = QtWidgets.QPushButton(tr(text), page)
                    b.setObjectName(name)
                    b.clicked.connect(fn)
                    row_.addWidget(b)
                row_.addStretch(1)
                lay.insertLayout(1, row_)
            lay.addStretch(1)
            # in a scroll area, as the Options box's own pages: Dimensions alone is 900 px tall, which put
            # Options' OK and Cancel below a 768 px screen
            scroll = QtWidgets.QScrollArea(self.stack)
            scroll.setObjectName("SWDocPropsScroll_" + re.sub(r"\W", "", title))
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
            scroll.setWidget(page)
            it.setData(0, QtCore.Qt.UserRole, self.stack.addWidget(scroll))
            self.items[title] = it
            self._add(children, it)

    def _std_titles(self):
        if not hasattr(self, "_std_pages"):
            self._std_pages = set(under_standard())
        return self._std_pages

    def _widget(self, s, parent):
        key, kind, val = s["key"], s["kind"], self.values.get(s["key"], s["default"])
        if kind == "bool":
            w = QtWidgets.QCheckBox(tr(s["text"]), parent)
            w.setChecked(bool(val))
        elif kind == "combo":
            w = QtWidgets.QComboBox(parent)
            for x in s["more"]:
                w.addItem(tr(str(x)), str(x))     # i18n-050: shown translated; the data is what is stored
            if key == "units":
                for i, (t, u) in enumerate(UNIT_SYSTEMS):
                    w.setItemText(i, tr(t))
                w.setCurrentIndex([u for _t, u in UNIT_SYSTEMS].index(val) if val in [u for _t, u in UNIT_SYSTEMS]
                                  else 2)
            else:
                i = w.findData(str(val))
                if i >= 0:
                    w.setCurrentIndex(i)
        elif kind == "num":
            lo, hi, unit = s["more"]
            w = QtWidgets.QDoubleSpinBox(parent)
            w.setRange(lo, hi)
            w.setDecimals(max(2, len(("%g" % s["default"]).partition(".")[2])))       # the default as it is (7.874)
            if unit:
                w.setSuffix(unit)
            w.setValue(float(val))
        elif kind == "linestyles":
            w = _LineStyleEditor(dict(val or {}), parent)
        elif kind == "color":
            w = _ColorButton(str(val or s["default"]), tr(s["text"]), parent)
        else:
            w = QtWidgets.QLineEdit(str(val), parent)
        w.setObjectName("SWDP_" + re.sub(r"[^A-Za-z0-9_]", "_", key))
        self.widgets[key] = (s, w)
        if STANDARD_MODIFIED:
            for sig in ("toggled", "currentIndexChanged", "valueChanged", "textChanged"):
                if hasattr(w, sig):
                    try:
                        getattr(w, sig).connect(self.mark_standard)
                    except Exception as _fw_err:
                        _fw_log("drawdocprops.py:mark standard", _fw_err)
                    break
        return w

    def read(self):
        out = {}
        for key, (s, w) in self.widgets.items():
            if s["kind"] == "bool":
                out[key] = bool(w.isChecked())
            elif s["kind"] == "combo":
                out[key] = UNIT_SYSTEMS[w.currentIndex()][1] if key == "units" else _combo_value(w)
            elif s["kind"] == "num":
                out[key] = float(w.value())
            elif s["kind"] == "linestyles":
                out[key] = w.own()
            elif s["kind"] == "color":
                out[key] = w.color
            else:
                out[key] = w.text()
        return out

    def widget(self, key):
        return self.widgets[key][1]

    def put(self, key, val):
        """A value into its widget (Load From External File)."""
        s, w = self.widgets[key]
        if s["kind"] == "bool":
            w.setChecked(bool(val))
        elif s["kind"] == "combo":
            if key == "units":
                units = [u for _t, u in UNIT_SYSTEMS]
                if val in units:
                    w.setCurrentIndex(units.index(val))
            elif w.findData(str(val)) >= 0:
                w.setCurrentIndex(w.findData(str(val)))
        elif s["kind"] == "num":
            w.setValue(float(val))
        elif s["kind"] == "linestyles":
            w.set_own(dict(val or {}))
        elif s["kind"] == "color":
            w.set_color(str(val))
        else:
            w.setText(str(val))

    def save_standard(self):
        path = ASK.pop("std_save_path", None)
        if path is None:
            path, _ = QtWidgets.QFileDialog.getSaveFileName(self, tr("Save to External File"),
                                                            str(self.read().get("standard")) + ".fwstd", STD_FILTER)
        if not path:
            return None
        if not path.lower().endswith(".fwstd"):
            path += ".fwstd"
        name = self.std_name if getattr(self, "std_name", None) is not None else self.values.get("std_name")
        return save_standard(dict(self.read(), std_name=name), path)

    def load_standard(self):
        path = ASK.pop("std_load_path", None)
        if path is None:
            path, _ = QtWidgets.QFileDialog.getOpenFileName(self, tr("Load From External File"), "", STD_FILTER)
        if not path:
            return None
        try:
            values = load_standard(path)
        except Exception as error:
            QtWidgets.QMessageBox.warning(self, tr("Document Properties"), tr("Could not load %s:\n%s") % (path, error))
            return None
        self._loading = True
        try:
            for k, v in values.items():
                if k in self.widgets:
                    self.put(k, v)
        finally:
            self._loading = False
        if STANDARD_MODIFIED:                    # SolidWorks: the loaded standard keeps its own name
            self.std_name = standard_file_name(path) or ""      # "": no name of its own (not the old one)
            self.mark_standard()
        return values

    def rename_standard(self):
        """SolidWorks' Rename: the standard gets its own name, shown as "BASE-MODIFIED" in the title."""
        name = ASK.pop("std_name", None)
        if name is None:
            name, ok = QtWidgets.QInputDialog.getText(self, tr("Rename"), tr("Drafting standard name:"),
                                                      text=str(self.values.get("std_name") or ""))
            if not ok:
                return None
        self.std_name = str(name).strip()
        self.setWindowTitle(tr("Document Properties") + " - %s" % (self.std_name or tr(str(self.read().get("standard")))))
        if STANDARD_MODIFIED:
            self.mark_standard()
        return self.std_name

    def ok(self):
        self.doc.openTransaction("Document Properties")
        try:
            values = self.read()
            rows = {k: values.pop(k) for k in list(values) if k.startswith(ROW)}
            if rows:
                from . import optionspages as OP
                meta = dict(self.doc.Meta)
                for k, v in rows.items():
                    page, text = _row_key(k)
                    meta[OP.DOC_META + OP._store_key(page, text)] = ("1" if v else "0") if isinstance(v, bool) else \
                        ("%g" % v if isinstance(v, float) else str(v))
                with metastep.keeps(self.doc):
                    self.doc.Meta = meta
            name = getattr(self, "std_name", None)
            if name is not None:
                values["std_name"] = name
            elif self.values.get("std_name"):
                values["std_name"] = self.values["std_name"]
            if LAYER_PER_TYPE and values.get("layer_center") != stored(self.doc).get("layer_center"):
                keep_without_layer(self.doc)
            set_props(self.doc, values)
            apply_all(self.doc)
        finally:
            self.doc.commitTransaction()
        self.accept()


def document_properties(doc=None, start_page=None):
    if doc is None:
        page = D.active_page()
        doc = page.Document if page is not None else None
    if doc is None:
        return None
    show = _options_box(doc)
    if show is not None:            # SolidWorks has one box: the pages show in Tools > Options (features/280)
        def bind(tries=40):
            from . import options
            box = options._open[-1] if getattr(options, "_open", None) else None
            if box is not None and getattr(box, "_dd", None) is not None:
                document_properties.dialog = _InOptions(box)
            elif tries > 0:
                QtCore.QTimer.singleShot(25, lambda: bind(tries - 1))
        document_properties.dialog = None
        QtCore.QTimer.singleShot(0, bind)
        return show(doc, start_page)
    dlg = DocumentPropertiesDialog(doc, start_page=start_page)
    document_properties.dialog = dlg
    return dlg.exec_()


def _options_box(doc):
    """options.show_document_properties when the Options box shows the drawing's pages, else None."""
    try:
        from . import options
        show = getattr(options, "show_document_properties", None)
        if show is None or not hasattr(options, "drawing_properties_available"):
            return None
        if App.ActiveDocument is not doc:
            App.setActiveDocument(doc.Name)
        return show if options.drawing_properties_available(doc) else None
    except Exception as error:
        App.Console.PrintLog("FreeCAD: Document Properties in Options: %s\n" % error)
        return None


class _InOptions(object):
    """document_properties.dialog while the pages show in the Options box: the page tree and stack are the box's,
    the widgets and their saving this module's dialog (box._dd); ok() is the box's OK."""

    def __init__(self, box):
        self.box = box

    @property
    def tree(self):
        return self.box.tree

    @property
    def stack(self):
        return self.box.stack

    @property
    def items(self):
        out = {}
        it = QtWidgets.QTreeWidgetItemIterator(self.box.tree)
        while it.value():
            out.setdefault(it.value().data(0, QtCore.Qt.UserRole + 1) or it.value().text(0), it.value())
            it += 1
        return out

    def windowTitle(self):
        return self.box.windowTitle()

    def findChild(self, *args):
        return self.box.findChild(*args)

    def findChildren(self, *args):
        return self.box.findChildren(*args)

    def ok(self):
        self.box.accept()

    def accept(self):
        self.box.accept()

    def reject(self):
        self.box.reject()

    def __getattr__(self, name):
        return getattr(self.box._dd, name)


# --------------------------------------------------------------------------- Virtual Sharps
def _intersect(a1, b1, a2, b2):
    d1, d2 = b1 - a1, b2 - a2
    den = d1.x * d2.y - d1.y * d2.x
    if abs(den) < 1e-12:
        return None
    t = ((a2.x - a1.x) * d2.y - (a2.y - a1.y) * d2.x) / den
    return App.Vector(a1.x + d1.x * t, a1.y + d1.y * t, 0)


def sharp_style(doc):
    return row(doc, "Virtual Sharps", "Virtual sharp style", "Witness lines", "sharp_style")


def virtual_sharp(view, a1, b1, a2, b2, style="Witness lines"):
    """A virtual sharp where two lines (view coordinates) would meet: a point to dimension to, drawn in the
    document's style. Returns (point, cosmetic tags)."""
    from . import drawannot as DA
    p = _intersect(a1, b1, a2, b2)
    if p is None:
        raise ValueError("the lines are parallel")
    tags = [cosmeticsafe.point(view, p)]
    s = 1.5
    if style == "Witness lines":
        for a, b in ((a1, b1), (a2, b2)):
            near = a if (a - p).Length < (b - p).Length else b
            u = p - near
            if u.Length > 1e-9:
                u = u * (1.0 / u.Length)
                tags.append(cosmeticsafe.line(view, near, p + u * s))
    if style in ("Plus", "Plus with lines", "Cross", "Star"):
        angles = {"Cross": (45, 135), "Star": (0, 60, 120)}.get(style, (0, 90))
        for ang in angles:
            r = math.radians(ang)
            d = App.Vector(math.cos(r) * s, math.sin(r) * s, 0)
            tags.append(cosmeticsafe.line(view, p - d, p + d))
    if style == "Plus with lines":
        for a, b in ((a1, b1), (a2, b2)):
            near = a if (a - p).Length < (b - p).Length else b
            if (p - near).Length > 1e-9:
                tags.append(cosmeticsafe.line(view, near, p))
    if style == "Dot":
        for rr in (0.35, 0.22, 0.1):                 # TechDraw circles are not filled: rings close enough to read as one
            tags.append(cosmeticsafe.circle(view, p, rr))
    elif style == "Hollow dot":
        tags.append(cosmeticsafe.circle(view, p, 0.5))
    DA._keep(view, "SWVirtualSharps", tags)
    return p, tags


class VirtualSharpPanel(D._Panel):
    TITLE = "Virtual Sharp"
    PIXMAP = "TechDraw_CosmeticVertex"

    def build(self):
        self.say("Click two lines in a view: a virtual sharp marks where they would meet.")
        self.first = None

    def sheet_click(self, p):
        from . import drawannot as DA, drawviews as DV
        view = DV.any_view_at(self.page, p)
        if view is None:
            self.say("Click a line inside a drawing view.")
            return True
        k = DV.view_scale(view)
        hit = DA.line_at(view, DV.to_geometry(view, p), 2.0 / k)
        if hit is None:
            self.say("Click on a straight edge.")
            return True
        if self.first is None or self.first[0] is not view:
            self.first = (view, hit)
            self.say("Click the second line.")
            return True
        (_, (i1, a1, b1)), (i2, a2, b2) = self.first, hit
        self.first = None
        try:
            pt, tags = virtual_sharp(view, a1, b1, a2, b2, sharp_style(self.doc))
        except ValueError as error:
            self.say("%s. Click two lines that meet." % str(error).capitalize())
            return True
        self.doc.recompute()
        self.say("Virtual sharp added. Click two more lines, or OK.")
        return True


# --------------------------------------------------------------------------- Detailing mode
def detailing(doc):
    return any(o.TypeId == "TechDraw::DrawPage" and getattr(o, "SWDetailing", False) for o in doc.Objects)


def set_detailing(doc, on):
    """Detailing mode: the sheets stop following the models (their views keep what they show); off updates them."""
    for o in doc.Objects:
        if o.TypeId != "TechDraw::DrawPage":
            continue
        if "SWDetailing" not in o.PropertiesList:
            o.addProperty("App::PropertyBool", "SWDetailing", "FreeCAD", "Detailing mode")
        o.SWDetailing = on
        o.KeepUpdated = not on
    try:
        Gui.getMainWindow().statusBar().showMessage("Detailing mode" if on else "", 0)
    except Exception as _fw_err:
        _fw_log("drawdocprops.py:1885", _fw_err)
    if not on:
        for o in doc.Objects:
            if o.isDerivedFrom("TechDraw::DrawView"):
                o.touch()
        doc.recompute()


def resolve_drawing(doc):
    """Resolve Drawing: out of Detailing mode, the views made again from their models."""
    if not detailing(doc):
        return False
    set_detailing(doc, False)
    try:
        from . import drawmaint
        for page in [o for o in doc.Objects if o.TypeId == "TechDraw::DrawPage"]:
            for v in drawmaint.views_on(page):
                drawmaint.OUT_OF_DATE.pop((doc.Name, v.Name), None)
            drawmaint.detailing_notice(page)
    except Exception as error:
        App.Console.PrintLog("FreeCAD: Resolve Drawing: %s\n" % error)
    return True


def open_detailing(path):
    """File > Open with Mode: Detailing: the drawing opens with its sheets not following the models. A drawing saved
    with detailing mode data opens without projecting its views (drawdetail), in seconds; else it is projected once
    and held."""
    try:
        from . import drawdetail
        doc = drawdetail.open_fast(path)
        if doc is not None:
            set_detailing(doc, True)
            return doc
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Detailing mode data: %s\n" % error)
    doc = App.openDocument(path)
    set_detailing(doc, True)
    return doc


# --------------------------------------------------------------------------- commands
COMMANDS = {
    "FreeWorks_DrawDocumentProperties": ("Document Properties...", "TechDraw_PageTemplate",
                                         "The drawing's drafting standard, annotations, dimensions, views, detailing, "
                                         "sheets, grid, units and line font."),
    "FreeWorks_DrawVirtualSharp": ("Virtual Sharp", "TechDraw_CosmeticVertex",
                                   "Marks where two lines would meet, to dimension to."),
    "FreeWorks_DrawDetailingMode": ("Detailing Mode", "TechDraw_ToggleFrame",
                                    "Works on the drawing without updating its views from the models."),
    "FreeWorks_DrawResolveDrawing": ("Resolve Drawing", "TechDraw_View",
                                     "Leaves Detailing mode: the views follow their models again and are updated."),
}


class _Command:
    def __init__(self, name):
        self.name = name
        self.text, self.pixmap, self.tip = COMMANDS[name]

    def GetResources(self):
        return {"MenuText": self.text, "ToolTip": self.tip, "Pixmap": D.pixmap(self.pixmap)}

    def IsActive(self):
        page = D.active_page()
        if page is None:
            return False
        if self.name == "FreeWorks_DrawVirtualSharp":
            return bool(D.views_of(page)) and not D.busy()
        if self.name == "FreeWorks_DrawResolveDrawing":
            return detailing(page.Document)
        return True

    def Activated(self, *_):
        page = D.active_page()
        if page is None:
            return
        if self.name == "FreeWorks_DrawDocumentProperties":
            document_properties(page.Document)
        elif self.name == "FreeWorks_DrawVirtualSharp":
            D._show(VirtualSharpPanel(page))
        elif self.name == "FreeWorks_DrawResolveDrawing":
            resolve_drawing(page.Document)
        elif self.name == "FreeWorks_DrawDetailingMode":
            set_detailing(page.Document, not bool(getattr(page, "SWDetailing", False)))


def register():
    for name in COMMANDS:
        if name not in Gui.listCommands():
            Gui.addCommand(name, _Command(name))
    start()


def _tdscene():
    """tdscene r1: TechDraw's sheet scene, with the FreeCAD 26.3 fallback (getSceneForPage fails to wrap there)."""
    from . import tdscene
    return tdscene
