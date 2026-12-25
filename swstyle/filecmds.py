# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' File menu commands that FreeCAD has no match for: Page Setup, Print Preview, Print
(SolidWorks' own Print box), Print3D, Pack and Go, Send To, Find References, Open Drawing and\nBrowse Recent Folders.

Print draws the active view on the printer as SolidWorks prints a part: the model, scaled to fit
the page inside the margins, in the orientation set in Page Setup. FreeCAD's own Print box is Qt's,
and stock FreeCAD on Windows ships without Qt's printer plugin: Qt then says "Cannot be used on
non-native printers" and no box opens (run27). So the printers come from Windows itself
(winspool, read with ctypes) and the page is drawn through GDI; with Qt's plugin present the
same box prints through Qt instead. "Save as PDF" is always in the list and needs no printer. "Microsoft Print to PDF" and "Print to file" write the file
named in a Save box, as SolidWorks does.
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

import ctypes
import os
import shutil
import sys
import tempfile
import zipfile
from collections import namedtuple

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets

from . import paths

Qt = QtCore.Qt
PAGE = "PageSetup"          # addon parameter group for Page Setup


# ------------------------------------------------------------------ page setup values

def _fw_unsplit(objs):
    """objs with a drawing view's model parts read back as their model (drawviews.unsplit; Drawings land151)."""
    try:
        from . import drawviews as DV
        return DV.unsplit(list(objs or []))
    except Exception:
        return list(objs or [])

def _page():
    return paths.params().GetGroup(PAGE)


def _doc_has_page_setup(doc=None):
    doc = doc or App.ActiveDocument
    try:
        return bool(doc is not None and doc.Meta.get("SWPageSetup", ""))
    except Exception:
        return False


def _doc_page_settings(doc=None):
    """The document's own Page Setup (Use this document settings), or None."""
    doc = doc or App.ActiveDocument
    try:
        text = doc.Meta.get("SWPageSetup", "") if doc is not None else ""
        if not text:
            return None
        landscape, paper, fit, scale, color, margins = text.split("|")
        # fh229: accept() writes the ticks with %d ("1"/"0"); "True" is read too (older files)
        return {"landscape": landscape in ("1", "True"), "paper": paper, "fit": fit in ("1", "True"), "scale": int(scale),
                "color": color, "margins": [float(m) for m in margins.split(",")]}
    except Exception:
        return None


PRINTER_MARGINS = [0.25, 0.25, 0.25, 0.25]     # fh229: Use printer's margins (in)


def page_settings(own_margins=False):
    """Page Setup's values; margins are the printer's while Margins > Use printer's margins is ticked
    (own_margins=True gives the typed ones, for the Margins box)."""
    s = _page_values()
    if not own_margins and printer_margins():
        s["margins"] = list(PRINTER_MARGINS)
    return s


def printer_margins():
    """Use printer's margins: on until margins are typed (margins typed in Page Setup before fh229 stay used)."""
    g = _page()
    typed = any(g.GetFloat(k, -1.0) >= 0 for k in ("MarginTop", "MarginBottom", "MarginLeft", "MarginRight"))
    own = _doc_page_settings()
    typed = typed or (own is not None and own["margins"] != PRINTER_MARGINS)
    return g.GetBool("PrinterMargins", not typed)


def _page_values():
    own = _doc_page_settings()
    if own is not None:
        return own
    g = _page()
    return {
        "landscape": g.GetBool("Landscape", True),
        "paper": g.GetString("Paper", "Letter"),
        "fit": g.GetBool("ScaleToFit", True),
        "scale": g.GetInt("Scale", 100),
        "color": g.GetString("Color", "Automatic"),
        "margins": [g.GetFloat(k, 0.25) for k in ("MarginTop", "MarginBottom", "MarginLeft", "MarginRight")],
    }


PAPERS = ("Letter", "Legal", "Tabloid", "A4", "A3", "A5")
COLORS = ("Automatic", "Color / Gray scale", "Black and white")


def _doc_title():
    doc = App.ActiveDocument
    return doc.Label if doc is not None else ""


def _row(layout, label, widget):
    h = QtWidgets.QHBoxLayout()
    h.addWidget(QtWidgets.QLabel(label))
    h.addWidget(widget, 1)
    layout.addLayout(h)
    return widget


def _is_drawing(doc=None):
    doc = doc or App.ActiveDocument
    try:
        return doc is not None and any(o.isDerivedFrom("TechDraw::DrawPage") for o in doc.Objects)
    except Exception:
        return False


class PageSetupDialog(QtWidgets.QDialog):
    """SolidWorks' Page Setup: Resolution and scale, Paper, Orientation, Drawing color."""

    def __init__(self, parent=None):
        super().__init__(parent or Gui.getMainWindow())
        self.setObjectName("SWStyle_PageSetup")
        self.setWindowTitle("Page Setup")
        s = page_settings(own_margins=True)
        lay = QtWidgets.QVBoxLayout(self)
        # SolidWorks: the settings used are the system's (Tools > Options > Document Properties) or this
        # document's own; the document's are kept in the document
        self.use_system = QtWidgets.QRadioButton("Use system settings")
        self.use_system.setObjectName("SWStyle_PageSetupSystem")
        self.use_document = QtWidgets.QRadioButton("Use this document's settings")
        self.use_document.setObjectName("SWStyle_PageSetupDocument")
        (self.use_document if _doc_has_page_setup() else self.use_system).setChecked(True)
        lay.addWidget(self.use_system)
        lay.addWidget(self.use_document)

        res = QtWidgets.QGroupBox("Resolution and scale")
        rl = QtWidgets.QVBoxLayout(res)
        self.fit = QtWidgets.QRadioButton("Scale to fit")
        self.scaled = QtWidgets.QRadioButton("Scale:")
        self.scale = QtWidgets.QSpinBox()
        self.scale.setRange(1, 1000)
        self.scale.setSuffix(" %")
        self.scale.setValue(s["scale"])
        (self.fit if s["fit"] else self.scaled).setChecked(True)
        rl.addWidget(self.fit)
        h = QtWidgets.QHBoxLayout()
        h.addWidget(self.scaled)
        h.addWidget(self.scale)
        h.addStretch(1)
        rl.addLayout(h)
        lay.addWidget(res)

        paper = QtWidgets.QGroupBox("Paper")
        pl = QtWidgets.QVBoxLayout(paper)
        self.paper = _row(pl, "Size:", QtWidgets.QComboBox())
        self.paper.addItems(PAPERS)
        if s["paper"] in PAPERS:
            self.paper.setCurrentText(s["paper"])
        lay.addWidget(paper)

        orient = QtWidgets.QGroupBox("Orientation")
        ol = QtWidgets.QHBoxLayout(orient)
        self.portrait = QtWidgets.QRadioButton("Portrait")
        self.landscape = QtWidgets.QRadioButton("Landscape")
        (self.landscape if s["landscape"] else self.portrait).setChecked(True)
        ol.addWidget(self.portrait)
        ol.addWidget(self.landscape)
        lay.addWidget(orient)

        colour = QtWidgets.QGroupBox("Drawing color")
        cl = QtWidgets.QVBoxLayout(colour)
        self.colours = []
        for name in COLORS:
            b = QtWidgets.QRadioButton(name)
            b.setChecked(name == s["color"])
            cl.addWidget(b)
            self.colours.append(b)
        lay.addWidget(colour)

        # fh229: SolidWorks' Page Setup has no margins; they are in Print > Margins... (MarginsDialog)
        self.margin_values = list(s["margins"])

        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
                                        | QtWidgets.QDialogButtonBox.Help)       # filemenu-1119: SW's Help
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        bb.helpRequested.connect(self._help)
        lay.addWidget(bb)

    def _help(self):
        try:
            from . import helpmenu
            from . import helpguide
            if helpguide.show_topic("page setup") is None:
                helpmenu.show("home", search="page setup")
        except Exception as _fw_err:
            _fw_log("filecmds.py:pagesetup_help", _fw_err)

    def accept(self):
        g = _page()
        doc = App.ActiveDocument
        if doc is not None:
            meta = dict(doc.Meta)
            if self.use_document.isChecked():
                meta["SWPageSetup"] = "%d|%s|%d|%d|%s|%s" % (
                    self.landscape.isChecked(), self.paper.currentText(), self.fit.isChecked(), self.scale.value(),
                    next((b.text() for b in self.colours if b.isChecked()), "Automatic"),
                    ",".join("%.2f" % v for v in self.margin_values))
                doc.Meta = meta
                super().accept()        # fh229: this document's settings leave the system settings as they are
                return
            meta.pop("SWPageSetup", None)
            doc.Meta = meta
        g.SetBool("Landscape", self.landscape.isChecked())
        g.SetString("Paper", self.paper.currentText())
        g.SetBool("ScaleToFit", self.fit.isChecked())
        g.SetInt("Scale", self.scale.value())
        g.SetString("Color", next((b.text() for b in self.colours if b.isChecked()), "Automatic"))
        super().accept()


class MarginsDialog(QtWidgets.QDialog):
    """fh229: SolidWorks' Margins box (Print > Margins...): Use printer's margins, or Top, Bottom, Left, Right."""

    def __init__(self, parent=None):
        super().__init__(parent or Gui.getMainWindow())
        self.setObjectName("SWStyle_PrintMarginsBox")
        self.setWindowTitle("Margins")
        lay = QtWidgets.QVBoxLayout(self)
        g = _page()
        self.use_printer = QtWidgets.QCheckBox("Use printer's margins")
        self.use_printer.setObjectName("SWStyle_MarginsUsePrinter")
        self.use_printer.setChecked(printer_margins())
        lay.addWidget(self.use_printer)
        form = QtWidgets.QFormLayout()
        self.boxes = []
        for name, value in zip(("Top:", "Bottom:", "Left:", "Right:"), page_settings(own_margins=True)["margins"]):
            box = QtWidgets.QDoubleSpinBox()
            box.setObjectName("SWStyle_Margins" + name[:-1])
            box.setRange(0.0, 5.0)
            box.setDecimals(2)
            box.setSingleStep(0.05)
            box.setSuffix(" in")
            box.setValue(value)
            # typing a margin takes the tick off, so no field is greyed (NO DEAD CONTROLS)
            box.valueChanged.connect(lambda _v: self.use_printer.setChecked(False))
            form.addRow(name, box)
            self.boxes.append(box)
        lay.addLayout(form)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def accept(self):
        g = _page()
        g.SetBool("PrinterMargins", self.use_printer.isChecked())
        values = [b.value() for b in self.boxes]
        doc = App.ActiveDocument
        own = _doc_page_settings(doc)
        if own is not None:
            meta = dict(doc.Meta)
            parts = meta["SWPageSetup"].split("|")
            parts[5] = ",".join("%.2f" % v for v in values)
            meta["SWPageSetup"] = "|".join(parts)
            doc.Meta = meta
        else:
            for key, v in zip(("MarginTop", "MarginBottom", "MarginLeft", "MarginRight"), values):
                g.SetFloat(key, v)
        super().accept()


# ------------------------------------------------------------------ printers
def _qt_printers():
    try:
        from PySide import QtPrintSupport
    except ImportError:
        try:
            from PySide6 import QtPrintSupport
        except ImportError:
            return []
    try:
        return list(QtPrintSupport.QPrinterInfo.availablePrinterNames())
    except Exception:
        return []


def _win_printers():
    """(names, default) from winspool, without pywin32."""
    if sys.platform != "win32":
        return [], ""
    try:
        from ctypes import wintypes
        winspool = ctypes.WinDLL("winspool.drv")
        flags = 2 | 4           # PRINTER_ENUM_LOCAL | PRINTER_ENUM_CONNECTIONS
        needed, count = wintypes.DWORD(), wintypes.DWORD()
        winspool.EnumPrintersW(flags, None, 4, None, 0, ctypes.byref(needed), ctypes.byref(count))
        buf = (ctypes.c_byte * max(needed.value, 1))()
        if not winspool.EnumPrintersW(flags, None, 4, buf, needed, ctypes.byref(needed), ctypes.byref(count)):
            return [], ""

        class PRINTER_INFO_4(ctypes.Structure):
            _fields_ = [("pPrinterName", wintypes.LPWSTR), ("pServerName", wintypes.LPWSTR),
                        ("Attributes", wintypes.DWORD)]
        info = ctypes.cast(buf, ctypes.POINTER(PRINTER_INFO_4))
        names = [info[i].pPrinterName for i in range(count.value)]
        size = wintypes.DWORD(0)
        winspool.GetDefaultPrinterW(None, ctypes.byref(size))
        default = ""
        if size.value:
            text = ctypes.create_unicode_buffer(size.value)
            if winspool.GetDefaultPrinterW(text, ctypes.byref(size)):
                default = text.value
        return names, default
    except Exception as error:
        App.Console.PrintLog("FreeCAD: printers not read: %s\n" % error)
        return [], ""


SAVE_PDF = "Save as PDF"     # FreeWorks' own entry: writes the page with Qt, needs no printer


def printers():
    """(names, default, backend): Qt's printers when Qt has its plugin, else Windows'. "Save as PDF"
    is always last, so Print works with no printer at all (our PC runs without the Print
    Spooler: Windows lists no printer, not even Microsoft Print to PDF)."""
    names = _qt_printers()
    if names:
        try:
            from PySide import QtPrintSupport
        except ImportError:
            from PySide6 import QtPrintSupport
        default = QtPrintSupport.QPrinterInfo.defaultPrinterName()
        return names + [SAVE_PDF], default, "qt"
    names, default = _win_printers()
    return names + [SAVE_PDF], default or ("" if names else SAVE_PDF), "gdi"


def spooler_running():
    return bool(_qt_printers() or _win_printers()[0])


def _is_pdf(name):
    return "pdf" in name.lower()


def print_pdf(target):
    """The page as a PDF file through Qt's QPdfWriter (no printer, no spooler)."""
    s = page_settings()
    writer = QtGui.QPdfWriter(target)
    writer.setTitle(_doc_title())
    writer.setCreator("FreeCAD")
    ids = getattr(QtGui.QPageSize, "PageSizeId", QtGui.QPageSize)
    orient = getattr(QtGui.QPageLayout, "Orientation", QtGui.QPageLayout)
    paper = getattr(ids, s["paper"], None) or ids.Letter
    writer.setPageSize(QtGui.QPageSize(paper))
    writer.setPageOrientation(orient.Landscape if s["landscape"] else orient.Portrait)
    writer.setPageMargins(QtCore.QMarginsF(0, 0, 0, 0))
    writer.setResolution(300)
    painter = QtGui.QPainter(writer)
    try:
        # fh229: the same page as Print Preview and the printers (header, footer, Selection..., Scale...)
        area = painter.viewport()
        sheet = compose_page(area.width(), area.height(), 300, 300)
        painter.drawImage(QtCore.QRect(0, 0, area.width(), area.height()), sheet)
    finally:
        painter.end()
    return os.path.isfile(target)


