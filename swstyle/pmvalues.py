# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' value fields in the PropertyManager, on every page.

- The wheel, the arrows and the Up/Down keys step by the System Options increment (optionsextras);
  with Ctrl the step is ten times that (Qt already does it), with Alt a tenth of it (SolidWorks'
  "Alt divides the increment by 10"): this module adds the Alt case.
- Units and arithmetic typed into a field: FreeCAD's quantity boxes already take "10in", "10 in",
  "10+5" and "2*5mm+1in"; FreeWorks' own pages use plain QDoubleSpinBox fields, which refused
  them. Here every plain field takes the same text (evaluated as a FreeCAD quantity in the
  field's unit) on Enter or when the focus leaves.
- "=" at the start of a field starts an equation, as in SolidWorks: the field keeps the text and
  a list drops down with the part's Global Variables (Tools > Equations), the functions and the
  constants; a click or Enter on an entry puts its "name" into the text; Enter on the field links
  the value to the equation (a FreeCAD expression on the property) and the field shows the result
  with "Σ" in front, as SolidWorks shows a dimension driven by an equation. FreeCAD's own formula
  dialog no longer opens for "=".

install(view) is idempotent; propertymanager runs it on every refresh of the panel.
"""
from . import editobj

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
import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets

from . import equations, icons, pmmessage

Qt = QtCore.Qt
DONE = "swstyle_values"
EQ = "sweq"                     # the field shows an equation's result ("Σ" in front)
MARK = "Σ "

FUNCTIONS = ["sin()", "cos()", "tan()", "asin()", "acos()", "atan()", "atan2(;)", "sqrt()", "abs()",
             "exp()", "ln()", "log()", "pow(;)", "min(;)", "max(;)", "round()", "floor()", "ceil()", "mod(;)"]
CONSTANTS = ["pi", "e"]

# FreeCAD's task panel fields and the property each one drives (for the equation link)
NATIVE = {"lengthEdit": "Length", "lengthEdit2": "Length2", "offsetEdit": "Offset",
          "taperEdit": "TaperAngle", "taperEdit2": "TaperAngle2",
          "revolveAngle": "Angle", "revolveAngle2": "Angle2",
          "Value": "Thickness", "thicknessEdit": "Thickness",
          "Diameter": "Diameter", "Depth": "Depth", "ThreadDepth": "ThreadDepth",
          "spinboxValue": "Value"}


def _alive(widget):
    try:
        widget.objectName()
        return True
    except RuntimeError:
        return False


def _whole(widget):
    """False while a field is being taken down (its panel closing): Qt has already run the line edit's and
    the spin box's own destructors and only the QWidget part is left, so reading its text would crash."""
    try:
        return widget is not None and widget.metaObject().className() not in ("QWidget", "QObject")
    except RuntimeError:
        return False


def _is_quantity(box):
    return box.inherits("Gui::QuantitySpinBox")


def _value(box):
    if _is_quantity(box):
        return float(box.property("rawValue") or 0.0)
    return float(box.value())


def _set_value(box, v):
    if _is_quantity(box):
        box.setProperty("rawValue", float(v))
    else:
        box.setValue(float(v))


def _step(box):
    if _is_quantity(box):
        return float(box.property("singleStep") or 1.0)
    return float(box.singleStep())


def _factor(box):
    """mm per unit shown: a millimetre box shown in the part's unit (pmlength) holds mm, shows inches."""
    try:
        return float(box.property("fw_length_factor") or 1.0)
    except Exception:
        return 1.0


def _terms(box, text):
    """A sum typed in a box shown in the part's unit: its bare terms in that unit ("10+5mm" in an inch part is
    10 in + 5 mm, as SolidWorks reads it); else the text as typed."""
    if _unit(box) != "mm" or box.property("fw_length_power") not in (None, 1):
        return text
    try:
        from . import pmlength
        return pmlength.bare_terms(text, str(box.property("fw_length_symbol") or "mm"))
    except Exception as _fw_err:
        _fw_log("pmvalues.py:terms", _fw_err)
        return text


def _evaluate_in(box, text):
    """evaluate() for a box: a sum's bare terms in the unit the box shows; a sum of numbers only ("10/2+1") in it."""
    # Products and quotients of bare numbers carry no unit token. Their
    # result is in the displayed length unit, even if _terms did nothing.
    if (_factor(box) != 1.0 and box.property("fw_length_power") == 1 and
            all(c in "0123456789.eE,+-*/^() " for c in text)):
        return evaluate(text, _unit(box)) * _factor(box)
    t = _terms(box, text)
    if t == text:
        return evaluate(text, _unit(box))
    try:
        return evaluate(t, _unit(box))
    except ValueError:
        if any(c.isalpha() for c in text.replace("e", "").replace("E", "")):
            raise
        return evaluate(text, _unit(box)) * _factor(box)       # numbers only: the result is in the unit shown


def _unit(box):
    """The unit a plain field shows ("mm", "deg", "%", ""), from its suffix."""
    if box.property("fw_inline_angle"):
        return "deg"
    if box.property("fw_length_power") == 1:
        return "mm"         # it shows the part's unit but holds mm: a typed "1in" becomes 25.4
    suffix = box.suffix().strip() if hasattr(box, "suffix") else ""
    return {"°": "deg"}.get(suffix, suffix)


def evaluate(text, unit):
    """A typed value, with units or arithmetic, as a number in unit ("10in" -> 254 for mm);
    raises ValueError when the text is no quantity."""
    if unit in ("mm", "in", "m", "cm", "ft") and (not text.isascii() or "+" in text or "-" in text):
        from . import unitbox
        text = unitbox.length_text(text)
        if not text:
            raise ValueError("Invalid length")
    q = _quantity(text)
    if unit in ("mm", "deg", "in", "m", "cm", "ft"):
        if q.Unit == App.Units.Unit():   # a plain number: already in the field's unit
            return float(q.Value)
        try:
            return float(q.getValueAs(unit))
        except Exception as error:
            raise ValueError(str(error))
    return float(q.Value)


def value_for(box, text):
    """The box's value for a typed text. A length field in the document's units (filletpm's,
    value in mm) reads a bare number in the document's unit, as its own parse does."""
    if box.property("fw_length_power") == 1 and not box.suffix():
        from . import unitbox
        text = unitbox.length_text(text)
        if not text:
            raise ValueError("Invalid length")
        value = unitbox.parse_length(text, box.property("fw_length_symbol"), _factor(box))
        if value is not None:
            return value
        if box.property("fw_sketch_length") and "/" in text:
            from . import pmlength
            if pmlength._LENGTH_TOKEN.search(text):
                # Do not let FocusOut reinterpret a dimensionless ratio
                # such as 1 in / 2 in as a length in millimetres.
                q = _quantity(_terms(box, text))
                if q.Unit != App.Units.Length or not math.isfinite(q.Value):
                    raise ValueError("Enter a length.")
                return float(q.Value)
    if getattr(box, "_fw_scalar", False) or getattr(box, "_fw_density", False):
        # These controls have no Qt suffix. Use their own units and
        # checks, including kg/m³ instead of the kernel's kg/mm³.
        value = box.parse(text)
        if value is None:
            raise ValueError(box._invalid_example)
        return value
    if hasattr(box, "text_of") and hasattr(box, "parse"):
        value = box.parse(text)
        if value is None:
            raise ValueError("Invalid length")
        return value
    return _evaluate_in(box, text)


def _quantity(text):
    """The typed text as a FreeCAD quantity (units and arithmetic); ValueError when it is none."""
    text = text.strip()
    if not text:
        raise ValueError("empty")
    from . import unitbox
    if unitbox._incompatible_sum(text, None):
        raise ValueError("Incompatible units")
    if "Å" in text or "in" in text:
        from .pmunits import native_lengths
        text = native_lengths(text)
    q = None
    try:
        q = App.Units.Quantity(text.replace("°", " deg"))
    except Exception:
        # arithmetic ("10+5", "2*5mm+1in"): FreeCAD's expression parser, through any object
        doc = App.ActiveDocument
        host = (doc.Objects[0] if doc is not None and doc.Objects else None)
        if host is None:
            raise ValueError("no document")
        try:
            got = host.evalExpression(text.replace("°", " deg"))
        except Exception as error:
            raise ValueError(str(error))
        q = got if hasattr(got, "Unit") else App.Units.Quantity(float(got))
    return q


def _why(text, error):
    """The banner's line for a text that cannot be read."""
    shown = text.strip()
    if not shown:
        return "The field is empty: type a value."
    return "\"%s\" is not a value this field can read." % shown


def _limit_text(value, factor, lower):
    """A bound which can itself be typed, even in an inch or foot document."""
    from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
    if not value or not math.isfinite(value):
        return str(value) if value else "0"
    number = Decimal(str(value)) / Decimal(str(factor))
    # Keep at least eight significant digits on a small limit. Round
    # into the allowed interval, never below its bottom or above its top.
    places = max(6, 7 - number.adjusted(), 6 + math.ceil(math.log10(factor)))
    step = Decimal(1).scaleb(-places)
    if number.as_tuple().exponent < -places:
        number = number.quantize(step, rounding=ROUND_CEILING if lower else ROUND_FLOOR)
    restored = float(number) * factor
    if (lower and restored < value - 1e-12) or (not lower and restored > value + 1e-12):
        # Near a large value a single decimal step can be smaller
        # than the spacing between two IEEE doubles.
        safe = math.nextafter(value / factor, math.inf if lower else -math.inf)
        number = Decimal(str(safe))
    text = format(number, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _range_text(box, value):
    """SolidWorks' tooltip for a number outside the field's range (pkg126), else None."""
    if value is not None and not math.isfinite(value):
        return "Enter a finite number."
    try:
        low, high = float(box.minimum()), float(box.maximum())
    except Exception:
        return None
    if value is None or low - 1e-12 <= value <= high + 1e-12:
        return None
    k = _factor(box)        # the limits in the unit shown
    lo = _limit_text(low, k, True)
    hi = _limit_text(high, k, False)
    shown = getattr(box, "_display_unit", None)
    if isinstance(shown, tuple) and len(shown) == 2:
        return "Enter a length from %s to %s %s." % (lo, hi, shown[1])
    if box.property("fw_inline_angle"):
        return "Enter an angle from %s to %s degrees." % (lo, hi)
    return "Please enter a number greater than or equal to %s and less than or equal to %s." % (lo, hi)


def _out_of_range(box, value):
    text = _range_text(box, value)
    if text is None:
        return False
    pmmessage.invalid(box, text)
    try:
        QtWidgets.QToolTip.showText(box.mapToGlobal(QtCore.QPoint(0, box.height())), text, box)
    except Exception as _fw_err:
        _fw_log("pmvalues.py:155", _fw_err)
    return True


def _plain_number(text):
    try:
        float(text.strip().replace(",", "."))
        return True
    except ValueError:
        return False


# ------------------------------------------------------------------ the equation link
def _edited_object():
    try:
        gdoc = Gui.ActiveDocument
        edit = gdoc.getInEdit() if gdoc is not None else None
        return editobj.of(edit) if edit is not None else None
    except Exception:
        return None


def binding(box):
    """(object, property) the field drives: FreeCAD's panels by field name, FreeWorks' pages
    (simplefeature) by their field table; None when unknown."""
    name = box.objectName()
    dialog = Gui.Control.activeDialog()
    panel = dialog if dialog else None
    obj = getattr(panel, "obj", None) if panel is not None else None
    widgets = getattr(panel, "widgets", None) if panel is not None else None
    if obj is not None and isinstance(widgets, dict):
        for field, widget in widgets.items():
            if widget is box and field in obj.PropertiesList:
                return obj, field
    obj = _edited_object()
    if obj is None:
        return None
    prop = NATIVE.get(name)
    if prop is None:
        for p in obj.PropertiesList:
            if p.lower() == name.lower():
                prop = p
                break
    if prop is None or prop not in obj.PropertiesList:
        return None
    return obj, prop


def link(box, text):
    """Links the field's property to the equation text ("Width" * 2, after "=")."""
    bound = binding(box)
    if bound is None:
        raise ValueError("This field cannot take an equation")
    obj, prop = bound
    expr = equations.to_freecad(obj.Document, text, target=(obj, prop))
    if not expr:
        obj.setExpression(prop, None)
        box.setProperty(EQ, "")
        box.setToolTip(box.property("swTipBefore") or "")
        return None
    equations.accept_expression(obj.Document, obj, prop, expr, prop)    # refused when it cannot be solved
    obj.Document.recompute()
    value = getattr(obj, prop)
    value = float(value.Value) if hasattr(value, "Value") else float(value)
    if box.property("swTipBefore") is None:
        box.setProperty("swTipBefore", box.toolTip())
    box.setProperty(EQ, text)
    box.setToolTip("= " + equations.to_sw(obj.Document, expr, owner=obj))
    return value


PENDING = "sweqpending"          # an equation typed in a field with no property behind it yet ("R1")
PENDING_VALUE = "sweqpendingvalue"


def _names_something(text):
    """True when the equation names a variable or a dimension ("R1", "D1@Sketch1"): only then does
    it link; "=10*2" is just its value, as in SolidWorks."""
    return '"' in text


def _equation_value(box, text):
    """The value (in the box's own unit) of an equation typed in a field: Global Variables and
    dimensions by their SolidWorks names, numbers in the part's unit."""
    if not _names_something(text):
        return value_for(box, text)
    doc = App.ActiveDocument
    host = (doc.Objects[0] if doc is not None and doc.Objects else None)
    if host is None:
        raise ValueError("no document")
    try:
        got = host.evalExpression(equations.to_freecad(doc, text))
    except Exception as error:
        raise ValueError(str(error))
    if not hasattr(got, "Unit"):
        got = App.Units.Quantity(float(got))
    if got.Unit == App.Units.Unit():
        if hasattr(box, "text_of"):
            return float(got.Value) * box._unit()[0]
        return float(got.Value)
    try:
        return float(got.getValueAs("mm")) if hasattr(box, "text_of") else float(got.Value)
    except Exception as error:
        raise ValueError(str(error))


def set_pending(box, text, value=None):
    """Keeps (or, with "", drops) the equation a page links its feature to on OK."""
    box.setProperty(PENDING, text or "")
    box.setProperty(PENDING_VALUE, float(value) if (text and value is not None) else None)
    if text:
        if box.property("swTipBefore") is None:
            box.setProperty("swTipBefore", box.toolTip())
        box.setToolTip("= " + text)
    elif box.property("swTipBefore") is not None:
        box.setToolTip(box.property("swTipBefore") or "")


def pending(box):
    """The equation typed in the field, while the field still shows its result; "" once a value
    was typed over it."""
    text = box.property(PENDING) or ""
    if not text:
        return ""
    try:
        if abs(float(box.value()) - float(box.property(PENDING_VALUE))) > 1e-9:
            return ""
    except Exception:
        return ""
    return text


def link_pending(box, obj, prop):
    """On OK: the page's feature gets the typed equation on prop (it follows the variable, Σ).
    A value typed over a linked field takes the link off, as SolidWorks does."""
    text = pending(box)
    if text:
        expr = equations.to_freecad(obj.Document, text, target=(obj, prop))
        equations.accept_expression(obj.Document, obj, prop, expr, prop)
        return True
    if box.property(PENDING) and any(p.lstrip(".") == prop for p, _e in (obj.ExpressionEngine or [])):
        try:
            from . import configs
            if configs.configured(obj, prop):
                return False
        except Exception as _fw_err:
            _fw_log("pmvalues.py:link-pending configured", _fw_err)
        obj.setExpression(prop, None)
    return False


def show_pending_of(box, obj, prop):
    """An edited feature's equation on prop comes back in the field (Σ, tooltip), as SolidWorks shows it."""
    for path, expr in (obj.ExpressionEngine or []):
        if path.lstrip(".") == prop:
            try:
                set_pending(box, equations.to_sw(obj.Document, expr, owner=obj), box.value())
                edit = box.lineEdit() if hasattr(box, "lineEdit") else None
                if edit is not None and not edit.text().startswith(MARK.strip()):
                    edit.setText(MARK + edit.text())
            except Exception as _fw_err:
                _fw_log("pmvalues.py:show-pending", _fw_err)
            return


def equation_of(box):
    """The SolidWorks equation a field's property carries, or ""."""
    bound = binding(box)
    if bound is None:
        return ""
    obj, prop = bound
    for path, expr in (obj.ExpressionEngine or []):
        if path == prop:
            return equations.to_sw(obj.Document, expr, owner=obj)
    return ""


def place_suggestions(field, popup, width, height, panel=None):
    """Prefer below the editor. Use the larger side if rows would be clipped."""
    origin = field.mapToGlobal(QtCore.QPoint(0, 0))
    area = field.screen().availableGeometry()
    above = origin.y() - area.top()
    below = area.bottom() + 1 - origin.y() - field.height()
    upward = height > below and above > below
    height = min(height, max(1, above if upward else below))
    width = min(width, area.width())
    x = max(area.left(), min(origin.x(), area.right() + 1 - width))
    y = origin.y() - height if upward else origin.y() + field.height()
    if upward and panel is not None and panel.frameGeometry().top() - height >= area.top():
        y = panel.frameGeometry().top() - height
    popup.setFixedSize(width, height)
    popup.move(x, max(area.top(), min(y, area.bottom() + 1 - height)))


def _beside(box, popup):
    """Where the unit list goes: at the field's right end, level with it, on the screen; never over another field."""
    point = box.mapToGlobal(QtCore.QPoint(box.width() + 2, 0))
    try:
        screen = box.screen().availableGeometry()
        if point.x() + popup.width() > screen.right():
            point.setX(box.mapToGlobal(QtCore.QPoint(0, 0)).x() - popup.width() - 2)
        if point.y() + popup.height() > screen.bottom():
            point.setY(screen.bottom() - popup.height())
    except Exception as _fw_err:
        _fw_log("pmvalues.py:beside", _fw_err)
    return point


RECENT_MAX = 10
LINK_BLUE = "#0000ff"
TIP_TAIL = "Enter a value or start with = to create an equation"
RECENT_ROW_STYLE = ("QListWidget::item:hover, QListWidget::item:selected "
                    "{ background: #0078d7; color: white; }")


_PROP_ICON = []


def file_prop_icon():
    """r3: the red property mark SOLIDWORKS puts before each File Property (capture sw-fileprops-flyout.jpg):
    a red box with a white S and a small yellow pencil."""
    if _PROP_ICON:
        return _PROP_ICON[0]
    pix = QtGui.QPixmap(32, 32)
    pix.fill(Qt.transparent)
    p = QtGui.QPainter(pix)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    p.setPen(QtGui.QPen(QtGui.QColor(80, 0, 0), 2))
    p.setBrush(QtGui.QColor(196, 32, 36))
    p.drawRoundedRect(QtCore.QRectF(2, 4, 24, 24), 4, 4)
    font = p.font()
    font.setBold(True)
    font.setPixelSize(19)
    p.setFont(font)
    p.setPen(QtGui.QColor(255, 255, 255))
    p.drawText(QtCore.QRectF(2, 4, 20, 24), Qt.AlignCenter, "S")
    p.setPen(QtGui.QPen(QtGui.QColor(70, 40, 0), 1))
    p.setBrush(QtGui.QColor(245, 190, 40))
    p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(18, 26), QtCore.QPointF(28, 12), QtCore.QPointF(31, 15),
                                   QtCore.QPointF(21, 29), QtCore.QPointF(17, 30)]))
    p.end()
    _PROP_ICON.append(QtGui.QIcon(pix))
    return _PROP_ICON[0]


