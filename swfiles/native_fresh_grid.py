# SPDX-License-Identifier: LGPL-2.1-or-later
"""Author the measured SOLIDWORKS 2024 grid timeline from native FreeCAD features."""

from collections import Counter
from dataclasses import replace
from functools import lru_cache
from hashlib import sha256
from pathlib import Path, PureWindowsPath
import re
from runpy import run_path
from struct import pack_into, unpack_from
from xml.sax.saxutils import escape

from . import native_linear_grid_save as grid
from .native_complex_assembly_records import replace_unique, wide
from .native_linear_grid_plate import BOSS_HEIGHT
from .native_supporting_formats.iso_pipe_profile import require


_TRIAL = Path(__file__).with_name("native_trial")
_STARTER = _TRIAL / "grid" / "part-starter.bin"
_STARTER_HASH = "b1ead35c90fc2e4e8fed09fe777cf8896eb5d4c57ad2f59c7c72d867ce65effe"
_TITLE = "FreeWorksGridSeed"
_FORMAT = 17000
_ROLES = (
    ("SK_Plate", "Sketcher::SketchObject"), ("Boss-Plate", "PartDesign::Pad"),
    ("SK_Hole", "Sketcher::SketchObject"), ("Cut-Hole", "PartDesign::Pocket"),
    ("LPattern-Holes", "PartDesign::LinearPattern"), ("Plane-Mid", "PartDesign::Plane"),
    ("SK_Boss", "Sketcher::SketchObject"), ("Boss-Pin", "PartDesign::Pad"),
    ("Mirror-Pin", "PartDesign::Mirrored"),
)
_TYPES = tuple(kind for _, kind in _ROLES)
_DATUMS = {"App::Origin", "App::Plane", "App::Line", "App::Point"}


def grid_body(body, *, allow_skips=False):
    if body is None or body.TypeId != "PartDesign::Body":
        return False
    kinds = tuple(obj.TypeId for obj in body.Group)
    if kinds == _TYPES:
        return True
    if not allow_skips or kinds != (*_TYPES[:4], "PartDesign::FeaturePython", *_TYPES[5:]):
        return False
    from .native_grid_pattern import SkippedGridPattern

    return isinstance(body.Group[4].Proxy, SkippedGridPattern)


def candidate(doc, release):
    if release != _FORMAT or doc.Meta.get("FreeWorksSourceKind") or not _STARTER.is_file():
        return False
    bodies = [obj for obj in doc.Objects if obj.TypeId == "PartDesign::Body"]
    return len(bodies) == 1 and grid_body(bodies[0], allow_skips=True)


def _check_outline(outline):
    kinds = Counter(constraint.Type for constraint in outline.Constraints)
    require(outline.Placement.isIdentity() and outline.MapMode == "Deactivated" and not outline.AttachmentSupport
            and outline.FullyConstrained
            and kinds == {"Coincident": 5, "Horizontal": 2, "Vertical": 2, "DistanceX": 1, "DistanceY": 1}
            and outline.GeometryCount == 4 and not outline.ExternalGeometry,
            "Use an origin rectangle with driving horizontal and vertical dimensions")
    require(not any(outline.getConstruction(i) for i in range(4)), "The four rectangle edges must be active")
    axes = []
    for kind, label in (("DistanceX", "D1"), ("DistanceY", "D2")):
        index, = (i for i, constraint in enumerate(outline.Constraints) if constraint.Type == kind)
        require(outline.getDriving(index) and outline.getActive(index)
                and outline.Constraints[index].Name in ("", label), f"Keep the original driving dimension {label}")
        axes.append(index)
    return tuple(axes)


def _check_circle(profile, x, y, radius):
    import Part
    from FreeCAD import Vector

    require(profile.GeometryCount == 1 and not profile.Constraints and not profile.ExternalGeometry
            and profile.MapMode == "FlatFace" and not profile.getConstruction(0),
            "Use one unconstrained circle on each original cap")
    curve = profile.Geometry[0]
    require(isinstance(curve, Part.Circle) and (curve.Center - Vector(x, y, 0)).Length < 1e-7
            and abs(curve.Radius - radius) < 1e-7 and abs(curve.Axis.z - 1) < 1e-10,
            "The seed circle must match the measured center and radius")


def _check_pattern_edge(selection, pad, end):
    from FreeCAD import Vector
    from Part import Line

    support, subnames = selection
    require(support == pad and len(subnames) == 1, "Select each pattern direction from the original Pad")
    edge = pad.Shape.getElement(subnames[0])
    require(isinstance(edge.Curve, Line) and len(edge.Vertexes) == 2, "Expected a straight stock edge")
    start, finish = (vertex.Point for vertex in edge.Vertexes)
    require(any(a.Length < 1e-7 and (b - Vector(*end)).Length < 1e-7 for a, b in
                ((start, finish), (finish, start))), "Use the two bottom stock edges at the origin")
    return edge.Curve.Direction


def _model(doc):
    from .native_export import _one_body

    body = _one_body(doc)
    require(all(obj in body.Group or obj == body or obj.TypeId in _DATUMS for obj in doc.Objects),
            "The native grid part requires one Body and its original timeline")
    return body, measure_body(body, allow_skips=True)


