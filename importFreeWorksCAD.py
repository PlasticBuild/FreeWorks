# SPDX-License-Identifier: LGPL-2.1-or-later
"""FreeCAD's File > Open / Import / Export entry for the formats FreeWorks adds
(registered in Init.py): SolidWorks parts and assemblies, Parasolid, and other CAD programs'
files through cadmpeg. The work is in the swfiles package."""
import os

import FreeCAD as App

SW = (".sldprt", ".x_t", ".x_b", ".xmt_txt", ".xmt_bin")
SEPARATE = (".slddrw", ".drwdot", ".asmdot", ".prtdot")      # always open as a document of their own

# opennest r1: one open at a time. Opening a drawing waits for its views (drwwait) and so runs Qt's event loop;
# an open that arrives then (a timer, a file forwarded by a second FreeCAD, a drop) ran inside the first one, and
# File > Open's loop named the wrong document after the file. It is queued now and opened, through File > Open,
# when the first one is done. open() returns QUEUED for it (saveas: nothing to name, nothing to say).
# Switch Mod/FreeWorks/SolidWorksFiles OpenOneAtATime (on). Dropping a drawing (or a template) on a part window
# called insert(), which refused it ("Open the drawing as a separate document"), so nothing opened: it is opened
# through File > Open as its own document now. Switch DropOpensSeparate (on).
QUEUED = type("Queued", (), {"__repr__": lambda self: "<opened later: another file is opening>",
                             "__bool__": lambda self: False})()
_BUSY = [0]
_PARAMS = "User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles"


def _switch(name):
    try:
        return App.ParamGet(_PARAMS).GetBool(name, True)
    except Exception:
        return True


def _later(filename, configuration=None, wait=200):
    """Opens filename through File > Open once no other file is opening (checked again every `wait` ms)."""
    from PySide import QtCore

    def go():
        if _BUSY[0]:
            QtCore.QTimer.singleShot(wait, go)
            return
        try:
            _open_route(filename, configuration)
        except Exception as exc:
            App.Console.PrintError("FreeCAD: %s not opened: %s\n" % (filename, exc))
    QtCore.QTimer.singleShot(wait, go)


def _open_route(filename, configuration=None):
    """File > Open's own route (names the document, Recent Documents, says why a file did not open)."""
    try:
        from swstyle import saveas
        opener = saveas.open_files          # asmldr wraps it: paths only
    except Exception:
        opener = None
    if opener is not None:
        if configuration:
            try:        # the configuration picked for it, as File > Open's box hands it on
                saveas._PENDING[os.path.normcase(os.path.abspath(filename))] = (configuration, None, False)
            except Exception:
                pass
        return opener([filename])
    doc = open(filename, configuration=configuration)
    if doc is not None and doc is not QUEUED:
        doc.Label = os.path.splitext(os.path.basename(filename))[0]
    return doc


def _open_into(filename, doc, configuration=None):
    from swfiles import cadconv, native_supporting
    if not filename:
        raise ValueError("no file given")
    ext = os.path.splitext(filename)[1].lower()
    fresh = doc is None
    if ext == ".slddrw":
        if doc is not None:
            raise ValueError("Open the drawing as a separate document")
        from swfiles.slddrw import fcbridge
        doc = fcbridge.open_any(filename)
    elif ext == ".drwdot":
        if doc is not None:
            raise ValueError("Open the drawing template as a separate document")
        from swfiles import native_empty_drawing
        doc = native_empty_drawing.open_template(filename)
    elif ext == ".asmdot":
        if doc is not None:
            raise ValueError("Open the assembly template as a separate document")
        from swfiles import assembly
        doc = assembly.open_assembly_template(filename)
    elif ext == ".prtdot":
        if doc is not None:
            raise ValueError("Open the part template as a separate document")
        from swfiles import native_part_template
        doc = native_part_template.open_template(filename)
    elif ext[1:] in native_supporting.FORMATS:
        if doc is not None:
            raise ValueError("Open this supporting format as a separate document")
        doc = native_supporting.open_document(filename)
    elif ext == ".sldasm":
        from swfiles import assembly
        doc = assembly.open_assembly(filename, doc, configuration=configuration)
    elif ext in SW:
        from swfiles import part
        doc, _how = part.open_part(filename, doc, configuration=configuration, notify=True)
    elif ext in cadconv.OPEN:
        doc = cadconv.open_file(filename, doc)
    else:
        raise ValueError("FreeCAD cannot open %s files" % ext)
    if App.GuiUp:
        from swstyle import viewpixel
        if fresh and ext in (".sldprt", ".sldasm"):
            from swfiles import savedview
            savedview.turn(doc, filename)
        viewpixel.fit_active()
    return doc


def open(filename, *, configuration=None):
    """File > Open: a new document named after the file. While another file is opening (GUI): queued, QUEUED."""
    if _BUSY[0] and App.GuiUp and _switch("OpenOneAtATime"):
        App.Console.PrintLog("FreeCAD: %s opens when the file opening now is done\n" % filename)
        _later(filename, configuration)
        return QUEUED
    _BUSY[0] += 1
    try:
        return _open_into(filename, None, configuration)
    except Exception as exc:
        from swfiles import tell
        tell("Could not open %s:\n\n%s" % (os.path.basename(filename or ""), exc), icon="warning")
        raise
    finally:
        _BUSY[0] -= 1


def _separate(filename):
    ext = os.path.splitext(filename or "")[1].lower()
    if ext in SEPARATE:
        return True
    try:
        from swfiles import native_supporting
        return ext[1:] in native_supporting.FORMATS
    except Exception:
        return False


def insert(filename, docname):
    """File > Import: into an existing document. A drawing or template dropped on a window (GUI): opened as its
    own document through File > Open (opennest r1), after FreeCAD's drop is done."""
    if App.GuiUp and _separate(filename) and _switch("DropOpensSeparate"):
        App.Console.PrintLog("FreeCAD: %s opens as its own document\n" % filename)
        _later(filename, wait=50)
        return None
    try:
        doc = App.getDocument(docname)
    except NameError:
        doc = App.newDocument(docname)
    App.setActiveDocument(doc.Name)
    return _open_into(filename, doc)


def export(objs, filename):
    """File > Export / Save As with a SolidWorks or cadmpeg type."""
    from swfiles import save
    save.export(objs, filename)
