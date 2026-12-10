# SPDX-License-Identifier: LGPL-2.1-or-later
"""Author the measured editable three-body Copy stack from a FreeWorks model."""

from functools import lru_cache
from pathlib import Path
from runpy import run_path

import FreeCAD as App

from .body_transform import matches_body_set
from .native_body_mirror import KEEP, container
from .native_body_position import HISTORY, PARTITION, near, require
from .native_composed_body import recipe, stack, supported_edit
from .native_composed_profile import native_profiles, section


SUPPORT = Path(__file__).with_name("native_trial") / "composed_body"
HISTORY_WRITER = SUPPORT / "history/generate.py"
GEOMETRY = SUPPORT / "geometry/generate-composed-geometry.py"
NAMES = ("Sketch1", "Boss-Extrude1", "Sketch2", "Cut-Extrude1", "Control-body-mirror", "Control-copy", "Control-scale")


def dimensions(doc, body):
    operations = stack(body)
    require(operations is not None and operations[1].KeepOriginal and body.AllowCompound,
            "Expected Body Mirror followed by one reflected-body Copy and Scale of all three bodies")
    require(not doc.Meta.get("FreeWorksSource") and not getattr(body, "FwSourceFile", ""),
            "The existing native source must qualify for the editable body-stack writer")
    mirror, copy, scale = operations
    features = [obj for obj in body.Group if obj.TypeId not in {"PartDesign::Plane", "PartDesign::Line"}]
    require(tuple(obj.Label for obj in features) == NAMES
            and tuple(obj.TypeId for obj in features[:4]) == ("Sketcher::SketchObject", "PartDesign::Pad",
                                                              "Sketcher::SketchObject", "PartDesign::Pocket")
            and features[4:] == list(operations),
            "Expected the measured seven-feature layout and native feature names")
    rectangle, pad, bore, cut = features[:4]
    require(all(obj.Placement.isIdentity() and not obj.ExpressionEngine for obj in (body, *features))
            and not any(getattr(obj, "Suppressed", False) for obj in features),
            "Expected active features and local dimensions at the document origin")
    require(pad.Profile[0] == rectangle and pad.Type == "Length" and not pad.Reversed and not pad.Midplane
            and cut.Profile[0] == bore and cut.BaseFeature == pad and cut.Type == "ThroughAll"
            and cut.Reversed and not cut.Midplane and mirror.BaseFeature == cut,
            "Expected the blind Pad and reversed through-all Pocket of the original sketches")
    plane = mirror.MirrorPlane
    require(plane is not None and plane.TypeId == "PartDesign::Plane" and plane.Label == "Right Plane"
            and plane.Placement.Base.Length < 1e-7
            and near(abs(plane.Placement.Rotation.multVec(App.Vector(0, 0, 1)).x), 1.),
            "Choose the original origin Right Plane for Body Mirror")

    profile = section(rectangle, bore, require_origin=True)
    depth, translation, factor = pad.Length.Value / 1000., tuple(axis / 1000. for axis in copy.Translation), scale.Factor
    require(supported_edit(translation, factor, depth, profile), "Choose separated Copy solids and valid Pad and Scale parameters")
    return depth, translation, factor, profile


@lru_cache(maxsize=1)
def builders():
    require(HISTORY_WRITER.is_file() and GEOMETRY.is_file(), "The native composed authoring resources are unavailable")
    return run_path(str(HISTORY_WRITER))["generate"], run_path(str(GEOMETRY))["frame"]


def write(doc, body, target):
    from . import part
    from .sw2fc import xt

    depth, translation, factor, profile = dimensions(doc, body)
    generate, frame = builders()
    streams = generate(depth, translation, factor, profile=profile)
    require(set(streams) == set(KEEP) - {PARTITION}, "Unexpected native composed authoring stream inventory")
    width, height, x, y, radius = profile
    streams[PARTITION] = frame(xt, depth, translation, factor, width_m=width, height_m=height,
                               bore_center_m=(x, y), bore_radius_m=radius)
    encoded = container()["build"](streams)
    expanded, layout, drive = recipe(encoded)
    read_profile = native_profiles()["read_profile_history"](expanded[HISTORY])
    require(expanded == streams and layout.copy and layout.translation_si == translation
            and layout.uniform_factor == factor and drive.value == depth
            and all(near(value, expected) for value, expected in zip(read_profile, profile, strict=True)),
            "The newly generated native composed feature records failed readback")
    target.write_bytes(encoded)
    native = part.reference_shape(part.exact_bodies(str(target), use_bridge=False))
    require(matches_body_set(body.Shape, native, 3), "The generated native body roles differ from the FreeCAD model")
