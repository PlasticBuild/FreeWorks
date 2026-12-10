# SPDX-License-Identifier: LGPL-2.1-or-later
"""Change either spacing of an edge-directed, two-sided Pocket array."""
from hashlib import sha256
from pathlib import Path
from struct import pack

from .native_archive_cache import omit_display
from .native_body_position import HISTORY, KEYWORDS, PARTITION, codecs, require
from .native_corner_pattern_pitch_records import _annotations, _BEFORE_MIRROR_D3
from .native_corner_pattern_pitch_xml import update_pitch
from .native_corner_pocket_append import _index
from .native_corner_mirror_labels import model_leaf
from .native_corner_two_direction_pitch_geometry import rewrite_partition
from .native_corner_two_direction_x_pitch_geometry import rewrite_partition as shift_x
from .native_counterbore_pmi import PMI
from .native_pattern_mirror_save import MARKER, _INSERT, _STATE, _body_touched, _default_tree_rows, _origin_axis
from .native_ujoint_bundle import _model_state
from .sldtree import read_tree
from .sldtree.archive import read_names, read_scalars


KIND = "native_corner_two_direction_pattern"
_D3_LAYOUT = {
    False: {
        "34dfb38c7236434762cf588b1dea2962f0b5d41b571ddff72bf635c284486a18",
        "9b629a04b1a696cb7385cfaeae212c25b48cb7ad9be420de4a9cc8e9f1600eb9",
    },
    True: _BEFORE_MIRROR_D3,
}
_D4_CACHES = (0, 63, 389, 413, 559, 583)
_D4_LAYOUT = {
    False: {
        "d3a79b9e5be6b0898074e172f0ea789b7c6cc820d844c6ca38b4f876b45ec6b3",
        "f4c73dfa5f9f72c041a26dbf492dee9f13244c4338d2e2630acadafd45403ae1",
    },
    True: {
        "440c34f31cf5a8e7b661a286340e7632e11a87deaa11d0d18de49527bd58ed65",
        "9851f04d8679ac6b9830a4467f029b366c41e13359a3a13a0f575a4682563876",
    },
}


def _state(doc, body, pattern, *, legacy=False, original_x=None, expected=None, original_labels=None):
    from .native_grid_restored_rows import restored_display_rows

    allowed = {o.Name: {"Shape", "AddSubShape"} for o in body.Group}
    allowed[body.Name] = {"Shape"}
    allowed[pattern.Name].update(("Offset2", "Length2"))
    if not legacy:
        allowed[pattern.Name].update(("Offset", "Length"))
    normalizers = {o.Name: _origin_axis for o in body.Origin.OriginFeatures if o.TypeId == "App::Line"}
    normalizers[body.Name] = _body_touched
    if original_labels:
        normalizers.update(original_labels)
    if legacy and original_x is not None:
        # Older FCStd stamps include X and the resulting extent. Recreate those
        # two serialized values from the verified source when checking an X edit.
        def original_spacing(root):
            if original_labels and pattern.Name in original_labels:
                original_labels[pattern.Name](root)
            for prop, mm in (("Offset", original_x), ("Length", (pattern.Occurrences-1)*original_x)):
                item = root.find(f".//Property[@name='{prop}']/Float")
                require(item is not None, "Missing native pattern length property")
                item.set("value", format(mm, ".16f"))
        normalizers[pattern.Name] = original_spacing
    def fingerprint(omitted):
        value = _model_state(doc, editable_properties=allowed, omitted_objects=omitted,
                             property_normalizers=normalizers, stable_body_link=True, stable_planar_attacher=True)
        return value if legacy else "XY1:" + value

    original = tuple(_default_tree_rows(doc, body))
    restored = tuple(restored_display_rows(doc, body))
    value = fingerprint(original + restored)
    if expected is not None and value != expected and restored:
        # Some existing stamps included these rows in their restored form.
        return fingerprint(original)
    return value


def remember(doc, body, path, definition):
    pattern, = [o for o in body.Group if o.Label == definition["name"] and _matches_pattern(o, definition)]
    doc.Meta = {**doc.Meta, MARKER: sha256(Path(path).read_bytes()).hexdigest(), _INSERT: "Y",
                _STATE: _state(doc, body, pattern)}


