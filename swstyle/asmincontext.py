# SPDX-License-Identifier: LGPL-2.1-or-later
"""Part features that take other components while a part is edited in the context of the
assembly (SolidWorks' Join, Cavity, Combine, Intersect... picked in the assembly).

FreeCAD lets a part feature link only objects of its own file, and a link to the assembly would
loop (the assembly holds this part). So a component picked for such a feature goes in through
a reference in the edited part: a SubShapeBinder of the other part, placed where the assembly
has that component now (asmextref.follow_binders, after each solve and here). The feature shows
the -> external reference mark like any other in-context reference."""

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

try:
    import FreeCADGui as Gui
except ImportError:
    Gui = None

from . import asmcore as ac


def _context():
    """(assembly, component being edited, its body) or None."""
    try:
        from . import asmtools
        ed = asmtools.editing()
    except Exception as _fw_err:
        _fw_log("asmincontext.py:39", _fw_err)
        return None
    if not ed:
        return None
    asm, comp = ed[0], ed[1]
    try:
        body = comp.getLinkedObject(True)
    except Exception as _fw_err:
        _fw_log("asmincontext.py:47", _fw_err)
        return None
    if body is None or body.TypeId != "PartDesign::Body":
        return None
    return asm, comp, body


def _component_of(asm, obj, sub=""):
    """The component of asm that obj (and the sub path under it) names, or None."""
    comps = ac.components(asm)
    if obj in comps:
        return obj
    for part in (sub or "").split(".")[:-1]:
        found = asm.Document.getObject(part)
        if found in comps:
            return found
    return None


def solid_reference(asm, body, comp):
    """A reference in body to the whole of comp's part, where the assembly has comp (kept)."""
    from . import asmextref, asmrefopts
    for o in body.Group:
        if o.TypeId == "PartDesign::SubShapeBinder" and getattr(o, "FwRefComp", "") == comp.Name \
                and getattr(o, "FwWhole", False):
            return o
    target = comp.getLinkedObject(True)
    binder = body.newObject("PartDesign::SubShapeBinder", "Binder")
    binder.Support = [(target, [""])]
    binder.Relative = False
    binder.Label = "Reference (%s)" % comp.Label
    for prop, typ in (("FwInContext", "App::PropertyBool"), ("FwRefComp", "App::PropertyString"),
                      ("FwWhole", "App::PropertyBool"), ("FwRefLabel", "App::PropertyString")):
        binder.addProperty(typ, prop, "FreeCAD", "In-context reference")
        binder.setEditorMode(prop, 2)
    binder.FwInContext, binder.FwRefComp, binder.FwWhole, binder.FwRefLabel = True, comp.Name, True, comp.Label
    asmextref._remember_context(binder, asm)
    if binder.ViewObject is not None:
        binder.ViewObject.Visibility = False
    if not asmrefopts.on(asmrefopts.ALLOW_EXTERNAL):
        binder.addProperty("App::PropertyBool", "FwNoReference", "FreeCAD", "A copy, not an external reference")
        binder.FwNoReference = True
    body.Document.recompute()
    asmextref.follow_binders(asm)
    body.Document.recompute()
    if getattr(binder, "FwNoReference", False):
        binder.BindMode = "Detached"
    return binder


def map_pick(obj, sub=""):
    """A whole-object pick made in the assembly while a part is edited there: the part's own
    reference to that component, or obj itself when nothing needs mapping."""
    ctx = _context()
    if ctx is None:
        return obj
    asm, comp, body = ctx
    other = _component_of(asm, obj, sub)
    if other is None or other is comp:
        return obj
    return solid_reference(asm, body, other)


def _front():
    """_context() while its assembly is the window in front, else None. The part's own window, or another file's, can be
    in front while the assembly still edits the part: a command works there as it does without the assembly."""
    ctx = _context() if Gui is not None else None
    if ctx is None or ctx[0].Document is ctx[2].Document or ctx[0].Document is not App.ActiveDocument:
        return None
    return ctx


def has_part(doc):
    """A tool that adds to a part can be used in doc: it has a body, or a part is edited in the assembly in front."""
    return doc is not None and (any(o.TypeId == "PartDesign::Body" for o in doc.Objects) or _front() is not None)


