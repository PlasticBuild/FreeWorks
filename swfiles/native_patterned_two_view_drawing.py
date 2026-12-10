# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read a patterned Front and independent Top sharing one native part."""

from dataclasses import dataclass
from math import isfinite
from struct import pack, unpack_from

from . import native_patterned_drawing as drawing


TOP_BASIS = (1., 0., 0., 0., 0., 1., 0., -1., 0.)
OWNER_ALIASES = (0x8038, 0x803A)
DISPLAY_STATE = "<Default>_Display State 1"
DISPLAY = "Contents/DisplayLists"


@dataclass(frozen=True)
class TopRecords:
    primary_xy: int
    secondary_xy: int
    paper_bounds: int
    paper_matrix: int
    sketch_xy: int
    display_xy: tuple[int, ...]
    inverse_xy: tuple[int, int]
    ratio: int


@dataclass(frozen=True)
class IndependentTop:
    name: str
    object_id: int
    xy_mm: tuple[float, float]
    scale: float
    size_mm: tuple[float, float]
    records: TopRecords


@dataclass(frozen=True)
class TwoView:
    front: drawing.PatternedDiameter
    top: IndependentTop


def _wide_token(text):
    encoded = text.encode("utf-16-le")
    units = len(encoded) // 2
    drawing.require(0 < units < 255, "Expected a short native view or component name")
    return b"\xff\xfe\xff" + bytes((units,)) + encoded


def matches(streams):
    definition = streams.get(drawing.DEFINITION, b"")
    return drawing.matches(streams) and _wide_token("*Top") in definition


def _view_name(header, definition, offset):
    drawing.require(definition[offset - 4:offset] == pack("<2H", 0, 0x8041),
                    "Unexpected absolute view name owner")
    name, end = drawing._wide(definition, offset)
    flag, object_id, reserved = unpack_from("<dII", definition, end)
    log_owner = pack("<I", object_id) + _wide_token(name)
    drawing.require(flag == 2. and object_id > 2 and reserved == 0
                    and header.count(log_owner) == definition[:offset].count(log_owner) == 1,
                    "The absolute view identity disagrees with the header")
    return name, object_id, end


def _component(definition, start, end, model, ordinal, object_id):
    component = _wide_token(f"{model.stem}-{ordinal}")
    ext_owner = pack("<H", OWNER_ALIASES[1]) + component
    at = start + drawing.unique(definition[start:end], ext_owner)
    repeated = (drawing.declaration("moReferenceInternal_c") if ordinal == 1 else pack("<H", 0x80A5))
    repeated += pack("<H", 0x8041) + component
    tail = at + len(ext_owner) + len(repeated)
    drawing.require(definition.startswith(repeated, at + len(ext_owner))
                    and unpack_from("<I", definition, at - 4)[0] == object_id - 2
                    and unpack_from("<dII", definition, tail) == (2., object_id - 2, 0),
                    "The native view component does not bind the shared model")


def _placement(definition, axis, scale, xy, half_extents):
    secondary = axis - 592
    drawing.read_view_scale_ratio(definition, secondary + 24, scale)
    state, _ = drawing._wide(definition, axis - 550)
    x, y = xy
    width, height = half_extents
    expected = (x - width * scale, y - height * scale, x + width * scale, y + height * scale)
    bounds = unpack_from("<4d", definition, secondary - 32)
    drawing.require(state == DISPLAY_STATE and unpack_from("<3d", definition, secondary) == (*xy, 0.)
                    and drawing.close_points(bounds, expected)
                    and 0. < bounds[0] < bounds[2] < .297 and 0. < bounds[1] < bounds[3] < .210,
                    "The view configuration or projected A4 bounds disagree")


