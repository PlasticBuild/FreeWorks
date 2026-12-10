# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read the two-loop, three-driver square tube profile from its selected native configuration."""
from math import isclose
import re
from struct import pack, unpack_from

from .archive import read_classes
from .legacy_markers import _curve_fields, _emit_curve, _external_record, _point_coordinates, _record_lists


_ENDS = ((4,5), (0,3), (0,2), (2,1), (3,1), (5,7), (8,7), (4,8))
_OFFSETS = ((1,0), (4,5), (3,6), (2,7))
_AXES = ((5,2), (4,1), (5,4), (4,3))


def _geometry(owned):
    groups = _record_lists(owned)
    if len(groups) != 1 or (len(groups[0].points),len(groups[0].curves)) != (9,8):
        return
    group = groups[0]
    points = [_point_coordinates(owned,off) for off in group.points]
    if (points[0] != (0.,0.,0.) or [i for i,p in enumerate(points) if p is None] != [6]
            or not _external_record(owned,group.points[6])
            or owned[group.points[6]:group.points[7]].count("Point1@Origin".encode("utf-16le")) != 1):
        return
    segments = []
    for index,(off,expected) in enumerate(zip(group.curves,_ENDS)):
        at = _curve_fields(owned,off)
        if at is None or unpack_from("<2H",owned,at) != expected:
            return
        segment,error = _emit_curve(owned,off,points)
        if error or not segment or segment["construction"] or segment["kind"] != "line":
            return
        segments.append({**segment,"index":index})
    return group,points,segments


def _relations(owned, start, stop, legacy, point, line):
    # 2016 wrote two fewer bytes before the relation type and two more after
    # its owner. Each native reference then has a class, slot and sentinel.
    prefix = pack("<i",-1)+bytes(14 if legacy else 16)
    frame = re.escape(prefix)+b"(.{4})"+re.escape(pack("<I",2)+bytes(4 if legacy else 2))
    rows = list(re.finditer(frame,owned[start:stop],re.DOTALL))
    kinds = [unpack_from("<I",r[1])[0] for r in rows]
    if kinds != [5,4,5,4,9,47,47,47,47]:
        return False
    if [b.start()-a.start() for a,b in zip(rows,rows[1:])] != [54,54,54,56,106,106,106,106]:
        return False
    for i,row in enumerate(rows):
        kind = kinds[i]
        at = start+row.end()
        flag = 0 if kind == 47 else 0xfffe
        if not owned.startswith(pack("<I",flag),at):
            return False
        if i < 4:
            handles = (_AXES[i][1],)
        elif i == 4:
            handles = (6,0)
        else:
            handles = _OFFSETS[i-5]
        for j,handle in enumerate(handles):
            operand = pack("<2Hii",point if kind == 9 else line,handle,-1,0)
            if not owned.startswith(operand,at+4+12*j):
                return False
    return True


def _drivers(owned,start,names,scalars,version):
    classes = dict((name,at) for at,name in read_classes(owned))
    keys = ("sgPntPntDist","sgSkOffsetDim","sgPGMLoopOffsetData_c","sgPGMLoopOffsetEdgeData_c","moDisplayDistanceDim_c")
    if not all(key in classes for key in keys):
        return
    slots = [s for s in scalars if start < s.offset < start+len(owned)]
    if [s.object_id for s in slots] != [24,25,26,27,29,30,31,32,28]:
        return
    legacy = version == 9000
    state = 35 if legacy else 37
    if any(s.offset-start+73 > len(owned) for s in slots):
        return
    live = [s for s in slots if unpack_from("<H",owned,s.offset-start+state)[0] == 0]
    if [s.object_id for s in live] != [30,32,28]:
        return
    name_at = {n.offset:n.value for n in names}
    if [name_at.get(s.name_offset) for s in live] != ["D2","D3","D1"]:
        return
    point,line = (0x80ec,0x80fc) if legacy else (0x80ae,0x80be)
    for driver,ids in zip(live[:2],((0,2),(2,1))):
        pos = driver.offset-start+43
        if (not classes["sgPntPntDist"] < pos < classes["sgSkOffsetDim"]
                or [unpack_from("<2Hii",owned,pos+12*i) for i in range(2)]
                != [(point,handle,-1,0) for handle in ids]
                or owned[pos+24:pos+30]!=pack("<3H",1,1,1)):
            return
    offset = live[-1]
    pos = offset.offset-start+(29 if legacy else 31)
    # One live sketch offset dimension drives a complete loop of four edges.
    prefix = pack("<II",47,2)+bytes(8 if legacy else 6)+pack("<HH",1,4)
    if not classes["sgSkOffsetDim"] < pos < classes["moDisplayDistanceDim_c"] or not owned.startswith(prefix,pos):
        return
    loop = classes["sgPGMLoopOffsetData_c"]+6+len("sgPGMLoopOffsetData_c")
    edge = classes["sgPGMLoopOffsetEdgeData_c"]+6+len("sgPGMLoopOffsetEdgeData_c")
    if (edge+32 > len(owned) or owned[loop:loop+10] != pack("<IIH",1,4,4)
            or not isclose(unpack_from("<d",owned,edge+24)[0],-offset.value,abs_tol=1e-14,rel_tol=0)
            or not _relations(owned,pos+len(prefix),classes["moDisplayDistanceDim_c"],legacy,point,line)):
        return
    return {name_at[s.name_offset]:s.value*1000 for s in live}


