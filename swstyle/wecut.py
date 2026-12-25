# SPDX-License-Identifier: LGPL-2.1-or-later
"""Extruded Cut in a weldment, as SolidWorks makes it: the cut goes through the structural members.

FreeWorks' members are separate bodies, and the part's own Body is empty, so FreeCAD's Pocket has no
solid to cut. Here Cut-Extrude1 is a weldment feature like Trim/Extend: it cuts every member its
profile reaches (Feature Scope: All bodies), or the members picked, and the cut members take the
bodies' names. The end conditions and draft of both directions are in wecutends; From, Direction of Extrusion,
Thin Feature and Selected Contours in wecutprofile; Flip side to cut, Reverse Direction and Feature Scope are here.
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
import re

import FreeCAD as App
import FreeCADGui as Gui
import Part
from PySide import QtWidgets

from . import contours, facehover, naming, webodies, wecutends, wecutprofile, wepick, weplates, wetrim
from .facemerge import tidy

COMMAND = "SWStyle_WECutExtrude"
TITLE = "Cut-Extrude"
LABEL = "Cut-Extrude"
GROUP = "Cut-Extrude"
TOL = 1e-6


def _load(text, default):
    try:
        return json.loads(text or "")
    except Exception:
        return default


def all_refs(doc):
    from . import wemember
    return [ref for sm in wemember.structural_members(doc) for ref in wetrim.refs_of(sm)]


def wants(doc=None):
    """A weldment whose active Body has no solid: FreeCAD's Pocket would refuse."""
    doc = doc or App.ActiveDocument
    if doc is None or not all_refs(doc):
        return False
    try:
        body = Gui.ActiveDocument.ActiveView.getActiveObject("pdbody")
    except Exception:
        body = None
    if body is None:
        return True
    try:
        return body.Shape.isNull() or not body.Shape.Solids
    except Exception as _fw_err:
        _fw_log("wecut.py:68", _fw_err)
        return True


def is_cut(obj):
    return type(getattr(obj, "Proxy", None)).__name__ == "WeldmentCut"


# ---------------------------------------------------------------- the cut
def _before(wc, refs=None):
    """The bodies the cut can reach (or those of refs), as the features before it left them."""
    tips = [weplates.tip(wc.Document, ref, wc) for ref in (_scope(wc) if refs is None else refs)]
    return [t.Shape for t in tips if t is not None and not t.Shape.isNull()]


def _ways(wc, at):
    """[("" or "2", its direction)] of the cut."""
    d = wecutprofile.direction(wc, at)
    if wc.Reversed:
        d = -d
    two = getattr(wc, "Direction2", False) and wc.EndCondition not in wecutends.ONE_WAY
    return [("", d)] + [("2", -d)] * two


def _away(wc):
    """True when a new cut would start away from the bodies: its sketch is on a face, or beside them all."""
    face, at = wecutprofile.profile(wc)
    d, shapes = wecutprofile.direction(wc, at), _before(wc)

    def near(way):
        slab = face.extrude(way * 0.1)
        return any(slab.BoundBox.intersect(s.BoundBox) and slab.common(s).Volume > 1e-6 for s in shapes)
    if near(-d):
        return not near(d)
    return not near(d) and not any(wecutends.height(at, d, s) > 0 for s in shapes)


# While the weldment is built (wemember.refresh): {name of a cut: its solid, for all the bodies it cuts}
_KEPT = None


def keep_tools(on):
    global _KEPT
    _KEPT = {} if on else None


def _measure(wc):
    """Up To Next: the depth of each direction, for the members as they are now."""
    if _KEPT is not None:
        _KEPT[wc.Name] = None
    if not any(getattr(wc, "EndCondition" + s, "") == wecutends.NEXT for s in ("", "2")):
        return
    wc.NextDepth = wc.NextDepth2 = 0.0
    face, at = wecutprofile.profile(wc)
    for s, d in _ways(wc, at):
        if getattr(wc, "EndCondition" + s) == wecutends.NEXT:
            setattr(wc, "NextDepth" + s, wecutends.next_depth(at, d, face, wecutends.lean(wc, s), _before(wc),
                                                              _size(wc)))


