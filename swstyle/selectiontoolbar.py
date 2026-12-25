# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' selection toolbar on the Fillet and Chamfer pages ("Show selection toolbar").

After an edge is picked a small strip of buttons floats next to it. Each button stands for a
set of edges found from that edge (the loops on its two faces, the edges of the feature that
made it, all convex or all concave edges of the body). Hovering a button draws its edges in
magenta and the tooltip says how many ("All concave, 17 Edges"); a click adds them to the
Items box. The red cross closes the strip; the next edge pick brings it back.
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
from PySide import QtCore, QtGui, QtWidgets

from .widgets import alive

Qt = QtCore.Qt
HINT_MAGENTA = (0.9, 0.1, 0.9)
_EPS = 1e-6


# --------------------------------------------------------------------------- edge sets
def _edge_lookup(shape):
    """Build once for this pick. A hash identifies candidates, not identity."""
    if hasattr(shape, "findSubShape"):
        def native(edge):
            kind, index = shape.findSubShape(edge)
            return index - 1 if kind == "Edge" and index > 0 else None
        return native
    edges = shape.Edges
    buckets = {}
    for index, edge in enumerate(edges):
        buckets.setdefault(edge.hashCode(), []).append((index, edge))

    def find(edge):
        for index, candidate in buckets.get(edge.hashCode(), ()):
            if candidate.isSame(edge):
                return index
        return None
    return find


def _names(lookup, edges, hints=None):
    names = {}
    for edge in edges:
        index = lookup(edge)
        if index is not None:
            name = "Edge%d" % (index + 1)
            names[name] = None
            if hints is not None:
                hints[name] = edge
    return list(names)


def _faces_of(shape, edge):
    try:
        return list(shape.ancestorsOfType(edge, __import__("Part").Face))
    except Exception:
        return []


def _loop(face, edge):
    for wire in face.Wires:
        if any(e.isSame(edge) for e in wire.Edges):
            return [e for e in wire.Edges if not e.isSeam(face)]
    return []


def _outside(face, point, limit, cache):
    """Classify the offset sample without solving distance to every hole rim.

    On a plane the closest point is either the projection or on a trim edge.
    Test the full face when the plane check is uncertain. Cache the trim
    bounds only within this toolbar request.
    """
    import Part
    try:
        plane = face.Surface
        if cache is not None and isinstance(plane, Part.Plane):
            u, v = plane.parameter(point)
            if (face.valueAt(u, v) - point).Length < min(1e-7, limit * 0.01):
                if face.isPartOfDomain(u, v):
                    return False
                key = face.hashCode()
                record = cache.get(key)
                if record is None or not record[0].isSame(face):
                    trims = [(e.BoundBox, e) for e in face.Edges]
                    if not trims or not all(box.isValid() for box, _ in trims):
                        raise ValueError("Missing trim bounds")
                    record = cache[key] = (face, trims)
                near = App.BoundBox(point, point)
                near.enlarge(limit + 1e-6)
                vertex = Part.Vertex(point)
                for box, edge in record[1]:
                    if near.intersect(box) and edge.distToShape(vertex)[0] <= limit:
                        return False
                return True
    except Exception as error:
        _fw_log("selectiontoolbar.py:plane distance", error)
    return face.distToShape(Part.Vertex(point))[0] > limit


def _edge_faces(shape):
    """Map edges to faces once, in shape order, for a full classification."""
    index = {}
    for face in shape.Faces:
        for edge in face.Edges:
            index.setdefault(edge.hashCode(), []).append((edge, face))

    def oriented(edge):
        pair = [(candidate, f) for candidate, f in index.get(edge.hashCode(), ())
                if candidate.isSame(edge)]
        if (len(pair) == 2 and not pair[0][1].isSame(pair[1][1])
                and {pair[0][0].Orientation, pair[1][0].Orientation} == {"Forward", "Reversed"}):
            return pair
        return None

    def adjacent(edge):
        faces = [f for candidate, f in index.get(edge.hashCode(), ())
                 if candidate.isSame(edge)]
        if len(faces) != 2 or faces[0].isSame(faces[1]):
            # Let the kernel resolve seams and non-manifold topology.
            return _faces_of(shape, edge)
        return faces
    adjacent.oriented = oriented
    adjacent.planes = {}
    return adjacent


