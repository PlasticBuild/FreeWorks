# SPDX-License-Identifier: LGPL-2.1-or-later
"""Preserve a supported 2024 circle sketch and blind Pad in standalone Save As."""

from hashlib import sha256
from math import isclose
from struct import error as StructError
from xml.etree.ElementTree import ParseError
from zlib import error as ZlibError

import FreeCAD as App
import Part

from . import native_cylinder_2024_records as records
from .native_body_position import codecs, read_source, require
from .native_ujoint_bundle import _model_state
from .rebuild_api import sketch_placement
from .sldtree import read_tree


MARKER = "FreeWorksNativeCylinder2024Source"
_STATE = "FreeWorksNativeCylinder2024State"
_PLANAR_STATE = "FreeWorksNativeCylinder2024PlanarState"
_TYPES = ("Sketcher::SketchObject", "PartDesign::Pad")
_UNSUPPORTED = ("This source-preserving SOLIDWORKS 2024 writer supports changes to the original sketch "
                "radius or diameter, blind pad depth, and extrusion direction. Save other edits as FCStd.")


def _close(a, b):
    return isclose(a, b, rel_tol=0, abs_tol=1e-7)


def annotate(tree, path):
    source = records.tree_cylinder(tree)
    if source is None:
        return None
    try:
        payload = read_source(path)
        archive = codecs()[0]["parse_archive"](payload)
        records.replacements(archive, source, source.radius, source.depth)
    except (OSError, KeyError, IndexError, ValueError, ParseError, StructError, ZlibError):
        return None
    sketch = next(feature for feature in tree["features"] if feature["name"] == source.labels[0])
    sketch["sketch"]["native_plane_support"] = source.plane
    for driver in (sketch["dimensions"][0], sketch["sketch"]["dimensions"][0]):
        driver["driving"] = True
    return sha256(payload).hexdigest(), source


def _live_model(body, source):
    features = [feature for feature in body.Group if feature.TypeId not in ("PartDesign::Plane", "PartDesign::Line")]
    require(tuple(feature.TypeId for feature in features) == _TYPES and body.Tip == features[-1], _UNSUPPORTED)
    sketch, pad = features
    require((sketch.Label, pad.Label) == source.labels and body.Placement.Base.Length < 1e-7
            and body.Placement.Rotation.isSame(App.Rotation(), 1e-7)
            and not body.ExpressionEngine and not getattr(body, "Suppressed", False), _UNSUPPORTED)
    expected = sketch_placement({"rotation": source.rotation, "origin": (0, 0, 0)})
    require(sketch.Placement.Base.Length < 1e-7 and sketch.Placement.Rotation.isSame(expected.Rotation, 1e-7)
            and all(not obj.ExpressionEngine and not getattr(obj, "Suppressed", False)
                    for obj in (sketch, pad)), _UNSUPPORTED)
    require(sketch.GeometryCount == 1 and len(sketch.Constraints) == 1 and not sketch.getConstruction(0),
            _UNSUPPORTED)
    curve, = sketch.Geometry
    dimension, = sketch.Constraints
    kind = "Diameter" if source.diameter else "Radius"
    require(isinstance(curve, Part.Circle) and curve.Center.Length < 1e-7 and _close(curve.Axis.z, 1)
            and dimension.Type == kind and dimension.First == 0 and sketch.getDriving(0)
            and _close(sketch.getDatum(0).Value, curve.Radius * (2 if source.diameter else 1)), _UNSUPPORTED)
    profile, refs = pad.Profile
    require(profile == sketch and not refs and pad.Type == "Length" and pad.SideType == "One side"
            and not pad.Midplane and pad.AlongSketchNormal and not pad.UseCustomVector
            and _close(pad.TaperAngle.Value, 0) and _close(pad.Offset.Value, 0), _UNSUPPORTED)
    radius, depth = curve.Radius, pad.Length.Value
    require(records.supported_sizes(radius / 1000, depth / 1000),
            "The qualified radius and pad depth are each 1 to 100 mm.")
    shape = body.Shape
    require(len(shape.Solids) == 1 and len(shape.Faces) == 3 and shape.isValid() and shape.isClosed(), _UNSUPPORTED)
    sense = -1 if pad.Reversed else 1
    axis = App.Vector(*(sense * value for value in source.rotation[6:]))
    reference = Part.makeCylinder(radius, depth, App.Vector(), axis)
    require(shape.cut(reference).Volume + reference.cut(shape).Volume < 1e-8,
            "The live geometry differs from the supported centered cylinder.")
    return sketch, pad, radius / 1000, depth / 1000


