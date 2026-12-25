# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Dimension PropertyManager in a 2D sketch: it opens when one dimension is picked, and
for the dimension Smart Dimension has just placed. Three tabs, as in SolidWorks:

Value   Favorites (apply, add or update, delete, save, load), Tolerance/Precision (tolerance type,
        variations, unit precision), Primary Value (the name and the value, both live), Dimension
        Text (text around <DIM>, with the symbol buttons) and Dual Dimension.
Leaders Witness/Leader Display (arrows outside, inside or smart; Radius, Diameter or Linear for a
        circle or arc: Radius and Diameter switch the dimension itself) and Arc Condition (a
        dimension from a circle's centre measured to its Center, Min or Max).
Other   Override Units, Text Fonts and Options (Read only, Driven).

The value, name, Driven, Radius/Diameter and Arc Condition change the sketch; the display settings
are kept with the dimension in the sketch (its FWDimensionStyles property, by dimension name). The
dimension's label in the sketch shows them as SolidWorks does: precision, tolerance, the text
around <DIM> and the dual value (Labels below); arrows and fonts are kept for the drawing's
dimensions. Read only blocks the Modify box and the value box."""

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
import time

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets

from . import contextbar, relationspm, sketchtoolpm
from .widgets import alive

Qt = QtCore.Qt
PROPERTY = "FWDimensionStyles"
FAVORITES = "User parameter:BaseApp/Preferences/Mod/FreeWorks/DimensionFavorites"
DIMENSIONAL = ("Distance", "DistanceX", "DistanceY", "Radius", "Diameter", "Angle")
LENGTH_UNITS = (("Millimeters", "mm", 1.0), ("Centimeters", "cm", 10.0), ("Meters", "m", 1000.0),
                ("Microns", "um", 0.001), ("Inches", "in", 25.4), ("Feet", "ft", 304.8))
TOLERANCES = ("None", "Basic", "Bilateral", "Limit", "Symmetric", "MIN", "MAX")
FITS = ("Fit", "Fit with tolerance", "Fit (tolerance only)")      # option FwDimFitTolerances
FIT_OPTION = "FwDimFitTolerances"         # Sketcher/General, on by default
FIT_CLASSES = ("User Defined", "Clearance", "Transitional", "Press")


def fits_on():
    """Tolerance/Precision offers Fit, Fit with tolerance and Fit (tolerance only), with
    Classification, Hole fit and Shaft fit (SOLIDWORKS, ISO 286). Off: the list as before."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/Sketcher/General").GetBool(FIT_OPTION, False)
    except Exception:
        return False


def tolerance_types():
    return TOLERANCES + FITS if fits_on() else TOLERANCES


def shaft_choices(cls, hole):
    """Shaft fits the Classification offers for the hole fit (all of them for User Defined)."""
    from .drawdimpm import CLASSES, SHAFT_FITS
    pairs = CLASSES.get(cls)
    if not pairs:
        return list(SHAFT_FITS)
    picks = [p.split("/")[1] for p in pairs if p.split("/")[0] == hole] or [p.split("/")[1] for p in pairs]
    return [""] + [x for x in SHAFT_FITS if x in picks]


def fit_parts(value, st, factor=1.0):
    """(class text such as "H7/g6", (upper, lower) deviations in the shown unit or None)."""
    from .drawdimpm import fit_deviations, fit_text
    hole, shaft = st.get("hole_fit", ""), st.get("shaft_fit", "")
    devs = fit_deviations(value, hole) if hole else (fit_deviations(value, shaft) if shaft else None)
    if devs:
        devs = (devs[0] / factor, devs[1] / factor)
    return fit_text(hole, shaft), devs
DOCUMENT = -1       # the Unit Precision entry that follows the document (SolidWorks' ".12 (Document)")
PRECISIONS = (("None", 0), (".1", 1), (".12", 2), (".123", 3), (".1234", 4), (".12345", 5),
              (".123456", 6), (".1234567", 7), (".12345678", 8))
SYMBOLS = (("Diameter", "Ø"), ("Degree", "°"), ("Plus/Minus", "±"), ("Centerline", "℄"),
           ("Square", "□"), ("Counterbore", "⌴"), ("Countersink", "⌵"), ("Depth", "↧"))
ARROWS = ("Outside", "Inside", "Smart")
DEFAULT = {"upper": False, "tolerance": "None", "plus": 0.0, "minus": 0.0, "precision": 2, "tol_precision": 2,
           "above": "", "before": "", "after": "", "below": "", "dual": False, "dual_precision": 2,
           "arrows": "Smart", "leader": "", "override": False, "unit": "mm",
           "doc_font": True, "font": "", "read_only": False, "fit_class": "User Defined", "hole_fit": "",
           "shaft_fit": ""}
STYLE_KEYS = ("upper", "tolerance", "plus", "minus", "precision", "tol_precision", "above", "before", "after",
              "below", "dual", "dual_precision", "arrows", "override", "unit", "doc_font", "font", "fit_class",
              "hole_fit", "shaft_fit")


def _around(before, middle, after):
    """Text before and after the value, a space between; none inside brackets (dimparens-1121:
    "(150.00)", as the Add Parentheses button writes it)."""
    head = before + ("" if before.endswith("(") else " ") if before else ""
    tail = ("" if after.startswith(")") else " ") + after if after else ""
    return head + middle + tail


PARENS = re.compile(r"\(\s*<DIM>\s*\)")


# --------------------------------------------------------------------------- styles kept in the sketch
def styles(sketch):
    if isinstance(sketch, _Snapshot):
        return sketch.entries
    try:
        return json.loads(getattr(sketch, PROPERTY, "") or "{}")
    except Exception:
        return {}


def unit_of(st, doc=None):
    """(symbol, size in mm) a dimension's length is written in: its Override Units, else the document's
    length unit (inches in an IPS part, as SolidWorks)."""
    if st.get("override"):
        for _n, u, f in LENGTH_UNITS:
            if u == st.get("unit"):
                return u, f
    try:
        from . import unitspage
        return unitspage.length_unit(doc)
    except Exception:
        return "mm", 1.0


def _document_precision(doc, angle):
    from . import docstyle
    if angle:
        angular = docstyle._v(doc, "Angle", "Primary precision", None)
        if angular is not None:
            return docstyle._decimals(angular)
    return int(docstyle.part_style(doc)["precision"])


def style_of(sketch, index):
    c = sketch.Constraints[index]
    out = dict(DEFAULT)
    own = styles(sketch).get(c.Name or "", {})
    if "precision" not in own:
        # SolidWorks: a dimension's precision is the document's (Document Properties > Units decimals) until set
        try:
            angle = is_angle(c)
            out["precision"] = (sketch.precision(angle) if isinstance(sketch, _Snapshot)
                                else _document_precision(sketch.Document, angle))
        except Exception as _fw_err:
            _fw_log("dimensionpm.py:style_of", _fw_err)
    out.update(own)
    return out


def next_name(sketch):
    used = {k.Name for k in sketch.Constraints if k.Name}
    n = 1
    while "D%d" % n in used:
        n += 1
    return "D%d" % n


def shown_name(sketch, index):
    """SolidWorks' name of the dimension: its own, else the D# it will get."""
    from .fwsketch.modifybox import unique_dimension_name
    return sketch.Constraints[index].Name or unique_dimension_name(sketch, index)


def _named(sketch, index):
    """The dimension's name; SolidWorks' D1, D2... given to an unnamed one."""
    c = sketch.Constraints[index]
    if c.Name:
        return c.Name
    name = shown_name(sketch, index)
    sketch.renameConstraint(index, name)
    return name


def rename(sketch, index, text):
    """The dimension's new name; its tolerance, precision and texts, kept under the name, go with it."""
    from . import rcmenus
    old, data = sketch.Constraints[index].Name, styles(sketch)
    sketch.renameConstraint(index, text)
    rcmenus.move_dimension_keys(sketch, old or "#%d" % index, text)
    if old and old in data:
        data[text] = data.pop(old)
        setattr(sketch, PROPERTY, json.dumps(data, sort_keys=True))


def set_style(sketch, index, **values):
    name = _named(sketch, index)
    if PROPERTY not in sketch.PropertiesList:
        sketch.addProperty("App::PropertyString", PROPERTY, "FreeCAD",
                           "Dimension display settings (tolerance, precision, text...)")
        try:
            sketch.setEditorMode(PROPERTY, 2)
        except Exception as _fw_err:
            _fw_log("dimensionpm.py:107", _fw_err)
    data = styles(sketch)
    entry = data.get(name, {})
    entry.update(values)
    if entry.get("precision") == DOCUMENT:
        entry.pop("precision")      # (Document): the document's decimals, also when they change later
    # an explicit precision is kept even when it is the default's: the document's may differ
    data[name] = {k: v for k, v in entry.items() if DEFAULT.get(k) != v or k == "precision"}
    setattr(sketch, PROPERTY, json.dumps(data, sort_keys=True))


def read_only(sketch, index):
    try:
        return bool(style_of(sketch, index).get("read_only"))
    except Exception:
        return False


def is_angle(c):
    return c.Type == "Angle"


def text_of(sketch, index):
    """The dimension as SolidWorks would write it with its display settings."""
    c = sketch.Constraints[index]
    st = style_of(sketch, index)
    if is_angle(c):
        value, unit = math.degrees(c.Value), "°"
    else:
        symbol, factor = (sketch.length_unit if isinstance(sketch, _Snapshot) and not st["override"]
                          else unit_of(st, sketch.Document))
        # Only edge conditions can have an offset from the stored datum.
        measured = (shown_value(sketch, index) if c.Type == "Distance" and (st.get("arc") or st.get("arc2"))
                    else c.Value)
        value, unit = measured / factor, ""
    p = int(st["precision"])
    tp = int(st["tol_precision"])
    main = ("%%.%df" % p) % value + unit
    if is_angle(c) and st["tolerance"] == "None" and "precision" not in styles(sketch).get(c.Name or "", {}):
        # Smart trailing zeros keep fractional precision but trim whole angles.
        from . import docstyle
        doc = sketch.Document
        trailing = docstyle._v(doc, "Dimensions", "Trailing zeroes, dimensions", "Smart")
        main = docstyle.number(value, p, trailing=trailing, how=docstyle.rounding(doc)) + unit
    prefix = {"Radius": "R", "Diameter": "Ø"}.get(c.Type, "")
    if st["leader"] == "Radius":
        prefix = "R"
    elif st["leader"] in ("Diameter", "Linear"):
        prefix = "Ø"
    t = st["tolerance"]
    if t == "Basic":
        main = "[%s%s]" % (prefix, main)
        prefix = ""
    elif t == "Bilateral":
        main += " +%s/-%s" % (("%%.%df" % tp) % st["plus"], ("%%.%df" % tp) % st["minus"])
    elif t == "Symmetric":
        main += " ±" + ("%%.%df" % tp) % st["plus"]
    elif t == "Limit":
        main = "%s-%s" % (("%%.%df" % p) % (value + st["plus"]), ("%%.%df" % p) % (value - st["minus"]))
    elif t in ("MIN", "MAX"):
        main += " " + t
    elif t in FITS and not is_angle(c):
        fit, devs = fit_parts(measured, st, factor)
        tol = " %s/%s" % (("%%+.%df" % tp) % devs[0], ("%%+.%df" % tp) % devs[1]) if devs else ""
        if t == "Fit":
            main += " " + fit if fit else ""
        elif t == "Fit with tolerance":
            main += (" %s (%s)" % (fit, tol.strip()) if fit and tol else (" " + fit if fit else tol))
        else:
            main += tol
    out = prefix + main
    if st["dual"] and not is_angle(c):
        dual = 1.0 if symbol in ("in", "ft") else 25.4     # the other unit: mm for inches
        out += " [%s]" % (("%%.%df" % int(st["dual_precision"])) % (measured / dual))
    out = _around(st["before"], out, st["after"])
    lines = [s for s in (st["above"], out, st["below"]) if s]
    text = "\n".join(lines)
    return text.upper() if st.get("upper") else text