def begin(doc=None):
    """The file a command's new feature goes in: the edited part's while a part is edited in the assembly, else doc or
    the one in front. To be called before the command opens its Undo step: the page opens through the assembly, and
    FreeCAD closes an open step when it leaves the assembly's own edit mode for that, so that Cancel had nothing to
    take back and the feature stayed in the part."""
    doc = doc or App.ActiveDocument
    ctx = _context() if Gui is not None else None
    if ctx is None or ctx[0].Document is ctx[2].Document:
        return doc
    try:
        gdoc = Gui.getDocument(ctx[0].Document.Name)
        if gdoc.getInEdit() is not None:
            gdoc.resetEdit()
            _back.wait(ctx[0])
    except Exception as _fw_err:
        _fw_log("asmincontext.py:begin", _fw_err)
    return ctx[2].Document if doc is ctx[0].Document else doc


def at_rest():
    """No sketch and no page is in edit in the window in front. The assembly's own edit mode, which is on while its part
    is edited, does not count."""
    gui = Gui.ActiveDocument
    if gui is None:
        return False
    shown = gui.getInEdit()
    return shown is None or ("Assembly" in type(shown).__name__ and _front() is not None)


def picks():
    """What is selected; while a part is edited in the assembly in front only what lies in that part."""
    ctx = _front()
    if ctx is None:
        return Gui.Selection.getSelectionEx()
    return [s for s in Gui.Selection.getSelectionEx("*") if s.Object.Document is ctx[2].Document]


def pick(obj, sub=""):
    """Selects obj, or its element sub, in the window in front: in an edited part through its component."""
    ctx = _front()
    if ctx is None or obj.Document is not ctx[2].Document:
        Gui.Selection.addSelection(obj.Document.Name, obj.Name, sub)
    else:
        Gui.Selection.addSelection(ctx[0].Document.Name, ctx[0].Name, "%s.%s.%s" % (ctx[1].Name, obj.Name, sub))


def new_sketch(obj, sub=""):
    """A new sketch in the edited part, on its flat face sub of obj or on the plane obj, opened through the assembly.

    Not with FreeCAD's own command: that asks the assembly for a free name and then takes the part's object of that
    name for the new sketch. It moved the part's first sketch onto the face, opened that one and left the new one empty."""
    asm, comp, body = _front()
    doc = begin()
    doc.openTransaction("Sketch on Face" if sub else "Sketch on Plane")
    try:
        sketch = body.newObject("Sketcher::SketchObject", "Sketch")
        sketch.AttachmentSupport = [(obj, sub)]
        sketch.MapMode = "FlatFace"
        doc.recompute()
    except Exception:
        cancel(doc)
        raise
    doc.commitTransaction()
    open_edit(asm, comp, sketch)
    return sketch


def own_pick(doc, name, obj, sub):
    """(object, sub) of a pick for a page that works in doc, from what a selection observer is told: the names of the
    file and the object, and the sub-element. A pick in an edited part is told by the assembly, as a path through the
    component: it comes back as the part's own feature has it. None for a pick somewhere else."""
    if name == doc.Name:
        return doc.getObject(obj), sub
    ctx = _context() if Gui is not None else None
    if ctx is None or doc is not ctx[2].Document or name != ctx[0].Document.Name:
        return None
    try:
        top = ctx[0].Document.getObject(obj)
        if top is not ctx[1] and ctx[1] not in top.getSubObjectList(sub):
            return None
        found, _mapped, element = top.resolveSubElement(sub)[:3]
        return (found, element or "") if found.Document is doc else None
    except Exception as _fw_err:
        _fw_log("asmincontext.py:own_pick", _fw_err)
        return None


def own_selection(doc):
    """What is selected when a page for doc starts: Gui.Selection.getSelectionEx(doc.Name, 0), and in an edited part what
    is picked in it in the assembly's window."""
    if doc is App.ActiveDocument or _context() is None:
        return Gui.Selection.getSelectionEx(doc.Name, 0)
    return [s for s in Gui.Selection.getSelectionEx("*") if s.Object.Document is doc]


def body_frame(body):
    """Where the body's own coordinates are in the view in front: while its part is edited in an assembly, where the
    component sits there."""
    ctx = _context() if Gui is not None else None
    try:
        if (ctx is not None and body.Document is ctx[2].Document and body.Document is not ctx[0].Document
                and Gui.ActiveDocument.Document is ctx[0].Document):
            placed = ctx[0].getSubObject(ctx[1].Name + ".", retType=3)
            if placed is not None:
                return placed
    except Exception as _fw_err:
        _fw_log("asmincontext.py:body_frame", _fw_err)
    return body.getGlobalPlacement()


