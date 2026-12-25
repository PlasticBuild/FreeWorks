# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' number boxes take a value typed with its unit or as arithmetic: "1in" in a
millimetre box is 25.4 mm, "2*15" is 30, "0.5rad" in an angle box is 28.65 deg. Qt's QDoubleSpinBox
takes digits only, so the PropertyManager pages use this one: the same box, with a unit-aware
validator. A box's unit comes from its suffix (" mm", "°" or " deg"); a box without one takes
arithmetic only."""
import math
import re
from functools import lru_cache

import FreeCAD as App
from PySide import QtGui, QtWidgets

_CHARS = re.compile(r"[0-9.,\s+\-*/^()a-zA-Z°\"'µ]*")


def _units_of(suffix):
    s = (suffix or "").strip()
    if s == "mm":
        return "mm"
    if s in ("°", "deg"):
        return "deg"
    return None


def parse(text, suffix="", unit=None, *, bare_scale=1.0):
    """Value in the box's unit, or None. Scale only numbers with no explicit unit."""
    t = (text or "").strip()
    s = (suffix or "").strip()
    if (unit or _units_of(suffix)) != "mm" and _incompatible_sum(t, None):
        return None
    if s and t.endswith(s):
        t = t[:-len(s)].strip()
    if not t:
        return None
    if (unit or _units_of(suffix)) == "mm" and (not t.isascii() or "+" in t or "-" in t or "^" in t):
        t = length_text(t)
        if not t:
            return None
        if "Å" in t or "µin" in t:
            from .pmunits import native_lengths
            try:
                t = native_lengths(t)
            except ValueError:
                return None
    t = t.replace(",", ".") if t.count(",") == 1 and "." not in t else t
    # FreeCAD accepts 1/2 in but not a mixed fraction. Apply the sign
    # to the entire number before asking FreeCAD to convert its unit.
    mixed = re.fullmatch(r'([+-]?)([0-9]+)\s+([0-9]+)\s*/\s*([0-9]+)\s*([a-zA-Z°"\'µ]*)', t)
    if mixed:
        sign, whole, numerator, denominator, units = mixed.groups()
        try:
            number = int(whole) + int(numerator) / int(denominator)
        except (ValueError, ZeroDivisionError, OverflowError):
            return None
        t = sign + format(number, ".16g") + units
    try:
        q = App.Units.Quantity(t)
    except Exception:
        return None
    if not math.isfinite(q.Value):
        return None
    if q.Unit == App.Units.Unit():
        value = float(q.Value) * bare_scale
        return value if math.isfinite(value) else None
    unit = unit or _units_of(suffix)
    if unit is None:
        return None
    try:
        return float(q.getValueAs(unit))
    except Exception:
        return None


def sketch_unit(sketch=None):
    """Return the owning document's symbol and millimetres per displayed length."""
    from . import pmlength
    return pmlength.unit(getattr(sketch, "Document", None))


def watch_input(edit, callback):
    """Report a new entry even when Qt replaces a selection in a single edit."""
    # textEdited sees the new text before selectionChanged reports the
    # cleared selection. Retain the *previous* selection for this signal.
    selected = False

    def selection():
        nonlocal selected
        try:
            selected = edit.hasSelectedText() and edit.selectedText() == edit.text()
        except RuntimeError:        # the page closed: Qt drops the selection while it deletes the box
            selected = False

    def edited(text):
        nonlocal selected
        replace = selected
        selected = False
        callback(text, replace)

    selection()
    edit.selectionChanged.connect(selection)
    edit.textEdited.connect(edited)


def bind_sketch_unit(edit, sketch):
    """Keep the starting unit for a partial edit, rebind on full replacement."""
    def started(text, replace):
        if text and (replace or getattr(edit, "_fw_input_unit", None) is None):
            edit._fw_input_unit = sketch_unit(sketch)

    def changed(text):
        if not text or not edit.isModified():
            edit._fw_input_unit = None

    watch_input(edit, started)
    edit.textChanged.connect(changed)
    edit.editingFinished.connect(lambda: changed(edit.text()))


def sketch_length(edit, sketch=None):
    sym, factor = getattr(edit, "_fw_input_unit", None) or sketch_unit(sketch)
    return parse_length(edit.text(), sym, factor)


_LENGTH_MARKS = str.maketrans({"㎜": "mm", "㎝": "cm", "㎛": "µm", "㎚": "nm",
                              "″": '"', "”": '"', "′": "'", "’": "'", "−": "-",
                              "⁄": "/", "μ": "µ"})