def styled(sketch, index):
    """True when the dimension has display settings of its own (anything off the defaults)."""
    c = sketch.Constraints[index]
    entry = styles(sketch).get(c.Name or "", {})
    return any(k in STYLE_KEYS and v != DEFAULT[k] for k, v in entry.items())


# --------------------------------------------------------------------------- on the sketch itself
def _clear_arrows(label, constraint, field, pixel, previous):
    """Allow short native dimensions to move outside their arrows on zoom.

    Only adjust the view node. Leave the actual label coordinates, text,
    precision, drag handles and Undo stack under Sketcher's control.
    """
    if field.getNum() != 1 or str(label.datumtype.get()) not in ("DISTANCE", "DISTANCEX", "DISTANCEY"):
        return
    position = label.getField("param2")
    if position is None:
        return
    saved = float(constraint.LabelPosition)
    half = abs(float(constraint.Value)) * 0.5
    if not math.isfinite(saved) or abs(saved) > 1e10 or not 0 < half < 1e10:
        return
    font = max(13.0, float(label.size.getValue()))
    margin = pixel * font * (1.1 + 0.38 * len(str(field[0])))
    current = position.getValue()
    if (not math.isclose(current, saved, rel_tol=1e-6, abs_tol=pixel * 0.1)
            and (previous is None or not math.isclose(current, previous, rel_tol=1e-6, abs_tol=pixel * 0.1))):
        return  # a native drag or another renderer owns the current value
    target = saved
    if abs(abs(saved) - half) < margin:
        target = math.copysign(half + margin, saved)
    # Coin stores the field as a float. Avoid repainting for rounding noise.
    if not math.isclose(position.getValue(), target, rel_tol=1e-6, abs_tol=pixel * 0.1):
        position.setValue(target)
    return target if target != saved else None


class Labels(QtCore.QObject):
    """Writes each styled dimension's SolidWorks text (precision, tolerance, text around <DIM>,
    dual units) into its label in the sketch, so the sketch shows it as SolidWorks does. The
    Sketcher redraws its labels with its own text on every change, so the text is put back on a
    short timer, only on dimensions that have settings of their own."""

    def __init__(self):
        super().__init__()
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(250)
        self.timer.timeout.connect(self.apply)
        self.timer.start()
        self.written = {}

    def after_edit(self, doc):
        """Refresh angular and round dimensions after a commit, Undo or Redo, outside the solver."""
        page = current()
        if page is not None and page.doc is doc and getattr(page, "_radial", None):
            QtCore.QTimer.singleShot(0, page.refresh_radial)
        if ((getattr(self, "angles", False) or getattr(self, "round_labels", False))
                and self.texts_for[1] == doc.Name
                and self.timer.remainingTime() > 15):
            self.timer.start(15)

    def apply(self):
        if self.timer.interval() != 250:
            self.timer.setInterval(250)
        sketch = contextbar.sketch_in_edit()
        if sketch is None:
            self.angles = self.round_labels = False
            return
        # fix233 (look audit U3): with units hidden, FreeCAD writes every dimension at full precision
        # ("64.9106"); SolidWorks draws the document's (Units decimals, "64.91"). Plain numbers are
        # rewritten too, not only dimensions with settings of their own.
        plain = _hide_units()
        if not sketch.ConstraintCount:
            return
        try:
            from .fwsketch import glyphrows
            gdoc = Gui.ActiveDocument
            view = gdoc.ActiveView if gdoc is not None else None
            if view is None or not hasattr(view, "getSceneGraph"):
                return
            group = glyphrows.find(view)[1]
            if group is None:
                return
            # fix238: read the constraints and the styles once per pass, and keep each label's text
            # for a while: a drag in a 1000-line sketch redraws every label on every move, and
            # working each text out again took ~0.3 s per move (f75: 500 ms per drag step); kept 3 s
            cons = sketch.Constraints
            count = len(cons)
            entries = styles(sketch)
            own_names = {name for name, entry in entries.items()
                         if any(key in STYLE_KEYS and v != DEFAULT[key] for key, v in entry.items())}
            # Edge selection changes what is measured. It is independent
            # of the cosmetic options saved in dimension favorites.
            edges = {name for name, st in entries.items() if st.get("arc") == "Max" or st.get("arc2")}
            now = time.time()
            cache = self.__dict__.setdefault("texts", {})
            snap = _Snapshot(sketch, cons, entries)
            decimals = App.ParamGet("User parameter:BaseApp/Preferences/Units").GetInt("Decimals", 2)
            look = (getattr(sketch, PROPERTY, "") or "", sketch.Document.Name, sketch.Name,
                    getattr(sketch.Document, "Meta", None), snap.length_unit, plain, decimals)
            changed = look != self.__dict__.get("texts_for")
            if changed:
                # A label we wrote is no longer authoritative after a change
                # to its precision or to the document's dimension settings.
                self.written.clear()
            if now - self.__dict__.get("texts_at", 0.0) > 3.0 or changed:
                cache.clear()       # a style changed (or another sketch): every text again
                self.texts_at, self.texts_for = now, look

            self.angles = self.round_labels = False

            def datum_key(k):
                c = cons[k]
                return (k, c.Name, c.Type, c.Value, c.First, c.FirstPos, c.Second, c.SecondPos, c.Driving)

            def text_for(k, key=None):
                key = key or datum_key(k)
                text = cache.get(key)
                if text is None:
                    text = cache[key] = text_of(snap, k)
                return text

            from . import dimdisplay
            pixel = dimdisplay._pixel(view)
            if changed or not hasattr(self, "_arrow_offsets"):
                self._arrow_offsets = {}
            for k in range(min(count, group.getNumChildren())):      # a label's group sits at the constraint's index
                if cons[k].Type not in DIMENSIONAL:
                    continue
                sep = group.getChild(k)
                label = glyphrows.label_of(sep)
                if label is None:
                    continue
                field = label.getField("string")
                if field is None:
                    continue
                if cons[k].Type in ("Distance", "DistanceX", "DistanceY"):
                    try:
                        self._arrow_offsets[k] = _clear_arrows(
                            label, cons[k], field, pixel, self._arrow_offsets.get(k))
                    except Exception as error:
                        _fw_log("dimensionpm.py:arrow-clearance", error)
                name = cons[k].Name or ""
                own = name in own_names
                if name in edges and cons[k].Type == "Distance":
                    # A changed radius can alter the displayed span while
                    # the solver's near-edge distance remains unchanged.
                    text = " ".join(text_of(snap, k).split("\n"))
                    if not own:
                        if not plain:
                            text += " " + snap.length_unit[0]
                        if not cons[k].Driving:
                            text = "(" + text + ")"
                    if field.getNum() != 1 or str(field[0]) != text:
                        field.setValue(text)
                    self.written.pop(k, None)
                    continue
                if cons[k].Type in ("Radius", "Diameter"):
                    self.round_labels = True
                    # The native diameter draws two arc extensions. For an
                    # outside value the reference has only the extension
                    # towards the text. Keep param4 on that side, including
                    # when the value lies beyond the end of the sketch arc.
                    if cons[k].Type == "Diameter" and cons[k].LabelDistance > 0:
                        far = label.getField("param6")
                        if far is not None and far.getValue() and str(label.datumtype.get()) == "DIAMETER":
                            far.setValue(0.0)
                if cons[k].Type == "Angle" and field.getNum() == 1:
                    try:
                        from . import dimdisplay
                        raw = str(field[0]).strip()
                        simple = plain and (not raw or PLAIN.fullmatch(raw))
                        value = text_for(k) if simple else ""
                        if not PLAIN.fullmatch(value):
                            value = ""
                        if dimdisplay.angle_label(view, snap, cons[k], sep, label, value):
                            self.angles = True
                            self.written.pop(k, None)
                            continue
                    except Exception as error:
                        _fw_log("dimensionpm.angle", error)
                if not own:
                    if not plain or field.getNum() != 1:
                        continue
                    shown = str(field.get()).strip().strip('"')
                    # A delayed native redraw can leave our old string on
                    # the same node after the dimension itself has changed.
                    key = datum_key(k)
                    if (shown, key) == self.written.get(k):
                        continue
                    m = PLAIN.match(shown)
                    if m is None:
                        continue        # a name, an expression or a format of the user's own: left as it is
                    text = text_for(k, key)
                    if not cons[k].Driving:
                        text = "(%s)" % text     # follow changes in reference state too
                    if shown != text:
                        field.setValue(text)
                    self.written[k] = (text, key)
                    continue
                text = " ".join(text_for(k).split("\n"))
                if field.getNum() != 1 or str(field[0]) != text:
                    field.setValue(text)
                    self.written.pop(k, None)
        except Exception as _fw_err:
            _fw_log("dimensionpm.py:220", _fw_err)


class _Snapshot:
    """fix238: the sketch for reading only, with its Constraints and Geometry read once (each read
    of those properties copies the whole list: 1100 constraints and 1000 lines per dimension)."""

    def __init__(self, sketch, cons, entries=None):
        self._sketch = sketch
        self.Constraints = cons
        self.entries = styles(sketch) if entries is None else entries
        self.length_unit = unit_of({}, sketch.Document)
        self._precision = {}
        self._geometry = None
        setattr(self, PROPERTY, getattr(sketch, PROPERTY, "") or "")

    def precision(self, angle):
        if angle not in self._precision:
            self._precision[angle] = _document_precision(self.Document, angle)
        return self._precision[angle]

    @property
    def Geometry(self):
        if self._geometry is None:
            self._geometry = self._sketch.Geometry
        return self._geometry

    def __getattr__(self, name):
        return getattr(self._sketch, name)


_labels = None

# FreeCAD's own text of a dimension with units hidden: a number, maybe R or a diameter sign before it,
# a degree sign after it, in brackets when driven
PLAIN = re.compile(r"^(\()?\s*(?:R|\u2300|\u00d8|\u00f8)?\s*-?[0-9]+(?:[.,][0-9]+)?(?:e[-+]?[0-9]+)?\s*(?:\u00b0)?\s*\)?$")


def _hide_units():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/Sketcher").GetBool("HideUnits", False)
    except Exception:
        return False


# --------------------------------------------------------------------------- Arc Condition
def arc_condition(sketch, index):
    """("Center" | "Min" | "Max", circle geo, (point geo, pos)) for a dimension from a circle's
    centre or edge to a point; None for any other dimension."""
    import Part
    c = sketch.Constraints[index]
    # Edge distance is radial. Switching a horizontal or vertical
    # dimension to that constraint would silently change its direction.
    if c.Type != "Distance":
        return None
    geos = sketch.Geometry

    def round_(g):
        return 0 <= g < len(geos) and isinstance(geos[g], (Part.Circle, Part.ArcOfCircle))

    def line_(g):
        return (0 <= g < len(geos) and isinstance(geos[g], Part.LineSegment)) or g in (-1, -2)
    if c.FirstPos == 3 and round_(c.First) and c.Second >= -2 and c.SecondPos in (1, 2, 3):
        return "Center", c.First, (c.Second, c.SecondPos)
    if c.SecondPos == 3 and round_(c.Second) and c.FirstPos in (1, 2, 3):
        return "Center", c.Second, (c.First, c.FirstPos)
    if c.FirstPos == 3 and round_(c.First) and c.SecondPos == 0 and line_(c.Second):
        return "Center", c.First, (c.Second, 0)
    if round_(c.Second) and c.SecondPos == 0 and c.FirstPos in (1, 2, 3):
        st = style_of(sketch, index)
        return ("Max" if st.get("arc") == "Max" else "Min"), c.Second, (c.First, c.FirstPos)
    if round_(c.First) and c.FirstPos == 0 and c.SecondPos == 0 and line_(c.Second):
        st = style_of(sketch, index)
        return ("Max" if st.get("arc") == "Max" else "Min"), c.First, (c.Second, 0)
    return None


def _partner_gap(sketch, centre, pg, pp):
    """How far the circle's centre is from the other end of the dimension (a point, or a line)."""
    if pp == 0:
        if pg in (-1, -2):
            return abs(centre.y) if pg == -1 else abs(centre.x)
        ln = sketch.Geometry[pg]
        d = ln.EndPoint - ln.StartPoint
        n = App.Vector(-d.y, d.x, 0)
        n.normalize()
        return abs((centre - ln.StartPoint).dot(n))
    return (sketch.getPoint(pg, pp) - centre).Length


