# SPDX-License-Identifier: LGPL-2.1-or-later
"""Open and save editable stock and circular cut sketches in a native part."""

from functools import partial
from dataclasses import replace
from hashlib import sha256
import json
from math import isclose
from pathlib import Path
from struct import error as StructError
from tempfile import TemporaryDirectory
from xml.etree.ElementTree import ParseError
from zlib import error as ZlibError

import FreeCAD as App
import Part

from . import native_double_bore_records as records
from .native_body_position import codecs, near, read_source, require
from .native_circular_cut_add import AddedBore
from .native_ujoint_bundle import _model_state
from .sldtree import read_tree


MARKER = "FreeWorksNativeDoubleBoreSource"
_STATE = "FreeWorksNativeDoubleBoreState"
_CIRCLES = "FreeWorksNativeDoubleBoreCircleIds"
_TYPES = ("Sketcher::SketchObject", "PartDesign::Pad", "Sketcher::SketchObject", "PartDesign::Pocket")
_UNSUPPORTED = ("This native SOLIDWORKS 2024 writer supports stock diameter and pad depth edits, "
                "circular hole edits, and blind cut depth changes. The cut must retain at least one hole.")


def _near(a, b):
    return isclose(a, b, abs_tol=1e-7, rel_tol=0)


def annotate(tree, path):
    if records.candidate(tree) is None:
        return None
    try:
        payload = read_source(path)
        archive = codecs()[0]["parse_archive"](payload)
        source = records.model(archive, tree)
        records.replacements(archive, source, tuple(bore.radius for bore in source.bores))
    except (OSError, KeyError, IndexError, ValueError, ParseError, StructError, ZlibError):
        return None
    features = {feature["name"]: feature for feature in tree["features"]}
    stock = features[source.labels[0]]
    stock["sketch"]["native_plane_support"] = source.stock.plane
    for driver in (stock["dimensions"][0], stock["sketch"]["dimensions"][0]):
        driver["driving"] = True
    sketch = features[source.labels[2]]["sketch"]
    sketch["native_plane_support"] = source.stock.plane
    sketch["native_circle_drivers"] = [(bore.name, bore.segment, "Diameter", bore.radius * 2000)
                                       for bore in source.bores]
    return sha256(payload).hexdigest(), source


def _live_model(body, source, circle_ids=None, *, allow_suppression=False):
    features = [item for item in body.Group if item.TypeId not in ("PartDesign::Plane", "PartDesign::Line")]
    require(tuple(item.TypeId for item in features) == _TYPES and tuple(item.Label for item in features) == source.labels
            and body.Tip == features[-1], _UNSUPPORTED)
    stock_sketch, pad, sketch, pocket = features
    blind = source.blind_depth is not None
    suppressed = bool(pocket.Suppressed)
    require(suppressed == source.suppressed
            or allow_suppression and blind and len(source.bores) in (1, 2),
            "Changing the suppression state of this native cut is not supported.")
    cut_depth = pocket.Length.Value / 1000 if blind else None
    geometry = sketch.Geometry
    count = len(geometry)
    require(pad.Profile[0] == stock_sketch and pocket.Profile[0] == sketch and not pocket.Profile[1]
            and pocket.BaseFeature == pad and pocket.Type == ("Length" if blind else "ThroughAll")
            and 0 < count and len(sketch.Constraints) == count, _UNSUPPORTED)
    require(stock_sketch.GeometryCount == 1 and len(stock_sketch.Constraints) == 1
            and not stock_sketch.getConstruction(0) and pad.Type == "Length"
            and pad.SideType == "One side" and not pad.Reversed and pad.AlongSketchNormal, _UNSUPPORTED)
    outer, = stock_sketch.Geometry
    driver, = stock_sketch.Constraints
    require(isinstance(outer, Part.Circle) and outer.Center.Length < 1e-7 and _near(outer.Axis.z, 1)
            and driver.Type == "Diameter" and driver.Name == "D1" and driver.First == 0
            and stock_sketch.getDriving(0) and _near(stock_sketch.getDatum(0).Value, 2 * outer.Radius), _UNSUPPORTED)
    stock_size = outer.Radius / 1000, pad.Length.Value / 1000
    names = {bore.name for bore in source.bores}
    constraints = {}
    new_circles = []
    used = set()
    for index, dim in enumerate(sketch.Constraints):
        require(dim.Type == "Diameter" and 0 <= dim.First < count and dim.First not in used
                and sketch.getDriving(index) and not sketch.getConstruction(dim.First), _UNSUPPORTED)
        used.add(dim.First)
        circle = geometry[dim.First]
        diameter = sketch.getDatum(index).Value
        require(isinstance(circle, Part.Circle) and _near(circle.Center.z, 0)
                and _near(circle.Axis.z, 1) and _near(diameter, 2 * circle.Radius), _UNSUPPORTED)
        center = circle.Center.x / 1000, circle.Center.y / 1000
        radius = circle.Radius / 1000
        name = dim.Name if dim.Name in names else None
        if circle_ids is not None:
            name = circle_ids.get(sketch.getGeometryId(dim.First))
        if name is not None:
            require(name == dim.Name and name not in constraints, _UNSUPPORTED)
            constraints[name] = diameter, center
        else:
            new_circles.append((dim.Name, center, radius))
    retained = tuple(bore for bore in source.bores if bore.name in constraints)
    reserved = set(constraints) | {name for name, _, _ in new_circles if name}
    added = []
    index = 1
    for name, center, radius in new_circles:
        if not name:
            while f"D{index}" in reserved:
                index += 1
            name = f"D{index}"
            reserved.add(name)
        added.append(AddedBore(name, center, radius))
    radii = []
    centers = []
    for bore in retained:
        diameter, center = constraints[bore.name]
        radii.append(records.radius_from_driver(bore.radius, diameter))
        centers.append(tuple(old if near(new, old) else new for new, old in
                             zip(center, bore.center, strict=True)))

    all_centers = (*centers, *(bore.center for bore in added))
    all_radii = (*radii, *(bore.radius for bore in added))
    records._validate_geometry(all_centers, all_radii, *stock_size, cut_depth=cut_depth)
    shape = body.Shape
    require(shape.isValid() and shape.isClosed() and len(shape.Solids) == 1
            and len(shape.Faces) == (3 if suppressed else (2 if blind else 1) * count + 3),
            _UNSUPPORTED)
    height = pad.Length.Value
    hole_height = 1000 * cut_depth if blind else height
    expected = Part.makeCylinder(outer.Radius, height)
    if not suppressed:
        for (x, y), radius in zip(all_centers, all_radii, strict=True):
            expected = expected.cut(Part.makeCylinder(1000 * radius, hole_height, App.Vector(1000 * x, 1000 * y, 0)))
    require(shape.cut(expected).Volume + expected.cut(shape).Volume < 1e-8,
            "The editable stock or cut differs from the original feature structure.")
    return features, tuple(radii), stock_size, tuple(centers), retained, tuple(added), cut_depth


