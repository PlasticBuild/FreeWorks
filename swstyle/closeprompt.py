"""SolidWorks' close prompt in place of FreeCAD's.

Closing the last window of a changed part, Window > Close All and File > Exit ask once, in one box:
"Save modified documents" with the changed documents listed (each with a tick box) and the buttons
Save All, Don't Save and Cancel. Save All saves the ticked documents (Save As for a part never saved),
Don't Save closes without saving, Cancel keeps everything open.

FreeCAD asks in MDIView::canClose / MainWindow::closeEvent; FreeWorks answers first from a Close event
filter on the main window and on each document window, saves or marks the documents unchanged
(Gui Document.Modified = False), so FreeCAD finds nothing to ask about.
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


import os

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets

SAVE, DONT_SAVE, CANCEL = "save", "dont", "cancel"

_filter = None
# checks set this to a callable(docs) -> (answer, ticked docs) instead of showing the box
answer_hook = None


def _live_targets(docs):
    live = App.listDocuments()
    if docs is None:
        return tuple(live.values())
    # Check by identity before reading a possibly expired wrapper.
    by_id = {id(doc): doc for doc in live.values()}
    targets = tuple(docs)
    if any(by_id.get(id(doc)) is not doc for doc in targets):
        raise RuntimeError("A document closed or was replaced. Review the open files.")
    return targets


def _close_failed(error):
    try:
        App.Console.PrintWarning("FreeCAD: Close paused. Review the open files. %s\n" % error)
    except Exception:
        pass  # No diagnostic should undo the refusal.


def _modified(docs=None):
    from . import scratchdoc
    out = []
    for doc in _live_targets(docs):
        # Do not skip a pending save because the GUI lookup raised.
        gdoc = Gui.getDocument(doc.Name)
        if (gdoc is not None and gdoc.Modified) or scratchdoc.pending_save(doc):
            out.append(doc)
    return out


def _with_users(changed, docs=None):
    """changed, and the files among docs that use one of them. FreeCAD marks a file as changed when a file it links
    to is saved: an assembly around the sub-assembly of a changed part was not listed, and Save All then saved the
    part and left the assembly open."""
    if not changed:
        return changed
    ids = {id(d) for d in changed}
    return changed + [d for d in _live_targets(docs) if id(d) not in ids and d.FileName
                      and Gui.getDocument(d.Name) is not None
                      and any(id(x) in ids for x in d.getDependentDocuments() if x is not d)]


def _name(doc):
    return os.path.basename(doc.FileName) if doc.FileName else doc.Label


def _link_blue():
    # the heading and command-link blue: SW's dark blue on Light, a light blue on Dark and AMOLED (DLG-1)
    try:
        from . import style
        if style.dark():
            return "#a8c7fa"
    except Exception as _fw_err:
        _fw_log("closeprompt.py:link_blue", _fw_err)
    return "#1c5aa6"


class SaveModifiedBox(QtWidgets.QDialog):
    """SolidWorks' two close boxes.

    One changed document: a task box (warning icon, "Save modified documents", one line of text, the
    command links "Save all" and "Don't Save" with their sub-lines, Cancel in a grey footer).
    Several: "Save Modified Documents" with a table (tick, Filename, Read-only, In Use By) and the buttons
    Save All (Save Selected when one is unticked), Don't Save, Cancel and Help."""

    def __init__(self, docs, parent=None):
        super().__init__(parent or Gui.getMainWindow())
        self.setObjectName("FW_SaveModified")
        self.setWindowFlags(self.windowFlags() & ~QtCore.Qt.WindowContextHelpButtonHint)
        self.answer = CANCEL
        self.docs = list(docs)
        self.buttons = {}
        self.list = None
        if len(self.docs) == 1:
            self._task_box()
        else:
            self._list_box()

    # one document: the Windows task box
    def _task_box(self):
        self.setWindowTitle("FreeCAD")
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        body = QtWidgets.QWidget()
        body.setObjectName("FW_SaveModifiedBody")
        top = QtWidgets.QHBoxLayout(body)
        top.setContentsMargins(12, 12, 12, 12)
        icon = QtWidgets.QLabel()
        from . import msgicons
        icon.setPixmap(msgicons.pixmap("warning", 32))
        icon.setAlignment(QtCore.Qt.AlignTop)
        top.addWidget(icon)
        text = QtWidgets.QVBoxLayout()
        head = QtWidgets.QLabel("Save modified documents")
        head.setObjectName("FW_SaveModifiedHead")
        font = head.font()
        font.setPointSizeF(font.pointSizeF() * 1.3)
        head.setFont(font)
        head.setStyleSheet("color: %s;" % _link_blue())
        text.addWidget(head)
        note = QtWidgets.QLabel("One or more documents being closed as a result of this operation have been modified.")
        note.setWordWrap(True)
        text.addWidget(note)
        for key, label, sub in ((SAVE, "&Save all", "All modified documents will be saved."),
                                (DONT_SAVE, "Do&n't Save", "All changes to unsaved documents will be lost.")):
            button = QtWidgets.QCommandLinkButton(label, sub)
            button.setStyleSheet("QCommandLinkButton { color: %s; }" % _link_blue())
            button.setObjectName("FW_SaveModified_" + key)
            button.clicked.connect(lambda checked=False, k=key: self._pick(k))
            text.addWidget(button)
            self.buttons[key] = button
        top.addLayout(text, 1)
        lay.addWidget(body)
        foot = QtWidgets.QWidget()
        foot.setObjectName("FW_SaveModifiedFooter")
        foot.setAutoFillBackground(True)
        pal = foot.palette()
        pal.setColor(QtGui.QPalette.Window, pal.color(QtGui.QPalette.Window).darker(108))
        foot.setPalette(pal)
        row = QtWidgets.QHBoxLayout(foot)
        row.setContentsMargins(12, 8, 12, 8)
        row.addStretch(1)
        cancel = QtWidgets.QPushButton("Cancel")
        cancel.setObjectName("FW_SaveModified_" + CANCEL)
        cancel.clicked.connect(lambda checked=False: self._pick(CANCEL))
        row.addWidget(cancel)
        self.buttons[CANCEL] = cancel
        lay.addWidget(foot)
        self.buttons[SAVE].setFocus()
        self.setMinimumWidth(420)

    # closefit-1120: the wrapped note and the command links' sub-lines are height-for-width; Qt does not
    # pass that up to a window, so with Windows' taller command links or a large font the box opened
    # shorter than its contents and Don't Save and Cancel were cut off (PC test, 433 x 318 box)
    def _fit_height(self):
        lay = self.layout()
        if lay is None or getattr(self, "_fitting", False):
            return
        self._fitting = True
        try:
            need = max(lay.totalHeightForWidth(self.width()) if lay.hasHeightForWidth() else 0,
                       lay.totalMinimumSize().height())
            if need > 0:
                self.setMinimumHeight(need)
                if self.height() < need:
                    self.resize(self.width(), need)
        finally:
            self._fitting = False

    def _place(self):
        """closefit-1120: centred on the main window and wholly on that window's screen (PC test: the box opened
        at the lower right of a 1440 x 900 monitor with Don't Save half off and Cancel off the screen)."""
        try:
            owner = self.parentWidget().window() if self.parentWidget() is not None else None
            screen = (owner.screen() if owner is not None else None) or self.screen()                 or QtGui.QGuiApplication.primaryScreen()
            room = screen.availableGeometry()
            frame = self.frameGeometry()
            extra_w, extra_h = frame.width() - self.width(), frame.height() - self.height()
            w = min(self.width(), room.width() - extra_w)
            h = min(self.height(), room.height() - extra_h)
            if (w, h) != (self.width(), self.height()):
                self.resize(w, h)
                frame = self.frameGeometry()
            centre = owner.frameGeometry().center() if owner is not None and owner.isVisible() else room.center()
            if not room.contains(centre):
                centre = room.center()
            x = centre.x() - frame.width() // 2
            y = centre.y() - frame.height() // 2
            x = max(room.left(), min(x, room.left() + room.width() - frame.width()))
            y = max(room.top(), min(y, room.top() + room.height() - frame.height()))
            self.move(x, y)          # a window's move() places its frame
        except Exception as _fw_err:
            _fw_log("closeprompt.py:place", _fw_err)

    def showEvent(self, event):
        super().showEvent(event)
        self._fit_height()
        self._place()
        QtCore.QTimer.singleShot(0, self._place)        # again once the window manager has given the frame

    def resizeEvent(self, event):
        super().resizeEvent(event)
        QtCore.QTimer.singleShot(0, self._fit_height)

    # several documents: the list
    def _list_box(self):
        self.setWindowTitle("Save Modified Documents")
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(QtWidgets.QLabel("The following documents have been modified."))
        self.list = QtWidgets.QTreeWidget()
        self.list.setObjectName("FW_SaveModifiedList")
        self.list.setRootIsDecorated(False)
        self.list.setColumnCount(4)
        self.list.setHeaderLabels(["", "Filename", "Read-only", "In Use By"])
        self.list.headerItem().setIcon(0, QtGui.QIcon(":/icons/document-save.svg"))
        for doc in self.docs:
            item = QtWidgets.QTreeWidgetItem(["", _file_name(doc), "Yes" if _read_only(doc) else "", ""])
            item.setFlags(item.flags() | QtCore.Qt.ItemIsUserCheckable)
            item.setCheckState(0, QtCore.Qt.Checked)
            item.setIcon(1, _doc_icon())
            item.setToolTip(1, doc.FileName or "Not saved yet")
            self.list.addTopLevelItem(item)
        head = self.list.header()
        head.setSectionResizeMode(0, QtWidgets.QHeaderView.ResizeToContents)
        head.setSectionResizeMode(1, QtWidgets.QHeaderView.Stretch)
        head.setDefaultAlignment(QtCore.Qt.AlignCenter)
        lay.addWidget(self.list, 1)
        row = QtWidgets.QHBoxLayout()
        row.addStretch(1)
        for key, label in ((SAVE, "Save All"), (DONT_SAVE, "Don't Save"), (CANCEL, "Cancel"), ("help", "Help")):
            button = QtWidgets.QPushButton(label)
            button.setObjectName("FW_SaveModified_" + key)
            if key == "help":
                button.clicked.connect(self._help)
            else:
                button.clicked.connect(lambda checked=False, k=key: self._pick(k))
            row.addWidget(button)
            self.buttons[key] = button
        self.buttons[SAVE].setDefault(True)
        lay.addLayout(row)
        self.list.itemChanged.connect(self._ticks)
        self.resize(560, 340)

    def _help(self):
        QtWidgets.QMessageBox.information(
            self, "Save Modified Documents",
            "Save All saves every ticked document, then closes.\n"
            "Untick a document to close it without saving (the button reads Save Selected).\n"
            "Don't Save closes every document without saving.\n"
            "Cancel keeps everything open.")

    def _ticks(self, *args):
        ticked = len(self.ticked())
        self.buttons[SAVE].setText("Save All" if ticked == len(self.docs) else "Save Selected")
        self.buttons[SAVE].setEnabled(ticked > 0)

    def ticked(self):
        if self.list is None:
            return list(self.docs)
        return [d for i, d in enumerate(self.docs)
                if self.list.topLevelItem(i).checkState(0) == QtCore.Qt.Checked]

    def _pick(self, key):
        self.answer = key
        self.chosen = self.ticked()     # read now: the box can be gone by the time exec() returns
        self.accept() if key != CANCEL else self.reject()


