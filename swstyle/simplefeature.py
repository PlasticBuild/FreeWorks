# SPDX-License-Identifier: LGPL-2.1-or-later
"""Shared machinery for the SolidWorks features made in Python (Scale, Dome, Cut with Surface...).

A feature is described once by a Spec: its properties (each with a field in the
PropertyManager), its selection boxes and a function that makes the new solid from the part
so far. This module makes the PartDesign feature, its tree entry, the PropertyManager with
live preview, Undo, and the command.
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
import FreeCADGui as Gui
import Part
from PySide import QtCore, QtWidgets

from . import bodynames, naming, pmboxes


def _error_css():
    """SolidWorks' red error line, readable on the dark look too (propertymanager.error_css)."""
    try:
        from . import propertymanager
        return propertymanager.error_css()
    except Exception:
        return "color: #c00000;"

SPECS = {}
WHOLE = ("Object", "Feature")     # picks of whole objects; "Object" turns a feature into its body


def _surface_only(obj):
    """True for an object whose shape is surfaces only (faces, no solid)."""
    try:
        shape = obj.Shape
        return bool(shape.Faces) and not shape.Solids
    except Exception:
        return False


_fw_incontext = True        # in-context picks are built in (below): asmincontext.install() leaves this module as it is


def _context():
    """(assembly, component being edited, its body) while a part is edited in an assembly, else None."""
    try:
        from . import asmincontext
        return asmincontext._context()
    except Exception as _fw_err:
        _fw_log("simplefeature.py:49", _fw_err)
        return None


def _picked_before():
    """What is selected when a command starts, each with its whole path. While a part is edited in an assembly (and is
    a file of its own) only what lies in that part, as the part's own features have it: a face named through the
    component was taken for one of the component itself, which FreeCAD refuses as a reference in the part."""
    from . import asmincontext
    ctx = asmincontext._front()
    if ctx is None:
        return Gui.Selection.getSelectionEx("", 0)
    return [s for s in Gui.Selection.getSelectionEx("*") if s.Object.Document is ctx[2].Document]


def _map_pick(obj, sub):
    """A component picked in the assembly, as a reference in the edited part (or obj itself)."""
    try:
        from . import asmincontext
        return asmincontext.map_pick(obj, sub)
    except Exception as _fw_err:
        _fw_log("simplefeature.py:59", _fw_err)
        return obj


_DELETE_KEYS = (0x01000007, 0x01000003)     # Qt.Key_Delete, Qt.Key_Backspace


def _keycode(event):
    k = event.key()
    return getattr(k, "value", k)


class PointGrid(QtWidgets.QTableWidget):
    """pkg465: SolidWorks' Table Driven Pattern point table: Point | X | Y. Point 0 (the reference) is
    filled in and read-only; type in the empty last row to add a point; Delete removes the selected
    points. Reads and writes the feature's "X Y per line" text, which is in millimeters; the cells are in the
    document's length unit."""
    textChanged = QtCore.Signal()
    MM = QtCore.Qt.UserRole         # the value as the text has it: the cell shows it rounded in an inch part
    REST = QtCore.Qt.UserRole + 1   # what a line has after its last column (Z)

    def __init__(self, text, columns, doc=None):
        super().__init__(0, 1 + len(columns))
        self._doc = doc
        self.setObjectName("SWPatternPointTable")
        self.setHorizontalHeaderLabels(["Point"] + columns)
        self.verticalHeader().setVisible(False)
        self.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)     # no column out of sight
        self.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        self.setMinimumHeight(150)
        self.setMaximumHeight(240)
        self._filling = False
        self.setPlainText(text)
        self.itemChanged.connect(self._edited)

    def _cell(self, text, editable, mm=None, rest=""):
        item = QtWidgets.QTableWidgetItem(text)
        item.setData(self.MM, mm)
        item.setData(self.REST, rest)
        flags = QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsSelectable
        item.setFlags(flags | QtCore.Qt.ItemIsEditable if editable else flags)
        return item

    def _shown(self, mm):
        """A value of the text as its cell shows it."""
        try:
            return mm if self._unit[1] == 1.0 else "%.6g" % (float(mm) / self._unit[1])
        except ValueError:
            return mm

    def setPlainText(self, text):
        from . import pmlength
        self._unit = pmlength.unit(self._doc)
        self.setToolTip("X and Y in %s. Another unit can be typed after the number." % self._unit[0])
        rows = [line.split() for line in str(text).replace(";", "\n").splitlines() if line.strip()] or [["0", "0"]]
        self._filling = True
        try:
            self.setRowCount(len(rows) + 1)
            for r, values in enumerate(rows + [[]]):
                last = r == len(rows)
                self.setItem(r, 0, self._cell("" if last else str(r), False))
                for c in range(1, self.columnCount()):
                    mm = values[c - 1] if c - 1 < len(values) else ""
                    self.setItem(r, c, self._cell(self._shown(mm), r != 0, mm,
                                                  " ".join(values[c:]) if c == self.columnCount() - 1 else ""))
        finally:
            self._filling = False

    def toPlainText(self):
        lines = []
        for r in range(self.rowCount()):
            cells = [self.item(r, c) for c in range(1, self.columnCount())]
            values = [(cell.data(self.MM) or "") if cell else "" for cell in cells]
            if not any(values):
                continue
            rest = cells[-1].data(self.REST) if cells[-1] else ""
            lines.append(" ".join([v or "0" for v in values] + ([rest] if rest else [])))
        return "\n".join(lines)

    def refresh(self, text):
        from . import pmlength
        if text.strip() != self.toPlainText().strip() or pmlength.unit(self._doc) != self._unit:
            self.setPlainText(text)

    def _renumber(self):
        self._filling = True
        try:
            for r in range(self.rowCount()):
                filled = any(self.item(r, c) and self.item(r, c).text().strip() for c in range(1, self.columnCount()))
                self.setItem(r, 0, self._cell(str(r) if filled or r == 0 else "", False))
        finally:
            self._filling = False

    def _edited(self, item):
        if self._filling or item.column() == 0:
            return
        from . import unitbox
        typed, was = item.text().strip(), item.data(self.MM) or ""
        value = unitbox.parse_length(typed.lstrip("="), *self._unit) if typed else None
        mm = "%.10g" % value if value is not None else was if typed else ""     # what is no length changes nothing
        self._filling = True
        try:
            item.setData(self.MM, mm)
            item.setText(self._shown(mm))
        finally:
            self._filling = False
        if mm == was:
            return
        if item.row() == self.rowCount() - 1 and mm:
            self._filling = True
            try:
                r = self.rowCount()
                self.insertRow(r)
                for c in range(self.columnCount()):
                    self.setItem(r, c, self._cell("", c > 0))
            finally:
                self._filling = False
        self._renumber()
        self.textChanged.emit()

    def event(self, event):
        # Delete / Backspace belong to the table (not FreeCAD's Delete command) while it has focus
        if event.type() == QtCore.QEvent.ShortcutOverride and _keycode(event) in _DELETE_KEYS:
            event.accept()
            return True
        return super().event(event)

    def keyPressEvent(self, event):
        if _keycode(event) in _DELETE_KEYS and self.state() == QtWidgets.QAbstractItemView.State.NoState:
            rows = sorted({i.row() for i in self.selectedItems() if 0 < i.row() < self.rowCount() - 1}, reverse=True)
            if rows:
                for r in rows:
                    self.removeRow(r)
                self._renumber()
                self.textChanged.emit()
                return
        super().keyPressEvent(event)


def _face_maker(holder, element, own, field=None):
    """pkg464: SolidWorks: a face clicked for Features to Pattern / Mirror is the feature that made it (the
    seed boss), not the last feature whose shape shows it (a pattern made after the boss). A copy's face is
    the pattern or mirror that made the copy."""
    try:
        from . import mirrorpm
        body = mirrorpm.body_of_obj(holder)
        if body is not None and element.startswith("Face"):
            copier = mirrorpm.copier_of_face(body, holder, element)
            if copier is not None and copier is not own and (field is None or _kind_ok(field, copier)):
                return copier
    except Exception as _fw_err:
        _fw_log("simplefeature.py:face-copier", _fw_err)
    try:
        from . import contextbar
        maker = contextbar.owner_feature(holder, element)
    except Exception as _fw_err:
        _fw_log("simplefeature.py:face-maker", _fw_err)
        return holder
    if maker is None or maker is own or not maker.isDerivedFrom("PartDesign::Feature"):
        return holder
    return maker


class Field:
    """One property and its PropertyManager field.

    kind: "length", "distance", "float", "angle", "bool", "enum", "icons", "pick", "vector".
    "icons" is an enum shown as SolidWorks' row of icon buttons (icons = {value: icon family}).
    "radio" is an enum shown as SolidWorks' column of option buttons under its heading (Type of Split).
    "button" is a push button with no property: action(obj) runs when it is clicked (Draft Analysis).
    For "pick", what = element prefixes accepted ("Face", "Edge", "Vertex") or "Object"
    (a whole solid/surface object picked in the tree or the view); many = more than one.
    """

    def __init__(self, name, kind, label, default=None, tip="", values=None, what=("Face",), many=False,
                 low=None, high=None, shown=None, box=None, optional=False, icons=None, action=None, legacy=None,
                 flip=False, group=False):
        # flip: a "bool" shown as SolidWorks' Reverse Direction button beside the field before it
        self.flip = flip
        # group: loose edges that chain into one curve show as one SelectionManager row,
        # "Open Group<1>" / "Closed Group<1>" (a sweep's path, guide curves), as SolidWorks lists them
        self.group = group
        self.name, self.kind, self.label, self.default, self.tip = name, kind, label, default, tip
        # the value a property added to a feature from an older file starts at (None: the default),
        # so a new row leaves old parts as they were
        self.legacy = legacy
        self.action = action
        self.optional = optional
        self.icons = icons or {}
        self.values, self.what, self.many = values or [], what, many
        self.low, self.high, self.shown, self.box = low, high, shown, box

    PROPERTY = {"int": "App::PropertyInteger", "text": "App::PropertyString", "skip": "App::PropertyString", "info": "App::PropertyString", "length": "App::PropertyLength", "distance": "App::PropertyDistance", "float": "App::PropertyFloat",
                "angle": "App::PropertyAngle", "bool": "App::PropertyBool", "enum": "App::PropertyEnumeration",
                "icons": "App::PropertyEnumeration", "radio": "App::PropertyEnumeration",
                "vector": "App::PropertyVector"}

    def property(self):
        if self.kind == "pick":
            # Global: tools may live outside the body (another body, a surface, a datum)
            return "App::PropertyLinkSubListGlobal" if self.what not in WHOLE else (
                "App::PropertyLinkListGlobal" if self.many else "App::PropertyLinkGlobal")
        return self.PROPERTY[self.kind]


def _trim(obj, name, trim):
    """Keep only what a pick box may hold together."""
    pairs = [(source, sub) for source, subs in getattr(obj, name) or []
             for sub in (subs if isinstance(subs, (list, tuple)) else [subs])]
    kept = trim(pairs) if pairs else pairs
    if kept != pairs:
        setattr(obj, name, [(source, [sub]) for source, sub in kept])


def _kind_ok(field, holder):
    """Whole-object boxes may name the kinds they take: field.kinds, TypeId prefixes (Wrap's Source
    Sketch takes sketches only; a click on a solid's edge left "Mounting Boss1" in it), or say it with field.fits(object)."""
    if getattr(field, "fits", None) is not None:
        return field.fits(holder)
    kinds = getattr(field, "kinds", None)
    return not kinds or getattr(holder, "TypeId", "").startswith(tuple(kinds))


class Spec:
    def __init__(self, command, title, label, tip, icon, pixmap, fields, compute, subtractive=False,
                 first_pick=None, needs_body=True, refine=True, panel=None, cache=False):
        self.command, self.title, self.label, self.tip = command, title, label, tip
        self.icon, self.pixmap, self.fields, self.compute = icon, pixmap, fields, compute
        self.subtractive, self.first_pick, self.needs_body = subtractive, first_pick, needs_body
        self.refine = refine           # False keeps split faces (Split Line)
        self.panel = panel             # a Panel subclass for a page that needs more than the fields
        self.cache = cache             # slow features keep results for unchanged inputs (fcache)
        self.opener = None             # callable(obj): opens another page for Edit Feature, True when it does
        self.relisted = None           # callable(obj, name): a pick changed the list in a box of whole objects
        self.internal = "".join(title.split())
        SPECS[self.internal] = self

    @property
    def type(self):
        return "PartDesign::FeatureSubtractivePython" if self.subtractive else "PartDesign::FeatureAdditivePython"


def elements(obj, field):
    """[(object, shape element)] of a pick field, in the feature's own coordinates (ownframe: what stands
    beside the body, or in another one, is not given in this body's coordinates)."""
    from . import ownframe
    value = getattr(obj, field, None)
    out = []
    if not value:
        return out
    if isinstance(value, App.DocumentObject):
        return [(value, ownframe.shape(value, obj))]
    for item in value:
        if isinstance(item, App.DocumentObject):
            out.append((item, ownframe.shape(item, obj)))
            continue
        source, subs = item
        subs = subs if isinstance(subs, (list, tuple)) else [subs]
        for sub in subs:
            shape = ownframe.shape(source, obj)
            out.append((source, _element(source, shape, sub, (obj, field)) if sub else shape))
    return out


def put_value(obj, name, value):
    """Sets a value from the page. A value that differs per configuration (its property follows the
    configuration table) is set in the configuration shown, as SolidWorks does for a configured
    dimension; set on the property, the table would put the old value straight back."""
    try:
        from . import configs, configmanager as cm
        if any(p == name for p, _e in obj.ExpressionEngine) and configs.configured(obj, name):
            t = cm.table(obj.Document)
            new = configs._number(value)
            if configs._number(getattr(obj, name)) != new:
                configs.set_cell(t, configs._alias_for(obj, name), new, [t.active()])
            return
    except Exception as _fw_err:
        _fw_log("simplefeature.py:configured value", _fw_err)
    setattr(obj, name, value)


