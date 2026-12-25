# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Trim Surface. FreeCAD's nearest commands are Boolean Fragments and Slice Apart,
which cut everything into loose pieces and leave the cleaning up to you.

SolidWorks:
- Standard: pick a trimming tool (a surface, a plane, a sketch or a curve), then click the pieces
  of the other surfaces to keep (or to remove).
- Mutual: pick two or more surfaces that cut each other, then click the pieces to keep or
  remove; what is left is one surface.

Here it is a Part feature of its own (outside bodies, like FreeWorks' other surfaces). It
splits the surfaces with the tool (or with each other), groups the split faces into the pieces
the cut lines bound, and keeps or removes the pieces that hold a picked point. The picked
points are stored, not face names, so the trim survives a change of the surfaces it trims.
The trimmed surfaces and the tool are hidden and shown under the trim in the tree.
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
from PySide import QtCore, QtWidgets

from . import naming
from . import ownframe
from . import pmboxes

V = App.Vector
COMMAND = "SWStyle_TrimSurface"
TITLE = "Trim Surface"
ICON = "FEATURES_TRIM_SURFACE"
TOL = 1e-6
PICK_TOL = 1e-3


# --------------------------------------------------------------------------- shapes
def _faces(obj):
    shape = Part.getShape(obj)
    return shape.Faces


def _size(shapes):
    box = None
    for shape in shapes:
        b = shape.BoundBox
        if not b.isValid():
            continue
        if box is None:
            box = App.BoundBox(b)
        else:
            box.add(b)
    return (box.DiagonalLength if box is not None else 100.0) * 2.0 + 10.0, box


def _grown(face, size, how):
    """Split all: the tool face carried on past its edges, Natural (on its own surface) or
    Linear (straight on from each edge), so it splits the targets right across."""
    if how == "Natural":
        try:
            u0, u1, v0, v1 = face.ParameterRange
            s = face.Surface
            if s.isUPeriodic():
                du = 0
            else:
                du = (u1 - u0)
            if s.isVPeriodic():
                dv = 0
            else:
                dv = (v1 - v0)
            grow = []
            if type(s).__name__ in ("Plane", "Cylinder", "Cone", "SurfaceOfExtrusion"):
                grow.append((size if du else 0, size if dv else 0))   # these run on for ever: reach past the targets
            grow += [(du * k, dv * k) for k in (4.0, 2.0, 1.0, 0.5)]
            # a closed surface (cylinder, cone, sphere, torus) runs on round its whole period:
            # SolidWorks' Natural carries a partial arc on round the circle
            full_u = s.isUPeriodic() and (u1 - u0) < s.UPeriod() - 1e-9
            full_v = s.isVPeriodic() and (v1 - v0) < s.VPeriod() - 1e-9
            for gu, gv in grow:
                if type(s).__name__ in ("Cylinder", "Cone"):
                    gu = 0 if s.isUPeriodic() else gu
                lo_u, hi_u = (u0, u0 + s.UPeriod()) if full_u else (u0 - gu, u1 + gu)
                lo_v, hi_v = (v0, v0 + s.VPeriod()) if full_v else (v0 - gv, v1 + gv)
                try:
                    big = s.toShape(lo_u, hi_u, lo_v, hi_v)
                    if big.isValid():
                        return big
                except Exception:
                    continue
        except Exception as _fw_err:
            _fw_log("trimsurface.py:99", _fw_err)
    faces = [face]
    for edge in face.Edges:
        mid = edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2.0)
        u, v = face.Surface.parameter(mid)
        side = face.normalAt(u, v).cross(edge.tangentAt((edge.FirstParameter + edge.LastParameter) / 2.0))
        side.normalize()
        if face.isInside(mid + side * (edge.Length * 1e-3 + 1e-4), 1e-6, True):
            side = side * -1
        faces += edge.extrude(side * size).Faces
    return Part.makeShell(faces)


def tool_shape(tool, targets, split_all=True, how="Natural"):
    """The trimming tool as a shape big enough to cut the targets: a surface as it is (with Split
    all, carried on past its edges), a plane as a square face, a sketch's curves pushed both ways
    along its normal, a curve as it lies on each surface (CurveTool)."""
    size, box = _size([ownframe.shape(t) for t in targets])
    centre = box.Center if box is not None else V()
    kind = tool.TypeId
    if kind in ("App::Plane", "PartDesign::Plane", "Part::DatumPlane") or tool.isDerivedFrom("App::Plane"):
        placement = ownframe.placement(tool)
        normal = placement.Rotation.multVec(V(0, 0, 1))
        origin = placement.Base
        # the square's centre: the targets' centre dropped onto the plane
        foot = centre - normal * (centre - origin).dot(normal)
        plane = Part.Plane(foot, normal)
        return plane.toShape(-size, size, -size, size)
    shape = ownframe.shape(tool)
    if shape.Edges and not shape.Faces and kind != "Sketcher::SketchObject":
        return CurveTool(shape.Edges)
    if kind == "Sketcher::SketchObject":
        placement = ownframe.placement(tool)
        normal = placement.Rotation.multVec(V(0, 0, 1))
        edges = [e for e in shape.Edges if not getattr(e, "isConstruction", False)]
        wire = Part.Compound(edges)
        wire.translate(normal * -size)
        return wire.extrude(normal * (2 * size))
    if split_all and shape.Faces:
        try:
            return Part.makeCompound([_grown(f, size, how) for f in shape.Faces])
        except Exception:
            return shape
    return shape


def _middle(edge):
    return edge.valueAt(0.5 * (edge.FirstParameter + edge.LastParameter))


