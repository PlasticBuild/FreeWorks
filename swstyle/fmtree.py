# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' FeatureManager tree layout over FreeCAD's tree.

SolidWorks lists a part as:

    Part1
      History, Sensors, Annotations
      Solid Bodies(1), Material <not specified>
      Front Plane, Top Plane, Right Plane, Origin
      Boss-Extrude1 (Sketch1 under it), Cut-Extrude1 ...

FreeCAD puts a Body level between the part and its features and keeps the planes inside Origin
(owner 2026-10-27). FreeCAD's tree is left as it is and keeps doing all its work (selection, the
shortcut menu, renaming, its looks and the sketch states other modules give its rows); a view
with the SolidWorks layout is laid over it and shows its rows through a model that rearranges
them:

- the active document's row is the part; with one body, the body's rows sit right under it
- History (the last features, newest first), Sensors and Annotations come first
- the planes come out of Origin, in SolidWorks' order Front, Top, Right
- with several bodies each body keeps its row (FreeCAD's bodies are separate parts)

The view hands everything to FreeCAD's tree: a pick selects the same rows there (FreeCAD turns
that into the selection), FreeCAD's selection comes back the same way, the pointer over a row
preselects its object as the tree does, a right-click opens FreeCAD's shortcut menu for
that row, a double click opens the object as the tree does, and a rename is written to the row.
FreeCAD's tree stays under the view, laid out, so its rows have their places for the menu.
Mod/FreeWorks FeatureManagerLayout false shows FreeCAD's tree as it is.
Mod/FreeWorks TreeHideRebuildHelpers (off by default) leaves out the helper objects of an opened
SLDPRT's rebuilt feature tree (rebuild_helpers).
"""

_FW_SEEN = set()



def _alive(obj):
    """False for None or an object deleted under its wrapper (teardown.alive, review 1119)."""
    from . import teardown
    return teardown.alive(obj)


def _doc_alive(doc):
    from . import teardown
    return teardown.doc_alive(doc)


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

from . import icons, paths, sketchstatus, treefolders
from .widgets import alive

Qt = QtCore.Qt

PARAM = "FeatureManagerLayout"
BODY = "PartDesign::Body"
ORIGIN = "App::Origin"
FOLDER_TYPE = "SWStyle::SolidBodies"
# SolidWorks' order of the default planes, by FreeCAD's origin roles
PLANES = ("XZ_Plane", "XY_Plane", "YZ_Plane")
HISTORY_SIZE = 10
SOON = 30            # ms from a change in FreeCAD's tree to the rows here


def enabled():
    return paths.params().GetBool(PARAM, True)


_LABEL_INDEX = [None, None]       # (document, {label: its first object}) while the tree is being rebuilt


def _label_index(doc):
    try:
        index = {}
        for o in doc.Objects:
            index.setdefault(o.Label, o)
        return index
    except Exception:
        return None


DRAWING_ANNOTATIONS = ("TechDraw::DrawViewDimension", "TechDraw::DrawViewDimExtent", "TechDraw::DrawViewBalloon",
                       "TechDraw::DrawLeaderLine", "TechDraw::DrawRichAnno", "TechDraw::DrawViewAnnotation",
                       "TechDraw::DrawWeldSymbol", "TechDraw::DrawTileWeld", "TechDraw::DrawHatch",
                       "TechDraw::DrawGeomHatch")


_DRAWING_SEEN = {}


def _drawing_doc(doc):
    """A drawing (sheets, no part bodies); kept per document until its object count changes."""
    try:
        objs = doc.Objects if doc is not None else []
        key = (doc.Name, len(objs)) if doc is not None else None
        if key is None:
            return False
        if _DRAWING_SEEN.get(doc.Name, (None,))[0] != key:
            types = {o.TypeId for o in objs}
            _DRAWING_SEEN[doc.Name] = (key, "TechDraw::DrawPage" in types and BODY not in types)
        return _DRAWING_SEEN[doc.Name][1]
    except Exception:
        return False


def _drawing_annotation(o):
    """A drawing's dimension, note, balloon, symbol or hatch: SolidWorks' drawing FeatureManager lists none of
    them (sheets, sheet formats, views and tables only). The same for the shape a cut view is made from: a Broken-out
    Section has its row under the view (drawviewtree)."""
    if o is None:
        return False
    try:
        if o.TypeId in DRAWING_ANNOTATIONS:
            return True
        if o.TypeId == "Part::FeaturePython":
            from . import drawviews
            return drawviews.is_drawing_shape(o)
        return o.TypeId == "TechDraw::DrawViewSymbol" and bool(getattr(o, "SWAnnotation", "")) \
            and not getattr(o, "SWTable", "")
    except Exception:
        return False


def _same_named_planes(body, origin):
    """Resolve only a one-to-one name collision across the two source parents."""
    native = {}
    for feature in getattr(origin, "OriginFeatures", ()) or ():
        if feature.TypeId == "App::Plane" and getattr(feature, "Role", "") in PLANES:
            label = feature.Label
            native[label] = None if label in native else feature
    if not native:
        return {}
    pairs = {}
    for obj in getattr(body, "Group", ()) or ():
        label = obj.Label
        if native.get(label) is not None:
            pairs[label] = ((native[label], obj)
                            if label not in pairs and obj.TypeId == "PartDesign::Plane" else None)
    return {label: pair for label, pair in pairs.items() if pair}


def _object(doc, text):
    """The document object a row of FreeCAD's tree names (its label, without a sketch state)."""
    if doc is None or not text:
        return None
    index = _LABEL_INDEX[1] if _LABEL_INDEX[0] is doc else None
    for label in (text, sketchstatus.label_of(text)):
        if index is not None:       # a rebuild asks for every row: one pass over the labels, not a search for each
            found = index.get(label)
            if found is not None:
                return found
            continue
        try:
            found = doc.getObjectsByLabel(label)
        except Exception:
            found = []
        if found:
            return found[0]
    return None


_ROW_OBJECTS = [None]   # {FreeCAD's row (internal id): its object} while the tree is being rebuilt
NAME_COLUMN = 2         # FreeCAD's tree: "Internal name", filled in every row, also while the column is hidden


def row_name(index):
    """The object's own name (not its label) in one of FreeCAD's rows, "" on a document's row."""
    if index.model().columnCount() <= NAME_COLUMN:
        return ""
    return str(index.siblingAtColumn(NAME_COLUMN).data() or "")


def rows_home(above):
    """The document the rows under an object's row belong to: a component shows the rows of its part."""
    if above.TypeId == "App::Link" and not (getattr(above, "ElementCount", 0) and getattr(above, "ShowElement", False)):
        target = above.getLinkedObject(True)
        if target is not None:
            return target.Document
    return above.Document


def row_object(index, doc):
    """The object one of FreeCAD's own rows stands for in an assembly's tree. The label does not tell: rows inside a
    subassembly or a part have the names of parts of the main assembly ("Plate<1>", "Origin"), and a right click on
    them acted on those. The row has the object's own name, the rows above it say in which document it is."""
    seen, key = _ROW_OBJECTS[0], index.internalId()
    if seen is not None and key in seen:
        return seen[key]
    try:
        name = row_name(index) if index.isValid() else ""
        if doc is None or not name:
            return _object(doc, index.data(Qt.DisplayRole))
        up = index.parent()
        if not up.isValid() or not up.parent().isValid():
            obj = doc.getObject(name)           # a row of the document itself
        else:
            above = row_object(up, doc)
            obj = rows_home(above).getObject(name) if above is not None else None
        if seen is not None:
            seen[key] = obj
        return obj
    except Exception as _fw_err:
        _fw_log("fmtree.py:row object", _fw_err)
        return None


SURFACE_FOLDER_TYPE = "SWStyle::SurfaceBodies"        # surfacebodies.py


def _is_folder(obj):
    """The Solid Bodies or the Surface Bodies folder."""
    return getattr(getattr(obj, "Proxy", None), "Type", None) in (FOLDER_TYPE, SURFACE_FOLDER_TYPE)


def _is_surface_folder(obj):
    return getattr(getattr(obj, "Proxy", None), "Type", None) == SURFACE_FOLDER_TYPE


TOP_FOLDERS = ("FreeWorksComments", "FreeWorksMarkups")     # comments.py, markup.py: under Annotations


def _is_top_folder(obj):
    return getattr(getattr(obj, "Proxy", None), "Type", None) in TOP_FOLDERS


def _top_order(obj):
    return -2 + TOP_FOLDERS.index(getattr(obj.Proxy, "Type"))


def _tree_item_name(node):
    """The Hide/show tree items entry a row of the part belongs to, or None."""
    if node.src is None:
        if node.text in ("History", "Sensors", "Annotations"):
            return node.text
        return "Material" if node.text == NO_MATERIAL[0] else None
    o = node.obj
    if o is None:
        return None
    try:
        if _is_material(o):
            return "Material"
        if _is_equations(o):
            return "Equations"
        if o.TypeId == ORIGIN:
            return "Origin"
        if getattr(o, "Role", "") in PLANES:
            return "Default Planes"
        label = o.Label or ""
        if _is_folder(o):
            return "Surface Bodies" if _is_surface_folder(o) else "Solid Bodies"
        for name in ("Selection Sets", "Favorites", "Markups", "Tables", "Blocks", "Design Binder",
                     "Mate References", "Graphic Bodies"):
            if label.startswith(name):
                return name
        if label.startswith("MateReferences"):
            return "Mate References"        # the folder's own name in the tree (asmrefgeom.FOLDER)
    except Exception:
        return None
    return None


def _empty_row(node):
    """Automatic: a folder row with nothing in it is left out."""
    if node.src is None:
        return node.text in ("Sensors", "Annotations") and not node.children
    o = node.obj
    try:
        if o is not None and (o.isDerivedFrom("App::DocumentObjectGroup") or _is_folder(o)):
            return not node.children
    except Exception as _fw_err:
        _fw_log("fmtree.py:133", _fw_err)
    return False


def _is_cut_list(obj):
    """A weldment's or a sheet metal part's Cut list folder: it sits where Solid Bodies is in SolidWorks."""
    return type(getattr(obj, "Proxy", None)).__name__ in ("CutListFolder", "SMCutListFolder")


_FOLDER_ICONS = {}


def _folder_icon(obj):
    """Its own picture for the Cut list, Sheet-Metal and Flat-Pattern folders (SolidWorks gives each one;
    FreeCAD's tree hands all three the plain folder), else None."""
    if obj is None:
        return None
    if _is_cut_list(obj):
        key = "FW_Tree_CutList"
    elif obj.TypeId == "App::DocumentObjectGroup" and obj.Name.startswith("SheetMetalFolder"):
        key = "FW_Tree_SheetMetalFolder"
    else:
        return None
    return _drawn_folder(key)


def _drawn_folder(key):
    icon = _FOLDER_ICONS.get(key)
    if icon is None:
        try:
            import pathlib
            path = pathlib.Path(__file__).resolve().parent / "resources" / "icons-drawn" / (key + ".svg")
            icon = QtGui.QIcon(str(path)) if path.is_file() else False
        except Exception as _fw_err:
            _fw_log("fmtree.py:folder_icon", _fw_err)
            icon = False
        _FOLDER_ICONS[key] = icon
    return icon or None


def _is_com(obj):
    """Insert > Reference Geometry > Center of Mass (curves.CenterOfMass)."""
    return type(getattr(obj, "Proxy", None)).__name__ == "CenterOfMass"


def _is_lead(obj):
    """The rows SolidWorks lists right after Origin, ahead of the features: the Center of Mass point
    (just below Origin), the Sheet-Metal folder (and its Sheet-Metal1) and the Weldment feature."""
    if obj is None:
        return False
    if _is_com(obj):
        return True
    if "SWWeldment" in obj.PropertiesList:
        return True
    if obj.TypeId == "App::DocumentObjectGroup" and obj.Name.startswith("SheetMetalFolder"):
        return True
    return False


def _is_material(obj):
    return obj.Name.startswith("Material") and not obj.TypeId.startswith(("PartDesign", "Sketcher", "Part::"))


# --------------------------------------------------------------------------- glyphs
def _glyph(draw):
    from . import hidpi as _hidpi   # hidpi-1119: drawn at the screen's scale
    pix = _hidpi.canvas(32, 32)
    pix.fill(Qt.transparent)
    p = QtGui.QPainter(pix)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    draw(p)
    p.end()
    return QtGui.QIcon(pix)


def _history(p):
    p.setPen(QtGui.QPen(QtGui.QColor("#3c78b4"), 2.6))
    p.setBrush(QtGui.QColor("#ffffff"))
    p.drawEllipse(QtCore.QRectF(4, 4, 24, 24))
    p.drawLine(QtCore.QPointF(16, 16), QtCore.QPointF(16, 8))
    p.drawLine(QtCore.QPointF(16, 16), QtCore.QPointF(22, 19))


def _sensors(p):
    p.setPen(QtGui.QPen(QtGui.QColor("#2f8f4e"), 2.6))
    p.setBrush(Qt.NoBrush)
    p.drawEllipse(QtCore.QRectF(12, 12, 8, 8))
    p.drawArc(QtCore.QRectF(6, 6, 20, 20), 30 * 16, 120 * 16)
    p.drawArc(QtCore.QRectF(6, 6, 20, 20), 210 * 16, 120 * 16)


def _annotations(p):
    p.setPen(QtGui.QPen(QtGui.QColor("#b8860b"), 2.6))
    p.setBrush(QtGui.QColor("#fff4cc"))
    p.drawRect(QtCore.QRectF(5, 6, 22, 20))
    font = QtGui.QFont()
    font.setBold(True)
    font.setPixelSize(16)
    p.setFont(font)
    p.drawText(QtCore.QRectF(5, 6, 22, 20), Qt.AlignCenter, "A")


def _material(p):
    p.setPen(QtGui.QPen(QtGui.QColor("#6b6b6b"), 2.2))
    gradient = QtGui.QLinearGradient(4, 4, 28, 28)
    gradient.setColorAt(0, QtGui.QColor("#f2f2f2"))
    gradient.setColorAt(1, QtGui.QColor("#9a9a9a"))
    p.setBrush(gradient)
    p.drawRect(QtCore.QRectF(5, 9, 22, 16))
    p.drawLine(QtCore.QPointF(9, 13), QtCore.QPointF(14, 13))


VIRTUAL = (("History", _history, "The part's latest features, newest first"),
           ("Sensors", _sensors, "Sensors watch a value of the part (right-click: Add Sensor)"),
           ("Annotations", _annotations, "The part's 3D annotations (none yet)"))


def _review(doc):
    """An assembly in Large Design Review (its saved graphics): an assembly's tree, no Material row."""
    try:
        from . import asmreview
        return asmreview.is_review(doc)
    except Exception:
        return False


NO_MATERIAL = ("Material <not specified>", _material, "No material given to the part yet")


def _is_sensor(obj):
    try:
        return obj is not None and type(getattr(obj, "Proxy", None)).__name__ == "Sensor" and "Alerting" in obj.PropertiesList
    except Exception:
        return False


def _is_annotation_folder(obj):
    """mbd.py's Annotations group: its 3D annotations show under SolidWorks' Annotations folder."""
    try:
        return obj is not None and obj.TypeId == "App::DocumentObjectGroup" and obj.Label == "Annotations" \
            and not treefolders.is_folder(obj)
    except Exception:
        return False


def _is_equations(obj):
    try:
        from . import equations
        return equations.is_sheet(obj)
    except Exception:
        return False


DEPENDENT_GREY = "#8c8c8c"
_marked = {}


def _failed(obj):
    """The feature's last rebuild failed (SolidWorks puts a red X on its icon). The Equations folder
    too, while an equation is broken (equations.errors, from eqerr-fix01; absent before it lands)."""
    try:
        from . import importloss
        if importloss.incomplete(obj):
            return True
        if obj is not None and obj.TypeId in ("Sketcher::SketchObject", "PartDesign::Pad"):
            from . import capguard
            if capguard.paint_failure(obj):
                return True
        if obj is not None and obj.TypeId in ("PartDesign::Body", "PartDesign::Fillet", "App::FeaturePython"):
            from . import capguard
            if capguard.dependent_rim_error(obj):
                return True
        if obj is not None and _is_equations(obj):
            from . import equations
            if hasattr(equations, "errors"):
                from . import tickcache
                doc = obj.Document
                return bool(tickcache.get(("eq_errors", doc.Name, len(doc.Objects)), lambda: equations.errors(doc)))
        if obj is not None and obj.TypeId == "PartDesign::Draft":
            from .whatswrong import lost_draft
            if lost_draft(obj):
                return True
        if obj is not None and obj.TypeId in ("PartDesign::Pad", "PartDesign::Pocket"):
            from .contours import helper_of
            helper = helper_of(obj)     # hidden in the tree: its failure shows on the feature
            if helper is not None and "Invalid" in helper.State:
                return True
        if obj is None:
            return False
        if "Invalid" not in obj.State:
            from . import weattach
            from . import emptybody             # the face of a weldment under it is gone, or the body it copies
            return weattach.is_lost(obj) or bool(emptybody.stale(obj))
        from .whatswrong import _all_suppressed
        return not _redundant_only(obj) and not _all_suppressed(obj)
    except Exception:
        return False


