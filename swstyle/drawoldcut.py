# SPDX-License-Identifier: LGPL-2.1-or-later
"""A drawing in front follows a part that is cut in its assembly.

A hole, cut or fillet made in the assembly itself is made on a copy of the part's shape, at the assembly's rebuild. When
the part changes in its own window FreeCAD marks nothing in the assembly, so its drawing kept the old size until
somebody pressed Rebuild, without a word. SolidWorks brings a drawing's models up to date when the drawing comes to
the front. The sheet's once-a-second look does it here: those assemblies only, and never while a page is open, a step
is not finished or the mouse is held down."""
import FreeCAD as App

_SEEN = {}          # drawing document -> the number of edits seen when it was last looked at
_VAIN = {}          # assembly document -> its parts as they were when a cut could not be made on them


def _busy(docs):
    from . import asmrebuild, safetimer, saveas
    return (asmrebuild._busy_page() or safetimer.rebuilding()
            or any(d.HasPendingTransaction or d.Recomputing or saveas.writing(d) for d in docs))


def follow(page, edits):
    """The sheet in front: rebuilds the assemblies whose cuts were made on an earlier shape of a part, each after the
    ones inside it. edits: a number that changes with every edit. True when something was rebuilt."""
    doc = page.Document
    if App.ActiveDocument is not doc or _SEEN.get(doc.Name) == edits or not page.KeepUpdated:
        return False
    from . import asmfeature, asmrebuild, exportguard, keptshapes, rebuildsave, whatswrong
    docs = [d for d in keptshapes.files(doc) if d is not doc]
    if _busy(docs + [doc]):
        return False                    # at the next look
    _SEEN[doc.Name] = edits
    done = False
    for model in docs:
        if model.RecomputesFrozen:
            continue
        asm = exportguard._cut_waits(model)
        if asm is not None and _VAIN.get(model.Name) == asmfeature._stamp(asm):
            asm = None                  # tried in vain on these very parts: not again every second (an export refuses)
        if asm is None and not (done and rebuildsave.needs_rebuild(model)):
            continue
        model.recompute(None, True)
        asmrebuild.rebuilt(model)
        if asm is not None and asmfeature.waits(asm):
            asmfeature.follow(asm)      # (it does nothing when the mates are not to be looked at)
        whatswrong.after_rebuild(model)
        done = True
        asm = exportguard._cut_waits(model)
        _VAIN[model.Name] = None if asm is None else asmfeature._stamp(asm)
    return done
