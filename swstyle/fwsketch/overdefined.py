# SPDX-License-Identifier: LGPL-2.1-or-later
"""The over-defined and dangling look on stock FreeCAD (packages 26 and 34, fix56): the geometry
of a relation or dimension to a model edge or point that is gone is drawn in SolidWorks' brown
(Dangling); the geometry of redundant or
conflicting relations is drawn over the sketch in SolidWorks' yellow ("Item Conflicts"); when the
sketch cannot be solved, the geometry of the newest clashing relation in red ("Item is Unsolvable").
FreeCAD's own colours stay underneath (stock paints the whole sketch red); the dimensions and
glyphs of those relations take the same colours in FreeCAD's own nodes (glyphs.paint). The
add-on's corner legend and the Existing Relations rows are Python already (relationspm.py).

A document observer watches the sketch in edit: every change of its geometry or relations redraws
the overlay a moment later, after FreeCAD's own solve."""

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
import Part

from PySide import QtCore

from . import geom
from . import glyphrows, glyphs
from . import inference as I
from . import placepick
from .scene import Scene
from .toolbase import ViewMath

DELAY_MS = 40


def outline(g):
    if isinstance(g, Part.LineSegment):
        return [(g.StartPoint.x, g.StartPoint.y), (g.EndPoint.x, g.EndPoint.y)]
    if isinstance(g, Part.ArcOfCircle):
        return geom.sketch_arc_points(g)
    if isinstance(g, Part.Circle):
        return geom.circle_points((g.Center.x, g.Center.y), g.Radius)
    if hasattr(g, "discretize"):
        try:
            return [(p.x, p.y) for p in g.discretize(Number=48)]
        except Exception:
            return []
    return []


def geometry_of(sketch, geo, snapshot=None):
    try:
        if geo >= 0 or geo <= -3:
            # FreeCAD copies the entire property, even for one subscript.
            # Reuse it only within this paint, never across sketch edits.
            name = "Geometry" if geo >= 0 else "ExternalGeo"
            if snapshot is None:
                snapshot = {}
            if name not in snapshot:
                snapshot[name] = getattr(sketch, name)
            return snapshot[name][geo if geo >= 0 else -geo - 1]
    except Exception as _fw_err:
        _fw_log("fwsketch/overdefined.py:63", _fw_err)
    return None


def clashing(sketch):
    """(yellow constraint indexes, red constraint indexes), 0-based: the redundant and conflicting
    relations; when the sketch cannot be solved, the newest of the conflicting or malformed ones
    is the red one (package 34)."""
    def listed(name):
        try:
            return [i - 1 for i in getattr(sketch, name)]
        except Exception:
            return []
    redundant = listed("RedundantConstraints") + listed("PartiallyRedundantConstraints")
    conflicting = listed("ConflictingConstraints")
    malformed = listed("MalformedConstraints")
    unsolved = sorted(set(conflicting + malformed))
    if not unsolved and not redundant:
        unsolved = unsolvable(sketch)
    red = [unsolved[-1]] if unsolved else []
    yellow = sorted(set(redundant + conflicting + malformed) - set(red))
    return yellow, red


def unsolvable(sketch, tries=24):
    """fix312: a sketch the solver cannot solve while FreeCAD lists no conflict (Horizontal + Vertical on one
    line: the solver fails, no list): [the newest relation without which it solves], else []. Tried on a
    scratch solver (Sketcher.Sketch), the sketch itself is never touched. SolidWorks draws it red."""
    try:
        if "Invalid" not in sketch.State:
            return []
    except Exception:
        return []
    try:
        import Sketcher
        geos = list(sketch.Geometry)
        cons = list(sketch.Constraints)
    except Exception:
        return []
    own = [i for i, c in enumerate(cons)
           if all(g == I.GEO_UNDEF or g >= -2 for g in (c.First, c.Second, c.Third))]
    if len(own) != len(cons):
        return []          # relations to model edges: the scratch solver has no external geometry

    def solves(skip):
        trial = Sketcher.Sketch()
        for g in geos:
            trial.addGeometry(g)
        for i, c in enumerate(cons):
            if i != skip:
                trial.addConstraint(c)
        return trial.solve() == 0
    try:
        for i in list(reversed(range(len(cons))))[:tries]:
            if solves(i):
                return [i]
    except Exception as _fw_err:
        _fw_log("fwsketch/overdefined.py:unsolvable", _fw_err)
    return []


def dangling(sketch):
    """Constraint indexes (0-based) of the relations and dimensions to external geometry whose
    model element is gone (SolidWorks' Dangling)."""
    try:
        from .. import relationspm
        refs = relationspm.external_references(sketch)
    except Exception:
        return []
    lost = {k for k, v in refs.items() if not v[2]}
    out = []
    from . import sysopts
    hide_suppressed = sysopts.on(sysopts.HIDE_SUPPRESSED_MISSING)
    for i, c in enumerate(sketch.Constraints):
        if hide_suppressed and not getattr(c, "IsActive", True):
            continue        # Options > Sketch: a suppressed dimension's missing geometry is no error
        # a gone element is either listed as not found, or FreeCAD dropped its reference and the
        # relation still names the external id it had
        if any(g in lost or (g <= -3 and g not in refs) for g in (c.First, c.Second, c.Third)
               if g != I.GEO_UNDEF):
            out.append(i)
    return out