def _state(doc, features, *, stock_editable=True, blind=False, normalize_suppression=False):
    stock, pad, sketch, cut = features
    # The body's topology map follows the independently validated Pocket result.
    editable = {item.Name: {"Shape"} for item in doc.Objects
                if item.TypeId in ("PartDesign::Body", "PartDesign::Plane")}
    editable.update({
        stock.Name: {"Shape"},
        pad.Name: {"Shape", "AddSubShape"},
        sketch.Name: {"Shape", "Geometry", "Constraints", "SavedGeometry"},
        cut.Name: {"Shape", "AddSubShape"},
    })
    if stock_editable:
        editable[stock.Name].update(("Geometry", "Constraints", "SavedGeometry"))
        editable[pad.Name].add("Length")
    if blind:
        editable[cut.Name].add("Length")
    normalizers = None
    if normalize_suppression:
        from .blind_cut_save_fingerprint import normalize_saved_suppression

        live = bool(cut.Suppressed)
        normalizers = {cut.Name: partial(normalize_saved_suppression, source_suppressed=not live, live_suppressed=live)}
    return _model_state(doc, stable_planar_attacher=True, stable_body_link=True, editable_properties=editable,
                        property_normalizers=normalizers)


def remember(doc, body, qualifier):
    source_pin, source = qualifier
    try:
        features, radii, stock_size, centers, retained, added, cut_depth = _live_model(body, source)
        require(not added and retained == source.bores
                and all(near(bore.radius, r) for bore, r in zip(retained, radii, strict=True))
                and near(source.stock.radius, stock_size[0]) and near(source.stock.depth, stock_size[1])
                and (cut_depth is None or near(source.blind_depth.value, cut_depth))
                and all(bore.center == center for bore, center in zip(retained, centers, strict=True)),
                _UNSUPPORTED)
    except ValueError:
        return
    sketch = features[2]
    circle_ids = [(sketch.getGeometryId(dim.First), dim.Name) for dim in sketch.Constraints]
    doc.Meta = {**doc.Meta, MARKER: source_pin, _STATE: _state(doc, features, blind=cut_depth is not None),
                _CIRCLES: json.dumps(circle_ids)}


