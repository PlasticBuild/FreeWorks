# SPDX-License-Identifier: LGPL-2.1-or-later
"""interfreport-050: Save Results in the Interference Detection PropertyManager.

SolidWorks (Interference Detection PropertyManager > Results > Save Results): writes an Excel report of the
results: the assembly, the date and the number of interferences, then one row per interference with its two
components, its volume (or Coincident) and a picture of the assembly showing only that interference. Ignored
interferences go in only while Show ignored interferences is on, marked (Ignored).

FreeWorks before: the results lived only in the PropertyManager; closing it lost them.

The workbook is written with the standard library (Office Open XML), so no Excel or extra Python package is
needed. A picture that cannot be taken (no 3D view) is left out of its row; the rest of the report is written.
A .csv name writes the same table without pictures.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/InterferenceSaveResults (bool), on top of
InterferencePM. No restart. interferencepm adds the button when this is on.
"""

from . import viewpixel
import datetime
import os
import tempfile
import zipfile
from xml.sax.saxutils import escape

PARAM = "InterferenceSaveResults"
TITLE = "Interference Detection Report"
HEADERS = ("Interference", "Component 1", "Component 2", "Volume", "Picture")
PIC_W, PIC_H = 320, 240          # pixels
ROW_PIC = 186                    # row height in points for a picture row (240 px)

_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def enabled():
    try:
        import FreeCAD as App
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


# ============================================================================= the report (no GUI)

def table(found, ignored_keys=(), show_ignored=False, unit="mm"):
    """[(k, [Interference, Component 1, Component 2, Volume])] for the results the PropertyManager lists."""
    rows = []
    for k, f in enumerate(found):
        ign = f["key"] in ignored_keys
        if ign and not show_ignored:
            continue
        name = "Interference%d" % (k + 1) + (" (Ignored)" if ign else "")
        about = "about " if f.get("common") is not None and f["common"].isNull() else ""
        vol = "Coincident" if f["coincident"] else "%s%.2f%s^3" % (about, f["volume"], unit)
        rows.append((k, [name, f["labels"][0], f["labels"][1], vol]))
    return rows


def head(asm_label, rows, ignored_count, when=None):
    when = when or datetime.datetime.now()
    live = sum(1 for _k, r in rows if not r[0].endswith("(Ignored)"))
    return [[TITLE], ["Assembly", asm_label], ["Date", when.strftime("%Y-%m-%d %H:%M")],
            ["Interferences", str(live)], ["Ignored interferences", str(ignored_count)], []]


def _col(i):
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def _cell(ref, text, style=0):
    st = ' s="%d"' % style if style else ""
    return '<c r="%s" t="inlineStr"%s><is><t xml:space="preserve">%s</t></is></c>' % (ref, st, escape(str(text)))


def write_xlsx(path, top, header, rows, pictures=None):
    """top: rows of text above the table; header: column names; rows: [[text]]; pictures: {row index: png
    bytes} put in the last column of that row."""
    pictures = {i: p for i, p in (pictures or {}).items() if p}
    sheet_rows = []
    r = 0
    for line in top:
        r += 1
        cells = "".join(_cell("%s%d" % (_col(c), r), t, 1 if (r == 1 or c == 0) else 0) for c, t in enumerate(line))
        sheet_rows.append('<row r="%d">%s</row>' % (r, cells))
    r += 1
    sheet_rows.append('<row r="%d">%s</row>' % (r, "".join(_cell("%s%d" % (_col(c), r), t, 1)
                                                          for c, t in enumerate(header))))
    first = r
    anchors = []
    for i, line in enumerate(rows):
        r += 1
        ht = ' ht="%d" customHeight="1"' % ROW_PIC if i in pictures else ""
        cells = "".join(_cell("%s%d" % (_col(c), r), t) for c, t in enumerate(line))
        sheet_rows.append('<row r="%d"%s>%s</row>' % (r, ht, cells))
        if i in pictures:
            anchors.append((i, r - 1, len(header) - 1))
    cols = '<cols><col min="1" max="1" width="26" customWidth="1"/><col min="2" max="3" width="30" customWidth="1"/>' \
           '<col min="4" max="4" width="16" customWidth="1"/><col min="5" max="5" width="48" customWidth="1"/></cols>'
    drawing = '<drawing r:id="rId1"/>' if anchors else ""
    sheet = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
             '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
             'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
             '%s<sheetData>%s</sheetData>%s</worksheet>' % (cols, "".join(sheet_rows), drawing))
    files = {
        "[Content_Types].xml":
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Default Extension="png" ContentType="image/png"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/styles.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            + ('<Override PartName="/xl/drawings/drawing1.xml" '
               'ContentType="application/vnd.openxmlformats-officedocument.drawing+xml"/>' if anchors else "")
            + '</Types>',
        "_rels/.rels":
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
            'officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml":
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="Interference" sheetId="1" r:id="rId1"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels":
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
            'worksheet" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
            'styles" Target="styles.xml"/></Relationships>',
        "xl/styles.xml":
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<fonts count="2"><font><sz val="11"/><name val="Calibri"/></font>'
            '<font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
            '<fills count="2"><fill><patternFill patternType="none"/></fill>'
            '<fill><patternFill patternType="gray125"/></fill></fills>'
            '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
            '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
            '<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
            '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/></cellXfs>'
            '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
            '</styleSheet>',
        "xl/worksheets/sheet1.xml": sheet,
    }
    if anchors:
        files["xl/worksheets/_rels/sheet1.xml.rels"] = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
            'drawing" Target="../drawings/drawing1.xml"/></Relationships>')
        pics, rels = [], []
        emu = 9525
        for n, (i, row0, col) in enumerate(anchors, 1):
            files["xl/media/image%d.png" % n] = pictures[i]
            rels.append('<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                        'relationships/image" Target="../media/image%d.png"/>' % (n, n))
            pics.append(
                '<xdr:oneCellAnchor><xdr:from><xdr:col>%d</xdr:col><xdr:colOff>0</xdr:colOff><xdr:row>%d</xdr:row>'
                '<xdr:rowOff>0</xdr:rowOff></xdr:from><xdr:ext cx="%d" cy="%d"/>'
                '<xdr:pic><xdr:nvPicPr><xdr:cNvPr id="%d" name="Picture %d"/><xdr:cNvPicPr/></xdr:nvPicPr>'
                '<xdr:blipFill><a:blip r:embed="rId%d"/><a:stretch><a:fillRect/></a:stretch></xdr:blipFill>'
                '<xdr:spPr><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></xdr:spPr></xdr:pic><xdr:clientData/>'
                '</xdr:oneCellAnchor>' % (col, row0, PIC_W * emu, PIC_H * emu, n + 1, n, n))
        files["xl/drawings/drawing1.xml"] = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<xdr:wsDr xmlns:xdr="http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">%s</xdr:wsDr>'
            % "".join(pics))
        files["xl/drawings/_rels/drawing1.xml.rels"] = (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">%s</Relationships>'
            % "".join(rels))
    tmp = path + ".part"
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            z.writestr(name, data if isinstance(data, bytes) else data.encode("utf-8"))
    os.replace(tmp, path)
    return path


