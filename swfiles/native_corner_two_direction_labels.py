# SPDX-License-Identifier: LGPL-2.1-or-later
"""Keep the displayed tree, named dimensions and each rollback body's owner in agreement."""
from struct import pack

from . import native_corner_mirror_labels as names
from .native_body_position import HISTORY, KEYWORDS, PARTITION, require
from .native_grid_labels import DOCUMENT_CONTENTS, MODEL_HEADER, _msgpack, _replace_record, _wide, _xml


def default_labels(count, mirrored):
    labels = {**names.STANDARD, 51: "Notch array" if count == 2 else "Repeating notches"}
    if mirrored:
        labels[52] = "Two-direction Mirror"
    return labels


def geometry_labels(partition, labels, count, mirrored, *, restore=False):
    defaults = default_labels(count, mirrored)
    owners = (52, 51, 44, 34) if mirrored else (51, 44, 34)
    expected = tuple(labels[i] for i in owners)
    canonical = tuple(defaults[i] for i in owners)
    if expected == canonical:
        return partition
    from .native_pattern_mirror_author import rename_bodies

    if restore:
        return rename_bodies(partition, canonical, expected)
    return rename_bodies(partition, expected, canonical)


def author_labels(data, labels, count, mirrored, *, previous=None):
    """Keep every native copy of a feature or dimension name bound to its owner."""
    old_labels = default_labels(count, mirrored) if previous is None else previous
    if old_labels == labels:
        return data
    from . import native_corner_pattern_append as linear
    from .native_corner_mirror import _rename
    from .native_pattern_mirror_author import rename_bodies

    owners = (52, 51, 44, 34) if mirrored else (51, 44, 34)
    before, after = (tuple(table[i] for i in owners) for table in (old_labels, labels))
    if before != after:
        data[PARTITION] = rename_bodies(data[PARTITION], before, after)
    if mirrored:
        _rename(data, old_labels[52], labels[52], 52, active_slot=104)
    old, new = old_labels[51], labels[51]
    pattern_captions = {}
    if old != new:
        for key, prefix in ((HISTORY, b"moLPattern_c\x04\x80"), (MODEL_HEADER, pack("<I", 51))):
            data[key] = _replace_record(data[key], prefix+_wide(old), prefix+_wide(new))
        data["Header2"] = data[MODEL_HEADER]
        prefix = b'id="51" Name="'
        data[KEYWORDS] = _replace_record(data[KEYWORDS], prefix+_xml(old)+b'"', prefix+_xml(new)+b'"')
        pattern_captions = {
            b"\xa7cadText" + _msgpack(f"D{i}@{old}"): b"\xa7cadText" + _msgpack(f"D{i}@{new}")
            for i in range(1, 7)
        }
        if not mirrored:
            slot = pack("<I", 103)
            data[DOCUMENT_CONTENTS] = _replace_record(data[DOCUMENT_CONTENTS], slot+_wide(old), slot+_wide(new))
    # An authored tree can swap two existing feature or dimension names.
    def captions(pmi, ancestors):
        return linear.rewrite_captions(pmi, {**ancestors, **pattern_captions})

    rows = names.name_records(data[HISTORY])
    original = {i: row.value for i, row in rows.items()}
    require(all(original[i] == old_labels[i] for i in old_labels.keys() & original.keys()),
            "The saved feature and dimension names disagree with their native owners")
    return names.relabel(data, rows, {**original, **labels}, mirrored=True, rewrite_captions=captions)


def edit_labels(features, group):
    """Associate each changed FreeCAD property with the same native feature and dimension."""
    require(len(group) == len(features), "The original two-direction feature list changed")
    old, new, normalizers = {}, {}, {}
    for key, feature, obj in zip((26, 34, 35, 44, 51, 52), features, group):
        old[key], new[key] = feature["name"], obj.Label
        dimensions = []
        if key in (26, 35):
            driven = [d for d in feature["sketch"]["dimensions"] if d.get("driving")]
            require(len(driven) == 2, "Expected two native sketch drivers")
            for dim, axis, kind in ((key+1, "x", "DistanceX"), (key+2, "y", "DistanceY")):
                row, = [d for d in driven if d["axis"] == axis]
                source, separator, owner = row["name"].rpartition("@")
                require(separator and owner == old[key], "The original sketch dimension owner changed")
                index, = [i for i,c in enumerate(obj.Constraints) if c.Type == kind]
                require(obj.getDriving(index), "Keep both original sketch dimensions driving")
                old[dim], new[dim] = source, obj.Constraints[index].Name
                if new[dim] != source:
                    dimensions.append((index, source))
            names._names([new[key+1], new[key+2]])
        if old[key] != new[key] or dimensions:
            def original_properties(root, label=old[key], dims=tuple(dimensions)):
                root.find(".//Property[@name='Label']/String").set("value", label)
                if dims:
                    entries = root.findall(".//Property[@name='Constraints']/ConstraintList/Constrain")
                    for index, source in dims:
                        entries[index].set("Name", source)
            normalizers[obj.Name] = original_properties
    names._names([o.Label for o in group])
    return old, new, normalizers

