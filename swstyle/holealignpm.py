# SPDX-License-Identifier: LGPL-2.1-or-later
"""holealignpm-050: SolidWorks' Hole Alignment PropertyManager, its Selected Components box and Ignore.

SolidWorks (Tools > Evaluate > Hole Alignment): Hole Alignment box with Selected Components (the top assembly
until components are picked; then only the holes between the picked components are checked), Hole center
deviation and Calculate; Results (Misaligned Hole1 - 0.300mm with its two holes) with Ignore / Un-Ignore on a
picked result and on its right-click menu; Options (Show ignored, Treat subassemblies as components). An
ignored result is kept with the assembly and left out of the count.

FreeWorks before (asmevalpm.HoleAlignmentPanel): the whole assembly always, no Ignore.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/HoleAlignmentPicks (bool). No restart.
Hook: asmevalpm.hole_alignment opens this panel when the switch is on.
"""

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets

Qt = QtCore.Qt

PARAM = "HoleAlignmentPicks"
IGNORED_PROP = "FwIgnoredHoleAlignments"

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
def key(row):
    """A result's key: its two holes, in a fixed order (kept with the assembly when ignored)."""
    a, fa, b, fb = row[:4]
    return "|".join(sorted(("%s:%s" % (a.Name, fa), "%s:%s" % (b.Name, fb))))


def ignored(asm):
    return set(getattr(asm, IGNORED_PROP, []) or [])


def set_ignored(asm, k, on=True):
    if not hasattr(asm, IGNORED_PROP):
        asm.addProperty("App::PropertyStringList", IGNORED_PROP, "FreeCAD", "Ignored hole alignment results")
        asm.setEditorMode(IGNORED_PROP, 2)
    keys = ignored(asm)
    (keys.add if on else keys.discard)(k)
    setattr(asm, IGNORED_PROP, sorted(keys))


def top_of(asm, unit):
    """The top-level component a unit (a component, or a part inside a subassembly) belongs to."""
    from . import asmcore as ac
    comps = ac.components(asm)
    if unit in comps:
        return unit
    for c in comps:
        try:
            if ac.is_subassembly(c) and _inside(c, unit):
                return c
        except Exception as _fw_err:
            _fw_log("holealignpm:top", _fw_err)
    return unit


def _inside(sub, unit):
    from . import asmcore as ac
    for c in ac.sub_components(sub):
        if c is unit or (ac.is_subassembly(c) and _inside(c, unit)):
            return True
    return False


def holes(asm, picked=(), deviation=1.0, subassemblies=True):
    """asmevaluate.misaligned_holes limited to the picked components: with two or more picked, holes between
    them; with one, its holes against the rest. Nothing picked = the whole assembly."""
    from . import asmevaluate as ae
    rows = ae.misaligned_holes(asm, deviation, subassemblies)
    picked = list(picked or [])
    if not picked:
        return rows
    out = []
    for r in rows:
        ta, tb = top_of(asm, r[0]), top_of(asm, r[2])
        if len(picked) > 1:
            ok = ta in picked and tb in picked
        else:
            ok = ta in picked or tb in picked
        if ok:
            out.append(r)
    return out