def _radius(sketch, g):
    return sketch.Geometry[g].Radius


def _pair_measure(sketch, index):
    """Return datum sign, offset, signed diameter terms and nested gap limit."""
    import Part
    plain = 1, 0., (), None
    c = sketch.Constraints[index]
    if c.Type != "Distance" or c.FirstPos or c.SecondPos:
        return plain
    gs = sketch.Geometry
    ids = (c.First, c.Second)
    if not all(0 <= g < len(gs) and isinstance(gs[g], (Part.Circle, Part.ArcOfCircle)) for g in ids):
        return plain
    st = style_of(sketch, index)
    sides = {c.First: st.get("arc"), c.Second: st.get("arc2")}
    if not any(sides.values()):
        return plain
    inner, outer = sorted(ids, key=lambda g: gs[g].Radius)
    limit = gs[outer].Radius - gs[inner].Radius
    d = (gs[outer].Location - gs[inner].Location).Length
    if 1e-7 < d < limit and all(sides.values()):
        # The solver measures the gap on the same side of both circles.
        # The inner point nearest the outer center is across the bore
        # from that gap. Selecting the opposite outer edge reverses the
        # direction in which the displayed span changes.
        sign = -1 if sides[outer] == "Max" else 1
        terms = [(outer, 1)] if sign < 0 else []
        if sides[inner] == "Min":
            terms.append((inner, sign))
    else:
        sign, limit = 1, None
        terms = [(g, 1) for g in sorted(ids) if sides[g] == "Max"]
    return sign, sum(2. * gs[g].Radius * weight for g, weight in terms), terms, limit


def pair_extra(sketch, index):
    return _pair_measure(sketch, index)[1]


def _edge_measure(sketch, index):
    cond = arc_condition(sketch, index)
    if cond and cond[0] == "Max":
        circle = sketch.Geometry[cond[1]]
        gap = _partner_gap(sketch, circle.Location, *cond[2])
        return (-1 if gap < circle.Radius else 1), 2.0 * circle.Radius, [(cond[1], 1)], None
    return _pair_measure(sketch, index)


def _edge_offset(sketch, index):
    """Return sign and offset for converting a near-edge datum to the displayed distance."""
    return _edge_measure(sketch, index)[:2]


def shown_value(sketch, index):
    sign, extra = _edge_offset(sketch, index)
    return sign * sketch.Constraints[index].Value + extra


def _edge_datum(value, sign, extra, limit=None):
    raw = sign * (value - extra)
    if limit is not None and not 1e-7 < raw < limit - 1e-7:
        raise ValueError("This dimension would move the circles through contact or past their common center.")
    if extra and (raw < 0 or (sign < 0 and raw > extra * .5)):
        raise ValueError("The value would cross the circle edge or centre. Change the centre distance first.")
    return raw


def _radius_group(constraints, geo):
    """Circles and arcs linked by active equal-radius relations."""
    group = {geo}
    links = [(c.First, c.Second) for c in constraints if c.Type == "Equal" and c.IsActive]
    while links:
        size = len(group)
        for a, b in links:
            if a in group or b in group:
                group.update((a, b))
        if size == len(group):
            break
    return group


def _with_edge_radii(sketch, index, apply):
    """Hold otherwise free radii during a far-edge edit so the offset stays accurate."""
    import Sketcher
    constraints = sketch.Constraints
    c = constraints[index]
    geos = sketch.Geometry
    held, visited = [], set()
    try:
        for g, pos in ((c.First, c.FirstPos), (c.Second, c.SecondPos)):
            if pos or g < 0 or geos[g].TypeId not in ("Part::GeomCircle", "Part::GeomArcOfCircle"):
                continue
            if g in visited:
                continue
            group = _radius_group(constraints, g)
            visited.update(group)
            # An equal-radius group needs only one temporary radius.
            # Do not overconstrain a group tied to another feature.
            if any(j != index and other.IsActive and other.Type != "Equal"
                   and ((other.First in group and other.FirstPos != 3)
                        or (other.Second in group and other.SecondPos != 3)
                        or (other.Third in group and other.ThirdPos != 3))
                   for j, other in enumerate(constraints)):
                continue
            held.append(sketch.addConstraint(Sketcher.Constraint("Radius", g, geos[g].Radius)))
        return apply()
    finally:
        for j in reversed(held):
            sketch.delConstraint(j)


def _edge_terms(sketch, index, references=None, stored='', *, measure=None):
    """Use a driving radius or diameter for each far edge when available."""
    from . import formulanames
    sign, extra, diameters, _ = measure or _edge_measure(sketch, index)
    if not extra:
        return sign, ""
    constraints = sketch.Constraints
    terms = []
    for g, weight in diameters:
        group = _radius_group(constraints, g)
        for j, c in enumerate(constraints):
            if c.First in group and c.Type in ("Radius", "Diameter") and c.IsActive and c.Driving:
                if references is not None:
                    if c.Name and not formulanames.fits(sketch, c.Name):
                        raise ValueError("Rename the radius or diameter before linking it. Use a name such as Rim_Size.")
                    references.add(j)
                ref = ".Constraints[%d]" % j
                if c.Name and formulanames.fits(sketch, c.Name) and ref not in stored:
                    ref = ".Constraints." + c.Name
                terms.append(("2 * " if c.Type == "Radius" else "") + ref)
                break
        else:
            terms.append("%.12g mm" % (2 * sketch.Geometry[g].Radius))
        if len(terms) > 1:
            terms[-1] = (" - " if weight < 0 else " + ") + terms[-1]
    return sign, "".join(terms)


def _shown_edge_expression(sketch, index, expr):
    sign, offset = _edge_terms(sketch, index, stored=expr)
    if not offset:
        return expr
    # The stored expression drives the near edge. Show its equivalent
    # measured from the far side, including equations created elsewhere.
    # Undo our own conversion when the solver kept its grouping. Otherwise
    # use the full inverse, including for formulas supplied by other tools.
    token = "(" + offset + ")" if " + " in offset or " - " in offset else offset
    if sign < 0:
        # FreeCAD drops redundant parentheses around the left operand.
        prefix = (offset if expr.startswith(offset + " - ") else token) + " - "
        if expr.startswith(prefix):
            rhs = expr[len(prefix):]
            if rhs.startswith("(") and rhs.endswith(")") and ") " not in rhs[:-1]:
                return rhs[1:-1]
            if not any(op in rhs for op in (" + ", " - ", "?")):
                return rhs
        return "(%s) - (%s)" % (offset, expr)
    suffix = " - " + token
    if expr.endswith(suffix) and "?" not in expr:
        return expr[:-len(suffix)]
    return "(%s) + (%s)" % (expr, offset)


def _accept_dimension_expression(sketch, index, path, expr, name):
    from . import equations
    references = set()
    measure = _edge_measure(sketch, index)
    sign, offset = _edge_terms(sketch, index, references, measure=measure)
    doc = sketch.Document
    _, extra, _, limit = measure
    if limit is not None:
        try:
            result = sketch.evalExpression(expr)
            _edge_datum(float(getattr(result, "Value", result)), sign, extra, limit)
        except Exception as error:
            raise ValueError(str(error)) from error
    if not offset and limit is None:
        return equations.accept_expression(doc, sketch, path, expr, name)
    converted = expr
    if offset:
        converted = ("(%s) - (%s)" % (offset, expr) if sign < 0 else "(%s) - (%s)" % (expr, offset))

    def apply():
        equations.accept_expression(doc, sketch, path, converted, name)
        # FreeCAD can leave an unnamed target at its old index when an
        # earlier constraint is removed. Name it only after acceptance.
        for j in sorted(references):
            _named(sketch, j)
        doc.recompute()
    _with_edge_radii(sketch, index, apply)


def _set_edge_datum(sketch, index, raw, setter=None):
    quantity = App.Units.Quantity("%.12g mm" % raw)

    def apply():
        if setter is None:
            from .fwsketch import modifybox
            modifybox.set_value(sketch, index, quantity)
        else:
            setter(sketch, index, quantity)
    _with_edge_radii(sketch, index, apply)


def set_shown_value(sketch, index, value, kind=None):
    sign, extra, _, limit = _edge_measure(sketch, index)
    if extra or limit is not None:
        return _set_edge_datum(sketch, index, _edge_datum(value, sign, extra, limit))
    quantity = App.Units.Quantity("%.12g mm" % value)
    if kind in (None, "DistanceX"):
        from .fwsketch import holdstill
        if holdstill.resize_floating_rectangle(sketch, index, quantity):
            return
    if kind in (None, "Radius", "Diameter", "Distance"):
        from .fwsketch import holdstill
        if kind in (None, "Distance") and holdstill.resize_free_gap(sketch, index, quantity):
            return
        if kind != "Distance" and holdstill.resize_free_arc(sketch, index, quantity):
            return
    from .fwsketch import modifybox
    modifybox.set_value(sketch, index, quantity)


def _replace_arc_distance(sketch, index, new):
    """Keep the index and label when changing the measured geometry."""
    from . import dimdisplay
    constraints = sketch.Constraints
    old = constraints[index]
    if dimdisplay._linked_value(sketch, index, old.Name):
        raise ValueError("Changing the arc condition would affect an equation. The dimension is unchanged.")
    new.Name = old.Name
    constraints[index] = new
    sketch.Constraints = constraints
    if not old.Driving:
        sketch.setDriving(index, False)
    if not old.IsActive:
        sketch.setActive(index, False)
    if old.InVirtualSpace:
        sketch.setVirtualSpace(index, True)
    sketch.setLabelDistance(index, old.LabelDistance)
    sketch.setLabelPosition(index, old.LabelPosition)


def _require_span(value):
    """Reject a zero displayed distance before replacing the old constraint."""
    if value < 1e-7:
        raise ValueError("The selected points or edges coincide. Choose a different arc condition.")


def set_arc_condition(sketch, index, kind):
    """Re-makes the dimension from the centre (Center) or to the edge (Min, Max), keeping where
    the geometry is; returns the dimension's new index."""
    import Sketcher
    cond = arc_condition(sketch, index)
    if cond is None or cond[0] == kind:
        return index
    if cond[0] != "Center" and kind != "Center":
        if kind == "Min":
            _require_span(sketch.Constraints[index].Value)
        set_style(sketch, index, arc=kind)
        return index
    circle, (pg, pp) = cond[1], cond[2]
    centre = sketch.Geometry[circle].Center
    gap = _partner_gap(sketch, centre, pg, pp)
    r = _radius(sketch, circle)
    if kind != "Max":
        _require_span(gap if kind == "Center" else abs(gap - r))
    if kind == "Center" and pp == 0:
        new = Sketcher.Constraint("Distance", circle, 3, pg, gap)
    elif kind == "Center":
        new = Sketcher.Constraint("Distance", circle, 3, pg, pp, gap)
    elif pp == 0:
        new = Sketcher.Constraint("Distance", circle, pg, abs(gap - r))
    else:
        new = Sketcher.Constraint("Distance", pg, pp, circle, abs(gap - r))
    _replace_arc_distance(sketch, index, new)
    set_style(sketch, index, arc=kind if kind != "Center" else "")
    return index


SECOND_ARC = "FwDimSecondArcCondition"     # Sketcher/General, on by default


