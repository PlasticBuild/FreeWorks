# SPDX-License-Identifier: LGPL-2.1-or-later
"""Validate live edits to the measured native cylinder Shell."""

from hashlib import sha256
from math import isclose, isfinite, pi
from pathlib import Path
from struct import error as StructError

import FreeCAD as App
import Part

from . import native_shell_records as records
from .sldtree.reader import MAX_FILE_SIZE


MARKER = "FreeWorksNativeCylinderShellSourcePin"
FEATURES = ("Sketch1", "Boss-Extrude1", "Shell1")
TYPES = ("Sketcher::SketchObject", "PartDesign::Pad", "PartDesign::Thickness")
UNSUPPORTED = ("Native Shell Save As supports only a thickness edit of the measured inward Shell on a centered "
               "R10 by 15 mm blind Pad. Save other edits as FCStd.")


def _near(left, right):
    return isclose(left, right, rel_tol=0, abs_tol=1e-7)


def _require(condition, reason=UNSUPPORTED):
    if not condition:
        raise ValueError(reason)


def _valid_measure(shape, faces):
    return not shape.isNull() and shape.isValid() and shape.isClosed() and len(shape.Solids) == 1 and len(shape.Faces) == faces


def _matches(actual, expected, faces):
    return (_valid_measure(actual, faces) and _valid_measure(expected, faces)
            and actual.cut(expected).Volume + expected.cut(actual).Volume < 1e-8)


def _identity(placement):
    return placement.Base.Length < 1e-7 and placement.Rotation.isSame(App.Rotation(), 1e-7)


def live_thickness(body, selected_mm=(0., 0., 15.)):
    """Return an eligible live Thickness drive in mm or raise before staging."""
    datums = {"PartDesign::Plane", "PartDesign::Line"}
    features = [item for item in body.Group if item.TypeId not in datums]
    _require(tuple(item.TypeId for item in features) == TYPES and body.Tip == features[-1])
    sketch, pad, shell = features
    _require(tuple(item.Label for item in features) == FEATURES and all(
        _identity(item.Placement) and not item.ExpressionEngine and not getattr(item, "Suppressed", False)
        for item in (body, *features)))
    _require(sketch.GeometryCount == 1 and sketch.ConstraintCount == 1 and not sketch.getConstruction(0))
    circle = sketch.Geometry[0]
    drive = sketch.Constraints[0]
    _require(isinstance(circle, Part.Circle) and _near(circle.Radius, 10) and circle.Center.Length < 1e-7
             and _near(circle.Axis.z, 1) and drive.Type == "Radius" and drive.First == 0
             and sketch.getDriving(0) and _near(sketch.getDatum(0).Value, 10))
    profile, refs = pad.Profile
    _require(profile == sketch and not refs and pad.Type == "Length" and pad.SideType == "One side"
             and pad.AlongSketchNormal and not pad.UseCustomVector and not pad.Reversed and not pad.Midplane
             and _near(pad.Offset.Value, 0) and _near(pad.TaperAngle.Value, 0) and _near(pad.Length.Value, 15)
             and pad.Refine)
    base_shape = Part.makeCylinder(10, 15)
    _require(_matches(pad.Shape, base_shape, 3))
    owner, names = shell.Base
    _require(owner == pad and len(names) == 1 and shell.Reversed and shell.Mode == "Skin"
             and shell.Join == "Intersection" and not shell.Intersection and shell.Refine)
    try:
        face = pad.Shape.getElement(names[0])
    except (Part.OCCError, ValueError) as exc:
        raise ValueError(UNSUPPORTED) from exc
    point = App.Vector(*selected_mm)
    _require(isinstance(face, Part.Face) and isinstance(face.Surface, Part.Plane) and
             (_near(face.Area, pi * 100) and (point - face.CenterOfMass).Length < 1e-7))
    depth = shell.Value.Value
    _require(isfinite(depth) and 2 <= depth <= 2.5, "The measured Shell thickness interval is 2.0 to 2.5 mm.")
    cavity = Part.makeCylinder(10 - depth, 15 - depth, App.Vector(0, 0, depth))
    exact = base_shape.cut(cavity).removeSplitter()
    _require(_matches(body.Shape, exact, 5), "The live Shell differs from the measured inward Shell solid.")
    return depth


def require_new_destination(source, target):
    _require(target.resolve() != source.resolve() and (not target.exists() or not target.samefile(source)),
             "Choose a new destination so the original native Shell source is preserved.")


def _source_bytes(source):
    try:
        with source.open("rb") as opened:
            payload = opened.read(MAX_FILE_SIZE + 1)
    except OSError as exc:
        raise ValueError("The original native Shell source is unavailable.") from exc
    _require(0 < len(payload) <= MAX_FILE_SIZE, "The native Shell source has an unsupported size.")
    return payload


def remember(doc, body, source, tree):
    """Record the exact source only after the editable Shell and source both qualify."""
    features = [feature for feature in tree["features"] if feature.get("kind") != "plane"]
    if len(features) != 3 or not features[-1].get("native_cylinder_shell"):
        return
    try:
        payload = _source_bytes(Path(source))
        measured = records.inspect(payload)
        if _near(live_thickness(body, measured.selector_point_mm), measured.thickness_mm):
            doc.Meta = {**doc.Meta, MARKER: sha256(payload).hexdigest()}
    except (AttributeError, KeyError, TypeError, ValueError, StructError):
        # The reader admits valid native save histories outside the compact writer layout.
        return


def write(doc, body, source, staged):
    """Stage an exact native Shell and check it with the independent solid decoder."""
    _require(doc.Meta.get("FreeWorksSourceKind") == "sldprt" and doc.Meta.get("FreeWorksTree") == "tree"
             and staged.suffix.casefold() == ".sldprt", UNSUPPORTED)
    pin = doc.Meta.get(MARKER)
    _require(pin, "Open a qualified native Shell source before attempting this edit.")
    group = {body, *body.Group, body.Origin, *body.Origin.OriginFeatures}
    _require(not any(item not in group and (
        item.TypeId in {"App::Part", "App::Link"} or hasattr(item, "Shape") and not item.Shape.isNull())
        for item in doc.Objects), "The document contains other geometry outside the measured Shell body.")
    payload = _source_bytes(source)
    _require(sha256(payload).hexdigest() == pin,
             "The original native Shell source changed after Open.")
    measured = records.inspect(payload)
    thickness = live_thickness(body, measured.selector_point_mm)
    staged.write_bytes(records.rewrite_for_save(payload, thickness))
    from .sw2fc.convert import convert

    bodies = convert(str(staged), verbose=False)[0]
    _require(len(bodies) == 1 and _matches(body.Shape, bodies[0][1], 5),
             "The staged native Shell differs from the live solid.")