def _file_name(doc):
    """SolidWorks lists Part1.SLDPRT even before the first save: name plus extension."""
    return os.path.basename(doc.FileName) if doc.FileName else doc.Label + ".FCStd"


def _read_only(doc):
    try:
        from . import filecmds
        if filecmds.is_read_only(doc):        # open110: opened read-only
            return True
    except Exception as _fw_err:
        _fw_log("closeprompt.py:_read_only", _fw_err)
    try:
        return bool(doc.FileName) and os.path.exists(doc.FileName) and not os.access(doc.FileName, os.W_OK)
    except Exception:
        return False


def _doc_icon():
    try:
        return QtGui.QIcon(Gui.getIcon("PartDesign_Body")) if hasattr(Gui, "getIcon") else QtGui.QIcon()
    except Exception:
        return QtGui.QIcon()


def ask(docs):
    """(answer, docs to save) for these changed documents."""
    if answer_hook is not None:
        return answer_hook(docs)
    from . import teardown
    box = SaveModifiedBox(docs)
    box.chosen = None
    box.exec()
    # FreeCAD going down while the box was up (a closing script, Windows logging off) deletes it
    # with the main window: its tick list is gone then, reading it crashed (PC exit crash, review 1119)
    answer, chosen = box.answer, box.chosen
    if teardown.alive(box):
        if chosen is None:
            chosen = box.ticked()
        box.deleteLater()
    return answer, (chosen if chosen is not None else ([] if answer != SAVE else list(docs)))


