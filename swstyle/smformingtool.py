# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Forming Tool (Sheet Metal tab), and the Form Tool Feature it is applied with.

In SolidWorks a forming tool is a part: Forming Tool marks its Stopping Face (cyan) and its Faces to Remove
(red) and sets its Insertion Point, and the tool is then dragged from the Design Library onto a sheet metal
face, which opens the Form Tool Feature PropertyManager (placement face, rotation angle, Flip Tool, and the
positions). FreeCAD has no Design Library, so the one Forming Tool button does both:
- on a solid that is not sheet metal it makes the part a forming tool (the Forming Tool PropertyManager);
- on a sheet metal part it applies a forming tool from the open documents (the Form Tool Feature
  PropertyManager).
Forming: the sheet is cut by the tool's punch (the part of the tool beyond its stopping face) and wrapped
round it in the sheet's thickness; the faces to remove are left open (a louver, a lance). Flip Tool presses
from the sheet's other side. A part with no solid gets a message, as in SolidWorks, and no PropertyManager.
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

import FreeCAD as App
import FreeCADGui as Gui
import Part

from . import naming, smcopies, smformconfig, smformflat, smformposition
from .facemerge import tidy

COMMAND = "SWStyle_SMFormingTool"
TITLE = "Forming Tool"
APPLY_TITLE = "Form Tool Feature"
GROUP = "Forming Tool"
ICON = "SheetMetal_Forming"
V = App.Vector
STOP_COLOUR = (0.0, 1.0, 1.0)        # SolidWorks shows the stopping face cyan
REMOVE_COLOUR = (1.0, 0.0, 0.0)      # and the faces to remove red
DEFINE_MESSAGE = "Select the stopping face, then the faces to remove (optional)."
APPLY_MESSAGE = "Select the face to place the forming tool on."


# ================================================================ geometry
def _face_at(shape, p, n):
    v = Part.Vertex(p)
    best = None
    for f in shape.Faces:
        if f.Surface.TypeId == "Part::GeomPlane" and abs(abs(f.normalAt(0, 0).dot(n)) - 1) > 1e-7:
            continue
        d = f.distToShape(v)[0]
        if d < 1e-4 and (best is None or d < best[0]):
            best = (d, f)
    return best[1] if best else None


def _halfspace(point, normal, size):
    """The solid on the front of the plane through point (normal pointing into it)."""
    box = Part.makeBox(2 * size, 2 * size, size, V(-size, -size, 0))
    box.Placement = App.Placement(point, App.Rotation(V(0, 0, 1), normal))
    return box


def punch(tool_shape, stop):
    """The part of the tool beyond its stopping face: what presses into the sheet."""
    n = stop.normalAt(0, 0)
    size = tool_shape.BoundBox.DiagonalLength * 2 + 10
    part = tool_shape.common(_halfspace(stop.CenterOfMass, n, size))
    if part.isNull() or part.Volume < 1e-9:
        raise ValueError("Nothing of the tool stands out from its stopping face.")
    return part.Solids[0] if len(part.Solids) == 1 else part


def tool_frame(stop, insertion):
    """The tool's placement frame: origin at the insertion point, z along the stopping face's normal."""
    return insertion, stop.normalAt(0, 0)


def place(shape, insertion, stop_normal, point, face_normal, angle):
    """shape moved from the tool's frame to the sheet: insertion -> point, stopping normal -> into the face."""
    s = shape.copy()
    s.translate(-insertion)
    s.rotate(V(), *_axis_angle(stop_normal, -face_normal))
    if abs(angle) > 1e-12:
        s.rotate(V(), face_normal, angle)
    s.translate(point)
    return s


def _axis_angle(a, b):
    import math
    a, b = V(a).normalize(), V(b).normalize()
    axis = a.cross(b)
    cos = max(-1.0, min(1.0, a.dot(b)))
    if axis.Length < 1e-9:
        if cos > 0:
            return V(0, 0, 1), 0.0
        # opposite: any axis square to a
        axis = a.cross(V(1, 0, 0)) if abs(a.x) < 0.9 else a.cross(V(0, 1, 0))
        return axis.normalize(), 180.0
    return axis.normalize(), math.degrees(math.acos(cos))


def form(sheet, thickness, tool_shape, stop, removed, insertion, point, face_normal, angle):
    """The sheet formed by the tool at point on a face with outward normal face_normal."""
    p = punch(tool_shape, stop)
    n = stop.normalAt(0, 0)
    # the punch's faces on the stopping face's plane and the faces to remove are left open
    open_faces = []
    for f in p.Faces:
        on_stop = f.Surface.TypeId == "Part::GeomPlane" and abs(abs(f.normalAt(0, 0).dot(n)) - 1) < 1e-7 \
            and abs((f.CenterOfMass - stop.CenterOfMass).dot(n)) < 1e-6
        if on_stop or any(_same_face(f, r) for r in removed):
            open_faces.append(f)
    if len(open_faces) == len(p.Faces):
        raise ValueError("The tool has no faces to form the sheet with.")
    skin = _skin(tool_shape, p, open_faces, removed, thickness, stop.CenterOfMass, n)
    cut = place(p, insertion, n, point, face_normal, angle)
    wrap = place(skin, insertion, n, point, face_normal, angle)
    out = joined(sheet.cut(cut), wrap.cut(sheet))
    if not removed and len(out.Solids) > len(sheet.Solids):
        raise ValueError(NO_SKIN)           # the form hangs in the air: a part of its wall is missing
    if len(out.Solids) == 1:
        out = out.Solids[0]
    return out


def joined(sheet, wall):
    """sheet and the wall over it, which only touch, as one shape. A joint that loses metal is refused: OpenCascade can drop
    a wall and call the rest valid."""
    out = tidy(sheet.fuse(wall))
    if out.Volume <= 0 or abs(out.Volume - sheet.Volume - wall.Volume) > 1e-4 * wall.Volume + 1e-6:
        raise ValueError(NO_SKIN)
    return out


NO_SKIN = ("FreeCAD could not calculate the sheet over this shape. It may be undercut, or have an inner corner that is too tight "
           "for the sheet's thickness: change the shape, or the thickness.")


