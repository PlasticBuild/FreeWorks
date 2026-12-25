# SPDX-License-Identifier: LGPL-2.1-or-later
"""Mass Properties report in the SolidWorks layout, computed from Part shapes.

FreeCAD keeps lengths in millimetres and its inertia matrices per unit
density about each solid's own centre of mass, so the totals here combine
solids with the parallel axis theorem and scale by one density.

While the box is open the graphics area shows the principal axes of inertia (Ix, Iy, Iz) at the
centre of mass, with a purple ball for the centre, as SolidWorks does. Options... has SolidWorks'
Use custom settings: Length, Mass and Per unit volume one by one, decimals, scientific notation, and
the Accuracy level (the highest measures the exact shapes, lower ones a faceted copy, faster).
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
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets

from . import paths
from .widgets import ui_font

DEFAULT_DENSITY = 1000.0   # kg/m^3, SolidWorks' density when no material is set
INCLUDE_HIDDEN = False     # Include hidden bodies/components (the dialog's check box)


def _mass_sw():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("MassDialogSW", True)
    except Exception:
        return True
OVERRIDE_META = "SWMassOverride"

# SolidWorks unit systems: (length unit, its size in mm, plural name, mass unit, its size in g, plural name)
SYSTEMS = {
    "MMGS": ("mm", 1.0, "millimeters", "g", 1.0, "grams"),
    "CGS": ("cm", 10.0, "centimeters", "g", 1.0, "grams"),
    "MKS": ("m", 1000.0, "meters", "kg", 1000.0, "kilograms"),
    "IPS": ("in", 25.4, "inches", "lb", 453.59237, "pounds"),
}
SINGULAR = {"millimeters": "millimeter", "centimeters": "centimeter", "meters": "meter", "inches": "inch",
            "feet": "foot", "grams": "gram", "kilograms": "kilogram", "pounds": "pound"}
# Options > Use custom settings: Length, Mass and Per unit volume one by one, as in SolidWorks
LENGTHS = {"Millimeters": ("mm", 1.0, "millimeters"), "Centimeters": ("cm", 10.0, "centimeters"),
           "Meters": ("m", 1000.0, "meters"), "Inches": ("in", 25.4, "inches"), "Feet": ("ft", 304.8, "feet")}
MASSES = {"Grams": ("g", 1.0, "grams"), "Kilograms": ("kg", 1000.0, "kilograms"), "Pounds": ("lb", 453.59237, "pounds")}
VOLUMES = {"millimeters^3": ("mm", 1.0, "millimeter"), "centimeters^3": ("cm", 10.0, "centimeter"),
           "meters^3": ("m", 1000.0, "meter"), "inches^3": ("in", 25.4, "inch"), "feet^3": ("ft", 304.8, "foot")}
SYSTEM_PARTS = {"MMGS": ("Millimeters", "Grams", "millimeters^3"), "CGS": ("Centimeters", "Grams", "centimeters^3"),
                "MKS": ("Meters", "Kilograms", "meters^3"), "IPS": ("Inches", "Pounds", "inches^3")}


def custom_system():
    """SYSTEMS["Custom"] from the Options box's Length and Mass (Use custom settings)."""
    p = paths.params()
    base = SYSTEM_PARTS.get(p.GetString("MassUnits", "") or unit_system(), SYSTEM_PARTS["MMGS"])
    length = LENGTHS.get(p.GetString("MassLength", base[0]), LENGTHS[base[0]])
    mass = MASSES.get(p.GetString("MassMass", base[1]), MASSES[base[1]])
    SYSTEMS["Custom"] = (length[0], length[1], length[2], mass[0], mass[1], mass[2])
    return "Custom"


def per_volume():
    """(singular unit name, size in mm) the density is written per: Options > Per unit volume."""
    p = paths.params()
    if p.GetBool("MassCustomUnits", False) and p.GetString("MassVolume", "") in VOLUMES:
        v = VOLUMES[p.GetString("MassVolume")]
        return v[2], v[1]
    return None


def unit_system():
    """The document's unit system the SolidWorks way (MMGS, IPS...), from FreeCAD's schema."""
    try:
        from . import chrome
        names = chrome.schemas()
        index = chrome.current_schema()
        if 0 <= index < len(names):
            label = chrome.schema_label(*names[index])
            if label in SYSTEMS:
                return label
    except Exception as _fw_err:
        _fw_log("massprops.py:89", _fw_err)
    return "MMGS"


def report_system():
    """The report's unit system: the one Options... set (Use custom settings), else Document Properties > Units >
    Mass/Section Properties (Length, Mass), which is the document's own system until it is set apart."""
    p = paths.params()
    if p.GetBool("MassCustomUnits", False):
        if p.GetString("MassLength", "") or p.GetString("MassMass", ""):
            return custom_system()
        if p.GetString("MassUnits", "") in SYSTEMS:
            return p.GetString("MassUnits", "")
    return _document_system()


def _document_system():
    system = unit_system()
    try:
        from . import unitspage
        length, mass, _ld, _md = unitspage.mass_units(App.ActiveDocument)
        length, mass = length.capitalize(), mass.capitalize()
        if (length, mass) != SYSTEM_PARTS.get(system, ("", ""))[:2] and length in LENGTHS and mass in MASSES:
            l, m = LENGTHS[length], MASSES[mass]
            SYSTEMS["Custom"] = (l[0], l[1], l[2], m[0], m[1], m[2])
            return "Custom"
    except Exception as _fw_err:
        _fw_log("massprops.py:units page", _fw_err)
    return system


def report_settings():
    # Options can override the part's Mass/Section Properties. Two
    # different length/mass combinations can both be called Custom.
    p = paths.params()
    custom = p.GetBool("MassCustomUnits", False)
    system = report_system()
    places = p.GetInt("MassDecimals", 2) if custom else units_page_decimals()
    return (places, custom and p.GetBool("MassScientific", False),
            p.GetBool("MassNegativeTensor", False), system, SYSTEMS[system], per_volume())


def units_page_decimals():
    """Document Properties > Units > Mass/Section Properties decimals (the report's, until Options... sets its own)."""
    try:
        from . import unitspage
        return unitspage.mass_units(App.ActiveDocument)[3]
    except Exception:
        return 2


def _solids_of(obj):
    shape = getattr(obj, "Shape", None)
    if shape is None or shape.isNull():
        return []
    try:
        return list(shape.Solids)
    except Exception as _fw_err:
        _fw_log("massprops.py:112", _fw_err)
        return []


# Include hidden bodies/components counts the bodies and components the user hid, as SolidWorks; FreeCAD's
# hidden helper copies of other shapes (binders) are not bodies. Mod/FreeWorks MassHiddenUserBodiesOnly.
HELPER_TYPES = ("PartDesign::SubShapeBinder", "PartDesign::ShapeBinder", "Part::SubShapeBinder")


def _helper_copy(obj):
    try:
        if not App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("MassHiddenUserBodiesOnly", True):
            return False
    except Exception:
        pass
    return getattr(obj, "TypeId", "") in HELPER_TYPES


class _Placed:
    """A picked item with its shape where it sits (in a moved body, or inside a subassembly); the rest is the item's."""

    def __init__(self, item, shape):
        self._item, self.Shape = item, shape

    def __getattr__(self, name):
        return getattr(self._item, name)


def _item_at(root, sub):
    """(path, item) a pick stands for: the component of an assembly it lies on (the innermost), else the picked object.
    Without the path FreeCAD names a component's feature in its own file: the mass came out with the center at the
    part's origin, and with the assembly's density instead of the part's material."""
    from . import asmmenu
    path = [p for p in sub.split(".")[:-1] if not p.startswith(";")]
    chain = [root.getSubObject(".".join(path[:i + 1]) + ".", retType=1) for i in range(len(path))]
    comps = [i for i, o in enumerate(chain) if asmmenu.is_component(o) or asmmenu.inner_source(o) is not None]
    if comps:
        path, chain = path[:comps[-1] + 1], chain[:comps[-1] + 1]
    elif sub.rpartition(".")[2]:        # a face or an edge stands for its body, which can have a material of its own
        if root.TypeId == "PartDesign::Body":
            return "", root
        last = max((i for i, o in enumerate(chain) if getattr(o, "TypeId", "") == "PartDesign::Body"), default=len(chain))
        path, chain = path[:last + 1], chain[:last + 1]
    if not chain:
        return "", root
    path, item = ".".join(path) + ".", chain[-1]
    own, place = getattr(item, "Shape", None), root.getSubObject(path, retType=3)
    if own is None or own.isNull() or place is None or place.isSame(own.Placement, 1e-9):
        return path, item
    shape = own.copy()          # (getSubObject gives no shape for a part of several bodies)
    shape.Placement = place
    return path, _Placed(item, shape)


