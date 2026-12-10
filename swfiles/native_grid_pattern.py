# SPDX-License-Identifier: LGPL-2.1-or-later
"""Editable two-direction pocket pattern with omitted SOLIDWORKS instances."""

from hashlib import sha256
import json
from pathlib import Path

import Part


def skipped_cells(instances, counts):
    columns, rows = counts
    if columns < 1 or rows < 1 or columns * rows > 10000:
        raise ValueError("The pattern instance counts are outside the supported range")
    if len(set(instances)) != len(instances) or any(not 0 < index < columns * rows for index in instances):
        raise ValueError("Skipped instances must be unique, in range, and exclude the seed (0)")
    return tuple(sorted(divmod(index, rows) for index in instances))


def can_enable_skips(pattern):
    from . import native_fresh_grid as fresh
    from .native_linear_grid_save import MARKER, PATTERN_NAME, SKIP_RESIZE_COUNTS

    if (getattr(pattern, "TypeId", "") != "PartDesign::LinearPattern"
            or (pattern.Occurrences, pattern.Occurrences2) not in SKIP_RESIZE_COUNTS):
        return False
    doc = pattern.Document
    if MARKER in doc.Meta:
        stamp = json.loads(doc.Meta[MARKER])
        if stamp.get("objects"):
            return pattern.Name in (stamp["objects"][PATTERN_NAME], stamp.get("stock_pattern"))
        labels = stamp.get("labels", {})
        return pattern.Label == labels.get(PATTERN_NAME, PATTERN_NAME)
    body = pattern.getParentGeoFeatureGroup()
    return (body is not None and body.TypeId == "PartDesign::Body"
            and fresh.candidate(doc, fresh._FORMAT) and body.Group[4] == pattern)


def _read_pinned_grid(doc, stamp):
    from .native_linear_grid_save import (
        HISTORY, SKIP_RESIZE_COUNTS, live_model, read_drivers, rebind_skip_ordinals, require, tools, tracked_objects,
    )

    data = Path(doc.Meta["FreeWorksSource"]).read_bytes()
    require(sha256(data).hexdigest() == stamp["sha256"], "The native grid source changed after Open")
    objects = tracked_objects(doc, stamp)
    stock_model, active = live_model(doc, reindexed_cap=True, restored=True, editable_stock=True,
                                     stable_object_order=stamp.get("stable_object_order", False),
                                     stable_origin_labels=stamp.get("model_version") == 5,
                                     feature_labels=stamp.get("labels"), feature_roles=objects,
                                     editable_labels=objects is not None)
    require(stock_model in (stamp["model"], stamp.get("stock_model")),
            "Keep the measured grid and its original feature definitions")
    archive, _ = tools()
    history = archive["parse_archive"](data).streams[HISTORY].expanded
    (_, _, _, start), original = read_drivers(history)
    require(not original.skipped and original.counts in SKIP_RESIZE_COUNTS,
            "The native source must have a measured unskipped grid")
    rebind_skip_ordinals(history, start, 0, 1)
    if not stamp.get("stable_object_order"):
        stock_model, _ = live_model(doc, reindexed_cap=True, restored=True, editable_stock=True,
                                    stable_object_order=True, stable_origin_labels=True, feature_labels=stamp.get("labels"),
                                    feature_roles=objects, editable_labels=objects is not None)
    return stock_model, active


