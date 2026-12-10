# SPDX-License-Identifier: LGPL-2.1-or-later
"""Recover the two circle drivers and their actual supporting geometry in a stepped round part."""
from math import dist, isclose
from struct import error as StructError, pack, unpack_from

from ..native_body_position import require
from .archive import read_classes
from .legacy_markers import _curve_fields, _external_record, _point_coordinates, _record_lists
from .named_rectangles import handles


def _declaration(name):
    return pack("<3H",65535,1,len(name)) + name


def _circle(data, base, end, feature, scalars, names, version, dim_alias):
    owned=data[base:end]
    sketch=feature["sketch"]
    dim,=sketch["dimensions"]
    arc,=sketch["segments"]
    require(arc["kind"]=="arc" and arc["full_circle"] and not arc["construction"]
            and arc["direction"]==1 and dim["text"].startswith("<MOD-DIAM>"),"Expected a dimensioned circle")
    group,=_record_lists(owned)
    curve,=group.curves
    fields=_curve_fields(owned,curve)
    require(fields is not None, "Missing circular sketch record")
    start,finish=unpack_from("<2H",owned,fields)
    sense,center=unpack_from("<iH",owned,fields+16)
    points=[_point_coordinates(owned,p) for p in group.points]
    require(sense==1 and start==finish and center!=start and points[start] and points[center]
            and dist(points[start],arc["start"])<1e-8 and dist(points[center],arc["center"])<1e-8,
            "The circle does not own its stored center and seam")
    live=[]
    for s in (s for s in scalars if base<s.offset<end):
        name,at=s.name_offset-base,s.offset-base
        prefix=(_declaration(b"sgCircleDim")+bytes(4)+_declaration(b"moLengthParameter_c"),
                pack("<H4xH",dim_alias,dim_alias+2))
        require(owned[:name].endswith(prefix),"Unexpected sketch parameter declaration")
        if version == 9000:
            typ,count,inactive,flags,reserved=unpack_from("<IHHIH",owned,at+29)
            status_ok=(inactive,flags) in ((0,0),(1,0),(1,65536))
            operand=0x8106
        else:
            retired,typ,count,inactive,reserved=unpack_from("<HIHHI",owned,at+29)
            status_ok=(retired,inactive) in ((1,1),(0,1),(0,0))
            operand=0x80c5
        require((typ,count,reserved)==(15,2,0) and status_ok
                and unpack_from("<HHii",owned,at+43)==(operand,0,-1,0),
                "Unrecognized source sketch dimension or operand")
        if not inactive:
            require(owned[at+55:at+65]==pack("<Hii",dim_alias+6,-100481,-1),"Unrecognized circular driver reference")
            live.append((s,names[s.name_offset]))
    (driver,label),=live
    require(dim["name"]==label+"@"+feature["name"] and driver.value>0
            and isclose(1000*driver.value, 2*arc["radius"], abs_tol=1e-8,rel_tol=0),
            "The native diameter does not describe the owned full circle")
    return (label,arc["index"],"Diameter",driver.value*1000), group, center, start


def _relation(owned,kind,operand,version):
    fmt = "<i14x4I" if version == 9000 else "<i16xIIHI"
    signature=pack(fmt,-1,kind,2,0,65534)
    require(owned.count(signature)==1,"Missing the native circle relation")
    pair=handles(owned,owned.index(signature)+len(signature),operand)
    require(pair is not None,"The circle relation has different selected entities")
    return pair


def _selected_rim(partition,owner,generation,height,radius):
    from ..native_body_position import codecs
    from ..native_cylinder_2022_parasolid import split_partition
    from ..native_full_revolve_topology import attributes,reference,walk
    from ..sw2fc import xt
    primary,_=split_partition(partition)
    graph=codecs()[1]["decode"](xt,primary)
    faces={}
    for face,node in graph.nodes.items():
        if node.kind!=14:
            continue
        paths=attributes(graph,face).get("FACE_ID_2001",[])
        if not paths or len(paths[0])<5 or paths[0][1:5]!=[owner,generation,0,1]:
            continue
        surface=graph.nodes[reference(graph,face,"surface")]
        role=paths[0][0]
        if role==40 and surface.kind==50 or role==74 and surface.kind==51:
            require(role not in faces and dist(graph.value(surface,"pvec"),(0,0,height))<1e-12,
                    "Pad side and end cap disagree about their center")
            if role==40:
                require(dist(graph.value(surface,"normal"),(0,0,1))<1e-12,"The selected Pad face is not its top")
            else:
                require(abs(graph.value(surface,"radius")-radius)<1e-12,"The selected Pad wall has a different radius")
            faces[role]={reference(graph,fin,"edge") for loop in walk(graph,reference(graph,face,"loop"),"next")
                         for fin in walk(graph,reference(graph,loop,"fin"),"forward")}
    common,=faces[40]&faces[74]
    rim=graph.nodes[reference(graph,common,"curve")]
    require(rim.kind==31 and abs(graph.value(rim,"radius")-radius)<1e-12
            and dist(graph.value(rim,"centre"),(0,0,height))<1e-12,"The selected edge is not the original upper rim")