def _signed(obj, name):
    """A length of an older file whose box now takes less than 0 (Fill Pattern's Margin): FreeCAD keeps such a
    property at 0 or more, so it is made again as a distance with what it held. Only as the file opens: Undo does not
    bring back a property taken out and put in again."""
    if obj.getTypeIdOfProperty(name) != "App::PropertyLength":
        return
    value, group, words = getattr(obj, name), obj.getGroupOfProperty(name), obj.getDocumentationOfProperty(name)
    formula = next((e for path, e in obj.ExpressionEngine or [] if path.lstrip(".") == name), None)
    obj.setExpression(name, None)
    obj.removeProperty(name)
    obj.addProperty("App::PropertyDistance", name, group, words)
    setattr(obj, name, value)
    if formula is not None:
        obj.setExpression(name, formula)


def _element(source, shape, sub, pick=None):
    """shape's sub-element. FreeCAD marks a pick it lost track of ("?Face2"), and Face2 may be any face now: nothing
    is built on it (pick: the feature that is built, and its box). The pick guard (persistrefs) looks for the face right
    after the rebuild and builds again. With the guard off the number counts, as long as nothing else has it now. The
    page only shows it, by its number."""
    name = sub.split(".")[-1]
    building = pick is not None and "Recompute" in getattr(pick[0], "State", ())      # (a page's stand-in has none)
    if building and name.startswith("?"):
        from . import picktrail, stalepicks
        if not picktrail.on():
            stalepicks.check(pick[0], pick[1], source, name.lstrip("?"))
            return shape.getElement(name.lstrip("?"))
        from . import persistrefs
        if persistrefs.as_saved(pick[0], pick[1], source, sub):     # lost in the file already: as it was saved
            return shape.getElement(name.lstrip("?"))
    if not name.startswith("?"):
        return shape.getElement(sub)
    if building:
        kind = {"F": "face", "E": "edge", "V": "vertex"}.get(name[1:2], "item")
        raise RuntimeError("The %s picked on %s is gone, or is cut in two. Edit the feature and select it again."
                           % (kind, source.Label))
    return shape.getElement(name.lstrip("?"))


def _valid(shape):
    """Shape.isValid() takes most of a second on a big result (a 200-instance pattern): there only
    the solids' volumes are checked, which a broken boolean fails too."""
    if len(shape.Faces) <= 300:
        return shape.isValid()
    try:
        solids = shape.Solids
        return bool(solids) and all(s.Volume > 1e-12 for s in solids)
    except Exception:
        return False


def _base_valid(base):
    try:
        return base is None or base.isNull() or _valid(base)
    except Exception:
        return True


def _imported(obj):
    """importcheck, when the feature stands on an imported solid (SLDPRT, STEP, IGES), else None."""
    try:
        from . import importcheck
        return importcheck if importcheck.refine_on() and importcheck.body_of(obj) is not None else None
    except Exception as err:
        _fw_log("simplefeature.py:imported", err)
        return None


def merged(obj, base, shape):
    """The new solid with the faces that continue each other made one, as FreeCAD's Refine does.

    FreeCAD merges in place, also the corners and edges a cut shares with the part before it. On an imported part that
    can damage them without an error, and every later feature is then wrong. There facemerge.tidy() tries it on a copy.
    The merge is not left out where only faces of the imported part itself would be merged: in a part saved before
    this rule, later features stand on the merged faces and edges."""
    try:
        if _imported(obj) is not None and base is not None and not base.isNull():
            from .facemerge import tidy
            return _faces_joined(obj, shape, base, tidy)
        return _faces_joined(obj, shape, base)
    except Exception as err:
        _fw_log("simplefeature.py:merged", err)
        return shape


def mended(obj, shape):
    """A cut of an imported part that came out broken, repaired; None when it cannot be. Corners that lie a little off
    their edges in the imported file can leave a cut whose faces do not close, though no material is wrong. FreeCAD's
    repair closes them. It counts only when the solid keeps its volume and its corners are not stretched."""
    check = _imported(obj)
    if check is None or shape.isNull() or not shape.Solids:
        return None
    try:
        if check.sound(shape):
            return shape
        copy, corner = shape.copy(), shape.getTolerance(1, Part.Vertex)
        limit = max(check.TOL_FLOOR, check.TOL_GROWTH * corner)
        copy.fix(1e-6, 1e-6, limit)
        if copy.isValid() and len(copy.Solids) == len(shape.Solids) and copy.getTolerance(1, Part.Vertex) <= limit \
                and abs(copy.Volume - shape.Volume) <= 1e-6 * abs(shape.Volume):
            return copy
    except Exception as err:
        _fw_log("simplefeature.py:mended", err)
    return None


def _waiting_shape(obj, base):
    """What a feature that waits for its picks holds: the part as it was. The first feature of a part has none, and
    with no shape at all FreeCAD put a red "Body: Tip shape is empty" up: it holds an empty one while its page is open.
    With no page open its picks are lost (a deleted sketch), and the red mark is right."""
    if base is not None and not base.isNull():
        return base
    from . import pickwait
    return Part.makeCompound([]) if pickwait._in_pm(obj) else Part.Shape()


def store(obj, shape, tool=None):
    """Sets a PartDesign Python feature's Shape and AddSubShape from shapes in global coordinates.

    FreeCAD gives a feature's Shape the feature's Placement, so a shape that carries its own
    (the part so far after a Pad on the Front plane, or a moved primitive) would be moved or
    turned. The feature takes the shape's Placement instead, as PartDesign's own features do,
    and AddSubShape is kept in the feature's coordinates (global = Placement * AddSubShape)."""
    place = shape.Placement if shape is not None and not shape.isNull() else App.Placement()
    obj.Placement = place
    if tool is None or tool.isNull():
        obj.AddSubShape = Part.Shape()
    else:
        local = tool.copy()
        local.Placement = place.inverse().multiply(tool.Placement)
        obj.AddSubShape = local
    if App.GuiUp and shape is not None and not shape.isNull():
        from . import quickpattern
        quickpattern.before(obj, shape)
    obj.Shape = shape


def take(obj, shape):
    """store() for a feature without an AddSubShape: one that hands on the part so far, or builds on it. FreeCAD puts the
    feature's Placement on a shape given to it during a rebuild, and drops the shape's own.
    A step that an earlier version saved turned stays as it was saved, see note_saved."""
    place = shape.Placement if shape is not None and not shape.isNull() else App.Placement()
    if getattr(obj, TURNED, False):
        if place.isIdentity() or not _turned_stays():
            setattr(obj, TURNED, False)     # it builds something of its own now, and is right from here on
        else:
            place = App.Placement()
    obj.Placement = place
    obj.Shape = shape


TURNED = "SavedTurned"      # on a step that an earlier version saved turned; Undo, Cancel and Delete take it along
_noted = {}                 # document name -> (the document, the IDs of its turned steps), once they were looked at


def _turned_stays():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("SavedTurnedStays", True)


def _points(shape):
    return [vertex.Point for vertex in shape.Vertexes]


def _same_points(a, b):
    return len(a) == len(b) and all((p - q).Length < 1e-6 for p, q in zip(a, b))


def _saved_flat(obj):
    """True for a step that hands on the part and lies in the file as the part without its Placement: turned."""
    base = getattr(obj, "Source", None) or getattr(obj, "BaseFeature", None)
    if base is None or not hasattr(base, "Shape") or not obj.Placement.isIdentity() or obj.Shape.isNull() \
            or base.Shape.isNull() or base.Shape.Placement.isIdentity():
        return False
    flat = Part.Shape(base.Shape)
    flat.Placement = App.Placement()
    mine = _points(obj.Shape)
    return _same_points(mine, _points(flat)) and not _same_points(mine, _points(base.Shape))


def note_saved(doc):
    """Once for each document, when it was opened or before its first rebuild: 0.5.4 turned a part begun on the Front or
    Right Plane at some steps, and the part was drawn on and used as it lay. Put right by a rebuild, it would turn without
    a message, and a cut drawn on a plane would miss it. So such a step stays as it was saved (switch SavedTurnedStays)."""
    held = _noted.get(doc.Name)
    if held is not None and held[0] is doc:
        for obj in doc.Objects if held[1] and _turned_stays() else ():
            if obj.ID in held[1] and TURNED not in obj.PropertiesList:
                _mark(obj)      # set within a step that was undone or cancelled, or File > Revert read the file again
        return
    turned = set()
    _noted[doc.Name] = doc, turned
    if not _turned_stays():
        return
    labels = []
    for obj in doc.findObjects("PartDesign::FeaturePython"):
        try:
            if getattr(obj, TURNED, False) or _saved_flat(obj):
                _mark(obj)
                turned.add(obj.ID)
                labels.append(obj.Label)
        except Exception as err:
            _fw_log("simplefeature.py:note_saved", err)
    if labels:
        App.Console.PrintWarning("FreeCAD: %s: an earlier version turned the part at %s. It stays as it was saved. To put it "
                                 "right, delete the step and insert it again.\n" % (doc.Label, ", ".join(sorted(labels))))


def _mark(obj):
    """The mark is no change of the user's: the file does not ask to be saved for it."""
    gdoc = Gui.getDocument(obj.Document.Name) if App.GuiUp else None
    changed = gdoc is not None and gdoc.Modified
    if TURNED not in obj.PropertiesList:
        obj.addProperty("App::PropertyBool", TURNED, "Base", "Saved turned by an earlier version, and kept so", 4 | 8)
    if not getattr(obj, TURNED):
        setattr(obj, TURNED, True)
    if gdoc is not None and not changed:
        gdoc.Modified = False


def lost_fillet_pick(obj):
    """A stale topological name must never resolve to a different face by index."""
    kind = getattr(obj, "SWStyleKind", "")
    if kind == "FullRoundFillet":
        names = ("SideFace1", "CenterFace", "SideFace2")
    elif kind == "FaceFillet":
        names = ("FaceSet1", "FaceSet2", "HelpPoint")
        if getattr(obj, "Method", "") == "Hold Line":
            names += ("HoldLine",)
    else:
        return None
    for name in names:
        for source, subs in getattr(obj, name, ()):
            if source is None or any("?" in sub for sub in subs):
                return name
    return None


LEAVES_OTHERS = "FwLeavesOthers"      # on features made since this fix: an older file is rebuilt as it was saved


def _others_kept():
    """Switch FeatureLeavesOtherBodies (Mod/FreeWorks, on)."""
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("FeatureLeavesOtherBodies", True)


def _measures(solid):
    return ((len(solid.Faces), len(solid.Edges), len(solid.Vertexes)), solid.Volume, solid.Area, solid.Length,
            solid.CenterOfMass)


def _same_corners(solid, other):
    cells = set()                   # each corner of other on a grid, rounded up and down
    for v in other.Vertexes:
        x, y, z = (math.floor(c * 1e4) for c in v.Point)
        cells.update((i, j, k) for i in (x, x + 1) for j in (y, y + 1) for k in (z, z + 1))
    return all(tuple(round(c * 1e4) for c in v.Point) in cells for v in solid.Vertexes)


def _unchanged(solids, before):
    """For each of solids the one of before it is, or is a copy of, else None. A copy counts: a remembered result
    (fcache) holds copies, so the same feature would join the faces in one rebuild and leave them in the next."""
    out = [next((b for b in before if s.isSame(b)), None) for s in solids]
    if None not in out or not before:
        return out
    known = [(b, _measures(b)) for b in before if not any(b is k for k in out)]
    for i, s in enumerate(solids):
        if out[i] is not None:
            continue
        counts, volume, area, length, middle = _measures(s)
        for b, (counts_b, volume_b, area_b, length_b, middle_b) in known:
            if (counts == counts_b and abs(volume - volume_b) <= 1e-8 * abs(volume_b)
                    and abs(area - area_b) <= 1e-8 * area_b and abs(length - length_b) <= 1e-8 * length_b
                    and (middle - middle_b).Length <= 1e-8 * max(length_b, 1.0) and _same_corners(s, b)):
                out[i] = b
                break
    return out


def _faces_joined(obj, result, base, join=Part.Shape.removeSplitter):
    """The result with its flush faces joined, by join. A body the feature did not change stays as it is: joined as well,
    it lost its Split Line, and its name in Solid Bodies with it."""
    if getattr(obj, LEAVES_OTHERS, False) and base is not None and not base.isNull():
        solids = result.Solids
        kept = _unchanged(solids, base.Solids) if len(solids) > 1 else []
        if any(k is not None for k in kept):
            return bodynames.compound([join(s) if k is None else k for s, k in zip(solids, kept)])
    return join(result)


