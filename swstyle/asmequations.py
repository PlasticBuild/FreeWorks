# SPDX-License-Identifier: LGPL-2.1-or-later
"""asmequations-050: Tools > Equations in an assembly: mate dimensions and component dimensions.

SolidWorks (Equations, Global Variables, and Dimensions in an assembly): a Distance or Angle mate's value is a
dimension, D1@Distance1 / D1@Angle1. It is listed in the Dimensions section and can be driven by an equation
("D1@Distance1" = "Gap" * 2) or used on the right side of one. A component's own dimensions are named with the
component instance and its file type: "D1@Sketch1@Part1<1>.Part", and can be used on the right side
("D1@Distance1" = "D1@Boss-Extrude1@Plate<1>.Part" / 2).

FreeCAD before: the Equations box in an assembly listed no dimensions at all; a mate's distance or a part's
dimension could not be named in an equation.

r2: a component's dimension driven from the assembly ("D1@Boss-Extrude1@Plate<1>.Part" = "Width" * 2). As in
SolidWorks the equation belongs to the assembly (kept in its file, not the part's): each rebuild of the assembly
writes the value into the part, and the part opened alone keeps the value last written. A dimension the part's own
equation drives is left alone (the box says so).

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/AssemblyEquations (bool). No restart.
Hook: equations.register() calls install(), which wraps equations.dimensions, dimension_path, sw_name,
to_freecad, to_sw, equations, set_equation, delete_equation, _set_pending and the box's rows and Add equation (each
wrapper does nothing when the switch is off or the document is not an assembly), and adds a document observer that
writes the driven values after each assembly rebuild.
"""

import json
import re

import FreeCAD as App

PARAM = "AssemblyEquations"
MATE_PROPS = {"Distance": "Distance", "Angle": "Angle"}     # SolidWorks mate type -> the joint property (D1)
_COMP = re.compile(r"^(.+)@([^@]+(?:<\d+>|-\d+))\.(?:Part|Assembly|SLDPRT|SLDASM)$", re.I)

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
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


def _asm(doc):
    if doc is None or not enabled():
        return None
    try:
        from . import asmcore as ac
        return ac.assembly_of(doc)
    except Exception as _fw_err:
        _fw_log("asmequations:asm", _fw_err)
        return None


# ============================================================================= mates
def mate_prop(obj):
    """The joint property that is the mate's D1, or None (not a Distance / Angle mate)."""
    try:
        from . import asmcore as ac
        if not hasattr(obj, "JointType"):
            return None
        return MATE_PROPS.get(ac.mate_type(obj))
    except Exception:
        return None


def mate_dims(asm):
    """[(name, joint, property)] of the assembly's mate dimensions: D1@Distance1, D1@Angle1."""
    from . import asmcore as ac
    out = []
    for j in ac.mates(asm):
        p = mate_prop(j)
        if p is not None and p in j.PropertiesList:
            out.append(("D1@%s" % j.Label, j, p))
    return out


def _side(j):
    try:
        from . import asmcore as ac
        return ac.distance_side(j) if mate_prop(j) == "Distance" else 1
    except Exception:
        return 1


def mate_value(j, p):
    """The mate's value as SolidWorks shows it (a distance is never negative: the side is the flip)."""
    v = getattr(j, p)
    x = float(getattr(v, "Value", v))
    if p == "Distance":
        return App.Units.Quantity(abs(x), App.Units.Length)
    return App.Units.Quantity(x, App.Units.Angle)


# ============================================================================= components
def _component(asm, label):
    from . import asmcore as ac
    m = re.match(r"^(.+)-(\d+)$", label)
    alt = "%s<%s>" % (m.group(1), m.group(2)) if m else None     # Part1-1, as the API writes it: Part1<1>
    for c in ac.components(asm):
        if c.Label == label:
            return c
    for c in ac.components(asm):
        if alt is not None and c.Label == alt:
            return c
    return None


def _component_doc(c):
    try:
        from . import asmfeature
        linked = asmfeature.linked(c)
        return linked.Document if linked is not None else None
    except Exception:
        return None


def component_of(asm, doc):
    """The first component of asm that shows a part of doc."""
    from . import asmcore as ac
    for c in ac.components(asm):
        if _component_doc(c) is doc:
            return c
    return None


# ============================================================================= the wrappers
_ORIG = {}


def _dimensions(doc):
    out = _ORIG["dimensions"](doc)
    asm = _asm(doc)
    if asm is None:
        return out
    for name, j, p in mate_dims(asm):
        out.append((name, j, p, mate_value(j, p).UserString))
    return out


