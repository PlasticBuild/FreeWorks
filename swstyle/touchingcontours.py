# SPDX-License-Identifier: LGPL-2.1-or-later
"""Contours of one sketch that touch or cross each other.

FreeCAD tells a hole from an outline by one corner of it: the one its first line starts from. When just that corner lies
on the outline (a slot open to the edge, a circle that touches the edge, a triangle that starts there), the hole is
filled, without a message, and drawn in another order the same sketch is right. SolidWorks asks for the contours of such a
sketch. The page opens Selected Contours for it already; a feature that came out wrong is marked here, also when a change
of size brings the contours together later.
"""
import FreeCAD as App
import Part

from . import contours, flipside

V = App.Vector
TEXT = ("Contours of its sketch touch or cross each other, so an area came out wrong. Pick the areas to use "
        "under Selected Contours of this feature, or move the contours apart.")
KINDS = ("PartDesign::Pad", "PartDesign::Pocket", "PartDesign::Revolution", "PartDesign::Groove")
MOST = 80           # outlines: with more of them only those that touch are looked at (FreeCAD's faces of hundreds take seconds)
_known = {}         # (document, sketch) -> what _looked found


def _meet(sketch, shape):
    """Whether more than two lines come together in a point, or lines touch or cross between their ends."""
    ends = {}
    for edge in shape.Edges:
        for v in (edge.Vertexes[0], edge.Vertexes[-1]):         # (a circle: twice its one corner)
            key = round(v.X, 5), round(v.Y, 5), round(v.Z, 5)
            ends[key] = ends.get(key, 0) + 1
    return any(n > 2 for n in ends.values()) or contours.crossing(getattr(sketch, flipside.PROP, None) or sketch)


def _inside(face):
    """A point inside the flat face, away from its edge."""
    p = face.CenterOfMass
    if face.isInside(p, 1e-6, False):
        return p
    points, threes = face.tessellate(max(1e-3, 0.02 * face.BoundBox.DiagonalLength))
    corner = max(threes, key=lambda t: (points[t[1]] - points[t[0]]).cross(points[t[2]] - points[t[0]]).Length)
    return (points[corner[0]] + points[corner[1]] + points[corner[2]]) * (1.0 / 3.0)


def _on_way(box, p, way):
    """Whether the line from p along way comes through the box (of an edge in the sketch's plane)."""
    near, far = 0.0, 1e12
    for at, go, low, high in ((p.x, way.x, box.XMin, box.XMax), (p.y, way.y, box.YMin, box.YMax)):      # (no way is square to an axis)
        one, two = sorted(((low - 1e-6 - at) / go, (high + 1e-6 - at) / go))
        near, far = max(near, one), min(far, two)
    return near <= far


def _within(point, edges, far):
    """Whether the point lies in the drawn area: a line from there to the outside crosses the outlines an odd number of
    times. edges: [(edge, its box)]. Two lines are asked, and a third when one of them ran through a corner."""
    votes = []
    for way in (V(0.8191, 0.5736, 0), V(-0.4384, 0.8988, 0), V(0.1219, -0.9925, 0)):
        if len(votes) == 2 and votes[0] == votes[1]:
            break
        ray = Part.makeLine(point, point + way * far)
        votes.append(sum(len(ray.section(e).Vertexes) for e, box in edges if _on_way(box, point, way)) % 2)
    return sum(votes) >= 2


def areas(sketch):
    """[face] the areas the sketch's outlines enclose, holes left out, in the sketch's own plane."""
    return _areas(contours._local(sketch).Edges)


def _areas(edges):
    room = Part.makeCompound(edges).BoundBox
    far, m = 4.0 * room.DiagonalLength + 1.0, max(room.DiagonalLength * 0.1, 1.0)
    sheet = Part.makePlane(room.XLength + 2 * m, room.YLength + 2 * m, V(room.XMin - m, room.YMin - m, 0))
    pieces, boxes = sheet.generalFuse(edges)[0].Faces, [(e, e.BoundBox) for e in edges]
    # (a corner that lies on a line but for its last digits leaves a sliver that has no inside)
    return [f for f in pieces if f.Area > 1e-8 * room.DiagonalLength ** 2 and _within(_inside(f), boxes, far)]


