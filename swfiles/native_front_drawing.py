# SPDX-License-Identifier: LGPL-2.1-or-later
"""Author a fresh A4 TechDraw sheet for the measured R10 Front-view recipe."""

from functools import lru_cache
from math import isclose
from pathlib import Path
from runpy import run_path

import FreeCAD as App


def writer_path():
    return (Path(__file__).with_name("native_trial") / "cylinder_core" /
            "drawing-native-records" / "front" / "write-front-view.py")


@lru_cache(maxsize=1)
def _writer():
    return run_path(str(writer_path()))


def matches_authoring(doc):
    if doc is None or doc.Meta.get("FreeWorksSourceKind") or not writer_path().is_file():
        return False
    pages = [obj for obj in doc.Objects if obj.TypeId == "TechDraw::DrawPage"]
    return len(pages) == 1 and any(view.TypeId == "TechDraw::DrawViewPart" for view in pages[0].Views)


def close(actual, expected):
    return isclose(actual, expected, rel_tol=0, abs_tol=1e-7)


@lru_cache(maxsize=1)
def _marked_partition():
    from .native_front_top_drawing import center_mark_partition

    return center_mark_partition(10, 15)


def has_bound_center_mark(definition, data, model):
    from . import native_front_top_drawing as top
    from .sldtree.container import read_streams

    if (model.name.casefold() != top.MODEL.casefold() or not close(data.view_scale, 2)
            or data.note != top.NOTE or top.CENTER_MARK not in definition):
        return False
    _, part_streams = read_streams(model.read_bytes())
    if part_streams.get("Contents/Config-0-Partition") != _marked_partition():
        return False
    return top.read_center_mark(definition, top.writer()["FORMAT"], .01, .015,
                                front_xy=tuple(value / 1000 for value in data.view_xy_mm),
                                expected_selector=302, require_producer=True)


def _detail_recipe(page, view, child, body, marked):
    if (not marked or page.Label != "CheckA4" or view.Label != "Front XY"
            or not close(view.X.Value, 122.75) or not close(view.Y.Value, 81.625)
            or child.BaseView != view or list(child.Source) != [body]
            or child.Reference != "A" or child.Label not in ("Detail A", "Detail View A (4 : 1)")
            or child.ScaleType != "Custom" or not close(child.Scale, 4)
            or child.Direction != view.Direction or child.XDirection != view.XDirection
            or not close(child.Rotation, 0) or child.AnchorPoint != App.Vector(8, 0, 0)
            or not close(child.Radius, 8) or not close(child.X.Value, 189.21528239130653)
            or not close(child.Y.Value, 81.6565621153457)):
        raise ValueError("The standalone Detail writer requires Detail A at the measured 4:1 placement on the marked Front")


def write(doc, staged_destination, published, author_part, cylinder_dimensions, *, author_marked_part=None):
    from .native_empty_drawing import blank_svg
    from . import native_front_top_drawing as top

    page, = [obj for obj in doc.Objects if obj.TypeId == "TechDraw::DrawPage"]
    view, = [item for item in page.Views if item.TypeId == "TechDraw::DrawViewPart"]
    note, = [item for item in page.Views if item.TypeId == "TechDraw::DrawViewAnnotation"]
    extra = [item for item in page.Views if item not in (view, note)]
    template = page.Template
    if (len(extra) > 1 or (extra and extra[0].TypeId != "TechDraw::DrawViewDetail") or template is None
            or Path(template.Template).resolve() != blank_svg().resolve()
            or not close(page.Scale, 2) or not close(view.Scale, 2)
            or page.ProjectionType != "Third angle"
            or view.Direction != App.Vector(0, 0, 1) or view.XDirection != App.Vector(1, 0, 0)
            or not close(view.Rotation, 0)):
        raise ValueError("Expected one blank landscape A4 sheet and one 2:1 orthogonal Front view")
    if note.Text != ["RECHECK R10!"] or not close(note.X.Value, 199) or not close(note.Y.Value, 143):
        raise ValueError("Expected the measured RECHECK R10! note at (199, 143) mm")

    body, = view.Source
    if body.TypeId != "PartDesign::Body" or body.Document != doc:
        raise ValueError("The Front view needs one local editable PartDesign body")
    radius, depth = cylinder_dimensions(body)
    sketch = body.Tip.Profile[0]
    circle = sketch.Geometry[0]
    frame = sketch.getGlobalPlacement()
    center = frame.multVec(circle.Center)
    normal = frame.Rotation.multVec(circle.Axis)
    if not (close(radius, 10) and close(depth, 15)
            and close(center.Length, 0) and close((normal - App.Vector(0, 0, 1)).Length, 0)):
        raise ValueError("Expected a centered driving R10 sketch and a 15 mm blind Pad")

    writer = _writer()
    placement = (view.X.Value, view.Y.Value)
    writer["PLACEMENT"]["assert_on_page"](placement)
    marked = bool(getattr(view, "SWCenterMarks", ()) or getattr(view, "SWCenterMarkAnchors", ()))
    if extra:
        _detail_recipe(page, view, extra[0], body, marked)
    if marked:
        top.check_center_mark(view, radius)
        if author_marked_part is None:
            raise ValueError("The standalone Front center-mark writer is unavailable")
        model = staged_destination.with_name(top.MODEL)
        author_marked_part(body, model)
    else:
        model = staged_destination.with_name(staged_destination.stem + "-Model.SLDPRT")
        author_part(body, model)
    if not extra:
        writer["write"](staged_destination, model, sheet=page.Label, view=view.Label, xy_mm=placement,
                        reference_directory=published.parent)
        return

    from .detail_author import add_detail
    from .native_drawing import _read_drawing_streams

    values = writer["identity"](staged_destination, model, sheet=page.Label, view=view.Label,
                                reference_directory=published.parent)
    streams = add_detail(writer["make_streams"](values, xy_mm=placement))
    payload = writer["EMPTY"]["NATIVE"]["build"](streams)
    parsed = writer["EMPTY"]["ARCHIVE"]["parse_archive"](payload)
    restored = {name: item.expanded for name, item in parsed.streams.items()}
    if restored != streams or _read_drawing_streams(restored).detail is None:
        raise ValueError("The authored Detail failed native stream readback")
    with staged_destination.open("xb") as file:
        file.write(payload)
