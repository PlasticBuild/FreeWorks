# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read the independently configured blind Pad lengths of the rectangular tube."""
from math import isclose, isfinite
from struct import pack, pack_into

from .native_configured_part_index import _binary_rows
from .sldtree.configuration_objects import _Archive


def _records(streams):
    legacy = not any(name.endswith("-ModelHeader") for name in streams)
    rows = _binary_rows(streams, legacy)
    archive = _Archive(streams["Contents/CnfgObjs"])
    readings = {}
    layout = {}
    for slot, (name, *_) in rows.items():
        count_at = archive.offset
        feature_count, = archive.fields("<H")
        archive.check(feature_count in (1, 2, 4), "Unexpected number of configured tube features")
        record_ids = {1: (38,), 2: (38, 23), 4: (38, 42, 43, 23)}[feature_count]
        dimensions = {}
        sketch_count_at = param_end = None
        for owner in record_ids:
            archive.object(b"moPartConfigObject_c")
            state, stored_owner, reserved, count = archive.fields("<IIIH")
            archive.check((state, stored_owner, reserved) == (0, owner, 0), "Unexpected configured tube feature identity")
            archive.check((owner == 38 and count == 1) or (owner == 23 and 1 <= count <= 3)
                          or (owner in (42, 43) and count == 0), "Unexpected tube parameter roster")
            if owner == 23:
                sketch_count_at = archive.offset - 2
            for i in range(1, count + 1):
                archive.object(b"moParameterNameValuePair")
                driver = archive.wide()
                archive.check(driver == f"D{i}", "Unknown configured tube driver")
                offset = archive.offset
                metres, = archive.fields("<d")
                archive.check(isfinite(metres) and metres > 0, "Invalid tube dimension")
                if owner == 38:
                    pad_ref = archive.next_ref - 1
                dimensions["Pad" if owner == 38 else driver] = (metres * 1000, offset)
                archive.expect(bytes.fromhex("00000000 01000000 000000000000f0bf"))
            if owner == 23:
                param_end = archive.offset
            archive.expect(bytes(24))
            archive.check(archive.fields("<I") == (int(owner == 38),), "Unknown configured feature state")
            archive.expect(bytes(6 if legacy else 10))
        features_end = archive.offset
        archive.expect(bytes(2))
        archive.check(archive.wide() == "CObject", "Unknown configured tube table object")
        ref_at = archive.offset + 2
        archive.check(archive.fields("<8H") == (1, pad_ref, 2, 0, 0, 0, 0, 8),
                      "Unknown configured tube design-table reference")
        if not legacy:
            archive.check(archive.wide() == "", "Unexpected additional tube configuration data")
        readings[slot] = name, dimensions
        layout[slot] = (count_at, feature_count, sketch_count_at, param_end, features_end, ref_at, pad_ref)
    archive.end()
    return readings, layout, legacy, {name: tag for tag, name in archive.classes.items()}


def overrides(streams):
    return _records(streams)[0]


def agrees(tree, slot, config_name, streams):
    if tree.get("errors"):
        return False
    pad = [f for f in tree["features"] if f.get("type") == "Extrusion"]
    if len(pad) != 1 or pad[0].get("suppressed"):
        return False
    try:
        name, stored = overrides(streams)[slot]
        sketch, = [f["sketch"]["native_tube_profile"] for f in tree["features"] if "sketch" in f]
        history = {**sketch["dimensions"], "Pad": pad[0]["depth"]}
        return name == config_name and all(isclose(mm, history[key], rel_tol=0, abs_tol=1e-8)
                                           for key, (mm, _) in stored.items())
    except (KeyError, ValueError):
        return False


def rewrite_overrides(streams, slot, before_mm, after_mm, *, sibling_dimensions=None):
    """Edit the selected row and preserve inherited sketch sizes when introducing a configured driver."""
    readings, layout, legacy, tags = _records(streams)
    _, stored = readings[slot]
    data = bytearray(streams["Contents/CnfgObjs"])
    needed = 0
    for key, before, after in zip(("D1", "D2", "D3", "Pad"), before_mm, after_mm, strict=True):
        if isclose(before, after, rel_tol=0, abs_tol=1e-8):
            continue
        if not isfinite(after) or after <= 0 or (key in stored and not isclose(
                stored[key][0], before, rel_tol=0, abs_tol=1e-8)):
            raise ValueError("A changed tube dimension has no matching configuration override")
        if key in stored:
            pack_into("<d", data, stored[key][1], after / 1000)
        else:
            needed = max(needed, int(key[1:]))
    if not needed:
        return bytes(data)
    inserts = []
    cumulative = 0
    for index, (_, dims) in readings.items():
        count_at, feature_count, sketch_count_at, param_end, features_end, ref_at, ref = layout[index]
        own_count = len(dims) - 1
        # CArchive object references are numbered in declaration order across all configurations.
        pack_into("<H", data, ref_at, ref + cumulative)
        if own_count >= needed:
            continue
        values = after_mm if index == slot else (sibling_dimensions or {}).get(index, before_mm)
        records = bytearray()
        for i in range(own_count + 1, needed + 1):
            records.extend(pack("<H", tags[b"moParameterNameValuePair"]) + b"\xff\xfe\xff\x02"
                           + f"D{i}".encode("utf-16-le") + pack("<d", values[i-1] / 1000)
                           + bytes.fromhex("00000000 01000000 000000000000f0bf"))
        cumulative += needed - own_count
        if own_count:
            pack_into("<H", data, sketch_count_at, needed)
            inserts.append((param_end, records))
        else:
            pack_into("<H", data, count_at, feature_count + 1)
            feature = pack("<HIIIH", tags[b"moPartConfigObject_c"], 0, 23, 0, needed)
            inserts.append((features_end, feature + records + bytes(34 if legacy else 38)))
            cumulative += 1
    for pos, chunk in reversed(inserts):
        data[pos:pos] = chunk
    result = bytes(data)
    reread = overrides({**streams, "Contents/CnfgObjs": result})
    for index, (_, dims) in readings.items():
        values = after_mm if index == slot else (sibling_dimensions or {}).get(index, before_mm)
        current = reread[index][1]
        for i, key in enumerate(("D1", "D2", "D3", "Pad")):
            if key in current:
                expected = dims[key][0] if index != slot and key in dims else values[i]
                if not isclose(current[key][0], expected, abs_tol=1e-8, rel_tol=0):
                    raise ValueError("A configured tube dimension changed in a different configuration")
    return result