def placed(obj):
    """obj.getGlobalPlacement() in the view in front: in an edited part, where the component sits. For what is drawn."""
    place = obj.getGlobalPlacement()
    ctx = _front()
    if ctx is None or obj.Document is not ctx[2].Document:
        return place
    return body_frame(ctx[2]).multiply(ctx[2].getGlobalPlacement().inverse()).multiply(place)


def in_front(doc):
    """doc is the file of the window in front, or the part that is edited in the assembly in front."""
    if doc is App.ActiveDocument:
        return True
    ctx = _context() if Gui is not None else None
    return ctx is not None and doc is ctx[2].Document and ctx[0].Document is App.ActiveDocument


DATUMS = ("PartDesign::Plane", "PartDesign::Line", "PartDesign::Point", "PartDesign::CoordinateSystem")


def row_feature(node, text):
    """The feature that a tree row under the component edited in place stands for, or None.

    The tree knows only the objects of the assembly's own file, so such a row has none."""
    ctx = _context()
    if ctx is None or ctx[0].Document is not App.ActiveDocument:
        return None
    above = node.parent
    while above is not None and above.obj is not ctx[1]:
        above = above.parent
    if above is None:
        return None
    from . import fmtree
    obj = fmtree._object(ctx[2].Document, text)
    if obj is None or not (obj.isDerivedFrom("PartDesign::Feature") or obj.TypeId in DATUMS):
        return None
    return obj


def cancel(doc):
    """Cancel of a new feature: takes back the Undo step that is open in doc. While a part is edited in an assembly the
    assembly's step goes first: FreeCAD writes it down as done when the part's is taken back."""
    ctx = _context() if Gui is not None else None
    if ctx is not None and doc is ctx[2].Document and doc is not ctx[0].Document and ctx[0].Document.HasPendingTransaction:
        ctx[0].Document.abortTransaction()
    doc.abortTransaction()


def take_back(doc, name, title):
    """Cancel of the new feature name when its own Undo step, called title, was closed on the way: that step is undone
    and leaves no Redo, so that nothing of the feature is left. False when the last step is not the one that made it."""
    ctx = _context() if Gui is not None else None
    top = ctx[0].Document if ctx is not None and doc is ctx[2].Document and doc is not ctx[0].Document else None
    try:
        if doc.HasPendingTransaction or list(doc.UndoNames)[:1] != [title]:
            return False
        if top is not None and list(top.UndoNames)[:1] == [title]:
            from . import asmsteps, asmundo         # the assembly's step stands for the part's: both go

            def go(back):
                asmsteps.run(top, back, lambda: asmundo.run(top, top.undo if back else top.redo))
        else:
            def go(back):
                doc.undo() if back else doc.redo()
        go(True)
        if doc.getObject(name) is not None:
            go(False)                               # another step of the same name
            return False
        doc.openTransaction("Cancel")               # a new step takes the Redo list away, from its first change on
        for obj in doc.Objects[:1]:
            obj.addProperty("App::PropertyBool", "FwCancel", "", "", 4 | 8 | 16 | 32)       # goes with the step
        cancel(doc)
        return True
    except Exception as _fw_err:
        _fw_log("asmincontext.py:take_back", _fw_err)
        return False


class _Back:
    """The assembly is in edit again (its parts can be dragged) once the page that begin() made room for has closed."""

    def __init__(self):
        self.asm = None

    def wait(self, asm):
        from PySide import QtCore
        if self.asm is None:
            Gui.addDocumentObserver(self)
        self.asm = asm
        QtCore.QTimer.singleShot(1500, self._look)      # a command that stopped before its page

    def slotResetEdit(self, vp):
        from PySide import QtCore
        QtCore.QTimer.singleShot(0, self._look)

    slotActivateDocument = slotResetEdit        # back in the assembly from another window

    def _look(self):
        asm = self.asm
        if asm is None:
            return
        try:
            ctx = _context()
            gdoc = Gui.getDocument(asm.Document.Name)
            if ctx is not None and ctx[0] is asm:
                if asm.Document is not App.ActiveDocument:
                    return      # another window is in front: once the assembly is
                shown = gdoc.getInEdit()
                if shown is None and (ctx[2].Document.HasPendingTransaction or Gui.Control.activeDialog()):
                    # the command's page has not opened yet, or has no edit mode (Combine) that tells when it closes
                    from PySide import QtCore
                    QtCore.QTimer.singleShot(700, self._look)
                    return
                if Gui.Control.activeDialog() or (shown is not None and getattr(shown, "Object", asm) is not asm):
                    return      # its page, or the next one, is still open
                if shown is None:
                    gdoc.setEdit(asm)
        except Exception as _fw_err:
            _fw_log("asmincontext.py:back", _fw_err)
        self.asm = None
        Gui.removeDocumentObserver(self)


