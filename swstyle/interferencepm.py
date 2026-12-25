# SPDX-License-Identifier: LGPL-2.1-or-later
"""interferencepm-050: SolidWorks' Interference Detection PropertyManager in an assembly (Tools > Evaluate).

SolidWorks (Interference Detection PropertyManager): Selected Components (the top assembly by default) and
Calculate; Excluded Components (components left out of the check, Remember excluded components); Results
(Interference1 - 12.50mm^3 with the two components under it, Ignore / Un-Ignore, Component view); Options
(Treat coincidence as interference, Show ignored interferences, Treat subassemblies as components, Include
multibody part interferences, Make interfering parts transparent, Create fasteners folder, Ignore hidden
bodies/components); Non-interfering Components (Wireframe, Hidden, Transparent, Use current). Each interfering
volume is drawn in red; a picked result shows only its own.

FreeWorks before: a small report window (evaluate.InterferenceWindow, "multibody part version") that checks the
visible top-level objects with no PropertyManager, no options and no assembly components. Clearance
Verification and Hole Alignment already had their PropertyManagers (asmevalpm); this one is built the same
way and reuses its parts (pick boxes, red marks, looks of the other components, right-click menus).

In a part the old window stays (SolidWorks has Interference Detection in assemblies only).

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/InterferencePM (bool). No restart.
Hook: evaluate.interference_detection asks open_pm() first.
"""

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
from PySide import QtCore, QtGui, QtWidgets

Qt = QtCore.Qt

PARAM = "InterferencePM"
IGNORED_PROP = "FwIgnoredInterferences"
EXCLUDED_PROP = "FwInterferenceExcluded"
NON_INTERFERING = ("Wireframe", "Hidden", "Transparent", "Use current")
TOUCH = 1e-7                # mm: closer than this counts as touching (coincident)
TINY = 1e-6                 # mm^3: a smaller common volume is no interference


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


# ============================================================================= the check (no GUI)

def _key(a, b, extra=""):
    names = sorted((a.Name, b.Name))
    return "%s|%s%s" % (names[0], names[1], extra)


def _list_prop(asm, prop):
    return list(getattr(asm, prop, []) or [])


def _set_list_prop(asm, prop, values, doc):
    if not hasattr(asm, prop):
        asm.addProperty("App::PropertyStringList", prop, "FreeCAD", doc)
        asm.setEditorMode(prop, 2)
    setattr(asm, prop, list(values))


def ignored(asm):
    return set(_list_prop(asm, IGNORED_PROP))


def set_ignored(asm, key, on=True):
    keys = ignored(asm)
    (keys.add if on else keys.discard)(key)
    _set_list_prop(asm, IGNORED_PROP, sorted(keys), "Ignored interferences")


def remembered_excluded(asm):
    names = _list_prop(asm, EXCLUDED_PROP)
    doc = asm.Document
    return [o for o in (doc.getObject(n) for n in names) if o is not None]


def remember_excluded(asm, comps):
    _set_list_prop(asm, EXCLUDED_PROP, [c.Name for c in comps], "Excluded components (Interference Detection)")


def _visible(comp):
    try:
        return bool(comp.Visibility)
    except Exception:
        return True


def _units(asm, picked, excluded, subassemblies, ignore_hidden):
    """The components checked: the picked ones (or all), less the excluded and, if asked, the hidden ones."""
    from . import asmevaluate as ae
    from . import asmcore as ac
    every = ae._comps(asm, subassemblies)
    if picked:
        chosen = []
        for c in picked:
            if c in every:
                chosen.append(c)
            elif ac.is_subassembly(c):
                chosen.extend(ae._sub_parts(c) if not subassemblies else [c])
        every = [c for c in every if c in chosen] or chosen
    out = []
    for c in every:
        if c in excluded:
            continue
        if ignore_hidden and not _visible(c):
            continue
        out.append(c)
    return out


def _solids(shape):
    try:
        return list(shape.Solids)
    except Exception:
        return []


