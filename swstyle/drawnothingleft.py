# SPDX-License-Identifier: LGPL-2.1-or-later
"""A section view whose cutting line lies beside its part, because that got shorter or was suppressed: nothing is left behind
the line. FreeCAD went on showing the piece from before, or drew what should be cut away, and said nothing; and once its cut
was empty, it never drew that view again, also when the part came back.

- Such a view is left out of the rebuild: its link to the view it is cut from is away while that view's rebuild passes on, and
  back at the end. So it keeps its lines, and follows again as soon as something is left.
- It is crosshatched on its sheet and named once in the Report view, and its sheet is not written to a file as it is.

The same mark for every view of an assembly of which all components are hidden or suppressed: FreeCAD then gives the assembly
no shape at all, and its views went on showing the last one."""
import FreeCAD as App

from . import drawcut

EPS = 1e-6
SECTION = "TechDraw::DrawViewSection"       # (a straight one; an aligned or offset one is a DrawComplexSection)
_EMPTY = {}         # (document name, view name) -> why the view has nothing to show ("" when it has): see why
BESIDE, NONE = "beside", "none"
_HELD = []          # [(section, the view it is cut from)] while a rebuild passes


def _fw_log(site, error):
    App.Console.PrintLog("FreeCAD drawnothingleft.py:%s: %s\n" % (site, error))


# --------------------------------------------------------------------------- what is behind the line
def _behind(shape, origin, normal):
    """True when part of shape lies behind the plane, on the side that the section keeps."""
    box = shape.BoundBox
    if min((box.getPoint(i) - origin).dot(normal) for i in range(8)) > -EPS:
        return False
    if max(abs(normal.x), abs(normal.y), abs(normal.z)) > 1 - 1e-9:
        return True
    turned = shape.copy(False)          # askew: the box of the shape in the plane's own directions
    turned.Placement = App.Placement(App.Vector(), App.Rotation(normal, App.Vector(0, 0, 1))).multiply(
        App.Placement(-origin, App.Rotation())).multiply(shape.Placement)
    return turned.optimalBoundingBox(False, False).ZMin < -EPS


def _shapes(base):
    """The shapes that FreeCAD draws base from: of an assembly without what is hidden or suppressed."""
    from . import drawviews as DV
    for o in list(base.XSource) + list(base.Source):
        if not hasattr(o, "Shape"):
            for c in DV.components([o]):
                yield c["shape"]
        elif not o.Shape.isNull():
            yield DV.placed_shape(o)


def beside(s, base):
    """True when section s of view base would be empty: all that base shows lies in front of the cutting line."""
    normal, some = App.Vector(s.SectionNormal).normalize(), False
    for shape in _shapes(base):
        some = True
        if _behind(shape, s.SectionOrigin, normal):
            return False
    return some


def _shows_none(model):
    """True for an assembly (or an instance of one, or the model of a view's own configuration) with every component hidden
    or suppressed."""
    from . import asmcomp, asmcore, asmdrawing, drawviews as DV
    if DV.is_drawing_shape(model):          # broken out, mirrored, removed or half section: what it is made from
        return bool(model.Base) and all(b is not None and _shows_none(b) for b in model.Base)
    if asmdrawing.is_model(model):
        return asmdrawing.assembly_of_model(model) is not None and model.Shape.isNull() and not model.Components
    if model.TypeId == "Assembly::AssemblyLink":        # a subassembly: its parts are hidden one by one when it is flexible
        kids = asmcore.sub_items(model)
        if kids and not any(c.Visibility and not asmcomp.is_suppressed(c) and not _shows_none(c) for c in kids):
            return True
    asm = model.LinkedObject if model.TypeId in ("App::Link", "Assembly::AssemblyLink") else model
    if asm is None or asm.TypeId != "Assembly::AssemblyObject" or asm.Document.Restoring:
        return False
    if any(c.Visibility and not asmcomp.is_suppressed(c) and not _shows_none(c) for c in asmcore.components(asm)):
        return False
    return not hasattr(asm, "Shape") or asm.Shape.isNull() or not asm.Shape.childShapes()


def why(v):
    """Why view v has nothing to show: BESIDE (its part lies beside the cutting line), NONE (no component is shown), or ""."""
    from . import drawviews as DV
    top = v
    while getattr(top, "BaseView", None) is not None:
        top = top.BaseView
    models = DV.source_shapes(top)
    models = getattr(models, "raw", None) or models         # (a view's own configuration, not the assembly it is made from)
    if models and all(_shows_none(m) for m in models):
        return NONE
    return BESIDE if v.TypeId == SECTION and v.BaseView is not None and beside(v, v.BaseView) else ""


