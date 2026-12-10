# SPDX-License-Identifier: LGPL-2.1-or-later
"""Guard a depth-only native Save As of the measured active Tall configuration."""

from functools import lru_cache
from hashlib import sha256
import json
from math import isclose
from pathlib import Path
from runpy import run_path
from xml.etree.ElementTree import ParseError

from .native_named_configuration_records import config_records
from .native_upper_block import CONSTRAINT_FIELDS, FIELDS, _normal
from .sldtree.archive import read_names, read_scalars
from .sldtree.configuration_objects import part_configuration_objects
from .sldtree.reader import MAX_FILE_SIZE


MARKER = "FreeWorksTallDepthState"
SOURCE_DIGEST = "FreeWorksTallDepthSourceHash"
OPERATIONS = ("Sketcher::SketchObject", "PartDesign::Pad", "Sketcher::SketchObject", "PartDesign::Pocket")
GEOMETRY = {"Part::GeomLineSegment": ("StartPoint", "EndPoint"), "Part::GeomCircle": ("Center", "Axis", "Radius")}


@lru_cache(maxsize=1)
def writer():
    return run_path(str(Path(__file__).resolve().with_name("native_trial") / "write-tall-depth.py"))


def original(path):
    support = writer()["ARCHIVE"]
    if not 0 < path.stat().st_size <= MAX_FILE_SIZE:
        raise ValueError("Tall source has an unsupported archive size")
    try:
        return support["read_archive"](path)
    except support["ArchiveError"] as error:
        raise ValueError("Could not re-read the original Tall native part") from error


def _geometry(sketch):
    for index, geometry in enumerate(sketch.Geometry):
        attributes = GEOMETRY[geometry.TypeId]
        yield (geometry.TypeId, sketch.getConstruction(index), tuple(getattr(geometry, name) for name in attributes))


def _empty_material_row(item):
    return (item.Name == "Material" and item.Label == "Material <not specified>"
            and item.TypeId == "App::FeaturePython"
            and getattr(getattr(item, "Proxy", None), "Type", None) == "SWStyle::Material"
            and item.MaterialName == "" and item.MaterialUUID == "" and item.Density == 0)


def _state(doc, body, *, edit="depth", ignore_empty_material=False):
    group = list(body.Group)
    operations = [item for item in group if item.TypeId not in {"PartDesign::Line", "PartDesign::Plane"}]
    if tuple(item.TypeId for item in operations) != OPERATIONS or body.Tip != operations[-1]:
        raise ValueError("Expected the measured Sketch, Pad, Sketch, Pocket order")
    pad, pocket = operations[1], operations[3]
    if (pad.Type != "Length" or pocket.Type != "ThroughAll" or pad.Reversed or pad.Midplane
            or pad.Profile[0] != operations[0] or pocket.Profile[0] != operations[2]):
        raise ValueError("Expected the original blind Pad and through-all Pocket")

    records = [(item.Name, item.Label, item.TypeId) for item in doc.Objects
               if not (ignore_empty_material and _empty_material_row(item))]
    for item in (body, *group):
        supporting_type = "PartDesign::Pad" if item == pocket else item.TypeId
        fields = ("Placement ExpressionEngine " + FIELDS[supporting_type]).split()
        if edit in {"depth", "depth_and_suppression"} and item == pad:
            fields.remove("Length")
        if edit in {"suppression", "depth_and_suppression"} and item == pocket:
            fields.remove("Suppressed")
        # The extrusion properties introduced by different FreeCAD builds vary.
        # Record the field name with its value so a change in the actual roster fails closed.
        props = [(name, item.getPropertyByName(name)) for name in fields if name in item.PropertiesList]
        if item.TypeId == "Sketcher::SketchObject":
            props += [("Geometry", tuple(_geometry(item))),
                      ("Constraints", tuple([getattr(row, key) for key in CONSTRAINT_FIELDS] for row in item.Constraints))]
        records.append((item.Name, props))
    return sha256(json.dumps(_normal(records), ensure_ascii=True).encode()).hexdigest(), pad


def _history(data):
    names = read_names(data)
    return names, read_scalars(data, names)


def remember(doc, body, path, streams):
    try:
        parameter, _ = writer()["native_scope"](streams, part_configuration_objects, config_records)
        state, pad = _state(doc, body)
        if not isclose(pad.Length.Value, parameter.value*1000, rel_tol=0, abs_tol=1e-7):
            return
        archive = original(Path(path))
        if any(name not in archive.streams or archive.streams[name].expanded != data for name,data in streams.items()):
            return
    except (AttributeError, KeyError, OSError, ParseError, TypeError, ValueError):
        return
    doc.Meta = {**dict(doc.Meta), MARKER: state, SOURCE_DIGEST: sha256(archive.data).hexdigest()}


def write(doc, body, source, target):
    from .part import configured_bodies
    from .sw2fc import xt

    state, pad = _state(doc, body)
    if state != doc.Meta.get(MARKER):
        raise ValueError("Native Tall Save As supports only the original Pad length")
    archive = original(source)
    if sha256(archive.data).hexdigest() != doc.Meta.get(SOURCE_DIGEST):
        raise ValueError("Reopen the native part after its source has changed")
    writer()["write"](archive, target, xt, part_configuration_objects, config_records, _history, pad.Length.Value)
    (_label, saved, _appearance), = configured_bodies(target, 1)
    live = body.Shape
    if (len(saved.Solids) != 1 or not saved.isValid() or not saved.Solids[0].isClosed()
            or live.cut(saved).Volume + saved.cut(live).Volume > 1e-7):
        raise ValueError("The saved Tall solid differs from the edited FreeCAD body")
