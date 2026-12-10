# SPDX-License-Identifier: LGPL-2.1-or-later
"""Decode the measured centered native drawing section and its parent view."""

from dataclasses import dataclass
from math import hypot, isclose, isfinite
from pathlib import PureWindowsPath
from struct import unpack_from

from .sldtree.archive import read_classes


MARKER = "FreeWorksNativeSectionDrawing"
SOURCE_SHA = "FreeWorksNativeSectionDrawingSourceSHA"
MODEL_SHA = "FreeWorksNativeSectionDrawingModelSHA"
SECTION_LINE = b"moDrSectionLine_c"


@dataclass(frozen=True)
class Section:
    sheet: str
    parent: str
    label: str
    symbol: str
    model: str
    scale: float
    front_xy: tuple[float, float]
    xy: tuple[float, float]
    cut: tuple[float, float]
    radius: float
    depth: float
    note: str
    note_xy: tuple[float, float]


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def near(value, expected):
    return isclose(value, expected, rel_tol=0, abs_tol=1e-10)


def matching(values, expected):
    return all(near(a, b) for a, b in zip(values, expected, strict=True))


def mm(values):
    return tuple(value * 1000 for value in values)


def read(streams, keywords, sheet):
    data = streams["Contents/Definition"]
    classes = read_classes(data)

    def owner(name):
        at, = [offset for offset, kind in classes if kind == name]
        return at

    parent, line, child, kind, title = (owner(name) for name in
        ("moAbsoluteView", "moDrSectionLine_c", "moSectionAssemView", "moSection_c", "moSectionViewLabel_c"))
    require(parent < line < child < kind < title, "Unexpected order of the native Front and Section")
    require(sheet.findtext("PaperSize") == "A4" and sheet.attrib.get("Name"),
            "Expected one named A4 sheet")
    scale = float(sheet.findtext("ScaleNumerator")) / float(sheet.findtext("ScaleDenominator"))
    require(scale == 2, "Expected the measured 2:1 section sheet")

    refs = [key for key in streams if key.startswith("SectionBodies/")]
    section_body, = refs
    require(section_body == "SectionBodies/View-32" and len(streams[section_body]) >= 24 and
            streams.get("WeldBodies/View-32") == bytes.fromhex("01000000"),
            "The section has no measured cut-body cache for View-32")
    body_count = unpack_from("<I", streams[section_body])[0]
    require(body_count == 1 and bytes.fromhex("231dd571da8148a2a85898b21b89ef99") in streams[section_body][:48],
            "Unexpected native cross-section solid framing")

    require(data[line+198:line+202] == bytes.fromhex("fffeff01"), "Missing counted section symbol")
    symbol = data[line+202:line+204].decode("utf-16le")
    require(len(symbol) == 1 and "A" <= symbol <= "Z", "Expected one uppercase section symbol")
    section_name = f"Section View {symbol}-{symbol}"
    child_entry, parent_entry = sheet.findall("View")
    parent_name = parent_entry.attrib["Name"]
    parent_label = parent_name.encode("utf-16le")
    require(len(parent_label) < 128 and data[parent+24:parent+28+len(parent_label)] ==
            bytes.fromhex("fffeff") + bytes((len(parent_label)//2,)) + parent_label,
            "The indexed Front name differs from its native owner")
    model = PureWindowsPath(parent_entry.text.strip()).name
    require(PureWindowsPath(model).suffix.casefold() == ".sldprt" and
            child_entry.attrib.get("Name") == section_name and
            all(entry.attrib.get("Description") == "Default" and
                PureWindowsPath(entry.text.strip()).name.casefold() == model.casefold()
                for entry in (parent_entry, child_entry)),
            "The Front and Section do not bind the same model and Default configuration")

    front_xy = unpack_from("<2d", data, parent+3672)
    for offset in (793, 958):
        require(matching(unpack_from("<2d", data, line+offset), front_xy) and
                near(unpack_from("<d", data, line+offset+24)[0], scale),
                "Native Front center and scale witnesses disagree")
    cut_start = unpack_from("<2d", data, kind+328)
    cut_end = unpack_from("<2d", data, kind+480)
    require(near(cut_start[0], 0) and near(cut_end[0], 0) and cut_start[1] < 0 < cut_end[1]
            and near(cut_start[1], -cut_end[1]), "Expected one centered vertical native section line")

    xy = unpack_from("<2d", data, title+3168)
    require(matching(unpack_from("<2d", data, title+5760), xy) and near(xy[1], front_xy[1])
            and near(unpack_from("<d", data, title+5784)[0], scale),
            "Native section position, alignment or scale witnesses disagree")
    xmin, ymin, xmax, ymax = unpack_from("<4d", data, title+5728)
    require(0 < front_xy[0] < xmin < xy[0] < xmax < .297 and
            0 < ymin < xy[1] < ymax < .210 and
            matching(((xmin+xmax)/2, (ymin+ymax)/2), xy),
            "Native section model bounds are inconsistent with the child center")
    radius = (ymax-ymin) / (2*scale)
    depth = (xmax-xmin) / scale
    require(near(radius, .010) and near(depth, .015) and cut_end[1] > radius,
            "Expected the measured through section of the R10 by 15 mm part")

    mark = owner("moDisplayCenterMarkSym_c") + 6
    mx, my, mz, px, py, pz = unpack_from("<6d", data, mark+238)
    require(parent < mark < line and owner("moCenterMarkSym_c") < line and
            matching((hypot(mx, my), mz, px, py, pz),
                     (radius, depth, front_xy[0]+scale*mx, front_xy[1]+scale*my, depth)),
            "The native Front lost its circle-bound center mark")
    note, = [entry.text for entry in keywords.findall("Note") if entry.text and entry.text.strip()]
    text = note.encode("utf-16le")
    require(0 < len(text) <= 254, "Unexpected drawing note size")
    token = bytes.fromhex("fffeff") + bytes((len(text)//2,)) + text
    require(data.count(token) == 2, "The native note does not have two matching text carriers")
    text_at = data.index(token) + 4
    require(owner("moDisplayNote_c") < text_at < parent, "The native note is outside its owner")
    note_xy = unpack_from("<2d", data, text_at+len(text))
    require(all(isfinite(value) for value in note_xy) and
            0 < note_xy[0] < .297 and 0 < note_xy[1] < .210, "Unexpected drawing note position")
    return Section(sheet.attrib["Name"], parent_name, section_name, symbol, model, scale,
                   mm(front_xy), mm(xy), mm((cut_start[1], cut_end[1])), radius*1000, depth*1000,
                   note, mm(note_xy))


def attach(doc, page, front, body, section):
    import FreeCAD as App
    from .native_front_top_drawing import attach_center_mark

    view = doc.addObject("TechDraw::DrawViewSection", "SectionView")
    page.addView(view)
    view.Label = section.label
    view.BaseView = front
    view.Source = [body]
    view.SectionDirection = "Aligned"
    view.SectionOrigin = App.Vector(0, 0, 0)
    view.SectionNormal = App.Vector(1, 0, 0)
    view.Direction = App.Vector(1, 0, 0)
    view.XDirection = App.Vector(0, 0, 1)
    view.ScaleType = "Custom"
    view.Scale = section.scale
    view.SectionSymbol = section.symbol
    view.SectionLineStretch = (section.cut[1]-section.cut[0]) / (2*section.radius)
    view.X, view.Y = section.xy
    doc.recompute()
    attach_center_mark(front, section.radius)
    check_cut_outline(view, section)
    return view


def check_cut_outline(view, section):
    edges = view.getVisibleEdges()
    actual = sorted(edge.Length for edge in edges)
    expected = sorted((section.depth*section.scale, 2*section.radius*section.scale) * 2)
    require(len(actual) == 4 and matching(actual, expected),
            "TechDraw did not rebuild the measured native cut rectangle")
