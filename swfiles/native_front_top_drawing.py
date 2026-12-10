# SPDX-License-Identifier: LGPL-2.1-or-later
"""Offline Open and Save As for the guarded A4 Front and Top experiment."""

from functools import lru_cache
from math import hypot, isclose
from pathlib import Path, PureWindowsPath
from runpy import run_path
from shutil import copyfile
from struct import unpack_from

import FreeCAD as App


MARKER = "FreeWorksExperimentalTop"
TOP_LABEL = "FreeWorks-Top01"
MODEL = "FreeWorks-Drawing-Cylinder-R10.SLDPRT"
NOTE = "RECHECK R10!"
FRONT_PAPER = (160.5, 105.5)
CENTER_MARK = b"moDisplayCenterMarkSym_c"
FRONT_AXIS = "*Front".encode("utf-16-le")


def writer_path():
    return (Path(__file__).with_name("native_trial") /
            "cylinder_core/drawing-native-records/front-top/write-cylinder-top-control.py")


@lru_cache(maxsize=1)
def writer():
    return run_path(str(writer_path()))


@lru_cache(maxsize=1)
def fresh_writer():
    resource = Path(__file__).with_name("native_trial") / "drawing/write-fresh-radius-top.py"
    return run_path(str(resource))


def close(first, second):
    return isclose(first, second, rel_tol=0, abs_tol=1e-7)


def values_match(first, second):
    return all(close(a, b) for a, b in zip(first, second, strict=True))


def validate_y(y):
    if not FRONT_PAPER[1] < y <= 190.8:
        raise ValueError("Keep the aligned Top view above its Front parent and inside the A4 sheet")


def center_mark_partition(radius_mm, depth_mm):
    from .sw2fc import xt

    resource = (Path(__file__).with_name("native_trial") / "cylinder_core" / "drawing-native-records" /
                "front-top" / "center-mark-join" / "center-mark-cylinder-partition.py")
    if not resource.is_file():
        raise ValueError("The standalone drawing center-mark writer is unavailable")
    return run_path(str(resource))["frame"](radius_mm, depth_mm, Path(xt.__file__))


def read_center_mark(definition, fmt, radius, depth, *, native_copy=False,
                     front_xy=(.1605, .1055), expected_selector=508, require_producer=False):
    """Qualify the generated native center mark against its actual cylinder rim."""
    mark = fmt["unique"](definition, CENTER_MARK)
    axis = fmt["unique"](definition, FRONT_AXIS)
    markers = (b"moCenterMarkSym_c", b"moEdgeRef_c", b"moEndFaceSurfIdRep_c",
               b"moFR_c", b"moFromSktEntSurfIdRep_c")
    if (definition[mark-6:mark] != b"\xff\xff\x01\x00\x18\x00"
            or any(definition.count(model, mark, axis) != 1 for model in markers)):
        raise ValueError("Expected one native Front center mark bound to its model edge")
    symbol, edge, end_face, reference, sketch = (definition.index(model, mark, axis) for model in markers)
    if not mark < symbol < edge < end_face < reference < sketch < axis:
        raise ValueError("Unexpected native center mark Class and model-reference order")
    edge_ref = edge + len(markers[1])
    ns1, ns2 = unpack_from("<2Q", definition, edge_ref + 20)
    format_id, reserved, kind, size, selector = unpack_from("<5I", definition, edge_ref)
    # A native save reallocates the selector while retaining the namespace and producer.
    if (not ns1 or ns1 != ns2 or (format_id, reserved, kind, size) != (1, 0, 4, 768)
            or not (selector != 0 if native_copy else selector == expected_selector)):
        raise ValueError("Unexpected native cylinder edge selector for the Front center mark")
    if native_copy or require_producer:
        producer = sketch + len(markers[4]) + 6
        if ns1 != 0x54B249AD2594C37D or any(unpack_from("<2I", definition, producer + delta) !=
                                             (33, 0x6B0A8791) for delta in (0, 20, 40)):
            raise ValueError("The center mark lost the measured native model face producer")
    reference += len(markers[3])
    path = definition.index(b"\xff\xfe\xff", reference, reference+12)
    count = definition[path+3]
    leaf = PureWindowsPath(definition[path+4:path+4+2*count].decode("utf-16-le")).name
    local = unpack_from("<3d", definition, mark+238)
    paper = unpack_from("<3d", definition, mark+262)
    near = fmt["near"]
    shift = sketch - (mark + 991)
    front_x, front_y = front_xy
    checked = (near(hypot(*local[:2]), radius) and near(local[2], depth)
               and all(near(a, b) for a, b in zip(paper, (front_x+2*local[0], front_y+2*local[1], 2*depth-.015), strict=True)))
    if (leaf.casefold() != MODEL.casefold() or not checked or shift % 2 or abs(shift) >= 2048
            or any(not near(unpack_from("<d", definition, mark+shift+site)[0], radius) for site in (1263,1287,1957))):
        raise ValueError("The native Front center mark does not agree with its linked cylinder")
    return True


