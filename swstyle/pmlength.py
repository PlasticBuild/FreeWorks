# SPDX-License-Identifier: LGPL-2.1-or-later
"""Length fields in the part's unit, on every page.

SolidWorks shows every length, area and volume box of a PropertyManager in the document's unit (Document
Properties > Units): 0.394 in for a 10 mm default in an inch part, and a bare number typed there is in inches.
Many add-on pages make their boxes in millimetres (a plain QDoubleSpinBox with the suffix " mm"). This module goes
over the open page and gives each such box the part's unit for what it shows and what is typed; its value stays in
millimetres, so the page's own code (value(), setValue(), valueChanged, ranges) is unchanged.

A box made by FreeCAD itself (a Gui::QuantitySpinBox follows the schema already), a box the page already shows in
the part's unit (evaluate.unit_spin), slicer boxes (printing is in millimetres) and boxes marked "fw_keep_mm" are
left as they are. Angles stay in degrees, as SolidWorks' default.
"""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import math
import re
import weakref

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets, QtGui

INTERVAL = 250          # ms, while a page is open
DONE = "fw_length_unit"     # the unit factor a box was given (1.0: the part is in mm, nothing done)
KEEP = "fw_keep_mm"
# the suffix a box is made with -> the power of the length it holds
POWERS = {"mm": 1, "mm²": 2, "mm^2": 2, "mm2": 2, "mm³": 3, "mm^3": 3, "mm3": 3}
MARKS = {1: "", 2: "²", 3: "³"}
_UNITS = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "in": 25.4, "\"": 25.4, "ft": 304.8, "'": 304.8, "um": 0.001,
          "µm": 0.001, "μm": 0.001, "mil": 0.0254, "thou": 0.0254,
          "nm": 1e-6, "Å": 1e-7, "uin": 2.54e-5, "µin": 2.54e-5, "μin": 2.54e-5}
_NUM = re.compile(r"^\s*([+-]?(?:\d+(?:[.,]\d*)?|[.,]\d+)(?:[eE][+-]?\d+)?)\s*([A-Za-zµμÅ\"']*)\s*(²|³|\^?[23])?\s*$")
_state = {"timer": None}
# Editors in the 3D view are outside the PropertyManager widget tree.
_view_editors = weakref.WeakSet()


def watch_view_editor(editor):
    _view_editors.add(editor)


def _python_made(w):
    """A box made from Python: only its overrides reach Qt (a box made by FreeCAD's C++ is left alone)."""
    try:
        try:
            from shiboken6 import createdByPython
        except ImportError:
            from shiboken2 import createdByPython
        return bool(createdByPython(w))
    except Exception:
        return False


def unit(doc=None):
    """(symbol, mm) of the part's length unit."""
    try:
        from . import unitspage
        sym, mm = unitspage.length_unit(doc or App.ActiveDocument)
        return sym, float(mm)
    except Exception as _fw_err:
        _fw_log("pmlength:unit", _fw_err)
        return "mm", 1.0


def _power(suffix):
    return POWERS.get((suffix or "").strip())


def parse(text, sym, k, power=1):
    """A typed length in mm (mm², mm³): a bare number is in the part's unit, a unit typed after it is kept
    (25mm, 1in). None when it is no number."""
    t = (text or "").strip()
    shown = " " + sym + MARKS[power]
    # Only remove the separate Qt suffix. An inline "m" may be the last
    # letter of an explicit unit such as mm, cm or um in a metre document.
    if t.endswith(shown):
        t = t[:-len(shown)]
    m = _NUM.match(t)
    if m is None or (m.group(3) and m.group(3) not in (MARKS[power], str(power), "^" + str(power))):
        return None
    try:
        v = float(m.group(1).replace(",", "."))
    except ValueError:
        return None
    u = m.group(2)
    if u == "":
        f = k
    elif u.lower() in _UNITS or u in _UNITS:
        f = _UNITS.get(u, _UNITS.get(u.lower()))
    else:
        return None
    value = v * f ** power
    return value if math.isfinite(value) else None


_SCALAR = re.compile(r"[\d.,eE+*/^()\s-]+")
_LENGTH_TOKEN = re.compile(r"""(?:\d|[.,])\s*(?:[a-df-zA-DF-ZµμÅ][a-zA-ZµμÅ]*|["'])""")