_VULGAR = re.compile(r"""([+-]?)([0-9]*)\s*([¼½¾⅐-⅞])\s*([A-Za-zµÅ"']*)""")


_UNIT_NAME = r"""(?:[A-Za-zµÅ°]+|["'])"""
_UNIT_FACTOR = _UNIT_NAME + r"(?:\s*\^\s*[+-]?\s*[0-9]+)?"
_TYPED_UNIT = re.compile(
    r"(?:^|(?<=[0-9.)¼½¾⅐-⅞*/+-]))\s*(" + _UNIT_FACTOR +
    r"(?:\s*[*/]\s*" + _UNIT_FACTOR + r")*)"
)
_FACTOR = re.compile(r"([*/]?)\s*(" + _UNIT_NAME + r")(?:\s*\^\s*([+-]?)\s*([0-9]+))?")
_UNSAFE_POWER = re.compile(r"""(?<=[a-zA-ZµÅ°'")])\s*\^(?!\s*[+-]?\s*[0-9](?![0-9.,eE]|\s*\^))""")


@lru_cache(maxsize=128)
def _literal_kind(suffix):
    """Compare unit factors without passing unchecked powers to the kernel."""
    from . import pmlength
    powers = {}
    for op, symbol, sign, exponent in _FACTOR.findall(suffix):
        if symbol in ("dm", "km", "yd", "mi") or symbol in pmlength._UNITS or symbol.lower() in pmlength._UNITS:
            kind = "length"
        elif symbol in ("deg", "rad", "°"):
            kind = "angle"
        elif symbol in ("kg", "g", "mg", "ug", "µg", "lb", "oz", "t"):
            kind = "mass"
        elif symbol in ("s", "ms", "min", "h"):
            kind = "time"
        else:
            kind = symbol
        power = int(exponent or "1")
        if (op == "/") != (sign == "-"):
            power = -power
        powers[kind] = powers.get(kind, 0) + power
    dims = tuple(sorted((k, n) for k, n in powers.items() if n))
    return dims[0][0] if len(dims) == 1 and dims[0][1] == 1 else dims


def _incompatible_sum(text, expected="length"):
    """Check literal unit powers and sums, not general equation definitions."""
    # Windows 26.3 can terminate on an oversized unit exponent even
    # without addition. Limit typed unit powers to a single digit.
    if not text.isascii():
        text = text.translate(_LENGTH_MARKS)
    if "^" in text and _UNSAFE_POWER.search(text):
        return True
    if "+" not in text and "-" not in text:
        return False
    if "²" in text or "³" in text:
        return True
    # Adding unlike dimensions can exit the process inside Quantity.
    # Use the first literal as the reference in a generic editor.
    for match in _TYPED_UNIT.finditer(text):
        suffix = match[1]
        if suffix in ("e", "E") and re.match(r"[+-]?[0-9]", text[match.end():]):
            continue
        if len(suffix) > 128:
            return True
        kind = _literal_kind(suffix)
        if expected is None:
            expected = kind
        elif kind != expected:
            return True
    return False


def length_text(text):
    """Normalize common pasted length symbols before Quantity sees them.

    The kernel can silently stop at an unknown character. In an inch
    sketch that turned 63.43㎜ into 63.43 inches. Do not normalize all
    Unicode indiscriminately: 1½ must not turn into 11/2.
    """
    if text.isascii():
        return None if _incompatible_sum(text) else text
    t = text.translate(_LENGTH_MARKS).strip()
    mixed = _VULGAR.fullmatch(t)
    if mixed:
        import unicodedata
        sign, whole, fraction, unit = mixed.groups()
        try:
            value = int(whole or "0") + unicodedata.numeric(fraction)
        except (ValueError, OverflowError):
            return None
        t = sign + format(value, ".16g") + unit
    t = re.sub(r"\s+", " ", t)
    if not re.sub(r"(?:Å|µm|µin)\b", "", t).isascii():
        return None
    return None if _incompatible_sum(t) else t


_SIZE_TOKEN = re.compile(
    r"([+*/()-])|"
    r"((?:[0-9]+\s+)?[0-9]+\s*/\s*[0-9]+(?=\s*[a-df-zA-DF-ZµÅ\"'])|"
    r"(?:[0-9]+(?:[.,][0-9]*)?|[.,][0-9]+)(?:[eE][+-]?[0-9]+)?)"
    r"\s*([a-zA-ZµÅ]+|[\"'])?"
)