def tool(wc, size=None):
    """The solid the cut takes away."""
    if size is None and _KEPT and _KEPT.get(wc.Name) is not None:
        return _KEPT[wc.Name]
    face, at = wecutprofile.profile(wc)
    big = size or _size(wc)

    def reach(d):
        """How far the members go from the start of the cut on d's side."""
        return max([wecutends.height(at, d, shape) for shape in _before(wc, weplates.all_refs(wc.Document, wc))] or [0])
    solid = None
    for s, d in _ways(wc, at):
        part = wecutends.solid(wc, s, face, d, big, reach, at)
        solid = part if solid is None else solid.fuse(part)
    if getattr(wc, "FlipSide", False):
        # Flip side to cut: what is outside the profile goes
        box = _box(wc)
        box.enlarge(10.0)
        whole = Part.makeBox(box.XLength, box.YLength, box.ZLength, App.Vector(box.XMin, box.YMin, box.ZMin))
        solid = whole.cut(solid)
    if size is None and _KEPT is not None and wc.Name in _KEPT:
        _KEPT[wc.Name] = solid
    return solid


def _why_not(wc):
    """What to tell when nothing was cut."""
    if not _scope(wc) and all_refs(wc.Document):
        return "Select the bodies to cut."
    try:
        _measure(wc)
        tool(wc)
    except Exception as error:
        return str(error)
    return "The cut does not reach any body."


def _box(wc):
    box = App.BoundBox()
    for shape in _before(wc, weplates.all_refs(wc.Document, wc)):
        box.add(shape.BoundBox)
    return box


def _size(wc):
    box = _box(wc)
    return (box.DiagonalLength if box.isValid() else 1000.0) * 2 + 10.0


class WeldmentCut:
    def __init__(self, obj):
        add = obj.addProperty
        add("App::PropertyLinkGlobal", "Profile", GROUP, "The sketch of the cut")
        add("App::PropertyString", "EndCondition", GROUP, "Direction 1: where the cut ends")
        add("App::PropertyLength", "Depth", GROUP, "Depth (Blind)")
        add("App::PropertyBool", "Reversed", GROUP, "Reverse Direction")
        add("App::PropertyBool", "ScopeAll", "Feature Scope", "All bodies")
        add("App::PropertyString", "Scope", "Feature Scope", "The bodies picked (JSON)")
        add("App::PropertyLinkList", "Created", GROUP, "Objects made by this feature")
        add("App::PropertyString", "Outputs", GROUP, "Newest shape of each cut body (JSON)")
        for name in ("Scope", "Created", "Outputs"):
            obj.setEditorMode(name, 2)
        obj.EndCondition = wecutends.ENDS[0]
        obj.Depth = 10.0
        obj.ScopeAll = True
        obj.Scope = "[]"
        obj.Outputs = "{}"
        _more(obj)
        obj.Proxy = self

    def execute(self, obj):
        from . import wemember
        if not wemember.refreshing() and not obj.Created and not getattr(obj, "Suppressed", False):
            tool(obj)           # says why it cannot be made
            raise RuntimeError("The cut does not reach any of its bodies.")

    def onDocumentRestored(self, obj):
        wepick.restored(obj)

    def dumps(self):
        return None

    def loads(self, state):
        return None