def thickened(solid, faces, t, half, check):
    """The sheet of thickness t over solid as far as it lies in half, or None. faces stay open: those the solid lies in half
    with, and any that leave a hole. check(skin) says if it is right: OpenCascade can make one that lacks walls, or none
    where an inner corner is sharp, and says nothing."""
    ways = [lambda: solid.makeThickness(faces, t, 1e-4, False, False, 0, 0)]
    if not any(_beyond(f, half) for f in faces):        # all round it, less itself: no hole is asked for
        ways.append(lambda: solid.makeOffsetShape(t, 1e-4, False, False, 0, 0).cut(solid))
    for way in ways:
        try:
            whole = way()
            skin = whole.common(half)
        except Exception:
            continue
        # a part with more metal than the whole: a wall is inside out, and is lost when it is joined to the sheet
        if skin.Volume < whole.Volume * (1 + 1e-6) and check(skin):
            return skin
    return None


def _beyond(face, half):
    """face reaches into half (it does not only lie on its border or before it)."""
    return face.common(half).Area > 1e-6 and half.isInside(face.CenterOfMass, 1e-6, False)


def _skin(tool, p, open_faces, removed, t, start, n):
    """The sheet over the punch p, outside the sheet's own thickness t: there the metal is the sheet's, and a flat ramp's skin
    would run on far past the punch, over the sheet's edge or a bend."""
    half = _halfspace(start + n * t, n, p.BoundBox.DiagonalLength * 4 + 20 * t)
    skins = []
    for solid in p.Solids:              # FreeCAD makes the walls of one solid at a time
        faces = [f for f in open_faces if any(f.isSame(g) for g in solid.Faces)]
        skins.append(thickened(solid, faces, t, half, lambda skin, s=solid, o=faces: covers(skin, s, o, t, start, n)))
        if skins[-1] is None:
            break
    else:
        if len(skins) == 1:
            return skins[0]
        try:
            skin = skins[0].fuse(skins[1:]).cut(p)      # two of them can be closer than the sheet is thick
            if covers(skin, p, open_faces, t, start, n):
                return skin
        except Exception as _fw_err:
            _fw_log("smformingtool.py:_skin", _fw_err)
    if removed:         # the way below made none of them right, and with a face open OpenCascade closed FreeCAD in it
        raise ValueError(NO_SKIN)
    # a punch with a round foot runs out flat on its open face, where that fails: the tool with its plate has no such edge
    back = [f for f in tool.Faces if f.Surface.TypeId == "Part::GeomPlane" and (f.CenterOfMass - start).dot(n) < -1e-6]
    gone = [f for f in tool.Faces if any(_same_face(f, r) for r in removed)]
    skin = thickened(tool, back + gone, t, half, lambda skin: covers(skin, p, open_faces, t, start, n))
    if skin is None:
        raise ValueError(NO_SKIN)
    return skin


def _flat_at(face, at, n):
    """face is a flat one on the plane through at, square to n."""
    return face.Surface.TypeId == "Part::GeomPlane" and abs(abs(face.normalAt(0, 0).dot(n)) - 1) < 1e-7 \
        and abs((face.CenterOfMass - at).dot(n)) < 1e-6


