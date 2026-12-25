# SPDX-License-Identifier: LGPL-2.1-or-later
"""Document Properties > Sheet Metal (and Sheet Metal MBD) on the Flat-Pattern, as SolidWorks shows them.

Flat pattern colors: Bend Lines - Up Direction / Down Direction / Hems colour each bend line by the way
its bend goes (seen from the fixed face), Form Features colours the edges of forming tool marks,
Model Edges the flat's own edges, Flat Pattern Sketch Color the sketches drawn on the flat, Bounding
Box the bounding box. Bend notes: "UP  90°  R 1" at each bend line (Display sheet metal bend notes,
Bend note style Above / Below / With Leader / Inline; MBD Bend line notes Show/Hide, Bend direction
Up/Down or Arrow, Bend angle, Inner radius). Show fixed face tints the fixed face, Show grain
direction draws the grain arrow.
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
import Part

PAGE = "Sheet Metal"
MBD = "Sheet Metal MBD"
GROUP = "Flat-Pattern"
HEM_ANGLE = 179.0       # a bend of 180° is a hem

_records = {}            # flat pattern name -> [(edge midpoints, "up"/"down", angle deg, inner radius)]


def _opt(doc, page, text, default):
    try:
        from . import optionspages
        return optionspages.doc_value(doc, page, text, default)
    except Exception:
        return default


def _rgb(text, default=(0.0, 0.0, 0.0)):
    try:
        t = text.lstrip("#")
        return tuple(int(t[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    except Exception:
        return default


# ------------------------------------------------------------------ unfold with each bend's direction
def _bundled_unfolder():
    """smcore's SheetMetalUnfolder (with FreeCAD's own fixes), loaded beside the SheetMetal add-on's when that
    add-on is the engine; None when smcore is already the engine (or is missing)."""
    if "m" not in _BUNDLED:
        mod = None
        try:
            import importlib.util
            import os
            import SheetMetalUnfolder
            path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "smcore",
                                "SheetMetalUnfolder.py")
            if os.path.isfile(path) and os.path.normcase(os.path.abspath(SheetMetalUnfolder.__file__)) != \
                    os.path.normcase(os.path.abspath(path)):
                spec = importlib.util.spec_from_file_location("fw_smcore_unfolder", path)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
        except Exception as _fw_err:
            _fw_log("smflatdisplay.bundled", _fw_err)
            mod = None
        _BUNDLED["m"] = mod
    return _BUNDLED["m"]


_BUNDLED = {}
_faces = []         # the laid out faces of the last flat, before they were sewn into one solid
_outline = []       # the last flat as smunroll makes it: [faces, straight edges of the rim, bends, uneven, doubts], or nothing
HAIR = 0.01         # mm between two walls that touch when flat


class Overlap(Exception):
    """Two walls would lie on each other when flat."""


def sound(shape):
    return shape.isValid() and shape.Volume > 0


def _area(faces):
    return sum(f.Area for f in faces)


def whole(shape, normal, point, thickness):
    """shape, a flat just laid out, when it is a good solid with one face on the fixed face's plane; else the one
    built again. A wall touching the sheet beside it can also stay a face of its own: the DXF had no wall then.
    That face must be as large as the walls and the unrolled bends are together: a sewn flat can hide two walls that
    lie on each other, or a bend with a hole in it that came out twisted."""
    n = App.Vector(normal).normalize()
    level = [f for f in shape.Faces if f.Surface.TypeId == "Part::GeomPlane" and abs(abs(f.normalAt(0, 0).dot(n)) - 1)
             < 1e-6 and abs((f.Vertexes[0].Point - point).dot(n)) < 1e-4]
    if len(level) == 1 and sound(shape) and (
            not _outline or abs(_area(level) - _area(_outline[0])) < 0.05 + 1e-6 * level[0].Area):
        return shape
    return apart(normal, point, thickness) or shape


def in_bend(name, folds, thickness):
    """A test for the last flat: does a point of it lie in a bend?"""
    if _outline:
        areas = [(f, 1e-3) for b in _outline[2] for f in b[4]]
    else:           # as wide as the bend can be
        wide = {}
        for mids, _way, angle, radius in _records.get(name, ()):
            for m in mids:
                wide[tuple(round(c, 3) for c in m)] = math.radians(abs(angle)) * (radius + thickness) / 2.0
        areas = [(e, wide.get(tuple(round(c, 3) for c in _mid(e)), 0.0) + 1e-3) for e in (folds.Edges if folds else ())]
    return lambda point: any(a.distToShape(Part.Vertex(point))[0] < reach for a, reach in areas)


def uneven(shape):
    """shape, the flat, with the pockets, ribs and slanted cuts of its walls: a flat made from the outline has none."""
    missing, added = _outline[3] if _outline else ((), ())
    if not missing and not added:
        return shape
    done = shape.cut(missing) if missing else shape
    done = done.fuse(added) if added else done
    done = done.Solids[0] if len(done.Solids) == 1 else done
    return done if sound(done) and len(done.Solids) == len(shape.Solids) else shape


def apart(normal, point, thickness):
    """The last flat built again as one valid solid, or None.

    A wall that lies flat right against the sheet beside it (an edge flange at an inner corner) shares its side with
    it there, and a solid cannot touch itself: the sewn one was not valid. The two get a hairline between them."""
    n, t = App.Vector(normal).normalize(), float(thickness or 0)
    if t <= 0:
        return None
    top, sides = [], []
    if _outline:
        top = _outline[0]
        for e in _outline[1]:
            a, b = (v.Point for v in e.Vertexes)
            if (b - a).Length > HAIR:
                sides.append((e.extrude(n * -t), n.cross(b - a).normalize()))
    for f in () if _outline else _faces:
        flat = f.Surface.TypeId == "Part::GeomPlane"
        ms = [f.normalAt(*f.Surface.parameter(v.Point)) for v in f.Vertexes]
        if flat and ms and abs(abs(ms[0].dot(n)) - 1) < 1e-6:
            up = (f.Vertexes[0].Point - point).dot(n)
            if abs(up) < 1e-4:
                f = f.copy()
                if ms[0].dot(n) < 0:        # laid out face down: faces join only when all look the same way
                    f.reverse()
                top.append(f)
            elif abs(up + t) > 1e-4:
                return None
        elif not ms or any(abs(m.dot(n)) > 1e-6 for m in ms):
            return None         # a formed or countersunk face: more than a cut-out sheet
        elif flat:
            sides.append((f, ms[0]))
    if not top:
        return None
    sheet = top[0].multiFuse(top[1:]).removeSplitter() if len(top) > 1 else top[0].copy()
    if _area(top) - sheet.Area > 1e-4 * sheet.Area:
        raise Overlap("two walls would lie on each other when flat")
    if len(sheet.Faces) != 1:
        return None
    slits = []
    for i, (f, m) in enumerate(sides):
        for g, k in sides[i + 1:]:
            if abs(m.dot(k)) < 1 - 1e-6 or abs((g.Vertexes[0].Point - f.Vertexes[0].Point).dot(m)) > 1e-4 \
                    or not f.BoundBox.intersect(g.BoundBox):
                continue
            for c in f.common(g).Faces:
                along = n.cross(m)
                at = sorted((v.Point.dot(along), v.Point - n * (v.Point - point).dot(n)) for v in c.Vertexes)
                a, b, w = at[0][1], at[-1][1], m * (HAIR / 2.0)
                if (b - a).Length > HAIR:
                    more = (b - a).normalize() * HAIR       # past the ends: a round corner there leaves no thread
                    a, b = a - more, b + more
                    slits.append(Part.Face(Part.makePolygon([a - w, b - w, b + w, a + w, a - w])))
    if slits:
        sheet = sheet.cut(slits)
    if len(sheet.Faces) != 1:
        return None
    solid = sheet.Faces[0].extrude(n * -t)
    return solid if solid.ShapeType == "Solid" and solid.isValid() and solid.Volume > 0 else None


def _unfold_with(module, k_lookup, tip, face, standard):
    tree = module.SheetTree
    original, whole = tree.generateBendShell2, tree.unfold_tree2
    made = []
    del _faces[:]

    def recording(self, node):
        shell, wires = original(self, node)
        made.append((list(wires or []), node.bend_dir, math.degrees(abs(node.bend_angle or 0.0)),
                     node.innerRadius or 0.0))
        return shell, wires

    def keeping(self, node):
        found = whole(self, node)
        if node is self.root:
            _faces[:] = found[0]
        return found
    tree.generateBendShell2, tree.unfold_tree2 = recording, keeping
    import SheetMetalUnfolder
    kept = None
    if module is not SheetMetalUnfolder:
        # the custom bend allowances smflatten puts on the engine's nodes apply to this one too
        kept = module.Simple_node.__dict__.get("k_Factor")
        module.Simple_node.k_Factor = SheetMetalUnfolder.Simple_node.__dict__.get("k_Factor", kept)
    try:
        result = module.getUnfold(k_lookup, tip, face, standard)
    finally:
        tree.generateBendShell2, tree.unfold_tree2 = original, whole
        if kept is not None:
            module.Simple_node.k_Factor = kept
    return result, made


def _mid(edge):
    return edge.valueAt(0.5 * (edge.FirstParameter + edge.LastParameter))


def _unroll(tip, face, thickness, k_of):
    from . import smunroll
    del _outline[:]
    try:
        _outline[:] = smunroll.unroll(tip.Shape, int(face[4:]) - 1, thickness, k_of) or ()
    except Exception as _fw_err:
        _fw_log("smflatdisplay.unroll", _fw_err)


def _own_lines(name):
    """The bend lines of the outline, noted for the flat's bend notes."""
    bends = _outline[2]
    _records[name] = [([_mid(e) for e in lines], way, angle, radius) for lines, way, angle, radius, _faces_ in bends]
    return Part.makeCompound([e for b in bends for e in b[0]])


