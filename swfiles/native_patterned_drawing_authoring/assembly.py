# SPDX-License-Identifier: LGPL-2.1-or-later
"""Assemble typed segments for the measured patterned Front drawing."""

from dataclasses import dataclass
from math import isfinite
from pathlib import PureWindowsPath
from struct import pack, unpack_from


@dataclass(frozen=True, kw_only=True)
class DefinitionSegments:
    prefix: bytes
    rd1: bytes
    center_mark: bytes
    projection_plane: bytes
    managers: bytes
    model_owner_and_holes: bytes
    end_model_edges: bytes
    style_tail: bytes


@dataclass(frozen=True, kw_only=True)
class DrawingParameters:
    drawing_leaf: str
    model_leaf: str
    sheet: str
    view: str
    radius_m: float
    label_xy_mm: tuple[float, float]
    view_xy_mm: tuple[float, float] = (140., 102.)
    model_center_m: tuple[float, float, float] | None = None
    pattern_instances: int | None = None
    identity: str | None = None
    view_scale: float = 1.


def _record_order(pattern, payload, names):
    offsets = tuple(pattern.unique(payload, pattern.declaration(name)) for name in names)
    pattern.require(offsets[0] == 0 and all(a < b for a, b in zip(offsets, offsets[1:])),
                    f"Unexpected Definition segment boundary or ownership for {names[0]}")
    return offsets


def _check_model_rosters(pattern, segments, parameters, *, two_views=False):
    model = PureWindowsPath(parameters.model_leaf)
    owner = model.stem + "$$0"
    holes = segments.model_owner_and_holes
    _model, array, hole = _record_order(pattern, holes, ("moReferenceModel_c", "suObArray", "moHoleWizardInfo_c"))
    title, _ = pattern._wide(holes, 101)
    linked_owner, array_end = pattern._wide(holes, array + len(pattern.declaration("suObArray")) + 6)
    count, array_index = unpack_from("<2I", holes, array_end)
    expected = parameters.pattern_instances
    pattern.require(title == model.stem and linked_owner == owner and hole == array_end + 8
                    and count in (3, 4, 5) and array_index > 0 and (expected is None or count == expected + 1),
                    "The typed view owner and projected hole count disagree")
    start = hole + len(pattern.declaration("moHoleWizardInfo_c"))
    width = 290 + 4 + len(owner.encode("utf-16-le"))
    pattern.require(len(holes) == start + count * width + 2 * (count - 1),
                    "The hole list does not end at the model-edge roster")
    for index in range(count):
        entry = start + index * (width + 2)
        diameter, = unpack_from("<d", holes, entry + 156)
        name, end = pattern._wide(holes, entry + 286)
        after, = unpack_from("<I", holes, end)
        pattern.require(name == owner and pattern.near(diameter, 2 * parameters.radius_m)
                        and after == (1 if index == count - 1 else array_index + 2 * (index + 1)),
                        "Inconsistent typed hole owner, diameter or list reference")
    roster = segments.end_model_edges
    roster_owner, end = pattern._wide(roster, 0)
    length, = unpack_from("<I", roster, end)
    stem, end = pattern._wide(roster, end + 4)
    first_object, = unpack_from("<I", roster, end)
    pattern.require(roster_owner == owner and stem == model.stem.lower()
                    and length == count + (3 if two_views else 2) and first_object == count + 5,
                    "The projected model-edge roster contradicts its own model or hole count")


def _check_parameters(pattern, parameters):
    label = parameters.label_xy_mm
    center = parameters.model_center_m
    view = parameters.view_xy_mm
    count = parameters.pattern_instances
    pattern.require(isfinite(parameters.radius_m) and parameters.radius_m > 0
                    and len(label) == 2 and all(isfinite(value) and 0 < value < 300 for value in label)
                    and len(view) == 2 and all(isfinite(value) and 0 < value < 300 for value in view)
                    and (center is None or len(center) == 3 and all(map(isfinite, center)) and center[2] > 0)
                    and (count is None or type(count) is int and count in (2, 3, 4)),
                    "Expected measured Front, bore and paper-label operands")