class _SubArrow(QtWidgets.QStyledItemDelegate):
    """r3: a row that opens a flyout shows its name on the left and ">" at the right edge (SOLIDWORKS)."""

    def paint(self, painter, option, index):
        text = index.data(Qt.DisplayRole) or ""
        if not text.endswith("\u25b8"):
            return super().paint(painter, option, index)
        opt = QtWidgets.QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.text = text[:-1].rstrip()
        style = opt.widget.style() if opt.widget is not None else QtWidgets.QApplication.style()
        style.drawControl(QtWidgets.QStyle.CE_ItemViewItem, opt, painter, opt.widget)
        painter.save()
        selected = bool(opt.state & (QtWidgets.QStyle.State_Selected | QtWidgets.QStyle.State_MouseOver))
        painter.setPen(QtGui.QColor(255, 255, 255) if selected else opt.palette.color(QtGui.QPalette.Text))
        painter.drawText(opt.rect.adjusted(0, 0, -6, 0), Qt.AlignRight | Qt.AlignVCenter, ">")
        painter.restore()


def recent_values_on():
    """recentvals r1: Mod/FreeWorks RecentValuesSW (default on)."""
    try:
        from . import paths
        return paths.params().GetBool("RecentValuesSW", True)
    except Exception:
        return False