def _lines_differ(folds):
    """The unfolder drew other bend lines than the bends have: it leaves out those of the bends it could not lay out."""
    own = sum(e.Length for b in _outline[2] for e in b[0])
    return abs(own - sum(e.Length for e in (folds.Edges if folds else ()))) > 0.05


MANY = 100          # faces of a part from which its outline alone makes the flat


def unfold(name, k_lookup, tip, face, standard, thickness=0.0, k_of=None):
    """SheetMetalUnfolder.getUnfold, also noting which way each bend goes (its fold lines, its angle).
    When the SheetMetal add-on's unfolder fails, the bundled one (smcore) tries again: it also
    finds a wall's other side when a flange or hem ending flush splits that face (features-398).
    With the sheet's thickness and k_of (see smunroll), the outline is also worked out from the fixed side alone:
    whole checks the flat with it, and it is the flat when neither unfolder makes one."""
    import SheetMetalUnfolder
    del _outline[:]
    if k_of is not None and thickness > 0:
        _unroll(tip, face, float(thickness), k_of)
        if _outline and not _outline[4] and len(tip.Shape.Faces) > MANY:
            plane = tip.Shape.getElement(face)
            try:
                solid = apart(plane.normalAt(0, 0), plane.CenterOfMass, thickness)
            except Overlap:
                solid = None
            if solid is not None:       # (the unfolders take minutes for hundreds of holes)
                return solid, _own_lines(name), plane.normalAt(0, 0), None, 0, "", name
    try:
        result, made = _unfold_with(SheetMetalUnfolder, k_lookup, tip, face, standard)
        failed = result is None or result[0] is None
        error = None
    except Exception as e:
        failed, error, result, made = True, e, None, []
    if failed:
        bundled = _bundled_unfolder()
        if bundled is not None:
            try:
                again, made2 = _unfold_with(bundled, k_lookup, tip, face, standard)
                if again is not None and again[0] is not None:
                    result, made = again, made2
                    error = None
            except Exception as _fw_err:
                _fw_log("smflatdisplay.unfold.bundled", _fw_err)
        if (result is None or result[0] is None) and _outline:
            plane = tip.Shape.getElement(face)
            solid = apart(plane.normalAt(0, 0), plane.CenterOfMass, thickness)
            if solid is not None:
                return solid, _own_lines(name), plane.normalAt(0, 0), None, 0, "", name
        if error is not None:
            raise error
    if _outline and result is not None and result[0] is not None and _lines_differ(result[1]):
        return (result[0], _own_lines(name)) + tuple(result[2:])
    rows = []
    for wires, way, angle, radius in made:       # the wires were moved into the flat in place
        mids = []
        for w in wires:
            for e in getattr(w, "Edges", []):
                mids.append(_mid(e))
        rows.append((mids, way or "up", angle, radius))
    _records[name] = rows
    return result