REBUILD_PARAM = "CloseSaveRebuildPrompt"     # closesave-050, off by default


def rebuild_first(doc):
    """closesave-050: Save All in this box saves as File > Save does (swsave.save): a document whose features need a
    rebuild asks SolidWorks' "Rebuild and save the document (recommended)" question first, and one with rebuild
    errors asks whether to save anyway (Options: Warn me when saving documents with rebuild errors). Cancel there
    cancels the close, as it cancels the save. Before this, Save All saved without either question.
    Off by default: Mod/FreeWorks/CloseSaveRebuildPrompt (bool). True to go on with the save."""
    try:
        if not App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(REBUILD_PARAM, False):
            return True
        from . import rebuildsave
        if not rebuildsave.ask(doc):
            return False
        if not rebuildsave.ask_errors(doc):
            return False
    except Exception as _fw_err:
        _fw_log("closeprompt.py:rebuild", _fw_err)
    return True


def _save(doc):
    """Return true only when the selected document was saved."""
    label = _name(doc)
    try:
        try:
            from . import drawings
            holding = drawings.temp_path(doc)      # a new drawing in its holding file (drawings-land24)
        except Exception:
            holding = None
        if holding:
            return bool(drawings.save_as_first(doc))    # its first Save is Save As, as SolidWorks
        try:
            from . import filecmds
            read_only = bool(doc.FileName) and filecmds.is_read_only(doc)
        except Exception:
            read_only = False
        if read_only:
            # The user chose Save. Keep the document open so Save As is still possible.
            QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "Save", filecmds.read_only_message(doc))
            return False
        if doc.FileName:
            from . import pagesave, swsave
            pagesave.before_save(doc)       # as File > Save: a page is open, so its feature is made as OK would
            swsave._check_reference_retry(doc)
            reviewed = _ReviewedFiles()
            if not reviewed.record(doc) or not rebuild_first(doc):  # closesave-050: the same rebuild questions as File > Save
                return False
            from . import filelock      # fh163: a file changed on disk after it was opened here: ask first
            if not reviewed.current(doc) or not filelock.save_over_ok(doc) or not reviewed.current(doc):
                return False
            from . import saveas
            try:
                swsave._save_existing(doc)
            except saveas._ReviewWrite as error:
                QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "Save", str(error))
                return False
            except saveas._AssemblyWrittenError as error:
                QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "Save",
                                              "The assembly was written but its links are incomplete. "
                                              "Keep it open and check the component files.\n\n%s" % error)
                return False
            return True
        from . import swsave
        return swsave._first_save(doc)
    except Exception as error:
        QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "Save", "%s was not saved:\n%s" % (label, error))
        return False


def _pause_edit():
    message = "Finish or cancel the active edit, then close again."
    window = Gui.getMainWindow()
    if window is not None and not QtCore.QCoreApplication.closingDown():
        window.statusBar().showMessage(message, 5000)
    raise RuntimeError(message)


_ASSEMBLY = "active assembly"


def _plain_assembly(vp):
    """FreeWorks keeps an opened assembly active (FreeCAD's assembly edit) so its parts drag at
    once, as in SolidWorks. That edit holds no unfinished work: Close leaves it like any other
    window. Not while a PropertyManager is open, a part is edited in the assembly, or Move with
    Triad is running (those still pause the Close). Switch: Mod/FreeWorks CloseActiveAssembly."""
    try:
        if vp is None or getattr(vp, "TypeId", "") != "AssemblyGui::ViewProviderAssembly":
            return False
        if not App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(
                "CloseActiveAssembly", True):
            return False
        if Gui.Control.activeDialog():
            return False
        from . import asmtools
        if asmtools.editing():
            return False
        from . import asmmenu
        if getattr(asmmenu, "TRIAD", None):
            return False
        return True
    except Exception as _fw_err:
        _fw_log("closeprompt.py:plain assembly", _fw_err)
        return False


