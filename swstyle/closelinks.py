# SPDX-License-Identifier: LGPL-2.1-or-later
"""FreeWorks: closing a part no longer crashes FreeCAD after Cancel in a drawing of it.

FreeCAD 26.3, with no add-ons: a list of links into another file (the source of a drawing view) that a Cancel or a
removed property has put away is not gone at once. It waits until the next change of any property. When the file it
points to is closed before that, the first link FreeCAD lets go is such a change: the waiting ones disappear while
FreeCAD goes through its list of them, and it goes on with one that no longer exists. So something is changed first,
in the file that is closing: nobody reads or saves it any more."""

import FreeCAD as App

_INSTALLED = []


class _Observer:
    def slotDeletedDocument(self, doc):         # comes before FreeCAD lets go of the links into the file
        try:
            if len(App.listDocuments()) > 1:
                doc.Comment = doc.Comment + " "
        except Exception as error:
            App.Console.PrintLog("FreeCAD: links into %s before it closes: %s\n" % (doc.Name, error))


def install():
    from . import fcprobe
    if not _INSTALLED and not fcprobe.cured("closelinks"):
        _INSTALLED.append(_Observer())
        App.addDocumentObserver(_INSTALLED[0])
