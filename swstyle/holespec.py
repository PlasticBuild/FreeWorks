# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Hole Specification: the Hole Wizard's Type tab, then Positions.

SolidWorks opens the Hole Wizard on its Type tab: the hole type (Counterbore,
Countersink, Hole, Straight Tap, Tapered Tap), Standard, Type, Size, Fit, End
Condition and Options. The Positions tab then asks for a face and places one
hole per click; leaving it makes the hole. Every SolidWorks recording in the
study set picks the type first and the positions after.

FreeCAD's Hole wants its points first. Here the Type tab is our own panel; its
choices are kept (SolidWorks remembers the last hole too). Positions opens a
sketch on the face with the Point tool (holewizard.py), and leaving that sketch
makes the Hole from the kept choices, with no second panel, named the
SolidWorks way (CBore for M5 Socket Head Cap Screw1, M6 Tapped Hole1...).
Editing a Hole later opens FreeCAD's own Hole panel ("Hole Specification").

The sizes and fastener data are FreeCAD's own (PartDesign Hole); nothing is
made up here except drill and dowel diameter lists.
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

import json
import re
import traceback

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets

from . import naming, paths, sketchstart
from . import configedits, contextpick, holeends, holelegacy, holeoptions, holeslot, openedhole
from . import holedata


def _error_css():
    """SolidWorks' red error line, readable on the dark look too (propertymanager.error_css)."""
    try:
        from . import propertymanager
        return propertymanager.error_css()
    except Exception:
        return "color: #c00000;"

PARAMS = paths.PARAM_PATH + "/HoleWizard"
TITLE = "Hole Specification"
ICON = "FEATURES_HOLE_WIZARD"
PANEL = "SWHoleSpec"

KINDS = ("Counterbore", "Countersink", "Hole", "Straight Tap", "Tapered Tap")
# SolidWorks' other four Hole Type buttons: the slots are our own feature (holeslot.py), with the
# tables of their round kinds; Legacy Hole (holelegacy.py) is sized by hand
SLOT_KINDS = ("Legacy Hole", "Counterbore Slot", "Countersink Slot", "Slot")
LATER_KINDS = ()
LEGACY = "Legacy Hole"
BASE = {"Counterbore Slot": "Counterbore", "Countersink Slot": "Countersink", "Slot": "Hole"}


def _base(kind):
    """The round hole kind whose standards, types and sizes a slot kind uses."""
    return BASE.get(kind, kind)
NOT_YET = "Not in FreeCAD yet"
NO_FAVORITE = "No Favorite Selected"
# SolidWorks' hole Options per hole type. Head clearance deepens the counterbore; the three
# countersinks are cut by holeoptions.py (a Hole Options feature after the Hole).
OPTIONS = {
    "Counterbore": ("Head clearance", "Near side countersink", "Under head countersink", "Far side countersink"),
    "Countersink": ("Head clearance", "Near side countersink", "Far side countersink"),
    "Hole": ("Near side countersink", "Far side countersink"),
    "Straight Tap": ("Near side countersink", "Far side countersink"),
}
OPTION_KEYS = {"Head clearance": "clearance", "Near side countersink": "near",
               "Under head countersink": "under", "Far side countersink": "far"}
# hwfix-01: the Options state kept per hole type
OPTION_STATE = ("clearance", "clearance_value", "near", "under", "far", "near_angle", "under_angle", "far_angle")
YELLOW = "QDoubleSpinBox { background: #fff2a8; color: black; }"
METRIC = ("ANSI Metric", "ISO", "AS")
NPT_TAPER = 90.0 - 1.7899          # 1 in 16 on the diameter (NPT, BSPT)

# Type name -> (FreeCAD ThreadType, FreeCAD HoleCutType, tree name word)
CBORE = {
    "Socket Head Cap Screw ISO 4762": ("ISOMetricProfile", "ISO 4762", "Socket Head Cap Screw"),
    "Socket Head Cap Screw with Washer ISO 4762 + 7089":
        ("ISOMetricProfile", "ISO 4762 + 7089", "Socket Head Cap Screw"),
    "Socket Head Cap Screw, Low Head DIN 7984": ("ISOMetricProfile", "DIN 7984", "Low Head Cap Screw"),
    "Hexalobular Pan Head Screw ISO 14583": ("ISOMetricProfile", "ISO 14583", "Pan Head Screw"),
    "Hexalobular Pan Head Screw, Shallow ISO 14583": ("ISOMetricProfile", "ISO 14583 (partial)", "Pan Head Screw"),
    "Socket Head Cap Screw, Fine Thread ISO 12474": ("ISOMetricFineProfile", "ISO 12474", "Socket Head Cap Screw"),
}
CSK = {
    "Socket Countersunk Head Cap Screw ISO 10642": ("ISOMetricProfile", "ISO 10642", "Countersunk Socket Head"),
    "Slotted Countersunk Flat Head ISO 2009": ("ISOMetricProfile", "ISO 2009", "Countersunk Flat Head"),
    "Cross Recessed Countersunk Flat Head ISO 7046": ("ISOMetricProfile", "ISO 7046", "Countersunk Flat Head"),
}
DRILLS = [1.0, 1.5, 2.0, 2.5, 3.0, 3.3, 3.5, 4.0, 4.2, 4.5, 5.0, 5.5, 6.0, 6.5, 6.8, 7.0, 8.0, 8.5, 9.0,
          10.0, 10.2, 11.0, 12.0, 13.0, 14.0, 15.0, 16.0, 17.0, 18.0, 19.0, 20.0, 22.0, 24.0, 25.0, 26.0,
          28.0, 30.0]
DOWELS = [1.0, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0, 12.0, 13.0, 16.0, 20.0, 25.0]
INCH_DRILLS = ["1/16", "3/32", "1/8", "5/32", "3/16", "7/32", "1/4", "9/32", "5/16", "11/32", "3/8",
               "13/32", "7/16", "15/32", "1/2", "9/16", "5/8", "11/16", "3/4", "13/16", "7/8", "15/16", "1"]
# FreeCAD ThreadFit names for SolidWorks' Close / Normal / Loose.
FITS = {"ISOMetricProfile": ("Fine", "Medium", "Coarse"), "UNC": ("Close", "Normal", "Loose")}
FIT_NAMES = ("Close", "Normal", "Loose")

DEFAULT = {"kind": "Hole", "standard": "ISO", "type": "Drill sizes", "size": "Ø10.0",
           "fit": "Normal", "custom": False, "cdia": 0.0, "cdepth": 0.0, "cangle": 90.0,
           "end": "Blind", "depth": 10.0, "tdepth": 0.0, "cosmetic": True,
           "thread_option": "cosmetic", "thread_callout": True, "thread_class": "2B"}

THREAD_OPTIONS = ("cosmetic", "remove", "tapdrill")     # SolidWorks' tap Options radios
TAPS = ("Straight Tap", "Tapered Tap")
THREAD_CLASSES = ("1B", "2B", "3B")                      # ANSI Inch internal thread classes


def thread_option(spec):
    """"cosmetic" (hole at the tap drill, a Cosmetic Thread drawn), "remove" (hole at the thread's own diameter, see
    thread_modelled) or "tapdrill" (the hole at the tap drill size, nothing drawn); older specs carry only "cosmetic"."""
    option = spec.get("thread_option")
    if option in THREAD_OPTIONS:
        return option
    return "cosmetic" if spec.get("cosmetic", True) else "remove"


def thread_removed(spec):
    """Remove thread, as SOLIDWORKS makes it: a plain hole of the thread's diameter."""
    return spec.get("kind") in TAPS and thread_option(spec) == "remove" and bool(spec.get("thread_removed"))


def thread_modelled(spec):
    """Remove thread as it was up to 0.5.5: the thread's form cut into the wall. A hole made that way stays so."""
    return thread_option(spec) == "remove" and not thread_removed(spec)


def removes_thread():
    """Off switch: Mod/FreeWorks/HoleWizard RemoveThreadDiameter false = new holes get the thread's form, as up to 0.5.5."""
    return params().GetBool("RemoveThreadDiameter", True)


def thread_class(spec):
    cls = spec.get("thread_class") or "2B"
    return cls if spec.get("standard") == "ANSI Inch" else ""


def params():
    return App.ParamGet(PARAMS)


def enabled():
    """Off switch: Mod/FreeWorks/HoleWizard SolidWorksOrder false = the old face-first flow."""
    return params().GetBool("SolidWorksOrder", True)


def _portable(spec):
    # A face name only identifies an object within its own document.
    result = dict(spec)
    result.pop("end_target", None)
    return result


def last():
    spec = dict(DEFAULT)
    try:
        spec.update(json.loads(params().GetString("Last", "") or "{}"))
    except ValueError as _fw_err:
        _fw_log("holespec.py:147", _fw_err)
    return _portable(spec)


# SolidWorks' Legacy Hole sizes before any is typed (SW read 1127b, item 4: Counterdrilled opens at
# Diameter 20, Depth 100, C-Drill Diameter 40, C-Drill Depth 20, C-Drill Angle 118°)
LEGACY_FIRST = {"legacy_dia": 10.0, "legacy_head_dia": 16.0, "legacy_head_depth": 5.0, "legacy_angle": 90.0,
                "legacy_taper": 5.0, "depth": 10.0}
LEGACY_TYPE_DEFAULTS = {"Counterdrilled": {"legacy_dia": 20.0, "depth": 100.0, "legacy_head_dia": 40.0,
                                           "legacy_head_depth": 20.0, "legacy_angle": 118.0}}


def _legacy_type_defaults(spec, entered=()):
    """A Legacy Hole type picked: its SolidWorks sizes go into the ones still at their first value
    (a size the user typed stays)."""
    for key, value in LEGACY_TYPE_DEFAULTS.get(spec.get("legacy_type"), {}).items():
        if key in entered:
            continue
        now = spec.get(key)
        if not now or any(abs(float(now) - float(d.get(key, LEGACY_FIRST.get(key, -1)))) < 1e-9
                          for d in [LEGACY_FIRST] + list(LEGACY_TYPE_DEFAULTS.values())):
            spec[key] = value


def remember(spec):
    params().SetString("Last", json.dumps(_portable(spec)))


def favorites():
    """SolidWorks' Favorites: name -> hole specification, kept between sessions."""
    try:
        data = json.loads(params().GetString("Favorites", "") or "{}")
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def set_favorites(data):
    params().SetString("Favorites", json.dumps(data))


# ------------------------------------------------------------------ the data
_sizes_cache = {}
_native_sizes = {}


class _Scratch:
    """Use a fresh Hole, without closing a document under the wizard.

    FreeCAD clears selection across all views when a document closes.
    Share the add-on's hidden, undo-free preview document. A cold size
    lookup can nest another lookup to read the thread list.
    """

    def __enter__(self):
        from . import multiradius
        self.doc = multiradius._scratch_doc()
        self.hole = multiradius._add_preview(self.doc, "PartDesign::Hole", "Hole")
        return self.hole

    def __exit__(self, *exc):
        from . import multiradius
        multiradius._remove_preview(self.doc, self.hole)
        multiradius._not_modified(self.doc)
        return False


def _thread_sizes(thread):
    """Publish the table only after this exact temporary Hole was retired."""
    if thread not in _sizes_cache:
        sizes = {}
        with _Scratch() as hole:
            for each in hole.getEnumerationsOfProperty("ThreadType"):
                hole.ThreadType = each
                sizes[each] = list(hole.getEnumerationsOfProperty("ThreadSize"))
        _sizes_cache.update(sizes)
    return _sizes_cache.get(thread, [])


def standards(kind):
    """Every standard the Hole Wizard lists (FreeCAD's tables for ANSI Metric / ISO, ours for the rest)."""
    return list(holedata.STANDARDS)


# FreeCAD-backed counterbore / countersink types stand for these of our own tables (not listed twice)
_FC_COVERS = {"Socket Head Cap Screw", "Socket Head Cap Screw, Low Head", "Socket Countersunk Head Cap Screw",
              "Flat Head Slotted", "Flat Head Cross Recess"}


def is_data(spec):
    """True when the spec's sizes come from holedata (not from FreeCAD's PartDesign Hole tables)."""
    kind, standard, kind_type = _base(spec["kind"]), spec.get("standard"), spec.get("type")
    if kind == "Counterbore":
        return kind_type not in CBORE
    if kind == "Countersink":
        return kind_type not in CSK
    if kind == "Hole":
        # extapps109: an ANSI Inch screw clearance is SolidWorks' own (read live), not FreeCAD's table
        return kind_type not in ("Screw Clearances",) or holedata.is_inch(spec.get("standard"))
    return False


def types(kind, standard):
    if kind == "Hole" and standard == "ANSI Inch":
        return ["All Drill sizes", "Dowel Holes", "Fractional Drill Sizes",
                "Helicoil Tap Drills", "Letter Drill Sizes", "Number Drill Sizes",
                "Pipe Tap Drills", "Screw Clearances", "Tap Drills"]
    kind = _base(kind)
    inch = holedata.is_inch(standard)
    if kind in ("Counterbore", "Countersink"):
        ours = holedata.types(kind, standard)
        if standard in METRIC:
            own = list(CBORE if kind == "Counterbore" else CSK)
            return own + [t for t in ours if t not in _FC_COVERS]
        return ours
    return holedata.types(kind, standard)


def thread_of(spec):
    """FreeCAD ThreadType for the spec, or 'None' for a plain diameter."""
    kind, kind_type = _base(spec["kind"]), spec["type"]
    if kind == LEGACY:
        return "None"
    if is_data(spec):
        return "None"
    if kind == "Counterbore":
        return CBORE.get(kind_type, ("ISOMetricProfile",))[0]
    if kind == "Countersink":
        return CSK.get(kind_type, ("ISOMetricProfile",))[0]
    inch = holedata.is_inch(spec["standard"])
    if kind == "Hole":
        return "UNC" if inch else "ISOMetricProfile"
    if kind == "Straight Tap":
        if inch:
            return kind_type.split()[-1] if kind_type.split()[-1] in ("UNC", "UNF", "UNEF") else "UNC"
        return "ISOMetricFineProfile" if kind_type == "Fine Tapped hole" else "ISOMetricProfile"
    return "NPT" if inch else "BSP"


def _show_size(thread, size):
    """M5x0.8 -> M5 for coarse metric (SolidWorks lists M5)."""
    if thread == "ISOMetricProfile":
        return size.split("x")[0]
    return size


def sizes(spec):
    """The size list of a hole type, less the sizes ticked off in Toolbox Settings > Hole Wizard (extapps98)."""
    out = _sizes(spec)
    try:
        from . import toolboxconfig
        return toolboxconfig.hole_wizard_sizes(spec.get("standard"), _base(spec["kind"]), spec.get("type"), out)
    except Exception as _fw_err:
        _fw_log("holespec.py:toolbox-sizes", _fw_err)
        return out


def _fraction_drill(spec):
    return (spec.get("kind") == "Hole" and spec.get("standard") == "ANSI Inch"
            and spec.get("type") == "Fractional Drill Sizes")


def _fraction_series(spec):
    return _fraction_drill(spec) and bool(spec.get("fraction64"))


def _drill_series(spec):
    if spec.get("kind") != "Hole" or spec.get("standard") != "ANSI Inch":
        return False
    return (_fraction_series(spec) or spec.get("type") == "All Drill sizes" or
            (spec.get("type") in ("Number Drill Sizes", "Letter Drill Sizes")
             and bool(spec.get("drill_2024"))))


def _tap_drill_table(spec):
    if spec.get("kind") == "Hole" and spec.get("standard") == "ANSI Inch":
        # Older unpitched taps and quoted dowels have different
        # dimensions. Leave them alone when editing a saved feature.
        if spec.get("type") in ("Tap Drills", "Dowel Holes") and not spec.get("plain_inch_2024"):
            return None
        return holedata.TAP_DRILL_INCH.get(spec.get("type"))
    return None


def _inch_clearance(spec):
    return (spec.get("kind") == "Hole" and spec.get("standard") == "ANSI Inch"
            and spec.get("type") == "Screw Clearances")


def _clearance_series(spec):
    return _inch_clearance(spec) and bool(spec.get("clearance_2024"))


def _sizes(spec):
    if _inch_clearance(spec):
        choices = list(holedata.SCREW_CLEARANCES)
        # Keep the old spelling for the current mixed fraction until
        # the user chooses a different size or fit.
        current = spec.get("size") or ""
        if not _clearance_series(spec) and " " in current:
            choices = [current if key == current.replace(" ", "-") else key for key in choices]
        return choices
    table = _tap_drill_table(spec)
    if table is not None:
        return list(table)
    if _drill_series(spec):
        if _fraction_series(spec):
            return [key for key in holedata.DRILL_INCH if key.endswith('"')]
        if spec["type"] == "Letter Drill Sizes":
            return list(holedata.LETTER_DRILLS)
        if spec["type"] == "Number Drill Sizes":
            return list(holedata.NUMBER_INCH)
        return list(holedata.DRILL_INCH)
    if _socket_series(spec):
        return list(holedata.SOCKET_SEATS)
    if is_data(spec):
        return holedata.sizes(_base(spec["kind"]), spec["standard"], spec["type"])
    thread = thread_of(spec)
    out = [_show_size(thread, s) for s in _thread_sizes(thread)]
    kind = _base(spec["kind"])
    # pkg148: only the sizes the tap tables (ASME B1.1, B1.20.1, ISO 7-1) give a pitch and tap drill for;
    # FreeCAD lists some more (NPT 5-12 in, BSP parallel sizes such as 1 3/4, UNF 1 3/16)
    if kind == "Tapered Tap":
        table = holedata.NPT if holedata.is_inch(spec["standard"]) else holedata.BSPT
        out = [s for s in out if s in table]
    elif kind == "Straight Tap" and holedata.is_inch(spec["standard"]):
        series = thread if thread in ("UNC", "UNF", "UNEF") else "UNC"
        out = [s for s in out if s in holedata.TAP_SERIES[series]]
    return out


def data_dims(spec):
    """holedata's sizes for the spec (hole, head diameter / depth / angle, tap drill, thread name)."""
    if _socket_series(spec):
        return holedata.finished_bore(holedata.SOCKET_SEATS, spec["size"], spec.get("fit", "Normal"))
    if _clearance_series(spec):
        diameter = holedata.screw_clearance(spec["size"], spec.get("fit", "Normal"))
        return dict(hole=diameter, head_d=0.0, head_depth=0.0, head_angle=90.0)
    table = _tap_drill_table(spec)
    if _drill_series(spec):
        table = holedata.DRILL_INCH
    if table is not None:
        diameter = round(table[spec["size"]] * holedata.INCH, 6)
        return dict(hole=diameter, head_d=0.0, head_depth=0.0, head_angle=90.0)
    values = holedata.dims(_base(spec["kind"]), spec["standard"], spec["type"], spec["size"],
                           spec.get("fit", "Normal"))
    if spec.get("socket_2024") and _socket_preset(spec):
        # 2024 ANSI Inch, #10 Normal. These are finished clearance
        # dimensions, not fastener diameters requiring an allowance.
        # Exact millimetres for .2010, .3750 and .1900 inches. Avoid
        # rounding 9.524999999999999 down at two decimal places.
        return dict(values, hole=5.1054, head_d=9.525, head_depth=4.826)
    return values


def _freecad_size(thread, shown, hole=None):
    # FreeCAD updates ThreadSize when ThreadType is assigned. On a cold
    # assembly lookup the current Hole already has the table. Creating
    # a second hidden document here also interferes with nested previews.
    sizes = _sizes_cache.get(thread)
    if sizes is None:
        if hole is None:
            sizes = _thread_sizes(thread)
        else:
            if hole.ThreadType != thread:
                raise RuntimeError("The selected hole standard changed.")
            sizes = list(hole.getEnumerationsOfProperty("ThreadSize"))
            if not sizes or hole.ThreadType != thread:
                raise RuntimeError("The selected hole size table is unavailable.")
            _sizes_cache[thread] = sizes
    for size in sizes:
        if _show_size(thread, size) == shown:
            return size
    return None


def _fraction(text):
    text = text.strip('"').strip()
    whole = 0.0
    if " " in text:
        head, text = text.split(" ", 1)
        whole = float(head)
    if "/" in text:
        a, b = text.split("/")
        return whole + float(a) / float(b)
    return whole + float(text)


def nominal(spec):
    """(nominal diameter mm, pitch mm) for depth defaults."""
    size = spec["size"]
    if size.startswith("Ø"):
        return float(size[1:]), 0.0
    if _base(spec["kind"]) == "Hole" and is_data(spec):
        try:
            return data_dims(spec)["hole"], 0.0
        except Exception as _fw_err:
            _fw_log("holespec.py:318", _fw_err)
    match = re.match(r"M([\d.]+)(?:x([\d.]+))?", size)
    if match:
        d = float(match.group(1))
        pitch = float(match.group(2)) if match.group(2) else _metric_pitch(d)
        return d, pitch
    match = re.match(r"#(\d+)", size)
    if match:
        d = (0.060 + 0.013 * int(match.group(1))) * 25.4
        return d, d * 0.1
    try:
        d = _fraction(size) * 25.4
    except (ValueError, ZeroDivisionError):
        d = 6.0
    return d, d * 0.1


def _metric_pitch(d):
    for size in _thread_sizes("ISOMetricProfile"):
        match = re.match(r"M([\d.]+)x([\d.]+)", size)
        if match and float(match.group(1)) == d:
            return float(match.group(2))
    return d * 0.15


def tap_depths(spec):
    """SolidWorks' Blind (2*DIA): thread 2 x nominal, tap drill a few pitches deeper."""
    d, pitch = nominal(spec)
    thread = round(2 * d, 2)
    return round(thread + max(3 * pitch, 1.0), 1), thread


def has_fit(spec):
    return _base(spec["kind"]) in ("Counterbore", "Countersink") or \
        (_base(spec["kind"]) == "Hole" and spec["type"] == "Screw Clearances")


def _inch_socket(spec):
    return (spec.get("kind") == "Counterbore" and spec.get("standard") == "ANSI Inch"
            and spec.get("type") == "Socket Head Cap Screw")


def _socket_series(spec):
    # Version the full list separately from the earlier #10 Normal fix.
    # An old #12 or a non-Normal fit must keep its original geometry.
    return _inch_socket(spec) and bool(spec.get("socket_series"))


def _socket_preset(spec):
    return _inch_socket(spec) and spec.get("size") == "#10" and spec.get("fit", "Normal") == "Normal"


def _finished_seat(spec):
    return (_socket_series(spec) or _socket_preset(spec) or
            (spec.get("kind") == "Counterbore" and spec.get("standard") == "ANSI Inch"
             and spec.get("type") in holedata.INCH_SEATS))


def _custom_bore(spec):
    return ((spec.get("kind") == "Countersink" and spec.get("standard") == "ANSI Inch")
            or spec.get("kind") in ("Counterbore Slot", "Countersink Slot")
            or _finished_seat(spec))


def custom_fields(spec):
    """Which Show custom sizing fields the spec has."""
    kind = _base(spec["kind"])
    if kind == "Counterbore":
        return ("bore_dia", "cdia", "cdepth") if _custom_bore(spec) else ("cdia", "cdepth")
    if kind == "Countersink":
        return ("bore_dia", "cdia", "cangle") if _custom_bore(spec) else ("cdia", "cangle")
    if kind == "Hole":
        return ("cdia",)          # the through hole diameter
    if kind == "Straight Tap" and thread_option(spec) != "remove":
        # the tap drill, and the angle of its point; a hole of the thread's diameter has no tap drill
        flat = spec.get("type") == "Bottoming Tapped Hole" and not tap_point(spec)
        return ("cdia",) if flat or spec.get("end") == "Through All" else ("cdia", "cangle")
    return ()


def tap_drill(spec):
    """The diameter of a tap's hole where it is not the table's tap drill: the one typed for a straight tap, or the thread's
    own for Remove thread. 0 for the table's."""
    if thread_removed(spec):
        return holedata.thread(spec["kind"], spec["standard"], spec["type"], spec["size"])[0]
    if spec.get("kind") != "Straight Tap" or thread_option(spec) == "remove":
        return 0.0
    return float(spec.get("tap_diameter") or 0.0)


def _catalog_cut(spec):
    """Return finished sizes for round cuts backed by the local tables."""
    import math
    if spec.get("kind") == "Hole" and is_data(spec):
        diameter = data_dims(spec)["hole"]
        if spec.get("custom") and spec.get("cdia"):
            diameter = float(spec["cdia"])
        if diameter > 0:
            return diameter, diameter, 0.0, 90.0
        return None
    if (spec.get("kind") not in ("Counterbore", "Countersink")
            or spec.get("standard") != "ANSI Inch" or not is_data(spec)):
        return None
    data = data_dims(spec)
    bore, head = data["hole"], data["head_d"]
    depth, angle = data["head_depth"], data["head_angle"]
    if spec.get("custom"):
        if _custom_bore(spec):
            bore = float(spec.get("bore_dia") or bore)
        head = float(spec.get("cdia") or head)
        if spec["kind"] == "Counterbore":
            depth = float(spec.get("cdepth") or depth)
        else:
            angle = float(spec.get("cangle") or angle)
    if spec["kind"] == "Countersink" and 0 < angle < 180:
        # HoleCutDepth is measured to the theoretical apex of the cone.
        depth = .5 * head / math.tan(math.radians(.5 * angle))
    if not (0 < bore < head and depth > 0 and 0 < angle < 180):
        return None
    return bore, head, depth, angle


def hole_sizes(spec):
    """Bore and head diameters, head depth and countersink angle, before options."""
    try:
        drill = tap_drill(spec)
        if drill:
            return drill, drill, 0.0, 90.0
        dims = _catalog_cut(spec)
        if dims is not None:
            return dims
        # Only cache successful native table reads. The end condition,
        # position, and optional clearance do not enter sizes_only.
        key = None
        if not is_data(spec) and thread_of(spec) != "None":
            key = tuple(spec.get(k) for k in (
                "standard", "kind", "type", "size", "fit", "custom",
                "cdia", "cdepth", "cangle", "bore_dia"))
            if key in _native_sizes:
                return _native_sizes[key]
        with _Scratch() as hole:
            try:
                apply(hole, dict(spec, near=False, under=False, far=False, clearance=False),
                      sizes_only=True)
            except Exception as _fw_err:
                _fw_log("holespec.py:376", _fw_err)
                key = None
            cut = str(hole.HoleCutType) != "None"
            dims = (hole.Diameter.Value, hole.HoleCutDiameter.Value if cut else hole.Diameter.Value,
                    hole.HoleCutDepth.Value if cut else 0.0, hole.HoleCutCountersinkAngle.Value if cut else 90.0)
        if key is not None:
            if len(_native_sizes) >= 128:
                _native_sizes.pop(next(iter(_native_sizes)))
            _native_sizes[key] = dims
        return dims
    except Exception:
        d = nominal(spec)[0]
        return d, d * 1.6, d, 90.0


def is_tap(spec):
    return spec["kind"] in TAPS


# ------------------------------------------------------------------ the feature
def thread_through(spec):
    """Older files have no thread_end and follow the drill's Through All setting."""
    return spec.get("end") == "Through All" and (
        spec.get("kind") != "Straight Tap" or spec.get("thread_end") != "Blind")


def tap_point(spec):
    return (spec.get("tap_point", False) and spec.get("type") == "Bottoming Tapped Hole"
            and spec.get("kind") == "Straight Tap" and spec.get("end") == "Blind")