def _picked_items():
    """[(document name, object name, sub-element, item)] of what is picked."""
    return [(sel.DocumentName, sel.ObjectName, sub) + (_item_at(sel.Object, sub)[1],)
            for sel in Gui.Selection.getSelectionEx("", 0) for sub in sel.SubElementNames or [""]]


def _targets():
    """Selected objects, else every visible top-level body or solid in the document."""
    doc = App.ActiveDocument
    if doc is None:
        return [], "No document"
    picked = {}
    for sel in Gui.Selection.getSelectionEx("", 0):
        for sub in sel.SubElementNames or [""]:
            path, obj = _item_at(sel.Object, sub)
            if (sel.ObjectName, path) not in picked and _solids_of(obj):
                picked[sel.ObjectName, path] = obj
    if picked:
        return list(picked.values()), "Selected items"
    from . import emptybody, evaluate
    from . import wesuppress
    objs, kept = [], wesuppress.bodies(doc)
    for obj in doc.Objects:
        if obj.TypeId == "App::Part" or obj.Name in kept:
            continue            # what a Part container holds is counted itself, each with its own material
        try:
            inside = evaluate.part_containers(obj)
            if inside and (evaluate.in_an_assembly(inside) or
                           not INCLUDE_HIDDEN and not all(box.Visibility for box in inside)):
                continue
            if emptybody.in_one(obj) or any(not _helper_copy(p) for p in evaluate.made_of(obj)):
                continue
            vo = getattr(obj, "ViewObject", None)
            if vo is not None and not vo.Visibility:
                if not INCLUDE_HIDDEN:
                    continue
                if _helper_copy(obj):
                    continue    # a hidden binder copy is not a body the user hid (SolidWorks' hidden bodies)
        except Exception:
            continue
        if getattr(obj, "FwWeldBead", "") or type(getattr(obj, "Proxy", None)).__name__ == "WeldBead":
            continue        # weld beads are counted only with Show weld bead mass, as in SolidWorks
        if _solids_of(obj):
            objs.append(_in_place(obj, inside))
    return objs, doc.Label


def _in_place(obj, containers):
    """obj where its Part containers put it."""
    if all(box.Placement.isIdentity(1e-12) for box in containers):
        return obj
    shape = obj.Shape.copy()
    for box in containers:
        shape.Placement = box.Placement.multiply(shape.Placement)
    return _Placed(obj, shape)


def _jacobi(m):
    """Eigenvalues and eigenvectors (columns) of a symmetric 3 x 3 matrix."""
    a = [row[:] for row in m]
    v = [[1.0 if i == j else 0.0 for j in range(3)] for i in range(3)]
    for _ in range(50):
        p, q, big = 0, 1, abs(a[0][1])
        for i, j in ((0, 2), (1, 2)):
            if abs(a[i][j]) > big:
                p, q, big = i, j, abs(a[i][j])
        if big < 1e-12 * max(1.0, abs(a[0][0]) + abs(a[1][1]) + abs(a[2][2])):
            break
        theta = (a[q][q] - a[p][p]) / (2.0 * a[p][q])
        t = (1.0 if theta >= 0 else -1.0) / (abs(theta) + math.sqrt(theta * theta + 1.0))
        c = 1.0 / math.sqrt(t * t + 1.0)
        s = t * c
        for k in range(3):
            akp, akq = a[k][p], a[k][q]
            a[k][p], a[k][q] = c * akp - s * akq, s * akp + c * akq
        for k in range(3):
            apk, aqk = a[p][k], a[q][k]
            a[p][k], a[q][k] = c * apk - s * aqk, s * apk + c * aqk
        for k in range(3):
            vkp, vkq = v[k][p], v[k][q]
            v[k][p], v[k][q] = c * vkp - s * vkq, s * vkp + c * vkq
    pairs = sorted(((a[i][i], [v[0][i], v[1][i], v[2][i]]) for i in range(3)), key=lambda x: x[0])
    return pairs


# ---- materials assigned to bodies (SolidWorks: right-click a solid body > Material)
BODY_MATERIAL, BODY_DENSITY = "FwBodyMaterial", "FwBodyDensity"


def body_material(obj):
    """(material name, kg/m^3) given to this body itself, or (None, None): the part's material applies."""
    name = getattr(obj, BODY_MATERIAL, "") or ""
    value = float(getattr(obj, BODY_DENSITY, 0.0) or 0.0)
    return (name, value) if name and value > 0 else (None, None)


def set_body_material(obj, name, value=None):
    """Gives one body its own material ("" goes back to the part's material), in one Undo step."""
    if name and value is None:
        from . import material
        value = material.known_density(name)
        if not value:
            raise ValueError("No density known for %s" % name)
    doc = obj.Document
    doc.openTransaction("Edit Material")
    try:
        put_body_material(obj, name, value)
    finally:
        doc.commitTransaction()
    return body_material(obj)


def put_body_material(obj, name, value):
    for prop, kind in ((BODY_MATERIAL, "App::PropertyString"), (BODY_DENSITY, "App::PropertyFloat")):
        if prop not in obj.PropertiesList:
            obj.addProperty(kind, prop, "Material", "The body's own material (Mass Properties)")
    setattr(obj, BODY_MATERIAL, name or "")
    setattr(obj, BODY_DENSITY, float(value or 0.0))


def _weighed(objs):
    try:
        from . import asmevaluate
        return asmevaluate.weighed(objs)
    except Exception as _fw_err:
        _fw_log("massprops.py:weighed", _fw_err)
        return objs


def assigned(objs, density, part_name=None):
    """[(body label, material name, kg/m^3, volume mm^3)] for each measured body."""
    from . import exactmass
    out = []
    for obj in _weighed(objs):
        name, value = body_material(obj)
        vol = sum(exactmass.of(s).Volume for s in _solids_of(obj))
        out.append((obj.Label, name or part_name or "(part density)", value or density, vol))
    return out


def edit_body_material(obj):
    """SolidWorks' body Material > Edit Material: the Material dialog, applying to this body (every library
    and the user's custom materials). The quick list below stays as the fallback."""
    try:
        from . import materialdlg
        dlg = materialdlg.edit(body=obj)
        if dlg is not None:
            return dlg
    except Exception as error:
        App.Console.PrintLog("FreeCAD: body material dialog: %s\n" % error)
    from . import material
    names = ["(use the part's material)"] + [n for _f, n, _v in material.COMMON]
    now = body_material(obj)[0]
    pick, ok = QtWidgets.QInputDialog.getItem(Gui.getMainWindow(), "Material", "Material of %s:" % obj.Label,
                                              names, names.index(now) if now in names else 0, False)
    if not ok:
        return None
    return set_body_material(obj, "" if pick == names[0] else pick)


# Options > Accuracy level: Lower (faster) ... Higher (slower). The highest level measures the exact
# shapes; the lower ones measure a faceted copy (deflection = this fraction of the solid's size),
# so curved parts read a little less, quicker, as in SolidWorks.
ACCURACY_LEVELS = 5
DEFLECTION = {1: 0.03, 2: 0.01, 3: 0.003, 4: 0.0008}
ANGLE = {1: 0.6, 2: 0.3, 3: 0.12, 4: 0.05}     # radians between facets


def accuracy():
    return max(1, min(ACCURACY_LEVELS, paths.params().GetInt("MassAccuracy", ACCURACY_LEVELS)))


def faceted(solid, level=None):
    """The solid itself at the highest accuracy, else a copy made of flat triangles."""
    level = accuracy() if level is None else level
    if level >= ACCURACY_LEVELS:
        return solid
    if all(f.Surface.__class__.__name__ == "Plane" for f in solid.Faces):
        return solid            # flat faces only: the facets are the faces
    try:
        import Part
        import MeshPart
        mesh = MeshPart.meshFromShape(Shape=solid, LinearDeflection=max(1e-4, solid.BoundBox.DiagonalLength * DEFLECTION[level]),
                                      AngularDeflection=ANGLE[level], Relative=False)
        points, triangles = mesh.Topology
        faces = []
        for a, b, c in triangles:
            try:
                faces.append(Part.Face(Part.makePolygon([points[a], points[b], points[c], points[a]])))
            except Exception:
                continue
        shell = Part.makeShell(faces)
        out = Part.makeSolid(shell)
        if out.Volume < 0:
            out.reverse()
        return out if abs(out.Volume) > 0 else solid
    except Exception:
        return solid