def _redundant_only(obj):
    """A sketch whose only trouble is redundant relations: FreeCAD 1.1 calls it Invalid, SolidWorks warns
    (yellow triangle), as What's Wrong's Warning row and the Stop and Repair question say (fh256)."""
    try:
        return obj.TypeId == "Sketcher::SketchObject" and bool(obj.RedundantConstraints) and \
            not obj.ConflictingConstraints and not obj.MalformedConstraints
    except Exception:
        return False


def _any_failed(doc):
    """Some feature of the part failed: SolidWorks marks the part's own row too (asked per row
    while the tree paints: kept until the event loop runs)."""
    if doc is None:
        return False
    from . import tickcache
    try:
        return tickcache.get(("any_failed", doc.Name, len(doc.Objects)), lambda: _any_failed_now(doc))
    except Exception:
        return False


def _any_failed_now(doc):
    try:
        from .whatswrong import _all_suppressed, lost_draft
        from . import capguard
        from . import importloss
        if any(importloss.incomplete(o) for o in doc.Objects):
            return True
        if any(o.TypeId == "Sketcher::SketchObject" and capguard.paint_failure(o) for o in doc.Objects):
            return True
        from . import emptybody
        return any(("Invalid" in o.State and not _redundant_only(o) and not _all_suppressed(o)) or lost_draft(o)
                   or emptybody.stale(o)
                   for o in doc.Objects)
    except Exception:
        return False


def _warned(obj):
    """A sketch that solves but has redundant relations, or a sensor that alerts: SolidWorks' yellow
    warning triangle (on the Sensors folder too, while any sensor in it alerts; Refgeom evaluate pass 11-27)."""
    try:
        if obj is not None and _is_sensor(obj) and getattr(obj, "Alerting", False):
            return True
        return obj is not None and obj.TypeId == "Sketcher::SketchObject" and bool(obj.RedundantConstraints) \
            and ("Invalid" not in obj.State or _redundant_only(obj))
    except Exception:
        return False


def _any_warned(doc):
    if doc is None:
        return False
    from . import tickcache
    try:
        return tickcache.get(("any_warned", doc.Name, len(doc.Objects)),
                             lambda: any(_warned(o) for o in doc.Objects))
    except Exception:
        return False


def _suppressed(obj):
    """A suppressed feature (SolidWorks: its row greyed, icon and text)."""
    try:
        return obj is not None and bool(getattr(obj, "Suppressed", False))
    except Exception:
        return False


_greyed = {}


def _greyed_icon(icon, size=16):
    key = (icon.cacheKey(), size)
    done = _greyed.get(key)
    if done is None:
        if len(_greyed) > 300:
            _greyed.clear()
        im = icon.pixmap(size, size).toImage().convertToFormat(QtGui.QImage.Format_ARGB32)
        for y in range(im.height()):
            for x in range(im.width()):
                c = QtGui.QColor.fromRgba(im.pixel(x, y))
                if c.alpha():
                    g = int(0.299 * c.red() + 0.587 * c.green() + 0.114 * c.blue())
                    g = (g + 2 * 150) // 3            # SolidWorks' suppressed icon: washed-out grey
                    im.setPixelColor(x, y, QtGui.QColor(g, g, g, c.alpha()))
        done = QtGui.QIcon(QtGui.QPixmap.fromImage(im))
        _greyed[key] = done
    return done


def _grey_as_hidden(node, brush):
    """A part's own steps under a component: FreeCAD greys all but the last, as it hides them. In the part's own tree
    it does not, and SolidWorks shows them alike in both."""
    try:
        if not isinstance(brush, QtGui.QBrush) or \
                brush.color() != QtWidgets.QApplication.palette().color(QtGui.QPalette.Disabled, QtGui.QPalette.Text):
            return False
        comp = node.parent
        while comp is not None and (comp.obj is None or comp.obj.TypeId != "App::Link"):
            comp = comp.parent
        target = comp.obj.getLinkedObject(True) if comp is not None else None
        if target is None:
            return False
        label = sketchstatus.label_of(str(node.src.data(Qt.DisplayRole) or ""))
        return any(o.isDerivedFrom("PartDesign::Feature") and not _suppressed(o)
                   for o in target.Document.getObjectsByLabel(label))
    except Exception as err:
        _fw_log("fmtree.py:grey row", err)
        return False


def _held_back(obj):
    """Not rebuilt because a feature it is built on failed: SolidWorks greys it. (FreeCAD skips
    it and leaves its old state, so its state alone does not tell.) A feature that rebuilt past
    the failed one (rebuildretry.carry_on, as SolidWorks goes on) is not touched any more and
    is drawn as usual."""
    try:
        if obj is None or "Invalid" in obj.State or not _any_failed(obj.Document):
            return False
        if "Touched" not in obj.State:
            return False
        from . import tickcache
        return tickcache.get(("held_back", obj.Document.Name, obj.Name),
                             lambda: any(_failed(o) for o in obj.OutListRecursive))
    except Exception:
        return False


def _mark(node, depth=0):
    """'error', 'warning' or None for a row: SolidWorks marks a feature and every row it sits
    under (the feature a failed sketch belongs to, a folder, a body) with the worst mark below."""
    if node is None or depth > 12:
        return None
    if not node.link:
        if _failed(node.obj):
            return "error"
    worst = "warning" if (not node.link and _warned(node.obj)) else None
    if node.link:
        return worst
    for child in node.children:
        below = _mark(child, depth + 1)
        if below == "error":
            return "error"
        worst = worst or below
    return worst


def _error_tip(node):
    """The tooltip of a row with an error or a warning (its own, else the first one under it)."""
    try:
        from . import rebuilderrors
    except Exception:
        return ""
    if node is None or node.obj is None:
        return ""
    tip = rebuilderrors.tooltip(node.obj)
    if tip or node.link:
        return tip
    for child in node.children:
        below = _error_tip(child)
        if below:
            return "%s: %s" % (child.obj.Label, below) if child.obj is not None else below
    return ""


def _with_error_mark(icon, size=16, warning=False):
    """The icon with SolidWorks' red error X (or yellow warning triangle) at its lower left."""
    key = (icon.cacheKey(), warning)
    if key not in _marked:
        from .whatswrong import error_icon, warning_icon
        mark_icon = warning_icon if warning else error_icon
        pm = icon.pixmap(size, size)
        out = QtGui.QPixmap(pm.size())
        out.setDevicePixelRatio(pm.devicePixelRatio())
        out.fill(Qt.transparent)
        p = QtGui.QPainter(out)
        p.drawPixmap(0, 0, pm)
        mark = size * 0.6
        p.drawPixmap(QtCore.QRectF(0, size - mark, mark, mark).toRect(), mark_icon(int(mark)).pixmap(int(mark), int(mark)))
        p.end()
        if len(_marked) > 200:
            _marked.clear()
        _marked[key] = QtGui.QIcon(out)
    return _marked[key]


# --------------------------------------------------------------- Tree Display (fmmenu.TREE_DISPLAY)
_display = {"at": 0.0, "value": None}


def display():
    """Tree Display's ticks and FeatureManager > Show translated feature names (read every 0.5 s)."""
    import time
    now = time.monotonic()
    if _display["value"] is None or now - _display["at"] > 0.5:
        p = paths.params()
        try:
            from . import optionspages
            english = bool(optionspages.stored("FeatureManager", "Show translated feature names in FeatureManager tree",
                                               False))
        except Exception:
            english = False
        _display["value"] = {"names": p.GetBool("TreeShowNames", True),
                             "descriptions": p.GetBool("TreeShowDescriptions", False),
                             "components": p.GetBool("TreeComponentDescriptions", False),
                             "comment": p.GetBool("TreeCommentIndicator", True), "english": english}
        _display["at"] = now
    return _display["value"]


def display_text(obj, text):
    """A row's text as Tree Display says: the name, the description, or both; components with
    their description (Component Name and Description); the feature's own FreeCAD name after it
    when Show translated feature names is on."""
    d = display()
    try:
        desc = (obj.Label2 or "").strip()
    except Exception:
        desc = ""
    text = "" if text is None else str(text)
    component = obj.TypeId in ("App::Link", "App::LinkElement") or "AssemblyLink" in obj.TypeId
    if component and d["components"]:
        desc = component_description(obj) or desc
    if desc and (d["descriptions"] or (component and d["components"])):
        text = desc if not d["names"] and not component else "%s (%s)" % (text, desc)
    if d["english"] and obj.Name and obj.Name != obj.Label:
        text = "%s <%s>" % (text, obj.Name)
    return text


def component_description(obj):
    """Options > General > Custom property used as component description: that custom property of
    the component's own document."""
    try:
        from . import optionspages, customprops
        name = optionspages.stored("General", "Custom property used as component description", "Description")
        linked = obj.getLinkedObject(True)
        doc = linked.Document if linked is not None else None
        for n, _kind, value in customprops.read(doc):
            if n == name:
                return str(value)
    except Exception as _fw_err:
        _fw_log("fmtree.py:418", _fw_err)
    return ""


PATTERNS = ("PartDesign::LinearPattern", "PartDesign::PolarPattern", "PartDesign::MultiTransform",
            "PartDesign::Mirrored")


def pattern_tip(obj):
    """Options > Display > Display pattern information tooltips: a pattern row's instances and spacing."""
    if obj.TypeId not in PATTERNS:
        return ""
    try:
        from . import optionspages
        if not optionspages.stored("Display", "Display pattern information tooltips", True):
            return ""
    except Exception as _fw_err:
        _fw_log("fmtree.py:435", _fw_err)
    try:
        if obj.TypeId == "PartDesign::LinearPattern":
            n = int(obj.Occurrences)
            mode = str(getattr(obj, "Mode", "Extent"))
            if mode == "Spacing" and hasattr(obj, "Offset"):
                gap = obj.Offset.Value
            else:
                gap = obj.Length.Value / max(n - 1, 1)
            return "%s\nInstances: %d\nSpacing: %.4g mm" % (obj.Label, n, gap)
        if obj.TypeId == "PartDesign::PolarPattern":
            n = int(obj.Occurrences)
            return "%s\nInstances: %d\nAngle: %.4g deg" % (obj.Label, n, obj.Angle.Value)
        if obj.TypeId == "PartDesign::Mirrored":
            return "%s\nInstances: 2" % obj.Label
        return "%s\nPatterns: %d" % (obj.Label, len(getattr(obj, "Transformations", []) or []))
    except Exception:
        return ""


def _has_comment(obj):
    try:
        return bool((getattr(obj, "Comment", "") or "").strip())
    except Exception:
        return False


def _plain_tip(obj, tip):
    """FreeCAD 27.1's own tip of a row tells the object's type, the Python class behind it and its internal name: here a
    row's tip is its description, as before (known by the type and the name in it, in every language)."""
    try:
        if isinstance(tip, str) and obj.TypeId in tip and obj.Name in tip:
            return obj.Label2 or None
    except Exception as _fw_err:
        _fw_log("fmtree.py:plain tip", _fw_err)
    return tip


def comment_tip(obj):
    """tiptext-1127 (Menus): pointing at a commented item's row shows its comment, as in SolidWorks; a row of the
    Comments folder shows the whole comment its name cuts short."""
    try:
        target = getattr(obj, "Target", None) if obj.Name.startswith("Comment") else None
        for o in (obj, target):
            if o is not None and _has_comment(o):
                import html
                return "<qt>%s</qt>" % html.escape(o.Comment.strip()).replace("\n", "<br>")
    except Exception as _fw_err:
        _fw_log("fmtree.py:comment tip", _fw_err)
    return ""


_commented = {}


COMMENT_STATUSES = ("Description", "High Priority", "Low Priority", "Complete", "Reminder")
COMMENT_DEFAULTS = {"Description": "#FFFFC0", "High Priority": "#FFC0CB", "Low Priority": "#D3D3D3",
                    "Complete": "#C0FFC0", "Reminder": "#C0E0FF"}


def comment_color(obj):
    """The comment's status colour (Document Properties > Model Display > Comment background colors),
    or None for a plain comment."""
    status = str(getattr(obj, "CommentStatus", "") or "")
    if status not in COMMENT_DEFAULTS:
        return None
    try:
        from . import optionspages
        return str(optionspages.doc_value(obj.Document, "Model Display", status, COMMENT_DEFAULTS[status]))
    except Exception:
        return COMMENT_DEFAULTS[status]


def _with_comment_mark(icon, size=16, color=None):
    """Show Comment Indicator: a small yellow note at the icon's top right (its status colour once
    the comment has one)."""
    key = (icon.cacheKey(), color)
    if key not in _commented:
        pm = icon.pixmap(size, size)
        out = QtGui.QPixmap(pm.size())
        out.setDevicePixelRatio(pm.devicePixelRatio())
        out.fill(Qt.transparent)
        p = QtGui.QPainter(out)
        p.drawPixmap(0, 0, pm)
        w = size * 0.45
        r = QtCore.QRectF(size - w, 0, w, w * 0.8)
        p.setPen(QtGui.QPen(QtGui.QColor("#7a5c00"), 1))
        p.setBrush(QtGui.QColor(color or "#ffd84d"))
        p.drawRect(r)
        p.drawLine(QtCore.QPointF(r.left() + 1.5, r.top() + r.height() * 0.4),
                   QtCore.QPointF(r.right() - 1.5, r.top() + r.height() * 0.4))
        p.end()
        if len(_commented) > 200:
            _commented.clear()
        _commented[key] = QtGui.QIcon(out)
    return _commented[key]


_lifted_icons = {}


def _opaque(pixmap):
    """FreeCAD hands the tree the icons of hidden items (the default planes, a hidden sketch) at
    about a third of their opacity: on a dark pane even lifted ink stays unreadable there. SolidWorks
    draws those rows' icons like any other, so a faded icon gets its full opacity back."""
    image = pixmap.toImage().convertToFormat(QtGui.QImage.Format_ARGB32)
    top = 0
    for y in range(image.height()):
        for x in range(image.width()):
            top = max(top, image.pixelColor(x, y).alpha())
    if top == 0:
        return pixmap
    scale = 255.0 / top if top < 200 else 1.0
    for y in range(image.height()):
        for x in range(image.width()):
            c = image.pixelColor(x, y)
            if not c.alpha():
                continue
            c.setAlpha(min(255, int(round(c.alpha() * scale))))
            h, sat, light, a = c.getHslF()
            if sat < 0.30 and light < 0.62:
                # grey ink still near the pane's own grey (FreeCAD's faded copy): light grey
                c = QtGui.QColor.fromHslF(max(h, 0.0), sat, 0.62 + 0.3 * light, a)
            image.setPixelColor(x, y, c)
    out = QtGui.QPixmap.fromImage(image)
    out.setDevicePixelRatio(pixmap.devicePixelRatio())
    return out


def _dark_icon(icon, size=16):
    """Dark and AMOLED: the row's icon with its dark grey ink lifted (style.readable_pixmap), as the
    CommandManager's are. FreeCAD's tree hands its own icons over unchanged, so dark outlines (the
    default planes' parallelograms, #555052 at a third of full opacity on the #494949 pane) all but
    vanished. Light: as it is."""
    try:
        from . import style
        if icons.native_style() or not style.dark() or icon is None or icon.isNull():
            return icon
        key = (icon.cacheKey(), size, style.current_theme())
        done = _lifted_icons.get(key)
        if done is None:
            if len(_lifted_icons) > 500:
                _lifted_icons.clear()
            dpr = 1.0
            try:
                dpr = QtWidgets.QApplication.instance().devicePixelRatio()
            except Exception as _fw_err:
                _fw_log("fmtree.py:dpr", _fw_err)
            pm = style.readable_pixmap(icon, size, dpr=dpr)
            done = _lifted_icons[key] = QtGui.QIcon(_opaque(pm))
        return done
    except Exception as _fw_err:
        _fw_log("fmtree.py:dark-icon", _fw_err)
        return icon


def _folder_back(obj):
    try:
        if obj is None or not treefolders.is_folder(obj):
            return False
        from . import rollbackbar, tickcache
        return tickcache.get(("folder back", obj.Document.Name, obj.Name), lambda: rollbackbar.folder_back(obj))
    except Exception as _fw_err:
        _fw_log("fmtree.py:folder-back", _fw_err)
        return False


_grey_icons = {}


def _grey_icon(icon, size=16):
    """The icon as Qt greys a disabled row's."""
    key = (icon.cacheKey(), size)
    done = _grey_icons.get(key)
    if done is None:
        if len(_grey_icons) > 200:
            _grey_icons.clear()
        out = QtGui.QIcon()
        for side in (size, size * 2):
            out.addPixmap(icon.pixmap(side, side, QtGui.QIcon.Disabled), QtGui.QIcon.Normal)
        done = _grey_icons[key] = out
    return done


_shared_icons = {}


def _shared_sketch(obj):
    """A sketch more than one feature is made from (SolidWorks draws a hand under its icon)."""
    try:
        if obj is None or obj.TypeId != "Sketcher::SketchObject":
            return False
        from . import confirmdelete
        users = confirmdelete._feature_users(obj)
        return len([f for f in users if f.TypeId != "Sketcher::SketchObject"]) > 1
    except Exception:
        return False