class Feature:
    def __init__(self, obj, spec):
        obj.addProperty("App::PropertyString", "SWStyleKind", "Base", "Which FreeCAD feature this is")
        obj.SWStyleKind = spec.internal
        obj.setEditorMode("SWStyleKind", 2)
        self.setup(obj)
        if getattr(self.spec(obj), "hides", False):
            from . import surfacefeatures
            surfacefeatures.begin(obj)
        renew = getattr(self.spec(obj), "renew", None)      # what a feature has since a fix that changes its shape
        if renew is not None:
            renew(obj)
        if self.spec(obj).refine and _others_kept():
            obj.addProperty("App::PropertyBool", LEAVES_OTHERS, "Base", "Bodies this feature does not change keep their faces")
            setattr(obj, LEAVES_OTHERS, True)
            obj.setEditorMode(LEAVES_OTHERS, 2)
        obj.Proxy = self

    def spec(self, obj):
        return SPECS[obj.SWStyleKind]

    def setup(self, obj, restoring=False):
        spec = self.spec(obj)
        for name in getattr(spec, "signed", ()) if restoring else ():
            try:
                if name in obj.PropertiesList:
                    _signed(obj, name)
            except Exception as _fw_err:
                _fw_log("simplefeature.py:signed", _fw_err)
        for field in spec.fields:
            if field.kind == "button":
                continue
            if field.name not in obj.PropertiesList:
                obj.addProperty(field.property(), field.name, spec.title, field.tip or field.label)
                # legacy: the value an older file's feature gets (a function of the feature, or a value)
                legacy = field.legacy(obj) if callable(field.legacy) else field.legacy
                if field.kind in ("enum", "icons", "radio"):
                    setattr(obj, field.name, field.values)
                    if restoring and legacy in field.values:
                        setattr(obj, field.name, legacy)
                    elif field.default in field.values:
                        setattr(obj, field.name, field.default)
                elif restoring and legacy is not None:
                    setattr(obj, field.name, legacy)
                elif field.default is not None:
                    setattr(obj, field.name, field.default)
            elif field.kind in ("enum", "icons", "radio"):
                current = getattr(obj, field.name)
                setattr(obj, field.name, field.values)
                if current in field.values:
                    setattr(obj, field.name, current)

    def mustExecute(self, obj):
        from . import ownframe
        return lost_fillet_pick(obj) is not None and obj.isValid() or ownframe.left_behind(obj)

    def execute(self, obj):
        lost = lost_fillet_pick(obj)
        if lost:
            message = "Missing fillet reference in %s. Edit the fillet and reselect it." % lost
            _why_failed[_key(obj)] = message
            obj.Shape = Part.Shape()
            obj.AddSubShape = Part.Shape()
            raise RuntimeError(message)
        base = obj.BaseFeature.Shape if obj.BaseFeature is not None else Part.Shape()
        spec = self.spec(obj)
        if spec.needs_body and (base is None or base.isNull()):
            raise RuntimeError("%s needs a part" % spec.title)
        from . import ownframe, pickwait
        try:
            ckey = None
            if spec.cache:
                from . import fcache
                ckey = fcache.key(obj, base)
                hit = fcache.get(ckey)
            if ckey is not None and hit is not None:
                result, tool = hit
            else:
                with ownframe.reading(obj):
                    result, tool = spec.compute(obj, base)
                if ckey is not None and result is not None:
                    # keyed on the inputs as the build leaves them (a build may set a property)
                    fcache.put(fcache.key(obj, base), result, tool)
        except Exception as error:
            if not pickwait.waits(obj, error):
                _why_failed[_key(obj)] = str(error)
                raise
            store(obj, _waiting_shape(obj, base))        # the PM waits for its picks
            return
        pickwait.done(obj)
        _why_failed.pop(_key(obj), None)
        if result is None:
            _nothing.add(_key(obj))
            store(obj, _waiting_shape(obj, base))
            return
        _nothing.discard(_key(obj))
        if not result.isNull() and spec.refine:
            result = merged(obj, base, result)
        good = not result.isNull() and _valid(result)
        if not good:
            fixed = mended(obj, result)
            if fixed is not None:
                result, good = fixed, True
        if result.isNull() or (not good and _base_valid(base)):
            # a part that came in already broken (FreeCAD's Shell leaves some so) is not this
            # feature's error: SolidWorks flags only the feature that fails
            raise RuntimeError("%s could not be made with these settings" % spec.title)
        solids = result.Solids
        store(obj, solids[0] if len(solids) == 1 else (bodynames.compound(solids) if solids else result), tool)
        ownframe.stands(obj)

    def onChanged(self, obj, prop):
        if prop == "Suppressed" and hasattr(obj, "FwTaken"):
            from . import surfacefeatures
            surfacefeatures.switched(obj)

    def onDocumentRestored(self, obj):
        self.setup(obj, restoring=True)
        if lost_fillet_pick(obj):
            obj.Shape = Part.Shape()
            obj.AddSubShape = Part.Shape()
        obj.Proxy = self
        hook = getattr(SPECS.get(getattr(obj, "SWStyleKind", "")), "restored", None)
        if hook is not None:        # a feature that settles links once the whole file is read
            try:
                hook(obj)
            except Exception as _fw_err:
                _fw_log("simplefeature.py:restored", _fw_err)

    def dumps(self):
        return None

    def loads(self, state):
        return None


def _owner(view):
    """The object whose view provider is view (None when FreeCAD has not made it yet)."""
    for doc in App.listDocuments().values():
        for o in doc.Objects:
            try:
                if getattr(o, "SWStyleKind", "") in SPECS and o.ViewObject is not None and o.ViewObject.Proxy is view:
                    return o
            except Exception as _fw_err:
                _fw_log("simplefeature.py:267", _fw_err)
    return None


class View:
    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object

    def _spec(self, vobj=None):
        # FreeCAD may ask for the icon before attach() has run, and a view put back on a clean-saved
        # file never gets attach(): find the object this view belongs to
        if getattr(self, "Object", None) is None:
            if vobj is not None:
                self.Object = vobj.Object
            else:
                self.Object = _owner(self)
        return SPECS.get(getattr(getattr(self, "Object", None), "SWStyleKind", ""))

    def getIcon(self):
        spec = self._spec()
        if spec is None:
            return ""
        try:
            from . import icons
            icon = icons.family(spec.icon)
            if not icon.isNull():
                return icon         # a QIcon: FreeCAD reads a returned QPixmap as a QIcon
        except Exception as _fw_err:
            _fw_log("simplefeature.py:298", _fw_err)
        return ":/icons/%s.svg" % spec.pixmap

    def onDelete(self, vobj, subelements):
        """The surfaces the feature had taken in show again when it is deleted (SolidWorks)."""
        try:
            if hasattr(vobj.Object, "FwTaken") or vobj.Object.SWStyleKind in (
                    "ExtendSurface", "FilledSurface", "ReplaceFace", "ReplaceFaceSurface"):
                from . import surfacefeatures
                surfacefeatures.give_back(vobj.Object)
        except Exception as _fw_err:
            _fw_log("simplefeature.onDelete", _fw_err)
        return True

    def claimChildren(self):
        """The sketches the feature is made from stand under it in the tree (SolidWorks), for the pick fields its
        spec names. FreeCAD asks before attach() when a saved part opens."""
        obj = getattr(self, "Object", None)
        out = []
        if obj is None:
            return out
        spec = self._spec()
        for name in getattr(spec, "absorbs", ()):
            value = getattr(obj, name, None)
            for item in value if isinstance(value, (list, tuple)) else [value]:
                source = item[0] if isinstance(item, (list, tuple)) and item else item
                if getattr(source, "TypeId", "") == "Sketcher::SketchObject" and source not in out:
                    out.append(source)
        return out

    def setEdit(self, vobj, mode=0):
        if mode != 0:
            return None
        spec = self._spec(vobj)
        if spec and spec.opener and spec.opener(vobj.Object):
            return False            # its own page opens next, without FreeCAD's edit mode
        Gui.Control.showDialog(((spec and spec.panel) or Panel)(vobj.Object))
        return True

    def unsetEdit(self, vobj, mode=0):
        Gui.Control.closeDialog()
        return True

    def doubleClicked(self, vobj):
        ctx = _context()
        obj = vobj.Object
        if ctx is not None and obj.Document is ctx[2].Document and obj.Document is not App.ActiveDocument:
            from . import asmincontext
            return asmincontext.open_edit(ctx[0], ctx[1], obj)     # a part edited in the assembly: through the component
        Gui.ActiveDocument.setEdit(obj.Name)
        return True

    def dumps(self):
        return None

    def loads(self, state):
        return None


_LINES = ("App::Line", "PartDesign::Line")
_PLANES = ("App::Plane", "PartDesign::Plane")
DATUMS = _LINES + _PLANES + ("Part::DatumPlane", "Part::DatumLine", "PartDesign::CoordinateSystem",
                             "Part::LocalCoordinateSystem", "App::Origin")


def _under_preview(obj, element):
    """(input object, element) with the same edge or face as element of obj's shape, from what obj is built on."""
    try:
        el = obj.Shape.getElement(element)
        if el.ShapeType not in ("Edge", "Face"):
            return None

        def key(x):
            if x.ShapeType == "Edge":
                mid = x.valueAt(x.FirstParameter + (x.LastParameter - x.FirstParameter) / 2)
                return (round(x.Length, 5), tuple(sorted((round(v.Point.x, 4), round(v.Point.y, 4), round(v.Point.z, 4))
                                                        for v in x.Vertexes)), (round(mid.x, 4), round(mid.y, 4), round(mid.z, 4)))
            c = x.CenterOfMass
            return (round(x.Area, 5), (round(c.x, 4), round(c.y, 4), round(c.z, 4)))
        want = key(el)
        for o in obj.OutListRecursive:
            shape = getattr(o, "Shape", None)
            if o is obj or shape is None or shape.isNull():
                continue
            items = shape.Edges if el.ShapeType == "Edge" else shape.Faces
            for i, x in enumerate(items, 1):
                if key(x) == want:
                    return o, "%s%d" % (el.ShapeType, i)
    except Exception as _fw_err:
        _fw_log("simplefeature.py:under_preview", _fw_err)
    return None


def _accepts(field, element, holder=None):
    """Whole objects ("" in field.what) or elements whose name starts with one of field.what.
    SolidWorks: an axis counts as an edge pick and a plane as a face pick (Pattern Axis = an axis)."""
    fits = getattr(field, "fits", None)     # the box's own say (Thicken: a solid picked whole in the tree is no surface)
    if fits is not None and holder is not None and not fits(holder, element):
        return False
    if element == "":
        if holder is not None and "Edge" in field.what and getattr(holder, "TypeId", "") in _LINES:
            return True
        if holder is not None and "Face" in field.what and getattr(holder, "TypeId", "") in _PLANES:
            return True
        return "" in field.what
    return any(w and element.startswith(w) for w in field.what)


def surface_pick(holder, element):
    """Field.fits of a box for surfaces: a surface body, or a face. A plane has a face too, but is no surface."""
    return bool(element) or (_surface_only(holder) and getattr(holder, "TypeId", "") not in DATUMS)


def plane_or_surface_pick(holder, element):
    return surface_pick(holder, element) or getattr(holder, "TypeId", "") in _PLANES


def group_rows(value):
    """[(text, [pair indexes])] of a grouped pick box: whole objects and lone edges by name, each
    chain of two or more edges as one Open Group<n> / Closed Group<n> row (in pick order)."""
    pairs = []
    for item in (value if isinstance(value, (list, tuple)) else ([value] if value else [])):
        if isinstance(item, App.DocumentObject):
            pairs.append((item, ""))
            continue
        source, subs = item
        for sub in (subs if isinstance(subs, (list, tuple)) else [subs]):
            pairs.append((source, sub))
    edges = []
    for i, (source, sub) in enumerate(pairs):
        if sub and sub.split(".")[-1].startswith("Edge"):
            try:
                edges.append((i, Part.getShape(source, sub, needSubElement=True)))
            except Exception as _fw_err:
                _fw_log("simplefeature.py:363", _fw_err)
    chains = []
    if len(edges) > 1:
        try:
            for run in Part.sortEdges([e for _i, e in edges]):
                idx = [i for i, e in edges if any(e.isSame(r) for r in run)]
                chains.append((idx, Part.Wire(run).isClosed() if len(run) > 1 else False))
        except Exception:
            chains = []
    in_chain = {i: n for n, (idx, _c) in enumerate(chains) if len(idx) > 1 for i in idx}
    rows, done, number = [], set(), 0
    for i, pair in enumerate(pairs):
        if i in done:
            continue
        n = in_chain.get(i)
        if n is None:
            rows.append((_pick_text(pair if pair[1] else pair[0])[0], [i]))
            done.add(i)
            continue
        idx, closed = chains[n]
        number += 1
        rows.append(("%s Group<%d>" % ("Closed" if closed else "Open", number), list(idx)))
        done.update(idx)
    return rows


def _pick_text(item):
    if isinstance(item, App.DocumentObject):
        return [item.Label]
    source, subs = item
    subs = subs if isinstance(subs, (list, tuple)) else [subs]
    return ["%s.%s" % (source.Label, s) if s else source.Label for s in subs]


def base_element(obj, element, base=None):
    """The name, in obj's BaseFeature (or in base), of the element of obj's shape called element, or None."""
    base = base or obj.BaseFeature
    if base is None or not element:
        return None
    try:
        mine = obj.Shape.getElement(element)
    except Exception:
        return None
    kind = mine.ShapeType
    if kind == "Vertex":
        found = [i for i, v in enumerate(base.Shape.Vertexes) if v.Point.distanceToPoint(mine.Point) < 1e-7]
    elif kind == "Edge":
        found = [i for i, e in enumerate(base.Shape.Edges) if abs(e.Length - mine.Length) < 1e-7
                 and e.CenterOfMass.distanceToPoint(mine.CenterOfMass) < 1e-7]
    elif kind == "Face":
        found = [i for i, f in enumerate(base.Shape.Faces) if abs(f.Area - mine.Area) < 1e-7 * max(1.0, f.Area)
                 and f.CenterOfMass.distanceToPoint(mine.CenterOfMass) < 1e-7]
    else:
        return None
    return "%s%d" % (kind, found[0] + 1) if found else None


def _grown_element(obj, element, base=None):
    """base_element for a face or straight / round edge the feature itself has made larger or smaller (Thicken with
    Merge result lets the side faces grow): the one element of the BaseFeature on the same plane, cylinder,
    line or circle that shares a piece with it. None when there is none, or more than one."""
    base = base or obj.BaseFeature
    if base is None or not element.startswith(("Face", "Edge")):
        return None
    try:
        mine = obj.Shape.getElement(element)
        kind, found = mine.ShapeType, []
        for i, other in enumerate(base.Shape.Faces if kind == "Face" else base.Shape.Edges, 1):
            if not other.BoundBox.intersect(mine.BoundBox) or not _same_carrier(mine, other, kind):
                continue
            part = mine.common(other)
            if (part.Area if kind == "Face" else part.Length) > 1e-6:
                found.append(i)
    except Exception as err:
        _fw_log("simplefeature.py:grown element", err)
        return None
    return "%s%d" % (kind, found[0]) if len(found) == 1 else None