def _dimension_path(doc, name):
    asm = _asm(doc)
    if asm is not None:
        n = name.strip().strip('"')
        m = _COMP.match(n)
        if m:
            c = _component(asm, m.group(2))
            pdoc = _component_doc(c) if c is not None else None
            if pdoc is None or pdoc is doc:
                return None
            return _ORIG["dimension_path"](pdoc, m.group(1))
        if "@" in n:
            dim, label = n.split("@", 1)
            hits = doc.getObjectsByLabel(label)
            j = hits[0] if hits else None
            p = mate_prop(j) if j is not None else None
            if p is not None and dim == "D1":
                return j, p
    return _ORIG["dimension_path"](doc, name)


def _sw_name(obj, path):
    try:
        if obj is not None and enabled():
            p = path.lstrip(".")
            mp = mate_prop(obj)
            if mp is not None and p == mp:
                return "D1@%s" % obj.Label
            asm = _asm(App.ActiveDocument)
            if asm is not None and obj.Document is not asm.Document:
                c = component_of(asm, obj.Document)
                if c is not None:
                    return "%s@%s.Part" % (_ORIG["sw_name"](obj, path), c.Label)
    except Exception as _fw_err:
        _fw_log("asmequations:sw_name", _fw_err)
    return _ORIG["sw_name"](obj, path)


def _ref_text(eq, doc, obj, path, target):
    """A FreeCAD expression naming obj's path from target's document."""
    if target is not None and obj is target[0] and target[0].Document is doc:
        return "." + path.lstrip(".")
    sep = "" if path.startswith(".") else "."
    head = "<<%s>>" % obj.Label
    if obj.Document is not doc:
        head = "%s#%s" % (obj.Document.Name, head)
    r = head + sep + path
    if mate_prop(obj) == "Distance" and path.lstrip(".") == "Distance":
        r = "abs(%s)" % r
    return r


def _to_freecad(doc, text, units=None, target=None, missing=None, _cells=None):
    asm = _asm(doc)
    if asm is None:
        return _ORIG["to_freecad"](doc, text, units, target, missing, _cells=_cells)
    from . import equations as eq
    sym = eq._doc_length(doc)[0]

    def ref(m):
        name = m.group(1)
        if not ("@" in name and (_COMP.match(name) or mate_prop(next(iter(doc.getObjectsByLabel(name.split("@", 1)[1])), None)))):
            return None
        got = _dimension_path(doc, name)
        if got is None:
            return None
        obj, path = got
        return eq._in_doc_units(_ref_text(eq, doc, obj, path, target), eq._kind(obj, path) or
                                ("len" if path.lstrip(".") == "Distance" else
                                 "deg" if path.lstrip(".") == "Angle" else None), sym)
    held = []

    def hold(m):
        r = ref(m)
        if r is None:
            return m.group(0)
        held.append(r)
        return " FWAEQ%dX " % (len(held) - 1)   # put back after FreeCAD's own pass (it reads "1 mm" in it as a length)
    pre = re.sub(r'"([^"]+)"', hold, text)
    out = _ORIG["to_freecad"](doc, pre, units, target, missing, _cells=_cells)
    out = re.sub(r"\s*FWAEQ(\d+)X\s*", lambda m: held[int(m.group(1))], out)
    if target is not None and mate_prop(target[0]) == "Distance" and target[1].lstrip(".") == "Distance" \
            and _side(target[0]) < 0 and out.strip():
        out = "-1 * (%s)" % out             # FreeCAD keeps the side in the sign; the equation gives the size
    return out


_XDOC = re.compile(r"(\w+)#(?:<<([^>]+)>>|(\w+))(\.Constraints(?:\.\w+|\[\d+\])|\.\w+)")
_MATE = re.compile(r"abs\((?:<<([^>]+)>>|(\w+))\.Distance\)")


def _to_sw(doc, expr, units=None, owner=None, _display=None):
    asm = _asm(doc)
    if asm is None or not expr:
        return _ORIG["to_sw"](doc, expr, units, owner, _display=_display)
    e = expr.strip()
    if owner is not None and mate_prop(owner) == "Distance":
        m = re.match(r"^-1\s*\*\s*(.+)$", e)     # FreeCAD may drop the brackets: -1 * (a) * 1 mm
        if m:
            e = m.group(1)

    def xdoc(m):
        d = App.listDocuments().get(m.group(1))
        if d is None:
            return m.group(0)
        label = m.group(2) or m.group(3)
        hits = d.getObjectsByLabel(label)
        obj = hits[0] if hits else d.getObject(label)
        if obj is None:
            return m.group(0)
        if d is doc:
            return "<<%s>>%s" % (obj.Label, m.group(4))
        c = component_of(asm, d)
        if c is None:
            return m.group(0)
        return '"%s@%s.Part"' % (_ORIG["sw_name"](obj, m.group(4)), c.Label)
    e = _XDOC.sub(xdoc, e)

    def mate(m):
        label = m.group(1) or m.group(2)
        hits = doc.getObjectsByLabel(label)
        j = hits[0] if hits else doc.getObject(label)
        return '"D1@%s"' % j.Label if j is not None and mate_prop(j) == "Distance" else m.group(0)
    e = _MATE.sub(mate, e)
    return _ORIG["to_sw"](doc, e, units, owner, _display=_display)


