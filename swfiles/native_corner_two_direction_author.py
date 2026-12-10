# SPDX-License-Identifier: LGPL-2.1-or-later
"""First SOLIDWORKS 2024 save of a two-direction corner Pocket pattern."""

from functools import lru_cache
from hashlib import sha256
import json
from struct import unpack_from
from xml.etree.ElementTree import fromstring, tostring
import zlib

from . import native_corner_mirror_labels as names
from . import native_corner_pocket_author as corner
from .native_body_position import require
from .native_corner_pattern_append import _axis_index
from .native_corner_pattern_pitch_geometry import pitch_m
from .native_corner_pocket_append import record_changes
from .native_corner_two_direction_save import KIND, apply_pitches
from .native_corner_two_direction_labels import author_labels, default_labels
from .native_grid_labels import MODEL_HEADER
from .native_loft_author import TRIAL, _check_leaf, _encoders, _envelope
from .native_pattern_mirror import is_pattern_mirror
from .native_pattern_mirror_author import _pattern_streams
from .native_pattern_mirror_save import _default_tree_rows
from .sldtree import read_tree


_GRID_PROPS = {
    "Originals",
    "Direction",
    "Direction2",
    "Reversed",
    "Reversed2",
    "Offset",
    "Offset2",
    "Occurrences",
    "Occurrences2",
    "SkippedInstances",
    "SeedOnlyInDirection2",
    "Refine",
}


def _is_omission(feature):
    if feature.TypeId != "PartDesign::FeaturePython":
        return False
    from .native_grid_pattern import SkippedGridPattern

    return isinstance(getattr(feature, "Proxy", None), SkippedGridPattern)


def candidate(doc):
    if doc.Meta.get("FreeWorksSourceKind"):
        return False
    bodies = [o for o in doc.RootObjects if o.TypeId == "PartDesign::Body"]
    if len(bodies) != 1:
        return False
    group = bodies[0].Group
    if len(group) not in (5, 6) or tuple(o.TypeId for o in group[:4]) != corner.STACK:
        return False
    pattern = group[4]
    if (
        not (pattern.TypeId == "PartDesign::LinearPattern" or _is_omission(pattern))
        or getattr(pattern, "Occurrences2", 0) < 2
    ):
        return False
    # More general grid writers can handle other starting features and profiles.
    try:
        profiles = [corner._profile(sk) for sk in (group[0], group[2])]
        return all(
            corner._close(dimension.value_mm, length)
            for profile, length in zip(profiles, (40.0, 10.0))
            for dimension in (profile.width, profile.height)
        )
    except (ValueError, RuntimeError, AttributeError):
        return False


def _second_edge(pad):
    matches = []
    for i, edge in enumerate(pad.Shape.Edges, 1):
        points = [v.Point for v in edge.Vertexes]
        if (
            len(points) == 2
            and all(abs(v.x - 40.0) < 1e-7 and abs(v.z + 15.0) < 1e-7 for v in points)
            and abs(min(v.y for v in points)) < 1e-7
            and abs(max(v.y for v in points) - 40.0) < 1e-7
            and abs(edge.Length - 40.0) < 1e-7
        ):
            matches.append((f"Edge{i}", edge.Curve.Direction.y < 0.0))
    require(len(matches) == 1, "Select the 40 mm lower right edge of the original Pad for direction 2")
    return matches[0]


def _check_sketch_presentation(sketch):
    for index, constraint in enumerate(sketch.Constraints):
        require(not sketch.getVirtualSpace(index),
                f"The native two-direction part cannot store the virtual-space constraint in {sketch.Label}")
        if constraint.Type in ("DistanceX", "DistanceY"):
            require(sketch.getLabelPosition(index) == 0 and sketch.getLabelDistance(index) == 10,
                    f"The native two-direction part cannot store the moved dimension label in {sketch.Label}")
        else:
            require(not constraint.Name,
                    f"The native two-direction part cannot store the geometric relation name {constraint.Name}")


