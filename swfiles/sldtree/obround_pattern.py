# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read the direction edge, feature seeds and datum of a patterned obround Pocket."""
from hashlib import sha256
from math import dist, isclose, isfinite
from struct import pack, unpack_from

from ..native_grid_labels import _wide
from .obround_pocket_support import _declaration, _face_owner


# SOLIDWORKS registers another set of classes when a Mirror follows the pattern.
# The section from the feature selection list to moDisplayDim_c includes its modeling options.
_PATTERN_OPTIONS = (
    "942dc536c245e18fd4ac1e33d51d23cd57194c1c6ce07f9a14837cb8b1a6f0ab",
    "53f8c08565bcf9677ca82bb0eca5418243645917a20713148d96965ebf948eed",
)
_MIRROR_OPTIONS = "458fabc76045e5430d503757cf1e7955dac44a0242a2bc71741c80f8bd1bc220"
_MIRROR_DATUM = {
    (3, 2): (0, 1, 0),
    (4, 1): (1, 0, 0),
}


def _direction(raw, height, stamp, mirrored, *, upper=((.020,.005),(0.,.005))):
    edge_class = _declaration("moCompEdge_c")
    if raw.count(edge_class) != 1 or raw.count(_declaration("moDisplayDim_c")) != 1:
        return False
    edge = raw.index(edge_class)
    display = raw.index(_declaration("moDisplayDim_c"))
    start = display-268
    if start < 0 or edge+430 > len(raw):
        return False
    if sha256(raw[start:display]).hexdigest() != _PATTERN_OPTIONS[mirrored]:
        return False
    tag, count, seed = unpack_from("<3H",raw,start)
    if (tag,count,seed) != ((0x8055,1,0x180) if mirrored else (0x8054,1,0x17c)):
        return False
    shift = 4 if mirrored else 0
    for at, surface, segment in ((144,0x8108,1),(168,0x80ff,3),(188,0x80ff,2),(208,0x80ff,4)):
        if unpack_from("<4H3I",raw,edge+at) != (surface+shift,0,0x8101+shift,0x104+shift,35,stamp,segment):
            return False
    # The physical line reference includes length, start XYZ and its native signed direction.
    length, x, y, z, dx, dy, dz = unpack_from("<7d",raw,edge+374)
    first,last = upper
    span=dist(first,last)
    if span <= 0:
        return False
    direction=tuple((b-a)/span for a,b in zip(first,last))
    return dist((length,x,y,z,dx,dy,dz),(span,*first,height,*direction,0)) < 1e-12


def _mirror_settings(raw):
    if len(raw) not in (1177, 1179) or unpack_from("<I", raw, 8)[0] != 52:
        return None
    tag, count = unpack_from("<HH", raw, 568)
    if tag != 0x8055 or count not in (1, 2) or len(raw) != 1175 + 2*count:
        return None
    handles = unpack_from("<" + "H"*count, raw, 572)
    ids = {(0x1ae,): (51,), (0x180, 0x1ae): (44, 51)}.get(handles)
    if ids is None:
        return None
    # Normalize the known selection vector to compare the fixed options from
    # four independently reopened native Mirrors. Keep the actual owner order.
    fixed = raw[:570] + pack("<HH", 1, 0x1ae) + raw[572+2*count:]
    plane = unpack_from("<H", fixed, 889)[0]
    datum = _MIRROR_DATUM.get((plane, unpack_from("<H", fixed, 899)[0]))
    flag = fixed[584]
    frozen = (fixed[453:502]+fixed[506:584]+fixed[585:889]+fixed[891:899]+
              fixed[901:911]+fixed[915:963])
    # These are the datum's display extents from the preceding rebuild. A real
    # edit to the outline changes their size, while the plane reference and
    # the independently stored origin and normal still select the same plane.
    u, neg_u, v, neg_v, *plane_frame = unpack_from("<10d", fixed, 963)
    if (datum is None or not all(isfinite(x) and x>0 for x in (u,v)) or (u,v) != (-neg_u,-neg_v)
            or tuple(plane_frame) != (0,0,0,*datum) or sha256(frozen).hexdigest() != _MIRROR_OPTIONS
            or (ids, flag, plane) not in (((51,),1,3), ((44,51),1,3), ((51,),2,3), ((51,),1,4))):
        return None
    return ids, flag == 2, plane, datum