# ============================================================================= the PropertyManager
def panel_class():
    from . import asmevalpm as base

    class HoleAlignmentPicksPanel(base._Picks, base.HoleAlignmentPanel):
        def __init__(self, asm):
            self.picked = []
            base.HoleAlignmentPanel.__init__(self, asm)
            pm = base._pm()
            lay = self.form[0].layout()
            self.selected = self._pick_list("FW_HoleAlignmentSelected")
            lay.insertWidget(0, QtWidgets.QLabel("Selected Components:"))
            lay.insertWidget(1, self.selected)
            base.selection_box_menu(self.selected, lambda: self.picked, self._items, "FW_HoleAlignmentSelectedMenu")
            res_lay = self.form[1].layout()
            self.ignore = QtWidgets.QPushButton("Ignore")
            self.ignore.setObjectName("FW_HoleAlignmentIgnore")
            self.ignore.setVisible(False)
            self.ignore.clicked.connect(self.toggle_ignore)
            res_lay.addWidget(self.ignore, 0, Qt.AlignLeft)
            opt_lay = self.form[2].layout()
            self.show_ignored = pm._check("Show ignored", "HoleAlignShowIgnored", False)
            self.show_ignored.setObjectName("FW_HoleAlignmentShowIgnored")
            self.show_ignored.toggled.connect(lambda *_: self._list())
            opt_lay.insertWidget(0, self.show_ignored)
            try:
                self.results.customContextMenuRequested.disconnect()
            except Exception as _fw_err:
                _fw_log("holealignpm:menu", _fw_err)
            base.results_menu(self, self.results, "FW_HoleAlignmentResultsMenu", self._hole_shapes, can_ignore=True)
            for s in Gui.Selection.getSelectionEx(asm.Document.Name, 0):
                for sub in (s.SubElementNames or ("",)):
                    c = self._component_of(s.ObjectName, sub)
                    if c is not None and c not in self.picked:
                        self.picked.append(c)
            self._items()
            self._observe()

        # ------------------------------------------------------------ picks
        def pick(self, comp):
            if comp not in self.picked:
                self.picked.append(comp)
                self._items()

        def _items(self):
            self.selected.clear()
            if not self.picked:
                self.selected.addItem(self.asm.Document.Label)      # the whole assembly, as SolidWorks starts
            for c in self.picked:
                self.selected.addItem(c.Label)

        # ------------------------------------------------------------ results
        def compute(self):
            self.found = holes(self.asm, self.picked, self.deviation.value(), self.subassemblies.isChecked())
            self._list()
            return self.found

        def shown(self):
            skip = ignored(self.asm)
            return [k for k, r in enumerate(self.found) if self.show_ignored.isChecked() or key(r) not in skip]

        def _list(self):
            from . import asmevaluate as ae
            skip = ignored(self.asm)
            self.results.clear()
            for k in self.shown():
                a, fa, b, fb, d = self.found[k]
                ign = key(self.found[k]) in skip
                item = QtWidgets.QTreeWidgetItem(["Misaligned Hole%d - %.3fmm" % (k + 1, d) + (" (Ignored)" if ign else "")])
                item.setData(0, Qt.UserRole, k)
                if ign:
                    item.setForeground(0, QtGui.QBrush(QtGui.QColor("#8a8a8a")))
                for comp, face in ((a, fa), (b, fb)):
                    QtWidgets.QTreeWidgetItem(item, ["%s@%s" % (face, ae._label(comp))])
                self.results.addTopLevelItem(item)
            self.results.expandAll()
            live = [r for r in self.found if key(r) not in skip]
            self.summary.setText("No misaligned holes found" if not live else
                                 "%d misaligned hole%s." % (len(live), "" if len(live) == 1 else "s"))
            self.ignore.setVisible(False)

        def toggle_ignore(self):
            k = self.picked_index()
            if k is None:
                return
            kk = key(self.found[k])
            set_ignored(self.asm, kk, kk not in ignored(self.asm))
            self._list()

        def addSelection(self, doc, name, sub, pnt):
            if not getattr(self, "_selecting", False):      # a result's own hole faces are not picks
                base._Picks.addSelection(self, doc, name, sub, pnt)

        def _picked(self):
            self._selecting = True
            try:
                base.HoleAlignmentPanel._picked(self)
            finally:
                self._selecting = False
            k = self.picked_index()
            btn = getattr(self, "ignore", None)
            if btn is None:
                return
            btn.setVisible(k is not None)
            if k is not None:
                btn.setText("Un-Ignore" if key(self.found[k]) in ignored(self.asm) else "Ignore")

        def accept(self):
            self._unobserve()
            return base.HoleAlignmentPanel.accept(self)

    return HoleAlignmentPicksPanel