def _more(obj):
    """Direction 2, Flip side to cut and what was added later (older cuts get them when edited)."""
    wecutends.add_props(obj, GROUP)
    wecutprofile.add_props(obj, GROUP)
    add = obj.addProperty
    if "CutsPlates" not in obj.PropertiesList:      # an older cut goes on without, until it is edited
        add("App::PropertyBool", "CutsPlates", "Feature Scope", "End caps, gussets and copies are bodies to cut too")
        obj.setEditorMode("CutsPlates", 2)
        obj.CutsPlates = True
    if "Pieces" not in obj.PropertiesList:          # an older cut keeps what it left in one body, until it is edited
        add("App::PropertyBool", "Pieces", "Feature Scope", "Each piece that the cut leaves of a body is a body")
        add("App::PropertyString", "Made", GROUP, "What the cut took when the weldment was built (JSON)")
        add("App::PropertyString", "Numbers", GROUP, "Where along its member each piece was (JSON)")
        for name in ("Pieces", "Made", "Numbers"):
            obj.setEditorMode(name, 2)
        obj.Pieces = True
    if "AutoSelect" not in obj.PropertiesList:
        add("App::PropertyBool", "AutoSelect", "Feature Scope", "Auto-select: the bodies the cut reached when it was made")
        obj.AutoSelect = bool(obj.ScopeAll)         # an older cut keeps the bodies that were picked for it
        for s in ("", "2"):
            add("App::PropertyLength", "NextDepth" + s, GROUP, "Up To Next: the depth it came to")
            obj.setEditorMode("NextDepth" + s, 1)
    if "FlipSide" in obj.PropertiesList:
        return
    add("App::PropertyBool", "FlipSide", GROUP, "Flip side to cut")
    add("App::PropertyBool", "Direction2", GROUP, "Direction 2")
    add("App::PropertyString", "EndCondition2", GROUP, "Direction 2: where the cut ends")
    add("App::PropertyLength", "Depth2", GROUP, "Direction 2 depth (Blind)")
    obj.EndCondition2 = "Blind"
    obj.Depth2 = 10.0


def _cutter(wc, body):
    """The solid that a cut takes from a body. (webodycut: a cut of the part's own solid body)"""
    return wc.Proxy.tool(wc, body.Shape) if hasattr(wc.Proxy, "tool") else tool(wc)


def _marks(wc, body):
    """Points that tell a cut's solid from another one."""
    solid = _cutter(wc, body)
    return None if solid is None else [tuple(v.Point) for v in solid.Vertexes] + [
        tuple(e.valueAt(e.FirstParameter + (e.LastParameter - e.FirstParameter) * f)) for e in solid.Edges for f in (0.25, 0.5, 0.75)]


def _once(execute):
    """A cut body and its cut link to each other, so FreeCAD rebuilds both every time: nothing to do when nothing changed."""
    def run(self, obj):
        body, wc = obj.TrimmedBody, obj.Cut
        made = getattr(self, "made", None)      # (the body before the cut, _marks of the cut, the result)
        if None not in (body, wc, made) and made[0].isSame(body.Shape) and made[2].isSame(obj.Shape) and \
                made[1] == _marks(wc, body):
            return
        execute(self, obj)
        if None not in (body, wc) and not body.Shape.isNull():
            self.made = body.Shape, _marks(wc, body), obj.Shape
    return run


_LEFT = {}          # (document, cut, body) -> (its shape, _marks of the cut, pieces())


def pieces(wc, body):
    """What the cut leaves of a body, [solid]: in order along a member, else by place. Every piece asks: cut once."""
    key, now = (wc.Document.Name, wc.Name, body.Name), _marks(wc, body)
    kept = _LEFT.get(key)
    if kept is None or not kept[0].isSame(body.Shape) or kept[1] != now:
        cutter = _cutter(wc, body)
        shape = body.Shape if cutter is None else body.Shape.cut(cutter)
        solids = [s for s in shape.Solids if s.Volume > TOL]
        if len(solids) > 1:
            u = App.Vector()
            if wetrim.base_of(body) is not None:
                start, end = wetrim.line_at(body)
                u = (end - start).normalize()
            solids.sort(key=lambda s: [round(x, 4) for x in (s.CenterOfMass.dot(u), *s.CenterOfMass)])
        if len(_LEFT) > 200:
            _LEFT.clear()
        kept = _LEFT[key] = body.Shape, now, solids
    return kept[2]