def _riders(doc):
    """Files FreeCAD loaded only for doc (an assembly's parts with no window of their own): they
    close with it, so SolidWorks' Save Modified Documents lists them with the assembly. Without
    this a part changed through the assembly closed with its changes lost, even after Save all.
    Switch: Mod/FreeWorks CloseActiveAssembly."""
    try:
        if not App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(
                "CloseActiveAssembly", True):
            return []
        live = App.listDocuments()

        def windowless(d):
            g = Gui.getDocument(d.Name)
            return g is not None and not g.mdiViewsOfType("Gui::MDIView")

        deps = [d for d in doc.getDependentDocuments() if d is not doc and windowless(d)]
        if not deps:
            return []
        # one still needed by another open file with a window stays open: not a rider
        keep = set()
        for other in live.values():
            if other is doc or other in deps or windowless(other):
                continue
            keep.update(id(d) for d in other.getDependentDocuments() if d is not other)
        return [d for d in deps if id(d) not in keep]
    except Exception as _fw_err:
        _fw_log("closeprompt.py:riders", _fw_err)
        return []


_leaving = []


def leaving(doc):
    """True while doc's last window closes and all was asked: FreeCAD brings that file to the front first, and an
    assembly that rebuilt itself then was changed again, so FreeCAD asked a second time (asmlarge.switch_to)."""
    return any(d is doc for d in _leaving)


def _leave(doc):
    _leaving.append(doc)
    QtCore.QTimer.singleShot(0, _leaving.clear)


def _go_with(doc, riders):
    """The riders close with doc. FreeCAD closes a file that nothing uses any more by itself, but the one it takes
    for the next active file gets a window when no other file has one, and stayed open."""
    if not riders:
        return
    owner, left = (doc.Name, doc), [(d.Name, d) for d in reversed(riders)]

    def close(tries=0):
        try:
            live = App.listDocuments()
            if live.get(owner[0]) is owner[1]:
                if tries < 100:                 # its window is still closing
                    QtCore.QTimer.singleShot(20, lambda: close(tries + 1))
                return
            for name, d in left:                # what uses a file first, then the file
                live = App.listDocuments()
                if live.get(name) is not d or any(
                        o is not d and d in o.getDependentDocuments() for o in live.values()):
                    continue
                gui = Gui.getDocument(name)
                if gui is None or gui.Modified:
                    continue                    # changed after the question was answered: never without asking
                App.closeDocument(name)
        except Exception as _fw_err:
            _fw_log("closeprompt.py:riders left", _fw_err)

    QtCore.QTimer.singleShot(0, close)


def _kept_loaded(doc):
    """A part whose last window closes while an open assembly (or drawing) with a window still
    uses it: FreeCAD keeps it loaded for that file, as SolidWorks keeps it in memory, so there is
    nothing to save or lose yet. SolidWorks asks nothing; the change is saved with the assembly.
    Asking here and answering Don't Save marked the kept change as saved."""
    try:
        if not App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(
                "CloseActiveAssembly", True):
            return False
        g = Gui.getDocument(doc.Name)
        if g is None or g.getInEdit() is not None:
            return False
        for other in App.listDocuments().values():
            if other is doc:
                continue
            og = Gui.getDocument(other.Name)
            if og is None or not og.mdiViewsOfType("Gui::MDIView"):
                continue
            if any(d is doc for d in other.getDependentDocuments()):
                return True
        return False
    except Exception as _fw_err:
        _fw_log("closeprompt.py:kept loaded", _fw_err)
        return False


def _deps_first(docs):
    """docs reordered so that each file comes after the files it uses (getDependentDocuments)."""
    try:
        docs = list(docs)
        ids = {id(d) for d in docs}
        uses = {}
        for d in docs:
            uses[id(d)] = {id(x) for x in d.getDependentDocuments() if x is not d and id(x) in ids}
        out, done = [], set()
        while len(out) < len(docs):
            ready = [d for d in docs if id(d) not in done and uses[id(d)] <= done]
            if not ready:            # a cycle: keep the rest in the order given
                ready = [d for d in docs if id(d) not in done]
            for d in ready:
                out.append(d)
                done.add(id(d))
        return out
    except Exception as _fw_err:
        _fw_log("closeprompt.py:deps first", _fw_err)
        return list(docs)


def _edit_plan(docs):
    """Only an identified sketch, or a plain active assembly, can be exited on behalf of Close."""
    plan = {}
    for doc in _live_targets(docs):
        gui = Gui.getDocument(doc.Name)
        vp = gui.getInEdit() if gui is not None else None
        if vp is None:
            continue
        if _plain_assembly(vp):
            plan[id(doc)] = (doc, doc.Name, doc.FileName, _ASSEMBLY)
            continue
        obj = getattr(vp, "Object", None)
        # A generic Cancel can target a different page. resetEdit can
        # commit the unfinished feature if the intended page stays open.
        if (obj is None or not obj.TypeId.startswith("Sketcher::")
                or obj.Document is not doc):
            _pause_edit()
        plan[id(doc)] = (doc, doc.Name, doc.FileName, obj)
    return plan


def _leave_edit(docs, plan, watch):
    """A modal prompt or an earlier reset can change the active editor."""
    current = _edit_plan(docs)
    if not plan and not current:
        return
    if current.keys() != plan.keys():
        _pause_edit()
    for key, (doc, name, path, sketch) in plan.items():
        other = current[key]
        if other[0] is not doc or other[1:3] != (name, path) or other[3] is not sketch:
            _pause_edit()
    for doc, name, path, sketch in plan.values():
        if App.listDocuments().get(name) is not doc or doc.FileName != path:
            _pause_edit()
        gui = Gui.getDocument(name)
        if sketch is _ASSEMBLY:
            if gui is None or not _plain_assembly(gui.getInEdit()) or getattr(doc, "Recomputing", False):
                _pause_edit()
            gui.resetEdit()
            if App.listDocuments().get(name) is not doc or gui.getInEdit() is not None:
                _pause_edit()
            continue
        if (gui is None or getattr(gui.getInEdit(), "Object", None) is not sketch
                or getattr(doc, "Recomputing", False)):
            _pause_edit()
        watch.exiting = sketch
        try:
            gui.resetEdit()
        finally:
            watch.exiting = None
        # The native host can resume a previous edit after exiting a sketch.
        # Do not accept, cancel or reset that editor.
        if (App.listDocuments().get(name) is not doc or doc.FileName != path
                or gui.getInEdit() is not None):
            _pause_edit()
    if _edit_plan(docs):
        _pause_edit()


