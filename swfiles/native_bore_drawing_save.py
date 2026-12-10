# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save the measured Delete Face diameter and its editable linked part."""

from dataclasses import replace
from hashlib import sha256
import json
from math import hypot, isfinite
from pathlib import Path
from struct import pack_into, unpack_from

from . import native_bore_drawing as bore, native_delete_patch as patch, native_patterned_drawing as drawing
from .native_patterned_cut_radius_records import archive_codec
from .native_patterned_drawing_label_records import leader
from .native_patterned_drawing_save import _omit_previews, _pack_refs
from .native_ujoint_bundle import _model_state


MARKER = "FreeWorksNativeBoreDrawing"


def _view_objects(page):
    view, = (obj for obj in page.Views if obj.TypeId == "TechDraw::DrawViewPart")
    dimension, = (obj for obj in page.Views if obj != view)
    drawing.require(dimension.TypeId == "TechDraw::DrawViewDimension"
                    or (dimension.TypeId == "TechDraw::DrawViewAnnotation" and dimension.Name == "DanglingDiameter"),
                    "Expected the original bore diameter or its dangling callout")
    return view, dimension


def _fingerprint(doc, body, dimension):
    allowed = patch.editable_depth_properties(body)
    allowed[dimension.Name] = {"X", "Y"}
    return _model_state(doc, editable_properties=allowed)


def remember(doc, path, model, body, page):
    try:
        source_state = patch.source_state(body, model)
        if source_state is None:
            return
        _, dimension = _view_objects(page)
        state = dict(source=sha256(path.read_bytes()).hexdigest(), stock=source_state,
                     depth=patch.timeline_terminal(body).BaseFeature.BaseFeature.Length.Value,
                     model=_fingerprint(doc, body, dimension))
    except (AttributeError, KeyError, OSError, RuntimeError, TypeError, ValueError):
        return
    doc.Meta = {**doc.Meta, MARKER: json.dumps(state, sort_keys=True)}


def _move_label(definition, data, position):
    attach = bore.edge_attachment(definition, data.model_leaf)
    label = drawing.unique(definition, drawing.declaration("moDisplayRadialDim_c")) + 446
    target = tuple(value / 1000 for value in position)
    original = unpack_from("<2d", definition, label)
    if drawing.close_points(original, target):
        return definition
    active = attach.footer + 236
    u, v, side, ratio, gap = unpack_from("<5d", definition, active)
    radius = data.radius_m
    drawing.require(all(map(isfinite, (u, v, ratio, gap))) and u > 0 and v > 0 and side == 0
                    and drawing.near(hypot(u, v), 1.) and ratio > 1
                    and drawing.near(gap, (ratio - 1) * radius), "Unmeasured native radius leader")
    length = ratio * radius * data.view_scale
    center = (original[0] - length * u, original[1] - length * v)
    result = bytearray(definition)
    pack_into("<2d", result, label, *target)
    # A native label move replaces the live leader and retains the backup.
    pack_into("<5d", result, active, *leader(target, center, radius, data.view_scale))
    return bytes(result)


def rewrite(payload, position):
    codec = archive_codec()
    parse = codec["parse_archive"]
    archive = parse(payload)
    streams = {name: entry.expanded for name, entry in archive.streams.items()}
    data = bore.read(streams)
    definition = _move_label(streams[drawing.DEFINITION], data, position)
    updates = _pack_refs(streams, definition, data, read_attachment=bore.edge_attachment)
    written = codec["rewrite_archive"](archive, updates, relocate=True)
    rebuilt = parse(_omit_previews(parse(written), parse))
    checked = {name: entry.expanded for name, entry in rebuilt.streams.items()}
    readback = bore.read(checked)
    drawing.require(drawing.close_points(readback.label_xy_mm, position, 1e-8)
                    and drawing.close_points(readback.center_m[:2], data.center_m[:2])
                    and replace(readback, label_xy_mm=data.label_xy_mm, center_m=data.center_m) == data,
                    "The saved native drawing changed its linked rim or view")
    return rebuilt.data


def write(doc, target, published):
    from .native_drawing import _model_path

    state = json.loads(doc.Meta[MARKER])
    source = Path(doc.Meta["FreeWorksSource"]).resolve(strict=True)
    drawing.require(published.name.casefold() == source.name.casefold()
                    and published.parent.resolve() != source.parent,
                    "Save the native bore drawing under its original name in a different folder")
    original = source.read_bytes()
    drawing.require(sha256(original).hexdigest() == state["source"], "The drawing source changed after Open")
    _, streams = drawing.read_streams(original)
    data = bore.read(streams)
    part = _model_path(source, data.model_leaf)
    member = part.read_bytes()
    drawing.require(sha256(member).hexdigest() == state["stock"][patch.SOURCE],
                    "The linked native part changed after Open")

    page, = (obj for obj in doc.Objects if obj.TypeId == "TechDraw::DrawPage")
    view, dimension = _view_objects(page)
    body, = view.Source
    terminal = patch.timeline_terminal(body)
    if dimension.TypeId == "TechDraw::DrawViewDimension":
        current = replace(data, center_m=(*data.center_m[:2], body.Shape.BoundBox.ZMax / 1000))
        edge = drawing.projected_bore(view, current)
        drawing.require(body.Tip == terminal and dimension.References2D == [(view, (f"Edge{edge}",))],
                        "Keep the original projected bore edge on the reference diameter")
        position = (view.X.Value + dimension.X.Value, view.Y.Value + dimension.Y.Value)
    else:
        drawing.require(body.Tip != terminal and dimension.Text == [f"⌀{data.radius_m * 2000:g}"],
                        "Keep the original dangling diameter value")
        position = (dimension.X.Value, dimension.Y.Value)
    drawing.require(_fingerprint(doc, body, dimension) == state["model"],
                    "Keep the original drawing view and editable part while changing the diameter label or Pad depth")
    saved = rewrite(original, position)
    companion = target.with_name(part.name)
    if terminal.BaseFeature.BaseFeature.Length.Value != state["depth"]:
        patch.write_from_source(body, companion, part, state["stock"])
    else:
        companion.write_bytes(member)
    drawing.require(source.read_bytes() == original and part.read_bytes() == member,
                    "A native source file changed during drawing Save As")
    target.write_bytes(saved)
