# SPDX-License-Identifier: LGPL-2.1-or-later
"""FreeCAD 26.3 still calls an assembly after its file was closed, and ends without a word. This stops that.

Every time an assembly goes into edit (leaving a sketch in an assembly is one such time), FreeCAD's view of the assembly
connects itself to the main window's workbenchActivated signal. It keeps only the newest of these connections and cuts
only that one when the file closes. An older one then calls an assembly that no longer exists as soon as the workbench
changes, often some files later, when a sketch opens.

From Python an old connection can't be cut without cutting those of FreeCAD and other add-ons too. So it stays, but its
call finds nothing to do: it returns at once, without looking at the assembly, when no dock window is named "Tasks".
Qt calls the slots in the order they were connected. So each of FreeCAD's connections gets a slot right before it, which
takes that name away, and one right after it, which gives it back. Nothing else runs between the two. The newest
connection of an assembly works as FreeCAD made it."""
import FreeCAD as App

try:
    import FreeCADGui as Gui
    from PySide import QtCore, QtWidgets
except ImportError:
    Gui = None

DOCK = "Tasks"
_pairs = []         # all the pairs of slots; the last one still waits for its connection
_newest = {}        # an assembly's view (its address) -> the pair around its newest connection
_docks = []         # the dock windows with that name
_hidden = []        # those without it at this moment
_watch = []
_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    if site not in _SEEN:
        _SEEN.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


def _count():
    """How many are connected to the signal."""
    return Gui.getMainWindow().receivers(QtCore.SIGNAL("workbenchActivated(QString)"))


class _Pair:
    """The slot before and the slot after one connection. old: FreeCAD has lost sight of that connection."""

    def __init__(self):
        self.old = False
        self.first, self.second = self.before, self.after       # the same objects for connect and disconnect
        Gui.getMainWindow().workbenchActivated.connect(self.first)
        self.count = _count()

    def before(self, *_name):
        if self.old:
            _hide()

    def after(self, *_name):
        _show()


def _hide():
    try:
        if not _docks or any(d.objectName() != DOCK for d in _docks):
            _docks[:] = Gui.getMainWindow().findChildren(QtWidgets.QDockWidget, DOCK)
    except RuntimeError:        # a dock window that is gone
        _docks[:] = Gui.getMainWindow().findChildren(QtWidgets.QDockWidget, DOCK)
    for dock in _docks:
        _hidden.append(dock)
        _name(dock, "")


def _show():
    while _hidden:
        _name(_hidden.pop(), DOCK)


def _name(dock, name):
    quiet = dock.blockSignals(True)     # nobody has to hear of it
    dock.setObjectName(name)
    dock.blockSignals(quiet)


def ready():
    """The slot before the next connection stands last in the line."""
    last = _pairs[-1] if _pairs else None
    if last is not None and last.count == _count():
        return
    if last is not None:
        Gui.getMainWindow().workbenchActivated.disconnect(last.first)
        _pairs.pop()
    _pairs.append(_Pair())


def _in_edit(view):
    """The assembly just went into edit, so FreeCAD made its connection. The count need not show it: another one can
    have gone since then, as when a file closes. So the pair is closed in any case; around nothing it does no harm."""
    if not _pairs:
        ready()
    pair, made = _pairs[-1], _count()
    Gui.getMainWindow().workbenchActivated.connect(pair.second)
    pair.old = made > pair.count + 1            # more than one in there: only one of them is the newest
    if view in _newest:
        _newest[view].old = True
    _newest[view] = pair
    _pairs.append(_Pair())


class _Watch:
    def slotInEdit(self, vp):
        try:
            if type(vp).__name__ == "ViewProviderAssembly":     # it has no Object to ask
                _in_edit(repr(vp))
            else:
                ready()
        except Exception as _fw_err:
            _fw_log("asmleftcall.py:in edit", _fw_err)

    def slotCreatedDocument(self, _doc):
        try:
            ready()
        except Exception as _fw_err:
            _fw_log("asmleftcall.py:ready", _fw_err)

    # not slotActivateDocument: an edit that brings its own file to the front says so after FreeCAD made its connection,
    # and the slot before would then move behind that connection
    slotDeletedDocument = slotResetEdit = slotCreatedDocument


def install():
    from . import fcprobe
    if Gui is None or _watch or fcprobe.cured("leftcall"):
        return
    _watch.append(_Watch())
    Gui.addDocumentObserver(_watch[0])
    ready()