# ------------------------------------------------------------------ the page picture
def view_image(width, height):
    """The active 3D view drawn at width x height pixels (white background, as SolidWorks prints)."""
    view = Gui.ActiveDocument.ActiveView
    fd, path = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    try:
        from . import printextras
        background = "Current" if printextras.print_background() else "White"
        # fh202: the SolidWorks scene behind the model (scenebg) is a part of the scene, so "White" left it in:
        # the page printed the dark scene. Without Print background it is taken out while the picture is made
        taken = [] if background == "Current" else _take_scene(view)
        try:
            from . import viewpicture
            viewpicture.save(view, path, int(width), int(height), background)
        finally:
            _put_scene(view, taken)
        image = QtGui.QImage(path)
    finally:
        try:
            os.remove(path)
        except OSError as _fw_err:
            _fw_log("filecmds.py:338", _fw_err)
    if page_settings()["color"] == "Black and white":
        image = image.convertToFormat(QtGui.QImage.Format_Grayscale8)
    return image.convertToFormat(QtGui.QImage.Format_RGB32)


def _take_scene(view):
    """fh202: the scene background nodes (scenebg) out of the view's scene: [(index, node)] to put back."""
    out = []
    try:
        from . import scenebg
        names = (scenebg.NAME, scenebg.PHOTO_NAME)
        root = view.getSceneGraph()
        for i in range(root.getNumChildren() - 1, -1, -1):
            node = root.getChild(i)
            if node.getName().getString() in names:
                node.ref()
                root.removeChild(i)
                out.append((i, node))
    except Exception as _fw_err:
        _fw_log("filecmds.py:take_scene", _fw_err)
    return out[::-1]


def _put_scene(view, taken):
    try:
        root = view.getSceneGraph()
        for i, node in taken:
            root.insertChild(node, min(i, root.getNumChildren()))
            node.unref()
    except Exception as _fw_err:
        _fw_log("filecmds.py:put_scene", _fw_err)


def _fit(area_w, area_h, image_w, image_h, scale):
    k = min(area_w / float(image_w), area_h / float(image_h)) * scale
    return int(image_w * k), int(image_h * k)


def _layout(page_w, page_h, dpi_x, dpi_y):
    """(x, y, w, h) of the picture on the page in device pixels, from Page Setup."""
    s = page_settings()
    top, bottom, left, right = s["margins"]
    x0, y0 = int(left * dpi_x), int(top * dpi_y)
    area_w = max(page_w - int((left + right) * dpi_x), 1)
    area_h = max(page_h - int((top + bottom) * dpi_y), 1)
    if s["fit"]:
        return x0, y0, area_w, area_h
    k = s["scale"] / 100.0
    return x0, y0, int(area_w * k), int(area_h * k)


def print_qt(name, copies, to_file):
    try:
        from PySide import QtPrintSupport
    except ImportError:
        from PySide6 import QtPrintSupport
    printer = QtPrintSupport.QPrinter(QtPrintSupport.QPrinter.HighResolution)
    printer.setPrinterName(name)
    printer.setCopyCount(copies)
    printer.setDocName(_doc_title())
    s = page_settings()
    printer.setPageOrientation(QtGui.QPageLayout.Landscape if s["landscape"] else QtGui.QPageLayout.Portrait)
    if to_file:
        printer.setOutputFileName(to_file)
    page = printer.pageRect(QtPrintSupport.QPrinter.DevicePixel)
    pw, ph = int(page.width()), int(page.height())
    sheet = compose_page(pw, ph, printer.resolution(), printer.resolution())
    painter = QtGui.QPainter(printer)
    painter.drawImage(QtCore.QRect(0, 0, pw, ph), sheet)
    painter.end()
    return True


def compose_page(page_w, page_h, dpi_x, dpi_y, page=1, pages=1):
    """The whole page as an image: the view inside the margins, the header and the footer (printextras)."""
    from . import printextras
    k = min(1.0, 3000.0 / max(page_w, page_h, 1))
    pw, ph = max(1, int(page_w * k)), max(1, int(page_h * k))
    x, y, w, h = _layout(pw, ph, dpi_x * k, dpi_y * k)
    sheet = QtGui.QImage(pw, ph, QtGui.QImage.Format_RGB32)
    sheet.fill(QtGui.QColor("white"))
    image = view_image(max(w, 1), max(h, 1))
    return printextras.compose(sheet, image, x, y, w, h, dpi_x * k, page_settings()["fit"], page, pages)


def print_gdi(name, copies, to_file):
    """Print the view through Windows GDI (no Qt printer plugin needed)."""
    from ctypes import wintypes
    gdi, winspool = ctypes.WinDLL("gdi32"), ctypes.WinDLL("winspool.drv")
    gdi.CreateDCW.restype = wintypes.HDC
    gdi.CreateDCW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_void_p]

    # the printer's DEVMODE with Page Setup's orientation and copies
    hprinter = wintypes.HANDLE()
    devmode = None
    if winspool.OpenPrinterW(name, ctypes.byref(hprinter), None):
        try:
            winspool.DocumentPropertiesW.argtypes = [wintypes.HWND, wintypes.HANDLE, wintypes.LPWSTR,
                                                     ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD]
            size = winspool.DocumentPropertiesW(None, hprinter, name, None, None, 0)
            if size > 0:
                devmode = (ctypes.c_byte * size)()
                if winspool.DocumentPropertiesW(None, hprinter, name, devmode, None, 2) >= 0:   # DM_OUT_BUFFER
                    # DEVMODEW: dmDeviceName[32] WCHAR (64 bytes), then specVersion, driverVersion,
                    # size, driverExtra (WORD each), fields (DWORD) at 72, orientation (short) at 76,
                    # paper size 78, length 80, width 82, scale 84, copies 86
                    fields = ctypes.c_uint32.from_buffer(devmode, 72)
                    ctypes.c_short.from_buffer(devmode, 76).value = 2 if page_settings()["landscape"] else 1
                    ctypes.c_short.from_buffer(devmode, 86).value = max(1, int(copies))
                    fields.value |= 0x1 | 0x100     # DM_ORIENTATION | DM_COPIES
                    winspool.DocumentPropertiesW(None, hprinter, name, devmode, devmode, 2 | 8)
                else:
                    devmode = None
        finally:
            winspool.ClosePrinter(hprinter)
    hdc = gdi.CreateDCW("WINSPOOL", name, None, ctypes.cast(devmode, ctypes.c_void_p) if devmode else None)
    if not hdc:
        raise RuntimeError("printer %s not opened" % name)
    try:
        HORZRES, VERTRES, LOGPIXELSX, LOGPIXELSY = 8, 10, 88, 90
        page_w, page_h = gdi.GetDeviceCaps(hdc, HORZRES), gdi.GetDeviceCaps(hdc, VERTRES)
        dpi_x, dpi_y = gdi.GetDeviceCaps(hdc, LOGPIXELSX), gdi.GetDeviceCaps(hdc, LOGPIXELSY)
        # the whole page (view, header, footer) at most 3000 px: GDI stretches it onto the paper
        image = compose_page(page_w, page_h, dpi_x, dpi_y)
        x, y, w, h = 0, 0, page_w, page_h
        iw, ih = w, h

        class DOCINFOW(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_int), ("lpszDocName", wintypes.LPCWSTR),
                        ("lpszOutput", wintypes.LPCWSTR), ("lpszDatatype", wintypes.LPCWSTR),
                        ("fwType", wintypes.DWORD)]
        info = DOCINFOW(ctypes.sizeof(DOCINFOW), _doc_title() or "FreeCAD", to_file or None, None, 0)
        if gdi.StartDocW(hdc, ctypes.byref(info)) <= 0:
            return False            # cancelled (a PDF printer's own Save box) or failed
        gdi.StartPage(hdc)

        class BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [("biSize", wintypes.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long),
                        ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD),
                        ("biCompression", wintypes.DWORD), ("biSizeImage", wintypes.DWORD),
                        ("biXPelsPerMeter", ctypes.c_long), ("biYPelsPerMeter", ctypes.c_long),
                        ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]
        header = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), image.width(), -image.height(),
                                  1, 32, 0, 0, 0, 0, 0, 0)
        bits = image.constBits()
        data = bytes(bits) if not hasattr(bits, "tobytes") else bits.tobytes()
        data = data[:image.bytesPerLine() * image.height()]
        gdi.SetStretchBltMode(hdc, 4)            # HALFTONE
        gdi.StretchDIBits(hdc, x + (w - iw) // 2, y + (h - ih) // 2, iw, ih, 0, 0, image.width(),
                          image.height(), data, ctypes.byref(header), 0, 0x00CC0020)   # SRCCOPY
        gdi.EndPage(hdc)
        gdi.EndDoc(hdc)
        return True
    finally:
        gdi.DeleteDC(hdc)


class PrintDialog(QtWidgets.QDialog):
    """SolidWorks' Print box: Document Printer (Name, Status, Where), Print range, copies,
    Print to file, Page Setup..."""

    def __init__(self, parent=None):
        super().__init__(parent or Gui.getMainWindow())
        self.setObjectName("SWStyle_Print")
        self.setWindowTitle("Print")
        names, default, self.backend = printers()
        lay = QtWidgets.QVBoxLayout(self)

        box = QtWidgets.QGroupBox("Document Printer")
        bl = QtWidgets.QVBoxLayout(box)
        self.printer = _row(bl, "Name:", QtWidgets.QComboBox())
        self.printer.setObjectName("SWStyle_PrintPrinter")
        self.printer.addItems(names)
        if default in names:
            self.printer.setCurrentText(default)
        self.status = QtWidgets.QLabel(
            "Ready" if spooler_running() else "Windows lists no printer (the Print Spooler service is not running); "
                                              "Save as PDF writes a PDF file")
        self.status.setWordWrap(True)
        bl.addWidget(self.status)
        # SolidWorks' buttons beside the printer: Properties..., Page Setup..., Header/Footer..., Margins...
        from . import printextras
        buttons = QtWidgets.QHBoxLayout()
        for text, name, slot in (("Properties...", "SWStyle_PrintProperties", self._properties),
                                 ("Page Setup...", "SWStyle_PrintPageSetup", lambda: PageSetupDialog(self).exec()),
                                 ("Header/Footer...", "SWStyle_PrintHeaderFooter", lambda: printextras.HeaderFooterDialog(self).exec()),
                                 ("Margins...", "SWStyle_PrintMargins", lambda: MarginsDialog(self).exec())):
            b = QtWidgets.QPushButton(text)
            b.setObjectName(name)
            b.clicked.connect(slot)
            buttons.addWidget(b)
        bl.addLayout(buttons)
        lay.addWidget(box)

        opts = QtWidgets.QGroupBox("Document Options")
        ol = QtWidgets.QHBoxLayout(opts)
        for text, name, slot in (("Line weights...", "SWStyle_PrintLineWeights", lambda: printextras.LineWeightsDialog(self).exec()),
                                 ("Selection...", "SWStyle_PrintSelection", lambda: printextras.SelectionDialog(self).exec()),
                                 ("Scale...", "SWStyle_PrintScale", lambda: printextras.ScaleDialog(self).exec())):
            b = QtWidgets.QPushButton(text)
            b.setObjectName(name)
            b.clicked.connect(slot)
            ol.addWidget(b)
        ol.addStretch(1)
        lay.addWidget(opts)

        rng = QtWidgets.QGroupBox("Print range")
        rl = QtWidgets.QGridLayout(rng)
        self.range_all = QtWidgets.QRadioButton("All sheets")
        self.range_all.setObjectName("SWStyle_PrintAll")
        self.range_all.setChecked(True)
        self.range_current = QtWidgets.QRadioButton("Current sheet")
        self.range_current.setObjectName("SWStyle_PrintCurrent")
        self.range_sheets = QtWidgets.QRadioButton("Sheets:")
        self.range_sheets.setObjectName("SWStyle_PrintSheets")
        self.sheets = QtWidgets.QLineEdit()
        self.sheets.setObjectName("SWStyle_PrintSheetList")
        self.sheets.setPlaceholderText("1,3,5-7")
        # filemenu-1119: typing sheet numbers picks Sheets: (no greyed field); a part or an assembly has no
        # sheets, so its Print range is just All, as in SolidWorks
        self.sheets.textEdited.connect(lambda _t: self.range_sheets.setChecked(True))
        drawing = _is_drawing()
        for w in (self.range_current, self.range_sheets, self.sheets):
            w.setVisible(drawing)
        if not drawing:
            self.range_all.setText("All")
        rl.addWidget(self.range_all, 0, 0)
        rl.addWidget(self.range_current, 1, 0)
        rl.addWidget(self.range_sheets, 2, 0)
        rl.addWidget(self.sheets, 2, 1)
        rl.addWidget(QtWidgets.QLabel("Number of copies:"), 0, 2)
        self.copies = QtWidgets.QSpinBox()
        self.copies.setObjectName("SWStyle_PrintCopies")
        self.copies.setRange(1, 999)
        rl.addWidget(self.copies, 0, 3)
        lay.addWidget(rng)

        h = QtWidgets.QHBoxLayout()
        self.to_file = QtWidgets.QCheckBox("Print to file")
        self.to_file.setObjectName("SWStyle_PrintToFile")
        h.addWidget(self.to_file)
        self.background = QtWidgets.QCheckBox("Print background")
        self.background.setObjectName("SWStyle_PrintBackground")
        self.background.setChecked(printextras.print_background())
        self.background.toggled.connect(printextras.set_print_background)
        h.addWidget(self.background)
        h.addStretch(1)
        lay.addLayout(h)

        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
                                        | QtWidgets.QDialogButtonBox.Help)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        bb.helpRequested.connect(self._help)
        bb.button(QtWidgets.QDialogButtonBox.Ok).setEnabled(bool(names))
        lay.addWidget(bb)

    def sheet_range(self):
        """'all', 'current' or the sheet numbers typed (SolidWorks' Sheets: 1,3,5-7)."""
        if self.range_current.isChecked():
            return "current"
        if self.range_sheets.isChecked():
            out = []
            for part in self.sheets.text().replace(" ", "").split(","):
                if "-" in part:
                    a, b = part.split("-", 1)
                    if a.isdigit() and b.isdigit():
                        out.extend(range(int(a), int(b) + 1))
                elif part.isdigit():
                    out.append(int(part))
            return out
        return "all"

    def _properties(self):
        name = self.printer.currentText()
        if sys.platform == "win32" and name and name != SAVE_PDF:
            try:
                os.system('rundll32 printui.dll,PrintUIEntry /e /n "%s"' % name)
                return
            except Exception as _fw_err:
                _fw_log("filecmds.py:588", _fw_err)
        QtWidgets.QMessageBox.information(self, "Printer Properties", "%s has no properties box here." % (name or "This printer"))

    def _help(self):
        try:
            from . import helpmenu
            from . import helpguide
            if helpguide.show_topic("print") is None:
                helpmenu.show("home", search="print")
        except Exception as _fw_err:
            _fw_log("filecmds.py:596", _fw_err)

    def accept(self):
        name = self.printer.currentText()
        _page().SetString("SheetRange", str(self.sheet_range()))     # read by the drawing sheet printer
        target = ""
        if self.to_file.isChecked() or _is_pdf(name):
            base = os.path.splitext(getattr(App.ActiveDocument, "FileName", "") or _doc_title())[0]
            kind = "PDF (*.pdf)" if _is_pdf(name) else "Printer files (*.prn)"
            target, _ = QtWidgets.QFileDialog.getSaveFileName(
                self, "Print to file", base + (".pdf" if _is_pdf(name) else ".prn"), kind)
            if not target:
                return
        self.hide()
        try:
            if name == SAVE_PDF:
                ok = print_pdf(target)
            else:
                run = print_qt if self.backend == "qt" else print_gdi
                ok = run(name, self.copies.value(), target)
            if ok:
                App.Console.PrintMessage("FreeCAD: printed %s on %s%s\n" % (
                    _doc_title(), name, (" to " + target) if target else ""))
        except Exception as error:
            QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "Print", "Unable to print: %s" % error)
        super().accept()


