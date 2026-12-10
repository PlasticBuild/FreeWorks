# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit the two measured terminal corner-Pocket dimension records and their annotations."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from math import copysign, isfinite
from struct import pack_into, unpack_from
from xml.parsers.expat import ExpatError, ParserCreate

from .native_body_position import require
from .native_counterbore_pmi import caption_offset
from .sldtree.archive import read_names, read_scalars


_KEYS = {"D1", "D2"}
_DEPTH_CELLS = (0, 71, 397, 421, 559, 583)


def owned_depth_rows(history, *, feature_id, name, version, following_profile_id=None):
    """Resolve D1/D2 by terminal cut name, native feature ID and typed scalar records."""
    names = read_names(history)
    owners = [n for n in names if n.value == name and n.object_id is not None]
    require(len(owners) == 1 and owners[0].object_id == feature_id, "Ambiguous terminal cut owner")
    stop = len(history)
    if following_profile_id is not None:
        later = [n for n in names if n.offset > owners[0].offset and n.object_id is not None]
        require(later and later[0].object_id == following_profile_id,
                "The stock Pad must be followed by its original Pocket sketch")
        stop = later[0].offset
    terminal_names = [n for n in names if owners[0].offset < n.offset < stop]
    require(len(terminal_names) == 2 and {n.value for n in terminal_names} == _KEYS
            and all(n.object_id is None for n in terminal_names), "Unexpected owners after the terminal cut")
    labels = {n.offset: n.value for n in names}
    scalars = [r for r in read_scalars(history, names, sw_version=version) if owners[0].offset < r.name_offset < stop]
    rows = {labels[r.name_offset]: (r.offset, r.object_id, r.value) for r in scalars}
    require(len(scalars) == 2 and rows.keys() == _KEYS and all(r.object_id and r.object_id > 0 for r in scalars)
            and len({r.object_id for r in scalars}) == 2, "Expected two distinct, owned terminal cut dimensions")
    return rows


def _keyword_fields(keywords, feature_id, name):
    # Expat reports byte offsets in its original UTF-8 input. This leaves all
    # other XML text, comments, attribute ordering and the binary prefix intact.
    first = 0 if keywords[:1] == b"<" else 1
    data = keywords[first:]
    require(data[:1] == b"<", "Unknown corner-pocket keyword framing")
    parser = ParserCreate("UTF-8")
    fields, stack = {}, []
    found = False
    selected = False
    dimension = None
    value_start = None
    def opened(tag, attrs):
        nonlocal found, selected, dimension, value_start
        if len(stack) == 1 and tag == "Extrusion" and (attrs.get("id") == str(feature_id) or attrs.get("Name") == name):
            require(not found and attrs.get("id") == str(feature_id) and attrs.get("Name") == name,
                    "Ambiguous or mismatched cut keyword owner")
            found = selected = True
        elif selected:
            require(len(stack) == 2 and tag == "Dimension" and attrs.get("Name") in _KEYS,
                    "Unexpected element inside the terminal cut keyword record")
            dimension = attrs["Name"]
            require(dimension not in fields, "Repeated cut dimension in the keyword index")
            value_start = data.find(b">", parser.CurrentByteIndex) + 1
        stack.append(tag)
    def closed(tag):
        nonlocal selected, dimension
        if selected and len(stack) == 3:
            end = parser.CurrentByteIndex
            start = value_start
            raw = data[start:end]
            require(start > 0 and raw and all(c in b"0123456789.+-eE" for c in raw),
                    "Unrecognized cut dimension display text")
            fields[dimension] = first + start, first + end, Decimal(raw.decode("ascii"))
            dimension = None
        elif selected and len(stack) == 2:
            selected = False
        stack.pop()
    parser.StartElementHandler = opened
    parser.EndElementHandler = closed
    try:
        # The measured keyword files use plain numeric elements and no DTD.
        require(b"<!DOCTYPE" not in data, "Unrecognized keyword declarations")
        parser.Parse(data, True)
    except (ExpatError, InvalidOperation) as exc:
        raise ValueError("Malformed cut keyword index") from exc
    require(found and fields.keys() == _KEYS, "Missing native cut dimension keyword index")
    return fields