def _recent_key(kind):
    return "RecentValuesLength" if kind == "length" else "RecentValuesAngle"


def _recent_size(kind, text):
    """For sorting: the value in mm (or degrees)."""
    from . import pmunits
    m = re.fullmatch(r"\s*([+-]?[\d.]+)\s*([A-Za-z\u00c5]*)\s*", text)
    if not m:
        return 0.0
    num, unit = float(m.group(1)), m.group(2)
    if kind == "length":
        return num * dict(pmunits.UNITS).get(unit, 1.0)
    return num * (57.29577951308232 if unit == "rad" else 1.0)


_SESSION = {}


def _shown(kind, size):
    """r3: a kept value in the document's unit, at most 2 decimals ("0.2in" for 5 mm in an inch part)."""
    if kind == "length":
        try:
            _v, factor, unit = App.Units.Quantity(size, App.Units.Length).getUserPreferred()
            unit = {'"': "in", "\u2033": "in", "'": "ft", "\u00b5m": "um"}.get(unit, unit)
            if unit and float(factor) > 0:
                return ("%.2f" % (size / float(factor))).rstrip("0").rstrip(".") + unit
        except Exception as _fw_err:
            _fw_log("pmvalues.py:recent-shown", _fw_err)
        return ("%.2f" % size).rstrip("0").rstrip(".") + "mm"
    return ("%.2f" % size).rstrip("0").rstrip(".") + "deg"


def recent_values(kind):
    """The recently used values of one kind, smallest first, in the document's unit (SOLIDWORKS 2024 read:
    5, 9, 30, 40, 60 mm shown as 0.2in ... 2.36in). The list is the one this session started with: values
    taken now are kept for the next session, as SOLIDWORKS' list did not change within a session."""
    if kind not in _SESSION:
        try:
            from . import paths
            raw = paths.params().GetString(_recent_key(kind), "")
        except Exception:
            raw = ""
        _SESSION[kind] = sorted({round(_recent_size(kind, v), 9) for v in raw.split(";") if v})
    out = []
    for size in _SESSION[kind]:
        text = _shown(kind, size)
        if text not in out:
            out.append(text)
    return out


def remember_value(kind, raw):
    """Keeps raw ("25", "1.18in") as number + unit ("25mm"); the newest RECENT_MAX are kept."""
    from . import paths, pmunits
    text = (raw or "").strip().replace(",", ".")
    m = re.fullmatch(r"([+-]?\d*\.?\d+(?:[eE][+-]?\d+)?)\s*([A-Za-z\u00c5]*)", text)
    if not m:
        return False
    num, unit = m.group(1), m.group(2)
    units = [u for u, _f in pmunits.UNITS] if kind == "length" else ["deg", "rad"]
    if unit and unit not in units:
        return False
    try:
        num = "%g" % float(num)
    except ValueError:
        return False
    recent_values(kind)                 # this session's list is taken before the store changes
    value = ("%.6f" % _recent_size(kind, num + (unit or ("mm" if kind == "length" else "deg")))).rstrip("0").rstrip(".")
    key = _recent_key(kind)
    old = [v for v in paths.params().GetString(key, "").split(";") if v and v != value]
    paths.params().SetString(key, ";".join(([value] + old)[:RECENT_MAX]))
    return True


def _app_left(event):
    """The person went to another program: a tool-tip window, as the lists are, stays on top of it."""
    return (event.type() == QtCore.QEvent.ApplicationStateChange
            and QtWidgets.QApplication.applicationState() != Qt.ApplicationActive)


class _OutsideClick(QtCore.QObject):
    """A press anywhere but on the list takes the list down without picking from it; the press goes on to where it
    was made (the field below, the graphics area, OK)."""

    def __init__(self, choices):
        super().__init__(choices)
        self.choices = choices

    def eventFilter(self, watched, event):
        try:
            if isinstance(event, QtCore.QEvent) and _app_left(event):
                QtCore.QTimer.singleShot(0, self.choices.field.hide_list)
            elif isinstance(event, QtCore.QEvent) and event.type() == QtCore.QEvent.MouseButtonPress \
                    and self.choices.isVisible() and isinstance(watched, QtWidgets.QWidget) \
                    and watched is not self.choices and not self.choices.isAncestorOf(watched) \
                    and watched.window() is not self.choices and not isinstance(watched.window(), SideMenu):
                field = self.choices.field
                if not (watched is field.box or field.box.isAncestorOf(watched)):
                    QtCore.QTimer.singleShot(0, field.hide_list)
        except RuntimeError:
            pass
        except Exception as _fw_err:
            _fw_log("pmvalues.py:outside_click", _fw_err)
        return False


class _SideWatch(QtCore.QObject):
    """While a SideMenu is open: a press outside it and its list closes it, and goes on to where it was
    made. Its keys (see SideMenu.take_key) are taken here, before the page's Enter = OK and Esc = Cancel."""

    def __init__(self, menu):
        super().__init__(menu)
        self.menu = menu

    def eventFilter(self, watched, event):
        try:
            if not isinstance(event, QtCore.QEvent) or not self.menu.isVisible():
                return False
            kind = event.type()
            if kind == QtCore.QEvent.MouseButtonPress:
                if isinstance(watched, QtWidgets.QWidget) and watched.window() is not self.menu \
                        and watched.window() is not self.menu.rows:
                    QtCore.QTimer.singleShot(0, self.menu, self.menu.close)
            elif _app_left(event):
                QtCore.QTimer.singleShot(0, self.menu, self.menu.close)
            elif kind == QtCore.QEvent.KeyPress and watched is not self.menu:
                return self.menu.take_key(event)
        except RuntimeError:
            pass
        except Exception as _fw_err:
            _fw_log("pmvalues.py:side-watch", _fw_err)
        return False