PAPER_IN = {"Letter": (8.5, 11.0), "Legal": (8.5, 14.0), "Tabloid": (11.0, 17.0),
            "A4": (8.27, 11.69), "A3": (11.69, 16.54), "A5": (5.83, 8.27)}


class PrintPreviewDialog(QtWidgets.QDialog):
    """SolidWorks' Print Preview: the page as it will print, with Print..., Page Setup... and Close.
    FreeCAD's Print Preview is Qt's and needs the printer plugin stock FreeCAD lacks."""

    def __init__(self, parent=None):
        super().__init__(parent or Gui.getMainWindow())
        self.setObjectName("SWStyle_PrintPreview")
        self.setWindowTitle("Print Preview")
        self.resize(900, 760)
        # PP-1 (look audit BB31): SolidWorks' Print Preview fills the window with the page fitted
        self.setWindowState(self.windowState() | Qt.WindowMaximized)
        lay = QtWidgets.QVBoxLayout(self)
        bar = QtWidgets.QHBoxLayout()
        self.zoom = 1.0         # filemenu-1119: SolidWorks' Zoom In / Zoom Out and Help on the preview bar
        for text, slot in (("Print...", self._print), ("Page Setup...", self._setup), ("Zoom In", self.zoom_in),
                           ("Zoom Out", self.zoom_out), ("Close", self.reject), ("Help", self._help)):
            b = QtWidgets.QPushButton(text)
            b.setObjectName("SWStyle_PreviewButton_" + text.replace(" ", "").replace(".", ""))
            b.clicked.connect(slot)
            bar.addWidget(b)
        bar.addStretch(1)
        lay.addLayout(bar)
        self.page = QtWidgets.QLabel()
        self.page.setAlignment(Qt.AlignCenter)
        self.page.setStyleSheet("background: #808080;")
        self.scroll = QtWidgets.QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setAlignment(Qt.AlignCenter)
        self.scroll.setWidget(self.page)
        lay.addWidget(self.scroll, 1)
        from . import safe_later as _sl; _sl.later(0, self.draw, self, "page")

    def resizeEvent(self, event):
        super().resizeEvent(event)
        QtCore.QTimer.singleShot(0, self.draw)      # PP-1: still fitted after the window opens or is resized

    def zoom_in(self):
        self.zoom = min(4.0, self.zoom * 1.5)
        self.draw()

    def zoom_out(self):
        self.zoom = max(1.0, self.zoom / 1.5)
        self.draw()

    def _help(self):
        try:
            from . import helpmenu
            from . import helpguide
            if helpguide.show_topic("print preview") is None:
                helpmenu.show("home", search="print preview")
        except Exception as _fw_err:
            _fw_log("filecmds.py:preview_help", _fw_err)

    def page_image(self, dpi=72):
        s = page_settings()
        w_in, h_in = PAPER_IN.get(s["paper"], PAPER_IN["Letter"])
        if s["landscape"]:
            w_in, h_in = h_in, w_in
        pw, ph = int(w_in * dpi), int(h_in * dpi)
        return compose_page(pw, ph, dpi, dpi)

    def draw(self):
        area = self.scroll.viewport().size() if hasattr(self, "scroll") else self.page.size()
        # PP-1: the page fitted to the window (it was sized for a 17 in page, so a Letter page took half the width)
        s = page_settings()
        w_in, h_in = PAPER_IN.get(s["paper"], PAPER_IN["Letter"])
        if s["landscape"]:
            w_in, h_in = h_in, w_in
        dpi = max(20, int(min(area.width() / w_in, area.height() / h_in) * 0.95 * getattr(self, "zoom", 1.0)))
        try:
            self.page.setPixmap(QtGui.QPixmap.fromImage(self.page_image(dpi)))
        except Exception as error:
            self.page.setText("No preview: %s" % error)

    def _setup(self):
        if PageSetupDialog(self).exec():
            self.draw()

    def _print(self):
        self.reject()
        QtCore.QTimer.singleShot(0, lambda: PrintDialog().exec())


def _drawing_page():
    """fh235: the sheet shown in the active window, else None (a 3D view prints the model, even in a file with sheets)."""
    try:
        if Gui.ActiveDocument is None or hasattr(Gui.ActiveDocument.ActiveView, "saveImage"):
            return None
        from . import drawings
        return drawings.active_page()
    except Exception:
        return None


class DrawingPreviewDialog(QtWidgets.QDialog):
    """fh235 (look audit BB32 PR-1): a drawing's Print Preview in the same SolidWorks window as a part's: Print...,
    Page Setup..., Next Page / Prev Page / Two Page (several sheets), Zoom In, Zoom Out, Close, Help. The sheets are
    drawn by the drawing printer (drawprint.print_pages, each sheet with its own Page Setup). FreeCAD's own Qt preview
    (fit width, zoom combo, view modes) is not shown any more."""

    def __init__(self, doc, parent=None):
        super().__init__(parent or Gui.getMainWindow())
        from . import drawprint
        self.doc, self.dp = doc, drawprint
        self.setObjectName("SWStyle_PrintPreview")
        self.setWindowTitle("Print Preview")
        self.resize(900, 760)
        self.setWindowState(self.windowState() | Qt.WindowMaximized)
        lay = QtWidgets.QVBoxLayout(self)
        bar = QtWidgets.QHBoxLayout()
        QtPrintSupport = drawprint.print_support()
        self.printer = QtPrintSupport.QPrinter(QtPrintSupport.QPrinter.HighResolution)
        self.view = QtPrintSupport.QPrintPreviewWidget(self.printer, self)
        self.view.setObjectName("SWStyle_PreviewSheets")
        # fh258: drawing the sheets lets events through (line weights, title block fields): a Close, Esc or Next
        # Page clicked meanwhile closed the window under the drawing and FreeCAD ended. They wait for it now.
        self._painting = False
        self._close_after = None
        self.view.paintRequested.connect(self._paint)
        sheets = len(drawprint.pages(doc))
        self.buttons = {}
        for text, slot, many in (("Print...", self._print, False), ("Page Setup...", self._setup, False),
                                 ("Next Page", self.next_page, True), ("Prev Page", self.prev_page, True),
                                 ("Two Page", self.two_page, True), ("Zoom In", self.zoom_in, False),
                                 ("Zoom Out", self.zoom_out, False), ("Close", self.reject, False),
                                 ("Help", self._help, False)):
            b = QtWidgets.QPushButton(text)
            b.setObjectName("SWStyle_PreviewButton_" + text.replace(" ", "").replace(".", ""))
            b.clicked.connect(slot)
            b.setVisible(sheets > 1 or not many)        # one sheet: no page buttons (none greyed)
            bar.addWidget(b)
            self.buttons[text] = b
        bar.addStretch(1)
        lay.addLayout(bar)
        lay.addWidget(self.view, 1)
        self.view.setViewMode(QtPrintSupport.QPrintPreviewWidget.SinglePageView)
        self.view.fitInView()

    def _paint(self, printer):
        self._painting = True
        try:
            self.dp.print_pages(printer, self.doc, "All")
        finally:
            self._painting = False
            if self._close_after is not None:
                result, self._close_after = self._close_after, None
                QtCore.QTimer.singleShot(0, lambda: self.done(result))

    def done(self, result):
        if self._painting:              # fh258: closed once the sheets are drawn
            self._close_after = result
            return
        super().done(result)

    def next_page(self):
        if self._painting:
            return
        self.view.setCurrentPage(min(self.view.pageCount(), self.view.currentPage() + 1))

    def prev_page(self):
        if self._painting:
            return
        self.view.setCurrentPage(max(1, self.view.currentPage() - 1))

    def two_page(self):
        if self._painting:
            return
        QtPrintSupport = self.dp.print_support()
        two = self.view.viewMode() != QtPrintSupport.QPrintPreviewWidget.FacingPagesView
        self.view.setViewMode(QtPrintSupport.QPrintPreviewWidget.FacingPagesView if two
                              else QtPrintSupport.QPrintPreviewWidget.SinglePageView)
        self.buttons["Two Page"].setText("One Page" if two else "Two Page")
        self.view.fitInView()

    def zoom_in(self):
        if not self._painting:
            self.view.zoomIn(1.5)

    def zoom_out(self):
        if not self._painting:
            self.view.zoomOut(1.5)

    def _help(self):
        try:
            from . import helpmenu
            from . import helpguide
            if helpguide.show_topic("print preview") is None:
                helpmenu.show("home", search="print preview")
        except Exception as _fw_err:
            _fw_log("filecmds.py:drawpreview_help", _fw_err)

    def _setup(self):
        if self._painting:
            return
        if self.dp.PageSetupDialog(self.doc, self).exec_():
            self.view.updatePreview()

    def _print(self):
        self.reject()
        doc = self.doc
        QtCore.QTimer.singleShot(0, lambda: self.dp.PrintDialog(doc).exec_())


# ------------------------------------------------------------------ references, Pack and Go, Send To
def references(doc=None):
    """The document and every document it references, the document first (paths may be empty
    for a document never saved)."""
    doc = doc or App.ActiveDocument
    if doc is None:
        return []
    try:
        docs = doc.getDependentDocuments()
    except Exception:
        docs = [doc]
    out = [doc] + [d for d in docs if d is not doc]
    return out


def derived_files(docs):
    """fh228: [(document, file)] the part files that docs' Insert Part, Mirror Part and Derive Part
    features read (SolidWorks' Find References lists a derived part's parent part)."""
    out = []
    try:
        from . import insertpart
    except Exception as _fw_err:
        _fw_log("filecmds.py:derived", _fw_err)
        return out
    for d in docs:
        for obj in getattr(d, "Objects", []):
            try:
                if insertpart._linked(obj):
                    path = obj.File.strip()
                    if not os.path.isabs(path) and d.FileName:
                        path = os.path.join(os.path.dirname(d.FileName), path)
                    path = os.path.normpath(path)
                    if (d, path) not in out:
                        out.append((d, path))
            except Exception as _fw_err:
                _fw_log("filecmds.py:derived-obj", _fw_err)
    return out


def _stored_links(doc):
    """refs129: {component name: the file path its link stored} from the saved document."""
    import re, zipfile
    out = {}
    try:
        with zipfile.ZipFile(doc.FileName) as z:
            xml = z.read("Document.xml").decode("utf-8", "replace")
        for m in re.finditer(r'<Object name="([^"]+)"[^>]*>(.*?)</Object>', xml, re.S):
            x = re.search(r'<Property name="LinkedObject"[^>]*>\s*<XLink file="([^"]+)"', m.group(0))
            if x:
                out[m.group(1)] = x.group(1)
    except Exception as _fw_err:
        _fw_log("filecmds.py:stored-links", _fw_err)
    return out


