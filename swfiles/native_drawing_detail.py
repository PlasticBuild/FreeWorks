# SPDX-License-Identifier: LGPL-2.1-or-later
"""Restore the measured circular native Detail as a linked TechDraw view."""

from dataclasses import dataclass
from hashlib import sha256
from math import dist, hypot, isfinite
from pathlib import PureWindowsPath
from struct import unpack_from

from .native_drawing_section import matching, mm, near, require
from .sldtree.archive import read_classes


DETAIL_CIRCLE = b"moDetailCircle_c"
MARKER = "FreeWorksNativeDetailDrawing"
SOURCE_SHA = "FreeWorksNativeDetailDrawingSourceSHA"
MODEL_SHA = "FreeWorksNativeDetailDrawingModelSHA"
FRONT_ONLY_DISPLAY_SHA = frozenset((
    "2a268b9199197bb7ea8cff4788fef81ed241afaceda43c90485504edcf98803e",
    "d0ff916bb0c12eca29ffde13f44f23e875ad96ce176cbc96dfaadf3dac965af1",
))


@dataclass(frozen=True)
class Detail:
    sheet: str
    parent: str
    label: str
    symbol: str
    model: str
    front_xy: tuple[float, float]
    front_scale: float
    xy: tuple[float, float]
    scale: float
    anchor: tuple[float, float, float]
    crop_radius: float
    radius: float
    depth: float
    note: str
    note_xy: tuple[float, float]


