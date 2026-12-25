# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' rebuild-before-save question. Saving a document whose features need a rebuild asks:
"Rebuild and save the document (recommended)", "Save the document without rebuilding" or Cancel,
with "Don't show again" (the choice is then kept in Mod/FreeWorks RebuildOnSave: 1 rebuild, 2 not)."""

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
from PySide import QtCore, QtWidgets

PARAM = "User parameter:BaseApp/Preferences/Mod/FreeWorks"
QUESTION = "Would you like to rebuild the document before saving?"
REBUILD = "Rebuild and save the document (recommended)"
NO_REBUILD = "Save the document without rebuilding"
NO_REBUILD_SUB = "The document will not be up to date until the next time it is rebuilt."
FOOTER = ("When features are edited or externally-referenced documents change, those changes are not "
          "reflected in the model until it is rebuilt.")


def _colours():
    """(question, footer text, footer line): SW's dark blue and greys on Light, light ones on Dark and AMOLED (DLG-1b)."""
    try:
        from . import style
        if style.dark():
            return "#a8c7fa", "#bbbbbb", "#5a5a5a"
    except Exception as _fw_err:
        _fw_log("rebuildsave.py:colours", _fw_err)
    return "#1f4e9c", "#555555", "#cccccc"


def needs_rebuild(doc):
    for o in doc.Objects:
        try:
            if "Touched" in o.State or "Invalid" in o.State or o.mustExecute():
                return True
        except Exception as _fw_err:
            _fw_log("rebuildsave.py:36", _fw_err)
    return False


def _marked(doc):
    return [o for o in doc.Objects if "Touched" in o.State]


def _due(doc):
    """The names of the marked features that a rebuild would work out anew."""
    names = {o.Name for o in _marked(doc)}
    return names - (_LEFT.get(doc.Name, set()) - _DUE.get(doc.Name, set()))


def worth_asking(doc):
    """Is there anything that a rebuild would work out anew? A feature that failed stays marked, and so does all that uses
    it, however often it is rebuilt: ask_errors() warns about those, and the question here would come at every save."""
    if _due(doc):
        return True
    # a component or a view that waits for a part with an error: does the part have something new?
    parts = {u.Document.Name: u.Document for o in _marked(doc) for u in o.OutListRecursive if u.Document != doc}
    return any(name in _LEFT and _due(part) for name, part in parts.items())


_LEFT = {}          # document -> names of the objects that were still marked after its last rebuild
_DUE = {}           # document -> names of the objects that got something new and were not worked out since
_RUNS = {}          # document -> what FreeCAD has begun to work out in its rebuild that is running: {(document, object)}
OWN = ("Label", "Label2", "Visibility", "_GroupTouched", "SuppressedShape")     # nothing in these to work out


def settled(doc):
    """All of doc was rebuilt just now: what is still marked waits for a fault to be cured."""
    _DUE[doc.Name] = set()
    _LEFT[doc.Name] = {o.Name for o in _marked(doc)}


def _rebuild(doc):
    """As Ctrl+B does it: in an assembly its own holes and cuts too. A part moved into a hole's way was saved uncut."""
    doc.recompute()
    try:
        from . import asmrebuild
        asmrebuild.rebuilt(doc)
    except Exception as _fw_err:
        _fw_log("rebuildsave.py:assembly", _fw_err)


def rebuild(doc):
    """Rebuild, before a save. The features after a failed one are worked out at once: FreeCAD's own rebuild stops there, and
    rebuildretry goes on only when the program is idle, which is after the file is written."""
    _rebuild(doc)
    from . import rebuildretry
    rebuildretry.carry_on(doc)
    settled(doc)