# ============================================================================= r2: driving a component's dimension
META_DRIVE = "FreeWorks:AsmEqDrive"      # json {left name: FreeCAD expression read in the assembly}


def drives(doc):
    try:
        got = json.loads(dict(doc.Meta).get(META_DRIVE, "") or "{}")
        return got if isinstance(got, dict) else {}
    except Exception:
        return {}


def _set_drive(doc, name, expr):
    now = drives(doc)
    if expr is None and name not in now:
        return
    if expr is None:
        now.pop(name, None)
    else:
        now[name] = expr
    meta = dict(doc.Meta)
    if now:
        meta[META_DRIVE] = json.dumps(now)
    else:
        meta.pop(META_DRIVE, None)
    doc.Meta = meta


def _is_component_dim(name):
    return _COMP.match(name.strip().strip('"')) is not None


def _norm(name):
    return name.strip().strip('"')


def _key(doc, name):
    """The equation's name as the box shows it (Part1-1 typed: Part1<1>), for the driven list."""
    asm = _asm(doc)
    got = _dimension_path(doc, name) if asm is not None else None
    if got is not None:
        c = component_of(asm, got[0].Document)
        if c is not None:
            return "%s@%s.Part" % (_ORIG["sw_name"](got[0], got[1]), c.Label)
    return _norm(name)


def _owned(obj, path):
    """The part's own equation drives it."""
    return any(p.lstrip(".") == path.lstrip(".") for p, _e in getattr(obj, "ExpressionEngine", []) or [])


def _write(obj, path, value):
    """Puts value (a Quantity or number) into the part's dimension. True when it changed."""
    p = path.lstrip(".")
    q = value if hasattr(value, "Value") else App.Units.Quantity(float(value))
    m = re.match(r"^Constraints(?:\.(\w+)|\[(\d+)\])$", p)
    if m:
        i = int(m.group(2)) if m.group(2) else next(k for k, c in enumerate(obj.Constraints) if c.Name == m.group(1))
        c = obj.Constraints[i]
        import math
        now = c.Value
        new = math.radians(q.Value) if c.Type == "Angle" else q.Value     # an angle's Quantity is in degrees
        if abs(now - new) < 1e-9:
            return False
        obj.setDatum(i, App.Units.Quantity(q.Value, App.Units.Angle if c.Type == "Angle" else App.Units.Length))
        return True
    cur = obj.getPropertyByName(p)
    now = float(getattr(cur, "Value", cur))
    if abs(now - q.Value) < 1e-9:
        return False
    setattr(obj, p, q if hasattr(cur, "Value") else q.Value)
    return True


def push(doc):
    """Writes each driven component dimension from the assembly's equations. Returns the part documents changed."""
    asm = _asm(doc)
    if asm is None:
        return []
    changed = []
    for name, expr in drives(doc).items():
        got = _dimension_path(doc, name)
        if got is None:
            continue
        obj, path = got
        if _owned(obj, path):
            _fw_log("asmequations:owned:" + name, "driven by the part's own equation")
            continue
        try:
            value = asm.evalExpression(expr)
            if _write(obj, path, value) and obj.Document not in changed:
                changed.append(obj.Document)
        except Exception as _fw_err:
            _fw_log("asmequations:push:" + name, _fw_err)
    for d in changed:
        d.recompute()
    return changed


def drive_error(doc, name):
    """Why a driven dimension is not written, or ""."""
    got = _dimension_path(doc, name)
    if got is None:
        return "Not found: %s (the component or its dimension is gone)" % _norm(name)
    obj, path = got
    if _owned(obj, path):
        return "The part's own equation drives %s; the assembly's is not used" % _norm(name)
    try:
        _ = _asm(doc).evalExpression(drives(doc)[_key(doc, name)])
    except Exception as error:
        return str(error)
    return ""


class _Rebuilt:
    busy = False

    def slotRecomputedDocument(self, doc):
        if _Rebuilt.busy or not enabled() or META_DRIVE not in dict(getattr(doc, "Meta", {}) or {}):
            return
        _Rebuilt.busy = True
        try:
            if push(doc):
                from . import asmrebuild
                asmrebuild.part_driven(doc)     # the mates on the parts as rebuilt
        except Exception as _fw_err:
            _fw_log("asmequations:rebuilt", _fw_err)
        finally:
            _Rebuilt.busy = False


