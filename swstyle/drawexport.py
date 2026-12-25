# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Save As PDF / DXF / DWG for a drawing, with its Export Options.

PDF: Export all sheets, the current sheet, or the sheets picked (Selected sheets); several sheets go into one PDF
file, one page each, at their own paper size. DXF / DWG: Active sheet only, or All sheets to separate files
(name_Sheet2.dxf, ...). The views' hidden lines go out dashed (Line styles: AutoCAD's HIDDEN or SolidWorks'
SLD-Dashed). Layers set not to print are left out of every export (Layers > Print), as when printing.
DWG needs FreeCAD's DWG converter (ODA, LibreDWG or QCAD); without one the type is not offered (saveas.py).
The choices are kept for the next export (Mod/FreeWorks/DrawExport)."""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import contextlib
import os
import re

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets

from . import drawings as D
from . import drawpmparts as P

PARAM = "User parameter:BaseApp/Preferences/Mod/FreeWorks/DrawExport"
PDF_SHEETS = ("Current sheet", "All sheets", "Selected sheets")
IMAGE_SHEETS = ("Active sheet only", "All sheets to separate files")
DXF_SHEETS = ("Active sheet only", "All sheets to separate files", "All sheets to one file")


def pages(doc):
    from . import drawsheet
    return drawsheet.pages(doc)      # in the sheet order


def current_page(doc):
    p = D.active_page()
    if p is not None and p.Document is doc:
        return p
    ps = pages(doc)
    return ps[0] if ps else None


def options():
    from . import drawdxf
    g = App.ParamGet(PARAM)
    return {"pdf": g.GetString("PdfSheets", "All sheets"), "dxf": g.GetString("DxfSheets", "Active sheet only"),
            "selected": [s for s in g.GetString("Selected", "").split("\n") if s],
            "version": g.GetString("DxfVersion", drawdxf.DEFAULT_VERSION), "scale11": g.GetBool("DxfScale11", False),
            "splines": g.GetString("DxfSplines", "Splines"), "font": g.GetString("DxfFont", "TrueType"),
            "line_styles": g.GetString("DxfLineStyles", drawdxf.LINE_STYLES[0]),
            "merge": g.GetBool("DxfMergeEnds", False),
            "merge_distance": g.GetFloat("DxfMergeDistance", drawdxf.MERGE_DISTANCE),
            "views_blocks": g.GetBool("DxfViewsAsBlocks", False), "hidden_layers": g.GetBool("DxfHiddenLayers", True),
            "pdf_color": g.GetBool("PdfColor", True), "pdf_high": g.GetBool("PdfHighQuality", True),
            "pdf_hf": g.GetBool("PdfHeaderFooter", False), "pdf_weights": g.GetBool("PdfPrinterLineWeights", False),
            "pdf_marks": g.GetBool("PdfBookmarks", True)}


def set_pdf_options(color=None, high=None, header_footer=None, printer_weights=None, bookmarks=None):
    """PDF Export Options: Export PDF in color, High quality lines, Print header/footer, Use specified printer
    line weights (the File > Print Line Weights), Include bookmarks (the sheets and their views)."""
    g = App.ParamGet(PARAM)
    for key, val in (("PdfColor", color), ("PdfHighQuality", high), ("PdfHeaderFooter", header_footer),
                     ("PdfPrinterLineWeights", printer_weights), ("PdfBookmarks", bookmarks)):
        if val is not None:
            g.SetBool(key, bool(val))


def set_dxf_options(version=None, scale11=None, splines=None, font=None, line_styles=None, merge=None,
                    merge_distance=None, views_blocks=None, hidden_layers=None):
    """DXF/DWG Export Options: Version, Scale output 1:1, Splines (as splines / polylines), Fonts, Line styles
    (AutoCAD standard styles / custom styles: the hidden lines' linetype), End points merge (Enable merging,
    Merge distance mm), Export entities on hidden layers."""
    g = App.ParamGet(PARAM)
    if hidden_layers is not None:
        g.SetBool("DxfHiddenLayers", bool(hidden_layers))
    if views_blocks is not None:
        g.SetBool("DxfViewsAsBlocks", bool(views_blocks))     # Export drawing views as blocks (SolidWorks 2025)
    if merge is not None:
        g.SetBool("DxfMergeEnds", bool(merge))
    if merge_distance is not None:
        g.SetFloat("DxfMergeDistance", max(0.0, float(merge_distance)))
    if line_styles is not None:
        g.SetString("DxfLineStyles", line_styles)
    if version is not None:
        g.SetString("DxfVersion", version)
    if scale11 is not None:
        g.SetBool("DxfScale11", bool(scale11))
    if splines is not None:
        g.SetString("DxfSplines", splines)
    if font is not None:
        g.SetString("DxfFont", font)


def output_scale(page):
    """Scale output 1:1: the factor that brings the sheet's views back to full size (their common scale, else the
    sheet's)."""
    scales = set()
    for v in page.Views:
        if v.isDerivedFrom("TechDraw::DrawViewPart") and not getattr(v, "SWShadeOf", ""):
            try:
                scales.add(round(float(v.Scale), 9))
            except Exception as _fw_err:
                _fw_log("drawexport.py:108", _fw_err)
    k = scales.pop() if len(scales) == 1 else float(getattr(page, "Scale", 1.0) or 1.0)
    return 1.0 / k if k else 1.0


def set_options(pdf=None, dxf=None, selected=None):
    g = App.ParamGet(PARAM)
    if pdf is not None:
        g.SetString("PdfSheets", pdf)
    if dxf is not None:
        g.SetString("DxfSheets", dxf)
    if selected is not None:
        g.SetString("Selected", "\n".join(selected))


def sheets_for(doc, writer, opts=None):
    opts = opts or options()
    every = pages(doc)
    cur = current_page(doc)
    if writer == "pdf":
        how = opts["pdf"]
        if how == "All sheets":
            return every
        if how == "Selected sheets":
            chosen = [p for p in every if p.Label in opts["selected"]]
            return chosen or ([cur] if cur else [])
        return [cur] if cur else []
    if opts["dxf"] in ("All sheets to separate files", "All sheets to one file"):
        return every
    return [cur] if cur else []


class _NoPrint:
    """Layers set not to print are hidden while exporting, and the drawing's own units are in force."""

    def __init__(self, doc):
        from . import drawunits
        self.doc = doc
        self.hidden = []
        self.units = drawunits.in_units_of(doc)

    def __enter__(self):
        from . import drawunits
        others = drawunits.others_units(self.doc)
        self.units.__enter__()
        if others:
            drawunits.redraw(self.doc)
        for o in P.non_printing(self.doc):
            try:
                if o.ViewObject is not None and o.ViewObject.Visibility:
                    o.ViewObject.Visibility = False
                    self.hidden.append(o)
            except Exception as _fw_err:
                _fw_log("drawexport.py:154", _fw_err)
        if self.hidden:
            QtWidgets.QApplication.processEvents()
        return self

    def __exit__(self, *_):
        for o in self.hidden:
            try:
                o.ViewObject.Visibility = True
            except Exception as _fw_err:
                _fw_log("drawexport.py:164", _fw_err)
        self.units.__exit__(None, None, None)


