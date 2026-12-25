"""SolidWorks' Save (Ctrl+S): a new drawing still in its holding file goes straight to Save As
(drawings.save_as_first), a document without a file goes to FreeWorks' Save As box, and a saved
document is saved in place. FreeCAD's Std_Save first saved the holding file and asked about
"external dependencies", which SolidWorks never shows (drawings thread, 2026-11-04 18:31Z)."""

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

COMMAND = "SWStyle_Save"


def _first_save(doc):
    """The editable document must have a file before Save can authorize Close."""
    from . import saveas
    name = doc.Name
    path = saveas.save_as(doc)
    if not path or App.listDocuments().get(name) is not doc:
        return False
    if saveas._bound_to_file(doc, path):
        if App.GuiUp:
            gui = Gui.getDocument(name)
            if (gui is None or gui.Modified or App.listDocuments().get(name) is not doc
                    or not saveas._bound_to_file(doc, path)):
                from PySide import QtWidgets
                QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "Save",
                                              "The file was written. Review any remaining edits before closing.")
                return False
        return True
    from PySide import QtWidgets
    QtWidgets.QMessageBox.warning(
        Gui.getMainWindow(), "Save",
        "The editable document is still unsaved. Use Save As to save it as an FCStd document.")
    return False


def _check_reference_retry(doc):
    # The add-on may have rewritten the new assembly while relinking it.
    # A plain Save cannot finish that operation. Refuse before prompting
    # about overwriting it and check again at the actual write boundary.
    from . import saveas
    if saveas._unconfirmed(doc):
        raise saveas._ReferenceRetryRequired(
            "FreeCAD did not confirm the previous Save As. Keep the model open "
            "and use Save As with another name before closing.")
    if saveas._reference_retry(doc):
        raise saveas._ReferenceRetryRequired(
            "Save As did not finish updating the referenced components. "
            "Use Save As again and review the component locations before closing.")


def _save_existing(doc):
    """Keep a failed write from being treated as a completed Save."""
    from . import filecmds, saveas, scratchdoc
    if not scratchdoc.is_open(doc) or not doc.FileName:
        raise OSError("The document changed. Try Save As.")
    saveas._require_full_document(doc)
    if filecmds.is_read_only(doc):
        raise PermissionError(filecmds.read_only_message(doc))
    name, path = doc.Name, doc.FileName
    _check_reference_retry(doc)
    # A failed first link update may already have changed FileName. Retrying
    # must finish the component copies and restore links before allowing Close.
    import sys
    assembly = sys.modules.get(__package__ + ".asmpm")
    if assembly is not None and assembly.interrupted_first_save(doc):
        return assembly.save_held_as(doc, path, assembly.HELD[name], False)
    kept = saveas._look_alikes(path)
    try:
        with saveas._WriteWatch(doc) as watch:
            saved = assembly.save_with_links(doc, path, doc.save) if assembly is not None else doc.save()
            if (saved is False or App.listDocuments().get(name) is not doc
                    or not saveas._bound_to_file(doc, path)):
                raise OSError("FreeCAD did not finish saving the document.")
            watch.finish(path)
    except Exception:
        saveas._check_cut_off(doc, path, kept)
        raise


def _modified(doc):
    from . import scratchdoc
    if scratchdoc.pending_save(doc):
        return True
    try:
        gdoc = Gui.getDocument(doc.Name)
        if gdoc is not None and gdoc.Modified:
            return True
    except Exception as _fw_err:
        _fw_log("swsave.py:57", _fw_err)
    try:
        return bool(doc.isTouched())
    except Exception as _fw_err:
        _fw_log("swsave.py:62", _fw_err)
        return False


def modified_dependents(doc):
    """The changed documents this one references (an assembly's parts and subassemblies), nearest
    first, without the document itself."""
    try:
        deps = list(doc.getDependentDocuments())
    except Exception as _fw_err:
        _fw_log("swsave.py:72", _fw_err)
        return []
    out = []
    for d in deps:
        if d is doc or d.Name == doc.Name or getattr(d, "Temporary", False):
            continue
        if _modified(d) and d not in out:
            out.append(d)
    return out


