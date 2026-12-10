# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read the bearing's six dimension operands and the selected sketch line of its Revolution."""
from math import dist, isclose, isfinite
import re
from struct import pack, unpack_from

from .archive import read_classes
from .legacy_markers import _curve_fields, _emit_curve, _external_record, _point_coordinates, _record_lists


ENDS = ((0,1),(0,3),(11,5),(14,7),(6,12),(9,15),(7,5),(10,11),(12,8),
        (16,9),(11,9),(5,15),(10,16),(8,13),(15,13),(14,6),(16,12),(10,6))
CONSTRUCTION = (0,1,4,7,9,11)
MIDPOINTS = ((9,17),(7,18),(13,19),(3,20))
SYMMETRIC = ((5,6),(15,12),(9,16),(11,10),(13,8),(7,14))
HORIZONTAL = (1,3,7,9,13,2,5)
VERTICAL = (0,6,10,14,11)
_DRIVERS = ((41,'line',13,1),(45,'point',20,7),(48,'point',11,5),(50,'point',7,5),
            (52,'point',15,13),(70,'line',3,1))


def _near(a,b):
    return isclose(a,b,abs_tol=1e-8,rel_tol=0)


def _geometry(owned):
    groups = _record_lists(owned)
    if len(groups) != 1:
        return
    group, = groups
    if (len(group.points),len(group.curves)) != (21,len(ENDS)):
        return
    points = [_point_coordinates(owned, off) for off in group.points]
    if (points[0] != (0.,0.,0.) or not _external_record(owned,group.points[2])
            or owned[group.points[2]:group.points[3]].count("Point1@Origin".encode("utf-16le")) != 1):
        return
    segments = []
    for i, (off,pair) in enumerate(zip(group.curves,ENDS,strict=True)):
        at = _curve_fields(owned,off)
        if at is None or unpack_from("<HH",owned,at) != pair:
            return
        segment, error = _emit_curve(owned,off,points)
        if (not segment or error or segment["kind"] != "line"
                or segment["construction"] != (i in CONSTRUCTION)):
            return
        segments.append({**segment, "index":i})
    for line, mid in MIDPOINTS:
        if points[mid] is None:
            return
        a,b = (points[i] for i in ENDS[line])
        if not all(_near((x+y)/2,z) for x,y,z in zip(a,b,points[mid])):
            return
    return group, points, segments


def _relations(owned, start, stop, point, line):
    expected = [(5,(line,0)),(4,(line,1)),(4,(line,3)),(5,(line,6)),(4,(line,7)),
                (5,(line,10)),(4,(line,9)),(5,(line,14)),(4,(line,13)),
                (4,(line,2)),(4,(line,5)),(5,(line,11)),
                (9,(point,2),(point,0)),(9,(line,0),(point,20)),(9,(line,0),(point,18)),
                (9,(point,17),(line,0)),(12,(line,9),(point,17)),(12,(line,7),(point,18)),
                (9,(point,19),(line,0)),(12,(line,13),(point,19)),(12,(line,3),(point,20))]
    expected.extend((11,(point,a),(point,b),(line,0)) for a,b in SYMMETRIC)
    marker = pack("<IHI",2,0,0xfffe)
    fields = [start+m.start() for m in re.finditer(re.escape(marker), owned[start:stop])]
    if len(fields) != len(expected):
        return False
    for offset,(code,*pairs) in zip(fields,expected,strict=True):
        operand_start = offset + len(marker)
        if (unpack_from("<I", owned, offset-4)[0] != code or
                any(unpack_from("<HHii", owned, operand_start+12*i) != (*pair,-1,0)
                    for i,pair in enumerate(pairs)) or
                owned[operand_start+12*len(pairs):operand_start+12*len(pairs)+8] != bytes(8)):
            return False
    return True