def convexity(shape, edge, cache=None, adjacent=None):
    """'convex', 'concave' or None (tangent, seam or open edge)."""
    import Part
    oriented = getattr(adjacent, "oriented", None)
    pair = oriented(edge) if oriented is not None else None
    if pair:
        edge = pair[0][0]
        faces = (pair[0][1], pair[1][1])
    else:
        faces = adjacent(edge) if adjacent is not None else _faces_of(shape, edge)
    if len(faces) != 2 or faces[0].isSame(faces[1]):
        return None
    try:
        t = (edge.FirstParameter + edge.LastParameter) / 2.0
        p = None
        tangent = edge.tangentAt(t)
        normals = []
        for f in faces:
            if pair:
                # The adjacency index holds each face for this pass.
                key = id(f)
                if key not in adjacent.planes:
                    adjacent.planes[key] = f.normalAt(0, 0) if isinstance(f.Surface, Part.Plane) else None
                if adjacent.planes[key] is not None:
                    normals.append(adjacent.planes[key])
                    continue
            if p is None:
                p = edge.valueAt(t)
            u, v = f.Surface.parameter(p)
            normals.append(f.normalAt(u, v))
        n1, n2 = normals
        if n1.cross(n2).Length < 1e-3:
            return None                     # tangent faces: neither
        inward = n1.cross(tangent)
        if pair:
            # The face traversal keeps its interior on the left. tangentAt
            # follows increasing curve parameters, even on a reversed edge.
            flip = edge.Orientation == "Reversed"
        else:
            size = max(edge.Length, 1.0) * 1e-3
            inward.normalize()
            flip = _outside(faces[0], p + inward * size, size * 0.5, cache)
        if flip:
            inward = inward * -1.0
        return "concave" if n2.dot(inward) > 0 else "convex"
    except Exception:
        return None


class _ShapeSet:
    """Order is kept by the caller. Hash collisions still require isSame."""
    def __init__(self, shapes=()):
        self.buckets = {}
        for item in shapes:
            self.add(item)

    def __contains__(self, item):
        return any(item.isSame(x) for x in self.buckets.get(item.hashCode(), ()))

    def add(self, item):
        if item in self:
            return False
        self.buckets.setdefault(item.hashCode(), []).append(item)
        return True


def _exact_boxes_on():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("FilletPreviewLean", True)
    except Exception:
        return True


def _near_faces(faces):
    # A trimmed surface midpoint can lie in a hole. Still run the exact
    # distance check on every face whose bounds could contain the point.
    out = []
    exact = _exact_boxes_on()
    for face in faces:
        try:
            box = None
            if exact:
                # a shown face's BoundBox comes from its 3D mesh and falls short of a curved
                # face (0.002-0.004 mm on a 12 mm hole wall): "Connected to feature" then left
                # out every hole wall of a plate (FilletPreviewLean)
                try:
                    box = face.optimalBoundingBox(False, False)
                except Exception:
                    box = None
            if box is None or not box.isValid():
                box = face.BoundBox
            if not box.isValid():
                raise ValueError()
            box.enlarge(1e-5)
        except Exception:
            box = None
        out.append((box, face))
    return out


def _same_group(record, shape, current, previous):
    base, result, prior, _, _ = record
    try:
        if not base.isEqual(shape) or not result.isEqual(current):
            return False
        if previous is None or prior is None:
            return previous is prior
        return prior.isEqual(previous)
    except Exception as error:
        _fw_log("selectiontoolbar.py:feature validation", error)
        return False