def apply(hole, spec, sizes_only=False):
    """Set a PartDesign Hole from the spec (property order matters: thread
    type, then size, then cut type, then custom values)."""
    if not sizes_only:
        holeends.begin_edit(hole)
    # Reapplying the drill settings when only the thread changes can
    # reset ThreadDepth during native Undo. Leave an unchanged drill alone.
    if not sizes_only and spec["kind"] == "Straight Tap" and spec.get("end") == "Through All":
        previous = stored(hole)
        drill = ("kind", "standard", "type", "size", "fit", "end", "depth", "reverse", "tap_diameter")
        if (previous and all(previous.get(k) == spec.get(k) for k in drill) and tap_drill(previous) == tap_drill(spec)
                and hole.Threaded and hole.DepthType == "ThroughAll"):
            _thread_length(hole, spec, True)
            hole.ModelThread = thread_modelled(spec)
            _native_texture(hole, spec)
            store(hole, spec)
            return
    thread = thread_of(spec)
    kind = _base(spec["kind"])
    custom = bool(spec.get("custom"))
    hole.Threaded = False
    hole.ModelThread = False
    hole.Tapered = False
    hole.HoleCutCustomValues = False
    hole.ThreadType = thread
    data = data_dims(spec) if is_data(spec) else None
    if thread == "None":
        diameter = data["hole"] if data else _fraction(spec["size"]) * 25.4
        if custom and kind == "Hole" and spec.get("cdia"):
            diameter = float(spec["cdia"])
        if custom and _custom_bore(spec) and spec.get("bore_dia"):
            diameter = float(spec["bore_dia"])
        hole.Diameter = diameter
    else:
        fc_size = _freecad_size(thread, spec["size"], hole)
        if fc_size is not None:
            hole.ThreadSize = fc_size
        if has_fit(spec):
            names = FITS.get(thread, FITS["UNC"] if thread in ("UNF", "UNEF") else FITS["ISOMetricProfile"])
            fit = spec.get("fit", "Normal")
            want = names[FIT_NAMES.index(fit)] if fit in FIT_NAMES else names[1]
            if want in hole.getEnumerationsOfProperty("ThreadFit"):
                hole.ThreadFit = want
    cut = "None"
    if kind == "Counterbore":
        cut = CBORE.get(spec["type"], ("", "ISO 4762"))[1]
    elif kind == "Countersink":
        cut = CSK.get(spec["type"], ("", "ISO 10642"))[1]
    if data and kind in ("Counterbore", "Countersink"):
        cut = kind          # FreeCAD's plain Counterbore / Countersink, sized from our table
    if cut in hole.getEnumerationsOfProperty("HoleCutType"):
        hole.HoleCutType = cut
        if cut not in ("None", kind) and hole.HoleCutDiameter.Value <= hole.Diameter.Value:
            # FreeCAD kept the head of a small size before. Without one it takes the head from its table
            hole.HoleCutType = "None"
            hole.HoleCutCustomValues = True
            hole.HoleCutDiameter, hole.HoleCutDepth = 0.0, 0.0
            hole.HoleCutCustomValues = False
            hole.HoleCutType = cut
        if kind == "Countersink" and cut != kind and abs(hole.HoleCutCountersinkAngle.Value - 90.0) > 1e-6:
            hole.HoleCutCountersinkAngle = 90.0     # nor does it leave 82 degrees where its table lacks the size
        if cut not in ("None", kind) and hole.HoleCutCustomValues and (custom or spec.get("clearance")) and not spec.get(AS_BEFORE):
            # A size that FreeCAD's table lacks: FreeCAD makes up a head, and puts it back over other values each time
            # that the depth changes. Its plain Counterbore and Countersink keep them.
            made_up = hole.HoleCutDiameter.Value, hole.HoleCutDepth.Value
            hole.HoleCutType = kind
            hole.HoleCutDiameter = made_up[0]
            if kind == "Counterbore":
                hole.HoleCutDepth = made_up[1]
    if data and kind in ("Counterbore", "Countersink"):
        hole.HoleCutDiameter = data["head_d"]
        if kind == "Counterbore":
            hole.HoleCutDepth = data["head_depth"]
        else:
            hole.HoleCutCountersinkAngle = data["head_angle"]
    if kind in ("Counterbore", "Countersink") and custom:
        hole.HoleCutCustomValues = True
        if spec.get("cdia"):
            hole.HoleCutDiameter = float(spec["cdia"])
        if kind == "Counterbore" and spec.get("cdepth"):
            hole.HoleCutDepth = float(spec["cdepth"])
        if kind == "Countersink" and spec.get("cangle"):
            hole.HoleCutCountersinkAngle = float(spec["cangle"])
    if kind == "Counterbore" and spec.get("clearance") and float(spec.get("clearance_value") or 0) > 0:
        base_depth = float(spec["cdepth"]) if custom and spec.get("cdepth") else hole.HoleCutDepth.Value
        hole.HoleCutCustomValues = True
        hole.HoleCutDepth = base_depth + float(spec["clearance_value"])
    if kind == "Hole" and custom and thread != "None" and spec.get("cdia"):
        # A screw clearance with its own through hole diameter is a plain hole.
        hole.ThreadType = "None"
        hole.Diameter = float(spec["cdia"])
    if sizes_only:
        # Setting depth on a detached Hole raises before Threaded is set.
        # Query the tap drill diameter without attempting to build a cut.
        if is_tap(spec):
            hole.Threaded = True
        return
    if "Reversed" in hole.PropertiesList:
        hole.Reversed = bool(spec.get("reverse"))      # SolidWorks' Reverse Direction (pkg166)
    through = spec.get("end") == "Through All"
    hole.DepthType = "ThroughAll" if through else "Dimension"
    hole.Depth = _blind_depth(hole, spec)
    # A bottoming tap does not imply a flat drill. Preserve old flat
    # features on re-edit unless they carry the new point choice.
    pointed = tap_point(spec)
    hole.DrillPoint = "Flat" if (spec["type"] == "Bottoming Tapped Hole" and not pointed) or openedhole.flat(spec) else "Angled"
    if pointed or (kind == "Straight Tap" and hole.DrillPoint == "Angled"
                   and (spec.get("tap_angle") or (stored(hole) or {}).get("tap_angle"))):
        hole.DrillPointAngle = float(spec.get("tap_angle") or 118.)
    if is_tap(spec):
        hole.Threaded = True
        hole.ModelThread = thread_modelled(spec)
        _native_texture(hole, spec)
        if kind == "Tapered Tap":
            hole.Tapered = True
            hole.TaperedAngle = NPT_TAPER
            if through:
                # FreeCAD's threaded tapered hole narrows to nothing over Through All's long tool ("Could not
                # revolve sketch", features-429): a depth past the part's far side, short of the point
                import math
                base = getattr(hole, "BaseFeature", None)
                reach = base.Shape.BoundBox.DiagonalLength + 1.0 if base is not None and not base.Shape.isNull() else 100.0
                point = 0.9 * (hole.Diameter.Value / 2.0) / math.tan(math.radians(90.0 - NPT_TAPER))
                hole.DepthType = "Dimension"
                hole.Depth = min(reach, point)
        _thread_length(hole, spec, through)
        if tap_drill(spec):
            hole.Diameter = tap_drill(spec)
    store(hole, spec)


def _blind_depth(hole, spec):
    depth = max(float(spec.get("depth") or 10.0), 0.01)
    if _base(spec["kind"]) in ("Counterbore", "Countersink") and depth <= (
            hole.HoleCutDepth.Value if spec.get(AS_BEFORE) else head_floor(hole, spec) + 1e-6):
        depth = hole.HoleCutDepth.Value + nominal(spec)[0]   # a blind hole below its head: see _check_depth
    return depth


def _thread_length(hole, spec, through):
    if thread_through(spec):
        if through and spec["kind"] == "Straight Tap" and hole.ThreadDepthType != "Hole Depth":
            # Keep the same undo order if the user switches back to Blind
            # and types a longer thread in this very edit.
            hole.Depth = hole.Depth.Value
        hole.ThreadDepthType = "Hole Depth"
    else:
        length = float(spec.get("tdepth") or hole.Depth.Value)
        # FreeCAD also bounds a blind thread by the hidden Depth property
        # on a ThroughAll drill. Set that bound before the thread so Redo
        # restores the two properties in the same order. The wizard keeps
        # the chosen blind drill depth separately for a later mode switch.
        if through:
            # Record Depth first even when the initial preview still fits.
            # A later preview in the same transaction may extend past it.
            hole.Depth = max(hole.Depth.Value, length)
        if hole.ThreadDepthType != "Dimension":
            hole.ThreadDepthType = "Dimension"
        hole.ThreadDepth = length if through else min(length, hole.Depth.Value)


SPEC_PROPERTY = "HoleWizardSpec"


def store(hole, spec):
    """Keep the Hole Wizard choices on the feature (standard, type, size, fit...) as JSON, as a
    SolidWorks hole carries its Hole Wizard data: Smart Fasteners and Edit Feature read it back."""
    if SPEC_PROPERTY not in hole.PropertiesList:
        hole.addProperty("App::PropertyString", SPEC_PROPERTY, "Hole Wizard",
                         "Hole Wizard choices: standard, type, size, fit (JSON)")
    keep = {k: v for k, v in spec.items() if isinstance(v, (str, int, float, bool)) or v is None}
    if isinstance(spec.get("tolerances"), dict):    # the Tolerance/Precision group's settings go with the hole
        keep["tolerances"] = {k: dict(v) for k, v in spec["tolerances"].items() if isinstance(v, dict)}
    hole.HoleWizardSpec = json.dumps(keep, sort_keys=True)


def stored(hole):
    """The Hole Wizard choices stored on a hole, or None."""
    try:
        text = getattr(hole, SPEC_PROPERTY, "")
        return json.loads(text) if text else None
    except Exception:
        return None


def tree_name(spec):
    """SolidWorks' name for the new hole feature (without the number)."""
    if spec["kind"] == LEGACY:
        return "Hole"
    if spec["kind"] in BASE:
        name = tree_name(dict(spec, kind=BASE[spec["kind"]]))
        if spec["kind"] == "Slot":
            return name.replace("Hole", "Slot")
        return name.replace("CBore for", "CBore Slot for").replace("CSK for", "CSK Slot for")
    kind, size = spec["kind"], spec["size"]
    thread = thread_of(spec)
    if kind in ("Counterbore", "Countersink"):
        table = CBORE if kind == "Counterbore" else CSK
        word = table[spec["type"]][2] if spec["type"] in table else \
            holedata.tree_word(kind, spec["standard"], spec["type"])
        return "%s for %s %s" % ("CBore" if kind == "Counterbore" else "CSK", size, word)
    if kind == "Straight Tap":
        return "%s%s Tapped Hole" % (size, " " + thread if thread in ("UNC", "UNF", "UNEF") else "")
    if kind == "Tapered Tap":
        return "%s Tapered Pipe Tap" % size.strip('"')
    if spec["type"] == "Screw Clearances":
        return "%s Clearance Hole" % size
    if spec["type"] == "Dowel Holes":
        table = _tap_drill_table(spec)
        if table is not None:
            return "%s (%s) Dowel Hole" % (size, format(table[size], ".5f").rstrip("0").rstrip("."))
        return "%s Dowel Hole" % size
    if spec["type"] == "Tap Drills":
        if _tap_drill_table(spec) is not None:
            return "Tap Drill for %s Tap" % size
        return "Tap Drill for %s" % size
    if spec["standard"] == "ANSI Inch" and spec["type"] == "Helicoil Tap Drills":
        return "Tap Drill for %s Helicoil" % size.rsplit("-", 1)[0]
    if spec["type"] == "Pipe Tap Drills":
        return "Pipe Tap Drill for %s Tap" % size
    if spec["type"] in ("Letter Drill Sizes", "Number Drill Sizes") or (
            spec["type"] == "All Drill sizes" and not size.endswith('"')):
        return "%s (%.2f) Diameter Hole" % (size, nominal(spec)[0])
    if size.endswith('"'):
        return "%s (%.2f) Diameter Hole" % (size.strip('"'), _fraction(size) * 25.4)
    value = size.lstrip("Ø")
    return "%s (%s) Diameter Hole" % (size, value.rstrip("0").rstrip("."))


def _body_of(obj):
    for parent in obj.InList:
        if parent.TypeId == "PartDesign::Body":
            return parent
    return None


def _slot_values(spec, *, validate=True):
    hole_d, head_d, head_depth, head_angle = hole_sizes(spec)
    base = BASE[spec["kind"]]
    if spec.get("custom"):
        if base in ("Counterbore", "Countersink") and spec.get("bore_dia"):
            hole_d = float(spec["bore_dia"])
        if base == "Hole" and spec.get("cdia"):
            hole_d = float(spec["cdia"])
        if base in ("Counterbore", "Countersink") and spec.get("cdia"):
            head_d = float(spec["cdia"])
        if base == "Counterbore" and spec.get("cdepth"):
            head_depth = float(spec["cdepth"])
        if base == "Countersink" and spec.get("cangle"):
            head_angle = float(spec["cangle"])
    if base == "Counterbore" and spec.get("clearance") and float(spec.get("clearance_value") or 0) > 0:
        head_depth += float(spec["clearance_value"])
    through = spec.get("end") == "Through All"
    depth = max(float(spec.get("depth") or 10.0), 0.01)
    if base == "Counterbore" and depth <= head_depth:
        depth = head_depth + hole_d
    length = float(spec.get("slot_length", hole_d * 2))
    message = holeslot.length_error(length, hole_d)
    if validate and message:
        raise ValueError(message)
    return spec["kind"], hole_d, length, head_d, head_depth, head_angle, through, depth


def _live_dimensions(hole, spec):
    """A property edit can be newer than the saved Wizard choices."""
    if getattr(hole, "HoleEnd", ""):
        spec["end_target"] = hole.HoleEndTarget         # it followed the edits before the hole (holeends)
    if hole is None or not hasattr(hole, "Positions"):
        return
    if hasattr(hole, "HoleType"):
        spec.update(kind=LEGACY, legacy_type=str(hole.HoleType), legacy_dia=float(hole.Diameter),
                    legacy_head_dia=float(hole.HeadDiameter), legacy_head_depth=float(hole.HeadDepth),
                    legacy_angle=float(hole.HeadAngle), legacy_taper=float(hole.TaperAngle))
    elif hasattr(hole, "SlotLength"):
        spec.update(kind=str(hole.Kind), slot_length=float(hole.SlotLength), slot_angle=float(hole.Angle))
    else:
        return
    spec["reverse"] = bool(getattr(hole, "WizardReverse", False))
    spec["depth"] = float(hole.Depth)
    if hole.ThroughAll:
        spec["end"] = "Through All"
    elif getattr(hole, "WizardEnd", ""):
        spec.update(end=hole.WizardEnd, end_offset=float(hole.WizardOffset), end_reverse=bool(hole.WizardFlip))
        ref = hole.WizardTarget
        spec["end_target"] = holeends.target_text(ref[0], ref[1][0] if ref[1] else "") if ref and ref[0] else ""
    elif spec.get("end") == "Through All":
        spec["end"] = "Blind"


def _live_hole_sizes(hole, spec):
    """The sizes a Hole has now, where they are newer than its stored choices: another configuration is shown (each has its
    own depth), or an equation or the design table gave the number."""
    if hole is None or hole.TypeId != "PartDesign::Hole" or spec.get("kind") not in KINDS:
        return
    end = spec.get("end")
    if end == "Blind" and str(hole.DepthType) == "Dimension" and abs(hole.Depth.Value - _blind_depth(hole, spec)) > 1e-6:
        spec["depth"] = hole.Depth.Value
    elif end != "Blind":
        from . import configs, configmanager        # the depth Blind had here, should it be chosen again
        table = configmanager.table(hole.Document)
        cell = configs._number(configs.cell_value(table, configs.alias_of(hole, prop="Depth", t=table)) or "") if table else None
        if isinstance(cell, float) and cell > 0:
            spec["depth"] = cell
    if is_tap(spec) and end in ("Blind", "Through All") and str(hole.ThreadDepthType) == "Dimension":
        length = float(spec.get("tdepth") or hole.Depth.Value)
        if abs(hole.ThreadDepth.Value - (length if end == "Through All" else min(length, hole.Depth.Value))) > 1e-6:
            spec["tdepth"] = hole.ThreadDepth.Value
    driven = {prop for prop, _formula in hole.ExpressionEngine}
    kind, custom, (bore, head, deep, angle) = spec["kind"], spec.get("custom"), hole_sizes(spec)
    if kind == "Straight Tap":
        if "Diameter" in driven and abs(hole.Diameter.Value - (tap_drill(spec) or bore)) > 1e-6:
            spec["tap_diameter"] = hole.Diameter.Value
        return
    fields = {"Hole": (("Diameter", "cdia", bore),),
              "Counterbore": (("Diameter", "bore_dia", bore), ("HoleCutDiameter", "cdia", head), ("HoleCutDepth", "cdepth", deep)),
              "Countersink": (("Diameter", "bore_dia", bore), ("HoleCutDiameter", "cdia", head),
                              ("HoleCutCountersinkAngle", "cangle", angle))}.get(kind, ())
    more = float(spec.get("clearance_value") or 0) if spec.get("clearance") else 0.0      # Head clearance deepens the head
    fields = [row for row in fields if row[1] in custom_fields(spec)]
    live = {key: getattr(hole, prop).Value - (more if key == "cdepth" else 0.0) for prop, key, _size in fields}
    if any(prop in driven and abs(live[key] - float(custom and spec.get(key) or size or 0)) > 1e-6 for prop, key, size in fields):
        spec.update(live, custom=True)


def _live_slot_sizes(hole, spec):
    # The catalog may select a different size while normalizing old choices.
    # Only override it when it would change the actual cut.
    if hole is None or not hasattr(hole, "SlotLength"):
        return False
    kind, bore, _, head, depth, angle, _, _ = _slot_values(spec, validate=False)
    width = float(hole.Diameter)
    sizes = {"cdia": width}
    changed = abs(width - bore) > 1e-8
    if kind != "Slot":
        sizes.update(bore_dia=width, cdia=float(hole.HeadDiameter))
        changed |= abs(sizes["cdia"] - head) > 1e-8
        if kind == "Counterbore Slot":
            delta = float(hole.HeadDepth) - depth
            sizes["cdepth"] = float(hole.HeadDepth)
            if spec.get("clearance"):
                offset = max(0., float(spec.get("clearance_value") or 0.))
                if offset < sizes["cdepth"]:
                    sizes["cdepth"] -= offset
                else:
                    sizes["clearance"] = False
            changed |= abs(delta) > 1e-8
        else:
            sizes["cangle"] = float(hole.HeadAngle)
            changed |= abs(sizes["cangle"] - angle) > 1e-8
    if changed:
        spec.update(sizes, custom=True)
    return changed


def _compatible_kind(hole, kind):
    if hole is None:
        return True
    if hole.TypeId == "PartDesign::Hole":
        return kind in KINDS
    if hasattr(hole, "SlotLength"):
        return kind in BASE
    return kind == LEGACY and hasattr(hole, "HoleType") and hasattr(hole, "Positions")


def _make_slot(sketch, spec):
    slot = holeslot.make(sketch, *_slot_values(spec), label=naming.next_label(sketch.Document, tree_name(spec)))
    holeends.configure_custom(slot, spec)
    slot.Angle = float(spec.get("slot_angle") or 0.) % 360.
    sketch.Document.recompute()
    return slot


def _placeable(obj, sub):
    from . import holewizard
    return holewizard.placeable(obj, sub)


def _require_solid(hole):
    # A through cut can remove the entire stock yet report Up-to-date.
    # Check the actual result before hiding the base or accepting an edit.
    if not hole.isValid():
        if getattr(hole, "WizardEnd", "") or getattr(hole, "ExactSection", False):
            from . import simplefeature
            raise ValueError(simplefeature.why_failed(hole))
        raise ValueError("The hole could not be built. Check its size, direction and position.")
    shape = hole.Shape
    if shape.isNull() or shape.countElement("Solid") == 0:
        raise ValueError("This hole leaves no solid. Reduce the diameter or change the position.")


def make(sketch, spec, in_transaction=False):
    """The Hole on the sketch's points, from the Type tab's choices. Returns it."""
    doc = sketch.Document
    body = _body_of(sketch)
    if body is None:
        return None
    if not in_transaction:
        doc.openTransaction("Hole Wizard")
    try:
        options = None
        threads = []
        if spec["kind"] == LEGACY:
            hole = holelegacy.make(sketch, spec, naming.next_label(doc, "Hole"))
            holeends.configure_custom(hole, spec)
            doc.recompute()
            _require_solid(hole)
        elif spec["kind"] in BASE:
            hole = _make_slot(sketch, spec)
        else:
            hole = body.newObject("PartDesign::Hole", "Hole")
            hole.Profile = (sketch, [])
            apply(hole, spec)
            hole.Label = naming.next_label(doc, tree_name(spec))
            doc.recompute()
            if spec.get("end") not in ("Blind", "Through All", None):
                holeends.attach(hole, spec)
                doc.recompute()
            _require_solid(hole)
            options = holeoptions.make(hole, spec)
            if options is not None:
                doc.recompute()
            if is_tap(spec) and thread_option(spec) == "cosmetic":
                threads = add_cosmetic_threads(options or hole, sketch, spec)
        if hole is not None and spec["kind"] in (LEGACY,) + tuple(BASE):
            store(hole, spec)
        if options is not None:
            doc.recompute()
        base = hole.BaseFeature
        if getattr(Gui, "ActiveDocument", None) is not None:
            if base is not None and base.ViewObject is not None:
                for prop in ("ShapeAppearance", "LineColor", "PointColor", "Transparency", "DisplayMode"):
                    try:
                        setattr(hole.ViewObject, prop, getattr(base.ViewObject, prop))
                    except Exception as _fw_err:
                        _fw_log("holespec.py:611", _fw_err)
                base.ViewObject.Visibility = False
            sketch.ViewObject.Visibility = False
            hole.ViewObject.Visibility = True
            if options is not None and options.ViewObject is not None:
                for prop in ("ShapeAppearance", "LineColor", "PointColor", "Transparency", "DisplayMode"):
                    try:
                        setattr(options.ViewObject, prop, getattr(hole.ViewObject, prop))
                    except Exception as _fw_err:
                        _fw_log("holespec.py:620", _fw_err)
                hole.ViewObject.Visibility = False
                options.ViewObject.Visibility = True
            if hole is not None and spec["kind"] not in (LEGACY,) + tuple(BASE):
                apply_scope(hole, spec)
            elif hole is not None:
                from . import webodycut
                webodycut.set_scope(hole, bool(spec.get("scope_all", True)), bool(spec.get("scope_auto", True)),
                                    list(spec.get("scope_members") or []))
            for i, each in enumerate(threads):
                if each.ViewObject is None:
                    continue
                shown = options if options is not None else hole
                for prop in ("ShapeAppearance", "LineColor", "PointColor", "Transparency", "DisplayMode"):
                    try:
                        setattr(each.ViewObject, prop, getattr(shown.ViewObject, prop))
                    except Exception as _fw_err:
                        _fw_log("holespec.py:631", _fw_err)
                last = i == len(threads) - 1
                each.ViewObject.Visibility = last
                if last:
                    shown.ViewObject.Visibility = False
    except Exception as error:
        if in_transaction:
            raise
        doc.abortTransaction()
        doc.recompute()
        App.Console.PrintError("Hole Wizard: %s\n" % error)
        App.Console.PrintLog(traceback.format_exc())
        return None
    if not in_transaction:
        doc.commitTransaction()
    return hole


def scope_solids(base):
    """The bodies (solids) a hole could cut: the part as it is before the hole."""
    try:
        return list(base.Shape.Solids) if base is not None else []
    except Exception:
        return []


def apply_scope(hole, spec):
    """SolidWorks' Feature Scope on the Type tab (multibody parts): All bodies, or Selected bodies
    (Auto-select, or the bodies ticked). The hole cuts the chosen bodies only."""
    try:
        from . import multibody, webodycut
        everything = bool(spec.get("scope_all", True))
        webodycut.set_scope(hole, everything, bool(spec.get("scope_auto", True)), list(spec.get("scope_members") or []))
        if everything and multibody.helper_of(hole) is None:
            return
        solids = multibody._base_solids(hole)
        if len(solids) < 2 and multibody.helper_of(hole) is None and not webodycut.choices(hole):
            return
        picks = [int(x) for x in str(spec.get("scope_pick") or "").split(",") if x.strip().isdigit()]
        multibody.set_scope(hole, everything, bool(spec.get("scope_auto", True)),
                            [solids[i] for i in picks if i < len(solids)])
    except Exception as error:
        _fw_log("holespec.py:scope", error)


# ------------------------------------------------------------------ cosmetic thread, callout
def thread_name(spec):
    """(callout thread name, cosmetic thread standard, cosmetic thread size) for a tap spec."""
    kind = _base(spec["kind"])
    major, pitch, name = holedata.thread(kind, spec["standard"], spec["type"], spec["size"])
    if kind == "Tapered Tap":
        return name, "None", ""
    if holedata.is_inch(spec["standard"]):
        return name, "ANSI Inch", name
    p = "%.1f" % pitch if pitch == int(pitch) else "%g" % pitch
    return name, "ISO", "M%gx%s" % (major, p)


def pipe_thread(thread):
    """The name ("1/8-27 NPT") of a Cosmetic Thread that stands on a Tapered Tap and has its diameter, else ""."""
    for owner, _edges in thread.Edge:
        hole = getattr(owner, "Hole", None) or owner        # on the hole, or on its Hole Options
        spec = stored(hole)
        if spec and _base(spec["kind"]) == "Tapered Tap":
            major, _pitch, name = holedata.thread("Tapered Tap", spec["standard"], spec["type"], spec["size"])
            if abs(major - thread.Diameter.Value) < 1e-4:
                return name
    return ""


def _points(sketch):
    place = sketch.getGlobalPlacement()
    out = []
    for i, geo in enumerate(sketch.Geometry):
        if type(geo).__name__ == "Point":
            out.append(place.multVec(App.Vector(geo.X, geo.Y, geo.Z)))
        elif type(geo).__name__ == "Circle" and not sketch.getConstruction(i):     # a hole of an opened part (openedhole)
            out.append(place.multVec(App.Vector(geo.Center)))
    return out


def entry_edges(feature, sketch, radius):
    """For each point of the hole's sketch, the edge (name) its hole begins at: the circle of about this radius nearest
    it, or on a round or uneven face the edge that runs round the hole there."""
    from . import cosmeticthread
    names = []
    # a ball-shaped corner has an edge of no length: it has no curve, and asking for it is an error
    edges = [(i, e) for i, e in enumerate(feature.Shape.Edges, 1) if not e.Degenerated]
    # Sketch points are global. Feature shape edges are in the body's frame.
    body = _body_of(feature)
    inverse = body.getGlobalPlacement().inverse() if body is not None else App.Placement()
    axis = inverse.Rotation.multVec(sketch.getGlobalPlacement().Rotation.multVec(App.Vector(0, 0, 1)))
    for point in _points(sketch):
        point = inverse.multVec(point)
        best = None
        for i, edge in edges:
            curve = getattr(edge, "Curve", None)
            if type(curve).__name__ != "Circle":
                if not cosmeticthread.on_wall(edge, point, axis, radius):
                    continue
                low, high = cosmeticthread.levels(edge, point, axis)
                score = max(low, -high, 0.0)
            elif abs(curve.Radius - radius) > max(0.25 * radius, 0.05):
                continue
            else:
                score = (App.Vector(curve.Center) - point).Length + abs(curve.Radius - radius)
            if best is None or score < best[0]:
                best = (score, "Edge%d" % i)
        if best is not None and best[1] not in names:
            names.append(best[1])
    return names


