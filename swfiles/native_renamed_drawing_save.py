# SPDX-License-Identifier: LGPL-2.1-or-later
"""Publish an edited native Top view with its verified renamed sidecar."""

from dataclasses import replace
from hashlib import sha256
from pathlib import Path

from . import native_drawing, native_drawing_copy_refs as refs, native_front_top_drawing as top
from .sldtree.container import read_streams


def write(doc, staged, published, cylinder_dimensions, same_solid):
    from .native_drawing_top_edit import rewrite

    source = Path(doc.Meta["FreeWorksSource"])
    refs.require(source.resolve() != published.resolve()
                 and (not published.exists() or not published.samefile(source)),
                 "Use a new drawing file for the renamed view edit")
    data = source.read_bytes()
    refs.require(sha256(data).hexdigest() == doc.Meta.get(refs.SOURCE_DIGEST),
                 "The renamed drawing source changed after Open")
    kind, streams = read_streams(data)
    layout = native_drawing._read_drawing_streams(streams)
    refs.require(kind == "modern" and layout.model_reference and layout.front_center_mark
                 and layout.model_leaf == doc.Meta[refs.MARKER],
                 "The renamed drawing no longer describes the opened marked pair")
    model = native_drawing._model_path(source, layout.model_leaf)
    sidecar = refs.verify_sidecar(layout.model_reference, model)
    refs.require(sha256(sidecar).hexdigest() == doc.Meta.get(refs.MODEL_DIGEST),
                 "The renamed drawing's adjacent model changed after Open")
    page, front, body, ordinate = top.recipe(doc, cylinder_dimensions)
    refs.require(page.Label == layout.sheet and front.Label == layout.view and same_solid(body, model),
                 "The renamed drawing must retain its sheet, Front view and linked model")
    top.check_center_mark(front, layout.top_radius_mm)

    candidate = rewrite(data, ordinate)
    output_kind, output_streams = read_streams(candidate)
    check = native_drawing._read_drawing_streams(output_streams)
    refs.require(output_kind == kind and top.close(check.top_y_mm, ordinate)
                 and top.close(check.top_depth_mm, layout.top_depth_mm)
                 and replace(check, top_y_mm=layout.top_y_mm, top_depth_mm=layout.top_depth_mm) == layout,
                 "The edited drawing does not reproduce the original views, attachment and part link")
    refs.require(source.read_bytes() == data and model.read_bytes() == sidecar,
                 "The renamed drawing pair changed during Save As")
    with staged.with_name(model.name).open("xb") as stream:
        stream.write(sidecar)
    with staged.open("xb") as stream:
        stream.write(candidate)
