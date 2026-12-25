# SPDX-License-Identifier: LGPL-2.1-or-later
"""More kept System Options that now do something (features thread, features/65).

- Import > Perform full entity check and repair errors: after a STEP/IGES import each new shape
  is checked; an invalid one is repaired (Part's fix) and the report view says so.
- Import > Solid and Surface (fh183): an IGES or STEP of loose surfaces is knit into one imported body,
  a solid where the faces close up (Try forming solid(s)), or a surface body (Knit surface(s)).
- Import > Automatically run Import Diagnostics - healing: when an imported shape still has
  faulty faces or gaps, asks to run Import Diagnostics (Yes opens it).
- Performance > Update mass properties while saving document: the mass, volume, area and centre
  of mass are stored in the file at save (Meta FreeWorks:SavedMassProperties), read back by
  saved_mass_properties(doc) without a rebuild.
- Performance > Enhanced graphics performance: FreeCAD's vertex buffer objects (View UseVBO).
- Backup/Recover > Remove backups older than 7 days (off by default): after a save, the saved
  document's own FreeCAD backups beside it (name.FCStd1, name.FCStd2..., name.*.FCBak) older than
  7 days are deleted. Nothing else is touched.
- General > Restore File Associations (button): .FCStd files open in this FreeCAD again (Windows:
  your own HKEY_CURRENT_USER file class; Linux: xdg-mime).
- General > Check for solutions when the program crashes: when FreeCAD did not close normally last
  time, a box at start offers FreeWorks Rx and a community search (once per crash; one marker file per
  running FreeCAD, so a second FreeCAD or a check run never sets it off, crashnotice050).
- Collaboration > Add shortcut menu items for multi-user environment: File > Make Read-Only and
  Get Write Access (with Enable multi-user environment): the file's write permission off / on.
- Messages > Automatically dismiss reference and update messages after 10 seconds: a one-button reference or
  update message (named FW_ReferenceMessage / FW_UpdateMessage, or marked by its caller) closes itself after 10 s.
- Backup/Recover > Auto-recover folder: a folder typed there gets a copy of each document's
  auto-recover data every auto-recover interval in a separate private folder.
- Display > Show open edges of surfaces in different color: a surface body's open edges take the
  Colors page's "Surfaces, Open Edges" colour after each rebuild (off: their own colour back).
- Selection > Enable selection through transparency: a picked spot on a body 10 % or more
  transparent selects what is behind it; hold Shift to pick the transparent body itself.
- Collaboration > Enable multi-user environment + Check if files opened read-only have been
  modified by other users + Check files every (minutes): documents opened from read-only files are
  watched; when the file changes on disk you are asked to reload it.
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
import os
import re

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

MASS_META = "FreeWorks:SavedMassProperties"
IMPORT_MODULES = ("ImportGui", "Import", "Mesh")
MESH_EXTS = (".stl", ".obj", ".off", ".ply", ".3mf", ".amf", ".bms", ".smf", ".nas", ".bdf")
MESH_LIMIT = 50000          # export87: more triangles than this stay a graphics body (as SolidWorks warns)
log = []                    # what was done, for checks


def _kept(page, text, default):
    try:
        from . import optionspages
        return optionspages.stored(page, text, default)
    except Exception as _fw_err:
        _fw_log("optionsextras2.py:63", _fw_err)
        return default


# --------------------------------------------------------------------------- import check
KNIT_LIMIT = 5000           # fh183: more loose faces than this are left as they came (sewing takes too long)


def _pieces(doc, new):
    """fh183: the loose surface pieces of an import, by the group they came in ([(group or None, [objects])]):
    new Part features with faces and no solid. A group (the reader's LinkGroup) counts only when all it holds
    is such pieces and it sits at the top of the tree; pieces at the top count when there is more than one, or
    the one holds faces that are not joined."""
    loose = [o for o in new if not o.Shape.isNull() and o.Shape.Faces and not o.Shape.Solids]
    out = []
    groups = {}
    top = []
    for o in loose:
        parents = [x for x in o.InList if x.TypeId in ("App::LinkGroup", "App::Part", "App::DocumentObjectGroup")]
        if not parents:
            top.append(o)
        elif len(parents) == 1:
            groups.setdefault(parents[0].Name, (parents[0], []))[1].append(o)
    for g, objs in groups.values():
        held = list(getattr(g, "ElementList", None) or getattr(g, "Group", None) or [])
        if g.InList or sorted(x.Name for x in held) != sorted(x.Name for x in objs):
            continue
        out.append((g, objs))
    if len(top) > 1:
        out.append((None, top))
    elif top:
        sh = top[0].Shape
        if len(sh.Faces) > sum(len(x.Faces) for x in sh.Shells):
            out.append((None, top))     # one body of faces the reader did not join
    return out


def face_looks(objs):
    """[(face, its look)] of imported objects, to put the colors back when their faces are sewn: that gives the faces another
    order. [] when all have one look."""
    out = []
    try:
        for o in objs:
            looks = list(getattr(o.ViewObject, "ShapeAppearance", None) or ())
            faces = o.Shape.Faces
            if looks and faces:
                out += zip(faces, looks if len(looks) == len(faces) else looks[:1] * len(faces))
    except Exception as _fw_err:
        _fw_log("optionsextras2.py:face_looks", _fw_err)
        return []
    return out if len({_colors(m) for _f, m in out}) > 1 else []


def _colors(look):
    return tuple(round(c, 4) for c in look.DiffuseColor[:3]) + (round(look.Transparency, 4),)


def keep_looks(obj, was):
    """Gives each face of obj the look that the face at its place had (was, see face_looks)."""
    if not was or obj.ViewObject is None or not obj.Shape.Faces:
        return
    try:
        import bisect
        from . import saveas
        rows = sorted(((f.CenterOfMass, f.Area, k) for k, (f, _m) in enumerate(was)), key=lambda r: r[0].x)
        places, near = [r[0].x for r in rows], 1e-5 * max(obj.Shape.BoundBox.DiagonalLength, 1.0)
        boxes, looks = None, []
        for f in obj.Shape.Faces:
            at, area = f.CenterOfMass, f.Area
            first, last = bisect.bisect_left(places, at.x - near), bisect.bisect_right(places, at.x + near)
            found = [k for p, a, k in rows[first:last]
                     if (p - at).Length <= near and abs(a - area) <= 1e-4 * max(a, area)]
            if not found:                   # a piece of a face, or one that was repaired
                if boxes is None:
                    boxes = [g.BoundBox for g, _m in was]
                    for box in boxes:
                        box.enlarge(0.5 + 0.02 * box.DiagonalLength)
                found = [saveas._face_under(f, [g for g, _m in was], boxes)]
            looks.append(was[found[0]][1])
        now = list(obj.ViewObject.ShapeAppearance)
        if [_colors(m) for m in looks] != [_colors(m) for m in now]:
            obj.ViewObject.ShapeAppearance = looks
    except Exception as _fw_err:
        _fw_log("optionsextras2.py:keep_looks", _fw_err)


def _knit(faces, solid):
    """The faces sewn together; with solid, each closed shell made a solid. None when nothing joined."""
    import Part
    shape = Part.Compound(faces)
    try:
        from . import sewtol
        shape = sewtol.joined(faces)
    except Exception as _fw_err:
        _fw_log("optionsextras2.py:knit", _fw_err)
        return None
    shells = shape.Shells
    if not shells or len(shells) >= len(faces):
        return None             # nothing joined
    if not solid:
        return shape
    parts = []
    for sh in shells:
        made = None
        if sh.isClosed():
            try:
                made = Part.Solid(sh)
                if made.Volume < 0:
                    made.complement()
                if not made.isValid():
                    made = None
            except Exception:
                made = None
        parts.append(made if made is not None else sh)
    held = {}
    for sh in shells:
        for g in sh.Faces:
            held.setdefault(g.hashCode(), []).append(g)
    loose = [f for f in shape.Faces if not any(f.isSame(g) for g in held.get(f.hashCode(), ()))]
    parts += loose
    return parts[0] if len(parts) == 1 else Part.Compound(parts)


def knit_imported(doc, new):
    """fh183: Options > Import > Solid and Surface, as SolidWorks does it with an IGES or STEP of loose surfaces:
    Try forming solid(s) sews the pieces and makes a solid where they close up, Knit surface(s) sews them into
    one surface body, Do not knit leaves them. The pieces become one imported body (Imported1) in place of the
    reader's faces one by one. Returns the new objects of the import as they are after it."""
    mode = _kept("Import", "Solid and Surface", "Try forming solid(s)")
    if mode not in ("Try forming solid(s)", "Knit surface(s)"):
        return new
    for group, objs in _pieces(doc, new):
        faces = [f for o in objs for f in o.Shape.Faces]
        if len(faces) > KNIT_LIMIT:
            App.Console.PrintMessage("Import: %d surface pieces were left unknit (more than %d).\n" % (len(faces), KNIT_LIMIT))
            continue
        shape = _knit(faces, mode == "Try forming solid(s)")
        if shape is None:
            continue
        if group is None and len(objs) == 1:
            objs[0].Shape = shape       # one body: knit in place
            kind = "solid" if shape.Solids else "surface body"
            log.append(("knit", len(faces), kind))
            App.Console.PrintMessage("Import: %d surface pieces were knit into one %s.\n" % (len(faces), kind))
            continue
        body = doc.addObject("Part::Feature", "Imported")
        body.Shape = shape
        body.Label = "Imported"
        try:
            src = objs[0].ViewObject if App.GuiUp else None
            if src is not None and body.ViewObject is not None:
                body.ViewObject.ShapeColor = src.ShapeColor
        except Exception as _fw_err:
            _fw_log("optionsextras2.py:knit colour", _fw_err)
        gone = {o.Name for o in objs}
        if group is not None:
            gone.add(group.Name)
        new = [o for o in new if o.Name not in gone]
        for o in objs:
            try:
                doc.removeObject(o.Name)
            except Exception as _fw_err:
                _fw_log("optionsextras2.py:knit remove", _fw_err)
        if group is not None:
            try:
                doc.removeObject(group.Name)
            except Exception as _fw_err:
                _fw_log("optionsextras2.py:knit group", _fw_err)
        new.append(body)
        kind = "solid" if body.Shape.Solids else "surface body"
        log.append(("knit", len(faces), kind))
        App.Console.PrintMessage("Import: %d surface pieces were knit into one %s.\n" % (len(faces), kind))
    if any(o.Label == "Imported" for o in new):
        used = {o.Label for o in doc.Objects if o.Label != "Imported"}
        n = 1
        for o in new:
            if o.Label == "Imported":
                while "Imported%d" % n in used:
                    n += 1
                o.Label = "Imported%d" % n
                used.add(o.Label)
    doc.recompute()
    return new


def check_imported(doc, before):
    """The new objects of an import: knit loose surfaces, repair invalid shapes, offer Import Diagnostics."""
    new = [o for o in doc.Objects if o.Name not in before and hasattr(o, "Shape") and o.TypeId == "Part::Feature"]
    was, shapes = face_looks(new), {o.Name: o.Shape.hashCode() for o in new}
    try:
        new = knit_imported(doc, new)
    except Exception as error:
        App.Console.PrintWarning("Import: the surfaces were not knit: %s\n" % error)
    _name_imported(doc, new)
    faulty = []
    for obj in new:
        shape = obj.Shape
        if shape.isNull():
            continue
        if _kept("Import", "Perform full entity check and repair errors", True) and not shape.isValid():
            fixed = shape.copy()
            try:
                fixed.fix(1e-7, 1e-7, 1e-3)
            except Exception as _fw_err:
                _fw_log("optionsextras2.py:79", _fw_err)
            if fixed.isValid():
                obj.Shape = fixed
                log.append(("repaired", obj.Label))
                App.Console.PrintMessage("Import: %s had errors and was repaired.\n" % obj.Label)
        try:
            from . import importdiag
            if _unknit() and not obj.Shape.Shells and not obj.Shape.Solids:
                continue            # faces left apart on purpose: healing would sew them
            if importdiag.problems(obj.Shape):
                faulty.append(obj)
        except Exception as _fw_err:
            _fw_log("optionsextras2.py:89", _fw_err)
    if faulty and _kept("Import", "Automatically run Import Diagnostics - healing", True):
        # fh236: SolidWorks heals on import when this is on, and asks only about what is still faulty
        faulty = [o for o in faulty if not _auto_heal(o)]
    for obj in new:
        if was and shapes.get(obj.Name) != obj.Shape.hashCode():
            keep_looks(obj, was)
    if faulty:
        log.append(("diagnostics", faulty[0].Label))
        if App.GuiUp and not os.environ.get("FREEWORKS_QUIET"):
            QtCore.QTimer.singleShot(300, lambda o=faulty[0]: _ask_diagnostics(o))
    return new


_READER_NAME = re.compile(r"^((Open CASCADE|OpenCASCADE|Open Cascade).*(translator|STEP|IGES).*|(Compound|Solid|Shell|Shape)\d*)$", re.I)


def _name_imported(doc, objs):
    """imp113: a body the STEP / IGES file gives no name (the reader writes "Open CASCADE STEP translator 7.8 2",
    an IGES file "Compound")
    is named Imported1, Imported2..., as SolidWorks names an imported feature."""
    used = {o.Label for o in doc.Objects}
    n = 1
    for obj in objs:
        try:
            if not _READER_NAME.match(obj.Label or ""):
                continue
            while "Imported%d" % n in used:
                n += 1
            obj.Label = "Imported%d" % n
            used.add(obj.Label)
        except Exception as _fw_err:
            _fw_log("optionsextras2.py:name_imported", _fw_err)


def _mesh_solids(shape):
    """The closed shells of a sewn mesh as solids, a shell inside another as its hollow. None when one is open."""
    import Part
    from . import safesolid
    shells = shape.Shells
    if not shells or not all(sh.isClosed() for sh in shells) or sum(len(sh.Faces) for sh in shells) != len(shape.Faces):
        return None
    solids = [safesolid.solid(sh) for sh in shells]
    for s in solids:
        if s.Volume < 0:
            s.reverse()
    around, boxes = [], [s.BoundBox for s in solids]        # around, of each: those it lies in
    for i, s in enumerate(solids):
        corner = s.Vertexes[0].Point
        around.append([k for k, other in enumerate(solids) if k != i and boxes[k].isInside(boxes[i])
                       and other.isInside(corner, 1e-6, False)])
    out = []
    for i, s in enumerate(solids):
        if len(around[i]) % 2:
            continue            # a hollow: added to its body
        hollows = [solids[k] for k in range(len(solids)) if len(around[k]) == len(around[i]) + 1 and i in around[k]]
        out.append(safesolid.solid(Part.Compound(s.Shells + [h.Shells[0].reversed() for h in hollows])) if hollows else s)
    return (out[0] if len(out) == 1 else Part.Compound(out)) if all(s.isValid() for s in out) else None


def mesh_to_body(mesh, solid, tolerance=0.05):
    """A Part shape from a mesh: one planar face per triangle, sewn; a solid when solid and the faces close, one for
    each closed body in the mesh."""
    import Part
    shape = Part.Shape()
    shape.makeShapeFromMesh(mesh.Topology, tolerance, True)
    try:
        shape.sewShape()
    except Exception as _fw_err:
        _fw_log("optionsextras2.py:sew", _fw_err)
    if solid:
        try:
            from . import safesolid
            body = _mesh_solids(shape)
            if body is not None:
                return body
            body = safesolid.solid(Part.Shell(shape.Faces))
            if body.isValid() and body.Volume < 0:
                body.reverse()
            if body.isValid():
                return body
        except Exception as _fw_err:
            _fw_log("optionsextras2.py:mesh_solid", _fw_err)
    try:
        return Part.Shell(shape.Faces)
    except Exception:
        return shape


MESH_UNIT_MM = {"Millimeters": 1.0, "Centimeters": 10.0, "Meters": 1000.0, "Inches": 25.4, "Feet": 304.8}
UNITLESS_MESH = (".stl", ".obj", ".off", ".ply")


def mesh_unit_factor():
    return MESH_UNIT_MM.get(str(_kept("Import", "Unit (STL, OBJ, OFF, PLY)", "Millimeters")), 1.0)


PLY_UNIT = re.compile(rb"^comment[ \t]+units?[ \t]*[:=]?[ \t]*([A-Za-z]+)[ \t]*\r?$", re.I | re.M)
PLY_UNIT_MM = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "in": 25.4, "ft": 304.8, "microns": 0.001,
               **{name.lower(): mm for name, mm in MESH_UNIT_MM.items()}}


