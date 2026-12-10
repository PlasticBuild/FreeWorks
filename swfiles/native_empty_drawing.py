# SPDX-License-Identifier: LGPL-2.1-or-later
"""The measured native landscape A4 blank drawing and template layouts."""

from functools import lru_cache
from pathlib import Path
from runpy import run_path
from xml.etree.ElementTree import ParseError, parse

import FreeCAD as App

from .sldtree.container import read_streams


MARKER = "FreeWorksNativeBlankDrawing"
LAYOUT = "empty-a4-v17000"
PAGE_NAME = "Sheet1"
SVG_NAMESPACE = "{http://www.w3.org/2000/svg}"


def writer_path():
    return (Path(__file__).with_name("native_trial") / "cylinder_core" /
            "drawing-native-records" / "empty" / "build-empty-drawing.py")


@lru_cache(maxsize=1)
def _writer():
    return run_path(str(writer_path()))


@lru_cache(maxsize=4)
def _expected_streams(template, extras):
    return _writer()["make_streams"](template=template, extras=extras)


def matches(data, kind, streams, *, template=False):
    if kind != "modern" or not writer_path().is_file():
        return False
    definition = streams.get("Contents/Definition", b"")
    if b"moDrSheet" not in definition or b"moAbsoluteView" in definition:
        return False
    # The general feature reader omits empty expanded streams. Include them
    # here when checking that this whole drawing has the measured content.
    archive = _writer()["ARCHIVE"]["parse_archive"](data)
    contents = {name: entry.expanded for name, entry in archive.streams.items()}
    return contents == _expected_streams(template, len(contents) != 5)


def blank_svg():
    resources = Path(App.getResourceDir())
    for root in (resources, resources / "share"):
        candidate = root / "Mod/TechDraw/Templates/ISO/A4_Landscape_blank.svg"
        if candidate.is_file():
            return candidate
    raise ValueError("FreeCAD's blank landscape A4 sheet is unavailable")


def create_page(doc):
    import TechDraw  # Registers the drawing document object types.
    from swstyle import drawtree

    drawtree.ensure_folder(doc)
    page = doc.addObject("TechDraw::DrawPage", PAGE_NAME)
    page.Label = PAGE_NAME
    template = doc.addObject("TechDraw::DrawSVGTemplate", "DrawingTemplate")
    template.Template = str(blank_svg())
    page.Template = template
    page.Scale = 1
    page.ProjectionType = "Third angle"
    doc.recompute()
    return page


def open_known_blank(path, *, new_name=None):
    from . import doc_name

    path = Path(path)
    label = new_name or path.stem
    doc = App.newDocument(doc_name(label))
    try:
        doc.Label = label
        create_page(doc)
        metadata = {**doc.Meta, MARKER: LAYOUT}
        if new_name is None:
            metadata.update(FreeWorksSource=str(path.resolve()),
                            FreeWorksSourceKind=path.suffix.lower().lstrip("."))
        doc.Meta = metadata
        return doc
    except Exception:
        App.closeDocument(doc.Name)
        raise


def open_template(path, *, new_name=None):
    data = Path(path).read_bytes()
    kind, streams = read_streams(data)
    if not matches(data, kind, streams, template=True):
        raise ValueError("Expected a genuine supported empty A4 SOLIDWORKS drawing template")
    return open_known_blank(path, new_name=new_name)


def _blank_template(template):
    if not template or template.TypeId != "TechDraw::DrawSVGTemplate" or template.EditableTexts:
        return False
    if (template.Width.Value, template.Height.Value, template.Orientation) != (297, 210, "Landscape"):
        return False
    try:
        root = parse(template.PageResult).getroot()
    except (OSError, ParseError):
        return False
    # A rectangular drawing border or title block is sheet-format geometry.
    # The stock blank SVG uses only non-rendering document metadata.
    inert = {SVG_NAMESPACE + tag for tag in ("metadata", "title", "desc")}
    return root.tag == SVG_NAMESPACE + "svg" and all(child.tag in inert for child in root)


def _validate_document(doc):
    from swstyle import drawtree

    pages = [obj for obj in doc.Objects if obj.TypeId == "TechDraw::DrawPage"]
    if len(pages) != 1:
        raise ValueError("Expected one blank A4 drawing sheet")
    page = pages[0]
    allowed = {page, page.Template}
    annotation_folder = drawtree.folder(doc)
    if (annotation_folder is not None and annotation_folder.TypeId == "App::FeaturePython"
            and type(annotation_folder.Proxy) is drawtree.AnnotationsFolder
            and not annotation_folder.ExpressionEngine):
        allowed.add(annotation_folder)
    if page.Views or any(obj not in allowed for obj in doc.Objects):
        raise ValueError("Blank native drawing Save As does not support views, geometry or annotations")
    if (page.Label != PAGE_NAME or page.Scale != 1 or page.ProjectionType != "Third angle"
            or page.ExpressionEngine or not _blank_template(page.Template)):
        raise ValueError("Expected a blank landscape A4 Sheet1 at 1:1 with third-angle projection")


def write_blank(doc, output):
    _validate_document(doc)
    writer = _writer()
    streams = writer["make_streams"](template=output.suffix.lower() == ".drwdot")
    payload = writer["NATIVE"]["build"](streams)
    recovered = writer["ARCHIVE"]["parse_archive"](payload)
    if {name: entry.expanded for name, entry in recovered.streams.items()} != streams:
        raise ValueError("The written blank drawing does not match its generated streams")
    with output.open("xb") as destination:
        destination.write(payload)