def bare_terms(text, sym):
    """Give unitless addends the display unit, keeping multipliers scalar.

    In an inch field, 1/2+5mm means 17.7 mm but (1+2)*5mm means 15 mm.
    Delegate numeric evaluation and unit compatibility to FreeCAD.
    """
    if not _LENGTH_TOKEN.search(text) or not ("+" in text or "-" in text):
        return text

    def combine(parts):
        if len(parts) == 1 or not any(_LENGTH_TOKEN.search(t) for t in parts):
            return "".join(parts)
        for i in range(0, len(parts), 2):
            term = parts[i].strip()
            if term and _SCALAR.fullmatch(term):
                parts[i] = "(" + term + ")*1" + sym
        return "".join(parts)

    stack = []
    parts = [""]
    start = 0
    for i, ch in enumerate(text):
        if ch == "(":
            parts[-1] += text[start:i]
            stack.append(parts)
            parts = [""]
            start = i + 1
        elif ch == ")":
            if not stack:
                return text
            parts[-1] += text[start:i]
            inner = combine(parts)
            parts = stack.pop()
            parts[-1] += "(" + inner + ")"
            start = i + 1
        elif ch in "+-":
            j = i - 1
            while j >= 0 and text[j].isspace():
                j -= 1
            if j < 0 or text[j] in "+-*/^(" or (text[j] in "eE" and j and text[j-1] in "0123456789."):
                continue
            parts[-1] += text[start:i]
            parts.extend((ch, ""))
            start = i + 1
    if stack:
        return text
    parts[-1] += text[start:]
    return combine(parts)


def _skip(w):
    if w.property(KEEP):
        return True
    p = w
    while p is not None:
        try:
            if "slicer" in p.objectName().lower() or p.property(KEEP):
                return True
        except Exception:
            return True
        p = p.parentWidget()
    return False


def _sketch_number(value, places):
    """Keep up to eight decimals in sketch panels, padding to the document minimum."""
    text = _shown(value, max(places, 8), converted=True)
    if "." in text and places < 8:
        whole, fraction = text.split(".")
        fraction = fraction.rstrip("0").ljust(places, "0")
        text = whole + ("." + fraction if fraction else "")
    return text


def sketch_length(box, doc):
    """Use editable units so typing 25.4 mm never leaves a second fixed suffix."""
    box.setProperty("fw_sketch_length", True)
    box.setSuffix(" mm")
    convert(box, doc)