def _counted(text):
    encoded = text.encode("utf-16-le")
    require(0 < len(encoded) <= 254, "Unexpected native Detail text length")
    return b"\xff\xfe\xff" + bytes((len(encoded)//2,)) + encoded


def read(streams, keywords, sheet):
    data = streams["Contents/Definition"]
    classes = read_classes(data)

    def owner(name):
        positions = [offset for offset, kind in classes if kind == name]
        require(len(positions) == 1, f"Expected one native {name} class")
        return positions[0]

    front, circle, arc, child, title, crop_ref = (owner(name) for name in (
        "moAbsoluteView", "moDetailCircle_c", "sgArcHandle", "moDetailView",
        "moDetailViewLabel_c", "moCompDetailCircle_c",
    ))
    require(front < circle < arc < child < title < crop_ref,
            "Unexpected owner order for the native circular Detail")
    require(sheet.findtext("PaperSize") == "A4" and sheet.attrib.get("Name") == "CheckA4",
            "Expected the measured native Detail A4 sheet")
    front_scale = float(sheet.findtext("ScaleNumerator")) / float(sheet.findtext("ScaleDenominator"))
    require(front_scale == 2, "Expected the measured 2:1 Front view")

    views = sheet.findall("View")
    parents = [view for view in views if view.attrib.get("Name") == "Front XY"]
    require(len(views) == 2 and len(parents) == 1, "Expected one Front and one Detail view")
    parent, = parents
    detail, = [view for view in views if view is not parent]
    parent_name = parent.attrib["Name"]
    parent_text = _counted(parent_name)
    require(data[front+24:front+24+len(parent_text)] == parent_text,
            "The stored Front label and index disagree")
    model = PureWindowsPath(parent.text.strip()).name
    require(model.casefold() == "freeworks-drawing-cylinder-r10.sldprt" and
            all(view.attrib.get("Description") == "Default" and
                PureWindowsPath(view.text.strip()).name.casefold() == model.casefold()
                for view in views), "The native Detail does not share the measured Front model")

    symbol_at = circle + 199
    require(data[symbol_at:symbol_at+4] == b"\xff\xfe\xff\x01",
            "The parent crop has no counted Detail label")
    symbol = data[symbol_at+4:symbol_at+6].decode("utf-16-le")
    scale = unpack_from("<d", data, title+6990)[0]
    require(scale in (3, 4), "Expected a measured native Detail scale")
    label = f"Detail View {symbol} ({scale:g} : 1)"
    require(symbol in ("A", "B") and detail.attrib.get("Name") == label,
            "The stored Detail and parent crop labels disagree")
    feature, = [entry for entry in keywords.findall("Feature") if entry.attrib.get("Type") == "Detail Circle"]
    require(feature.attrib.get("Name") == "Detail Circle1" and feature.attrib.get("id") == "18",
            "The native parent crop is outside the measured feature layout")
    require(unpack_from("<I", data, circle+64)[0] == unpack_from("<I", data, crop_ref+111)[0] == 18 and
            unpack_from("<I", data, child+60)[0] == 19,
            "The Detail child lost its native parent crop reference")

    # The model path changes the distance from moAbsoluteView to its plane.
    front_plane = owner("moDrawingRefPlnData_c")
    require(front < front_plane < circle, "The native Front plane is outside its view")
    front_xy = unpack_from("<2d", data, front_plane+27)
    require(matching(front_xy, (.12275, .081625)) and all(
        matching(unpack_from("<2d", data, circle+offset), front_xy) and
        near(unpack_from("<d", data, circle+offset+24)[0], front_scale)
        for offset in (605, 770)), "Native Front placement and scale copies disagree")
    anchor = unpack_from("<3d", data, arc+27)
    on_arc = unpack_from("<3d", data, arc+51)
    crop_radius = dist(anchor, on_arc)
    label_xy = unpack_from("<2d", data, circle+205)
    require(matching(anchor, (.008, 0, 0)) and any(near(crop_radius, radius) for radius in (.0075, .008)) and
            near(label_xy[0], front_xy[0]+front_scale*anchor[0]) and label_xy[1] > front_xy[1]+front_scale*crop_radius,
            "The crop circle and Front transform do not match the measured layout")
    display = streams["Contents/DisplayLists"]
    # The native rebuild accepted the pinned Front-only cache and regenerated the Detail.
    if sha256(display).hexdigest() not in FRONT_ONLY_DISPLAY_SHA:
        rim, end, center, normal = (unpack_from("<3d", display, offset) for offset in (3981, 4005, 4029, 4053))
        crop_x, crop_y = (paper + front_scale*local for paper, local in zip(front_xy, anchor[:2], strict=True))
        require(matching(center, (crop_x, crop_y, 0)) and matching(rim, end) and matching(normal, (0, 0, 1)) and
                near(dist(rim, center), front_scale*crop_radius), "The parent crop display and sketch disagree")

    xy = unpack_from("<2d", data, title+4899)
    expected_y = .08165654628286192 if near(crop_radius, .0075) else .0816565621153457
    require(.16 < xy[0] < .27 and near(xy[1], expected_y) and all(
        matching(unpack_from("<2d", data, title+offset), xy) and
        near(unpack_from("<d", data, title+offset+24)[0], scale)
        for offset in (6966, 7131)) and all(
        near(unpack_from("<d", data, title+offset)[0], 1/scale)
        for offset in (4972, 5700)), "Native Detail placement and scale copies disagree")

    mark = owner("moDisplayCenterMarkSym_c") + 244
    mx, my, depth, px, py, pz = unpack_from("<6d", data, mark)
    radius = hypot(mx, my)
    require(matching((radius, depth, px, py, pz),
                     (.010, .015, front_xy[0]+front_scale*mx, front_xy[1]+front_scale*my, depth)),
            "The Front center mark disagrees with the measured editable cylinder")
    note, = [entry.text for entry in keywords.findall("Note") if entry.text and entry.text.strip()]
    token = _counted(note)
    require(data.count(token) == 2, "Expected two native note text carriers")
    text_at = data.index(token)
    require(owner("moDisplayNote_c") < text_at < front, "The note is outside its native sheet owner")
    note_xy = unpack_from("<2d", data, text_at+len(token))
    require(all(isfinite(value) and 0 < value < limit
                for value, limit in zip(note_xy, (.297, .210), strict=True)), "Unexpected native note position")
    return Detail(sheet.attrib["Name"], parent_name, label, symbol, model, mm(front_xy), front_scale,
                  mm(xy), scale, mm(anchor), crop_radius*1000, radius*1000, depth*1000, note, mm(note_xy))


def attach(doc, page, front, body, detail, *, name="DetailView", attach_mark=True):
    import FreeCAD as App
    from .native_front_top_drawing import attach_center_mark

    view = doc.addObject("TechDraw::DrawViewDetail", name)
    page.addView(view)
    view.BaseView = front
    view.Source = [body]
    view.Direction = front.Direction
    view.XDirection = front.XDirection
    view.AnchorPoint = App.Vector(*detail.anchor)
    view.Radius = detail.crop_radius
    view.ScaleType = "Custom"
    view.Scale = detail.scale
    view.Reference = detail.symbol
    view.Label = detail.label
    view.X, view.Y = detail.xy
    if attach_mark:
        doc.recompute()
        attach_center_mark(front, detail.radius)
    return view
