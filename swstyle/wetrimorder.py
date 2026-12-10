# SPDX-License-Identifier: LGPL-2.1-or-later
"""wetrimorder-050: a Structural Member's corners between groups get a Trim order, as SolidWorks'.

SolidWorks: with the Structural Member being edited, clicking the node at a corner where members of
several groups meet opens the Corner Treatment dialog with "the current trim order of all involved
groups". By default the groups trim in the order they were made: "the second group automatically trimming
with respect to the first group, the third group with respect to both the first and second groups";
"to force both groups to trim simultaneously, set the trim orders equal", which mitres them, so a corner
where three members meet can be mitred all round (Hawk Ridge Systems, "Adjusting the Trim Order of
Weldments", 2016; Javelin, "Creating Weldment Mitered Corners for Three Members", 2015: "click on the node
in the corner and change the Trim Order to 2 ... This changes the corner to miter all three members").
FreeWorks' Structural Member always trimmed a later group's members on the earlier groups' (creation
order), with no node and no way to change it per corner.

With this on, while the Structural Member PropertyManager is open:
- each corner where members of two or more groups meet shows a pink node;
- clicking a node opens Corner Treatment: one Trim order box per group at that corner (1 = trims first).
  OK rebuilds the member with it.
- At that corner a member ending there is trimmed on the members of the groups with a LOWER trim order
  (the lowest first, as before); with an EQUAL trim order, a member of another group ending at the same
  point is mitred with it (trimmed simultaneously), one running through is trimmed on as a lower one;
  groups with a higher order are trimmed on this one instead.
- Without a trim order set, a corner is as before (Group1 = 1, Group2 = 2...).
The orders are saved with the feature (SWCornerTrimOrder), each corner known by the path segments that
meet there, so an order holds when the sketch changes size.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/WeldmentCornerTrimOrder (bool; the
next rebuild / the next time the PropertyManager opens).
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


import json
import time

import FreeCAD as App

PARAM = "WeldmentCornerTrimOrder"
PROP = "SWCornerTrimOrder"
TITLE = "Corner Treatment"
NODE_PX = 12            # a click this near a node (screen pixels) picks it
END_TOL = 1e-4          # mm: a segment ending at the corner
SWALLOW = 0.6           # s: a node click is not also a pick of a path segment


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


# ---------------------------------------------------------------- the stored orders
def stored(obj):
    try:
        data = json.loads(getattr(obj, PROP, "") or "{}")
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save(obj, data):
    if PROP not in obj.PropertiesList:
        obj.addProperty("App::PropertyString", PROP, "Structural Member", "Trim order of the groups at each corner (JSON)")
        obj.setEditorMode(PROP, 2)
    setattr(obj, PROP, json.dumps(data, sort_keys=True))


def order(obj, key, gi, data=None):
    """Group gi's trim order at the corner key (1-based; unset = its group number)."""
    data = stored(obj) if data is None else data
    try:
        return int(data.get(key, {}).get(str(gi), gi + 1))
    except (TypeError, ValueError):
        return gi + 1


# ---------------------------------------------------------------- corners
def _seg_dist(a0, a1, p):
    d = a1 - a0
    L2 = d.dot(d)
    if L2 <= 0:
        return (p - a0).Length
    t = max(0.0, min(1.0, (p - a0).dot(d) / L2))
    return (a0 + d * t - p).Length


def _name(s, e):
    return "%s:%s" % (getattr(s, "Name", s), e)


def at_corner(built, point, reach, ends_of):
    """{group index: [(segment index, ends there?)]} of the segments of each group at the point."""
    out = {}
    for gi, entry in enumerate(built):
        for k, (s, e) in enumerate(entry[1]):
            try:
                a0, a1 = ends_of(s, e)
            except Exception:
                continue
            ends_here = min((a0 - point).Length, (a1 - point).Length) <= END_TOL
            if ends_here or _seg_dist(a0, a1, point) <= reach:
                out.setdefault(gi, []).append((k, ends_here))
    return out


def corner_key(built, point, reach, ends_of):
    """The corner's name: the path segments that meet there (stays when the sketch changes size)."""
    here = at_corner(built, point, reach, ends_of)
    return "|".join(sorted(_name(*built[gi][1][k]) for gi, rows in here.items() for k, _e in rows))