class SideMenu(QtWidgets.QMenu):
    """The sub-list beside a value list (Units, Functions, File Properties) when the mouse opens it.
    A popup menu takes every click and key until it closes: the click on the next field was lost, and
    the number typed for that field went into this one. This is a tool-tip window, as the value list
    is: it takes only the clicks made on it, and typing goes on in the field."""

    def __init__(self, parent, rows):
        super().__init__(parent)
        self.rows = rows            # the list it belongs to
        self._outside = None
        self.setWindowFlags(Qt.ToolTip | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.NoFocus)

    def showEvent(self, event):
        super().showEvent(event)
        if self._outside is None:
            self._outside = _SideWatch(self)
            QtWidgets.QApplication.instance().installEventFilter(self._outside)

    def hideEvent(self, event):
        super().hideEvent(event)
        outside, self._outside = self._outside, None
        if outside is not None:
            try:
                QtWidgets.QApplication.instance().removeEventFilter(outside)
            except RuntimeError:
                pass

    def take_key(self, event):
        """A key pressed in the field while this list is open. Up and Down move in it, Enter takes the
        row they (or the pointer) are on, Esc closes it. True when the key was for this list."""
        key = event.key()
        if key == Qt.Key_Escape:
            self.close()
            return True
        if key in (Qt.Key_Up, Qt.Key_Down) or (key in (Qt.Key_Return, Qt.Key_Enter) and self.activeAction() is not None):
            self.keyPressEvent(event)
            return True
        return False


class RowRest(QtCore.QObject):
    """Opens a row's sub-list when the pointer rests on the row, as menus do. It opened the moment the
    pointer crossed the row, so it opened on the way to every field below the one just typed in."""

    def __init__(self, rows, has_side, opened, other):
        super().__init__(rows)
        self.rows, self.has_side, self.opened, self.other = rows, has_side, opened, other
        self.timer = QtCore.QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(max(120, rows.style().styleHint(QtWidgets.QStyle.SH_Menu_SubMenuPopupDelay, None, rows)))
        self.timer.timeout.connect(self._rested)
        rows.setMouseTracking(True)
        rows.itemEntered.connect(self._entered)

    def _entered(self, item):
        self.timer.stop()
        if self.has_side(item):
            self.timer.start()
        else:
            self.other()            # on a plain row: the sub-list of the row left behind goes

    def _rested(self):
        try:
            if not self.rows.isVisible():
                return
            item = self.rows.itemAt(self.rows.viewport().mapFromGlobal(QtGui.QCursor.pos()))
            if item is not None and self.has_side(item):
                self.opened(item)
        except RuntimeError:
            pass
        except Exception as _fw_err:
            _fw_log("pmvalues.py:row-rest", _fw_err)


class _Choices(QtWidgets.QListWidget):
    """The list under the field while an equation is typed: Global Variables, functions, constants."""

    def showEvent(self, event):
        super().showEvent(event)
        if getattr(self, "_outside", None) is None:
            self._outside = _OutsideClick(self)
            QtWidgets.QApplication.instance().installEventFilter(self._outside)

    def hideEvent(self, event):
        super().hideEvent(event)
        outside, self._outside = getattr(self, "_outside", None), None
        if outside is not None:
            try:
                QtWidgets.QApplication.instance().removeEventFilter(outside)
            except RuntimeError:
                pass

    def __init__(self, field):
        super().__init__(field.box.window())
        self.field = field
        self.setWindowFlags(Qt.ToolTip | Qt.FramelessWindowHint)
        self.setFocusPolicy(Qt.NoFocus)
        self.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.itemClicked.connect(lambda item: field.pick(item))
        # resting on the Units row opens its sub-list (SolidWorks)
        self._rest = RowRest(self, lambda item: item.data(Qt.UserRole) in SIDE_ROWS, field.pick, field.close_side)
        # the list lives on the main window: it goes with its field, or it stayed up over the next
        # page after OK closed this one with a number still being typed (and ate the next click)
        field.box.destroyed.connect(self.deleteLater)


SIDE_ROWS = ("\x01", "\x02", "\x03")       # Units, Functions, File Properties: rows with a sub-list


def hide_lists():
    """Takes down every value list still up (the green check takes no keyboard focus, so a click on
    it does not end the typing: a page that stays open, a refused OK, kept the list over its fields)."""
    try:
        for w in QtWidgets.QApplication.topLevelWidgets():
            if isinstance(w, _Choices) and w.isVisible():
                try:
                    w.field.hide_list()
                except Exception:
                    w.hide()
    except Exception as _fw_err:
        _fw_log("pmvalues.py:hide_lists", _fw_err)