def bend_of(fp, edge):
    """(way, angle, radius) of the bend a bend line belongs to (in the part's own coordinates), or None."""
    p = edge.valueAt(0.5 * (edge.FirstParameter + edge.LastParameter))
    best, gap = None, 1e-3
    for mids, way, angle, radius in _records.get(fp.Name, []):
        for m in mids:
            d = (m - p).Length
            if d < gap:
                best, gap = (way, angle, radius), d
    return best


# ------------------------------------------------------------------ apply the Document Properties
def apply(fp):
    if not App.GuiUp or fp is None:
        return
    doc = fp.Document
    if not getattr(fp, "SWFlattened", False):
        hide(fp)
        return
    both_sides(fp)
    try:
        _colors(fp, doc)
        _notes(fp, doc)
        _fixed_face(fp, doc)
        _grain(fp, doc)
    except Exception as error:
        App.Console.PrintLog("FreeCAD: flat pattern display: %s\n" % error)


def _colors(fp, doc):
    from . import smflatten
    up = _rgb(_opt(doc, PAGE, "Bend Lines - Up Direction", "#0000FF"))
    down = _rgb(_opt(doc, PAGE, "Bend Lines - Down Direction", "#FF0000"))
    hem = _rgb(_opt(doc, PAGE, "Bend Lines - Hems", "#00FF00"))
    lines = getattr(fp, "BendLines", None)
    if lines is not None and lines.ViewObject is not None:
        cols = []
        for e in smflatten.local(fp, lines).Edges:
            b = bend_of(fp, e)
            if b is None:
                cols.append(up)
            elif b[1] >= HEM_ANGLE:
                cols.append(hem)
            else:
                cols.append(down if b[0] == "down" else up)
        vo = lines.ViewObject
        vo.LineColor = cols[0] if cols else up
        if cols and "LineColorArray" in vo.PropertiesList:
            vo.LineColorArray = cols
    edges = _rgb(_opt(doc, PAGE, "Model Edges", "#000000"))
    if fp.ViewObject is not None:
        fp.ViewObject.LineColor = edges
        forms = _form_edges(fp)
        if forms and "LineColorArray" in fp.ViewObject.PropertiesList:
            form = _rgb(_opt(doc, PAGE, "Form Features", "#808080"))
            fp.ViewObject.LineColorArray = [form if i in forms else edges for i in range(len(fp.Shape.Edges))]
    box = getattr(fp, "BoundingBox", None)
    if box is not None and box.ViewObject is not None:
        box.ViewObject.LineColor = _rgb(_opt(doc, PAGE, "Bounding Box", "#808080"))
    sketch = _rgb(_opt(doc, PAGE, "Flat Pattern Sketch Color", "#000000"))
    for obj in doc.Objects:
        if obj.TypeId == "Sketcher::SketchObject" and _on_flat(obj, fp) and obj.ViewObject is not None:
            obj.ViewObject.LineColor = sketch
            obj.ViewObject.PointColor = sketch