def trimmers(obj, built, gi, point, reach, ends_of):
    """wemember's trims between groups: the groups a member of group gi ending at point is trimmed on, the
    lowest trim order first (unset: the groups before it, as before)."""
    data = stored(obj)
    key = corner_key(built, point, reach, ends_of)
    mine = order(obj, key, gi, data)
    here = at_corner(built, point, reach, ends_of)
    lower = []
    for h in range(len(built)):
        o = order(obj, key, h, data)
        if h == gi or o > mine:
            continue
        if o == mine and any(ends for _k, ends in here.get(h, ())):
            continue            # same order, ending here too: mitred with it (mitre_with), not trimmed on it
        lower.append((o, h))
    return [built[h] for _o, h in sorted(lower)]


def mitre_with(obj, built, gi, point, reach, ends_of):
    """The profile of a member of another group with the SAME trim order ending at the point (trimmed together:
    mitred), or None."""
    data = stored(obj)
    if not data:
        return None
    key = corner_key(built, point, reach, ends_of)
    mine = order(obj, key, gi, data)
    for h, entry in enumerate(built):
        if h == gi or order(obj, key, h, data) != mine:
            continue
        for k, (s, e) in enumerate(entry[1]):
            try:
                a0, a1 = ends_of(s, e)
            except Exception:
                continue
            if min((a0 - point).Length, (a1 - point).Length) <= END_TOL:
                return entry[2][k]
    return None


def corners_of(built, reach, ends_of):
    """[(point, key, [group indices])] of the corners where two or more groups meet (a segment end there)."""
    seen, out = set(), []
    for entry in built:
        for s, e in entry[1]:
            try:
                ends = ends_of(s, e)
            except Exception:
                continue
            for p in ends:
                here = at_corner(built, p, reach, ends_of)
                if len(here) < 2:
                    continue
                key = corner_key(built, p, reach, ends_of)
                if key in seen:
                    continue
                seen.add(key)
                out.append((p, key, sorted(here)))
    return out


def set_orders(obj, key, orders):
    """orders: {group index: trim order}; orders equal to the groups' own numbers are not kept."""
    data = stored(obj)
    row = {str(g): int(o) for g, o in orders.items()}
    if all(int(o) == int(g) + 1 for g, o in orders.items()):
        data.pop(key, None)
    else:
        data[key] = row
    save(obj, data)


# ---------------------------------------------------------------- in the PropertyManager
def _model(panel):
    """(built-like list, reach, ends_of) for the panel's groups."""
    from . import wemember as we
    doc = panel.obj.Document
    built = []
    for g in panel.groups:
        segs = [(doc.getObject(s), e) for s, e in g["segments"]]
        built.append((g, [(s, e) for s, e in segs if s is not None], None, None, None))
    row = we.find_size(panel.obj.Standard, panel.obj.Type, panel.obj.Size)
    reach = we._size_of(row) / 2 if row is not None else 1.0
    return built, reach, we._ends


