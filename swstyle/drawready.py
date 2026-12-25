# SPDX-License-Identifier: LGPL-2.1-or-later
"""The check every drawing export needs before it reads a sheet (Save As DXF / DWG / PDF / SVG / picture, Print, the
inspection PDF, Copy to DWG, the Task Scheduler's Print Files).

A sheet shows its model as TechDraw last worked it out, on a background thread. So a file written then could lack a cut
or fillet that failed to rebuild, could show the model as it was before a change, or (written right after a rebuild)
still have the old lines, each with nothing said. require() waits for the lines, rebuilds a changed model first and
draws its views again, and refuses with what to repair when something in the model, or the view itself, did not rebuild.

A sheet that does not update by itself (Update View off, Detailing) is written as it is, as SolidWorks does, except
when its model has a failed feature."""
import FreeCAD as App

WAIT_S = 120.0           # the longest wait for the views' lines (a big assembly's take a minute)
# a property of each shape the drawing itself makes from a model: a cut or mirrored one, a saved section, an assembly
# in one of its configurations
_BETWEEN = ("AxisU", "SectionData", "HiddenComponents")
_PENDING = {}            # (drawing's name, its id) -> the views whose model was rebuilt since they were last drawn


def _key(doc):
    return doc.Name, id(doc)


def model_rebuilt(doc, names):
    """drawmaint: views names of drawing doc show a model that has just been rebuilt."""
    _PENDING.setdefault(_key(doc), set()).update(names)


def drawn(doc, names):
    """drawmaint: those views were drawn again after it, with no earlier work of theirs still running."""
    left = _PENDING.get(_key(doc))
    if left is not None:
        left.difference_update(names)
        if not left:
            _PENDING.pop(_key(doc), None)
            from . import drawmaint
            drawmaint.updated(doc)


def forget(doc):
    _PENDING.pop(_key(doc), None)


def idle():
    """True when TechDraw's workers (Qt's shared thread pool) have nothing to do."""
    from PySide import QtCore
    return QtCore.QThreadPool.globalInstance().activeThreadCount() == 0


def when_drawn(fn, tries=2400):
    """fn() from the event loop once TechDraw has worked out the views' lines (it keeps the old ones until then); the
    window stays live meanwhile. After two minutes fn runs in any case."""
    from PySide import QtCore
    from . import tdclose
    if tries <= 0 or idle() and tdclose.finish(20):     # a worker that has just ended may start the next one
        fn()
    else:
        QtCore.QTimer.singleShot(50, lambda: when_drawn(fn, tries - 1))


def settle(seconds=WAIT_S):
    """Waits until every view's lines are worked out and on their sheet. False when they are not after seconds.
    No timer runs meanwhile: one that redraws the views here would leave them half drawn when this returns."""
    from . import tdclose
    return tdclose.finish(seconds * 1000)


# --------------------------------------------------------------------------- what a sheet shows
def views_of(sheets):
    """The model views on sheets: a projection group's views, and the view a section, detail or broken view is made
    from (it can be hidden or on another sheet) with them."""
    out, todo = [], [v for page in sheets for v in list(page.Views or [])]
    while todo:
        v = todo.pop(0)
        if v is None or v in out:
            continue
        if v.isDerivedFrom("TechDraw::DrawViewCollection"):
            todo += list(getattr(v, "Views", []) or [])
        elif v.isDerivedFrom("TechDraw::DrawViewPart"):
            out.append(v)
            todo.append(getattr(v, "BaseView", None))
    return out


def models_of(v):
    """(the parts, bodies and assemblies view v shows, the drawing's own shapes between them: a broken-out cut...)."""
    from . import asmdrawing, drawpartcfg, drawviews
    models, own, todo = [], [], drawviews.source_shapes(v)
    while todo:
        o = todo.pop(0)
        if o is None or o in models or o in own:
            continue
        if o.Document is not v.Document:
            models.append(o)
        elif drawpartcfg.is_config_shape(o):            # one configuration's shape, kept without a link
            own.append(o)
            part = drawpartcfg.part_of(o)
            todo += [b for b in part.Objects if b.TypeId == "PartDesign::Body"] if part is not None else []
        elif any(hasattr(o, name) for name in _BETWEEN):
            own.append(o)
            todo.append(asmdrawing.assembly_of_model(o))
            todo += drawviews.unsplit(list(getattr(o, "Base", None) or []))
        else:
            models.append(o)
    return models, own


def _failed(models):
    """(what did not rebuild as text, "" when all is well): the text the other exports use, with the file it is in."""
    from . import saveas
    for model in models:
        try:
            saveas._require_export_references([model])
        except RuntimeError as error:
            text = str(error)
            start = "Cannot export %s. " % model.Label
            bad = next((o for o in [model] + list(getattr(model, "OutListRecursive", ()))
                        if "Invalid" in o.State and o.TypeId.startswith(("PartDesign::", "Part::", "Sketcher::"))), model)
            if text.startswith("Cannot export "):
                text = text[len(start):] if text.startswith(start) else text.split(". ", 1)[-1]
            return "In %s: %s" % (bad.Document.Label, text)
    return ""


def _held(v):
    from . import drawmaint
    page = drawmaint._page_of(v)
    return page is not None and drawmaint.held(page, v)