class FindReferencesDialog(QtWidgets.QDialog):
    """SolidWorks' Find References: every file the document uses, with its folder; Copy Files..."""

    def __init__(self, parent=None):
        super().__init__(parent or Gui.getMainWindow())
        self.setObjectName("SWStyle_FindReferences")
        self.setWindowTitle("Find References")
        self.resize(640, 300)
        lay = QtWidgets.QVBoxLayout(self)
        # fh270 (SW read 1127b F198): Include broken references (ticked) and Nested view / Flat view above the list;
        # Print..., Copy List, Copy Files..., Close, Help under it
        top = QtWidgets.QHBoxLayout()
        top.addStretch(1)
        self.broken = QtWidgets.QCheckBox("Include broken references", self)
        self.broken.setObjectName("SWStyle_FindReferencesBroken")
        self.broken.setChecked(True)
        self.nested = QtWidgets.QRadioButton("Nested view", self)
        self.nested.setObjectName("SWStyle_FindReferencesNested")
        self.flat_view = QtWidgets.QRadioButton("Flat view", self)
        self.flat_view.setObjectName("SWStyle_FindReferencesFlat")
        self.nested.setChecked(True)
        views = QtWidgets.QButtonGroup(self)
        for w in (self.broken, self.nested, self.flat_view):
            top.addSpacing(12)
            top.addWidget(w)
        views.addButton(self.nested)
        views.addButton(self.flat_view)
        lay.addLayout(top)
        self.table = QtWidgets.QTreeWidget()
        self.table.setObjectName("SWStyle_FindReferencesTable")
        self.table.setHeaderLabels(["Name", "In Folder"])
        self.table.setRootIsDecorated(False)
        self.table.resizeColumnToContents(0)
        lay.addWidget(self.table)
        self.broken.toggled.connect(lambda _on: self.fill())
        self.nested.toggled.connect(lambda _on: self.fill())
        row = QtWidgets.QHBoxLayout()
        row.addStretch(1)
        for text, name, slot in (("Print...", "SWStyle_FindReferencesPrint", self.print_list),
                                 ("Copy List", "SWStyle_FindReferencesCopyList", self.copy_list),
                                 ("Copy Files...", "SWStyle_FindReferencesCopyFiles", self.copy_files),
                                 ("Close", "SWStyle_FindReferencesClose", self.reject),
                                 ("Help", "SWStyle_FindReferencesHelp", self._help)):
            b = QtWidgets.QPushButton(text, self)
            b.setObjectName(name)
            b.setAutoDefault(False)
            b.clicked.connect(lambda _=False, f=slot: f())
            row.addWidget(b)
            if text == "Print...":
                self.print_button = b
        lay.addLayout(row)
        self.fill()

    def list_text(self):
        """The list as text: one file a line, Name and In Folder split by a tab, nested rows indented."""
        lines = []
        it = QtWidgets.QTreeWidgetItemIterator(self.table)
        while it.value():
            row, depth, up = it.value(), 0, it.value().parent()
            while up is not None:
                depth, up = depth + 1, up.parent()
            lines.append("%s%s\t%s" % ("    " * depth, row.text(0), row.text(1)))
            it += 1
        return "\n".join(lines)

    def copy_list(self):
        """Copy List: the list on the clipboard, to paste in a mail or a spreadsheet."""
        QtWidgets.QApplication.clipboard().setText(self.list_text())

    def _help(self):
        try:
            from . import helpmenu
            from . import helpguide
            if helpguide.show_topic("find references") is None:
                helpmenu.show("home", search="find references")
        except Exception as _fw_err:
            _fw_log("filecmds.py:findref_help", _fw_err)

    def broken_references(self):
        """Links whose document is not loaded (SolidWorks' broken references): [(object, file)]."""
        out = []
        doc = App.ActiveDocument
        if doc is None:
            return out
        try:
            # open127: the part file each broken component wants, where it was looked for (SolidWorks lists the
            # file, not the component); FreeCAD's App::Link has no LinkedFile, so the rows said "not found".
            # refs129 (Reviewer): the folder from the stored path ("../parts/Bolt.FCStd"), not the assembly's
            from . import asmrefopts
            folder = os.path.dirname(doc.FileName or "")
            where = _stored_links(doc)
            for link, fname, _obj in asmrefopts.missing_links(doc):
                stored = where.get(link.Name, fname)
                out.append((link, os.path.normpath(stored if os.path.isabs(stored) else os.path.join(folder, stored))))
        except Exception as _fw_err:
            _fw_log("filecmds.py:broken-files", _fw_err)
        listed = {o.Name for o, _p in out}
        for obj in doc.Objects:
            if obj.Name in listed:
                continue        # refs129: and the links broken since the last save (not in the saved file)
            try:
                if hasattr(obj, "LinkedObject") and obj.LinkedObject is None and obj.TypeId.startswith("App::Link"):
                    out.append((obj, getattr(obj, "LinkedFile", "") or ""))
            except Exception as _fw_err:
                _fw_log("filecmds.py:729", _fw_err)
        return out

    def fill(self):
        self.table.clear()
        docs = references()
        nested = self.nested.isChecked()
        parents = pack_parents(docs) if nested else {}
        made = {}
        for d in docs:
            path = d.FileName
            made[d.Name] = QtWidgets.QTreeWidgetItem(self.table, [os.path.basename(path) if path else d.Label + " (not saved)",
                                                                  os.path.dirname(path) if path else ""])
        seen = {os.path.normcase(os.path.normpath(d.FileName)) for d in docs if d.FileName}
        gone = []
        for d, path in derived_files(docs):
            if os.path.normcase(path) in seen:
                continue
            seen.add(os.path.normcase(path))
            if not os.path.isfile(path):
                gone.append(path)
                continue
            item = QtWidgets.QTreeWidgetItem([os.path.basename(path), os.path.dirname(path)])
            up = made.get(d.Name) if nested else None
            (up.addChild(item) if up is not None else self.table.addTopLevelItem(item))
        for name, item in made.items():
            up = made.get(parents.get(name))
            if up is not None and up is not item:
                self.table.takeTopLevelItem(self.table.indexOfTopLevelItem(item))
                up.addChild(item)
        self.table.setRootIsDecorated(nested)
        self.table.expandAll()
        if self.broken.isChecked():
            for obj, path in self.broken_references():
                item = QtWidgets.QTreeWidgetItem(self.table, [(os.path.basename(path) or obj.Label) + "  (broken)",
                                                              os.path.dirname(path) if path else "not found"])
                item.setForeground(0, QtGui.QColor(_broken_red()))
            for path in gone:
                item = QtWidgets.QTreeWidgetItem(self.table, [os.path.basename(path) + "  (broken)", os.path.dirname(path)])
                item.setForeground(0, QtGui.QColor(_broken_red()))
        self.table.resizeColumnToContents(0)

    def print_list(self):
        """Print...: the list as a page, through the print dialog (nothing prints until OK)."""
        try:
            from PySide import QtPrintSupport
        except ImportError:
            from PySide6 import QtPrintSupport      # FreeCAD's PySide shim leaves it out
        lines = ["<h3>Find References</h3><table border='1' cellpadding='3'><tr><th>Name</th><th>In Folder</th></tr>"]
        it = QtWidgets.QTreeWidgetItemIterator(self.table)
        while it.value():
            row, depth, up = it.value(), 0, it.value().parent()
            while up is not None:
                depth, up = depth + 1, up.parent()
            lines.append("<tr><td>%s%s</td><td>%s</td></tr>" % ("&nbsp;" * 4 * depth, row.text(0), row.text(1)))
            it += 1
        lines.append("</table>")
        document = QtGui.QTextDocument()
        document.setHtml("".join(lines))
        printer = QtPrintSupport.QPrinter()
        box = QtPrintSupport.QPrintDialog(printer, self)
        if box.exec() == QtWidgets.QDialog.Accepted:
            (document.print_ if hasattr(document, "print_") else document.print)(printer)

    def copy_files(self):
        """Copy Files...: every listed file into one folder; the copied documents use the copies (SolidWorks finds
        them beside the copied assembly; FreeCAD's links keep their stored paths, so they are written again)."""
        docs = references()
        changed = [d for d in docs if d.FileName and _modified(d)]
        if changed:
            answer = QtWidgets.QMessageBox.question(
                self, "Copy Files",
                "Copy Files copies the saved files. %s ha%s unsaved changes.\n\nSave before copying?"
                % (", ".join(os.path.basename(d.FileName) for d in changed), "s" if len(changed) == 1 else "ve"),
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No | QtWidgets.QMessageBox.Cancel)
            if answer == QtWidgets.QMessageBox.Cancel:
                return
            if answer == QtWidgets.QMessageBox.Yes:
                from . import pagesave
                for d in changed:
                    pagesave.before_save(d)     # a page is open: its feature as OK would make it
                    try:
                        d.save()
                    except Exception as _fw_err:
                        _fw_log("filecmds.py:copy save", _fw_err)
        folder = QtWidgets.QFileDialog.getExistingDirectory(self, "Copy Files")
        if not folder:
            return
        files, names = [], set()
        for f in [d.FileName for d in docs if d.FileName] + [p for _d, p in derived_files(docs)]:
            if not os.path.isfile(f) or os.path.normcase(os.path.normpath(f)) in [os.path.normcase(x) for x in files]:
                continue
            files.append(os.path.normpath(f))
        plan, written, skipped = [], [], []
        for f in files:
            name = os.path.basename(f)
            if os.path.normcase(name) in names:
                skipped.append(f)       # another listed file has the name: one folder holds one of them
                continue
            names.add(os.path.normcase(name))
            plan.append((None, f, name, folder))
            written.append(os.path.join(folder, name))
        there = [w for w, (_d, f, _n, _fo) in zip(written, plan)
                 if os.path.exists(w) and os.path.normcase(os.path.abspath(w)) != os.path.normcase(f)]
        if [w for w, (_d, f, _n, _fo) in zip(written, plan) if os.path.normcase(os.path.abspath(w)) == os.path.normcase(f)]:
            QtWidgets.QMessageBox.warning(self, "Copy Files", "The files are already in this folder. Pick another folder.")
            return
        if there:
            answer = QtWidgets.QMessageBox.question(
                self, "Copy Files", "%d of the files already exist in %s. Replace them?" % (len(there), folder),
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No)
            if answer != QtWidgets.QMessageBox.Yes:
                return
        for (_d, f, _n, _fo), w in zip(plan, written):
            shutil.copy2(f, w)
        try:
            _pack_relink(plan, written)     # fh208's: each copy links the copies
        except Exception as _fw_err:
            _fw_log("filecmds.py:copy relink", _fw_err)
        if skipped:
            QtWidgets.QMessageBox.warning(
                self, "Copy Files", "These files were not copied: a listed file of the same name is in the folder.\n\n"
                + "\n".join(skipped))


def _modified(doc):
    try:
        g = Gui.getDocument(doc.Name)
        return bool(g is not None and g.Modified)
    except Exception:
        return False


def _broken_red():
    """Find References' broken rows: SolidWorks' red on Light, a light red on Dark and AMOLED (readable)."""
    try:
        from . import style
        if style.dark():
            return "#ff9a9a"
    except Exception as _fw_err:
        _fw_log("filecmds.py:broken red", _fw_err)
    return "#c80000"


def _is_drawing_doc(doc):
    return doc is not None and any(o.TypeId == "TechDraw::DrawPage" for o in doc.Objects)


def pack_parents(docs):
    """Nested view: each document under the closest document in the list that uses it (an assembly's
    parts under it, a sub-assembly's parts under the sub-assembly). Drawings stay at the top, as
    SolidWorks lists them beside the model. {document name: parent document name}"""
    docs = [d for d in docs if d is not None]
    uses = {}
    for d in docs:
        try:
            uses[d.Name] = {x.Name for x in d.getDependentDocuments() if x is not d}
        except Exception:
            uses[d.Name] = set()
    out = {}
    for d in docs:
        owners = [o for o in docs if o is not d and not _is_drawing_doc(o) and d.Name in uses[o.Name]]
        if owners:
            out[d.Name] = min(owners, key=lambda o: len(uses[o.Name])).Name
    return out