def _prepare_activation_depth(archive, source, new_depth, scratch):
    if near(new_depth, source.blind_depth.value):
        return archive, source
    edited = records.rewrite(archive, source, tuple(bore.radius for bore in source.bores), cut_depth=new_depth)
    revised = codecs()[0]["parse_archive"](edited)
    with TemporaryDirectory(dir=scratch) as work:
        path = Path(work) / "suppressed.SLDPRT"
        path.write_bytes(edited)
        tree = read_tree(str(path))
        require(tree is not None, "Could not reread the suppressed part after its depth edit.")
        checked = records.model(revised, tree)
    require(checked == replace(source, blind_depth=replace(source.blind_depth, value=new_depth)),
            "Changing blind-cut depth altered other native model records.")
    return revised, checked


def write(doc, body, source_path, target, same_solid):
    payload = read_source(source_path)
    require(sha256(payload).hexdigest() == doc.Meta.get(MARKER), "The original SOLIDWORKS part changed after Open.")
    tree = read_tree(str(source_path))
    require(tree is not None, "The original SOLIDWORKS feature tree could not be read.")
    archive = codecs()[0]["parse_archive"](payload)
    source = records.model(archive, tree)
    circle_ids = dict(json.loads(doc.Meta[_CIRCLES])) if _CIRCLES in doc.Meta else None
    features, radii, stock_size, centers, retained, added, cut_depth = _live_model(
        body, source, circle_ids, allow_suppression=True,
    )
    expected = doc.Meta.get(_STATE)
    blind = cut_depth is not None
    suppressed = bool(features[-1].Suppressed)
    change_suppression = suppressed != source.suppressed
    # Workspaces saved by the earlier hole-only writer also pin the stock dimensions.
    require(expected == _state(doc, features, blind=blind, normalize_suppression=change_suppression)
            or not blind and expected == _state(doc, features, stock_editable=False),
            _UNSUPPORTED)
    removed = {bore.name for bore in source.bores} - {bore.name for bore in retained}
    if change_suppression:
        require(not removed and not added, "Changing suppression requires retaining the existing bore profiles.")
    if change_suppression and source.suppressed:
        from .blind_cut_attributed_activation import activate_unchanged_cut

        require(near(stock_size[0], source.stock.radius) and near(stock_size[1], source.stock.depth)
                and retained == source.bores
                and all(bore.radius == radius and center == bore.center
                        for bore, radius, center in zip(retained, radii, centers, strict=True)),
                "Blind-cut reactivation supports changes to Pocket depth while preserving the stock and sketch.")
        revised, revised_source = _prepare_activation_depth(archive, source, cut_depth, target.parent)
        encoded = activate_unchanged_cut(revised, revised_source)
    else:
        encoded = records.rewrite(archive, source, radii, stock_size=stock_size, centers=centers, cut_depth=cut_depth,
                                  removed=removed, added=added)
    if change_suppression and suppressed:
        from .blind_cut_native_suppression import rewrite_edited_active_part

        encoded = rewrite_edited_active_part(codecs()[0]["parse_archive"](encoded), source, stock_size)
    with target.open("xb") as file:
        file.write(encoded)
    checked_tree = read_tree(str(target))
    require(checked_tree is not None, "FreeCAD could not reread the staged SOLIDWORKS feature tree.")
    checked = records.model(codecs()[0]["parse_archive"](encoded), checked_tree)
    output = (*retained, *added)
    all_radii = (*radii, *(bore.radius for bore in added))
    all_centers = (*centers, *(bore.center for bore in added))
    expected_depth = checked.blind_depth is None if cut_depth is None else (
        checked.blind_depth is not None and near(checked.blind_depth.value, cut_depth))
    require(checked.labels == source.labels and checked.cut_id == source.cut_id and expected_depth
            and checked.suppressed == suppressed
            and [bore.name for bore in checked.bores] == [bore.name for bore in output]
            and all(after.object_id == old.object_id and after.pmi_id == old.pmi_id
                    for old, after in zip(retained, checked.bores[:len(retained)], strict=True))
            and {bore.object_id for bore in checked.bores[len(retained):]}.isdisjoint(
                bore.object_id for bore in source.bores)
            and near(checked.stock.radius, stock_size[0]) and near(checked.stock.depth, stock_size[1]) and all(
                near(after.radius, r)
                and all(near(a, b) for a, b in zip(after.center, center, strict=True))
                for r, center, after in zip(all_radii, all_centers, checked.bores, strict=True)),
            "The staged SOLIDWORKS part did not preserve the hole centers and driving dimensions.")
    require(same_solid(body, target), "The staged SOLIDWORKS part differs from the live cut.")
    require(read_source(source_path) == payload, "The original SOLIDWORKS part changed during Save As.")