def _matches_pattern(pattern, definition):
    if definition.get("seed_only") or definition.get("skipped_cells"):
        from .native_grid_pattern import SkippedGridPattern

        skips = [x * definition["D2TotalInstances"] + y for x, y in definition.get("skipped_cells", ())]
        return (pattern.TypeId == "PartDesign::FeaturePython"
                and isinstance(getattr(pattern, "Proxy", None), SkippedGridPattern)
                and pattern.SeedOnlyInDirection2 == bool(definition.get("seed_only"))
                and list(pattern.SkippedInstances) == skips)
    return (pattern.TypeId == "PartDesign::LinearPattern" and pattern.Mode == pattern.Mode2 == "Spacing"
            and list(pattern.Spacings) == [-1.] * (pattern.Occurrences - 1)
            and list(pattern.Spacings2) == [-1.] * (pattern.Occurrences2 - 1))


def _history(data, name, before, after, mirrored, *, direction=2):
    if direction == 1:
        dimension, owner, caches, layouts = "D3", 46, (0, 55, 389, 413, 559, 583), _D3_LAYOUT
    else:
        require(direction == 2, "Unknown pattern direction")
        dimension, owner, caches, layouts = "D4", 48, _D4_CACHES, _D4_LAYOUT
    names = read_names(data)
    pattern, = [n for n in names if n.object_id == 51 and n.value == name]
    following = next((n.offset for n in names if n.offset > pattern.offset and n.object_id is not None), len(data))
    dims = [n for n in names if pattern.offset < n.offset < following and n.value in ("D1","D2","D3","D4","D5","D6")]
    require([d.value for d in dims] == ["D1","D3","D2","D4","D5","D6"], "Unexpected pattern dimension sequence")
    driver = next(d for d in dims if d.value == dimension)
    scalar, = [s for s in read_scalars(data, [driver], sw_version=17000) if s.object_id == owner]
    require(scalar.offset == driver.offset+32 and scalar.value == before, f"Unexpected {dimension} driving dimension")
    window = bytearray(data[scalar.offset-42:scalar.offset+604])
    updated = bytearray(data)
    for offset in caches:
        pos = scalar.offset + offset
        require(data.startswith(pack("<d", before), pos), f"The native {dimension} values disagree")
        window[42+offset:50+offset] = bytes(8)
        updated[pos:pos+8] = pack("<d", after)
    require(sha256(window).hexdigest() in layouts[mirrored], f"Unknown {dimension} dimension layout")
    return bytes(updated)


def apply_pitches(data, definition, old_x, new_x, before, after, mirrored):
    """Update the two driving records, their PMI, the active geometry and every rollback state."""
    label, count = definition["name"], definition["D1TotalInstances"]
    x_changed, y_changed = abs(old_x-new_x) > 1e-10, abs(before-after) > 1e-10
    omitted = bool(definition.get("seed_only") or definition.get("skipped_cells"))
    semantic = definition.get("grid_geometry_witness")
    original_x, original_y = semantic[1:] if semantic else (old_x/1000., before/1000.)
    if x_changed:
        data[HISTORY] = _history(data[HISTORY], label, original_x, new_x/1000., mirrored, direction=1)
        data[KEYWORDS] = update_pitch(data[KEYWORDS], label, count, old_x, new_x)
        data[PMI] = _annotations(data[PMI], label, count, original_x, new_x/1000.)
    if y_changed:
        data[HISTORY] = _history(data[HISTORY], label, original_y, after/1000., mirrored)
        data[KEYWORDS] = update_pitch(data[KEYWORDS], label, 2, before, after, direction=2)
        data[PMI] = _annotations(data[PMI], label, 2, original_y, after/1000.,
                                 count_name="D2", pitch_name="D4")
    if omitted and (x_changed or y_changed):
        from .native_corner_omission_pitch_geometry import rewrite_partition as shift_omitted
        data[PARTITION] = shift_omitted(data[PARTITION], old_x, before, new_x, after, mirrored=mirrored,
                                        seed_only=definition["seed_only"], skipped_cells=tuple(definition["skipped_cells"]))
    elif semantic and (x_changed or y_changed):
        from .native_grid_semantic_geometry import rewrite
        data[PARTITION] = rewrite(data[PARTITION], original_x, original_y, new_x, after, count, mirrored, semantic[0])
    elif x_changed or y_changed:
        # The Y-coordinate witness is defined at the measured X spacing for each count.
        reference_x = (17.375 if count == 2 else 12.125) if y_changed else old_x
        geometry = data[PARTITION]
        if old_x != reference_x:
            geometry = shift_x(geometry, old_x, reference_x, before, count=count, mirrored=mirrored)
        if y_changed:
            geometry = rewrite_partition(geometry, before, after, count=count, mirrored=mirrored)
        if new_x != reference_x:
            geometry = shift_x(geometry, reference_x, new_x, after, count=count, mirrored=mirrored)
        data[PARTITION] = geometry