def _with_shared_mark(icon, size=16):
    """SolidWorks' shared sketch icon: a small open hand at the bottom left, holding the sketch."""
    key = icon.cacheKey()
    if key not in _shared_icons:
        pm = icon.pixmap(size, size)
        out = QtGui.QPixmap(pm.size())
        out.setDevicePixelRatio(pm.devicePixelRatio())
        out.fill(Qt.transparent)
        p = QtGui.QPainter(out)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.drawPixmap(0, 0, pm)
        p.setPen(QtGui.QPen(QtGui.QColor("#5a3a10"), 0.8))
        p.setBrush(QtGui.QColor("#f2c48d"))
        # the palm, then four fingers and a thumb
        p.drawRoundedRect(QtCore.QRectF(0.5, size * 0.66, size * 0.42, size * 0.3), 1.5, 1.5)
        for i in range(4):
            x = 0.9 + i * size * 0.095
            p.drawRoundedRect(QtCore.QRectF(x, size * 0.5, size * 0.08, size * 0.2), 0.8, 0.8)
        p.drawRoundedRect(QtCore.QRectF(size * 0.4, size * 0.7, size * 0.16, size * 0.08), 0.8, 0.8)
        p.end()
        if len(_shared_icons) > 100:
            _shared_icons.clear()
        _shared_icons[key] = QtGui.QIcon(out)
    return _shared_icons[key]


def _tree_hover(obj):
    """Hidden planes and sketches outlined in the view while their row is hovered (treehover)."""
    try:
        from . import treehover
        treehover.hover(obj)
    except Exception as error:
        App.Console.PrintLog("FreeCAD: tree hover: %s\n" % error)


# --------------------------------------------------------------------------- the model
def _unfilled_component(node):
    obj = getattr(node, "obj", None)
    if obj is None or node.link or node.children or node.src is None:
        return False
    try:
        return obj.TypeId in ("App::Link", "App::LinkElement") or "AssemblyLink" in obj.TypeId
    except Exception:
        return False


_ROW = {}


def _row_size(text):
    """SolidWorks' row pitch: the text or icon height plus the tree's Item spacing (Options; the
    look sets 6, SolidWorks' 22 px rows at 9 pt), as FreeCAD's own tree does in its delegate."""
    key = "metrics"
    if key not in _ROW:
        try:
            spacing = App.ParamGet("User parameter:BaseApp/Preferences/TreeView").GetInt("ItemSpacing", 0)
        except Exception:
            spacing = 0
        fm = QtGui.QFontMetrics(QtWidgets.QApplication.font())
        _ROW[key] = (fm, max(16, fm.height()) + max(0, spacing))
        QtCore.QTimer.singleShot(2000, lambda: _ROW.pop(key, None))     # Options may change it
    fm, height = _ROW[key]
    return QtCore.QSize(16 + 6 + fm.horizontalAdvance(str(text or "")) + 8, height)


class Node:
    __slots__ = ("src", "parent", "children", "row", "text", "icon", "tip", "obj", "link", "number", "plane_suffix",
                 "far", "__weakref__")

    def __init__(self, parent=None, src=None, text=None, icon=None, tip=None, obj=None, link=False):
        self.parent, self.src, self.text, self.icon, self.tip = parent, src, text, icon, tip
        self.obj, self.link = obj, link
        self.far = None         # an assembly's tree: the feature of a part (in the part's own file) the row stands for
        self.plane_suffix = ""
        self.children = []
        self.row = 0
        self.number = 0

    def add(self, child):
        child.parent = self
        child.row = len(self.children)
        self.children.append(child)
        return child

    def key(self):
        """Labels from the part down: what stays open across rebuilds."""
        parts, node = [], self
        while node is not None and node.parent is not None:
            parts.append((node.text or "") if node.src is None else
                         ("link:" if node.link else "") + sketchstatus.label_of(str(node.src.data(Qt.DisplayRole) or "")))
            node = node.parent
        return tuple(reversed(parts))


# Roles Qt asks of every row on each paint that no FreeWorks layer over Model.data handles (they handle
# Display, Decoration, ToolTip and Foreground): a layer that starts handling one takes it out of here.
_PLAIN_ROLES = frozenset(int(r) if not hasattr(r, "value") else r.value for r in (
    Qt.FontRole, Qt.TextAlignmentRole, Qt.BackgroundRole, Qt.CheckStateRole, Qt.SizeHintRole,
    Qt.StatusTipRole, Qt.WhatsThisRole, Qt.AccessibleTextRole, Qt.AccessibleDescriptionRole))
_BASE_DATA = [None]      # Model.data as the class defines it, before anyone wraps it


def _guard_model(cls):
    """data(), flags() and the other model calls never raise (after a document closes too): an exception out of them takes FreeCAD down (PySide 6.8
    crashes reporting it). Others patch Model.data (the assembly tree), so the guard goes round
    whatever is there when a tree is made."""
    for name, empty in (("data", None), ("flags", Qt.NoItemFlags), ("rowCount", 0), ("columnCount", 1),
                        ("index", QtCore.QModelIndex()), ("parent", QtCore.QModelIndex()),
                        ("hasChildren", False), ("mimeData", None), ("canDropMimeData", False),
                        ("dropMimeData", False), ("setData", False)):
        fn = getattr(cls, name, None)
        if fn is None:
            continue
        if getattr(fn, "_fw_guard", False):
            continue

        if name == "data":
            def guarded(self, index, role=Qt.DisplayRole, _fn=fn):
                try:
                    if (role if type(role) is int else getattr(role, "value", role)) in _PLAIN_ROLES:
                        # roles no layer over Model.data changes (they all look at the text, icon,
                        # tooltip or colour): straight to the row's own value, past the wrapper chain
                        # (Qt asks every row for these on every paint)
                        return _BASE_DATA[0](self, index, role)
                    if self.__dict__.get("_fw_memo_on") and self.__dict__.get("_fw_asm") is False and index.isValid():
                        node = self.node(index)
                        if node is not None and node.src is not None:
                            memo = self._fw_memo_fresh()
                            slot = memo.get(id(node))
                            if slot is None:
                                if len(memo) > 5000:
                                    memo.clear()
                                slot = memo[id(node)] = {}
                            key = ("chain", role)
                            try:
                                return slot[key]
                            except KeyError:
                                value = slot[key] = _fn(self, index, role)
                                return value
                    return _fn(self, index, role)
                except Exception:
                    return None
        elif name == "flags":
            def guarded(self, index, _fn=fn):
                try:
                    if not index.isValid() or not self.__dict__.get("_fw_memo_on"):
                        return _fn(self, index)
                    node = self.node(index)
                    if node is None or node.src is None:
                        return _fn(self, index)
                    memo = self._fw_memo_fresh()
                    slot = memo.get(id(node))
                    if slot is None:
                        if len(memo) > 5000:
                            memo.clear()
                        slot = memo[id(node)] = {}
                    f = slot.get("flags")
                    if f is None:
                        f = slot["flags"] = _fn(self, index)
                    return f
                except Exception:
                    return Qt.NoItemFlags
        else:
            def guarded(self, *args, _fn=fn, _empty=empty):
                try:
                    return _fn(self, *args)
                except Exception:
                    return QtCore.QModelIndex() if isinstance(_empty, QtCore.QModelIndex) else _empty
        guarded._fw_guard = True
        setattr(cls, name, guarded)


# --------------------------------------------------------------- data() memo (perf 11-26, Round 3)
# A pick repaints the rows it shows, and every row asks data() for 7 roles each time (33,000 calls
# per 200 picks in a 400-solid part, about 90 us each). A pick changes only the selection look,
# which Qt draws from the selection model, so a row's answers are kept until something they are
# made from changes: a rebuild, any change of FreeCAD's rows, any document change or recompute,
# and a change of theme, palette or Tree Display option (_memo_token, read once per event pass).
_MEMO_MODELS = []      # weak references to the live models
_MEMO_OBSERVER = []


def _memo_token():
    try:
        from . import style
        theme = style.current_theme()
    except Exception:
        theme = None
    try:
        pal = QtWidgets.QApplication.palette().cacheKey()
    except Exception:
        pal = None
    try:
        shown = dict(display())
    except Exception:
        shown = None
    try:
        from . import rollbackbar
        back = rollbackbar.enabled()
    except Exception:
        back = None
    try:        # Model Display > comment colours: kept in doc.Meta, which sends no change (Options > OK)
        from . import optionspages
        doc = App.ActiveDocument
        notes = tuple(str(optionspages.doc_value(doc, "Model Display", s, c)) for s, c in COMMENT_DEFAULTS.items())
    except Exception:
        notes = None
    return (theme, pal, shown, back, notes)


_reference_epoch = 0


def _memo_forget_all(*args):
    global _reference_epoch
    _reference_epoch += 1
    for ref in list(_MEMO_MODELS):
        model = ref()
        if model is None:
            try:
                _MEMO_MODELS.remove(ref)
            except ValueError:
                pass
            continue
        try:
            model._fw_memo.clear()
        except Exception:
            pass


_row_highlight = None
_source_overlay = None


def _clear_source():
    global _source_overlay
    if _source_overlay is not None:
        _source_overlay.remove()
        _source_overlay = None


def _remember_highlight(obj, faces, source=None, row=None):
    global _row_highlight, _source_overlay
    _row_highlight = (obj.Document.Name, obj.Name, obj.Shape.hashCode(), frozenset(faces),
                      source.Name if source is not None else None, (row or source or obj).Name)
    _clear_source()
    if source is not None:
        return
    if obj.TypeId == "PartDesign::Mirrored" or getattr(obj, "SWStyleKind", None) == "Mirror":
        try:
            from . import mirrorpm
            _source_overlay = mirrorpm.source_highlight(obj, faces)
        except Exception as error:
            _fw_log("fmtree.py:mirror source", error)
    elif obj.TypeId == "PartDesign::PolarPattern" or getattr(obj, "SWStyleKind", None) == "CircularPattern":
        try:
            from . import patternpm
            _source_overlay = patternpm.circular_highlight(obj, faces)
        except Exception as error:
            _fw_log("fmtree.py:circular source", error)


def history_row(picks=None):
    """The earlier feature behind a single unchanged row click, never a manual pick."""
    mark = _row_highlight
    if not mark or mark[4] is None:
        return None
    if picks is None:
        from . import contextbar
        picks = contextbar.picks()
    if not picks or frozenset(n for o, n in picks) != mark[3]:
        return None
    tip = picks[0][0]
    if _key(tip) != mark[:2] or any(o is not tip for o, n in picks):
        return None
    return tip.Document.getObject(mark[4])


def highlighted_hole(selection=None):
    """Return a visible Hole row while its generated faces remain selected."""
    mark = _row_highlight
    if not mark or mark[4] is not None:
        return None
    if selection is None:
        selection = Gui.Selection.getSelectionEx()
    if len(selection) != 1:
        return None
    obj = selection[0].Object
    if (obj.TypeId == "PartDesign::Hole" and mark[:2] == _key(obj)
            and mark[3] == frozenset(selection[0].SubElementNames)):
        return obj
    return None


def highlighted_feature(selection):
    """The feature of the row clicked in the tree, while the faces that show it are the selection."""
    mark = _row_highlight
    if not mark or len(selection) != 1 or not mark[3]:
        return None
    obj = selection[0].Object
    if mark[:2] != _key(obj) or mark[3] != frozenset(selection[0].SubElementNames):
        return None
    return obj.Document.getObject(mark[5])


def is_rib_highlight(obj, subs):
    mark = _row_highlight
    if not mark or mark[:2] != (obj.Document.Name, obj.Name) or mark[3] != frozenset(subs):
        return False
    from . import rib
    return rib.is_rib(obj)


def is_draft_outline(obj, subs):
    """Recognize the original row selection even after an angle rebuild.

    A subsequent manual pick (even the very same edges) clears the mark.
    """
    mark = _row_highlight
    return bool(mark and obj.TypeId == "PartDesign::Draft"
                and mark[:2] == (obj.Document.Name, obj.Name) and mark[3] == frozenset(subs))


def _check_highlight(doc):
    """Face numbers may refer to entirely different walls after Undo or Redo."""
    mark = _row_highlight
    if mark is None or doc.Name != mark[0]:
        return

    def settled():
        if _row_highlight is not mark:
            return  # already cleared or the user made a different selection
        try:
            if App.ActiveDocument is None or App.ActiveDocument.Name != mark[0]:
                return
            obj = App.ActiveDocument.getObject(mark[1])
            # Undo can move the rollback bar without changing the hidden
            # feature's own shape. Its old face is no longer selectable.
            if obj is None or (obj.Visibility and obj.Shape.hashCode() == mark[2]):
                return
            picks = Gui.Selection.getSelectionEx()
            if (len(picks) == 1 and picks[0].Object is obj
                    and frozenset(picks[0].SubElementNames) == mark[3]):
                Gui.Selection.clearSelection()
        except Exception as error:
            _fw_log("fmtree.py:history highlight", error)

    QtCore.QTimer.singleShot(0, settled)


class _MemoObserver:
    """Any document change forgets every model's answers (cheap: one dict clear)."""

    def slotCreatedObject(self, obj):
        _memo_forget_all()

    def slotDeletedObject(self, obj):
        _memo_forget_all()
        if _source_overlay is not None:
            _clear_source()

    def slotChangedObject(self, obj, prop):
        _memo_forget_all()

    def slotRecomputedObject(self, obj):
        _memo_forget_all()

    def slotRecomputedDocument(self, doc):
        _memo_forget_all()
        if _row_highlight and _row_highlight[4] is not None:
            _check_highlight(doc)
        if _source_overlay is not None:
            _clear_source()

    def slotChangedDocument(self, doc, prop):
        _memo_forget_all()

    def slotUndoDocument(self, doc):
        _memo_forget_all()
        if _source_overlay is not None:
            _clear_source()
        _check_highlight(doc)

    def slotRedoDocument(self, doc):
        _memo_forget_all()
        if _source_overlay is not None:
            _clear_source()
        _check_highlight(doc)

    def slotDeletedDocument(self, doc):
        _memo_forget_all()
        if _source_overlay is not None:
            _clear_source()

    def slotActivateDocument(self, doc):
        _memo_forget_all()
        if _source_overlay is not None:
            _clear_source()


# fh268 (PERF-1127): FreeCAD lets the event loop run while a document rebuilds or opens, so the FeatureManager tree
# was painted again and again (every visible row, each time a feature finished) while the rows were still changing.
# SolidWorks' tree stays as it is until the rebuild is done. The tree's viewport is held (Qt keeps showing what it
# showed) from the start of a rebuild or open until no document is rebuilding or opening, then painted once.
_TREES = []          # weak references to the FeatureTree widgets
_HELD = []           # the viewports held now
_HOLD_TIMER = []


def _busy_docs():
    try:
        if getattr(App, "isRestoring", None) and App.isRestoring():
            return True
        return any(getattr(d, "Recomputing", False) or getattr(d, "Restoring", False)
                   for d in App.listDocuments().values())
    except Exception:
        return True


def _hold_trees():
    if _HELD:
        return
    for ref in list(_TREES):
        tree = ref()
        if tree is None or not alive(tree):
            continue
        try:
            vp = tree.viewport()
            if vp.isVisible() and vp.updatesEnabled():
                vp.setUpdatesEnabled(False)
                _HELD.append(vp)
        except Exception as _fw_err:
            _fw_log("fmtree.py:hold", _fw_err)
    if _HELD:
        if not _HOLD_TIMER:
            t = QtCore.QTimer()
            t.setInterval(250)
            t.timeout.connect(_release_when_done)
            _HOLD_TIMER.append(t)
        _HOLD_TIMER[0].start()


def _release_when_done():
    if _busy_docs():
        return
    if _HOLD_TIMER:
        _HOLD_TIMER[0].stop()
    held, _HELD[:] = list(_HELD), []
    for vp in held:
        try:
            if alive(vp):
                vp.setUpdatesEnabled(True)
                vp.update()
        except Exception as _fw_err:
            _fw_log("fmtree.py:release", _fw_err)


class _HoldObserver:
    def slotBeforeRecomputeDocument(self, doc):
        _hold_trees()

    def slotStartRestoreDocument(self, doc):
        _hold_trees()

    def slotRecomputedDocument(self, doc):
        QtCore.QTimer.singleShot(0, _release_when_done)

    def slotFinishRestoreDocument(self, doc):
        QtCore.QTimer.singleShot(0, _release_when_done)

    def slotDeletedDocument(self, doc):
        QtCore.QTimer.singleShot(0, _release_when_done)


def _own_icons(doc):
    """FreeCAD makes the rows of a file before our features have their view back, and shows a blue box for each one that has
    a shape of its own (End Cap, 3D Sketch ...). Their own icon comes with this; the file is not changed by it."""
    for obj in doc.Objects:
        try:
            view = obj.ViewObject
            if view is not None and "Python" in view.TypeId and hasattr(getattr(view, "Proxy", None), "getIcon"):
                view.signalChangeIcon()
        except Exception as _fw_err:
            _fw_log("fmtree.py:own icons", _fw_err)


