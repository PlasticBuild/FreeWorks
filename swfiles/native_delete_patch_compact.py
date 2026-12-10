# SPDX-License-Identifier: LGPL-2.1-or-later
"""Restore a discarded terminal Delete Face body in measured native archives."""

from pathlib import PureWindowsPath
from struct import pack, pack_into, unpack_from

from .sldtree.archive import read_names
from .sldtree.delete_patch_history import body_roster, read_selection


# The two-body archive has one fewer entry in its shared object map.
# These checked bytes were common to native Pad and Cut roll-forward controls.
_PREFIX_FIELDS = (
    (0x01, 0x02, (12834,)),
    (0x02, 0x03, (13104,)),
    (0x03, 0x04, (12696, 12716, 12736, 12756, 12838, 12862, 12882, 12902, 12922)),
    (0x06, 0x07, (12698, 12718, 12738, 12758, 12840, 12864, 12884, 12904, 12924)),
    (0x07, 0x08, (12514,)),
    (0x0a, 0x0b, (12712, 12732, 12752, 12858, 12878, 12898, 12918)),
    (0x0b, 0x0c, (13106,)),
    (0x0d, 0x0e, (13108,)),
    (0x0f, 0x10, (13110,)),
    (0x11, 0x12, (13112,)),
    (0x14, 0x15, (13176,)),
    (0x16, 0x17, (13178,)),
    (0x18, 0x19, (13180,)),
    (0x1a, 0x1b, (13182,)),
    (0x1c, 0x1d, (13184,)),
    (0x1e, 0x1f, (13212,)),
    (0x33, 0x34, (17440, 18959)),
    (0x34, 0x35, (16052, 16480, 16638, 19991, 20009)),
    (0x37, 0x38, (16555,)),
    (0x3c, 0x3d, (16650,)),
    (0x44, 0x45, (18292,)),
    (0x46, 0x47, (18850,)),
    (0x47, 0x48, (2718,)),
    (0x53, 0x54, (5530, 5704, 8488, 11620, 11646, 16720, 19981, 19987, 20005)),
    (0x68, 0x69, (13284,)),
    (0x6f, 0x70, (0,)),
    (0x78, 0x79, (771, 890)),
    (0x7a, 0x7b, (795, 914)),
    (0x80, 0x81, (12795, 13065, 13137)),
    (0x8f, 0x90, (1898,)),
    (0x90, 0x91, (2093,)),
    (0x92, 0x93, (2127,)),
    (0xa3, 0xa4, (3886, 4452)),
    (0xa6, 0xa7, (4209, 4779)),
    (0xb1, 0xb2, (6155, 15499)),
    (0xb3, 0xb4, (7030, 7928, 7940, 8088, 8100, 8412, 8424)),
    (0xb7, 0xb8, (11858, 20218)),
    (0xba, 0xbb, (15320,)),
    (0xbb, 0xbc, (12102,)),
    (0xbd, 0xbe, (9209, 10674)),
    (0xbe, 0xbf, (6285, 6435, 6447, 6597, 6609, 6759, 6771, 8194, 8248, 8302,
                   8356, 11650, 11662, 11674, 11686)),
    (0xd3, 0xd4, (8011, 14120, 16403, 16561)),
    (0xe5, 0xe6, (10007, 13393)),
    (0xe7, 0xe8, (10565,)),
    (0xe9, 0xea, (11012, 14749, 17780, 19299)),
    (0xef, 0xf0, (19985, 20003)),
    (0xf6, 0xf7, (20059, 20127)),
    (0xfb, 0xfc, (13042, 13050, 13268)),
    (0xfd, 0xfe, (13060,)),
    (0xff, 0x00, (12794, 13064, 13136)),
)

