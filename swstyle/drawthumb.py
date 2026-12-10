# SPDX-License-Identifier: LGPL-2.1-or-later
"""The sheet picture a FreeCAD Save As .SLDDRW stores as its thumbnail (swfiles.slddrw.thumbs, OFF by default):
the TechDraw page exported as SVG and drawn on a white 640 x 480 image, aspect kept, as SOLIDWORKS' own
PreviewPNG."""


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
import tempfile

from PySide import QtCore, QtGui

try:
    from PySide import QtSvg
except Exception:                       # FreeCAD 1.1 ships QtSvg in PySide; without it no thumbnail
    QtSvg = None


def svg_png(svg_bytes, size=(640, 480)):
    """PNG bytes of an SVG drawn centred on a white image of ``size``, or None."""
    if QtSvg is None:
        return None
    r = QtSvg.QSvgRenderer(QtCore.QByteArray(svg_bytes))
    if not r.isValid():
        return None
    w, h = size
    img = QtGui.QImage(w, h, QtGui.QImage.Format_RGB32)
    img.fill(QtGui.QColor("white"))
    vb = r.viewBoxF()
    sw, sh = (vb.width(), vb.height()) if vb.width() > 0 and vb.height() > 0 else (w, h)
    k = min(w / sw, h / sh)
    tw, th = sw * k, sh * k
    p = QtGui.QPainter(img)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    r.render(p, QtCore.QRectF((w - tw) / 2, (h - th) / 2, tw, th))
    p.end()
    buf = QtCore.QBuffer()
    buf.open(QtCore.QIODevice.WriteOnly)
    img.save(buf, "PNG")
    return bytes(buf.data())


def page_png(page, size=(640, 480)):
    """The page as SOLIDWORKS' thumbnail PNG, or None (no GUI, export failed)."""
    try:
        import TechDrawGui
    except Exception as _fw_err:
        _fw_log("drawthumb.py:no gui", _fw_err)
        return None
    fd, path = tempfile.mkstemp(suffix=".svg")
    os.close(fd)
    try:
        TechDrawGui.exportPageAsSvg(page, path)
        with open(path, "rb") as f:
            return svg_png(f.read(), size)
    except Exception as _fw_err:
        _fw_log("drawthumb.py:export", _fw_err)
        return None
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
