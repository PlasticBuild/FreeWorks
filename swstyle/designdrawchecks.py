# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: Design Checker also checks drawings (Drawing Checks). Run on a drawing (a document with sheets):
- Drafting standard: the drawing's overall drafting standard is the one asked for (ISO, ANSI ...);
- Dimension layer / Note layer: every dimension / note is on the layer asked for;
- Note font: every note is in the font asked for (its own Choose Font, else the drawing's annotation font);
- Drawing dimension precision: every dimension shows that many decimals (its own text, not a typed one);
- No overridden drawing dimensions: none shows a typed value in place of its measured one (FreeCAD's worked-out
  texts, Min / Max, dual, tolerance, are not overrides);
- No dangling drawing dimensions: none has lost what it measures;
- View scales allowed: every view's scale is one of the list ("1:1, 1:2, 2:1");
- Sheet format: every sheet's format file is one of the list (file names, * and ? allowed: "A3*.svg, a-size*");
- Title block fields filled in: each named field of every sheet's title block has a value ("DRAWN, TITLE");
- BOM template: every BOM was made with one of the listed table templates ("bom-standard, bom-material").
Learn Checks Wizard on a drawing fills them in from it (the standard, the layers and font most used, the precision
most shown, the scales, sheet formats and BOM templates used, the title block fields filled in on every sheet). On a part or an assembly they are skipped, as SolidWorks skips drawing checks there.

Before this Design Checker had Document, Feature, Dimension (3D annotations) and Assembly checks only: nothing
looked at a drawing's dimensions, notes, layers or views.

On by default. Switch: Preferences parameter "DrawingChecks" (Mod/FreeWorks/DesignChecker) =
True, read when FreeCAD starts. install() (designchecker calls it when it loads) adds the checks and the "Drawing
Checks" category to designchecker's lists and wraps designchecker.learn.
"""

import fnmatch
import json
import os
import re

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/DesignChecker"
PARAM = "DrawingChecks"
CATEGORY = "Drawing Checks"

CHECKS = (
    ("dwg_standard", "Drafting standard", "text", "ISO"),
    ("dwg_dim_layer", "Dimension layer", "text", ""),
    ("dwg_note_layer", "Note layer", "text", ""),
    ("dwg_note_font", "Note font", "text", ""),
    ("dwg_precision", "Drawing dimension precision (decimals)", "number", 2),
    ("dwg_overridden", "No overridden drawing dimensions", "bool", True),
    ("dwg_dangling", "No dangling drawing dimensions", "bool", True),
    ("dwg_scales", "View scales allowed", "text", "1:1, 1:2, 2:1"),
    ("dwg_sheet_format", "Sheet format", "text", ""),
    ("dwg_title_block", "Title block fields filled in", "text", ""),
    ("dwg_bom_template", "BOM template", "text", ""),
)
KEYS = tuple(k for k, _t, _kind, _d in CHECKS)
SEVERITY = {"dwg_dangling": "High", "dwg_overridden": "Medium"}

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


# --------------------------------------------------------------------------- what a drawing has
def is_drawing(doc):
    try:
        return bool(doc.findObjects("TechDraw::DrawPage"))
    except Exception:
        return False


def dimensions(doc):
    return [o for o in doc.Objects if o.TypeId == "TechDraw::DrawViewDimension"]


def notes(doc):
    return [o for o in doc.Objects if getattr(o, "SWAnnotation", "") == "Note"]


def views(doc):
    return [o for o in doc.Objects if o.isDerivedFrom("TechDraw::DrawViewPart")]


def standard(doc):
    try:
        from . import drawdocprops as DP
        return DP.stored(doc).get("standard") or DP.sheet_standard(doc) or ""
    except Exception as error:
        _fw_log("designdrawchecks standard", error)
        return ""


def layer(o):
    from . import drawpmparts as PP
    return str(getattr(o, "SWLayer", "") or "") or PP.NONE_LAYER


def note_font(o):
    try:
        f = json.loads(getattr(o, "SWNoteOptions", "") or "{}")
    except ValueError:
        f = {}
    font = str(f.get("font") or "")
    if font and font != "osifont, Arial":
        return font
    try:
        from . import drawannot as DA
        return DA.doc_font(o.Document) or "osifont"
    except Exception:
        return "osifont"


def worked_out(dim):
    """True when the dimension's text is one FreeCAD worked out (Min / Max, dual, units, tolerance, fit), not
    typed over its value."""
    if getattr(dim, "SWArcText", "") or getattr(dim, "SWArcTangent", ""):
        return True
    try:
        from . import drawdimpm as DP
        return bool(DP.options_of(dim))
    except Exception:
        return False


def overridden(dim):
    from . import breakkeep
    spec, plain = breakkeep.own_text(dim)
    if not plain or worked_out(dim):
        return False
    return not re.search(r"%[-+ #0]*\d*(\.\d+)?[wWfeEgG]", spec.replace("%%", ""))


def decimals(dim):
    from . import breakkeep
    m = re.search(r"%[-+ #0]*\d*\.(\d+)[wWfeEgG]", str(breakkeep.own_text(dim)[0] or ""))
    return int(m.group(1)) if m else None


def dangling(dim):
    try:
        if not dim.References2D and not getattr(dim, "References3D", None):
            return True
        for v, subs in dim.References2D or []:
            if v is None:
                return True
            for s in (subs if isinstance(subs, (list, tuple)) else [subs]):
                n = int(re.sub(r"\D", "", s) or -1)
                if s.startswith("Vertex"):
                    v.getVertexByIndex(n)
                elif s.startswith("Edge"):
                    v.getEdgeByIndex(n)
        return "Invalid" in dim.State
    except Exception:
        return True


def scales(text):
    out = []
    for part in str(text or "").replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            if ":" in part:
                a, b = part.split(":", 1)
                out.append(float(a) / float(b))
            else:
                out.append(float(part))
        except (ValueError, ZeroDivisionError):
            continue
    return out


def scale_text(k):
    if k >= 1:
        return "%g:1" % round(k, 6)
    return "1:%g" % round(1.0 / k, 6)


def pages(doc):
    return [o for o in doc.Objects if o.TypeId == "TechDraw::DrawPage"]


def names(text):
    return [n.strip() for n in str(text or "").replace(";", ",").split(",") if n.strip()]


def sheet_format(page):
    """The file name of the sheet's format ("" when it has none)."""
    path = ""
    try:
        from . import drawsheet as DS
        path = DS.page_template_path(page)
    except Exception as error:
        _fw_log("designdrawchecks sheet format", error)
        try:
            path = page.Template.Template if page.Template is not None else ""
        except Exception:
            path = ""
    return os.path.basename(str(path or "").replace("\\", "/"))


def title_fields(page):
    """{field: text} of the sheet's title block (its format's editable texts)."""
    try:
        return {str(k): str(v) for k, v in dict(getattr(page.Template, "EditableTexts", {}) or {}).items()}
    except Exception:
        return {}


def boms(doc):
    return [o for o in doc.Objects if getattr(o, "SWTable", "") == "BOM"]


def bom_template(t):
    return str(getattr(t, "SWBomTemplate", "") or "bom-standard")


# --------------------------------------------------------------------------- the checks
def _std(doc, value, _asm):
    got = standard(doc)
    return [] if not value or got == str(value) else [("", "the drafting standard is %s, not %s" % (got, value))]


def _layer_check(objs, value, what):
    if not value:
        return []
    return [(o.Name, "%s is on layer %s, not %s" % (o.Label, layer(o), value)) for o in objs if layer(o) != str(value)]


def _dim_layer(doc, value, _asm):
    return _layer_check(dimensions(doc), value, "dimension")


def _note_layer(doc, value, _asm):
    return _layer_check(notes(doc), value, "note")


def _note_font(doc, value, _asm):
    if not value:
        return []
    want = str(value).split(",")[0].strip().lower()
    return [(o.Name, "%s is in %s, not %s" % (o.Label, note_font(o), value)) for o in notes(doc)
            if note_font(o).split(",")[0].strip().lower() != want]


def _precision(doc, value, _asm):
    want = int(float(value or 0))
    bad = []
    for d in dimensions(doc):
        if getattr(d, "Arbitrary", False):
            continue
        n = decimals(d)
        if n is not None and n != want:
            bad.append((d.Name, "%s shows %d decimals, not %d" % (d.Label, n, want)))
    return bad


def _overridden(doc, _value, _asm):
    return [(d.Name, "%s shows a typed value (%s)" % (d.Label, d.FormatSpec)) for d in dimensions(doc) if overridden(d)]


def _dangling(doc, _value, _asm):
    return [(d.Name, "%s has lost what it measures" % d.Label) for d in dimensions(doc) if dangling(d)]


def _scales(doc, value, _asm):
    allowed = scales(value)
    if not allowed:
        return []
    bad = []
    for v in views(doc):
        k = float(getattr(v, "Scale", 1.0) or 1.0)
        if not any(abs(k - a) < 1e-6 * max(1.0, a) for a in allowed):
            bad.append((v.Name, "%s is at %s (allowed: %s)" % (v.Label, scale_text(k), value)))
    return bad


def _sheet_format(doc, value, _asm):
    allowed = [a.lower() for a in names(value)]
    if not allowed:
        return []
    bad = []
    for p in pages(doc):
        f = sheet_format(p)
        if not any(fnmatch.fnmatchcase(f.lower(), a) for a in allowed):
            bad.append((p.Name, "%s uses sheet format %s (allowed: %s)" % (p.Label, f or "(none)", value)))
    return bad


def _title_block(doc, value, _asm):
    want = names(value)
    if not want:
        return []
    bad = []
    for p in pages(doc):
        texts = {k.lower(): v for k, v in title_fields(p).items()}
        missing = [n for n in want if n.lower() not in texts]
        empty = [n for n in want if n.lower() in texts and not texts[n.lower()].strip()]
        if missing:
            bad.append((p.Name, "%s's title block has no field %s" % (p.Label, ", ".join(missing))))
        if empty:
            bad.append((p.Name, "%s's title block field %s is empty" % (p.Label, ", ".join(empty))))
    return bad


def _bom_template(doc, value, _asm):
    allowed = [a.lower() for a in names(value)]
    if not allowed:
        return []
    return [(t.Name, "%s was made with %s (allowed: %s)" % (t.Label, bom_template(t), value)) for t in boms(doc)
            if bom_template(t).lower() not in allowed]


RUN = {"dwg_standard": _std, "dwg_dim_layer": _dim_layer, "dwg_note_layer": _note_layer, "dwg_note_font": _note_font,
       "dwg_precision": _precision, "dwg_overridden": _overridden, "dwg_dangling": _dangling, "dwg_scales": _scales,
       "dwg_sheet_format": _sheet_format, "dwg_title_block": _title_block, "dwg_bom_template": _bom_template}


def learned(doc):
    """{key: entry} for the drawing checks, filled in from the drawing doc."""
    def most(values):
        values = [v for v in values if v not in (None, "")]
        return max(set(values), key=values.count) if values else None
    out = {}
    s = standard(doc)
    out["dwg_standard"] = {"on": bool(s), "value": s}
    dl = most([layer(d) for d in dimensions(doc)])
    out["dwg_dim_layer"] = {"on": dl is not None, "value": dl or ""}
    nl = most([layer(n) for n in notes(doc)])
    out["dwg_note_layer"] = {"on": nl is not None, "value": nl or ""}
    nf = most([note_font(n) for n in notes(doc)])
    out["dwg_note_font"] = {"on": nf is not None, "value": nf or ""}
    p = most([decimals(d) for d in dimensions(doc) if not getattr(d, "Arbitrary", False)])
    out["dwg_precision"] = {"on": p is not None, "value": p if p is not None else 2}
    out["dwg_overridden"] = {"on": True, "value": True}
    out["dwg_dangling"] = {"on": True, "value": True}
    used = sorted({round(float(getattr(v, "Scale", 1.0) or 1.0), 6) for v in views(doc)})
    out["dwg_scales"] = {"on": bool(used), "value": ", ".join(scale_text(k) for k in used)}
    fmts = sorted({sheet_format(p) for p in pages(doc)} - {""})
    out["dwg_sheet_format"] = {"on": bool(fmts), "value": ", ".join(fmts)}
    filled = None
    for p in pages(doc):
        have = {k for k, v in title_fields(p).items() if v.strip()}
        filled = have if filled is None else filled & have
    filled = sorted(filled or ())
    out["dwg_title_block"] = {"on": bool(filled), "value": ", ".join(filled)}
    used_b = sorted({bom_template(t) for t in boms(doc)})
    out["dwg_bom_template"] = {"on": bool(used_b), "value": ", ".join(used_b)}
    for key, entry in out.items():
        entry["severity"] = SEVERITY.get(key, "Medium")
    return out


# --------------------------------------------------------------------------- into designchecker
def extend(DC):
    """designchecker's lists with the drawing checks (once)."""
    if getattr(DC, "_fw_drawing_checks", False):
        return
    DC.CHECKS = tuple(DC.CHECKS) + CHECKS
    DC.CATEGORIES = tuple(DC.CATEGORIES) + ((CATEGORY, KEYS),)
    DC.TITLES.update({k: t for k, t, _kind, _d in CHECKS})
    DC.SEVERITY.update(SEVERITY)
    DC.EXTRA_RUN.update(RUN)
    learn0, run0 = DC.learn, DC.run

    def learn(doc, _learn0=learn0):
        std = _learn0(doc)
        if is_drawing(doc):
            std.update(learned(doc))
        return std

    def run(doc, std, _run0=run0):
        if is_drawing(doc):
            return _run0(doc, std)
        skip = {k: dict(e or {}, on=False) for k, e in (std or {}).items() if k in KEYS}
        return _run0(doc, dict(std or {}, **skip))      # not a drawing: the drawing checks are skipped
    DC.learn, DC.run = learn, run
    DC._fw_drawing_checks = True


def install(DC):
    if enabled():
        extend(DC)
