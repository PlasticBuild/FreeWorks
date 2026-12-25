# SPDX-License-Identifier: LGPL-2.1-or-later
"""The faces and edges picked on a feature's page stay coloured in the graphics area while the page is open.

SOLIDWORKS draws every pick of a page in the colour of the selection box it stands in: the strip at the left of
the box (propertymanager.STRIPS, or the person's own Selected Item colours): the first box blue, the second pink,
the third violet. An end face of an extrude's Up To Surface is pink that way. FreeWorks' pages clear FreeCAD's
selection after each pick, so nothing showed what was picked but the text in the box.

show(boxes) is called with the page's selection boxes and their strips each time the page is dressed; the boxes' own
signals and a rebuild call it again. What a box holds is read from, in this order:
- the box's own list of picks, if it keeps one (the curve and point pages);
- the link property of the feature the box stands for (many pages name a box after its property, NAMES has others);
- the page's own list (OWN), for a page that has no feature yet;
- the box's text ("Edge5@Boss-Extrude1", "Boss-Extrude1.Edge5", "Face7"), if it names one element for sure.
A row that cannot be read for sure stays uncoloured: never the wrong face. pickshapes.py says what a pick looks like.

The colours are drawn over the model, cannot be picked, are in no property and no file (nor in its preview picture)
and go with the page. Pages that colour their own picks (Fillet, Chamfer, Draft, Shell, Plane) and the pages of
assemblies and drawings are left alone. Mod/FreeWorks PagePicksColoured, on by default."""

import re

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

try:
    from pivy import coin
except ImportError:
    coin = None

from . import editobj, picklabels, pickshapes, scenedetach
from .pickshapes import ELEMENT

SETTING = "PagePicksColoured"
NAME = "FWPagePicks"
MOST = 300              # picks drawn at most
IN_PLACE = 1e6          # tessellate() keeps a finer mesh that is there already
RIM, LINE, DOT = 2, 3, 8        # pixels
LOOKS = 12              # with more picks than this no look whether the feature stands over them; also the points
                        # tried for it (slow on a big part)
ON_CUT = -1, -1         # the section view's cut model is drawn without an offset
GLASS = 0.5             # how see-through the colour of a face is that the feature stands over
SHEET = 0.7             # and that of a plane

# box name: the properties its picks are kept in
NAMES = {"SWStyle_UpToFaceBox": ("UpToFace",), "SWStyle_UpToFaceBox2": ("UpToFace2",),
         "SWStyle_DirectionOfExtrusion": ("ReferenceAxis",), "SWStyle_AxisOfRevolution": ("ReferenceAxis",),
         "SWStyle_UpToSurface": ("UpToFace",), "SWStyle_OffsetSurface": ("UpToFace",)}

_FW_SEEN = set()
_pages = {}             # document name: the page open in it (each document keeps its own)
_s = {"due": False, "watch": None}


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def enabled():
    try:
        return coin is not None and App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(SETTING, True)
    except Exception:
        return False


# --------------------------------------------------------------------------- what the boxes hold
def _rows(box):
    if isinstance(box, QtWidgets.QListWidget):
        return [box.item(i).text() for i in range(box.count())]
    text = box.text() if hasattr(box, "text") else ""
    return [text] if text else []


def _flat(value):
    """[(object, element name or "")] of a link property's value."""
    if value is None:
        return []
    if isinstance(value, App.DocumentObject):
        return [(value, "")]
    if isinstance(value, tuple) and len(value) == 2 and isinstance(value[0], App.DocumentObject):
        subs = value[1]
        if isinstance(subs, (list, tuple)):
            return [(value[0], s) for s in subs] or [(value[0], "")]
        if isinstance(subs, str):
            return [(value[0], subs)]
    if isinstance(value, (list, tuple)):
        return [pair for item in value for pair in _flat(item)]
    return []


def _links(feature):
    """Every pick the feature keeps."""
    out = []
    for name in feature.PropertiesList:
        if name not in ("BaseFeature", "Group", "_Body") and "Link" in feature.getTypeIdOfProperty(name):
            out += _flat(getattr(feature, name, None))
    return out


