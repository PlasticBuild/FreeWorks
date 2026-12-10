# SPDX-License-Identifier: LGPL-2.1-or-later
"""Author a drawing of an editable grid built directly in FreeCAD."""

from dataclasses import replace
from functools import lru_cache
from hashlib import sha256
from pathlib import Path, PureWindowsPath
import re
from struct import pack
from xml.etree.ElementTree import tostring

from . import native_fresh_grid as part, native_grid_drawing as drawing, native_grid_drawing_save as save
from . import native_grid_pair_drawing as pair
from . import native_patterned_drawing as patterned
from .native_drawing_copy_refs import _path, _write_wide
from .native_linear_grid_save import Grid, verify_member
from .native_patterned_drawing_authoring.envelope import INDEX, author_sheet_index


_STARTERS = Path(__file__).with_name("native_trial") / "grid"
_COPIED_DIGEST = "19ea2b76392788ea01a8ed0eb0775a88e3f659d56f43093e9f6df171891eb19c"
_SEED_DIGEST = "fe72009ce63badb5a8f7a7dee459ba6cfad35df341558e6f6bcbb617e15bc7be"
_MULTI_STARTERS = {
    (2, 0): ("drawing-pair-mixed-starter.bin", "f67a1305aef7110c2fd80178032283e9f0afafd50c8b84a6f2b770d98a430386"),
    (2, None): ("drawing-pair-copies-starter.bin", "02b0a443db43253e5be9ed2da05a28a823a0b004a16e3fea96e39a28bad1b3fc"),
    (3, 0): ("drawing-three-seed-first-starter.bin", "41d915be4c672e4cabfc9956a64ec21442122578599230af4185dc319f768c19"),
    (3, None): ("drawing-three-copies-starter.bin", "a2dc229f193b867adfa9fbad1d6ab359cd43b6e03c433d896d5e05b0703c711e"),
    (4, None): ("drawing-four-copies-starter.bin", "8a1443b930c6ba999155d02aa1024659b9c6c6fe47fe03dfa9727bab7b745157"),
    (6, 2): ("drawing-six-mixed-starter.bin", "0d47531b1d55f3e925b3bba131f145bd78ef48ff3fbb310fd101f7898625c118"),
    (10, 0): ("drawing-ten-starter.bin", "ca0098a52ca8ffacaa31685d0d5f7302b620b9034650230df055083c59a62ac6"),
}
_BASE = Grid((4, 3), (.0255, .0155), .057, False, width=.124, height=.084, depth=.01025)
_SEED_BASE = Grid((4, 3), (.026, .015), .0575, True)


def _objects(doc):
    if doc.Meta.get("FreeWorksSourceKind"):
        return None
    pages = [obj for obj in doc.Objects if obj.TypeId == "TechDraw::DrawPage"]
    if len(pages) != 1 or len(pages[0].Views) < 2:
        return None
    page, = pages
    view = next((obj for obj in page.Views if obj.TypeId == "TechDraw::DrawViewPart"), None)
    dims = tuple(obj for obj in page.Views if obj.TypeId == "TechDraw::DrawViewDimension" and obj.Type == "Diameter")
    if view is None or len(dims) != len(page.Views) - 1 or len(view.Source) != 1:
        return None
    body, = view.Source
    return (page, view, dims, body) if part.grid_body(body) else None


def candidate(doc):
    return _objects(doc) is not None


@lru_cache(maxsize=2)
def _starter(seed=False):
    name, digest = ("drawing-seed-starter.bin", _SEED_DIGEST) if seed else ("drawing-starter.bin", _COPIED_DIGEST)
    payload = (_STARTERS / name).read_bytes()
    patterned.require(sha256(payload).hexdigest() == digest, "The packaged grid drawing layout failed validation")
    return payload, drawing.read(patterned.read_streams(payload)[1])


@lru_cache(maxsize=len(_MULTI_STARTERS))
def _pair_starter(mixed, count=2):
    slot = next((seed for n, seed in _MULTI_STARTERS if n == count and (seed is not None) == mixed), None)
    starter = _MULTI_STARTERS.get((count, slot))
    patterned.require(starter is not None and (slot is not None) == mixed,
                      "This combination of original-cut and copied-hole diameters has no verified native authoring layout")
    name, digest = starter
    payload = (_STARTERS / name).read_bytes()
    patterned.require(sha256(payload).hexdigest() == digest, "The packaged diameter layout failed validation")
    rows = pair.read(patterned.read_streams(payload)[1])
    patterned.require(len(rows) == count and next((i for i, row in enumerate(rows) if row.grid_cell == (0, 0)), None) == slot,
                      "The packaged drawing has the wrong reference diameter order")
    return payload, rows[0], slot