def ply_unit(path):
    """(name, mm) of the unit a PLY names in its header, as "comment Unit: Inches" that Save As writes; None when it
    names none."""
    if os.path.splitext(str(path))[1].lower() != ".ply":
        return None
    try:
        with open(path, "rb") as f:
            head = f.read(65536).partition(b"end_header")[0]
    except OSError:
        return None
    found = PLY_UNIT.search(head)
    name = found.group(1).decode("ascii") if found else ""
    return (name, PLY_UNIT_MM[name.lower()]) if name.lower() in PLY_UNIT_MM else None


def _scale_mesh_import(doc, before, ext=None, path=""):
    """imp117: Import > Mesh body options > Unit (SolidWorks'): an STL / OBJ / OFF / PLY carries no unit, so its
    numbers are read in the unit picked (an STL written in inches comes in at its size, not 25.4 times too small).
    A PLY that names its unit is read in that one."""
    named = ply_unit(path)
    factor = named[1] if named else mesh_unit_factor()
    if factor == 1.0 or (ext is not None and ext not in UNITLESS_MESH):
        return 0
    n = 0
    for obj in [o for o in doc.Objects if o.Name not in before and o.TypeId == "Mesh::Feature"]:
        try:
            m = obj.Mesh.copy()
            mat = App.Matrix()
            mat.scale(factor, factor, factor)
            m.transform(mat)
            obj.Mesh = m
            n += 1
        except Exception as _fw_err:
            _fw_log("optionsextras2.py:mesh_unit", _fw_err)
    if n and named:
        App.Console.PrintMessage("Import: read in %s, the unit the file names.\n" % named[0])
    elif n:
        App.Console.PrintMessage("Import: read in %s (Options > Import > Mesh body options > Unit).\n"
                                 % _kept("Import", "Unit (STL, OBJ, OFF, PLY)", "Millimeters"))
    return n


