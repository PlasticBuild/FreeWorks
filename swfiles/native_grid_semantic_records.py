# SPDX-License-Identifier: LGPL-2.1-or-later
"""Bind the measured 2024 full-grid operation records to their saved configuration."""
from hashlib import sha256
from struct import unpack_from

from .native_body_position import require
from .native_grid_labels import _wide


def _u16(data, at):
    return unpack_from("<H", data, at)[0]


def _u32(data, at):
    return unpack_from("<I", data, at)[0]


def _f64(data, at):
    return unpack_from("<d", data, at)[0]


def _time(data, at):
    high, low = unpack_from("<II", data, at)
    return high << 32 | low


def _configuration_times(cmgr, owners):
    tag = b"\xff\xff\x01\x00\x08\x00suObList\x00\x00"
    seen = []
    offset = 0
    while (at := cmgr.find(tag, offset)) >= 0:
        offset = at + len(tag)
        if len(cmgr) < offset+4 or _u32(cmgr, offset) != len(owners):
            continue
        first = offset + 4
        stop = first + 12*len(owners)
        if len(cmgr) < stop+8 or cmgr[stop:stop+8] != bytes(8):
            continue
        stamps = {_u32(cmgr, i): _time(cmgr, i+4) for i in range(first, stop, 12)}
        if stamps.keys() == owners:
            seen.append(stamps)
    require(len(seen) == 1, "The saved configuration does not have a unique operation stamp table")
    return seen[0]


def _mask(data, fields):
    for offset, width in fields:
        require(0 <= offset <= len(data)-width, "Incomplete measured feature record")
        data[offset:offset+width] = bytes(width)


def record_witness(history, rows, block, offsets, cmgr, count, mirrored):
    """Return the actual modeler body ID and native feature stamps, only for a measured structural form."""
    from .native_grid_semantic_witnesses import RECORDS, IDLE_MIRROR

    numeric = (26, 34, 35, 44, 51, 52) if mirrored else (26, 34, 35, 44, 51)
    # The marker prefix belongs to the next feature. The fields below lie in
    # the owner's header, before the next feature begins.
    fields = {}
    for pos, key in enumerate(numeric):
        row = rows[key]
        start = row.offset + 2 + len(_wide(row.value))
        stop = rows[numeric[pos+1]].offset if pos+1 < len(numeric) else len(history)
        fields[key] = history[start:stop]
    owners = {34,44,51,52} if mirrored else {34,44,51}
    configuration = _configuration_times(cmgr, owners)
    times = {}
    previous_id = None
    first_revision = _u32(fields[26], 40)
    for pos, key in enumerate(numeric):
        b = fields[key]
        shift = 2 if key in (34,44) else 0
        require(_u32(b, 40+shift) == first_revision + pos, "Feature revisions do not belong to one rebuild")
        times[key] = _time(b, 125+shift)
        if key in owners:
            require(configuration[key] == times[key], "The operation timestamp differs from its configuration")
            if previous_id is not None:
                require(_u16(b, 167+shift) == previous_id, "The linked predecessor is from a different operation")
            previous_id = _u16(b, 159+shift)
    require(len(set(times.values())) == len(numeric) and list(times.values()) == sorted(times.values()),
            "Native features have ambiguous or out-of-order timestamps")
    b = fields[51]
    require(b == block and _u32(b,7827) == _u32(b,8244) == first_revision + (4 if mirrored else 3)
            and _u16(b,610) == _u16(fields[44],1228)+2, "The axes or owning Pocket have a different revision")
    expected = _u32(b,7635)-177
    require(expected > 0 and expected == _u32(b,8052)-18, "The two stock edges address different native bodies")
    flags = tuple(_u16(b,i) for i in (1648,3172,4908,6404))
    require(flags in ((1,1,1,1),(1,1,1,2),(1,2,1,1),(1,2,1,2),(2,2,2,2)) and
            (_u16(b,7632),_u16(b,8049)) in ((0,0),(2,2)) and _f64(b,61) in (0.,.015,.016),
            "Unknown pattern scalar, axis or evaluation state")
    normalized = bytearray(b)
    for name, step in (("D3",55),("D4",63)):
        _mask(normalized, ((offsets[name]+32+k,8) for k in (0,step,389,413,559,583)))
    _mask(normalized, ((40,4),(61,8),(125,8),(159,2),(167,2),(610,2),(1648,2),(3172,2),(4908,2),
                       (6404,2),(7632,2),(7635,4),(7827,4),(8049,2),(8052,4),(8244,4)))
    pattern_hash, mirror_hashes = RECORDS[count,mirrored]
    require(sha256(normalized).hexdigest() == pattern_hash, "Unknown complete two-direction pattern record")
    idle_mirror = False
    if mirrored:
        m = fields[52]
        shift = 75 if len(m) in (1288,1290) else 0
        qty = (len(m)-1211-shift)//2
        require(qty in (1,2) and _u16(m,610+shift) == _u16(b,610)+2 and
                _u32(m,1017+2*qty+shift) == first_revision+4 and m[7] in (64,192) and
                _f64(m,61) in (0.,.015,.016,.031,.032,.047), "The Mirror has an unknown state or owner")
        mask = bytearray(m)
        _mask(mask, ((7,1),(40,4),(61,8),(125,8),(159,2),(167,2),(610+shift,2),(1017+2*qty+shift,4)))
        mirror_form = sha256(mask).hexdigest()
        idle_mirror = count == 3 and mirror_form == IDLE_MIRROR
        require(mirror_form in mirror_hashes or idle_mirror, "Unknown complete two-direction Mirror record")
    return expected, times, idle_mirror