_CUT_FIELDS = (
    (0x01, 0x02, (770, 814, 1011, 1037, 1151, 1177)),
    (0x03, 0x04, (373, 774, 798, 818, 842, 987, 1015, 1041, 1127, 1155,
                   1181)),
    (0x05, 0x06, (375,)),
    (0x07, 0x08, (377,)),
    (0x0a, 0x0b, (369, 794, 838)),
    (0x1e, 0x1f, (1227, 1445)),
    (0x25, 0x26, (1581,)),
    (0x2f, 0x30, (1685,)),
    (0x31, 0x32, (58,)),
    (0x58, 0x59, (1279, 1287, 1497)),
    (0x60, 0x61, (776, 800, 820, 844, 989, 1017, 1043, 1129, 1157, 1183)),
    (0x6d, 0x6e, (1123,)),
    (0x6e, 0x6f, (1341,)),
    (0x70, 0x71, (1343,)),
    (0x72, 0x73, (1347,)),
    (0x75, 0x76, (1411,)),
    (0x77, 0x78, (1413,)),
    (0x79, 0x7a, (1417,)),
    (0x80, 0x81, (330, 913, 1084, 1302, 1372)),
    (0xfd, 0xfe, (908, 1297)),
    (0xff, 0x00, (329, 912, 1083, 1301, 1371)),
)

_DELETE_FIELDS = (
    (0x01, 0x00, (28,)),
    (0x01, 0x02, (508,)),
    (0x03, 0x04, (512, 536, 556, 576, 596)),
    (0x0a, 0x0b, (532, 552, 572, 592)),
    (0x60, 0x61, (514, 538, 558, 578, 598)),
    (0x80, 0x81, (469,)),
    (0xff, 0x00, (468,)),
)


_CONFIG_ALIASES = (
    (76, 77, (18089, 18410)),
    (85, 86, (19032, 19172, 19382, 19592, 19804, 20012, 20226, 20446, 20666)),
    (99, 100, (21122,)),
    (83, 84, (21132, 21717)),
    (101, 102, (21346,)),
)
_STRING = b"\xff\xfe\xff"


def _require(condition):
    if not condition:
        raise ValueError("The discarded Delete Face body uses an unmeasured native layout")


def _fields(data, fields, *, shift=0, shift_after=0):
    for before, after, offsets in fields:
        for offset in offsets:
            index = offset + shift if offset >= shift_after else offset
            _require(index < len(data) and data[index] == before)
            data[index] = after


def _config(config, before, start, rows, mode):
    active_owner, active_id = (34, 101) if before == 1 else (42, 102)
    single = len(rows) == 1
    sheet = mode == 0
    restored = (43, *reversed(rows)) if sheet else (42, 43) if single else (42, 34, 43)
    last_owner = next(iter(rows)) if sheet else 43
    expected = ({active_owner: (active_id, 0, 1)} if single
                else {34: (101, int(before != 1), 1), 42: (102, int(before != 2), 1)})
    _require(rows == expected and before in (1, 2) and not (sheet and single)
             and unpack_from("<I", config, start + 10)[0] == 103
             and config[start - 384:start - 356] == bytes(8) + pack("<I", 1) + bytes(16))
    body_rows = {owner: bytearray(config[start + 34 + i * 88:start + 122 + i * 88])
                 for i, owner in enumerate(rows)}
    active = body_rows[active_owner]
    size, = unpack_from("<I", active, 68)
    prefix = bytearray(config[:start + 34])
    pack_into("<I", prefix, start - 376, 0)
    pack_into("<I", prefix, start, unpack_from("<I", config, start)[0] + 88)
    pack_into("<I", prefix, start + 14, len(restored))
    terminal = bytearray(body_rows.get(34, active))
    pack_into("<4I", terminal, 32, 103, 0, 43, 43)
    if single:
        body_rows[42] = bytearray(active)
        pack_into("<4I", body_rows[42], 32, 102, 1, 42, 42)
    body_rows[43] = terminal
    for owner in restored:
        row = body_rows[owner]
        pack_into("<I", row, 36, int(owner != 43))
        pack_into("<3I", row, 68, size, int(owner != 43 or not sheet), size)
        pack_into("<H", row, 84, 0x4268 if owner == last_owner else 0x8039)
        prefix.extend(row)
    tail = bytearray(config[start + 34 + len(rows) * 88:])
    _require(len(tail) == 22022)
    aliases = tuple((old - 1, new - 1, offsets) for old, new, offsets in _CONFIG_ALIASES) if single else _CONFIG_ALIASES
    if sheet:
        aliases += ((0, 1, (20959,)),)
    _fields(tail, aliases)
    result = bytes(prefix + tail)
    expected = {owner: (ident, int(owner != 43), int(owner != 43 or not sheet))
                for owner, ident in ((42, 102), (34, 101), (43, 103)) if owner in restored}
    _require(body_roster(result)[1] == expected)
    return result


