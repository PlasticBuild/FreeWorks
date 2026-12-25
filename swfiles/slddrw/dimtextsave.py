# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save As of dimension text edited in FreeCAD (prefix / suffix / whole-text override) into the SOLIDWORKS drawing.

ON since drw-dimtext-fw-01 run2 passed in SOLIDWORKS (16 of 16 FreeWorks-written drawings opened with 0 errors /
0 warnings, GetText equal to the expected text on every dimension). With ENABLED = False Save As goes back to not
writing an edited FormatSpec. The bytes are written by slddrw_dims.dimtext (D1, measured on
drw-dimtext-01); this module only maps FreeCAD's dimension text to its parts:

  FormatSpec "<before>%.2f<after>"   -> prefix = before, suffix = after (only the parts that changed are written)
  Arbitrary = True, FormatSpec text  -> the whole text overridden (dimtext text=)
FreeCAD's symbols go back to SOLIDWORKS' codes (the diameter sign to <MOD-DIAM>, the degree sign to <MOD-DEG>).
Text above / below the value, its brackets and its fit (h8) are kept as they are in the file: a change to them, and to a text
that stands in place of the value (a hole callout), is refused.
The FormatSpec and Arbitrary each dimension had when the drawing was opened are kept in the layout (record()).

A changed number of decimal places ("%.2f" -> "%.3f") is not written yet: Save As refuses it in plain words
(before 0.5.0 RC1 it was dropped silently)."""
import re

ENABLED = True                  # drw-dimtext-fw-01 run2 PASS 16/16 (12-04)

SPEC = re.compile(r"%[-+ #0]*\d*(?:\.\d+)?[aefgwrAEFGWR]")
TO_SW = (("S⌀", "<MOD-SDIAM>"), ("⌀", "<MOD-DIAM>"), ("Ø", "<MOD-DIAM>"), ("°", "<MOD-DEG>"), ("⌴", "<HOLE-SPOT>"),
         ("⌵", "<HOLE-SINK>"), ("↧", "<HOLE-DEPTH>"), ("□", "<HOLE-SQUARE>"), ("Ⓜ", "<MOD-MMC>"), ("Ⓛ", "<MOD-LMC>"),
         ("Ⓢ", "<MOD-FMC>"), ("Ⓣ", "<MOD-TANP>"), ("Ⓕ", "<MOD-FREES>"))

PROVEN = "⌀Ø°"                  # the signs SOLIDWORKS opened in a text written here (drw-dimtext-fw-01)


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


def _new_sign(text, old=""):
    """A refusal when a text has one of the other signs, and had it not before; else None."""
    sign = next((a for a, _b in TO_SW if a not in PROVEN and a in text and a not in old), None)
    from . import proven
    return "the sign %s in it is not saved yet" % sign if sign and not proven.unproven_on() else None


def split_spec(spec):
    """(before, after) around the one number format in a FormatSpec, or None when it has none or several."""
    found = SPEC.findall(spec.replace("%%", ""))
    if len(found) != 1:
        return None
    m = SPEC.search(spec)
    return spec[:m.start()], spec[m.end():]


def _inside(parts, frame):
    """(prefix, suffix) of the text round the value, without what exact.texts put there for the rest; None: that changed."""
    (before, after), (lead, fit, tail) = parts, (t.replace("%", "%%") for t in frame)
    if not before.startswith(lead) or not after.startswith(fit) or not after.endswith(tail) or len(after) < len(fit + tail):
        return None
    return before[len(lead):], after[len(fit):len(after) - len(tail)]


def record(doc, layout, settle=False):
    """Remember each attached dimension's FormatSpec and Arbitrary (called by open_drawing after the dimensions are
    placed); dimensions shown as text are left out.

    settle=True (dimsettle r1, the GUI's re-record a few seconds after opening): the restyle that re-record exists for
    only changes a dimension's number format, never its own text. A dimension whose text around the number (prefix,
    suffix) or whole-text override differs from what was recorded at open was edited by the user (a macro or a
    property edit makes no undo step, so the re-record could not tell) and keeps its open-time record, so Save As
    still sees the edit. Before, the edit was taken as the new baseline and silently not saved.
    Switch Mod/FreeWorks/SolidWorksFiles DimTextSettleKeepEdits (on)."""
    keep = settle and _settle_keeps()
    upper = keep and _upper_dims(doc)
    for d in layout.get("dimensions", []):
        obj = doc.getObject(d.get("object") or "")
        if obj is not None and obj.TypeId == "TechDraw::DrawViewDimension" and hasattr(obj, "FormatSpec"):
            spec, arb = obj.FormatSpec, bool(getattr(obj, "Arbitrary", False))
            if keep and "format_spec" in d and _text_edited(d["format_spec"], bool(d.get("arbitrary")), spec, arb, upper):
                continue
            d["format_spec"] = spec
            d["arbitrary"] = arb


def _upper_dims(doc):
    """dimsettle r2: True when the drawing's Document Properties say "All uppercase for dimensions and hole callouts"
    (drawdocprops restyles the text around the number to upper case in the GUI: that is not a user edit)."""
    try:
        from swstyle import drawdocprops
        return bool(dict(drawdocprops.defaults(), **drawdocprops.stored(doc)).get("upper_dims"))
    except Exception:
        return False


def _upper(spec):
    try:
        from swstyle import drawdocprops
        return drawdocprops._upper_spec(spec or "")
    except Exception:
        return (spec or "").upper()


def _settle_keeps():
    try:
        from .. import params
        return params().GetBool("DimTextSettleKeepEdits", True)
    except Exception:
        return True


def _text_edited(old_spec, old_arb, spec, arb, upper=False):
    """True when the dimension's own text changed between two records (not only its number format).
    upper (dimsettle r2): the drawing's "All uppercase for dimensions" is on, so the recorded text upper-cased the
    way Document Properties does it is not an edit either."""
    if old_arb or arb:
        return old_arb != arb or old_spec != spec
    old, new = split_spec(old_spec), split_spec(spec)
    if old is None or new is None:
        return False            # no single number format on one side: re-record as before
    if old != new and upper:
        up = split_spec(_upper(old_spec))
        if up is not None and up == new:
            return False
    return old != new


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
        if d.get("lost_code"):
            refused.append("dimension %s: its text holds a SOLIDWORKS symbol that is not shown here, and a change to it "
                           "is not saved yet" % name)
            continue
        frame = d.get("text_frame")
        if frame and d["arbitrary"]:
            refused.append("dimension %s: its text stands in place of the value, and a change to it is not saved yet" % name)
            continue
        if arb:
            if not spec.strip() or "\n" in spec:
                refused.append("dimension %s: its text must be one line of text" % name)
            elif _new_sign(spec, d["format_spec"]):
                refused.append("dimension %s: %s" % (name, _new_sign(spec, d["format_spec"])))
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
        if frame and any(frame):
            old, new = _inside(old, frame), _inside(new, frame)
            if old is None or new is None:
                refused.append("dimension %s: only the text right before and after its value can be saved with another "
                               "wording; the lines above and below, the brackets and the fit cannot yet" % name)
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
        elif _new_sign("".join(new), "".join(old)):
            refused.append("dimension %s: %s" % (name, _new_sign("".join(new), "".join(old))))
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
