# SPDX-License-Identifier: LGPL-2.1-or-later
"""Restore history when a rolled-back native part has only its active body cache."""

from pathlib import PureWindowsPath
from struct import pack

from .native_delete_patch_compact import _fields, _require, _text


# Checked remaps shared by both native roll-forward controls. Offsets are
# relative to each feature packet. The Cut tail follows two counted strings.
_PREFIX = (
    (0x46, 0x47, (2718,)),
    (0x52, 0x53, (5530, 5704, 8488, 11620, 11646)),
    (0x6e, 0x6f, (0,)),
    (0x77, 0x78, (771, 890)),
    (0x79, 0x7a, (795, 914)),
    (0x8e, 0x8f, (1898,)),
    (0x8f, 0x90, (2093,)),
    (0x91, 0x92, (2127,)),
    (0xa2, 0xa3, (3886, 4452)),
    (0xa5, 0xa6, (4209, 4779)),
    (0xb0, 0xb1, (6155,)),
    (0xb2, 0xb3, (7030, 7928, 7940, 8088, 8100, 8412, 8424)),
    (0xb6, 0xb7, (11858,)),
    (0xbc, 0xbd, (9209, 10674)),
    (0xbd, 0xbe, (6285, 6435, 6447, 6597, 6609, 6759, 6771, 8194, 8248, 8302, 8356,
                   11650, 11662, 11674, 11686)),
    (0xd2, 0xd3, (8011,)),
    (0xe4, 0xe5, (10007,)),
    (0xe6, 0xe7, (10565,)),
    (0xe8, 0xe9, (11012,)),
)
_PAD = (
    (0x00, 0x01, (792,)),
    (0x01, 0x02, (1062,)),
    (0x02, 0x03, (654, 674, 694, 714, 796, 820, 840, 860, 880)),
    (0x05, 0x06, (656, 676, 696, 716, 798, 822, 842, 862, 882)),
    (0x06, 0x07, (472,)),
    (0x09, 0x0a, (670, 690, 710, 816, 836, 856, 876)),
    (0x0a, 0x0b, (1064,)),
    (0x0c, 0x0d, (1066,)),
    (0x0e, 0x0f, (1068,)),
    (0x10, 0x11, (1070,)),
    (0x13, 0x14, (1134,)),
    (0x15, 0x16, (1136,)),
    (0x17, 0x18, (1138,)),
    (0x19, 0x1a, (1140,)),
    (0x1b, 0x1c, (1142,)),
    (0x1d, 0x1e, (1170,)),
    (0x67, 0x68, (1242,)),
    (0xb9, 0xba, (3278,)),
    (0xba, 0xbb, (60,)),
    (0xd2, 0xd3, (2078,)),
    (0xd5, 0xe4, (1244,)),
    (0xe4, 0xe5, (1351,)),
    (0xe8, 0xe9, (2707,)),
    (0xfa, 0xfb, (1000, 1008, 1226)),
    (0xfc, 0xfd, (1018,)),
    (0xfe, 0xff, (752, 1022, 1094)),
)
_SKETCH = (
    (0x32, 0x33, (2118, 3637)),
    (0x33, 0x34, (730, 1158, 1316, 4669, 4687)),
    (0x36, 0x37, (1233,)),
    (0x3b, 0x3c, (1328,)),
    (0x43, 0x44, (2970,)),
    (0x45, 0x46, (3528,)),
    (0x52, 0x53, (1398, 4659, 4665, 4683)),
    (0xb0, 0xb1, (177,)),
    (0xb6, 0xb7, (4896,)),
    (0xd2, 0xd3, (1081, 1239)),
    (0xe8, 0xe9, (2458, 3977)),
    (0xee, 0xef, (4663, 4681)),
    (0xf5, 0xf6, (4737, 4805)),
)
_CUT_HEAD = (
    (0x02, 0x03, (373,)),
    (0x04, 0x05, (375,)),
    (0x06, 0x07, (377,)),
    (0x09, 0x0a, (369,)),
    (0x30, 0x31, (58,)),
    (0xfe, 0xff, (329,)),
)
_CUT_TAIL = (
    (0x00, 0x01, (83, 127, 324, 350, 464, 490)),
    (0x02, 0x03, (87, 111, 131, 155, 300, 328, 354, 440, 468, 494)),
    (0x09, 0x0a, (107, 151)),
    (0x1d, 0x1e, (540, 758)),
    (0x24, 0x25, (894,)),
    (0x2e, 0x2f, (998,)),
    (0x57, 0x58, (592, 600, 810)),
    (0x5f, 0x60, (89, 113, 133, 157, 302, 330, 356, 442, 470, 496)),
    (0x6c, 0x6d, (436,)),
    (0x6d, 0x6e, (654,)),
    (0x6f, 0x70, (656,)),
    (0x71, 0x72, (660,)),
    (0x74, 0x75, (724,)),
    (0x76, 0x77, (726,)),
    (0x78, 0x79, (730,)),
    (0xfc, 0xfd, (221, 610)),
    (0xfe, 0xff, (225, 396, 614, 684)),
)
_DELETE = (
    (0x00, 0x01, (508,)),
    (0x01, 0x00, (28,)),
    (0x02, 0x03, (512, 536, 556, 576, 596)),
    (0x09, 0x0a, (532, 552, 572, 592)),
    (0x27, 0x28, (153,)),
    (0x5f, 0x60, (514, 538, 558, 578, 598)),
    (0xfe, 0xff, (468,)),
)