def _numbers(wc, ref, body, solids):
    """The number of each piece of a body, in the order of pieces(). Later features know a piece by its number: as many
    pieces as before keep them in their order along the member; else a number stays with the piece that takes up most of
    the old one's place, first the numbers that later features use, and a new piece gets one that was never used. A piece
    that is gone leaves its features without a body, and they say so."""
    if "Numbers" not in wc.PropertiesList or wetrim.base_of(body) is None or not solids:
        return list(range(len(solids)))
    start, end = wetrim.line_at(body)
    u = (end - start).normalize()
    now = []
    for s in solids:
        at = [v.Point.dot(u) for v in s.Vertexes]      # (not from the start: that moves when the member gets longer there)
        now.append((min(at), max(at)))
    kept = _load(wc.Numbers, {})
    old, unused = kept.get(ref, ({}, 0))
    if len(solids) == 1 and (not old or "0" in old and _shared(old["0"], now[0]) > TOL):
        return [0]                      # in one piece again: the places of the others are remembered
    if len(old) == len(now):
        numbers = [int(n) for n, _place in sorted(old.items(), key=lambda item: item[1])]
    else:
        numbers = [None] * len(now)
    used = _used(wc, ref) if len(old) != len(now) else ()
    for _free, share, n, k in sorted((int(n) not in used, -_shared(place, new), int(n), k)
                                     for n, place in old.items() for k, new in enumerate(now)):
        if share < -TOL and numbers[k] is None and n not in numbers:
            numbers[k] = n
    for k, n in enumerate(numbers):
        if n is None:
            numbers[k], unused = unused, unused + 1
        else:
            unused = max(unused, n + 1)
    kept[ref] = {n: [round(x, 4) for x in place] for n, place in zip(numbers, now)}, unused
    wc.Numbers = json.dumps(kept)
    return numbers


def _used(wc, ref):
    """The numbers of this body's pieces that features made after the cut work on."""
    from . import weplace
    piece = re.compile(r"\b%s(?:[/.]%s\.(\d+))?(?![\w])" % (re.escape(ref), re.escape(wc.Name)))
    used = set()
    for o in weplace._ours(wc.Document):
        if o.ID <= wc.ID or o in wc.Created or "BodyRefs" in o.PropertiesList:      # (a cut list item names every body)
            continue
        for prop in o.PropertiesList:
            if o.getTypeIdOfProperty(prop) in ("App::PropertyString", "App::PropertyStringList"):
                value = getattr(o, prop)
                for text in (value,) if isinstance(value, str) else value:
                    used.update(int(n or 0) for n in piece.findall(text))
    return used


def _shared(a, b):
    """How much two stretches of a member have in common."""
    return min(a[1], b[1]) - max(a[0], b[0])


class CutBody:
    """A body with the cut taken away, or one of the pieces that the cut leaves of it."""

    def __init__(self, obj):
        obj.addProperty("App::PropertyLink", "TrimmedBody", GROUP, "The member before the cut")
        obj.addProperty("App::PropertyLink", "Cut", GROUP, "The Cut-Extrude")
        obj.Proxy = self

    @_once
    def execute(self, obj):
        body, wc = obj.TrimmedBody, obj.Cut
        if body is None or wc is None or body.Shape.isNull():
            return
        if hasattr(obj, "Number"):
            found = pieces(wc, body)
            if obj.Number >= len(found):
                return                  # the cut leaves fewer now: the weldment is built again (others)
            shape = found[obj.Number]
        else:
            cutter = _cutter(wc, body)
            shape = body.Shape if cutter is None else body.Shape.cut(cutter)
        try:
            shape = tidy(shape)
        except Exception as _fw_err:
            _fw_log("wecut.py:183", _fw_err)
        obj.Shape = shape

    def dumps(self):
        return None

    def loads(self, state):
        return None


class ViewProviderCutBody:
    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object

    def claimChildren(self):
        return []

    def dumps(self):
        return None

    def loads(self, state):
        return None


def _choosing(wc):
    """Auto-select, and the bodies are not chosen yet."""
    return not wc.ScopeAll and getattr(wc, "AutoSelect", False) and not _load(wc.Scope, [])


def _scope(wc):
    """The bodies the cut may cut."""
    refs = weplates.all_refs(wc.Document, wc) if getattr(wc, "CutsPlates", False) else all_refs(wc.Document)
    if wc.ScopeAll or _choosing(wc):
        return refs
    picked = _load(wc.Scope, [])
    return [r for r in picked if r in refs]