_HOLD_OBSERVER = []


def _hold_watch(tree):
    import weakref
    try:
        _TREES.append(weakref.ref(tree))
    except TypeError:
        return
    if not _HOLD_OBSERVER:
        try:
            observer = _HoldObserver()
            App.addDocumentObserver(observer)
            _HOLD_OBSERVER.append(observer)
            from . import restorehook
            restorehook.on_restored(_own_icons)
        except Exception as _fw_err:
            _fw_log("fmtree.py:hold-observer", _fw_err)


def _memo_watch(model):
    import weakref
    try:
        _MEMO_MODELS.append(weakref.ref(model))
    except TypeError:
        return False
    if not _MEMO_OBSERVER:
        try:
            observer = _MemoObserver()
            App.addDocumentObserver(observer)
            _MEMO_OBSERVER.append(observer)
        except Exception as _fw_err:
            _fw_log("fmtree.py:memo-observer", _fw_err)
            return False
    return True


HIDE_HELPERS = "TreeHideRebuildHelpers"


def rebuild_helpers(doc):
    """Names of the objects a SLDPRT feature-tree rebuild made only to build SolidWorks features
    (mirror planes, pattern directions and axes, placement and profile sketches): the rebuild lists
    them in the document's Meta "FwTreeHelpers" (rebuild_api.mark_tree_helpers). With
    Mod/FreeWorks TreeHideRebuildHelpers on (off by default) the tree leaves them out, so an opened
    part shows SolidWorks' rows only. Nothing is renamed: the native save writers find them by name."""
    try:
        if doc is None or not paths.params().GetBool(HIDE_HELPERS, False):
            return frozenset()
        text = (getattr(doc, "Meta", None) or {}).get("FwTreeHelpers", "")
    except Exception as _fw_err:
        _fw_log("fmtree.py:rebuild_helpers", _fw_err)
        return frozenset()
    return frozenset(n for n in text.split(",") if n)


