# SPDX-License-Identifier: LGPL-2.1-or-later
"""The sheet picture a FreeCAD Save As .SLDDRW stores as its thumbnail (swfiles.slddrw.thumbs, OFF by default):
the sheet drawn on a white 640 x 480 image, aspect kept, as SOLIDWORKS' own PreviewPNG."""


_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


from PySide import QtCore, QtGui


def page_png(page, size=(640, 480)):
    """The page as SOLIDWORKS' thumbnail PNG, or None (no GUI, sheet not drawn)."""
    try:
        from . import drawexport
        w, h = drawexport._size(page)
        k = min(size[0] / w, size[1] / h)
        sheet = drawexport.sheet_picture(page, max(1, int(round(w * k))))
        img = QtGui.QImage(size[0], size[1], QtGui.QImage.Format_RGB32)
        img.fill(QtGui.QColor("white"))
        painter = QtGui.QPainter(img)
        painter.drawImage((size[0] - sheet.width()) // 2, (size[1] - sheet.height()) // 2, sheet)
        painter.end()
        buf = QtCore.QBuffer()
        buf.open(QtCore.QIODevice.WriteOnly)
        img.save(buf, "PNG")
        return bytes(buf.data())
    except Exception as _fw_err:
        _fw_log("drawthumb.py:page", _fw_err)
        return None