def _retitle(payload, book, leaf, *, paired=False):
    streams = patterned.read_streams(payload)[1]
    old = pair.read(streams)[0] if paired else drawing.read(streams)
    original_model = PureWindowsPath(old.model_leaf).stem
    model = PureWindowsPath(book.model_leaf).stem
    title = PureWindowsPath(leaf).stem
    xml = patterned._parse_xml(streams[patterned.KEYWORDS])
    original_title = xml.get("Name")
    substitutions = {
        original_title: title, original_title + ".SLDDRW": leaf,
        original_model: model, old.model_leaf: book.model_leaf, original_model + "-1": model + "-1",
        original_model + "$$0": model + "$$0", old.sheet: book.sheet, old.view: book.view,
    }
    tokens = {_write_wide(text): _write_wide(changed) for text, changed in substitutions.items()}
    replace_tokens = re.compile(b"|".join(re.escape(key) for key in tokens))
    for name in ("Header2", patterned.DEFINITION):
        streams[name] = replace_tokens.sub(lambda hit: tokens[hit[0]], streams[name])

    xml.set("Name", title)
    for reference in xml.findall("Reference"):
        for key, value in reference.attrib.items():
            if value == original_model + "-":
                reference.set(key, model + "-")
            elif value in (original_model, original_model + "-1"):
                reference.set(key, substitutions[value])
    for node in xml.findall("Sheet"):
        node.set("Name", book.sheet)
    for node in xml.iter("View"):
        node.set("Name", book.view)
        node.text = book.model_leaf
    streams[patterned.KEYWORDS] = b"\x86" + tostring(xml, encoding="utf-8", xml_declaration=True) + b"\r\n"
    streams["SheetPreviews/SheetNames"] = pack("<H", 1) + _write_wide(book.sheet) + bytes(4)
    streams[INDEX] = author_sheet_index(book)
    return part._builder()(streams)


def _dimension_cell(view, dim, body, grid, base):
    from FreeCAD import Vector
    from Part import Circle
    from swstyle import drawannot
    from .native_drawing_diameter import DIMENSION_FORMAT

    patterned.require(dim.MeasureType == "Projected" and dim.FormatSpec == DIMENSION_FORMAT
                      and not (dim.Arbitrary or dim.ArbitraryTolerances or dim.TheoreticalExact or dim.Inverted
                               or dim.AngleOverride or dim.ExpressionEngine or dim.OverTolerance.Value
                               or dim.UnderTolerance.Value)
                      and patterned.near(dim.getRawValue(), base.radius_m * 2000, 1e-6),
                      "Add a standard projected reference diameter to the patterned hole")
    refs = dim.References3D
    projected = not refs
    links = dim.References2D if projected else refs
    message = "Select one circular edge from the Front view or the upper rim of a patterned cut"
    patterned.require(len(links) == 1, message)
    owner, subnames = links[0]
    patterned.require(len(subnames) == 1 and re.fullmatch(r"Edge[0-9]+", subnames[0]), message)
    edge_name, = subnames
    support = None
    if projected:
        patterned.require(owner == view, message)
        index = int(edge_name[4:])
        selected = view.getEdgeByIndex(index)
        projection_origin = view.projectPoint(drawannot._model_centre(view))
    else:
        support = drawing.dimension_support(dim)
        patterned.require((owner == body or (support is not None and support.TypeId == "PartDesign::SubShapeBinder"))
                          and dim.References2D == [(view, ("",))], message)
        selected = owner.Shape.getElement(edge_name)

    patterned.require(selected is not None and isinstance(selected.Curve, Circle)
                      and patterned.near(selected.Curve.Radius, base.radius_m * 1000, 1e-6), message)
    curve_center = selected.Curve.Center
    matches = []
    for cell, xy in grid.centers().items():
        point = Vector(*(coord * 1000 for coord in (*xy, grid.depth)))
        if projected:
            point = view.projectPoint(point) - projection_origin
            delta = Vector(curve_center.x - point.x, curve_center.y - point.y, 0.)
        else:
            delta = curve_center - point
        if delta.Length < 1e-6:
            matches.append((cell, (*xy, grid.depth)))
    patterned.require(len(matches) == 1, "Select the original cut rim or one of its pattern copies")
    (cell, center), = matches
    expected = replace(base, grid_cell=cell, center_m=center)
    if projected:
        patterned.require(patterned.projected_bore(view, expected, selected=index) == index, message)
    elif support is not None:
        drawing.check_reference(view, dim, expected)
    else:
        patterned.require(edge_name in drawing.rim_edges(body, center, base.radius_m), message)
    return cell, center, support