def enable_skips(pattern):
    """Replace a qualified stock pattern while keeping its original downstream links."""
    from . import native_fresh_grid as fresh
    from .body_transform import matches_solid
    from .native_linear_grid_save import MARKER, PATTERN_NAME, SKIP_RESIZE_COUNTS, live_model, require, tracked_objects

    require(can_enable_skips(pattern), "Select the measured SOLIDWORKS 2024 grid pattern")
    doc = pattern.Document
    bodies = [obj for obj in doc.RootObjects if obj.TypeId == "PartDesign::Body" and pattern in obj.Group]
    require(len(bodies) == 1, "The native grid must belong to one local Body")
    body, = bodies
    stamp = json.loads(doc.Meta[MARKER]) if MARKER in doc.Meta else None
    objects = tracked_objects(doc, stamp) if stamp is not None else None
    if stamp is None:
        active = fresh.measure_body(body)
    else:
        stock_model, active = _read_pinned_grid(doc, stamp)
    require(active.counts in SKIP_RESIZE_COUNTS and not active.skipped,
            "Keep the measured grid and its original feature definitions")

    group = list(body.Group)
    after = group[group.index(pattern) + 1:]
    require(len(after) == 4 and body.Tip == after[-1],
            "Restore the original grid feature order before enabling skips")
    if stamp is not None:
        labels = stamp.get("labels", {})
        roles = ("Plane-Mid", "SK_Boss", "Boss-Pin", "Mirror-Pin")
        correct = (after == [objects[role] for role in roles] if objects is not None
                   else [obj.Label for obj in after] == [labels.get(label, label) for label in roles])
        require(correct,
                "Restore the original grid feature order before enabling skips")
    _, sketch, boss, mirror = after
    require(set(pattern.InList) == {body, sketch, boss}
            and all(item.Document == doc for item in body.InList)
            and boss.BaseFeature == pattern and mirror.Originals == [boss],
            "The selected pattern has additional consumers or changed dependencies")
    cap = pattern.Shape.getElement(sketch.AttachmentSupport[0][1][0])
    height = cap.BoundBox.ZMax
    old_shape = body.Shape.copy()
    label = pattern.Label
    stock_pattern = pattern.Name
    visible = getattr(pattern.ViewObject, "Visibility", False)
    mirror_visible = getattr(mirror.ViewObject, "Visibility", True)
    undo_mode = doc.UndoMode
    if not undo_mode:
        doc.UndoMode = 1
    try:
        doc.openTransaction("Enable Skipped Instances")
        node = body.newObject("PartDesign::FeaturePython", "SkippedGrid")
        # Body.newObject appends after the current tip. The replacement sits
        # at the original pattern's position, before its downstream mirror.
        node.BaseFeature = pattern.BaseFeature
        SkippedGridPattern(node)
        for key in ("Originals", "Direction", "Direction2", "Reversed", "Reversed2",
                    "Offset", "Offset2", "Occurrences", "Occurrences2", "Refine"):
            setattr(node, key, getattr(pattern, key))
        doc.recompute()
        faces = [f"Face{index}" for index, face in enumerate(node.Shape.Faces, 1)
                 if isinstance(face.Surface, Part.Plane)
                 and abs(face.BoundBox.ZMin - height) < 1e-7 and abs(face.BoundBox.ZMax - height) < 1e-7
                 and face.normalAt(0., 0.).z > .999999]
        require(len(faces) == 1, "The replacement pattern has no unique attachment face")
        sketch.AttachmentSupport = (node, faces)
        body.Group = [node if member == pattern else member for member in group]
        boss.BaseFeature = node
        body.Tip = mirror
        doc.recompute()
        require(not pattern.InList and matches_solid(body.Shape, old_shape),
                "The replacement grid changed the original shape or left a dangling reference")
        doc.removeObject(pattern.Name)
        node.Label = label
        if node.ViewObject is not None:
            node.ViewObject.Visibility = visible
            mirror.ViewObject.Visibility = mirror_visible
        doc.recompute()
        if stamp is None:
            converted = fresh.measure_body(body, allow_skips=True)
        else:
            if objects is not None:
                objects[PATTERN_NAME] = node
            model, converted = live_model(doc, reindexed_cap=True, restored=True, editable_stock=True,
                                          stable_object_order=True, stable_origin_labels=True,
                                          feature_labels=stamp.get("labels"), feature_roles=objects,
                                          editable_labels=objects is not None)
        require(active.matches(converted) and matches_solid(body.Shape, old_shape),
                "The enabled pattern differs from the original grid")
        doc.commitTransaction()
    except Exception:
        doc.abortTransaction()
        doc.recompute()
        raise
    finally:
        if not undo_mode:
            doc.UndoMode = undo_mode
    # Document metadata survives FreeCAD undo. Retain both authenticated
    # fingerprints so Save As also works before undo is redone.
    if stamp is not None:
        if objects is not None:
            stamp["objects"] = {role: feature.Name for role, feature in objects.items()}
            stamp["stock_pattern"] = stock_pattern
        doc.Meta = {**doc.Meta, MARKER: json.dumps(
            {**stamp, "model": model, "stock_model": stock_model, "model_version": 5,
             "stable_object_order": True}, sort_keys=True)}
    return node