def compute(objs, density):
    """Totals in g, mm, mm^2, mm^3 and g*mm^2 for the solids of objs. A body with its own material
    (body_material) weighs with its own density; the rest use density (kg/m^3)."""
    from . import exactmass
    pairs = []
    for obj in _weighed(objs):
        own = body_material(obj)[1] if obj is not None else None
        pairs += [(exactmass.of(faceted(s)), (own or density) * 1e-6) for s in _solids_of(obj)]
    if not pairs:
        return None
    solids = [s for s, _ in pairs]
    # Each access to an OCC volume or centroid can integrate the solid.
    # Keep those values only for this calculation, never across edits.
    volumes = [s.Volume for s in solids]
    volume = sum(volumes)
    area = sum(s.Area for s in solids)
    if volume <= 0:
        return None
    centers = [s.CenterOfMass for s in solids]
    mass = sum(v * g for v, (_, g) in zip(volumes, pairs))
    cx = cy = cz = 0.0
    for c, v, (_, g) in zip(centers, volumes, pairs):
        w = v * g
        cx += c.x * w
        cy += c.y * w
        cz += c.z * w
    cx, cy, cz = cx / mass, cy / mass, cz / mass
    inertia = [[0.0] * 3 for _ in range(3)]
    for c, v, (s, g) in zip(centers, volumes, pairs):
        m = s.MatrixOfInertia
        local = [[m.A11, m.A12, m.A13], [m.A21, m.A22, m.A23], [m.A31, m.A32, m.A33]]
        d = (c.x - cx, c.y - cy, c.z - cz)
        d2 = d[0] ** 2 + d[1] ** 2 + d[2] ** 2
        for i in range(3):
            for j in range(3):
                inertia[i][j] += (local[i][j] + v * ((d2 if i == j else 0.0) - d[i] * d[j])) * g
    origin = [[0.0] * 3 for _ in range(3)]
    c = (cx, cy, cz)
    c2 = cx * cx + cy * cy + cz * cz
    for i in range(3):
        for j in range(3):
            origin[i][j] = inertia[i][j] + mass * ((c2 if i == j else 0.0) - c[i] * c[j])
    return {"solids": len(solids), "volume": volume, "area": area, "mass": mass, "center": c,
            "inertia": inertia, "origin": origin, "principal": _jacobi(inertia)}


def _matmul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def _transpose(a):
    return [[a[j][i] for j in range(3)] for i in range(3)]


def _at_point(inertia, mass, c):
    """Inertia about a point at -c from the centre of mass (parallel axis theorem, OCC signs)."""
    c2 = c[0] ** 2 + c[1] ** 2 + c[2] ** 2
    return [[inertia[i][j] + mass * ((c2 if i == j else 0.0) - c[i] * c[j]) for j in range(3)] for i in range(3)]


def overrides(doc, config=None):
    """The part's Override Mass Properties: {"mass": g, "center": [x, y, z] mm,
    "inertia": [[Lxx, Lxy, Lxz], ...] g*mm^2 positive notation}; missing keys are not overridden."""
    import json
    if doc is None:
        return {}
    meta = doc.Meta or {}
    key = _override_key(doc, config)
    try:
        out = json.loads(meta.get(key, meta.get(OVERRIDE_META, "")) or "{}")
    except Exception:
        return {}
    # SolidWorks: a centre of mass typed "As defined in" a coordinate system stays at those values in it, so it
    # follows when that coordinate system moves (mpcs-fix01); the global point is the fallback when it is gone
    # the coordinate system by its object name (a rename keeps it, mpcs-fix02), by label for files saved before
    local, label = out.get("center_local"), out.get("center_frame")
    if local and (label or out.get("center_frame_name")):
        place = _frame_placement(doc, out.get("center_frame_name"), label)
        if place is not None:
            p = place.multVec(App.Vector(*[float(x) for x in local]))
            out["center"] = [p.x, p.y, p.z]
    return out


def _override_key(doc, config=None):
    """SolidWorks keeps Override Mass Properties for each configuration."""
    from . import fileprops
    return OVERRIDE_META + "@" + (config or fileprops.active_configuration(doc))


def set_overrides(doc, values, configs=None):
    """configs: the configurations it applies to (Apply changes to); None: the one shown."""
    import json
    meta = dict(doc.Meta or {})
    keys = [_override_key(doc, c) for c in configs] if configs else [_override_key(doc)]
    legacy = meta.pop(OVERRIDE_META, None)
    if legacy is not None:                   # an older file's one set: kept by every configuration
        try:
            from . import configmanager
            t = configmanager.table(doc)
            for name in (t.names() if t is not None else []):
                meta.setdefault(OVERRIDE_META + "@" + name, legacy)
        except Exception as _fw_err:
            App.Console.PrintLog("FreeCAD: Override Mass Properties: %s\n" % _fw_err)
    for key in keys:
        if values:
            meta[key] = json.dumps(values)
        else:
            meta.pop(key, None)
    doc.Meta = meta
    # rgdeep: the part's Center of Mass point takes the overridden centre of mass (and goes back when cleared)
    for o in doc.Objects:
        if type(getattr(o, "Proxy", None)).__name__ == "CenterOfMass":
            try:
                o.touch()
            except Exception as _fw_err:
                _fw_log("massprops.py:com-touch", _fw_err)


def adjust(r, over=None, frame=None):
    """Applies SolidWorks' Override Mass Properties and 'Report coordinate values relative to'.

    frame: the output coordinate system's global Placement, or None for the part origin."""
    if r is None:
        return None
    r = dict(r)
    over = over or {}
    marks = set()
    if over.get("mass"):
        k = float(over["mass"]) / r["mass"]
        r["mass"] = float(over["mass"])
        r["inertia"] = [[x * k for x in row] for row in r["inertia"]]
        marks.add("mass")
    if over.get("center"):
        r["center"] = tuple(float(x) for x in over["center"])
        marks.add("center")
    if over.get("inertia"):
        m = over["inertia"]
        r["inertia"] = [[float(m[i][j]) if i == j else -float(m[i][j]) for j in range(3)] for i in range(3)]
        marks.add("inertia")
    c = r["center"]
    inertia = r["inertia"]
    if frame is not None:
        inv = frame.inverse()
        p = inv.multVec(App.Vector(*c))
        c = (p.x, p.y, p.z)
        rot = frame.Rotation
        axes = [rot.multVec(App.Vector(*v)) for v in ((1, 0, 0), (0, 1, 0), (0, 0, 1))]
        R = [[axes[j][i] for j in range(3)] for i in range(3)]     # columns: the frame's axes
        inertia = _matmul(_transpose(R), _matmul(inertia, R))
    r["center"] = c
    r["inertia"] = inertia
    r["origin"] = _at_point(inertia, r["mass"], c)
    r["principal"] = _jacobi(inertia)
    r["marks"] = marks
    return r


def _is_frame(o):
    """A coordinate system: a body's, a part's own (Part::LocalCoordinateSystem, made outside a body) or ours."""
    try:
        if o.TypeId == "App::Origin" or o.isDerivedFrom("App::Origin"):
            return False        # the part's origin is -- default --, not one more system
        if o.TypeId == "PartDesign::CoordinateSystem" or o.isDerivedFrom("App::LocalCoordinateSystem"):
            return True
    except Exception as _fw_err:
        _fw_log("massprops.py:is-frame", _fw_err)
    return getattr(getattr(o, "Proxy", None), "Type", None) == "SWStyle::CoordinateSystem"


def _frame_object(doc, name=None, label=None):
    """The coordinate system an override was typed in: by its Name, else (older files) by its Label."""
    if doc is None:
        return None
    o = doc.getObject(name) if name else None
    if o is not None and _is_frame(o):
        return o
    if name:
        return None         # that system was deleted: another one taking its label is not it
    for o in doc.Objects:
        if o.Label == label and _is_frame(o):
            return o
    return None


def _frame_placement(doc, name=None, label=None):
    o = _frame_object(doc, name, label)
    if o is None:
        return None
    try:
        return o.getGlobalPlacement()
    except Exception:
        return o.Placement


def frames(doc):
    """[(label, global Placement)] of the coordinate systems 'Report coordinate values relative to'
    offers after -- default --."""
    out = []
    for o in (doc.Objects if doc is not None else []):
        if _is_frame(o):
            try:
                out.append((o.Label, o.getGlobalPlacement()))
            except Exception:
                out.append((o.Label, o.Placement))
    return out


def _positive(tensor, negative):
    """Inertia tensor (negative products, as OCC returns it) in SolidWorks' positive notation; Options... >
    Inertia Tensor > Negative Tensor Notation keeps OCC's signs."""
    if negative:
        return [[tensor[i][j] for j in range(3)] for i in range(3)]
    return [[tensor[i][j] if i == j else -tensor[i][j] for j in range(3)] for i in range(3)]


def set_report_text(box, text):
    """Align both inertia matrices without changing the tab-separated copy."""
    cells = []
    for row in text.splitlines():
        if row.startswith(("\tL", "\tI")) and row.count("\t") == 3:
            cells.extend(row.split("\t")[1:])
    if cells:
        metrics = box.fontMetrics()
        width = max(metrics.horizontalAdvance(cell) for cell in cells) + metrics.horizontalAdvance("000")
        first = max(36, metrics.horizontalAdvance("0000"))
        doc = box.document()
        option = doc.defaultTextOption()
        tabs = [first, first + width, first + 2 * width]
        if option.tabArray() != tabs:
            option.setTabArray(tabs)
            doc.setDefaultTextOption(option)
    box.setPlainText(text)


