# SPDX-License-Identifier: LGPL-2.1-or-later
"""The checks every writer needs before it reads a shape (Save As, Print3D, the slicers, Save Bodies, MBD, Share...).

A feature that fails to rebuild keeps its earlier shape, and so does its Body: a file written then lacks the failed cut
or fillet with nothing said. saveas._require_export_references finds it.
A feature that was changed and not rebuilt yet (Skip Recomputes, Suspend automatic rebuild) keeps its earlier shape too,
and only that feature is marked, not the Body: fresh() rebuilds first, as SolidWorks offers to.
A part under an assembly's own cut that has changed: nothing at all is marked, and the assembly shows the old part
until it is rebuilt (asmfeature.waits). fresh() rebuilds that assembly too."""
import FreeCAD as App

from . import keptshapes


def _waiting(objs):
    """[object] changed since the last rebuild among objs and everything they are made of (other files too). Not what is
    below a rollback bar: that waits until the bar moves down, no rebuild reaches it, and the shape is without it."""
    from . import rollbackhold
    found, below = {}, set()
    for obj in objs:
        if getattr(obj, "Document", None) is None:
            continue
        for o in [obj] + list(getattr(obj, "OutListRecursive", ())):
            if o.TypeId == "PartDesign::Body":
                below.update((x.Document.Name, x.Name) for x in rollbackhold.below_bar(o))
            if "Touched" in o.State and "Invalid" not in o.State:       # a failed one has its own message
                found[(o.Document.Name, o.Name)] = o
    return [o for key, o in found.items() if key not in below]


def _held_up(o):
    """What failed in an object that stays marked for it, [] when nothing did: a rebuild leaves out all that uses a failed one."""
    return [x for x in o.OutListRecursive if "Invalid" in x.State]


def _out_of_date(objs):
    """What still waits after a rebuild and matters. An assembly, a link or a folder has no shape of its own: with a failed
    mate in it, it stays marked for good, and the parts it shows are looked at themselves."""
    return [o for o in _waiting(objs) if "Shape" in o.PropertiesList or not _held_up(o)]


def _files(objs):
    """The files of objs and all they use, each after the ones it uses."""
    order = []
    for obj in objs:
        doc = getattr(obj, "Document", None)
        if doc is not None and doc not in order:
            order.extend(d for d in keptshapes.files(doc) if d not in order)
    return order


def _old_cut(doc):
    """doc's assembly when a part under one of its cuts has changed and the cut is not made again yet, else None."""
    from . import asmcore, asmfeature
    asm = asmcore.assembly_of(doc)
    return asm if asm is not None and asmfeature.waits(asm) else None


_cut_waits = _old_cut       # (the sheet in front asks by this name: drawoldcut)


def fresh(objs):
    """Rebuilds the files objs come from when something in them waits for it, parts before the assembly that holds them.
    Returns the objects that waited, [] when nothing did: shapes read before are out of date. (What a failed mate holds up
    waits before and after: nothing is new then.)"""
    from . import asmcfginst
    objs = list(objs)
    waited, order, cut = _waiting(objs), _files(objs), []
    if not waited and not any(_old_cut(doc) for doc in order):
        return []
    for doc in order:
        asm = _old_cut(doc)             # looked at now: the part before it may only just have been rebuilt
        if asm is not None or any(o.Document is doc for o in _waiting(_there(objs))):
            try:
                doc.recompute(None, True)       # True: also with Skip Recomputes on, which stays on
                if asmcfginst.reapply_all(doc) and doc.RecomputesFrozen:    # a copy comes back with the configuration that
                    doc.recompute(None, True)                               # the part shows, not with the component's own
                if asm is not None:
                    from . import asmfeature, asmrebuild
                    asmrebuild.rebuilt(doc)     # the cut made again, the mates looked at: as Rebuild in its own window
                    if asmfeature.waits(asm):   # (it does nothing when the mates are not to be looked at)
                        asmfeature.follow(asm)
                    if any(o.Document is doc for o in _waiting(_there(objs))):
                        doc.recompute(None, True)       # (the mates' solve has moved a component on the new cut)
                    cut.append(asm)
            except Exception as error:
                App.Console.PrintError("FreeCAD: %s could not be rebuilt: %s\n" % (doc.Label, error))
            keptshapes.follow(doc)
    left = [(o.Document.Name, o.Name) for o in _waiting(_there(objs)) if _held_up(o)]
    return [o for o in _there(waited) if (o.Document.Name, o.Name) not in left] + cut