class Model(QtCore.QAbstractItemModel):
    rebuilt = QtCore.Signal()

    def __init__(self, tree, parent=None):
        super().__init__(parent)
        _guard_model(type(self))
        self.tree = tree
        self.src = tree.model()
        self.root = Node()
        # Rows carry a number, not the node itself: Qt keeps indexes (selection, current row,
        # hover) past a rebuild, and a node pointer in one of them would point at a freed node
        # (an access violation in shiboken). A stale number finds nothing.
        self.ids = {}             # row number -> node, for this build
        self.serial = 0
        self.by_id = {}           # FreeCAD row (internal id) -> [nodes]
        self.part = None          # the part's node
        self.flat = None          # the body whose rows sit under the part, else None
        self.doc = None
        self.icons = {name: _glyph(draw) for name, draw, _tip in VIRTUAL + (NO_MATERIAL,)}
        self.timer = QtCore.QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(SOON)
        self.timer.timeout.connect(self._due)
        self.src.rowsInserted.connect(self.soon)
        self.src.rowsRemoved.connect(self.soon)
        self.src.rowsMoved.connect(self.soon)
        self.src.layoutChanged.connect(self.soon)
        self.src.modelReset.connect(self.soon)
        self.src.dataChanged.connect(self._data)
        self._fw_memo = {}
        self._fw_memo_tok = None
        self._fw_memo_on = _memo_watch(self)      # no observer: no memo (answers could go stale)
        for _signal in (self.layoutChanged, self.modelReset, self.rowsInserted,
                        self.rowsRemoved, self.rowsMoved):
            _signal.connect(self._fw_forget)
        self.dataChanged.connect(self._fw_changed)
        self.rebuild()

    def disconnect_source(self):
        for signal, slot in ((self.src.rowsInserted, self.soon), (self.src.rowsRemoved, self.soon),
                             (self.src.rowsMoved, self.soon), (self.src.layoutChanged, self.soon),
                             (self.src.modelReset, self.soon), (self.src.dataChanged, self._data)):
            try:
                signal.disconnect(slot)
            except Exception as _fw_err:
                _fw_log("fmtree.py:695", _fw_err)
        self.timer.stop()

    def soon(self, *args):
        from . import teardown as _fw_td
        if _fw_td.closing():
            return          # quitguard r2 G5: modelReset as FreeCAD quits; the rebuild timer stays stopped
        self.timer.start()

    def _due(self):
        """Not in the middle of a rebuild of the model: some rows measure shapes (an assembly's holes), and FreeCAD 27.1
        stands still for good when a cut or a common is started there. The rows come as soon as it is over."""
        from . import safetimer
        if safetimer.rebuilding():
            self.timer.start()
        else:
            self.rebuild()

    # ------------------------------------------------------------------ building
    def rebuild(self):
        self.timer.stop()
        self.beginResetModel()
        self._fw_forget()
        self.ids = {}
        try:
            _doc = App.ActiveDocument
            _LABEL_INDEX[:] = [_doc, _label_index(_doc) if _doc is not None else None]
        except Exception:
            _LABEL_INDEX[:] = [None, None]
        _ROW_OBJECTS[0] = {}
        try:
            self._build()
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: feature tree: %s\n" % error)
            self.root, self.by_id, self.part, self.flat = Node(), {}, None, None
            self.ids = {}
        finally:
            _LABEL_INDEX[:] = [None, None]
            _ROW_OBJECTS[0] = None
        self.endResetModel()
        self.rebuilt.emit()

    def _fw_annotation_views(self, folder, index, doc):
        """SolidWorks' Annotations folder: each 3D annotation under its annotation view (Notes Area, *Front,
        *Top, ...; Unassigned Items), the views in SolidWorks' order, an inserted view shown when empty too."""
        try:
            from . import treevirtual
            views = {name: [] for name in treevirtual.inserted_views(doc)}
            loose = []
            for child in self._children(index):
                name = treevirtual.view_of(_object(doc, child.data(Qt.DisplayRole)))
                (loose.append(child) if name is None else views.setdefault(name, []).append(child))
            for name in sorted(views, key=treevirtual.view_key):
                node = folder.add(Node(text=name, icon=self.icons["Annotations"],
                                       tip="Annotation view: %d annotation(s)" % len(views[name])))
                for child in views[name]:
                    self._mirror(node, child, doc)
            for child in loose:
                self._mirror(folder, child, doc)
        except Exception as _fw_err:
            _fw_log("fmtree.py:annotation-views", _fw_err)
            for child in self._children(index):
                self._mirror(folder, child, doc)

    def _mirror(self, parent, index, doc, link=False, deep=True):
        obj, far = row_object(index, doc) if getattr(self, "_fw_asm", False) else \
            _object(doc, index.data(Qt.DisplayRole)), None
        if obj is not None and obj.Document is not doc:
            obj, far = None, obj
        node = parent.add(Node(src=QtCore.QPersistentModelIndex(index), link=link, obj=obj))
        node.far = far
        self.by_id.setdefault(index.internalId(), []).append(node)
        if deep and not link:
            for child in self._children(index):
                self._mirror(node, child, doc)
            try:    # fwsketch hook (fix64): a sketch's blocks as rows under it, as SolidWorks
                from . import sketchblocktree
                sketchblocktree.add_rows(self, node, Node)
            except Exception as _fw_err:
                _fw_log("fmtree.py:726", _fw_err)
            try:    # a drawing view's model and its tree under the view row (drawviewtree, on by default)
                from . import drawviewtree
                drawviewtree.add_rows(self, node, Node)
            except Exception as _fw_err:
                _fw_log("fmtree.py:drawviewtree", _fw_err)
        return node

    def _bodies_to_items(self, cut_node, solid, doc):
        """Each cut list item row gets its bodies' rows (from the Solid Bodies folder) when FreeCAD shows none."""
        rows = {}
        for i, _o in solid:
            for child in self._children(i):
                o = _object(doc, child.data(Qt.DisplayRole))
                if o is not None:     # a Solid Bodies row names its FreeCAD Body in Body (multibody.py)
                    key = getattr(o, "Body", None)
                    rows.setdefault(key if isinstance(key, str) and key else o.Name, []).append(child)
        for item in cut_node.children:
            o = item.obj
            if o is None or item.children:
                continue
            body = getattr(o, "Body", None)
            wanted = list(getattr(o, "Bodies", []) or []) or ([body] if body is not None else [])
            for b in wanted:
                for child in rows.get(getattr(b, "Name", ""), []):
                    self._mirror(item, child, doc)

    def _children(self, index):
        """FreeCAD's rows under index, without the ones it hides (ShowInTree off). A hidden Selected
        Contours helper (contours.py) gives its rows instead: the feature shows its sketch, as in
        SolidWorks."""
        out = []
        drawing = _drawing_doc(self.doc or App.ActiveDocument)
        helpers = rebuild_helpers(self.doc or App.ActiveDocument)
        for row in range(self.src.rowCount(index)):
            child = self.src.index(row, 0, index)
            if helpers and not self.tree.isRowHidden(row, index):
                o = _object(self.doc or App.ActiveDocument, child.data(Qt.DisplayRole))
                if o is not None and getattr(o, "Name", None) in helpers:
                    out += self._children(child)    # a rebuild helper: SolidWorks has no such row
                    continue
            if not self.tree.isRowHidden(row, index):
                if drawing and _drawing_annotation(_object(self.doc or App.ActiveDocument,
                                                           child.data(Qt.DisplayRole))):
                    continue        # SolidWorks' drawing tree lists no dimensions, notes or symbols
                if "\u200b" in str(child.data(Qt.DisplayRole) or "") and getattr(_object(
                        self.doc or App.ActiveDocument, child.data(Qt.DisplayRole)), "TypeId", "") == \
                        "PartDesign::FeatureBase":
                    continue        # a knitted solid's base row (surfacepms.solid_into_body): SolidWorks
                                    # lists only Surface-Knit1; FreeCAD's tree shows the row again on refill
                out.append(child)
                continue
            try:
                o = _object(self.doc or App.ActiveDocument, child.data(Qt.DisplayRole))
                from . import contours
                if o is not None and contours.is_helper(o):
                    out += self._children(child)
            except Exception as _fw_err:
                _fw_log("fmtree.py:764", _fw_err)
        return out

    def _shared_sketches(self, top):
        """SolidWorks shows a shared sketch under every feature made from it (FreeCAD's tree only
        under the first): the others get a row that stands for the same sketch."""
        try:
            from . import contours
        except Exception:
            return
        sketch_nodes = {}
        self.shared = set()

        def walk(node):
            for c in node.children:
                if c.obj is not None and c.obj.TypeId == "Sketcher::SketchObject" and c.src is not None \
                        and not c.link:
                    sketch_nodes.setdefault(c.obj.Name, c)
                    if _shared_sketch(c.obj):
                        self.shared.add(c.obj.Name)
                walk(c)
        walk(top)

        def add(node):
            for c in list(node.children):
                o = c.obj
                if o is not None and not c.link and o.TypeId in contours.TYPES:
                    try:
                        sk = contours.sketch_of(o)
                    except Exception:
                        sk = None
                    have = sk is not None and any(x.obj is sk for x in c.children)
                    seen = sketch_nodes.get(sk.Name) if sk is not None else None
                    if sk is not None and not have and seen is not None and seen.src is not None:
                        row = Node(src=seen.src, obj=sk, link=True)
                        c.children.insert(0, row)
                        row.parent = c
                        for i, x in enumerate(c.children):
                            x.row = i
                        self.by_id.setdefault(QtCore.QModelIndex(seen.src).internalId(), []).append(row)
                add(c)
        add(top)

    def _doc_row(self, doc):
        """FreeCAD's tree row of the active document. A drawing named after its model (Draw1 becomes Bracket)
        shares the part's label, so among rows with the same label take the one whose rows are this
        document's objects, not the first one (the part's tree showed in the drawing's window)."""
        same = [i for i in self._children(QtCore.QModelIndex()) if i.data(Qt.DisplayRole) == doc.Label]
        if len(same) < 2:
            return same[0] if same else None
        names = {o.Name for o in doc.Objects}

        def mine(i):
            hits = 0
            for c in self._children(i):
                o = _object(doc, c.data(Qt.DisplayRole))
                if o is None or o.Name not in names or o.Document is not doc:
                    return -1
                hits += 1
            return hits
        scored = [(mine(i), n) for n, i in enumerate(same)]
        best = max(scored, key=lambda t: (t[0], -t[1]))
        if best[0] < 0:
            twins = [d for d in App.listDocuments().values() if d.Label == doc.Label]
            at = twins.index(doc) if doc in twins else 0
            return same[min(at, len(same) - 1)]
        return same[best[1]]

    def _build(self):
        self.root, self.by_id, self.part, self.flat = Node(), {}, None, None
        self.ids = {}
        doc = self.doc = App.ActiveDocument
        if doc is None:
            return
        part_index = self._doc_row(doc)
        if part_index is None:
            return
        part = self.part = self.root.add(Node(src=QtCore.QPersistentModelIndex(part_index), obj=None))
        self.by_id.setdefault(part_index.internalId(), []).append(part)
        rows = [(i, _object(doc, i.data(Qt.DisplayRole))) for i in self._children(part_index)]
        bodies = [(i, o) for i, o in rows if o is not None and o.TypeId == BODY]
        flat = bodies[0] if len(bodies) == 1 else None
        self.flat = flat[1] if flat else None
        # a drawing's tree is Draw1, Annotations, Sheet1 in SolidWorks: no History, Sensors or Material rows
        drawing = not bodies and any(o is not None and o.TypeId == "TechDraw::DrawPage" for _i, o in rows)
        history = Node(text="History", icon=self.icons["History"], tip=VIRTUAL[0][2])
        if not drawing:
            part.add(history)
        folders = {}
        for name, _draw, tip in VIRTUAL[1:]:
            node = Node(text=name, icon=self.icons[name], tip=tip)
            if not drawing:          # a drawing has its own Annotations row: no virtual folders
                part.add(node)
            folders[name] = node
        # SolidWorks' Sensors and Annotations folders hold the part's sensors and 3D annotations
        inside = set()
        for i, o in rows:
            if _is_sensor(o):
                self._mirror(folders["Sensors"], i, doc)
                inside.add(o.Name)
            elif _is_annotation_folder(o):
                self._fw_annotation_views(folders["Annotations"], i, doc)
                inside.add(o.Name)
        if inside:
            rows = [(i, o) for i, o in rows if o is None or o.Name not in inside]
        for name, node in folders.items():
            n = len(node.children)
            if name == "Annotations":       # its annotation views count by what is in them
                n = sum(len(c.children) if c.src is None else 1 for c in node.children)
            node.tip = ("%d %s" % (n, "sensor(s)" if name == "Sensors" else "annotation(s)")) if n else \
                dict((v[0], v[2]) for v in VIRTUAL)[name]
        # SolidWorks' order under Annotations: the body folders, Equations, then Material
        firsts = [(i, o) for i, o in rows if o is not None and (_is_folder(o) or _is_material(o) or _is_equations(o)
                                                                or _is_top_folder(o) or _is_cut_list(o))]
        firsts.sort(key=lambda r: _top_order(r[1]) if _is_top_folder(r[1]) else
                    -0.75 if _is_surface_folder(r[1]) else -0.5 if _is_cut_list(r[1]) else
                    0 if _is_folder(r[1]) else 1 if _is_equations(r[1]) else 2)
        # SolidWorks lists a weldment's or sheet metal part's bodies only under Cut list (each body inside its
        # item): the Solid Bodies folder row is left out and its body rows go under the items instead
        cut = [(i, o) for i, o in firsts if _is_cut_list(o)]
        solid = [(i, o) for i, o in firsts if _is_folder(o) and not _is_surface_folder(o)]
        skipped = solid if cut else []
        if skipped:
            firsts = [r for r in firsts if r not in solid]
        for i, o in firsts:
            node = self._mirror(part, i, doc)
            if (i, o) in cut and solid:
                self._bodies_to_items(node, solid, doc)
        if not drawing and not _review(doc) and not any(_is_material(o) for i, o in firsts):
            name, _draw, tip = NO_MATERIAL
            part.add(Node(text=name, icon=self.icons[name], tip=tip))
        features = []
        leads = [(i, o) for i, o in rows if flat is not None and _is_lead(o)]
        leads.sort(key=lambda r: 0 if _is_com(r[1]) else 1)       # Center of Mass first, just below Origin
        if flat is not None:
            features = self._lay_out_body(part, flat[0], flat[1], doc, leads)
        folder_rows = {o.Name: i for i, o in rows if treefolders.is_folder(o)}
        body_nodes = []
        for i, o in rows:
            if (i, o) in firsts or (i, o) in skipped or (flat is not None and o is flat[1]) or (o is not None and o.Name in folder_rows) \
                    or (i, o) in leads:
                continue
            node = self._mirror(part, i, doc)
            if o is not None and o.TypeId == BODY:
                features += [c for c in node.children]
                body_nodes.append(node)
        self._creation_order(part, doc)          # surfaceorder-1127
        # SolidWorks' folders: their features under them (treefolders)
        placed = set()
        if folder_rows:
            def folder_node(folder):
                node = Node(src=QtCore.QPersistentModelIndex(folder_rows[folder.Name]), obj=folder)
                self.by_id.setdefault(folder_rows[folder.Name].internalId(), []).append(node)
                return node
            for parent in ([part] if flat is not None else []) + body_nodes:
                placed.update(f.Name for f in treefolders.regroup(parent, folder_node) if f is not None)
            for name, i in folder_rows.items():
                if name not in placed:
                    self._mirror(part, i, doc, deep=False)
        # History: the latest solid features, newest first
        solids = []
        for node in features:
            o = node.obj
            if o is not None and o.isDerivedFrom("PartDesign::Feature") and o.TypeId != BODY:
                solids.append(node)
        for node in list(reversed(solids))[:HISTORY_SIZE]:
            index = QtCore.QModelIndex(node.src)
            if index.isValid():
                self._mirror(history, index, doc, link=True)
        self._tree_items(part)
        self._flat_folder(part)
        self._shared_sketches(part)
        self._hole_rows(part)

    def _hole_rows(self, part):
        """SolidWorks shows a Hole Wizard hole as one feature: its Hole Options feature (near/far side
        countersinks, holeoptions.py) gets no row of its own (a pick on it shows the hole's row), and the
        Cosmetic Threads the wizard put on it sit under the hole, after its sketch (holespec.threads_of)."""
        try:
            from . import holeoptions
            kind = holeoptions.HOLE_OPTIONS.internal
        except Exception:
            return

        def options_hole(o):
            return getattr(o, "Hole", None) if getattr(o, "SWStyleKind", "") == kind else None

        def thread_hole(o):
            try:
                if "SizeFor" not in o.PropertiesList or "Edge" not in o.PropertiesList:
                    return None
                for each in o.Edge:
                    link = each[0]
                    if getattr(link, "TypeId", "") == "PartDesign::Hole":
                        return link
                    h = options_hole(link)
                    if h is not None:
                        return h
            except Exception as _fw_err:
                _fw_log("fmtree.py:hole_rows", _fw_err)
            return None

        def walk(node):
            kids = node.children
            holes = {k.obj.Name: k for k in kids if k.obj is not None and not k.link
                     and getattr(k.obj, "TypeId", "") == "PartDesign::Hole"}
            if holes or any(k.link for k in kids):
                keep, moved = [], []
                for k in kids:
                    o = k.obj
                    h = None if o is None else (options_hole(o) or thread_hole(o))
                    if h is None:
                        keep.append(k)
                    elif k.link:
                        self._forget(k)         # History: the hole stands for them (SolidWorks)
                    elif h.Name not in holes:
                        keep.append(k)
                    elif options_hole(o) is not None:
                        self._forget(k)         # no row: its picks show the hole's row
                        if k.src is not None:
                            self.by_id.setdefault(k.src.internalId(), []).append(holes[h.Name])
                    else:
                        moved.append((holes[h.Name], k))
                if len(keep) != len(kids):
                    node.children = []
                    for k in keep:
                        node.add(k)
                    for hole, k in moved:
                        hole.add(k)
            for k in node.children:
                walk(k)
        try:
            walk(part)
        except Exception as _fw_err:
            _fw_log("fmtree.py:hole_rows", _fw_err)

    @staticmethod
    def _creation_order(part, doc):
        """surfaceorder-1127: SolidWorks lists every feature in creation order. The body's features come first and
        the document-level ones (surface features) after them, so the rows after the Origin row are put in the
        order the document made them; a row without an object (a plain row) stays after the one before it.
        Not sorted: Center of Mass and the Sheet-Metal folder stay right after Origin, and a sheet metal part's flat
        pattern, made with its first feature, stays last. The Weldment row is sorted like a feature."""
        try:
            kids = part.children
            start = max((n for n, k in enumerate(kids) if k.obj is not None and k.obj.TypeId == ORIGIN), default=-1)
            tail = kids[start + 1:]
            if len(tail) < 2 or not any(k.obj is not None and not k.obj.isDerivedFrom("PartDesign::Feature")
                                        and k.obj.TypeId not in (BODY, ORIGIN) for k in tail):
                return
            from .smflatten import is_flat_pattern
            order = _built_order(doc, [k.obj for k in tail if k.obj is not None])
            lead = [k for k in tail if _is_lead(k.obj) and "SWWeldment" not in k.obj.PropertiesList]
            flat = [k for k in tail if k.obj is not None and is_flat_pattern(k.obj)]
            keyed, last = [], -1
            for k in tail:
                if k in lead or k in flat:
                    continue
                if k.obj is not None and k.obj.Name in order:
                    last = order[k.obj.Name]
                keyed.append((last, len(keyed), k))
            keyed.sort(key=lambda t: (t[0], t[1]))
            new = lead + [k for _a, _b, k in keyed] + flat
            if new == tail:
                return
            part.children[start + 1:] = new
            for row, k in enumerate(part.children):
                k.row = row
        except Exception as _fw_err:
            _fw_log("fmtree.py:creation_order", _fw_err)

    def _flat_folder(self, part):
        """SolidWorks keeps a sheet metal part's Flat-Pattern1 inside a Flat-Pattern folder row."""
        try:
            from . import smflatten
            flats = [n for n in part.children if n.obj is not None and smflatten.is_flat_pattern(n.obj)]
        except Exception:
            return
        if not flats:
            return
        box = Node(text="Flat-Pattern", icon=_drawn_folder("FW_Tree_FlatPattern") or QtGui.QIcon(":/icons/folder.svg"),
                   tip="The part's flat pattern")
        at = part.children.index(flats[0])
        rest = [n for n in part.children if n not in flats]
        part.children = []
        for n in rest[:at] + [box] + rest[at:]:
            part.add(n)
        for n in flats:
            box.add(n)

    def _tree_items(self, part):
        """Options > FeatureManager > Hide/show tree items (and the tree's Hide/Show Tree Items box):
        Show keeps a row, Hide takes it out, Automatic shows it only when it holds something."""
        try:
            from . import fmmenu
            defaults = dict(fmmenu.TREE_ITEMS)
        except Exception:
            return
        keep = []
        for node in part.children:
            name = _tree_item_name(node)
            state = paths.params().GetString("TreeItem." + name, defaults.get(name, "Automatic")) if name else "Show"
            if state == "Hide" or (state == "Automatic" and _empty_row(node)):
                self._forget(node)
                continue
            keep.append(node)
        if len(keep) != len(part.children):
            part.children = []
            for node in keep:
                part.add(node)

    def _forget(self, node):
        for child in node.children:
            self._forget(child)
        if node.src is not None:
            nodes = self.by_id.get(node.src.internalId())
            if nodes and node in nodes:
                nodes.remove(node)

    def _lay_out_body(self, part, body_index, body, doc, leads=()):
        """The body's rows under the part: the planes out of Origin, then Origin, then the leads
        (Sheet-Metal, Weldment), then the features. Returns the feature nodes."""
        origin = getattr(body, "Origin", None)
        pairs = _same_named_planes(body, origin)
        roles = {}
        for feature in getattr(origin, "OriginFeatures", None) or []:
            roles[feature.Name] = getattr(feature, "Role", "")
        features = []
        for index in self._children(body_index):
            obj = _object(doc, index.data(Qt.DisplayRole))
            if obj is not None and obj.TypeId == ORIGIN:
                kids = []
                for i in self._children(index):
                    label = i.data(Qt.DisplayRole)
                    pair = pairs.get(label)
                    kids.append((i, pair[0] if pair else _object(doc, label)))
                planes = {roles.get(o.Name): i for i, o in kids if o is not None and roles.get(o.Name) in PLANES}
                for role in PLANES:
                    if role in planes:
                        plane = self._mirror(part, planes[role], doc)
                        pair = pairs.get(planes[role].data(Qt.DisplayRole))
                        if pair:
                            plane.obj = pair[0]
                            plane.plane_suffix = " (Origin)"
                # SolidWorks' Origin row has no rows under it (look audit AC6): the planes are listed
                # above, the origin point is the row itself, and the axes stay pickable in the view
                self._mirror(part, index, doc, deep=False)
                for i, _o in leads:
                    self._mirror(part, i, doc)
                leads = ()
            else:
                flat = self._flat_view()
                if flat:
                    for child in self._children(index):
                        self._mirror(part, child, doc)
                feature = self._mirror(part, index, doc, deep=not flat)
                pair = pairs.get(index.data(Qt.DisplayRole)) if pairs else None
                if pair:
                    feature.obj = pair[1]
                    feature.plane_suffix = " (Datum)"
                features.append(feature)
        for i, _o in leads:             # a body without Origin: they still show
            self._mirror(part, i, doc)
        return features

    @staticmethod
    def _flat_view():
        try:
            return paths.params().GetBool("TreeFlat", False)
        except Exception:
            return False

    # ------------------------------------------------------------------ the model's interface
    def _number(self, node):
        self.serial += 1
        self.ids[self.serial] = node
        return self.serial

    def _create(self, row, node):
        number = getattr(node, "number", 0)
        if not number or self.ids.get(number) is not node:
            number = node.number = self._number(node)
        return self.createIndex(row, 0, number)

    def node(self, index):
        """The node behind a row here; the root for no row, None for a row of an earlier build."""
        if not index.isValid():
            return self.root
        if index.model() is not self:
            return None
        return self.ids.get(index.internalId())

    def source(self, index):
        """FreeCAD's row behind a row here, else an invalid index."""
        node = self.node(index) if index.isValid() else None
        if node is None or node.src is None:
            return QtCore.QModelIndex()
        return QtCore.QModelIndex(node.src)

    def index_of(self, node):
        if node is None or node.parent is None:
            return QtCore.QModelIndex()
        return self._create(node.row, node)

    def index(self, row, column, parent=QtCore.QModelIndex()):
        node = self.node(parent)
        if node is None or column != 0 or row < 0 or row >= len(node.children):
            return QtCore.QModelIndex()
        return self._create(row, node.children[row])

    def parent(self, index=QtCore.QModelIndex()):
        if not index.isValid():
            return QtCore.QModelIndex()
        node = self.node(index)
        return self.index_of(node.parent) if node is not None else QtCore.QModelIndex()

    def hasChildren(self, parent=QtCore.QModelIndex()):
        """A component lists its part's features in SolidWorks; FreeCAD fills a link's rows only
        when its own row is opened, so the arrow shows before the rows exist (_fill_component)."""
        if parent.isValid() and parent.column() != 0:
            return False
        node = self.node(parent)
        if node is None:
            return False
        return bool(node.children) or _unfilled_component(node)

    def rowCount(self, parent=QtCore.QModelIndex()):
        if parent.isValid() and parent.column() != 0:
            return 0
        node = self.node(parent)
        return len(node.children) if node is not None else 0

    def columnCount(self, parent=QtCore.QModelIndex()):
        return 1

    def data(self, index, role=Qt.DisplayRole):
        node = self.node(index) if index.isValid() else None
        if node is None or node.src is None or not self.__dict__.get("_fw_memo_on"):
            return self._fw_data_now(index, role)        # a virtual row: its own fields, nothing to keep
        memo = self._fw_memo_fresh()
        slot = memo.get(id(node))
        if slot is None:
            if len(memo) > 5000:
                memo.clear()
            slot = memo[id(node)] = {}
        try:
            return slot[role]
        except KeyError:
            pass
        value = slot[role] = self._fw_data_now(index, role)
        return value

    def _fw_data_now(self, index, role=Qt.DisplayRole):
        node = self.node(index) if index.isValid() else None
        if node is None:
            return None
        if role == Qt.SizeHintRole:
            return _row_size(self.data(index, Qt.DisplayRole))
        if node.src is not None:
            src = QtCore.QModelIndex(node.src)
            value = src.data(role) if src.isValid() else None
            if role == Qt.ToolTipRole and value and node.obj is not None:
                value = _plain_tip(node.obj, value)
            if node.obj is not None and getattr(node.obj, "SWAnnotationsFolder", False):
                # a drawing's Annotations folder: the A glyph and plain text, as SolidWorks (not a hidden object)
                if role == Qt.DecorationRole:
                    return self.icons["Annotations"]
                if role == Qt.ForegroundRole:
                    return None
            if role == Qt.EditRole and getattr(node.obj, "TypeId", "") == "Sketcher::SketchObject":
                return node.obj.Label       # the rename box holds the name only, no "(-) " in front that would stay in it
            if role == Qt.DisplayRole and node.obj is not None and node is not self.part:
                return display_text(node.obj, value) + node.plane_suffix
            if role == Qt.ToolTipRole and node.obj is not None and node is not self.part:
                tip = _error_tip(node) or pattern_tip(node.obj) or comment_tip(node.obj)
                if tip:
                    return tip
            if role == Qt.DecorationRole and node.obj is not None and not node.link:
                own = _folder_icon(node.obj)
                chosen = own if own is not None else icons.object_icon(node.obj)
                if chosen is not None:
                    value = chosen
            if role == Qt.DecorationRole and isinstance(value, QtGui.QPixmap):
                value = QtGui.QIcon(value)
            if role in (Qt.DecorationRole, Qt.ForegroundRole) and _folder_back(node.obj):
                # a folder whose features are all rolled back: grey, as every row under the bar (SolidWorks)
                if role == Qt.ForegroundRole:
                    return QtGui.QBrush(QtWidgets.QApplication.palette().color(QtGui.QPalette.Disabled,
                                                                             QtGui.QPalette.Text))
                if isinstance(value, QtGui.QPixmap):
                    value = QtGui.QIcon(value)
                if isinstance(value, QtGui.QIcon):
                    return _grey_icon(_dark_icon(value))
            if role == Qt.DecorationRole and isinstance(value, QtGui.QIcon):
                part = node is self.part
                value = _dark_icon(value)
                if not part and not node.link and _suppressed(node.obj):
                    value = _greyed_icon(value)
                mark = _mark(node) if not part else \
                    ("error" if _any_failed(self.doc) else "warning" if _any_warned(self.doc) else None)
                if mark == "error":
                    return _with_error_mark(value)
                if mark == "warning":
                    return _with_error_mark(value, warning=True)
                if part:
                    try:
                        from . import treerebuild   # treerebuild-050: the rebuild symbol on the part's row too
                        value = treerebuild.with_part_mark(value, self.doc)
                    except Exception as _fw_err:
                        _fw_log("fmtree.py:treerebuild", _fw_err)
                if not part and display()["comment"] and _has_comment(node.obj):
                    return _with_comment_mark(value, color=comment_color(node.obj))
                if not part and node.obj is not None and node.obj.Name in getattr(self, "shared", ()):
                    return _with_shared_mark(value)
                return value
            if role == Qt.ForegroundRole and (_held_back(node.obj) or (not node.link and _suppressed(node.obj))):
                return QtGui.QBrush(QtGui.QColor(DEPENDENT_GREY))
            if role == Qt.ForegroundRole and _grey_as_hidden(node, value):
                return None
            if role == Qt.FontRole and isinstance(value, QtGui.QFont) and value.strikeOut() and _suppressed(node.obj):
                value = QtGui.QFont(value)
                value.setStrikeOut(False)          # SolidWorks greys a suppressed feature; FreeCAD strikes it out
            return value
        if role == Qt.DisplayRole:
            return node.text
        if role == Qt.DecorationRole:
            return node.icon
        if role == Qt.ToolTipRole:
            return node.tip
        return None

    def setData(self, index, value, role=Qt.EditRole):
        src = self.source(index)
        if not src.isValid():
            return False
        return self.src.setData(src, value, role)

    def flags(self, index):
        if not index.isValid():
            return Qt.ItemIsDropEnabled           # empty space: out of a folder
        node = self.node(index)
        if node is None:
            return Qt.NoItemFlags
        if node.src is None:
            return Qt.ItemIsEnabled | Qt.ItemIsSelectable
        src = QtCore.QModelIndex(node.src)
        flags = self.src.flags(src) if src.isValid() else Qt.ItemIsEnabled
        if node.link:
            flags &= ~Qt.ItemIsEditable
        flags &= ~(Qt.ItemIsDragEnabled | Qt.ItemIsDropEnabled)
        # SolidWorks' folders: a feature drags into a folder and out of it again (treefolders)
        if not node.link and node.obj is not None:
            if treefolders.is_folder(node.obj):
                flags |= Qt.ItemIsDropEnabled
            elif treefolders._body_of(node.obj) is not None:
                flags |= Qt.ItemIsDragEnabled | Qt.ItemIsDropEnabled
        elif node is self.part:
            flags |= Qt.ItemIsDropEnabled
        if not node.link and node.obj is not None and self.doc is not None and \
                getattr(node.obj, "TypeId", "").startswith("TechDraw::"):
            try:    # a drawing view drags onto another sheet's row (drawviewdrag, on by default)
                from . import drawviewdrag
                flags = drawviewdrag.flags(node.obj, flags)
            except Exception as _fw_err:
                _fw_log("fmtree.py:drawviewdrag flags", _fw_err)
        return flags

    # ------------------------------------------------------------------ dragging into folders
    MIME = "application/x-freeworks-features"

    def supportedDropActions(self):
        return Qt.MoveAction

    def supportedDragActions(self):
        return Qt.MoveAction

    def mimeTypes(self):
        return [self.MIME]

    def mimeData(self, indexes):
        names = []
        for index in indexes:
            node = self.node(index)
            if node is not None and node.obj is not None and not node.link and node.obj.Name not in names:
                names.append(node.obj.Name)
        data = QtCore.QMimeData()
        data.setData(self.MIME, QtCore.QByteArray("\n".join(names).encode()))
        try:
            from . import featurecopy   # featurecopy-050: Ctrl+drag onto the part copies the feature there
            featurecopy.arm()
        except Exception as _fw_err:
            _fw_log("fmtree.py:featurecopy", _fw_err)
        return data

    def _dropped(self, data):
        if self.doc is None or not data.hasFormat(self.MIME):
            return []
        names = bytes(data.data(self.MIME)).decode().split("\n")
        return [o for o in (self.doc.getObject(n) for n in names if n) if o is not None]

    def _drop_folder(self, parent):
        """The folder a drop onto parent puts features in, else None (out of their folder)."""
        node = self.node(parent) if parent.isValid() else None
        while node is not None and node is not self.root:
            if node.obj is not None and not node.link and treefolders.is_folder(node.obj):
                return node.obj
            node = node.parent
        return None

    def _reorder_target(self, row, parent):
        """SolidWorks' reorder: (feature dropped before or after, after) for a drop, else (None, False)."""
        node = self.node(parent) if parent.isValid() else self.root
        if node is None:
            return None, False
        if row < 0:
            target, after = node, True             # dropped on a feature: it goes under it
        elif node.children:
            target, after = (node.children[row], False) if row < len(node.children) else (node.children[-1], True)
        else:
            return None, False
        obj = target.obj if target is not None and not target.link else None
        if obj is None or treefolders.is_folder(obj) or treefolders._body_of(obj) is None:
            return None, False
        return obj, after

    def _says(self, text):
        try:
            Gui.getMainWindow().statusBar().showMessage(text, 4000)
        except Exception as _fw_err:
            _fw_log("fmtree.py:1191", _fw_err)

    def _tag(self, text):
        """SolidWorks' tag at the pointer while a feature is dragged in the tree: where it will land
        (Engine Cover 2026: "Move below Mirror2"). Empty text takes it away."""
        try:
            if text:
                QtWidgets.QToolTip.showText(QtGui.QCursor.pos() + QtCore.QPoint(16, 8), text)
            else:
                QtWidgets.QToolTip.hideText()
        except Exception as _fw_err:
            _fw_log("fmtree.py:1202", _fw_err)
        self.drag_tag = text

    def _above(self, target, after):
        """The feature a reorder drop lands under: the target itself, or the one above it."""
        if after:
            return target
        for node in self._nodes_of(target):
            sibs = node.parent.children if node.parent is not None else []
            i = sibs.index(node) if node in sibs else -1
            for prev in reversed(sibs[:max(i, 0)]):
                if prev.obj is not None and not prev.link:
                    return prev.obj
        return None

    def _nodes_of(self, obj):
        stack = [self.root]
        while stack:
            node = stack.pop()
            if node.obj is obj and not node.link:
                yield node
            stack.extend(node.children)

    @staticmethod
    def _label(obj):
        return getattr(obj, "Label", "") or getattr(obj, "Name", "")

    def canDropMimeData(self, data, action, row, column, parent):
        ok, text = self._can_drop(data, row, parent)
        self._tag(text if ok else "")
        return ok

    def _can_drop(self, data, row, parent):
        objs = self._dropped(data)
        if not objs:
            return False, ""
        try:        # drawing views onto a sheet's row (drawviewdrag); None: not a view drop
            from . import drawviewdrag
            node = self.node(parent) if parent.isValid() else None
            got = drawviewdrag.can_drop(objs, node.obj if node is not None and not node.link else None)
            if got is not None:
                return got
        except Exception as _fw_err:
            _fw_log("fmtree.py:drawviewdrag can drop", _fw_err)
        folder = self._drop_folder(parent)
        if folder is not None:
            return treefolders.can_move_into(folder, objs), "Move into " + self._label(folder)
        from . import reorder
        target, after = self._reorder_target(row, parent)
        if treefolders.can_move_out(objs):
            if target is not None and target not in objs and treefolders.folder_of(target) is not treefolders.folder_of(objs[0]) \
                    and reorder.can_move(objs, target, after):
                above = self._above(target, after)
                return True, ("Move below " + self._label(above)) if above is not None else ("Move above " + self._label(target))
            return True, "Move out of the folder"
        if target is None or target in objs:
            return False, ""
        why = reorder.why_not(objs, target, after)
        if why:
            self._says("Cannot reorder: " + why)
            return False, ""
        above = self._above(target, after)
        return True, ("Move below " + self._label(above)) if above is not None else ("Move above " + self._label(target))

    def dropMimeData(self, data, action, row, column, parent):
        objs = self._dropped(data)
        ok = bool(objs) and self.canDropMimeData(data, action, row, column, parent)
        self._tag("")
        if not ok:
            return False
        try:        # drawing views onto a sheet's row: moved to that sheet (drawviewdrag)
            from . import drawviewdrag
            node = self.node(parent) if parent.isValid() else None
            page = drawviewdrag.target(objs, node.obj if node is not None and not node.link else None)
            if page is not None:
                if drawviewdrag.drop(objs, page):
                    self.soon()
                return False
        except Exception as _fw_err:
            _fw_log("fmtree.py:drawviewdrag drop", _fw_err)
        folder = self._drop_folder(parent)
        if folder is not None:
            done = treefolders.move_into(folder, objs)
        elif treefolders.can_move_out(objs):
            from . import reorder
            target, after = self._reorder_target(row, parent)
            far = target is not None and target not in objs and treefolders.folder_of(target) is not treefolders.folder_of(objs[0]) \
                and reorder.can_move(objs, target, after)
            # SolidWorks: dropped further away than the folder's end, the feature also moves there
            done = reorder.move(objs, target, after) if far else treefolders.move_out(objs)
        else:
            from . import reorder
            target, after = self._reorder_target(row, parent)
            done = reorder.move(objs, target, after)
        if done:
            self.soon()
        return False        # the rows come back from the rebuild, nothing to remove here

    def _fw_memo_fresh(self):
        """The memo, emptied first when the theme, palette or an option it is made from changed."""
        try:
            from . import tickcache
            tok = tickcache.get(("fmtree memo token",), _memo_token)
        except Exception:
            tok = _memo_token()
        tok = (tok, icons.generation())
        memo = self._fw_memo
        if tok != self._fw_memo_tok:
            memo.clear()
            self._fw_memo_tok = tok
        return memo

    def _fw_forget(self, *args):
        memo = self.__dict__.get("_fw_memo")
        if memo:
            memo.clear()

    def _fw_forget_node(self, node):
        """A row's answers and those of every row it sits under (their marks follow it)."""
        memo = self.__dict__.get("_fw_memo")
        while memo and node is not None:
            memo.pop(id(node), None)
            node = node.parent

    def _fw_changed(self, first, last, roles=()):
        if first == last and first.isValid():
            self._fw_forget_node(self.node(first))
        else:
            self._fw_forget()

    def _data(self, first, last, roles=()):
        if first.column() == 0 and self.__dict__.get("_fw_memo"):
            _parent = first.parent()      # FreeCAD changed these rows: their kept answers are old
            for _row in range(first.row(), last.row() + 1):
                for _node in self.by_id.get(self.src.index(_row, 0, _parent).internalId(), ()):
                    self._fw_forget_node(_node)
        # FreeCAD's tree sends a change for every row it touches, thousands of times in a big
        # recompute or a batch of inserts; the rows are gathered and repainted once when events
        # run again (each row and its parents once), not once per change (profile 11-12: 15k calls)
        if first.column() != 0:
            return
        parent = first.parent()
        dirty = self.__dict__.setdefault("_dirty", {})
        for row in range(first.row(), last.row() + 1):
            key = self.src.index(row, 0, parent).internalId()
            if key not in self.by_id:
                continue
            if key not in dirty:
                dirty[key] = set(roles) if roles else None      # None: every role
            elif dirty[key] is not None:
                if roles:
                    dirty[key].update(roles)
                else:
                    dirty[key] = None
        if dirty and not self.__dict__.get("_flush_due"):
            self._flush_due = True
            QtCore.QTimer.singleShot(0, self._flush_data)

    def _flush_data(self):
        self._flush_due = False
        dirty, self._dirty = self.__dict__.get("_dirty", {}), {}
        ups = set()
        try:
            for key, roles in dirty.items():
                for node in self.by_id.get(key, ()):        # looked up now: a rebuild may have come between
                    index = self.index_of(node)
                    if not index.isValid():
                        continue
                    self.dataChanged.emit(index, index, sorted(roles) if roles else [])
                    self._mark_parents(node, ups)
        except RuntimeError as _fw_err:
            _fw_log("fmtree.py:1318", _fw_err)

    def _mark_parents(self, node, ups):
        """The marks of the rows a row sits under follow it (SolidWorks marks the parents); each
        parent once per repaint."""
        up = node.parent
        while up is not None and up is not self.root and id(up) not in ups:
            ups.add(id(up))
            i = self.index_of(up)
            if i.isValid():
                self.dataChanged.emit(i, i, [Qt.DecorationRole, Qt.ToolTipRole])
            up = up.parent

    def nodes_for(self, src):
        return self.by_id.get(src.internalId(), [])

    def body_rows(self, every=False, view=None):
        """For the rollback bar: (document, body, row) where each body's features are listed."""
        out = []
        if self.doc is None or self.part is None:
            return out
        if self.flat is not None:
            out.append((self.doc, self.flat, self.index_of(self.part)))
        for node in self.part.children:
            try:
                is_body = node.obj is not None and node.obj.TypeId == BODY
            except Exception:
                is_body = False     # deleted while its document closes, before the next rebuild
            if is_body:
                out.append((self.doc, node.obj, self.index_of(node)))
        if view is not None and not every:
            out = [r for r in out if view.isExpanded(r[2])]
        return out