OTHER_FACE = "SWOtherFace"


def _across(fp):
    """From the bend lines straight through the sheet to its other face, in the part's own coordinates, or None."""
    from . import smcornertrim, smflatten
    lines = smflatten.local(fp, fp.BendLines).Edges
    flat = smflatten.local(fp)
    t = float(getattr(smflatten.root(fp.Body), "Thickness", 0) or 0)
    if not lines or t <= 0:
        return None
    n, _face = smcornertrim.flat_normal(flat)
    level = lines[0].CenterOfMass.dot(n)
    area = {1: 0.0, -1: 0.0}
    for f in flat.Faces:
        if f.Surface.TypeId == "Part::GeomPlane" and abs(abs(f.normalAt(0, 0).dot(n)) - 1) < 1e-6:
            for way in area:
                if abs(f.CenterOfMass.dot(n) - level - way * t) < 1e-3:
                    area[way] += f.Area
    way = max(area, key=area.get)
    return n * (way * t) if area[way] > 0 else None


def both_sides(fp):
    """Bend lines lie on the fixed face, so the sheet hid them from its other side. They are drawn there a second
    time: the same scene nodes, moved through the sheet, so colours, picks and visibility stay one."""
    try:
        from pivy import coin
        from . import smflatten
        lines = fp.BendLines
        if lines is None or lines.ViewObject is None:
            return
        root = lines.ViewObject.RootNode
        copy = shown = None
        for k in range(root.getNumChildren()):
            node = root.getChild(k)
            if node.getName().getString() == OTHER_FACE:
                copy = node
            elif node.getName().getString() == "ModeSwitch":
                shown = node
        through = _across(fp) if fp.SWFlattened and not lines.Shape.isNull() else None
        if through is None or shown is None:
            if copy is not None:
                root.removeChild(copy)
            return
        if copy is None:
            copy = coin.SoSeparator()
            copy.setName(OTHER_FACE)
            copy.addChild(coin.SoTranslation())
            copy.addChild(shown)
            root.addChild(copy)
        turn = lines.Placement.Rotation.inverted().multiply(smflatten.place(fp).Rotation)
        copy.getChild(0).translation.setValue(*turn.multVec(through))
    except Exception as _fw_err:
        _fw_log("smflatdisplay.py:both_sides", _fw_err)


