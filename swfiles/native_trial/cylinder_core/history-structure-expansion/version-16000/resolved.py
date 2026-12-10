# SPDX-License-Identifier: LGPL-2.1-or-later
"""Emit a scratch 16000 ResolvedFeatures stream from the generated cylinder history."""

from dataclasses import dataclass
from functools import lru_cache
from math import isfinite
from pathlib import Path, PureWindowsPath
from runpy import run_path
from struct import pack, unpack_from


@dataclass(frozen=True)
class Omission:
    role: str
    offset: int
    field: bytes


@lru_cache(maxsize=4)
def _writer(path):
    return run_path(str(path))


def _layout_omissions(payload, writer, binding):
    resolved = writer["RF"]
    declare = writer["DECL"]
    le = writer["le"]
    component = resolved["component"](0)
    projected = resolved["component"](10001)
    handle = writer["handle_component"]()
    version = le("I", 17000)
    feature_time = resolved["FEATURE_TIME"]
    template_time = resolved["TEMPLATE_TIME"]
    owner = resolved["owner"](binding)
    anchor_specs = (
        ("Sketch1 history component",
         declare("moCompFeature_c") + component + le("II", binding.sketch_id, feature_time),
         len(declare("moCompFeature_c")) + len(component) - 4, version),
        ("Pad history component",
         le("H", 0x8079) + component + le("II", binding.boss_id, feature_time),
         2 + len(component) - 4, version),
        ("default Front Plane component",
         declare("moCompRefPlane_c") + component + le("II", binding.front_plane_id, template_time),
         len(declare("moCompRefPlane_c")) + len(component) - 4, version),
        ("projected Origin component",
         declare("moCompSketchEntHandle_c") + projected + le("II", binding.origin_id, template_time),
         len(declare("moCompSketchEntHandle_c")) + len(projected) - 4, version),
        ("radial display handle component",
         declare("moSkDimHandleRadial_c") + handle,
         len(declare("moSkDimHandleRadial_c")) + 78, version),
        ("Sketch1 Front Plane support",
         resolved["front_plane"](binding), len(component) - 4, version),
        ("body chooser Default external owner",
         owner, len(owner) - 16, bytes(4)),
        ("Pad distance display handle component",
         declare("moFeatureDimHandle_c") + handle,
         len(declare("moFeatureDimHandle_c")) + 78, version),
    )
    omissions = []
    last_end = 0
    for role, anchor, relative, field in anchor_specs:
        if payload.count(anchor) != 1 or anchor[relative:relative + len(field)] != field:
            raise ValueError(f"Unexpected generated cylinder record for {role}")
        at = payload.index(anchor) + relative
        if at < last_end:
            raise ValueError(f"Unexpected generated cylinder record order at {role}")
        omissions.append(Omission(role, at, field))
        last_end = at + len(field)
    return tuple(omissions)


def retarget_resolved_features(payload, writer, binding):
    """Remove the eight measured schema fields from a qualified generated stream."""
    width = len(binding.owner_title.encode("utf-16-le")) // 2
    if (binding.owner_path != f"{binding.owner_title}.SLDPRT" or binding.configuration != "Default"
            or payload[:6] != pack("<IH", 110, 19) or len(payload) != 12524 + 4 * (width - 7)):
        raise ValueError("Expected the generated one-sketch, one-Pad history and relative owner")
    omissions = _layout_omissions(payload, writer, binding)
    result = bytearray(payload)
    for item in reversed(omissions):
        del result[item.offset:item.offset + len(item.field)]
    return bytes(result)


def encode_history(encoder_path, leaf, radius_mm, depth_mm, *, target_release=16000, match_display_depth=True):
    """Generate RF only for a centered circle and forward blind Pad, without native CAD inputs."""
    part = PureWindowsPath(leaf)
    if (leaf != part.name or part.suffix.casefold() != ".sldprt" or not part.stem
            or len(part.name.encode("utf-16-le")) >= 510 or any(ord(char) < 32 for char in leaf)):
        raise ValueError("Expected one compact relative SLDPRT filename")
    if not all(isfinite(value) and value > 0 for value in (radius_mm, depth_mm)):
        raise ValueError("Expected finite positive cylinder dimensions in millimetres")
    if target_release not in (16000, 17000):
        raise ValueError("The scratch history encoder supports only 16000 and 17000")
    writer = _writer(Path(encoder_path).resolve())
    binding = writer["RF"]["Binding"](part.stem + ".SLDPRT", part.stem)
    options = writer["Display"](radius_mm, depth_mm)
    history = writer["encode_history"](binding, options, chooser_matches_geometry=True,
                                       match_display_depth=match_display_depth)
    if target_release == 17000:
        return history
    return retarget_resolved_features(history, writer, binding)
