# SPDX-License-Identifier: LGPL-2.1-or-later
"""Delete on an assembly's own features (holes, cuts, fillets and the patterns made of them): SolidWorks' Confirm Delete, as in a
part. The patterns that copy nothing else go with the feature; Delete absorbed features also deletes its sketch, which is shown
again otherwise."""
import FreeCADGui as Gui

from . import asmcore as ac, asmfeature as af, asmfpattern, confirmdelete as cd


def picks():
    """The features of the open assembly that are picked as whole objects, or None when anything else is picked too."""
    doc = Gui.ActiveDocument.Document
    asm = ac.assembly_of(doc)
    if asm is None:
        return None
    out = []
    for sel in Gui.Selection.getSelectionEx("", 0):
        for sub in sel.SubElementNames or [""]:
            if sub and sub.split(".")[-1]:
                return None             # a face, edge or vertex
            obj = ([sel.Object] + (sel.Object.getSubObjectList(sub) if sub else []))[-1]
            if obj.Document is not doc or not af.is_feature(obj) or obj not in asm.Group:
                return None
            if obj not in out:
                out.append(obj)
    return out or None


def children(feat, gone=()):
    """[(pattern, what it copies)] of the patterns that have nothing left to copy without feat and gone, theirs too."""
    out, left = [], {feat.Name} | {o.Name for o in gone}
    todo = [feat]
    for used in todo:                   # (it grows while it is walked)
        for p in used.InList:
            if asmfpattern.is_pattern(p) and p.Name not in left and used in p.Sources \
                    and all(s.Name in left for s in p.Sources):
                left.add(p.Name)
                out.append((p, used))
                todo.append(p)
    return out


def absorbed(feat, gone=()):
    """The sketches feat was made from, unless a feature that stays uses them too."""
    names = {feat.Name} | {o.Name for o in gone}
    out = []
    for prop in ("Profile", "Path"):
        for sketch, _subs in cd._refs(getattr(feat, prop, None)):
            if sketch.TypeId == cd.SKETCH and sketch not in out \
                    and all(o.Name in names for o in sketch.InList if af.is_feature(o)):
                out.append(sketch)
    return out


class ConfirmDelete(cd.ConfirmDelete):
    def __init__(self, item, many, gone=(), parent=None):
        super().__init__(item, many, parent)
        self.children, self.absorbed = children(item, gone), absorbed(item, gone)
        self.child_box.setChecked(True)         # a pattern of nothing is no feature: it always goes along
        self.child_box.setEnabled(False)
        self.child_box.setVisible(bool(self.children))
        self.advanced.setVisible(bool(self.children))
        self.absorbed_box.setVisible(bool(self.absorbed))
        self.absorbed_box.setChecked(bool(self.absorbed) and cd.params().GetBool("DeleteAbsorbed", False))
        self._equations_again()
        self.fill()

    def done_with(self, answer):
        kept = cd.params().GetBool("DeleteChildren", True)      # what was chosen for parts stays
        super().done_with(answer)
        cd.params().SetBool("DeleteChildren", kept)


def ask_and_delete(items):
    """Asks about each feature, unless Don't show again was ticked, and deletes what was said Yes to as one Undo step."""
    p = cd.params()
    gone, all_yes = [], False
    for i, item in enumerate(items):
        if item in gone:
            continue
        if p.GetBool("FeatureAsk", True) and not all_yes:
            box = ConfirmDelete(item, len(items) - i > 1, gone)
            box.exec()
            if box.answer == box.CANCEL:
                return
            if box.answer == box.NO:
                continue
            all_yes = box.answer == box.YES_ALL
        gone += [item] + [c for c, _used in children(item, gone)]
    if gone:
        remove(gone)


def remove(gone):
    doc = gone[0].Document
    sketches = []
    for obj in gone:
        sketches += [s for s in absorbed(obj, gone) if s not in sketches]
    too = cd.params().GetBool("DeleteAbsorbed", False)
    doc.openTransaction("Delete")
    try:
        if cd.params().GetBool("DeleteEquations", False):
            for o, path, _expr in cd.dangling_equations(gone):
                o.setExpression(path, None)
        for obj in gone:
            obj.ViewObject.Proxy.onDelete(obj.ViewObject, ())       # the parts are made again at the end of this step
        for sketch in sketches:
            sketch.ViewObject.Visibility = True
        cd.remove(gone + (sketches if too else []))
    finally:
        doc.commitTransaction()


def handle():
    """Delete was pressed with an assembly open. True when it was for its own features."""
    items = picks()
    if items:
        ask_and_delete(items)
    return bool(items)