class SkippedGridPattern:
    """Translate the original subtractive tool for the retained grid cells."""

    def __init__(self, obj, *, seed_only=None):
        obj.addProperty("App::PropertyLinkList", "Originals", "Pattern", "Original pocket")
        for suffix in ("", "2"):
            obj.addProperty("App::PropertyLinkSub", "Direction" + suffix, "Pattern", "Original plate edge")
            obj.addProperty("App::PropertyBool", "Reversed" + suffix, "Pattern", "Reverse direction")
            obj.addProperty("App::PropertyLength", "Offset" + suffix, "Pattern", "Distance between instances")
            obj.addProperty("App::PropertyInteger", "Occurrences" + suffix, "Pattern", "Count including the seed")
        obj.addProperty("App::PropertyIntegerList", "SkippedInstances", "Pattern",
                        "Zero-based grid cell indices. Direction 2 varies fastest. The seed (0) is retained.")
        if seed_only is not None:
            obj.addProperty("App::PropertyBool", "SeedOnlyInDirection2", "Pattern",
                            "Repeat only the original Pocket along the second direction")
            obj.SeedOnlyInDirection2 = seed_only
        obj.addProperty("App::PropertyBool", "Refine", "Pattern", "Merge coplanar result faces")
        obj.Proxy = self

    def execute(self, obj):
        seed, = obj.Originals
        columns, rows = obj.Occurrences, obj.Occurrences2
        skipped = {(0, 0), *skipped_cells(obj.SkippedInstances, (columns, rows))}
        vectors = []
        for direction, reverse, distance in ((obj.Direction, obj.Reversed, obj.Offset),
                                             (obj.Direction2, obj.Reversed2, obj.Offset2)):
            support, names = direction
            name, = names
            curve = support.Shape.getElement(name).Curve
            if not isinstance(curve, Part.Line) or distance.Value <= 0.:
                raise ValueError("The pattern needs a straight plate edge and positive spacing")
            vectors.append(curve.Direction * (distance.Value * (-1. if reverse else 1.)))
        if vectors[0].cross(vectors[1]).Length < 1e-8:
            raise ValueError("The two grid directions must be independent")
        cutter = seed.AddSubShape
        if cutter.isNull() or len(cutter.Solids) != 1:
            raise ValueError("The seed pocket has no usable subtractive tool")
        tools = []
        seed_only = getattr(obj, "SeedOnlyInDirection2", False)
        for column in range(columns):
            for row in range(rows):
                if (column, row) in skipped or (seed_only and column > 0 and row > 0):
                    continue
                tool = cutter.copy()
                tool.translate(vectors[0] * column + vectors[1] * row)
                tools.append(tool)
        result = seed.Shape.cut(tools) if tools else seed.Shape
        if obj.Refine:
            result = result.removeSplitter()
        if result.isNull() or len(result.Solids) != 1 or not result.isValid():
            raise ValueError("The edited grid did not form one valid solid")
        obj.Shape = result

    def dumps(self):
        return None

    def loads(self, state):
        pass
