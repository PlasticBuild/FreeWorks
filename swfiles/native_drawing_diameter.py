# SPDX-License-Identifier: LGPL-2.1-or-later
"""Recognize the measured Front reference diameter and restore its TechDraw attachment."""

from functools import lru_cache
from hashlib import sha256
from math import hypot, isclose
from pathlib import Path
from runpy import run_path
from shutil import copyfile
from time import monotonic


DISPLAY = b"moDisplayRadialDim_c"
MARKER = "FreeWorksNativeDrawingDiameter"
SOURCE_DIGEST = "FreeWorksNativeDrawingDiameterSourceHash"
MODEL_DIGEST = "FreeWorksNativeDrawingDiameterModelHash"
DIMENSION_FORMAT = "⌀%.2w"


@lru_cache(maxsize=1)
def codec():
    helper = Path(__file__).with_name("native_trial") / "drawing/diameter-placement.py"
    return run_path(str(helper))


@lru_cache(maxsize=1)
def depth_codec():
    return run_path(str(Path(__file__).with_name("native_trial") / "drawing/linked-depth.py"))


def read_position(streams, radius_mm=10.):
    if DISPLAY not in streams["Contents/Definition"]:
        return None
    if isclose(radius_mm, 10., rel_tol=0, abs_tol=1e-7):
        return codec()["read_position"](streams)
    from . import native_drawing_radius_records

    return native_drawing_radius_records.read_annotation(streams, radius_mm)


def projected_circle(view, radius_mm):
    from swstyle import drawannot

    def current():
        circles = drawannot.circles(view)
        if len(circles) == 1 and isclose(circles[0][2], radius_mm, rel_tol=0, abs_tol=1e-7):
            return circles[0]
        return None

    circle = current()
    if circle is not None:
        return circle
    from PySide import QtCore

    app = QtCore.QCoreApplication.instance()
    deadline = monotonic() + 2.
    while app is not None and monotonic() < deadline:
        # TechDraw builds projection geometry on a worker when Qt is running.
        app.processEvents(QtCore.QEventLoop.ExcludeUserInputEvents | QtCore.QEventLoop.ExcludeSocketNotifiers)
        circle = current()
        if circle is not None:
            return circle
        QtCore.QThread.msleep(2)
    raise ValueError("The Front projection did not resolve one circle with the model radius")


def attach(page, group, sheet_xy, radius_mm=10.):
    from swstyle import drawannot

    front = group.Anchor
    index, center, radius = projected_circle(front, radius_mm)
    if center.Length > 1e-7:
        raise ValueError("The projected Front edge does not match the native circle attachment")
    relative = sheet_xy[0] - group.X.Value, sheet_xy[1] - group.Y.Value
    dimension = drawannot.dimension(page, front, "Diameter", [f"Edge{index}"], relative, fmt=DIMENSION_FORMAT)
    dimension.Label = "Reference Diameter"
    drawannot.center_mark(front, center, radius, extended=False, font=False)
    page.Document.recompute()
    if "Up-to-date" not in dimension.State or len(front.SWCenterMarks) != 2:
        raise ValueError("TechDraw did not rebuild the attached reference diameter and center mark")
    return dimension


def _kept_center_mark(view, center, original_depth, current_depth):
    import FreeCAD as App
    from swstyle import drawannot

    tags = list(getattr(view, "SWCenterMarks", ()))
    anchors = list(getattr(view, "SWCenterMarkAnchors", ()))
    if len(tags) != 2 or len(anchors) != 1 or not all(view.getCosmeticEdge(tag) is not None for tag in tags):
        return False
    recorded, anchor, *_style = anchors[0].split("|")
    if recorded.split(",") != tags:
        return False
    normal, x, y = drawannot.D.view_frame(view)
    expected = drawannot._model_centre(view) + x*center.x + y*center.y
    difference = expected - App.Vector(*map(float, anchor.split(",")))
    # TechDraw stores the 3D bounding-box center when making cosmetic marks.
    # A depth-only edit shifts that center along the viewing normal.
    return (abs(difference.dot(x)) < 1e-4 and abs(difference.dot(y)) < 1e-4
            and isclose(abs(difference.dot(normal)), abs(current_depth-original_depth)/2, rel_tol=0, abs_tol=1e-4))


def shifted_annotation(paper_center, position, previous_radius, current_radius):
    ray = tuple(value - axis for value, axis in zip(position, paper_center, strict=True))
    distance = hypot(*ray)
    if distance <= 0:
        raise ValueError("The original diameter annotation needs a leader direction")
    step = 2 * (current_radius - previous_radius) / distance
    return tuple(value + step * axis for value, axis in zip(position, ray, strict=True))