def _pack_file_info(doc, path):
    """Pack and Go's Size, Type and Date Modified for one file, as SolidWorks lists them."""
    size = when = ""
    try:
        if path and os.path.isfile(path):
            st = os.stat(path)
            size = "%d KB" % max(1, (st.st_size + 1023) // 1024)
            import time
            when = time.strftime("%x %H:%M", time.localtime(st.st_mtime))
    except OSError as _fw_err:
        _fw_log("filecmds.py:779", _fw_err)
    kind = "FreeCAD Part"
    try:
        objs = doc.Objects if doc is not None else []
        if any(o.TypeId == "TechDraw::DrawPage" for o in objs):
            kind = "FreeCAD Drawing"
        elif any(o.TypeId == "Assembly::AssemblyObject" or "Assembly" in getattr(o, "Type", "") for o in objs):
            kind = "FreeCAD Assembly"
        elif doc is None:
            ext = os.path.splitext(path or "")[1].lower()
            if ext == ".fcstd":                 # filehandling88: a file not open says what it holds
                from . import fcstdinfo
                k = fcstdinfo.kind(path) if path and os.path.isfile(path) else ""
                if k:
                    return [size, "FreeCAD " + k.title(), when]
            kind = {".fcstd": "FreeCAD Document", ".step": "STEP File", ".stp": "STEP File"}.get(ext, ext[1:].upper() + " File")
    except Exception as _fw_err:
        _fw_log("filecmds.py:791", _fw_err)
    return [size, kind, when]


class _ZipPath:
    """fh270: Pack and Go's zip file is the one path box with Save as zip file ticked (SolidWorks 2024)."""

    def __init__(self, edit):
        self.edit = edit

    def text(self):
        t = self.edit.text().rstrip("\\/")
        return t if t.lower().endswith(".zip") else t + ".zip"


class _NeitherTicked:
    """fh198: Pack and Go keeps the full folder paths when neither Flatten box is ticked."""

    def __init__(self, *boxes):
        self.boxes = boxes

    def isChecked(self):
        return not any(b.isChecked() for b in self.boxes)

    def setChecked(self, on):
        if on:
            for b in self.boxes:
                b.setChecked(False)


def _pack_key(path):
    return os.path.normcase(os.path.realpath(path)) if path else ""


def _pack_ticket(path, sources):
    """Check the final path before processing UI events, and again before publishing."""
    from .asmpackgo import _packed_stamp
    key = _pack_key(path)
    if key in sources or any(_pack_key(d.FileName) == key for d in App.listDocuments().values() if d.FileName):
        raise ValueError("The destination is a source or open file. Choose another name for %s." % path)
    return key, _packed_stamp(path) if os.path.lexists(path) else None


def _pack_confirm(parent, targets):
    if not targets:
        return
    text = "\n".join(targets[:6])
    if len(targets) > 6:
        text += "\n… and %d more" % (len(targets) - 6)
    if QtWidgets.QMessageBox.question(parent, "Pack and Go",
                                      "Replace %d existing file(s)?\n\n%s" % (len(targets), text),
                                      QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No,
                                      QtWidgets.QMessageBox.No) != QtWidgets.QMessageBox.Yes:
        raise FileExistsError("Existing files were kept. Choose another name or location.")


def _pack_pending(target):
    import uuid
    folder = os.path.dirname(os.path.abspath(target))
    os.makedirs(folder, exist_ok=True)
    pending = os.path.join(folder, ".fw-pack-" + uuid.uuid4().hex + os.path.splitext(target)[1])
    if os.path.lexists(pending):
        raise FileExistsError(pending)
    return pending


def _pack_commit(pending, target, ticket, sources):
    if _pack_ticket(target, sources) != ticket:
        raise OSError("The destination changed while packing %s." % target)
    if ticket[1] is not None:
        os.replace(pending, target)
    elif os.name == "nt":
        os.rename(pending, target)          # refuses an existing destination
    else:
        os.link(pending, target)            # POSIX rename would overwrite


def _pack_discard(pending):
    try:
        os.unlink(pending)
    except FileNotFoundError:
        pass
    except OSError as error:
        _fw_log("filecmds.py:temporary packed copy", error)


def _pack_destinations(plan, base, work):
    if not base.strip() or not plan:
        raise ValueError("Choose a folder and at least one item.")
    sources = {_pack_key(src) for _, src, _, _ in plan if src}
    root = _pack_key(work or base)
    seen = set()
    targets = []
    for doc, src, name, folder in plan:
        if (not name or name in (".", "..") or name.endswith((" ", ".")) or
                any(c in '\\/:*?"<>|' or ord(c) < 32 for c in name)):
            raise ValueError("Use a file name without a path or reserved characters.")
        if doc is not None and not name.lower().endswith(".fcstd"):
            name += ".FCStd"
        if work is not None:
            folder = os.path.join(work, os.path.relpath(folder, base))
        target = os.path.abspath(os.path.join(folder, name))
        ticket = _pack_ticket(target, sources)
        key = ticket[0]
        if os.path.commonpath((root, key)) != root or key == root:
            raise ValueError("The file would leave the selected folder. Choose a different name.")
        if key in seen:
            raise ValueError("Two files would use the same location. Rename %s." % name)
        seen.add(key)
        targets.append((target, ticket))
    return targets, sources


class PackAndGoDialog(QtWidgets.QDialog):
    """SolidWorks' Pack and Go: the files with their Save To Name and Save To Folder, Save to folder
    or Save to Zip file, Flatten to single folder, Add prefix / Add suffix, Save."""

    def __init__(self, parent=None):
        super().__init__(parent or Gui.getMainWindow())
        self.setObjectName("SWStyle_PackAndGo")
        self.setWindowTitle("Pack and Go")
        self.resize(980, 620)           # filehandling88: room for the file list (it showed two rows)
        self.docs = references()
        lay = QtWidgets.QVBoxLayout(self)
        # fh270: SolidWorks 2024's Pack and Go as read (SW read 1127b F198): the line on top, the Include boxes in two
        # columns, File Locations... and Nested / Flat view over the list, the counts and Select / Replace... under it,
        # Save to This PC with Save as zip file, Add prefix / suffix and Email after packaging beside the three Flatten
        # choices. Left out: Include default decals, appearances and scenes (FreeCAD has no default library to pack)
        # and Save to previous version (a SolidWorks file version); Include suppressed components only for an assembly
        # (SolidWorks greys it for a part or a drawing)
        lead = QtWidgets.QLabel("Select files to be saved to the specified Pack and Go folder.", self)
        lead.setObjectName("SWStyle_PackLead")
        lay.addWidget(lead)
        inc = QtWidgets.QGridLayout()
        self.include = {}
        assembly = any(o.TypeId == "Assembly::AssemblyObject" for d in self.docs for o in d.Objects)
        for key, text, on, at in (("drawings", "Include drawings", False, (0, 0)),
                                  ("simulation", "Include simulation results", False, (0, 1)),
                                  ("toolbox", "Include Toolbox components", True, (1, 0)),
                                  ("custom_decals", "Include custom decals, appearances and scenes", True, (1, 1)),
                                  ("suppressed", "Include suppressed components", True, (2, 0))):
            c = QtWidgets.QCheckBox(text)
            c.setObjectName("SWStyle_PackInclude_" + key)
            c.setChecked(on)
            c.toggled.connect(self._fill)
            if key == "suppressed" and not assembly:
                c.setVisible(False)
            inc.addWidget(c, *at)
            self.include[key] = c
        lay.addLayout(inc)
        where = QtWidgets.QHBoxLayout()
        where.addStretch(1)
        locations = QtWidgets.QPushButton("File Locations...", self)
        locations.setObjectName("SWStyle_PackFileLocations")
        locations.setFlat(True)
        locations.setCursor(Qt.PointingHandCursor)
        locations.setStyleSheet("QPushButton { color: palette(link); border: none; padding: 2px 4px; }"
                                " QPushButton:hover { text-decoration: underline; }")
        locations.setToolTip("Where FreeCAD looks for the files a document references")
        locations.clicked.connect(self._file_locations)
        where.addWidget(locations)
        lay.addLayout(where)
        views_row = QtWidgets.QHBoxLayout()
        views_row.addStretch(1)
        self.nested = QtWidgets.QRadioButton("Nested view")
        self.nested.setObjectName("SWStyle_PackNested")
        self.flat_view = QtWidgets.QRadioButton("Flat view")
        self.flat_view.setObjectName("SWStyle_PackFlatView")
        self.nested.setChecked(True)
        views = QtWidgets.QButtonGroup(self)
        for b in (self.nested, self.flat_view):
            views.addButton(b)
            views_row.addSpacing(12)
            views_row.addWidget(b)
        lay.addLayout(views_row)
        self.table = QtWidgets.QTreeWidget()
        self.table.setObjectName("SWStyle_PackTable")
        # SolidWorks 2024's columns (New Filename, then Size, Type and Date Modified after Save To Folder)
        self.table.setHeaderLabels(["Name", "In Folder", "New Filename", "Save To Folder", "Size", "Type",
                                    "Date Modified"])
        self.table.setRootIsDecorated(False)
        self.table.setEditTriggers(QtWidgets.QTreeWidget.DoubleClicked | QtWidgets.QTreeWidget.EditKeyPressed)
        self.table.itemChanged.connect(self._renamed)
        self.renames = {}       # source path -> New Filename typed
        self.excluded = set()   # exportopts-1119: rows unticked in the list (SolidWorks' check box per file)
        self.table.setMinimumHeight(200)
        lay.addWidget(self.table, 1)
        tools = QtWidgets.QHBoxLayout()
        self.counts = {}
        for kind, spec in (("Assembly", ("ASSEMBLY_TAB", "Geoassembly")), ("Part", ("PART_TAB", "PartDesign_Body")),
                           ("Drawing", ("", "TechDraw_PageDefault")), ("Other", None)):
            pic = QtWidgets.QLabel(self)
            try:
                if spec:
                    from . import newdoc
                    icon = newdoc._icon(*spec)
                else:
                    icon = self.style().standardIcon(QtWidgets.QStyle.SP_FileIcon)
                pic.setPixmap(icon.pixmap(16, 16))
            except Exception as _fw_err:
                _fw_log("filecmds.py:pack-count-icon", _fw_err)
            pic.setToolTip({"Other": "Other files"}.get(kind, kind + "s"))
            num = QtWidgets.QLabel("0", self)
            num.setObjectName("SWStyle_PackCount_" + kind)
            tools.addWidget(pic)
            tools.addWidget(num)
            tools.addSpacing(36)
            self.counts[kind] = num
        self.total = QtWidgets.QLabel("Total: 0", self)
        self.total.setObjectName("SWStyle_PackTotal")
        tools.addWidget(self.total)
        tools.addStretch(1)
        replace = QtWidgets.QPushButton("Select / Replace...")
        replace.setObjectName("SWStyle_PackReplace")
        replace.clicked.connect(self._replace)
        tools.addWidget(replace)
        lay.addLayout(tools)

        dest = QtWidgets.QGridLayout()
        self.as_folder = QtWidgets.QRadioButton("Save to This PC")
        self.as_folder.setObjectName("SWStyle_PackToPC")
        self.as_folder.setChecked(True)
        first = self.docs[0].FileName if self.docs else ""
        start = os.path.dirname(first) if first else os.path.expanduser("~")
        stem = os.path.splitext(os.path.basename(first))[0] if first else _doc_title()
        self.folder = QtWidgets.QLineEdit(os.path.join(start, stem + " Pack and Go"))
        self.folder.setObjectName("SWStyle_PackPath")
        self.zip = _ZipPath(self.folder)
        browse = QtWidgets.QPushButton("Browse...")
        browse.setObjectName("SWStyle_PackBrowse")
        browse.clicked.connect(lambda _=False: self._browse(self.folder, self.as_zip.isChecked()))
        dest.addWidget(self.as_folder, 0, 0)
        dest.addWidget(self.folder, 0, 1, 1, 2)
        dest.addWidget(browse, 0, 3)
        self.as_zip = QtWidgets.QCheckBox("Save as zip file")
        self.as_zip.setObjectName("SWStyle_PackZip")
        self.as_zip.toggled.connect(self._zip_toggled)
        dest.addWidget(self.as_zip, 1, 0, 1, 2)
        self.prefix_on, self.prefix = QtWidgets.QCheckBox("Add prefix:"), QtWidgets.QLineEdit()
        self.suffix_on, self.suffix = QtWidgets.QCheckBox("Add suffix:"), QtWidgets.QLineEdit()
        self.prefix.setObjectName("SWStyle_PackPrefix")
        self.suffix.setObjectName("SWStyle_PackSuffix")
        dest.addWidget(self.prefix_on, 2, 0)
        dest.addWidget(self.prefix, 2, 1)
        dest.addWidget(self.suffix_on, 3, 0)
        dest.addWidget(self.suffix, 3, 1)
        self.email = QtWidgets.QCheckBox("Email after packaging")
        self.email.setObjectName("SWStyle_PackEmail")
        dest.addWidget(self.email, 4, 0, 1, 2)
        # fh198 -> fh270: SolidWorks 2024's three choices (Flatten to single folder is the default)
        self.flatten = QtWidgets.QRadioButton("Flatten to single folder")
        self.flatten.setObjectName("SWStyle_PackFlatten")
        self.minimal = QtWidgets.QRadioButton("Flatten to minimal folders")
        self.minimal.setObjectName("SWStyle_PackMinimal")
        self.keep_paths = QtWidgets.QRadioButton("Keep full folder structure")
        self.keep_paths.setObjectName("SWStyle_PackKeepPaths")
        self.flatten.setChecked(True)
        flat_group = QtWidgets.QButtonGroup(self)
        for row, b in enumerate((self.flatten, self.minimal, self.keep_paths), 2):
            flat_group.addButton(b)
            dest.addWidget(b, row, 2, 1, 2)
        dest.setColumnStretch(1, 1)
        dest.setColumnStretch(2, 1)
        lay.addLayout(dest)
        for w in (self.folder, self.prefix, self.suffix):
            w.textChanged.connect(self._fill)
        for w in (self.prefix_on, self.suffix_on, self.flatten, self.minimal, self.keep_paths, self.as_zip):
            w.toggled.connect(self._fill)

        foot = QtWidgets.QHBoxLayout()
        foot.addStretch(1)
        self.save = QtWidgets.QPushButton("Save", self)
        self.save.setObjectName("SWStyle_PackSave")
        self.save.setDefault(True)
        self.save.clicked.connect(self.accept)
        cancel = QtWidgets.QPushButton("Cancel", self)
        cancel.setObjectName("SWStyle_PackCancel")
        cancel.clicked.connect(self.reject)
        helpb = QtWidgets.QPushButton("Help", self)
        helpb.setObjectName("SWStyle_PackHelp")
        helpb.setAutoDefault(False)
        helpb.clicked.connect(lambda _=False: self._help())
        for b in (self.save, cancel, helpb):
            foot.addWidget(b)
        lay.addLayout(foot)
        self._filling = False
        self._fill()

    def _zip_toggled(self, on):
        """Save as zip file: the path becomes the zip file's (the folder's name + .zip), and back."""
        text = self.folder.text().rstrip("\\/")
        if on and not text.lower().endswith(".zip"):
            self.folder.setText(text + ".zip")
        elif not on and text.lower().endswith(".zip"):
            self.folder.setText(text[:-4])

    def _file_locations(self):
        """File Locations...: System Options > File Locations, where the folders FreeCAD looks in are set."""
        try:
            from . import options
            options.show(0, "File Locations")
        except Exception as _fw_err:
            _fw_log("filecmds.py:pack-file-locations", _fw_err)

    def _count(self, rows):
        n = {"Assembly": 0, "Part": 0, "Drawing": 0, "Other": 0}
        for d, src, _name, _folder in rows:
            if d is not None:
                try:
                    from . import saveas
                    kind = saveas.kind_of(d)
                except Exception:
                    kind = "Part"
            else:
                kind = "Drawing" if str(src).lower().endswith(".fcstd") else "Other"
            n[kind if kind in n else "Other"] += 1
        for kind, label in getattr(self, "counts", {}).items():
            label.setText(str(n[kind]))
        if getattr(self, "total", None) is not None:
            self.total.setText("Total: %d" % len(rows))

    def _help(self):
        try:
            from . import helpmenu
            from . import helpguide
            if helpguide.show_topic("pack and go") is None:
                helpmenu.show("home", search="pack and go")
        except Exception as _fw_err:
            _fw_log("filecmds.py:901", _fw_err)

    def _renamed(self, item, column):
        if self._filling:
            return
        if column == 0:
            key = item.data(0, Qt.UserRole)
            if key:
                (self.excluded.discard if item.checkState(0) == Qt.Checked else self.excluded.add)(key)
            return
        if column != 2:
            return
        src = item.data(0, Qt.UserRole)
        if src:
            self.renames[src] = item.text(2)

    def _replace(self):
        """Select / Replace: find text in the Save To Names and replace it."""
        find, ok = QtWidgets.QInputDialog.getText(self, "Select / Replace", "Find in Save To Name:")
        if not ok or not find:
            return
        new, ok = QtWidgets.QInputDialog.getText(self, "Select / Replace", "Replace with:")
        if not ok:
            return
        for d, src, name, folder in self.plan():
            key = src or d.Label
            if find in name:
                self.renames[key] = name.replace(find, new)
        self._fill()

    def extra_files(self):
        """Files beside the documents: drawings of the parts (Include drawings) and the appearance
        images (Include custom decals, appearances and scenes)."""
        out = []
        images = []
        if self.include["drawings"].isChecked():
            for dr, dr_path in drawings_of(self.docs):  # pg95: every drawing of every file packed
                if dr is not None:
                    if dr not in self.docs and dr not in out:
                        out.append(dr)
                elif dr_path not in images:
                    images.append(dr_path)            # a drawing not open: its file is copied as it is
        if self.include["custom_decals"].isChecked():
            for d in self.docs:
                for obj in d.Objects:
                    try:
                        s = getattr(obj, "SWAppearanceImage", None)
                        for key in ("image", "bump"):
                            p = (s or {}).get(key, "")
                            if p and os.path.isfile(p) and p not in images:
                                images.append(p)
                    except Exception as _fw_err:
                        _fw_log("filecmds.py:951", _fw_err)
                        continue
        return out, images

    def _browse(self, edit, as_zip):
        if as_zip:
            path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save to Zip file", edit.text(), "Zip (*.zip)")
        else:
            path = QtWidgets.QFileDialog.getExistingDirectory(self, "Save to folder", edit.text())
        if path:
            edit.setText(path)

    def plan(self):
        """[(document, source path, target name, target folder)]"""
        out = []
        base = self.folder.text()
        extra_docs, images = self.extra_files() if hasattr(self, "include") else ([], [])
        # the folders are kept below the deepest folder all the files share (pmfile1 on the PC: the
        # first document was not always the top one, so the part's own folder became the root)
        dirs = [os.path.normpath(os.path.dirname(d.FileName)) for d in list(self.docs) + extra_docs if d.FileName] + \
            [os.path.normpath(os.path.dirname(p)) for p in images if p.lower().endswith(".fcstd")]
        try:
            root = os.path.commonpath(dirs) if dirs else ""
        except ValueError:
            root = dirs[0] if dirs else ""       # files on different drives
        for d in list(self.docs) + extra_docs:
            src = d.FileName
            stem, ext = os.path.splitext(os.path.basename(src)) if src else (d.Label, ".FCStd")
            if self.prefix_on.isChecked():
                stem = self.prefix.text() + stem
            if self.suffix_on.isChecked():
                stem = stem + self.suffix.text()
            name = self.renames.get(src or d.Label, stem + (ext or ".FCStd")) if hasattr(self, "renames") else stem + (ext or ".FCStd")
            out.append((d, src, name, self._folder_for(src, base, root)))
        for p in images:
            name = os.path.basename(p)
            if p.lower().endswith(".fcstd"):          # a drawing file: renamed like the documents
                stem, ext = os.path.splitext(name)
                if self.prefix_on.isChecked():
                    stem = self.prefix.text() + stem
                if self.suffix_on.isChecked():
                    stem = stem + self.suffix.text()
                name = self.renames.get(p, stem + ext) if hasattr(self, "renames") else stem + ext
                out.append((None, p, name, self._folder_for(p, base, root)))   # pg95: kept beside its model
                continue
            out.append((None, p, name, base))
        return out

    def _folder_for(self, src, base, root):
        """The Save To Folder of a file: Flatten to single folder, Flatten to minimal folders (below the
        folder all the files share) or Keep full folder paths."""
        if getattr(self, "keep_paths", None) is not None and self.keep_paths.isChecked() and src:
            # Keep full folder paths: every file under its whole path (drive left out), not the shortest one
            drive, rest = os.path.splitdrive(os.path.dirname(src))
            return os.path.join(base, rest.lstrip("\\/"))
        if not self.flatten.isChecked() and src and root and \
                os.path.normcase(os.path.normpath(os.path.dirname(src))).startswith(os.path.normcase(root)):
            rel = os.path.relpath(os.path.normpath(os.path.dirname(src)), root)
            return base if rel == os.curdir else os.path.join(base, rel)
        return base

    def clashes(self, plan=None):
        """pg95: Save To paths two files would share ({path: [source files]}), as flattening two parts
        of one name from different folders does; SolidWorks will not pack until one is renamed."""
        seen = {}
        for d, src, name, folder in (self.packed() if plan is None else plan):
            seen.setdefault(os.path.normcase(os.path.normpath(os.path.join(folder, name))), []).append(
                src or (d.Label if d is not None else name))
        return {k: v for k, v in seen.items() if len(v) > 1}

    def _fill(self, *_):
        self._filling = True
        self.table.clear()
        rows = self.plan()
        self._count(rows)
        clash = self.clashes([r for r in rows if (r[1] or (r[0].Label if r[0] is not None else ""))
                              not in getattr(self, "excluded", set())])
        nested = getattr(self, "nested", None) is not None and self.nested.isChecked()
        parents = pack_parents([r[0] for r in rows]) if nested else {}
        made = {}
        self.table.setRootIsDecorated(nested)
        for d, src, name, folder in rows:
            item = QtWidgets.QTreeWidgetItem(self.table, [os.path.basename(src) if src else d.Label,
                                                          os.path.dirname(src) if src else "", name,
                                                          "(zip)" if self.as_zip.isChecked() else folder]
                                             + _pack_file_info(d, src or name))
            item.setData(0, Qt.UserRole, src or (d.Label if d is not None else ""))
            item.setFlags(item.flags() | Qt.ItemIsEditable | Qt.ItemIsUserCheckable)
            item.setCheckState(0, Qt.Unchecked if item.data(0, Qt.UserRole) in getattr(self, "excluded", ())
                               else Qt.Checked)
            item.setTextAlignment(4, int(Qt.AlignRight | Qt.AlignVCenter))
            if os.path.normcase(os.path.normpath(os.path.join(folder, name))) in clash:
                for c in (2, 3):
                    item.setForeground(c, QtGui.QColor(_broken_red()))     # pg95: two files on one Save To path
                item.setToolTip(2, "Another file is saved under this name in this folder")
            if d is not None:
                made.setdefault(d.Name, item)
        for name, item in made.items():         # Nested view: under the document that uses it
            up = made.get(parents.get(name))
            if up is not None and up is not item:
                self.table.takeTopLevelItem(self.table.indexOfTopLevelItem(item))
                up.addChild(item)
        self.table.expandAll()
        for i in range(7):
            self.table.resizeColumnToContents(i)
        self._filling = False

    def packed(self):
        """The rows that are packed: the ticked ones (exportopts-1119)."""
        out = getattr(self, "excluded", set())
        return [r for r in self.plan() if (r[1] or (r[0].Label if r[0] is not None else "")) not in out]

    def accept(self):
        clash = self.clashes()
        if clash:
            names = sorted({os.path.basename(k) for k in clash})
            QtWidgets.QMessageBox.warning(self, "Pack and Go", "More than one file would be saved as %s. Change the "
                                          "New Filename of one of them, or pick Flatten to minimal folders."
                                          % ", ".join(names))
            return
        try:
            plan = self.packed()
            if self.as_zip.isChecked():
                dest = os.path.abspath(self.zip.text())
                sources = {_pack_key(src) for _, src, _, _ in plan if src}
                ticket = _pack_ticket(dest, sources)
                _pack_confirm(self, [dest] if ticket[1] is not None else [])
                work = tempfile.mkdtemp(prefix="freeworks-packandgo-")
                written = self._write(plan, work)
                pending = _pack_pending(dest)
                try:
                    with zipfile.ZipFile(pending, "x", zipfile.ZIP_DEFLATED) as z:
                        for path in written:
                            z.write(path, os.path.relpath(path, work))
                    _pack_commit(pending, dest, ticket, sources)
                    if os.name == "nt" or ticket[1] is not None:
                        pending = None
                finally:
                    if pending:
                        _pack_discard(pending)
                shutil.rmtree(work, ignore_errors=True)
            else:
                self._write(plan, None)
            if self.email.isChecked():
                target = self.zip.text() if self.as_zip.isChecked() else self.folder.text()
                send_file(target)
        except Exception as error:
            QtWidgets.QMessageBox.warning(self, "Pack and Go", "Pack and Go did not finish: %s" % error)
            return
        super().accept()

    def _write(self, plan, work):
        written = []
        base = self.folder.text()
        # PG-1 (look audit BB31): SolidWorks shows a progress bar while it packs
        bar = QtWidgets.QProgressDialog("Pack and Go", None, 0, len(plan) + 1, self)
        bar.setObjectName("SWStyle_PackAndGoProgress")
        bar.setWindowTitle("Pack and Go")
        bar.setWindowModality(Qt.WindowModal)
        bar.setMinimumDuration(0)
        bar.setAutoClose(True)
        bar.setValue(0)
        self.progress = bar
        try:
            written = self._write_files(plan, work, base, bar)
        finally:
            bar.setValue(bar.maximum())
            bar.close()
        return written

    def _write_files(self, plan, work, base, bar):
        from . import saveas, scratchdoc
        targets, sources = _pack_destinations(plan, base, work)
        _pack_confirm(bar, [path for path, ticket in targets if ticket[1] is not None])
        written = [path for path, _ in targets]
        pending = []
        try:
            for i, (d, src, name, folder) in enumerate(plan):
                bar.setLabelText("Saving %s" % name)
                bar.setValue(i)
                QtWidgets.QApplication.processEvents()
                target, ticket = targets[i]
                if _pack_ticket(target, sources) != ticket:
                    raise OSError("A destination changed during Pack and Go.")
                stage = _pack_pending(target)
                pending.append(stage)
                if d is None:
                    shutil.copy2(src, stage)
                else:
                    if not scratchdoc.is_open(d) or _pack_key(d.FileName) != _pack_key(src):
                        raise RuntimeError("A source document changed during Pack and Go.")
                    with saveas._NoEdit(), _without_session_locks(d):       # packing is no edit of the open models
                        saveas.save_copy(d, stage, name)
                    if not scratchdoc.is_open(d):
                        raise RuntimeError("A source document closed while packing.")
                    inc = getattr(self, "include", {}).get("simulation")
                    if inc is not None and not inc.isChecked() and simulation_results(d):
                        strip_results(stage)
            bar.setLabelText("Updating the references")
            bar.setValue(len(plan))
            QtWidgets.QApplication.processEvents()
            _pack_relink(plan, written, pending)
            for target, ticket in targets:
                if _pack_ticket(target, sources) != ticket:
                    raise OSError("A destination changed while preparing the files.")
            for i, (target, ticket) in enumerate(targets):
                _pack_commit(pending[i], target, ticket, sources)
                if os.name == "nt" or ticket[1] is not None:
                    pending[i] = None
            return written
        finally:
            for path in pending:
                if path:
                    _pack_discard(path)


def _pack_relink(plan, written, pending=None):
    """fh208: each packed .FCStd links the packed copies. saveCopy has already rewritten the links
    relative to the new file (back to the originals), so a link is read from the copy's own folder
    first, then from its source folder; a link to a file not packed points at the original by its
    full path (a zipped pack is unzipped anywhere)."""
    from . import asmpackgo
    mapping = {}
    for (d, src, _name, _folder), target in zip(plan, written):
        if src:
            mapping[os.path.normcase(os.path.normpath(src))] = os.path.normpath(target)
    for index, ((d, src, _name, _folder), target) in enumerate(zip(plan, written)):
        if not target.lower().endswith(".fcstd"):
            continue
        new_dir = os.path.dirname(target)
        dirs = [new_dir] + ([os.path.dirname(src)] if src else [])

        def fix(rel):
            olds = [os.path.normpath(rel)] if os.path.isabs(rel) else \
                [os.path.normpath(os.path.join(x, rel)) for x in dirs]
            for old in olds:
                new = mapping.get(os.path.normcase(old))
                if new is not None:
                    return os.path.relpath(new, new_dir).replace("\\", "/")
            for old in olds:
                if os.path.exists(old) and not os.path.isabs(rel):
                    return old.replace("\\", "/")
            return rel

        asmpackgo._rewrite_links(pending[index] if pending is not None else target, fix)


def simulation_results(doc):
    """The FEM result objects of a document (results, their meshes and post-processing pipelines)."""
    out = []
    for o in doc.Objects:
        t = o.TypeId
        if t.startswith("Fem::FemResultObject") or t.startswith("Fem::FemPost"):
            out.append(o)
            mesh = getattr(o, "Mesh", None)
            if mesh is not None and hasattr(mesh, "TypeId") and mesh not in out:
                out.append(mesh)
    return out


def strip_results(path):
    """Remove results only from the newly opened, private packed copy."""
    from . import asmpackgo, scratchdoc
    ticket = asmpackgo._packed_stamp(path)
    before = tuple(App.listDocuments().values())
    active = App.ActiveDocument
    try:
        copy = App.openDocument(path, hidden=True)
    except TypeError:
        copy = App.openDocument(path)
    filtered = None
    try:
        if any(copy is previous for previous in before):
            raise RuntimeError("FreeCAD returned an open document instead of a packed copy.")
        if not copy.FileName or not os.path.samefile(copy.FileName, path):
            raise RuntimeError("FreeCAD did not open the requested packed copy.")
        results = [(obj.Name, obj) for obj in simulation_results(copy)]
        for name, obj in reversed(results):
            if copy.getObject(name) is obj:
                copy.removeObject(name)
        # Saving over the unfiltered copy would leave a backup containing
        # simulation data beside the intended deliverable.
        filtered = _pack_pending(path)
        from . import saveas
        saveas.save_copy(copy, filtered, os.path.basename(path))
    except Exception:
        if filtered:
            _pack_discard(filtered)
        raise
    finally:
        if not any(copy is previous for previous in before) and scratchdoc.is_open(copy):
            App.closeDocument(copy.Name)
        if scratchdoc.is_open(active):
            App.setActiveDocument(active.Name)
    try:
        if asmpackgo._packed_stamp(path) != ticket:
            raise OSError("The packed copy changed while removing simulation results.")
        os.replace(filtered, path)
        filtered = None
    finally:
        if filtered:
            _pack_discard(filtered)


def send_to():
    """SolidWorks' File > Send To: a new mail message in the default mail program with the part
    attached (Simple MAPI, as Explorer's Send to > Mail recipient). Unsaved changes are sent as a
    copy saved for the mail."""
    doc = App.ActiveDocument
    if doc is None:
        return False
    folder = tempfile.mkdtemp(prefix="freeworks-sendto-")
    name = os.path.basename(doc.FileName) if doc.FileName else doc.Label + ".FCStd"
    path = os.path.join(folder, name)
    from . import saveas
    with saveas._NoEdit():
        saveas.save_copy(doc, path)
    return send_file(path)


def zip_folder(path):
    """The folder zipped beside it (Pack and Go's Email); file-in-use markers are left out (fh163)."""
    zipped = path.rstrip("\\/") + ".zip"
    with zipfile.ZipFile(zipped, "w", zipfile.ZIP_DEFLATED) as z:
        for root_, _dirs, files in os.walk(path):
            for f in files:
                if f.startswith(".~$") and f.lower().endswith(".lck"):
                    continue
                full = os.path.join(root_, f)
                z.write(full, os.path.relpath(full, path))
    return zipped


def send_file(path):
    """A new mail message with the file (or a zip of the folder) attached; Pack and Go's Email after packaging."""
    if os.path.isdir(path):
        path = zip_folder(path)
    folder = os.path.dirname(path)
    name = os.path.basename(path)
    if sys.platform != "win32":
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(folder))
        return True
    from ctypes import wintypes

    class MapiFileDescW(ctypes.Structure):
        _fields_ = [("ulReserved", wintypes.ULONG), ("flFlags", wintypes.ULONG), ("nPosition", wintypes.ULONG),
                    ("lpszPathName", wintypes.LPWSTR), ("lpszFileName", wintypes.LPWSTR), ("lpFileType", ctypes.c_void_p)]

    class MapiMessageW(ctypes.Structure):
        _fields_ = [("ulReserved", wintypes.ULONG), ("lpszSubject", wintypes.LPWSTR),
                    ("lpszNoteText", wintypes.LPWSTR), ("lpszMessageType", wintypes.LPWSTR),
                    ("lpszDateReceived", wintypes.LPWSTR), ("lpszConversationID", wintypes.LPWSTR),
                    ("flFlags", wintypes.ULONG), ("lpOriginator", ctypes.c_void_p), ("nRecipCount", wintypes.ULONG),
                    ("lpRecips", ctypes.c_void_p), ("nFileCount", wintypes.ULONG),
                    ("lpFiles", ctypes.POINTER(MapiFileDescW))]
    attach = MapiFileDescW(0, 0, 0xFFFFFFFF, path, name, None)
    message = MapiMessageW(0, name, "", None, None, None, 0, None, 0, None, 1, ctypes.pointer(attach))
    try:
        mapi = ctypes.WinDLL("mapi32.dll")
        send = mapi.MAPISendMailW
        send.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(MapiMessageW), wintypes.ULONG, wintypes.ULONG]
        hwnd = int(Gui.getMainWindow().winId())
        result = send(None, hwnd, ctypes.byref(message), 0x1 | 0x8, 0)    # MAPI_LOGON_UI | MAPI_DIALOG
    except Exception as error:
        App.Console.PrintLog("FreeCAD: Send To mail not opened: %s\n" % error)
        result = -1
    if result not in (0, 1):            # SUCCESS_SUCCESS, MAPI_USER_ABORT
        # no mail program answers Simple MAPI: show the file to attach by hand
        os.startfile(folder)
    return True