def both_sides_of(docname, name):
    doc = App.listDocuments().get(docname)
    fp = doc.getObject(name) if doc is not None else None
    if fp is not None:
        both_sides(fp)


def _on_flat(sketch, fp):
    support = getattr(sketch, "AttachmentSupport", None) or getattr(sketch, "Support", None) or []
    try:
        return any(link[0] is fp for link in support)
    except Exception:
        return False


def _form_edges(fp):
    """Indices of the edges that the forming tools' punches have on the flat pattern: those the plain sheet lacks."""
    from . import smflatten
    plain = getattr(fp.Proxy, "plain", None)
    if plain is None or not smflatten.has_forms(fp):
        return set()

    def key(edge):
        c = edge.CenterOfMass
        return round(c.x, 4), round(c.y, 4), round(c.z, 4), round(edge.Length, 4)
    own = {key(e) for e in plain.Edges}
    return {i for i, e in enumerate(smflatten.local(fp).Edges) if key(e) not in own}


def _flat_normal(fp):
    face = None
    try:
        tip = fp.Body.Tip
        face = tip.Shape.getElement(fp.FixedFace) if fp.FixedFace else None
    except Exception:
        face = None
    n = face.normalAt(0, 0) if face is not None else App.Vector(0, 0, 1)
    return n, face


def _child(fp, name, label):
    obj = fp.Document.getObject(getattr(fp, name, None).Name) if getattr(fp, name, None) is not None else None
    if obj is None:
        if name not in fp.PropertiesList:
            fp.addProperty("App::PropertyLink", name, GROUP, label)
            fp.setEditorMode(name, 1)
        obj = fp.Document.addObject("App::Annotation" if name == "BendNotes" else "Part::Feature", name)
        obj.Label = label
        setattr(fp, name, obj)
    return obj