def _top_display(payload, object_id, xy, scale):
    state = _wide_token(DISPLAY_STATE)
    first = payload.find(state)
    second = payload.find(state, first + len(state))
    drawing.require(first >= 0 and second >= 446 and payload.count(state) == 2,
                    "The native display does not have the two measured view frames")
    offsets = second - 436, second - 52
    drawing.require(unpack_from("<I", payload, offsets[1] - 84)[0] == object_id
                    and drawing.near(unpack_from("<d", payload, offsets[0] - 10)[0], scale)
                    and all(drawing.close_points(unpack_from("<4d", payload, at), (*xy, 0., factor))
                            for at, factor in zip(offsets, (1., scale), strict=True)),
                    "The Top display placement disagrees with the absolute Top view")
    return offsets


def _top_records(streams, definition, axis, object_id, outer, depth):
    primary = axis - 3184
    secondary = axis - 592
    matrix = axis - 973
    x, y = unpack_from("<2d", definition, secondary)
    scale, = unpack_from("<d", definition, matrix + 96)
    xy = x, y
    _placement(definition, axis, scale, xy, (outer, depth / 2))

    placement = unpack_from("<6d", definition, primary)
    inverse = primary + 49, primary + 777
    expected_inverse = (-placement[0] / scale, -placement[1] / scale, 0., 1. / scale)
    drawing.require(drawing.close_points(placement, (*xy, 0., 0., 0., 1.))
                    and all(drawing.close_points(unpack_from("<4d", definition, at), expected_inverse)
                            for at in inverse),
                    "The independent Top placement and inverse transforms disagree")

    frames = ((axis - 1994, (0., depth / 2, 0., 1.)), (axis - 1228, (0., depth / 2, 0., 1.)),
              (matrix, (x, y + scale * depth / 2, 0., scale)),
              (axis - 867, (0., 0., 0., 1.)), (axis - 761, (0., 0., 0., 1.)))
    drawing.require(all(drawing.close_points(unpack_from("<13d", definition, at), (*TOP_BASIS, *position))
                        for at, position in frames),
                    "The independent Top model and paper frames disagree")
    sketch = drawing.unique(definition, drawing.declaration("uoSketch"))
    drawing.require(unpack_from("<I", definition, sketch + 14)[0] == object_id + 2
                    and drawing.close_points(unpack_from("<4d", definition, sketch + 19), (*xy, 0., scale)),
                    "The final native sketch does not belong to the Top view")
    display = _top_display(streams[DISPLAY], object_id, xy, scale) if DISPLAY in streams else ()
    return xy, scale, TopRecords(primary, secondary, secondary - 32, matrix, sketch + 19, display,
                                 inverse, secondary + 24)


def _edge_center(streams, model, front, top, xy, radius, depth):
    if drawing.VERTICES not in streams:
        return *xy, depth
    vertices = streams[drawing.VERTICES]
    drawing.require(vertices.startswith(pack("<I", 2) + drawing.declaration("uiViewBucket_c")),
                    "Expected the two native drawing view buckets")
    front_section = drawing.unique(vertices, _wide_token(f"{model.stem}-1@{front}"))
    top_section = drawing.unique(vertices, _wide_token(f"{model.stem}-2@{top}"))
    drawing.require(front_section < top_section, "The native view buckets have the wrong owners")
    return drawing.bucket_center(pack("<I", 1) + vertices[4:front_section], xy, radius)