_OBSERVER = []


def _set_equation(doc, left, right):
    if _asm(doc) is None or not _is_component_dim(left):
        return _ORIG["set_equation"](doc, left, right)
    from . import equations as eq
    name = _norm(left)
    got = _dimension_path(doc, name)
    if got is None:
        raise ValueError("No dimension called %s" % left)
    obj, path = got
    name = _key(doc, name)
    if not right.strip():
        _set_drive(doc, name, None)
        _ORIG["_set_pending"](doc, name, None)
        return obj, path
    if eq.missing_names(doc, right):
        _ORIG["_set_pending"](doc, name, right.strip().lstrip("=").strip())
        return obj, path
    expr = _to_freecad(doc, right, target=(obj, path))
    try:
        _asm(doc).evalExpression(expr)
    except Exception as error:
        raise ValueError(eq._refused(left, error))
    _ORIG["_set_pending"](doc, name, None)
    _set_drive(doc, name, expr)
    if push(doc):
        doc.recompute()
    return obj, path


def _equations(doc):
    out = _ORIG["equations"](doc)
    if _asm(doc) is None:
        return out
    for name, expr in drives(doc).items():
        got = _dimension_path(doc, name)
        if got is not None:
            out.append((got[0], got[1], expr))
    return out


def _delete_equation(doc, obj, path):
    if _asm(doc) is not None and obj is not None and obj.Document is not doc:
        c = component_of(_asm(doc), obj.Document)
        name = "%s@%s.Part" % (_ORIG["sw_name"](obj, path), c.Label) if c is not None else _sw_name(obj, path)
        _set_drive(doc, name, None)
        _ORIG["_set_pending"](doc, name, None)
        return None
    return _ORIG["delete_equation"](doc, obj, path)


def _set_pending(doc, name, text):
    # the box's "pend" row stands for a driven component dimension: emptied or deleted there, the equation goes
    if text is None and _asm(doc) is not None and _is_component_dim(name) and _key(doc, name) in drives(doc):
        _set_drive(doc, _key(doc, name), None)
    return _ORIG["_set_pending"](doc, name, text)


def _patch_box(eq):
    box = getattr(eq, "EquationsDialog", None)
    if box is None or getattr(box, "_fw_asmequations", False):
        return
    box._fw_asmequations = True
    eq_row, edited = box._eq_row, box._edited

    def _eq_row_(self, parent, o, path, expr):
        item = eq_row(self, parent, o, path, expr)
        try:
            if item is not None and _asm(self.doc) is not None and o.Document is not self.doc:
                # a component's dimension: its row edits and deletes by name (the box finds the others by object name)
                name = _sw_name(o, path)
                item.setData(0, eq.KIND, ("pend", name))
                why = drive_error(self.doc, name)
                if why:
                    self._mark(item, why)
        except Exception as _fw_err:
            _fw_log("asmequations:row", _fw_err)
        return item

    def _edited_(self, item, col):
        try:
            kind = item.data(0, eq.KIND) or ("none",)
            text = item.text(col).strip()
            if kind[0] == "addeq" and col == 0 and _asm(self.doc) is not None and _is_component_dim(text):
                # Add equation with a component's dimension: the equation starts at its value now
                got = _dimension_path(self.doc, text)
                if got is None:
                    self.status.setText("No dimension or feature called %s" % text)
                else:
                    self._tx()
                    _set_equation(self.doc, text, eq._number(*got))
                    from . import safe_later as _sl
                    _sl.later(0, self.refresh, self, "tree")
                return None
        except Exception as error:
            self.status.setText(str(error))
            return None
        return edited(self, item, col)

    box._eq_row = _eq_row_
    box._edited = _edited_


def install():
    from . import equations as eq
    if getattr(eq, "_fw_asmequations", False):
        return
    eq._fw_asmequations = True
    for name in ("dimensions", "dimension_path", "sw_name", "to_freecad", "to_sw", "equations", "set_equation",
                 "delete_equation", "_set_pending"):
        _ORIG[name] = getattr(eq, name)
    eq.dimensions = _dimensions
    eq.dimension_path = _dimension_path
    eq.sw_name = _sw_name
    eq.to_freecad = _to_freecad
    eq.to_sw = _to_sw
    eq.equations = _equations
    eq.set_equation = _set_equation
    eq.delete_equation = _delete_equation
    eq._set_pending = _set_pending
    try:
        _patch_box(eq)
    except Exception as _fw_err:
        _fw_log("asmequations:box", _fw_err)
    if not _OBSERVER:
        _OBSERVER.append(_Rebuilt())
        App.addDocumentObserver(_OBSERVER[0])