def _text(data, start):
    _require(data.startswith(_STRING, start) and start + 4 <= len(data))
    length = data[start + 3]
    stop = start + 4 + 2 * length
    _require(0 < length < 255 and stop <= len(data))
    return data[start + 4:stop].decode("utf-16-le"), stop


def _history(history, before, rows, mode):
    single = len(rows) == 1
    owned = [row for row in read_names(history) if row.object_id in (26, 34, 35, 42, 43)]
    names = {row.object_id: (row.value, row.offset) for row in owned}
    pad_operand = 4 if single and before == 1 else 0
    _require(len(owned) == len(names) == 5 and all(names.get(owner) == (label, offset) for owner, label, offset in (
        (26, "Sketch1", 5978), (34, "Boss-Extrude1", 12042), (35, "Sketch2", 15322 + pad_operand),
        (42, "Cut-Extrude1", 20396 + pad_operand),
    )) and names.get(43, ("", 0))[0] == "DeleteFace1")
    if single:
        from .native_delete_patch_single_cache import history as restore_history

        return restore_history(history, names, before)
    if mode == 0:
        from .native_delete_patch_sheet_cache import restore_history

        return restore_history(history, names, before, tuple(rows))
    cut_at, delete_at = names[42][1], names[43][1]
    prefix = bytearray(history[:cut_at])
    cut = bytearray(history[cut_at:delete_at])
    delete = history[delete_at:]
    reference, path_end = _text(cut, 379)
    name, name_end = _text(cut, path_end + 2)
    owner = PureWindowsPath(reference)
    _require(owner.suffix.casefold() == ".sldprt" and owner.stem.casefold() == name.casefold()
             and cut[path_end:path_end + 2] == pack("<H", 0x8107))
    shift = name_end - 687
    _require(len(cut) == 1740 + shift - (4 if before == 1 else 0)
             and len(delete) == 872 and delete[180:184] == bytes(4)
             and delete[237:244] == pack("<I", 1) + bytes(3))
    _fields(prefix, _PREFIX_FIELDS)
    cut[path_end:path_end + 2] = pack("<H", 0x8108)
    link = 1513 + shift
    _require(cut[link - 4:link] == pack("<I", 1))
    if before == 1:
        _require(cut[30] == 1 and cut[link:link + 4] == bytes(4))
        cut[30] = 0
        cut[link:link] = pack("<HH", 0x8068, 0x00de)
    else:
        _require(cut[30] == 0 and unpack_from("<H", cut, link)[0] == 0x8068)
    target, = unpack_from("<H", cut, link + 2)
    _require(0 < target < 0xfffa)
    cut[link] = 0x69
    _fields(cut, _CUT_FIELDS, shift=shift, shift_after=770)
    delete = bytearray(delete[:180] + bytes.fromhex("000100000001003c") + delete[184:240]
                       + b"\0" + pack("<HH", 0x8069, target + 6) + delete[241:])
    _fields(delete, _DELETE_FIELDS)
    return bytes(prefix + cut + delete)


def promote(config, history, before, selection):
    """Expand the object map and body roster while preserving native feature identities."""
    mode = selection["mode"]
    _require(mode == 3 and selection.get("plane") == "top"
             or mode == 0 and selection.get("ordinal") == 1)
    start, rows = body_roster(config, allow_pending_cache=True)
    next_config = _config(config, before, start, rows, mode)
    next_history = _history(history, before, rows, mode)
    saved = read_selection(next_history)
    _require(saved is not None and all(saved.get(key) == selection.get(key) for key in
                                      ("body_id", "mode", "plane", "height", "ordinal", "point", "radius")))
    return next_config, next_history