# --------------------------------------------------------------------------- the view
_BASE_DATA[0] = Model.data


PICK_OWNER_LIMIT = 60     # element picks looked up per change (a box pick of hundreds keeps FreeCAD's rows)


def _key(obj):
    try:
        return (obj.Document.Name, obj.Name)
    except Exception:
        return None


def pick_owners():
    """{(document, name): [objects]} for the 3D picks whose row is not the picked object's own.

    FreeCAD gives a face of a body to the body's Tip (the last feature, a Fillet say), so its tree lights
    that row. SolidWorks lights the feature that made the face, edge or vertex (suppress.owner: the
    earliest feature down the BaseFeature chain that has it). A sketch's own geometry is the sketch's,
    and a whole-object pick (a tree row) stays as it is."""
    out = {}
    try:
        sels = Gui.Selection.getSelectionEx("", 1)
    except Exception:
        return out
    try:
        from . import suppress
    except Exception as _fw_err:
        _fw_log("fmtree.py:pick_owners", _fw_err)
        return out
    if len(sels) == 1 and _row_highlight and _row_highlight[4] is not None:
        row = history_row([(sels[0].Object, sub) for sub in sels[0].SubElementNames])
        if row is not None:
            return {_key(sels[0].Object): [row]}
    asked = 0
    for sel in sels:
        try:
            obj = sel.Object
            subs = list(sel.SubElementNames) or [""]
        except Exception:
            continue
        key = _key(obj)
        if key is None:
            continue
        owners, moved = [], False
        for sub in subs:
            found = obj
            if suppress._short(sub) and asked < PICK_OWNER_LIMIT:
                asked += 1
                try:
                    found = suppress.owner(obj, sub) or obj
                except Exception as _fw_err:
                    _fw_log("fmtree.py:pick_owners", _fw_err)
                    found = obj
            if found is not obj:
                moved = True
            if not any(o is found for o in owners):
                owners.append(found)
        if moved:
            prev = out.get(key)
            if prev is None:
                out[key] = owners
            else:
                prev.extend(o for o in owners if not any(p is o for p in prev))
    return out


class _SelectionObserver:
    def __init__(self, timer):
        self.timer = timer

    def _soon(self, *args):
        global _row_highlight
        _row_highlight = None
        _clear_source()
        try:
            self.timer.start()
        except RuntimeError as _fw_err:
            _fw_log("fmtree.py:1365", _fw_err)

    addSelection = removeSelection = setSelection = clearSelection = _soon


def part_suffix(doc):
    """What SolidWorks writes after a part's name on the tree's top row: " (Default) <<Default>_Display State 1>"
    (the active configuration, then the display state), as Tree Display's names options say."""
    try:
        from . import asmui
        if asmui._assembly() is not None:
            return ""           # an assembly's top row is drawn by asmui
        cfg_on, state_on = asmui.tree_names()
    except Exception:
        cfg_on, state_on = True, True
    if doc is None or not (cfg_on or state_on) or not _alive(doc):
        return ""
    try:
        if any(o.TypeId == "TechDraw::DrawPage" for o in doc.Objects) and \
                not any(o.TypeId == BODY for o in doc.Objects):
            return ""           # a drawing's top row is its name only: no configuration, no display state
    except Exception as _fw_err:
        _fw_log("fmtree.py:suffix-drawing", _fw_err)
    cfg = doc.Meta.get("FreeWorksActiveConfiguration") or "Default"
    try:
        from . import configmanager
        t = configmanager.table(doc)
        if t is not None:
            cfg = t.active() or cfg
    except Exception as _fw_err:
        _fw_log("fmtree.py:suffix-cfg", _fw_err)
    state = None
    try:
        from . import displaystates
        state = displaystates.active(doc)
    except Exception as _fw_err:
        _fw_log("fmtree.py:suffix-state", _fw_err)
    out = ""
    if cfg_on:
        out += " (%s)" % cfg
    if state_on:
        out += " <%s>" % (state or "<%s>_Display State 1" % cfg)
    return out


def _dressup_target(obj):
    """The hole row represents its countersinks and cosmetic threads too.

    Select faces only on a visible tip made exclusively from this hole
    and its own helper features. Never cross a later modelling operation.
    """
    if obj is None or obj.TypeId != "PartDesign::Hole":
        return obj
    body = obj.getParentGeoFeatureGroup()
    tip = getattr(body, "Tip", None)
    if tip is None or tip is obj:
        return obj
    from . import holespec, holeoptions
    options = holeoptions.existing(obj)
    threads = holespec.threads_of(obj)
    node = tip
    for _ in range(len(threads) + 1):
        if node is None or (node is not options and node not in threads):
            break
        node = getattr(node, "BaseFeature", None)
        if node is obj:
            return tip
    return obj


def _visible_dressup(obj):
    if obj is None:
        return False
    if obj.TypeId == "PartDesign::FeaturePython":
        # Recognize only the same proxies that the dress-up editors accept.
        # Large inside rounds can end up here after a native build fails.
        from .filletpm import FilletPanel, ChamferPanel
        from . import multishell
        if (not multishell.is_multi_shell(obj) and FilletPanel._module_of(obj) is None
                and ChamferPanel._module_of(obj) is None):
            return False
    elif obj.TypeId == "PartDesign::FeatureAdditivePython":
        # A pattern can remove material even though its Python feature
        # inherits from the additive class. Only select faces it created.
        if getattr(obj, "SWStyleKind", "") not in ("LinearPattern", "CircularPattern", "Mirror"):
            from . import rib
            if not rib.is_rib(obj):
                return False
    elif obj.TypeId not in ("PartDesign::LinearPattern", "PartDesign::PolarPattern", "PartDesign::Mirrored",
                            "PartDesign::Chamfer", "PartDesign::Fillet",
                            "PartDesign::Pocket", "PartDesign::Hole", "PartDesign::Thickness", "PartDesign::Draft"):
        return False
    body = obj.getParentGeoFeatureGroup()
    target = _dressup_target(obj)
    return (getattr(body, "Tip", None) is target and target.Visibility and body.Visibility
            and obj.BaseFeature is not None)


# Clicks allow more work than hover. Keep both the geometric comparison
# and the batch of native selection notifications bounded independently.
_CLICK_FACE_LIMIT = 512
_CLICK_PICK_LIMIT = 256


def _history_target(obj):
    """Only earlier, active native features in the same displayed body."""
    if (obj.TypeId not in ("PartDesign::Fillet", "PartDesign::Chamfer", "PartDesign::Pocket",
                           "PartDesign::Hole", "PartDesign::Pad") or obj.Visibility
            or getattr(obj, "Suppressed", False) or "Invalid" in obj.State):
        return None
    body = obj.getParentGeoFeatureGroup()
    tip = getattr(body, "Tip", None)
    if (tip is None or tip is obj or not body.Visibility or not tip.Visibility
            or not hasattr(tip, "getElementHistory") or "Invalid" in tip.State):
        return None
    return tip