def convert(box, doc=None, precision=None):
    """Give one millimetre box the part's unit (once). True when it shows another unit now."""
    if box.property(DONE) is not None:
        return float(box.property(DONE)) != 1.0
    power = _power(box.suffix())
    if power is None or not _python_made(box) or _skip(box):
        return False
    doc = doc if doc is not None else App.ActiveDocument
    sym, k = unit(doc)
    box.setProperty(DONE, k)
    state = {"on": True, "power": power, "step": box.singleStep(), "dec": box.decimals()}
    real_set_suffix = box.setSuffix
    real_suffix = box.suffix
    # The Qt suffix survives Select All. Make the unit editable so
    # entering 6.35mm in an inch field cannot produce "6.35mmin".
    # Controls that store already-scaled values own their Qt suffix.
    compact = real_suffix() == "mm"
    editable = box.property("swmm") is None
    box._fw_length_doc = doc
    inline = bool(box.property("fw_inline_sizing"))
    typed = bool(box.property("fw_typed_length"))
    sketch = bool(box.property("fw_sketch_length"))
    bare = sketch and bool(box.property("fw_bare_units"))

    def fixed_suffix(p):
        if sketch or inline or typed or (p == 1 and editable):
            return ""
        return " " + sym + MARKS[p]

    def factor():
        return k ** state["power"]

    def mark():
        # pmvalues and pmunits read these: the box holds mm and shows the part's unit
        box.setProperty("fw_length_factor", factor() if state["on"] else 1.0)
        box.setProperty("fw_length_power", state["power"] if state["on"] else 0)

    # Keep the settings that produced the displayed text until it is
    # redrawn. Enter may arrive after a change but before the next poll.
    digits = _places(doc, "length", precision)

    def text_from_value(v):
        if not state["on"]:
            if real_suffix() in ANGLE_SUFFIXES:
                return _shown(v, angle_decimals(doc))
            return _shown(v, state["dec"])
        places = digits
        if sketch and state["power"] == 1:
            # Match the eight-place circle, arc and slot fields. A catalog
            # tolerance here truncated the last digit of converted lengths.
            text = _sketch_number(v / factor(), places)
            return text if bare else text + " " + sym
        if (inline or typed or box.property("fw_fine_length")) and state["power"] == 1:
            # A 0.0095 in and a 0.0110 in drill must not both read 0.01.
            # Keep the normal document minimum. In inch parts the wizard
            # shows at least four places, more for e.g. a 3/32 dowel.
            if inline and sym == "in":
                places = max(places, 4)
            places = fine_places(v, factor(), places)
        text = _shown(v / factor(), places, converted=True)
        if sketch:
            return text if bare else text + " " + sym
        if inline or typed:
            return text + sym
        if editable and state["power"] == 1:
            return text + ("" if compact and sym in ("mm", "in") else " ") + sym
        return text

    def read_length(text):
        if (sketch or typed or editable) and state["power"] == 1:
            from . import unitbox
            return unitbox.parse_length(text, sym, k)
        return parse(text, sym, k, state["power"])

    def value_from_text(text):
        if _unchanged(box, text, text_from_value):
            return box.value()          # the rounded text read back keeps the finer value (12.125 shown 12.13mm)
        if not state["on"]:
            t = text.strip()
            s = real_suffix().strip()
            if s and t.endswith(s):
                t = t[:-len(s)]
            try:
                return float(t.strip().replace(",", "."))
            except ValueError:
                return box.value()
        v = read_length(text)
        return box.value() if v is None else v

    def validate(text, pos):
        t = text
        s = real_suffix()
        if state["on"]:
            v = read_length(t)
        else:
            u = t.strip()
            if s.strip() and u.endswith(s.strip()):
                u = u[:-len(s.strip())]
            try:
                v = float(u.strip().replace(",", "."))
            except ValueError:
                v = None
        if v is None:
            return (QtGui.QValidator.Intermediate, text, pos)
        if v < box.minimum() - 1e-9 or v > box.maximum() + 1e-9:
            return (QtGui.QValidator.Intermediate, text, pos)
        return (QtGui.QValidator.Acceptable, text, pos)

    def set_suffix(s):
        p = _power(s)
        if p is None:                   # " %", "°": the box holds no length now
            if state["on"]:
                state["on"] = False
                box.setSingleStep(state["step"])
            mark()
            real_set_suffix(s)
            return
        shown = fixed_suffix(p)
        if state["on"] and state["power"] == p and real_suffix() == shown:
            return                      # a page setting " mm" again on each refresh: the text typed stays
        state["power"] = p
        if not state["on"]:
            state["on"] = True
            state["step"] = box.singleStep()
        box.setSingleStep(state["step"] * 0.1 * factor() if p == 1 and k != 1.0 else state["step"])
        mark()
        real_set_suffix(shown)

    _track_input(box)
    reselect = _number_selected(box)
    blocked = box.blockSignals(True)
    try:
        v = box.value()
        # A linked editor calls setValue in mm. Qt rounds that path to
        # decimals(), even if the sender and the displayed unit are finer.
        storage = state["dec"] + 2
        if editable and power == 1:
            storage = max(storage, 10)
        box.setDecimals(storage)
        box.textFromValue = text_from_value
        box.valueFromText = value_from_text
        box.validate = validate
        box.setSuffix = set_suffix
        mark()
        if power == 1 and k != 1.0:
            box.setSingleStep(state["step"] * 0.1 * k)    # 0.1 in a step, as 1 mm was
        real_set_suffix(fixed_suffix(power))
        box.setValue(v)
        if reselect:
            box.selectAll()
    finally:
        box.blockSignals(blocked)
    try:
        tip = box.toolTip()
        box.setProperty("fw_length_symbol", sym)
        if tip and "mm" in tip and sym not in tip:
            box.setToolTip(tip.replace(" mm", " " + sym))
    except Exception as _fw_err:
        _fw_log("pmlength:tip", _fw_err)
    def refresh(active=None, active_unit=None, precision=None, *, fresh=False):
        nonlocal sym, k, digits
        if not state["on"]:
            return
        # A feature dialog may still belong to a different open part.
        next_unit = getattr(box, "_sketch_unit_override", None) if sketch else None
        if not next_unit:
            next_unit = active_unit if doc is active and active_unit is not None else unit(doc)
        places = _places(doc, "length", precision)
        if next_unit == (sym, k) and places == digits:
            return
        edit = box.lineEdit()
        # A rejected hole size can remain visible after focus leaves the
        # field. Update the unit for its replacement without restoring the
        # last accepted value over the error.
        rejected = (typed and edit.isModified()
                    and validate(edit.text(), 0)[0] != QtGui.QValidator.Acceptable)
        if rejected or fresh:
            raw, cursor = edit.text(), edit.cursorPosition()
        elif (box.hasFocus() or bare) and edit.isModified():
            # Selected sketch parameters keep rejected text across Tab.
            # Replacing the selection starts in the new document unit.
            return
        value = box.value()
        digits = places
        sym, k = next_unit
        blocked = box.blockSignals(True)
        # Qt rewrites the editor on setSingleStep. Keep this transient
        # text away from textChanged listeners during a replacement.
        if fresh:
            quiet = edit.blockSignals(True)
        try:
            mark()
            box.setProperty(DONE, k)
            box.setProperty("fw_length_symbol", sym)
            power = state["power"]
            box.setSingleStep(state["step"] * (0.1 * k if power == 1 and k != 1.0 else 1.0))
            suffix = fixed_suffix(power)
            if real_suffix() != suffix:
                real_set_suffix(suffix)
            if rejected or fresh:
                if edit.text() != raw:
                    edit.setText(raw)
                edit.setCursorPosition(cursor)
                edit.setModified(True)
            elif not (box.specialValueText() and value == box.minimum()):
                # setValue rounds even an unchanged value to decimals().
                # Repaint only the text so a unit switch preserves e.g. 1/3 mm.
                selected = edit.hasSelectedText() and edit.selectedText() == edit.text()
                edit.setText(box.prefix() + text_from_value(value) + real_suffix())
                if selected:
                    box.selectAll()
        finally:
            if fresh:
                edit.blockSignals(quiet)
            box.blockSignals(blocked)

    if editable and power == 1:
        from . import unitbox

        empty = False

        def entered(text, replace):
            nonlocal empty
            # A partial number keeps its original scale until commit.
            # Replacing it or clearing and starting over is a new entry.
            fresh = bool(text) and (replace or empty)
            empty = not text
            if fresh and state["on"] and state["power"] == 1:
                refresh(fresh=True)

        unitbox.watch_input(box.lineEdit(), entered)

    box._refresh_document_units = refresh
    if sketch:
        box._refresh_sketch_units = refresh
    return True


