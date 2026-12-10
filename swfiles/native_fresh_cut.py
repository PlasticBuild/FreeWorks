# SPDX-License-Identifier: LGPL-2.1-or-later
"""Author an earlier-format part with an editable circular through-all Pocket."""

from functools import lru_cache
from hashlib import sha256
from math import hypot, isfinite
from runpy import run_path
from struct import error as StructError
from xml.etree.ElementTree import ParseError, fromstring
from zlib import error as ZlibError


MARKER = "FreeWorksNativeCompactThroughCut"
EARLIER_FORMATS = (15000, 16000)
UNSUPPORTED = "Expected a centered circular Pad and one circular through-all Pocket on the Front Plane."


def _model(doc):
    from .native_export import _cut_inputs, _model_operations, _one_body, _require

    body = _one_body(doc)
    features = _model_operations(body)
    measurements = _cut_inputs(features)
    radius, depth, x, y, hole = measurements
    _require(all(isfinite(value) for value in measurements) and min(radius, depth, hole) > 0
             and hypot(x, y) + hole < radius, UNSUPPORTED)
    _require(body.Tip == features[3], UNSUPPORTED)
    validate_profile_chain(doc, body, features, UNSUPPORTED)
    return body, measurements


def validate_profile_chain(doc, body, features, message):
    """Check the shared centered Pad and Pocket inputs in a fresh native part."""
    from .native_export import _require

    base, pad, opening, pocket = features[:4]
    _require(body.BaseFeature is None and pocket.BaseFeature == pad
             and not base.ExternalGeometry and not opening.ExternalGeometry, message)
    _require(all(feature.Placement.isIdentity() and not feature.ExpressionEngine
                 and not getattr(feature, "Suppressed", False) for feature in (body, *features)), message)
    _require(all(not feature.Profile[1] and feature.SideType == "One side" and feature.AlongSketchNormal
                 and not feature.UseCustomVector and abs(feature.Offset.Value) < 1e-7
                 and abs(feature.TaperAngle.Value) < 1e-7 for feature in (pad, pocket)), message)
    for sketch in (base, opening):
        _require(all(plane in body.Origin.OriginFeatures and plane.Role == "XY_Plane" and not any(subnames)
                     for plane, subnames in sketch.AttachmentSupport), message)
    for feature in doc.Objects:
        shape = getattr(feature, "Shape", None)
        if feature not in (body, *features) and shape is not None and not shape.isNull() and shape.Solids:
            raise ValueError(message)


def can_author(doc, release):
    from .native_export import CUT_WRITER, PROTOTYPE
    from .native_fresh_cylinder import available

    source = PROTOTYPE / CUT_WRITER
    if (doc.Meta.get("FreeWorksSourceKind") or not available(release)
            or not all((source.parent / name).is_file() for name in (source.name, "older-metadata.py", "older-resolved.py"))):
        return False
    try:
        _model(doc)
    except (AttributeError, TypeError, ValueError):
        return False
    return True


def qualifies(doc, release):
    return release in EARLIER_FORMATS and (bool(doc.Meta.get(MARKER)) or can_author(doc, release))


@lru_cache(maxsize=1)
def _writer():
    from .native_export import CUT_WRITER, PROTOTYPE

    return run_path(str(PROTOTYPE / CUT_WRITER))["build_earlier_part"]


def remember(doc, path, tree):
    """Recognize the exact source-less archive when reopened through normal Open."""
    from .native_fresh_cylinder import _read
    from .sldtree.container import read_streams

    names = tuple(row.get("name") for row in tree["features"] if row.get("kind") != "plane")
    if names != ("Sketch1", "Boss-Extrude1", "Sketch2", "Cut-Extrude1"):
        return
    try:
        raw = _read(path)
        _, streams = read_streams(raw)
        if len(streams) != 13 or streams.get("Header2") != streams.get("Contents/Config-0-ModelHeader"):
            return
        features = streams["swXmlContents/Features"]
        if b"<!" in features:
            return
        manifest = fromstring(features)
        version = manifest.get("swVersion")
        if version not in ("15000", "16000"):
            return
        file, = manifest.findall("{*}swHeader/{*}swFile")
        leaf = file.attrib["swPath"]
        _, dimensions = _model(doc)
        # Sketch coordinates are expressed in metres on disk. Undo any
        # conversion noise when the rounded tuple regenerates the exact source.
        rounded = tuple(round(value, 12) for value in dimensions)
        encode = _writer()
        if all(encode(leaf, *measurements, release=int(version)) != raw
               for measurements in dict.fromkeys((rounded, dimensions))):
            return
    except (AttributeError, KeyError, OSError, ParseError, StructError, TypeError, ValueError, ZlibError):
        return
    doc.Meta = {**doc.Meta, MARKER: sha256(raw).hexdigest()}


def write(doc, staged, target, *, release):
    from .native_export import _require, _same_solid, _source
    from .native_fresh_cylinder import _read

    source = None
    if saved_pin := doc.Meta.get(MARKER):
        source = _source(doc, "sldprt")
        _require(target.resolve() != source.resolve() and (not target.exists() or not target.samefile(source)),
                 "Use a new file for the native through-cut edit to preserve the original source.")
        _require(sha256(_read(source)).hexdigest() == saved_pin, "The earlier-format through-cut source changed after Open.")

    body, measurements = _model(doc)
    # Match the model precision after a metres-to-millimetres Open conversion.
    dimensions = tuple(round(value, 12) for value in measurements)
    data = _writer()(staged.stem + ".SLDPRT", *dimensions, release=release)
    with staged.open("xb") as output:
        output.write(data)
    if not _same_solid(body, staged):
        raise ValueError("The generated earlier-format cut differs from the editable FreeCAD model.")
    if source is not None:
        _require(sha256(_read(source)).hexdigest() == saved_pin, "The earlier-format through-cut source changed during Save As.")
