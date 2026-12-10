# SPDX-License-Identifier: LGPL-2.1-or-later
"""explstepedit-050: Explode PropertyManager > Explode Steps: drag a step to reorder it, delete a component
from a step.

SolidWorks (Explode PropertyManager, Explode Steps; Editing an Explode Step): drag a step up or down the list to
change the order the steps play in; the explode is played again in the new order and the steps keep their
numbering by position (Explode Step1, Step2, ...). Right-click a component under a step > Delete takes that
component out of the step only (the others in the step still move); a step left with no component goes away.

FreeWorks before: the list could not be dragged, and a right-click on a component acted on its whole step
(Edit Step / Delete Step), so taking one component out meant deleting the step and making it again.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/ExplodeStepReorder (bool). No restart.
Hook: asmexplode's Explode PropertyManager calls attach(panel) when the switch is on.
"""

import json

import FreeCAD as App
from PySide import QtCore, QtWidgets

Qt = QtCore.Qt
PARAM = "ExplodeStepReorder"

_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


# ============================================================================= no GUI
def move_step(asm, view, step, index):
    """Puts step at position index (0 = first) and plays the explode again in the new order. The rollback bar
    stays after the same number of steps."""
    from . import asmexplode as ax
    group = list(view.Group)
    if step not in group:
        return False
    index = max(0, min(int(index), len(group) - 1))
    if group.index(step) == index:
        return False
    was = ax.is_exploded(view)
    ax.collapse(asm, view)
    group.remove(step)
    group.insert(index, step)
    view.Group = group
    ax._relabel(view)
    if was:
        ax.explode(asm, view)
    return True


def remove_component(asm, view, step, comp):
    """Takes comp out of step (its own Auto-space distance goes with it). A step left empty is deleted.
    Returns "removed", "deleted" or None."""
    from . import asmexplode as ax
    comps = ax.step_components(asm, step)
    if comp not in comps:
        return None
    was = ax.is_exploded(view)
    ax.collapse(asm, view)
    if len(comps) == 1:
        ax.remove_step(asm, view, step)
        if was:
            ax.explode(asm, view)
        return "deleted"
    k = comps.index(comp)
    root, subs = step.References
    subs = list(subs)
    names = [s for s in subs if [n for n in s.split(".") if n][-1:] == [comp.Name]]
    if names:
        subs.remove(names[0])
    step.References = [root, subs]
    data = ax.step_data(step)
    if data and data.get("distances"):
        d = list(data["distances"])
        if k < len(d):
            d.pop(k)
        data["distances"] = d or None
        setattr(step, ax.STEP_PROP, json.dumps(data))
    if was:
        ax.explode(asm, view)
    return "removed"


# ============================================================================= the Explode Steps list
class _Drops(QtCore.QObject):
    """Drag and drop of whole steps in the Explode Steps list; the list itself is never moved by Qt (the steps are
    reordered in the document and the list filled again)."""

    def __init__(self, panel):
        QtCore.QObject.__init__(self, panel.tree)
        self.panel = panel

    def _target(self, pos):
        tree = self.panel.tree
        item = tree.itemAt(pos)
        if item is None:
            return tree.topLevelItemCount() - 1
        while item.parent() is not None:
            item = item.parent()
        k = tree.indexOfTopLevelItem(item)
        rect = tree.visualItemRect(item)
        return k + (1 if pos.y() > rect.center().y() else 0)

    def eventFilter(self, obj, event):
        t = event.type()
        if t in (QtCore.QEvent.DragEnter, QtCore.QEvent.DragMove):
            src = self.panel.tree.currentItem()
            if src is not None and src.parent() is None and self.panel._step_at(src) is not None:
                event.acceptProposedAction()
            else:
                event.ignore()
            return True
        if t == QtCore.QEvent.Drop:
            src = self.panel.tree.currentItem()
            step = self.panel._step_at(src) if src is not None and src.parent() is None else None
            if step is not None:
                pos = event.pos() if hasattr(event, "pos") else event.position().toPoint()
                drop_to(self.panel, step, self._target(pos))
            event.setDropAction(Qt.IgnoreAction)
            event.accept()
            return True
        return False


def drop_to(panel, step, row):
    """A step dropped at list row `row` (before the step now there)."""
    from . import asmexplode as ax
    group = ax.steps(panel.view)
    old = group.index(step)
    # the rows above the drop point, without the step itself and the rollback bar
    tree = panel.tree
    above = 0
    for r in range(min(row, tree.topLevelItemCount())):
        s = panel._step_at(tree.topLevelItem(r))
        if s is not None and s is not step:
            above += 1
    if above == old:
        return False
    if panel.editing_step is not None:
        panel._done()
    moved = move_step(panel.asm, panel.view, step, above)
    panel._fill()
    return moved


def _component_at(panel, item):
    if item is None or item.parent() is None:
        return None, None
    step = panel._step_at(item)
    if step is None:
        return None, None
    from . import asmexplode as ax
    k = item.parent().indexOfChild(item)
    comps = ax.step_components(panel.asm, step)
    return step, comps[k] if k < len(comps) else None


def delete_component(panel, step, comp):
    if panel.editing_step is step:
        panel._done()
    out = remove_component(panel.asm, panel.view, step, comp)
    panel._fill()
    return out


def attach(panel):
    """Turns on drag to reorder and the component right-click on the panel's Explode Steps list."""
    tree = panel.tree
    tree.setDragEnabled(True)
    tree.setAcceptDrops(True)
    tree.viewport().setAcceptDrops(True)
    tree.setDropIndicatorShown(True)
    tree.setDragDropMode(QtWidgets.QAbstractItemView.InternalMove)
    panel._fw_drops = _Drops(panel)
    tree.viewport().installEventFilter(panel._fw_drops)
    old_menu = panel._step_menu

    def menu(pos):
        step, comp = _component_at(panel, tree.itemAt(pos))
        if comp is None:
            return old_menu(pos)
        m = QtWidgets.QMenu(tree)
        m.setObjectName("FW_ExplodeComponentMenu")
        a = m.addAction("Delete", lambda: delete_component(panel, step, comp))
        a.setObjectName("FW_ExplodeComponentDelete")
        a.setToolTip("Take %s out of %s" % (comp.Label, step.Label))
        m.addSeparator()
        m.addAction("Edit Step", lambda: panel.edit_step(step))
        m.addAction("Delete Step", lambda: panel.delete_step(step))
        panel.step_menu = m
        m.popup(tree.viewport().mapToGlobal(pos))

    try:
        tree.customContextMenuRequested.disconnect()
    except Exception as _fw_err:
        _fw_log("explstepedit:menu", _fw_err)
    tree.customContextMenuRequested.connect(menu)
    panel._fw_component_menu = menu
    tree.setToolTip("Drag a step to change the order; right-click a component to take it out of its step")