def _fmt(value, places=None, scientific=None):
    """The number as the report prints it; a value that rounds to zero prints 0.00, never -0.00 (SolidWorks)."""
    out = _fmt_raw(value, places, scientific)
    if out.startswith("-") and not any(c in "123456789" for c in out.split("e")[0]):
        out = out[1:]
    return out


def _fmt_raw(value, places=None, scientific=None):
    if places is None or scientific is None:
        decimals, use_scientific = report_settings()[:2]
        if places is None:
            places = decimals
        if scientific is None:
            scientific = use_scientific
    if scientific:
        return "%.*e" % (places, value)
    try:
        # Document Properties > Units: with "Only apply rounding method to dimensions" off, the
        # Decimal rounding method rounds the mass properties too
        from . import optionspages, docstyle
        doc = App.ActiveDocument
        if not optionspages.doc_value(doc, "Units", "Only apply rounding method to dimensions", True):
            return docstyle.rounded(value, places, docstyle.rounding(doc))
    except Exception as _fw_err:
        _fw_log("massprops.py:418", _fw_err)
    return "%.*f" % (places, value)


def weld_beads(doc):
    """The weld bead solids of a part (Weld Bead features) or an assembly (assembly Weld Beads)."""
    return [s for o in _weld_bead_objects(doc) for s in o.Shape.Solids]


def _weld_length(doc):
    """The length of all weld beads in mm, along the welded edges."""
    from . import weweld
    return sum(float(getattr(o, "TotalLength", 0.0)) or sum(weweld._bead_length(s) for s in o.Shape.Solids)
               for o in _weld_bead_objects(doc))


def _weld_bead_objects(doc):
    out = []
    for o in (doc.Objects if doc is not None else []):
        shape = None
        try:
            from . import weweld
            if weweld.is_weld_bead(o):
                shape = o.Shape
        except Exception as _fw_err:
            _fw_log("massprops.py:437", _fw_err)
        if shape is None and hasattr(o, "FwWeldBead") and getattr(o, "FwWeldBead", ""):
            shape = o.Shape
        if shape is not None and not shape.isNull():
            out.append(o)
    return out


def bead_weight(doc):
    """Document Properties > Weldments > Weld bead: None for mass from the bead volume, or the mass per unit
    length in kg/m."""
    try:
        from . import optionspages
        how = str(optionspages.doc_value(doc, "Weldments", "Bead weight", "Mass from bead volume"))
        if how not in ("Mass per unit length", "Length"):
            return None
        return max(0.0, float(optionspages.doc_value(doc, "Weldments", "Mass per unit length (kg/m)", 0.25)))
    except Exception:
        return None


def weld_mass(doc, density):
    """Weld bead mass in grams: bead volume x density (kg/m^3), or bead length x the document's mass per
    unit length (Bead weight)."""
    per = bead_weight(doc)
    if per is not None:
        return _weld_length(doc) * per          # mm x kg/m = g
    from . import exactmass         # (FreeCAD's own number for a bead round an oval edge is up to a quarter off)
    return sum(exactmass.volume(s) for s in weld_beads(doc)) * density * 1e-6


def _configuration(objs):
    """The configuration measured: the part's active one (SolidWorks), Default without a table."""
    try:
        from . import fileprops
        return fileprops.active_configuration(objs[0].Document) or "Default"
    except Exception:
        return "Default"


def report(objs, label, density, system=None, over=None, frame=None, frame_label=None, weld=None, part_name=None):
    result = adjust(compute(objs, density), over, frame)
    return _report(result, objs, label, density, system, frame_label, weld, part_name)


def _report(result, objs, label, density, system=None, frame_label=None, weld=None, part_name=None, settings=None):
    if result is None:
        return "There are no solid bodies to measure.\n\nSelect a body or make one visible, then press Recalculate."
    # Direct reports can run before the first dialog opens or after
    # switching documents. Use a single set of options for every row.
    places, scientific, negative, _, units, volume = settings or report_settings()
    _, mm, length, _, g, mass = SYSTEMS[system] if system else units
    one_length, one_mass = SINGULAR[length], SINGULAR[mass]
    vol_name, vol_mm = volume or (one_length, mm)
    notation = "negative" if negative else "positive"

    def number(value):
        return _fmt(value, places, scientific)

    r = result
    lines = []
    lines.append("Mass properties of %s" % label)
    lines.append("     Configuration: %s" % _configuration(objs))
    lines.append("     Coordinate system: %s" % (frame_label or "-- default --"))
    lines.append("")
    # The single-body report only uses its density. Avoid another
    # volume integration for a materials table which will not be shown.
    if len(objs) == 1 and len(_weighed(objs)) == 1:
        name, own = body_material(objs[0])
        mats = [(objs[0].Label, name or part_name, own or density, r["volume"])]
    else:
        mats = assigned(objs, density, part_name)
    if len(set((m[1], m[2]) for m in mats)) > 1:
        # SolidWorks: bodies with different materials list each body's material and density
        lines.append("Assigned materials:")
        for body, name, value, vol in mats:
            lines.append("\t%s: %s, density = %s %s per cubic %s, mass = %s %s"
                         % (body, name, number(value * 1e-6 * vol_mm ** 3 / g), mass, vol_name,
                            number(vol * value * 1e-6 / g), mass))
    else:
        lines.append("Density = %s %s per cubic %s" % (number((mats[0][2] if mats else density) * 1e-6 * vol_mm ** 3 / g),
                                                       mass, vol_name))
    lines.append("")
    marks = r.get("marks", set())
    tag = lambda key: " (user overridden)" if key in marks else ""
    lines.append("Mass = %s %s%s" % (number(r["mass"] / g), mass, tag("mass")))
    lines.append("")
    if weld is not None:
        lines.append("Weld bead mass = %s %s" % (number(weld / g), mass))
        lines.append("")
    lines.append("Volume = %s cubic %s" % (number(r["volume"] / mm ** 3), length))
    lines.append("")
    lines.append("Surface area = %s square %s" % (number(r["area"] / mm ** 2), length))
    lines.append("")
    lines.append("Center of mass: ( %s )%s" % (length, tag("center")))
    for axis, value in zip("XYZ", r["center"]):
        lines.append("\t%s = %s" % (axis, number(value / mm)))
    lines.append("")
    inertia_unit = "%s *  square %s" % (mass, length)
    scale = 1.0 / (g * mm * mm)
    lines.append("Principal axes of inertia and principal moments of inertia: ( %s )" % inertia_unit)
    lines.append("Taken at the center of mass.")
    for name, (moment, axis) in zip(("Ix", "Iy", "Iz"), r["principal"]):
        lines.append("\t %s = (%s, %s, %s)   \tP%s = %s" % (name, "%.*f" % (places, axis[0]), "%.*f" % (places, axis[1]),
                                                         "%.*f" % (places, axis[2]), name[1], number(moment * scale)))
    lines.append("")
    lines.append("Moments of inertia: ( %s )%s" % (inertia_unit, tag("inertia")))
    lines.append("Taken at the center of mass and aligned with the output coordinate system. (Using %s tensor notation.)" % notation)
    names = "xyz"
    m = _positive(r["inertia"], negative)
    for i in range(3):
        lines.append("\t" + "\t".join("L%s%s = %s" % (names[i], names[j], number(m[i][j] * scale)) for j in range(3)))
    lines.append("")
    lines.append("Moments of inertia: ( %s )" % inertia_unit)
    lines.append("Taken at the output coordinate system. (Using %s tensor notation.)" % notation)
    m = _positive(r["origin"], negative)
    for i in range(3):
        lines.append("\t" + "\t".join("I%s%s = %s" % (names[i], names[j], number(m[i][j] * scale)) for j in range(3)))
    if r["solids"] > 1:
        lines.append("")
        lines.append("%d solid bodies." % r["solids"])
    return "\n".join(lines)


def _density_text(value, factor, unit):
    return "%.12g %s" % (value * factor, unit)


def _density_control(parent):
    # Keep the physical density in kg/m³. The units in the Options
    # dialog can change several times before the user presses OK.
    from .filletpm import _SizeSpin

    class Density(_SizeSpin):
        _invalid_example = "Enter a positive density, for example 7.85 g/cm³."
        _fw_density = True
        _factor = 1.
        _unit_text = "kg/m³"

        def __init__(self):
            super().__init__(parent)
            self.setObjectName("SWMassDensity")
            self.setDecimals(12)
            self.setRange(1.e-12, 1.e14)
            self.setKeyboardTracking(False)
            self.setMinimumWidth(self.fontMetrics().horizontalAdvance("0.000123456789012 lb/in³") + 32)

        def units(self, factor, unit):
            if (factor, unit) == (self._factor, self._unit_text):
                return
            # A bare value already being typed belongs to the previous unit.
            if self._typed_size and self._valid_entry():
                self.interpretText()
            self._factor, self._unit_text = factor, unit
            if not self._typed_size:
                self.lineEdit().setText(self.textFromValue(self.value()))

        def textFromValue(self, value):
            return _density_text(value, self._factor, self._unit_text)

        def parse(self, text):
            import re
            text = text.strip().replace("³", "^3").replace(",", ".")
            text = re.sub(r"/\s*(mm|cm|m|in|ft)3\b", r"/\g<1>^3", text)
            if not re.match(r"[+.(0-9]", text):
                return None
            try:
                q = App.Units.Quantity(text)
                if q.Unit == App.Units.Unit():
                    value = float(q.Value) / self._factor
                else:
                    value = q.getValueAs("kg/m^3").Value
            except Exception:
                return None
            return value if math.isfinite(value) and self.minimum() <= value <= self.maximum() else None

    return Density()


