# SPDX-License-Identifier: LGPL-2.1-or-later
"""A copied object gets its own copy of the file kept inside the document.

A sheet's template, a picture and a hatch pattern are files that FreeCAD keeps with the open document. FreeCAD 26.3 gives a
copy the same file as its original: once the copy is gone for good (Paste Sheet undone and something else done, a pasted
sheet deleted), the file is deleted and the original can no longer be saved. A copy from another document with a file of the
same name shows the file already here instead of its own.
FreeCAD says that the property changed before it writes the copy's file: the copy gets another file name then.
"""

import os
import shutil
import stat
import tempfile

import FreeCAD as App

KIND = "App::PropertyFileIncluded"
NAMES = ("PageResult", "ImageFile", "ImageIncluded", "SvgIncluded", "PatIncluded", "SymbolIncluded", "File", "Embedded")


def shared(o, prop, path):
    """Another object of the document keeps the same file."""
    for other in o.Document.Objects:
        for p in NAMES:
            if getattr(other, p, None) == path and (other is not o or p != prop) and other.getTypeIdOfProperty(p) == KIND:
                return True
    return False


def free_name(path):
    folder, name = os.path.split(path)
    stem, ext = os.path.splitext(name)
    n = 1
    while os.path.exists(os.path.join(folder, "%s_%d%s" % (stem, n, ext))):
        n += 1
    return "%s_%d%s" % (stem, n, ext)


def separate(o, prop):
    """o gets its own file for prop. Setting it takes the old file away, so the shared one is renamed meanwhile."""
    path = getattr(o, prop)
    folder = tempfile.mkdtemp(prefix="fwfile")
    try:
        copy = shutil.copy(path, folder)
        name = free_name(path)
        os.rename(path, path + ".keep")
        try:
            setattr(o, prop, (copy, name))
        finally:
            os.rename(path + ".keep", path)
        os.chmod(getattr(o, prop), stat.S_IREAD | stat.S_IWRITE)      # FreeCAD writes the copy's own content into it next
    finally:
        shutil.rmtree(folder, ignore_errors=True)


class _Observer:
    def __init__(self):
        self.busy = False

    def slotChangedObject(self, o, prop):
        if prop not in NAMES or self.busy:
            return
        self.busy = True
        try:
            if o.getTypeIdOfProperty(prop) != KIND or o.Document.Transacting:
                return
            path = getattr(o, prop)
            if path and os.path.exists(path) and shared(o, prop, path):
                separate(o, prop)
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: the copy of %s shares its file: %s\n" % (o.Label, error))
        finally:
            self.busy = False


_INSTALLED = []


def install():
    if not _INSTALLED:
        _INSTALLED.append(_Observer())
        App.addDocumentObserver(_INSTALLED[0])
