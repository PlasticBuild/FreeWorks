# SPDX-License-Identifier: LGPL-2.1-or-later
"""A sketch edited in place, on a part inside an assembly, is picked as in the part's own window.

FreeCAD leaves two things out there, and so nothing in the sketch could be clicked: no dimension, no Trim, no relation.

- It draws the open sketch at the component's place but looks for what is under the pointer without that place: a line
  lights up where it would lie if the part sat at the assembly's origin. The missing place goes into the node the
  sketch is drawn in, for a pick only: nothing is drawn differently.
- What is lit or picked is told as the assembly's ("Assembly", "Component001.Sketch.Edge1"), and a question for the
  picks of a document leaves the sketch's out, whichever document it names. While such a sketch is open,
  getPreselection() names the sketch itself, getSelectionEx() and getSelection() know its picks, and removeSelection()
  takes one out. The functions are FreeCAD's own again as soon as the sketch is closed. Every document can have a sketch
  open, so each question is about the one its document, or the window in front, has.

FwSketchPlacePick (Mod/Sketcher/General), on by default.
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


import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore

from . import overpart, placeicon

PARAM = "FwSketchPlacePick"
NODE = "SWSketchPlacePick"


def enabled():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/Sketcher/General").GetBool(PARAM, True)


def _matrix(walked):
    """Where a node or a path stands in the scene. The numbers are copied: Coin's own matrix goes with the action."""
    from pivy import coin
    walk = coin.SoGetMatrixAction(coin.SbViewportRegion())
    walk.apply(walked)
    rows = [list(row) for row in walk.getMatrix().getValue()]
    return App.Matrix(*(rows[k][i] for i in range(4) for k in range(4)))         # Coin writes a matrix lying down


def _at_pick(nodes, action):
    """Before the sketch at every walk through the scene: for a pick, what is missing to the place it is drawn at."""
    from pivy import coin
    place, shown = nodes
    missing = App.Matrix()
    try:
        if action.isOfType(coin.SoRayPickAction.getClassTypeId()):
            # what FreeCAD gives it by itself for this pick, if anything, is not given twice
            missing = _matrix(action.getCurPath()).inverse() * _matrix(shown)
    except Exception as _fw_err:
        _fw_log("fwsketch/placepick.py:pick", _fw_err)
    m = missing.A
    place.matrix.setValue(*(m[4 * k + i] for i in range(4) for k in range(4)))


def _placed(gdoc, sketch):
    """Is the sketch drawn at another place than its own document gives it?"""
    return not App.Placement(gdoc.EditingTransform).isSame(sketch.getGlobalPlacement(), 1e-7)


def apply(view):
    """The missing place into the open sketch of this view."""
    from pivy import coin
    root, holder = overpart._edit_root(view.getSceneGraph())
    if root is None or any(overpart._name(n) == NODE for n in overpart._children(root)):
        return
    shown = next((n for n in overpart._children(holder) if overpart._name(n) == "EditingTransform"), None)
    if shown is None:
        return
    place = coin.SoMatrixTransform()
    place.enableNotify(False)               # set inside a walk through the scene: no new drawing for it
    before = coin.SoCallback()
    before.setCallback(_at_pick, (place, shown))
    both = coin.SoGroup()
    both.setName(NODE)
    both.addChild(before)
    both.addChild(place)
    root.pickCulling.setValue(coin.SoSeparator.OFF)         # its box in the scene is the one that is drawn
    first = root.getNumChildren() > 0 and overpart._name(root.getChild(0)) == overpart.NODE
    root.insertChild(both, 1 if first else 0)


class _Lit:
    """FreeCAD's answer for what is under the pointer, with the sketch itself in it."""

    def __init__(self, told, sketch, subs):
        self._told = told
        self.Object, self.ObjectName, self.TypeName = sketch, sketch.Name, sketch.TypeId
        self.Document, self.DocumentName = sketch.Document, sketch.Document.Name
        self.FullName = "%s#%s" % (sketch.Document.Name, sketch.Name)
        self.SubElementNames = subs

    def __getattr__(self, name):
        return getattr(self._told, name)


_open = []              # (name of the assembly's document, name of the sketch's, the sketch) for each one edited in place
_own = {}               # FreeCAD's functions meanwhile


def edited_in(sketch):
    """The window document in which sketch is open: its own, or that of the assembly its part is edited in; or None."""
    for gdoc in (Gui.getDocument(sketch.Document.Name), Gui.ActiveDocument):
        if gdoc is not None and getattr(gdoc.getInEdit(), "Object", None) == sketch:
            return gdoc
    return None


def in_front(doc):
    """Is this the document that is worked on: its window is in front, or its part is edited in the assembly that is."""
    if App.ActiveDocument == doc:
        return True
    gdoc = Gui.ActiveDocument
    sketch = getattr(gdoc.getInEdit() if gdoc is not None else None, "Object", None)
    return sketch is not None and sketch.Document == doc