def measure_body(body, *, allow_skips=False):
    doc = body.Document
    features = tuple(body.Group)
    require(grid_body(body, allow_skips=allow_skips) and body.Placement.isIdentity(),
            "The native grid requires one untransformed Body with its original feature sequence")
    outline, pad, hole, cut, pattern, plane, boss_sketch, boss, mirror = features
    roles = {label: obj for (label, _), obj in zip(_ROLES, features, strict=True)}
    for label, obj in roles.items():
        if obj == pattern and obj.TypeId == "PartDesign::FeaturePython":
            continue
        default = re.fullmatch(re.escape(obj.TypeId.partition("::")[2]) + r"\d*", obj.Label)
        require(obj.Label in (label, obj.Name) or default,
                "The fresh native grid supports standard FreeCAD names and its canonical feature names")
    expected_expression = [(".Placement.Base.x", "D1")] if "D1" in plane.PropertiesList else []
    require(all(not obj.ExpressionEngine for obj in (*features[:5], *features[6:], body))
            and plane.ExpressionEngine == expected_expression,
            "Use direct sketch and feature dimensions and an independent offset plane")
    axes = _check_outline(outline)
    _check_circle(hole, 15., 15., 4.)
    _check_circle(boss_sketch, 20., 65., 6.)
    for feature, profile, kind in ((pad, outline, "Length"), (cut, hole, "ThroughAll"),
                                   (boss, boss_sketch, "Length")):
        require(feature.Profile == (profile, []) and feature.Type == kind and feature.SideType == "One side"
                and not feature.Reversed and feature.Refine and not feature.UseCustomVector,
                "The plate and pin must be forward blind Pads and the hole a through-all Pocket")
    require(pad.BaseFeature is None and cut.BaseFeature == pad and pattern.BaseFeature == cut and pattern.Originals == [cut]
            and boss.BaseFeature == pattern and abs(boss.Length.Value - 1000 * BOSS_HEIGHT) < 1e-7
            and mirror.BaseFeature == boss and mirror.Originals == [boss] and mirror.MirrorPlane == (plane, [""])
            and body.Tip == mirror and pattern.Refine and mirror.Refine and plane.MapMode == "Deactivated"
            and not plane.AttachmentSupport,
            "Keep the cut seed, offset mirror, and the measured pin feature")
    offset = None if expected_expression else plane.Placement.Base.x
    _, values = grid.live_model(doc, reindexed_cap=True, restored=True, editable_stock=True, feature_roles=roles,
                                outline_axes=axes, offset_mm=offset)
    first = _check_pattern_edge(pattern.Direction, pad, (values.width * 1000, 0, 0))
    _check_pattern_edge(pattern.Direction2, pad, (0, values.height * 1000, 0))
    require((first.x > 0) != pattern.Reversed, "The first pattern direction must point along positive X")
    return values


@lru_cache(maxsize=1)
def _starter():
    payload = _STARTER.read_bytes()
    require(sha256(payload).hexdigest() == _STARTER_HASH, "The packaged native grid starter failed its integrity check")
    return payload


@lru_cache(maxsize=1)
def _builder():
    return run_path(str(_TRIAL / "cylinder_core/source-less-native-structure/native-container.py"))["build"]


def _retitle(streams, title, leaf, *, prior_title=_TITLE, prior_path=None):
    prior_path = prior_title + ".SLDPRT" if prior_path is None else prior_path
    before, after = wide(prior_title), wide(title)
    old_leaf, new_leaf = wide(prior_path), wide(leaf)
    for name in ("Contents/CMgr", "Header2", grid.HISTORY):
        renamed = replace_unique(streams[name], old_leaf, new_leaf, name)
        streams[name] = replace_unique(renamed, before, after, name)
    manager = "Contents/CMgr"
    generated = wide(prior_title + "@User Generated")
    if generated in streams[manager]:
        streams[manager] = replace_unique(streams[manager], generated, wide(title + "@User Generated"), manager)
    streams["Contents/Config-0-ModelHeader"] = streams["Header2"]

    name = "Contents/Config-0"
    config = streams[name]
    end = 18 + unpack_from("<I", config, 14)[0]
    require(config.index(before) < end and unpack_from("<I", config, end)[0] == len(config) - end - 4,
            "Unexpected native part configuration title framing")
    renamed = bytearray(replace_unique(config, before, after, name))
    pack_into("<I", renamed, 14, end - 18 + len(after) - len(before))
    streams[name] = bytes(renamed)

    title_xml, leaf_xml, prior_title_xml, prior_path_xml = (
        escape(value, {'"': "&quot;"}).encode("utf-8") for value in (title, leaf, prior_title, prior_path))
    features = "swXmlContents/Features"
    for slot in (b"swPath", b"swName"):
        streams[features] = replace_unique(streams[features], slot + b'="' + prior_path_xml + b'"',
                                          slot + b'="' + leaf_xml + b'"', features)
    for name, slot in ((features, b"swReference"), (grid.KEYWORDS, b"Name")):
        streams[name] = replace_unique(streams[name], slot + b'="' + prior_title_xml + b'"',
                                       slot + b'="' + title_xml + b'"', name)


def build_part(leaf, values):
    filename = PureWindowsPath(leaf)
    require(filename.name == leaf and filename.stem and filename.suffix.upper() == ".SLDPRT"
            and not any(ord(char) < 32 or char in '\\/:*?"<>|' for char in leaf),
            "Choose a valid native part filename")
    parse = grid.tools()[0]["parse_archive"]
    source = _starter()
    if values.skipped:
        # The skip-count edit uses a history in the target layout. Generate
        # that layout in memory from the same packaged starter.
        source = grid.rewrite(source, replace(values, skipped=()))
    rewritten = parse(grid.rewrite(source, values))
    streams = {name: entry.expanded for name, entry in rewritten.streams.items()}
    _retitle(streams, filename.stem, leaf)
    result = _builder()(streams)
    checked = {name: entry.expanded for name, entry in parse(result).streams.items()}
    require(checked == streams and grid.read_drivers(checked[grid.HISTORY])[1].matches(values),
            "The fresh grid failed native archive readback")
    return result


def write(doc, staged, target):
    body, values = _model(doc)
    with staged.open("xb") as output:
        output.write(build_part(target.name, values))
    grid.verify_member(body, staged, values)