class OptionsBox(QtWidgets.QDialog):
    """SolidWorks' Mass/Section Property Options (massprops-1119): Units, Material Properties (Density), Accuracy level,
    Inertia Tensor (Crossproduct Convention), Show output coordinate system in corner of window."""

    def __init__(self, parent=None, axis=True):
        super().__init__(parent)
        self.setObjectName("SWMassOptions")
        self.setWindowTitle("Mass/Section Property Options")
        p = paths.params()
        layout = QtWidgets.QVBoxLayout(self)
        box = QtWidgets.QGroupBox("Units", self)
        form = QtWidgets.QFormLayout(box)
        self.scientific = QtWidgets.QCheckBox("Scientific Notation", box)
        self.scientific.setObjectName("SWMassScientific")
        self.scientific.setChecked(p.GetBool("MassScientific", False))
        form.addRow(self.scientific)
        self.document = QtWidgets.QRadioButton("Use document settings", box)
        self.custom = QtWidgets.QRadioButton("Use custom settings", box)
        (self.custom if p.GetBool("MassCustomUnits", False) else self.document).setChecked(True)
        form.addRow(self.document)
        form.addRow(self.custom)
        base = SYSTEM_PARTS.get(p.GetString("MassUnits", "") or unit_system(), SYSTEM_PARTS["MMGS"])
        self._system = p.GetString("MassUnits", "") or unit_system()
        self.length = QtWidgets.QComboBox(box)
        self.length.setObjectName("SWMassLength")
        self.length.addItems(list(LENGTHS))
        self.length.setCurrentText(p.GetString("MassLength", "") or base[0])
        form.addRow("Length:", self.length)
        self.decimals = QtWidgets.QSpinBox(box)
        self.decimals.setRange(0, 8)
        self.decimals.setValue(p.GetInt("MassDecimals", 2))
        form.addRow("Decimal places:", self.decimals)
        self.mass = QtWidgets.QComboBox(box)
        self.mass.setObjectName("SWMassMass")
        self.mass.addItems(list(MASSES))
        self.mass.setCurrentText(p.GetString("MassMass", "") or base[1])
        form.addRow("Mass:", self.mass)
        self.volume = QtWidgets.QComboBox(box)
        self.volume.setObjectName("SWMassVolume")
        self.volume.addItems(list(VOLUMES))
        self.volume.setCurrentText(p.GetString("MassVolume", "") or base[2])
        form.addRow("Per unit volume:", self.volume)
        layout.addWidget(box)
        # Material Properties: the part's material gives the density (shown, nothing to edit); with no material the
        # density is the one thing the report needs from here, so the box is live (SolidWorks greys it: no dead controls)
        try:
            from . import material
            value, name = material.current(App.ActiveDocument)
            part_density = material.part_density(App.ActiveDocument) if not value else None
        except Exception:
            value, name, part_density = None, None, None
        mat = QtWidgets.QGroupBox("Material Properties", self)
        ml = QtWidgets.QFormLayout(mat)
        self._material_value, self._material_name = value, name
        self._density_doc = App.ActiveDocument
        self._part_density = part_density
        self.density = None
        if value:
            self.material_density = QtWidgets.QLabel()
            ml.addRow("Density:", self.material_density)
        else:
            self.density = _density_control(mat)
            self.density.setValue(self._part_density or p.GetFloat("Density", DEFAULT_DENSITY))
            self._starting_value = self.density.value()
            self.density.setToolTip("Density for this part" if self._part_density else "Density for parts without a material")
            ml.addRow("Density:", self.density)
            # Let the standard input validator use this same message
            # beside the field instead of adding a second one at the top.
            from . import pmmessage
            self.density_error = QtWidgets.QLabel(self.density._invalid_example)
            self.density_error.setObjectName(pmmessage.BANNER)
            self.density_error.setWordWrap(True)
            self.density_error.setStyleSheet("color: #c00000")
            self.density_error.hide()
            self.density.lineEdit().textEdited.connect(self.density_error.hide)
            ml.addRow(self.density_error)
        self.custom.toggled.connect(self._density_units)
        self._density_units()
        layout.addWidget(mat)
        acc = QtWidgets.QGroupBox("Accuracy level", self)
        al = QtWidgets.QGridLayout(acc)
        self.accuracy = QtWidgets.QSlider(QtCore.Qt.Horizontal, acc)
        self.accuracy.setObjectName("SWMassAccuracy")
        self.accuracy.setRange(1, ACCURACY_LEVELS)
        self.accuracy.setTickPosition(QtWidgets.QSlider.TicksBelow)
        self.accuracy.setValue(accuracy())
        al.addWidget(self.accuracy, 0, 0, 1, 2)
        al.addWidget(QtWidgets.QLabel("Lower (faster)", acc), 1, 0)
        higher = QtWidgets.QLabel("Higher (slower)", acc)
        higher.setAlignment(QtCore.Qt.AlignRight)
        al.addWidget(higher, 1, 1)
        layout.addWidget(acc)
        tens = QtWidgets.QGroupBox("Inertia Tensor (Crossproduct Convention)", self)
        tl = QtWidgets.QVBoxLayout(tens)
        self.positive = QtWidgets.QRadioButton("Positive Tensor Notation", tens)
        self.positive.setObjectName("SWMassPositive")
        self.negative = QtWidgets.QRadioButton("Negative Tensor Notation", tens)
        self.negative.setObjectName("SWMassNegative")
        (self.negative if p.GetBool("MassNegativeTensor", False) else self.positive).setChecked(True)
        tl.addWidget(self.positive)
        tl.addWidget(self.negative)
        layout.addWidget(tens)
        self.axis = None
        if axis:
            self.axis = QtWidgets.QCheckBox("Show output coordinate system in corner of window", self)
            self.axis.setObjectName("SWMassShowAxis")
            self.axis.setChecked(p.GetBool("MassShowAxis", True))
            layout.addWidget(self.axis)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
                                             | QtWidgets.QDialogButtonBox.Help)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        buttons.helpRequested.connect(self._help)
        layout.addWidget(buttons)
        # no greyed controls (our rule): the custom settings stay live, and changing one of them
        # picks Use custom settings, as the user means
        for sig in (self.length.currentTextChanged, self.mass.currentTextChanged,
                    self.volume.currentTextChanged, self.decimals.valueChanged, self.scientific.toggled):
            sig.connect(self._to_custom)

    def _density_units(self):
        if self.custom.isChecked():
            mass, g, _ = MASSES[self.mass.currentText()]
            length, mm, _ = VOLUMES[self.volume.currentText()]
        else:
            length, mm, _, mass, g, _ = SYSTEMS[_document_system()]
        factor = 1.e-6 * mm**3 / g
        unit = "%s/%s³" % (mass, length)
        if self.density is None:
            text = _density_text(self._material_value, factor, unit)
            self.material_density.setText("%s (%s)" % (text, self._material_name))
        else:
            self.density.units(factor, unit)

    def _to_custom(self, *args):
        self.custom.setChecked(True)
        self._density_units()

    def _help(self):
        try:
            from . import helpguide
            if helpguide.show_topic("mass properties") is None:
                helpguide.show("04-features.html")
        except Exception as error:
            App.Console.PrintWarning("Help: %s\n" % error)

    def accept(self):
        p = paths.params()
        if self.density is not None:
            box = self.density
            if not box._valid_entry():
                self.density_error.setText(box._invalid_example)
                self.density_error.show()
                box.setFocus()
                box.selectAll()
                return
            if box._typed_size or box.lineEdit().isModified():
                box.interpretText()
            if box.value() != self._starting_value:
                if self._part_density:
                    if self._density_doc is not App.ActiveDocument:
                        self.density_error.setText("The part changed. Reopen Options to edit density.")
                        self.density_error.show()
                        return
                    from . import material
                    material.set_density(self._density_doc, box.value())
                else:
                    p.SetFloat("Density", box.value())
        p.SetBool("MassCustomUnits", self.custom.isChecked())
        p.SetString("MassUnits", self._system)
        p.SetInt("MassDecimals", self.decimals.value())
        p.SetBool("MassScientific", self.scientific.isChecked())
        p.SetString("MassLength", self.length.currentText())
        p.SetString("MassMass", self.mass.currentText())
        p.SetString("MassVolume", self.volume.currentText())
        p.SetInt("MassAccuracy", self.accuracy.value())
        p.SetBool("MassNegativeTensor", self.negative.isChecked())
        if self.axis is not None:
            p.SetBool("MassShowAxis", self.axis.isChecked())
        super().accept()


