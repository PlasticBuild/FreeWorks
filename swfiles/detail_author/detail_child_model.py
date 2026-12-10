"""Create the measured Detail A model occurrence from its fresh Front owner."""

from struct import pack, pack_into, unpack_from

from .detail_history import anchor, class_tag, require, wide
from .detail_parent_crop import owner_clock


def author_model_occurrence(front, *, creation_stamp, fraction_ticks=0, resaved=False):
    """Return the occurrence list and child occurrence, ending before Plane4."""
    list_tag = class_tag("moExtFeatureList_c")
    feature_tag = class_tag("moExtFeature_c")
    reference_tag = class_tag("moReferenceInternal_c")
    list_offset = anchor(front, list_tag)
    feature_offset = list_offset + len(list_tag) + 4
    data_offset = feature_offset + len(feature_tag)
    reference_offset = data_offset + 107
    reference_data = reference_offset + len(reference_tag)
    attachment_offset = reference_data + 673
    center_mark_offset = attachment_offset + 13
    require(front[list_offset + len(list_tag):feature_offset] == pack("<I", 1)
            and front.startswith(feature_tag, feature_offset)
            and front.startswith(reference_tag, reference_offset)
            and front.startswith(class_tag("moDisplayCenterMarkSym_c"), center_mark_offset),
            "Unexpected native Front model occurrence framing")

    feature = bytearray(front[data_offset:reference_offset])
    reference = bytearray(front[reference_data:attachment_offset])
    attachment = bytearray(front[attachment_offset:center_mark_offset])
    require(unpack_from("<2H", feature) == (0x33, 0x34)
            and unpack_from("<IH", feature, 0x21) == (9, 0x802f)
            and unpack_from("<H", reference) == (0x8036,)
            and unpack_from("<I", reference, 0x4e) == (9,)
            and unpack_from("<H", reference, 0x149) == (0x2e,)
            and unpack_from("<I", reference, 0x1a9) == (0xba,)
            and unpack_from("<I", reference, 0x268) == (10,)
            and reference.startswith(wide("Default"), 0x153)
            and feature[0x69] == reference[0x44] == ord("1") and attachment[0xb] == 1,
            "The Front model occurrence no longer matches its measured owners")

    # The new history allocates fourteen archive entries before these classes.
    pack_into("<2H", feature, 0, 0x41, 0x42)
    feature[0x20] = 0x01 if resaved else 0x6f
    pack_into("<IH", feature, 0x21, 16, 0x803d)
    feature[0x69] = ord("2")
    pack_into("<H", reference, 0, 0x8044)
    reference[0x44] = ord("2")
    pack_into("<I", reference, 0x4e, 16)
    pack_into("<2I", reference, 0xc3, *owner_clock(creation_stamp, fraction_ticks))
    pack_into("<H", reference, 0x149, 0x3c)
    pack_into("<I", reference, 0x1a9, 0x144)
    pack_into("<I", reference, 0x1e3, 0x2f if resaved else 0x1b)
    pack_into("<I", reference, 0x268, 13)
    attachment[0xb] = 0
    result = pack("<HIH", 0x80c5, 1, 0x80c7) + feature + pack("<H", 0x80ca) + reference + attachment + bytes(30)
    require(len(result) == 833, "Unexpected child occurrence boundary")
    return result
