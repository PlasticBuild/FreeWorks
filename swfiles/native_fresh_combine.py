# SPDX-License-Identifier: LGPL-2.1-or-later
"""Write a native Combine part from a newly modeled pair of rectangular pads."""

from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

from . import native_body_combine_save as combine

_RECORDS = Path(__file__).with_name("native_trial") / "combine-author-records.zip"
_RECORDS_HASH = "197eb5b536835ff4585184a9d2ab9df5fac9c8d7776ebb719d350a3d906ba723"
_FREE_RECORDS_HASH = "82a141a773dec58a9b0d0b2dddfa07bca09dfa6af8eb3a3578bf79daea759369"
_LAYOUTS = {
    ("Add", 101, 102): ("CombineAdd", "Part1"),
    ("Subtract", 101, 102): ("CombineSubtract", "Part2"),
    ("Common", 101, 102): ("CombineCommon", "Part3"),
    ("Subtract", 102, 101): ("SubtractSwapped", "Part4"),
}
_BODY_TYPE = "PartDesign::Body"
_BOOL_TYPE = "PartDesign::Boolean"
_FREEWORKS_COMBINE = "SWStyle::Combine"
_AUXILIARY = {"SWStyle::SolidBodies", "SWStyle::SolidBody"}
_PAD_TYPES = ("Sketcher::SketchObject", "PartDesign::Pad")
_STOCK_OPERATIONS = {"Fuse": "Add", "Cut": "Subtract", "Common": "Common"}


def _is_combine(feature):
    return feature is not None and (feature.TypeId == _BOOL_TYPE or
                                   getattr(getattr(feature, "Proxy", None), "Type", None) == _FREEWORKS_COMBINE)


def result_bodies(doc, *, fillet=False):
    if doc.Meta.get("FreeWorksSource") or doc.Meta.get("FreeWorksSourceKind"):
        return []
    results = []
    for body in doc.Objects:
        if body.TypeId != _BODY_TYPE or body.Tip is None:
            continue
        tip = body.Tip
        if fillet:
            if tip.TypeId != "PartDesign::Fillet" or not tip.Base:
                continue
            tip = tip.Base[0]
        if _is_combine(tip):
            results.append(body)
    return results


def _objects(body):
    return (body, body.Origin, *body.Origin.OriginFeatures, *body.Group)


def _origin_relation(constraint):
    endpoints = ((constraint.First, constraint.FirstPos), (constraint.Second, constraint.SecondPos))
    return (constraint.Type == "Coincident" and (-1, 1) in endpoints
            and any(0 <= edge < 4 and terminal in (1, 2) for edge, terminal in endpoints))


def _pad_geometry(body, sketch, pad, base):
    from .native_fresh_delete_patch import front_sketch

    combine.require(tuple(obj.TypeId for obj in (sketch, pad)) == _PAD_TYPES
                    and pad.Profile == (sketch, []) and pad.BaseFeature == base
                    and front_sketch(sketch, body) and sketch.AttachmentOffset.isIdentity()
                    and pad.Type == "Length" and pad.SideType == "One side" and not pad.UseCustomVector
                    and not pad.Reversed and not pad.Midplane
                    and not pad.TaperAngle.Value and not pad.TaperAngle2.Value,
                    "Use two straight blind Pads on the original XY plane")
    combine.require(sketch.GeometryCount == 4 and all(
        line.TypeId == "Part::GeomLineSegment" and not sketch.getConstruction(index)
        for index, line in enumerate(sketch.Geometry)),
        "Use two closed rectangular sketches with four profile lines each")
    combine.require(all(
        constraint.Type in {"Horizontal", "Vertical", "Coincident"} and sketch.getActive(index)
        and not constraint.Name and (_origin_relation(constraint) or (0 <= constraint.First < 4
             and (constraint.Type != "Coincident" or
                  (0 <= constraint.Second < 4 and constraint.FirstPos in (1, 2) and constraint.SecondPos in (1, 2)))))
        for index, constraint in enumerate(sketch.Constraints)),
        "This Combine layout supports horizontal, vertical and endpoint coincidence relations on the rectangle edges")
    return pad.AddSubShape