def _native_texture(hole, spec):
    """FreeCAD 26.3 Hole: CosmeticThread (on by default) puts FreeCAD's thread picture on a tapped hole. FreeCAD's
    Cosmetic Thread already draws the thread the SolidWorks way, so the picture follows its settings: on only for the
    Cosmetic thread option with Tools > Options Cosmetic Threads Shaded on, off for Tap drill diameter (SolidWorks
    draws nothing). Switch Mod/FreeWorks HoleThreadTextureGuard (default on)."""
    if "CosmeticThread" not in hole.PropertiesList:
        return
    try:
        if not App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("HoleThreadTextureGuard", True):
            return
        from . import cosmeticthread
        shaded = App.ParamGet(cosmeticthread.PARAMS).GetBool("Shaded", False)
        hole.CosmeticThread = bool(thread_option(spec) == "cosmetic" and shaded and not hole.ModelThread)
    except Exception as _fw_err:
        _fw_log("holespec.py:native thread texture", _fw_err)


def _thread_depth(hole, spec):
    """How deep the hole's thread goes: less than asked for where the drill ends before it."""
    asked = float(spec.get("tdepth") or 0) or tap_depths(spec)[1]
    if hole is None or str(hole.ThreadDepthType) != "Dimension":
        return asked
    return min(asked, hole.ThreadDepth.Value)


def _thread_wording(spec):
    """What the page says about the Cosmetic Thread's callout: with one or without, and the thread class."""
    return {"ThreadClass": thread_class(spec) or "", "WithCallout": bool(spec.get("thread_callout", True))}


def add_cosmetic_threads(feature, sketch, spec):
    """SolidWorks' "Cosmetic thread" option of a tapped hole: a Cosmetic Thread on each hole's top edge,
    the tap's size and thread depth (THRU for Through All)."""
    try:
        from . import cosmeticthread, simplefeature as sf
    except Exception:
        return []
    doc = feature.Document
    _name, standard, size = thread_name(spec)
    hole = getattr(feature, "Hole", feature)        # the Hole itself, or its Hole Options: never one made before it
    if getattr(hole, "TypeId", "") != "PartDesign::Hole":
        hole = None
    radius = hole.Diameter.Value / 2.0 if hole is not None else nominal(spec)[0] / 2.0
    through = thread_through(spec)
    depth = _thread_depth(hole, spec)
    made, picked = [], feature
    known = {f.name for f in getattr(cosmeticthread.SPEC, "fields", [])}
    for edge in entry_edges(picked, sketch, radius)[:24]:
        values = {"Standard": standard, "EndCondition": "Through" if through else "Blind", "Depth": depth}
        if "ThreadClass" in known and thread_class(spec):
            values["ThreadClass"] = thread_class(spec)          # 1B/2B/3B into the thread's callout
        if "WithCallout" in known:
            values["WithCallout"] = bool(spec.get("thread_callout", True))
        if standard == "None":
            values["Diameter"] = holedata.thread(_base(spec["kind"]), spec["standard"], spec["type"],
                                                 spec["size"])[0]
        else:
            values["Size"] = size
        try:
            obj = _new_simple(cosmeticthread.SPEC, sf, feature, {"Edge": [(picked, [edge])]}, values)
        except Exception as error:
            App.Console.PrintLog("Hole Wizard cosmetic thread: %s\n" % error)
            continue
        if obj is not None and not obj.isValid():
            # a thread our Cosmetic Thread cannot follow (a cone): leave the hole as it is
            body = _body_of(obj)
            doc.removeObject(obj.Name)
            if body is not None and body.Tip is None:
                body.Tip = feature
            doc.recompute()
            continue
        if obj is not None:
            made.append(obj)
            feature = obj          # the next thread follows this one in the body
    return made


def _rename(hole, was, spec):
    """Edit Feature: a hole that kept its Hole Wizard name takes the new one (M6 Tapped Hole1 -> M8 Tapped Hole1)."""
    try:
        before = tree_name(was) if was else None
        after = tree_name(spec)
    except Exception as _fw_err:
        _fw_log("holespec.py:741", _fw_err)
        return
    if not before or before == after:
        return
    number = hole.Label[len(before):] if hole.Label.startswith(before) else ""
    if not number.isdigit():
        number = openedhole.number(hole.Label, before)
    if number.isdigit():
        hole.Label = after + number


def threads_of(hole):
    """The Cosmetic Threads the Hole Wizard put on this hole's edges (on the hole or its Hole Options)."""
    try:
        options = holeoptions.existing(hole)
    except Exception:
        options = None
    owners = [o for o in (hole, options) if o is not None]
    out = []
    for obj in hole.Document.Objects:
        if "SizeFor" not in obj.PropertiesList or "Edge" not in obj.PropertiesList:
            continue
        try:
            links = [each[0] for each in obj.Edge]
        except Exception:
            continue
        if any(link in owners for link in links):
            out.append(obj)
    return out


def _drop(obj, show):
    from . import handover
    doc = obj.Document
    body = _body_of(obj)
    if body is not None:
        was_tip = body.Tip is obj
        before = obj.BaseFeature if hasattr(obj, "BaseFeature") else None
        picks = handover.Picks(obj)
        for after in obj.InList:
            if getattr(after, "BaseFeature", None) is obj:
                after.BaseFeature = before
        body.removeObject(obj)
        picks.give(before or show)
        if was_tip:
            body.Tip = before or show
    doc.removeObject(obj.Name)


def sync_threads(hole, spec, threads=None):
    """Edit Feature: the hole's Cosmetic Threads follow the new size and end (SolidWorks keeps them
    under the hole); they go when the hole is no longer a tap or Cosmetic thread is off, and come
    when it becomes one. threads: those it had before the edit. A thread that stood on Hole Options the edit took
    away stands on nothing now, and threads_of no longer finds it."""
    try:
        from . import cosmeticthread, simplefeature as sf
    except Exception:
        return
    threads = threads_of(hole) if threads is None else threads
    options = holeoptions.existing(hole)
    picked = options or hole
    try:
        sketch = hole.Profile[0] if isinstance(hole.Profile, tuple) else hole.Profile
    except Exception:
        sketch = None
    want = is_tap(spec) and spec.get("cosmetic", True) and sketch is not None
    if not want:
        for obj in reversed(threads):
            _drop(obj, picked)
        if threads and App.GuiUp and picked.ViewObject is not None:
            body = _body_of(hole)
            if body is None or body.Tip is picked:          # else a later feature is the one on the screen
                picked.ViewObject.Visibility = True
        return
    body = _body_of(hole)
    tip = body.Tip if body is not None else None
    if not threads:
        # the threads go right after the hole, as under it in SolidWorks (insert_after)
        made = add_cosmetic_threads(picked, sketch, spec)
        if body is not None and tip is not picked and tip is not None:
            for each in made:
                if each.ViewObject is not None:
                    each.ViewObject.Visibility = False
            return
        if made and App.GuiUp and picked.ViewObject is not None:
            for i, each in enumerate(made):
                if each.ViewObject is not None:
                    each.ViewObject.Visibility = i == len(made) - 1
            picked.ViewObject.Visibility = False
        return
    _name, standard, size = thread_name(spec)
    through = thread_through(spec)
    depth = _thread_depth(hole, spec)
    edges = entry_edges(picked, sketch, hole.Diameter.Value / 2.0)
    wording = _thread_wording(spec)
    for obj, edge in zip(threads, edges):
        obj.Edge = [(picked, [edge])]
        obj.Standard = standard
        if standard == "None":
            obj.Diameter = holedata.thread(_base(spec["kind"]), spec["standard"], spec["type"], spec["size"])[0]
        else:
            try:
                obj.Size = size
            except Exception as _fw_err:
                _fw_log("holespec.py:836", _fw_err)
        obj.EndCondition = "Through" if through else "Blind"
        obj.Depth = depth
        obj.SizeFor = hole.Diameter.Value
        for name, value in wording.items():
            if name in obj.PropertiesList and getattr(obj, name) != value:
                setattr(obj, name, value)
    for obj in reversed(threads[len(edges):]):
        _drop(obj, picked)
    last = threads[min(len(threads), len(edges)) - 1] if edges else picked
    extra = edges[len(threads):]
    for edge in extra:
        values = {"Standard": standard, "EndCondition": "Through" if through else "Blind", "Depth": depth}
        if standard != "None":
            values["Size"] = size
        values.update(wording)
        last = _new_simple(cosmeticthread.SPEC, sf, last, {"Edge": [(picked, [edge])]}, values) or last
        if App.GuiUp and last.ViewObject is not None and body is not None:
            last.ViewObject.Visibility = body.Tip is last
    if App.GuiUp and body is not None and last is body.Tip and last is not picked:
        # Hole Options that went with this edit put the hole on the screen; the last thread is what stands for the part
        for obj in [hole, picked] + threads[:len(edges)]:        # the others are deleted
            if obj is not last and obj.ViewObject is not None and obj.ViewObject.Visibility:
                obj.ViewObject.Visibility = False
        if not last.ViewObject.Visibility:      # the one on the screen went with its position
            last.ViewObject.Visibility = True


def _new_simple(spec, sf, after, picks, values):
    """simplefeature.make without its own transaction (it is part of the Hole Wizard's one)."""
    body = _body_of(after)
    if body is None:
        return None
    obj = holeoptions.insert_after(body, after, spec.type, spec.internal)
    sf.Feature(obj, spec)
    if App.GuiUp and Gui.ActiveDocument is not None:
        sf.View(obj.ViewObject)
    obj.Label = naming.next_label(after.Document, spec.label)
    for name, value in list(picks.items()) + list(values.items()):
        setattr(obj, name, value)
    after.Document.recompute()
    return obj


def make_on_points(body, points, spec):
    """SolidWorks' 3D Sketch positions: a hole at each (object, "FaceN", point), drilled along the
    face's normal there, on its own datum plane and point sketch. Returns the holes."""
    try:
        return _create_batch(body, points, spec)
    except Exception as error:
        App.Console.PrintError("Hole Wizard 3D Sketch: %s\n" % error)
        return []


def _check_cutters(base, hole, verify_single=False):
    """Reject a pattern where only some drill solids reach material."""
    cutters = hole.AddSubShape.Solids
    if not cutters:
        raise ValueError("The hole did not produce a cutting shape.")
    if len(cutters) == 1 and not verify_single:
        return
    stock = base.Shape
    # AddSubShape is local to the hole. Move the transient shape wrapper
    # into the same frame before testing a translated or rotated base.
    if not hole.Placement.isIdentity():
        stock = stock.copy(False, False)
        stock.Placement = hole.Placement.inverse().multiply(stock.Placement)
    bounds = stock.BoundBox
    for cutter in cutters:
        box = cutter.BoundBox
        if box.intersect(bounds):
            # A witness in both interiors proves a cut. Use exact overlap
            # for a side breakout, existing pocket or off-axis drill.
            p = App.Vector(*((max(getattr(box, axis+"Min"), getattr(bounds, axis+"Min")) +
                              min(getattr(box, axis+"Max"), getattr(bounds, axis+"Max"))) * .5
                             for axis in "XYZ"))
            if cutter.isInside(p, 1e-7, False) and stock.isInside(p, 1e-7, False):
                continue
            if cutter.common(stock).Volume > 0:
                continue
        raise ValueError("One or more hole positions miss the part. Move or skip those positions.")


def _possible_tangency(base, hole):
    """Cheap candidate filter before the expensive kernel intersection check."""
    import math
    import Part
    if hasattr(hole, "SlotLength"):
        return False
    if hasattr(hole, "Positions"):
        points, axis, _ = holeslot.sketch_points(hole.Positions, hole)
        head = float(hole.HeadDiameter) if str(hole.HoleType) != "Simple" else 0.
    else:
        points, axis = holeoptions._points(hole)
        head = float(hole.HoleCutDiameter) if str(hole.HoleCutType) != "None" else 0.
    diameter = float(hole.Diameter)
    if diameter <= 0 or not points:
        return False
    sizes = (diameter, head) if head > diameter else (diameter,)
    tol = 1e-6
    if len(points) > 1:
        # All centers are coplanar. Compare neighboring cells only.
        side = max(sizes) + tol
        rotate = App.Rotation(axis, App.Vector(0, 0, 1))
        cells = {}
        for point in points:
            p = rotate.multVec(point)
            i, j = math.floor(p.x / side), math.floor(p.y / side)
            for u in (i-1, i, i+1):
                for v in (j-1, j, j+1):
                    for q in cells.get((u, v), ()):
                        distance = (p-q).Length
                        if any(abs(distance-size) <= tol for size in sizes):
                            return True
            cells.setdefault((i,j), []).append(p)
    stock = base.Shape
    # Avoid walking a large imported model on each preview. For those
    # models use its overall side limits as a conservative first pass.
    if stock.countElement("Face") > 64:
        box = stock.BoundBox
        for dim in "XYZ":
            if abs(getattr(axis, dim.lower())) < 1e-8:
                for bound in (getattr(box, dim+"Min"), getattr(box, dim+"Max")):
                    for point in points:
                        dist = abs(getattr(point, dim.lower()) - bound)
                        if any(abs(dist-size*.5) <= tol for size in sizes):
                            return True
        return False
    for face in stock.Faces:
        surface = face.Surface
        if isinstance(surface, Part.Plane) and abs(surface.Axis.dot(axis)) < 1e-8:
            n = surface.Axis
            offset = surface.Position.dot(n)
            for point in points:
                dist = abs(point.dot(n)-offset)
                if any(abs(dist-size*.5) <= tol for size in sizes):
                    return True
        elif isinstance(surface, Part.Cylinder) and abs(surface.Axis.dot(axis)) > 1.-1e-9:
            origin, radius = surface.Center, surface.Radius
            for point in points:
                dist = (point-origin).cross(axis).Length
                if any(abs(dist-(radius+size*.5)) <= tol or
                       abs(dist-abs(radius-size*.5)) <= tol for size in sizes):
                    return True
    return False


def _cut_part(hole):
    """The part with the hole in it. On a round face Hole Options makes the hole anew, also where FreeCAD's own cut left
    it out."""
    options = holeoptions.existing(hole)
    if options is not None and getattr(options, "Mouth", False) and options.isValid() and not options.Shape.isNull():
        return options.Shape
    return hole.Shape


def cuts(hole):
    """True when the hole took material away. FreeCAD's volume of a part can be some percent off where a hole opens on a
    round face, more than the hole itself: when it does not get smaller, the material in the drill's way decides."""
    base = hole.BaseFeature
    if base is None or hole.Shape.isNull():
        return False
    part = _cut_part(hole)
    if part.Volume < base.Shape.Volume:
        return True
    drill = hole.AddSubShape.copy(False, False)
    drill.Placement = hole.Placement.multiply(drill.Placement)
    way = base.Shape.common(drill)
    return way.Volume > 1e-9 and way.common(part).Volume < way.Volume / 2.0


def _faults(shape):
    """The kinds of fault FreeCAD's full check finds in a shape."""
    try:
        shape.check(True)
    except Exception as error:
        return {line.strip() for line in str(error).splitlines() if line.strip()} or {"fault"}
    return set()


AS_BEFORE = "as_before"         # an assembly's hole of 0.6.0 or before keeps its head and depth (asmfeature._measure_hole)


def head_floor(hole, spec):
    """How deep the head goes: a counterbore's floor, or where a countersink's cone meets the hole."""
    if str(hole.HoleCutType) in ("None", ""):
        return 0.0
    import math
    depth, angle = hole.HoleCutDepth.Value, hole.HoleCutCountersinkAngle.Value
    if spec["kind"] == "Countersink" and 0 < angle < 180:     # HoleCutDepth goes to the tip of the whole cone
        depth -= hole.Diameter.Value / 2 / math.tan(math.radians(angle / 2))
    return max(depth, 0.0)


def _check_depth(hole, spec):
    """A blind depth that ends inside the head, or is all drill point, was made deeper without a word."""
    from . import holetipdepth
    if spec.get("end") != "Blind" or spec["kind"] not in KINDS:
        return
    to_tip = holetipdepth.wants_tip(spec) and str(hole.DrillPoint) == "Angled"
    least = head_floor(hole, spec) + (holetipdepth.tip_length(hole) if to_tip else 0.0)
    if least > 0 and float(spec.get("depth") or 10.0) <= least + 1e-6:
        head = str(hole.HoleCutType) not in ("None", "")
        raise ValueError("The hole ends inside its %s. Enter a depth of more than %s." % (
            "head" if head else "drill point", App.Units.Quantity(least, App.Units.Length).UserString))


def _check_material(hole):
    base = hole.BaseFeature
    volume = base.Shape.Volume if base is not None else 0.
    part = _cut_part(hole)
    removed = volume - part.Volume
    if removed <= 0 and not cuts(hole):
        raise ValueError("The hole missed the part. Check the position, direction and depth.")
    # A transformed uncut plate can lose a few floating-point units of
    # volume. Check the actual overlap before accepting such a small cut.
    _check_cutters(base, hole, verify_single=removed <= volume * 1e-12)
    if _possible_tangency(base, hole):
        faults = _faults(part)
        # an imported part can have faults of its own: those are not from the hole
        if faults and faults - _faults(base.Shape):
            raise ValueError("Check for zero wall thickness. Move the hole or change its diameter.")


def _checked_cut(sketch, spec):
    hole = make(sketch, spec, in_transaction=True)
    if hole is None:
        raise ValueError("Select a sketch in the active body.")
    if spec["kind"] in SLOT_KINDS:
        _require_solid(hole)
    if spec["kind"] in KINDS + SLOT_KINDS:
        _check_depth(hole, spec)
        _check_material(hole)
    return hole


def _plane(obj):
    if not hasattr(obj, "getGlobalPlacementOf"):
        return obj.getGlobalPlacement()
    owner, path = obj, ""
    while True:
        parent = owner.getParentGeoFeatureGroup()
        if parent is None:
            return obj.getGlobalPlacementOf(obj, owner, path)
        path = owner.Name + "." + path
        owner = parent


def _rough(shape):
    """The worst edge tolerance of shape, 0 when it is as fine as it should be. FreeCAD now and then cuts an uneven edge
    where a hole opens on a round face, about one countersink in ten on a shaft: the part's volume then reads some
    percent wrong, and an export carries the edge along."""
    import Part
    worst = shape.getTolerance(1, Part.Edge)
    return worst if worst > 1e-4 else 0.0


def _even_edges(body, plane, normal, before):
    """Move the plane of the hole just made a hundred-thousandth of a millimetre when its edge came out uneven."""
    limit, home, offset = before * 1.01, plane.Placement, plane.AttachmentOffset

    def rough():
        return _rough(body.Tip.Shape) if body.Tip.isValid() and not body.Tip.Shape.isNull() else float("inf")
    tried = [(rough(), 0.0)]

    def move(lift):
        if plane.MapMode == "Deactivated":
            plane.Placement = App.Placement(home.Base + normal * lift, home.Rotation)
        else:
            plane.AttachmentOffset = offset.multiply(App.Placement(App.Vector(0, 0, lift), App.Rotation()))
        body.Document.recompute()

    for lift in (1e-5, -1e-5, 1e-4):
        if tried[-1][0] <= limit:
            return
        move(lift)
        tried.append((rough(), lift))
    if tried[-1][0] > limit:
        move(min(tried)[1])


ANCHOR = "HoleAnchor"


def _first_with_face(body, obj, point, normal):
    """(feature, "FaceN") for the face at point: of the earliest feature that has it. The face of a later feature is
    known to FreeCAD by its number only, and the number goes to another face when the part changes."""
    import Part
    found, at = None, Part.Vertex(point)
    feature = body.Tip if obj is body else obj
    while feature is not None and feature in body.Group and not feature.Shape.isNull():
        name = None
        for i, face in enumerate(feature.Shape.Faces, 1):
            box = face.BoundBox
            box.enlarge(box.DiagonalLength * 0.1 + 1e-3)        # it is that of the drawn triangles
            if box.isInside(point) and face.distToShape(at)[0] < 1e-6 \
                    and abs(face.normalAt(*face.Surface.parameter(point)).dot(normal)) > 1.0 - 1e-9:
                name = "Face%d" % i
                break
        if name is None:
            break
        found = (feature, name)
        feature = getattr(feature, "BaseFeature", None)
    return found


def _hole_plane(body, obj, place):
    """The plane of a hole at a clicked point. It stands on the clicked face, at the point of it nearest to a hidden
    anchor point, so the hole goes along when the part gets thicker, as a point of SolidWorks' 3D Sketch on a face
    does. A plane left where it was had the hole closed in under the new face."""
    doc = body.Document
    on = None
    try:
        on = _first_with_face(body, obj, place.Base, place.Rotation.multVec(App.Vector(0, 0, 1)))
    except Exception as _fw_err:
        _fw_log("holespec.py:hole plane face", _fw_err)
    if on is not None:
        anchor = body.newObject("PartDesign::Point", ANCHOR)
        anchor.Label = naming.next_label(doc, "Hole Anchor")
        anchor.MapMode = "Deactivated"
        anchor.Placement = App.Placement(place.Base, App.Rotation())
        if App.GuiUp and anchor.ViewObject is not None:
            anchor.ViewObject.Visibility = False
            anchor.ViewObject.ShowInTree = False
    plane = body.newObject("PartDesign::Plane", "HolePlane")
    plane.Label = naming.next_label(doc, "Hole Plane")
    if on is not None:
        plane.AttachmentSupport = [on, (anchor, "")]
        plane.MapMode = "TangentPlane"
        doc.recompute()
        if plane.isValid():
            plane.AttachmentOffset = plane.Placement.inverse().multiply(place)
            doc.recompute()
            if plane.isValid() and plane.Placement.isSame(place, 1e-7):
                return plane
        plane.AttachmentSupport = None
        doc.removeObject(anchor.Name)
    plane.MapMode = "Deactivated"
    plane.Placement = place
    return plane


def _create_batch(body, points, spec):
    import Part
    doc = body.Document
    if not points:
        return []
    if not contextpick.in_front(doc) or doc.HasPendingTransaction:
        raise ValueError("Finish the current edit before creating the holes.")
    holes = []
    # Selection points are in world coordinates, datum planes in body coordinates.
    to_body = _plane(body).inverse()
    before = {o.Name for o in body.Group}
    doc.openTransaction("Hole Wizard")
    owner = HoleSpecPanel._transaction_id(doc)
    try:
        # Each cut can renumber the Body faces. Resolve every selected
        # axis against the same uncut shape, regardless of pick order.
        axes = []
        for obj, sub, point in points:
            if obj.Document != doc or doc.getObject(obj.Name) is not obj:
                raise ValueError("Reselect the face on the current part.")
            face = obj.Shape.getElement(sub)
            # Shape already includes the selected object's own placement.
            to_face = obj.Placement.multiply(_plane(obj).inverse())
            u, v = face.Surface.parameter(to_face.multVec(point))
            rotation = to_body.Rotation.multiply(to_face.Rotation.inverted())
            normal = rotation.multVec(face.normalAt(u, v)).normalize()
            # A click is on the display mesh, a hair off a round face: start on the face itself.
            point = to_body.multVec(to_face.inverse().multVec(face.Surface.value(u, v)))
            probe = body.Placement.multVec(point + normal * 0.05)
            if body.Shape.isInside(probe, 1e-6, True):
                normal = normal * -1           # the normal points out of the material
            axes.append((obj, point, normal))

        for start, point, normal in axes:
            plane = _hole_plane(body, start, App.Placement(point, App.Rotation(App.Vector(0, 0, 1), normal)))
            sketch = body.newObject("Sketcher::SketchObject", "HoleSketch")
            sketch.Label = naming.next_label(doc, "Hole Sketch")
            sketch.AttachmentSupport = [(plane, "")]
            sketch.MapMode = "FlatFace"
            sketch.addGeometry(Part.Point(App.Vector(0, 0, 0)))
            doc.recompute()
            if App.GuiUp and plane.ViewObject is not None:
                plane.ViewObject.Visibility = False
            rough = _rough(body.Tip.Shape)
            holes.append(_checked_cut(sketch, spec))
            _even_edges(body, plane, normal, rough)
        if len(holes) > 1:
            from . import holegroup
            members = [o for o in body.Group if o.Name not in before]
            group = holegroup.make(body, holes, members)
            if group is None or not group.isValid():
                raise ValueError("Could not group the selected hole positions.")
        if not owner or HoleSpecPanel._transaction_id(doc) != owner:
            raise ValueError("The edit changed. Check the feature before trying again.")
        doc.commitTransaction()
    except Exception:
        if owner and HoleSpecPanel._transaction_id(doc) == owner:
            doc.abortTransaction()
            doc.recompute()
        raise
    return holes


def sketch_positions(sketch):
    """SolidWorks 2024's Existing 2D Sketch: the sketch's points, the end points of its lines, arcs
    and splines and the centres of its circles (construction ones too), each once, in the sketch's
    own coordinates, in the sketch's order."""
    import math
    from .holewizard import _Nearby
    geometry = sketch.Geometry
    # _Nearby uses strict <. Keep the inclusive duplicate radius here.
    used = _Nearby((), math.nextafter(1e-6, math.inf), 2 * len(geometry))
    out = []

    def add(p):
        p = App.Vector(p.x, p.y, 0)
        if not used.contains(p):
            used.add(p)
            out.append(p)

    for geo in geometry:
        name = type(geo).__name__
        try:
            if name == "Point":
                add(App.Vector(geo.X, geo.Y, geo.Z))
            elif name in ("Circle", "Ellipse"):
                add(geo.Center)
            elif hasattr(geo, "StartPoint"):
                add(geo.StartPoint)
                add(geo.EndPoint)
        except Exception as _fw_err:
            _fw_log("holespec.py:954", _fw_err)
            continue
    return out


def make_from_existing(source, spec, skip=()):
    """The holes at an existing 2D sketch's positions (sketch_positions), leaving out the instance
    numbers in skip (Instances to Skip, counted from 0). The points go on a Hole Sketch on the same
    plane, the source sketch is kept and hidden. Returns the hole."""
    body = _body_of(source)
    if body is None:
        return None
    doc = source.Document
    skipped = set(skip)
    points = [p for i, p in enumerate(sketch_positions(source)) if i not in skipped]
    if not points:
        return None
    try:
        return _create_cut(source, spec, points)
    except Exception as error:
        App.Console.PrintError("Hole Wizard Existing 2D Sketch: %s\n" % error)
        return None


def _create_cut(sketch, spec, points=None):
    doc = sketch.Document
    if doc.HasPendingTransaction:
        raise ValueError("Finish the current edit before creating the hole.")
    doc.openTransaction("Hole Wizard")
    owner = HoleSpecPanel._transaction_id(doc)
    try:
        if points is not None:
            sketch = _copy_positions(sketch, points)
        hole = _checked_cut(sketch, spec)
        if not owner or HoleSpecPanel._transaction_id(doc) != owner:
            raise ValueError("The edit changed. Check the feature before trying again.")
        doc.commitTransaction()
    except Exception as error:
        if owner and HoleSpecPanel._transaction_id(doc) == owner:
            doc.abortTransaction()
            doc.recompute()
        raise
    return hole