class _LayersOut:
    """While a DXF or DWG is written: what is hidden with its layer is drawn, as it goes out on that layer, which is off in
    the file. gone: {sheet's name: the names of what the file does not hold}. With "Export entities on hidden layers"
    unticked these are left out too."""

    def __init__(self, doc, sheets, opts):
        from . import drawdxfnotes, drawextras
        out = opts.get("hidden_layers", True)
        self.doc, self.shown = doc, []
        self.gone = {page.Name: drawdxfnotes.hidden(page, out) for page in sheets}
        for page in sheets if out else ():
            off = drawdxfnotes.layers_off(page)
            for o in drawdxfnotes._tree(page) if off else ():
                if o.Name not in self.gone[page.Name] and drawextras.layer_of(o) in off and not o.ViewObject.Visibility:
                    self.shown.append(o)

    def __enter__(self):
        from . import drawready
        if self.shown:
            self.clean = not Gui.getDocument(self.doc.Name).Modified
            try:
                for o in self.shown:
                    o.ViewObject.Visibility = True
                QtWidgets.QApplication.processEvents()
                drawready.settle()
            except Exception:
                self.__exit__()
                raise
        return self

    def __exit__(self, *_):
        for o in self.shown:
            try:
                o.ViewObject.Visibility = False
            except Exception as _fw_err:
                _fw_log("drawexport.py:layers off again", _fw_err)
        if self.shown and self.clean:
            Gui.getDocument(self.doc.Name).Modified = False


def _size(page):
    """The sheet's paper (mm); a sheet with no sheet format, or an empty one, prints on Letter landscape."""
    try:
        w, h = float(page.Template.Width), float(page.Template.Height)
        if w > 0 and h > 0:
            return w, h
    except Exception as _fw_err:
        _fw_log("drawexport.py:size", _fw_err)
    return 279.4, 215.9


@contextlib.contextmanager
def window_stays():
    """The sheets drawn meanwhile come to the front one by one: at the end the window is in front that was."""
    area = Gui.getMainWindow().findChild(QtWidgets.QMdiArea)
    front = area.activeSubWindow()
    try:
        yield
    finally:
        if front is not None and front in area.subWindowList():
            area.setActiveSubWindow(front)


def _scene(page):
    from . import drawsheet
    # the scene of the sheet's open window, that window brought to the front (not TechDraw's doubleClicked: on an
    # open sheet it emptied the scene, bench FreeCAD 1.1); a sheet with no window yet is opened
    scene = _tdscene().scene_for_page(page)
    sub = drawsheet.sheet_window(scene)
    if sub is not None:
        mdi = Gui.getMainWindow().findChild(QtWidgets.QMdiArea)
        if mdi is not None and mdi.activeSubWindow() is not sub:
            mdi.setActiveSubWindow(sub)
    else:
        drawsheet.show_page(page)
        QtWidgets.QApplication.processEvents()
        scene = _tdscene().scene_for_page(page)
    QtWidgets.QApplication.processEvents()
    # a sheet window opened just now fills its scene over the next event loops: wait until its item count settles
    # (items are only counted: touching TechDraw's items from Python, e.g. parentItem(), could delete them)
    if scene is not None and list(getattr(page, "Views", []) or []):
        import time
        end, last, same = time.time() + 5.0, -1, 0
        while time.time() < end and same < 3:
            try:
                n = len(scene.items())
            except Exception:
                break
            same = same + 1 if n == last and n > 0 else 0
            last = n
            QtWidgets.QApplication.processEvents(QtCore.QEventLoop.AllEvents, 50)
            time.sleep(0.03)
        from . import drawcrop
        drawcrop.place(page)
    return scene


def _fields_current(doc):
    try:
        from . import drawsheet
        drawsheet.fields_current(doc)       # every sheet's title block as it is now (SHEET n OF m)
    except Exception as _fw_err:
        _fw_log("drawexport.py:212", _fw_err)


def write_pdf(doc, path, sheets, opts=None):
    """One PDF: a page per sheet at its paper size (in colour or black and white, high quality lines or not, with
    the Print Header/Footer when asked)."""
    _fields_current(doc)
    # white paper: the sheet's own paper (TechDraw's PageColor, grey on screen) is hidden with the sheet format
    # while drawpdftext writes it; changing PageColor made TechDraw rebuild every sheet's scene
    return _write_pdf(doc, path, sheets, opts)


_COLOUR = re.compile(r'\b(fill|stroke)="(#[0-9a-fA-F]{6})"')
_IMAGE = re.compile(r'(xlink:href|href)="data:image/(png|jpeg|jpg);base64,([^"]+)"')
_OPACITY = re.compile(r'\s(?:fill-|stroke-)?opacity="[^"]*"')
_GRADIENT = re.compile(r"(<(?:linear|radial)Gradient\b[^<>]*>)(.*?)(</(?:linear|radial)Gradient>)", re.S)
MONO = {}      # checks: what the last black and white page was written as ("vector", "images")


def _gray(hexcol, opacity=1.0):
    r, g, b = int(hexcol[1:3], 16), int(hexcol[3:5], 16), int(hexcol[5:7], 16)
    y = 0.299 * r + 0.587 * g + 0.114 * b
    return 255 - (255 - y) * max(0.0, min(1.0, opacity))       # as it shows over the white sheet


def _attributes(tag):
    return dict(re.findall(r'\b([a-z-]+)="([^"]*)"', tag))


def _opaque(attrs, key):
    try:
        return float(attrs.get(key, "1"))
    except ValueError:
        return 1.0


def _mono_colour(hexcol, opacity, area=True):
    """Black or white; none for an area one sees through, which would cover the lines and texts in it."""
    if opacity < 0.5 and area:
        return "none"
    if _gray(hexcol, opacity) <= 235:
        return "#000000"
    return "#ffffff" if opacity >= 0.5 else "none"


def _mono_picture(m, opacity):
    from . import drawprint
    img = QtGui.QImage.fromData(QtCore.QByteArray.fromBase64(m.group(3).encode("ascii")))
    if img.isNull():
        return m.group(0)
    base = QtGui.QImage(img.size(), QtGui.QImage.Format_ARGB32)
    base.fill(QtCore.Qt.white)
    p = QtGui.QPainter(base)
    p.setOpacity(opacity)
    p.drawImage(0, 0, img)
    p.end()
    out = drawprint.mono(base)
    if img.hasAlphaChannel() or opacity < 0.5:      # nothing where the picture lets the sheet through
        alpha, size = img.convertToFormat(QtGui.QImage.Format_Alpha8), out.sizeInBytes()
        mask = bytes(255 if not gray or a * opacity >= 127.5 else 0
                     for gray, a in zip(bytes(out.constBits())[:size], bytes(alpha.constBits())[:size]))
        shown = QtGui.QImage(mask, out.width(), out.height(), out.bytesPerLine(), QtGui.QImage.Format_Alpha8)
        out = out.convertToFormat(QtGui.QImage.Format_ARGB32)
        out.setAlphaChannel(shown)
    buf = QtCore.QBuffer()
    buf.open(QtCore.QIODevice.WriteOnly)
    out.save(buf, "PNG")
    MONO["images"] = MONO.get("images", 0) + 1
    return '%s="data:image/png;base64,%s"' % (m.group(1), bytes(buf.data().toBase64()).decode("ascii"))