def attach_center_mark(front, radius):
    from .native_drawing_diameter import projected_circle
    from swstyle import drawannot

    _index, center, actual_radius = projected_circle(front, radius)
    if center.Length >= 1e-7:
        raise ValueError("Expected the Front circle at the view origin")
    tags = drawannot.center_mark(front, center, actual_radius, extended=False, font=False)
    front.Document.recompute()
    if len(tags) != 2 or not all(front.getCosmeticEdge(tag) is not None for tag in tags):
        raise ValueError("TechDraw did not restore the actual Front center mark")


def check_center_mark(front, radius):
    from .native_drawing_diameter import projected_circle
    from swstyle import drawannot

    _index, center, _actual_radius = projected_circle(front, radius)
    tags = tuple(getattr(front, "SWCenterMarks", ()))
    anchors = getattr(front, "SWCenterMarkAnchors", ())
    if len(anchors) != 1:
        raise ValueError("Expected one center mark anchored to the projected Front circle")
    anchor, = anchors
    owner, _model_point, stored_radius, size, extended, gap, angle, font = anchor.split("|")
    # FreeWorks stores its cosmetic mark anchor with six significant digits.
    if (len(tags) != 2 or len(set(tags)) != 2 or tuple(owner.split(",")) != tags
            or (size, extended, gap, angle, font) != ("2.5", "0", "1.5", "0", "0")
            or not close(float(stored_radius), float(f"{radius:.6g}"))
            or not drawannot.has_center_mark(front, center)):
        raise ValueError("Expected one short, solid, axis-aligned center mark on the projected Front circle")
    for tag, axis in zip(tags, (App.Vector(1, 0, 0), App.Vector(0, 1, 0)), strict=True):
        line = front.getCosmeticEdge(tag)
        if (line is None or not close(((line.Start + line.End) / 2 - center).Length, 0)
                or not close(abs((line.End - line.Start).dot(axis)), 2.5)
                or not close((line.End - line.Start).Length, 2.5)):
            raise ValueError("The Front center mark no longer has its measured arms")