def _touching(wires):
    """(the wires that touch another one, or in which more than two lines meet, and those around them, the size of the
    largest that touches)."""
    boxes = [w.BoundBox for w in wires]
    for box in boxes:
        box.enlarge(1e-5)
    out = {i for i, w in enumerate(wires) if len(w.Vertexes) != len(w.Edges)}
    for i, a in enumerate(wires):
        for j in range(i):
            if not (i in out and j in out) and boxes[i].intersect(boxes[j]) and a.distToShape(wires[j])[0] < 1e-5:
                out |= {i, j}
    return ([w for i, w in enumerate(wires) if i in out or any(boxes[i].isInside(wires[j].BoundBox) for j in out)],
            max((boxes[i].DiagonalLength for i in out), default=0.0))


def _others(others, wires):
    """What the outlines that touch no other one add to the area, or take from it as holes."""
    rows, whole = [(w, w.BoundBox) for w in wires], 0.0
    far = 4.0 * Part.makeCompound(wires).BoundBox.DiagonalLength + 1.0
    for one in others:
        p = one.Vertexes[0].Point
        round_it = [(e, e.BoundBox) for w, box in rows if box.isInside(p) and not w.isSame(one) for e in w.Edges]
        whole += Part.Face(one).Area * (-1 if round_it and _within(p, round_it, far) else 1)
    return whole


def _made(wires):
    """The faces FreeCAD makes of the wires."""
    return Part.makeFace(wires, "Part::FaceMakerBullseye").Faces


def _nested(faces):
    """Whether one of the faces lies in another one."""
    for a in faces:
        box = a.BoundBox
        box.enlarge(1e-4)
        if any(a is not b and box.isInside(b.BoundBox) and a.isInside(_inside(b), 1e-6, False) for b in faces):
            return True
    return False


def _cross(edges):
    """Whether two lines run through each other: outlines that overlap. (Touching is with an end of one, or without an angle.)"""
    ends, boxes = [[v.Point for v in e.Vertexes] for e in edges], [e.BoundBox for e in edges]
    for i, a in enumerate(edges):
        for j in range(i):
            if not boxes[i].intersect(boxes[j]):
                continue
            b = edges[j]
            for p in [v.Point for v in a.section(b).Vertexes]:
                if min((p - q).Length for q in ends[i] + ends[j]) > 1e-4 and \
                        a.tangentAt(a.Curve.parameter(p)).cross(b.tangentAt(b.Curve.parameter(p))).Length > 1e-2:
                    return True
    return False


def _looked(sketch):
    """(its shape, whether its contours touch or cross, whether FreeCAD fills a hole of it or leaves out a part)."""
    shape = sketch.Shape
    key = sketch.Document.Name, sketch.Name
    known = _known.get(key)
    if known is not None and known[0].isPartner(shape):
        return known
    found = False
    meet = len(shape.Edges) > 1 and all(w.isClosed() for w in shape.Wires) and _meet(sketch, shape)
    if meet:
        flat = shape.copy()
        flat.transformShape(sketch.Placement.inverse().toMatrix())
        # what is drawn comes from the sketch's geometry: FreeCAD can leave a line out of the shape of a sketch that
        # crosses itself, and a boss can change the shape's lines in place. (The sketch of a flipped cut has the drawn
        # lines from outside, round them a square of many metres.)
        wires = (flat if getattr(sketch, flipside.PROP, None) else contours._local(sketch)).Wires
        drawn, size = _touching(wires)
        if drawn:
            others = [w for w in wires if not any(w.isSame(x) for x in drawn)] if len(wires) <= MOST else []
            drawn = Part.makeCompound(drawn)
            # as they lie in the part, not turned flat: which corner FreeCAD goes by hangs on their place, too. All of them:
            # beside contours that touch, FreeCAD can fill a hole that touches none
            faces = _made([w for w, f in zip(shape.Wires, flat.Wires) if others or drawn.distToShape(f.Vertexes[0])[0] < 1e-5])
            area, right = sum(f.Area for f in faces), sum(f.Area for f in _areas(drawn.Edges)) + (_others(others, wires) if others else 0.0)
            # outlines that only overlap, none inside another, are joined: that is what the picture shows, too
            found = (abs(area - right) > 1e-5 * min(max(area, right), size * size)
                     and (area < right or len(faces) == 1 or _nested(faces) or not _cross(drawn.Edges)))
    _known[key] = shape, meet, found
    return _known[key]


def look(obj):
    """Why the feature came out wrong, or None."""
    if obj.TypeId not in KINDS or not obj.Profile or any(obj.Profile[1] or ()):
        return None
    sketch = obj.Profile[0]
    if contours.is_helper(sketch):
        if sketch.Picks or getattr(sketch, "Thin", False):
            return None
        sketch = sketch.Sketch
    if sketch is None or sketch.TypeId != "Sketcher::SketchObject" or sketch.Shape.isNull():
        return None
    try:
        _shape, meet, found = _looked(sketch)
        return TEXT if found or meet and _amiss(obj) else None
    except Exception as err:            # (an outline FreeCAD cannot fill at all)
        App.Console.PrintLog("FreeWorks: touchingcontours: %s\n" % err)
        return None


