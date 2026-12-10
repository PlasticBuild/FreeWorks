# SPDX-License-Identifier: LGPL-2.1-or-later
"""Recognize and guard the reconstructed Upper Block pitch edit before native export."""

from functools import lru_cache
from hashlib import sha256
import json
from math import isclose
from pathlib import Path
from runpy import run_path
from xml.etree.ElementTree import ParseError

import FreeCAD as App


MARKER = "FreeWorksUpperBlockPitchState"
SOURCE_DIGEST = "FreeWorksUpperBlockSourceHash"

SKETCH_FIELDS = "AttachmentOffset AttachmentSupport ExternalGeometry MakeInternals MapMode MapReversed MapPathParameter"
DATUM_FIELDS = "AttachmentOffset AttachmentSupport MapMode MapReversed MapPathParameter"
FIELDS = {
    "PartDesign::Body": "AllowCompound BaseFeature Tip",
    "PartDesign::Line": DATUM_FIELDS,
    "PartDesign::Plane": DATUM_FIELDS,
    "Sketcher::SketchObject": SKETCH_FIELDS,
    "PartDesign::Pad": ("AllowMultiFace AlongSketchNormal BaseFeature Direction FuzzyTolerance Length Length2 Midplane "
                        "Offset Offset2 Profile ReferenceAxis Refine Reversed SideType Suppressed TaperAngle TaperAngle2 "
                        "Type Type2 UpToFace UpToFace2 UpToShape UpToShape2 UseCustomVector"),
    "PartDesign::LinearPattern": ("BaseFeature Direction Direction2 FuzzyTolerance Length2 Mode Mode2 Occurrences "
                                  "Occurrences2 Offset2 Originals Refine Reversed Reversed2 SpacingPattern "
                                  "SpacingPattern2 Spacings Spacings2 Suppressed TransformMode"),
}
OPERATIONS = ("Sketcher::SketchObject", "PartDesign::Pad", "Sketcher::SketchObject",
              "Sketcher::SketchObject", "PartDesign::Pad", "PartDesign::LinearPattern")
CONSTRAINT_FIELDS = "Type Name Value Driving IsActive InVirtualSpace First FirstPos Second SecondPos Third ThirdPos".split()


def _normal(value):
    if isinstance(value, float):
        return round(value, 10) or 0.0
    if isinstance(value, (str, int, bool)) or value is None:
        return value
    if isinstance(value, (tuple, list)):
        return tuple(_normal(item) for item in value)
    if isinstance(value, App.Vector):
        return _normal((value.x, value.y, value.z))
    if isinstance(value, App.Placement):
        return _normal((value.Base, value.Rotation.Q))
    if isinstance(value, App.Units.Quantity):
        return _normal(value.Value)
    if hasattr(value, "Name") and hasattr(value, "TypeId"):
        return value.Name
    raise ValueError(f"Unrecognized Upper Block property value {type(value).__name__}")


def _geometry(sketch):
    for index, segment in enumerate(sketch.Geometry):
        attrs = ("StartPoint", "EndPoint")
        if segment.TypeId == "Part::GeomArcOfCircle":
            attrs += ("Center", "Axis", "Radius", "FirstParameter", "LastParameter")
        elif segment.TypeId != "Part::GeomLineSegment":
            raise ValueError("Expected the original Upper Block line and arc profiles")
        yield (segment.TypeId, sketch.getConstruction(index), tuple(getattr(segment, attr) for attr in attrs))


def _state(body):
    pattern = body.Tip
    group = tuple(body.Group)
    operations = [item for item in group if item.TypeId not in {"PartDesign::Line", "PartDesign::Plane"}]
    if (tuple(item.TypeId for item in operations) != OPERATIONS or pattern != operations[-1]
            or pattern.Mode != "Extent" or pattern.Occurrences != 15 or pattern.Reversed
            or list(pattern.Originals) != [operations[-2]]):
        raise ValueError("Expected the original Upper Block 15-instance additive pattern")
    records = []
    for item in (body, *group):
        fields = ("Placement ExpressionEngine " + FIELDS[item.TypeId]).split()
        record = [item.Name, item.Label, item.TypeId, [item.getPropertyByName(name) for name in fields]]
        if item.TypeId == "Sketcher::SketchObject":
            record.append(tuple(_geometry(item)))
            record.append(tuple([getattr(row, key) for key in CONSTRAINT_FIELDS] for row in item.Constraints))
        records.append(record)
    return sha256(json.dumps(_normal(records), ensure_ascii=True).encode()).hexdigest()


@lru_cache(maxsize=1)
def writer():
    directory = Path(__file__).resolve().with_name("native_trial")
    return run_path(str(directory / "write-upper-block-pitch.py"))


def prefer_measured_pattern(tree, path):
    from .sldtree.reader import MAX_FILE_SIZE

    measured = [(row["name"], row["type"]) for row in tree["features"] if row["type"] not in {"OriginProfileFeature", "RefPlane"}]
    if measured != [("Sketch1", "ProfileFeature"), ("Boss-Extrude1", "Extrusion"), ("Sketch2", "ProfileFeature"),
                    ("Boss-Extrude2", "Extrusion"), ("LPattern1", "LPattern")]:
        return None
    nodes = {row["name"]: row for row in tree["features"]}
    pattern = nodes["LPattern1"]
    if (nodes["Boss-Extrude1"].get("depth") != 110 or nodes["Boss-Extrude2"].get("depth") != 3
            or pattern.get("D1TotalInstances") != 15 or pattern.get("D2TotalInstances") != 1
            or set(pattern.get("parents", ())) != {"Boss-Extrude1", "Boss-Extrude2"}):
        return None
    support = writer()
    archive = support["ARCHIVE"]
    try:
        path = Path(path)
        if path.stat().st_size > MAX_FILE_SIZE:
            return None
        with path.open("rb") as source:
            data = source.read(MAX_FILE_SIZE + 1)
        if len(data) > MAX_FILE_SIZE:
            return None
        recipe = support["layout"](archive["parse_archive"](data))
    except (OSError, ValueError, ParseError, archive["ArchiveError"]):
        return None
    if not isclose(pattern.get("D1Spacing") or 0, recipe.original_pitch * 1000, rel_tol=0, abs_tol=1e-9):
        return None
    pattern["preferred_seed"] = "Boss-Extrude2"
    pattern["preferred_direction"] = (0, 1, 0)
    return sha256(data).hexdigest()


def remember(doc, body, source_digest):
    try:
        state = _state(body)
    except (AttributeError, KeyError, ValueError):
        return
    doc.Meta = {**dict(doc.Meta), MARKER: state, SOURCE_DIGEST: source_digest}


def write(doc, body, target, same_solid):
    from .sw2fc import xt

    if _state(body) != doc.Meta.get(MARKER):
        raise ValueError("Native Upper Block Save As supports only its original pattern's pitch")
    source = Path(doc.Meta["FreeWorksSource"])
    data = source.read_bytes()
    if sha256(data).hexdigest() != doc.Meta.get(SOURCE_DIGEST):
        raise ValueError("Reopen the native Upper Block that has changed since Open")
    pattern = body.Tip
    pitch = pattern.Length.Value / (pattern.Occurrences - 1)
    if abs(pattern.Offset.Value - pitch) > 1e-9:
        raise ValueError("The measured extent and instance spacing disagree")
    target.write_bytes(writer()["rewrite"](data, xt, pitch))
    if not same_solid(body, target):
        raise ValueError("The saved Upper Block geometry differs from the edited FreeCAD pattern")