def read(streams):
    definition, header = streams[drawing.DEFINITION], streams["Header2"]
    keywords = drawing._parse_xml(streams[drawing.KEYWORDS])
    sheets = keywords.findall("Sheet")
    drawing.require(len(sheets) == 1 and not any(keywords.iter("Note")),
                    "Expected one native drawing sheet without notes")
    sheet = sheets[0]
    views = sheet.findall("View")
    driving = drawing.external_model(header, 0, pack("<H", OWNER_ALIASES[0]))
    embedded = drawing.external_model(definition, 53, pack("<H", OWNER_ALIASES[1]))
    drawing.require(sheet.findtext("PaperSize") == "A4" and driving == embedded and len(views) == 2,
                    "Expected two landscape A4 views of one native model")

    declaration = drawing.declaration("moAbsoluteView")
    front_start = drawing.unique(definition, declaration)
    front_axis = drawing.unique(definition, _wide_token("*Front")) + 4
    top_axis = drawing.unique(definition, _wide_token("*Top")) + 4
    _, front_axis_end = drawing._wide(definition, front_axis - 4)
    top_start = front_axis_end + 13
    drawing.require(front_start < front_axis < top_start < top_axis and
                    definition[front_axis_end:top_start + 2] == bytes(9) + pack("<IH", 1, 0x8093)
                    and unpack_from("<2d", definition, top_axis + 158) == (.210, .297),
                    "Expected independent Front and Top absolute views in native order")
    front_name, front_id, front_end = _view_name(header, definition, front_start + len(declaration) + 4)
    top_name, top_id, top_end = _view_name(header, definition, top_start + 6)
    references = [drawing._path((view.text or "").strip(), ".sldprt", permit_leaf=True) for view in views]
    drawing.require(front_id != top_id and front_name != top_name
                    and {view.get("Name") for view in views} == {front_name, top_name}
                    and all(view.get("Description") == "Default" for view in views)
                    and all(ref == driving or (not ref.parent.parts and ref.name.casefold() == driving.name.casefold())
                            for ref in references),
                    "The native view owners disagree with the searchable model links")
    _component(definition, front_end, front_axis, driving, 1, front_id)
    _component(definition, top_end, top_axis, driving, 2, top_id)

    model_bounds = unpack_from("<6d", definition, front_axis - 386)
    outer, _, depth = model_bounds[:3]
    drawing.require(isfinite(outer) and outer > 0. and isfinite(depth) and depth > 0.
                    and drawing.close_points(model_bounds, (outer, outer, depth, -outer, -outer, 0.))
                    and drawing.close_points(unpack_from("<6d", definition, top_axis - 386), model_bounds),
                    "The two views do not carry the same cylindrical model bounds")
    front_x, front_y, view_z, front_scale = unpack_from("<4d", definition, front_axis - 757)
    _placement(definition, front_axis, front_scale, (front_x, front_y), (outer, outer))
    top_xy, top_scale, top_records = _top_records(streams, definition, top_axis, top_id, outer, depth)
    attachment = drawing.edge_attachment(definition, driving.name, owner_aliases=OWNER_ALIASES)
    # The producer retains its earlier absolute path on a stock resave. Its
    # leaf and typed feature identities are checked separately from the active owner.
    drawing.require(front_start < attachment.edge < attachment.footer < front_axis,
                    "The patterned diameter is not owned by the Front view")
    center_xy, radius, label = drawing._read_edge_geometry(definition, driving.name, attachment)
    center = _edge_center(streams, driving, front_name, top_name, center_xy, radius, depth)
    drawing.radius_annotation_slot(streams[drawing.PMI], radius)
    drawing.require(drawing.near(center[2], depth) and drawing.near(label[2], view_z)
                    and drawing.near(label[2], -depth * front_scale / 2)
                    and 0. < label[0] < .297 and 0. < label[1] < .210,
                    "The Front diameter position disagrees with its model and view")
    sheet_scale = float(sheet.findtext("ScaleNumerator")) / float(sheet.findtext("ScaleDenominator"))
    drawing.require(sheet_scale == .5, "Expected the measured custom-scale A4 sheet")
    front = drawing.PatternedDiameter(sheet.get("Name"), front_name, driving.name, sheet_scale, front_scale,
                                       (front_x * 1000, front_y * 1000), tuple(value * 1000 for value in label[:2]),
                                       center, radius, attachment.pattern_stamp, attachment.cut_stamp,
                                       attachment.cap_stamp, attachment.occurrence, attachment.mirror_stamp)
    top = IndependentTop(top_name, top_id, tuple(value * 1000 for value in top_xy),
                         top_scale, (outer * 2000, depth * 1000), top_records)
    return TwoView(front, top)