ANGLE_SUFFIXES = ("°", " °", "deg", " deg")
ANGLE_DONE = "fw_angle_decimals"


def copy_units(source, other):
    """Link a second editor to a field whose stored values are millimeters."""
    suffix = source.suffix()
    if source.property("fw_length_power") != 1 and _power(suffix) != 1:
        other.setSuffix(suffix)
        return
    other.setSuffix(" mm")
    if other.property(DONE) is None:
        convert(other, getattr(source, "_fw_length_doc", None))
    if hasattr(other, "_refresh_document_units"):
        other._refresh_document_units()
        watch_view_editor(other)


def doc_length_text(mm, power=1, doc=None, places=None, sep=" ", with_unit=True):
    """T3/CG-1153: a length (area, volume) in the PART's unit and decimals, as SOLIDWORKS shows every readout.
    FreeCAD's UserString follows the live schema and autoscales (MKS writes 63.43 mm in a metre part)."""
    sym, k = unit(doc)
    n = min(8, length_decimals(doc)) if places is None else int(places)
    text = _shown(float(mm) / k ** power, n, converted=True)
    if not with_unit:
        return text
    return text + sep + sym + ("^%d" % power if power > 1 else "")


def length_decimals(doc=None):
    try:
        from . import unitspage
        return max(0, int(unitspage.length_decimals(doc)))
    except Exception:
        return 2


def angle_decimals(doc=None):
    try:
        from . import unitspage
        return max(0, int(unitspage.angle_decimals(doc)))
    except Exception:
        return 2


def _places(doc, kind, cache=None):
    """Read each part's display setting once per pass through open fields."""
    key = (id(doc), kind)
    if cache is not None and key in cache:
        return cache[key]
    n = min(5, angle_decimals(doc)) if kind == "angle" else min(8, length_decimals(doc))
    if cache is not None:
        cache[key] = n
    return n


_QUANTITY = re.compile(r"^(-?\d+(?:([.,])(\d+))?)(\s?)([^\d\s.,]+)$")


def halves_up(box, text):
    """The text of a FreeCAD quantity field with its number rounded as everywhere else on the page. FreeCAD rounds an
    exact half to the even digit: a depth of 10.125 read 10.12 in the box and 10.13 on its label. Display only, the
    field keeps its value; pmkeys.fc_text_back puts FreeCAD's own text back before the field reads it again."""
    m = _QUANTITY.match(text or "")
    if m is None:
        return text
    try:
        number, point, digits, gap, unit_text = m.groups()
        finest = places = len(digits or "")
        from . import unitspage
        if unit_text in ("°", "deg") and not box.property("fw_bare_units") and places == unitspage.decimals():
            # FreeCAD writes an angle with the Length decimals
            places = _places(App.ActiveDocument, "angle")
            finest = min(places, finest)
        value = float(box.property("rawValue")) / App.Units.Quantity("1 " + unit_text).Value
        new = _shown(value, places, converted=True)
        if abs(float(new) - float(number.replace(",", "."))) > 1.5 * 10 ** -finest:
            return text         # not this value's text
        return new.replace(".", point or ".") + gap + unit_text
    except Exception as _fw_err:
        _fw_log("pmlength.py:halves_up", _fw_err)
        return text


def fine_places(value, factor, minimum):
    """Keep tiny drills and fractional sizes distinct in boxes and tables."""
    for n in range(minimum, 8):
        if abs(round(value / factor, n) * factor - value) <= 5.01e-7:
            return n
    return 8