def note_text(doc, way, angle, radius):
    arrow = _opt(doc, MBD, "Bend direction", "Up/Down") == "Arrow"
    parts = [("↑" if way == "up" else "↓") if arrow else way.upper()]
    if _opt(doc, MBD, "Bend angle", True):
        parts.append("%g°" % round(angle, 2))
    if _opt(doc, MBD, "Inner radius", True):
        parts.append("R %g" % round(radius, 2))
    return "  ".join(parts)


def notes(fp):
    """[(text, position, leader end or None)] for each bend, as the options place them."""
    from . import smflatten
    doc = fp.Document
    if not _opt(doc, PAGE, "Display sheet metal bend notes", True) or \
            _opt(doc, MBD, "Bend line notes", "Show") == "Hide":
        return []
    style = _opt(doc, PAGE, "Bend note style", "Above Bend Line")
    n, _face = _flat_normal(fp)
    lines = getattr(fp, "BendLines", None)
    out, seen = [], []
    for e in (smflatten.local(fp, lines).Edges if lines is not None else []):
        b = bend_of(fp, e)
        if b is None or not hasattr(e.Curve, "Direction"):
            continue
        mid = e.valueAt(0.5 * (e.FirstParameter + e.LastParameter))
        if any((mid - s).Length < 2 * b[2] + 5 for s in seen):
            continue                                      # one note per bend (its two lines)
        seen.append(mid)
        side = n.cross(e.Curve.Direction)
        side = side.normalize() if side.Length > 1e-9 else App.Vector(0, 1, 0)
        text = note_text(doc, *b)
        if style == "Inline":
            out.append((text, mid, None))
        elif style == "Below Bend Line":
            out.append((text, mid - side * 3, None))
        elif style == "With Leader":
            out.append((text, mid + side * 12, mid))
        else:
            out.append((text, mid + side * 3, None))
    at = smflatten.place(fp)            # the notes stand by the flat, where the part is
    return [(text, at.multVec(p), None if to is None else at.multVec(to)) for text, p, to in out]


NOTE_INK = (0.1, 0.1, 0.1)          # on a light viewport, as SolidWorks
NOTE_INK_DARK = (0.82, 0.82, 0.82)  # off the part on a dark viewport, or on a dark face
_ink_hooked = False


def _lum(rgb):
    def lin(c):
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (lin(float(c)) for c in tuple(rgb)[:3])
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _ground(fp, at):
    """The colour under a note: the flat face's when the note sits on the part, else None."""
    try:
        if fp is None or at is None or fp.ViewObject is None:
            return None
        shape = fp.Shape
        if shape.isNull():
            return None
        box = shape.BoundBox
        box.enlarge(0.5)
        if not box.isInside(at):
            return None
        try:
            if shape.Faces and min(f.distToShape(Part.Vertex(at))[0] for f in shape.Faces) > 0.5:
                return None         # inside the box but over a cut-out
        except Exception:
            pass                    # OCC could not measure: the box says it is on the part
        vo = fp.ViewObject
        if "ShapeAppearance" in vo.PropertiesList and vo.ShapeAppearance:
            return tuple(vo.ShapeAppearance[0].DiffuseColor)[:3]
        return tuple(vo.ShapeColor)[:3]
    except Exception as _fw_err:
        _fw_log("smflatdisplay.py:ground", _fw_err)
        return None


def note_ink(fp=None, at=None):
    """Bend-note ink. SolidWorks writes the notes dark on the flat face, in every theme (Look audit
    BB40: grey notes on the pale face could not be read in Dark). A note off the part (With Leader)
    stands on the viewport: dark there on a light viewport, light grey on a dark one."""
    try:
        ground = _ground(fp, at)
        if ground is not None:
            return NOTE_INK if _lum(ground) > 0.18 else NOTE_INK_DARK
        from . import style
        return NOTE_INK_DARK if style.viewport_dark() else NOTE_INK
    except Exception as _fw_err:
        _fw_log("smflatdisplay.py:note_ink_pick", _fw_err)
        return NOTE_INK