def _stock_inputs(body, feature, group):
    combine.require(len(feature.Group) == 1 and feature.Group[0].TypeId == _BODY_TYPE
                    and tuple(obj.TypeId for obj in group) == (*_PAD_TYPES, _BOOL_TYPE),
                    "Use a Boolean with one rectangular Pad in each of two Bodies")
    tool = feature.Group[0]
    combine.require(tuple(obj.TypeId for obj in tool.Group) == _PAD_TYPES and tool.Tip == tool.Group[-1]
                    and feature.BaseFeature == body.Group[1] and feature.Type in _STOCK_OPERATIONS,
                    "Use a Boolean with one rectangular Pad in each of two Bodies")
    pads = body.Group[1], tool.Group[1]
    shapes = tuple(_pad_geometry(owner, sketch, pad, None) for owner, sketch, pad in (
        (body, body.Group[0], pads[0]), (tool, tool.Group[0], pads[1])))
    return [body, tool], pads, shapes, _STOCK_OPERATIONS[feature.Type], 0


def _freeworks_inputs(body, feature, group):
    from swstyle.multibody import Combine, NoMerge
    from .body_transform import matches_solid

    combine.require(isinstance(feature.Proxy, Combine)
                    and tuple(obj.TypeId for obj in group) == (
                        *_PAD_TYPES, *_PAD_TYPES, "PartDesign::FeaturePython", "PartDesign::FeaturePython"),
                    "Use two rectangular Pads followed by Combine with Merge result off on the second Pad")
    sketch, stock, insert_sketch, insert, helper, _ = group
    combine.require(isinstance(helper.Proxy, NoMerge) and helper.Source == insert and helper.BaseFeature == insert
                    and not helper.Merge and feature.BaseFeature == helper,
                    "Keep the two Pad solids independent before Combine")
    pads = stock, insert
    shapes = (_pad_geometry(body, sketch, stock, None), _pad_geometry(body, insert_sketch, insert, stock))
    pieces = helper.Shape.Solids
    owners = [next((index for index, shape in enumerate(shapes) if matches_solid(piece, shape)), -1)
              for piece in pieces]
    picked = feature.Proxy.picked(feature, pieces)
    combine.require(len(pieces) == 2 and sorted(owners) == [0, 1] and len(feature.Bodies) == len(picked)
                    and feature.Operation in {"Add", "Subtract", "Common"},
                    "Combine must consume both independent Pad solids")
    retained = 0
    if feature.Operation == "Subtract":
        mains = feature.Proxy.picked(feature, pieces, [feature.MainBody])
        combine.require(len(mains) == 1 and set(picked) - set(mains) == {1 - mains[0]},
                        "Choose one main body and the other body as the subtracting tool")
        retained = owners[mains[0]]
    else:
        combine.require(set(picked) == {0, 1}, "Choose both bodies for Combine")
    return [body], pads, shapes, feature.Operation, retained