# --------------------------------------------------------------------------- not rebuilt while it is so
def _hold(s, base):
    from PySide import QtCore
    from .cleanopen import unchanged
    _HELD.append((s, base))             # (first: what goes wrong below must not keep the link away)
    with unchanged(s.Document):
        s.BaseView = None
        s.purgeTouched()
    QtCore.QTimer.singleShot(0, _give_back)         # (a file that is being opened tells no end of its rebuild)


def _give_back():
    from .cleanopen import unchanged
    while _HELD:
        s, base = _HELD.pop()
        try:
            with unchanged(s.Document):
                s.BaseView = base
                s.purgeTouched()
        except Exception as error:                  # its document was closed
            _fw_log("give back", error)


def redraw(v):
    """v.recompute(), for a view that is drawn again by itself. Not for a section with nothing left: FreeCAD tells nobody
    before it, and after an empty cut it never draws that view again. It is drawn when something is behind its line."""
    if v.TypeId == SECTION and v.BaseView is not None and beside(v, v.BaseView):
        v.purgeTouched()
    else:
        v.recompute()


class _Observer:
    def slotBeforeRecomputeDocument(self, doc):
        """A section that is rebuilt without the view it is cut from: its line was moved."""
        for s in doc.findObjects(SECTION):
            try:
                base = s.BaseView
                if s.TypeId == SECTION and "Touched" in s.State and base is not None and beside(s, base) and \
                        not any("Touched" in o.State for o in [base] + base.OutListRecursive):
                    _hold(s, base)
            except Exception as error:
                _fw_log("before", error)

    def slotRecomputedObject(self, obj):
        if not obj.isDerivedFrom("TechDraw::DrawViewPart"):
            return
        if not (obj.Document.Recomputing or obj.Document.Restoring):
            return      # this view alone (its own recompute()): no section is cut after it, and no end is told
        for s in set(obj.InList):
            try:
                if s.TypeId == SECTION and s.BaseView is obj and beside(s, obj):
                    _hold(s, obj)
            except Exception as error:
                _fw_log("hold", error)

    def slotRecomputedDocument(self, _doc):
        if _HELD:
            _give_back()

    def slotActivateDocument(self, doc):
        if _HELD and not doc.Restoring:
            _give_back()        # opened (the last word FreeCAD has about it): who asks or saves next finds the link


_OBSERVER = []


def install():
    if not _OBSERVER:
        _OBSERVER.append(_Observer())
        App.addDocumentObserver(_OBSERVER[0])


# --------------------------------------------------------------------------- shown and told
def _look(s):
    key = (s.Document.Name, s.Name)
    was, now = _EMPTY.get(key), why(s)
    _EMPTY[key] = now
    if now and not was:
        App.Console.PrintWarning("FreeCAD: %s\n" % text(s))
    return []


def text(s):
    if why(s) == NONE:
        return "Every component in %s is hidden or suppressed: there is nothing to show. Show a component, or delete the view." \
            % s.Label
    return "Nothing is left behind the cutting line of %s: it lies beside the part now. Move the line, or delete the view." \
        % s.Label


def jobs(s):
    """drawcut's list for section s: looked at again when its part, its line or the answer changed (the view's own copies
    of an assembly's components are behind the assembly for a moment)."""
    from . import drawviews as DV
    if s.TypeId != SECTION or s.BaseView is None:
        return [("nothing shown", [], why(s) or "-", lambda: _look(s))] if bool(why(s)) != is_empty(s) else []
    return [("nothing left", [], drawcut.signature(DV.source_shapes(s.BaseView), App.Vector(s.SectionNormal),
                                                   App.Vector(s.SectionOrigin), why(s)), lambda: _look(s))]


def empty_now(v):
    """The same, looked at now and not at the sheet's last look: for an export right after a part was taken out."""
    return bool(why(v))


def is_empty(v):
    return bool(_EMPTY.get((v.Document.Name, v.Name)))


def box(v):
    """Where the crosshatch goes."""
    from . import drawings as D, drawviews as DV
    if v.getVisibleEdges():
        return DV.view_box(v)
    x, y = D.view_position(v)
    return x - 10, y - 10, x + 10, y + 10