def write_csv(path, top, header, rows):
    import csv
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        for line in top:
            w.writerow(line)
        w.writerow(header[:-1])
        for line in rows:
            w.writerow(line)
    return path


# ============================================================================= from the PropertyManager

def _picture(panel, k):
    """A picture of the view showing only result k (as picking its row shows it), or None."""
    try:
        import FreeCADGui as Gui
        gdoc = Gui.getDocument(panel.asm.Document.Name)
        view = gdoc.activeView() if gdoc is not None else None
        if view is None or not hasattr(view, "saveImage"):
            return None
        panel._show(k)
        try:
            viewpixel.fit(view)
        except Exception:
            pass
        fd, tmp = tempfile.mkstemp(suffix=".png")
        os.close(fd)
        try:
            from . import viewpicture
            viewpicture.save(view, tmp, PIC_W, PIC_H, "White")
            with open(tmp, "rb") as f:
                data = f.read()
        finally:
            try:
                os.remove(tmp)
            except OSError:
                pass
        return data if data[:8] == b"\x89PNG\r\n\x1a\n" else None
    except Exception as _fw_err:
        _fw_log("interfreport:picture", _fw_err)
        return None


def default_path(asm):
    doc = asm.Document
    folder = os.path.dirname(doc.FileName) if doc.FileName else os.path.expanduser("~")
    return os.path.join(folder, "%s Interference Results.xlsx" % doc.Label)


def save(panel, path, pictures=True):
    """Write the panel's results to path (.xlsx, or .csv for the table alone). Returns the path."""
    from . import interferencepm as ipm
    keys = ipm.ignored(panel.asm)
    rows = table(panel.found, keys, panel.show_ignored.isChecked())
    ign = sum(1 for f in panel.found if f["key"] in keys)
    top = head(panel.asm.Document.Label, rows, ign)
    if path.lower().endswith(".csv"):
        return write_csv(path, top, HEADERS, [r for _k, r in rows])
    pics = {}
    if pictures:
        try:
            current = panel.picked_index()
        except Exception:
            current = None
        view, cam = None, None
        try:
            import FreeCADGui as Gui
            view = Gui.getDocument(panel.asm.Document.Name).activeView()
            cam = view.getCamera()
        except Exception as _fw_err:
            _fw_log("interfreport:camera", _fw_err)
        for i, (k, _r) in enumerate(rows):
            pics[i] = _picture(panel, k)
        try:
            panel._show(current)                # the view as it was: the picked result, the user's camera
            if view is not None and cam:
                view.setCamera(cam)
        except Exception as _fw_err:
            _fw_log("interfreport:restore", _fw_err)
    return write_xlsx(path, top, HEADERS, [r + [""] for _k, r in rows], pics)


def save_dialog(panel):
    """Save Results: asks where (Excel workbook or CSV), then writes the report."""
    from PySide import QtWidgets
    import FreeCADGui as Gui
    if not panel.found:
        panel.compute()
    path, _f = QtWidgets.QFileDialog.getSaveFileName(Gui.getMainWindow(), "Save Results", default_path(panel.asm),
                                                     "Excel Workbook (*.xlsx);;CSV (*.csv)")
    if not path:
        return None
    if not path.lower().endswith((".xlsx", ".csv")):
        path += ".xlsx"
    try:
        return save(panel, path)
    except Exception as err:
        QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "Save Results", "The report was not saved:\n%s" % err)
        return None
