# SPDX-License-Identifier: LGPL-2.1-or-later
"""Insert a measured Pattern or Mirror after an imported face-mounted circular Pocket."""
from functools import lru_cache
from hashlib import sha256
import json
from math import isfinite
from struct import pack
import zlib

from .native_body_position import CONFIG, HEADER, HISTORY, require
from .native_corner_mirror_labels import _declaration, _model_handle, _string, authors, history_labels, model_leaf
from .native_corner_pocket_append import _patch
from .native_corner_pocket_labels import _located, _names, _replace
from .native_grid_labels import DOCUMENT_CONTENTS, _wide
from .native_loft_author import TRIAL
from .native_obround_pattern_owners import GENERATIONS
from .native_obround_pattern_records import _history as resize_history
from .native_obround_pocket_records import reframe_title
from .sldtree.archive import read_classes, read_names


_MANAGER = "Contents/CMgr"
_STANDARD = {51: "Cooling pattern", 52: "Cooling mirror"}
_SELF = "Obround.SLDPRT"
_STOCK_PITCH = 14.5


@lru_cache(maxsize=1)
def _records():
    data = (TRIAL / "obround-structural-pattern-model-2024.bin").read_bytes()
    require(sha256(data).hexdigest() == "1d5676ad9ab68a9438b8cf59491208c1ea647d842d9c5986eb747474fff8f26d",
            "The measured obround pattern insertion records changed")
    return json.loads(zlib.decompress(data))


def _rename(model, owner, expected, wanted, terminal):
    """Bind the feature-tree, feature history and active body labels to their original owners."""
    names = [r for r in read_names(model[HISTORY]) if r.object_id is not None]
    rows = [r for r in names if r.object_id == owner]
    require(len(rows) == 1 and rows[0].value == expected and names[-1].object_id == terminal,
            "Unknown curved pattern or Mirror name owner")
    _names([wanted if r.object_id == owner else r.value for r in names])
    if expected == wanted:
        return {}
    marker = pack("<I", owner)
    corrections = {HISTORY: history_labels(model[HISTORY], {owner:rows[0]}, {owner:wanted}),
                   HEADER: _replace(model[HEADER], [
                       _located(model[HEADER], marker+_wide(expected), marker+_wide(wanted))])}
    corrections["Header2"] = corrections[HEADER]
    if owner == terminal:
        body = pack("<III", 1, 1, 103 if owner == 51 else 104)
        end = pack("<I", 1) + _wide("Default")
        data = model[DOCUMENT_CONTENTS]
        corrections[DOCUMENT_CONTENTS] = _replace(data, [
            _located(data,body+_wide(expected)+end,body+_wide(wanted)+end)])
    return corrections


def _restore_handle(data, original):
    """Reuse each original path and title verbatim with the new model-handle alias."""
    start = _declaration(data, b"moCStringHandle_c")
    _, sep = _string(data, start)
    _, end = _string(data, sep+2)
    source = _declaration(original, b"moCStringHandle_c")
    _, source_sep = _string(original, source)
    _, source_end = _string(original, source_sep+2)
    return (data[:start] + original[source:source_sep] + data[sep:sep+2] +
            original[source_sep+2:source_end] + data[end:])


def _appearance(manager, replacement):
    """Preserve the appearance caption that belongs to the final CMgr object list."""
    classes = read_classes(manager)
    require([label for _,label in classes[-2:]] == ["suObList","moCustomPropertyList"],
            "Unexpected user-generated appearance record")
    begin, end = (pos for pos, _ in classes[-2:])
    boundary = pack("<5I",0,0,1,0,1)
    marker = boundary + b"\xff\xfe\xff"
    require(manager.count(marker,begin,end) == 1, "Ambiguous native appearance caption")
    start = manager.index(marker,begin,end) + len(boundary)
    name, stop = _string(manager,start)
    original, suffix, tail = name.rpartition("@User Generated")
    require(stop == end and suffix and not tail and original and all(ord(c) >= 32 for c in original)
            and not any(c in original for c in '<>:/\\|?*"'), "Unrecognized original appearance qualifier")
    return manager[:start] + replacement + manager[stop:], manager[start:stop]


