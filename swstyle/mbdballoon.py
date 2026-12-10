# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: Balloon in a part or an assembly (MBD tab > Balloon, the assembly's MBD tab too). A balloon is a 3D
annotation: a leader from a picked face, edge or vertex of a component to a circle (or triangle, hexagon, box,
diamond) holding its item number.

- Balloon PropertyManager: Style (Circular, Triangle, Hexagon, Box, Diamond) and Balloon text (Item Number, or Text
  typed in). Each click on the model adds a balloon; OK closes. Each balloon is its own Undo step.
- Item Number: in an assembly, the component's ITEM NO. in the assembly's Bill of Materials when it has one, else its
  place among the assembly's top-level parts in BOM order (a part used twice has one number, as in a BOM); in a part,
  1. The number follows: when the BOM is rebuilt (a component added, the BOM's Start at changed) the balloons show
  their new numbers.
- The leader stays on the component: the point picked is kept in the component's own coordinates, so a component
  moved (dragged, mated) takes its balloons' leaders with it. The leader end is Document Properties > Annotations >
  Attachments > Face/surface (a dot by default), as for the other annotations.
- Balloons are shown or hidden with the other 3D annotations (Display Annotations, annotation views, Hide/Show
  Annotations) and sit in the Annotations folder as Balloon1, Balloon2...

Before this there was no balloon outside a drawing, and an assembly's MBD tab had no annotation tool of this kind.

Off by default until the PC check passes: Preferences parameter "Balloons3D" (Mod/FreeWorks/MBD) = True, read when
FreeCAD starts. install(mbdtab) adds the command and the MBD tab button and wraps mbd.anchor_of, mbd.annotation_arrow,
mbd.PMIView._frame and asmbom.update; install_asm(asmtabs) puts the button on the assembly's MBD tab.
"""

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/MBD"
PARAM = "Balloons3D"
KIND = "Balloon"
COMMAND = "SWStyle_MBDBalloon"
KEY = "MBD_Balloon"
STYLES = ("Circular", "Triangle", "Hexagon", "Box", "Diamond")
TEXTS = ("Item Number", "Text")
COLOUR = (0.0, 0.35, 0.85)

_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def enabled():
    try:
        return App.ParamGet(PARAM_GROUP).GetBool(PARAM, False)
    except Exception:
        return False


def is_balloon(obj):
    return getattr(obj, "SWStyleKind", "") == "PMI" and getattr(obj, "Kind", "") == KIND


# --------------------------------------------------------------------------- where a balloon points
def assembly_of(obj):
    for o in getattr(obj, "InList", []) or []:
        if o.TypeId == "Assembly::AssemblyObject":
            return o
    return None


def global_placement(obj):
    try:
        return obj.getGlobalPlacement()
    except Exception:
        pl = App.Placement(obj.Placement)
        g = obj.getParentGeoFeatureGroup()
        while g is not None:
            pl = App.Placement(g.Placement).multiply(pl)
            g = g.getParentGeoFeatureGroup()
        return pl


def component_of(doc, obj, sub):
    """The top-level component of an assembly that a pick on obj (sub path) is on, else None (a part)."""
    if obj is None:
        return None
    if obj.TypeId == "Assembly::AssemblyObject":
        first = str(sub or "").split(".")[0]
        c = doc.getObject(first) if first else None
        return c if c is not None and c in obj.OutList else None
    return obj if assembly_of(obj) is not None else None


def anchor(obj):
    """The balloon's leader end, global: the picked point, carried by its component."""
    at = App.Vector(getattr(obj, "SWBalloonAt", App.Vector()))
    comp = obj.Document.getObject(getattr(obj, "SWBalloonOf", "") or "") if getattr(obj, "SWBalloonOf", "") else None
    if comp is None:
        return at
    return global_placement(comp).multVec(at)


# --------------------------------------------------------------------------- its number
def part_number(comp):
    from . import drawtables as DT
    base = getattr(comp, "LinkedObject", None) or comp
    if getattr(comp, "LinkCopyOnChange", "Disabled") != "Disabled" and \
            getattr(comp, "LinkCopyOnChangeSource", None) is not None:
        base = comp.LinkCopyOnChangeSource
    return DT._part_number(base.Document, DT.configuration(comp), base)


def item_number(doc, comp):
    """The component's item number: its assembly BOM's ITEM NO., else its place in BOM order; "1" in a part."""
    if comp is None:
        return "1"
    asm = assembly_of(comp)
    if asm is None:
        return "1"
    try:
        name = part_number(comp)
    except Exception as error:
        _fw_log("mbdballoon part number", error)
        name = None
    try:
        from . import asmbom
        for bom in asmbom.boms(asm):
            for row in asmbom.rows(bom)[1:]:
                if len(row) > 1 and name is not None and row[1] == name:
                    return str(row[0])
    except Exception as error:
        _fw_log("mbdballoon bom", error)
    try:
        from . import asmbom, drawtables as DT
        names = []
        for it in DT.bom_items(asmbom._Source(asm)):
            if it[3] == 0 and it[0] not in names:
                names.append(it[0])
        if name in names:
            return str(names.index(name) + 1)
    except Exception as error:
        _fw_log("mbdballoon order", error)
    seen = []
    for o in asm.OutList:
        base = getattr(o, "LinkedObject", None)
        if base is None:
            continue
        if base not in seen:
            seen.append(base)
        if o == comp:
            return str(seen.index(base) + 1)
    return "1"


def refresh(doc):
    """Every Item Number balloon of doc showing its number now. Returns the balloons changed."""
    out = []
    for o in doc.Objects:
        if not is_balloon(o) or getattr(o, "SWBalloonText", TEXTS[0]) != TEXTS[0]:
            continue
        comp = doc.getObject(o.SWBalloonOf) if o.SWBalloonOf else None
        n = item_number(doc, comp)
        if str(o.Text) != n:
            o.Text = n
            o.AutoText = n
            out.append(o)
    return out


# --------------------------------------------------------------------------- the balloon itself
def balloon_image(text, style="Circular", rgb=COLOUR, width=1.0, font="Century Gothic", px=14):
    """The balloon's shape with its text in it. A QImage (transparent)."""
    from PySide import QtCore, QtGui
    f = QtGui.QFont(font)
    f.setPixelSize(px)
    fm = QtGui.QFontMetrics(f)
    lw = max(1, int(round(width)))
    side = max(int(px * 2.0), fm.horizontalAdvance(text) + int(px * 1.2))
    if style in ("Triangle", "Diamond", "Hexagon"):
        side = int(side * (1.6 if style == "Triangle" else 1.35))
    img = QtGui.QImage(side + 2 * lw + 2, side + 2 * lw + 2, QtGui.QImage.Format_ARGB32)
    img.fill(QtCore.Qt.transparent)
    qp = QtGui.QPainter(img)
    qp.setRenderHint(QtGui.QPainter.Antialiasing, True)
    colour = QtGui.QColor.fromRgbF(*[min(1.0, max(0.0, float(v))) for v in rgb])
    pen = QtGui.QPen(colour)
    pen.setWidth(lw)
    qp.setPen(pen)
    qp.setFont(f)
    box = QtCore.QRectF(lw + 1, lw + 1, side - 1, side - 1)
    c = box.center()
    r = side / 2.0 - 0.5
    P = QtCore.QPointF
    if style == "Circular":
        qp.drawEllipse(box)
        text_box = box
    elif style == "Box":
        qp.drawRect(box)
        text_box = box
    elif style == "Diamond":
        qp.drawPolygon(QtGui.QPolygonF([P(c.x(), c.y() - r), P(c.x() + r, c.y()), P(c.x(), c.y() + r),
                                        P(c.x() - r, c.y())]))
        text_box = box
    elif style == "Hexagon":
        import math
        qp.drawPolygon(QtGui.QPolygonF([P(c.x() + r * math.cos(math.radians(a)), c.y() + r * math.sin(math.radians(a)))
                                        for a in range(0, 360, 60)]))
        text_box = box
    else:                                           # Triangle: point up, the text in its lower part
        qp.drawPolygon(QtGui.QPolygonF([P(c.x(), box.top()), P(box.right(), box.bottom()), P(box.left(), box.bottom())]))
        text_box = QtCore.QRectF(box.left(), box.top() + side * 0.4, side, side * 0.6)
    qp.setRenderHint(QtGui.QPainter.TextAntialiasing, True)
    qp.drawText(text_box, QtCore.Qt.AlignCenter, text)
    qp.end()
    return img


def _props(obj):
    add = obj.addProperty
    if "SWBalloonOf" not in obj.PropertiesList:
        add("App::PropertyString", "SWBalloonOf", "Balloon", "The component it points at (empty: the part)")
        add("App::PropertyVector", "SWBalloonAt", "Balloon", "The point picked, in the component's coordinates")
        add("App::PropertyString", "SWBalloonStyle", "Balloon", "Circular, Triangle, Hexagon, Box, Diamond")
        add("App::PropertyString", "SWBalloonText", "Balloon", "Item Number or Text")
        for p in ("SWBalloonOf", "SWBalloonAt"):
            obj.setEditorMode(p, 2)


def make_balloon(doc, comp, point, style="Circular", text_mode="Item Number", text=""):
    """A balloon pointing at point (global) on comp (None in a part)."""
    from . import mbd as M
    words = item_number(doc, comp) if text_mode == TEXTS[0] else (str(text) or "1")
    shape = None
    if comp is not None:
        try:
            import Part
            shape = Part.getShape(comp)
        except Exception as error:
            _fw_log("mbdballoon shape", error)
    obj = M.make(doc, "Note", [], words, 0.0, 0.0, 0.0, App.Vector(point))
    obj.Kind = KIND
    _props(obj)
    obj.SWBalloonOf = comp.Name if comp is not None else ""
    obj.SWBalloonAt = global_placement(comp).inverse().multVec(App.Vector(point)) if comp is not None \
        else App.Vector(point)
    obj.SWBalloonStyle = style if style in STYLES else STYLES[0]
    obj.SWBalloonText = text_mode if text_mode in TEXTS else TEXTS[0]
    obj.TextPosition = text_position(doc, obj, App.Vector(point), shape)
    n = 1 + sum(1 for o in doc.Objects if is_balloon(o) and o is not obj)
    obj.Label = "Balloon%d" % n
    if App.GuiUp and getattr(obj.ViewObject, "Proxy", None) is not None:
        try:
            obj.ViewObject.Proxy.updateData(obj, "Text")
        except Exception as error:
            _fw_log("mbdballoon draw", error)
    doc.recompute()
    return obj


def text_position(doc, obj, at, shape=None):
    """Off the model, away from its middle, past the balloons already there."""
    from . import mbd as M
    try:
        bb = shape.BoundBox if shape is not None else None
        if bb is None:
            boxes = [o.Shape.BoundBox for o in doc.Objects if hasattr(o, "Shape") and not o.Shape.isNull()
                     and not M.is_pmi(o)]
            bb = boxes[0]
            for b in boxes[1:]:
                bb.add(b)
        c = bb.Center
        size = max(bb.DiagonalLength * 0.15, 10.0)
    except Exception:
        c, size = App.Vector(), 15.0
    d = at - c
    if d.Length < 1e-6:
        d = App.Vector(0, 0, 1)
    d.normalize()
    pos = at + d * size
    others = [o.TextPosition for o in doc.Objects if M.is_pmi(o) and o is not obj]
    for _i in range(20):
        if all((p - pos).Length >= size * 0.4 for p in others):
            break
        pos = pos + d * (size * 0.5)
    return pos


# --------------------------------------------------------------------------- the PropertyManager
def _pick_point(doc, name, sub, pnt):
    """(component, global point) of a pick, else None."""
    obj = doc.getObject(name)
    if obj is None or not sub or getattr(obj, "SWStyleKind", "") == "PMI":
        return None
    return component_of(doc, obj, sub), App.Vector(*pnt)


def _panel_class():
    import FreeCADGui as Gui
    from PySide import QtWidgets

    class BalloonPM(object):
        def __init__(self, doc):
            self.doc = doc
            self.made = []
            self.form = QtWidgets.QWidget()
            self.form.setObjectName("SWMBDBalloonPM")
            self.form.setWindowTitle("Balloon")
            self.form.setProperty("swstyle_pm_title", "Balloon")
            lay = QtWidgets.QVBoxLayout(self.form)
            g = QtWidgets.QGroupBox("Balloon Settings")
            gl = QtWidgets.QFormLayout(g)
            self.style = QtWidgets.QComboBox()
            self.style.setObjectName("SWBalloonStyle")
            self.style.addItems(list(STYLES))
            gl.addRow("Style", self.style)
            self.mode = QtWidgets.QComboBox()
            self.mode.setObjectName("SWBalloonTextMode")
            self.mode.addItems(list(TEXTS))
            gl.addRow("Balloon text", self.mode)
            self.text = QtWidgets.QLineEdit()
            self.text.setObjectName("SWBalloonCustomText")
            gl.addRow(self.text)
            self.mode.currentTextChanged.connect(lambda t: self.text.setVisible(t == "Text"))
            self.text.setVisible(False)
            lay.addWidget(g)
            self.msg = QtWidgets.QLabel("Click a face, edge or vertex of the model. Each click adds a balloon; "
                                        "OK closes.")
            self.msg.setObjectName("SWBalloonMessage")
            self.msg.setWordWrap(True)
            lay.addWidget(self.msg)
            Gui.Selection.clearSelection()
            Gui.Selection.addObserver(self)

        def addSelection(self, doc, name, sub, pnt):
            if doc != self.doc.Name:
                return
            got = _pick_point(self.doc, name, sub, pnt)
            if got is None:
                return
            comp, at = got
            self.doc.openTransaction("Balloon")
            try:
                b = make_balloon(self.doc, comp, at, self.style.currentText(), self.mode.currentText(),
                                 self.text.text())
                self.made.append(b.Name)
            finally:
                self.doc.commitTransaction()
            self.msg.setText("%s added (%s). Click another item, or OK." % (b.Label, b.Text))
            from . import safe_later as _sl
            _sl.later(0, Gui.Selection.clearSelection, self, "msg")

        def _close(self):
            try:
                Gui.Selection.removeObserver(self)
            except Exception as error:
                _fw_log("mbdballoon observer", error)
            Gui.Control.closeDialog()

        def accept(self):
            self._close()
            return True

        def reject(self):
            self._close()
            return True

        def getStandardButtons(self):
            return int(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
    return BalloonPM


class _Command(object):
    def GetResources(self):
        return {"MenuText": "Balloon",
                "ToolTip": "Balloon: an item number in a balloon, with a leader to the picked item."}

    def IsActive(self):
        try:
            import FreeCADGui as Gui
            return App.ActiveDocument is not None and not Gui.Control.activeDialog() and enabled()
        except Exception:
            return False

    def Activated(self, checked=None):
        import FreeCADGui as Gui
        Gui.Control.showDialog(_panel_class()(App.ActiveDocument))


# --------------------------------------------------------------------------- into mbd, mbdtab, asmbom, asmtabs
def wrap_mbd(M):
    if getattr(M, "_fw_balloons", False):
        return
    anchor0, arrow0, frame0, dangling0 = M.anchor_of, M.annotation_arrow, M.PMIView._frame, M.dangling

    def dangling(obj, _dangling0=dangling0):
        if getattr(obj, "Kind", "") == KIND and "SWBalloonOf" in obj.PropertiesList:
            return bool(obj.SWBalloonOf) and obj.Document.getObject(obj.SWBalloonOf) is None
        return _dangling0(obj)

    def anchor_of(obj, _anchor0=anchor0):
        if getattr(obj, "Kind", "") == KIND and "SWBalloonAt" in obj.PropertiesList:
            try:
                return anchor(obj)
            except Exception as error:
                _fw_log("mbdballoon anchor", error)
        return _anchor0(obj)

    def annotation_arrow(obj, _arrow0=arrow0):
        if getattr(obj, "Kind", "") == KIND:
            return str(M._dp(obj.Document, "Annotations", "Face/surface", "Dot"))
        return _arrow0(obj)

    def _frame(self, obj, _frame0=frame0):
        if getattr(obj, "Kind", "") != KIND:
            return _frame0(self, obj)
        if not hasattr(self, "frame_img") or self.text_switch.whichChild.getValue() not in (0, 2):
            return None
        try:
            rgb = self.colour.rgb.getValues()[0].getValue()
            img = balloon_image(str(obj.Text), str(getattr(obj, "SWBalloonStyle", "") or STYLES[0]), rgb,
                                M.frame_width(obj), str(M._dp(obj.Document, "Notes", "Font", "") or
                                                       M._dp(obj.Document, "Dimensions", "Font", "Century Gothic")))
            size, data = M._coin_image(img)
            self.frame_img.image.setValue(size, 4, data)
            self.frame_size = tuple(size.getValue())
            self.text_switch.whichChild = 2
        except Exception as error:
            _fw_log("mbdballoon image", error)
            self.text_switch.whichChild = 0
        return None
    M.anchor_of, M.annotation_arrow, M.PMIView._frame, M.dangling = anchor_of, annotation_arrow, _frame, dangling
    if KIND not in M.ARROWED:
        M.ARROWED = tuple(M.ARROWED) + (KIND,)
    if KIND not in M.KINDS:
        M.KINDS = tuple(M.KINDS) + (KIND,)
    M._fw_balloons = True


def wrap_bom():
    from . import asmbom as B
    if getattr(B, "_fw_balloons", False):
        return
    update0 = B.update

    def update(bom, _update0=update0):
        out = _update0(bom)
        try:
            refresh(bom.Document)
        except Exception as error:
            _fw_log("mbdballoon bom update", error)
        return out
    B.update = update
    B._fw_balloons = True


def place_key(layout, after=("MBD_Note", "MBD_Weld", "MBD_SurfaceFinish")):
    """layout with the Balloon button: after the first of `after` it has, else before the first separator."""
    out = list(layout)
    if any(e[0] == "large" and e[1] == KEY for e in out):
        return tuple(out)
    entry = ("large", KEY, None)
    for k in after:
        for i, e in enumerate(out):
            if e[0] == "large" and e[1] == k:
                out.insert(i + 1, entry)
                return tuple(out)
    for i, e in enumerate(out):
        if e[0] == "sep":
            out.insert(i, entry)
            return tuple(out)
    out.append(entry)
    return tuple(out)


def install(MT):
    """From mbdtab: the command, the MBD tab's button, the wraps (only with Balloons3D on)."""
    if not enabled() or getattr(MT, "_fw_balloons", False):
        return
    from . import mbd as M
    wrap_mbd(M)
    try:
        wrap_bom()
    except Exception as error:
        _fw_log("mbdballoon asmbom", error)
    MT.KEYS = tuple(MT.KEYS) + ((KEY, "Balloon", COMMAND, None),)
    MT.TAB = (MT.TAB[0], place_key(MT.TAB[1]))
    try:
        import FreeCADGui as Gui
        if COMMAND not in Gui.listCommands():
            Gui.addCommand(COMMAND, _Command())
    except Exception as error:
        _fw_log("mbdballoon command", error)
    MT._fw_balloons = True


def install_asm(AT):
    """From asmtabs: the assembly's MBD tab gets Balloon too."""
    if not enabled() or getattr(AT, "_fw_balloons", False):
        return
    all0 = AT.all_tabs

    def all_tabs(_all0=all0):
        out = _all0()
        try:
            from . import catalog
            if KEY not in catalog.BY_KEY:
                return out
            return [(t, place_key(lay) if t == "MBD" else lay) for t, lay in out]
        except Exception as error:
            _fw_log("mbdballoon asm tab", error)
            return out
    AT.all_tabs = all_tabs
    AT._fw_balloons = True