def covers(skin, p, open_faces, t, start, n):
    """The sheet over the punch p is where it has to be: no wider than its thickness t, and on every wall of p.
    OpenCascade can give a skin that lacks walls, or one that is inside out, without an error."""
    room = App.BoundBox(p.BoundBox)
    room.enlarge(3 * t + 0.05 * p.BoundBox.DiagonalLength)      # the box of a round face can be too big
    if skin.isNull() or skin.Volume <= 0 or not room.isInside(skin.BoundBox):
        return False
    for f in p.Faces:
        if any(f.isSame(g) for g in open_faces):
            continue
        points, triangles = f.tessellate(max(0.1, p.BoundBox.DiagonalLength / 200))
        if not triangles:
            continue
        for i, j, k in triangles[::max(1, len(triangles) // 8)]:
            at = f.Surface.projectPoint((points[i] + points[j] + points[k]) * (1 / 3), "NearestPoint")
            for deep in (0.5, 0.95):
                q = at + f.normalAt(*f.Surface.parameter(at)) * (t * deep)
                if (q - start).dot(n) < 1.01 * t or p.isInside(q, 1e-5, True) or skin.isInside(q, 1e-4, True):
                    continue
                v = Part.Vertex(q)
                if all(g.distToShape(v)[0] > t and not _past(g, q, v, t) for g in open_faces if not _flat_at(g, start, n)):
                    return False
    return True


def _past(face, q, v, t):
    """q (v as a vertex), near an open face, lies on its outer side: the walls beside it end there, where the face would go on."""
    if face.distToShape(v)[0] > 3 * t:
        return False
    try:
        at = face.Surface.projectPoint(q, "NearestPoint")
        return (q - at).dot(face.normalAt(*face.Surface.parameter(at))) > -1e-3 * t
    except Exception:
        return False


def _same_face(f, g):
    """f (a face of the punch) lies on g (a face of the tool)."""
    if f.Surface.TypeId != g.Surface.TypeId:
        return False
    pts = f.tessellate(0.5)[0][:6] or [f.CenterOfMass]
    return all(g.distToShape(Part.Vertex(q))[0] < 1e-5 for q in pts)


def opposite(sheet, point, normal):
    """The sheet's face on the far side from point (for Flip Tool): (point there, its normal)."""
    line = Part.makeLine(point + normal * 1e-3, point - normal * 1000)
    common = sheet.common(line)
    far = None
    for e in common.Edges:
        for v in e.Vertexes:
            d = (point - v.Point).dot(normal)
            if d > 1e-6 and (far is None or d < far[0] + 1e-9) and (far is None or d < far[0]):
                far = (d, v.Point)
    if far is None:
        raise ValueError("The sheet has no far side here.")
    return far[1], -normal, far[0]


# ================================================================ features
_LAST = None        # the open Forming Tool or Form Tool Feature PropertyManager


def _body_of(obj):
    return next((p for p in obj.InList if p.TypeId == "PartDesign::Body"), None) if obj is not None else None


class SWFormingTool:
    """Marks a part as a forming tool: its stopping face, faces to remove and insertion point."""

    def __init__(self, obj):
        add = obj.addProperty
        add("App::PropertyVector", "StopPoint", GROUP, "A point on the stopping face")
        add("App::PropertyVector", "StopNormal", GROUP, "The stopping face's normal")
        add("App::PropertyVectorList", "RemovePoints", GROUP, "A point on each face to remove")
        add("App::PropertyVectorList", "RemoveNormals", GROUP, "Each face to remove's normal")
        add("App::PropertyVector", "InsertionPoint", GROUP, "Where the tool is placed from (on the stopping face)")
        add("App::PropertyBool", "InsertionSet", GROUP, "The insertion point was placed (else the face's middle)")
        obj.setEditorMode("InsertionSet", 2)
        obj.Proxy = self

    def parts(self, obj, shape=None):
        """(tool shape, stopping face, faces to remove, insertion point)."""
        from .smnormalcut import baked
        shape = shape if shape is not None else baked(obj.BaseFeature.Shape)
        if obj.StopNormal.Length < 1e-9:
            raise ValueError(DEFINE_MESSAGE)
        stop = _face_at(shape, obj.StopPoint, obj.StopNormal)
        if stop is None or stop.Surface.TypeId != "Part::GeomPlane":
            raise ValueError("The stopping face must be a flat face of the tool.")
        removed = []
        for p, n in zip(obj.RemovePoints, obj.RemoveNormals):
            f = _face_at(shape, p, n)
            if f is None:
                raise ValueError("A face to remove is no longer there.")
            removed.append(f)
        ins = V(obj.InsertionPoint) if obj.InsertionSet else stop.CenterOfMass
        return shape, stop, removed, ins

    def execute(self, obj):
        from .smnormalcut import baked
        base = obj.BaseFeature
        if base is None:
            raise ValueError("Forming Tool: needs a solid part")
        shape = baked(base.Shape)
        _follow(obj)
        if obj.StopNormal.Length > 1e-9:
            _s, stop, removed, _i = self.parts(obj, shape)
            punch(shape, stop)
        obj.Shape = shape
        _colour(obj, shape)

    def onDocumentRestored(self, obj):
        from . import pointrefs
        pointrefs.restored(obj, _follow)

    def dumps(self):
        return None

    def loads(self, state):
        return None


def _follow(obj):
    """The picked faces follow an edit before the feature, and the points on them (the positions of a pressed form, a
    tool's insertion point) go up or down with their face."""
    from . import pointrefs
    base = obj.BaseFeature
    if is_forming_tool(obj):
        pointrefs.follow(obj, base, "RemovePoints", "face", "RemoveNormals")
        pointrefs.follow(obj, base, "StopPoint", "face", "StopNormal")
        if obj.InsertionSet:
            pointrefs.follow(obj, base, "InsertionPoint", "vertex")
            pointrefs.put(obj, "InsertionPoint", [_level(obj.InsertionPoint, obj.StopPoint, obj.StopNormal)], True)
    else:
        pointrefs.follow(obj, base, "FacePoint", "face", "FaceNormal")
        sketch = smformposition.sketch_of(obj)
        places = obj.Positions if sketch is None else smformposition.points(sketch)
        pointrefs.put(obj, "Positions", [_level(p, obj.FacePoint, obj.FaceNormal) for p in places])


def _level(p, on, normal):
    """p moved square onto the plane through on."""
    off = (p - on).dot(normal)
    return p - normal * off if abs(off) > 1e-7 and normal.Length > 1e-9 else p


def _colour(obj, shape):
    """Stopping face cyan, faces to remove red, as SolidWorks shows a forming tool."""
    try:
        vo = obj.ViewObject
        if vo is None:
            return
        look = vo.ShapeAppearance[0] if vo.ShapeAppearance else App.Material()
        base = tuple(look.DiffuseColor[:3]) if vo.ShapeAppearance else (0.8, 0.8, 0.8)
        stop = _face_at(shape, obj.StopPoint, obj.StopNormal) if obj.StopNormal.Length > 1e-9 else None
        removed = [_face_at(shape, p, n) for p, n in zip(obj.RemovePoints, obj.RemoveNormals)]
        colours = []
        for f in shape.Faces:
            if stop is not None and f.isSame(stop):
                colours.append(STOP_COLOUR + (1.0,))
            elif any(r is not None and f.isSame(r) for r in removed):
                colours.append(REMOVE_COLOUR + (1.0,))
            else:
                colours.append(base + (1.0,))
        # per-face materials in ShapeAppearance: every view of a shape has it in FreeCAD 1.1 (stock
        # FreeCAD can give the feature a view without DiffuseColor)
        materials = []
        for c in colours:
            m = App.Material()
            for attr in ("AmbientColor", "SpecularColor", "EmissiveColor", "Shininess", "Transparency"):
                setattr(m, attr, getattr(look, attr))
            m.DiffuseColor = tuple(c[:3])
            materials.append(m)
        vo.ShapeAppearance = materials
    except Exception as _fw_err:
        _fw_log("smformingtool.py:238", _fw_err)


def is_forming_tool(obj):
    return type(getattr(obj, "Proxy", None)).__name__ == "SWFormingTool"


def tools(doc=None):
    """The forming tools of the open documents (or of doc); with no doc, also FreeWorks' own library
    (louver, lance, dimple, rib: SolidWorks' Design Library forming tools; commands pkg191)."""
    docs = [doc] if doc is not None else list(App.listDocuments().values())
    found = [o for d in docs for o in d.Objects if is_forming_tool(o) and "Invalid" not in o.State]
    if doc is None:
        try:
            from . import smformlib
            active = App.ActiveDocument
            found += [t for t in smformlib.tools() if t not in found]
            if App.GuiUp:
                _activate(active)
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: forming tool library: %s\n" % error)
    return found


class SWFormFeature:
    """A forming tool pressed into a sheet metal face at one or more positions."""

    def __init__(self, obj):
        add = obj.addProperty
        add("App::PropertyString", "ToolDocument", GROUP, "The forming tool's document")
        add("App::PropertyString", "ToolFile", GROUP, "The forming tool's file")
        add("App::PropertyString", "ToolName", GROUP, "The forming tool feature in it")
        add("App::PropertyString", "ToolLabel", GROUP, "The forming tool's part")
        add("Part::PropertyPartShape", "ToolShape", GROUP, "A copy of the tool, kept with the part")
        add("App::PropertyVector", "StopPoint", GROUP, "The tool's stopping face (copy)")
        add("App::PropertyVector", "StopNormal", GROUP, "The stopping face's normal (copy)")
        add("App::PropertyVectorList", "RemovePoints", GROUP, "The tool's faces to remove (copy)")
        add("App::PropertyVectorList", "RemoveNormals", GROUP, "Their normals (copy)")
        add("App::PropertyVector", "InsertionPoint", GROUP, "The tool's insertion point (copy)")
        for name in ("ToolDocument", "ToolFile", "ToolName", "ToolLabel"):
            obj.setEditorMode(name, 1)
        for name in ("ToolShape", "StopPoint", "StopNormal", "RemovePoints", "RemoveNormals", "InsertionPoint"):
            obj.setEditorMode(name, 2)
        add("App::PropertyVector", "FacePoint", GROUP, "A point on the placement face")
        add("App::PropertyVector", "FaceNormal", GROUP, "The placement face's normal")
        add("App::PropertyVectorList", "Positions", GROUP, "Where the tool goes on the face")
        add("App::PropertyAngle", "RotationAngle", GROUP, "Rotation angle about the face's normal")
        add("App::PropertyBool", "FlipTool", GROUP, "Form the other way")
        add("App::PropertyLength", "Thickness", GROUP, "The sheet's thickness there")
        obj.setEditorMode("Thickness", 1)
        obj.Proxy = self

    def execute(self, obj):
        from .smnormalcut import baked
        base = obj.BaseFeature
        if base is None:
            raise ValueError("Form Tool Feature: needs a sheet metal part")
        sheet = baked(base.Shape)
        if linked(obj):
            sync(obj)
        _follow(obj)
        if obj.ToolShape.isNull() or not obj.Positions or obj.FaceNormal.Length < 1e-9:
            obj.Shape = sheet
            return
        tool_shape = obj.ToolShape
        stop = _face_at(tool_shape, obj.StopPoint, obj.StopNormal)
        removed = [_face_at(tool_shape, q, m) for q, m in zip(obj.RemovePoints, obj.RemoveNormals)]
        if stop is None or any(f is None for f in removed):
            raise ValueError("The forming tool's faces are no longer there.")
        ins = V(obj.InsertionPoint)
        thickness = None
        out = sheet
        for t, q, m in spots(obj, sheet):
            thickness = t
            out = form(out, t, tool_shape, stop, removed, ins, q, m, float(obj.RotationAngle))
        if thickness is not None:
            obj.Thickness = thickness
        obj.Shape = out

    def onDocumentRestored(self, obj):
        from . import pointrefs
        pointrefs.restored(obj, _follow)

    def dumps(self):
        return None

    def loads(self, state):
        return None


def spots(obj, sheet):
    """[(sheet thickness, point, outward normal)] where the tool is pressed into sheet, the shape before the feature."""
    face = _face_at(sheet, obj.FacePoint, obj.FaceNormal)
    if face is None:
        raise ValueError("The placement face is no longer there.")
    n = face.normalAt(*face.Surface.parameter(obj.FacePoint))
    out = []
    for p in obj.Positions:
        q, m = V(p), V(n)
        far, fn, t = opposite(sheet, q, m)
        out.append((t, far, fn) if obj.FlipTool else (t, q, m))
    return out


def tool_of(obj):
    """The forming tool a Form Tool Feature uses, when its document is open."""
    for d in App.listDocuments().values():
        if (obj.ToolFile and d.FileName == obj.ToolFile) or d.Name == obj.ToolDocument:
            t = d.getObject(obj.ToolName)
            if t is not None and is_forming_tool(t):
                return t
    return None


def use(obj, tool):
    """Points a Form Tool Feature at a forming tool and copies it in."""
    body = _body_of(tool)
    obj.ToolDocument, obj.ToolFile, obj.ToolName = tool.Document.Name, tool.Document.FileName, tool.Name
    obj.ToolLabel = body.Label if body is not None else tool.Label
    smformconfig.add_props(obj)
    obj.ToolConfiguration, obj.ToolStamp = smformconfig.active(tool), ""
    sync(obj)


def linked(obj):
    """Link to forming tool: the feature follows the tool's changes (off: it keeps its copy)."""
    if "LinkToTool" not in obj.PropertiesList:
        obj.addProperty("App::PropertyBool", "LinkToTool", GROUP, "Link to forming tool: follow the tool's changes")
        obj.LinkToTool = True
    return bool(obj.LinkToTool)


def sync(obj):
    """Copies the forming tool in again when its document is open (as SolidWorks follows the tool's file);
    without it the copy kept with the part is used."""
    tool = tool_of(obj)
    if tool is None or "Invalid" in tool.State:
        return
    smformconfig.add_props(obj)
    if obj.ToolConfiguration and obj.ToolConfiguration not in smformconfig.names(tool):
        return          # that configuration was deleted: the copy kept with the part is used
    made, done, stamp = smformconfig.read(tool, _body_of(tool), obj.ToolConfiguration, obj.ToolStamp)
    if made is not None:
        try:
            shape, _stop, _removed, ins = made.Proxy.parts(made)
            obj.ToolShape = shape
            obj.StopPoint, obj.StopNormal = made.StopPoint, made.StopNormal
            obj.RemovePoints, obj.RemoveNormals = list(made.RemovePoints), list(made.RemoveNormals)
            obj.InsertionPoint = ins
        finally:
            done()
        if obj.ToolStamp != stamp:
            obj.ToolStamp = stamp
    if tool.Document.FileName:
        obj.ToolFile = tool.Document.FileName


def is_form_feature(obj):
    return type(getattr(obj, "Proxy", None)).__name__ == "SWFormFeature"


def _cut_tools(obj):
    """The tool of a cut, or those of the copies that FreeCAD's own patterns and mirrors of cuts make: these keep no
    tool themselves."""
    from . import patterns, threadcopies
    from .multibody import _placed_tool
    from .smnormalcut import baked
    if hasattr(obj, "AddSubShape"):
        return [] if obj.AddSubShape.isNull() else [baked(_placed_tool(obj))]
    if not threadcopies.is_pattern(obj) or threadcopies._whole(obj):
        return []
    seeds = []
    for f in patterns.with_own_ends(list(obj.Originals)):
        if hasattr(f, "AddSubShape"):
            if patterns._subtractive(f) and not patterns.is_dressup(f) and not f.AddSubShape.isNull():
                seeds.append(baked(patterns._tool_shape(f)))
        else:
            seeds += _cut_tools(f)
    return [s.transformed(m, True) for _key, m in threadcopies._matrices(obj) for s in seeds]


def _later_cuts(body, form, near):
    """The tools of the cuts made after the form that reach the metal near it: a hole through a dimple is one in the
    flat sheet too."""
    out, after = [], False
    for o in body.Group:
        base = getattr(o, "BaseFeature", None)
        if after and base is not None and "Invalid" not in o.State and o.Shape.Volume < base.Shape.Volume - 1e-9:
            out += [t for t in _cut_tools(o) if t.BoundBox.intersect(near.BoundBox) and t.common(near).Volume > 1e-9]
        after = after or o is form
        if o is body.Tip:
            break
    return out


def pieces(obj):
    """(the metal a form or stamp adds to the part, the metal it takes away), kept until one of the two shapes changes:
    these are the slow steps of the flat pattern."""
    from .smnormalcut import baked
    base, formed = obj.BaseFeature.Shape, obj.Shape
    kept = getattr(obj.Proxy, "pieces", None)
    if kept is None or not (kept[0].isSame(base) and kept[1].isSame(formed)):
        b, f = baked(base), baked(formed)
        kept = obj.Proxy.pieces = base, formed, f.cut(b), b.cut(f)
    return kept[2:]


def without_forms(body, shape):
    """shape (the part's last feature) with its formed features and stamps taken back out, for the flat
    pattern: the material each one added is cut away and what it cut is put back."""
    out, metal, gaps = shape, [], []
    for o, at, by in smcopies.standing(body, lambda o: type(getattr(o, "Proxy", None)).__name__ in ("SWFormFeature", "SWStamp")):
        try:
            added, removed = (smcopies.put(shape, at) for shape in pieces(o))
            if added.Volume > 1e-9:
                metal.append(added)
            if removed.Volume > 1e-9:
                later = _later_cuts(body, by, removed) + ([] if by is o else smcopies.cuts(by))
                gaps.append(removed.cut(later) if later else removed)
        except Exception as _fw_err:
            _fw_log("smformingtool.py:393", _fw_err)
    try:
        out = out.cut(metal) if metal else out
        out = out.fuse(gaps) if gaps else out
        if metal or gaps:
            out = tidy(out)
    except Exception as _fw_err:
        _fw_log("smformingtool.py:without_forms", _fw_err)
    if len(out.Solids) == 1:
        out = out.Solids[0]
    return out


class ViewProviderForming:
    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object

    def getIcon(self):
        from .smunfold import _icon
        return _icon(ICON)

    def claimChildren(self):
        sketch = smformposition.sketch_of(self.Object)
        return [sketch] if sketch is not None else []

    def setEdit(self, vobj, mode=0):
        if mode != 0:
            return None
        obj = vobj.Object
        obj.Document.openTransaction("Edit " + obj.Label)
        try:
            cls = DefinePanel if is_forming_tool(obj) else ApplyPanel
            Gui.Control.showDialog(cls(obj, False))
        except BaseException:
            try:
                obj.Document.abortTransaction()
            except Exception:
                pass
            raise
        return True

    def unsetEdit(self, vobj, mode=0):
        return False

    def doubleClicked(self, vobj):
        Gui.ActiveDocument.setEdit(vobj.Object.Name, 0)
        return True

    def dumps(self):
        return None

    def loads(self, state):
        return None


def make(body, kind, name, label):
    doc = body.Document
    base = body.Tip
    obj = doc.addObject("PartDesign::FeaturePython", name)
    kind(obj)
    if App.GuiUp:
        ViewProviderForming(obj.ViewObject)
    body.addObject(obj)
    obj.Label = naming.next_label(doc, label)
    if kind is SWFormFeature:
        from . import smflatten
        smflatten.form_lines(body)      # in the form's own undo step
    try:
        doc.recompute()         # the new feature shows the part at once (else it is blank till a rebuild)
    except Exception as _fw_err:
        _fw_log("smformingtool.make", _fw_err)
    if base is not None:
        try:
            shown = obj.Shape is not None and not obj.Shape.isNull() and bool(obj.Shape.Faces)
            base.ViewObject.Visibility = not shown
            if shown and obj.ViewObject is not None:
                obj.ViewObject.Visibility = True
        except Exception as _fw_err:
            _fw_log("smformingtool.py:446", _fw_err)
    return obj


# ================================================================ PropertyManagers
def _close_transaction(abort):
    try:
        App.closeActiveTransaction(abort)
    except Exception as _fw_err:
        _fw_log("smformingtool.py:455", _fw_err)


def _activate(doc, later=True):
    """Makes doc the active document again: opening a tool's or the library's parts (hidden) makes them the
    active document, and the next command would then work in the wrong part."""
    try:
        if doc is None or doc.Name not in App.listDocuments():
            return
        if App.ActiveDocument is not doc:
            App.setActiveDocument(doc.Name)
        if Gui.ActiveDocument is None or Gui.ActiveDocument.Document is not doc:
            from PySide import QtWidgets
            area = Gui.getMainWindow().findChild(QtWidgets.QMdiArea)
            for w in (area.subWindowList() if area is not None else []):
                title = w.windowTitle().replace("[*]", "").rstrip("*").split(" : ")[0].strip()
                if title == doc.Label:
                    area.setActiveSubWindow(w)
                    break
        if later:
            from PySide import QtCore
            QtCore.QTimer.singleShot(0, lambda: _activate(doc, False))
    except Exception as _fw_err:
        _fw_log("smformingtool.py:478", _fw_err)


class _Panel:
    """What both PropertyManagers share: picks, apply, OK and Cancel."""

    def _start(self):
        self.busy = False
        self._fill()
        self._report()
        Gui.Selection.clearSelection()
        Gui.Selection.addObserver(self)

    def addSelection(self, doc, name, sub, point):
        from PySide import QtCore
        at = App.Vector(*point) if point else None
        QtCore.QTimer.singleShot(0, lambda: self._picked(doc, name, sub, at))

    def _base_face(self, picked, sub, at):
        """The picked face of the feature's base: (face, point on it)."""
        from .smnormalcut import baked, inside_point
        base = baked(self.obj.BaseFeature.Shape)
        element = picked.Shape.getElement(sub)
        if at is None or element.distToShape(Part.Vertex(at))[0] > 1e-4:
            at = inside_point(element)
        v = Part.Vertex(at)
        near = [f for f in base.Faces if f.distToShape(v)[0] < 1e-4]
        if not near:
            return None, None
        # a point on an edge touches several faces: the one that is the picked face
        best = min(near, key=lambda f: ((f.CenterOfMass - element.CenterOfMass).Length + abs(f.Area - element.Area)))
        if best.distToShape(v)[0] > 1e-4 or not best.isInside(at, 1e-4, True):
            at = inside_point(best)
        return best, at

    def _apply(self):
        from PySide import QtCore
        doc = self.obj.Document
        if doc.Recomputing:
            QtCore.QTimer.singleShot(50, self._apply)
            return
        self.obj.touch()
        doc.recompute()
        self._fill()
        self._report()

    def getStandardButtons(self):
        from PySide import QtWidgets
        return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel

    def _close(self, doc=None):
        if doc is None:
            try:
                doc = self.obj.Document
            except Exception:           # Cancel on a new tool: the abort took the feature away
                doc = None
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("smformingtool.py:537", _fw_err)
        Gui.Control.closeDialog()
        try:
            if Gui.ActiveDocument.getInEdit() is not None:
                Gui.ActiveDocument.resetEdit()
        except Exception as _fw_err:
            _fw_log("smformingtool.py:543", _fw_err)
        _activate(doc)

    def accept(self):
        self.pick_error = ""
        if not self._report():
            return False
        try:
            self.obj.ViewObject.Visibility = True
        except Exception as _fw_err:
            _fw_log("smformingtool.py:553", _fw_err)
        self.obj.Document.commitTransaction()
        _close_transaction(False)
        self._close()
        return True

    def reject(self):
        doc = self.obj.Document
        base = self.obj.BaseFeature if self.new else None
        doc.abortTransaction()
        _close_transaction(True)
        doc.recompute()
        if base is not None:
            try:
                base.ViewObject.Visibility = True
            except Exception as _fw_err:
                _fw_log("smformingtool.py:569", _fw_err)
        self._close(doc)
        return True

    def _show(self, text):
        self.error.setText(text)
        self.error.setVisible(bool(text))
        return not text


class DefinePanel(_Panel):
    """The Forming Tool PropertyManager: Type (Stopping Face, Faces to Remove) and Insertion Point."""

    def __init__(self, obj, new):
        from PySide import QtWidgets
        from .smbaseflange import _box
        from .smedgeflange import error_label
        from .smunfold import _DeleteKey, _list
        global _LAST
        _LAST = self
        self.obj, self.new, self.pick_error, self.busy = obj, new, "", True
        typ = _box("Type")
        f = typ.layout()
        self.error = error_label()
        f.addRow(self.error)
        f.addRow(QtWidgets.QLabel("Stopping Face"))
        self.stop = _list("SWSMFormStop", "#ccffff", "Stopping face: the flat face the sheet stops against")
        f.addRow(self.stop)
        f.addRow(QtWidgets.QLabel("Faces to Remove"))
        self.remove = _list("SWSMFormRemove", "#ffd6d6", "Faces to remove: left open in the sheet", rows=3)
        f.addRow(self.remove)
        ins = _box("Insertion Point")
        f = ins.layout()
        self.insertion = _list("SWSMFormInsertion", "#e6d6ff",
                               "Insertion point: a point on the stopping face (its middle when empty)")
        f.addRow(self.insertion)
        typ.setProperty("swstyle_pm_title", TITLE)
        typ.setProperty("swstyle_pm_icon", ICON)
        self.form = [typ, ins]
        self.active = self.stop
        self.keys = _DeleteKey(self)
        for w in (self.stop, self.remove, self.insertion):
            w.installEventFilter(self.keys)
        self._start()

    def set_active(self, w):
        if w in (self.stop, self.remove, self.insertion):
            self.active = w

    def _fill(self):
        o = self.obj
        self.stop.clear()
        if o.StopNormal.Length > 1e-9:
            self.stop.addItem("Stopping face")
        self.remove.clear()
        for k in range(len(o.RemovePoints)):
            self.remove.addItem("Face to remove %d" % (k + 1))
        self.insertion.clear()
        if o.InsertionSet:
            p = o.InsertionPoint
            self.insertion.addItem("Point (%.2f, %.2f, %.2f)" % (p.x, p.y, p.z))

    def remove_current(self, w):
        o = self.obj
        if w is self.stop:
            o.StopNormal = V()
        elif w is self.remove and w.currentRow() >= 0:
            pts, ns = list(o.RemovePoints), list(o.RemoveNormals)
            del pts[w.currentRow()], ns[w.currentRow()]
            o.RemovePoints, o.RemoveNormals = pts, ns
        elif w is self.insertion:
            o.InsertionSet = False
        self._apply()

    def _picked(self, doc_name, name, sub, at):
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("smformingtool.py:647", _fw_err)
        picked = App.getDocument(doc_name).getObject(name)
        if picked is None or not sub:
            return
        o = self.obj
        self.pick_error = ""
        if sub.startswith("Vertex"):
            o.InsertionPoint = picked.Shape.getElement(sub).Point
            o.InsertionSet = True
        elif sub.startswith("Face"):
            face, p = self._base_face(picked, sub, at)
            if face is None:
                return
            n = face.normalAt(*face.Surface.parameter(p))
            if self.active is self.insertion:
                o.InsertionPoint, o.InsertionSet = p, True
            elif self.active is self.remove or (o.StopNormal.Length > 1e-9 and self.active is not self.stop):
                pts, ns = list(o.RemovePoints), list(o.RemoveNormals)
                pts.append(p)
                ns.append(n)
                o.RemovePoints, o.RemoveNormals = pts, ns
            else:
                if face.Surface.TypeId != "Part::GeomPlane":
                    self.pick_error = "The stopping face must be a flat face."
                    self._report()
                    return
                o.StopPoint, o.StopNormal = p, n
                self.active = self.remove
        self._apply()

    def _report(self):
        o = self.obj
        if self.pick_error:
            return self._show(self.pick_error)
        if o.StopNormal.Length < 1e-9:
            return self._show(DEFINE_MESSAGE)
        if "Invalid" in o.State:
            return self._show(o.getStatusString())
        return self._show("")


class ApplyPanel(_Panel):
    """The Form Tool Feature PropertyManager: the tool, the placement face, rotation, Flip Tool, positions."""

    def __init__(self, obj, new):
        from PySide import QtWidgets
        from .smbaseflange import _box, _spin
        from .smedgeflange import error_label
        from .smunfold import _DeleteKey, _list
        global _LAST
        _LAST = self
        self.obj, self.new, self.pick_error, self.busy = obj, new, "", True
        typ = _box("Type")
        f = typ.layout()
        self.error = error_label()
        f.addRow(self.error)
        self.tool = QtWidgets.QComboBox()
        self.tool.setObjectName("SWSMFormTool")
        self.tools = tools()
        for k, t in enumerate(self.tools):
            self.tool.addItem("%s (%s)" % (_body_of(t).Label if _body_of(t) else t.Label, t.Document.Label))
        f.addRow("Forming tool:", self.tool)
        f.addRow(QtWidgets.QLabel("Placement Face"))
        self.face = _list("SWSMFormFace", "#d6ecff", "The sheet metal face the tool goes on")
        f.addRow(self.face)
        self.angle = _spin("SWSMFormAngle", float(obj.RotationAngle), -360.0, 360.0, suffix=" deg", step=5.0)
        self.angle.setToolTip("Rotation angle")
        f.addRow("Rotation angle:", self.angle)
        self.flip = QtWidgets.QPushButton("Flip Tool")
        self.flip.setObjectName("SWSMFormFlip")
        self.flip.setCheckable(True)
        self.flip.setChecked(bool(obj.FlipTool))
        f.addRow(self.flip)
        self.config_box = _box("Configuration")
        self.config = QtWidgets.QComboBox()
        self.config.setObjectName("SWSMFormConfiguration")
        self.config.setToolTip("The forming tool's configuration")
        self.config_box.layout().addRow(self.config)
        link = _box("Link")
        self.link = QtWidgets.QCheckBox("Link to forming tool")
        self.link.setObjectName("SWSMFormLink")
        self.link.setToolTip("Follow the forming tool's changes; off, the feature keeps the copy it has")
        self.link.setChecked(linked(obj))
        self.replace = QtWidgets.QPushButton("Replace Tool")
        self.replace.setObjectName("SWSMFormReplace")
        self.replace.setToolTip("Use another forming tool for this feature")
        self.replace.clicked.connect(self._replace_menu)
        link.layout().addRow(self.link)
        link.layout().addRow(self.replace)
        pos = _box("Position")
        f = pos.layout()
        self.positions = _list("SWSMFormPositions", "#e6d6ff",
                               "Where the tool goes: pick points on the placement face", rows=3)
        f.addRow(self.positions)
        self.edit_sketch = QtWidgets.QPushButton("Edit Sketch")
        self.edit_sketch.setObjectName("SWSMFormEditSketch")
        self.edit_sketch.setToolTip("OK, and open the sketch of the positions to dimension them")
        self.edit_sketch.clicked.connect(self._to_sketch)
        f.addRow(self.edit_sketch)
        typ.setProperty("swstyle_pm_title", APPLY_TITLE)
        typ.setProperty("swstyle_pm_icon", ICON)
        self.flat = smformflat.Visibility(obj, self._apply)
        self.form = [typ, self.config_box, link, pos, self.flat.box]
        self.active = self.face
        self.keys = _DeleteKey(self)
        for w in (self.face, self.positions):
            w.installEventFilter(self.keys)
        current = tool_of(obj)
        if current is not None and current in self.tools:
            self.tool.setCurrentIndex(self.tools.index(current))
        elif self.tools and not obj.ToolName:
            use(obj, self.tools[0])
        elif obj.ToolName:
            # the tool's document is closed: the copy kept with the part is used
            self.tool.insertItem(0, "%s (copy kept with the part)" % obj.ToolLabel)
            self.tools.insert(0, None)
            self.tool.setCurrentIndex(0)
        self.tool.currentIndexChanged.connect(self._changed)
        self._configurations()
        self.config.currentIndexChanged.connect(self._configured)
        self.angle.valueChanged.connect(self._changed)
        self.flip.toggled.connect(self._changed)
        self.link.toggled.connect(self._changed)
        self._start()

    def set_active(self, w):
        if w in (self.face, self.positions):
            self.active = w

    def _fill(self):
        o = self.obj
        self.face.clear()
        if o.FaceNormal.Length > 1e-9:
            self.face.addItem("Placement face")
        self.positions.clear()
        for p in o.Positions:
            self.positions.addItem("Point (%.2f, %.2f, %.2f)" % (p.x, p.y, p.z))

    def remove_current(self, w):
        o = self.obj
        if w is self.face:
            o.FaceNormal, o.Positions = V(), []
            if smformposition.sketch_of(o) is not None:
                smformposition.put(o, [])
        elif w is self.positions and w.currentRow() >= 0:
            pts = list(o.Positions)
            del pts[w.currentRow()]
            smformposition.put(o, pts)
        self._apply()

    def _picked(self, doc_name, name, sub, at):
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("smformingtool.py:786", _fw_err)
        picked = App.getDocument(doc_name).getObject(name)
        if picked is None or not sub.startswith("Face"):
            return
        o = self.obj
        self.pick_error = ""
        face, p = self._base_face(picked, sub, at)
        if face is None:
            return
        if face.Surface.TypeId != "Part::GeomPlane":
            self.pick_error = "The placement face must be a flat face."
            self._report()
            return
        n = face.normalAt(*face.Surface.parameter(p))
        same = o.FaceNormal.Length > 1e-9 and abs(abs(n.dot(o.FaceNormal)) - 1) < 1e-7 and \
            abs((p - o.FacePoint).dot(n)) < 1e-6
        if not same:
            # a new placement face: the tool goes where it was picked
            o.FacePoint, o.FaceNormal = p, n
            smformposition.new_face(o, p)
        else:
            smformposition.put(o, list(o.Positions) + [p])
        self._apply()

    def _to_sketch(self):
        from PySide import QtCore
        o = self.obj
        if not self._report():
            return
        smformposition.put(o, list(o.Positions))
        name, sketch = o.Document.Name, o.PositionSketch.Name
        if self.accept():
            QtCore.QTimer.singleShot(0, lambda: smformposition.edit(name, sketch))

    def _configurations(self):
        """Lists the tool's configurations; a tool with one configuration has no list."""
        tool = tool_of(self.obj)
        smformconfig.add_props(self.obj)
        names = smformconfig.names(tool)
        now = self.obj.ToolConfiguration or smformconfig.active(tool)
        if now and now not in names:
            names = [now] + names       # deleted from the tool, or its document is closed
        busy, self.busy = self.busy, True
        self.config.clear()
        self.config.addItems(names)
        self.config.setCurrentIndex(names.index(now) if now else -1)
        self.config_box.setVisible(len(names) > 1)
        self.busy = busy

    def _configured(self, *_a):
        if self.busy:
            return
        o, tool = self.obj, tool_of(self.obj)
        if tool is None or self.config.currentText() not in smformconfig.names(tool):
            self._configurations()
            return
        before = o.ToolConfiguration, o.ToolStamp
        o.ToolConfiguration, o.ToolStamp = self.config.currentText(), ""
        why = ""
        try:
            sync(o)
        except (ValueError, RuntimeError) as error:     # the form stays as it was, and the list says so
            why = str(error)
            o.ToolConfiguration, o.ToolStamp = before
            self._configurations()
        self._apply()
        if why:
            self._show(why)

    def _changed(self, *_a):
        if self.busy:
            return
        o = self.obj
        k = self.tool.currentIndex()
        if 0 <= k < len(self.tools) and self.tools[k] is not None and (tool_of(o) is not self.tools[k] or not o.ToolName):
            use(o, self.tools[k])       # a tool picked (or Replace Tool): copied in, linked or not
            self._configurations()
        linked(o)
        o.LinkToTool = self.link.isChecked()
        o.RotationAngle = self.angle.value()
        o.FlipTool = self.flip.isChecked()
        self._apply()

    def _replace_menu(self):
        from PySide import QtWidgets
        menu = QtWidgets.QMenu(self.replace)
        menu.setObjectName("SWSMFormReplaceMenu")
        for k in range(self.tool.count()):
            if self.tools[k] is None:
                continue
            a = menu.addAction(self.tool.itemText(k))
            a.triggered.connect(lambda _c=False, k=k: self.tool.setCurrentIndex(k))
        self.replace_menu = menu
        menu.popup(self.replace.mapToGlobal(self.replace.rect().bottomLeft()))
        return menu

    def _report(self):
        o = self.obj
        if not self.tools:
            return self._show("No forming tool is open: make a part a forming tool with Forming Tool first.")
        if self.pick_error:
            return self._show(self.pick_error)
        if o.FaceNormal.Length < 1e-9 or not o.Positions:
            return self._show(APPLY_MESSAGE)
        if "Invalid" in o.State:
            return self._show(o.getStatusString())
        return self._show("")


# ================================================================ command
def _active_body():
    if App.ActiveDocument is None:
        return None
    try:
        if Gui.Control.activeDialog():
            return None
        body = Gui.ActiveDocument.ActiveView.getActiveObject("pdbody")
    except Exception as _fw_err:
        _fw_log("smformingtool.py:865", _fw_err)
        return None
    return body


NO_SOLID = "The part has no solid bodies. Only solid bodies are supported."


def _has_solid(body):
    return body.Tip is not None and not body.Tip.Shape.isNull() and bool(body.Tip.Shape.Solids)


def _is_sheet(body):
    from . import smflatten
    return smflatten.root(body) is not None


def start():
    body = _active_body()
    if body is None:
        return
    if not _has_solid(body):
        # as SolidWorks: a message, and no PropertyManager
        from PySide import QtWidgets
        QtWidgets.QMessageBox.warning(Gui.getMainWindow(), TITLE, NO_SOLID)
        return
    doc = body.Document
    picked = [(o.Document.Name, o.Object.Name, sub, App.Vector(p)) for o in Gui.Selection.getSelectionEx()
              for sub, p in zip(o.SubElementNames, o.PickedPoints) if sub.startswith("Face")]
    if _is_sheet(body):
        from . import smflatten
        if smflatten.blocked():
            return
        doc.openTransaction(APPLY_TITLE)
        obj = make(body, SWFormFeature, "FormTool", "Form Tool")
        panel = ApplyPanel(obj, True)
    else:
        existing = next((o for o in body.Group if is_forming_tool(o)), None)
        if existing is not None:
            Gui.ActiveDocument.setEdit(existing.Name, 0)
            return
        doc.openTransaction(TITLE)
        obj = make(body, SWFormingTool, "FormingTool", "Forming Tool")
        panel = DefinePanel(obj, True)
    Gui.Control.showDialog(panel)
    for doc_name, name, sub, at in picked[:1]:
        panel._picked(doc_name, name, sub, at)


class Command:
    def GetResources(self):
        from .smunfold import _icon
        return {"Pixmap": _icon(ICON), "MenuText": "Forming Tool",
                "ToolTip": "Makes a part a forming tool, or presses a forming tool into a sheet metal face."}

    def IsActive(self):
        return _active_body() is not None

    def Activated(self):
        start()


def register():
    if COMMAND not in Gui.listCommands():
        Gui.addCommand(COMMAND, Command())