def _shown(v, dec, *, converted=False):
    """The value written to the document's decimals, rounded half up as SolidWorks shows it: a typed 12.125
    reads 12.13mm (Python's own rounding wrote 12.12) while the model keeps 12.125."""
    value = float(v)
    places = int(dec)
    scale = 10 ** places
    size = abs(value)
    scaled = size * scale
    if 0 <= places <= 8 and scaled < 2**40:
        # Dividing internal mm back into the document unit can put an
        # exact half one or two floating-point steps below its boundary.
        # 3/8 in -> 9.524999999999999 mm -> 0.37499999999999994 in.
        # Recognize only that boundary. It is safe to format the other
        # numbers directly since half-even and half-up differ only there.
        whole = int(scaled)
        if abs(scaled - whole - 0.5) < 0.001:
            midpoint = (whole + 0.5) / scale
            if size == midpoint or (converted and abs(size - midpoint) <= 2 * math.ulp(size)):
                value = math.copysign((whole + 1) / scale, value)
    else:
        # On very large dimensions a couple of floating-point steps
        # would be a visible fraction of the last place.
        from decimal import Decimal, ROUND_HALF_UP
        try:
            exact = Decimal(repr(value)).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
            return format(abs(exact) if not exact else exact, "f")
        except Exception:
            pass
    text = "%.*f" % (places, value)
    return text[1:] if text.startswith("-") and not text.strip("-0.") else text


def _number_selected(box):
    """The page gave this box the focus with its number selected, before the box was converted. The new text moves
    that selection to the unit: a 6 typed over 10.00mm then gave 10.006. The caller selects the number again."""
    edit = box.lineEdit()
    return edit.hasSelectedText() and edit.selectedText() in (edit.text(), box.cleanText())


def _track_input(box):
    # Qt resets isModified before it calls valueFromText on Return.
    # A deliberate re-entry of the displayed digits still counts as an edit.
    box._fw_entry = None
    box.lineEdit().textEdited.connect(lambda text: setattr(box, "_fw_entry", text))
    box.editingFinished.connect(lambda: setattr(box, "_fw_entry", None))


def _unchanged(box, text, text_from_value):
    """True when text is what the box shows for its own value: nothing was typed, so the value stays as it is."""
    try:
        if text == box._fw_entry:
            return False
        shown = text_from_value(box.value())
        return text.strip() in (shown.strip(), (box.prefix() + shown + box.suffix()).strip())
    except Exception:
        return False


# boxes a page already shows in the part's unit (evaluate.unit_spin, Plane offset...): only their decimals
SHOWN_UNITS = (" in", " cm", " m", " ft", " in²", " in³", " cm²", " cm³", " m²", " m³")


def convert_angle(box, doc=None, precision=None, *, sketch=False):
    """An angle box shows Document Properties > Units > Angle decimals (90.00°), its value as it is; a box a page
    already shows in the part's unit shows the Length decimals (it keeps its own finer value)."""
    if box.property(ANGLE_DONE) is not None or box.property(DONE) is not None:
        return False
    suffix = "deg" if sketch else box.suffix()
    if not sketch and (suffix not in ANGLE_SUFFIXES + SHOWN_UNITS or not _python_made(box) or _skip(box)):
        return False
    doc = doc if doc is not None else App.ActiveDocument
    n = _places(doc, "angle" if suffix in ANGLE_SUFFIXES else "length", precision)
    box.setProperty(ANGLE_DONE, n)
    if sketch:
        # The unit must be editable too. A fixed Qt suffix turns
        # Select All + 0.5rad into 0.5raddeg.
        box.setProperty("fw_inline_angle", True)
        box.setProperty("fw_sketch_angle", True)
    real_suffix = box.suffix
    selected = sketch and bool(box.property("fw_bare_units"))

    def text_from_value(v):
        if selected:
            # Selected-entity Parameters uses the degree sign. Avoid
            # displaying solver noise near a whole number of degrees.
            if abs(v - round(v)) <= 2.e-8:
                v = round(v)
            return _sketch_number(v, n) + "°"
        if sketch:
            return _shown(v, n) + "deg"
        now = real_suffix()
        if now in ANGLE_SUFFIXES:
            return _shown(v, n)
        if now in SHOWN_UNITS:
            return _shown(v, n)
        return QtCore.QLocale().toString(float(v), "f", box.decimals())   # the page turned it to another kind

    def number(text):
        if sketch:
            from . import unitbox
            return unitbox.parse(text, unit="deg")
        t = text.strip()
        for cut in (real_suffix().strip(), "°", "deg"):
            if cut and t.endswith(cut):
                t = t[:-len(cut)].strip()
        try:
            return float(t.replace(",", "."))
        except ValueError:
            return None

    def value_from_text(text):
        if _unchanged(box, text, text_from_value):
            return box.value()
        v = number(text)
        return box.value() if v is None else v

    def validate(text, pos):
        v = number(text)
        if v is None or v < box.minimum() - 1e-9 or v > box.maximum() + 1e-9:
            return (QtGui.QValidator.Intermediate, text, pos)
        return (QtGui.QValidator.Acceptable, text, pos)

    def refresh(active=None, active_unit=None, precision=None):
        nonlocal n
        suffix = "deg" if sketch else real_suffix()
        if suffix not in ANGLE_SUFFIXES + SHOWN_UNITS:
            return
        places = _places(doc, "angle" if suffix in ANGLE_SUFFIXES else "length", precision)
        if places == n or box.lineEdit().isModified():
            return
        n = places
        blocked = box.blockSignals(True)
        try:
            box.setProperty(ANGLE_DONE, n)
            value = box.value()
            if box.decimals() < n:
                box.setDecimals(n)
            box.setValue(value)
        finally:
            box.blockSignals(blocked)

    box._refresh_document_units = refresh
    _track_input(box)
    reselect = _number_selected(box)
    blocked = box.blockSignals(True)
    try:
        v = box.value()
        if box.decimals() < n:
            box.setDecimals(n)
        if sketch:
            box.setDecimals(max(10, box.decimals()))
        box.textFromValue = text_from_value
        box.valueFromText = value_from_text
        box.validate = validate
        box.setValue(v)
        box.setSuffix(real_suffix())        # the text again, with the decimals
        if reselect:
            box.selectAll()
    finally:
        box.blockSignals(blocked)
    return True