def _coincident_planes(tree, data, rows, version):
    """Resolve both stored datum-to-datum constraints against their original principal planes."""
    planes = {rows[f["name"]].object_id: f for f in tree["features"] if f.get("kind") == "plane"}
    custom = sorted((plane for oid, plane in planes.items() if oid > 4),
                    key=lambda plane: rows[plane["name"]].offset)
    if len(custom) != 2:
        return []
    first, second = (rows[plane["name"]].offset for plane in custom)
    scopes = (data[first:second], data[second:])
    classes = {name: offset for offset, name in read_classes(scopes[0])}
    constraint = b"moConstraintCoincPlaneRefplaneData_c"
    start = classes[constraint.decode()]
    selections = (b"moConstraintRefplaneInterfaceData_c", b"moRefPlaneCoincidentGeom_c", b"moPlaneRef_w")
    declared = b"".join(_declaration(key) for key in selections)
    selectors = classes[selections[0].decode()]
    require(scopes[0].startswith(declared, selectors), "Incomplete coincident plane reference")
    alias, = unpack_from("<H", scopes[1], start)
    require(alias in ((0x81ba,) if version == 9000 else (0x817d, 0x818c)),
            "Unrecognized coincident plane reference class")
    compact_selection = pack("<3H", alias+2, alias+4, alias+6)
    selectors2 = selectors - len(_declaration(constraint)) + 2
    require(scopes[1].startswith(compact_selection, selectors2), "Missing second coincident reference")
    results = []
    for plane, scope, body, reference in zip(custom, scopes,
            (start + len(_declaration(constraint)), start + 2),
            (selectors + len(declared), selectors2 + len(compact_selection))):
        head = (0x80ff, 0x8076, 2) if version == 9000 else (0x80be, 0x802b, 2)
        require(unpack_from("<HHI", scope, reference) == head, "Unexpected datum support reference")
        owner, stamp, element, count = unpack_from("<II2xII", scope, reference + (47 if version == 9000 else 87))
        require(owner in (3,4) and stamp > 0 and count == 1 and element == 5-owner,
                "Unknown principal plane selection")
        parent = planes[owner]
        inverse = unpack_from("<9d", scope, body+49)
        rotation = [inverse[3*j+i] for i in range(3) for j in range(3)]
        point_and_normal = unpack_from("<6d", scope, body)
        require(scope[body+48] == 1 and rotation == parent["rotation"]
                and point_and_normal[:3] == unpack_from("<3d", scope, body+121) == (0,0,0)
                and list(point_and_normal[3:]) == rotation[6:9]
                and unpack_from("<d", scope, body+145) == (1.,),
                "The stored transform does not coincide with the selected principal plane")
        results.append((plane, parent))
    return results


