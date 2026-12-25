# SPDX-License-Identifier: LGPL-2.1-or-later
"""holetipdepth-050: Hole Wizard End Condition, depth to the shoulder or to the drill tip.

SolidWorks (2020 and later): in the Hole Wizard's End Condition, a toggle sets whether a blind
hole's depth is measured to its shoulder (where the straight wall ends, the old way and the
default) or to the tip of the drill point. It is offered for Blind, Up To Vertex, Up To Surface and
Offset From Surface. With "to tip", an Up To Surface hole's drill point just reaches the face
instead of poking through it.

FreeWorks' Hole Wizard always measured to the shoulder: the drill point (118 deg) ran on past the
depth, so a blind hole set to the full thickness of a plate broke out the far side, and Up To
Surface holes pierced their face by r tan(31 deg).

With this on:
- End Condition gets two toggle buttons above the depth: Depth to shoulder (default) and Depth to
  tip. They are shown only for the end conditions above, and only when the hole has a drill point
  (not saved flat bottom taps, slots or Legacy holes), so no control is shown that does nothing;
- the choice is kept with the hole's Hole Wizard data (depth_to) and remembered for the next hole;
- on the hole it is FreeCAD's own "Drill for depth" (PartDesign Hole DrillForDepth): the depth runs
  to the tip. A thread depth that would reach into the drill point is cut back to the shoulder;
  when the depth leaves no straight wall below a counterbore, the hole stays "to shoulder" and the
  Report view says so.

On by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/HoleDepthToTip (bool; read at start-up).
holespec.py is not edited: apply, HoleSpecPanel._type_page and HoleSpecPanel._load are wrapped at start-up.
"""
import math

import FreeCAD as App
from PySide import QtCore, QtGui, QtWidgets

PARAM = "HoleDepthToTip"
ENDS = ("Blind", "Up To Vertex", "Up To Surface", "Offset From Surface")
SHOULDER, TIP = "shoulder", "tip"
NAME = "SWHoleSpecDepthTo"
ORIGINAL = {}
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
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, True)
    except Exception:
        return False


# --------------------------------------------------------------------------- the choice
def offered(spec):
    """True when SolidWorks shows the shoulder/tip toggle for these Hole Wizard choices."""
    from . import holespec
    kind = spec.get("kind")
    if kind == holespec.LEGACY or kind in holespec.BASE:
        return False
    if spec.get("type") == "Bottoming Tapped Hole" and not holespec.tap_point(spec):
        return False            # a flat bottom: no drill point
    return spec.get("end", "Blind") in ENDS


def wants_tip(spec):
    return offered(spec) and spec.get("depth_to") == TIP


def tip_length(hole):
    """How far the drill point reaches past the shoulder."""
    angle = getattr(hole, "DrillPointAngle", 118.0)
    angle = float(getattr(angle, "Value", angle) or 118.0)
    r = float(hole.Diameter.Value) / 2.0
    return r / math.tan(math.radians(angle / 2.0))


def post(hole, spec):
    """After holespec.apply: the hole's depth to its tip or its shoulder, as chosen. True: to tip."""
    if "DrillForDepth" not in hole.PropertiesList:
        return False
    tip = (wants_tip(spec) and str(hole.DepthType) == "Dimension" and str(hole.DrillPoint) == "Angled")
    if tip:
        shoulder = float(hole.Depth.Value) - tip_length(hole)
        cut = 0.0
        if str(getattr(hole, "HoleCutType", "None")) not in ("None", ""):
            try:
                from . import holespec
                cut = holespec.head_floor(hole, spec)
            except Exception:
                cut = 0.0
        if shoulder <= cut + 1e-3:
            App.Console.PrintWarning("Hole Wizard: depth %.2f leaves no straight hole below the head with the depth "
                                     "to the drill tip; measured to the shoulder instead\n" % hole.Depth.Value)
            tip = False
        elif bool(getattr(hole, "Threaded", False)) and str(getattr(hole, "ThreadDepthType", "")) == "Dimension":
            if float(hole.ThreadDepth.Value) > shoulder:
                hole.ThreadDepth = shoulder         # the thread stops where the drill point starts
    if bool(hole.DrillForDepth) != tip:
        hole.DrillForDepth = tip
    return tip


def _apply(hole, spec, sizes_only=False):
    out = ORIGINAL["apply"](hole, spec, sizes_only=sizes_only)
    if sizes_only:
        return out
    try:
        active = post(hole, spec)
        if wants_tip(spec) and spec.get("end") == "Blind":
            # Reopen the feature with the dimensions actually cut.
            from . import holespec
            actual = dict(spec)
            if not active:
                actual["depth_to"] = SHOULDER
            elif hole.Threaded and str(hole.ThreadDepthType) == "Dimension":
                actual["tdepth"] = hole.ThreadDepth.Value
            if actual != spec:
                holespec.store(hole, actual)
    except Exception as _fw_err:
        _fw_log("holetipdepth.post", _fw_err)
    return out


