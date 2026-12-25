# SPDX-License-Identifier: LGPL-2.1-or-later
"""Full preview and Partial preview in the Options of the Curve Driven, Sketch Driven, Table Driven and Fill Pattern
pages. Linear Pattern, Circular Pattern and Mirror have their own.

Full preview shows the result, as these pages always did. Partial preview shows the part as it was, with the copies
see-through over it and the edges of what they cut away. Which one is on is how the page looks, not part of the
pattern: nothing is saved, and Edit in the same session opens with the choice the pattern had.

Partial preview hides the pattern while its page is open. Save in that moment wrote it down as hidden, also from
Linear Pattern, Circular Pattern and Mirror, and the part opened without the copies. on_page() sees to that for all.
"""

import FreeCAD as App

from . import mirrorpm, patternpm, patterns

try:
    from PySide import QtWidgets
except ImportError:
    from PySide6 import QtWidgets

_PARTIAL = {}       # {pattern's stamp: True}, this session only
BOX = "Options"


def _log(site, err):
    App.Console.PrintLog("FreeCAD patternpreview %s: %r\n" % (site, err))


def _new_edges(shape, base):
    """The edges the pattern brought. The others are the part's own, the same objects in both shapes; a file just
    opened has none in common, there the difference of the two solids is made."""
    old = {e.hashCode() for e in base.Edges}
    edges = shape.Edges
    new = [e for e in edges if e.hashCode() not in old]
    return new if len(new) < len(edges) else base.cut(shape).Edges + shape.cut(base).Edges


def _paths(edges):
    out = []
    for e in edges:
        try:
            straight = e.Curve.TypeId == "Part::GeomLine" and len(e.Vertexes) == 2
            out.append([v.Point for v in e.Vertexes] if straight else e.discretize(Number=33))
        except Exception as err:        # an edge without a curve (the tip of a cone)
            _log("edge", err)
    return out


def _only_cuts(obj):
    if getattr(obj, "Seed", "") == "Create seed cut":
        return True
    seeds = list(getattr(obj, "Features", []) or [])
    return bool(seeds) and not getattr(obj, "Faces", None) and not getattr(obj, "Bodies", None) \
        and all(patterns._subtractive(f) for f in seeds)


class _View:
    """What Partial preview adds to one open page."""

    def __init__(self, page, form):
        self.ghost = self.drawn = None
        self.on = False             # the part as it was is on the screen now
        self.key = patterns._stamp(page.obj)
        self.partial = self.key in _PARTIAL     # the choice, also when Cancel has closed the page before close()
        full = QtWidgets.QRadioButton("Full preview", form)
        partial = QtWidgets.QRadioButton("Partial preview", form)
        full.setObjectName("SWPatternFullPreview")
        partial.setObjectName("SWPatternPartialPreview")
        full.setToolTip("Show the result")
        partial.setToolTip("Show the copies see-through over the part as it is")
        (partial if self.partial else full).setChecked(True)
        form.layout().addRow(full)
        form.layout().addRow(partial)
        partial.toggled.connect(lambda on: self.choose(page, on))

    def choose(self, page, partial):
        self.partial = partial
        refresh(page)

    def draw(self, obj, base):
        now = (obj.Shape.hashCode(), base.Shape.hashCode())
        if self.ghost is None:
            self.ghost = mirrorpm._Ghost()
        if now == self.drawn:
            return
        self.drawn = now
        body = next((p for p in obj.InList if p.TypeId == "PartDesign::Body"), None)
        frame = body.getGlobalPlacement() if body is not None else App.Placement()
        shapes = []
        if not _only_cuts(obj):
            extra = obj.Shape.cut(base.Shape)
            if not extra.isNull() and extra.Faces:
                extra.Placement = frame.multiply(extra.Placement)
                shapes.append(extra)
        self.ghost.show(shapes)
        paths = _paths(_new_edges(obj.Shape, base.Shape))
        if paths and self.ghost.root is not None:
            self.ghost.body.addChild(patternpm._guide_lines("FWPatternEdges", frame, paths, (1.0, 0.91, 0.08), 1.5))

    def clear(self):
        if self.ghost is not None:
            self.ghost.remove()
        self.ghost = self.drawn = None


