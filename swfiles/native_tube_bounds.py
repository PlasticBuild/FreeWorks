# SPDX-License-Identifier: LGPL-2.1-or-later
"""Update model and three projected datum bounds in the selected tube configuration."""
from math import hypot, isfinite, sqrt
from struct import pack

from .native_body_position import require
from .native_formed_recipient_metadata import HEADER_BOX_PREFIX, HEADER_BOX_SUFFIX, HEADER_CLASS, PLANE, VIEW_CLASS
from .native_patterned_cut_depth_bounds import patch_box
from .sldtree.archive import read_classes


def _boxes(dimensions):
    wall, height, width, length = (n / 1000 for n in dimensions)
    require(all(isfinite(n) and n > 0 for n in (wall, height, width, length)) and
            2 * wall < min(width, height), "Unsupported configured tube dimensions")
    center = (length/2, height/2, -width/2)
    tight = (*center, length, height, 0., 0., 0., -width, hypot(*center))
    margin = tuple(abs(v) + abs(v)*.1 for v in center)
    views = []
    for normal in (2, 1, 0):
        lo = tuple(v-span if axis != normal else 0. for axis, (v, span) in enumerate(zip(center, margin)))
        hi = tuple(v+span if axis != normal else 0. for axis, (v, span) in enumerate(zip(center, margin)))
        midpoint = tuple((a+b)/2 for a,b in zip(lo,hi))
        x, y, z = ((b-a)/2 for a, b in zip(lo, hi))
        radius = sqrt(x*x + y*y + z*z)
        views.append((*midpoint, *hi, *lo, radius))
    x,y,z = margin
    return (tight, *views, (x,-x,y,-y), (x,-x,z,-z), (z,-z,y,-y))


def _header_box(header, legacy, selected=True):
    at = len(header) - (80 if legacy else 160)
    # An inactive 2024 slot retains its loaded footer after visiting it.
    # A never-activated slot has the same class fields and a zero load flag.
    footers = (HEADER_BOX_SUFFIX,) if selected else (HEADER_BOX_SUFFIX, b"\xff"*12 + bytes(4))
    require(header.startswith(HEADER_CLASS) and header[at-len(HEADER_BOX_PREFIX):at] == HEADER_BOX_PREFIX
            and (legacy or header.startswith(footers, at+80)),
            "Unrecognized tube model header")
    return at


def _older_bounds(streams, slot, legacy, member):
    active = streams["Header2"]
    at = _header_box(active,legacy)
    if member == active[at:at+80]:
        return True
    for key, light in streams.items():
        if key == f"Contents/Config-{slot}-LWDATA" or not key.endswith("-LWDATA"):
            continue
        cfg = streams.get(key[:-7], b"")
        if cfg.count(PLANE) == 1 and light.startswith(VIEW_CLASS,92):
            at = cfg.index(PLANE)+52
            if cfg[at:at+80] == member == light[4:84]:
                return True
    return False


def rewrite_bounds(streams, slot, before, after, active_slot):
    """Return changed expanded members; keep inactive historical header bounds distinct."""
    config_key = f"Contents/Config-{slot}"
    light_key = config_key+"-LWDATA"
    model_key = config_key+"-ModelHeader"
    selected = slot == active_slot
    legacy = not any(key.endswith("-ModelHeader") for key in streams)
    old, new = _boxes(before), _boxes(after)
    cfg, lw = streams[config_key], streams[light_key]
    require(len(lw) == (1417 if legacy else 1437) and lw.startswith(VIEW_CLASS,92) and cfg.count(PLANE)==1,
            "Unrecognized tube lightweight or plane records")
    box = cfg.index(PLANE)+52
    stored = cfg[box:box+80]
    require(cfg[box-8:box] == bytes(7)+b"\x01" and stored == lw[4:84], "Tube configuration and lightweight bounds disagree")
    config, light = bytearray(cfg), bytearray(lw)
    patch_box(config, box, old[0], new[0])
    patch_box(light, 4, old[0], new[0])
    bias = 12 if legacy else 0
    for i, offset in enumerate((341,735,1133,545,939,1337), 1):
        patch_box(light, offset-bias, old[i], new[i])
    result = {config_key:config, light_key:light}

    # An inactive configuration may still carry the model header of an older
    # activation, even when its local solid and lightweight bounds are current.
    # Only a header carrying the selected model's own bounds follows this edit.
    if legacy:
        nodes = [pos for pos,k in read_classes(cfg) if k=="moNodeName_c"]
        require(len(nodes)==1 and cfg.count(HEADER_CLASS)==1, "Missing 2016 tube configuration header")
        at = nodes[0]-88
        require(cfg[at-16:at] == b"\x08\x80"+bytes(10)+b"\x01\0\0\0"
                and cfg[at+80:nodes[0]] == pack("<II",0,9000), "Unrecognized embedded 2016 tube header")
        member = cfg[at:at+80]
        require(member==stored or not selected and _older_bounds(streams,slot,legacy,member),
                "The embedded tube header differs from its recorded material")
        if member==stored:
            patch_box(config, at, old[0], new[0])

    if not legacy or selected:
        header = streams["Header2" if legacy else model_key]
        at = _header_box(header,legacy,selected)
        member = header[at:at+80]
        require((not selected or header==streams["Header2"]) and
                (member==stored or not selected and _older_bounds(streams,slot,legacy,member)),
                "The tube model headers disagree with their recorded material")
        if member==stored:
            updated = bytearray(header)
            patch_box(updated,at,old[0],new[0])
            if not legacy:
                result[model_key] = updated
            if selected:
                result["Header2"] = updated
    return {key:bytes(value) for key,value in result.items() if value!=streams[key]}