def _save_dependents(doc):
    """SolidWorks' Save Modified Documents box when the referenced documents changed too: Save All /
    Save Selected saves the ticked ones, Don't Save leaves them, Cancel stops the save. FreeCAD's
    Std_Save asked "save the dependent files, too?" in a Yes/No box instead. True to go on."""
    deps = modified_dependents(doc)
    if not deps:
        return True
    from . import closeprompt
    reviewed = closeprompt._ReviewedFiles()
    listed = [doc] + deps
    if not all(reviewed.record(item) for item in listed):
        return False
    answer, ticked = closeprompt.ask(listed)
    if answer not in (closeprompt.SAVE, closeprompt.DONT_SAVE):
        return False
    if not all(reviewed.current(item) for item in listed):
        return False
    if answer == closeprompt.SAVE:
        ticked = list(ticked or ())
        picked = {id(item) for item in ticked}
        if not picked or len(picked) != len(ticked) or not picked.issubset({id(item) for item in listed}):
            return False
        for d in ticked:
            if d is doc:
                continue
            if not reviewed.current(doc) or not reviewed.current(d) or not closeprompt._save(d):
                return False
            # The writer has already handled the saved flag. A flag set
            # again belongs to a later change, including after first Save As.
            from . import scratchdoc
            try:
                if not scratchdoc.is_open(d):
                    return False
                gui = Gui.getDocument(d.Name) if App.GuiUp else None
                if App.GuiUp and (gui is None or gui.Modified):
                    return False
            except Exception as error:
                _fw_log("swsave.py:dependent state", error)
                return False
    return reviewed.current(doc)


def save(doc=None, ask_dependents=True):
    """True when the document was saved. ask_dependents False (Save All): the changed referenced documents are
    saved by Save All itself, so no Save Modified Documents box."""
    doc = doc or App.ActiveDocument
    if doc is None:
        return False
    from . import saveas
    try:
        saveas._require_full_document(doc)
        _check_reference_retry(doc)
    except (RuntimeError, saveas._ReferenceRetryRequired) as error:
        from PySide import QtWidgets
        QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "Save", str(error))
        return False
    try:
        from . import drawings
        holding = drawings.temp_path(doc)
    except Exception:
        holding = None
    if holding:
        # a new drawing or assembly still in its holding file: Save As first (drawings / assemblies
        # pkg125 relink), then the changed references, as SolidWorks orders it
        if not drawings.save_as_first(doc):
            return False
        if not ask_dependents:
            return True
        clean = not _modified(doc)
        if not _save_dependents(doc):
            return False
        # FreeCAD counts doc as changed when a file it links to is written: doc is written once more after them, or
        # closing it asks to save it again
        return not clean or not _modified(doc) or save(doc, ask_dependents=False)
    if ask_dependents and not _save_dependents(doc):
        return False
    try:
        from . import filecmds
        if doc.FileName and filecmds.is_read_only(doc):
            # open110: SolidWorks does not save over a document opened read-only: Save As saves it under a new name
            from PySide import QtWidgets
            QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "Save", filecmds.read_only_message(doc))
            return False
    except Exception as _fw_err:
        _fw_log("swsave.py:read-only", _fw_err)
    if doc.FileName:
        from . import closeprompt, pagesave
        pagesave.before_save(doc)       # a page is open: its feature as OK would make it
        reviewed = closeprompt._ReviewedFiles()
        if not reviewed.record(doc):
            return False
        try:
            from . import rebuildsave       # SolidWorks: rebuild before saving? (rcmenus pkg57)
            if not rebuildsave.ask(doc):
                return False
            if not reviewed.current(doc) or not rebuildsave.ask_errors(doc):     # msgbox-1119: rebuild errors left: save anyway?
                return False
        except Exception as error:
            App.Console.PrintLog("FreeCAD: rebuild on save: %s\n" % error)
        try:
            from . import filelock      # fh163: a file changed on disk after it was opened here: ask first
            if not reviewed.current(doc) or not filelock.save_over_ok(doc) or not reviewed.current(doc):
                return False
        except Exception as _fw_err:
            _fw_log("swsave.py:changed-on-disk", _fw_err)
            from PySide import QtWidgets
            QtWidgets.QMessageBox.warning(
                Gui.getMainWindow(), "Save",
                "The file could not be checked. Use Save As to keep a separate copy.")
            return False
        try:
            _save_existing(doc)
        except (saveas._ReferenceRetryRequired, saveas._ReviewWrite, saveas._CutOffWrite) as error:
            from PySide import QtWidgets
            QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "Save", str(error))
            return False
        except saveas._AssemblyWrittenError as error:
            from PySide import QtWidgets
            QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "Save",
                                          "The assembly was written but its links are incomplete. "
                                          "Keep it open and check the component files.\n\n%s" % error)
            return False
        except Exception as error:
            # refs129: a file read-only on disk or held open by another program: say so (it was a Report view line)
            from PySide import QtWidgets
            QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "Save", (
                "%s could not be saved. It is read-only, or open in another program.\n\nUse Save As to save it "
                "under a different name.\n\n%s" % (__import__("os").path.basename(doc.FileName), error)))
            return False
        return True
    try:
        return _first_save(doc)
    except Exception as error:
        App.Console.PrintError("FreeCAD: Save As failed: %s\n" % error)
        return False


