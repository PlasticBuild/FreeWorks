# SPDX-License-Identifier: LGPL-2.1-or-later
"""The tree sees every new feature, also one made right after another was deleted.

FreeCAD's tree updates itself 100 ms after a change, and compares what a body holds with what it held before, by the objects'
addresses. A feature made right after another one was deleted often gets the deleted one's address. Then the tree finds nothing new:
the feature has no row, and never gets one, because the tree goes on believing that it has it. If a link in the document shows the
body (a component of an opened .SLDASM does), the part isn't drawn either: the tree switches a feature off that only links hold. An
import does this whenever it tries a feature in several ways and keeps the last.

So when something was deleted, the tree catches up before the next object is in its place.
"""
import FreeCAD as App
import FreeCADGui as Gui

_observer = None

_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def catch_up():
    """Do what the tree has waiting, now. FreeCAD does so before it reads the tree's selection, as this command does to see if it
    can be used; nothing waiting costs nothing."""
    try:
        command = Gui.Command.get("Std_LinkReplace")
        if command is not None:
            command.isActive()
    except Exception as err:
        _fw_log("treecatchup.py:catch_up", err)


class _Observer:
    """A new object is announced here before it is in a body or in the tree."""
    deleted = False

    def slotDeletedObject(self, _obj):
        self.deleted = True

    def slotCreatedObject(self, obj):
        if self.deleted and not obj.Document.Transacting:   # Undo and Redo: the object has no view yet, FreeCAD would crash
            self.deleted = False
            catch_up()


def install():
    global _observer
    if _observer is None:
        _observer = _Observer()
        App.addDocumentObserver(_observer)