def others(wc):
    """True when wc no longer reaches a body that it cut, or reaches another one: the frame was changed, and FreeCAD's own
    rebuild cuts the same bodies as before."""
    outputs = _load(wc.Outputs, {})
    if "" in outputs.values():
        return True
    for o in wc.Created:
        whole = getattr(getattr(o, "TrimmedBody", None), "Shape", None)
        if whole is not None and (o.Shape.isNull() or not o.Shape.Solids or o.Shape.Volume > whole.Volume * (1 - 1e-9)):
            return True
    if getattr(wc, "Pieces", False):        # or it leaves more pieces of one, or fewer
        for body in {o.TrimmedBody.Name: o.TrimmedBody for o in wc.Created if getattr(o, "Cut", None) is wc}.values():
            if len(pieces(wc, body)) != sum(o.TrimmedBody is body for o in wc.Created if getattr(o, "Cut", None) is wc):
                return True
    left = [r for r in _scope(wc) if r not in outputs]
    try:
        cutter = tool(wc) if left else None
    except Exception:
        return bool(wc.Created)
    for tip in (weplates.tip(wc.Document, ref, wc) for ref in left):
        if tip is not None and not tip.Shape.isNull() and tip.Shape.BoundBox.intersect(cutter.BoundBox) and \
                tip.Shape.common(cutter).Volume >= TOL:
            return True
    return False


def _look(wc):
    """The cut's solid, for its property Made."""
    try:
        solid = tool(wc)
    except Exception:
        solid = None
    return "" if solid is None else json.dumps([round(x, 3) + 0.0 for v in solid.Vertexes for x in v.Point] +
                                               [round(solid.Volume, 2)])


_ASKED = {}         # (document, cut) -> the _look that others() was asked for


def drawn_anew(doc):
    """True when the sketch or the depth of a cut was changed, and it takes other bodies now or leaves other pieces.
    FreeCAD's own rebuild cuts the same bodies again."""
    again = False
    for wc in doc.Objects:
        if type(getattr(wc, "Proxy", None)).__name__ != "WeldmentCut" or not getattr(wc, "Made", "") or \
                getattr(wc, "Suppressed", False):
            continue
        now, key = _look(wc), (doc.Name, wc.Name)
        if now != wc.Made and _ASKED.get(key) != now:
            _ASKED[key] = now
            again = others(wc) or getattr(wc, "Numbers", "") not in ("", "{}") or again
    return again


def build(wc):
    """Cuts the bodies' current shapes."""
    try:
        _measure(wc)
        cutter = tool(wc)
    except Exception:
        cutter = None
    cut = cut_bodies(wc, cutter, _scope(wc))
    if "Made" in wc.PropertiesList:
        wc.Made = _look(wc)
        _ASKED.pop((wc.Document.Name, wc.Name), None)
    if _choosing(wc) and cut:
        wc.Scope = json.dumps(cut)


def cut_bodies(wc, cutter, refs):
    """Takes cutter away from the bodies of refs, as the features before wc left them. Returns the ones it reached.
    cutter: a solid, or a function that gives the solid for a body's shape (None: the body is not reached)."""
    doc = wc.Document
    created, outputs = [], {}
    if cutter is not None:
        for ref in refs:
            tip = weplates.tip(doc, ref, wc)
            if tip is None or tip.Shape.isNull():
                continue
            try:
                solid = cutter(tip.Shape) if callable(cutter) else cutter
                if solid is None or not tip.Shape.BoundBox.intersect(solid.BoundBox):
                    continue
                taken = tip.Shape.common(solid).Volume
            except Exception:
                continue
            if taken < TOL:
                continue
            if taken > tip.Shape.Volume - TOL:
                outputs[ref] = ""       # nothing of it is left
                continue
            body = weplates.body(tip, created)
            found = pieces(wc, body) if getattr(wc, "Pieces", False) else []
            count, numbers = len(found), _numbers(wc, ref, body, found) or [0]
            if 0 not in numbers:
                outputs[ref] = ""       # the first piece is gone
            for k, n in enumerate(numbers):
                obj = doc.addObject("Part::FeaturePython", "MemberCut")
                CutBody(obj)
                if App.GuiUp:
                    ViewProviderCutBody(obj.ViewObject)
                obj.TrimmedBody = body
                obj.Cut = wc
                if count > 1:
                    obj.addProperty("App::PropertyInteger", "Number", GROUP, "Which of the pieces")
                    obj.Number = k
                created.append(obj)
                outputs[webodies._copy_ref(ref, wc, n) if n else ref] = obj.Name
    cut = list(outputs)
    weplates.rest(wc, created, outputs)
    wc.Created = created
    wc.Outputs = json.dumps(outputs)
    if App.GuiUp:
        for o in created:
            try:
                o.ViewObject.Visibility = False
            except Exception as _fw_err:
                _fw_log("wecut.py:244", _fw_err)
    wc.touch()
    return cut