def _view(page):
    view = getattr(page, "_fw_pattern_view", None)
    if view is None:
        form = next((box for box in page.form if box.windowTitle() == BOX), None)
        if form is None:
            return None
        view = page._fw_pattern_view = _View(page, form)
        form._fw_shown_always = True        # Fill Pattern with a seed cut has nothing else in Options
    return view


_page = _watch = None       # the pattern of the open page; the one watch on Save


def on_page(obj):
    """Every page with a Partial preview says which pattern it shows, and None when it closes."""
    global _page, _watch
    _page = obj
    if obj is not None and _watch is None:
        _watch = _SaveWatch()
        App.addDocumentObserver(_watch)


class _SaveWatch:
    """The file gets the finished part on the screen, the page keeps its Partial preview."""

    def __init__(self):
        self.was = []

    def slotStartSaveDocument(self, doc, _path):
        self.was = []
        try:
            if _page is None or _page.Document is not doc or _page.ViewObject.Visibility:
                return
            body = next((p for p in _page.InList if p.TypeId == "PartDesign::Body"), None)
            tip = body.Tip if body is not None else None
            if tip is None or tip.ViewObject.Visibility or tip.Shape.isNull():
                return
            self.was = [(f, f.ViewObject.Visibility) for f in body.Group if f.isDerivedFrom("PartDesign::Feature")]
            for f, _on in self.was:
                f.ViewObject.Visibility = f is tip
            from . import cleanfiles
            if doc.Name in cleanfiles._held:        # it had its turn already and wrote the pattern down as hidden
                cleanfiles._note_hidden(doc)
        except Exception as err:        # the pattern went with an Undo
            _log("save", err)

    def slotFinishSaveDocument(self, _doc, _path):
        was, self.was = self.was, []
        for f, on in sorted(was, key=lambda row: row[1]):       # the one that shows comes last: it hides the others
            try:
                f.ViewObject.Visibility = on
            except Exception as err:
                _log("saved", err)


def refresh(page):
    """After every change on the page, and when the choice changes."""
    view = _view(page)
    obj = page.obj
    base = getattr(obj, "BaseFeature", None)
    if view is None or getattr(obj, "ViewObject", None) is None:
        return
    on_page(obj)
    want = view.partial and base is not None
    if want and "Invalid" not in obj.State and not obj.Shape.isNull():
        try:
            view.draw(obj, base)
        except Exception as err:
            _log("draw", err)
            want = False
    elif want:
        view.clear()            # nothing to show yet, or the page says what is wrong: the part as it was
    if want:
        obj.ViewObject.Visibility = False
        base.ViewObject.Visibility = True
        view.on = True
    elif view.on:
        view.clear()
        base.ViewObject.Visibility = False
        obj.ViewObject.Visibility = True
        view.on = False


def close(page):
    """The page is closing: the finished part again, and the choice kept for the next Edit."""
    view = getattr(page, "_fw_pattern_view", None)
    if view is None:
        return
    view.clear()
    on_page(None)
    if view.key is not None:
        _PARTIAL.pop(view.key, None)
        if view.partial:
            _PARTIAL[view.key] = True
            if len(_PARTIAL) > 256:
                _PARTIAL.pop(next(iter(_PARTIAL)))
    if not view.on:
        return
    view.on = False
    try:
        obj, base = page.obj, page.obj.BaseFeature
        shown = bool(page._shown_after())
    except Exception:           # Cancel took the new pattern out; the page shows the part again itself
        return
    if base is not None:
        base.ViewObject.Visibility = False
    obj.ViewObject.Visibility = shown
