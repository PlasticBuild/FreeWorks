# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read a patterned Front and its native, aligned Top projection."""

from dataclasses import dataclass
from functools import lru_cache
from math import isfinite
from pathlib import Path
from runpy import run_path
from struct import pack, unpack_from

from . import native_patterned_drawing as drawing
from . import native_patterned_two_view_drawing as two_view


UNFOLDED = drawing.declaration("moUnfoldedView")
ALIGNMENT = drawing.declaration("moDVAlign_c")
TOP_MODE = 3


@dataclass(frozen=True)
class ProjectedTopRecords(two_view.TopRecords):
    alignment: int
    binding: int
    late_bounds: int


@dataclass(frozen=True)
class ProjectedTop:
    name: str
    object_id: int
    xy_mm: tuple[float, float]
    scale: float
    size_mm: tuple[float, float]
    parent_id: int
    parent_token: int
    mode: int
    records: ProjectedTopRecords


@dataclass(frozen=True)
class ProjectedDrawing:
    front: drawing.PatternedDiameter
    top: ProjectedTop


def matches(streams):
    return drawing.matches(streams) and UNFOLDED in streams.get(drawing.DEFINITION, b"")


@lru_cache(maxsize=1)
def _projection_codec():
    resource = (Path(__file__).with_name("native_trial") /
                "cylinder_core/drawing-native-records/front-top/projection-binding.py")
    return run_path(str(resource))


def _parent_token(definition, front_start, front_axis):
    owners = []
    for name in ("moDisplayProfileFeature_c", "moDisplayCenterMarkSym_c"):
        marker = drawing.declaration(name)
        at = drawing.unique(definition, marker)
        drawing.require(front_start < at < front_axis, "Expected the parent Front's registered feature owners")
        flag, related, view = unpack_from("<3H", definition, at + len(marker))
        drawing.require(flag == 0 and view > 0 and related == view + 2,
                        "The Front feature has an unexpected native view owner")
        owners.append(view)
    drawing.require(owners[0] == owners[1], "The Front view owners disagree on their common native object")
    return owners[0]


def _projected_top(streams, definition, child, name, object_id, parent_id, parent_token, front_xy, front_scale,
                   model_bounds):
    codec = _projection_codec()
    projection = codec["read"](definition, (name,)).get(name)
    drawing.require(projection is not None and projection.parent == parent_token
                    and projection.mode == TOP_MODE and projection.kind_tag == (7, 1)
                    and projection.label_at == child + len(UNFOLDED) + 4
                    and projection.binding_at == projection.transform_at + 1001
                    and projection.bounds_at == projection.transform_at + 941,
                    "Expected a Top projection aligned to the qualified Front parent")
    # The counted view and component names precede the geometry, so anchor the
    # remaining fields to the camera found inside this owned view record.
    camera = projection.transform_at
    alignment = drawing.unique(definition, ALIGNMENT)
    drawing.require(alignment == camera + 491
                    and unpack_from("<2H", definition, alignment + len(ALIGNMENT)) == (parent_token, 1),
                    "The projected Top has a different alignment owner")

    primary, secondary = camera - 2211, camera + 381
    bounds_at = secondary - 32
    inverse = primary + 49, primary + 777
    radius, _, depth = model_bounds[:3]
    xy = unpack_from("<2d", definition, secondary)
    x, y = xy
    scale = projection.transform.scale
    drawing.read_view_scale_ratio(definition, secondary + 24, scale)
    half_width, half_height = radius * scale, depth * scale / 2
    actual = (x - half_width, y - half_height, x + half_width, y + half_height)
    padded = (actual[0] - .0042, actual[1] - .0042, actual[2] + .0042, actual[3] + .0042)
    state, _ = drawing._wide(definition, secondary + 42)
    drawing.require(drawing.near(scale, front_scale) and drawing.near(x, front_xy[0]) and y > front_xy[1]
                    and state == two_view.DISPLAY_STATE
                    and unpack_from("<3d", definition, secondary) == (*xy, 0.)
                    and unpack_from("<2d", definition, camera + 1196) == (.210, .297)
                    and drawing.close_points(unpack_from("<6d", definition, camera + 629), model_bounds)
                    and 0. < actual[0] < actual[2] < .297 and 0. < actual[1] < actual[3] < .210
                    and drawing.close_points(unpack_from("<4d", definition, bounds_at), actual)
                    and drawing.close_points(unpack_from("<4d", definition, bounds_at - 32), padded)
                    and drawing.close_points(projection.bounds, actual),
                    "The aligned placement, scale or Top model bounds disagree")
    placement = unpack_from("<6d", definition, primary)
    old_inverse = (-placement[0] / scale, -placement[1] / scale, 0., 1. / scale)
    drawing.require(drawing.close_points(placement, (*xy, 0., 0., 0., 1.))
                    and all(drawing.close_points(unpack_from("<4d", definition, at), old_inverse) for at in inverse)
                    and drawing.close_points(projection.transform.origin, (x, y + half_height, 0.))
                    and drawing.close_points(projection.transform.basis, two_view.TOP_BASIS),
                    "The projected Top's paper transform disagrees with its Front alignment")
    for at in (camera - 1021, camera - 255):
        model_frame = codec["Transform"].read(definition, at)
        drawing.require(drawing.close_points(model_frame.basis, two_view.TOP_BASIS)
                        and drawing.close_points(model_frame.origin, (0., depth / 2, 0.))
                        and model_frame.scale == 1.,
                        "The aligned Top has a different model projection frame")
    sketch = drawing.unique(definition, drawing.declaration("uoSketch"))
    drawing.require(unpack_from("<I", definition, sketch + 14)[0] == object_id + 2
                    and drawing.close_points(unpack_from("<4d", definition, sketch + 19), (*xy, 0., scale)),
                    "The final native sketch does not belong to the aligned Top view")

    display = ()
    if two_view.DISPLAY in streams:
        payload = streams[two_view.DISPLAY]
        binding = codec["view_display"](payload, projection, paper_center=xy)
        display = two_view._top_display(payload, object_id, xy, scale)
        drawing.require(display[0] == binding.center_at, "The projected Top display has a different frame")
    records = ProjectedTopRecords(primary, secondary, bounds_at, projection.transform_at, sketch + 19,
                                  display, inverse, secondary + 24, alignment, projection.binding_at,
                                  projection.bounds_at)
    return ProjectedTop(name, object_id, (x * 1000, y * 1000), scale, (radius * 2000, depth * 1000),
                        parent_id, parent_token, TOP_MODE, records)