class OverrideBox(QtWidgets.QDialog):
    """SolidWorks' Override Mass Properties: mass, centre of mass (relative to a coordinate system you
    pick) and moments of inertia, in the units the report uses (stored in g and mm)."""

    def __init__(self, doc, parent=None):
        super().__init__(parent)
        self.doc = doc
        self.setObjectName("SWMassOverride")
        self.setWindowTitle("Override Mass Properties")
        old = overrides(doc)
        _, self._mm, length, unit, self._g, _mass = SYSTEMS[report_system()]
        self._places = dict([("Part coordinate system (default)", None)] + frames(doc))
        fine = 4 if self._mm == 1.0 and self._g == 1.0 else 8
        layout = QtWidgets.QVBoxLayout(self)

        def spin(value=0.0, decimals=fine):
            b = QtWidgets.QDoubleSpinBox(self)
            b.setRange(-1e12, 1e12)
            b.setDecimals(decimals)
            b.setValue(float(value))
            return b

        self.mass_on = QtWidgets.QCheckBox("Override mass:", self)
        self.mass_on.setChecked(bool(old.get("mass")))
        self.mass = spin(old.get("mass", 0.0) / self._g)
        self.mass.setSuffix(" " + unit)
        self.mass.setRange(0.0, 1e12)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.mass_on)
        row.addWidget(self.mass)
        layout.addLayout(row)
        self.center_on = QtWidgets.QCheckBox("Override center of mass (%s):" % length, self)
        self.center_on.setChecked(bool(old.get("center")))
        layout.addWidget(self.center_on)
        # SolidWorks: the centre of mass is typed relative to the coordinate system picked here
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("As defined in:"))
        self.center_frame = QtWidgets.QComboBox(self)
        self.center_frame.setObjectName("SWMassOverrideFrame")
        self.center_frame.addItems(list(self._places))
        self._frame_names = dict((o.Label, o.Name) for o in (doc.Objects if doc is not None else []) if _is_frame(o))
        held = _frame_object(doc, old.get("center_frame_name"), old.get("center_frame")) if old.get("center_local") \
            or old.get("center_frame_name") else None
        if held is not None and held.Label in self._places:
            self.center_frame.setCurrentText(held.Label)       # its label now, after a rename
        elif not old.get("center_frame_name") and old.get("center_frame") in self._places:
            self.center_frame.setCurrentText(old["center_frame"])
        row.addWidget(self.center_frame, 1)
        layout.addLayout(row)
        row = QtWidgets.QHBoxLayout()
        c = old.get("center") or [0.0, 0.0, 0.0]
        place = self._places.get(self.center_frame.currentText())
        if place is not None and old.get("center"):
            p = place.inverse().multVec(App.Vector(*c))
            c = [p.x, p.y, p.z]
        self.center = []
        for axis, v in zip("XYZ", c):
            row.addWidget(QtWidgets.QLabel(axis + ":"))
            b = spin(v / self._mm)
            self.center.append(b)
            row.addWidget(b)
        layout.addLayout(row)
        self.inertia_on = QtWidgets.QCheckBox("Override moments of inertia (%s*%s^2, at the center of mass):"
                                              % (unit, SYSTEMS[report_system()][0]), self)
        self.inertia_on.setChecked(bool(old.get("inertia")))
        layout.addWidget(self.inertia_on)
        grid = QtWidgets.QGridLayout()
        m = old.get("inertia") or [[0.0] * 3 for _ in range(3)]
        k = self._g * self._mm * self._mm
        self.inertia = [[None] * 3 for _ in range(3)]
        for i, a in enumerate("xyz"):
            for j, b in enumerate("xyz"):
                if j < i:
                    continue
                grid.addWidget(QtWidgets.QLabel("L%s%s:" % (a, b)), i, 2 * j)
                box = spin(m[i][j] / k)
                self.inertia[i][j] = box
                grid.addWidget(box, i, 2 * j + 1)
        layout.addLayout(grid)
        self._scope_group(layout)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        # no greyed boxes (our rule): typing a value ticks its Override switch
        for box, boxes in ((self.mass_on, [self.mass]), (self.center_on, self.center),
                           (self.inertia_on, [b for r in self.inertia for b in r if b is not None])):
            for b in boxes:
                b.valueChanged.connect(lambda _v, on=box: on.setChecked(True))
        self.center_frame.activated.connect(lambda *a: self.center_on.setChecked(True))

    def _scope_group(self, layout):
        """SolidWorks 2024 (read 44b): with two or more configurations, "Apply changes to:" This configuration
        (default) / All configurations / Specify configurations, the configurations listed (the shown one picked), and
        All / Reset for the list (shown with Specify configurations: no greyed buttons)."""
        self.scope = None
        names, active = [], None
        try:
            from . import configmanager
            t = configmanager.table(self.doc) if self.doc is not None else None
            if t is not None:
                names, active = list(t.names()), t.active()
        except Exception as _fw_err:
            App.Console.PrintLog("FreeCAD: Override Mass Properties configurations: %s\n" % _fw_err)
        if len(names) < 2:
            return
        box = QtWidgets.QGroupBox("Apply changes to:", self)
        box.setObjectName("SWMassOverrideScope")
        lay = QtWidgets.QVBoxLayout(box)
        self.scope = {}
        for key, text in (("this", "This configuration"), ("all", "All configurations"), ("specify", "Specify configurations")):
            r = QtWidgets.QRadioButton(text, box)
            r.setObjectName("SWMassOverrideScope_" + key)
            self.scope[key] = r
            lay.addWidget(r)
        self.scope["this"].setChecked(True)
        self.configs = QtWidgets.QListWidget(box)
        self.configs.setObjectName("SWMassOverrideConfigs")
        self.configs.setSelectionMode(QtWidgets.QAbstractItemView.MultiSelection)
        self.configs.addItems(names)
        self._active = active
        self.configs.setMaximumHeight(90)
        lay.addWidget(self.configs)
        row = QtWidgets.QHBoxLayout()
        self.all_button = QtWidgets.QPushButton("All", box)
        self.reset_button = QtWidgets.QPushButton("Reset", box)
        self.all_button.clicked.connect(self.configs.selectAll)
        self.reset_button.clicked.connect(self._reset_configs)
        row.addWidget(self.all_button)
        row.addWidget(self.reset_button)
        row.addStretch(1)
        lay.addLayout(row)
        layout.addWidget(box)
        for r in self.scope.values():
            r.toggled.connect(lambda _on: self._scope_shown())
        self.configs.itemSelectionChanged.connect(self._picked_configs)
        self._reset_configs()
        self._scope_shown()

    def _reset_configs(self):
        self.configs.blockSignals(True)
        self.configs.clearSelection()
        for i in range(self.configs.count()):
            if self.configs.item(i).text() == self._active:
                self.configs.item(i).setSelected(True)
        self.configs.blockSignals(False)

    def _picked_configs(self):
        if not self.scope["specify"].isChecked():       # picking in the list chooses Specify configurations
            self.scope["specify"].setChecked(True)

    def _scope_shown(self):
        specify = self.scope["specify"].isChecked()
        self.all_button.setVisible(specify)
        self.reset_button.setVisible(specify)
        if self.scope["all"].isChecked():
            self.configs.blockSignals(True)
            self.configs.selectAll()
            self.configs.blockSignals(False)
        elif self.scope["this"].isChecked():
            self._reset_configs()

    def targets(self):
        """The configurations OK applies the overrides to (None: the one shown)."""
        if not self.scope or self.scope["this"].isChecked():
            return None
        if self.scope["all"].isChecked():
            return [self.configs.item(i).text() for i in range(self.configs.count())]
        return [i.text() for i in self.configs.selectedItems()] or None

    def values(self):
        out = {}
        if self.mass_on.isChecked() and self.mass.value() > 0:
            out["mass"] = self.mass.value() * self._g
        if self.center_on.isChecked():
            c = App.Vector(*[b.value() * self._mm for b in self.center])
            place = self._places.get(self.center_frame.currentText())
            if place is not None:
                out["center_local"] = [c.x, c.y, c.z]
                c = place.multVec(c)
                out["center_frame"] = self.center_frame.currentText()
                if self.center_frame.currentText() in self._frame_names:
                    out["center_frame_name"] = self._frame_names[self.center_frame.currentText()]
            out["center"] = [c.x, c.y, c.z]
        if self.inertia_on.isChecked():
            k = self._g * self._mm * self._mm
            m = [[0.0] * 3 for _ in range(3)]
            for i in range(3):
                for j in range(i, 3):
                    m[i][j] = m[j][i] = self.inertia[i][j].value() * k
            out["inertia"] = m
        return out

    def accept(self):
        doc = self.doc
        if doc is not None and (self.values() != overrides(doc) or self.targets()):
            doc.openTransaction("Override Mass Properties")
            try:
                # its own Undo step: the values live in the file's Meta, which follows the Undo list
                # (displaystates) once the step records a change; adding and removing a mark leaves nothing behind
                doc.removeObject(doc.addObject("App::DocumentObject", "FwMassOverrideMark").Name)
                set_overrides(doc, self.values(), self.targets())
            finally:
                doc.commitTransaction()
        super().accept()


