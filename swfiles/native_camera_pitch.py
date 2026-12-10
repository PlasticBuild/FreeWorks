# SPDX-License-Identifier: LGPL-2.1-or-later
"""Native X/Y hole-center spacing for the source-owned, equal-hole camera board."""
from math import hypot, sqrt
from struct import pack_into, unpack_from

from .native_body_position import require
from .native_camera_hole_diameter import projection as diameter_projection
from .native_camera_pad_geometry import _source_profiles
from .sldtree.archive import read_classes, read_names, read_scalars
from .sldtree.legacy_markers import _curve_fields, _record_fields, _record_lists


def _points(dims):
    width,height,dx,dy,offset,_ = dims
    left, right = (width-dx)/2, (width+dx)/2
    top, bottom = height-offset, height-offset-dy
    return {0:(0.,0.), 1:(width,height), 2:(0.,height), 3:(width,0.),
            4:(left,top), 5:(right,bottom), 7:(left,bottom), 8:(right,top),
            10:(0.,top), 11:(width,top)}


def projection(sketch):
    normalized_diameter = diameter_projection(sketch)
    dims = [sketch.getDatum(f"D{i}").Value for i in range(1,7)]
    _source_profiles({"native_camera_board":dims})
    points = _points(dims)
    edges = ((4,10),(0,3),(0,2),(2,1),(3,1),(4,8),(4,7),(7,5),(8,5),(8,11))

    def normalize(root):
        normalized_diameter(root)
        elements = root.findall(".//Property[@name='Geometry']/GeometryList/Geometry")
        require(len(elements)==14,"Unexpected camera construction geometry")
        for i, element in enumerate(elements):
            if i<10:
                child = element.find("LineSegment")
                coordinates = zip(("Start","End"),edges[i])
            else:
                child = element.find("Circle")
                coordinates = (("Center",(4,8,5,7)[i-10]),)
            require(child is not None,"Camera sketch geometry or order changed")
            for prefix,point in coordinates:
                for axis,value in zip("XY",points[point]):
                    key = prefix+axis
                    require(abs(float(child.attrib[key])-value)<1e-7,
                            "Camera sketch no longer matches its six driving dimensions")
                    child.set(key, str(point)+axis)
        for name in ("D3","D4"):
            d, = root.findall(f".//Property[@name='Constraints']/ConstraintList/Constrain[@Name='{name}']")
            require(d.get("IsDriving")=="1","A camera spacing is no longer a driving dimension")
            d.set("Value",name)
    return normalize


def rewrite_sketch(history, source, requested, version):
    names = read_names(history)
    sk,pad = (n for n in names if n.object_id in (26,69))
    require((sk.value,pad.value)==("Sketch2","Boss-Extrude1"),"Unexpected camera feature owners")
    scalars = read_scalars(history,names,sw_version=version)
    new = bytearray(history)
    for number, owner in ((3,36),(4,38)):
        d, = [v for v in scalars if v.object_id==owner and sk.offset<v.offset<pad.offset]
        require(any(n.offset==d.name_offset and n.value==f"D{number}" for n in names)
                and abs(d.value*1000-source[number-1])<1e-12, "Incorrect native camera spacing driver")
        if requested[number-1]!=source[number-1]:
            pack_into("<d",new,d.offset,requested[number-1]/1000)
    before, after = _points(source), _points(requested)
    owned = history[sk.offset:pad.offset]
    table, = _record_lists(owned)
    require(len(table.curves)==14 and len(table.points)==15,"Unexpected original camera sketch records")
    holes, centers = [], []
    for curve, center, rim in zip(table.curves[10:], (4,8,5,7), (9,12,13,14)):
        fields = _curve_fields(owned,curve)
        require(fields is not None and unpack_from("<HH",owned,fields)==(rim,rim)
                and unpack_from("<H",owned,fields+20)[0]==center,"Incorrect native camera circle owner")
        cpos, rpos = (sk.offset+_record_fields(owned,table.points[i])+2 for i in (center,rim))
        cx, cy = unpack_from("<2d",history,cpos)
        rx, ry = unpack_from("<2d",history,rpos)
        require(all(abs(value*1000-expect)<1e-9 for value,expect in zip((cx,cy),before[center])),
                "Native camera circle was moved independently of the spacing drivers")
        dx,dy = [(a-b)/1000 for a,b in zip(after[center],before[center])]
        target = (cx+dx,cy+dy)
        r0 = sqrt((rx-cx)**2+(ry-cy)**2)
        require(abs(2*r0*1000-requested[5])<1e-10,"Incorrect native camera sketch diameter")
        if dx or dy:
            pack_into("<2d",new,cpos,*target)
            pack_into("<2d",new,rpos,rx+dx,ry+dy)
        r1 = sqrt((rx+dx-target[0])**2+(ry+dy-target[1])**2)
        holes.append(((cx,-cy),r0,r1))
        centers.append((target[0],-target[1]))
    return new,holes,centers