# a length written in a page's text: "12.50 mm", "0.5mm", "3 mm²" (not "mm" inside a word, not "(mm)")
_TEXT_LEN = re.compile(r"(?<![\w.])(-?\d+(?:[.,]\d+)?)(\s?)mm(²|³|\^2|\^3)?(?![\w(])")
_TEXT_CHAIN = re.compile(r"(?<![\w.])((?:-?\d+(?:\.\d+)?\s*[x×]\s*)+-?\d+(?:\.\d+)?|"
                         r"-?\d+(?:\.\d+)?\s*,\s*-?\d+(?:\.\d+)?\s*,\s*-?\d+(?:\.\d+)?)(\s?)mm(?![\w(²³^/])")
_NUMBER_IN = re.compile(r"-?\d+(?:\.\d+)?")
SHOWN = "fw_length_text"        # the text a label shows after its lengths were put in the part's unit
_TEXT_POWERS = {None: 1, "": 1, "²": 2, "^2": 2, "³": 3, "^3": 3}


def convert_text(text, sym, k, places=None):
    """The lengths in a text in the part's unit: "Belt length: 254.00 mm" -> "Belt length: 10.000 in"."""
    if not text or "mm" not in text or k == 1.0:
        return text

    if places is None:
        places = length_decimals()

    def one(m):
        try:
            v = float(m.group(1).replace(",", "."))
        except ValueError:
            return m.group(0)
        power = _TEXT_POWERS.get(m.group(3), 1)
        return _shown(v / k ** power, places, converted=True) + (m.group(2) or " ") + sym + MARKS[power]
    def chain(m):
        # "20 x 30 x 5 mm", "1.000, 2.000, 3.000 mm": each number of the list is a length
        nums = _NUMBER_IN.findall(m.group(1))
        out = m.group(1)
        parts = _NUMBER_IN.split(m.group(1))
        res = []
        for i, piece in enumerate(parts):
            res.append(piece)
            if i < len(nums):
                res.append(one(_TEXT_LEN.match(nums[i] + " mm")).rsplit(" ", 1)[0])
        return "".join(res) + m.group(2) + sym
    text = _TEXT_CHAIN.sub(chain, text)
    return _TEXT_LEN.sub(one, text)