def _property(feature, box):
    """The picks of the property this box stands for, or None when it stands for none."""
    name = box.objectName()
    names = NAMES.get(name) or [name[len(start):] for start in ("SWStyle_", "SWSurf") if name.startswith(start)]
    for prop in names:
        if prop in feature.PropertiesList and "Link" in feature.getTypeIdOfProperty(prop):
            return _flat(getattr(feature, prop, None))
    return None


def _page_of(box):
    """The page that bound its Delete to this box (pmboxes.bind): the object whose method that is, or the one its
    lambda works on."""
    from . import pmboxes
    entry = pmboxes._bound_of(box)
    call = entry[1] if entry is not None else None
    if call is None:
        return None
    if getattr(call, "__self__", None) is not None:
        return call.__self__
    for cell in getattr(call, "__closure__", None) or ():
        if hasattr(cell.cell_contents, "__dict__") and not isinstance(cell.cell_contents, QtWidgets.QWidget):
            return cell.cell_contents
    return None


def _feature(gdoc):
    """The feature the open page makes or edits: the one in edit; a pattern's or mirror's page knows its own."""
    feature = editobj.of(gdoc.getInEdit())
    if feature is None:
        from . import mirrorpm, patternpm
        for page, name in ((patternpm.current(), "pattern"), (mirrorpm.current(), "mirror")):
            made = getattr(page, name, None)
            if made is not None and made.Document is gdoc.Document:
                return made
    return feature


def _deleted_faces(page):
    return [(page.base, f) for f in page.faces]


def _face_pairs(page):
    return [(page._source(), f) for f in ELEMENT.findall(" ".join(_rows(page.list)))]


def _axis_picks(page):
    return [(obj, sub) for obj, sub, _kind in page.picks]


# box name: what the page itself keeps, for a page whose feature has no link to the elements
OWN = {"SWStyle_DeleteFaces": _deleted_faces, "SWStyle_MidSurfacePairs": _face_pairs, "SWAxisSelections": _axis_picks}


def _from_text(text, doc, links):
    """The picks a row names, [] when that is not sure."""
    elements = ELEMENT.findall(text)
    if not elements:
        found = doc.getObjectsByLabel(text)
        return [(found[0], "")] if len(found) == 1 else []
    rest = ELEMENT.sub("\0", text)
    label = rest.split("\0", 1)[0].rstrip(" .@") or re.sub(r"^(@| of )", "", rest.rsplit("\0", 1)[1])
    if label.strip(" -,"):
        found = doc.getObjectsByLabel(label)
        if len(found) > 1:
            found = [o for o in found if any(o is held for held, _sub in links)]
        return [(found[0], e) for e in elements] if len(found) == 1 else []
    out = []
    for e in elements:
        held = {o.Name: o for o, sub in links if sub.rsplit(".", 1)[-1] == e}
        if len(held) != 1:
            return []
        out.append((next(iter(held.values())), e))
    return out


def _bodies(box, feature, doc):
    """A box for bodies names each by its last feature."""
    model = pickshapes.before(feature, feature) if feature is not None else None
    out = []
    for row in _rows(box):
        named = pickshapes.solid_named(row, model) if model is not None else None
        for obj, sub in [named] if named is not None else _from_text(row, doc, []):
            whole = not sub and obj.isDerivedFrom("PartDesign::Feature")
            out.append((obj.getParentGeoFeatureGroup() or obj, "") if whole else (obj, sub))
    return out


def _picks(box, feature, doc):
    rows = [r for r in _rows(box) if r.strip()]
    if not rows:
        return []
    if isinstance(getattr(box, "items", None), list):       # refgeom2.PickBox
        return list(box.items)
    if "Bod" in box.objectName():
        return _bodies(box, feature, doc)
    if feature is None:             # the surface pages do not put a new feature in edit
        made = getattr(_page_of(box), "obj", None)
        feature = made if isinstance(made, App.DocumentObject) and made.Document is doc else None
    if feature is not None:
        got = _property(feature, box)
        if got is not None:
            return got
    if box.objectName() in OWN:
        page = _page_of(box)
        return OWN[box.objectName()](page) if page is not None else []
    links = _links(feature) if feature is not None else []
    return [pair for row in rows[:MOST] for pair in _from_text(row, doc, links)]


def _own_colours(box):
    """Fillet, Chamfer, Draft, Shell and Plane colour their picks themselves."""
    return (type(box).__module__.rsplit(".", 1)[-1] in ("filletpm", "variablefilletpm")
            or box.objectName().startswith("SWPlaneRef"))