def rewrite_depths(history, keywords, pmi, *, feature_id, name, rows, new_mm, display_places, display_unit=.001,
                   following_profile_id=None):
    """Return edited history, keyword XML and optional PMI for a bounded two-direction cut.

    rows maps D1/D2 to (scalar offset, dimension object ID, original metres).
    new_mm supplies one or both dimensions in millimetres. display_unit is metres
    per native display unit; display_places comes from that document's units.
    """
    require(type(feature_id) is int and feature_id > 0 and name and type(display_places) is int
            and 0 <= display_places <= 8 and isfinite(display_unit) and display_unit > 0,
            "Invalid cut owner or length format")
    require(new_mm and set(new_mm) <= _KEYS and all(type(v) in (float, int) and isfinite(v)
            and v > 0 and v / 1000. > 0 for v in new_mm.values()), "Invalid requested cut depths")
    version = 14000 if pmi is None else 17000
    actual = owned_depth_rows(history, feature_id=feature_id, name=name, version=version,
                              following_profile_id=following_profile_id)
    require(rows == actual, "Native cut dimension identities disagree")
    offsets = sorted(row[0] for row in rows.values())
    require(0 <= offsets[0] and offsets[0] + 591 <= offsets[1] <= len(history) - 591,
            "Invalid or overlapping cut depth rows")
    xml = _keyword_fields(keywords, feature_id, name)
    unit = Decimal(str(display_unit))
    quantum = Decimal(1).scaleb(-display_places)
    old_limits, edits, annotations = {}, {}, {}
    for key in ("D1", "D2"):
        offset, _, depth = rows[key]
        limit = unpack_from("<d", history, offset + 71)[0]
        require(isfinite(depth) and depth > 0 and abs(limit) == depth, "Invalid native cut driving depth")
        cells = (depth, limit, -limit, -limit, depth, depth)
        require(all(unpack_from("<d", history, offset + i)[0] == v for i,v in zip(_DEPTH_CELLS,cells)),
                "Cut dimension history cache mismatch")
        old_limits[key] = limit
        shown = xml[key][2]
        require(shown.is_finite() and abs(shown - Decimal(str(depth)) / unit) <= quantum / 2 + Decimal("1e-12"),
                "Cut dimension display disagrees with driving history")
        if pmi is not None:
            pos = caption_offset(pmi, (key + "@" + name).encode("utf-8"), b"<DIM>", dimension_type=1)
            require(unpack_from(">d", pmi, pos)[0] == depth, "Cut PMI disagrees with driving history")
            annotations[key] = pos
        if key in new_mm and new_mm[key] != depth * 1000. and new_mm[key] / 1000. != depth:
            edits[key] = new_mm[key] / 1000.
    require((old_limits["D1"] < 0) != (old_limits["D2"] < 0), "Expected opposite native cut travel")
    if annotations:
        require(abs(annotations["D1"] - annotations["D2"]) >= 8, "Overlapping native cut PMI cells")
    if not edits:
        return history, keywords, pmi
    result = bytearray(history)
    values = bytearray(pmi) if pmi is not None else None
    replacements = []
    for key, depth in edits.items():
        offset = rows[key][0]
        limit = copysign(depth, old_limits[key])
        for i,v in zip(_DEPTH_CELLS, (depth, limit, -limit, -limit, depth, depth)):
            pack_into("<d", result, offset + i, v)
        start, end, _ = xml[key]
        try:
            shown = (Decimal(str(new_mm[key])) / 1000 / unit).quantize(quantum, rounding=ROUND_HALF_UP)
        except InvalidOperation as exc:
            raise ValueError("Cut dimension exceeds display precision") from exc
        replacements.append((start, end, format(shown.normalize(), "f").encode("ascii")))
        if values is not None:
            pack_into(">d", values, annotations[key], depth)
    for start,end,shown in sorted(replacements, reverse=True):
        keywords = keywords[:start] + shown + keywords[end:]
    return bytes(result), keywords, None if values is None else bytes(values)
