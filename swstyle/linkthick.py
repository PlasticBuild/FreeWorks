# SPDX-License-Identifier: LGPL-2.1-or-later
"""Link to thickness (sheet metal parts): an Extruded Boss/Cut whose Blind depth is the sheet
thickness, as in SOLIDWORKS. Off by default: Mod/FreeWorks bool PMLinkThickness."""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


PARAM = "PMLinkThickness"
BOX = "SWStyle_LinkThickness"
TYPES = ("PartDesign::Pad", "PartDesign::Pocket")


def enabled():
    try:
        import FreeCAD as App
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


def sheet_base(feature):
    """The sheet metal part's first feature (Base Flange, Convert to Sheet Metal...) holding the
    Thickness, or None when the feature is not in a sheet metal part."""
    try:
        from . import partextras, smflatten
        body = partextras.sheet_metal_body(feature)
        base = smflatten.root(body) if body is not None else None
    except Exception:
        return None
    if base is None or base is feature or "Thickness" not in getattr(base, "PropertiesList", []):
        return None
    return base


def thickness_expression(base):
    return "%s.Thickness" % base.Name


def linked(feature):
    """True when the feature's Length follows the sheet thickness."""
    base = sheet_base(feature)
    if base is None:
        return False
    want = thickness_expression(base)
    return any(p == "Length" and str(e).replace(" ", "") == want for p, e in getattr(feature, "ExpressionEngine", []))


def set_linked(feature, on):
    """On: Length = <base>.Thickness (it follows the sheet); off: the expression goes, the depth
    stays at the value it has now."""
    base = sheet_base(feature)
    if base is None:
        return False
    if on:
        feature.setExpression("Length", thickness_expression(base))
    elif linked(feature):
        value = feature.Length
        feature.setExpression("Length", None)
        feature.Length = value
    return True


def blind(feature):
    """Link to thickness applies to Blind (one side, no Mid Plane)."""
    t = str(getattr(feature, "Type", ""))
    side = str(getattr(feature, "SideType", "One side"))
    return t in ("Length", "Dimension") and side in ("One side", "") and not getattr(feature, "Midplane", False)


def _holder_of(lay, widget):
    """The layout (lay or one inside it) that holds widget."""
    if lay is None:
        return None
    if lay.indexOf(widget) >= 0:
        return lay
    for i in range(lay.count()):
        sub = lay.itemAt(i).layout() if lay.itemAt(i) is not None else None
        found = _holder_of(sub, widget) if sub is not None else None
        if found is not None:
            return found
    return None


def _place_under(anchor, new):
    """new right under anchor: the slot after it in a box layout, else a row of its own at the end
    of anchor's grid, in anchor's column."""
    holder = anchor.parentWidget()
    lay = _holder_of(holder.layout() if holder is not None else None, anchor)
    if lay is None:
        raise RuntimeError("no layout for Link to thickness")
    if isinstance(lay, QtWidgets.QBoxLayout):
        lay.insertWidget(lay.indexOf(anchor) + 1, new)
    elif isinstance(lay, QtWidgets.QGridLayout):
        _r, c, _rs, _cs = lay.getItemPosition(lay.indexOf(anchor))
        lay.addWidget(new, lay.rowCount(), c)
    else:
        lay.addWidget(new)


try:
    from PySide import QtCore, QtWidgets

    class LinkBox(QtCore.QObject):
        """The Link to thickness tick under the depth box; ticked, the depth box hides (the depth is
        the sheet thickness)."""

        def __init__(self, view, feature, length):
            super().__init__(length)
            self.doc, self.name = feature.Document.Name, feature.Name
            self.length = length
            self.box = QtWidgets.QCheckBox("Link to thickness", length.parentWidget())
            self.box.setObjectName(BOX)
            self.box.setToolTip("The depth is the sheet metal thickness, and follows it")
            _place_under(length, self.box)
            self.box.setChecked(linked(feature))
            self.box.toggled.connect(self.toggled)
            self.timer = QtCore.QTimer(self)
            self.timer.timeout.connect(self.sync)
            self.timer.start(300)
            self.sync()

        def feature(self):
            try:
                import FreeCAD as App
                return App.getDocument(self.doc).getObject(self.name)
            except Exception:
                return None

        def toggled(self, on):
            f = self.feature()
            if f is None:
                return
            try:
                set_linked(f, on)
                f.Document.recompute()
            except Exception as _fw_err:
                _fw_log("linkthick.py:toggle", _fw_err)
            self.sync()

        def sync(self):
            try:
                self.box.objectName()
                self.length.objectName()
            except RuntimeError:
                self.timer.stop()
                return
            f = self.feature()
            shown = f is not None and blind(f)
            self.box.setVisible(shown)
            on = shown and self.box.isChecked()
            self.length.setVisible(not on)
            try:
                view = self.length.window()
                label = view.findChild(QtWidgets.QLabel, "labelLength")
                if label is not None:
                    label.setVisible(not on)
            except Exception as _fw_err:
                _fw_log("linkthick.py:label", _fw_err)
except ImportError:
    QtCore = QtWidgets = None


_boxes = []


def install(view, feature):
    """Adds Link to thickness to an Extrude/Cut PM in a sheet metal part (PMLinkThickness on)."""
    if not enabled() or feature is None or feature.TypeId not in TYPES or sheet_base(feature) is None:
        return
    if view.findChild(QtWidgets.QCheckBox, BOX) is not None:
        return
    length = view.findChild(QtWidgets.QAbstractSpinBox, "lengthEdit")
    if length is None:
        return
    try:
        _boxes.append(LinkBox(view, feature, length))
    except Exception as _fw_err:
        _fw_log("linkthick.py:install", _fw_err)