def check_mesh_imported(doc, before, ext=None, path=""):
    """export87: Import > Mesh body options > Import as (SolidWorks): Graphics Body keeps FreeCAD's mesh object;
    Solid Body and Surface Body replace it by a Part body of its triangles (an open mesh gives a surface body)."""
    _scale_mesh_import(doc, before, ext, path)
    mode = str(_kept("Import", "Import as", "Graphics Body"))
    if mode not in ("Solid Body", "Surface Body"):
        return []
    made = []
    for obj in [o for o in doc.Objects if o.Name not in before and o.TypeId == "Mesh::Feature"]:
        mesh = obj.Mesh
        if mesh.CountFacets > MESH_LIMIT:
            log.append(("mesh kept", obj.Label))
            App.Console.PrintWarning("Import: %s has %d triangles, more than %d: it stays a graphics body.\n"
                                     % (obj.Label, mesh.CountFacets, MESH_LIMIT))
            continue
        shape = mesh_to_body(mesh, mode == "Solid Body")
        body = doc.addObject("Part::Feature", obj.Name + "Body")
        body.Shape = shape
        label = obj.Label
        try:
            colour = obj.ViewObject.ShapeColor if obj.ViewObject is not None else None
        except Exception:
            colour = None
        doc.removeObject(obj.Name)
        body.Label = label
        if colour is not None and body.ViewObject is not None:
            body.ViewObject.ShapeColor = colour
        kind = "solid" if shape.Solids else "surface"
        log.append(("mesh " + kind, label))
        if mode == "Solid Body" and kind != "solid":
            App.Console.PrintWarning("Import: %s is not closed, so it was made a surface body.\n" % label)
        made.append(body)
    if made:
        doc.recompute()
    return made


def _file_name(obj):
    """The imported body as the question names it: the file's name (the body's own when it has one)."""
    try:
        if obj.Label.startswith("Imported") and obj.Document.Label:
            return "%s (%s)" % (obj.Document.Label, obj.Label)
    except Exception as _fw_err:
        _fw_log("optionsextras2.py:file_name", _fw_err)
    return obj.Label


def _unknit():
    return _kept("Import", "Solid and Surface", "Try forming solid(s)") == "Do not knit"


def _auto_heal(obj):
    """Import Diagnostics' Heal All on an imported body; True when nothing faulty is left. The open sides of a surface
    body are not filled: a tube, a cup or two sheets at an angle came in as a solid with faces the file does not have.
    Heal All on the Import Diagnostics page still fills them."""
    try:
        from . import importdiag
        before = importdiag.problems(obj.Shape)
        solids = obj.Shape.Solids
        healed = importdiag.heal_all(obj.Shape, fill=bool(solids) and sum(len(s.Faces) for s in solids) >= len(obj.Shape.Faces))
        left = importdiag.problems(healed)
        if left < before and not healed.isNull():
            obj.Shape = healed
            log.append(("healed", obj.Label))
            App.Console.PrintMessage("Import Diagnostics: %s had %d faulty faces or gaps, %d left.\n"
                                     % (obj.Label, before, left))
        return left == 0
    except Exception as _fw_err:
        _fw_log("optionsextras2.py:_auto_heal", _fw_err)
        return False


def _ask_diagnostics(obj):
    try:
        from . import importdiag
        if obj.Shape.isNull() or not importdiag.problems(obj.Shape):
            return          # the reader's later pass (Part after ImportGui) left a good solid: no question
    except Exception:
        return
    answer = QtWidgets.QMessageBox.question(
        Gui.getMainWindow(), "Import Diagnostics",
        "%s has faulty faces or gaps. Do you want to run Import Diagnostics on the part?" % _file_name(obj),
        QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No)
    if answer == QtWidgets.QMessageBox.Yes:
        from . import importdiag
        Gui.Selection.clearSelection()
        Gui.Selection.addSelection(obj)
        importdiag.run(obj)


def _wrap(module, name):
    fn = getattr(module, name, None)
    if fn is None or getattr(fn, "_freeworks", False):
        return

    def wrapped(filename, *args, **kw):
        docname = args[0] if args else kw.get("docname")
        doc = App.getDocument(docname) if docname and docname in App.listDocuments() else None
        before = {o.Name for o in doc.Objects} if doc is not None else set()
        ext = os.path.splitext(str(filename))[1].lower()
        out = bodies = None
        if module.__name__ == "Mesh" and ext in (".3mf", ".amf"):
            from . import tmfread
            bodies = tmfread.read(str(filename))
        if bodies is None:
            out = fn(filename, *args, **kw)
        else:                   # with its unit and every copy; as FreeCAD's: open() makes a document, insert() takes one
            tmfread.insert(App.newDocument() if name == "open" else doc or App.ActiveDocument or App.newDocument(),
                           str(filename), bodies)
        try:
            if ext in (".step", ".stp", ".iges", ".igs", ".brep", ".brp"):
                target = doc or App.ActiveDocument
                if target is not None:
                    check_imported(target, before)
            elif ext in MESH_EXTS:
                target = doc or App.ActiveDocument
                if target is not None:
                    check_mesh_imported(target, before, ext, str(filename))
        except Exception as error:
            App.Console.PrintLog("FreeCAD import check: %s\n" % error)
        return out
    wrapped._freeworks = True
    setattr(module, name, wrapped)


def hook_imports():
    import importlib
    for mod in IMPORT_MODULES:
        try:
            m = importlib.import_module(mod)
        except Exception:
            continue
        _wrap(m, "insert")
        _wrap(m, "open")


# --------------------------------------------------------------------------- mass properties on save
def mass_properties(doc):
    bodies = [o for o in doc.Objects if o.TypeId == "PartDesign::Body"] or \
        [o for o in doc.Objects if o.TypeId == "Part::Feature" and o.InList == []]
    volume = area = 0.0
    moment = App.Vector()
    for b in bodies:
        s = b.Shape
        if s.isNull() or not s.Solids:
            continue
        volume += s.Volume
        area += s.Area
        moment += s.CenterOfMass * s.Volume
    density = 1000.0
    try:
        from . import material
        density = float(material.density(doc) or density)
    except Exception as _fw_err:
        _fw_log("optionsextras2.py:167", _fw_err)
    centre = moment * (1.0 / volume) if volume else App.Vector()
    return {"volume_mm3": volume, "area_mm2": area, "mass_kg": volume * 1e-9 * density,
            "centre_mm": [centre.x, centre.y, centre.z], "density_kg_m3": density}


def store_mass_properties(doc):
    if not _kept("Performance", "Update mass properties while saving document", False):
        return None
    props = mass_properties(doc)
    meta = dict(doc.Meta)
    meta[MASS_META] = json.dumps(props)
    doc.Meta = meta
    log.append(("mass", doc.Name))
    return props