# ------------------------------------------------------------------ Open Drawing, Browse Recent Folders
def drawing_of(doc=None):
    """The drawing of a part or assembly, as SolidWorks' File > Open Drawing finds it: an open
    document whose drawing views show this document, else the file saved next to it under its name
    (Make Drawing from Part saves "<name> Drawing.FCStd")."""
    doc = doc or App.ActiveDocument
    if doc is None:
        return None, ""
    for other in App.listDocuments().values():
        if other is doc:
            continue
        for obj in other.Objects:
            if obj.TypeId.startswith("TechDraw::DrawViewPart"):
                for src in list(getattr(obj, "Source", []) or []) + _fw_unsplit(getattr(obj, "XSource", [])):
                    if getattr(src, "Document", None) is doc:
                        return other, other.FileName
    if doc.FileName:
        folder = os.path.dirname(doc.FileName)
        stem = os.path.splitext(os.path.basename(doc.FileName))[0]
        for name in (doc.Label + " Drawing.FCStd", stem + " Drawing.FCStd", stem + "-Drawing.FCStd"):
            path = os.path.join(folder, name)
            if os.path.isfile(path):
                return None, path
    return None, ""


def drawings_of(docs):
    """pg95: every drawing of the documents, as SolidWorks' Pack and Go Include drawings finds them: the
    open drawings showing any of them, and the drawing files in their folders that reference any of
    them (not only "<name> Drawing.FCStd"). [(open drawing document or None, file)]"""
    docs = [d for d in docs if d is not None]
    out, seen = [], set()

    def add(dr, path):
        key = dr.Name if dr is not None else os.path.normcase(os.path.normpath(path))
        if key not in seen and dr not in docs:
            seen.add(key)
            if dr is not None and dr.FileName:
                seen.add(os.path.normcase(os.path.normpath(dr.FileName)))
            out.append((dr, path))
    for d in docs:
        try:
            dr, path = drawing_of(d)
        except Exception:
            dr, path = None, ""
        if dr is not None or (path and os.path.isfile(path)):
            add(dr, path)
    names = {d.Name for d in docs}
    for other in App.listDocuments().values():
        if other in docs or not _is_drawing_doc(other):
            continue
        for obj in other.Objects:
            if obj.TypeId.startswith("TechDraw::DrawViewPart") and any(
                    getattr(getattr(x, "Document", None), "Name", None) in names
                    for x in list(getattr(obj, "Source", []) or []) + _fw_unsplit(getattr(obj, "XSource", []))):
                add(other, other.FileName)
                break
    files = {os.path.normcase(os.path.normpath(d.FileName)) for d in docs if d.FileName}
    open_files = {os.path.normcase(os.path.normpath(d.FileName)) for d in App.listDocuments().values() if d.FileName}
    folders = []
    for f in sorted(files):
        if os.path.dirname(f) not in folders:
            folders.append(os.path.dirname(f))
    try:
        from . import fcstdinfo
    except Exception:
        return out
    for folder in folders:
        try:
            names_here = sorted(os.listdir(folder))[:2000]
        except OSError:
            continue
        for n in names_here:
            path = os.path.join(folder, n)
            key = os.path.normcase(os.path.normpath(path))
            if not n.lower().endswith(".fcstd") or key in files or key in seen or key in open_files:
                continue
            i = fcstdinfo.info(path)
            if i and i["kind"] == "drawing" and any(os.path.normcase(os.path.normpath(r)) in files
                                                     for r in i["references"]):
                add(None, path)
    return out