def second_arc_on():
    """Leaders > Arc Condition shows First and Second arc condition for a dimension between two
    circles or arcs (SOLIDWORKS). Off: one row, for the first circle only, as before."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/Sketcher/General").GetBool(SECOND_ARC, False)
    except Exception:
        return False


def circle_pair(sketch, index):
    """((geo, "Center" | "Min" | "Max"), (geo, ...)) for a distance between two circles or arcs,
    the lower geometry first (the page's First arc condition); None for any other dimension."""
    import Part
    c = sketch.Constraints[index]
    if c.Type != "Distance" or c.First == c.Second:
        return None
    gs = sketch.Geometry

    def round_(g):
        return 0 <= g < len(gs) and isinstance(gs[g], (Part.Circle, Part.ArcOfCircle))
    if not (round_(c.First) and round_(c.Second)):
        return None
    st = style_of(sketch, index)

    def edge(key):
        return "Max" if st.get(key) == "Max" else "Min"
    pos = (c.FirstPos, c.SecondPos)
    if pos == (3, 3):
        kinds = ("Center", "Center")
    elif pos == (3, 0):
        kinds = ("Center", edge("arc"))
    elif pos == (0, 3):
        kinds = (edge("arc"), "Center")
    elif pos == (0, 0):
        kinds = (edge("arc"), edge("arc2"))
    else:
        return None
    pair = ((c.First, kinds[0]), (c.Second, kinds[1]))
    return tuple(sorted(pair))


def set_pair_condition(sketch, index, which, kind):
    """First (which 0) or Second (1) arc condition of a two-circle distance: re-made from the
    centre, the near side (Min) or the far side (Max), keeping where the geometry is. Returns the
    dimension's new index."""
    import Sketcher
    pair = circle_pair(sketch, index)
    if pair is None or pair[which][1] == kind:
        return index
    (g1, k1), (g2, k2) = pair
    k1, k2 = (kind, k2) if which == 0 else (k1, kind)
    gs = sketch.Geometry
    r1, r2 = gs[g1].Radius, gs[g2].Radius
    d = (gs[g2].Center - gs[g1].Center).Length
    gap = max(d - r1 - r2, abs(r1 - r2) - d)
    if k1 != "Center" and k2 != "Center" and gap < 1e-7:
        raise ValueError("Choose a center distance when the circle edges touch or intersect.")
    if d <= 1e-9 and (k1, k2) != ("Center", "Center"):
        raise ValueError("FreeCAD can't measure to the side of a circle from its own centre")
    if k1 == "Center" and k2 == "Center":
        new, arcs = Sketcher.Constraint("Distance", g1, 3, g2, 3, d), {}
    elif k1 == "Center":
        new, arcs = Sketcher.Constraint("Distance", g1, 3, g2, 0, abs(d - r2)), {"arc": k2}
    elif k2 == "Center":
        new, arcs = Sketcher.Constraint("Distance", g2, 3, g1, 0, abs(d - r1)), {"arc": k1}
    else:
        new = Sketcher.Constraint("Distance", g1, 0, g2, 0, gap)
        # Changing a side alone retains the original constraint order.
        if pair[which][1] != "Center" and sketch.Constraints[index].First == g2:
            arcs = {"arc": k2, "arc2": k1}
        else:
            arcs = {"arc": k1, "arc2": k2}
    if "Max" not in (k1, k2):
        _require_span(new.Value)
    if "Center" in (pair[which][1], kind):
        _replace_arc_distance(sketch, index, new)
    set_style(sketch, index, arc=arcs.get("arc", ""), arc2=arcs.get("arc2", ""))
    return index


def set_leader(sketch, index, kind):
    """Radius or Diameter switches the dimension itself, as SolidWorks' leader buttons do."""
    from . import dimdisplay
    dimdisplay.change_kind(sketch, index, kind)
    return index


# --------------------------------------------------------------------------- favourites
def favorites():
    try:
        return json.loads(App.ParamGet(FAVORITES).GetString("Favorites", "{}") or "{}")
    except Exception:
        return {}


def save_favorites(data):
    App.ParamGet(FAVORITES).SetString("Favorites", json.dumps(data, sort_keys=True))


# --------------------------------------------------------------------------- the page
# dimglyph-1121 (look audit, Beginners 1 / 16-minute videos): the reference Dimension PropertyManager shows
# pictures, not words: five star buttons in Style, and a glyph at the left of each Tolerance/Precision,
# Primary Value and Dimension Text field (the words move to the tooltips). Our own drawn art.
_dim_glyphs = {}


def _draw_dim_glyph(key, p):
    rp = relationspm
    blue = rp._blue()
    if key in ("tolerance", "plus", "minus"):
        mark = {"tolerance": "\u00b1", "plus": "+", "minus": "\u2212"}[key]
        rp._letter(p, "1.5", 0, 15, 6.5)
        font = p.font()
        font.setPixelSize(6)
        p.setFont(font)
        p.setPen(blue)
        p.drawText(QtCore.QPointF(5, 6.5), mark + ".1")
    elif key in ("precision", "tol_precision"):
        rp._letter(p, ("\u00b1" if key == "tol_precision" else "") + ".01", 3, 6.5, 6)
        rp._pen(p, blue, 1.0)
        rp._line(p, 2, 9, 14, 9)
        rp._letter(p, "x.xx", 1, 15.5, 6.5)
    elif key == "value":
        rp._pen(p, None, 1.0)
        rp._line(p, 1.5, 9.5, 6.5, 14.5)
        rp._line(p, 9.5, 1.5, 14.5, 6.5)
        rp._pen(p, blue, 1.4)
        rp._line(p, 4, 12, 12, 4)
        p.setBrush(blue)
        p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(12.5, 3.5), QtCore.QPointF(8.5, 4.6), QtCore.QPointF(11.4, 7.5)]))
        p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(3.5, 12.5), QtCore.QPointF(7.5, 11.4), QtCore.QPointF(4.6, 8.5)]))
    elif key == "text":
        rp._pen(p, blue, 1.2)
        p.setBrush(Qt.NoBrush)
        p.drawArc(QtCore.QRectF(1, 3, 6, 10), 90 * 16, 180 * 16)
        p.drawArc(QtCore.QRectF(9, 3, 6, 10), -90 * 16, 180 * 16)
        rp._letter(p, "xx", 4, 10.5, 6.5)


def _dim_glyph(parent, key, text, field=None):
    """The 20 px picture left of a Dimension PM field; the words go to the tooltip."""
    icon = _dim_glyphs.get((key, relationspm._dark()))
    if icon is None:
        icon = _dim_glyphs[(key, relationspm._dark())] = relationspm._icon(lambda p, k=key: _draw_dim_glyph(k, p))
    label = QtWidgets.QLabel(parent)
    label.setPixmap(icon.pixmap(16, 16))
    label.setFixedSize(20, 20)
    label.setAlignment(Qt.AlignCenter)
    label.setToolTip(text)
    label.setAccessibleName(text)
    label.setProperty("fw_dim_glyph", key)
    if field is not None:
        field.setAccessibleName(text)
    return label


def _dim_spacer(parent):
    """An empty glyph column, so a field with no picture (the name) lines up with the others."""
    label = QtWidgets.QLabel(parent)
    label.setFixedSize(20, 20)
    label.setProperty("fw_dim_glyph", "")
    return label


def _fav_glyph(button, key):
    """Style: five star buttons (our drawn stars); the word stays the button's text and tooltip."""
    try:
        from . import holespec
        button.setIcon(holespec._favorite_icon("Defaults" if key == "Default" else key))
        button.setIconSize(QtCore.QSize(18, 18))
        button.setToolButtonStyle(Qt.ToolButtonIconOnly)
        button.setAutoRaise(True)
        button.setProperty("fw_fav_icon", key)
    except Exception as _fw_err:
        _fw_log("dimensionpm.py:_fav_glyph", _fw_err)


def _depth_target(dim):
    """An editable blind extrusion length on the currently displayed feature."""
    from . import featuredimshow as shown
    try:
        obj = dim.obj
        return (shown.SHOWN.root is not None and shown.SHOWN.feature == obj.Name
                and obj.Document is App.ActiveDocument and not shown._busy()
                and obj.TypeId in ("PartDesign::Pad", "PartDesign::Pocket")
                and dim.prop == "Length" and dim.driving and str(obj.Type).lstrip("?") == "Length"
                and getattr(obj, "SideType", "One side") != "Two sides"
                and not getattr(obj, "SWUpToNext", False) and not shown._equation_driven(dim)
                and "ReadOnly" not in obj.getEditorMode("Length"))
    except (AttributeError, ReferenceError, RuntimeError):
        return False


class _PartValuePage(sketchtoolpm.ToolPage):
    """The Primary Value of a selected part dimension, outside sketch edit."""
    TITLE = "Dimension"
    ICON = "LAYOUT_SMART_DIM"
    PIXMAP = "Sketcher_Dimension"
    OK_ONLY = True

    def __init__(self, dim):
        self.dim = dim
        super().__init__(dim.obj)

    def build(self):
        from . import featuredimshow as shown
        group = self.group("Primary Value")
        form = QtWidgets.QFormLayout()
        self.name = QtWidgets.QLineEdit(shown.dim_name(self.dim), group.body)
        self.name.setObjectName("SWDimensionName")
        self.name.setReadOnly(True)
        self.name.setAccessibleName("Dimension name")
        form.addRow(_dim_spacer(group.body), self.name)
        self.value = QtWidgets.QLineEdit(group.body)
        self.value.setObjectName("SWDimensionValue")
        self.value.setAccessibleName(self.FIELD)
        from . import unitbox
        unitbox.bind_sketch_unit(self.value, self.dim.obj)
        self.value.setToolTip("Enter a value and press Enter or click the green check.")
        self.value.returnPressed.connect(self.accept)
        self.value.textEdited.connect(self.note.hide)
        form.addRow(_dim_glyph(group.body, "value", self.FIELD, self.value), self.value)
        group.content.addLayout(form)
        self.refresh_value()

    def refresh_value(self):
        self.mm = self.read_mm()
        unit, self.factor = unit_of({}, self.doc)
        self.value.setText("%.12g %s" % (self.mm / self.factor, unit))
        self.value.setModified(False)

    def part_dimension_active(self):
        if not self.target_active():
            return False
        if not self.value.isModified() and (self.mm != self.read_mm()
                                            or self.factor != unit_of({}, self.doc)[1]):
            self.refresh_value()
        return True

    def _apply(self):
        if not self.value.isModified():
            return
        if self.mm != self.read_mm():
            self.refresh_value()
            raise ValueError("The model changed. Enter the value again.")
        # Keep the first keystroke's scale if a unit change arrives
        # before Enter. An explicit unit always wins.
        from . import unitbox
        mm = unitbox.sketch_length(self.value, self.dim.obj)
        if mm is None:
            raise ValueError("Enter a length, for example 10 mm.")
        error = self.input_error(mm)
        if error:
            raise ValueError(error)
        if math.isclose(mm, self.mm, rel_tol=1e-12):
            return
        if App.getActiveTransaction():
            raise ValueError("Finish the current command before changing this value.")
        self.doc.openTransaction("Edit Dimension")
        try:
            self.write_mm(mm)
            self.doc.recompute()
            if (not self.rebuilt() or not math.isclose(mm, self.read_mm(), rel_tol=1e-10)):
                raise ValueError("This dimension could not be rebuilt. Try a different value.")
            self.doc.commitTransaction()
        except Exception:
            self.doc.abortTransaction()
            self.doc.recompute()
            raise

    def accept(self):
        if sketchtoolpm.current() is not self:
            return
        if not self.target_active():
            self.leave()
            return
        try:
            self._apply()
        except Exception as error:
            self.show_note(str(error), True)
            self.value.setFocus()
            self.value.selectAll()
            return
        self.reject()

    def reject(self):
        if sketchtoolpm.current() is not self:
            return
        from . import featuredimshow as shown
        active = self.target_active()
        self.leave()
        if active:
            shown.hide()
            Gui.Selection.clearSelection()

    def leave(self):
        sketchtoolpm.close(self)


class DepthPage(_PartValuePage):
    FIELD = "Depth"

    def target_active(self):
        return _depth_target(self.dim)

    def read_mm(self):
        return self.dim.obj.Length.Value

    def input_error(self, mm):
        from . import featuredimshow as shown
        return shown._depth_error(self.dim.obj, "Length", mm)

    def write_mm(self, mm):
        self.dim.obj.Length = mm

    def rebuilt(self):
        return "Invalid" not in self.dim.obj.State and not self.dim.obj.Shape.isNull()