class _Watch:
    """Keeps _LEFT and _DUE."""
    def slotDeletedDocument(self, doc):
        for table in (_LEFT, _DUE, _RUNS):
            table.pop(doc.Name, None)

    def slotBeforeRecomputeDocument(self, doc):
        _RUNS[doc.Name] = set()
        _DUE.setdefault(doc.Name, set()).update(_due(doc))

    def slotRecomputedDocument(self, doc):
        here = {used.Name for used in doc.getDependentDocuments()}      # (doc itself, and the files of its parts)
        for file, name in _RUNS.pop(doc.Name, ()):      # (a rebuild of an assembly works out what waits in its parts, too)
            o = App.getDocument(file).getObject(name)
            if o is None:
                continue
            tried = [o] + (o.InListRecursive if "Invalid" in o.State else [])   # it failed: what uses it was left out
            for t in tried:
                if t.Document.Name in here:
                    _DUE.get(t.Document.Name, set()).discard(t.Name)
        due, marked = _DUE.setdefault(doc.Name, set()), {o.Name for o in _marked(doc)}
        due &= marked               # (doc alone was perhaps not all rebuilt: only what waits for nothing but a fault is left)
        _LEFT[doc.Name] = marked - due

    def slotRecomputedObject(self, obj):
        due = _DUE.get(obj.Document.Name)
        if due is None:
            return
        if _carried_on(obj.Document):
            if "Touched" in obj.State and obj.Name not in due:
                _LEFT.setdefault(obj.Document.Name, set()).add(obj.Name)
            return
        due.discard(obj.Name)
        due.update(user.Name for user in obj.InList if user.Document == obj.Document)

    def slotChangedObject(self, obj, prop):
        doc = obj.Document
        due = _DUE.get(doc.Name) if doc is not None else None
        if due is None or prop in OWN:
            return
        if _RUNS and "Recompute" in obj.State:
            for run in _RUNS.values():
                run.add((doc.Name, obj.Name))
        elif obj.Name not in due and doc.Name not in _RUNS and not _carried_on(doc) and \
                not {"Output", "NoRecompute"}.intersection(obj.getTypeOfProperty(prop)):
            due.add(obj.Name)

    def slotCreatedObject(self, obj):
        if obj.Document.Name in _DUE:
            _DUE[obj.Document.Name].add(obj.Name)

    def slotDeletedObject(self, obj):
        if obj.Document.Name in _DUE:
            _DUE[obj.Document.Name].update(user.Name for user in obj.InList)


def _carried_on(doc):
    """rebuildretry works out what comes after a failed feature: nothing new for the features themselves."""
    from . import rebuildretry
    return doc.Name in rebuildretry._busy


_WATCH = []


def install():
    if not _WATCH:
        _WATCH.append(_Watch())
        App.addDocumentObserver(_WATCH[0])


ERRORS_PAGE, ERRORS_TEXT = "Messages/Errors/Warnings", "Warn me when saving documents with rebuild errors"
ERRORS_HOOK = []        # checks: callables(doc, bad) -> True (save) / False (cancel) / None (show the box)


def failed(doc):
    """The features whose last rebuild failed."""
    return [o for o in doc.Objects if "Invalid" in (o.State or []) or "Error" in (o.State or [])]


