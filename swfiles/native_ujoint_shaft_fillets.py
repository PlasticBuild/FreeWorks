# SPDX-License-Identifier: LGPL-2.1-or-later
"""Resolve the two measured crankshaft fillet dimensions in native records."""

from dataclasses import dataclass
from math import isclose
import re
from struct import pack_into, unpack_from

from .native_counterbore_pmi import MAP_HEAD, MAP_TAIL, PMI, VALUE, short_string
from .native_patterned_cut_radius_geometry import require
from .native_ujoint_arm import _keyword_value
from .sldtree.archive import read_names, read_scalars
from .sldtree.shaft_dressup import HISTORY, blend_centres


KEYWORDS = "swXmlContents/KeyWords"
FILLET_ROLES = (("Fillet1", 12, 29, 1421, 1856, b"<objID=18>"),
                ("Fillet2", 13, 30, 1354, 1828, b"<objID=19>"))
RADIUS_FIELDS = (0, 279, 513, 537, 545)
SUPPORTED_RADII = (4.4, 4.7625)


@dataclass(frozen=True)
class NativeFillet:
    radius: float
    driver: int
    last_copy: int
    pmi: tuple[int, ...]
    keyword: tuple[int, int]


def _near(a, b):
    return isclose(a, b, rel_tol=0, abs_tol=1e-12)


def _centre_fields(radii):
    (major1, height1), (major2, height2) = blend_centres(.0062865, .0094615, .015875, *radii)
    return (
        {39: height1, 47: major1, 63: height1, 71: major1},
        {39: height2, 47: -major2, 63: height2, 71: -major2,
         180: -major2, 188: height2, 993: -major2, 1001: height2, 1017: -major2, 1025: height2},
    )


def inspect(streams):
    history, pmi, keywords = (streams[k] for k in (HISTORY, PMI, KEYWORDS))
    require(len(pmi) in (24576, 32768) and pmi.startswith(b"unqlite\xdb|'\x12"),
            "The crankshaft fillet PMI cache is not a measured layout")
    names = read_names(history)
    scalars = read_scalars(history, names)
    named = {row.offset: row.value for row in names}
    owners = {row.object_id: row for row in names if row.object_id in (12, 13, 14)}
    results = []
    for label, identity, dimension_id, distance, last_copy, reference_owner in FILLET_ROLES:
        owner = owners[identity]
        require(owner.value == label and owners[identity + 1].offset > owner.offset,
                f"The native {label} owner changed")
        entries = [row for row in scalars if owner.offset < row.name_offset < owners[identity + 1].offset]
        require(len(entries) == 1 and entries[0].object_id == dimension_id and named[entries[0].name_offset] == "D1",
                f"Expected one owned radius for {label}")
        scalar, = entries
        value, at = scalar.value, scalar.offset
        lo, hi = (bound / 1000 for bound in SUPPORTED_RADII)
        require(at - owner.offset == distance and lo <= value <= hi
                and all(unpack_from("<d", history, at + field)[0] == value for field in (*RADIUS_FIELDS, last_copy)),
                f"The native {label} radius copies disagree")
        tag = b"\xa7cadText" + short_string(("D1@" + label).encode("ascii"))
        head = tag + MAP_HEAD + short_string(b"Radial") + MAP_TAIL + b"\x02" + VALUE
        tail = (b"\xa7dimText" + short_string(b"R<DIM>") + b"\xa7dimType\x01\xa8iDString"
                + short_string(reference_owner) + b"\xadinstanceCount\x01")
        pmi_at = tuple(hit.end() for hit in re.finditer(re.escape(head), pmi))
        require(1 <= len(pmi_at) <= 2 and len(pmi_at) == pmi.count(tag)
                and all(pmi.startswith(tail, offset + 8) and unpack_from(">d", pmi, offset)[0] == value
                        for offset in pmi_at), f"The native {label} PMI radius or owner differs")
        pattern = re.compile(
            rb'<Feature id="%d" Name="%s" Type="Fillet"><Dimension Name="D1">R([0-9.]+)</Dimension></Feature>'
            % (identity, label.encode("ascii"))
        )
        matches = list(pattern.finditer(keywords))
        require(len(matches) == 1 and matches[0][1] == _keyword_value(value),
                f"The native {label} keyword radius differs")
        results.append(NativeFillet(value, at, last_copy, pmi_at, matches[0].span(1)))
    for native, fields in zip(results, _centre_fields([row.radius for row in results]), strict=True):
        require(all(_near(unpack_from("<d", history, native.driver + field)[0], expected)
                    for field, expected in fields.items()), "A native shaft fillet centre disagrees with its radius")
    return tuple(results)


def edits(streams, originals, radii):
    history = bytearray(streams[HISTORY])
    pmi = bytearray(streams[PMI])
    keywords = streams[KEYWORDS]
    before = _centre_fields([entry.radius for entry in originals])
    after = _centre_fields(radii)
    for entry, radius, old_fields, new_fields in reversed(tuple(zip(originals, radii, before, after, strict=True))):
        if radius != entry.radius:
            for field in (*RADIUS_FIELDS, entry.last_copy):
                pack_into("<d", history, entry.driver + field, radius)
            for at in entry.pmi:
                pack_into(">d", pmi, at, radius)
            start, end = entry.keyword
            keywords = keywords[:start] + _keyword_value(radius) + keywords[end:]
        for field, value in new_fields.items():
            if value != old_fields[field]:
                pack_into("<d", history, entry.driver + field, value)
    changes = {HISTORY: bytes(history), PMI: bytes(pmi), KEYWORDS: keywords}
    require(tuple(entry.radius for entry in inspect(streams | changes)) == tuple(radii),
            "The edited shaft radii failed native record readback")
    return changes