def read(streams):
    """Read the two owned geometry records and the Front's physical bore reference."""
    definition, header = streams[drawing.DEFINITION], streams["Header2"]
    keywords = drawing._parse_xml(streams[drawing.KEYWORDS])
    sheets = keywords.findall("Sheet")
    drawing.require(len(sheets) == 1 and not any(keywords.iter("Note")),
                    "Expected one projected drawing sheet without notes")
    sheet = sheets[0]
    views = sheet.findall("View")
    scale = float(sheet.findtext("ScaleNumerator")) / float(sheet.findtext("ScaleDenominator"))
    surface_alias, embedded_alias = two_view.OWNER_ALIASES
    model = drawing.external_model(header, 0, pack("<H", surface_alias))
    embedded = drawing.external_model(definition, 53, pack("<H", embedded_alias))
    drawing.require(sheet.findtext("PaperSize") == "A4" and scale == .5 and model == embedded and len(views) == 2,
                    "Expected two projected views of one editable native model on a 1:2 A4 sheet")

    absolute = drawing.declaration("moAbsoluteView")
    front_start = drawing.unique(definition, absolute)
    front_axis = drawing.unique(definition, two_view._wide_token("*Front")) + 4
    _, front_axis_end = drawing._wide(definition, front_axis - 4)
    child = drawing.unique(definition, UNFOLDED)
    drawing.require(front_start < front_axis < child == front_axis_end + 13
                    and definition[front_axis_end:child] == bytes(9) + pack("<I", 1),
                    "Expected the projected child immediately after the Front's owned frame")
    front_name, front_id, front_end = two_view._view_name(header, definition, front_start + len(absolute) + 4)
    top_name, top_id, top_end = two_view._view_name(header, definition, child + len(UNFOLDED) + 4)
    references = [drawing._path((view.text or "").strip(), ".sldprt", permit_leaf=True) for view in views]
    drawing.require(front_id != top_id and front_name != top_name
                    and {view.get("Name") for view in views} == {front_name, top_name}
                    and all(view.get("Description") == "Default" for view in views)
                    and all(ref == model or (not ref.parent.parts and ref.name.casefold() == model.name.casefold())
                            for ref in references),
                    "The Front and its projection must reference the same active model configuration")
    two_view._component(definition, front_end, front_axis, model, 1, front_id)
    parent = _parent_token(definition, front_start, front_axis)

    model_bounds = unpack_from("<6d", definition, front_axis - 386)
    outer, _, depth = model_bounds[:3]
    drawing.require(isfinite(outer) and outer > 0. and isfinite(depth) and depth > 0.
                    and drawing.close_points(model_bounds, (outer, outer, depth, -outer, -outer, 0.)),
                    "Expected the shared round patterned part's model bounds")
    x, y, view_z, front_scale = unpack_from("<4d", definition, front_axis - 757)
    two_view._placement(definition, front_axis, front_scale, (x, y), (outer, outer))
    top = _projected_top(streams, definition, child, top_name, top_id, front_id, parent, (x, y), front_scale,
                         model_bounds)
    two_view._component(definition, top_end, top.records.primary_xy, model, 2, top_id)

    attachment = drawing.edge_attachment(definition, model.name, owner_aliases=two_view.OWNER_ALIASES)
    drawing.require(front_start < attachment.edge < attachment.footer < front_axis,
                    "The patterned diameter is not owned by the parent Front")
    center_xy, radius, label = drawing._read_edge_geometry(definition, model.name, attachment)
    center = two_view._edge_center(streams, model, front_name, top_name, center_xy, radius, depth)
    drawing.radius_annotation_slot(streams[drawing.PMI], radius)
    drawing.require(drawing.near(center[2], depth) and drawing.near(label[2], view_z)
                    and drawing.near(label[2], -depth * front_scale / 2)
                    and 0. < label[0] < .297 and 0. < label[1] < .210,
                    "The Front diameter position disagrees with its model and view")
    front = drawing.PatternedDiameter(sheet.get("Name"), front_name, model.name, scale, front_scale,
                                       (x * 1000, y * 1000), tuple(value * 1000 for value in label[:2]),
                                       center, radius, attachment.pattern_stamp, attachment.cut_stamp,
                                       attachment.cap_stamp, attachment.occurrence, attachment.mirror_stamp)
    return ProjectedDrawing(front, top)