def _diameter_target(dim, feature):
    """Check that the shown extrusion still owns this driving circle diameter."""
    from . import featuredimshow as shown
    try:
        sk = dim.obj
        if (shown.SHOWN.root is None or feature is None or shown.SHOWN.feature != feature.Name
                or sk.Document is not App.ActiveDocument or feature.Document is not sk.Document
                or shown._busy() or feature.TypeId not in ("PartDesign::Pad", "PartDesign::Pocket")
                or dim.prop is not None or dim.kind != "Diameter" or not dim.driving
                or sk not in shown.profile_sketches(feature) or shown._equation_driven(dim)
                or not 0 <= dim.index < sk.ConstraintCount):
            return False
        c = sk.Constraints[dim.index]
        return c.Type == "Diameter" and c.Driving and c.First >= 0 and getattr(c, "IsActive", True)
    except (AttributeError, ReferenceError, RuntimeError, IndexError):
        return False


class DiameterPage(_PartValuePage):
    FIELD = "Diameter"

    def __init__(self, dim, feature):
        self.feature = feature
        self.edge = dim.obj.Constraints[dim.index].First
        super().__init__(dim)

    def target_active(self):
        return (_diameter_target(self.dim, self.feature)
                and self.dim.obj.Constraints[self.dim.index].First == self.edge)

    def read_mm(self):
        return self.dim.obj.getDatum(self.dim.index).Value

    def input_error(self, mm):
        return "" if math.isfinite(mm) and mm > 0 else "Enter a diameter greater than zero."

    def write_mm(self, mm):
        from .fwsketch import modifybox
        modifybox.set_datum(self.dim.obj, self.dim.index, App.Units.Quantity(mm, App.Units.Length), "Diameter")

    def rebuilt(self):
        return ("Invalid" not in self.dim.obj.State and "Invalid" not in self.feature.State
                and not self.feature.Shape.isNull() and self.feature.Shape.isValid())


def close_part_value():
    old = sketchtoolpm.current()
    if isinstance(old, _PartValuePage):
        old.leave()


def _show_part_value(dim, factory):
    from . import configs
    if configs.several(dim.obj.Document):
        return  # Modify handles the configuration scope.
    close_part_value()
    if sketchtoolpm.current() is not None:
        return
    page = factory()
    if not sketchtoolpm.open_page(page):
        page.deleteLater()


def show_depth(dim):
    if _depth_target(dim):
        _show_part_value(dim, lambda: DepthPage(dim))


def show_diameter(dim):
    from . import featuredimshow as shown
    if App.ActiveDocument is None or not shown.SHOWN.feature:
        return
    feature = App.ActiveDocument.getObject(shown.SHOWN.feature)
    if _diameter_target(dim, feature):
        _show_part_value(dim, lambda: DiameterPage(dim, feature))


def _dimension_target(sketch, c):
    """A constraint index can be reused after deletion, even on unnamed geometry."""
    def ref(index, pos):
        # Deleting an earlier line can reuse both the constraint and geometry
        # indices. The sketch keeps a separate ID for the surviving geometry.
        return index, pos, sketch.getGeometryId(index) if index >= 0 else None
    return (c.Type, c.Name, c.Driving, c.IsActive, ref(c.First, c.FirstPos),
            ref(c.Second, c.SecondPos), ref(c.Third, c.ThirdPos))