def _same_carrier(a, b, kind):
    """True when two faces lie on one plane or cylinder, or two edges on one line or circle."""
    a, b = (a.Surface, b.Surface) if kind == "Face" else (a.Curve, b.Curve)
    if type(a) is not type(b):
        return False
    def on_axis(p, q, way):
        return (p - q).cross(way).Length < 1e-6
    if isinstance(a, Part.Plane):
        return a.Axis.cross(b.Axis).Length < 1e-9 and abs((a.Position - b.Position).dot(a.Axis)) < 1e-7
    if isinstance(a, Part.Cylinder):
        return (abs(a.Radius - b.Radius) < 1e-7 and a.Axis.cross(b.Axis).Length < 1e-9
                and on_axis(a.Center, b.Center, a.Axis))
    if isinstance(a, Part.Line):
        return a.Direction.cross(b.Direction).Length < 1e-9 and on_axis(a.Location, b.Location, a.Direction)
    if isinstance(a, Part.Circle):
        return (abs(a.Radius - b.Radius) < 1e-7 and a.Axis.cross(b.Axis).Length < 1e-9
                and (a.Center - b.Center).Length < 1e-7)
    return False


class _IconRow(QtWidgets.QWidget):
    """SolidWorks' row of icon buttons for one choice (Wrap Type: Emboss, Deboss, Scribe)."""
    changed = QtCore.Signal()

    def __init__(self, field, value):
        super().__init__()
        self.setObjectName("SWStyle_%s" % field.name)
        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        self.group = QtWidgets.QButtonGroup(self)
        self.buttons = {}
        try:
            from . import icons
        except Exception:
            icons = None
        for name in field.values:
            b = QtWidgets.QToolButton(self)
            b.setObjectName("SWStyle_%s_%s" % (field.name, name.replace(" ", "")))
            b.setCheckable(True)
            b.setAutoRaise(True)
            b.setToolTip(name)
            spec = field.icons.get(name, "")
            if callable(spec):
                icon = spec()           # a picture drawn here (no pack family for it)
            else:
                icon = icons.family(spec) if icons is not None else None
            if icon is not None and not icon.isNull() and (icons is None or icons.paints(icon)):
                b.setIcon(icon)
                b.setIconSize(QtCore.QSize(28, 28))
            else:
                b.setText(name)
            b.setChecked(name == value)
            self.group.addButton(b)
            lay.addWidget(b)
            self.buttons[name] = b
            b.toggled.connect(lambda on: on and self.changed.emit())
        lay.addStretch(1)

    def value(self):
        try:
            for name, b in self.buttons.items():
                if b.isChecked():
                    return name
        except RuntimeError:
            pass        # latepick050: the page closed and Qt deleted its buttons
        return next(iter(self.buttons), "")

    def set(self, value):
        b = self.buttons.get(value)
        if b is not None and not b.isChecked():
            b.blockSignals(True)
            b.setChecked(True)
            b.blockSignals(False)


class _RadioColumn(_IconRow):
    """SolidWorks' option buttons for one choice, one under the other (Split Line's Type of Split)."""

    def __init__(self, field, value):
        QtWidgets.QWidget.__init__(self)
        self.setObjectName("SWStyle_%s" % field.name)
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(8, 0, 0, 0)
        lay.setSpacing(2)
        self.group = QtWidgets.QButtonGroup(self)
        self.buttons = {}
        for name in field.values:
            b = QtWidgets.QRadioButton(name, self)
            b.setObjectName("SWStyle_%s_%s" % (field.name, name.replace(" ", "")))
            b.setChecked(name == value)
            self.group.addButton(b)
            lay.addWidget(b)
            self.buttons[name] = b
            b.toggled.connect(lambda on: on and self.changed.emit())


_why_failed = {}     # (doc, name) -> what the last build of the feature said when it failed
_nothing = set()     # (doc, name) of the features whose last build had not enough picks to make anything


def _key(obj):
    try:
        return (obj.Document.Name, obj.Name)
    except Exception:
        return (None, None)


def why_failed(obj):
    """The words of the failed build (FreeCAD's status of a Python feature is just "Error"), as
    SolidWorks says on the page why the feature cannot be made."""
    text = ""
    try:
        text = obj.getStatusString()
    except Exception:
        pass
    if text.strip() in ("", "Error", "Invalid", "Touched"):
        text = _why_failed.get(_key(obj)) or text
    return text


def _fw_retyped(spin):
    """True when the field's text is not what its value shows: a number typed and not taken yet.
    An untouched field is left alone (taking its rounded text again moved linked values: Flex's
    Radius 26.74 turned a typed Angle back to 89.99)."""
    try:
        return spin.text() != spin.prefix() + spin.textFromValue(spin.value()) + spin.suffix()
    except Exception:
        return True


_made = set()       # (doc, name) of features a page made and has not OK'd yet
_made_by = {}       # the same: the title of the Undo step that made it
_focus_next = [None]    # the box the next page starts in (a button on another page that opened it)


def focus_next(name):
    """The next page opened starts with its box name taking the picks (once)."""
    _focus_next[0] = name


def drop_made(doc, name):
    """Cancel: take out the feature name if a page made it and has not OK'd it (True when it was one)."""
    made = (doc.Name, name) in _made
    _made.discard((doc.Name, name))
    obj = doc.getObject(name)
    from . import pickwait
    pickwait.forget(doc.Name, name)     # a later feature given the same name does not inherit its wait text
    title = _made_by.pop((doc.Name, name), None)
    if made and obj is not None and title:      # a pattern's page closes that step and opens one of its own: without
        from . import asmincontext              # this Ctrl+Z after Cancel brought the cancelled pattern back
        if asmincontext.take_back(doc, name, title):
            obj = None
    if made and obj is not None:
        try:
            for parent in obj.InList:
                if parent.TypeId == "PartDesign::Body":
                    parent.removeObject(obj)
            doc.removeObject(name)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: cancel: %r\n" % (error,))
    return made


