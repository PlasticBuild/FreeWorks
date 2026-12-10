# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save the supported editable cylinder as a compact earlier-format SOLIDWORKS part."""

from functools import lru_cache
from hashlib import sha256
from math import isfinite
from pathlib import Path
from runpy import run_path


TRIAL = Path(__file__).with_name("native_trial") / "cylinder_core/history-structure-expansion"
MARKERS = {15000: "FreeWorksNativeCompactCylinder2022", 16000: "FreeWorksNativeCompactCylinder2023"}
UNSUPPORTED = "An earlier-format cylinder requires one centered circle with a driving radius and one straight blind Pad."


def available(release):
    base = TRIAL / "version-16000"
    common = ("configuration.py", "resolved.py", "write-cylinder.py")
    return (release in MARKERS and all((base / member).is_file() for member in (*common, "manager.py"))
            and (release == 16000 or all((TRIAL / "version-15000" / member).is_file()
                                         for member in (*common, "model-metadata.py"))))


def _model(doc):
    from .native_export import _cylinder_dimensions, _one_body

    body = _one_body(doc)
    radius, depth = _cylinder_dimensions(body)
    pad = body.Tip
    sketch = pad.Profile[0]
    circle = sketch.Geometry[0]
    if (not all(isfinite(value) and value > 0 for value in (radius, depth))
            or not all(item.Placement.isIdentity() and not item.ExpressionEngine
                       and not getattr(item, "Suppressed", False) for item in (body, sketch, pad))
            or circle.Center.Length > 1e-7 or abs(circle.Axis.z - 1) > 1e-7
            or pad.Profile[1] or pad.SideType != "One side" or not pad.AlongSketchNormal or pad.UseCustomVector
            or abs(pad.TaperAngle.Value) > 1e-7 or abs(pad.Offset.Value) > 1e-7):
        raise ValueError(UNSUPPORTED)
    for item in doc.Objects:
        shape = getattr(item, "Shape", None)
        if item not in (body, sketch, pad) and shape is not None and not shape.isNull() and shape.Solids:
            raise ValueError(UNSUPPORTED)
    return body, radius, depth


def can_author(doc, release):
    """Offer earlier-format export for the live shape family serialized by that writer."""
    if doc.Meta.get("FreeWorksSourceKind") == "sldprt" or not available(release):
        return False
    try:
        _model(doc)
    except (AttributeError, TypeError, ValueError):
        return False
    return True


def remember(doc, source, release):
    try:
        raw = _read(source)
    except (OSError, ValueError):
        return
    doc.Meta = {**doc.Meta, MARKERS[release]: sha256(raw).hexdigest()}


def _read(source):
    from .sldtree.reader import MAX_FILE_SIZE

    with Path(source).open("rb") as handle:
        raw = handle.read(MAX_FILE_SIZE + 1)
    if not 0 < len(raw) <= MAX_FILE_SIZE:
        raise ValueError("The earlier-format part exceeds the supported archive size.")
    return raw


@lru_cache(maxsize=2)
def _writer(release):
    return run_path(str(TRIAL / f"version-{release}/write-cylinder.py"))["build_part"]


def qualifies(doc, release):
    return release in MARKERS and (bool(doc.Meta.get(MARKERS[release])) or can_author(doc, release))


def write(doc, staged, target, *, release):
    from .native_export import _same_solid, _source
    from .sldtree.compact_cylinder import _owners
    from .sldtree.container import read_streams
    from .native_named_configuration_records import cylinder_parameters

    source = None
    saved_pin = doc.Meta.get(MARKERS[release])
    writer = _writer(release)
    if saved_pin:
        source = _source(doc, "sldprt")
        if target.resolve() == source.resolve() or (target.exists() and target.samefile(source)):
            raise ValueError("Use a new file for this edit so the original earlier-format part is preserved.")
        raw = _read(source)
        if sha256(raw).hexdigest() != saved_pin:
            raise ValueError("The earlier-format source part changed after Open.")
        _, contents = read_streams(raw)
        leaf, _ = _owners(contents, release)
        original = cylinder_parameters(contents["Contents/Config-0-ResolvedFeatures"])
        if raw != writer(leaf, original["radius_mm"], original["pad_mm"]):
            raise ValueError("The compact source does not match the earlier-format writer's own records.")
    elif not can_author(doc, release):
        raise ValueError(UNSUPPORTED)
    body, radius, depth = _model(doc)
    data = writer(staged.stem + ".SLDPRT", radius, depth)
    with staged.open("xb") as handle:
        handle.write(data)
    if not _same_solid(body, staged):
        raise ValueError("The earlier-format solid differs from the editable FreeCAD part.")
    if source is not None and _read(source) != raw:
        raise ValueError("The earlier-format source part changed during Save As.")