def open_drawing():
    doc = App.ActiveDocument
    open_doc, path = drawing_of(doc)
    if open_doc is not None:
        for view in Gui.getDocument(open_doc.Name).mdiViewsOfType("TechDrawGui::MDIViewPage") \
                if hasattr(Gui.getDocument(open_doc.Name), "mdiViewsOfType") else []:
            Gui.getMainWindow().setActiveWindow(view)
            return True
        Gui.getDocument(open_doc.Name).setEdit(next(
            (o for o in open_doc.Objects if o.TypeId == "TechDraw::DrawPage"), open_doc.Objects[0]).Name)
        return True
    if path:
        App.openDocument(path)
        for obj in App.ActiveDocument.Objects:
            if obj.TypeId == "TechDraw::DrawPage":
                obj.ViewObject.doubleClicked()
                break
        return True
    QtWidgets.QMessageBox.information(Gui.getMainWindow(), "FreeCAD",
                                      "Unable to locate the drawing file for %s." % (doc.Label if doc else ""))
    return False


def recent_folders():
    """The folders of the recent documents, newest first, each once."""
    from . import swkeys
    out = []
    for text, _action in swkeys.recent_actions():
        folder = os.path.dirname(text.replace("&", ""))
        if folder and folder not in out and os.path.isdir(folder):
            out.append(folder)
    return out


def browse_recent_folders(pos=None):
    """SolidWorks' Browse Recent Folders: the recent folders at the pointer; a click opens the Open
    box in that folder."""
    menu = QtWidgets.QMenu(Gui.getMainWindow())
    menu.setObjectName("SWRecentFolders")
    menu.setAttribute(Qt.WA_DeleteOnClose, True)
    folders = recent_folders()
    if not folders:
        menu.addAction("No recent folders").setEnabled(False)
    for folder in folders:
        act = menu.addAction(folder)
        act.triggered.connect(lambda checked=False, f=folder: QtCore.QTimer.singleShot(0, lambda: _open_in(f)))
    menu.popup(pos or QtGui.QCursor.pos())
    return menu


def _open_in(folder):
    path, _ = QtWidgets.QFileDialog.getOpenFileName(Gui.getMainWindow(), "Open", folder,
                                                    "FreeCAD documents (*.FCStd);;All files (*.*)")
    if path:
        App.openDocument(path)


# ------------------------------------------------------------------ commands
def _has_doc():
    return App.ActiveDocument is not None and Gui.ActiveDocument is not None


class _Cmd:
    MENU = TIP = ""
    PIXMAP = ""

    def GetResources(self):
        res = {"MenuText": self.MENU, "ToolTip": self.TIP}
        if self.PIXMAP:
            res["Pixmap"] = self.PIXMAP
        if getattr(self, "FOR_EDIT", False):
            res["CmdType"] = "ForEdit"      # extapps77: on while a sketch is open, as SolidWorks
        return res

    def IsActive(self):
        return _has_doc()


class OpenDrawingCommand(_Cmd):
    MENU, TIP = "Open Drawing", "Opens the drawing of the active part or assembly"

    def Activated(self):
        open_drawing()

    def IsActive(self):
        doc = App.ActiveDocument
        return doc is not None and not any(o.TypeId == "TechDraw::DrawPage" for o in doc.Objects)


class BrowseRecentFoldersCommand(_Cmd):
    MENU, TIP = "Browse Recent Folders...", "The folders of the recent documents at the pointer"

    def Activated(self):
        # SolidWorks: the Recent panel on its Folders tab (recentdocs.py, with pins); the plain list at
        # the pointer stays as the fallback
        try:
            from . import recentdocs
            recentdocs.show(tab=1)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: recent folders: %s\n" % error)
            browse_recent_folders()

    def IsActive(self):
        return True


class PageSetupCommand(_Cmd):
    MENU, TIP, PIXMAP = "Page Setup...", "Sets the paper, orientation, scale and color for printing", "document-print-preview"

    def Activated(self):
        page = _drawing_page()
        if page is not None:        # fh235: a drawing's own Page Setup (per sheet), not the part one
            from . import drawprint
            drawprint.PageSetupDialog(page.Document).exec_()
            return
        PageSetupDialog().exec()


class PrintCommand(_Cmd):
    MENU, TIP, PIXMAP = "Print...", "Prints the active document (Ctrl+P)", "document-print"
    FOR_EDIT = True

    def Activated(self):
        page = _drawing_page()
        if page is not None:        # fh235: a drawing prints its sheets (drawprint), not a picture of the view
            from . import drawprint
            drawprint.PrintDialog(page.Document).exec_()
            return
        PrintDialog().exec()

    def IsActive(self):
        # fh235: on a drawing too (it fell through to FreeCAD's Std_Print, Qt's box)
        return _has_doc() and (hasattr(Gui.ActiveDocument.ActiveView, "saveImage") or _drawing_page() is not None)


class PrintPreviewCommand(_Cmd):
    MENU, TIP, PIXMAP = "Print Preview...", "Shows the page as it will print", "document-print-preview"

    def Activated(self):
        page = _drawing_page()
        if page is not None:
            DrawingPreviewDialog(page.Document).exec()
            return
        PrintPreviewDialog().exec()

    def IsActive(self):
        # fh235 (PR-1): on a drawing too (it fell through to FreeCAD's Std_PrintPreview, Qt's preview)
        return _has_doc() and (hasattr(Gui.ActiveDocument.ActiveView, "saveImage") or _drawing_page() is not None)


class Print3DCommand(_Cmd):
    MENU, TIP = "Print3D...", "Gets the part ready for a 3D printer and sends it to a slicer"

    def Activated(self):
        try:
            from . import print3d       # SolidWorks' Print3D PropertyManager (slicer85)
            print3d.show()
            return
        except Exception as _fw_err:
            _fw_log("filecmds.py Print3D", _fw_err)
        for name in ("SWStyle_SlicerOrca", "SWStyle_SlicerBambu"):
            if name in Gui.listCommands():
                Gui.runCommand(name, 0)
                return


class PackAndGoCommand(_Cmd):
    MENU, TIP = "Pack and Go...", "Gathers the document and every file it references into a folder or Zip file"

    def Activated(self):
        PackAndGoDialog().exec()


class SendToCommand(_Cmd):
    MENU, TIP = "Send To...", "Sends the document by mail"

    def Activated(self):
        send_to()


# --------------------------------------------------------------------------- Reload
READ_ONLY = "SWReadOnly"


_READ_ONLY_DOCS = {}    # internal name -> live owner and session-only changes
_RO_WATCH = []


class _ReadOnlyState:
    def __init__(self, doc):
        self.doc = doc
        self.protected = False
        self.changed = {}  # object name -> (original object, properties we locked)


def _read_only_state(doc):
    state = _READ_ONLY_DOCS.get(doc.Name)
    return state if state is not None and state.doc is doc else None


def requires_save_as(doc):
    """A damaged or newer model must never become writable by toggling a checkbox."""
    state = _read_only_state(doc)
    return state is not None and state.protected


class _ReadOnlyWatch:
    def slotDeletedDocument(self, doc):
        try:
            if _read_only_state(doc) is not None:
                _READ_ONLY_DOCS.pop(doc.Name, None)
        except Exception as _fw_err:
            _fw_log("filecmds.py:_ReadOnlyWatch", _fw_err)


def _reference_locks():
    # The assembly module is optional. Do not load it for ordinary part saves.
    module = sys.modules.get(__package__ + ".asmrefopts")
    return getattr(module, "READ_ONLY", None)


def is_read_only(doc):
    try:
        references = _reference_locks()
        return _read_only_state(doc) is not None or (references is not None and doc.Name in references)
    except Exception as _fw_err:
        _fw_log("filecmds.py:1304", _fw_err)
        return False


def read_only_message(doc):
    """What SolidWorks says when a read-only document is saved."""
    name = os.path.basename(doc.FileName) if doc.FileName else doc.Label
    return "%s was opened read-only and cannot be saved over. Use File > Save As to save it under a new name." % name


def _lock_properties(state):
    for obj in state.doc.Objects:
        name = obj.Name
        previous = state.changed.get(name)
        changed = previous[1] if previous and previous[0] is obj else set()
        for prop in obj.PropertiesList:
            try:
                status = obj.getPropertyStatus(prop)
                if status is None or "ReadOnly" in status:
                    continue
                obj.setPropertyStatus(prop, "ReadOnly")
                changed.add(prop)
            except Exception as error:
                _fw_log("filecmds.py:lock property", error)
        if changed:
            state.changed[name] = (obj, changed)


def _unlock_properties(state):
    for name, (obj, changed) in state.changed.items():
        if state.doc.getObject(name) is not obj:
            continue
        present = set(obj.PropertiesList)
        for prop in changed & present:
            try:
                obj.setPropertyStatus(prop, "-ReadOnly")
            except Exception as error:
                _fw_log("filecmds.py:unlock property", error)


from contextlib import contextmanager as _contextmanager