_back = _Back()


def open_page(obj):
    """The PropertyManager of a feature a command has just made: through the component while its part is edited in the
    assembly (the assembly's file has no such object), else in the window in front."""
    ctx = _front()
    if ctx is not None and obj.Document is ctx[2].Document:
        return open_edit(ctx[0], ctx[1], obj)
    Gui.ActiveDocument.setEdit(obj.Name)
    return True


def open_edit(asm, comp, obj):
    """The feature's PM, opened through the component while the part is edited in the assembly."""
    Gui.Selection.clearSelection()
    try:
        gdoc = Gui.getDocument(asm.Document.Name)
        gdoc.setEdit(asm, 0, "%s.%s." % (comp.Name, obj.Name))
        if Gui.Control.activeDialog() or getattr(gdoc.getInEdit(), "Object", None) is obj:
            return True
    except Exception as error:
        App.Console.PrintLog("FreeCAD: in-context edit: %s\n" % error)
    try:
        Gui.getDocument(obj.Document.Name).setEdit(obj.Name)
        return True
    except Exception as error:
        App.Console.PrintLog("FreeCAD: in-context edit: %s\n" % error)
        from . import fwtell
        fwtell.tell("Could not open the feature for editing in the assembly.", error)
        return False


def install():
    from . import simplefeature as sf
    if getattr(sf, "_fw_incontext", False):
        return
    sf._fw_incontext = True
    pre0 = sf.preselected

    def preselected(spec):
        out = pre0(spec)
        if _context() is None or Gui is None:
            return out
        first = spec.first_pick or next((f.name for f in spec.fields if f.kind == "pick"), None)
        field = next((f for f in spec.fields if f.name == first), None)
        if field is None or field.what not in sf.WHOLE:
            return out
        picks = []
        for sel in Gui.Selection.getSelectionEx("", 0):
            for sub in sel.SubElementNames or [""]:
                mapped = map_pick(sel.Object, sub)
                if mapped is not sel.Object and mapped not in picks:
                    picks.append(mapped)
        if picks:
            out = dict(out or {})
            out[first] = picks if field.many else picks[0]
        return out
    sf.preselected = preselected

    dbl0 = sf.View.doubleClicked

    def doubleClicked(self, vobj):
        ctx = _context()
        obj = vobj.Object
        if ctx is not None and obj.Document is ctx[2].Document and obj.Document is not App.ActiveDocument:
            return open_edit(ctx[0], ctx[1], obj)
        return dbl0(self, vobj)
    sf.View.doubleClicked = doubleClicked

    P = sf.Panel
    add0 = P.addSelection

    def addSelection(self, doc, name, sub, point):
        ctx = _context()
        try:
            own = self._alive()
        except Exception:
            own = None
        if ctx is None or own is None or doc == own or self.active is None or doc != ctx[0].Document.Name:
            return add0(self, doc, name, sub, point)
        field = next((f for f in self.spec.fields if f.name == self.active), None)
        if field is None or field.what not in sf.WHOLE:
            return add0(self, doc, name, sub, point)
        top = App.getDocument(doc).getObject(name)
        mapped = map_pick(top, sub)
        if mapped is top:
            return add0(self, doc, name, sub, point)

        def take(binder=mapped, field=field):
            if self._alive() is None:
                return
            Gui.Selection.clearSelection()
            current = getattr(self.obj, field.name)
            if field.many:
                items = list(current or [])
                items = [i for i in items if i != binder] if binder in items else items + [binder]
                setattr(self.obj, field.name, items)
            else:
                setattr(self.obj, field.name, None if current == binder else binder)
            try:
                self._changed()
            except Exception:
                self.obj.Document.recompute()
        from PySide import QtCore
        QtCore.QTimer.singleShot(0, take)
    P.addSelection = addSelection