def _meet(sa, sb, coincidence):
    """(volume, common shape, coincident) of two shapes, or None when they do not interfere."""
    try:
        if not sa.BoundBox.intersect(sb.BoundBox):
            return None
    except Exception:
        return None
    try:
        from . import commonvolume
        common = commonvolume.common(sa, sb)
        vol = common.Volume if common is not None else 0.0
    except commonvolume.NotFound as about:
        import Part
        return about.volume, Part.Shape(), False
    except Exception as _fw_err:
        _fw_log("interferencepm.py:common", _fw_err)
        return None
    if vol > TINY:
        from . import exactmass
        return exactmass.volume(common), common, False
    if not coincidence:
        return None
    try:
        if sa.distToShape(sb)[0] < TOUCH:
            import Part
            return 0.0, common or Part.Shape(), True
    except Exception as _fw_err:
        _fw_log("interferencepm.py:touch", _fw_err)
    return None


def interferences(asm, picked=(), excluded=(), coincidence=False, multibody=False, subassemblies=True,
                  ignore_hidden=False, shape_of=None, label_of=None, fastener_of=None):
    """Every interference among the components checked: dicts with a, b, volume, common, coincident,
    key, labels, fastener. multibody: also the bodies of one multibody part against each other."""
    from . import asmevaluate as ae
    shape_of = shape_of or ae._shape
    label_of = label_of or ae._label
    if fastener_of is None:
        def fastener_of(c):
            try:
                from . import asmtools
                return asmtools.is_fastener(c)
            except Exception:
                return False
    units = _units(asm, list(picked), set(excluded), subassemblies, ignore_hidden)
    shapes = {}
    for c in units:
        try:
            shapes[c] = shape_of(c)
        except Exception as _fw_err:
            _fw_log("interferencepm.py:shape", _fw_err)
    units = [c for c in units if c in shapes and not shapes[c].isNull()]
    out = []
    for i, a in enumerate(units):
        for b in units[i + 1:]:
            hit = _meet(shapes[a], shapes[b], coincidence)
            if hit is None:
                continue
            vol, common, touch = hit
            out.append({"a": a, "b": b, "volume": vol, "common": common, "coincident": touch,
                        "key": _key(a, b), "labels": (label_of(a), label_of(b)),
                        "fastener": bool(fastener_of(a) or fastener_of(b))})
    if multibody:
        for c in units:
            sols = _solids(shapes[c])
            for i in range(len(sols)):
                for j in range(i + 1, len(sols)):
                    hit = _meet(sols[i], sols[j], coincidence)
                    if hit is None:
                        continue
                    vol, common, touch = hit
                    name = label_of(c)
                    out.append({"a": c, "b": c, "volume": vol, "common": common, "coincident": touch,
                                "key": _key(c, c, "#%d-%d" % (i + 1, j + 1)),
                                "labels": ("%s (Body %d)" % (name, i + 1), "%s (Body %d)" % (name, j + 1)),
                                "fastener": bool(fastener_of(c))})
    return out


def result_text(k, f, unit="mm", ignored_keys=()):
    if f["coincident"]:
        text = "Interference%d - Coincident" % (k + 1)
    else:
        text = "Interference%d - %s%.2f%s^3" % (k + 1, "about " if f["common"].isNull() else "", f["volume"], unit)
    return text + (" (Ignored)" if f["key"] in ignored_keys else "")


# ============================================================================= the PropertyManager

def _base():
    from . import asmevalpm
    return asmevalpm


class _PickList(QtWidgets.QListWidget):
    """A selection box that becomes the one picks go to when it is clicked (SolidWorks' pink/blue box)."""
    focused = QtCore.Signal()

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self.focused.emit()

    def mousePressEvent(self, event):
        self.focused.emit()
        super().mousePressEvent(event)