def _mono_gradient(m):
    """A gradient with a hard step wherever it passes from (nearly) white to darker or back."""
    stops = []
    for t in re.findall(r"<stop\b[^<>]*>", m.group(2)):
        attrs = _attributes(t)
        opacity = _opaque(attrs, "stop-opacity")
        stops.append((float(attrs["offset"]), _gray(attrs["stop-color"], opacity), _mono_colour(attrs["stop-color"], opacity)))
    out = []
    for n, (at, gray, colour) in enumerate(stops):
        if n and (gray > 235) != (stops[n - 1][1] > 235):
            at0, gray0, colour0 = stops[n - 1]
            step = at0 + (at - at0) * (235 - gray0) / (gray - gray0)
            out += [(step, colour0), (step, colour)]
        out.append((at, colour))
    return m.group(1) + "".join('<stop offset="%.6g" stop-color="%s" stop-opacity="%d"/>' % (
        at, colour.replace("none", "#ffffff"), colour != "none") for at, colour in out) + m.group(3)


def mono_svg(svg):
    """An SVG (Qt's SVG generator's) in black and white as SolidWorks prints it: every colour not (nearly) white
    is black; pictures (shaded views) and gradients through the same threshold. Areas less than half opaque are left out."""
    group = 1.0             # Qt writes its groups one after the other: how opaque the last one is

    def tag(m):
        nonlocal group
        t = m.group(0)
        picture = _IMAGE.search(t)
        if picture:
            return t[:picture.start()] + _mono_picture(picture, group) + t[picture.end():]
        attrs = _attributes(t)
        if t.startswith("<g"):
            group = _opaque(attrs, "opacity")
        return _COLOUR.sub(lambda c: '%s="%s"' % (c.group(1), _mono_colour(
            c.group(2), _opaque(attrs, c.group(1) + "-opacity") * group, c.group(1) == "fill" and not t.startswith("<text"))),
            _OPACITY.sub("", t))
    return re.sub(r"<[a-zA-Z][^<>]*>", tag, _GRADIENT.sub(_mono_gradient, svg))


def mono_vector(page, scene, painter, target, src, high=True, also=None):
    """The sheet's scene in black and white, kept as lines and text paths (SolidWorks' black and white PDF is
    vector): drawn through Qt's SVG generator, recoloured, and drawn back with Qt's SVG renderer. also(painter, target),
    if given, draws over it. False if it could not be made (the caller then draws a black and white picture)."""
    MONO.clear()
    try:
        import io
        from . import drawpdftext, drawsvg
        pieces = []
        whole = QtCore.QRectF(0, 0, target.width(), target.height())
        for frames, svg in drawsvg.Drawn(page, scene, src, target.width(), target.height(), high,
                                         also and (lambda p: also(p, whole))).documents():
            svg = mono_svg(svg)
            MONO["svg"] = MONO.get("svg", "") + svg
            # Qt's SVG renderer writes text into a PDF as outlines: the texts are taken out and written as real text
            data, texts = drawpdftext.split_svg(io.BytesIO(svg.encode("utf-8")))
            if drawsvg.is_pdf(painter):
                data = drawsvg.outlined(data)[0]
            r = drawsvg.QtSvg.QSvgRenderer(QtCore.QByteArray(data))
            if not r.isValid():
                return False
            pieces.append((frames, r, texts))
        painter.fillRect(target, QtCore.Qt.white)
        vb = [0.0, 0.0, float(target.width()), float(target.height())]
        MONO["texts"] = 0
        for frames, r, texts in pieces:
            painter.save()
            for frame in frames:
                painter.setClipPath(frame.translated(target.topLeft()), QtCore.Qt.IntersectClip)
            r.render(painter, target)
            MONO["texts"] += drawpdftext.draw_texts(painter, QtCore.QRectF(target), vb, texts)
            painter.restore()
        MONO["vector"] = True
        return True
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: black and white PDF: %s\n" % error)
        return False


def _write_pdf(doc, path, sheets, opts=None):
    o = opts or options()
    color, high, hf = o.get("pdf_color", True), o.get("pdf_high", True), o.get("pdf_hf", False)
    # TechDraw's own exportPageAsPdf wrote the sheet format's texts as outlines: every PDF goes through the writer
    # below, which writes them as real text (drawpdftext), as SolidWorks' PDF has them
    from . import drawprint, drawpdftext, drawsvg
    writer = QtGui.QPdfWriter(path)
    writer.setResolution(300 if high else 150)
    painter = None
    for n, page in enumerate(sheets):
        w, h = _size(page)
        size = QtGui.QPageSize(QtCore.QSizeF(w, h), QtGui.QPageSize.Millimeter)
        writer.setPageSize(size)
        writer.setPageMargins(QtCore.QMarginsF(0, 0, 0, 0))
        if painter is None:
            painter = QtGui.QPainter(writer)
        elif not writer.newPage():
            break
        scene = _scene(page)
        if scene is None:
            continue
        src = QtCore.QRectF(D.to_scene(0, h), D.to_scene(w, 0))
        target = QtCore.QRectF(0, 0, writer.width(), writer.height())
        painter.setRenderHint(QtGui.QPainter.Antialiasing, bool(high))
        with drawprint.white_paper(scene, page), drawpdftext.RealText(page, scene) as texts, drawprint.only_drawing(scene):
            def also(p, box):
                texts.draw(p, box, src)
            if color:
                with drawsvg.outlines(page, scene, painter):
                    scene.render(painter, target, src, QtCore.Qt.KeepAspectRatio)
                also(painter, target)
            else:                               # Export PDF in color off: black and white, as SolidWorks
                if not mono_vector(page, scene, painter, target, src, high, also):   # its lines stay lines (vector)
                    dpi = 300 if high else 150
                    img = QtGui.QImage(int(w / 25.4 * dpi), int(h / 25.4 * dpi), QtGui.QImage.Format_ARGB32)
                    img.fill(QtCore.Qt.white)
                    p2 = QtGui.QPainter(img)
                    p2.setRenderHint(QtGui.QPainter.Antialiasing, bool(high))
                    box = QtCore.QRectF(0, 0, img.width(), img.height())
                    scene.render(p2, box, src, QtCore.Qt.KeepAspectRatio)
                    also(p2, box)
                    p2.end()
                    painter.drawImage(target, drawprint.mono(img))
        if hf:
            drawprint.draw_header_footer(painter, target, doc, page, n + 1, len(sheets))
    if painter is not None:
        painter.end()
        painter = writer = None
        if o.get("pdf_marks", True):
            from . import pdfmarks
            try:
                pdfmarks.add(path, pdfmarks.of_drawing(sheets))
            except Exception as error:          # the pages are right without them
                App.Console.PrintWarning("FreeCAD: the PDF has no bookmarks: %s\n" % error)
    return [path]


def write_svg(path, page):
    """The sheet as an SVG file (drawsvg says why it isn't FreeCAD's own)."""
    from . import drawsvg
    scene = _scene(page)
    if scene is None:
        raise RuntimeError("the sheet has no window")
    return drawsvg.write(path, page, scene, *_size(page))


