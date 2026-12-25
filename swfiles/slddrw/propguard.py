# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save As .SLDDRW: the properties of opened items that FreeCAD lets the user change and the native writer does not
store, refused in plain words instead of being lost without a word (save guard sweep, 12-05).

saveguard.py already compares what the 12-04 save audit found (rotation, caption, hidden views, detail circles,
section lines, note font / size / colour / bold, balloon text, sheet scale, hatches). This adds the rest of the
user-settable properties of the items a drawing opens as, item by item:
  views        perspective, seam / isometric lines, hidden smooth / seam / isometric lines, coarse view
  section views the cut face: shown as, hatch pattern (file / name), scale, angle, offset, fuse / trim, and the
               hatch colour (when FreeCAD shows it). Measured by drw-hatch-01 before any is written natively.
  notes        hidden, turned, wrap width, line spacing
  dimensions   type, measured edges, projected / true, tolerances, basic (theoretical exact) box, inverted,
               angle override; text (prefix, suffix, override) while dimtextsave is off; arrow flip, font and
               arrow size (when FreeCAD shows them)
  balloons     shape, shape scale, end symbol and its scale, kink length; any symbol or table hidden
  leaders      opened with a note or symbol: their points and end symbols
  sheets       the title block's editable texts and the sheet format (template) file
0.5.0 RC1 (save matrix 12-09: each property changed in real FreeCAD, saved, and the file compared with a save with
no edit): also the sheet's projection (first / third angle); a note's caption; a dimension's line angle, extension
line angle and units shown; a section line's length; a detail view's circle and matting shown; a symbol's rotation, scale and caption; a table's rotation, scale, caption, text
colour, font, text size, line width and cell range; a balloon's text wrap; a leader's automatic horizontal end.
0.5.5: the model a view shows, the sheet format and drafting standard of a sheet, and file_state() (File > Properties,
Document Properties, units, a solid, sketch or spreadsheet made beside the drawing).
record() runs from saveguard.record (open), refusals() from saveguard.refusals (Save As). A property an older
build did not record is not compared, and an item deleted in FreeCAD is left to the delete writers.