def _feature_edges(panel, edge, strip=None):
    """Edges of the faces that the feature which made one of this edge's faces added."""
    from . import filletpm
    shape = panel.base.Shape
    faces = _faces_of(shape, edge)
    if not faces:
        return []
    feature = panel.base
    while feature is not None:
        before = getattr(feature, "BaseFeature", None)
        try:
            current = feature.Shape
            previous = before.Shape if before is not None else None
            # Keep just the last successful group, scoped to this strip.
            # Still walk the history in order and check the new pick on
            # both adjacent faces. A topology or placement edit to either
            # side of this operation invalidates its contribution.
            record = getattr(strip, "_feature_group", None)
            if record is not None and _same_group(record, shape, current, previous):
                _, _, _, bounds, group = record
                if any(_on_any(f, bounds) for f in faces):
                    return list(group)
                feature = before
                continue
            made = filletpm.new_faces(previous, current) if before is not None else list(current.Faces)
        except Exception:
            made = []
        bounded = _near_faces(made)
        if made and any(_on_any(f, bounded) for f in faces):
            found = [f for f in shape.Faces if _on_any(f, bounded)]
            edges = []
            seen = _ShapeSet()
            for f in found:
                for e in f.Edges:
                    if seen.add(e):
                        edges.append(e)
            if strip is not None and edges:
                strip._feature_group = (shape, current, previous, bounded, tuple(edges))
            return edges
        feature = before
    return []


def _on_any(face, faces):
    try:
        u0, u1, v0, v1 = face.ParameterRange
        p = face.valueAt((u0 + u1) / 2.0, (v0 + v1) / 2.0)
        import Part
        vertex = Part.Vertex(p)
        return any(f.distToShape(vertex)[0] < 1e-5 for box, f in faces
                   if box is None or box.isInside(p))
    except Exception:
        return False


def _edge_classes(shape, strip):
    """Convexity belongs to the base, not the individual edge being picked.

    Keep one classification for the life of this panel. isEqual includes
    location and orientation. A new topology invalidates the result even
    if all edge counts and names remain the same.
    """
    record = getattr(strip, "_classes", None)
    if record is not None:
        try:
            if record[0].isEqual(shape):
                return record[1]
        except Exception as error:
            _fw_log("selectiontoolbar.py:edge classes", error)
        strip._classes = None
    convex, concave = [], []
    trim_cache = {}
    edges = shape.Edges
    adjacent = None
    if len(edges) >= 100:
        try:
            adjacent = _edge_faces(shape)
        except Exception as error:
            _fw_log("selectiontoolbar.py:adjacent faces", error)
    for e in edges:
        kind = convexity(shape, e, trim_cache, adjacent)
        if kind == "convex":
            convex.append(e)
        elif kind == "concave":
            concave.append(e)
    groups = (convex, concave)
    if strip is not None:
        strip._classes = (shape, groups)
    return groups


def _feature_names(panel, shape, sub, strip):
    # Use the same feature ownership as the tree. A wall's face perimeter
    # can also contain rims from later pockets and a cylindrical seam.
    base = panel.base
    if not hasattr(base, "getElementHistory"):
        return None
    try:
        from . import contextbar, filletpm
        owner = contextbar.history_owner(base, sub)
        if owner is None or not hasattr(owner, "AddSubShape"):
            return None
        cached = getattr(strip, "_feature_names", None)
        if cached is not None and cached[0] is base and cached[1].isEqual(shape):
            groups = cached[2]
        else:
            groups = {}
            if strip is not None:
                strip._feature_names = (base, shape, groups)
        key = owner.Name
        if key not in groups:
            names = filletpm._owned_edges(base, shape, owner)
            if names is None:
                return None
            groups[key] = tuple(names)
        return list(groups[key])
    except Exception as error:
        _fw_log("selectiontoolbar.py:history group", error)
        return None


def edge_sets(panel, sub, strip=None):
    """[(kind, tooltip stem, [edge names])] for the edge picked as sub (names on panel.base)."""
    shape = panel.base.Shape
    try:
        edge = shape.getElement(sub)
    except Exception:
        return []
    sets = []
    faces = _faces_of(shape, edge)
    for i, face in enumerate(faces[:2]):
        loop = _loop(face, edge)
        if len(loop) > 1:
            sets.append(("start" if i == 0 else "end",
                         "Connected to %s loop" % ("start" if i == 0 else "end"), loop))
    owned = _feature_names(panel, shape, sub, strip)
    feature = _feature_edges(panel, edge, strip) if owned is None else owned
    if len(feature) > 1:
        sets.append(("feature", "Connected to feature", feature))
    convex, concave = _edge_classes(shape, strip)
    if convex:
        sets.append(("convex", "All convex", convex))
    if concave:
        sets.append(("concave", "All concave", concave))
    out = []
    lookup = _edge_lookup(shape)
    hints = {} if strip is not None else None
    if strip is not None:
        strip._hint_edges = (shape, hints)
    for kind, stem, edges in sets:
        names = owned if kind == "feature" and owned is not None else _names(lookup, edges, hints)
        if not names or names == [sub]:
            continue
        out.append((kind, stem, names))
    return out