class Panel:
    """A PropertyManager made from the Spec's fields."""

    def __init__(self, obj):
        self.obj = obj
        self.spec = SPECS[obj.SWStyleKind]
        try:
            self._was_shown = bool(obj.ViewObject.Visibility)
        except Exception:
            self._was_shown = True
        # pkg242: editing a feature (double-click, Edit Feature) opened no undo step: Cancel kept the
        # page's changes and Undo after OK took out the feature itself. An edit is one undo step now.
        try:
            doc = obj.Document
            from . import straystep
            straystep.close()
            if (doc.Name, obj.Name) not in _made and not doc.HasPendingTransaction:
                doc.openTransaction("Edit %s" % obj.Label)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: edit transaction: %r\n" % (error,))
        renew = getattr(self.spec, "renew", None)
        if renew is not None and renew(obj):        # made by an older version: the present way from now on
            obj.Document.recompute()
        self.widgets = {}
        self.lists = {}
        self.active = None
        self._fw_groups = {}        # each group of the page: its fields
        boxes, order = {}, []
        for field in self.spec.fields:
            title = field.box or self.spec.title
            if title not in boxes:
                box = QtWidgets.QWidget()
                box.setWindowTitle(title)
                QtWidgets.QFormLayout(box)
                boxes[title] = box
                order.append(box)
            self._fw_groups.setdefault(title, (boxes[title], []))[1].append(field)
            self._add(boxes[title].layout(), field)
        self.error = QtWidgets.QLabel("")
        self.error.setWordWrap(True)
        self.error.setStyleSheet(_error_css())
        # at the foot of the page, in a group that is always there (a hidden group would hide why OK is refused)
        foot = [box for box, fields in self._fw_groups.values() if any(f.shown is None for f in fields)]
        (foot or order)[-1].layout().addRow(self.error)
        # the last box keeps its own height: the task pane gave it the spare room, so its pick
        # heading sat far below the box title with an empty gap (Wrap's Pull Direction)
        order[-1].setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Maximum)
        if self.spec.command == "SWStyle_ExtendSurface":
            for box in order:       # SolidWorks packs its three groups (Edges/Faces to Extend got the spare room)
                box.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Maximum)
        # a group the page starts with that is not a field (the Fillet Type tiles of the fillet kinds)
        self.head = None
        maker = getattr(self.spec, "head_box", None)
        if maker is not None:
            try:
                self.head = maker(obj)
            except Exception as _fw_err:
                _fw_log("simplefeature.py:head_box", _fw_err)
            if self.head is not None:
                order.insert(0, self.head)
        # a group the page ends with that is not a field (surfacescope-050: Feature Scope of the surface cuts)
        maker = getattr(self.spec, "tail_box", None)
        if maker is not None:
            try:
                tail = maker(obj)
            except Exception as _fw_err:
                tail = None
                _fw_log("simplefeature.py:tail_box", _fw_err)
            if tail is not None:
                order.append(tail)
        order[0].setProperty("swstyle_pm_title", getattr(self.spec, "pm_title", None) or self.spec.title)
        order[0].setProperty("swstyle_pm_icon", self.spec.icon)
        self.form = order if len(order) > 1 else order[0]
        self.busy = False
        first = self.spec.first_pick or next((f.name for f in self.spec.fields if f.kind == "pick"), None)
        if first is not None and getattr(obj, first):
            # filled from what was picked before the command: the next empty box takes the clicks,
            # as in SolidWorks
            first = next((f.name for f in self.spec.fields if f.kind == "pick" and not getattr(obj, f.name)
                          and _on(f, obj)), first)
        if first is not None and not _on([f for f in self.spec.fields if f.name == first][0], obj):
            first = next((f.name for f in self.spec.fields if f.kind == "pick" and _on(f, obj)), None)
        wanted, _focus_next[0] = _focus_next[0], None
        if wanted and any(f.name == wanted and f.kind == "pick" and _on(f, obj) for f in self.spec.fields):
            first = wanted
        if first is not None:
            self._activate(first)
        self._show()
        for ms in (0, 150):         # the task pane puts its groups round the page's boxes after this
            QtCore.QTimer.singleShot(ms, lambda page=self: _widgets_alive(page) and page._groups())
        Gui.Selection.clearSelection()
        Gui.Selection.addObserver(self)
        try:
            # a box of faces (Dome's Faces to dome, Face Fillet's sets...): a click by a face's edge
            # stays on the face (facehover gives the edge otherwise, and the box refused it)
            from . import facehover
            facehover.faces_only(self, Panel._takes_faces_only)
        except Exception:
            pass

    def _add(self, form, field):
        obj = self.obj
        if field.kind == "button":
            widget = QtWidgets.QPushButton(field.label)
            widget.setObjectName("SWStyle_%s" % field.name)
            widget.setToolTip(field.tip or field.label)
            widget.clicked.connect(lambda checked=False, f=field: self._run(f))
            form.addRow(widget)
            self.widgets[field.name] = widget
            return
        value = getattr(obj, field.name)
        if field.kind == "pick":
            widget = QtWidgets.QListWidget()
            widget.setMaximumHeight(64 if field.many else 40)
            widget.setToolTip(field.tip or field.label)
            widget.setObjectName("SWStyle_%s" % field.name)
            widget.itemSelectionChanged.connect(lambda name=field.name: self._activate(name))
            widget.installEventFilter(self._focus_filter(field.name))
            pmboxes.bind(widget, lambda row, n=field.name: self.remove_item(n, row), lambda n=field.name: self.clear_items(n))
            heading = QtWidgets.QLabel(field.label)
            form.addRow(heading)
            if field.box and field.label == field.box:
                heading.hide()          # the group's own title already names the box (SolidWorks)
            form.addRow(widget)
            self.lists[field.name] = widget
            self.__dict__.setdefault("headings", {})[field.name] = heading
        elif field.kind == "bool" and field.flip and self._beside_last(form, field):
            widget = self.widgets[field.name]
            widget.setChecked(bool(value))
            widget.toggled.connect(self._changed)
        elif field.kind == "bool":
            widget = QtWidgets.QCheckBox(field.label)
            widget.setChecked(bool(value))
            widget.toggled.connect(self._changed)
            form.addRow(widget)
        elif field.kind == "enum":
            widget = QtWidgets.QComboBox()
            widget.addItems(field.values)
            widget.setCurrentText(str(value))
            widget.currentIndexChanged.connect(self._changed)
            form.addRow(field.label, widget)
        elif field.kind == "icons":
            widget = _IconRow(field, str(value))
            widget.changed.connect(self._changed)
            form.addRow(widget)
        elif field.kind == "radio":
            heading = QtWidgets.QLabel(field.label)
            form.addRow(heading)
            heading.setVisible(bool(field.label))       # radios that are their group's whole content
            if field.box and field.label == field.box:
                heading.hide()          # the group's own title already names the options (SolidWorks)
            widget = _RadioColumn(field, str(value))
            widget.changed.connect(self._changed)
            form.addRow(widget)
            self.__dict__.setdefault("headings", {})[field.name] = heading
        elif field.kind == "info":
            widget = QtWidgets.QLabel(str(value))
            widget.setWordWrap(True)
            heading = QtWidgets.QLabel(field.label)
            form.addRow(heading)
            form.addRow(widget)
            # an empty message area shows nothing, not a bare "Messages" heading (look audit AA4)
            widget._fw_heading = heading
            heading.setVisible(bool(str(value)))
            widget.setVisible(bool(str(value)))
        elif field.kind == "int":
            widget = QtWidgets.QSpinBox()
            widget.setRange(field.low if field.low is not None else 1, field.high if field.high is not None else 10000)
            widget.setValue(int(value))
            widget.setKeyboardTracking(False)
            self._note_typed(widget)
            widget.valueChanged.connect(self._changed)
            form.addRow(field.label, widget)
        elif field.kind == "skip":
            # SolidWorks' Instances to Skip: a box listing the skipped instances; while it is active a
            # pink dot marks every instance in the graphics area and a click on one skips it (or brings
            # it back). The feature keeps the list as text, "(2,1) (5,1)"
            widget = QtWidgets.QListWidget()
            widget.setMaximumHeight(60)
            widget.setToolTip(field.tip or "Click the pink dots in the graphics area to skip instances")
            widget.setObjectName("SWStyle_%s" % field.name)
            widget.installEventFilter(self._focus_filter(field.name))
            widget.viewport().installEventFilter(self._focus_filter(field.name, click=True))
            pmboxes.bind(widget, lambda row, n=field.name: self.remove_item(n, row), lambda n=field.name: self.clear_items(n))
            if not (field.box and field.label == field.box):
                form.addRow(QtWidgets.QLabel(field.label))
            form.addRow(widget)
            self.lists[field.name] = widget
        elif field.kind == "text" and getattr(field, "grid", None):
            # pkg465: SolidWorks' point table (Table Driven Pattern): Point | X | Y, point 0 filled in
            widget = PointGrid(str(value), list(field.grid), self.obj.Document)
            widget.textChanged.connect(self._text_later)
            form.addRow(widget)
        elif field.kind == "text":
            widget = QtWidgets.QPlainTextEdit(str(value))
            widget.setMaximumHeight(110)
            widget.setToolTip(field.tip or field.label)
            widget.textChanged.connect(self._text_later)
            heading = QtWidgets.QLabel(field.label)
            form.addRow(heading)
            form.addRow(widget)
            self.__dict__.setdefault("headings", {})[field.name] = heading     # hidden with its box
        elif field.kind == "vector":
            widget = []
            for axis in "xyz":
                spin = self._spin(field, getattr(value, axis), "length")
                form.addRow("%s %s" % (field.label, axis.upper()), spin)
                widget.append(spin)
        else:
            widget = self._spin(field, float(value), field.kind)
            form.addRow(field.label, widget)
        # every field can be found by name (checks, the PC's click runs); a name of its own, so the
        # pages that look up "SWStyle_<name>" widgets (the Extrude page's End Condition...) skip it
        for i, w in enumerate(widget if isinstance(widget, list) else [widget]):
            try:
                if isinstance(w, QtWidgets.QWidget) and not w.objectName():
                    w.setObjectName("SWField_%s%s" % (field.name, "XYZ"[i] if isinstance(widget, list) else ""))
            except Exception as _fw_err:
                App.Console.PrintLog("FreeCAD: field name: %r\n" % (_fw_err,))
        self.widgets[field.name] = widget
        if isinstance(widget, (QtWidgets.QSpinBox, QtWidgets.QDoubleSpinBox)):
            widget._fw_shown = widget.value()       # what the box started with (_note_typed)

    def _beside_last(self, form, field):
        """Puts SolidWorks' Reverse Direction button to the left of the last row's value box
        (Dome: beside Distance). False when the last row has no value box."""
        try:
            from . import pmvalues
            row = form.rowCount() - 1
            item = form.itemAt(row, QtWidgets.QFormLayout.FieldRole)
            last = item.widget() if item is not None else None
            if not isinstance(last, QtWidgets.QAbstractSpinBox):
                return False
            button = QtWidgets.QToolButton()
            button.setObjectName("SWStyle_%s" % field.name)
            button.setCheckable(True)
            button.setAutoRaise(True)
            button.setIcon(pmvalues.reverse_icon())
            button.setToolTip(field.tip or field.label)
            button.setAccessibleName(field.label)
            holder = QtWidgets.QWidget()
            lay = QtWidgets.QHBoxLayout(holder)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(2)
            form.removeItem(item)
            lay.addWidget(button)
            lay.addWidget(last, 1)
            form.setWidget(row, QtWidgets.QFormLayout.FieldRole, holder)
            self.widgets[field.name] = button
            return True
        except Exception as error:
            App.Console.PrintLog("FreeCAD: reverse button: %s\n" % error)
            return False

    def _spin(self, field, value, kind):
        if kind == "float":
            from .pmspin import TrimSpin
            spin = TrimSpin()       # "1.000", and a finer factor in full (0.03937, 1.0035)
            spin.shown = 3
        else:
            spin = QtWidgets.QDoubleSpinBox()
        low = field.low if field.low is not None else (0.0 if kind in ("length",) else -100000.0)
        spin.setRange(low, field.high if field.high is not None else 100000.0)
        # the value keeps its own digits (10.125 mm, 9.5254 mm); a length or an angle still shows the part's
        # decimals (pmlength). Two decimals here rounded every other value of the feature when one was changed.
        spin.setDecimals(8 if kind == "float" else 10)
        spin.setSuffix({"length": " mm", "distance": " mm", "angle": " deg"}.get(kind, ""))
        spin.setValue(value)
        # the value is taken when Enter, Tab or a click elsewhere ends the typing (arrows at once): a
        # rebuild on each key took "1" of "180" and the rest of the typing was lost (Sweep's Twist value)
        spin.setKeyboardTracking(False)
        self._note_typed(spin)
        spin.valueChanged.connect(self._changed_soon)
        spin.setToolTip(field.tip or field.label)
        return spin

    def _note_typed(self, spin):
        """Only a box that was changed is written to the feature: one the user changed (_fw_typed, also back to the
        number it once showed), or one the page filled in without a signal (it no longer holds _fw_shown)."""
        def note(_value, panel=self, box=spin):
            if not panel.busy:
                box._fw_typed = True
        spin.valueChanged.connect(note)

    def _focus_filter(self, name, click=False):
        panel = self

        class Filter(QtCore.QObject):
            def eventFilter(self, watched, event):
                if not isinstance(event, QtCore.QEvent):
                    return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
                if event.type() == QtCore.QEvent.FocusIn or (click and event.type() == QtCore.QEvent.MouseButtonPress):
                    panel._activate(name)
                return False
        self._keep = getattr(self, "_keep", []) + [Filter()]
        return self._keep[-1]

    def _activate(self, name):
        self.active = name
        for other, widget in self.lists.items():
            pmboxes.mark(widget, other == name)
        self._skip_dots()

    # --- Instances to Skip (a "skip" field): the pink dots
    def _skip_field(self):
        return next((f for f in self.spec.fields if f.kind == "skip" and f.name == self.active), None)

    def _skip_set(self, field):
        from . import patterns
        return patterns.parse_skip(getattr(self.obj, field.name, "") or "")

    def _skip_sites(self):
        field = self._skip_field()
        sites = getattr(self.spec, "skip_sites", None)
        if field is None or sites is None:
            return []
        gone, frame = self._skip_set(field), self._frame()
        return [(key, frame.multVec(point), key in gone) for key, point in sites(self.obj)]

    def _frame(self):
        """Where the part being edited stands in the view: it can be moved or turned."""
        from . import asmincontext
        return asmincontext.body_frame(self.obj.getParentGeoFeatureGroup())

    def _skip_dots(self):
        dots = getattr(self, "_dots", None)
        try:
            if dots is None:
                if self._skip_field() is None:
                    return
                from .patternpm import SkipDots
                dots = self._dots = SkipDots(self._skip_sites, self._skip_toggle)
            dots.show(self._skip_field() is not None and "Invalid" not in self.obj.State)
        except Exception as _fw_err:
            _fw_log("simplefeature.py:skip-dots", _fw_err)

    def _skip_toggle(self, key):
        field = self._skip_field()
        if field is None or self._alive() is None:
            return
        from . import patterns
        gone = self._skip_set(field)
        gone ^= {key}
        setattr(self.obj, field.name, patterns.format_skip(gone))
        self._changed()

    def _skip_hit(self, name, sub, point):
        """True when a click in the graphics area is on the edited pattern itself: the pattern
        picked as itself, or its body picked as Body + "Pattern.Face12" with the point on the
        pattern's shape. A click on any other body or feature is not a skip (the skip dots take
        their own clicks before this)."""
        try:
            doc = self.obj.Document
            holder = doc.getObject(name)
            if holder is None:
                return False
            for part in (sub or "").split(".")[:-1]:
                found = doc.getObject(part)
                if found is not None:
                    holder = found
            if holder is self.obj:
                return True
            body = next((p for p in self.obj.InList if p.TypeId == "PartDesign::Body"), None)
            if body is None or holder is not body or body.Tip is not self.obj:
                return False
            shape = self.obj.Shape
            if shape.isNull():
                return False
            reach = 1e-3 * max(1.0, shape.BoundBox.DiagonalLength)
            return shape.distToShape(Part.Vertex(point))[0] <= reach
        except Exception as _fw_err:
            _fw_log("simplefeature.py:skip-hit", _fw_err)
            return False

    def _skip_near(self, point):
        """A click on the part while Instances to Skip is active: the instance nearest the point
        (not the seed), when the point is nearer to it than to any other instance or the seed."""
        sites = getattr(self.spec, "skip_sites", None)
        if sites is None:
            return None
        found = [(key, p) for key, p in sites(self.obj)]
        if not found:
            return None
        seed = getattr(self.spec, "skip_seed", None)
        best = min(found, key=lambda kp: (kp[1] - point).Length)
        if seed is not None:
            try:
                if (seed(self.obj) - point).Length < (best[1] - point).Length:
                    return None
            except Exception as _fw_err:
                _fw_log("simplefeature.py:skip-seed", _fw_err)
        return best[0]

    def remove_item(self, name, row):
        """Delete in a pick box: the item at row goes (SolidWorks)."""
        field = [f for f in self.spec.fields if f.name == name][0]
        if field.kind == "skip":
            from . import patterns
            keys = sorted(patterns.parse_skip(getattr(self.obj, name, "") or ""))
            if 0 <= row < len(keys):
                setattr(self.obj, name, patterns.format_skip(set(keys) - {keys[row]}))
            self._activate(name)
            self._changed()
            return
        current = getattr(self.obj, name)
        if field.what in WHOLE:
            if field.many:
                items = list(current or [])
                if 0 <= row < len(items):
                    items.pop(row)
                setattr(self.obj, name, items)
            else:
                setattr(self.obj, name, None)
        else:
            pairs = []
            for source, subs in current or []:
                for e in (subs if isinstance(subs, (list, tuple)) else [subs]):
                    pairs.append((source, e))
            grouped = getattr(self, "_rows", {}).get(name) if getattr(field, "group", False) else None
            if grouped is not None and 0 <= row < len(grouped):
                # a group row: all of its edges go
                gone = set(grouped[row])
                pairs = [p for i, p in enumerate(pairs) if i not in gone]
            elif 0 <= row < len(pairs):
                removed = getattr(self.spec, "removed", None)
                if removed is not None:         # what the feature keeps beside this pick goes with it
                    removed(self.obj, name, row)
                pairs.pop(row)
            setattr(self.obj, name, [(so, [e]) for so, e in pairs])
        self._activate(name)
        self._changed()

    def clear_items(self, name):
        """Clear Selections in a pick box."""
        field = [f for f in self.spec.fields if f.name == name][0]
        if field.kind == "skip":
            setattr(self.obj, name, "")
            self._activate(name)
            self._changed()
            return
        setattr(self.obj, name, [] if (field.many or field.what not in WHOLE) else None)
        self._activate(name)
        self._changed()

    # selection
    def _takes_faces_only(self):
        """True while the active box takes faces (or vertices) but no edges."""
        if self.active is None or self._alive() is None:
            return False
        try:
            first = self.form[0] if isinstance(self.form, list) else self.form
            if not first.isVisible():
                return False            # the page is closed
        except RuntimeError:
            return False
        field = next((f for f in self.spec.fields if f.name == self.active), None)
        if field is None or field.kind != "pick" or isinstance(field.what, str):
            return False                # whole objects: which element is hit does not matter
        return bool(field.what) and "Edge" not in field.what

    def _drop_observer(self):
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("simplefeature.py:728", _fw_err)

    def _alive(self):
        """The feature and its document still exist and the page is still the open task dialog
        (closed through the confirmation corner, the page may never get reject/_close)."""
        try:
            name = self.obj.Document.Name
        except (ReferenceError, RuntimeError, AttributeError):
            self._drop_observer()
            return None
        if name not in App.listDocuments():
            self._drop_observer()
            return None
        if getattr(self, "_fw_closed", False) or not _widgets_alive(self):
            # latepick050: the page closed (by its own OK/Cancel, or another command closed the task panel and Qt
            # deleted its boxes): a pick queued before that, and every later pick, must not reach it
            self._drop_observer()
            return None
        return name

    def addSelection(self, doc, name, sub, point):
        own = self._alive()
        if own is not None and self.active is not None and doc != own and self._context_pick(doc, name, sub):
            return
        if own is None or doc != own or self.active is None:
            return
        if self._skip_field() is not None:
            # Instances to Skip active: a click on an instance skips it (or brings it back)
            if point is not None:
                at = App.Vector(*point)

                def skip_here():
                    if self._alive() is None:
                        return
                    Gui.Selection.clearSelection()
                    here = self._frame().inverse().multVec(at)
                    if not self._skip_hit(name, sub, here):
                        return      # a click on another body or feature skips nothing (review b9)
                    key = self._skip_near(here)
                    if key is not None:
                        self._skip_toggle(key)
                QtCore.QTimer.singleShot(0, skip_here)
            return
        QtCore.QTimer.singleShot(0, lambda: self._alive() and self._picked(doc, name, sub))

    def _context_pick(self, doc, name, sub):
        """Another component picked in the assembly while this part is edited in it (Join, Cavity...):
        it goes in through a reference in the part. True when handled."""
        ctx = _context()
        if ctx is None or doc != ctx[0].Document.Name:
            return False
        field = next((f for f in self.spec.fields if f.name == self.active), None)
        if field is None or field.what not in WHOLE:
            return False
        top = App.getDocument(doc).getObject(name)
        mapped = _map_pick(top, sub)
        if mapped is top:
            return False

        def take(binder=mapped, field=field):
            if self._alive() is None:
                return
            Gui.Selection.clearSelection()
            current = getattr(self.obj, field.name)
            if field.many:
                items = list(current or [])
                items = [i for i in items if i != binder] if binder in items else items + [binder]
                setattr(self.obj, field.name, items)
            else:
                setattr(self.obj, field.name, None if current == binder else binder)
            try:
                self._changed()
            except Exception:
                self.obj.Document.recompute()
        QtCore.QTimer.singleShot(0, take)
        return True

    def _picked(self, doc_name, name, sub):
        field = [f for f in self.spec.fields if f.name == self.active][0]
        doc = self.obj.Document
        top = doc.getObject(name)
        path = sub.split(".")
        element = path[-1]
        holder = top
        for part in path[:-1]:
            found = doc.getObject(part)
            if found is not None:
                holder = found
        if holder is None:
            return
        if holder == self.obj:
            # A click on what this feature shows (it is the tip while it is edited): the same
            # element of the part before it, found by its geometry
            under = None
            if getattr(self.obj, "BaseFeature", None) is None and field.what not in WHOLE:
                # a surface feature has no part before it: the input surface under the preview (Filled Surface's
                # Merge result shows the patch joined to the tube it closes; features-428 lost 3 of 4 edge clicks)
                under = _under_preview(self.obj, element)
                if under is None:
                    return
                holder, element = under
            elif field.what == "Feature" and element.startswith("Face"):
                # numbered on the part with the copies: its own number on the part before them
                from . import mirrorpm
                under = mirrorpm.element_before(self.obj, mirrorpm.body_of_obj(self.obj), holder, element)
                if under is None:
                    mirrorpm.copy_only()
                    return
                holder, element = under
            else:
                mapped = (base_element(self.obj, element) or _grown_element(self.obj, element)
                          if field.what not in WHOLE else None)
                if mapped is None and field.what not in WHOLE:
                    return
                holder, element = self.obj.BaseFeature, mapped or element
            if holder is None:
                return
        solid = holder.isDerivedFrom("PartDesign::Feature")         # else a sketch, a plane, a curve or a surface
        whole = not element and field.what != "Object"
        # a first feature, or a surface beside the part, may use what stands further down but isn't made from it
        after = holder.TypeId != "PartDesign::Body" and (self._made_of_it(holder) or self._comes_after(holder) and (
            self.obj.BaseFeature is not None or whole and field.what == "Feature"))
        if after and (whole or not solid):
            # rebuilt after this feature (SolidWorks rolls back to the feature being edited); it was taken for
            # the feature before this one: a later sketch put a boss in the Reference sketch box, and a click on a
            # later sketch's line put the boss's edge of the same number into the Loft's Centerline box
            self._say_after(holder)
            return
        if after and solid and element and field.what != "Object":
            # The part shows its last feature while an earlier one is edited, and that numbers the faces and edges
            # its own way: the same place on the part before this feature, never the same number
            under = self._before_this(holder, element, field)
            if under is None:
                self._say_after(holder, element)
                return
            holder, element = under
        # Elements of the part so far are taken from the feature before this one
        if holder.TypeId == "PartDesign::Body" or (self.obj.BaseFeature is not None and holder in
                                                   self._later_or_self()):
            holder = self.obj.BaseFeature
        route = getattr(self.spec, "route", None)
        if route is not None:
            # the Spec may send a pick to the box it belongs in (a plane to Split Line's
            # splitting box, the part's face after it to the faces to split)
            try:
                name = route(self.obj, field.name, holder, element)
            except Exception:
                name = field.name
            if name and name != field.name:
                field = [f for f in self.spec.fields if f.name == name][0]
                self._activate(name)
        Gui.Selection.clearSelection()
        if field.name in getattr(self.spec, "no_datums", ()) and holder.TypeId in DATUMS:
            return              # a plane or an axis is no profile and no path (Sweep, Loft)
        if (field.name in getattr(self.spec, "whole_surfaces", ()) and element.startswith("Face")
                and "" in field.what and _surface_only(holder)):
            element = ""        # SolidWorks: a click on a surface body takes the whole surface (Thicken)
        if field.what in WHOLE:
            if field.what == "Feature" and field.name == "Features" and element.startswith(("Face", "Edge")):
                holder = _face_maker(holder, element, self.obj, field)     # pkg464
            if not _kind_ok(field, holder):
                return      # a box for one kind of object (Wrap's Source Sketch) takes nothing else (SolidWorks)
            if field.name == "Features":
                from . import smcopies
                if smcopies.refused(holder):
                    return
                if smcopies.is_option(holder):
                    holder = smcopies.cut_of(holder)    # it has no row: the cut stands for both
            if field.what == "Object" and holder.TypeId.startswith("PartDesign::") and holder.TypeId != "PartDesign::Body":
                holder = holder.getParentGeoFeatureGroup() or holder
            current = getattr(self.obj, field.name)
            if field.many:
                items = list(current or [])
                items = [i for i in items if i != holder] if holder in items else items + [holder]
                setattr(self.obj, field.name, items)
                relisted = getattr(self.spec, "relisted", None)
                if relisted is not None:
                    relisted(self.obj, field.name)
            else:
                taken = None if current == holder else holder
                setattr(self.obj, field.name, taken)
                if taken is not None:
                    self._advance(field)     # pkg433: a one-item sketch or body box hands on too (Split Line, Wrap)
        else:
            if not _accepts(field, element, holder):
                return
            alone = not field.many
            take = getattr(self.spec, "take", None)
            if take is not None:
                # the Spec may turn a pick into what its box holds (Fill Boundary: a sketch's line stands for the
                # sketch), let it take the place of the others, or leave it
                taken = take(self.obj, field.name, holder, element)
                if taken is None:
                    return
                element, alone = taken[0], alone or taken[1]
            pairs = []
            for source, subs in getattr(self.obj, field.name) or []:
                for s in (subs if isinstance(subs, (list, tuple)) else [subs]):
                    pairs.append((source, s))
            key = (holder, element)
            same = getattr(field, "same", None)     # a box of bodies: another face of a body in it stands for that body
            if same is not None and key not in pairs:
                key = same(self.obj, pairs, key) or key
            added = key not in pairs
            if key in pairs:
                pairs.remove(key)
            elif not alone:
                pairs.append(key)
            else:
                pairs = [key]
            setattr(self.obj, field.name, [(s, [e]) for s, e in pairs])
            if added and (not field.many or (field.name in getattr(self.spec, "hand_on", ())
                                             and not element.startswith("Edge"))):
                self._advance(field)
        self._changed()

    def _advance(self, field):
        """SolidWorks: a box that takes one item hands the clicks on to the next empty box."""
        picks = [f for f in self.spec.fields if f.kind == "pick" and _on(f, self.obj)]
        if field not in picks:
            return
        i = picks.index(field)
        for nxt in picks[i + 1:] + picks[:i]:
            if not getattr(self.obj, nxt.name):
                self._activate(nxt.name)
                return

    def _made_of_it(self, holder):
        """True when holder is made from this feature (a curve on its edges): picking it would be a loop."""
        try:
            return self.obj in holder.OutListRecursive
        except Exception:           # FreeCAD: there is a loop already
            return False

    def _comes_after(self, holder):
        """True when holder is rebuilt after this feature: further down the part, or made from it."""
        return holder != self.obj and (holder in self._later_or_self() or self._made_of_it(holder))

    def _before_this(self, holder, element, field):
        """An element of a later feature's shape as (object, element) of the part before this one; None: not there."""
        base = self.obj.BaseFeature
        if base is None or holder not in self._later_or_self():
            return None
        if field.what == "Feature":
            from . import mirrorpm
            return mirrorpm.element_before(self.obj, mirrorpm.body_of_obj(self.obj), holder, element)
        name = base_element(holder, element, base) or _grown_element(holder, element, base)
        return (base, name) if name else None

    def _say_after(self, holder, element=""):
        """The status bar: why a click put nothing into the box."""
        Gui.Selection.clearSelection()
        made = holder
        if element:                 # the feature that made this face, not the last one of the part
            try:
                from . import contextbar
                made = contextbar.owner_feature(holder, element) or holder
            except Exception as _fw_err:
                _fw_log("simplefeature.py:later face", _fw_err)
        text = ("%s comes after %s. Select something before it." % (made.Label, self.obj.Label)
                if self._comes_after(made) else "Select something before %s." % self.obj.Label)
        try:
            Gui.getMainWindow().statusBar().showMessage(text, 4000)
        except Exception as _fw_err:
            _fw_log("simplefeature.py:later pick", _fw_err)

    def _later_or_self(self):
        body = self.obj.getParentGeoFeatureGroup()
        if body is None:
            return [self.obj]
        group = list(body.Group)
        return group[group.index(self.obj):] if self.obj in group else [self.obj]

    def _text_later(self):
        if not hasattr(self, "_text_timer"):
            self._text_timer = QtCore.QTimer()
            self._text_timer.setSingleShot(True)
            self._text_timer.timeout.connect(self._changed)
        self._text_timer.start(600)

    def _sync_grids(self):
        """pkg465: the point tables show what the feature holds (point 0 is worked out on rebuild, Read a
        file fills the table)."""
        for field in self.spec.fields:
            w = self.widgets.get(field.name)
            if isinstance(w, PointGrid):
                try:
                    w.refresh(str(getattr(self.obj, field.name)))
                except (RuntimeError, AttributeError) as _fw_err:
                    _fw_log("simplefeature.py:grid", _fw_err)

    def _run(self, field):
        try:
            if field.action is not None:
                try:
                    field.action(self.obj)
                finally:                    # a file of points can be read and still have something to say
                    self._sync_grids()
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: %s: %s\n" % (field.label, error))
            self._tell(str(error))

    def _tell(self, text):
        """The page's own message, at its foot, scrolled into view (SolidWorks shows why OK was refused where it can
        be read)."""
        self.error.setText(text)
        self.error.setVisible(True)
        try:
            w = self.error.parentWidget()
            while w is not None and not isinstance(w, QtWidgets.QScrollArea):
                w = w.parentWidget()
            if w is not None:
                from . import safe_later as _sl; _sl.later(0, lambda a=w, e=self.error: a.ensureWidgetVisible(e), self, "error")
        except Exception as _fw_err:
            App.Console.PrintLog("FreeCAD: message: %r\n" % (_fw_err,))

    def _changed_soon(self, *args):
        """A typed value is taken when the typing ends (Enter, Tab, a click in the next box), inside
        the box's own key or focus handling. The rebuild runs just after, from the event loop: a slow
        rebuild run inside that handling (Tooling Split) crashed FreeCAD on the next key in the next box
        (QAbstractSpinBox::keyPressEvent, video follow-along mold tools, 3 of 3 runs)."""
        if self.busy or getattr(self, "_fw_change_due", False) or getattr(self, "_fw_closed", False):
            return
        self._fw_change_due = True

        def run(panel=self):
            if not getattr(panel, "_fw_change_due", False):
                return          # accept() took it already
            panel._fw_change_due = False
            if getattr(panel, "_fw_closed", False) or not _widgets_alive(panel):
                return          # the page closed (Enter = OK): its boxes are gone (video_mo MO9)
            try:
                panel.obj.Name
            except Exception:
                return          # the page closed and its feature went
            panel._changed()
        QtCore.QTimer.singleShot(0, run)

    def _changed(self, *args):
        self._fw_change_due = False
        if self.busy:
            return
        if getattr(self, "_fw_closed", False) or not _widgets_alive(self):
            return      # latepick050: a pick or box signal after the page closed (its boxes are gone)
        obj = self.obj
        for field in self.spec.fields:
            widget = self.widgets[field.name]
            trim = getattr(field, "trim", None)     # a box that takes certain picks together only (Thicken: two points)
            if trim is not None:
                _trim(obj, field.name, trim)
            if field.kind in ("pick", "info", "button", "skip"):
                continue
            if field.kind == "bool":
                setattr(obj, field.name, widget.isChecked())
            elif field.kind == "enum":
                setattr(obj, field.name, widget.currentText())
            elif field.kind in ("icons", "radio"):
                setattr(obj, field.name, widget.value())
            elif field.kind == "vector":
                setattr(obj, field.name, App.Vector(*(w.value() for w in widget)))
            elif field.kind == "text":
                setattr(obj, field.name, widget.toPlainText())
            elif getattr(widget, "_fw_typed", False) or widget.value() != getattr(widget, "_fw_shown", None):
                put_value(obj, field.name, widget.value())
                widget._fw_shown, widget._fw_typed = widget.value(), False
        obj.Document.recompute()
        self._sync_grids()
        if getattr(self, "_fw_closed", False) or not _widgets_alive(self):
            return      # a slow rebuild (Tooling Split) let the page's own Enter = OK close it meanwhile
        self._preview()
        self._show()

    def _show(self):
        obj = self.obj
        for field in self.spec.fields:
            widget = self.widgets[field.name]
            if field.kind == "skip":
                from . import patterns
                keys = sorted(patterns.parse_skip(getattr(obj, field.name, "") or ""))
                pairs = getattr(self.spec, "skip_pairs", False)
                widget.clear()
                widget.addItems(["(%d, %d)" % ij if pairs else "(%d)" % ij[0] for ij in keys])
            if field.kind == "pick":
                widget.blockSignals(True)
                widget.clear()
                value = getattr(obj, field.name)
                items = value if isinstance(value, (list, tuple)) else ([value] if value else [])
                if getattr(field, "group", False):
                    rows = group_rows(value)
                    self._rows = dict(getattr(self, "_rows", {}), **{field.name: [r for _t, r in rows]})
                    widget.addItems([text for text, _r in rows])
                else:
                    for item in items:
                        widget.addItems(_pick_text(item))
                widget.blockSignals(False)
            if field.kind == "info":
                text = str(getattr(obj, field.name))
                widget.setText(text)
                if field.shown is None:
                    widget.setVisible(bool(text))
                    if getattr(widget, "_fw_heading", None) is not None:
                        widget._fw_heading.setVisible(bool(text))
            if field.kind in ("icons", "radio"):
                widget.set(str(getattr(obj, field.name)))
            if field.shown is not None:
                on = bool(field.shown(obj))
                for w in (widget if isinstance(widget, list) else [widget]):
                    w.setVisible(on)
                    form = w.parentWidget().layout() if w.parentWidget() else None
                    label = form.labelForField(w) if isinstance(form, QtWidgets.QFormLayout) else None
                    if label is not None:
                        label.setVisible(on)
                heading = getattr(self, "headings", {}).get(field.name)
                if heading is not None:         # not under a group title that says the same
                    heading.setVisible(on and bool(field.label) and field.label != field.box)
        active = [f for f in self.spec.fields if f.name == getattr(self, "active", None)]
        if active and not _on(active[0], obj):
            # a switch hid the box taking the clicks (Split Line's Type): the first shown empty box takes them
            shown = [f for f in self.spec.fields if f.kind == "pick" and _on(f, obj)]
            pick = next((f for f in shown if not getattr(obj, f.name)), shown[0] if shown else None)
            if pick is not None:
                self._activate(pick.name)
        bad = "Invalid" in obj.State
        self.error.setText(why_failed(obj) if bad else "")
        self.error.setVisible(bad)
        if getattr(self, "_dots", None) is not None:
            self._skip_dots()
        self._groups()
        hook = getattr(self.spec, "after_show", None)
        if hook is not None:
            try:
                hook(self)
            except Exception as _fw_err:
                _fw_log("simplefeature.py:after_show", _fw_err)

    def _groups(self):
        """Hides the groups that have nothing in them that applies now, title and all, and shows the others."""
        if getattr(self, "_fw_closed", False):
            return
        for box, fields in self._fw_groups.values():
            group = box.parentWidget()
            while group is not None and not group.inherits("QSint::ActionGroup"):
                group = group.parentWidget()
            on = any(_on(f, self.obj) for f in fields)
            if group is not None and group.isHidden() == on:
                group.setVisible(on)

    def getStandardButtons(self):
        return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel

    def _preview(self, on=None):
        """Show preview: a ShowPreview field shows or hides the result while the PM is open; once
        it closes the result shows again."""
        try:
            obj = self.obj
            if "ShowPreview" not in obj.PropertiesList or getattr(obj, "ViewObject", None) is None:
                return
            shown = bool(obj.ShowPreview) if on is None else on
            obj.ViewObject.Visibility = shown
            self._show_before(on is None and not shown)
        except Exception as _fw_err:
            _fw_log("simplefeature.py:962", _fw_err)

    def _show_before(self, show):
        """Preview off while the page is open: the part as it was before this feature stays on screen, to look at
        and pick from (its view is hidden while this feature stands on it, so the whole part went away)."""
        before = getattr(self.obj, "BaseFeature", None)
        view = getattr(before, "ViewObject", None)
        if view is None:
            return
        if show:
            if getattr(self, "_before_was", None) is None:
                self._before_was = bool(view.Visibility)
            view.Visibility = True
        elif getattr(self, "_before_was", None) is not None:
            view.Visibility = self._before_was
            self._before_was = None

    def _shown_after(self):
        """Once the page closes the result shows, unless a later feature carries the part on: an
        edited feature in the middle goes back as it was (it stayed shown over the finished part)."""
        try:
            body = next((p for p in self.obj.InList if p.TypeId == "PartDesign::Body"), None)
            if body is None or body.Tip is None or body.Tip is self.obj:
                return True
            return self._was_shown
        except Exception:
            return True

    def _close(self):
        self._fw_closed = True          # a rebuild still queued from the last typed value must not run now
        self._fw_change_due = False
        if getattr(self, "_dots", None) is not None:
            try:
                self._dots.remove()
            except Exception as _fw_err:
                _fw_log("simplefeature.py:skip-dots-close", _fw_err)
            self._dots = None
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("simplefeature.py:968", _fw_err)
        self._preview(self._shown_after())
        hook = getattr(self.spec, "after_close", None)
        if hook is not None:
            try:
                hook(self)
            except Exception as _fw_err:
                _fw_log("simplefeature.py:after_close", _fw_err)
        Gui.ActiveDocument.resetEdit()
        Gui.Control.closeDialog()
        try:
            body = next((p for p in self.obj.InList if p.TypeId == "PartDesign::Body"), None)
            if body is not None and body.Tip is not None and body.Tip is not self.obj:
                _show_tip(body)         # the finished part again (OK on an edit in the middle left it hidden)
        except Exception as _fw_err:
            _fw_log("simplefeature.py:close-tip", _fw_err)

    def _fw_before_commit(self):
        """Optional work after input validation while the edit can still be cancelled. False: OK is refused
        (the page says why in self.error)."""
        used = getattr(self.spec, "taken_in", None)
        if used is not None and hasattr(self.obj, "FwTaken"):
            from . import surfacefeatures
            surfacefeatures.take(self.obj, used(self.obj))

    def accept(self):
        doc = self.obj.Document
        try:
            from . import pmvalues as _fw_pmv
            _fw_pmv.hide_lists()
        except Exception as _fw_err:
            App.Console.PrintLog("FreeCAD: value list: %r\n" % (_fw_err,))
        # a number still being typed when the check is clicked counts, as in SolidWorks (the fields take
        # their value when the typing ends, and a click on OK does not end it)
        for w in list(self.widgets.values()):
            for x in (w if isinstance(w, list) else [w]):
                try:
                    if isinstance(x, QtWidgets.QAbstractSpinBox) and not x.keyboardTracking() and _fw_retyped(x):
                        x.interpretText()
                except Exception as _fw_err:
                    App.Console.PrintLog("FreeCAD: typed value: %r\n" % (_fw_err,))
        # text and table cells wait until the typing pauses: OK within that time closed the page without them
        typed = getattr(self, "_text_timer", None)
        waits = typed is not None and typed.isActive()
        if waits:
            typed.stop()
        if waits or getattr(self, "_fw_change_due", False):
            self._changed()     # a value taken just now whose rebuild has not run yet
        doc.recompute()
        missing = [f.label for f in self.spec.fields if f.kind == "pick" and not f.optional
                   and _on(f, self.obj) and not getattr(self.obj, f.name)]
        # pkg453: a page whose picks are each optional but not all at once (Table Driven Pattern: features,
        # faces or bodies) says what it still needs; OK with nothing picked made a feature that did nothing
        need = None
        if not missing and getattr(self.spec, "need", None) is not None:
            try:
                need = self.spec.need(self.obj)
            except Exception as _fw_err:
                App.Console.PrintLog("FreeCAD: need: %r\n" % (_fw_err,))
        if not missing and not need:
            need = _still_waits(self.obj, self.spec)
        if "Invalid" in self.obj.State or missing or need:
            self._tell(why_failed(self.obj) if "Invalid" in self.obj.State
                       else ("Pick: %s" % ", ".join(missing)) if missing else need)
            return False
        if self._fw_before_commit() is False:
            return False
        doc.commitTransaction()
        _made.discard((doc.Name, self.obj.Name))
        self._close()
        return True

    def reject(self):
        self._drop_observer()
        doc = self.obj.Document
        name = self.obj.Name
        made = (doc.Name, name) in _made
        try:
            body = next((p for p in self.obj.InList if p.TypeId == "PartDesign::Body"), None) if made else None
        except Exception:
            body = None
        adopted = _adopted.pop((doc.Name, name), None)
        solid = body.BaseFeature if made and body is not None and adopted == body.Name else None
        started = body.Name if body is not None else ""
        from . import asmincontext
        asmincontext.cancel(doc)
        if started and solid is None and doc.getObject(started) is None:
            body = None         # the part's first body, made with this feature
        elif solid is not None and doc.getObject(adopted) is None:
            body = None         # the part made around the solid went with the step; what is shown does not come back by itself
            try:
                if solid.ViewObject is not None and not solid.ViewObject.Visibility:     # set again, a group hides it
                    solid.ViewObject.Visibility = True
            except ReferenceError:
                pass            # the copy of a repeated solid went too
        elif solid is not None and _undo_adopt(doc, body, name, self.spec.title):
            body = None
        elif made and adopted is None and doc.getObject(name) is not None:
            # pkg441: the page's own step was closed on the way (Wrap, Flex, Split, Intersect, Scale), so
            # Cancel took the feature out as a second "Delete" step and Ctrl+Z brought it back. SolidWorks:
            # Cancel leaves nothing to undo, so the page's own step is undone instead
            asmincontext.take_back(doc, name, self.spec.title)
        # SolidWorks: Cancel on a new feature leaves nothing. A pick or a page step can close the
        # opening transaction early (Full Round Fillet: Esc kept the feature), so a feature this page
        # made and the abort did not take out is taken out here
        drop_made(doc, name)
        doc.recompute()
        if made and body is not None:
            _show_tip(body)
        self._close()
        return True