# ---- the principal axes triad and centre of mass in the graphics area while the box is open
AXIS_COLOURS = ((0.85, 0.1, 0.1), (0.1, 0.65, 0.1), (0.15, 0.3, 0.9))
COM_COLOUR = (0.75, 0.2, 0.75)


class Triad:
    """SolidWorks draws the principal axes of inertia (Ix, Iy, Iz) as a triad at the centre of mass,
    with a purple ball for the centre itself."""

    def __init__(self):
        self.view = None
        self.root = None
        self.node = None
        self.shown = None          # (centre, [axis vectors], size) for checks

    def show(self, result, view=None):
        self.hide()
        if result is None:
            return
        try:
            from pivy import coin
            view = view or Gui.ActiveDocument.ActiveView
            root = view.getViewer().getSoRenderManager().getSceneGraph()
        except Exception:
            return
        c = App.Vector(*result["center"])
        size = 0.0
        try:
            size = max(s.BoundBox.DiagonalLength for s in result.get("shapes", [])) if result.get("shapes") else 0.0
        except Exception:
            size = 0.0
        size = 0.35 * (size or (result["volume"] ** (1.0 / 3.0) * 1.7))
        sep = coin.SoSeparator()
        pick = coin.SoPickStyle()
        pick.style = coin.SoPickStyle.UNPICKABLE
        sep.addChild(pick)
        light = coin.SoLightModel()
        light.model = coin.SoLightModel.BASE_COLOR
        sep.addChild(light)
        depth = coin.SoDepthBuffer()      # drawn over the model, as SolidWorks does
        depth.test = False
        sep.addChild(depth)
        axes = []
        for (moment, axis), colour, name in zip(result["principal"], AXIS_COLOURS, ("Ix", "Iy", "Iz")):
            a = App.Vector(*axis)
            if a.Length < 1e-12:
                continue
            a.normalize()
            axes.append(a)
            tip = c + a * size
            part = coin.SoSeparator()
            mat = coin.SoBaseColor()
            mat.rgb = colour
            part.addChild(mat)
            style = coin.SoDrawStyle()
            style.lineWidth = 2
            part.addChild(style)
            pts = coin.SoCoordinate3()
            pts.point.setValues(0, 2, [(c.x, c.y, c.z), (tip.x, tip.y, tip.z)])
            part.addChild(pts)
            part.addChild(coin.SoLineSet())
            where = coin.SoTranslation()
            where.translation = (tip.x, tip.y, tip.z)
            part.addChild(where)
            text = coin.SoText2()
            text.string = name
            part.addChild(text)
            sep.addChild(part)
        ball = coin.SoSeparator()
        mat = coin.SoBaseColor()
        mat.rgb = COM_COLOUR
        ball.addChild(mat)
        where = coin.SoTranslation()
        where.translation = (c.x, c.y, c.z)
        ball.addChild(where)
        sphere = coin.SoSphere()
        sphere.radius = size * 0.04
        ball.addChild(sphere)
        sep.addChild(ball)
        root.addChild(sep)
        self.view, self.root, self.node = view, root, sep
        self.shown = (c, axes, size)

    def hide(self):
        if self.root is not None and self.node is not None:
            try:
                self.root.removeChild(self.node)
            except Exception as _fw_err:
                _fw_log("massprops.py:814", _fw_err)
        self.view = self.root = self.node = None
        self.shown = None