def _separate(path, page, n):
    """The file of the sheet that is the n-th to be written, from 0: path itself, then path with the sheet's name."""
    if n == 0:
        return path
    base, ext = os.path.splitext(path)
    name = lambda p: re.sub(r'[\\/:*?"<>|\s]', "_", p.Label)       # what a file's name can't have
    twins = [p.Name for p in pages(page.Document) if name(p).lower() == name(page).lower()]
    twin = "_%d" % (twins.index(page.Name) + 1) if len(twins) > 1 else ""
    return "%s_%s%s%s" % (base, name(page), twin, ext)


def _bend_layer(raw, page):
    """Flat pattern bend lines on their own layer (SolidWorks' BEND_LINES)."""
    try:
        from . import drawdxf
        drawdxf.bend_layer(raw, drawdxf.bend_segments(page))
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: DXF bend lines: %s\n" % error)


def _sheet(page, o, gone=None):
    """What the sheet shows that TechDraw's DXF has not, or has otherwise (drawdxfnotes.Sheet)."""
    from . import drawdxf, drawdxfnotes
    try:
        return drawdxfnotes.sheet(page, o.get("font", "TrueType"), o.get("version", drawdxf.DEFAULT_VERSION) == "R12", gone)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: the notes, symbols and tables of %s are not in the DXF: %s\n" %
                                 (page.Label, error))
        return drawdxfnotes.Sheet(page, gone)


def _extra(page, o, sheet):
    """What SolidWorks writes that TechDraw's DXF leaves out: the view labels and the section views' hatch, the
    sheet format (its lines and title block texts, on layer FORMAT), the views' centre marks (centre linetype), and the
    notes, symbols, balloons, tables, section lines and detail circles (drawdxfnotes)."""
    from . import drawdxf, drawdxfnotes
    out = []
    try:
        # SECTION A-A, DETAIL B ... under their views
        out += drawdxf.view_captions(page, skip=sheet.hidden | sheet.captions)
        out += drawdxf.section_hatches(page, skip=sheet.hidden)
    except Exception as _fw_err:
        _fw_log("drawexport.py:extra labels/hatch", _fw_err)
    try:
        from . import drawpdftext
        tpl = page.Template
        path = drawpdftext.format_file(page) if tpl is not None else None
        off = not o.get("hidden_layers", True) and drawdxf.FORMAT_LAYER in drawdxfnotes.layers_off(page)
        if tpl is not None and path and os.path.isfile(path) and getattr(page, "SWFormatShown", True) is not False and not off:
            out += drawdxfnotes.format_entities(path, dict(getattr(tpl, "EditableTexts", {}) or {}),
                                                font=o.get("font", "TrueType"))
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: DXF sheet format: %s\n" % error)
    try:
        styles = o.get("line_styles", drawdxf.LINE_STYLES[0])
        out += [e for e in drawdxf.center_marks(page, drawdxf.center_linetype(styles))
                if drawdxf._tag(e, 8) not in sheet.hidden]
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: DXF centre marks: %s\n" % error)
    return out + sheet.entities


def _layers(page):
    """The views on the drawing's layers (layer 0 when none), as SolidWorks writes them; line weights from
    Document Properties > Line Thickness."""
    from . import drawdxf
    try:
        from . import drawdocprops as DP
        doc = page.Document
        vis = DP._thick(DP.prop(doc, "lf_visible"))           # Line Font > Visible Edges
        thin = DP.thickness_mm("Thin", 0.18, doc)
    except Exception:
        vis, thin = 0.35, 0.18
    try:
        layers = drawdxf.sheet_layers(page, vis, thin)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: DXF layers: %s\n" % error)
        return None
    m = map_options()
    if m is None:
        return layers
    try:
        return apply_map(layers, kinds_of(page), m, drawdxf.layer_record, drawdxf.aci, drawdxf.FORMAT_LAYER)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: DXF custom map: %s\n" % error)
        return layers


# --------------------------------------------------------------------------- Custom map to DXF/DWG
# As SOLIDWORKS's DXF/DWG Export Options > Custom map: each drawing layer to a DXF/DWG layer (and colour), and what
# sits on no layer of its own (views, dimensions, annotations, tables, the sheet format) to a layer by its kind.
# Off: no map row in the dialog, and the layers go out as before.
DXF_CUSTOM_MAP = True
MAP_ENTITIES = ("Views", "Dimensions", "Annotations", "Tables", "Sheet format")
_HEX = re.compile(r"^#[0-9a-fA-F]{6}$")
_NOT_IN_LAYER_NAMES = re.compile(r'[<>/\\":;?*|,=`]')        # AutoCAD refuses a file with such a layer name


def _layer_name(text):
    return _NOT_IN_LAYER_NAMES.sub("_", str(text or "").strip())


def map_options():
    """The custom map ({"enabled", "layers": {drawing layer: {"name", "colour"}}, "entities": {kind: layer}}) while
    DXF_CUSTOM_MAP is on and the map is enabled, else None."""
    if not DXF_CUSTOM_MAP:
        return None
    import json
    try:
        m = json.loads(App.ParamGet(PARAM).GetString("DxfMap", "") or "{}")
    except ValueError:
        return None
    return clean_map(m) if m.get("enabled") else None


def clean_map(m):
    """The map with only usable rows: layer names a DXF file can have, colours #rrggbb or none."""
    out = {"enabled": bool(m.get("enabled")), "layers": {}, "entities": {}}
    for src, row in dict(m.get("layers") or {}).items():
        row = row if isinstance(row, dict) else {"name": row}
        name = _layer_name(row.get("name"))
        colour = str(row.get("colour") or "").strip()
        if name or _HEX.match(colour):
            out["layers"][str(src)] = {"name": name, "colour": colour if _HEX.match(colour) else ""}
    for kind, layer in dict(m.get("entities") or {}).items():
        if kind in MAP_ENTITIES and _layer_name(layer):
            out["entities"][kind] = _layer_name(layer)
    return out


def set_map(m):
    import json
    App.ParamGet(PARAM).SetString("DxfMap", json.dumps(clean_map(m)))


def stored_map():
    import json
    try:
        return clean_map(json.loads(App.ParamGet(PARAM).GetString("DxfMap", "") or "{}"))
    except ValueError:
        return clean_map({})


def entity_kind(o):
    """The custom map's kind of a sheet object (for what is on no layer of its own)."""
    if o.isDerivedFrom("TechDraw::DrawViewPart"):
        return "Views"
    if o.isDerivedFrom("TechDraw::DrawViewDimension") or o.isDerivedFrom("TechDraw::DrawViewDimExtent"):
        return "Dimensions"
    if o.isDerivedFrom("TechDraw::DrawViewSpreadsheet") or getattr(o, "SWTable", ""):
        return "Tables"
    return "Annotations"


def kinds_of(page):
    out = {}

    def visit(o):
        if o is None or o.Name in out:
            return
        try:
            out[o.Name] = entity_kind(o)
        except Exception:
            out[o.Name] = "Annotations"
        for ch in list(getattr(o, "Views", []) or []):
            visit(ch)
    for o in list(page.Views or []):
        visit(o)
    return out


def _record_name(rec):
    return next((v for c, v in rec if c == 2), "")