def _copy_positions(source, points):
    import Part
    doc = source.Document
    body = _body_of(source)
    sketch = body.newObject("Sketcher::SketchObject", "HoleSketch")
    sketch.Label = naming.next_label(doc, "Hole Sketch")
    for prop in ("AttachmentSupport", "MapMode", "MapReversed", "AttachmentOffset"):
        try:
            setattr(sketch, prop, getattr(source, prop))
        except Exception as _fw_err:
            _fw_log("holespec.py:969", _fw_err)
    if source.MapMode == "Deactivated" or not source.AttachmentSupport:
        sketch.Placement = source.Placement
    sketch.addGeometry([Part.Point(p) for p in points])
    doc.recompute()
    if App.GuiUp and source.ViewObject is not None:
        source.ViewObject.Visibility = False
    return sketch


def instances(hole, depth=None, depths=()):
    """How many holes the part has from a hole feature: one at each of its positions (depths: only at those of this depth),
    with the copies by patterns and mirrors."""
    from . import drawannot
    try:        # slots and Legacy Holes: their Positions sketch
        spots = (holeslot.sketch_points(hole.Positions, hole) if hasattr(hole, "Positions") else holeends._points(hole))[0]
    except Exception:
        spots = []
    if depths:
        spots = [p for p, d in zip(spots, depths) if abs(d - depth) < 1e-4]
    return drawannot.hole_count(hole, spots)


def _length_text(value, factor, digits):
    from . import pmlength
    return pmlength._shown(float(value) / factor, digits, converted=factor != 1.)


def own_depths(hole):
    """The depth of the hole at each position when the end condition gives them different ones, else []."""
    try:
        end = getattr(hole, "HoleEnd", "")
        if end:
            options = holeoptions.existing(hole)
            if options is None or not getattr(options, "OwnEnds", False):
                return []
            rows, _way = holeends.position_depths(hole, end, hole.HoleEndTarget, float(hole.HoleEndOffset),
                                                  bool(hole.HoleEndReverse))
        elif getattr(hole, "WizardEnd", "") and not hole.ThroughAll:
            points, normal = holeends._points(hole)
            rows, _way = holeends.custom_depths(hole, points, normal, hole.Depth.Value)
        else:
            return []
        depths = [hole.Depth.Value if d is None else d for _p, d in rows]
        return depths if len({round(d, 4) for d in depths}) > 1 or (depths and not end) else []
    except Exception as _fw_err:
        _fw_log("holespec.py:own-depths", _fw_err)
        return []


def position_at(hole, at, way):
    """The number of the position on the line through at along way, in the hole's body's coordinates."""
    try:
        points = holeends._points(hole)[0]
        aside = []
        for i, p in enumerate(points):
            gap = p - at
            aside.append(((gap - way * gap.dot(way)).Length, i))
        return min(aside)[1] if aside else 0
    except Exception as _fw_err:
        _fw_log("holespec.py:position-at", _fw_err)
        return 0


def _depth_and_count(hole, at):
    """(depth or None for the hole's own, number of holes as deep) for the callout of position number at."""
    depths = own_depths(hole)
    if not depths:
        return None, instances(hole)
    depth = depths[at if 0 <= at < len(depths) else 0]
    return depth, instances(hole, depth, depths)


def callout_lines(hole, *, factor=1., digits=2, at=0):
    """The Hole Callout of a Hole Wizard hole, from its HoleWizardSpec: "4X ⌀6.60 THRU ALL" and
    "⌴ ⌀11.00 ↧ 6.40" for a counterbore, the tap drill and thread for a tap. None for other holes.
    at: the number of the position called out; where each position has its own depth, "nX" counts those as deep."""
    spec = stored(hole)
    if not spec:
        return None
    if spec.get("kind") == LEGACY:
        return legacy_callout(hole, factor=factor, digits=digits, at=at)  # hwfix-01: SolidWorks calls a Legacy Hole out too
    kind = _base(spec["kind"])
    try:
        d = data_dims(spec) if is_data(spec) or is_tap(spec) else {}
    except Exception:
        d = {}
    def value(prop, fallback=0.0):
        try:
            return getattr(hole, prop).Value
        except Exception:
            return fallback
    if hasattr(hole, "Diameter"):
        d["hole"] = value("Diameter")
        if kind in ("Counterbore", "Countersink"):
            # a Hole has HoleCut*, a counterbore/countersink slot Head* (its callout read 0.00 before)
            d["head_d"] = value("HoleCutDiameter", value("HeadDiameter", d.get("head_d", 0.0)))
            d["head_depth"] = value("HoleCutDepth", value("HeadDepth", d.get("head_depth", 0.0)))
            d["head_angle"] = value("HoleCutCountersinkAngle", value("HeadAngle", d.get("head_angle", 90.0)))
        if is_tap(spec) and not (d.get("tap_drill") and (spec["kind"] == "Tapered Tap" or thread_removed(spec))):
            d["tap_drill"] = d["hole"]      # hwfix-01: a tapered pipe tap keeps the table's drill (1/4 NPT: 7/16 in)
    d.setdefault("head_d", 0.0)
    d.setdefault("head_depth", 0.0)
    d.setdefault("head_angle", 90.0)
    if is_tap(spec):
        d["name"] = thread_name(spec)[0]
    through = spec.get("end") == "Through All"
    own, count = _depth_and_count(hole, at)
    depth = value("Depth", float(spec.get("depth") or 0)) if own is None else own
    tdepth = value("ThreadDepth", float(spec.get("tdepth") or 0)) if is_tap(spec) else 0.0
    lines = holedata.callout(kind, spec["standard"],
                             spec["type"], spec["size"], d, through, depth, tdepth,
                             thread_through=thread_through(spec),
                             length=lambda mm: _length_text(mm, factor, digits))
    cls = thread_class(spec)
    if is_tap(spec) and cls and len(lines) > 1 and " - 2B" in lines[1]:
        lines[1] = lines[1].replace(" - 2B", " - " + cls)
    tols = spec.get("tolerances") or {}
    if tols:
        lines = _apply_tolerances(lines, spec, d, depth, tols, factor, digits)
    lines += option_lines(hole, spec, factor, digits)       # hwfix-01: the near / under head / far side countersinks
    if count > 1:
        lines[0] = "%dX %s" % (count, lines[0])
    return lines


# hwfix-01: the Options countersinks in the callout, one line each, after the hole's own lines
OPTION_SIDES = (("near", "NEAR SIDE"), ("under", "UNDER HEAD"), ("far", "FAR SIDE"))


def option_lines(hole, spec, factor=1., digits=2):
    out = []
    try:
        if holeoptions.existing(hole) is None:
            return out
    except Exception:
        return out
    for key, words in OPTION_SIDES:
        dia = float(spec.get(key + "_dia") or 0.0)
        if spec.get(key) and dia > 0:
            out.append("⌵ ⌀%s X %g°, %s" % (_length_text(dia, factor, digits),
                                               float(spec.get(key + "_angle") or 90.0), words))
    return out


def legacy_callout(hole, *, factor=1., digits=2, at=0):
    """A Legacy Hole's callout from its own sizes (they follow its edits)."""
    def value(prop, fallback=0.0):
        try:
            v = getattr(hole, prop)
            return v.Value if hasattr(v, "Value") else float(v)
        except Exception:
            return fallback
    kind = getattr(hole, "HoleType", "Simple")
    through = bool(getattr(hole, "ThroughAll", False))
    tols = (stored(hole) or {}).get("tolerances") or {}

    def length(prop, name=""):
        return tolerance_text(value(prop), tols.get(name), factor=factor, places=digits)

    own, count = _depth_and_count(hole, at)
    deep = length("Depth", "Hole Depth") if own is None else \
        tolerance_text(own, tols.get("Hole Depth"), factor=factor, places=digits)
    tail = " THRU ALL" if through else " ↧ " + deep
    lines = ["⌀" + length("Diameter", "Thru Hole Diameter" if through else "Hole Diameter") + tail]
    if kind == "Tapered":
        lines[0] += ", %g° TAPER" % value("TaperAngle", 5.0)
    if kind in ("Counterbored", "Counterdrilled"):
        lines.append("⌴ ⌀%s ↧ %s" % (length("HeadDiameter"), length("HeadDepth")))
    if kind == "Countersunk":
        lines.append("⌵ ⌀%s X %g°" % (length("HeadDiameter"), value("HeadAngle", 90.0)))
    if kind == "Counterdrilled":
        lines.append("⌵ X %g°" % value("HeadAngle", 90.0))
    if count > 1:
        lines[0] = "%dX %s" % (count, lines[0])
    return lines


# SolidWorks' Tolerance/Precision group: per callout value, a tolerance type and a unit precision
TOL_TYPES = ("None", "Basic", "Bilateral", "Limit", "Symmetric", "MIN", "MAX")
PRECISIONS = (".12 (Document)", ".1", ".12", ".123", ".1234")


def callout_values(spec):
    """The values of the hole's callout that take a tolerance, as SolidWorks lists them."""
    kind = _base(spec.get("kind", "Hole")) if spec.get("kind") != LEGACY else "Hole"
    through = spec.get("end") == "Through All"
    try:
        tap = is_tap(spec)
    except Exception:
        tap = False
    out = ["Tap Drill Diameter" if tap else ("Thru Hole Diameter" if through else "Hole Diameter")]
    if not through:
        out.append("Hole Depth")
    if kind == "Counterbore":
        out += ["Counterbore Diameter", "Counterbore Depth"]
    elif kind == "Countersink":
        out += ["Countersink Diameter", "Countersink Angle"]
    return out


def tolerance_text(number, tol, angle=False, *, factor=1., places=2):
    """number with its tolerance as the callout shows it: 6.60 +0.10/-0.05, 6.60 ±0.05, 6.70/6.55..."""
    tol = tol or {}
    precision = tol.get("precision") or PRECISIONS[0]
    document = precision == PRECISIONS[0]
    digits = places if document else len(precision.split()[0]) - 1
    unit = "°" if angle else ""
    if angle and document:
        f = lambda x: "%g" % x
    else:
        f = lambda x: _length_text(x, 1. if angle else factor, digits)
    plus, minus = float(tol.get("plus") or 0.0), float(tol.get("minus") or 0.0)
    kind = tol.get("type") or "None"
    text = f(number) + unit
    if kind == "Basic":
        return "[%s]" % text
    if kind == "Bilateral":
        return "%s +%s/-%s" % (text, f(plus), f(minus))
    if kind == "Symmetric":
        return "%s ±%s" % (text, f(plus))
    if kind == "Limit":
        return "%s/%s" % (f(number + plus) + unit, f(number - minus) + unit)
    if kind in ("MIN", "MAX"):
        return "%s %s" % (text, kind)
    return text


def _apply_tolerances(lines, spec, d, depth, tols, factor=1., digits=2):
    """The callout lines with each toleranced value's number replaced by its tolerance text."""
    first = "tap_drill" if "tap_drill" in d and is_tap(spec) else "hole"
    where = {"Hole Diameter": (0, "⌀", d.get(first), False), "Thru Hole Diameter": (0, "⌀", d.get(first), False),
             "Tap Drill Diameter": (0, "⌀", d.get(first), False), "Hole Depth": (0, "↧ ", depth, False),
             "Counterbore Diameter": (1, "⌀", d.get("head_d"), False),
             "Counterbore Depth": (1, "↧ ", d.get("head_depth"), False),
             "Countersink Diameter": (1, "⌀", d.get("head_d"), False),
             "Countersink Angle": (1, "X ", d.get("head_angle"), True)}
    lines = list(lines)
    for name in callout_values(spec):
        tol = tols.get(name)
        if not tol or ((tol.get("type") or "None") == "None" and (tol.get("precision") or PRECISIONS[0]) == PRECISIONS[0]):
            continue
        i, mark, number, angle = where[name]
        if number is None or i >= len(lines):
            continue
        old = mark + ("%g°" % number if angle else _length_text(number, factor, digits))
        if old in lines[i]:
            lines[i] = lines[i].replace(old, mark + tolerance_text(number, tol, angle, factor=factor, places=digits), 1)
    return lines


def callout_text(hole, *, factor=1., digits=2, at=0):
    lines = callout_lines(hole, factor=factor, digits=digits, at=at)
    return "\n".join(lines) if lines else None


# ------------------------------------------------------------------ icons
def _kind_icon(kind):
    """Cross-section of each hole type: grey part, white hole (drawn, no art copied)."""
    from . import hidpi as _hidpi   # hidpi-1119: drawn at the screen's scale
    pix = _hidpi.canvas(32, 32)
    pix.fill(QtCore.Qt.transparent)
    p = QtGui.QPainter(pix)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    p.setPen(QtGui.QPen(QtGui.QColor("#404040"), 1))
    p.setBrush(QtGui.QColor("#9aa4ad"))
    p.drawRect(2, 6, 28, 22)
    hole = QtGui.QPolygonF()
    pts = {
        "Counterbore": [(8, 6), (24, 6), (24, 13), (20, 13), (20, 24), (16, 27), (12, 24), (12, 13), (8, 13)],
        "Countersink": [(7, 6), (25, 6), (20, 12), (20, 24), (16, 27), (12, 24), (12, 12)],
        "Hole": [(12, 6), (20, 6), (20, 24), (16, 27), (12, 24)],
        "Straight Tap": [(11, 6), (21, 6), (21, 24), (16, 27), (11, 24)],
        "Tapered Tap": [(10, 6), (22, 6), (19, 24), (16, 27), (13, 24)],
        "Legacy Hole": [(12, 6), (20, 6), (20, 28), (12, 28)],
        "Counterbore Slot": [(4, 6), (28, 6), (28, 13), (24, 13), (24, 28), (8, 28), (8, 13), (4, 13)],
        "Countersink Slot": [(4, 6), (28, 6), (24, 12), (24, 28), (8, 28), (8, 12)],
        "Slot": [(6, 6), (26, 6), (26, 28), (6, 28)],
    }[kind]
    for x, y in pts:
        hole.append(QtCore.QPointF(x, y))
    p.setBrush(QtGui.QColor("#ffffff"))
    p.drawPolygon(hole)
    if kind in ("Straight Tap", "Tapered Tap"):
        p.setPen(QtGui.QPen(QtGui.QColor("#1a5fb4"), 1))
        for i, y in enumerate(range(8, 23, 3)):
            inset = (y - 6) * 3 / 18 if kind == "Tapered Tap" else 0
            p.drawLine(QtCore.QPointF(10 + inset, y), QtCore.QPointF(12 + inset, y + 1.5))
            p.drawLine(QtCore.QPointF(22 - inset, y), QtCore.QPointF(20 - inset, y + 1.5))
    p.end()
    return QtGui.QIcon(pix)


def _sizing_picture(mark, dark):
    """Small section views for the custom dimensions. Coordinates in logical pixels."""
    from . import hidpi
    pix = hidpi.canvas(24, 22)
    pix.fill(QtCore.Qt.transparent)
    p = QtGui.QPainter(pix)
    try:
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        def polygon(points):
            p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(x, y) for x, y in points]))

        # The through drill is narrow, with a wider step or cone above.
        if mark == "depth":
            wall = [(2, 3), (6, 3), (6, 14), (11, 14), (11, 20), (2, 20)]
        elif mark in ("cone", "angle"):
            wall = [(1, 4), (3, 4), (8, 12), (8, 20), (1, 20)]
        elif mark == "seat":
            wall = [(1, 5), (4, 5), (4, 13), (8, 13), (8, 20), (1, 20)]
        else:
            wall = [(1, 3), (6, 3), (6, 20), (1, 20)]
        p.setPen(QtGui.QPen(QtGui.QColor("#d2dfeb" if dark else "#454f5b"), 1))
        p.setBrush(QtGui.QColor("#718393" if dark else "#b4bec8"))
        polygon(wall)
        if mark != "depth":
            polygon([(24 - x, y) for x, y in wall])

        ink = QtGui.QColor("#a8dfff" if dark else "#174f80")
        p.setPen(QtGui.QPen(ink, 1.35))
        p.setBrush(ink)
        if mark == "depth":
            p.drawLine(9, 3, 22, 3)
            p.drawLine(13, 14, 22, 14)
            p.drawLine(17, 4, 17, 13)
            polygon([(15, 6), (17, 3.5), (19, 6)])
            polygon([(15, 11), (17, 13.5), (19, 11)])
        elif mark == "angle":
            p.drawArc(QtCore.QRectF(4, 4, 16, 16), 38 * 16, 104 * 16)
            p.drawLine(6, 7, 12, 17)
            p.drawLine(18, 7, 12, 17)
        else:
            x, y = {"through": (6, 11), "seat": (4, 8), "cone": (4, 5)}[mark]
            p.drawLine(x + 1, y, 23 - x, y)
            for tip, step in ((x + 1, 3), (23 - x, -3)):
                polygon([(tip, y), (tip + step, y - 2), (tip + step, y + 2)])
    finally:
        p.end()
    return pix


def _sizing_label(label, field, name, mark):
    from . import icons
    key = (mark, icons._dark())
    if getattr(label, "_sizing_key", None) != key:
        label.setPixmap(_sizing_picture(*key))
        label.setBuddy(field)
        label.setAlignment(QtCore.Qt.AlignCenter)
        label.setToolTip(name)
        label.setAccessibleName(name)
        field.setAccessibleName(name)
        label._sizing_key = key


def _favorite_icon(key):
    """Small drawn pictures for the Favorite buttons."""
    from . import hidpi as _hidpi   # hidpi-1119: drawn at the screen's scale
    pix = _hidpi.canvas(18, 18)
    pix.fill(QtCore.Qt.transparent)
    p = QtGui.QPainter(pix)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    star = QtGui.QPolygonF([QtCore.QPointF(9, 1), QtCore.QPointF(11, 7), QtCore.QPointF(17, 7), QtCore.QPointF(12, 11),
                            QtCore.QPointF(14, 17), QtCore.QPointF(9, 13), QtCore.QPointF(4, 17), QtCore.QPointF(6, 11),
                            QtCore.QPointF(1, 7), QtCore.QPointF(7, 7)])
    p.setPen(QtGui.QPen(QtGui.QColor("#7a5c00"), 1))
    p.setBrush(QtGui.QColor("#f5c400"))
    p.drawPolygon(star)
    mark = {"Defaults": None, "Add": "+", "Delete": "x", "Save": "v", "Load": "^"}[key]
    if key == "Defaults":
        p.setPen(QtGui.QPen(QtGui.QColor("#c00000"), 2))
        p.drawLine(2, 16, 16, 2)
    elif mark:
        p.setPen(QtGui.QPen(QtGui.QColor("#1a5fb4"), 2))
        font = p.font()
        font.setBold(True)
        font.setPixelSize(11)
        p.setFont(font)
        p.drawText(QtCore.QRectF(8, 7, 10, 11), QtCore.Qt.AlignCenter, mark)
    p.end()
    return QtGui.QIcon(pix)


# ------------------------------------------------------------------ the panel
def _fw_retyped(spin):
    """True when the field's text is not what its value shows: a number typed and not taken yet.
    An untouched field is left alone (taking its rounded text again moved linked values: Flex's
    Radius 26.74 turned a typed Angle back to 89.99)."""
    try:
        return spin.text() != spin.prefix() + spin.textFromValue(spin.value()) + spin.suffix()
    except Exception:
        return True


def _length(parent, name):
    box = QtWidgets.QDoubleSpinBox(parent)
    box.setObjectName(name)
    # Type a caliper unit directly, including on depth and offset rows.
    box.setProperty("fw_typed_length", True)
    box.setRange(0.0, 1e6)
    # Qt rounds setValue to the storage precision. _changed reads every
    # size back, so rounding a 3/8 in depth to 9.53 mm here would change
    # the cut even when the user only edits the diameter. pmlength owns
    # the displayed precision independently of this value.
    box.setDecimals(10)
    box.setSuffix(" mm")
    box.setKeyboardTracking(False)
    return box


def section_picture(ltype, values, w=220, h=150, labels=None, end="Blind"):
    """The Legacy Hole's section drawn with its sizes written on it, as SolidWorks shows it."""
    from PySide import QtGui
    pix = QtGui.QPixmap(w, h)
    pix.fill(QtGui.QColor(255, 255, 255))
    p = QtGui.QPainter(pix)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    cx, top, bottom = w // 2, 20, h - 20
    r = 18
    head_r, head_d = 30, 30
    through = end == "Through All"
    point = end == "Blind" and ltype != "Tapered"
    wall_end = bottom + 15 if through else bottom - 12
    shoulder = {"Counterbored": head_d, "Counterdrilled": head_d + 8,
                "Countersunk": head_r - r}.get(ltype, 0)
    hatch = QtGui.QBrush(QtGui.QColor(150, 150, 150), QtCore.Qt.BDiagPattern)
    pen = QtGui.QPen(QtGui.QColor(40, 40, 40), 1.5)
    p.setPen(pen)
    # the hole's outline (right half mirrored): body hatched on both sides
    def side(sign):
        pts = [QtCore.QPointF(cx + sign * 100, top)]
        if ltype in ("Counterbored", "Counterdrilled"):
            pts += [QtCore.QPointF(cx + sign * head_r, top), QtCore.QPointF(cx + sign * head_r, top + head_d),
                    QtCore.QPointF(cx + sign * r, top + head_d + (8 if ltype == "Counterdrilled" else 0))]
        elif ltype == "Countersunk":
            pts += [QtCore.QPointF(cx + sign * head_r, top), QtCore.QPointF(cx + sign * r, top + head_r - r)]
        else:
            pts += [QtCore.QPointF(cx + sign * r, top)]
        tip = r - (8 if ltype == "Tapered" else 0)
        pts.append(QtCore.QPointF(cx + sign * tip, wall_end))
        if not through:
            pts += [QtCore.QPointF(cx, bottom if point else wall_end), QtCore.QPointF(cx, bottom + 15)]
        pts.append(QtCore.QPointF(cx + sign * 100, bottom + 15))
        return QtGui.QPolygonF(pts)
    for sign in (-1, 1):
        p.setBrush(hatch)
        p.drawPolygon(side(sign))
    p.setBrush(QtCore.Qt.NoBrush)
    p.setPen(QtGui.QPen(QtGui.QColor(0, 0, 200), 1))
    font = p.font()
    font.setPointSize(7)
    p.setFont(font)

    def fmt(key):
        if labels is not None:
            return labels.get(key)
        v = values.get(key)
        if v is None:
            return None
        return ("%g°" % v) if ("angle" in key or "taper" in key) else ("%g" % v)

    def caption(x, y, text, center=False):
        width = p.fontMetrics().horizontalAdvance(text) + 6
        left = max(0, min(w - width, x - width / 2 if center else x))
        rect = QtCore.QRectF(left, y - 7, width, 14)
        p.fillRect(rect, QtGui.QColor(255, 255, 255))
        p.drawText(rect, QtCore.Qt.AlignCenter, text)

    if fmt("legacy_dia"):
        # Taper diameter is measured at the entry, never halfway down.
        y = bottom - 30 if shoulder else top - 6
        p.drawLine(cx - r, y, cx + r, y)
        caption(cx, y - 8 if shoulder else 7, "Ø" + fmt("legacy_dia"), True)
    if fmt("legacy_head_dia"):
        p.drawLine(cx - head_r, top - 6, cx + head_r, top - 6)
        caption(cx, 7, "Ø" + fmt("legacy_head_dia"), True)
    if fmt("legacy_head_depth"):
        x = cx + head_r + 8
        p.drawLine(x, top, x, top + head_d)
        caption(x + 2, top + head_d / 2, fmt("legacy_head_depth"))
    if fmt("depth"):
        x = cx - 90
        p.drawLine(x, top + shoulder, x, wall_end)
        caption(x + 2, min((top + shoulder + wall_end) / 2, bottom - 56), fmt("depth"))
    for key in ("legacy_angle", "legacy_taper"):
        if fmt(key):
            caption(cx + 20, bottom - 5, fmt(key))
    p.end()
    return pix


class _WrappedNote(QtWidgets.QLabel):
    """Reserve the wrapped lines at the current width, even in a narrow task pane."""

    def minimumSizeHint(self):
        size = super().minimumSizeHint()
        if self.wordWrap() and self.width() > 0:
            size.setHeight(max(size.height(), self.heightForWidth(self.width())))
        return size

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self.updateGeometry()


class _SectionDelegate(QtWidgets.QStyledItemDelegate):
    """Expose the current cell to the green check even before focus leaves."""

    def __init__(self, panel):
        super().__init__(panel.legacy_table)
        self.panel = panel

    def createEditor(self, parent, option, index):
        from . import unitbox
        edit = QtWidgets.QLineEdit(parent)
        edit.section_key = self.panel._legacy_rows[index.row()][0]
        unitbox.bind_sketch_unit(edit, self.panel.body)
        self.panel._legacy_editor = edit
        return edit

    def setEditorData(self, edit, index):
        if not edit.isModified():
            edit.setText(index.data())
            edit.selectAll()

    def setModelData(self, edit, model, index):
        if self.panel._legacy_editor is edit:
            self.panel._commit_section()

    def destroyEditor(self, edit, index):
        if self.panel._legacy_editor is edit:
            self.panel._legacy_editor = None
            if not self.panel.done and not self.panel._busy:
                self.panel._refresh_legacy_units()
        super().destroyEditor(edit, index)