def read_layout(streams, views, front_xy, scale, *, model_leaf=MODEL, native_copy=False):
    """Return the designated Top item and its ordinate after validating all known carriers."""
    top_items = [entry for entry in views if entry.attrib.get("Name") == TOP_LABEL]
    if not top_items:
        return None
    top, = top_items
    front, = [entry for entry in views if entry is not top]
    # SolidWorks may rebuild and save an optional vertex cache. Validate the
    # resolved view and its model from the independent layout records below.
    if (not values_match(front_xy, FRONT_PAPER) or not close(scale, 2)
            or any(entry.attrib.get("Description") != "Default" for entry in views)
            or any(PureWindowsPath(entry.text or "").name.casefold() != model_leaf.casefold() for entry in views)):
        raise ValueError("Expected the qualified Front/Top A4 layout and adjacent cylinder")

    definition = streams["Contents/Definition"]
    display = streams["Contents/DisplayLists"]
    codec = writer()["FORMAT"]
    child, = codec["read"](definition, [front.attrib["Name"], TOP_LABEL]).values()
    left, low, right, high = child.bounds
    begin = child.label_at - 27
    shift = child.transform_at - begin - 3665 if native_copy else 0
    if shift not in (0, -36):
        raise ValueError("The renamed native Top has an unmeasured record layout")
    x, y = unpack_from("<2d", definition, begin + 1454 + shift)
    depth = (high - low) / 2
    radius = (right - left) / (2 * scale)
    annotated = b"moDisplayRadialDim_c" in definition
    legacy = close(depth, .015) and close(radius, .010)
    if (child.mode != codec["TOP"] or child.parent != 183 or child.kind_tag != (7, 1)
            or child.label != TOP_LABEL or not close(child.transform.scale, 2)
            or child.transform_at != begin + 3665 + shift or child.bounds_at != begin + 4606 + shift
            or not values_match((x, (right + left)/2, high - y), (.1605, .1605, .015))
            or not .012-1e-10 <= depth <= .018+1e-10
            or not (0 < radius and 0 < left < right < .297)
            or not (annotated or legacy or .009-1e-10 <= radius <= .0125+1e-10)
            or not values_match(child.transform.origin, (x, y + .015, 0))):
        raise ValueError("The Top orientation, parent, or measured outline does not match")
    picture = codec["view_display"](display, child, paper_center=(x,y))
    if not values_match(picture.transform.origin, (0, .015, 0)):
        raise ValueError("The detached Top display offset disagrees with the model transform")

    for relative in (2644, 3410, 3771, 3877):
        old = codec["Transform"].read(definition, begin + relative + shift)
        expected = (0, .0075, 0) if relative < 3665 else (0, 0, 0)
        if (not values_match(old.basis, codec["BASIS"][codec["TOP"]])
                or not values_match(old.origin, expected) or not close(old.scale, 1)):
            raise ValueError("An internal Top transform disagrees with the measured sheet transform")
    for relative in (1454, 4046):
        if not values_match(unpack_from("<2d", definition, begin + relative + shift), (x, y)):
            raise ValueError("An internal Top center disagrees with the measured sheet location")
    validate_y(y * 1000)
    mark = False
    if native_copy:
        if not legacy or annotated:
            raise ValueError("Expected the renamed marked R10 by 15 mm drawing control")
        mark = read_center_mark(definition, codec, radius, depth, native_copy=True)
    elif not annotated:
        if legacy:
            try:
                mark = read_center_mark(definition, codec, radius, depth)
            except (UnicodeError, ValueError):
                pass
        else:
            mark = read_center_mark(definition, codec, radius, depth)
    return front, y * 1000, depth * 1000, round(radius * 1000, 9), mark