def apply_map(layers, kinds, m, record=None, aci=None, format_layer="FORMAT"):
    """layers ({"rename", "records", "weights"}, drawdxf.sheet_layers) with the custom map m applied: objects
    renamed onto their mapped layers, the LAYER records renamed / recoloured, a record for each new layer.
    record(name, colour) makes a LAYER record, aci(colour) a colour index. Without a map: layers as given."""
    if not m or not layers:
        return layers
    lmap, emap = m.get("layers") or {}, m.get("entities") or {}

    def target(layer, kind):
        if layer == "0" and emap.get(kind):
            layer = emap[kind]
        elif layer == format_layer and emap.get("Sheet format"):
            layer = emap["Sheet format"]
        row = lmap.get(layer)
        return (row.get("name") or layer) if row else layer
    rename = {obj: target(layer, kinds.get(obj, "Annotations")) for obj, layer in (layers.get("rename") or {}).items()}
    # what the export adds itself (_extra) is on these two when it has no object: the sheet format
    rename[format_layer], rename["0"] = target(format_layer, "Sheet format"), target("0", "Views")
    records, have = [], set()
    for rec in layers.get("records") or []:
        src = _record_name(rec)
        row = lmap.get(src) or {}
        name = row.get("name") or src
        if name in have:
            continue
        new = [(2, name) if c == 2 else (c, v) for c, v in rec]
        if row.get("colour") and aci is not None:
            sign = -1 if any(c == 62 and str(v).startswith("-") for c, v in rec) else 1
            new = [(62, str(sign * aci(row["colour"]))) if c == 62 else (c, v) for c, v in new]
        records.append(new)
        have.add(name)
    for name in sorted(set(rename.values()) - have):
        colour = next((r.get("colour") for r in lmap.values() if r.get("name") == name and r.get("colour")),
                      "") or "#000000"
        if record is not None:
            records.append(record(name, colour))
            have.add(name)
    return {"rename": rename, "records": records, "weights": dict(layers.get("weights") or {}),
            "own": {src: row["name"] for src, row in lmap.items() if row.get("name")}}


class MapDialog(QtWidgets.QDialog):
    """Custom map to DXF/DWG: the drawing's layers and the kinds of what is on no layer, each to a DXF/DWG layer."""

    def __init__(self, doc, parent=None):
        super().__init__(parent)
        self.setObjectName("SWExportDxfMapDialog")
        self.setWindowTitle("Custom Map to DXF/DWG")
        m = stored_map()
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(QtWidgets.QLabel("Layers:", self))
        names = []
        try:
            from . import drawextras as DX
            for p in pages(doc):
                for n, _c, _on in DX.layers(p):
                    if n not in ("-None-", "0") and n not in names:
                        names.append(n)
        except Exception as _fw_err:
            _fw_log("drawexport.py:map layers", _fw_err)
        if "FORMAT" not in names:
            names.append("FORMAT")
        self.layers = QtWidgets.QTableWidget(len(names), 3, self)
        self.layers.setObjectName("SWExportDxfMapLayers")
        self.layers.setHorizontalHeaderLabels(["Drawing layer", "DXF/DWG layer", "Color (#rrggbb)"])
        for r, n in enumerate(names):
            it = QtWidgets.QTableWidgetItem(n)
            it.setFlags(it.flags() & ~QtCore.Qt.ItemIsEditable)
            self.layers.setItem(r, 0, it)
            row = m["layers"].get(n, {})
            self.layers.setItem(r, 1, QtWidgets.QTableWidgetItem(row.get("name", "")))
            self.layers.setItem(r, 2, QtWidgets.QTableWidgetItem(row.get("colour", "")))
        lay.addWidget(self.layers)
        lay.addWidget(QtWidgets.QLabel("Items on no layer:", self))
        self.entities = QtWidgets.QTableWidget(len(MAP_ENTITIES), 2, self)
        self.entities.setObjectName("SWExportDxfMapEntities")
        self.entities.setHorizontalHeaderLabels(["Item", "DXF/DWG layer"])
        for r, k in enumerate(MAP_ENTITIES):
            it = QtWidgets.QTableWidgetItem(k)
            it.setFlags(it.flags() & ~QtCore.Qt.ItemIsEditable)
            self.entities.setItem(r, 0, it)
            self.entities.setItem(r, 1, QtWidgets.QTableWidgetItem(m["entities"].get(k, "")))
        lay.addWidget(self.entities)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel, self)
        bb.accepted.connect(self.ok)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.resize(520, 460)

    def value(self):
        def text(t, r, c):
            it = t.item(r, c)
            return it.text().strip() if it is not None else ""
        layers = {text(self.layers, r, 0): {"name": text(self.layers, r, 1), "colour": text(self.layers, r, 2)}
                  for r in range(self.layers.rowCount())}
        entities = {text(self.entities, r, 0): text(self.entities, r, 1) for r in range(self.entities.rowCount())}
        return {"enabled": stored_map()["enabled"], "layers": layers, "entities": entities}

    def ok(self):
        set_map(self.value())
        self.accept()


def view_blocks(page, taken=None, suffix=""):
    """Export drawing views as blocks: {TechDraw layer (object name): block name} for each model view on the sheet,
    its dimensions, balloons and annotations attached to it included."""
    from . import drawdxf
    taken = set() if taken is None else taken
    out = {}
    views = [v for v in page.Views if v.isDerivedFrom("TechDraw::DrawViewPart") and not getattr(v, "SWShadeOf", "")]
    for v in views:
        out[v.Name] = drawdxf.block_name(v.Label + suffix, taken)
    for o in page.Views:
        if o.Name in out:
            continue
        home = None
        try:
            if o.isDerivedFrom("TechDraw::DrawViewDimension") and o.References2D:
                home = o.References2D[0][0]
            elif hasattr(o, "SourceView"):
                home = o.SourceView
            elif hasattr(o, "BaseView"):
                home = o.BaseView
        except Exception:
            home = None
        if home is None:
            try:
                from . import drawattach
                home = drawattach.attached_to(o)
            except Exception:
                home = None
        if home is not None and getattr(home, "Name", None) in out:
            out[o.Name] = out[home.Name]
    return out


def _vblocks(pages, o):
    if not o.get("views_blocks"):
        return None
    taken = set()
    return [view_blocks(p, taken, "" if n == 0 else "_" + p.Label) for n, p in enumerate(pages)]


def _merge(o):
    """The End points merge distance for drawdxf.convert (0 = Enable merging off)."""
    return float(o.get("merge_distance", 0.0)) if o.get("merge") else 0.0


def _hidden(page, o):
    """The sheet's hidden lines for the DXF (in the Line styles' dashed linetype), or None."""
    from . import drawdxf
    try:
        lines = drawdxf.hidden_lines(page)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: DXF hidden lines: %s\n" % error)
        return None
    if not lines:
        return None
    return {"lines": [(0.0, g) for g in lines],
            "linetype": drawdxf.hidden_linetype(o.get("line_styles", drawdxf.LINE_STYLES[0]))}