def _definition(doc, body):
    import Materials
    from swstyle.material import DEFAULT_UUID

    group = list(body.Group)
    stock, pad, outline, pocket, pattern = group[:5]
    mirror = group[5] if len(group) == 6 else None
    default_material = Materials.MaterialManager().getMaterial(DEFAULT_UUID)
    for obj in (body, *group):
        material = obj.ShapeMaterial
        require(
            material.UUID == DEFAULT_UUID and material.PhysicalProperties == default_material.PhysicalProperties,
            f"The native two-direction pattern cannot store the assigned material on {obj.Label}",
        )
        require(not obj.Label2, f"The native two-direction pattern cannot store the description on {obj.Label}")
    ignore = set(_default_tree_rows(doc, body))
    require(
        [o for o in doc.RootObjects if o.Name not in ignore] == [body]
        and body.Tip == group[-1]
        and body.Placement.isIdentity()
        and pad.BaseFeature is None
        and pocket.BaseFeature == pad
        and pattern.BaseFeature == pocket
        and list(pattern.Originals) == [pocket],
        "Use one Body with the two original sketches, Pad, Pocket and two-direction pattern",
    )
    custom = _is_omission(pattern)
    extras = {pattern.Name: _GRID_PROPS} if custom else {}
    if mirror:
        require(
            is_pattern_mirror(mirror)
            and mirror.BaseFeature == pattern
            and not mirror.GeometryPattern
            and not mirror.ExpressionEngine
            and not mirror.Suppressed
            and mirror.Placement.isIdentity(),
            "Use the feature Mirror of the original two-direction pattern",
        )
        plane, subs = mirror.MirrorPlane
        require(
            plane in body.Origin.OriginFeatures
            and getattr(plane, "Role", "") == "XY_Plane"
            and plane.Placement.isIdentity()
            and not any(subs),
            "Select the Body's own XY plane for the Mirror",
        )
        extras[mirror.Name] = {"Originals", "GeometryPattern", "MirrorPlane"}
    for feature, sketch in ((pad, stock), (pocket, outline)):
        corner._check_feature(feature, sketch, permitted_properties=extras)
        require(
            feature.SideType == "Two sides" and not feature.Suppressed,
            "Keep the two-sided stock Pad and seed Pocket",
        )
    profiles = [corner._profile(sk) for sk in (stock, outline)]
    for sketch in (stock, outline):
        _check_sketch_presentation(sketch)
    names._names([o.Label for o in group] + ["Front Plane", "Right Plane", "Top Plane"])
    values = (
        profiles[0].width.value_mm,
        profiles[0].height.value_mm,
        profiles[1].width.value_mm,
        profiles[1].height.value_mm,
        pad.Length.Value,
        pad.Length2.Value,
        pocket.Length.Value,
        pocket.Length2.Value,
    )
    require(
        all(corner._close(a, b) for a, b in zip(values, (40.0, 40.0, 10.0, 10.0, 15.0, 15.0, 5.0, 12.0))),
        "Use 40 × 40 mm stock, a 10 × 10 mm Pocket and two-sided lengths of 15/15 and 5/12 mm",
    )
    n = pattern.Occurrences
    require(
        n in (2, 3)
        and pattern.Occurrences2 == 2
        and pattern.Refine
        and not pattern.ExpressionEngine
        and not pattern.Suppressed
        and pattern.Placement.isIdentity(),
        "Use an equally spaced two-row Pocket pattern",
    )
    x, y = pattern.Offset.Value, pattern.Offset2.Value
    pitch_m(n, x)
    pitch_m(2, y)
    require(min(x, y) >= 10.0005, "Leave 0.0005 mm between the Pocket instances")
    for suffix, (edge, reverse) in (("", _axis_index(pad)), ("2", _second_edge(pad))):
        owner, sub = getattr(pattern, "Direction" + suffix)
        require(
            owner == pad and list(sub) == [edge] and getattr(pattern, "Reversed" + suffix) == reverse,
            "Use the upper rear and lower right edges of the original Pad along positive X and Y",
        )
    seed_only = False
    skips = ()
    if custom:
        require(
            "SeedOnlyInDirection2" in pattern.PropertiesList,
            "The omitted grid has no second-direction seed setting",
        )
        seed_only = pattern.SeedOnlyInDirection2
        skips = tuple(pattern.SkippedInstances)
        require(
            n == 3 and ((seed_only and not skips) or (not seed_only and skips in ((2,), (4,)))),
            "This part supports seed-only direction 2 or one qualified first-row skip",
        )
    else:
        require(
            pattern.TransformMode == "Features"
            and pattern.Mode == pattern.Mode2 == "Spacing"
            and pattern.FuzzyTolerance in (-1, 0)
            and all(list(getattr(pattern, "SpacingPattern" + s)) == [0.0] for s in ("", "2"))
            and list(pattern.Spacings) == [-1.0] * (n - 1)
            and list(pattern.Spacings2) == [-1.0]
            and abs(pattern.Length.Value - (n - 1) * x) < 1e-8
            and abs(pattern.Length2.Value - y) < 1e-8,
            "Use equal first and second spacing with the default pattern feature options",
        )
    label = "Notch array" if n == 2 else "Repeating notches"
    labels = default_labels(n, bool(mirror))
    for owner, feature in zip((26, 34, 35, 44, 51, 52), group):
        labels[owner] = feature.Label
    for profile, width, height in zip(profiles, (27, 36), (28, 37)):
        labels[width] = profile.width.name or "D1"
        labels[height] = profile.height.name or "D2"
        names._names([labels[width], labels[height]])
    if mirror:
        require(
            skips != (2,) and list(mirror.Originals) == ([pattern] if n == 2 or seed_only else [pattern, pocket]),
            "The native control does not have this Mirror seed combination",
        )
    family = "SeedOnly" if seed_only else (f"Skip{skips[0]}" if skips else "Full")
    key = f"{family}-{n}x2" + ("-mirror" if mirror else "")
    return (
        key,
        dict(name=label, D1TotalInstances=n, seed_only=seed_only, skipped_cells=[(i // 2, i % 2) for i in skips],
             labels=labels),
        x,
        y,
    )


@lru_cache(maxsize=1)
def _records():
    data = (TRIAL / "two-direction-first-save-2024.bin").read_bytes()
    require(
        sha256(data).hexdigest() == "d604f6e5592fcf80831edb20ef8b9de22c0713fac00a55996f23d23da7509862",
        "The bundled two-direction pattern records changed",
    )
    return json.loads(zlib.decompress(data))


def build(leaf, key, definition, x, y, mirrored):
    _check_leaf(leaf)
    n = definition["D1TotalInstances"]
    base = names.model_leaf(_pattern_streams(n), names.SELF)
    base[MODEL_HEADER], _ = names.authors(base[MODEL_HEADER])
    base["Header2"] = base[MODEL_HEADER]
    data = names.model_leaf(record_changes(base, _records()[key]), leaf)
    old_x, old_y = (17.375, 15.25) if n == 2 else (12.125, 14.5)
    apply_pitches(data, definition, old_x, x, old_y, y, mirrored)
    if "labels" in definition:
        data = author_labels(data, definition["labels"], n, mirrored)
    codec = _encoders()
    creation, revision = unpack_from("<II", data["ModelStamps"])
    index = fromstring(codec["index"]["generate_index"](leaf, revision=revision))
    index.find("./{*}swHeader/{*}swFile").set("swCreationTime", str(creation))
    data["swXmlContents/Features"] = tostring(index, encoding="utf-8", xml_declaration=True)
    data.update(_envelope(codec))
    return codec["build"](dict(sorted(data.items())))


def write(doc, body, target, same_solid):
    import FreeCAD as App

    require(body.Label in (body.Name, App.Qt.translate("QObject", "Body"), target.stem),
            f"To keep the Body name {body.Label}, use it as the SOLIDWORKS filename")
    key, definition, x, y = _definition(doc, body)
    n = definition["D1TotalInstances"]
    mirrored = len(body.Group) == 6
    with target.open("xb") as output:
        output.write(build(target.name, key, definition, x, y, mirrored))
    tree = read_tree(str(target))
    features = [f for f in tree["features"] if f.get("kind") != "plane"]
    require(len(features) == len(body.Group), "The native two-direction history changed length")
    labels = definition["labels"]
    for sketch, owner, dx, dy in ((features[0], 26, 27, 28), (features[2], 35, 36, 37)):
        dimensions = [d for d in sketch.get("sketch", {}).get("dimensions", ()) if d.get("driving")]
        expected = {("x", labels[dx] + "@" + labels[owner]), ("y", labels[dy] + "@" + labels[owner])}
        require(len(dimensions) == 2 and {(d.get("axis"), d.get("name")) for d in dimensions} == expected,
                "The native sketch driving dimensions changed names or axes")
    array = features[4]
    require(
        not tree["errors"]
        and [f["name"] for f in features] == [o.Label for o in body.Group]
        and array.get("kind") == KIND
        and array.get("D1TotalInstances") == n
        and array.get("D2TotalInstances") == 2
        and array.get("source_ids") == [44]
        and array.get("axis_owner_ids") == [34, 34]
        and abs(array["D1Spacing"] - x) < 1e-8
        and abs(array["D2Spacing"] - y) < 1e-8
        and bool(array.get("seed_only")) == definition["seed_only"]
        and list(map(tuple, array.get("skipped_cells") or ())) == definition["skipped_cells"]
        and (
            not mirrored
            or features[-1].get("source_ids") == [51, 44][: len(body.Tip.Originals)]
            and features[-1].get("plane") == "Front Plane"
        )
        and same_solid(body, target),
        "The native feature tree or geometry differs from the authored two-direction pattern",
    )