def _scaled_length(text, factor):
    """Quantity accepts 63.43/2 mm but rejects 63.43 mm / 2.

    Limit this fallback to short numeric calculations. Track the length
    dimension, so a multiplier stays scalar and a bare addend follows
    the document units. A fraction like 1/2 in is one measurement.
    """
    from . import pmlength
    if len(text) > 256 or not ("*" in text or "/" in text):
        return None
    tokens = []
    pos = 0
    while pos < len(text):
        if text[pos].isspace():
            pos += 1
            continue
        match = _SIZE_TOKEN.match(text, pos)
        if not match:
            return None
        pos = match.end()
        op, number, unit = match.groups()
        if op:
            tokens.append(op)
            continue
        scale = pmlength._UNITS.get(unit.lower() if unit != "Å" else unit) if unit else 1.
        # Decimal literals already matched the grammar above. Avoid a
        # second and third trip through Quantity on every keystroke.
        value = parse(number) if "/" in number else float(number.replace(",", "."))
        if scale is None or value is None or not math.isfinite(value):
            return None
        tokens.append((value * scale, bool(unit)))

    # Read sums and products in order, with parentheses and unary signs.
    tokens.reverse()
    priority = {"+": 1, "-": 1, "*": 2, "/": 2}

    def read(level):
        term = tokens.pop()
        if term == "(":
            a, length = read(1)
            if tokens.pop() != ")":
                raise ValueError
        elif term in ("+", "-"):
            a, length = read(3)
            if term == "-":
                a = -a
        elif isinstance(term, tuple):
            a, length = term
        else:
            raise ValueError
        while tokens and priority.get(tokens[-1], 0) >= level:
            op = tokens.pop()
            b, other = read(priority[op] + 1)
            if op in ("+", "-"):
                if length != other:
                    if length:
                        b *= factor
                    else:
                        a *= factor
                a = a + b if op == "+" else a - b
            elif other and (length or op == "/"):
                raise ValueError  # area, ratio or inverse length
            else:
                a = a * b if op == "*" else a / b
            length = length or other
        return a, length

    try:
        result, length = read(1)
    except (ArithmeticError, IndexError, ValueError):
        return None
    return result if not tokens and length and math.isfinite(result) else None


def parse_length(text, symbol, factor):
    """Convert a plain sketch length or a mixed-unit expression to millimetres."""
    from . import pmlength
    text = length_text(text or "")
    if not text:
        return None
    simple = pmlength.parse(text, symbol, factor)
    if simple is not None:
        return simple
    if "Å" in text or "µin" in text or "uin" in text:
        from .pmunits import native_lengths
        try:
            text = native_lengths(text)
        except ValueError:
            return None
    if "Å" in text or "µ" in text.replace("µm", ""):
        return None
    result = parse(pmlength.bare_terms(text, symbol), unit="mm", bare_scale=factor)
    if result is None and pmlength._LENGTH_TOKEN.search(text):
        return _scaled_length(text, factor)
    return result


def _state(r):
    return r[0] if isinstance(r, (tuple, list)) else r


class UnitSpinBox(QtWidgets.QDoubleSpinBox):
    """QDoubleSpinBox that also takes "1in", "25.4mm", "2*15", "90deg"."""

    def _value_of(self, text):
        return parse(text, self.suffix())

    def validate(self, text, pos):
        suffix = self.suffix()
        body = text[:-len(suffix)] if suffix and text.endswith(suffix) else text
        # Qt trims the space after a whole number. During typing that
        # silently turns 1 1/2 in into 11/2 in. Keep the original buffer.
        if re.match(r"^\s*[+-]?[0-9]+\s", body):
            r = (QtGui.QValidator.Intermediate, text, pos)
        else:
            r = super().validate(text, pos)
            if _state(r) == QtGui.QValidator.Acceptable:
                return r
        v = self._value_of(text)
        if v is not None and self.minimum() <= v <= self.maximum():
            return (QtGui.QValidator.Acceptable, text, pos)
        if _CHARS.fullmatch(text or ""):
            return (QtGui.QValidator.Intermediate, text, pos)
        return r

    def valueFromText(self, text):
        v = self._value_of(text)
        if v is not None:
            return v
        return super().valueFromText(text)

    def textFromValue(self, value):
        """Two decimals as SolidWorks writes them ("10.00mm"); more only when the value has them (12.125mm)."""
        text = super().textFromValue(value)
        try:
            from .pmspin import trim
            return trim(text, self.locale().decimalPoint())
        except Exception:
            return text