def _looks(page, o):
    """The sheet's lines with a colour, a thickness, a style or a layer of their own (drawdxf.line_looks)."""
    from . import drawdxf, drawdxfnotes
    try:
        without = () if o.get("hidden_layers", True) else drawdxfnotes.layers_off(page)
        return drawdxf.line_looks(page, o.get("line_styles", drawdxf.LINE_STYLES[0]), without)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: the line colors and styles of %s are not in the DXF: %s\n" % (page.Label, error))
        return {}


def _techdraw_dxf(page, folder):
    """The path of page as TechDraw writes it, with its cropped views in their place and its bend lines on their layer."""
    import TechDraw
    from . import drawcropdxf, drawdxf
    raw = os.path.join(folder, page.Name + ".dxf")
    TechDraw.writeDXFPage(page, raw)
    drawdxf.one_line_texts(raw)
    drawcropdxf.crop_file(raw, page)
    _bend_layer(raw, page)
    return raw


def write_dxf(doc, path, sheets, dwg=False, opts=None):
    _fields_current(doc)
    o = opts or options()
    import tempfile
    with _LayersOut(doc, sheets, o) as layers, tempfile.TemporaryDirectory(prefix="fw_dxf_", ignore_cleanup_errors=True) as folder:
        return _write_dxf(doc, path, sheets, dwg, o, layers.gone, folder)


def _write_dxf(doc, path, sheets, dwg, o, gone, folder):
    from . import drawdxf
    out = []
    if o.get("dxf") == "All sheets to one file" and len(sheets) > 1:
        return [_write_one_dxf(path, sheets, dwg, o, gone, folder)]
    for n, page in enumerate(sheets):
        target = _separate(path, page, n)
        raw = _techdraw_dxf(page, folder)
        k = output_scale(page) if o.get("scale11") else 1.0
        units, size = drawdxf.doc_units(doc)        # units105: written in the drawing's own units
        k /= size
        version, splines = o.get("version", drawdxf.DEFAULT_VERSION), o.get("splines", "Splines") == "Splines"
        font = o.get("font", "TrueType")
        sheet = _sheet(page, o, gone.get(page.Name))
        if dwg:
            from . import saveas
            tmp = os.path.join(folder, page.Name + " sheet.dxf")
            drawdxf.convert(raw, tmp, version, k, splines, font, hidden=_hidden(page, o), merge=_merge(o) / size,
                            extra=_extra(page, o, sheet), layers=_layers(page), view_blocks=_vblocks([page], o),
                            units=units, sheets=[sheet], looks=[_looks(page, o)])
            saveas.to_dwg(tmp, target)      # the ODA converter names its file after the DXF
        else:
            drawdxf.convert(raw, target, version, k, splines, font, hidden=_hidden(page, o), merge=_merge(o) / size,
                            extra=_extra(page, o, sheet), layers=_layers(page), view_blocks=_vblocks([page], o),
                            units=units, sheets=[sheet], looks=[_looks(page, o)])
        out.append(target)
    return out


SHEET_GAP = 20.0      # mm between sheets laid side by side in one DXF / DWG


def _write_one_dxf(path, sheets, dwg, o, gone, folder):
    """All sheets to one file: every sheet in the same DXF / DWG, side by side from left to right."""
    from . import drawdxf
    raws, x = [], 0.0
    for page in sheets:
        raws.append((_techdraw_dxf(page, folder), x))
        x += _size(page)[0] + SHEET_GAP
    k = output_scale(sheets[0]) if o.get("scale11") else 1.0
    units, size = drawdxf.doc_units(sheets[0].Document)        # units105
    k /= size
    version, splines = o.get("version", drawdxf.DEFAULT_VERSION), o.get("splines", "Splines") == "Splines"
    font = o.get("font", "TrueType")
    target = path
    if dwg:
        target = os.path.join(folder, "all sheets.dxf")
    lines = []
    for page, (_r, dx) in zip(sheets, raws):
        h = _hidden(page, o)
        if h:
            lines += [(dx, g) for _x, g in h["lines"]]
    hidden = dict(_hidden(sheets[0], o) or {}, lines=lines) if lines else None
    extra, layers = [], {"rename": {}, "records": [], "weights": {}}
    shows = [_sheet(page, o, gone.get(page.Name)) for page in sheets]
    for page, (_r, dx), sheet in zip(sheets, raws, shows):
        extra += [drawdxf.shift_entity(e, dx) for e in _extra(page, o, sheet)]
        got = _layers(page) or {}
        layers["rename"].update(got.get("rename", {}))
        layers["weights"].update(got.get("weights", {}))
        have = {drawdxf._name(r) for r in layers["records"]}
        layers["records"] += [r for r in got.get("records", []) if drawdxf._name(r) not in have]
    drawdxf.convert(raws[0][0], target, version, k, splines, font, more=raws[1:], hidden=hidden, merge=_merge(o) / size,
                    extra=extra, layers=layers if layers["records"] else None, view_blocks=_vblocks(sheets, o),
                    units=units, sheets=shows, looks=[_looks(page, o) for page in sheets])
    if dwg:
        from . import saveas
        saveas.to_dwg(target, path)
    return path


def write(doc, path, writer, opts=None):
    """Save As for a drawing: writer is pdf, dxf, dwg, svg or drawimage (JPEG / PNG / Tif). Returns the files
    written."""
    from . import drawready
    _fields_current(doc)
    if writer == "drawimage":
        cur = current_page(doc) or (pages(doc)[:1] or [None])[0]
        if cur is None:
            raise RuntimeError("the drawing has no sheet")
        from . import saveas
        every = [cur]
        if saveas.image_settings()["sheets"] == IMAGE_SHEETS[1]:
            every = pages(doc)
        elif len(pages(doc)) > 1:
            _say("%s holds the sheet %s. For a picture of each sheet: Options, TIF/JPG/PNG, %s." % (
                os.path.basename(path), cur.Label, IMAGE_SHEETS[1]))
        drawready.require(doc, every)
        screen = _screen(cur)
        with window_stays(), _NoPrint(doc):
            return [f for n, page in enumerate(every) for f in write_image(doc, _separate(path, page, n), page, screen)]
    sheets = sheets_for(doc, "pdf" if writer in ("pdf", "svg") else "dxf", opts)
    if not sheets:
        raise RuntimeError("the drawing has no sheet")
    drawready.require(doc, sheets)
    with window_stays(), _NoPrint(doc):
        if writer == "pdf":
            from . import drawprint
            with drawprint.PrintWeights(sheets, (opts or options()).get("pdf_weights", False)):
                return write_pdf(doc, path, sheets, opts)
        if writer in ("dxf", "dwg"):
            return write_dxf(doc, path, sheets, writer == "dwg", opts)
        return [write_svg(_separate(path, page, n), page) for n, page in enumerate(sheets)]


def image_pixels(page, st, screen=None):
    """(width, height, dots per inch) of a sheet saved as a picture: Print capture, the sheet at the DPI; Screen
    capture, the sheet fitted in the graphics area (screen: its (width, height)), None dots per inch."""
    from . import drawprint, pictureout
    w, h = drawprint._sheet_size(page)
    if st.get("output") == "Print capture":
        return pictureout.pixels(w, h, int(st.get("dpi", 300)))
    sw, sh = screen or (1920, 1080)
    k = min(sw / w, sh / h)
    return max(1, int(round(w * k))), max(1, int(round(h * k))), None