# --------------------------------------------------------------------------- drawing
def _mesh(face):
    """The triangles the view shows the face with, so that the colour lies on it; its own when it never showed."""
    points, triangles = face.tessellate(IN_PLACE)
    bare = face.copy(True, False)
    if len(triangles) <= len(bare.tessellate(IN_PLACE)[1]):
        points, triangles = bare.tessellate(max(1e-3, face.BoundBox.DiagonalLength * 2e-3))
    return points, triangles


def _flat_pick(pick):
    """True for a face, a sketch or a surface: the feature being made or edited may stand over it."""
    obj, sub = pick
    if sub:
        return sub.rsplit(".", 1)[-1].startswith("Face")
    shape = getattr(obj, "Shape", None)
    return shape is not None and not shape.isNull() and not shape.Solids


def _replaced(obj, sub, faces):
    """True for a picked face that is not one of these any more, the faces of the feature being made or edited: that
    may stand over it."""
    if not sub.rsplit(".", 1)[-1].startswith("Face"):
        return False
    face = obj.Shape.getElement(sub.rsplit(".", 1)[-1])
    return not any(face.isPartner(f) for f in faces)


def _covered(mesh, feature, looks):
    """True when the feature stands over the whole face (a dome on its face): the face is inside the part now, and
    only see-through colour shows it."""
    solids = getattr(getattr(feature, "Shape", None), "Solids", ())
    if not solids or not feature.ViewObject.Visibility:
        return False
    points, triangles = mesh
    back = pickshapes.ownframe.holder(feature).inverse()
    middles = [(points[a] + points[b] + points[c]) * (1 / 3) for a, b, c in triangles[::max(1, len(triangles) // looks)]]
    return bool(middles) and all(any(s.isInside(back.multVec(m), 1e-4, False) for s in solids) for m in middles)


def _curve(edge):
    return edge.discretize(Deflection=max(1e-4, edge.BoundBox.DiagonalLength * 5e-4))


def _colour(strip):
    from . import optionspages, propertymanager
    text = (optionspages.kept_hex("Selected Item %d" % strip) if strip > 1 else None) or propertymanager.STRIPS[strip - 1]
    return tuple(int(text[i:i + 2], 16) / 255.0 for i in (1, 3, 5))


def _points(points):
    node = coin.SoCoordinate3()
    node.point.setValues(0, len(points), [(p.x, p.y, p.z) for p in points])
    return node


def _filled(meshes):
    points, index = [], []
    for got, triangles in meshes:
        start = len(points)
        points += got
        for a, b, c in triangles:
            index += (start + a, start + b, start + c, -1)
    faceset = coin.SoIndexedFaceSet()
    faceset.coordIndex.setValues(0, len(index), index)
    return _points(points), faceset


def _glass(meshes, rgb, transparency, one_side):
    """See-through triangles; one_side: only from the side the faces look to."""
    fill = coin.SoSeparator()
    glass = coin.SoMaterial()
    glass.diffuseColor = rgb
    glass.transparency = transparency
    fill.addChild(glass)
    if one_side:
        side = coin.SoShapeHints()
        side.vertexOrdering, side.shapeType = coin.SoShapeHints.COUNTERCLOCKWISE, coin.SoShapeHints.SOLID
        fill.addChild(side)
    for node in _filled(meshes):
        fill.addChild(node)
    return fill


def _group(picks, rgb, offset, feature):
    """One box's picks: the faces filled, their rims and the edges as lines that show through the part."""
    group = coin.SoSeparator()
    colour = coin.SoBaseColor()
    colour.rgb = rgb
    group.addChild(colour)
    open_, covered, sheets = [], [], []
    lines, dots = {RIM: [], LINE: []}, []
    looks = min(6, LOOKS // max(1, sum(len(pick.shape.Faces) for pick in picks if pick.kind == "surface")))
    for shape, kind, _body in picks:
        faces = shape.Faces
        for face in faces:
            mesh = _mesh(face)
            (sheets if kind == "sheet" else covered if kind == "surface" and looks and _covered(mesh, feature, looks)
             else open_).append(mesh)
        lines[RIM if faces else LINE] += [_curve(e) for e in shape.Edges if not e.Degenerated]
        if not shape.Edges:
            dots += [v.Point for v in shape.Vertexes]
    if open_:
        fill = coin.SoSeparator()
        push = coin.SoPolygonOffset()       # between the model's faces and its edges, as flatselect's fill
        push.factor, push.units = offset
        push.setName("SWFlatSelectionOffset")
        for node in (push,) + _filled(open_):
            fill.addChild(node)
        group.addChild(fill)
    if sheets:
        group.addChild(_glass(sheets, rgb, SHEET, False))
    through = coin.SoDepthBuffer()
    through.test = False
    group.addChild(through)
    if covered:
        group.addChild(_glass(covered, rgb, GLASS, True))
    for width, curves in lines.items():
        curves = [c for c in curves if len(c) > 1]
        if curves:
            part = coin.SoSeparator()
            style = coin.SoDrawStyle()
            style.lineWidth = width
            strip = coin.SoLineSet()
            strip.numVertices.setValues(0, len(curves), [len(c) for c in curves])
            for node in (style, _points([p for c in curves for p in c]), strip):
                part.addChild(node)
            group.addChild(part)
    if dots:
        style = coin.SoDrawStyle()
        style.pointSize = DOT
        for node in (style, _points(dots), coin.SoPointSet()):
            group.addChild(node)
    return group


def _draw(doc, wanted, feature):
    """[(graph, node)]: the colours, in every view of the document. wanted: strip: its picks."""
    from . import flatselect
    out = []
    for view in Gui.getDocument(doc.Name).mdiViewsOfType("Gui::View3DInventor"):
        graph = view.getSceneGraph()
        root = coin.SoSeparator()
        root.setName(NAME)
        style = coin.SoPickStyle()
        style.style = coin.SoPickStyle.UNPICKABLE
        light = coin.SoLightModel()
        light.model = coin.SoLightModel.BASE_COLOR
        hints = coin.SoShapeHints()
        hints.vertexOrdering = coin.SoShapeHints.UNKNOWN_ORDERING
        for node in (style, light, hints):
            root.addChild(node)
        cutter = pickshapes.cutter(graph)
        offset = ON_CUT if cutter is not None else flatselect.FlatSelection._fill_offset(graph)
        for strip, picks in wanted.items():
            if cutter is not None:
                picks = [pick for pick in map(cutter[1], picks) if pick is not None]
            root.addChild(_group(picks, _colour(strip), offset, feature))
        if cutter is not None:
            graph.insertChild(root, cutter[0])
        else:
            graph.addChild(root)
        out.append((graph, root))
    return out


class _Page:
    """The boxes of the page open in one document with their strips, and what is drawn for them."""

    def __init__(self):
        self.boxes, self.nodes, self.labels = (), [], []
        self.drawn = None           # what the nodes show, None: look again
        self.section = None         # the section view they were drawn with

    def undraw(self):
        nodes, self.nodes, self.drawn = self.nodes, [], None
        for graph, node in nodes:
            node.removeAllChildren()                    # gone at once ...
            scenedetach.detach_later(graph, node)       # ... and taken out when no Coin action goes through the scene

    def clear(self):
        self.undraw()
        self.labels = picklabels.drop(self.labels)

    def open_boxes(self):
        """The boxes that show, with their strips. None do while another document is in front; those of a closed
        page are forgotten."""
        out, there = [], []
        for box, strip in self.boxes:
            try:
                if box.isVisible():
                    out.append((box, strip))
                there.append((box, strip))
            except RuntimeError:            # the page went with its boxes
                continue
        self.boxes = tuple(there)
        return out

    def refresh(self, gdoc):
        """Draws what the boxes hold now, if that is not what is drawn already."""
        boxes = self.open_boxes()
        if not boxes or not enabled():
            self.clear()
            return
        doc = gdoc.Document
        feature = _feature(gdoc)
        self.name_picks(boxes, feature, doc)
        picks = [(strip, obj, sub) for box, strip in boxes if not _own_colours(box)
                 for obj, sub in _picks(box, feature, doc)[:MOST] if hasattr(obj, "Placement")]
        self.section = pickshapes.section_stamp()
        key = [self.section, getattr(feature, "Name", None)] + [(strip, _colour(strip), obj.Name, sub, pickshapes.stamp(obj)) for strip, obj, sub in picks]
        over = getattr(feature, "Shape", None) if len(picks) <= LOOKS and any(_flat_pick(p[1:]) for p in picks) else None
        if over is not None:
            key.append(over.hashCode())     # a dome that grew over its face since
        if key == self.drawn:
            return
        self.undraw()
        wanted = {}
        faces = over.Faces if over is not None else ()
        for strip, obj, sub in picks:
            try:
                pick = pickshapes.seen(obj, sub, pickshapes.before(feature, obj))
                if pick is not None and faces and _replaced(obj, sub, faces):
                    pick = pick._replace(kind="surface")
            except Exception as error:          # the element is gone: the page says so itself
                _fw_log("pagepicks.py:shape", error)
                continue
            if pick is not None:
                wanted.setdefault(strip, []).append(pick)
        if wanted:
            self.nodes = _draw(doc, wanted, feature)
        self.drawn = key

    def name_picks(self, boxes, feature, doc):
        """The names of a sweep's or loft's picks beside them (picklabels)."""
        try:
            if feature is None:
                feature = getattr(_page_of(boxes[0][0]), "obj", None)
            wanted = ()
            if picklabels.enabled() and picklabels.named(feature):
                wanted = picklabels.wanted(boxes, lambda box: _picks(box, feature, doc)[:MOST], _colour)
            self.labels = picklabels.show(self.labels, wanted)
        except Exception as error:          # an element that is gone: no names, the page says what is wrong
            _fw_log("pagepicks.py:names", error)
            self.labels = picklabels.drop(self.labels)


# --------------------------------------------------------------------------- following the page
def _active():
    """The active document and the page open in it, or None and None."""
    gdoc = Gui.ActiveDocument
    page = _pages.get(gdoc.Document.Name) if gdoc is not None else None
    return (gdoc, page) if page is not None else (None, None)


def refresh():
    _s["due"] = False
    gdoc, page = _active()
    if page is None:
        return
    try:
        page.refresh(gdoc)
        if not page.boxes:
            del _pages[gdoc.Document.Name]
    except Exception as error:
        _fw_log("pagepicks.py:refresh", error)
        page.clear()
        page.drawn = []


def later(*_args):
    if not _s["due"]:
        _s["due"] = True
        QtCore.QTimer.singleShot(0, refresh)


def show(boxes):
    """The page of the active document has these selection boxes, each with its strip (1 to 6)."""
    from . import asmcore, flyouttree
    if Gui.ActiveDocument is None:
        return
    doc = Gui.ActiveDocument.Document
    if asmcore.is_assembly(doc) or flyouttree.is_drawing(doc):
        return              # their picks are parts of other files; not looked at yet
    if _s["watch"] is None:
        _s["watch"] = _Watch(), _GuiWatch()
        App.addDocumentObserver(_s["watch"][0])
        Gui.addDocumentObserver(_s["watch"][1])
    page = _pages.setdefault(doc.Name, _Page())
    page.boxes = tuple(boxes)
    for box, _strip in boxes:
        if not box.property(NAME):
            box.setProperty(NAME, True)
            if isinstance(box, QtWidgets.QListWidget):
                rows = box.model()
                for signal in (rows.rowsInserted, rows.rowsRemoved, rows.modelReset, rows.dataChanged):
                    signal.connect(later)
            elif hasattr(box, "textChanged"):
                box.textChanged.connect(later)
    later()


def tick():
    """The page did not change since the last look: only colours that were taken off meanwhile come back (another
    document or another page was in front), and a section view turned on or off cuts them."""
    page = _active()[1]
    if page is not None and (page.drawn is None or page.section != pickshapes.section_stamp()):
        later()


def closed():
    """No page shows: it was closed, or another document comes to the front."""
    page = _active()[1]
    if page is not None:
        page.clear()
        later()


class _Watch:
    """A rebuild moves the picked faces; Undo may bring other picks back."""

    def slotRecomputedDocument(self, doc):
        if doc.Name in _pages:
            later()

    slotUndoDocument = slotRedoDocument = slotRecomputedDocument

    def slotDeletedDocument(self, doc):
        _pages.pop(doc.Name, None)


class _GuiWatch:
    def slotResetEdit(self, vp):
        if _pages:
            later()         # the page closes: no waiting for the next dressing