ENABLED (on): the FreeCADCmd check tests/fc_slddrw_propguard.py opens every fixture drawing and saves it with no
edit; if real FreeCAD changes one of these properties by itself (a false refusal), turn this off and say which."""

ENABLED = True
VIEW_TYPES = ("TechDraw::DrawViewPart", "TechDraw::DrawProjGroupItem", "TechDraw::DrawViewDetail",
              "TechDraw::DrawViewSection")
WORDS = {
    "LeaderParent": "parent view", "Scalable": "leader scaling", "SourceView": "source view",
    "Source": "source spreadsheet", "XSource": "shown model", "SWDraftStandard": "drafting standard",
    "SWOrdinatePoints": "points", "SWOrdinateOptions": "options", "SWOrdinateDirection": "direction",
    "SWOrdinateLine": "text line", "Perspective": "perspective", "Focus": "perspective focus", "SeamVisible": "seam lines",
    "IsoVisible": "isometric lines", "SmoothHidden": "hidden tangent lines", "SeamHidden": "hidden seam lines",
    "IsoHidden": "hidden isometric lines", "IsoCount": "isometric line count", "CoarseView": "coarse view",
    "Visibility": "shown / hidden", "Rotation": "rotation", "MaxWidth": "wrap width", "LineSpace": "line spacing",
    "Type": "type", "MeasureType": "projected / true measure", "References2D": "measured edges",
    "TheoreticalExact": "basic (theoretical exact) box", "Inverted": "inverted", "AngleOverride": "angle override",
    "OverTolerance": "upper tolerance", "UnderTolerance": "lower tolerance", "EqualTolerance": "equal tolerance",
    "ArbitraryTolerances": "tolerance text", "FormatSpecOverTolerance": "upper tolerance format",
    "FormatSpecUnderTolerance": "lower tolerance format", "FormatSpec": "text", "Arbitrary": "text override",
    "FlipArrowheads": "arrow direction", "Fontsize": "font size", "Arrowsize": "arrow size",
    "BubbleShape": "shape", "ShapeScale": "shape scale", "EndType": "end symbol", "EndTypeScale": "end symbol size",
    "KinkLength": "kink length", "WayPoints": "points", "StartSymbol": "start symbol", "EndSymbol": "end symbol",
    "X": "place", "Y": "place", "EditableTexts": "title block texts", "Template": "sheet format",
    "CutSurfaceDisplay": "cut face display", "FileHatchPattern": "hatch pattern", "FileGeomPattern": "hatch pattern",
    "NameGeomPattern": "hatch pattern", "HatchScale": "hatch scale", "HatchRotation": "hatch angle",
    "HatchOffset": "hatch offset", "FuseBeforeCut": "fuse before cut", "TrimAfterCut": "trim after cut",
    "HatchColor": "hatch colour", "CutSurfaceColor": "cut face colour",
    "ProjectionType": "projection (first / third angle)", "Caption": "caption", "ExtensionAngle": "extension line angle",
    "LineAngle": "dimension line angle", "ShowUnits": "units shown", "Scale": "scale", "Font": "font",
    "TextSize": "text size", "TextColor": "text colour", "LineWidth": "line width", "CellStart": "cells shown",
    "CellEnd": "cells shown", "TextWrapLen": "text wrap", "AutoHorizontal": "horizontal end",
    "SectionLineStretch": "section line length", "ShowHighlight": "detail circle shown", "ShowMatting": "matting",
}
VIEW = ("Source", "XSource", "Perspective", "Focus", "SeamVisible", "IsoVisible", "SmoothHidden", "SeamHidden",
        "IsoHidden", "IsoCount", "CoarseView")
SECTION = ("CutSurfaceDisplay", "FileHatchPattern", "FileGeomPattern", "NameGeomPattern", "HatchScale",
           "HatchRotation", "HatchOffset", "FuseBeforeCut", "TrimAfterCut", "SectionLineStretch")
DETAIL = ("ShowHighlight", "ShowMatting")
SECTION_VO = ("HatchColor", "CutSurfaceColor")
NOTE = ("Visibility", "Rotation", "MaxWidth", "LineSpace", "Caption")
DIM = ("Type", "MeasureType", "References2D", "TheoreticalExact", "Inverted", "AngleOverride", "OverTolerance",
       "UnderTolerance", "EqualTolerance", "ArbitraryTolerances", "FormatSpecOverTolerance",
       "FormatSpecUnderTolerance", "ExtensionAngle", "LineAngle", "ShowUnits")
LOOSE_DIM = ("Text", "TextSize", "TextColor", "Font", "SWChamferText", "SWChamferFormat", "SWChamferTolerance", "SWChamferPrecision")
ORDINATES = ("X", "Y", "SWOrdinatePoints", "SWOrdinateOptions", "SWOrdinateDirection", "SWOrdinateLine")
DIM_TEXT = ("FormatSpec", "Arbitrary")       # compared here only while dimtextsave is off
DIM_VO = ("FlipArrowheads", "Fontsize", "Arrowsize")
BALLOON = ("Visibility", "BubbleShape", "ShapeScale", "EndType", "EndTypeScale", "KinkLength", "TextWrapLen")
SHOWN = ("Visibility",)
SYMBOL = ("Visibility", "Rotation", "Scale", "Caption")             # weld / finish / datum symbols drawn as SVG
TABLE = ("Visibility", "Rotation", "Scale", "Caption", "TextColor", "TextSize", "Font", "LineWidth", "CellStart", "CellEnd")
CUT = ("Visibility", "Rotation", "Scale", "StartSymbol", "EndSymbol")       # a section line or circle and its letters
PAGE = ("ProjectionType", "Template", "SWDraftStandard")
LEADER = ("X", "Y", "WayPoints", "StartSymbol", "EndSymbol", "Visibility", "AutoHorizontal")
# review053 drawings: also watch the link to the owner (balloon/leader parent view, table source spreadsheet).
REVIEW053_EXTRA = {"BALLOON": ("SourceView",), "TABLE": ("Source",), "LEADER": ("LeaderParent", "Scalable")}


def _watched(name, props):
    from .. import review053
    return REVIEW053_EXTRA[name] + props if review053.on("drawings") else props
TOL = 1e-9


def _val(v):
    """A JSON value for a property value (numbers, text, vectors, quantities, links), or None if unknown."""
    if v is None or isinstance(v, (bool, int, str)):
        return v
    if isinstance(v, float):
        return v
    if hasattr(v, "Value") and isinstance(getattr(v, "Value"), (int, float)):
        return float(v.Value)
    if all(hasattr(v, a) for a in ("x", "y", "z")):
        return [float(v.x), float(v.y), float(v.z)]
    if isinstance(v, dict):
        return {str(k): _val(x) for k, x in sorted(v.items())}
    if isinstance(v, (list, tuple)):
        out = []
        for x in v:
            if hasattr(x, "Name") and hasattr(x, "TypeId"):
                out.append(x.Name)
            else:
                out.append(_val(x))
        return out
    if hasattr(v, "Name") and hasattr(v, "TypeId"):
        return v.Name
    try:
        return str(v)
    except Exception:
        return None


def _same(a, b):
    if isinstance(a, float) or isinstance(b, float):
        try:
            return abs(float(a) - float(b)) <= TOL
        except (TypeError, ValueError):
            return False
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    return a == b


def _props(obj, names):
    out = {}
    for p in names:
        if p in ("Visibility",) or p in getattr(obj, "PropertiesList", ()):
            try:
                out[p] = _val(getattr(obj, p))
            except Exception:
                pass
    return out


def _vo_props(obj, names):
    vo = getattr(obj, "ViewObject", None)
    if vo is None:
        return {}
    out = {}
    for p in names:
        if p in getattr(vo, "PropertiesList", ()):
            try:
                out[p] = _val(getattr(vo, p))
            except Exception:
                pass
    if "FlipArrowheads" in out:         # turned to the side SOLIDWORKS picks (arrowside) is no change
        from . import arrowside
        out["FlipArrowheads"] = arrowside.by_user(obj, out["FlipArrowheads"])
    return out


def _items(doc, layout):
    """(object, what, name, data properties, view-provider properties) of every item opened from the file."""
    from . import dimtextsave
    get = lambda n: doc.getObject(n or "") if n else None   # noqa: E731
    for v in layout.get("views", []):
        o = get(v.get("object"))
        if o is not None and o.TypeId in VIEW_TYPES:
            section = o.TypeId == "TechDraw::DrawViewSection"
            detail = DETAIL if o.TypeId == "TechDraw::DrawViewDetail" else ()
            yield o, "view %s" % v.get("name"), VIEW + (SECTION if section else ()) + detail, SECTION_VO if section else ()
        for o in map(get, v.get("cut_objects") or ()):
            if o is not None:
                yield o, "the section line or circle of view %s" % v.get("name"), CUT, ()
    for n in layout.get("notes", []):
        o = get(n.get("object"))
        if o is not None and o.TypeId == "TechDraw::DrawViewAnnotation":
            yield o, "note %r" % (n.get("text") or "")[:20], NOTE, ()
    rows = set()
    for d in layout.get("dimensions", []):
        o = get(d.get("object"))
        if o is not None and "SWOrdinatePoints" in o.PropertiesList:        # one object for all of a row
            if o.Name not in rows:
                yield o, "ordinate dimensions in %s" % (d.get("view") or "the sheet"), SYMBOL + ORDINATES, ()
            rows.add(o.Name)
        elif o is not None and o.TypeId == "TechDraw::DrawViewDimension":
            text = () if dimtextsave.ENABLED else DIM_TEXT
            yield o, "dimension %s in %s" % (d.get("name"), d.get("view") or "the sheet"), DIM + text, DIM_VO
        elif o is not None:             # a chamfer's sign, or only the text of one that fits no edge
            yield o, "dimension %s in %s" % (d.get("name"), d.get("view") or "the sheet"), SYMBOL + LOOSE_DIM, ()
    for a in layout.get("symbols", []):
        o = get(a.get("object"))
        if o is not None:
            yield o, "%s %s" % (a.get("kind") or "symbol", a.get("name")), \
                _watched("BALLOON", BALLOON) if o.TypeId == "TechDraw::DrawViewBalloon" else \
                SYMBOL if o.TypeId == "TechDraw::DrawViewSymbol" else SHOWN, ()
    for t in layout.get("tables", []):
        o = get(t.get("object"))
        if o is not None:
            yield o, "table %s" % t.get("name"), _watched("TABLE", TABLE) if o.TypeId == "TechDraw::DrawViewSpreadsheet" else SHOWN, ()
    for a in layout.get("notes", []):
        for o in map(get, [a.get("leader")] + (a.get("leaders_too") or [])):
            if o is not None and o.TypeId == "TechDraw::DrawLeaderLine":
                yield o, "the leader of note %r" % (a.get("text") or "")[:20], _watched("LEADER", LEADER), ()
    for a in layout.get("symbols", []):
        o = get(a.get("leader"))
        if o is not None and o.TypeId == "TechDraw::DrawLeaderLine":
            yield o, "the leader of %s %s" % (a.get("kind") or "symbol", a.get("name")), _watched("LEADER", LEADER), ()
    for p in doc.Objects:
        if p.TypeId == "TechDraw::DrawPage":
            yield p, "sheet %s" % p.Label, PAGE, ()
            t = getattr(p, "Template", None)
            if t is not None:
                yield t, "sheet %s" % p.Label, ("EditableTexts", "Template"), ()


def record(doc, layout):
    """{object name: {"label", "data": {property: value}, "vo": {property: value}}} as opened."""
    out = {}
    for o, label, data, vo in _items(doc, layout):
        out[o.Name] = {"label": label, "data": _props(o, data), "vo": _vo_props(o, vo)}
    return out


USER_META = ("CustomProperty:", "CustomPropertyUnit:", "CfgProp:", "Summary:")      # swstyle.customprops, fileprops


def file_state(doc):
    """What File > Properties, Document Properties (swstyle.drawdocprops, kept on the first sheet) and the unit system
    hold, and the names of the solids, sketches and spreadsheets in the file."""
    pages = doc.findObjects("TechDraw::DrawPage")
    return {"file properties": [doc.CreatedBy, doc.Comment, doc.Company,
                                {k: v for k, v in doc.Meta.items() if k.startswith(USER_META)}],
            "Document Properties": [p.SWDocProps for p in pages if getattr(p, "SWDocProps", "")],
            "unit system": str(getattr(doc, "UnitSystem", "")),
            "objects": [o.Name for o in doc.Objects
                        if o.isDerivedFrom("Part::Feature") or o.TypeId == "Spreadsheet::Sheet"]}


def file_refusals(doc, was):
    """Plain sentences for what changed in file_state. An object that is gone, or was made for a view or a table, is
    told by that view or table."""
    now = file_state(doc)
    names = now.pop("objects")
    out = ["the %s of the drawing changed (not saved yet)" % what for what in now
           if what in was and now[what] != was[what]]
    made = [doc.getObject(n) for n in names if n not in was.get("objects", names)]
    made = [o.Label for o in made if not any(i.isDerivedFrom("TechDraw::DrawView") for i in o.InListRecursive)]
    return out + (["%s was made in the drawing's file" % ", ".join(made)] if made else [])


def refusals(doc, layout, was):
    """Plain sentences for the recorded properties changed since the drawing was opened."""
    out = []
    if not ENABLED:
        return out
    for o, label, data, vo in _items(doc, layout):
        st = was.get(o.Name)
        if st is None:
            continue
        changed = []
        for key, now in (("data", _props(o, data)), ("vo", _vo_props(o, vo))):
            for p, v in now.items():
                if p not in st.get(key, {}) or _same(v, st[key][p]):
                    continue
                if p == "FileGeomPattern" and str(v).endswith("ANSI.pat"):
                    continue        # not the user: swstyle.drawviews.fix_hatch_files, when a kept drawing is opened
                if p == "Visibility":
                    out.append("%s was %s (not saved yet)" % (label, "shown" if v else "hidden"))
                    continue
                w = "shown model" if p == "Source" and o.TypeId in VIEW_TYPES else WORDS.get(p, p)
                if w not in changed:
                    changed.append(w)
        if changed:
            out.append("%s: %s changed (not saved yet)" % (label, ", ".join(changed)))
    return out