class ViewProviderWeldmentCut:
    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object
        from . import wemember
        wemember._empty_mode(vobj)              # counts as shown: a black row, not a gray one

    def getDisplayModes(self, vobj):
        return ["Default"]

    def getDefaultDisplayMode(self):
        return "Default"

    def getIcon(self):
        return ":/icons/PartDesign_Pocket.svg"

    def claimChildren(self):
        if not hasattr(self, "Object"):     # asked before attach() on a reopened file (pkg123)
            return []
        return [self.Object.Profile] if getattr(self.Object, "Profile", None) is not None else []

    def setEdit(self, vobj, mode=0):
        if mode != 0:
            return None
        Gui.Control.showDialog(Panel(vobj.Object, False))
        return True

    def unsetEdit(self, vobj, mode=0):
        return None

    def doubleClicked(self, vobj):
        Gui.ActiveDocument.setEdit(vobj.Object.Name, 0)
        return True

    def onDelete(self, vobj, subelements):
        wetrim.delete(vobj.Object)
        return True

    def dumps(self):
        return None

    def loads(self, state):
        return None


def make(doc, sketch):
    obj = doc.addObject("App::FeaturePython", "WeldmentCut")
    WeldmentCut(obj)
    if App.GuiUp:
        ViewProviderWeldmentCut(obj.ViewObject)
    obj.Label = naming.next_label(doc, LABEL)
    obj.Profile = sketch
    if App.GuiUp:
        try:
            sketch.ViewObject.Visibility = False
        except Exception as _fw_err:
            _fw_log("wecut.py:299", _fw_err)
    return obj