def assemble_definition(segments: DefinitionSegments, parameters: DrawingParameters, *, two_views=False) -> bytes:
    """Join all eight Definition segments and cross-check their live-model operands."""
    from .. import native_patterned_drawing as pattern

    _check_parameters(pattern, parameters)
    parts = (segments.prefix, segments.rd1, segments.center_mark, segments.projection_plane,
             segments.managers, segments.model_owner_and_holes, segments.end_model_edges, segments.style_tail)
    pattern.require(all(type(part) is bytes and part for part in parts), "All eight Definition segments are required")
    pattern.require(segments.prefix.startswith(pack("<3I", 80, 6, 50))
                    and segments.prefix.startswith(pattern.declaration("moHeader_c"), 53),
                    "Expected the measured embedded drawing Header2 prefix")
    _record_order(pattern, segments.rd1, ("moDisplayRadialDim_c", "moRefDimHandle_c", "moDimBackupDef_c"))
    _record_order(pattern, segments.center_mark, ("moDisplayProfileFeature_c", "moDisplayCenterMarkSym_c",
                                                   "moDisplayCmarkNode_c", "moDisplayCmarkConnector_c"))
    _record_order(pattern, segments.projection_plane, ("moDrawingRefPlnData_c",))
    _record_order(pattern, segments.managers, ("moRelMgr_c", "moSketchBlockMgr_c", "moDrwCompPropMgr_c"))
    _record_order(pattern, segments.style_tail, ("uoSketch", "moISO_c", "moLineStyle_c", "moBomInfoMgr_c"))
    _check_model_rosters(pattern, segments, parameters, two_views=two_views)
    result = b"".join(parts)

    model = pattern.external_model(result, 53, b"\x3a\x80" if two_views else b"\x2e\x80")
    view_class = pattern.declaration("moAbsoluteView")
    view, _ = pattern._wide(result, pattern.unique(result, view_class) + len(view_class) + 4)
    front = pattern.unique(result, "*Front".encode("utf-16-le"))
    view_xy = unpack_from("<2d", result, front - 757)
    stored_scale, = unpack_from("<d", result, front - 733)
    pattern.read_view_scale_ratio(result, front - 568, stored_scale)
    if two_views:
        from ..native_patterned_two_view_drawing import OWNER_ALIASES

        attachment = pattern.edge_attachment(result, model.name, owner_aliases=OWNER_ALIASES)
        xy, radius, label = pattern._read_edge_geometry(result, model.name, attachment)
    else:
        xy, radius, label, *_stamps = pattern.read_edge_selection(result, model.name)
    center = (*xy, -2 * label[2] / stored_scale)
    pattern.require(model.name == parameters.model_leaf and view == parameters.view
                    and pattern.near(radius, parameters.radius_m)
                    and pattern.close_points(label[:2], tuple(value / 1000 for value in parameters.label_xy_mm))
                    and pattern.close_points(view_xy, tuple(value / 1000 for value in parameters.view_xy_mm))
                    and stored_scale == parameters.view_scale
                    and (parameters.model_center_m is None or pattern.close_points(center, parameters.model_center_m)),
                    "The joined Definition contradicts the drawing or model parameters")
    return result


def assemble(segments: DefinitionSegments, parameters: DrawingParameters, *, emit_envelope) -> bytes:
    """Assemble a checked Definition and serialize it with the supplied envelope emitter."""
    from .. import native_patterned_drawing as pattern

    definition = assemble_definition(segments, parameters)
    archive = emit_envelope(definition, drawing_leaf=parameters.drawing_leaf, model_leaf=parameters.model_leaf,
                            sheet=parameters.sheet, view=parameters.view, radius_m=parameters.radius_m,
                            identity=parameters.identity)
    kind, streams = pattern.read_streams(archive)
    pattern.require(kind == "modern" and streams.get(pattern.DEFINITION) == definition,
                    "The authored archive did not preserve its checked Definition")
    readback = pattern.read(streams)
    pattern.require((readback.sheet, readback.view, readback.model_leaf) ==
                    (parameters.sheet, parameters.view, parameters.model_leaf)
                    and pattern.near(readback.radius_m, parameters.radius_m)
                    and readback.view_scale == parameters.view_scale
                    and pattern.close_points(readback.label_xy_mm, parameters.label_xy_mm, tol=1e-9)
                    and pattern.close_points(readback.view_xy_mm, parameters.view_xy_mm, tol=1e-9),
                    "The authored envelope changed the qualified drawing state")
    return archive