class CurveTool:
    """A curve as the trimming tool. It cuts each face where it lies on it; beside the face, where it falls on it
    square to the face. A sketch cuts along its own normal instead, but a curve has none."""
    ON = 5e-3           # a curve this near to the face lies on it (one drawn through points of a round face)
    GAP = 1e-3          # an end this near to the rim of the face reaches it

    def __init__(self, edges):
        self.edges = [e for e in edges if e.Length > 1e-7]

    def isSame(self, other):
        return other is self

    def on(self, target):
        """What cuts each face of target: [(curves on the face, how exact they are) or None, ...]"""
        faces = target.Faces
        runs = [[] for _ in faces]
        for edge in self.edges:
            for i, a, b in self._shared(edge, faces):
                runs[i].append((edge, a, b))
        out = []
        for face, mine in zip(faces, runs):
            cuts, tol = [], TOL
            for edge, a, b in mine:
                try:
                    curve, miss = self._laid(edge, a, b, face)
                except Exception as _fw_err:
                    _fw_log("trimsurface.curve_on", _fw_err)
                    continue
                for end in curve.Vertexes if not curve.isClosed() else []:
                    gap = min(e.distToShape(end)[0] for e in face.Edges)
                    if gap < self.GAP:
                        miss = max(miss, gap)
                cuts.append(curve)
                tol = max(tol, 1.5 * miss)
            out.append((Part.makeCompound(cuts), tol) if cuts else None)
        return out

    @staticmethod
    def _shared(edge, faces, n=64):
        """(face number, from, to): the face each stretch of the edge is nearest to."""
        a, b = edge.FirstParameter, edge.LastParameter
        if len(faces) == 1:
            return [(0, a, b)]

        def near(t):
            vertex = Part.Vertex(edge.valueAt(t))
            far = [f.distToShape(vertex)[0] for f in faces]
            return {i for i, d in enumerate(far) if d <= min(far) + 1e-6}
        at = [a + (b - a) * k / n for k in range(n + 1)]
        owners = [near(t) for t in at]

        def border(i, inside, outside):
            for _ in range(40):
                half = 0.5 * (inside + outside)
                if i in near(half):
                    inside = half
                else:
                    outside = half
            return inside
        out = []
        for i in sorted(set().union(*owners)):
            k = 0
            while k <= n:
                if i not in owners[k]:
                    k += 1
                    continue
                m = k
                while m < n and i in owners[m + 1]:
                    m += 1
                low = at[k] if k == 0 else border(i, at[k], at[k - 1])
                high = at[m] if m == n else border(i, at[m], at[m + 1])
                if high - low > 1e-9 * (b - a):
                    out.append((i, low, high))
                k = m + 1
        return out

    def _laid(self, edge, a, b, face):
        """(the stretch a..b of the edge laid on the face, how far it is off the face)"""
        surface = face.Surface

        def foot(t):
            p = edge.valueAt(t)
            return surface.value(*surface.parameter(p)), p
        whole = a == edge.FirstParameter and b == edge.LastParameter
        off = max(q.distanceToPoint(p) for q, p in (foot(a + (b - a) * k / 64.0) for k in range(65)))
        if off <= self.ON:
            return (edge if whole else edge.Curve.toShape(a, b)), off
        closed = whole and edge.isClosed()
        n = 32
        while True:
            points = [foot(a + (b - a) * k / n)[0] for k in range(n + 1)]
            if isinstance(surface, Part.Plane) and isinstance(edge.Curve, Part.Line):
                return Part.makeLine(points[0], points[-1]), 0.0
            curve = Part.BSplineCurve()
            if closed:
                curve.interpolate(Points=points[:-1], PeriodicFlag=True)
            else:
                curve.interpolate(points)
            shape = curve.toShape()
            step = max(1, n // 64)
            miss = max(shape.distToShape(Part.Vertex(foot(a + (b - a) * (k + 0.5) / n)[0]))[0] for k in range(0, n, step))
            if miss < 1e-5 or n >= 1024:
                return shape, miss
            n *= 2


def _pieces(faces, cutters):
    """Faces grouped into pieces: two faces are in one piece when they share an edge that is
    not a cut line (does not lie on one of the cutters). Edges are matched by where they are,
    since faces split one at a time do not share edge objects."""
    def on_cut(point):
        vertex = Part.Vertex(point)
        return any(c.distToShape(vertex)[0] < 1e-5 for c in cutters)
    parent = list(range(len(faces)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    seen = []          # (middle, length, face index)
    for i, face in enumerate(faces):
        for edge in face.Edges:
            middle, length = _middle(edge), edge.Length
            for point, other_length, j in seen:
                if j != i and abs(length - other_length) < 1e-6 and point.distanceToPoint(middle) < 1e-6 \
                        and not on_cut(middle):
                    parent[find(i)] = find(j)
            seen.append((middle, length, i))
    groups = {}
    for i in range(len(faces)):
        groups.setdefault(find(i), []).append(faces[i])
    return list(groups.values())


def split(targets, cutters):
    """[[faces of one piece], ...] of each target shape split by the cutters."""
    out = []
    for target in targets:
        others = [c for c in cutters if not c.isSame(target)]
        faces, used = [], [c for c in others if not isinstance(c, CurveTool)]
        curves = [c.on(target) for c in others if isinstance(c, CurveTool)]
        for i, face in enumerate(target.Faces):
            laid = [c[i] for c in curves if c[i] is not None]
            tools = [c for c in others if not isinstance(c, CurveTool)] + [shape for shape, _ in laid]
            used += [shape for shape, _ in laid]
            if not tools:
                faces.append(face)
                continue
            result, mapping = face.generalFuse(tools, max([TOL] + [tol for _, tol in laid]))
            parts = [f for f in (mapping[0] if mapping else []) if f.ShapeType == "Face"]
            faces.extend(parts or [face])
        out.extend(_pieces(faces, used))
    return out


def _pickable(obj, on):
    """See-through pieces stay clickable while the page is open: selection through transparency
    (Options > Selection) would otherwise let the clicks pass through them."""
    try:
        from . import optionsextras2 as ox
    except Exception:
        ox = None
    key = (obj.Document.Name, obj.Name)
    if ox is not None:
        if on:
            ox.PICKABLE.add(key)
        else:
            ox.PICKABLE.discard(key)
        try:
            ox.apply_through(obj.Document)
        except Exception as _fw_err:
            _fw_log("trimsurface.py:209", _fw_err)
    if on and obj.ViewObject is not None and "Selectable" in obj.ViewObject.PropertiesList:
        obj.ViewObject.Selectable = True


def _empty():
    """Nothing kept: an empty compound, not a null shape (a null shape breaks anything that asks its type)."""
    return Part.makeCompound([])


def _on_face(obj, element, point):
    """The point of the clicked face itself. The view reports one on the drawn mesh, which is up to some tenths of a
    millimetre off a curved face: too far to tell which piece it is on."""
    try:
        place = ownframe.holder(obj)
        face = Part.getShape(obj, element, needSubElement=True)
        far, near, _info = Part.Vertex(place.inverse().multVec(point)).distToShape(face)
        if far < 0.05 + 0.01 * face.BoundBox.DiagonalLength:
            return place.multVec(near[0][1])
    except Exception as _fw_err:
        _fw_log("trimsurface.on_face", _fw_err)
    return point


def _holds(piece, point):
    vertex = Part.Vertex(point)
    return min(f.distToShape(vertex)[0] for f in piece) < PICK_TOL


def choose(targets, cutters, points, keep=True):
    """(the pieces kept, the pieces dropped, all pieces)"""
    pieces = split(targets, cutters)
    chosen = []
    reach = None
    for point in points:
        vertex = Part.Vertex(point)
        distances = sorted((min(f.distToShape(vertex)[0] for f in piece), i)
                           for i, piece in enumerate(pieces))
        if not distances:
            raise ValueError("The trim region is gone. Edit Trim Surface and select a region again.")
        distance, i = distances[0]
        if len(distances) > 1 and distances[1][0] - distance < PICK_TOL:
            raise ValueError("This pick could refer to two trim regions. Pick inside the intended region.")
        if distance >= PICK_TOL:
            # A raised surface can move away from the saved pick. Keep the existing reach limit.
            if reach is None:
                box = Part.makeCompound([f for p in pieces for f in p]).BoundBox
                reach = 0.25 * box.DiagonalLength
            if not distance < reach:
                raise ValueError("The trim region moved too far. Edit Trim Surface and select it again.")
        if pieces[i] not in chosen:
            chosen.append(pieces[i])
    others = [p for p in pieces if p not in chosen]
    return (chosen, others, pieces) if keep else (others, chosen, pieces)


def trim(targets, cutters, points, keep=True):
    """The kept pieces as one shape; (shape, all pieces)."""
    kept, _dropped, pieces = choose(targets, cutters, points, keep)
    faces = [f for p in kept for f in p]
    if not faces:
        return _empty(), pieces
    if len(faces) == 1:
        return faces[0], pieces
    shape = Part.makeCompound(faces)
    if len(faces) > 1:
        try:
            from . import sewtol
            sewn = sewtol.joined(faces)
            if sewn.Shells:
                shells = sewn.Shells
                shape = shells[0] if len(shells) == 1 and not sewn.Faces[len(shells[0].Faces):] \
                    else Part.makeCompound(shells + [f for f in sewn.Faces if not any(f.isSame(g) for s in shells for g in s.Faces)])
        except Exception as _fw_err:
            _fw_log("trimsurface.py:258", _fw_err)
    return shape, pieces


# --------------------------------------------------------------------------- the feature
NOT_CUT = "The trimming tool does not cut the surfaces apart. Move it or make it longer."
NOT_CUT_MUTUAL = "The surfaces do not cut each other apart. Move them or make them longer."


def _split_props(obj):
    """Surface Split Options (added to trims made before they existed)."""
    if "SplitAll" not in obj.PropertiesList:
        obj.addProperty("App::PropertyBool", "SplitAll", "Surface Split Options",
                        "Split all: the tool carries on past its edges to split the surfaces right across")
    if "SplitHow" not in obj.PropertiesList:
        obj.addProperty("App::PropertyEnumeration", "SplitHow", "Surface Split Options",
                        "Natural: on along the tool's own surface. Linear: straight on from its edges")
        obj.SplitHow = ["Natural", "Linear"]
    if "CreateSolid" not in obj.PropertiesList:
        obj.addProperty("App::PropertyBool", "CreateSolid", "Trim Surface",
                        "Mutual: a solid when the trimmed surfaces close a volume")


def _cutters(obj):
    """What cuts the surfaces: the tool, or (Mutual) the surfaces themselves."""
    if obj.TrimType != "Standard":
        return [ownframe.shape(s) for s in obj.Surfaces]
    if obj.TrimmingTool is None:
        return []
    return [tool_shape(obj.TrimmingTool, list(obj.Surfaces), getattr(obj, "SplitAll", False),
                       getattr(obj, "SplitHow", "Natural"))]


def _single_plane(obj):
    if (obj.TrimType != "Standard" or obj.TrimmingTool is None
            or len(obj.Surfaces) != 1 or len(obj.Pieces) != 1):
        return None
    tool = ownframe.shape(obj.TrimmingTool, obj)
    if len(tool.Faces) == 1 and isinstance(tool.Faces[0].Surface, Part.Plane):
        return tool.Faces[0].Surface
    return None


def _mark_side(obj):
    if "FwTrimSide" not in obj.PropertiesList:
        return
    obj.FwTrimSide = []
    plane = _single_plane(obj)
    if plane is not None:
        point = obj.Pieces[0]
        distance = (point - plane.Position).dot(plane.Axis)
        if abs(distance) > PICK_TOL:
            obj.FwTrimSide = [point, plane.Axis if distance > 0 else -plane.Axis]


def _check_side(obj):
    mark = getattr(obj, "FwTrimSide", None)
    if not mark or obj.TrimType != "Standard" or not obj.Pieces:
        return
    plane = _single_plane(obj)
    if (len(mark) != 2 or plane is None or (mark[0] - obj.Pieces[0]).Length > 1e-7
            or abs(abs(mark[1].dot(plane.Axis)) - 1.0) > 1e-7
            or (obj.Pieces[0] - plane.Position).dot(mark[1]) <= PICK_TOL):
        raise ValueError("The trimming surface moved across the saved pick or changed direction. "
                         "Clear the piece and pick inside the intended region again.")


def _own_points(obj):
    """The picked points are kept in the trim's own coordinates (ownframe). An earlier version, and a macro that
    calls make(), gives them as clicked, in the document's: they are taken over once."""
    move = ownframe.carried_over(obj)
    if move is None:
        return
    obj.Pieces = [move.multVec(p) for p in obj.Pieces]
    mark = list(getattr(obj, "FwTrimSide", None) or [])
    if len(mark) == 2:
        obj.FwTrimSide = [move.multVec(mark[0]), move.Rotation.multVec(mark[1])]


def _set_surfaces(obj, surfaces):
    """Gives the trim its surfaces. Its own coordinates are the first one's: with another one first, the picked
    points are taken over."""
    before = ownframe.own(obj)
    obj.Surfaces = surfaces
    move = ownframe.own(obj).inverse().multiply(before)
    if not move.isIdentity(ownframe.NEAR):
        obj.Pieces = [move.multVec(p) for p in obj.Pieces]


class TrimSurface:
    FRAME_FROM = ("Surfaces",)

    def __init__(self, obj):
        obj.addProperty("App::PropertyEnumeration", "TrimType", "Trim Surface", "Standard: a tool trims the "
                        "surfaces. Mutual: the surfaces trim each other.")
        obj.TrimType = ["Standard", "Mutual"]
        obj.addProperty("App::PropertyLinkGlobal", "TrimmingTool", "Trim Surface",
                        "Standard: the surface, plane or sketch that trims")
        obj.addProperty("App::PropertyLinkListGlobal", "Surfaces", "Trim Surface",
                        "The surfaces trimmed (Mutual: the surfaces that trim each other)")
        obj.addProperty("App::PropertyEnumeration", "Selections", "Trim Surface", "Keep or remove the picked pieces")
        obj.Selections = ["Keep selections", "Remove selections"]
        obj.addProperty("App::PropertyVectorList", "Pieces", "Trim Surface", "A point on each picked piece")
        obj.addProperty("App::PropertyInteger", "PieceCount", "Trim Surface", "How many pieces the cut makes")
        obj.setEditorMode("PieceCount", 1)
        obj.addProperty("App::PropertyVectorList", "FwTrimSide", "Trim Surface",
                        "Picked point and side of a single planar tool")
        obj.setEditorMode("FwTrimSide", 2)
        _split_props(obj)
        obj.addProperty("App::PropertyBool", "MustCut", "Trim Surface",
                        "A tool that does not cut the surfaces apart is an error (not in trims from before)", 4)
        obj.MustCut = True
        obj.Proxy = self

    def mustExecute(self, obj):
        return ownframe.left_behind(obj)

    @ownframe.worked
    def execute(self, obj):
        targets = list(obj.Surfaces or [])
        if not targets:
            obj.Shape = _empty()
            return
        _own_points(obj)
        shapes = [ownframe.shape(t) for t in targets]
        if obj.TrimType == "Standard" and obj.TrimmingTool is None:
            obj.Shape = _empty()
            obj.PieceCount = 0
            return
        _check_side(obj)
        shape, pieces = trim(shapes, _cutters(obj), list(obj.Pieces), obj.Selections == "Keep selections")
        # a trim from before that never cut anything stays as it was; one that did, and no longer does, has lost its cut
        if obj.Pieces and (getattr(obj, "MustCut", False) or obj.PieceCount > len(pieces)) \
                and len(pieces) <= len(split(shapes, [])):
            raise ValueError(NOT_CUT if obj.TrimType == "Standard" else NOT_CUT_MUTUAL)
        obj.PieceCount = len(pieces)
        if getattr(obj, "CreateSolid", False) and obj.TrimType == "Mutual":
            from . import boundarysurface
            shape = boundarysurface.as_solid(shape)
        ownframe.put(obj, shape)

    def onDocumentRestored(self, obj):
        _split_props(obj)
        obj.Proxy = self

    def dumps(self):
        return None

    def loads(self, state):
        return None


class View:
    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object

    def getIcon(self):
        try:
            from . import icons
            icon = icons.family(ICON)
            if not icon.isNull():
                return icon         # a QIcon: FreeCAD reads a returned QPixmap as a QIcon
        except Exception as _fw_err:
            _fw_log("trimsurface.py:335", _fw_err)
        return ":/icons/booleans/Part_BooleanFragments.svg"

    def claimChildren(self):
        # SolidWorks: Surface-Trim1 takes in only a sketch used as the trim tool; the trimmed surfaces
        # (Surface-Sweep1 ...) stay in the tree where they were made (surface run 11-27)
        obj = self.Object
        tool = obj.TrimmingTool if obj.TrimType == "Standard" else None
        if tool is not None and tool.TypeId.startswith("Sketcher::"):
            return [tool]
        return []

    def setEdit(self, vobj, mode=0):
        if mode != 0:
            return None
        Gui.Control.showDialog(Panel(vobj.Object))
        return True

    def unsetEdit(self, vobj, mode=0):
        Gui.Control.closeDialog()
        return True

    def doubleClicked(self, vobj):
        Gui.ActiveDocument.setEdit(vobj.Object.Name)
        return True

    def dumps(self):
        return None

    def loads(self, state):
        return None


# --------------------------------------------------------------------------- PropertyManager
_open = {"panel": None}


def current():
    return _open["panel"]


def _mesh(shape, move):
    """(points, triangles) of a surface, in the document's coordinates."""
    points, triangles = shape.copy().tessellate(max(shape.BoundBox.DiagonalLength / 500.0, 0.01))
    return [tuple(move.multVec(p)) for p in points], triangles


class _Dropped:
    """The pieces the trim leaves out, drawn while the page shows them. A click on one goes to picked(point)."""

    def __init__(self, view, picked):
        self.view, self.picked = view, picked
        self.node, self.down = None, None
        self.call = view.addEventCallback("SoMouseButtonEvent", self._mouse)

    def draw(self, pieces, move, colour):
        from pivy import coin
        self.clear()
        root = coin.SoSeparator()
        root.setName("FWTrimDropped")
        hints = coin.SoShapeHints()
        hints.vertexOrdering = coin.SoShapeHints.COUNTERCLOCKWISE     # lit on both sides
        hints.creaseAngle = 0.5
        material = coin.SoMaterial()
        material.diffuseColor.setValue(*colour)
        for child in (hints, material):
            root.addChild(child)
        for piece in pieces:
            for face in piece:
                points, triangles = _mesh(face, move)
                if not triangles:
                    continue
                part = coin.SoSeparator()
                coords = coin.SoCoordinate3()
                coords.point.setValues(0, len(points), points)
                mesh = coin.SoIndexedFaceSet()
                index = [i for t in triangles for i in (t[0], t[1], t[2], -1)]
                mesh.coordIndex.setValues(0, len(index), index)
                part.addChild(coords)
                part.addChild(mesh)
                flat = coin.SoLightModel()
                flat.model = coin.SoLightModel.BASE_COLOR
                black = coin.SoBaseColor()
                black.rgb.setValue(0.1, 0.1, 0.1)
                part.addChild(flat)
                part.addChild(black)
                for edge in face.Edges:
                    if edge.Degenerated:        # the pole of a ball: no length and no curve
                        continue
                    rim = [tuple(move.multVec(p)) for p in edge.discretize(Number=2 if isinstance(edge.Curve, Part.Line) else 48)]
                    line = coin.SoSeparator()
                    at = coin.SoCoordinate3()
                    at.point.setValues(0, len(rim), rim)
                    line.addChild(at)
                    line.addChild(coin.SoLineSet())
                    part.addChild(line)
                root.addChild(part)
        self.view.getSceneGraph().addChild(root)
        self.node = root

    def clear(self):
        if self.node is None:
            return
        try:
            from . import scenedetach
            scenedetach.detach_later(self.view.getSceneGraph(), self.node)
        except Exception as _fw_err:
            _fw_log("trimsurface.dropped", _fw_err)
        self.node = None

    def hit(self, pos):
        """The point of a drawn piece under the pointer (document coordinates), or None."""
        from pivy import coin
        if self.node is None:
            return None
        root = coin.SoSeparator()
        root.ref()
        try:
            root.addChild(self.view.getCameraNode())
            root.addChild(self.node)
            action = coin.SoRayPickAction(self.view.getViewer().getSoRenderManager().getViewportRegion())
            action.setPoint(coin.SbVec2s(int(pos[0]), int(pos[1])))
            action.apply(root)
            found = action.getPickedPoint()
            return V(*found.getPoint().getValue()) if found is not None else None
        finally:
            root.removeAllChildren()
            root.unref()

    def _mouse(self, info):
        try:
            if self.node is None or info.get("Button") != "BUTTON1":
                return
            pos = tuple(info["Position"])
            if info["State"] == "DOWN":
                self.down = pos
                return
            down, self.down = self.down, None
            if down is None or max(abs(a - b) for a, b in zip(down, pos)) > 4:
                return              # a drag
            point = self.hit(pos)
            if point is not None:
                self.picked(point)
        except Exception as _fw_err:
            _fw_log("trimsurface.dropped_click", _fw_err)

    def close(self):
        self.clear()
        try:
            self.view.removeEventCallback("SoMouseButtonEvent", self.call)
        except Exception as _fw_err:
            _fw_log("trimsurface.dropped_close", _fw_err)


SHOW = ("Show included surfaces", "Show excluded surfaces", "Show both included and\nexcluded surfaces")


class Panel:
    """Trim Type, Selections (tool, pieces, keep/remove), Preview Options and Surface Split Options as in SolidWorks."""

    def __init__(self, obj, new=False):
        _open["panel"] = self
        self.obj = obj
        self.new = new
        self.busy = False
        self.shown = {}
        first = QtWidgets.QWidget()
        first.setWindowTitle("Trim Type")
        first.setProperty("swstyle_pm_title", TITLE)
        first.setProperty("swstyle_pm_icon", ICON)
        lay = QtWidgets.QVBoxLayout(first)
        self.standard = QtWidgets.QRadioButton("Standard")
        self.mutual = QtWidgets.QRadioButton("Mutual")
        self.standard.setChecked(obj.TrimType == "Standard")
        self.mutual.setChecked(obj.TrimType == "Mutual")
        self.standard.toggled.connect(self._type)
        lay.addWidget(self.standard)
        lay.addWidget(self.mutual)

        second = QtWidgets.QWidget()
        second.setWindowTitle("Selections")
        lay = QtWidgets.QVBoxLayout(second)
        self.tool_label = QtWidgets.QLabel("Trimming Tool")
        self.tool = QtWidgets.QListWidget()
        self.tool.setObjectName("SWStyle_TrimTool")
        self.tool.setMaximumHeight(36)
        self.tool.setToolTip("A surface, a plane, a sketch or a curve")
        self.surfaces_label = QtWidgets.QLabel("Trimming Surfaces")
        self.surfaces = QtWidgets.QListWidget()
        self.surfaces.setObjectName("SWStyle_TrimSurfaces")
        self.surfaces.setMaximumHeight(64)
        self.keep = QtWidgets.QRadioButton("Keep selections")
        self.remove = QtWidgets.QRadioButton("Remove selections")
        self.keep.setChecked(obj.Selections == "Keep selections")
        self.remove.setChecked(obj.Selections != "Keep selections")
        self.keep.toggled.connect(self._keep)
        self.pieces_label = QtWidgets.QLabel("Pieces to Keep")
        self.pieces = QtWidgets.QListWidget()
        self.pieces.setObjectName("SWStyle_TrimPieces")
        self.pieces.setMaximumHeight(64)
        self.note = QtWidgets.QLabel("")
        self.note.setWordWrap(True)
        _split_props(obj)
        self.solid = QtWidgets.QCheckBox("Create solid")
        self.solid.setObjectName("SWStyle_TrimCreateSolid")
        self.solid.setToolTip("Makes a solid of the trimmed surfaces when they close a volume")
        self.solid.setChecked(bool(obj.CreateSolid))
        self.solid.toggled.connect(self._solid)
        for w in (self.tool_label, self.tool, self.surfaces_label, self.surfaces, self.keep, self.remove,
                  self.pieces_label, self.pieces, self.solid, self.note):
            lay.addWidget(w)
        for box in (self.tool, self.surfaces, self.pieces):
            box.installEventFilter(self._focus(box))
        preview = QtWidgets.QWidget()
        preview.setWindowTitle("Preview Options")
        lay2 = QtWidgets.QVBoxLayout(preview)
        self._showing = QtWidgets.QButtonGroup(preview)
        self.showing = []
        for i, text in enumerate(SHOW):
            button = QtWidgets.QRadioButton(text)
            button.setObjectName("SWStyle_TrimShow%s" % ("Included", "Excluded", "Both")[i])
            button.setChecked(i == 2)
            self._showing.addButton(button, i)
            self.showing.append(button)
            lay2.addWidget(button)
        self._showing.buttonClicked.connect(self._preview)
        self.dropped = None
        self.was_shown = bool(obj.ViewObject.Visibility) if obj.ViewObject is not None else True
        third = QtWidgets.QWidget()
        third.setWindowTitle("Surface Split Options")
        lay3 = QtWidgets.QVBoxLayout(third)
        self.split_all = QtWidgets.QCheckBox("Split all")
        self.split_all.setObjectName("SWStyle_TrimSplitAll")
        self.split_all.setChecked(bool(obj.SplitAll))
        self.natural = QtWidgets.QRadioButton("Natural")
        self.natural.setObjectName("SWStyle_TrimNatural")
        self.linear = QtWidgets.QRadioButton("Linear")
        self.linear.setObjectName("SWStyle_TrimLinear")
        self._how = QtWidgets.QButtonGroup(third)
        self._how.addButton(self.natural)
        self._how.addButton(self.linear)
        (self.linear if obj.SplitHow == "Linear" else self.natural).setChecked(True)
        for w in (self.split_all, self.natural, self.linear):
            lay3.addWidget(w)
        self.split_all.toggled.connect(self._split)
        self.natural.toggled.connect(self._split)
        self.form = [first, second, preview, third]
        self.active = self.tool if obj.TrimType == "Standard" and obj.TrimmingTool is None else (
            self.surfaces if obj.TrimType == "Mutual" and len(obj.Surfaces) < 2 else self.pieces)
        self._see_through()
        self._show()
        Gui.Selection.clearSelection()
        Gui.Selection.addObserver(self)

    def _focus(self, box):
        panel = self

        class Filter(QtCore.QObject):
            def eventFilter(self, watched, event):
                if not isinstance(event, QtCore.QEvent):
                    return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
                if event.type() == QtCore.QEvent.FocusIn:
                    panel.active = box
                    panel._show()
                return False
        self._filters = getattr(self, "_filters", []) + [Filter()]
        return self._filters[-1]

    # what the page shows
    def _see_through(self):
        """While the page is open the surfaces show see-through, so removed pieces can be clicked."""
        for obj in list(self.obj.Surfaces or []) + ([self.obj.TrimmingTool] if self.obj.TrimmingTool else []):
            if obj.Name in self.shown or obj.ViewObject is None:
                continue
            vobj = obj.ViewObject
            self.shown[obj.Name] = (vobj.Visibility, getattr(vobj, "Transparency", 0))
            vobj.Visibility = True
            if hasattr(vobj, "Transparency"):
                vobj.Transparency = 75
            _pickable(obj, True)

    def _mode(self):
        """0: the pieces kept, 1: the pieces left out, 2: both (the surfaces see-through behind the pieces kept)"""
        return max(0, self._showing.checkedId())

    def _preview(self, *args):
        """Preview Options: what the view shows of the surfaces while the page is open."""
        obj, mode = self.obj, self._mode()
        if self.dropped is not None:
            self.dropped.clear()
        for s in obj.Surfaces or []:
            if s.ViewObject is not None and s.Name in self.shown:
                s.ViewObject.Visibility = mode == 2 or not obj.Pieces
        if obj.ViewObject is not None:
            obj.ViewObject.Visibility = mode != 1
        if mode != 1 or not obj.Pieces:
            return
        try:
            with ownframe.reading(obj):
                left = choose([ownframe.shape(s) for s in obj.Surfaces], _cutters(obj), list(obj.Pieces),
                              obj.Selections == "Keep selections")[1]
            if self.dropped is None:
                self.dropped = _Dropped(Gui.ActiveDocument.ActiveView, self._left_out)
            colour = getattr(obj.ViewObject, "ShapeColor", (0.8, 0.8, 0.8))[:3]
            self.dropped.draw(left, ownframe.own(obj), colour)
        except Exception as _fw_err:
            _fw_log("trimsurface.preview", _fw_err)

    def _left_out(self, point):
        """A click on a piece left out: as a click on the surface there."""
        from . import safe_later as _sl; _sl.later(0, lambda: self._click(point), self, "pieces")

    def _click(self, point):
        if self.busy:
            return
        self.busy = True
        try:
            Gui.Selection.clearSelection()
            self._begin()
            _own_points(self.obj)
            with ownframe.reading(self.obj):
                self._toggle(ownframe.from_document(self.obj, point))
            self._recompute()
        finally:
            self.busy = False

    def _restore(self, hide):
        doc = self.obj.Document
        if self.dropped is not None:
            self.dropped.close()
            self.dropped = None
        if self.obj.ViewObject is not None:
            self.obj.ViewObject.Visibility = self.was_shown
        for name, (visible, transparency) in self.shown.items():
            obj = doc.getObject(name)
            if obj is None or obj.ViewObject is None:
                continue
            if hasattr(obj.ViewObject, "Transparency"):
                obj.ViewObject.Transparency = transparency
            obj.ViewObject.Visibility = False if hide else visible
            _pickable(obj, False)
        self.shown = {}

    def _show(self):
        obj = self.obj
        standard = obj.TrimType == "Standard"
        self.tool_label.setVisible(standard)
        self.tool.setVisible(standard)
        self.surfaces_label.setVisible(not standard)
        self.surfaces.setVisible(not standard)
        self.pieces_label.setText("Pieces to Keep" if obj.Selections == "Keep selections" else "Pieces to Remove")
        self.tool.clear()
        if obj.TrimmingTool is not None:
            self.tool.addItem(obj.TrimmingTool.Label)
        self.surfaces.clear()
        for s in obj.Surfaces or []:
            self.surfaces.addItem(s.Label)
        self.pieces.clear()
        for i, p in enumerate(obj.Pieces):
            self.pieces.addItem("Piece %d  (%.1f, %.1f, %.1f)" % (i + 1, p.x, p.y, p.z))
        for box in (self.tool, self.surfaces, self.pieces):
            pmboxes.mark(box, box is self.active)
        if standard and obj.TrimmingTool is None:
            text = "Pick the trimming tool: a surface, a plane, a sketch or a curve."
        elif standard and not obj.Surfaces:
            text = "Click the pieces of the surfaces to %s." % (
                "keep" if obj.Selections == "Keep selections" else "remove")
        elif not standard and len(obj.Surfaces) < 2:
            text = "Pick the surfaces that trim each other; then click the pieces."
        elif not obj.Pieces:
            text = "Click the pieces to %s (%d pieces)." % (
                "keep" if obj.Selections == "Keep selections" else "remove", obj.PieceCount)
        else:
            text = "%d pieces." % obj.PieceCount
        if "Invalid" in obj.State:
            text = obj.getStatusString()
        self.note.setText(text)
        # Create solid is there when it does something (or is on and has to be taken off)
        from . import boundarysurface
        self.solid.setVisible(not standard and (bool(obj.CreateSolid) or (bool(obj.Pieces) and boundarysurface.closes(obj.Shape))))

    def _recompute(self):
        self.obj.Document.recompute()
        self._see_through()
        self._show()
        self._preview()

    def _begin(self):
        """An edit opened from the tree gets its Undo step at its first change (FreeCAD 1.1 keeps
        an empty step for a transaction opened and aborted with no change)."""
        doc = self.obj.Document
        if not doc.HasPendingTransaction:
            # the step starts from the view as it was before the page: Cancel and Undo go back to that, and not
            # to the see-through surfaces of the page
            self._restore(hide=False)
            doc.openTransaction(TITLE)
            self._see_through()

    def _type(self, *args):
        self._begin()
        self.obj.TrimType = "Standard" if self.standard.isChecked() else "Mutual"
        if self.obj.TrimType == "Mutual" and self.obj.TrimmingTool is not None:
            # SolidWorks' Mutual has no separate tool: the tool becomes one of the surfaces
            tool = self.obj.TrimmingTool
            self.obj.TrimmingTool = None
            if _is_surface(tool) and tool.TypeId != "App::Plane" and tool not in self.obj.Surfaces:
                self.obj.Surfaces = list(self.obj.Surfaces) + [tool]
        self.active = (self.surfaces if len(self.obj.Surfaces) < 2 else self.pieces) if \
            self.obj.TrimType == "Mutual" else (self.tool if self.obj.TrimmingTool is None else self.pieces)
        self._recompute()

    def _split(self, *args):
        self._begin()
        self.obj.SplitAll = self.split_all.isChecked()
        self.obj.SplitHow = "Linear" if self.linear.isChecked() else "Natural"
        self._recompute()

    def _solid(self, *args):
        self._begin()
        self.obj.CreateSolid = self.solid.isChecked()
        self._recompute()

    def _keep(self, *args):
        self._begin()
        self.obj.Selections = "Keep selections" if self.keep.isChecked() else "Remove selections"
        self._recompute()

    # picks
    def addSelection(self, doc, name, sub, point):
        if doc != self.obj.Document.Name:
            return
        from . import safe_later as _sl; _sl.later(0, lambda: self._picked(name, sub, point), self, "pieces")

    def _holder(self, name, sub):
        doc = self.obj.Document
        holder = doc.getObject(name)
        for part in sub.split(".")[:-1]:
            found = doc.getObject(part)
            if found is not None:
                holder = found
        return holder

    def _picked(self, name, sub, point):
        if self.busy:
            return
        self.busy = True
        try:
            Gui.Selection.clearSelection()
            obj = self.obj
            holder = self._holder(name, sub)
            if holder is None:
                return
            element = sub.split(".")[-1]
            point = V(*point)
            standard = obj.TrimType == "Standard"
            surfaces = list(obj.Surfaces or [])
            if element.startswith("Face"):
                point = _on_face(holder, element, point)
            if element.startswith("Face") and holder is not obj and holder not in surfaces and not _is_tool(holder):
                holder, point = self._surface_at(point) or (holder, point)
            self._begin()
            if standard and (self.active is self.tool or obj.TrimmingTool is None):
                # Standard: the first pick is the trimming tool
                if holder is obj or holder in surfaces or not _is_tool(holder):
                    return
                obj.TrimmingTool = holder
                self.active = self.pieces
            elif standard and holder is obj.TrimmingTool:
                return
            elif not element.startswith("Face"):
                return
            elif holder is not obj and holder not in surfaces:
                if not _is_surface(holder):
                    return
                obj.Surfaces = surfaces + [holder]
                if standard:
                    # SolidWorks: a click on a piece of a surface picks the surface and that piece
                    _own_points(obj)
                    obj.Pieces = list(obj.Pieces) + [ownframe.from_document(obj, point)]
                    _mark_side(obj)
                    self.active = self.pieces
            else:
                _own_points(obj)
                with ownframe.reading(obj):
                    self._toggle(ownframe.from_document(obj, point))
            self._recompute()
        finally:
            self.busy = False

    def _surface_at(self, point):
        """(surface, point on it) when a surface lies where a solid's face was clicked (a cap on the part): the view
        reports the solid there, and SolidWorks takes the surface. None when no surface is there."""
        obj = self.obj
        others = list(obj.Surfaces or [])
        others += [o for o in obj.Document.Objects if o not in others and o is not obj]
        for s in [obj] + others:
            try:
                view = s.ViewObject
                if s is not obj and (view is None or not view.Visibility or not _is_surface(s)):
                    continue
                shape = Part.getShape(s)
                if shape.isNull() or shape.Solids:
                    continue
                if s is not obj:
                    with ownframe.reading(obj):
                        shape = ownframe.shape(s)
                    at = ownframe.from_document(obj, point)
                    to_document = ownframe.own(obj)
                else:
                    holder = ownframe.holder(obj)
                    at, to_document = holder.inverse().multVec(point), holder
                if not shape.BoundBox.isValid() or (shape.BoundBox.Center - at).Length > shape.BoundBox.DiagonalLength:
                    continue
                far, near, _info = Part.Vertex(at).distToShape(Part.makeCompound(shape.Faces))
                if far < 0.05:          # the click lies on the drawn mesh, a little off a curved face
                    return s, to_document.multVec(near[0][1])
            except Exception as _fw_err:
                _fw_log("trimsurface.surface_at", _fw_err)
        return None

    def _toggle(self, point):
        """Adds the piece under point (in the trim's own coordinates), or takes it off when it is picked
        already. In Standard, a surface with no piece left picked is dropped."""
        obj = self.obj
        points = list(obj.Pieces)
        pieces = split([ownframe.shape(s) for s in obj.Surfaces], _cutters(obj))
        mine = [p for p in pieces if _holds(p, point)]
        same = [q for q in points if mine and _holds(mine[0], q)]
        if same:
            points = [q for q in points if q not in same]
        else:
            points.append(point)
        obj.Pieces = points
        if obj.TrimType == "Standard":
            keep = [s for s in obj.Surfaces
                    if any(ownframe.shape(s).distToShape(Part.Vertex(q))[0] < PICK_TOL for q in points)]
            if keep and len(keep) != len(obj.Surfaces):
                _set_surfaces(obj, keep)
            elif not keep:
                obj.Surfaces = keep
        _mark_side(obj)

    # buttons
    def getStandardButtons(self):
        return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel

    def _close(self):
        _open["panel"] = None
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("trimsurface.py:651", _fw_err)
        Gui.ActiveDocument.resetEdit()
        Gui.Control.closeDialog()

    def accept(self):
        obj = self.obj
        obj.Document.recompute()
        if obj.Shape.isNull() or not obj.Shape.Faces or not obj.Pieces or "Invalid" in obj.State:
            self.note.setText(obj.getStatusString() if "Invalid" in obj.State else
                              "Pick the tool, the surfaces and the pieces to keep or remove.")
            return False
        self._restore(hide=True)
        if obj.Document.HasPendingTransaction:
            obj.Document.commitTransaction()
        self._close()
        return True

    def reject(self):
        doc = self.obj.Document
        self._restore(hide=False)
        _open["panel"] = None
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("trimsurface.py:675", _fw_err)
        if doc.HasPendingTransaction:
            doc.abortTransaction()
        doc.recompute()
        Gui.ActiveDocument.resetEdit()
        Gui.Control.closeDialog()
        return True


# --------------------------------------------------------------------------- making
def _is_surface(obj):
    try:
        shape = Part.getShape(obj)
    except Exception as _fw_err:
        _fw_log("trimsurface.py:690", _fw_err)
        return False
    return not shape.isNull() and shape.Faces and not shape.Solids


def _is_curve(obj):
    """A curve feature (Projected Curve, Composite Curve, Helix, 3D sketch ...), not a reference axis."""
    if obj.TypeId in ("PartDesign::Line", "App::Line", "Part::DatumLine", "PartDesign::CoordinateSystem"):
        return False
    try:
        shape = Part.getShape(obj)
    except Exception as _fw_err:
        _fw_log("trimsurface.is_curve", _fw_err)
        return False
    return not shape.isNull() and bool(shape.Edges) and not shape.Faces


def _is_tool(obj):
    return obj.TypeId in ("App::Plane", "PartDesign::Plane", "Sketcher::SketchObject") or _is_surface(obj) \
        or _is_curve(obj)


def make(doc=None, tool=None, surfaces=(), pieces=(), mutual=False, keep=True, edit=True):
    doc = doc or App.ActiveDocument
    if doc is None:
        return None
    doc.openTransaction(TITLE)
    obj = doc.addObject("Part::FeaturePython", "TrimSurface")
    TrimSurface(obj)
    if App.GuiUp and obj.ViewObject is not None:
        View(obj.ViewObject)
    obj.Label = naming.next_label(doc, "Surface-Trim") if hasattr(naming, "next_label") else "Surface-Trim1"
    obj.TrimType = "Mutual" if mutual else "Standard"
    obj.Selections = "Keep selections" if keep else "Remove selections"
    if tool is not None:
        obj.TrimmingTool = tool
    if surfaces:
        obj.Surfaces = list(surfaces)
    if pieces:
        obj.Pieces = list(pieces)
        _own_points(obj)
        _mark_side(obj)
    doc.recompute()
    if edit and App.GuiUp:
        Gui.Selection.clearSelection()
        Gui.ActiveDocument.setEdit(obj.Name)
    else:
        for o in list(obj.Surfaces) + ([obj.TrimmingTool] if obj.TrimmingTool else []):
            if o.ViewObject is not None and o.TypeId != "App::Plane":
                o.ViewObject.Visibility = False
        doc.commitTransaction()
    return obj


def _preselected():
    tool, surfaces = None, []
    for sel in Gui.Selection.getSelectionEx("", 0):
        obj = sel.Object
        doc = obj.Document
        for sub in sel.SubElementNames or [""]:
            holder = obj
            for part in sub.split(".")[:-1]:
                found = doc.getObject(part)
                if found is not None:
                    holder = found
            if tool is None and _is_tool(holder):
                tool = holder
            elif _is_surface(holder) and holder not in surfaces and holder is not tool:
                surfaces.append(holder)
    return tool, surfaces


class Command:
    def GetResources(self):
        return {"MenuText": TITLE, "ToolTip": "Trims surfaces with a surface, plane or sketch, or with each other; "
                "keeps or removes the pieces you click.", "Pixmap": "Part_BooleanFragments"}

    def IsActive(self):
        return App.ActiveDocument is not None and not Gui.Control.activeDialog()

    def Activated(self):
        tool, surfaces = _preselected()
        make(tool=tool, surfaces=surfaces)


def register():
    try:
        if COMMAND not in Gui.listCommands():
            Gui.addCommand(COMMAND, Command())
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Trim Surface command not added (%s)\n" % error)
