# SPDX-License-Identifier: LGPL-2.1-or-later
"""Hydrate the optional model box and verify the native Front/Top/Right views on a zero-body sketch."""
from hashlib import sha256
from math import hypot
from struct import pack, unpack_from

from .native_body_position import HEADER, HISTORY, LIGHTWEIGHT, require


def prepare_empty_sketch_views(streams, owners, display):
    # Before the first native sketch rebuild, the three planes retain the
    # SOLIDWORKS template view rectangles. An idle Save3 may already have
    # added the physical model box to Header2 independently of those views.
    header = streams[HEADER]
    require(header == streams["Header2"] and
            sha256(header[-80:]).hexdigest() == "38a8e149c5ff3bd3d5d047e9dec6554b9d5fc9b3eea18d426e649b179fb85c1b",
            "Unexpected sketch model-header footer")
    if header[-84:-80] == bytes(4) and header[-112:-104] == bytes(8) and header[-104:-100] == pack("<I",4):
        require(unpack_from("<10d", display, 8) == (0.,0.,0.,-1.,-1.,-1.,1.,1.,1.,-2.),
                "Unexpected unmaterialized global sketch display bounds")
        display[8:88] = streams[LIGHTWEIGHT][4:84]
        header = header[:-84] + pack("<I", 1) + streams[LIGHTWEIGHT][4:84] + header[-80:]
        streams = {**streams, HEADER: header, "Header2": header}
    require(header[-164:-160] == pack("<I", 1), "Unexpected sketch model-box ownership")

    width, height = .08899, .05500000000000001
    at = owners["Front Plane"].offset
    if unpack_from("<3d", streams[HISTORY], at+287) != (-width, height, 0.):
        return streams, None
    original = []
    for u, v, corner_u, corner_v in ((0,1,-1,1), (0,2,-1,-1), (2,1,1,1)):
        hi, lo, corner = [0.]*3, [0.]*3, [0.]*3
        hi[u], hi[v] = width, height
        lo[u], lo[v] = -width, -height
        corner[u], corner[v] = width*corner_u, height*corner_v
        original.append(((0.,0.,0.,*hi,*lo,hypot(width,height)), (width,-width,height,-height), tuple(corner)))
    return streams, original