def _say(text):
    App.Console.PrintMessage("FreeCAD: %s\n" % text)
    Gui.getMainWindow().statusBar().showMessage(text, 10000)


def _screen(page):
    """(width, height) of the graphics area that shows the sheet, None when it has no window."""
    gv = D.page_view(page)
    if gv is not None and gv.viewport().width() > 10 and gv.viewport().height() > 10:
        return gv.viewport().width(), gv.viewport().height()
    return None


def write_image(doc, path, page, screen=None):
    """Save As JPEG / PNG / Tif for a drawing, as SolidWorks: the active sheet as a picture on white paper, with the
    TIF/JPG/PNG Export Options (Image type RGB / Grayscale / Black and White; Remove background; Screen capture, the
    sheet fitted in the graphics area, or Print capture, the sheet at the DPI). screen: the graphics area's size, when
    it is not the sheet's own. Returns [path]."""
    from . import pictureout, saveas
    st = saveas.image_settings()
    scene = _scene(page)
    if scene is None:
        raise RuntimeError("the sheet has no window")
    pw, ph, dpi = image_pixels(page, st, screen or _screen(page))
    img = sheet_image(page, scene, pw, ph, clear=pictureout.is_clear(st, path))
    pictureout.write(pictureout.toned(img, st["type"]), path, st, dpi)
    return [path]


def sheet_picture(page, width):
    """page's sheet, width pixels wide."""
    with window_stays():
        scene = _scene(page)
        if scene is None:
            raise RuntimeError("the sheet has no window")
        w, h = _size(page)
        return sheet_image(page, scene, width, max(1, int(round(width * h / w))))


def sheet_image(page, scene, pw, ph, clear=False):
    """The sheet as a picture of pw x ph pixels on white paper; clear: without the paper."""
    from . import drawprint
    w, h = drawprint._sheet_size(page)
    src = QtCore.QRectF(D.to_scene(0, h), D.to_scene(w, 0))
    img = QtGui.QImage(pw, ph, QtGui.QImage.Format_ARGB32)
    img.fill(QtCore.Qt.transparent if clear else QtCore.Qt.white)
    picked = list(scene.selectedItems())
    paper = drawprint._white_paper(scene, page)
    edges = [(it, it.pen()) for it, _brush in paper] if clear else []
    for it, _pen in edges:
        it.setBrush(QtGui.QBrush())
        it.setPen(QtGui.QPen(QtCore.Qt.NoPen))
    painter = QtGui.QPainter(img)
    try:
        painter.setRenderHint(QtGui.QPainter.Antialiasing, True)
        with drawprint.only_drawing(scene):
            scene.render(painter, QtCore.QRectF(0, 0, pw, ph), src, QtCore.Qt.KeepAspectRatio)
    finally:
        painter.end()
        for it, brush in paper:
            try:
                it.setBrush(brush)
            except Exception as _fw_err:
                _fw_log("drawexport.py:image paper", _fw_err)
        for it, pen in edges:
            it.setPen(pen)
        for it in picked:
            try:
                it.setSelected(True)
            except Exception as _fw_err:
                _fw_log("drawexport.py:image pick", _fw_err)
    return img if clear else img.convertToFormat(QtGui.QImage.Format_RGB32)     # white paper throughout: no alpha


