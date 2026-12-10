# SPDX-License-Identifier: LGPL-2.1-or-later
"""FreeCAD's File > Open / Import / Export entry for the formats FreeWorks adds
(registered in Init.py): SolidWorks parts and assemblies, Parasolid, and other CAD programs'
files through cadmpeg. The work is in the swfiles package."""
import os

import FreeCAD as App

SW = (".sldprt", ".x_t", ".x_b", ".xmt_txt", ".xmt_bin")


def _open_into(filename, doc, configuration=None):
    from swfiles import cadconv, native_supporting
    if not filename:
        raise ValueError("no file given")
    ext = os.path.splitext(filename)[1].lower()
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
        import FreeCADGui as Gui
        Gui.SendMsgToActiveView("ViewFit")
    return doc


def open(filename, *, configuration=None):
    """File > Open: a new document named after the file."""
    try:
        return _open_into(filename, None, configuration)
    except Exception as exc:
        from swfiles import tell
        tell("Could not open %s:\n\n%s" % (os.path.basename(filename or ""), exc), icon="warning")
        raise


def insert(filename, docname):
    """File > Import: into an existing document."""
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