def _normalize(model, old_count):
    require(model[HEADER] == model["Header2"], "The two source feature history tables disagree")
    clean = model_leaf(model, _SELF)
    stem, clean[CONFIG] = reframe_title(model[CONFIG], clean[CONFIG], solid_features=old_count)
    clean[_MANAGER], manager_name = _model_handle(model[_MANAGER], _SELF)
    require(stem == manager_name, "The part and configuration manager refer to different models")
    standard = _wide("Obround@User Generated")
    clean[_MANAGER],entry = _appearance(clean[_MANAGER],standard)
    clean[HEADER], original_authors = authors(clean[HEADER])
    return clean, stem, original_authors, entry


def _insert(streams, owner, label, pitch_mm):
    require(isfinite(pitch_mm) and pitch_mm > 0,
            "Expected a positive finite native pattern spacing")
    previous_count = 2 if owner == 51 else 3
    source = dict(streams)
    pattern_label = None
    if owner == 52:
        source[HISTORY], pattern_label = resize_history(source[HISTORY], pitch_mm/1000, _STOCK_PITCH/1000)
        source.update(_rename(source, 51, pattern_label, _STANDARD[51], 51))
    source, stem, original_authors, appearance = _normalize(source, previous_count)
    digest = sha256(source[HISTORY]).hexdigest()
    matches = [(fam, by_owner[str(owner)]) for fam, by_owner in _records().items()
               if by_owner[str(owner)][HISTORY][0] == digest]
    require(len(matches) == 1, "Unqualified source feature history for obround pattern insertion")
    family, spec = matches[0]
    changed = {}
    for key, record in spec.items():
        if key == "alternate_header":
            continue
        if key == HEADER and sha256(source[HEADER]).hexdigest() != record[0] and "alternate_header" in spec:
            record = spec["alternate_header"]
        changed[key] = _patch(source[key], record)
    changed[HEADER], _ = authors(changed[HEADER], original_authors)
    changed["Header2"] = changed[HEADER]
    model = source | changed
    # Reinstate the caller's original path in each native model handle. Its
    # CArchive class alias belongs to the expanded destination header/table.
    named = model_leaf(model, stem + ".SLDPRT")
    _, named[CONFIG] = reframe_title(changed[CONFIG], named[CONFIG], solid_features=previous_count+1)
    for key in (HISTORY, HEADER, _MANAGER):
        named[key] = _restore_handle(changed[key], streams[key])
    named["Header2"] = named[HEADER]
    standard = _wide("Obround@User Generated")
    named[_MANAGER], previous_caption = _appearance(named[_MANAGER],appearance)
    require(previous_caption == standard, "The inherited appearance label no longer has one owner")
    names = list(read_names(named[HISTORY]))
    added = next((n for n in names if n.object_id == owner), None)
    require(added is not None and added.value == _STANDARD[owner], "Missing newly inserted native feature")
    named[HISTORY], _ = resize_history(named[HISTORY], _STOCK_PITCH/1000, pitch_mm/1000)
    if pattern_label is not None:
        named.update(_rename(named,51,_STANDARD[51],pattern_label,52))
    named.update(_rename(named,owner,_STANDARD[owner],label,owner))
    result = {key:named[key] for key in (*changed,) if named[key] != streams[key]}
    from .native_obround_pattern_indices import add_indices
    result.update(add_indices(streams, owner=owner, name=label, pitch_mm=pitch_mm))
    return result, GENERATIONS[family][owner-51]


def insert_pattern_records(streams, *, pitch_mm, pattern_name):
    """Append the measured two-instance +X pattern records to their source model."""
    return _insert(streams, 51, pattern_name, pitch_mm)


def insert_mirror_records(streams, *, pitch_mm, mirror_name):
    """Append a Top-plane Mirror owned by the preceding obround Pocket pattern."""
    return _insert(streams, 52, mirror_name, pitch_mm)

