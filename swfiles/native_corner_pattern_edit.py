# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit source-owned records of an existing, edge-directed rectangular Pocket pattern."""
from functools import lru_cache
from hashlib import sha256
import json
from math import isclose
from pathlib import PureWindowsPath
import zlib

from .native_body_position import HISTORY, require
from .native_corner_pocket_append import _owned_changes, _patch
from .native_counterbore_pmi import PMI
from .native_grid_labels import MODEL_HEADER, _replace_record, _wide
from .native_loft_author import TRIAL

MARKER = "FreeWorksExistingCornerPattern"
NAME = MARKER + "Name"
_UNMEASURED = "unchanged"
_CANONICAL = "PatternSource.SLDPRT"
_HANDLE = b"moExtObject_c\xff\xff\x01\x00\x11\x00moCStringHandle_c"
_RESOURCE = "corner-pattern-edit-2024.bin"
_CHECKSUM = "cc1b4f09f95b276f9f39833408a7b5f198f228ed8ff14c5fc9feafb0e8a8d669"


def local_owner(data, leaf):
    """Rebind the one measured file/stem pair owned by the pattern's document."""
    require(data.count(_HANDLE) == 1, "Unexpected native document-handle ownership")
    start = data.index(_HANDLE) + len(_HANDLE)
    require(start + 4 <= len(data) and data[start:start + 3] == b"\xff\xfe\xff", "Absent native document name")
    units = data[start + 3]
    require(0 < units < 255, "Unsupported native document-name length")
    end = start + 4 + units * 2
    require(end + 2 <= len(data), "Truncated native document reference")
    previous = PureWindowsPath(data[start+4:end].decode("utf-16-le"))
    target = PureWindowsPath(leaf)
    stem = _wide(previous.stem)
    require(previous.suffix.lower() == ".sldprt" and target.name == leaf and target.suffix.lower() == ".sldprt"
            and data[end+1] & 0x80 and data[end+2:end+2+len(stem)] == stem,
            "Unrecognised native document-name or stem record")
    return data[:start] + _wide(leaf) + data[end:end+2] + _wide(target.stem) + data[end+2+len(stem):]


def owned_inputs(streams):
    result = dict(streams)
    for name in (HISTORY, MODEL_HEADER):
        result[name] = local_owner(result[name], _CANONICAL)
    require(streams["Header2"] == streams[MODEL_HEADER], "The source pattern contains inconsistent header copies")
    result["Header2"] = result[MODEL_HEADER]
    return result


@lru_cache(maxsize=1)
def records():
    data = (TRIAL / _RESOURCE).read_bytes()
    require(sha256(data).hexdigest() == _CHECKSUM, "The packaged pattern-edit data changed")
    return json.loads(zlib.decompress(data))


def source_key(history, label):
    try:
        normalized = local_owner(history, _CANONICAL)
    except ValueError:
        return None
    key = sha256(normalized).hexdigest()
    if key in records():
        return key
    name = _wide(label)
    if normalized.count(name) != 1:
        return None
    for candidate, record in records().items():
        if label != record["name"]:
            reference = _replace_record(normalized, name, _wide(record["name"]))
            if sha256(reference).hexdigest() == candidate:
                return candidate
    return None


def state(history, feature):
    label = feature["name"]
    key = source_key(history, label) or _UNMEASURED
    return {MARKER: key, NAME: label}


def measured_annotations(record):
    """Recover the original hash-store cell layout when a renamed file has repacked it."""
    from . import native_corner_pattern_append as insertion, native_corner_pocket_author as author

    candidates = insertion._records()
    def insertion_pmi(r):
        fields = candidates[f'{r["count"]},{r["pitch"]:g}'][PMI][0]
        original = _patch(author._records()[PMI], fields)
        if r["name"] != insertion._ORIGINAL:
            original = insertion._rename_annotations(original, r["name"], insertion._ORIGINAL)
        return original

    if f'{record["count"]},{record["pitch"]:g}' in candidates:
        return insertion_pmi(record)
    parents = [(parent, changes) for parent in records().values()
               if parent["name"] == record["name"] and f'{parent["count"]},{parent["pitch"]:g}' in candidates
               for count, pitch, changes in parent["targets"] if (count, pitch) == (record["count"], record["pitch"])]
    require(len(parents) == 1, "Missing the native annotation layout of this pattern")
    parent, changes = parents[0]
    return _patch(insertion_pmi(parent), changes[PMI][0])


