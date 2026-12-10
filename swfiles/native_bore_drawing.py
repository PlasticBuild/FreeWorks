# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read the measured Front diameter attached to a cut wall and a healed cap."""

from dataclasses import dataclass, replace
from math import isfinite
from pathlib import Path, PureWindowsPath
from struct import pack, unpack_from

from . import native_patterned_drawing as drawing
from .native_drawing_copy_refs import _path
from .native_patterned_drawing import declaration, near, require, unique


_CUT = declaration("moFromSktEnt3IntSurfIdRep_c")
_CAP = declaration("moSimpleSurfIdRep_c")


@dataclass(frozen=True)
class BoreDiameter:
    sheet: str
    view: str
    model_leaf: str
    sheet_scale: float
    view_scale: float
    view_xy_mm: tuple[float, float]
    label_xy_mm: tuple[float, float]
    center_m: tuple[float, float, float]
    radius_m: float
    cut_stamp: int
    cap_stamp: int


def matches(streams):
    definition = streams.get(drawing.DEFINITION, b"")
    return (all(tag in definition for tag in (_CUT, _CAP, declaration("moDisplayRadialDim_c"),
                                               declaration("moRefDim1E_c")))
            and not drawing.matches(streams))


def edge_attachment(definition, model_leaf=None):
    edge = unique(definition, declaration("moEdgeRef_c"))
    footer = unique(definition, declaration("moFavoriteHandle_c")) - 546
    wall_tag = _CUT + b"\0\0" + declaration("moFR_c") + pack("<H", 0x802C)
    require(definition.startswith(wall_tag, edge + 55), "Expected a native sketch-cut wall at the selected rim")
    producer = edge + 55 + len(wall_tag)
    owner = None
    if definition.startswith(pack("<H", 0x802E), producer):
        start = producer + 2
        path, end = drawing._wide(definition, start)
        member = _path(path, ".sldprt", permit_leaf=True)
        require(model_leaf is None or member.name.casefold() == model_leaf.casefold(),
                "The native cut wall references a different linked part")
        owner = member, start, end
        producer = end
    else:
        require(unpack_from("<H", definition, producer)[0] == 47, "Unmeasured inline cut wall owner")
        producer += 2
    require(unpack_from("<2HB", definition, producer) == (48, 2, 0),
            "Unmeasured native cut wall producer")
    cut, cut_stamp, sense, entity, reserved = unpack_from("<3IiI", definition, footer - 7)
    require((cut, sense, entity, reserved) == (42, 1, -1, 0) and definition.startswith(_CAP, footer + 13),
            "Expected the original through Cut and healed cap")
    cap_at = footer + 13 + len(_CAP)
    prefix, kind, subtype, cap, cap_stamp, side = unpack_from("<3H3I", definition, cap_at)
    cap_record = definition[cap_at:cap_at + 18]
    cap_alias = 0x80AC if owner else 0x80AB
    require((prefix, kind, subtype, cap, side) == (0, 0x80A8, 0xAA, 43, 1)
            and min(cut_stamp, cap_stamp) > 0 and definition.startswith(
                (pack("<H", cap_alias) + cap_record) * 2, cap_at + 18),
            "The drawing rim lost its original Delete Face producer")

    return drawing.EdgeAttachment(edge, footer, owner, 0, 0, cut_stamp, cap_stamp)