def _there(objs):
    """Those of objs that still exist: a part no cut reaches any more is shown itself again, and its copy is gone."""
    out = []
    for o in objs:
        try:
            out += [o] if o.Name else []
        except ReferenceError:
            pass
    return out


def old_cut(objs):
    """What to repair when a cut could not be made again on a part that has changed, "" when all is well."""
    from . import asmcore, asmfeature
    asm = next((a for a in map(asmcore.assembly_of, _files(objs)) if a is not None and asmfeature.old_cut(a)), None)
    return "" if asm is None else ("A part in %s has changed and the assembly's cuts could not be made on it again. "
                                   "Repair the cut there and rebuild." % asm.Document.Label)


AGAIN = "Cannot export %s yet. It was changed and has just been rebuilt. Start the export again to use the new shape."
_HOLDERS = ("PartDesign::Body", "App::Link", "App::Part", "Assembly::AssemblyObject")


def _size(obj):
    shape = getattr(obj, "Shape", None)
    if shape is None or shape.isNull():
        return None
    box = shape.BoundBox
    return [len(shape.Faces), len(shape.Edges)] + [round(v, 6) for v in (
        shape.Volume, shape.Area, box.XMin, box.YMin, box.ZMin, box.XMax, box.YMax, box.ZMax)]


def require(objs, rebuild=True):
    """Raises RuntimeError with what to repair when one of objs (or what it is made of) did not rebuild.
    rebuild=False: for a page that already holds shapes or picked faces. It rebuilds too, and refuses once when that
    gave objs another shape: started again, the page reads the new one."""
    from . import saveas
    objs = [o for o in objs if getattr(o, "Document", None) is not None]
    held = [] if rebuild or not (_waiting(objs) or any(_old_cut(d) for d in _files(objs))) else [_size(o) for o in objs]
    label = objs[0].Label if objs else ""
    waited = fresh(objs)
    if len(_there(objs)) < len(objs):
        raise RuntimeError(AGAIN % label)
    saveas._require_export_references(objs)
    waiting = _out_of_date(objs)
    if waiting:
        first = waiting[0]
        failed = _held_up(first)
        if failed:
            raise RuntimeError("Cannot export %s. %s in %s did not rebuild. Repair or delete it and rebuild."
                               % (objs[0].Label, failed[0].Label, failed[0].Document.Label))
        raise RuntimeError("Cannot export %s. %s in %s was changed and is not rebuilt yet. Rebuild it (Ctrl+B) and try "
                           "again." % (objs[0].Label, first.Label, first.Document.Label))
    text = old_cut(objs)
    if text:
        raise RuntimeError("Cannot export %s. %s" % (objs[0].Label, text))
    for obj, size in zip(objs, held):
        # a Body is often marked for nothing (its visibility, its name): only a feature or another size counts
        if any(o.TypeId not in _HOLDERS for o in waited) or size != _size(obj):
            raise RuntimeError(AGAIN % obj.Label)


def reason(objs, rebuild=True):
    """The same as text, "" when objs can be written (status lines)."""
    try:
        require(objs, rebuild)
    except RuntimeError as error:
        return str(error)
    return ""


def blocked(title, objs, rebuild=True):
    """The same for a button, before it asks for a file name: shows the reason in a box and returns True."""
    text = reason(objs, rebuild)
    if not text:
        return False
    import FreeCADGui as Gui
    from PySide import QtWidgets
    QtWidgets.QMessageBox.warning(Gui.getMainWindow(), title, text)
    return True