def require(doc, sheets):
    """The sheets as their model is now, or RuntimeError "Cannot export <sheet>. ..." with what to repair."""
    from . import drawmodeldocs, drawnothingleft, exportguard
    sheets = [p for p in sheets if p is not None]
    by_sheet = [(page, views_of([page])) for page in sheets]
    views, models = [], []
    for v in [v for _page, vs in by_sheet for v in vs]:
        if v not in views:
            views.append(v)
    if not views:
        return
    for page, vs in by_sheet:
        gone = next((v for v in vs if drawmodeldocs.lost(v)), None)
        if gone is not None:
            raise RuntimeError("Cannot export %s. The model of %s was not found%s. Put the file back or browse to it, and "
                               "open the drawing again." % (page.Label, gone.Label, ": " + gone.SWModelMissing
                                                            if getattr(gone, "SWModelMissing", "") else ""))
    follows = [v for v in views if not _held(v)]
    for v in follows:
        models += [m for m in models_of(v)[0] if m not in models]
    if not settle():
        raise RuntimeError("Cannot export %s yet. Its views are still being worked out. Try again in a moment."
                           % sheets[0].Label)
    if exportguard.fresh(models):
        model_rebuilt(doc, [v.Name for v in follows])
    late = [v for v in follows if v.Name in _PENDING.get(_key(doc), ())]
    if late:
        again = []
        for v in late:
            # the drawing's own shapes first: an assembly's parts (drawviews' model parts), a broken-out cut...
            again += [o for o in list(v.XSource or []) + list(v.Source or []) if o.Document is doc] + models_of(v)[1]
            again.append(v)
        for o in again:
            o.touch()
        doc.recompute(None, True)            # True: also with Skip Recomputes on, which stays on
        if not settle():
            raise RuntimeError("Cannot export %s yet. Its views are still being worked out. Try again in a moment."
                               % sheets[0].Label)
        drawn(doc, [o.Name for o in again])
    from . import asmdrawing
    if not asmdrawing.read_waiting(doc):        # views of another configuration of an assembly
        raise RuntimeError("Cannot export %s. Finish the command that is open first: a view shows another configuration, and "
                           "that has to be read again." % sheets[0].Label)
    settle()
    _follow(doc)
    from . import drawmaint
    waits = drawmaint.late(doc, follows)
    if any(v is not None and "Touched" in v.State for d in waits for v, _s in d.References2D):
        doc.recompute(None, True)       # its view was changed and not rebuilt since: waiting alone would never end
        settle()
        _follow(doc)
        waits = drawmaint.late(doc, follows)
    if waits:
        raise RuntimeError("Cannot export %s yet. %s still waits for its view. Rebuild the drawing and try again."
                           % (sheets[0].Label, waits[0].Label))
    for page, vs in by_sheet:
        for v in vs:
            shown, own = models_of(v)
            text = _failed(shown) or (exportguard.old_cut(shown) if v in follows else "")
            if not text and (drawnothingleft.is_empty(v) or v in follows and drawnothingleft.empty_now(v)):
                text = drawnothingleft.text(v)
            broken = next((o for o in own + [v] if "Invalid" in o.State), None)
            if not text and broken is not None:
                text = "%s did not rebuild. Repair it and rebuild." % broken.Label
            if text:
                raise RuntimeError("Cannot export %s. %s" % (page.Label, text))


def _follow(doc):
    """What the sheet's once-a-second refresh does after a change: dimensions go to their lines or show as lost, tables,
    callouts and annotations are as the views are now. Without it a file written at once had a wrong number."""
    from . import drawmaint, drawsheet
    for _again in range(2):                     # it can rebuild views, and those are followed too
        drawmaint.marks_now(doc)
        settle()
    for again in range(2):                      # once in any case: the last refresh can have come while the views were still
        if not drawsheet.refresh_now(doc, not again):   # being worked out, and nothing says that they are done since
            break
        settle()
    for _again in range(5):                     # a dimension that waited for its view is looked at again: the timer that
        if not drawmaint.late(doc):             # would do it does not run here, and FreeCAD's number can be another line's
            return
        drawmaint.marks_now(doc)
        settle()
        drawsheet.refresh_now(doc, True)


def blocked(title, doc, sheets):
    """The same for a button, before it asks for a file name: shows the reason in a box and returns True."""
    text = reason(doc, sheets)
    if not text:
        return False
    import FreeCADGui as Gui
    from PySide import QtWidgets
    QtWidgets.QMessageBox.warning(Gui.getMainWindow(), title, text)
    return True


def print_anyway(doc, sheets, parent=None):
    """Print: True when the sheets are as their model is, or the user prints them as they are shown."""
    text = reason(doc, sheets)
    if not text:
        return True
    from PySide import QtWidgets
    from . import drawmodeldocs
    text = text.replace("Cannot export ", "Check ", 1)
    shows = "its views as last saved" if any(drawmodeldocs.lost(v) for v in views_of(sheets)) else "the model without it"
    return QtWidgets.QMessageBox.warning(
        parent, "Print", text + "\n\nThe sheet shows %s. Print it as it is shown?" % shows,
        QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No, QtWidgets.QMessageBox.No) == QtWidgets.QMessageBox.Yes


def reason(doc, sheets):
    """The same as text, "" when the sheets can be written."""
    try:
        require(doc, sheets)
    except RuntimeError as error:
        return str(error)
    return ""