# --------------------------------------------------------------------------- the PropertyManager
def _icon(tip):
    """A hole in section with the depth arrow to its shoulder or its tip."""
    pm = QtGui.QPixmap(20, 20)
    pm.fill(QtCore.Qt.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.Antialiasing, True)
    p.setPen(QtGui.QPen(QtGui.QColor("#505050"), 1.2))
    # the hole: two walls and the drill point
    p.drawLine(QtCore.QPointF(7, 2), QtCore.QPointF(7, 12))
    p.drawLine(QtCore.QPointF(15, 2), QtCore.QPointF(15, 12))
    p.drawLine(QtCore.QPointF(7, 12), QtCore.QPointF(11, 17))
    p.drawLine(QtCore.QPointF(15, 12), QtCore.QPointF(11, 17))
    end = 17.0 if tip else 12.0
    p.setPen(QtGui.QPen(QtGui.QColor("#1f5fbf"), 1.4))
    p.drawLine(QtCore.QPointF(3, 2), QtCore.QPointF(3, end))
    p.drawLine(QtCore.QPointF(1, end), QtCore.QPointF(11 if tip else 7, end))
    p.drawLine(QtCore.QPointF(1, 4), QtCore.QPointF(3, 2))
    p.drawLine(QtCore.QPointF(5, 4), QtCore.QPointF(3, 2))
    p.drawLine(QtCore.QPointF(1, end - 2), QtCore.QPointF(3, end))
    p.drawLine(QtCore.QPointF(5, end - 2), QtCore.QPointF(3, end))
    p.end()
    return QtGui.QIcon(pm)


def _add_toggle(panel):
    label = panel.depth_label
    host = label.parentWidget()
    lay = host.layout() if host is not None else None
    if lay is None:
        return
    row = QtWidgets.QWidget(host)
    row.setObjectName(NAME)
    h = QtWidgets.QHBoxLayout(row)
    h.setContentsMargins(0, 2, 0, 2)
    h.setSpacing(2)
    group = QtWidgets.QButtonGroup(row)
    group.setExclusive(True)
    buttons = {}
    for key, text in ((SHOULDER, "Depth to shoulder"), (TIP, "Depth to tip")):
        b = QtWidgets.QToolButton(row)
        b.setObjectName(NAME + key.title())
        b.setCheckable(True)
        b.setAutoRaise(True)
        b.setIcon(_icon(key == TIP))
        b.setIconSize(QtCore.QSize(20, 20))
        b.setToolTip(text)
        group.addButton(b)
        h.addWidget(b)
        buttons[key] = b
    h.addStretch(1)
    index = lay.indexOf(label)
    if index < 0:
        lay.addWidget(row)
    else:
        lay.insertWidget(index, row)
    panel._fw_depth_to = (row, buttons, group)

    def chosen(key):
        if panel._busy or panel.spec.get("depth_to", SHOULDER) == key:
            return
        panel.spec["depth_to"] = key
        panel._changed("depth_to")          # not "value": the PM is shown again and the edit previewed
    for key, b in buttons.items():
        b.clicked.connect(lambda checked=False, key=key: chosen(key))


def show_toggle(panel):
    found = getattr(panel, "_fw_depth_to", None)
    if not found:
        return
    row, buttons, _group = found
    spec = panel.spec
    on = offered(spec)
    row.setVisible(on)
    key = TIP if spec.get("depth_to") == TIP else SHOULDER
    for k, b in buttons.items():
        b.blockSignals(True)
        b.setChecked(k == key)
        b.blockSignals(False)


def _type_page(self):
    page = ORIGINAL["type_page"](self)
    try:
        _add_toggle(self)
    except Exception as _fw_err:
        _fw_log("holetipdepth.page", _fw_err)
    return page


def _load(self):
    out = ORIGINAL["load"](self)
    try:
        show_toggle(self)
    except Exception as _fw_err:
        _fw_log("holetipdepth.load", _fw_err)
    return out


def install():
    """Wrap holespec; True when on."""
    if not enabled():
        return False
    from . import holespec
    if holespec.apply is not _apply:
        ORIGINAL.setdefault("apply", holespec.apply)
        holespec.apply = _apply
    cls = holespec.HoleSpecPanel
    if cls._type_page is not _type_page:
        ORIGINAL.setdefault("type_page", cls._type_page)
        cls._type_page = _type_page
    if cls._load is not _load:
        ORIGINAL.setdefault("load", cls._load)
        cls._load = _load
    return True