class _FoldHeader(QtWidgets.QWidget):
    """A SolidWorks group header inside the page: a line above, the bold title, a chevron at the right
    that folds the group (pkg124 look pass, SW 2024 Hole Specification captures)."""

    def __init__(self, label, body):
        super().__init__(label.parentWidget())
        self.setObjectName("SWHoleFold_" + re.sub(r"\W", "", label.text()))   # no "/" (Tolerance/Precision): Qt style sheets cannot parse it
        self.label, self.body = label, body
        row = QtWidgets.QHBoxLayout(self)
        row.setContentsMargins(0, 6, 0, 2)
        label.setParent(self)
        row.addWidget(label, 1)
        from . import pmlayout
        self._set = pmlayout.set_chevron
        self.open = True
        self.chevron = pmlayout._chevron(self)
        self._set(self.chevron, True)
        self.chevron.clicked.connect(self.toggle)
        row.addWidget(self.chevron)
        self.setAttribute(QtCore.Qt.WA_StyledBackground, True)
        self.setStyleSheet("#%s { border-top: 1px solid #c8c8c8; }" % self.objectName())
        label.installEventFilter(self)

    def toggle(self):
        self.open = not self.open
        self.body.setVisible(self.open)
        self._set(self.chevron, self.open)

    def eventFilter(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False
        if obj is self.label and event.type() in (QtCore.QEvent.ShowToParent, QtCore.QEvent.HideToParent):
            on = event.type() == QtCore.QEvent.ShowToParent
            self.setVisible(on)
            if not on:
                self.body.setVisible(False)
            elif self.open:
                self.body.setVisible(True)
        return False


def _fold(lay, titles, stop=()):
    """Turn each bold title in lay (and the items after it, up to the next title or a stop widget)
    into a folding group: header + body."""
    items = []
    while lay.count():
        items.append(lay.takeAt(0))
    sections, current = [], None
    for item in items:
        w = item.widget()
        if isinstance(w, QtWidgets.QLabel) and w.text() in titles:
            current = (w, [])
            sections.append(current)
            continue
        if w is not None and w in stop:
            current = None
        if current is None:
            sections.append((None, item))
        else:
            current[1].append(item)
    parent = lay.parentWidget()
    for head, rest in sections:
        if head is None:
            w = rest.widget()
            if w is not None:
                lay.addWidget(w)
            elif rest.layout() is not None:
                rest.layout().setParent(None)
                lay.addLayout(rest.layout())
            else:
                lay.addItem(rest)
            continue
        body = QtWidgets.QWidget(parent)
        blay = QtWidgets.QVBoxLayout(body)
        blay.setContentsMargins(0, 0, 0, 0)
        for item in rest:
            w = item.widget()
            if w is not None:
                w.setParent(body)
                blay.addWidget(w)
            elif item.layout() is not None:
                item.layout().setParent(None)
                blay.addLayout(item.layout())
            else:
                blay.addItem(item)
        head.setParent(parent)
        lay.addWidget(_FoldHeader(head, body))
        lay.addWidget(body)


def type_icon():
    return QtGui.QIcon(_kind_icon("Counterbore"))


def positions_icon():
    return Gui.getIcon("Sketcher_CreatePoint") if hasattr(Gui, "getIcon") else QtGui.QIcon()


def _positions_text():
    from . import holeposition as hp
    if hp.positions_sw():
        return hp.SW_BEFORE
    return "Select the face for the holes.\nThen click once for each hole, and exit the sketch when done."


def _bold(parent, text):
    label = QtWidgets.QLabel(text, parent)
    font = label.font()
    font.setBold(True)
    label.setFont(font)
    return label


class _Observer:
    def __init__(self, panel):
        self.panel = panel

    def addSelection(self, doc, obj, sub, pnt):
        QtCore.QTimer.singleShot(0, self.panel.picked)


_active = None


class _PreviewWatch:
    """Invalidate a finished preview if the model changes before OK."""
    snapshot = None

    def __init__(self):
        App.addDocumentObserver(self)
        self.active = True

    def close(self, *_args):
        if self.active:
            self.active = False
            App.removeDocumentObserver(self)

    def invalidate(self, *_args):
        self.snapshot = None

    slotCreatedObject = slotDeletedObject = slotRecomputedDocument = invalidate
    slotUndoDocument = slotRedoDocument = slotDeletedDocument = invalidate
    slotActivateDocument = invalidate

    def slotChangedObject(self, obj, prop):
        if self.snapshot is None:
            return
        # The Solid Bodies folder copies the new feature name onto its
        # display row just after the preview. It does not change the cut.
        if prop in ("SolidName", "Label"):
            try:
                if getattr(getattr(obj, "Proxy", None), "Type", "") == "SWStyle::SolidBody":
                    return
            except Exception:
                pass
        self.invalidate()


class _HoleLengthGuard(QtCore.QObject):
    """Keep bad text visible when Qt would silently restore the last value."""

    def __init__(self, panel):
        super().__init__(panel.form)
        self.panel = panel
        for box in panel.form.findChildren(QtWidgets.QDoubleSpinBox):
            if box.property("fw_typed_length"):
                box.installEventFilter(self)

    def eventFilter(self, box, event):
        try:
            if not isinstance(event, QtCore.QEvent):
                return False
            kind = event.type()
            if kind != QtCore.QEvent.FocusOut and (kind != QtCore.QEvent.KeyPress or
                    event.key() not in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter)):
                return False
            if self.panel.done or not box.lineEdit().isModified() or not box.isVisible():
                return False
            text = box.text()
            if box.validate(text, len(text))[0] != QtGui.QValidator.Acceptable:
                self.panel._valid_lengths(pending=True, focus=False)
                if kind == QtCore.QEvent.KeyPress:
                    box.selectAll()
                return True
        except Exception as error:
            _fw_log("hole length input", error)
        return False


def _new_page(*args, **choices):
    """A HoleSpecPanel. PySide now and then takes a new widget for an old one that stood at the same address (a table's
    header came back as a QWidgetItem), and Edit Feature then opened nothing: the page is built again. The half-made
    pages are kept until then, so the new one's widgets get other addresses."""
    failed = []
    while True:
        try:
            return HoleSpecPanel(*args, **choices)
        except AttributeError as error:
            failed.append(error)
            _fw_log("holespec.py:page built again", error)
            if len(failed) == 3:
                raise