# ---------------------------------------------------------------- PropertyManager
class Panel:
    def __init__(self, obj, new):
        from . import wemember
        self.obj, self.new = obj, new
        self.busy = True
        self.active = None          # the direction whose box takes the next pick
        self.scope = _load(obj.Scope, [])
        if not new:
            obj.Document.openTransaction(TITLE)
        _more(obj)
        self.form = QtWidgets.QWidget()
        self.form.setWindowTitle(TITLE)
        self.form.setProperty("swstyle_pm_title", obj.Label)
        self.form.setProperty("swstyle_pm_icon", "FEATURES_EXTRUDE_CUT")
        lay = QtWidgets.QVBoxLayout(self.form)
        self.start = wecutprofile.From(self, self.form)
        lay.addWidget(self.start.group)
        box = QtWidgets.QGroupBox("Direction 1", self.form)
        bl = QtWidgets.QFormLayout(box)
        self.one = wecutends.Rows(self, bl, box, "", wecutends.ENDS)
        self.end = self.one.end
        self.reverse = QtWidgets.QCheckBox("Reverse Direction", box)
        self.reverse.setObjectName("SWWECutReverse")
        self.reverse.setChecked(obj.Reversed)
        self.flip = QtWidgets.QCheckBox("Flip side to cut", box)
        self.flip.setObjectName("SWWECutFlipSide")
        self.flip.setChecked(obj.FlipSide)
        bl.addRow(self.end)
        bl.addRow(self.reverse)
        self.one.add_rows()
        self.way = wecutprofile.Direction(self, box)
        bl.addRow(self.way.ref)
        bl.addRow(self.flip)
        self.one.add_draft()
        lay.addWidget(box)
        self.dir2 = QtWidgets.QGroupBox("Direction 2", self.form)
        self.dir2.setObjectName("SWWECutDirection2")
        self.dir2.setCheckable(True)
        self.dir2.setChecked(obj.Direction2)
        d2 = QtWidgets.QFormLayout(self.dir2)
        self.two = wecutends.Rows(self, d2, self.dir2, "2", wecutends.ENDS2)
        d2.addRow(self.two.end)
        self.two.add_rows()
        self.two.add_draft()
        lay.addWidget(self.dir2)
        self.thin = wecutprofile.Thin(self, self.form)
        lay.addWidget(self.thin.group)
        self.contours = wecutprofile.Picks(self, self.form)
        lay.addWidget(self.contours.group)
        scope = QtWidgets.QGroupBox("Feature Scope", self.form)
        sl = QtWidgets.QVBoxLayout(scope)
        self.all = QtWidgets.QRadioButton("All bodies", scope)
        self.all.setObjectName("SWWECutAllBodies")
        self.some = QtWidgets.QRadioButton("Selected bodies", scope)
        self.some.setObjectName("SWWECutSelectedBodies")
        (self.all if obj.ScopeAll else self.some).setChecked(True)
        self.auto = QtWidgets.QCheckBox("Auto-select", scope)
        self.auto.setObjectName("SWWECutAutoSelect")
        self.auto.setToolTip("The bodies the cut reaches now. Bodies added later are not cut.")
        self.auto.setChecked(obj.AutoSelect)
        self.bodies = QtWidgets.QListWidget(scope)
        self.bodies.setObjectName("SWWECutBodies")
        self.bodies.setToolTip("Bodies to Affect. Pick them in the view; Delete removes one.")
        self.bodies.setMaximumHeight(90)
        self.keys = wecutends.ListKeys(self.bodies, self._bodies_used, self._remove_body)
        for w in (self.all, self.some, self.auto, self.bodies):
            sl.addWidget(w)
        lay.addWidget(scope)
        self.error = QtWidgets.QLabel(self.form)
        self.error.setWordWrap(True)
        self.error.setStyleSheet("color:#d04040")
        self.error.hide()
        lay.addWidget(self.error)
        lay.addStretch(1)
        for part in (self.start, self.one, self.two, self.thin):
            part.connect()
        self.reverse.toggled.connect(self._changed)
        self.all.toggled.connect(self._changed)
        self.auto.toggled.connect(self._changed)
        self.flip.toggled.connect(self._changed)
        self.dir2.toggled.connect(self._changed)
        self.busy = False
        self._show()
        # a click for a contour or a face goes there, not to an edge that lies behind it at the pointer
        facehover.faces_only(self, lambda me: me.active is not None and me.active.wants() in ("Contour", "Face"))
        Gui.Selection.addObserver(self)
        self._changed()

    def _show(self):
        self.start.show()
        self.one.show()
        self.thin.show()
        self.dir2.setVisible(self.end.currentText() not in wecutends.ONE_WAY)
        self.two.show(self.dir2.isChecked())
        self.auto.setVisible(self.some.isChecked())
        self.bodies.setVisible(self.some.isChecked() and not self.auto.isChecked())
        self.bodies.clear()
        doc = self.obj.Document
        for ref in self.scope:
            self.bodies.addItem(weplates.name_of(doc, ref) or wetrim.label_of(doc, ref))

    def _changed(self, *args):
        if self.busy:
            return
        obj = self.obj
        for part in (self.start, self.one, self.two, self.thin):
            part.write()
        obj.Reversed = self.reverse.isChecked()
        obj.ScopeAll = self.all.isChecked()
        obj.FlipSide = self.flip.isChecked()
        obj.Direction2 = self.dir2.isChecked() and self.end.currentText() not in wecutends.ONE_WAY
        obj.AutoSelect = self.auto.isChecked()
        obj.Scope = json.dumps([] if obj.ScopeAll or obj.AutoSelect else self.scope)
        contours._thin_label(obj, obj.Thin)
        self._show()
        self.error.hide()
        from . import wemember
        try:
            wemember.refresh(obj.Document)
            if not obj.Created:
                raise RuntimeError(_why_not(obj))
        except Exception as error:
            self.error.setText(str(error))
            self.error.show()

    def _bodies_used(self):
        self.active = None

    def _remove_body(self):
        row = self.bodies.currentRow()
        if row >= 0:
            del self.scope[row]
            self._changed()

    # a click in the view: the end of a direction, else Feature Scope's Selected bodies
    def addSelection(self, doc, name, sub, point):
        obj = App.getDocument(doc).getObject(name)
        rows = self.active
        if rows is self.contours:
            return          # it takes the click itself
        if rows is None or not rows.wants():
            waiting = [self.start, self.one] + [self.two] * (self.dir2.isVisible() and self.dir2.isChecked())
            rows = next((r for r in waiting if r.wants() and not wecutends.has_reference(self.obj, r.s)), None)
        if rows is not None and rows.take(obj, sub):
            from . import safe_later as _sl; _sl.later(0, self._changed, self, "error")
            return
        if self.all.isChecked() or self.auto.isChecked():
            return
        ref = weplates.ref_of(obj, sub)
        if ref and ref not in self.scope:
            self.scope.append(ref)
            from . import safe_later as _sl; _sl.later(0, self._changed, self, "error")

    def getStandardButtons(self):
        return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel

    def _close(self):
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("wecut.py:432", _fw_err)
        self.contours.done()
        self.active = None
        Gui.Control.closeDialog()
        try:
            if Gui.ActiveDocument.getInEdit() is not None:
                Gui.ActiveDocument.resetEdit()
        except Exception as _fw_err:
            _fw_log("wecut.py:438", _fw_err)

    def accept(self):
        if not self.obj.Created:
            self.error.setText(_why_not(self.obj))
            self.error.show()
            return False
        self.obj.Document.commitTransaction()
        self._close()
        return True

    def reject(self):
        doc = self.obj.Document
        doc.abortTransaction()
        from . import wemember
        wemember.after_cancel(doc)
        self._close()
        return True