def _panel_class():
    base = _base()

    class InterferencePanel(base._Picks, base._Look):
        def __init__(self, asm):
            pm = base._pm()
            self.asm = asm
            self.found = []
            self.picked = []
            self.excluded = []
            self.active_box = "selected"
            self.overlay = None
            self._look_init()
            sel, lay = pm._box("Selected Components", "Interference Detection", "ASSEMBLIES_INTERFERENCE_DETECTION")
            self.selected = self._pick_box("FW_InterferenceSelected", "selected")
            lay.addWidget(self.selected)
            self.calculate = QtWidgets.QPushButton("Calculate")
            self.calculate.setObjectName("FW_InterferenceCalculate")
            self.calculate.clicked.connect(self.compute)
            lay.addWidget(self.calculate, 0, Qt.AlignLeft)
            exc, lay = pm._box("Excluded Components")
            self.exclude_on = pm._check("Excluded Components", "InterferenceExcludeOn", False)
            self.exclude_on.setObjectName("FW_InterferenceExcludeOn")
            lay.addWidget(self.exclude_on)
            self.excluded_box = self._pick_box("FW_InterferenceExcluded", "excluded")
            lay.addWidget(self.excluded_box)
            self.remember = pm._check("Remember excluded components", "InterferenceRememberExcluded", False)
            self.remember.setObjectName("FW_InterferenceRemember")
            lay.addWidget(self.remember)
            self.exclude_on.toggled.connect(self._excluded_shown)
            res, lay = pm._box("Results")
            self.results = QtWidgets.QTreeWidget()
            self.results.setObjectName("FW_InterferenceResults")
            self.results.setHeaderHidden(True)
            self.results.setFixedHeight(pm._rows(self.results, 6))
            self.results.itemSelectionChanged.connect(self._picked)
            lay.addWidget(self.results)
            self.summary = QtWidgets.QLabel("")
            self.summary.setObjectName("FW_InterferenceSummary")
            self.summary.setWordWrap(True)
            lay.addWidget(self.summary)
            self.ignore = QtWidgets.QPushButton("Ignore")
            self.ignore.setObjectName("FW_InterferenceIgnore")
            self.ignore.setVisible(False)
            self.ignore.clicked.connect(self.toggle_ignore)
            lay.addWidget(self.ignore, 0, Qt.AlignLeft)
            self.component_view = pm._check("Component view", "InterferenceComponentView", False)
            self.component_view.setObjectName("FW_InterferenceComponentView")
            self.component_view.toggled.connect(lambda *_: self._list())
            lay.addWidget(self.component_view)
            self.save_results = None
            try:
                from . import interfreport             # Save Results (off by default)
                if interfreport.enabled():
                    self.save_results = QtWidgets.QPushButton("Save Results")
                    self.save_results.setObjectName("FW_InterferenceSaveResults")
                    self.save_results.clicked.connect(lambda *_: interfreport.save_dialog(self))
                    lay.addWidget(self.save_results, 0, Qt.AlignLeft)
            except Exception as _fw_err:
                _fw_log("interferencepm.py:saveresults", _fw_err)
            opts, lay = pm._box("Options")
            self.coincidence = pm._check("Treat coincidence as interference", "InterferenceCoincidence", False)
            self.coincidence.setObjectName("FW_InterferenceCoincidence")
            self.show_ignored = pm._check("Show ignored interferences", "InterferenceShowIgnored", False)
            self.show_ignored.setObjectName("FW_InterferenceShowIgnored")
            self.show_ignored.toggled.connect(lambda *_: self._list())
            self.subassemblies = pm._check("Treat subassemblies as components", "InterferenceSubassemblies", True)
            self.subassemblies.setObjectName("FW_InterferenceSubassemblies")
            self.multibody = pm._check("Include multibody part interferences", "InterferenceMultibody", False)
            self.multibody.setObjectName("FW_InterferenceMultibody")
            self.transparent = pm._check("Make interfering parts transparent", "InterferenceTransparent", True)
            self.transparent.setObjectName("FW_InterferenceTransparent")
            self.transparent.toggled.connect(lambda *_: self._show())
            self.fasteners = pm._check("Create fasteners folder", "InterferenceFasteners", True)
            self.fasteners.setObjectName("FW_InterferenceFasteners")
            self.fasteners.toggled.connect(lambda *_: self._list())
            self.ignore_hidden = pm._check("Ignore hidden bodies/components", "InterferenceIgnoreHidden", False)
            self.ignore_hidden.setObjectName("FW_InterferenceIgnoreHidden")
            self.thread_folder = None
            try:            # interfthreads-050: Create matching cosmetic threads folder (off by default)
                from . import interfthreads
                if interfthreads.enabled():
                    self.thread_folder = pm._check("Create matching cosmetic threads folder",
                                                   "InterferenceThreadsFolder", True)
                    self.thread_folder.setObjectName("FW_InterferenceThreadsFolder")
                    self.thread_folder.toggled.connect(lambda *_: self._list())
            except Exception as _fw_err:
                _fw_log("interferencepm.py:threads", _fw_err)
            for b in (self.coincidence, self.show_ignored, self.subassemblies, self.multibody, self.transparent,
                      self.fasteners) + ((self.thread_folder,) if self.thread_folder is not None else ()) + (
                      self.ignore_hidden,):
                lay.addWidget(base._wrapped(b) if len(b.text()) > 30 else b)
            non, lay = pm._box("Non-interfering Components")
            self.non_interfering = []
            group = QtWidgets.QButtonGroup(non)
            for name in NON_INTERFERING:
                r = QtWidgets.QRadioButton(name)
                r.setObjectName("FW_NonInterfering_%s" % name.replace(" ", ""))
                r.setChecked(name == "Use current")
                r.toggled.connect(lambda on, *_: on and self._show())
                group.addButton(r)
                lay.addWidget(r)
                self.non_interfering.append(r)
            self.form = [sel, exc, res, opts, non]
            base.selection_box_menu(self.selected, lambda: self.picked, self._items, "FW_InterferenceSelectedMenu")
            base.selection_box_menu(self.excluded_box, lambda: self.excluded, self._items,
                                    "FW_InterferenceExcludedMenu")
            base.results_menu(self, self.results, "FW_InterferenceResultsMenu",
                              lambda k: [self.found[k]["common"]] if k is not None else [])
            for s in Gui.Selection.getSelectionEx(asm.Document.Name, 0):
                for sub in (s.SubElementNames or ("",)):
                    c = self._component_of(s.ObjectName, sub)
                    if c is not None:
                        self.pick(c)
            if self.remember.isChecked():
                self.excluded = remembered_excluded(asm)
                if self.excluded:
                    self.exclude_on.setChecked(True)
            self._excluded_shown(self.exclude_on.isChecked())
            self._items()
            self._observe()

        # ------------------------------------------------------------ boxes and picks
        def _pick_box(self, name, which):
            pm = base._pm()
            w = _PickList()
            w.setObjectName(name)
            w.setStyleSheet(pm.PICK_STYLE)
            w.setFixedHeight(pm._rows(w, 3))
            w.focused.connect(lambda which=which: self._activate_box(which))
            return w

        def _activate_box(self, which):
            self.active_box = which

        def _excluded_shown(self, on):
            self.excluded_box.setVisible(bool(on))
            self.remember.setVisible(bool(on))
            if not on and self.active_box == "excluded":
                self.active_box = "selected"
            elif on:
                self.active_box = "excluded"

        def pick(self, comp):
            target = self.excluded if self.active_box == "excluded" and self.exclude_on.isChecked() else self.picked
            if comp in target:
                return
            target.append(comp)
            self._items()

        def _items(self):
            self.selected.clear()
            if not self.picked:
                self.selected.addItem(self.asm.Document.Label)      # the whole assembly, as SolidWorks starts
            for c in self.picked:
                self.selected.addItem(c.Label)
            self.excluded_box.clear()
            for c in self.excluded:
                self.excluded_box.addItem(c.Label)

        # ------------------------------------------------------------ results
        def compute(self):
            self._clear_all()
            excluded = self.excluded if self.exclude_on.isChecked() else []
            self.found = interferences(self.asm, self.picked, excluded, self.coincidence.isChecked(),
                                       self.multibody.isChecked(), self.subassemblies.isChecked(),
                                       self.ignore_hidden.isChecked())
            if getattr(self, "thread_folder", None) is not None:
                try:
                    from . import interfthreads
                    interfthreads.mark(self.found)
                except Exception as _fw_err:
                    _fw_log("interferencepm.py:mark", _fw_err)
            self._list()
            return self.found

        def _threaded(self, k):
            """In the Matching cosmetic threads folder (interfthreads-050)."""
            box = getattr(self, "thread_folder", None)
            return box is not None and box.isChecked() and self.found[k].get("threads") == "match"

        def shown_found(self):
            skip = ignored(self.asm)
            return [k for k, f in enumerate(self.found) if self.show_ignored.isChecked() or f["key"] not in skip]

        def _text(self, k):
            return result_text(k, self.found[k], "mm", ignored(self.asm))

        def _item(self, parent, text, k=None):
            item = QtWidgets.QTreeWidgetItem([text]) if parent is None else QtWidgets.QTreeWidgetItem(parent, [text])
            if k is not None:
                item.setData(0, Qt.UserRole, k)
                if self.found[k]["key"] in ignored(self.asm):
                    item.setForeground(0, QtGui.QBrush(QtGui.QColor("#8a8a8a")))
            return item

        def _list(self):
            self.results.clear()
            shown = self.shown_found()
            tops = []
            fasteners = None
            threads = None
            if any(self._threaded(k) for k in shown):
                from . import interfthreads
                threads = self._item(None, interfthreads.FOLDER)
            if self.fasteners.isChecked() and any(self.found[k]["fastener"] and not self._threaded(k) for k in shown):
                fasteners = self._item(None, "Fasteners")

            def folder(ks):
                if threads is not None and all(self._threaded(k) for k in ks):
                    return threads
                if fasteners is not None and all(self.found[k]["fastener"] or self._threaded(k) for k in ks) \
                        and not all(self._threaded(k) for k in ks):
                    return fasteners
                return None
            if self.component_view.isChecked():
                names = []
                for k in shown:
                    for n in self.found[k]["labels"]:
                        if n not in names:
                            names.append(n)
                for n in names:
                    ks = [k for k in shown if n in self.found[k]["labels"]]
                    parent = folder(ks)
                    comp = self._item(parent, n)
                    for k in ks:
                        self._item(comp, self._text(k), k)
                    if parent is None:
                        tops.append(comp)
            else:
                for k in shown:
                    f = self.found[k]
                    parent = folder([k])
                    item = self._item(parent, self._text(k), k)
                    for n in f["labels"]:
                        self._item(item, n)
                    if parent is None:
                        tops.append(item)
            for item in tops:
                self.results.addTopLevelItem(item)
            if fasteners is not None:
                self.results.addTopLevelItem(fasteners)
            if threads is not None:
                self.results.addTopLevelItem(threads)
            self.results.expandAll()
            live = [f for f in self.found if f["key"] not in ignored(self.asm)]
            self.summary.setText("No Interferences" if not live else
                                 "%d interference%s." % (len(live), "" if len(live) == 1 else "s"))
            self.ignore.setVisible(False)
            self._show()

        def picked_index(self):
            items = self.results.selectedItems()
            if not items:
                return None
            k = items[0].data(0, Qt.UserRole)
            if k is None and items[0].parent() is not None:
                k = items[0].parent().data(0, Qt.UserRole)
            return k

        def toggle_ignore(self):
            k = self.picked_index()
            if k is None:
                return
            key = self.found[k]["key"]
            set_ignored(self.asm, key, key not in ignored(self.asm))
            self._list()

        def _picked(self):
            k = self.picked_index()
            self.ignore.setVisible(k is not None)
            if k is not None:
                self.ignore.setText("Un-Ignore" if self.found[k]["key"] in ignored(self.asm) else "Ignore")
            self._show(k)

        def _clear_all(self):
            self._clear()
            if self.overlay is not None:
                self.overlay.clear()

        def _show(self, only=None):
            from . import evaluate
            from . import asmexplode as ax
            self._clear_all()
            if self.overlay is None:
                self.overlay = evaluate.Overlay()
            involved = set()
            skip = ignored(self.asm)
            for k, f in enumerate(self.found):
                if (only is not None and k != only) or (only is None and f["key"] in skip):
                    continue
                for u in (f["a"], f["b"]):
                    try:
                        involved.update(ax.movers(u))
                    except Exception:
                        involved.add(u)
                if not f["coincident"]:
                    self.overlay.add(f["common"])          # the interfering volume in red
            mode = NON_INTERFERING[[r.isChecked() for r in self.non_interfering].index(True)]
            self._style(involved, self.transparent.isChecked(), mode)

        def accept(self):
            self._clear_all()
            self._unobserve()
            if self.remember.isChecked() and self.exclude_on.isChecked():
                try:
                    remember_excluded(self.asm, self.excluded)
                except Exception as _fw_err:
                    _fw_log("interferencepm.py:remember", _fw_err)
            Gui.Control.closeDialog()
            return True

        def reject(self):
            return self.accept()

        def getStandardButtons(self):
            return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel

    return InterferencePanel


def open_pm():
    """evaluate.interference_detection asks this first: the PropertyManager in an assembly with the switch on;
    None means the old window goes on."""
    if not enabled():
        return None
    try:
        from . import asmcore as ac
        if ac.assembly_of(App.ActiveDocument) is None:
            return None
        return _base()._open(_panel_class())
    except Exception as _fw_err:
        _fw_log("interferencepm.py:open", _fw_err)
        return None
