# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save As of dimension text edited in FreeCAD (prefix / suffix / whole-text override) into the SOLIDWORKS drawing.

ON since drw-dimtext-fw-01 run2 passed in SOLIDWORKS (16 of 16 FreeWorks-written drawings opened with 0 errors /
0 warnings, GetText equal to the expected text on every dimension). With ENABLED = False Save As goes back to not
writing an edited FormatSpec. The bytes are written by slddrw_dims.dimtext (D1, measured on
drw-dimtext-01); this module only maps FreeCAD's dimension text to its parts:

  FormatSpec "<before>%.2f<after>"   -> prefix = before, suffix = after (only the parts that changed are written)
  Arbitrary = True, FormatSpec text  -> the whole text overridden (dimtext text=)
FreeCAD's symbols go back to SOLIDWORKS' codes (the diameter sign to <MOD-DIAM>, the degree sign to <MOD-DEG>).
Text above / below the value has no FreeCAD counterpart and is kept as it is in the file.
The FormatSpec and Arbitrary each dimension had when the drawing was opened are kept in the layout (record()).

A changed number of decimal places ("%.2f" -> "%.3f") is not written yet: Save As refuses it in plain words
(before 0.5.0 RC1 it was dropped silently)."""
import re

ENABLED = True                  # drw-dimtext-fw-01 run2 PASS 16/16 (12-04)

SPEC = re.compile(r"%[-+ #0]*\d*(?:\.\d+)?[aefgwrAEFGWR]")
TO_SW = (("⌀", "<MOD-DIAM>"), ("Ø", "<MOD-DIAM>"), ("°", "<MOD-DEG>"))


PLACES = re.compile(r"\.(\d+)[fF]$")


def places(spec):
    """The decimal places of the one number format ("%.3f" -> 3), or None (no places given, another style)."""
    found = SPEC.findall(spec.replace("%%", ""))
    if len(found) != 1:
        return None
    m = PLACES.search(found[0])
    return int(m.group(1)) if m else None


class DimTextSaveRefused(ValueError):
    pass


def to_sw(text):
    for a, b in TO_SW:
        text = text.replace(a, b)
    return text


def split_spec(spec):
    """(before, after) around the one number format in a FormatSpec, or None when it has none or several."""
    found = SPEC.findall(spec.replace("%%", ""))
    if len(found) != 1:
        return None
    m = SPEC.search(spec)
    return spec[:m.start()], spec[m.end():]


def record(doc, layout):
    """Remember each attached dimension's FormatSpec and Arbitrary (called by open_drawing after the dimensions are
    placed); dimensions shown as text are left out."""
    for d in layout.get("dimensions", []):
        obj = doc.getObject(d.get("object") or "")
        if obj is not None and obj.TypeId == "TechDraw::DrawViewDimension" and hasattr(obj, "FormatSpec"):
            d["format_spec"] = obj.FormatSpec
            d["arbitrary"] = bool(getattr(obj, "Arbitrary", False))


def edits(doc, layout, deleted_views=()):
    """([(name, view, parts)], [refusal]) for the dimensions whose text changed in FreeCAD. Empty while not ENABLED."""
    if not ENABLED:
        return [], []
    out, refused = [], []
    for d in layout.get("dimensions", []):
        if "format_spec" not in d or d.get("view") in deleted_views:
            continue
        obj = doc.getObject(d.get("object") or "")
        if obj is None or obj.TypeId != "TechDraw::DrawViewDimension":
            continue
        spec, arb = obj.FormatSpec, bool(getattr(obj, "Arbitrary", False))
        if spec == d["format_spec"] and arb == d["arbitrary"]:
            continue
        name = d["name"]
        if arb:
            if not spec.strip() or "\n" in spec:
                refused.append("dimension %s: its text must be one line of text" % name)
            else:
                out.append((name, d.get("view"), {"text": to_sw(spec)}))
            continue
        if d["arbitrary"]:
            refused.append("dimension %s: going back from a whole-text override to the value is not saved yet" % name)
            continue
        old, new = split_spec(d["format_spec"]), split_spec(spec)
        if old is None or new is None:
            refused.append("dimension %s: its format %r must hold one number format such as %%.2f" % (name, spec))
            continue
        parts = {}
        if new[0] != old[0]:
            parts["prefix"] = to_sw(new[0])
        if new[1] != old[1]:
            parts["suffix"] = to_sw(new[1])
        if places(spec) != places(d["format_spec"]):
            refused.append("dimension %s: its number of decimal places changed (not saved yet)" % name)
            continue
        if any("\n" in v for v in parts.values()):
            refused.append("dimension %s: its text must be one line of text" % name)
        elif parts:
            out.append((name, d.get("view"), parts))
    return out, refused


def dry_run(raw, edits_):
    """Refuse early (on the original drawing) what dimtext cannot write; returns the refusals."""
    if not edits_:
        return []
    try:
        from slddrw_dims import dimtext
    except ImportError:
        return ["dimension text edits need the dimension module, which is not installed"]
    why = []
    for name, view, parts in edits_:
        try:
            raw = dimtext.write_texts_bytes(raw, name, view, **parts)
        except dimtext.DimTextRefused as exc:
            why.append(str(exc))
    return why


def apply(raw, edits_):
    """The drawing with every text edit written (each one re-read by dimtext)."""
    if not edits_:
        return raw
    from slddrw_dims import dimtext
    for name, view, parts in edits_:
        raw = dimtext.write_texts_bytes(raw, name, view, **parts)
    return raw