class Field(QtCore.QObject):
    """One field: Alt steps, typed units and arithmetic, and the "=" equation."""

    def __init__(self, box):
        super().__init__(box)
        self.box = box
        self.edit = box.lineEdit() if hasattr(box, "lineEdit") else None
        self.quantity = _is_quantity(box)
        self.popup = None
        self.equation = False
        self.suggesting = False     # the unit suggestions list under a number being typed
        self.tick = None            # the grey check mark at the right end while typing
        self.double = False         # between a double-click and its release
        self.prefix = ""            # the words before the value ("Padding: "), while it is being typed
        if self.edit is not None:
            self.edit.installEventFilter(self)
            if not self.quantity:
                self.edit.setValidator(None)        # "10in" and "10+5" may be typed
                self.edit.textEdited.connect(self._no_prefix)       # first: the others read the box without it
                self.edit.textEdited.connect(self._typed)
                box.editingFinished.connect(self._prefix_back)
            self.edit.textEdited.connect(self._check_text)
            self._typed_raw = None
            try:
                QtCore.QTimer.singleShot(0, self, self._sw_tooltip)
            except Exception as _fw_err:
                _fw_log("pmvalues.py:tip", _fw_err)
            try:
                box.editingFinished.connect(self._remember)
            except Exception as _fw_err:
                _fw_log("pmvalues.py:recent-connect", _fw_err)
        box.installEventFilter(self)

    # ---- Alt: a tenth of the increment
    def _alt_step(self, direction):
        step = _step(self.box) / 10.0
        _set_value(self.box, _value(self.box) + direction * step)
        if self.quantity:
            self.box.editingFinished.emit()

    # ---- typed text
    def _no_prefix(self, text):
        """The words in front of a value ("Padding: 1.50mm") go while it is typed. Qt takes a text without them
        for one whose text cursor stands in them and holds the cursor back: the next characters went in before
        the last ones, and 1.65 typed over the value read 16.00."""
        prefix = self.box.prefix() if hasattr(self.box, "prefix") else ""
        if not prefix:
            return
        at = self.edit.cursorPosition()
        if text.startswith(prefix):
            text, at = text[len(prefix):], max(0, at - len(prefix))
        quiet = self.box.blockSignals(True), self.edit.blockSignals(True)
        try:
            self.prefix = prefix
            self.box.setPrefix("")          # writes the value over the typed text
            self.edit.setText(text)
            self.edit.setCursorPosition(at)
            self.edit.setModified(True)
        finally:
            self.box.blockSignals(quiet[0])
            self.edit.blockSignals(quiet[1])

    def _prefix_back(self):
        if self.prefix:
            QtCore.QTimer.singleShot(0, self, self._put_prefix)

    def _put_prefix(self):
        """After the value was taken. A text that was refused stays as it was typed."""
        if not self.prefix or not (_whole(self.box) and _whole(self.edit)):
            return
        box = self.box
        if self.edit.isModified() and self.edit.text() != box.textFromValue(box.value()) + box.suffix():
            return
        prefix, self.prefix = self.prefix, ""
        quiet = box.blockSignals(True)
        try:
            box.setPrefix(prefix)
        finally:
            box.blockSignals(quiet)

    def _typed(self, text):
        self.box.setProperty("swTyped", text)

    def _take_text(self):
        """A plain field: the typed text with units or arithmetic becomes its value."""
        if self.quantity or self.edit is None or not (_whole(self.box) and _whole(self.edit)):
            return False
        text = self.edit.text()
        try:
            if not getattr(self.box, "_typed_size", False) and text == (
                    self.box.prefix() + self.box.textFromValue(self.box.value()) + self.box.suffix()):
                pmmessage.valid(self.box)       # the box's own text (10.00mm): nothing was typed
                return False                    # (pkg106: Enter on it is OK, not a value taken)
        except Exception as _fw_err:
            _fw_log("pmvalues.py:293", _fw_err)
        suffix = self.box.suffix()
        if suffix and text.endswith(suffix):
            text = text[:-len(suffix)]
        prefix = self.box.prefix()
        if prefix and text.startswith(prefix):
            text = text[len(prefix):]
        if _plain_number(text):
            if not _out_of_range(self.box, float(text.strip().replace(",", ".")) * _factor(self.box)):
                pmmessage.valid(self.box)
            return False
        try:
            value = value_for(self.box, text)
        except ValueError as error:
            pmmessage.invalid(self.box, _why(text, error))
            return False
        # setValue clamps to the nearest limit, even for a quantity
        # previously flagged as invalid while typing (including 1/0).
        if _out_of_range(self.box, value):
            return False
        pmmessage.valid(self.box)
        self.box.setValue(value)
        return True

    def _check_text(self, text):
        """While typing: a text that cannot be read turns the field pink (and OK grey)."""
        try:
            self._typing(text)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: unit suggestions: %s\n" % error)
        if self.equation or text.lstrip().startswith("=") or text.lstrip().startswith(MARK.strip()):
            pmmessage.valid(self.box)
            return
        raw = text
        if self.quantity:
            raw = text.strip()
        else:
            suffix = self.box.suffix()
            if suffix and raw.endswith(suffix):
                raw = raw[:-len(suffix)]
            prefix = self.prefix or self.box.prefix()
            if prefix and raw.startswith(prefix):
                raw = raw[len(prefix):]
        if _plain_number(raw):
            if not _out_of_range(self.box, float(raw.strip().replace(",", ".")) * _factor(self.box)):
                pmmessage.valid(self.box)
            return
        try:
            value = value_for(self.box, raw)
        except ValueError as error:
            pmmessage.invalid(self.box, _why(text, error))
            return
        if not _out_of_range(self.box, value):
            pmmessage.valid(self.box)

    # ---- while a number is typed: unit suggestions and the check mark (SolidWorks 2026)
    def _kind(self):
        # Fillet and Chamfer format their own length text without a Qt suffix.
        if callable(getattr(self.box, "_unit", None)):
            return "length"
        unit = "mm" if self.quantity else _unit(self.box)
        if self.quantity:
            try:
                text = self.box.property("unit") or ""
                unit = "deg" if "deg" in str(text) or "°" in self.edit.text() else "mm"
            except Exception as _fw_err:
                _fw_log("pmvalues.py:351", _fw_err)
        return {"mm": "length", "deg": "angle"}.get(unit)

    def suggestions(self, text):
        """Offer units only after a unit prefix, leaving ordinary numbers alone."""
        from . import pmunits
        match = re.fullmatch(r"\s*([+-]?[\d.,]+)\s*([a-zA-ZÅ]+)\s*", text)
        if not match or self.equation or not _plain_number(match.group(1)):
            return []
        kind = self._kind()
        units = [u for u, _ in pmunits.UNITS] if kind == "length" else (
            ["deg", "rad"] if kind == "angle" else [])
        return [match.group(1) + u for u in units if u.lower().startswith(match.group(2).lower())]

    def _typing(self, text):
        self.close_side()           # the list is made again for the new text
        if self.edit is None or self.equation or text.lstrip().startswith("="):
            return
        if self.box.property("fw_inline_sizing"):
            return
        self._show_tick(True)
        if no_unit_row(self.box):
            if self.suggesting:
                self.hide_list()
            return
        raw = text
        if not self.quantity:
            for cut in (self.box.suffix(), ):
                if cut and raw.endswith(cut):
                    raw = raw[:-len(cut)]
        # QuantitySpinBox supplies its own unit after the cursor even when
        # the user has only entered digits. Complete only the typed prefix.
        if self.quantity:
            raw = raw[:self.edit.cursorPosition()]
        self._typed_raw = raw
        if recent_values_on() and self._kind() in ("length", "angle"):
            if self._recent_list(raw):
                return
        # A plain length or angle gets just the non-focusing Units row.
        # Keep the user's digits intact, including an unfinished decimal.
        from . import pmunits
        if self._unfinished_mark(raw):
            if self.suggesting:
                self.hide_list()
            return
        numeric = (self._kind() in ("length", "angle")
                   and pmunits.number_text(raw) == raw.strip())
        if not pmunits.suggestions_enabled() or (not numeric and not self.suggestions(raw)):
            if self.suggesting:
                self.hide_list()
            return
        if self.popup is None:
            self.popup = _Choices(self)
        self.popup.clear()
        # SolidWorks (SW read 18): one row, "Units >", whose sub-list appends the unit; no ready-made "30mm, 30in" rows
        more = QtWidgets.QListWidgetItem("Units  \u25b8")
        more.setData(Qt.UserRole, "\x01")
        self.popup.addItem(more)
        row = self.popup.sizeHintForRow(0) or 18
        width = max(126, self.popup.sizeHintForColumn(0) + 16)
        self.popup.setFixedSize(width, row + 2 * self.popup.frameWidth() + 2)
        # beside the field, not under it: under it the list covered the next field (Draft angle under Depth) and the
        # click meant for that field picked a unit (30mm became 30in). Its own rows still take a click.
        self.popup.move(_beside(self.box, self.popup))
        self.popup.setCurrentRow(-1)
        self.suggesting = True
        try:
            from . import pmunits
            pmunits._hide_popup()       # the older Units chooser: this list has its Units row
        except Exception as _fw_err:
            _fw_log("pmvalues.py:402", _fw_err)
        self.popup.show()
        self.popup.raise_()

    # ---- recentvals r1 (live SolidWorks 2024 read, Extrude Depth): the list under the field
    def _recent_list(self, raw):
        """An emptied field: recently used values, then Functions > and File Properties >. A number being typed:
        the recent values that start with it, then Units >. A letter (or anything else): no list here. Shown
        under the field, as SolidWorks does. True when this list took over (or hid the list)."""
        from . import pmunits
        text = (raw or "").strip()
        rows = []
        if text == "":
            rows = [(v, "\x00" + v) for v in recent_values(self._kind())]
            rows += [("Functions  \u25b8", "\x02"), ("File Properties  \u25b8", "\x03")]
        elif pmunits.number_text(text) == text and _plain_number(text):
            rows = [(v, "\x00" + v) for v in recent_values(self._kind())
                    if v.startswith(text) and v != text]
            if not pmunits.suggestions_enabled():
                if not rows:
                    return False
            else:
                rows.append(("Units  \u25b8", "\x01"))
        else:
            return False
        if self.popup is None:
            self.popup = _Choices(self)
        self.popup.clear()
        self.popup.setStyleSheet(RECENT_ROW_STYLE)        # r2: hovered row blue, white text (SolidWorks read)
        if not isinstance(self.popup.itemDelegate(), _SubArrow):
            self.popup._arrows = _SubArrow(self.popup)
            self.popup.setItemDelegate(self.popup._arrows)
        for shown, data in rows:
            item = QtWidgets.QListWidgetItem(shown)
            item.setData(Qt.UserRole, data)
            self.popup.addItem(item)
        row = self.popup.sizeHintForRow(0) or 18
        width = max(self.box.width(), 126, self.popup.sizeHintForColumn(0) + 16)
        self._recent_size = (width, row * len(rows) + 2 * self.popup.frameWidth() + 2)
        place_suggestions(self.box, self.popup, *self._recent_size)
        self.popup.setCurrentRow(-1)
        self.suggesting = True
        try:
            pmunits._hide_popup()
        except Exception as _fw_err:
            _fw_log("pmvalues.py:recent-hide", _fw_err)
        self.popup.show()
        self.popup.raise_()
        # the page may move the field right after this (the "field is empty" note above it): place again
        # once the page has laid itself out, so the list stays under the field
        for ms in (0, 60):
            QtCore.QTimer.singleShot(ms, self, self._place_recent_again)
        return True

    def _place_recent_again(self):
        try:
            popup = self.popup
            if popup is not None and _alive(popup) and popup.isVisible() and _alive(self.box) \
                    and getattr(self, "_recent_size", None):
                place_suggestions(self.box, popup, *self._recent_size)
        except Exception as _fw_err:
            _fw_log("pmvalues.py:recent-place", _fw_err)

    def _row_point(self, data):
        popup = self.popup
        if popup is not None and _alive(popup) and popup.isVisible():
            for i in range(popup.count()):
                if popup.item(i).data(Qt.UserRole) == data:
                    rect = popup.visualItemRect(popup.item(i))
                    popup.setCurrentRow(i)
                    return popup.viewport().mapToGlobal(QtCore.QPoint(rect.right() + 2, rect.top()))
        return self.box.mapToGlobal(QtCore.QPoint(self.box.width(), self.box.height()))

    def _side_menu(self, name, keys=False):
        old = getattr(self, "_menu", None)
        if old is not None and _alive(old) and old.isVisible():
            if old.objectName() == name:
                return None
            old.close()
        menu = self._new_menu(keys)
        menu.setObjectName(name)
        self._menu = menu
        return menu

    def _new_menu(self, keys):
        """Opened with Enter it is a menu that takes the keys; opened with the mouse, a SideMenu."""
        if keys or self.popup is None or not _alive(self.popup) or not self.popup.isVisible():
            return QtWidgets.QMenu(self.box)
        return SideMenu(self.box, self.popup)

    def side(self):
        """The open SideMenu, or None."""
        menu = getattr(self, "_menu", None)
        return menu if isinstance(menu, SideMenu) and _alive(menu) and menu.isVisible() else None

    def close_side(self):
        menu = self.side()
        if menu is not None:
            menu.close()

    def _functions_menu(self, keys=False):
        """Functions >: picking one starts an equation with it ("=sin()", the cursor between the brackets)."""
        menu = self._side_menu("SWValueFunctions", keys)
        if menu is None:
            return getattr(self, "_menu", None)
        for f in FUNCTIONS:
            menu.addAction(f, lambda f=f: self._start_function(f))
        menu.popup(self._row_point("\x02"))
        return menu

    def _start_function(self, f):
        menu = getattr(self, "_menu", None)
        if menu is not None and _alive(menu) and menu.isVisible():
            menu.close()
        self.hide_list()
        self.equation = True
        text = "=" + f
        self.edit.setText(text)
        self.edit.setModified(True)
        self.edit.setCursorPosition(1 + (f.index("(") + 1 if "(" in f else len(f)))
        self.edit.setFocus()
        self._check_text(text)

    def _file_properties_old(self):
        """r1 (not used): (name, number) of the file's custom properties that read as numbers."""
        out = []
        try:
            from . import customprops, fileprops
            doc = App.ActiveDocument
            if doc is None:
                return out
            seen = set()
            config = fileprops.active_configuration(doc)
            for rows in (fileprops.read_config(doc, config), customprops.read(doc)):
                for n, kind, v in rows:
                    if n.lower() in seen:
                        continue
                    seen.add(n.lower())
                    got = customprops.evaluate(doc, kind, v, config)
                    try:
                        num = float(str(got).strip().replace(",", "."))
                    except (TypeError, ValueError):
                        continue
                    out.append((n, "%g" % num))
        except Exception as _fw_err:
            _fw_log("pmvalues.py:file-props", _fw_err)
        return out

    def _file_props_menu(self, keys=False):
        """File Properties >: the file's number properties (picking one puts its value in), and the File
        Properties dialog to add one."""
        menu = self._side_menu("SWValueFileProps", keys)
        if menu is None:
            return getattr(self, "_menu", None)
        # r2 (SOLIDWORKS 2024 read): the part's mass properties by their SW- names; a pick links one ("SW-Mass")
        for name in equations.FILE_PROPERTIES_LIST:
            act = menu.addAction(file_prop_icon(), name, lambda n=name: self._link_property(n))
            act.setEnabled(equations.file_property_ready(App.ActiveDocument, name))
        menu.popup(self._row_point("\x03"))
        return menu

    def _link_property(self, name):
        menu = getattr(self, "_menu", None)
        if menu is not None and _alive(menu) and menu.isVisible():
            menu.close()
        self.hide_list()
        self.equation = True
        text = '"%s"' % name             # r3 (capture sw-fileprop-link-pm.jpg): the quoted name only, in blue
        self.edit.setText(text)
        self.edit.setModified(True)
        self.edit.setCursorPosition(len(text))
        self.edit.setFocus()
        self.edit.setStyleSheet("QLineEdit { color: %s; }" % LINK_BLUE)   # SolidWorks shows the link in blue
        self._linkblue = True
        self._check_text(text)

    def _open_file_props(self):
        self.hide_list()
        try:
            from . import fileprops
            fileprops.show(App.ActiveDocument, 1)       # the Custom tab
        except Exception as _fw_err:
            _fw_log("pmvalues.py:file-props-open", _fw_err)

    def _sw_tooltip(self):
        """r2: SolidWorks' value-box tip, "Depth (Enter a value or start with = to create an equation)"."""
        try:
            if not recent_values_on() or not _alive(self.box) or no_unit_row(self.box) \
                    or self._kind() not in ("length", "angle"):
                return
            tip = self.box.toolTip() or ""
            if TIP_TAIL in tip:
                # FreeWorks' own tip is the bare sentence: SolidWorks names the box first ("Depth (...)")
                if tip.strip() == TIP_TAIL and self.box.objectName() in ("lengthEdit", "lengthEdit2"):
                    self.box.setToolTip("Depth (%s)" % TIP_TAIL)
                return
            plain = QtGui.QTextDocumentFragment.fromHtml(tip).toPlainText().strip() if "<" in tip else tip.strip()
            if not plain and self.box.objectName() == "lengthEdit":
                plain = "Depth"
            if not plain or "\n" in plain or len(plain) > 40:
                return          # a long help text: leave it
            self.box.setToolTip("%s (%s)" % (plain, TIP_TAIL))
        except Exception as _fw_err:
            _fw_log("pmvalues.py:sw-tip", _fw_err)

    def _remember(self):
        """A value typed into a length or angle field and taken goes to the recently used values."""
        raw, self._typed_raw = getattr(self, "_typed_raw", None), None
        try:
            if not raw or not recent_values_on() or self.equation or no_unit_row(self.box):
                return
            kind = self._kind()
            if kind not in ("length", "angle"):
                return
            remember_value(kind, raw)
        except Exception as _fw_err:
            _fw_log("pmvalues.py:remember", _fw_err)

    def _unfinished_mark(self, raw):
        """unitrow r2 (live SolidWorks 2024 read): letters typed after the number that are not yet a whole unit
        ("25c") hide the list and turn the text olive-yellow with a green check; a whole unit ("25cm") is black
        again. Mod/FreeWorks UnitRowSW. True while marked."""
        on = False
        try:
            from . import paths, pmunits
            if paths.params().GetBool("UnitRowSW", True) and self._kind() in ("length", "angle"):
                m = re.fullmatch(r"\s*[+-]?[\d.,]+\s*([A-Za-z\u00c5\u00b5\u03bc]+)\s*", raw or "")
                if m:
                    units = [u for u, _f in pmunits.UNITS] if self._kind() == "length" else ["deg", "rad"]
                    on = m.group(1).lower() not in [u.lower() for u in units] + ["a"]
        except Exception as _fw_err:
            _fw_log("pmvalues.py:unfinished", _fw_err)
        if on != bool(getattr(self, "_marked", False)):
            self._marked = on
            self.edit.setStyleSheet("QLineEdit { color: #b5a800; }" if on else "")
            if self.tick is not None:
                self.tick.setIcon(_green_tick() if on else self._grey_icon)
        return on

    def _units_menu(self, keys=False):
        from . import pmunits
        old = getattr(self, "_menu", None)
        if old is not None and _alive(old) and old.isVisible():
            if old.objectName() == "SWValueUnits":
                return old
            old.close()
        menu = self._new_menu(keys)
        menu.setObjectName("SWValueUnits")
        units = [u for u, _f in pmunits.UNITS] if self._kind() == "length" else ["deg", "rad"]
        for unit in units:
            menu.addAction(unit, lambda u=unit: self._replace(self._bare() + u))
        self._menu = menu
        popup = self.popup
        if popup is not None and _alive(popup) and popup.isVisible() and popup.count():
            # the sub-list opens to the right of the Units row, which stays up (SolidWorks)
            rect = popup.visualItemRect(popup.item(popup.count() - 1))
            popup.setCurrentRow(popup.count() - 1)
            menu.popup(popup.viewport().mapToGlobal(QtCore.QPoint(rect.right() + 2, rect.top())))
        else:
            menu.popup(self.box.mapToGlobal(QtCore.QPoint(self.box.width(), self.box.height())))
        return menu

    def _bare(self):
        text = self.edit.text().strip()
        from . import pmunits
        return pmunits.number_text(text) or text

    def _replace(self, value):
        if self.quantity:
            from .pmunits import native_lengths
            value = native_lengths(value)
        menu = getattr(self, "_menu", None)
        if menu is not None and _alive(menu) and menu.isVisible():
            menu.close()
        # A unit selection is part of the user's input. Keep the entry
        # recorded by the page in sync even when the final value equals
        # the stored value and Qt will not send valueChanged.
        if self.box.property("fw_sketch_length") or self.box.property("fw_sketch_angle"):
            self.edit.selectAll()
            self.edit.insert(value)
        else:
            self.edit.setText(value)
            self.edit.setModified(True)
            self.box.setProperty("swTyped", value)
        self.edit.setCursorPosition(len(value))
        self.edit.setFocus()
        self.hide_list()
        self._check_text(value)
        self.hide_list()

    def _show_tick(self, on):
        if self.edit is None:
            return
        if self.tick is None:
            pix = QtGui.QPixmap(14, 14)
            pix.fill(Qt.transparent)
            p = QtGui.QPainter(pix)
            p.setRenderHint(QtGui.QPainter.Antialiasing)
            pen = QtGui.QPen(QtGui.QColor(128, 128, 128), 2)
            p.setPen(pen)
            p.drawPolyline([QtCore.QPointF(2, 7), QtCore.QPointF(6, 11), QtCore.QPointF(12, 3)])
            p.end()
            self._grey_icon = QtGui.QIcon(pix)
            self.tick = self.edit.addAction(self._grey_icon, QtWidgets.QLineEdit.TrailingPosition)
            self.tick.setObjectName("SWValueTick")
            self.tick.setToolTip("Take the value")
            self.tick.triggered.connect(self.commit)
        self.tick.setVisible(on)
        # FreeCAD's fx label sits over the right end of a quantity box: the check mark takes its place
        for label in self.edit.findChildren(QtWidgets.QLabel):
            if on and label.isVisible():
                label.setProperty("swHiddenForTick", True)
                label.hide()
            elif not on and label.property("swHiddenForTick"):
                label.setProperty("swHiddenForTick", False)
                label.show()
        # Keep the native arrows. With the 26.3 theme, switching to NoButtons
        # while editing can collapse qt_spinbox_lineedit to one pixel.

    def done_typing(self):
        self.suggesting = False
        self.hide_list()
        if getattr(self, "_marked", False):
            self._marked = False
            self.edit.setStyleSheet("")
            if self.tick is not None:
                self.tick.setIcon(self._grey_icon)
        self._show_tick(False)

    def commit(self):
        """The check mark: the value is taken, as Enter does."""
        self.done_typing()
        if not self.quantity and self._take_text():
            self.box.editingFinished.emit()
            return
        if not self.quantity and self.box.property("swInvalid"):
            self.edit.selectAll()
            return
        ev = QtGui.QKeyEvent(QtCore.QEvent.KeyPress, Qt.Key_Return, Qt.NoModifier)
        QtWidgets.QApplication.sendEvent(self.edit, ev)
        self.box.editingFinished.emit()

    # ---- the equation
    def start_equation(self):
        self.equation = True
        self.hide_list()
        if self.edit is not None:
            self.edit.setText("=")
            self.edit.setCursorPosition(1)
        self.show_list()

    def end_equation(self):
        self.equation = False
        self.hide_list()
        self._unblue()

    def _unblue(self):
        if getattr(self, "_linkblue", False) and self.edit is not None:
            self._linkblue = False
            self.edit.setStyleSheet("")

    def choices(self):
        obj = _edited_object()
        dialog = Gui.Control.activeDialog()
        panel_obj = getattr(dialog, "obj", None) if dialog else None
        doc = (panel_obj or obj).Document if (panel_obj or obj) is not None else App.ActiveDocument
        out = []
        if doc is not None:
            for name, raw, got in equations.variables(doc):
                shown = got if got is not None else raw
                out.append(('"%s"' % name, "%s = %s" % (name, shown), "Global Variables"))
        for f in FUNCTIONS:
            out.append((f, f, "Functions"))
        for c in CONSTANTS:
            out.append((c, c, "Constants"))
        return out

    def show_list(self):
        if self.popup is None:
            self.popup = _Choices(self)
        self.popup.clear()
        self.popup.setStyleSheet("")
        group = None
        for insert, shown, kind in self.choices():
            if kind != group:
                group = kind
                head = QtWidgets.QListWidgetItem(kind)
                head.setFlags(Qt.NoItemFlags)
                font = head.font()
                font.setBold(True)
                head.setFont(font)
                self.popup.addItem(head)
            item = QtWidgets.QListWidgetItem("    " + shown)
            item.setData(Qt.UserRole, insert)
            self.popup.addItem(item)
        rows = min(self.popup.count(), 12)
        row = self.popup.sizeHintForRow(0) if self.popup.count() else 18
        place_suggestions(self.box, self.popup, max(self.box.width(), 180),
                          row * rows + 2 * self.popup.frameWidth() + 2)
        self.popup.setCurrentRow(-1)
        self.popup.show()
        self.popup.raise_()

    def hide_list(self):
        self.suggesting = False
        self.close_side()
        if self.popup is not None:
            self.popup.hide()

    def _focus_left(self):
        """The focus went to another window or field with the list still up: the list goes. Not after a press
        on the list itself, which can make it the active window (Windows): the pick is still to come."""
        if not (_whole(self.box) and _whole(self.edit)) or self.edit.hasFocus():
            return
        lists = [w for w in (self.popup, self.side()) if w is not None and w.isVisible()]
        if QtWidgets.QApplication.activeWindow() in lists or (
                QtWidgets.QApplication.mouseButtons() != Qt.NoButton
                and any(w.geometry().contains(QtGui.QCursor.pos()) for w in lists)):
            return
        self.hide_list()
        self._show_tick(False)

    def shown(self):
        return self.popup is not None and self.popup.isVisible()

    def pick(self, item, keys=False):
        insert = item.data(Qt.UserRole)
        if not insert or self.edit is None:
            return
        if insert == "\x01":
            self._units_menu(keys)
            return
        if insert == "\x02":
            self._functions_menu(keys)
            return
        if insert == "\x03":
            self._file_props_menu(keys)
            return
        if insert.startswith("\x00"):
            self._replace(insert[1:])
            return
        text = self.edit.text()
        pos = self.edit.cursorPosition()
        self.edit.setText(text[:pos] + insert + text[pos:])
        at = pos + len(insert)
        if insert.endswith(")"):
            at = pos + insert.index("(") + 1       # inside the brackets
        self.edit.setCursorPosition(at)
        self.edit.setFocus()
        self.hide_list()

    def _move(self, down):
        rows = [i for i in range(self.popup.count()) if self.popup.item(i).flags() & Qt.ItemIsSelectable]
        if not rows:
            return
        cur = self.popup.currentRow()
        if cur not in rows:
            self.popup.setCurrentRow(rows[0] if down else rows[-1])
            return
        i = rows.index(cur) + (1 if down else -1)
        self.popup.setCurrentRow(rows[max(0, min(len(rows) - 1, i))])

    def _link(self, tab=False):
        """Enter (or Tab) on "=...": the equation is linked; Tab then moves on as in SolidWorks."""
        text = self.edit.text().strip()
        if text.startswith(MARK.strip()):
            text = text[1:].strip()
        if self.equation and re.fullmatch(r'"[^"]+"', text):
            text = "=" + text           # recentvals r3: a picked File Property ("SW-Mass") is a link
        if not text.startswith("="):
            self.end_equation()
            return False
        if binding(self.box) is None:
            # a field with no property behind it yet (the page makes its feature on OK): the equation's
            # value is taken, as SolidWorks takes "=10*2" in any PM field; one that names a Global
            # Variable ("R1") is kept for the page, which links its feature to it on OK (Σ)
            try:
                value = _equation_value(self.box, text[1:])
            except ValueError as error:
                pmmessage.invalid(self.box, "The equation \"%s\" could not be worked out." % text)
                _fw_log("pmvalues.py:link-plain", error)
                self.edit.selectAll()
                return True
            pmmessage.valid(self.box)
            self.end_equation()
            linked = _names_something(text[1:])
            set_pending(self.box, text[1:].strip() if linked else "", value)    # before the value: the page rebuilds on it
            _set_value(self.box, value)
            if linked and self.edit is not None:
                self.edit.setText(MARK + self.edit.text())
            self.box.editingFinished.emit()
            return not tab
        try:
            value = link(self.box, text[1:].strip())
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: equation not taken: %s\n" % error)
            pmmessage.invalid(self.box, "The equation \"%s\" could not be worked out." % text)
            self.edit.selectAll()
            return True
        pmmessage.valid(self.box)
        self.end_equation()
        if value is not None:
            self.show_result(value)
        return not tab

    def show_result(self, value):
        """The field shows the equation's result with Σ in front (SolidWorks' linked dimension)."""
        _set_value(self.box, value)
        if self.edit is not None:
            self.edit.setText(MARK + self.edit.text())

    def _show_linked(self):
        """After the focus leaves a field linked to an equation: its result again, with Σ."""
        if not (_whole(self.box) and _whole(self.edit)) or self.edit.hasFocus():
            return
        bound = binding(self.box)
        if bound is None:
            return
        obj, prop = bound
        if self.edit.text().startswith(MARK.strip()) and self.edit.text().rstrip()[-1:].isalpha():
            return
        blocked = self.box.blockSignals(True)
        try:
            value = getattr(obj, prop)
            if hasattr(value, "Unit"):
                self.box.setProperty("value", value)    # the unit too: the re-read lost it
            else:
                _set_value(self.box, float(value))
            self.edit.setText(MARK + self.edit.text().lstrip(MARK.strip()).strip())
        except Exception as _fw_err:
            _fw_log("pmvalues.py:show_linked", _fw_err)
        finally:
            self.box.blockSignals(blocked)

    def eventFilter(self, watched, event):
        if not isinstance(event, QtCore.QEvent):
            return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
        kind = event.type()
        if (watched is self.edit and kind in (QtCore.QEvent.MouseButtonDblClick, QtCore.QEvent.MouseButtonRelease)
                and event.button() == Qt.LeftButton and not self.equation):
            # A double-click picks the whole value, as SolidWorks' boxes do. Qt stops at the decimal
            # point, and 5 typed over 10.00 made 10.5. Again on the release: a shaky hand moves in between.
            double = kind == QtCore.QEvent.MouseButtonDblClick
            if double or self.double:
                self.edit.selectAll()
            self.double = double
            return double
        if kind in (QtCore.QEvent.FocusOut, QtCore.QEvent.Hide, QtCore.QEvent.KeyPress) and not (_whole(self.box) and _whole(self.edit)):
            return False        # the panel is closing: nothing to take
        if (kind == QtCore.QEvent.FocusOut and isinstance(event, QtGui.QFocusEvent)
                and event.reason() == Qt.PopupFocusReason):
            menu = getattr(self, "_menu", None)
            if menu is not None and QtWidgets.QApplication.activePopupWidget() is menu:
                # Let the user choose the unit before interpreting the
                # number. Otherwise 12.7 enters the undo stack as inches.
                return True
        if kind == QtCore.QEvent.Wheel and watched is self.box:
            if event.modifiers() & Qt.AltModifier:
                delta = event.angleDelta().y() or event.angleDelta().x()
                if delta:
                    self._alt_step(1 if delta > 0 else -1)
                return True
            return False
        if kind == QtCore.QEvent.KeyPress:
            key, mods = event.key(), event.modifiers()
            if key in (Qt.Key_Up, Qt.Key_Down) and (mods & Qt.AltModifier) and not self.shown():
                self._alt_step(1 if key == Qt.Key_Up else -1)
                return True
            if self.edit is not None and (watched is self.edit or watched is self.box):
                if key in (Qt.Key_Return, Qt.Key_Enter) and self.side() is not None:
                    self.hide_list()        # Enter takes the number, not the row the pointer rests on
                text = self.edit.text()
                all_selected = self.edit.hasSelectedText() and self.edit.selectedText() == text
                if event.text() == "=" and (all_selected or not text or self.edit.cursorPosition() == 0
                                            or text.startswith(MARK.strip())):
                    self.start_equation()
                    return True
                if self.equation or text.lstrip().startswith("="):
                    if self.shown():
                        if key in (Qt.Key_Down, Qt.Key_Up):
                            self._move(key == Qt.Key_Down)
                            return True
                        if key in (Qt.Key_Return, Qt.Key_Enter) and self.popup.currentItem() is not None:
                            self.pick(self.popup.currentItem())
                            return True
                        if key == Qt.Key_Escape:
                            self.hide_list()
                            return True
                    if key in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Tab):
                        return self._link(tab=key == Qt.Key_Tab)
                    if key == Qt.Key_Escape:
                        self.end_equation()
                        return False
                    return False
                if self.suggesting and self.shown():
                    if key in (Qt.Key_Down, Qt.Key_Up):
                        self._move(key == Qt.Key_Down)
                        return True
                    if key in (Qt.Key_Return, Qt.Key_Enter) and self.popup.currentItem() is not None:
                        self.pick(self.popup.currentItem(), keys=True)
                        return True
                    if key == Qt.Key_Escape:
                        self.hide_list()
                        return True
                if key in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Tab, Qt.Key_Backtab, Qt.Key_Escape):
                    self.done_typing()      # SolidWorks: the list and the check mark go on Enter
                if key in (Qt.Key_Return, Qt.Key_Enter) and not self.quantity:
                    if self._take_text():
                        self.box.editingFinished.emit()
                        return True
                    if self.box.property("swInvalid"):
                        self.edit.selectAll()
                        return True
                if key in (Qt.Key_Tab, Qt.Key_Backtab) and not self.quantity and self._take_text():
                    self.box.editingFinished.emit()     # SolidWorks: Tab takes "0.5in" too
                    return False                        # and the focus goes on
        if kind == QtCore.QEvent.FocusOut and watched is self.box and not self.quantity and not self.shown() \
                and not self.equation:
            if self._take_text():               # the box gets the focus-out (its line edit is a proxy):
                self.box.editingFinished.emit() # read "0.5in" before Qt puts the old value back
        if kind == QtCore.QEvent.Hide and watched is self.box and self.shown():
            self.hide_list()                    # the page closed (OK) with the list still up
        if kind == QtCore.QEvent.FocusOut and self.quantity and self.box.property(EQ) and not self.equation:
            QtCore.QTimer.singleShot(0, self._show_linked)  # FreeCAD's box re-reads "Σ 20.00 mm" as 0.00
        # The box gets the focus-out: its line edit is a proxy and hears of it only in boxes of our own.
        if kind == QtCore.QEvent.FocusOut and (watched is self.edit or watched is self.box) \
                and not (isinstance(event, QtGui.QFocusEvent) and event.reason() == Qt.PopupFocusReason):
            if self.shown():
                QtCore.QTimer.singleShot(150, self, self._focus_left)
            else:
                self._show_tick(False)
                if watched is self.edit and not self.quantity:
                    self._take_text()
        if kind == QtCore.QEvent.ShortcutOverride and watched is self.edit and self.equation:
            event.accept()      # the letters are ours, not the window's shortcuts
            return True
        return False


