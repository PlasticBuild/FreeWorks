# SPDX-License-Identifier: LGPL-2.1-or-later
"""Author the measured editable Delete Face timelines from a FreeWorks model."""

from functools import lru_cache
from hashlib import sha256
from pathlib import Path, PureWindowsPath

from . import native_delete_patch as patch
from .delete_patch import (
    DeletePatch, cylinder_data, feature_mode, matches_result, same_circle, selected_face, stock_cap,
)
from .native_fresh_grid import _builder, _retitle


_STARTERS = {
    (1, 0): ("fresh-delete-patch.bin", "FreeWorksPatchSeed",
             "953b3c53a456a8e93cda665063224fe60042ff1580e1e30c186e98f13b65125e"),
    (1, 1): ("fresh-delete-patch-radii.bin", "FreeWorksRadialPatchSeed",
             "5f2af3a3add6fed042f759e70c3ac8307681d48bece74382e4462ce3141fff01"),
    (0, 0): ("fresh-delete-sheet-left.bin", "FreeWorksDeleteSheetLeft",
             "cb737c3a00f5df74718747fc148ec70722783601414e7bf0104a3daa104a145b"),
    (0, 1): ("fresh-delete-sheet-right.bin", "FreeWorksDeleteSheetRight",
             "10cc7559bf8fa537262b7f196dd672603a60b71d936782cecc8d1b9f4e4dc1ae"),
    (2, 1): ("fresh-delete-fill.bin", "FreeWorksDeleteFill",
             "3c323d13143b3856b1450b2d5f459dc450bb6ef71fec828d563b49e277acb780"),
    (3, "top"): ("fresh-delete-top-fill.bin", "FreeWorksDeleteTopFill",
             "a04c4cdea8c503a1660c7204b5121637a5556dbe97914f9a7a8c39f080539c85"),
    (3, "bottom"): ("fresh-delete-bottom-fill.bin", "FreeWorksDeleteBottomFill",
                "0120835158c34cac1e90ea41233e3150b025f38d1424315a0d299b558556ef47"),
}
_TYPES = ("Sketcher::SketchObject", "PartDesign::Pad", "Sketcher::SketchObject",
          "PartDesign::Pocket", "PartDesign::FeaturePython")
_LABELS = ("Sketch1", "Boss-Extrude1", "Sketch2", "Cut-Extrude1", "DeleteFace1")
_ORIGIN_TYPES = {"App::Origin", "App::Line", "App::Plane", "App::Point"}


def candidate(body):
    tip = body.Tip
    if tip is None or tip.TypeId != _TYPES[-1]:
        return False
    if isinstance(tip.Proxy, DeletePatch):
        return True
    if "Faces" not in tip.PropertiesList:
        return False
    from swstyle.deleteface import DeleteFaceFeature

    return isinstance(tip.Proxy, DeleteFaceFeature)


def front_sketch(sketch, body):
    if not sketch.Placement.isIdentity() or sketch.ExternalGeometry:
        return False
    support = sketch.AttachmentSupport
    if not support:
        return sketch.MapMode == "Deactivated"
    return (sketch.MapMode == "FlatFace" and len(support) == 1
            and support[0][0] in body.Origin.OriginFeatures and support[0][0].Name.startswith("XY_Plane")
            and not any(support[0][1]))


def dimensions(doc, body):
    features = tuple(body.Group)
    patch.require(tuple(obj.TypeId for obj in features) == _TYPES and body.Tip == features[-1]
                  and all(obj in features or obj == body or obj.TypeId in _ORIGIN_TYPES for obj in doc.Objects)
                  and not doc.Meta.get("FreeWorksSource") and not getattr(body, "FwSourceFile", ""),
                  "Use one new Body with two sketches, Pad, through-all Pocket and Delete Face")
    outline, pad, circles, cut, tip = features
    patch.require(all(obj.Label in (name, obj.Name) for obj, name in zip(features, _LABELS, strict=True))
                  and all(obj.Placement.isIdentity() and not obj.ExpressionEngine
                          and not getattr(obj, "Suppressed", False) for obj in (body, *features)),
                  "Use the standard feature names and direct dimensions on the original active features")
    patch.require(front_sketch(outline, body) and front_sketch(circles, body),
                  "Use the origin XY plane for both sketches")
    patch.require(pad.Profile == (outline, []) and cut.Profile == (circles, []) and pad.Type == "Length"
                  and cut.Type == "ThroughAll" and pad.BaseFeature is None and cut.BaseFeature == pad
                  and tip.BaseFeature == cut and not pad.Reversed and cut.Reversed
                  and all(feature.SideType == "One side" and feature.Refine and not feature.UseCustomVector
                          for feature in (pad, cut)), "Use a blind Pad and a reversed through-all Pocket")
    bores = patch.live_circles(cut, allow_unnamed=True)
    mode = feature_mode(tip)
    driving_radii = bool(circles.Constraints)
    patch.require(mode == 1 or driving_radii,
                  "Use a driving radius on each bore to author this native Delete Face mode")

    if isinstance(tip.Proxy, DeletePatch):
        face = selected_face(tip)
    else:
        support, names = tip.Faces
        patch.require(support == cut and len(names) == 1, "Select one face from the through-all Pocket")
        face = cut.Shape.getElement(names[0])
    plane = stock_cap(cut.Shape, face)
    if mode == 3 and plane:
        slot = plane
    else:
        selected = cylinder_data(face)
        matched = [index for index, bore in enumerate(bores) if same_circle(selected, bore)]
        patch.require(len(matched) == 1, "Select one of the two through-bore walls")
        slot = matched[0]
    return slot, pad.Length.Value, patch.live_footprint(pad), bores, driving_radii, mode