def _side_edges(shape, face, wires):
    """Edges that leave face from a vertex of wires without lying on face."""
    seen = _ShapeSet(face.Edges)
    out = []
    for w in wires:
        for v in w.Vertexes:
            try:
                touching = shape.ancestorsOfType(v, __import__("Part").Edge)
            except Exception:
                touching = []
            for e in touching:
                if not seen.add(e):
                    continue
                out.append(e)
    return out


def _indexed_far_loops(shape, face, wires, rim):
    # Preserve wire order while looking up each side face only once.
    # Use the kernel's edge indices, including for coincident solids.
    order = [shape.findSubShape(e)[1] for e in rim]
    incident = {i: [] for i in order}
    side_edges = {}
    for number, side in enumerate(shape.Faces):
        if side.isSame(face):
            continue
        edges = [(shape.findSubShape(e)[1], e) for e in side.Edges]
        for i, _ in edges:
            if i in incident:
                incident[i].append(number)
                side_edges[number] = (side, edges)
    vertices = _ShapeSet(v for w in wires for v in w.Vertexes)
    excluded = {shape.findSubShape(e)[1] for e in face.Edges}
    seen = set()
    candidates = {}
    for i in order:
        for number in incident[i]:
            if number in seen:
                continue
            seen.add(number)
            side, edges = side_edges[number]
            for j, edge in edges:
                if j in candidates or edge.isSeam(side):
                    excluded.add(j)
                else:
                    candidates[j] = edge
    return [edge for j, edge in candidates.items()
            if j not in excluded and not any(v in vertices for v in edge.Vertexes)]


def _far_loops(shape, face, wires, rim=None):
    """The loops at the far ends of the side faces that stand on wires (the top or bottom
    edges of a boss or a cut made from those loops)."""
    if rim is not None and len(rim) >= 96 and shape.countElement("Face") <= 2 * len(rim):
        return _indexed_far_loops(shape, face, wires, rim)
    sides = []
    seen = _ShapeSet([face])
    for wire in wires:
        for edge in wire.Edges:
            for side in _faces_of(shape, edge):
                if seen.add(side):
                    sides.append(side)
    excluded = _ShapeSet(face.Edges)
    for edge in _side_edges(shape, face, wires):
        excluded.add(edge)
    # Exclude joins between distinct side faces and periodic seams.
    ordered = []
    visited = _ShapeSet()
    for side in sides:
        local = _ShapeSet()
        for edge in side.Edges:
            if edge.isSeam(side) or not local.add(edge):
                continue
            if visited.add(edge):
                ordered.append(edge)
            else:
                excluded.add(edge)
    out = [edge for edge in ordered if edge not in excluded]
    return out


def face_sets(panel, sub, strip=None):
    """The Chamfer selection accelerators for a picked face (SolidWorks 2024 SP2): only the
    outer edges, only the inner edges, the edges outside of the face, and the inner edges on
    extrusions (the far loops of the bosses and cuts that stand on the face's inner loops)."""
    shape = panel.base.Shape
    try:
        face = shape.getElement(sub)
    except Exception:
        return []
    outer = face.OuterWire
    inner = [w for w in face.Wires if not w.isSame(outer)]
    sets = [("outer", "Outer edges", [e for e in outer.Edges if not e.isSeam(face)])]
    if inner:
        rim = [e for w in inner for e in w.Edges if not e.isSeam(face)]
        sets.append(("inner", "Inner edges", rim))
    outside = [e for e in _side_edges(shape, face, [outer])
               if not any(e.isSeam(f) for f in _faces_of(shape, e))]
    sets.append(("outside", "Edges outside of face", outside))
    if inner:
        sets.append(("extrusion", "Inner edges on extrusions", _far_loops(shape, face, inner, rim)))
    out = []
    lookup = _edge_lookup(shape)
    hints = {} if strip is not None else None
    if strip is not None:
        strip._hint_edges = (shape, hints)
    for kind, stem, edges in sets:
        names = _names(lookup, edges, hints)
        if names:
            out.append((kind, stem, names))
    return out