class HoleSpecPanel:
    """The Hole Wizard's Type tab and Positions tab (a FreeCAD task panel)."""

    def __init__(self, body, face=None, on_positions=None, hole=None, sketch=None):
        self.body = body
        self.face = face                    # (object, "FaceN") picked before or on the panel
        self.on_positions = on_positions    # callable(obj, sub, spec): starts the points sketch
        self.sketch = sketch                # a sketch picked first: its points are the positions
        self.position_options = None         # set only when returning from a new Hole Position sketch
        self.start = None                   # and this, the holesession.New, also from a sketch picked first
        self.hole = hole                    # Edit Feature: the hole whose choices are shown and changed
        self.spec = dict(DEFAULT)
        opened = openedhole.read(hole) if hole is not None and stored(hole) is None else None
        self.spec.update((stored(hole) if hole is not None else None) or opened or last())
        self._modelled = hole is not None and thread_modelled(self.spec)
        _live_dimensions(hole, self.spec)
        _live_hole_sizes(hole, self.spec)
        if self.spec.get("kind") == "Hole" and not self.spec.get("custom"):
            # Older panels kept a rounded, hidden diameter even when the
            # cut itself still used the exact table size.
            self.spec["cdia"] = 0.0
        if hole is None:
            self.spec.pop("tap_diameter", None)
            self.spec.pop("tap_angle", None)
            self.spec["reverse"] = False        # Reverse Direction is the hole's own, not remembered
            self.spec["tolerances"] = {}        # so are its tolerances
            self.spec["scope_all"], self.spec["scope_auto"], self.spec["scope_pick"] = True, True, ""   # and its Feature Scope
            self.spec["scope_members"] = []
            self.spec["custom"] = bool(self.spec.get("custom")) and self.spec.get("kind") != "Straight Tap"
        elif holeends.needs(self.spec.get("end")) and holeends.target_state(hole, self.spec.get("end_target")) == "gone":
            self.spec["end_target"] = ""        # the picked face or vertex is gone: the box waits for a new one
        self.opened = False
        self._edit_id = None
        self._initial_id = self._transaction_id(hole.Document) if hole is not None else None
        if hole is not None:
            from . import holesession, holewizard
            self.session = holesession.going_on(hole)               # back from its Positions tab
            self._before = holewizard.Mark(hole.Document)           # else where the Undo list was when this page opened
        self.done = False
        self._preview_pending = False
        self._busy = False
        self.form = QtWidgets.QWidget()
        self.form.setObjectName(PANEL)
        self.form.setWindowTitle(TITLE)
        self.form.setProperty("swstyle_pm_title", TITLE)
        self.form.setProperty("swstyle_pm_icon", ICON)
        lay = QtWidgets.QVBoxLayout(self.form)
        lay.setContentsMargins(4, 4, 4, 4)
        self.tabs = QtWidgets.QTabBar(self.form)
        self.tabs.setObjectName(PANEL + "Tabs")
        self.tabs.addTab(type_icon(), "Type")
        self.tabs.addTab(positions_icon(),
                         "Positions")
        self.tabs.setExpanding(False)       # SolidWorks: two compact tabs at the left (2026 video frame)
        lay.addWidget(self.tabs, 0, QtCore.Qt.AlignLeft)
        self.pages = QtWidgets.QStackedWidget(self.form)
        lay.addWidget(self.pages)
        self.pages.addWidget(self._type_page())
        self.pages.addWidget(self._positions_page())
        self._load()
        if _live_slot_sizes(hole, self.spec):
            self._load()
        self._picked_target = None
        if hole is not None and self.spec.get("end_target"):
            text = self.spec["end_target"]
            self._picked_target = (text, hole.Document.getObject(text.partition(":")[0]))
        self._initial_group = None
        if hole is not None:
            from . import holegroup
            # Opening a pre-correction section and clicking OK unchanged
            # must not silently migrate its geometry or create an undo.
            if holegroup.group_of(hole) is not None or self.spec["kind"] in SLOT_KINDS:
                self._initial_group = self._group_choices()
                self._member_choices = {}
                for member in holegroup.holes_with(hole):
                    if member is hole or not hasattr(member, "Positions") or self.spec["kind"] not in SLOT_KINDS:
                        continue
                    local = dict(stored(member) or self.spec)
                    _live_dimensions(member, local)
                    _live_slot_sizes(member, local)
                    self._member_choices[member.Name] = local
        if opened is not None:
            self._initial_group = self._group_choices()         # OK without a change leaves an opened hole as it is
        self.tabs.currentChanged.connect(self._tab)
        self._length_guard = _HoleLengthGuard(self)
        self.observer = _Observer(self)
        Gui.Selection.addObserver(self.observer)
        self._preview_watch = None
        if hole is not None:
            self._preview_watch = _PreviewWatch()
            self.form.destroyed.connect(self._preview_watch.close)
        global _active
        _active = self
        self._note_face()

    # ----------------------------------------------------------- the Type tab
    def _type_page(self):
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        self._favorite_rows(page, lay)
        lay.addWidget(_bold(page, "Hole Type"))
        grid = QtWidgets.QGridLayout()
        grid.setSpacing(2)
        self.kinds = QtWidgets.QButtonGroup(page)
        self.kind_buttons = {}
        for i, kind in enumerate(KINDS + SLOT_KINDS):
            button = QtWidgets.QToolButton(page)
            button.setObjectName("SWHoleKind_" + kind.replace(" ", ""))
            button.setCheckable(True)
            button.setAutoRaise(True)
            button.setIcon(_kind_icon(kind))
            button.setIconSize(QtCore.QSize(28, 28))
            button.setToolTip(kind)
            grid.addWidget(button, i // 3, i % 3)
            if kind in LATER_KINDS:
                button.hide()           # a hole type that cannot be made is not shown (no dead controls)
                button.setToolTip(kind + ": " + NOT_YET)
                continue
            if not _compatible_kind(self.hole, kind):
                button.setEnabled(False)
                button.setToolTip("Create a new feature for this hole type.")
            self.kinds.addButton(button)
            self.kind_buttons[kind] = button
            button.clicked.connect(lambda checked=False, k=kind: self._set_kind(k))
        row = QtWidgets.QHBoxLayout()
        row.addLayout(grid)
        row.addStretch(1)
        lay.addLayout(row)
        self.labels = {}
        self.legacy_box = QtWidgets.QWidget(page)
        llay = QtWidgets.QFormLayout(self.legacy_box)
        llay.setContentsMargins(0, 0, 0, 0)
        self.legacy_type = QtWidgets.QComboBox(self.legacy_box)
        self.legacy_type.setObjectName(PANEL + "LegacyType")
        self.legacy_type.addItems(list(holelegacy.TYPES))
        llay.addRow(QtWidgets.QLabel("Type:", self.legacy_box), self.legacy_type)
        self.legacy_fields, self.legacy_labels = {}, {}
        for key, text, kind in (("legacy_dia", "Diameter", "length"), ("legacy_head_dia", "C-Bore Diameter", "length"),
                                ("legacy_head_depth", "C-Bore Depth", "length"), ("legacy_angle", "C-Sink Angle", "angle"),
                                ("legacy_taper", "Taper Angle", "angle")):
            if kind == "length":
                field = _length(self.legacy_box, PANEL + key.title().replace("_", ""))
            else:
                field = QtWidgets.QDoubleSpinBox(self.legacy_box)
                field.setObjectName(PANEL + key.title().replace("_", ""))
                field.setRange(0.5, 179.0)
                field.setDecimals(10)
                field.setSuffix(" °")
                field.setKeyboardTracking(False)
            label = QtWidgets.QLabel(text, self.legacy_box)
            llay.addRow(label, field)
            self.legacy_fields[key], self.legacy_labels[key] = field, label
        # SolidWorks' Legacy Hole: a section picture with its sizes, then Section Dimensions (a
        # Value / Dimension table edited in place); the form rows above stay as the values' store
        for key in self.legacy_fields:
            self.legacy_fields[key].hide()
            self.legacy_labels[key].hide()
        self.legacy_picture = QtWidgets.QLabel(self.legacy_box)
        self.legacy_picture.setObjectName(PANEL + "LegacySection")
        self.legacy_picture.setAlignment(QtCore.Qt.AlignCenter)
        self.legacy_picture.setMinimumHeight(150)
        llay.addRow(self.legacy_picture)
        llay.addRow(_bold(self.legacy_box, "Section Dimensions"))
        self.legacy_table = QtWidgets.QTableWidget(0, 2, self.legacy_box)
        self.legacy_table.setObjectName(PANEL + "SectionDimensions")
        self.legacy_table.setHorizontalHeaderLabels(["Value", "Dimension"])
        self.legacy_table.verticalHeader().hide()
        self.legacy_table.horizontalHeader().setStretchLastSection(True)
        self.legacy_table.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        from . import pmlength
        self._legacy_editor = None
        self._section_errors = {}
        self._section_inputs = set()
        self._section_source = None
        self.legacy_table.setItemDelegate(_SectionDelegate(self))
        self.legacy_table.setProperty(pmlength.KEEP, True)
        self.legacy_table._refresh_document_units = self._refresh_legacy_units
        pmlength.watch_view_editor(self.legacy_table)
        self.legacy_table.itemChanged.connect(self._legacy_cell)
        self.legacy_table.cellDoubleClicked.connect(self._legacy_locked)
        self.legacy_table.cellClicked.connect(self._legacy_locked_click)
        llay.addRow(self.legacy_table)
        self._legacy_rows = []
        self._legacy_derived = False
        lay.addWidget(self.legacy_box)
        self.legacy_box.hide()
        self.standard = self._combo(page, lay, "Standard:", PANEL + "Standard")
        self.standard.setToolTip("Hole standard (ISO, ANSI...)")
        self.kind_type = self._combo(page, lay, "Type:", PANEL + "Type")
        self.kind_type.setToolTip("Fastener type the hole is made for")

        self.spec_title = _bold(page, "Hole Specifications")
        lay.addWidget(self.spec_title)
        self.size = self._combo(page, lay, "Size:", PANEL + "Size")
        self.size.setToolTip("Fastener size")
        self.cut_error = _WrappedNote("", page)
        self.cut_error.setWordWrap(True)
        self.cut_error.setStyleSheet(_error_css())
        self.cut_error.hide()
        # Legacy hides the whole Hole Specifications group. Keep cut
        # errors just above that group so a failed OK is always explained.
        lay.insertWidget(lay.indexOf(self.spec_title), self.cut_error)
        # Use the same scrollable list in both themes. A native menu
        # ignores maxVisibleItems and can cover the entire model.
        self.size.setMaxVisibleItems(12)
        self.size.setStyleSheet("QComboBox { combobox-popup: 0; }")
        self.decimal_sizes = QtWidgets.QCheckBox("Show decimal values", page)
        self.decimal_sizes.setObjectName(PANEL + "DecimalSizes")
        self.decimal_sizes.setToolTip("Show the decimal inch equivalent beside each drill size")
        self.decimal_sizes.toggled.connect(self._show_decimals)
        lay.addWidget(self.decimal_sizes)
        self.legacy_type.activated.connect(lambda i: self._changed("legacy"))
        for field in self.legacy_fields.values():
            field.valueChanged.connect(lambda v: self._changed("value"))
        self.fit_label = QtWidgets.QLabel("Fit:", page)
        lay.addWidget(self.fit_label)
        self.fit = QtWidgets.QComboBox(page)
        self.fit.setObjectName(PANEL + "Fit")
        self.fit.addItems(FIT_NAMES)
        lay.addWidget(self.fit)
        self.slot_label = QtWidgets.QLabel("Slot length:", page)
        lay.addWidget(self.slot_label)
        self.slot = _length(page, PANEL + "SlotLength")
        self.slot.setToolTip("Overall length of the slot, end to end")
        lay.addWidget(self.slot)
        self.custom = QtWidgets.QCheckBox("Show custom sizing", page)
        self.custom.setObjectName(PANEL + "Custom")
        self.custom.setToolTip("Show the hole dimensions to change them")
        lay.addWidget(self.custom)
        self.custom_box = QtWidgets.QWidget(page)
        grid = QtWidgets.QFormLayout(self.custom_box)
        grid.setContentsMargins(8, 0, 8, 0)
        grid.setRowWrapPolicy(QtWidgets.QFormLayout.DontWrapRows)
        grid.setHorizontalSpacing(10)
        self.bore = _length(self.custom_box, PANEL + "CustomBore")
        self.bore_label = QtWidgets.QLabel(self.custom_box)
        grid.addRow(self.bore_label, self.bore)
        self.cdia = _length(self.custom_box, PANEL + "CustomDiameter")
        self.cdepth = _length(self.custom_box, PANEL + "CustomDepth")
        self.cangle = QtWidgets.QDoubleSpinBox(self.custom_box)
        self.cangle.setObjectName(PANEL + "CustomAngle")
        self.cangle.setRange(1.0, 179.0)
        self.cangle.setDecimals(10)
        self.cangle.setSuffix(" °")
        self.cangle.setKeyboardTracking(False)
        # These inline custom sizes accept a unit directly, with no chooser.
        for field in (self.bore, self.cdia, self.cdepth, self.cangle):
            field.setProperty("fw_inline_sizing", True)
        self.cdia_label = QtWidgets.QLabel(self.custom_box)
        self.cdepth_label = QtWidgets.QLabel(self.custom_box)
        self.cangle_label = QtWidgets.QLabel(self.custom_box)
        grid.addRow(self.cdia_label, self.cdia)
        grid.addRow(self.cdepth_label, self.cdepth)
        grid.addRow(self.cangle_label, self.cangle)
        # Make Restore a separate row. Adding a row inside the visible
        # form left the enclosing group at its previous three-row height.
        self.restore = QtWidgets.QPushButton("Restore Default Values", page)
        self.restore.setObjectName(PANEL + "RestoreDefaults")
        self.restore.clicked.connect(self._restore_defaults)
        lay.addWidget(self.custom_box)
        lay.addWidget(self.restore)

        lay.addWidget(_bold(page, "End Condition"))
        self.end = QtWidgets.QComboBox(page)
        self.end.setObjectName(PANEL + "End")
        self.end.setToolTip("How deep the hole goes")
        self.end.addItems(list(holeends.ENDS))
        # SolidWorks: the Reverse Direction button before the end condition list
        self.end_flip = QtWidgets.QToolButton(page)
        self.end_flip.setObjectName(PANEL + "ReverseDirection")
        self.end_flip.setCheckable(True)
        self.end_flip.setToolTip("Reverse Direction")
        try:
            from . import pmvalues
            self.end_flip.setIcon(pmvalues.reverse_icon())
            self.end_flip.setIconSize(QtCore.QSize(16, 16))
        except Exception:
            self.end_flip.setText("\u21c5")
        end_row = QtWidgets.QHBoxLayout()
        end_row.addWidget(self.end_flip)
        end_row.addWidget(self.end, 1)
        lay.addLayout(end_row)
        # Up To Vertex / Up To Surface / Offset From Surface: the picked vertex or face, the offset
        self.end_target_label = QtWidgets.QLabel("Face/Plane", page)
        lay.addWidget(self.end_target_label)
        self.end_target = QtWidgets.QLineEdit(page)
        self.end_target.setObjectName(PANEL + "EndTarget")
        self.end_target.setReadOnly(True)
        self.end_target.setToolTip("Click the vertex, face or plane the hole goes up to")
        self.clear_target = self.end_target.addAction(
            self.end_target.style().standardIcon(QtWidgets.QStyle.SP_LineEditClearButton),
            QtWidgets.QLineEdit.TrailingPosition)
        self.clear_target.setToolTip("Clear the end target and pick another")
        self.clear_target.triggered.connect(self._clear_target)
        lay.addWidget(self.end_target)
        self.end_offset_label = QtWidgets.QLabel("Offset distance", page)
        lay.addWidget(self.end_offset_label)
        self.end_offset = _length(page, PANEL + "EndOffset")
        lay.addWidget(self.end_offset)
        self.end_reverse = QtWidgets.QCheckBox("Reverse offset", page)
        self.end_reverse.setObjectName(PANEL + "EndReverse")
        lay.addWidget(self.end_reverse)
        self.depth_label = QtWidgets.QLabel("Depth", page)
        lay.addWidget(self.depth_label)
        self.depth = _length(page, PANEL + "Depth")
        self.depth.setToolTip("Blind hole depth")
        self.depth.valueChanged.connect(self._sync_section_depth)
        self.depth.lineEdit().textEdited.connect(self._entered_depth)
        lay.addWidget(self.depth)
        self.thread_end = self._combo(page, lay, "Thread", PANEL + "ThreadEnd")
        self.thread_end.addItems(["Through All", "Blind"])
        self.thread_end.setToolTip("Thread the full through hole or specify a shorter thread depth")
        self.tdepth_label = QtWidgets.QLabel("Thread depth", page)
        lay.addWidget(self.tdepth_label)
        self.tdepth = _length(page, PANEL + "ThreadDepth")
        lay.addWidget(self.tdepth)

        self.options = QtWidgets.QWidget(page)
        olay = QtWidgets.QVBoxLayout(self.options)
        olay.setContentsMargins(0, 0, 0, 0)
        olay.addWidget(_bold(self.options, "Options"))
        self.cosmetic = QtWidgets.QRadioButton("Cosmetic thread", self.options)
        self.cosmetic.setObjectName(PANEL + "Cosmetic")
        self.cosmetic.setToolTip("The hole at the tap drill size, with a Cosmetic Thread drawn in it")
        self.with_callout = QtWidgets.QCheckBox("With thread callout", self.options)
        self.with_callout.setObjectName(PANEL + "ThreadCallout")
        self.with_callout.setToolTip("The Cosmetic Thread carries the thread callout (shown in drawings)")
        self.with_callout.setStyleSheet("margin-left: 18px;")
        self.remove = QtWidgets.QRadioButton("Remove thread", self.options)
        self.remove.setObjectName(PANEL + "RemoveThread")
        self.remove.setToolTip("The hole at the thread's own diameter, no thread shown")
        self.tapdrill = QtWidgets.QRadioButton("Tap drill diameter", self.options)
        self.tapdrill.setObjectName(PANEL + "TapDrill")
        self.tapdrill.setToolTip("The hole at the tap drill size, no thread shown")
        olay.addWidget(self.cosmetic)
        olay.addWidget(self.with_callout)
        olay.addWidget(self.remove)
        olay.addWidget(self.tapdrill)
        self.thread_class_row = QtWidgets.QWidget(self.options)
        class_lay = QtWidgets.QHBoxLayout(self.thread_class_row)
        class_lay.setContentsMargins(0, 0, 0, 0)
        class_lay.addWidget(QtWidgets.QLabel("Thread class:", self.thread_class_row))
        self.thread_class = QtWidgets.QComboBox(self.thread_class_row)
        self.thread_class.setObjectName(PANEL + "ThreadClass")
        self.thread_class.addItems(list(THREAD_CLASSES))
        self.thread_class.setToolTip("ANSI Inch internal thread class, in the hole callout")
        class_lay.addWidget(self.thread_class)
        class_lay.addStretch(1)
        olay.addWidget(self.thread_class_row)
        self.option_boxes, self.option_rows, self.option_fields = {}, {}, {}
        for name in ("Head clearance", "Near side countersink", "Under head countersink", "Far side countersink"):
            key = OPTION_KEYS[name]
            box = QtWidgets.QCheckBox(name, self.options)
            box.setObjectName(PANEL + "Option" + name.title().replace(" ", ""))
            box.setToolTip(name)
            olay.addWidget(box)
            self.option_boxes[name] = box
            row = QtWidgets.QWidget(self.options)
            form = QtWidgets.QFormLayout(row)
            form.setContentsMargins(12, 0, 0, 0)
            if key == "clearance":
                field = _length(row, PANEL + "HeadClearance")
                field.setToolTip("Extra depth of the counterbore under the screw head")
                form.addRow(QtWidgets.QLabel("Head clearance", row), field)
                self.option_fields[key] = (field,)
            else:
                dia = _length(row, PANEL + key.title() + "CsinkDiameter")
                angle = QtWidgets.QDoubleSpinBox(row)
                angle.setObjectName(PANEL + key.title() + "CsinkAngle")
                angle.setRange(1.0, 179.0)
                angle.setDecimals(10)
                angle.setSuffix(" °")
                angle.setKeyboardTracking(False)
                form.addRow(QtWidgets.QLabel("C-Sink Diameter", row), dia)
                form.addRow(QtWidgets.QLabel("C-Sink Angle", row), angle)
                self.option_fields[key] = (dia, angle)
            olay.addWidget(row)
            row.hide()
            self.option_rows[name] = row
            box.toggled.connect(lambda on, k=key: self._option(k, on))
            for field in self.option_fields[key]:
                field.valueChanged.connect(lambda v: self._changed("value"))
        lay.addWidget(self.options)
        self._tolerance_group(page)
        lay.addWidget(self.tolerance)
        self._scope_group(page)
        lay.addWidget(self.scope)
        self.face_note = _WrappedNote("", page)
        self.face_note.setObjectName(PANEL + "FaceNote")
        self.face_note.setWordWrap(True)
        lay.addWidget(self.face_note)
        lay.addStretch(1)
        # SolidWorks: Favorite, Hole Type, Hole Specifications, End Condition and Options are folding groups
        _fold(lay, ("Favorite", "Hole Type", "Hole Specifications", "End Condition"),
              stop=(self.cut_error, self.options, self.tolerance, self.face_note))
        _fold(olay, ("Options",))
        _fold(self.tolerance.layout(), ("Tolerance/Precision",))
        _fold(self.scope.layout(), ("Feature Scope",))

        self.standard.activated.connect(lambda i: self._changed("standard"))
        self.kind_type.activated.connect(lambda i: self._changed("type"))
        self.size.activated.connect(lambda i: self._changed("size"))
        self.fit.activated.connect(lambda i: self._changed("fit"))
        self.custom.toggled.connect(lambda on: self._changed("custom"))
        self.thread_end.activated.connect(lambda i: self._changed("thread_end"))
        self.end.activated.connect(lambda i: self._changed("end"))
        self.end_flip.toggled.connect(lambda on: self._changed("reverse"))
        for box in (self.bore, self.cdia, self.cdepth, self.cangle, self.depth, self.tdepth, self.slot, self.end_offset):
            box.valueChanged.connect(lambda v: self._changed("value"))
        self.cosmetic.toggled.connect(lambda on: (self.with_callout.setEnabled(on), self._changed("value")))
        self.remove.toggled.connect(lambda on: self._changed("value"))
        self.tapdrill.toggled.connect(lambda on: self._changed("value"))
        self.with_callout.toggled.connect(lambda on: self._changed("value"))
        self.thread_class.activated.connect(lambda i: self._changed("value"))
        self.end_reverse.toggled.connect(lambda on: self._changed("value"))
        return page

    def _fill_legacy(self, ltype, shown, spec):
        """Section Dimensions: one row per size the hole type has, then Depth (blind holes)."""
        rows = [(key, self.legacy_labels[key].text(), self.legacy_fields[key]) for key in shown]
        # SolidWorks lists Depth for every end condition; past Blind its value comes from the end
        # condition, and a click on it says so instead of editing it
        self._legacy_derived = (spec.get("end") or "Blind") != "Blind"
        if getattr(self, "depth", None) is not None:
            rows.insert(1, ("depth", "Depth", self.depth))
        rows = [r for r in rows if r[2] is not None]
        self._legacy_rows = rows
        if self._keep_section:
            self._section_inputs.update(k for k, _, _ in rows)
            self._keep_section = False
        t = self.legacy_table
        t.blockSignals(True)
        t.setRowCount(len(rows))
        for i, (key, text, field) in enumerate(rows):
            value = QtWidgets.QTableWidgetItem()
            name = QtWidgets.QTableWidgetItem(text)
            name.setFlags(name.flags() & ~QtCore.Qt.ItemIsEditable)
            if key == "depth" and self._legacy_derived:
                value.setFlags(value.flags() & ~QtCore.Qt.ItemIsEditable)
            t.setItem(i, 0, value)
            t.setItem(i, 1, name)
        t.setFixedHeight(t.horizontalHeader().height() + sum(t.rowHeight(i) for i in range(len(rows))) + 4)
        t.blockSignals(False)
        self._section_errors = {k: self._section_errors[k] for i, (k, _, _) in enumerate(rows)
                                if k in self._section_errors and not self._legacy_is_locked(i, 0)}
        self._section_state = None
        self._refresh_legacy_units()

    def _document(self):
        return self.body.Document if self.body is not None else App.ActiveDocument      # None: a hole in an assembly

    def _refresh_legacy_units(self, active=None, display=None, precision=None):
        if self.spec["kind"] != LEGACY or not self._legacy_rows or self.done:
            return
        from . import pmlength as pl
        doc = self._document()
        sym, factor = display if display and doc is active else pl.unit(doc)
        places = pl._places(doc, "length", precision)
        angles = pl._places(doc, "angle", precision)
        rows = self._legacy_rows
        state = (sym, factor, places, angles, tuple(f.value() for _, _, f in rows))
        if state == self._section_state:
            return
        t = self.legacy_table
        labels = {}
        blocked = t.blockSignals(True)
        try:
            for i, (key, _, field) in enumerate(rows):
                v = field.value()
                if self._legacy_is_locked(i, 0):
                    text = self.spec["end"]
                else:
                    if key in ("legacy_angle", "legacy_taper"):
                        text = pl._shown(v, angles) + "°"
                    else:
                        n = pl.fine_places(v, factor, places)
                        text = pl._shown(v / factor, n, converted=True) + " " + sym
                    labels[key] = text
                cell = t.item(i, 0)
                text, error = self._section_errors.get(key, (text, ""))
                if cell.text() != text:
                    cell.setText(text)
                if cell.toolTip() != error:
                    cell.setToolTip(error)
                    cell.setBackground(QtGui.QBrush(QtGui.QColor("#ffd9d9")) if error else QtGui.QBrush())
            t.resizeColumnToContents(0)
        finally:
            t.blockSignals(blocked)
        self.legacy_picture.setPixmap(section_picture(self.spec["legacy_type"], {}, labels=labels,
                                                       end=self.spec.get("end") or "Blind"))
        self._section_state = state

    LEGACY_LOCKED = "Item is not editable because its value is derived from the end condition of the hole."

    def _legacy_is_locked(self, row, column):
        return (column == 0 and self._legacy_derived and 0 <= row < len(self._legacy_rows)
                and self._legacy_rows[row][0] == "depth")

    def _legacy_locked(self, row, column):
        """SolidWorks: a derived value (Depth past Blind) answers a click with a warning, not an edit."""
        if self._legacy_is_locked(row, column):
            QtWidgets.QMessageBox.warning(self.legacy_table.window(), "FreeCAD", self.LEGACY_LOCKED)

    def _legacy_locked_click(self, row, column):
        # a second click on the selected cell is SolidWorks' edit gesture
        if self._legacy_is_locked(row, column) and getattr(self, "_legacy_last_cell", None) == (row, column):
            self._legacy_last_cell = None
            self._legacy_locked(row, column)
            return
        self._legacy_last_cell = (row, column)

    def _entered_depth(self, text):
        if not self._busy and self.spec["kind"] == LEGACY:
            self._section_inputs.add("depth")

    def _sync_section_depth(self, value):
        self._entered_depth(value)
        if (self.spec["kind"] == LEGACY and "depth" in self._section_errors
                and not self._busy and value >= 0.01):
            self._section_errors.pop("depth")
            self._section_state = None
            self._refresh_legacy_units()
            if not self._section_errors and getattr(self, "_size_error", False):
                self._size_error = False
                self.cut_error.hide()

    def _legacy_cell(self, item):
        row = item.row()
        if item.column() == 0 and 0 <= row < len(self._legacy_rows):
            self._set_section(row, item.text(), None)

    def _commit_section(self):
        edit = self._legacy_editor
        if edit is not None and edit.isModified():
            for i, (key, _, _) in enumerate(self._legacy_rows):
                if edit.section_key == key:
                    text = edit.text()
                    unit = getattr(edit, "_fw_input_unit", None)
                    edit.setModified(False)
                    self._set_section(i, text, unit)
                    edit.setText(self.legacy_table.item(i, 0).text())
                    break
        if self._section_errors:
            self._size_error = True
            self._creation_error(next(iter(self._section_errors.values()))[1])
            return False
        return True

    def _set_section(self, row, text, unit):
        from . import pmlength, unitbox
        import math
        self._section_state = None
        if self._legacy_is_locked(row, 0):
            self._refresh_legacy_units()
            return
        key, label, field = self._legacy_rows[row]
        if key in ("legacy_angle", "legacy_taper"):
            value = unitbox.parse(text, unit="deg")
            error = "Enter an angle between 0.5° and 179°."
        else:
            value = unitbox.parse_length(text, *(unit or pmlength.unit(self._document())))
            error = "Enter a positive length for %s." % label
        minimum = 0.01 if key == "depth" else field.minimum()
        if (value is None or not math.isfinite(value) or value < minimum
                or value > field.maximum() or round(value, field.decimals()) <= 0):
            if key == "depth":
                error = "Depth must be a length of at least 0.01 mm."
            self._section_errors[key] = (text, error)
            self._size_error = True
            self._creation_error(error)
        else:
            self._section_inputs.add(key)
            self._section_errors.pop(key, None)
            field.setValue(value)  # valueChanged already updates the spec and queues the preview
            if not self._section_errors and getattr(self, "_size_error", False):
                self._size_error = False
                self.cut_error.hide()
        self._refresh_legacy_units()

    def _combo(self, page, lay, text, name):
        label = QtWidgets.QLabel(text, page)
        lay.addWidget(label)
        combo = QtWidgets.QComboBox(page)
        combo.setObjectName(name)
        lay.addWidget(combo)
        self.labels[combo] = label
        return combo

    def _positions_page(self):
        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.setContentsMargins(0, 0, 0, 0)
        from . import holeposition as hp
        sw = hp.positions_sw()
        lay.addWidget(_bold(page, hp.SW_HEADER if sw else "Hole Position"))
        self.positions_note = QtWidgets.QLabel(_positions_text(), page)
        self.positions_note.setObjectName(PANEL + "PositionsNote")
        self.positions_note.setWordWrap(True)
        lay.addWidget(self.positions_note)
        # SolidWorks' 3D Sketch: holes on any face, each along the face's normal where it was clicked
        self.sketch3d = QtWidgets.QPushButton("3D Sketch", page)
        self.sketch3d.setObjectName(PANEL + "Sketch3D")
        self.sketch3d.setCheckable(True)
        self.sketch3d.setToolTip("Place holes on any face, round ones too: click a point on a face for each "
                                 "hole; it goes in along the face's normal there")
        self.sketch3d.toggled.connect(self._sketch3d)
        lay.addWidget(self.sketch3d)
        # SolidWorks 2024: Existing 2D Sketch, a hole at each point and end point of a sketch
        self.existing2d = QtWidgets.QPushButton("Existing 2D Sketch", page)
        self.existing2d.setObjectName(PANEL + "Existing2D")
        self.existing2d.setCheckable(True)
        self.existing2d.setToolTip("Use an existing 2D sketch: a hole at each of its points and at the "
                                   "end points of its lines and arcs, construction geometry too")
        self.existing2d.toggled.connect(self._existing2d)
        lay.addWidget(self.existing2d)
        self.existing_box = QtWidgets.QListWidget(page)
        self.existing_box.setObjectName(PANEL + "ExistingSketch")
        self.existing_box.setFixedHeight(24)
        self.existing_box.setToolTip("The sketch whose points are the hole positions")
        self.existing_box.hide()
        lay.addWidget(self.existing_box)
        if sw:
            # SOLIDWORKS (shot 54): the words and both buttons in one yellow box, Existing 2D Sketch first
            box, box_lay = hp.message_box(page)
            at = lay.indexOf(self.positions_note)
            for w in (self.positions_note, self.sketch3d, self.existing2d):
                lay.removeWidget(w)
            self.positions_note.setParent(box)
            self.sketch3d.setParent(box)
            self.existing2d.setParent(box)
            more = QtWidgets.QLabel(hp.SW_BEFORE_3D, box)
            more.setObjectName(PANEL + "PositionsNote3D")
            more.setWordWrap(True)
            box_lay.addWidget(self.positions_note)
            box_lay.addWidget(self.existing2d)
            box_lay.addWidget(more)
            box_lay.addWidget(self.sketch3d)
            lay.insertWidget(at, box)
        self.existing = None                # the existing 2D sketch picked
        self.skip_label = _bold(page, "Instances to Skip")
        self.skip_label.hide()
        lay.addWidget(self.skip_label)
        self.skip_list = QtWidgets.QListWidget(page)
        self.skip_list.setObjectName(PANEL + "Skip")
        self.skip_list.setFixedHeight(88)
        self.skip_list.setToolTip("Tick a position, or click it in the graphics area, to leave its hole out")
        self.skip_list.hide()
        lay.addWidget(self.skip_list)
        self.points_list = QtWidgets.QListWidget(page)
        self.points_list.setObjectName(PANEL + "Points3D")
        self.points_list.setFixedHeight(66)
        self.points_list.setToolTip("The hole points picked; Delete takes one out")
        self.points_list.hide()
        self.points3d = []                  # [(object, "FaceN", App.Vector)]
        try:
            from . import pmboxes
            pmboxes.bind(self.points_list, self._remove_point, self._clear_points)
        except Exception as _fw_err:
            _fw_log("holespec.py:1650", _fw_err)
        lay.addWidget(self.points_list)
        if self.body is None:       # an assembly's hole: its positions are clicks on faces, there is no sketch of them
            self.positions_note.setText("Select a face of a component for the hole position.")
            for w in [self.sketch3d, self.existing2d] + page.findChildren(QtWidgets.QLabel, PANEL + "PositionsNote3D"):
                w.hide()
        self.error = QtWidgets.QLabel("", page)
        self.error.setWordWrap(True)
        self.error.setStyleSheet(_error_css())
        self.error.hide()
        lay.addWidget(self.error)
        lay.addStretch(1)
        return page

    # ----------------------------------------------------------- filling in
    @staticmethod
    def _fill(combo, items, current):
        combo.blockSignals(True)
        combo.clear()
        combo.addItems(items)
        if current in items:
            combo.setCurrentText(current)
        combo.blockSignals(False)
        return combo.currentText()

    def _show_decimals(self, checked):
        # The combo's user data is the stable table key. A formatting
        # change alone must never change the selection or rebuild a hole.
        if not _drill_series(self.spec):
            return
        blocked = self.size.blockSignals(True)
        try:
            for index in range(self.size.count()):
                key = self.size.itemData(index)
                text = key.rstrip('"')
                if checked:
                    # Round to five places, with exact halves rounded up.
                    units = int(holedata.DRILL_INCH[key] * 100000 + 0.5)
                    text += "    (%.5fin)" % (units / 100000)
                self.size.setItemText(index, text)
        finally:
            self.size.blockSignals(blocked)

    def _mark_removed(self):
        """Remove thread chosen now is a hole of the thread's diameter; a hole that has its thread cut in keeps it."""
        spec = self.spec
        tap = spec.get("kind") in TAPS and thread_option(spec) == "remove"
        self._modelled = self._modelled and tap
        if tap and not self._modelled and (removes_thread() or self.hole is not None and spec.get("thread_removed")):
            spec["thread_removed"] = True
        else:
            spec.pop("thread_removed", None)

    def _load(self):
        """Show self.spec, fixing any part that no longer fits the lists."""
        self._mark_removed()
        self._busy = True
        try:
            if self._section_source is not self.spec:
                # A loaded favorite, reset or different feature owns its own
                # inputs. A type switch within this spec keeps explicit sizes,
                # even if a caliper reading happens to equal a preset value.
                self._keep_section = bool(self.spec.get("favorite") or
                                          (self.hole is not None and self._section_source is None))
                self._section_source = self.spec
                self._section_inputs.clear()
                self._section_errors.clear()
                if self._legacy_editor is not None:
                    self._legacy_editor.setModified(False)
                    self.legacy_table.closeEditor(self._legacy_editor, QtWidgets.QAbstractItemDelegate.RevertModelCache)
                if getattr(self, "_size_error", False):
                    self._size_error = False
                    self.cut_error.hide()
            spec = self.spec
            if self.hole is None and not spec.get("favorite"):
                spec["tap_point"] = True
            if spec.get("kind") not in KINDS + tuple(BASE) + (LEGACY,):
                spec["kind"] = "Hole"
            legacy = spec["kind"] == LEGACY
            self.legacy_box.setVisible(legacy)
            for combo in (self.standard, self.kind_type, self.size):
                combo.setVisible(not legacy)
                self.labels[combo].setVisible(not legacy)
            self.spec_title.setVisible(not legacy)
            if legacy:
                ltype = spec.get("legacy_type") if spec.get("legacy_type") in holelegacy.TYPES else "Simple"
                spec["legacy_type"] = ltype
                self.legacy_type.setCurrentText(ltype)
                defaults = {"legacy_dia": 10.0, "legacy_head_dia": 16.0, "legacy_head_depth": 5.0,
                            "legacy_angle": 90.0, "legacy_taper": 5.0}
                for key, field in self.legacy_fields.items():
                    if not spec.get(key):
                        spec[key] = defaults[key]
                    field.setValue(float(spec[key]))
                shown = {"Simple": ("legacy_dia",), "Tapered": ("legacy_dia", "legacy_taper"),
                         "Counterbored": ("legacy_dia", "legacy_head_dia", "legacy_head_depth"),
                         "Countersunk": ("legacy_dia", "legacy_head_dia", "legacy_angle"),
                         "Counterdrilled": ("legacy_dia", "legacy_head_dia", "legacy_head_depth", "legacy_angle")}[ltype]
                names = {"Counterbored": ("C-Bore Diameter", "C-Bore Depth"), "Countersunk": ("C-Sink Diameter", ""),
                         "Counterdrilled": ("C-Drill Diameter", "C-Drill Depth")}.get(ltype, ("", ""))
                if names[0]:
                    self.legacy_labels["legacy_head_dia"].setText(names[0])
                if names[1]:
                    self.legacy_labels["legacy_head_depth"].setText(names[1])
                self.legacy_labels["legacy_angle"].setText("C-Drill Angle" if ltype == "Counterdrilled" else "C-Sink Angle")
                if getattr(self, "depth", None) is not None:
                    self.depth.setValue(float(spec.get("depth") or 10.0))     # the table's Depth row shows it now
                self._fill_legacy(ltype, shown, spec)
            self.kind_buttons[spec["kind"]].setChecked(True)
            spec["standard"] = self._fill(self.standard, standards(spec["kind"]), spec.get("standard"))
            families = types(spec["kind"], spec["standard"])
            current = spec.get("type")
            if (_base(spec["kind"]) == "Countersink" and spec["standard"] == "ANSI Inch"
                    and current in holedata.INCH_CSK_LABELS):
                if self.hole is not None or spec.get("custom"):
                    families.append(current)  # editing a legacy feature must keep its original dimensions
                else:
                    current = holedata.INCH_CSK_LABELS[current]
            spec["type"] = self._fill(self.kind_type, families, current)
            if self.hole is None and not spec.get("favorite") and _inch_socket(spec):
                spec["socket_series"] = True
            if self.hole is None and not spec.get("favorite") and _fraction_drill(spec):
                spec["fraction64"] = True
            if (self.hole is None and not spec.get("favorite") and spec["kind"] == "Hole"
                    and spec["standard"] == "ANSI Inch" and spec["type"] in (
                        "Letter Drill Sizes", "Number Drill Sizes", "All Drill sizes")):
                spec["drill_2024"] = True
            if (self.hole is None and not spec.get("favorite") and spec["kind"] == "Hole"
                    and spec["standard"] == "ANSI Inch" and spec["type"] in ("Tap Drills", "Dowel Holes")):
                spec["plain_inch_2024"] = True
            if self.hole is None and not spec.get("favorite") and _inch_clearance(spec):
                spec["clearance_2024"] = True
                spec["size"] = (spec.get("size") or "").replace(" ", "-")
            choices = sizes(spec)
            if (choices and spec.get("size") not in choices
                    and (_socket_series(spec) or _drill_series(spec) or _clearance_series(spec)
                         or _tap_drill_table(spec) is not None)):
                spec["size"] = choices[0]
            if (choices and spec.get("size") not in choices and _finished_seat(spec)
                    and spec["type"] in holedata.INCH_SEATS):
                spec["size"] = choices[0]
            if spec.get("size") not in choices:
                for guess in ("M5", "Ø5.0", '1/4"', "1/4", "M5x0.5"):
                    if guess in choices:
                        spec["size"] = guess
                        break
                else:
                    spec["size"] = choices[len(choices) // 3] if choices else ""
            spec["size"] = self._fill(self.size, choices, spec["size"])
            self.decimal_sizes.setVisible(_drill_series(spec))
            if _drill_series(spec):
                for index, key in enumerate(choices):
                    self.size.setItemData(index, key)
                self._show_decimals(self.decimal_sizes.isChecked())
            self.fit.setCurrentText(spec.get("fit", "Normal"))
            fit = has_fit(spec)
            self.fit.setVisible(fit)
            self.fit_label.setVisible(fit)
            # Unmarked saved holes and favorites keep their previous model.
            if self.hole is None and not spec.get("favorite") and _socket_series(spec):
                if _socket_preset(spec):
                    spec["socket_2024"] = True
                if not spec.get("custom"):
                    data = data_dims(spec)
                    spec.update(bore_dia=data["hole"], cdia=data["head_d"], cdepth=data["head_depth"])
            fields = custom_fields(spec)
            if fields and self._own_drill():
                spec["custom"] = True           # typed on the hole's dimension: the page shows it
            self.custom.setVisible(bool(fields))
            self.custom.setChecked(bool(spec.get("custom")) and bool(fields))
            self.custom_box.setVisible(self.custom.isChecked())
            head, mark = {"Counterbore": ("C-Bore Diameter", "seat"),
                          "Countersink": ("C-Sink Diameter", "cone")}.get(
                              _base(spec["kind"]), ("Through Hole Diameter", "through"))
            tap_sizes = spec["kind"] == "Straight Tap"
            if tap_sizes:
                head, mark = "Tap Drill Diameter", "through"
            _sizing_label(self.bore_label, self.bore, "Hole Diameter", "through")
            _sizing_label(self.cdia_label, self.cdia, head, mark)
            _sizing_label(self.cdepth_label, self.cdepth, "C-Bore Depth", "depth")
            _sizing_label(self.cangle_label, self.cangle, "Drill Point Angle" if tap_sizes else "C-Sink Angle", "angle")
            slot = spec["kind"] in BASE
            if slot and not spec.get("slot_length"):
                spec["slot_length"] = round(hole_sizes(spec)[0] * 2, 2)
            self.slot_label.setVisible(slot)
            self.slot.setVisible(slot)
            self.slot.setValue(float(spec.get("slot_length") or 0.0))
            for widget, label, key in ((self.bore, self.bore_label, "bore_dia"),
                                       (self.cdia, self.cdia_label, "cdia"), (self.cdepth, self.cdepth_label, "cdepth"),
                                       (self.cangle, self.cangle_label, "cangle")):
                widget.setVisible(key in fields)
                label.setVisible(key in fields)
            if tap_sizes:
                if self.custom.isChecked() and not spec.get("tap_diameter"):
                    self._custom_defaults()
            elif fields and not spec.get("cdia"):
                self._custom_defaults()
            elif "bore_dia" in fields and not spec.get("bore_dia"):
                # Old custom features stored the head only. Keep it when editing.
                spec["bore_dia"] = hole_sizes(spec)[0] if slot else data_dims(spec)["hole"]
                if not spec.get("custom") and not slot:
                    spec["cdia"] = data_dims(spec)["head_d"]
            self.bore.setValue(float(spec.get("bore_dia") or 0.0))
            self.cdia.setValue(float(spec.get("tap_diameter" if tap_sizes else "cdia") or 0.0))
            self.cdepth.setValue(float(spec.get("cdepth") or 0.0))
            self.cangle.setValue(float(spec.get("tap_angle") or 118.0) if tap_sizes else float(spec.get("cangle") or 90.0))
            self.end.setCurrentText(spec.get("end", "Blind"))
            self.end_flip.blockSignals(True)
            self.end_flip.setChecked(bool(spec.get("reverse")))
            self.end_flip.blockSignals(False)
            blind = spec.get("end", "Blind") == "Blind"
            pick = holeends.needs(spec.get("end"))
            self.end_target_label.setText("Vertex" if pick == "Vertex" else "Face/Plane")
            for w in (self.end_target_label, self.end_target):
                w.setVisible(bool(pick))
            self.end_target.setText((spec.get("end_target") or "").replace(":", " "))
            self.clear_target.setVisible(bool(pick and spec.get("end_target")))
            self.end_target.setStyleSheet("" if spec.get("end_target") or not pick else
                                          "QLineEdit { background: #cfe3ff; color: black; }")
            offset = spec.get("end") == "Offset From Surface"
            for w in (self.end_offset_label, self.end_offset, self.end_reverse):
                w.setVisible(offset)
            self.end_offset.setValue(float(spec.get("end_offset") or 0.0))
            self.end_reverse.setChecked(bool(spec.get("end_reverse")))
            tap = is_tap(spec)
            if tap and not spec.get("tdepth"):
                spec["depth"], spec["tdepth"] = tap_depths(spec)
            self.depth.setValue(float(spec.get("depth") or 10.0))
            self.tdepth.setValue(float(spec.get("tdepth") or 0.0))
            self.depth_label.setText("Tap drill depth" if tap else "Depth")
            self.depth.setVisible(blind)
            self.depth_label.setVisible(blind)
            independent = spec["kind"] == "Straight Tap" and spec.get("end") == "Through All"
            self.thread_end.setVisible(independent)
            self.labels[self.thread_end].setVisible(independent)
            self.thread_end.setCurrentText("Through All" if thread_through(spec) else "Blind")
            self.tdepth.setVisible(tap and not thread_through(spec))
            self.tdepth_label.setVisible(tap and not thread_through(spec))
            shown = () if spec["kind"] in BASE else OPTIONS.get(spec["kind"], ())
            for name, box in self.option_boxes.items():
                key = OPTION_KEYS[name]
                box.setVisible(name in shown)
                box.setChecked(bool(spec.get(key)) and name in shown)
                if box.isChecked():
                    self._option_defaults(key)
                self.option_rows[name].setVisible(box.isChecked())
                fields = self.option_fields[key]
                if key == "clearance":
                    fields[0].setValue(float(spec.get("clearance_value") or 0.0))
                else:
                    fields[0].setValue(float(spec.get(key + "_dia") or 0.0))
                    fields[1].setValue(float(spec.get(key + "_angle") or 90.0))
            self.cosmetic.setVisible(tap)
            self.remove.setVisible(tap)
            self.tapdrill.setVisible(tap)
            self.with_callout.setVisible(tap)
            self.thread_class_row.setVisible(tap and spec.get("standard") == "ANSI Inch")
            self.options.setVisible(tap or bool(shown))
            self._mark_sizing()
            self._fill_favorites()
            option = thread_option(spec)
            spec["cosmetic"] = option == "cosmetic"
            {"cosmetic": self.cosmetic, "remove": self.remove, "tapdrill": self.tapdrill}[option].setChecked(True)
            self.with_callout.setChecked(bool(spec.get("thread_callout", True)))
            self.with_callout.setEnabled(option == "cosmetic")
            self.thread_class.setCurrentText(spec.get("thread_class") or "2B")
            self._tol_show()
        finally:
            self._busy = False

    # ----------------------------------------------------------- Tolerance/Precision
    def _tolerance_group(self, page):
        """SolidWorks' Tolerance/Precision group: the callout value, its tolerance type (with the
        variations it needs) and its unit precision; the hole callout shows them."""
        self.tolerance = QtWidgets.QWidget(page)
        tl = QtWidgets.QVBoxLayout(self.tolerance)
        tl.setContentsMargins(0, 0, 0, 0)
        tl.addWidget(_bold(self.tolerance, "Tolerance/Precision"))
        inner = QtWidgets.QWidget(self.tolerance)
        il = QtWidgets.QVBoxLayout(inner)
        il.setContentsMargins(30, 0, 0, 0)          # SolidWorks: in line with the boxes
        il.addWidget(QtWidgets.QLabel("Callout value", inner))
        self.tol_value = QtWidgets.QComboBox(inner)
        self.tol_value.setObjectName(PANEL + "CalloutValue")
        self.tol_value.setToolTip("The value of the hole callout the tolerance and precision apply to")
        il.addWidget(self.tol_value)
        self.tol_type = QtWidgets.QComboBox(inner)
        self.tol_type.setObjectName(PANEL + "ToleranceType")
        self.tol_type.setToolTip("Tolerance Type")
        self.tol_type.addItems(list(TOL_TYPES))
        il.addWidget(self.tol_type)
        self.tol_rows = QtWidgets.QWidget(inner)
        form = QtWidgets.QFormLayout(self.tol_rows)
        form.setContentsMargins(0, 0, 0, 0)
        self.tol_plus, self.tol_minus = QtWidgets.QDoubleSpinBox(self.tol_rows), QtWidgets.QDoubleSpinBox(self.tol_rows)
        for box, name, tip in ((self.tol_plus, "ToleranceMax", "Maximum Variation"),
                               (self.tol_minus, "ToleranceMin", "Minimum Variation")):
            box.setObjectName(PANEL + name)
            box.setToolTip(tip)
            box.setDecimals(4)
            box.setRange(0.0, 10000.0)
            box.setSingleStep(0.01)
            box.setKeyboardTracking(False)
            box.valueChanged.connect(lambda v: self._tol_changed())
        self.tol_plus_label, self.tol_minus_label = QtWidgets.QLabel("+", self.tol_rows), QtWidgets.QLabel("-", self.tol_rows)
        form.addRow(self.tol_plus_label, self.tol_plus)
        form.addRow(self.tol_minus_label, self.tol_minus)
        il.addWidget(self.tol_rows)
        self.tol_precision = QtWidgets.QComboBox(inner)
        self.tol_precision.setObjectName(PANEL + "UnitPrecision")
        self.tol_precision.setToolTip("Unit Precision")
        self.tol_precision.addItems(list(PRECISIONS))
        il.addWidget(self.tol_precision)
        tl.addWidget(inner)
        self.tol_value.activated.connect(lambda i: self._tol_show())
        self.tol_type.activated.connect(lambda i: self._tol_changed())
        self.tol_precision.activated.connect(lambda i: self._tol_changed())

    def _scope_group(self, page):
        """SolidWorks' Feature Scope (shown in a multibody part only): All bodies / Selected bodies,
        Auto-select, and the bodies the hole cuts."""
        self.scope = QtWidgets.QWidget(page)
        self.scope.setObjectName(PANEL + "FeatureScope")
        sl = QtWidgets.QVBoxLayout(self.scope)
        sl.setContentsMargins(0, 0, 0, 0)
        sl.addWidget(_bold(self.scope, "Feature Scope"))
        inner = QtWidgets.QWidget(self.scope)
        il = QtWidgets.QVBoxLayout(inner)
        il.setContentsMargins(30, 0, 0, 0)
        self.scope_all = QtWidgets.QRadioButton("All bodies", inner)
        self.scope_all.setObjectName(PANEL + "ScopeAll")
        self.scope_some = QtWidgets.QRadioButton("Selected bodies", inner)
        self.scope_some.setObjectName(PANEL + "ScopeSelected")
        self.scope_auto = QtWidgets.QCheckBox("Auto-select", inner)
        self.scope_auto.setObjectName(PANEL + "ScopeAuto")
        self.scope_list = QtWidgets.QListWidget(inner)
        self.scope_list.setObjectName(PANEL + "ScopeBodies")
        self.scope_list.setFixedHeight(80)
        self.scope_list.setToolTip("The bodies the hole cuts: tick them")
        for w in (self.scope_all, self.scope_some, self.scope_auto, self.scope_list):
            il.addWidget(w)
        sl.addWidget(inner)
        base = self.hole.BaseFeature if self.hole is not None else getattr(self.body, "Tip", None)
        solids = scope_solids(base)
        picks = [int(x) for x in str(self.spec.get("scope_pick") or "").split(",") if x.strip().isdigit()]
        from . import multibody, webodycut
        if self.hole is not None and multibody.helper_of(self.hole) is not None:
            # the bodies as an earlier feature left them: their places in the list can have changed
            found = multibody.scope_of(self.hole)[2]
            picks = [i for i, solid in enumerate(solids) if any(solid.isSame(b) for b in found)]
            self.spec["scope_pick"] = ",".join(map(str, picks))
        for i, solid in enumerate(solids):
            item = QtWidgets.QListWidgetItem("Body %d (%.0f mm\u00b3)" % (i + 1, solid.Volume))
            item.setFlags(item.flags() | QtCore.Qt.ItemIsUserCheckable)
            item.setCheckState(QtCore.Qt.Checked if i in picks else QtCore.Qt.Unchecked)
            self.scope_list.addItem(item)
        members = webodycut.rows(self.body.Document, self.hole) if solids and self.body is not None else []
        self._scope_solids, self._scope_refs = len(solids), [ref for ref, _name, _ticked in members]
        self.spec["scope_members"] = [ref for ref, _name, ticked in members if ticked]
        for _ref, name, ticked in members:          # the weldment's bodies stand below the solids
            item = QtWidgets.QListWidgetItem(name)
            item.setFlags(item.flags() | QtCore.Qt.ItemIsUserCheckable)
            item.setCheckState(QtCore.Qt.Checked if ticked else QtCore.Qt.Unchecked)
            self.scope_list.addItem(item)
        (self.scope_all if self.spec.get("scope_all", True) else self.scope_some).setChecked(True)
        self.scope_auto.setChecked(bool(self.spec.get("scope_auto", True)))
        # SolidWorks shows it in a multibody part only; also where a body picked is gone and one is left to pick
        self.scope.setVisible(len(solids) > 1 or bool(members) or multibody.scope_gone(self.hole))
        self._scope_shown()
        self.scope_all.toggled.connect(lambda on: self._scope_changed())
        self.scope_auto.toggled.connect(lambda on: self._scope_changed())
        self.scope_list.itemChanged.connect(lambda item: self._scope_changed())

    def _scope_shown(self):
        self.scope_auto.setVisible(self.scope_some.isChecked())
        self.scope_list.setVisible(self.scope_some.isChecked() and not self.scope_auto.isChecked())

    def _scope_changed(self):
        self._scope_shown()
        self.spec["scope_all"] = self.scope_all.isChecked()
        self.spec["scope_auto"] = self.scope_auto.isChecked()
        ticked = [i for i in range(self.scope_list.count()) if self.scope_list.item(i).checkState() == QtCore.Qt.Checked]
        self.spec["scope_pick"] = ",".join(str(i) for i in ticked if i < self._scope_solids)
        self.spec["scope_members"] = [self._scope_refs[i - self._scope_solids] for i in ticked if i >= self._scope_solids]
        if self.hole is not None and not self._busy:
            self._changed("value")

    def _tol_entry(self):
        return self.spec.setdefault("tolerances", {}).get(self.tol_value.currentText()) or {}

    def _tol_show(self):
        """The chosen callout value's tolerance on the fields (and the value list for this hole)."""
        busy, self._busy = self._busy, True
        try:
            self._fill(self.tol_value, callout_values(self.spec), self.tol_value.currentText())
            t = self._tol_entry()
            self.tol_type.setCurrentText(t.get("type") or "None")
            self.tol_precision.setCurrentText(t.get("precision") or PRECISIONS[0])
            for box, key in ((self.tol_plus, "plus"), (self.tol_minus, "minus")):
                box.blockSignals(True)
                box.setValue(float(t.get(key) or 0.0))
                box.blockSignals(False)
            self._tol_rows_shown()
        finally:
            self._busy = busy

    def _tol_rows_shown(self):
        kind = self.tol_type.currentText()
        self.tol_rows.setVisible(kind in ("Bilateral", "Limit", "Symmetric"))
        self.tol_minus.setVisible(kind != "Symmetric")
        self.tol_minus_label.setVisible(kind != "Symmetric")
        self.tol_plus_label.setText("±" if kind == "Symmetric" else "+")

    def _tol_changed(self):
        if self._busy:
            return
        name = self.tol_value.currentText()
        if not name:
            return
        self.spec.setdefault("tolerances", {})[name] = {
            "type": self.tol_type.currentText(), "plus": self.tol_plus.value(),
            "minus": self.tol_minus.value(), "precision": self.tol_precision.currentText()}
        self._tol_rows_shown()
        self._changed("value")

    def _own_drill(self):
        """True when a straight tap has a drill that is not its table's."""
        drill = tap_drill(self.spec)
        return bool(drill) and abs(drill - hole_sizes(dict(self.spec, tap_diameter=0.0))[0]) > 1e-6

    def _custom_defaults(self):
        """Start the custom fields from what FreeCAD would make."""
        try:
            if self.spec["kind"] == "Straight Tap":
                self.spec["tap_diameter"] = hole_sizes(dict(self.spec, tap_diameter=0.0))[0]
                self.spec["tap_angle"] = 118.0
                return
            dims = _catalog_cut(dict(self.spec, custom=False))
            if dims is not None and self.spec["kind"] == "Hole":
                self.spec["cdia"] = dims[0]
                return
            if dims is not None and _custom_bore(self.spec):
                bore, head, depth, angle = dims
                self.spec.update(bore_dia=bore, cdia=head, cdepth=depth, cangle=angle)
                return
            with _Scratch() as hole:
                spec = dict(self.spec, custom=False)
                try:
                    apply(hole, spec)
                except Exception as _fw_err:
                    _fw_log("holespec.py:1902", _fw_err)
                if _base(spec["kind"]) in ("Counterbore", "Countersink"):
                    if _custom_bore(spec):
                        self.spec["bore_dia"] = hole.Diameter.Value
                    self.spec["cdia"] = hole.HoleCutDiameter.Value
                    self.spec["cdepth"] = hole.HoleCutDepth.Value
                    self.spec["cangle"] = hole.HoleCutCountersinkAngle.Value
                else:
                    self.spec["cdia"] = hole.Diameter.Value
        except Exception as error:
            App.Console.PrintWarning("Hole Wizard: no custom sizes (%s)\n" % error)

    # ----------------------------------------------------------- Favorite
    def _favorite_rows(self, page, lay):
        lay.addWidget(_bold(page, "Favorite"))
        row = QtWidgets.QHBoxLayout()
        row.setSpacing(2)
        row.setContentsMargins(30, 0, 0, 0)      # SolidWorks: in line with the boxes
        self.fav_buttons = {}
        for key, tip in (("Defaults", "Apply Defaults / No Favorites"), ("Add", "Add or Update Favorite"),
                         ("Delete", "Delete Favorite"), ("Save", "Save Favorite"), ("Load", "Load Favorite")):
            b = QtWidgets.QToolButton(page)
            b.setObjectName(PANEL + "Favorite" + key)
            b.setToolTip(tip)
            b.setAutoRaise(True)
            b.setIcon(_favorite_icon(key))
            b.setIconSize(QtCore.QSize(18, 18))
            row.addWidget(b)
            self.fav_buttons[key] = b
        row.addStretch(1)
        lay.addLayout(row)
        self.favorite = QtWidgets.QComboBox(page)
        self.favorite.setObjectName(PANEL + "Favorite")
        self.favorite.setToolTip("Saved hole specifications")
        fav_row = QtWidgets.QHBoxLayout()
        fav_row.setContentsMargins(30, 0, 0, 0)
        fav_row.addWidget(self.favorite)
        lay.addLayout(fav_row)
        self.fav_buttons["Defaults"].clicked.connect(self._fav_defaults)
        self.fav_buttons["Add"].clicked.connect(self._fav_add)
        self.fav_buttons["Delete"].clicked.connect(self._fav_delete)
        self.fav_buttons["Save"].clicked.connect(self._fav_save)
        self.fav_buttons["Load"].clicked.connect(self._fav_load)
        self.favorite.activated.connect(lambda i: self._fav_apply())

    def _fill_favorites(self):
        # hwfix-01: SolidWorks keeps favorites per hole type: the list shows this type's, and a favorite of
        # another type is not shown as the current one (it went stale when the type changed)
        kind = self.spec.get("kind")
        names = sorted(n for n, d in favorites().items() if (d or {}).get("kind", kind) == kind)
        chosen = self.spec.get("favorite") if self.spec.get("favorite") in names else NO_FAVORITE
        self._fill(self.favorite, [NO_FAVORITE] + names, chosen)
        self.fav_buttons["Delete"].setVisible(chosen != NO_FAVORITE)     # nothing to delete: no grey button (no dead controls)
        self.fav_buttons["Save"].setEnabled(True)                         # saves the favorite, or the hole as it stands

    def _fav_apply(self):
        name = self.favorite.currentText()
        data = favorites()
        if name in data:
            self.spec = dict(DEFAULT)
            self.spec.update(_portable(data[name]))
            self.spec["favorite"] = name
        else:
            self.spec.pop("favorite", None)
        self._load()
        remember(self.spec)
        self._queue_preview()

    def _fav_defaults(self):
        kind = self.spec.get("kind", "Hole")
        self.spec = dict(DEFAULT)
        self.spec["kind"] = kind
        self._load()
        remember(self.spec)
        self._queue_preview()

    def _fav_add(self, name=None):
        if self._take_typed() is False:
            return
        if not name:
            suggested = self.spec.get("favorite") or ("%s %s" % (self.spec.get("size", ""), self.spec.get("kind", ""))).strip()
            name, ok = QtWidgets.QInputDialog.getText(Gui.getMainWindow(), "Add or Update Favorite",
                                                      "Enter a name for the favorite:", text=suggested)
            if not ok or not name.strip():
                return
        data = favorites()
        keep = {k: v for k, v in self.spec.items() if k != "favorite"}
        data[name.strip()] = _portable(keep)
        set_favorites(data)
        self.spec["favorite"] = name.strip()
        self._load()
        remember(self.spec)

    def _fav_delete(self):
        name = self.favorite.currentText()
        data = favorites()
        if name in data:
            del data[name]
            set_favorites(data)
        self.spec.pop("favorite", None)
        self._load()
        remember(self.spec)

    def _fav_save(self, path=None):
        name = self.favorite.currentText()
        data = favorites()
        if name in data:
            spec = data[name]
        else:
            if self._take_typed() is False:
                return
            name = ("%s %s" % (self.spec.get("size", ""), self.spec.get("kind", ""))).strip() or "Hole"
            spec = {k: v for k, v in self.spec.items() if k != "favorite"}
        if not path:
            path, _ = QtWidgets.QFileDialog.getSaveFileName(Gui.getMainWindow(), "Save Favorite",
                                                            name + ".json", "Hole favorite (*.json)")
        if path:
            with open(path, "w") as out:
                json.dump({"name": name, "spec": _portable(spec)}, out, indent=1)

    def _fav_load(self, path=None):
        if not path:
            path, _ = QtWidgets.QFileDialog.getOpenFileName(Gui.getMainWindow(), "Load Favorite", "",
                                                            "Hole favorite (*.json)")
        if not path:
            return
        try:
            with open(path) as src:
                got = json.load(src)
            name, spec = got["name"], _portable(got["spec"])
        except Exception as error:
            App.Console.PrintWarning("Hole Wizard: favorite not loaded (%s)\n" % error)
            return
        data = favorites()
        data[name] = spec
        set_favorites(data)
        self.spec = dict(DEFAULT)
        self.spec.update(spec)
        self.spec["favorite"] = name
        self._load()
        remember(self.spec)
        self._queue_preview()

    def _mark_sizing(self):
        """Highlight only overrides where the finished dimensions are known."""
        active = self.custom.isChecked()
        defaults = None
        if active and self.spec["kind"] == "Straight Tap":
            defaults = (0.0, hole_sizes(dict(self.spec, tap_diameter=0.0))[0], 0.0, 118.0)
        elif active and (_custom_bore(self.spec) or self.spec["kind"] == "Hole"):
            defaults = _catalog_cut(dict(self.spec, custom=False))
        changed = False
        for i, widget in enumerate((self.bore, self.cdia, self.cdepth, self.cangle)):
            override = active and not widget.isHidden()
            if override and defaults is not None:
                override = abs(widget.value() - defaults[i]) > 0.5 * 10 ** -widget.decimals()
            style = YELLOW if override else ""
            if widget.styleSheet() != style:
                widget.setStyleSheet(style)
            changed = changed or override
        self.restore.setVisible(changed)

    def _restore_defaults(self):
        """Show custom sizing: back to FreeCAD's sizes for this hole (SolidWorks' button)."""
        self.spec["cdia"] = 0.0
        self._custom_defaults()
        self._load()
        remember(self.spec)
        self._queue_preview()

    def _set_kind(self, kind):
        if self._busy:
            return
        # hwfix-01: each hole type keeps its own Options (a countersink ticked on a Hole no longer comes
        # back on the next Counterbore); the favorite belongs to the type it was made on
        kept = self.spec.setdefault("kind_options", {})
        was = self.spec.get("kind")
        if was:
            kept[was] = {k: self.spec.get(k) for k in OPTION_STATE if k in self.spec}
        for k in OPTION_STATE:
            self.spec.pop(k, None)
        self.spec.update(kept.get(kind, {}))
        self.spec.pop("favorite", None)
        self.spec["kind"] = kind
        self.spec.pop("tap_diameter", None)
        self.spec.pop("tap_angle", None)
        self.spec["tdepth"] = 0.0
        self.spec["cdia"] = 0.0
        for key in ("near", "under", "far"):
            self.spec[key + "_dia"] = 0.0
        self.spec["slot_length"] = 0.0
        self._load()
        remember(self.spec)
        self._queue_preview()

    def _option(self, key, on):
        """An Options check box: its fields appear with SolidWorks-like defaults."""
        if self._busy:
            return
        spec = self.spec
        spec[key] = bool(on)
        self._load()
        remember(spec)
        self._queue_preview()

    def _option_defaults(self, key):
        spec = self.spec
        if key == "clearance":
            if spec.get("clearance_value"):
                return
        elif spec.get(key + "_dia"):
            return
        if (key in ("near", "far") and spec["kind"] == "Straight Tap"
                and spec["standard"] == "ISO" and spec["size"].startswith("M")):
            # Start just outside the thread major diameter, not the tap drill.
            # ISO M6 gives 6.05 mm and 100 degrees on the reference machine.
            spec[key + "_dia"] = round(nominal(spec)[0] + 0.05, 3)
            spec[key + "_angle"] = 100.0
            return
        hole_d, head_d, head_depth, _angle = hole_sizes(spec)
        if key == "clearance":
            spec["clearance_value"] = round(max(hole_d * 0.2, 0.5), 2)
        else:
            rim = head_d if key == "near" else hole_d
            spec[key + "_dia"] = round(rim + max(1.0, hole_d * 0.2), 2)
            spec[key + "_angle"] = 90.0

    def _changed(self, what):
        if self._busy:
            return
        if what == "value" and not self._valid_lengths(pending=False):
            return
        if self.hole is None or getattr(self, "_size_error", False):
            self._size_error = False
            self.cut_error.hide()
        spec = self.spec
        if what == "standard":
            spec["standard"] = self.standard.currentText()
        elif what == "type":
            selected = self.kind_type.currentText()
            if selected != spec.get("type") and spec["kind"] == "Hole" and spec["standard"] == "ANSI Inch":
                spec["fraction64"] = spec["drill_2024"] = True
                if selected in ("Tap Drills", "Dowel Holes"):
                    spec["plain_inch_2024"] = True
                if selected == "Screw Clearances":
                    spec["clearance_2024"] = True
            spec["type"] = selected
        elif what == "size":
            if _inch_clearance(spec) and self.size.currentText() != spec.get("size"):
                spec["clearance_2024"] = True
            spec["size"] = self.size.currentData() if _drill_series(spec) else self.size.currentText()
        elif what == "fit":
            changed = spec.get("fit", "Normal") != self.fit.currentText()
            spec["fit"] = self.fit.currentText()
            # Changing a clearance fit replaces even a typed override.
            # Opening a legacy hole without changing it keeps its cut.
            if changed and _inch_clearance(spec):
                spec["clearance_2024"] = True
                spec["size"] = spec["size"].replace(" ", "-")
                spec["cdia"] = 0.0
            elif spec.get("kind") in ("Counterbore", "Hole") and not spec.get("custom"):
                spec["cdia"] = 0.0
            if _custom_bore(spec):
                spec["bore_dia"] = (hole_sizes(dict(spec, custom=False))[0] if spec["kind"] in BASE
                                    else data_dims(spec)["hole"])
        elif what == "custom":
            spec["custom"] = self.custom.isChecked()
            if not spec["custom"]:
                spec.pop("tap_diameter", None)
                spec.pop("tap_angle", None)
        elif what == "thread_end":
            spec["thread_end"] = self.thread_end.currentText()
        elif what == "end":
            if holeends.needs(spec.get("end")) != holeends.needs(self.end.currentText()):
                spec["end_target"] = ""         # Up To Surface <-> Offset From Surface keep the face
            spec["end"] = self.end.currentText()
        elif what == "reverse":
            spec["reverse"] = self.end_flip.isChecked()
        elif what == "legacy":
            spec["legacy_type"] = self.legacy_type.currentText()
            _legacy_type_defaults(spec, self._section_inputs)
        else:
            for key, field in self.legacy_fields.items():
                spec[key] = field.value()
            if _custom_bore(spec):
                spec["bore_dia"] = self.bore.value()
            if spec["kind"] == "Straight Tap":
                if self.custom.isChecked() and custom_fields(spec):
                    spec["tap_diameter"], spec["tap_angle"] = self.cdia.value(), self.cangle.value()
            else:
                spec["cdia"] = self.cdia.value()
                spec["cangle"] = self.cangle.value()
            spec["cdepth"] = self.cdepth.value()
            spec["depth"] = self.depth.value()
            spec["tdepth"] = self.tdepth.value()
            spec["cosmetic"] = self.cosmetic.isChecked()
            spec["thread_option"] = "remove" if self.remove.isChecked() else (
                "tapdrill" if self.tapdrill.isChecked() else "cosmetic")
            spec["thread_callout"] = self.with_callout.isChecked()
            spec["thread_class"] = self.thread_class.currentText() or "2B"
            spec["slot_length"] = self.slot.value()
            spec["end_offset"] = self.end_offset.value()
            spec["end_reverse"] = self.end_reverse.isChecked()
            spec["clearance_value"] = self.option_fields["clearance"][0].value()
            for key in ("near", "under", "far"):
                spec[key + "_dia"] = self.option_fields[key][0].value()
                spec[key + "_angle"] = self.option_fields[key][1].value()
        self._mark_removed()
        if what in ("standard", "type", "size"):
            spec.pop("tap_diameter", None)
            spec.pop("tap_angle", None)
            spec["tdepth"] = 0.0           # a new size gets SolidWorks' Blind (2*DIA) again
            spec["cdia"] = 0.0
            for key in ("near", "under", "far"):
                spec[key + "_dia"] = 0.0
            spec["slot_length"] = 0.0
        if what != "value":
            self._load()
            if not self._valid_lengths(pending=False):
                return
        elif self.custom.isChecked():
            self._mark_sizing()
        if spec["kind"] == LEGACY and what == "value":
            self._refresh_legacy_units()
        remember(spec)
        self._queue_preview()

    def _queue_preview(self):
        # Reloading a preset updates widgets with signals blocked. Queue
        # one rebuild for the final values, including a pending text edit.
        if self.hole is not None and not self.done and not self._preview_pending:
            self._preview_pending = True
            QtCore.QTimer.singleShot(0, self._preview_edit)

    def _preview_edit(self):
        if not self._preview_pending:
            return
        self._preview_pending = False
        if self.done or self.hole is None or self is not _active:
            return
        try:
            from copy import deepcopy
            watch = self._preview_watch
            watch.invalidate()
            spec = deepcopy(self.spec)
            if self._apply() and self.opened and self.spec == spec:
                watch.snapshot = (App.getActiveTransaction(), spec)
        except Exception as error:
            App.Console.PrintLog("FreeCAD Hole Wizard: preview: %r\n" % (error,))

    # ----------------------------------------------------------- positions
    def _note_face(self):
        if self.hole is not None:
            self.face_note.setText("Editing %s. Positions opens its sketch." % self.hole.Label)
        elif self.face is not None:
            self.face_note.setText("Holes go on %s of %s." % (self.face[1], self.face[0].Label))
        elif self.sketch is not None:
            self.face_note.setText("Holes go on the points of %s. Positions opens it." % self.sketch.Label)
        else:
            self.face_note.setText("")

    def _valid_lengths(self, pending, focus=True):
        """Reject a bad size before Qt reverts it or a default replaces zero."""
        def reject(box, reason):
            self._size_error = True
            self._creation_error(reason)
            if pending and focus:
                box.setFocus()
                box.selectAll()
            return False

        positive = (self.depth, self.bore, self.cdia, self.cdepth, self.slot)
        drill = thread = None
        for x in self.form.findChildren(QtWidgets.QDoubleSpinBox):
            if not x.property("fw_typed_length") or not x.isVisible() or not x.isEnabled():
                continue
            value = x.value()
            message = ""
            if pending and _fw_retyped(x):
                text = x.text()
                if x.validate(text, len(text))[0] != QtGui.QValidator.Acceptable:
                    message = "Enter a valid length in range, for example 12.7 mm."
                else:
                    value = x.valueFromText(text)
            if not message:
                if x is self.depth and value < 0.01:
                    message = "Depth must be at least 0.01 mm."
                elif x in positive and value <= 0:
                    message = "Enter a diameter, depth or slot length greater than zero."
            if message:
                return reject(x, message)
            if x is self.cdia and self.spec["kind"] == "Straight Tap" and value >= nominal(self.spec)[0]:
                return reject(x, "The tap drill must be smaller than the thread.")
            if x is self.depth:
                drill = value
            elif x is self.tdepth:
                if value <= 0:
                    return reject(x, "Thread depth must be greater than zero.")
                thread = value
        # Through All may have its own blind thread. In that case the
        # hidden drill field has no bearing on the requested thread length.
        if drill is not None and thread is not None and thread > drill + 1e-7:
            return reject(self.tdepth, "Thread depth cannot exceed the tap drill depth.")
        return True

    def _take_typed(self):
        """A number still being typed counts when a tab or the green check is clicked, as in SolidWorks
        (the fields take their value when the typing ends; a click on a tab does not end it)."""
        try:
            from . import pmvalues as _fw_pmv
            _fw_pmv.hide_lists()
        except Exception as _fw_err:
            App.Console.PrintLog("FreeCAD: value list: %r\n" % (_fw_err,))
        if not self._valid_lengths(pending=True):
            return False
        for x in self.form.findChildren(QtWidgets.QAbstractSpinBox):
            try:
                if x.isVisible() and x.isEnabled() and not x.keyboardTracking() and _fw_retyped(x):
                    x.interpretText()
            except Exception as _fw_err:
                App.Console.PrintLog("FreeCAD: typed value: %r\n" % (_fw_err,))

        if self.spec["kind"] == LEGACY:
            if not self._commit_section():
                return False
            try:
                if self._initial_group is None or self._initial_group != self._group_choices():
                    holelegacy.check_section(self.legacy_type.currentText(),
                                         self.legacy_fields["legacy_dia"].value() / 2., self.depth.value(),
                                         self.legacy_fields["legacy_head_dia"].value() / 2.,
                                         self.legacy_fields["legacy_head_depth"].value(),
                                         self.legacy_fields["legacy_angle"].value(),
                                         self.legacy_fields["legacy_taper"].value())
            except ValueError as error:
                self._size_error = True
                self._creation_error(str(error))
                return False
        if not self._valid_lengths(pending=False):
            return False
        if getattr(self, "_size_error", False):
            self._size_error = False
            self.cut_error.hide()
        return True

    def _tab(self, index):
        if self._take_typed() is False:
            blocked = self.tabs.blockSignals(True)
            try:
                self.tabs.setCurrentIndex(self.pages.currentIndex())
            finally:
                self.tabs.blockSignals(blocked)
            return
        if index == 1 and self.hole is not None:
            # Edit Feature's Positions tab: the hole's own sketch (SolidWorks edits the points there)
            self.tabs.setCurrentIndex(0)
            self._edit_positions()
            return
        if index == 1 and self.sketch is not None:
            # A sketch picked first: Positions is that sketch (its points are the holes)
            self.tabs.setCurrentIndex(0)
            if self._target_ready():
                self._edit_sketch(self.sketch)
            return
        # QStackedWidget normally reserves the tallest page even when
        # hidden. Let the task pane scroll only as far as the active page.
        for i in range(self.pages.count()):
            page = self.pages.widget(i)
            policy = page.sizePolicy()
            policy.setVerticalPolicy(QtWidgets.QSizePolicy.Preferred if i == index
                                     else QtWidgets.QSizePolicy.Ignored)
            page.setSizePolicy(policy)
        # The field with the keyboard is hidden now, and Qt would hand the keyboard to the next widget in its list. That can
        # be another open file's window: it came to the front, and this page closed.
        if self.pages.isAncestorOf(QtWidgets.QApplication.focusWidget() or self.tabs):
            self.tabs.setFocus()
        self.pages.setCurrentIndex(index)
        self.pages.layout().invalidate()
        self.pages.updateGeometry()
        self.form.layout().invalidate()
        if (index == 1 and self.face is not None and not self.sketch3d.isChecked()
                and not self.existing2d.isChecked()):
            # Explicit Positions uses a preselection only for its plane. Accept
            # on Type still places one hole at the original picked point.
            from . import holewizard
            holewizard.take_click(*self.face)
            if sketchstart._is_flat(*self.face) and contextpick.part() is None:
                self._go(*self.face)
            else:
                self.sketch3d.setChecked(True)      # as a click on a round face here does: a hole at each click

    # ----------------------------------------------------------- Existing 2D Sketch positions
    def _existing2d(self, on):
        if on and self.sketch3d.isChecked():
            self.sketch3d.setChecked(False)
        self.existing_box.setVisible(on)
        self.error.hide()
        if on:
            self.positions_note.setText("Existing 2D Sketch: select the sketch; a hole goes at each of its "
                                        "points and end points. Tick any to skip, then OK.")
        elif not self.sketch3d.isChecked():
            self.positions_note.setText(_positions_text())
        self._show_existing()

    def set_existing(self, sketch):
        self.existing = sketch
        self.skip_list.clear()
        if sketch is not None:
            self._centers = sketch_positions(sketch)
            self._plane = sketch.Placement
            for i, p in enumerate(self._centers, 1):
                item = QtWidgets.QListWidgetItem("Instance %d  (%.2f, %.2f)" % (i, p.x, p.y))
                item.setFlags(item.flags() | QtCore.Qt.ItemIsUserCheckable)
                item.setCheckState(QtCore.Qt.Unchecked)
                self.skip_list.addItem(item)
        self._show_existing()

    def skipped(self):
        return [i for i in range(self.skip_list.count()) if self.skip_list.item(i).checkState() == QtCore.Qt.Checked]

    def toggle_skip(self, index):
        item = self.skip_list.item(index)
        if item is not None:
            item.setCheckState(QtCore.Qt.Unchecked if item.checkState() == QtCore.Qt.Checked else QtCore.Qt.Checked)

    def _show_existing(self):
        on = self.existing2d.isChecked()
        self.existing_box.clear()
        if self.existing is not None:
            self.existing_box.addItem(self.existing.Label)
        has = on and self.existing is not None and self.skip_list.count() > 0
        self.skip_label.setVisible(has)
        self.skip_list.setVisible(has)
        try:
            from . import pmboxes
            pmboxes.mark(self.existing_box, on, need=on and self.existing is None)
        except Exception as _fw_err:
            _fw_log("holespec.py:2208", _fw_err)

    def _existing_pick(self, entry, sub, points):
        obj = entry.Object
        if obj.TypeId == "Sketcher::SketchObject" and _body_of(obj) is self.body:
            if obj is not self.existing:
                self.set_existing(obj)
            elif points and (sub.startswith("Vertex") or sub.startswith("Edge")):
                # a click on a position of the picked sketch skips it (or takes it back)
                place = obj.getGlobalPlacement().inverse()
                local = place.multVec(App.Vector(points[-1]))
                local = App.Vector(local.x, local.y, 0)
                pos = sketch_positions(obj)
                if pos:
                    k = min(range(len(pos)), key=lambda i: (pos[i] - local).Length)
                    self.toggle_skip(k)
            self.error.hide()
        else:
            self.error.setText("Select a 2D sketch of this body.")
            self.error.show()
        Gui.Selection.clearSelection()

    # ----------------------------------------------------------- 3D Sketch positions
    def _sketch3d(self, on):
        if on and self.existing2d.isChecked():
            self.existing2d.setChecked(False)
        self.points_list.setVisible(on)
        self.error.hide()
        if on:
            self.positions_note.setText("3D Sketch: click a point on any face for each hole (the hole goes in "
                                        "along the face there), then OK.")
        else:
            self.positions_note.setText(_positions_text())
        self._show_points()

    def _show_points(self):
        self.points_list.clear()
        for obj, sub, point in self.points3d:
            self.points_list.addItem("%s: %s (%.2f, %.2f, %.2f)" % (obj.Label, sub, point.x, point.y, point.z))
        try:
            from . import pmboxes
            pmboxes.mark(self.points_list, self.sketch3d.isChecked(), need=self.sketch3d.isChecked() and not self.points3d)
        except Exception as _fw_err:
            _fw_log("holespec.py:2252", _fw_err)

    def _remove_point(self, row):
        if 0 <= row < len(self.points3d):
            self.points3d.pop(row)
            self._show_points()

    def _clear_points(self):
        self.points3d = []
        self._show_points()

    @staticmethod
    def _defer(target, callback, require_idle=False):
        # Closing the task panel can process more input before this timer.
        # A name alone can now identify an entirely different object.
        try:
            doc, name = target.Document, target.Name
            previous = HoleSpecPanel._transaction_id(doc)
        except (ReferenceError, RuntimeError, AttributeError):
            return

        def run():
            try:
                if (_active is not None or not contextpick.in_front(doc)
                        or (require_idle and doc.HasPendingTransaction)
                        or doc.getObject(name) is not target
                        or HoleSpecPanel._transaction_id(doc) not in (None, previous)):
                    return
                edited = Gui.getDocument(doc.Name).getInEdit() if hasattr(Gui, "getDocument") else None
                # an assembly in front is always in FreeCAD's edit mode: Positions opens there too
                if edited is not None and getattr(edited, "TypeId", "") != "AssemblyGui::ViewProviderAssembly":
                    return
            except (ReferenceError, RuntimeError, AttributeError):
                return
            callback()

        QtCore.QTimer.singleShot(0, run)

    def _edit_positions(self):
        hole = self.hole
        try:
            profile = getattr(hole, "Positions", None) or hole.Profile
            sketch = profile[0] if isinstance(profile, tuple) else profile
        except Exception:
            sketch = None
        if sketch is None:
            return
        if not self._apply():
            return
        # Finish the Type edit before handing control to Sketcher. A
        # cancelled handoff must not leave a transaction open.
        if self.opened:
            hole.Document.commitTransaction()
            self.opened = False
        self.done = True
        self._cleanup()
        Gui.Control.closeDialog()
        self._leave_edit()
        from . import contextbar, holesession
        if (sketch.TypeId != holesession.SKETCH or contextpick.part() is not None
                or not paths.params().GetBool("HoleWizardEditPositions", True)):
            self._defer(sketch, lambda: contextbar.edit_in_place(sketch))
            return
        session = self.session or holesession.Edit(hole, self._before, edit, _turn_slot)
        self._defer(sketch, lambda: session.open(sketch, dict(self.spec)))

    def _edit_sketch(self, sketch):
        """Positions with a sketch picked first: the sketch opens with the Point tool; its points
        are the holes when it closes (holewizard.start_on_face with the sketch)."""
        spec = dict(self.spec)
        remember(spec)
        self.done = True
        self._cleanup()
        Gui.Control.closeDialog()
        if self.position_options is not None:
            options = self.position_options
            self._defer(sketch, lambda: self._target_ready() and self.on_positions(sketch, "", spec, options=options, start=self.start))
        elif self.on_positions is not None:
            self._defer(sketch, lambda: self._target_ready() and self.on_positions(sketch, "", spec, start=self.start))
        else:
            doc = sketch.Document
            from . import contextbar
            self._defer(sketch, lambda: contextbar.edit_in_place(sketch))

    def _leave_edit(self):
        try:
            gdoc = Gui.getDocument(self.hole.Document.Name)
            editing = gdoc.getInEdit()
            if getattr(editing, "Object", editing) == self.hole:
                gdoc.resetEdit()
        except Exception as _fw_err:
            _fw_log("holespec.py:2299", _fw_err)

    @staticmethod
    def _transaction_id(doc):
        if hasattr(doc, "getBookedTransactionID"):
            return doc.getBookedTransactionID() or None
        active = App.getActiveTransaction()
        return active[1] if active else None

    def _owns_edit(self):
        try:
            return (self.opened and self._edit_id is not None
                    and self._transaction_id(self.hole.Document) == self._edit_id)
        except (ReferenceError, RuntimeError, AttributeError):
            return False

    def _edit_ready(self):
        if self.done or self is not _active:
            return False
        doc = self.hole.Document
        if not contextpick.in_front(doc):
            return False
        if self.opened:
            ready = self._owns_edit()
        else:
            current = self._transaction_id(doc)
            ready = current is None or (current == self._initial_id and not doc.HasPendingTransaction)
        if not ready:
            self.cut_error.setText("The edit has changed. Close Hole Wizard and reopen the feature.")
            self.cut_error.show()
        return ready

    def _member_spec(self, each, spec):
        # Start each preview from the original member, never the last
        # preview. Changing a shared depth need not change a local diameter.
        if self._initial_group is None or each is self.hole:
            return spec
        original = self._member_choices.get(each.Name)
        if not original:
            return spec
        current = self._group_choices()
        changes = {k for k in set(current) | set(self._initial_group)
                   if current.get(k) != self._initial_group.get(k)}
        if changes - {"end", "depth", "end_target", "end_reverse", "end_offset", "slot_length", "slot_angle", "reverse"}:
            return spec
        local = dict(original)
        for key in changes:
            local[key] = spec.get(key)
        if changes & {"end", "depth"}:
            local.update(depth=spec["depth"], end=spec["end"])
        return local

    def _group_choices(self):
        # A spin-box change also reads the hidden controls, populating
        # defaults that were absent on open. Compare like with like.
        from copy import deepcopy
        choices = deepcopy(self.spec)
        if choices.get("kind") != LEGACY:
            for key in tuple(choices):
                if key.startswith("legacy_"):
                    del choices[key]
        if choices.get("kind") not in BASE:
            choices.pop("slot_length", None)
        choices.setdefault("end_offset", 0.)
        choices.setdefault("end_reverse", False)
        choices.setdefault("clearance_value", 0.)
        for key in ("near", "under", "far"):
            choices.setdefault(key + "_dia", 0.)
            choices.setdefault(key + "_angle", 90.)
        return choices

    def _apply(self):
        """Edit Feature: the shown choices go onto the hole (one undo step)."""
        # OK and Positions can run before a queued preview. They already
        # have the latest values. A recompute pumps Qt events, so consume
        # that request now or its callback will start a second recompute.
        self._preview_pending = False
        if not self._edit_ready() or not self._target_ready():
            return False
        hole = self.hole
        doc = hole.Document
        spec = dict(self.spec)
        # The first position supplies the shared controls. Accepting it
        # unchanged must not overwrite independent edits at other positions.
        if self._initial_group is not None and self._initial_group == self._group_choices():
            if self.opened:
                doc.abortTransaction()
                self.opened = False
                doc.recompute()
            self.cut_error.hide()
            return self._edit_ready()
        if not self.opened:
            doc.openTransaction("Edit " + hole.Label)
            self._edit_id = self._transaction_id(doc)
            self.opened = True
        try:
            try:
                from . import holegroup
                group = holegroup.group_of(hole)
                every = holegroup.holes_with(hole)
            except Exception:
                group, every = None, [hole]
            for each in every:          # a Hole Wizard feature on several faces: all its holes change
                if not _compatible_kind(each, spec["kind"]):
                    raise ValueError("Create a new feature for this hole type.")
                if spec["kind"] in SLOT_KINDS:
                    was = stored(each)
                    member = self._member_spec(each, spec)
                    if member["kind"] == LEGACY:
                        holelegacy.configure(each, member)
                    else:
                        holeslot.configure(each, *_slot_values(member))
                        each.Angle = float(member.get("slot_angle") or 0.) % 360.
                    holeends.configure_custom(each, member)
                    store(each, member)
                    configedits.keep(each)      # a size set per configuration goes into the shown configuration
                    if group is None:
                        _rename(each, was, spec)
                    doc.recompute()
                    if not self._edit_ready():
                        return False
                    _require_solid(each)
                    _check_material(each)
                else:
                    was, threads = stored(each) or openedhole.read(each), threads_of(each)
                    apply(each, spec)
                    _check_depth(each, spec)
                    apply_scope(each, spec)
                    holeends.attach(each, spec)
                    holeoptions.sync(each, spec)
                    if group is None:
                        _rename(each, was, spec)
                    from . import cosmeticthread
                    with cosmeticthread.waiting(threads):
                        configedits.keep(each)
                        doc.recompute()
                    if not self._edit_ready():
                        return False
                    _require_solid(each)
                    if spec["kind"] in KINDS:
                        _check_material(each)
                    sync_threads(each, spec, threads)
            if group is not None:
                was = json.loads(getattr(group, SPEC_PROPERTY, "") or "null") if SPEC_PROPERTY in group.PropertiesList else None
                for i, each in enumerate(group.Holes, 1):
                    each.Label = "%s~%d" % (group.Name, i)          # out of the way of the new name
                _rename(group, was, spec)
                if SPEC_PROPERTY in group.PropertiesList:
                    setattr(group, SPEC_PROPERTY, getattr(hole, SPEC_PROPERTY))
                for i, each in enumerate(group.Holes, 1):
                    each.Label = "%s (Position %d)" % (group.Label, i)
                # threads or options the new choices added stay inside the feature
                members = [m for m in group.Members if m.Document is doc and doc.getObject(m.Name) is m]
                for each in group.Holes:
                    extra = list(threads_of(each))
                    try:
                        extra.append(holeoptions.existing(each))
                    except Exception as _fw_err:
                        _fw_log("holespec.py:2344", _fw_err)
                    members += [m for m in extra if m is not None and m not in members]
                group.Members = members
            doc.recompute()
        except Exception as error:
            # Roll back the wizard transaction as a whole. An invalid
            # member must not leave half of a multi-face edit in place.
            if self._owns_edit():
                doc.abortTransaction()
                self.opened = False
                doc.recompute()
            self.cut_error.setText(str(error))
            self.cut_error.show()
            App.Console.PrintLog(traceback.format_exc())
            return False
        if not self._edit_ready():
            return False
        self.cut_error.hide()
        return True

    def _target_ready(self):
        if not holeends.needs(self.spec.get("end")):
            return True
        text = self.spec.get("end_target")
        if text:
            try:
                doc = self.body.Document
                obj = doc.getObject(text.partition(":")[0])
                picked = self._picked_target
                if (contextpick.in_front(doc) and obj is not None and
                        (not picked or picked[0] != text or picked[1] is obj)):
                    return True
            except (RuntimeError, ReferenceError, AttributeError):
                pass
        if not self.done:
            self._creation_error("Choose the hole end target on the Type tab.")
        return False

    def _clear_target(self):
        if self.done or self is not _active:
            return
        self._picked_target = None
        self.spec["end_target"] = ""
        self._load()
        self._queue_preview()

    def picked(self):
        if self.done or self is not _active:
            return
        try:
            selection = contextpick.picks()
        except Exception:
            return
        if not selection:
            return
        entry = selection[-1]
        try:
            doc = self.body.Document
            obj = entry.Object
            if not contextpick.in_front(doc) or obj.Document != doc or doc.getObject(obj.Name) is not obj:
                return
        except (RuntimeError, ReferenceError, AttributeError):
            return
        subs = [s for s in entry.SubElementNames if s]
        sub = subs[-1] if subs else ""
        pick = holeends.needs(self.spec.get("end"))
        try:
            tab = self.tabs.currentIndex()
        except RuntimeError:
            self._cleanup()         # the page went without accept or reject: the observer with it
            return
        if tab == 0 and pick and not self.spec.get("end_target") and (
                sub.startswith(pick) or (pick == "Face" and not sub and entry.Object.TypeId in holeends.PLANES)):
            # the End Condition's vertex or face, not the face the holes go on
            target = (entry.Object, sub)
            if self.hole is not None:
                # the part on screen is the hole's own result: the same face of the part before the hole
                from . import advends
                at = list(getattr(entry, "PickedPoints", []) or [])
                kind = advends.VERTEX if pick == "Vertex" else advends.SURFACE
                target = advends.picked(self.hole, kind, entry.Object.Name, sub, at[-1] if at else None)
                if target is None:
                    Gui.Selection.clearSelection()
                    self._creation_error("Pick a %s the part has before this hole." % ("vertex" if pick == "Vertex" else "face or plane"))
                    return
            self.spec["end_target"] = holeends.target_text(*target)
            self._picked_target = (self.spec["end_target"], target[0])
            self.cut_error.hide()
            remember(self.spec)
            Gui.Selection.clearSelection()
            self._load()
            self._queue_preview()
            return
        points = list(getattr(entry, "PickedPoints", []) or [])
        if tab == 1 and self.existing2d.isChecked():
            self._existing_pick(entry, sub, points)
            return
        if tab == 1 and not self.sketch3d.isChecked() and sub.startswith("Face") and points and \
                _placeable(entry.Object, sub) and \
                (not sketchstart._is_flat(entry.Object, sub) or contextpick.part() is not None):
            # SolidWorks: a click on a round face starts a 3D sketch, each hole square to the face where clicked.
            # So do flat faces of a part that is edited inside an assembly.
            self.sketch3d.setChecked(True)
        if tab == 1 and self.sketch3d.isChecked() and sub.startswith("Face"):
            if points:
                self.points3d.append((entry.Object, sub, App.Vector(points[0])))
                self.error.hide()
            else:
                self.error.setText("Click a point on the face (the tree gives no point).")
                self.error.show()
            Gui.Selection.clearSelection()
            self._show_points()
            return
        if sub.startswith("Face") and _placeable(entry.Object, sub):
            self.face = (entry.Object, sub)
            self.error.hide()
            self._note_face()
            try:
                from . import holewizard
                # In Positions a planar pick selects only the support, as it does
                # with a preselected face. Type still accepts a direct single hole.
                holewizard.note_click(entry.Object, sub, points[-1] if tab == 0 and points else None)
            except Exception as _fw_err:
                _fw_log("holespec.py:2405", _fw_err)
            if self.tabs.currentIndex() == 1:
                self._go(*self.face)
            return
        if self.tabs.currentIndex() == 1:
            Gui.Selection.clearSelection()
            self.error.setText("That is not flat. Pick a flat face.")
            self.error.show()

    def _go(self, obj, sub):
        # A queued Type OK can outlive its face selection or position mode.
        if (self.done or self is not _active or getattr(self, '_creating', False)
                or self.sketch3d.isChecked() or self.existing2d.isChecked()
                or not self.face or self.face[0] is not obj or self.face[1] != sub):
            return
        lacks = self._assembly_lacks()
        if lacks:
            self._creation_error("%s: not available for a hole in an assembly yet. Make this hole in the part, "
                                 "or choose another one on the Type tab." % lacks)
            return
        try:
            if not self._target_ready():
                return
            doc = obj.Document
            if not contextpick.in_front(doc) or doc.getObject(obj.Name) is not obj:
                return
            if doc.HasPendingTransaction:
                self._creation_error("Finish the current edit before choosing hole positions.")
                return
        except (ReferenceError, RuntimeError, AttributeError):
            self.face = None
            self._creation_error("Select a face on the current part.")
            return
        spec = dict(self.spec)
        remember(spec)
        self.done = True
        self._cleanup()
        Gui.Control.closeDialog()
        if self.on_positions is not None:
            self._defer(obj, lambda: self._target_ready() and self.on_positions(obj, sub, spec), require_idle=True)

    def _assembly_lacks(self):
        """The choice an assembly's own hole (asmfeature.wizard_tool) would leave out or make otherwise than a part's, or ""."""
        spec = self.spec
        if self.body is not None:
            return ""
        if spec.get("kind") in SLOT_KINDS or spec.get("kind") == "Tapered Tap":
            return spec["kind"]
        if spec.get("kind") == "Straight Tap" and thread_option(spec) == "remove":
            return "Remove thread"
        if spec.get("reverse"):
            return "Reverse direction"
        return spec["end"] if holeends.needs(spec.get("end")) else ""       # (its end would be flat, without the drill point)

    def _cleanup(self):
        global _active
        if self._preview_watch is not None:
            self._preview_watch.close()
        try:
            Gui.Selection.removeObserver(self.observer)
        except Exception as _fw_err:
            _fw_log("holespec.py:2428", _fw_err)
        if _active is self:
            _active = None

    # ----------------------------------------------------------- dialog
    def getStandardButtons(self):
        buttons = QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
        try:
            return int(buttons)
        except TypeError:
            return buttons.value

    def _preview_current(self):
        if not self.opened or self._preview_pending or self._preview_watch is None:
            return False
        try:
            tx = App.getActiveTransaction()
            return (tx is not None and self._preview_watch.snapshot == (tx, self.spec)
                    and self.hole.State == ["Up-to-date"] and self.hole.isValid())
        except Exception:
            return False

    def _creation_error(self, message):
        label = self.error if self.pages.currentIndex() == 1 else self.cut_error
        label.setText(message)
        label.show()

    def _make_selected(self, sketch, spec, points=None):
        # Keep the task panel available until the selected sketch has
        # produced a real cut. A valid Hole can still miss the stock.
        doc = sketch.Document
        if not contextpick.in_front(doc) or doc.HasPendingTransaction:
            self._creation_error("Finish the current edit before creating the hole.")
            return False
        if not sketch.GeometryCount:
            self._creation_error("Use Positions to add a hole center to this sketch.")
            return False
        try:
            hole = _create_cut(sketch, spec, points)
        except Exception as error:
            self._creation_error(str(error))
            return False
        if self.start is not None:
            self.start.made(hole)
        return True

    def accept(self):
        """OK uses the picked position when available. Otherwise ask for Positions."""
        if self.done:
            return True
        if self is not _active or getattr(self, "_creating", False):
            return False
        if self._take_typed() is False:
            return False
        if not self._target_ready():
            return False
        if self.hole is not None:
            if not self._edit_ready():
                return False
            if not self._preview_current() and not self._apply():
                return False
            if self.opened:
                self.hole.Document.commitTransaction()
                self.opened = False
            remember(dict(self.spec))
            self.done = True
            self._cleanup()
            Gui.Control.closeDialog()
            self._leave_edit()
            if self.session is not None:    # Positions was open on the way: one step with this page
                self.session.done()
            return True
        if self.existing2d.isChecked():
            source, spec, skip = self.existing, dict(self.spec), set(self.skipped())
            try:
                valid = (source is not None and _body_of(source) is self.body
                         and source.Placement == self._plane
                         and sketch_positions(source) == self._centers)
            except (AttributeError, ReferenceError, RuntimeError):
                valid = False
            if not valid:
                self.set_existing(None)
                self._creation_error("Select the current sketch and review the instances to skip.")
                return False
            points = [p for i, p in enumerate(self._centers) if i not in skip]
            if not points:
                self._creation_error("Leave at least one hole position selected.")
                return False
            self._creating = True
            try:
                if not self._make_selected(source, spec, points):
                    return False
            finally:
                self._creating = False
            remember(spec)
            self.done = True
            self._cleanup()
            Gui.Control.closeDialog()
            return True
        if self.sketch3d.isChecked():
            if not self.points3d:
                self._creation_error("Pick at least one point on a face for the 3D sketch.")
                return False
            return self._make_at_points(list(self.points3d))
        if self.sketch is not None:
            # SolidWorks: with a sketch selected first, OK makes the holes on its points.
            sketch, spec = self.sketch, dict(self.spec)
            options = self.position_options
            if options is not None:
                from . import holewizard
                if not holewizard._position_plan(sketch, options=options)[0]:
                    self.tabs.setCurrentIndex(1)
                    return False
            else:
                self._creating = True
                try:
                    if not self._make_selected(sketch, spec):
                        return False
                finally:
                    self._creating = False
            remember(spec)
            self.done = True
            self._cleanup()
            Gui.Control.closeDialog()
            if options is not None:
                holewizard.finish_from_type(sketch, spec, options)
            return True
        elif self.face is not None:
            from . import holewizard
            face = self.face
            if not sketchstart._is_flat(*face) or contextpick.part() is not None:
                # A round face: the hole goes in square to the face where it was clicked, else ask where
                point = holewizard.take_click(*face)
                if point is None or _body_of(face[0]) is not self.body:
                    self.tabs.setCurrentIndex(1)
                    return False
                if self._make_at_points([(*face, point)]):
                    Gui.Selection.clearSelection()
                    return True
                holewizard.note_click(*face, point)
                return False
            if (self.on_positions is holewizard.start_on_face and self.tabs.currentIndex() == 0
                    and self.spec["kind"] in KINDS):
                point = holewizard.type_pick(self.body, *face)
                if point is not None:
                    spec = dict(self.spec)
                    self._creating = True
                    try:
                        holewizard.make_at_pick(self.body, *face, point, spec)
                    except Exception as error:
                        holewizard.note_click(*face, point)
                        self._creation_error(str(error))
                        return False
                    finally:
                        self._creating = False
                    remember(spec)
                    self.done = True
                    self._cleanup()
                    Gui.Selection.clearSelection()
                    Gui.Control.closeDialog()
                    return True
            QtCore.QTimer.singleShot(0, lambda: self._go(*face))
        else:
            self.tabs.setCurrentIndex(1)
        return False

    def _make_at_points(self, points):
        """One hole square to the face at each (object, face, point); True when made."""
        spec = dict(self.spec)
        self._creating = True
        try:
            _create_batch(self.body, points, spec)
        except Exception as error:
            self._creation_error(str(error))
            return False
        finally:
            self._creating = False
        remember(spec)
        self.done = True
        self._cleanup()
        Gui.Control.closeDialog()
        return True

    def reject(self):
        if getattr(self, "_creating", False):
            return False
        if self.done:
            return True
        current = self is _active
        self.done = True
        self._cleanup()
        if self.hole is not None:
            owned = self._owns_edit()
            stale = self.opened and not owned
            if owned:
                self.hole.Document.abortTransaction()
                self.hole.Document.recompute()
            self.opened = False
            if current:
                Gui.Control.closeDialog()
                if not stale:
                    self._leave_edit()
                    if self.session is not None:
                        self.session.cancel()
            return True
        Gui.Control.closeDialog()
        if self.position_options is None and self.start is None:
            sketchstart.given_up(self.body)
        else:
            from . import holeposition
            sketch = self.sketch
            try:
                doc, name = sketch.Document, sketch.Name
            except (ReferenceError, RuntimeError, AttributeError):
                return True
            QtCore.QTimer.singleShot(0, lambda: holeposition.give_up(doc, name, sketch))
        return True


def active():
    return _active


def show(body, face=None, on_positions=None, sketch=None):
    panel = _new_page(body, face, on_positions, sketch=sketch)
    Gui.Control.showDialog(panel)
    _no_header(panel.form)
    return panel


def _no_header(form, tries=10):
    """SolidWorks' Hole Specification has the Type / Positions tabs right under OK and Cancel: the
    task box's own title bar (the page title again) is hidden."""
    try:
        group = form.parentWidget()
        while group is not None and not group.inherits("QSint::ActionGroup"):
            group = group.parentWidget()
    except RuntimeError as _fw_err:
        _fw_log("holespec.py:2532", _fw_err)
        return
    if group is None:
        if tries > 0:
            QtCore.QTimer.singleShot(100, lambda: _no_header(form, tries - 1))
        return
    for child in group.children():
        if isinstance(child, QtWidgets.QWidget) and child.inherits("QSint::TaskHeader"):
            child.hide()


def edits(hole):
    """True when Edit Feature on hole reopens the Hole Wizard (a hole it made)."""
    try:
        return hole.TypeId == "PartDesign::Hole" and enabled() and (stored(hole) is not None or openedhole.read(hole) is not None)
    except Exception:
        return False


def open_edit(hole):
    """Edit Feature on a slot or Legacy Hole (features of our own): True when the Hole Wizard made it, and then
    its page opens as soon as FreeCAD is done with the click. Another open page stays."""
    if stored(hole) is None or not enabled() or _body_of(hole) is None or Gui.Control.activeDialog():
        return False
    doc, name = hole.Document.Name, hole.Name

    def start():
        there = App.listDocuments().get(doc)
        feature = there.getObject(name) if there is not None else None
        if feature is not None and contextpick.in_front(there) and not Gui.Control.activeDialog():
            edit(feature)
    QtCore.QTimer.singleShot(0, start)
    return True


def _turn_slot(hole, spec, write):
    """The Positions tab turned the slot (Tab). Returns whether it did; write: the hole gets its new angle."""
    if spec.get("kind") not in holeslot.KINDS:
        return False
    angle = float(spec.get("slot_angle") or 0.0) % 360.0
    if write:
        hole.Angle = angle
        store(hole, dict(stored(hole) or spec, slot_angle=angle))
    return abs(float(hole.Angle) - angle) > 1e-9


def edit(hole):
    """Edit Feature on a Hole Wizard hole: the Type tab again, filled, OK changes the hole."""
    body = _body_of(hole)
    if body is None:
        return None
    if Gui.Control.activeDialog():
        Gui.Control.closeDialog()
    panel = _new_page(body, None, None, hole=hole)
    Gui.Control.showDialog(panel)
    _no_header(panel.form)
    return panel


try:                     # a suppressed Hole Wizard hole takes its cosmetic threads with it (holegroup.py)
    from . import holegroup as _holegroup
    _holegroup.watch()
except Exception as _fw_err:
    _fw_log("holespec.py:2557", _fw_err)