class DimensionPage(sketchtoolpm.ToolPage):
    TITLE = "Dimension"
    ICON = "LAYOUT_SMART_DIM"
    PIXMAP = "Sketcher_Dimension"
    TRANSACTION = "Edit Dimension"

    def __init__(self, sketch, index, parent=None):
        self.index = index
        constraint = sketch.Constraints[index]
        self.cname = constraint.Name
        self._target = _dimension_target(sketch, constraint)
        self._filling = True
        super().__init__(sketch, parent)
        self.setObjectName("SWRelationsPM")
        self._filling = False
        self.observer = _PageObserver(self)
        Gui.Selection.addObserver(self.observer)

    # ---------------------------------------------------------------- build
    def _tab_group(self, holder, title):
        g = relationspm.Group(title, holder)
        holder.layout().addWidget(g)
        return g

    def build(self):
        s, i = self.sketch, self.index
        c = s.Constraints[i]
        st = style_of(s, i)
        self.tabs = QtWidgets.QTabBar(self.body)
        self.tabs.setObjectName("SWDimensionTabs")
        for t in ("Value", "Leaders", "Other"):
            self.tabs.addTab(t)
        self.tabs.setExpanding(False)
        self.column.addWidget(self.tabs)
        self.pages = []
        for _t in range(3):
            w = QtWidgets.QWidget(self.body)
            lay = QtWidgets.QVBoxLayout(w)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(0)
            self.column.addWidget(w)
            self.pages.append(w)
        self.tabs.currentChanged.connect(self._tab)
        value, leaders, other = self.pages
        self.preview = QtWidgets.QLabel("", self.body)
        self.preview.setObjectName("SWDimensionPreview")
        self.preview.setContentsMargins(10, 4, 8, 4)
        self.column.insertWidget(self.column.indexOf(self.tabs), self.preview)
        self.preview.hide()     # fix233 (look audit U4): SolidWorks has no value line under the check and cross

        # ---- Value: Favorites
        g = self._tab_group(value, "Style")
        self.favorite = QtWidgets.QComboBox(g.body)
        self.favorite.setObjectName("SWDimensionFavorite")
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(2)
        row.addStretch(1)       # dimstyle-1121: the five star buttons sit centred over the list (videos)
        self.fav_buttons = {}
        for key, tip in (("Default", "Apply the default attributes to selected dimensions"),
                         ("Add", "Add or Update a Favorite"), ("Delete", "Delete a Favorite"),
                         ("Save", "Save a Favorite"), ("Load", "Load Favorites")):
            b = QtWidgets.QToolButton(g.body)
            b.setText(key)
            b.setToolTip(tip)
            b.setObjectName("SWDimensionFav" + key)
            _fav_glyph(b, key)
            b.clicked.connect(lambda checked=False, k=key: self._favorite_button(k))
            row.addWidget(b)
            self.fav_buttons[key] = b
        row.addStretch(1)
        g.content.addLayout(row)
        g.content.addWidget(self.favorite)      # SolidWorks: the five buttons above the list (fix233)
        self._fill_favorites()
        self.favorite.activated.connect(self._favorite_picked)

        # ---- Value: Tolerance/Precision
        g = self._tab_group(value, "Tolerance/Precision")
        form = QtWidgets.QFormLayout()
        self.tolerance = QtWidgets.QComboBox(g.body)
        self.tolerance.setObjectName("SWDimensionTolerance")
        self.tolerance.addItems(tolerance_types())
        self.tolerance.setCurrentText(st["tolerance"])
        form.addRow(_dim_glyph(g.body, "tolerance", "Tolerance Type", self.tolerance), self.tolerance)
        # Fit types (option FwDimFitTolerances): Classification, Hole fit, Shaft fit
        from .drawdimpm import HOLE_FITS
        self.fit_class = QtWidgets.QComboBox(g.body)
        self.fit_class.setObjectName("SWDimensionFitClass")
        self.fit_class.addItems(FIT_CLASSES)
        self.fit_class.setCurrentText(st.get("fit_class") or "User Defined")
        self.hole_fit = QtWidgets.QComboBox(g.body)
        self.hole_fit.setObjectName("SWDimensionHoleFit")
        self.hole_fit.addItems(HOLE_FITS)
        self.hole_fit.setCurrentText(st.get("hole_fit", ""))
        self.shaft_fit = QtWidgets.QComboBox(g.body)
        self.shaft_fit.setObjectName("SWDimensionShaftFit")
        self._fill_shafts(st.get("shaft_fit", ""))
        self.fit_rows = []
        for label, w in (("Classification", self.fit_class), ("Hole Fit", self.hole_fit), ("Shaft Fit", self.shaft_fit)):
            lab = QtWidgets.QLabel(label, g.body)
            w.setToolTip(label)
            form.addRow(lab, w)
            self.fit_rows.append((lab, w))
        self.plus = self._spin(g, st["plus"], 0.0, 1e4)
        self.plus.setObjectName("SWDimensionMaxVariation")
        form.addRow(_dim_glyph(g.body, "plus", "Maximum Variation", self.plus), self.plus)
        self.minus = self._spin(g, st["minus"], 0.0, 1e4)
        self.minus.setObjectName("SWDimensionMinVariation")
        form.addRow(_dim_glyph(g.body, "minus", "Minimum Variation", self.minus), self.minus)
        self.precision = self._precision(g, st["precision"], "SWDimensionPrecision", document=True)
        form.addRow(_dim_glyph(g.body, "precision", "Unit Precision", self.precision), self.precision)
        self.tol_precision = self._precision(g, st["tol_precision"], "SWDimensionTolPrecision")
        form.addRow(_dim_glyph(g.body, "tol_precision", "Tolerance Precision", self.tol_precision), self.tol_precision)
        self.variation_rows = [(w, form.labelForField(w))
                               for w in (self.plus, self.minus, self.tol_precision)]
        g.content.addLayout(form)

        # ---- Value: Primary Value
        g = self._tab_group(value, "Primary Value")
        form = QtWidgets.QFormLayout()
        self.name = QtWidgets.QLineEdit("%s@%s" % (shown_name(s, i), s.Label), g.body)
        self.name.setObjectName("SWDimensionName")
        self.name.setToolTip("Name")
        form.addRow(_dim_spacer(g.body), self.name)
        self.value = QtWidgets.QDoubleSpinBox(g.body)
        self.value.setObjectName("SWDimensionValue")
        self.value.setRange(-1e7, 1e7)
        self.value.setDecimals(8)
        from . import pmlength
        if is_angle(c):
            pmlength.convert_angle(self.value, s.Document, sketch=True)
        else:
            pmlength.sketch_length(self.value, s.Document)
        self.value.setKeyboardTracking(False)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.value, 1)
        # SolidWorks' configurations button beside the value (a part with 2+ configurations):
        # This Configuration, All Configurations, Specify Configurations...
        self.config_scope = None
        self.config_button = QtWidgets.QToolButton(g.body)
        self.config_button.setObjectName("SWDimensionConfigurations")
        self.config_button.setText("This Configuration")
        self.config_button.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        menu = QtWidgets.QMenu(self.config_button)
        for key, label in (("this", "This Configuration"), ("all", "All Configurations"),
                           ("specify", "Specify Configurations...")):
            menu.addAction(label).triggered.connect(lambda _c=False, k=key: self._pick_scope(k))
        self.config_button.setMenu(menu)
        row.addWidget(self.config_button)
        try:
            from . import configs
            several = configs.several(s.Document)
        except Exception:
            several = False
        self.config_button.setVisible(several)
        if several:
            self.config_scope = "this"
        form.addRow(_dim_glyph(g.body, "value", "Value", self.value), row)
        # an equation on the value: type = "Width" * 2 (empty removes it), as in SolidWorks' value box
        self.equation = QtWidgets.QLineEdit(g.body)
        self.equation.setObjectName("SWDimensionEquation")
        self.equation.setPlaceholderText('= "Width" * 2')
        self.equation.setToolTip("An equation drives this dimension (Tools > Equations)")
        self.equation.editingFinished.connect(self._equation)
        form.addRow(_dim_spacer(g.body), self.equation)
        g.content.addLayout(form)

        # ---- Value: Dimension Text
        g = self._tab_group(value, "Dimension Text")
        self.texts = {}
        form = QtWidgets.QFormLayout()
        for key, label in (("above", "Above"), ("before", "Before <DIM>"), ("after", "After <DIM>"),
                           ("below", "Below")):
            e = QtWidgets.QLineEdit(st[key], g.body)
            e.setObjectName("SWDimensionText" + label.split()[0])
            e.hide()            # the four parts of the one box below
            self.texts[key] = e
        # SolidWorks 2024: one box with <DIM> in it; lines above and below the <DIM> line are the
        # text above and below, text on its line goes before and after (fix233, look audit U4)
        self.text_box = QtWidgets.QPlainTextEdit(g.body)
        self.text_box.setObjectName("SWDimensionTextBox")
        self.text_box.setTabChangesFocus(True)
        self.text_box.setFixedHeight(int(self.text_box.fontMetrics().lineSpacing() * 3.6))
        self._compose_text()
        self.text_box.textChanged.connect(self._text_typed)
        text_row = QtWidgets.QHBoxLayout()
        # dimparens-1121 (2024 "Tutorial For" video): the picture left of the box is the Add
        # Parentheses button
        glyph = _dim_glyph(g.body, "text", "Add Parentheses", self.text_box)
        self.parens = QtWidgets.QToolButton(g.body)
        self.parens.setObjectName("SWDimensionParentheses")
        self.parens.setCheckable(True)
        self.parens.setIcon(QtGui.QIcon(glyph.pixmap()))
        self.parens.setIconSize(QtCore.QSize(16, 16))
        self.parens.setFixedSize(22, 22)
        self.parens.setToolTip("Add Parentheses")
        self.parens.setProperty("fw_dim_glyph", "text")
        self.parens.setProperty("swToggle", True)
        glyph.deleteLater()
        self.text_box.setAccessibleName("Dimension Text")
        self.parens.toggled.connect(self._parentheses)
        self.text_box.textChanged.connect(self._sync_parens)
        self._sync_parens()
        text_row.addWidget(self.parens, 0, Qt.AlignTop)
        text_row.addWidget(self.text_box, 1)
        g.content.addLayout(text_row)
        self.upper = QtWidgets.QCheckBox("All uppercase", g.body)
        self.upper.setObjectName("SWDimensionUppercase")
        self.upper.setChecked(bool(st.get("upper")))
        self.upper.toggled.connect(self._changed)
        grid = QtWidgets.QGridLayout()
        grid.setSpacing(2)
        for n, (tip, sym) in enumerate(SYMBOLS):
            b = QtWidgets.QToolButton(g.body)
            b.setText(sym)
            b.setToolTip(tip)
            b.setObjectName("SWDimensionSymbol" + tip.replace("/", ""))
            b.clicked.connect(lambda checked=False, t=sym: self._symbol(t))
            grid.addWidget(b, n // 4, n % 4)
        grid.setColumnStretch(4, 1)
        g.content.addLayout(grid)
        g.content.addWidget(self.upper)

        # ---- Value: Dual Dimension
        g = self._tab_group(value, "Dual Dimension")
        # SolidWorks: the tick is in the group's title (fix233, look audit U4)
        self.dual = QtWidgets.QCheckBox("Dual Dimension", g.header)
        self.dual.setObjectName("SWDimensionDual")
        self.dual.setChecked(st["dual"])
        f = self.dual.font()
        f.setBold(True)
        self.dual.setFont(f)
        g.header.layout().insertWidget(0, self.dual, 1)
        g.title.hide()
        form = QtWidgets.QFormLayout()
        self.dual_precision = self._precision(g, st["dual_precision"], "SWDimensionDualPrecision")
        form.addRow("Dual Precision (in)", self.dual_precision)
        g.content.addLayout(form)

        # ---- Leaders: Witness/Leader Display
        g = self._tab_group(leaders, "Witness/Leader Display")
        self.arrows = {}
        row = QtWidgets.QHBoxLayout()
        for key in ARROWS:
            r = QtWidgets.QRadioButton(key, g.body)
            r.setObjectName("SWDimensionArrows" + key)
            r.setChecked(st["arrows"] == key)
            r.toggled.connect(self._changed)
            row.addWidget(r)
            self.arrows[key] = r
        row.addStretch(1)
        g.content.addLayout(row)
        self.leaders = {}
        round_ = c.Type in ("Radius", "Diameter")
        row = QtWidgets.QHBoxLayout()
        shown = st["leader"] or c.Type
        for key in ("Radius", "Diameter", "Linear"):
            b = QtWidgets.QRadioButton(key, g.body)
            b.setObjectName("SWDimensionLeader" + key)
            b.setChecked(round_ and shown == key)
            b.setVisible(round_)
            b.clicked.connect(lambda checked=False, k=key: self._leader(k))
            row.addWidget(b)
            self.leaders[key] = b
        row.addStretch(1)
        g.content.addLayout(row)

        # ---- Leaders: Arc Condition
        g = self._tab_group(leaders, "Arc Condition")
        self.arc_group = g
        self.arcs = {}
        self.arc_label = QtWidgets.QLabel("First arc condition:", g.body)
        self.arc_label.setObjectName("SWDimensionArcFirstLabel")
        self.arc_label.setVisible(False)
        g.content.addWidget(self.arc_label)
        row = QtWidgets.QHBoxLayout()
        first = QtWidgets.QButtonGroup(g.body)
        for key in ("Center", "Min", "Max"):
            b = QtWidgets.QRadioButton(key, g.body)
            b.setObjectName("SWDimensionArc" + key)
            b.clicked.connect(lambda checked=False, k=key: self._arc(k))
            first.addButton(b)
            row.addWidget(b)
            self.arcs[key] = b
        row.addStretch(1)
        g.content.addLayout(row)
        # Second arc condition (option FwDimSecondArcCondition): a distance between two circles
        self.arc2_label = QtWidgets.QLabel("Second arc condition:", g.body)
        self.arc2_label.setObjectName("SWDimensionArcSecondLabel")
        self.arc2_label.setVisible(False)
        g.content.addWidget(self.arc2_label)
        self.arcs2 = {}
        row2 = QtWidgets.QHBoxLayout()
        second = QtWidgets.QButtonGroup(g.body)
        for key in ("Center", "Min", "Max"):
            b = QtWidgets.QRadioButton(key, g.body)
            b.setObjectName("SWDimensionArc2" + key)
            b.clicked.connect(lambda checked=False, k=key: self._arc_pair(1, k))
            b.setVisible(False)
            second.addButton(b)
            row2.addWidget(b)
            self.arcs2[key] = b
        row2.addStretch(1)
        g.content.addLayout(row2)
        self._arc_button_groups = (first, second)

        # ---- Other: Override Units
        g = self._tab_group(other, "Override Units")
        self.override = QtWidgets.QCheckBox("Override Units", g.body)
        self.override.setObjectName("SWDimensionOverrideUnits")
        self.override.setChecked(st["override"])
        g.content.addWidget(self.override)
        self.unit = QtWidgets.QComboBox(g.body)
        self.unit.setObjectName("SWDimensionUnit")
        for label, u, _f in LENGTH_UNITS:
            self.unit.addItem(label, u)
        self.unit.setCurrentIndex(max(0, self.unit.findData(unit_of(st, self.sketch.Document)[0])))
        g.content.addWidget(self.unit)

        # ---- Other: Text Fonts
        g = self._tab_group(other, "Text Fonts")
        self.doc_font = QtWidgets.QCheckBox("Use document font", g.body)
        self.doc_font.setObjectName("SWDimensionDocFont")
        self.doc_font.setChecked(st["doc_font"])
        g.content.addWidget(self.doc_font)
        self.font_button = QtWidgets.QPushButton("Font...", g.body)
        self.font_button.setObjectName("SWDimensionFont")
        self.font_button.clicked.connect(self._font)
        g.content.addWidget(self.font_button)

        # ---- Other: Options
        g = self._tab_group(other, "Options")
        self.read_only = QtWidgets.QCheckBox("Read only", g.body)
        self.read_only.setObjectName("SWDimensionReadOnly")
        self.read_only.setChecked(st["read_only"])
        g.content.addWidget(self.read_only)
        self.driven = QtWidgets.QCheckBox("Driven", g.body)
        self.driven.setObjectName("SWDimensionDriven")
        g.content.addWidget(self.driven)

        for w in (self.tolerance, self.unit, self.precision, self.tol_precision, self.dual_precision,
                  self.shaft_fit):
            w.currentIndexChanged.connect(self._changed)
        for w in (self.fit_class, self.hole_fit):
            w.currentIndexChanged.connect(self._fit_changed)
        for w in (self.plus, self.minus):
            w.valueChanged.connect(self._changed)
        for e in self.texts.values():
            e.editingFinished.connect(self._changed)
        for w in (self.dual, self.override, self.doc_font):
            w.toggled.connect(self._changed)
        self.read_only.toggled.connect(self._read_only)
        self.driven.toggled.connect(self._driven)
        self.value.valueChanged.connect(self._value)
        self.name.editingFinished.connect(self._rename)
        self._tab(0)
        self.refresh()

    def _fill_shafts(self, keep):
        was = self.shaft_fit.blockSignals(True)
        try:
            self.shaft_fit.clear()
            choices = shaft_choices(self.fit_class.currentText(), self.hole_fit.currentText())
            self.shaft_fit.addItems(choices)
            self.shaft_fit.setCurrentText(keep if keep in choices else (choices[1] if len(choices) > 1 and
                                          self.fit_class.currentText() != "User Defined" else ""))
        finally:
            self.shaft_fit.blockSignals(was)

    def _fit_changed(self, *args):
        """Classification or hole fit changed: the shaft list follows (SOLIDWORKS)."""
        self._fill_shafts(self.shaft_fit.currentText())
        self._changed()

    def _spin(self, g, value, lo, hi):
        b = QtWidgets.QDoubleSpinBox(g.body)
        b.setRange(lo, hi)
        b.setDecimals(4)
        b.setSuffix(" mm")
        b.setValue(value)
        b.setKeyboardTracking(False)
        return b

    def _precision(self, g, value, name, document=False):
        b = QtWidgets.QComboBox(g.body)
        b.setObjectName(name)
        if document:
            # SolidWorks' first entry: the document's decimals, ".12 (Document)"
            try:
                n = _document_precision(self.sketch.Document, is_angle(self.sketch.Constraints[self.index]))
            except Exception:
                n = 2
            b.addItem("%s (Document)" % dict((v, k) for k, v in PRECISIONS).get(n, ".12"), DOCUMENT)
        for label, n in PRECISIONS:
            b.addItem(label, n)
        if document and not self._own_precision():
            b.setCurrentIndex(0)
        else:
            b.setCurrentIndex(max(0, b.findData(int(value))))
        return b

    def _own_precision(self):
        try:
            c = self.sketch.Constraints[self.index]
            return "precision" in styles(self.sketch).get(c.Name or "", {})
        except Exception:
            return False

    def _tab(self, n):
        for k, w in enumerate(self.pages):
            w.setVisible(k == n)

    # ---------------------------------------------------------------- fill
    def refresh_radial(self):
        # A menu conversion keeps the selected constraint. No selection event
        # reopens this page on conversion, Undo or Redo.
        if not alive(self) or current() is not self or self._filling or not self._radial:
            return
        if contextbar.sketch_in_edit() is not self.sketch:
            return
        cons = self.sketch.Constraints
        if self.index >= len(cons):
            return
        c = cons[self.index]
        if c.First != self._radial[0] or c.Type not in ("Radius", "Diameter"):
            return
        leader = styles(self.sketch).get(c.Name or "", {}).get("leader", "")
        if self._radial != (c.First, c.Type, c.Value, leader):
            target = _dimension_target(self.sketch, c)
            if target[1:] != self._target[1:] or self.value.lineEdit().isModified():
                return
            self._target = target
            self.cname = c.Name
            self.refresh()

    def refresh(self):
        """The page shows the dimension as the sketch has it now."""
        s, i = self.sketch, self.index
        if i >= len(s.Constraints):
            return
        c = s.Constraints[i]
        st = style_of(s, i)
        self._filling = True
        try:
            angle = is_angle(c)
            if angle:
                self.value._refresh_document_units()
                v = math.degrees(c.Value)
            else:
                # Keep millimetres in the control and convert at the text
                # boundary, including while the unit watcher is running.
                self.value._sketch_unit_override = unit_of(st, s.Document) if st.get("override") else None
                self.value._refresh_sketch_units()
                v = shown_value(s, i)
            if abs(self.value.value() - v) > 1e-9:
                self.value.setValue(v)
            eq = self._expression()
            self.value.setEnabled(not st["read_only"] and c.Driving and not eq)
            self.value.setToolTip("Read only" if st["read_only"] else
                                  ("A driven dimension shows the size; it does not set it" if not c.Driving else
                                   ("Σ An equation drives this dimension" if eq else "")))
            if hasattr(self, "equation") and not self.equation.hasFocus():
                self.equation.setText(self._shown_equation(eq) if eq else "")
                self.equation.setEnabled(not st["read_only"] and c.Driving)
            self.name.setText("%s@%s" % (shown_name(s, i), s.Label))
            self.driven.setChecked(not c.Driving)
            tol = self.tolerance.currentText()
            fit_rows = tol in FITS and fits_on() and not angle
            for lab, w in self.fit_rows:
                lab.setVisible(fit_rows)
                w.setVisible(fit_rows)
            self.plus.setEnabled(tol in ("Bilateral", "Limit", "Symmetric"))
            self.minus.setEnabled(tol in ("Bilateral", "Limit"))
            self.tol_precision.setEnabled(tol in ("Bilateral", "Limit", "Symmetric") or
                                          tol in ("Fit with tolerance", "Fit (tolerance only)"))
            # Lay out just the applicable tolerance fields from the first
            # frame. Waiting for pmnogrey's periodic pass moves Primary
            # Value out from under the pointer during a click.
            for field, label in self.variation_rows:
                visible = field.isEnabledTo(self)
                field.setVisible(visible)
                label.setVisible(visible)
            self.dual_precision.setEnabled(self.dual.isChecked() and not angle)
            self.dual.setEnabled(not angle)
            self.unit.setEnabled(self.override.isChecked() and not angle)
            self.override.setEnabled(not angle)
            self.font_button.setEnabled(not self.doc_font.isChecked())
            cond = arc_condition(s, i)
            pair = circle_pair(s, i) if second_arc_on() else None
            if pair is not None:
                for row, (_g, now) in zip((self.arcs, self.arcs2), pair):
                    for key, b in row.items():
                        b.setChecked(now == key)
                        b.setEnabled(True)
                        b.setVisible(True)
            else:
                for key, b in self.arcs.items():
                    b.setChecked(bool(cond) and cond[0] == key)
                    b.setEnabled(bool(cond))
                for b in self.arcs2.values():
                    b.setVisible(False)
            self.arc_label.setVisible(pair is not None)
            self.arc2_label.setVisible(pair is not None)
            self.arc_group.setVisible(bool(cond) or pair is not None)
            round_ = c.Type in ("Radius", "Diameter")
            self._radial = (c.First, c.Type, c.Value, st["leader"]) if round_ else None
            shown = st["leader"] or c.Type
            for key, b in self.leaders.items():
                b.setVisible(round_)
                b.setChecked(round_ and shown == key)
            self.preview.setText(text_of(s, i))
        finally:
            self._filling = False

    def _fill_favorites(self):
        self.favorite.blockSignals(True)
        self.favorite.clear()
        self.favorite.addItem("<None>")
        for name in sorted(favorites()):
            self.favorite.addItem(name)
        self.favorite.blockSignals(False)

    # ---------------------------------------------------------------- edits
    def _can_edit(self):
        if self._filling or not alive(self) or current() is not self:
            return False
        try:
            if (contextbar.sketch_in_edit() is self.sketch
                    and _dimension_target(self.sketch, self.sketch.Constraints[self.index]) == self._target):
                return True
        except (IndexError, RuntimeError, ReferenceError, AttributeError, ValueError):
            pass
        self.show_note("Dimension changed. Press Esc and select it again.", True)
        return False

    def _edit(self, work):
        if not self._can_edit():
            return
        self.begin()
        try:
            work()
            self.sketch.solve()
            sketchtoolpm._refresh(self.sketch)
            if _labels is not None:
                QtCore.QTimer.singleShot(50, _labels.apply)
            self.show_note("")
        except Exception as error:
            self.show_note(str(error), True)
        # A deliberate rename, leader conversion or arc condition may
        # change the target as part of this page's own work.
        if self.index >= self.sketch.ConstraintCount:
            self.show_note("The dimension is no longer available.", True)
            return
        c = self.sketch.Constraints[self.index]
        self._target = _dimension_target(self.sketch, c)
        self.cname = c.Name
        self._keep_while_dimensioning()
        self.refresh()

    def _keep_while_dimensioning(self):
        """Smart Dimension still running, between dimensions (dimension review 11-19): the edit is
        kept now as its own undo step. The page's step replaced the tool's (one open step per
        document), and the tool's next pick aborts the step it believes is its own."""
        tool = _active_tool() if _smart_dimension_running() else None
        if tool is None or not self._open or getattr(tool, "indexes", None):
            return
        try:
            self.doc.commitTransaction()
        except Exception as _fw_err:
            _fw_log("dimensionpm.py:keep", _fw_err)
            return
        self._open = False
        self._snapshot = None
        tool.open = False       # its step is gone; it opens a fresh one on its next pick

    def _style_now(self):
        return {"upper": self.upper.isChecked(),
                "tolerance": self.tolerance.currentText(), "plus": self.plus.value(), "minus": self.minus.value(),
                "precision": self.precision.currentData(), "tol_precision": self.tol_precision.currentData(),
                "above": self.texts["above"].text(), "before": self.texts["before"].text(),
                "after": self.texts["after"].text(), "below": self.texts["below"].text(),
                "dual": self.dual.isChecked(), "dual_precision": self.dual_precision.currentData(),
                "arrows": next((k for k, r in self.arrows.items() if r.isChecked()), "Smart"),
                "override": self.override.isChecked(), "unit": self.unit.currentData(),
                "doc_font": self.doc_font.isChecked(),
                "font": style_of(self.sketch, self.index).get("font", ""),
                "fit_class": self.fit_class.currentText(), "hole_fit": self.hole_fit.currentText(),
                "shaft_fit": self.shaft_fit.currentText()}

    def _changed(self, *args):
        self._edit(lambda: set_style(self.sketch, self.index, **self._style_now()))

    def _value(self, v):
        if not self._can_edit():
            return
        c = self.sketch.Constraints[self.index]
        if is_angle(c):
            from .fwsketch import modifybox
            work = lambda: modifybox.set_value(self.sketch, self.index, App.Units.Quantity("%.12g deg" % v))
        else:
            work = lambda: set_shown_value(self.sketch, self.index, v, c.Type)
        if self.config_scope is not None:
            # 2+ configurations: the value goes to the configurations picked on the button
            old = c.Value
            angle = is_angle(c)

            def work(base=work):
                from . import configs
                before = App.Units.Quantity("%.12g %s" % (math.degrees(old) if angle else old, "deg" if angle else "mm"))
                base()
                name = _named(self.sketch, self.index)
                now = self.sketch.Constraints[self.index].Value
                configs.set_value(self.sketch, "Constraints.%s" % name,
                                  App.Units.Quantity("%.12g %s" % (math.degrees(now) if angle else now, "deg" if angle else "mm")),
                                  self.config_scope, old=before)

        def set_with_labels():
            from .ordinatealign import keep_outside_rows
            with keep_outside_rows(self.sketch):
                work()
        self._edit(set_with_labels)

    def _paths(self):
        c = self.sketch.Constraints[self.index]
        out = [".Constraints[%d]" % self.index, "Constraints[%d]" % self.index]
        if c.Name:
            out = [".Constraints.%s" % c.Name, "Constraints.%s" % c.Name] + out
        return out

    def _expression(self):
        """The equation on the dimension ("" for none, and for the configuration table's own link)."""
        engine = dict(getattr(self.sketch, "ExpressionEngine", []) or [])
        for p in self._paths():
            if p in engine:
                return "" if self._table_link(engine[p]) else engine[p]
        return ""

    def _table_link(self, expr):
        try:
            from . import configmanager
            return configmanager.is_link(self.sketch.Document, expr)
        except Exception:
            return False

    def _shown_equation(self, expr):
        try:
            from . import equations
            expr = _shown_edge_expression(self.sketch, self.index, expr)
            return "= " + equations.to_sw(self.sketch.Document, expr, owner=self.sketch)
        except Exception:
            return "= " + expr

    def _equation(self):
        if not self._can_edit():
            return
        text = self.equation.text().strip()
        old = self._expression()
        if text == (self._shown_equation(old) if old else ""):
            return
        right = text.lstrip("=").strip()

        def work():
            from . import equations
            engine = dict(getattr(self.sketch, "ExpressionEngine", []) or [])
            for p in self._paths():
                if p in engine:
                    self.sketch.setExpression(p, None)
            self.sketch.Document.recompute()
            name = _named(self.sketch, self.index)
            if right:
                try:
                    path = ".Constraints.%s" % name
                    fc = equations.to_freecad(self.sketch.Document, right, target=(self.sketch, path))
                    _accept_dimension_expression(self.sketch, self.index, path, fc, name)
                except ValueError:
                    for p, e in engine.items():
                        if p in self._paths():
                            self.sketch.setExpression(p, e)      # SolidWorks: the old equation stays
                    self.sketch.Document.recompute()
                    raise
            else:
                # the dimension goes back to its configurations, when it has them
                try:
                    from . import configs, configmanager
                    t = configmanager.table(self.sketch.Document)
                    alias = configs._alias_for(self.sketch, "Constraints.%s" % name)
                    if t is not None and configs.column_of(t, alias) is not None:
                        self.sketch.setExpression(".Constraints.%s" % name, "%s.%s" % (t.sheet.Name, alias))
                except Exception as _fw_err:
                    _fw_log("dimensionpm.py:823", _fw_err)
            self.sketch.Document.recompute()
        self._edit(work)

    def _pick_scope(self, key):
        labels = {"this": "This Configuration", "all": "All Configurations"}
        if key in labels:
            self.config_scope = key
            self.config_button.setText(labels[key])
            return
        try:
            from . import configs

            def chosen(names):
                self.config_scope = list(names)
                self.config_button.setText("Specify Configurations")
                self.config_button.setToolTip("Specify Configurations: %s" % ", ".join(names))
            configs.specify(self.sketch.Document, chosen)
        except Exception as error:
            self.show_note(str(error), True)

    def _name_allowed(self):
        if not self._can_edit():
            return False
        from .fwsketch import invalid
        text = self.name.text().split("@")[0].strip()
        if invalid.unsafe_linked_name(self.sketch, self.index, text):
            self.show_note(invalid.LINKED_NAME_TEXT, True)
            return False
        return True

    def _rename(self):
        if self._filling or not self._name_allowed():
            return
        text = self.name.text().split("@")[0].strip()
        c = self.sketch.Constraints[self.index]
        if not text or text == c.Name:
            return
        # as in the Modify box: with a space or a dot in its name a dimension takes no equation and no size per configuration
        text = "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in text)
        text = "_" + text if text[:1].isdigit() else text
        if text == c.Name:
            return
        self._edit(lambda: rename(self.sketch, self.index, text))

    def _driven(self, on):
        sk = self.sketch
        try:
            sound = not (sk.RedundantConstraints or sk.ConflictingConstraints)
        except Exception:
            sound = False
        self._edit(lambda: sk.setDriving(self.index, not on))
        try:
            over = not on and sound and bool(sk.RedundantConstraints or sk.ConflictingConstraints)
        except Exception:
            over = False
        if over:
            # SolidWorks says so on the status bar (Over Defined) and colours the sketch: never silently
            # (dimension review 11-19, owner call 1). Tick Driven again to take it back.
            self.show_note("This dimension over-defines the sketch: tick Driven to make it driven again.", True)
            try:
                Gui.getMainWindow().showMessage("Over Defined", 5000)
            except Exception as _fw_err:
                _fw_log("dimensionpm.py:driven", _fw_err)

    def _read_only(self, on):
        self._edit(lambda: set_style(self.sketch, self.index, read_only=bool(on)))

    def _symbol(self, sym):
        box = getattr(self, "text_box", None)
        if box is not None:
            box.insertPlainText(sym)        # at the cursor in the one text box (SolidWorks)
            return
        e = self.texts["after"]
        for w in self.texts.values():
            if w.hasFocus():
                e = w
        e.insert(sym)
        self._changed()

    def _compose_text(self):
        box = getattr(self, "text_box", None)
        if box is None:
            return
        t = {k: e.text() for k, e in self.texts.items()}
        lines = [x for x in (t["above"],) if x]
        lines.append(_around(t["before"], "<DIM>", t["after"]))
        if t["below"]:
            lines.append(t["below"])
        text = "\n".join(lines)
        if box.toPlainText() != text:
            box.blockSignals(True)
            box.setPlainText(text)
            box.blockSignals(False)
        self._sync_parens()

    def _sync_parens(self):
        """Add Parentheses stays pressed while the text has (<DIM>)."""
        b = getattr(self, "parens", None)
        if b is not None and alive(b):
            b.blockSignals(True)
            b.setChecked(bool(PARENS.search(self.text_box.toPlainText())))
            b.blockSignals(False)

    def _parentheses(self, on):
        """Add Parentheses (dimparens-1121): brackets round <DIM> in the text, so the dimension reads
        (150.00); pressed again, they go."""
        text = self.text_box.toPlainText()
        if on and not PARENS.search(text):
            text = text.replace("<DIM>", "(<DIM>)", 1) if "<DIM>" in text else "(<DIM>)" + text
        elif not on:
            text = PARENS.sub("<DIM>", text, 1)
        self.text_box.setPlainText(text)

    def _text_typed(self):
        """The one box into its four parts; the dimension follows at once."""
        if self._filling:
            return
        text = self.text_box.toPlainText()
        lines = text.split("\n")
        at = next((n for n, x in enumerate(lines) if "<DIM>" in x), None)
        if at is None:
            parts = {"above": "", "before": "", "after": text.strip(), "below": ""}
        else:
            before, _, after = lines[at].partition("<DIM>")
            parts = {"above": "\n".join(lines[:at]).strip(), "before": before.strip(), "after": after.strip(),
                     "below": "\n".join(lines[at + 1:]).strip()}
        for k, v in parts.items():
            self.texts[k].setText(v)
        self._changed()

    def _leader(self, key):
        def work():
            self.index = set_leader(self.sketch, self.index, key)
        self._edit(work)

    def _arc(self, key):
        if not self._can_edit():
            return
        if second_arc_on() and circle_pair(self.sketch, self.index) is not None:
            return self._arc_pair(0, key)

        def work():
            self.index = set_arc_condition(self.sketch, self.index, key)
        self._edit(work)

    def _arc_pair(self, which, key):
        def work():
            self.index = set_pair_condition(self.sketch, self.index, which, key)
        self._edit(work)

    def _font(self):
        font, ok = QtWidgets.QFontDialog.getFont(QtGui.QFont(style_of(self.sketch, self.index).get("font") or
                                                             self.font().family()), self, "Font")
        if ok:
            self._edit(lambda: set_style(self.sketch, self.index, font=font.family()))

    # ---------------------------------------------------------------- favourites
    def _favorite_picked(self, n):
        name = self.favorite.itemText(n)
        fav = favorites().get(name)
        if fav:
            self._apply_style(fav)

    def _apply_style(self, st):
        if not self._can_edit():
            return
        self._edit(lambda: set_style(self.sketch, self.index, **{k: st.get(k, DEFAULT[k]) for k in STYLE_KEYS}))
        self._load_widgets()

    def _load_widgets(self):
        st = style_of(self.sketch, self.index)
        self._filling = True
        try:
            self.tolerance.setCurrentText(st["tolerance"])
            self.fit_class.setCurrentText(st.get("fit_class") or "User Defined")
            self.hole_fit.setCurrentText(st.get("hole_fit", ""))
            self._fill_shafts(st.get("shaft_fit", ""))
            self.plus.setValue(st["plus"])
            self.minus.setValue(st["minus"])
            for box, key in ((self.precision, "precision"), (self.tol_precision, "tol_precision"),
                             (self.dual_precision, "dual_precision")):
                if box is self.precision and not self._own_precision():
                    box.setCurrentIndex(0)
                    continue
                box.setCurrentIndex(max(0, box.findData(int(st[key]))))
            for key, e in self.texts.items():
                e.setText(st[key])
            self._compose_text()
            self.upper.setChecked(bool(st.get("upper")))
            self.dual.setChecked(st["dual"])
            for key, r in self.arrows.items():
                r.setChecked(st["arrows"] == key)
            self.override.setChecked(st["override"])
            self.unit.setCurrentIndex(max(0, self.unit.findData(unit_of(st, self.sketch.Document)[0])))
            self.doc_font.setChecked(st["doc_font"])
        finally:
            self._filling = False
        self.refresh()

    def _favorite_button(self, key):
        data = favorites()
        if key == "Default":
            self._apply_style(DEFAULT)
            self.favorite.setCurrentIndex(0)
        elif key == "Add":
            current = self.favorite.currentText()
            name, ok = QtWidgets.QInputDialog.getText(self, "Add or Update a Favorite", "New Favorite name:",
                                                      text="" if current == "<None>" else current)
            if ok and name.strip():
                data[name.strip()] = {k: v for k, v in style_of(self.sketch, self.index).items() if k in STYLE_KEYS}
                save_favorites(data)
                self._fill_favorites()
                self.favorite.setCurrentText(name.strip())
        elif key == "Delete":
            name = self.favorite.currentText()
            if name in data:
                del data[name]
                save_favorites(data)
                self._fill_favorites()
        elif key == "Save":
            name = self.favorite.currentText()
            if name not in data:
                self.show_note("Pick a favorite to save.", True)
                return
            path, _f = QtWidgets.QFileDialog.getSaveFileName(self, "Save a Favorite", name + ".fwfav",
                                                             "Favorites (*.fwfav)")
            if path:
                with open(path, "w") as f:
                    json.dump({name: data[name]}, f, indent=1)
        elif key == "Load":
            paths, _f = QtWidgets.QFileDialog.getOpenFileNames(self, "Load Favorites", "", "Favorites (*.fwfav)")
            for path in paths:
                try:
                    with open(path) as f:
                        data.update(json.load(f))
                except Exception as error:
                    self.show_note("Could not load %s: %s" % (path, error), True)
            save_favorites(data)
            self._fill_favorites()

    # ---------------------------------------------------------------- picks
    def selection_changed(self):
        """SolidWorks closes the page (keeping its work) when the pick moves off the dimension;
        another single dimension picked shows that one."""
        if not alive(self) or self._filling or current() is not self:
            return
        k = picked_dimension(self.sketch)
        if k == self.index:
            return
        if k is not None:
            sketch = self.sketch
            target = _dimension_target(sketch, sketch.Constraints[k])
            if sketchtoolpm.ToolPage.accept(self) is False:
                return
            QtCore.QTimer.singleShot(0, lambda: _show_picked(sketch, k, target))
        elif not _smart_dimension_running():
            sketchtoolpm.ToolPage.accept(self)

    def accept(self):
        if not self._can_edit():
            return False
        if getattr(self, "name", None) is not None and self.name.isModified() and not self._name_allowed():
            self.name.setFocus()
            self.name.selectAll()
            return False
        if not self._take_active_spin():
            return False
        field = QtWidgets.QApplication.focusWidget()
        if isinstance(field, QtWidgets.QLineEdit) and self.isAncestorOf(field):
            # Name, equation and dimension text use editingFinished.
            field.clearFocus()
        # SolidWorks' OK leaves nothing picked, so the page does not come straight back
        try:
            Gui.Selection.removeObserver(self.observer)
        except Exception as _fw_err:
            _fw_log("dimensionpm.py:983", _fw_err)
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("dimensionpm.py:987", _fw_err)
        sketchtoolpm.ToolPage.accept(self)

    def reject(self):
        # Escape and the red cross close the page. The opener polls the
        # selection and would immediately reopen it for the same dimension.
        # Roll back first, then drop only that pick after closing the observer.
        active = current() is self
        sketchtoolpm.ToolPage.reject(self)
        if active:
            try:
                if picked_dimension(self.sketch) == self.index:
                    Gui.Selection.removeSelection(self.doc.Name, self.sketch.Name, "Constraint%d" % (self.index + 1))
            except Exception as error:
                _fw_log("dimensionpm.cancel", error)

    def closing(self):
        # Removing this page from the stack can finish a focused field
        # after OK or Cancel. Never start a second transaction on teardown.
        self._filling = True
        try:
            Gui.Selection.removeObserver(self.observer)
        except Exception as _fw_err:
            _fw_log("dimensionpm.py:994", _fw_err)


class _PageObserver:
    def __init__(self, page):
        self.page = page

    def _soon(self):
        page = self.page
        if page is not None and alive(page):
            QtCore.QTimer.singleShot(0, page.selection_changed)

    def addSelection(self, doc, obj, sub, pnt):
        self._soon()

    def removeSelection(self, doc, obj, sub):
        self._soon()

    def clearSelection(self, doc):
        self._soon()


# --------------------------------------------------------------------------- opening
def picked_dimension(sketch):
    """The index of the one dimension picked in the sketch (and nothing else), else None."""
    subs = relationspm.picked_subs(sketch)
    if len(subs) != 1 or not subs[0].startswith("Constraint"):
        return None
    try:
        k = int(subs[0][len("Constraint"):]) - 1
        return k if sketch.Constraints[k].Type in DIMENSIONAL else None
    except Exception:
        return None


def current():
    page = sketchtoolpm.current()
    return page if isinstance(page, DimensionPage) and alive(page) else None


def _show_picked(sketch, index, target):
    """Do not let an earlier selection displace a new tool or open a reused index."""
    if sketchtoolpm.current() is not None or contextbar.sketch_in_edit() is not sketch:
        return
    if picked_dimension(sketch) != index:
        return
    try:
        if _dimension_target(sketch, sketch.Constraints[index]) != target:
            return
    except (IndexError, RuntimeError, ReferenceError, AttributeError, ValueError):
        return
    show(sketch, index)


def show(sketch, index):
    page = current()
    if page is not None and page.sketch is sketch and page.index == index:
        return page
    if contextbar.sketch_in_edit() is not sketch:
        return None
    page = DimensionPage(sketch, index)
    return page if sketchtoolpm.open_page(page) else None


def show_current(sketch):
    """The open page reads its dimension again when something else set it: a drag, Undo, an equation."""
    page = current()
    if not isinstance(page, DimensionPage) or page.sketch is not sketch or page._filling:
        return
    edit = page.value.lineEdit()
    if edit.hasFocus() and edit.isModified():
        return                      # a value is being typed
    try:
        c = sketch.Constraints[page.index]
        if _dimension_target(sketch, c) != page._target:
            return
        now = math.degrees(c.Value) if is_angle(c) else shown_value(sketch, page.index)
        if abs(page.value.value() - now) > 1e-9:
            page.refresh()
    except (IndexError, RuntimeError, ReferenceError, AttributeError, ValueError) as _fw_err:
        _fw_log("dimensionpm.py:show_current", _fw_err)


def _smart_dimension_running():
    try:
        from .fwsketch import toolbase, dimension
        return isinstance(toolbase.active(), dimension.DimensionTool)
    except Exception:
        return False


class _Opener(QtCore.QObject):
    """Opens the page for one picked dimension, and for each dimension Smart Dimension places
    (once its Modify box is closed, as SolidWorks shows the Dimension PropertyManager then)."""

    def __init__(self):
        super().__init__()
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(300)
        self.timer.timeout.connect(self.check)
        self.timer.start()

    def check(self):
        sketch = contextbar.sketch_in_edit()
        if sketch is None:
            return
        if QtWidgets.QApplication.activeModalWidget() is not None or QtWidgets.QApplication.activePopupWidget():
            return
        tool = _active_tool() if _smart_dimension_running() else None
        other = sketchtoolpm.current()
        if other is not None and not isinstance(other, DimensionPage):
            return
        if other is not None:
            show_current(sketch)
        if tool is not None:
            # The tool owns the last completed placement. The tail of the
            # constraint list may already be a preview for the next click.
            pending = tool._pm_placement
            if pending is None or tool._finalizing or (tool.indexes and tool.open):
                return
            tool._pm_placement = None
            if tool.sketch is not sketch:
                return
            index, target = pending
            try:
                if _dimension_target(sketch, sketch.Constraints[index]) != target:
                    return
            except (IndexError, RuntimeError, ReferenceError, AttributeError, ValueError):
                return
            show(sketch, index)
            return
        k = picked_dimension(sketch)
        if k is not None and other is None:
            show(sketch, k)


def _active_tool():
    try:
        from .fwsketch import toolbase
        return toolbase.active()
    except Exception:
        return None


_opener = None


def register():
    global _opener, _labels
    if _labels is None:
        try:
            _labels = Labels()
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: dimension labels: %s\n" % error)
    if _opener is None:
        try:
            _opener = _Opener()
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: Dimension PropertyManager: %s\n" % error)