def saved_mass_properties(doc):
    try:
        return json.loads(dict(doc.Meta).get(MASS_META, "") or "null")
    except Exception:
        return None


# --------------------------------------------------------------------------- graphics
def apply_graphics():
    on = bool(_kept("Performance", "Enhanced graphics performance", True))
    App.ParamGet("User parameter:BaseApp/Preferences/View").SetBool("UseVBO", on)
    return on


# --------------------------------------------------------------------------- multi-user
def read_only(path):
    """The file can't be written by you (or has its read-only attribute)."""
    import stat
    return not os.access(path, os.W_OK) or not (os.stat(path).st_mode & stat.S_IWUSR)


class ReadOnlyWatch(QtCore.QObject):
    def __init__(self):
        super().__init__()
        self.seen = {}
        self.asked = set()
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.check)
        self.restart()

    def restart(self):
        minutes = max(1, int(_kept("Collaboration", "Check files every (minutes)", 20) or 20))
        self.timer.start(minutes * 60000)

    def active(self):
        return bool(_kept("Collaboration", "Enable multi-user environment", False)) and \
            bool(_kept("Collaboration", "Check if files opened read-only have been modified by other users", False))

    def changed(self):
        """Read-only documents whose file changed since it was first seen: [doc]."""
        out = []
        for name in App.listDocuments():
            doc = App.getDocument(name)
            path = doc.FileName
            if not path or not os.path.exists(path) or not read_only(path):
                continue
            mtime = os.path.getmtime(path)
            first = self.seen.setdefault(path, mtime)
            if mtime > first + 1e-6 and path not in self.asked:
                out.append(doc)
        return out

    def check(self):
        if not self.active():
            return []
        from . import recovery
        if recovery.busy():
            return []           # fh259: asked on a later check: a Reload while a file opens or rebuilds ended FreeCAD
        from . import scratchdoc
        found = self.changed()
        changes = [(doc, doc.FileName) for doc in found]
        for doc, path in changes:
            if not scratchdoc.is_open(doc) or doc.FileName != path or not os.path.isfile(path) or not read_only(path):
                continue
            self.asked.add(path)
            log.append(("modified", doc.Label))
            if App.GuiUp and not os.environ.get("FREEWORKS_QUIET"):
                self._ask(doc)
        return found

    def _ask(self, doc):
        from . import filecmds, recovery, scratchdoc
        if not scratchdoc.is_open(doc):
            return
        path = doc.FileName
        title = "Modified by another user"
        try:
            state = filecmds._reload_plan(doc)
            if state.modified:
                QtWidgets.QMessageBox.warning(
                    Gui.getMainWindow(), title,
                    "%s changed on disk. Save your edits under a new name before reloading."
                    % os.path.basename(path))
                return
            answer = QtWidgets.QMessageBox.question(
                Gui.getMainWindow(), title,
                "%s was changed by another user since you opened it.\nReload it now?" % os.path.basename(path),
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No, QtWidgets.QMessageBox.No)
            if answer != QtWidgets.QMessageBox.Yes:
                return
            if recovery.busy():
                self.asked.discard(path)
                return
            if not read_only(path):
                raise RuntimeError("File access changed. Use File > Reload to review it.")
            # The question can run callbacks. Recheck the original owner,
            # file identity, edit state and undo count before closing anything.
            again = filecmds._reload_checked(doc, state)
            filecmds.set_read_only(again, True)
            self.seen[path] = os.path.getmtime(path)
            self.asked.discard(path)
        except Exception as error:
            QtWidgets.QMessageBox.warning(Gui.getMainWindow(), title, "Reload stopped. %s" % error)


# --------------------------------------------------------------------------- backups
BACKUP_DAYS = 7


def backups_of(path, include_archive=True):
    """Exact FreeCAD backup names for this model, excluding links and directories."""
    import re
    if not path or not os.path.isabs(path):
        return []
    folder, name = os.path.split(path)
    stem, ext = os.path.splitext(name)
    if not stem or ext.lower() != ".fcstd" or not os.path.isdir(folder):
        return []
    # The stem follows the platform's case rules. Match the whole suffix, so
    # saving Gear cannot move Gearbox.FCBak, Gear.FCStd.notes or a directory.
    match = re.compile(re.escape(os.path.normcase(stem)) +
                       r"(?i:\.fcstd[0-9]+|(?:\.[0-9]+(?:-[0-9]+)+)?\.fcbak)")
    out = []
    for n in os.listdir(folder):
        if not match.fullmatch(os.path.normcase(n)):
            continue
        candidate = os.path.join(folder, n)
        try:
            if len(_copy_stamp(candidate)) == 4:
                out.append(candidate)
        except OSError:
            continue
    if include_archive:
        archive = _backup_folder_of(path)
        if archive:
            out.extend(backups_of(os.path.join(archive, name), include_archive=False))
    return out


def _backup_folder_of(path):
    """fh230: the Backup folder path's backups go to (Backup/Recover > Backup folder), or None while they stay beside it."""
    try:
        if _kept("Fixed", "Save backup files in the same location as the original", True):
            return None
        from . import optionsextras4
        return optionsextras4.project_backup_folder(path)
    except Exception as _fw_err:
        _fw_log("optionsextras2.py:backup_folder", _fw_err)
        return None


def remove_old_backups(path, days=BACKUP_DAYS, now=None):
    """Deletes path's backups older than days, beside it and in the Backup folder. The removed paths."""
    import time
    if not _kept("Backup/Recover", "Remove backups older than 7 days", False):
        return []
    now = now or time.time()
    gone = []
    found = backups_of(path)
    for b in found:
        try:
            stamp = _copy_stamp(b)
            if len(stamp) == 4 and now - stamp[3] / 1e9 > days * 86400 and _copy_stamp(b) == stamp:
                os.remove(b)
                gone.append(b)
        except OSError as error:
            App.Console.PrintLog("FreeCAD: backup %s: %s\n" % (b, error))
    if gone:
        log.append(("backups", len(gone)))
        App.Console.PrintMessage("Removed %d backup(s) older than %d days of %s\n"
                                 % (len(gone), days, os.path.basename(path)))
    return gone


# --------------------------------------------------------------------------- file associations
def _exe():
    import sys
    home = App.getHomePath()
    for p in (os.path.join(home, "bin", "freecad.exe"), os.path.join(home, "bin", "FreeCAD.exe"),
              os.path.join(home, "bin", "freecad"), os.path.join(home, "bin", "FreeCAD")):
        if os.path.exists(p):
            return p
    return sys.executable


def association_plan():
    """What Restore File Associations writes: [(where, value)]."""
    exe = _exe()
    if os.name == "nt":
        cls = r"Software\Classes"
        return [(cls + r"\.FCStd", "FreeCAD.Document"),
                (cls + r"\FreeCAD.Document", "FreeCAD Document"),
                (cls + r"\FreeCAD.Document\DefaultIcon", '"%s",0' % exe),
                (cls + r"\FreeCAD.Document\shell\open\command", '"%s" "%%1"' % exe)]
    return [("xdg-mime default", "org.freecad.FreeCAD.desktop application/x-extension-fcstd")]


def restore_file_associations(dialog=None, apply=True):
    plan = association_plan()
    ok = True
    if apply:
        try:
            if os.name == "nt":
                import winreg
                for key, value in plan:
                    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as k:
                        winreg.SetValueEx(k, "", 0, winreg.REG_SZ, value)
                try:
                    import ctypes
                    ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)
                except Exception as _fw_err:
                    _fw_log("optionsextras2.py:338", _fw_err)
            else:
                import subprocess
                subprocess.call(["xdg-mime", "default", "org.freecad.FreeCAD.desktop", "application/x-extension-fcstd"])
        except Exception as error:
            ok = False
            App.Console.PrintWarning("Restore File Associations: %s\n" % error)
    log.append(("associations", ok))
    if App.GuiUp and not os.environ.get("FREEWORKS_QUIET"):
        QtWidgets.QMessageBox.information(dialog or Gui.getMainWindow(), "Restore File Associations",
                                          ".FCStd files open in this FreeCAD again." if ok else
                                          "The file associations could not be changed (see the report view).")
    return ok, plan