class Nodes:
    """The pink corner nodes in the 3D view and the click that opens Corner Treatment."""

    def __init__(self, panel, view):
        from pivy import coin
        self.panel, self.view = panel, view
        self.root = coin.SoSeparator()
        self.corners = []
        self.cb = None
        self.until = 0.0
        view.getSceneGraph().addChild(self.root)
        self.cb = view.addEventCallback("SoMouseButtonEvent", self.clicked)

    def show(self):
        from pivy import coin
        self.root.removeAllChildren()
        built, reach, ends_of = _model(self.panel)
        self.corners = corners_of(built, reach, ends_of)
        r = max(reach * 0.6, 0.5)
        for p, _key, _groups in self.corners:
            sep = coin.SoSeparator()
            at = coin.SoTranslation()
            at.translation.setValue(p.x, p.y, p.z)
            mat = coin.SoMaterial()
            mat.diffuseColor.setValue(1.0, 0.2, 0.8)
            mat.emissiveColor.setValue(0.6, 0.1, 0.5)
            ball = coin.SoSphere()
            ball.radius.setValue(r)
            for n in (at, mat, ball):
                sep.addChild(n)
            self.root.addChild(sep)

    def hit(self, pos):
        """The corner under the screen position, or None."""
        if not self.corners:
            return None
        x, y = pos
        p0 = self.view.getPoint(x, y)
        p1 = self.view.getPoint(x + NODE_PX, y)
        tol = (p1 - p0).Length
        d = self.view.getViewDirection()
        d = d.normalize() if d.Length > 0 else d
        best = None
        for c in self.corners:
            v = c[0] - p0
            off = (v - d * v.dot(d)).Length           # distance from the click's line of sight
            if off <= tol and (best is None or off < best[0]):
                best = (off, c)
        return best[1] if best else None

    def clicked(self, info):
        if info.get("Button") != "BUTTON1" or info.get("State") != "DOWN":
            return
        try:
            c = self.hit(info.get("Position"))
        except Exception as _fw_err:
            _fw_log("wetrimorder.py:hit", _fw_err)
            return
        if c is None:
            return
        self.until = time.monotonic() + SWALLOW
        from PySide import QtCore
        QtCore.QTimer.singleShot(0, lambda: open_corner(self.panel, c))

    def remove(self):
        try:
            if self.cb is not None:
                self.view.removeEventCallback("SoMouseButtonEvent", self.cb)
        except Exception as _fw_err:
            _fw_log("wetrimorder.py:cb", _fw_err)
        try:
            self.view.getSceneGraph().removeChild(self.root)
        except Exception as _fw_err:
            _fw_log("wetrimorder.py:remove", _fw_err)


def attach(panel):
    """wemember.Panel opened: the nodes (switch on, a 3D view open)."""
    if not enabled():
        return
    try:
        import FreeCADGui as Gui
        view = Gui.ActiveDocument.ActiveView if Gui.ActiveDocument else None
        if view is None:
            return
        panel._fw_nodes = Nodes(panel, view)
        panel._fw_nodes.show()
    except Exception as _fw_err:
        _fw_log("wetrimorder.py:attach", _fw_err)


def refresh(panel):
    nodes = getattr(panel, "_fw_nodes", None)
    if nodes is not None:
        try:
            nodes.show()
        except Exception as _fw_err:
            _fw_log("wetrimorder.py:refresh", _fw_err)


def detach(panel):
    nodes = getattr(panel, "_fw_nodes", None)
    if nodes is not None:
        nodes.remove()
        panel._fw_nodes = None


def swallow(panel):
    """True just after a node was clicked: the click is not a pick of a path segment."""
    nodes = getattr(panel, "_fw_nodes", None)
    return nodes is not None and time.monotonic() < nodes.until


# ---------------------------------------------------------------- the dialog
def dialog(panel, corner, parent=None):
    """Corner Treatment: a Trim order box per group at the corner. Returns (QDialog, {group: spin box})."""
    from PySide import QtWidgets
    _p, key, groups_here = corner
    d = QtWidgets.QDialog(parent)
    d.setObjectName("SWWECornerTreatment")
    d.setWindowTitle(TITLE)
    form = QtWidgets.QFormLayout(d)
    form.addRow(QtWidgets.QLabel("Trim order"))
    boxes = {}
    data = stored(panel.obj)
    for g in groups_here:
        b = QtWidgets.QSpinBox()
        b.setObjectName("SWWETrimOrder%d" % (g + 1))
        b.setRange(1, max(len(panel.groups), 1))
        b.setValue(order(panel.obj, key, g, data))
        b.setToolTip("Groups with a lower trim order trim this group's members; an equal one mitres them together")
        form.addRow("Group%d" % (g + 1), b)
        boxes[g] = b
    bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
    bb.accepted.connect(d.accept)
    bb.rejected.connect(d.reject)
    form.addRow(bb)
    return d, boxes


def apply(panel, key, boxes):
    """OK in Corner Treatment: keep the orders and rebuild the member."""
    set_orders(panel.obj, key, {g: b.value() for g, b in boxes.items()})
    panel._changed()


def open_corner(panel, corner):
    try:
        import FreeCADGui as Gui
        Gui.Selection.clearSelection()
    except Exception as _fw_err:
        _fw_log("wetrimorder.py:clear", _fw_err)
    try:
        import FreeCADGui as Gui
        parent = Gui.getMainWindow()
    except Exception:
        parent = None
    d, boxes = dialog(panel, corner, parent)
    if d.exec():
        apply(panel, corner[1], boxes)