class SaveCommand:
    def GetResources(self):
        return {"MenuText": "Save", "ToolTip": "Saves the open file (Ctrl+S)", "Accel": "Ctrl+S",
                "Pixmap": "document-save", "CmdType": "ForEdit"}     # extapps77: also while a sketch is open

    def IsActive(self):
        return App.ActiveDocument is not None

    def Activated(self):
        try:
            save()
        except Exception as error:
            App.Console.PrintError("FreeCAD: Save failed: %s\n" % error)


class SaveAllCommand:
    """extapps78: File > Save All, on while a sketch is open as in SolidWorks (FreeCAD's Std_SaveAll is not)."""

    def GetResources(self):
        return {"MenuText": "Save All", "ToolTip": "Saves every open document that has changes.",
                "Pixmap": "document-save", "CmdType": "ForEdit"}

    def IsActive(self):
        return bool(App.listDocuments())

    def Activated(self):
        save_all()


def save_order(docs):
    """filehandling88: the documents with the ones they reference first (parts before the assemblies that use
    them), as SolidWorks' Save All writes them, so an assembly is saved with its parts already on disk."""
    docs = list(docs)
    names = {d.Name for d in docs}
    out, done = [], set()

    def visit(d, depth=0):
        if d.Name in done or depth > 40:
            return
        done.add(d.Name)
        try:
            deps = [x for x in d.getDependentDocuments() if x.Name != d.Name and x.Name in names]
        except Exception:
            deps = []
        for x in deps:
            visit(x, depth + 1)
        out.append(d)
    for d in docs:
        visit(d)
    return out


def _read_only(doc):
    try:
        from . import filecmds
        return bool(doc.FileName) and filecmds.is_read_only(doc)
    except Exception as _fw_err:
        _fw_log("swsave.py:read-only", _fw_err)
        return False


def save_all():
    """SolidWorks' Save All: every changed document (and every one never saved), parts first, without the Save
    Modified Documents box (they are all saved anyway). A cancelled Save As stops it. Returns the saved names."""
    from . import closeprompt
    saved = []
    try:
        docs = list(App.listDocuments().values())
        temporary = {id(d) for d in docs if getattr(d, "Temporary", False)}
        reviewed = closeprompt._ReviewedFiles(d for d in docs if id(d) not in temporary)
        ordered = save_order(docs)
    except Exception as error:
        App.Console.PrintError("FreeCAD: Cannot prepare Save All: %s\n" % error)
        return saved
    for doc in ordered:
        # A previous Save As can close or rebind a later document. Check
        # identity before reading even its name from a possibly stale wrapper.
        if id(doc) in temporary:
            continue
        if not reviewed.current(doc):
            break
        name = doc.Name
        try:
            if getattr(doc, "Temporary", False):
                continue
            if not _modified(doc) and doc.FileName:
                continue
            if _read_only(doc):
                # save112: a document opened read-only is left as it is (Save would refuse it with a box and stop
                # Save All); the other documents are still saved
                App.Console.PrintMessage("FreeCAD: Save All: %s was opened read-only and was not saved.\n" % doc.Label)
                continue
            if not reviewed.current(doc) or not save(doc, ask_dependents=False):
                break
            saved.append(name)
        except Exception as error:
            App.Console.PrintError("FreeCAD: Save All stopped at %s: %s\n" % (name, error))
            break
    return saved


def saved_by():
    """Who saves: FreeCAD's author name (Preferences > General > Document), else the computer's sign-in name, as
    SolidWorks' Last Saved By."""
    try:
        name = App.ParamGet("User parameter:BaseApp/Preferences/Document").GetString("prefAuthor", "")
        if name:
            return name
        import getpass
        return getpass.getuser()
    except Exception as _fw_err:
        _fw_log("swsave.py:saved-by", _fw_err)
        return ""


class _SavedBy:
    """save112: File > Properties' Last Saved By was blank: every save (Save, Save As, Save All, Pack and Go,
    a copy) writes who saved it, whichever way the file is saved."""
    def slotStartSaveDocument(self, doc, path):
        try:
            name = saved_by()
            if name and doc.LastModifiedBy != name:
                doc.LastModifiedBy = name
        except Exception as _fw_err:
            _fw_log("swsave.py:saved-by", _fw_err)


_SAVED_BY = []


def register():
    if not _SAVED_BY:
        _SAVED_BY.append(_SavedBy())
        App.addDocumentObserver(_SAVED_BY[0])
    if COMMAND not in Gui.listCommands():
        Gui.addCommand(COMMAND, SaveCommand())
    if "SWStyle_SaveAll" not in Gui.listCommands():
        Gui.addCommand("SWStyle_SaveAll", SaveAllCommand())