def annotate(tree,data,names,scalars,partition,version):
    items=[f for f in tree["features"] if f.get("kind")!="plane"]
    if [f.get("type") for f in items]!=["ProfileFeature","Extrusion","ProfileFeature","Extrusion"]:
        return
    if any(f.get("suppressed") for f in items):
        return
    lower,pad,upper,tip=items
    try:
        rows={n.value:n for n in names if n.object_id is not None}
        lower_row,pad_row,upper_row,tip_row=(rows[f["name"]] for f in items)
        require(lower_row.offset<pad_row.offset<upper_row.offset<tip_row.offset and
                pad["parents"]==[lower["name"]] and tip["parents"]==[upper["name"],pad["name"]]
                and lower.get("parents") and not upper["parents"]
                and all(f["end"]=="blind" and f["operation"]=="join" and not any(f.get(k) for k in
                        ("reverse","both_directions","draft","second_end","thin","start")) for f in (pad,tip)),
                "Unexpected native stepped Pad stack")
        labels={n.offset:n.value for n in names}
        # The first sketch introduces the diameter and length classes. The next
        # parameter uses their archive aliases; SOLIDWORKS can add classes on resave.
        lsc=[s for s in scalars if lower_row.offset<s.offset<pad_row.offset]
        require(len(lsc)==3 and data[:lsc[0].name_offset].endswith(
            _declaration(b"sgCircleDim")+bytes(4)+_declaration(b"moLengthParameter_c")),
            "Missing the driving diameter class declarations")
        dim_alias,=unpack_from("<H",data,lsc[1].name_offset-8)
        require(dim_alias in ((0x8110,) if version==9000 else (0x80cf,0x80d1)),
                "Unknown diameter archive references")
        first,g,center,_=_circle(data,lower_row.offset,pad_row.offset,lower,scalars,labels,version,dim_alias)
        second,ug,_,start=_circle(data,upper_row.offset,tip_row.offset,upper,scalars,labels,version,dim_alias)
        redundant={"where":upper["name"], "error":
                   f"framed-circle at {upper_row.offset+ug.curves[0]}: start point record {start} at {upper_row.offset+ug.points[start]} is unread"}
        # The legacy reader above independently decoded the exact seam, center
        # and full circle that the other record reader flags in these 2024 files.
        if any(err!=redundant for err in tree.get("errors",())):
            return
        low=data[lower_row.offset:pad_row.offset];up=data[upper_row.offset:tip_row.offset]
        external,local=_relation(low,9,0x80fc if version==9000 else 0x80bb,version)
        require(local==center and external<len(g.points) and _external_record(low,g.points[external])
                and low[g.points[external]:(g.points+g.curves)[external+1]].count("Point1@Origin".encode("utf-16le"))==1,
                "The lower center is not attached to the origin")
        require(_relation(up,10,0x8106 if version==9000 else 0x80c5,version)==(1,0),"The upper sketch does not constrain its circle to the selected rim")
        height=pad["depth"]/1000; radius=first[3]/2000
        require(height>0 and 0<second[3]<first[3] and tip["depth"]>0,"Expected a smaller top boss")
        for f,z in ((lower,0.),(upper,pad["depth"])):
            sk=f["sketch"]
            require(sk["segments"][0]["center"]==[0.,0.,0.] and sk["to_model"]["scale"]==1
                    and sk["to_model"]["rotation"]==[1,0,0,0,1,0,0,0,1]
                    and dist(sk["to_model"]["origin"],(0,0,z))<1e-7,"Unrecognized circular sketch frame")
        plane,=lower["parents"]
        require(rows[plane].object_id==2,"Expected the native front reference plane")
        classes=read_classes(up)
        face,=[at for at,name in classes if name=="moFaceRefPlnData_c"]
        edge,=[at for at,name in classes if name=="moEdgeRef_c"]
        fc,ec,repeat=(163,64,403) if version==9000 else (169,104,473)
        cap_frame=unpack_from("<6d",up,face+24)
        require((face+fc,"moCompFace_c") in classes and (edge-ec,"moCompEdge_c") in classes
                and cap_frame==unpack_from("<6d",up,face+repeat) and dist(cap_frame,(0,0,height,0,0,1))<1e-12,
                "The selected cap and sketch frame disagree")
        gen=set()
        if version==9000:
            end_tag,selector,expected_scope,face_at=0x8136,0x813b,0x013a,267
        else:
            end_tag=dim_alias+38
            selector,expected_scope,face_at=end_tag+9,end_tag-0x7ffb,313
        for at,code in ((face+face_at,end_tag),(face+face_at+24,selector),(edge+55,end_tag),(edge+79,selector),
                        (edge+99,selector),(edge+119,selector)):
            tag,zero,reference,scope,owner,stamp,segment=unpack_from("<4H3I",up,at)
            require((tag,zero,reference,owner,segment)==(code,0,end_tag+2,pad_row.object_id,1)
                    and scope==expected_scope
                    and stamp>0,"A sketch attachment belongs to a different Pad face or edge")
            gen.add(stamp)
        generation,=gen
        _selected_rim(partition,pad_row.object_id,generation,height,radius)
        datums=_coincident_planes(tree,data,rows,version)
    except (ValueError,KeyError,IndexError,TypeError,StructError):
        return
    tree["errors"]=[err for err in tree.get("errors",[]) if err!=redundant]
    lower["sketch"].update(native_circle_drivers=[first],native_circle_center_on_origin=True,native_plane_support=plane)
    upper["parents"]=[pad["name"]]
    upper["sketch"].update(native_circle_drivers=[second],native_pad_top_support=pad["name"],
                           native_concentric_rim_radius=radius*1000)
    for plane,parent in datums:
        plane.update(parents=[parent["name"]],rotation=list(parent["rotation"]),
                     origin=list(parent["origin"]),native_coincident_plane=parent["name"])