class ExportOptionsDialog(QtWidgets.QDialog):
    """Save As > Options... for a drawing: which sheets go out."""

    def __init__(self, doc, writer="pdf", parent=None):
        super().__init__(parent or Gui.getMainWindow())
        self.doc = doc
        self.writer = writer
        self.setObjectName("SWExportOptions")
        self.setWindowTitle("Export Options")
        o = options()
        lay = QtWidgets.QVBoxLayout(self)
        pdf = QtWidgets.QGroupBox("PDF: Export", self)
        pl = QtWidgets.QVBoxLayout(pdf)
        self.pdf = {}
        for name in PDF_SHEETS:
            b = QtWidgets.QRadioButton(name, pdf)
            b.setObjectName("SWExportPdf" + name.replace(" ", ""))
            b.setChecked(name == o["pdf"])
            pl.addWidget(b)
            self.pdf[name] = b
        self.list = QtWidgets.QListWidget(pdf)
        self.list.setObjectName("SWExportSheetList")
        for p in pages(doc):
            it = QtWidgets.QListWidgetItem(p.Label)
            it.setFlags(it.flags() | QtCore.Qt.ItemIsUserCheckable)
            it.setCheckState(QtCore.Qt.Checked if p.Label in o["selected"] else QtCore.Qt.Unchecked)
            self.list.addItem(it)
        self.list.setEnabled(self.pdf["Selected sheets"].isChecked())
        self.pdf["Selected sheets"].toggled.connect(self.list.setEnabled)
        pl.addWidget(self.list)
        self.pdf_color = QtWidgets.QCheckBox("Export PDF in color", pdf)
        self.pdf_color.setObjectName("SWExportPdfColor")
        self.pdf_color.setChecked(o["pdf_color"])
        self.pdf_high = QtWidgets.QCheckBox("High quality lines", pdf)
        self.pdf_high.setObjectName("SWExportPdfHighQuality")
        self.pdf_high.setChecked(o["pdf_high"])
        self.pdf_hf = QtWidgets.QCheckBox("Print header/footer", pdf)
        self.pdf_hf.setObjectName("SWExportPdfHeaderFooter")
        self.pdf_hf.setChecked(o["pdf_hf"])
        self.pdf_weights = QtWidgets.QCheckBox("Use specified printer line weights", pdf)
        self.pdf_weights.setObjectName("SWExportPdfPrinterLineWeights")
        self.pdf_weights.setChecked(o.get("pdf_weights", False))
        self.pdf_marks = QtWidgets.QCheckBox("Include bookmarks", pdf)
        self.pdf_marks.setObjectName("SWExportPdfBookmarks")
        self.pdf_marks.setToolTip("The sheets and their views as bookmarks of the PDF")
        self.pdf_marks.setChecked(o.get("pdf_marks", True))
        for b in (self.pdf_color, self.pdf_high, self.pdf_hf, self.pdf_weights, self.pdf_marks):
            pl.addWidget(b)
        lay.addWidget(pdf)
        dxf = QtWidgets.QGroupBox("DXF/DWG: Export", self)
        dl = QtWidgets.QVBoxLayout(dxf)
        self.dxf = {}
        for name in DXF_SHEETS:
            b = QtWidgets.QRadioButton(name, dxf)
            b.setObjectName("SWExportDxf" + name.replace(" ", ""))
            b.setChecked(name == o["dxf"])
            dl.addWidget(b)
            self.dxf[name] = b
        from . import drawdxf
        grid = QtWidgets.QGridLayout()
        self.version = QtWidgets.QComboBox(dxf)
        self.version.setObjectName("SWExportDxfVersion")
        self.version.addItems([v for v, _ in drawdxf.VERSIONS])
        self.version.setCurrentText(o["version"])
        grid.addWidget(QtWidgets.QLabel("Version:", dxf), 0, 0)
        grid.addWidget(self.version, 0, 1)
        self.font = {}
        frow = QtWidgets.QHBoxLayout()
        for name in ("TrueType", "AutoCAD STANDARD"):
            b = QtWidgets.QRadioButton(name, dxf)
            b.setObjectName("SWExportDxfFont" + name.replace(" ", ""))
            b.setChecked(name == o["font"])
            frow.addWidget(b)
            self.font[name] = b
        fbox = QtWidgets.QButtonGroup(dxf)
        for b in self.font.values():
            fbox.addButton(b)
        grid.addWidget(QtWidgets.QLabel("Fonts:", dxf), 1, 0)
        grid.addLayout(frow, 1, 1)
        self.splines = {}
        srow = QtWidgets.QHBoxLayout()
        sbox = QtWidgets.QButtonGroup(dxf)
        for key, name in (("Splines", "Export all splines as splines"),
                          ("Polylines", "Export all splines as polylines")):
            b = QtWidgets.QRadioButton(name, dxf)
            b.setObjectName("SWExportDxf" + key)
            b.setChecked(key == o["splines"])
            sbox.addButton(b)
            srow.addWidget(b)
            self.splines[key] = b
        grid.addWidget(QtWidgets.QLabel("Splines:", dxf), 2, 0)
        grid.addLayout(srow, 2, 1)
        self.line_styles = {}
        lrow = QtWidgets.QHBoxLayout()
        lbox = QtWidgets.QButtonGroup(dxf)
        for name in drawdxf.LINE_STYLES:
            b = QtWidgets.QRadioButton(name, dxf)
            b.setObjectName("SWExportDxf" + name.replace(" ", ""))
            b.setChecked(name == o.get("line_styles", drawdxf.LINE_STYLES[0]))
            lbox.addButton(b)
            lrow.addWidget(b)
            self.line_styles[name] = b
        grid.addWidget(QtWidgets.QLabel("Line styles:", dxf), 3, 0)
        grid.addLayout(lrow, 3, 1)
        mrow = QtWidgets.QHBoxLayout()
        self.merge = QtWidgets.QCheckBox("Enable merging", dxf)
        self.merge.setObjectName("SWExportDxfMerge")
        self.merge.setChecked(bool(o.get("merge")))
        self.merge_distance = QtWidgets.QDoubleSpinBox(dxf)
        self.merge_distance.setObjectName("SWExportDxfMergeDistance")
        self.merge_distance.setDecimals(4)
        self.merge_distance.setRange(0.0001, 100.0)
        self.merge_distance.setSingleStep(0.01)
        self.merge_distance.setSuffix("mm")
        self.merge_distance.setValue(float(o.get("merge_distance", drawdxf.MERGE_DISTANCE)))
        self.merge_distance.setEnabled(self.merge.isChecked())
        self.merge.toggled.connect(self.merge_distance.setEnabled)
        mrow.addWidget(self.merge)
        mrow.addWidget(QtWidgets.QLabel("Merge distance:", dxf))
        mrow.addWidget(self.merge_distance)
        mrow.addStretch(1)
        grid.addWidget(QtWidgets.QLabel("End points merge:", dxf), 4, 0)
        grid.addLayout(mrow, 4, 1)
        dl.addLayout(grid)
        self.scale11 = QtWidgets.QCheckBox("Scale output 1:1", dxf)
        self.scale11.setObjectName("SWExportDxfScale11")
        self.scale11.setChecked(o["scale11"])
        dl.addWidget(self.scale11)
        self.views_blocks = QtWidgets.QCheckBox("Export drawing views as blocks", dxf)     # SolidWorks 2025
        self.views_blocks.setObjectName("SWExportDxfViewsAsBlocks")
        self.views_blocks.setToolTip("Each drawing view, with its annotations, goes out as one block.")
        self.views_blocks.setChecked(bool(o.get("views_blocks")))
        dl.addWidget(self.views_blocks)
        self.hidden_layers = QtWidgets.QCheckBox("Export entities on hidden layers", dxf)
        self.hidden_layers.setObjectName("SWExportDxfHiddenLayers")
        self.hidden_layers.setToolTip("What is on a layer that is off goes out on that layer, which is off in the file as well. "
                                      "Unticked: it is left out.")
        self.hidden_layers.setChecked(bool(o.get("hidden_layers", True)))
        dl.addWidget(self.hidden_layers)
        self.map_on = QtWidgets.QCheckBox("Custom map to DXF/DWG", dxf)
        self.map_on.setObjectName("SWExportDxfMap")
        self.map_on.setToolTip("Each drawing layer, and what is on no layer, to the DXF/DWG layer set in Edit Map.")
        self.map_on.setChecked(stored_map()["enabled"])
        self.map_edit = QtWidgets.QPushButton("Edit Map...", dxf)
        self.map_edit.setObjectName("SWExportDxfMapEdit")
        self.map_edit.clicked.connect(lambda: MapDialog(self.doc, self).exec_())
        mapr = QtWidgets.QHBoxLayout()
        mapr.addWidget(self.map_on)
        mapr.addWidget(self.map_edit)
        mapr.addStretch(1)
        self.map_on.setVisible(DXF_CUSTOM_MAP)         # hidden (never greyed) while the switch is off
        self.map_edit.setVisible(DXF_CUSTOM_MAP)
        dl.addLayout(mapr)
        # R12 has no splines: they go out as polylines
        self.version.currentTextChanged.connect(
            lambda v: (self.splines["Polylines"].setChecked(True) if v == "R12" else None,
                       self.splines["Splines"].setEnabled(v != "R12")))
        self.splines["Splines"].setEnabled(o["version"] != "R12")
        lay.addWidget(dxf)
        pdf.setEnabled(writer in ("pdf", "svg"))
        dxf.setEnabled(writer in ("dxf", "dwg"))
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel, self)
        bb.accepted.connect(self.ok)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def ok(self):
        pdf = next(n for n, b in self.pdf.items() if b.isChecked()) if any(b.isChecked() for b in self.pdf.values()) \
            else "All sheets"
        dxf = next(n for n, b in self.dxf.items() if b.isChecked()) if any(b.isChecked() for b in self.dxf.values()) \
            else "Active sheet only"
        sel = [self.list.item(i).text() for i in range(self.list.count())
               if self.list.item(i).checkState() == QtCore.Qt.Checked]
        set_options(pdf, dxf, sel)
        set_pdf_options(self.pdf_color.isChecked(), self.pdf_high.isChecked(), self.pdf_hf.isChecked(),
                        self.pdf_weights.isChecked(), self.pdf_marks.isChecked())
        set_dxf_options(self.version.currentText(), self.scale11.isChecked(),
                        next((k for k, b in self.splines.items() if b.isChecked()), "Splines"),
                        next((k for k, b in self.font.items() if b.isChecked()), "TrueType"),
                        next((k for k, b in self.line_styles.items() if b.isChecked()), None),
                        self.merge.isChecked(), self.merge_distance.value(), self.views_blocks.isChecked(),
                        self.hidden_layers.isChecked())
        if DXF_CUSTOM_MAP:
            set_map(dict(stored_map(), enabled=self.map_on.isChecked()))
        self.accept()


def _tdscene():
    """tdscene r1: TechDraw's sheet scene, with the FreeCAD 26.3 fallback (getSceneForPage fails to wrap there)."""
    from . import tdscene
    return tdscene