def _axis(data, start, version, profile, points, line_token):
    fields = [(at,k) for at,k in read_classes(data[start:]) if k in ("moLineRef_w","moRevEndSpec_c")]
    if len(fields)!=2 or [k for at,k in fields] != ["moLineRef_w","moRevEndSpec_c"]:
        return
    ref, end = (start+at for at,k in fields)
    owner_at, vector_at = (88,168) if version == 11000 else (104,196)
    if end-ref != vector_at+57 or data[end-1] != 0:
        return
    owner, creation = unpack_from("<II", data, ref+owner_at)
    if (owner != 24 or not creation or
            unpack_from("<HHii",data,ref+owner_at+8)!=(line_token,1,-1,0)):
        return
    length,*rest = unpack_from("<7d",data,ref+vector_at)
    origin, direction = [v*1000 for v in rest[:3]],rest[3:]
    a,b = points[0],points[3]
    if (not all(isfinite(v) for v in (length,*rest)) or length <= 0 or
            not _near(length*1000,dist(a,b)) or dist(a,origin)>1e-8 or
            any(not _near((y-x)/(length*1000),delta) for x,y,delta in zip(a,b,direction))):
        return
    return dict(profile=profile,profile_id=24,entity_index=1,origin=origin,direction=direction,length_mm=length*1000)


def annotate(tree, data, names, scalars, version):
    if version not in (11000,17000):
        return
    features = [f for f in tree["features"] if f.get("kind")!="plane"]
    if len(features)!=2:
        return
    profile, turn = features
    if (profile["type"],turn["type"],profile["parents"],turn["parents"]) != (
            "ProfileFeature","Revolution",["Top Plane"],[profile["name"]]):
        return
    owners = [n for n in names if n.object_id in (24,75)]
    if [n.value for n in owners] != [profile["name"],turn["name"]]:
        return
    start,end = (n.offset for n in owners)
    owned=data[start:end]
    parsed=_geometry(owned)
    if parsed is None:
        return
    group,points,segments = parsed
    live = [s for s in scalars if start<s.offset<end and unpack_from("<H",data,s.offset+37)[0]==0]
    if [s.object_id for s in live] != [row[0] for row in _DRIVERS]:
        return
    pt, line = (unpack_from("<H",data,live[i].offset+43)[0] for i in (1,0))
    if not (0x8000 <= pt < 0xffff and 0x8000 <= line < 0xffff and pt!=line):
        return
    scalar_names = {n.offset:n.value for n in names}
    labels = [scalar_names[s.name_offset] for s in live]
    dimensions = {d["name"]:d for d in profile.get("dimensions",())}
    if len(set(labels))!=6 or dimensions.keys() != {label+"@"+profile["name"] for label in labels}:
        return
    for s,(_,kind,a,b) in zip(live,_DRIVERS,strict=True):
        t = line if kind=="line" else pt
        if (data[s.offset+31:s.offset+43] != pack("<III",1,2,0) or any(
                unpack_from("<HHii",data,s.offset+43+off) != (t,handle,-1,0) for off,handle in ((0,a),(12,b)))):
            return
        first,second=(points[ENDS[v][0]] for v in (a,b)) if kind=="line" else (points[a],points[b])
        size=abs(first[1]-second[1]) if kind=="line" else dist(first,second)
        if not _near(s.value*1000,size):
            return
    limit=[pos for pos,k in read_classes(owned) if k=="moDisplayDistanceDim_c"]
    if len(limit)!=1 or not _relations(owned,live[-1].offset-start+70,limit[0],pt,line):
        return
    axis=_axis(data,end,version,profile["name"],points,line)
    existing_axis = turn.get("revolution_axis")
    if not axis or (existing_axis and any(existing_axis.get(k) != value for k,value in axis.items())):
        return
    if not existing_axis:
        turn["revolution_axis"] = axis
    sketch=profile["sketch"]
    sketch["segments"]=segments
    sketch["native_bearing_profile"]={"midpoints":{str(p):points[p] for l,p in MIDPOINTS},
                                     "drivers":[(label,s.value*1000) for label,s in zip(labels,live)]}
    for label,s in zip(labels,live):
        dimensions[label+"@"+profile["name"]].update(system_value=s.value,driving=True,native_parameter_id=s.object_id)
    resolved={f"framed-line at {start+off}: {role} point record {i} at {start+group.points[i]} is unread"
              for off,pair in zip(group.curves,ENDS) for role,i in zip(("start","end"),pair)}
    tree["errors"][:]=[e for e in tree["errors"] if not (e.get("where")==profile["name"] and e.get("error") in resolved)]