def ask_errors(doc):
    """Warn before saving a document with rebuild errors (Options > Messages/Errors/Warnings >
    Warn me when saving documents with rebuild errors). True to save, False to cancel. msgbox-1119"""
    try:
        from . import optionspages
        on = optionspages.stored(ERRORS_PAGE, ERRORS_TEXT, True)
    except Exception:
        optionspages, on = None, True
    bad = failed(doc)
    if not on or not bad:
        return True
    for hook in ERRORS_HOOK:
        answer = hook(doc, bad)
        if answer is not None:
            return bool(answer)
    box = QtWidgets.QDialog(Gui.getMainWindow())
    box.setWindowTitle("FreeCAD")
    box.setObjectName("FW_RebuildErrorsSave")
    lay = QtWidgets.QVBoxLayout(box)
    top = QtWidgets.QHBoxLayout()
    icon = QtWidgets.QLabel()
    from . import msgicons
    icon.setPixmap(msgicons.pixmap("warning", 32))
    icon.setAlignment(QtCore.Qt.AlignTop)
    top.addWidget(icon)
    names = ", ".join(o.Label for o in bad[:6]) + (" and %d more" % (len(bad) - 6) if len(bad) > 6 else "")
    text = QtWidgets.QLabel("<b>This document has rebuild errors.</b><br>Not rebuilt: %s.<br><br>"
                            "Save it with the errors?" % names)
    text.setObjectName("FW_RebuildErrorsText")
    text.setWordWrap(True)
    top.addWidget(text, 1)
    lay.addLayout(top)
    row = QtWidgets.QHBoxLayout()
    again = QtWidgets.QCheckBox("Don't show again")
    again.setObjectName("FW_RebuildErrorsDontShow")
    row.addWidget(again)
    row.addStretch(1)
    what = QtWidgets.QPushButton("What's Wrong")
    what.setObjectName("FW_RebuildErrorsWhatsWrong")
    save = QtWidgets.QPushButton("Save")
    save.setObjectName("FW_RebuildErrorsSaveButton")
    save.setDefault(True)
    cancel = QtWidgets.QPushButton("Cancel")
    cancel.setObjectName("FW_RebuildErrorsCancel")
    save.clicked.connect(box.accept)
    cancel.clicked.connect(box.reject)

    def whats_wrong():
        box.reject()
        try:
            from . import whatswrong
            whatswrong.show(doc)
        except Exception as _fw_err:
            _fw_log("rebuildsave.py:whatswrong", _fw_err)
    what.clicked.connect(whats_wrong)
    for b in (what, save, cancel):
        row.addWidget(b)
    lay.addLayout(row)
    box.setMinimumWidth(420)
    ASKED[:] = [box]
    ok = box.exec() == QtWidgets.QDialog.Accepted
    if ok and again.isChecked() and optionspages is not None:
        try:
            optionspages.set_stored(ERRORS_PAGE, ERRORS_TEXT, False)
        except Exception as _fw_err:
            _fw_log("rebuildsave.py:again", _fw_err)
    return ok


ASKED = []


def ask(doc):
    """True to go on with the save (rebuilt or not), False to cancel."""
    if not worth_asking(doc):
        return True
    p = App.ParamGet(PARAM)
    kept = p.GetInt("RebuildOnSave", 0)
    if kept in (1, 2):
        if kept == 1:
            rebuild(doc)
        return True
    box = QtWidgets.QDialog(Gui.getMainWindow())
    box.setWindowTitle("FreeCAD")
    box.setObjectName("FW_RebuildSave")
    lay = QtWidgets.QVBoxLayout(box)
    top = QtWidgets.QHBoxLayout()
    icon = QtWidgets.QLabel()
    from . import msgicons
    icon.setPixmap(msgicons.pixmap("warning", 32))
    icon.setAlignment(QtCore.Qt.AlignTop)
    top.addWidget(icon)
    question = QtWidgets.QLabel(QUESTION)
    blue, grey, line = _colours()
    question.setStyleSheet("font-size: 11pt; color: %s;" % blue)
    question.setWordWrap(True)
    question.setObjectName("FW_RebuildSaveQuestion")
    top.addWidget(question, 1)
    lay.addLayout(top)
    choice = {"v": 0}

    def link(text, sub, v):
        b = QtWidgets.QCommandLinkButton(text, sub) if sub else QtWidgets.QCommandLinkButton(text)
        b.clicked.connect(lambda: (choice.__setitem__("v", v), box.accept()))
        lay.addWidget(b)
        return b

    link(REBUILD, "", 1).setDefault(True)
    link(NO_REBUILD, NO_REBUILD_SUB, 2)
    row = QtWidgets.QHBoxLayout()
    again = QtWidgets.QCheckBox("Don't show again")
    row.addWidget(again)
    row.addStretch(1)
    cancel = QtWidgets.QPushButton("Cancel")
    cancel.clicked.connect(box.reject)
    row.addWidget(cancel)
    lay.addLayout(row)
    foot = QtWidgets.QLabel(FOOTER)
    foot.setWordWrap(True)
    foot.setObjectName("FW_RebuildSaveFooter")
    foot.setStyleSheet("color: %s; border-top: 1px solid %s; padding-top: 6px;" % (grey, line))
    lay.addWidget(foot)
    box.setMinimumWidth(460)
    box.exec()
    v = choice["v"]
    if v == 0:
        return False
    if again.isChecked():
        p.SetInt("RebuildOnSave", v)
    if v == 1:
        rebuild(doc)
    return True