def _state(doc, sketch, pad, *, source_reversed, normalize_planar=False):
    editable = {
        sketch.Name: {"Shape", "Geometry", "Constraints", "SavedGeometry"},
        pad.Name: {"Shape", "AddSubShape", "Length"},
    }
    if normalize_planar:
        # FreeCAD recreates the analytic datum shapes on FCStd restore.
        # Their placements, attachment, and other model properties still participate.
        editable.update({plane.Name: {"Shape"} for plane in doc.Objects if plane.TypeId == "PartDesign::Plane"})

    def original_direction(root):
        # Fingerprint against the source value, including workspaces made before direction edits were supported.
        value = root.find(".//Property[@name='Reversed'][@type='App::PropertyBool']/Bool")
        require(value is not None and value.get("value") in ("true", "false"), _UNSUPPORTED)
        value.set("value", "true" if source_reversed else "false")

    return _model_state(doc, stable_planar_attacher=normalize_planar, editable_properties=editable,
                        property_normalizers={pad.Name: original_direction})


def remember(doc, body, qualifier):
    source_pin, source = qualifier
    try:
        sketch, pad, radius, depth = _live_model(body, source)
        require(_close(radius, source.radius) and _close(depth, source.depth) and pad.Reversed == source.reversed,
                "The reconstructed dimensions differ from the original cylinder.")
    except ValueError:
        return
    doc.Meta = {**doc.Meta, MARKER: source_pin,
                _PLANAR_STATE: _state(doc, sketch, pad, source_reversed=source.reversed, normalize_planar=True)}


def write(doc, body, source_path, target, same_solid):
    payload = read_source(source_path)
    require(sha256(payload).hexdigest() == doc.Meta.get(MARKER), "The original SOLIDWORKS 2024 source changed after Open.")
    tree = read_tree(str(source_path))
    source = records.tree_cylinder(tree) if tree is not None else None
    require(source is not None, "The original SOLIDWORKS sketch and extrusion could not be verified.")
    sketch, pad, radius, depth = _live_model(body, source)
    planar_state = doc.Meta.get(_PLANAR_STATE)
    expected = planar_state if planar_state is not None else doc.Meta.get(_STATE)
    require(_state(doc, sketch, pad, source_reversed=source.reversed,
                   normalize_planar=planar_state is not None) == expected, _UNSUPPORTED)
    archive = codecs()[0]["parse_archive"](payload)
    encoded = records.rewrite(archive, source, radius, depth, reverse_direction=pad.Reversed != source.reversed)
    with target.open("xb") as output:
        output.write(encoded)
    reread = read_tree(str(target))
    checked = records.tree_cylinder(reread) if reread is not None else None
    require(checked is not None and checked.labels == source.labels and checked.diameter == source.diameter
            and checked.plane == source.plane and checked.reversed == pad.Reversed
            and _close(checked.radius * 1000, radius * 1000) and _close(checked.depth * 1000, depth * 1000),
            "The staged SOLIDWORKS sketch or pad did not recover its edited driving dimensions.")
    require(same_solid(body, target), "The staged SOLIDWORKS file differs from the live cylinder shape.")
    require(read_source(source_path) == payload, "The original SOLIDWORKS 2024 source changed during Save As.")
