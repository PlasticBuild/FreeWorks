# SPDX-License-Identifier: LGPL-2.1-or-later
"""TIF, JPG and PNG files: how a picture of a model or a drawing sheet is written (System Options > Export >
TIF/JPG/PNG): without its background, the TIF compression, the JPEG quality, the size on paper."""
import os

from PySide import QtGui

NO_BACKGROUND = "ImageNoBackground"
TIF_COMPRESSION = "TIFCompression"
TIF_DEFAULT = "LZW"
JPEG_QUALITY = "JPEGQuality"
JPEG_DEFAULT = 90
PAPER_WIDTH, PAPER_HEIGHT = "ImagePaperWidth", "ImagePaperHeight"
USER_PAPER = "User defined"
USER_SIZE = (279.4, 215.9)      # mm, until another size is typed
LARGEST = 14000                 # pixels: the longer side of a picture at most
# name, its name in the writer (Pillow, over libtiff)
TIF_KINDS = (("None", None), ("Packbits", "packbits"), ("LZW", "tiff_lzw"), ("Group 4 Fax", "group4"))


def _pillow():
    try:
        from PIL import Image, features
        return Image if features.check("libtiff") else None
    except ImportError:
        return None


def tif_choices():
    """What this FreeCAD can write: without Pillow, Qt's own two."""
    return [n for n, _k in TIF_KINDS] if _pillow() is not None else ["None", "LZW"]


def is_tif(path):
    return path.lower().endswith((".tif", ".tiff"))


def is_clear(st, path):
    """True when the picture is written with nothing behind the model. JPG and black and white have no see-through
    pixels: white is behind the model there."""
    return bool(st.get("no_background")) and st.get("type") != "Black and White" and (
        is_tif(path) or path.lower().endswith(".png"))


def pixels(width, height, dpi):
    """(width, height, dots per inch) of the picture of a paper in mm. A picture that would be too large keeps its
    shape and gets fewer dots per inch."""
    dpi = max(50, min(1200, dpi))
    dpi *= min(1.0, LARGEST / (max(width, height) / 25.4 * dpi))
    return max(1, round(width / 25.4 * dpi)), max(1, round(height / 25.4 * dpi)), dpi


def read(path):
    """The picture in a file of our own. Qt refuses one of more than 256 MB (A3 at 600 dots per inch) by itself."""
    reader = QtGui.QImageReader
    limit = reader.allocationLimit()
    reader.setAllocationLimit(0)
    try:
        return QtGui.QImage(path)
    finally:
        reader.setAllocationLimit(limit)


def between(white, black):
    """The picture without its paper, from the same one on white and on black paper."""
    import numpy as np
    if white.isNull() or black.isNull() or white.size() != black.size():
        raise RuntimeError("the picture could not be made")
    out, black = white.convertToFormat(QtGui.QImage.Format_ARGB32), black.convertToFormat(QtGui.QImage.Format_RGB32)
    shape = out.height(), out.width(), 4
    lit, dark = np.frombuffer(out.bits(), np.uint8).reshape(shape), np.frombuffer(black.constBits(), np.uint8).reshape(shape)
    for row in range(0, shape[0], 256):         # a large picture piece by piece
        on_white, on_black = (rows[row:row + 256, :, :3].astype(np.float32) for rows in (lit, dark))
        opaque = 255 - (on_white - on_black).mean(axis=2)
        opaque[opaque > 252] = 255              # what several see-through layers lose by rounding
        opaque[opaque < 3] = 0
        colour = on_black * (255 / np.maximum(opaque, 1))[:, :, None]
        lit[row:row + 256, :, :3] = np.clip(np.rint(colour), 0, 255)
        lit[row:row + 256, :, 3] = np.clip(np.rint(opaque), 0, 255)
    return out


def toned(image, kind):
    """The picture in the Image type picked; what is see-through stays so in gray."""
    from PySide import QtCore
    if kind == "Grayscale":
        gray = image.convertToFormat(QtGui.QImage.Format_Grayscale8)
        if image.hasAlphaChannel():
            alpha, gray = image.convertToFormat(QtGui.QImage.Format_Alpha8), gray.convertToFormat(QtGui.QImage.Format_ARGB32)
            gray.setAlphaChannel(alpha)
        return gray
    if kind == "Black and White":
        return image.convertToFormat(QtGui.QImage.Format_Mono, QtCore.Qt.ThresholdDither)
    return image


def write(image, path, st, dpi=None):
    """image, a QImage, to a TIF, JPG or PNG file with the options in st (saveas.image_settings). dpi: noted in the
    file, so it prints at its size."""
    if dpi:
        image.setDotsPerMeterX(round(dpi / 0.0254))
        image.setDotsPerMeterY(round(dpi / 0.0254))
    if is_tif(path):
        done = _tif(image, path, st.get("tif", TIF_DEFAULT), dpi)
    elif path.lower().endswith((".jpg", ".jpeg")):
        done = image.save(path, "JPG", max(1, min(100, st.get("jpeg", JPEG_DEFAULT))))
    else:
        done = image.save(path)
    if not done:
        raise RuntimeError("the picture could not be written")


def _tif(image, path, kind, dpi):
    pillow = _pillow()
    if pillow is None:
        writer = QtGui.QImageWriter(path, b"tiff")
        writer.setCompression(0 if kind == "None" else 1)       # 1: LZW
        return writer.write(image)
    Q = QtGui.QImage
    if image.format() == Q.Format_Mono:
        mode, raw = "1", "1"
        if image.color(0) != QtGui.QColor("black").rgba():      # a picture may say that 0 is white
            raw = "1;I"
    elif image.format() == Q.Format_Grayscale8:
        mode = raw = "L"
    elif image.hasAlphaChannel():
        image, mode, raw = image.convertToFormat(Q.Format_RGBA8888), "RGBA", "RGBA"
    else:
        image, mode, raw = image.convertToFormat(Q.Format_RGB888), "RGB", "RGB"
    picture = pillow.frombuffer(mode, (image.width(), image.height()), bytes(image.constBits()), "raw", raw,
                                image.bytesPerLine(), 1)
    how = dict(TIF_KINDS).get(kind, "tiff_lzw")
    if how == "group4" and mode != "1":
        how = "tiff_lzw"        # the fax compression is for black and white alone
    extra = {"dpi": (dpi, dpi)} if dpi else {}
    picture.save(path, "TIFF", compression=how, **extra)
    return os.path.getsize(path) > 0