# --------------------------------------------------------------------------- crash check
# crashnotice050: one marker FILE per running FreeCAD (folder FreeWorks-sessions in the profile's data folder),
# not one shared setting. The old shared setting (SessionOpen in user.cfg) gave false notices: a second FreeCAD
# on the same profile saw the first one's "open" flag, user.cfg kept "open" whenever it was saved mid-session and
# that run then ended without a clean close (a stopped check run, an exit crash after the work was done), and the
# flag stayed set across starts. Now a start only counts a marker whose FreeCAD is gone, claims it by deleting it
# (so one crash gives one notice, even with two FreeCADs starting at once), and never counts a FreeCAD that is
# still running. Check runs (a .py script on the command line, FREEWORKS_QUIET or FREEWORKS_NO_SESSION set) write
# no marker and show no notice. Old SessionOpen values are removed.
SESSION = "SessionOpen"             # the old shared flag: only removed now
SESSION_FOLDER = "FreeWorks-sessions"
SESSION_EXT = ".run"
_session = {"marker": None, "skipped": None, "found": []}


def _fw():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks")


def session_folder():
    return os.path.join(App.getUserAppDataDir(), SESSION_FOLDER)


def _created(pid=None):
    """Start time of a process as an int (Windows FILETIME), or 0 when unknown. Guards against a reused pid."""
    if os.name != "nt":
        return 0
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        # The current process pseudo-handle is pointer-sized (-1). Without
        # argtypes ctypes narrows it to a C int on 64-bit Windows.
        k32.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        k32.GetProcessTimes.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.GetCurrentProcess.restype = wintypes.HANDLE
        own = pid is None
        handle = k32.GetCurrentProcess() if own else k32.OpenProcess(0x1000, False, int(pid))
        if not handle:
            return 0
        try:
            times = [wintypes.FILETIME() for _ in range(4)]
            if not k32.GetProcessTimes(handle, *[ctypes.byref(t) for t in times]):
                return 0
            return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime
        finally:
            if not own:
                k32.CloseHandle(handle)
    except Exception as _fw_err:
        _fw_log("optionsextras2.py:created", _fw_err)
        return 0


def process_alive(pid, created=0):
    """True while the FreeCAD that wrote a marker still runs. When unsure, True (no false notice)."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.restype = wintypes.HANDLE
            handle = k32.OpenProcess(0x1000, False, pid)        # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return ctypes.get_last_error() == 5             # access denied: it exists
            try:
                code = wintypes.DWORD()
                if k32.GetExitCodeProcess(handle, ctypes.byref(code)) and code.value != 259:   # STILL_ACTIVE
                    return False
            finally:
                k32.CloseHandle(handle)
            if created:
                now = _created(pid)
                if now and now != int(created):
                    return False                                # the pid now belongs to another program
            return True
        except Exception as _fw_err:
            _fw_log("optionsextras2.py:alive", _fw_err)
            return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _check_run(argv=None, environ=None):
    """A scripted check run (not a person's FreeCAD): it writes no marker and shows no notice."""
    environ = os.environ if environ is None else environ
    if environ.get("FREEWORKS_QUIET") or environ.get("FREEWORKS_NO_SESSION"):
        return True
    if argv is None:
        import sys
        argv = list(getattr(sys, "argv", []) or [])
    return any(str(a).lower().endswith(".py") for a in argv[1:])


def _read_marker(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def crashed_sessions(folder=None, alive=None):
    """Markers left by FreeCADs that are gone, each claimed (deleted) by this call: [marker data]. A marker that
    cannot be read is claimed too (a crash while it was written). Markers of running FreeCADs stay."""
    folder = folder or session_folder()
    alive = alive or process_alive
    found = []
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return found
    own = _session.get("marker")
    for name in names:
        if not name.endswith(SESSION_EXT):
            continue
        path = os.path.join(folder, name)
        if own and os.path.normcase(path) == os.path.normcase(own):
            continue
        data = _read_marker(path)
        if data is not None and alive(data.get("pid"), data.get("created", 0)):
            continue
        try:
            os.remove(path)             # the claim: only one FreeCAD can remove it
        except OSError:
            continue
        found.append(data or {"file": name})
    return found


def crashed_last_time():
    """True when this start found a FreeCAD that did not close normally (its marker claimed at start)."""
    return bool(_session["found"])


def _write_marker(folder=None):
    import time
    folder = folder or session_folder()
    os.makedirs(folder, exist_ok=True)
    pid = os.getpid()
    created = _created()
    path = os.path.join(folder, "%d-%d%s" % (pid, created, SESSION_EXT))
    data = {"pid": pid, "created": created, "started": time.time(), "profile": App.getUserAppDataDir()}
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, path)
    _session["marker"] = path
    return path


def _drop_old_flag():
    try:
        _fw().RemBool(SESSION)
    except Exception as _fw_err:
        _fw_log("optionsextras2.py:old_flag", _fw_err)


def start_session(argv=None, environ=None):
    _drop_old_flag()
    if _check_run(argv, environ):
        _session["skipped"] = True
        return False
    _session["skipped"] = False
    _session["found"] = crashed_sessions()
    was = bool(_session["found"])
    try:
        _write_marker()
    except Exception as _fw_err:
        _fw_log("optionsextras2.py:marker", _fw_err)
    app = QtWidgets.QApplication.instance()
    if app is not None:
        app.aboutToQuit.connect(_end_session)
    if was and _kept("General", "Check for solutions when the program crashes", True):
        log.append(("crash", True))
        if App.GuiUp and not os.environ.get("FREEWORKS_QUIET"):
            QtCore.QTimer.singleShot(4000, crash_box)
    return was


def _end_session():
    """A clean close: this FreeCAD's marker goes (also after uninstall: it is FreeWorks' own file), and the folder
    when it is empty. Done at aboutToQuit, so a crash later in shutdown, after the work is closed, gives no notice."""
    path = _session.get("marker")
    if not path:
        return
    try:
        os.remove(path)
    except OSError as _fw_err:
        _fw_log("optionsextras2.py:end_session", _fw_err)
    _session["marker"] = None
    try:
        os.rmdir(os.path.dirname(path))     # only when empty
    except OSError:
        pass


def crash_box():
    box = QtWidgets.QMessageBox(Gui.getMainWindow())
    box.setWindowTitle("FreeCAD")
    box.setIcon(QtWidgets.QMessageBox.Information)
    box.setText("FreeCAD did not close normally last time.")
    box.setInformativeText("FreeCAD Rx gathers what support needs; the community may already have a solution.\n"
                           "Auto-recover offers your unsaved work when FreeCAD has it.")
    rx = box.addButton("FreeCAD Rx...", QtWidgets.QMessageBox.ActionRole)
    search = box.addButton("Search the Community...", QtWidgets.QMessageBox.ActionRole)
    box.addButton(QtWidgets.QMessageBox.Close)
    box.setModal(False)

    def done(_result=None):
        if box.clickedButton() is rx:
            Gui.runCommand("SWStyle_Rx", 0)
        elif box.clickedButton() is search:
            from . import helpmenu
            helpmenu.search_community("crash FreeCAD %s" % ".".join(App.Version()[:2]))
    box.finished.connect(done)
    box.show()
    _crash_box[:] = [box]
    return box


_crash_box = []


# --------------------------------------------------------------------------- multi-user menu items
def multiuser_menus():
    return bool(_kept("Collaboration", "Enable multi-user environment", False)) and \
        bool(_kept("Collaboration", "Add shortcut menu items for multi-user environment", False))


def _access_target(doc, path, lock):
    """Recheck the live document and file before a save or permission change."""
    from . import filecmds, filelock, saveas, scratchdoc
    if not scratchdoc.is_open(doc) or doc.FileName != path:
        raise RuntimeError("The original file is no longer open.")
    saveas._require_full_document(doc)
    if filecmds.requires_save_as(doc) or (lock and filecmds.is_read_only(doc)):
        raise PermissionError(filecmds.read_only_message(doc))
    stamp = _copy_stamp(path)
    if len(stamp) != 4 or os.stat(path).st_nlink > 1 or saveas._open_elsewhere(doc, path) is not None:
        raise PermissionError("Choose a separate file before changing write access.")
    if filelock.enabled() and filelock.held_by_other(path):
        raise PermissionError("The file is in use or its lock could not be verified.")
    if filelock.changed_on_disk(doc):
        raise PermissionError("The file changed on disk. Review it before changing write access.")
    if read_only(path) == lock:
        raise PermissionError("File access has already changed.")
    return stamp


def _change_access(doc, lock, ask=True):
    import stat
    from . import filecmds, scratchdoc, swsave
    if not scratchdoc.is_open(doc) or not doc.FileName:
        return False
    path = doc.FileName
    title = "Make Read-Only" if lock else "Get Write Access"
    try:
        before = _access_target(doc, path, lock)
        if lock and ask and (filecmds._modified(doc) or doc.isTouched()):
            if not App.GuiUp or os.environ.get("FREEWORKS_QUIET"):
                return False
            answer = QtWidgets.QMessageBox.question(
                Gui.getMainWindow(), title, "Save the changes to %s first?" % doc.Label,
                QtWidgets.QMessageBox.Save | QtWidgets.QMessageBox.Cancel, QtWidgets.QMessageBox.Cancel)
            if answer != QtWidgets.QMessageBox.Save:
                return False
            if _access_target(doc, path, lock) != before:
                raise RuntimeError("The file changed during confirmation.")
            if not swsave.save(doc, ask_dependents=False):
                return False
            # A successful save can replace the underlying file.
            before = _access_target(doc, path, lock)
            if filecmds._modified(doc):
                raise RuntimeError("The document has further unsaved edits.")
        mode = os.stat(path).st_mode
        if _access_target(doc, path, lock) != before:
            raise RuntimeError("The file changed before access could be updated.")
        if lock:
            mode &= ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)
        else:
            mode |= stat.S_IWUSR
        os.chmod(path, mode)
        if read_only(path) != lock:
            raise PermissionError("The requested file access could not be obtained.")
        if filecmds.is_read_only(doc) != lock:
            filecmds.set_read_only(doc, lock)
        if not scratchdoc.is_open(doc) or doc.FileName != path or filecmds.is_read_only(doc) != lock:
            raise RuntimeError("Check file permissions and the open document's read-only status.")
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: %s. %s\n" % (title, error))
        if App.GuiUp and not os.environ.get("FREEWORKS_QUIET"):
            QtWidgets.QMessageBox.warning(Gui.getMainWindow(), title, str(error))
        return False
    log.append(("readonly" if lock else "writable", doc.Label))
    if App.GuiUp:
        try:
            status = "read-only" if lock else "write access"
            Gui.getMainWindow().statusBar().showMessage("%s: %s" % (doc.Label, status), 5000)
        except Exception as error:
            _fw_log("optionsextras2.py:access status", error)
    return True