def _picked_sketch():
    for s in Gui.Selection.getSelectionEx():
        if s.Object.TypeId == "Sketcher::SketchObject" and s.Object.Shape.Wires:
            return s.Object
    return None


def start():
    doc = App.ActiveDocument
    sketch = _picked_sketch()
    if doc is None or sketch is None:
        return False
    Gui.Selection.clearSelection()
    doc.openTransaction(TITLE)
    try:
        obj = make(doc, sketch)
        obj.Thin = wecutprofile.open_only(sketch)       # as SolidWorks: a cut along open lines is a thin one
        try:
            obj.Reversed = _away(obj)
        except Exception as _fw_err:
            _fw_log("wecut.py:start", _fw_err)          # the page tells what is wrong with the sketch
        Gui.Control.showDialog(Panel(obj, True))
    except BaseException:
        try:
            doc.abortTransaction()
        except Exception:
            pass
        raise
    return True


def run():
    """Extruded Cut pressed in a weldment: True when it is handled here (featureflow)."""
    if not wants():
        return False
    from . import featureflow, sketchstart
    sketch = featureflow.editing_sketch()
    if sketch is not None:
        if not sketch.Geometry:
            return False
        doc = sketch.Document
        Gui.runCommand("Sketcher_LeaveSketch", 0)
        if featureflow.editing_sketch() is not None:
            return True
        Gui.Selection.clearSelection()
        Gui.Selection.addSelection(doc.Name, sketch.Name)
        return start()
    if _picked_sketch() is not None:
        return start()
    if Gui.Selection.getSelectionEx():
        entry = Gui.Selection.getSelectionEx()[-1]
        subs = [s for s in entry.SubElementNames if s]
        sub = subs[-1] if subs else ""
        if entry.Object.TypeId in sketchstart.PLANES and not sub or \
                (sub.startswith("Face") and sketchstart._is_flat(entry.Object, sub)):
            sketchstart._sketch_on(entry.Object, sub, feature=COMMAND)
            return True
        return False
    body = sketchstart._body()
    if body is None:
        return False
    Gui.Control.showDialog(sketchstart.PlanePicker(body, title=TITLE, icon="FEATURES_EXTRUDE_CUT",
                                                   message=sketchstart.FEATURE_MESSAGE, feature=COMMAND))
    return True


class Command:
    def GetResources(self):
        return {"Pixmap": "PartDesign_Pocket", "MenuText": "Extruded Cut",
                "ToolTip": "Cuts a solid model by extruding a sketched profile."}

    def IsActive(self):
        return wetrim._has_members() and not Gui.Control.activeDialog()

    def Activated(self):
        if not start():
            run()


def register():
    if COMMAND not in Gui.listCommands():
        Gui.addCommand(COMMAND, Command())
