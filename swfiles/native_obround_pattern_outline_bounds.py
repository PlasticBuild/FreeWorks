# SPDX-License-Identifier: LGPL-2.1-or-later
"""The SOLIDWORKS model bounds and datum display extents of a two-line/two-arc Pad."""
from math import atan2, dist, hypot, pi, tau

from .native_body_position import CONFIG, HEADER, LIGHTWEIGHT, require
from .native_formed_recipient_metadata import (
    DISPLAY_STAMP, HEADER_BOX_FROM_END, HEADER_BOX_PREFIX, HEADER_BOX_SUFFIX, HEADER_CLASS, PLANE, VIEW_CLASS)
from .native_patterned_cut_depth_bounds import patch_box


def boxes(points, height):
    extreme = [points[i] for i in (0,1,3,4)]
    for begin, end, center in ((1,3,2),(4,0,5)):
        cx, cy = points[center]
        a, b = points[begin], points[end]
        first = atan2(a[1]-cy,a[0]-cx)
        sweep = (atan2(b[1]-cy,b[0]-cx)-first) % tau
        radius = dist((cx,cy),a)
        for angle, dx, dy in ((0.,1,0),(pi/2,0,1),(pi,-1,0),(3*pi/2,0,-1)):
            if (angle-first) % tau <= sweep:
                extreme.append((cx+radius*dx,cy+radius*dy))
    x,y = zip(*extreme)
    lo, hi = (min(x),min(y),0.),(max(x),max(y),height)
    mid = tuple((a+b)/2 for a,b in zip(lo,hi))
    half = tuple(b-m for b,m in zip(hi,mid))
    def box(axes, padded):
        m = tuple(v if i in axes else 0. for i,v in enumerate(mid))
        h = tuple((v+v*.1 if padded else v) if i in axes else 0. for i,v in enumerate(half))
        low = tuple(c-d for c,d in zip(m,h))
        high = tuple(c+d for c,d in zip(m,h))
        return (*m,*high,*low,hypot(*h))
    hx,hy,hz=(h+h*.1 for h in half)
    return (box((0,1,2),False),box((0,1),True),box((0,2),True),box((1,2),True),
            (hx,-hx,hy,-hy),(hx,-hx,hz,-hz),(hz,-hz,hy,-hy))


def rewrite_boxes(streams, old, new, height):
    config, header, light = (streams[k] for k in (CONFIG,HEADER,LIGHTWEIGHT))
    c = config.index(PLANE)+52
    h = len(header)-HEADER_BOX_FROM_END
    require(config.count(PLANE)==1 and config[c-8:c]==bytes(7)+b"\x01" and header==streams["Header2"]
            and header.startswith(HEADER_CLASS) and header[h-len(HEADER_BOX_PREFIX):h]==HEADER_BOX_PREFIX
            and header[h+80:].startswith(HEADER_BOX_SUFFIX) and len(light)==1437 and light.startswith(VIEW_CLASS,92)
            and streams[DISPLAY_STAMP][:4]==light[:4]==streams["ModelStamps"][4:8]
            and light[4:84]==header[h:h+80]==config[c:c+80], "Different native stock model or view bounds")
    before,after=boxes(old,height),boxes(new,height)
    config,header,light=map(bytearray,(config,header,light))
    for payload,offset in ((config,c),(header,h),(light,4)):
        patch_box(payload,offset,before[0],after[0])
    for i,offset in enumerate((341,735,1133,545,939,1337),1):
        patch_box(light,offset,before[i],after[i])
    return {CONFIG:bytes(config),HEADER:bytes(header),"Header2":bytes(header),LIGHTWEIGHT:bytes(light)}
