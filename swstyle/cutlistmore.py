# SPDX-License-Identifier: LGPL-2.1-or-later
"""cutlistprops-050: the cut list properties SolidWorks has that FreeWorks' cut lists left out.

SolidWorks' cut list properties by cut list type (GoEngineer, "SOLIDWORKS Cut List Properties: Where Do
They Come From?", 2020):

- Structural Member (8): Length, Angle1, Angle2, Angle Direction, Angle Rotation, Material, Quantity,
  Total Length. wecutlist had all but Angle Direction and Angle Rotation.
- Sheet Metal (17): Bounding Box Length, Bounding Box Width, Sheet Metal Thickness, Bounding Box Area,
  Bounding Box Area-Blank, Cutting Length-Outer, Cutting Length-Inner, Cut outs, Bends, Bend Allowance,
  Material, Mass, Description, Bend Radius, Surface Treatment, Cost-Total Cost, Quantity. smcutlist had
  all but Bounding Box Area, Bounding Box Area-Blank, Description, Quantity and Cost-Total Cost.

With this on:

- each structural member cut list item also has ANGLE DIRECTION and ANGLE ROTATION (Cut List Properties
  rows and the "NAME@@@item@part" links and equations). For a member cut at both ends:
  ANGLE ROTATION is the angle, about the member's axis, between the directions the two end cuts lean
  (0: both cuts lean in one plane, as a picture-frame piece; 90: one leans sideways to the other);
  ANGLE DIRECTION is "Same" when the two cuts lean the same way along that plane (the cut faces are
  parallel: a parallelogram piece) and "Opposite" when they lean against each other (a trapezoid piece).
  A square end leaves both empty (Direction "", Rotation 0). Members that differ only in these are
  separate cut list items;
- each sheet metal cut list item (Sheet<N>) also has Bounding Box Area (length x width of the flat's
  bounding box), Bounding Box Area-Blank (the part of that box the flat does not fill: the box area minus
  the flat's area, as GoEngineer describes it), Description (typed in and kept, as Surface Treatment) and
  Quantity (1: one sheet metal body per item).
Cost-Total Cost comes from SolidWorks Costing, which FreeWorks has not got: not added (no dead field).

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/CutListMoreProps (bool, at the next
cut list update).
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

import FreeCAD as App

PARAM = "CutListMoreProps"
SQUARE = 0.05                   # degrees: an end cut closer to square than this has no lean

# structural member items: (SolidWorks name, item property, kind for Cut List Properties)
MEMBER = (("ANGLE DIRECTION", "AngleDirection", "Text"), ("ANGLE ROTATION", "AngleRotation", "Number"))
# sheet metal items: (SolidWorks name, item property, FreeCAD property type, typed in by the user)
SHEET = (("Bounding Box Area", "BoundingBoxArea", "App::PropertyFloat", False),
         ("Bounding Box Area-Blank", "BoundingBoxAreaBlank", "App::PropertyFloat", False),
         ("Description", "Description", "App::PropertyString", True),
         ("Quantity", "Quantity", "App::PropertyInteger", False))


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


# ---------------------------------------------------------------- structural members
def _lean(n, u):
    """The direction an end cut leans: its outward normal n less its part along the axis u, unit;
    None for a square cut."""
    along = n.dot(u)
    side = App.Vector(n.x - u.x * along, n.y - u.y * along, n.z - u.z * along)
    if side.Length < math.sin(math.radians(SQUARE)):
        return None
    return side.normalize()


def angle_extras(n1, n2, u):
    """(ANGLE DIRECTION, ANGLE ROTATION) from the outward normals of the two end cuts and the axis."""
    a, b = _lean(n1, u), _lean(n2, u)
    if a is None or b is None:
        return "", 0.0
    c = max(-1.0, min(1.0, a.dot(b)))
    rotation = round(math.degrees(math.acos(abs(c))), 2)
    if rotation >= 90.0 - 1e-6:
        return "", 90.0             # leaning sideways to each other: no same or opposite
    return ("Same" if c < 0 else "Opposite"), rotation


def member_extras(shape, u):
    """{AngleDirection, AngleRotation} of a member body (wecutlist.member_data's end faces), else {}."""
    try:
        ends = [f for f in shape.Faces if f.Surface.TypeId == "Part::GeomPlane"
                and abs(f.normalAt(0, 0).dot(u)) > 0.3]
        if len(ends) < 2:
            return {"AngleDirection": "", "AngleRotation": 0.0}
        lo = min(ends, key=lambda f: f.CenterOfMass.dot(u))
        hi = max(ends, key=lambda f: f.CenterOfMass.dot(u))
        n1, n2 = _outward(shape, lo), _outward(shape, hi)
        d, r = angle_extras(n1, n2, u)
        return {"AngleDirection": d, "AngleRotation": r}
    except Exception as _fw_err:
        _fw_log("cutlistmore.py:member", _fw_err)
        return {}


def _outward(shape, face):
    """The face's normal pointing out of the solid."""
    n = face.normalAt(0, 0)
    try:
        c = face.CenterOfMass
        probe = App.Vector(c.x + n.x * 1e-3, c.y + n.y * 1e-3, c.z + n.z * 1e-3)
        if shape.isInside(probe, 1e-6, False):
            n = App.Vector(-n.x, -n.y, -n.z)
    except Exception as _fw_err:
        _fw_log("cutlistmore.py:outward", _fw_err)
    return n


def member_key(props):
    """What member_data adds to its grouping key while on."""
    return (props.get("AngleDirection", ""), props.get("AngleRotation", 0.0))


def ensure_member_item(item):
    for _name, prop, kind in MEMBER:
        if prop not in item.PropertiesList:
            t = "App::PropertyString" if kind == "Text" else "App::PropertyFloat"
            item.addProperty(t, prop, "Cut List", _name)
            item.setEditorMode(prop, 1)


def set_member_item(item, props):
    """wecutlist.update: the item gets the values (a merged chain or a plate: empty / 0)."""
    if not enabled():
        return
    ensure_member_item(item)
    item.AngleDirection = str(props.get("AngleDirection", "") or "")
    item.AngleRotation = float(props.get("AngleRotation", 0.0) or 0.0)


def member_names():
    """Extra linked rows for Cut List Properties: [(NAME, kind)] while on."""
    return [(n, k) for n, _p, k in MEMBER] if enabled() else []


def member_props():
    """Extra (NAME, item property) pairs for links and equations while on."""
    return [(n, p) for n, p, _k in MEMBER] if enabled() else []


# ---------------------------------------------------------------- sheet metal
def sheet_props():
    """Extra sheet metal property names (in SolidWorks' list order) while on."""
    return [n for n, _p, _t, _u in SHEET] if enabled() else []


def sheet_typed():
    return {n for n, _p, _t, typed in SHEET if typed}


def sheet_prop_name(name):
    return next((p for n, p, _t, _u in SHEET if n == name), None)


def ensure_sheet_item(item):
    for name, prop, kind, typed in SHEET:
        if prop not in item.PropertiesList:
            item.addProperty(kind, prop, "Cut List", name)
            if not typed:
                item.setEditorMode(prop, 1)


def sheet_extras(length, width, flat_area):
    """{name: value} for the flat: Bounding Box Area and Bounding Box Area-Blank (box minus flat), Quantity."""
    box = float(length) * float(width)
    return {"Bounding Box Area": round(box, 4),
            "Bounding Box Area-Blank": round(max(0.0, box - float(flat_area)), 4),
            "Quantity": 1}
