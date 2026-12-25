# SPDX-License-Identifier: LGPL-2.1-or-later
"""Sketch with an edge picked.

SolidWorks makes a reference plane normal to the edge at its end nearest to the click and opens the sketch on it,
with the sketch's origin on that end: the quick way to the profile of a sweep. FreeCAD opened its Attachment page.
The plane is the one the Plane page makes from the edge (Perpendicular) and its end (Coincident), so it can be edited
there and follows the part. The sketch looks at the end of the edge from outside. A line, arc or spline of a closed
sketch counts as an edge too.

The pages that ask for a plane take an edge as well (SolidWorks: "a plane, a planar face or an edge on which to sketch
the feature cross-section"), and so do Extruded Boss, Cut and Revolve with an edge of the part picked first.

Plane and sketch are one Undo step. A sketch left with nothing in it goes again, and its plane with it.
Switch Mod/FreeWorks SketchOnEdge (default on); off = FreeCAD's Attachment page.
"""
import FreeCAD as App
import FreeCADGui as Gui

STEP = "Sketch"
_made = {}          # (document, sketch) names -> (the sketch, names of what was made with it, the Undo steps under it)


def _fw_log(site, err):
    App.Console.PrintLog("FreeCAD: %s: %s\n" % (site, err))


def on():
    try:
        from . import paths
        return paths.params().GetBool("SketchOnEdge", True)
    except Exception as err:
        _fw_log("sketchedge.py:switch", err)
        return True


def part_in_assembly():
    """(assembly, component, body) while a part is edited in the assembly in front, else None."""
    try:
        from . import asmincontext
        return asmincontext._front()
    except Exception as err:
        _fw_log("sketchedge.py:in-context", err)
        return None


def pick(doc):
    """(object, edge name, the point clicked or None) when one edge of this part is all that is picked, else None."""
    from . import asmincontext, refplane
    ctx = part_in_assembly()
    inside = ctx is not None and doc is ctx[2].Document
    # in the assembly's window the pick is told as a path through a component: whole paths (mode 0), and only one
    # through the component that is edited (the same part placed twice has the same edges in both)
    entries = Gui.Selection.getSelectionEx(ctx[0].Document.Name if inside else doc.Name, 0)
    if len(entries) != 1 or len(entries[0].SubElementNames) != 1 or \
            any(o.TypeId.startswith("Assembly::") for o in doc.Objects):
        return None
    if inside:
        own = asmincontext.own_pick(doc, ctx[0].Document.Name, entries[0].Object.Name, entries[0].SubElementNames[0])
        if own is None:
            return None
        obj, sub = own
    else:
        obj, sub = refplane.resolve(entries[0].Object, entries[0].SubElementNames[0])
    if obj is None or obj.Document is not doc or not sub.startswith("Edge"):
        return None
    points = entries[0].PickedPoints
    at = points[0] if points else None
    if at is not None and inside:
        # the click is told in the assembly's coordinates, where the component sits
        at = ctx[2].getGlobalPlacement().multVec(asmincontext.body_frame(ctx[2]).inverse().multVec(at))
    return obj, sub, at


def near_end(obj, sub, at=None):
    """(name of the vertex at the edge's end nearest to at, the way the edge goes on from it), in the coordinates
    obj.Shape is given in. at is a point of the 3D view; without one it is the edge's start."""
    from . import refplane
    whole = obj.Shape
    edge = whole.getElement(sub)
    ends = edge.Vertexes
    if not ends:
        return None
    if at is not None:
        at = refplane._frame_of(obj).inverse().multVec(at)
        ends = sorted(ends, key=lambda v: v.Point.distanceToPoint(at))
    end = ends[0]
    name = next("Vertex%d" % (i + 1) for i, v in enumerate(whole.Vertexes) if v.isSame(end))
    first, last = edge.ParameterRange
    step = 1e-4 * (last - first)
    on_first = (edge.valueAt(first) - end.Point).Length <= (edge.valueAt(last) - end.Point).Length
    return name, (edge.valueAt(first + step) if on_first else edge.valueAt(last - step)) - end.Point