def write(doc, staged):
    from FreeCAD import Vector
    from swstyle import drawannot, drawtree
    from .native_empty_drawing import _blank_template

    page, view, dims, body = _objects(doc)
    patterned.require(body.Document == doc and page.Scale == 1 and page.ProjectionType == "Third angle"
                      and _blank_template(page.Template) and not page.ExpressionEngine
                      and view.Direction == Vector(0, 0, 1) and view.XDirection == Vector(1, 0, 0)
                      and patterned.near(view.Rotation, 0.) and not view.ExpressionEngine
                      and view.ScaleType in ("Page", "Custom"),
                      "Use a local grid body in an orthogonal Front view on a blank A4 landscape sheet at 1:1")
    values = part.measure_body(body)
    template, base = _starter()
    view_xy = (view.X.Value, view.Y.Value)
    selected = []
    for dim in dims:
        cell, center, support = _dimension_cell(view, dim, body, values, base)
        position = (view_xy[0] + dim.X.Value, view_xy[1] + dim.Y.Value)
        selected.append((cell, center, support, position))
    seed = next((i for i, item in enumerate(selected) if item[0] == (0, 0)), None)
    starting_grid = _BASE
    paired = len(dims) > 1
    if paired:
        template, base, slot = _pair_starter(seed is not None, len(dims))
        if seed is not None:
            original = selected.pop(seed)
            selected.insert(slot, original)
        starting_grid = _SEED_BASE
    elif seed is not None:
        template, base = _starter(seed=True)
        starting_grid = _SEED_BASE
    cells, centers, supports, positions = zip(*selected, strict=True)
    model_leaf = f"{body.Label}.SLDPRT"
    for text, extension in ((staged.name, ".slddrw"), (model_leaf, ".sldprt")):
        path = _path(text, extension, permit_leaf=True)
        patterned.require(path.name == text and "@" not in text, "Use portable adjacent drawing and part names")
    patterned.require(all(text and text.isprintable() and "@" not in text for text in (page.Label, view.Label)),
                      "Use unambiguous printable sheet and view names")
    expected = replace(base, sheet=page.Label, view=view.Label, model_leaf=model_leaf)
    allowed = {page, page.Template, view, body, drawtree.folder(doc), *dims, *supports, *body.Group}
    patterned.require(all(obj in allowed or obj.TypeId in part._DATUMS for obj in doc.Objects),
                      "Keep one editable grid and its Front view and diameter on the drawing")

    origin = tuple(value / 1000 for value in drawannot._model_centre(view))
    seed_row = tuple(grid.centers()[(1, 0)][0] for grid in (starting_grid, values))
    options = dict(view_xy_mm=view_xy, view_scale=view.Scale, seed_row_x=seed_row,
                   stock_spans=(starting_grid.plate_size[:2], values.plate_size[:2]), projection_center=origin)
    if paired:
        payload = pair.rewrite(template, positions, centers=centers, grid_cells=cells, **options)
    else:
        payload = save.rewrite(template, base, positions[0], center_m=centers[0], grid_cell=cells[0], **options)
    payload = _retitle(payload, expected, staged.name, paired=paired)
    model = staged.with_name(model_leaf)
    part_bytes = part.build_part(model_leaf, values)
    streams = patterned.read_streams(payload)[1]
    restored = pair.read(streams) if paired else (drawing.read(streams),)
    for item, cell, center in zip(restored, cells, centers, strict=True):
        result = drawing.verify_sidecar(part_bytes, item)
        patterned.require((result.sheet, result.view, result.model_leaf, result.grid_cell) ==
                          (expected.sheet, expected.view, expected.model_leaf, cell)
                          and patterned.close_points(result.projection_center_m, origin)
                          and patterned.close_points(result.center_m, center),
                          "The authored drawing changed the Front projection or patterned attachment")
    model.write_bytes(part_bytes)
    verify_member(body, model, values)
    staged.write_bytes(payload)