def _reink(*_args):
    """Theme or scene switched: every bend note takes the ink for what it stands on."""
    for doc in App.listDocuments().values():
        for o in doc.Objects:
            try:
                vo = o.ViewObject if "SWBendNoteOf" in o.PropertiesList else None
                ink = note_ink(doc.getObject(o.SWBendNoteOf), o.Position) if vo is not None else None
                if vo is not None and "TextColor" in vo.PropertiesList and tuple(vo.TextColor)[:3] != ink:
                    vo.TextColor = ink
            except Exception as _fw_err:
                _fw_log("smflatdisplay.py:reink", _fw_err)


def _hook_ink():
    global _ink_hooked
    if _ink_hooked:
        return
    try:
        from . import style
        style.signals.theme_changed.connect(_reink)
        _ink_hooked = True
    except Exception as _fw_err:
        _fw_log("smflatdisplay.py:hook_ink", _fw_err)


def _notes(fp, doc):
    rows = notes(fp)
    old = [o for o in doc.Objects if getattr(o, "SWBendNoteOf", "") == fp.Name]
    for o in old[len(rows):]:
        doc.removeObject(o.Name)
    old = old[:len(rows)]
    for k, (text, at, leader) in enumerate(rows):
        if k < len(old):
            a = old[k]
        else:
            a = doc.addObject("App::Annotation", "BendNote")
            a.addProperty("App::PropertyString", "SWBendNoteOf", GROUP, "Flat-Pattern of this bend note")
            a.SWBendNoteOf = fp.Name
            a.addProperty("App::PropertyVector", "SWLeaderTo", GROUP, "Leader end (With Leader)")
        a.LabelText = [text]
        a.Position = at
        a.SWLeaderTo = leader if leader is not None else at
        a.Label = "Bend Note%d" % (k + 1)
        if a.ViewObject is not None:
            a.ViewObject.Visibility = fp.ViewObject.Visibility if fp.ViewObject is not None else True
            try:
                # SolidWorks draws bend notes dark on the flat face; one off the part follows the viewport
                _hook_ink()
                ink = note_ink(fp, at)
                if "TextColor" in a.ViewObject.PropertiesList and tuple(a.ViewObject.TextColor)[:3] != ink:
                    a.ViewObject.TextColor = ink
            except Exception as _fw_err:
                _fw_log("smflatdisplay.py:note_ink", _fw_err)
        a.purgeTouched()


def _fixed_face(fp, doc):
    vo = fp.ViewObject
    if vo is None or "ShapeAppearance" not in vo.PropertiesList:
        return
    show = _opt(doc, PAGE, "Show fixed face", False)
    n, face = _flat_normal(fp)
    base = vo.ShapeAppearance[0] if vo.ShapeAppearance else App.Material()
    mats = []
    hit = None
    if show and face is not None:
        from . import smflatten
        c = face.CenterOfMass
        best = 1e9
        for i, f in enumerate(smflatten.local(fp).Faces):
            if f.Surface.TypeId == "Part::GeomPlane" and abs(abs(f.normalAt(0, 0).dot(n)) - 1) < 1e-6:
                d = f.distToShape(Part.Vertex(c))[0]
                if d < best:
                    best, hit = d, i
    for i in range(len(fp.Shape.Faces)):
        m = App.Material()
        src = base
        for attr in ("DiffuseColor", "AmbientColor", "SpecularColor", "EmissiveColor", "Shininess", "Transparency"):
            setattr(m, attr, getattr(src, attr))
        if i == hit:
            m.DiffuseColor = (0.2, 0.8, 0.2)
        mats.append(m)
    if mats:
        vo.ShapeAppearance = mats
    fp.addProperty("App::PropertyInteger", "SWFixedFaceShown", GROUP, "Face shown as fixed") \
        if "SWFixedFaceShown" not in fp.PropertiesList else None
    fp.setEditorMode("SWFixedFaceShown", 2)
    fp.setPropertyStatus("SWFixedFaceShown", "Output")      # written after each rebuild: it asked for another one
    shown = -1 if hit is None else hit + 1
    if fp.SWFixedFaceShown != shown:
        fp.SWFixedFaceShown = shown