def make(doc, body, obj, sub, at=None):
    """The plane and the sketch on it, without opening it: (sketch, names of all that was made)."""
    from . import refgeom2, refplane
    before = {o.Name for o in doc.Objects}
    vertex, along = near_end(obj, sub, at)
    end = refplane._frame_of(obj).multVec(refplane._point_of(obj, vertex))
    along = refplane._frame_of(obj).Rotation.multVec(along)
    picks = [refplane.datum_ref(obj, name, body) for name in (sub, vertex)]
    if any(o is None for o, _name in picks):
        raise ValueError("the edge is made from this body")
    refs = [refplane.Ref(*pick) for pick in picks]
    refs[0].constraint, refs[1].constraint = "Perpendicular", "Coincident"
    plane = refgeom2.new_datum(doc, body, "PartDesign::Plane", "Plane")
    refplane.place([plane], refplane.recipe(refs))
    placed = plane.getGlobalPlacement()
    normal = placed.Rotation.multVec(App.Vector(0, 0, 1))
    if (placed.Base - end).Length > 1e-5 * max(1.0, end.Length) or normal.cross(along).Length > 0.01 * along.Length:
        raise ValueError("the plane is not normal to the edge at its end")
    refplane.remember(plane, refs)
    sketch = body.newObject("Sketcher::SketchObject", "Sketch")
    sketch.AttachmentSupport = [(plane, "")]
    sketch.MapMode = "FlatFace"
    sketch.MapReversed = normal.dot(along) > 0         # the sketch looks away from the edge, as a sketch on a face
    doc.recompute()
    if "Invalid" in sketch.State:
        raise ValueError(sketch.getStatusString())
    return sketch, [o.Name for o in doc.Objects if o.Name not in before]


def edit(sketch):
    """Opens the sketch through the parts it is in, so that it stands where they do."""
    ctx = part_in_assembly()
    if ctx is not None and sketch.Document is ctx[2].Document:
        from . import asmincontext
        asmincontext.open_edit(ctx[0], ctx[1], sketch)
        return
    top, path = sketch, ""
    while top.getParentGeoFeatureGroup() is not None:
        path = top.Name + "." + path
        top = top.getParentGeoFeatureGroup()
    gui = Gui.getDocument(sketch.Document.Name)
    if path:
        gui.setEdit(top, 0, path)
    else:
        gui.setEdit(sketch.Name)


def found():
    """pick() for the part in front: None with the switch off, or when the edge has no end."""
    if not on():
        return None
    ctx = part_in_assembly()
    try:
        picked = pick(ctx[2].Document if ctx is not None else App.ActiveDocument)
        return picked if picked is not None and near_end(*picked) is not None else None
    except Exception as err:
        _fw_log("sketchedge.py:pick", err)
        return None


def run(tool=None, feature=None, picked=None):
    """True when an edge was picked and the sketch on it is open. tool: the sketch tool to start in it; feature: what
    goes on with the sketch once it is closed; picked: the edge, when a page asked for it (found())."""
    from . import sketchstart
    picked = picked or found()
    body = sketchstart._body() if picked is not None else None
    if body is None:
        return False
    doc = body.Document
    if part_in_assembly() is not None:
        from . import asmincontext
        asmincontext.begin()        # the assembly's own edit mode goes first, or its end closes the step opened here
    doc.openTransaction(STEP)
    try:
        sketch, names = make(doc, body, *picked)
    except Exception as err:
        doc.abortTransaction()
        doc.recompute()
        _fw_log("sketchedge.py:make", err)
        return False
    doc.commitTransaction()
    Gui.Selection.clearSelection()
    _made[doc.Name, sketch.Name] = (sketch, names, list(doc.UndoNames)[1:])
    edit(sketch)
    sketchstart._after_edit(sketch, tool, feature)
    return True


def given_up(sketch, drawn=False):
    """The sketch was closed with nothing in it, or left with the red X (drawn: whatever is in it). When it was made here,
    it goes with its plane. True when it did."""
    doc = sketch.Document
    entry = _made.pop((doc.Name, sketch.Name), None)
    if entry is None or entry[0] is not sketch:
        return False
    names, under = entry[1:]
    objects = [doc.getObject(n) for n in names]
    if any(o is None or any(user.Name not in names and user.TypeId != "PartDesign::Body" for user in o.InList)
           for o in objects):
        return False            # something else is built on it by now
    from . import sketchexit
    if sketchexit.undo_new(doc, sketch.Name, (STEP,), under):
        return True
    doc.openTransaction("Discard sketch" if drawn else "Delete empty sketch")
    try:
        for name in reversed(names):
            doc.removeObject(name)
        doc.commitTransaction()
    except Exception as err:
        doc.abortTransaction()
        _fw_log("sketchedge.py:given-up", err)
        return False
    return True