def make_read_only(doc=None, ask=True):
    return _change_access(doc or App.ActiveDocument, True, ask)


def get_write_access(doc=None):
    return _change_access(doc or App.ActiveDocument, False)


class _FileCmd:
    def __init__(self, text, tip, run, want_ro):
        self.text, self.tip, self.run, self.want_ro = text, tip, run, want_ro

    def GetResources(self):
        return {"MenuText": self.text, "ToolTip": self.tip, "CmdType": "ForEdit"}

    def IsActive(self):
        return True             # fh231: NO DEAD CONTROLS; a click that cannot act says what to do first

    def ready(self):
        doc = App.ActiveDocument
        return bool(doc is not None and doc.FileName and os.path.exists(doc.FileName)
                    and read_only(doc.FileName) == self.want_ro)

    def Activated(self):
        if self.ready():
            self.run()
            return
        not_ready(self.text)


NOT_READY = {
    "nodoc": "%s works on a document saved in a file, and nothing here is ready for it yet. Open the document, or save "
             "it with File > Save, then use %s again.",
    "Make Read-Only": "Make Read-Only gives up write access to the file of the active document. %s is read-only "
                      "already. Use File > Get Write Access to change it again.",
    "Get Write Access": "Get Write Access takes write access to the file of the active document. %s can be changed "
                        "already. Use File > Make Read-Only to give up write access.",
}


def not_ready(text):
    """fh231: the "what to do first" Message page (notready.py) for Make Read-Only / Get Write Access."""
    doc = App.ActiveDocument
    if doc is None or not doc.FileName or not os.path.exists(doc.FileName):
        message = NOT_READY["nodoc"] % (text, text)
    else:
        message = NOT_READY[text] % os.path.basename(doc.FileName)
    try:
        from . import notready
        notready.TEXTS[text] = message
        if notready.show(text):
            return message
    except Exception as _fw_err:
        _fw_log("optionsextras2.py:not_ready", _fw_err)
    try:
        Gui.getMainWindow().statusBar().showMessage(message, 8000)
    except Exception as _fw_err:
        _fw_log("optionsextras2.py:not_ready-bar", _fw_err)
    return message


def register():
    if not App.GuiUp:
        return
    for name, cmd in (("SWStyle_MakeReadOnly", _FileCmd("Make Read-Only", "Gives up write access to this file",
                                                        make_read_only, False)),
                      ("SWStyle_GetWriteAccess", _FileCmd("Get Write Access", "Takes write access to this file",
                                                          get_write_access, True))):
        if Gui.Command.get(name) is None:
            Gui.addCommand(name, cmd)


# --------------------------------------------------------------------------- auto-dismiss
# fh197: which boxes are reference and update messages is decided by the box, not by English words in its text (in an
# Italian FreeCAD "riferimento" matched nothing, and FreeWorks' own software-update boxes were closed after 10 s):
# a box named here, or one its caller marks with the "fw_dismissable" property
DISMISS_NAMES = ("FW_ReferenceMessage", "FW_UpdateMessage")


def mark_dismissable(box):
    """For a caller: this one-button box is a reference or update message (Options > Messages may close it)."""
    try:
        box.setProperty("fw_dismissable", True)
    except Exception as _fw_err:
        _fw_log("optionsextras2.py:mark_dismissable", _fw_err)
    return box


def dismissable(box):
    if not isinstance(box, QtWidgets.QMessageBox) or len(box.buttons()) > 1:
        return False
    try:
        return box.objectName() in DISMISS_NAMES or box.property("fw_dismissable") is True
    except Exception:
        return False


def _close_if_shown(box):
    """The box may be gone by now (answered, or its parent closed): shiboken raises on it then."""
    try:
        if box.isVisible():
            box.close()
    except RuntimeError as _fw_err:
        _fw_log("optionsextras2.py:493", _fw_err)


class Dismisser(QtCore.QObject):
    def eventFilter(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
        if event.type() == QtCore.QEvent.Show and isinstance(obj, QtWidgets.QMessageBox):
            if _kept("Messages/Errors/Warnings",
                     "Automatically dismiss reference and update messages after 10 seconds", True) and dismissable(obj):
                log.append(("dismiss", obj.text()[:40]))
                QtCore.QTimer.singleShot(DISMISS_MS, lambda b=obj: _close_if_shown(b))
        return False


DISMISS_MS = 10000


# --------------------------------------------------------------------------- auto-recover folder
def recover_folder():
    text = str(_kept("Backup/Recover", "Auto-recover folder", "") or "")
    return text if text and os.path.isdir(text) else ""


SESSION_FILE = "fw_session.txt"


# Per-session ownership is established only by creating a fresh directory.
# A document name, a PID or a recovery file in a folder is never ownership.
_recovery_copies = {}


def _copy_stamp(path):
    """Identify a directory or unchanged ordinary file without following links."""
    import stat
    st = os.lstat(path)
    if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400):
        raise OSError("Linked recovery entry: %s" % path)
    if stat.S_ISDIR(st.st_mode):
        return (st.st_dev, st.st_ino)
    if stat.S_ISREG(st.st_mode):
        return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
    raise OSError("Unsupported recovery entry: %s" % path)


def _discard_copy(entries):
    """Remove only paths created by this copy, children before parents."""
    try:
        # Check parents first. Never descend through a replaced directory.
        for path, stamp in entries.items():
            if _copy_stamp(path) != stamp:
                return False
        for path, stamp in reversed(list(entries.items())):
            if len(stamp) == 2:
                os.rmdir(path)  # a new, unrelated file keeps its folder intact
            else:
                os.unlink(path)
        return True
    except OSError as error:
        _fw_log("optionsextras2.py:retire recovery", error)
        return False


def drop_recovery_copy(doc_name, folder=None, doc=None):
    """Only retire a snapshot we actually made for this document."""
    saved = _recovery_copies.get(doc_name)
    if saved is None:
        return False
    owner, root, entries = saved
    if doc is not None and owner is not doc:
        return False
    if folder is not None and os.path.normcase(os.path.realpath(folder)) != root:
        return False
    del _recovery_copies[doc_name]
    return _discard_copy(entries)


def _recovery_sources(src, data, meta):
    """Record the pair together, including the contents of unpacked folders."""
    stamps = {}

    def collect(rel):
        path = os.path.join(src, rel)
        stamps[rel] = _copy_stamp(path)
        if len(stamps[rel]) == 2:
            for child in os.listdir(path):
                collect(os.path.join(rel, child))

    collect(meta)
    if len(stamps[meta]) != 4:
        raise OSError("Recovery metadata must be a file")
    collect(data)
    return stamps