@_contextmanager
def _without_session_locks(doc):
    """Serialize the model's own property modes without persisting UI protection.

    Keep the read-only registry active. Only suspend modes we applied to the
    same live objects. Save As releases that registry after a verified rebind.
    A copy or failed save leaves the source protected.
    """
    from . import scratchdoc
    if not scratchdoc.is_open(doc):
        raise RuntimeError("The source document closed before saving.")
    state = _read_only_state(doc)
    if state is None:
        yield
        return
    if getattr(state, "writing", False):
        raise RuntimeError("A protected document is already being written.")
    state.writing = True
    suspended = []
    original = doc.FileName
    try:
        for name, (obj, changed) in list(state.changed.items()):
            if doc.getObject(name) is not obj:
                continue
            props = set(obj.PropertiesList)
            for prop in changed & props:
                if "ReadOnly" not in (obj.getPropertyStatus(prop) or ()):
                    continue
                suspended.append((name, obj, prop))
                obj.setPropertyStatus(prop, "-ReadOnly")
                if "ReadOnly" in (obj.getPropertyStatus(prop) or ()):
                    raise RuntimeError("Could not prepare %s.%s for saving." % (name, prop))
        if (not scratchdoc.is_open(doc) or _read_only_state(doc) is not state
                or doc.FileName != original):
            raise RuntimeError("The protected source changed before saving.")
        yield
    finally:
        failed = False
        try:
            if scratchdoc.is_open(doc) and _read_only_state(doc) is state:
                for name, obj, prop in suspended:
                    try:
                        if doc.getObject(name) is obj and prop in obj.PropertiesList:
                            obj.setPropertyStatus(prop, "ReadOnly")
                            if "ReadOnly" not in (obj.getPropertyStatus(prop) or ()):
                                failed = True
                    except Exception as error:
                        failed = True
                        _fw_log("filecmds.py:restore session property", error)
        finally:
            state.writing = False
        if failed:
            raise RuntimeError("Some session property restrictions could not be restored. "
                               "The document remains protected. Review the file before closing.")


def set_read_only(doc, on, *, protect=False, saved_from=None):
    """Track only our own property changes and retain warnings across ordinary toggles."""
    from . import scratchdoc
    if not scratchdoc.is_open(doc):
        raise RuntimeError("The document closed while changing read-only access.")
    name = doc.Name
    state = _read_only_state(doc)
    if state is not None and getattr(state, "writing", False):
        raise RuntimeError("Wait for the current write before changing read-only access.")
    if on:
        if state is None:
            state = _ReadOnlyState(doc)
            _READ_ONLY_DOCS[name] = state
        state.protected |= protect
        if not _RO_WATCH:
            watcher = _ReadOnlyWatch()
            App.addDocumentObserver(watcher)
            _RO_WATCH.append(watcher)
    else:
        if state is not None and state.protected:
            # Only the successful editable Save As path supplies the previous file.
            path = doc.FileName
            if (saved_from is None or not path or _pack_key(path) == _pack_key(saved_from)
                    or (saved_from and os.path.isfile(saved_from) and os.path.samefile(saved_from, path))):
                raise PermissionError(read_only_message(doc))
        references = _reference_locks()
        if references is not None:
            references.discard(name)
        if state is None:
            return  # reference-only protection did not set any property flags
    try:
        gdoc = Gui.getDocument(name)
        was = bool(gdoc.Modified) if gdoc is not None else None
    except Exception:
        gdoc, was = None, None
    if on:
        _lock_properties(state)
    else:
        _unlock_properties(state)
        if _READ_ONLY_DOCS.get(name) is state:
            _READ_ONLY_DOCS.pop(name)
    if App.listDocuments().get(name) is not doc:
        return
    meta = dict(doc.Meta or {})
    if READ_ONLY in meta:
        meta.pop(READ_ONLY, None)
        doc.Meta = meta
    if gdoc is not None and was is False and App.listDocuments().get(name) is doc:
        try:
            gdoc.Modified = False       # marking it read-only is not a change to save
        except Exception as _fw_err:
            _fw_log("filecmds.py:set_read_only", _fw_err)


def _modified(doc):
    """Changes not saved: FreeCAD keeps that on the GUI document (the App document has no Modified),
    so the Reload box said Unchanged and gave no warning before dropping the changes."""
    try:
        gdoc = Gui.getDocument(doc.Name)
        if gdoc is not None:
            return bool(gdoc.Modified)
    except Exception as _fw_err:
        _fw_log("filecmds.py:1332", _fw_err)
    try:
        return bool(getattr(doc, "Modified", False)) or any("Touched" in o.State for o in doc.Objects)
    except Exception as _fw_err:
        _fw_log("filecmds.py:1339", _fw_err)
        return False


_ReloadState = namedtuple("_ReloadState", "name path stamp modified undo_count")


def _reload_state(doc):
    """Capture the exact live document and disk revision before allowing a close."""
    import stat
    from . import drawings, recovery, saveas, scratchdoc
    if not scratchdoc.is_open(doc):
        raise RuntimeError("The document list changed. Open Reload again.")
    if recovery.busy():
        raise RuntimeError("Wait for the current operation to finish before reloading.")
    path = doc.FileName
    if not path or getattr(doc, "Temporary", False) or drawings.temp_path(doc):
        raise RuntimeError("Save the document under its own name before reloading.")
    if saveas._open_elsewhere(doc, path) is not None:
        raise RuntimeError("Another open document uses this file. Reload stopped.")
    gui = Gui.getDocument(doc.Name)
    if gui is None or gui.getInEdit() is not None:
        raise RuntimeError("Finish editing the document before reloading.")
    info = os.stat(path)
    if not stat.S_ISREG(info.st_mode) or not info.st_size:
        raise OSError("The selected document file is empty or unavailable.")
    stamp = (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
    return _ReloadState(doc.Name, path, stamp, bool(gui.Modified), getattr(doc, "UndoCount", None))


def _reload_plan(doc):
    import xml.etree.ElementTree as ET
    state = _reload_state(doc)
    with zipfile.ZipFile(state.path) as source:
        if source.namelist().count("Document.xml") != 1:
            raise ValueError("Reload requires a file with one Document.xml.")
        with source.open("Document.xml") as xml:
            root = ET.parse(xml).getroot()
        objects = root.find("Objects")
        if (root.tag != "Document" or objects is None
                or int(objects.get("Count", "-1")) != len(objects.findall("Object"))):
            raise ValueError("The document's object list is missing or incomplete.")
    return state


def _reload_checked(doc, state):
    if _reload_state(doc) != state:
        raise RuntimeError("The document or its file changed. Review the selection and try again.")
    name, path = state.name, state.path
    was_active = App.ActiveDocument is doc
    App.closeDocument(name)
    remaining = dict(App.listDocuments())
    if name in remaining or any(d is doc for d in remaining.values()):
        raise RuntimeError("The original document did not close cleanly. Reload stopped.")
    again = App.openDocument(path)
    from . import scratchdoc
    if (not scratchdoc.is_open(again) or any(d is again for d in remaining.values())
            or not again.FileName or not os.path.samefile(again.FileName, path)):
        raise RuntimeError("The selected file did not reopen as a new document.")
    if was_active:
        App.setActiveDocument(again.Name)
        try:
            Gui.setActiveDocument(again.Name)
        except Exception as _fw_err:
            _fw_log("filecmds.py:1355", _fw_err)
    return again


def reload_document(doc):
    """Reload a clean document. Only the dialog can authorize discarding changes."""
    try:
        state = _reload_plan(doc)
        if state.modified:
            raise RuntimeError("Use File > Reload to confirm discarding edits.")
        return _reload_checked(doc, state)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Reload stopped. %s\n" % error)
        return False


class ReloadDialog(QtWidgets.QDialog):
    """SolidWorks' File > Reload: the open document and the documents it references, each with
    Reload and Read-only ticks and its status; Show all open documents lists the rest too."""

    def __init__(self, doc=None, parent=None):
        super().__init__(parent or Gui.getMainWindow())
        self.setObjectName("SWStyle_Reload")
        self.setWindowTitle("Reload")
        self.resize(620, 360)
        self.doc = doc or App.ActiveDocument
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(QtWidgets.QLabel("Reload the documents from disk, or make them read-only. Reloading drops the changes not saved."))
        self.table = QtWidgets.QTableWidget(0, 4, self)
        self.table.setObjectName("SWStyle_ReloadTable")
        self.table.setHorizontalHeaderLabels(["Name", "Reload", "Read-only", "Status"])
        self.table.horizontalHeader().setSectionResizeMode(0, QtWidgets.QHeaderView.Stretch)
        self.table.setSelectionBehavior(QtWidgets.QTableWidget.SelectRows)
        self.table.setEditTriggers(QtWidgets.QTableWidget.NoEditTriggers)
        lay.addWidget(self.table, 1)
        self.show_all = QtWidgets.QCheckBox("Show all open documents", self)
        self.show_all.setObjectName("SWStyle_ReloadShowAll")
        self.show_all.toggled.connect(lambda _on: self.fill())
        lay.addWidget(self.show_all)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel, self)
        bb.setObjectName("SWStyle_ReloadButtons")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.docs = []
        self.fill()

    def documents(self):
        if self.doc is None:
            return []
        out = [self.doc]
        try:
            from . import saveas
            out += [d for d in saveas.referenced_documents(self.doc) if d not in out]
        except Exception as _fw_err:
            _fw_log("filecmds.py:1401", _fw_err)
        if self.show_all.isChecked():
            out += [d for d in App.listDocuments().values() if d not in out]
        return out

    def fill(self):
        self.docs = [doc for doc in self.documents() if not getattr(doc, "Temporary", False)]
        self._initial = {id(doc): (doc.FileName, is_read_only(doc)) for doc in self.docs}
        self.table.setRowCount(0)
        for doc in self.docs:
            r = self.table.rowCount()
            self.table.insertRow(r)
            name = QtWidgets.QTableWidgetItem(doc.Label + ("" if doc.FileName else "  (not saved)"))
            name.setToolTip(doc.FileName or "")
            self.table.setItem(r, 0, name)
            reload = QtWidgets.QTableWidgetItem()
            reload.setFlags(QtCore.Qt.ItemIsUserCheckable | QtCore.Qt.ItemIsEnabled if doc.FileName else QtCore.Qt.ItemIsEnabled)
            reload.setCheckState(QtCore.Qt.Checked if doc is self.doc and doc.FileName else QtCore.Qt.Unchecked)
            self.table.setItem(r, 1, reload)
            ro = QtWidgets.QTableWidgetItem()
            ro.setFlags(QtCore.Qt.ItemIsUserCheckable | QtCore.Qt.ItemIsEnabled)
            ro.setCheckState(QtCore.Qt.Checked if is_read_only(doc) else QtCore.Qt.Unchecked)
            self.table.setItem(r, 2, ro)
            status = "Read-only" if is_read_only(doc) else ("Modified" if _modified(doc) else "Unchanged")
            self.table.setItem(r, 3, QtWidgets.QTableWidgetItem(status))

    def choices(self):
        """[(doc, reload, read_only)] as ticked."""
        out = []
        for r, doc in enumerate(self.docs):
            out.append((doc, self.table.item(r, 1).checkState() == QtCore.Qt.Checked,
                        self.table.item(r, 2).checkState() == QtCore.Qt.Checked))
        return out

    def accept(self):
        if getattr(self, "_reloading", False):
            return
        self._reloading = True
        try:
            self._apply_reload()
        except Exception as error:
            # A failed reopen may already have invalidated the original wrappers.
            QtWidgets.QMessageBox.warning(self, "Reload", "Reload stopped.\n%s" % error)
            self.reject()
        finally:
            self._reloading = False

    def _apply_reload(self):
        from . import scratchdoc
        self.done_count = 0
        active = App.ActiveDocument
        plan, changed = [], []
        for doc, reload, ro in self.choices():
            path, initial_ro = self._initial[id(doc)]
            if not reload and ro == initial_ro:
                continue
            if not scratchdoc.is_open(doc) or doc.FileName != path or is_read_only(doc) != initial_ro:
                raise RuntimeError("The document list changed. Open Reload again.")
            if not reload and not ro and requires_save_as(doc):
                raise PermissionError(read_only_message(doc))
            state = _reload_plan(doc) if reload else None
            plan.append((doc, state, ro, path, initial_ro))
            if state and state.modified:
                changed.append(doc.Label + " (" + path + ")")
        if changed:
            answer = QtWidgets.QMessageBox.question(
                self, "Reload", "Reloading drops the changes not saved in:\n%s\nReload anyway?" % "\n".join(changed),
                QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No, QtWidgets.QMessageBox.No)
            if answer != QtWidgets.QMessageBox.Yes:
                return
        # Check the whole selection before closing the first part, then check
        # each row again because opening a referenced part can run callbacks.
        def current(row, check_state=True):
            doc, state, ro, path, initial_ro = row
            if (not scratchdoc.is_open(doc) or doc.FileName != path or is_read_only(doc) != initial_ro
                    or (check_state and state and _reload_state(doc) != state)):
                raise RuntimeError("A document or file changed. Open Reload again.")

        for row in plan:
            current(row)
        for row in plan:
            current(row, check_state=False)
            doc, state, ro, path, initial_ro = row
            if state:
                again = _reload_checked(doc, state)
                if active is doc:
                    active = again
                self.done_count += 1
                doc = again
                if not ro:
                    continue  # respect a new lock or damage warning during restore
            if ro != is_read_only(doc):
                set_read_only(doc, ro)
        if scratchdoc.is_open(active):
            App.setActiveDocument(active.Name)
        super().accept()


class ReloadCommand(_Cmd):
    MENU, TIP = "Reload", "Reloads the document and the documents it references from disk, or makes them read-only."

    def Activated(self):
        box = ReloadDialog()
        box.exec()


class FindReferencesCommand(_Cmd):
    MENU, TIP = "Find References...", "Lists the full path of every file the document uses"

    def Activated(self):
        FindReferencesDialog().exec()


COMMANDS = (
    ("SWStyle_OpenDrawing", OpenDrawingCommand),
    ("SWStyle_BrowseRecentFolders", BrowseRecentFoldersCommand),
    ("SWStyle_PageSetup", PageSetupCommand),
    ("SWStyle_Print", PrintCommand),
    ("SWStyle_PrintPreview", PrintPreviewCommand),
    ("SWStyle_Print3D", Print3DCommand),
    ("SWStyle_PackAndGo", PackAndGoCommand),
    ("SWStyle_SendTo", SendToCommand),
    ("SWStyle_FindReferences", FindReferencesCommand),
    ("SWStyle_Reload", ReloadCommand),
)


def _take_ctrl_p():
    """Ctrl+P is SolidWorks' Print: ours, not FreeCAD's Qt box that cannot open here."""
    try:
        native = Gui.Command.get("Std_Print")
        if native is not None and native.getShortcut() == "Ctrl+P":
            native.setShortcut("")
        mine = Gui.Command.get("SWStyle_Print")
        if mine is not None and not mine.getShortcut():
            mine.setShortcut("Ctrl+P")
    except Exception as error:
        App.Console.PrintLog("FreeCAD: Ctrl+P not moved to Print: %s\n" % error)


def register():
    have = set(Gui.listCommands())
    for name, cls in COMMANDS:
        if name not in have:
            Gui.addCommand(name, cls())
    _take_ctrl_p()
