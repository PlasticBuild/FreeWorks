# SPDX-License-Identifier: LGPL-2.1-or-later
"""The boxes of the assembly's Extruded Cut page that take a pick: what it starts from, and what Direction 1 and
Direction 2 go up to.

One of them is active, and blue: it takes the next click in the graphics area or the tree. At first that is the first
empty one; a click in a box makes it the active one. After a pick the next empty one has its turn. When all are filled,
another click replaces the last one, or adds a component to Feature Scope when Auto-select is off."""
from PySide import QtCore, QtGui, QtWidgets

from . import asmcore as ac
from . import asmcutends

HINT = {"Face": "Pick a face or plane", "Vertex": "Pick a vertex", "Body": "Pick a body"}


def words(asm, ref, what):
    """How the box names what is in it."""
    if not ref:
        return ""
    if ref.startswith(asmcutends.PLANE):
        plane = asm.Document.getObject(ref[len(asmcutends.PLANE):])
        return plane.Label if plane is not None else "Missing plane"
    name = ref.partition("|")[0]
    comp = next((c for c in ac.components(asm) if c.Name == name), None)
    label = comp.Label if comp is not None else "a missing component"
    return label if what == "Body" else "%s of %s" % (what, label)


class Box(QtCore.QObject):
    def __init__(self, boxes, name, missing):
        super().__init__()
        self.boxes, self.missing = boxes, missing
        self.what, self.ref = None, ""
        self.edit = QtWidgets.QLineEdit()
        self.edit.setObjectName(name)
        self.edit.setReadOnly(True)
        self.edit.installEventFilter(self)

    def open(self):
        return self.what is not None and not self.edit.isHidden()

    def takes(self, what):
        """What the option next to it asks for now, None: nothing. Something else than that goes out of the box."""
        if what is not None and what != self.what:
            self.what = what
            self.edit.setPlaceholderText(HINT[what])
            self.put("")
        elif what is None:
            self.what = None
            self.put("")

    def put(self, ref):
        self.ref = ref
        self.edit.setText(words(self.boxes.asm, ref, self.what))

    def eventFilter(self, _obj, event):
        if event.type() in (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.FocusIn):
            self.boxes.use(self)
        return False


class Boxes:
    def __init__(self, asm, auto):
        self.asm, self.auto, self.all = asm, auto, []       # auto: the Auto-select tick box
        self.now = self.last = None
        self.free = False       # the Feature Scope list was clicked: it takes the picks

    def add(self, name, missing):
        box = Box(self, name, missing)
        self.all.append(box)
        return box

    def use(self, box):
        self.now, self.free = box, box is None
        self.show()

    def active(self):
        if self.now is not None and self.now.open():
            return self.now
        if self.free:
            return None
        empty = next((b for b in self.all if b.open() and not b.ref), None)
        if empty is not None:
            return empty
        return self.last if self.auto.isChecked() and self.last is not None and self.last.open() else None

    def take(self, obj, sub):
        """A pick goes into the active box; False: there is none."""
        box = self.active()
        if box is None:
            return False
        ref = asmcutends.item(self.asm, obj, sub, box.what)
        if ref:
            box.put(ref)
            self.now, self.last = None, box
            self.show()
        return True

    def lacking(self):
        """The message for a box that is still empty, or ""."""
        return next((b.missing for b in self.all if b.open() and not b.ref), "")

    def show(self):
        from . import asmpm
        active = self.active()
        for box in self.all:
            style = asmpm.PICK_STYLE.replace("QListWidget", "QLineEdit") if box is active else ""
            if box.edit.styleSheet() != style:
                box.edit.setStyleSheet(style)
