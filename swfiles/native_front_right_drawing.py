# SPDX-License-Identifier: LGPL-2.1-or-later
"""Author a fresh native A4 Front and aligned Right projection group."""

from functools import lru_cache
from math import isclose
from pathlib import Path
from runpy import run_path

import FreeCAD as App


def writer_path():
    return (Path(__file__).with_name("native_trial") / "cylinder_core" /
            "drawing-native-records" / "front-right" / "write-front-right.py")


@lru_cache(maxsize=1)
def writer():
    return run_path(str(writer_path()))


def matches_authoring(doc):
    if doc is None or doc.Meta.get("FreeWorksSourceKind") or not writer_path().is_file():
        return False
    from .native_export import _cylinder_dimensions

    try:
        recipe(doc, _cylinder_dimensions)
    except (AttributeError, TypeError, ValueError):
        return False
    return True


def close(actual, nominal):
    return isclose(actual, nominal, rel_tol=0, abs_tol=1e-7)


def recipe(doc, cylinder_dimensions):
    from .native_empty_drawing import blank_svg

    page, = [obj for obj in doc.Objects if obj.TypeId == "TechDraw::DrawPage"]
    group, = [item for item in page.Views if item.TypeId == "TechDraw::DrawProjGroup"]
    note, = [item for item in page.Views if item.TypeId == "TechDraw::DrawViewAnnotation"]
    front = group.Anchor
    right, = [view for view in group.Views if view != front]
    template = page.Template
    if (len(page.Views) != 2 or len(group.Views) != 2 or template is None
            or Path(template.Template).resolve() != blank_svg().resolve()
            or not close(page.Scale, 2) or not close(group.Scale, 2)
            or page.ProjectionType != "Third angle" or group.ProjectionType != "Third angle"
            or (front.Direction - App.Vector(0, 0, 1)).Length >= 1e-8
            or (front.XDirection - App.Vector(1, 0, 0)).Length >= 1e-8
            or (right.Direction - App.Vector(1, 0, 0)).Length >= 1e-8
            or (right.XDirection - App.Vector(0, 0, -1)).Length >= 1e-8
            or not close(group.Rotation, 0)):
        raise ValueError("Expected one A4 sheet with one 2:1 orthogonal Front and Right projection pair")

    codec = writer()
    spec = codec["SPEC"]
    if (right.Label != spec["RIGHT"] or not close(group.X.Value, spec["FRONT_X"])
            or not all(close(position, 0) for position in (front.X.Value, front.Y.Value, right.Y.Value))):
        raise ValueError("The measured layout requires the Front at X=160.5 and the aligned FreeWorks-Right child")
    if note.Text != [spec["NOTE"]] or not close(note.X.Value, 199) or not close(note.Y.Value, 143):
        raise ValueError("Expected the measured RECHECK R10! note at (199, 143) mm")

    body, = group.Source
    if body.TypeId != "PartDesign::Body" or body.Document != doc:
        raise ValueError("The group needs one local editable PartDesign body")
    radius, depth = cylinder_dimensions(body)
    if not (close(radius, 10) and close(depth, 15)):
        raise ValueError("Expected a driving R10 sketch and 15 mm blind Pad")
    sketch = body.Tip.Profile[0]
    circle = sketch.Geometry[0]
    frame = sketch.getGlobalPlacement()
    center = frame.multVec(circle.Center)
    axis = frame.Rotation.multVec(circle.Axis)
    if center.Length >= 1e-8 or (axis - App.Vector(0, 0, 1)).Length >= 1e-8:
        raise ValueError("The generated drawing requires the centered XY cylinder")
    expected_objects = (page, template, group, front, right, note, body, body.Origin,
                        *body.Origin.OriginFeatures, sketch, body.Tip)
    folders = [obj for obj in doc.Objects if getattr(obj, "SWAnnotationsFolder", False)]
    if len(folders) > 1 or {obj.Name for obj in doc.Objects} != {obj.Name for obj in (*expected_objects, *folders)}:
        raise ValueError("The recipe supports only the two views, one sheet note, and their single source body")
    return page, group, front, right, body


def write(doc, staged_destination, published, author_part, cylinder_dimensions):
    page, group, front, right, body = recipe(doc, cylinder_dimensions)
    codec = writer()
    model = staged_destination.with_name(codec["SPEC"]["MODEL"])
    author_part(body, model)
    codec["write"](staged_destination, model, sheet=page.Label, view=front.Label,
                   right_x_mm=group.X.Value + right.X.Value, shared_y_mm=group.Y.Value,
                   reference_directory=published.parent)