def read(streams):
    definition = streams[drawing.DEFINITION]
    keywords = drawing._parse_xml(streams[drawing.KEYWORDS])
    sheet, = keywords.findall("Sheet")
    view, = sheet.findall("View")
    require(sheet.findtext("PaperSize") == "A4" and not keywords.findall("Note")
            and view.get("Description") == "Default", "Expected one A4 Front view with a reference diameter")
    model = drawing.external_model(streams["Header2"], 0, b"\x2c\x80")
    embedded = drawing.external_model(definition, 53, b"\x2e\x80")
    view_tag = declaration("moAbsoluteView")
    name, _ = drawing._wide(definition, unique(definition, view_tag) + len(view_tag) + 4)
    require(model == embedded and name == view.get("Name")
            and PureWindowsPath(view.text.strip()).name.casefold() == model.name.casefold(),
            "The bore drawing's linked model or view owner differs")
    orient = unique(definition, "*Front".encode("utf-16-le"))
    view_z, scale = unpack_from("<2d", definition, orient - 741)
    paper = unpack_from("<2d", definition, orient - 592)
    drawing.read_view_scale_ratio(definition, orient - 568, scale)
    require(all(0 < value < limit for value, limit in zip(paper, (.297, .210), strict=True))
            and unpack_from("<2d", definition, orient + 162) == (.210, .297),
            "Unmeasured native Front view paper geometry")

    attachment = edge_attachment(definition, model.name)
    dangling = unpack_from("<I", definition, attachment.edge + 29)[0] == 0x300
    center, radius, label = drawing._read_edge_geometry(
        definition, model.name, attachment, parameter_count=2 if dangling else 1,
        edge_selectors=(0x300,) if dangling else (0x200,))
    require(near(label[2], view_z) and 0 < label[0] < .297 and 0 < label[1] < .210,
            "The bore diameter label is outside its native view")
    drawing.radius_annotation_slot(streams[drawing.PMI], radius, owner_id=13)
    # Native saves mark an unresolved rim with 0x300 and may replace the old
    # projection with geometry at the rollback point. The producers still
    # identify the original rim, which Open resolves against the live part.
    center_m = (drawing.bucket_center(streams[drawing.VERTICES], center, radius)
                if drawing.VERTICES in streams and not dangling
                else (*center, -2 * label[2] / scale))
    sheet_scale = float(sheet.findtext("ScaleNumerator")) / float(sheet.findtext("ScaleDenominator"))
    require(isfinite(sheet_scale) and sheet_scale > 0 and center_m[2] > 0,
            "Invalid native drawing scale or view depth")
    return BoreDiameter(sheet.get("Name"), name, model.name, sheet_scale, scale,
                        tuple(value * 1000 for value in paper), tuple(value * 1000 for value in label[:2]),
                        center_m, radius, attachment.cut_stamp, attachment.cap_stamp)


def open_drawing(path, model, data):
    import FreeCAD as App
    from . import doc_name, native_delete_patch as patch, part

    snapshot = model.read_bytes()
    _, streams, selection, _ = patch.measured(snapshot)
    history = streams[patch.HISTORY]
    require(selection.get("plane") == "top" and all(pack("<2I", owner, stamp) in history
                    for owner, stamp in ((42, data.cut_stamp), (43, data.cap_stamp)))
            and sum(drawing.close_points(bore, (*data.center_m[:2], data.radius_m))
                    for bore in patch.read_circles(history)) == 1,
            "The native diameter does not identify one original bore in the linked part")
    saved_tip = patch.rollback_tip(streams[patch.CONFIG], streams["Contents/CMgr"], selection["mode"])
    doc = App.newDocument(doc_name(path.stem))
    try:
        _, restored = part.open_part(str(model), doc, read_tree=True)
        require(restored == "tree", "The linked bore part did not reopen with its editable tree")
        body, = [obj for obj in doc.Objects if obj.TypeId == "PartDesign::Body"]
        page = doc.addObject("TechDraw::DrawPage", "Sheet")
        page.Label, page.Scale = data.sheet, data.sheet_scale
        template = doc.addObject("TechDraw::DrawSVGTemplate", "DrawingTemplate")
        template.Template = str(Path(App.getResourceDir()) / "Mod/TechDraw/Templates/ISO/A4_Landscape_blank.svg")
        page.Template = template
        view = doc.addObject("TechDraw::DrawViewPart", "FrontView")
        view.Label, view.Source = data.view, [body]
        view.Direction, view.XDirection = App.Vector(0, 0, 1), App.Vector(1, 0, 0)
        view.ScaleType, view.Scale = "Custom", data.view_scale
        page.addView(view)
        view.X, view.Y = data.view_xy_mm
        body.Visibility = False
        doc.recompute()
        if saved_tip in (34, 42):
            # The Cut has a circular edge at the same position, but Delete Face
            # owns the selected rim. Its persistent ID is unavailable at both tips.
            note = doc.addObject("TechDraw::DrawViewAnnotation", "DanglingDiameter")
            note.Label = "Dangling Reference Diameter"
            note.Text = [f"⌀{data.radius_m * 2000:g}"]
            page.addView(note)
            note.X, note.Y = data.label_xy_mm
        else:
            data = replace(data, center_m=(*data.center_m[:2], body.Shape.BoundBox.ZMax / 1000))
            drawing.attach(page, view, data)
        doc.Meta = {**doc.Meta, "FreeWorksSource": str(path.resolve()), "FreeWorksSourceKind": "slddrw"}
        doc.recompute()
        from . import native_bore_drawing_save

        native_bore_drawing_save.remember(doc, path, model, body, page)
        require(model.read_bytes() == snapshot, "The linked native model changed during Open")
        return doc
    except Exception:
        App.closeDocument(doc.Name)
        raise