def annotate(tree, history, names):
    features = [f for f in tree["features"] if f.get("kind") != "plane"]
    types = [f.get("type") for f in features]
    prefix = ["ProfileFeature","Extrusion","ProfileFeature","Cut","LPattern"]
    if tree.get("errors") or types not in (prefix, prefix+["MirrorPattern"]):
        return False
    stock, pad, circle, pocket, pattern = features[:5]
    mirrored = len(features) == 6
    rows = {r.object_id:r for r in names if r.object_id is not None}
    ids = (26,35,36,44,51,52)[:len(features)]
    if (any(i not in rows or f["name"] != rows[i].value for i,f in zip(ids,features))
            or any(f.get("suppressed") for f in features)
            or not stock.get("sketch",{}).get("native_obround_drivers")
            or circle.get("sketch",{}).get("native_pad_top_support") != pad["name"]
            or pattern.get("parents") != [pocket["name"],pad["name"]]
            or pattern.get("D1TotalInstances") != 2 or pattern.get("D2TotalInstances") != 1):
        return False
    pitch = pattern.get("D1Spacing",0)
    dimensions = {r["name"]:r.get("system_value") for r in pattern.get("dimensions",())}
    if (not 0 < pitch or dimensions.get("D1@"+pattern["name"]) != 2
            or not isclose(dimensions.get("D3@"+pattern["name"],0)*1000,pitch,abs_tol=1e-8,rel_tol=0)):
        return False
    pat = rows[51]
    if history[pat.offset-12:pat.offset] != b"moLPattern_c":
        return False
    height = pad["depth"]/1000
    shift = 8 if mirrored else 4
    try:
        from .obround_outline import stock_outline
        outline = stock_outline(history[rows[26].offset:rows[35].offset])
        stamp = _face_owner(history[rows[36].offset:rows[44].offset],height,shift,cap_origin=outline[5])
    except (ValueError,IndexError):
        return False
    start = pat.offset+2+len(_wide(pat.value))
    end = rows[52].offset-23 if mirrored else len(history)
    upper=outline[3:5]
    if not _direction(history[start:end],height,stamp,mirrored,upper=upper):
        return False
    pattern.update(kind="native_obround_linear_pattern",source_id=51,
                   upper_edge_mm=[[x*1000,y*1000,height*1000] for x,y in upper])
    pattern.pop("seed_candidates",None)
    if mirrored:
        mirror = features[-1]
        record = rows[52]
        if history[record.offset-17:record.offset] != b"moMirrorPattern_c":
            return True
        settings = _mirror_settings(history[record.offset+2+len(_wide(record.value)):])
        if not settings:
            return True
        selected, geometry, plane_id, axis = settings
        plane = next((f for f in tree["features"] if f.get("kind") == "plane" and
                      plane_id in rows and f["name"] == rows[plane_id].value),None)
        if (not plane or dist(plane["origin"],(0,0,0)) > 1e-9
                or min(dist(plane["rotation"][6:9],n) for n in (axis, tuple(-x for x in axis))) > 1e-9):
            return True
        originals = [rows[owner].value for owner in selected]
        mirror.update(kind="native_obround_pattern_mirror",source_id=52,originals=originals,
                      source_ids=list(selected),plane=plane["name"],plane_id=plane_id,parents=[*originals,plane["name"]],
                      geometry_pattern=geometry)
        mirror.pop("seed_candidates",None)
    return True