def _get_preselection():
    told = _own["getPreselection"]()
    try:
        sketch = next((sketch for top, _doc, sketch in _open if told.ObjectName and told.DocumentName == top), None)
        if sketch is not None:
            obj, subs = told.Object, []
            for sub in told.SubElementNames:
                if obj.resolve(sub)[0] is not sketch:
                    return told
                subs.append(sub.split(".")[-1])
            if subs:
                return _Lit(told, sketch, tuple(subs))
    except Exception as _fw_err:
        _fw_log("fwsketch/placepick.py:lit", _fw_err)
    return told


def _top_in_front():
    """Is the window in front that of an assembly with such a sketch open?"""
    gdoc = Gui.ActiveDocument
    return gdoc is not None and any(gdoc.Document.Name == top for top, _doc, _sketch in _open)


def _picks(name, args, kw):
    """The picks in every document, which FreeCAD gives for "*" only: it finds those in the sketch neither under the
    assembly's name nor under the part's. A question with more to it than a document is passed on as it is."""
    asked = args[0] if args else ""
    if kw or len(args) > 1 or not (_top_in_front() if asked == "" else any(asked == doc for _top, doc, _sketch in _open)):
        return _own[name](*args, **kw)
    found = _own[name]("*")
    if not asked:
        return found
    return [f for f in found if (f.Object if name == "getSelectionEx" else f).Document.Name == asked]


def _get_selection_ex(*args, **kw):
    return _picks("getSelectionEx", args, kw)


def _get_selection(*args, **kw):
    return _picks("getSelection", args, kw)


def _remove_selection(*args, **kw):
    """removeSelection(sketch, sub) and removeSelection(document, sketch, sub): the pick is kept under the assembly's name."""
    done = _own["removeSelection"](*args, **kw)
    try:
        if len(args) > 1 and not kw:
            for top, doc, sketch in _open:
                if args[0] is sketch or args[0] == doc and args[1] == sketch.Name and len(args) > 2:
                    sub = args[1] if args[0] is sketch else args[2]
                    for told in _own["getSelectionEx"](top, 0):
                        for name in told.SubElementNames:
                            if told.Object.getSubObject(name, 1) is sketch and _leaf(told.Object, name) == sub.lower():
                                _own["removeSelection"](top, told.ObjectName, name)
    except Exception as _fw_err:
        _fw_log("fwsketch/placepick.py:remove", _fw_err)
    return done


def _leaf(obj, name):
    """edge5, for the long name of a pick (FreeCAD writes it small there)."""
    return obj.resolve(name)[3].split(".")[-1].lower()


_OURS = {"getPreselection": _get_preselection, "getSelectionEx": _get_selection_ex, "getSelection": _get_selection,
         "removeSelection": _remove_selection}


def _ask_for(away):
    """The questions about picks are about these sketches from here on; none: as FreeCAD has them."""
    _open[:] = away
    if away and not _own:
        for name, ours in _OURS.items():
            _own[name] = getattr(Gui.Selection, name)
            setattr(Gui.Selection, name, ours)
    elif not away and _own:
        for name, ours in _OURS.items():
            if getattr(Gui.Selection, name) is ours:
                setattr(Gui.Selection, name, _own[name])
        _own.clear()


def _edited():
    """(FreeCAD's window document, the sketch) for every sketch that is open."""
    found = []
    for name in App.listDocuments():
        gdoc = Gui.getDocument(name)
        sketch = getattr(gdoc.getInEdit(), "Object", None)
        if sketch is not None and sketch.TypeId == "Sketcher::SketchObject":
            found.append((gdoc, sketch))
    return found


def refresh():
    try:
        now = _edited() if enabled() else []
        away = [(gdoc, sketch) for gdoc, sketch in now if gdoc.Document is not sketch.Document]
        _ask_for([(gdoc.Document.Name, sketch.Document.Name, sketch) for gdoc, sketch in away])
        placeicon.refresh(away)
        for gdoc, sketch in now:
            if _placed(gdoc, sketch):
                for view in gdoc.mdiViewsOfType("Gui::View3DInventor"):
                    apply(view)
    except Exception as _fw_err:
        _fw_log("fwsketch/placepick.py:refresh", _fw_err)


class _Observer:
    def slotInEdit(self, provider):
        QtCore.QTimer.singleShot(0, refresh)       # the view takes the nodes over after this

    def slotResetEdit(self, provider):
        if _own:
            QtCore.QTimer.singleShot(0, refresh)

    def slotDeletedDocument(self, gdoc):
        if _own:
            _ask_for([])
            placeicon.refresh([])
            QtCore.QTimer.singleShot(0, refresh)


_observer = None


def start():
    """Safe to call more than once."""
    global _observer
    if _observer is None:
        _observer = _Observer()
        Gui.addDocumentObserver(_observer)