def _layout_safe():
    """itemat-safe r1 switch: Mod/FreeWorks LayoutItemSafe (default on). Off = the old itemAt reads."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("LayoutItemSafe", True)
    except Exception:
        return True


def _label_row_box(label):
    """The box a form row puts beside a "Margin (mm)" label, when it is a plain number box with no unit."""
    p = label.parentWidget()
    lay = p.layout() if p is not None else None
    if not isinstance(lay, QtWidgets.QFormLayout):
        return None
    if _layout_safe():
        # itemat-safe r1: find the row by the label itself and read the field through pmfields, so no QLayoutItem
        # wrapper is kept over FreeCAD's form (it rebuilds forms when a page changes mode; a kept item can alias)
        row, role = lay.getWidgetPosition(label)
        if row < 0 or role != QtWidgets.QFormLayout.LabelRole:
            return None
        from .pmfields import _forget
        f = lay.itemAt(row, QtWidgets.QFormLayout.FieldRole)
        w = f.widget() if f is not None else None
        _forget(f)
        del f
        if isinstance(w, QtWidgets.QDoubleSpinBox) and not w.suffix().strip() and _python_made(w):
            return w
        return None
    for r in range(lay.rowCount()):
        it = lay.itemAt(r, QtWidgets.QFormLayout.LabelRole)
        if it is not None and it.widget() is label:
            f = lay.itemAt(r, QtWidgets.QFormLayout.FieldRole)
            w = f.widget() if f is not None else None
            if isinstance(w, QtWidgets.QDoubleSpinBox) and not w.suffix().strip() and _python_made(w):
                return w
    return None


def sweep_text(root, doc=None, precision=None):
    """The page's own labels in the part's unit: lengths written in them, and a "(mm)" row label whose box has no
    unit (the box takes the unit after it, the label drops it). The number of labels changed."""
    sym, k = unit(doc)
    if root is None:
        return 0
    previous = root.property("fw_result_label_unit")
    places = _places(doc, "length", precision) if k != 1.0 else None
    changed = previous is not None and (
        previous != sym or root.property("fw_result_label_places") != places)
    if not changed and k == 1.0:
        return 0
    if previous is None or changed:
        root.setProperty("fw_result_label_unit", sym)
        root.setProperty("fw_result_label_places", places)
    n = 0
    for label in root.findChildren(QtWidgets.QLabel):
        try:
            text = label.text()
            if not text or (not changed and "mm" not in text) or label.property(KEEP):
                continue
            saved = label.property(SHOWN)
            source = _original_text(text, saved) if changed else text
            if "mm" not in source or not _python_made(label) or _skip(label):
                continue
            if not changed and _same_result(text, saved):
                continue
            new = source
            for tag in (" (mm)", "(mm)", " [mm]"):
                if tag in new:
                    box = _label_row_box(label)
                    if box is not None and box.property(DONE) is None:
                        box.setSuffix(" mm")
                        convert(box, doc)
                        new = new.replace(tag, "")
                    break
            source = new
            new = convert_text(source, sym, k, places)
            label.setProperty(SHOWN, [source, new])
            if new != text:
                label.setText(new)
                n += 1
        except RuntimeError:
            continue
        except Exception as _fw_err:
            _fw_log("pmlength:text", _fw_err)
    return n


_ITEM_SHOWN = int(QtCore.Qt.UserRole) + 0x6d6d      # an item's text after its lengths were put in the part's unit


def _same_result(text, saved):
    return isinstance(saved, (list, tuple)) and len(saved) == 2 and text == saved[1]


def _original_text(text, saved):
    # Keep the source in millimeters. Never convert a rounded inch value
    # back, or overwrite a measurement the tool has since replaced.
    return saved[0] if _same_result(text, saved) else text


def _item_text(item, col, sym, k, changed=False, places=None):
    """One read-only cell or tree row: its lengths in the part's unit (a cell one types in is left to its page)."""
    text = item.text(col) if col is not None else item.text()
    if not text or (not changed and "mm" not in text):
        return 0
    saved = item.data(col, _ITEM_SHOWN) if col is not None else item.data(_ITEM_SHOWN)
    if not changed and _same_result(text, saved):
        return 0
    source = _original_text(text, saved)
    if "mm" not in source or item.flags() & QtCore.Qt.ItemIsEditable:
        return 0
    new = convert_text(source, sym, k, places)
    if col is not None:
        item.setData(col, _ITEM_SHOWN, [source, new])
        if new != text:
            item.setText(col, new)
    else:
        item.setData(_ITEM_SHOWN, [source, new])
        if new != text:
            item.setText(new)
    return int(new != text)


def _cells(view):
    """Yield each item with its text column, including folded tree branches."""
    if isinstance(view, QtWidgets.QTableWidget):
        columns = range(view.columnCount())
        for r in range(view.rowCount()):
            for c in columns:
                item = view.item(r, c)
                if item is not None:
                    yield item, None
    elif isinstance(view, QtWidgets.QTreeWidget):
        columns = range(view.columnCount())
        it = QtWidgets.QTreeWidgetItemIterator(view)
        while it.value() is not None:
            item = it.value()
            for c in columns:
                yield item, c
            it += 1
    else:
        for r in range(view.count()):
            yield view.item(r), None


class _ResultChanges(QtCore.QObject):
    """Observe the model. Tools often mute the view while replacing rows."""

    def __init__(self, view):
        super().__init__(view)
        self.dirty = True
        model = view.model()
        for signal in (model.dataChanged, model.rowsInserted,
                       model.columnsInserted, model.modelReset):
            signal.connect(self.invalidate)

    @QtCore.Slot()
    def invalidate(self):
        self.dirty = True


