# SPDX-License-Identifier: LGPL-2.1-or-later
"""Link to thickness (sheet metal parts): an Extruded Boss/Cut whose Blind depth is the sheet
thickness, as in SOLIDWORKS. On by default; Mod/FreeWorks bool PMLinkThickness = false hides it."""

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
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, True)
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
    from . import bossthrough
    return t in ("Length", "Dimension") and side in ("One side", "") and not getattr(feature, "Midplane", False) \
        and not bossthrough.has(feature)


def _holder_of(lay, widget):
    """The layout (lay or one inside it) that holds widget."""
    if lay is None:
        return None
    # (the layouts' own Qt children: itemAt() wraps the items, and PySide may delete those a second time)
    return next((sub for sub in [lay] + lay.findChildren(QtWidgets.QLayout) if sub.indexOf(widget) >= 0), None)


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
            self.box = QtWidgets.QCheckBox("Link to thickness", length.parentWidget())
            super().__init__(self.box)
            self.doc, self.name = feature.Document.Name, feature.Name
            self.hid = False
            self.box.setObjectName(BOX)
            self.box.setToolTip("The depth is the sheet metal thickness, and follows it")
            _place_under(length, self.box)
            self.box.setChecked(linked(feature))
            self.box.toggled.connect(self.toggled)
            length.installEventFilter(self)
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
            except RuntimeError:
                self.timer.stop()
                return
            f = self.feature()
            shown = f is not None and blind(f)
            self.box.setVisible(shown)
            if shown and self.box.isChecked():
                self.hid = True
                self._depth(False)
            elif self.hid:
                # only a depth box hidden here comes back here: the page hides it itself for Through All, Up To ...
                self.hid = False
                if shown:
                    self._depth(True)

        def _depth(self, on):
            """Shows or hides the depth box and its label. They are searched each time, from a widget that stays
            referenced here (near): PySide ties what findChild() returns to the Python side of the widget searched, so a
            depth box kept from the page's start was "already deleted" soon after, and the tick did nothing."""
            for kind, name in ((QtWidgets.QAbstractSpinBox, "lengthEdit"), (QtWidgets.QLabel, "labelLength")):
                near = self.box.parentWidget()
                while near is not None:
                    w = near.findChild(kind, name)
                    if w is not None:
                        if on and not w.isEnabled():
                            # greyed by FreeCAD's page, which opened with the expression; pmnogrey hides a grey box
                            w.setEnabled(True)
                        if w.isHidden() == on:
                            w.setVisible(on)
                        break
                    near = near.parentWidget()

        def eventFilter(self, watched, event):
            # the page shows its depth box again when it refreshes: hidden at once, not at the next tick
            if isinstance(event, QtCore.QEvent) and event.type() == QtCore.QEvent.ShowToParent and self.hid:
                QtCore.QTimer.singleShot(0, self.sync)
            return False
except ImportError:
    QtCore = QtWidgets = None


_boxes = []


def install(view, feature):
    """Adds Link to thickness to an Extrude/Cut PM in a sheet metal part (PMLinkThickness)."""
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