def _amiss(obj):
    """Whether material is left where the feature cuts, or missing where it adds: a hole whose side lies on the outline
    makes a solid that goes through itself, and a cut with that can do nothing, or a part of its work."""
    from . import importcheck
    base, tool, made = obj.BaseFeature, importcheck._tool(obj), obj.Shape
    if tool is None or tool.isNull():
        return False
    cut, room = obj.TypeId in KINDS[1::2], tool.BoundBox
    if cut and base is None:
        return False
    size = abs(tool.Volume)
    away = base.Shape.Volume - made.Volume if cut else 0.0
    if cut and abs(away - size) <= 1e-6 * size:
        return False                    # all of it went
    spots = [v.Point + (one.CenterOfMass - v.Point) * 0.01 for one in tool.Solids for v in one.Vertexes[:60]]   # (outlines apart: several)
    spots += [V(room.XMin + room.XLength * (x + 0.4637) / 5, room.YMin + room.YLength * (y + 0.5291) / 5,
                room.ZMin + room.ZLength * (z + 0.4871) / 5) for x in range(5) for y in range(5) for z in range(5)]
    drawn, gone = _drawn(obj), False
    for p in spots:
        if tool.isInside(p, 1e-6, False):
            if cut:
                wrong = any(one.isInside(p, 1e-6, False) for one in made.Solids)
            else:
                wrong = not any(one.isInside(p, 1e-6, True) for one in made.Solids)
            if wrong and drawn(p):
                return True
            gone = gone or cut and base.Shape.isInside(p, 1e-6, False)
    # cut, but its walls stand the wrong way round: in the volume all of it is missing, or some of several outlines
    return gone and _wrong_way(tool, made, drawn)


def _drawn(obj):
    """A test whether a point of the feature lies over the drawn area: a tool that touches itself can call a hole of it
    its inside. (Only where the feature goes straight from its sketch.)"""
    sketch = obj.Profile[0]
    if contours.is_helper(sketch):
        sketch = sketch.Sketch
    if obj.TypeId not in KINDS[:2] or getattr(obj, "UseCustomVector", False) or getattr(obj, "TaperAngle", 0) or getattr(obj, "TaperAngle2", 0) \
            or getattr(sketch, flipside.PROP, None):
        return lambda p: True
    edges, back = [(e, e.BoundBox) for e in contours._local(sketch).Edges], sketch.Placement.inverse()
    far = 4.0 * sketch.Shape.BoundBox.DiagonalLength + 1.0

    def over(p):
        p = back.multVec(p)
        return _within(V(p.x, p.y, 0), edges, far)
    return over


def _wrong_way(tool, made, drawn):
    """Whether a wall of made has its material on the side where tool cut."""
    from . import skinnames
    step, room = 1e-4 * tool.BoundBox.DiagonalLength, tool.BoundBox
    room.enlarge(step)
    for face in made.Faces:
        if not room.intersect(face.BoundBox):
            continue
        try:
            spot = skinnames.inner_point(face)
        except ValueError:
            continue                    # (a sliver without an inside)
        out = face.normalAt(*face.Surface.parameter(spot)) * step
        behind, before = (tool.isInside(p, 1e-7, False) and drawn(p) for p in (spot - out, spot + out))
        if behind and not before:
            return True
    return False


def forget(doc):
    for key in [k for k in _known if k[0] == doc.Name]:
        del _known[key]


def announce(obj):
    """The words in the Report view and the notifications. Not while the page is open: there the areas are being picked,
    and OK says it when they were not."""
    if not App.GuiUp:
        App.Console.PrintWarning("FreeCAD: %s: %s\n" % (obj.Label, TEXT))
        return
    from PySide import QtCore
    doc, name = obj.Document.Name, obj.Name

    def later():
        import FreeCADGui as Gui
        from . import importcheck
        found = App.getDocument(doc).getObject(name) if doc in App.listDocuments() else None
        if found is not None and getattr(found, importcheck.WRONG, "") == TEXT and \
                getattr(Gui.getDocument(doc).getInEdit(), "Object", None) is not found:
            App.Console.PrintWarning("FreeCAD: %s: %s\n" % (found.Label, TEXT))
    QtCore.QTimer.singleShot(1500, later)