_adopted = {}        # {(doc, feature): body} a body made for a first feature on a plain solid


def _no_redo(doc, obj):
    """Cancel undid a step, and Redo offered it. FreeCAD empties that list at the first change of a new step: one is
    made on obj (any other object when it went with the step) and taken back, which leaves no step of its own."""
    try:
        if not doc.RedoCount or doc.HasPendingTransaction:
            return
        there = doc.Objects
        obj = obj if obj in there else next(iter(there), None)
        if obj is None:
            return
        doc.openTransaction("Cancel")
        try:
            obj.Label2 = obj.Label2 + " "
        finally:
            doc.abortTransaction()
    except Exception as _fw_err:
        _fw_log("simplefeature.py:no redo", _fw_err)


def _undo_adopt(doc, body, name, title="Body"):
    """SolidWorks: Cancel leaves nothing. The body adopt() made around the plain solid for this feature goes
    again by undoing the step it was made in (its own "Body" step, or the one of the feature with this title: the solid's
    visibility, placement and links as they were, no new undo step), when the body holds nothing else; else it is taken
    out by hand."""
    try:
        from . import teardown
        if not teardown.doc_alive(doc):
            return False
    except Exception as _fw_err:
        _fw_log("simplefeature.py:alive", _fw_err)
    try:
        from . import solidbody
        more = {o.Name for o in body.Group if o.TypeId != "PartDesign::FeatureBase" and o.Name != name}
        if more - solidbody.came_along(body):
            return False
        if doc.UndoNames and doc.UndoNames[0] in ("Body", title):
            solid = body.BaseFeature
            doc.undo()
            _no_redo(doc, solid)
            feat = doc.getObject(name)
            if feat is not None:            # made outside the aborted step: it was left on its own
                doc.removeObject(name)
                _made.discard((doc.Name, name))
            doc.recompute()
            return True
        if more:
            return False
        solid = body.BaseFeature
        feat = doc.getObject(name)
        doc.openTransaction("Cancel")
        if feat is not None:
            body.removeObject(feat)
            doc.removeObject(name)
        body.BaseFeature = None
        body.removeObjectsFromDocument()
        doc.removeObject(body.Name)
        doc.commitTransaction()
        if solid is not None and getattr(solid, "ViewObject", None) is not None:
            solid.ViewObject.Visibility = True
        return True
    except Exception as _fw_err:
        _fw_log("simplefeature.py:undo_adopt", _fw_err)
        return False