def history(payload, names, before):
    pad_at, sketch_at, cut_at, delete_at = (names[owner][1] for owner in (34, 35, 42, 43))
    prefix = bytearray(payload[:pad_at])
    pad = bytearray(payload[pad_at:sketch_at])
    sketch = bytearray(payload[sketch_at:cut_at])
    cut = bytearray(payload[cut_at:delete_at])
    delete = bytearray(payload[delete_at:])
    cut_operand = bytes.fromhex("000100000001003a")
    terminal_operand = bytes.fromhex("000100000001003b")
    _require(len(sketch) == 5074 and len(pad) == (3284 if before == 1 else 3280)
             and len(delete) == (868 if before == 1 else 872))
    if before == 1:
        # Move the saved active-body operand from Pad to Cut.
        _require(pad[186:194] == cut_operand and cut[184:192] == bytes(8)
                 and cut[30] == 1 and delete[180:188] == bytes(8))
        pad[187:194] = bytes(3)
        cut[184:188] = cut_operand
        link_at = len(cut) - 223
        _require(cut[link_at - 4:link_at + 4] == pack("<II", 1, 0))
        cut[30] = 0
        cut[link_at:link_at] = pack("<HH", 0x8068, 0x00e8)
        delete[180:188] = terminal_operand + cut_operand
    else:
        link_at = len(cut) - 227
        _require(cut[184:192] == cut_operand and cut[30] == 0
                 and cut[link_at - 4:link_at + 4] == pack("<IHH", 1, 0x8067, 0x00d9)
                 and delete[180:192] == bytes(4) + cut_operand)
        cut[link_at:link_at + 4] = pack("<HH", 0x8068, 0x00e8)
        delete[180:184] = terminal_operand
    _require(len(delete) == 876 and delete[245:249] == bytes(4))
    delete[245:245] = pack("<HH", 0x8068, 0x00ee)

    path, path_end = _text(cut, 379)
    title, tail_at = _text(cut, path_end + 2)
    owner = PureWindowsPath(path)
    _require(owner.suffix.casefold() == ".sldprt" and owner.stem.casefold() == title.casefold()
             and cut[path_end:path_end + 2] == pack("<H", 0x8106) and len(cut) - tail_at == 1053)
    cut[path_end:path_end + 2] = pack("<H", 0x8107)
    cut_head = cut[:379]
    cut_tail = cut[tail_at:]
    for data, fields in ((prefix, _PREFIX), (pad, _PAD), (sketch, _SKETCH), (cut_head, _CUT_HEAD),
                         (cut_tail, _CUT_TAIL), (delete, _DELETE)):
        _fields(data, fields)
    return bytes(prefix + pad + sketch + cut_head + cut[379:tail_at] + cut_tail + delete)