def sweep_items(root, doc=None, precision=None):
    """Read-only result tables and lists on the page (Clearance, DFMXpress, Costing...) in the part's unit."""
    sym, k = unit(doc)
    if root is None or (k == 1.0 and not root.property("fw_result_has_items")):
        return 0
    n = 0
    places = None
    for view in root.findChildren(QtWidgets.QAbstractItemView):
        try:
            if not _python_made(view) or _skip(view) or not view.isVisible():
                continue
            if not isinstance(view, (QtWidgets.QTableWidget, QtWidgets.QTreeWidget, QtWidgets.QListWidget)):
                continue
            # Read the owning document once per pass, not for every
            # measurement in a table. Precision can change without units.
            if places is None and k != 1.0:
                places = _places(doc, "length", precision)
            previous = view.property("fw_result_item_unit")
            changed = previous is not None and (
                previous != sym or view.property("fw_result_item_places") != places)
            if not changed and k == 1.0:
                continue
            updates = getattr(view, "_fw_result_changes", None)
            if not changed and updates is not None and not updates.dirty:
                continue
            if previous is None or changed:
                root.setProperty("fw_result_has_items", True)
                view.setProperty("fw_result_item_unit", sym)
                view.setProperty("fw_result_item_places", places)
            # Display formatting must not trigger a page's edit handler.
            blocked = view.blockSignals(True)
            try:
                cells = _cells(view)
                if view.isSortingEnabled():
                    # setText can move a row immediately. Take the original
                    # item references before converting the first cell.
                    cells = list(cells)
                for item, column in cells:
                    n += _item_text(item, column, sym, k, changed, places)
                if updates is None:
                    updates = view._fw_result_changes = _ResultChanges(view)
                # The writes above also emit dataChanged. Mark clean only
                # after every cell has been visited successfully.
                updates.dirty = False
            finally:
                view.blockSignals(blocked)
        except RuntimeError:
            continue
        except Exception as _fw_err:
            _fw_log("pmlength:items", _fw_err)
    return n


def sweep(root, doc=None, precision=None):
    """Every millimetre box under root in the part's unit, and the lengths its labels write. The number of boxes and
    labels changed."""
    if root is None:
        return 0
    n = 0
    active_unit = None
    if precision is None:
        precision = {}
    for box in root.findChildren(QtWidgets.QDoubleSpinBox):
        try:
            refresh = getattr(box, "_refresh_document_units", None)
            if refresh is not None:
                if active_unit is None:
                    active_unit = unit(doc)
                refresh(doc, active_unit, precision)
            elif box.property(DONE) is None and convert(box, doc, precision):
                n += 1
            elif box.property(ANGLE_DONE) is None and convert_angle(box, doc, precision):
                n += 1
        except RuntimeError:
            continue
        except Exception as _fw_err:
            _fw_log("pmlength:sweep", _fw_err)
    return n + sweep_text(root, doc, precision) + sweep_items(root, doc, precision)


def _roots():
    out = []
    try:
        from . import pmnogrey
        if Gui.Control.activeDialog():
            out.append(pmnogrey.task_view())
        out.append(pmnogrey.tool_page())
    except Exception as _fw_err:
        _fw_log("pmlength:roots", _fw_err)
    try:
        for w in QtWidgets.QApplication.topLevelWidgets():
            if isinstance(w, QtWidgets.QDialog) and w.isVisible() and _python_made(w):
                out.append(w)       # the add-on's own dialogs (Curve File, Modify...)
    except Exception as _fw_err:
        _fw_log("pmlength:dialogs", _fw_err)
    return [r for r in out if r is not None]


def _tick():
    doc = App.ActiveDocument
    precision = {}
    try:
        if doc is not None:
            for r in _roots():
                sweep(r, doc, precision)
        if _view_editors:
            display = None
            for editor in tuple(_view_editors):
                try:
                    if doc is None and not getattr(editor, "_refresh_without_document", False):
                        continue
                    if editor.isVisible():
                        if display is None and doc is not None:
                            display = unit(doc)
                        editor._refresh_document_units(doc, display, precision)
                except RuntimeError:
                    _view_editors.discard(editor)  # destroyed viewport
    except Exception as _fw_err:
        _fw_log("pmlength:tick", _fw_err)


def refresh_open_units():
    """A unit choice must reach open panels before the next key press."""
    if _state["timer"] is not None:
        _tick()


def install():
    if _state["timer"] is not None:
        return
    t = QtCore.QTimer(Gui.getMainWindow())
    t.setInterval(INTERVAL)
    t.timeout.connect(_tick)
    t.start()
    _state["timer"] = t