def _model(doc, body, feature):
    import FreeCAD as App
    import Part

    from .body_transform import matches_solid

    group = body.Group
    if body.Tip != feature:
        combine.require(group[-2:] == [feature, body.Tip] and body.Tip.BaseFeature == feature,
                        "Apply the fillet directly after Combine")
        group = group[:-1]
    if feature.TypeId == _BOOL_TYPE:
        bodies, pads, solids, operation, main = _stock_inputs(body, feature, group)
    else:
        bodies, pads, solids, operation, main = _freeworks_inputs(body, feature, group)
    members = {obj for owner in bodies for obj in _objects(owner)}
    combine.require(all(obj in members or getattr(getattr(obj, "Proxy", None), "Type", None) in _AUXILIARY
                        for obj in doc.Objects)
                    and all(getattr(obj, "Placement", App.Placement()).isIdentity() and not obj.ExpressionEngine
                            and not getattr(obj, "Suppressed", False) and not obj.isDerivedFrom("App::Link")
                            and "Invalid" not in obj.State and not getattr(obj, "FwSourceFile", "")
                            for owner in bodies for obj in (owner, *owner.Group)),
                    "Use only the active, untransformed Combine features in the document")
    origins = tuple((solid.BoundBox.XMin, solid.BoundBox.YMin) for solid in solids)
    if origins[0][0] > origins[1][0]:
        pads, solids, origins = pads[::-1], solids[::-1], origins[::-1]
        main = 1 - main
    stock, inset = (tuple(round(value / 1000, 12) for value in corner) for corner in origins)
    stock_anchors, insert_anchors = (sum(_origin_relation(c) for c in pad.Profile[0].Constraints) for pad in pads)
    combine.require(not insert_anchors and (not stock_anchors or
                    (stock_anchors == 1 and stock == combine._ANCHORED_STOCK)),
                    "Only the stock rectangle's lower-left corner can be tied to the sketch origin")
    depths = tuple(pad.Length.Value / 1000 for pad in pads)
    combine._check_depths(depths)
    outline = tuple(tuple(round(getattr(shape.BoundBox, coordinate) / 1000, 12) for shape in solids)
                    for coordinate in ("XMax", "YMax"))
    for axis, edges in enumerate(outline):
        combine._check_sketch_edges(axis, edges, inset, stock)
    for index, (solid, (x, y)) in enumerate(zip(solids, origins, strict=True)):
        expected = Part.makeBox(outline[0][index] * 1000 - x, outline[1][index] * 1000 - y,
                                depths[index] * 1000, App.Vector(x, y, 0))
        combine.require(matches_solid(solid, expected), "The inputs must be separate rectangular prisms")
    retained = 102 if operation == "Subtract" and main == 1 else 101
    return pads, depths, (operation, retained, 203 - retained), outline, inset, None if stock_anchors else stock


@lru_cache(maxsize=2 * len(_LAYOUTS))
def _starter(selection, free_stock):
    layout, reference = _LAYOUTS[selection]
    resource, expected = (combine._FREE_RECORDS, _FREE_RECORDS_HASH) if free_stock else (_RECORDS, _RECORDS_HASH)
    payload = resource.read_bytes()
    combine.require(sha256(payload).hexdigest() == expected,
                    "The packaged Combine records failed their integrity check")
    with ZipFile(BytesIO(payload)) as records:
        manifest = (line.split("\t") for line in records.read("records.tsv").decode("ascii").splitlines())
        streams = {name: records.read(digest) for mode, name, digest in manifest if mode == layout}
    roles, _, depths, operands = combine._history_records(streams[combine.HISTORY])
    combine.require(depths == combine._SEED_DEPTHS and operands == selection and combine._free_stock(roles) == free_stock,
                    "The packaged Combine operands and operation differ")
    return streams, reference


def build(leaf, depths, selection, outline, *, inset=None, stock=None):
    from .native_loft_author import _check_leaf, _encoders, _envelope

    _check_leaf(leaf)
    combine.require(not any(ord(ch) < 32 or ch in '\\/:*?"<>|' for ch in leaf),
                    "Choose a valid SOLIDWORKS part filename")
    records, reference = _starter(selection, stock is not None)
    codec = _encoders()
    streams = {**records, **_envelope(codec), "Header2": records[combine.HEADER]}
    streams["swXmlContents/Features"] = codec["index"]["generate_index"](
        leaf, revision=161, configuration_reference=reference)
    initial = codec["build"](dict(sorted(streams.items())))
    return combine.rewrite(initial, depths, selection, outline=outline, inset=inset, stock=stock)


def write(doc, target):
    results = result_bodies(doc)
    combine.require(len(results) == 1, "Use one active Combine result in a new document")
    body, = results
    _, depths, selection, outline, inset, stock = _model(doc, body, body.Tip)
    payload = build(target.name, depths, selection, outline, inset=inset, stock=stock)
    with target.open("xb") as output:
        output.write(payload)
    combine.verify_saved(body, target, depths, selection)