_reverse = {}


def reverse_icon():
    """SolidWorks' Reverse Direction button picture: the icon pack's when it has one, else two
    arrows drawn here (one up, one down) in the look's blue."""
    icon = _reverse.get("icon")
    if icon is not None:
        return icon
    icon = icons.family("PM_REVERSE_DIRECTION") if icons.available() else QtGui.QIcon()
    if not icons.paints(icon):
        icon = QtGui.QIcon()
        for size in (16, 20, 24, 32):
            pix = QtGui.QPixmap(size, size)
            pix.fill(Qt.transparent)
            painter = QtGui.QPainter(pix)
            painter.setRenderHint(QtGui.QPainter.Antialiasing)
            pen = QtGui.QPen(QtGui.QColor("#2b6fd6"), max(1.5, size / 10.0), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
            painter.setPen(pen)
            painter.setBrush(QtGui.QColor("#2b6fd6"))
            m, head = size * 0.15, size * 0.22
            xl, xr = size * 0.33, size * 0.67
            painter.drawLine(QtCore.QPointF(xl, size - m), QtCore.QPointF(xl, m + head * 0.6))
            painter.drawLine(QtCore.QPointF(xr, m), QtCore.QPointF(xr, size - m - head * 0.6))
            up = QtGui.QPolygonF([QtCore.QPointF(xl, m), QtCore.QPointF(xl - head * 0.7, m + head), QtCore.QPointF(xl + head * 0.7, m + head)])
            down = QtGui.QPolygonF([QtCore.QPointF(xr, size - m), QtCore.QPointF(xr - head * 0.7, size - m - head), QtCore.QPointF(xr + head * 0.7, size - m - head)])
            painter.drawPolygon(up)
            painter.drawPolygon(down)
            painter.end()
            icon.addPixmap(pix)
    _reverse["icon"] = icon
    return icon


def _green_tick():
    pix = QtGui.QPixmap(14, 14)
    pix.fill(Qt.transparent)
    p = QtGui.QPainter(pix)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    p.setPen(QtGui.QPen(QtGui.QColor(0x1E, 0x9E, 0x3A), 2.2))
    p.drawPolyline([QtCore.QPointF(2, 7), QtCore.QPointF(6, 11), QtCore.QPointF(12, 3)])
    p.end()
    return QtGui.QIcon(pix)


def no_unit_row(box):
    """unitrow r1: SolidWorks 2026 shows no Units row under the dimension PropertyManager's Primary Value (PC read
    12-18). Mod/FreeWorks UnitRowSW off = the row as before."""
    try:
        from . import paths
        return box.objectName() == "SWDimensionValue" and paths.params().GetBool("UnitRowSW", True)
    except Exception:
        return False


def install(view):
    """Every spin box on the page gets its Field (once)."""
    for box in view.findChildren(QtWidgets.QAbstractSpinBox):
        if box.property(DONE):
            continue
        box.setProperty(DONE, True)
        if isinstance(box, QtWidgets.QSpinBox):
            _watch_count(box)           # whole numbers: only SolidWorks' range message (pkg126)
            continue
        Field(box)


def _watch_count(box):
    edit = box.lineEdit()

    def check(text, box=box):
        raw = text
        if box.suffix() and raw.endswith(box.suffix()):
            raw = raw[:-len(box.suffix())]
        if box.prefix() and raw.startswith(box.prefix()):
            raw = raw[len(box.prefix()):]
        try:
            value = int(raw.strip())
        except ValueError:
            pmmessage.valid(box)
            return
        if not _out_of_range(box, value):
            pmmessage.valid(box)
    if edit is not None:
        edit.textEdited.connect(check)