def _history_faces(obj, tip):
    """Resolve faces on the displayed solid. An old pocket floor may now have holes.
    Ignore inherited faces, even if this operation trimmed them or changed their IDs.
    Never run a geometric search for every face on a history click.
    """
    from . import contextbar
    count = tip.Shape.countElement("Face")
    if count > _CLICK_FACE_LIMIT:
        return []
    faces = []
    for i in range(1, count + 1):
        sub = "Face%d" % i
        for item in tip.getElementHistory(sub) or ():
            owner, mapped = item[:2]
            if not contextbar._solid_feature(owner):
                break
            if contextbar._created_here(str(mapped)):
                if owner is obj:
                    faces.append(sub)
                    if len(faces) > _CLICK_PICK_LIMIT:
                        return []
                break
            if owner is obj:
                break
    return faces if len(faces) < count else []


def _row_picks(obj):
    """Select the perimeter of drafted walls, leaving shaded faces visible."""
    names = _dressup_faces(obj)
    if not names or obj.TypeId != "PartDesign::Draft":
        return names
    shape = obj.Shape
    if shape.countElement("Edge") > _CLICK_FACE_LIMIT * 4:
        return names
    edges = {}
    for name in names:
        for edge in shape.getElement(name).Edges:
            edges.setdefault(edge.hashCode(), []).append(edge)
    picks = []
    for i, edge in enumerate(shape.Edges, 1):
        if any(edge.isSame(e) for e in edges.get(edge.hashCode(), ())):
            picks.append("Edge%d" % i)
            if len(picks) > _CLICK_PICK_LIMIT:
                return names
    return picks or names


def _dressup_faces(obj):
    """Return the new face names on a visible tip for a single row click."""
    from . import filletpm
    if not _visible_dressup(obj):
        return []
    base, shape = obj.BaseFeature.Shape, _dressup_target(obj).Shape
    if base.isNull() or shape.isNull():
        return []
    count = shape.countElement("Face")
    if max(base.countElement("Face"), count) > _CLICK_FACE_LIMIT:
        return []
    names = filletpm.new_faces(base, shape, names=True)
    if len(names) > _CLICK_PICK_LIMIT or len(names) == count:
        return []
    return names


def _built_order(doc, listed):
    """{object name: place} for the order the part is built in. Mostly that is the order the document made its objects.
    Not after a feature was put in at the rollback bar (made after the ones below it), and not after Undo of a delete
    (what comes back stands at the end of doc.Objects): so nothing counts as made later than what is built after it, that
    is the next one in its body, and what uses it."""
    order = {o.Name: float(n) for n, o in enumerate(doc.Objects)}
    before = {}         # name -> the names it is built after
    beside = {o.Name for o in listed}
    for body in doc.findObjects("PartDesign::Body"):
        names = [o.Name for o in body.Group]
        beside.difference_update(names)
        for a, b in zip(names, names[1:]):
            before.setdefault(b, []).append(a)
    for obj in listed:
        if obj.Name in beside:          # a surface feature: in no body
            before.setdefault(obj.Name, []).extend(o.Name for o in obj.OutList if o.Document is doc)
            for user in obj.InList:
                if user.Document is doc and user.TypeId != BODY:
                    before.setdefault(user.Name, []).append(obj.Name)
    waits = {}          # name -> how many built after it are not done yet
    for names in before.values():
        for name in names:
            waits[name] = waits.get(name, 0) + 1
    ready = [name for name in before if name not in waits]
    while ready:
        name = ready.pop()
        for a in before.get(name, ()):
            if a in order and name in order:
                order[a] = min(order[a], order[name] - 1e-6)
            waits[a] -= 1
            if not waits[a]:
                ready.append(a)
    return order