def _copy_entry(src, dst, entries, stamp):
    import shutil
    if _copy_stamp(src) != stamp:
        raise OSError("Recovery source changed before copy")
    if len(stamp) == 2:
        os.mkdir(dst)
        entries[dst] = _copy_stamp(dst)
    else:
        with open(src, "rb") as source, open(dst, "xb") as target:
            shutil.copyfileobj(source, target)
        entries[dst] = _copy_stamp(dst)
        if _copy_stamp(src) != stamp or entries[dst][2] != stamp[2]:
            raise OSError("Recovery data changed during copy")
        shutil.copystat(src, dst, follow_symlinks=False)
        entries[dst] = _copy_stamp(dst)


def copy_recovery(folder=None):
    """Publish a private snapshot only after copying the recovery data."""
    import tempfile
    from . import recovery
    folder = folder or recover_folder()
    if not folder or recovery.busy():
        return []
    root = os.path.normcase(os.path.realpath(folder))
    done = []
    for name, doc in App.listDocuments().items():
        entries = {}
        try:
            src = getattr(doc, "TransientDir", "")
            if not src or not os.path.isdir(src):
                continue
            src = os.path.normcase(os.path.realpath(src))
            if root == src or root.startswith(src + os.sep):
                continue
            data = recovery.FILE
            if not os.path.isfile(os.path.join(src, data)):
                data = recovery.FOLDER
                if not os.path.isfile(os.path.join(src, data, "Document.xml")):
                    continue
            if not os.path.isfile(os.path.join(src, recovery.META)):
                continue
            source = _recovery_sources(src, data, recovery.META)
            dst = tempfile.mkdtemp(prefix="FW-Recovery-", dir=root)
            entries[dst] = _copy_stamp(dst)
            for item, stamp in source.items():
                _copy_entry(os.path.join(src, item), os.path.join(dst, item), entries, stamp)
            with open(os.path.join(dst, recovery.META), "rb") as meta:
                recovery.validate_snapshot(os.path.join(dst, data), meta.read(),
                                           unpacked=data == recovery.FOLDER)
            if (App.listDocuments().get(name) is not doc or recovery.busy()
                    or os.path.normcase(os.path.realpath(doc.TransientDir)) != src
                    or source != _recovery_sources(src, data, recovery.META)
                    or (data == recovery.FOLDER and os.path.lexists(os.path.join(src, recovery.FILE)))):
                raise OSError("Recovery source changed during refresh")
            marker = os.path.join(dst, SESSION_FILE)
            with open(marker, "x", encoding="ascii") as f:
                f.write(str(os.getpid()))
            entries[marker] = _copy_stamp(marker)
        except (OSError, RuntimeError, ValueError) as error:
            _discard_copy(entries)
            _fw_log("optionsextras2.py:copy recovery", error)
            continue
        previous = _recovery_copies.get(name)
        _recovery_copies[name] = (doc, root, entries)
        if previous and previous[0] is doc:
            _discard_copy(previous[2])
        done.append(name)
    return done


# --------------------------------------------------------------------------- open edges
OPEN_EDGE_COLOR = (0.35, 0.65, 1.0)
_edge_colors = {}           # (doc, obj) -> the LineColorArray before we coloured it


def _open_edge_color():
    try:
        from . import optionspages
        return optionspages.kept_color("Surfaces, Open Edges", OPEN_EDGE_COLOR)
    except Exception:
        return OPEN_EDGE_COLOR


_SURF = {}          # (doc, obj) -> (shape key, is a surface body); a big drawing asks hundreds of times


def _shape_key(s):
    """The inner shape: obj.Shape gives a new copy on every read, but its hashCode is the same
    until the object is rebuilt."""
    try:
        return (s.hashCode(), s.ShapeType)
    except Exception:
        return None


_SOLID_ONLY = ("PartDesign::FeatureAddSub", "PartDesign::DressUp", "PartDesign::Transformed", "PartDesign::Boolean")


def _same_skip_on():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("AfterRebuildSkipSame", True)
    except Exception:
        return True


def _surface(obj):
    try:
        if any(obj.isDerivedFrom(t) for t in _SOLID_ONLY):
            return False    # extapps/70: always a solid; reading its Shape copies it (2 ms each on a big part)
        if obj.TypeId == "PartDesign::Body" and _same_skip_on():
            # AfterRebuildSkipSame: a Body's shape is its Tip's; a solid-only Tip makes it a solid.
            # Reading the Body's Shape copies it (13 ms each on an 806-face part, 4 times per rebuild).
            tip = getattr(obj, "Tip", None)
            if tip is not None and any(tip.isDerivedFrom(t) for t in _SOLID_ONLY):
                return False
        s = obj.Shape
        if s.isNull():
            return False
        key = (obj.Document.Name, obj.Name)
        k = _shape_key(s)
        hit = _SURF.get(key)
        if hit is not None and k is not None and hit[0] == k:
            return hit[1]
        if s.ShapeType == "Solid":
            result = False
        else:
            result = bool(s.Faces) and not s.Solids
        _SURF[key] = (k, result)
        return result
    except Exception:
        return False


_OPEN_DONE = {}     # (doc, obj) -> (shape key, line colour, open colour) last coloured


def _restore_edge_colors(key, vo):
    _OPEN_DONE.pop(key, None)
    if key in _edge_colors:
        try:
            vo.LineColorArray = _edge_colors[key]
            del _edge_colors[key]
        except Exception as _fw_err:
            _fw_log("optionsextras2.py:610", _fw_err)


def _boundary_colors(edges, opens, base, colour):
    """Keep display order and use topology to distinguish hash collisions."""
    buckets = {}
    for edge in opens:
        buckets.setdefault(edge.hashCode(), []).append(edge)
    return [colour if any(edge.isSame(o) for o in buckets.get(edge.hashCode(), ()))
            else base for edge in edges]


def apply_open_edges(doc):
    """Colours or restores open edges on doc's surface bodies. The objects coloured."""
    if not App.GuiUp or doc is None:
        return []
    on = bool(_kept("Display", "Show open edges of surfaces in different color", True))
    done = []
    from . import importdiag
    for obj in doc.Objects:
        key = (doc.Name, obj.Name)
        vo = getattr(obj, "ViewObject", None)
        if vo is None or "LineColorArray" not in vo.PropertiesList:
            continue
        if not on or not _surface(obj):
            _restore_edge_colors(key, vo)
            continue
        shape = obj.Shape
        base = tuple(vo.LineColor)[:3]
        colour = _open_edge_color()
        mark = (_shape_key(shape), base, tuple(colour)[:3])
        if _OPEN_DONE.get(key) == mark and key in _edge_colors:
            done.append(obj.Name)          # already coloured for this very shape
            continue
        opens = importdiag.open_edges(shape)
        if not opens:
            # A sewn shell can be closed without becoming a solid.
            _restore_edge_colors(key, vo)
            continue
        if key not in _edge_colors:
            _edge_colors[key] = list(vo.LineColorArray)
        vo.LineColorArray = _boundary_colors(shape.Edges, opens, base, colour)
        _OPEN_DONE[key] = mark
        done.append(obj.Name)
    return done


# --------------------------------------------------------------------------- selection through transparency
THROUGH = 10                # percent
_through = set()            # (doc, obj) made unselectable here
PICKABLE = set()            # (doc, obj) a page shows see-through to be clicked (Trim Surface pieces)


def _shift():
    return bool(QtWidgets.QApplication.keyboardModifiers() & QtCore.Qt.ShiftModifier)


_rotor = [0]


def _tick_docs():
    """The 1.5 s check: the active document and one other in turn, so a build of hundreds of part
    documents costs one or two documents a tick, not all of them (Shift, save and Options still do all)."""
    names = list(App.listDocuments())
    if not names:
        return []
    out = []
    active = App.ActiveDocument
    if active is not None:
        out.append(active)
    _rotor[0] = (_rotor[0] + 1) % len(names)
    other = App.getDocument(names[_rotor[0]])
    if other is not None and other is not active:
        out.append(other)
    return out


def _busy():
    """fh261: a document is being opened or rebuilt (recovery.busy, fh259); False when fh259 is not in."""
    try:
        from . import recovery
        busy = getattr(recovery, "busy", None)
        return bool(busy()) if busy is not None else False
    except Exception as _fw_err:
        _fw_log("optionsextras2.py:busy", _fw_err)
        return True