def _display(history, version, holes, centers, source, requested):
    """Project the five distance and radial handles from their original sketch attachments."""
    start, = [p for p,n in read_classes(history) if n=="moDisplayDistanceDim_c"]
    radial, = [p for p,n in read_classes(history) if n=="moSkDimHandleRadial_c"]
    require(radial-start==(6857 if version==11000 else 7869), "Unknown camera dimension handle layout")
    before = [(xy[0],-xy[1]) for xy,_,_ in holes]
    after = [(x,-z) for x,z in centers]
    # Native order is upper left, upper right, lower right, lower left.
    def fields(points, dims):
        upper_left, upper_right, _, lower_left = points
        vx,vy = lower_left[0]-upper_left[0], upper_left[1]-lower_left[1]
        direction = vx/hypot(vx,vy)
        return [
            (3709,512,upper_left[0]),(3733,512,upper_left[0]),
            (3757,512,upper_right[0]),(3781,512,upper_right[0]),
            (3927,512,upper_right[0]-upper_left[0]),(3951,512,dims[2]/1000),
            (5152,684,upper_left[0]),(5176,684,upper_left[0]),
            (5200,684,lower_left[0]),(5224,684,lower_left[0]),
            (5208,684,lower_left[1]),(5232,684,lower_left[1]),
            (5290,684,direction),(5370,684,vy),(5394,684,dims[3]/1000),
            (6595,856,upper_right[0]),(6619,856,upper_left[0]),
            (8107,1028,lower_left[0]),(8155,1028,lower_left[0]),
            (8115,1028,lower_left[1]),(8163,1028,lower_left[1]),
            (8325,1028,hypot(*lower_left))]
    old_values, new_values = fields(before,source), fields(after,requested)
    correction = (0 if version==17000 else 684)
    tilt_at = start+5104-correction
    original_tilt = unpack_from("<d",history,tilt_at)[0]
    for (offset,old_adjustment,old),(_,_,new) in zip(old_values,new_values):
        at = start + offset - (old_adjustment if version==11000 else 0)
        stored = unpack_from("<d",history,at)[0]
        require(abs(stored-old)<1e-13,"Camera dimension attachment no longer matches its selected geometry")
        if old!=new:
            pack_into("<d",history,at,new)
        if offset==5290:
            require(abs(original_tilt+stored)<1e-14, "Unmeasured camera dimension direction")
            if old!=new:
                pack_into("<d",history,tilt_at,original_tilt+old-new)


def changes(streams, plane, old_depth, new_depth, sketch, version, requested):
    from . import native_body_position as native
    from .native_camera_hole_diameter import changes as diameter_changes, _keywords
    from .native_camera_pad_records import changes as pad_changes
    from .native_camera_pad_geometry import resize_holes
    from .native_counterbore_pmi import PMI, caption_offset
    from .native_rect_pad_2018 import read_hash_rows
    source = sketch["native_camera_board"]
    _source_profiles({"native_camera_board":requested})
    require(requested[:2]==list(source[:2]) and requested[4]==source[4],
            "Only the original camera hole pattern and diameter can be edited")
    if requested[5]!=source[5]:
        result = diameter_changes(streams,plane,old_depth,new_depth,sketch,version,requested[5]/1000)
    else:
        result = pad_changes(streams,plane,old_depth,new_depth,sketch,version)
        if old_depth==new_depth:
            result = {key:streams[key] for key in result}
    before = [*source[:5],requested[5]]
    h,holes,centers = rewrite_sketch(result[native.HISTORY],before,requested,version)
    _display(h,version,holes,centers,before,requested)
    result[native.HISTORY] = bytes(h)
    depth, = [r.value for r in read_scalars(h,read_names(h),sw_version=version) if r.object_id==64]
    result[native.PARTITION] = resize_holes(result[native.PARTITION],{"native_camera_board":before},
                                            depth,holes,centers=centers)
    for number,owner in ((3,19),(4,21)):
        i = number-1
        if before[i]==requested[i]:
            continue
        old,new = before[i]/1000,requested[i]/1000
        name = f"D{number}".encode("ascii")
        result[native.KEYWORDS] = _keywords(result[native.KEYWORDS],streams[native.CONFIG],old,new,name=name)
        if version==17000:
            db = result[PMI]
            qualified = name+b"@Sketch2"
            row, = [r for _,r in read_hash_rows(db) if qualified in r]
            at = caption_offset(row,qualified,b"<DIM>",reference_owner=f"<objID={owner}>".encode(),object_id=owner)
            require(db.count(row)==1 and abs(unpack_from(">d",row,at)[0]-old)<1e-15,
                    "Unexpected native camera spacing annotation")
            changed = bytearray(db)
            pack_into(">d",changed,db.index(row)+at,new)
            result[PMI] = bytes(changed)
    return result