class FeatureTree(QtWidgets.QTreeView):
    """The SolidWorks-ordered view, laid over FreeCAD's tree in the same place."""

    def drawRow(self, painter, option, index):
        super().drawRow(painter, option, index)
        try:
            fm = self.fm
            if fm.part is None or self.state() == QtWidgets.QAbstractItemView.EditingState and \
                    self.currentIndex() == index:
                return
            if fm.node(index) is not fm.part:
                return
            suffix = part_suffix(getattr(fm, "doc", None) or App.ActiveDocument)
            if not suffix:
                return
            # the configuration and display state are drawn after the name; the row's own text
            # (which renames, menus and checks read) stays the part's name
            opt = QtWidgets.QStyleOptionViewItem(option)
            self.itemDelegate(index).initStyleOption(opt, index)
            opt.rect = self.visualRect(index)
            text_rect = self.style().subElementRect(QtWidgets.QStyle.SE_ItemViewItemText, opt, self)
            metrics = QtGui.QFontMetrics(opt.font)
            left = text_rect.left() + metrics.horizontalAdvance(opt.text) + 3
            rect = QtCore.QRect(left, text_rect.top(), max(0, self.viewport().width() - left), text_rect.height())
            selected = bool(opt.state & QtWidgets.QStyle.State_Selected)
            role = QtGui.QPalette.HighlightedText if selected else QtGui.QPalette.Text
            painter.save()
            painter.setFont(opt.font)
            painter.setPen(opt.palette.color(role))
            painter.drawText(rect, Qt.AlignVCenter | Qt.AlignLeft, metrics.elidedText(suffix, Qt.ElideRight, rect.width()))
            painter.restore()
        except Exception as _fw_err:
            _fw_log("fmtree.py:part-suffix", _fw_err)

    def _finish_tree_step(self, checked=False):
        """Finish native tree removals before another command restores the same objects.

        The document observer runs too early. FreeCAD 26.3 normally flushes the
        pending changes on a timer. A quick Redo can beat it and strand a
        feature and its solid at the document root, even after a model reset.
        """
        try:
            if (self.fm.doc is None or self.fm.doc is not App.ActiveDocument
                    or not alive(self.tree) or _busy_docs() or Gui.Control.activeDialog()
                    or Gui.activeDocument().getInEdit() is not None):
                return
            QtCore.QMetaObject.invokeMethod(self.tree, "onUpdateStatus", Qt.DirectConnection)
        except Exception as error:
            _fw_log("fmtree.py:step-tree", error)

    def dragLeaveEvent(self, event):
        self.fm._tag("")
        super().dragLeaveEvent(event)

    def __init__(self, shell, tree):
        super().__init__(tree.parentWidget())
        self.setObjectName("SWFeatureTree")
        self.shell = shell
        self.tree = tree
        self.fm = Model(tree, self)
        self._step_actions = []
        if tree.metaObject().indexOfSlot("onUpdateStatus()") >= 0:
            for command in ("Std_Undo", "Std_Redo"):
                try:
                    for action in Gui.Command.get(command).getAction():
                        action.triggered.connect(self._finish_tree_step)
                        self._step_actions.append(action)
                except Exception as error:
                    _fw_log("fmtree.py:step-hook", error)

        _hold_watch(self)           # fh268: held, not painted again and again, while a rebuild runs
        self.setModel(self.fm)
        self.setHeaderHidden(True)
        self.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        self.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.setEditTriggers(QtWidgets.QAbstractItemView.EditKeyPressed)
        self.setExpandsOnDoubleClick(False)
        self.setMouseTracking(True)
        # features drag into and out of SolidWorks' folders (Model.dropMimeData); nothing else moves
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(True)
        self.setDragDropMode(QtWidgets.QAbstractItemView.DragDrop)
        self.setDefaultDropAction(Qt.MoveAction)
        self.setUniformRowHeights(True)
        self.setAttribute(Qt.WA_Hover, True)
        self._copy_look()
        try:
            from . import treerowlook     # tree-1119: SolidWorks' picked row (fill under icon and name, no focus frame)
            self.setItemDelegate(treerowlook.RowDelegate(self))
        except Exception as _fw_err:
            _fw_log("fmtree.py:treerowlook", _fw_err)
        self.open = set()           # keys of the open rows
        self.seen = set()           # keys already given their first open/closed state
        self._syncing = False
        self._hover = None
        self.expanded.connect(lambda i: self._remember(i, True))
        self.expanded.connect(self._fill_component)
        self.collapsed.connect(lambda i: self._remember(i, False))
        self.fm.rebuilt.connect(self._after_rebuild)
        self.fm.modelAboutToBeReset.connect(self._before_rebuild)
        self.selectionModel().selectionChanged.connect(self._push)
        # FreeCAD's tree changes its rows one at a time (300 picks: 300 signals): one pull after them
        self.tree.selectionModel().selectionChanged.connect(self._pull_soon)
        # FreeCAD changes its tree's rows with the signals blocked at times (clearing the selection):
        # its selection itself says when to look again
        self._pull_timer = QtCore.QTimer(self)
        self._pull_timer.setSingleShot(True)
        self._pull_timer.setInterval(0)
        self._pull_timer.timeout.connect(self._pull)
        self._observer = _SelectionObserver(self._pull_timer)
        Gui.Selection.addObserver(self._observer)
        tree.installEventFilter(self)
        self._after_rebuild()
        try:
            from . import displaypane      # SolidWorks' Display Pane beside the rows (>> at the top right)
            displaypane.attach(self)
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: Display Pane: %s\n" % error)
        self.place()
        self.show()
        self.raise_()

    def _copy_look(self):
        tree = self.tree
        self.setFont(tree.font())
        self.setIconSize(tree.iconSize())
        self.setIndentation(tree.indentation())
        # SolidWorks: the part's row has no expand arrow; its rows start in the first column
        self.setRootIsDecorated(False)
        self.setFrameShape(tree.frameShape())
        self.setVerticalScrollMode(tree.verticalScrollMode())
        self.setAlternatingRowColors(tree.alternatingRowColors())

    def fm_body_rows(self, every=False):
        return self.fm.body_rows(every, None if every else self)

    # ------------------------------------------------------------------ place
    def place(self):
        tree = self.tree
        if not alive(tree):
            return
        if self.parentWidget() is not tree.parentWidget():
            self.setParent(tree.parentWidget())
            self.show()
        if self.geometry() != tree.geometry():
            self.setGeometry(tree.geometry())
        self.setVisible(tree.isVisible())
        self.raise_()

    def eventFilter(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
        if obj is self.tree:
            t = event.type()
            if t in (QtCore.QEvent.Move, QtCore.QEvent.Resize, QtCore.QEvent.Show, QtCore.QEvent.Hide,
                     QtCore.QEvent.ParentChange, QtCore.QEvent.ZOrderChange):
                QtCore.QTimer.singleShot(0, self.place)
        return False

    # ------------------------------------------------------------------ open rows
    def _fill_component(self, index):
        """Opening a component opens its row in FreeCAD's tree too: FreeCAD then makes the part's
        rows, and the rebuild shows them here (the row stays open: _remember)."""
        node = self.fm.node(index)
        if node is None or not _unfilled_component(node):
            return
        src = QtCore.QModelIndex(node.src)
        if src.isValid() and alive(self.tree):
            self.tree.expand(src)

    def _remember(self, index, on):
        if self._syncing:
            return
        node = self.fm.node(index)
        if node is None:
            return
        key = node.key()
        (self.open.add if on else self.open.discard)(key)

    def _before_rebuild(self):
        self._scroll = self.verticalScrollBar().value()

    def _after_rebuild(self):
        self._syncing = True
        try:
            def walk(parent):
                for row in range(self.fm.rowCount(parent)):
                    index = self.fm.index(row, 0, parent)
                    node = self.fm.node(index)
                    if node is None or not node.children:
                        continue
                    key = node.key()
                    if key not in self.seen:
                        self.seen.add(key)
                        if node is self.fm.part or (node.obj is not None and node.obj.TypeId in (BODY, "TechDraw::DrawPage")):
                            self.open.add(key)      # the part and its bodies list their features
                    if key in self.open:
                        self.expand(index)
                    walk(index)
            walk(QtCore.QModelIndex())
            self._pull()
        finally:
            self._syncing = False
        try:
            from . import hierarchyonly      # hieronly-1127
            _hier = hierarchyonly.on()
        except Exception:
            _hier = False
        if getattr(self, "_filter_text", "") or _hier:
            self.fm_filter(getattr(self, "_filter_text", ""))
        scroll = getattr(self, "_scroll", None)
        if scroll is not None:
            QtCore.QTimer.singleShot(0, lambda: self.verticalScrollBar().setValue(scroll))

    def updateGeometries(self):
        super().updateGeometries()
        # QTreeView sets the viewport margins here: keep the Display Pane's room on the right
        right = getattr(self, "_pane_margin", 0)
        if right:
            top = (0 if self.isHeaderHidden() else self.header().height()) + getattr(self, "_pane_top", 0)
            self.setViewportMargins(0, top, right, 0)

    # ------------------------------------------------------------------ the filter box (leftpane)
    def fm_filter(self, text):
        """SolidWorks' FeatureManager filter: only the rows whose name holds the text, with the rows
        they sit under (opened to show them); the part row always stays. Empty text shows all."""
        self._filter_text = text = (text or "").strip()
        needle = text.lower()

        def label(index):
            return str(index.data(Qt.DisplayRole) or "").lower()

        from . import treefilter      # the funnel menu's modes: names, tags, descriptions, comments
        whole = not treefilter.hierarchy_only()

        def hit(index):
            node = self.fm.node(index)
            return treefilter.matches(getattr(node, "obj", None), label(index), needle)

        def visit(parent, shown=False):
            any_kept = False
            for row in range(self.fm.rowCount(parent)):
                index = self.fm.index(row, 0, parent)
                match = bool(needle) and hit(index)
                below = visit(index, shown or (match and whole))
                keep = not needle or shown or match or below
                self.setRowHidden(row, parent, not keep)
                if needle and below:
                    self.expand(index)
                any_kept = any_kept or keep
            return any_kept

        part = self.fm.index_of(self.fm.part) if self.fm.part is not None else QtCore.QModelIndex()
        if part.isValid():
            visit(part)
        try:        # hieronly-1127: Show Hierarchy Only (top assembly row) keeps only the component rows
            from . import hierarchyonly
            hierarchyonly.apply(self)
        except Exception as _fw_err:
            _fw_log("fmtree.py:hierarchy only", _fw_err)
        return [index.data(Qt.DisplayRole) for index in self.fm_shown()]

    def fm_shown(self):
        """The rows under the part the filter leaves (for checks)."""
        out = []
        part = self.fm.index_of(self.fm.part) if self.fm.part is not None else QtCore.QModelIndex()

        def walk(parent):
            for row in range(self.fm.rowCount(parent)):
                if self.isRowHidden(row, parent):
                    continue
                index = self.fm.index(row, 0, parent)
                out.append(index)
                walk(index)
        if part.isValid():
            walk(part)
        return out

    # ------------------------------------------------------------------ selection both ways
    def _push(self, *args):
        """A pick here selects the same rows in FreeCAD's tree, which selects the objects."""
        if self._syncing:
            return
        selection = QtCore.QItemSelection()
        try:    # fwsketch hook (fix64): a block row picks the block's entities
            from . import sketchblocktree
            if any(sketchblocktree.picked(self.fm.node(i)) for i in self.selectionModel().selectedRows()
                   if self.fm.node(i) is not None and self.fm.node(i).src is None):
                return
        except Exception as _fw_err:
            _fw_log("fmtree.py:1588", _fw_err)
        first = None
        for index in self.selectionModel().selectedRows():
            src = self.fm.source(index)
            if src.isValid():
                selection.select(src, src)
                if first is None:
                    first = src
        self._syncing = True
        try:
            flags = QtCore.QItemSelectionModel.ClearAndSelect | QtCore.QItemSelectionModel.Rows
            rows = self.selectionModel().selectedRows()
            folder = self.fm.node(rows[0]).obj if len(rows) == 1 else None
            if getattr(folder, "SWAnnotationsFolder", False):
                # FreeCAD's tree would go from the sheet to the drawing's empty 3D view: the folder is on no sheet
                Gui.Selection.clearSelection()
                Gui.Selection.addSelection(folder)
                return
            self.tree.selectionModel().select(selection, flags)
            if first is not None:
                self.tree.selectionModel().setCurrentIndex(first, QtCore.QItemSelectionModel.NoUpdate)
            clicked = getattr(self, "_plain_click", None)
            if clicked is not None and len(self.selectionModel().selectedRows()) == 1:
                try:
                    if (not Gui.Control.activeDialog() and Gui.ActiveDocument.getInEdit() is None
                            and Gui.Selection.getSelection() == [clicked]):
                        faces = _row_picks(clicked)
                        original = None
                        target = _dressup_target(clicked)
                        if not faces:
                            tip = _history_target(clicked)
                            if tip is not None:
                                faces = _history_faces(clicked, tip)
                                original, target = clicked, tip
                        if faces:
                            _tree_hover(None)
                            Gui.Selection.clearPreselection()
                            Gui.Selection.clearSelection()
                            Gui.Selection.addSelection(target, faces)
                            if not Gui.Selection.getSelection():
                                Gui.Selection.addSelection(clicked)
                            else:
                                _remember_highlight(target, faces, original, clicked)
                                if clicked.TypeId == "PartDesign::Pocket" and original is None:
                                    from . import featuredimshow
                                    featuredimshow.picked_cut_row(clicked, faces)
                except Exception as error:
                    _fw_log("fmtree.py:feature selection", error)
        finally:
            self._syncing = False

    def _pull_soon(self, *args):
        if self._syncing:
            return          # our own push coming back
        self._pull_timer.start()

    def _pull(self, *args):
        """FreeCAD's selection (its tree's rows) shows here, on the rows that are not History links."""
        if self._syncing and args:
            return
        was = self._syncing
        self._syncing = True
        try:
            selection = QtCore.QItemSelection()
            first = None
            owners = pick_owners()      # a face picked in the view: the feature that made it, not the Tip
            lit = set()

            def light(node):
                nonlocal first
                if node is None or id(node) in lit:
                    return
                lit.add(id(node))
                index = self.fm.index_of(node)
                if not index.isValid():
                    return
                selection.select(index, index)
                if first is None:
                    first = index

            def owner_node(obj):
                return next(iter(self.fm._nodes_of(obj)), None)

            for src in self.tree.selectionModel().selectedRows():
                found = self.fm.nodes_for(src)
                nodes = [n for n in found if not n.link] or found[:1]
                for node in nodes[:1]:
                    moved = owners.pop(_key(node.obj), None) if node.obj is not None else None
                    if moved is None:
                        light(node)
                        continue
                    for obj in moved:
                        light(node if obj is node.obj else owner_node(obj))
            for moved in owners.values():       # picks whose row FreeCAD's tree did not light
                for obj in moved:
                    light(owner_node(obj))
            if first is None and not self.selectionModel().hasSelection():
                return          # nothing picked, nothing shown: no work
            flags = QtCore.QItemSelectionModel.ClearAndSelect | QtCore.QItemSelectionModel.Rows
            self.selectionModel().select(selection, flags)
            if first is not None:
                self.selectionModel().setCurrentIndex(first, QtCore.QItemSelectionModel.NoUpdate)
                self.scrollTo(first)
        finally:
            self._syncing = was

    # ------------------------------------------------------------------ the pointer
    def mouseMoveEvent(self, event):
        super().mouseMoveEvent(event)
        index = self.indexAt(event.position().toPoint())
        key = QtCore.QPersistentModelIndex(index) if index.isValid() else None
        if key == self._hover:
            return
        self._hover = key
        node = self.fm.node(index) if index.isValid() else None
        obj = node.obj if node is not None else None
        Gui.Selection.clearPreselection()
        if obj is not None:
            # as FreeCAD's tree does on its rows (its own way reads the pointer over its rows)
            try:
                if not _visible_dressup(obj) and _history_target(obj) is None:
                    Gui.Selection.setPreselection(obj, "", 0, 0, 0, 1)
            except Exception as _fw_err:
                _fw_log("fmtree.py:1655", _fw_err)
        _tree_hover(obj)

    def leaveEvent(self, event):
        super().leaveEvent(event)
        if self._hover is not None:
            self._hover = None
            Gui.Selection.clearPreselection()
            _tree_hover(None)

    def hideEvent(self, event):
        super().hideEvent(event)
        # A property page takes the tree's place with the pointer still on the row (Edit Feature):
        # no leave event comes, and the old shape's outline stayed over the preview.
        if self._hover is not None:
            self._hover = None
            Gui.Selection.clearPreselection()
            _tree_hover(None)

    def keyPressEvent(self, event):
        # SolidWorks: Esc clears the selection from the tree as well as from the graphics area
        if self._escape_clears(event):
            Gui.Selection.clearSelection()
            event.accept()
            return
        super().keyPressEvent(event)

    def _escape_clears(self, event):
        """Esc with something picked and nothing else to use it (the 3D view's own rule, viewkeys)."""
        if event.key() != Qt.Key_Escape or event.modifiers() & (
                Qt.ShiftModifier | Qt.ControlModifier | Qt.AltModifier):
            return False
        try:
            keys = getattr(self.shell, "viewkeys", None)
            return keys is not None and self.shell.enabled and keys._may_clear()
        except Exception as _fw_err:
            _fw_log("fmtree.py:escape", _fw_err)
            return False

    def mousePressEvent(self, event):
        # SolidWorks' slow double click: a second, slower click on the one selected row renames it
        index = self.indexAt(event.position().toPoint())
        self._slow = None
        self._plain_click = None
        if (event.button() in (Qt.LeftButton, Qt.RightButton) and index.isValid()
                and not (event.modifiers() & (Qt.ShiftModifier | Qt.ControlModifier | Qt.AltModifier))):
            obj = self._row_obj(index)
            # Opening the feature menu should select the same faces as a
            # plain left click. Only a second left click starts renaming.
            self._plain_click = obj
            # A click on the arrow in front of the name only folds the row.
            if event.button() == Qt.LeftButton and self.visualRect(index).contains(event.position().toPoint()):
                picked = {self._row_obj(i) for i in self.selectionModel().selectedIndexes()}
                if obj is not None and picked == {obj}:
                    self._slow = obj
        try:
            super().mousePressEvent(event)
        finally:
            self._plain_click = None

    def _row_obj(self, index):
        node = self.fm.node(index) if index.isValid() else None
        obj = getattr(node, "obj", None) if node is not None else None
        try:
            return obj if obj is not None and obj.Document is not None else None
        except Exception:
            return None

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        obj, self._slow = getattr(self, "_slow", None), None
        if not getattr(self, "_slow_rename", True):
            return                  # Options: Edit name with slow double click is off
        if obj is None or self.state() == QtWidgets.QAbstractItemView.DraggingState:
            return
        if self._row_obj(self.indexAt(event.position().toPoint())) is not obj:
            return
        self._slow_token = token = object()

        def go():
            if getattr(self, "_slow_token", None) is not token:
                return              # a double click came: it opens the feature instead
            try:
                if self.state() != QtWidgets.QAbstractItemView.EditingState and obj.Document is not None:
                    self.fm_rename(obj)
            except Exception as _fw_err:
                _fw_log("fmtree.py:1703", _fw_err)
        QtCore.QTimer.singleShot(QtWidgets.QApplication.doubleClickInterval() + 50, go)

    def setEditTriggers(self, triggers):
        """Options' "Edit name with slow double click" (optionsextras) asks for Qt's SelectedClicked.
        The view keeps F2 for Qt and does the slow double-click itself (mouseReleaseEvent), which a
        double-click cancels: Qt's own would also rename after a quick double-click."""
        V = QtWidgets.QAbstractItemView
        def bits(x):
            return int(x.value if hasattr(x, "value") else x)
        self._slow_rename = bool(bits(triggers) & bits(V.SelectedClicked))
        super().setEditTriggers(V.EditTrigger(bits(triggers) & bits(V.EditKeyPressed)))

    def mouseDoubleClickEvent(self, event):
        self._slow_token = None
        self._slow = None       # Qt sends the second click's press too: its release must not start a rename
        index = self.indexAt(event.position().toPoint())
        node = self.fm.node(index) if index.isValid() else None
        if node is None or node.obj is None:
            if index.isValid() and not (node is not None and self._open_edited(node, index)):
                self.setExpanded(index, not self.isExpanded(index))
            return
        try:    # SolidWorks: a double-click on a feature shows its dimensions (featuredimshow)
            from . import featuredimshow
            if not node.link and featuredimshow.tree_double_click(node.obj):
                return
        except Exception as _fw_err:
            _fw_log("fmtree.py:1730", _fw_err)
        from . import contextbar, freezebar
        if not freezebar.can_edit(node.obj):
            return              # SolidWorks does not edit a frozen feature
        if not contextbar._open(node.obj):
            self.setExpanded(index, not self.isExpanded(index))

    def _open_edited(self, node, index):
        """A double-click on a feature of the part edited in the assembly: its page. True when it opened."""
        try:
            from . import asmincontext, contextbar, freezebar
            feature = asmincontext.row_feature(node, str(index.data(Qt.DisplayRole) or ""))
            if feature is None:
                return False
            return not freezebar.can_edit(feature) or contextbar._open(feature)
        except Exception as _fw_err:
            _fw_log("fmtree.py:edited-part-row", _fw_err)
            return False

    def contextMenuEvent(self, event):
        """SolidWorks' shortcut menu for the row (fmmenu); with Shift held, FreeCAD's own from its tree."""
        index = self.indexAt(event.pos())
        node = self.fm.node(index) if index.isValid() else None
        target = None
        if node is not None and node.obj is not None and _is_material(node.obj) or \
                node is not None and node.src is None and (node.text or "").startswith("Material"):
            target = ("material", str(index.data(Qt.DisplayRole) or ""))     # also "Material <not specified>"
        elif node is not None and node.obj is not None and _is_folder(node.obj):
            target = ("surfaces" if _is_surface_folder(node.obj) else "bodies", str(index.data(Qt.DisplayRole) or ""))
        elif node is not None and node.src is None and (node.text or "") in ("History", "Sensors", "Annotations"):
            target = (node.text.lower(), node.text)     # SolidWorks' top folders (treevirtual)
        elif node is not None and node.src is None and node.text == "Flat-Pattern" and \
                any(n.obj is not None for n in node.children):
            target = ("flatfolder", node.text)          # pkg257: the sheet metal Flat-Pattern folder row
        elif node is not None and node.src is None and (node.text or "") == "Flat-Pattern" and \
                any(getattr(c, "obj", None) is not None for c in getattr(node, "children", [])):
            # look-audit smmenus-1120: the sheet metal Flat-Pattern folder row (_flat_folder) opened nothing;
            # it opens its Flat-Pattern1's menu (Flatten, Export to DXF / DWG, ...)
            target = next(c.obj for c in node.children if getattr(c, "obj", None) is not None)
        elif node is not None and node.src is None:
            try:    # fwsketch hook: a sketch block row's own menu (Hide / Show, SolidWorks 2024)
                from . import sketchblocktree, drawviewtree
                if not sketchblocktree.menu(node, event.globalPos(), self):
                    drawviewtree.menu(node, event.globalPos(), self)   # a drawing view's model row
            except Exception as error:
                App.Console.PrintLog("FreeCAD: block row menu: %s\n" % error)
            event.accept()
            return
        elif node is not None and node.obj is not None:
            target = node.obj
        elif node is not None and node is self.fm.part:
            target = self.fm.doc
        elif node is not None and node.far is not None:
            try:    # a feature of a part in the assembly: the menu a click on its face has
                from . import asmviewmenu
                if asmviewmenu.show_row_menu(node, event.globalPos(), self) is not None:
                    event.accept()
                    return
            except Exception as error:
                App.Console.PrintWarning("FreeCAD: FeatureManager menu not shown: %s\n" % error)
        elif node is None and self.fm.doc is not None:
            target = ("blank", "")      # under the rows: SolidWorks' short document menu
        if target is not None:
            try:
                from . import fmmenu
                if isinstance(target, tuple):
                    target = fmmenu.Folder(target[0], self.fm.doc, target[1])
                if fmmenu.show(self.shell, target, event.globalPos(), self) is not None:
                    event.accept()
                    return
            except Exception as error:
                App.Console.PrintWarning("FreeCAD: FeatureManager menu not shown: %s\n" % error)
        src = self.fm.source(index) if index.isValid() else QtCore.QModelIndex()
        tree = self.tree
        if src.isValid():
            tree.scrollTo(src)
            pos = tree.visualRect(src).center()
        else:
            pos = QtCore.QPoint(2, max(2, tree.viewport().height() - 2))
        menu_event = QtGui.QContextMenuEvent(QtGui.QContextMenuEvent.Mouse, pos, event.globalPos(),
                                             event.modifiers())
        QtWidgets.QApplication.sendEvent(tree.viewport(), menu_event)

    # ------------------------------------------------------------------ for fmmenu
    def _node_of(self, obj):
        """The row of a document object, or the part row for the document."""
        if obj is None or isinstance(obj, App.Document):
            return self.fm.part
        todo = list(self.fm.root.children)
        while todo:
            node = todo.pop(0)
            if node.obj is obj and not node.link:
                return node
            todo.extend(node.children)
        return None

    def fm_native_menu(self, obj, global_pos):
        """FreeCAD's own tree menu for obj's row (the FreeCAD submenu's last item; Shift+right-click)."""
        node = self._node_of(obj) if obj is not None else None
        index = self.fm.index_of(node) if node is not None else QtCore.QModelIndex()
        src = self.fm.source(index) if index.isValid() else QtCore.QModelIndex()
        tree = self.tree
        if src.isValid():
            tree.scrollTo(src)
            pos = tree.visualRect(src).center()
        else:
            pos = QtCore.QPoint(2, max(2, tree.viewport().height() - 2))
        event = QtGui.QContextMenuEvent(QtGui.QContextMenuEvent.Mouse, pos, global_pos, Qt.NoModifier)
        QtWidgets.QApplication.sendEvent(tree.viewport(), event)
        return True

    def fm_reveal(self, obj):
        """Go To: open the folders above the row and scroll it into view."""
        node = self._node_of(obj)
        index = self.fm.index_of(node) if node is not None else QtCore.QModelIndex()
        if not index.isValid():
            return
        parent = index.parent()
        while parent.isValid():
            self.expand(parent)
            parent = parent.parent()
        self.scrollTo(index)

    def fm_rename(self, obj):
        """Rename tree item: the row's name edited in place, as in SolidWorks."""
        node = self._node_of(obj)
        index = self.fm.index_of(node) if node is not None else QtCore.QModelIndex()
        if index.isValid():
            self.fm_reveal(obj)
            self.setCurrentIndex(index)
            if self.edit(index, QtWidgets.QAbstractItemView.AllEditTriggers, None):
                return
        from . import fmmenu
        fmmenu.rename(None, obj)        # no row to edit: the Rename box

    def remove(self):
        try:
            Gui.Selection.removeObserver(self._observer)
        except Exception as _fw_err:
            _fw_log("fmtree.py:1840", _fw_err)
        self._pull_timer.stop()
        try:
            self.tree.removeEventFilter(self)
            self.tree.selectionModel().selectionChanged.disconnect(self._pull_soon)
        except Exception as _fw_err:
            _fw_log("fmtree.py:1846", _fw_err)
        for action in self._step_actions:
            if alive(action):
                try:
                    action.triggered.disconnect(self._finish_tree_step)
                except (RuntimeError, TypeError) as error:
                    _fw_log("fmtree.py:step-unhook", error)
        self._step_actions.clear()
        self.fm.disconnect_source()
        self.hide()
        self.setParent(None)
        self.deleteLater()


def visible_row(label):
    """(viewport, rect) of the row showing label in the tree on screen, the ordered one when it is
    up, else None: for scripts that click rows by label."""
    from . import shell as shell_module
    manager = getattr(shell_module.shell(), "feature_manager", None)
    view = getattr(manager, "view", None)
    if view is None or not alive(view):
        return None
    model = view.fm

    def walk(parent):
        for row in range(model.rowCount(parent)):
            index = model.index(row, 0, parent)
            node = model.node(index)
            if not node.link:
                text = str(index.data(Qt.DisplayRole) or "")
                bare = text.split(" <")[0]
                if node.obj is not None and (getattr(node.obj, "Label2", "") or "") and bare.endswith(")"):
                    bare = bare[:-len(" (%s)" % node.obj.Label2)] if bare.endswith(" (%s)" % node.obj.Label2) else bare
                if label in (text, bare, sketchstatus.label_of(text), sketchstatus.label_of(bare)):
                    return index
                found = walk(index)
                if found is not None:
                    return found
        return None
    index = walk(QtCore.QModelIndex())
    if index is None:
        return None
    parent = index.parent()
    while parent.isValid():
        view.expand(parent)
        parent = parent.parent()
    view.scrollTo(index)
    return view.viewport(), view.visualRect(index)


class FeatureManager(QtCore.QObject):
    """Keeps the SolidWorks view over FreeCAD's tree while the look and the setting are on."""

    def __init__(self, shell):
        super().__init__(shell.window)
        self.shell = shell
        self.view = None
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(500)
        self.timer.timeout.connect(self.tick)
        self.timer.start()
        self._doc = None
        self.tick()

    def _tree(self):
        """FreeCAD's tree, also while the flyout tree has borrowed it from the pane."""
        pane = getattr(self.shell, "left_pane", None)
        tree = pane.tree_widget() if pane is not None and alive(pane) else None
        if tree is None and self.view is not None and alive(self.view) and alive(self.view.tree):
            tree = self.view.tree
        return tree

    def tick(self):
        tree = self._tree()
        if not (self.shell.enabled and enabled()) or tree is None or not alive(tree):
            self.drop()
            return
        if self.view is not None and (not alive(self.view) or self.view.tree is not tree):
            self.drop()
        if self.view is None:
            self.view = FeatureTree(self.shell, tree)
        else:
            self.view.place()
        doc = App.ActiveDocument
        name = doc.Name if doc is not None else None
        if name != self._doc:
            self._doc = name
            self.view.fm.soon()

    def drop(self):
        view = self.view
        if view is not None and alive(view):
            view.remove()
        elif view is not None:
            # its Qt object went with its parent: the selection observer would stay registered for good
            try:
                Gui.Selection.removeObserver(view._observer)
            except Exception as _fw_err:
                _fw_log("fmtree.py:1937", _fw_err)
        self.view = None

    def remove(self):
        self.timer.stop()
        self.drop()


try:                                    # treerebuild-050: before FreeCAD draws its first rebuild mark
    from . import treerebuild as _treerebuild
    _treerebuild.install()
except Exception as _fw_err:
    _fw_log("fmtree.py:treerebuild-install", _fw_err)