def annotate(tree,data,names,scalars,version):
    if version not in (9000,17000):
        return
    parts = [f for f in tree["features"] if f.get("kind") != "plane"]
    if len(parts)!=2:
        return
    feature,pad=parts
    if (feature.get("type"),pad.get("type"),feature["parents"],pad["parents"]) != (
            "ProfileFeature","Extrusion",["Right Plane"],[feature["name"]]):
        return
    owners = [n for n in names if n.object_id in (23,38)]
    if [n.value for n in owners] != [feature["name"],pad["name"]]:
        return
    start,end = (n.offset for n in owners)
    owned = data[start:end]
    parsed = _geometry(owned)
    dims = _drivers(owned,start,names,scalars,version)
    if not parsed or not dims:
        return
    group,points,segments = parsed
    wall,height,width = (dims[k] for k in ("D1","D2","D3"))
    corners = ((0.,0.),(width,height),(0.,height),(width,0.),(wall,wall),(width-wall,wall),
               None,(width-wall,height-wall),(wall,height-wall))
    if not (0 < wall*2 < min(width,height)) or any(
            not isclose(axis,expected,abs_tol=1e-8,rel_tol=0)
            for xyz,corner in zip(points,corners) if corner for axis,expected in zip(xyz,corner)):
        return
    sketch = feature["sketch"]
    if {row["name"] for row in sketch.get("dimensions",())} != {k+"@"+feature["name"] for k in dims}:
        return
    if sketch.get("segments") != segments or sketch.get("relations"):
        return
    sketch["native_tube_profile"] = dict(endpoints=[list(x) for x in _ENDS],anchor=0,dimensions=dims,
        distance_points={"D2":[0,2],"D3":[2,1]},offset_pairs=[list(x) for x in _OFFSETS],
        horizontal=[1,3],vertical=[2,4])
    sketch["native_plane_support"] = feature["parents"][0]
    for row in sketch["dimensions"]:
        label = row["name"].split("@",1)[0]
        row.update(system_value=dims[label]/1000,driving=True,object_id={"D1":28,"D2":30,"D3":32}[label])
        if label == "D1":
            row.update(measure="Offset",edge_pairs=[list(pair) for pair in _OFFSETS])
        else:
            row.update(measure="Distance",point_ids=list((0,2) if label=="D2" else (2,1)))
    sketch["points"] = [{"index":i,"at":list(p)} for i,p in enumerate(points) if p is not None]
    # A second legacy decoder may report unread point slots for these same
    # curves. Retire only diagnostics whose exact two native offsets we recovered.
    resolved = {f"framed-line at {start+off}: {role} point record {idx} at {start+group.points[idx]} is unread"
                for off,pair in zip(group.curves,_ENDS) for role,idx in zip(("start","end"),pair)}
    tree["errors"] = [d for d in tree.get("errors",()) if not (
        d.get("where")==feature["name"] and d.get("error") in resolved)]
    # On a non-active 2024 configuration the same blind boss can have a leading
    # status word of one. The inline join opcode, type and feature ID still match.
    if version == 17000 and pad.get("end") == "blind" and not pad.get("suppressed"):
        from .operations import _name_trailer
        trailer = _name_trailer(data, owners[1])
        kind = b"moExtrusion_c"
        declaration = pack("<HHH", 0xffff, 1, len(kind)) + kind
        header = pack("<IHBBII", 1, 0x0140, 0, 0xc0, 38, 0) + b"\xff\xfe\xff\0"
        if (trailer is not None and data[end-len(declaration):end] == declaration
                and data.startswith(header, trailer)):
            pad["operation"] = "join"
            tree["errors"] = [d for d in tree["errors"] if d != {
                "where": f"operation feature {end}", "error": "operation has no supported native witness"}]