# --------------------------------------------------------------------------- pictures
def _glyph(kind):
    """A small drawn picture per button (no SolidWorks artwork)."""
    from . import hidpi as _hidpi   # hidpi-1119: drawn at the screen's scale
    pm = _hidpi.canvas(20, 20)
    pm.fill(Qt.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    grey, blue = QtGui.QColor(110, 110, 110), QtGui.QColor(40, 110, 220)
    if kind == "close":
        p.setBrush(QtGui.QColor(200, 40, 40))
        p.setPen(Qt.NoPen)
        p.drawRoundedRect(3, 3, 14, 14, 2, 2)
        p.setPen(QtGui.QPen(Qt.white, 2))
        p.drawLine(7, 7, 13, 13)
        p.drawLine(13, 7, 7, 13)
    else:
        # a box drawn in grey, the edges the button adds in blue
        p.setPen(QtGui.QPen(grey, 1.2))
        box = [QtCore.QPointF(3, 7), QtCore.QPointF(13, 7), QtCore.QPointF(13, 17), QtCore.QPointF(3, 17)]
        top = [QtCore.QPointF(3, 7), QtCore.QPointF(7, 3), QtCore.QPointF(17, 3), QtCore.QPointF(13, 7)]
        side = [QtCore.QPointF(13, 7), QtCore.QPointF(17, 3), QtCore.QPointF(17, 13), QtCore.QPointF(13, 17)]
        for poly in (box, top, side):
            p.drawPolygon(QtGui.QPolygonF(poly))
        p.setPen(QtGui.QPen(blue, 2.2))
        if kind == "start":
            p.drawPolygon(QtGui.QPolygonF(top))
        elif kind == "end":
            p.drawPolygon(QtGui.QPolygonF(box))
        elif kind == "feature":
            for poly in (box, top, side):
                p.drawPolygon(QtGui.QPolygonF(poly))
        elif kind == "convex":
            p.drawLine(top[0], top[3])
            p.drawLine(top[3], side[1])
            p.drawLine(side[0], side[3])
        elif kind == "concave":
            p.drawLine(QtCore.QPointF(3, 17), QtCore.QPointF(8, 12))
            p.drawLine(QtCore.QPointF(8, 12), QtCore.QPointF(8, 4))
            p.drawLine(QtCore.QPointF(8, 12), QtCore.QPointF(17, 12))
        elif kind == "outer":
            p.drawPolygon(QtGui.QPolygonF(top))
        elif kind in ("inner", "extrusion"):
            hole = [QtCore.QPointF(7, 5), QtCore.QPointF(13, 5), QtCore.QPointF(11, 6.5), QtCore.QPointF(5.5, 6.5)]
            p.drawPolygon(QtGui.QPolygonF(hole))
            if kind == "extrusion":
                p.drawLine(QtCore.QPointF(5.5, 6.5), QtCore.QPointF(5.5, 12))
                p.drawLine(QtCore.QPointF(11, 6.5), QtCore.QPointF(11, 12))
        elif kind == "outside":
            p.drawLine(box[0], box[3])
            p.drawLine(box[1], box[2])
            p.drawLine(side[1], side[2])
    p.end()
    return QtGui.QIcon(pm)


# --------------------------------------------------------------------------- the strip
class _Button(QtWidgets.QToolButton):
    def __init__(self, strip, kind, tip, names):
        super().__init__(strip)
        self.strip, self.names = strip, names
        self.setAutoRaise(True)
        self.setIcon(_glyph(kind))
        self.setIconSize(QtCore.QSize(20, 20))
        self.setToolTip(tip)
        self.setObjectName("SWSelectionToolbar_" + kind)

    # An exception in a Qt event override can bring FreeCAD down: keep these quiet.
    def event(self, event):
        try:
            t = event.type()
            if t == QtCore.QEvent.Enter:
                self.strip.hint(self.names)
            elif t == QtCore.QEvent.Leave:
                self.strip.hint([])
        except Exception as _fw_err:
            _fw_log("selectiontoolbar.py:307", _fw_err)
        return super().event(event)


class Strip(QtWidgets.QFrame):
    def __init__(self, panel, view_widget):
        super().__init__(view_widget)
        self.panel = panel
        self.setObjectName("SWSelectionToolbar")
        self.setStyleSheet("QFrame#SWSelectionToolbar { background: rgba(245,245,245,230);"
                           " border: 1px solid #b8b8b8; border-radius: 2px; }"
                           "QToolTip { color: black; background: #ffffe1; }")
        self.row = QtWidgets.QHBoxLayout(self)
        self.row.setContentsMargins(2, 2, 2, 2)
        self.row.setSpacing(1)
        self.anchor = None
        self.hide()
        self.timer = QtCore.QTimer(self)
        self.timer.timeout.connect(self.place)
        self.timer.start(60)

    def show_for(self, sub):
        # When replacing buttons in a visible strip, Qt defers showing
        # the new children until after adjustSize(). The row then shrinks
        # to its margins. Lay it out hidden as on the first pick.
        self.hide()
        self.hint([])
        while self.row.count():
            w = self.row.takeAt(0).widget()
            if w is not None:
                w.deleteLater()
        replace_face = None
        try:
            if hasattr(self.panel, "selection_sets"):       # a page with its own sets (Delete Face: faces)
                sets = self.panel.selection_sets(sub)
                self.anchor = self.panel.base.Shape.getElement(sub).CenterOfMass
            elif sub.startswith("Face"):
                sets = face_sets(self.panel, sub, self)
                replace_face = sub
                face = self.panel.base.Shape.getElement(sub)
                self.anchor = face.CenterOfMass
            else:
                sets = edge_sets(self.panel, sub, self)
                edge = self.panel.base.Shape.getElement(sub)
                self.anchor = edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2.0)
        except Exception:
            sets, self.anchor = [], None
        if not sets:
            self.close_strip()
            return
        for kind, stem, names in sets:
            unit = getattr(self.panel, "set_unit", "Edges")
            if len(names) == 1 and unit in ("Edges", "Faces"):
                unit = unit[:-1]
            b = _Button(self, kind, "%s, %d %s" % (stem, len(names), unit), names)
            b.clicked.connect(lambda checked=False, n=names, face=replace_face: self.take(n, face))
            self.row.addWidget(b)
        close = QtWidgets.QToolButton(self)
        close.setAutoRaise(True)
        close.setObjectName("SWSelectionToolbar_close")
        close.setIcon(_glyph("close"))
        close.setIconSize(QtCore.QSize(20, 20))
        close.setToolTip("Close")
        close.clicked.connect(self.close_strip)
        self.row.addWidget(close)
        self.adjustSize()
        self.place()

    def hint(self, names):
        overlay = getattr(self.panel, "overlay", None)
        if overlay is None:
            return
        if not names:
            overlay.show_hint([])
            return
        # The toolbar already resolved these edges while naming its groups.
        # A recompute or placement change invalidates the entire lookup.
        try:
            shape = self.panel.base.Shape
            record = getattr(self, "_hint_edges", None)
            if record is None or not record[0].isEqual(shape):
                record = self._hint_edges = (shape, {})
            hints = record[1]
        except Exception as error:
            _fw_log("selectiontoolbar.py:hover shape", error)
            overlay.show_hint([])
            return
        edges = []
        for n in names:
            try:
                if n not in hints:
                    hints[n] = shape.getElement(n)
                edges.append(hints[n])
            except Exception as _fw_err:
                _fw_log("selectiontoolbar.py:376", _fw_err)
        overlay.show_hint(edges)

    def take(self, names, replace_face=None):
        self.hint([])
        panel = self.panel
        # A face expands to every rim. Replace that pick with just the
        # requested group while retaining unrelated picks and their order.
        if replace_face is not None and replace_face in panel.items:
            panel.items.remove(replace_face)
        if "" in panel.items:
            panel.items.remove("")
        present = set(panel.items)
        for n in names:
            if n not in present:
                panel.items.append(n)
                present.add(n)
        self.close_strip()
        panel.update()

    def close_strip(self):
        self.hint([])
        self._hint_edges = None
        self.anchor = None
        self.hide()

    def _position(self, x, y, viewport):
        # Keep the buttons reachable even if the centre of a large face
        # projects outside the view. Prefer the usual upper-left position.
        w, h = self.width(), self.height()
        max_x = max(0, viewport.width() - w)
        max_y = max(0, viewport.height() - h)
        left = max(0, min(x - w - 8, max_x))
        top = max(0, min(y - h - 6, max_y))
        host = getattr(self.panel, "panel", self.panel)
        boxes = [getattr(host, "callout", None)]
        boxes.extend(getattr(host, "callouts", ()))
        boxes.extend(getattr(host, "_fw_item_callouts", {}).values())
        blocked = [c.geometry().adjusted(-4, -4, 4, 4) for c in boxes
                   if c is not None and alive(c) and c.isVisible()]
        if -3 <= x <= viewport.width() + 3 and -3 <= y <= viewport.height() + 3:
            blocked.append(QtCore.QRect(x - 3, y - 3, 7, 7))
        # Leave the last pick's connector visible when the usual
        # upper-left placement would break the line at the viewport edge.
        for attr in ("_leader", "_second"):
            leader = getattr(boxes[0], attr, None)
            if leader is not None and alive(leader) and leader.isVisible():
                bounds = leader.geometry()
                if viewport.width() >= w + bounds.width() + 12:
                    blocked.append(bounds)
        secondary = getattr(boxes[0], "_second", None)
        if secondary is not None and alive(secondary) and secondary.isVisible():
            right = max(x + 20, secondary.geometry().right() + 5,
                        boxes[0]._leader.geometry().right() + 5)
            if right <= max_x:
                left = right
                top = max(0, min(y - h - 24, max_y))
        key = (left, top, w, h, viewport.width(), viewport.height(), blocked)
        if getattr(self, "_placement_key", None) == key:
            return self._placement_pos
        target = QtCore.QRect(left, top, w, h)
        if not any(target.intersects(b) for b in blocked):
            return left, top
        # Try each horizontal gap above or below the controls. Do not
        # move a focused number field when the selection changes.
        rows = [top, 0, max_y]
        for box in blocked:
            rows.extend((box.top() - h, box.bottom() + 1))
        best, distance = (left, top), float("inf")
        for row in dict.fromkeys(rows):
            if not 0 <= row <= max_y or (row - top)**2 >= distance:
                continue
            spans = sorted((b.left(), b.right() + 1) for b in blocked
                           if row <= b.bottom() and row + h > b.top())
            start = 0
            for end, after in spans + [(viewport.width(), viewport.width())]:
                if end - start >= w:
                    col = min(max(start, left), end - w)
                    score = (row - top)**2 + (col - left)**2
                    if score < distance:
                        best, distance = (col, row), score
                start = max(start, after)
        self._placement_key, self._placement_pos = key, best
        return best

    def place(self):
        if self.anchor is None or not alive(self):
            if alive(self):
                self.hide()
            return
        try:
            view = Gui.ActiveDocument.ActiveView
            from .filletpm import on_screen
            x, y = on_screen(view, self.panel.base, self.anchor)
        except Exception:
            self.hide()
            return
        parent = self.parentWidget()
        ratio = parent.devicePixelRatioF() if hasattr(parent, "devicePixelRatioF") else 1.0
        x, y = x / ratio, parent.height() - y / ratio
        self.move(*self._position(int(x), int(y), parent))
        if not self.isVisible():
            self.show()
            self.raise_()

    def remove(self):
        self._classes = None
        self._hint_edges = None
        self._feature_names = None
        self._feature_group = None
        self.timer.stop()
        self.hint([])
        self.hide()
        self.deleteLater()
