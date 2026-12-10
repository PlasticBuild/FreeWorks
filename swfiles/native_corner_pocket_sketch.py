# SPDX-License-Identifier: LGPL-2.1-or-later
"""Match editable rectangle dimensions to their original native sketch-point records."""
from functools import partial
from math import isclose

from .native_body_position import require
from .native_body_combine_save import _normalize_sketch_edges
from .native_rectangle_constraints import inspect_rectangle_constraints


def source_dimensions(tree):
    sketches = [f["sketch"] for f in tree["features"] if "sketch" in f]
    if len(sketches) != 2:
        return ()
    result = []
    for sketch in sketches:
        if sketch.get("rectangle_anchor", {}).get("kind") != "origin" or len(sketch["dimensions"]) != 2:
            return ()
        axes = {d.get("axis"): d for d in sketch["dimensions"]}
        for axis, pair in (("x", [0, 3]), ("y", [3, 1])):
            dim = axes.get(axis)
            if not dim or not dim.get("driving") or dim.get("point_ids") != pair:
                return ()
            result.append(dim)
    return tuple(result)


def _normalize(root, width, height):
    # Keep per-segment endpoint ownership, geometry flags, leader layout, all
    # other constraints and all document properties in the normal fingerprint.
    _normalize_sketch_edges(root, (width.value_mm, height.value_mm), (0., 0.))
    rows = root.findall(".//Property[@name='Constraints']//Constrain")
    for bound in (width, height):
        row = rows[bound.constraint_index]
        require(row.get("Name") == bound.name and row.get("IsDriving") == "1" and row.get("IsActive") == "1",
                "The saved corner dimension has a different owner or constraint mode")
        row.set("Value", bound.role)


def inspect(body, original, *, pocket=None):
    tip = body.Tip if pocket is None else pocket
    sketches = (tip.BaseFeature.Profile[0], tip.Profile[0])
    values, normalizers = [], {}
    for index, sk in enumerate(sketches):
        bounds = inspect_rectangle_constraints(sk)
        require(sk.FullyConstrained and len(bounds.coincident_links) == 5 and not sk.ExpressionEngine
                and isclose(bounds.x_min, 0., abs_tol=1e-7) and isclose(bounds.y_min, 0., abs_tol=1e-7),
                "Keep both rectangle profiles fully constrained to the origin")
        for now, native in zip((bounds.width, bounds.height), original[2*index:2*index+2], strict=True):
            edge, start, end = native["edge_points"]
            require(now.name == native["name"].split("@", 1)[0]
                    and (now.first, now.first_pos, now.second, now.second_pos) == (edge, start, edge, end),
                    "A native sketch dimension changed name or endpoint")
            values.append(now.value_mm)
        normalizers[sk.Name] = partial(_normalize, width=bounds.width, height=bounds.height)
    return tuple(values), normalizers
