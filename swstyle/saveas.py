# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Save As and Open boxes: the "Save as type" list for a part, an assembly or a
drawing, in SolidWorks' order, and Open's file types.

Each type in the lists is written (or read) by a real FreeCAD exporter (importer): STEP AP203 and
AP214, IGES, VRML, STL, 3MF, AMF, the picture types, and for a drawing DXF, DWG (when FreeCAD has
a DWG converter) and PDF. SolidWorks' types FreeCAD cannot write (Parasolid, ACIS, eDrawings and
the like) are left out rather than listed and failing. STL has SolidWorks' Options... (binary or
ASCII, resolution Coarse, Fine or Custom with its deviation and angle).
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

import itertools
import os
import re
import time
from collections import namedtuple

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

from swfiles import native_supporting
from . import paths, viewpixel
from .i18n import tr

Qt = QtCore.Qt

# label, patterns, writer. The FreeCAD document type is first, as SolidWorks' own type is.
PART_TYPES = (
    ("FreeCAD Part (*.FCStd)", ("FCStd",), "native"),
    ("SOLIDWORKS Part (*.sldprt)", ("sldprt",), "cad"),     # fh248: the product name only as the format's name
    ("IGES (*.igs)", ("igs", "iges"), "iges"),
    ("STEP AP203 (*.step;*.stp)", ("step", "stp"), "step203"),
    ("STEP AP214 (*.step;*.stp)", ("step", "stp"), "step214"),
    ("STEP AP242 (*.step;*.stp)", ("step", "stp"), "step242"),
    # fh196: SolidWorks' part Save as type order: STEP, IFC, VRML, STL, 3MF, AMF, then Dxf, PDF and the pictures
    ("IFC 4 (*.ifc)", ("ifc",), "ifc"),
    ("IFC 2x3 (*.ifc)", ("ifc",), "ifc23"),
    ("VRML (*.wrl)", ("wrl",), "vrml"),
    ("STL (*.stl)", ("stl",), "stl"),
    ("3D Manufacturing Format (*.3mf)", ("3mf",), "3mf"),
    ("Additive Manufacturing File (*.amf)", ("amf",), "mesh"),
    ("Polygon File Format (*.ply)", ("ply",), "ply"),
    ("Dxf (*.dxf)", ("dxf",), "partdxf"),
    ("Dwg (*.dwg)", ("dwg",), "partdwg"),       # fh265: SolidWorks lists Dwg after Dxf for a part too
    ("Adobe Portable Document Format (*.pdf)", ("pdf",), "partpdf"),
    ("JPEG (*.jpg)", ("jpg", "jpeg"), "image"),
    ("Portable Network Graphics (*.png)", ("png",), "image"),
    ("Tif (*.tif)", ("tif", "tiff"), "image"),
    ("Wavefront OBJ (*.obj)", ("obj",), "mesh"),
    ("glTF (*.glb;*.gltf)", ("glb", "gltf"), "gltf"),
    ("Rhino (*.3dm)", ("3dm",), "cad"),
)
PART_TEMPLATE_TYPE = ("SOLIDWORKS Part Template (*.prtdot)", ("prtdot",), "cad")
ASSEMBLY_TYPES = (("FreeCAD Assembly (*.FCStd)", ("FCStd",), "native"),
                  ("SOLIDWORKS Assembly (*.sldasm)", ("sldasm",), "cad"),
                  ("SOLIDWORKS Assembly Template (*.asmdot)", ("asmdot",), "cad")) + PART_TYPES[1:]    # fh248
DRAWING_TYPES = (
    ("FreeCAD Drawing (*.FCStd)", ("FCStd",), "native"),
    ("SOLIDWORKS Drawing (*.slddrw)", ("slddrw",), "cad"),
    ("SOLIDWORKS Drawing Template (*.drwdot)", ("drwdot",), "cad"),
    ("Dxf (*.dxf)", ("dxf",), "dxf"),
    ("Dwg (*.dwg)", ("dwg",), "dwg"),
    ("Adobe Portable Document Format (*.pdf)", ("pdf",), "pdf"),
    # SolidWorks' drawing Save As also offers the sheet as a picture (drawexport.write_image)
    ("JPEG (*.jpg)", ("jpg", "jpeg"), "drawimage"),
    ("Portable Network Graphics (*.png)", ("png",), "drawimage"),
    ("Tif (*.tif)", ("tif", "tiff"), "drawimage"),
    ("Scalable Vector Graphics (*.svg)", ("svg",), "svg"),
)

# types055: SOLIDWORKS 2024's Save as type list for a part or an assembly does not have these (writer or extension).
# A script can still save them by name; param SaveAsMoreTypes lists them in the box again.
NOT_OFFERED = {"Part": ("step242", "obj", "3dm"), "Assembly": ("step242", "obj", "3dm")}
MORE_TYPES = "SaveAsMoreTypes"

# SolidWorks' Open: All Files, its own types, then the others; each opened by FreeCAD's reader
OPEN_TYPES = (
    ("FreeCAD Files (*.FCStd)", ("FCStd",)),
    # fh248: the format's own name (owner: "SOLIDWORKS" only for file formats); "Part (*.sldprt)" next to
    # "FreeCAD Part" read as the same kind of file
    ("SOLIDWORKS Files (*.sldprt;*.sldasm;*.slddrw)", ("sldprt", "sldasm", "slddrw")),
    ("SOLIDWORKS Part (*.sldprt)", ("sldprt",)),
    ("SOLIDWORKS Part Template (*.prtdot)", ("prtdot",)),
    ("SOLIDWORKS Assembly (*.sldasm)", ("sldasm",)),
    ("SOLIDWORKS Assembly Template (*.asmdot)", ("asmdot",)),
    ("SOLIDWORKS Drawing (*.slddrw)", ("slddrw",)),
    ("SOLIDWORKS Drawing Template (*.drwdot)", ("drwdot",)),
    *((f"{label} (*.{extension})", (extension,)) for extension, label in native_supporting.FORMATS.items()),
    # fh196: SolidWorks' Open order: its own types, Dxf and Dwg, Parasolid, IGES, STEP, IFC, ACIS, VRML, STL, 3MF,
    # then the other CAD programs' types and the mesh files
    ("Dxf (*.dxf)", ("dxf",)),
    ("Dwg (*.dwg)", ("dwg",)),
    ("Parasolid (*.x_t;*.x_b)", ("x_t", "x_b")),
    ("IGES (*.igs;*.iges)", ("igs", "iges")),
    ("STEP AP203/214/242 (*.step;*.stp)", ("step", "stp")),
    ("IFC (*.ifc)", ("ifc",)),
    ("ACIS (*.sat;*.sab)", ("sat", "sab")),
    ("VRML (*.wrl)", ("wrl",)),
    ("STL (*.stl)", ("stl",)),
    ("3D Manufacturing Format (*.3mf)", ("3mf",)),
    ("CATIA V5 (*.CATPart)", ("CATPart",)),
    ("Creo View (*.pvz)", ("pvz",)),
    ("Autodesk Inventor (*.ipt;*.iam)", ("ipt", "iam")),
    ("Rhino (*.3dm)", ("3dm",)),
    ("Fusion 360 (*.f3d)", ("f3d",)),
    ("Mesh Files (*.stl;*.obj;*.off;*.ply;*.3mf;*.amf)", ("stl", "obj", "off", "ply", "3mf", "amf")),
    ("BREP (*.brep;*.brp)", ("brep", "brp")),
)

STL_BINARY = "STLBinary"
STL_RESOLUTION = "STLResolution"      # Coarse, Fine, Custom
STL_DEVIATION = "STLDeviation"        # mm
STL_ANGLE = "STLAngle"                # degrees
STL_UNIT = "STLUnit"                  # SolidWorks' Unit: the units the file's numbers are in
STL_INFO = "STLShowInfo"              # Show STL info before file saving (on, as SolidWorks ships it)
STL_FACET = "STLMaxFacet"             # Define Maximum Facet Size
STL_FACET_SIZE = "STLMaxFacetSize"    # Maximum Size, mm: the longest side a triangle may have
STL_FACET_DEFAULT = 10.0
STL_PREVIEW = "STLPreview"            # Preview before saving file
STL_KEEP_SPACE = "STLKeepSpace"       # Do not translate STL output data to positive space
STL_SINGLE = "STLSingleFile"          # Save all components of an assembly in a single file
# Off by default, as SolidWorks ships it: an assembly's STL is one file per component; ticked (Options...), one file
STL_SINGLE_DEFAULT = False
STL_UNITS = (("Millimeters", 1.0), ("Centimeters", 0.1), ("Meters", 0.001), ("Inches", 1 / 25.4), ("Feet", 1 / 304.8),
             ("Microns", 1000.0))
RESOLUTIONS = {"Coarse": (0.5, 30.0), "Fine": (0.05, 10.0)}
STL_KEYS = {"binary": STL_BINARY, "unit": STL_UNIT, "resolution": STL_RESOLUTION, "deviation": STL_DEVIATION,
            "angle": STL_ANGLE}
# SolidWorks keeps PLY's settings apart from STL's (File Format > PLY)
PLY_KEYS = {"binary": "PLYBinary", "unit": "PLYUnit", "resolution": "PLYResolution", "deviation": "PLYDeviation",
            "angle": "PLYAngle"}
PLY_APPEARANCES = "PLYIncludeAppearances"
AMF_COMPRESS, AMF_MATERIALS, AMF_APPEARANCES = "AMFCompress", "AMFIncludeMaterials", "AMFIncludeAppearances"
AMF_ROWS = ((AMF_COMPRESS, "Compressed file", False), (AMF_MATERIALS, "Include materials", True),
            (AMF_APPEARANCES, "Include appearances", True))

# STEP has its own rows in SolidWorks (they followed the IGES rows here): key, text, default
STEP_WIRE = "STEPWireframe"           # Output as: Wireframe geometry in place of Solid/Surface geometry
STEP_CURVES, STEP_SKETCHES = "STEPCurves", "STEPSketches"
STEP_SPLIT, STEP_SEPARATE = "STEPSplitPeriodic", "STEPSeparateFiles"
STEP_ROWS = ((STEP_CURVES, "Export 3D Curve features", False),
             (STEP_SKETCHES, "Export sketch entities", False),
             (STEP_SPLIT, "Split periodic faces", True),
             (STEP_SEPARATE, "Export assembly components as separate STEP files", False))
STEP_TIPS = {STEP_SPLIT: "Round faces are written in two halves. An assembly that keeps its components as levels in the file "
                         "is written with whole round faces, ticked or not."}
STEP_GEOMETRY = (("Solid/Surface geometry", False), ("Wireframe geometry", True))

# export87: SolidWorks' Export options for VRML, PDF and the picture types (System Options > Export, and
# Save As > Options...). Each is read by its writer below.
VRML_UNIT = "VRMLUnit"                # Output units
VRML_UNIT_DEFAULT = "Meters"          # as SolidWorks ships it, and the unit VRML itself is in
VRML_SINGLE = "VRMLSingleFile"        # Save all components of an assembly in one file
PDF_COLOR = "PDFInColor"              # Export PDF in color (off: grayscale)
PDF_HEADER = "PDFHeader"              # Print header: the document's name and the date (off, as SolidWorks ships it)
PDF_PAPER = "PDFPaper"
IMG_TYPE = "ImageType"                # RGB, Grayscale, Black and White
IMG_OUTPUT = "ImageOutput"            # Screen capture (the view's own size), Print capture (paper size at DPI)
IMG_DPI = "ImageDPI"
IMG_SHEETS = "ImageSheets"            # a drawing with several sheets: drawexport.IMAGE_SHEETS
IMG_PAPER = "ImagePaper"
PAPERS = (("A4", 297.0, 210.0), ("A3", 420.0, 297.0), ("A2", 594.0, 420.0), ("A1", 841.0, 594.0),
          ("A0", 1189.0, 841.0), ("Letter", 279.4, 215.9), ("Legal", 355.6, 215.9), ("Tabloid", 431.8, 279.4))
IMAGE_TYPES = ("RGB", "Grayscale", "Black and White")
IMAGE_OUTPUTS = ("Screen capture", "Print capture")
VRML_UNITS = tuple(u for u in STL_UNITS if u[0] != "Microns")


def _have_dwg():
    try:
        import importDWG
        for name in ("get_libredwg_converter", "get_oda_converter", "get_qcad_converter", "getTeighaConvertor",
                     "getTeighaConverter"):
            fn = getattr(importDWG, name, None)
            if fn is not None:
                try:
                    # fh265: FreeCAD 1.1's LibreDWG finder takes the tool's name (it was called without, so failed)
                    if (fn("dxf2dwg") if name == "get_libredwg_converter" else fn()):
                        return True
                except Exception as _fw_err:
                    _fw_log("saveas.py:115", _fw_err)
    except Exception as _fw_err:
        _fw_log("saveas.py:117", _fw_err)
    return False


def _have_ifc():
    try:
        import ifcopenshell  # noqa: F401
        return True
    except Exception:
        return False


def _have_swfiles():
    """The SolidWorks-files part of FreeWorks (swfiles) is installed."""
    try:
        import importlib.util
        return importlib.util.find_spec("swfiles") is not None
    except Exception:
        return False


def _have_cadmpeg():
    try:
        from swfiles import cadconv
        return bool(cadconv.executable())
    except Exception:
        return False


def _can_write(ext):
    """SolidWorks files are written by SolidWorks itself, Rhino files by cadmpeg."""
    if not _have_swfiles():
        return False
    if ext in ("sldprt", "sldasm", "slddrw", "prtdot", "asmdot", "drwdot"):
        try:
            from swfiles import native_export, swapp
            return native_export.available(ext) or (ext in ("sldprt", "sldasm") and swapp.solidworks_installed())
        except Exception as _fw_err:
            _fw_log("saveas.py:156", _fw_err)
            return False
    return _have_cadmpeg()


# opened by swfiles without anything else; the other CAD types go through cadmpeg
SW_OWN = {"sldprt", "sldasm", "slddrw", "prtdot", "asmdot", "drwdot", "x_t", "x_b", *native_supporting.FORMATS}
CADMPEG = {"sat", "sab", "ipt", "iam", "catpart", "f3d", "3dm", "pvz"}


def kind_of(doc):
    """'Drawing', 'Assembly' or 'Part' for doc."""
    if doc is None:
        return "Part"
    types = {o.TypeId for o in doc.Objects}
    if "TechDraw::DrawPage" in types and (
        str(doc.Meta.get("FreeWorksSourceKind", "")).startswith("slddrw")       # (any drawing file: its models are in doc)
        or _native_front_drawing(doc)
        or not types & {"PartDesign::Body", "Assembly::AssemblyObject"}
    ):
        return "Drawing"
    if "Assembly::AssemblyObject" in types:
        return "Assembly"
    return "Part"


def _native_front_drawing(doc):
    from swfiles import native_front_drawing, native_front_right_drawing, native_front_top_drawing
    from swfiles import native_patterned_drawing_authoring

    return any(layout.matches_authoring(doc)
               for layout in (native_front_drawing, native_front_right_drawing, native_front_top_drawing,
                              native_patterned_drawing_authoring))


# SolidWorks' template types, right under the document's own type in Save as type. A template is a
# FreeCAD document saved into the templates folder (newdoc.templates_folder, File > New > Advanced).
TEMPLATE_TYPES = {"Part": ("Part Templates (*.FCStd)", ("FCStd",), "parttemplate"),
                  "Assembly": ("Assembly Templates (*.FCStd)", ("FCStd",), "asmtemplate"),
                  "Drawing": ("Drawing Templates (*.FCStd)", ("FCStd",), "drawtemplate")}
TEMPLATE_WRITERS = {t[2] for t in TEMPLATE_TYPES.values()}


def templates_dir():
    from . import newdoc
    out = os.path.join(newdoc.templates_folder(), "Templates")
    try:
        os.makedirs(out, exist_ok=True)
    except OSError as _fw_err:
        _fw_log("saveas.py:190", _fw_err)
    return out


def _require_native_target(path):
    """Check the exact name supplied to the FreeCAD document writer."""
    # With CheckExtension enabled, checkFileName in Document.cpp treats both
    # backup spellings specially. A.FCbak.FCStd writes A.FCStd, bypassing
    # the destination checks and any overwrite question on the longer name.
    leaf = os.path.basename(os.fsdecode(path)).lower()
    if leaf.endswith((".fcbak", ".fcbak.fcstd")):
        raise ValueError("FreeCAD can remove the .FCBak suffix and replace a different file. "
                         "Choose a new .FCStd name without the backup suffix.")
    if not leaf.endswith(".fcstd"):
        raise ValueError("Choose a complete file name ending in .FCStd.")


def _bound_to_file(doc, path):
    """A copy or export alone does not save the editable document."""
    if getattr(doc, "Partial", False) or not path or not doc.FileName or not os.path.isfile(path):
        return False
    if os.path.getsize(path) == 0 or not _whole(path):
        return False
    return os.path.normcase(os.path.realpath(doc.FileName)) == os.path.normcase(os.path.realpath(path))


def _whole(path):
    """False for a file that was cut off while it was written. FreeCAD asks for a full disk only: with a stick
    pulled out, a network drive gone or a quota used up its save ends like a good one. The list of what is in the
    file is the last thing written, so a file that has it is complete."""
    import zipfile
    try:
        with open(path, "rb") as file:
            return zipfile.is_zipfile(file)
    except OSError as error:
        _fw_log("saveas.py:whole", error)
        return True             # another program holds it for a moment: nothing is known against it


class _CutOffWrite(OSError):
    """The file was not written to its end."""


def _file_id(path):
    """What a file is known by after FreeCAD has renamed it to a backup; None without a file."""
    try:
        info = os.stat(path)
        return info.st_size, info.st_mtime_ns
    except OSError:
        return None


def _look_alikes(path):
    """(_file_id(path), the names beside it that have the same one); None without a file. A copy made in the file
    manager keeps the size and the date: gear_v1.FCStd is the user's, not the backup that FreeCAD is about to make."""
    own = _file_id(path)
    folder, name = os.path.split(path)
    stem = os.path.splitext(name)[0]
    try:
        return own and (own, {row for row in os.listdir(folder)
                              if row.startswith(stem) and _file_id(os.path.join(folder, row)) == own})
    except OSError:
        return None


def _put_back(doc, path, kept):
    """A cut-off save has replaced the good file. FreeCAD keeps that one as a backup, but only until the next save,
    so it goes back to its place now. kept: _look_alikes(path) from before the save. True when the good file is back."""
    folder, name = os.path.split(path)
    stem = os.path.splitext(name)[0]
    for row in sorted(os.listdir(folder), reverse=True) if kept else ():
        backup = os.path.join(folder, row)
        if row.startswith(stem) and row not in kept[1] and _file_id(backup) == kept[0] and _whole(backup):
            os.replace(backup, path)
            if doc is not None:
                from . import filelock
                filelock.take(doc)      # or the next Save says that another program changed the file
            return True
    return False


def _check_cut_off(doc, path, kept):
    """After a save in place that failed: raises _CutOffWrite, in plain words, when the file was cut off."""
    if not os.path.isfile(path) or (_whole(path) and os.path.getsize(path)):
        return
    try:
        back = _put_back(doc, path, kept)
    except OSError as error:            # the drive is gone
        _fw_log("saveas.py:put back", error)
        back = False
    raise _CutOffWrite(
        "%s could not be written to its end: the disk or the network drive stopped taking data.\n\n%s Your changes "
        "are only in FreeCAD now. Keep the model open and use Save As to save it in another folder."
        % (os.path.basename(path), "The file is again as it was before this save." if back
           else "The file cannot be opened any more."))


_STOPPED = "%s could not be written to its end: the disk or the network drive stopped taking data."


def save_copy(doc, path, name=""):
    """doc.saveCopy(path) that raises when the copy is not whole. FreeCAD says nothing about a full disk here, and a
    copy that nobody can open was reported as saved. name: the file's name for the message, when path is a staging
    file."""
    new = not os.path.lexists(path)
    if doc.saveCopy(path) is False:
        raise OSError("FreeCAD did not save the copy.")
    if os.path.isfile(path) and os.path.getsize(path) and _whole(path):
        return
    if new:
        try:
            os.unlink(path)
        except OSError as error:
            _fw_log("saveas.py:cut-off copy", error)
    raise _CutOffWrite(_STOPPED % (name or os.path.basename(path)))


class _OverFile:
    """Save As under the name of a file that is there: when the new one is cut off, the old one comes back."""

    def __init__(self, doc, path):
        self.path, self.kept = path, _look_alikes(path)
        self.own = _file_key(doc.FileName) == _file_key(path)
        self.doc = doc

    def __enter__(self):
        return self

    def __exit__(self, kind, error, trace):
        if not isinstance(error, Exception) or not os.path.isfile(self.path) or (
                os.path.getsize(self.path) and _whole(self.path)):
            return False
        if self.kept and self.kept[0] == _file_id(self.path):
            return False                    # not touched: it was no FreeCAD file before, and error says what is wrong
        try:
            back = _put_back(self.doc if self.own else None, self.path, self.kept)
        except OSError as fault:            # the drive is gone
            _fw_log("saveas.py:put back over", fault)
            back = False
        text = _STOPPED % os.path.basename(self.path)
        if back:
            text += "\n\nThe file that was there before is back as it was."
        elif self.kept:
            text += "\n\nThe file cannot be opened any more."
        text += (" Your changes are only in FreeCAD now. Keep the model open and use Save As to save it in another "
                 "folder.")
        raise (_PrimaryWriteError if isinstance(error, _PrimaryWriteError) else _CutOffWrite)(text) from error


def _file_key(path):
    from . import filecmds
    return filecmds._pack_key(path) if path else ""


def _require_full_document(doc):
    # A linked part may contain only the objects needed by the assembly.
    # Reloading it here could itself discard unsaved edits.
    if getattr(doc, "Partial", False):
        raise RuntimeError("%s is only partially loaded. Preserve any edits before opening the full "
                           "document to save it." % doc.Label)
    _check_link_sources(doc)


_REFERENCE_RETRIES = {}  # name -> live owner, current binding, original link base
_Unconfirmed = namedtuple("_Unconfirmed", "owner attempted source holding earlier")


class _PrimaryWriteError(OSError):
    """The filename changed before the native writer confirmed its result."""


class _ReferenceRetryRequired(OSError):
    """A plain Save cannot repeat Save As with References."""


def _reference_retry(doc):
    row = _REFERENCE_RETRIES.get(doc.Name)
    if row and row[0] is doc and row[1] == doc.FileName:
        return row
    return None


def _unconfirmed(doc):
    row = _reference_retry(doc)
    return row if isinstance(row, _Unconfirmed) else None


def _protect_reference_parent(doc, path, source, *, holding=None, earlier=()):
    """Keep the still-open parent protected. Never affect a replacement document."""
    from . import scratchdoc
    if not scratchdoc.is_open(doc) or not path or not doc.FileName:
        return False
    # A published file can disappear or change while the copies are made.
    # In that case it is especially important to keep the live parent dirty.
    if os.path.normcase(os.path.realpath(doc.FileName)) != os.path.normcase(os.path.realpath(path)):
        return False
    name = doc.Name
    _REFERENCE_RETRIES[name] = ((doc, doc.FileName, source) if holding is None else
                                _Unconfirmed(doc, doc.FileName, source, holding, earlier))
    _SmartSave.dirty.add(name)
    if App.GuiUp:
        try:
            gui = Gui.getDocument(name)
            if gui is not None:
                gui.Modified = True
        except Exception as error:
            _fw_log("saveas.py:protect parent", error)
    return True


class _AssemblyWrittenError(OSError):
    """The main write succeeded, but finishing the assembly failed."""


class _NewName:
    """A drawing's title block and linked notes get the new file name before the file is written. The sheet tick wrote
    it a moment after the save: the file lacked it, and the drawing counted as changed again. A save hook is too late,
    FreeCAD has moved the sheet format's own file by then and the sheet would lose its title block."""

    def __init__(self, doc, path):
        self.doc, self.path = doc, path
        self.sheets = App.GuiUp and bool(doc.findObjects("TechDraw::DrawPage"))

    def _show(self):
        from . import drawlayout, drawsheet
        doc = self.doc
        old = {o.Name for o in doc.Objects if "Touched" in o.State}
        n = sum(bool(drawlayout.refresh_fields(p)) + drawsheet.refresh_linked_notes(p) for p in drawsheet.pages(doc))
        new = [o for o in doc.Objects if "Touched" in o.State and o.Name not in old] if n else []
        if new:                                 # with their sheets, or those stay marked and the next save asks to rebuild
            doc.recompute(new + [p for p in drawsheet.pages(doc) if p.Template in new and p not in new])

    def __enter__(self):
        if self.sheets:
            from . import drawannot
            drawannot.SAVING_AS[self.doc.Name] = self.path
            self.name = self.doc.Name
            try:
                self._show()
            except Exception as error:
                _fw_log("saveas.py:title block", error)

    def __exit__(self, kind, error, trace):
        if self.sheets:
            from . import drawannot, scratchdoc
            drawannot.SAVING_AS.pop(self.name, None)
            if kind is not None and scratchdoc.is_open(self.doc):
                try:
                    self._show()            # not written: the name it has
                except Exception as again:
                    _fw_log("saveas.py:title block back", again)


def _unfinished(path):
    """What FreeCAD writes first and then gives the file's name: Part.FCStd.<36 letters>. A refused save leaves it."""
    found = set()
    try:
        start = os.path.basename(path).lower() + "."
        for name in os.listdir(os.path.dirname(os.path.abspath(path))):
            if name.lower().startswith(start) and re.fullmatch(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}",
                                                               name[len(start):]):
                found.add(os.path.join(os.path.dirname(os.path.abspath(path)), name))
    except OSError:
        pass                    # no such folder
    return found


class _KeepName:
    """FreeCAD gives a document the new file name before it writes. When the file is refused (another program holds it,
    it is read-only, the path is too long, the folder is gone) the model keeps the name, path and star it had: with the
    new ones its own file could not be saved any more, and a later save could have gone over the other file."""

    def __init__(self, doc, path):
        self.doc, self.path = doc, path
        self.file, self.label = doc.FileName, doc.Label
        self.there, self.left = os.path.exists(path), _unfinished(path)
        self.clean = [d for d in App.listDocuments().values() if App.GuiUp and not Gui.getDocument(d.Name).Modified]

    def __enter__(self):
        return self

    def __exit__(self, kind, error, trace):
        from . import scratchdoc
        doc = self.doc
        if (not isinstance(error, Exception) or not scratchdoc.is_open(doc) or doc.FileName == self.file
                or _file_key(doc.FileName) != _file_key(self.path)):
            return False
        doc.FileName = self.file
        if doc.Label != self.label:
            doc.Label = self.label
        if not self._links_back():
            doc.FileName = self.path            # unconfirmed: neither it nor the models that use it are saved so
        else:
            for d in self.clean:                # nothing in them changed
                if scratchdoc.is_open(d):
                    Gui.getDocument(d.Name).Modified = False
        if os.path.exists(self.path) == self.there:         # nothing was moved aside for it
            for name in _unfinished(self.path) - self.left:
                try:
                    os.remove(name)
                except OSError as fault:
                    _fw_log("saveas.py:unfinished file", fault)
        return False

    def _links_back(self):
        """The other open models that use this one follow its new file name while it is written, before the refusal: they
        would name the other file in theirs, and show what is in it the next time. They follow its own name again when
        a copy of it is written. False when that could not be done."""
        doc = self.doc
        if not self.file or not any(d is not doc and doc in d.getDependentDocuments()
                                    for d in App.listDocuments().values()):
            return True
        import shutil
        import tempfile
        folder, changed = "", App.GuiUp and Gui.getDocument(doc.Name).Modified
        try:
            folder = tempfile.mkdtemp()
            save_copy(doc, os.path.join(folder, "links.FCStd"))
            return True
        except Exception as fault:
            _fw_log("saveas.py:links back", fault)
            return False
        finally:
            if changed:                         # a copy is no save
                Gui.getDocument(doc.Name).Modified = True
            shutil.rmtree(folder, ignore_errors=True)


def _save_native_as(doc, path, holding=""):
    """FreeCAD sets FileName before writing. A failed move cannot authorize Save."""
    from . import scratchdoc
    name, previous = doc.Name, doc.FileName
    prior = _reference_retry(doc)
    token = _REFERENCE_RETRIES.get(name)
    try:
        with _NewName(doc, path), _KeepName(doc, path):
            result = doc.saveAs(path)
            if result is False or not scratchdoc.is_open(doc) or not _bound_to_file(doc, path):
                raise OSError("FreeCAD did not confirm the editable file.")
        return result
    except Exception as error:
        # Leave both files and any later edit untouched. Never claim a
        # replacement document, another writer's path or a newer failure.
        if (not scratchdoc.is_open(doc) or doc.FileName == previous
                or _REFERENCE_RETRIES.get(name) is not token):
            raise
        origin = prior[2] if prior else previous
        earlier = ()
        if isinstance(prior, _Unconfirmed):
            holding = prior.holding
            earlier = prior.earlier
        # Changing from failed B to failed C must not release B. The
        # original A remains the link base for an eventual successful retry.
        if previous and previous not in (origin, holding) and previous not in earlier:
            earlier += (previous,)
        if not _protect_reference_parent(doc, path, origin, holding=holding, earlier=earlier):
            raise
        raise _PrimaryWriteError(
            "FreeCAD changed the working filename before confirming the save. "
            "Keep this model open. Use Save As with another name and check the files.\n\n%s"
            % error) from error


def _check_link_sources(doc):
    """An attempted path may contain an unrelated file or no file at all."""
    if not _REFERENCE_RETRIES:
        return
    from . import scratchdoc
    pending = {id(row.owner): row.owner for row in tuple(_REFERENCE_RETRIES.values())
               if isinstance(row, _Unconfirmed) and row.owner is not doc
               and scratchdoc.is_open(row.owner) and _unconfirmed(row.owner) is row}
    if pending:
        for ref in referenced_documents(doc):
            if id(ref) in pending and pending[id(ref)] is ref:
                raise RuntimeError("Save As did not finish for the linked document %s. "
                                   "Save that document under another name before saving this model."
                                   % ref.Label)


def _check_primary_destination(path):
    """An unconfirmed move must never make the previous source a free target."""
    from . import filecmds, scratchdoc
    for row in tuple(_REFERENCE_RETRIES.values()):
        if (not isinstance(row, _Unconfirmed) or not scratchdoc.is_open(row.owner)
                or _unconfirmed(row.owner) is not row):
            continue
        for reserved in (row.source, row.attempted, row.holding, *row.earlier):
            if reserved and (filecmds._pack_key(path) == filecmds._pack_key(reserved)
                             or (os.path.isfile(path) and os.path.isfile(reserved)
                                 and os.path.samefile(path, reserved))):
                raise _PrimaryWriteError(
                    "A previous Save As did not finish. Preserve both files and choose another name.")


class _ReviewWrite(RuntimeError):
    """A disk write succeeded but it does not authorize Close."""


_WRITING = []
PLACES = ("Placement", "LinkPlacement")


def writing(doc):
    """True while doc's own file is being written: work that runs by itself waits, a change of doc then is reported as
    an edit made during the save."""
    return any(watch.doc is doc for watch in _WRITING)


class _WriteWatch:
    """Observe this model only for the synchronous write and flag cleanup."""

    def __init__(self, doc):
        self.doc = doc
        self.name = doc.Name
        self.changed = False
        self.shown = {}         # object name -> its visibility before this save first touched it
        self.placed = {}        # (object name, property) -> where it was before this save first moved it

    def _markers(self):
        doc = self.doc
        return doc.UndoCount, doc.RedoCount, doc.Comment, doc.UnitSystem

    def slotStartSaveDocument(self, doc, *_args):
        if doc is not self.doc or self.started:
            return
        self.started = True
        self.changed = False    # this observer came last: what the others changed for the save (the values a drawing
                                # keeps with its dimensions, its picture) is in the file that is written now
        # The file label and configuration cache may have changed before
        # serialization. Only take the first snapshot, so a later copy
        # cannot hide an edit made after writing the primary file.
        from . import scratchdoc
        try:
            self.properties = scratchdoc.document_properties(doc)
        except Exception:
            self.changed = True

    def __enter__(self):
        from . import scratchdoc, tdclose
        if tdclose._has_views(self.doc):
            tdclose.finish()        # views still being worked out: their results change them, during the write too
        self.properties = scratchdoc.document_properties(self.doc)
        self.started = False
        self.before = self._markers()
        App.addDocumentObserver(self)
        _WRITING.append(self)
        return self

    def __exit__(self, *exc):
        try:
            App.removeDocumentObserver(self)
        except Exception as error:
            _fw_log("saveas.py:remove write observer", error)
        finally:
            _WRITING.remove(self)
            self.doc = None

    def slotBeforeChangeObject(self, obj, prop):
        if self.doc is None or obj.Document is not self.doc:
            return
        if prop == "Visibility":
            self.shown.setdefault(obj.Name, obj.Visibility)
        elif prop in PLACES:
            self.placed.setdefault((obj.Name, prop), App.Placement(getattr(obj, prop)))

    def slotChangedObject(self, obj, *args):
        # A direct property assignment in an earlier finish-save callback
        # need not change the undo counts or the document comment.
        if self.doc is None or self.changed:
            return
        try:
            if obj.Document is self.doc:
                if args == ("SWLastPicture",):
                    # The drawing start-save hook writes its own fallback
                    # SVG before serialization. Match the exact view and
                    # assigned value, never the property name alone.
                    import sys
                    pictures = sys.modules.get(__package__ + ".drawdocprops")
                    if pictures is not None and pictures._writing_picture(obj):
                        return
                import sys
                dimundo = sys.modules.get(__package__ + ".dimundo")
                if args and dimundo is not None and dimundo.after_save(obj, args[0]):
                    return      # after an Undo a dimension has the places of its lines only while the file is written
                from . import cleanfiles
                if args and cleanfiles.swapping(obj, args[0]):
                    return      # every folder row of a part: each plain Save warned about edits
                if args in (("Visibility",), ("_GroupTouched",)):
                    return      # with a sketch open FreeCAD shows and hides around the write: finish() compares
                if args and args[0] in PLACES:
                    return      # an exploded assembly is written with its parts in place: finish() compares
                self.changed = True
        except Exception:
            # A deleted object may no longer expose a document.
            self.changed = True

    slotCreatedObject = slotDeletedObject = slotChangedObject

    def finish(self, path):
        doc, name = self.doc, self.name

        def current():
            return App.listDocuments().get(name) is doc and _bound_to_file(doc, path)

        def unchanged():
            from . import scratchdoc
            return (current() and not self.changed and self.before == self._markers()
                    and all(doc.getObject(row).Visibility == was for row, was in self.shown.items())
                    and all(getattr(doc.getObject(row), prop).isSame(was, 1e-9)
                            for (row, prop), was in self.placed.items())
                    and self.properties == scratchdoc.document_properties(doc))

        try:
            gui = Gui.getDocument(name) if App.GuiUp else None
            if (App.GuiUp and gui is None) or not unchanged():
                raise _ReviewWrite("The file was written, but the model changed during Save. "
                                   "Keep it open and review your edits.")
            if gui is not None and gui.Modified:
                gui.Modified = False
            if not unchanged() or (gui is not None and gui.Modified):
                raise _ReviewWrite("The model changed while finishing Save. Review it before closing.")
        except Exception as error:
            # Do not mark a replacement reusing this document's name.
            try:
                if current():
                    _SmartSave.dirty.add(name)
                    if App.GuiUp:
                        owner = Gui.getDocument(name)
                        if owner is not None and current():
                            owner.Modified = True
            except Exception as restore_error:
                _fw_log("saveas.py:retain edits", restore_error)
            if isinstance(error, _ReviewWrite):
                raise
            raise _ReviewWrite("The file was written but the current edit state could not be confirmed. "
                               "Keep the model open and check your edits.") from error


def _save_model_as(doc, path, *, with_refs=False, first_path=""):
    import sys
    from . import filecmds, filelock, scratchdoc
    if not scratchdoc.is_open(doc):
        raise OSError("The original document closed. Open Save As again.")
    _require_native_target(path)
    _require_full_document(doc)
    name, source = doc.Name, doc.FileName
    retry = _reference_retry(doc)
    _check_primary_destination(path)
    if isinstance(retry, _Unconfirmed) and retry.holding and first_path != retry.holding:
        raise _PrimaryWriteError("Use the model's Save As command to finish saving its links.")
    protected = filecmds.is_read_only(doc)
    same = bool(source) and filecmds._pack_key(source) == filecmds._pack_key(path)
    if source and not same and os.path.isfile(source) and os.path.isfile(path):
        same = os.path.samefile(source, path)
    if same:
        if protected or _read_only_on_disk(source):
            raise PermissionError(filecmds.read_only_message(doc))
        if not filelock.save_over_ok(doc):
            raise PermissionError("The existing document was kept. Choose a new file name.")
    if (App.listDocuments().get(name) is not doc or doc.FileName != source
            or filecmds.is_read_only(doc) != protected or _open_elsewhere(doc, path) is not None):
        raise OSError("A document changed during Save As. Review the destination and try again.")
    if filelock.enabled() and filelock.held_by_other(path):
        raise PermissionError("The destination is in use or its lock could not be verified.")
    _require_full_document(doc)
    # Avoid importing the full assembly UI for ordinary part saves. Only
    # an assembly already registered on this live instance can own children.
    assembly = sys.modules.get(__package__ + ".asmpm")
    held = getattr(assembly, "HELD", {}).get(name)
    managed = (held is not None and held[0] is doc
               and (assembly.interrupted_first_save(doc)
                    or (isinstance(retry, _Unconfirmed) and retry.holding == held[1])
                    or (not same and filecmds._pack_key(source) == filecmds._pack_key(held[1]))))
    # An ordinary first file has no links to rebase from a previous path,
    # no retry to remove and no read-only protection to transfer.
    if (not source and not managed and not protected and not with_refs
            and not first_path and retry is None):
        with _WriteWatch(doc) as watch:
            with filecmds._without_session_locks(doc), _OverFile(doc, path):
                _save_native_as(doc, path)
            watch.finish(path)
        return
    # A later Save As can receive the same finish-save edits as the
    # first save. Keep watching until link tracking and flag cleanup
    # finish. The held assembly writer handles its own recovery interval.
    from contextlib import nullcontext
    # drawings._write_first owns the first_path watch. Its error
    # handler records the holding file and protects partial link writes.
    # A second, inner finish() would raise before that handler runs.
    with (nullcontext() if managed or first_path else _WriteWatch(doc)) as watch:
        with _OverFile(doc, path):
            if managed:
                saved = assembly.save_held_as(doc, path, held, with_refs)
            else:
                with filecmds._without_session_locks(doc):
                    if same and assembly is not None:
                        saved = assembly.save_with_links(doc, path, lambda: doc.saveAs(path))
                    else:
                        saved = _save_native_as(doc, path, first_path)
            if saved is False or App.listDocuments().get(name) is not doc or not _bound_to_file(doc, path):
                raise OSError("FreeCAD did not finish saving the document to the selected file.")
        link_source = retry[2] if retry is not None else source
        if (not managed and not with_refs and link_source and (not same or retry is not None)
                and (_is_assembly(doc) or (not first_path and referenced_documents(doc)))):     # drawings._write_first has its own
            try:
                from . import asmpm
                asmpm.follow_saved_assembly(doc, link_source, path)
            except Exception as error:
                if App.GuiUp and scratchdoc.is_open(doc):
                    Gui.getDocument(name).Modified = True
                    _SmartSave.dirty.add(name)
                raise _AssemblyWrittenError(str(error)) from error
        if retry is not None and not with_refs and _REFERENCE_RETRIES.get(name) is retry:
            _REFERENCE_RETRIES.pop(name, None)
        if watch is not None:
            try:
                watch.finish(path)
            except _ReviewWrite:
                # Component copies have not been committed. Preserve the
                # link base for retry before abandoning the staged files.
                if with_refs:
                    _protect_reference_parent(doc, path, link_source)
                raise
    # Release the old session protection only on the same live document,
    # before any reference relinking can close it and open a replacement.
    if protected and not same and App.listDocuments().get(name) is doc:
        try:
            filecmds.set_read_only(doc, False, saved_from=retry.source if isinstance(retry, _Unconfirmed) else source)
            if App.listDocuments().get(name) is doc and _bound_to_file(doc, path):
                filelock.take(doc)
        except Exception as error:
            _fw_log("saveas.py:save_as read-only", error)


def save_template(doc, path, *, with_refs=False):
    """Save As a template (SolidWorks): the document becomes the template file, so a later New starts from it."""
    if not path.lower().endswith(".fcstd"):
        path += ".FCStd"
    _save_model_as(doc, path, with_refs=with_refs)
    return path


def save_types(doc):
    kind = kind_of(doc)
    types = {"Part": PART_TYPES, "Assembly": ASSEMBLY_TYPES, "Drawing": DRAWING_TYPES}[kind]
    if kind == "Part":
        types = (*types[:2], PART_TEMPLATE_TYPE, *types[2:])
    out = []
    for t in types:
        # fh265: Dwg is always listed, as SolidWorks lists it; without a DWG converter Save says what to do first
        if t[2] in IFC_WRITERS and not _have_ifc():
            continue
        if t[2] in ("step203", "step242") and not _have_ap203():
            continue
        if t[2] == "cad" and not _can_write(t[1][0]):
            continue
        out.append(t)
    t = TEMPLATE_TYPES.get(kind)
    if t is not None and t not in out:
        out.insert(1, t)
    if kind == "Assembly":
        try:        # Save As > FreeCAD Part, with Geometry to save
            from . import asmaspart
            if asmaspart.enabled():
                out.insert(1, asmaspart.TYPE)
        except Exception as _fw_err:
            _fw_log("saveas.py:aspart", _fw_err)
    from swfiles import native_supporting
    extension = native_supporting.save_type(doc)
    if extension:
        label = native_supporting.FORMATS[extension]
        out.insert(2, (f"{label} (*.{extension})", (extension,), "cad"))
    return tuple(out)


def offered_types(doc):
    """save_types as the Save as type list shows them: only what SOLIDWORKS lists for this kind of document."""
    types = save_types(doc)
    if _fw_params().GetBool(MORE_TYPES, False):
        return types
    kind = kind_of(doc)
    hidden = set(NOT_OFFERED.get(kind, ()))
    if kind == "Assembly" and not _solidworks_writes():
        hidden.add("sldprt")        # only SOLIDWORKS makes a part file of an assembly; without it Save always refused
    return tuple(t for t in types if t[2] not in hidden and t[1][0] not in hidden)


def _solidworks_writes():
    try:
        from swfiles import save, swapp
        return bool(save.solidworks_allowed() and swapp.solidworks_installed())
    except Exception as _fw_err:
        _fw_log("saveas.py:solidworks", _fw_err)
        return False


def open_types():
    out = []
    for label, exts in OPEN_TYPES:
        if "dwg" in exts and not _have_dwg():
            continue
        if "ifc" in exts and not _have_ifc():
            continue
        low = {e.lower() for e in exts}
        if low & (SW_OWN | CADMPEG) and not _have_swfiles():
            continue
        if low <= CADMPEG and not _have_cadmpeg():
            continue
        out.append((label, exts))
    return tuple(out)


def _filter(label):
    return label


# ---------------------------------------------------------------- writers
def export_option(text, default):
    """Options > System Options > Export (kept by optionspages)."""
    try:
        from . import optionspages
        return bool(optionspages.stored("Export", text, default))
    except Exception:
        return default


def _top_assemblies(doc):
    """The assemblies of the file that no other one holds, in it or through links. A sub-assembly made before the
    assembly that uses it comes first in the file, and was written in its place. Empty ones, and hidden ones beside
    a shown one, are left out."""
    every = [o for o in doc.Objects if o.TypeId == "Assembly::AssemblyObject"]
    if len(every) < 2:
        return every
    held = set()

    def walk(o, seen):
        if o is None or (o.Document.Name, o.Name) in seen:
            return
        seen.add((o.Document.Name, o.Name))
        target = getattr(o, "LinkedObject", None)       # App::Link and Assembly::AssemblyLink
        walk(target[0] if isinstance(target, tuple) else target, seen)
        for k in getattr(o, "Group", None) or []:
            walk(k, seen)
    for a in every:
        seen = set()
        walk(a, seen)
        held |= seen - {(a.Document.Name, a.Name)}
    tops = [a for a in every if (doc.Name, a.Name) not in held] or every
    import Part
    full = [a for a in tops if not Part.getShape(a).isNull()] or tops
    return [a for a in full if a.Visibility] or full


def _step_misplaces(tops):
    """True when FreeCAD's STEP writer would put a component in the wrong place: it leaves out the own placement of an
    assembly, App::Part or link that is shown through a link with Link Transform on."""
    seen = set()

    def walk(o, follow):
        if o is None:
            return False
        if o.isDerivedFrom("App::Link"):
            if follow and (o.ElementCount or not o.Placement.isIdentity()):
                return True
            target = o.LinkedObject
            return walk(target[0] if isinstance(target, tuple) else target, follow or bool(o.LinkTransform))
        kids = getattr(o, "Group", None)
        if kids is None or o.TypeId == "PartDesign::Body":
            return False
        if follow and not o.Placement.isIdentity():
            return True
        key = (o.Document.Name, o.Name)
        if key in seen:
            return False
        seen.add(key)
        return any(walk(k, False) for k in kids)
    return any(walk(a, False) for a in tops)


def _resized(tops):
    """True when a component is shown larger or smaller than its part. FreeCAD's STEP and IGES writer keeps one shape
    for a part and all its components, so the others of that part would get this size too."""
    seen = set()

    def walk(o):
        if o is None or (o.Document.Name, o.Name) in seen:
            return False
        seen.add((o.Document.Name, o.Name))
        if o.isDerivedFrom("App::Link"):
            if _link_scale(o) is not None or any(_link_scale(o, i) is not None for i in range(o.ElementCount or 0)):
                return True
            target = o.LinkedObject
            return walk(target[0] if isinstance(target, tuple) else target)
        return o.TypeId != "PartDesign::Body" and any(walk(k) for k in getattr(o, "Group", None) or [])
    return any(walk(a) for a in tops)


def _step_tears(tops):
    """True when a component has a face that STEP only holds in two halves: just a copy of its own can be cut."""
    import Part
    from . import stepdomes
    return any(stepdomes.needs_halves(Part.getShape(a)) for a in tops)


def _iges_halves(shape):
    """The balls, eggs and rings that an IGES file only holds in two halves: as trimmed surfaces all of them, as a solid
    the ones with a hole."""
    from . import stepdomes
    faces = stepdomes.closed_faces(shape)
    if iges_brep_mode() == b"Faces":
        return faces
    return [f for f in faces if not all(e.Degenerated or e.isSeam(f) for e in f.Edges)]


def _iges_loses(tops):
    """True when a component has a ball or ring that IGES only holds in two halves: just a copy of its own can be cut."""
    import Part
    return any(_iges_halves(Part.getShape(a)) for a in tops)


def step_option(key):
    """A STEP row. The rows STEP shared with IGES keep what was set there until they are set for STEP."""
    text, default = next((t, d) for k, t, d in STEP_ROWS if k == key)
    if key in (STEP_SKETCHES, STEP_SPLIT):
        default = export_option(text, default)
    return paths.params().GetBool(key, default)


def _shape_option(writer, key):
    """The row for this file type: STEP's own, or the one System Options > Export keeps for IGES and the others."""
    if writer in STEP_WRITERS:
        return step_option(key)
    text = next(t for k, t, _d in STEP_ROWS if k == key)
    return export_option(text, key != STEP_SKETCHES)


def _wants_flat(writer, tops, copies, assembly=True, one=False):
    """True when this type is written without levels: each body by itself, where it stands."""
    if writer in STEP_WRITERS:
        return copies and (not one and (paths.params().GetBool(STEP_WIRE, False) or
                                        assembly and step_option(STEP_SEPARATE)) or _step_misplaces(tops)
                           or _step_tears(tops) or _resized(tops))
    if writer in IFC_WRITERS:
        from . import ifcout
        return copies and any(ifcout.building(top.Document) for top in tops)     # else it keeps the levels itself
    return writer != "partpdf" and (writer not in (None, "iges") or export_option("Flatten assembly hierarchy", True)
                                    or copies and (_resized(tops) or iges_nurbs() or _iges_loses(tops)))


def _solids(doc, writer=None, *, flat_copies=None, one=False):
    """What a part export writes: the bodies (the assembly), else the visible top shapes. SolidWorks'
    Export options add the 3D Curve features and the sketches when ticked. "Flatten assembly
    hierarchy" sits under IGES assembly structure in SolidWorks and is for IGES only: a STEP export
    keeps the assembly's structure."""
    tops = _top_assemblies(doc)
    # what a STEP or IGES file takes beside the bodies, and what was found in the components and containers
    asked = _line_kinds(writer) if flat_copies is not None else ()
    lines = [] if asked else None
    flat = groups = None
    if tops:
        out = list(tops)
        if _wants_flat(writer, tops, flat_copies is not None, one=one):
            # x123: every instance where it sits (temporary copies, removed after the export); the dxf panel keeps
            # its objects while it is open, so it still gets the bodies themselves
            if flat_copies is not None and writer not in (None, "partdxf", "partdwg"):
                # (nothing: every component or what it holds is hidden, and there is nothing to export)
                flat = _flatten_placed(doc, tops, flat_copies, drawn=writer in DRAWN, lines=lines) or []
            if flat is None:
                flat = [o for a in tops for o in _flatten(a)] or None
            if flat is not None:
                out = flat
    else:
        # gui146: a Body with nothing in it (a new part's own Body) has no shape and is left out, and the visible
        # top-level shapes beside the Bodies (a Part workbench Cube) are written with them: SolidWorks exports
        # every solid and surface body of the part. Before, any Body hid the loose shapes, so a part made of an
        # empty Body and a Cube exported nothing.
        # containers, link groups and links (an imported STEP assembly): the top ones, so a STEP export keeps the
        # structure. What they hold is written with them.
        groups = [o for o in doc.Objects if o.TypeId in _GROUPS and o.Visibility and _outside(o)
                  and (o.TypeId == "App::Part" or not _no_shape(o))]
        bodies = [o for o in doc.Objects if o.TypeId == "PartDesign::Body" and not _null_shape(o) and _outside(o)]
        # sv107: a parent counts in this document only (an assembly linking the part is not one)
        # fh201: a sketch (a Part::Feature too) only with Export sketch entities, below (it was always written)
        loose = [o for o in doc.Objects if o.isDerivedFrom("Part::Feature") and o.TypeId != "PartDesign::Body"
                 and o.Visibility and _outside(o) and not _is_curve_feature(o)
                 and not o.isDerivedFrom("Sketcher::SketchObject") and not o.isDerivedFrom("Part::Datum")
                 and _own_body(o)]
        meshes = _mesh_bodies(doc) if writer in MESH_WRITERS else []
        out = [b for b in bodies if b.Visibility] or ([] if loose or groups or meshes else bodies)
        out += loose + groups
        # a mesh file has no levels: each body in the containers is written by itself, with its name and color. VRML
        # draws what a body shows, its shape binders too: copies hold the body alone.
        # VRML and glTF take the triangles of the screen: a copy can have its own.
        if flat_copies is not None and writer not in (None, "partdxf", "partdwg", "image") and \
                (writer in DRAWN or groups and _wants_flat(writer, groups, True, False, one)):
            out = flat = _flatten_placed(doc, out, flat_copies, in_place=True, drawn=writer in DRAWN, lines=lines) or []
        out += meshes
    if tops or groups:
        # the curves and sketches of components stand in other files and places. Without them (another file type)
        # the lines of this file alone, as they are.
        if asked:
            return out + _lines_beside(doc, out, flat, lines, flat_copies, asked, in_place=not tops)
        if _line_kinds(writer, False):
            return out
    if _shape_option(writer, STEP_CURVES):
        from . import partlines
        out += [o for o in doc.Objects if o not in out and partlines.kind(o) == "curve"]
    if _shape_option(writer, STEP_SKETCHES):
        out += [o for o in doc.Objects if o not in out and o.isDerivedFrom("Sketcher::SketchObject") and o.Visibility]
    return out


def _line_kinds(writer, asked=True):
    """"curve" and "sketch", as the options for this STEP or IGES type say (asked) or both; () for any other type."""
    if writer not in STEP_WRITERS and writer != "iges":
        return ()
    return tuple(k for key, k in ((STEP_CURVES, "curve"), (STEP_SKETCHES, "sketch"))
                 if not asked or _shape_option(writer, key))


def _lines_beside(doc, out, flat, lines, flat_copies, kinds, in_place):
    """Copies of the 3D curves and sketches to write beside out: those of every component where it stands, and those
    that stand by themselves in this file. A file with levels gets what its containers hold from FreeCAD itself."""
    from . import exportguard, partlines
    if not flat:
        lines = []
        _shown_bodies(out, in_place, lines)
        lines = [entry for entry in lines if entry[2] is not None]
    lines = list(lines) + [(o, partlines.place(o, App.Placement(), None), None) for o in doc.Objects
                           if o not in out and partlines.kind(o) and _outside(o)]
    exportguard.require([o for o, _shape, _home in lines if partlines.kind(o) in kinds], rebuild=False)
    copies = partlines.copies(doc, lines, flat_copies, kinds)
    for t, home in copies:
        if not flat:
            _LINE_HOME[id(t)] = (t, out[0])
        elif home is not None and home < len(flat):
            _LINE_HOME[id(t)] = (t, flat[home])
    return [t for t, _home in copies]


def whole(doc, writer="step214"):
    """The whole model, for the commands that write or print it without Save As: the assembly, else every body shown
    (mesh bodies too for a mesh writer)."""
    return _top_assemblies(doc) or _solids(doc, writer)


def _null_shape(o):
    """True when o has no shape to write (an empty Body, a feature that failed)."""
    try:
        return o.Shape.isNull()
    except Exception:
        return True


_GROUPS = ("App::Part", "App::LinkGroup", "App::Link")
MESH_WRITERS = ("stl", "3mf", "mesh", "ply", "vrml")
DRAWN = ("vrml", "gltf")
IFC_WRITERS = ("ifc", "ifc23")
# SolidWorks' list goes on with the names of other CAD and CAM systems, each with its own mix of entity types
IGES_SURFACE_AS, IGES_REPRESENTATIONS = "IGESSurfaceRepresentation", ("STANDARD", "NURBS")
# Part workbench features that go on with the shapes they are made of
_TAKES = ("Part::Compound", "Part::Boolean", "Part::MultiFuse", "Part::MultiCommon", "Part::FilletBase",
          "Part::Thickness", "Part::Refine", "Part::Reverse")


def _outside(o):
    """True when no container of its own file holds o (a Body, App::Part, assembly or link group), nor a simulation or
    a CAM Job. A folder is no container, and neither is a sketch, plane, member or drawing that uses o."""
    from . import solidbody
    if o.getParentGeoFeatureGroup() is not None or solidbody._in_cam_job(o):
        return False
    return not any(p.TypeId == "App::LinkGroup" or (p.isDerivedFrom("App::DocumentObjectGroup") and
                                                    not p.TypeId.startswith("App::DocumentObjectGroup"))
                   for p in _parents(o))


def _taken(o, seen=()):
    """True when a later feature of the file goes on with o: o is no body of its own then, even where it still shows."""
    for p in _parents(o):
        if getattr(p, "BaseFeature", None) is o:
            return True
        if p.Name not in seen and any(p.isDerivedFrom(t) for t in _TAKES) and (
                p.Visibility or _taken(p, seen + (o.Name,))):
            return True
    return False


def _own_body(o):
    """True for a solid or surface body of the part. One that did not rebuild counts: the check before writing names
    it. The sheet of a section plane, a plane or a used-up surface does not."""
    if "Invalid" in o.State or _null_shape(o):
        return True
    if _taken(o):
        return False
    from . import surfacebodies
    return bool(o.Shape.Solids) or (surfacebodies.is_surface_body(o) and not surfacebodies._consumed(o))


def _mesh_bodies(doc):
    """The mesh bodies shown (an opened STL, Convert to Mesh Body)."""
    return [o for o in doc.Objects if o.isDerivedFrom("Mesh::Feature") and o.Visibility and _outside(o)
            and o.Mesh.CountFacets]


def _check_meshes(doc, objs, writer):
    """STEP, IGES and the other surface files cannot hold a mesh body: says so."""
    if writer in MESH_WRITERS + ("image", "partpdf") or _top_assemblies(doc):
        return
    left = _mesh_bodies(doc)
    if left and not objs:
        raise RuntimeError("Cannot export %s to this file type. It is a mesh body. Save it as STL, 3MF, AMF or PLY, or "
                           "convert it to a solid first." % left[0].Label)
    for o in left:
        App.Console.PrintWarning("FreeCAD: %s is a mesh body and is not in the exported file. STL, 3MF, AMF and PLY "
                                 "can hold it.\n" % o.Label)


def _shown_in(group):
    """What a container, link group or assembly shows of what it holds."""
    if group.TypeId == "App::LinkGroup":            # it has its own eye for each of them
        eyes = list(group.VisibilityList or [])
        return [k for i, k in enumerate(group.ElementList) if i >= len(eyes) or eyes[i]]
    kids = [k for k in getattr(group, "Group", None) or [] if k.Visibility]
    return [k for k in kids if not k.isDerivedFrom("Part::Feature") or k.TypeId == "PartDesign::Body" or not _taken(k)]


def _parents(o):
    """The objects of o's own document that use o (InList also holds other documents' links to it)."""
    return [p for p in o.InList if p.Document is o.Document]


def _is_curve_feature(o):
    """A 3D curve feature: a visible Part feature with edges and no faces (helix, composite curve, projected curve...)."""
    if not o.isDerivedFrom("Part::Feature") or o.isDerivedFrom("Sketcher::SketchObject") or not o.Visibility:
        return False
    if o.TypeId == "PartDesign::Body" or any(p.TypeId == "PartDesign::Body" for p in o.InList):
        return False
    try:
        sh = o.Shape
        return bool(sh.Edges) and not sh.Faces
    except Exception:
        return False


def _flatten(asm):
    """Every part body under the assembly (links followed), for a flat export."""
    out, seen = [], set()

    def walk(o, depth=0):
        if depth > 12 or o is None or o.Name in seen:
            return
        seen.add(o.Name)
        if o.TypeId == "PartDesign::Body" or (o.isDerivedFrom("Part::Feature") and not o.isDerivedFrom("App::Link")
                                               and o.TypeId not in ("Assembly::AssemblyObject",) and not o.OutList):
            out.append(o)
            return
        kids = list(getattr(o, "OutList", []) or [])
        linked = getattr(o, "LinkedObject", None)
        if linked is not None:
            kids.append(linked)
        for k in kids:
            walk(k, depth + 1)
    walk(asm)
    return out


FLAT = "FWFlat"           # x123: name of the temporary placed copies of a flat assembly export
_FLAT_LABEL = {}         # wrapper identity -> (temporary feature, original instance label, the body it copies)
_LINE_HOME = {}          # wrapper identity -> (temporary curve or sketch, what it is written with: one file for both)


def _comp_label(o):
    entry = _FLAT_LABEL.get(id(o))
    return entry[1] if entry is not None and entry[0] is o else o.Label


def _own_look(link):
    """The appearance set on a component itself (Appearance > component), else None."""
    from . import linkmat
    vo = getattr(link, "ViewObject", None)
    return linkmat.get(vo) if getattr(vo, "OverrideMaterial", False) else None


def _material_name(o):
    """The material of a body or component: the body's own, else its file's, "" for none."""
    entry = _FLAT_LABEL.get(id(o))
    if entry is not None and entry[0] is o:
        o = entry[2]
    try:
        from . import material
        o = o.getLinkedObject(True)
        name = getattr(getattr(o, "ShapeMaterial", None), "Name", "")
        if name and name.lower() != "default":
            return name
        return material.shown_name(material.of(o)[1])
    except Exception as _fw_err:
        _fw_log("saveas.py:material-name", _fw_err)
        return ""


def _comp_file(o):
    """A component's part of a file name, as SolidWorks writes it: the component Pin A<1> is Pin A-1."""
    # FreeCAD puts 001 after a label that is there twice (a component of a sub-assembly)
    name = re.sub(r"\s*(?:<(\d+)>\d*|\((\d+)\))$", lambda m: "-" + (m[1] or m[2]), _comp_label(o))
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .") or "Component"


def _element_places(link):
    """[(number, place)] of the shown copies of a link array, from the link; (None, no move) for a plain link."""
    count = getattr(link, "ElementCount", 0)
    if not count:
        return [(None, App.Placement())]
    # Show Elements on: each copy is an object with its own placement, and PlacementList does not count
    places = [e.Placement for e in getattr(link, "ElementList", None) or []] or list(link.PlacementList)[:count]
    places += [App.Placement()] * (count - len(places))
    shown = list(getattr(link, "VisibilityList", None) or [])
    return [(i, p) for i, p in enumerate(places) if i >= len(shown) or shown[i]]


def _link_scale(link, index=None):
    """The scale of a link, or of one copy of a link array, as a matrix; None for the usual 1:1. A negative one
    mirrors the part."""
    if index is None:
        v = getattr(link, "ScaleVector", None)
    else:
        elements = getattr(link, "ElementList", None) or []
        if elements:
            v = getattr(elements[index], "ScaleVector", None)
        else:
            sizes = getattr(link, "ScaleList", None) or []
            v = sizes[index] if index < len(sizes) else None
    if v is None or max(abs(v.x - 1.0), abs(v.y - 1.0), abs(v.z - 1.0)) < 1e-9:
        return None
    m = App.Matrix()
    m.scale(v)
    return m


def _scaled(shape, matrix):
    """shape made larger, smaller or mirrored by matrix, with nothing left in its placement. The same size in every
    direction keeps planes and round faces; different sizes turn them into splines, as FreeCAD's own link does."""
    a, b, c = (App.Vector(*matrix.A[i:i + 3]) for i in (0, 4, 8))
    long, even = a.Length, 1e-7 * a.Length
    same = (abs(b.Length - long) < even and abs(c.Length - long) < even
            and max(abs(a.dot(b)), abs(b.dot(c)), abs(c.dot(a))) < even * long)
    if same:
        out = shape.copy()
        out.transformShape(matrix, True, True)
        return out
    return shape.transformGeometry(matrix)


def _shown_bodies(tops, in_place=False, lines=None):
    """[(name, shape, body, component's look, trail)]: every shown body under tops, where it stands.
    lines: a list to fill with the 3D curves and sketches shown on the way, [(object, shape, number of the body in
    the result it belongs to; None: a container holds it)].
    in_place: tops are the containers, links and bodies of a part, and stand where they are.
    trail: ((path, object, holder), ...) from the top down to the body. path is what getSubObject and a pick in the
    view call it; holder is the container the object is in, or the link array it is a copy of."""
    import Part
    from . import partlines
    out = []

    def leaf(o):
        if o.TypeId == "PartDesign::Body":
            return True
        return (o.isDerivedFrom("Part::Feature") and not o.isDerivedFrom("Sketcher::SketchObject")
                and not o.isDerivedFrom("Part::Datum") and not _is_curve_feature(o))

    def walk(o, pl, label, depth, trail, linked_in=False, look=None, grow=None):
        """pl: where o's parent stands. linked_in: o is the target of a link, whose own placement (in pl already)
        takes the place of o's. look: the appearance set on the component (the outermost one counts).
        grow: a scaled link was passed on the way; the whole way down to its target, as a matrix. pl starts there."""
        if o is None or depth > 12:
            return
        linked = getattr(o, "LinkedObject", None) if o.isDerivedFrom("App::Link") else None
        if linked is not None:
            # a hidden component is not in the export (as SolidWorks): _shown_in left it out. A link shows its target
            # whatever the target's own eye says.
            target = linked[0] if isinstance(linked, tuple) else linked
            look = look or _own_look(o)
            own = App.Placement() if linked_in else o.Placement
            size = _link_scale(o)
            for i, place in _element_places(o):
                step = trail if i is None else trail + (("%s%d." % (trail[-1][0], i), o, o),)
                there, big = pl.multiply(own), grow
                for more, by in ((App.Placement(), size), (place, None if i is None else _link_scale(o, i))):
                    there = there.multiply(more)
                    if by is not None:
                        way = there.toMatrix() * by
                        there, big = App.Placement(), way if big is None else big * way
                first, moved = len(out), getattr(o, "LinkTransform", False)
                walk(target, there, label or o.Label, depth + 1, step, not moved, look, big)
                if lines is not None:
                    part, more = partlines.beside(target, tops[0].Document)
                    base = there if moved else there.multiply(part.Placement.inverse())
                    lines.extend((c, partlines.place(c, base, big), first if len(out) > first else None) for c in more)
            return
        if lines is not None and depth and partlines.kind(o):
            lines.append((o, partlines.place(o, pl if not linked_in else pl.multiply(o.Placement.inverse()), grow), None))
            return
        if leaf(o):
            try:
                sh = Part.getShape(o)
                if sh.isNull():
                    return
                sh = sh.copy()
                sh.Placement = pl if linked_in else pl.multiply(sh.Placement)
                if grow is not None:
                    sh = _scaled(sh, grow)
                out.append((label or o.Label, sh, o, look, trail))
                if lines is not None:
                    at = pl if linked_in else pl.multiply(o.Placement)
                    lines.extend((c, partlines.place(c, at, grow), len(out) - 1) for c in partlines.in_body(o))
            except Exception as _fw_err:
                _fw_log("saveas.py:flat-shape", _fw_err)
            return
        if o.TypeId in ("Assembly::AssemblyObject", "App::LinkGroup") or o.isDerivedFrom("App::Part"):
            inner = pl.multiply(o.Placement) if depth and not linked_in else pl     # the top assembly's own place is the origin
            for k in _shown_in(o):
                walk(k, inner, None, depth + 1, trail + (("%s%s." % (trail[-1][0], k.Name), k, o),), look=look,
                     grow=grow)

    for top in tops:
        walk(top, App.Placement(), None, 1 if in_place else 0, (("", top, None),))
    return out


def _flatten_placed(doc, tops, flat_copies, in_place=False, drawn=False, lines=None):
    """x123: a flat export of an assembly wrote each part once, where the part itself sits: a part used twice came
    out once (IGES / STL / 3MF / OBJ / AMF / VRML). Now one temporary copy per instance, at its place in the
    assembly (sub-assemblies followed), named as the instance. The caller owns just these copies.
    in_place: tops are the containers, links and bodies of a part, and stand where they are.
    drawn: the writer takes the triangles of the screen, so they must miss nothing.
    lines: as _shown_bodies fills it."""
    from . import exportguard, meshsafe
    exportguard.fresh(tops)
    out = _shown_bodies(tops, in_place, lines)
    if not out:
        return None
    # a copy has no history: a part that did not rebuild can only be seen here
    exportguard.require([o for _label, _sh, o, *_rest in out], rebuild=False)
    # The list returned to _solids may be extended with real sketches and
    # curves. Keep the cleanup records separate from the export selection.
    temps, fits = [], {}
    for label, sh, src, look, _trail in out:
        t = doc.addObject("Part::FeaturePython", FLAT)
        flat_copies.append((t.Name, t))
        _UnitLinkProxy(t)           # may carry the component's own name
        if t.ViewObject is not None:
            t.ViewObject.Proxy = 0
            if not drawn:
                t.ViewObject.Visibility = False         # else each copy gets the triangles of a picture nobody sees
            if drawn and sh.Faces:
                for prop in ("Deviation", "AngularDeflection"):         # as fine as the model is on the screen
                    if hasattr(src.ViewObject, prop):
                        setattr(t.ViewObject, prop, getattr(src.ViewObject, prop))
                key = (src.Document.Name, src.Name)
                if key not in fits:
                    fits[key] = meshsafe.view_settings(sh, t.ViewObject)
                if fits[key] is not None:
                    t.ViewObject.Deviation, t.ViewObject.AngularDeflection = fits[key]
                    sh = sh.copy(True, False)       # without the triangles it has
        t.Shape = sh
        t.Label = label
        _FLAT_LABEL[id(t)] = (t, label, src)
        try:
            if t.ViewObject is not None and src.ViewObject is not None:
                t.ViewObject.ShapeAppearance = (look,) if look is not None else src.ViewObject.ShapeAppearance
        except Exception as _fw_err:
            _fw_log("saveas.py:flat-colour", _fw_err)
        temps.append(t)
    return temps


def _drop_export_features(doc, owned):
    """Remove only this invocation's temporary objects, including on Cancel."""
    if not owned:
        return
    from . import scratchdoc
    for name, obj in reversed(owned):
        _FLAT_LABEL.pop(id(obj), None)
        _LINE_HOME.pop(id(obj), None)
        try:
            # A nested dialog can close a model or reuse a feature name.
            if scratchdoc.is_open(doc) and doc.getObject(name) is obj:
                doc.removeObject(name)
        except Exception as error:
            _fw_log("saveas.py:drop-export-feature", error)
    # Do not restore an old GUI flag. A real edit can follow the preview.


def _points_on(f):
    """Points of the face f, one after the other: first a few of its middle, then those of its mesh."""
    u0, u1, v0, v1 = f.ParameterRange
    for a, b in ((0.5, 0.5), (0.2, 0.3), (0.8, 0.7), (0.3, 0.8), (0.7, 0.2)):
        u, v = u0 + a * (u1 - u0), v0 + b * (v1 - v0)
        if f.isPartOfDomain(u, v):
            yield f.valueAt(u, v)
    pts, tris = f.tessellate(0.5)                       # near the face will do
    tris = sorted(tris, key=lambda t: (pts[t[1]] - pts[t[0]]).cross(pts[t[2]] - pts[t[0]]).Length, reverse=True)
    for t in tris[:5]:
        yield (pts[t[0]] + pts[t[1]] + pts[t[2]]) / 3.0


def _face_under(f, faces, boxes):
    """The number of the face that f is a piece of. A point on an edge lies on two of them (the middle of a half disc):
    the next one is asked then."""
    import Part
    first = 0
    for k, p in enumerate(_points_on(f)):
        # only faces that can hold the point: to measure to all 69 of a part for each piece took 22 s
        near = [n for n, box in enumerate(boxes) if box.isInside(p)] or range(len(faces))
        if len(near) == 1:
            return near[0]
        far = sorted((faces[n].distToShape(Part.Vertex(p))[0], n) for n in near)
        if far[1][0] - far[0][0] > 1e-4:
            return far[0][1]
        if k == 0:
            first = far[0][1]
    return first


def _split_look(src, old, tmp, new):
    """The colours of src on its split copy tmp: one for the whole body, or the colour of the face each piece is from."""
    try:
        looks = tuple(src.ViewObject.ShapeAppearance)
        if len(looks) > 1 and len(looks) == len(old.Faces):
            faces = old.Faces
            whole = {f.hashCode(): i for i, f in enumerate(faces)}
            boxes, picked = [f.BoundBox for f in faces], []
            for box in boxes:
                box.enlarge(0.5 + 0.02 * box.DiagonalLength)        # a shown face has the box of its mesh, a little too small
            for f in new.Faces:
                i = whole.get(f.hashCode())
                if i is None:
                    i = _face_under(f, faces, boxes)
                picked.append(looks[i])
            looks = tuple(picked)
        else:
            looks = looks[:1]
        if looks:
            tmp.ViewObject.ShapeAppearance = looks
    except Exception as _fw_err:
        _fw_log("saveas.py:split-colour", _fw_err)


def _shares_faces(o, sh):
    """True when a body painted face by face has one face at two places, as the two ends of a plain extrusion are.
    FreeCAD's STEP and IGES writer takes them for one face and mixes their colors up: only a copy keeps them apart."""
    if o.ViewObject is None or len(getattr(o.ViewObject, "ShapeAppearance", ())) < 2:
        return False
    alike = {}          # one face has the same range at both places: only such faces need a closer look
    for face in sh.Faces:
        at = tuple(round(v, 9) for v in face.Placement.toMatrix().A)
        alike.setdefault((len(face.Edges), face.ParameterRange), {}).setdefault(at, []).append(face)
    return any(a.isPartner(b) for moved in alike.values()
               for one, two in itertools.combinations(moved.values(), 2) for a in one for b in two)


def _split_once(o, sh, known, split=None):
    """stepdomes.split(sh), or split(sh), done once for all the copies of a body in an assembly: 60 equal plates took a minute."""
    from . import stepdomes
    split = split or stepdomes.split
    src = _FLAT_LABEL.get(id(o), (None, None, None))[2]
    if src is None:
        return split(sh)
    key, corners = (src.Document.Name, src.Name), [v.Point for v in sh.Vertexes]
    for first, points, cut in known.setdefault(key, []):
        move = sh.Placement.multiply(first.Placement.inverse())
        # a scaled or mirrored component is another shape
        if len(points) == len(corners) and len(first.Faces) == len(sh.Faces) and abs(first.Area - sh.Area) <= 1e-9 * sh.Area \
                and all((move.multVec(p) - q).Length < 1e-7 for p, q in zip(points, corners)) \
                and (move.multVec(first.CenterOfGravity) - sh.CenterOfGravity).Length < 1e-6 * sh.BoundBox.DiagonalLength:
            if cut is None:
                return None
            again = cut.copy(True, False)
            again.Placement = move.multiply(cut.Placement)
            return again
    cut = split(sh)
    known[key].append((sh, corners, cut))
    return cut


def _nurbs(sh, cut):
    """(cut with every face and edge a B-spline, a shape with its faces in the same order). In some places the halves of
    a ring cannot be turned into B-splines, and those of a ball come out bad: read back, one is gone. The whole one
    can, and is cut after that. Of several solids each is done for itself."""
    from . import stepdomes
    if sh.ShapeType in ("Compound", "CompSolid") and sh.Solids and stepdomes.holed_round(sh):
        import Part
        new = Part.makeCompound([stepdomes.as_splines(s) if s.ShapeType == "Solid" and stepdomes.holed_round(s)
                                 else _nurbs(s, stepdomes.split(s) or s)[0] for s in sh.childShapes()])
        return new, new
    sound = cut.isValid()
    for whole in (False, True):
        try:
            # toNurbs of a shape with the mesh it is shown by can end FreeCAD
            new = (sh if whole else cut).copy(True, False).toNurbs()
            if whole:
                new = stepdomes.split(new)
            for mend in (False, True):
                if new is None or len(new.Faces) != len(cut.Faces):
                    break
                if mend:
                    new.fix(1e-7, 1e-7, 1e-3)       # an outline that lies a little beside its face
                if not sound or new.isValid() and _same_rounds(new, cut, whole):
                    return new, new if whole else cut
        except Exception as error:
            App.Console.PrintLog("FreeCAD: NURBS: %s\n" % error)
    raise ValueError("no valid NURBS shape")


def _same_rounds(new, cut, whole):
    """False when a face of a ball or ring got larger or smaller as a B-spline: beside a hole its outline can run the wrong
    way round. The shape counts as valid then, only its mesh shows it. whole: the faces come in another order."""
    import Part
    pairs = [(a, b) for a, b in zip(new.Faces, cut.Faces) if isinstance(b.Surface, (Part.Sphere, Part.Toroid))]
    if not pairs:
        return True
    pairs = [(new, cut)] if whole else pairs
    return all(abs(_mesh_area(a) - _mesh_area(b)) <= 0.003 * _mesh_area(b) for a, b in pairs)


def _mesh_area(face):
    points, triangles = face.copy(True, False).tessellate(face.BoundBox.DiagonalLength / 1000.0)
    return sum((points[j] - points[i]).cross(points[k] - points[i]).Length for i, j, k in triangles) / 2.0


def _split_periodic(objs, doc, owned, step, halves=True, nurbs=False):
    """Split periodic faces: a copy of each shape with its periodic faces cut at the half-period
    (SolidWorks writes such faces in two halves). halves off: only what a STEP or an IGES file cannot hold otherwise.
    nurbs: every face and edge of the copy is a B-spline. Returns temporary objects to export, cleaned up by the caller."""
    from . import stepdomes
    temps, known, holed = [], {}, {}

    def copy_of(o, nurbs):
        sh = o.Shape
        if halves or nurbs:
            cut = _split_once(o, sh, known)
        elif step:
            cut = stepdomes.split(sh) if stepdomes.needs_halves(sh) else None
        else:
            cut = stepdomes.split(sh, _iges_halves)
        apart = not nurbs and _shares_faces(o, cut or sh)
        if cut is None and not nurbs and not apart:
            return
        cut = cut or sh
        like = cut          # the faces of a copy come in the same order
        if nurbs and sh.Solids and stepdomes.holed_round(sh):
            new = like = _split_once(o, sh, holed, stepdomes.as_splines if sh.ShapeType == "Solid" else lambda s: _nurbs(s, cut)[0])
        elif nurbs:
            new, like = _nurbs(sh, cut)
        else:
            new = cut.copy() if apart else cut
        tmp = doc.addObject("Part::FeaturePython", "ExportSplit")
        owned.append((tmp.Name, tmp))
        _UnitLinkProxy(tmp)         # the body's own name: a second "Pin" was written as "Pin001"
        tmp.ViewObject.Proxy = 0
        tmp.ViewObject.Visibility = False
        tmp.Shape = new
        tmp.Label = o.Label
        _split_look(o, sh, tmp, like)
        temps.append((o, tmp))

    for o in objs:
        if o.TypeId in ("App::Part", "Assembly::AssemblyObject") or o.isDerivedFrom("App::Link"):
            continue        # a container: one split copy of it would flatten its structure in the file
        for way in ((True, False) if nurbs else (False,)):      # a half ring can fail as NURBS: still in halves then, else the file loses it
            try:
                copy_of(o, way)
                break
            except Exception as error:
                if way:
                    App.Console.PrintWarning("%s: its surfaces could not be turned into NURBS and are written as they are.\n" % o.Label)
                App.Console.PrintLog("FreeCAD: split periodic faces on %s: %s\n" % (o.Label, error))
    return temps


def _with_precision(fn):
    """Use high trim curve accuracy: OpenCASCADE's write.precision.mode 1 (max) for one export."""
    calls = _schema_calls() if export_option("Use high trim curve accuracy", True) else None
    old = None
    if calls is not None:
        put, get = calls
        old = get(b"write.precision.mode")
        put(b"write.precision.mode", b"1")
    try:
        return fn()
    finally:
        if calls is not None and old:
            calls[0](b"write.precision.mode", old)


_SCHEMA = []


def _schema_calls():
    """OpenCASCADE's Interface_Static SetCVal and CVal, found in the TKXSBase library FreeCAD has
    loaded. FreeCAD reads its STEP scheme setting only when it starts, so Save As sets the scheme
    for one export here. None when the library or the calls are not found."""
    if _SCHEMA:
        return _SCHEMA[0]
    import ctypes
    found = None
    names = ("TKXSBase.dll", "TKXSBase", "libTKXSBase.so.7.8", "libTKXSBase.so.7.9", "libTKXSBase.so.7.7",
             "libTKXSBase.so", "libTKXSBase.dylib")
    setters = ("_ZN16Interface_Static7SetCValEPKcS1_", "?SetCVal@Interface_Static@@SA_NQEBD0@Z",
               "?SetCVal@Interface_Static@@SA_NPEBD0@Z")
    getters = ("_ZN16Interface_Static4CValEPKc", "?CVal@Interface_Static@@SAPEBDQEBD@Z",
               "?CVal@Interface_Static@@SAPEBDPEBD@Z")
    for name in names:
        try:
            lib = ctypes.CDLL(name)
        except OSError:
            continue
        put = next((getattr(lib, n) for n in setters if hasattr(lib, n)), None)
        get = next((getattr(lib, n) for n in getters if hasattr(lib, n)), None)
        if put is not None and get is not None:
            put.restype, put.argtypes = ctypes.c_bool, [ctypes.c_char_p, ctypes.c_char_p]
            get.restype, get.argtypes = ctypes.c_char_p, [ctypes.c_char_p]
            found = (put, get)
            break
    _SCHEMA.append(found)
    return found


def _have_ap203():
    return _schema_calls() is not None


def _step(objs, path, scheme):
    # exportopts-1119: Export face/edge properties off writes the shapes without their colours (Import.export)
    plain = not export_option("Export face/edge properties", True)
    calls = _schema_calls()          # stepopts94: AP214 set too, the kept STEP type may be another
    old = None
    if calls is not None:
        put, get = calls
        old = get(b"write.step.schema")
        put(b"write.step.schema", scheme.encode())
    # stepopts94: FreeCAD's own writer (ImportGui) takes the scheme from its setting each time
    kept = [App.ParamGet(k).GetString("Scheme", "") for k in STEP_SCHEME_KEYS]
    for k in STEP_SCHEME_KEYS:
        App.ParamGet(k).SetString("Scheme", scheme)
    try:
        try:
            if plain:
                raise ImportError("face/edge properties off")
            import ImportGui
            ImportGui.export(objs, path)
        except Exception:
            import Import
            Import.export(objs, path)
        import Part
        from . import stepdomes
        stepdomes.try_mend(path, [Part.getShape(o) for o in objs])
    finally:
        for k, v in zip(STEP_SCHEME_KEYS, kept):
            if v:
                App.ParamGet(k).SetString("Scheme", v)
            else:
                App.ParamGet(k).RemString("Scheme")
        if calls is not None and old:
            calls[0](b"write.step.schema", old)


def _part_dxf(doc, objs, path):
    """SolidWorks' part Save As DXF: the picked flat face's outline, else the part seen from
    the Top (its visible edges), flat at true size."""
    import Part
    shape = None
    for sel in Gui.Selection.getSelectionEx(doc.Name):
        for sub in sel.SubObjects:
            if isinstance(sub, Part.Face) and sub.Surface.__class__.__name__ == "Plane":
                n = sub.normalAt(0, 0)
                rot = App.Rotation(n, App.Vector(0, 0, 1))
                shape = sub.copy()
                shape.Placement = App.Placement(App.Vector(), rot).multiply(shape.Placement)
                shape = Part.Compound(shape.Edges)
                shape.translate(App.Vector(0, 0, -shape.BoundBox.ZMin))
                break
        if shape is not None:
            break
    if shape is None:
        import TechDraw
        whole = Part.makeCompound([o.Shape for o in objs])
        got = TechDraw.projectEx(whole, App.Vector(0, 0, 1))
        shape = Part.makeCompound([e for e in (got[0], got[1]) if e is not None and not e.isNull()])
    from . import drawdxf
    units, size = drawdxf.doc_units(doc)        # units105: written in the part's own units
    if units != 4:
        shape = shape.copy()
        shape.scale(1.0 / size)
    tmp = doc.addObject("Part::Feature", "DxfExport")
    tmp.Shape = shape
    try:
        import importDXF
        importDXF.export([tmp], path)
    finally:
        doc.removeObject(tmp.Name)
    _part_dxf_options(path, size)
    if units != 4:
        _set_insunits(path, units)


def _part_dxf_options(path, size=1.0):
    """fh201: Export Options > DXF/DWG on a part's DXF written here: Version (FreeCAD's writer gives R14 whatever
    was picked, SolidWorks' default is 2000-2002), Splines as polylines and End points merge."""
    try:
        from . import drawdxf, drawexport
        o = drawexport.options()
        ver = o.get("version") or drawdxf.TECHDRAW_VERSION
        merge = float(o.get("merge_distance") or 0.0) if o.get("merge") else 0.0
        splines = o.get("splines") != "Polylines"
        if ver == drawdxf.TECHDRAW_VERSION and merge <= 0 and splines:
            return
        src = path + ".fw.dxf"
        os.replace(path, src)
        try:
            drawdxf.convert(src, path, version=ver, splines=splines, merge=merge / (size or 1.0))
        except Exception:
            os.replace(src, path)           # the file as FreeCAD wrote it, rather than none
            raise
        os.remove(src)
    except Exception as _fw_err:
        _fw_log("saveas.py:part_dxf_options", _fw_err)


def _set_insunits(path, units):
    """The $INSUNITS of a DXF FreeCAD wrote (it writes millimetres, 4) changed to the document's unit."""
    try:
        with open(path, "r", errors="surrogateescape", newline="") as fh:
            text = fh.read()
        new = re.sub(r"(\$INSUNITS\r?\n\s*70\r?\n\s*)4(\r?\n)", r"\g<1>%d\2" % units, text, count=1)
        if new != text:
            with open(path, "w", errors="surrogateescape", newline="") as fh:
                fh.write(new)
    except Exception as _fw_err:
        _fw_log("saveas.py:_set_insunits", _fw_err)


def _part_dxf_panel(doc, path, dwg=False):
    """dxf90: SolidWorks' part Save As > Dxf opens the DXF / DWG Output PropertyManager (faces, annotation
    views, a sheet metal part's flat pattern) instead of writing a file straight away.
    fh265: Dwg the same; the Cleanup window's Save writes DXF files to a temporary folder, then each one is
    turned into a DWG next to path by FreeCAD's DWG converter."""
    objs = _solids(doc, "partdxf")
    if not objs:
        return False
    from . import smdxf
    if not dwg:
        return smdxf.start_part(doc, path, objs) is not None
    import tempfile
    tmp = tempfile.mkdtemp(prefix="fw_dwg_")
    stem = os.path.splitext(os.path.basename(path))[0]
    panel = smdxf.start_part(doc, os.path.join(tmp, stem + ".dxf"), objs)
    if panel is None:
        return False
    folder = os.path.dirname(path)
    accept = panel.accept

    def converted(cleanup):
        failed = []
        try:
            for src in list(getattr(cleanup, "saved", None) or []):
                dst = os.path.join(folder, os.path.splitext(os.path.basename(src))[0] + ".dwg")
                try:
                    to_dwg(src, dst)
                    remember_folder(dst)
                except Exception as error:
                    failed.append("%s: %s" % (os.path.basename(dst), error))
        finally:
            _drop_folder(tmp)
        if failed:
            QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "Save As", (
                "%s was not saved. Check that the folder can be written to and that the file is not open in "
                "another program.\n\n%s" % (os.path.basename(path), "\n".join(failed))))

    reject = panel.reject

    def accept_then_convert():
        done = accept()
        cleanup = getattr(panel, "cleanup", None)
        if done and cleanup is not None:
            cleanup.accepted.connect(lambda c=cleanup: _safe_call(converted, c))
            cleanup.rejected.connect(lambda: _drop_folder(tmp))
        return done

    def reject_and_drop():
        try:
            return reject()
        finally:
            _drop_folder(tmp)
    panel.accept = accept_then_convert
    panel.reject = reject_and_drop
    return True


def _drop_folder(folder):
    """The temporary folder a Dwg save wrote its DXF in, removed (only ever a fw_dwg_ folder of our own)."""
    try:
        import shutil
        if folder and os.path.basename(folder).startswith("fw_dwg_"):
            shutil.rmtree(folder, ignore_errors=True)
    except Exception as _fw_err:
        _fw_log("saveas.py:drop_folder", _fw_err)


def _safe_call(fn, *args):
    try:
        return fn(*args)
    except Exception as _fw_err:
        _fw_log("saveas.py:%s" % getattr(fn, "__name__", "call"), _fw_err)


def to_dwg(dxf, dwg):
    """fh265: a DXF file made into a DWG by FreeCAD's DWG converter (ODA, LibreDWG or QCAD, as Preferences >
    Import-Export > DWG picks), as drawexport does for a drawing."""
    import importDWG
    convert = getattr(importDWG, "convertToDwg", None)
    # written beside the DXF first (ODA names its file after the DXF), so a file already at dwg is only
    # replaced once the converter has made the new one
    out = os.path.splitext(dxf)[0] + ".dwg"
    if os.path.exists(out):
        os.remove(out)
    if convert is None or not convert(dxf, out) or not os.path.isfile(out):
        raise RuntimeError("the DWG converter did not write the file")
    try:
        os.replace(out, dwg)
    except OSError:                 # dwg is on another drive than the folder for temporary files
        import shutil
        beside = "%s.%d.new" % (dwg, os.getpid())
        try:
            shutil.copyfile(out, beside)
            os.replace(beside, dwg)
        finally:
            if os.path.exists(beside):
                os.remove(beside)
    return dwg


def _part_dwg(doc, objs, path):
    """fh265: a part's Dwg written straight away (checks, macros): its Dxf, then the DWG converter."""
    import tempfile
    folder = tempfile.mkdtemp(prefix="fw_dwg_")
    try:
        tmp = os.path.join(folder, "part.dxf")
        _part_dxf(doc, objs, tmp)
        to_dwg(tmp, path)
    finally:
        _drop_folder(folder)


def no_dwg_converter(path):
    """fh265: Dwg picked with no DWG converter installed: what to do first (no type that fails without a word).
    Returns the Dxf path to save instead, or None (DWG Settings... or Cancel)."""
    box = QtWidgets.QMessageBox(Gui.getMainWindow())
    box.setObjectName("FW_NoDwgConverter")
    box.setWindowTitle("Save As")
    box.setIcon(QtWidgets.QMessageBox.Information)
    box.setText("%s cannot be saved as Dwg yet: FreeCAD needs a DWG converter for this file type."
                % os.path.basename(path))
    box.setInformativeText("Install the ODA File Converter or LibreDWG, then pick it under DWG Settings. "
                           "Or save as Dxf now: programs that open DWG files open DXF files too.")
    settings = box.addButton("DWG Settings...", QtWidgets.QMessageBox.ActionRole)
    dxf = box.addButton("Save as Dxf", QtWidgets.QMessageBox.AcceptRole)
    box.addButton(QtWidgets.QMessageBox.Cancel)
    box.setDefaultButton(dxf)
    box.exec_()
    clicked = box.clickedButton()
    box.deleteLater()           # a parented box kept after it closed piles up (Reviewer)
    if clicked is settings:
        try:
            Gui.showPreferences("Import-Export")
        except Exception:
            Gui.runCommand("Std_DlgPreferences", 0)
        return None
    if clicked is dxf:
        return os.path.splitext(path)[0] + ".dxf"
    return None


STEP_WRITERS = {"step203": "AP203", "step214": "AP214IS", "step242": "AP242DIS"}
# units105: OpenCASCADE's names of the document length units (millimetres need nothing set)
OCC_UNITS = {"in": b"INCH", "ft": b"FT", "cm": b"CM", "m": b"M"}


def export_unit(doc):
    """(OpenCASCADE unit name, size in mm) of the document's length unit, None in millimetres:
    SolidWorks writes STEP and IGES in the part's or assembly's own units (an IPS part in inches)."""
    try:
        from . import unitspage
        sym, size = unitspage.length_unit(doc)
    except Exception as _fw_err:
        _fw_log("saveas.py:export_unit", _fw_err)
        return None
    name = OCC_UNITS.get(sym)
    return (name, size) if name and abs(size - 1.0) > 1e-12 else None


def _with_static(key, value, fn):
    """fn() with OpenCASCADE's setting key at value for this one export, the old value put back after."""
    calls = _schema_calls() if value else None
    if calls is None:
        return fn()
    put, get = calls
    old = get(key)
    put(key, value)
    try:
        return fn()
    finally:
        put(key, old or (b"MM" if key.endswith(b".unit") else value))


_STEP_CONVERTS = []


def _step_converts():
    """True when OpenCASCADE itself turns the model's millimetres into the STEP file's unit (FreeCAD 26.3's does,
    FreeCAD 1.1.4's only named the unit). Scaling the model as well made an inch part 25.4 times too small, so it is
    measured once on a 25.4 mm cube: its corners are at 1 or at 25.4."""
    if _STEP_CONVERTS:
        return _STEP_CONVERTS[0]
    import tempfile
    from . import scratchdoc
    active, folder = App.ActiveDocument, tempfile.mkdtemp(prefix="fw-unit-")
    path = os.path.join(folder, "cube.step")
    scratch = scratchdoc.new("FwUnitCheck")     # in the model's units: another unit would change the model's
    try:
        cube = scratch.addObject("Part::Box", "Cube")
        cube.Length = cube.Width = cube.Height = 25.4
        scratch.recompute()
        _with_static(b"write.step.unit", b"INCH", lambda: _step([cube], path, STEP_WRITERS["step214"]))
        with open(path, encoding="utf-8", errors="replace") as f:
            points = re.findall(r"CARTESIAN_POINT\s*\(\s*'[^']*'\s*,\s*\(([^)]*)\)", f.read())
        largest = max(abs(float(v)) for p in points for v in p.split(","))
        _STEP_CONVERTS.append(largest < 5.0)
    finally:
        scratchdoc.close_temporary(scratch)
        if active is not None and App.ActiveDocument is not active:
            App.setActiveDocument(active.Name)
        try:
            if os.path.exists(path):
                os.remove(path)
            os.rmdir(folder)
        except OSError as error:
            _fw_log("saveas.py:unit check", error)
    return _STEP_CONVERTS[0]


class _UnitLinkProxy:
    """The temporary link of a unit export carries its object's own label (it is gone after the export)."""
    def __init__(self, obj=None):
        if obj is not None:
            obj.Proxy = self

    def allowDuplicateLabel(self, obj):
        return True

    def dumps(self):
        return None

    def loads(self, state):
        return None


def _part_product_name(doc, objs):
    """units105: SolidWorks names a part's STEP product after the part's file (Bracket), not its body: the name a
    single-body part's STEP carries. None for an assembly or a part written as several bodies."""
    if len(objs) != 1 or any(o.TypeId == "Assembly::AssemblyObject" for o in doc.Objects):
        return None
    name = os.path.splitext(os.path.basename(getattr(doc, "FileName", "") or ""))[0] or doc.Label
    return name or None


def _name_products(doc, done=None):
    """Use part names for STEP products and track each temporary label as it is set."""
    if done is None:
        done = []
    try:
        from . import asmcore as ac
    except Exception as _fw_err:
        _fw_log("saveas.py:_name_products", _fw_err)
        return done

    def of_file(o):
        return os.path.splitext(os.path.basename(o.Document.FileName or ""))[0] or o.Document.Label

    def own(o):
        return o.Label.split("^")[0]            # a virtual part or assembly: Plate^Asm

    def call(o, name):
        if not name or o.Label == name:
            return
        old = o.Label
        try:
            o.Label = name
            done.append((o.Document, o.Name, o, old, o.Label))
        except Exception as _fw_err:
            _fw_log("saveas.py:_name_products label", _fw_err)

    top = ac.assembly_of(doc)
    waiting = [(o, o is top) for o in doc.Objects if o.TypeId == "Assembly::AssemblyObject"]
    seen, homes = set(), []
    while waiting:          # (object, it is what its file holds), with the parts of the subassemblies
        target, whole = waiting.pop(0)
        key = (target.Document.Name, target.Name)
        if key in seen:
            continue
        seen.add(key)
        if target.TypeId == "Assembly::AssemblyObject":
            if target.Document not in homes:
                homes.append(target.Document)
            try:
                for c in ac.components(target):
                    o = c.LinkedObject if c.TypeId == "Assembly::AssemblyLink" else c.getLinkedObject(True)
                    while o is not None and o.TypeId == "Assembly::AssemblyLink":
                        o = o.LinkedObject
                    if o is not None:
                        waiting.append((o, o.Document is not target.Document))
            except Exception as _fw_err:
                _fw_log("saveas.py:_name_products comps", _fw_err)
        call(target, of_file(target) if whole else own(target))
    for home in homes:      # a subassembly is written as an assembly of its own at each place: Gearbox, Gearbox-2
        count = {}
        for link in home.Objects:
            if link.TypeId != "Assembly::AssemblyLink":
                continue
            sub = link.LinkedObject
            while sub is not None and sub.TypeId == "Assembly::AssemblyLink":
                sub = sub.LinkedObject              # the subassembly of a subassembly
            if sub is None:
                continue
            name = of_file(sub) if sub.Document is not home and sub is ac.assembly_of(sub.Document) else own(sub)
            count[name] = count.get(name, 0) + 1
            call(link, name if count[name] == 1 else "%s-%d" % (name, count[name]))
    return done


def _unname_products(done):
    """Restore only our own labels. A label change cannot authorize clearing other edits."""
    if not done:
        return
    from . import scratchdoc
    for owner, key, obj, old, temporary in reversed(done):
        try:
            if scratchdoc.is_open(owner) and owner.getObject(key) is obj and obj.Label == temporary:
                obj.Label = old
        except Exception as _fw_err:
            _fw_log("saveas.py:_unname_products", _fw_err)


OUTPUT_CS = "ExportOutputCS"        # fh237: Export > Output coordinate system (a coordinate system's label, "" default)
CS_DEFAULT = "-- default --"


def coordinate_systems(doc):
    """The document's own coordinate systems (not the origins), for Output coordinate system."""
    return [o for o in (doc.Objects if doc is not None else [])
            if o.TypeId.endswith("CoordinateSystem") and o.TypeId != "App::Origin"]


def output_cs(doc):
    """fh237: SolidWorks' Output coordinate system: the placement that takes model coordinates into the
    coordinate system picked; None for -- default -- (or when this document has no such coordinate system)."""
    label = paths.params().GetString(OUTPUT_CS, "")
    if not label or doc is None:
        return None
    cs = next((o for o in coordinate_systems(doc) if o.Label == label), None)
    if cs is None:
        return None
    try:
        g = cs.getGlobalPlacement() if hasattr(cs, "getGlobalPlacement") else cs.Placement
        return g.inverse()
    except Exception as _fw_err:
        _fw_log("saveas.py:output_cs", _fw_err)
        return None


def _placed(obj, cs=None):
    """The object's placement in the model, or in the output coordinate system cs."""
    g = obj.getGlobalPlacement() if hasattr(obj, "getGlobalPlacement") else obj.Placement
    return cs.multiply(g) if cs is not None else g


def _unit_links(doc, objs, size, owned, labels=None, cs=None):
    """Scale STEP coordinates before export. Register each link before assigning its target."""
    links = []
    for i, o in enumerate(objs):
        link = doc.addObject("App::LinkPython", "FwUnitExport")
        owned.append((link.Name, link))
        _UnitLinkProxy(link)
        link.LinkedObject = o
        if abs(size - 1.0) > 1e-12:
            link.ScaleVector = App.Vector(1, 1, 1) * (1.0 / size)
        if cs is not None:
            # fh237: the link stands where the object stands in the output coordinate system (a link's
            # placement replaces the object's, and its offset is not scaled)
            pl = _placed(o, cs)
            link.Placement = App.Placement(pl.Base * (1.0 / size), pl.Rotation)
        link.Label = labels[i] if labels and i < len(labels) else o.Label
        try:
            link.ViewObject.Visibility = False
        except Exception:
            pass
        links.append(link)
    doc.recompute(links)
    return links


def _curves_object(doc, objs, owned):
    """Include wireframe edges alongside IGES solids and surfaces."""
    import Part
    edges = _bspline_edges(objs, output_cs(doc))
    if not edges:
        return None
    o = doc.addObject("Part::Feature", "IGESCurves")
    owned.append((o.Name, o))
    o.Shape = Part.makeCompound(edges)
    return o


_WRITER_ROWS = {"ExportKeepPlacement": True, "ExportHiddenObject": False}


def _keep_placement(fn):
    """fh237: SolidWorks writes a part where it sits in the model. FreeCAD's STEP/IGES writer drops the placement
    of a single object unless its Keep placement setting is on, so it is on for this export and put back after.
    Its Export hidden objects setting is off for the export: a hidden component was written to STEP and glTF, and to
    no other type."""
    g = App.ParamGet("User parameter:BaseApp/Preferences/Mod/Import")
    kept = {k: g.GetBool(k, False) for k in g.GetBools() or [] if k in _WRITER_ROWS}
    for key, on in _WRITER_ROWS.items():
        g.SetBool(key, on)
    try:
        return fn()
    finally:
        for key in _WRITER_ROWS:
            if key in kept:
                g.SetBool(key, kept[key])
            else:
                g.RemBool(key)


def _step_wires(doc, objs, owned, named, cs):
    """Output as > Wireframe geometry: the edges of each body or component, without faces."""
    import Part
    out, factor = [], _wire_scale(doc)
    for o in objs:
        shape = Part.getShape(o)
        if shape.isNull() or not shape.Edges:
            continue
        shape.Placement = _placed(o, cs or App.Placement())
        edges = Part.makeCompound([e.copy() for e in shape.Edges])
        if factor:
            edges.scale(factor)
        wire = doc.addObject("Part::FeaturePython", "FwWireExport")
        owned.append((wire.Name, wire))
        _UnitLinkProxy(wire)
        wire.Shape = edges
        wire.Label = named if named and len(objs) == 1 else _comp_label(o)
        out.append(wire)
    if not out:
        raise RuntimeError("nothing to export")
    return out


def _wire_scale(doc):
    """The factor the file's unit needs where OpenCASCADE does not convert by itself, None where it does."""
    unit = export_unit(doc)
    return 1.0 / unit[1] if unit and not _step_converts() else None


def _needs_step_root(source, occurrence):
    """Only a placed container needs an extra root, never a simple solid."""
    if occurrence.Placement.isIdentity():
        return False
    if source.isDerivedFrom("App::Link"):
        if source.ElementCount:
            return True
        source = source.getLinkedObject(True)
    return source is not None and source.TypeId in ("App::Part", "App::LinkGroup", "Assembly::AssemblyObject")


def _placed_root(doc, link, helpers, suffix=""):
    """An extra level around link: FreeCAD's writers leave out the place of a container that is written alone."""
    root = doc.addObject("App::Part", "FwStepRoot")
    helpers.append((root.Name, root))
    root.Label = link.Label + suffix
    root.addObject(link)
    link.Visibility = True
    doc.recompute([root])
    return root


def _gltf(doc, objs, path):
    """glTF, each body where it stands. FreeCAD writes a file with nothing in it for one body that stands away from
    the origin when it keeps the place, and puts the body at the origin when it does not."""
    import ImportGui
    helpers = []
    try:
        if len(objs) == 1 and not objs[0].Placement.isIdentity():
            objs = [_placed_root(doc, _unit_links(doc, objs, 1.0, helpers, cs=App.Placement())[0], helpers)]
        _keep_placement(lambda: ImportGui.export(objs, path))
    finally:
        _drop_export_features(doc, helpers)


def write_one(doc, path, writer="step214", objs=None):
    """The whole model (or objs) in one STEP or IGES file, where it stands and in the document's units: for the
    commands beside Save As (Share, Publish STEP 242, Task Scheduler...), which need that one file and ask nothing."""
    from . import exportguard, importloss
    if objs is None:
        for obj in doc.Objects:
            importloss.require_complete(obj)
    flat_copies = []
    with _NoEdit():
        try:
            objs = objs or _solids(doc, writer, flat_copies=flat_copies, one=True)
            exportguard.require(objs)
            _check_meshes(doc, objs, writer)
            if not objs or all(_no_shape(o) for o in objs):
                raise RuntimeError("nothing to export")
            _solid_export(doc, objs, path, writer, single=True)
        finally:
            _drop_export_features(doc, flat_copies)
    return path


def _solid_export(doc, objs, path, writer, single=None):
    """STEP/IGES with SolidWorks' Export options: split periodic faces, trim accuracy, and an assembly
    saved as one file or one file per component."""
    step = writer in STEP_WRITERS
    # Wireframe is a row of Save As: the one file of another command (write_one) holds the solids
    wires = step and single is None and paths.params().GetBool(STEP_WIRE, False)
    curved = writer == "iges" and single is None and iges_wireframe()
    if single is None:
        single = not step_option(STEP_SEPARATE) if step else \
            export_option("Save all components of an assembly in one file", True)
    parts = _component_parts(doc, objs, path, single)
    plan = _review_split(doc, parts)
    if plan is False:
        return False
    owned = []
    try:
        halves = _shape_option(writer, STEP_SPLIT)
        nurbs = writer == "iges" and iges_nurbs()
        temps = _split_periodic(objs, doc, owned, step, halves, nurbs)
        swap = {id(o): t for o, t in temps}
        groups = [(p, [swap.get(id(o), o) for o in group]) for p, group in parts]
        objs = [swap.get(id(o), o) for o in objs]

        unit = export_unit(doc)     # units105: SolidWorks writes STEP and IGES in the document's units
        named = _part_product_name(doc, objs)
        renamed = []
        cs = output_cs(doc)     # fh237: Output coordinate system

        def write_piece(p, group):
            helpers = []
            try:
                if wires:
                    edges = _step_wires(doc, group, helpers, named, cs)
                    return _with_static(b"write.step.unit", unit and unit[0],
                                        lambda: _step(edges, p, STEP_WRITERS[writer]))
                if step:
                    labels = [named] if named and len(group) == 1 else None
                    # A single STEP object still needs its scaled placement.
                    links = _unit_links(doc, group, unit[1] if unit and not _step_converts() else 1.0,
                                        helpers, labels, cs or App.Placement())
                    # The native writer drops an assembly root's placement when
                    # it is the only selection. Carry it on an occurrence instead.
                    if len(links) == 1 and _needs_step_root(group[0], links[0]):
                        links = [_placed_root(doc, links[0], helpers, " (STEP)")]
                    return _with_static(b"write.step.unit", unit and unit[0],
                                        lambda: _step(links or group, p, STEP_WRITERS[writer]))
                if curved and not iges_surfaces():
                    return _with_static(b"write.iges.unit", unit and unit[0], lambda: _iges_wireframe(group, p))
                try:
                    import ImportGui as igs
                except ImportError:         # FreeCAD without a window: no colors
                    import Import as igs
                curves = _curves_object(doc, group, helpers) if curved else None
                alone = len(group) == 1 and _needs_step_root(group[0], group[0])
                moved = _unit_links(doc, group, 1.0, helpers, cs=cs or App.Placement()) if cs is not None or alone else []
                places = [m.Placement for m in moved]
                if alone and _needs_step_root(group[0], moved[0]):
                    moved = [_placed_root(doc, moved[0], helpers)]
                items = (moved or group) + ([curves] if curves else [])
                done = _with_static(b"write.iges.brep.mode", iges_brep_mode(),
                                    lambda: _with_static(b"write.iges.unit", unit and unit[0],
                                                         lambda: igs.export(items, p)))
                from . import igeslook
                igeslook.put(p, group, places)
                return done
            finally:
                _drop_export_features(doc, helpers)

        def go():
            if plan is None:
                if write_piece(*groups[0]) is False:
                    raise OSError("The model export did not complete.")
                return None
            return _publish_parts(groups, write_piece, *plan)
        try:
            from . import partlines
            if writer in STEP_WRITERS:
                _name_products(doc, renamed)
            with partlines.hidden(objs, _line_kinds(writer)):
                return _with_precision(lambda: _keep_placement(go))
        finally:
            _unname_products(renamed)
    finally:
        _drop_export_features(doc, owned)


def iges_brep_mode():
    """System Options > Export > IGES > Output as: b"BRep" (Manifold Solid, type 186) or b"Faces" (Trimmed Surface, 144)."""
    mode = App.ParamGet("User parameter:BaseApp/Preferences/Mod/Part/IGES").GetInt("BrepMode", 0)
    return b"BRep" if mode == 1 else b"Faces"


def iges_nurbs():
    """System Options > Export > IGES > Surface representation: NURBS, every surface as type 128."""
    return paths.params().GetString(IGES_SURFACE_AS, IGES_REPRESENTATIONS[0]) == "NURBS"


def iges_wireframe():
    """System Options > Export > IGES > Output as: IGES wireframe (3D curves) ticked."""
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("IGESWireframe", False)


def iges_surfaces():
    """fh236: Output as: IGES solid/surface entities ticked (with neither ticked the solids are written)."""
    fw = App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks")
    return fw.GetBool("IGESSurfaces", True) or not fw.GetBool("IGESWireframe", False)


def _bspline_edges(objs, cs=None):
    """fh236: the bodies' edges as B-spline curves (IGES type 126, as SolidWorks' B-Splines (type 126)).
    fh237: in the output coordinate system cs when one is picked."""
    edges = []
    for o in objs:
        shape = getattr(o, "Shape", None)
        if shape is None or shape.isNull():
            continue
        for e in shape.Edges:
            try:
                n = e.toNurbs().Edges[0]
            except Exception:
                n = e.copy()
            if cs is not None:
                n.Placement = cs.multiply(n.Placement)
            edges.append(n)
    return edges


def _iges_wireframe(objs, path):
    """IGES as wireframe: the model's edges only (lines and curves, no surfaces or solids)."""
    import Part
    edges = _bspline_edges(objs, output_cs(objs[0].Document) if objs else None)
    if not edges:
        raise RuntimeError("Nothing to write as IGES wireframe")
    Part.makeCompound(edges).exportIges(path)


def stl_settings(keys=STL_KEYS):
    """(binary, resolution name, deviation mm, angle deg) of STL, or of PLY with PLY_KEYS."""
    p = paths.params()
    res = p.GetString(keys["resolution"], "Fine")
    if res in RESOLUTIONS:
        dev, ang = RESOLUTIONS[res]
    else:
        dev, ang = p.GetFloat(keys["deviation"], 0.05), p.GetFloat(keys["angle"], 10.0)
    return p.GetBool(keys["binary"], True), res, dev, ang


def stl_flags():
    p = paths.params()
    return {"unit": p.GetString(STL_UNIT, "Millimeters"), "info": p.GetBool(STL_INFO, True),
            "preview": p.GetBool(STL_PREVIEW, False), "keep": p.GetBool(STL_KEEP_SPACE, False),
            "single": p.GetBool(STL_SINGLE, STL_SINGLE_DEFAULT)}


MAX_FACETS = 3000000


class FacetLimit(RuntimeError):
    """The Maximum Size picked gives more triangles than MAX_FACETS."""


def facet_limit():
    """Define Maximum Facet Size: the longest side a triangle may have in mm, 0 when it is off."""
    p = paths.params()
    return max(0.0, p.GetFloat(STL_FACET_SIZE, STL_FACET_DEFAULT)) if p.GetBool(STL_FACET, False) else 0.0


def _cut_facets(mesh, limit):
    """The mesh with no triangle side longer than limit."""
    import Mesh
    if not mesh.CountFacets:
        return mesh
    pts, tris, _colour = _cut_triangles(mesh, [0] * mesh.CountFacets, limit)
    return Mesh.Mesh(([App.Vector(*p) for p in pts], tris))


def _cut_triangles(mesh, colour, limit):
    """Triangles with a side longer than limit are cut at the middle of that side until none is left. Both triangles
    of a side get the same new corner, so a closed mesh stays closed. The pieces keep their triangle's colour number.
    Returns (points as tuples, triangles, colour numbers)."""
    pts, tris = mesh.Topology
    too_many = FacetLimit("Cannot export with a Maximum Size of %g mm: it would give more than %d triangles. Set a "
                          "larger size in Options." % (limit, MAX_FACETS))
    if mesh.CountFacets + mesh.Area / (0.433 * limit * limit) > MAX_FACETS:
        raise too_many          # the least it can come to
    pts, longest = [(p.x, p.y, p.z) for p in pts], limit * limit * (1 + 1e-9)
    while True:
        mid, out, kept = {}, [], []

        def cut(a, b):
            key = (a, b) if a < b else (b, a)
            got = mid.get(key)
            if got is None:
                p, q = pts[key[0]], pts[key[1]]
                got = -1
                if (p[0] - q[0]) ** 2 + (p[1] - q[1]) ** 2 + (p[2] - q[2]) ** 2 > longest:
                    got = len(pts)
                    pts.append(((p[0] + q[0]) / 2, (p[1] + q[1]) / 2, (p[2] + q[2]) / 2))
                mid[key] = got
            return got
        for (a, b, c), k in zip(tris, colour):
            ab, bc, ca = cut(a, b), cut(b, c), cut(c, a)
            n = (ab >= 0) + (bc >= 0) + (ca >= 0)
            kept += [k] * (n + 1)
            if n == 0:
                out.append((a, b, c))
            elif n == 3:
                out += [(a, ab, ca), (ab, b, bc), (ca, bc, c), (ab, bc, ca)]
            else:
                # turn the triangle so that the cut side (n = 1) or the whole side (n = 2) is the first one
                while (ab < 0) == (n == 1):
                    a, b, c, ab, bc, ca = b, c, a, bc, ca, ab
                if n == 1:
                    out += [(a, ab, c), (ab, b, c)]
                else:
                    out += [(a, b, bc), (a, bc, ca), (ca, bc, c)]
        if len(out) == len(tris):
            break
        if len(out) > MAX_FACETS:
            raise too_many
        tris, colour = out, kept
    return pts, tris, colour


def _hex(c):
    return "#%02X%02X%02X" % tuple(int(round(max(0.0, min(1.0, x)) * 255)) for x in c[:3])


def _coloured_mesh(o, dev, ang, limit, cs):
    """The triangles of a body or component where it stands: (points as tuples, triangles, colors as #RRGGBB, the
    number of each triangle's color). Faces with their own appearance keep it."""
    looks = []
    try:
        looks = [_hex(m.DiffuseColor) for m in o.ViewObject.ShapeAppearance]
    except Exception as _fw_err:
        _fw_log("saveas.py:face-colours", _fw_err)
    many = len(set(looks)) > 1 and not _is_mesh(o) and len(looks) == len(o.Shape.Faces)
    mesh = _mesh_of(o, dev, ang, cs, many)
    palette, colour = [_colour_of(o)], [0] * mesh.CountFacets
    if many and mesh.countSegments() == len(looks):         # one segment per face
        palette = list(dict.fromkeys(looks))
        for i, look in enumerate(looks):
            k = palette.index(look)
            for f in mesh.getSegment(i):
                colour[f] = k
    if limit and mesh.CountFacets:
        pts, tris, colour = _cut_triangles(mesh, colour, limit)
        return pts, tris, palette, colour
    pts, tris = mesh.Topology
    return [(p.x, p.y, p.z) for p in pts], tris, palette, colour


def _stl_mesh(objs, dev, ang, limit=None):
    import Mesh
    mesh = Mesh.Mesh()
    cs = output_cs(objs[0].Document) if objs else None      # fh237: Output coordinate system
    for o in objs:
        part = _mesh_of(o, dev, ang, cs)
        mesh.addMesh(_cut_facets(part, limit) if limit else part)
    return mesh


def _stl_wire(mesh):
    """Draw the exported triangle edges without adding features to the model."""
    from pivy import coin
    pts, tris = mesh.Topology
    sep = coin.SoSeparator()
    sep.setName("FW_StlPreview")
    pick = coin.SoPickStyle()
    pick.style = coin.SoPickStyle.UNPICKABLE
    sep.addChild(pick)
    colour = coin.SoBaseColor()
    colour.rgb = (0.05, 0.25, 0.75)
    sep.addChild(colour)
    style = coin.SoDrawStyle()
    style.lineWidth = 1
    sep.addChild(style)
    coords = coin.SoCoordinate3()
    coords.point.setValues(0, len(pts), [(p.x, p.y, p.z) for p in pts])
    sep.addChild(coords)
    lines = coin.SoIndexedLineSet()
    idx = []
    for a, b, c in tris:
        idx += [a, b, c, a, -1]
    lines.coordIndex.setValues(0, len(idx), idx)
    sep.addChild(lines)
    return sep


_ASKED = []         # the document a person is saving from the Save As or Export box


def _stl_info(doc, groups, binary):
    """SolidWorks' STL info box (Show STL info before file saving), with the triangles shown in the
    view first when Preview before saving file is on. True: save."""
    flags = stl_flags()
    scene = overlay = None
    lines = []
    try:
        if flags["preview"] and doc is not None:
            try:
                from pivy import coin
                from . import scratchdoc
                if not scratchdoc.is_open(doc) or App.ActiveDocument is not doc:
                    raise RuntimeError("The exporting document is no longer active.")
                scene = Gui.getDocument(doc.Name).activeView().getSceneGraph()
                overlay = coin.SoSeparator()
                overlay.setName("FW_StlInfoPreview")
                for _p, mesh in groups:
                    overlay.addChild(_stl_wire(mesh))
                scene.addChild(overlay)
                Gui.updateGui()
            except Exception as error:
                _fw_log("saveas.py:info_overlay", error)
                lines.append("The triangle preview is unavailable.")
        for path, mesh in groups:
            size = 84 + 50 * mesh.CountFacets if binary else None
            lines.append("File: %s\nFile format: %s\nNumber of triangles: %d%s" % (
                path, "Binary" if binary else "ASCII", mesh.CountFacets,
                "\nFile size: %d (Bytes)" % size if size is not None else ""))
        if len(groups) > 1:
            total = sum(mesh.CountFacets for _p, mesh in groups)
            lines[-len(groups):] = ["No of Files: %d\nTotal Triangles: %d%s\nFile Format: %s" % (
                len(groups), total, "\nTotal File Size: %d (Bytes)" % (84 * len(groups) + 50 * total) if binary else "",
                "Binary" if binary else "ASCII")]
        box = QtWidgets.QMessageBox(Gui.getMainWindow())
        box.setObjectName("FW_StlInfo")
        box.setWindowTitle("Save As")
        box.setIcon(QtWidgets.QMessageBox.Information)
        box.setText("\n\n".join(lines) + "\n\nDo you want to save the file?")
        box.setStandardButtons(QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No)
        box.setDefaultButton(QtWidgets.QMessageBox.Yes)
        return box.exec_() == QtWidgets.QMessageBox.Yes
    finally:
        # Keep the original graph even if a callback changed the active view.
        # Never clear Modified, which may reflect a real edit during the dialog.
        if scene is not None and overlay is not None:
            try:
                if scene.findChild(overlay) >= 0:
                    scene.removeChild(overlay)
            except Exception as error:
                _fw_log("saveas.py:info_overlay_off", error)


class _PartialComponentExport(OSError):
    """Publication stopped after some component files were saved."""


def _component_parts(doc, objs, path, single):
    parts = _per_component(doc, objs, os.path.abspath(path), single)
    # Sanitizing separate labels such as Pin A and Pin-A can give both
    # components the same name. Reserve all genuine names before numbering.
    reserved = {p.casefold() for p, _ in parts}
    used, next_suffix, out = set(), {}, []
    for p, group in parts:
        key = p.casefold()
        if key in used:
            stem, ext = os.path.splitext(p)
            n = next_suffix.get(key, 2)
            while True:
                p = "%s_%d%s" % (stem, n, ext)
                n += 1
                if p.casefold() not in reserved and p.casefold() not in used:
                    break
            next_suffix[key] = n
        used.add(p.casefold())
        out.append((p, group))
    return out


_COMPONENT_WRITERS = ("step203", "step214", "step242", "iges", "stl", "vrml")


def _component_tickets(doc, parts):
    from . import filecmds
    source = doc.FileName if doc is not None else None

    def ticket_for(target):
        if doc is not None:
            return _dialog_destination(doc, source, target)
        return filecmds._pack_ticket(target, set())

    tickets = {p: ticket_for(p) for p, _ in parts}
    keys = {ticket[0] for ticket in tickets.values()}
    if source and filecmds._pack_key(source) in keys:
        raise ValueError("Choose a destination different from the open model.")
    if len(keys) != len(parts):
        raise ValueError("Two assembly components refer to the same destination.")
    return tickets, ticket_for


def _confirm_components(parts, tickets, ticket_for):
    # The file picker only asked about the base name, not a sibling.
    if len(parts) > 1:
        for path, _ in parts:
            if tickets[path][1] is not None:
                if not App.GuiUp:
                    raise FileExistsError(path)
                if not _replace_ok(path):
                    return False
    for path, _ in parts:
        if ticket_for(path) != tickets[path]:
            raise OSError("An export destination changed. Review %s." % path)
    return True


def _review_split(doc, parts):
    # No new prompt or change of destination for a single solid or VRML file.
    if len(parts) == 1:
        return None
    owners = [(obj.Document, obj.Name, obj) for _, group in parts for obj in group]
    plan = _component_tickets(doc, parts)
    if not _confirm_components(parts, *plan):
        return False
    live = {id(item): item for item in App.listDocuments().values()}
    for owner, name, obj in owners:
        if owner is None or live.get(id(owner)) is not owner or owner.getObject(name) is not obj:
            raise OSError("A component changed. Review the assembly and export again.")
    return plan


def _publish_parts(groups, write_piece, tickets, ticket_for):
    """Finish every component before replacing the first destination."""
    import tempfile
    from . import asmpackgo, filecmds
    staged, saved = [], []
    folder = tempfile.mkdtemp(prefix=".fw-export-", dir=os.path.dirname(groups[0][0]))
    try:
        for path, group in groups:
            tmp = os.path.join(folder, os.path.basename(path))
            if os.path.lexists(tmp):
                raise FileExistsError(tmp)
            if write_piece(tmp, group) is False:
                raise OSError("The export did not complete %s." % path)
            stamp = asmpackgo._packed_stamp(tmp)
            staged.append((path, tmp, stamp))
            if not stamp[2]:
                raise OSError("The export produced an empty file for %s." % path)

        def check(path, tmp, stamp):
            if ticket_for(path) != tickets[path] or asmpackgo._packed_stamp(tmp) != stamp:
                raise OSError("The output changed during export. Review %s." % path)

        if len(staged) > 1:
            for row in staged:
                check(*row)
        for path, tmp, stamp in staged:
            check(path, tmp, stamp)
            filecmds._pack_commit(tmp, path, tickets[path], set())
            saved.append(path)
    except Exception as error:
        if saved:
            raise _PartialComponentExport(
                "Some files were saved before export stopped. Review them before retrying.\n\n%s\n\n%s"
                % ("\n".join(saved), error)) from error
        raise
    finally:
        for path, tmp, stamp in staged:
            try:
                # A new POSIX destination may still share the private file.
                # A replaced temporary path is never ours to discard.
                info = os.lstat(tmp)
                if (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns) == stamp:
                    filecmds._pack_discard(tmp)
            except FileNotFoundError:
                pass
            except OSError as error:
                _fw_log("saveas.py:component cleanup", error)
        try:
            os.rmdir(folder)
        except OSError as error:
            _fw_log("saveas.py:component staging", error)
    return tuple(saved) if len(saved) > 1 else True


def _stl(objs, path, doc=None):
    """STL with SolidWorks' Export Options: Binary/ASCII, resolution, Unit, moved to positive space
    unless 'Do not translate...' is on, one file per component of an assembly unless 'Save all
    components... in a single file' is on, and the STL info box before saving when asked.
    The files of an assembly are moved together, so they still fit each other (measured in SolidWorks' files)."""
    binary, _res, dev, ang = stl_settings()
    flags = stl_flags()
    scale = dict(STL_UNITS).get(flags["unit"], 1.0)
    parts = _component_parts(doc, objs, path, flags["single"])
    tickets, ticket_for = _component_tickets(doc, parts)
    groups = [(p, _stl_mesh(group, dev, ang, facet_limit())) for p, group in parts]
    box = App.BoundBox()
    for _p, mesh in groups:
        if mesh.CountPoints:
            box.add(mesh.BoundBox)
    for _p, mesh in groups:
        if not flags["keep"] and box.isValid():
            mesh.translate(-box.XMin, -box.YMin, -box.ZMin)
        if abs(scale - 1.0) > 1e-12:
            m = App.Matrix()
            m.scale(scale, scale, scale)
            mesh.transform(m)
    if flags["info"] and App.GuiUp and doc is not None and doc in _ASKED:
        if not _stl_info(doc, groups, binary):
            return False
    if not _confirm_components(parts, tickets, ticket_for):
        return False
    return _publish_parts(groups, lambda tmp, mesh: mesh.write(tmp, "STL" if binary else "AST"),
                          tickets, ticket_for)


TMF_UNIT, TMF_MATERIALS, TMF_APPEARANCES = "3MFUnit", "3MFIncludeMaterials", "3MFIncludeAppearances"
TMF_UNITS = (("Millimeters", "millimeter", 1.0), ("Centimeters", "centimeter", 10.0), ("Meters", "meter", 1000.0),
             ("Microns", "micron", 0.001), ("Inches", "inch", 25.4), ("Feet", "foot", 304.8))


def tmf_settings():
    p = paths.params()
    return p.GetString(TMF_UNIT, "Millimeters"), p.GetBool(TMF_MATERIALS, False), p.GetBool(TMF_APPEARANCES, False)


def _colour_of(o):
    try:
        vo = o.ViewObject
        app = getattr(vo, "ShapeAppearance", None)
        c = app[0].DiffuseColor if app else vo.ShapeColor
        return "#%02X%02X%02X" % tuple(int(round(max(0.0, min(1.0, x)) * 255)) for x in c[:3])
    except Exception:
        return "#B4B4B4"


def _is_mesh(o):
    return o.isDerivedFrom("Mesh::Feature")


def _mesh_of(o, dev, ang, cs, segments=False):
    """The triangles of a body, component or mesh body where it stands (in the output coordinate system cs)."""
    if _is_mesh(o):
        import Mesh
        mesh = o.Mesh.copy()
        mesh.Placement = _placed(o, cs)
        return Mesh.Mesh(mesh.Topology)     # its points where they stand: joining meshes leaves out a mesh's placement
    from . import meshsafe
    shape = o.Shape.copy(False)
    shape.Placement = _placed(o, cs) if hasattr(o, "getGlobalPlacement") or cs is not None else shape.Placement
    return meshsafe.mesh(shape, dev, ang * 3.14159265 / 180, segments, o.Label)


def _with_faces(objs):
    """The objects a mesh file can hold: a 3D curve or a sketch has no face to cut into triangles."""
    out = [o for o in objs if _is_mesh(o) or (getattr(o, "Shape", None) is not None and o.Shape.Faces)]
    if not out:
        raise RuntimeError("nothing to export")
    return out


def _3mf(doc, objs, path):
    """SolidWorks' 3MF with its Export Options: the unit, the resolution (STL's), and the part's
    material name and appearance colour as the 3MF base material of each body."""
    import zipfile
    from xml.sax.saxutils import quoteattr
    objs = _with_faces(objs)
    unit, with_mat, with_app = tmf_settings()
    _label, unit_name, scale = next((u for u in TMF_UNITS if u[0] == unit), TMF_UNITS[0])
    _binary, _res, dev, ang = stl_settings()
    cs, longest = output_cs(doc), facet_limit()     # fh237: Output coordinate system
    meshes = [_coloured_mesh(o, dev, ang, longest, cs) for o in objs]
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<model unit="%s" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">' % unit_name,
           ' <metadata name="Application">FreeCAD</metadata>', ' <resources>']
    materials = with_mat or with_app
    first, bases = [], 0            # the number of each object's first base material
    if materials:
        out.append('  <basematerials id="1">')
        for o, (_pts, _tris, palette, _colour) in zip(objs, meshes):
            name = quoteattr((_material_name(o) or "Material") if with_mat else _comp_label(o))
            colours = palette if with_app else ["#B4B4B4"]
            out += ['   <base name=%s displaycolor="%s" />' % (name, c) for c in colours]
            first.append(bases)
            bases += len(colours)
        out.append('  </basematerials>')
    ids = []
    for i, (o, (pts, tris, palette, colour)) in enumerate(zip(objs, meshes)):
        oid = i + 2
        ids.append(oid)
        out.append('  <object id="%d" name=%s type="model"%s>' % (oid, quoteattr(_comp_label(o)),
                                                                ' pid="1" pindex="%d"' % first[i] if materials else ""))
        out.append('   <mesh>')
        out.append('    <vertices>')
        out += ['     <vertex x="%.7g" y="%.7g" z="%.7g" />' % (x / scale, y / scale, z / scale) for x, y, z in pts]
        out.append('    </vertices>')
        out.append('    <triangles>')
        own = ['' if not k or not with_app else ' pid="1" p1="%d"' % (first[i] + k) for k in colour]
        out += ['     <triangle v1="%d" v2="%d" v3="%d"%s />' % (t + (c,)) for t, c in zip(tris, own)]
        out.append('    </triangles>')
        out.append('   </mesh>')
        out.append('  </object>')
    out.append(' </resources>')
    out.append(' <build>')
    out += ['  <item objectid="%d" />' % oid for oid in ids]
    out.append(' </build>')
    out.append('</model>')
    rels = ('<?xml version="1.0" encoding="UTF-8"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Target="/3D/3dmodel.model" Id="rel0" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel" />'
            '</Relationships>')
    types = ('<?xml version="1.0" encoding="UTF-8"?>\n<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
             '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
             '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/></Types>')
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", types)
        z.writestr("_rels/.rels", rels)
        z.writestr("3D/3dmodel.model", "\n".join(out))


def _is_asm(doc):
    return doc is not None and any(o.TypeId == "Assembly::AssemblyObject" for o in doc.Objects)


def _per_component(doc, objs, path, single):
    """[(path, objects)]: one file, or (an assembly, 'Save all components ... in one file' off) one file per
    component named "file - component-1.ext", as SolidWorks writes them."""
    if single or len(objs) < 2 or not _is_asm(doc):
        return [(path, objs)]
    stem, ext = os.path.splitext(path)
    homes = [_LINE_HOME.get(id(o), (None, None)) for o in objs]
    with_it = [home if t is o else None for o, (t, home) in zip(objs, homes)]
    parts = [(o, [o] + [x for x, home in zip(objs, with_it) if home is o]) for o, home in zip(objs, with_it)
             if home is None]
    if len(parts) < 2:
        return [(path, objs)]
    return [("%s - %s%s" % (stem, _comp_file(o), ext), group) for o, group in parts]


def _amf(objs, path, dev, ang):
    """AMF: one object per body or component with its name, and with SolidWorks' AMF options its material name and
    colors (FreeCAD's own writer melts them into one object called Mesh). Compressed: the same file in a zip."""
    from xml.sax.saxutils import escape
    p = paths.params()
    with_mat, with_app = p.GetBool(AMF_MATERIALS, True), p.GetBool(AMF_APPEARANCES, True)
    names = [_material_name(o) if with_mat else "" for o in objs]
    materials = list(dict.fromkeys(n for n in names if n))

    def rgb(c):
        return '<color><r>%.4g</r><g>%.4g</g><b>%.4g</b></color>' % tuple(int(c[k:k + 2], 16) / 255.0 for k in (1, 3, 5))
    out = ['<?xml version="1.0" encoding="UTF-8"?>', '<amf unit="millimeter" version="1.1">',
           ' <metadata type="cad">FreeCAD</metadata>']
    for k, name in enumerate(materials):
        out.append(' <material id="%d"><metadata type="name">%s</metadata></material>' % (k + 1, escape(name)))
    cs = output_cs(objs[0].Document)
    for i, o in enumerate(objs):
        pts, tris, palette, colour = _coloured_mesh(o, dev, ang, facet_limit(), cs)
        out.append(' <object id="%d">' % i)
        out.append('  <metadata type="name">%s</metadata>' % escape(_comp_label(o)))
        if with_app:
            out.append('  ' + rgb(palette[0]))
        out.append('  <mesh>')
        out.append('   <vertices>')
        out += ['    <vertex><coordinates><x>%.7g</x><y>%.7g</y><z>%.7g</z></coordinates></vertex>' % p for p in pts]
        out.append('   </vertices>')
        out.append('   <volume%s>' % (' materialid="%d"' % (materials.index(names[i]) + 1) if names[i] else ''))
        own = ['' if not k or not with_app else rgb(palette[k]) for k in colour]
        out += ['    <triangle>%s<v1>%d</v1><v2>%d</v2><v3>%d</v3></triangle>' % ((c,) + t) for t, c in zip(tris, own)]
        out.append('   </volume>')
        out.append('  </mesh>')
        out.append(' </object>')
    out.append('</amf>')
    data = ("\n".join(out) + "\n").encode("utf-8")
    if p.GetBool(AMF_COMPRESS, False):
        import zipfile
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr(os.path.basename(path), data)
        return
    with open(path, "wb") as f:
        f.write(data)


def _ply(objs, path):
    """PLY with SolidWorks' options: Binary or ASCII, Unit, its own Resolution and the appearances, as the colors of
    the corners. All bodies and components go in one file, where they stand. A face with its own appearance gets
    corners of its own, so its color does not run into the next face."""
    import struct
    objs = _with_faces(objs)
    p = paths.params()
    binary, _res, dev, ang = stl_settings(PLY_KEYS)
    unit, with_app = p.GetString(PLY_KEYS["unit"], "Millimeters"), p.GetBool(PLY_APPEARANCES, True)
    scale = dict(STL_UNITS).get(unit, 1.0)
    cs = output_cs(objs[0].Document)
    corners, faces = [], []
    for o in objs:
        pts, tris, palette, colour = _coloured_mesh(o, dev, ang, 0.0, cs)
        rgb = [tuple(int(c[k:k + 2], 16) for k in (1, 3, 5)) if with_app else () for c in palette]
        number = {}
        for t, k in zip(tris, colour):
            face = []
            for v in t:
                key = (v, k if with_app else 0)
                n = number.get(key)
                if n is None:
                    n = number[key] = len(corners)
                    x, y, z = pts[v]
                    corners.append((x * scale, y * scale, z * scale) + rgb[key[1]])
                face.append(n)
            faces.append(face)
    head = ["ply", "format %s 1.0" % ("binary_little_endian" if binary else "ascii"), "comment Created by FreeCAD",
            "comment Unit: %s" % unit, "element vertex %d" % len(corners),
            "property float x", "property float y", "property float z"]
    if with_app:
        head += ["property uchar red", "property uchar green", "property uchar blue"]
    head += ["element face %d" % len(faces), "property list uchar int vertex_indices", "end_header"]
    with open(path, "wb") as f:
        f.write(("\n".join(head) + "\n").encode("ascii"))
        if binary:
            corner, face = struct.Struct("<3f3B" if with_app else "<3f"), struct.Struct("<B3i")
            f.write(b"".join(corner.pack(*c) for c in corners))
            f.write(b"".join(face.pack(3, *t) for t in faces))
        else:
            row = "%.7g %.7g %.7g" + (" %d %d %d" if with_app else "") + "\n"
            f.write("".join(row % c for c in corners).encode("ascii"))
            f.write("".join("3 %d %d %d\n" % tuple(t) for t in faces).encode("ascii"))


def _mesh_file(objs, path):
    """AMF and OBJ: triangles at the STL/3MF/AMF resolution (SolidWorks' one Resolution for its mesh types)."""
    _binary, _res, dev, ang = stl_settings()
    objs = _with_faces(objs)
    if path.lower().endswith(".amf"):
        _amf(objs, path, dev, ang)
    else:
        _stl_mesh(objs, dev, ang, facet_limit()).write(path)


def _vrml(doc, objs, path):
    """VRML with SolidWorks' options: Output units (the numbers are in that unit) and, for an assembly, one
    file or one file per component."""
    import tempfile
    p = paths.params()
    unit = p.GetString(VRML_UNIT, VRML_UNIT_DEFAULT)
    scale = dict(VRML_UNITS).get(unit, 1.0)
    parts = _component_parts(doc, objs, path, p.GetBool(VRML_SINGLE, True))
    plan = _review_split(doc, parts)
    if plan is False:
        return False

    def write_piece(out, group):
        folder = tempfile.mkdtemp(prefix="fw-vrml-")
        tmp = os.path.join(folder, "model.wrl")
        try:
            if Gui.export(group, tmp) is False:
                raise OSError("VRML export did not complete.")
            with open(tmp, encoding="utf-8", errors="replace") as f:
                text = f.read()
        finally:
            try:
                os.remove(tmp)
                os.rmdir(folder)
            except OSError as error:
                _fw_log("saveas.py:vrml_tmp", error)
        if not text.strip():
            raise OSError("No VRML data was written.")
        if abs(scale - 1.0) > 1e-12:
            head, _nl, body = text.partition("\n")
            text = "%s\n# units: %s\nTransform {\n  scale %.9g %.9g %.9g\n  children [\n%s\n  ]\n}\n" % (
                head, unit.lower(), scale, scale, scale, body)
        with open(out, "w", encoding="utf-8") as f:
            f.write(text)

    if plan is None:
        write_piece(*parts[0])
        return path
    return _publish_parts(parts, write_piece, *plan)


def paper_mm(name):
    """(width, height) in mm, landscape, of a paper size in PAPERS (A4 when unknown)."""
    return next(((w, h) for n, w, h in PAPERS if n == name), (297.0, 210.0))


def image_settings():
    p = paths.params()
    from . import pictureout as P
    return {"type": p.GetString(IMG_TYPE, "RGB"), "output": p.GetString(IMG_OUTPUT, "Screen capture"),
            "dpi": p.GetInt(IMG_DPI, 300), "paper": p.GetString(IMG_PAPER, "A4"),
            "paper_size": (p.GetFloat(P.PAPER_WIDTH, P.USER_SIZE[0]), p.GetFloat(P.PAPER_HEIGHT, P.USER_SIZE[1])),
            "no_background": p.GetBool(P.NO_BACKGROUND, False), "tif": p.GetString(P.TIF_COMPRESSION, P.TIF_DEFAULT),
            "jpeg": p.GetInt(P.JPEG_QUALITY, P.JPEG_DEFAULT), "sheets": p.GetString(IMG_SHEETS, "Active sheet only")}


def image_size(doc=None):
    """(width, height, dots per inch) of the picture: the graphics area's own pixels (Screen capture; None dots per
    inch) or the paper at the DPI (Print capture), as SolidWorks' TIF/JPG/PNG options."""
    from . import pictureout
    st = image_settings()
    if st["output"] == "Print capture":
        w, h = st["paper_size"] if st["paper"] == pictureout.USER_PAPER else paper_mm(st["paper"])
        return pictureout.pixels(w, h, st["dpi"])
    try:
        view = Gui.getDocument((doc or App.ActiveDocument).Name).ActiveView
        size = view.getSize()
        # open126: a document whose window is behind another one has a 400 x 300 view; the graphics area is
        # the size of the window in front (SolidWorks' windows are all maximized)
        front = Gui.ActiveDocument
        if doc is not None and front is not None and front.Document is not doc and hasattr(front.ActiveView, "getSize"):
            size = front.ActiveView.getSize()
        if size[0] > 10 and size[1] > 10:
            return int(size[0]), int(size[1]), None
    except Exception as _fw_err:
        _fw_log("saveas.py:image_size", _fw_err)
    return 1920, 1080, None


def _image(doc, path):
    """TIF, JPG or PNG with SolidWorks' options: Image type (RGB, Grayscale, Black and White), Remove background, Output
    (Screen capture at the graphics area's size, or Print capture: the paper at the DPI) and each type's compression."""
    import shutil
    import tempfile
    from PySide import QtGui
    from . import pictureout, viewpicture
    st = image_settings()
    w, h, dpi = image_size(doc)
    behind = "Transparent" if pictureout.is_clear(st, path) else (
        "White" if st["no_background"] or st["type"] != "RGB" else "Current")
    folder = tempfile.mkdtemp(prefix="fw-img-")
    try:
        tmp = os.path.join(folder, "view.png")
        viewpicture.save(Gui.getDocument(doc.Name).ActiveView, tmp, w, h, behind)
        image = pictureout.read(tmp)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    if image.isNull():
        raise RuntimeError("the picture could not be made")
    if behind != "Transparent":
        image = image.convertToFormat(QtGui.QImage.Format_RGB32)
    pictureout.write(pictureout.toned(image, st["type"]), path, st, dpi)
    return path


def _part_pdf(doc, path):
    """Save As PDF for a part or an assembly. SolidWorks writes a 3D PDF there; FreeCAD has no 3D
    PDF (PRC/U3D) writer, so the page holds the model as the view shows it, with its name and
    date, on an A4 landscape sheet. A rough match beats a missing type."""
    import tempfile, time
    from PySide import QtGui
    from . import pictureout, viewpicture
    view = Gui.getDocument(doc.Name).ActiveView
    tmp = os.path.join(tempfile.gettempdir(), "freeworks_pdf_view_%d.png" % os.getpid())     # pkg321: per session
    p = paths.params()
    in_colour, header = p.GetBool(PDF_COLOR, True), p.GetBool(PDF_HEADER, False)
    pw, ph = paper_mm(p.GetString(PDF_PAPER, "A4"))
    viewpicture.save(view, tmp, 2400, int(2400 * ph / pw), "White")
    writer = QtGui.QPdfWriter(path)
    try:
        writer.setPageSize(QtGui.QPageSize(QtCore.QSizeF(ph, pw), QtGui.QPageSize.Millimeter))
        writer.setPageOrientation(QtGui.QPageLayout.Landscape)
    except Exception as _fw_err:
        _fw_log("saveas.py:699", _fw_err)
    writer.setResolution(300)
    writer.setTitle(doc.Label)
    painter = QtGui.QPainter(writer)
    try:
        page = painter.viewport()
        image = QtGui.QImage(tmp)
        if not in_colour:
            image = pictureout.toned(image, "Grayscale")
        margin = int(page.height() * 0.06)
        area = QtCore.QRect(margin, margin, page.width() - 2 * margin, page.height() - 3 * margin)
        scaled = image.scaled(area.size(), QtCore.Qt.KeepAspectRatio, QtCore.Qt.SmoothTransformation)
        x = area.x() + (area.width() - scaled.width()) // 2
        painter.drawImage(x, area.y(), scaled)
        font = painter.font()
        font.setPointSize(10)
        painter.setFont(font)
        if header:
            painter.drawText(QtCore.QRect(margin, page.height() - 2 * margin, page.width() - 2 * margin, margin),
                             QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter,
                             "%s    %s" % (doc.Label, time.strftime("%Y-%m-%d %H:%M")))
    finally:
        painter.end()
    try:
        os.remove(tmp)
    except OSError as _fw_err:
        _fw_log("saveas.py:722", _fw_err)
    return path


def write(doc, path, writer, *, part_save_year=None, with_refs=False):
    """Writes doc to path with writer; the document itself only for 'native'."""
    if writer in TEMPLATE_WRITERS:
        return save_template(doc, path, with_refs=with_refs)
    if writer == "asmpart":
        from . import asmaspart
        return asmaspart.write(doc, path)
    if writer == "native":
        _save_model_as(doc, path, with_refs=with_refs)
        return
    # An export is a copy: it does not make the model ask to be saved again. An edit made meanwhile still does.
    with _NoEdit():
        result = _write_export(doc, path, writer, part_save_year=part_save_year)
    for file in result if isinstance(result, (tuple, list)) else (path,):
        if isinstance(file, str) and _cut_off(file):
            raise _CutOffWrite(_STOPPED % os.path.basename(file))
    return result


def _cut_off(path):
    """True for an exported file without its end. The writers of these types say nothing when the disk is full."""
    ends = {".pdf": b"%%EOF", ".dxf": b"EOF", ".svg": b"</svg>"}
    kind = os.path.splitext(path)[1].lower()
    if kind not in ends and kind != ".stl" or not os.path.isfile(path):
        return False
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as file:
            head = file.read(84)
            file.seek(max(0, size - 1024))
            tail = file.read()
    except OSError as error:
        _fw_log("saveas.py:cut off", error)
        return False                # another program holds it for a moment: nothing is known against it
    if kind != ".stl":
        return ends[kind] not in tail
    if len(head) == 84 and size == 84 + 50 * int.from_bytes(head[80:], "little"):
        return False
    return not (head.lstrip().lower().startswith(b"solid") and b"endsolid" in tail)


class _NoEdit:
    """Takes back the "changed" mark that an export gives saved models: the one it writes gets temporary objects, and
    the parts of an assembly get another name for a moment."""

    def __enter__(self):
        self.watched = [_Unchanged(d) for d in App.listDocuments().values()]
        return self

    def __exit__(self, *_error):
        for watch in reversed(self.watched):
            watch.finish()
        return False


class _Unchanged:
    """Watches one model. Its mark stays when anything of its own was made, removed or changed (a rebuild before the
    export, for one)."""
    # cleanfiles: the class of our own features, noted whenever a file is written. _GroupTouched: FreeCAD's own sign that
    # something in a container was shown or hidden, which is watched itself
    NOTES = ("FreeWorksClass", "FreeWorksView", "_GroupTouched")

    def __init__(self, doc):
        self.doc, self.gui, self.edited, self.kept = doc, None, False, {}
        try:
            gui = Gui.getDocument(doc.Name)
            if not gui.Modified:
                self.names, self.meta, self.comment = {o.Name for o in doc.Objects}, dict(doc.Meta), doc.Comment
                App.addDocumentObserver(self)
                self.gui = gui
        except Exception as _fw_err:
            _fw_log("saveas.py:no-edit", _fw_err)

    def finish(self):
        if self.gui is None:
            return
        App.removeDocumentObserver(self)
        from . import scratchdoc
        try:
            if scratchdoc.is_open(self.doc) and not self.edited and self._as_before():
                if dict(self.doc.Meta) != self.meta:
                    self.doc.Meta = self.meta       # the body named for the file for a moment: "last modified" was set to now
                self.gui.Modified = False
        except Exception as _fw_err:
            _fw_log("saveas.py:no-edit", _fw_err)

    def _as_before(self):
        """The same objects, the same names, and the same notes (Meta), but for the dates kept of each feature."""
        from .featuredates import PREFIX
        now, old = ({k: v for k, v in dict(m).items() if not k.startswith(PREFIX)} for m in (self.doc.Meta, self.meta))
        if {o.Name for o in self.doc.Objects} != self.names or now != old:
            return False
        return all(self._same(prop, old, getattr(self.doc.getObject(name), prop))
                   for (name, prop), old in self.kept.items())

    @staticmethod
    def _same(prop, old, new):
        """autoslack gives an old feature FreeCAD's own small tolerance before a rebuild: no edit either."""
        return new == old or (prop == "FuzzyTolerance" and old == 0 and new == -1)

    def _own(self, obj):
        return obj.Document is self.doc and obj.Name in self.names

    def slotDeletedObject(self, obj):
        if self._own(obj):
            self.edited = True

    def slotBeforeChangeObject(self, obj, prop):
        """A name that is changed for the file and put back is no edit: keep what it was."""
        if self._own(obj) and (obj.Name, prop) not in self.kept and prop not in self.NOTES:
            old = getattr(obj, prop, None)
            if isinstance(old, (str, bool, int, float)) or prop == "Proxy":      # a Proxy: FreeCAD sets the same one again
                self.kept[(obj.Name, prop)] = old

    def slotChangedObject(self, obj, prop):
        if self._own(obj) and (obj.Name, prop) not in self.kept and prop not in self.NOTES:
            self.edited = True

    def slotChangedDocument(self, doc, prop):
        if doc is not self.doc or prop in ("Meta", "LastModifiedBy", "LastModifiedDate"):       # a copy sets the last two
            return
        if prop != "Comment" or doc.Comment != self.comment:    # FreeCAD: the same text again, in the assembly of a copied part
            self.edited = True


def _write_export(doc, path, writer, *, part_save_year=None):
    if writer == "cad" and path.lower().endswith(".sldasm"):
        from swfiles import save
        if save.writes_copy(doc):       # no shape is written: the checks below are for shapes
            return save.export_assembly([o for o in doc.RootObjects if o.TypeId == "Assembly::AssemblyObject"], path)
    if writer == "cad" and path.lower().endswith(".slddrw"):
        from swfiles.slddrw import fcbridge, writer as drawing
        if doc.Meta.get("FreeWorksSourceKind") == fcbridge.META_KIND:
            try:
                return fcbridge.save_as(doc, path)  # a copy of the opened drawing; it checks its models itself
            except drawing.SaveRefused as exc:      # save_as shows a text with this beginning as it is
                if str(exc).startswith("Cannot export "):
                    raise
                raise drawing.SaveRefused("Cannot export %s. %s" % (doc.Label, exc)) from exc
    # Whole-part exports may drop hidden inputs or flatten them to copies.
    # Explicit selection uses only its own dependency graph in _write_objs.
    if writer in ("step203", "step214", "step242", "iges", "cad", "stl", "3mf", "mesh", "ply", "vrml", "gltf") + IFC_WRITERS:
        from . import importloss
        for obj in doc.Objects:
            importloss.require_complete(obj)
    if writer == "cad":
        extension = os.path.splitext(path)[1].lower()
        if extension == ".sldprt":
            from swfiles import native_export, save
            if part_save_year is not None or native_export.available("sldprt"):
                # unchanged original, else the measured standalone layouts, else SOLIDWORKS, else plain words
                return save.save_part_document(doc, path, part_year=part_save_year)
        if extension[1:] in native_supporting.FORMATS:
            from swfiles import save
            return save.export_supporting(doc, path)
        if extension == ".sldasm":
            from swfiles.native_grid_assembly import MARKER as GRID_MATES
            from swfiles.native_linear_assembly import MARKER as LINEAR_PATTERN
            from swfiles.native_named_assembly import MARKER as NAMED_ASSEMBLY
            from swfiles.native_ujoint_bundle import MARKER as NATIVE_UJOINT

            if any(doc.Meta.get(marker) for marker in (GRID_MATES, LINEAR_PATTERN, NAMED_ASSEMBLY, NATIVE_UJOINT)):
                from swfiles import save
                return save.export_native_trial(doc, path)
        if extension in (".slddrw", ".asmdot", ".drwdot"):
            from swfiles import save
            return save.export_native_trial(doc, path)
    if writer in ("dxf", "dwg", "pdf", "svg", "drawimage"):
        pages = [o for o in doc.Objects if o.TypeId == "TechDraw::DrawPage"]
        if not pages:
            raise RuntimeError("the drawing has no sheet")
        try:
            from . import drawexport          # the drawings thread's writer: all sheets, no-print layers (drawings-land37)
        except Exception:
            drawexport = None
        if drawexport is not None:
            return drawexport.write(doc, path, writer)
        page = pages[0]
        if writer == "dxf":
            import TechDraw
            TechDraw.writeDXFPage(page, path)
        elif writer == "dwg":
            import TechDraw, importDWG, tempfile
            tmp = os.path.join(tempfile.mkdtemp(), "page.dxf")
            TechDraw.writeDXFPage(page, tmp)
            convert = getattr(importDWG, "convertToDwg", None)
            if convert is None or not convert(tmp, path):
                raise RuntimeError("the DWG converter did not write the file")
        elif writer == "pdf":
            import TechDrawGui
            TechDrawGui.exportPageAsPdf(page, path)
        else:
            import TechDrawGui
            TechDrawGui.exportPageAsSvg(page, path)
        return
    flat_copies = []
    try:
        objs = _solids(doc, writer, flat_copies=flat_copies)
        return _write_objs(doc, objs, path, writer)
    finally:
        _drop_export_features(doc, flat_copies)


def _no_shape(o):
    try:
        if _is_mesh(o):
            return not o.Mesh.CountFacets
        sh = getattr(o, "Shape", None)
        return sh is None or sh.isNull() or not (sh.Faces or sh.Edges)
    except Exception:
        return False


def _profile_failed(sketch):
    """A spreadsheet edit can precede the propagation of Touched to its sketch."""
    if not sketch.isValid() or "Invalid" in sketch.State:
        return True
    if not sketch.ExpressionEngine:
        return False
    if "Touched" in sketch.State:
        return True
    return any(dep.TypeId == "Spreadsheet::Sheet"
               and ("Touched" in dep.State or not dep.isValid())
               for dep in sketch.OutList)


_EXPORT_INPUTS = {
    "Part::Cut": ("Base", "Tool"),
    "Part::Fuse": ("Base", "Tool"),
    "Part::Common": ("Base", "Tool"),
    "Part::Section": ("Base", "Tool"),
    "Part::MultiFuse": ("Shapes",),
    "Part::MultiCommon": ("Shapes",),
    "Part::Compound": ("Links",),
    "Part::Extrusion": ("Base",),
    "Part::Mirroring": ("Source",),
    "Part::Revolution": ("Source",),
    "Part::Loft": ("Sections",),
    "Part::Sweep": ("Sections", "Spine"),
    "App::Link": ("LinkedObject",),
    "App::LinkPython": ("LinkedObject",),
}
_EXPORT_GROUPS = ("App::Part", "Assembly::AssemblyObject", "App::DocumentObjectGroup")
_EXPORT_OPTIONAL = frozenset(("Base", "Tool", "Shapes", "Links", "Source", "Sections",
                              "Spine", "Profile", "Originals", "BaseFeature", "Tools"))


def _shape_inputs(obj):
    """Only forward shape links. Never walk InList, expressions or an entire document."""
    if obj.TypeId in _EXPORT_GROUPS:
        yield from obj.Group
        return
    if obj.TypeId == "PartDesign::Body":
        if obj.Tip is not None:
            yield obj.Tip
        return
    required = _EXPORT_INPUTS.get(obj.TypeId)
    if required:
        fields = required
    elif obj.TypeId.startswith(("Part::", "PartDesign::")):
        fields = _EXPORT_OPTIONAL.intersection(getattr(obj, "PropertiesList", ()))
    else:
        return
    for name in fields:
        if not required and "PropertyLink" not in obj.getTypeIdOfProperty(name):
            continue
        value = getattr(obj, name, None)
        if not value and not required:
            continue
        # LinkSub is (object, names). LinkList contains objects and LinkSubList
        # contains pairs. The subelement names are not additional inputs.
        items = value if isinstance(value, list) else [value]
        if not items:
            raise RuntimeError("Cannot export %s. Repair the empty %s." % (obj.Label, name))
        for item in items:
            if isinstance(item, tuple):
                item = item[0] if item else None
            if not getattr(item, "Name", None):
                raise RuntimeError("Cannot export %s. Repair the missing %s." % (obj.Label, name))
            yield item


def _export_sources(objs):
    """Check each dependency once. A shared input is valid, a back edge is not."""
    active, done = set(), set()
    stack = [(obj, None) for obj in objs]
    while stack:
        obj, finished = stack.pop()
        if finished is not None:
            active.remove(finished)
            done.add(finished)
            continue
        key = (getattr(getattr(obj, "Document", None), "Name", None), obj.Name)
        if key in active:
            raise RuntimeError("Cannot export %s. Repair the circular link." % obj.Label)
        if key in done:
            continue
        active.add(key)
        stack.append((None, key))
        if obj.TypeId not in _EXPORT_GROUPS and obj.TypeId not in ("App::Link", "App::LinkPython"):
            yield obj
        stack.extend((child, None) for child in _shape_inputs(obj))


def _check_pattern_rim(obj, sketch):
    """A terminal converted rim can sit after Body.Tip and survive a count edit."""
    if not any(hasattr(sketch, key) for key in ("FwRimBound", "FwRimEvidence")):
        return
    try:
        from swfiles import rim_link
        reason = rim_link.reason(sketch)
    except Exception:
        reason = None
    if reason != "":
        raise RuntimeError("Cannot export %s. Verify the original pattern instance in %s "
                           "and rebuild the sketch." % (obj.Label, sketch.Label))


def _require_export_references(objs):
    # The stored shape can still be live before the queued file-open check.
    from . import contours, deleteface, importloss, lostbind, planarsurface, simplefeature
    for obj in _export_sources(objs):
        importloss.require_complete(obj)
        if obj.TypeId in ("PartDesign::Pad", "PartDesign::Pocket") and (
                hasattr(obj, "SWNormalOffsetScale") or hasattr(obj, "SWNormalOffsetScale2")):
            from . import pmfields
            pmfields.check_distance(obj)
        # A marked terminal sketch belongs to this body but is not a solid tip.
        if obj.TypeId == "PartDesign::Body":
            for sketch in obj.Group:
                if sketch.TypeId == "Sketcher::SketchObject":
                    _check_pattern_rim(obj, sketch)
        # Keep an explicit selection of a healthy earlier feature independent.
        tip = obj
        seen = set()
        while tip is not None:
            if tip.Name in seen:
                raise RuntimeError("Cannot verify the references of %s." % obj.Label)
            seen.add(tip.Name)
            # A failed expression can leave a valid-looking solid from the
            # previous solve. Profile is a separate link from BaseFeature.
            profile = tip
            if tip.TypeId in ("PartDesign::Pad", "PartDesign::Pocket",
                              "PartDesign::Revolution", "PartDesign::Groove"):
                profile = tip.Profile
                if isinstance(profile, (tuple, list)):
                    profile = profile[0] if profile else None
            if contours.is_helper(profile):
                # Thin walls and picked contours put a hidden profile between the feature and its sketch.
                if profile.Sketch is None or not profile.isValid() or _profile_failed(profile.Sketch):
                    raise RuntimeError("Cannot export %s. Repair the missing or failed sketch of %s "
                                       "and rebuild." % (obj.Label, tip.Label))
            if getattr(profile, "TypeId", None) == "Sketcher::SketchObject":
                _check_pattern_rim(obj, profile)
            if (getattr(profile, "TypeId", None) == "Sketcher::SketchObject"
                    and _profile_failed(profile)):
                raise RuntimeError("Cannot export %s. Repair the dimensions or expressions in %s "
                                   "and rebuild." % (obj.Label, profile.Label))
            if tip.TypeId in ("PartDesign::Pad", "PartDesign::Pocket", "Sketcher::SketchObject"):
                from . import capguard
                failure = capguard.reason(tip)
                if failure:
                    raise RuntimeError("Cannot export %s. %s" % (obj.Label, failure))
            if simplefeature.lost_fillet_pick(tip):
                raise RuntimeError("Cannot export %s. Reselect the missing reference in %s and rebuild."
                                   % (obj.Label, tip.Label))
            from . import lostpicks         # a pattern without its direction is valid and hands on the part before it
            failure = lostpicks.text(tip)
            if failure:
                raise RuntimeError("Cannot export %s. %s" % (obj.Label, failure))
            if getattr(tip, "SWStyleKind", "") in ("FullRoundFillet", "FaceFillet"):
                # A saved shape can outlive its executable Python feature on file restore.
                if not isinstance(getattr(tip, "Proxy", None), simplefeature.Feature):
                    raise RuntimeError("Cannot export %s. Reopen with FreeWorks enabled and rebuild %s."
                                       % (obj.Label, tip.Label))
                if not tip.isValid() or "Touched" in tip.State or tip.Shape.isNull():
                    raise RuntimeError("Cannot export %s. Repair and rebuild %s first." % (obj.Label, tip.Label))
            # On a failed dress-up the Body can present the unfilleted base as a valid solid.
            if hasattr(tip, "SetbackRefs") or getattr(tip, "FreeWorksClass", "").startswith(
                    "swstyle.setbackfillet:SetbackFilletFeature|"):
                from . import setbackfillet
                if (not setbackfillet.is_setback_fillet(tip) or not tip.isValid()
                        or "Touched" in tip.State or tip.Shape.isNull()
                        or any("?" in sub for link in (tip.Base, tip.SetbackRefs) if link for sub in link[1])):
                    raise RuntimeError("Cannot export %s. Repair the fillet edges and corner "
                                       "in %s and rebuild." % (obj.Label, tip.Label))
            if getattr(tip, "SWStyleKind", "") == "ExtendSurface":
                from . import surfacefeatures
                if (not isinstance(getattr(tip, "Proxy", None), surfacefeatures.SurfaceFeature)
                        or not tip.isValid() or "Touched" in tip.State or tip.Shape.isNull()
                        or surfacefeatures.missing_extension_pick(tip)):
                    raise RuntimeError("Cannot export %s. Repair the extension references "
                                       "in %s and rebuild." % (obj.Label, tip.Label))
            active = isinstance(getattr(tip, "Proxy", None), deleteface.DeleteFaceFeature)
            saved = getattr(tip, "FreeWorksClass", "").startswith("swstyle.deleteface:DeleteFaceFeature|")
            if active or saved:
                if (not active or deleteface.lost_selection(tip) or not tip.isValid()
                        or "Touched" in tip.State or tip.Shape.isNull()):
                    raise RuntimeError("Cannot export %s. Repair the missing Delete Face selection "
                                       "in %s and rebuild." % (obj.Label, tip.Label))
            # A failed feature keeps an earlier solid: without this the file silently lacks its cut or fillet.
            if (tip.TypeId.startswith(("PartDesign::", "Part::")) and tip.TypeId != "PartDesign::Body"
                    and not tip.isValid()):
                raise RuntimeError("Cannot export %s. %s did not rebuild. Repair it and rebuild."
                                   % (obj.Label, tip.Label))
            tip = tip.Tip if tip.TypeId == "PartDesign::Body" else getattr(tip, "BaseFeature", None)
        if obj.TypeId == "Part::Mirroring":
            source = obj.Source
        elif obj.TypeId == "Part::Extrusion":
            source = obj.Base
            if source is None or not source.isValid() or not obj.isValid():
                raise RuntimeError("Cannot export %s. Repair the extrusion and its profile and rebuild." % obj.Label)
        else:
            source = obj
        if isinstance(getattr(source, "Proxy", None), planarsurface.PlanarSurface) and planarsurface.missing_boundary(source):
            raise RuntimeError("Cannot export %s. Repair the extrusion or its missing Planar Surface boundary." % obj.Label)
        if lostbind.lost(source):
            raise RuntimeError("Cannot export %s. Restore the missing selection in %s's Support and rebuild."
                               % (obj.Label, source.Label))


def _write_objs(doc, objs, path, writer):
    if writer == "image":
        return _image(doc, path)
    from . import exportguard
    exportguard.require(objs)
    _check_meshes(doc, objs, writer)
    if writer == "partpdf":
        return _part_pdf(doc, path)
    if not objs or all(_no_shape(o) for o in objs):
        raise RuntimeError("nothing to export")     # open128: an empty Body counted as something
    if writer == "partdxf":
        _part_dxf(doc, objs, path)
    elif writer == "partdwg":
        _part_dwg(doc, objs, path)
    elif writer in ("step203", "step214", "step242", "iges"):
        return _solid_export(doc, objs, path, writer)
    elif writer == "stl":
        # Explicit cancellation and split output names must reach Save As.
        result = _stl(objs, path, doc)
        if result is not True:
            return result
    elif writer == "3mf":
        _3mf(doc, objs, path)
    elif writer == "mesh":
        _mesh_file(objs, path)
    elif writer == "ply":
        _ply(objs, path)
    elif writer == "vrml":
        result = _vrml(doc, objs, path)
        if result is False or isinstance(result, tuple):
            return result
    elif writer == "gltf":
        _gltf(doc, objs, path)
    elif writer in IFC_WRITERS:
        from . import ifcout
        ifcout.write(doc, objs, path, writer)
    elif writer == "cad":
        # SolidWorks part / assembly through our SolidWorks, Rhino through cadmpeg (swfiles)
        from swfiles import save
        ext = os.path.splitext(path)[1].lower()
        if ext in (".sldprt", ".prtdot"):
            save.export_part(objs, path)
        elif ext in (".sldasm", ".asmdot"):
            save.export_assembly(objs, path)
        else:
            from swfiles import cadconv
            cadconv.save_file(objs, path)
    else:
        raise RuntimeError("unknown type %s" % writer)


# ---------------------------------------------------------------- boxes
def _kb(size):
    return "%d bytes" % size if size < 10240 else ("%.0f KB" % (size / 1024.0) if size < 10 * 1048576
                                                     else "%.1f MB" % (size / 1048576.0))


class StlOptions(QtWidgets.QDialog):
    """SolidWorks' Export Options for STL: output as Binary or ASCII, Resolution Coarse, Fine or
    Custom, with the deviation and angle tolerance."""

    KEYS = STL_KEYS

    def __init__(self, parent=None):
        super().__init__(parent or Gui.getMainWindow())
        self.setObjectName("FW_StlOptions")
        self.setWindowTitle("Export Options")
        binary, res, dev, ang = stl_settings(self.KEYS)
        lay = QtWidgets.QVBoxLayout(self)
        out = QtWidgets.QGroupBox("Output as")
        ol = QtWidgets.QHBoxLayout(out)
        self.binary = QtWidgets.QRadioButton("Binary")
        self.ascii = QtWidgets.QRadioButton("ASCII")
        (self.binary if binary else self.ascii).setChecked(True)
        ol.addWidget(self.binary)
        ol.addWidget(self.ascii)
        ol.addStretch(1)
        ol.addWidget(QtWidgets.QLabel("Unit:"))
        self.unit = QtWidgets.QComboBox()
        self.unit.setObjectName("FW_StlUnit")
        self.unit.addItems([n for n, _s in STL_UNITS])
        self.unit.setCurrentText(paths.params().GetString(self.KEYS["unit"], "Millimeters"))
        ol.addWidget(self.unit)
        lay.addWidget(out)
        box = QtWidgets.QGroupBox("Resolution")
        rl = QtWidgets.QGridLayout(box)
        self.res = {}
        for i, name in enumerate(("Coarse", "Fine", "Custom")):
            b = QtWidgets.QRadioButton(name)
            b.setChecked(name == res)
            b.toggled.connect(self._toggled)
            self.res[name] = b
            rl.addWidget(b, 0, i)
        self.dev_label = QtWidgets.QLabel("Deviation")
        rl.addWidget(self.dev_label, 1, 0)
        self.dev = QtWidgets.QDoubleSpinBox()
        self.dev.setDecimals(4)
        self.dev.setRange(0.0001, 100.0)
        self.dev.setSuffix(" mm")
        self.dev.setValue(dev)
        rl.addWidget(self.dev, 1, 1)
        self.ang_label = QtWidgets.QLabel("Angle")
        rl.addWidget(self.ang_label, 2, 0)
        self.ang = QtWidgets.QDoubleSpinBox()
        self.ang.setRange(0.5, 90.0)
        self.ang.setSuffix(" deg")
        self.ang.setValue(ang)
        rl.addWidget(self.ang, 2, 1)
        # export87: SolidWorks' Custom sliders (coarse at the left, fine at the right) beside the values
        self.dev_slider = QtWidgets.QSlider(Qt.Horizontal)
        self.dev_slider.setObjectName("FW_StlDeviationSlider")
        self.dev_slider.setRange(0, 100)
        self.ang_slider = QtWidgets.QSlider(Qt.Horizontal)
        self.ang_slider.setObjectName("FW_StlAngleSlider")
        self.ang_slider.setRange(0, 100)
        rl.addWidget(self.dev_slider, 1, 2)
        rl.addWidget(self.ang_slider, 2, 2)
        self.facet = QtWidgets.QCheckBox("Define Maximum Facet Size")
        self.facet.setObjectName("FW_" + STL_FACET)
        self.facet_size = QtWidgets.QDoubleSpinBox()
        self.facet_size.setObjectName("FW_" + STL_FACET_SIZE)
        self.facet_size.setDecimals(3)
        self.facet_size.setRange(0.01, 100000.0)
        self.facet_size.setSuffix(" mm")
        self.facet_size.setToolTip("Maximum Size: the longest side a triangle may have")
        self.facet_size.setValue(paths.params().GetFloat(STL_FACET_SIZE, STL_FACET_DEFAULT))
        self.facet.setChecked(paths.params().GetBool(STL_FACET, False))
        self.facet_size.setVisible(self.facet.isChecked())
        self.facet.toggled.connect(self.facet_size.setVisible)
        rl.addWidget(self.facet, 3, 0, 1, 2)
        rl.addWidget(self.facet_size, 3, 2)
        self._sync_sliders()
        self.dev_slider.valueChanged.connect(self._slid)
        self.ang_slider.valueChanged.connect(self._slid)
        self.dev.valueChanged.connect(self._typed)
        self.ang.valueChanged.connect(self._typed)
        self.facet.toggled.connect(lambda _on: self._preview_timer.start())
        self.facet_size.valueChanged.connect(lambda _v: self._preview_timer.start())
        lay.addWidget(box)
        # export87: the result of the resolution on this document, and the triangles in the graphics area
        prev = QtWidgets.QGroupBox("Preview")
        pl = QtWidgets.QVBoxLayout(prev)
        self.show_preview = QtWidgets.QCheckBox("Show the triangles in the graphics area")
        self.show_preview.setObjectName("FW_StlShowPreview")
        self.show_preview.toggled.connect(lambda _on: self._refresh_preview())
        self.preview_info = QtWidgets.QLabel("")
        self.preview_info.setObjectName("FW_StlPreviewInfo")
        pl.addWidget(self.show_preview)
        pl.addWidget(self.preview_info)
        lay.addWidget(prev)
        self._overlay = None
        self._preview_timer = QtCore.QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(150)
        from . import safetimer
        self._preview_timer.timeout.connect(safetimer.calm(self._refresh_preview))
        self.checks = {}
        for key, text in ((STL_INFO, "Show STL info before file saving"), (STL_PREVIEW, "Preview before saving file"),
                          (STL_KEEP_SPACE, "Do not translate STL output data to positive space"),
                          (STL_SINGLE, "Save all components of an assembly in a single file")):
            c = QtWidgets.QCheckBox(text)
            c.setObjectName("FW_" + key)
            c.setChecked(paths.params().GetBool(key, {STL_SINGLE: STL_SINGLE_DEFAULT, STL_INFO: True}.get(key, False)))
            self.checks[key] = c
            lay.addWidget(c)
        # exportopts-1119: Preview is shown under Show STL info only when that is on (no greyed box)
        self.checks[STL_INFO].toggled.connect(lambda on: self.checks[STL_PREVIEW].setVisible(on))
        self.checks[STL_PREVIEW].setVisible(self.checks[STL_INFO].isChecked())
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self._toggled()
        self.binary.toggled.connect(lambda _on: self._preview_timer.start())

    # export87: sliders over the Custom values (log scale for the deviation)
    DEV_RANGE = (0.001, 2.0)
    ANG_RANGE = (0.5, 60.0)

    @staticmethod
    def _to_slider(v, lo, hi):
        import math
        v = max(lo, min(hi, v))
        return int(round(100 * (1 - math.log(v / lo) / math.log(hi / lo))))   # right = finer

    @staticmethod
    def _from_slider(i, lo, hi):
        return lo * (hi / lo) ** (1 - i / 100.0)

    def _sync_sliders(self):
        for slider, spin, rng in ((self.dev_slider, self.dev, self.DEV_RANGE), (self.ang_slider, self.ang, self.ANG_RANGE)):
            slider.blockSignals(True)
            slider.setValue(self._to_slider(spin.value(), *rng))
            slider.blockSignals(False)

    def _slid(self, *_a):
        for slider, spin, rng, nd in ((self.dev_slider, self.dev, self.DEV_RANGE, 4), (self.ang_slider, self.ang, self.ANG_RANGE, 1)):
            if slider is self.sender():
                spin.blockSignals(True)
                spin.setValue(round(self._from_slider(slider.value(), *rng), nd))
                spin.blockSignals(False)
        self._preview_timer.start()

    def _typed(self, *_a):
        self._sync_sliders()
        self._preview_timer.start()

    def resolution(self):
        """(deviation mm, angle deg) the boxes stand at."""
        name = next((n for n, b in self.res.items() if b.isChecked()), "Fine")
        return RESOLUTIONS.get(name, (self.dev.value(), self.ang.value()))

    def preview_mesh(self):
        """The document's export triangles at the resolution picked (None without a document or a solid)."""
        doc = App.ActiveDocument
        if doc is None:
            return None
        flat_copies = []
        try:
            objs = [o for o in _solids(doc, "stl", flat_copies=flat_copies) if not _no_shape(o)]
            if not objs:
                return None
            dev, ang = self.resolution()
            return _stl_mesh(objs, dev, ang, self.facet_size.value() if self.facet.isChecked() else 0.0)
        finally:
            _drop_export_features(doc, flat_copies)

    def _refresh_preview(self):
        why = "Open a part or an assembly to see its triangles here."
        try:
            mesh = self.preview_mesh()
        except Exception as error:
            mesh = None
            _fw_log("saveas.py:stl_preview", error)
            if isinstance(error, FacetLimit):
                why = str(error)
        if mesh is None:
            self.preview_info.setText(why)
            self._hide_overlay()
            return
        n = mesh.CountFacets
        self.preview_info.setText("%d triangles, file size about %s." % (n, _kb(self.file_size(n))))
        self.preview_count = n
        self._hide_overlay()
        if self.show_preview.isChecked():
            self._show_overlay(mesh)

    def file_size(self, triangles):
        return 84 + 50 * triangles if self.binary.isChecked() else 250 * triangles

    def _show_overlay(self, mesh):
        try:
            view = Gui.ActiveDocument.ActiveView
            sep = _stl_wire(mesh)
            view.getSceneGraph().addChild(sep)
            self._overlay = (view, sep)
        except Exception as error:
            _fw_log("saveas.py:stl_overlay", error)

    def _hide_overlay(self):
        if self._overlay is not None:
            view, sep = self._overlay
            self._overlay = None
            try:
                view.getSceneGraph().removeChild(sep)
            except Exception as error:
                _fw_log("saveas.py:stl_overlay_off", error)

    def done(self, r):
        self._hide_overlay()
        super().done(r)

    def showEvent(self, event):
        super().showEvent(event)
        self._preview_timer.start()

    def _toggled(self, *args):
        name = next(n for n, b in self.res.items() if b.isChecked()) if any(
            b.isChecked() for b in self.res.values()) else "Fine"
        custom = name == "Custom"
        if not custom:
            dev, ang = RESOLUTIONS[name]
            self.dev.setValue(dev)
            self.ang.setValue(ang)
        for w in (self.dev, self.ang, self.dev_label, self.ang_label, self.dev_slider, self.ang_slider):
            w.setVisible(custom)          # exportopts-1119: the tolerances only with Custom (no greyed boxes)
        self._sync_sliders()
        self._preview_timer.start()

    def keep(self):
        """Output as, Unit and Resolution, for STL or PLY."""
        p = paths.params()
        p.SetBool(self.KEYS["binary"], self.binary.isChecked())
        p.SetString(self.KEYS["resolution"], next((n for n, b in self.res.items() if b.isChecked()), "Fine"))
        p.SetFloat(self.KEYS["deviation"], self.dev.value())
        p.SetFloat(self.KEYS["angle"], self.ang.value())
        p.SetString(self.KEYS["unit"], self.unit.currentText())

    def accept(self):
        self.keep()
        p = paths.params()
        p.SetBool(STL_FACET, self.facet.isChecked())
        p.SetFloat(STL_FACET_SIZE, self.facet_size.value())
        for key, c in self.checks.items():
            p.SetBool(key, c.isChecked())
        super().accept()


class TmfOptions(StlOptions):
    """SolidWorks' Export Options for 3MF: Unit, Resolution (shared with STL), Include materials and
    Include appearances."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("FW_3mfOptions")
        unit, with_mat, with_app = tmf_settings()
        lay = self.layout()
        self.binary.parent().hide()           # 3MF has no Binary / ASCII
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Unit:"))
        self.unit = QtWidgets.QComboBox()
        self.unit.setObjectName("FW_3mfUnit")
        self.unit.addItems([u[0] for u in TMF_UNITS])
        self.unit.setCurrentText(unit)
        row.addWidget(self.unit, 1)
        lay.insertLayout(0, row)
        self.materials = QtWidgets.QCheckBox("Include materials")
        self.materials.setObjectName("FW_3mfMaterials")
        self.materials.setChecked(with_mat)
        self.appearances = QtWidgets.QCheckBox("Include appearances")
        self.appearances.setObjectName("FW_3mfAppearances")
        self.appearances.setChecked(with_app)
        lay.insertWidget(lay.count() - 1, self.materials)
        lay.insertWidget(lay.count() - 1, self.appearances)
        for c in getattr(self, "checks", {}).values():
            c.hide()                          # STL's own rows (STL info, positive space, single file)

    def accept(self):
        p = paths.params()
        p.SetString(TMF_UNIT, self.unit.currentText())
        p.SetBool(TMF_MATERIALS, self.materials.isChecked())
        p.SetBool(TMF_APPEARANCES, self.appearances.isChecked())
        # the Resolution rows are shared with STL; STL's Unit and its other rows stay as they were
        name = next((n for n, b in self.res.items() if b.isChecked()), "Fine")
        p.SetString(STL_RESOLUTION, name)
        p.SetFloat(STL_DEVIATION, self.dev.value())
        p.SetFloat(STL_ANGLE, self.ang.value())
        p.SetBool(STL_FACET, self.facet.isChecked())
        p.SetFloat(STL_FACET_SIZE, self.facet_size.value())
        QtWidgets.QDialog.accept(self)


class PlyOptions(StlOptions):
    """SolidWorks' Export Options for PLY: Output as, Unit, Resolution (PLY's own) and Include appearances."""
    KEYS = PLY_KEYS

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("FW_PlyOptions")
        for w, name in ((self.unit, "Unit"), (self.dev_slider, "DeviationSlider"), (self.ang_slider, "AngleSlider"),
                        (self.show_preview, "ShowPreview"), (self.preview_info, "PreviewInfo")):
            w.setObjectName("FW_Ply" + name)
        self.facet.setChecked(False)
        for w in [self.facet] + list(self.checks.values()):       # STL's own rows
            w.hide()
        self.appearances = QtWidgets.QCheckBox("Include appearances")
        self.appearances.setObjectName("FW_PlyAppearances")
        self.appearances.setChecked(paths.params().GetBool(PLY_APPEARANCES, True))
        self.layout().insertWidget(2, self.appearances)

    def file_size(self, triangles):
        corners = triangles // 2 + 2            # a closed body has half as many corners as triangles
        colours = self.appearances.isChecked()
        if self.binary.isChecked():
            return 250 + corners * (15 if colours else 12) + 13 * triangles
        return 250 + corners * (36 if colours else 26) + 16 * triangles

    def accept(self):
        self.keep()
        paths.params().SetBool(PLY_APPEARANCES, self.appearances.isChecked())
        QtWidgets.QDialog.accept(self)


DRAWING_WRITERS = ("pdf", "dxf", "dwg", "svg")

# exportopts-1119: SolidWorks' Export Options box (Save As > Options...): File Format, then that format's rows
# export87: SolidWorks 2024's File Format list, the formats FreeCAD writes (no ACIS, Parasolid, eDrawings, HCG)
FORMATS = (("IGES 5.3", ("iges",)), ("STEP", ("step203", "step214", "step242")), ("VRML", ("vrml",)),
           ("STL/3MF/AMF", ("stl", "3mf", "mesh")), ("PLY", ("ply",)), ("PDF", ("partpdf",)), ("TIF/JPG/PNG", ("image", "drawimage")),
           ("DXF/DWG", ("partdxf", "partdwg")), ("IFC", ("ifc", "ifc23")), ("Part from assembly", ("asmpart",)))
# The Save as types whose writer follows Output coordinate system (fh237): SolidWorks shows the drop-down for them
CS_WRITERS = ("step203", "step214", "step242", "iges", "stl", "3mf", "mesh", "ply", "ifc", "ifc23")
FORMAT_ALIASES = {"IGES": "IGES 5.3", "STL": "STL/3MF/AMF", "3MF": "STL/3MF/AMF", "AMF": "STL/3MF/AMF"}
STEP_SCHEMES = (("AP203", "step203"), ("AP214", "step214"), ("AP242", "step242"))
# stepopts94: SolidWorks' Export > STEP "Output as" is FreeCAD's own STEP scheme setting (Preferences >
# Import-Export > STEP), so File > Export follows it too; set now as well, FreeCAD reads it only at start
STEP_SCHEME_KEYS = ("User parameter:BaseApp/Preferences/Mod/Import/hSTEP", "User parameter:BaseApp/Preferences/Mod/Import",
                    "User parameter:BaseApp/Preferences/Mod/Part/STEP")
FC_SCHEMES = {"step203": "AP203", "step214": "AP214IS", "step242": "AP242DIS"}


def step_scheme():
    """The STEP type written when none is picked: step203 / step214 / step242."""
    for k in STEP_SCHEME_KEYS:
        v = App.ParamGet(k).GetString("Scheme", "")
        w = next((w for w, s in FC_SCHEMES.items() if s == v), None)
        if w:
            return w
    return "step214"


def step_schemes():
    """The STEP types this FreeCAD writes (AP203 and AP242 need OpenCASCADE's schema call)."""
    return [w for _t, w in STEP_SCHEMES if w == "step214" or _have_ap203()]


def set_step_scheme(writer):
    scheme = FC_SCHEMES.get(writer)
    if scheme is None:
        return
    for k in STEP_SCHEME_KEYS:
        App.ParamGet(k).SetString("Scheme", scheme)
    calls = _schema_calls()
    if calls is not None:
        try:
            calls[0](b"write.step.schema", scheme.encode())
        except Exception as _fw_err:
            _fw_log("saveas.py:set_step_scheme", _fw_err)
SHARED_ROWS = ("Export 3D Curve features", "Export sketch entities", "Use high trim curve accuracy",
               "Split periodic faces")
OPTION_WRITERS = tuple(w for _f, ws in FORMATS for w in ws) + DRAWING_WRITERS + ("partdxf",)


def format_of(writer):
    return next((f for f, ws in FORMATS if writer in ws), None)


def _store_export(text, value):
    from . import optionspages
    optionspages.set_stored("Export", text, bool(value))


class ExportOptions(QtWidgets.QDialog):
    """SolidWorks' Export Options: File Format at the top and the rows of that format. IGES: Output as
    (solid, surfaces or wireframe) and the assembly rows; STEP: Output as AP203 / AP214 / AP242 and Export
    face/edge properties; both: 3D curves, sketch entities, trim curve accuracy, split periodic faces;
    STL and 3MF: their own rows. The rows are the ones System Options > Export keeps."""

    def __init__(self, fmt="STEP", writer=None, parent=None, schemes=None):
        super().__init__(parent or Gui.getMainWindow())
        fmt = FORMAT_ALIASES.get(fmt, fmt)
        self.setObjectName("FW_ExportOptions")
        self.setWindowTitle("Export Options")
        lay = QtWidgets.QVBoxLayout(self)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("File Format:"))
        self.format = QtWidgets.QComboBox()
        self.format.setObjectName("FW_ExportFormat")
        self.format.addItems([f for f, _w in FORMATS])
        row.addWidget(self.format, 1)
        lay.addLayout(row)
        self.stack = QtWidgets.QStackedWidget()
        lay.addWidget(self.stack, 1)
        self.checks = {}
        self.panes = {}
        self.panes["IGES 5.3"] = self._iges()
        self.panes["STEP"] = self._step(writer, schemes)
        self.stl = self._embed(StlOptions)
        self.panes["STL/3MF/AMF"] = self._mesh_pane()
        self.ply = self._embed(PlyOptions)
        self.panes["PLY"] = self._ply_pane()
        self.rows = {}
        for f in ("VRML", "PDF", "TIF/JPG/PNG", "DXF/DWG", "IFC", "Part from assembly"):
            self.panes[f] = self._rows_pane(f)
        for f, _w in FORMATS:
            self.stack.addWidget(self.panes[f])
        self.format.currentTextChanged.connect(lambda f: self.stack.setCurrentWidget(self.panes[f]))
        self.format.setCurrentText(fmt)
        self.stack.setCurrentWidget(self.panes[fmt])
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel
                                             | QtWidgets.QDialogButtonBox.Help)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        buttons.helpRequested.connect(self._help)
        lay.addWidget(buttons)

    def _mesh_pane(self):
        """SolidWorks' STL/3MF/AMF: STL's rows (resolution shared by all three) and the 3MF rows."""
        pane = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(pane)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.stl)
        unit, with_mat, with_app = tmf_settings()
        box = QtWidgets.QGroupBox("3MF")
        bl = QtWidgets.QGridLayout(box)
        bl.addWidget(QtWidgets.QLabel("Unit:"), 0, 0)
        self.tmf_unit = QtWidgets.QComboBox()
        self.tmf_unit.setObjectName("FW_3mfUnit")
        self.tmf_unit.addItems([u[0] for u in TMF_UNITS])
        self.tmf_unit.setCurrentText(unit)
        bl.addWidget(self.tmf_unit, 0, 1)
        self.tmf_materials = QtWidgets.QCheckBox("Include materials")
        self.tmf_materials.setObjectName("FW_3mfMaterials")
        self.tmf_materials.setChecked(with_mat)
        self.tmf_appearances = QtWidgets.QCheckBox("Include appearances")
        self.tmf_appearances.setObjectName("FW_3mfAppearances")
        self.tmf_appearances.setChecked(with_app)
        bl.addWidget(self.tmf_materials, 1, 0, 1, 2)
        bl.addWidget(self.tmf_appearances, 2, 0, 1, 2)
        lay.addWidget(box)
        box = QtWidgets.QGroupBox("AMF")
        bl = QtWidgets.QVBoxLayout(box)
        self.amf_rows = {}
        for key, text, default in AMF_ROWS:
            c = QtWidgets.QCheckBox(text)
            c.setObjectName("FW_" + key)
            c.setChecked(paths.params().GetBool(key, default))
            bl.addWidget(c)
            self.amf_rows[key] = c
        lay.addWidget(box)
        self._cs_row(lay, "STL/3MF/AMF")
        lay.addStretch(1)
        return pane

    def _ply_pane(self):
        pane = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(pane)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.ply)
        self._cs_row(lay, "PLY")
        lay.addStretch(1)
        return pane

    def _rows_pane(self, fmt):
        """A format whose rows are System Options > Export's own (the same settings, kept the same way)."""
        import copy
        pane = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(pane)
        rows = []
        try:
            from . import optionspages
            sections = optionspages.export_sections(fmt)
        except Exception as error:
            _fw_log("saveas.py:rows_pane", error)
            sections = []
        for heading, settings in sections:
            box = QtWidgets.QGroupBox(heading or fmt)
            bl = QtWidgets.QVBoxLayout(box)
            for spec in settings:
                st = copy.copy(spec)
                bl.addWidget(st.widget())
                st.load()
                rows.append(st)
            lay.addWidget(box)
        lay.addStretch(1)
        self.rows[fmt] = rows
        try:
            from . import optionspages
            when = [(gb, optionspages.EXPORT_WHEN[gb.title()]) for gb in pane.findChildren(QtWidgets.QGroupBox)
                    if gb.title() in optionspages.EXPORT_WHEN]

            def follow():
                for gb, (key, value) in when:
                    gb.setVisible(optionspages.radio_picked(pane, key, value))
            for _gb, (key, value) in when:
                optionspages.radio_picked(pane, key, value, follow)
            follow()
        except Exception as error:
            _fw_log("saveas.py:rows_when", error)
        return pane

    def done(self, r):
        self.stl._hide_overlay()
        self.ply._hide_overlay()
        super().done(r)

    def _embed(self, cls):
        pane = cls(self)
        pane.setWindowFlags(Qt.Widget)
        for b in pane.findChildren(QtWidgets.QDialogButtonBox):
            b.hide()
        return pane

    def _check(self, layout, fmt, text, default):
        c = QtWidgets.QCheckBox(text)
        c.setObjectName("FW_Export_%s_%s" % (fmt, "".join(w.title() for w in text.split())[:40]))
        c.setChecked(export_option(text, default))
        layout.addWidget(c)
        self.checks.setdefault(fmt, {})[text] = c
        return c

    def _shared(self, layout, fmt):
        for text, default in zip(SHARED_ROWS, (True, False, True, True)):
            self._check(layout, fmt, text, default)

    def _iges(self):
        pane = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(pane)
        # fh253: SolidWorks' Output as: two check boxes, each with its entity type, as System Options > Export
        # shows them (fh236). The box had one list with "Wireframe (type 110)", so solids and curves could not
        # be written together from Save As > Options, and the two places disagreed
        box = QtWidgets.QGroupBox("IGES solid/surface features")
        bl = QtWidgets.QGridLayout(box)
        fw = paths.params()
        self.iges_surf = QtWidgets.QCheckBox("IGES solid/surface entities:")
        self.iges_surf.setObjectName("FW_ExportIgesSurfaces")
        self.iges_surf.setChecked(fw.GetBool("IGESSurfaces", True))
        self.iges_out = QtWidgets.QComboBox()
        self.iges_out.setObjectName("FW_ExportIgesOutput")
        for text, value in (("Manifold Solid (type 186)", 1), ("Trimmed Surface (type 144)", 0)):
            self.iges_out.addItem(text, value)
        mode = App.ParamGet("User parameter:BaseApp/Preferences/Mod/Part/IGES").GetInt("BrepMode", 0)
        self.iges_out.setCurrentIndex(max(0, self.iges_out.findData(1 if mode == 1 else 0)))
        self.iges_wire = QtWidgets.QCheckBox("IGES wireframe (3D curves):")
        self.iges_wire.setObjectName("FW_ExportIgesWireframe")
        self.iges_wire.setChecked(fw.GetBool("IGESWireframe", False))
        wire_type = QtWidgets.QComboBox()
        wire_type.setObjectName("FW_ExportIgesWireType")
        wire_type.addItem("B-Splines (type 126)", 126)
        bl.addWidget(self.iges_surf, 0, 0)
        bl.addWidget(self.iges_out, 0, 1)
        bl.addWidget(self.iges_wire, 1, 0)
        bl.addWidget(wire_type, 1, 1)
        self.iges_as = QtWidgets.QComboBox()
        self.iges_as.setObjectName("FW_ExportIgesRepresentation")
        self.iges_as.addItems(IGES_REPRESENTATIONS)
        self.iges_as.setCurrentText(fw.GetString(IGES_SURFACE_AS, IGES_REPRESENTATIONS[0]))
        bl.addWidget(QtWidgets.QLabel("Surface representation/System preference:"), 2, 0)
        bl.addWidget(self.iges_as, 2, 1)
        bl.setColumnStretch(1, 1)
        lay.addWidget(box)
        self._shared(lay, "IGES")
        asm = QtWidgets.QGroupBox("IGES assembly structure")
        al = QtWidgets.QVBoxLayout(asm)
        self._check(al, "IGES", "Save all components of an assembly in one file", True)
        self._check(al, "IGES", "Flatten assembly hierarchy", True)
        lay.addWidget(asm)
        self._cs_row(lay, "IGES 5.3")
        lay.addStretch(1)
        return pane

    def _cs_row(self, layout, fmt):
        """fh253: SolidWorks' Output coordinate system, the last row of IGES, STEP and STL/3MF (System Options >
        Export has it since fh237; Save As > Options left it out). -- default -- and the document's own
        coordinate systems; the one picked is the same kept setting."""
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Output coordinate system:"))
        combo = QtWidgets.QComboBox()
        combo.setObjectName("FW_ExportOutputCS")
        combo.addItem(CS_DEFAULT, "")
        try:
            for o in coordinate_systems(App.ActiveDocument):
                combo.addItem(o.Label, o.Label)
        except Exception as _fw_err:
            _fw_log("saveas.py:cs_row", _fw_err)
        have = paths.params().GetString(OUTPUT_CS, "")
        combo.setCurrentIndex(max(0, combo.findData(have)))
        row.addWidget(combo, 1)
        layout.addLayout(row)
        if not hasattr(self, "cs_combos"):
            self.cs_combos = {}
        self.cs_combos[fmt] = combo
        return combo

    def _step(self, writer, schemes):
        pane = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(pane)
        box = QtWidgets.QGroupBox("Output as")
        bl = QtWidgets.QHBoxLayout(box)
        self.schemes = {}
        for text, w in STEP_SCHEMES:
            if schemes is not None and w not in schemes:
                continue                     # only the STEP types this FreeCAD writes
            b = QtWidgets.QRadioButton(text)
            b.setObjectName("FW_ExportStep" + text)
            b.setChecked(w == (writer or step_scheme()))
            bl.addWidget(b)
            self.schemes[w] = b
        if self.schemes and not any(b.isChecked() for b in self.schemes.values()):
            next(iter(self.schemes.values())).setChecked(True)
        lay.addWidget(box)
        geometry = QtWidgets.QGroupBox("Geometry")
        gl = QtWidgets.QHBoxLayout(geometry)
        self.step_wire = {}
        for text, wire in STEP_GEOMETRY:
            b = QtWidgets.QRadioButton(text)
            b.setObjectName("FW_ExportStepWireframe" if wire else "FW_ExportStepSolid")
            b.setChecked(paths.params().GetBool(STEP_WIRE, False) == wire)
            gl.addWidget(b)
            self.step_wire[wire] = b
        lay.addWidget(geometry)
        self._check(lay, "STEP", "Export face/edge properties", True)
        self.step_rows = {}
        for key, text, _default in STEP_ROWS:
            c = QtWidgets.QCheckBox(text)
            c.setObjectName("FW_Export_STEP_%s" % "".join(w.title() for w in text.split())[:40])
            c.setChecked(step_option(key))
            c.setToolTip(STEP_TIPS.get(key, ""))
            lay.addWidget(c)
            self.step_rows[key] = c
        self._cs_row(lay, "STEP")
        lay.addStretch(1)
        return pane

    def scheme(self):
        """The STEP type picked under Output as (step203 / step214 / step242)."""
        return next((w for w, b in self.schemes.items() if b.isChecked()), "step214")

    def _help(self):
        try:
            from . import helpmenu
            from . import helpguide
            if helpguide.show_topic("export options") is None:
                helpmenu.show("home", search="export options")
        except Exception as _fw_err:
            _fw_log("saveas.py:export_help", _fw_err)

    def accept(self):
        fmt = self.format.currentText()
        for text, c in self.checks.get({"IGES 5.3": "IGES"}.get(fmt, fmt), {}).items():
            _store_export(text, c.isChecked())
        if fmt == "IGES 5.3":
            fw = paths.params()          # fh253: the same settings System Options > Export keeps (fh236)
            fw.SetBool("IGESSurfaces", self.iges_surf.isChecked())
            fw.SetBool("IGESWireframe", self.iges_wire.isChecked())
            fw.SetString(IGES_SURFACE_AS, self.iges_as.currentText())
            App.ParamGet("User parameter:BaseApp/Preferences/Mod/Part/IGES").SetInt("BrepMode",
                                                                                   int(self.iges_out.currentData()))
        elif fmt == "STEP":
            if self.schemes:
                set_step_scheme(self.scheme())       # stepopts94: the STEP type picked is kept, as SolidWorks
            p = paths.params()
            p.SetBool(STEP_WIRE, self.step_wire[True].isChecked())
            for key, c in self.step_rows.items():
                p.SetBool(key, c.isChecked())
        elif fmt == "STL/3MF/AMF":
            self.stl.accept()
            p = paths.params()
            p.SetString(TMF_UNIT, self.tmf_unit.currentText())
            p.SetBool(TMF_MATERIALS, self.tmf_materials.isChecked())
            p.SetBool(TMF_APPEARANCES, self.tmf_appearances.isChecked())
            for key, c in self.amf_rows.items():
                p.SetBool(key, c.isChecked())
        elif fmt == "PLY":
            self.ply.accept()
        cs = getattr(self, "cs_combos", {}).get(fmt)
        if cs is not None:
            paths.params().SetString(OUTPUT_CS, cs.currentData() or "")
        for st in self.rows.get(fmt, []):
            st.save()
        super().accept()


def _has_drawexport():
    try:
        from . import drawexport  # noqa: F401
        return True
    except Exception:
        return False


class _FileTypes(QtWidgets.QFileIconProvider):
    """The Type column of Open and Save As: a FreeCAD file says what it is (Part / Assembly / Drawing Document),
    as SolidWorks' does, not "Zip archive"."""
    NAMES = {"part": "FreeCAD Part Document", "assembly": "FreeCAD Assembly Document",
             "drawing": "FreeCAD Drawing Document"}

    def type(self, info):
        try:
            if info.isFile() and info.suffix().lower() == "fcstd":
                from . import fcstdinfo
                return self.NAMES.get(fcstdinfo.kind(info.absoluteFilePath()), "FreeCAD Document")
        except Exception as error:
            _fw_log("saveas.py:filetypes", error)
        return super().type(info)


def _file_types(box):
    try:
        box._fw_types = _FileTypes()        # kept with the box: the dialog does not own its provider
        box.setIconProvider(box._fw_types)
    except Exception as error:
        _fw_log("saveas.py:filetypes", error)


def last_folder():
    """open128: where Open and a first Save As start, as SolidWorks: the folder last opened from or saved to
    (FreeCAD's own FileOpenSavePath), else Documents, else the home folder. It started in the program's
    folder (Open) or the home folder (Save As) every time FreeCAD started."""
    try:
        p = App.ParamGet("User parameter:BaseApp/Preferences/General").GetString("FileOpenSavePath", "")
        if p and os.path.isdir(p):
            return p
    except Exception as _fw_err:
        _fw_log("saveas.py:last-folder", _fw_err)
    docs = os.path.join(os.path.expanduser("~"), "Documents")
    return docs if os.path.isdir(docs) else os.path.expanduser("~")


def remember_folder(path):
    try:
        folder = os.path.dirname(os.path.abspath(path))
        if os.path.isdir(folder) and not os.path.basename(folder).startswith("fw_versions_"):
            App.ParamGet("User parameter:BaseApp/Preferences/General").SetString("FileOpenSavePath", folder)
    except Exception as _fw_err:
        _fw_log("saveas.py:remember-folder", _fw_err)


def _edit_part_save_year(parent):
    dialog = QtWidgets.QDialog(parent)
    dialog.setObjectName("FW_SolidWorksPartSaveOptions")
    dialog.setWindowTitle(tr("SOLIDWORKS Part Options"))
    form = QtWidgets.QFormLayout(dialog)
    years = QtWidgets.QComboBox(dialog)
    years.setObjectName("FW_SolidWorksPartSaveYear")
    for text, choice in parent.part_save_year_choices:
        years.addItem(text, choice)
    years.setCurrentIndex(years.findData(parent.part_save_year))
    form.addRow(tr("Save version:"), years)
    buttons = QtWidgets.QDialogButtonBox(
        QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel, dialog)
    buttons.button(QtWidgets.QDialogButtonBox.Ok).setText(tr("OK"))
    buttons.button(QtWidgets.QDialogButtonBox.Cancel).setText(tr("Cancel"))
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    form.addRow(buttons)
    if dialog.exec():
        parent.part_save_year = years.currentData()
    dialog.deleteLater()


# SolidWorks' "Show PDF after saving" in the Save As box, shown while the type is PDF: ticked, the PDF written opens in
# the system's PDF viewer (the tick is remembered). Off (as shipped): no such box, as before.
SHOW_PDF_AFTER = False
SHOW_PDF_PARAM = "SaveAsShowPdf"
PDF_WRITERS = ("pdf", "partpdf")        # a drawing's PDF, a part's or assembly's 3D PDF


def _fw_params():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks")


def show_pdf_shown(writer):
    """Whether the Show PDF after saving box shows for this Save As type."""
    return bool(SHOW_PDF_AFTER) and writer in PDF_WRITERS


def show_pdf(path, opener=None):
    """The PDF written, opened in the system's PDF viewer. True when it was handed to the viewer."""
    if not path or not os.path.exists(path):
        return False
    if opener is None:
        from PySide import QtGui
        opener = QtGui.QDesktopServices.openUrl
    try:
        return bool(opener(QtCore.QUrl.fromLocalFile(path)))
    except Exception as _fw_err:
        _fw_log("saveas.py:show pdf", _fw_err)
        return False


# The type names as the Open and Save As boxes show them: each type by its short name, as the file's extension
# says it ("PDF (*.pdf)", not "Adobe Portable Document Format (*.pdf)"). Names SolidWorks already gives short keep
# its own wording (Dxf, Dwg, Tif, IGES, STL, VRML, Rhino). The lists above keep the long names as the
# types' ids (save_as(path, label) and the checks use them); only the box shows these.
SHORT_TYPE_NAMES = {
    "3D Manufacturing Format": "3MF",
    "Additive Manufacturing File": "AMF",
    "Polygon File Format": "PLY",
    "Adobe Portable Document Format": "PDF",
    "Portable Network Graphics": "PNG",
    "Wavefront OBJ": "OBJ",
    "Scalable Vector Graphics": "SVG",
}
TYPE_NAMES = "SaveAsTypeNames"      # param: "short" (default), "both" (PDF - Adobe Portable...), "full"


def type_name(name):
    """A Save as type's name as the box shows it (see SHORT_TYPE_NAMES)."""
    short = SHORT_TYPE_NAMES.get(name)
    if short is None:
        return name
    try:
        how = _fw_params().GetString(TYPE_NAMES, "short")
    except Exception:
        how = "short"
    if how == "full":
        return name
    if how == "both":
        return "%s - %s" % (short, name)
    return short


def type_label(label):
    """A whole type label ("Dxf (*.dxf)") with its name as the boxes show it ("DXF (*.dxf)")."""
    name, sep, pattern = label.partition(" (")
    return type_name(name) + sep + pattern


def save_dialog(doc):
    # MERGE-CHECK: frozen and live both changed this block; kept frozen (live text in swstylemerge050 README)
    """Show the Save As types and options for the current document."""
    from swfiles import native_export, part_save_version

    box = QtWidgets.QFileDialog(Gui.getMainWindow(), tr("Save As"))
    box.setObjectName("FW_SaveAs")
    box.setOption(QtWidgets.QFileDialog.DontUseNativeDialog, True)
    _file_types(box)
    box.setAcceptMode(QtWidgets.QFileDialog.AcceptSave)
    box.setLabelText(QtWidgets.QFileDialog.FileType, tr("Save as type:"))
    box.setLabelText(QtWidgets.QFileDialog.FileName, tr("File name:"))
    box.setLabelText(QtWidgets.QFileDialog.Accept, tr("Save"))
    box.setLabelText(QtWidgets.QFileDialog.Reject, tr("Cancel"))
    # Keep all Qt glob patterns and writer keys intact. Unattended callers of
    # save_types() and save_as(path, label) still use their original English IDs.
    types = []
    for label, extensions, writer in offered_types(doc):
        name, sep, pattern = label.partition(" (")
        types.append((tr(type_name(name)) + sep + pattern, extensions, writer))
    box.setNameFilters([t[0] for t in types])
    start = doc.FileName or os.path.join(last_folder(), doc.Label + ".FCStd")
    box.setDirectory(os.path.dirname(start))
    box._fw_name = _FileName(types, os.path.splitext(os.path.basename(start))[0])
    box.selectFile(box._fw_name.stem)
    options = QtWidgets.QPushButton(tr("Options..."))
    options.setObjectName("FW_SaveAsOptions")
    part_options = native_export.available("sldprt")
    box.part_save_year = None
    if part_options:
        box.part_save_year_choices = part_save_version.choices_for(doc, translate=tr)
        preferred = part_save_version.default_choice()
        box.part_save_year = preferred if any(
            choice == preferred for _, choice in box.part_save_year_choices) else "source"
    current = {"writer": "native", "extension": "fcstd"}

    def show_options():
        # MERGE-CHECK: frozen and live both changed this block; kept frozen (live text in swstylemerge050 README)
        """SolidWorks' Options...: the Export Options of the type picked (STL its own box, a drawing
        type its sheet options, every other type the Export page of System Options)."""
        if part_options and current["extension"] == "sldprt":
            _edit_part_save_year(box)
            return
        if current["writer"] in DRAWING_WRITERS:
            try:
                from . import drawexport
                drawexport.ExportOptionsDialog(doc, current["writer"], box).exec_()
                return
            except Exception as error:
                App.Console.PrintLog("FreeCAD: drawing export options: %s\n" % error)
        fmt = format_of(current["writer"])
        if fmt is not None:
            # exportopts-1119: one Export Options box with File Format, as SolidWorks' Save As > Options...
            have = [t[2] for t in types]
            dlg = ExportOptions(fmt, current["writer"], box, schemes=[w for w in have if w.startswith("step")])
            if dlg.exec() and dlg.format.currentText() == "STEP" and current["writer"] != dlg.scheme():
                label = next((t[0] for t in types if t[2] == dlg.scheme()), None)
                if label:
                    box.selectNameFilter(label)       # Output as AP203 / AP214 / AP242 picks that Save as type
                    chosen(label)
                    settled(label)
            return
        try:
            from . import options as optionsdlg
            page = optionsdlg.OptionsDialog(tab=0)
            page.select("Export")
            page.exec()
            page.deleteLater()
        except Exception as error:
            App.Console.PrintLog("FreeCAD: export options: %s\n" % error)
            StlOptions(box).exec()
    # SolidWorks' Description row under the file name
    box.description = QtWidgets.QLineEdit(box)
    box.description.setObjectName("FW_SaveAsDescription")
    box.description.setPlaceholderText(tr("Add a description"))
    try:
        box.description.setText(doc.Comment or "")
    except Exception as _fw_err:
        _fw_log("saveas.py:1001", _fw_err)
    options.clicked.connect(show_options)
    # SolidWorks: "Add a description" link; clicked, it turns into the text box (a description already there: the box)
    box.description_link = QtWidgets.QLabel('<a href="#">%s</a>' % tr("Add a description"), box)
    box.description_link.setObjectName("FW_SaveAsDescriptionLink")

    def edit_description(*_a):
        box.description_link.setVisible(False)
        box.description.setVisible(True)
        box.description.setFocus()
    box.description_link.linkActivated.connect(edit_description)
    has_text = bool(box.description.text())
    box.description.setVisible(has_text)
    box.description_link.setVisible(not has_text)
    _output_cs_combo(box, doc)
    from . import asmaspart
    geometry = asmaspart.add_rows(box, box)
    lay = box.layout()
    # SolidWorks' Save As rows under the type: Save as copy and continue / open, Include all referenced
    # components with Add prefix / Add suffix, and Advanced (the referenced files one by one)
    extras = QtWidgets.QWidget(box)
    el = QtWidgets.QGridLayout(extras)
    el.setContentsMargins(0, 0, 0, 0)
    box.save_mode = QtWidgets.QButtonGroup(extras)
    box.save_plain = QtWidgets.QRadioButton(tr("Save as"), extras)
    box.save_plain.setObjectName("FW_SaveAsPlain")
    box.save_plain.setChecked(True)
    box.save_continue = QtWidgets.QRadioButton(tr("Save as copy and continue"), extras)
    box.save_continue.setObjectName("FW_SaveAsCopyContinue")
    box.save_open = QtWidgets.QRadioButton(tr("Save as copy and open"), extras)
    box.save_open.setObjectName("FW_SaveAsCopyOpen")
    for i, b in enumerate((box.save_plain, box.save_continue, box.save_open)):
        box.save_mode.addButton(b, i)
        el.addWidget(b, i, 0)       # saveascol-1121: SolidWorks stacks the three under each other at the left
    box.include_refs = QtWidgets.QCheckBox(tr("Include all referenced components"), extras)
    box.include_refs.setObjectName("FW_SaveAsIncludeRefs")
    el.addWidget(box.include_refs, 0, 1, 1, 2)
    # extapps90: SolidWorks' pair of radios, Add prefix / Add suffix, sharing the one text field
    box.add_prefix = QtWidgets.QRadioButton(tr("Add prefix"), extras)
    box.add_prefix.setObjectName("FW_SaveAsAddPrefix")
    box.add_prefix.setChecked(True)
    box.add_suffix = QtWidgets.QRadioButton(tr("Add suffix"), extras)
    box.add_suffix.setObjectName("FW_SaveAsAddSuffix")
    box.affix = QtWidgets.QLineEdit(extras)
    box.affix.setObjectName("FW_SaveAsAffix")
    box.affix_group = QtWidgets.QButtonGroup(extras)
    box.affix_group.addButton(box.add_prefix)
    box.affix_group.addButton(box.add_suffix)
    el.addWidget(box.add_prefix, 1, 1)
    el.addWidget(box.add_suffix, 2, 1)
    el.addWidget(box.affix, 1, 2)
    advanced = QtWidgets.QPushButton(tr("Advanced"), extras)
    advanced.setObjectName("FW_SaveAsAdvanced")
    # SolidWorks: Advanced saves the files from its own box, and the Save As box goes with it
    advanced.clicked.connect(lambda: advanced_dialog(doc, box).exec() and box.reject())
    el.addWidget(advanced, 0, 3)

    def refs_toggled(on):
        for w in (box.add_prefix, box.add_suffix, box.affix):
            w.setEnabled(bool(on))
            w.setVisible(bool(on))          # shown with Include all referenced components (no greyed boxes)
    box.include_refs.toggled.connect(refs_toggled)
    refs_toggled(False)
    # extapps90: SolidWorks' "Hide Folders" (bottom left) folds the folder list away; the button then reads Browse Folders
    box.hide_folders = QtWidgets.QPushButton("\u25b4 " + tr("Hide Folders"), extras)
    box.hide_folders.setObjectName("FW_SaveAsHideFolders")
    box.hide_folders.setFlat(True)

    def toggle_folders():
        side = box.findChild(QtWidgets.QListView, "sidebar")
        show = side is not None and not side.isVisible()
        if side is not None:
            side.setVisible(show)
        box.hide_folders.setText("\u25b4 " + tr("Hide Folders") if show else "\u25be " + tr("Browse Folders"))
    box.hide_folders.clicked.connect(lambda checked=False: toggle_folders())
    # saveascol-1121: a small text button at the bottom left, as SolidWorks' (it was a bar across half the box)
    box.hide_folders.setSizePolicy(QtWidgets.QSizePolicy.Maximum, QtWidgets.QSizePolicy.Fixed)
    el.addWidget(box.hide_folders, 3, 0, Qt.AlignLeft)
    el.setColumnStretch(4, 1)
    box.show_pdf = QtWidgets.QCheckBox(tr("Show PDF after saving"), extras)
    box.show_pdf.setObjectName("FW_SaveAsShowPdf")
    box.show_pdf.setChecked(_fw_params().GetBool(SHOW_PDF_PARAM, False) if SHOW_PDF_AFTER else False)
    box.show_pdf.setVisible(False)          # shown only while the type is PDF (SHOW_PDF_AFTER)
    el.addWidget(box.show_pdf, 3, 1, 1, 2)
    try:        # Include all referenced components and Advanced only mean something when the document links to others
        linked = bool(referenced_documents(doc))
    except Exception:
        linked = False
    box._fw_linked = linked
    box.include_refs.setVisible(linked)
    advanced.setVisible(linked)
    if isinstance(lay, QtWidgets.QGridLayout):
        r = lay.rowCount()
        lay.addWidget(QtWidgets.QLabel(tr("Description:"), box), r, 0)
        desc = QtWidgets.QWidget(box)
        dl = QtWidgets.QHBoxLayout(desc)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.addWidget(box.description_link)
        dl.addWidget(box.description, 1)
        lay.addWidget(desc, r, 1)
        lay.addWidget(options, r, 2)
        lay.addWidget(box.output_cs_label, r + 1, 0)
        lay.addWidget(box.output_cs, r + 1, 1)
        lay.addWidget(geometry, lay.rowCount(), 0, 1, lay.columnCount())
        lay.addWidget(extras, lay.rowCount(), 0, 1, lay.columnCount())

    def chosen(label):
        _, (ext, *_), writer = next((t for t in types if t[0] == label), types[0])
        current["writer"] = writer
        current["extension"] = ext
        options.setEnabled(writer in OPTION_WRITERS or (part_options and ext == "sldprt"))
        options.setVisible(options.isEnabled())     # Options... only for a type that has options (exportopts-1119)
        box.show_pdf.setVisible(show_pdf_shown(writer))
        if writer in TEMPLATE_WRITERS:
            box.setDirectory(templates_dir())   # SolidWorks goes to the templates folder for a template type
        box.setDefaultSuffix(ext)
        _follow_copy_mode(box, writer)

    def picked(label):
        chosen(label)
        # before Qt changes the ending itself: it takes whatever stands after the last dot ("v2" of "bracket.v2")
        edit = box.findChild(QtWidgets.QLineEdit, "fileNameEdit")
        kind = next((t for t in types if t[0] == label), None)
        name = box._fw_name.fit(edit.text(), kind) if edit is not None and kind else None
        if name:
            fitted[label] = name
            edit.setText(name)

    def settled(label):
        # Qt's own ending is the last of the type's ("stp" of "*.step;*.stp"): the first one is the type's own
        name = fitted.pop(label, None)
        if name:
            box.findChild(QtWidgets.QLineEdit, "fileNameEdit").setText(name)
    fitted = {}
    # The non-native dialog's selection also changes from the keyboard and
    # selectNameFilter(). Qt does not emit filterSelected for all those paths.
    type_combo = box.findChild(QtWidgets.QComboBox, "fileTypeCombo")
    if type_combo is not None:
        type_combo.currentTextChanged.connect(picked)
        box.filterSelected.connect(settled)
    else:
        box.filterSelected.connect(picked)
    chosen(types[0][0])
    _save_size(box)             # lookaudit-1120 AB1
    if native_save_as():
        # SolidWorks' Save As is the Windows file box with its rows added; the Qt box above keeps the
        # choices and runs Options..., Advanced and the type changes for it
        return _NativeBox(box, types, options, advanced), types
    return box, types


NATIVE_SAVE_AS = "NativeSaveAs"     # param, default on: the Windows Save As box (off: the Qt box)


def native_save_as():
    """Whether Save As shows the Windows file box (Windows only; FW_QT_SAVEAS=1 or the param off: the Qt box)."""
    if os.environ.get("FW_QT_SAVEAS"):
        return False
    try:
        from . import winsavedlg
        return winsavedlg.AVAILABLE and _fw_params().GetBool(NATIVE_SAVE_AS, True)
    except Exception as error:
        _fw_log("saveas.py:native", error)
        return False


def _has_ending(path, extensions):
    return any(path.lower().endswith("." + e.lower()) for e in extensions)


# Types that end in .FCStd too but make another kind of file: they are offered under a name of their own
OTHER_NAME = {"detached": "-detached", "asmpart": "-part"}


class _FileName(object):
    """The name in the File name box: it takes the ending of the Save as type picked, as in SOLIDWORKS. Only an ending
    that a Save as type writes is taken off, so the dots in "bracket.v2" stay."""

    def __init__(self, types, stem):
        every = (*PART_TYPES, PART_TEMPLATE_TYPE, *ASSEMBLY_TYPES, *DRAWING_TYPES, *types)
        self._endings = sorted({e.lower() for t in every for e in t[1]}, key=len, reverse=True)
        self.stem = stem[:-6] if stem.lower().endswith(".fcstd") else stem
        self._own = self.stem
        self._name = self.stem

    def fit(self, typed, kind):
        """typed as kind (a Save as type) needs it, or None to leave it (nothing typed yet, a folder, a search for files)."""
        text = typed.strip()
        if not text or text[-1] in "\\/" or any(c in text for c in '"*?<>|'):
            return None
        low, ending = text.lower(), "." + kind[1][0]
        if low == self.stem.lower():        # Windows can hide the endings: "gear.step" may be the part's whole name
            stem = text
        elif low == self._name.lower():
            stem = text[:len(text) - (len(self._name) - len(self.stem))]
        else:
            stem = next((text[:-len(e) - 1] for e in self._endings if low.endswith("." + e)), text)
            if _has_ending(text, kind[1]):
                ending = text[len(stem):]
        stem = stem.rstrip(". ")
        if not stem or stem[-1] in "\\/:":
            return None
        own, other = self._own.lower(), OTHER_NAME.get(kind[2], "")
        if stem.lower() in [own] + [own + s for s in OTHER_NAME.values()]:
            stem = stem[:len(self._own)] + other
        self.stem, self._name = stem, stem + ending
        return self._name


def _require_other_file(doc, path, writer):
    """ValueError when path is the document's own file: a Detached Drawing written there would take the models out of
    the drawing itself, a part of the assembly would replace the assembly."""
    from . import filecmds
    if writer in OTHER_NAME and doc.FileName and filecmds._pack_key(path) == filecmds._pack_key(doc.FileName):
        raise ValueError("%s is the open file itself. Choose another name." % os.path.basename(path))


class _NativeBox(object):
    """The Windows Save As box in place of the Qt box: the same calls as the QFileDialog that save_as and
    the first-save box use (exec, selectedFiles, selectedNameFilter, setDirectory, selectFile), and every
    other name (description, save_mode, include_refs, affix, show_pdf, part_save_year...) is the Qt box's,
    which takes the rows' values back when Save is pressed. If the Windows box cannot be made, the Qt box shows."""
    DESC, MODE, REFS, AFFIX_MODE, AFFIX, ADVANCED, SHOW_PDF, OPTIONS, OUTPUT_CS, GEOMETRY, OVERRIDE = range(1, 12)

    def __init__(self, box, types, options, advanced):
        self.__dict__.update(_box=box, _types=types, _options=options, _advanced=advanced, _files=[],
                             _filter=None, _folder=None, _file=None, _used_qt=False, _dlg=None, _name=None)

    def __getattr__(self, name):
        return getattr(self.__dict__["_box"], name)

    def __setattr__(self, name, value):
        if name.startswith("_fw_") or name in self.__dict__:
            self.__dict__[name] = value
        else:
            setattr(self._box, name, value)

    def setDirectory(self, folder):
        self._box.setDirectory(folder)
        self.__dict__["_folder"] = folder if isinstance(folder, str) else self._box.directory().absolutePath()

    def selectFile(self, name):
        self._box.selectFile(name)
        self.__dict__["_file"] = name

    def setNameFilters(self, labels):
        self._box.setNameFilters(labels)
        self.__dict__["_types"] = [t for t in self._types if t[0] in labels]

    def selectNameFilter(self, label):
        self._box.selectNameFilter(label)

    def selectedFiles(self):
        return self._box.selectedFiles() if self._used_qt else list(self._files)

    def selectedNameFilter(self):
        return self._filter or self._box.selectedNameFilter()

    def _file_name(self, index):
        """The name the box opens with, with the ending of the type it opens on."""
        stem = os.path.basename(self._file) if self._file is not None else self._box._fw_name.stem
        self.__dict__["_name"] = _FileName(self._types, stem)
        return self._name.fit(self._name.stem, self._types[index]) or stem

    def _fit_name(self, index):
        """The name follows the type picked. Windows keeps the ending it opened with, and then asks to replace the
        model's own file when an export is saved."""
        typed = self._dlg.file_name_text()
        name = self._name.fit(typed, self._types[index])
        if name and name != typed:
            self._dlg.set_file_name(name)

    def _other_file(self, path):
        """Windows is about to ask to replace path. A name without the type's ending is not the file that Save As writes:
        save_as gives it that ending and asks about the right file."""
        index = self._dlg.type_index()
        return 0 <= index < len(self._types) and not _has_ending(path, self._types[index][1])

    def _sync(self):
        """Show the rows the Qt box shows for the type picked (Options... only for a type with options...)."""
        dlg, box = self._dlg, self._box
        if dlg is None:
            return
        linked = not box.include_refs.isHidden()
        dlg.hide(self.REFS, not linked)
        dlg.hide(self.ADVANCED, self._advanced.isHidden())
        refs_on = linked and dlg.checked(self.REFS)
        dlg.hide(self.AFFIX_MODE, not refs_on)
        dlg.hide(self.AFFIX, not refs_on)
        dlg.hide(self.SHOW_PDF, box.show_pdf.isHidden())
        dlg.hide(self.OPTIONS, self._options.isHidden())
        dlg.hide(self.MODE, box.save_plain.isHidden())      # hidden for an export type (SW 2024 read)
        dlg.hide(self.OUTPUT_CS, box.output_cs.isHidden())
        dlg.hide(self.GEOMETRY, box.geometry_rows.isHidden())
        dlg.hide(self.OVERRIDE, box.geometry_rows.isHidden() or box.override.isHidden())

    def _item(self, cid, item):
        """A save mode picked in the Windows box: the Qt box keeps it (a type change then leaves it alone)."""
        box = self._box
        if cid == self.MODE and item in (0, 1, 2):
            button = box.save_mode.button(item)
            if button is not None and not button.isChecked():
                button.setChecked(True)
        elif cid == self.AFFIX_MODE:
            (box.add_suffix if item == 1 else box.add_prefix).setChecked(True)
        elif cid == self.OUTPUT_CS and 0 <= item < box.output_cs.count():
            box.output_cs.setCurrentIndex(item)
        elif cid == self.GEOMETRY and box.geometry.button(item) is not None:
            box.geometry.button(item).setChecked(True)
            self._sync()                    # Override defaults goes with the third

    def _pick_type(self, index):
        """A type picked in the Windows box: the Qt box follows (Options..., templates folder, Show PDF)."""
        box, dlg = self._box, self._dlg
        label = self._types[index][0]
        before = box.directory().absolutePath()
        box.selectNameFilter(label)
        try:
            box.filterSelected.emit(label)      # selectNameFilter does not say so; hooks listen to it
        except Exception as error:
            _fw_log("saveas.py:native type", error)
        after = box.directory().absolutePath()
        if after != before:
            dlg.set_folder(after)       # a template type goes to the templates folder
        dlg.set_default_ext(self._types[index][1][0])
        self._fit_name(index)
        self._sync()

    def _button(self, cid):
        box, dlg = self._box, self._dlg
        if cid == self.OPTIONS:
            before = box.selectedNameFilter()
            self._options.click()
            now = box.selectedNameFilter()
            if now != before:           # STEP's Output as picks that Save as type
                labels = [t[0] for t in self._types]
                if now in labels:
                    dlg.set_type(labels.index(now))
                    dlg.set_default_ext(self._types[labels.index(now)][1][0])
                    self._fit_name(labels.index(now))
            self._sync()
        elif cid == self.ADVANCED:
            gone = []
            mark = lambda: gone.append(True)        # noqa: E731
            box.rejected.connect(mark)
            try:
                self._advanced.click()      # Advanced saves from its own box; the Save As box goes with it
            finally:
                box.rejected.disconnect(mark)
            if gone:
                dlg.close()

    def _check(self, cid, on):
        if cid == self.REFS:
            self._box.include_refs.setChecked(on)
        self._sync()

    def exec(self):
        from . import winsavedlg
        box = self._box
        types = self._types
        labels = [t[0] for t in types]
        current = box.selectedNameFilter()
        index = labels.index(current) if current in labels else 0
        folder = self._folder or box.directory().absolutePath()
        opened = self._file_name(index)
        stem = self._name.stem
        dlg = winsavedlg.SaveDialog(tr("Save As"), [(t[0], t[1]) for t in types], index, folder,
                                    opened, types[index][1][0])
        dlg.add_edit(self.DESC, tr("Description:"), box.description.text())
        dlg.add_radios(self.MODE, [(0, tr("Save as")), (1, tr("Save as copy and continue")),
                                   (2, tr("Save as copy and open"))], max(0, box.save_mode.checkedId()))
        dlg.add_radios(self.GEOMETRY, [(box.geometry.id(b), b.text()) for b in box.geometry.buttons()],
                       max(0, box.geometry.checkedId()), tr("Geometry to save:"))
        dlg.add_check(self.OVERRIDE, box.override.text(), box.override.isChecked())
        dlg.add_check(self.REFS, tr("Include all referenced components"), box.include_refs.isChecked())
        dlg.add_radios(self.AFFIX_MODE, [(0, tr("Add prefix")), (1, tr("Add suffix"))],
                       1 if box.add_suffix.isChecked() else 0)
        dlg.add_edit(self.AFFIX, "", box.affix.text())
        dlg.add_button(self.ADVANCED, tr("Advanced"))
        dlg.add_check(self.SHOW_PDF, tr("Show PDF after saving"), box.show_pdf.isChecked())
        dlg.add_button(self.OPTIONS, tr("Options..."))
        dlg.add_combo(self.OUTPUT_CS, [(i, box.output_cs.itemText(i)) for i in range(box.output_cs.count())],
                      max(0, box.output_cs.currentIndex()), tr("Output Coordinate System:"))
        linked = not box.include_refs.isHidden()
        refs_on = linked and box.include_refs.isChecked()
        for cid, hidden in ((self.REFS, not linked), (self.ADVANCED, self._advanced.isHidden()),
                            (self.AFFIX_MODE, not refs_on), (self.AFFIX, not refs_on),
                            (self.SHOW_PDF, box.show_pdf.isHidden()), (self.OPTIONS, self._options.isHidden()),
                            (self.MODE, box.save_plain.isHidden()), (self.OUTPUT_CS, box.output_cs.isHidden()),
                            (self.GEOMETRY, box.geometry_rows.isHidden()),
                            (self.OVERRIDE, box.geometry_rows.isHidden() or box.override.isHidden())):
            dlg.hide(cid, hidden)
        dlg.on_type = self._pick_type
        dlg.on_button = self._button
        dlg.on_check = self._check
        dlg.on_item = self._item
        dlg.on_overwrite = self._other_file
        self.__dict__["_dlg"] = dlg
        try:
            owner = int(Gui.getMainWindow().winId())
        except Exception:
            owner = 0
        try:
            path = dlg.show(owner)
        except Exception as error:
            # the Windows box could not be made here: the Qt box, as before
            _fw_log("saveas.py:native box", error)
            self.__dict__["_dlg"] = None
            self.__dict__["_used_qt"] = True
            return box.exec()
        finally:
            for error in dlg.errors:
                _fw_log("saveas.py:native box event", error)
        self.__dict__["_dlg"] = None
        if not path:
            return 0
        if dlg.result_index is not None and dlg.result_index < len(labels):
            index = dlg.result_index
        label = labels[index]
        if os.path.basename(path).lower() == opened.lower() and not _has_ending(path, types[index][1]):
            # the box did not take the new name: the ending changes here, and with it the file to ask about
            path = os.path.join(os.path.dirname(path), _FileName(types, stem).fit(stem, types[index]) or opened)
            if os.path.exists(path) and not _replace_ok(path):
                return 0
        box.selectNameFilter(label)
        box.description.setText(dlg.value(self.DESC, box.description.text()) or "")
        mode = dlg.value(self.MODE)
        button = box.save_mode.button(mode if mode in (0, 1, 2) else 0)
        if button is not None:
            button.setChecked(True)
        box.include_refs.setChecked(bool(dlg.value(self.REFS, False)) and not box.include_refs.isHidden())
        (box.add_suffix if dlg.value(self.AFFIX_MODE) == 1 else box.add_prefix).setChecked(True)
        box.affix.setText(dlg.value(self.AFFIX, "") or "")
        box.show_pdf.setChecked(bool(dlg.value(self.SHOW_PDF, False)))
        cs = dlg.value(self.OUTPUT_CS)
        if cs is not None and 0 <= cs < box.output_cs.count():
            box.output_cs.setCurrentIndex(cs)
        geometry = dlg.value(self.GEOMETRY)
        if geometry is not None and box.geometry.button(geometry) is not None:
            box.geometry.button(geometry).setChecked(True)
        box.override.setChecked(bool(dlg.value(self.OVERRIDE, box.override.isChecked())))
        self.__dict__.update(_files=[path], _filter=label)
        return 1

    exec_ = exec


def _is_copy_type(writer):
    """A Save as type that writes a copy in another format: the open model stays bound to its own file. An
    assembly saved as a part is one too (SW 2024 read S7: the window stays the assembly)."""
    return writer != "native" and writer not in TEMPLATE_WRITERS


def _follow_copy_mode(box, writer):
    """SolidWorks (SW 2024 read): another file format hides the save modes and the referenced-components rows
    (an export never becomes the open document) and shows Output Coordinate System instead; the save mode picked
    is kept and comes back with the model's own type."""
    try:
        export = _is_copy_type(writer)
        for w in (box.save_plain, box.save_continue, box.save_open):
            w.setVisible(not export)
        linked = getattr(box, "_fw_linked", False)
        box.include_refs.setVisible(linked and not export)
        advanced = box.findChild(QtWidgets.QPushButton, "FW_SaveAsAdvanced")
        if advanced is not None:
            advanced.setVisible(linked and not export)
        on = linked and not export and box.include_refs.isChecked()
        for w in (box.add_prefix, box.add_suffix, box.affix):
            w.setVisible(on)
        cs = getattr(box, "output_cs", None)
        if cs is not None:
            shown = writer in CS_WRITERS
            cs.setVisible(shown)
            box.output_cs_label.setVisible(shown)
        box.geometry_rows.setVisible(writer == "asmpart")
    except Exception as error:
        _fw_log("saveas.py:copy mode", error)


def _output_cs_combo(box, doc):
    """SolidWorks' Output Coordinate System drop-down for the export types that follow it: -- default -- and the
    document's own coordinate systems (the same setting as System Options > Export)."""
    box.output_cs_label = QtWidgets.QLabel(tr("Output Coordinate System:"), box)
    box.output_cs = QtWidgets.QComboBox(box)
    box.output_cs.setObjectName("FW_SaveAsOutputCS")
    box.output_cs.addItem(CS_DEFAULT, "")
    try:
        for o in coordinate_systems(doc):
            box.output_cs.addItem(o.Label, o.Label)
    except Exception as error:
        _fw_log("saveas.py:output cs", error)
    box.output_cs.setCurrentIndex(max(0, box.output_cs.findData(paths.params().GetString(OUTPUT_CS, ""))))
    box.output_cs.setVisible(False)
    box.output_cs_label.setVisible(False)


def _keep_output_cs(box, writer):
    """The Output Coordinate System picked in Save As, kept as System Options > Export keeps it."""
    cs = getattr(box, "output_cs", None)
    if cs is not None and writer in CS_WRITERS:
        paths.params().SetString(OUTPUT_CS, cs.currentData() or "")


def _open_elsewhere(doc, path):
    """save115: another open document whose file is path (None when there is none)."""
    try:
        # save121 (Reviewer): real paths, so a folder link / junction, a mapped drive or an 8.3 name is caught too
        me = os.path.normcase(os.path.realpath(path))
        there = os.path.exists(path)
        for d in App.listDocuments().values():
            if d is doc or not d.FileName:
                continue
            if os.path.normcase(os.path.realpath(d.FileName)) == me:
                return d
            try:
                if there and os.path.exists(d.FileName) and os.path.samefile(path, d.FileName):
                    return d
            except OSError:
                continue
    except Exception as _fw_err:
        _fw_log("saveas.py:open_elsewhere", _fw_err)
    return None


def _dialog_destination(doc, source, target):
    """Track the actual destination while the user answers further prompts."""
    from . import filecmds, filelock, scratchdoc
    from .asmpackgo import _packed_stamp
    if not scratchdoc.is_open(doc) or doc.FileName != source:
        raise OSError("The source changed. Reopen Save As.")
    if _open_elsewhere(doc, target) is not None:
        raise OSError("The destination is open. Choose another name for %s." % target)
    if filelock.enabled() and filelock.held_by_other(target):
        raise PermissionError("The destination is locked or its lock is unreadable. Choose another name for %s." % target)
    return filecmds._pack_key(target), _packed_stamp(target) if os.path.lexists(target) else None


def _restore_dialog_description(doc, source, pending):
    """A refused primary save must not leave the dialog text in the source."""
    if pending is None:
        return
    before, submitted = pending
    try:
        from . import scratchdoc
        if not scratchdoc.is_open(doc) or doc.FileName != source:
            App.Console.PrintWarning("FreeCAD: The document changed during Save As. Review its description.\n")
            return
        if (doc.Comment or "") == submitted:
            # Another field might have changed during a callback. Do not
            # clear Modified, undo a transaction, or touch a newer comment.
            doc.Comment = before
    except Exception as error:
        _fw_log("saveas.py:restore description", error)
        App.Console.PrintWarning("FreeCAD: Could not restore the document description. Please check it.\n")


def save_as(doc=None, path=None, label=None, mode="save", refs=None, *, _accepted=None, _first_writer=None,
            export=False):
    """Save As: shows the box (or uses path and the type label, for checks) and writes the file.
    mode: "save", "copy" (Save as copy and continue) or "copy_open" (Save as copy and open); refs: (prefix,
    suffix) for Include all referenced components (both given by the box when it is shown).
    Returns the path written, or None."""
    doc = doc or App.ActiveDocument
    if doc is None:
        return None
    from . import pagesave
    pagesave.before_save(doc)       # a page is open: its feature as OK would make it
    interactive = path is None
    old_file = doc.FileName
    open_pdf = False
    part_save_year = None
    if path is None:
        owner = doc.Name
        if _accepted is None:
            box, types = save_dialog(doc)
            if export:
                _preset_export(box, types)
            initial_description = box.description.text()
            if not box.exec():
                return None
            if export:
                _remember_export(box.selectedNameFilter(), types)
        else:
            # The first-save dialog already ran. Preserve the originally
            # displayed description, not the submitted value as a new default.
            box, types = _accepted
            origin = getattr(box, "_fw_first_source", None)
            if origin is None or origin[:2] != (id(doc), old_file):
                return None
            initial_description = origin[2]
        files = box.selectedFiles()
        if App.listDocuments().get(owner) is not doc or doc.FileName != old_file or not files:
            return None
        selected_path = path = files[0]
        label = box.selectedNameFilter()
        mode_id = box.save_mode.checkedId()
        if mode_id not in (0, 1, 2) or not any(t[0] == label for t in types):
            QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "Save As", "Select a file type and save mode.")
            return None
        part_save_year = getattr(box, "part_save_year", None)
        mode = ("save", "copy", "copy_open")[mode_id]
        chosen_entry = next((t for t in types if t[0] == label), None)
        if chosen_entry is not None:
            _keep_output_cs(box, chosen_entry[2])
            if _is_copy_type(chosen_entry[2]) and mode == "save":
                mode = "copy"           # the save modes are hidden for an export: it is a copy
        if box.include_refs.isChecked():
            refs = (box.affix.text() if box.add_prefix.isChecked() else "",
                    box.affix.text() if box.add_suffix.isChecked() else "")
    else:
        types = save_types(doc)
    entry = next((t for t in types if t[0] == label), types[0])
    if not _has_ending(path, entry[1]):
        if path.lower().endswith(".fcstd") and os.path.basename(path[:-6]):
            path = path[:-6]        # the model's own ending, typed or left there: Part.step, not Part.FCStd.step
        path += "." + entry[1][0]
    if entry[2] in ("native", "asmpart", "detached") or entry[2] in TEMPLATE_WRITERS:
        try:
            _require_native_target(path)
            _require_other_file(doc, path, entry[2])
        except ValueError as error:
            if interactive:
                QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "Save As", str(error))
            else:
                App.Console.PrintWarning("FreeCAD: Save As: %s\n" % error)
            return None
    other = _open_elsewhere(doc, path)
    if other is not None:
        # save115: SolidWorks will not save over a file that is open: it wrote over the open document's file
        msg = ("%s is open in FreeCAD (%s). Close it first, or save under a different name."
               % (os.path.basename(path), other.Label))
        App.Console.PrintWarning("FreeCAD: Save As: %s\n" % msg)
        try:
            QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "Save As", msg)
        except Exception as _fw_err:
            _fw_log("saveas.py:open-elsewhere", _fw_err)
        return None
    if entry[2] in ("dwg", "partdwg") and not _have_dwg():
        # fh265: Dwg is listed as SolidWorks lists it; without a converter, what to do first (or Dxf instead)
        if not interactive:
            App.Console.PrintWarning("FreeCAD: Save As: %s not saved: no DWG converter is installed\n" % path)
            return None
        path = no_dwg_converter(path)
        if path is None:
            return None
        entry = next((t for t in types if t[1][0] == "dxf"), entry)
    pending_description = None
    after_save = None
    prepared = None
    incomplete_parent = None
    retry = _reference_retry(doc)
    try:
        ticket = None
        if interactive and (path != selected_path or refs is not None):
            # Qt can only confirm its own selection. A format suffix or a
            # DWG-to-DXF fallback may point at an entirely different file.
            ticket = _dialog_destination(doc, old_file, path)
            if path != selected_path and ticket[1] is not None:
                if not _replace_ok(path):
                    return None
                if _dialog_destination(doc, old_file, path) != ticket:
                    raise OSError("The destination changed. Review the file and try again.")
        copy_row = None
        if mode in ("copy", "copy_open") and (entry[2] == "native" or entry[2] in TEMPLATE_WRITERS):
            # A copy does not use the native Save As writer. Apply the same
            # destination and completeness checks as for copied components.
            copy_row = (doc, old_file, path, False, _reference_ticket(doc, path, False))
        if refs is not None and entry[2] != "asmpart":
            ref_rows = _component_plan(doc, os.path.dirname(os.path.abspath(path)), refs[0], refs[1],
                                       (old_file, path))
            if ref_rows is None:
                return None
            if ticket is not None and _dialog_destination(doc, old_file, path) != ticket:
                raise OSError("The main destination changed while choosing references. Reopen Save As.")
            if doc.FileName != old_file or _open_elsewhere(doc, path) is not None:
                raise OSError("The main destination changed during Save As.")
            if ref_rows and mode == "save" and (entry[2] == "native" or entry[2] in TEMPLATE_WRITERS):
                # saveCopy can mark the parent modified. Serialize components
                # first, but leave the final destinations alone until the main
                # write succeeds. Never clear a later edit to force a reopen.
                if ticket is None:
                    ticket = _dialog_destination(doc, old_file, path)
                prepared = {}
                _stage_references(ref_rows, prepared)
                if _dialog_destination(doc, old_file, path) != ticket:
                    raise OSError("The main destination changed while preparing components.")
        # Reference planning can ask questions, cancel, or reject a target.
        # Do not change the model description while these choices are pending.
        if interactive:
            description = box.description.text()
            if _accepted is not None and _first_writer is None and copy_row is None:
                # Exporting a held model must leave its pending source metadata alone.
                description = initial_description
            if description != initial_description:
                current = doc.Comment or ""
                if current != initial_description and current != description:
                    raise OSError("The document description changed. Review it and reopen Save As.")
                if current != description:
                    # Even an exact native filename with no reference copies
                    # can change while Comment notifies document observers.
                    if ticket is None and (entry[2] == "native" or entry[2] in TEMPLATE_WRITERS):
                        ticket = _dialog_destination(doc, old_file, path)
                    pending_description = (current, description)
                    doc.Comment = description
                    if ticket is not None and _dialog_destination(doc, old_file, path) != ticket:
                        raise OSError("The destination changed while updating the description. Reopen Save As.")
            if SHOW_PDF_AFTER and not box.show_pdf.isHidden():
                open_pdf = box.show_pdf.isChecked()
                _fw_params().SetBool(SHOW_PDF_PARAM, open_pdf)
        if entry[2] == "asmpart":
            # the assembly stays as it is. None: the Save Assembly as Part page writes the part on OK
            from . import asmaspart
            if asmaspart.write(doc, path, box if interactive else None) is None:
                return None
            remember_folder(path)
            return path
        if copy_row is not None:
            if _write_references([copy_row]) is False:
                raise OSError("The copy was not saved.")
        elif _first_writer is not None:
            if mode != "save" or (entry[2] != "native" and entry[2] not in TEMPLATE_WRITERS):
                raise ValueError("Choose an editable file before saving the document.")
            if _first_writer(doc, path) is False:
                raise OSError("The editable file was not saved.")
        elif refs is not None and (entry[2] == "native" or entry[2] in TEMPLATE_WRITERS):
            if write(doc, path, entry[2], with_refs=bool(ref_rows)) is False:
                raise OSError("The file was not saved.")
        elif entry[2] in ("partdxf", "partdwg") and interactive and _part_dxf_panel(doc, path, entry[2] == "partdwg"):
            return path         # dxf90: written by the DXF / DWG Output PropertyManager's Cleanup > Save
        elif entry[1] == ("sldprt",) and part_save_year is not None:
            if write(doc, path, entry[2], part_save_year=part_save_year) is False:
                raise OSError("The file was not saved.")
        else:
            if interactive:
                _ASKED.append(doc)
            try:
                result = write(doc, path, entry[2])
            finally:
                _ASKED.clear()
            if result is False:
                if entry[2] in _COMPONENT_WRITERS:
                    # Cancel can leave an older file or a matching component
                    # in the folder. Neither authorizes the remaining writes.
                    _restore_dialog_description(doc, old_file, pending_description)
                    return None
                raise OSError("The file was not saved.")
            if entry[2] in _COMPONENT_WRITERS and isinstance(result, tuple):
                # Split export never wrote the selected base file. Return
                # and open an actual component, even if an older base exists.
                path = result[0]
                App.Console.PrintMessage("Saved %d component files starting with %s.\n" % (len(result), path))
            # er102: a writer that fails without saying so (PDF into a folder that cannot be made) is caught here
            if entry[2] in WRITERS_CHECKED and not _written(path):
                raise RuntimeError("the file was not written")
        # The primary file already contains the new value. Failure to
        # write another component or reopen a copy cannot undo that save.
        if _accepted is not None and _first_writer is None and copy_row is not None:
            # The new copy keeps the submitted value. The original still needs Save As.
            _restore_dialog_description(doc, old_file, pending_description)
        pending_description = None
        native_written = entry[2] == "native" or entry[2] in TEMPLATE_WRITERS
        if refs is not None:
            after_save = ("FreeCAD could not finish saving or linking the referenced components. "
                          "Some copies may already exist. Check the files and links before retrying.")
            before = retry[2] if retry else old_file
            if mode != "save":
                before = doc.FileName
            if native_written and ref_rows and mode == "save":
                incomplete_parent = (doc, path, before)
            if native_written:
                from . import asmpackgo
                primary_stamp = asmpackgo._packed_stamp(path) if ref_rows else None
            copies = (_write_references(ref_rows, prepared=prepared) if prepared is not None
                      else _write_references(ref_rows))
            if copies:
                if native_written:
                    if asmpackgo._packed_stamp(path) != primary_stamp:
                        raise OSError("The main file changed while copying components. Check the file before reopening.")
                    _relink_copies(copies + [(doc, before, path)])
                    if mode == "save":
                        after_save = "FreeCAD could not reopen the saved model. Check the files and links."
                        doc = _reopen(doc, path)
                        incomplete_parent = None
                else:
                    # Only the FCStd component copies have editable links.
                    _relink_copies(copies)
        if native_written or refs is not None:
            after_save = "FreeCAD could not remember the save location."
        remember_folder(path)
        if entry in ASSEMBLY_TYPES and entry[2] not in ("native", "image"):
            from swfiles import asmpicture
            asmpicture.tell_left_out(doc)
        if open_pdf and entry[2] in PDF_WRITERS:
            show_pdf(path)              # Show PDF after saving
        if mode == "copy_open":
            if native_written:
                after_save = "FreeCAD could not open the saved copy. Try opening the file directly."
                from . import scratchdoc
                opened = App.openDocument(path)
                if not scratchdoc.is_open(opened) or not _bound_to_file(opened, path):
                    raise OSError("The saved copy did not open as a complete model.")
            else:
                _open_export(path)      # sv107: an exported copy opens as SolidWorks opens it (imported)
    except Exception as error:
        if isinstance(error, _PrimaryWriteError):
            _restore_dialog_description(doc, old_file, pending_description)
            QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "Save As", "%s\n\n%s" % (path, error))
            return None
        if incomplete_parent and _protect_reference_parent(*incomplete_parent):
            after_save += (" The open model still uses its original components. "
                           "Use Save As again and review Include all referenced components.")
        if isinstance(error, _ReviewWrite):
            # The saved description is already on disk. Leave the live value alone.
            pending_description = None
            after_save = "Keep the model open and review your edits before closing."
        if isinstance(error, _AssemblyWrittenError):
            pending_description = None
            after_save = ("FreeCAD could not finish connecting the assembly components. "
                          "Keep the original files and check the links before closing or saving again.")
        _restore_dialog_description(doc, old_file, pending_description)
        if isinstance(error, _PartialComponentExport):
            QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "Save As", str(error))
            return None
        if after_save is not None:
            # The operation is incomplete, but the main write already succeeded.
            # Do not invite a second write over a valid output.
            QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "Save As", (
                "The main file was saved to %s.\n\n%s\n\n%s" % (path, after_save, error)))
            return None
        try:
            from swfiles.save import NotWritable
        except Exception as _fw_err:
            NotWritable = None
            _fw_log("saveas.py:not-writable import", _fw_err)
        if NotWritable is not None and isinstance(error, NotWritable):
            # sldprt-050: a part SOLIDWORKS' format can't take here: plain words and what can be done instead
            from swfiles import save_guard
            written = save_guard.show_choices(doc, path, error)
            return path if written == path else None
        # er102: SolidWorks' plain words first (folder, permission, file open elsewhere), the details after
        if str(error) == "nothing to export":
            # open128: an empty new part exported said to check the folder and other programs
            QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "Save As", (
                "%s was not saved: %s has no solid or surface body to export yet."
                % (os.path.basename(path), doc.Label)))
            return None
        if str(error).startswith("Cannot export "):
            # The model needs a repair: the folder and other programs have nothing to do with it.
            QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "Save As", (
                "%s was not saved.\n\n%s" % (os.path.basename(path), error)))
            return None
        QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "Save As", (
            "%s was not saved. Check that the folder can be written to and that the file is not open in another "
            "program.\n\n%s" % (os.path.basename(path), error)))
        return None
    finally:
        if prepared:
            _discard_reference_stages(prepared)
    if (entry[2] == "native" and mode != "copy") or entry[2] in TEMPLATE_WRITERS:
        _add_recent(path)       # startup-1120 N8 (filehandling88: a copy not opened is not a recent document)
    return path


def _open_export(path):
    """sv107: Save as copy and open with an export type (STEP, IGES, STL...) opens the file written, through
    FreeCAD's importer for that type, in a document of its own. A type FreeCAD cannot open says so."""
    ext = os.path.splitext(path)[1].lstrip(".").lower()
    try:
        mods = list(App.getImportType(ext) or [])
    except Exception:
        mods = []
    if not mods:
        QtWidgets.QMessageBox.information(Gui.getMainWindow(), "Save As",
                                          "%s was saved. FreeCAD cannot open this file type." % os.path.basename(path))
        return None
    import importlib
    before = set(App.listDocuments())
    importlib.import_module(mods[0]).open(path)     # the importer's open: a new document named after the file
    new = [App.getDocument(n) for n in App.listDocuments() if n not in before]
    if new and not new[0].FileName:
        try:        # named after the file, as SolidWorks shows an opened STEP (FreeCAD's importer says Unnamed)
            new[0].Label = os.path.splitext(os.path.basename(path))[0]
        except Exception as _fw_err:
            _fw_log("saveas.py:_open_export", _fw_err)
    return new[0] if new else App.ActiveDocument


# er102: writers whose file is looked for after Save As (an assembly's components may each get "<name>-<part>.ext")
WRITERS_CHECKED = ("native", "step203", "step214", "step242", "iges", "partpdf", "pdf", "3mf", "gltf", "stl", "vrml",
                   "mesh", "ply", "partdwg", "dwg")


def _written(path):
    if os.path.isfile(path):
        return True
    stem, ext = os.path.splitext(os.path.basename(path))
    folder = os.path.dirname(path) or "."
    try:
        return any(n.startswith(stem + "-") and n.lower().endswith(ext.lower()) for n in os.listdir(folder))
    except OSError:
        return False


def _add_recent(path):
    """startup-1120 N8: SolidWorks lists a document under Recent Documents as soon as it is saved
    (FreeCAD files only; an export is not a document)."""
    try:
        from . import cleanopen
        cleanopen.recent_add(os.path.abspath(path))
    except Exception as _fw_err:
        _fw_log("saveas.py:_add_recent", _fw_err)


def referenced_documents(doc):
    """The open documents this one links to (an assembly's parts), nearest first, and the ones
    those link to (a part made in context links to the part it was made on), as SolidWorks lists
    every referenced document."""
    out = []
    for obj in doc.Objects:
        try:
            for dep in list(obj.OutList) + [getattr(obj, "LinkedObject", None)]:
                if dep is not None and dep.Document is not doc and dep.Document not in out:
                    out.append(dep.Document)
        except Exception as _fw_err:
            _fw_log("saveas.py:1118", _fw_err)
            continue
    try:
        for dep in doc.getDependentDocuments(True):
            if dep is not doc and dep not in out:
                out.append(dep)
    except Exception:
        pass
    return out


def _relink_copies(written):
    """Use the same error handling as the Advanced table for every copied model."""
    _relink_kept(written, ())


def _reopen(doc, path):
    """Reopen only the original, saved and still unmodified document."""
    from . import scratchdoc
    if not scratchdoc.is_open(doc) or not _bound_to_file(doc, path):
        raise OSError("The original document or file changed during Save As.")
    gui = Gui.getDocument(doc.Name) if App.GuiUp else None
    if gui is not None and gui.Modified:
        raise OSError("The document changed during Save As. Save your edits before reopening.")
    name = doc.Name
    closed = App.closeDocument(name)
    if closed is False or name in App.listDocuments() or _open_elsewhere(None, path) is not None:
        raise OSError("The document is still open or has been replaced. Check the open models.")
    opened = App.openDocument(path)
    if not scratchdoc.is_open(opened) or not _bound_to_file(opened, path):
        raise OSError("Could not reopen the complete model from its new location.")
    return opened


def _replace_ok(target):
    """fh232: SolidWorks asks before a referenced file's copy replaces a file already in the folder."""
    try:
        answer = QtWidgets.QMessageBox.question(
            Gui.getMainWindow(), "Save As",
            "%s already exists in %s.\nDo you want to replace it?" % (os.path.basename(target), os.path.dirname(target)),
            QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No, QtWidgets.QMessageBox.No)
        return answer == QtWidgets.QMessageBox.Yes
    except Exception as _fw_err:
        _fw_log("saveas.py:replace", _fw_err)
        return False


def _reference_target(folder, base):
    if not folder.strip() or not base.strip() or base.endswith((" ", ".")) or any(
            ch in '\\/:*?"<>|' or ord(ch) < 32 for ch in base):
        raise ValueError("Choose a folder and a file name without a path or reserved characters.")
    if not base.lower().endswith(".fcstd"):
        base += ".FCStd"
    _require_native_target(base)
    return os.path.abspath(os.path.join(folder, base))


def _reference_ticket(doc, target, primary):
    from . import filecmds, filelock, scratchdoc
    _require_native_target(target)
    if not scratchdoc.is_open(doc):
        raise RuntimeError("A selected document closed. Reopen Save As.")
    _check_primary_destination(target)
    pending = _unconfirmed(doc)
    if primary and pending and pending.holding:
        raise _PrimaryWriteError("Use the model's Save As command to finish saving its links.")
    # A lightweight part may only contain objects needed to display its assembly.
    # The plan skips unchanged links. Every other row must produce a complete FCStd.
    _require_full_document(doc)
    if filelock.enabled() and filelock.held_by_other(target):
        raise PermissionError("The destination is locked or its lock is unreadable. Choose another name for %s." % target)
    key = filecmds._pack_key(target)
    if primary and key == filecmds._pack_key(doc.FileName):
        if filecmds.is_read_only(doc) or _open_elsewhere(doc, target) is not None:
            raise OSError("Choose another name for the open or read-only document.")
        from .asmpackgo import _packed_stamp
        return key, _packed_stamp(target) if os.path.lexists(target) else None
    return filecmds._pack_ticket(target, set())


def _check_reference_row(row):
    d, old, target, primary, ticket = row
    if _reference_ticket(d, target, primary) != ticket or d.FileName != old:
        raise OSError("A document or target changed during Save As. Reopen the dialog.")


def _reference_plan(choices, reserved=()):
    """Check every destination and ask about replacements before writing any row."""
    from . import filecmds
    seen = {filecmds._pack_key(path) for path in reserved if path}
    rows = []
    for doc, folder, base, primary in choices:
        target = _reference_target(folder, base)
        key = filecmds._pack_key(target)
        if not primary and key == filecmds._pack_key(doc.FileName):
            # Skipping an unchanged component normally bypasses the row
            # checks. An unconfirmed path is not a usable original.
            if _unconfirmed(doc):
                raise _PrimaryWriteError("Use Save As with a fresh name for %s before keeping this link."
                                         % doc.Label)
            continue  # use the original component without rewriting it
        if key in seen:
            raise ValueError("More than one file would use %s. Choose different names." % target)
        seen.add(key)
        rows.append((doc, doc.FileName, target, primary, _reference_ticket(doc, target, primary)))
    for doc, old, target, primary, ticket in rows:
        if ticket[1] is not None and not _replace_ok(target):
            return None
    # The ordinary Include References path writes the main file after this plan.
    # A late lock or replacement during a prompt must stop it before that write.
    for row in rows:
        _check_reference_row(row)
    return rows


def _component_plan(doc, folder, prefix, suffix, reserved=()):
    choices = []
    for ref in referenced_documents(doc):
        base = os.path.splitext(os.path.basename(ref.FileName))[0] if ref.FileName else ref.Label
        choices.append((ref, folder, prefix + base + suffix, False))
    return _reference_plan(choices, reserved)


def _stage_references(rows, staged):
    """Serialize beside the final targets without committing any component."""
    from . import asmpackgo, filecmds
    for row in rows:
        _check_reference_row(row)
        d, old, target, primary, ticket = row
        if primary:
            continue
        tmp = filecmds._pack_pending(target)
        # a copy: neither the open model nor the assembly it is in asks to be saved
        with _NoEdit(), filecmds._without_session_locks(d):
            save_copy(d, tmp, os.path.basename(target))
        asmpackgo.rebase_copy(d, tmp)
        staged[target] = (tmp, asmpackgo._packed_stamp(tmp))
    for row in rows:
        _check_reference_row(row)


def _discard_reference_stages(staged):
    """Leave an unrecognized or changed staging file for inspection."""
    from . import asmpackgo, filecmds
    for tmp, stamp in staged.values():
        try:
            if asmpackgo._packed_stamp(tmp) == stamp:
                filecmds._pack_discard(tmp)
        except OSError as error:
            _fw_log("saveas.py:reference staging", error)
    staged.clear()


def _write_references(rows, *, prepared=None):
    """Commit validated copies and handle a primary selected in the Advanced table last."""
    from . import asmpackgo, filecmds
    staged = {} if prepared is None else prepared
    try:
        if prepared is None:
            _stage_references(rows, staged)
        for row in rows:
            _check_reference_row(row)
            if not row[3]:
                tmp, stamp = staged[row[2]]
                if asmpackgo._packed_stamp(tmp) != stamp:
                    raise OSError("A component copy changed before it could be saved.")
        for row in sorted(rows, key=lambda item: item[3]):
            _check_reference_row(row)
            d, old, target, primary, ticket = row
            if primary:
                os.makedirs(os.path.dirname(target), exist_ok=True)
                _save_model_as(d, target, with_refs=len(rows) > 1)
            else:
                tmp, stamp = staged[target]
                if asmpackgo._packed_stamp(tmp) != stamp:
                    raise OSError("A component copy changed while saving references.")
                filecmds._pack_commit(tmp, target, ticket, set())
                staged.pop(target)
                if os.name != "nt" and ticket[1] is None:
                    # POSIX uses a new hard link to publish an unoccupied target.
                    if os.path.samefile(tmp, target):
                        filecmds._pack_discard(tmp)
        return [(d, old, target) for d, old, target, primary, ticket in rows]
    finally:
        if staged:
            _discard_reference_stages(staged)


def save_referenced(doc, folder, prefix="", suffix=""):
    """Copy referenced components without rewriting an unchanged or open source."""
    rows = _component_plan(doc, folder, prefix, suffix, (doc.FileName,))
    return _write_references(rows) if rows else []


def _save_table(dialog, choices):
    written = []
    incomplete_parent = None
    try:
        retry = _reference_retry(dialog.doc)
        rows = _reference_plan(choices)
        if rows is None:
            return False
        if not rows:
            raise ValueError("Select a document or choose a new component name.")
        copies = _write_references(rows)
        written = [target for d, old, target in copies]
        dialog.written = written
        kept = [d.FileName for d in dialog.docs[1:] if d.FileName and
                not any(d is saved for saved, old, target in copies)]
        main = next((target for d, old, target in copies if d is dialog.doc), None)
        if main and (len(copies) > 1 or kept):
            if retry:
                copies = [(d, retry[2] if d is dialog.doc else old, target)
                          for d, old, target in copies]
            source = next(old for d, old, target in copies if d is dialog.doc)
            incomplete_parent = (dialog.doc, main, source)
        _relink_kept(copies, kept)
        if incomplete_parent:
            dialog.doc = _reopen(dialog.doc, main)
        return True
    except Exception as error:
        detail = str(error)
        if incomplete_parent and _protect_reference_parent(*incomplete_parent):
            detail += "\n\nUse Save As again and review the component locations."
        if written:
            detail = ("The files were saved, but FreeCAD could not finish updating or opening them. "
                      "Check the files and links before retrying.\n\n%s\n\n%s" % ("\n".join(written[:6]), detail))
        QtWidgets.QMessageBox.warning(dialog, "Save As with References", detail)
        return False


class AdvancedSaveDialog(QtWidgets.QDialog):
    """SolidWorks' Save As > Advanced (Save As with References): the document and every referenced
    document in a table, each with a tick and its new name and folder; Save writes the ticked ones."""

    def __init__(self, doc, parent=None):
        super().__init__(parent or Gui.getMainWindow())
        self.doc = doc
        self.setObjectName("FW_SaveAsAdvanced")
        self.setWindowTitle("Save As with References")
        self.resize(640, 360)
        lay = QtWidgets.QVBoxLayout(self)
        self.table = QtWidgets.QTableWidget(0, 3, self)
        self.table.setObjectName("FW_SaveAsRefTable")
        self.table.setHorizontalHeaderLabels(["Save", "Name", "Folder"])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.docs = [doc] + referenced_documents(doc)
        for d in self.docs:
            r = self.table.rowCount()
            self.table.insertRow(r)
            tick = QtWidgets.QTableWidgetItem()
            tick.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            tick.setCheckState(Qt.Checked)
            self.table.setItem(r, 0, tick)
            base = os.path.splitext(os.path.basename(d.FileName))[0] if d.FileName else d.Label
            self.table.setItem(r, 1, QtWidgets.QTableWidgetItem(base))
            self.table.setItem(r, 2, QtWidgets.QTableWidgetItem(os.path.dirname(d.FileName) if d.FileName else os.path.expanduser("~")))
        lay.addWidget(self.table, 1)
        row = QtWidgets.QHBoxLayout()
        folder = QtWidgets.QPushButton("Browse folder...", self)
        folder.setObjectName("FW_SaveAsRefFolder")
        folder.clicked.connect(self._folder)
        row.addWidget(folder)
        row.addStretch(1)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Save | QtWidgets.QDialogButtonBox.Cancel, self)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        row.addWidget(buttons)
        lay.addLayout(row)
        self.written = []

    def _folder(self):
        path = QtWidgets.QFileDialog.getExistingDirectory(self, "Folder for the files", self.table.item(0, 2).text())
        if path:
            for r in range(self.table.rowCount()):
                self.table.item(r, 2).setText(path)

    def accept(self):
        choices = [(d, self.table.item(r, 2).text(), self.table.item(r, 1).text(), d is self.doc)
                   for r, d in enumerate(self.docs) if self.table.item(r, 0).checkState() == Qt.Checked]
        if not _save_table(self, choices):
            return False
        super().accept()
        return True


REFS_TABLE_PARAM = "SaveAsRefsTable"     # SolidWorks' full Save As with References table (off by default)


def refs_table_on():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(REFS_TABLE_PARAM, False)


def advanced_dialog(doc, parent=None):
    """Save As > Advanced: SolidWorks' full table (Mod/FreeWorks SaveAsRefsTable), else the short one."""
    return (RefsSaveDialog if refs_table_on() else AdvancedSaveDialog)(doc, parent)


class RefsSaveDialog(QtWidgets.QDialog):
    """SolidWorks' Save As with References in full: each document (the one saved first, then every
    referenced one) with its Name and In Folder, and the Save As Name and Save As Folder it gets;
    Add prefix / Add suffix, Select / Replace... and Browse... (the picked rows, else all) change
    them. A row left at its own name and folder is not copied: the saved files keep using it, as in
    SolidWorks. Two rows going to the same file stop the save."""

    NAME, FOLDER, NEW_NAME, NEW_FOLDER, KIND = range(5)

    def __init__(self, doc, parent=None):
        super().__init__(parent or Gui.getMainWindow())
        self.doc = doc
        self.setObjectName("FW_SaveAsRefs")
        self.setWindowTitle("Save As with References")
        self.resize(860, 420)
        self.docs = [doc] + referenced_documents(doc)
        self.edited = set()         # rows whose Save As Name was typed (the prefix and suffix leave them)
        self.written = []
        lay = QtWidgets.QVBoxLayout(self)
        self.table = QtWidgets.QTableWidget(0, 5, self)
        self.table.setObjectName("FW_SaveAsRefsTable")
        self.table.setHorizontalHeaderLabels(["Name", "In Folder", "Save As Name", "Save As Folder", "Type"])
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self._filling = True
        for d in self.docs:
            r = self.table.rowCount()
            self.table.insertRow(r)
            base, folder = self.original(d)
            name = QtWidgets.QTableWidgetItem(base)
            name.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            name.setCheckState(Qt.Checked)
            self.table.setItem(r, self.NAME, name)
            for col, text, editable in ((self.FOLDER, folder, False), (self.NEW_NAME, base, True),
                                        (self.NEW_FOLDER, folder, True), (self.KIND, _kind_of(d), False)):
                it = QtWidgets.QTableWidgetItem(text)
                if not editable:
                    it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                self.table.setItem(r, col, it)
        self._filling = False
        self.table.itemChanged.connect(self._changed)
        self.table.resizeColumnsToContents()
        lay.addWidget(self.table, 1)

        row = QtWidgets.QHBoxLayout()
        self.prefix_on, self.prefix = QtWidgets.QCheckBox("Add prefix:", self), QtWidgets.QLineEdit(self)
        self.suffix_on, self.suffix = QtWidgets.QCheckBox("Add suffix:", self), QtWidgets.QLineEdit(self)
        for box, edit, key in ((self.prefix_on, self.prefix, "Prefix"), (self.suffix_on, self.suffix, "Suffix")):
            box.setObjectName("FW_SaveAsRefs" + key + "On")
            edit.setObjectName("FW_SaveAsRefs" + key)
            edit.setMaximumWidth(120)
            box.toggled.connect(self._affix)
            edit.textChanged.connect(self._affix)
            row.addWidget(box)
            row.addWidget(edit)
        replace = QtWidgets.QPushButton("Select / Replace...", self)
        replace.setObjectName("FW_SaveAsRefsReplace")
        replace.clicked.connect(self._ask_replace)
        row.addWidget(replace)
        browse = QtWidgets.QPushButton("Browse...", self)
        browse.setObjectName("FW_SaveAsRefsBrowse")
        browse.setToolTip("Save As Folder of the selected rows (all rows when none is selected)")
        browse.clicked.connect(self._ask_folder)
        row.addWidget(browse)
        row.addStretch(1)
        lay.addLayout(row)
        bottom = QtWidgets.QHBoxLayout()
        self.summary = QtWidgets.QLabel(self)
        self.summary.setObjectName("FW_SaveAsRefsSummary")
        bottom.addWidget(self.summary, 1)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Save | QtWidgets.QDialogButtonBox.Cancel, self)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        bottom.addWidget(buttons)
        lay.addLayout(bottom)
        self._count()

    # ------------------------------------------------------------ the rows
    @staticmethod
    def original(d):
        if d.FileName:
            return os.path.splitext(os.path.basename(d.FileName))[0], os.path.dirname(d.FileName)
        return d.Label, os.path.expanduser("~")

    def target(self, r):
        return os.path.join(self.table.item(r, self.NEW_FOLDER).text(),
                            self.table.item(r, self.NEW_NAME).text() + ".FCStd")

    def ticked(self, r):
        return self.table.item(r, self.NAME).checkState() == Qt.Checked

    def unchanged(self, r):
        d = self.docs[r]
        return bool(d.FileName) and os.path.normcase(os.path.normpath(d.FileName)) == \
            os.path.normcase(os.path.normpath(self.target(r)))

    def _rows(self):
        picked = sorted({i.row() for i in self.table.selectedItems()})
        return picked or list(range(self.table.rowCount()))

    def _set(self, r, col, text):
        self._filling = True
        try:
            self.table.item(r, col).setText(text)
        finally:
            self._filling = False

    def _changed(self, item):
        if self._filling:
            return
        if item.column() == self.NEW_NAME:
            self.edited.add(item.row())
        self._count()

    def _affix(self, *args):
        """Add prefix / Add suffix: on every Save As Name not typed by hand."""
        pre = self.prefix.text() if self.prefix_on.isChecked() else ""
        suf = self.suffix.text() if self.suffix_on.isChecked() else ""
        for r, d in enumerate(self.docs):
            if r not in self.edited:
                self._set(r, self.NEW_NAME, pre + self.original(d)[0] + suf)
        self._count()

    def replace(self, find, new):
        """Select / Replace: find in the Save As Names of the ticked rows; returns the rows changed."""
        out = []
        if not find:
            return out
        for r in range(self.table.rowCount()):
            text = self.table.item(r, self.NEW_NAME).text()
            if self.ticked(r) and find in text:
                self._set(r, self.NEW_NAME, text.replace(find, new))
                self.edited.add(r)
                out.append(r)
        self._count()
        return out

    def _ask_replace(self):
        find, ok = QtWidgets.QInputDialog.getText(self, "Select / Replace", "Find in Save As Name:")
        if not ok or not find:
            return
        new, ok = QtWidgets.QInputDialog.getText(self, "Select / Replace", "Replace with:")
        if ok:
            self.replace(find, new)

    def set_folder(self, path, rows=None):
        for r in (self._rows() if rows is None else rows):
            self._set(r, self.NEW_FOLDER, path)
        self._count()

    def _ask_folder(self):
        r = self._rows()[0]
        path = QtWidgets.QFileDialog.getExistingDirectory(self, "Save As Folder", self.table.item(r, self.NEW_FOLDER).text())
        if path:
            self.set_folder(path)

    def clashes(self):
        """Save As files two ticked rows would both write."""
        seen, out = {}, []
        for r in range(self.table.rowCount()):
            if not self.ticked(r):
                continue
            key = os.path.normcase(os.path.normpath(self.target(r)))
            if key in seen:
                out.append(self.target(r))
            seen[key] = r
        return out

    def _count(self):
        n = sum(1 for r in range(self.table.rowCount()) if self.ticked(r) and (r == 0 or not self.unchanged(r)))
        try:
            self.summary.setText("%d file%s will be saved." % (n, "" if n == 1 else "s"))
        except Exception as _fw_err:
            _fw_log("saveas.py:refs_count", _fw_err)

    # ------------------------------------------------------------ Save
    def accept(self):
        choices = [(d, self.table.item(r, self.NEW_FOLDER).text(),
                    self.table.item(r, self.NEW_NAME).text(), d is self.doc)
                   for r, d in enumerate(self.docs) if self.ticked(r)]
        if not _save_table(self, choices):
            return False
        super().accept()
        return True


def _relink_kept(copies, kept):
    """Update FCStd links. Stop on the first failure so a stale copy is never reopened automatically."""
    from . import asmpackgo, filelock, scratchdoc
    mapping = {os.path.normpath(old): os.path.normpath(new) for _d, old, new in copies if old}
    for path in kept:
        mapping.setdefault(os.path.normpath(path), os.path.normpath(path))
    if not mapping:
        return
    stamps = {new: asmpackgo._packed_stamp(new) for _d, _old, new in copies}
    for owner, old, new in copies:
        if (not scratchdoc.is_open(owner)
                or (owner.FileName != old and not _bound_to_file(owner, new))
                or _open_elsewhere(owner, new) is not None
                or (filelock.enabled() and filelock.held_by_other(new))
                or asmpackgo._packed_stamp(new) != stamps[new]):
            raise OSError("A source or destination changed while updating links in %s." % new)
        # Both folders can contain a referenced part with the same name.
        links = dict(mapping)
        links["__src_dir__"] = os.path.dirname(old or new)
        try:
            asmpackgo.relink(new, links, owner=owner)
        except Exception as error:
            raise OSError("Could not update links in %s. %s" % (new, error)) from error


def _kind_of(d):
    if any(o.TypeId == "Assembly::AssemblyObject" for o in d.Objects):
        return "Assembly"
    if any(o.TypeId.startswith("TechDraw::DrawPage") for o in d.Objects):
        return "Drawing"
    return "Part"


def _screen_scale():
    try:
        from PySide import QtGui
        return max([1.0] + [float(s.devicePixelRatio()) for s in QtGui.QGuiApplication.screens()])
    except Exception:
        return 1.0


def _quick_icon(kind):
    """Quick Filter pictures: the part, assembly and drawing pictures of the New box; Top-level assemblies is
    the assembly picture with a small blue arrow up drawn on its corner (our own art)."""
    from PySide import QtGui
    try:
        from . import newdoc
        spec = {"part": "Part", "assembly": "Assembly", "drawing": "Drawing", "top": "Assembly"}[kind]
        k = next(x for x in newdoc.KINDS if x[0] == spec)
        icon = newdoc._icon(k[2], k[3])
    except Exception:
        icon = QtGui.QIcon()
    if kind != "top" or icon.isNull():
        return icon
    scale = _screen_scale()
    pix = icon.pixmap(QtCore.QSize(20, 20))
    out = QtGui.QPixmap(int(round(20 * scale)), int(round(20 * scale)))
    out.setDevicePixelRatio(scale)
    out.fill(Qt.transparent)
    p = QtGui.QPainter(out)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    p.drawPixmap(QtCore.QRectF(0, 0, 20, 20), pix, QtCore.QRectF(pix.rect()))
    p.setPen(QtGui.QPen(QtGui.QColor(255, 255, 255), 1))
    p.setBrush(QtGui.QColor(40, 110, 220))
    p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(14.5, 9), QtCore.QPointF(20, 14.5), QtCore.QPointF(17, 14.5),
                                   QtCore.QPointF(17, 20), QtCore.QPointF(12, 20), QtCore.QPointF(12, 14.5),
                                   QtCore.QPointF(9, 14.5)]))
    p.end()
    return QtGui.QIcon(out)


class _KeepEnabled(QtCore.QObject):
    """filedlg2-1119: puts a button Qt greys back to live (Open in the Open box)."""

    def eventFilter(self, obj, event):
        try:
            if event.type() == QtCore.QEvent.EnabledChange and not obj.isEnabled():
                QtCore.QTimer.singleShot(0, lambda o=obj: o.setEnabled(True) if alive_widget(o) else None)
        except Exception as _fw_err:
            _fw_log("saveas.py:keep_open", _fw_err)
        return False


class _SplitArrow(QtCore.QObject):
    """startdlg-1120 Y2: keeps the Open button's arrow at its right end, behind a thin divider."""

    def __init__(self, arrow):
        super().__init__(arrow)
        self.arrow = arrow

    def place(self, button):
        try:
            h = button.height()
            self.arrow.setFixedSize(18, max(10, h - 4))
            self.arrow.move(button.width() - 20, 2)
            self.arrow.raise_()
            self.arrow.show()
        except Exception as _fw_err:
            _fw_log("saveas.py:split_arrow", _fw_err)

    def eventFilter(self, obj, event):
        if event.type() in (QtCore.QEvent.Resize, QtCore.QEvent.Show):
            self.place(obj)
        return False


def alive_widget(w):
    try:
        w.objectName()
        return True
    except RuntimeError:
        return False


def _version_copy(backup):
    """A previous version (FreeCAD's backup of a document) as a file FreeCAD can open: a copy named for its date."""
    import shutil
    import tempfile
    folder, name = os.path.split(backup)
    stem = name.split(".")[0]
    when = time.strftime("%Y-%m-%d %H%M", time.localtime(os.path.getmtime(backup)))
    target = os.path.join(tempfile.mkdtemp(prefix="fw_versions_"), "%s (%s).FCStd" % (stem, when))
    shutil.copyfile(backup, target)
    return target


class PreviousVersionsDialog(QtWidgets.QDialog):
    """SolidWorks' Show previous versions: the earlier saves of the picked file, newest first; Open opens the
    one picked (read-only)."""

    def __init__(self, path, parent=None):
        super().__init__(parent or Gui.getMainWindow())
        self.setObjectName("FW_PreviousVersions")
        self.setWindowTitle("Previous Versions")
        self.chosen = None
        self.versions = []
        try:
            from . import optionsextras2
            self.versions = sorted(optionsextras2.backups_of(path), key=os.path.getmtime, reverse=True) if path else []
        except Exception as _fw_err:
            _fw_log("saveas.py:versions", _fw_err)
        if not self.versions:
            QtWidgets.QMessageBox.information(parent, "Previous Versions", "%s has no previous versions."
                                              % (os.path.basename(path) if path else "The picked file"))
            return
        self.resize(420, 300)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(QtWidgets.QLabel("Previous versions of %s:" % os.path.basename(path)))
        self.list = QtWidgets.QListWidget(self)
        self.list.setObjectName("FW_PreviousVersionsList")
        for v in self.versions:
            item = QtWidgets.QListWidgetItem("%s    %s" % (time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(v))),
                                                           os.path.basename(v)))
            item.setData(Qt.UserRole, v)
            self.list.addItem(item)
        self.list.setCurrentRow(0)
        self.list.itemDoubleClicked.connect(lambda *_: self.accept())
        lay.addWidget(self.list, 1)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Open | QtWidgets.QDialogButtonBox.Cancel, self)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)

    def accept(self):
        item = self.list.currentItem()
        self.chosen = item.data(Qt.UserRole) if item is not None else None
        super().accept()


def open_dialog():
    box = QtWidgets.QFileDialog(Gui.getMainWindow(), "Open")
    box.setObjectName("FW_Open")
    box.setOption(QtWidgets.QFileDialog.DontUseNativeDialog, True)
    box.setDirectory(last_folder())
    _file_types(box)
    box.setFileMode(QtWidgets.QFileDialog.ExistingFiles)
    box.setLabelText(QtWidgets.QFileDialog.FileType, "File type:")
    types = open_types()
    every = sorted({e for _l, exts in types for e in exts})
    # fh196: SolidWorks lists All Files last, and its Open starts on its own files (SOLIDWORKS Files), here FreeCAD
    # Files; the type picked last is kept after that (open124)
    # short type names, as Save As shows them (3MF, DXF, DWG...)
    filters = [type_label(t[0]) for t in types] + [
        "All readable files (%s)" % " ".join("*." + e for e in every), "All Files (*.*)"]
    box.setNameFilters(filters)
    box.selectNameFilter(next((f for f in filters if f.startswith("FreeCAD Files")), filters[0]))
    # open124: SolidWorks keeps the file type picked last (the folder is kept already)
    try:
        last = paths.params().GetString(OPEN_FILTER, "")
        if last not in filters:
            last = type_label(last)         # kept before the short names: "Dxf (*.dxf)" -> "DXF (*.dxf)"
        if last in filters:
            box.selectNameFilter(last)
        box.filterSelected.connect(lambda f: paths.params().SetString(OPEN_FILTER, f))
    except Exception as _fw_err:
        _fw_log("saveas.py:open-filter", _fw_err)
    mode = QtWidgets.QComboBox(box)
    mode.setObjectName("FW_OpenMode")
    mode.addItems(MODES[""])        # SolidWorks' Mode: the picked file's kind fills it (_open_file_picked)
    mode.setToolTip("Mode")
    # SolidWorks' Open boxes under Mode: Use Speedpak (an assembly) and Do not load hidden components
    box.speedpak = QtWidgets.QCheckBox("Use Speedpak", box)
    box.speedpak.setObjectName("FW_OpenSpeedpak")
    box.speedpak.setToolTip("Sub-assemblies as graphics only: their parts cannot be picked or edited")
    box.skip_hidden = QtWidgets.QCheckBox("Do not load hidden components", box)
    box.skip_hidden.setObjectName("FW_OpenSkipHidden")
    box.skip_hidden.setToolTip("Components hidden when the assembly was saved stay unloaded (suppressed)")
    # SolidWorks' preview pane: the file's saved model (drag turns it), else its thumbnail
    box.preview = OpenPreview(box)
    box.preview.setObjectName("FW_OpenPreview")
    box.preview.setFixedSize(160, 160)
    box.preview.setAlignment(Qt.AlignCenter)
    box.preview.setFrameShape(QtWidgets.QFrame.StyledPanel)
    # SolidWorks' other Open rows: Configurations, Display States, References..., and the Quick Filter
    box.configurations = QtWidgets.QComboBox(box)
    box.configurations.setObjectName("FW_OpenConfigurations")
    box.configurations.addItem("Default")
    box.display_states = QtWidgets.QComboBox(box)
    box.display_states.setObjectName("FW_OpenDisplayStates")
    box.display_states.addItem("<Default>_Display State 1")
    refs = QtWidgets.QPushButton("References...", box)
    refs.setObjectName("FW_OpenReferences")
    refs.clicked.connect(lambda: ReferencesDialog(_selected_fcstd(box), box).exec())
    filters = QtWidgets.QWidget(box)
    fl = QtWidgets.QHBoxLayout(filters)
    fl.setContentsMargins(0, 0, 0, 0)
    fl.addWidget(QtWidgets.QLabel("Quick Filter:", filters))
    box.quick = {}
    for kind, text in (("part", "Parts"), ("assembly", "Assemblies"), ("drawing", "Drawings"), ("top", "Top-level assemblies")):
        b = QtWidgets.QToolButton(filters)
        b.setObjectName("FW_OpenFilter_" + kind)
        b.setText(text)
        b.setCheckable(True)
        b.setAutoRaise(True)
        # SolidWorks' Quick Filter: picture buttons, the name in the tooltip
        b.setIcon(_quick_icon(kind))
        b.setIconSize(QtCore.QSize(20, 20))
        b.setToolButtonStyle(Qt.ToolButtonIconOnly)
        b.setToolTip("Filter " + text)
        b.toggled.connect(lambda on, k=kind: _quick_filter(box))
        fl.addWidget(b)
        box.quick[kind] = b
    fl.addStretch(1)
    box.proxy = _QuickFilterProxy(box)
    box.setProxyModel(box.proxy)
    lay = box.layout()
    box.configurations.currentTextChanged.connect(lambda _t: _fill_display_states(box))
    box._fw_row_labels = (QtWidgets.QLabel("Configuration:", box), QtWidgets.QLabel("Display State:", box))
    if isinstance(lay, QtWidgets.QGridLayout):
        row = lay.rowCount()
        lay.addWidget(QtWidgets.QLabel("Mode:", box), row, 0)
        lay.addWidget(mode, row, 1)
        lay.addWidget(box._fw_row_labels[0], row + 1, 0)
        lay.addWidget(box.configurations, row + 1, 1)
        lay.addWidget(box._fw_row_labels[1], row + 2, 0)
        lay.addWidget(box.display_states, row + 2, 1)
        lay.addWidget(refs, row + 1, 2)
        lay.addWidget(box.speedpak, row, 2)
        lay.addWidget(box.skip_hidden, row + 2, 2)
        lay.addWidget(filters, row + 3, 0, 1, lay.columnCount())
        lay.addWidget(box.preview, 1, lay.columnCount(), 1, 1, Qt.AlignTop)
    box.currentChanged.connect(lambda path: _open_file_picked(box, path))
    # opendlg92: SolidWorks' Options... button beside the file type, for a file type with import options: it opens
    # System Options > Import at that type's File Format (shown only for those types, never greyed)
    box.import_options = QtWidgets.QPushButton("Options...", box)
    box.import_options.setObjectName("FW_OpenImportOptions")
    box.import_options.setToolTip("Import options for this file type")
    box.import_options.clicked.connect(lambda: open_import_options(import_format_for(box), box))
    if isinstance(lay, QtWidgets.QGridLayout):
        for i in range(lay.count()):
            w = lay.itemAt(i).widget()
            if isinstance(w, QtWidgets.QComboBox) and w.objectName() == "fileTypeCombo":
                r, c, rs, cs = lay.getItemPosition(i)
                lay.removeWidget(w)
                row = QtWidgets.QWidget(box)
                row.setObjectName("FW_OpenFileTypeRow")
                rl = QtWidgets.QHBoxLayout(row)
                rl.setContentsMargins(0, 0, 0, 0)
                rl.addWidget(w, 1)
                rl.addWidget(box.import_options)
                lay.addWidget(row, r, c, rs, cs)
                break
    box.filterSelected.connect(lambda _f: _follow_import_options(box))
    box.currentChanged.connect(lambda p: (setattr(box, "_fw_picked", p), _follow_import_options(box)))
    box.mode = mode
    box.speedpak.setVisible(False)                 # until an assembly is picked
    box.skip_hidden.setVisible(False)
    for w in (box.configurations, box.display_states, refs) + box._fw_row_labels:
        w.setVisible(False)                        # open110: until a part or assembly is picked
    # SolidWorks' Open button arrow: Open / Open Read-only / Show previous versions
    box.read_only = False
    buttons = box.findChild(QtWidgets.QDialogButtonBox)
    if buttons is not None:
        # startdlg-1120 Y2: one split button as SolidWorks: the arrow sits inside Open at its right end (the
        # button box stands vertical here, so a button of its own landed above Open)
        ok_button = buttons.button(QtWidgets.QDialogButtonBox.Open)
        arrow = QtWidgets.QToolButton(ok_button if ok_button is not None else box)
        arrow.setText("\u25be")
        arrow.setObjectName("FW_OpenArrow")
        arrow.setToolTip("Open choices")
        arrow.setAutoRaise(True)
        arrow.setCursor(Qt.ArrowCursor)
        menu = QtWidgets.QMenu(arrow)

        def go(read_only):
            box.read_only = read_only
            box.accept()
        menu.addAction("Open", lambda: go(False))
        menu.addAction("Open Read-only", lambda: go(True)).setObjectName("FW_OpenReadOnly")

        def previous_versions():
            # extapps90: SolidWorks' Show previous versions: the document's earlier saves (FreeCAD's backups)
            files = box.selectedFiles()
            path = files[0] if files else ""
            dlg = PreviousVersionsDialog(path, box)
            if dlg.versions and dlg.exec() and dlg.chosen:
                box.previous_version = dlg.chosen
                box.read_only = True
                box.accept()
        menu.addAction("Show previous versions", previous_versions).setObjectName("FW_OpenPreviousVersions")
        if ok_button is not None:
            arrow.clicked.connect(lambda: menu.exec(ok_button.mapToGlobal(QtCore.QPoint(0, ok_button.height()))))
            if not ok_button.objectName():
                ok_button.setObjectName("FW_OpenButton")
            ok_button.setStyleSheet("QPushButton#%s { padding-right: 20px; }" % ok_button.objectName())
            box._fw_split = _SplitArrow(arrow)
            ok_button.installEventFilter(box._fw_split)
            box._fw_split.place(ok_button)
        else:
            arrow.setMenu(menu)
            buttons.addButton(arrow, QtWidgets.QDialogButtonBox.ActionRole)
        box.open_menu = menu
        # filedlg2-1119: the Open button stays live, as in Windows' Open box (Qt greys it until a name is in the
        # File name box; a click with no name does nothing)
        ok = buttons.button(QtWidgets.QDialogButtonBox.Open)
        if ok is not None:
            box._fw_keep_open = _KeepEnabled(ok)
            ok.installEventFilter(box._fw_keep_open)
            ok.setEnabled(True)
    box.accepted.connect(lambda: _remember_choices(box))
    _follow_import_options(box)
    _open_size(box)             # startup-1120 N6
    if native_open():
        # SolidWorks' Open is the Windows file box with its rows added; the Qt box above keeps the choices
        return _NativeOpenBox(box, box.nameFilters(), refs)
    return box


NATIVE_OPEN = "NativeOpen"      # param, default on: the Windows Open box (off: the Qt box)


def native_open():
    """Whether Open shows the Windows file box (Windows only; FW_QT_OPEN=1 or the param off: the Qt box)."""
    if os.environ.get("FW_QT_OPEN"):
        return False
    try:
        from . import winsavedlg
        return winsavedlg.AVAILABLE and _fw_params().GetBool(NATIVE_OPEN, True)
    except Exception as error:
        _fw_log("saveas.py:native open", error)
        return False


class _NoPreview(object):
    """The hidden Qt box's preview while the Windows box is up: Windows shows its own preview pane, so the
    saved model is not drawn for each file clicked."""
    def show_model(self, _path):
        return True

    def __getattr__(self, _name):
        return lambda *_a, **_k: None


class _NativeOpenBox(object):
    """The Windows Open box in place of the Qt box, as _NativeBox is for Save As: exec, selectedFiles,
    setDirectory and selectFile are its own; every other name (mode, configurations, display_states, speedpak,
    skip_hidden, read_only, previous_version...) is the hidden Qt box's, which takes the rows' values when
    Open is pressed. The file clicked runs the Qt box's own picking (Mode list, configurations, display states,
    References..., Options...), and the rows follow it. Quick Filter has no place in the Windows box (Windows
    no longer filters its list for a program), so it is left out there; the Qt box keeps it (NativeOpen off)."""
    MODE, CONFIG, STATE, REFS, SPEEDPAK, SKIP, OPTIONS, OPEN_AS = range(21, 29)
    OPEN, OPEN_READ_ONLY, PREVIOUS = 0, 1, 2

    def __init__(self, box, filters, refs):
        d = self.__dict__
        d.update(_n_box=box, _n_filters=list(filters), _n_refs=refs, _n_files=[], _n_folder=None, _n_file=None,
                 _n_used_qt=False, _n_dlg=None, _n_lists={}, _n_choice={})

    def __getattr__(self, name):
        return getattr(self.__dict__["_n_box"], name)

    def __setattr__(self, name, value):
        if name in self.__dict__:
            self.__dict__[name] = value
        else:
            setattr(self._n_box, name, value)

    def setDirectory(self, folder):
        self._n_box.setDirectory(folder)
        self.__dict__["_n_folder"] = folder if isinstance(folder, str) else self._n_box.directory().absolutePath()

    def selectFile(self, name):
        self._n_box.selectFile(name)
        self.__dict__["_n_file"] = name

    def selectedFiles(self):
        return self._n_box.selectedFiles() if self._n_used_qt else list(self._n_files)

    # ------------------------------------------------------------ rows <- the hidden Qt box
    @staticmethod
    def _combo_items(combo):
        return [combo.itemText(i) for i in range(combo.count())]

    def _fill(self, cid, combo):
        """A Windows combo box shows the Qt combo's items and current item."""
        items = self._combo_items(combo)
        self._n_lists[cid] = items
        if self._n_dlg is not None:
            self._n_dlg.set_items(cid, list(enumerate(items)), max(0, combo.currentIndex()))

    def _sync(self):
        box, dlg = self._n_box, self._n_dlg
        if dlg is None:
            return
        self._fill(self.MODE, box.mode)
        self._fill(self.CONFIG, box.configurations)
        self._fill(self.STATE, box.display_states)
        dlg.hide(self.CONFIG, box.configurations.isHidden())
        dlg.hide(self.STATE, box.display_states.isHidden())
        dlg.hide(self.REFS, self._n_refs.isHidden())
        dlg.hide(self.SPEEDPAK, box.speedpak.isHidden())
        dlg.hide(self.SKIP, box.skip_hidden.isHidden())
        dlg.hide(self.OPTIONS, box.import_options.isHidden())

    def _picked(self, path):
        """A file clicked in the Windows list: the Qt box's own picking, then the rows follow it."""
        box = self._n_box
        self._n_choice.clear()
        box._fw_picked = path or ""
        _open_file_picked(box, path or "")
        _follow_import_options(box)
        self._sync()

    def _qt_files(self):
        # The Qt box's helpers (References..., Show previous versions, import options) read its selection
        path = self._n_box._fw_picked if os.path.isfile(getattr(self._n_box, "_fw_picked", "") or "") else ""
        return [path] if path else []

    def _type(self, index):
        box = self._n_box
        if 0 <= index < len(self._n_filters):
            label = self._n_filters[index]
            box.selectNameFilter(label)
            try:
                box.filterSelected.emit(label)      # remembers it (open124) and follows import options
            except Exception as error:
                _fw_log("saveas.py:native open type", error)
        self._sync()

    def _item(self, cid, item):
        box = self._n_box
        combo = {self.MODE: box.mode, self.CONFIG: box.configurations, self.STATE: box.display_states}.get(cid)
        if combo is not None and 0 <= item < combo.count():
            combo.setCurrentIndex(item)
            if cid == self.CONFIG:
                self._n_choice.pop(self.STATE, None)
                self._fill(self.STATE, box.display_states)      # the states of that configuration
            if cid != self.MODE:
                self._n_choice[cid] = combo.currentText()

    def _check(self, cid, on):
        box = self._n_box
        {self.SPEEDPAK: box.speedpak, self.SKIP: box.skip_hidden}.get(cid, QtWidgets.QCheckBox()).setChecked(on)

    def _button(self, cid):
        if cid == self.REFS:
            self._n_refs.click()
        elif cid == self.OPTIONS:
            self._n_box.import_options.click()

    # ------------------------------------------------------------ show
    def exec(self):
        from . import winsavedlg
        box = self._n_box
        filters = self._n_filters
        current = box.selectedNameFilter()
        index = filters.index(current) if current in filters else 0
        folder = self._n_folder or box.directory().absolutePath()
        types = [(f, tuple(re.findall(r"\*\.([\w]+|\*)", f)) or ("*",)) for f in filters]
        dlg = winsavedlg.OpenDialog("Open", types, index, folder,
                                    os.path.basename(self._n_file) if self._n_file else "")
        real_preview, box.preview = box.preview, _NoPreview()
        dlg.add_combo(self.MODE, list(enumerate(self._combo_items(box.mode))), max(0, box.mode.currentIndex()),
                      "Mode:")
        dlg.add_check(self.SPEEDPAK, "Use Speedpak", box.speedpak.isChecked())
        dlg.add_check(self.SKIP, "Do not load hidden components", box.skip_hidden.isChecked())
        dlg.add_combo(self.CONFIG, list(enumerate(self._combo_items(box.configurations))), 0, "Configuration:")
        dlg.add_combo(self.STATE, list(enumerate(self._combo_items(box.display_states))), 0, "Display State:")
        dlg.add_button(self.REFS, "References...")
        dlg.add_button(self.OPTIONS, "Options...")
        dlg.add_open_dropdown(self.OPEN_AS, [(self.OPEN, "Open"), (self.OPEN_READ_ONLY, "Open Read-only"),
                                             (self.PREVIOUS, "Show previous versions")])
        for cid, hidden in ((self.CONFIG, True), (self.STATE, True), (self.REFS, True),
                            (self.SPEEDPAK, box.speedpak.isHidden()), (self.SKIP, box.skip_hidden.isHidden()),
                            (self.OPTIONS, box.import_options.isHidden())):
            dlg.hide(cid, hidden)
        dlg.on_selection = self._picked
        dlg.on_type = self._type
        dlg.on_item = self._item
        dlg.on_check = self._check
        dlg.on_button = self._button
        box.selectedFiles = self._qt_files          # the Qt box's helpers see the file clicked in the Windows box
        self.__dict__["_n_dlg"] = dlg
        try:
            owner = int(Gui.getMainWindow().winId())
        except Exception:
            owner = 0
        try:
            first = dlg.show(owner)
        except Exception as error:
            _fw_log("saveas.py:native open box", error)
            self.__dict__.update(_n_dlg=None, _n_used_qt=True)
            del box.selectedFiles
            box.preview = real_preview
            return box.exec()
        finally:
            for error in dlg.errors:
                _fw_log("saveas.py:native open box event", error)
        self.__dict__["_n_dlg"] = None
        files = list(dlg.result_paths) if first else []
        if not files:
            del box.selectedFiles
            return 0
        if len(files) == 1:
            clicked = os.path.normcase(os.path.abspath(getattr(box, "_fw_picked", "") or "")) == \
                os.path.normcase(os.path.abspath(files[0]))
            choice = dict(self._n_choice) if clicked else {}
            self._picked(files[0])      # the rows of the file opened (a name typed was never clicked)
            item = dlg.value(self.MODE)
            if item is not None and 0 <= item < box.mode.count() and \
                    self._n_lists.get(self.MODE) == self._combo_items(box.mode):
                box.mode.setCurrentIndex(item)
            for cid, combo in ((self.CONFIG, box.configurations), (self.STATE, box.display_states)):
                if cid in choice:       # picked by the user for this file; else it opens as it was saved
                    combo.setCurrentText(choice[cid])
        box.speedpak.setChecked(bool(dlg.value(self.SPEEDPAK, False)))
        box.skip_hidden.setChecked(bool(dlg.value(self.SKIP, False)))
        box.selectedFiles = lambda: list(files)
        how = dlg.value(self.OPEN_AS, self.OPEN)
        box.read_only = how in (self.OPEN_READ_ONLY, self.PREVIOUS)
        if how == self.PREVIOUS:
            dlgv = PreviousVersionsDialog(files[0], Gui.getMainWindow())
            if not (dlgv.versions and dlgv.exec() and dlgv.chosen):
                del box.selectedFiles
                return 0
            box.previous_version = dlgv.chosen
        self.__dict__["_n_files"] = files
        remember_folder(files[0])
        box.accept()
        _remember_choices(box)  # Qt's accept says nothing when its own File name box is empty, as it is here
        return 1

    exec_ = exec


OPEN_SIZE = "OpenDialogSize"

# opendlg92: the System Options > Import File Format each file type's Options... opens
IMPORT_FORMAT_OF = {e: "General" for e in ("step", "stp", "igs", "iges", "sat", "sab", "x_t", "x_b")}
IMPORT_FORMAT_OF.update({e: "Mesh" for e in ("stl", "obj", "off", "ply", "3mf", "amf", "wrl")})


def import_format_for(box):
    """The Import File Format of the picked file, else of the File type shown (None: no import options)."""
    files = [f for f in box.selectedFiles() if os.path.isfile(f)]
    picked = getattr(box, "_fw_picked", "") or ""
    if not files and os.path.isfile(picked):
        files = [picked]        # the file clicked in the list (Windows: selectedFiles can lag behind the click)
    if files:
        fmts = {IMPORT_FORMAT_OF.get(os.path.splitext(f)[1][1:].lower()) for f in files}
        return fmts.pop() if len(fmts) == 1 else None
    exts = [e.lower() for e in re.findall(r"\*\.(\w+)", box.selectedNameFilter())]
    fmts = {IMPORT_FORMAT_OF.get(e) for e in exts}
    if not exts:
        return None
    return fmts.pop() if len(fmts) == 1 else None


def _follow_import_options(box):
    try:
        box.import_options.setVisible(import_format_for(box) is not None)
    except Exception as _fw_err:
        _fw_log("saveas.py:_follow_import_options", _fw_err)


def open_import_options(fmt, parent=None, run=True):
    """System Options > Import, at File Format fmt (as SolidWorks' Open > Options...). Returns the dialog."""
    from . import options as optionsdlg
    od = optionsdlg.OptionsDialog(tab=0)
    od.select("Import")
    try:
        page = od.stack.currentWidget()
        pick = page.findChild(QtWidgets.QComboBox, "SWFileFormat_ImportFileFormat")
        if pick is not None and fmt:
            pick.setCurrentText(fmt)
    except Exception as _fw_err:
        _fw_log("saveas.py:open_import_options", _fw_err)
    if run:
        od.exec()
    return od


def _open_size(box):
    """startup-1120 N6: Open opens wide enough for its columns (about 55% x 62% of the screen) and keeps the
    size it was last left at."""
    try:
        w, h = [int(v) for v in paths.params().GetString(OPEN_SIZE, "").split("x")]
    except Exception:
        w = h = 0
    try:
        screen = QtWidgets.QApplication.primaryScreen().availableGeometry()
        sw, sh = screen.width(), screen.height()
    except Exception:
        sw, sh = 1920, 1040
    if w < 400 or h < 300:
        w, h = int(sw * 0.55), int(sh * 0.62)
    box.resize(min(w, sw), min(h, sh))
    box.finished.connect(lambda _r: paths.params().SetString(OPEN_SIZE, "%dx%d" % (box.width(), box.height())))
    _open_columns(box)


SAVE_SIZE = "SaveDialogSize"


def _save_size(box):
    """lookaudit-1120 AB1: Save As opens wide enough for its columns (Qt's 629x412 cut them to "29....KiB",
    "Zip...ive") and keeps the size it was last left at, as Open does (startup-1120 N6)."""
    try:
        w, h = [int(v) for v in paths.params().GetString(SAVE_SIZE, "").split("x")]
    except Exception:
        w = h = 0
    try:
        screen = QtWidgets.QApplication.primaryScreen().availableGeometry()
        sw, sh = screen.width(), screen.height()
    except Exception:
        sw, sh = 1920, 1040
    if w < 400 or h < 300:
        w, h = int(sw * 0.55), int(sh * 0.62)
    box.resize(min(w, sw), min(h, sh))
    box.finished.connect(lambda _r: paths.params().SetString(SAVE_SIZE, "%dx%d" % (box.width(), box.height())))
    _open_columns(box)


def _open_columns(box):
    """startup-1120 N6b: the Details columns are wide enough for what they show (Qt keeps its narrow
    defaults whatever the box's size, so Size and Type read "13....KiB", "Zip...ive"); Name takes the rest,
    as in the Windows Open box."""
    try:
        view = box.findChild(QtWidgets.QTreeView, "treeView")
        if view is None:
            return
        head = view.header()
        fm = view.fontMetrics()
        pad = 2 * fm.height()
        widths = {1: fm.horizontalAdvance("999.9 KiB") + pad,
                  2: fm.horizontalAdvance("FreeCAD Assembly Document") + pad,     # opentype-1121: the longest Type name
                  3: fm.horizontalAdvance("20 Nov 2026 23:59:59") + pad}
        split = box.findChild(QtWidgets.QSplitter, "splitter")
        if split is not None and split.count() == 2:       # the places list: names whole ("Computer")
            side = fm.horizontalAdvance("Computer") + 4 * fm.height()
            split.setSizes([side, max(200, split.width() - side)])
        head.setStretchLastSection(False)
        head.setSectionResizeMode(0, QtWidgets.QHeaderView.Stretch)
        for col, width in widths.items():
            if col < head.count():
                head.setSectionResizeMode(col, QtWidgets.QHeaderView.Interactive)
                head.resizeSection(col, width)
    except Exception as _fw_err:
        _fw_log("saveas.py:_open_columns", _fw_err)


OPEN_FILTER = "OpenLastFileType"
_PENDING = {}       # path -> (configuration, display state, read-only) picked in the Open dialog


def _remember_choices(box):
    """Open's choices, kept for the files picked: whichever opener runs (asmldr wraps this one) applies them."""
    _PENDING.clear()
    files = box.selectedFiles()
    for p in files:
        _PENDING[os.path.normcase(os.path.abspath(p))] = _picked_choices(box, files) + (
            bool(getattr(box, "read_only", False)),)


def _picked_choices(box, files):
    """(configuration, display state) of the one file picked. None opens the file as it was saved: several files, or a
    path typed in, for which the two lists were never filled."""
    if len(files) != 1 or not getattr(box, "_fw_info", None) or os.path.normcase(os.path.abspath(files[0])) != \
            os.path.normcase(os.path.abspath(getattr(box, "_fw_info_path", None) or "")):
        return None, None
    return box.configurations.currentText(), box.display_states.currentText()


def _selected_fcstd(box):
    files = box.selectedFiles()
    path = files[0] if files else ""
    return path if path.lower().endswith(".fcstd") and os.path.isfile(path) else ""


def detailing_by_default():
    """System Options > Drawings > Performance > Open drawings in Detailing mode by default."""
    try:
        from . import drawings
        return bool(drawings.system_option("Performance", "Open drawings in Detailing mode by default", False))
    except Exception:
        return False


# SolidWorks' Mode list by the picked file's kind
MODES = {"": ["Resolved"], "part": ["Quick View", "Resolved"],
         "assembly": ["Quick View", "Resolved", "Lightweight", "Large Design Review"],
         "drawing": ["Detailing", "Lightweight", "Resolved"]}   # fh270: SW read 1127b F-OPEN (Resolved picked)
OPEN_MODE = "SWOpenMode"            # doc.Meta: Lightweight / Large Design Review (chrome shows it)


def _preview_base():
    """tessave.PreviewWidget (features/110: the saved display mesh, turned with the mouse) when it is
    there, else a plain label."""
    try:
        from . import tessave
        if tessave.PreviewWidget is not None:
            return tessave.PreviewWidget
    except Exception as _fw_err:
        _fw_log("saveas.py:1333", _fw_err)
    return None


class OpenPreview((_preview_base() or QtWidgets.QLabel)):
    """The Open box's preview pane: a part saved with its tessellation shows as a live model (drag to
    turn, double-click resets), as SolidWorks' preview; any other file shows its thumbnail."""

    def __init__(self, parent=None):
        if _preview_base() is not None:
            super().__init__("", parent, (160, 160))
        else:
            super().__init__(parent)
        self.live = False
        self.setText("")

    def show_model(self, path):
        """True when the file's saved tessellation is shown (and now turns with the mouse)."""
        if _preview_base() is None or not path:
            self.live = False
            return False
        try:
            self.live = bool(self.set_path(path))
        except Exception:
            self.live = False
        if not self.live:
            self.setText("")
        return self.live

    def set_path(self, path):
        """fh260: the saved meshes, thinned to what the preview draws before the first draw (a file saved with
        1.5 million triangles took 1.2 s per drag to turn), then drawn at the isometric view."""
        from . import tessave
        self.items = tessave.read(path) if path else []
        _thin_preview(self)
        self.yaw, self.pitch = tessave.ISO_YAW, tessave.ISO_PITCH
        self.redraw()
        return bool(self.items)

    def mousePressEvent(self, event):
        if self.live:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self.live:
            super().mouseMoveEvent(event)

    def mouseDoubleClickEvent(self, event):
        if self.live:
            super().mouseDoubleClickEvent(event)


def _thin_preview(widget, most=None):
    """fh260: thins widget.items to most triangles (tessave.MAX_TRIANGLES), keeping only the points they use.
    Files saved since features-472 are already thinned on write: nothing to do for them. True when thinned."""
    try:
        from . import tessave
        most = most or tessave.MAX_TRIANGLES
        items = getattr(widget, "items", None) or []
        total = sum(len(m["triangles"]) for m in items)
        if total <= most:
            return False
        if hasattr(tessave, "thin"):         # features-472: the same rule its saved meshes are thinned with
            widget.items = tessave.thin(items, most)
            return True
        step = -(-total // most)             # else the rule render() draws with: every step-th triangle
        thin = []
        for m in items:
            tris = m["triangles"][::step]
            if not tris:
                continue
            used = sorted({i for t in tris for i in t})
            where = {old: new for new, old in enumerate(used)}
            pts = m["points"]
            thin.append(dict(m, points=[pts[i] for i in used],
                             triangles=[(where[a], where[b], where[c]) for a, b, c in tris]))
        widget.items = thin
        return True
    except Exception as _fw_err:
        _fw_log("saveas.py:thin_preview", _fw_err)
        return False


def _open_file_picked(box, path):
    """A file picked in the list: its kind sets the Mode list, its configurations and display states
    fill the combos, and its saved model or thumbnail the preview (tessave, fcstdinfo)."""
    box.configurations.clear()
    box.display_states.clear()
    info = None
    if path and path.lower().endswith(".fcstd"):
        try:
            from . import fcstdinfo
            info = fcstdinfo.info(path)
        except Exception:
            info = None
    if path and path.lower().endswith(".sldprt"):
        try:
            from swfiles.native_named_configuration_records import part_configuration_choices
            names, saved = part_configuration_choices(path)
            if names:
                info = {"kind": "part", "configurations": names, "saved_configuration": saved}
        except (OSError, ValueError) as error:
            _fw_log("saveas.py:part_configurations", error)
    if path and path.lower().endswith(".sldasm"):
        try:
            from pathlib import Path
            from swfiles.native_named_assembly import configuration_choices

            names, saved = configuration_choices(Path(path))
            if names:
                info = {"kind": "assembly", "configurations": names, "saved_configuration": saved}
        except (KeyError, OSError, ValueError) as error:
            _fw_log("saveas.py:assembly_configurations", error)
    kind = (info or {}).get("kind", "")
    want = MODES.get(kind, MODES[""])
    have = [box.mode.itemText(i) for i in range(box.mode.count())]
    if have != want:
        keep = box.mode.currentText()
        box.mode.clear()
        box.mode.addItems(want)
        if keep in want:
            box.mode.setCurrentText(keep)
        elif "Resolved" in want:
            box.mode.setCurrentText("Resolved")     # extapps90: Quick View is listed first, Resolved is the default
        if kind == "drawing" and detailing_by_default():
            box.mode.setCurrentText("Detailing")      # SolidWorks 2024: drawings open in Detailing mode
    box.speedpak.setEnabled(kind == "assembly")
    box.skip_hidden.setEnabled(kind == "assembly")
    box.speedpak.setVisible(kind == "assembly")       # shown only where they apply (no greyed boxes)
    box.skip_hidden.setVisible(kind == "assembly")
    is_fcstd = bool(path) and path.lower().endswith(".fcstd")
    shown = False
    if is_fcstd:
        try:
            shown = box.preview.show_model(path)
        except Exception:
            shown = False
    if not shown:
        try:
            from PySide import QtGui
            from . import fcstdinfo
            data = fcstdinfo.thumbnail(path) if is_fcstd else b""
            pix = QtGui.QPixmap()
            if data and pix.loadFromData(data):
                scale = _screen_scale()
                pix = pix.scaled(box.preview.size() * scale, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                pix.setDevicePixelRatio(scale)          # sharp at 175 %
                box.preview.setPixmap(pix)
            else:
                box.preview.setPixmap(QtGui.QPixmap())
                box.preview.setText("No preview" if path else "")
        except Exception as _fw_err:
            _fw_log("saveas.py:1419", _fw_err)
    box.configurations.addItems(info["configurations"] if info else ["Default"])
    if info and info.get("saved_configuration"):
        box.configurations.setCurrentText(info["saved_configuration"])
    box._fw_info, box._fw_info_path = info, path
    _fill_display_states(box)
    # open110: SolidWorks shows Configuration and Display State for a part or assembly picked, and References...
    # for a document that references other files; nothing picked, a drawing or another file type: not shown
    model = kind in ("part", "assembly")
    for w in (box.configurations, box.display_states) + tuple(getattr(box, "_fw_row_labels", ())):
        w.setVisible(model)
    refs = box.findChild(QtWidgets.QPushButton, "FW_OpenReferences")
    if refs is not None:
        refs.setVisible(bool(info and info.get("references")))


def _fill_display_states(box):
    """open110: the picked document's display states, those of the configuration chosen when they are linked
    to configurations (SolidWorks lists the states of the configuration in the Configuration box)."""
    info = getattr(box, "_fw_info", None) or {}
    states = list(info.get("display_states") or [])
    cfg_of = info.get("display_state_configs") or {}
    config = box.configurations.currentText()
    mine = [s for s in states if not cfg_of.get(s) or cfg_of.get(s) == config]
    box.display_states.blockSignals(True)
    box.display_states.clear()
    box.display_states.addItems(mine or states or ["<Default>_Display State 1"])
    if config == info.get("saved_configuration", config):
        box.display_states.setCurrentText(info.get("saved_display_state") or box.display_states.currentText())
    box.display_states.blockSignals(False)


class _QuickFilterProxy(QtCore.QSortFilterProxyModel):
    """Quick Filter: only the FCStd files of the kinds ticked (folders always show)."""

    def __init__(self, box):
        super().__init__(box)
        self.kinds = set()

    def filterAcceptsRow(self, row, parent):
        if not self.kinds:
            return True
        model = self.sourceModel()
        index = model.index(row, 0, parent)
        try:
            if model.isDir(index):
                return True
            path = model.filePath(index)
        except Exception:
            return True
        if not path.lower().endswith(".fcstd"):
            return False
        from . import fcstdinfo
        kind = fcstdinfo.kind(path)
        if kind in self.kinds:
            return True
        if "top" in self.kinds and kind == "assembly":
            folder = os.path.dirname(path)
            try:
                others = [os.path.join(folder, f) for f in os.listdir(folder) if f.lower().endswith(".fcstd")]
            except OSError:
                others = []
            return fcstdinfo.is_top_level(path, others)
        return False


def _quick_filter(box):
    box.proxy.kinds = {k for k, b in box.quick.items() if b.isChecked()}
    box.proxy.invalidateFilter()


class ReferencesDialog(QtWidgets.QDialog):
    """SolidWorks' Open > References...: the files the picked document references, each with a
    Browse... to point it elsewhere; the new paths are used when the file opens."""
    redirects = {}      # original path -> new path, read by open_file

    def __init__(self, path, parent=None):
        super().__init__(parent or Gui.getMainWindow())
        self.setObjectName("FW_OpenReferences")
        self.setWindowTitle("Edit Referenced File Locations")
        self.resize(620, 300)
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(QtWidgets.QLabel(path or "Pick a document in the list first.", self))
        self.table = QtWidgets.QTableWidget(0, 3, self)
        self.table.setObjectName("FW_OpenReferenceTable")
        self.table.setHorizontalHeaderLabels(["Name", "In folder", "New path"])
        self.table.horizontalHeader().setStretchLastSection(True)
        refs = []
        if path:
            try:
                from . import fcstdinfo
                refs = (fcstdinfo.info(path) or {}).get("references", [])
            except Exception:
                refs = []
        for r in refs:
            i = self.table.rowCount()
            self.table.insertRow(i)
            self.table.setItem(i, 0, QtWidgets.QTableWidgetItem(os.path.basename(r)))
            self.table.setItem(i, 1, QtWidgets.QTableWidgetItem(os.path.dirname(r)))
            self.table.setItem(i, 2, QtWidgets.QTableWidgetItem(self.redirects.get(r, "")))
            self.table.item(i, 0).setData(Qt.UserRole, r)
        lay.addWidget(self.table, 1)
        if not refs:
            lay.addWidget(QtWidgets.QLabel("This document references no other files.", self))
        row = QtWidgets.QHBoxLayout()
        browse = QtWidgets.QPushButton("Browse...", self)
        browse.setObjectName("FW_OpenReferenceBrowse")
        browse.clicked.connect(self._browse)
        row.addWidget(browse)
        row.addStretch(1)
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel, self)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        row.addWidget(buttons)
        lay.addLayout(row)

    def _browse(self):
        r = self.table.currentRow()
        if r < 0:
            return
        path, _f = QtWidgets.QFileDialog.getOpenFileName(self, "Referenced file", self.table.item(r, 1).text(), "FreeCAD files (*.FCStd)")
        if path:
            self.table.item(r, 2).setText(path)

    def accept(self):
        for r in range(self.table.rowCount()):
            old = self.table.item(r, 0).data(Qt.UserRole)
            new = self.table.item(r, 2).text().strip()
            if new:
                self.redirects[old] = new
            else:
                self.redirects.pop(old, None)
        super().accept()


def _apply_redirects(doc, path, before):
    """fh234: References... (Edit Referenced File Locations): the components of the opened document use the file picked
    there. Opening the new file first was not enough: a link finds its document by the file name it stored, so the old
    file was loaded and used (or the component was missing when that file had gone). The old file, when it was only
    loaded for this, is closed again."""
    try:
        from . import fcstdinfo
        moves = {}
        for ref in (fcstdinfo.info(path) or {}).get("references", []):
            new = ReferencesDialog.redirects.get(ref)
            if new and os.path.isfile(new):
                moves[os.path.normcase(os.path.normpath(ref))] = new
        if not moves:
            return 0
        from . import asmhealth, asmrefopts
        base = os.path.dirname(path)
        norm = lambda f: os.path.normcase(os.path.normpath(f if os.path.isabs(f) else os.path.join(base, f)))
        done, old_docs = 0, set()
        for link, fname, objname in asmrefopts.missing_links(doc):      # the old file has gone
            new = moves.get(norm(fname))
            if new and asmhealth.relink(link, new, objname):
                done += 1
        for o in doc.Objects:                                            # the old file is still there
            if o.TypeId not in ("App::Link", "Assembly::AssemblyLink"):
                continue
            target = getattr(o, "LinkedObject", None)
            tdoc = getattr(target, "Document", None)
            if tdoc is None or tdoc is doc or not tdoc.FileName:
                continue
            new = moves.get(os.path.normcase(os.path.normpath(tdoc.FileName)))
            if new and asmhealth.relink(o, new, target.Name):
                done += 1
                old_docs.add(tdoc.Name)
        for name in old_docs:
            d = App.listDocuments().get(name)
            if d is None or name in before:
                continue
            if not any(x.Document is not d for o in d.Objects for x in o.InList):
                App.closeDocument(name)
        if done:
            doc.recompute()
        return done
    except Exception as error:
        App.Console.PrintLog("FreeCAD: references: %s\n" % error)
        return 0


def _native(path):
    """save116: a FreeCAD file: .FCStd, and its backups (.FCBak, .FCStd1...), which are FreeCAD files too."""
    low = path.lower()
    return low.endswith(".fcstd") or low.endswith(".fcbak") or re.search(r"\.fcstd\d+$", low) is not None


def missing_parts(path):
    """save116: the files Document.xml points at (shapes, ...) that are not in the .FCStd: [names]."""
    import zipfile
    try:
        with zipfile.ZipFile(path) as z:
            # dmgbrep r3 (review S1): the same rule as damage() (XLink* skipped, names unescaped, UTF-8 zip names)
            return missing_entries(zip_names(z), z.read("Document.xml"))
    except Exception:
        return []


def _tell_missing_parts(path, doc=None):
    """save116: a file whose shape data is missing opened as an empty model with no word: say it is damaged."""
    gone = missing_parts(path)
    if not gone:
        return
    if doc is not None:
        try:
            from . import filecmds
            filecmds.set_read_only(doc, True, protect=True)
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: could not protect the opened document. %s\n" % error)
    msg = ("Some of %s could not be read: the file is damaged (%d of its parts %s missing). Keep what was read "
           "with Save As under a new name." % (os.path.basename(path), len(gone), "is" if len(gone) == 1 else "are"))
    App.Console.PrintWarning("FreeCAD: %s Missing: %s\n" % (msg, ", ".join(gone)))
    try:
        QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "Open", msg)
    except Exception as _fw_err:
        _fw_log("saveas.py:missing-parts", _fw_err)


def open_file(path, mode="Resolved", speedpak=False, skip_hidden=False, configuration=None, display_state=None,
              read_only=False):
    if mode == "Quick View":
        mode, read_only = "Resolved", True      # extapps90: SolidWorks' Quick View: the model to look at, not to change
    picked = _PENDING.pop(os.path.normcase(os.path.abspath(path)), None)
    if picked is not None:
        configuration = configuration or picked[0]
        display_state = display_state or picked[1]
        read_only = read_only or picked[2]
    if _native(path):
        _same_name_open(path)       # fh162: SolidWorks opens one document of a name at a time
    if _native(path) and os.path.isfile(path) and _read_only_on_disk(path):
        read_only = True        # refs129: a file read-only on disk opens read-only (Save says so, Save As works)
    doc = _open_file(path, mode, speedpak, skip_hidden, configuration=configuration)
    if doc is not None and _native(path):
        _open_choices(doc, configuration, display_state, read_only)
        _tell_missing_parts(path, doc)
        _missing_models(doc, path)
    if doc is not None:
        try:
            from . import cleanopen
            cleanopen.recent_add(os.path.abspath(path))     # SolidWorks lists every file opened in Recent Documents
            remember_folder(path)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: recent documents: %s\n" % error)
    if doc is not None and doc.Name in _STEP_ASM:
        _STEP_ASM.discard(doc.Name)
        _up_to_date(doc)
        QtCore.QTimer.singleShot(500, lambda n=doc.Name: _up_to_date(App.listDocuments().get(n)))
    return doc


_STEP_ASM = set()        # imp144: documents just made assemblies from a STEP file


def _up_to_date(doc):
    """A STEP assembly just made: its links and bodies are touched once more as the assembly settles; rebuilt
    then, so it is saved up to date (no Rebuild question when it is opened again)."""
    if doc is None:
        return
    for _i in range(3):
        if not [o for o in doc.Objects if "Touched" in o.State and o.TypeId != "Assembly::AssemblyObject"]:
            break
        doc.recompute()


def _same_name_open(path):
    """fh162: SolidWorks does not open a document while another of the same name is open (FreeCAD opened both,
    and links by name then went to either). Raised as the reason it was not opened."""
    me = os.path.normcase(os.path.abspath(path))
    name = os.path.basename(path).lower()
    for d in App.listDocuments().values():
        f = getattr(d, "FileName", "") or ""
        if f and os.path.basename(f).lower() == name and os.path.normcase(os.path.abspath(f)) != me:
            raise RuntimeError("A document with the same name is already open, from %s. Close it, then open this "
                               "one" % os.path.dirname(os.path.abspath(f)))


def newer_version(path):
    """fh162: the FreeCAD version a .FCStd was saved with, "1.3", when it is newer than this FreeCAD; else ""."""
    import zipfile
    try:
        with zipfile.ZipFile(path) as z:
            with z.open("Document.xml") as f:
                head = f.read(4096).decode("utf-8", "replace")
        m = re.search(r'ProgramVersion="(\d+)\.(\d+)', head)
        if not m:
            return ""
        mine = (int(App.Version()[0]), int(App.Version()[1]))
        theirs = (int(m.group(1)), int(m.group(2)))
        return "%d.%d" % theirs if theirs > mine else ""
    except Exception:
        return ""


def _opened_newer(doc, path):
    """fh162: SolidWorks does not open a file from a newer version. FreeCAD opened it with no word, and Save then
    wrote it back without what this version could not read: it now opens read-only and says so."""
    newer = newer_version(path)
    if not newer:
        return
    try:
        # fh194: FreeCAD's own examples (Start page) are shipped with this FreeCAD, some saved by a newer build
        # (1.1.4's AssemblyExample says 1.2): stock FreeCAD opens them to edit, so they are not made read-only
        own = os.path.normcase(os.path.abspath(os.path.join(App.getResourceDir(), "examples")))
        if os.path.normcase(os.path.abspath(path)).startswith(own + os.sep):
            return
    except Exception as _fw_err:
        _fw_log("saveas.py:own examples", _fw_err)
    try:
        from . import filecmds
        filecmds.set_read_only(doc, True, protect=True)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: %s could not be made read-only: %s\n" % (doc.Label, error))
    v = App.Version()
    text = ("%s was saved with a newer FreeCAD (%s). This FreeCAD (%s.%s) may not read all of it.\n\nIt was opened "
            "read-only so that Save cannot write over it. Use File > Save As to keep a copy for this version."
            % (os.path.basename(path), newer, v[0], v[1]))
    App.Console.PrintWarning("FreeCAD: %s\n" % text.replace("\n\n", " "))
    QtCore.QTimer.singleShot(0, lambda: _tell_damaged(text))


def _read_only_on_disk(path):
    import stat
    try:
        return not os.access(path, os.W_OK) or not (os.stat(path).st_mode & stat.S_IWUSR)
    except OSError:
        return False


def drawing_models(path):
    """refs129: {object name: [(property, stored file, object name)]} of the links of a drawing to other files, from the
    saved file: its views', and those of the shapes a view shows in place of its model (see drawings._bind_links)."""
    import html
    import zipfile
    out = {}
    try:
        with zipfile.ZipFile(path) as z:
            xml = z.read("Document.xml").decode("utf-8", "replace")
    except Exception:
        return out
    for m in re.finditer(r'<Object name="([^"]+)"[^>]*>(.*?)</Object>', xml, re.S):
        refs = [(x.group(1), html.unescape(file), name)
                for x in re.finditer(r'<Property name="([^"]+)" type="App::PropertyXLink(?:List)?"[^>]*>(.*?)</Property>',
                                     m.group(2), re.S)
                for file, name in re.findall(r'<XLink file="([^"]+)"[^>]*name="([^"]+)"', x.group(2))]
        if refs:
            out[m.group(1)] = refs
    return out


def _missing_models(doc, path):
    """refs129: a drawing whose model was moved or renamed opened with empty views and no word; SolidWorks
    says the model was not found and lets you browse to it. Browse puts the views back on the file picked."""
    if not any(o.TypeId.startswith("TechDraw::") for o in doc.Objects):
        return None
    lost = _models_near(doc, path)
    if not lost or not App.GuiUp:
        return lost or None
    # asked once the drawing is up (as SolidWorks), after the open has settled (it clears "changed")
    QtCore.QTimer.singleShot(1200, lambda n=doc.Name, l=lost: _ask_missing_models(n, l))
    return lost


def _lost_models(doc, path):
    """{model file that is not there: (as the drawing names it, [(view, its property, object name)])} of the views (and
    shapes for them) without a model."""
    base = os.path.dirname(path)
    lost = {}
    for view, refs in drawing_models(path).items():
        v = doc.getObject(view)
        for prop, stored, name in refs:
            if v is None or getattr(v, prop, None):
                continue
            full = os.path.normpath(stored if os.path.isabs(stored) else os.path.join(base, stored))
            if not os.path.isfile(full):
                lost.setdefault(full, (stored, []))[1].append((v, prop, name))
    return lost


def _models_near(doc, path):
    """The models still missing after a look where they can be (SolidWorks looks in the drawing's folder before it asks).

    FreeWorks 0.5.4 and earlier could write a new drawing's first file with links worked out from the folder of its
    holding file: the model is where that path leads from the holding folder, or it was moved along with the drawing and
    lies beside it. The views go back on it without a question, and the next Save writes its right place. A file of that
    name beside the drawing can be another part: it is taken only as it was when the drawing was saved."""
    from . import drawings
    here = os.path.dirname(os.path.abspath(path))
    holding = os.path.join(drawings._holding_root(), "Drawing-0")       # any folder there: only its depth counts
    left, stamps = {}, None
    for full, (stored, views) in _lost_models(doc, path).items():
        stamps = _link_stamps(path) if stamps is None else stamps
        tries = [(os.path.normpath(os.path.join(holding, stored)), None),
                 (os.path.join(here, os.path.basename(full)), stamps.get(stored, ""))]
        found = next((t for t, stamp in tries if os.path.isfile(t) and not os.path.samefile(t, path)
                      and _holds_objects(t, [n for _v, _p, n in views], stamp)), None)
        try:
            if found is None or not relink_drawing(doc, views, found, step=False):
                left[full] = views
                continue
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: %s: its model could not be opened: %s\n" % (doc.Label, error))
            left[full] = views
            continue
        App.Console.PrintMessage("FreeCAD: %s: its model was found at %s. Save the drawing to keep that place.\n"
                                 % (doc.Label, found))
    return left


def _link_stamps(path):
    """{file as a link of the FreeCAD file names it: when that file was last saved then}"""
    import html
    import zipfile
    with zipfile.ZipFile(path) as z:
        xml = z.read("Document.xml").decode("utf-8", "replace")
    return {html.unescape(file): stamp for file, stamp in re.findall(r'<XLink file="([^"]+)" stamp="([^"]*)"', xml)}


def _holds_objects(path, names, stamp=None):
    """True when the FreeCAD file has an object of each of these names, and was last saved at stamp when that is given
    (another part can have the same file name, and most have a "Body")."""
    import zipfile
    try:
        with zipfile.ZipFile(path) as z:
            xml = z.read("Document.xml").decode("utf-8", "replace")
    except Exception:
        return False
    if stamp is not None:
        saved = re.search(r'<Property name="LastModifiedDate"[^>]*>\s*<String value="([^"]*)"', xml)
        if not stamp or saved is None or saved.group(1) != stamp:
            return False
    have = set(re.findall(r'<Object type="[^"]*" name="([^"]+)"', xml))
    return bool(names) and have.issuperset(names)


def _ask_missing_models(name, lost):
    doc = App.listDocuments().get(name)
    if doc is None:
        return
    for full, views in lost.items():
        msg = ("The model of %s was not found:\n%s\n\nIt may have been moved, renamed or deleted. "
               "Browse to it?" % (doc.Label, full))
        if QtWidgets.QMessageBox.question(Gui.getMainWindow(), "File Not Found", msg,
                                          QtWidgets.QMessageBox.Yes | QtWidgets.QMessageBox.No) != QtWidgets.QMessageBox.Yes:
            continue
        near = os.path.join(os.path.dirname(doc.FileName), os.path.basename(full))      # that name beside the drawing
        pick, _f = QtWidgets.QFileDialog.getOpenFileName(Gui.getMainWindow(), "Open",
                                                         near if os.path.isfile(near) else os.path.dirname(full),
                                                         "FreeCAD files (*.FCStd)")
        if pick:
            relink_drawing(doc, views, pick)
    return lost


def relink_drawing(doc, views, pick, step=True):
    """refs129: [(view, its property, object name)] of doc onto the same objects in the file pick; True when any moved.
    step=False: not an undo step (the model was found without a question: Undo must not take it away)."""
    front = App.ActiveDocument
    model = next((d for d in App.listDocuments().values() if d.FileName and os.path.isfile(d.FileName)
                  and os.path.samefile(d.FileName, pick)), None) or App.openDocument(pick, True)
    done = False
    if step:
        doc.openTransaction("Browse to the model")      # an undo step: the open's settling leaves it changed
    try:
        for v, prop, name in views:
            obj = model.getObject(name)
            if obj is None:
                continue
            setattr(v, prop, list(getattr(v, prop)) + [obj] if v.getTypeIdOfProperty(prop).endswith("List") else obj)
            done = True
    finally:
        if step:
            doc.commitTransaction()
    if front is not None and App.ActiveDocument is not front:
        App.setActiveDocument(front.Name)       # opening the model put it in front of the drawing
    if done:
        doc.recompute()
        try:
            from . import drawdocprops
            drawdocprops.models_found(doc)
        except Exception as _fw_err:
            _fw_log("saveas.py:models found", _fw_err)
        try:
            from . import filecmds
            if step or not filecmds.is_read_only(doc):
                Gui.getDocument(doc.Name).Modified = True     # Save keeps the model's new place
        except Exception as _fw_err:
            _fw_log("saveas.py:relink-drawing", _fw_err)
    return done


def _open_choices(doc, configuration, display_state, read_only):
    """Open's Configurations and Display States picks, and Open as read-only, on the opened document."""
    if configuration:
        try:
            from . import configmanager
            t = configmanager.table(doc)
            if t is not None and configuration in t.names() and t.active() != configuration:
                configmanager.show(t, configuration)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: open in configuration %s: %s\n" % (configuration, error))
    if display_state:
        try:
            from . import displaystates
            if display_state in displaystates.names(doc) and displaystates.active(doc) != display_state:
                displaystates.activate(doc, display_state)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: open in display state %s: %s\n" % (display_state, error))
    if read_only:
        try:
            from . import filecmds
            filecmds.set_read_only(doc, True)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: open read-only: %s\n" % error)


def _open_file(path, mode="Resolved", speedpak=False, skip_hidden=False, *, configuration=None):
    """Opens path the way FreeCAD's Open does for its type (a document, or an import into a new one).
    mode Detailing opens a drawing without updating its views from the models (drawdocprops.open_detailing);
    Lightweight opens an assembly without recomputing it; Large Design Review also makes it read-only.
    speedpak: sub-assemblies become graphics only; skip_hidden: hidden components are suppressed."""
    if not os.path.isfile(path):
        raise FileNotFoundError("The file was not found. It may have been moved, renamed or deleted.")
    if _native(path):
        import zipfile
        if os.path.getsize(path) == 0 or not zipfile.is_zipfile(path):
            raise RuntimeError("The file is damaged or is not a FreeCAD file.")
        _n, _why = damage(path)
        if _why and _n == 0:
            raise RuntimeError("The file is damaged or is not a FreeCAD file.")     # dmg151: nothing in it can be read
    if _native(path):
        # References...: a redirected file is opened first, so the link finds it already open
        try:
            from . import fcstdinfo
            for ref in (fcstdinfo.info(path) or {}).get("references", []):
                new = ReferencesDialog.redirects.get(ref)
                if new and os.path.isfile(new) and not any(d.FileName == new for d in App.listDocuments().values()):
                    App.openDocument(new, True)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: references: %s\n" % error)
        if mode == "Detailing":
            try:
                from . import drawdocprops
                return drawdocprops.open_detailing(path)
            except Exception as error:
                App.Console.PrintLog("FreeCAD: Detailing mode: %s\n" % error)
        before = set(App.listDocuments())
        doc = App.openDocument(path)
        _apply_redirects(doc, path, before)
        if mode in ("Lightweight", "Large Design Review") or speedpak or skip_hidden:
            _open_as(doc, mode, speedpak, skip_hidden)
        else:
            _clear_open_mode(doc)
        return doc
    import importlib
    ext = os.path.splitext(path)[1][1:]
    if ext.lower() in ("dxf", "dwg") and App.GuiUp and DXF_WIZARD:
        # fh254: SolidWorks' DXF/DWG Import wizard (drawing, or a part's 2D sketch / 3D curves; layers, units,
        # position on origin) in place of FreeCAD's DXF Import box; Cancel opens nothing
        from . import dxfimport
        return dxfimport.open_wizard(path)
    mods = App.getImportType(ext) or App.getImportType(ext.lower()) or []
    if ext.lower() == "amf" and not mods:
        mods = ["Mesh"]                 # tmfread reads it
    if not mods:
        raise RuntimeError(NO_READER.get(ext.lower(), "FreeCAD has no reader for .%s files") % ext)
    if ext.lower() in ("igs", "iges", "step", "stp", "brep", "brp"):
        # ImportGui can leave an IGES file's document empty; Part reads the shape then
        mods = list(mods) + ["Part"]
    if ext.lower() in MESH_READ and "Mesh" in mods:
        # fh186: an OBJ opens as a mesh body, as in SolidWorks, and is read in Options' mesh unit: where BIM's OBJ
        # reader was listed first (PC test: Block.obj came in 25.4 times too small) Mesh now reads it
        mods = ["Mesh"] + [m for m in mods if m != "Mesh"]
    error = None
    for name in dict.fromkeys(mods):
        before = set(App.listDocuments())
        got = error_here = None
        try:
            opener = importlib.import_module(name).open
            if name == "importFreeWorksCAD" and ext.lower() in ("sldprt", "sldasm"):
                got = opener(path, configuration=configuration)
            else:
                got = opener(path)
        except Exception as e:
            error = error_here = e
        if name == "importDXF" and _dxf_box_glitch(error_here) and not (set(App.listDocuments()) - before):
            # fh169: FreeCAD's DXF Import box now and then fails to build on the first DXF of a session
            # ("'QWidgetItem' object has no attribute ..."); a second try works: tried again once, unseen
            App.Console.PrintLog("FreeCAD: DXF Import box failed to build (%s); trying again\n" % error_here)
            got = error_here = None
            try:
                got = importlib.import_module(name).open(path)
            except Exception as e:
                error = error_here = e
        if name == "importFreeWorksCAD" and error_here is None and \
                got is getattr(importlib.import_module(name), "QUEUED", ()):
            # opennest r1: another file is opening; this one opens (and is named) when that one is done
            return None
        new = set(App.listDocuments()) - before
        if not new and name == "importDXF" and got is None and error_here is None:
            # fh166: Cancel in the DXF Import box: nothing is opened and nothing is said (it said the file could
            # not be read)
            return None
        if not new:
            continue
        # opennest r1: the document the reader returned (another may have opened meanwhile), else the new one
        try:
            mine = got.Name if isinstance(got, App.Document) else None
        except Exception:
            mine = None
        doc = App.getDocument(mine if mine in new else new.pop())
        if name == "importDXF":
            _close_import_step("DXF Post-processing")
        if not doc.Objects:
            App.closeDocument(doc.Name)
            continue
        if _read_nothing(doc):
            # open125 (Reviewer): an STL with no triangles opened as an empty "Unnamed" document, no word said
            App.closeDocument(doc.Name)
            kind = "triangles" if ext.lower() in MESH_READ else "shapes"
            raise RuntimeError("The file has no %s in it. It may be empty or damaged." % kind)
        doc.Label = os.path.splitext(os.path.basename(path))[0]
        doc.recompute()
        if ext.lower() in ("igs", "iges", "step", "stp"):
            _file_units(doc, path)          # imp144/fh236: Import > Unit (file or document template)
        if ext.lower() in ("igs", "iges"):
            from . import igeslook
            igeslook.show(path, doc)
        if ext.lower() in ("step", "stp"):
            try:
                from . import optionsextras4
                if not optionsextras4.keeps_structure():
                    if as_one_part(doc):
                        doc.recompute()
                elif as_assembly(doc):      # imp144: a STEP assembly opens as an assembly of its parts
                    _STEP_ASM.add(doc.Name)
                    doc.recompute()
            except Exception as error:
                App.Console.PrintWarning("FreeCAD: the STEP assembly is shown as it was read (%s)\n" % error)
        if App.GuiUp:
            viewpixel.fit_active()
        return doc
    raise RuntimeError(str(error or "nothing was read from the file"))


DXF_WIZARD = True       # fh254: False reads a DXF / DWG with FreeCAD's own DXF Import box


def _dxf_box_glitch(error):
    """fh169: the error FreeCAD's DXF Import box gives when it fails to build (upstream, intermittent)."""
    return isinstance(error, AttributeError) and "QWidgetItem" in str(error)


def _close_import_step(title):
    """fh167: FreeCAD's DXF reader leaves its "DXF Post-processing" undo step open after the file opened, so the
    first change made to the new part went into it. SolidWorks opens an imported file with no undo step."""
    try:
        active = App.getActiveTransaction()
        if active and active[0] == title:
            App.closeActiveTransaction()
    except Exception as _fw_err:
        _fw_log("saveas.py:import-step", _fw_err)


# sw158: files made by other CAD programs that FreeCAD cannot read, with what to do instead
_AS_STEP = "Save it as STEP (*.step) or IGES (*.igs) in the program that made it, then open that file here"
NO_READER = {
    "sldprt": "FreeCAD cannot read SOLIDWORKS part (.%s) files. " + _AS_STEP,
    "sldasm": "FreeCAD cannot read SOLIDWORKS assembly (.%s) files. Save the assembly as STEP (*.step) in the program that made "
              "it (one file with all its parts), then open that file here",
    "slddrw": "FreeCAD cannot read SOLIDWORKS drawing (.%s) files. Save the drawing as DXF (*.dxf) or PDF (*.pdf), and its model "
              "as STEP (*.step), in the program that made them; open the STEP file here, or the DXF with File > Open",
    "x_t": "FreeCAD cannot read Parasolid (.%s) files. " + _AS_STEP,
    "x_b": "FreeCAD cannot read Parasolid (.%s) files. " + _AS_STEP,
    "sat": "FreeCAD cannot read ACIS (.%s) files. " + _AS_STEP,
    "sab": "FreeCAD cannot read ACIS (.%s) files. " + _AS_STEP,
    "ipt": "FreeCAD cannot read .%s part files. " + _AS_STEP,
    "iam": "FreeCAD cannot read .%s assembly files. " + _AS_STEP,
    "catpart": "FreeCAD cannot read .%s part files. " + _AS_STEP,
    "f3d": "FreeCAD cannot read .%s files. " + _AS_STEP,
    "prt": "FreeCAD cannot read .%s part files. " + _AS_STEP,
    "par": "FreeCAD cannot read .%s part files. " + _AS_STEP,
}


MESH_READ = ("stl", "ast", "bms", "obj", "off", "ply", "3mf", "amf", "smf")

# imp144: the unit a STEP or IGES file was written in -> the document's unit system (unitspage.SYSTEMS / LENGTHS)
FILE_UNIT_SCHEMA = {"mm": 0, "cm": 4, "m": 1, "in": 3, "ft": 7}
IGES_UNIT_FLAGS = {1: "in", 2: "mm", 4: "ft", 6: "m", 10: "cm"}


def _iges_params(text):
    """The IGES Global section's parameters (strings in nH form read as they are)."""
    delim, end = ",", ";"
    if text.startswith("1H"):
        delim = text[2]
        rest = text[3:].lstrip(delim)
        if rest.startswith("1H"):
            end = rest[2]
    out, i, cur = [], 0, ""
    while i < len(text):
        m = re.match(r"\s*(\d+)H", text[i:])
        if m and not cur.strip():
            n = int(m.group(1))
            start = i + m.end()
            cur = text[start:start + n]
            i = start + n
            continue
        ch = text[i]
        if ch in (delim, end):
            out.append(cur.strip())
            cur = ""
            if ch == end:
                break
        else:
            cur += ch
        i += 1
    return out


def _step_unit(path):
    """The length unit of a STEP file. Its line can stand anywhere: FreeCAD writes it after the shape, so in a large
    file it is far from the start."""
    import mmap
    with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as text:
        def after(word):
            at = text.find(word)
            while at >= 0:
                yield re.sub(rb"\s+", b"", text[at + len(word):at + len(word) + 80]).upper()
                at = text.find(word, at + 1)
        for rest in after(b"CONVERSION_BASED_UNIT"):
            if rest.startswith((b"('INCH'", b"('FOOT'")):
                return "in" if rest.startswith(b"('INCH'") else "ft"
        units = [rest for rest in after(b"SI_UNIT")]
        for start, unit in ((b"(.MILLI.,.METRE.", "mm"), (b"(.CENTI.,.METRE.", "cm"), (b"($,.METRE.", "m")):
            if any(rest.startswith(start) for rest in units):
                return unit
    return None


def file_length_unit(path):
    """"in", "mm", "cm", "m" or "ft": the length unit a STEP or IGES file says it was written in, None when unknown."""
    ext = os.path.splitext(path)[1].lower()
    try:
        if ext in (".step", ".stp"):
            return _step_unit(path)
        with open(path, "r", errors="replace") as f:
            head = f.read(2000000)
    except (OSError, ValueError):
        return None
    lines = [ln[:72] for ln in head.splitlines() if len(ln) > 72 and ln[72] == "G"]
    params = _iges_params("".join(lines))
    try:
        return IGES_UNIT_FLAGS.get(int(float(params[13])))
    except (IndexError, ValueError):
        return None


def _file_units(doc, path):
    """The opened file's unit becomes the document's (SolidWorks' File specified unit): an inch STEP opens
    as an IPS document, a millimetre one as MMGS. fh236: Document template specified unit keeps the units the
    document got as a new document (the shapes stay their size)."""
    try:
        from . import optionspages
        if optionspages.import_unit() != "File specified unit":
            return
    except Exception as _fw_err:
        _fw_log("saveas.py:_file_units import_unit", _fw_err)
    unit = file_length_unit(path)
    schema = FILE_UNIT_SCHEMA.get(unit)
    if schema is None or not hasattr(doc, "UnitSystem"):
        return
    try:
        from . import unitspage
        if unitspage.length_unit(doc)[0] == unit:
            return
        doc.UnitSystem = doc.getEnumerationsOfProperty("UnitSystem")[schema]
        if App.ActiveDocument is doc:
            App.Units.setSchema(schema)
    except Exception as _fw_err:
        _fw_log("saveas.py:_file_units", _fw_err)


_CONTAINERS = ("App::LinkGroup", "App::Part")


def _kids(o):
    if o.TypeId == "App::LinkGroup":
        return list(o.ElementList)
    if o.TypeId == "App::Part":
        return [k for k in o.Group if not k.isDerivedFrom("App::Origin")]
    return []


def _painted(o):
    """The part behind the first component that has a color of its own: FreeCAD reads it as a compound of the part, with
    the color on the compound. None for anything else."""
    links = o.Links if o.TypeId == "Part::Compound2" else ()
    return links[0] if len(links) == 1 and links[0].isDerivedFrom("Part::Feature") else None


def _step_look(child):
    """The color that a component of an opened STEP file has of its own, else None."""
    if child.isDerivedFrom("App::Link"):
        return _own_look(child)
    looks = child.ViewObject.ShapeAppearance if child.ViewObject is not None and _painted(child) is not None else ()
    return looks[0] if len(looks) == 1 else None


def _step_tree(o, place):
    """[(kind, source, placement, child)] of a container's children: ("part", shape owner) or ("asm", container)."""
    out = []
    for k in _kids(o):
        if k.TypeId == "App::Link":
            target = k.getLinkedObject(True)
            pl = place.multiply(k.Placement)
            if getattr(k, "LinkTransform", False):
                pl = pl.multiply(target.Placement)
            if target.TypeId in _CONTAINERS:
                out.append(("asm", target, pl, k))
            elif hasattr(target, "Shape") and not target.Shape.isNull():
                out.append(("part", target, pl, k))
        elif k.TypeId in _CONTAINERS:
            out.append(("asm", k, place.multiply(k.Placement), k))
        elif k.isDerivedFrom("Part::Feature") and not k.Shape.isNull() and (k.Shape.Faces or k.Shape.Edges):
            src, pl = _painted(k), place.multiply(k.Placement)
            out.append(("part", src, pl.multiply(src.Placement), k) if src is not None else ("part", k, pl, k))
    return out


def _file_label(src):
    """The name a part has in the file. FreeCAD numbers a second "Bolt" Bolt001; "Screw M6x100" keeps its 100."""
    short = re.sub(r"\d{3}$", "", src.Label)
    return short if short != src.Label and src.Document.getObjectsByLabel(short) else src.Label


def _step_roots(doc):
    return [o for o in doc.Objects if o.TypeId in _CONTAINERS and not [p for p in o.InList if p.TypeId in _CONTAINERS]
            and not [p for p in o.InList if p.TypeId == "App::Link"]]


def _copy_look(src, dst):
    try:
        a, b = src.ViewObject, dst.ViewObject
        if a is None or b is None:
            return
        # (each of the older three gives every face one color, or one transparency, in FreeCAD 26.3)
        looks = ("ShapeAppearance",) if hasattr(a, "ShapeAppearance") else ("DiffuseColor", "ShapeColor", "Transparency")
        for prop in looks + ("LineColor",):
            if hasattr(a, prop) and hasattr(b, prop):
                try:
                    setattr(b, prop, getattr(a, prop))
                except Exception:
                    pass
    except Exception as _fw_err:
        _fw_log("saveas.py:_copy_look", _fw_err)


def as_assembly(doc):
    """imp144: an imported STEP assembly (FreeCAD reads it as groups of shapes) made SolidWorks' way: an assembly of
    its parts, each part (a Body, its shape the Imported1 feature) once however many times it is used, a component
    per instance where it sat (Plate<1>, Pin<1>, Pin<2>), a sub-assembly for each sub-assembly. The parts are kept in
    the assembly (virtual components); Save Part (in External File) gives a part its own file. False when the file
    holds a single part."""
    roots = _step_roots(doc)
    if len(roots) != 1:
        return False
    root = roots[0]
    tree = _step_tree(root, App.Placement())
    if len(tree) < 2 and not any(k == "asm" for k, _s, _p, _l in tree):
        return False
    from . import asmcore as ac, asminsert, linkmat
    old = [o.Name for o in doc.Objects]
    parts, subs = {}, {}

    def part_body(src):
        if src.Name in parts:
            return parts[src.Name]
        name = _file_label(src)
        if any(b.Label.split("^")[0] == name for b in parts.values()):
            name = src.Label
        feat = doc.addObject("Part::Feature", "Imported")
        shape = src.Shape.copy()
        shape.Placement = App.Placement()
        feat.Shape = shape
        feat.Label = "Imported%d" % (len(parts) + 1)     # SolidWorks' Imported1 (one document: Imported2...)
        body = doc.addObject("PartDesign::Body", "Body")
        body.BaseFeature = feat
        body.Label = "%s^%s" % (name, doc.Label)
        _copy_look(src, feat)
        _copy_look(src, body)
        for o in (feat, body):
            try:
                o.ViewObject.Visibility = False
            except Exception:
                pass
        parts[src.Name] = body
        return body

    def virtual(asm, link):
        if not hasattr(link, asminsert.VIRTUAL_PROP):
            link.addProperty("App::PropertyBool", asminsert.VIRTUAL_PROP, "FreeCAD", "Virtual component (kept in the assembly)")
            link.setEditorMode(asminsert.VIRTUAL_PROP, 2)
        setattr(link, asminsert.VIRTUAL_PROP, True)
        link.Label = asminsert._instance(asm, "[%s]" % link.LinkedObject.Label, link)

    def fill(asm, items):
        for kind, src, pl, child in items:
            if kind == "part":
                target = part_body(src)
            else:
                target = subs.get(src.Name)
                if target is None:
                    from . import asmcomp
                    target = asmcomp.virtual_assembly(doc)
                    name = _file_label(src)         # as the file calls it (Gearbox), not Assem1
                    if any(o.Label.split("^")[0] == name for o in list(parts.values()) + list(subs.values())):
                        name = src.Label
                    if name:
                        target.Label = "%s^%s" % (name, doc.Label)
                    subs[src.Name] = target
                    fill(target, _step_tree(src, App.Placement()))
            link = ac.insert(asm, target, pl)
            link.Placement = pl
            virtual(asm, link)
            look = _step_look(child)            # a component that has a color of its own in the file
            if look is not None and hasattr(link.ViewObject, "OverrideMaterial"):
                linkmat.put(link.ViewObject, look)
                link.ViewObject.OverrideMaterial = True

    top = ac.make_assembly(doc)
    fill(top, tree)
    for name in reversed(old):
        o = doc.getObject(name)
        if o is not None and o.TypeId in _CONTAINERS + ("App::Link",):
            doc.removeObject(name)
    for name in reversed(old):
        o = doc.getObject(name)
        if o is not None and not [p for p in o.InList if p.Document is doc]:
            doc.removeObject(name)
    return True


def as_one_part(doc):
    """Import > Enable 3D Interconnect off: the parts of a STEP assembly as bodies of one part, each where it sits.
    False when the file holds a single part."""
    old, found = [o.Name for o in doc.Objects], []

    def walk(items, place):
        for kind, src, pl, child in items:
            if kind == "part":
                found.append((src, place.multiply(pl), _step_look(child)))
            else:
                walk(_step_tree(src, App.Placement()), place.multiply(pl))

    for root in _step_roots(doc):
        walk(_step_tree(root, App.Placement()), App.Placement())
    if len(found) < 2:
        return False
    names = [_file_label(src) for src, _pl, _look in found]
    count, made = dict.fromkeys(names, 0), []
    for (src, place, look), name in zip(found, names):
        body = doc.addObject("Part::Feature", "Imported")
        shape = src.Shape.copy()
        shape.Placement = App.Placement()
        body.Shape = shape
        body.Placement = place
        count[name] += 1
        _copy_look(src, body)
        if look is not None and body.ViewObject is not None:
            body.ViewObject.ShapeAppearance = (look,)
        made.append((body, "%s-%d" % (name, count[name]) if names.count(name) > 1 else name))
    parts = {src.Name for src, _pl, _look in found}
    # the compound that holds a component's own color goes with its part, or it stays in the tree, empty
    parts |= {o.Name for o in doc.Objects if o.Name in old and _painted(o) is not None and o.Links[0].Name in parts}
    for held in (lambda o: o.TypeId in _CONTAINERS + ("App::Link",), lambda o: o.Name in parts):
        for name in reversed(old):
            o = doc.getObject(name)
            if o is not None and held(o):
                doc.removeObject(name)
    for body, label in made:            # last, when the names are free again
        body.Label = label
    return True


def _read_nothing(doc):
    """open125: True when an import made objects but no triangles or geometry in any of them."""
    for o in doc.Objects:
        m = getattr(o, "Mesh", None)
        if m is not None and getattr(m, "CountFacets", 0):
            return False
        sh = getattr(o, "Shape", None)
        if sh is not None and not sh.isNull() and (sh.Faces or sh.Edges or sh.Vertexes):
            return False
        if m is None and sh is None:
            return False                # something we do not judge (a sheet, a spreadsheet): keep it
    return True


def _links(doc):
    return [o for o in doc.Objects if o.TypeId in ("App::Link", "App::LinkGroup") or o.isDerivedFrom("App::LinkBaseExtension")]


def _open_as(doc, mode, speedpak, skip_hidden):
    """SolidWorks' Open modes on an opened assembly (rough matches on FreeCAD's documents)."""
    meta = dict(doc.Meta or {})
    if mode in ("Lightweight", "Large Design Review"):
        meta[OPEN_MODE] = mode
    if skip_hidden:
        # hidden when saved: suppressed, so they are not loaded into the recompute
        names = []
        for o in _links(doc):
            try:
                if o.ViewObject is not None and not o.ViewObject.Visibility:
                    o.purgeTouched()                 # left as saved: no recompute, no load of its shape
                    names.append(o.Name)
            except Exception as _fw_err:
                _fw_log("saveas.py:1644", _fw_err)
        meta["SWOpenSkippedHidden"] = ",".join(names)
    if speedpak:
        names = []
        for o in _links(doc):
            try:
                target = getattr(o, "LinkedObject", None)
                if target is not None and target.TypeId == "Assembly::AssemblyObject":
                    o.ViewObject.Selectable = False
                    names.append(o.Name)
            except Exception as _fw_err:
                _fw_log("saveas.py:1655", _fw_err)
        meta["SWOpenSpeedpak"] = ",".join(names)
    doc.Meta = meta
    if mode == "Large Design Review":
        # view only: no edit of anything, no recompute (SolidWorks' LDR)
        for o in doc.Objects:
            for prop in o.PropertiesList:
                try:
                    o.setPropertyStatus(prop, "ReadOnly")
                except Exception as _fw_err:
                    _fw_log("saveas.py:1665", _fw_err)
    if mode in ("Lightweight", "Large Design Review"):
        try:
            for o in doc.Objects:
                o.purgeTouched()
        except Exception as _fw_err:
            _fw_log("saveas.py:1671", _fw_err)


def _clear_open_mode(doc):
    """fh270: the mode a document was last opened in is kept in its Meta, so it was saved with it: opened again
    Resolved it still said Lightweight. Taken out, without marking the document changed."""
    try:
        meta = dict(doc.Meta or {})
        if OPEN_MODE not in meta:
            return
        meta.pop(OPEN_MODE, None)
        doc.Meta = meta
        if App.GuiUp:
            import FreeCADGui
            FreeCADGui.getDocument(doc.Name).Modified = False
    except Exception as _fw_err:
        _fw_log("saveas.py:clear-open-mode", _fw_err)


def open_mode(doc=None):
    """The mode a document was opened in: '', 'Lightweight' or 'Large Design Review'."""
    doc = doc or App.ActiveDocument
    try:
        mode = dict(doc.Meta or {}).get(OPEN_MODE, "") if doc is not None else ""
    except Exception:
        mode = ""
    if not mode and doc is not None:
        try:
            from . import asmldr        # the Open dialog's assembly modes are asmldr's now: it knows a review
            if asmldr.is_ldr(doc):
                mode = "Large Design Review"
        except Exception as error:
            App.Console.PrintLog("Open mode: review state not read: %s\n" % error)
    return mode


def open_files(paths_=None, mode="Resolved", speedpak=False, skip_hidden=False, configuration=None,
               display_state=None, read_only=False):
    if paths_ is None:
        box = open_dialog()
        if not box.exec():
            return []
        paths_ = box.selectedFiles()
        if getattr(box, "previous_version", None):
            paths_ = [_version_copy(box.previous_version)]      # extapps90: Show previous versions
        mode = box.mode.currentText()
        speedpak = box.speedpak.isEnabled() and box.speedpak.isChecked()
        skip_hidden = box.skip_hidden.isEnabled() and box.skip_hidden.isChecked()
        configuration, display_state = _picked_choices(box, paths_)
        read_only = bool(box.read_only)
    out, failed = [], []
    for p in paths_:
        try:
            out.append(open_file(p, mode, speedpak, skip_hidden, configuration, display_state, read_only))
        except Exception as error:
            failed.append((p, _open_error_text(error)))
            App.Console.PrintError("FreeCAD: %s not opened: %s\n" % (p, error))
    if failed:
        _tell_not_opened(failed)
    return out


def _open_error_text(error):
    """save114: the reason a file did not open, in words (FreeCAD's own text without its exception wrapping)."""
    text = str(error).strip()
    text = re.sub(r"^(FreeCAD exception thrown|<Exception>)\s*", "", text).strip(" ()")
    if not text:
        text = "FreeCAD could not read it."
    elif "Cannot open STEP file" in text or "Cannot open IGES file" in text or "nothing was read" in text:
        text = "FreeCAD could not read anything from it. The file may be damaged or of another type."
    return text if text.endswith(".") else text + "."


def _tell_not_opened(failed):
    """save114: SolidWorks says when a file cannot be opened (before, only the Report view did, so a tester saw
    nothing happen)."""
    seen = set()
    failed = [(p, why) for p, why in failed
              if os.path.normcase(os.path.abspath(p)) not in seen and not seen.add(os.path.normcase(os.path.abspath(p)))]
    lines = ["%s could not be opened. %s" % (os.path.basename(p), why) for p, why in failed]
    try:
        QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "Open", "\n\n".join(lines))
    except Exception as _fw_err:
        _fw_log("saveas.py:not-opened", _fw_err)


EXPORT_TYPE = "LastExportType"      # param: the Save as type the Export button last wrote (its name before " (")


def _export_label(types):
    """Export's first type: the one last exported to, else STL (SolidWorks' usual export), else the first
    type that is not FreeCAD's own document."""
    want = _fw_params().GetString(EXPORT_TYPE, "STL")
    for t in types:
        if t[0].partition(" (")[0] == want:
            return t[0]
    for writer in ("stl", "pdf"):       # a drawing has no STL
        for t in types:
            if t[2] == writer:
                return t[0]
    return next((t[0] for t in types if t[2] not in ("native",) and t[2] not in TEMPLATE_WRITERS), types[0][0])


def _preset_export(box, types):
    """Export opens Save As set to export: the last export type and Save as copy and continue, so the model
    stays bound to its own file. The whole part or assembly is written; nothing has to be picked first.
    The document's own types and templates are left to Save As."""
    exports = [t for t in types if t[2] not in ("native", "detached", "asmpart") and t[2] not in TEMPLATE_WRITERS]
    if exports:
        types = exports
        box.setNameFilters([t[0] for t in types])
    label = _export_label(types)
    box.selectNameFilter(label)
    try:
        box.filterSelected.emit(label)
    except Exception as error:
        _fw_log("saveas.py:export preset", error)
    box.save_continue.setChecked(True)


def _remember_export(label, types):
    entry = next((t for t in types if t[0] == label), None)
    if entry is not None and entry[2] != "native" and entry[2] not in TEMPLATE_WRITERS:
        _fw_params().SetString(EXPORT_TYPE, label.partition(" (")[0])


class ExportCommand:
    """File > Export / the Export button: FreeCAD's own Export wrote only the objects picked first ("Select
    the objects to export") in its own box. SolidWorks exports the whole part or assembly from Save As, so
    Export opens Save As set to the last export type (STL first) and Save as copy and continue."""
    def GetResources(self):
        return {"MenuText": "Export...", "Pixmap": "document-save-as",
                "ToolTip": "Saves the whole part, assembly or drawing as another file type (STL, STEP, IGES...).",
                "CmdType": "ForEdit"}

    def Activated(self):
        doc = App.ActiveDocument
        if doc is None:
            return
        source = doc.FileName

        def run():
            try:
                from . import scratchdoc
                if App.ActiveDocument is not doc or not scratchdoc.is_open(doc) or doc.FileName != source:
                    App.Console.PrintWarning("FreeCAD: the document changed. Choose Export again.\n")
                    return
                save_as(doc, export=True)
            except Exception as error:
                _fw_log("saveas.py:ExportCommand", error)
                App.Console.PrintError("FreeCAD: Export: %s\n" % error)

        QtCore.QTimer.singleShot(0, run)

    def IsActive(self):
        return App.ActiveDocument is not None


class SaveAsCommand:
    def GetResources(self):
        return {"MenuText": "Save As...", "Pixmap": "document-save-as",
                "ToolTip": "Saves a copy under another name or file type.",
                "CmdType": "ForEdit"}       # extapps77: also while a sketch is open, as SolidWorks

    def Activated(self):
        # Menus defer the dialog until the action returns. A tab change in
        # between must never redirect this request to another document.
        doc = App.ActiveDocument
        if doc is None:
            return
        source = doc.FileName

        def run():
            try:
                from . import scratchdoc
                if (App.ActiveDocument is not doc or not scratchdoc.is_open(doc)
                        or doc.FileName != source):
                    App.Console.PrintWarning("FreeCAD: the document changed. Choose Save As again.\n")
                    return
                pending = _unconfirmed(doc)
                if scratchdoc.pending_first_save(doc) or (pending and pending.holding):
                    # Use the same holding-file checks, copy semantics and
                    # drawing link updates as Save, Save All and Close.
                    from . import drawings
                    drawings.save_as_first(doc)
                else:
                    save_as(doc)
            except Exception as error:
                _fw_log("saveas.py:SaveAsCommand", error)
                App.Console.PrintError("FreeCAD: Save As: %s\n" % error)

        QtCore.QTimer.singleShot(0, run)

    def IsActive(self):
        return App.ActiveDocument is not None


class OpenCommand:
    def GetResources(self):
        return {"MenuText": "Open...", "Pixmap": "document-open",
                "ToolTip": "Opens a saved file (Ctrl+O).", "CmdType": "ForEdit"}     # extapps77

    def Activated(self):
        QtCore.QTimer.singleShot(0, open_files)

    def IsActive(self):
        return True


# ---------------------------------------------------------------- SolidWorks 2026 smart save prompts
# Changes that only change how an assembly looks (hide / show, appearances, colours, transparency, display mode,
# reference geometry shown or not) do not mark the top assembly as changed, so closing it asks nothing. They are
# still written by the next Save. A real change (a mate, a component moved, a feature) marks it as before.
COSMETIC = {"Visibility", "ShapeAppearance", "ShapeColor", "DiffuseColor", "Transparency", "LineColor",
            "PointColor", "LineWidth", "PointSize", "DisplayMode", "DrawStyle", "SelectionStyle", "ShowInTree",
            "OverrideMaterial", "ColoredParts", "OnTopWhenSelected", "ShapeMaterial", "MaterialList",
            "OverrideMaterialList", "OverrideColorList", "ColoredElements", "LinkVisibility", "VisibilityList"}
SMART_SAVE = "SmartSavePrompts"         # param, default on (SolidWorks 2026)


_ASM = {}       # document name: holds an assembly (cached: read on every property change)
_LATER = {}     # one pending appearance notification per live document
_CLEAN_OWNER = {}   # name -> owner, file and metadata at last confirmed clean state


def _is_assembly(doc):
    try:
        got = _ASM.get(doc.Name)
        if got is None:
            got = _ASM[doc.Name] = any(o.TypeId == "Assembly::AssemblyObject" for o in doc.Objects)
        return got
    except Exception:
        return False


class _SmartSave(object):
    """Keeps an assembly unmarked while its only changes since it was opened or saved are cosmetic."""
    dirty = set()          # documents with a real change since their last save / open

    def _on(self):
        return paths.params().GetBool(SMART_SAVE, True)

    # App side
    def slotChangedDocument(self, doc, prop=None, *_):
        # Document comments, units and configuration Meta can change without
        # an individual object notification or an additional Undo step.
        try:
            name = doc.Name
            _SmartSave.dirty.add(name)
            owner = _CLEAN_OWNER.get(name)
            if (prop in ("Comment", "Meta") and owner and owner[0] is doc
                    and owner[1] == doc.FileName and not getattr(doc, "Restoring", False)
                    and _is_assembly(doc)):
                from .cleanopen import metadata_stamp
                if metadata_stamp(doc) != owner[2]:
                    gui = Gui.getDocument(name)
                    if gui is not None and not gui.Modified:
                        gui.Modified = True
        except Exception as error:
            _fw_log("saveas.py:document change", error)

    slotRelabelDocument = slotUndoDocument = slotRedoDocument = slotChangedDocument

    def slotChangedObject(self, obj, prop):
        # Constructors send changes before an object is safe to enumerate.
        # Record real edits immediately so a pending cosmetic event cannot
        # mark the assembly clean before its geometry change is processed.
        if prop.startswith("_") and prop not in COSMETIC:
            return
        try:
            doc = obj.Document
            name = doc.Name
        except Exception:
            return
        if prop not in COSMETIC:
            _SmartSave.dirty.add(name)
            return
        if name in _SmartSave.dirty:
            return
        if not _LATER:
            QtCore.QTimer.singleShot(0, self._sort_later)
        _LATER[name] = doc

    def _sort_later(self):
        got = list(_LATER.items())
        _LATER.clear()
        if not self._on():
            return
        for name, owner in got:
            try:
                if App.listDocuments().get(name) is owner and name not in _SmartSave.dirty:
                    self.cosmetic(owner)
            except Exception as _fw_err:
                _fw_log("saveas.py:1790", _fw_err)

    def slotCreatedObject(self, obj):
        try:
            _ASM.pop(obj.Document.Name, None)
            _SmartSave.dirty.add(obj.Document.Name)
        except Exception as _fw_err:
            _fw_log("saveas.py:1797", _fw_err)

    def slotDeletedObject(self, obj):
        self.slotCreatedObject(obj)

    def slotFinishSaveDocument(self, doc, _name=None):
        # Recovery and saveCopy can also send this signal. A copy cannot
        # make the open assembly eligible for cosmetic clean-up.
        try:
            if not _name or not _bound_to_file(doc, _name):
                if (_name and doc.FileName and os.path.isfile(_name) and not _whole(_name)
                        and os.path.normcase(os.path.abspath(_name)) == os.path.normcase(os.path.abspath(doc.FileName))):
                    from . import restorehook       # after FreeCAD has marked it as saved
                    restorehook.later_in_document(doc, 0, lambda _: _still_unsaved(doc))
                return
            from . import restorehook
            restorehook.later_in_document(doc, 0, lambda _: _opened_clean(doc))
        except Exception as error:
            _fw_log("saveas.py:smart save", error)

    def slotFinishRestoreDocument(self, doc):
        from . import restorehook
        restorehook.later_in_document(doc, 0, lambda _: _opened_clean(doc))

    def slotDeletedDocument(self, doc):
        row = _REFERENCE_RETRIES.get(doc.Name)
        if row and row[0] is doc:
            _REFERENCE_RETRIES.pop(doc.Name, None)
        _SmartSave.dirty.discard(doc.Name)
        _ASM.pop(doc.Name, None)
        _LATER.pop(doc.Name, None)
        _CLEAN_OWNER.pop(doc.Name, None)

    # Gui side: a view provider's cosmetic property
    def slotChangedObjectGui(self, vp, prop):
        if prop not in COSMETIC or not self._on():
            return
        # the view provider is not read here: view providers send these while they are still being built,
        # and reading their object then crashes FreeCAD; the change is the active document's
        QtCore.QTimer.singleShot(0, self._cosmetic_active)

    def sweep(self):
        """Open assemblies marked changed although nothing but their looks changed: unmarked."""
        if not _ASM or not self._on():
            return
        live = None
        for name in list(_ASM):
            try:
                if not _ASM.get(name) or name in _SmartSave.dirty:
                    continue
                if live is None:
                    live = App.listDocuments()
                doc = live.get(name)
                if doc is not None and self._eligible(doc):
                    g = Gui.getDocument(name)
                    if g is not None and g.Modified:
                        self.cosmetic(doc)
            except Exception as _fw_err:
                _fw_log("saveas.py:1831", _fw_err)

    def _cosmetic_active(self):
        try:
            doc = App.ActiveDocument
            if doc is not None:
                self.cosmetic(doc)
        except Exception as _fw_err:
            _fw_log("saveas.py:1839", _fw_err)

    @staticmethod
    def _eligible(doc):
        name = doc.Name
        owner = _CLEAN_OWNER.get(name)
        return (name not in _SmartSave.dirty and owner is not None and owner[0] is doc
                and bool(owner[1]) and owner[1] == doc.FileName
                and not getattr(doc, "Partial", False) and not getattr(doc, "Restoring", False)
                and not getattr(doc, "Recomputing", False) and not getattr(doc, "HasPendingTransaction", False))

    def cosmetic(self, doc):
        if not self._eligible(doc) or not _is_assembly(doc):
            return
        name = doc.Name

        def clear():
            try:
                if not self._on() or App.listDocuments().get(name) is not doc or not self._eligible(doc):
                    return
                from . import scratchdoc
                if scratchdoc.pending_save(doc):
                    _SmartSave.dirty.add(name)
                    return
                g = Gui.getDocument(name)
                if g is not None and g.Modified:
                    # A visibility change can be followed by a document-only
                    # edit before the deferred callback or the next sweep.
                    from .cleanopen import metadata_stamp
                    if metadata_stamp(doc) != _CLEAN_OWNER[name][2]:
                        _SmartSave.dirty.add(name)
                        return
                    g.Modified = False
            except Exception as _fw_err:
                _fw_log("saveas.py:1854", _fw_err)
        clear()
        QtCore.QTimer.singleShot(0, clear)


class _SmartSaveGui(object):
    def __init__(self, owner):
        self.owner = owner

    def slotChangedObject(self, vp, prop):
        self.owner.slotChangedObjectGui(vp, prop)


_SMART = []


def _still_unsaved(doc):
    """The save of this document was cut off: Close must ask."""
    name = doc.Name
    _SmartSave.dirty.add(name)
    App.Console.PrintError("%s was not written to its end. Save it in another folder before closing.\n" % doc.Label)
    gui = Gui.getDocument(name) if App.GuiUp else None
    if gui is not None:
        gui.Modified = True


def _opened_clean(doc):
    """A later edit can arrive before either the save or restore callback."""
    try:
        name = doc.Name
        if App.listDocuments().get(name) is doc and doc.FileName:
            from . import scratchdoc
            if scratchdoc.pending_save(doc):
                _SmartSave.dirty.add(name)
                return
            gui = Gui.getDocument(name)
            if (gui is not None and not gui.Modified and not getattr(doc, "HasPendingTransaction", False)
                    and not getattr(doc, "Partial", False) and not getattr(doc, "Restoring", False)):
                from .cleanopen import metadata_stamp
                stamp = metadata_stamp(doc)
                if stamp is None:
                    _CLEAN_OWNER.pop(name, None)
                    _SmartSave.dirty.add(name)
                    return
                _CLEAN_OWNER[name] = (doc, doc.FileName, stamp)
                _SmartSave.dirty.discard(name)
    except Exception as error:
        _fw_log("saveas.py:smart clean", error)


# ---------------------------------------------------------------- dmg151: a damaged file opens read-only
_OBJECT = re.compile(r'<Object\s+type="[^"]*"\s+name="([^"]+)"')
_LISTED_FILE = re.compile(rb'<(\w+)\b[^>]*?\sfile="([^"]+)"')   # <Part ... file="Pad.Shape.brp"/>, element maps, included files


def zip_names(z):
    """dmgbrep r2: the zip's entry names as FreeCAD wrote them. FreeCAD writes UTF-8 names without the zip UTF-8 flag
    (0x800), so zipfile reads them as cp437 ("cafe\u0301" -> mojibake); turn those back into UTF-8 (review D3)."""
    out = set()
    for info in z.infolist():
        name = info.filename
        if not info.flag_bits & 0x800:
            try:
                name = name.encode("cp437").decode("utf-8")
            except UnicodeError:
                pass
        out.add(name)
    return out


def missing_entries(names, xml):
    """dmgbrep: the files Document.xml names (shapes, element maps, included files) that the zip does not hold,
    sorted. names = zip_names(z). A regex over the bytes already read plus the zip's name list: no parse, no extra
    file read (~5 ms average over 46 FreeCAD example files).
    r2 (review D1-D3): <XLink*> file="..." names ANOTHER document (a link to another file), never a zip entry: skipped;
    attribute values are XML-escaped ("a &amp; b.txt"): unescaped before comparing; zip names fixed by zip_names()."""
    from xml.sax.saxutils import unescape
    have = set(names)
    want = set()
    for tag, value in _LISTED_FILE.findall(xml):
        if tag.startswith(b"XLink"):
            continue
        want.add(unescape(value.decode("utf-8", "replace"), {"&quot;": '"', "&apos;": "'"}))
    return sorted(want - have)


def _missing_text(missing):
    shown = ", ".join(missing[:4]) + (", ..." if len(missing) > 4 else "")
    return ("%d of its saved shape files %s missing (%s)" % (len(missing), "is" if len(missing) == 1 else "are", shown)
            if any(m.lower().endswith((".brp", ".brep")) for m in missing)
            else "%d of the files it lists %s missing (%s)" % (len(missing), "is" if len(missing) == 1 else "are", shown))


def damage(path):
    """How much of a FreeCAD file can be read: (expected objects, why) with why "" when the file is whole.
    expected 0: there is nothing to read (no Document.xml). A Document.xml that does not parse (cut off,
    garbled) gives the objects its list still names."""
    import zipfile
    import xml.etree.ElementTree as ET
    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            if "Document.xml" not in names:
                return 0, "it has no Document.xml"
            xml = z.read("Document.xml")
            names = zip_names(z)
    except Exception as error:
        return 0, "it could not be read (%s)" % error
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        text = xml.decode("utf-8", "replace")
        named = len(set(_OBJECT.findall(text)))
        listed = re.search(r'<Objects\s+Count="(\d+)"', text)      # the count comes before the list
        return max(named, int(listed.group(1)) if listed else 0, 1), "its Document.xml is cut off or damaged"
    objects = root.find("Objects")
    # dmgbrep: Document.xml whole, but a shape file it names is not in the zip (FreeCAD then reads every object and
    # shows the shape empty or rebuilds it, with only a Report view line): damaged, like a cut-off file
    missing = missing_entries(names, xml)
    if objects is None:
        return 0, (_missing_text(missing) if missing else "")
    try:
        count = int(objects.get("Count", "0"))
    except ValueError:
        count = len(objects.findall("Object"))
    return count, (_missing_text(missing) if missing else "")


def _quick_whole(path):
    """speed053l: the object count of a whole Document.xml, without building its tree (ElementTree built ~50 ms
    of tree per open of a 41-object part just to read one count); None when it is not whole: then damage()
    decides. Whole = every file it names is in the zip, it ends with </Document>, and expat, with no handlers,
    reads it to the end: the same well-formedness test ElementTree makes (both are expat), so a file garbled in
    the middle that FreeCAD still reads (FreeCAD 1.1.4 skips the junk) is caught as before (053l r2; damaged-file
    gate rows docxml_garbled*)."""
    import zipfile
    from xml.parsers import expat
    try:
        with zipfile.ZipFile(path) as z:
            data = z.read("Document.xml")       # zipfile checks the entry's CRC
            if missing_entries(zip_names(z), data):
                return None         # dmgbrep: a listed shape file is missing: damage() decides and says so
        if not data.rstrip().endswith(b"</Document>"):
            return None
        expat.ParserCreate().Parse(data, True)  # raises ExpatError where ElementTree raises ParseError
        listed = re.search(rb'<Objects\s+Count="(\d+)"', data)
        return int(listed.group(1)) if listed else None
    except Exception:
        return None


def listed_objects(path):
    """[(name, type)] of the objects a whole Document.xml lists; [] when it cannot be read."""
    import zipfile
    import xml.etree.ElementTree as ET
    try:
        with zipfile.ZipFile(path) as z:
            root = ET.fromstring(z.read("Document.xml"))
        return [(o.get("name"), o.get("type", "")) for o in root.find("Objects").findall("Object")]
    except Exception:
        return []


def missing_modules(doc, path):
    """{module: [object names]} for the objects the file lists that FreeCAD could not make because their
    type's module (a workbench: Fem::..., Path::..., an add-on's) is not there."""
    out = {}
    for name, kind in listed_objects(path):
        if not name or doc.getObject(name) is not None:
            continue
        module = kind.split("::")[0] if "::" in kind else (kind or "?")
        out.setdefault(module, []).append(name)
    if any(_module_loads(m) for m in out):
        return {}           # a module that is here: those objects failed for another reason (the file is damaged)
    return out


def damaged_text(doc, expected, why, read):
    name = os.path.basename(doc.FileName) if doc.FileName else doc.Label
    what = "FreeCAD read %d of its %d items" % (read, expected) if expected and read < expected else "FreeCAD could not read all of it"
    return ("%s is damaged: %s, %s.\n\nIt was opened read-only so that Save cannot write over the file. "
            "Use File > Save As to keep what was read under a new name." % (name, why or "items are missing", what))


DAMAGED = []        # (document name, text) of the files opened read-only as damaged (checks read it)
_READ_FROM = {}     # dmg153: document name -> the file it is being read from (FileName when it was created)
_DELETED = {}       # document name -> items deleted between reading the file and the check (a macro is that quick)


class _ReadFrom:
    """The file a document is read from. A recovered document (Document Recovery) is read from its recovery copy
    and then given the original's file name: judged against the original, the work done since its last save
    (objects deleted) looked like objects that failed to load, and it opened read-only as damaged."""

    def slotCreatedDocument(self, doc):
        try:
            _READ_FROM[doc.Name] = ""
        except Exception as _fw_err:
            _fw_log("saveas.py:read-from", _fw_err)

    def slotChangedDocument(self, doc, prop):
        # the first file name a new document gets is the file it is read from (set before its objects are read)
        if prop == "FileName":
            try:
                if _READ_FROM.get(doc.Name) == "":
                    _READ_FROM[doc.Name] = doc.FileName or ""
            except Exception as _fw_err:
                _fw_log("saveas.py:read-from name", _fw_err)

    def slotDeletedObject(self, obj):
        try:
            name = obj.Document.Name
            if _READ_FROM.get(name):
                _DELETED[name] = _DELETED.get(name, 0) + 1
        except Exception as _fw_err:
            _fw_log("saveas.py:read-from deleted", _fw_err)

    def slotDeletedDocument(self, doc):
        _READ_FROM.pop(getattr(doc, "Name", ""), None)
        _DELETED.pop(getattr(doc, "Name", ""), None)


def _module_loads(module):
    """The module of an object type (Part, Fem, an add-on's) can be loaded here."""
    if not module or module == "?":
        return False
    try:
        __import__(module)
        return True
    except Exception:
        return False


def _quick_open_on():
    """Mod/FreeWorks QuickOpenCheck (default on): skip the full Document.xml parse for a whole file."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("QuickOpenCheck", True)
    except Exception:
        return True


def _opened_damaged(doc):
    """SolidWorks refuses a corrupt file and says so. FreeCAD opened a .FCStd whose Document.xml was missing or
    cut off as an empty or partial part with only a Report view line, and Save then wrote that over the whole
    file. Such a document now says it is damaged and is read-only: Save, Save All and the close prompt do not
    write over it; Save As keeps what was read. The file itself is not touched."""
    path = _READ_FROM.pop(doc.Name, "") or getattr(doc, "FileName", "") or ""
    read = len(doc.Objects) + _DELETED.pop(doc.Name, 0)
    if not path.lower().endswith(".fcstd") or not os.path.isfile(path):
        return
    partial = bool(getattr(doc, "Partial", False))
    quick = _quick_whole(path) if _quick_open_on() else None
    if quick is not None and (read >= quick or partial):
        _opened_newer(doc, path)        # the usual case: whole file, everything read
        return
    expected, why = damage(path)
    # fh186: a part a drawing or assembly needs is loaded only in part (FreeCAD's partial loading: only the
    # objects it links to), so fewer items than the file has is not damage; SolidWorks opens it quietly
    partial = bool(getattr(doc, "Partial", False))
    if not why and (read >= expected or partial):
        _opened_newer(doc, path)
        return
    wb = missing_modules(doc, path) if not why else {}
    if not why:
        why = "items are missing"
    try:
        from . import filecmds
        filecmds.set_read_only(doc, True, protect=True)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: %s could not be made read-only: %s\n" % (doc.Label, error))
    text = workbench_text(doc, wb) if wb else damaged_text(doc, expected, why, read)
    DAMAGED.append((doc.Name, text))
    del DAMAGED[:-10]
    App.Console.PrintWarning("FreeCAD: %s\n" % text.replace("\n\n", " "))
    QtCore.QTimer.singleShot(0, lambda: _tell_damaged(text))


def workbench_text(doc, missing):
    """The file is whole, but some of its objects need a workbench FreeCAD does not have: say which."""
    name = os.path.basename(doc.FileName) if doc.FileName else doc.Label
    parts = ["the %s workbench (%s)" % (m, ", ".join(n[:6]) + (", ..." if len(n) > 6 else "")) for m, n in sorted(missing.items())]
    return ("%s is not damaged, but it uses objects from %s, which is not installed or did not load, so FreeCAD "
            "could not open those objects.\n\nIt was opened read-only so that Save cannot drop them from the file. "
            "Install the workbench (Tools > Add-Ins..., then Addon Manager...) and open the file again, or use File > Save As to keep "
            "the rest under a new name." % (name, " and ".join(parts)))


def _tell_damaged(text):
    try:
        QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "Open", text)
    except Exception as _fw_err:
        _fw_log("saveas.py:damaged", _fw_err)


# ---------------------------------------------------------------- drop155: files dropped on the window
DROP_OPENS = {"fcstd", "step", "stp", "igs", "iges", "brep", "brp", "stl", "obj", "off", "ply", "3mf", "amf"}


def _dropped(event):
    """The local files of a drag, when every one is a file File > Open reads; else []."""
    try:
        mime = event.mimeData()
        if mime is None or not mime.hasUrls():
            return []
        paths_ = [u.toLocalFile() for u in mime.urls()]
    except Exception:
        return []
    if not paths_ or not all(p and os.path.splitext(p)[1][1:].lower() in DROP_OPENS for p in paths_):
        return []
    return paths_


def _over_documents(widget):
    """The drop lands on the main window or on a document's window (graphics area, drawing sheet), not on a
    panel with its own drop (Task Pane, Design Library, FeatureManager tree)."""
    try:
        main = Gui.getMainWindow()
        w = widget
        while w is not None:
            if isinstance(w, QtWidgets.QDockWidget):
                return False
            if isinstance(w, QtWidgets.QMdiArea) or w is main:
                return True
            w = w.parentWidget()
    except Exception as _fw_err:
        _fw_log("saveas.py:drop where", _fw_err)
    return False


def _assembly_active():
    try:
        from . import asmcore
        doc = App.ActiveDocument
        return doc is not None and asmcore.assembly_of(doc) is not None
    except Exception:
        return False


class _DropOpens(QtCore.QObject):
    """SolidWorks opens a file dropped on its window as a document of its own (a STEP, IGES or STL is imported
    into a new part named after the file). FreeCAD's own drop showed its STEP Import Settings box, read an
    IGES into nothing and opened an STL as "Unnamed", none of them the way File > Open does (units, a STEP
    assembly as an assembly). Dropped files now go through File > Open. Over an open assembly the drop is left
    to the assembly (components are dropped into it)."""

    def eventFilter(self, obj, event):
        try:
            t = event.type()
            if t not in (QtCore.QEvent.DragEnter, QtCore.QEvent.DragMove, QtCore.QEvent.Drop):
                return False
            if not isinstance(obj, QtWidgets.QWidget) or not _over_documents(obj):
                return False
            paths_ = _dropped(event)
            if not paths_:
                return False
            if _assembly_active() and all(os.path.splitext(p)[1][1:].lower() in DROP_COMPONENTS for p in paths_):
                # fh223: SolidWorks inserts a part or assembly dragged from Explorer into an assembly window
                # as a component where it is dropped; FreeCAD opened it as a document of its own (and put a
                # dropped mesh into the assembly as a loose object: a mesh still opens as its own document)
                event.setDropAction(QtCore.Qt.CopyAction)
                event.accept()
                if t == QtCore.QEvent.Drop:
                    pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
                    QtCore.QTimer.singleShot(0, lambda p=list(paths_), w=obj, q=pos: _drop_components(p, w, q))
                return True
            event.setDropAction(QtCore.Qt.CopyAction)
            event.accept()
            if t == QtCore.QEvent.Drop:
                QtCore.QTimer.singleShot(0, lambda p=list(paths_): open_files(p))
            return True
        except Exception as _fw_err:
            _fw_log("saveas.py:drop", _fw_err)
            return False


DROP_COMPONENTS = {"fcstd", "step", "stp", "igs", "iges", "brep", "brp"}


def _drop_components(paths_, widget, pos):
    """Each dropped file a component of the active assembly, at the point under the drop (the next ones
    beside it, as several files dragged together in SolidWorks)."""
    from . import designlib
    doc = App.ActiveDocument
    point = None
    try:
        if widget.inherits("QOpenGLWidget"):
            _pick, point = designlib.drop_target(widget, pos)
    except Exception as _fw_err:
        _fw_log("saveas.py:drop point", _fw_err)
    for i, p in enumerate(paths_):
        try:
            at = App.Vector(point) + App.Vector(20.0 * i, 0, 0) if point is not None else None
            designlib.insert(p, doc, point=at, pm=False)
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: %s: %s\n" % (os.path.basename(p), error))
        finally:
            # the part opened hidden for the link became the active document: the assembly stays in front
            try:
                if doc is not None and App.ActiveDocument is not doc:
                    App.setActiveDocument(doc.Name)
                    Gui.ActiveDocument = Gui.getDocument(doc.Name)
            except Exception as _fw_err:
                _fw_log("saveas.py:drop active", _fw_err)


_DROP = []


def install_drop():
    if _DROP:
        return _DROP[0]
    app = QtWidgets.QApplication.instance()
    if app is None:
        return None
    f = _DropOpens(app)
    if not _shared_drop(f):
        app.installEventFilter(f)
    _DROP.append(f)
    return f


def _shared_drop(f):
    """speed053b: file drops ride on the add-on's one application filter (events.py) instead of a QApplication filter
    of their own, which every Qt event in FreeCAD went through (see pmkeys._shared_filter). Drag and drop events only.
    Switch: Mod/FreeWorks SharedEventFilters (default on). True when registered there."""
    try:
        if not App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("SharedEventFilters", True):
            return False
        from . import events
        events.register("saveas.dropopens", (QtCore.QEvent.DragEnter, QtCore.QEvent.DragMove, QtCore.QEvent.Drop),
                        f.eventFilter, first=True)
        return True
    except Exception as _fw_err:
        _fw_log("saveas.py:shared drop", _fw_err)
        return False


def install_smart_save():
    if _SMART:
        return _SMART[0]
    o = _SmartSave()
    App.addDocumentObserver(o)
    try:        # an opened file starts with no real change (FreeCAD 1.1 never sends slotFinishRestoreDocument)
        from . import restorehook
        restorehook.on_restored(_opened_clean, delay=100)
        restorehook.on_restored(_opened_damaged)
        App.addDocumentObserver(_ReadFrom())
    except Exception as _fw_err:
        _fw_log("saveas.py:restorehook", _fw_err)
    # The view side (an appearance, a display mode): no Gui document observer. One that takes
    # slotChangedObject is handed every view provider while it is being built, and a FEM mesh's then
    # fails to build ("Cannot add static property"): FreeCAD's own FEM workbench broke. Instead, an
    # assembly marked changed with no real change since it was opened or saved is a cosmetic change.
    try:
        o.timer = QtCore.QTimer()
        o.timer.setInterval(800)
        o.timer.timeout.connect(o.sweep)
        o.timer.start()
    except Exception as error:
        App.Console.PrintLog("FreeCAD: smart save (view side): %s\n" % error)
    _SMART.append(o)
    return o


def register():
    Gui.addCommand("SWStyle_SaveAs", SaveAsCommand())
    Gui.addCommand("SWStyle_Export", ExportCommand())
    Gui.addCommand("SWStyle_Open", OpenCommand())
    try:
        install_smart_save()
    except Exception as error:
        App.Console.PrintLog("FreeCAD: smart save prompts: %s\n" % error)
    try:
        install_drop()
    except Exception as error:
        App.Console.PrintLog("FreeCAD: dropped files: %s\n" % error)
    try:
        from . import filelock          # fh163: a file open in another FreeCAD opens read-only
        filelock.install()
    except Exception as error:
        App.Console.PrintLog("FreeCAD: file in use: %s\n" % error)
