# SPDX-License-Identifier: LGPL-2.1-or-later
"""Depth records in the measured SOLIDWORKS-saved 2022-format cylinder."""

from struct import pack, unpack_from

from . import native_cylinder_2023_records as r
from . import native_cylinder_2023_return_records as shared


DECLARATIONS = dict(zip((5823, 7286, 9389, 10794, 10835, 12727), r.DECLARATIONS.values(), strict=True))
CAP_POINTS = (3146, 3158, 3194, 3218, *range(3230, 4383, 24), *range(7482, 8503, 12))
SIZES = {r.CONFIG: 24552, r.HEADER: 2669, "Header2": 2669, r.LIGHT: 1437, r.DISPLAY: 16122,
         r.PMI: 12288, "Contents/CMgr": 2401, "Contents/Definition": 1129}


def history_depth(payload):
    r.require(len(payload) == 12784 and unpack_from("<IH", payload) == (110, 19),
              "Unexpected 15000 retained history framing")
    for at, name in DECLARATIONS.items():
        r.require(payload.startswith(pack("<3H", 0xFFFF, 1, len(name)) + name, at),
                  f"Unexpected 15000 history declaration at {at}")
    r.require(payload[10811:10835] == pack("<HI18x", 0, 1), "Expected one forward blind Pad end")
    for offset, label, identity in ((5847, "Sketch1", 26), (9408, "Boss-Extrude1", 33)):
        name = b"\x04\x80\xff\xfe\xff" + bytes((len(label),)) + label.encode("utf-16le")
        r.require(payload.startswith(name, offset) and unpack_from("<I", payload, offset + len(name) + 8)[0] == identity,
                  f"Unexpected returned feature owner {label}")
    for offset, identity in ((7036, 27), (11618, 28)):
        r.require(payload.startswith(b"\x04\x80\xff\xfe\xff\x02D\x001\x00", offset - 32)
                  and unpack_from("<I", payload, offset + 11)[0] == identity, f"Unexpected returned scalar owner at {offset}")
    r.require(payload[6985:7004] == b"moLengthParameter_c"
              and payload[7066:7074] == bytes.fromhex("00 03 00 00 00 02 00 00")
              and tuple(payload[at] for at in (6845, 6847, 7065, 8214, 8884)) == (4, 2, 0, 4, 2)
              and unpack_from("<d", payload, 7036)[0] == r.RADIUS, "Expected the original driving radial D1")
    depth = unpack_from("<d", payload, 11618)[0]
    r.require(.010 <= depth <= .025 and all(r.near(unpack_from("<d", payload, at)[0], .0085)
                                            for at in (10462, 10676)),
              "Unsupported 15000 blind Pad depth or inherited annotation placement")
    return depth


def qualify(data):
    shared.qualify_envelope(data, 15000, SIZES)
    r.require(data[r.HEADER][-44:] == pack("<3iI28x", -1, -1, -1, 2),
              "Unrecognized 2022 model header tail")
    return history_depth(data[r.HISTORY])


def replacements(data, before, after):
    history = r.scaled(data[r.HISTORY], before, after, (
        (1, (11618, 11689, 12177, 12201)), (-1, (12015, 12039)),
        (.5, (4301, 4871)), (-.05, (4060,)), (1.05, (4630,)), (.55, (4254, 4808)), (-.55, (4262, 4816))))
    display = shared.retarget_display(data[r.DISPLAY], before, after, (8, 6800, 15219), (
        (1, (7036, 10382, 10406, 10430)), (.55, (15779, 16013)), (-.55, (15787, 16021))), CAP_POINTS)
    return shared.with_geometry(data, before, after, history, display)