def write(doc, target, published, cylinder_dimensions, same_solid, author_model):
    from . import native_drawing, native_front_top_drawing

    source = Path(doc.Meta["FreeWorksSource"]).resolve(strict=True)
    if (published.resolve() == source or published.name.casefold() != source.name.casefold()
            or sha256(source.read_bytes()).hexdigest() != doc.Meta[SOURCE_DIGEST]):
        raise ValueError("Use the unchanged native source and save the measured drawing with its original name in a new folder")
    source_drawing = native_drawing.read_drawing(source)
    dimension, = [obj for obj in doc.Objects if obj.TypeId == "TechDraw::DrawViewDimension"]
    page, front, body, top_y = native_front_top_drawing.recipe(doc, cylinder_dimensions, diameter=dimension,
                                                               linked_depth=True, linked_radius=True)
    if (source_drawing.diameter_xy_mm is None or page.Label != source_drawing.sheet or front.Label != source_drawing.view
            or not native_front_top_drawing.close(top_y, source_drawing.top_y_mm)):
        raise ValueError("Keep the original sheet, view placement and projected Top alignment")
    radius, depth = cylinder_dimensions(body)
    index, center, _projected_radius = projected_circle(front, radius)
    if (dimension.Type != "Diameter" or dimension.MeasureType != "Projected" or dimension.Arbitrary
            or dimension.FormatSpec != DIMENSION_FORMAT or dimension.ArbitraryTolerances or dimension.TheoreticalExact
            or dimension.Inverted or dimension.AngleOverride or dimension.References3D or dimension.OverTolerance.Value
            or dimension.UnderTolerance.Value or dimension.ExpressionEngine
            or dimension.References2D != [(front, (f"Edge{index}",))]
            or center.Length > 1e-7
            or not _kept_center_mark(front, center, source_drawing.top_depth_mm, depth)):
        raise ValueError("The original reference diameter, edge attachment and center mark must stay intact")
    model = native_drawing._model_path(source, source_drawing.model_leaf)
    model_digest = sha256(model.read_bytes()).hexdigest()
    if doc.Meta.get(MODEL_DIGEST, codec()["PART_DIGEST"]) != model_digest:
        raise ValueError("Reopen the native drawing after its linked model changes")
    group, = [obj for obj in page.Views if obj.TypeId == "TechDraw::DrawProjGroup"]
    position = group.X.Value + dimension.X.Value, group.Y.Value + dimension.Y.Value
    companion = target.with_name(native_front_top_drawing.MODEL)
    radius_edit = not native_front_top_drawing.close(radius, source_drawing.top_radius_mm)
    depth_edit = not native_front_top_drawing.close(depth, source_drawing.top_depth_mm)
    if radius_edit or (depth_edit and not native_front_top_drawing.close(source_drawing.top_radius_mm, 10.)):
        from . import native_drawing_radius_records

        automatic = shifted_annotation(source_drawing.view_xy_mm, source_drawing.diameter_xy_mm,
                                       source_drawing.top_radius_mm, radius)
        if not any(native_front_top_drawing.values_match(position, item)
                   for item in (source_drawing.diameter_xy_mm, automatic)):
            raise ValueError("Keep the original diameter leader placement while changing the linked radius")
        driving_radius = body.Tip.Profile[0].getDatum(0).Value
        depth_change = ({"old_depth_mm": source_drawing.top_depth_mm, "new_depth_mm": depth} if depth_edit else {})
        native_drawing_radius_records.write(source, target, front.Label, source_drawing.top_radius_mm, driving_radius,
                                            **depth_change)
        edited = native_drawing.read_drawing(target)
        if not (native_front_top_drawing.values_match((edited.top_radius_mm, edited.top_depth_mm), (radius, depth))
                and native_front_top_drawing.values_match(edited.diameter_xy_mm, automatic)):
            raise ValueError("Saved native projection or diameter does not match the linked radius")
        author_model(body, companion)
        return
    if not native_front_top_drawing.close(radius, 10.):
        raise ValueError("Choose a linked radius or Pad depth edit for the current drawing layout")
    if not depth_edit:
        if not same_solid(body, model):
            raise ValueError("An annotation placement edit must keep the original editable linked solid")
        codec()["write_diameter"](source, target, position, model_digest=model_digest)
        copyfile(model, companion)
        return
    if not native_front_top_drawing.values_match(position, source_drawing.diameter_xy_mm):
        raise ValueError("Keep the original reference diameter position while editing the linked Pad")
    depth_codec()["write"](source, target, front.Label, source_drawing.top_depth_mm, depth)
    edited = native_drawing.read_drawing(target)
    if not native_front_top_drawing.close(edited.top_depth_mm, depth):
        raise ValueError("Saved projection depth does not match the edited linked Pad")
    author_model(body, companion)