def _feature_open(doc):
    """A feature (not a sketch) is being made or edited in this document."""
    try:
        vp = Gui.getDocument(doc.Name).getInEdit()
        if _plain_assembly(vp):
            return False
        obj = getattr(vp, "Object", None) if vp is not None else None
        return obj is not None and not obj.TypeId.startswith("Sketcher::")
    except Exception:
        return False


_SETTLING = [False]


def _close_notice():
    if not QtCore.QCoreApplication.closingDown():
        window = Gui.getMainWindow()
        if window is not None:
            window.statusBar().showMessage(
                "Close paused during rebuild. Try closing again.", 3500)


def _depth_drag_active():
    # Avoid importing feature machinery just to close a drawing.
    import sys
    panel = sys.modules.get(__package__ + ".extrudepm")
    return any(arrow.drag is not None for group in getattr(panel, "_arrows", ())
               for arrow in group.arrows)


def settle(docs):
    """Ask about the changed documents among docs and act on the answer; False = stop closing.
    A second close while the box is up (a script closing again) waits for the first: no box in a box."""
    if _SETTLING[0]:
        return False
    # The native rebuild may process window events. Do not offer Save or
    # Discard on an incomplete model, or queue a destructive close for later.
    try:
        targets = _live_targets(docs)
        if docs is not None:
            docs = targets
        rebuilding = any(getattr(doc, "Recomputing", False) for doc in targets)
    except Exception as error:
        _close_failed(error)
        return False
    if rebuilding:
        # FreeCAD clears status text when the progress indicator goes away.
        QtCore.QTimer.singleShot(0, _close_notice)
        return False
    # Exit and Close All would leave the editor under a held depth handle.
    # Never queue a close: releasing the mouse must only finish the drag.
    if docs is None and _depth_drag_active():
        window = Gui.getMainWindow()
        if window is not None:
            window.statusBar().showMessage(
                "Finish the depth drag or press Esc, then close again.", 3500)
        return False
    _SETTLING[0] = True
    try:
        return _settle(docs)
    finally:
        _SETTLING[0] = False


def _discard_reference(doc):
    """The assembly options module provides the optional discard policy."""
    return False


class _ReviewedFiles:
    """A modal decision belongs to the displayed owners and filenames."""

    def __init__(self, open_docs=()):
        # Save All passes the live document snapshot before any dialogs.
        # Avoid enumerating every open file once per document in that batch.
        self._files = {id(d): (d, d.Name, d.FileName) for d in open_docs}

    def record(self, doc):
        from . import scratchdoc
        if not scratchdoc.is_open(doc):
            return False
        self._files[id(doc)] = (doc, doc.Name, doc.FileName)
        return True

    def current(self, doc):
        row = self._files.get(id(doc))
        try:
            if row and row[0] is doc and App.getDocument(row[1]) is doc and row[2] == doc.FileName:
                return True
        except Exception as error:
            _fw_log("closeprompt.py:reviewed file", error)
        App.Console.PrintWarning("FreeCAD: An open file changed during the prompt. Review and try again.\n")
        return False


def _settle(docs):
    try:
        return _settle_checked(None if docs is None else tuple(docs))
    except Exception as error:
        _close_failed(error)
        return False


class _DiscardWatch:
    """One short-lived observer for edits made after a file is listed."""

    def __init__(self):
        from . import safetimer
        self.before = {}
        self.changed = set()
        self.exiting = None
        self.work = safetimer.OWN_WORK
        self.depth = self.work[0]

    @staticmethod
    def _markers(doc):
        from . import scratchdoc
        return (doc.UndoCount, doc.RedoCount, doc.Comment, doc.UnitSystem,
                scratchdoc.document_properties(doc))

    def record(self, doc):
        self.before[id(doc)] = self._markers(doc)

    def slotChangedObject(self, obj, *args):
        if self.work[0] > self.depth:
            return      # FreeWorks' own work behind the box (center marks of a new view, the sheet tick): no edit
        try:
            # resetEdit restores sketch visibility and notifies the
            # containing group. Keep listening for real nested edits.
            if self.exiting is not None:
                if obj is self.exiting and args == ("Visibility",):
                    return
                if args == ("_GroupTouched",) and obj.Document is self.exiting.Document:
                    return
            key = id(obj.Document)
            if key in self.before:
                self.changed.add(key)
        except Exception:
            # An expired object cannot safely be attributed to one file.
            self.changed.update(self.before)

    slotCreatedObject = slotDeletedObject = slotChangedObject

    def check(self, batch):
        for doc in batch:
            if id(doc) in self.changed or self.before[id(doc)] != self._markers(doc):
                raise RuntimeError("A file marked for discard changed. Check it before closing.")


def _settle_checked(docs):
    watch = _DiscardWatch()
    App.addDocumentObserver(watch)
    try:
        return _settle_watched(docs, watch)
    finally:
        try:
            App.removeDocumentObserver(watch)
        except Exception as error:
            _fw_log("closeprompt.py:remove discard observer", error)
        watch.before.clear()