@lru_cache(maxsize=len(_STARTERS))
def starter(mode, slot, driving_radii):
    name, title, digest = _STARTERS[(mode, slot if mode in (0, 3) else int(driving_radii))]
    payload = (Path(__file__).with_name("native_trial") / name).read_bytes()
    patch.require(sha256(payload).hexdigest() == digest, "The packaged Delete and Patch starter failed verification")
    _, streams, selection, target = patch.measured(payload)
    history = streams[patch.HISTORY]
    depth = patch.pad_depth(history, patch.read_names(history)).value
    footprint = patch.native_profiles()["read_rectangle_history"](history)[1]
    circles = patch.read_circles(history)
    patch.require(selection["mode"] == mode and (mode != 0 or slot == target)
                  and (mode != 3 or selection.get("plane") == slot and target is None)
                  and bool(patch.radius_slots(history)) == driving_radii, "The packaged Delete Face layout differs")
    return payload, title, (None if target is None else circles[target][0], depth, *footprint), circles


def write(doc, body, target):
    from . import part
    from .sw2fc import xt

    slot, depth, footprint, circles, driving_radii, mode = dimensions(doc, body)
    planar = isinstance(slot, str)
    selected = None if planar else circles[slot][0]
    filename = PureWindowsPath(target.name)
    patch.require(filename.name == target.name and filename.stem and filename.suffix.upper() == ".SLDPRT"
                  and not any(ord(ch) < 32 or ch in '\\/:*?"<>|' for ch in target.name),
                  "Choose a valid native part filename")
    starter_mode = 3 if planar else min(mode, 2)
    initial, title, measures, starter_circles = starter(starter_mode, slot, driving_radii)
    unchanged = starter_mode == mode and (planar or patch.near(selected, measures[0] * 1000))
    unchanged = unchanged and all(patch.near(actual, expected) for actual, expected in zip(
        (depth, *footprint), (value * 1000 for value in measures[1:]), strict=True))
    unchanged = unchanged and all(same_circle(circle, tuple(value * 1000 for value in original))
                                  for circle, original in zip(circles, starter_circles, strict=True))
    selected_metres = None if planar else selected / 1000
    encoded = initial if unchanged else patch.rewrite(initial, xt, selected_metres, depth,
                                                       footprint_mm=footprint, circles_mm=circles, new_mode=mode)
    _, streams, _, _ = patch.measured(encoded)
    _retitle(streams, filename.stem, target.name, prior_title=title)
    payload = _builder()(streams)
    _, checked, selection, which = patch.measured(payload)
    drive = patch.pad_depth(checked[patch.HISTORY], patch.read_names(checked[patch.HISTORY]))
    saved_footprint = patch.native_profiles()["read_rectangle_history"](checked[patch.HISTORY])[1]
    saved_circles = patch.read_circles(checked[patch.HISTORY])
    picked = which is None and selection.get("plane") == slot if planar else (
        which == slot and patch.near(saved_circles[which][0], selected_metres))
    patch.require(checked == streams and picked
                  and patch.near(drive.value, depth / 1000)
                  and selection["mode"] == mode
                  and bool(patch.radius_slots(checked[patch.HISTORY])) == driving_radii
                  and all(same_circle(tuple(value * 1000 for value in saved), entered)
                          for saved, entered in zip(saved_circles, circles, strict=True))
                  and all(patch.near(saved, expected / 1000) for saved, expected in zip(saved_footprint, footprint, strict=True)),
                  "The fresh Delete and Patch failed native readback")
    target.write_bytes(payload)
    (_, native, _), = part.exact_bodies(str(target), use_bridge=False)
    patch.require(matches_result(body.Shape, native, mode), "The native Delete Face result differs from the FreeCAD model")