def recipe(doc, cylinder_dimensions, *, diameter=None, linked_depth=False, linked_radius=False, fresh=False):
    from .native_empty_drawing import blank_svg
    from .native_part_template import _default_plane_role

    page, = [item for item in doc.Objects if item.TypeId == "TechDraw::DrawPage"]
    group, = [item for item in page.Views if item.TypeId == "TechDraw::DrawProjGroup"]
    note, = [item for item in page.Views if item.TypeId == "TechDraw::DrawViewAnnotation"]
    attachments = () if diameter is None else (diameter,)
    front = group.Anchor
    top, = [view for view in group.Views if view != front]
    template = page.Template
    if (len(page.Views) != 2 + len(attachments) or any(item not in page.Views for item in attachments)
            or len(group.Views) != 2 or template is None
            or Path(template.Template).resolve() != blank_svg().resolve()
            or not close(page.Scale, 2) or not close(group.Scale, 2)
            or page.ProjectionType != "Third angle" or group.ProjectionType != "Third angle"
            or group.AutoDistribute or not close(group.Rotation, 0)
            or (front.Direction - App.Vector(0, 0, 1)).Length >= 1e-8
            or (front.XDirection - App.Vector(1, 0, 0)).Length >= 1e-8
            or (top.Direction - App.Vector(0, 1, 0)).Length >= 1e-8
            or (top.XDirection - App.Vector(1, 0, 0)).Length >= 1e-8):
        raise ValueError("Expected a single 2:1 A4 sheet with orthogonal Front and Top views")
    if (top.Label != TOP_LABEL or not values_match((group.X.Value, group.Y.Value), FRONT_PAPER)
            or not values_match((front.X.Value, front.Y.Value, top.X.Value), (0, 0, 0))):
        raise ValueError("Only vertical Top displacement along its Front alignment is supported")
    y = group.Y.Value + top.Y.Value
    validate_y(y)
    if note.Text != [NOTE] or not values_match((note.X.Value, note.Y.Value), (199, 143)):
        raise ValueError("Expected the measured note at (199, 143) mm")

    body, = group.Source
    if body.TypeId != "PartDesign::Body" or body.Document != doc:
        raise ValueError("Expected one local editable PartDesign body")
    radius, depth = cylinder_dimensions(body)
    if (not (9 <= radius <= 12.5 if fresh else radius > 0 if linked_radius and diameter is not None else close(radius, 10))
            or not (12 <= depth <= 18 if fresh or linked_depth else close(depth,15))):
        raise ValueError("Expected the measured driving sketch and supported blind Pad depth")
    sketch = body.Tip.Profile[0]
    circle = sketch.Geometry[0]
    frame = sketch.getGlobalPlacement()
    if (frame.multVec(circle.Center).Length >= 1e-8
            or (frame.Rotation.multVec(circle.Axis) - App.Vector(0, 0, 1)).Length >= 1e-8):
        raise ValueError("Expected a centered XY sketch")
    if fresh and not values_match((radius, depth), (10, 15)):
        check_center_mark(front, radius)
    datums = [(item, role) for item in body.Group if (role := _default_plane_role(item))]
    if len(datums) != len({role for _, role in datums}):
        raise ValueError("Duplicate standard cylinder reference planes")
    expected = (page, group, front, top, note, *attachments, template, body, body.Origin,
                *body.Origin.OriginFeatures, *(item for item, _ in datums), sketch, body.Tip)
    folders = [item for item in doc.Objects if getattr(item, "SWAnnotationsFolder", False)]
    helpers = []
    for item in doc.Objects:
        kind = getattr(getattr(item, "Proxy", None), "Type", None)
        if (kind == "SWStyle::SolidBodies" and item.Count == 1
                or kind == "SWStyle::SolidBody" and item.Body == body.Name and item.Index == 0
                or kind == "SWStyle::Material" and item.MaterialName in ("", "Steel")):
            helpers.append((item, kind))
    if (len(folders) > 1 or len(helpers) != len({kind for _, kind in helpers})
            or {item.Name for item in doc.Objects} !=
            {item.Name for item in (*expected, *folders, *(item for item, _ in helpers))}):
        raise ValueError("Unexpected objects on the qualified Top drawing")
    return page, front, body, y


def matches_authoring(doc):
    if doc is None or not writer_path().is_file() or doc.Meta.get("FreeWorksSourceKind") and not doc.Meta.get(MARKER):
        return False
    from .native_export import _cylinder_dimensions

    try:
        recipe(doc, _cylinder_dimensions, fresh=not doc.Meta.get("FreeWorksSourceKind"))
    except (AttributeError, TypeError, ValueError):
        return False
    return True


def write(doc, staged_destination, published, author_cylinder, cylinder_dimensions, same_solid):
    from .native_drawing import _model_path

    fresh = not doc.Meta.get("FreeWorksSourceKind")
    page, front, body, top_y = recipe(doc, cylinder_dimensions, fresh=fresh)
    model = staged_destination.with_name(MODEL)
    if doc.Meta.get(MARKER):
        original = _model_path(Path(doc.Meta["FreeWorksSource"]), MODEL)
        if not same_solid(body, original):
            raise ValueError("The edited view must retain its original modeled solid")
        copyfile(original, model)
    else:
        author_cylinder(body, model)
    radius, depth = cylinder_dimensions(body)
    if fresh and not values_match((radius, depth), (10, 15)):
        fresh_writer()["write"](staged_destination, model, radius, depth, top_y, sheet=page.Label,
                                front=front.Label, reference_directory=published.parent)
        return
    writer()["write"](staged_destination, model, top_y, sheet=page.Label, front=front.Label,
                      reference_directory=published.parent)