def _grain(fp, doc):
    show = _opt(doc, PAGE, "Show grain direction", False)
    have = getattr(fp, "GrainArrow", None) if "GrainArrow" in fp.PropertiesList else None
    if not show:
        if have is not None and have.ViewObject is not None:
            have.ViewObject.Visibility = False
        return
    arrow = _child(fp, "GrainArrow", "Grain Direction")
    from . import smflatten
    try:
        from . import smflatpm
        g = smflatpm.grain(fp)
    except Exception:
        g = None
    d = App.Vector(1, 0, 0)
    if g is not None:
        try:
            d = g if isinstance(g, App.Vector) else App.Vector(*g)
        except Exception as _fw_err:
            _fw_log("smflatdisplay.py:315", _fw_err)
    if d.Length < 1e-9:
        d = App.Vector(1, 0, 0)
    d.normalize()
    bb = smflatten.local(fp).BoundBox
    c = bb.Center
    n, _f = _flat_normal(fp)
    c = c + n * (bb.ZLength / 2 + 0.01) if abs(n.z) > 0.5 else c
    size = max(10.0, 0.3 * max(bb.XLength, bb.YLength))
    tip = c + d * size / 2
    side = n.cross(d)
    side = side.normalize() if side.Length > 1e-9 else App.Vector(0, 1, 0)
    head = size * 0.12
    edges = [Part.makeLine(c - d * size / 2, tip),
             Part.makeLine(tip, tip - d * head + side * head * 0.6),
             Part.makeLine(tip, tip - d * head - side * head * 0.6)]
    smflatten.put(fp, arrow, Part.makeCompound(edges))
    if arrow.ViewObject is not None:
        arrow.ViewObject.LineColor = (0.1, 0.5, 0.1)
        arrow.ViewObject.LineWidth = 2.0
        arrow.ViewObject.Visibility = True
    arrow.purgeTouched()


def _again(fp):
    """Laid flat once more when Document Properties now show other forming tools or gussets."""
    from . import smflatten, smformflat
    view = next((o for o in fp.Document.Objects if type(getattr(o, "Proxy", None)).__name__ == "FlatView"
                 and o.Body is fp.Body), None)
    if fp.Body is None or not (fp.SWFlattened or view is not None) \
            or getattr(fp.Proxy, "key", None) == smformflat.key(fp.Body):
        return
    if fp.SWFlattened:
        smflatten.marks(fp.Body)
        fp.touch()
    else:
        fp.Proxy.key = smformflat.key(fp.Body)
    if view is not None:
        view.touch()
    fp.Document.recompute()


def refresh(doc=None):
    """After Document Properties change: every Flat-Pattern shown flat takes the new display."""
    doc = doc or App.ActiveDocument
    if doc is None:
        return
    names = [o.Name for o in doc.Objects if "SWFlattened" in o.PropertiesList and "Body" in o.PropertiesList]
    for name in names:
        obj = doc.getObject(name)
        if obj is not None:
            _again(obj)
            apply(obj)


def hide(fp):
    """Folded: the bend notes and the grain arrow go with the flat."""
    for o in fp.Document.Objects:
        if getattr(o, "SWBendNoteOf", "") == fp.Name and o.ViewObject is not None:
            o.ViewObject.Visibility = False
    arrow = getattr(fp, "GrainArrow", None) if "GrainArrow" in fp.PropertiesList else None
    if arrow is not None and arrow.ViewObject is not None:
        arrow.ViewObject.Visibility = False
