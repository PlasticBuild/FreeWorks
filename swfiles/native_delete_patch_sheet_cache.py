# SPDX-License-Identifier: LGPL-2.1-or-later
"""Restore the history references of a measured left-bore Delete Face sheet."""

from pathlib import PureWindowsPath
from struct import pack, pack_into, unpack_from

from .native_delete_patch_compact import _CUT_FIELDS, _PREFIX_FIELDS, _fields, _require, _text


_PAD_STATUS = (
    (1, 0, (15342, 20069)),
    (2, 1, (20063,)),
    (1, 2, (20131,)),
    (0, 1, (20137,)),
)
_SHEET_REFS = (
    (1, 0, (28,)),
    (3, 4, (206, 226, 578, 606, 632, 1011, 1039, 1063, 1087, 1317, 1341, 1369, 1397)),
    (0x60, 0x61, (208, 228, 580, 608, 634, 1013, 1041, 1065, 1089, 1319, 1343, 1371, 1399)),
    (0xff, 0, (534,)),
    (0x80, 0x81, (535,)),
    (0x6d, 0x6e, (574, 1007, 1337, 1365, 1393)),
    (1, 2, (602, 628, 1035, 1059, 1083, 1313)),
)


def restore_history(payload, names, before, owners):
    cut_at, delete_at = names[42][1], names[43][1]
    prefix = bytearray(payload[:cut_at])
    cut = bytearray(payload[cut_at:delete_at])
    sheet = bytearray(payload[delete_at:])
    old_cut, old_pad = (0x3a + owners.index(owner) for owner in (42, 34))
    new_cut, new_pad = (0x3c if operand == 0x3a else operand for operand in (old_cut, old_pad))
    _require((prefix[12235], cut[191], cut[199]) == (old_pad, old_cut, old_pad)
             and cut[184:200] == (pack("<BIHB", 0, 1, 1, old_cut)
                                  + pack("<BIHB", 0, 1, 1, old_pad)))
    prefix[12235], cut[191], cut[199] = new_pad, new_cut, new_pad
    _fields(prefix, _PREFIX_FIELDS)
    if before == 1:
        _fields(prefix, _PAD_STATUS)

    # Expanding the sheet archive shifts the saved references in all three
    # packets. Derive the links from the original archived object ID.
    prior, = unpack_from("<H", prefix, 13286)
    _require(prefix[13284:13286] == pack("<H", 0x8069) and 0 < prior < 0xffec)
    pack_into("<H", prefix, 13286, prior + 12)
    path, path_end = _text(cut, 379)
    title, tail = _text(cut, path_end + 2)
    source = PureWindowsPath(path)
    shift = tail - 687
    link = tail + 826
    _require(source.suffix.casefold() == ".sldprt" and source.stem.casefold() == title.casefold()
             and cut[path_end:path_end + 2] == pack("<H", 0x8107)
             and len(cut) - tail == (1049 if before == 1 else 1053)
             and cut[link - 4:link] == pack("<I", 1))
    if before == 1:
        _require(cut[30] == 1 and cut[link:link + 4] == bytes(4))
        cut[30] = 0
        cut[link:link] = pack("<HH", 0x8069, prior + 16)
    else:
        _require(cut[30] == 0 and cut[link:link + 4] == pack("<HH", 0x8068, prior + 4))
        pack_into("<HH", cut, link, 0x8069, prior + 16)
    cut[path_end:path_end + 2] = pack("<H", 0x8108)
    _fields(cut, _CUT_FIELDS, shift=shift, shift_after=770)

    first_edge = 0x82 + before
    _require(len(sheet) >= 1569 and sheet[244:256] == bytes(4) + pack("<IHH", 1, 1, old_cut)
             and sheet[296:308] == bytes(4) + pack("<I", 1) + bytes(4))
    operands, = unpack_from("<H", sheet, 1491)
    rim_pair = pack("<II", 1, 2)
    _require(6 <= operands < 0xfffc and operands % 2 == 0
             and len(sheet) == 1569 + (operands - 6) * 4
             and sheet[1493:1493 + operands * 4] == rim_pair * (operands // 2))
    sheet[254] = new_cut
    sheet[244:248] = pack("<IHH", 1, 1, 0x3a)
    sheet[308:308] = pack("<HH", 0x8069, prior + 19)
    # The rebuilt sheet introduces two additional saved rim operand pairs.
    pack_into("<H", sheet, 1499, operands + 4)
    sheet[1501:1501] = rim_pair * 2
    _fields(sheet, _SHEET_REFS + (
        (first_edge, 0x85, (204, 224)),
        (first_edge + 2, 0x87, (222,)),
        (0x97 + before, 0x9b, (1185,)),
        (0x9a + before, 0x9e, (1273,)),
    ))
    return bytes(prefix + cut + sheet)