def _settle_watched(docs, watch):
    from . import scratchdoc
    implicit = {}
    reviewed = _ReviewedFiles()

    def decide(batch):
        listed = []
        for item in batch:
            if not reviewed.record(item):
                return CANCEL, []
            watch.record(item)
            if not scratchdoc.pending_save(item) and _discard_reference(item):
                implicit[id(item)] = item.FileName
            else:
                listed.append(item)
        if not listed:
            return DONT_SAVE, []
        answer, selected = ask(listed)
        if answer == SAVE:
            selected = list(selected or ())
            allowed = {id(item) for item in listed}
            picked = {id(item) for item in selected}
            if not picked or not picked.issubset(allowed) or len(picked) != len(selected):
                return CANCEL, []
        return answer, selected

    edits = _edit_plan(docs)
    changed = _with_users(_modified(docs), docs)
    chosen = []
    if changed:
        answer, ticked = decide(changed)
        if answer not in (SAVE, DONT_SAVE) or any(not reviewed.current(d) for d in changed):
            return False
        if answer == SAVE:
            chosen.extend(ticked)
    if docs is not None:
        _live_targets(docs)
    _leave_edit(docs, edits, watch)
    if any(not reviewed.current(d) for d in changed):
        return False

    # A sketch exit or callback can dirty a different document. No answer
    # from the first box applies to a document that was never listed there.
    shown = {id(d) for d in changed}
    late = [d for d in _modified(docs) if id(d) not in shown]
    if late:
        answer, ticked = decide(late)
        if answer not in (SAVE, DONT_SAVE):
            return False
        if answer == SAVE:
            chosen.extend(ticked)
        changed.extend(late)
        shown.update(id(d) for d in late)
        # A third batch during the second prompt calls for a fresh close.
        if any(id(d) not in shown for d in _modified(docs)):
            return False

    if any(not reviewed.current(d) for d in changed):
        return False
    saved = set()
    # asmclose r3: save a file before any chosen file that uses it. Saving an assembly before its
    # part re-marks the assembly (link time stamp), and the close (Exit, Close All) stopped there.
    for doc in _deps_first(chosen):
        if _edit_plan((doc,)):
            _pause_edit()
        if id(doc) not in shown or not reviewed.current(doc) or not _save(doc):
            return False
        # An approved first Save As may supply a new path. Protect that
        # result, too, during any later Save As in the same close.
        if not reviewed.record(doc):
            return False
        gdoc = Gui.getDocument(doc.Name)
        # Save and Save As settle their own flags. Do not discard an edit
        # made during a completion callback or a later save prompt.
        if gdoc is None or gdoc.Modified:
            return False
        saved.add(id(doc))

    if any(not reviewed.current(d) for d in changed):
        return False
    for doc in changed:
        if id(doc) in implicit and (doc.FileName != implicit[id(doc)] or not _discard_reference(doc)):
            return False
    # A Save As or a later prompt can have opened a new editor.
    if _edit_plan(docs):
        _pause_edit()
    discard = shown - saved
    if any(id(d) not in discard for d in _modified(docs)):
        return False
    if not discard:
        return True

    # Check the whole discard list before touching any flag. A later
    # document can become unavailable as another flag is changed.
    batch = [doc for doc in changed if id(doc) in discard]

    def gui_for(doc):
        if not reviewed.current(doc):
            raise RuntimeError("The file changed during Close.")
        gui = Gui.getDocument(doc.Name)
        if gui is None:
            raise RuntimeError("Cannot confirm the modified state of a listed file.")
        return gui

    # An unchecked file may have been edited by a callback while saving a
    # different file. Its Modified flag was already true before that edit.
    watch.check(batch)
    original = [(doc, bool(gui_for(doc).Modified)) for doc in batch]
    cleared = []
    complete = False
    try:
        for doc, dirty in original:
            gui = gui_for(doc)
            if bool(gui.Modified) != dirty:
                raise RuntimeError("A file changed while closing.")
            if dirty:
                # Record first. A setter can clear the flag and then fail.
                cleared.append(doc)
                gui.Modified = False
        if (any(not reviewed.current(doc) for doc in changed)
                or any(id(d) not in discard for d in _modified(docs))
                or any(gui_for(doc).Modified for doc in batch)):
            raise RuntimeError("A file changed while closing.")
        if _edit_plan(docs):
            _pause_edit()
        watch.check(batch)
        complete = True
        return True
    finally:
        if not complete:
            for doc in reversed(cleared):
                try:
                    gui = gui_for(doc)
                    if not gui.Modified:
                        gui.Modified = True
                    if not gui_for(doc).Modified:
                        raise RuntimeError("The modified flag could not be restored.")
                except Exception as error:
                    _close_failed("Check unsaved edits. Could not restore a modified flag. %s" % error)


def _doc_of(sub):
    """The document whose 3D view sits in this MDI sub-window, and whether it is that document's last one."""
    for name, doc in App.listDocuments().items():
        try:
            gdoc = Gui.getDocument(name)
        except Exception:
            continue                 # closing already
        if gdoc is None:
            continue
        views = []
        for view in gdoc.mdiViewsOfType("Gui::View3DInventor"):
            try:
                views.append(view.graphicsView())
            except Exception as _fw_err:
                _fw_log("closeprompt.py:331", _fw_err)
        mine = [w for w in views if w is not None and sub.isAncestorOf(w)]
        if mine:
            return doc, len(views) == len(mine)
    return None, False


def _task_on_sheet(sub):
    """drwonewin r2: a TechDraw task (leader, annotation, view, dimension...) is open for this
    drawing. Closing the sheet then closed the drawing under the task (cloud 26.3 crashed on the
    next page). TechDraw tasks name no document, so a task with no document name counts for any
    drawing window; one that names a document counts only for that drawing.
    Switch: Mod/FreeWorks/Drawings RefuseSheetCloseWithTask."""
    try:
        if not Gui.Control.activeDialog():
            return False
        if not App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings").GetBool(
                "RefuseSheetCloseWithTask", True):
            return False
        drawing = _drawing_of_sheet(sub, any_sheet=True)
        if drawing is None:
            return False
        td = Gui.Control.activeTaskDialog() if hasattr(Gui.Control, "activeTaskDialog") else None
        name = td.getDocumentName() if td is not None and hasattr(td, "getDocumentName") else ""
        if name:
            return name == drawing.Name
        # drwonewin r3: FreeWorks' own Python PropertyManagers name no document either; only a
        # TechDraw task (its C++ task widget is up) holds a drawing's sheet
        return _techdraw_task_up()
    except Exception as _fw_err:
        _fw_log("closeprompt.py:task on sheet", _fw_err)
        return False