def geos_of(sketch, indexes):
    out = []
    try:
        constraints = sketch.Constraints
    except Exception:
        return out
    for i in indexes:
        if not 0 <= i < len(constraints):
            continue
        c = constraints[i]
        for geo in (c.First, c.Second, c.Third):
            if geo != I.GEO_UNDEF and geo not in (I.H_AXIS, I.V_AXIS) and geo not in out:
                out.append(geo)
    return out


class Overlay(ViewMath):
    """The coloured copy over one sketch in edit."""

    def __init__(self, gdoc, sketch):
        self.setup_view(gdoc, sketch)
        self._owner = sketch.Document
        self._doc_name = self._owner.Name
        self._name = sketch.Name
        self._retired = False
        self.scene = None
        self.state = ([], [])        # the last (yellow, red) geo ids, for tests
        self.brown = []              # the last dangling geo ids
        self.clash = ([], [])        # the last (yellow, red) constraint indexes
        self._pending = False
        self.repaint = glyphs.SelectionRepaint(self.paint_nodes, self.paint_names, self.view)

    def _live(self):
        if self._retired:
            return False
        try:
            doc = App.getDocument(self._doc_name)
        except NameError:
            return False
        return doc is self._owner and doc.getObject(self._name) is self.sketch

    def paint_names(self):
        if self._live():
            glyphs.paint_named(self.view, self.sketch)
            glyphs.paint_doubled(self.view, self.sketch)

    def paint_nodes(self):
        if self._live():
            glyphs.paint(self.view, self.sketch, *self.clash)

    def schedule(self):
        if self._retired or self._pending:
            return
        self._pending = True
        QtCore.QTimer.singleShot(DELAY_MS, self.refresh)

    def refresh(self):
        self._pending = False
        if not self._live():
            return
        try:
            yellow_c, red_c = clashing(self.sketch)
        except Exception:
            return
        self.clash = (yellow_c, red_c)
        self.paint_nodes()
        self._overshow(bool(yellow_c or red_c))
        try:
            brown_c = dangling(self.sketch)
        except Exception:
            brown_c = []
        try:        # fix317: the red dots to drag onto a model edge or vertex (SolidWorks' dangling repair)
            from . import danglingdrag
            danglingdrag.start().update(self.view, self.sketch)
        except Exception as _fw_err:
            _fw_log("fwsketch/overdefined.py:dangling dots", _fw_err)
        if not yellow_c and not red_c and not brown_c:
            self.state = ([], [])
            self.brown = []
            if self.scene is not None:
                self.scene.clear()
            return
        red = geos_of(self.sketch, red_c)
        yellow = [g for g in geos_of(self.sketch, yellow_c) if g not in red]
        brown = [g for g in geos_of(self.sketch, brown_c) if g >= 0 and g not in red and g not in yellow]
        self.state = (yellow, red)
        self.brown = brown
        if self.scene is None:
            try:
                self.scene = Scene(self.view, self.matrix, self.ratio)
            except Exception:
                return
        snapshot = {}
        for name, geos in (("conflict", yellow), ("unsolvable", red), ("dangling", brown)):
            lines, points = [], []
            for geo in geos:
                g = geometry_of(self.sketch, geo, snapshot)
                if isinstance(g, Part.Point):
                    points.append((g.X, g.Y))
                elif g is not None:
                    lines.append(outline(g))
            self.scene.lines(name, [l for l in lines if l])
            self.scene.points(name, points)

    def _overshow(self, bad):
        """SW option "Show PropertyManager when the sketch becomes over defined or unsolvable" (off by default): on the change from clean
        to bad, open Display/Delete Relations on its Over Defining/Not Solved filter."""
        was = getattr(self, "_was_bad", False)
        self._was_bad = bad
        if not bad or was:
            return
        try:
            from .. import customizedlg
            if not customizedlg.option("ShowPMWhenOverDefined", False):
                return
            from .. import shell as shell_module
            from .. import relationspm
            owner = getattr(shell_module.shell(), "relations_pm", None)
            if owner is not None:
                owner.display_delete(relationspm.DD_BAD)
        except Exception as _fw_err:
            _fw_log("fwsketch/overdefined.py:show pm", _fw_err)

    def remove(self):
        # Queued singleShot callbacks survive observer removal.
        self._retired = True
        self.repaint.stop()
        glyphrows.drop()
        try:        # fix317: the sketch left edit: no dangling dots
            from . import danglingdrag
            if danglingdrag.dragger() is not None:
                danglingdrag.dragger().clear()
        except Exception as _fw_err:
            _fw_log("fwsketch/overdefined.py:dangling dots off", _fw_err)
        if self.scene is not None:
            self.scene.remove()
            self.scene = None