def _still_waits(obj, spec):
    """What the feature needs before it makes anything, "" when it does. A pick that only one of the page's choices
    needs (a sweep's profile, Scale about a coordinate system) is marked optional: the page waits for it without a
    word, and OK made a feature that did nothing."""
    from . import pickwait
    if not pickwait.message(obj) and _key(obj) not in _nothing:
        return ""
    obj.touch()             # asked again: it may have been said about a closed file of the same name
    obj.Document.recompute()
    if pickwait.message(obj) or _key(obj) not in _nothing:
        return pickwait.message(obj)
    first = next((f for f in spec.fields if f.kind == "pick" and _on(f, obj)), None)
    if first is not None and not getattr(obj, first.name):
        return "Pick: %s" % first.label
    return "There are not enough picks to make the feature yet"


def _show_tip(body):
    """The part as it was: the new feature hid the body's last feature, and taking the feature out
    does not show that one again (Cancel on Dome left the part hidden)."""
    try:
        tip = body.Tip
        if tip is not None and tip.ViewObject is not None and not tip.ViewObject.Visibility:
            tip.ViewObject.show()
    except Exception:
        pass


# --------------------------------------------------------------------------- making
def body_of(doc):
    try:
        body = Gui.ActiveDocument.ActiveView.getActiveObject("pdbody")
    except Exception:
        body = None
    if body is None:
        bodies = [o for o in doc.Objects if o.TypeId == "PartDesign::Body"]
        body = bodies[0] if len(bodies) == 1 else None
    return body


def has_solid(body):
    try:
        tip = body.Tip
        if tip is None:
            tip = getattr(body, "BaseFeature", None)
        if tip is None:
            return False
        # The Features tab asks on every refresh. Avoid wrapping all the
        # solids of a compound just to decide whether this command is live.
        shape = tip.Shape
        return not shape.isNull() and shape.countElement("Solid") > 0
    except Exception:
        return False


def ready(spec, doc):
    """The command is live the SolidWorks way: a body to put it in, with a solid when the
    feature works on one (greyed in an empty part instead of warning after the click)."""
    body = body_of(doc)
    if body is None:
        from . import solidbody          # a Part or imported solid is the body, the SolidWorks way
        return solidbody.loose_solid(doc) is not None or (_starts_body(spec) and _loose_surface(doc)) \
            or spec.command in STARTS_EMPTY
    return not spec.needs_body or has_solid(body)


STARTS_BODY = {"SWStyle_Thicken"}
# SolidWorks' Insert > Part works in an empty part too (the usual start of a derived part): it makes the
# part's first body instead of being greyed
STARTS_EMPTY = {"SWStyle_InsertPart"}
STARTS_OWN = set()          # Freeshape cages: a part without a body gets one for them, also beside an imported solid


def _starts_body(spec):
    """A solid-making feature that works without a solid (Thicken): it may start the part's first body."""
    return spec.command in STARTS_BODY