def _techdraw_task_up():
    """drwonewin r4: a TechDraw task is open, whether or not its page is on screen (left pane on the
    FeatureManager page, or the dock hidden). Look only while a task dialog is up; a closed task's widget
    may wait for deleteLater, so its presence alone is not enough."""
    try:
        if not Gui.Control.activeDialog():
            return False
    except Exception:
        return False
    for w in QtWidgets.QApplication.allWidgets():
        try:
            if not w.isHidden() and w.metaObject().className().startswith("TechDrawGui::Task"):
                return True
        except Exception:
            continue
    return False


def _whole_drawing():
    """drwonewin r1: a SOLIDWORKS drawing is one window with its sheets as tabs, so closing it closes the drawing.
    FreeCAD opens one window per sheet; with this switch on, closing any sheet window of a drawing-only document
    closes the whole drawing (one prompt), not just that sheet. Off: only the last sheet window does (drwclose050)."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings").GetBool("CloseSheetClosesDrawing", True)
    except Exception:
        return False


def _drawing_of_sheet(sub, any_sheet=False):
    """drwclose050: the drawing document whose LAST sheet window sub is, or None. A SolidWorks drawing has only its
    sheet, so closing the sheet closes the drawing; FreeCAD kept the document open and its empty 3D window came up
    in the sheet's place. Only a document that is just a drawing (no part geometry) counts."""
    try:
        w = sub.widget()
        if w is None or "MDIViewPage" not in w.metaObject().className():
            return None
        from . import windowmenu
        page = windowmenu._sheet_page(sub)
        if page is None:
            return None
        doc = page.Document
        from . import sheetopen
        if not sheetopen.only_drawing(doc):
            return None
        # dpage r2: the original count, behind dead_sheet_open() (getPage() of a removed sheet's window crashes);
        # it also works on FreeCAD 26.3, where sheet scenes cannot be read from Python
        if windowmenu.dead_sheet_open():
            return None
        # sheetrm r1: never while FreeCAD deletes a sheet (a macro, the Python console, Delete in the tree): the
        # window closes from inside the sheet's teardown, and a prompt there runs a nested event loop over a
        # half-deleted drawing (FreeCAD 26.3 crashed in MDIViewPage::onHasMsg; 1.1.4 showed a stray prompt).
        # The drawing stays open with its other sheets.
        if getattr(page, "Removing", False) or doc.getObject(page.Name) is None \
                or any(getattr(o, "Removing", False) for o in doc.Objects):
            return None
        if any_sheet:
            return doc          # drwonewin r1: closing any sheet window closes the drawing
        gdoc = Gui.getDocument(doc.Name)
        views = gdoc.mdiViewsOfType("TechDrawGui::MDIViewPage") if gdoc is not None else []
        if len(views) == 1 and views[0].getPage().Name == page.Name:
            return doc
    except Exception as _fw_err:
        _fw_log("closeprompt.py:drawing_of_sheet", _fw_err)
    return None


class _EditWatch:
    """F1 (review of dpage r2): any change to the drawing after the prompt other than a Visibility flip counts as an
    edit, with or without an undo step (full undo history, script edits)."""
    def __init__(self, doc):
        self.doc, self.edited = doc, False
        try:
            App.addDocumentObserver(self)
        except Exception as _fw_err:
            self.edited = True              # cannot watch: keep the old safe rule
            _fw_log("closeprompt.py:editwatch", _fw_err)

    def slotChangedObject(self, obj, prop):
        try:
            if prop != "Visibility" and obj.Document is self.doc:
                self.edited = True
        except Exception:
            self.edited = True

    def slotCreatedObject(self, obj):
        self.slotChangedObject(obj, "")

    def slotDeletedObject(self, obj):
        self.slotChangedObject(obj, "")

    def done(self):
        try:
            App.removeDocumentObserver(self)
        except Exception:
            pass
        return self.edited


def _undo_count(doc):
    try:
        return int(doc.UndoCount)
    except Exception:
        return None


_GOING = {}             # id of a drawing whose close was answered -> (drawing, its undo count then, its _EditWatch)


def going(doc):
    """The drawing doc closes as soon as the window of its sheet has: nothing is left to close or ask."""
    return id(doc) in _GOING and _GOING[id(doc)][0] is doc


def _only_sheet_hidden(doc):
    """Closing its sheet's window hid the sheet, and FreeCAD marked the answered drawing as changed: it is not."""
    if going(doc):
        _doc, undo, watch = _GOING[id(doc)]
        gdoc = Gui.getDocument(doc.Name)
        if gdoc is not None and gdoc.Modified and not watch.edited and undo is not None and _undo_count(doc) == undo:
            gdoc.Modified = False


def _close_drawing_left(name, drawing, binding, undo=None, watch=None, whole=False):
    """After its last sheet window closed: the drawing document goes too (already asked about)."""
    edited = watch.done() if watch is not None else None
    _GOING.pop(id(drawing), None)
    try:
        if (QtCore.QCoreApplication.closingDown()
                or App.listDocuments().get(name) is not drawing
                or getattr(drawing, "Recomputing", False)):
            return
        gdoc = Gui.getDocument(name)
        if gdoc is None or (not whole and gdoc.mdiViewsOfType("TechDrawGui::MDIViewPage")):
            return                      # no reliable state or a sheet came back (drwonewin: the other sheets go too)
        if (App.listDocuments().get(name) is not drawing
                or drawing.FileName != binding or getattr(drawing, "Recomputing", False)):
            return                      # another binding after the prompt
        if gdoc.Modified:
            if undo is None or _undo_count(drawing) != undo or edited is not False:
                from . import sheetopen
                sheetopen.stay(drawing)
                return                  # another edit after the prompt
            gdoc.Modified = False       # dpage r2: only the sheet's hiding changed it; answered in the prompt
        App.closeDocument(name)
    except Exception as _fw_err:
        _fw_log("closeprompt.py:close_drawing_left", _fw_err)