class Watcher:
    """Follows the sketch in edit (Gui observer) and its changes (App observer)."""

    def __init__(self):
        self.overlay = None
        self.solved_since = False       # the sketch was solved after the last change taken back
        App.addDocumentObserver(self)
        # the Gui side gets its own observer with only the edit slots: a Gui observer that has
        # slotChangedObject breaks FreeCAD's FEM mesh objects ("Cannot add static property")
        self.gui = _GuiSide(self)
        Gui.addDocumentObserver(self.gui)
        self.attach_current()

    def stop(self):
        try:
            App.removeDocumentObserver(self)
        except Exception as _fw_err:
            _fw_log("fwsketch/overdefined.py:207", _fw_err)
        try:
            Gui.removeDocumentObserver(self.gui)
        except Exception as _fw_err:
            _fw_log("fwsketch/overdefined.py:211", _fw_err)
        self.detach()

    def attach_current(self):
        gdoc = Gui.ActiveDocument
        vp = gdoc.getInEdit() if gdoc else None
        if vp is not None:
            self.slotInEdit(vp)

    def attach(self, gdoc, sketch):
        self.detach()
        try:
            self.overlay = Overlay(gdoc, sketch)
        except Exception:
            self.overlay = None
            return
        self.overlay.schedule()

    def detach(self):
        if self.overlay is not None:
            self.overlay.remove()
            self.overlay = None

    # Gui observer
    def slotInEdit(self, vp):
        try:
            obj = vp.Object
            if not obj.isDerivedFrom("Sketcher::SketchObject"):
                return
            # a part edited in its assembly: its sketch is open in the assembly's window
            gdoc = placepick.edited_in(obj) or Gui.getDocument(obj.Document.Name)
        except Exception:
            return
        self.attach(gdoc, obj)

    def slotResetEdit(self, _vp):
        self.detach()

    # App observer
    def slotChangedObject(self, obj, prop):
        o = self.overlay
        if o is not None and obj == o.sketch and prop in ("Constraints", "Geometry", "ExternalGeo"):
            o.schedule()
            if prop == "Constraints" and not getattr(self, "_settling", False):
                try:
                    stale = "Invalid" in obj.State
                except Exception:
                    stale = False
                if stale:
                    self._settling = True
                    QtCore.QTimer.singleShot(0, lambda s=obj: self._settle(s))

    def slotAbortTransaction(self, doc):
        """A refused change is taken back (a relation, Replace, a size, a dimension): the relations and the shape are as
        they were, but FreeCAD keeps what its solver said of the refused sketch, and what it drew for it, until the next
        solve. The sketch stayed yellow and Over Defined."""
        o = self.overlay
        self.solved_since = False
        if o is not None and doc is o._owner and not getattr(self, "_taken_back", False):
            self._taken_back = True
            QtCore.QTimer.singleShot(0, lambda s=o.sketch: self._after_abort(s))

    def _after_abort(self, sketch):
        self._taken_back = False
        o = self.overlay
        if o is None or o.sketch is not sketch or not o._live():
            return
        try:
            if not self.solved_since:
                sketch.solve()
        except Exception as _fw_err:
            _fw_log("fwsketch/overdefined.py:after abort", _fw_err)
        o.schedule()
        self._settle(sketch)

    def _settle(self, sketch):
        """The clash deleted (Display/Delete, the Delete key): FreeCAD only solves, and the sketch keeps
        its Invalid mark from the last rebuild until the next one, so the status bar still read
        "Invalid Solution Found". SolidWorks shows the new state at once: rebuild the sketch when the
        solve is clean again (fix154)."""
        self._settling = False
        if self.overlay is None or self.overlay.sketch is not sketch or not self.overlay._live():
            return
        try:
            if "Invalid" not in sketch.State or sketch.ConflictingConstraints or sketch.RedundantConstraints \
                    or sketch.MalformedConstraints:
                return
            sketch.recompute()
        except Exception as _fw_err:
            _fw_log("fwsketch/overdefined.py:274", _fw_err)

    def slotRecomputedObject(self, obj):
        # the sketch, or the model it references (an edge gone: Dangling at once, dimension review 11-19)
        o = self.overlay
        try:
            same_doc = obj.Document == o.sketch.Document if o is not None else False
        except Exception:
            same_doc = False
        if o is not None and (obj == o.sketch or same_doc):
            o.schedule()

    def slotDeletedDocument(self, doc):
        o = self.overlay
        if o is not None and o._owner is doc:
            # The scene may already be gone. Only detach the selection observer.
            o._retired = True
            o.repaint.stop()
            self.overlay = None


class _GuiSide:
    def __init__(self, watcher):
        self.watcher = watcher

    def slotInEdit(self, vp):
        self.watcher.slotInEdit(vp)

    def slotResetEdit(self, vp):
        self.watcher.slotResetEdit(vp)


_watcher = None


def start():
    global _watcher
    if _watcher is None:
        _watcher = Watcher()
    return _watcher


def stop():
    global _watcher
    if _watcher is not None:
        _watcher.stop()
        _watcher = None


def watcher():
    return _watcher


def solved():
    """A tool has solved the sketch after it took a change back: once is enough (0.2 s in a sketch with 475 relations)."""
    if _watcher is not None:
        _watcher.solved_since = True
