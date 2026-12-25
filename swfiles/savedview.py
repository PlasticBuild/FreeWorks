# SPDX-License-Identifier: LGPL-2.1-or-later
"""A SOLIDWORKS part or assembly opens turned the way it was saved, as in SOLIDWORKS.

Contents/Definition begins with the view: 20 bytes (versions and counts), the document's 16-byte class id (one for parts, one for
assemblies), u32 big-endian 1 or 0, and with 1 nine doubles: how the model stands in the view, a row for each of its axes (to the
right, up, to the viewer). With 0 there is no turn: the Front view. The middle and the zoom follow; they are for SOLIDWORKS's
window, so the view is fitted instead. The same in all 401 files looked at, from 2007 to 2024.
"""
import struct

import FreeCAD as App

SWITCH = "OpenInSavedView"      # Mod/FreeWorks/SolidWorksFiles, on
STREAM = "Contents/Definition"
CLASS_ID = bytes.fromhex("3da383c527ce11bfd400400513bb57")      # after its first byte: 30 a part, 36 an assembly
FRONT = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)


def of_stream(data):
    """The nine numbers, or None when the stream does not begin as described."""
    if len(data) < 112 or data[21:36] != CLASS_ID or data[36:40] not in (b"\0\0\0\0", b"\0\0\0\1"):
        return None
    if data[39] == 0:
        return FRONT
    m = struct.unpack_from("<9d", data, 40)
    rows = m[0:3], m[3:6], m[6:9]
    for i, a in enumerate(rows):
        for j, b in enumerate(rows):
            if not abs(sum(p * q for p, q in zip(a, b)) - (i == j)) < 1e-6:
                return None
    a, b, c = rows
    if a[0] * (b[1] * c[2] - b[2] * c[1]) - a[1] * (b[0] * c[2] - b[2] * c[0]) + a[2] * (b[0] * c[1] - b[1] * c[0]) < 0:
        return None         # a mirror image
    return m


def read(path):
    from .sldasm import container
    with open(path, "rb") as f:
        return of_stream(container.parse(f.read()).get(STREAM) or b"")


def turn(doc, path):
    """Turn the document's view as the file was saved. False: the view stays as it is."""
    from . import params
    if not App.GuiUp or not params().GetBool(SWITCH, True):
        return False
    try:
        import FreeCADGui as Gui
        m = read(path)
        views = Gui.getDocument(doc.Name).mdiViewsOfType("Gui::View3DInventor") if m else []
        if not views:
            return False
        q = App.Rotation(App.Matrix(m[0], m[1], m[2], 0, m[3], m[4], m[5], 0, m[6], m[7], m[8], 0, 0, 0, 0, 1)).Q
        for view in views:
            view.getCameraNode().orientation.setValue(*q)
        return True
    except Exception as err:
        App.Console.PrintLog("FreeCAD files: the saved view was not read (%s)\n" % err)
        return False