class MassPropertiesDialog(QtWidgets.QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("SWMassProperties")
        from . import pmlength
        self._report_doc = None
        self._report_units = None
        pmlength.watch_view_editor(self)
        self.setWindowTitle("Mass Properties")
        self.setFont(ui_font())
        self.resize(600, 640)
        self._axis_before = None
        self.triad = Triad()
        layout = QtWidgets.QVBoxLayout(self)
        # SolidWorks 2024 (read live): the selection list with Options... at its right, then Override Mass Properties...
        # and Recalculate side by side, the check boxes, the frame, the report, and Help / Print... / Copy to Clipboard
        head = QtWidgets.QHBoxLayout()
        self.items = QtWidgets.QListWidget()
        self.items.setObjectName("SWMassSelected")
        self.items.setMaximumHeight(64)
        self.items.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.items.customContextMenuRequested.connect(self._items_menu)
        head.addWidget(self.items, 1)
        self.options = QtWidgets.QPushButton("Options...")
        self.options.setObjectName("SWMassOptionsButton")
        head.addWidget(self.options, 0, QtCore.Qt.AlignTop)
        layout.addLayout(head)
        top = QtWidgets.QHBoxLayout()
        self.override = QtWidgets.QPushButton("Override Mass Properties...")
        self.override.setObjectName("SWMassOverrideButton")
        top.addWidget(self.override)
        self.recalc = QtWidgets.QPushButton("Recalculate")
        top.addWidget(self.recalc)
        top.addStretch(1)
        layout.addLayout(top)
        self._sel_timer = QtCore.QTimer(self)
        self._sel_timer.setSingleShot(True)
        self._sel_timer.setInterval(150)
        self._sel_timer.timeout.connect(lambda: self.isVisible() and self.refresh())
        self._observer = _SelWatch(self._sel_timer)
        Gui.Selection.addObserver(self._observer)
        self.hidden = QtWidgets.QCheckBox("Include hidden bodies/components")
        self.hidden.setObjectName("SWMassIncludeHidden")
        # SolidWorks 2024 read (94): Include hidden bodies/components starts ticked, and Show weld bead
        # mass is always listed (also on a part with no weld beads). Switch Mod/FreeWorks MassDialogSW.
        self.hidden.setChecked(paths.params().GetBool("MassIncludeHidden", _mass_sw()))
        layout.addWidget(self.hidden)
        self.com = QtWidgets.QCheckBox("Create Center of Mass feature")
        self.com.setObjectName("SWMassCreateCOM")
        layout.addWidget(self.com)
        self.weld = QtWidgets.QCheckBox("Show weld bead mass")
        self.weld.setObjectName("SWMassWeldBead")
        self.weld.setChecked(paths.params().GetBool("MassShowWeld", False))
        layout.addWidget(self.weld)
        layout.addWidget(QtWidgets.QLabel("Report coordinate values relative to:"))
        self.frame = QtWidgets.QComboBox()
        self.frame.setObjectName("SWMassFrame")
        layout.addWidget(self.frame)
        self.text = QtWidgets.QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setFont(ui_font())
        self.text.setLineWrapMode(QtWidgets.QPlainTextEdit.NoWrap)
        self.text.setTabStopDistance(36)
        layout.addWidget(self.text, 1)
        bottom = QtWidgets.QHBoxLayout()
        self.help_button = QtWidgets.QPushButton("Help")
        self.help_button.setObjectName("SWMassHelp")
        bottom.addWidget(self.help_button)
        self.print_button = QtWidgets.QPushButton("Print...")
        self.print_button.setObjectName("SWMassPrint")
        bottom.addWidget(self.print_button)
        self.copy = QtWidgets.QPushButton("Copy to Clipboard")
        self.copy.setObjectName("SWMassCopy")
        bottom.addWidget(self.copy)
        layout.addLayout(bottom)
        self.recalc.clicked.connect(self.refresh)
        self.help_button.clicked.connect(self._help)
        self.copy.clicked.connect(lambda: QtWidgets.QApplication.clipboard().setText(self.text.toPlainText()))
        self.print_button.clicked.connect(self._print)
        self.options.clicked.connect(self._options)
        self.override.clicked.connect(self._override)
        self.hidden.toggled.connect(self._hidden)
        self.weld.toggled.connect(self._weld)
        self.com.toggled.connect(self._com)
        self.frame.activated.connect(lambda *a: self.refresh())

    def _help(self):
        try:
            from . import helpguide
            if helpguide.show_topic("mass properties") is None:
                helpguide.show("04-features.html")
        except Exception as error:
            App.Console.PrintWarning("Help: %s\n" % error)

    def _axis_on(self):
        return paths.params().GetBool("MassShowAxis", True)

    # the switches
    def _hidden(self, on):
        paths.params().SetBool("MassIncludeHidden", bool(on))
        self.refresh()

    def _weld(self, on):
        paths.params().SetBool("MassShowWeld", bool(on))
        self.refresh()

    def _com(self, on):
        doc = App.ActiveDocument
        if doc is None:
            return
        try:
            if on:
                from . import curves
                curves.center_of_mass()
            else:
                # unticked: the Center of Mass feature goes again (one Undo step), so the box is never
                # a switch that springs back
                old = [o for o in doc.Objects if getattr(o, "Proxy", None).__class__.__name__ == "CenterOfMass"]
                if old:
                    doc.openTransaction("Delete Center of Mass")
                    try:
                        for o in old:
                            doc.removeObject(o.Name)
                    finally:
                        doc.commitTransaction()
                    doc.recompute()
        except Exception as error:
            App.Console.PrintWarning("Center of Mass: %s\n" % error)
        self.refresh()

    def _has_com(self):
        doc = App.ActiveDocument
        return doc is not None and any(getattr(o, "Proxy", None).__class__.__name__ == "CenterOfMass" for o in doc.Objects)

    def _view(self):
        try:
            return Gui.ActiveDocument.ActiveView
        except Exception:
            return None

    def _axis(self, on):
        paths.params().SetBool("MassShowAxis", bool(on))
        view = self._view()
        if view is None or not hasattr(view, "setAxisCross"):
            return
        if self._axis_before is None:
            try:
                self._axis_before = (view, bool(view.hasAxisCross()))
            except Exception:
                self._axis_before = (view, False)
        try:
            view.setAxisCross(bool(on))
        except Exception as _fw_err:
            _fw_log("massprops.py:958", _fw_err)

    def _restore_axis(self):
        if self._axis_before is not None:
            view, was = self._axis_before
            try:
                view.setAxisCross(was)
            except Exception as _fw_err:
                _fw_log("massprops.py:966", _fw_err)
        self._axis_before = None

    def _options(self):
        if OptionsBox(self).exec_():
            self.refresh()

    def _override(self):
        if OverrideBox(App.ActiveDocument, self).exec_():
            self.refresh()

    def _print(self):
        try:
            try:
                from PySide import QtPrintSupport
            except ImportError:
                from PySide6 import QtPrintSupport      # FreeCAD's PySide shim leaves it out
            printer = QtPrintSupport.QPrinter()
            dialog = QtPrintSupport.QPrintDialog(printer, self)
            if dialog.exec_():
                doc = self.text.document()
                (doc.print_ if hasattr(doc, "print_") else doc.print)(printer)
        except Exception as error:
            # without Qt's print support, a PDF of the report opens instead (as Section Properties does)
            App.Console.PrintWarning("Print: %s\n" % error)
            try:
                import os
                import tempfile
                path = os.path.join(tempfile.gettempdir(), "Mass-Properties.pdf")
                try:
                    open(path, "ab").close()    # pkg321: still open (locked) in a PDF viewer: a new name
                except OSError:
                    import time
                    path = os.path.join(tempfile.gettempdir(), "Mass-Properties-%d.pdf" % int(time.time() * 1000))
                writer = QtGui.QPdfWriter(path)
                doc = self.text.document()
                (doc.print_ if hasattr(doc, "print_") else doc.print)(writer)
                del writer
                QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(path))
                self.pdf = path
            except Exception as _fw_err:
                _fw_log("massprops.py:print", _fw_err)

    def _frames(self):
        doc = App.ActiveDocument
        items = [("-- default --", None)] + frames(doc)
        now = self.frame.currentText()
        self.frame.blockSignals(True)
        self.frame.clear()
        for label, placement in items:
            self.frame.addItem(label)
        index = self.frame.findText(now)
        self.frame.setCurrentIndex(index if index >= 0 else 0)
        self.frame.blockSignals(False)
        return dict(items)

    def _units(self):
        """The report's unit system; the density factor (kg/m^3 -> mass unit per cubic length unit) follows it."""
        system = report_system()
        _, mm, length, unit, g, _ = SYSTEMS[system]
        self._factor = 1e-6 * mm ** 3 / g
        return system

    def _stored(self):
        """kg/m^3: the part's material, else the density set in Options..."""
        part = None
        try:
            from . import material
            part = material.part_density(App.ActiveDocument)     # Document Properties > Material Properties
        except Exception as _fw_err:
            _fw_log("massprops.py:part density", _fw_err)
        return getattr(self, "_mat", None) or part or paths.params().GetFloat("Density", DEFAULT_DENSITY)

    def _material(self):
        """The part's Material (tree row) sets the density, as in SolidWorks; with none, Options... > Density does."""
        try:
            from . import material
            value, name = material.current(App.ActiveDocument)
        except Exception:
            value, name = None, None
        self._mat = value or None
        self._units()
        return value

    _refresh_without_document = True

    def _refresh_document_units(self, active=None, display=None, precision=None):
        if self._report_doc is not active or self._report_units != report_settings():
            self.refresh()

    def refresh(self):
        global INCLUDE_HIDDEN
        self._needs_refresh = False
        self._sel_timer.stop()
        if self._report_doc is not App.ActiveDocument:
            self._restore_axis()
        self._report_doc = App.ActiveDocument
        self._report_units = report_settings()
        INCLUDE_HIDDEN = self.hidden.isChecked()
        self._material()
        self.com.blockSignals(True)
        self.com.setChecked(self._has_com())
        self.com.blockSignals(False)
        found = self._frames()
        label = self.frame.currentText()
        frame = found.get(label)
        try:
            from . import asmcfginst
            asmcfginst.catch_up(App.ActiveDocument)
            objs, title = _targets()
            self.items.clear()
            if title == "Selected items":
                for o in objs:
                    row = QtWidgets.QListWidgetItem(o.Label)
                    row.setData(QtCore.Qt.UserRole, True)         # a picked item: right-click > Delete drops it
                    self.items.addItem(row)
            else:
                self.items.addItem(title)                         # nothing picked: the part, as SolidWorks lists it
            doc = App.ActiveDocument
            beads = bool(weld_beads(doc))
            self.weld.setVisible(beads or _mass_sw())   # SolidWorks 2024 lists it on every part (read 94)
            weld = weld_mass(doc, self._stored()) if beads and self.weld.isChecked() else None
            try:
                from . import material
                part_name = material.current(doc)[1]
            except Exception:
                part_name = None
            # The text and the triad measure the same selection. A
            # report frame changes the text only, never the model axes.
            density = self._stored()
            measured = compute(objs, density)
            over = overrides(doc)
            result = adjust(measured, over, frame)
            text = _report(result, objs, title, density, part_name=part_name,
                           frame_label=label if frame is not None else None, weld=weld, settings=self._report_units)
            set_report_text(self.text, text)
            if self.isVisible():
                shown = result if frame is None else adjust(measured, over)
                if shown is not None:
                    shown["shapes"] = [o.Shape for o in objs]
                self.triad.show(shown)
        except Exception as error:
            self.text.setPlainText("Mass properties could not be computed:\n%s" % error)
        finally:
            INCLUDE_HIDDEN = False
        if self.isVisible():
            self._axis(self._axis_on())

    def showEvent(self, event):
        super().showEvent(event)
        from . import safe_later
        self._needs_refresh = True
        safe_later.later(0, lambda: self.isVisible() and self._needs_refresh and self.refresh(), self, "com")
        self._axis(self._axis_on())

    def _items_menu(self, pos):
        menu = QtWidgets.QMenu(self)
        menu.addAction("Clear Selections").triggered.connect(lambda: (Gui.Selection.clearSelection(), self.refresh()))
        item = self.items.itemAt(pos)
        if item is not None and item.data(QtCore.Qt.UserRole):
            menu.addAction("Delete").triggered.connect(lambda: self._drop(item.text()))
        menu.exec_(self.items.viewport().mapToGlobal(pos))

    def _drop(self, label):
        for doc, obj, sub, item in _picked_items():
            if item.Label == label:
                Gui.Selection.removeSelection(doc, obj, sub)
        self.refresh()

    def closeEvent(self, event):
        self.triad.hide()
        self._restore_axis()            # the selection watch stays: the box is reopened, not made again
        super().closeEvent(event)

    def hideEvent(self, event):
        self.triad.hide()
        self._restore_axis()
        super().hideEvent(event)


class _SelWatch:
    def __init__(self, timer):
        self.timer = timer

    def _poke(self, *args):
        try:
            self.timer.start()
        except Exception as _fw_err:
            _fw_log("massprops.py:1123", _fw_err)
    addSelection = removeSelection = setSelection = clearSelection = _poke


_dialog = None


def show(parent=None):
    global _dialog
    if _dialog is None:
        _dialog = MassPropertiesDialog(parent)
    # Refresh once after showing so this pass can also draw the triad.
    _dialog.show()
    _dialog.refresh()
    _dialog.raise_()
    _dialog.activateWindow()
    return _dialog
