# SPDX-License-Identifier: LGPL-2.1-or-later
"""Localize the four measured single-part obround annotation owners on native Save As."""
from math import isclose, isfinite
from struct import unpack_from
from uuid import UUID

from .native_counterbore_pmi import INSTANCE, caption_offset, caption_string, require
from .native_patterned_pmi import PAGE_SIZE, _database, read_hash_rows


_ROW_HEAD = b"\x88\xa8annoType\x01\xa7cadText"
_OWNER_FIELD = b"\xa8iDString"
_CONFIG = b"<config Name=Default,ID=0><component Name="
_ROLES = {b"<objID=10>": (10, b"Linear", b"<DIM>"), b"<objID=11>": (11, b"Radial", b"R<DIM>"),
          b"<objID=12>": (12, b"Diameter", b"<MOD-DIAM><DIM>"), b"<objID=0>": (0, b"Linear", b"<DIM>")}


def _string(data, start):
    require(start < len(data), "Missing native PMI text")
    tag = data[start]
    if 0xa0 <= tag <= 0xbf:
        first, length = start + 1, tag - 0xa0
    else:
        require(tag == 0xd9 and start + 1 < len(data) and data[start+1] >= 32, "Unexpected native PMI text frame")
        first, length = start + 2, data[start+1]
    end = first + length
    require(end <= len(data), "Truncated native PMI text")
    return data[first:end], end


def _local_row(data, own_component):
    require(data.startswith(_ROW_HEAD) and data.count(_OWNER_FIELD) == 1, "Unexpected native annotation fields")
    caption, _ = _string(data, len(_ROW_HEAD))
    labels = caption.decode("utf8").split("@")
    require(len(labels) == 2 and all(labels), "Expected one dimension and feature in native annotation caption")
    start = data.index(_OWNER_FIELD) + len(_OWNER_FIELD)
    reference, end = _string(data, start)
    require(data[end:] == INSTANCE, "Unexpected fields after the native annotation owner")
    bare = reference.partition(b">")[0] + b">"
    require(bare in _ROLES, "Unrecognized obround annotation object ID")
    identifier, subtype, display = _ROLES[bare]
    if reference != bare:
        prefix = bare + _CONFIG
        require(reference.startswith(prefix) and reference.endswith(b">"), "Unexpected native annotation owner")
        component = reference[len(prefix):-1].decode("utf8")
        require(component.lower().endswith(".sldprt") and len(component) > len(".sldprt") and
                not any(c in component for c in '<>/\\\x00'), "Unexpected file in native annotation owner")
    offset = caption_offset(data, caption, display, subtype, dimension_type=int(identifier == 0),
                            object_id=identifier, reference_owner=bare, qualified_owner=reference)
    value, = unpack_from(">d", data, offset)
    require(isfinite(value) and value > 0, "Invalid native dimension in the obround annotations")
    if identifier in (10, 11):
        nominal = .02 if identifier == 10 else .005
        require(isclose(value, nominal, rel_tol=0, abs_tol=1e-12), "Unrecognized obround span or end radius")
    if reference == bare + _CONFIG + own_component + b">":
        data = data[:start] + caption_string(bare) + data[end:]
    return data, identifier, labels


def localize_obround_pmi(data, source_stem):
    """Convert only the verified source model's qualified references to its local object IDs."""
    require(isinstance(source_stem, str) and source_stem and
            not any(c in source_stem for c in '<>/\\\x00'), "Expected the original SOLIDWORKS model stem")
    own_component = (source_stem + ".SLDPRT").encode("utf8")
    rows = read_hash_rows(data)[::-1]
    # Four date bytes precede offset 15. All other framing, including the free span,
    # must correspond exactly to the measured contiguous native bucket.
    require(len(rows) == len(_ROLES) and data[15:] == _database(rows)[15:],
            "Unrecognized native obround annotation cells or free space")
    changed = []
    captions = {}
    for key, payload in rows:
        require(str(UUID(key.decode("ascii"))).encode("ascii") == key, "Invalid native annotation GUID")
        payload, identifier, names = _local_row(payload, own_component)
        require(identifier not in captions, "Duplicate native obround annotation owner")
        captions[identifier] = names
        changed.append((key, payload))
    dims, owners = zip(*(captions[i] for i in (10, 11, 12, 0)))
    require(len(set(dims[:3])) == 3 and
            owners[0] == owners[1] == owners[2] != owners[3] and dims[3] == "D1",
            "The annotation records do not belong to one sketch and its Pad")
    if rows == changed:
        return data
    return data[:2*PAGE_SIZE] + _database(changed)[2*PAGE_SIZE:]
