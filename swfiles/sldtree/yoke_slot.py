# SPDX-License-Identifier: LGPL-2.1-or-later
"""Identify the original active depth and width of the measured female yoke slot."""

from math import isfinite


_DISTANCE = b"\x00\x00\x00\x00\xf7\x80"
_OPERAND_SUFFIX = b"\xff\xff\xff\xff\x00\x00\x00\x00"


def _dimension(payload, names, scalars, start, end, identifier, label, class_token, operands):
    by_offset = {row.offset: row.value for row in names}
    records = []
    for scalar in scalars:
        offset = scalar.name_offset
        if not (start + 8 <= offset and offset + 99 <= end and scalar.object_id == identifier
                and by_offset.get(offset) == label and scalar.offset == offset + 32
                and payload[offset - 8:offset] == class_token + _DISTANCE
                and payload[offset + 69:offset + 75] == bytes(6)):
            continue
        if all(payload[offset + pos:offset + pos + 12] == handle + _OPERAND_SUFFIX
               for pos, handle in zip((75, 87), operands, strict=True)):
            records.append(scalar.value * 1000)
    return records[0] if len(records) == 1 and isfinite(records[0]) and records[0] > 0 else None


def annotate(tree, payload, names, scalars):
    """Attach named dimensions only where their native point/line operands are proven."""
    owners = [(item.value, item.object_id, item.offset) for item in names
              if item.value in ("Sketch8", "Cut-Extrude5")]
    if [(name, identifier) for name, identifier, _ in owners] != [("Sketch8", 17), ("Cut-Extrude5", 18)]:
        return
    features = {item["name"]: item for item in tree["features"]}
    sketch = features.get("Sketch8", {}).get("sketch", {})
    cut = features.get("Cut-Extrude5", {})
    if (cut.get("parents") != ["Sketch8"] or cut.get("type") != "Cut"
            or cut.get("end") != "through_all_both" or not cut.get("flip_side_to_cut")
            or [(segment["kind"], segment["construction"]) for segment in sketch.get("segments", ())]
            != [("line", False), ("line", False), ("line", False), ("line", True)]):
        return
    start, end = (entry[2] for entry in owners)
    depth = _dimension(payload, names, scalars, start, end, 61, "D1", b"\x63\x81",
                       (b"\xde\x80\x04\x00", b"\x1e\x81\x02\x00"))
    width = _dimension(payload, names, scalars, start, end, 42, "D2", b"\x5d\x81",
                       (b"\x1e\x81\x01\x00", b"\x1e\x81\x03\x00"))
    if depth is not None and width is not None:
        sketch["native_yoke_slot_dimensions"] = (depth, width)