def close_all():
    """Window > Close All: one prompt for every changed document, then the windows close."""
    if settle(None):
        Gui.runCommand("Std_CloseAllWindows")


def _called_off():
    """qg r7/r8: a refused Close (main window or one of its document windows) stops FreeCAD's quit with no dialog:
    start-up work teardown held since the main window's Close may run again. No-op unless that hold is up."""
    try:
        from . import teardown
        teardown.close_called_off()
    except Exception as _fw_err:
        _fw_log("closeprompt.py:close_called_off", _fw_err)


_resend = []


def _deliver_main_close(mw, event):
    """qg r11 (review r10 C5): deliver the main window's Close ourselves and read FreeCAD's answer. sendEvent returns
    only when FreeCAD's closeEvent has returned (its own prompts included: an edited macro, another add-on's refusal),
    so a refused Close is seen as such, with no window or time rule: the start-up work teardown holds since the Close
    runs again. The event keeps FreeCAD's verdict, so Qt goes on (or stops) exactly as before.

    Note (audit review of r11): the Close goes through the event filters twice, so filters installed on the main
    window after this one, and application-level filters, see it twice (the first time before FreeCAD's closeEvent
    has run). Today's handlers are safe with that (teardown's close watch only sets a flag); a new Close handler on
    the main window must not act twice, or should check closeprompt._resend."""
    _resend.append(True)
    try:
        QtCore.QCoreApplication.sendEvent(mw, event)
    finally:
        _resend.pop()
    try:
        accepted = event.isAccepted()
    except Exception:
        return True
    if not accepted:
        closing = False
        try:
            from . import teardown
            closing = teardown.closing()
        except Exception:
            pass
        if not closing:
            _called_off()
    return True


class _CloseFilter(QtCore.QObject):
    def eventFilter(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
        if event.type() != QtCore.QEvent.Close:
            return False
        try:
            if obj is Gui.getMainWindow():
                if _resend:
                    return False        # qg r11: our own delivery below
                if not settle(None):
                    event.ignore()
                    _called_off()
                    return True
                return _deliver_main_close(obj, event)
            doc, last = _doc_of(obj)
            if doc is None and not QtCore.QCoreApplication.closingDown():
                if _task_on_sheet(obj):
                    # drwonewin r2: as for a part with a feature PropertyManager open
                    event.ignore()
                    _called_off()
                    window = Gui.getMainWindow()
                    if window is not None:
                        window.statusBar().showMessage("Finish or cancel the open task, then close the sheet.", 5000)
                    return True
                whole = _whole_drawing()
                drawing = _drawing_of_sheet(obj, any_sheet=whole)
                if drawing is not None:
                    # asmclose r2: a part loaded only for the drawing closes with it: list and save it too
                    if not settle(_riders(drawing) + [drawing]):
                        event.ignore()
                        _called_off()
                        return True
                    # A zero timer can fire before Qt's DeferredDelete. The
                    # TechDraw canvas still needs its document during teardown.
                    from . import scratchdoc
                    if not scratchdoc.is_open(drawing):
                        event.ignore()
                        _called_off()
                        return True
                    name, binding = drawing.Name, drawing.FileName
                    # dpage r2: closing the sheet window hides the sheet (Visibility), which marks the document
                    # changed again after the prompt; only a new undo step counts as another edit
                    undo = _undo_count(drawing)
                    watch = _EditWatch(drawing)
                    if going(drawing):
                        _GOING[id(drawing)][2].done()       # another of its sheets' windows
                    _GOING[id(drawing)] = drawing, undo, watch
                    def after_window(*args):
                        QtCore.QTimer.singleShot(0, lambda: _close_drawing_left(name, drawing, binding, undo, watch, whole))
                    obj.destroyed.connect(after_window)
                    return False
            if doc is not None and _feature_open(doc):
                # SolidWorks does not close a part while a feature PropertyManager is open
                event.ignore()
                _called_off()
                return True
            if doc is not None and last and _kept_loaded(doc):
                return False
            if doc is not None:
                _only_sheet_hidden(doc)
            riders = _riders(doc) if doc is not None and last else []
            if doc is not None and last and not settle(riders + [doc]):
                event.ignore()
                _called_off()
                return True
            _go_with(doc, riders)
            if doc is not None and last:
                _leave(doc)
        except Exception as error:
            # A prompt or owner lookup failed. Letting this event through
            # could strand work whose only file is a private holding copy.
            try:
                event.ignore()
                _called_off()
            except Exception as failure:
                _close_failed(failure)
            _close_failed(error)
            return True
        return False


def _watch(*args):
    from . import windowmenu
    area = windowmenu.mdi()
    if area is None:
        return
    for sub in area.subWindowList():
        if not isinstance(sub, QtWidgets.QMdiSubWindow):
            continue        # mdiguard-1126: a stale wrapper PySide hands back while a drawing opens
        if not sub.property("fw_closeprompt"):
            sub.setProperty("fw_closeprompt", True)
            sub.installEventFilter(_filter)


def install():
    global _filter
    if _filter is not None:
        return
    mw = Gui.getMainWindow()
    _filter = _CloseFilter(mw)
    mw.installEventFilter(_filter)
    from . import windowmenu
    area = windowmenu.mdi()
    if area is not None:
        area.subWindowActivated.connect(_watch)
    _watch()
    from . import rebuildsave, sheetopen
    rebuildsave.install()
    sheetopen.install()