def _body_like(obj):
    """Selection through transparency is for see-through bodies and faces (SolidWorks): sketches,
    planes, axes, points and other wire or datum objects stay pickable whatever their Transparency
    (a closed sketch has a Transparency of its own and was made unpickable: video follow-along wf)."""
    try:
        if obj.isDerivedFrom("Part::Part2DObject") or obj.isDerivedFrom("Part::Datum") \
                or obj.isDerivedFrom("App::OriginFeature") or obj.isDerivedFrom("App::Origin"):
            return False
        shape = getattr(obj, "Shape", None)
        return shape is None or bool(shape.Faces)
    except Exception:
        return True


def _all_faces_through(vo):
    """SolidWorks picks through see-through faces only: a body whose faces carry their own appearances
    (an opaque face on a see-through feature, usage run vd184) stays pickable while any face is opaque.
    FreeCAD's object Transparency is only the first face's."""
    try:
        mats = list(vo.ShapeAppearance)
    except Exception:
        return True
    if len(mats) <= 1:
        return True
    return all(m.Transparency * 100.0 >= THROUGH - 0.01 for m in mats)


def apply_through(doc=None, tick=False):
    """Transparent bodies let picks through (unselectable in the view) unless Shift is held."""
    if not App.GuiUp:
        return []
    on = bool(_kept("Selection", "Enable selection through transparency", True)) and not _shift()
    if doc is not None:
        docs = [doc]
    elif tick:
        docs = _tick_docs()
    else:
        docs = [App.getDocument(n) for n in App.listDocuments()]
    now = []
    from . import cleanfiles, docgen
    for d in docs:
        was = cleanfiles._modified(d)
        objects = d.Objects
        if tick:
            # A tick only looks for view-only changes (a body made transparent): after a document change it
            # walks every object, else a slice of them per pass (a full walk took 120 ms on 10 000 objects)
            key = (d.Name, on)
            if _THROUGH_GEN.get(key) == docgen.generation():
                objects = docgen.slice_of("through:" + d.Name, objects, THROUGH_SLICE)
        for obj in objects:
            vo = getattr(obj, "ViewObject", None)
            if vo is None:
                continue
            try:
                vo.Transparency, vo.Selectable      # fh261: read once, not two PropertiesList lists per object a pass
            except AttributeError:
                continue
            key = (d.Name, obj.Name)
            if key in PICKABLE:
                if key in _through:
                    vo.Selectable = True
                    _through.discard(key)
                continue
            want = on and vo.Visibility and vo.Transparency >= THROUGH and _body_like(obj) and _all_faces_through(vo)
            if want and vo.Selectable and key not in _through:
                vo.Selectable = False
                _through.add(key)
            elif not want and key in _through:
                vo.Selectable = True
                _through.discard(key)
            if key in _through:
                now.append(obj.Name)
        cleanfiles._keep_modified(d, was)       # no edit of the file: neither after a Save nor by the Shift key
        if tick:
            _THROUGH_GEN[(d.Name, on)] = docgen.generation()    # after our own Selectable writes
    return now


_THROUGH_GEN = {}       # (document, on) -> generation of the last full pass
THROUGH_SLICE = 1500    # objects a tick looks at when nothing in the document changed


def unmark(doc):
    """Our view-only marks off for doc (before a save)."""
    for key in [k for k in _through if k[0] == doc.Name]:
        obj = doc.getObject(key[1])
        if obj is not None and obj.ViewObject is not None:
            obj.ViewObject.Selectable = True
        _through.discard(key)
    for key in [k for k in _edge_colors if k[0] == doc.Name]:
        obj = doc.getObject(key[1])
        old = _edge_colors.pop(key)
        if obj is not None and obj.ViewObject is not None:
            try:
                obj.ViewObject.LineColorArray = old
            except Exception as _fw_err:
                _fw_log("optionsextras2.py:713", _fw_err)


class _ShiftWatch(QtCore.QObject):
    def eventFilter(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
        if event.type() in (QtCore.QEvent.KeyPress, QtCore.QEvent.KeyRelease) and \
                event.key() == QtCore.Qt.Key_Shift and not event.isAutoRepeat():
            QtCore.QTimer.singleShot(0, lambda: _safe_through())
        return False


def _safe_through(tick=False):
    if tick and _busy():
        return              # fh261: the 1.5 s pass waits while a file opens or rebuilds (it walked every object then)
    if tick:
        from . import docgen
        if docgen.interacting():
            return          # not during a drag or a zoom: the next tick catches up
    try:
        apply_through(tick=tick)
    except Exception as error:
        App.Console.PrintLog("FreeCAD: selection through transparency: %s\n" % error)


class _Watch:
    def slotRecomputedDocument(self, doc):
        QtCore.QTimer.singleShot(0, lambda d=doc: _safe_open_edges(d))

    def slotStartSaveDocument(self, doc, filename):
        unmark(doc)
        try:
            from . import configmanager
            configmanager.save_display_data(doc)
        except Exception as _fw_err:
            _fw_log("optionsextras2.py:743", _fw_err)
        try:
            store_mass_properties(doc)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: mass properties on save: %s\n" % error)

    def slotFinishSaveDocument(self, doc, filename):
        QtCore.QTimer.singleShot(0, lambda d=doc: (_safe_through(), _safe_open_edges(d)))
        try:
            from . import tessave          # Image Quality > Save tessellation with part document
            tessave.after_save(doc, filename or doc.FileName)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: save tessellation: %s\n" % error)
        try:
            path = filename or doc.FileName
            if path and doc.FileName and os.path.normcase(os.path.realpath(path)) == os.path.normcase(os.path.realpath(doc.FileName)):
                remove_old_backups(path)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: old backups: %s\n" % error)


_installed = []


def install():
    if _installed:
        return _installed[0]
    hook_imports()
    watch = _Watch()
    App.addDocumentObserver(watch)
    ro = ReadOnlyWatch()
    register()
    try:
        from . import docstyle         # part Document Properties applied to the part
        docstyle.install()
    except Exception as error:
        App.Console.PrintLog("FreeCAD docstyle: %s\n" % error)
    from . import events           # the add-on's one application filter (interface land263)
    dismiss = Dismisser()
    events.register("optionsextras2-dismiss", (QtCore.QEvent.Show,), dismiss.eventFilter)
    shift = _ShiftWatch()
    events.register("optionsextras2-shift", (QtCore.QEvent.KeyPress, QtCore.QEvent.KeyRelease), shift.eventFilter)
    through = QtCore.QTimer()
    through.timeout.connect(lambda: _safe_through(True))
    through.start(1500)
    recover = QtCore.QTimer()
    minutes = App.ParamGet("User parameter:BaseApp/Preferences/Document").GetInt("AutoSaveTimeout", 15) or 15
    recover.timeout.connect(lambda: _safe_copy())
    recover.start(max(1, minutes) * 60000 + 5000)
    try:
        start_session()
    except Exception as _fw_err:
        _fw_log("optionsextras2.py:793", _fw_err)
    try:
        apply_graphics()
    except Exception as _fw_err:
        _fw_log("optionsextras2.py:797", _fw_err)
    _installed.append({"watch": watch, "readonly": ro, "dismiss": dismiss, "recover": recover,
                       "shift": shift, "through": through})
    return _installed[0]


def _safe_open_edges(doc):
    try:
        name = doc.Name
    except Exception:
        return              # the document closed before the timer fired
    try:
        if name in App.listDocuments():
            from . import cleanfiles
            was = cleanfiles._modified(doc)
            apply_open_edges(doc)
            cleanfiles._keep_modified(doc, was)     # only a color on the screen: a part with a surface was marked
                                                    # as changed right after every Save
    except Exception as error:
        App.Console.PrintLog("FreeCAD: open edges: %s\n" % error)


def _safe_copy():
    try:
        copy_recovery()
    except Exception as error:
        App.Console.PrintLog("FreeCAD: auto-recover folder: %s\n" % error)


def refresh():
    """After the Options box is saved."""
    try:
        apply_graphics()
        _safe_through()
        if App.ActiveDocument is not None:
            _safe_open_edges(App.ActiveDocument)
            from . import docstyle
            docstyle._safe(docstyle.apply_all, App.ActiveDocument)
        if _installed:
            _installed[0]["readonly"].restart()
    except Exception as error:
        App.Console.PrintLog("FreeCAD options2: %s\n" % error)