def _count_baseline(streams, label, count, pitch):
    """Recover the same measured ancestry after a prior continuous pitch change."""
    from . import native_corner_pattern_pitch as continuous
    from .native_corner_pattern_pitch_records import rewrite_records

    candidates = sorted({record["pitch"] for record in records().values() if record["count"] == count})
    for step in candidates:
        numeric = rewrite_records(streams, label=label, count=count, before_mm=pitch, after_mm=step)
        key = source_key(numeric.get(HISTORY, streams[HISTORY]), label)
        if key is not None and records()[key]["pitch"] == step:
            normalized = continuous.changes(streams, label, count, pitch, step)
            return {**streams, **normalized}, key
    raise ValueError("The native reference history for changing the instance count is unmeasured")


def changes(streams, source, key, original_label, label, count, pitch):
    from .native_corner_pattern_append import _rename, _rename_annotations
    from . import native_corner_pattern_pitch as continuous
    from .sldtree import read_tree

    require(label == original_label, "Keep the existing native pattern name when editing count or spacing")
    if key == _UNMEASURED:
        feature = read_tree(str(source))["features"][-1]
        require(feature.get("kind") == "native_corner_linear_pattern" and label == feature["name"],
                "The original native pattern changed after Open")
        current_count, current_pitch = feature["D1TotalInstances"], feature["D1Spacing"]
        if count == current_count:
            if not isclose(pitch, current_pitch, rel_tol=0., abs_tol=1.e-8):
                return continuous.changes(streams, label, count, current_pitch, pitch)
            return {"ModelStamps": streams["ModelStamps"]}
        streams, key = _count_baseline(streams, label, current_count, current_pitch)
    baseline = owned_inputs(streams)
    record = records()[key]
    _rename(baseline, record["name"], original_label)
    baseline["Header2"] = baseline[MODEL_HEADER]
    require(sha256(baseline[HISTORY]).hexdigest() == key, "The source pattern changed after Open")
    if count == record["count"] and isclose(pitch, record["pitch"], rel_tol=0., abs_tol=1.e-8):
        return {"ModelStamps": streams["ModelStamps"]}
    options = [(p, rows) for n, p, rows in record["targets"] if n == count]
    match = next(((p, rows) for p, rows in options if isclose(pitch, p, rel_tol=0., abs_tol=1.e-8)), None)
    if match is None and count == record["count"]:
        return continuous.changes(streams, label, count, record["pitch"], pitch)
    require(options, "This native pattern supports two or three instances within the stock")
    native_pitch, target = match or options[0]
    if original_label != record["name"] and sha256(baseline[PMI]).hexdigest() != target[PMI][0][0]:
        control = measured_annotations(record)
        require(_rename_annotations(control, original_label, record["name"]) == streams[PMI],
                "The renamed pattern carries additional native annotations")
        baseline[PMI] = control
    from .native_body_position import PARTITION
    from .native_corner_pattern_pitch_geometry import rename_body
    from .native_cylinder_2022_parasolid import split_partition
    expected_primary = target[PARTITION][0][0]
    primary, _ = split_partition(baseline[PARTITION])
    if sha256(primary).hexdigest() != expected_primary:
        # Packaged original controls span initial insertion (default implicit
        # body name) and native resave (feature's actual body name).
        for measured_name in dict.fromkeys((record["name"], "Notch array")):
            candidate = rename_body(baseline[PARTITION], allowed={label}, name=measured_name)
            primary, _ = split_partition(candidate)
            if sha256(primary).hexdigest() == expected_primary:
                baseline[PARTITION] = candidate
                break
    updated = _owned_changes(baseline, target)
    if match is None:
        adjusted = continuous.changes({**baseline, **updated}, record["name"], count, native_pitch, pitch)
        updated.update(adjusted)
    _rename(updated, label, record["name"])
    updated[PARTITION] = rename_body(updated[PARTITION], allowed={record["name"], "Notch array"}, name=label)
    for name in (HISTORY, MODEL_HEADER):
        updated[name] = local_owner(updated[name], source.name)
    updated["Header2"] = updated[MODEL_HEADER]
    return updated