def _loose_surface(doc):
    """A surfaces-only part (no body, no solid): Thicken and the like start its first solid body."""
    for o in doc.Objects:
        try:
            if o.TypeId.startswith(("Sketcher::", "App::", "PartDesign::")) or not hasattr(o, "Shape"):
                continue
            sh = o.Shape
            if not sh.isNull() and sh.Faces and not sh.Solids:
                return True
        except Exception as _fw_err:
            _fw_log("simplefeature.py:1102", _fw_err)
            continue
    return False


def make(spec, doc=None, picks=None, edit=True, **values):
    """A new feature in the active body; picks = {field: [(obj, "Face1"), ...] or obj}.
    While a part is edited in an assembly it goes in that part, and its PM opens through the component."""
    if edit and App.GuiUp and _context() is not None:
        from . import asmincontext
        doc = asmincontext.begin(doc)
    return _make(spec, doc, picks, edit, **values)


def _make(spec, doc=None, picks=None, edit=True, **values):
    doc = doc or App.ActiveDocument
    body = body_of(doc) if doc is not None else None
    held = False
    if body is None and doc is not None:
        from . import solidbody          # first feature on a Part or imported solid: it becomes the body's base
        own = spec.command in STARTS_OWN and not any(o.TypeId == "PartDesign::Body" for o in doc.Objects)
        solid = None if own else solidbody.loose_solid(doc)
        if solid is not None:
            held = True                  # in the feature's own step: SolidWorks takes both back with one Undo
            doc.openTransaction(spec.title)
            body = solidbody.adopt(doc, solid, step=False)
            picks = solidbody.picks_on(body, picks)
        if body is not None and edit:
            _adopted[doc.Name] = body.Name   # Cancel on this first feature takes the new body out too
        if body is None and (own or _starts_body(spec) and _loose_surface(doc) or spec.command in STARTS_EMPTY):
            if not held:
                held = True
                doc.openTransaction(spec.title)
            body = doc.addObject("PartDesign::Body", "Body")      # the part's first solid body
            try:
                Gui.ActiveDocument.ActiveView.setActiveObject("pdbody", body)
            except Exception as _fw_err:
                _fw_log("simplefeature.py:1086", _fw_err)
    if body is None or (spec.needs_body and body.Tip is None and getattr(body, "BaseFeature", None) is None):
        App.Console.PrintWarning("FreeCAD: %s needs a body with a solid\n" % spec.title)
        if held:
            doc.abortTransaction()
        return None
    if not held:
        doc.openTransaction(spec.title)
    obj = body.newObject(spec.type, spec.internal)
    Feature(obj, spec)
    from . import ownframe
    ownframe.made_at(obj, body)
    if edit:
        _made.add((doc.Name, obj.Name))       # Cancel takes it out even if its transaction was closed on the way
        _made_by[doc.Name, obj.Name] = spec.title
        if _adopted.get(doc.Name) == body.Name:
            _adopted[(doc.Name, obj.Name)] = _adopted.pop(doc.Name)
    else:
        _adopted.pop(doc.Name, None)
    if App.GuiUp and Gui.ActiveDocument is not None:
        View(obj.ViewObject)
    obj.Label = naming.next_label(doc, spec.label)
    for name, value in (picks or {}).items():
        field = [f for f in spec.fields if f.name == name][0]
        try:
            setattr(obj, name, value if field.what in WHOLE else [(o, [e]) for o, e in value])
        except (TypeError, ValueError) as _fw_err:      # refused: the page opens with the box empty, no half-made feature
            _fw_log("simplefeature.py:pick refused", _fw_err)
    for name, value in values.items():
        setattr(obj, name, value)
    from . import pickwait
    with pickwait.opening(obj, edit and App.GuiUp):     # its PM opens next: empty picks wait for it
        _first_build(obj, spec, edit)
    if edit and App.GuiUp:
        Gui.Selection.clearSelection()
        if _in_command():
            # FreeCAD 1.1 crashed in setEditingViewProvider when a pattern's PM opened inside the toolbar
            # command with a seed feature and its edge picked first: open it once the command has returned
            QtCore.QTimer.singleShot(0, lambda: _late_edit(obj))
        else:
            _open_page(obj)
    else:
        doc.commitTransaction()
    return obj


def _first_build(obj, spec, edit):
    """The rebuild before the page opens: a page with a quicker rebuild of its own (bodyspeed.QuickPanel) makes it."""
    own = getattr(spec.panel, "first_build", None) if edit and App.GuiUp else None
    if own is not None:
        own(obj)
    else:
        obj.Document.recompute()


def _in_command():
    import inspect
    return any(f.function == "Activated" for f in inspect.stack(0)[2:12])


def _open_page(obj):
    from . import asmincontext
    return asmincontext.open_page(obj)


def _late_edit(obj):
    try:
        if obj.Document is not None and obj.Document.getObject(obj.Name) is obj:
            _open_page(obj)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: the PM did not open (%s)\n" % error)


def _on(field, obj):
    """Whether the field is shown now (a field with no shown rule always is)."""
    try:
        return field.shown is None or bool(field.shown(obj))
    except Exception as _fw_err:
        _fw_log("simplefeature.py:1185", _fw_err)
        return True


_NOT_SEEDS = ("Sketcher::", "PartDesign::Plane", "PartDesign::Line", "PartDesign::Point", "PartDesign::CoordinateSystem",
              "PartDesign::Body", "PartDesign::ShapeBinder", "PartDesign::SubShapeBinder")


def preselected(spec):
    """Picks for the first pick field from what was selected before the command; while a part is
    edited in an assembly, other components picked whole go in as references in the part."""
    out = _whole_surfaces(spec, _preselected(spec))
    if _context() is None:
        return out
    first = spec.first_pick or next((f.name for f in spec.fields if f.kind == "pick"), None)
    field = next((f for f in spec.fields if f.name == first), None)
    if field is None or field.what not in WHOLE:
        return out
    picks = []
    for sel in Gui.Selection.getSelectionEx("", 0):
        for sub in sel.SubElementNames or [""]:
            mapped = _map_pick(sel.Object, sub)
            if mapped is not sel.Object and mapped not in picks:
                picks.append(mapped)
    if picks:
        out = dict(out or {})
        out[first] = picks if field.many else picks[0]
    return out


def _whole_surfaces(spec, picks):
    """A face of a surface body picked before the command stands for the whole body, as a click in the page does."""
    for name in getattr(spec, "whole_surfaces", ()):
        if picks and picks.get(name):
            picks[name] = list(dict.fromkeys((o, "" if s.startswith("Face") and _surface_only(o) else s)
                                             for o, s in picks[name]))
    return picks


def _row_picked(seed):
    """The feature whose row was clicked in the tree, for Features to Pattern. A feature with others after it shows
    as faces of the last one, and those went into the boxes in its place."""
    from . import fmtree
    row = fmtree.history_row()
    if (row is not None and row.Document is App.ActiveDocument and row.TypeId.startswith("PartDesign::")
            and not row.TypeId.startswith(_NOT_SEEDS) and _kind_ok(seed, row)):
        return row
    return None


def _preselected(spec):
    first = spec.first_pick or next((f.name for f in spec.fields if f.kind == "pick"), None)
    if first is None:
        return {}
    field = [f for f in spec.fields if f.name == first][0]
    out = []
    seed = next((f for f in spec.fields if f.name == "Features" and f.kind == "pick" and f.name != first), None)
    surface = next((f for f in spec.fields if f.name == "Replacement" and f.kind == "pick" and f.name != first), None)
    row = _row_picked(seed) if seed is not None else None
    if row is not None:
        return {seed.name: [row] if seed.many else row}
    surfaces = []
    seeds = []      # pkg122: a feature picked whole in the tree goes to Features to Pattern (SolidWorks)
    for sel in _picked_before():
        doc = sel.Object.Document
        for sub in sel.SubElementNames or [""]:
            path = sub.split(".")
            holder = sel.Object
            for part in path[:-1]:
                found = doc.getObject(part)
                if found is not None:
                    holder = found
            element = path[-1]
            if (seed is not None and element == "" and holder.TypeId.startswith("PartDesign::")
                    and not holder.TypeId.startswith(_NOT_SEEDS)):
                if holder not in seeds:
                    seeds.append(holder)
                continue
            if field.what in WHOLE:
                if not _kind_ok(field, holder):
                    continue
                if field.what == "Feature" and holder.TypeId == "PartDesign::Body" and spec.needs_body:
                    continue    # the part picked first (Scale with the body selected): the body is not a feature pick, and a link to it from inside it would never rebuild
                if field.what == "Object" and holder.TypeId.startswith("PartDesign::") and holder.TypeId != "PartDesign::Body":
                    holder = holder.getParentGeoFeatureGroup() or holder
                out.append(holder)
            elif _accepts(field, element, holder):
                if holder.TypeId == "PartDesign::Body":
                    holder = holder.Tip
                if surface is not None and element.startswith("Face") and _surface_body(holder):
                    # Replace Face: a face of a surface body is the replacement, not a target (SolidWorks)
                    surfaces.append((holder, element))
                    continue
                taken = spec.take(None, field.name, holder, element) if getattr(spec, "take", None) else (element,)
                if taken is not None and (holder, taken[0]) not in out:
                    out.append((holder, taken[0]))
    if surfaces:
        extra = {surface.name: surfaces if surface.many else surfaces[:1]}
        if not out:
            return extra
    else:
        extra = {}
    if not out:
        result = {seed.name: seeds if seed.many else seeds[0]} if seeds else {}
        if seed is not None and field.what in WHOLE:
            _route_rest(spec, field, result)        # nothing for the sketch box: a face still has its own
        return result
    result = {first: out if field.many else out[0]} if field.what in WHOLE else {first: out if field.many else out[:1]}
    then = getattr(field, "split_to", None)
    if then and field.what not in WHOLE and len(out) > 1:
        if isinstance(then, tuple):                  # Full Round: three faces are one for each set
            if len(out) == len(then) + 1:
                result = {name: [pick] for name, pick in zip((first,) + then, out)}
        else:
            result = {first: out[:1], then: out[1:]}     # Face Fillet: the first face is Set 1, the rest Set 2
    _route_rest(spec, field, result)
    sort = getattr(spec, "picked_before", None)
    if sort is not None:
        try:
            result = sort(out)
        except Exception as _fw_err:
            _fw_log("simplefeature.py:picked before", _fw_err)
    if seeds:
        result[seed.name] = result.get(seed.name, []) + [s for s in seeds if s not in result.get(seed.name, [])] \
            if seed.many else seeds[0]
    result.update(extra)
    return result


def _surface_body(obj):
    try:
        shape = obj.Shape
        return not shape.isNull() and bool(shape.Faces) and not shape.Solids
    except Exception as _fw_err:
        _fw_log("simplefeature.py:1278", _fw_err)
        return False


class _Defaults:
    """The feature's properties as they start, for the fields' shown rules before it exists."""

    def __init__(self, spec):
        for f in spec.fields:
            setattr(self, f.name, f.default if f.kind != "pick" else None)


def _route_rest(spec, first, result):
    """SolidWorks fills every box from what was picked before the command (Split Line: the sketch and the
    faces to split). Faces, edges and vertices that the first box did not take go to the next shown box
    that takes that kind of element (commands pkg193)."""
    if first.what not in WHOLE:
        return
    stub = _Defaults(spec)
    rest = [f for f in spec.fields if f.kind == "pick" and f is not first and f.what not in WHOLE and _on(f, stub)
            and not getattr(f, "clicks_only", False)]
    if not rest:
        return
    for sel in _picked_before():
        doc = sel.Object.Document
        for sub in sel.SubElementNames or [""]:
            path = sub.split(".")
            holder = sel.Object
            for part in path[:-1]:
                found = doc.getObject(part)
                if found is not None:
                    holder = found
            element = path[-1]
            if not element:
                continue
            field = next((f for f in rest if _accepts(f, element, holder)), None)
            if field is None:
                continue
            if holder.TypeId == "PartDesign::Body":
                holder = holder.Tip
            have = result.setdefault(field.name, [])
            if field.many or not have:
                have.append((holder, element))
    # a whole-object box took a feature only because its face was picked: when that face went to a
    # later box and another whole object was picked, the box keeps the other one
    if not first.many and isinstance(result.get(first.name), App.DocumentObject):
        whole = [s.Object for s in Gui.Selection.getSelectionEx()
                 if not any(n for n in s.SubElementNames)]
        if whole and result[first.name] not in whole:
            result[first.name] = whole[0]
        elif not whole and first.optional and any(
                isinstance(v, list) and any(p[0] is result[first.name] for p in v) for v in result.values()):
            del result[first.name]      # Split Line with only a face picked: the solid is no sketch to project


class Command:
    def __init__(self, spec):
        self.spec = spec

    def GetResources(self):
        from . import icons
        return {"MenuText": self.spec.title, "ToolTip": self.spec.tip,
                "Pixmap": icons.pixmap_path(self.spec.icon, self.spec.pixmap)}

    def IsActive(self):
        doc = App.ActiveDocument
        if doc is None or Gui.Control.activeDialog():
            return False
        return ready(self.spec, doc)

    def Activated(self):
        picks = preselected(self.spec)
        # A body picked as the target of its own feature makes no sense: drop it
        make(self.spec, picks=picks)


def _widgets_alive(panel):
    """Every box of the page still exists (Qt has not deleted it with its page)."""
    try:
        import shiboken6 as _sb
    except ImportError:
        try:
            import shiboken2 as _sb
        except ImportError:
            return True
    try:
        for w in getattr(panel, "widgets", {}).values():
            for x in (w if isinstance(w, list) else [w]):
                if isinstance(x, QtCore.QObject) and not _sb.isValid(x):
                    return False
    except Exception:
        return False
    return True


def register(spec, command=Command):
    try:
        if spec.command not in Gui.listCommands():
            Gui.addCommand(spec.command, command(spec))
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: %s command not added (%s)\n" % (spec.title, error))