def write(doc, body, source, target, raw, same_solid):
    from . import native_corner_skip_move as skips
    from .native_corner_two_direction_labels import author_labels, edit_labels, geometry_labels

    tree = read_tree(str(source))
    features = [f for f in tree["features"] if f.get("kind") != "plane"]
    require(not tree["errors"] and len(features) in (5,6) and features[4].get("kind") == KIND,
            "The original two-direction Pocket pattern is unavailable")
    definition = features[4]
    mirrored = len(features) == 6
    pattern = body.Tip.BaseFeature if mirrored else body.Tip
    move = skips.requested_move(pattern, definition, mirrored)
    requested = {**definition, "skipped_cells": [move[1]]} if move else definition
    group = [o for o in body.Group if o.TypeId != "PartDesign::Plane"]
    require(len(group) == len(features) and group[4] == pattern and _matches_pattern(pattern, requested)
            and pattern.Occurrences == definition["D1TotalInstances"] and pattern.Occurrences2 == 2,
            "Keep the original pattern count, seed-only setting, skipped instances and both direction edges")
    old_labels, labels, original_labels = edit_labels(features, group)
    if move:
        original_labels[pattern.Name] = skips.original_properties(move, original_labels.get(pattern.Name))
    old_x, new_x = definition["D1Spacing"], pattern.Offset.Value
    x_changed = abs(old_x-new_x) > 1e-10
    previous = doc.Meta[_STATE]
    require(_state(doc, body, pattern, legacy=not previous.startswith("XY1:"),
                   original_x=old_x if x_changed else None, expected=previous, original_labels=original_labels) == previous,
            "Keep the original sketches, features, directions and equal spacing")
    before, after = definition["D2Spacing"], pattern.Offset2.Value
    count = definition["D1TotalInstances"]
    omitted = bool(definition.get("seed_only") or definition.get("skipped_cells"))
    if not omitted:
        require(abs(pattern.Length2.Value-after) < 1e-8 and abs(pattern.Length.Value-(count-1)*new_x) < 1e-8,
                "A pattern extent disagrees with its spacing")
    codec = codecs()[0]
    archive = codec["parse_archive"](raw)
    streams = {k: v.expanded for k,v in archive.streams.items()}
    data = model_leaf(streams, target.name)
    if move or x_changed or abs(before-after) > 1e-10:
        data[PARTITION] = geometry_labels(data[PARTITION], old_labels, count, mirrored)
        apply_pitches(data, definition, old_x, new_x, before, after, mirrored)
        if move:
            skips.apply_move(data, definition["name"], move, new_x, after)
        data[PARTITION] = geometry_labels(data[PARTITION], old_labels, count, mirrored, restore=True)
    data = author_labels(data, labels, count, mirrored, previous=old_labels)
    index = "swXmlContents/Features"
    data[index] = _index(streams[index], target.name, streams["ModelStamps"], data["ModelStamps"])
    changed = {k: v for k,v in data.items() if v != streams[k]}
    result = codec["rewrite_archive"](archive, changed, relocate=True)
    with target.open("xb") as output:
        output.write(omit_display(codec, codec["parse_archive"](result)))
    saved = read_tree(str(target))
    actual = [f for f in saved["features"] if f.get("kind") != "plane"]
    require(not saved["errors"] and len(actual) == len(features) and actual[4].get("kind") == KIND
            and [f["name"] for f in actual] == [o.Label for o in group]
            and all(actual[4].get(k) == requested.get(k) for k in ("axis_ends", "source_ids", "axis_owner_ids",
                    "D1TotalInstances", "D2TotalInstances", "native_axis_reverse", "seed_only", "skipped_cells"))
            and abs(actual[4]["D1Spacing"]-new_x) < 1e-8 and abs(actual[4]["D2Spacing"]-after) < 1e-8
            and (not mirrored or actual[-1].get("source_ids") == features[-1]["source_ids"])
            and same_solid(body,target), "Pattern dimensions, selections, Mirror or geometry changed unexpectedly")
    require(not edit_labels(actual, group)[2], "The saved sketch dimension names differ from the edited model")
    require(source.read_bytes() == raw, "The original two-direction pattern changed during Save As")
    return {MARKER: sha256(target.read_bytes()).hexdigest(), _INSERT: "Y", _STATE: _state(doc,body,pattern)}

